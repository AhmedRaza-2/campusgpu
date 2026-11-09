"""Job lifecycle with a fake agent: start, stop, early finish, failures, refunds, fail-over."""
from datetime import timedelta

from sqlalchemy import select

from app import clock
from app.models import Booking, Event
from tests.helpers import FakeAgent, aligned, balance, book, get_booking, make_user, tick


def cluster(client, ctx, name="lab-a", gpus=1, **kw):
    a = FakeAgent(client, ctx, name, gpus=gpus, **kw)
    a.heartbeat()
    return a


def start_job(user, agent, ctx, **kw):
    b = book(user, **kw).json()
    assert b["status"] == "scheduled", b
    tick(ctx)            # scheduled -> starting (desired state for the agent)
    agent.sync()         # agent sees 'run', starts it, reports 'running'
    return b


# ---- the happy path --------------------------------------------------------------
def test_full_lifecycle_runs_until_time_limit(app, client, ctx):
    agent = cluster(client, ctx)
    u = make_user(app, "life@uni.edu")
    b = start_job(u, agent, ctx, minutes=60, command="python train.py --epochs 3")
    item = [d for d in agent.desired() if d["booking_id"] == b["id"]][0]
    assert item["action"] == "run" and item["command"] == "python train.py --epochs 3"
    assert item["gpu_indices"] == [0] and item["workload_type"] == "script"
    assert get_booking(u, b["id"])["status"] == "running"

    clock.advance(61 * 60)
    agent.heartbeat()
    tick(ctx)
    assert get_booking(u, b["id"])["status"] == "stopping"
    stop = [d for d in agent.heartbeat()["desired"] if d["booking_id"] == b["id"]][0]
    assert stop["action"] == "stop" and "Time limit" in stop["reason"]
    agent.status(b["id"], "finished", exit_code=137)
    done = get_booking(u, b["id"])
    assert done["status"] == "completed" and done["refunded"] == 0 and "Time limit" in done["end_reason"]
    assert balance(u) == 470
    assert [d for d in agent.heartbeat()["desired"] if d["booking_id"] == b["id"]] == []


def test_early_finish_refunds_unused_blocks(app, client, ctx):
    agent = cluster(client, ctx)
    u = make_user(app, "early@uni.edu")
    b = start_job(u, agent, ctx, minutes=60)               # price 30 -> 4 blocks
    clock.advance(10 * 60)
    agent.heartbeat()
    agent.status(b["id"], "finished", exit_code=0)
    done = get_booking(u, b["id"])
    assert done["status"] == "completed" and done["refunded"] == 22   # 3 of 4 blocks unused
    assert balance(u) == 500 - 30 + 22
    assert clock.parse_iso(done["end_at"]) <= clock.now() + timedelta(seconds=1)  # GPU time given back


def test_failed_exit_code_is_reported(app, client, ctx):
    agent = cluster(client, ctx)
    u = make_user(app, "bad@uni.edu")
    b = start_job(u, agent, ctx, minutes=60)
    agent.status(b["id"], "finished", exit_code=1, message="Traceback ...")
    done = get_booking(u, b["id"])
    assert done["status"] == "failed" and done["exit_code"] == 1 and "Traceback" in done["end_reason"]
    assert done["refunded"] > 0  # the unused time still comes back


def test_user_release_stops_running_job(app, client, ctx):
    agent = cluster(client, ctx)
    u = make_user(app, "rel@uni.edu")
    b = start_job(u, agent, ctx, minutes=60)
    assert u.post(f"/api/bookings/{b['id']}/release").json()["status"] == "stopping"
    assert [d for d in agent.heartbeat()["desired"] if d["booking_id"] == b["id"]][0]["action"] == "stop"
    agent.status(b["id"], "finished", exit_code=0)
    done = get_booking(u, b["id"])
    assert done["status"] == "completed" and done["end_reason"] == "Released by user" and done["refunded"] > 0


