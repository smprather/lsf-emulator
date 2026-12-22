import os
import re
import socket
from pathlib import Path

import pytest

from lsf_emulator.config import (
    DEFAULT_QUEUE,
    QueueConfig,
    Roots,
    load_settings,
    memory_to_mb,
    parse_lsf_conf,
    parse_lsb_hosts,
    parse_lsb_params,
    parse_lsb_queues,
    parse_minutes,
    write_default_config,
)
from lsf_emulator.errors import LsfError


def test_discover_defaults():
    roots = Roots.discover({})
    assert roots.root == Path.home() / ".lsf-emulator"
    assert roots.conf == roots.root / "conf"
    assert roots.work == roots.root / "work"
    assert roots.log == roots.root / "log"


def test_discover_prefers_emulator_root_over_lsf_envdir():
    roots = Roots.discover({"LSF_EMULATOR_ROOT": "/x", "LSF_ENVDIR": "/y"})
    assert roots.root == Path("/x")
    assert roots.conf == Path("/x/conf")
    assert roots.work == Path("/x/work")
    assert roots.log == Path("/x/log")


def test_discover_uses_lsf_envdir_when_emulator_root_is_unset():
    roots = Roots.discover({"LSF_ENVDIR": "/y"})
    assert roots.root == Path.home() / ".lsf-emulator"
    assert roots.conf == Path("/y")


def test_discover_expands_user_in_environment_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    roots = Roots.discover({"LSF_EMULATOR_ROOT": "~/root"})
    assert roots.root == tmp_path / "root"
    assert roots.conf == tmp_path / "root" / "conf"
    roots = Roots.discover({"LSF_ENVDIR": "~/conf"})
    assert roots.conf == tmp_path / "conf"


def test_discover_does_not_resolve_paths():
    roots = Roots.discover({"LSF_EMULATOR_ROOT": "/x/../y"})
    assert roots.root == Path("/x/../y")
    assert str(roots.root) == "/x/../y"


def test_socket_path_lives_in_work_dir():
    roots = Roots.discover({"LSF_EMULATOR_ROOT": "/x"})
    assert roots.socket_path() == Path("/x/work/mbatchd.sock")


def test_socket_path_falls_back_to_tmp_when_too_long():
    root = "/" + "a" * 139
    assert len(root) == 140
    roots = Roots.discover({"LSF_EMULATOR_ROOT": root})
    path = roots.socket_path()
    assert path.parent == Path("/tmp")
    assert re.fullmatch(rf"lsf-emulator-{os.getuid()}-[0-9a-f]{{8}}\.sock", path.name)
    assert len(str(path)) < 100
    # The fallback is deterministic for a given root.
    assert roots.socket_path() == path


def test_work_paths():
    roots = Roots.discover({"LSF_EMULATOR_ROOT": "/x"})
    assert roots.state_db == Path("/x/work/state.db")
    assert roots.pid_file == Path("/x/work/mbatchd.pid")
    assert roots.lock_file == Path("/x/work/mbatchd.lock")
    assert roots.startup_lock == Path("/x/work/startup.lock")
    assert roots.jobs_dir == Path("/x/work/jobs")


def test_ensure_creates_conf_work_and_log(tmp_path):
    roots = Roots.discover({"LSF_EMULATOR_ROOT": str(tmp_path / "root")})
    roots.ensure()
    assert roots.conf.is_dir()
    assert roots.work.is_dir()
    assert roots.log.is_dir()


def test_parse_lsf_conf_ignores_comments_and_blank_lines():
    assert parse_lsf_conf("# c\nA = 1\n\nB=two\n") == {"A": "1", "B": "two"}


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [
        (2048, "MB", 2048),
        (2, "GB", 2048),
        (1048576, "KB", 1024),
        (1, "TB", 1024 * 1024),
        (1, "KB", 1),  # rounded up, as LSF rounds converted values up
        (0.5, "GB", 512),
    ],
)
def test_memory_to_mb(value, unit, expected):
    assert memory_to_mb(value, unit) == expected


