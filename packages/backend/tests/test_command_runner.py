import asyncio
import os
import signal
import sys
import time
from contextlib import suppress
from pathlib import Path

import pytest

from hestia.services.command_runner import (
    CommandRunner,
    _OutputTail,
    find_missing_executable,
)
from hestia.services.driver_base import OperationError

ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin"}
_PYTHON = [sys.executable, "-c"]
_GROUP_SCRIPT = """
import os
import signal
import subprocess
import sys
from pathlib import Path

child = subprocess.Popen(["sleep", "30"])

def terminate(*_):
    child.wait()
    sys.exit(0)

signal.signal(signal.SIGTERM, terminate)
Path(sys.argv[1]).write_text(f"{os.getpid()} {child.pid}")
signal.pause()
"""


def _script(path: Path, contents: str) -> Path:
    path.write_text("#!/bin/sh\n" + contents)
    path.chmod(0o755)
    return path


async def _wait_for_file(path: Path) -> str:
    async with asyncio.timeout(1):
        while True:
            with suppress(FileNotFoundError):
                if contents := path.read_text():
                    return contents
            await asyncio.sleep(0.005)


def _assert_gone(*pids: int) -> None:
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


@pytest.mark.parametrize("exit_code", [0, 7])
async def test_command_result(tmp_path, exit_code):
    _script(
        tmp_path / "command",
        f'test "$(pwd)" = "$1" || exit 99\n'
        "read -r unused && exit 98\n"
        "printf stdout\nprintf stderr >&2\n"
        f"exit {exit_code}\n",
    )
    result = await CommandRunner(2).run(
        ["./command", str(tmp_path)],
        env=ENV,
        cwd=tmp_path,
        timeout_s=1,
        purpose="start",
    )
    assert result.exit_code == exit_code
    assert result.output_tail == "stdoutstderr"
    assert result.duration_ms > 0


async def test_output_is_a_decoded_16_kib_tail(tmp_path):
    result = await CommandRunner(2).run(
        [*_PYTHON, "import os; os.write(1, b'x' * 100_000 + b'\\xffend')"],
        env=ENV,
        cwd=tmp_path,
        timeout_s=1,
        purpose="start",
    )
    assert result.output_tail == "x" * (16 * 1024 - 4) + "\ufffdend"


async def test_timeout_kills_process_group(tmp_path):
    pid_file = tmp_path / "pids"
    with pytest.raises(OperationError) as caught:
        await CommandRunner(2, kill_grace_s=0.1).run(
            [*_PYTHON, "print('started', flush=True)\n" + _GROUP_SCRIPT, str(pid_file)],
            env=ENV,
            cwd=tmp_path,
            timeout_s=1.5,
            purpose="start",
        )
    assert caught.value.kind == "command_timeout"
    assert caught.value.output_tail == "started\n"
    _assert_gone(*map(int, pid_file.read_text().split()))


async def test_timeout_kills_process_that_ignores_term(tmp_path):
    script = _script(tmp_path / "ignore", "trap '' TERM\necho $$\nexec sleep 30\n")
    started = time.monotonic()
    with pytest.raises(OperationError) as caught:
        await CommandRunner(2, kill_grace_s=0.1).run(
            [str(script)], env=ENV, cwd=tmp_path, timeout_s=1.0, purpose="stop"
        )
    assert caught.value.kind == "command_timeout"
    assert time.monotonic() - started >= 1.1
    _assert_gone(int(caught.value.output_tail))


async def test_cancellation_kills_process_group(tmp_path):
    pid_file = tmp_path / "pids"
    task = asyncio.create_task(
        CommandRunner(2, kill_grace_s=0.1).run(
            [*_PYTHON, _GROUP_SCRIPT, str(pid_file)],
            env=ENV,
            cwd=tmp_path,
            timeout_s=2,
            purpose="start",
        )
    )
    try:
        pids = await _wait_for_file(pid_file)
    finally:
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    _assert_gone(*map(int, pids.split()))


