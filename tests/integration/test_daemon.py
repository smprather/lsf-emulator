"""Integration tests driving the real daemon through the lsf-emulator admin command."""

import concurrent.futures
import os
import re
import signal
import time
from pathlib import Path

import pytest

from lsf_emulator.client import call
from lsf_emulator.config import Roots
from lsf_emulator.errors import LsfError
from lsf_emulator.store import Store


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # kill(0) also succeeds for zombies, which are dead for our purposes.
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return True
    return stat.rsplit(")", 1)[-1].split()[0] != "Z"


def _read_pid(root) -> int:
    return int((root / "work" / "mbatchd.pid").read_text().strip())


def _read_job(root, job_id: int, index: int = 0):
    store = Store(root / "work" / "state.db")
    try:
        return store.get_job(job_id, index)
    finally:
        store.close()


def _wait_until(predicate, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def _start(cli):
    result = cli("lsf_emulator.admin", "daemon", "start")
    assert result.returncode == 0, result.stderr
    return result


def _stop(cli):
    cli("lsf_emulator.admin", "daemon", "stop")


def test_status_before_start_reports_not_running(root_env, run_cli):
    result = run_cli("lsf_emulator.admin", "daemon", "status")
    assert result.returncode == 1
    assert result.stdout.strip() == "mbatchd is not running"


def test_start_reports_pid_and_creates_socket(root_env, run_cli):
    try:
        result = _start(run_cli)
        pid = _read_pid(root_env)
        assert result.stdout.strip() == f"mbatchd started (pid {pid})"
        assert _pid_alive(pid)
        assert (root_env / "work" / "mbatchd.sock").exists()
    finally:
        _stop(run_cli)


def test_second_start_reports_running_and_keeps_pid(root_env, run_cli):
    try:
        _start(run_cli)
        pid = _read_pid(root_env)
        second = run_cli("lsf_emulator.admin", "daemon", "start")
        assert second.returncode == 0
        assert second.stdout.strip() == f"mbatchd is already running (pid {pid})"
        assert _read_pid(root_env) == pid
    finally:
        _stop(run_cli)


def test_stop_removes_socket_and_pid_file(root_env, run_cli):
    _start(run_cli)
    try:
        result = run_cli("lsf_emulator.admin", "daemon", "stop")
        assert result.returncode == 0
        assert result.stdout.strip() == "mbatchd stopped"
        assert not (root_env / "work" / "mbatchd.sock").exists()
        assert not (root_env / "work" / "mbatchd.pid").exists()
    finally:
        _stop(run_cli)


def test_stop_when_not_running_exits_1(root_env, run_cli):
    result = run_cli("lsf_emulator.admin", "daemon", "stop")
    assert result.returncode == 1
    assert result.stdout.strip() == "mbatchd is not running"


def test_stale_pid_file_does_not_prevent_start(root_env, run_cli):
    work = root_env / "work"
    work.mkdir(parents=True)
    (work / "mbatchd.pid").write_text("999999\n")
    try:
        result = _start(run_cli)
        assert "mbatchd started" in result.stdout
        assert _read_pid(root_env) != 999999
    finally:
        _stop(run_cli)


def test_concurrent_starts_leave_exactly_one_daemon(root_env, run_cli):
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(lambda _: run_cli("lsf_emulator.admin", "daemon", "start"), range(4))
            )
        assert [result.returncode for result in results] == [0, 0, 0, 0]
        pids = set()
        for result in results:
            match = re.search(r"\(pid (\d+)\)", result.stdout)
            assert match, result.stdout
            pids.add(int(match.group(1)))
        # Every starter saw the same daemon, and it is the one in the pid file.
        assert len(pids) == 1
        pid = pids.pop()
        assert _read_pid(root_env) == pid
        assert _pid_alive(pid)
    finally:
        _stop(run_cli)


def test_reset_stops_daemon_and_removes_state(root_env, run_cli):
    _start(run_cli)
    try:
        assert (root_env / "work" / "state.db").exists()
        (root_env / "work" / "jobs").mkdir()
        result = run_cli("lsf_emulator.admin", "reset")
        assert result.returncode == 0
        assert result.stdout.strip() == "State reset."
        assert not (root_env / "work" / "state.db").exists()
        assert not (root_env / "work" / "jobs").exists()
        assert run_cli("lsf_emulator.admin", "daemon", "status").returncode == 1
    finally:
        _stop(run_cli)


def test_instance_fixture_provides_a_running_daemon(instance):
    root, cli = instance
    status = cli("lsf_emulator.admin", "daemon", "status")
    assert status.returncode == 0
    assert status.stdout.strip().startswith("mbatchd is running (pid ")
    shown = cli("lsf_emulator.admin", "config", "show")
    assert "LSF_EMULATOR_HOST_SLOTS = 4" in shown.stdout
    assert "LSF_EMULATOR_HOST_MEMORY_MB = 4096" in shown.stdout
    assert "LSB_SCHED_INTERVAL = 0.05" in shown.stdout


