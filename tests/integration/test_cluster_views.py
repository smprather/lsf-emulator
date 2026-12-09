"""Integration tests for the M2 cluster views against a real daemon."""

import getpass
import socket
import time
from pathlib import Path

from lsf_emulator.store import Store

CLUSTER_COMMANDS = ("bqueues", "bhosts", "lsload", "lshosts", "busers", "bparams", "lsid")


def wait_until(predicate, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def read_job(root: Path, job_id: int):
    store = Store(root / "work" / "state.db")
    try:
        return store.get_job(job_id)
    finally:
        store.close()


def write_conf(root: Path, name: str, text: str) -> None:
    path = root / "conf" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def start_custom(root_env, run_cli, start_instance, files) -> None:
    for name, text in files.items():
        write_conf(root_env, name, text)
    start_instance()


FAST_CONF = "LSB_SCHED_INTERVAL = 0.05\n"


def test_bqueues_shows_the_default_queue(instance):
    root, cli = instance
    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == "RUN") is not None
    result = cli("lsf_emulator.cli.bqueues")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].split()[:2] == ["QUEUE_NAME", "PRIO"]
    assert lines[1].split() == [
        "normal", "30", "Open:Active", "-", "-", "-", "-", "1", "0", "1", "0",
    ]


def test_bqueues_long_and_missing_queue(instance):
    _, cli = instance
    shown = cli("lsf_emulator.cli.bqueues", "-l")
    assert shown.returncode == 0
    assert "QUEUE: normal" in shown.stdout
    assert "USERS: all" in shown.stdout
    missing = cli("lsf_emulator.cli.bqueues", "ghost")
    assert missing.returncode == 1
    assert missing.stdout == ""
    assert missing.stderr == "Queue <ghost> does not exist.\n"


def test_bhosts_and_lshosts_describe_this_host(instance):
    _, cli = instance
    hostname = socket.gethostname()
    hosts = cli("lsf_emulator.cli.bhosts")
    assert hosts.returncode == 0, hosts.stderr
    assert hosts.stdout.splitlines()[1].split() == [
        hostname, "ok", "-", "4", "0", "0", "0", "0", "0",
    ]
    shown = cli("lsf_emulator.cli.lshosts")
    assert shown.returncode == 0, shown.stderr
    row = shown.stdout.splitlines()[1].split()
    assert row[0] == hostname
    assert row[4:7] == ["4", "4096M", "-"]
    missing = cli("lsf_emulator.cli.bhosts", "ghosthost")
    assert missing.returncode == 1
    assert missing.stderr == "Host <ghosthost> does not exist.\n"


def test_lsload_reports_this_host(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.lsload")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].split()[:2] == ["HOST_NAME", "status"]
    row = lines[1].split()
    assert row[0] == socket.gethostname()
    assert row[1] == "ok"
    assert len(row) == 12


def test_busers_counts_this_users_jobs(instance):
    root, cli = instance
    me = getpass.getuser()
    before = cli("lsf_emulator.cli.busers")
    assert before.returncode == 0, before.stderr
    assert before.stdout.splitlines()[1].split()[0] == me
    assert cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == "RUN") is not None
    after = cli("lsf_emulator.cli.busers", me)
    row = after.stdout.splitlines()[1].split()
    assert row[0] == me
    assert row[3:6] == ["1", "0", "1"]  # NJOBS PEND RUN
    assert me in cli("lsf_emulator.cli.busers", "all").stdout
    missing = cli("lsf_emulator.cli.busers", "ghostuser")
    assert missing.returncode == 1
    assert missing.stderr == "User <ghostuser> does not exist.\n"


def test_lsid_and_bparams_describe_the_cluster(instance):
    _, cli = instance
    sid = cli("lsf_emulator.cli.lsid")
    assert sid.returncode == 0, sid.stderr
    lines = sid.stdout.splitlines()
    assert lines[0] == "LSF emulator 0.2.0"
    assert lines[1] == "My cluster name is lsf-emulator"
    assert lines[2] == f"My master name is {socket.gethostname()}"
    params = cli("lsf_emulator.cli.bparams")
    assert params.returncode == 0, params.stderr
    assert "Default Queues:  normal" in params.stdout
    assert "MBD_SLEEP_TIME used for calculations:  0.05 seconds" in params.stdout
    assert "DEFAULT_QUEUE = normal" in cli("lsf_emulator.cli.bparams", "-l").stdout
    all_params = cli("lsf_emulator.cli.bparams", "-a")
    assert "    DEFAULT_QUEUE = normal" in all_params.stdout
    assert "    MBD_SLEEP_TIME = 0.05" in all_params.stdout


def test_every_cluster_command_answers_version(instance):
    _, cli = instance
    for command in CLUSTER_COMMANDS:
        result = cli(f"lsf_emulator.cli.{command}", "-V")
        assert result.returncode == 0, (command, result.stderr)
        assert result.stdout == f"{command} 0.2.0 (LSF emulator)\n", command


