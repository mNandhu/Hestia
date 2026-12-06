"""Config edits through the API (D4, D5, D19, D27): `hestia.yml` stays the
source of truth, edited in place.

One write (`apply_edit`), all under `Runtime.config_lock`:

1. Read the file as it is now and check `If-Match` against the revision of its
   bytes (428 missing, 412 stale). Hand edits since startup are therefore never
   overwritten: a write applies on top of the file as it is now, and since the
   running registry is replaced by the result, a write also reloads them.
2. Build the new services (`edit(current)`, on the loop: it may look at the
   running instances), then in a worker thread validate each one (422), check
   every touched field against `HESTIA_CONFIG_EDITS` (403), render, and stage
   the result: a synced temp file in the same directory.
3. Render with round-trip YAML: only the edited services' nodes change, key by
   key, so comments and formatting elsewhere survive (`~` is written `null`).
   The rendered text is re-read with PyYAML (the parser the registry uses) and
   must give exactly the intended services. Nodes shared through anchors,
   aliases and merge keys are never edited in place: a changed field that a
   service inherits through `<<:` is written next to it as a local override,
   and a shared node reached through an alias is detached (as `<<: *anchor`
   plus overrides where it has one, else as a plain copy).
4. Commit, back on the loop and fully synchronous, so no request can take a
   lease between the busy check and the swap, and no other write or hand edit
   can slip in unnoticed: refuse if the runtime is shutting down (503), check
   the config path still resolves to the file read in step 1 (a symlink
   repointed meanwhile), that this path is still that same file (device and
   inode: not replaced since, nor turned into a symlink) and that its revision
   is still the one read then (412), then `InstanceSet.reconfigure`: check D19
   against the running instances (409 for a lifecycle change on a busy one),
   build the new instances, `os.replace` the temp file over the original
   (keeping permission bits) and swap. Then record the change and publish
   events. The directory is fsynced afterwards, in a thread again.

Every rejection leaves the file untouched. No secret can reach the file: `env:`
holds variable names only (D5).
"""

import asyncio
import errno
import io
import logging
import os
import re
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq, merge_attrib
from ruamel.yaml.error import YAMLError as RuamelError
from ruamel.yaml.mergevalue import MergeValue
from ruamel.yaml.scalarstring import DoubleQuotedScalarString
from ruamel.yaml.util import load_yaml_guess_indent

from hestia.services.history import ConfigChangeRecord
from hestia.services.instance_set import ServiceBusyError
from hestia.services.registry import (
    FIELD_TIERS,
    ConfigIssue,
    EditLevel,
    EditTier,
    Registry,
    RegistryError,
    Service,
    config_revision,
    tier_allowed,
)
from hestia.services.runtime import Runtime

log = logging.getLogger(__name__)

ConfigErrorKind = Literal[
    "precondition_required",  # 428: no If-Match
    "stale_revision",  # 412: If-Match isn't the file's revision (`revision`)
    "edit_locked",  # 403: HESTIA_CONFIG_EDITS forbids it (`fields`, `level`)
    # 422: the result doesn't validate (`errors`: id -> msg, `issues`: id -> [{loc, msg}])
    "invalid_config",
    "service_busy",  # 409: lifecycle change on a busy service (`services`)
    "unknown_service",  # 404
    "shutting_down",  # 503: Hestia is stopping; nothing was written
]

Services = dict[str, dict[str, Any]]


class ConfigEditError(Exception):
    """A rejected config read or write. Nothing was changed. `extra` holds the
    kind's documented fields."""

    def __init__(self, kind: ConfigErrorKind, message: str, **extra: Any):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.extra = extra


@dataclass(frozen=True)
class ConfigFile:
    """The config file as it is on disk."""

    raw: bytes
    revision: str
    # As PyYAML reads them, i.e. as the registry sees them.
    services: Services


@dataclass(frozen=True)
class ConfigDiff:
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    changed: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not (self.added or self.removed or self.changed)


# --- reading -------------------------------------------------------------------


