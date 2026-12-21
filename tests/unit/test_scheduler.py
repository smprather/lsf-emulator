"""Unit tests for the pure scheduler."""

from lsf_emulator.config import HostConfig, QueueConfig
from lsf_emulator.models import PEND, RUN, Job
from lsf_emulator.scheduler import (
    Capacity,
    capacity,
    choose,
    dispatch_order,
    effective_pending_limit,
    pending_reason,
)


def make_job(**overrides):
    values = dict(
        id=1,
        index=0,
        array_id=None,
        name="job",
        user="me",
        queue="normal",
        project="default",
        status=PEND,
        submit_time=0.0,
        start_time=None,
        end_time=None,
        exit_code=None,
        term_signal=None,
        slots=1,
        mem_request_mb=0,
        mem_limit_mb=None,
        runtime_limit_s=None,
        command="true",
        cwd="/tmp",
        stdin_path=None,
        stdout_path=None,
        stderr_path=None,
        output_spool="",
        error_spool="",
        pgid=None,
        exec_host=None,
        priority=0,
        reason="",
    )
    values.update(overrides)
    return Job(**values)


def run_job(**overrides):
    overrides.setdefault("status", RUN)
    return make_job(**overrides)


QUEUES = {"normal": QueueConfig(name="normal")}


def test_capacity_subtracts_running_jobs():
    host = HostConfig("h", slots=4, memory_mb=1000)
    cap = capacity(host, [run_job(slots=2, mem_request_mb=300)])
    assert cap.free_slots == 2
    assert cap.free_memory_mb == 700
    assert cap.slots_by_queue == {"normal": 2}
    assert cap.slots_by_queue_user == {("normal", "me"): 2}
    assert cap.elements_by_array == {}


def test_capacity_ignores_pending_jobs():
    host = HostConfig("h", slots=4, memory_mb=1000)
    cap = capacity(host, [make_job(slots=3, mem_request_mb=500)])
    assert cap.free_slots == 4
    assert cap.free_memory_mb == 1000
    assert cap.slots_by_queue == {}


def test_capacity_counts_array_elements():
    host = HostConfig("h", slots=8, memory_mb=1000)
    running = [
        run_job(id=1, index=1, array_id=1),
        run_job(id=1, index=2, array_id=1),
        run_job(id=2),
    ]
    cap = capacity(host, running)
    assert cap.elements_by_array == {1: 2}
    assert cap.slots_by_queue == {"normal": 3}


def test_dispatch_order_prefers_higher_priority_queue():
    queues = {
        "low": QueueConfig(name="low", priority=10),
        "high": QueueConfig(name="high", priority=50),
    }
    low = make_job(id=1, queue="low", submit_time=0.0)
    high = make_job(id=2, queue="high", submit_time=10.0)
    assert dispatch_order([low, high], queues) == [high, low]


def test_dispatch_order_prefers_higher_job_priority_within_queue():
    normal = make_job(id=1, priority=0, submit_time=0.0)
    boosted = make_job(id=2, priority=10, submit_time=5.0)
    assert dispatch_order([normal, boosted], QUEUES) == [boosted, normal]


def test_dispatch_order_prefers_earlier_submission_at_equal_priority():
    later = make_job(id=1, submit_time=10.0)
    earlier = make_job(id=2, submit_time=5.0)
    assert dispatch_order([later, earlier], QUEUES) == [earlier, later]


def test_dispatch_order_breaks_ties_by_id_then_index():
    second = make_job(id=2)
    first_later_element = make_job(id=1, index=3, array_id=1)
    first = make_job(id=1, index=1, array_id=1)
    ordered = dispatch_order([second, first_later_element, first], QUEUES)
    assert ordered == [first, first_later_element, second]


def test_choose_skips_job_that_does_not_fit_and_takes_later_one():
    host = HostConfig("h", slots=2, memory_mb=1000)
    big = make_job(id=1, slots=3, submit_time=0.0)
    small = make_job(id=2, slots=2, submit_time=1.0)
    cap = capacity(host, [])
    assert pending_reason(big, cap, QUEUES) == "Not enough job slots"
    assert choose([big, small], cap, QUEUES) == [small]


def test_queue_job_limit_blocks_when_reached():
    cap = capacity(HostConfig("h", slots=4, memory_mb=1000), [run_job()])
    queues = {"normal": QueueConfig(name="normal", qjob_limit=1)}
    assert pending_reason(make_job(), cap, queues) == "Queue job limit reached"


def test_user_job_limit_blocks_when_reached():
    cap = capacity(HostConfig("h", slots=4, memory_mb=1000), [run_job()])
    queues = {"normal": QueueConfig(name="normal", ujob_limit=1)}
    assert pending_reason(make_job(), cap, queues) == "User job limit reached"


def test_array_element_limit_blocks_when_reached():
    host = HostConfig("h", slots=8, memory_mb=1000)
    running = [run_job(id=1, index=1, array_id=1), run_job(id=1, index=2, array_id=1)]
    job = make_job(id=1, index=3, array_id=1)
    reason = pending_reason(job, capacity(host, running), QUEUES, array_max_running={1: 2})
    assert reason == "Max job array elements reached"


def test_array_element_dispatches_below_limit():
    host = HostConfig("h", slots=8, memory_mb=1000)
    running = [run_job(id=1, index=1, array_id=1)]
    job = make_job(id=1, index=2, array_id=1)
    assert pending_reason(job, capacity(host, running), QUEUES, array_max_running={1: 2}) == ""


def test_memory_request_over_free_memory():
    cap = Capacity(
        free_slots=10,
        free_memory_mb=512,
        slots_by_queue={},
        slots_by_queue_user={},
        elements_by_array={},
    )
    assert pending_reason(make_job(mem_request_mb=1024), cap, QUEUES) == "Not enough memory"


def test_choose_reserves_resources_for_dispatched_jobs():
    host = HostConfig("h", slots=4, memory_mb=1000)
    first = make_job(id=1, slots=3, submit_time=0.0)
    second = make_job(id=2, slots=2, submit_time=1.0)
    assert choose([first, second], capacity(host, []), QUEUES) == [first]


def test_queue_cap_checks_the_proposed_slots():
    cap = capacity(HostConfig("h", slots=8, memory_mb=1000), [run_job(slots=2)])
    queues = {"normal": QueueConfig(name="normal", qjob_limit=3)}
    assert pending_reason(make_job(slots=2), cap, queues) == "Queue job limit reached"


def test_user_slot_cap_counts_only_usage_in_the_selected_queue():
    running = [run_job(queue="other", slots=3), run_job(queue="normal", slots=1)]
    cap = capacity(HostConfig("h", slots=8, memory_mb=1000), running)
    queues = {"normal": QueueConfig(name="normal", ujob_limit=2)}
    assert pending_reason(make_job(), cap, queues) == ""
    assert pending_reason(make_job(slots=2), cap, queues) == "User job limit reached"


def test_effective_pending_limit_prefers_the_job_then_the_queue():
    queue = QueueConfig(name="normal", pend_time_limit_s=600)
    assert effective_pending_limit(make_job(pending_limit_s=120), queue) == 120
    assert effective_pending_limit(make_job(pending_limit_s=0), queue) is None
    assert effective_pending_limit(make_job(), queue) == 600
    assert effective_pending_limit(make_job(), None) is None
