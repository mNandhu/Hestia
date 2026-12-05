"""Config edits through the API (D4, D5, D19, D27): `hestia.yml` stays the
source of truth, edited in place.

One write (`apply_edit`), all under `Runtime.config_lock` and, past the lock,
fully synchronous, so no request can take a lease between the busy check and
the swap:

1. Read the file as it is now and check `If-Match` against the revision of its
   bytes (428 missing, 412 stale). Hand edits since startup are therefore never
   overwritten: a write applies on top of the file as it is now, and since the
   running registry is replaced by the result, a write also reloads them.
2. Build the new services (`edit(current)`), validate each one (422), check
   every touched field against `HESTIA_CONFIG_EDITS` (403), and check D19
   against the running instances (409 for a lifecycle change on a busy one).
3. Render with round-trip YAML: only the edited services' nodes change, key by
   key, so comments and formatting elsewhere survive (`~` is written `null`).
   The rendered text is re-read with PyYAML (the parser the registry uses) and
   must give exactly the intended services; only then is it written: a temp
   file in the same directory, fsync, `os.replace`, keeping permission bits.
4. Swap instances (`Runtime.apply_swap`), record the change, publish events.

Every rejection leaves the file untouched. No secret can reach the file: `env:`
holds variable names only (D5).
"""

import io
import logging
import os
import re
import stat
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import YAMLError as RuamelError
from ruamel.yaml.scalarstring import DoubleQuotedScalarString
from ruamel.yaml.util import load_yaml_guess_indent

from hestia.services.history import ConfigChangeRecord
from hestia.services.registry import (
    FIELD_TIERS,
    EditLevel,
    EditTier,
    Registry,
    RegistryError,
    Service,
    config_revision,
    tier_allowed,
)
from hestia.services.runtime import Runtime, ServiceBusyError

log = logging.getLogger(__name__)