def test_load_settings_defaults(tmp_path):
    roots = Roots.discover({"LSF_EMULATOR_ROOT": str(tmp_path / "root")})
    settings = load_settings(roots)
    assert settings.cluster_name == "lsf-emulator"
    assert settings.unit_for_limits == "MB"
    assert settings.stdout_direct is True
    assert settings.sched_interval == 1.0
    assert DEFAULT_QUEUE == "normal"
    assert settings.queues == (QueueConfig(name="normal", priority=30),)
    assert len(settings.hosts) == 1
    host = settings.host()
    assert host is settings.hosts[0]
    assert host.name == socket.gethostname()
    assert host.slots == (os.cpu_count() or 1)
    assert host.memory_mb > 0


def test_settings_lookups(tmp_path):
    settings = load_settings(Roots.discover({"LSF_EMULATOR_ROOT": str(tmp_path)}))
    assert settings.queue("normal") is settings.queues[0]
    assert settings.queue("missing") is None


def test_load_settings_reads_lsf_conf(tmp_path):
    roots = Roots.discover({"LSF_EMULATOR_ROOT": str(tmp_path)})
    roots.ensure()
    (roots.conf / "lsf.conf").write_text(
        "LSF_CLUSTER_NAME = test\n"
        "LSF_UNIT_FOR_LIMITS = GB\n"
        "LSB_STDOUT_DIRECT = N\n"
        "LSB_SCHED_INTERVAL = 0.5\n"
        "LSF_EMULATOR_HOST_SLOTS = 3\n"
        "LSF_EMULATOR_HOST_MEMORY_MB = 2048\n"
    )
    settings = load_settings(roots)
    assert settings.cluster_name == "test"
    assert settings.unit_for_limits == "GB"
    assert settings.stdout_direct is False
    assert settings.sched_interval == 0.5
    host, = settings.hosts
    assert (host.name, host.slots, host.memory_mb) == (socket.gethostname(), 3, 2048)
    assert host.host_type == (os.uname().machine.upper() or "X86_64")
    assert host.ncpus == (os.cpu_count() or 1)


def test_load_settings_ignores_unknown_keys(tmp_path):
    roots = Roots.discover({"LSF_EMULATOR_ROOT": str(tmp_path)})
    roots.ensure()
    (roots.conf / "lsf.conf").write_text("LSF_CLUSTER_NAME = test\nNOT_A_KEY = 1\n")
    assert load_settings(roots).cluster_name == "test"


def test_load_settings_creates_nothing(tmp_path):
    root = tmp_path / "root"
    load_settings(Roots.discover({"LSF_EMULATOR_ROOT": str(root)}))
    assert not root.exists()


def test_write_default_config_creates_lsf_conf(tmp_path):
    roots = Roots.discover({"LSF_EMULATOR_ROOT": str(tmp_path / "root")})
    write_default_config(roots)
    path = roots.conf / "lsf.conf"
    assert path.is_file()
    assert "LSF_CLUSTER_NAME" in path.read_text()


def test_default_config_round_trips(tmp_path):
    roots = Roots.discover({"LSF_EMULATOR_ROOT": str(tmp_path / "root")})
    write_default_config(roots)
    settings = load_settings(roots)
    assert settings.cluster_name == "lsf-emulator"
    assert settings.unit_for_limits == "MB"
    assert settings.stdout_direct is True
    assert settings.sched_interval == 1.0


def test_write_default_config_does_not_overwrite(tmp_path):
    roots = Roots.discover({"LSF_EMULATOR_ROOT": str(tmp_path / "root")})
    write_default_config(roots)
    path = roots.conf / "lsf.conf"
    path.write_text("LSF_CLUSTER_NAME = edited\n")
    write_default_config(roots)
    assert path.read_text() == "LSF_CLUSTER_NAME = edited\n"


def test_load_settings_rejects_invalid_sched_interval(tmp_path):
    roots = Roots.discover({"LSF_EMULATOR_ROOT": str(tmp_path)})
    roots.ensure()
    (roots.conf / "lsf.conf").write_text("LSB_SCHED_INTERVAL = fast\n")
    with pytest.raises(LsfError, match="LSB_SCHED_INTERVAL"):
        load_settings(roots)


