"""Unit tests for the SQLite job store."""

import threading

import pytest

from lsf_emulator.models import EXIT, PEND, PSUSP, RUN, Job
from lsf_emulator.store import Store


def make_job(**overrides):
    values = dict(
        id=1,
        index=0,
        array_id=None,
        name="job",
        user="me",
        queue="normal",
        project="default",
        status=PEND,
        submit_time=0.0,
        start_time=None,
        end_time=None,
        exit_code=None,
        term_signal=None,
        slots=1,
        mem_request_mb=0,
        mem_limit_mb=None,
        runtime_limit_s=None,
        command="true",
        cwd="/tmp",
        stdin_path=None,
        stdout_path=None,
        stderr_path=None,
        output_spool="",
        error_spool="",
        pgid=None,
        exec_host=None,
        priority=0,
        reason="",
    )
    values.update(overrides)
    return Job(**values)


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "state.db")
    yield store
    store.close()


@pytest.fixture
def seeded(store):
    store.add_array(1, "arr", (1, 2), 0, 100.0)
    store.add_job(make_job(id=1, index=1, array_id=1, name="arr", user="alice", status=RUN))
    store.add_job(make_job(id=1, index=2, array_id=1, name="arr", user="alice", status=PEND))
    store.add_job(make_job(id=2, index=0, name="solo", user="bob", status=PEND))
    return store


def test_next_job_id_increments_and_survives_reopen(tmp_path):
    path = tmp_path / "state.db"
    store = Store(path)
    try:
        assert store.next_job_id() == 1
        assert store.next_job_id() == 2
    finally:
        store.close()
    store = Store(path)
    try:
        assert store.next_job_id() == 3
    finally:
        store.close()


def test_add_job_then_get_job_round_trips_every_field(store):
    job = make_job(
        id=7,
        index=2,
        array_id=7,
        name="arr",
        user="alice",
        queue="long",
        project="proj",
        status=RUN,
        submit_time=100.5,
        start_time=101.5,
        end_time=None,
        exit_code=None,
        term_signal=None,
        slots=3,
        mem_request_mb=512,
        mem_limit_mb=1024,
        runtime_limit_s=3600,
        command="/bin/echo hi",
        cwd="/home/alice",
        stdin_path="/tmp/in",
        stdout_path="/tmp/out",
        stderr_path="/tmp/err",
        output_note="Output file </x/out> could not be created on execution host <h>",
        pending_limit_s=1800,
        output_spool="out spool",
        error_spool="err spool",
        pgid=1234,
        exec_host="node1",
        priority=10,
        reason="waiting",
    )
    store.add_job(job)
    assert store.get_job(7, 2) == job


def test_get_job_returns_none_when_missing(store):
    assert store.get_job(99) is None


def test_store_persists_output_overwrite_flags(store):
    store.add_job(make_job(
        stdout_path="/tmp/out",
        stderr_path="/tmp/err",
        stdout_overwrite=True,
        stderr_overwrite=True,
    ))
    job = store.get_job(1)
    assert job.stdout_overwrite is True
    assert job.stderr_overwrite is True


def test_add_array_and_array_max_running(store):
    store.add_array(1, "arr", (1, 3), 2, 100.0)
    assert store.array_max_running(1) == 2


def test_list_jobs_returns_every_job_sorted(seeded):
    assert [job.display_id() for job in seeded.list_jobs()] == ["1[1]", "1[2]", "2"]


def test_list_jobs_filters_by_user(seeded):
    assert [(job.id, job.index) for job in seeded.list_jobs(user="alice")] == [(1, 1), (1, 2)]


def test_list_jobs_filters_by_name(seeded):
    assert [job.id for job in seeded.list_jobs(name="solo")] == [2]


def test_list_jobs_filters_by_statuses(seeded):
    assert [(job.id, job.index) for job in seeded.list_jobs(statuses=(RUN,))] == [(1, 1)]


def test_list_jobs_ids_none_index_matches_every_element(seeded):
    assert [(job.id, job.index) for job in seeded.list_jobs(ids=[(1, None)])] == [(1, 1), (1, 2)]


def test_list_jobs_ids_exact_index_matches_one_element(seeded):
    assert [(job.id, job.index) for job in seeded.list_jobs(ids=[(1, 2)])] == [(1, 2)]