def read_config(path: Path) -> ConfigFile:
    """The file now. A missing file reads as empty. Raises `invalid_config` if
    it isn't YAML with a `services` mapping (fix it by hand). The shape rules
    are the registry's (`hestia check` agrees): `services` missing, null or
    `[]` is empty, otherwise it maps string ids to mappings."""
    return _parse(path.read_bytes() if path.exists() else b"")


def _parse(raw: bytes) -> ConfigFile:
    data = _load_plain(raw)
    services = data.get("services")
    if services is None or services == []:
        services = {}
    if not isinstance(services, dict):
        raise _invalid("the file's `services` must be a mapping of id -> service")
    for sid, body in services.items():
        if not isinstance(sid, str):
            raise _invalid(f"the file's service id {sid!r} must be a string")
        if not isinstance(body, dict):
            raise _invalid(f"the file's service {sid!r} must be a mapping of fields")
    return ConfigFile(
        raw, config_revision(raw), {k: dict(v) for k, v in services.items()}
    )


def disk_view(services: Services) -> Services:
    """`services` safe to show, for a file edited by hand: a hand-edited `env`
    that isn't a list of names (e.g. a mapping with values, or `NAME=value`
    items) shows names only, and credentials in an `upstream` URL (which the
    registry rejects) are masked. The mask keeps the URL invalid, so sending
    the view back can't quietly change the upstream."""
    return {sid: _safe_upstream(_safe_env(body)) for sid, body in services.items()}


# Everything up to the last `@` of a URL's authority (scheme optional).
_USERINFO = re.compile(
    r"^(\s*(?:https?:[/\\]*|[a-z][a-z0-9+.-]*:[/\\]+)?)([^/\\?#]*@)", re.I
)


# Shown in place of an `upstream` that isn't a string (a hand-edited list or
# mapping may hold a URL with credentials). Not a URL: sent back, it's refused.
REDACTED_UPSTREAM = "<redacted: upstream must be a URL string>"


def _safe_upstream(body: dict) -> dict:
    upstream = body.get("upstream")
    if upstream is None:
        return body
    if not isinstance(upstream, str):
        return {**body, "upstream": REDACTED_UPSTREAM}
    masked = _USERINFO.sub(r"\1***@", upstream, count=1)
    return body if masked == upstream else {**body, "upstream": masked}


def _safe_env(body: dict) -> dict:
    env = body.get("env")
    if env is None or (
        isinstance(env, list) and all(isinstance(n, str) and "=" not in n for n in env)
    ):
        return body
    if isinstance(env, dict):
        names = [str(k) for k in env]
    elif isinstance(env, list):
        names = [n.split("=", 1)[0] for n in env if isinstance(n, str)]
    else:
        names = []
    return {**body, "env": names}


def _load_plain(raw: bytes) -> dict:
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as e:
        raise _invalid(_yaml_error(e)) from e
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise _invalid("the config file's top level must be a mapping")
    return data


# Parser messages quote the file (a duplicate key's quotes both values), so
# an error is described by its class alone, in fixed words.
_YAML_PROBLEMS = {
    "DuplicateKeyError": "a mapping has the same key twice",
    "ScannerError": "a token is malformed",
    "ParserError": "the document structure is malformed",
    "ComposerError": "an alias or anchor is malformed",
    "ConstructorError": "a value can't be constructed",
    "ReaderError": "the file has characters YAML doesn't allow",
}


def _yaml_error(e: Exception) -> str:
    """What's wrong and where, in fixed words plus the line and column: never
    the parser's own text, which quotes the file (a hand-edited line may hold
    a secret, such as an upstream's `user:pass@`)."""
    problem = next(
        (
            _YAML_PROBLEMS[c.__name__]
            for c in type(e).__mro__
            if c.__name__ in _YAML_PROBLEMS
        ),
        "parse error",
    )
    mark = getattr(e, "problem_mark", None) or getattr(e, "context_mark", None)
    line, column = getattr(mark, "line", None), getattr(mark, "column", None)
    where = (
        f" at line {line + 1}, column {column + 1}"
        if isinstance(line, int) and isinstance(column, int)
        else ""
    )
    return f"the config file is not valid YAML: {problem}{where}"