def write_conf(tmp_path, text: str) -> Roots:
    roots = Roots.discover({"LSF_EMULATOR_ROOT": str(tmp_path)})
    roots.ensure()
    (roots.conf / "lsf.conf").write_text(text)
    return roots


def test_load_settings_rejects_an_unknown_boolean(tmp_path):
    roots = write_conf(tmp_path, "LSB_STDOUT_DIRECT = maybe\n")
    with pytest.raises(LsfError, match="LSB_STDOUT_DIRECT"):
        load_settings(roots)


def test_load_settings_accepts_every_documented_boolean(tmp_path):
    for text, expected in (
        ("Y", True), ("yes", True), ("TRUE", True), ("1", True),
        ("n", False), ("No", False), ("false", False), ("0", False),
    ):
        roots = write_conf(tmp_path, f"LSB_STDOUT_DIRECT = {text}\n")
        assert load_settings(roots).stdout_direct is expected, text


@pytest.mark.parametrize("value", ["0", "-1", "inf", "nan"])
def test_load_settings_rejects_a_non_finite_or_non_positive_interval(
    tmp_path, value
):
    roots = write_conf(tmp_path, f"LSB_SCHED_INTERVAL = {value}\n")
    with pytest.raises(LsfError, match="LSB_SCHED_INTERVAL"):
        load_settings(roots)


def test_load_settings_rejects_an_unknown_memory_unit(tmp_path):
    roots = write_conf(tmp_path, "LSF_UNIT_FOR_LIMITS = XB\n")
    with pytest.raises(LsfError, match="LSF_UNIT_FOR_LIMITS"):
        load_settings(roots)


@pytest.mark.parametrize("key", ["LSF_EMULATOR_HOST_SLOTS", "LSF_EMULATOR_HOST_MEMORY_MB"])
def test_load_settings_rejects_non_positive_resources(tmp_path, key):
    roots = write_conf(tmp_path, f"{key} = 0\n")
    with pytest.raises(LsfError, match=key):
        load_settings(roots)


def test_unreadable_lsf_conf_raises_lsf_error(tmp_path, monkeypatch):
    roots = write_conf(tmp_path, "LSF_CLUSTER_NAME = x\n")
    path = roots.conf / "lsf.conf"
    real_read_text = Path.read_text

    def read_text(self, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "Permission denied", str(path))
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    with pytest.raises(LsfError, match="lsf.conf"):
        load_settings(roots)


def test_parse_lsb_queues_reads_a_block():
    text = (
        "Begin Queue\n"
        "QUEUE_NAME = normal\n"
        "PRIORITY = 30\n"
        "DESCRIPTION = For normal jobs #1\n"
        "QJOB_LIMIT = 60 # job limit of the queue\n"
        "UJOB_LIMIT = 5\n"
        "USERS = all\n"
        "HOSTS = all\n"
        "End Queue\n"
        "Begin Queue\n"
        "QUEUE_NAME = long\n"
        "PRIORITY = 10\n"
        "MAX_JOBS = 100\n"
        "End Queue\n"
    )
    assert parse_lsb_queues(text) == (
        QueueConfig(
            name="normal",
            priority=30,
            description="For normal jobs #1",
            hosts=("all",),
            users=("all",),
            qjob_limit=60,
            ujob_limit=5,
        ),
        QueueConfig(name="long", priority=10, max_jobs=100),
    )


def test_parse_minutes_accepts_hour_minute_and_plain_minutes():
    assert parse_minutes("90") == 90
    assert parse_minutes("1:30") == 90
    assert parse_minutes("0") == 0
    with pytest.raises(ValueError):
        parse_minutes("1:2:3")
    with pytest.raises(ValueError):
        parse_minutes("-1")


def test_parse_lsb_queues_reads_a_pending_time_limit():
    (queue,) = parse_lsb_queues(
        "Begin Queue\nQUEUE_NAME = q\nPEND_TIME_LIMIT = 1:30\nEnd Queue\n"
    )
    assert queue.pend_time_limit_s == 5400


