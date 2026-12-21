"""Pure scheduling decisions: capacity accounting, order and admission.

Nothing here touches the clock, the store or the filesystem; the daemon feeds
it snapshots of jobs and configuration and acts on the result.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace

from .config import HostConfig, QueueConfig
from .errors import LsfError
from .models import DONE, FINISHED, RUN, SSUSP, USUSP, Job
from .resources import selection

# A job in any of these states still holds its slots and memory: LSF keeps a
# suspended job's resources until it finishes or is killed.
_OCCUPYING = frozenset((RUN, USUSP, SSUSP))


def effective_pending_limit(job: Job, queue: QueueConfig | None) -> int | None:
    """The job's pending limit, inheriting the queue's when not set.

    A job value of ``0`` explicitly means no limit and overrides the queue.
    """
    if job.pending_limit_s is not None:
        return job.pending_limit_s or None
    return queue.pend_time_limit_s if queue is not None else None


@dataclass(frozen=True)
class Capacity:
    """What is left on a host for new jobs.

    Queue and queue/user slot counts and array element counts are shared
    across all hosts. Free slots and memory belong to the individual host.
    """

    free_slots: int
    free_memory_mb: int
    slots_by_queue: dict[str, int]
    slots_by_queue_user: dict[tuple[str, str], int]
    elements_by_array: dict[int, int]


def capacity(host: HostConfig, running: list[Job]) -> Capacity:
    """Account for the running and suspended jobs on this host and cluster."""
    active = [job for job in running if job.status in _OCCUPYING]
    local_jobs = [job for job in active if job.exec_host in (None, host.name)]
    slots_by_queue: dict[str, int] = {}
    slots_by_queue_user: dict[tuple[str, str], int] = {}
    elements_by_array: dict[int, int] = {}
    for job in active:
        _reserve(job, slots_by_queue, slots_by_queue_user, elements_by_array)
    return Capacity(
        free_slots=host.slots - sum(job.slots for job in local_jobs),
        free_memory_mb=host.memory_mb - sum(job.mem_request_mb for job in local_jobs),
        slots_by_queue=slots_by_queue,
        slots_by_queue_user=slots_by_queue_user,
        elements_by_array=elements_by_array,
    )


def _reserve(
    job: Job, slots_by_queue: dict[str, int], slots_by_queue_user: dict[tuple[str, str], int],
    elements_by_array: dict[int, int],
) -> None:
    key = (job.queue, job.user)
    slots_by_queue[job.queue] = slots_by_queue.get(job.queue, 0) + job.slots
    slots_by_queue_user[key] = slots_by_queue_user.get(key, 0) + job.slots
    if job.array_id is not None:
        elements_by_array[job.array_id] = elements_by_array.get(job.array_id, 0) + 1


def dispatch_order(pending: list[Job], queues: dict[str, QueueConfig]) -> list[Job]:
    """``pending`` sorted most deserving first.

    Queue priority descending, then job priority descending, then submit time,
    id and index ascending. Jobs in an unconfigured queue sort as priority 0.
    """

    def key(job: Job) -> tuple[int, int, float, int, int]:
        queue = queues.get(job.queue)
        return (
            -(queue.priority if queue is not None else 0),
            -job.priority,
            job.submit_time,
            job.id,
            job.index,
        )

    return sorted(pending, key=key)


def pending_reason(
    job: Job,
    cap: Capacity,
    queues: dict[str, QueueConfig],
    *,
    array_max_running: Mapping[int, int] | None = None,
    jobs_by_id: Mapping[int, list[Job]] | None = None,
) -> str:
    """Why ``job`` cannot start now, or ``""`` when it can dispatch.

    ``array_max_running`` maps array ids to their ``%M`` cap. A job does not
    carry its array's cap, so the daemon reads it from the store and passes it
    in; arrays absent from the mapping are uncapped. ``jobs_by_id`` groups
    every known job by submission id so ``-w`` dependency expressions can be
    evaluated; a job with dependencies and no map is never held back here,
    because only the daemon owns the full picture.
    """
    if job.dependencies and jobs_by_id is not None:
        if not dependencies_satisfied(job.dependencies, jobs_by_id):
            return "Dependency condition not satisfied"
    if job.slots > cap.free_slots:
        return "Not enough job slots"
    if job.mem_request_mb > cap.free_memory_mb:
        return "Not enough memory"
    queue = queues.get(job.queue)
    if queue is not None and queue.qjob_limit is not None:
        if cap.slots_by_queue.get(job.queue, 0) + job.slots > queue.qjob_limit:
            return "Queue job limit reached"
    if queue is not None and queue.ujob_limit is not None:
        if cap.slots_by_queue_user.get((job.queue, job.user), 0) + job.slots > queue.ujob_limit:
            return "User job limit reached"
    if job.array_id is not None and array_max_running is not None:
        limit = array_max_running.get(job.array_id, 0)
        if limit and cap.elements_by_array.get(job.array_id, 0) >= limit:
            return "Max job array elements reached"
    return ""


def choose(
    pending: list[Job],
    cap: Capacity,
    queues: dict[str, QueueConfig],
    *,
    array_max_running: Mapping[int, int] | None = None,
    jobs_by_id: Mapping[int, list[Job]] | None = None,
) -> list[Job]:
    """The jobs to start now on one host, in dispatch order."""
    planned, _ = _plan(
        pending, {None: cap}, queues,
        array_max_running=array_max_running, jobs_by_id=jobs_by_id,
    )
    return [job for job, _ in planned]


def placements(
    pending: list[Job], hosts: tuple[HostConfig, ...], running: list[Job],
    queues: dict[str, QueueConfig], *, array_max_running: Mapping[int, int],
    jobs_by_id: Mapping[int, list[Job]],
) -> tuple[list[tuple[Job, HostConfig]], list[tuple[Job, str]]]:
    """Choose execution hosts in configured order and explain pending jobs."""
    planned, waiting = _plan(
        pending, {host: capacity(host, running) for host in hosts}, queues,
        array_max_running=array_max_running, jobs_by_id=jobs_by_id,
    )
    return [(job, host) for job, host in planned if host is not None], waiting


def _plan(
    pending: list[Job], capacities: dict[HostConfig | None, Capacity],
    queues: dict[str, QueueConfig], *, array_max_running: Mapping[int, int] | None,
    jobs_by_id: Mapping[int, list[Job]] | None,
) -> tuple[list[tuple[Job, HostConfig | None]], list[tuple[Job, str]]]:
    first = next(iter(capacities.values()))
    slots_by_queue = dict(first.slots_by_queue)
    slots_by_queue_user = dict(first.slots_by_queue_user)
    elements_by_array = dict(first.elements_by_array)
    capacities = {
        host: replace(cap, slots_by_queue=slots_by_queue,
                      slots_by_queue_user=slots_by_queue_user, elements_by_array=elements_by_array)
        for host, cap in capacities.items()
    }
    restrict_hosts = any(host and host.emulated for host in capacities)
    planned = []
    waiting = []
    for job in dispatch_order(pending, queues):
        queue = queues.get(job.queue)
        queue_hosts = queue.hosts if queue is not None else ()
        requirements = selection(job.resource_requirement)
        reason = "Job's resource requirements not satisfied"
        for host, cap in capacities.items():
            if host is not None:
                if restrict_hosts:
                    allowed = (
                        host.emulated if not queue_hosts or "all" in queue_hosts
                        else host.name in queue_hosts
                    )
                    if not allowed:
                        continue
                if not requirements.matches(host):
                    continue
            reason = pending_reason(
                job, cap, queues, array_max_running=array_max_running, jobs_by_id=jobs_by_id,
            )
            if not reason:
                planned.append((job, host))
                capacities[host] = replace(
                    cap, free_slots=cap.free_slots - job.slots,
                    free_memory_mb=cap.free_memory_mb - job.mem_request_mb,
                )
                _reserve(job, slots_by_queue, slots_by_queue_user, elements_by_array)
                break
        else:
            waiting.append((job, reason))
    return planned, waiting


# -- Dependency expressions (bsub -w) -------------------------------------
#
# Grammar: expr := or_expr; or := and ("||" and)*; and := unary ("&&" unary)*;
# unary := "!" unary | "(" expr ")" | condition;
# condition := ("done" | "ended" | "exit") "(" jobspec ("," integer)? ")".
# A jobspec is a numeric job id, optionally with an array index spec such as
# ``123[2]`` or ``123[1-3]``. A condition holds when it holds for every
# matched element; ``done`` means exit code 0, ``ended`` means finished either
# way, and ``exit(id, N)`` means finished with exit code N.

_TOKEN_RE = re.compile(
    r"\s*(?:(?P<op>\|\||&&|[!(),])|(?P<name>[A-Za-z_]+)"
    r"|(?P<spec>\d+(?:\[[0-9,\-]+\])?)|(?P<int>\d+))"
)
_CONDITIONS = ("done", "ended", "exit")


class _DependencyParser:
    """Recursive-descent parser/evaluator for one dependency expression."""

    def __init__(self, expr: str, jobs_by_id: Mapping[int, list[Job]] | None):
        self._expr = expr
        self._jobs_by_id = jobs_by_id
        self._tokens = self._tokenize(expr)
        self._pos = 0
        self.selectors: list[tuple[int, int | None]] = []

    @staticmethod
    def _tokenize(expr: str) -> list[tuple[str, str]]:
        tokens: list[tuple[str, str]] = []
        pos = 0
        while pos < len(expr):
            if expr[pos].isspace():
                pos += 1
                continue
            match = _TOKEN_RE.match(expr, pos)
            if match is None:
                raise LsfError(f"Invalid dependency <{expr}>.")
            kind = match.lastgroup or ""
            tokens.append((kind, match.group(kind)))
            pos = match.end()
        tokens.append(("end", ""))
        return tokens

    def parse(self) -> bool:
        """Evaluate the whole expression, recording every jobspec seen."""
        satisfied = self._parse_or()
        if self._peek()[0] != "end":
            raise LsfError(f"Invalid dependency <{self._expr}>.")
        return satisfied

    def _peek(self) -> tuple[str, str]:
        return self._tokens[self._pos]

    def _next(self) -> tuple[str, str]:
        token = self._tokens[self._pos]
        self._pos += 1
        return token

    def _expect_op(self, text: str) -> None:
        if self._next() != ("op", text):
            raise LsfError(f"Invalid dependency <{self._expr}>.")

    def _parse_or(self) -> bool:
        satisfied = self._parse_and()
        while self._peek() == ("op", "||"):
            self._next()
            satisfied = self._parse_and() or satisfied
        return satisfied

    def _parse_and(self) -> bool:
        satisfied = self._parse_unary()
        while self._peek() == ("op", "&&"):
            self._next()
            satisfied = self._parse_unary() and satisfied
        return satisfied

    def _parse_unary(self) -> bool:
        if self._peek() == ("op", "!"):
            self._next()
            return not self._parse_unary()
        if self._peek() == ("op", "("):
            self._next()
            satisfied = self._parse_or()
            self._expect_op(")")
            return satisfied
        return self._parse_condition()

    def _parse_condition(self) -> bool:
        kind, name = self._next()
        name = name.lower()
        if kind != "name" or name not in _CONDITIONS:
            raise LsfError(f"Invalid dependency <{self._expr}>.")
        self._expect_op("(")
        spec_kind, spec = self._next()
        if spec_kind != "spec":
            raise LsfError(f"Invalid dependency <{self._expr}>.")
        selectors = _expand_spec(spec, self._expr)
        self.selectors.extend(selectors)
        exit_code: int | None = None
        if self._peek() == ("op", ","):
            self._next()
            int_kind, int_text = self._next()
            # A bare number tokenizes as a jobspec, so both kinds are integers
            # here as long as it carries no array bracket.
            if int_kind not in ("int", "spec") or "[" in int_text:
                raise LsfError(f"Invalid dependency <{self._expr}>.")
            exit_code = int(int_text)
        self._expect_op(")")
        if name == "exit" and exit_code is None:
            raise LsfError(f"Invalid dependency <{self._expr}>.")
        if name != "exit" and exit_code is not None:
            raise LsfError(f"Invalid dependency <{self._expr}>.")
        return self._evaluate(name, selectors, exit_code)

    def _evaluate(
        self,
        name: str,
        selectors: list[tuple[int, int | None]],
        exit_code: int | None,
    ) -> bool:
        if self._jobs_by_id is None:
            return True
        matched: list[Job] = []
        for job_id, index in selectors:
            elements = self._jobs_by_id.get(job_id, [])
            if index is None:
                matched.extend(elements)
            else:
                matched.extend(j for j in elements if j.index == index)
        if not matched:
            return False
        if name == "done":
            return all(job.status == DONE for job in matched)
        if name == "ended":
            return all(job.status in FINISHED for job in matched)
        return all(
            job.status in FINISHED and job.exit_code == exit_code for job in matched
        )


def _expand_spec(spec: str, expr: str) -> list[tuple[int, int | None]]:
    """``123``, ``123[2]`` and ``123[1-3,5]`` as job selectors."""
    try:
        if "[" not in spec:
            return [(int(spec), None)]
        id_text, _, rest = spec.partition("[")
        job_id = int(id_text)
        selectors: list[tuple[int, int | None]] = []
        for part in rest[:-1].split(","):
            if "-" in part:
                start_text, _, end_text = part.partition("-")
                start, end = int(start_text), int(end_text)
                if end < start:
                    raise ValueError(spec)
                selectors.extend((job_id, i) for i in range(start, end + 1))
            else:
                selectors.append((job_id, int(part)))
        return selectors
    except ValueError:
        raise LsfError(f"Invalid dependency <{expr}>.") from None


def dependencies_satisfied(
    expr: str, jobs_by_id: Mapping[int, list[Job]]
) -> bool:
    """Whether a ``-w`` expression currently holds; bad syntax never holds."""
    try:
        return _DependencyParser(expr, jobs_by_id).parse()
    except LsfError:
        return False


def dependency_selectors(expr: str) -> list[tuple[int, int | None]]:
    """Every jobspec an expression mentions, validating its syntax."""
    parser = _DependencyParser(expr, None)
    parser.parse()
    return parser.selectors
