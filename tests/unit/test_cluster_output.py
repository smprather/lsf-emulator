"""Unit tests for the M2 cluster-view output formats."""

from lsf_emulator.hostload import HostLoad, format_size_mb
from lsf_emulator.output import (
    ClusterParams,
    HostRow,
    QueueRow,
    UserRow,
    bhosts_long,
    bhosts_table,
    bparams_all,
    bparams_long,
    bparams_short,
    bqueues_long,
    bqueues_table,
    busers_long,
    busers_table,
    lsid_text,
    lsload_long,
    lsload_table,
    lshosts_long,
    lshosts_table,
)


def tokens(line):
    return line.split()


def test_format_size_mb():
    assert format_size_mb(0) == "0M"
    assert format_size_mb(512) == "512M"
    assert format_size_mb(2048) == "2G"
    assert format_size_mb(1536) == "1536M"
    assert format_size_mb(1024) == "1G"


QUEUE = QueueRow(
    name="normal",
    priority=30,
    max_jobs=None,
    ujob_limit=5,
    pjob_limit=None,
    hjob_limit=8,
    njobs=3,
    pend=1,
    run=2,
    susp=0,
    description="For normal jobs",
    users=("all",),
    hosts=("all",),
)


def test_bqueues_table_columns_and_values():
    lines = bqueues_table([QUEUE]).splitlines()
    assert tokens(lines[0]) == [
        "QUEUE_NAME", "PRIO", "STATUS", "MAX", "JL/U", "JL/P", "JL/H",
        "NJOBS", "PEND", "RUN", "SUSP",
    ]
    assert tokens(lines[1]) == [
        "normal", "30", "Open:Active", "-", "5", "-", "8", "3", "1", "2", "0",
    ]


def test_bqueues_wide_does_not_truncate_a_long_name():
    row = QueueRow(name="a-very-long-queue-name", priority=1)
    wide = bqueues_table([row], wide=True)
    assert "a-very-long-queue-name" in wide
    narrow = bqueues_table([row])
    assert "a-very-long-queue-name" not in narrow


def test_bqueues_long_shows_the_configuration():
    text = bqueues_long([QUEUE])
    assert "QUEUE: normal" in text
    assert "PRIO: 30" in text
    assert "STATUS: Open:Active" in text
    assert "UJOB_LIMIT: 5" in text
    assert "DESCRIPTION: For normal jobs" in text
    assert "USERS: all" in text
    assert "HOSTS: all" in text
    assert "NJOBS: 3" in text


HOST = HostRow(
    name="myhost",
    slots=4,
    memory_mb=4096,
    max_jobs=None,
    njobs=2,
    run=1,
    ssusp=0,
    ususp=1,
    free_slots=2,
)

LOAD = HostLoad(
    r15s=0.5, r1m=0.6, r15m=0.7, ut=15.0, pg=0.0, ls=2, it=85.0, io=3,
    tmp="10G", swp="2G", mem="512M",
)


def test_bhosts_table_columns_and_values():
    lines = bhosts_table([HOST]).splitlines()
    assert tokens(lines[0]) == [
        "HOST_NAME", "STATUS", "JL/U", "MAX", "NJOBS", "RUN", "SSUSP",
        "USUSP", "RSV",
    ]
    # MAX falls back to the slot count when no MXJ is configured.
    assert tokens(lines[1]) == [
        "myhost", "ok", "-", "4", "2", "1", "0", "1", "0",
    ]


def test_bhosts_long_includes_the_scheduling_load():
    text = bhosts_long([HOST], {"myhost": LOAD})
    assert "HOST: myhost" in text
    assert "CURRENT LOAD USED FOR SCHEDULING:" in text
    assert "85.0" not in text  # load values are formatted, not raw floats
    assert "85%" in text


def test_lsload_table_columns_and_values():
    lines = lsload_table([HOST], {"myhost": LOAD}).splitlines()
    assert tokens(lines[0]) == [
        "HOST_NAME", "status", "r15s", "r1m", "r15m", "ut", "pg", "ls",
        "it", "tmp", "swp", "mem",
    ]
    assert tokens(lines[1]) == [
        "myhost", "ok", "0.5", "0.6", "0.7", "15%", "0.0", "2", "85%",
        "10G", "2G", "512M",
    ]


def test_lsload_long_shows_one_host_section():
    text = lsload_long([HOST], {"myhost": LOAD})
    assert "HOST: myhost" in text
    assert "slots" in text
    assert "512M" in text


def test_lshosts_table_columns_and_values():
    lines = lshosts_table([HOST]).splitlines()
    assert tokens(lines[0]) == [
        "HOST_NAME", "type", "model", "cpuf", "ncpus", "maxmem", "maxswp",
        "server", "RESOURCES",
    ]
    row = tokens(lines[1])
    assert row[:2] == ["myhost", "X86_64"]
    assert row[2:] == ["-", "1.0", "4", "4096M", "-", "Yes", "(mg)"]


def test_lshosts_long_labels_each_field():
    text = lshosts_long([HOST])
    assert "HOST: myhost" in text
    assert "NCPUS: 4" in text
    assert "MAXMEM: 4096M" in text


USER = UserRow(user="alice", njobs=3, pend=1, run=2, ssusp=0, ususp=0)


def test_busers_table_columns_and_values():
    lines = busers_table([USER]).splitlines()
    assert tokens(lines[0]) == [
        "USER/GROUP", "JL/P", "MAX", "NJOBS", "PEND", "RUN", "SSUSP",
        "USUSP", "RSV",
    ]
    assert tokens(lines[1]) == [
        "alice", "-", "-", "3", "1", "2", "0", "0", "0",
    ]


def test_busers_long_labels_each_field():
    text = busers_long([USER])
    assert "USER: alice" in text
    assert "NJOBS: 3" in text


def test_lsid_text_is_honest_about_the_emulator():
    assert lsid_text(
        version="0.2.0", cluster_name="test", master_name="myhost"
    ) == (
        "LSF emulator 0.2.0\n"
        "My cluster name is test\n"
        "My master name is myhost"
    )


PARAMS = ClusterParams(
    default_queues="normal",
    mbd_sleep_s=7.0,
    checking_s=7.0,
    accept_interval="1",
    all_params=(
        ("DEFAULT_QUEUE", "normal"),
        ("MBD_SLEEP_TIME", "7"),
        ("JOB_ACCEPT_INTERVAL", "1"),
    ),
)


def test_bparams_short_format():
    assert bparams_short(PARAMS).splitlines() == [
        "Default Queues:  normal",
        "MBD_SLEEP_TIME used for calculations:  7 seconds",
        "Job Checking Interval:  7 seconds",
        "Job Accepting Interval:  7 seconds",
    ]


def test_bparams_long_format():
    text = bparams_long(PARAMS)
    assert "DEFAULT_QUEUE = normal" in text
    assert "MBD_SLEEP_TIME = 7 (seconds)" in text
    assert "SBD_SLEEP_TIME = 7 (seconds)" in text
    assert "JOB_ACCEPT_INTERVAL = 1 (* MBD_SLEEP_TIME)" in text


def test_bparams_all_format():
    assert bparams_all(PARAMS).splitlines() == [
        "    DEFAULT_QUEUE = normal",
        "    MBD_SLEEP_TIME = 7",
        "    JOB_ACCEPT_INTERVAL = 1",
    ]
