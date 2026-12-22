# LSF Emulator Design

Date: 2026-12-08
Status: proposed

## Intent

`lsf-emulator` is a local, single-host emulation of IBM Spectrum LSF's batch
command-line interface. Software that submits to LSF should be exercisable end
to end on a development machine: the commands behave like LSF's, but jobs run as
ordinary local processes.

The motivating case is `longhaul` in `~/ic-digital-long-transmission-delay`.
Its LSF launcher submits one job array and its workers read `LSB_JOBINDEX`:

```
bsub -J "longhaul-rsm[1-K]%M" -q normal -n 8 -R "rusage[mem=8000]" \
     -o <cache>/lsf-logs/%J.%I.out -e <cache>/lsf-logs/%J.%I.err \
     -- longhaul rsm worker --config X --start S --count C --workers 8 --lsf
```

There is no LSF farm to test against, so the emulator must be faithful enough
that this launcher and worker code can be tested for real: array indexing,
`%M` throttling, slots, log-file pattern substitution, environment variables,
pending/running states, and cancellation.

## Goals

- LSF-like commands, starting with `bsub` and `bjobs`, then `bhist`, then the
  rest of the common CLI surface (`bkill`, `bqueues`, `bhosts`, `bparams`,
  `bpeek`, `bmod`, `bwait`, `bstop`, `bresume`, `bacct`, `lsid`, `lsload`,
  `lshosts`, `busers`).
- Faithful default output and common options for each command; where LSF prints
  a table, we print the same columns with the same headers and formatting.
- Job arrays with LSF index syntax, `%M` concurrency caps, element jobs, and the
  same environment variables LSF sets (`LSB_JOBID`, `LSB_JOBINDEX`,
  `LSB_JOBNAME`, `LSB_QUEUE`, `LSB_HOSTS`, and friends).
- `%J` / `%I` substitution in `-o`, `-e`, `-i`, `-cwd`, `-outdir` paths: `%J`
  is the numeric job ID, `%I` is the array index (0 for non-array jobs).
- Queueing with slots, memory requests, queue and user limits, PEND/RUN and
  suspend states, history, signals, and exit accounting.
- Isolated instances: config and state roots live under an environment-
  controlled directory, so tests and parallel projects do not collide.
- Standard-library-only runtime; `pytest` for the test suite.

## Non-goals

- Multi-host clusters, LIM/ELIM, preemption, fairshare, SLA scheduling,
  application profiles, LSF's proprietary wire protocols, Windows.
- Full `lsf.conf` / `lsb.queues` / `lsb.hosts` compatibility. A documented
  subset is parsed; defaults make zero-config use work.
- Email notifications, job forwarding, MultiCluster, license scheduling.
- Replacing LSF's internal binaries (`mbatchd`, `sbatchd`, `lim`, ...) beyond
  the CLI commands we provide.

## Anti-goals

- Silently accepting flags we do not implement. An unsupported option fails
  loudly with a clear message instead of being ignored.
- Pretending to be real LSF when asked for identity. `-V` / `lsid` say
  "LSF emulator" alongside a compatible-looking format.
- Leaking jobs past the daemon's life. Stopping the daemon terminates running
  jobs (TERM, then KILL) and records them as EXIT.

## Constraints

- Linux, single host, one user per instance (LSF is multi-user; we model the
  user who owns the daemon).
- Python 3.14 is the available interpreter; the package targets >= 3.11 and
  uses only the standard library at runtime.
- The emulator must not require root or cgroups. CPU slots are accounted, not
  partitioned; memory requests are accounted, and hard limits use `rlimit`
  where possible.

## Approaches Considered

**A. Stateless shim (the gist starter).** Each command is independent: `bsub`
runs the command immediately, `bjobs` maps to `ps`. Simple, but there is nowhere
to put a PEND state, queue limits, history, or `bkill` semantics; `bhist`
cannot exist. Rejected: stops being LSF-like almost immediately.

**B. Shared state without a daemon.** Jobs live in SQLite under a lock;
`bsub` records the job and spawns a supervisor that runs it, updates state on
exit, and triggers dispatch of pending jobs. No long-running process, but the
scheduler is spread across processes and race handling gets fiddly as features
grow. Viable fallback, not chosen.

**C. Central daemon (chosen).** One background process owns state, queues,
hosts, slots, and dispatch; CLI commands are thin clients over a Unix socket.
This mirrors LSF's own mbatchd architecture, makes job states, queue limits,
signals, and accounting consistent by construction, and scales to the full
"as much like LSF as possible" ambition. Cost: daemon lifecycle management,
handled by auto-start and an explicit `lsfem` admin command.

## Architecture

```
  bsub  bjobs  bhist  bkill  ...        lsfem (admin)
        \    |     |      /
         Unix socket, JSON-line protocol
                   |
              mbatchd (daemon)
              |     |        |
        scheduler  store   executor children
                   |
                SQLite state
```

