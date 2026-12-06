"""config_store: revision checks, tiers, faithful round-trip rendering, the
atomic write. The integration through the API is test_config_api_integration."""

import asyncio
import copy
import os
import stat
import threading

import pytest
import yaml

from hestia.services import config_store
from hestia.services.config_io import ConfigWorkers
from hestia.services.config_store import (
    ConfigDiff,
    ConfigEditError,
    ConfigFile,
    check_revision,
    check_tiers,
    diff_services,
    disk_view,
    read_config,
    render,
    stage_write,
    validate,
)
from hestia.services.registry import Registry, RegistryError, config_revision

TEXT = """\
# Top comment: kept.
services:
  # ollama is proxied only
  ollama:
    upstream: http://ollama:11434   # where it lives
    health_path: /api/tags
  cmd:
    upstream: http://cmd:1   # cmd upstream
    driver: command
    # argv, no shell
    start: [ssh, host, start]
    stop:
      - ssh
      - host
      - stop
    idle_timeout_s: 30   # half a minute
    timeouts:
      read_s: null   # never
      connect_s: 5
other_key: kept   # not ours
"""


def loaded(text: str = TEXT) -> ConfigFile:
    raw = text.encode()
    services = yaml.safe_load(raw)["services"]
    return ConfigFile(raw, config_revision(raw), services)


def edited(**changes) -> dict:
    services = yaml.safe_load(TEXT)["services"]
    for path, value in changes.items():
        sid, _, key = path.partition("__")
        if value is None:
            services[sid].pop(key)
        else:
            services[sid][key] = value
    return services


# --- revision ---------------------------------------------------------------


@pytest.mark.parametrize("header", ['"abc"', "abc", 'W/"abc"', '"x", "abc"'])
def test_if_match_accepts_quoted_bare_and_lists(header):
    check_revision(header, "abc")


def test_if_match_missing_or_stale():
    for missing in (None, "", "  "):
        with pytest.raises(ConfigEditError) as e:
            check_revision(missing, "abc")
        assert e.value.kind == "precondition_required"
    for stale in ('"abd"', "*"):
        with pytest.raises(ConfigEditError) as e:
            check_revision(stale, "abc")
        assert e.value.kind == "stale_revision"
        assert e.value.extra == {"revision": "abc"}


# --- rendering ----------------------------------------------------------------


def test_unchanged_render_is_byte_identical():
    f = loaded()
    assert render(f, f.services) == f.raw


def test_edit_touches_only_changed_keys():
    f = loaded()
    out = render(f, edited(cmd__idle_timeout_s=60)).decode()
    assert out == TEXT.replace("idle_timeout_s: 30", "idle_timeout_s: 60")


def test_nested_edit_keeps_sibling_comments():
    services = edited()
    services["cmd"]["timeouts"] = {"read_s": None, "connect_s": 7}
    out = render(loaded(), services).decode()
    assert out == TEXT.replace("connect_s: 5", "connect_s: 7")


def test_replaced_lists_keep_their_style():
    out = render(
        loaded(),
        edited(cmd__start=["ssh", "h2", "start"], cmd__stop=["ssh", "h2", "stop"]),
    ).decode()
    assert "start: [ssh, h2, start]" in out
    assert "    stop:\n      - ssh\n      - h2\n      - stop\n" in out
    assert "# argv, no shell" in out and "# half a minute" in out


def test_add_and_remove_services():
    services = edited()
    del services["ollama"]
    services["new-svc"] = {"upstream": "http://new:2", "health_path": None}
    out = render(loaded(), services).decode()
    assert "ollama:" not in out  # (a comment above a removed service may stay)
    assert "  new-svc:\n    upstream: http://new:2\n    health_path: null\n" in out
    assert yaml.safe_load(out)["services"] == services
    assert "# Top comment: kept." in out and "# cmd upstream" in out


@pytest.mark.parametrize("value", ["yes", "on", "012", "1e3", "a: b", "", "null", "~"])
def test_strings_yaml_11_would_misread_are_quoted(value):
    services = edited()
    services["cmd"]["start"] = ["sh", value]
    out = render(loaded(), services)
    assert yaml.safe_load(out)["services"]["cmd"]["start"] == ["sh", value]


def test_detects_indentation_of_the_file():
    text = "services:\n    a:\n        upstream: http://a:1\n        env:\n            - X\n"
    f = loaded(text)
    services = {"a": {**f.services["a"], "env": ["X", "Y"]}}
    out = render(f, services).decode()
    assert out == text.replace("- X\n", "- X\n            - Y\n")