ConfigErrorKind = Literal[
    "precondition_required",  # 428: no If-Match
    "stale_revision",  # 412: If-Match isn't the file's revision (`revision`)
    "edit_locked",  # 403: HESTIA_CONFIG_EDITS forbids it (`fields`, `level`)
    "invalid_config",  # 422: the result doesn't validate (`errors`: id -> msg)
    "service_busy",  # 409: lifecycle change on a busy service (`services`)
    "unknown_service",  # 404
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
    it isn't YAML with a `services` mapping (fix it by hand)."""
    raw = path.read_bytes() if path.exists() else b""
    data = _load_plain(raw)
    services = data.get("services") or {}
    if not isinstance(services, dict) or not all(
        b is None or isinstance(b, dict) for b in services.values()
    ):
        raise _invalid("the file's `services` must map ids to mappings")
    return ConfigFile(
        raw,
        config_revision(raw),
        {str(k): dict(v or {}) for k, v in services.items()},
    )


def disk_view(services: Services) -> Services:
    """`services` safe to show: a hand-edited `env` that isn't a list of names
    (e.g. a mapping with values, or `NAME=value` items) shows names only."""
    return {sid: _safe_env(body) for sid, body in services.items()}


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
        raise _invalid(f"the config file is not valid YAML: {e}") from e
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise _invalid("the config file's top level must be a mapping")
    return data


def _invalid(message: str, errors: dict[str, str] | None = None) -> ConfigEditError:
    return ConfigEditError("invalid_config", message, errors=errors or {})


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
    for sid, body in services.items():
        if not isinstance(body, dict):
            errors[sid] = f"service {sid!r}: must be a mapping of fields"
            continue
        if "id" in body:
            errors[sid] = f"service {sid!r}: `id` is the key, not a field"
            continue
        try:
            Registry.from_dict({"services": {sid: body}}, environ)
        except RegistryError as e:
            errors[sid] = str(e)
    if errors:
        raise _invalid("invalid service definitions", errors)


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
    as exactly `new` (e.g. a YAML 1.1/1.2 ambiguity)."""
    text = current.raw.decode("utf-8")
    rt = _round_trip(text)
    try:
        doc = rt.load(text) if text.strip() else None
    except RuamelError as e:
        raise _invalid(f"the config file is not valid YAML: {e}") from e
    header = None
    if doc is None:
        doc = CommentedMap()
        header = text if text.strip() else None
    node = doc.get("services")
    if not isinstance(node, CommentedMap):
        node = doc["services"] = CommentedMap()
    for sid in list(node):
        if sid not in new:
            del node[sid]
    for sid, body in new.items():
        if isinstance(node.get(sid), CommentedMap):
            _sync(node[sid], current.services.get(sid, {}), body)
        else:
            node[_key(sid)] = _node(body)
    buf = io.StringIO()
    if header is not None:
        # A file of only comments loads as nothing: keep them on top.
        buf.write(header if header.endswith("\n") else header + "\n")
    rt.dump(doc, buf)
    out = buf.getvalue().encode("utf-8")

    reread = _load_plain(out)
    before = _load_plain(current.raw)
    others_kept = all(
        _same(reread.get(k), v) for k, v in before.items() if k != "services"
    )
    if not (_same(reread.get("services") or {}, new) and others_kept):
        raise _invalid("the edit can't be written faithfully as YAML")
    return out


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


def _sync(node: CommentedMap, old: dict, new: dict) -> None:
    """Edit `node` in place so it reads as `new`; keys whose value didn't
    change keep their text and comments."""
    for key in list(node):
        if key not in new:
            del node[key]
    for key, value in new.items():
        if key in node and key in old and _same(old[key], value):
            continue
        current = node.get(key)
        if isinstance(value, dict) and isinstance(current, CommentedMap):
            prev = old.get(key)
            _sync(current, prev if isinstance(prev, dict) else {}, value)
        else:
            node[key] = _node(value, like=current)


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


def write_atomic(path: Path, data: bytes, expect_revision: str | None = None) -> None:
    """Temp file in the same directory, fsync, rename over the original (which
    keeps its permission bits). A symlinked config is written through.

    `expect_revision`: the file must still have this revision right before
    the rename, else `stale_revision` and nothing is written. This narrows,
    but can't close, the window for an editor saving at the same moment
    (there is no lock other writers would honour).

    Once the rename is done the new file is what everyone sees, so a failing
    directory fsync afterwards is only logged."""
    target = path.resolve()
    mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o644
    fd, tmp = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        if expect_revision is not None:
            now = target.read_bytes() if target.exists() else b""
            check_revision(f'"{expect_revision}"', config_revision(now))
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    try:
        dir_fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError as e:
        log.warning("%s written, but syncing its directory failed: %s", target, e)


# --- the write -----------------------------------------------------------------


async def apply_edit(
    rt: Runtime, if_match: str | None, edit: Callable[[Services], Services]
) -> ConfigFile:
    """Apply `edit(current services) -> new services` to the config file and
    the running instances. Returns the file as written. Raises ConfigEditError."""
    async with rt.config_lock:
        # From here on: no awaits until the swap is done.
        return _apply_locked(rt, if_match, edit)


def _apply_locked(
    rt: Runtime, if_match: str | None, edit: Callable[[Services], Services]
) -> ConfigFile:
    path = rt.settings.config_path
    current = read_config(path)
    check_revision(if_match, current.revision)
    new = edit(current.services)
    validate(new, rt.environ)
    diff = diff_services(current.services, new)
    check_tiers(diff, new, rt.settings.config_edits)
    out = render(current, new)
    try:
        registry = Registry.from_dict(yaml.safe_load(out), rt.environ)
    except RegistryError as e:
        raise _invalid(str(e)) from e
    registry.revision = config_revision(out)
    try:
        plan = rt.plan_swap(registry)
    except ServiceBusyError as e:
        raise ConfigEditError(
            "service_busy",
            f"{e}; retry when idle, or stop them first",
            services=e.ids,
        ) from e
    # What actually changes in the running config: also picks up hand edits
    # the file had and the running services didn't.
    running = {sid: inst.service for sid, inst in rt.instances.items()}
    if out != current.raw:
        write_atomic(path, out, current.revision)
    # From the rename on, the running services must match the file.
    swap = rt.apply_swap(plan)

    added = tuple(s.id for s in registry.all() if s.id not in running)
    changed = {
        s.id: fields
        for s in registry.all()
        if s.id in running and (fields := tuple(s.changed_fields(running[s.id])))
    }
    if out != current.raw or added or swap.removed or changed:
        rec = ConfigChangeRecord(
            at=time.time(),
            revision_before=current.revision,
            revision_after=registry.revision,
            added=added,
            removed=swap.removed,
            changed=changed,
        )
        rt.history.add_config_change(rec)
        rt.events.publish("config.changed", data=rec)
        for sid in swap.removed:
            rt.events.publish("service.removed", sid)
        for sid in swap.updated:
            rt.events.publish("service.updated", sid)
    return ConfigFile(out, registry.revision, new)
