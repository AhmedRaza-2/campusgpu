"""Pure scheduling logic: no database, no clock, no I/O.

Model
-----
* The unit of allocation is one GPU for a time interval [start, end).
* A request needs `gpus` GPUs, all on ONE node, for `duration`.
* A GPU is free for a candidate interval when no existing interval overlaps it.

Placement = "earliest start time at which enough GPUs of one node are free",
then a policy chooses between nodes:
    least_loaded  spread work: prefer the node with the lowest booked load (even wear / heat,
                  more free contiguous GPUs left on busy nodes' neighbours)
    pack          best fit: prefer the node that would be left with the fewest free GPUs, so
                  whole nodes stay free for large multi-GPU requests

The queue uses EASY backfilling with priorities and aging (see order_queue / DB glue in
scheduling.py): the head of the queue gets a "shadow" reservation so that smaller jobs may
jump ahead only if they do not delay it.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Iterable, Optional

Interval = tuple[datetime, datetime]

ROLE_PRIORITY = {"admin": 40, "faculty": 30, "student": 20, "external": 10}
LOAD_HORIZON = timedelta(hours=24)


@dataclass
class GpuView:
    id: int
    node_id: int
    index: int
    name: str
    memory_mb: int
    busy: list[Interval] = field(default_factory=list)
    healthy: bool = True
    unmanaged_busy: bool = False  # a local (walk-in) user is using it right now

    def is_free(self, start: datetime, end: datetime) -> bool:
        for s, e in self.busy:
            if s < end and start < e:
                return False
        return True

    def add_busy(self, start: datetime, end: datetime) -> None:
        self.busy.append((start, end))

    def busy_minutes(self, start: datetime, end: datetime) -> float:
        total = 0.0
        for s, e in self.busy:
            lo, hi = max(s, start), min(e, end)
            if hi > lo:
                total += (hi - lo).total_seconds() / 60.0
        return total

    def gap_after(self, end: datetime) -> float:
        later = [s for s, _ in self.busy if s >= end]
        return (min(later) - end).total_seconds() / 60.0 if later else 1e9


@dataclass
class NodeView:
    id: int
    name: str
    gpus: list[GpuView]
    online: bool = True          # heartbeat fresh
    admin_active: bool = True    # not in maintenance / disabled
    isolated: bool = False       # safe for outside users (docker)
    rate: int = 0                # credits per GPU-hour


@dataclass
class Request:
    gpus: int
    duration: timedelta
    earliest: datetime
    exact: bool = False                       # True: only `earliest` is acceptable
    min_memory_mb: int = 0
    model_substr: str = ""
    node_id: Optional[int] = None
    need_isolation: bool = False
    latest_start: Optional[datetime] = None   # ignore later starts (used to ask "can it start now?")
    now: Optional[datetime] = None            # reference time for the online / walk-in checks
    online_window: timedelta = timedelta(seconds=90)  # starts sooner than now+window need an online node
    walk_in_guard: timedelta = timedelta(0)   # starts sooner than now+guard avoid GPUs used by walk-ins


@dataclass
class Placement:
    node_id: int
    gpu_ids: list[int]
    start: datetime
    end: datetime


def _eligible(node: NodeView, req: Request) -> list[GpuView]:
    model = req.model_substr.lower()
    return [g for g in node.gpus
            if g.healthy and g.memory_mb >= req.min_memory_mb and (not model or model in g.name.lower())]


def _node_option(node: NodeView, req: Request) -> Optional[tuple[datetime, list[GpuView]]]:
    """Earliest (start, free GPUs) on this node that satisfies the request, or None."""
    if not node.admin_active:
        return None
    if req.node_id is not None and node.id != req.node_id:
        return None
    if req.need_isolation and not node.isolated:
        return None
    eligible = _eligible(node, req)
    if len(eligible) < req.gpus:
        return None
    ref = req.now or req.earliest
    if req.exact or (req.latest_start is not None and req.latest_start <= req.earliest + timedelta(seconds=5)):
        starts = [req.earliest]  # only one start time is acceptable: no need to collect candidates
    else:
        points = {req.earliest}
        for g in eligible:
            points.update(e for _, e in g.busy if e > req.earliest)
        starts = sorted(points)
    for s in starts:
        if req.latest_start is not None and s > req.latest_start:
            break
        if not node.online and s < ref + req.online_window:
            continue
        end = s + req.duration
        free = [g for g in eligible
                if g.is_free(s, end) and not (g.unmanaged_busy and req.walk_in_guard and s < ref + req.walk_in_guard)]
        if len(free) >= req.gpus:
            return s, free
    return None


def find_placement(nodes: Iterable[NodeView], req: Request, strategy: str = "least_loaded") -> Optional[Placement]:
    options = []
    for node in nodes:
        opt = _node_option(node, req)
        if opt is not None:
            options.append((node, opt[0], opt[1]))
    if not options:
        return None

    def node_load(node: NodeView) -> float:
        total = sum(g.busy_minutes(req.earliest, req.earliest + LOAD_HORIZON) for g in node.gpus)
        return total / max(1, len(node.gpus))

    if strategy == "pack":
        node, start, free = min(options, key=lambda o: (o[1], len(o[2]) - req.gpus, o[0].id))
    else:
        node, start, free = min(options, key=lambda o: (o[1], node_load(o[0]), o[0].id))
    end = start + req.duration
    if strategy == "pack":
        free = sorted(free, key=lambda g: (g.gap_after(end), g.index))
    else:
        free = sorted(free, key=lambda g: (g.busy_minutes(req.earliest, req.earliest + LOAD_HORIZON), g.index))
    return Placement(node.id, [g.id for g in free[: req.gpus]], start, end)


def commit(nodes: Iterable[NodeView], placement: Placement) -> None:
    """Record a placement in the in-memory view so later requests see it as busy."""
    wanted = set(placement.gpu_ids)
    for node in nodes:
        for g in node.gpus:
            if g.id in wanted:
                g.add_busy(placement.start, placement.end)


def eligible_nodes(nodes: Iterable[NodeView], req: Request) -> list[NodeView]:
    """Nodes that could EVER serve the request (ignoring current bookings and liveness)."""
    return [n for n in nodes if n.admin_active and (req.node_id in (None, n.id))
            and (not req.need_isolation or n.isolated) and len(_eligible(n, req)) >= req.gpus]


def max_price_rate(nodes: Iterable[NodeView], req: Request) -> int:
    """Highest node rate among nodes that could serve the request (for credit holds)."""
    rates = [n.rate for n in eligible_nodes(nodes, req)]
    return max(rates) if rates else 0


# ---- queue ordering --------------------------------------------------------
@dataclass
class QueueItem:
    key: str
    role: str
    created_at: datetime


def order_queue(items: list[QueueItem], now: datetime, policy: str = "priority", aging_per_min: float = 1.0) -> list[QueueItem]:
    """priority: role weight + aging (waiting time) - ties by arrival.   fifo: arrival order only."""
    if policy == "fifo":
        return sorted(items, key=lambda i: (i.created_at, i.key))

    def score(i: QueueItem) -> float:
        waited = max(0.0, (now - i.created_at).total_seconds() / 60.0)
        return ROLE_PRIORITY.get(i.role, 0) + aging_per_min * waited

    return sorted(items, key=lambda i: (-score(i), i.created_at, i.key))


@dataclass
class QueueEntry:
    key: str
    role: str
    created_at: datetime
    req: Request           # earliest = now, non-exact


def plan_queue(nodes: list[NodeView], entries: list[QueueEntry], now: datetime, policy: str = "priority",
               aging_per_min: float = 1.0, strategy: str = "least_loaded", shadows: int = 2,
               immediate: timedelta = timedelta(seconds=2), full_eta: int = 10) -> dict[str, tuple[Optional[Placement], bool]]:
    """EASY backfilling with priorities and aging.

    Walk the queue in priority order. An entry that fits NOW is started (and its GPUs marked busy).
    One that does not gets its earliest future slot as a *shadow reservation* (only the first
    `shadows` of them) so that entries behind it may start now only if they do not push it back.
    Only the first `full_eta` entries get a full earliest-slot search (for their estimated start);
    the rest only get the cheap "can it start right now?" check, which is all backfilling needs.
    Mutates `nodes` (marks placements busy). Returns key -> (placement or None, starts_now).
    """
    by_key = {e.key: e for e in entries}
    result: dict[str, tuple[Optional[Placement], bool]] = {}
    used = 0
    ordered = order_queue([QueueItem(e.key, e.role, e.created_at) for e in entries], now, policy, aging_per_min)
    for position, item in enumerate(ordered):
        if position >= full_eta:
            pl = find_placement(nodes, replace(by_key[item.key].req, latest_start=now + immediate), strategy)
            if pl is not None and pl.start <= now + immediate:
                commit(nodes, pl)
                result[item.key] = (pl, True)
            else:
                result[item.key] = (None, False)
            continue
        pl = find_placement(nodes, by_key[item.key].req, strategy)
        if pl is None:
            result[item.key] = (None, False)
        elif pl.start <= now + immediate:
            commit(nodes, pl)
            result[item.key] = (pl, True)
        else:
            result[item.key] = (pl, False)
            if used < shadows:
                commit(nodes, pl)
                used += 1
    return result
