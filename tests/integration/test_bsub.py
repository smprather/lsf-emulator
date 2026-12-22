"""Integration tests for bsub against a real daemon."""

import grp
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lsf_emulator.models import DONE, EXIT, PEND
from lsf_emulator.store import Store


def wait_until(predicate, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def wait_finished(root: Path, job_id: int, index: int = 0):
    def finished():
        store = Store(root / "work" / "state.db")
        try:
            job = store.get_job(job_id, index)
        finally:
            store.close()
        return job if job is not None and job.status in (DONE, EXIT) else None

    return wait_until(finished)


def job_of(root: Path, job_id: int, index: int = 0):
    store = Store(root / "work" / "state.db")
    try:
        return store.get_job(job_id, index)
    finally:
        store.close()


def test_bsub_submits_and_reports_the_job_id(instance):
    root, cli = instance
    result = cli("lsf_emulator.cli.bsub", "sleep", "0.1")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Job <1> is submitted to queue <normal>.\n"
    job = job_of(root, 1)
    assert job.command == "sleep 0.1"
    assert wait_finished(root, 1) is not None


def test_bsub_keeps_a_dash_c_script_as_one_argument(instance):
    root, cli = instance
    result = cli(
        "lsf_emulator.cli.bsub", "-J", "inl",
        "/bin/sh", "-c", 'exec env -i PATH="$PATH" /bin/sh -c "echo ran"',
    )
    assert result.returncode == 0, result.stderr
    job = wait_finished(root, 1)
    assert job.status == DONE
    assert job.command == (
        "/bin/sh -c 'exec env -i PATH=\"$PATH\" /bin/sh -c \"echo ran\"'"
    )
    assert (root / "work" / "jobs" / "1.0" / "stdout").read_text() == "ran\n"


def test_bsub_stores_the_pending_time_limit(instance):
    root, cli = instance
    result = cli("lsf_emulator.cli.bsub", "-ptl", "1:30", "sleep", "30")
    assert result.returncode == 0, result.stderr
    assert job_of(root, 1).pending_limit_s == 5400
    cli("lsf_emulator.cli.bkill", "1")


def test_bmod_sets_and_clears_a_pending_jobs_limit(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "-n", "4", "sleep", "30").returncode == 0
    assert wait_until(lambda: job_of(root, 1).status == "RUN") is not None
    assert cli("lsf_emulator.cli.bsub", "sleep", "1").returncode == 0
    assert wait_until(lambda: job_of(root, 2).status == "PEND") is not None

    assert cli("lsf_emulator.cli.bmod", "-ptl", "2", "2").returncode == 0
    assert job_of(root, 2).pending_limit_s == 120
    assert cli("lsf_emulator.cli.bmod", "-ptln", "2").returncode == 0
    assert job_of(root, 2).pending_limit_s is None

    assert cli("lsf_emulator.cli.bkill", "1").returncode == 0
    assert wait_finished(root, 2) is not None


def test_bsub_rejects_an_unknown_queue(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bsub", "-q", "nosuch", "echo", "hi")
    assert result.returncode == 255
    assert result.stderr == "Queue <nosuch> does not exist. Job not submitted.\n"


def test_bsub_runs_a_script_from_stdin(instance):
    root, cli = instance
    result = cli("lsf_emulator.cli.bsub", stdin="echo hello\n")
    assert result.returncode == 0, result.stderr
    job = wait_finished(root, 1)
    assert job.status == DONE
    assert "hello" in (root / "work" / "jobs" / "1.0" / "stdout").read_text()


def test_bsub_honours_the_job_name_directive(instance):
    root, cli = instance
    result = cli("lsf_emulator.cli.bsub", stdin="#!/bin/sh\n#BSUB -J named\nsleep 0.1\n")
    assert result.returncode == 0, result.stderr
    assert job_of(root, 1).name == "named"


def test_bsub_array_creates_every_element(instance):
    root, cli = instance
    result = cli("lsf_emulator.cli.bsub", "-J", "arr[1-3]%2", "sleep", "0.1")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Job <1> is submitted to queue <normal>.\n"
    store = Store(root / "work" / "state.db")
    try:
        elements = store.list_jobs(ids=[(1, None)])
        assert [job.display_id() for job in elements] == ["1[1]", "1[2]", "1[3]"]
        assert store.array_max_running(1) == 2
    finally:
        store.close()


def test_bsub_expands_file_patterns(instance, monkeypatch):
    root, cli = instance
    monkeypatch.chdir(root)
    logs = root / "logs"
    logs.mkdir()
    result = cli(
        "lsf_emulator.cli.bsub", "-o", "logs/%J.%I.out", "-e", "logs/%J.%I.err",
        "sleep", "0.1",
    )
    assert result.returncode == 0, result.stderr
    job = wait_finished(root, 1)
    assert job.status == DONE
    assert (logs / "1.0.out").exists()
    assert (logs / "1.0.err").exists()


def test_bsub_rejects_an_unreachable_output_directory(instance, monkeypatch):
    root, cli = instance
    monkeypatch.chdir(root)
    result = cli("lsf_emulator.cli.bsub", "-o", "missing/%J.out", "sleep", "0.1")
    assert result.returncode == 255
    assert "No such file or directory" in result.stderr
    assert "Job not submitted." in result.stderr
    store = Store(root / "work" / "state.db")
    try:
        assert store.list_jobs() == []
    finally:
        store.close()


def test_bsub_memory_limit_is_applied(instance):
    root, cli = instance
    result = cli(
        "lsf_emulator.cli.bsub", "-M", "64", "sh", "-c", "ulimit -v"
    )
    assert result.returncode == 0, result.stderr
    job = wait_finished(root, 1)
    assert job.status == DONE
    assert "65536" in (root / "work" / "jobs" / "1.0" / "stdout").read_text()


def test_bsub_memory_suffixes_convert_to_mb(instance):
    root, cli = instance
    result = cli(
        "lsf_emulator.cli.bsub", "-R", "rusage[mem=512M]", "-M", "1G", "sleep", "0.1"
    )
    assert result.returncode == 0, result.stderr
    job = job_of(root, 1)
    assert job.mem_request_mb == 512
    assert job.mem_limit_mb == 1024


def test_bsub_k_waits_and_returns_the_job_exit_code(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bsub", "-K", "sh", "-c", "exit 7")
    assert result.returncode == 7
    assert "Job is finished" in result.stderr


def test_bsub_k_returns_zero_for_a_successful_job(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bsub", "-K", "sleep", "0.1")
    assert result.returncode == 0, result.stderr


def test_stdout_direct_n_buffers_output_until_the_job_finishes(instance, monkeypatch):
    root, cli = instance
    (root / "logs").mkdir()
    conf = root / "conf" / "lsf.conf"
    conf.write_text(conf.read_text() + "LSB_STDOUT_DIRECT = N\n")
    assert cli("lsf_emulator.admin", "daemon", "restart").returncode == 0
    monkeypatch.chdir(root)
    result = cli(
        "lsf_emulator.cli.bsub", "-o", "logs/x.out",
        "sh", "-c", "echo hi; sleep 2",
    )
    assert result.returncode == 0, result.stderr

    final = root / "logs" / "x.out"
    temporary = root / "work" / "jobs" / "1.0" / "stdout.tmp"
    assert wait_until(lambda: temporary.exists() and temporary.read_text() == "hi\n")
    # Buffered: the requested file is only written when the job finishes.
    assert not final.exists() or final.read_text() == ""
    assert wait_finished(root, 1) is not None
    assert final.read_text() == "hi\n"
    assert not temporary.exists()


def test_unit_for_limits_applies_to_job_memory(instance):
    root, cli = instance
    conf = root / "conf" / "lsf.conf"
    conf.write_text(conf.read_text() + "LSF_UNIT_FOR_LIMITS = GB\n")
    assert cli("lsf_emulator.admin", "daemon", "restart").returncode == 0
    result = cli(
        "lsf_emulator.cli.bsub", "-R", "rusage[mem=2]", "-M", "2", "sleep", "0.1"
    )
    assert result.returncode == 0, result.stderr
    job = job_of(root, 1)
    assert job.mem_request_mb == 2048
    assert job.mem_limit_mb == 2048


def test_bsub_k_of_a_job_killed_while_pending_exits_126(instance):
    root, cli = instance
    # Occupy every slot so the -K job has to stay pending.
    assert cli("lsf_emulator.cli.bsub", "-n", "4", "sleep", "30").returncode == 0
    proc = subprocess.Popen(
        [sys.executable, "-m", "lsf_emulator.cli.bsub", "-K", "sleep", "30"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=os.environ.copy(),
    )
    try:
        assert wait_until(
            lambda: (job := job_of(root, 2)) is not None and job.status == "PEND"
        )
        assert cli("lsf_emulator.cli.bkill", "2").returncode == 0
        _, stderr = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.returncode == 126, stderr


@pytest.fixture
def one_slot(root_env, run_cli, start_instance):
    conf = root_env / "conf"
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "lsf.conf").write_text(
        "LSF_EMULATOR_HOST_SLOTS = 1\nLSB_SCHED_INTERVAL = 0.05\n"
    )
    start_instance()
    return root_env, run_cli


def test_sp_orders_dispatch_of_pending_jobs(one_slot):
    root, cli = one_slot
    order = root / "order.txt"
    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert cli(
        "lsf_emulator.cli.bsub", "-sp", "0",
        "sh", "-c", f"echo low >> {order}",
    ).returncode == 0
    assert cli(
        "lsf_emulator.cli.bsub", "-sp", "10",
        "sh", "-c", f"echo high >> {order}",
    ).returncode == 0
    assert wait_until(lambda: job_of(root, 3).status == PEND) is not None

    assert cli("lsf_emulator.cli.bkill", "1").returncode == 0
    assert wait_until(
        lambda: order.exists() and len(order.read_text().splitlines()) == 2
    )
    assert order.read_text().splitlines() == ["high", "low"]


def test_rusage_mem_above_the_host_total_holds_the_job_pending(instance):
    root, cli = instance
    result = cli("lsf_emulator.cli.bsub", "-R", "rusage[mem=999999]", "sleep", "5")
    assert result.returncode == 0, result.stderr
    assert wait_until(lambda: job_of(root, 1).status == PEND) is not None

    shown = cli("lsf_emulator.cli.bjobs", "-l", "1")
    assert "Not enough memory." in shown.stdout


def test_stdin_file_is_the_jobs_input(instance):
    root, cli = instance
    source = root / "in.txt"
    source.write_text("from the input file\n")
    target = root / "out.txt"
    result = cli(
        "lsf_emulator.cli.bsub", "-i", str(source),
        "sh", "-c", f"cat > {target}",
    )
    assert result.returncode == 0, result.stderr
    assert wait_finished(root, 1) is not None
    assert target.read_text() == "from the input file\n"


def test_output_pattern_expands_the_primary_group(instance):
    root, cli = instance
    group = grp.getgrgid(os.getgid()).gr_name
    result = cli(
        "lsf_emulator.cli.bsub", "-o", str(root / "%G-%J.out"), "echo", "hi",
    )
    assert result.returncode == 0, result.stderr
    assert wait_until((root / f"{group}-1.out").exists)
    assert (root / f"{group}-1.out").read_text() == "hi\n"
