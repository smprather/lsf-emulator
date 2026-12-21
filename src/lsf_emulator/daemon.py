"""mbatchd: the daemon that owns LSF emulator state.

The daemon is started by double-forking so it outlives the command that
launched it. Two flocks guard the lifecycle: ``startup.lock`` serializes
starters, and ``mbatchd.lock`` is held for the daemon's whole life, which is
what makes "is it running?" answerable even with a stale pid file.
"""

import contextlib
import fcntl
import grp
import logging
import os
import shutil
import signal
import socket
import socketserver
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from . import __version__, executor, namespaces
from .config import (
    HostConfig,
    Roots,
    Settings,
    load_settings,
    memory_to_mb,
    queue_allows_user,
    write_default_config,
)
from .errors import LsfError
from .models import (
    DONE,
    EXIT,
    FINISHED,
    PEND,
    PSUSP,
    RUN,
    SSUSP,
    UNKWN,
    USUSP,
    Job,
)
from .patterns import substitute
from .protocol import decode, encode, response_error, response_ok
from .resources import validate_selection
from .scheduler import dependency_selectors, effective_pending_limit, placements
from .store import Store

#: How long `start` waits for the daemon to accept connections.
START_TIMEOUT = 10.0

_POLL_INTERVAL = 0.05

#: The exit reason LSF shows when a job stays pending past its limit.
_PENDING_LIMIT_REASON = "pending time limit reached"


@dataclass(frozen=True)
class DaemonStatus:
    running: bool
    pid: int | None = None


class _DaemonStop(Exception):
    """Raised in the main thread when mbatchd receives SIGTERM or SIGINT."""


def _request_daemon_stop(signum: int, frame: object) -> None:
    raise _DaemonStop()


def status(roots: Roots) -> DaemonStatus:
    """Report whether mbatchd is running for this root."""
    pid = _read_pid(roots.pid_file)
    if pid is None or not _pid_alive(pid):
        return DaemonStatus(running=False)
    if not _lock_held(roots.lock_file):
        # A live pid without the daemon lock is a stale (or recycled) pid.
        return DaemonStatus(running=False)
    return DaemonStatus(running=True, pid=pid)


def start(roots: Roots, *, wait: bool = True) -> DaemonStatus:
    """Start mbatchd if it is not running and return its status."""
    roots.ensure()
    with _locked(roots.startup_lock) as lock_fd:
        current = status(roots)
        if current.running:
            return current
        write_default_config(roots)
        # Parse the config in the starter so a bad value fails fast with a
        # clear message instead of a startup timeout.
        settings = load_settings(roots)
        _check_emulated_hosts(settings)
        _remove_stale(roots)
        _spawn(roots, lock_fd, settings)
        if not wait:
            return status(roots)
        try:
            return _wait_ready(roots, START_TIMEOUT)
        except LsfError:
            with contextlib.suppress(Exception):
                stop(roots, timeout=1.0)
            raise


def stop(roots: Roots, *, timeout: float = 10.0) -> bool:
    """Stop mbatchd, escalating from shutdown to TERM and KILL.

    Returns False when no daemon was running.
    """
    current = status(roots)
    if not current.running:
        return False
    pid = current.pid
    # Imported here because client.py imports this module.
    from .client import call

    with contextlib.suppress(LsfError):
        call(roots, "shutdown", autostart=False, timeout=min(timeout, 5.0))
    if not _wait_gone(pid, timeout):
        _signal(pid, signal.SIGTERM)
        if not _wait_gone(pid, 2.0):
            _signal(pid, signal.SIGKILL)
            if not _wait_gone(pid, 2.0):
                raise LsfError(f"mbatchd (pid {pid}) did not stop.")
    if not status(roots).running:
        _remove_stale(roots)
    return True


def serve(roots: Roots, settings: Settings | None = None) -> None:
    """Run mbatchd in the current process until it is asked to shut down."""
    roots.ensure()
    _configure_logging(roots)
    lock_fd = _acquire_lock(roots.lock_file)
    if lock_fd is None:
        logging.info("another mbatchd already owns the lock; exiting")
        return
    try:
        write_default_config(roots)
        _write_pid(roots)
        if settings is None:
            settings = load_settings(roots)
            _check_emulated_hosts(settings)
        store = Store(roots.state_db)
        try:
            # Jobs still recorded as running after a crash lost their daemon:
            # LSF marks them unknown, and only bkill/reset clears them.
            now = time.time()
            for job in store.list_jobs(statuses=(RUN, USUSP, SSUSP)):
                store.set_status(
                    job.id, job.index, UNKWN, now=now, reason="Daemon restarted"
                )
            Daemon(roots, settings, store).serve_forever()
        finally:
            store.close()
    finally:
        with contextlib.suppress(FileNotFoundError):
            roots.pid_file.unlink()
        os.close(lock_fd)


