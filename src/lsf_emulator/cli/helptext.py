"""Help text for every LSF-like command, in IBM's synopsis style.

Each text lists only the options the emulator actually supports. Real LSF
also accepts ``-h[elp] [all] [description] [category ...]`` queries and `-V`
on most commands; the emulator answers the help forms with this subset and
supports `-V` where the command's parser does.
"""

#: Options that consume the following token, per command. The help scanner
#: uses this to skip option values while looking for a help request.
HELP_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "bsub": frozenset(
        {"-J", "-q", "-n", "-R", "-M", "-W", "-ptl", "-w", "-o", "-oo", "-e", "-eo",
         "-i", "-cwd", "-outdir", "-P", "-sp"}
    ),
    "bjobs": frozenset({"-u", "-J", "-o"}),
    "bhist": frozenset({"-u"}),
    "bkill": frozenset({"-s", "-J", "-q", "-u"}),
    "bstop": frozenset({"-J", "-q", "-u"}),
    "bresume": frozenset({"-J", "-q", "-u"}),
    "bwait": frozenset({"-J", "-u"}),
    "bpeek": frozenset({"-J", "-u"}),
    "bmod": frozenset(
        {"-J", "-q", "-n", "-R", "-M", "-W", "-ptl", "-w", "-o", "-oo", "-e", "-eo",
         "-i", "-P", "-sp"}
    ),
    "bacct": frozenset({"-J", "-u"}),
}

#: Commands whose first positional token starts a job command, so a help
#: token after it belongs to the job, not to the command itself.
HELP_STOP_AT_POSITIONAL = frozenset({"bsub"})

