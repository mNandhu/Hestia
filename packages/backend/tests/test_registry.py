import pytest

from hestia.services.registry import Registry, RegistryError


def test_loads_services_with_defaults(tmp_path):
    f = tmp_path / "hestia.yml"
    f.write_text(
        "services:\n  ollama:\n    upstream: http://h:11434/\n    health_path: api/tags\n"
    )
    s = Registry.load(f).get("ollama")
    assert s.upstream_base == "http://h:11434"
    assert s.health_path == "/api/tags"
    assert s.timeouts.connect_s == 10 and s.timeouts.read_s == 600


def test_empty_file_is_empty_registry(tmp_path):
    f = tmp_path / "hestia.yml"
    f.write_text("")
    assert Registry.load(f).all() == []


@pytest.mark.parametrize(
    "data, match",
    [
        ({"services": {"Bad_ID": {"upstream": "http://h"}}}, "invalid service id"),
        ({"services": {"a\n": {"upstream": "http://h"}}}, "invalid service id"),
        ({"services": {"a": {"upstream": "http://h", "typo_field": 1}}}, "service 'a'"),
        ({"services": {"a": {"upstream": "not a url"}}}, "service 'a'"),
        ({"services": {"a": {}}}, "service 'a'"),
        ({"services": ["a"]}, "must be a mapping"),
        ({"services": False}, "must be a mapping"),
        ({"services": {"a": ["upstream"]}}, "service 'a': must be a mapping"),
        ({"services": {"a": None}}, "service 'a': must be a mapping"),
    ],
)
def test_rejects_invalid(data, match):
    with pytest.raises(RegistryError, match=match):
        Registry.from_dict(data)


def test_missing_file(tmp_path):
    with pytest.raises(RegistryError, match="not found"):
        Registry.load(tmp_path / "nope.yml")


@pytest.mark.parametrize("services", [{}, [], None])
def test_accepts_empty_services(services):
    assert Registry.from_dict({"services": services}).all() == []


def test_non_mapping_top_level(tmp_path):
    f = tmp_path / "hestia.yml"
    f.write_text("- a\n")
    with pytest.raises(RegistryError, match="top level"):
        Registry.load(f)


def _svc(body: dict, environ: dict | None = None):
    return Registry.from_dict({"services": {"a": body}}, environ or {}).get("a")


@pytest.mark.parametrize(
    "url, match",
    [
        ("http://private-user:private-password@h/base", "credentials"),
        ("http://private-user@h", "credentials"),
        ("http://:private-password@h", "credentials"),
        ("http://@h", "credentials"),
        ("http://h/base?key=value", "query"),
        ("http://h/base?", "query"),
        ("http://h/base#ref", "fragment"),
        ("http://h/base#", "fragment"),
    ],
)
def test_upstream_rejects_credentials_query_and_fragment(url, match):
    with pytest.raises(RegistryError, match=rf"upstream: .*{match}") as exc:
        _svc({"upstream": url})
    assert "private-user" not in str(exc.value)
    assert "private-password" not in str(exc.value)


CMD = {"upstream": "http://h", "driver": "command", "start": ["s"], "stop": ["t"]}


def test_none_driver_defaults():
    s = _svc({"upstream": "http://h"})
    assert s.driver == "none" and not s.has_driver
    assert s.readiness_mode == "http"


def test_command_driver_defaults():
    s = _svc(CMD)
    assert s.has_driver and s.stopped_exit_codes == [3]
    assert s.idle_timeout_s == 900 and s.env == [] and s.ssh_agent is False


def test_null_health_path_defaults_to_tcp_readiness():
    s = _svc({**CMD, "health_path": None})
    assert s.health_path is None and s.readiness_mode == "tcp"


def test_env_names_must_be_set():
    assert _svc({**CMD, "env": ["TOKEN"]}, {"TOKEN": "x"}).env == ["TOKEN"]
    with pytest.raises(RegistryError, match="not set in Hestia's environment: TOKEN"):
        _svc({**CMD, "env": ["TOKEN"]}, {})


