import os
import re
import socket
from pathlib import Path

import pytest

from lsfem.config import (
    DEFAULT_QUEUE,
    HostConfig,
    QueueConfig,
    Roots,
    load_settings,
    memory_to_mb,
    parse_lsf_conf,
    write_default_config,
)
from lsfem.errors import LsfError


def test_discover_defaults():
    roots = Roots.discover({})
    assert roots.root == Path.home() / ".lsfem"
    assert roots.conf == roots.root / "conf"
    assert roots.work == roots.root / "work"
    assert roots.log == roots.root / "log"


def test_discover_uses_environment_overrides():
    roots = Roots.discover({"LSFEM_ROOT": "/x", "LSF_ENVDIR": "/y"})
    assert roots.root == Path("/x")
    assert roots.conf == Path("/y")
    assert roots.work == Path("/x/work")
    assert roots.log == Path("/x/log")


def test_discover_expands_user_in_environment_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    roots = Roots.discover({"LSFEM_ROOT": "~/root", "LSF_ENVDIR": "~/conf"})
    assert roots.root == tmp_path / "root"
    assert roots.conf == tmp_path / "conf"


def test_discover_does_not_resolve_paths():
    roots = Roots.discover({"LSFEM_ROOT": "/x/../y"})
    assert roots.root == Path("/x/../y")
    assert str(roots.root) == "/x/../y"


def test_socket_path_lives_in_work_dir():
    roots = Roots.discover({"LSFEM_ROOT": "/x"})
    assert roots.socket_path() == Path("/x/work/mbatchd.sock")


def test_socket_path_falls_back_to_tmp_when_too_long():
    root = "/" + "a" * 139
    assert len(root) == 140
    roots = Roots.discover({"LSFEM_ROOT": root})
    path = roots.socket_path()
    assert path.parent == Path("/tmp")
    assert re.fullmatch(rf"lsfem-{os.getuid()}-[0-9a-f]{{8}}\.sock", path.name)
    assert len(str(path)) < 100
    # The fallback is deterministic for a given root.
    assert roots.socket_path() == path


def test_work_paths():
    roots = Roots.discover({"LSFEM_ROOT": "/x"})
    assert roots.state_db == Path("/x/work/state.db")
    assert roots.pid_file == Path("/x/work/mbatchd.pid")
    assert roots.lock_file == Path("/x/work/mbatchd.lock")
    assert roots.startup_lock == Path("/x/work/startup.lock")
    assert roots.jobs_dir == Path("/x/work/jobs")


def test_ensure_creates_conf_work_and_log(tmp_path):
    roots = Roots.discover({"LSFEM_ROOT": str(tmp_path / "root")})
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
    roots = Roots.discover({"LSFEM_ROOT": str(tmp_path / "root")})
    settings = load_settings(roots)
    assert settings.cluster_name == "lsfem"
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
    settings = load_settings(Roots.discover({"LSFEM_ROOT": str(tmp_path)}))
    assert settings.queue("normal") is settings.queues[0]
    assert settings.queue("missing") is None


def test_load_settings_reads_lsf_conf(tmp_path):
    roots = Roots.discover({"LSFEM_ROOT": str(tmp_path)})
    roots.ensure()
    (roots.conf / "lsf.conf").write_text(
        "LSF_CLUSTER_NAME = test\n"
        "LSF_UNIT_FOR_LIMITS = GB\n"
        "LSB_STDOUT_DIRECT = N\n"
        "LSB_SCHED_INTERVAL = 0.5\n"
        "LSFEM_HOST_SLOTS = 3\n"
        "LSFEM_HOST_MEMORY_MB = 2048\n"
    )
    settings = load_settings(roots)
    assert settings.cluster_name == "test"
    assert settings.unit_for_limits == "GB"
    assert settings.stdout_direct is False
    assert settings.sched_interval == 0.5
    assert settings.hosts == (
        HostConfig(name=socket.gethostname(), slots=3, memory_mb=2048),
    )


def test_load_settings_ignores_unknown_keys(tmp_path):
    roots = Roots.discover({"LSFEM_ROOT": str(tmp_path)})
    roots.ensure()
    (roots.conf / "lsf.conf").write_text("LSF_CLUSTER_NAME = test\nNOT_A_KEY = 1\n")
    assert load_settings(roots).cluster_name == "test"


def test_load_settings_creates_nothing(tmp_path):
    root = tmp_path / "root"
    load_settings(Roots.discover({"LSFEM_ROOT": str(root)}))
    assert not root.exists()


def test_write_default_config_creates_lsf_conf(tmp_path):
    roots = Roots.discover({"LSFEM_ROOT": str(tmp_path / "root")})
    write_default_config(roots)
    path = roots.conf / "lsf.conf"
    assert path.is_file()
    assert "LSF_CLUSTER_NAME" in path.read_text()


def test_default_config_round_trips(tmp_path):
    roots = Roots.discover({"LSFEM_ROOT": str(tmp_path / "root")})
    write_default_config(roots)
    settings = load_settings(roots)
    assert settings.cluster_name == "lsfem"
    assert settings.unit_for_limits == "MB"
    assert settings.stdout_direct is True
    assert settings.sched_interval == 1.0


def test_write_default_config_does_not_overwrite(tmp_path):
    roots = Roots.discover({"LSFEM_ROOT": str(tmp_path / "root")})
    write_default_config(roots)
    path = roots.conf / "lsf.conf"
    path.write_text("LSF_CLUSTER_NAME = edited\n")
    write_default_config(roots)
    assert path.read_text() == "LSF_CLUSTER_NAME = edited\n"


def test_load_settings_rejects_invalid_sched_interval(tmp_path):
    roots = Roots.discover({"LSFEM_ROOT": str(tmp_path)})
    roots.ensure()
    (roots.conf / "lsf.conf").write_text("LSB_SCHED_INTERVAL = fast\n")
    with pytest.raises(LsfError, match="LSB_SCHED_INTERVAL"):
        load_settings(roots)


def write_conf(tmp_path, text: str) -> Roots:
    roots = Roots.discover({"LSFEM_ROOT": str(tmp_path)})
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


@pytest.mark.parametrize("key", ["LSFEM_HOST_SLOTS", "LSFEM_HOST_MEMORY_MB"])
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