Package layout:

```
src/lsfem/
  __init__.py        version, identity strings
  config.py          root discovery, lsf.conf / lsb.queues / lsb.hosts parsing
  models.py          Job, ArrayJob, Queue, Host, Event dataclasses
  store.py           SQLite schema and queries (daemon-side)
  daemon.py          server loop, lifecycle, request handlers
  scheduler.py       pure dispatch decisions
  executor.py        spawn, signal, reap, rusage of job processes
  client.py          connect, auto-start, request/response
  output.py          LSF-like table formatting and field widths
  patterns.py        %J / %I / %P / %U ... substitution
  cli/
    common.py        shared argparse plumbing and error conventions
    bsub.py bjobs.py bhist.py bkill.py bqueues.py bhosts.py bparams.py
    bpeek.py bmod.py bwait.py bstop.py bresume.py bacct.py
    lsid.py lsload.py lshosts.py busers.py
  admin.py           the `lsfem` command
tests/
  unit/...  integration/...  acceptance/...
```

### Filesystem layout

```
$LSFEM_ROOT/                 default ~/.lsfem
  conf/lsf.conf              LSF-style settings (defaults generated on first use)
  conf/lsb.queues            queue definitions
  conf/lsb.hosts             host definitions
  work/mbatchd.sock          Unix socket
  work/mbatchd.pid
  work/mbatchd.lock
  work/state.db              SQLite (WAL)
  work/jobs/<array>.<index>/  job.sh, env, stdout, stderr spool
  log/mbatchd.log
```

`LSF_ENVDIR`, when set and `LSF_EMULATOR_ROOT` is unset, points at the conf
directory instead of `$LSFEM_ROOT/conf` (mirroring real LSF).
`LSF_EMULATOR_ROOT` takes precedence over `LSF_ENVDIR`, so an isolated test
instance never reads a site's exported config. If the socket path
would exceed the Unix socket limit (~108 bytes), the socket falls back to
`/tmp/lsfem-<uid>-<hash>.sock` and the path is recorded in the work dir.

### Daemon lifecycle

- Any client command connects to the socket; if the daemon is not running, the
  client starts it: double-fork, `setsid`, a lock file to prevent races, then
  wait (bounded, e.g. 10 s) for the socket to accept connections.
- `lsfem daemon start|stop|restart|status` gives explicit control.
  `lsfem daemon stop` sends TERM to running jobs, waits briefly, KILLs what
  remains, records them as EXIT, then shuts the daemon down.
- Protocol and state versions are checked on connect. A client/daemon mismatch
  prints a clear "restart the daemon" error rather than misbehaving.
- A stale socket or PID file is detected and cleaned up.
- On an unclean daemon restart, jobs recorded as RUN are marked UNKWN (as LSF
  does when it loses contact); PEND jobs remain queued. `bkill`/`lsfem reset`
  can clear them.

### Protocol

Newline-delimited JSON over a Unix stream socket, one request per connection:

```json
{"v": 1, "cmd": "submit", "args": {...}}
{"ok": true, "result": {...}}
{"ok": false, "error": {"code": 1, "message": "Queue <foo> does not exist. Job not submitted."}}
```

Commands: `submit`, `query_jobs`, `query_history`, `kill`, `queues`, `hosts`,
`params`, `peek`, `modify`, `wait`, `stop`, `resume`, `accounting`, `status`,
`shutdown`. Error messages are generated daemon-side in LSF's wording where
LSF has a wording for the case.

### State

SQLite in WAL mode, owned by the daemon (sole writer; clients read only through
the socket). Tables:

- `meta(key, value)` - schema version, next job ID, daemon instance ID.
- `arrays(id, name, count, max_running, submit_time, ...)`.
- `jobs(id, array_id, index, name, user, queue, project, status, substate,
  submit_time, start_time, end_time, exit_code, term_signal, slots,
  mem_request_kb, command, cwd, stdin_path, stdout_path, stderr_path,
  output_spool, error_spool, pgid, host, priority, ...)`.
- `events(id, array_id, index, time, kind, reason, detail)` - every state
  transition, for `bhist` and `bacct`.

History is retained across daemon restarts; `lsfem reset` clears it.

## Job Model

### Identity

Job IDs are monotonically increasing integers per instance. A job array has a
numeric ID; its elements are addressed as `123[1]`, `123[2]`, ... and stored as
`(array_id, index)`. `%J` and `LSB_JOBID` are the numeric ID; `%I` and
`LSB_JOBINDEX` are the index (0 for a non-array job). `bjobs` displays
`123[1]`, matching LSF.

### Arrays

