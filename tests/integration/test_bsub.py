"""Integration tests for bsub against a real daemon."""

import os
import subprocess
import sys
import time
from pathlib import Path

from lsfem.models import DONE, EXIT
from lsfem.store import Store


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
    result = cli("lsfem.cli.bsub", "sleep", "0.1")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Job <1> is submitted to queue <normal>.\n"
    job = job_of(root, 1)
    assert job.command == "sleep 0.1"
    assert wait_finished(root, 1) is not None


def test_bsub_rejects_an_unknown_queue(instance):
    _, cli = instance
    result = cli("lsfem.cli.bsub", "-q", "nosuch", "echo", "hi")
    assert result.returncode == 255
    assert result.stderr == "Queue <nosuch> does not exist. Job not submitted.\n"


def test_bsub_runs_a_script_from_stdin(instance):
    root, cli = instance
    result = cli("lsfem.cli.bsub", stdin="echo hello\n")
    assert result.returncode == 0, result.stderr
    job = wait_finished(root, 1)
    assert job.status == DONE
    assert "hello" in (root / "work" / "jobs" / "1.0" / "stdout").read_text()


def test_bsub_honours_the_job_name_directive(instance):
    root, cli = instance
    result = cli("lsfem.cli.bsub", stdin="#!/bin/sh\n#BSUB -J named\nsleep 0.1\n")
    assert result.returncode == 0, result.stderr
    assert job_of(root, 1).name == "named"


def test_bsub_array_creates_every_element(instance):
    root, cli = instance
    result = cli("lsfem.cli.bsub", "-J", "arr[1-3]%2", "sleep", "0.1")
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
        "lsfem.cli.bsub", "-o", "logs/%J.%I.out", "-e", "logs/%J.%I.err",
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
    result = cli("lsfem.cli.bsub", "-o", "missing/%J.out", "sleep", "0.1")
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
    result = cli("lsfem.cli.bsub", "-M", "64", "sh -c 'ulimit -v'")
    assert result.returncode == 0, result.stderr
    job = wait_finished(root, 1)
    assert job.status == DONE
    assert "65536" in (root / "work" / "jobs" / "1.0" / "stdout").read_text()


def test_bsub_memory_suffixes_convert_to_mb(instance):
    root, cli = instance
    result = cli(
        "lsfem.cli.bsub", "-R", "rusage[mem=512M]", "-M", "1G", "sleep", "0.1"
    )
    assert result.returncode == 0, result.stderr
    job = job_of(root, 1)
    assert job.mem_request_mb == 512
    assert job.mem_limit_mb == 1024


def test_bsub_k_waits_and_returns_the_job_exit_code(instance):
    _, cli = instance
    result = cli("lsfem.cli.bsub", "-K", "sh -c 'exit 7'")
    assert result.returncode == 7
    assert "Job is finished" in result.stderr


def test_bsub_k_returns_zero_for_a_successful_job(instance):
    _, cli = instance
    result = cli("lsfem.cli.bsub", "-K", "sleep", "0.1")
    assert result.returncode == 0, result.stderr


def test_stdout_direct_n_buffers_output_until_the_job_finishes(instance, monkeypatch):
    root, cli = instance
    (root / "logs").mkdir()
    conf = root / "conf" / "lsf.conf"
    conf.write_text(conf.read_text() + "LSB_STDOUT_DIRECT = N\n")
    assert cli("lsfem.admin", "daemon", "restart").returncode == 0
    monkeypatch.chdir(root)
    result = cli("lsfem.cli.bsub", "-o", "logs/x.out", "sh -c 'echo hi; sleep 2'")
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
    assert cli("lsfem.admin", "daemon", "restart").returncode == 0
    result = cli(
        "lsfem.cli.bsub", "-R", "rusage[mem=2]", "-M", "2", "sleep", "0.1"
    )
    assert result.returncode == 0, result.stderr
    job = job_of(root, 1)
    assert job.mem_request_mb == 2048
    assert job.mem_limit_mb == 2048


def test_bsub_k_of_a_job_killed_while_pending_exits_126(instance):
    root, cli = instance
    # Occupy every slot so the -K job has to stay pending.
    assert cli("lsfem.cli.bsub", "-n", "4", "sleep", "30").returncode == 0
    proc = subprocess.Popen(
        [sys.executable, "-m", "lsfem.cli.bsub", "-K", "sleep", "30"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=os.environ.copy(),
    )
    try:
        assert wait_until(
            lambda: (job := job_of(root, 2)) is not None and job.status == "PEND"
        )
        assert cli("lsfem.cli.bkill", "2").returncode == 0
        _, stderr = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.returncode == 126, stderr
