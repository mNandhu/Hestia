import json
import sys
import time

import pytest

from hestia import cli
from hestia.services.command_runner import CommandRunner
from hestia.services.driver_base import Observation, OperationError
from hestia.services.driver_command import CommandDriver
from hestia.services.registry import Service


def _driver(tmp_path, *, environ=None, **overrides):
    settings = {
        "id": "test-service",
        "upstream": "http://example.test",
        "driver": "command",
        "start": [sys.executable, "-c", "pass"],
        "stop": [sys.executable, "-c", "pass"],
        **overrides,
    }
    service = Service.model_validate(settings)
    return CommandDriver(
        lambda: service,
        CommandRunner(2, kill_grace_s=0.05),
        cwd=tmp_path,
        environ={} if environ is None else environ,
    )


@pytest.mark.parametrize("purpose", ["start", "stop"])
async def test_lifecycle_error_retains_output_for_authenticated_views(
    tmp_path, purpose
):
    driver = _driver(
        tmp_path,
        **{purpose: [sys.executable, "-c", "print('private-output'); exit(8)"]},
    )
    assert driver.manages_lifecycle
    args = (time.monotonic() + 10,) if purpose == "start" else ()
    with pytest.raises(OperationError) as caught:
        await getattr(driver, purpose)(*args)
    assert caught.value.kind == "command_failed"
    assert caught.value.exit_code == 8
    assert caught.value.output_tail == "private-output\n"
    assert str(caught.value) == f"{purpose} command failed"
    assert caught.value.spawned is True  # it ran: it may have changed things


async def test_a_start_killed_by_a_signal_reports_the_signal(tmp_path):
    # A launcher killed from outside may have launched the service already;
    # the lifecycle tells that apart from a launcher that said no.
    driver = _driver(tmp_path, start=["sh", "-c", "kill -9 $$"])
    with pytest.raises(OperationError) as caught:
        await driver.start(time.monotonic() + 10)
    assert caught.value.kind == "command_failed"
    assert caught.value.exit_code == -9
    assert caught.value.spawned is True


@pytest.mark.parametrize(
    ("code", "stopped_codes", "state"),
    [
        (0, [3], Observation.RUNNING),
        (3, [3], Observation.STOPPED),
        (255, [3], Observation.UNKNOWN),
        (42, [42], Observation.STOPPED),
        (3, [42], Observation.UNKNOWN),
    ],
)
async def test_status_exit_mapping(tmp_path, code, stopped_codes, state):
    driver = _driver(
        tmp_path,
        status=[sys.executable, "-c", f"exit({code})"],
        stopped_exit_codes=stopped_codes,
    )
    result = await driver.status()
    assert result.state == state
    assert result.source == "status"
    assert result.exit_code == code
    assert result.latency_ms > 0


async def test_status_without_command(tmp_path):
    assert await _driver(tmp_path).status() is None


@pytest.mark.parametrize(
    ("command", "detail"),
    [
        ([sys.executable, "-c", "import time; time.sleep(30)"], "command_timeout"),
        (["./absent"], "executable_not_found"),
    ],
)
async def test_status_command_errors_are_unknown(tmp_path, command, detail):
    driver = _driver(tmp_path, status=command, command_timeout_s=0.05)
    result = await driver.status()
    assert result.state == Observation.UNKNOWN
    assert result.source == "status"
    assert result.detail == detail
    assert result.exit_code is None
    assert result.latency_ms > 0


@pytest.mark.parametrize("ssh_agent", [False, True])
async def test_only_allowlisted_environment_reaches_child(tmp_path, ssh_agent):
    base = {
        "PATH": "/bin",
        "HOME": "/home/test",
        "LANG": "C.UTF-8",
        "APP_TOKEN": "token",
    }
    environ = {
        **base,
        "SSH_AUTH_SOCK": "/tmp/test-agent",
        "HESTIA_API_KEY": "private",
        "OTHER": "no",
    }
    expected = {**base, "SSH_AUTH_SOCK": "/tmp/test-agent"} if ssh_agent else base
    driver = _driver(
        tmp_path,
        environ=environ,
        env=["APP_TOKEN"],
        ssh_agent=ssh_agent,
        start=PRINT_ENV,
    )
    environ["APP_TOKEN"] = "changed after construction"  # a snapshot is taken
    assert await child_environment(driver) == expected


async def test_environment_fallbacks(tmp_path):
    env = await child_environment(_driver(tmp_path, ssh_agent=True, start=PRINT_ENV))
    assert set(env) == {"PATH", "HOME", "LANG"}
    assert env["PATH"] == "/usr/local/bin:/usr/bin:/bin"
    assert env["HOME"]
    assert env["LANG"]


# A start that prints its environment and fails: the output tail shows it.
PRINT_ENV = [
    sys.executable,
    "-c",
    "import json, os; print(json.dumps(dict(os.environ))); raise SystemExit(1)",
]


async def child_environment(driver: CommandDriver) -> dict[str, str]:
    """The environment the driver's commands get (start with `PRINT_ENV`)."""
    with pytest.raises(OperationError) as caught:
        await driver.start(time.monotonic() + 10)
    return json.loads(caught.value.output_tail)


def test_check_reports_missing_commands_and_uses_config_directory(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("PATH", str(tmp_path))
    config = tmp_path / "hestia.yml"
    monkeypatch.setenv("HESTIA_CONFIG_FILE", str(config))
    command = tmp_path / "ready"
    command.write_text("#!/bin/sh\nexit 77\n")
    command.chmod(0o755)
    config.write_text(
        "services:\n"
        "  broken:\n"
        "    upstream: http://example.test\n"
        "    driver: command\n"
        "    start: [ansible-playbook]\n"
        "    stop: [./ready]\n"
        "    status: [./no-such-status]\n"
        "  working:\n"
        "    upstream: http://example.test\n"
        "    driver: command\n"
        "    start: [./ready]\n"
        "    stop: [./ready]\n"
        "  proxy-only:\n"
        "    upstream: http://example.test\n"
    )
    assert cli.main(["check"]) == 1
    output = capsys.readouterr()
    assert (
        "service 'broken': start: executable 'ansible-playbook' not found — hint: "
        in output.err
    )
    assert "uv tool install ansible-core" in output.err
    assert (
        "service 'broken': status: executable './no-such-status' not found"
        in output.err
    )
    assert "stop:" not in output.err
    assert "service 'working': ok" in output.out
    assert "service 'proxy-only': ok" in output.out

    config.write_text("services: [")
    assert cli.main(["check"]) == 2
    assert "invalid YAML" in capsys.readouterr().err


def test_check_reports_unusable_explicit_command(tmp_path, monkeypatch, capsys):
    config = tmp_path / "hestia.yml"
    monkeypatch.setenv("HESTIA_CONFIG_FILE", str(config))
    command = tmp_path / "no-execute"
    command.write_text("#!/bin/sh\nexit 0\n")
    command.chmod(0o644)
    config.write_text(
        "services:\n"
        "  broken:\n"
        "    upstream: http://example.test\n"
        "    driver: command\n"
        "    start: [./no-execute]\n"
        "    stop: [/bin/true]\n"
    )
    assert cli.main(["check"]) == 1
    error = capsys.readouterr().err
    assert "service 'broken': start: cannot execute './no-execute'" in error
    assert "hint: None" not in error
