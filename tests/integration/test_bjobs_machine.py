"""Integration tests for bjobs -o and -json against a real daemon."""

import json
import time
from pathlib import Path

from lsfem.models import RUN
from lsfem.store import Store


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


def test_bjobs_o_custom_fields(instance):
    root, cli = instance
    assert cli("lsfem.cli.bsub", "-J", "probe", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None

    result = cli("lsfem.cli.bjobs", "-o", "JOBID STAT JOB_NAME")
    assert result.returncode == 0, result.stderr
    header, row = result.stdout.splitlines()
    assert header.split() == ["JOBID", "STAT", "JOB_NAME"]
    assert row.split() == ["1", "RUN", "probe"]


def test_bjobs_json_parses(instance):
    root, cli = instance
    assert cli("lsfem.cli.bsub", "-J", "probe", "sleep", "30").returncode == 0
    assert wait_until(lambda: read_job(root, 1).status == RUN) is not None

    result = cli("lsfem.cli.bjobs", "-json", "-J", "probe")
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data[0]["display_id"] == "1"
    assert data[0]["status"] == RUN


def test_bjobs_json_empty_result_is_an_empty_list(instance):
    _, cli = instance
    result = cli("lsfem.cli.bjobs", "-json")
    assert result.returncode == 1
    assert json.loads(result.stdout) == []
