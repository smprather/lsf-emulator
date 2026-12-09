"""Unit test for reading the local host load."""

from lsf_emulator.hostload import read_host_load


def test_read_host_load_reports_sane_values():
    load = read_host_load()
    assert load.r15s >= 0
    assert load.r1m >= 0
    assert load.r15m >= 0
    assert 0 <= load.ut <= 100
    assert 0 <= load.it <= 100
    assert load.ls >= 0
    assert load.io >= 0
    assert load.mem.endswith(("M", "G"))
    assert load.swp.endswith(("M", "G"))
    assert load.tmp.endswith(("M", "G"))