async def test_background_launcher_does_not_hold_command_open(tmp_path):
    pid_file = tmp_path / "background"
    script = _script(
        tmp_path / "launch", 'sleep 30 &\necho "$!" > "$1"\necho launched\n'
    )
    started = time.monotonic()
    try:
        result = await CommandRunner(2, kill_grace_s=0.05).run(
            [str(script), str(pid_file)],
            env=ENV,
            cwd=tmp_path,
            timeout_s=0.25,
            purpose="start",
        )
        assert time.monotonic() - started < 1
        assert result.exit_code == 0
        assert result.output_tail == "launched\n"
    finally:
        with suppress(FileNotFoundError, ProcessLookupError):
            os.kill(int(pid_file.read_text()), signal.SIGKILL)


@pytest.mark.parametrize("executable", ["hestia-test-no-such-executable", "./missing"])
async def test_missing_executable(tmp_path, executable):
    with pytest.raises(OperationError) as caught:
        await CommandRunner(2).run(
            [executable], env=ENV, cwd=tmp_path, timeout_s=1, purpose="status"
        )
    assert caught.value.kind == "executable_not_found"
    assert caught.value.hint


def test_ansible_install_hint(tmp_path):
    error = find_missing_executable(
        ["ansible-playbook"], {"PATH": str(tmp_path)}, tmp_path
    )
    assert error is not None
    assert "uv tool install ansible-core" in error.hint


@pytest.mark.parametrize("mode", [0o644, 0o755])
async def test_unusable_executable_file(tmp_path, mode):
    path = tmp_path / "script"
    path.write_text("#!./missing-interpreter\n")
    path.chmod(mode)
    with pytest.raises(OperationError) as caught:
        await CommandRunner(2).run(
            ["./script"], env=ENV, cwd=tmp_path, timeout_s=1, purpose="start"
        )
    assert caught.value.kind == "exec_failed"


async def test_relative_path_lookup_uses_command_cwd(tmp_path):
    _script(tmp_path / "command", "echo found\n")
    env = {"PATH": "."}
    assert find_missing_executable(["command"], env, tmp_path) is None
    result = await CommandRunner(2).run(
        ["command"], env=env, cwd=tmp_path, timeout_s=1, purpose="start"
    )
    assert result.output_tail == "found\n"


async def test_cap_reserves_stop_slot_and_does_not_time_out_waiters(tmp_path):
    runner = CommandRunner(2, kill_grace_s=0.05)
    ready = tmp_path / "ready"
    first = asyncio.create_task(
        runner.run(
            [
                *_PYTHON,
                "import sys, time; open(sys.argv[1], 'w').write('ready'); time.sleep(30)",
                str(ready),
            ],
            env=ENV,
            cwd=tmp_path,
            timeout_s=2,
            purpose="start",
        )
    )
    second = None
    try:
        await _wait_for_file(ready)
        second = asyncio.create_task(
            runner.run(
                ["/bin/true"], env=ENV, cwd=tmp_path, timeout_s=0.1, purpose="status"
            )
        )
        await asyncio.sleep(0.15)
        assert not second.done()
        async with asyncio.timeout(0.3):
            stop = await runner.run(
                ["/bin/true"], env=ENV, cwd=tmp_path, timeout_s=0.1, purpose="stop"
            )
        assert stop.exit_code == 0
        assert not second.done()
    finally:
        first.cancel()
        with suppress(asyncio.CancelledError):
            await first
        if second is not None:
            assert (await second).exit_code == 0


async def test_deadline_clips_the_command_timeout(tmp_path):
    # A start runs under its start budget: the deadline, not the 60 s command
    # timeout, ends it, through the usual SIGTERM -> grace -> SIGKILL.
    runner = CommandRunner(2, kill_grace_s=0.05)
    began = time.monotonic()
    with pytest.raises(OperationError) as e:
        await asyncio.wait_for(
            runner.run(
                ["sleep", "30"],
                env=ENV,
                cwd=tmp_path,
                timeout_s=60,
                purpose="start",
                deadline=began + 0.2,
            ),
            2,
        )
    assert e.value.kind == "command_timeout"
    assert 0.15 < time.monotonic() - began < 1.0