def test_pending_jobs_returns_only_pending(seeded):
    assert [(job.id, job.index) for job in seeded.pending_jobs()] == [(1, 2), (2, 0)]


def test_set_status_sets_start_time_only_once(store):
    store.add_job(make_job(id=1, submit_time=100.0))
    store.set_status(1, 0, RUN, now=105.0)
    assert store.get_job(1).start_time == 105.0
    store.set_status(1, 0, RUN, now=110.0)
    assert store.get_job(1).start_time == 105.0


def test_set_status_exit_sets_end_time_and_exit_code(store):
    store.add_job(make_job(id=1, submit_time=100.0))
    store.set_status(1, 0, RUN, now=105.0)
    store.set_status(1, 0, EXIT, exit_code=7, now=120.0)
    job = store.get_job(1)
    assert job.status == EXIT
    assert job.end_time == 120.0
    assert job.exit_code == 7


def test_set_status_stores_execution_details_when_given(store):
    store.add_job(make_job(id=1))
    store.set_status(1, 0, RUN, now=105.0, pgid=4321, exec_host="node1")
    store.set_status(1, 0, EXIT, now=120.0, exit_code=0, term_signal=9)
    job = store.get_job(1)
    assert job.pgid == 4321
    assert job.exec_host == "node1"
    assert job.term_signal == 9


def test_state_durations_after_submit_run_exit(store):
    store.add_job(make_job(id=1, submit_time=100.0))
    store.set_status(1, 0, RUN, now=105.0)
    store.set_status(1, 0, EXIT, exit_code=0, now=120.0)
    assert store.state_durations(1, 0, now=120.0) == {"PEND": 5.0, "RUN": 15.0}


def test_state_durations_holds_current_state_for_never_started_job(store):
    store.add_job(make_job(id=1, submit_time=100.0))
    assert store.state_durations(1, 0, now=130.0) == {"PEND": 30.0}


def test_state_durations_does_not_count_suspended_time_as_pending(store):
    store.add_job(make_job(submit_time=0.0))
    store.set_status(1, 0, PSUSP, now=10.0)
    store.set_status(1, 0, PEND, now=20.0)
    assert store.state_durations(1, 0, now=30.0)["PEND"] == 20.0


def test_running_totals_counts_only_running_jobs(store):
    store.add_array(1, "arr", (1, 2), 0, 100.0)
    store.add_job(make_job(id=1, index=1, array_id=1, status=RUN, slots=2, mem_request_mb=100))
    store.add_job(make_job(id=1, index=2, array_id=1, status=RUN, slots=1, mem_request_mb=50))
    store.add_job(make_job(id=2, status=PEND, slots=5, mem_request_mb=999))
    totals = store.running_totals()
    assert totals.slots == 3
    assert totals.memory_mb == 150
    assert totals.slots_by_queue == {"normal": 3}
    assert totals.slots_by_user == {"me": 3}
    assert totals.elements_by_array == {1: 2}


def test_concurrent_writers_keep_every_row(store):
    errors = []

    def add_jobs(base):
        try:
            for offset in range(25):
                store.add_job(make_job(id=base + offset))
        except Exception as exc:  # pragma: no cover - reported through errors
            errors.append(exc)

    threads = [threading.Thread(target=add_jobs, args=(number * 25 + 1,)) for number in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(store.list_jobs()) == 100


def test_database_is_readable_from_a_second_connection(tmp_path):
    writer = Store(tmp_path / "state.db")
    reader = Store(tmp_path / "state.db")
    try:
        writer.add_job(make_job(id=1))
        assert reader.get_job(1) == make_job(id=1)
    finally:
        reader.close()
        writer.close()


def test_old_database_gets_new_columns(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    store = Store(path)
    store.close()
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE jobs DROP COLUMN cpu_s")
    conn.execute("ALTER TABLE jobs DROP COLUMN maxrss_kb")
    conn.execute("ALTER TABLE jobs DROP COLUMN output_note")
    conn.execute("ALTER TABLE jobs DROP COLUMN pending_limit_s")
    conn.commit()
    conn.close()

    store = Store(path)  # reopening migrates it
    try:
        columns = {row[1] for row in store._conn.execute("PRAGMA table_info(jobs)")}
        assert {"cpu_s", "maxrss_kb", "output_note", "pending_limit_s"} <= columns
    finally:
        store.close()
