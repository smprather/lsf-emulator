"""Regression coverage for submission, scheduling and output."""

import os
import socket
import sqlite3
import subprocess
import sys

import pytest

from lsf_emulator import namespaces


BSUB = "lsf_emulator.cli.bsub"
ADMIN = "lsf_emulator.admin"
BJOBS = "lsf_emulator.cli.bjobs"
BPEEK = "lsf_emulator.cli.bpeek"


@pytest.mark.parametrize("direct", ["Y", "N"])
def test_output_appends_and_peek_shows_only_this_job(root_env, run_cli, start_instance, direct):
    conf = root_env / "conf"
    conf.mkdir(parents=True)
    (conf / "lsf.conf").write_text(f"LSB_STDOUT_DIRECT = {direct}\n")
    start_instance()
    stdout, stderr = root_env / "out", root_env / "err"
    stdout.write_text("old stdout\n")
    stderr.write_text("old stderr\n")
    result = run_cli(
        BSUB, "-K", "-o", str(stdout), "-e", str(stderr),
        "sh", "-c", "echo new stdout; echo new stderr >&2",
    )
    assert result.returncode == 0, result.stderr
    assert stdout.read_text() == "old stdout\nnew stdout\n"
    assert stderr.read_text() == "old stderr\nnew stderr\n"
    peek = run_cli(BPEEK, "1")
    assert peek.returncode == 0
    assert peek.stdout == "new stdout\nnew stderr\n"


def test_array_spool_failure_leaves_no_runnable_elements(instance):
    root, cli = instance
    blocked = root / "work" / "jobs" / "1.2"
    blocked.mkdir(parents=True)
    (blocked / "env.submit").mkdir()
    result = cli(BSUB, "-J", "arr[1-2]", "true")
    assert result.returncode != 0
    with sqlite3.connect(root / "work" / "state.db") as db:
        assert db.execute("SELECT id FROM jobs").fetchall() == []
        assert db.execute("SELECT id FROM arrays").fetchall() == []
    assert not blocked.with_name("1.1").exists()


