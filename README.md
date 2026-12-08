# lsf-emulator

A local, single-host emulator of IBM Spectrum LSF's batch command-line tools.
Software that submits to LSF can be exercised end to end on a development
machine: the commands behave like LSF's, but jobs run as ordinary local
processes.

It is built for testing LSF integration code without an LSF farm - for
example, a pipeline that submits a throttled job array and reads
`LSB_JOBINDEX` in its workers, or an executor that submits with
`bsub -R "span[hosts=1] rusage[mem=1024]"`, polls `bjobs -J`, and cancels with
`bkill`.

## Install

Requires Linux and Python >= 3.11. Runtime code uses only the standard
library.

```
uv sync
```

## Quick start

```
bsub sleep 10                 # Job <1> is submitted to queue <normal>.
bjobs                         # JOBID USER STAT QUEUE FROM_HOST EXEC_HOST JOB_NAME SUBMIT_TIME
bhist                         # Summary of time in seconds spent in various states
bkill 1
lsfem daemon status           # mbatchd is running (pid ...)
```

The first command starts the background daemon (`mbatchd`) automatically;
`lsfem daemon stop` stops it (and terminates any running jobs).

## How it works

A background daemon owns all state in SQLite and schedules jobs onto one
local host; the CLI commands are thin clients over a Unix socket. Each job
runs as a shell process in its own process group, with LSF's environment
variables set (`LSB_JOBID`, `LSB_JOBINDEX`, `LSB_JOBNAME`, `LSB_QUEUE`,
`LSB_HOSTS`, ...), file patterns expanded (`%J`, `%I`, `%P`, `%U`, `%G`), and
its state transitions recorded for `bhist`.

```
$LSFEM_ROOT/                 default ~/.lsfem
  conf/lsf.conf              settings (generated on first use)
  work/mbatchd.sock          Unix socket
  work/state.db              SQLite job state
  work/jobs/<id>.<index>/     per-job spool: job.sh, env, stdout, stderr
  log/mbatchd.log
```

## Commands (milestone 1)

| Command | Supported |
|---------|-----------|
| `bsub` | `-J` (name, arrays, `%M`), `-q`, `-n`, `-R` (`rusage[mem=N]`, `span[hosts=1]`), `-M`, `-W`, `-o`, `-e`, `-P`, `-i`, `-sp`, `-K`, `--`, job script on stdin with `#BSUB` directives |
| `bjobs` | job IDs (`123`, `123[4]`, `123[1-5]`), `-l`, `-a`, `-u`, `-J`, `-p`, `-r`, `-d`, `-w`, `-V` |
| `bhist` | job IDs, `-a`, `-u`, `-V`; window from `LSB_BHIST_HOURS` (default one week) |
| `bkill` | job IDs (including `0` for all your jobs), `-J`, `-q`, `-u`, `-p`, `-r`, `-s` |
| `lsfem` | `daemon start\|stop\|restart\|status`, `config show\|check`, `reset`, `version` |

Unsupported options fail loudly with an error; they are never silently
ignored.

## Environment variables

| Variable | Meaning |
|----------|---------|
| `LSFEM_ROOT` | Instance root (default `~/.lsfem`) |
| `LSF_ENVDIR` | Configuration directory (default `$LSFEM_ROOT/conf`) |
| `LSB_BHIST_HOURS` | How far back `bhist` looks (default 168) |

`lsf.conf` settings: `LSF_CLUSTER_NAME`, `LSF_UNIT_FOR_LIMITS` (KB/MB/GB),
`LSB_STDOUT_DIRECT`, `LSB_SCHED_INTERVAL`, `LSFEM_HOST_SLOTS`,
`LSFEM_HOST_MEMORY_MB`.

## Differences from real LSF

- One host only: `span[hosts=1]` is trivially satisfied, and any other span
  is rejected.
- CPU slots are accounted, not partitioned; memory requests are accounted,
  and `-M` is enforced with `ulimit -v`.
- Output is written directly to `-o`/`-e` files (as with
  `LSB_STDOUT_DIRECT=Y`); without them, output goes to the job spool
  directory, not to mail.
- `-W` is accepted and enforced, but only whole minutes (LSF's
  `[hour:]minute`).
- No email, fairshare, preemption, MultiCluster, or application profiles.
- Identity output says "LSF emulator" rather than claiming to be LSF.
- Where LSF's own wording for an edge case is unknown, the emulator picks
  one message and uses it consistently (for example `No job found`).
- `LSB_ERRORFFILE` is set as documented in this project's plan; the name
  will be checked against IBM's published variable list in a later
  milestone.

## Tests

```
uv run pytest
```

The suite runs the real daemon and CLI in isolated temporary roots
(`LSFEM_ROOT` under `tmp_path`), including acceptance tests for both LSF
workflows.