def test_empty_or_missing_file_renders():
    f = ConfigFile(b"", config_revision(b""), {})
    out = render(f, {"a": {"upstream": "http://a:1"}})
    assert yaml.safe_load(out) == {"services": {"a": {"upstream": "http://a:1"}}}


# --- anchors, aliases, merge keys (BUG-8) ----------------------------------------

SHARED_NESTED = """\
# shared
x-timeouts: &t
  connect_s: 3
services:
  a:
    upstream: http://a:1
    timeouts: *t
  b:
    upstream: http://b:1
    timeouts: *t
"""

ALIASED_SERVICE = """\
services:
  a: &a
    upstream: http://a:1   # a's upstream
  b: *a
"""

MERGED = """\
x-base: &base
  upstream: http://shared:1
  health_path: null
  timeouts:
    connect_s: 3
services:
  a:
    <<: *base
  b:
    # b's comment
    <<: *base
"""


def render_edit(text: str, sid: str, **fields) -> tuple[dict, dict, str]:
    """Edit `sid` (a field set to None is removed); (before, wanted, written)."""
    f = loaded(text)
    # Each service its own copy (PyYAML shares aliased nodes), as from JSON.
    before = {k: copy.deepcopy(v) for k, v in f.services.items()}
    new = {k: copy.deepcopy(v) for k, v in f.services.items()}
    for k, v in fields.items():
        if v is None:
            new[sid].pop(k)
        else:
            new[sid][k] = v
    out = render(f, new).decode()
    assert yaml.safe_load(out)["services"] == new
    return before, new, out


def test_edit_of_a_shared_nested_anchor_leaves_the_other_service():
    before, _, out = render_edit(SHARED_NESTED, "a", timeouts={"connect_s": 9})
    after = yaml.safe_load(out)
    assert after["services"]["b"] == before["b"]
    assert after["x-timeouts"] == {"connect_s": 3}
    assert out.startswith("# shared\nx-timeouts: &t\n  connect_s: 3\n")
    assert out.endswith("  b:\n    upstream: http://b:1\n    timeouts: *t\n")


@pytest.mark.parametrize("sid", ["a", "b"])
def test_edit_of_an_aliased_service_leaves_the_other(sid):
    before, _, out = render_edit(ALIASED_SERVICE, sid, upstream="http://new:2")
    other = "b" if sid == "a" else "a"
    assert yaml.safe_load(out)["services"][other] == before[other]


def test_removing_the_service_that_holds_the_anchor():
    f = loaded(ALIASED_SERVICE)
    new = {"b": copy.deepcopy(f.services["b"])}
    out = render(f, new)
    assert yaml.safe_load(out)["services"] == {"b": {"upstream": "http://a:1"}}


def test_override_next_to_a_merge_key_stays_in_place():
    _, _, out = render_edit(MERGED, "a", upstream="http://new:2")
    assert out == MERGED.replace(
        "  a:\n    <<: *base\n",
        "  a:\n    <<: *base\n    upstream: http://new:2\n",
    )


@pytest.mark.parametrize(
    "fields, override",
    [
        # A merged nested mapping: merges are shallow, so the whole of it.
        ({"timeouts": {"connect_s": 9}}, "    timeouts:\n      connect_s: 9\n"),
        ({"health_path": "/up"}, "    health_path: /up\n"),
    ],
)
def test_a_changed_inherited_field_is_a_local_override(fields, override):
    _, _, out = render_edit(MERGED, "a", **fields)
    # The merge stays; only the override is new.
    assert out == MERGED.replace(
        "  a:\n    <<: *base\n", "  a:\n    <<: *base\n" + override
    )


def test_removing_an_inherited_field_spells_out_the_merge():
    text = MERGED.replace(
        "  a:\n    <<: *base\n", "  a:  # a\n    <<: *base\n    max_waiting: 4  # own\n"
    )
    before, _, out = render_edit(text, "a", health_path=None)
    after = yaml.safe_load(out)
    assert after["services"]["b"] == before["b"]
    assert after["x-base"] == yaml.safe_load(MERGED)["x-base"]
    a = out[out.index("  a:") : out.index("  b:")]
    # A merge can't drop a key: `a` gets its own copy, and keeps its comments.
    assert "<<" not in a and "  a:  # a\n" in a and "max_waiting: 4  # own\n" in a
    assert out.endswith("  b:\n    # b's comment\n    <<: *base\n")