def test_an_unsupported_option_fails_loudly(instance):
    _, cli = instance
    result = cli("lsf_emulator.cli.bqueues", "-Z")
    assert result.returncode == 255
    assert result.stderr == "Option <-Z> is not supported.\n"


def test_config_check_lists_unknown_lsf_conf_keys(instance):
    root, cli = instance
    conf = root / "conf" / "lsf.conf"
    conf.write_text(conf.read_text() + "BOGUS_KEY = 1\n")
    result = cli("lsf_emulator.admin", "config", "check")
    assert result.returncode == 255
    assert "Unknown lsf.conf key: BOGUS_KEY" in result.stderr
    assert "Configuration OK" not in result.stdout
    shown = cli("lsf_emulator.admin", "config", "show")
    assert "DEFAULT_QUEUE = normal" in shown.stdout
    assert f"HOST {socket.gethostname()}" in shown.stdout


def test_lsb_queues_limits_hold_jobs_pending(root_env, run_cli, start_instance):
    start_custom(
        root_env,
        run_cli,
        start_instance,
        {
            "lsf.conf": (
                "LSF_EMULATOR_HOST_SLOTS = 4\nLSF_EMULATOR_HOST_MEMORY_MB = 4096\n" + FAST_CONF
            ),
            "lsb.queues": (
                "Begin Queue\nQUEUE_NAME = normal\nPRIORITY = 30\n"
                "QJOB_LIMIT = 1\nDESCRIPTION = Capped queue\nEnd Queue\n"
            ),
        },
    )
    assert run_cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert run_cli("lsf_emulator.cli.bsub", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root_env, 1).status == "RUN") is not None

    def pending_reason_shown():
        shown = run_cli("lsf_emulator.cli.bjobs", "-l", "-p")
        return shown.stdout if "Queue job limit reached" in shown.stdout else None

    assert wait_until(pending_reason_shown) is not None
    queues = run_cli("lsf_emulator.cli.bqueues", "normal")
    row = queues.stdout.splitlines()[1].split()
    assert row[7:] == ["2", "1", "1", "0"]  # NJOBS PEND RUN SUSP
    long_shown = run_cli("lsf_emulator.cli.bqueues", "-l", "normal").stdout
    assert "QJOB_LIMIT: 1" in long_shown
    assert "DESCRIPTION: Capped queue" in long_shown


def test_lsb_params_default_queue_routes_submissions(root_env, run_cli, start_instance):
    start_custom(
        root_env,
        run_cli,
        start_instance,
        {
            "lsf.conf": FAST_CONF,
            "lsb.queues": (
                "Begin Queue\nQUEUE_NAME = normal\nEnd Queue\n"
                "Begin Queue\nQUEUE_NAME = idle\nPRIORITY = 5\nEnd Queue\n"
            ),
            "lsb.params": "Begin Parameters\nDEFAULT_QUEUE = idle\nEnd Parameters\n",
        },
    )
    result = run_cli("lsf_emulator.cli.bsub", "sleep", "0.1")
    assert result.returncode == 0, result.stderr
    assert "submitted to queue <idle>" in result.stdout
    shown = run_cli("lsf_emulator.cli.bqueues", "idle")
    assert shown.stdout.splitlines()[1].split()[1] == "5"


def test_queue_users_restricts_who_may_submit(root_env, run_cli, start_instance):
    start_custom(
        root_env,
        run_cli,
        start_instance,
        {
            "lsf.conf": FAST_CONF,
            "lsb.queues": (
                "Begin Queue\nQUEUE_NAME = restricted\nUSERS = otheruser\nEnd Queue\n"
            ),
        },
    )
    result = run_cli("lsf_emulator.cli.bsub", "-q", "restricted", "sleep", "1")
    assert result.returncode == 255
    assert "is not allowed to submit to queue <restricted>" in result.stderr


def test_lsb_hosts_mxj_sizes_the_host(root_env, run_cli, start_instance):
    start_custom(
        root_env,
        run_cli,
        start_instance,
        {
            "lsf.conf": FAST_CONF,
            "lsb.hosts": (
                "Begin Host\nHOST_NAME MXJ\n"
                f"{socket.gethostname()} 2\nEnd Host\n"
            ),
        },
    )
    hosts = run_cli("lsf_emulator.cli.bhosts")
    assert hosts.stdout.splitlines()[1].split()[3] == "2"  # MAX column
    assert run_cli("lsf_emulator.cli.bsub", "-n", "3", "sleep", "30").returncode == 0

    def reason_shown():
        shown = run_cli("lsf_emulator.cli.bjobs", "-l")
        return shown.stdout if "Not enough job slots" in shown.stdout else None

    assert wait_until(reason_shown) is not None
