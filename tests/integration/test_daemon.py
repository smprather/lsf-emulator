"""Integration tests driving the real daemon through the lsfem admin command."""

import concurrent.futures
import os
import re


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_pid(root) -> int:
    return int((root / "work" / "mbatchd.pid").read_text().strip())


def _start(cli):
    result = cli("lsfem.admin", "daemon", "start")
    assert result.returncode == 0, result.stderr
    return result


def _stop(cli):
    cli("lsfem.admin", "daemon", "stop")


def test_status_before_start_reports_not_running(root_env, run_cli):
    result = run_cli("lsfem.admin", "daemon", "status")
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
        second = run_cli("lsfem.admin", "daemon", "start")
        assert second.returncode == 0
        assert second.stdout.strip() == f"mbatchd is already running (pid {pid})"
        assert _read_pid(root_env) == pid
    finally:
        _stop(run_cli)


def test_stop_removes_socket_and_pid_file(root_env, run_cli):
    _start(run_cli)
    try:
        result = run_cli("lsfem.admin", "daemon", "stop")
        assert result.returncode == 0
        assert result.stdout.strip() == "mbatchd stopped"
        assert not (root_env / "work" / "mbatchd.sock").exists()
        assert not (root_env / "work" / "mbatchd.pid").exists()
    finally:
        _stop(run_cli)


def test_stop_when_not_running_exits_1(root_env, run_cli):
    result = run_cli("lsfem.admin", "daemon", "stop")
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
                pool.map(lambda _: run_cli("lsfem.admin", "daemon", "start"), range(4))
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
        result = run_cli("lsfem.admin", "reset")
        assert result.returncode == 0
        assert result.stdout.strip() == "State reset."
        assert not (root_env / "work" / "state.db").exists()
        assert not (root_env / "work" / "jobs").exists()
        assert run_cli("lsfem.admin", "daemon", "status").returncode == 1
    finally:
        _stop(run_cli)


def test_instance_fixture_provides_a_running_daemon(instance):
    root, cli = instance
    status = cli("lsfem.admin", "daemon", "status")
    assert status.returncode == 0
    assert status.stdout.strip().startswith("mbatchd is running (pid ")
    shown = cli("lsfem.admin", "config", "show")
    assert "LSFEM_HOST_SLOTS = 4" in shown.stdout
    assert "LSFEM_HOST_MEMORY_MB = 4096" in shown.stdout
    assert "LSB_SCHED_INTERVAL = 0.05" in shown.stdout
