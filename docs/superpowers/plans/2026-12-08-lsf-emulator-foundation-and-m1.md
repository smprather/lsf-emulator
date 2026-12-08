# LSF Emulator: Foundation and First Commands Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a daemon-backed, single-host LSF emulator whose first milestone provides `bsub`, `bjobs`, `bhist`, and `bkill` faithfully enough to drive both longhaul LSF workflows.

**Architecture:** A Python daemon (`lsfem.daemon`) owns SQLite state and schedules jobs onto one local host; thin CLI clients talk to it over a Unix socket. Jobs run as local shell processes in their own process groups, with LSF environment variables, `%J`/`%I` file patterns, slots/memory accounting, and recorded state transitions.

**Tech Stack:** Python >= 3.11 (3.14 available), standard library only at runtime, pytest for tests, uv + hatchling for packaging.

**Spec:** `docs/superpowers/specs/2026-12-08-lsf-emulator-design.md`

**Scope:** This plan covers M0 (foundation) and M1 (`bsub`, `bjobs`, `bhist`, `bkill`) from the design. M2-M4 get their own plans later.

## Global Constraints

- Runtime code imports only the Python standard library; pytest is the only dev dependency.
- Linux, single host, one user per daemon instance; no root and no cgroups.
- Every command prints LSF-style messages; errors go to stderr with a non-zero exit code.
- Unsupported options fail loudly with a clear error; they are never silently ignored.
- Identity output (`-V`, `lsid`) says "LSF emulator"; the emulator does not claim to be real LSF.
- Tests set `LSFEM_ROOT` and `LSF_ENVDIR` inside `tmp_path`; nothing in the suite touches `~/.lsfem` or starts a daemon outside a test instance.
- The daemon is the only writer of `state.db`; CLI clients never open it.
- Integration tests drive CLI commands as subprocesses (`sys.executable -m lsfem.cli.<cmd>`) against a real daemon.
- `TZ=UTC` is set for every test subprocess and for time-formatting unit tests, so output is deterministic.
- The design doc is the authority for behavior; this plan is the authority for names, files, and test values.

## Review Focus

Five failure modes the spec implies but no task's happy path exercises:

1. **Daemon autostart race** - several clients start at once with no daemon running: exactly one daemon must win and every client must succeed.
2. **`bsub -K` exit status** - a job that exits 7 must make bsub exit 7, and a job killed while pending must make bsub exit 126, not 0.
3. **`bkill` process groups** - killing a running job must signal its whole process group (grandchildren included), and a killed PEND job must never dispatch afterwards.
4. **Array `%M` and slot release** - when a throttled element finishes, the next element must start promptly even when the queue was full.
5. **`bjobs <id>` on a finished job** - history is retained: an explicit ID still shows a DONE/EXIT job while bare `bjobs` hides finished jobs.

Each is pinned by a test in its owning task.

## File Structure

| File | Responsibility |
|------|----------------|
| `pyproject.toml` | Packaging, entry points, pytest config |
| `src/lsfem/__init__.py` | Version and emulator identity |
| `src/lsfem/errors.py` | `LsfError` with message and exit code |
| `src/lsfem/config.py` | Roots discovery, `lsf.conf` parsing, defaults |
| `src/lsfem/models.py` | `Job`, job-name/array parsing, status constants |
| `src/lsfem/patterns.py` | `%J`/`%I`/`%P`/`%U`/`%G` substitution |
| `src/lsfem/store.py` | SQLite schema and all state queries |
| `src/lsfem/protocol.py` | JSON-line request/response encoding |
| `src/lsfem/client.py` | Connect, autostart, call |
| `src/lsfem/daemon.py` | Server loop, lifecycle, request handlers, dispatch |
| `src/lsfem/scheduler.py` | Pure capacity and dispatch decisions |
| `src/lsfem/executor.py` | Spawn, wait, signal, job environment |
| `src/lsfem/output.py` | LSF-like table formatting |
| `src/lsfem/cli/common.py` | Shared option parsing and `main` wrapper |
| `src/lsfem/cli/bsub.py` | `bsub` |
| `src/lsfem/cli/bjobs.py` | `bjobs` |
| `src/lsfem/cli/bhist.py` | `bhist` |
| `src/lsfem/cli/bkill.py` | `bkill` |
| `src/lsfem/admin.py` | `lsfem` admin command |
| `tests/conftest.py` | Isolated-instance fixtures and CLI runner |
| `tests/unit/...`, `tests/integration/...`, `tests/acceptance/...` | Test suites |

---

### Task 1: Package skeleton and identity

**Files:**
- Create: `pyproject.toml`
- Create: `src/lsfem/__init__.py`
- Create: `src/lsfem/errors.py`
- Test: `tests/unit/test_identity.py`

**Interfaces:**
- Produces: `lsfem.__version__ == "0.1.0"`, `lsfem.EMULATOR_NAME == "LSF emulator"`, and `lsfem.errors.LsfError(message: str, exit_code: int = 255)` with attributes `.message` and `.exit_code`.

- [ ] **Step 1: Write `pyproject.toml`** with hatchling, `requires-python = ">=3.11"`, no runtime dependencies, a `dev` dependency group containing `pytest>=8`, `[tool.hatch.build.targets.wheel] packages = ["src/lsfem"]`, and pytest config `testpaths = ["tests"]` plus the marker `slow`. Do not add `[project.scripts]` yet; each command adds its entry point in its own task.
- [ ] **Step 2: Run `uv sync`** and confirm it creates `.venv` and `uv.lock` without errors.
- [ ] **Step 3: Write the failing test** `tests/unit/test_identity.py`:

```python
import lsfem
from lsfem.errors import LsfError

def test_identity():
    assert lsfem.__version__ == "0.1.0"
    assert lsfem.EMULATOR_NAME == "LSF emulator"

def test_lsf_error_carries_message_and_exit_code():
    err = LsfError("Queue <foo> does not exist. Job not submitted.")
    assert err.message == "Queue <foo> does not exist. Job not submitted."
    assert err.exit_code == 255
```

- [ ] **Step 4: Run `uv run pytest tests/unit/test_identity.py -v`.** Expected: collection error because `lsfem` does not exist.
- [ ] **Step 5: Implement** `src/lsfem/__init__.py` (version and `EMULATOR_NAME`) and `src/lsfem/errors.py` (`class LsfError(Exception)` storing `message` and `exit_code`, with `__str__` returning the message).
- [ ] **Step 6: Run `uv run pytest tests/unit/test_identity.py -v`.** Expected: 2 passed.
- [ ] **Step 7: Commit.**

```bash
git add pyproject.toml uv.lock src/lsfem/__init__.py src/lsfem/errors.py tests/unit/test_identity.py
git commit -m "feat: scaffold the lsfem package"
```

---

### Task 2: Roots and settings