MERGED_WITH_ALIASES = """\
x-env: &env [A, B]
x-base: &base
  upstream: http://shared:1
  health_path: null
  env: *env
  timeouts: &t
    connect_s: 3
services:
  a:
    <<: *base
  b:
    <<: *base
"""


def test_spelling_out_a_merge_keeps_aliases_to_inherited_nodes():
    # Dropping `health_path` spells out `a`'s merge (H8): the anchored nodes it
    # inherited unchanged stay aliases, not copies; nothing else moves.
    before, _, out = render_edit(MERGED_WITH_ALIASES, "a", health_path=None)
    assert yaml.safe_load(out)["services"]["b"] == before["b"]
    a = out[out.index("  a:") : out.index("  b:")]
    assert "<<" not in a and "    env: *env\n" in a and "    timeouts: *t\n" in a
    assert out.startswith(MERGED_WITH_ALIASES[: MERGED_WITH_ALIASES.index("services:")])
    assert out.endswith("  b:\n    <<: *base\n")
    assert "&id" not in out


def test_spelling_out_a_merge_copies_a_changed_inherited_node():
    _, _, out = render_edit(
        MERGED_WITH_ALIASES, "a", health_path=None, timeouts={"connect_s": 9}
    )
    a = out[out.index("  a:") : out.index("  b:")]
    assert "    env: *env\n" in a and "connect_s: 9" in a
    assert yaml.safe_load(out)["x-base"]["timeouts"] == {"connect_s": 3}


# --- audit 2026-12-06, second pass: merge edges, aliased parents -----------------

MERGE_SOURCE = """\
services:
  a: &base
    upstream: http://a:1   # a's upstream
  b:   # b
    <<: *base
    health_path: null   # b has no health path
"""


def test_editing_a_service_other_services_merge():
    # `a` is the merge source of `b`: editing it in place would change `b`.
    before, _, out = render_edit(MERGE_SOURCE, "a", upstream="http://new:2")
    assert yaml.safe_load(out)["services"]["b"] == before["b"]


def test_editing_a_service_that_merges_keeps_the_merge_and_comments():
    _, _, out = render_edit(MERGE_SOURCE, "b", upstream="http://new:2")
    assert out == MERGE_SOURCE + "    upstream: http://new:2\n"


ALIASED_SERVICES = """\
x-services: &svc
  a:
    upstream: http://a:1   # a
  b:
    upstream: http://b:1
services: *svc
"""


def test_editing_under_an_aliased_services_map():
    before, _, out = render_edit(ALIASED_SERVICES, "a", upstream="http://new:2")
    after = yaml.safe_load(out)
    assert after["x-services"] == yaml.safe_load(ALIASED_SERVICES)["x-services"]
    assert after["services"]["b"] == before["b"]
    # The rest is still inherited from the anchor.
    assert out.startswith(ALIASED_SERVICES.removesuffix("services: *svc\n"))
    assert out.endswith("services:\n  <<: *svc\n  a:\n    upstream: http://new:2\n")


def test_removing_a_service_under_an_aliased_services_map():
    f = loaded(ALIASED_SERVICES)
    new = {"a": copy.deepcopy(f.services["a"])}
    after = yaml.safe_load(render(f, new))
    assert after["services"] == new
    assert after["x-services"] == yaml.safe_load(ALIASED_SERVICES)["x-services"]


def test_inherited_override_keeps_the_merge_and_inline_comments():
    text = MERGED.replace(
        "  a:\n    <<: *base\n",
        "  a:   # service a\n    <<: *base\n    max_waiting: 4   # own\n",
    )
    _, _, out = render_edit(text, "a", timeouts={"connect_s": 9})
    assert out == text.replace(
        "    max_waiting: 4   # own\n",
        "    max_waiting: 4   # own\n    timeouts:\n      connect_s: 9\n",
    )


def test_an_aliased_nested_mapping_is_edited_through_its_anchor():
    _, _, out = render_edit(SHARED_NESTED, "a", timeouts={"connect_s": 9})
    assert (
        "  a:\n    upstream: http://a:1\n    timeouts:\n      <<: *t\n      connect_s: 9\n"
        in out
    )


# What `hestia check` (Registry) and the editor (read_config) must agree on.
SHAPES = [
    "services: false\n",
    "services: 0\n",
    "services: ''\n",
    "services: x\n",
    "services: [1]\n",
    "services: []\n",
    "services:\n",
    "services: {}\n",
    "other: 1\n",
    "services: {a: null}\n",
    "services: {a: [1]}\n",
    "services: {1: {upstream: 'http://a:1'}}\n",
    "services: {a: {upstream: 'http://a:1'}}\n",
]


