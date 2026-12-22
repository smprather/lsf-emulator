# lsf-emulator

A local emulator of IBM Spectrum LSF's batch command-line tools.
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
bqueues                       # QUEUE_NAME PRIO STATUS MAX JL/U ... NJOBS PEND RUN SUSP
bhist                         # Summary of time in seconds spent in various states
bkill 1
lsf-emulator daemon status           # mbatchd is running (pid ...)
```

The first command starts the background daemon (`mbatchd`) automatically;
`lsf-emulator daemon stop` stops it (and terminates any running jobs).

## How it works

A background daemon owns all state in SQLite and schedules jobs on the local
machine. The CLI commands connect over a Unix socket. Each job
runs as a shell process in its own process group, with LSF's environment
variables set (`LSB_JOBID`, `LSB_JOBINDEX`, `LSB_JOBNAME`, `LSB_QUEUE`,
`LSB_HOSTS`, ...), file patterns expanded (`%J`, `%I`, `%P`, `%U`, `%G`), and
its state transitions recorded for `bhist`.

```
$LSF_EMULATOR_ROOT/                 default ~/.lsf-emulator
  conf/lsf.conf              settings (generated on first use)
  conf/lsb.queues            queue definitions (optional)
  conf/lsb.hosts             host resources and emulated hosts (optional)
  conf/lsb.params            cluster parameters (optional)
  work/mbatchd.sock          Unix socket
  work/state.db              SQLite job state
  work/jobs/<id>.<index>/     per-job spool: job.sh, env, stdout, stderr
  log/mbatchd.log
```

## Commands

| Command | Supported |
|---------|-----------|
| `bsub` | `-J` (name, arrays, `%M`), `-q`, `-n`, `-R` (see resource requirements below), `-M` (memory limit with optional `K/M/G/T/P/E/Z` units), `-W`, `-ptl`, `-w` (dependencies: `done(id)`, `ended(id)`, `exit(id,N)`, combined with `&&`, `\|\|`, `!` and parentheses over numeric job and array-element specs), `-o`/`-oo`, `-e`/`-eo`, `-outdir`, `-cwd`, `-P`, `-i`, `-sp`, `-K`, `--`, job script on stdin with `#BSUB` directives; without `-q` the submission goes to the configured default queue. `-o`/`-e` append; `-oo`/`-eo` overwrite. Without `-e`/`-eo`, standard error goes to the `-o`/`-oo` file. |
| `bjobs` | job IDs (`123`, `123[4]`, `123[1-5]`), `-l`, `-o` (custom fields: `JOBID USER JOB_NAME STAT QUEUE FROM_HOST EXEC_HOST PROJECT SUBMIT_TIME START_TIME END_TIME EXIT_CODE SLOTS MEM_REQ_MB COMMAND PEND_REASON COMBINED_RESREQ`), `-noheader`, `-json`, `-a`, `-u`, `-J`, `-p`, `-r`, `-d`, `-w`, `-V` |
| `bhist` | job IDs, `-l`, `-a`, `-u`, `-V`; window from `LSB_BHIST_HOURS` (default one week) |
| `bkill` | job IDs (including `0` for all your jobs), `-J`, `-q`, `-u`, `-p`, `-r`, `-s` |
| `bstop` | job IDs, `-J`, `-q`, `-u`; pending jobs become PSUSP, running jobs USUSP |
| `bresume` | job IDs, `-J`, `-q`, `-u`; PSUSP returns to PEND, USUSP continues |
| `bwait` | job IDs, `-J`, `-u`, `-a`; exits with the first failing job's status |
| `bpeek` | job IDs, `-J`, `-u`; prints each job's output then error text so far |
| `bmod` | job IDs with `-J` (rename), `-q`, `-n`, `-R`, `-M`, `-W`, `-ptl`/`-ptln`, `-w`, `-o`/`-oo`, `-e`/`-eo`, `-i`, `-P`, `-sp`; pending jobs only |
| `bacct` | job IDs, `-l`, `-a`, `-u`, `-J`, `-V`; finished jobs in the `LSB_BHIST_HOURS` window |
| `bqueues` | queue names, `-l`, `-w`, `-V` |
| `bhosts` | host names, `-l`, `-w`, `-V` |
| `lsload` | host names, `-l`, `-w`, `-a`, `-V` |
| `lshosts` | host names, `-l`, `-w`, `-V` |
| `busers` | user names or `all`, `-l`, `-w`, `-V`; no argument shows the current user |
| `bparams` | `-a`, `-l`, `-V` |
| `lsid` | `-V` |
| `lsf-emulator` | `daemon start\|stop\|restart\|status`, `config show\|check`, `reset`, `version` |