def _invalid(
    message: str,
    errors: dict[str, str] | None = None,
    issues: dict[str, list[ConfigIssue]] | None = None,
) -> ConfigEditError:
    """`errors` (id -> one human string) and `issues` (id -> `{loc, msg}` items)
    describe the same per-service problems. Both are always present: empty for
    a banner-only failure (the file or the render, not one definition)."""
    return ConfigEditError(
        "invalid_config",
        message,
        errors=errors or {},
        issues={
            sid: [i.wire() for i in found] for sid, found in (issues or {}).items()
        },
    )


# --- checks --------------------------------------------------------------------


def check_revision(if_match: str | None, revision: str) -> None:
    """`If-Match` holds the revision, quoted or bare (a list is fine)."""
    if if_match is None or not if_match.strip():
        raise ConfigEditError(
            "precondition_required",
            "send If-Match with the revision from GET /api/v1/config",
        )
    tags = {t.strip().removeprefix("W/").strip('"') for t in if_match.split(",")}
    if revision not in tags:
        raise ConfigEditError(
            "stale_revision",
            "the config changed since you read it; reload and retry",
            revision=revision,
        )


def validate(services: Services, environ) -> None:
    """Each service on its own, so the 422 can say which ones are wrong."""
    errors: dict[str, str] = {}
    issues: dict[str, list[ConfigIssue]] = {}

    def refuse(sid: str, message: str, found: list[ConfigIssue]) -> None:
        errors[sid] = message
        issues[sid] = found

    for sid, body in services.items():
        if not isinstance(body, dict):
            refuse(
                sid,
                f"service {sid!r}: must be a mapping of fields",
                [ConfigIssue((), "must be a mapping of fields")],
            )
            continue
        if "id" in body:
            refuse(
                sid,
                f"service {sid!r}: `id` is the key, not a field",
                [ConfigIssue((), "`id` is the key, not a field")],
            )
            continue
        try:
            Registry.from_dict({"services": {sid: body}}, environ)
        except RegistryError as e:
            refuse(sid, str(e), list(e.issues) or [ConfigIssue((), str(e))])
    if errors:
        raise _invalid("invalid service definitions", errors, issues)


def diff_services(old: Services, new: Services) -> ConfigDiff:
    added = tuple(s for s in new if s not in old)
    removed = tuple(s for s in old if s not in new)
    changed = {}
    for sid in new:
        if sid in old:
            fields = _changed_fields(sid, old[sid], new[sid])
            if fields:
                changed[sid] = fields
    return ConfigDiff(added, removed, changed)


def _changed_fields(sid: str, old: dict, new: dict) -> tuple[str, ...]:
    try:
        a = Service.model_validate({**old, "id": sid})
        b = Service.model_validate({**new, "id": sid})
    except ValidationError:
        # The file's version is broken (hand edit): compare as written.
        keys = (set(old) | set(new)) & FIELD_TIERS.keys()
        return tuple(
            f for f in FIELD_TIERS if f in keys and not _same(old.get(f), new.get(f))
        )
    return tuple(b.changed_fields(a))


def check_tiers(diff: ConfigDiff, new: Services, level: EditLevel) -> None:
    """D27: every touched field needs its tier allowed. Adding or removing a
    service is `routing` (reported as the bare id); an added service also
    needs the tier of each field it sets. Level `off` refuses every write."""
    touched: list[tuple[str, EditTier]] = []
    for sid in diff.added:
        touched.append((sid, "routing"))
        touched += [(f"{sid}.{f}", FIELD_TIERS[f]) for f in new[sid]]
    touched += [(sid, "routing") for sid in diff.removed]
    for sid, fields in diff.changed.items():
        touched += [(f"{sid}.{f}", FIELD_TIERS[f]) for f in fields]
    locked = [name for name, tier in touched if not tier_allowed(tier, level)]
    if level == "off" or locked:
        raise ConfigEditError(
            "edit_locked",
            f"HESTIA_CONFIG_EDITS={level} doesn't allow this change",
            fields=locked,
            level=level,
        )


