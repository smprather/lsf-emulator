"""End-to-end acceptance: the two longhaul LSF workflows, emulated locally.

The RSM launcher submits one throttled job array whose workers read
``LSB_JOBINDEX`` and write ``%J.%I`` log files. The LSF executor submits a
single job with ``-P -J -n -R span[hosts=1] rusage[mem] -M -W``, polls it with
``bjobs -J``, and cancels with ``bkill``.
"""

import time
from pathlib import Path

from lsf_emulator.store import Store

WORKER = """#!/bin/sh
echo "start $LSB_JOBINDEX $(date +%s%N)" >> "$EVENTS"
sleep 0.1
echo "end $LSB_JOBINDEX $(date +%s%N)" >> "$EVENTS"
"""

JOB = """#!/bin/sh
ulimit -v > limit.txt
echo hello > hello.txt
exit 0
"""


def wait_until(predicate, timeout: float = 60.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    return predicate()


def read_job(root: Path, job_id: int, index: int = 0):
    store = Store(root / "work" / "state.db")
    try:
        return store.get_job(job_id, index)
    finally:
        store.close()


def job_rows(text: str) -> list[list[str]]:
    """The data rows of bjobs output, as split fields."""
    lines = text.splitlines()
    return [line.split() for line in lines[1:]] if lines and lines[0].startswith("JOBID") else []


def test_rsm_array_launcher(instance, monkeypatch):
    root, cli = instance
    monkeypatch.chdir(root)
    (root / "logs").mkdir()
    (root / "worker.sh").write_text(WORKER)
    events = root / "events"
    monkeypatch.setenv("EVENTS", str(events))

    result = cli(
        "lsf_emulator.cli.bsub", "-J", "sim[1-40]%3", "-q", "normal", "-n", "1",
        "-R", "rusage[mem=16]", "-o", "logs/%J.%I.out", "-e", "logs/%J.%I.err",
        "sh", "worker.sh",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Job <1> is submitted to queue <normal>.\n"

    def all_done():
        rows = job_rows(cli("lsf_emulator.cli.bjobs", "-a", "-J", "sim").stdout)
        return rows if rows and all(row[2] not in ("PEND", "RUN") for row in rows) else None

    assert wait_until(all_done) is not None

    lines = events.read_text().splitlines()
    starts = {}
    ends = {}
    for line in lines:
        kind, index, stamp = line.split()
        (starts if kind == "start" else ends)[int(index)] = int(stamp)
    assert sorted(starts) == list(range(1, 41))
    assert sorted(ends) == list(range(1, 41))
    assert all(ends[index] >= starts[index] for index in starts)

    # Never more than three elements at a time.
    points = sorted(
        [(starts[i], 1) for i in starts] + [(ends[i], -1) for i in ends],
        key=lambda point: (point[0], point[1]),
    )
    running = peak = 0
    for _, delta in points:
        running += delta
        peak = max(peak, running)
    assert peak <= 3

    for index in range(1, 41):
        assert (root / "logs" / f"1.{index}.out").exists()
        assert (root / "logs" / f"1.{index}.err").exists()

    history = cli("lsf_emulator.cli.bhist", "-a")
    assert history.returncode == 0, history.stderr
    assert len(history.stdout.splitlines()[2:]) == 40

    # A second array is cancelled wholesale.
    second = cli("lsf_emulator.cli.bsub", "-J", "arr2[1-10]", "sleep", "30")
    assert second.returncode == 0, second.stderr
    assert cli("lsf_emulator.cli.bkill", "2").returncode == 0
    assert wait_until(
        lambda: all(
            (job := read_job(root, 2, index)) is not None and job.status == "EXIT"
            for index in range(1, 11)
        )
    )


def test_lsf_executor_workflow(instance, monkeypatch):
    root, cli = instance
    monkeypatch.chdir(root)
    (root / "logs").mkdir()
    (root / "job.sh").write_text(JOB)

    result = cli(
        "lsf_emulator.cli.bsub", "-q", "normal", "-P", "myproj", "-J", "probe-1",
        "-n", "2", "-R", "span[hosts=1] rusage[mem=1024]", "-M", "1024",
        "-W", "1", "-o", "logs/probe.out", "-e", "logs/probe.err",
        "/bin/sh", "job.sh",
    )
    assert result.returncode == 0, result.stderr

    def finished():
        rows = job_rows(cli("lsf_emulator.cli.bjobs", "-a", "-J", "probe-1").stdout)
        return rows if rows and rows[0][2] == "DONE" else None

    assert wait_until(finished) is not None
    assert "1048576" in (root / "limit.txt").read_text()
    assert (root / "hello.txt").read_text().strip() == "hello"
    assert cli("lsf_emulator.cli.bjobs", "-J", "probe-1").stdout == "No job found\n"

    job = read_job(root, 1)
    assert job.runtime_limit_s == 60
    assert job.mem_request_mb == 1024
    assert job.project == "myproj"

    # Cancellation by ID, the way the executor aborts on timeout.
    assert cli("lsf_emulator.cli.bsub", "-J", "probe-kill", "sleep", "30").returncode == 0
    kill_id = int(cli("lsf_emulator.cli.bjobs", "-J", "probe-kill").stdout.splitlines()[1].split()[0])
    assert cli("lsf_emulator.cli.bkill", str(kill_id)).returncode == 0
    assert wait_until(lambda: read_job(root, kill_id).status == "EXIT")