@pytest.mark.parametrize("text", SHAPES)
def test_the_editor_reads_services_as_hestia_check_does(tmp_path, text):
    p = tmp_path / "hestia.yml"
    p.write_text(text)
    try:
        expected = {s.id for s in Registry.load(p, {}).all()}
    except RegistryError:
        expected = None
    try:
        got = set(read_config(p).services)
    except ConfigEditError as e:
        assert e.kind == "invalid_config"
        got = None
    assert got == expected


@pytest.mark.parametrize(
    "upstream, shown",
    [
        ("http://user:secret@a.test:1", "http://***@a.test:1"),
        ("https://token@a.test/x", "https://***@a.test/x"),
        ("http://u:p@q@a.test", "http://***@a.test"),
        ("HTTP:\\\\u:p@a.test", "HTTP:\\\\***@a.test"),
        ("user:secret@a.test:1", "***@a.test:1"),
        ("http://a.test:1/p@th", "http://a.test:1/p@th"),
        ("http://a.test:1", "http://a.test:1"),
    ],
)
def test_the_disk_view_masks_upstream_credentials(upstream, shown):
    [view] = disk_view({"a": {"upstream": upstream}}).values()
    assert view == {"upstream": shown}
    if shown != upstream:
        # Sent back as is, it's still refused: no upstream is changed quietly.
        with pytest.raises(ConfigEditError):
            validate({"a": view}, {})


@pytest.mark.parametrize(
    "upstream",
    [
        ["http://admin:hunter2@a.test"],
        {"url": "http://admin:hunter2@a.test"},
        [{"x": "admin:hunter2@a.test"}],
    ],
)
def test_the_disk_view_redacts_a_malformed_upstream(upstream):
    [view] = disk_view({"a": {"upstream": upstream}}).values()
    assert "hunter2" not in repr(view)
    with pytest.raises(ConfigEditError):
        validate({"a": view}, {})


@pytest.mark.parametrize(
    "before, after",
    [
        ("other: null\nservices: {}\n", "services: {}\n"),
        ("services: {}\n", "other: null\nservices: {}\n"),
    ],
)
def test_the_reread_gate_tells_a_missing_key_from_a_null_one(before, after):
    current = ConfigFile(before.encode(), config_revision(before.encode()), {})
    assert not config_store._faithful(current, {}, after.encode())
    assert config_store._faithful(current, {}, before.encode())


def test_a_cancelled_worker_call_cleans_up_after_the_loop_is_gone():
    release, discarded = threading.Event(), threading.Event()
    made = []

    def fn():
        assert release.wait(5), "never released"
        made.append(object())
        return made[0]

    def discard(result):
        assert result is made[0]
        discarded.set()

    loop = asyncio.new_event_loop()
    try:
        task = loop.create_task(ConfigWorkers().run(fn, discard))
        loop.call_later(0.05, task.cancel)
        with pytest.raises(asyncio.CancelledError):
            loop.run_until_complete(task)
    finally:
        loop.close()
    release.set()  # the worker finishes only now, with no loop to call back
    assert discarded.wait(5)


def test_invalid_file_is_reported(tmp_path):
    p = tmp_path / "hestia.yml"
    for text in ("services: [", "- a\n- b\n", "services: [1, 2]\n"):
        p.write_text(text)
        with pytest.raises(ConfigEditError) as e:
            read_config(p)
        assert e.value.kind == "invalid_config"


def test_missing_file_reads_as_empty(tmp_path):
    f = read_config(tmp_path / "nope.yml")
    assert (f.raw, f.services) == (b"", {})


# --- validation and tiers ------------------------------------------------------


def test_validate_reports_each_bad_service():
    with pytest.raises(ConfigEditError) as e:
        validate(
            {
                "ok": {"upstream": "http://a:1"},
                "Bad_Id": {"upstream": "http://a:1"},
                "typo": {"upstream": "http://a:1", "drvier": "command"},
                "noenv": {
                    "upstream": "http://a:1",
                    "driver": "command",
                    "start": ["a"],
                    "stop": ["b"],
                    "env": ["NOT_SET_ANYWHERE"],
                },
                "withid": {"upstream": "http://a:1", "id": "other"},
            },
            {},
        )
    errors = e.value.extra["errors"]
    assert set(errors) == {"Bad_Id", "typo", "noenv", "withid"}
    assert "NOT_SET_ANYWHERE" in errors["noenv"]
    issues = e.value.extra["issues"]
    assert set(issues) == set(errors)
    assert issues["noenv"][0]["loc"] == ["env"]
    assert issues["withid"] == [{"loc": [], "msg": "`id` is the key, not a field"}]
    assert issues["typo"] == [
        {"loc": ["drvier"], "msg": "Extra inputs are not permitted"}
    ]
    assert [i["loc"] for i in issues["Bad_Id"]] == [[]]


