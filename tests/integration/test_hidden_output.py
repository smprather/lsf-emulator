"""Output files on an emulated host whose hidden_paths contain the target."""

import subprocess

import pytest

from lsf_emulator import namespaces
from lsf_emulator.models import DONE
from lsf_emulator.store import Store

BSUB = "lsf_emulator.cli.bsub"
BJOBS = "lsf_emulator.cli.bjobs"
BHIST = "lsf_emulator.cli.bhist"
BPEEK = "lsf_emulator.cli.bpeek"


def read_job(root, job_id, index=0):
    store = Store(root / "work" / "state.db")
    try:
        return store.get_job(job_id, index)
    finally:
        store.close()


@pytest.fixture
def hidden_instance(root_env, run_cli, start_instance):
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
    (conf / "lsf.conf").write_text("LSB_SCHED_INTERVAL = 0.05\n")
    (conf / "lsb.hosts").write_text(
        "Begin Host\nHOST_NAME MXJ EMULATED HIDDEN_PATHS\n"
        f"exec01 2 Y ({hidden})\nEnd Host\n"
    )
    (conf / "lsb.queues").write_text(
        "Begin Queue\nQUEUE_NAME = normal\nHOSTS = exec01\nEnd Queue\n"
    )
    start_instance()
    return root_env, run_cli, hidden


def test_hidden_overwrite_target_is_not_created_or_truncated(hidden_instance):
    root, cli, hidden = hidden_instance
    target = hidden / "out.log"
    target.write_text("submit host only\n")
    result = cli(
        BSUB, "-K", "-oo", str(target),
        "sh", "-c", "echo out; echo err >&2",
    )
    assert result.returncode == 0, result.stderr
    assert target.read_text() == "submit host only\n"
    assert read_job(root, 1).status == DONE
    assert cli(BPEEK, "1").stdout == "out\nerr\n"


def test_hidden_stderr_leaves_visible_stdout(hidden_instance):
    root, cli, hidden = hidden_instance
    hidden_err = hidden / "err.log"
    hidden_err.write_text("keep\n")
    visible_out = root / "out.log"
    result = cli(
        BSUB, "-K", "-o", str(visible_out), "-eo", str(hidden_err),
        "sh", "-c", "echo out; echo err >&2",
    )
    assert result.returncode == 0, result.stderr
    assert visible_out.read_text() == "out\n"
    assert hidden_err.read_text() == "keep\n"


def test_destination_through_a_symlink_into_a_hidden_path_is_blocked(hidden_instance):
    root, cli, hidden = hidden_instance
    link = root / "hidden-link"
    link.symlink_to(hidden, target_is_directory=True)
    result = cli(
        BSUB, "-K", "-oo", str(link / "linked.log"), "echo", "hi"
    )
    assert result.returncode == 0, result.stderr
    assert not (hidden / "linked.log").exists()


def test_hidden_output_keeps_requested_paths_in_the_environment(hidden_instance):
    root, cli, hidden = hidden_instance
    out, err = hidden / "out.log", hidden / "err.log"
    result = cli(
        BSUB, "-K", "-oo", str(out), "-eo", str(err),
        "sh", "-c",
        'printf "%s\\n%s\\n" "$LSB_OUTPUTFILE" "$LSB_ERRORFILE"',
    )
    assert result.returncode == 0, result.stderr
    assert cli(BPEEK, "1").stdout.splitlines() == [str(out), str(err)]


def test_symlink_inside_hidden_cannot_reach_outside(hidden_instance):
    root, cli, hidden = hidden_instance
    visible = root / "visible"
    visible.mkdir()
    target = visible / "out.log"
    target.write_text("important\n")
    (hidden / "escape").symlink_to(visible, target_is_directory=True)
    result = cli(
        BSUB, "-K", "-oo", str(hidden / "escape" / "out.log"), "echo", "job-output"
    )
    assert result.returncode == 0, result.stderr
    assert target.read_text() == "important\n"


def test_hidden_output_is_reported(hidden_instance):
    root, cli, hidden = hidden_instance
    target = hidden / "out.log"
    assert cli(BSUB, "-K", "-oo", str(target), "echo", "hi").returncode == 0
    note = f"Output file <{target}> could not be created on execution host <exec01>"
    assert note in cli(BJOBS, "-l", "1").stdout
    assert f"OUTPUT: {note}" in cli(BHIST, "-l", "1").stdout
