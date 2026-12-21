"""SQLite persistence for jobs, arrays and their state history."""

import json
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

from .errors import LsfError
from .models import (
    DONE,
    EXIT,
    PEND,
    PSUSP,
    RUN,
    SSUSP,
    UNKWN,
    USUSP,
    Job,
)

_STATES = frozenset((PEND, RUN, DONE, EXIT, PSUSP, USUSP, SSUSP, UNKWN))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS arrays (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    indices TEXT NOT NULL,
    max_running INTEGER NOT NULL,
    submit_time REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER NOT NULL,
    idx INTEGER NOT NULL,
    array_id INTEGER,
    name TEXT NOT NULL,
    user TEXT NOT NULL,
    queue TEXT NOT NULL,
    project TEXT NOT NULL,
    status TEXT NOT NULL,
    submit_time REAL NOT NULL,
    start_time REAL,
    end_time REAL,
    exit_code INTEGER,
    term_signal INTEGER,
    slots INTEGER NOT NULL,
    mem_request_mb INTEGER NOT NULL,
    mem_limit_mb INTEGER,
    runtime_limit_s INTEGER,
    command TEXT NOT NULL,
    cwd TEXT NOT NULL,
    stdin_path TEXT,
    stdout_path TEXT,
    stdout_overwrite INTEGER NOT NULL DEFAULT 0,
    stderr_path TEXT,
    stderr_overwrite INTEGER NOT NULL DEFAULT 0,
    output_note TEXT NOT NULL DEFAULT '',
    pending_limit_s INTEGER,
    output_spool TEXT NOT NULL,
    error_spool TEXT NOT NULL,
    pgid INTEGER,
    exec_host TEXT,
    priority INTEGER NOT NULL,
    reason TEXT NOT NULL,
    cpu_s REAL,
    maxrss_kb INTEGER,
    dependencies TEXT NOT NULL DEFAULT '',
    resource_requirement TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (id, idx)
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    idx INTEGER NOT NULL,
    time REAL NOT NULL,
    kind TEXT NOT NULL,
    reason TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_job ON events (job_id, idx, time);
"""

_JOB_FIELDS = (
    "id",
    "idx",
    "array_id",
    "name",
    "user",
    "queue",
    "project",
    "status",
    "submit_time",
    "start_time",
    "end_time",
    "exit_code",
    "term_signal",
    "slots",
    "mem_request_mb",
    "mem_limit_mb",
    "runtime_limit_s",
    "command",
    "cwd",
    "stdin_path",
    "stdout_path",
    "stdout_overwrite",
    "stderr_path",
    "stderr_overwrite",
    "output_note",
    "pending_limit_s",
    "output_spool",
    "error_spool",
    "pgid",
    "exec_host",
    "priority",
    "reason",
    "cpu_s",
    "maxrss_kb",
    "dependencies",
    "resource_requirement",
)
_SELECT_JOB = f"SELECT {', '.join(_JOB_FIELDS)} FROM jobs"
_INSERT_JOB = (
    f"INSERT INTO jobs ({', '.join(_JOB_FIELDS)}) "
    f"VALUES ({', '.join('?' for _ in _JOB_FIELDS)})"
)


@dataclass(frozen=True)
class RunningTotals:
    """The resources held by running jobs, for accounting and dispatch."""

    slots: int
    memory_mb: int
    slots_by_queue: dict[str, int]
    slots_by_user: dict[str, int]
    elements_by_array: dict[int, int]


def _job_from_row(row: sqlite3.Row) -> Job:
    values = {field: row[field] for field in _JOB_FIELDS}
    values["index"] = values.pop("idx")
    for flag in ("stdout_overwrite", "stderr_overwrite"):
        values[flag] = bool(values[flag])
    return Job(**values)


def _job_values(job: Job) -> tuple:
    return (
        job.id,
        job.index,
        job.array_id,
        job.name,
        job.user,
        job.queue,
        job.project,
        job.status,
        job.submit_time,
        job.start_time,
        job.end_time,
        job.exit_code,
        job.term_signal,
        job.slots,
        job.mem_request_mb,
        job.mem_limit_mb,
        job.runtime_limit_s,
        job.command,
        job.cwd,
        job.stdin_path,
        job.stdout_path,
        job.stdout_overwrite,
        job.stderr_path,
        job.stderr_overwrite,
        job.output_note,
        job.pending_limit_s,
        job.output_spool,
        job.error_spool,
        job.pgid,
        job.exec_host,
        job.priority,
        job.reason,
        job.cpu_s,
        job.maxrss_kb,
        job.dependencies,
        job.resource_requirement,
    )


def _display_id(job_id: int, index: int) -> str:
    if index == 0:
        return str(job_id)
    return f"{job_id}[{index}]"


class Store:
    """The daemon's state database, safe to share between threads.

    Every status transition is recorded as an event whose ``kind`` is the new
    status, so ``state_durations`` can rebuild a job's history. ``add_job``
    records the submission event at ``job.submit_time``.
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA busy_timeout = 5000")
            self._conn.executescript(_SCHEMA)
            # Databases from older versions lack columns added later.
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(jobs)")
            }
            for column, decl in (
                ("cpu_s", "REAL"),
                ("maxrss_kb", "INTEGER"),
                ("dependencies", "TEXT NOT NULL DEFAULT ''"),
                ("resource_requirement", "TEXT NOT NULL DEFAULT ''"),
                ("stdout_overwrite", "INTEGER NOT NULL DEFAULT 0"),
                ("stderr_overwrite", "INTEGER NOT NULL DEFAULT 0"),
                ("output_note", "TEXT NOT NULL DEFAULT ''"),
                ("pending_limit_s", "INTEGER"),
            ):
                if column not in columns:
                    self._conn.execute(f"ALTER TABLE jobs ADD COLUMN {column} {decl}")
            self._conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('next_job_id', '1')"
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def next_job_id(self) -> int:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key = 'next_job_id'"
            ).fetchone()
            job_id = int(row["value"])
            self._conn.execute(
                "UPDATE meta SET value = ? WHERE key = 'next_job_id'",
                (str(job_id + 1),),
            )
            return job_id

    def add_array(
        self,
        array_id: int,
        name: str,
        indices: tuple[int, ...],
        max_running: int,
        submit_time: float,
    ) -> None:
        with self._lock, self._conn:
            self._insert_array(array_id, name, indices, max_running, submit_time)

    def add_job(self, job: Job) -> None:
        with self._lock, self._conn:
            self._insert_job(job)

    def add_submission(self, jobs: list[Job], max_running: int) -> None:
        """Publish an entire submission to readers in one transaction."""
        first = jobs[0]
        with self._lock, self._conn:
            if first.array_id is not None:
                self._insert_array(
                    first.array_id, first.name, tuple(job.index for job in jobs),
                    max_running, first.submit_time,
                )
            for job in jobs:
                self._insert_job(job)

    def _insert_array(
        self, array_id: int, name: str, indices: tuple[int, ...],
        max_running: int, submit_time: float,
    ) -> None:
        self._conn.execute(
            "INSERT INTO arrays (id, name, indices, max_running, submit_time)"
            " VALUES (?, ?, ?, ?, ?)",
            (array_id, name, json.dumps(indices), max_running, submit_time),
        )

    def _insert_job(self, job: Job) -> None:
        self._conn.execute(_INSERT_JOB, _job_values(job))
        self._insert_event(job.id, job.index, job.submit_time, job.status, job.reason)

    def get_job(self, job_id: int, index: int = 0) -> Job | None:
        with self._lock:
            row = self._conn.execute(
                f"{_SELECT_JOB} WHERE id = ? AND idx = ?", (job_id, index)
            ).fetchone()
        return None if row is None else _job_from_row(row)

    def array_max_running(self, array_id: int) -> int:
        """The array's running cap; unknown arrays are uncapped (0)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT max_running FROM arrays WHERE id = ?", (array_id,)
            ).fetchone()
        return 0 if row is None else int(row["max_running"])

    def list_jobs(
        self,
        *,
        ids: list[tuple[int, int | None]] | None = None,
        user: str | None = None,
        name: str | None = None,
        statuses: tuple[str, ...] | None = None,
    ) -> list[Job]:
        clauses: list[str] = []
        params: list[object] = []
        if user is not None:
            clauses.append("user = ?")
            params.append(user)
        if name is not None:
            clauses.append("name = ?")
            params.append(name)
        if statuses is not None:
            if not statuses:
                return []
            placeholders = ", ".join("?" for _ in statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(statuses)
        if ids is None:
            query = _SELECT_JOB
            if clauses:
                query += " WHERE " + " AND ".join(clauses)
            with self._lock:
                rows = self._conn.execute(query + " ORDER BY id, idx", params).fetchall()
            return [_job_from_row(row) for row in rows]

        # Batch selectors so neither SQLite's expression depth nor its
        # bound-variable limit constrains the size of an array selection.
        selectors = list(dict.fromkeys(ids))
        whole_ids = {job_id for job_id, index in selectors if index is None}
        selectors = [
            (job_id, index) for job_id, index in selectors
            if index is None or job_id not in whole_ids
        ]
        rows = []
        with self._lock:
            for offset in range(0, len(selectors), 400):
                matches = []
                key_params: list[int] = []
                for job_id, index in selectors[offset:offset + 400]:
                    key_params.append(job_id)
                    if index is None:
                        matches.append("id = ?")
                    else:
                        matches.append("(id = ? AND idx = ?)")
                        key_params.append(index)
                where = [*clauses, "(" + " OR ".join(matches) + ")"]
                query = _SELECT_JOB + " WHERE " + " AND ".join(where)
                rows.extend(self._conn.execute(query, params + key_params).fetchall())
        rows.sort(key=lambda row: (row["id"], row["idx"]))
        return [_job_from_row(row) for row in rows]

    def pending_jobs(self) -> list[Job]:
        return self.list_jobs(statuses=(PEND,))

    def set_status(
        self,
        job_id: int,
        index: int,
        status: str,
        *,
        now: float,
        reason: str = "",
        exit_code: int | None = None,
        term_signal: int | None = None,
        pgid: int | None = None,
        exec_host: str | None = None,
    ) -> None:
        """Move a job to ``status`` and record the transition.

        ``start_time`` is kept from the first RUN, ``end_time`` is set for
        DONE/EXIT, and optional execution details are only replaced when
        given. ``reason`` replaces the job's reason, so pass ``""`` to clear it.
        """
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT start_time, end_time FROM jobs WHERE id = ? AND idx = ?",
                (job_id, index),
            ).fetchone()
            if row is None:
                raise LsfError(f"Job <{_display_id(job_id, index)}> is not found")
            start_time = row["start_time"]
            if status == RUN and start_time is None:
                start_time = now
            end_time = row["end_time"]
            if status in (DONE, EXIT):
                end_time = now
            self._conn.execute(
                """
                UPDATE jobs SET
                    status = ?, reason = ?, start_time = ?, end_time = ?,
                    exit_code = COALESCE(?, exit_code),
                    term_signal = COALESCE(?, term_signal),
                    pgid = COALESCE(?, pgid),
                    exec_host = COALESCE(?, exec_host)
                WHERE id = ? AND idx = ?
                """,
                (
                    status,
                    reason,
                    start_time,
                    end_time,
                    exit_code,
                    term_signal,
                    pgid,
                    exec_host,
                    job_id,
                    index,
                ),
            )
            self._insert_event(job_id, index, now, status, reason)

    def set_usage(
        self, job_id: int, index: int, *, cpu_s: float, maxrss_kb: int
    ) -> None:
        """Record the resources a finished job consumed."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE jobs SET cpu_s = ?, maxrss_kb = ? WHERE id = ? AND idx = ?",
                (cpu_s, maxrss_kb, job_id, index),
            )

    def set_output_note(self, job_id: int, index: int, note: str) -> None:
        """Record why a requested output file was not created."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE jobs SET output_note = ? WHERE id = ? AND idx = ?",
                (note, job_id, index),
            )

    def set_reason(self, job_id: int, index: int, reason: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE jobs SET reason = ? WHERE id = ? AND idx = ?",
                (reason, job_id, index),
            )

    def add_event(
        self, job_id: int, index: int, now: float, kind: str, reason: str = ""
    ) -> None:
        with self._lock, self._conn:
            self._insert_event(job_id, index, now, kind, reason)

    def list_events(self, job_id: int, index: int) -> list[dict]:
        """Every recorded event for one element, oldest first (bhist -l)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT time, kind, reason FROM events WHERE job_id = ? AND idx = ?"
                " ORDER BY time, seq",
                (job_id, index),
            ).fetchall()
        return [
            {"time": row["time"], "kind": row["kind"], "reason": row["reason"]}
            for row in rows
        ]

    #: Columns bmod may change on a pending job.
    MODIFIABLE = frozenset(
        (
            "name", "queue", "slots", "mem_request_mb", "mem_limit_mb",
            "runtime_limit_s", "pending_limit_s", "stdout_path", "stderr_path",
            "stdin_path", "stdout_overwrite", "stderr_overwrite",
            "project", "priority", "dependencies", "resource_requirement",
        )
    )

    def update_fields(
        self, job_id: int, index: int, fields: dict[str, object]
    ) -> None:
        """Set the given modifiable columns on one job element (bmod)."""
        unknown = set(fields) - self.MODIFIABLE
        if unknown:
            raise LsfError(f"Cannot modify field(s): {', '.join(sorted(unknown))}")
        if not fields:
            return
        assignments = ", ".join(f"{column} = ?" for column in fields)
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE jobs SET {assignments} WHERE id = ? AND idx = ?",
                (*fields.values(), job_id, index),
            )

    def state_durations(self, job_id: int, index: int, now: float) -> dict[str, float]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT time, kind FROM events WHERE job_id = ? AND idx = ?"
                " ORDER BY time, seq",
                (job_id, index),
            ).fetchall()
        durations: dict[str, float] = {}
        state: str | None = None
        since = 0.0
        for row in rows:
            if row["kind"] not in _STATES:
                continue
            moment = row["time"]
            if state is not None and moment > since:
                durations[state] = durations.get(state, 0.0) + (moment - since)
            state = row["kind"]
            since = moment
        if state is not None and now > since:
            durations[state] = durations.get(state, 0.0) + (now - since)
        return durations

    def running_totals(self) -> RunningTotals:
        with self._lock:
            rows = self._conn.execute(
                "SELECT queue, user, array_id, slots, mem_request_mb"
                " FROM jobs WHERE status = ?",
                (RUN,),
            ).fetchall()
        slots = 0
        memory_mb = 0
        slots_by_queue: dict[str, int] = {}
        slots_by_user: dict[str, int] = {}
        elements_by_array: dict[int, int] = {}
        for row in rows:
            slots += row["slots"]
            memory_mb += row["mem_request_mb"]
            queue = row["queue"]
            slots_by_queue[queue] = slots_by_queue.get(queue, 0) + row["slots"]
            user = row["user"]
            slots_by_user[user] = slots_by_user.get(user, 0) + row["slots"]
            array_id = row["array_id"]
            if array_id is not None:
                elements_by_array[array_id] = elements_by_array.get(array_id, 0) + 1
        return RunningTotals(
            slots=slots,
            memory_mb=memory_mb,
            slots_by_queue=slots_by_queue,
            slots_by_user=slots_by_user,
            elements_by_array=elements_by_array,
        )

    def _insert_event(
        self, job_id: int, index: int, now: float, kind: str, reason: str
    ) -> None:
        self._conn.execute(
            "INSERT INTO events (job_id, idx, time, kind, reason) VALUES (?, ?, ?, ?, ?)",
            (job_id, index, now, kind, reason),
        )