def test_next_booking_waits_until_the_gpu_is_released(app, client, ctx):
    agent = cluster(client, ctx)
    a, b = make_user(app, "n1@uni.edu"), make_user(app, "n2@uni.edu")
    t0 = aligned(15)
    first = book(a, mode="reserve", start_at=t0, minutes=15).json()
    second = book(b, mode="reserve", start_at=t0 + timedelta(minutes=15), minutes=15).json()   # back to back
    clock.advance((t0 - clock.now()).total_seconds() + 1)
    agent.heartbeat()
    tick(ctx)
    agent.sync()
    assert get_booking(a, first["id"])["status"] == "running"
    clock.advance(15 * 60)                                   # the first slot is over, the second one begins
    agent.heartbeat()
    tick(ctx)
    assert get_booking(a, first["id"])["status"] == "stopping"        # previous job winding down
    assert get_booking(b, second["id"])["status"] == "scheduled"      # must not start on a busy GPU
    agent.status(first["id"], "finished", exit_code=0)
    agent.heartbeat()
    tick(ctx)
    assert get_booking(b, second["id"])["status"] == "starting"


# ---- failures --------------------------------------------------------------------
def test_node_failure_mid_job_fails_and_refunds(app, client, ctx):
    agent = cluster(client, ctx)
    u = make_user(app, "nf@uni.edu")
    b = start_job(u, agent, ctx, minutes=60)
    assert balance(u) == 470
    tick(ctx, 25)                      # silent for 25 s -> offline
    assert get_booking(u, b["id"])["status"] == "running"      # grace period: it may come back
    tick(ctx, 30)                      # beyond the grace period
    done = get_booking(u, b["id"])
    assert done["status"] == "node_lost" and done["refunded"] == 30 and balance(u) == 500
    back = agent.heartbeat()           # the lab PC returns: the lost job is no longer in its desired state
    assert [d for d in back["desired"] if d["booking_id"] == b["id"]] == []


def test_short_outage_within_grace_keeps_the_job(app, client, ctx):
    agent = cluster(client, ctx)
    u = make_user(app, "blip@uni.edu")
    b = start_job(u, agent, ctx, minutes=60)
    tick(ctx, 25)
    agent.sync()                        # network blip over
    tick(ctx, 10)
    assert get_booking(u, b["id"])["status"] == "running"


def test_reservation_is_migrated_to_a_healthy_node(app, client, ctx):
    a = cluster(client, ctx, "lab-a")
    b = cluster(client, ctx, "lab-b")
    u = make_user(app, "mig@uni.edu")
    start = aligned(120)
    booking = book(u, mode="reserve", start_at=start, minutes=60).json()
    original = booking["node"]["name"]
    survivor, dead = (b, a) if original == "lab-a" else (a, b)
    for _ in range(3):                  # the dead node stays silent, the other keeps reporting
        clock.advance(20)
        survivor.heartbeat()
        tick(ctx)
    moved = get_booking(u, booking["id"])
    assert moved["status"] == "scheduled" and moved["node"]["name"] == survivor.name != original
    assert moved["start_at"] == clock.iso(start)
    with ctx.session() as db:
        assert any(e.kind == "failover" for e in db.scalars(select(Event)))


def test_pinned_reservation_is_not_migrated_but_refunded_if_node_stays_down(app, client, ctx):
    a = cluster(client, ctx, "lab-a")
    cluster(client, ctx, "lab-b")
    u = make_user(app, "pin@uni.edu")
    start = aligned(15)
    booking = book(u, mode="reserve", start_at=start, minutes=60, node_id=a.node_id).json()
    assert balance(u) == 470
    clock.advance((start - clock.now()).total_seconds() + 130)
    tick(ctx)                           # node 'a' never came back
    done = get_booking(u, booking["id"])
    assert done["status"] == "node_lost" and balance(u) == 500


def test_agent_that_never_acknowledges_start_times_out(app, client, ctx):
    agent = cluster(client, ctx)
    u = make_user(app, "slow@uni.edu")
    b = book(u, minutes=60).json()
    tick(ctx)
    assert get_booking(u, b["id"])["status"] == "starting"
    for _ in range(7):                  # keeps heartbeating but never starts the job
        clock.advance(20)
        agent.heartbeat()
        tick(ctx)
    done = get_booking(u, b["id"])
    assert done["status"] == "failed" and "did not start" in done["end_reason"] and balance(u) == 500


