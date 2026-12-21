# Issues #8 and #9: hidden output files and pending time limits

## Context

Two new issues were filed against the emulator:

- **#8** — `-o`/`-oo`/`-e`/`-eo` output files ignore an emulated execution
  host's `hidden_paths`, because the daemon opens the destination outside the
  job's mount namespace.
- **#9** — `bsub -ptl [hour:]minute` is unsupported; a job that stays `PEND`
  past its pending time limit should go to `EXIT`.

**#7** (`-oo`/`-eo` overwrite and stderr merging) is already implemented by
commit `61dba72` in the 0.3.0 release, with acceptance coverage in
`tests/integration/test_output_modes.py`. It needs verification and closing,
not code.

## #8: output files on an emulated host with `hidden_paths`

### Intent

Real LSF creates a job's output file on the execution host. When that host
cannot see the requested directory, the file is not created there. The
emulator currently opens the target from the daemon's filesystem view, so an
emulated host's `hidden_paths` never apply to `-o`/`-oo`/`-e`/`-eo`. This
hides exactly the failure longhaul needs to reproduce.

### Behaviour

- When the job's execution host is emulated and the resolved destination is
  the host's hidden path or lies inside one, the emulator does not create or
  truncate that file. An existing submit-host file is left untouched.
- The stream is still captured in the job's spool, so `bpeek` works and the
  job's exit status is unaffected.
- If only one stream is hidden, the other still goes to its requested file.
- Without `-e`/`-eo`, stderr is merged into the stdout target; if that target
  is hidden, both streams stay in the spool.
- `LSB_OUTPUTFILE` and `LSB_ERRORFILE` keep the requested path, as on a real
  execution host, even when the file cannot be created there.
- `bhist -l` records an `OUTPUT` event and `bjobs -l` shows a line naming the
  path and execution host.

### Approach

Check at dispatch whether the resolved destination falls under one of the
execution host's `hidden_paths`. `HostConfig.hidden_paths` is already absolute
and resolved; resolve the destination with `Path.resolve(strict=False)` and
compare with `is_relative_to`. This mirrors the namespace lookup for hidden
mount points, including paths that traverse symlinks or `..`.

The alternative — opening the destination inside the job's mount namespace
and passing the file descriptors back to the daemon — is exact for every
filesystem edge case, but needs fd passing (SCM_RIGHTS) and namespace helper
changes for the same observable result. It is rejected as unnecessary
machinery.

### Implementation notes

- `daemon._hidden_by_host(host, path)` helper.
- In `run_job`, build the environment-facing job (with requested paths)
  before filtering; then drop hidden targets, force `overwrite=False` for
  them, and add no copies. The spool becomes the stream destination.
- Add `output_note` to `Job` and the `jobs` table (default `""`, migrated like
  other later columns); `bjobs -l` prints it.
- README: document the fallback under emulated execution hosts.
- Tests: a pre-existing hidden file stays byte-identical under `-oo`; output
  is visible through `bpeek`; job is `DONE`; one-visible/one-hidden streams;
  notes in `bjobs -l` and `bhist -l`.

## #9: pending time limit

### Behaviour

- `bsub -ptl [hour:]minute` stores a job-level pending limit in seconds.
- `bmod -ptl [hour:]minute` sets it; `bmod -ptln` clears it to inherit.
- Effective limit: the job value when set (`0` means explicitly no limit),
  otherwise the queue's `PEND_TIME_LIMIT`, otherwise none. The queue key is
  parsed from `lsb.queues` in the same `[hour:]minute` form.
- A job whose accumulated `PEND` time reaches its effective limit moves to
  `EXIT` with reason `pending time limit reached`; it never starts if it is
  still pending at that tick.
- `bjobs -o "JOBID STAT EXIT_CODE"` shows `EXIT` and `-`, like other jobs
  killed before they ran.
- `bjobs -l` and `bhist -l` show the reason.
- `bsub -h`, `bmod -h`, and the README list the new options.

### Approach

Store the limit in seconds. Measure pending time from the existing state
events (`Store.state_durations`), so time in `PSUSP` does not count and time
accumulates correctly across stop/resume. Check in the scheduler tick after
dispatch. Using `submit_time + limit` would be simpler but wrongly counts
suspended time after `bstop`/`bresume`.

The job field uses `None` for "not set", `0` for "explicitly none", and a
positive number of seconds otherwise. This distinguishes `-ptln` from
inheriting a queue limit without a separate boolean column.

### Implementation notes

- `models.Job.pending_limit_s: int | None = None`;
  `config.QueueConfig.pend_time_limit_s: int | None = None`.
- Share `[hour:]minute` parsing as `config.parse_minutes`; `bsub` wraps it in
  its existing runtime-limit error style, and `lsb.queues` parsing uses it
  for `PEND_TIME_LIMIT`.
- `bsub`: value option, `BsubOptions` field, daemon submit argument.
- `bmod`: `-ptl` value option and `-ptln` flag; daemon field map and store
  `MODIFIABLE`.
- `Daemon.check_pending_limits(now)` called from the scheduler loop;
  effective-limit helper (job over queue).
- `output._completion` reports an `EXIT` job with a reason but no exit code or
  signal as killed with that reason.
- README: `bsub`, `bmod`, queue keys, and a short pending-limit paragraph.
- Tests: parsing (`1`, `1:30`, `90`, invalid, `0`), help text, queue config,
  bmod set/clear, expiry via a seeded blocked job (so it stays `PEND`),
  queue-level inheritance, `bjobs -o` and long formats.

## Verification

- Run the full test suite plus the new tests.
- Re-run #7's acceptance cases and close it with a pointer to `61dba72`.
- Comment on #8 and #9 with the implementing commit.

## Non-goals

- `-eptl`, eligible pending limits, or RTM-style notifications.
- Mail delivery of output that could not be written.
- New `bjobs -o` pending-limit fields or `bqueues` display of the limit.
- Changing the existing hidden-path namespace semantics.