# --- rendering -----------------------------------------------------------------


def render(current: ConfigFile, new: Services) -> bytes:
    """`current`'s text with its services replaced by `new`, touching only
    what changed. Raises `invalid_config` if the result wouldn't read back
    as exactly `new` (e.g. a YAML 1.1/1.2 ambiguity).

    Editing in place keeps an edited service's comments, anchors, aliases
    and merge keys. A node also reached another way (an anchor with aliases,
    a merge source) is never changed in place, since that would change the
    others too: a field inherited through `<<:` gets a local override next to
    it, and a shared node is detached where it's written (see `_writable`).
    Should that still not read back right, the edited services are written
    again as plain copies of their own; the nodes they shared stay as they
    are."""
    out = _render(current, new, detach=False)
    if _faithful(current, new, out):
        return out
    out = _render(current, new, detach=True)
    if _faithful(current, new, out):
        return out
    raise _invalid("the edit can't be written faithfully as YAML")


def _render(current: ConfigFile, new: Services, detach: bool) -> bytes:
    text = current.raw.decode("utf-8")
    rt = _round_trip(text)
    try:
        doc = rt.load(text) if text.strip() else None
    except RuamelError as e:
        raise _invalid(_yaml_error(e)) from e
    header = None
    if doc is None:
        doc = CommentedMap()
        header = text if text.strip() else None
    old = _load_plain(current.raw).get("services")
    _Edit(doc, detach).put(
        doc, "services", old if isinstance(old, dict) else {}, new, depth=1
    )
    buf = io.StringIO()
    if header is not None:
        # A file of only comments loads as nothing: keep them on top.
        buf.write(header if header.endswith("\n") else header + "\n")
    rt.dump(doc, buf)
    return buf.getvalue().encode("utf-8")


def _faithful(current: ConfigFile, new: Services, out: bytes) -> bool:
    """`out` reads back as exactly `new`, and everything outside `services`
    as it was."""
    reread = _load_plain(out)
    before = _load_plain(current.raw)
    # Whole mappings: a key gone and a key now null are different files.
    others_kept = _same(
        {k: v for k, v in reread.items() if k != "services"},
        {k: v for k, v in before.items() if k != "services"},
    )
    return _same(reread.get("services") or {}, new) and others_kept


class _Inexpressible(Exception):
    """The node can't be edited in place to read as wanted."""


_MERGE = object()  # the "key" of a merge edge


def _edges(n: Any) -> list[tuple[Any, Any]]:
    """A collection's (key, child) edges in document order: own items, and
    each merge source at the merge key's position. A merged map's inherited
    items are reached through the merge, not as its own."""
    if isinstance(n, CommentedSeq):
        return list(enumerate(n))
    own = list(n.non_merged_items())
    merges = getattr(n, merge_attrib, None)
    if not merges:
        return own
    pos = merges.merge_pos or 0
    return own[:pos] + [(_MERGE, m) for m in merges] + own[pos:]


def _own(n: CommentedMap, key: Any) -> bool:
    """`key` is written in `n` itself, not inherited through `<<:`."""
    return any(k == key for k, _ in n.non_merged_items())


def _inherits(n: CommentedMap, key: Any) -> bool:
    return any(key in m for m in getattr(n, merge_attrib, None) or ())


def _flatten(node: CommentedMap, old: dict) -> None:
    """Replace `node`'s merge keys with plain copies of what it inherits
    (`old`, as PyYAML read it); its own keys keep their text and comments."""
    for key in list(node):
        if not _own(node, key):
            if key not in old:
                raise _Inexpressible(key)
            node[key] = _node(old[key])
    if hasattr(node, merge_attrib):
        delattr(node, merge_attrib)