Queues are defined in `lsb.queues` (`Begin Queue` blocks: `QUEUE_NAME`,
`PRIORITY`, `DESCRIPTION`, `HOSTS`, `USERS`, `QJOB_LIMIT`, `UJOB_LIMIT`,
`MAX_JOBS`, `PJOB_LIMIT`, `HJOB_LIMIT`, `PEND_TIME_LIMIT`; `-`, `()` and `0`
limits mean no limit). `QJOB_LIMIT` caps slots across a queue. `UJOB_LIMIT` caps each user's
slots within that queue. A
queue's `USERS` list (`all`, a user name, or `@group` for the user's primary
group) decides who may submit to it. `lsb.params` supplies `DEFAULT_QUEUE`
(the queue `bsub` uses without `-q`) and `MBD_SLEEP_TIME` (the dispatch
interval, unless `LSB_SCHED_INTERVAL` is set). `lsb.hosts` supplies the
host's `MXJ` slot count from the row naming this host, or the `default` row;
`LSF_EMULATOR_HOST_SLOTS` still wins over both. With none of the batch files
present, the defaults are one `normal` queue and this host with a slot per
CPU.

A job that stays pending past its pending time limit moves to `EXIT` with
reason `pending time limit reached`. Set the limit with
`bsub -ptl [hour:]minute` (job-level; `0` disables it) or the queue's
`PEND_TIME_LIMIT`; `bmod -ptl` changes it and `bmod -ptln` clears the
job-level limit so the queue's applies.

Unsupported options fail loudly with an error; they are never silently
ignored.

## Resource requirements

`bsub -R 'select[type==X86_64 && ncpus>=2] span[hosts=1] rusage[mem=512M]' true`
selects eligible hosts and requests memory. `select` supports parentheses,
`&&`, `||`, `!`, and comparisons using `=`, `==`, `!=`, `<`, `<=`,
`>`, and `>=`. Compare `type` and `model` as strings, and `ncpus`, `maxmem`
(in MB), and `osrel` (the major OS version) as numbers. Use a configured
boolean resource as a bare name. Jobs without an eligible host stay pending.
`bjobs -o 'jobid stat pend_reason combined_resreq'` shows the selection and
its pending reason. `order` and `same` sections are accepted for compatibility
and have no scheduling effect.

## Emulated execution hosts

Add rows marked `EMULATED=Y` to `lsb.hosts` to give jobs distinct hostnames
and filesystem views. The regular host acts as the submit host. Queues use
the emulated hosts by default. Set a queue's `HOSTS` to select specific hosts
or explicitly include the real hostname.

```text
Begin Host
HOST_NAME MXJ EMULATED TYPE    NCPUS MAXMEM RESOURCES       HIDDEN_PATHS
exec01    4   Y        X86_64  4     8192   (fast_scratch)  (/tmp/local /data/submit-only)
exec02    2   Y        X86_64  2     4096   ()              ()
End Host
```

The listed hidden directories must exist and use absolute paths. The
execution host sees empty, read-only mounts at those paths. Files written
elsewhere are visible on the real filesystem and owned by the submitting
user. `TYPE`, `MODEL`, `NCPUS`, `MAXMEM`, `OSREL`, and `RESOURCES` are optional
selection attributes. `MXJ` controls the number of available job slots.