def test_command_submission_does_not_wait_for_stdin(instance):
    with subprocess.Popen(
        [sys.executable, "-m", BSUB, "-K", "true"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as submission:
        try:
            assert submission.wait(timeout=3) == 0
        finally:
            if submission.poll() is None:
                submission.kill()


def test_large_array_selector_works_for_queries_and_job_control(instance):
    _, cli = instance
    assert cli(BSUB, "-J", "array[1-2]", "-n", "10", "true").returncode == 0
    shown = cli(BJOBS, "1[1-1000]")
    assert shown.returncode == 0, shown.stderr
    assert "1[1]" in shown.stdout and "1[2]" in shown.stdout
    cancelled = cli("lsf_emulator.cli.bkill", "1[1-1000]")
    assert cancelled.returncode == 0, cancelled.stderr
    assert "Job <1[2]>" in cancelled.stdout


def test_startup_preserves_existing_config_dir_and_dispatch_interval(root_env, run_cli, start_instance):
    conf = root_env / "conf"
    conf.mkdir(parents=True)
    conf.chmod(0o750)
    (conf / "lsb.params").write_text(
        "Begin Parameters\nMBD_SLEEP_TIME = 0.125\nEnd Parameters\n"
    )
    start_instance()
    assert conf.stat().st_mode & 0o777 == 0o750
    assert "LSB_SCHED_INTERVAL = 0.125" in run_cli(ADMIN, "config", "show").stdout


def test_stdin_pattern_resolves_for_each_array_element(instance):
    root, cli = instance
    for index in (1, 2):
        (root / f"input.{index}").write_text(f"input {index}\n")
    result = cli(BSUB, "-K", "-J", "arr[1-2]", "-i", str(root / "input.%I"), "cat")
    assert result.returncode == 0, result.stderr
    for index in (1, 2):
        assert cli(BPEEK, f"1[{index}]").stdout == f"input {index}\n"


def test_select_with_spaces_and_unsatisfied_host(instance):
    _, cli = instance
    req = (
        f"select[type=={os.uname().machine.upper()} && (ncpus>=1 || maxmem<0) && !ncpus==0] "
        "span[hosts = 1] rusage[mem = 512M] order[r15s] same[type]"
    )
    result = cli(BSUB, "-K", "-R", req, "true")
    assert result.returncode == 0, result.stderr
    result = cli(BSUB, "-R", "select[type==NoSuchType]", "true")
    assert result.returncode == 0, result.stderr
    shown = cli(BJOBS, "-o", "stat pend_reason combined_resreq", "2")
    assert "PEND" in shown.stdout
    assert "Job's resource requirements not satisfied" in shown.stdout
    assert "select[type==NoSuchType]" in shown.stdout


@pytest.mark.parametrize("expr", ["select[type==X86_64", "bogus[x]"])
def test_bad_resource_sections_are_rejected(instance, expr):
    _, cli = instance
    result = cli(BSUB, "-R", expr, "true")
    assert result.returncode != 0
    assert "Bad resource requirement syntax. Job not submitted." in result.stderr


def test_emulated_host_identity_and_filesystem(root_env, run_cli, start_instance):
    try:
        subprocess.run(
            namespaces.command("lsf-test", ()), capture_output=True, check=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        pytest.skip(f"Unprivileged namespaces are unavailable: {exc}")
    conf = root_env / "conf"
    conf.mkdir(parents=True)
    hidden = root_env / "hidden"
    hidden.mkdir()
    (hidden / "file").write_text("submit host only\n")
    (conf / "lsb.hosts").write_text(
        "Begin Host\nHOST_NAME MXJ EMULATED HIDDEN_PATHS RESOURCES\n"
        f"exec01 2 Y ({hidden}) (isolated)\n"
        "exec02 2 Y () (visible)\nEnd Host\n"
    )
    (conf / "lsb.queues").write_text(
        "Begin Queue\nQUEUE_NAME = normal\nHOSTS = exec01 exec02\nEnd Queue\n"
    )
    start_instance()
    visible = root_env / "created"
    assert run_cli(BSUB, "-K", "hostname").returncode == 0
    assert run_cli(BPEEK, "1").stdout == "exec01\n"
    result = run_cli(
        BSUB, "-K", "-R", "select[isolated]",
        "sh", "-c",
        f'hostname; printf "%s\\n" "$LSB_EXEC_HOST" "$LSB_HOSTS" "$LSB_SUBMIT_HOST"; '
        f'test ! -e {hidden / "file"} && touch {visible}',
    )
    assert result.returncode == 0, result.stderr
    assert run_cli(BPEEK, "2").stdout.splitlines() == [
        "exec01", "exec01", "exec01", socket.gethostname(),
    ]
    assert visible.stat().st_uid == os.getuid()
    assert (hidden / "file").read_text() == "submit host only\n"
    result = run_cli(
        BSUB, "-K", "-R", "select[isolated]", "ls", str(hidden / "file")
    )
    assert result.returncode != 0
    assert "No such file or directory" in run_cli(BPEEK, "3").stdout
    assert run_cli(
        BSUB, "-K", "-R", "select[visible]", "cat", str(hidden / "file")
    ).returncode == 0
    assert run_cli(BPEEK, "4").stdout == "submit host only\n"
    shown = run_cli(BJOBS, "-o", "exec_host", "1", "4")
    assert "exec01" in shown.stdout and "exec02" in shown.stdout


def test_emulated_hosts_refuse_startup_without_unshare(root_env, run_cli, monkeypatch):
    conf = root_env / "conf"
    conf.mkdir(parents=True)
    (conf / "lsb.hosts").write_text(
        "Begin Host\nHOST_NAME EMULATED\nexec01 Y\nEnd Host\n"
    )
    monkeypatch.setenv("PATH", str(root_env / "no-commands"))
    started = run_cli(ADMIN, "daemon", "start")
    assert started.returncode != 0
    assert "requires available unprivileged user, mount and UTS namespaces" in started.stderr
    assert run_cli(ADMIN, "daemon", "status").returncode == 1