**Files:**
- Create: `src/lsfem/config.py`
- Test: `tests/unit/test_config.py`

**Interfaces:**
- Produces:

```python
DEFAULT_QUEUE = "normal"

@dataclass(frozen=True)
class Roots:
    root: Path
    conf: Path
    work: Path
    log: Path
    @classmethod
    def discover(cls, env: Mapping[str, str] | None = None) -> "Roots"
    def ensure(self) -> None
    def socket_path(self) -> Path
    # properties: state_db, pid_file, lock_file, startup_lock, jobs_dir

@dataclass(frozen=True)
class QueueConfig:
    name: str
    priority: int = 30
    description: str = ""
    hosts: tuple[str, ...] = ()
    users: tuple[str, ...] = ()
    qjob_limit: int | None = None
    ujob_limit: int | None = None

@dataclass(frozen=True)
class HostConfig:
    name: str
    slots: int
    memory_mb: int
    max_jobs: int | None = None

@dataclass(frozen=True)
class Settings:
    cluster_name: str
    unit_for_limits: str
    stdout_direct: bool
    sched_interval: float
    queues: tuple[QueueConfig, ...]
    hosts: tuple[HostConfig, ...]
    def queue(self, name: str) -> QueueConfig | None
    def host(self) -> HostConfig

def parse_lsf_conf(text: str) -> dict[str, str]
def load_settings(roots: Roots) -> Settings
def write_default_config(roots: Roots) -> None
def memory_to_mb(value: int, unit: str) -> int
```

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_config.py`:
  - `Roots.discover({})` gives `root == Path.home() / ".lsfem"` and `conf == root / "conf"`.
  - `Roots.discover({"LSFEM_ROOT": "/x", "LSF_ENVDIR": "/y"})` gives root `/x`, conf `/y`.
  - `Roots.discover({"LSFEM_ROOT": "/x"}).socket_path() == Path("/x/work/mbatchd.sock")`.
  - A root path of 140 characters makes `socket_path()` a `/tmp/lsfem-<uid>-<8 hex>.sock` path shorter than 100 characters.
  - `parse_lsf_conf("# c\nA = 1\n\nB=two\n") == {"A": "1", "B": "two"}`.
  - `memory_to_mb(2048, "MB") == 2048`, `memory_to_mb(2, "GB") == 2048`, `memory_to_mb(1048576, "KB") == 1024`.
  - With no config files, `load_settings` returns: cluster `lsfem`, unit `MB`, stdout direct, interval `1.0`, one queue `normal` with priority 30, one host named `socket.gethostname()` with `slots == os.cpu_count() or 1`.
  - `lsf.conf` containing `LSF_CLUSTER_NAME = test`, `LSF_UNIT_FOR_LIMITS = GB`, `LSB_STDOUT_DIRECT = N`, `LSB_SCHED_INTERVAL = 0.5`, `LSFEM_HOST_SLOTS = 3`, `LSFEM_HOST_MEMORY_MB = 2048` yields those exact values.
  - `write_default_config` creates `conf/lsf.conf` containing `LSF_CLUSTER_NAME`, and a second call does not overwrite an edited file.
  - An invalid `LSB_SCHED_INTERVAL = fast` raises `LsfError` naming the key.

- [ ] **Step 2: Run `uv run pytest tests/unit/test_config.py -v`.** Expected: fail (module missing).
- [ ] **Step 3: Implement `src/lsfem/config.py`.** Defaults: cluster `lsfem`, unit `MB`, stdout direct `True`, interval `1.0`, queue `normal` priority 30, host `socket.gethostname()` with `os.cpu_count() or 1` slots and `MemTotal` (from `/proc/meminfo`, else 1024) MB. Unknown `lsf.conf` keys are ignored by `load_settings` (M2's `lsfem config check` reports them). Socket fallback: `Path(f"/tmp/lsfem-{os.getuid()}-{hashlib.sha1(str(root).encode()).hexdigest()[:8]}.sock")` when `len(str(work / "mbatchd.sock")) > 100`.
- [ ] **Step 4: Run `uv run pytest tests/unit/test_config.py -v`.** Expected: all pass.
- [ ] **Step 5: Commit** with `feat: discover roots and load LSF-style settings`.

---

### Task 3: Job models, array syntax, and file patterns

**Files:**
- Create: `src/lsfem/models.py`
- Create: `src/lsfem/patterns.py`
- Test: `tests/unit/test_models.py`
- Test: `tests/unit/test_patterns.py`

**Interfaces:**
- Produces in `models.py`:

```python
PEND, RUN, DONE, EXIT = "PEND", "RUN", "DONE", "EXIT"
PSUSP, USUSP, SSUSP, UNKWN = "PSUSP", "USUSP", "SSUSP", "UNKWN"
FINISHED = (DONE, EXIT)
SUSPENDED = (PSUSP, USUSP, SSUSP)

@dataclass(frozen=True)
class JobName:
    name: str
    indices: tuple[int, ...] | None
    max_running: int = 0
def parse_job_name(text: str) -> JobName

@dataclass(frozen=True)
class Job:
    id: int
    index: int
    array_id: int | None
    name: str
    user: str
    queue: str
    project: str
    status: str
    submit_time: float
    start_time: float | None
    end_time: float | None
    exit_code: int | None
    term_signal: int | None
    slots: int
    mem_request_mb: int
    mem_limit_mb: int | None
    runtime_limit_s: int | None
    command: str
    cwd: str
    stdin_path: str | None
    stdout_path: str | None
    stderr_path: str | None
    output_spool: str
    error_spool: str
    pgid: int | None
    exec_host: str | None
    priority: int
    reason: str
    def display_id(self) -> str
