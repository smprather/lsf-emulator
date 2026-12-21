"""A job still PEND at its pending time limit goes to EXIT."""

import getpass
import time

from lsf_emulator.models import EXIT, PEND, Job
from lsf_emulator.store import Store

BJOBS = "lsf_emulator.cli.bjobs"
BHIST = "lsf_emulator.cli.bhist"


def write_conf(root, text):
    conf = root / "conf"
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "lsf.conf").write_text(text)


def make_job(root, **overrides):
    values = dict(
        id=1, index=0, array_id=None, name="job", user=getpass.getuser(),
        queue="normal", project="default", status=PEND, submit_time=time.time(),
        start_time=None, end_time=None, exit_code=None, term_signal=None,
        slots=1, mem_request_mb=0, mem_limit_mb=None, runtime_limit_s=None,
        command="true", cwd=str(root), stdin_path=None, stdout_path=None,
        stderr_path=None, output_spool="", error_spool="", pgid=None,
        exec_host=None, priority=0, reason="",
    )
    values.update(overrides)
    return Job(**values)


def seed(root, *jobs):
    store = Store(root / "work" / "state.db")
    try:
        for job in jobs:
            store.add_job(job)
    finally:
        store.close()


def read_job(root, job_id):
    store = Store(root / "work" / "state.db")
    try:
        return store.get_job(job_id)
    finally:
        store.close()


def wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def test_pending_limit_expires_a_blocked_job(root_env, run_cli, start_instance):
    write_conf(root_env, "LSF_EMULATOR_HOST_SLOTS = 1\nLSB_SCHED_INTERVAL = 0.05\n")
    seed(root_env, make_job(
        root_env, submit_time=time.time() - 120, slots=2, pending_limit_s=60,
    ))
    start_instance()

    job = wait_until(lambda: (j := read_job(root_env, 1)) and j.status == EXIT and j)
    assert job is not None
    assert job.reason == "pending time limit reached"
    assert job.start_time is None
    assert job.exit_code is None

    shown = run_cli(BJOBS, "-o", "JOBID STAT EXIT_CODE", "1")
    assert shown.stdout.splitlines()[1].split() == ["1", "EXIT", "-"]
    assert "Killed: pending time limit reached." in run_cli(BJOBS, "-l", "1").stdout
    assert "EXIT: pending time limit reached" in run_cli(BHIST, "-l", "1").stdout


def test_queue_pending_limit_and_job_zero_override(root_env, start_instance):
    write_conf(root_env, "LSF_EMULATOR_HOST_SLOTS = 1\nLSB_SCHED_INTERVAL = 0.05\n")
    conf = root_env / "conf"
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "lsb.queues").write_text(
        "Begin Queue\nQUEUE_NAME = normal\nPEND_TIME_LIMIT = 1\nEnd Queue\n"
    )
    now = time.time()
    seed(
        root_env,
        make_job(root_env, id=1, submit_time=now - 120, slots=2),
        make_job(root_env, id=2, submit_time=now - 120, slots=2, pending_limit_s=0),
    )
    start_instance()

    job = wait_until(lambda: (j := read_job(root_env, 1)) and j.status == EXIT and j)
    assert job.reason == "pending time limit reached"
    time.sleep(0.3)
    assert read_job(root_env, 2).status == PEND


def test_pending_limit_expires_before_the_job_can_start(root_env, start_instance):
    write_conf(root_env, "LSF_EMULATOR_HOST_SLOTS = 1\nLSB_SCHED_INTERVAL = 0.05\n")
    seed(root_env, make_job(
        root_env, submit_time=time.time() - 3600, slots=1, pending_limit_s=60,
        command="sleep 1",
    ))
    start_instance()

    time.sleep(0.5)
    job = read_job(root_env, 1)
    assert job.status == EXIT
    assert job.reason == "pending time limit reached"
    assert job.start_time is None