class _Edit:
    """One render: brings the round-trip document to the new services
    without changing what any other path through it reads as."""

    def __init__(self, doc: Any, detach: bool):
        self.detach = detach
        # Where each collection is written (its first edge in document order:
        # an anchor comes before its aliases), and which ones are shared:
        # reached by more than one edge, or inside one that is.
        self.site: dict[int, tuple[int, Any]] = {}
        reached: set[int] = set()
        multi: set[int] = set()

        def walk(n: Any, parent: Any, key: Any) -> None:
            if not isinstance(n, CommentedMap | CommentedSeq):
                return
            if id(n) in reached:
                multi.add(id(n))
                return
            reached.add(id(n))
            self.site[id(n)] = (id(parent), key)
            for k, child in _edges(n):
                walk(child, n, k)

        walk(doc, None, None)
        self.shared: set[int] = set()

        def spread(n: Any, inside: bool) -> None:
            if not isinstance(n, CommentedMap | CommentedSeq):
                return
            inside = inside or id(n) in multi
            if inside:
                if id(n) in self.shared:
                    return
                self.shared.add(id(n))
            for _, child in _edges(n):
                spread(child, inside)

        spread(doc, False)

    def put(
        self, parent: CommentedMap, key: Any, old: Any, value: Any, depth: int
    ) -> None:
        """Make `parent[key]` read as `value` (PyYAML read it as `old`).
        `depth` of `parent[key]`: 1 is the services map, 2 a service."""
        current = parent.get(key)
        if (
            isinstance(value, dict)
            and isinstance(old, dict)
            and isinstance(current, CommentedMap)
            and (target := self._writable(parent, key, current)) is not None
        ):
            try:
                self.sync(target, old, value, depth)
                return
            except _Inexpressible:
                pass
        parent[_key(key)] = _node(value, like=current)

    def _writable(
        self, parent: CommentedMap, key: Any, node: CommentedMap
    ) -> CommentedMap | None:
        """A node to edit in place for `parent[key]`: `node` itself if only
        this path reaches it; a new `<<: *anchor` map put in its place if it
        is an alias of an anchor written elsewhere (it keeps inheriting what
        it doesn't change); else None (write a plain copy)."""
        if id(node) not in self.shared and _own(parent, key):
            return node
        anchor = node.yaml_anchor()
        if anchor is None or not anchor.value:
            return None
        if self.site.get(id(node)) == (id(parent), key):
            return None  # where the anchor is written: the others need it
        merge = MergeValue()
        merge.append(node)
        merge.merge_pos = 0
        alias = CommentedMap()
        alias.add_yaml_merge(merge)
        parent[key] = alias
        return alias

    def sync(self, node: CommentedMap, old: dict, new: dict, depth: int) -> None:
        """Edit `node`, which only this path reaches, so it reads as `new`.
        Keys whose value didn't change keep their text, comments and
        inheritance; a changed inherited one becomes a local override. A
        merge can't drop an inherited key, so then the merge is spelled out
        (`_flatten`)."""
        if any(
            key not in new and (not _own(node, key) or _inherits(node, key))
            for key in node
        ):
            _flatten(node, old)
        for key in list(node):
            if key not in new:
                del node[key]
        for key, value in new.items():
            if key in node and key in old and _same(old[key], value):
                continue
            if self.detach and depth == 1:
                # Fallback: edited services as plain copies of their own.
                node[_key(key)] = _node(value)
            else:
                self.put(node, key, old.get(key), value, depth + 1)


def _round_trip(text: str) -> YAML:
    rt = YAML(typ="rt")
    rt.preserve_quotes = True
    rt.width = 4096  # never re-fold long lines (sh -c strings)
    mapping = _mapping_indent(text)
    sequence, offset = mapping + 2, mapping  # style for new block lists
    if text.strip():
        try:
            # (content indent, dash offset) of the file's block sequences.
            _, seq_indent, dash = load_yaml_guess_indent(text)
        except RuamelError:
            seq_indent, dash = None, None
        if seq_indent is not None and dash is not None:
            sequence, offset = seq_indent, dash
    rt.indent(mapping=mapping, sequence=sequence, offset=offset)
    rt.representer.add_representer(
        type(None),
        lambda r, _: r.represent_scalar("tag:yaml.org,2002:null", "null"),
    )
    return rt