def test_restart_after_a_crash_marks_running_jobs_unknown(
    root_env, run_cli, start_instance
):
    start_instance()
    assert run_cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert _wait_until(lambda: _read_job(root_env, 1).status == "RUN") is not None
    pgid = _read_job(root_env, 1).pgid
    pid = _read_pid(root_env)
    os.kill(pid, signal.SIGKILL)
    assert _wait_until(lambda: not _pid_alive(pid))

    try:
        assert _start(run_cli).returncode == 0
        shown = run_cli("lsf_emulator.cli.bjobs", "-a")
        assert "UNKWN" in shown.stdout

        killed = run_cli("lsf_emulator.cli.bkill", "1")
        assert killed.returncode == 0, killed.stderr
        job = _read_job(root_env, 1)
        assert job.status == "EXIT"
        assert job.reason == "TERM_ADMIN"
        # An UNKWN job's process group may have been recycled: it is not signalled.
        assert _pid_alive(pgid)

        assert run_cli("lsf_emulator.cli.bsub", "sleep", "0.1").returncode == 0
        assert _wait_until(lambda: _read_job(root_env, 2).status == "DONE") is not None
    finally:
        # The crashed daemon left its job process running; clean it up.
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _daemon_pids(marker: str) -> list[int]:
    """Pids whose command line contains ``marker`` (the daemon inherits it)."""
    needle = marker.encode()
    pids = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if needle in cmdline:
            pids.append(int(entry.name))
    return pids


def test_concurrent_client_autostart_starts_one_daemon(root_env, run_cli):
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(lambda _: run_cli("lsf_emulator.cli.bsub", "sleep", "0.1"), range(4))
            )
        assert [result.returncode for result in results] == [0, 0, 0, 0]
        # Every client spawned a candidate daemon at most; only one may survive.
        assert _wait_until(lambda: len(_daemon_pids("lsf_emulator.cli.bsub")) == 1)
        assert _read_pid(root_env) == _daemon_pids("lsf_emulator.cli.bsub")[0]
    finally:
        _stop(run_cli)


def test_instance_directories_and_socket_are_private(root_env, run_cli):
    try:
        _start(run_cli)
        for directory in (
            root_env,
            root_env / "conf",
            root_env / "work",
            root_env / "log",
        ):
            assert directory.stat().st_mode & 0o777 == 0o700, directory
        socket_path = Roots.discover().socket_path()
        assert socket_path.stat().st_mode & 0o777 == 0o600
    finally:
        _stop(run_cli)


def test_status_does_not_create_the_lock_file(root_env, run_cli):
    result = run_cli("lsf_emulator.admin", "daemon", "status")
    assert result.returncode == 1
    assert not (root_env / "work" / "mbatchd.lock").exists()


def test_status_with_a_live_stale_pid_does_not_create_the_lock(root_env, run_cli):
    work = root_env / "work"
    work.mkdir(parents=True)
    (work / "mbatchd.pid").write_text(f"{os.getpid()}\n")
    result = run_cli("lsf_emulator.admin", "daemon", "status")
    assert result.returncode == 1
    assert not (work / "mbatchd.lock").exists()


def test_sigterm_stops_the_daemon_and_terminates_its_job(
    root_env, run_cli, start_instance
):
    start_instance()
    assert run_cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert _wait_until(lambda: _read_job(root_env, 1).status == "RUN") is not None
    pid = _read_pid(root_env)
    os.kill(pid, signal.SIGTERM)
    assert _wait_until(lambda: not _pid_alive(pid))
    assert _read_job(root_env, 1).status == "EXIT"
    assert run_cli("lsf_emulator.admin", "daemon", "status").returncode == 1


def test_version_prints_the_emulator_identity(root_env, run_cli):
    result = run_cli("lsf_emulator.admin", "version")
    assert result.returncode == 0
    assert result.stdout == "lsf-emulator 0.2.0 (LSF emulator)\n"


def test_restart_starts_a_new_pid(root_env, run_cli):
    try:
        _start(run_cli)
        first = _read_pid(root_env)
        result = run_cli("lsf_emulator.admin", "daemon", "restart")
        assert result.returncode == 0, result.stderr
        second = _read_pid(root_env)
        assert second != first
        assert _pid_alive(second)
    finally:
        _stop(run_cli)


def test_unknown_command_tells_the_user_to_restart_an_old_daemon(instance):
    # A daemon older than the client rejects unknown commands; the client
    # must name the remedy instead of leaking the protocol error verbatim.
    root, _cli = instance
    with pytest.raises(LsfError, match="lsf-emulator daemon restart"):
        call(Roots.discover(), "no_such_command", autostart=False)


def test_config_check_reports_a_bad_value(root_env, run_cli):
    conf = root_env / "conf"
    conf.mkdir(parents=True)
    (conf / "lsf.conf").write_text("LSB_SCHED_INTERVAL = fast\n")
    result = run_cli("lsf_emulator.admin", "config", "check")
    assert result.returncode == 255
    assert "LSB_SCHED_INTERVAL" in result.stderr


@pytest.mark.parametrize("args", [[], ["daemon"], ["config"]])
def test_help_prints_usage_and_succeeds(root_env, run_cli, args):
    result = run_cli("lsf_emulator.admin", "--help", *args)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("usage: lsf-emulator")


def test_daemon_help_prints_usage(root_env, run_cli):
    result = run_cli("lsf_emulator.admin", "daemon", "--help")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("usage: lsf-emulator")