`-J` accepts LSF syntax: `name`, `name[1-100]`, `name[1-100:5]`,
`name[1,3,5]`, and `%M` (max concurrently running elements). Invalid syntax
fails with LSF-style messages (`Bad job name. Job not submitted.`). `%M`
throttles dispatch per array; a `%M` of 0 means no cap. Killing the array ID
kills its elements; killing a single `123[4]` kills just that element.

### States

Displayed statuses: `PEND`, `RUN`, `DONE`, `EXIT`, `PSUSP`, `USUSP`, `SSUSP`,
`UNKWN`.

- PEND reasons (shown by `bjobs -l`, and in LSF's wording): waiting for
  dispatch, not enough job slots, memory not available, queue job limit,
  array element limit.
- EXIT reasons: `exit code N`, `TERM_ADMIN`, `TERM_OWNER`, or the signal name.
- DONE means exit code 0.

### Resources

- `-n N`: slots requested (default 1). Slots are accounted against the host's
  configured slot count (default: `os.cpu_count()`).
- `-R "rusage[mem=N]"`: memory request, accounted against host memory.
- `-M N`: hard memory limit, applied as `RLIMIT_AS` in the child where the
  platform allows.
- `-W HH:MM`: runtime limit; the daemon terminates the job when exceeded.
- `-sp N`: user job priority, used before submit time in dispatch order.

Memory units follow `LSF_UNIT_FOR_LIMITS` in `lsf.conf`; the shipped default
config uses MB, matching how `longhaul` passes `rusage[mem=8000]`.

### Environment and file patterns

The submitting environment is snapshotted at submit time and restored for the
job, with LSF variables added: `LSB_JOBID`, `LSB_JOBINDEX`, `LSB_JOBNAME`,
`LSB_QUEUE`, `LSB_PROJECT`, `LSB_HOSTS`, `LSB_SUBMIT_HOST`, `LSB_EXEC_HOST`,
`LSB_SUBMIT_DIR`, `LSB_JOBFILENAME`, `LSB_OUTPUTFILE`, `LSB_ERRORFFILE`,
`LSB_ARRAY_JOBID` (for array elements). The exact list is verified against
IBM's "environment variables set for job execution" page during
implementation.

File patterns support at least `%J`, `%I`, `%P`, `%U`, `%G` (LSF's documented
set for `-o`/`-e`/`-i`/`-cwd`/`-outdir`). Unknown patterns are left literal,
as LSF does.

## Scheduling Model

One host (`localhost`) with a configurable slot count and memory total. Queues
come from config with `PRIORITY`, `QJOB_LIMIT`, `UJOB_LIMIT`, and host/user
restrictions. Dispatch order: queue priority, then job priority (`-sp`), then
submit time. An element is dispatchable when:

- the queue and user job limits allow it,
- its array's `%M` cap allows it,
- the host has free slots and memory for its request.

The scheduler runs on every submit/kill/exit event and on a periodic tick
(about 1 s) for time-based transitions (`-W`). Pending jobs get a reason
recorded on each tick so `bjobs -l` can explain why they wait. This is LSF's
slot model in miniature, not a full fairshare implementation.

## Execution Model

For each dispatched element the daemon:

1. Creates `work/jobs/<array>.<index>/`, writes `job.sh` (the command line,
   run with `/bin/sh`), an `env` snapshot, and spool files.
2. Forks a child in a new process group. The child restores the environment,
   `chdir`s to the submission directory (or `-cwd`), applies `-M` rlimits,
   redirects stdin (`-i` file, script file, or `/dev/null`) and stdout/stderr
   (to `-o`/`-e` paths after pattern substitution, or to spool files), and
   `exec`s the shell.
3. Records the PGID, start time, and host in the store, and a RUN event.
4. Reaps the child with `wait4`/`resource` accounting, records exit code,
   signal, and CPU time, and emits DONE or EXIT.

Output is written directly to the requested files when `LSB_STDOUT_DIRECT=Y`
(the shipped default), otherwise buffered and copied at completion like LSF.

`bkill` sends the requested signal (default TERM) to the job's process group;
`bkill -s STOP` yields USUSP and CONT resumes. If the job dies from an
admin-sent signal, the exit reason is `TERM_ADMIN`.

## Command Surface and Fidelity

Default output formats follow the LSF 10.1 documentation: same headers, same
column order, same fixed widths, same date style (`Dec  8 02:34`), `-w` wide
mode, and LSF's exit codes (for example `bjobs`: 0 when jobs are found, 1 when
none match, 255 on errors). `-o` custom field lists and `-json` come later.

Milestones, in the requested order:

**M0 - foundation.** Package, config/root discovery, SQLite store, daemon with
auto-start, `lsfem` admin (start/stop/restart/status/config/reset/version),
protocol, logging, test harness for isolated instances.

