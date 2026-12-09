from lsf_emulator.patterns import substitute


def test_substitute_job_id_and_index():
    assert substitute("%J.%I.out", job_id=123, index=4) == "123.4.out"


def test_substitute_index_zero_for_standalone_job():
    assert substitute("%J.%I.out", job_id=123, index=0) == "123.0.out"


def test_substitute_project_user_group_and_job_id():
    assert (
        substitute(
            "%P/%U/%G/%J", job_id=1, index=0, project="p", user="u", group="g"
        )
        == "p/u/g/1"
    )


def test_substitute_leaves_unknown_patterns_literal():
    assert substitute("%X-%", job_id=1, index=0) == "%X-%"