```

- Produces in `patterns.py`: `substitute(path: str, *, job_id: int, index: int, project: str = "", user: str = "", group: str = "") -> str`.
- `display_id()` returns `str(id)` when `index == 0` and `array_id is None`, else `f"{id}[{index}]"`.

- [ ] **Step 1: Write failing tests** `tests/unit/test_models.py`:
  - `parse_job_name("plain") == JobName("plain", None, 0)`.
  - `parse_job_name("a[1-5]").indices == (1, 2, 3, 4, 5)`.
  - `parse_job_name("a[1-10:3]").indices == (1, 4, 7, 10)`.
  - `parse_job_name("a[1,3,5]").indices == (1, 3, 5)`.
  - `parse_job_name("a[2-4]%2") == JobName("a", (2, 3, 4), 2)`.
  - Each of `"a[0]"`, `"a[5-1]"`, `"a[]"`, `"a[1-"`, `"a[x]"`, `"a[1,1]"`, `"a[1-3]%x"` raises `LsfError` whose message is `"Bad job name. Job not submitted."`.
  - A `Job` with `id=12, index=4, array_id=12` has `display_id() == "12[4]"`; a standalone job with `id=12, index=0, array_id=None` has `display_id() == "12"`.
- [ ] **Step 2: Write failing tests** `tests/unit/test_patterns.py`:
  - `substitute("%J.%I.out", job_id=123, index=4) == "123.4.out"`.
  - `substitute("%J.%I.out", job_id=123, index=0) == "123.0.out"`.
  - `substitute("%P/%U/%G/%J", job_id=1, index=0, project="p", user="u", group="g") == "p/u/g/1"`.
  - `substitute("%X-%", job_id=1, index=0) == "%X-%"` (unknown patterns stay literal).
- [ ] **Step 3: Run both test files.** Expected: fail (modules missing).
- [ ] **Step 4: Implement** `models.py` and `patterns.py`. Array parsing rules: indices are positive integers; `start-end[:step]` requires `end >= start` and a positive step; comma lists reject duplicates; `%M` must be a non-negative integer.
- [ ] **Step 5: Run `uv run pytest tests/unit/test_models.py tests/unit/test_patterns.py -v`.** Expected: all pass.
- [ ] **Step 6: Commit** with `feat: add job models, array syntax, and file patterns`.

---

### Task 4: SQLite store

**Files:**
- Create: `src/lsfem/store.py`
- Test: `tests/unit/test_store.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class RunningTotals:
    slots: int
    memory_mb: int
    slots_by_queue: dict[str, int]
    slots_by_user: dict[str, int]
    elements_by_array: dict[int, int]

class Store:
    def __init__(self, path: Path) -> None
    def close(self) -> None
    def next_job_id(self) -> int
    def add_array(self, array_id: int, name: str, indices: tuple[int, ...], max_running: int, submit_time: float) -> None
    def add_job(self, job: Job) -> None
    def get_job(self, job_id: int, index: int = 0) -> Job | None
    def array_max_running(self, array_id: int) -> int
    def list_jobs(self, *, ids: list[tuple[int, int | None]] | None = None, user: str | None = None,
                  name: str | None = None, statuses: tuple[str, ...] | None = None) -> list[Job]
    def pending_jobs(self) -> list[Job]
    def set_status(self, job_id: int, index: int, status: str, *, now: float,
                   reason: str = "", exit_code: int | None = None, term_signal: int | None = None,
                   pgid: int | None = None, exec_host: str | None = None) -> None
    def set_reason(self, job_id: int, index: int, reason: str) -> None
    def add_event(self, job_id: int, index: int, now: float, kind: str, reason: str = "") -> None
    def state_durations(self, job_id: int, index: int, now: float) -> dict[str, float]
    def running_totals(self) -> RunningTotals
```

- `ids` semantics: `(id, None)` matches every element of that submission; `(id, n)` matches exactly element `n`; a standalone job is `(id, 0)`.
- `set_status` sets `start_time` the first time a job becomes `RUN`, sets `end_time` on `DONE`/`EXIT`, stores `exit_code`/`term_signal`/`pgid`/`exec_host` when given, and appends an event with `kind=status`.
- `state_durations` walks events in time order and returns seconds per state, with the final state held until `now`.
- The connection uses `check_same_thread=False`, WAL mode, and an internal `threading.RLock` around every method.

- [ ] **Step 1: Write failing tests** in `tests/unit/test_store.py` using a `tmp_path / "state.db"` and a factory `make_job(**overrides)`:
  - `next_job_id()` returns 1, then 2, and still returns 3 after close/reopen.
  - `add_job` then `get_job` round-trips every field; `get_job(99)` is `None`.
  - `list_jobs` filters: by `user`, by `name`, by `statuses=(RUN,)`, by `ids=[(1, None)]` (all elements of array 1), and by `ids=[(1, 2)]` (only element 2).
  - `set_status(... RUN ..., now=105)` sets `start_time == 105`; a second RUN transition does not move it; `set_status(... EXIT ..., exit_code=7, now=120)` sets `end_time == 120` and `exit_code == 7`.
  - `state_durations(1, 0, now=120)` after submit at 100, run at 105, exit at 120 equals `{"PEND": 5.0, "RUN": 15.0}`.
  - `running_totals()` counts only RUN jobs: two RUN elements of array 1 (2 slots + 1 slot, 100 MB + 50 MB) plus one PEND job gives `slots == 3`, `memory_mb == 150`, `slots_by_queue == {"normal": 3}`, `elements_by_array == {1: 2}`.
  - Four threads each adding 25 distinct jobs leaves 100 rows (`list_jobs()` length), pinning the lock.
- [ ] **Step 2: Run `uv run pytest tests/unit/test_store.py -v`.** Expected: fail (module missing).
- [ ] **Step 3: Implement `src/lsfem/store.py`** with tables `meta`, `arrays`, `jobs` (primary key `(id, idx)`), and `events`; `next_job_id` lives in `meta` as `next_job_id`.
- [ ] **Step 4: Run `uv run pytest tests/unit/test_store.py -v`.** Expected: all pass.
- [ ] **Step 5: Commit** with `feat: add the SQLite job store`.

---

### Task 5: Protocol, daemon lifecycle, and the `lsfem` admin command

**Files:**
- Create: `src/lsfem/protocol.py`
- Create: `src/lsfem/client.py`
- Create: `src/lsfem/daemon.py`
- Create: `src/lsfem/admin.py`
- Create: `tests/conftest.py`
- Modify: `pyproject.toml` (add `lsfem = "lsfem.admin:main"`)
- Test: `tests/unit/test_protocol.py`
- Test: `tests/integration/test_daemon.py`

**Interfaces:**
- Produces in `protocol.py`: `PROTOCOL_VERSION = 1`, `request(cmd: str, **args) -> dict`, `response_ok(result: dict | None = None) -> dict`, `response_error(message: str, exit_code: int = 255) -> dict`, `encode(message: dict) -> bytes`, `decode(line: bytes) -> dict` (raises `LsfError("Protocol error.")` on bad JSON or a missing/wrong `v`).
- Produces in `client.py`: `call(roots: Roots, cmd: str, *, autostart: bool = True, timeout: float | None = 5.0, **args) -> dict` (raises `LsfError` built from an error response) and `ensure_daemon(roots: Roots, timeout: float = 10.0) -> None`.
- Produces in `daemon.py`:

```python
@dataclass(frozen=True)
class DaemonStatus:
    running: bool
    pid: int | None = None
def status(roots: Roots) -> DaemonStatus
def start(roots: Roots, *, wait: bool = True) -> DaemonStatus
def stop(roots: Roots, *, timeout: float = 10.0) -> bool
def serve(roots: Roots) -> None
class Daemon:
    def __init__(self, roots: Roots, settings: Settings, store: Store) -> None
    def handle(self, req: dict) -> dict
    def serve_forever(self) -> None