_KEY_ONLY = re.compile(r"^( *)[^\s#-][^#]*:\s*(#.*)?$")


def _mapping_indent(text: str) -> int:
    """The file's mapping indent: how far the first nested key is indented
    under its parent (ruamel only guesses sequence indents)."""
    lines = [
        ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
    ]
    for line, nxt in zip(lines, lines[1:], strict=False):
        m = _KEY_ONLY.match(line)
        if m is None or nxt.lstrip().startswith("-"):
            continue
        step = (len(nxt) - len(nxt.lstrip(" "))) - len(m.group(1))
        if step > 0:
            return step
    return 2


def _node(value: Any, like: Any = None) -> Any:
    if isinstance(value, dict):
        m = CommentedMap()
        for k, v in value.items():
            m[_key(k)] = _node(v)
        return m
    if isinstance(value, list):
        seq = CommentedSeq([_node(v) for v in value])
        # argv lists read best on one line: flow style, unless the list being
        # replaced was written as a block.
        block = isinstance(like, CommentedSeq) and not like.fa.flow_style()
        if not block and all(not isinstance(v, dict | list) for v in value):
            seq.fa.set_flow_style()
        return seq
    if isinstance(value, str) and not _plain_safe(value):
        return DoubleQuotedScalarString(value)
    return value


def _key(k: Any) -> Any:
    """A mapping key that reads back as the same string (`yes` is a bool in
    YAML 1.1, so it needs quotes)."""
    if isinstance(k, str) and not _plain_safe(k):
        return DoubleQuotedScalarString(k)
    return k


def _plain_safe(s: str) -> bool:
    """True if PyYAML (YAML 1.1) reads `s` written plain back as the same
    string; `yes`, `on`, `012`, `1e3`, `a: b`, '' all need quotes."""
    try:
        return yaml.safe_load(s) == s
    except yaml.YAMLError:
        return False