COMMAND_HELP: dict[str, str] = {
    "bsub": """\
usage: bsub [options] command [arguments]
       bsub [options] < job_script
       bsub -h[elp]

Submit a job to the LSF emulator. Options may also come from #BSUB
directives in a job script read from standard input.

  -J name[indices][%max]  Job name; [1-5], [1-10:2] and [1,3,5] make an
                          array, %max caps concurrently running elements
  -q queue                Queue (default: the configured default queue)
  -n slots                Number of CPU slots requested (default 1)
  -R "select[...] rusage[mem=N] span[hosts=1]"
                         Host selection, memory request and single-host span
  -M limit                Hard memory limit (enforced with ulimit -v)
  -W [hour:]minute        Runtime limit
  -ptl [hour:]minute      Pending time limit; a job still PEND at the limit
                          is terminated
  -w expression           Dependency: done(id), ended(id) or exit(id,N),
                          combined with &&, ||, ! and parentheses
  -o file                 Standard output file, append (%J, %I, %P, %U, %G)
  -oo file                Standard output file, overwrite; without -e/-eo,
                          standard error goes here too
  -e file                 Standard error file, append
  -eo file                Standard error file, overwrite
  -i file                 Standard input file
  -cwd dir                Working directory for the job
  -outdir dir             Output/error files named %J.%I.out and %J.%I.err
  -P project              Project name (default "default")
  -sp priority            User job priority (default 0)
  -K                      Wait for the job and exit with its exit status
  --                      End of options; the rest is the job command
""",
    "bjobs": """\
usage: bjobs [options] [job_ID ...]
       bjobs -h[elp]
       bjobs -V

Display jobs. With no job_ID, pending, running and suspended jobs of the
current user are shown.

  job_ID[indices]         Job or array element selectors, e.g. 123[1-3]
  -l                      Long format, with pending reasons
  -o "field ..."          Custom fields, space or comma separated:
                          JOBID USER JOB_NAME STAT QUEUE FROM_HOST
                          EXEC_HOST PROJECT SUBMIT_TIME START_TIME
                          END_TIME EXIT_CODE SLOTS MEM_REQ_MB COMMAND
                          PEND_REASON COMBINED_RESREQ
  -noheader               Omit column headings in default, -w and -o output
  -json                   JSON envelope (COMMAND/JOBS/RECORDS); with -o,
                          the -o fields become the record keys
  -a                      All users (also -u all)
  -u user                 Jobs of this user
  -J name                 Jobs with this name
  -p                      Pending jobs only
  -r                      Running jobs only
  -d                      Done jobs only
  -w                      Wide output
  -V                      Version
""",
    "bhist": """\
usage: bhist [options] [job_ID ...]
       bhist -h[elp]
       bhist -V

Show how long each job spent in each state. With no job_ID, the window
is LSB_BHIST_HOURS hours (default one week) of the current user's jobs.

  job_ID[indices]         Job or array element selectors
  -l                      Long format: every recorded state transition
  -a                      All users (also -u all)
  -u user                 Jobs of this user
  -V                      Version
""",
    "bkill": """\
usage: bkill [options] job_ID ...
       bkill -h[elp]

Terminate jobs or send them a signal. Job ID 0 selects all of the
caller's jobs. A bare bkill with no selector does nothing.

  job_ID[indices]         Job or array element selectors
  -J name                 Jobs with this name
  -q queue                Jobs in this queue
  -u user                 Jobs of this user (all = every user)
  -p                      Pending jobs only
  -r                      Running jobs only
  -s signal               Signal to send (name or number, default TERM;
                          STOP suspends, CONT resumes)
""",
    "bstop": """\
usage: bstop [options] job_ID ...
       bstop -h[elp]

Suspend jobs: pending jobs become PSUSP, running jobs become USUSP.

  job_ID[indices]         Job or array element selectors
  -J name                 Jobs with this name
  -q queue                Jobs in this queue
  -u user                 Jobs of this user (all = every user)
""",
    "bresume": """\
usage: bresume [options] job_ID ...
       bresume -h[elp]

Resume suspended jobs: PSUSP returns to PEND, USUSP continues running.

  job_ID[indices]         Job or array element selectors
  -J name                 Jobs with this name
  -q queue                Jobs in this queue
  -u user                 Jobs of this user (all = every user)
""",
    "bwait": """\
usage: bwait [options] [job_ID ...]
       bwait -h[elp]

Wait until the selected jobs finish. The exit status is the first failing
job's exit status (126 if it never ran, 128+signal if killed).

  job_ID[indices]         Job or array element selectors
  -J name                 Jobs with this name
  -u user                 Jobs of this user (all = every user)
  -a                      All users
""",
    "bpeek": """\
usage: bpeek [options] job_ID ...
       bpeek -h[elp]

Print each job's standard output, then its standard error, as produced
so far (works for running and finished jobs).

  job_ID[indices]         Job or array element selectors
  -J name                 Jobs with this name
  -u user                 Jobs of this user (all = every user)
""",
    "bmod": """\
usage: bmod [options] job_ID ...
       bmod -h[elp]

Modify pending jobs. Running and finished jobs are reported as not
modified. All options are optional, but at least one change is required.

  job_ID[indices]         Job or array element selectors
  -J name                 New job name
  -q queue                New queue
  -n slots                New slot request
  -R "rusage[mem=N]"      New memory request
  -M limit                New hard memory limit
  -W [hour:]minute        New runtime limit (0 clears it)
  -ptl [hour:]minute      New pending time limit (0 disables it)
  -ptln                   Clear the job limit (inherit the queue's)
  -w expression           New dependency expression (empty clears it)
  -o file                 New standard output file, append
  -oo file                New standard output file, overwrite
  -e file                 New standard error file, append
  -eo file                New standard error file, overwrite
  -i file                 New standard input file
  -P project              New project name
  -sp priority            New user job priority
""",
    "bacct": """\
usage: bacct [options] [job_ID ...]
       bacct -h[elp]
       bacct -V

Display accounting data for finished jobs. With no job_ID, jobs finished
within LSB_BHIST_HOURS hours (default one week) of the current user are
shown.

  job_ID[indices]         Job or array element selectors
  -l                      Long format, with exit status and usage detail
  -a                      All users (also -u all)
  -u user                 Jobs of this user
  -J name                 Jobs with this name
  -V                      Version
""",
    "bqueues": """\
usage: bqueues [options] [queue_name ...]
       bqueues -h[elp]
       bqueues -V

Display queues and their job counts. With no queue_name, all queues are
shown.

  queue_name              Queues to display
  -l                      Long format, with limits and descriptions
  -w                      Wide output
  -V                      Version
""",
    "bhosts": """\
usage: bhosts [options] [host_name ...]
       bhosts -h[elp]
       bhosts -V

Display hosts and their job counts. With no host_name, all hosts are
shown.

  host_name               Hosts to display
  -l                      Long format, with load indices
  -w                      Wide output
  -V                      Version
""",
    "lsload": """\
usage: lsload [options] [host_name ...]
       lsload -h[elp]
       lsload -V

Display load information for hosts. With no host_name, all hosts are
shown. Load values are read from the local machine.

  host_name               Hosts to display
  -l                      Long format
  -w                      Wide output
  -a                      All hosts, including unavailable ones
  -V                      Version
""",
    "lshosts": """\
usage: lshosts [options] [host_name ...]
       lshosts -h[elp]
       lshosts -V

Display static host information. With no host_name, all hosts are shown.

  host_name               Hosts to display
  -l                      Long format
  -w                      Wide output
  -V                      Version
""",
    "busers": """\
usage: busers [options] [user_name ... | all]
       busers -h[elp]
       busers -V

Display per-user job counts. With no user_name, the current user is
shown; "all" shows every user seen in any job plus the current user.

  user_name               Users to display
  -l                      Long format
  -w                      Wide output
  -V                      Version
""",
    "bparams": """\
usage: bparams [options]
       bparams -h[elp]
       bparams -V

Display cluster parameters from lsb.params, with effective defaults
filled in.

  -a                      All parameters, as name/value pairs
  -l                      Long format with descriptions
  -V                      Version
""",
    "lsid": """\
usage: lsid [options]
       lsid -h[elp]
       lsid -V

Display the emulator version, cluster name and master host.

  -V                      Version
""",
}