```

- Daemon handlers in this task: `status` → `{"running": True, "pid": os.getpid()}` and `shutdown` → `{"stopping": True}` (the server shuts down after replying).
- Produces in `admin.py`: `main(argv: list[str] | None = None) -> int` supporting `daemon start|stop|restart|status`, `config show|check`, `reset`, `version`, with these exact outputs:
  - `lsfem version` → `lsfem 0.1.0 (LSF emulator)`
  - `lsfem daemon status` → `mbatchd is running (pid <pid>)` (exit 0) or `mbatchd is not running` (exit 1)
  - `lsfem daemon start` → `mbatchd started (pid <pid>)`; if already running → `mbatchd is already running (pid <pid>)` (exit 0)
  - `lsfem daemon stop` → `mbatchd stopped`; if not running → `mbatchd is not running` (exit 1)
  - `lsfem config show` → lines `LSF_CLUSTER_NAME = <v>`, `LSF_UNIT_FOR_LIMITS = <v>`, `LSB_STDOUT_DIRECT = Y|N`, `LSB_SCHED_INTERVAL = <v>`, `LSFEM_HOST_SLOTS = <n>`, `LSFEM_HOST_MEMORY_MB = <n>`, `QUEUE normal PRIORITY 30`
  - `lsfem config check` → `Configuration OK` (exit 0) or the `LsfError` message on stderr (exit 255)
  - `lsfem reset` → stops the daemon if running, deletes `state.db` and `jobs/`, prints `State reset.`

- [ ] **Step 1: Write `tests/conftest.py`** with:
  - a `root_env(tmp_path, monkeypatch)` fixture setting `LSFEM_ROOT=<tmp>/root`, `LSF_ENVDIR=<tmp>/root/conf`, `TZ=UTC`, and returning the root path;
  - a `run_cli(env)` helper returning a callable `(module: str, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]` that runs `[sys.executable, "-m", module, *args]` with `capture_output=True`, `text=True`, `timeout=60`, and that env;
  - an `instance` fixture that depends on `root_env`, writes a config with `LSFEM_HOST_SLOTS = 4`, `LSFEM_HOST_MEMORY_MB = 4096`, `LSB_SCHED_INTERVAL = 0.05`, starts the daemon via `lsfem.admin daemon start`, yields `(root, cli)`, and always stops the daemon.
- [ ] **Step 2: Write failing unit tests** `tests/unit/test_protocol.py`: request/response roundtrip through `encode`/`decode`; `decode(b"not json")` and `decode(b'{"v": 2, "cmd": "x"}')` raise `LsfError("Protocol error.")`.
- [ ] **Step 3: Write failing integration tests** `tests/integration/test_daemon.py`:
  - status before start prints `mbatchd is not running` and exits 1;
  - start prints `mbatchd started (pid <pid>)`, the pid matches `work/mbatchd.pid`, and the socket exists;
  - a second start prints `mbatchd is already running (pid <pid>)` and the pid does not change;
  - stop prints `mbatchd stopped` and removes the socket and pid file;
  - a stale pid file containing `999999` does not prevent start (Review Focus #1 scenario setup);
  - four `lsfem daemon start` subprocesses launched at once with `concurrent.futures.ThreadPoolExecutor` all exit 0 and exactly one daemon pid is alive afterwards (Review Focus #1);
  - `lsfem reset` after a start prints `State reset.` and removes `state.db` and `jobs/`.
- [ ] **Step 4: Run the new tests.** Expected: fail.
- [ ] **Step 5: Implement `protocol.py`, `client.py`, `daemon.py`, `admin.py`, and the `lsfem` entry point.**
  Lifecycle details: `start` serializes on a blocking `flock` of `work/start.lock`; the daemonized child double-forks, `setsid`s, takes a non-blocking `flock` on `work/mbatchd.lock`, writes the pid file, redirects stdio to `/dev/null`, logs through `logging` to `log/mbatchd.log`, and serves a `socketserver.ThreadingUnixStreamServer` with `daemon_threads=True`. `stop` sends `shutdown`, waits for the pid to disappear (up to `timeout`), then escalates TERM/KILL.
- [ ] **Step 6: Run `uv run pytest tests/unit/test_protocol.py tests/integration/test_daemon.py -v`.** Expected: all pass.
- [ ] **Step 7: Commit** with `feat: add the daemon lifecycle and lsfem admin command`.

---

### Task 6: Scheduler

**Files:**
- Create: `src/lsfem/scheduler.py`
- Test: `tests/unit/test_scheduler.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class Capacity:
    free_slots: int
    free_memory_mb: int
    jobs_by_queue: dict[str, int]      # running job count, for QJOB_LIMIT
    jobs_by_user: dict[str, int]       # running job count, for UJOB_LIMIT
    elements_by_array: dict[int, int]  # running element count, for %M

def capacity(host: HostConfig, running: list[Job]) -> Capacity
def dispatch_order(pending: list[Job], queues: dict[str, QueueConfig]) -> list[Job]
def pending_reason(job: Job, cap: Capacity, queues: dict[str, QueueConfig]) -> str
def choose(pending: list[Job], cap: Capacity, queues: dict[str, QueueConfig]) -> list[Job]
```

- Exact reason strings: `"Not enough job slots"`, `"Not enough memory"`, `"Queue job limit reached"`, `"User job limit reached"`, `"Max job array elements reached"`, and `"Waiting for dispatch"` only when no other reason applies. `pending_reason` returns `""` when the job can dispatch.
- `dispatch_order` sorts by queue priority descending, then job `priority` descending, then `submit_time` ascending, then `id`, then `index`.
- `choose` walks the order, skips jobs that do not fit, dispatches those that do, and subtracts resources as it goes.

- [ ] **Step 1: Write failing tests** `tests/unit/test_scheduler.py` with a `make_job(**overrides)` helper:
  - `capacity(HostConfig("h", slots=4, memory_mb=1000), [run_job(slots=2, mem=300)])` has `free_slots == 2`, `free_memory_mb == 700`, `jobs_by_queue == {"normal": 1}`.
  - Order: a high-priority queue job submitted later sorts before a low-priority queue job; within one queue, `-sp` 10 sorts before 0; equal priority sorts by submit time.
  - A 3-slot job with 2 free slots is skipped, and a later 2-slot job is chosen.
  - `qjob_limit=1` with one running job gives `"Queue job limit reached"`; `ujob_limit=1` gives `"User job limit reached"`.
  - An array with `max_running=2` and two running elements gives `"Max job array elements reached"`; with one running element it dispatches.
  - A 1024 MB request with 512 free gives `"Not enough memory"`.
  - `choose` reserves: host 4 slots, pending A(3 slots) then B(2 slots) returns only `[A]`.
- [ ] **Step 2: Run `uv run pytest tests/unit/test_scheduler.py -v`.** Expected: fail.
- [ ] **Step 3: Implement `src/lsfem/scheduler.py`.**
- [ ] **Step 4: Run the tests.** Expected: all pass.
- [ ] **Step 5: Commit** with `feat: add the slot and queue scheduler`.

---

### Task 7: Executor primitives

**Files:**
- Create: `src/lsfem/executor.py`
- Test: `tests/unit/test_executor.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class Spawned:
    pid: int
    pgid: int

