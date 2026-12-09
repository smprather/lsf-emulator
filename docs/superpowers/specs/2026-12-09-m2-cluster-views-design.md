# M2 Cluster Views Design

Date: 2026-12-09
Status: approved by the request to identify and build the next wave

## Intent

M1 shipped `bsub`, `bjobs` (including `-l`), `bhist`, and `bkill`. The design
orders M2 next: the cluster views. Software under test against the emulator
should be able to ask what queues and hosts exist, how busy they are, who is
using them, and what parameters the cluster runs with, the way it does with
real LSF tools. M2 also makes the configuration real: queues and hosts can be
defined in `lsb.queues`, `lsb.hosts`, and `lsb.params` instead of the single
hard-coded queue and host the daemon has today.

## Scope

Configuration, in `src/lsfem/config.py`:

- `lsb.queues`: `Begin Queue` / `End Queue` blocks parsed for `QUEUE_NAME`,
  `PRIORITY`, `DESCRIPTION`, `HOSTS`, `USERS`, `QJOB_LIMIT`, `UJOB_LIMIT`, and
  `MAX_JOBS`. `-`, `()`, and `0` limits mean no limit. A missing file keeps
  the current default: one `normal` queue at priority 30.
- `lsb.hosts`: a `Begin Host` section whose header row names the columns.
  Only `MXJ` is honoured (as the host's job slots and its `bhosts` MAX). A
  row naming this host wins, then a `default` row, then no override.
- `lsb.params`: `Begin Parameters` / `End Parameters` parsed for
  `DEFAULT_QUEUE`, `MBD_SLEEP_TIME`, `SBD_SLEEP_TIME`, `JOB_ACCEPT_INTERVAL`,
  and kept whole for `bparams -a`. `LSB_SCHED_INTERVAL` in `lsf.conf` still
  wins over `MBD_SLEEP_TIME` for the dispatch interval.
- `DEFAULT_QUEUE` names the queue `bsub` uses without `-q`. It defaults to
  `normal`, or to the first queue in `lsb.queues` when that file defines no
  `normal` queue. Naming an undefined queue is a configuration error.
- `QueueConfig` gains `max_jobs` (displayed by `bqueues`, not enforced: the
  scheduler already enforces `QJOB_LIMIT` and `UJOB_LIMIT`, and those limits
  become reachable once queues can be configured). `Settings` gains
  `default_queue` and the raw `lsb.params` pairs.
- Queue `USERS` is enforced at submit time: an entry of `all`, the submitting
  user, or the user's primary group (as `@group`) admits the job; anything
  else fails with `User <u> is not allowed to submit to queue <q>. Job not
  submitted.` Queue `HOSTS` is parsed and displayed but not enforced on a
  single host.

Commands, all thin clients over one new daemon `cluster` request that returns
queue, host, and user counts plus the settings the views need:

- `bqueues [-l] [-w] [queue...]`: `QUEUE_NAME PRIO STATUS MAX JL/U JL/P JL/H
  NJOBS PEND RUN SUSP`, status `Open:Active`, counts of active job elements.
- `bhosts [-l] [-w] [host...]`: `HOST_NAME STATUS JL/U MAX NJOBS RUN SSUSP
  USUSP RSV`; `-l` adds the scheduling-load section.
- `lsload [-l] [-w] [-a] [host...]`: real load read from `/proc` on the
  client (the local host is the cluster): 1/5/15-minute load averages,
  utilisation derived from load, free swap and memory from `/proc/meminfo`.
  Approximate indices (`pg`, `ls`, `io`) read as zero; the README says so.
- `lshosts [-l] [-w] [host...]`: static host facts: type from
  `platform.machine()`, model `-`, cpu factor `1.0`, cpus and memory from the
  host configuration.
- `busers [-l] [-w] [user...|all]`: per-user active counts; no argument means
  the current user, `all` means every user seen in any job plus the current
  user. `JL/P` and `MAX` are `-` (the emulator has no `lsb.users`).
- `lsid`: emulator version line, cluster name, and master (this) host.
- `bparams [-a] [-l]`: the documented short, long, and all formats over the
  effective parameters (file values, with `DEFAULT_QUEUE` and
  `MBD_SLEEP_TIME` filled from settings when absent).

Shared behaviour, following the M1 commands: `-V` prints the emulator version
line; unsupported options fail loudly; a missing queue, host, or user prints
`Queue <x> does not exist.` (likewise `Host`, `User`) to stderr and the
command exits 1 when nothing was shown, 0 otherwise.

`lsfem config check` now lists unknown `lsf.conf` keys (one
`Unknown lsf.conf key: <KEY>` line per key on stderr, exit 255) instead of
dropping them silently, and still validates the batch config files through
`load_settings`. `lsfem config show` gains `DEFAULT_QUEUE` and `HOST` lines.

The package version goes to 0.2.0.

## Non-goals

M3 job control (`bpeek`, `bmod`, `bwait`, `bstop`, `bresume`, `bacct`) and
`bjobs -o` / `-json` stay out, as do `lsb.users`, host groups, fairshare,
queue windows, and enforcing `MAX_JOBS` or queue `HOSTS`.

## Approaches considered

Daemon-served views (chosen): one `cluster` handler computes counts from the
store, so every view agrees with `bjobs`. Client-side `load_settings` reads
were the alternative for `lsid` and `bparams`; they would work with the
daemon down but split the pattern the other commands use, and counts are
needed by most views anyway.

## Testing

Unit tests for the three parsers and the new output formatters and option
parsers, plus integration tests that write real `lsb.queues` / `lsb.hosts` /
`lsb.params` files, start a daemon, and drive the real CLI: queue limits
holding jobs PEND, the default queue routing a submission, `USERS`
rejection, `MXJ` sizing the host, and each view's output and exit codes.
