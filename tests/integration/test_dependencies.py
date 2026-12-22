"""Integration tests for bsub -w dependencies, -cwd and -outdir."""

import time
from pathlib import Path

from lsf_emulator.models import DONE, PEND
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


def test_done_dependency_holds_then_releases(instance):
    root, cli = instance
    marker = root / "after"
    assert cli("lsf_emulator.cli.bsub", "sleep", "2").returncode == 0
    assert cli(
        "lsf_emulator.cli.bsub", "-w", "done(1)", "touch", str(marker)
    ).returncode == 0

    job = read_job(root, 2)
    assert job.status == PEND
    assert job.reason == "Dependency condition not satisfied"
    assert not marker.exists()

    assert wait_until(marker.exists)
    assert wait_until(lambda: read_job(root, 2).status == DONE) is not None


def test_exit_dependency_matches_the_exit_code(instance):
    root, cli = instance
    assert cli(
        "lsf_emulator.cli.bsub", "sh", "-c", "exit 7"
    ).returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == "EXIT") is not None

    marker = root / "ran"
    assert cli(
        "lsf_emulator.cli.bsub", "-w", "exit(1,7)", "touch", str(marker)
    ).returncode == 0
    assert wait_until(marker.exists)


def test_unsatisfied_dependency_stays_pending(instance):
    root, cli = instance
    assert cli(
        "lsf_emulator.cli.bsub", "sh", "-c", "exit 7"
    ).returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == "EXIT") is not None

    assert cli("lsf_emulator.cli.bsub", "-w", "done(1)", "true").returncode == 0
    time.sleep(0.5)
    job = read_job(root, 2)
    assert job.status == PEND
    assert job.reason == "Dependency condition not satisfied"


def test_dependency_on_missing_job_is_rejected(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bsub", "-w", "done(99)", "true")
    assert result.returncode == 255
    assert "Dependency job <99> does not exist" in result.stderr


def test_bad_dependency_syntax_is_rejected(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bsub", "-w", "done(", "true")
    assert result.returncode == 255
    assert "Invalid dependency" in result.stderr


def test_cwd_runs_the_job_in_the_given_directory(instance):
    root, cli = instance
    sub = root / "sub"
    sub.mkdir()
    assert cli(
        "lsf_emulator.cli.bsub", "-cwd", str(sub),
        "sh", "-c", "pwd > where.txt",
    ).returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == DONE) is not None
    assert (sub / "where.txt").read_text().strip() == str(sub)


def test_outdir_names_output_files_by_job_and_index(instance):
    root, cli = instance
    outdir = root / "logs"
    outdir.mkdir()
    assert cli(
        "lsf_emulator.cli.bsub", "-outdir", str(outdir), "echo", "hi"
    ).returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == DONE) is not None
    assert (outdir / "1.0.out").read_text() == "hi\n"


def test_bjobs_long_shows_the_dependency(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert cli("lsf_emulator.cli.bsub", "-w", "done(1)", "true").returncode == 0
    assert wait_until(lambda: read_job(root, 2).status == PEND) is not None

    result = cli("lsf_emulator.cli.bjobs", "-l", "2")
    assert result.returncode == 0, result.stderr
    assert "Dependency <done(1)>" in result.stdout
    assert "Dependency condition not satisfied" in result.stdout