@dataclass(frozen=True)
class JobExit:
    exit_code: int | None
    term_signal: int | None
    cpu_s: float
    maxrss_kb: int

def build_script(command: str, cwd: str, mem_limit_mb: int | None) -> str
def job_environment(base: Mapping[str, str], job: Job, *, hostname: str, script_path: Path) -> dict[str, str]
def spawn(script_path: Path, env: Mapping[str, str], *, stdin_path: Path, stdout_path: Path, stderr_path: Path) -> Spawned
def wait(pid: int) -> JobExit
def signal_group(pgid: int, sig: int) -> None
def parse_signal(text: str) -> int
```

- `build_script` returns exactly:

```sh
#!/bin/sh
cd -- '<cwd>' || exit 126
ulimit -v <mem_limit_mb * 1024> 2>/dev/null
<command>
```

  with `shlex.quote(cwd)`, the `ulimit` line omitted when `mem_limit_mb is None`, and the command verbatim.
- `job_environment` copies `base`, sets `LSB_JOBID=str(job.id)`, `LSB_JOBINDEX=str(job.index)`, `LSB_JOBNAME`, `LSB_QUEUE`, `LSB_PROJECT`, `LSB_HOSTS=" ".join([hostname] * job.slots)`, `LSB_SUBMIT_HOST=hostname`, `LSB_EXEC_HOST=hostname`, `LSB_SUBMIT_DIR=job.cwd`, `LSB_JOBFILENAME=str(script_path)`, `LSB_OUTPUTFILE`/`LSB_ERRORFFILE` from the job (spool paths when unset), and `LSB_ARRAY_JOBID=str(job.id)` when `job.array_id is not None`, overriding any inherited `LSB_*` values.
- `spawn` uses `os.posix_spawn("/bin/sh", ["/bin/sh", str(script_path)], env, file_actions=[...], setsid=True)` with `POSIX_SPAWN_OPEN` for fds 0/1/2; `pgid == pid`.
- `wait` loops on `os.wait4(pid, 0)` through `InterruptedError` and converts the status with `os.waitstatus_to_exitcode`; `cpu_s` from `ru_utime + ru_stime`, `maxrss_kb` from `ru_maxrss`.
- `parse_signal` accepts names (`"TERM"`, `"KILL"`, `"STOP"`, `"CONT"`, case-insensitive) and numbers; anything else raises `LsfError("Unknown signal <text>.")`.

- [ ] **Step 1: Write failing tests** `tests/unit/test_executor.py`:
  - `build_script("echo hi", "/tmp/a b", None)` equals the exact three-line script with `cd -- '/tmp/a b'`; with `mem_limit_mb=64` the `ulimit -v 65536` line is present.
  - `job_environment` assertions from the Interfaces block, including `LSB_HOSTS == "h h h h"` for `slots=4`, preserved `PATH`, and an inherited `LSB_JOBID="999"` overridden to the job's id.
  - `spawn` + `wait` on a script `echo out; echo err >&2; exit 3` gives `exit_code == 3`, writes `out` and `err` to the given files, and returns `term_signal is None`.
  - A script killed by `signal_group(pid, signal.SIGTERM)` yields `term_signal == signal.SIGTERM`.
  - Process-group test (Review Focus #3): the script starts `sleep 30 &`, writes its child pid to a file, and waits; after `signal_group(pid, SIGTERM)` and `wait(pid)`, the recorded grandchild pid disappears from `/proc` within 2 seconds.
  - `parse_signal("term") == signal.SIGTERM`, `parse_signal("9") == 9`, and `parse_signal("nope")` raises `LsfError`.
- [ ] **Step 2: Run the tests.** Expected: fail.
- [ ] **Step 3: Implement `src/lsfem/executor.py`.**
- [ ] **Step 4: Run `uv run pytest tests/unit/test_executor.py -v`.** Expected: all pass.
- [ ] **Step 5: Commit** with `feat: add local job execution primitives`.

---

### Task 8: Daemon dispatch loop

**Files:**
- Modify: `src/lsfem/daemon.py`
- Modify: `tests/conftest.py` (factor a `start_instance(root)` helper out of `instance`)
- Test: `tests/integration/test_dispatch.py`

**Interfaces:**
- Consumes: `Store`, `scheduler.capacity/dispatch_order/choose/pending_reason`, `executor.build_script/job_environment/spawn/wait/signal_group`.
- Produces on `Daemon`:
  - `dispatch_once(self, now: float) -> int` - dispatches jobs and returns how many started;
  - `check_runtime_limits(self, now: float) -> int` - terminates overrunning jobs and returns how many;
  - `notify(self) -> None` - wakes the scheduler;
  - `run_job(self, job: Job) -> None` - starts one element (creates its job dir, script, environment, spawn, RUN status, monitor thread).
- Scheduler thread loop: `while not stopping: self._wake.wait(self.settings.sched_interval); self._wake.clear(); with self._lock: self.dispatch_once(now); self.check_runtime_limits(now)`.
- Monitor thread per job: `exit = executor.wait(pid)`; map to `DONE` (exit code 0) or `EXIT` (non-zero code, or `term_signal` with reason `TERM_ADMIN` if the daemon sent the signal, else the signal name); store `exit_code`, `term_signal`; `notify()`.
- Runtime limit: a RUN job with `runtime_limit_s` and `now - start_time >= runtime_limit_s` gets `SIGTERM` to its group, reason `TERM_RUNLIMIT`, and after a 5 s grace the group gets `SIGKILL`.
- Shutdown: TERM every running group, wait up to 5 s, KILL the rest, mark them EXIT, then close the store.

- [ ] **Step 1: Write failing integration tests** `tests/integration/test_dispatch.py`. Each test seeds jobs with a helper that opens `Store(root / "work" / "state.db")` before starting the daemon (`node` fixture starts the daemon after seeding), then polls the store until a condition or a 10 s deadline:
  - two `sleep 0.1` jobs with 2 free slots both reach DONE;
  - with `LSFEM_HOST_SLOTS = 1`, the second job stays PEND with reason `"Not enough job slots"` while the first runs, then reaches DONE after the first finishes (Review Focus #4);
  - a job whose script exits 3 reaches EXIT with `exit_code == 3`;
  - a `sleep 30` job with `runtime_limit_s=1` reaches EXIT with reason `TERM_RUNLIMIT` within 5 s;
  - an array of 3 elements with `max_running=1` runs one at a time (poll recorded start times and assert pairwise non-overlap), and the second element starts within 1 s of the first ending (Review Focus #4);
  - `lsfem daemon stop` while a `sleep 30` job runs leaves it EXIT and its process group gone.
- [ ] **Step 2: Run the tests.** Expected: fail.
- [ ] **Step 3: Implement the dispatch loop, monitor threads, runtime limits, and shutdown handling in `daemon.py`.**
- [ ] **Step 4: Run `uv run pytest tests/integration/test_dispatch.py -v`.** Expected: all pass.
- [ ] **Step 5: Commit** with `feat: dispatch and monitor jobs in the daemon`.

---

### Task 9: `bsub`

**Files:**
- Create: `src/lsfem/cli/__init__.py`
- Create: `src/lsfem/cli/common.py`
- Create: `src/lsfem/cli/bsub.py`
- Modify: `src/lsfem/daemon.py` (submit and wait handlers)
- Modify: `pyproject.toml` (add `bsub = "lsfem.cli.bsub:main"`)
- Test: `tests/unit/test_bsub_parse.py`
- Test: `tests/integration/test_bsub.py`

**Interfaces:**
- Produces in `cli/common.py`: `run_main(fn: Callable[[list[str]], int]) -> int` (catches `LsfError`, prints `err.message` to stderr, returns `err.exit_code`) and `parse_job_ids(tokens: Iterable[str]) -> tuple[tuple[int, int | None], ...]` (accepts `123`, `123[4]`, `123[1-5]`).
- Produces in `cli/bsub.py`:

```python
@dataclass(frozen=True)
class BsubOptions:
    job_name: JobName
    queue: str
    slots: int
    mem_request_mb: int
    mem_limit_mb: int | None
    runtime_limit_s: int | None
    project: str
    stdout: str | None
    stderr: str | None
    stdin: str | None
    cwd: str
    priority: int
    wait: bool
    command: str | None
    script: str | None

