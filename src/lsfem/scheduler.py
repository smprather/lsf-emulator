"""Pure scheduling decisions: capacity accounting, order and admission.

Nothing here touches the clock, the store or the filesystem; the daemon feeds
it snapshots of jobs and configuration and acts on the result.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from .config import HostConfig, QueueConfig
from .models import RUN, SSUSP, USUSP, Job

# A job in any of these states still holds its slots and memory: LSF keeps a
# suspended job's resources until it finishes or is killed.
_OCCUPYING = frozenset((RUN, USUSP, SSUSP))


@dataclass(frozen=True)
class Capacity:
    """What is left on a host for new jobs.

    ``jobs_by_queue`` and ``jobs_by_user`` are running job counts for
    ``QJOB_LIMIT``/``UJOB_LIMIT``, and ``elements_by_array`` counts running
    array elements for ``%M``. They are job counts, not slot totals.
    """

    free_slots: int
    free_memory_mb: int
    jobs_by_queue: dict[str, int]
    jobs_by_user: dict[str, int]
    elements_by_array: dict[int, int]


def capacity(host: HostConfig, running: list[Job]) -> Capacity:
    """The resources and job counts ``running`` leaves on ``host``.

    Jobs in RUN, USUSP or SSUSP hold their slots and memory; anything else in
    the list (for example a PEND job) is ignored.
    """
    active = [job for job in running if job.status in _OCCUPYING]
    jobs_by_queue: dict[str, int] = {}
    jobs_by_user: dict[str, int] = {}
    elements_by_array: dict[int, int] = {}
    for job in active:
        jobs_by_queue[job.queue] = jobs_by_queue.get(job.queue, 0) + 1
        jobs_by_user[job.user] = jobs_by_user.get(job.user, 0) + 1
        if job.array_id is not None:
            elements_by_array[job.array_id] = elements_by_array.get(job.array_id, 0) + 1
    return Capacity(
        free_slots=host.slots - sum(job.slots for job in active),
        free_memory_mb=host.memory_mb - sum(job.mem_request_mb for job in active),
        jobs_by_queue=jobs_by_queue,
        jobs_by_user=jobs_by_user,
        elements_by_array=elements_by_array,
    )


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
) -> str:
    """Why ``job`` cannot start now, or ``""`` when it can dispatch.

    ``array_max_running`` maps array ids to their ``%M`` cap. A job does not
    carry its array's cap, so the daemon reads it from the store and passes it
    in; arrays absent from the mapping are uncapped.
    """
    if job.slots > cap.free_slots:
        return "Not enough job slots"
    if job.mem_request_mb > cap.free_memory_mb:
        return "Not enough memory"
    queue = queues.get(job.queue)
    if queue is not None and queue.qjob_limit is not None:
        if cap.jobs_by_queue.get(job.queue, 0) >= queue.qjob_limit:
            return "Queue job limit reached"
    if queue is not None and queue.ujob_limit is not None:
        if cap.jobs_by_user.get(job.user, 0) >= queue.ujob_limit:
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
) -> list[Job]:
    """The jobs to start now, in dispatch order.

    Walks :func:`dispatch_order`, skips jobs that do not fit, and reserves each
    chosen job's slots, memory and job counts before considering the next one.
    """
    free_slots = cap.free_slots
    free_memory_mb = cap.free_memory_mb
    jobs_by_queue = dict(cap.jobs_by_queue)
    jobs_by_user = dict(cap.jobs_by_user)
    elements_by_array = dict(cap.elements_by_array)
    chosen: list[Job] = []
    for job in dispatch_order(pending, queues):
        current = Capacity(
            free_slots=free_slots,
            free_memory_mb=free_memory_mb,
            jobs_by_queue=jobs_by_queue,
            jobs_by_user=jobs_by_user,
            elements_by_array=elements_by_array,
        )
        if pending_reason(job, current, queues, array_max_running=array_max_running):
            continue
        chosen.append(job)
        free_slots -= job.slots
        free_memory_mb -= job.mem_request_mb
        jobs_by_queue[job.queue] = jobs_by_queue.get(job.queue, 0) + 1
        jobs_by_user[job.user] = jobs_by_user.get(job.user, 0) + 1
        if job.array_id is not None:
            elements_by_array[job.array_id] = elements_by_array.get(job.array_id, 0) + 1
    return chosen