When a job's `-o`/`-oo`/`-e`/`-eo` destination falls under a hidden path, the
execution host cannot create it. The emulator leaves the submission-host file
alone and keeps that stream in the job's spool, so `bpeek` still works;
`bjobs -l` and `bhist -l` report that the output file could not be created.

Emulated hosts require the Linux `unshare` executable and unprivileged user,
mount, and UTS namespaces. The daemon checks this configuration at startup.

## Environment variables

| Variable | Meaning |
|----------|---------|
| `LSF_EMULATOR_ROOT` | Instance root (default `~/.lsf-emulator`); when set, its `conf/` is always used |
| `LSF_ENVDIR` | Configuration directory when `LSF_EMULATOR_ROOT` is unset (default `~/.lsf-emulator/conf`) |
| `LSB_BHIST_HOURS` | How far back `bhist` and `bacct` look (default 168) |

`lsf.conf` settings: `LSF_CLUSTER_NAME`, `LSF_UNIT_FOR_LIMITS` (KB/MB/GB),
`LSB_STDOUT_DIRECT`, `LSB_SCHED_INTERVAL`, `LSF_EMULATOR_HOST_SLOTS`,
`LSF_EMULATOR_HOST_MEMORY_MB`.

## Differences from real LSF

- Each job runs on one host. `span[hosts=1]` is supported.
- CPU slots are accounted, not partitioned; memory requests are accounted,
  and `-M` is enforced with `ulimit -v`.
- The emulator writes to `-o`/`-oo` and `-e`/`-eo` files as the job runs
  by default (`LSB_STDOUT_DIRECT=Y`). With `N`, it writes buffered output
  when the job finishes. `-o`/`-e` append and `-oo`/`-eo` truncate; without
  `-e`/`-eo`, standard error is merged into the `-o`/`-oo` target. The
  per-job spools serve `bpeek` in both modes.
- `-W` is accepted and enforced, but only whole minutes (LSF's
  `[hour:]minute`).
- The emulator enforces `QJOB_LIMIT`, `UJOB_LIMIT` and `USERS`, and applies
  `HOSTS` when emulated hosts are configured. `bqueues` also displays
  `MAX_JOBS`, `PJOB_LIMIT`, and `HJOB_LIMIT`.
- `lsload` reads the local machine: the 1-minute load average stands in for
  `r15s`, utilisation is derived from load, and `pg`, `ls` and `io` read as
  zero. `busers` shows `-` for `JL/P` and `MAX` (there is no `lsb.users`),
  and `lshosts` shows `-` for the model and `(mg)` for resources.
  `bparams` falls back to the dispatch interval for the job checking
  interval when `SBD_SLEEP_TIME` is unset.
- Dependencies (`-w`) accept numeric job and array-element specs only, and a
  condition must hold for every matched element. `-outdir` names its files
  `%J.%I.out` and `%J.%I.err`. Interactive `bsub -I` is not supported.
- `bmod` changes pending jobs only; running and finished jobs are reported
  as not modified. `bpeek` prints raw output and error text with no headers.
- `bjobs -json` emits LSF's `COMMAND`/`JOBS`/`RECORDS` envelope; `-o` selects
  the record fields, as in LSF (`bjobs -o FMT -json`).
- `bjobs -noheader` omits column headings in default, wide (`-w`), and custom
  (`-o`) tables. For example, `bjobs -o pend_reason -noheader 123` prints the
  pending reason for job 123.
- The daemon reads its configuration once at startup; restart it to apply
  edits to `lsf.conf` or the batch files. `SSUSP` is displayed and counted
  but never assigned, because one local host has no system-suspend source.
- No email, fairshare, preemption, MultiCluster, or application profiles.
- Identity output says "LSF emulator" rather than claiming to be LSF.
- Where LSF's own wording for an edge case is unknown, the emulator picks
  one message and uses it consistently (for example `No job found`).

## Tests

```
uv run pytest
```

The suite runs the real daemon and CLI in isolated temporary roots
(`LSF_EMULATOR_ROOT` under `tmp_path`), including acceptance tests for both LSF
workflows.
