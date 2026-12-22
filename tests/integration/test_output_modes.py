"""Integration tests for -o/-oo and -e/-eo output routing and merging."""

import time
from pathlib import Path

import pytest

from lsf_emulator.models import DONE, EXIT, RUN
from lsf_emulator.store import Store

BSUB = "lsf_emulator.cli.bsub"
BMOD = "lsf_emulator.cli.bmod"
BKILL = "lsf_emulator.cli.bkill"
BPEEK = "lsf_emulator.cli.bpeek"


def wait_until(predicate, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


def read_job(root: Path, job_id: int, index: int = 0):
    store = Store(root / "work" / "state.db")
    try:
        return store.get_job(job_id, index)
    finally:
        store.close()


def wait_finished(root: Path, job_id: int, index: int = 0):
    def finished():
        job = read_job(root, job_id, index)
        return job if job is not None and job.status in (DONE, EXIT) else None

    return wait_until(finished)


@pytest.fixture(params=["Y", "N"])
def output_instance(request, root_env, run_cli, start_instance):
    conf = root_env / "conf"
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "lsf.conf").write_text(
        "LSF_EMULATOR_HOST_SLOTS = 4\n"
        f"LSB_STDOUT_DIRECT = {request.param}\n"
        "LSB_SCHED_INTERVAL = 0.05\n"
    )
    start_instance()
    return root_env, run_cli


def test_oo_overwrites_on_each_submission(output_instance):
    root, cli = output_instance
    out = root / "out.log"
    out.write_text("old\n")
    first = cli(BSUB, "-K", "-oo", str(out), "sh", "-c", "echo first")
    assert first.returncode == 0, first.stderr
    assert out.read_text() == "first\n"
    second = cli(BSUB, "-K", "-oo", str(out), "sh", "-c", "echo second")
    assert second.returncode == 0, second.stderr
    assert out.read_text() == "second\n"


def test_o_without_e_appends_both_streams(output_instance):
    root, cli = output_instance
    out = root / "out.log"
    out.write_text("old\n")
    result = cli(BSUB, "-K", "-o", str(out), "sh", "-c", "echo out; echo err >&2")
    assert result.returncode == 0, result.stderr
    lines = out.read_text().splitlines()
    assert lines[0] == "old"
    assert sorted(lines[1:]) == ["err", "out"]


def test_oo_without_e_overwrites_with_both_streams(output_instance):
    root, cli = output_instance
    out = root / "out.log"
    out.write_text("old\n")
    result = cli(BSUB, "-K", "-oo", str(out), "sh", "-c", "echo out; echo err >&2")
    assert result.returncode == 0, result.stderr
    assert sorted(out.read_text().splitlines()) == ["err", "out"]
    peek = cli(BPEEK, "1")
    assert peek.returncode == 0, peek.stderr
    assert peek.stdout == "out\nerr\n"


def test_oo_and_eo_overwrite_separate_files(output_instance):
    root, cli = output_instance
    out, err = root / "out.log", root / "err.log"
    out.write_text("oldout\n")
    err.write_text("olderr\n")
    result = cli(
        BSUB, "-K", "-oo", str(out), "-eo", str(err),
        "sh", "-c", "echo out; echo err >&2",
    )
    assert result.returncode == 0, result.stderr
    assert out.read_text() == "out\n"
    assert err.read_text() == "err\n"


def test_same_overwrite_target_for_both_streams_keeps_both(output_instance):
    root, cli = output_instance
    target = root / "same.log"
    target.write_text("old\n")
    result = cli(
        BSUB, "-K", "-oo", str(target), "-eo", str(target),
        "sh", "-c", "echo out; echo err >&2",
    )
    assert result.returncode == 0, result.stderr
    assert sorted(target.read_text().splitlines()) == ["err", "out"]


def test_same_append_target_for_both_streams_preserves_old(output_instance):
    root, cli = output_instance
    target = root / "same.log"
    target.write_text("old\n")
    result = cli(
        BSUB, "-K", "-o", str(target), "-e", str(target),
        "sh", "-c", "echo out; echo err >&2",
    )
    assert result.returncode == 0, result.stderr
    lines = target.read_text().splitlines()
    assert lines[0] == "old"
    assert sorted(lines[1:]) == ["err", "out"]


def test_o_without_e_sets_both_output_file_environment_variables(output_instance):
    root, cli = output_instance
    out = root / "out.log"
    result = cli(
        BSUB, "-K", "-oo", str(out),
        "sh", "-c",
        'printf "%s\\n%s\\n" "$LSB_OUTPUTFILE" "$LSB_ERRORFILE"',
    )
    assert result.returncode == 0, result.stderr
    assert out.read_text().splitlines() == [str(out), str(out)]


def test_bsub_directives_support_oo_eo_and_last_option_wins(output_instance):
    root, cli = output_instance
    out, err = root / "directive.out", root / "directive.err"
    out.write_text("oldout\n")
    err.write_text("olderr\n")
    script = (
        "#!/bin/sh\n"
        f"#BSUB -o {out}\n"
        f"#BSUB -oo {out}\n"
        f"#BSUB -e {err}\n"
        f"#BSUB -eo {err}\n"
        "echo out\n"
        "echo err >&2\n"
    )
    result = cli(BSUB, "-K", stdin=script)
    assert result.returncode == 0, result.stderr
    assert out.read_text() == "out\n"
    assert err.read_text() == "err\n"


def test_cli_output_options_override_script_directives(output_instance):
    root, cli = output_instance
    out, err = root / "out.log", root / "err.log"
    out.write_text("oldout\n")
    err.write_text("olderr\n")
    script = (
        "#!/bin/sh\n"
        f"#BSUB -oo {out}\n"
        f"#BSUB -eo {err}\n"
        "echo out\n"
        "echo err >&2\n"
    )
    result = cli(BSUB, "-K", "-o", str(out), "-e", str(err), stdin=script)
    assert result.returncode == 0, result.stderr
    assert out.read_text() == "oldout\nout\n"
    assert err.read_text() == "olderr\nerr\n"


def test_oo_expands_job_patterns(output_instance):
    root, cli = output_instance
    result = cli(
        BSUB, "-K", "-oo", str(root / "%J.out"),
        "sh", "-c", "echo out; echo err >&2",
    )
    assert result.returncode == 0, result.stderr
    assert sorted((root / "1.out").read_text().splitlines()) == ["err", "out"]


def test_oo_and_eo_validate_output_directories(output_instance):
    root, cli = output_instance
    missing = root / "missing" / "out.log"
    for option in ("-oo", "-eo"):
        result = cli(BSUB, option, str(missing), "true")
        assert result.returncode == 255
        assert "No such file or directory" in result.stderr
    assert read_job(root, 1) is None


def test_bmod_oo_and_eo_apply_to_a_pending_job(output_instance):
    root, cli = output_instance
    out, err = root / "out.log", root / "err.log"
    out.write_text("oldout\n")
    err.write_text("olderr\n")
    assert cli(BSUB, "-n", "4", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None
    submitted = cli(
        BSUB, "-o", str(out), "-e", str(err),
        "sh", "-c", "echo out; echo err >&2",
    )
    assert submitted.returncode == 0, submitted.stderr
    assert wait_until(lambda: read_job(root, 2).status == "PEND") is not None

    modified = cli(BMOD, "-oo", str(out), "-eo", str(err), "2")
    assert modified.returncode == 0, modified.stderr
    assert modified.stdout == "Job <2> is modified\n"
    assert cli(BKILL, "1").returncode == 0
    assert wait_finished(root, 2) is not None
    assert out.read_text() == "out\n"
    assert err.read_text() == "err\n"
