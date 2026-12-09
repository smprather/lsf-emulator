"""Unit tests for the bhist table."""

from lsf_emulator.output import StateTotals, bhist_table


def totals(display_id="1", user="me", name="job", pend=2, run=10):
    return StateTotals(
        display_id=display_id,
        user=user,
        name=name,
        states={"PEND": pend, "PSUSP": 0, "RUN": run, "USUSP": 0, "SSUSP": 0, "UNKWN": 0},
        total=pend + run,
    )


def test_bhist_table_matches_lsf_layout():
    assert bhist_table([totals()]) == (
        "Summary of time in seconds spent in various states:\n"
        "JOBID   USER    JOB_NAME  PEND    PSUSP   RUN     USUSP   SSUSP   UNKWN   TOTAL\n"
        "1       me      job       2       0       10      0       0       0       12"
    )


def test_long_names_are_truncated_with_a_marker():
    table = bhist_table([totals(name="verylongjobname")])
    assert "*ngjobname" in table
