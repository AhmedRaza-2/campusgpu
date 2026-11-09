import random
from datetime import datetime, timedelta, timezone

import pytest

from app.scheduler_core import (GpuView, NodeView, QueueItem, Request, commit, find_placement,
                                max_price_rate, order_queue)

T0 = datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc)


def H(h):
    return timedelta(hours=h)


def node(nid, gpus, *, name=None, online=True, isolated=False, rate=30, mem=24, model="RTX 3090"):
    return NodeView(nid, name or f"n{nid}", [GpuView(nid * 100 + i, nid, i, model, mem * 1024) for i in range(gpus)],
                    online=online, isolated=isolated, rate=rate)


def req(gpus=1, hours=1, earliest=T0, **kw):
    return Request(gpus=gpus, duration=H(hours), earliest=earliest, now=T0, **kw)


def book(nodes, **kw):
    p = find_placement(nodes, req(**kw))
    assert p is not None
    commit(nodes, p)
    return p


def test_fills_free_gpus_then_waits_for_the_earliest_release():
    nodes = [node(1, 2)]
    a = book(nodes, hours=2)
    b = book(nodes, hours=1)
    assert a.start == b.start == T0 and set(a.gpu_ids) != set(b.gpu_ids)
    c = book(nodes, hours=1)
    assert c.start == T0 + H(1)  # GPU of `b` frees first


def test_exact_start_respects_bookings():
    nodes = [node(1, 1)]
    book(nodes, hours=2)
    assert find_placement(nodes, req(earliest=T0 + H(1), exact=True)) is None
    assert find_placement(nodes, req(earliest=T0 + H(2), exact=True)).start == T0 + H(2)
    # touching intervals do not overlap
    assert find_placement(nodes, req(hours=1, earliest=T0 - H(1), exact=True)).start == T0 - H(1)


def test_multi_gpu_never_splits_across_nodes():
    nodes = [node(1, 2), node(2, 2)]
    assert find_placement(nodes, req(gpus=3)) is None
    book(nodes, gpus=1, node_id=1)
    p = find_placement(nodes, req(gpus=2))
    assert p.node_id == 2 and len(set(p.gpu_ids)) == 2


def test_multi_gpu_waits_until_all_gpus_are_free():
    nodes = [node(1, 2)]
    book(nodes, gpus=1, hours=3)
    p = find_placement(nodes, req(gpus=2))
    assert p.start == T0 + H(3)


def test_offline_node_only_for_later_starts():
    nodes = [node(1, 1, online=False)]
    assert find_placement(nodes, req()) is None  # cannot start now
    later = find_placement(nodes, req(earliest=T0 + H(2), exact=True))
    assert later is not None  # a reservation for later may be kept (node may come back)


def test_walk_in_guard_avoids_gpus_used_by_local_users():
    nodes = [node(1, 2)]
    nodes[0].gpus[0].unmanaged_busy = True
    r = req(walk_in_guard=timedelta(minutes=5))
    assert find_placement(nodes, r).gpu_ids == [nodes[0].gpus[1].id]
    nodes[0].gpus[1].unmanaged_busy = True
    assert find_placement(nodes, r) is None
    # a reservation far in the future ignores the guard
    far = req(earliest=T0 + H(3), exact=True, walk_in_guard=timedelta(minutes=5))
    assert find_placement(nodes, far) is not None


def test_admin_maintenance_and_filters():
    n1, n2 = node(1, 1, mem=8, model="RTX 3060"), node(2, 1, mem=24, model="RTX 4090", isolated=True)
    assert find_placement([n1, n2], req(min_memory_mb=16 * 1024)).node_id == 2
    assert find_placement([n1, n2], req(model_substr="3060")).node_id == 1
    assert find_placement([n1, n2], req(need_isolation=True)).node_id == 2
    n2.admin_active = False
    assert find_placement([n1, n2], req(need_isolation=True)) is None
    assert find_placement([n1, n2], req(node_id=2)) is None


def test_unhealthy_gpu_is_skipped():
    n = node(1, 2)
    n.gpus[0].healthy = False
    assert find_placement([n], req()).gpu_ids == [n.gpus[1].id]
    assert find_placement([n], req(gpus=2)) is None


def test_least_loaded_spreads_and_pack_fills():
    for strategy, expected in (("least_loaded", 2), ("pack", 1)):
        nodes = [node(1, 4), node(2, 4)]
        book(nodes, gpus=3, node_id=1, hours=4)   # node 1 is busy (1 free GPU), node 2 empty
        p = find_placement(nodes, req(gpus=1), strategy)
        assert p.node_id == expected, strategy


def test_price_hold_uses_highest_eligible_rate():
    nodes = [node(1, 1, rate=20), node(2, 1, rate=80)]
    assert max_price_rate(nodes, req()) == 80
    assert max_price_rate(nodes, req(node_id=1)) == 20
    assert max_price_rate(nodes, req(gpus=3)) == 0


@pytest.mark.parametrize("strategy", ["least_loaded", "pack"])
def test_no_gpu_is_ever_double_booked(strategy):
    rnd = random.Random(7)
    nodes = [node(1, 2), node(2, 4), node(3, 1)]
    placed = []
    for _ in range(400):
        r = Request(gpus=rnd.choice([1, 1, 1, 2, 4]), duration=timedelta(minutes=15 * rnd.randint(1, 16)),
                    earliest=T0 + timedelta(minutes=15 * rnd.randint(0, 40)), exact=rnd.random() < 0.4, now=T0)
        p = find_placement(nodes, r, strategy)
        if p:
            commit(nodes, p)
            placed.append(p)
    assert len(placed) > 100
    per_gpu = {}
    for p in placed:
        for g in p.gpu_ids:
            per_gpu.setdefault(g, []).append((p.start, p.end))
    for g, intervals in per_gpu.items():
        intervals.sort()
        for (s1, e1), (s2, e2) in zip(intervals, intervals[1:]):
            assert e1 <= s2, f"GPU {g} double booked"
    for p in placed:  # one node per booking
        assert len({gid // 100 for gid in p.gpu_ids}) == 1


def test_queue_priority_and_aging():
    items = [QueueItem("ext", "external", T0), QueueItem("stu", "student", T0 + timedelta(minutes=30)),
             QueueItem("fac", "faculty", T0 + timedelta(minutes=30))]
    now = T0 + timedelta(minutes=31)
    # scores: ext 10+31=41, fac 30+1=31, stu 20+1=21  -> aging lets the long-waiting outsider go first
    assert [i.key for i in order_queue(items, now)] == ["ext", "fac", "stu"]
    assert [i.key for i in order_queue(items, now, "priority", aging_per_min=0)] == ["fac", "stu", "ext"]
    fifo = [i.key for i in order_queue(items, now, "fifo")]  # arrival order; stu/fac arrived together
    assert fifo[0] == "ext" and set(fifo[1:]) == {"stu", "fac"}
    fresh = [QueueItem("ext", "external", now), QueueItem("stu", "student", now), QueueItem("fac", "faculty", now)]
    assert [i.key for i in order_queue(fresh, now)] == ["fac", "stu", "ext"]