def test_parse_lsb_queues_rejects_a_bad_pending_time_limit():
    with pytest.raises(LsfError, match="PEND_TIME_LIMIT"):
        parse_lsb_queues(
            "Begin Queue\nQUEUE_NAME = q\nPEND_TIME_LIMIT = soon\nEnd Queue\n"
        )


def test_parse_lsb_queues_unlimited_limits_mean_none():
    text = (
        "Begin Queue\nQUEUE_NAME = q\nQJOB_LIMIT = -\nUJOB_LIMIT = ()\n"
        "MAX_JOBS = 0\nEnd Queue\n"
    )
    (queue,) = parse_lsb_queues(text)
    assert queue.qjob_limit is None
    assert queue.ujob_limit is None
    assert queue.max_jobs is None
    assert queue.priority == 30


def test_parse_lsb_queues_rejects_a_block_without_a_name():
    with pytest.raises(LsfError, match="QUEUE_NAME"):
        parse_lsb_queues("Begin Queue\nPRIORITY = 1\nEnd Queue\n")


def test_parse_lsb_queues_rejects_duplicate_names():
    text = (
        "Begin Queue\nQUEUE_NAME = q\nEnd Queue\n"
        "Begin Queue\nQUEUE_NAME = q\nEnd Queue\n"
    )
    with pytest.raises(LsfError, match="Duplicate queue"):
        parse_lsb_queues(text)


def test_parse_lsb_queues_rejects_an_unterminated_block():
    with pytest.raises(LsfError, match="End Queue"):
        parse_lsb_queues("Begin Queue\nQUEUE_NAME = q\n")


def test_parse_lsb_queues_rejects_a_bad_limit():
    text = "Begin Queue\nQUEUE_NAME = q\nQJOB_LIMIT = many\nEnd Queue\n"
    with pytest.raises(LsfError, match="QJOB_LIMIT"):
        parse_lsb_queues(text)


def test_parse_lsb_hosts_maps_columns_by_the_header_row():
    text = (
        "Begin Host\n"
        "HOST_NAME MXJ JL/U r1m DISPATCH_WINDOW # Keywords\n"
        f"{socket.gethostname()} 7 - 3.5/4.5 ()\n"
        "default ! () () ()\n"
        "End Host\n"
    )
    rows = parse_lsb_hosts(text)
    by_name = dict(rows)
    assert by_name[socket.gethostname()]["MXJ"] == "7"
    assert by_name[socket.gethostname()]["JL/U"] == "-"
    assert by_name["default"]["MXJ"] == "!"


def test_parse_lsb_params_strips_comments():
    text = (
        "Begin Parameters\n"
        "DEFAULT_QUEUE = normal idle #default job queue name\n"
        "MBD_SLEEP_TIME = 10\n"
        "JOB_ACCEPT_INTERVAL = 1 #interval for any host to accept a job\n"
        "End Parameters\n"
    )
    assert parse_lsb_params(text) == {
        "DEFAULT_QUEUE": "normal idle",
        "MBD_SLEEP_TIME": "10",
        "JOB_ACCEPT_INTERVAL": "1",
    }


def write_files(tmp_path, **files):
    roots = Roots.discover({"LSF_EMULATOR_ROOT": str(tmp_path)})
    roots.ensure()
    for name, text in files.items():
        (roots.conf / name).write_text(text)
    return roots


def test_load_settings_reads_lsb_queues(tmp_path):
    roots = write_files(
        tmp_path,
        **{
            "lsb.queues": (
                "Begin Queue\nQUEUE_NAME = idle\nPRIORITY = 5\n"
                "UJOB_LIMIT = 2\nEnd Queue\n"
            )
        },
    )
    settings = load_settings(roots)
    assert settings.queues == (QueueConfig(name="idle", priority=5, ujob_limit=2),)
    # No `normal` queue and no DEFAULT_QUEUE: the first queue is the default.
    assert settings.default_queue == "idle"


