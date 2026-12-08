"""Shared fixtures for the lsfem test suite."""

import os
import subprocess
import sys

import pytest


@pytest.fixture
def root_env(tmp_path, monkeypatch):
    """An isolated LSFEM root, exposed to child processes through the environment."""
    root = tmp_path / "root"
    monkeypatch.setenv("LSFEM_ROOT", str(root))
    monkeypatch.setenv("LSF_ENVDIR", str(root / "conf"))
    monkeypatch.setenv("TZ", "UTC")
    return root


@pytest.fixture
def run_cli(root_env):
    """Run a Python module as a subprocess against the isolated root."""
    env = os.environ.copy()

    def run(
        module: str, *args: str, stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", module, *args],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )

    return run


@pytest.fixture
def start_instance(run_cli):
    """Start mbatchd against the isolated root and stop it at teardown."""
    started = False

    def start() -> None:
        nonlocal started
        result = run_cli("lsfem.admin", "daemon", "start")
        assert result.returncode == 0, result.stderr
        started = True

    yield start
    if started:
        run_cli("lsfem.admin", "daemon", "stop")


@pytest.fixture
def instance(root_env, run_cli, start_instance):
    """A running daemon with a small, fast configuration."""
    conf = root_env / "conf"
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "lsf.conf").write_text(
        "LSFEM_HOST_SLOTS = 4\n"
        "LSFEM_HOST_MEMORY_MB = 4096\n"
        "LSB_SCHED_INTERVAL = 0.05\n"
    )
    start_instance()
    yield root_env, run_cli
