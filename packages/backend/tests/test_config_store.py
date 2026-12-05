"""config_store: revision checks, tiers, faithful round-trip rendering, the
atomic write. The integration through the API is test_config_api_integration."""

import os
import stat

import pytest
import yaml

from hestia.services.config_store import (
    ConfigEditError,
    ConfigFile,
    check_revision,
    check_tiers,
    diff_services,
    read_config,
    render,
    validate,
    write_atomic,
)
from hestia.services.registry import config_revision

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


def test_diff_is_semantic():
    old = {"a": {"upstream": "http://a:1", "health_path": "/x"}}
    same = {"a": {"upstream": "http://a:1/", "health_path": "x"}}
    assert diff_services(old, same).empty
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
    write_atomic(p, b"new")
    assert p.read_bytes() == b"new"
    assert stat.S_IMODE(p.stat().st_mode) == 0o640
    assert sorted(x.name for x in tmp_path.iterdir()) == ["hestia.yml"]


def test_write_goes_through_a_symlink(tmp_path):
    real = tmp_path / "real.yml"
    real.write_text("old")
    link = tmp_path / "hestia.yml"
    link.symlink_to(real)
    write_atomic(link, b"new")
    assert link.is_symlink() and real.read_bytes() == b"new"
