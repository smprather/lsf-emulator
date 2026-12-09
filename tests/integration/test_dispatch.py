"""Integration tests for the daemon's dispatch loop.

Each test seeds jobs straight into the instance's state database before the
daemon starts, then observes state through a second connection while the
daemon runs.
"""

import time
from pathlib import Path

from lsf_emulator.models import DONE, EXIT, PEND, RUN, Job
from lsf_emulator.store import Store


def write_conf(root: Path, text: str) -> None:
    conf = root / "conf"
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "lsf.conf").write_text(text)


def make_job(root: Path, **overrides) -> Job:
    values = dict(
        id=1,
        index=0,
        array_id=None,
        name="job",
        user="me",
        queue="normal",
        project="default",
        status=PEND,
        submit_time=time.time(),
        start_time=None,
        end_time=None,
        exit_code=None,
        term_signal=None,
        slots=1,
        mem_request_mb=0,
        mem_limit_mb=None,
        runtime_limit_s=None,
        command="true",
        cwd=str(root),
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


def seed(root: Path, *jobs: Job, array=None) -> None:
    store = Store(root / "work" / "state.db")
    try:
        if array is not None:
            array_id, name, indices, max_running = array
            store.add_array(array_id, name, indices, max_running, time.time())
        for job in jobs:
            store.add_job(job)
    finally:
        store.close()


def read_jobs(root: Path) -> list[Job]:
    store = Store(root / "work" / "state.db")
    try:
        return store.list_jobs()
    finally:
        store.close()


def read_job(root: Path, job_id: int, index: int = 0) -> Job | None:
    store = Store(root / "work" / "state.db")
    try:
        return store.get_job(job_id, index)
    finally:
        store.close()


def wait_until(predicate, timeout: float = 10.0):
    """Poll until ``predicate`` returns a truthy value, then return it."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def test_two_jobs_both_reach_done(root_env, start_instance):
    write_conf(root_env, "LSF_EMULATOR_HOST_SLOTS = 2\nLSB_SCHED_INTERVAL = 0.05\n")
    seed(root_env, make_job(root_env, id=1, command="sleep 0.1"),
         make_job(root_env, id=2, command="sleep 0.1"))
    start_instance()
    assert wait_until(lambda: all(j.status == DONE for j in read_jobs(root_env)))


def test_second_job_waits_for_slots(root_env, start_instance):
    write_conf(root_env, "LSF_EMULATOR_HOST_SLOTS = 1\nLSB_SCHED_INTERVAL = 0.05\n")
    seed(root_env, make_job(root_env, id=1, command="sleep 0.5"),
         make_job(root_env, id=2, command="sleep 0.1"))
    start_instance()

    def waiting():
        job = read_job(root_env, 2)
        return job if job is not None and job.reason == "Not enough job slots" else None

    job2 = wait_until(waiting)
    assert job2 is not None
    assert job2.status == PEND
    assert wait_until(lambda: read_job(root_env, 2).status == DONE)


def test_failed_job_is_exit_with_its_code(root_env, start_instance):
    write_conf(root_env, "LSB_SCHED_INTERVAL = 0.05\n")
    seed(root_env, make_job(root_env, id=1, command="exit 3"))
    start_instance()

    def finished():
        job = read_job(root_env, 1)
        return job if job is not None and job.status == EXIT else None

    job = wait_until(finished)
    assert job is not None
    assert job.exit_code == 3


def test_runtime_limit_terminates_job(root_env, start_instance):
    write_conf(root_env, "LSB_SCHED_INTERVAL = 0.05\n")
    seed(root_env, make_job(root_env, id=1, command="sleep 30", runtime_limit_s=1))
    start_instance()

    def limited():
        job = read_job(root_env, 1)
        return job if job is not None and job.status == EXIT else None

    job = wait_until(limited)
    assert job is not None
    assert job.reason == "TERM_RUNLIMIT"


def test_array_runs_one_element_at_a_time(root_env, start_instance):
    events = root_env / "events"
    write_conf(root_env, "LSB_SCHED_INTERVAL = 0.05\n")
    command = (
        f'echo "start $(date +%s%N)" >> {events}; '
        "sleep 0.5; "
        f'echo "end $(date +%s%N)" >> {events}'
    )
    jobs = [
        make_job(root_env, id=1, index=index, array_id=1, command=command)
        for index in (1, 2, 3)
    ]
    seed(root_env, *jobs, array=(1, "arr", (1, 2, 3), 1))
    start_instance()

    def throttled():
        job = read_job(root_env, 1, 2)
        return job if job is not None and job.reason == "Max job array elements reached" else None

    assert wait_until(throttled) is not None
    assert wait_until(lambda: all(j.status == DONE for j in read_jobs(root_env)))

    words = events.read_text().split()
    intervals = sorted(
        (int(words[i + 1]), int(words[i + 3])) for i in range(0, len(words), 4)
    )
    assert len(intervals) == 3
    for (_, end), (next_start, _) in zip(intervals, intervals[1:]):
        assert next_start >= end
    # The throttled element starts promptly once the previous one ends.
    assert intervals[1][0] - intervals[0][1] <= 1_000_000_000


def test_daemon_stop_terminates_running_job(root_env, run_cli, start_instance):
    write_conf(root_env, "LSB_SCHED_INTERVAL = 0.05\n")
    seed(root_env, make_job(root_env, id=1, command="sleep 30"))
    start_instance()
    assert wait_until(lambda: read_job(root_env, 1).status == RUN)
    pgid = read_job(root_env, 1).pgid

    result = run_cli("lsf_emulator.admin", "daemon", "stop")
    assert result.returncode == 0, result.stderr

    job = read_job(root_env, 1)
    assert job.status == EXIT
    assert not Path(f"/proc/{pgid}").exists()
