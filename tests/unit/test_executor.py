"""Unit tests for the local job execution primitives."""

import os
import signal
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from lsf_emulator.errors import LsfError
from lsf_emulator.executor import (
    build_script,
    job_environment,
    parse_signal,
    signal_group,
    spawn,
    wait,
)
from lsf_emulator.models import PEND, Job


def make_job(**overrides):
    values = dict(
        id=1,
        index=0,
        array_id=None,
        name="job",
        user="me",
        queue="normal",
        project="default",
        status=PEND,
        submit_time=0.0,
        start_time=None,
        end_time=None,
        exit_code=None,
        term_signal=None,
        slots=1,
        mem_request_mb=0,
        mem_limit_mb=None,
        runtime_limit_s=None,
        command="true",
        cwd="/tmp",
        stdin_path=None,
        stdout_path=None,
        stderr_path=None,
        output_spool="",
        error_spool="",
        pgid=None,
        exec_host=None,
        priority=0,
        reason="",
    )
    values.update(overrides)
    return Job(**values)


def wait_for(predicate, timeout=2.0):
    """Poll ``predicate`` until true or ``timeout`` seconds elapse."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def spawn_script(tmp_path, command):
    """Write ``command`` as a job script under ``tmp_path`` and spawn it."""
    script = tmp_path / "job.sh"
    script.write_text(build_script(command, str(tmp_path), None))
    stdin_path = tmp_path / "stdin"
    stdin_path.write_text("")
    stdout_path = tmp_path / "stdout"
    stderr_path = tmp_path / "stderr"
    spawned = spawn(
        script,
        dict(os.environ),
        stdin_path=stdin_path,
        stdout_path=stdout_path,
        stderr_path=stderr_path,
    )
    return spawned, stdout_path, stderr_path


def test_build_script_without_memory_limit():
    assert build_script("echo hi", "/tmp/a b", None) == (
        "#!/bin/sh\n"
        "cd -- '/tmp/a b' || exit 126\n"
        "echo hi\n"
    )


def test_build_script_with_memory_limit():
    assert build_script("echo hi", "/tmp", 64) == (
        "#!/bin/sh\n"
        "cd -- /tmp || exit 126\n"
        "ulimit -v 65536 2>/dev/null\n"
        "echo hi\n"
    )


def test_job_environment_sets_lsf_variables():
    base = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/home/me",
        "LSB_JOBID": "999",
        "LSB_JOBINDEX": "7",
        "LSB_QUEUE": "stale",
        "LSB_PARENT_ONLY": "leak",
    }
    job = make_job(
        id=42,
        index=3,
        array_id=42,
        name="probe",
        queue="normal",
        project="myproj",
        slots=4,
        cwd="/work/x",
        stdout_path="/logs/out",
        stderr_path=None,
        output_spool="/spool/out",
        error_spool="/spool/err",
    )
    script_path = Path("/work/.lsf-emulator/42/job.sh")
    env = job_environment(base, job, hostname="h", script_path=script_path)
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["HOME"] == "/home/me"
    assert env["LSB_JOBID"] == "42"
    assert env["LSB_JOBINDEX"] == "3"
    assert env["LSB_JOBNAME"] == "probe"
    assert env["LSB_QUEUE"] == "normal"
    assert env["LSB_PROJECT"] == "myproj"
    assert env["LSB_HOSTS"] == "h h h h"
    assert env["LSB_SUBMIT_HOST"] == "h"
    assert env["LSB_EXEC_HOST"] == "h"
    assert env["LSB_SUBMIT_DIR"] == "/work/x"
    assert env["LSB_JOBFILENAME"] == str(script_path)
    assert env["LSB_OUTPUTFILE"] == "/logs/out"
    assert env["LSB_ERRORFILE"] == "/spool/err"
    assert env["LSB_ARRAY_JOBID"] == "42"
    assert "LSB_PARENT_ONLY" not in env
    assert base["LSB_JOBID"] == "999"


def test_job_environment_omits_array_id_for_plain_job():
    job = make_job(index=0, array_id=None)
    env = job_environment({}, job, hostname="h", script_path=Path("/tmp/job.sh"))
    assert "LSB_ARRAY_JOBID" not in env
    assert env["LSB_HOSTS"] == "h"


def test_spawn_and_wait_capture_output_and_exit_code(tmp_path):
    script = tmp_path / "job.sh"
    script.write_text(
        build_script("echo out; echo err >&2; exit 3", str(tmp_path), None)
    )
    stdin_path = tmp_path / "stdin"
    stdin_path.write_text("input\n")
    stdout_path = tmp_path / "stdout"
    stderr_path = tmp_path / "stderr"
    spawned = spawn(
        script,
        dict(os.environ),
        stdin_path=stdin_path,
        stdout_path=stdout_path,
        stderr_path=stderr_path,
    )
    assert spawned.pgid == spawned.pid
    exit = wait(spawned.pid)
    assert exit.exit_code == 3
    assert exit.term_signal is None
    assert exit.cpu_s >= 0
    assert exit.maxrss_kb > 0
    assert stdout_path.read_text() == "out\n"
    assert stderr_path.read_text() == "err\n"


def test_signal_group_terminates_job(tmp_path):
    spawned, _, _ = spawn_script(tmp_path, "echo started > started\nsleep 30")
    assert wait_for((tmp_path / "started").exists)
    signal_group(spawned.pid, signal.SIGTERM)
    exit = wait(spawned.pid)
    assert exit.term_signal == signal.SIGTERM
    assert exit.exit_code is None


def test_signal_group_kills_grandchild(tmp_path):
    spawned, _, _ = spawn_script(
        tmp_path,
        "sleep 30 &\necho $! > grandchild.pid\nwait",
    )
    grandchild_file = tmp_path / "grandchild.pid"
    assert wait_for(grandchild_file.exists)
    grandchild = int(grandchild_file.read_text())
    assert grandchild != spawned.pid
    assert Path(f"/proc/{grandchild}").exists()
    signal_group(spawned.pid, signal.SIGTERM)
    exit = wait(spawned.pid)
    assert exit.term_signal == signal.SIGTERM
    assert wait_for(lambda: not Path(f"/proc/{grandchild}").exists())


def test_wait_reaps_the_right_child_from_concurrent_threads(tmp_path):
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()
    first, _, _ = spawn_script(first_dir, "sleep 0.15; exit 1")
    second, _, _ = spawn_script(second_dir, "exit 2")
    with ThreadPoolExecutor(max_workers=2) as pool:
        first_wait = pool.submit(wait, first.pid)
        second_wait = pool.submit(wait, second.pid)
    assert first_wait.result().exit_code == 1
    assert second_wait.result().exit_code == 2


def test_signal_group_raises_when_group_is_gone(tmp_path):
    spawned, _, _ = spawn_script(tmp_path, "exit 0")
    assert wait(spawned.pid).exit_code == 0
    with pytest.raises(ProcessLookupError):
        signal_group(spawned.pid, 0)


def test_parse_signal_names_are_case_insensitive():
    assert parse_signal("term") == signal.SIGTERM
    assert parse_signal("KILL") == signal.SIGKILL
    assert parse_signal("Stop") == signal.SIGSTOP
    assert parse_signal("cont") == signal.SIGCONT


def test_parse_signal_numeric():
    assert parse_signal("9") == 9


def test_parse_signal_rejects_unknown():
    with pytest.raises(LsfError) as excinfo:
        parse_signal("nope")
    assert str(excinfo.value) == "Unknown signal nope."