def test_stuck_stop_is_forced_to_complete(app, client, ctx):
    agent = cluster(client, ctx)
    u = make_user(app, "stuck@uni.edu")
    b = start_job(u, agent, ctx, minutes=15)
    clock.advance(16 * 60)
    agent.heartbeat()
    tick(ctx)
    assert get_booking(u, b["id"])["status"] == "stopping"
    clock.advance(100)
    agent.heartbeat()
    tick(ctx)
    done = get_booking(u, b["id"])
    assert done["status"] == "completed" and "forced" in done["end_reason"]


def test_job_that_vanishes_from_the_agent_is_failed(app, client, ctx):
    agent = cluster(client, ctx)
    u = make_user(app, "vanish@uni.edu")
    b = start_job(u, agent, ctx, minutes=60)
    agent.running = {}                  # agent restarted and lost the process
    for _ in range(4):
        clock.advance(10)
        agent.heartbeat()
        tick(ctx)
    assert get_booking(u, b["id"])["status"] == "failed"


def test_failed_to_start_is_fully_refunded(app, client, ctx):
    agent = cluster(client, ctx)
    u = make_user(app, "fts@uni.edu")
    b = book(u, minutes=60).json()
    tick(ctx)
    agent.heartbeat()
    agent.status(b["id"], "failed_to_start", message="docker: image not found")
    done = get_booking(u, b["id"])
    assert done["status"] == "failed" and "image not found" in done["end_reason"] and balance(u) == 500


# ---- files: bundle, logs, results -----------------------------------------------------
def test_bundle_logs_and_results_round_trip(app, client, ctx):
    agent = cluster(client, ctx)
    other = cluster(client, ctx, "lab-b")
    u, stranger = make_user(app, "files@uni.edu"), make_user(app, "stranger@uni.edu")
    payload = b"print('hi from the student')\n"
    r = u.post("/api/bookings", data={"mode": "asap", "gpus": 1, "minutes": 30, "workload_type": "script"},
               files={"bundle": ("train.py", payload)})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["bundle_name"] == "train.py" and b["command"] == 'python "train.py"'   # default command for a .py upload
    node_agent = agent if b["node"]["name"] == "lab-a" else other
    stranger_agent = other if node_agent is agent else agent

    assert node_agent.bundle(b["id"]).content == payload
    assert stranger_agent.bundle(b["id"]).status_code == 404

    tick(ctx)
    node_agent.sync()
    assert node_agent.logs(b["id"], 0, b"hello\n")["size"] == 6
    assert node_agent.logs(b["id"], 0, b"hello\n")["size"] == 6                 # duplicate -> ignored
    assert node_agent.logs(b["id"], 6, "wörld\n".encode())["size"] == 13
    assert node_agent.logs(b["id"], 40, b"gap")["size"] == 13                   # gap -> agent must resend
    assert node_agent.logs(b["id"], 10, "ld\nmore\n".encode())["size"] == 13 + len(b"more\n")  # overlap trimmed
    got = u.get(f"/api/bookings/{b['id']}/logs?offset=0").json()
    assert got["data"] == "hello\nwörld\nmore\n" and got["done"] is False
    assert u.get(f"/api/bookings/{b['id']}/logs?offset=6").json()["data"] == "wörld\nmore\n"
    assert stranger.get(f"/api/bookings/{b['id']}/logs").status_code == 404

    assert u.get(f"/api/bookings/{b['id']}/artifacts").status_code == 404
    assert node_agent.artifacts(b["id"], b"PK-fake-zip").status_code == 200
    node_agent.status(b["id"], "finished", exit_code=0)
    assert u.get(f"/api/bookings/{b['id']}/artifacts").content == b"PK-fake-zip"
    assert stranger.get(f"/api/bookings/{b['id']}/artifacts").status_code == 404
    assert u.get(f"/api/bookings/{b['id']}/logs?offset=0").json()["done"] is True
    with ctx.session() as db:
        assert db.get(Booking, b["id"]).has_artifacts is True


def test_upload_size_limit(app, settings, client, ctx):
    settings.max_upload_mb = 1
    cluster(client, ctx)
    u = make_user(app, "big@uni.edu")
    r = u.post("/api/bookings", data={"mode": "asap", "gpus": 1, "minutes": 30, "workload_type": "script",
                                      "command": "python x.py"},
               files={"bundle": ("x.zip", b"0" * (2 * 1024 * 1024))})
    assert r.status_code == 413 and u.get("/api/bookings").json() == []
