"""Phase 15: is the person who booked actually there? No-show, walked away, someone at the PC in
person, adding time (compare-and-set), and the CampusGPU bar inside JupyterLab."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app import agent_build, clock, presence, tunnel
from app.models import Booking, Event
from tests.helpers import FakeAgent, aligned, balance, book, get_booking, make_user, tick


@pytest.fixture(autouse=True)
def no_throttle(monkeypatch):
    """Presence writes are throttled by wall-clock time; the tests move a fake clock instead."""
    monkeypatch.setattr(presence, "THROTTLE", 0.0)


@pytest.fixture
def current_agents(monkeypatch):
    """The fake agents report version 'test': treat them as up to date."""
    monkeypatch.setattr(agent_build, "is_outdated", lambda version: False)


def running(u, agent, ctx, **kw):
    b = book(u, **kw).json()
    assert b["status"] == "scheduled", b
    tick(ctx)
    agent.sync()
    b = get_booking(u, b["id"])
    assert b["status"] == "running", b
    return b


def advance(agent, ctx, minutes, step=5, **beat):
    """Let time pass with the agent reporting every `step` minutes (so the PC stays online)."""
    done = 0
    while done < minutes:
        m = min(step, minutes - done)
        clock.advance(m * 60)
        agent.sync()
        tick(ctx)
        done += m


# ---- 15a: no-show ----------------------------------------------------------------------------
def test_notebook_nobody_opens_goes_back_to_the_pool_with_a_refund(app, client, ctx):
    agent = FakeAgent(client, ctx, "lab", gpus=1)
    agent.heartbeat()
    u = make_user(app, "ghost@uni.edu")
    other = make_user(app, "next@uni.edu")
    paid_before = balance(u)
    b = running(u, agent, ctx, workload_type="jupyter", minutes=120)
    tick(ctx)
    warned = get_booking(u, b["id"])
    assert warned["idle_reason"] == "no_show" and warned["idle_release_at"] is not None  # the deadline shows at once
    advance(agent, ctx, 15)
    assert get_booking(u, b["id"])["status"] == "stopping"
    agent.status(b["id"], "finished", exit_code=0)
    done = get_booking(u, b["id"])
    assert done["status"] == "completed" and "Nobody opened" in done["end_reason"]
    assert done["refunded"] > 0 and balance(u) > paid_before - done["price"]   # only the first block is paid
    # the GPU is free again: someone else gets it at once
    assert book(other).json()["status"] == "scheduled"


def test_opening_the_notebook_ends_the_no_show_warning(app, client, ctx):
    agent = FakeAgent(client, ctx, "lab", gpus=1)
    agent.heartbeat()
    u = make_user(app, "here@uni.edu")
    b = running(u, agent, ctx, workload_type="jupyter", minutes=120)
    tick(ctx)
    advance(agent, ctx, 10)
    assert get_booking(u, b["id"])["idle_reason"] == "no_show"
    u.get(f"/s/{b['id']}/lab")                   # opens JupyterLab through the tunnel
    after = get_booking(u, b["id"])
    assert after["idle_release_at"] is None and after["opened_at"] is not None
    advance(agent, ctx, 10)
    assert get_booking(u, b["id"])["status"] == "running"


def test_someone_elses_visit_does_not_count_as_showing_up(app, client, ctx):
    agent = FakeAgent(client, ctx, "lab", gpus=1)
    agent.heartbeat()
    u = make_user(app, "owner@uni.edu")
    stranger = make_user(app, "stranger@uni.edu")
    b = running(u, agent, ctx, workload_type="jupyter", minutes=60)
    stranger.get(f"/s/{b['id']}/lab")
    assert get_booking(u, b["id"])["opened_at"] is None


def test_no_show_can_be_switched_off(app, client, ctx):
    make_user(app, "admin@uni.edu").put("/api/admin/settings", json={"no_show_minutes": "0"})
    agent = FakeAgent(client, ctx, "lab", gpus=1)
    agent.heartbeat()
    u = make_user(app, "late@uni.edu")
    b = running(u, agent, ctx, workload_type="jupyter", minutes=120)
    advance(agent, ctx, 40)
    assert get_booking(u, b["id"])["status"] == "running"


# ---- 15b: present or gone ----------------------------------------------------------------------
def test_person_working_in_the_notebook_keeps_it_even_with_the_gpu_idle(app, client, ctx):
    agent = FakeAgent(client, ctx, "real", gpus=1, gpu_source="nvidia-smi")
    agent.heartbeat()
    u = make_user(app, "writer@uni.edu")
    b = running(u, agent, ctx, workload_type="jupyter", minutes=180)
    u.get(f"/s/{b['id']}/lab")
    for _ in range(6):                           # an hour of writing code, GPU at 0 %, a save every 10 min
        advance(agent, ctx, 10)
        u.put(f"/s/{b['id']}/api/contents/notes.ipynb", json={})
    now = get_booking(u, b["id"])
    assert now["status"] == "running" and now["idle_release_at"] is None


def test_notebook_left_open_and_unused_is_warned_then_released(app, client, ctx):
    agent = FakeAgent(client, ctx, "real", gpus=1, gpu_source="nvidia-smi")
    agent.heartbeat()
    u = make_user(app, "left@uni.edu")
    b = running(u, agent, ctx, workload_type="jupyter", minutes=180)
    u.get(f"/s/{b['id']}/lab")
    for _ in range(4):                           # JupyterLab keeps polling (GET), but nobody does anything
        advance(agent, ctx, 5)
        u.get(f"/s/{b['id']}/api/kernels")
    warned = get_booking(u, b["id"])
    assert warned["idle_reason"] == "idle" and warned["idle_release_at"] is not None
    advance(agent, ctx, 10)
    assert get_booking(u, b["id"])["status"] == "stopping"


def test_im_still_here_from_the_bar_keeps_the_session(app, client, ctx):
    agent = FakeAgent(client, ctx, "lab", gpus=1)       # simulated GPUs: only the person's actions count
    agent.heartbeat()
    u = make_user(app, "back@uni.edu")
    b = running(u, agent, ctx, workload_type="jupyter", minutes=180)
    u.get(f"/s/{b['id']}/lab")
    advance(agent, ctx, 25)
    assert get_booking(u, b["id"])["idle_reason"] == "idle"
    assert u.post(f"/api/bookings/{b['id']}/keepalive").json()["idle_release_at"] is None
    advance(agent, ctx, 15)
    assert get_booking(u, b["id"])["status"] == "running"


def test_scripts_are_never_stopped_for_being_idle(app, client, ctx):
    agent = FakeAgent(client, ctx, "real", gpus=1, gpu_source="nvidia-smi")
    agent.heartbeat()
    u = make_user(app, "batch@uni.edu")
    b = running(u, agent, ctx, minutes=180)             # a script that reads data on the CPU for two hours
    advance(agent, ctx, 120, step=10)
    now = get_booking(u, b["id"])
    assert now["status"] == "running" and now["idle_release_at"] is None


def test_kernel_messages_that_mean_a_person_is_there():
    assert presence.is_user_action_frame(b'{"header":{"msg_type":"execute_request"}}')
    assert presence.is_user_action_frame(b'["stdin", "ls\\r"]')
    assert not presence.is_user_action_frame(b'{"header":{"msg_type":"kernel_info_request"}}')
    assert not presence.is_user_action_frame(b'{"header":{"msg_type":"status"}}')


# ---- 15c: someone at the PC in person ----------------------------------------------------------
def test_booking_moves_off_a_gpu_someone_is_using_in_person(app, client, ctx):
    a1 = FakeAgent(client, ctx, "lab-1", gpus=1)
    a2 = FakeAgent(client, ctx, "lab-2", gpus=1)
    a1.heartbeat()
    a2.heartbeat()
    u = make_user(app, "res@uni.edu")
    start = aligned(30)
    b = book(u, mode="reserve", start_at=start).json()
    assert b["status"] == "scheduled"
    booked_on, spare = (a1, a2) if b["node"]["name"] == "lab-1" else (a2, a1)
    clock.advance((start - clock.now()).total_seconds() + 1)
    booked_on.heartbeat(busy_gpus=(0,))                  # a student sat down and started a game / training
    spare.heartbeat()
    tick(ctx)
    moved = get_booking(u, b["id"])
    assert moved["status"] == "starting" and moved["node"]["name"] == spare.name
    with ctx.session() as db:
        assert any("in person" in e.message for e in db.scalars(select(Event).where(Event.booking_id == b["id"])))


def test_booking_starts_anyway_when_no_other_gpu_is_free(app, client, ctx):
    a1 = FakeAgent(client, ctx, "only-pc", gpus=1)
    a1.heartbeat()
    u = make_user(app, "stay@uni.edu")
    start = aligned(30)
    b = book(u, mode="reserve", start_at=start).json()
    clock.advance((start - clock.now()).total_seconds() + 1)
    a1.heartbeat(busy_gpus=(0,))
    tick(ctx)
    stays = get_booking(u, b["id"])
    assert stays["status"] == "starting" and stays["node"]["name"] == "only-pc"


def test_a_booking_pinned_to_its_pc_does_not_move(app, client, ctx):
    a1 = FakeAgent(client, ctx, "pinned-pc", gpus=1)
    a2 = FakeAgent(client, ctx, "other-pc", gpus=1)
    a1.heartbeat()
    a2.heartbeat()
    u = make_user(app, "pin@uni.edu")
    start = aligned(30)
    b = book(u, mode="reserve", start_at=start, node_id=a1.node_id).json()
    clock.advance((start - clock.now()).total_seconds() + 1)
    a1.heartbeat(busy_gpus=(0,))
    a2.heartbeat()
    tick(ctx)
    assert get_booking(u, b["id"])["node"]["name"] == "pinned-pc"


# ---- 15d: add time ----------------------------------------------------------------------------------
def test_add_time_charges_once_and_the_agent_follows(app, client, ctx, current_agents):
    agent = FakeAgent(client, ctx, "lab", gpus=1)
    agent.heartbeat()
    u = make_user(app, "more@uni.edu")
    b = running(u, agent, ctx, minutes=60)
    options = u.get(f"/api/bookings/{b['id']}/extend").json()["options"]
    assert [o["minutes"] for o in options][:3] == [15, 30, 60]
    before = balance(u)
    r = u.post(f"/api/bookings/{b['id']}/extend", json={"minutes": 30, "end_at": b["end_at"]})
    assert r.status_code == 200, r.text
    extended = r.json()
    price30 = next(o["price"] for o in options if o["minutes"] == 30)
    assert extended["charged"] == price30 and balance(u) == before - price30
    assert extended["duration_min"] == 90 and extended["end_at"] > b["end_at"]
    # a second click with the old end time is refused, not charged again
    again = u.post(f"/api/bookings/{b['id']}/extend", json={"minutes": 30, "end_at": b["end_at"]})
    assert again.status_code == 409 and balance(u) == before - price30
    agent.sync()
    assert agent.desired()[0]["end_at"] == extended["end_at"]   # the PC learns the new end time


def test_two_tabs_adding_time_at_once_pay_once(app, client, ctx, current_agents):
    agent = FakeAgent(client, ctx, "lab", gpus=1)
    agent.heartbeat()
    tabs = [make_user(app, "tabs@uni.edu") for _ in range(4)]
    b = running(tabs[0], agent, ctx, minutes=60)
    before = balance(tabs[0])
    with ThreadPoolExecutor(max_workers=len(tabs)) as pool:
        results = list(pool.map(lambda c: c.post(f"/api/bookings/{b['id']}/extend",
                                                 json={"minutes": 60, "end_at": b["end_at"]}), tabs))
    assert sorted(r.status_code for r in results) == [200, 409, 409, 409], [r.text for r in results]
    assert get_booking(tabs[0], b["id"])["duration_min"] == 120
    assert balance(tabs[0]) == before - results[[r.status_code for r in results].index(200)].json()["charged"]


def test_no_more_time_when_someone_booked_the_gpu_next(app, client, ctx, current_agents):
    agent = FakeAgent(client, ctx, "lab", gpus=1)
    agent.heartbeat()
    u = make_user(app, "first@uni.edu")
    b = running(u, agent, ctx, minutes=60)
    nxt = make_user(app, "second@uni.edu")
    end = clock.parse_iso(b["end_at"])
    slot = end.replace(second=0, microsecond=0)
    from datetime import timedelta
    slot += timedelta(minutes=(15 - slot.minute % 15) % 15 or 15)
    assert book(nxt, mode="reserve", start_at=slot).json()["status"] == "scheduled"
    options = u.get(f"/api/bookings/{b['id']}/extend").json()["options"]
    gap = (slot - end).total_seconds() / 60
    assert all(o["minutes"] <= gap for o in options)
    r = u.post(f"/api/bookings/{b['id']}/extend", json={"minutes": 120, "end_at": b["end_at"]})
    assert r.status_code == 409


def test_outdated_pc_cannot_extend_a_running_session(app, client, ctx):
    agent = FakeAgent(client, ctx, "old-agent", gpus=1)  # reports "test": not the current agent build
    agent.heartbeat()
    u = make_user(app, "old@uni.edu")
    b = running(u, agent, ctx, minutes=60)
    if not agent_build.current_build():
        pytest.skip("no agent folder next to the server")
    r = u.post(f"/api/bookings/{b['id']}/extend", json={"minutes": 30, "end_at": b["end_at"]})
    assert r.status_code == 409 and "update" in r.json()["detail"]


def test_reservation_that_has_not_started_can_get_more_time(app, client, ctx):
    agent = FakeAgent(client, ctx, "lab", gpus=1)
    agent.heartbeat()
    u = make_user(app, "plan@uni.edu")
    b = book(u, mode="reserve", start_at=aligned(60)).json()
    r = u.post(f"/api/bookings/{b['id']}/extend", json={"minutes": 60, "end_at": b["end_at"]})
    assert r.status_code == 200 and r.json()["duration_min"] == 120
    stranger = make_user(app, "nosy@uni.edu")
    assert stranger.post(f"/api/bookings/{b['id']}/extend", json={"minutes": 15}).status_code == 404


# ---- 15e: the CampusGPU bar inside JupyterLab ------------------------------------------------------
def test_jupyter_pages_get_the_session_bar_once():
    page = b"<html><head><title>JupyterLab</title></head><body></body></html>"
    once = tunnel._with_session_bar(page, "b123")
    assert once.count(b"campusgpu-session.js") == 1 and b'data-booking="b123"' in once
    assert tunnel._with_session_bar(once, "b123") == once        # never twice
    assert tunnel._with_session_bar(b'{"json": true}', "b123") == b'{"json": true}'
    assert tunnel._is_html([["Content-Type", "text/html; charset=UTF-8"]])
    assert not tunnel._is_html([["content-type", "application/json"]])


def test_session_bar_script_is_served(client):
    r = client.get("/campusgpu-session.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert "/api/bookings/" in r.text and "keepalive" in r.text


def test_old_warnings_without_a_reason_still_read_as_idle(app, client, ctx):
    agent = FakeAgent(client, ctx, "lab", gpus=1)
    agent.heartbeat()
    u = make_user(app, "legacy@uni.edu")
    b = running(u, agent, ctx, workload_type="jupyter", minutes=60)
    with ctx.session() as db:
        row = db.get(Booking, b["id"])
        row.idle_release_at, row.idle_reason, row.opened_at = clock.now(), None, clock.now()
        db.commit()
    assert get_booking(u, b["id"])["idle_reason"] == "idle"
