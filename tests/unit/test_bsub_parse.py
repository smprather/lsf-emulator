"""Unit tests for bsub's argument parsing."""

import pytest

from lsf_emulator.cli.bsub import parse_bsub, parse_runtime_limit
from lsf_emulator.cli.common import parse_job_ids
from lsf_emulator.errors import LsfError
from lsf_emulator.models import JobName


def test_defaults_with_a_plain_command():
    opts = parse_bsub(["sleep", "5"], None)
    assert opts.command == "sleep 5"
    assert opts.script is None
    # No -q: the queue is resolved from the configured default at submit time.
    assert opts.queue is None
    assert opts.slots == 1
    assert opts.project == "default"
    assert opts.priority == 0
    assert opts.mem_request_mb == 0
    assert opts.mem_limit_mb is None
    assert opts.runtime_limit_s is None
    assert opts.stdout is None
    assert opts.stderr is None
    assert opts.wait is False
    assert opts.job_name == JobName("", None, 0)


def test_every_option_is_captured():
    opts = parse_bsub(
        ["-q", "long", "-n", "8", "-M", "1024", "-W", "1:30", "-P", "p",
         "-sp", "5", "--", "echo", "hi"],
        None,
    )
    assert opts.queue == "long"
    assert opts.slots == 8
    assert opts.mem_limit_mb == 1024
    assert opts.runtime_limit_s == 5400
    assert opts.project == "p"
    assert opts.priority == 5
    assert opts.command == "echo hi"


def test_resource_requirement_reads_rusage_memory():
    opts = parse_bsub(["-R", "span[hosts=1] rusage[mem=512]", "x"], None)
    assert opts.mem_request_mb == 512
    assert opts.mem_request_unit is None


def test_memory_suffixes_are_parsed():
    opts = parse_bsub(["-R", "rusage[mem=512M]", "-M", "1G", "x"], None)
    assert (opts.mem_request_mb, opts.mem_request_unit) == (512, "MB")
    assert (opts.mem_limit_mb, opts.mem_limit_unit) == (1, "GB")


def test_long_memory_suffixes_are_parsed():
    opts = parse_bsub(["-R", "rusage[mem=10GB]", "-M", "512MB", "x"], None)
    assert (opts.mem_request_mb, opts.mem_request_unit) == (10, "GB")
    assert (opts.mem_limit_mb, opts.mem_limit_unit) == (512, "MB")


def test_memory_suffixes_are_case_insensitive():
    opts = parse_bsub(["-R", "rusage[mem=512m]", "-M", "1gb", "x"], None)
    assert (opts.mem_request_mb, opts.mem_request_unit) == (512, "MB")
    assert (opts.mem_limit_mb, opts.mem_limit_unit) == (1, "GB")


def test_bad_memory_suffix_fails_loudly():
    with pytest.raises(LsfError, match="Invalid resource requirement"):
        parse_bsub(["-R", "rusage[mem=512MBx]", "x"], None)
    with pytest.raises(LsfError, match="Invalid value"):
        parse_bsub(["-M", "1Gx", "x"], None)


def test_unsupported_resource_requirement_fails_loudly():
    with pytest.raises(LsfError, match="Unsupported resource requirement"):
        parse_bsub(["-R", "rusage[io=10]", "x"], None)


def test_invalid_runtime_limit_fails_loudly():
    with pytest.raises(LsfError, match="Invalid runtime limit"):
        parse_bsub(["-W", "nope", "x"], None)


def test_script_from_stdin_with_busb_directives():
    script = "#!/bin/sh\n#BSUB -J fromscript\n#BSUB -n 3\necho hi\n"
    opts = parse_bsub([], script)
    assert opts.job_name.name == "fromscript"
    assert opts.slots == 3
    assert opts.script == script
    assert opts.command is None


def test_command_line_overrides_script_directives():
    script = "#!/bin/sh\n#BSUB -J fromscript\n#BSUB -n 3\necho hi\n"
    opts = parse_bsub(["-n", "5"], script)
    assert opts.slots == 5


def test_array_job_name_is_parsed():
    opts = parse_bsub(["-J", "a[1-3]%2", "x"], None)
    assert opts.job_name == JobName("a", (1, 2, 3), 2)


def test_unsupported_option_fails_loudly():
    with pytest.raises(LsfError) as excinfo:
        parse_bsub(["-X", "x"], None)
    assert excinfo.value.message == "Option <-X> is not supported. Job not submitted."


def test_no_command_and_no_script_fails_loudly():
    with pytest.raises(LsfError):
        parse_bsub([], None)


def test_parse_job_ids_accepts_arrays_and_ranges():
    assert parse_job_ids(["1", "2[4]", "3[1-2]"]) == (
        (1, None), (2, 4), (3, 1), (3, 2)
    )


def test_parse_job_ids_rejects_garbage():
    with pytest.raises(LsfError):
        parse_job_ids(["x"])


def test_runtime_limit_hours_and_minutes():
    assert parse_runtime_limit("90") == 5400  # LSF reads a bare number as minutes
    assert parse_runtime_limit("1:30") == 5400


def test_runtime_limit_zero_means_no_limit():
    assert parse_bsub(["-W", "0", "x"], None).runtime_limit_s is None


def test_queue_directive_in_a_script_is_the_queue():
    opts = parse_bsub([], "#!/bin/sh\n#BSUB -q idle\necho hi\n")
    assert opts.queue == "idle"


def test_malformed_bsub_directive_fails_loudly():
    with pytest.raises(LsfError) as excinfo:
        parse_bsub([], "#!/bin/sh\n#BSUB -J 'unclosed\necho hi\n")
    assert excinfo.value.message == "Bad #BSUB directive. Job not submitted."