**M1 - bsub, bjobs, bhist, bkill.**
- `bsub`: command line and `bsub < script` (including `#BSUB` directives),
  `-J` (name and arrays with `%M`), `-n`, `-R rusage[mem=]` and
  `span[hosts=1]` (trivially satisfied on one host, but parsed and validated),
  `-M`, `-W`, `-q`, `-o`, `-e`, `-P`, `-K`, `-sp`.
- `bjobs`: default view, job/array IDs, `-J name`, `-a`, `-u`, `-p`, `-r`,
  `-d`, `-w`.
- `bhist`: summary table (`PEND PSUSP RUN USUSP SSUSP UNKWN TOTAL`) for own
  jobs, ID filters, `-a`.
- `bkill`: IDs, array IDs, `-J name`, `-q`, `-u`, `-r`, `-s signal`, `0`.

**M2 - cluster views.** `bqueues`, `bhosts`, `bparams`, `lsid`, `lsload`,
`lshosts`, `busers`, `bjobs -l`, and `lsb.queues` / `lsb.hosts` parsing.

**M3 - job control and accounting.** `bpeek`, `bmod`, `bwait`, `bstop`,
`bresume`, `bacct`, `bhist -l`, `bjobs -o` / `-json`, `bsub -w` dependencies,
`-I` / `-Is` interactive.

**M4 - depth.** Resource requirement expressions beyond `rusage[mem]`, host
groups, queue-level load thresholds, pre-exec/post-exec hooks, richer
`bparams`, and any LSF config keys the motivating projects need.

## Configuration

Defaults are generated on first use so that `bsub sleep 1` works in an empty
root:

- one queue, `normal`, priority 30, no limits;
- one host, `localhost`, slots = CPU count, memory = total RAM.

`lsf.conf` is `KEY = VALUE`. Honored initially: `LSF_CLUSTER_NAME`,
`LSF_UNIT_FOR_LIMITS`, `LSB_STDOUT_DIRECT`, `LSB_SCHED_INTERVAL`.
`lsb.queues` is parsed for `Begin Queue` / `End Queue` blocks with
`QUEUE_NAME`, `PRIORITY`, `DESCRIPTION`, `HOSTS`, `USERS`, `QJOB_LIMIT`,
`UJOB_LIMIT`. `lsb.hosts` is parsed for `HOST_NAME`, `MXJ`, and host groups.

Unknown config keys are never silently dropped: `lsfem config check` lists
them, and the daemon logs them at startup. Invalid values prevent the daemon
from starting, as with LSF.

## Testing

- **Unit:** argument parsing, `-J` array syntax, pattern substitution, queue
  config parsing, scheduler decisions (pure functions), output formatting
  against golden strings, store queries.
- **Integration:** each test gets a temporary `LSFEM_ROOT`, starts a real
  daemon, drives the real CLI entry points as subprocesses, and asserts on
  command output, exit codes, job states, and files on disk.
- **Acceptance (RSM array launcher):** submit
  `bsub -J "sim[1-40]%3" -q normal -n 2 -R "rusage[mem=512]" -o logs/%J.%I.out -e logs/%J.%I.err -- worker --lsf`
  where the worker records its `LSB_JOBINDEX`, start time, and end time.
  Assert all 40 indices ran exactly once, never more than 3 at a time, log
  files are named `<arrayid>.<index>.out/.err`, throttled elements show PEND
  with an array-limit reason, `bhist` totals match, and `bkill` cancels the
  remainder.
- **Acceptance (LSF executor):** submit
  `bsub -q normal -P myproj -J probe-1 -n 2 -R "span[hosts=1] rusage[mem=1024]" -M 1024 -W 1 -o logs/probe.out -e logs/probe.err /bin/sh job.sh`,
  poll `bjobs -J probe-1` through PEND/RUN/DONE, parse `JOBID ... STAT ...
  JOB_NAME` rows the way `longhaul` does, and `bkill` a second long-running
  job by ID. Assert `-W` terminates the overrunning job with EXIT, the
  `span[hosts=1]` requirement is accepted, and `bjobs -J` finds the job by
  name and reports nothing after completion.

## Decided and Open

Decided with the user: approach C (central daemon); command order starting
with `bsub`/`bjobs`, then `bhist`, then the rest; jobs run locally; fidelity
to LSF's CLI behavior is the point; the first acceptance bar covers both
longhaul workflows (the RSM array launcher and the LSF executor plan), so
`-W`, `span[hosts=1]`, and `bjobs -J` are in M1.

Left to the builder: exact per-command flag coverage in each milestone, the
SQLite schema details, protocol message shapes, dispatch tick tuning, and
which LSF config keys beyond the listed subset are worth supporting. During
implementation, LSF's published man pages are the reference for output
formats and error strings; where LSF's behavior is ambiguous, the emulator
picks the documented behavior and records the choice in its README.