def parse_job_name_option(text: str) -> JobName
def parse_resource_requirement(text: str) -> int  # mem_request_mb
def parse_runtime_limit(text: str) -> int  # seconds
def parse_bsub(argv: list[str], stdin_text: str | None) -> BsubOptions
def bsub_directives(script: str) -> list[str]
def main(argv: list[str] | None = None) -> int
```

- Parsing rules: options may appear until the command starts; `--` ends options; the first non-option token begins the command and everything after it is command text. `-J`, `-q`, `-n`, `-R`, `-M`, `-W`, `-o`, `-e`, `-P`, `-i`, `-sp` take values; `-K` is a flag. When no command is given, stdin text is the job script and its `#BSUB` directives are parsed first, with command-line options overriding them (parse directives, then CLI, last wins).
- `-R` accepts space-separated requirements: `rusage[mem=N]` and `span[hosts=1]`; anything else raises `LsfError("Unsupported resource requirement <token>. Job not submitted.")`.
- `-W` accepts `MM` or `HH:MM`; invalid text raises `LsfError("Invalid runtime limit <text>. Job not submitted.")`.
- Defaults: queue `normal`, slots 1, project `default`, cwd `os.getcwd()`, priority 0. Default job name is the command string (script mode: the first non-comment, non-blank script line).
- Protocol `submit` args: `command`, `script`, `name`, `indices` (list or null), `max_running`, `queue`, `slots`, `mem_request_mb`, `mem_limit_mb`, `runtime_limit_s`, `project`, `stdout`, `stderr`, `stdin_path`, `cwd`, `priority`, `user`, `env`. Result: `{"id": <int>, "indices": [<int>, ...]}`.
- Submit handler validation: unknown queue → `LsfError("Queue <name> does not exist. Job not submitted.")`; an output/error path whose parent directory does not exist → `LsfError("Output file <path>: No such file or directory. Job not submitted.")`.
- Success output: `Job <123> is submitted to queue <normal>.`
- With `-K`: after the submit line, print `Waiting for dispatch` and later `Job is finished` (both stderr), then exit with the job's exit code (`DONE` → 0, `EXIT` → its code, killed while pending → 126). Protocol `wait_jobs` blocks server-side until all requested elements finish and returns their final job dicts.
- Unsupported option → `Option <opt> is not supported. Job not submitted.` on stderr, exit 255.

- [ ] **Step 1: Write failing unit tests** `tests/unit/test_bsub_parse.py`:
  - `parse_bsub(["sleep", "5"], None)` gives command `"sleep 5"`, script `None`, and the defaults above.
  - `parse_bsub(["-q", "long", "-n", "8", "-M", "1024", "-W", "1:30", "-P", "p", "-sp", "5", "--", "echo", "hi"], None)` yields those exact values, with `runtime_limit_s == 5400`.
  - `parse_bsub(["-R", "span[hosts=1] rusage[mem=512]", "x"], None)` gives `mem_request_mb == 512`.
  - `parse_bsub(["-R", "rusage[io=10]", "x"], None)` raises `LsfError` mentioning `Unsupported resource requirement`.
  - `parse_bsub(["-W", "nope", "x"], None)` raises `LsfError` mentioning `Invalid runtime limit`.
  - `parse_bsub([], "#!/bin/sh\n#BSUB -J fromscript\n#BSUB -n 3\necho hi\n")` gives name `fromscript`, slots 3, and script equal to the input; the same call with `["-n", "5"]` in argv gives slots 5.
  - `parse_bsub(["-J", "a[1-3]%2", "x"], None)` gives `opts.job_name == JobName("a", (1, 2, 3), 2)`.
  - `parse_bsub(["-X", "x"], None)` raises `LsfError` with `Option <-X> is not supported. Job not submitted.`.
  - `parse_job_ids(["1", "2[4]", "3[1-2]"]) == ((1, None), (2, 4), (3, 1), (3, 2))`.
