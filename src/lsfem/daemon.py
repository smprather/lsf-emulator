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
import threading
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from . import executor
from .config import Roots, Settings, load_settings, memory_to_mb, write_default_config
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
from .scheduler import capacity, choose, pending_reason
from .store import Store

#: How long `start` waits for the daemon to accept connections.
START_TIMEOUT = 10.0

_POLL_INTERVAL = 0.05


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
        load_settings(roots)
        _remove_stale(roots)
        _spawn(roots, lock_fd)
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


def serve(roots: Roots) -> None:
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
        settings = load_settings(roots)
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
            logging.exception("mbatchd failed to handle %r", req)
            return response_error("Internal error.")

    def _status(self, args: dict) -> dict:
        return {"running": True, "pid": os.getpid()}

    def _shutdown(self, args: dict) -> dict:
        self.stopping = True
        return {"stopping": True}

    def _submit(self, args: dict) -> dict:
        """Record a submission (an array's every element) and wake the scheduler."""
        queue_name = args["queue"]
        if not any(queue.name == queue_name for queue in self.settings.queues):
            raise LsfError(f"Queue <{queue_name}> does not exist. Job not submitted.")
        command = args.get("command")
        if command is None:
            command = args.get("script")
        if not command:
            raise LsfError("No command or job script. Job not submitted.")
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
        for index in elements:
            for pattern in (stdout_pattern, stderr_pattern):
                if pattern is None:
                    continue
                path = Path(
                    substitute(pattern, job_id=job_id, index=index,
                               project=project, user=user)
                )
                if not path.parent.is_dir():
                    raise LsfError(
                        f"Output file <{path}>: No such file or directory."
                        " Job not submitted."
                    )
        name = args.get("name") or _default_job_name(command)
        if indices:
            self.store.add_array(
                job_id, name, tuple(indices), args.get("max_running", 0), now
            )
        # Memory options are expressed in LSF_UNIT_FOR_LIMITS, stored in MB.
        unit = self.settings.unit_for_limits
        mem_limit = args.get("mem_limit_mb")
        env = args.get("env") or {}
        env_text = "\0".join(f"{key}={value}" for key, value in env.items())
        for index in elements:
            job_dir = self.roots.jobs_dir / f"{job_id}.{index}"
            job_dir.mkdir(parents=True, exist_ok=True)
            (job_dir / "env.submit").write_text(env_text)
            self.store.add_job(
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
                    mem_request_mb=memory_to_mb(
                        args.get("mem_request_mb", 0), unit
                    ),
                    mem_limit_mb=(
                        memory_to_mb(mem_limit, unit) if mem_limit is not None else None
                    ),
                    runtime_limit_s=args.get("runtime_limit_s"),
                    command=command,
                    cwd=cwd,
                    stdin_path=args.get("stdin_path"),
                    stdout_path=stdout_pattern,
                    stderr_path=stderr_pattern,
                    output_spool=str(job_dir / "stdout"),
                    error_spool=str(job_dir / "stderr"),
                    pgid=None,
                    exec_host=None,
                    priority=args.get("priority", 0),
                    reason="Waiting for dispatch",
                )
            )
        self.notify()
        return {"id": job_id, "indices": elements}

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
            rows.append(
                {
                    "id": job.id,
                    "index": job.index,
                    "display_id": job.display_id(),
                    "user": job.user,
                    "name": job.name,
                    "states": states,
                    "total": sum(states.values()),
                }
            )
        return {"rows": rows}

    def _kill(self, args: dict) -> dict:
        """Terminate or signal the jobs a bkill command selected."""
        # Serialized with dispatch: a job killed while pending must not start.
        with self._lock:
            return self._kill_locked(args)

    def _kill_locked(self, args: dict) -> dict:
        sig = args.get("signal", signal.SIGTERM)
        ids = (
            [(int(job_id), index) for job_id, index in args["ids"]]
            if args.get("ids")
            else None
        )
        if ids is not None and any(job_id == 0 for job_id, _ in ids):
            ids = None  # ID 0 means all of the caller's jobs.
        if args.get("pending_only"):
            statuses: tuple[str, ...] = (PEND, PSUSP)
        elif args.get("running_only"):
            statuses = (RUN, USUSP, SSUSP)
        else:
            statuses = (PEND, PSUSP, RUN, USUSP, SSUSP, UNKWN)
        jobs = self.store.list_jobs(
            ids=ids, user=args.get("user"), name=args.get("name"), statuses=statuses
        )
        if args.get("queue"):
            jobs = [job for job in jobs if job.queue == args["queue"]]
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
        not_found = [
            f"{job_id}[{index}]" if index is not None else str(job_id)
            for job_id, index in ids or ()
            if not any(
                job.id == job_id and (index is None or job.index == index)
                for job in jobs
            )
        ]
        self.notify()
        return {"matched": matched, "not_found": not_found}

    def serve_forever(self) -> None:
        """Serve requests until a client asks for shutdown."""
        path = self.roots.socket_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        server = _Server(path, self)
        self._scheduler = threading.Thread(
            target=self._scheduler_loop, name="lsfem-scheduler", daemon=True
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
                    self.dispatch_once(now)
                    self.check_runtime_limits(now)
                except Exception:
                    logging.exception("scheduler tick failed")

    def dispatch_once(self, now: float) -> int:
        """Start every pending job that fits, and record why the rest wait."""
        host = self.settings.host()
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
        chosen = choose(pending, capacity(host, occupying), queues,
                        array_max_running=array_caps)
        dispatched = 0
        for job in chosen:
            try:
                self.run_job(job, now)
            except OSError as exc:
                logging.exception("failed to start job %s", job.display_id())
                self.store.set_status(
                    job.id, job.index, EXIT, now=now, reason=str(exc), exit_code=126
                )
            else:
                dispatched += 1
        # Reasons are computed against the capacity left after dispatch, so a
        # job that only lost out to a reservation says so.
        occupying = self.store.list_jobs(statuses=(RUN, USUSP, SSUSP))
        left = capacity(host, occupying)
        for job in self.store.pending_jobs():
            reason = pending_reason(
                job, left, queues, array_max_running=array_caps
            )
            if job.reason != reason:
                self.store.set_reason(job.id, job.index, reason)
        return dispatched

    def run_job(self, job: Job, now: float) -> None:
        """Start one job element as a local process and monitor it."""
        job_dir = self.roots.jobs_dir / f"{job.id}.{job.index}"
        job_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = self._job_path(job, job.stdout_path) or job_dir / "stdout"
        stderr_path = self._job_path(job, job.stderr_path) or job_dir / "stderr"
        stdin_path = self._job_path(job, job.stdin_path) or Path(os.devnull)
        # With LSB_STDOUT_DIRECT=N the process writes to spool files that are
        # copied to the requested paths when it finishes.
        spawn_stdout, spawn_stderr = stdout_path, stderr_path
        copies: list[tuple[Path, Path]] = []
        if not self.settings.stdout_direct:
            if job.stdout_path is not None:
                spawn_stdout = job_dir / "stdout.tmp"
                copies.append((spawn_stdout, stdout_path))
            if job.stderr_path is not None:
                spawn_stderr = job_dir / "stderr.tmp"
                copies.append((spawn_stderr, stderr_path))
        script_path = job_dir / "job.sh"
        script_path.write_text(
            executor.build_script(job.command, job.cwd, job.mem_limit_mb)
        )
        resolved = replace(
            job,
            stdin_path=str(stdin_path),
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
            output_spool=str(stdout_path),
            error_spool=str(stderr_path),
        )
        hostname = self.settings.host().name
        env = executor.job_environment(
            self._base_environment(job_dir),
            resolved,
            hostname=hostname,
            script_path=script_path,
        )
        (job_dir / "env").write_text(
            "\0".join(f"{key}={value}" for key, value in sorted(env.items()))
        )
        spawned = executor.spawn(
            script_path,
            env,
            stdin_path=stdin_path,
            stdout_path=spawn_stdout,
            stderr_path=spawn_stderr,
        )
        self.store.set_status(
            job.id, job.index, RUN, now=now, pgid=spawned.pgid, exec_host=hostname
        )
        monitor = threading.Thread(
            target=self._monitor,
            args=(resolved, spawned.pid, copies),
            name=f"lsfem-monitor-{job.id}.{job.index}",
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
        group = ""
        if "%G" in pattern:
            with contextlib.suppress(KeyError, OSError):
                group = grp.getgrgid(os.getgid()).gr_name
        return Path(
            substitute(
                pattern,
                job_id=job.id,
                index=job.index,
                project=job.project,
                user=job.user,
                group=group,
            )
        )

    def _monitor(
        self, job: Job, pid: int, copies: list[tuple[Path, Path]]
    ) -> None:
        result = executor.wait(pid)
        now = time.time()
        for source, target in copies:
            try:
                shutil.copyfile(source, target)
            except OSError:
                logging.exception("failed to copy %s to %s", source, target)
            else:
                source.unlink(missing_ok=True)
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
    def _signal_reason(result: executor.JobExit) -> str:
        if result.exit_code is not None:
            return f"exit code {result.exit_code}"
        try:
            return signal.Signals(result.term_signal).name
        except ValueError:
            return f"signal {result.term_signal}"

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


def _spawn(roots: Roots, inherited_fd: int) -> None:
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
        serve(roots)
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