async def test_deadline_bounds_the_wait_for_a_slot(tmp_path):
    runner = CommandRunner(2, kill_grace_s=0.05)  # one non-stop slot
    ready = tmp_path / "ready"
    hog = asyncio.create_task(
        runner.run(
            [
                *_PYTHON,
                "import sys, time; open(sys.argv[1], 'w').write('ready'); time.sleep(30)",
                str(ready),
            ],
            env=ENV,
            cwd=tmp_path,
            timeout_s=60,
            purpose="status",
        )
    )
    try:
        await _wait_for_file(ready)
        began = time.monotonic()
        with pytest.raises(OperationError) as e:
            await asyncio.wait_for(
                runner.run(
                    ["/bin/true"],
                    env=ENV,
                    cwd=tmp_path,
                    timeout_s=60,
                    purpose="start",
                    deadline=began + 0.1,
                ),
                2,
            )
        assert e.value.kind == "command_timeout"
        assert e.value.spawned is False  # it never ran
        assert time.monotonic() - began < 0.5
        # Nothing leaked: the stop slot and the freed slots still work.
        stop = await asyncio.wait_for(
            runner.run(
                ["/bin/true"], env=ENV, cwd=tmp_path, timeout_s=1, purpose="stop"
            ),
            1,
        )
        assert stop.exit_code == 0
    finally:
        hog.cancel()
        with suppress(asyncio.CancelledError):
            await hog
    result = await asyncio.wait_for(
        runner.run(["/bin/true"], env=ENV, cwd=tmp_path, timeout_s=1, purpose="start"),
        1,
    )
    assert result.exit_code == 0


async def test_no_launch_when_the_spawn_task_runs_past_the_deadline(
    tmp_path, monkeypatch
):
    # The loop stalled between scheduling the spawn and running it: by the
    # time the spawn task runs, the deadline has passed. It must not create
    # the process at all (not create it and then end it).
    import hestia.services.command_runner as cr

    real_spawn = cr._spawn
    created = []
    real_exec = asyncio.create_subprocess_exec

    async def counting_exec(*args, **kwargs):
        created.append(args)
        return await real_exec(*args, **kwargs)

    async def delayed_spawn(*args, **kwargs):
        await asyncio.sleep(0.3)  # the stall, before anything is created
        return await real_spawn(*args, **kwargs)

    monkeypatch.setattr(cr, "_spawn", delayed_spawn)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", counting_exec)
    runner = CommandRunner(2, kill_grace_s=0.05)
    done = tmp_path / "done"
    began = time.monotonic()
    with pytest.raises(OperationError) as e:
        await asyncio.wait_for(
            runner.run(
                ["touch", str(done)],
                env=ENV,
                cwd=tmp_path,
                timeout_s=60,
                purpose="start",
                deadline=began + 0.1,
            ),
            2,
        )
    assert e.value.kind == "command_timeout" and e.value.spawned is False
    assert created == []
    assert time.monotonic() - began < 0.6
    assert not done.exists()