- [ ] **Step 2: Write failing integration tests** `tests/integration/test_bsub.py` using the `instance` fixture:
  - `bsub sleep 0.1` prints `Job <1> is submitted to queue <normal>.` and the store gains one job with `command == "sleep 0.1"`.
  - `bsub -q nosuch echo hi` prints `Queue <nosuch> does not exist. Job not submitted.` on stderr and exits 255.
  - `echo 'echo hello' | bsub` (stdin script) runs and its spool output contains `hello`.
  - A script whose `#BSUB -J named` directive sets the job name produces a job named `named`.
  - `bsub -J "arr[1-3]%2" sleep 0.1` creates three elements with display IDs `<id>[1]`..`<id>[3]` and array max running 2.
  - `bsub -o logs/%J.%I.out -e logs/%J.%I.err sleep 0.1` (with `logs/` pre-created) creates `logs/<id>.0.out` and `.err`.
  - `bsub -o missing/%J.out sleep 0.1` fails with `Output file <...>: No such file or directory. Job not submitted.` and creates no job.
  - `bsub -M 64 "sh -c 'ulimit -v'"` shows the `-M` limit in the job output (64 MB is 65536 KB; assert the output contains `65536`).
  - `bsub -K "sh -c 'exit 7'"` exits 7 and prints `Job is finished`; `bsub -K sleep 0.1` exits 0 (Review Focus #2).
- [ ] **Step 3: Run both test files.** Expected: fail.
- [ ] **Step 4: Implement `cli/common.py`, `cli/bsub.py`, and the `submit`/`wait_jobs` daemon handlers.**
- [ ] **Step 5: Run `uv run pytest tests/unit/test_bsub_parse.py tests/integration/test_bsub.py -v`.** Expected: all pass.
- [ ] **Step 6: Commit** with `feat: add bsub submission`.

---

### Task 10: `bjobs`

**Files:**
- Create: `src/lsfem/output.py`
- Create: `src/lsfem/cli/bjobs.py`
- Modify: `src/lsfem/daemon.py` (query handler)
- Modify: `pyproject.toml` (add `bjobs = "lsfem.cli.bjobs:main"`)
- Test: `tests/unit/test_output.py`
- Test: `tests/integration/test_bjobs.py`

**Interfaces:**
- Produces in `output.py`:

```python
def format_time(ts: float) -> str            # "Dec  8 02:34" via time.localtime
def truncate_name(name: str, width: int) -> str   # "*" + tail when too long
def bjobs_table(jobs: list[Job], *, wide: bool = False) -> str
def version_line(command: str) -> str          # "bjobs 0.1.0 (LSF emulator)"
```

- Column widths (non-wide): JOBID 8, USER 8, STAT 6, QUEUE 11, FROM_HOST 12, EXEC_HOST 12, JOB_NAME 11, SUBMIT_TIME free. The header line is exactly `JOBID   USER    STAT  QUEUE      FROM_HOST   EXEC_HOST   JOB_NAME   SUBMIT_TIME`. Wide mode disables truncation and lets columns grow to their content.
- `EXEC_HOST` is empty for PEND/PSUSP jobs.
- Produces `cli/bjobs.py`:

```python
@dataclass(frozen=True)
class BjobsOptions:
    ids: tuple[tuple[int, int | None], ...]
    all_users: bool
    user: str | None
    name: str | None
    pending: bool
    running: bool
    done: bool
    wide: bool
def parse_bjobs(argv: list[str]) -> BjobsOptions
def main(argv: list[str] | None = None) -> int
```

- Selection: bare `bjobs` = own jobs in PEND/RUN/PSUSP/USUSP/SSUSP. Explicit IDs show those jobs in any state (Review Focus #5). `-a` = all users and all states. `-u user` (or `all`), `-J name`, `-p`, `-r`, `-d` (DONE/EXIT only), `-w`; filters combine with AND.
- No matches: print `No job found` and exit 1. Missing explicit ID: print `Job <999> is not found` to stderr; exit 0 if at least one job was displayed, else 1. Usage errors exit 255.
- Protocol `query_jobs` args mirror `BjobsOptions` plus `user`; result `{"jobs": [job dict, ...]}` where a job dict carries every `Job` field plus `display_id`.

- [ ] **Step 1: Write failing unit tests** `tests/unit/test_output.py` (set `TZ=UTC` and `time.tzset()`):
  - `format_time(calendar.timegm((2024, 12, 8, 2, 40, 0)))` equals `"Dec  8 02:40"`.
  - `truncate_name("verylongjobname", 11) == "*ongjobname"`; a short name is unchanged.
  - `bjobs_table([run_job, pend_job])` equals a golden string with the exact header and two rows, including an empty EXEC_HOST for the pending job.
  - Wide mode keeps a 20-character job name intact.
- [ ] **Step 2: Write failing integration tests** `tests/integration/test_bjobs.py`:
  - No jobs → `No job found`, exit 1.
  - After `bsub sleep 0.2`, `bjobs` shows a RUN row with the header and the job name `sleep 0.2`.
  - After the job finishes, bare `bjobs` hides it, while `bjobs <id>` shows DONE (Review Focus #5).
  - `bjobs -a` shows the finished job; `-d` shows only finished; `-p` shows only pending; `-r` shows only running.
  - `bjobs -J named` filters by name; `-u <current user>` and `-u all` work.
  - `bjobs 999` prints `Job <999> is not found` and exits 1.
- [ ] **Step 3: Run both test files.** Expected: fail.
- [ ] **Step 4: Implement `output.py`, `cli/bjobs.py`, and the `query_jobs` daemon handler.**
- [ ] **Step 5: Run the tests.** Expected: all pass.
- [ ] **Step 6: Commit** with `feat: add bjobs`.

---

### Task 11: `bhist`

**Files:**
- Create: `src/lsfem/cli/bhist.py`
- Modify: `src/lsfem/output.py`, `src/lsfem/daemon.py` (history handler)
- Modify: `pyproject.toml` (add `bhist = "lsfem.cli.bhist:main"`)
- Test: `tests/unit/test_bhist_output.py`
- Test: `tests/integration/test_bhist.py`

**Interfaces:**
- Produces in `output.py`:

```python
@dataclass(frozen=True)
class StateTotals:
    display_id: str
    user: str
    name: str
    states: dict[str, int]
    total: int
def bhist_table(rows: list[StateTotals]) -> str
```

  with the exact header `Summary of time in seconds spent in various states:` followed by `JOBID   USER    JOB_NAME  PEND    PSUSP   RUN     USUSP   SSUSP   UNKWN   TOTAL` and integer seconds.
- Produces `cli/bhist.py`: `BhistOptions(ids, all_users, user)` and `main`.
- Default window: events from the past `LSB_BHIST_HOURS` hours (default 168, one week), own jobs; `-a` all users; explicit IDs ignore the window; `-u user` filters.
- Protocol `history` args: `ids`, `all_users`, `user`, `since` (epoch seconds or null); result `{"rows": [{"display_id", "user", "name", "states": {...}, "total"}...]}`.

- [ ] **Step 1: Write failing unit test** `tests/unit/test_bhist_output.py`: a golden string for two `StateTotals` rows, and a check that a name longer than 10 characters is truncated with a leading `*`.
- [ ] **Step 2: Write failing integration tests** `tests/integration/test_bhist.py`:
  - After `bsub sleep 0.3` finishes, `bhist <id>` prints the header and a row whose RUN is at least 0 and TOTAL >= RUN; PEND + RUN == TOTAL.
  - `bhist` includes a running job (default covers pending/running too).
  - A job seeded with a submit time 8 days in the past is hidden by default, but `LSB_BHIST_HOURS=192 bhist -a` includes it.
  - `bhist -a` shows jobs from all users, `-u <user>` filters, and `bhist 999` prints `Job <999> is not found` and exits 1.
- [ ] **Step 3: Run both test files.** Expected: fail.
- [ ] **Step 4: Implement `bhist_table`, `cli/bhist.py`, and the `history` daemon handler.**
- [ ] **Step 5: Run the tests.** Expected: all pass.
- [ ] **Step 6: Commit** with `feat: add bhist`.

---

### Task 12: `bkill`

**Files:**
- Create: `src/lsfem/cli/bkill.py`
- Modify: `src/lsfem/daemon.py` (kill handler)
- Modify: `pyproject.toml` (add `bkill = "lsfem.cli.bkill:main"`)
- Test: `tests/unit/test_bkill_parse.py`
- Test: `tests/integration/test_bkill.py`

**Interfaces:**
- Produces `cli/bkill.py`:

```python
@dataclass(frozen=True)
class BkillOptions:
    ids: tuple[tuple[int, int | None], ...]
    name: str | None
    queue: str | None
    user: str | None
    pending_only: bool
    running_only: bool
    signal: int
def parse_bkill(argv: list[str]) -> BkillOptions
def main(argv: list[str] | None = None) -> int
```

- Default signal SIGTERM. `0` as an ID means all of the caller's jobs. `-J name`, `-q queue`, `-u user`, `-p` (pending only), `-r` (running only), `-s signal`.
- Output per matched element: `Job <1[2]> is being terminated` for TERM/KILL, `Job <1[2]> is being signaled` for other signals; not found: `Job <999> is not found` on stderr.
- Exit: 0 if at least one job matched, 1 if none, 255 for usage errors.
- Kill handler semantics: PEND/PSUSP → EXIT with reason `TERM_ADMIN`; RUN → signal the process group, and STOP sets USUSP while CONT sets RUN; other signals leave the monitor to record the exit. Reason for a signal-caused exit is `TERM_ADMIN`.
- Protocol `kill` args: `ids`, `name`, `queue`, `user`, `pending_only`, `running_only`, `signal`; result `{"matched": ["1", "1[2]"], "not_found": ["999"]}`.

- [ ] **Step 1: Write failing unit tests** `tests/unit/test_bkill_parse.py`: defaults (`signal == SIGTERM`, empty filters); `["-s", "STOP", "-J", "x", "-q", "normal", "-u", "me", "-p", "1"]` yields each value; `["0"]` gives `ids == ((0, None),)` (the daemon treats ID 0 as all of the caller's jobs); an invalid signal raises `LsfError`.
- [ ] **Step 2: Write failing integration tests** `tests/integration/test_bkill.py`:
  - Killing a running `sleep 30` job reaches EXIT with `term_signal == SIGTERM` and reason `TERM_ADMIN`, and the pid is gone.
  - Grandchild test (Review Focus #3): a job script starts `sleep 30 &`, writes the child pid, and waits; after `bkill <id>` the grandchild pid is gone within 2 s.
  - Killing a PEND job (host slots 1, first job sleeping) sets it EXIT and it never runs afterwards (its command would touch a file; assert the file is absent) (Review Focus #3).
  - `bkill -s STOP <id>` gives USUSP, `bkill -s CONT <id>` gives RUN again.
  - `bkill -J named`, `bkill -q normal` and `bkill 0` match the expected jobs; `bkill 999` prints `Job <999> is not found` and exits 1.
- [ ] **Step 3: Run both test files.** Expected: fail.
- [ ] **Step 4: Implement `cli/bkill.py` and the `kill` daemon handler.**
- [ ] **Step 5: Run the tests.** Expected: all pass.
- [ ] **Step 6: Commit** with `feat: add bkill`.

---

### Task 13: Acceptance tests for both longhaul workflows

**Files:**
- Create: `tests/acceptance/test_longhaul_workflows.py`

**Interfaces:**
- Consumes every CLI command and the `instance` fixture.

- [ ] **Step 1: Write the RSM-array acceptance test.** Create `worker.sh` in the instance root:

```sh
#!/bin/sh
echo "start $LSB_JOBINDEX $(date +%s%N)" >> "$EVENTS"
sleep 0.1
echo "end $LSB_JOBINDEX $(date +%s%N)" >> "$EVENTS"
```

  Submit `bsub -J "sim[1-40]%3" -q normal -n 1 -R "rusage[mem=16]" -o logs/%J.%I.out -e logs/%J.%I.err worker.sh` with `EVENTS` set in the subprocess environment and `logs/` created. Poll `bjobs -a -J sim` until no row has STAT PEND or RUN. Assert: 40 start and 40 end lines covering indices 1-40 exactly once; the maximum interval overlap is <= 3; 40 `<arrayid>.<index>.out` and `.err` files exist; `bhist -a` shows 40 rows; then submit 10 `sleep 30` elements and `bkill <arrayid>` leaves every element EXIT.
- [ ] **Step 2: Write the LSF-executor acceptance test.** Create `job.sh` that runs `ulimit -v > limit.txt`, `echo hello > hello.txt`, and exits 0. Submit `bsub -q normal -P myproj -J probe-1 -n 2 -R "span[hosts=1] rusage[mem=1024]" -M 1024 -W 1 -o logs/probe.out -e logs/probe.err /bin/sh job.sh`. Poll `bjobs -J probe-1`, parsing the row as `JOBID USER STAT QUEUE FROM_HOST EXEC_HOST JOB_NAME SUBMIT_TIME` (split on whitespace), until STAT is DONE; assert `limit.txt` contains `1048576` and `bjobs -J probe-1` then prints `No job found`. Open the store and assert `runtime_limit_s == 60` and `mem_request_mb == 1024`. Submit `sleep 30` as `probe-kill`, run `bkill <id>`, and assert EXIT.
- [ ] **Step 3: Run `uv run pytest tests/acceptance -v`.** Expected: pass once both workflows run end to end.
- [ ] **Step 4: Commit** with `test: cover both longhaul LSF workflows end to end`.

---

### Task 14: README and final verification

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Write the README:** what the emulator is; install with `uv sync`; quick start (`bsub sleep 10`, `bjobs`, `bhist`, `bkill <id>`, `lsfem daemon status`); environment variables (`LSFEM_ROOT`, `LSF_ENVDIR`, `LSB_BHIST_HOURS`); the M1 command and option matrix; the documented differences from real LSF (memory unit default MB, `span[hosts=1]` trivially satisfied on one host, output written directly, exit-code choices, unsupported options fail loudly); and how to run the tests.
- [ ] **Step 2: Run the whole suite:** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 3: Manual smoke test** in a temporary root: `LSFEM_ROOT=$PWD/.smoke uv run lsfem daemon start`, `uv run bsub sleep 2`, `uv run bjobs`, `uv run bhist`, `uv run bkill 1`, `uv run lsfem daemon stop`, then remove `.smoke`.
- [ ] **Step 4: Commit** with `docs: describe the LSF emulator`.