def _check_emulated_hosts(settings: Settings) -> None:
    for host in settings.hosts:
        if not host.emulated:
            continue
        try:
            subprocess.run(
                namespaces.command(host.name, host.hidden_paths), stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=START_TIMEOUT, check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            detail = (getattr(exc, "stderr", "") or str(exc)).strip()
            raise LsfError(
                f"Emulated host <{host.name}> requires available unprivileged user,"
                f" mount and UTS namespaces: {detail}"
            ) from None


class Daemon:
    """Dispatches protocol requests to their handlers."""

    #: How long a job may take to die after TERM before it is KILLed.
    KILL_GRACE = 5.0

    def __init__(self, roots: Roots, settings: Settings, store: Store) -> None:
        self.roots = roots
        self.settings = settings
        self.store = store
        self.stopping = False
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._halt = threading.Event()
        self._scheduler: threading.Thread | None = None
        self._monitors: list[threading.Thread] = []
        #: (id, index) -> reason to record when its process dies, for jobs
        #: the daemon itself signalled (bkill, runtime limit).
        self._signalled: dict[tuple[int, int], str] = {}
        #: (id, index) -> deadline after which a TERMed job is KILLed.
        self._kill_deadlines: dict[tuple[int, int], float] = {}
        self._handlers = {
            "status": self._status,
            "shutdown": self._shutdown,
            "submit": self._submit,
            "wait_jobs": self._wait_jobs,
            "query_jobs": self._query_jobs,
            "history": self._history,
            "kill": self._kill,
            "stop": self._stop,
            "resume": self._resume,
            "peek": self._peek,
            "modify": self._modify,
            "accounting": self._accounting,
            "cluster": self._cluster,
        }

    def handle(self, req: dict) -> dict:
        """Turn one request into one response message."""
        cmd = req.get("cmd")
        handler = self._handlers.get(cmd)
        if handler is None:
            return response_error(f"Unknown command: {cmd}")
        try:
            return response_ok(handler(req.get("args") or {}))
        except LsfError as exc:
            return response_error(exc.message, exc.exit_code)
        except Exception:
            logging.exception("mbatchd failed to handle %r", cmd)
            return response_error("Internal error.")

    def _status(self, args: dict) -> dict:
        return {"running": True, "pid": os.getpid(), "version": __version__}

    def _shutdown(self, args: dict) -> dict:
        self.stopping = True
        return {"stopping": True}

    def _submit(self, args: dict) -> dict:
        """Record a submission (an array's every element) and wake the scheduler."""
        queue_name = args["queue"]
        queue = self.settings.queue(queue_name)
        if queue is None:
            raise LsfError(f"Queue <{queue_name}> does not exist. Job not submitted.")
        submitter = args.get("user", "")
        if not queue_allows_user(queue, submitter):
            raise LsfError(
                f"User <{submitter}> is not allowed to submit to queue"
                f" <{queue_name}>. Job not submitted."
            )
        command = args.get("command")
        if command is None:
            command = args.get("script")
        if not command:
            raise LsfError("No command or job script. Job not submitted.")
        dependencies = args.get("dependencies") or ""
        if dependencies:
            self._validate_dependencies(dependencies)
        requirement = args.get("resource_requirement") or ""
        validate_selection(requirement, self.settings.hosts)
        now = time.time()
        indices = args.get("indices")
        elements = list(indices) if indices else [0]
        job_id = self.store.next_job_id()
        project = args.get("project", "default")
        user = args.get("user", "")
        cwd = args.get("cwd", os.getcwd())
        # LSF resolves relative output paths against the submission directory;
        # the daemon's own working directory is unrelated, so make them absolute.
        stdout_pattern = _absolute_pattern(args.get("stdout"), cwd)
        stderr_pattern = _absolute_pattern(args.get("stderr"), cwd)
        stdout_overwrite = bool(args.get("stdout_overwrite", False))
        stderr_overwrite = bool(args.get("stderr_overwrite", False))
        stdin_pattern = _absolute_pattern(args.get("stdin_path"), cwd)
        resolved_cwds: dict[int, str] = {}
        for index in elements:
            resolved_cwd = _expand_pattern(cwd, job_id, index, project, user)
            if not Path(resolved_cwd).is_dir():
                raise LsfError(
                    f"CWD <{resolved_cwd}>: No such file or directory."
                    " Job not submitted."
                )
            resolved_cwds[index] = resolved_cwd
            if stdin_pattern is not None:
                stdin = Path(_expand_pattern(stdin_pattern, job_id, index, project, user))
                if not stdin.is_file():
                    raise LsfError(f"Input file <{stdin}> does not exist. Job not submitted.")
            for pattern in (stdout_pattern, stderr_pattern):
                if pattern is None:
                    continue
                path = Path(_expand_pattern(pattern, job_id, index, project, user))
                if not path.parent.is_dir():
                    raise LsfError(
                        f"Output file <{path}>: No such file or directory."
                        " Job not submitted."
                    )
        name = args.get("name") or _default_job_name(command)
        # The bsub client resolves memory values to MB before submitting.
        mem_limit = args.get("mem_limit_mb")
        env = args.get("env") or {}
        env_text = "\0".join(f"{key}={value}" for key, value in env.items())
        jobs = []
        for index in elements:
            job_dir = self.roots.jobs_dir / f"{job_id}.{index}"
            jobs.append(
                Job(
                    id=job_id,
                    index=index,
                    array_id=job_id if indices else None,
                    name=name,
                    user=user,
                    queue=queue_name,
                    project=project,
                    status=PEND,
                    submit_time=now,
                    start_time=None,
                    end_time=None,
                    exit_code=None,
                    term_signal=None,
                    slots=args.get("slots", 1),
                    mem_request_mb=args.get("mem_request_mb", 0),
                    mem_limit_mb=mem_limit,
                    runtime_limit_s=args.get("runtime_limit_s"),
                    command=command,
                    cwd=resolved_cwds[index],
                    stdin_path=stdin_pattern,
                    stdout_path=stdout_pattern,
                    stderr_path=stderr_pattern,
                    stdout_overwrite=stdout_overwrite,
                    stderr_overwrite=stderr_overwrite,
                    pending_limit_s=args.get("pending_limit_s"),
                    output_spool=str(job_dir / "stdout"),
                    error_spool=str(job_dir / "stderr"),
                    pgid=None,
                    exec_host=None,
                    priority=args.get("priority", 0),
                    reason="Waiting for dispatch",
                    dependencies=dependencies,
                    resource_requirement=requirement,
                )
            )
        prepared = []
        try:
            for job in jobs:
                job_dir = Path(job.output_spool).parent
                job_dir.mkdir(mode=0o700, parents=True)
                prepared.append(job_dir)
                (job_dir / "env.submit").write_text(env_text)
            self.store.add_submission(jobs, args.get("max_running", 0))
        except Exception:
            for job_dir in prepared:
                shutil.rmtree(job_dir, ignore_errors=True)
            raise
        self.notify()
        return {"id": job_id, "indices": elements}

    def _validate_dependencies(self, expr: str) -> None:
        """Check a ``-w`` expression's syntax and that its jobs exist."""
        try:
            selectors = dependency_selectors(expr)
        except LsfError:
            raise LsfError(
                f"Invalid dependency <{expr}>. Job not submitted."
            ) from None
        for job_id, index in selectors:
            if not self.store.list_jobs(ids=[(job_id, index)]):
                display = f"{job_id}[{index}]" if index is not None else str(job_id)
                raise LsfError(
                    f"Dependency job <{display}> does not exist."
                    " Job not submitted."
                )

    def _wait_jobs(self, args: dict) -> dict:
        """Block until every selected element finished (bsub -K)."""
        ids = [(int(job_id), index) for job_id, index in args["ids"]]
        while True:
            jobs = self.store.list_jobs(ids=ids)
            if jobs and all(job.status in FINISHED for job in jobs):
                return {"jobs": [job_dict(job) for job in jobs]}
            if self.stopping:
                raise LsfError("mbatchd is shutting down.")
            time.sleep(0.1)

    def _query_jobs(self, args: dict) -> dict:
        """Jobs matching the client's filters, for bjobs and friends."""
        ids = (
            [(int(job_id), index) for job_id, index in args["ids"]]
            if args.get("ids")
            else None
        )
        statuses = tuple(args["statuses"]) if args.get("statuses") else None
        jobs = self.store.list_jobs(
            ids=ids,
            user=args.get("user"),
            name=args.get("name"),
            statuses=statuses,
        )
        return {"jobs": [job_dict(job) for job in jobs]}

    def _history(self, args: dict) -> dict:
        """Per-job time spent in each state, for bhist."""
        ids = (
            [(int(job_id), index) for job_id, index in args["ids"]]
            if args.get("ids")
            else None
        )
        since = args.get("since")
        now = time.time()
        rows = []
        for job in self.store.list_jobs(ids=ids, user=args.get("user")):
            if since is not None and (job.end_time or now) < since:
                continue
            durations = self.store.state_durations(job.id, job.index, now)
            states = {
                state: int(round(durations.get(state, 0.0)))
                for state in ("PEND", "PSUSP", "RUN", "USUSP", "SSUSP", "UNKWN")
            }
            row = {
                "id": job.id,
                "index": job.index,
                "display_id": job.display_id(),
                "user": job.user,
                "name": job.name,
                "states": states,
                "total": sum(states.values()),
            }
            if args.get("long"):
                row["events"] = self.store.list_events(job.id, job.index)
            rows.append(row)
        return {"rows": rows}

    def _accounting(self, args: dict) -> dict:
        """Finished jobs matching the client's filters, for bacct."""
        ids = (
            [(int(job_id), index) for job_id, index in args["ids"]]
            if args.get("ids")
            else None
        )
        since = args.get("since")
        jobs = self.store.list_jobs(
            ids=ids, user=args.get("user"), name=args.get("name"),
            statuses=(DONE, EXIT),
        )
        if since is not None:
            jobs = [job for job in jobs if (job.end_time or 0) >= since]
        return {"jobs": [job_dict(job) for job in jobs]}

    def _modify(self, args: dict) -> dict:
        """Apply bmod field changes to pending jobs, one element at a time."""
        requested = args.get("fields") or {}
        if "resource_requirement" in requested:
            validate_selection(requested["resource_requirement"], self.settings.hosts)
        with self._lock:
            jobs, ids = self._select_jobs(
                args, (PEND, PSUSP, RUN, USUSP, SSUSP, DONE, EXIT, UNKWN)
            )
            modified: list[str] = []
            not_modified: list[str] = []
            for job in jobs:
                fields = self._modify_fields(job, requested)
                if fields is None or job.status not in (PEND, PSUSP):
                    not_modified.append(job.display_id())
                    continue
                self.store.update_fields(job.id, job.index, fields)
                self.store.add_event(
                    job.id, job.index, time.time(), "modify",
                    ", ".join(sorted(fields)),
                )
                modified.append(job.display_id())
            self.notify()
            return {
                "modified": modified,
                "not_modified": not_modified,
                "not_found": self._not_found(ids, jobs),
            }

    def _modify_fields(self, job: Job, requested: dict) -> dict | None:
        """One job's concrete field changes, or None when they are invalid.

        Queue changes recheck existence and the queue's USERS list; output
        patterns are resolved against the job's directory and their parent
        must exist, exactly as at submission.
        """
        fields: dict[str, object] = {}
        if "queue" in requested:
            queue = self.settings.queue(requested["queue"])
            if queue is None or not queue_allows_user(queue, job.user):
                return None
            fields["queue"] = requested["queue"]
        for key in ("name", "slots", "mem_request_mb", "mem_limit_mb",
                    "runtime_limit_s", "pending_limit_s", "project", "priority",
                    "resource_requirement", "stdout_overwrite", "stderr_overwrite"):
            if key in requested:
                fields[key] = requested[key]
        if "dependencies" in requested:
            expr = requested["dependencies"]
            if expr:
                try:
                    self._validate_dependencies(expr)
                except LsfError:
                    return None
            fields["dependencies"] = expr
        updated = replace(job, project=fields.get("project", job.project))
        for key, column in (
            ("stdout", "stdout_path"), ("stderr", "stderr_path"), ("stdin", "stdin_path"),
        ):
            if key in requested:
                pattern = _absolute_pattern(requested[key], job.cwd)
                path = self._job_path(updated, pattern)
                if path is None or (not path.is_file() if key == "stdin" else not path.parent.is_dir()):
                    return None
                fields[column] = pattern
        return fields

    def _cluster(self, args: dict) -> dict:
        """Queue, host and user counts plus settings, for the cluster views."""
        active = self.store.list_jobs(
            statuses=(PEND, PSUSP, RUN, USUSP, SSUSP, UNKWN)
        )
        queues = []
        for queue in self.settings.queues:
            mine = [job for job in active if job.queue == queue.name]
            queues.append(
                {
                    "name": queue.name,
                    "priority": queue.priority,
                    "status": "Open:Active",
                    "max_jobs": queue.max_jobs,
                    "qjob_limit": queue.qjob_limit,
                    "ujob_limit": queue.ujob_limit,
                    "pjob_limit": queue.pjob_limit,
                    "hjob_limit": queue.hjob_limit,
                    "njobs": len(mine),
                    "pend": sum(job.status == PEND for job in mine),
                    "run": sum(job.status == RUN for job in mine),
                    "susp": sum(
                        job.status in (PSUSP, USUSP, SSUSP) for job in mine
                    ),
                    "description": queue.description,
                    "users": list(queue.users),
                    "hosts": list(queue.hosts),
                }
            )
        hosts = []
        for host in self.settings.hosts:
            on_host = [job for job in active if job.exec_host == host.name]
            used_slots = sum(job.slots for job in on_host if job.status in (RUN, USUSP, SSUSP))
            hosts.append({
                "name": host.name,
                "status": "ok",
                "slots": host.slots,
                "memory_mb": host.memory_mb,
                "max_jobs": host.max_jobs,
                "njobs": len(on_host),
                "run": sum(job.status == RUN for job in on_host),
                "ssusp": sum(job.status == SSUSP for job in on_host),
                "ususp": sum(job.status == USUSP for job in on_host),
                "rsv": 0,
                "free_slots": host.slots - used_slots,
                "host_type": host.host_type,
                "model": host.model,
                "cpu_factor": 1.0,
            })
        seen_users = {job.user for job in self.store.list_jobs()}
        users = []
        for user in sorted(seen_users | {job.user for job in active}):
            mine = [job for job in active if job.user == user]
            users.append(
                {
                    "user": user,
                    "njobs": len(mine),
                    "pend": sum(job.status == PEND for job in mine),
                    "run": sum(job.status == RUN for job in mine),
                    "ssusp": sum(job.status == SSUSP for job in mine),
                    "ususp": sum(job.status == USUSP for job in mine),
                    "rsv": 0,
                }
            )
        return {
            "queues": queues,
            "hosts": hosts,
            "users": users,
            "params": dict(self.settings.params),
            "default_queue": self.settings.default_queue,
            "sched_interval": self.settings.sched_interval,
            "cluster_name": self.settings.cluster_name,
            "host_name": self.settings.host().name,
            "version": __version__,
        }

    def _kill(self, args: dict) -> dict:
        """Terminate or signal the jobs a bkill command selected."""
        # Serialized with dispatch: a job killed while pending must not start.
        with self._lock:
            return self._kill_locked(args)

    def _select_jobs(
        self, args: dict, statuses: tuple[str, ...]
    ) -> tuple[list[Job], list[tuple[int, int | None]] | None]:
        """The jobs a job-control command selected, and their requested IDs.

        Shared by bkill, bstop, bresume and bpeek: IDs (0 meaning all of the
        caller's jobs), a ``-J`` name, a ``-q`` queue and a ``-u`` user all
        combine as filters over the store.
        """
        ids = (
            [(int(job_id), index) for job_id, index in args["ids"]]
            if args.get("ids")
            else None
        )
        if ids is not None and any(job_id == 0 for job_id, _ in ids):
            ids = None  # ID 0 means all of the caller's jobs.
        jobs = self.store.list_jobs(
            ids=ids, user=args.get("user"), name=args.get("name"), statuses=statuses
        )
        if args.get("queue"):
            jobs = [job for job in jobs if job.queue == args["queue"]]
        return jobs, ids

    @staticmethod
    def _not_found(
        ids: list[tuple[int, int | None]] | None, jobs: list[Job]
    ) -> list[str]:
        """Requested selectors that matched no job, as display strings."""
        return [
            f"{job_id}[{index}]" if index is not None else str(job_id)
            for job_id, index in ids or ()
            if not any(
                job.id == job_id and (index is None or job.index == index)
                for job in jobs
            )
        ]

    def _kill_locked(self, args: dict) -> dict:
        sig = args.get("signal", signal.SIGTERM)
        if args.get("pending_only"):
            statuses: tuple[str, ...] = (PEND, PSUSP)
        elif args.get("running_only"):
            statuses = (RUN, USUSP, SSUSP)
        else:
            statuses = (PEND, PSUSP, RUN, USUSP, SSUSP, UNKWN)
        jobs, ids = self._select_jobs(args, statuses)
        matched: list[str] = []
        now = time.time()
        for job in jobs:
            matched.append(job.display_id())
            if job.status in (PEND, PSUSP, UNKWN):
                # UNKWN has no trustworthy process group left to signal.
                self.store.set_status(
                    job.id, job.index, EXIT, now=now, reason="TERM_ADMIN"
                )
            elif sig == signal.SIGSTOP:
                self.signal_job(job, sig)
                self.store.set_status(job.id, job.index, USUSP, now=now)
            elif sig == signal.SIGCONT:
                self.signal_job(job, sig)
                self.store.set_status(job.id, job.index, RUN, now=now)
            else:
                reason = "TERM_ADMIN" if sig in (signal.SIGTERM, signal.SIGKILL) else ""
                self.signal_job(job, sig, reason)
                if sig in (signal.SIGTERM, signal.SIGKILL):
                    # Escalate to KILL if the job ignores TERM.
                    self._kill_deadlines[(job.id, job.index)] = now + self.KILL_GRACE
        self.notify()
        return {"matched": matched, "not_found": self._not_found(ids, jobs)}

    # Statuses bstop and bresume act on: everything not finished or unknown.
    _SUSPENDABLE = (PEND, PSUSP, RUN, USUSP, SSUSP)

    def _stop(self, args: dict) -> dict:
        """Suspend the selected jobs: PEND to PSUSP, RUN to USUSP (bstop)."""
        with self._lock:
            jobs, ids = self._select_jobs(args, self._SUSPENDABLE)
            matched: list[str] = []
            now = time.time()
            for job in jobs:
                matched.append(job.display_id())
                if job.status == PEND:
                    self.store.set_status(
                        job.id, job.index, PSUSP, now=now, reason="Stopped by user"
                    )
                elif job.status == RUN:
                    self.signal_job(job, signal.SIGSTOP)
                    self.store.set_status(job.id, job.index, USUSP, now=now)
            self.notify()
            return {"matched": matched, "not_found": self._not_found(ids, jobs)}

    def _resume(self, args: dict) -> dict:
        """Resume suspended jobs: PSUSP to PEND, USUSP to RUN (bresume)."""
        with self._lock:
            jobs, ids = self._select_jobs(args, self._SUSPENDABLE)
            matched: list[str] = []
            now = time.time()
            for job in jobs:
                matched.append(job.display_id())
                if job.status == PSUSP:
                    self.store.set_status(
                        job.id, job.index, PEND, now=now,
                        reason="Waiting for dispatch",
                    )
                elif job.status == USUSP:
                    self.signal_job(job, signal.SIGCONT)
                    self.store.set_status(job.id, job.index, RUN, now=now)
            self.notify()
            return {"matched": matched, "not_found": self._not_found(ids, jobs)}

    def _peek(self, args: dict) -> dict:
        """The current output and error text of the selected jobs (bpeek)."""
        with self._lock:
            jobs, ids = self._select_jobs(
                args, (PEND, PSUSP, RUN, DONE, EXIT, USUSP, SSUSP, UNKWN)
            )
        return {
            "jobs": [
                {
                    "display_id": job.display_id(),
                    "stdout": self._read_output(job, "stdout"),
                    "stderr": self._read_output(job, "stderr"),
                }
                for job in jobs
            ],
            "not_found": self._not_found(ids, jobs),
        }

    def _read_output(self, job: Job, stream: str) -> str:
        """A job's output text so far, spool temp file included.

        With direct output the job writes its target file live. With buffered
        output it writes ``<stream>.tmp`` in the spool directory until the
        job finishes, and bpeek must show that file in the meantime.
        """
        job_dir = self.roots.jobs_dir / f"{job.id}.{job.index}"
        tmp = job_dir / f"{stream}.tmp"
        spool_name = job.output_spool if stream == "stdout" else job.error_spool
        spool = Path(spool_name) if spool_name else job_dir / stream
        for path in (tmp, spool):
            with contextlib.suppress(OSError):
                return path.read_text(errors="replace")
        # Jobs recorded by older versions could have redirected output and
        # never written a separate spool.
        if job.start_time is not None:
            pattern = job.stdout_path if stream == "stdout" else job.stderr_path
            target = self._job_path(job, pattern)
            if target is not None and target.is_file():
                with contextlib.suppress(OSError):
                    return target.read_text(errors="replace")
        return ""

    def serve_forever(self) -> None:
        """Serve requests until a client asks for shutdown."""
        path = self.roots.socket_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        server = _Server(path, self)
        self._scheduler = threading.Thread(
            target=self._scheduler_loop, name="lsf-emulator-scheduler", daemon=True
        )
        self._scheduler.start()
        logging.info("mbatchd listening on %s (pid %d)", path, os.getpid())
        old_handlers = {
            sig: signal.signal(sig, _request_daemon_stop)
            for sig in (signal.SIGTERM, signal.SIGINT)
        }
        try:
            try:
                server.serve_forever()
            except _DaemonStop:
                logging.info("mbatchd received a termination signal")
        finally:
            for sig, handler in old_handlers.items():
                signal.signal(sig, handler)
            self._halt.set()
            self._wake.set()
            if self._scheduler is not None:
                self._scheduler.join(timeout=5)
            self._terminate_jobs()
            server.server_close()
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
            logging.info("mbatchd stopped")

    # -- Scheduling ---------------------------------------------------

    def notify(self) -> None:
        """Wake the scheduler so a state change is considered immediately."""
        self._wake.set()

    def _scheduler_loop(self) -> None:
        while not self._halt.is_set():
            self._wake.wait(self.settings.sched_interval)
            self._wake.clear()
            if self._halt.is_set():
                break
            with self._lock:
                now = time.time()
                try:
                    self.check_pending_limits(now)
                    self.dispatch_once(now)
                    self.check_runtime_limits(now)
                except Exception:
                    logging.exception("scheduler tick failed")

    def dispatch_once(self, now: float) -> int:
        """Start every pending job that fits, and record why the rest wait."""
        queues = {queue.name: queue for queue in self.settings.queues}
        pending = self.store.pending_jobs()
        if not pending:
            return 0
        array_caps = {
            job.array_id: self.store.array_max_running(job.array_id)
            for job in pending
            if job.array_id is not None
        }
        occupying = self.store.list_jobs(statuses=(RUN, USUSP, SSUSP))
        jobs_by_id: dict[int, list[Job]] = {}
        for known in self.store.list_jobs():
            jobs_by_id.setdefault(known.id, []).append(known)
        chosen, waiting = placements(
            pending, self.settings.hosts, occupying, queues,
            array_max_running=array_caps, jobs_by_id=jobs_by_id,
        )
        dispatched = 0
        for job, host in chosen:
            try:
                self.run_job(job, now, host)
            except OSError as exc:
                logging.exception("failed to start job %s", job.display_id())
                self.store.set_status(
                    job.id, job.index, EXIT, now=now, reason=str(exc), exit_code=126
                )
            else:
                dispatched += 1
        for job, reason in waiting:
            if job.reason != reason:
                self.store.set_reason(job.id, job.index, reason)
        return dispatched

    def run_job(self, job: Job, now: float, host: HostConfig) -> None:
        """Start one job element as a local process and monitor it."""
        job_dir = self.roots.jobs_dir / f"{job.id}.{job.index}"
        job_dir.mkdir(parents=True, exist_ok=True)
        stdout_spool = Path(job.output_spool) if job.output_spool else job_dir / "stdout"
        stderr_spool = Path(job.error_spool) if job.error_spool else job_dir / "stderr"
        stdout_target = self._job_path(job, job.stdout_path)
        stderr_target = self._job_path(job, job.stderr_path)
        if stdout_target == stdout_spool:
            stdout_target = None
        if stderr_target == stderr_spool:
            stderr_target = None
        stdout_overwrite = job.stdout_overwrite
        stderr_overwrite = job.stderr_overwrite
        # Without an explicit -e/-eo, stderr is merged into the stdout target.
        if stderr_target is None and stdout_target is not None:
            stderr_target = stdout_target
            stderr_overwrite = stdout_overwrite
        stdin_path = self._job_path(job, job.stdin_path) or Path(os.devnull)
        # Keep the requested paths in the job environment even when the
        # execution host cannot create the files.
        resolved = replace(
            job,
            stdin_path=str(stdin_path),
            stdout_path=str(stdout_target or stdout_spool),
            stderr_path=str(stderr_target or stderr_spool),
        )
        hidden_outputs = list(dict.fromkeys(
            target for target in (stdout_target, stderr_target)
            if target is not None and _hidden_by_host(host, target)
        ))
        if stdout_target is not None and stdout_target in hidden_outputs:
            stdout_target = None
            stdout_overwrite = False
        if stderr_target is not None and stderr_target in hidden_outputs:
            stderr_target = None
            stderr_overwrite = False
        if hidden_outputs:
            note = _output_note(host, hidden_outputs)
            self.store.set_output_note(job.id, job.index, note)
            self.store.add_event(job.id, job.index, now, "output", note)
        # With LSB_STDOUT_DIRECT=N the process writes to spool files that are
        # copied to the requested paths when it finishes.
        spawn_stdout, spawn_stderr = stdout_spool, stderr_spool
        copies: list[tuple[Path, Path, Path, bool]] = []
        if not self.settings.stdout_direct:
            if stdout_target is not None:
                spawn_stdout = job_dir / "stdout.tmp"
                copies.append(
                    (spawn_stdout, stdout_spool, stdout_target, stdout_overwrite)
                )
            if stderr_target is not None:
                spawn_stderr = job_dir / "stderr.tmp"
                copies.append(
                    (spawn_stderr, stderr_spool, stderr_target, stderr_overwrite)
                )
        script_path = job_dir / "job.sh"
        script_path.write_text(
            executor.build_script(job.command, job.cwd, job.mem_limit_mb)
        )
        env = executor.job_environment(
            self._base_environment(job_dir),
            resolved,
            hostname=host.name,
            script_path=script_path,
            submit_host=self.settings.host().name,
        )
        (job_dir / "env").write_text(
            "\0".join(f"{key}={value}" for key, value in sorted(env.items()))
        )
        command = None
        if host.emulated:
            command = namespaces.command(
                host.name, host.hidden_paths, script_path, stdin_path if job.stdin_path else None,
            )
        spawned = executor.spawn(
            script_path,
            env,
            stdin_path=Path(os.devnull) if command else stdin_path,
            stdout_path=spawn_stdout,
            stderr_path=spawn_stderr,
            stdout_destination=stdout_target if self.settings.stdout_direct else None,
            stderr_destination=stderr_target if self.settings.stdout_direct else None,
            stdout_overwrite=stdout_overwrite,
            stderr_overwrite=stderr_overwrite,
            command=command,
        )
        self.store.set_status(
            job.id, job.index, RUN, now=now, pgid=spawned.pgid, exec_host=host.name
        )
        monitor = threading.Thread(
            target=self._monitor,
            args=(resolved, spawned, copies),
            name=f"lsf-emulator-monitor-{job.id}.{job.index}",
            daemon=True,
        )
        with self._lock:
            self._monitors.append(monitor)
        monitor.start()

    def _base_environment(self, job_dir: Path) -> dict[str, str]:
        """The submitter's environment snapshot, or the daemon's own if none."""
        env_file = job_dir / "env.submit"
        if not env_file.exists():
            return dict(os.environ)
        text = env_file.read_text()
        return dict(
            item.split("=", 1) for item in text.split("\0") if "=" in item
        )

    def _job_path(self, job: Job, pattern: str | None) -> Path | None:
        if pattern is None:
            return None
        return Path(_expand_pattern(pattern, job.id, job.index, job.project, job.user))

    def _monitor(
        self, job: Job, spawned: executor.Spawned,
        copies: list[tuple[Path, Path, Path, bool]],
    ) -> None:
        result = executor.wait(spawned.pid)
        now = time.time()
        for writer in spawned.output_writers:
            # A background descendant can retain a pipe after the job exits.
            writer.join(timeout=self.KILL_GRACE)
        self._finish_output_copies(copies)
        key = (job.id, job.index)
        with self._lock:
            reason = self._signalled.pop(key, "")
            self._kill_deadlines.pop(key, None)
        if result.exit_code == 0:
            status, reason = DONE, ""
        else:
            status = EXIT
            if not reason:
                reason = self._signal_reason(result)
        self.store.set_status(
            job.id, job.index, status, now=now, reason=reason,
            exit_code=result.exit_code, term_signal=result.term_signal,
        )
        self.store.set_usage(
            job.id, job.index, cpu_s=result.cpu_s, maxrss_kb=result.maxrss_kb
        )
        self.store.add_event(
            job.id, job.index, now, "rusage",
            f"cpu={result.cpu_s:.2f}s maxrss={result.maxrss_kb}KB",
        )
        self.notify()
        with self._lock:
            with contextlib.suppress(ValueError):
                self._monitors.remove(threading.current_thread())

    @staticmethod
    def _finish_output_copies(
        copies: list[tuple[Path, Path, Path, bool]],
    ) -> None:
        """Move buffered streams to spools and copy them to their targets.

        Streams sharing a target are written together and an overwrite target
        is truncated once, so neither stream clobbers the other.
        """
        entries_by_target: dict[Path, list[tuple[Path, Path]]] = {}
        overwrite_by_target: dict[Path, bool] = {}
        for source, spool, target, overwrite in copies:
            entries_by_target.setdefault(target, []).append((source, spool))
            overwrite_by_target[target] = (
                overwrite_by_target.get(target, False) or overwrite
            )
        for target, entries in entries_by_target.items():
            for source, spool in entries:
                try:
                    source.replace(spool)
                except OSError:
                    logging.exception("failed to move job output into %s", spool)
            mode = "wb" if overwrite_by_target[target] else "ab"
            try:
                with target.open(mode) as destination:
                    for _source, spool in entries:
                        with spool.open("rb") as output:
                            shutil.copyfileobj(output, destination)
            except OSError:
                logging.exception("failed to write job output to %s", target)

    @staticmethod
    def _signal_reason(result: executor.JobExit) -> str:
        if result.exit_code is not None:
            return f"exit code {result.exit_code}"
        try:
            return signal.Signals(result.term_signal).name
        except ValueError:
            return f"signal {result.term_signal}"

    def check_pending_limits(self, now: float) -> int:
        """EXIT jobs whose accumulated PEND time reached their limit."""
        queues = {queue.name: queue for queue in self.settings.queues}
        expired = 0
        for job in self.store.list_jobs(statuses=(PEND,)):
            limit = effective_pending_limit(job, queues.get(job.queue))
            if not limit:
                continue
            pending_s = self.store.state_durations(job.id, job.index, now).get(PEND, 0.0)
            if pending_s >= limit:
                self.store.set_status(
                    job.id, job.index, EXIT, now=now, reason=_PENDING_LIMIT_REASON,
                )
                expired += 1
        return expired

    def check_runtime_limits(self, now: float) -> int:
        """TERM jobs past their runtime limit, KILLing those that linger."""
        terminated = 0
        for job in self.store.list_jobs(statuses=(RUN, USUSP, SSUSP)):
            key = (job.id, job.index)
            deadline = self._kill_deadlines.get(key)
            if deadline is not None:
                if now >= deadline:
                    self._signal_job(job, signal.SIGKILL)
                    self._kill_deadlines.pop(key, None)
                continue
            if job.status != RUN:
                continue
            if (
                job.runtime_limit_s is not None
                and job.start_time is not None
                and now - job.start_time >= job.runtime_limit_s
            ):
                self._kill_deadlines[key] = now + self.KILL_GRACE
                self._signalled[key] = "TERM_RUNLIMIT"
                self.store.set_reason(job.id, job.index, "TERM_RUNLIMIT")
                self._signal_job(job, signal.SIGTERM)
                terminated += 1
        return terminated

    def signal_job(self, job: Job, sig: int, reason: str = "") -> None:
        """Signal a job's process group, remembering why for its exit."""
        with self._lock:
            self._signal_job(job, sig, reason)

    def _signal_job(self, job: Job, sig: int, reason: str = "") -> None:
        if reason:
            self._signalled[(job.id, job.index)] = reason
        if job.pgid is None:
            return
        try:
            executor.signal_group(job.pgid, sig)
        except ProcessLookupError:
            pass

    def _terminate_jobs(self) -> None:
        """Stop every job the daemon still runs, then reap its monitors."""
        stopping = self.store.list_jobs(statuses=(RUN, USUSP, SSUSP))
        for job in stopping:
            self._signal_job(job, signal.SIGTERM, "TERM_ADMIN")
        deadline = time.monotonic() + self.KILL_GRACE
        while time.monotonic() < deadline:
            if not self.store.list_jobs(statuses=(RUN, USUSP, SSUSP)):
                break
            time.sleep(0.05)
        for job in self.store.list_jobs(statuses=(RUN, USUSP, SSUSP)):
            self._signal_job(job, signal.SIGKILL, "TERM_ADMIN")
        with self._lock:
            monitors = list(self._monitors)
        for monitor in monitors:
            monitor.join(timeout=self.KILL_GRACE)


class _Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    # The shutdown handler runs in a worker thread and calls shutdown();
    # joining that thread from server_close() would deadlock.
    block_on_close = False

    def __init__(self, path: Path, daemon: Daemon) -> None:
        self.daemon = daemon
        super().__init__(str(path), _RequestHandler)
        # The socket is the only way in; keep it private to the owner.
        os.chmod(path, 0o600)


class _RequestHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        line = self.rfile.readline()
        if not line:
            return
        try:
            req = decode(line)
        except LsfError as exc:
            self.wfile.write(encode(response_error(exc.message, exc.exit_code)))
            return
        daemon = self.server.daemon
        self.wfile.write(encode(daemon.handle(req)))
        self.wfile.flush()
        if daemon.stopping:
            self.server.shutdown()


def _hidden_by_host(host: HostConfig, path: Path) -> bool:
    """Whether an emulated host's mount namespace hides ``path``.

    The lexical path is checked as well as the resolved one: a symlink inside
    a hidden directory is itself hidden, so it cannot be used to reach a
    target outside the hidden tree.
    """
    if not host.hidden_paths:
        return False
    candidates = [Path(os.path.normpath(path))]
    try:
        candidates.append(path.resolve(strict=False))
    except OSError:
        pass
    return any(
        candidate.is_relative_to(hidden)
        for candidate in candidates
        for hidden in host.hidden_paths
    )


def _output_note(host: HostConfig, paths: list[Path]) -> str:
    label = "Output file" if len(paths) == 1 else "Output files"
    listed = ", ".join(f"<{path}>" for path in paths)
    return f"{label} {listed} could not be created on execution host <{host.name}>"


def _expand_pattern(pattern: str, job_id: int, index: int, project: str, user: str) -> str:
    group = ""
    if "%G" in pattern:
        with contextlib.suppress(KeyError, OSError):
            group = grp.getgrgid(os.getgid()).gr_name
    return substitute(pattern, job_id=job_id, index=index, project=project, user=user, group=group)


def _absolute_pattern(pattern: str | None, cwd: str) -> str | None:
    """``pattern`` made absolute against ``cwd``, keeping its % patterns."""
    if pattern is None:
        return None
    path = Path(pattern)
    return pattern if path.is_absolute() else str(Path(cwd) / path)


def _default_job_name(command: str) -> str:
    """LSF's default job name: the command, or a script's first real line."""
    for line in command.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped
    return command.strip() or "job"


def job_dict(job: Job) -> dict:
    """A job as a JSON-safe dict: every field plus the LSF display ID."""
    return {**asdict(job), "display_id": job.display_id()}


def _spawn(roots: Roots, inherited_fd: int, settings: Settings) -> None:
    """Double-fork a daemon that survives the caller."""
    pid = os.fork()
    if pid:
        os.waitpid(pid, 0)
        return
    try:
        os.setsid()
        if os.fork():
            os._exit(0)
        # The daemon must not keep the startup lock alive.
        os.close(inherited_fd)
        _redirect_stdio()
        # Drop every other descriptor inherited from the launching process.
        os.closerange(3, os.sysconf("SC_OPEN_MAX"))
        serve(roots, settings)
    except BaseException:
        logging.exception("mbatchd failed to start")
    finally:
        os._exit(0)


def _redirect_stdio() -> None:
    devnull = os.open(os.devnull, os.O_RDWR)
    try:
        for fd in (0, 1, 2):
            os.dup2(devnull, fd)
    finally:
        if devnull > 2:
            os.close(devnull)


def _wait_ready(roots: Roots, timeout: float) -> DaemonStatus:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = status(roots)
        if current.running and _socket_ready(roots):
            return current
        time.sleep(_POLL_INTERVAL)
    raise LsfError(f"mbatchd failed to start; see {roots.log / 'mbatchd.log'}")


def _socket_ready(roots: Roots) -> bool:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(0.2)
    try:
        sock.connect(str(roots.socket_path()))
    except OSError:
        return False
    finally:
        sock.close()
    return True


def _wait_gone(pid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(_POLL_INTERVAL)
    return not _pid_alive(pid)


def _signal(pid: int, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, sig)


def _read_pid(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # kill(0) also succeeds for zombies, which are dead for our purposes.
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return True
    return stat.rsplit(")", 1)[-1].split()[0] != "Z"


def _lock_held(path: Path) -> bool:
    try:
        # Never create the lock file: status checks must not have side effects.
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _acquire_lock(path: Path) -> int | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def _write_pid(roots: Roots) -> None:
    tmp = roots.pid_file.with_suffix(".tmp")
    tmp.write_text(f"{os.getpid()}\n")
    os.replace(tmp, roots.pid_file)


def _remove_stale(roots: Roots) -> None:
    for path in (roots.pid_file, roots.socket_path()):
        with contextlib.suppress(FileNotFoundError):
            path.unlink()


def _configure_logging(roots: Roots) -> None:
    roots.log.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=str(roots.log / "mbatchd.log"),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        force=True,
    )