@pytest.mark.parametrize(
    "body, match",
    [
        ({"upstream": "http://h", "start": ["x"]}, "only apply with a driver"),
        ({"upstream": "http://h", "idle_timeout_s": 5}, "only apply with a driver"),
        ({**CMD, "stop": None}, "needs stop"),
        ({"upstream": "http://h", "driver": "command"}, "needs start and stop"),
        ({**CMD, "start": []}, "non-empty list"),
        ({**CMD, "start": ["ok", ""]}, "non-empty list"),
        ({**CMD, "readiness": "command"}, "needs a status command"),
        ({**CMD, "health_path": None, "readiness": "http"}, "needs a health_path"),
        ({**CMD, "env": ["HESTIA_API_KEY"]}, "never passed"),
        ({**CMD, "env": ["SSH_AUTH_SOCK"]}, "ssh_agent"),
        ({**CMD, "env": ["1BAD"]}, "env item 0 is not a variable name"),
        ({**CMD, "env": ["TOKEN\n"]}, "env item 0 is not a variable name"),
        ({**CMD, "driver": "semaphore"}, "driver"),
        ({**CMD, "health_ok_status": [99]}, "status codes"),
        ({**CMD, "health_path": "/health\nx"}, "control characters"),
        ({**CMD, "health_path": "/a\tb"}, "control characters"),
        ({**CMD, "health_path": "/x\x7f"}, "control characters"),
    ],
)
def test_rejects_invalid_lifecycle(body, match):
    with pytest.raises(RegistryError, match=match):
        _svc(body, {"HESTIA_API_KEY": "k", "SSH_AUTH_SOCK": "s"})


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ({"idle_command": ["x"]}, "go together"),
        ({"idle_command_after_s": 60}, "go together"),
        ({"idle_command": [], "idle_command_after_s": 60}, "non-empty list"),
        ({"idle_command": ["x"], "idle_command_after_s": 900}, "less than"),
    ],
)
def test_rejects_an_invalid_idle_command(extra, match):
    body = {"upstream": "http://a:1", "driver": "command", "start": ["a"]}
    with pytest.raises(RegistryError, match=match):
        Registry.from_dict({"services": {"a": {**body, "stop": ["b"], **extra}}})


def test_idle_command_works_without_an_idle_stop():
    body = {"upstream": "http://a:1", "driver": "command", "start": ["a"]}
    body |= {"stop": ["b"], "idle_timeout_s": None}
    body |= {"idle_command": ["x"], "idle_command_after_s": 5000}
    assert Registry.from_dict({"services": {"a": body}}).get("a") is not None


def test_registry_error_issues_are_structured_and_the_message_is_unchanged():
    with pytest.raises(RegistryError) as e:
        Registry.from_dict(
            {
                "services": {
                    "a": {
                        "upstream": "http://h",
                        "timeouts": {"read_s": -1},
                        "health_ok_status": [200, "x"],
                    }
                }
            }
        )
    assert str(e.value).startswith("service 'a': health_ok_status.1: ")
    by_loc = {i.loc: i.msg for i in e.value.issues}
    assert by_loc[("timeouts", "read_s")] == "Input should be greater than 0"
    assert ("health_ok_status", "1") in by_loc

    with pytest.raises(RegistryError) as e:
        Registry.from_dict(
            {"services": {"a": {"upstream": "http://h", "start": ["x"]}}}
        )
    assert [i.loc for i in e.value.issues] == [()]  # model-level: no field

    with pytest.raises(RegistryError) as e:
        Registry.from_dict(
            {
                "services": {
                    "a": {
                        "upstream": "http://h",
                        "driver": "command",
                        "start": ["x"],
                        "stop": ["y"],
                        "env": ["NOPE_X"],
                    }
                }
            },
            environ={},
        )
    assert [i.loc for i in e.value.issues] == [("env",)]