def test_load_settings_defaults_to_the_normal_queue(tmp_path):
    settings = load_settings(Roots.discover({"LSF_EMULATOR_ROOT": str(tmp_path)}))
    assert settings.default_queue == "normal"
    assert settings.params == ()


def test_load_settings_reads_default_queue_from_lsb_params(tmp_path):
    roots = write_files(
        tmp_path,
        **{
            "lsb.queues": (
                "Begin Queue\nQUEUE_NAME = normal\nEnd Queue\n"
                "Begin Queue\nQUEUE_NAME = idle\nEnd Queue\n"
            ),
            "lsb.params": "Begin Parameters\nDEFAULT_QUEUE = idle\nEnd Parameters\n",
        },
    )
    settings = load_settings(roots)
    assert settings.default_queue == "idle"
    assert settings.params == (("DEFAULT_QUEUE", "idle"),)


def test_load_settings_rejects_an_undefined_default_queue(tmp_path):
    roots = write_files(
        tmp_path,
        **{
            "lsb.params": "Begin Parameters\nDEFAULT_QUEUE = ghost\nEnd Parameters\n"
        },
    )
    with pytest.raises(LsfError, match="DEFAULT_QUEUE"):
        load_settings(roots)


def test_load_settings_uses_mbd_sleep_time_for_the_dispatch_interval(tmp_path):
    roots = write_files(
        tmp_path,
        **{"lsb.params": "Begin Parameters\nMBD_SLEEP_TIME = 7\nEnd Parameters\n"},
    )
    assert load_settings(roots).sched_interval == 7.0


def test_load_settings_sched_interval_in_lsf_conf_wins_over_mbd_sleep_time(tmp_path):
    roots = write_files(
        tmp_path,
        **{
            "lsf.conf": "LSB_SCHED_INTERVAL = 0.5\n",
            "lsb.params": "Begin Parameters\nMBD_SLEEP_TIME = 7\nEnd Parameters\n",
        },
    )
    assert load_settings(roots).sched_interval == 0.5


def test_load_settings_reads_mxj_for_this_host(tmp_path):
    roots = write_files(
        tmp_path,
        **{
            "lsb.hosts": (
                "Begin Host\nHOST_NAME MXJ\n"
                f"{socket.gethostname()} 9\nEnd Host\n"
            )
        },
    )
    host = load_settings(roots).host()
    assert host.slots == 9
    assert host.max_jobs == 9


def test_load_settings_mxj_default_row_applies_to_this_host(tmp_path):
    roots = write_files(
        tmp_path,
        **{"lsb.hosts": "Begin Host\nHOST_NAME MXJ\ndefault 6\nEnd Host\n"},
    )
    assert load_settings(roots).host().slots == 6


def test_parse_lsb_queues_reads_per_processor_and_per_host_limits():
    text = (
        "Begin Queue\nQUEUE_NAME = q\nPJOB_LIMIT = 2\nHJOB_LIMIT = 8\nEnd Queue\n"
    )
    (queue,) = parse_lsb_queues(text)
    assert queue.pjob_limit == 2
    assert queue.hjob_limit == 8


def test_queue_allows_user():
    import getpass

    from lsf_emulator.config import queue_allows_user

    me = getpass.getuser()
    assert queue_allows_user(QueueConfig(name="q"), me)
    assert queue_allows_user(QueueConfig(name="q", users=("all",)), me)
    assert queue_allows_user(QueueConfig(name="q", users=(me,)), me)
    assert not queue_allows_user(
        QueueConfig(name="q", users=("someone-else",)), me
    )
    assert not queue_allows_user(
        QueueConfig(name="q", users=("@no-such-group",)), me
    )


def test_load_settings_host_slots_setting_wins_over_mxj(tmp_path):
    roots = write_files(
        tmp_path,
        **{
            "lsf.conf": "LSF_EMULATOR_HOST_SLOTS = 3\n",
            "lsb.hosts": (
                "Begin Host\nHOST_NAME MXJ\n"
                f"{socket.gethostname()} 9\nEnd Host\n"
            ),
        },
    )
    assert load_settings(roots).host().slots == 3