async def test_no_launch_when_cancelled_while_the_spawn_task_is_delayed(
    tmp_path, monkeypatch
):
    # Cancelled during the stall, and the spawn task then runs past the
    # deadline: still nothing is created, and the cancellation propagates.
    import hestia.services.command_runner as cr

    real_spawn = cr._spawn
    created = []
    real_exec = asyncio.create_subprocess_exec

    async def counting_exec(*args, **kwargs):
        created.append(args)
        return await real_exec(*args, **kwargs)

    async def delayed_spawn(*args, **kwargs):
        await asyncio.sleep(0.3)
        return await real_spawn(*args, **kwargs)

    monkeypatch.setattr(cr, "_spawn", delayed_spawn)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", counting_exec)
    runner = CommandRunner(2, kill_grace_s=0.05)
    task = asyncio.create_task(
        runner.run(
            ["true"],
            env=ENV,
            cwd=tmp_path,
            timeout_s=60,
            purpose="start",
            deadline=time.monotonic() + 0.1,
        )
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert created == []


async def test_deadline_ends_a_process_whose_spawn_is_reported_late(
    tmp_path, monkeypatch
):
    # The process was created in time, but its creation was reported only
    # after the deadline: it must not get a fresh timer and run to completion.
    # It is ended as soon as it is known, before it can do anything.
    real_exec = asyncio.create_subprocess_exec

    async def slow_exec(*args, **kwargs):
        process = await real_exec(*args, **kwargs)
        await asyncio.sleep(0.3)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", slow_exec)
    runner = CommandRunner(2, kill_grace_s=0.05)
    done = tmp_path / "done"
    began = time.monotonic()
    with pytest.raises(OperationError) as e:
        await asyncio.wait_for(
            runner.run(
                ["sh", "-c", 'sleep 0.5; touch "$1"', "sh", str(done)],
                env=ENV,
                cwd=tmp_path,
                timeout_s=60,
                purpose="start",
                deadline=began + 0.1,
            ),
            2,
        )
    assert e.value.kind == "command_timeout" and e.value.spawned is True
    assert time.monotonic() - began < 0.6
    await asyncio.sleep(0.5)
    assert not done.exists()


async def test_no_launch_once_the_deadline_has_passed(tmp_path):
    runner = CommandRunner(2)
    done = tmp_path / "done"
    with pytest.raises(OperationError) as e:
        await runner.run(
            ["touch", str(done)],
            env=ENV,
            cwd=tmp_path,
            timeout_s=60,
            purpose="start",
            deadline=time.monotonic() - 1,
        )
    assert e.value.kind == "command_timeout" and e.value.spawned is False
    assert not done.exists()


async def test_background_child_survives_after_start_returns(tmp_path):
    """Closing the output pipe would SIGPIPE a daemon that logs to stdout."""
    pid_file = tmp_path / "daemon"
    script = _script(
        tmp_path / "launch",
        '(while true; do echo log; sleep 0.05; done) &\necho "$!" > "$1"\n',
    )
    runner = CommandRunner(2)
    try:
        result = await runner.run(
            [str(script), str(pid_file)],
            env=ENV,
            cwd=tmp_path,
            timeout_s=2,
            purpose="start",
        )
        assert result.exit_code == 0
        await asyncio.sleep(0.8)  # well past the drain; daemon keeps logging
        os.kill(int(pid_file.read_text()), 0)  # still alive
    finally:
        with suppress(FileNotFoundError, ProcessLookupError):
            os.kill(int(pid_file.read_text()), signal.SIGKILL)
        runner.close()


async def test_cancel_after_exit_spares_background_child(tmp_path, monkeypatch):
    """Cancelled during the post-exit drain: the started service must live."""
    pid_file = tmp_path / "daemon"
    script = _script(tmp_path / "launch", 'sleep 30 &\necho "$!" > "$1"\n')
    runner = CommandRunner(2)
    draining = asyncio.Event()

    async def finish(output):
        draining.set()
        await asyncio.Future()  # stay in the drain until the test cancels the runner

    monkeypatch.setattr(_OutputTail, "finish", finish)
    task = asyncio.create_task(
        runner.run(
            [str(script), str(pid_file)],
            env=ENV,
            cwd=tmp_path,
            timeout_s=2,
            purpose="start",
        )
    )
    try:
        await asyncio.wait_for(draining.wait(), 5)
        pid = int(pid_file.read_text())
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        os.kill(pid, 0)  # still alive
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        with suppress(FileNotFoundError, ProcessLookupError, ValueError):
            os.kill(int(pid_file.read_text()), signal.SIGKILL)
        runner.close()
