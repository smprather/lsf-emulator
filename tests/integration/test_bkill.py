"""Integration tests for bkill against a real daemon."""

import signal
import time
from pathlib import Path

import pytest

from lsf_emulator.models import EXIT, RUN, USUSP
from lsf_emulator.store import Store


def wait_until(predicate, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def read_job(root: Path, job_id: int, index: int = 0):
    store = Store(root / "work" / "state.db")
    try:
        return store.get_job(job_id, index)
    finally:
        store.close()


def pid_gone(pid: int) -> bool:
    return not Path(f"/proc/{pid}").exists()


@pytest.fixture
def one_slot(root_env, run_cli, start_instance):
    conf = root_env / "conf"
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "lsf.conf").write_text(
        "LSF_EMULATOR_HOST_SLOTS = 1\nLSB_SCHED_INTERVAL = 0.05\n"
    )
    start_instance()
    return root_env, run_cli


def test_killing_a_running_job_terminates_it(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None
    pgid = read_job(root, 1).pgid

    result = cli("lsf_emulator.cli.bkill", "1")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Job <1> is being terminated\n"

    job = wait_until(lambda: (j := read_job(root, 1)) and j.status == EXIT and j)
    assert job.term_signal == signal.SIGTERM
    assert job.reason == "TERM_ADMIN"
    assert wait_until(lambda: pid_gone(pgid))


def test_killing_reaches_grandchildren(instance):
    root, cli = instance
    pid_file = root / "grandchild.pid"
    assert cli(
        "lsf_emulator.cli.bsub", "sh", "-c",
        f"sleep 30 & echo $! > {pid_file}; wait",
    ).returncode == 0
    assert wait_until(pid_file.exists)
    grandchild = int(pid_file.read_text())
    assert cli("lsf_emulator.cli.bkill", "1").returncode == 0
    assert wait_until(lambda: pid_gone(grandchild))


def test_killing_a_pending_job_prevents_it_from_running(one_slot):
    root, cli = one_slot
    marker = root / "ran"
    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert cli("lsf_emulator.cli.bsub", "touch", str(marker)).returncode == 0
    assert wait_until(lambda: read_job(root, 2).status == "PEND") is not None
    assert cli("lsf_emulator.cli.bkill", "2").returncode == 0
    job = read_job(root, 2)
    assert job.status == EXIT
    assert job.reason == "TERM_ADMIN"
    time.sleep(0.5)
    assert not marker.exists()


def test_stop_and_continue(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None
    assert cli("lsf_emulator.cli.bkill", "-s", "STOP", "1").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == USUSP) is not None
    assert cli("lsf_emulator.cli.bkill", "-s", "CONT", "1").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None


def test_name_queue_and_zero_selectors(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "-J", "named", "sleep", "30").returncode == 0
    assert cli("lsf_emulator.cli.bkill", "-J", "named").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == EXIT) is not None

    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert cli("lsf_emulator.cli.bkill", "-q", "normal", "2").returncode == 0
    assert wait_until(lambda: read_job(root, 2).status == EXIT) is not None

    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert cli("lsf_emulator.cli.bkill", "0").returncode == 0
    assert wait_until(lambda: read_job(root, 3).status == EXIT) is not None


def test_missing_id_is_reported(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bkill", "999")
    assert result.returncode == 1
    assert result.stderr == "Job <999> is not found\n"


def test_bare_bkill_does_not_kill_everything(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None

    result = cli("lsf_emulator.cli.bkill")
    assert result.returncode == 255
    assert result.stderr == "No job ID specified.\n"
    assert read_job(root, 1).status == RUN


def test_bkill_escalates_to_kill_when_term_is_ignored(instance):
    root, cli = instance
    assert cli(
        "lsf_emulator.cli.bsub", stdin="#!/bin/sh\ntrap '' TERM\nsleep 30\n"
    ).returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None

    started = time.monotonic()
    assert cli("lsf_emulator.cli.bkill", "1").returncode == 0
    job = wait_until(
        lambda: (j := read_job(root, 1)) and j.status == EXIT and j,
        timeout=8,
    )
    assert job is not None
    assert job.term_signal == signal.SIGKILL
    assert time.monotonic() - started < 8