def _same(a: Any, b: Any) -> bool:
    """Equality that doesn't confuse True with 1 (or 1 with 1.0)."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    return type(a) is type(b) and a == b


# --- writing -------------------------------------------------------------------


@dataclass(frozen=True)
class StagedWrite:
    """New file contents in a synced temp file next to the config, ready to be
    renamed over it. A symlinked config is written through: `target` is the
    file the link pointed to when it was read."""

    target: Path
    tmp: Path

    def commit(self) -> None:
        """Rename over the original (which keeps its permission bits)."""
        os.replace(self.tmp, self.target)

    def discard(self) -> None:
        self.tmp.unlink(missing_ok=True)


def stage_write(target: Path, data: bytes, mode: int | None = None) -> StagedWrite:
    """Temp file in `target`'s directory with `data` and permission bits `mode`
    (default: `target`'s own), fsynced. `target` is used as given, never
    resolved again: the caller resolved it once, when it read the file, and
    checks at commit that it is still that file."""
    if mode is None:
        mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o644
    fd, tmp = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "wb") as f:
            # Before anything is synced, so it is never durable as mkstemp's 0600.
            os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return StagedWrite(target, Path(tmp))


def sync_dir(target: Path) -> None:
    """Make a rename into `target`'s directory durable. Once the rename is
    done the new file is what everyone sees, so a failure is only logged."""
    try:
        dir_fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError as e:
        log.warning("%s written, but syncing its directory failed: %s", target, e)


def _disk_revision(target: Path) -> str:
    return config_revision(target.read_bytes() if target.exists() else b"")


@dataclass(frozen=True)
class _Target:
    """The file a write reads and then replaces: the config path resolved
    once, and which file was there (None: none was)."""

    path: Path
    identity: tuple[int, int] | None  # (st_dev, st_ino)
    mode: int  # permission bits for the new file

    def still_there(self) -> bool:
        """`path` is still the file read: not replaced, nor now a symlink."""
        try:
            st = os.lstat(self.path)
        except FileNotFoundError:
            return self.identity is None
        if stat.S_ISLNK(st.st_mode):
            return False
        return (st.st_dev, st.st_ino) == self.identity


async def _off_loop[T](
    fn: Callable[[], T], discard: Callable[[T], None] | None = None
) -> T:
    """`fn()` in a thread of its own. If the caller is cancelled meanwhile,
    the thread still runs its course (a thread can't be stopped) and
    `discard` gets what it made: called by the thread itself, so it happens
    even if the event loop is gone by then. The thread is a daemon: a stuck
    fsync never holds up the process exiting (a temp file may then be left
    behind)."""
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[T] = loop.create_future()
    lock = threading.Lock()
    abandoned = handed_over = False

    def drop(value: T) -> None:
        if discard is not None:
            try:
                discard(value)
            except Exception:
                log.exception("discarding an abandoned config write failed")

    def settle(ok: bool, value: Any) -> None:  # on the loop
        if fut.cancelled():
            if ok:
                drop(value)
        elif ok:
            fut.set_result(value)
        else:
            fut.set_exception(value)

    def work() -> None:
        nonlocal handed_over
        try:
            ok, value = True, fn()
        except BaseException as e:
            ok, value = False, e
        with lock:
            if not abandoned:
                handed_over = True
        if not handed_over:
            if ok:
                drop(value)
            return
        try:
            loop.call_soon_threadsafe(settle, ok, value)
        except RuntimeError:  # the loop is closed
            if ok:
                drop(value)

    threading.Thread(target=work, name="hestia-config-io", daemon=True).start()
    try:
        return await fut
    except asyncio.CancelledError:
        with lock:
            abandoned = not handed_over
        # Handed over: `settle` drops the result if it hasn't run yet; if it
        # has, the result is in `fut`, which the cancellation beat to us.
        if fut.done() and not fut.cancelled() and fut.exception() is None:
            drop(fut.result())
        raise


# --- the write -----------------------------------------------------------------


@dataclass(frozen=True)
class _Prepared:
    """A write ready to commit: everything that doesn't depend on the running
    instances, done off the loop."""

    out: bytes
    registry: Registry
    staged: StagedWrite | None  # None: the bytes don't change

    def discard(self) -> None:
        if self.staged is not None:
            self.staged.discard()


def _repointed(path: Path) -> ConfigEditError:
    return ConfigEditError(
        "stale_revision",
        "the config path points to another file now; reload and retry",
        revision=_disk_revision(path),
    )


def _read(path: Path) -> tuple[_Target, ConfigFile]:
    """The file the config path points to now, and its contents, read through
    one descriptor: the identity recorded is that of the bytes read."""
    resolved = path.resolve()
    try:
        fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return _Target(resolved, None, 0o644), _parse(b"")
    except OSError as e:
        if e.errno == errno.ELOOP:  # a symlink since it was resolved
            raise _repointed(path) from e
        raise
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        raw = f.read()
    target = _Target(resolved, (st.st_dev, st.st_ino), stat.S_IMODE(st.st_mode))
    return target, _parse(raw)


def _prepare(
    target: _Target,
    current: ConfigFile,
    new: Services,
    environ: Mapping[str, str],
    level: EditLevel,
) -> _Prepared:
    """Worker thread: validate, check tiers, render, stage. Pure apart from
    the temp file."""
    validate(new, environ)
    check_tiers(diff_services(current.services, new), new, level)
    out = render(current, new)
    try:
        registry = Registry.from_dict(yaml.safe_load(out), environ)
    except RegistryError as e:
        raise _invalid(str(e)) from e
    registry.revision = config_revision(out)
    staged = None
    if out != current.raw:
        staged = stage_write(target.path, out, target.mode)
    return _Prepared(out, registry, staged)


def _shutting_down() -> ConfigEditError:
    return ConfigEditError(
        "shutting_down", "Hestia is shutting down; the config was not changed"
    )


async def apply_edit(
    rt: Runtime, if_match: str | None, edit: Callable[[Services], Services]
) -> ConfigFile:
    """Apply `edit(current services) -> new services` to the config file and
    the running instances. Returns the file as written. Raises ConfigEditError."""
    path = rt.settings.config_path
    async with rt.config_lock:
        if rt.closing:
            raise _shutting_down()
        target, current = await _off_loop(lambda: _read(path))
        check_revision(if_match, current.revision)
        new = edit(current.services)
        environ, level = rt.environ, rt.settings.config_edits
        prepared = await _off_loop(
            lambda: _prepare(target, current, new, environ, level),
            discard=_Prepared.discard,
        )
        try:
            # From here until the swap is done: no awaits.
            _commit(rt, target, current, prepared)
        except BaseException:
            prepared.discard()  # (a no-op once renamed)
            raise
        if (staged := prepared.staged) is not None:
            await _off_loop(lambda: sync_dir(staged.target))
    return ConfigFile(prepared.out, prepared.registry.revision, new)


def _commit(
    rt: Runtime, target: _Target, current: ConfigFile, prepared: _Prepared
) -> None:
    """The reads that decide the outcome, then the rename and the swap, in one
    synchronous step: no other write (they hold the lock) and no lease (no
    await) can come between them. A hand edit that landed while the worker
    thread ran is caught here (412), and so is a symlinked config path that
    now points elsewhere. The check reads the file again just before the
    rename; that narrows, but can't close, the window for an editor saving at
    the same moment (there is no lock other writers would honour). The rename
    goes to the path that was read, once that path is checked to still be the
    file read: a symlink put there meanwhile can't redirect it."""
    if rt.closing:
        # Shutdown has begun: the instances a swap would build can't run.
        raise _shutting_down()
    # Checked here first, so a stale or repointed write answers 412 even when
    # a service is busy, and again in `commit`, right before the rename.
    if rt.settings.config_path.resolve() != target.path or not target.still_there():
        raise _repointed(rt.settings.config_path)
    check_revision(f'"{current.revision}"', _disk_revision(target.path))
    registry = prepared.registry
    staged = prepared.staged

    def commit() -> None:
        # Right before the rename, after the new instances are built (building
        # probes executables on disk, which takes time an editor could save in).
        if rt.settings.config_path.resolve() != target.path or not target.still_there():
            raise _repointed(rt.settings.config_path)
        check_revision(f'"{current.revision}"', _disk_revision(target.path))
        if staged is not None:
            staged.commit()

    try:
        # The rename happens inside, once the busy check passed and the new
        # instances are built: from then on the running services match the file.
        done = rt.instance_set.reconfigure(registry, commit)
    except ServiceBusyError as e:
        raise ConfigEditError(
            "service_busy",
            f"{e}; retry when idle, or stop them first",
            services=e.ids,
        ) from e

    # `done` is measured against the running services, so it also picks up
    # hand edits the file had and they didn't. A write that leaves the bytes
    # alone still loads the file: after a hand edit that changed no service
    # (a comment, say), only the running revision moves, and clients showing
    # it need to hear so.
    if (
        staged is not None
        or registry.revision != done.revision_before
        or done.added
        or done.removed
        or done.changed
    ):
        rec = ConfigChangeRecord(
            at=time.time(),
            # The transition of the running config, which `added` and
            # `changed` describe too (after a hand edit it differs from the
            # file's revision before the write).
            revision_before=done.revision_before
            if done.revision_before is not None
            else current.revision,
            revision_after=registry.revision,
            added=done.added,
            removed=done.removed,
            changed=done.changed,
        )
        rt.history.add_config_change(rec)
        rt.events.publish("config.changed", data=rec)
        for sid in done.removed:
            rt.events.publish("service.removed", sid)
        for sid in done.updated:
            rt.events.publish("service.updated", sid)