def test_diff_is_semantic():
    old = {"a": {"upstream": "http://a:1", "health_path": "/x"}}
    same = {"a": {"upstream": "http://a:1/", "health_path": "x"}}
    assert diff_services(old, same) == ConfigDiff()
    moved = {"a": {"upstream": "http://a:2", "health_path": "/x", "max_waiting": 3}}
    assert diff_services(old, moved).changed == {"a": ("max_waiting", "upstream")}


def test_diff_of_a_broken_file_service_compares_as_written():
    old = {"a": {"upstream": "http://a:1", "max_waiting": "many"}}
    new = {"a": {"upstream": "http://a:1", "max_waiting": 3}}
    assert diff_services(old, new).changed == {"a": ("max_waiting",)}


@pytest.mark.parametrize(
    ("level", "locked"),
    [
        ("exec", []),
        ("routing", ["cmd.start", "new.driver", "new.start", "new.stop"]),
        (
            "tuning",
            [
                "new",
                "new.upstream",
                "new.driver",
                "new.start",
                "new.stop",
                "gone",
                "cmd.upstream",
                "cmd.start",
            ],
        ),
    ],
)
def test_tiers(level, locked):
    old = {
        "cmd": {
            "upstream": "http://a:1",
            "driver": "command",
            "start": ["a"],
            "stop": ["b"],
        },
        "gone": {"upstream": "http://g:1"},
    }
    new = {
        "cmd": {
            "upstream": "http://a:2",
            "driver": "command",
            "start": ["a2"],
            "stop": ["b"],
            "max_waiting": 3,
        },
        "new": {
            "upstream": "http://n:1",
            "driver": "command",
            "start": ["a"],
            "stop": ["b"],
            "idle_timeout_s": 5,
        },
    }
    diff = diff_services(old, new)
    if not locked:
        check_tiers(diff, new, level)
        return
    with pytest.raises(ConfigEditError) as e:
        check_tiers(diff, new, level)
    assert e.value.kind == "edit_locked"
    assert sorted(e.value.extra["fields"]) == sorted(locked)
    assert e.value.extra["level"] == level


def test_level_off_refuses_everything():
    with pytest.raises(ConfigEditError) as e:
        check_tiers(diff_services({}, {}), {}, "off")
    assert e.value.kind == "edit_locked"


# --- atomic write -------------------------------------------------------------


def test_write_keeps_mode_and_leaves_no_temp_files(tmp_path):
    p = tmp_path / "hestia.yml"
    p.write_text("old")
    os.chmod(p, 0o640)
    staged = stage_write(p, b"new")
    assert p.read_bytes() == b"old"  # staged, not yet renamed
    staged.commit()
    assert p.read_bytes() == b"new"
    assert stat.S_IMODE(p.stat().st_mode) == 0o640
    assert sorted(x.name for x in tmp_path.iterdir()) == ["hestia.yml"]


def test_the_temp_file_has_its_mode_before_it_is_synced(tmp_path, monkeypatch):
    p = tmp_path / "hestia.yml"
    p.write_text("old")
    os.chmod(p, 0o640)
    modes, real = [], os.fsync

    def fsync(fd):
        modes.append(stat.S_IMODE(os.fstat(fd).st_mode))
        real(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    stage_write(p, b"new").discard()
    assert modes == [0o640]


def test_the_write_goes_to_the_resolved_target(tmp_path):
    real = tmp_path / "real.yml"
    real.write_text("old")
    link = tmp_path / "hestia.yml"
    link.symlink_to(real)
    # The caller resolves once (when it reads); staging never resolves again.
    stage_write(link.resolve(), b"new").commit()
    assert link.is_symlink() and real.read_bytes() == b"new"


def test_discarded_write_leaves_nothing(tmp_path):
    p = tmp_path / "hestia.yml"
    p.write_text("old")
    stage_write(p, b"new").discard()
    assert sorted(x.name for x in tmp_path.iterdir()) == ["hestia.yml"]
    assert p.read_text() == "old"
