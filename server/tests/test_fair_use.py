"""Phase 9: sharing your own GPU from the website, owner earnings, sharing hours, idle sessions,
double-submit protection, parallel runs (sweeps) and one-process-per-GPU (torchrun)."""
import io
import zipfile
from datetime import timedelta

from sqlalchemy import create_engine, select

from app import clock, scheduling
from app.db import Base, upgrade_schema
from app.models import Booking, LedgerEntry, Node
from tests.helpers import FakeAgent, aligned, balance, book, get_booking, make_user, tick


def share(owner, client, ctx, name="ayesha-laptop", gpus=1, gpu_source="simulated", **kw):
    """The owner makes a setup link on 'Share a GPU'; the 'agent' joins with it."""
    made = owner.post("/api/share/codes", json={"label": name, "install_ml": False})
    assert made.status_code == 200, made.text
    agent = FakeAgent(client, ctx, name, gpus=gpus, code=made.json()["code"], gpu_source=gpu_source, **kw)
    agent.heartbeat()
    return agent, made.json()["code"]


def start_job(user, agent, ctx, **kw):
    b = book(user, **kw).json()
    assert b["status"] == "scheduled", b
    tick(ctx)
    agent.sync()
    return b


def earnings(ctx, user_id):
    with ctx.session() as db:
        return sum(e.amount for e in db.scalars(select(LedgerEntry).where(LedgerEntry.user_id == user_id,
                                                                            LedgerEntry.kind == "earning")))


# ---- 9a: share a GPU from the website ---------------------------------------------------------
def test_owner_shares_a_pc_and_sees_it(app, client, ctx):
    owner = make_user(app, "ayesha@uni.edu")
    assert owner.get("/api/share/info").json()["can_share"] is True
    agent, code = share(owner, client, ctx)
    st = owner.get(f"/api/share/codes/{code}").json()
    assert st["status"] == "connected" and st["node"]["owner_email"] == "ayesha@uni.edu"
    mine = owner.get("/api/share/nodes").json()
    assert [n["name"] for n in mine] == ["ayesha-laptop"] and mine[0]["sharing"] == "on"
    # the pool shows who shares it; other people cannot see or edit the owner's view
    pool = owner.get("/api/cluster/overview").json()["nodes"]
    assert pool[0]["owner_name"] == "ayesha"
    other = make_user(app, "bilal@uni.edu")
    assert other.get("/api/share/nodes").json() == []
    assert other.get(f"/api/share/codes/{code}").status_code == 404
    assert other.patch(f"/api/share/nodes/{agent.node_id}", json={"rate": 1}).status_code == 404


def test_who_can_share_is_an_admin_setting(app, client, ctx):
    admin = make_user(app, "admin@uni.edu")
    outsider = make_user(app, "guest@gmail.com", role="external")
    assert outsider.post("/api/share/codes", json={}).status_code == 403          # default: university only
    admin.put("/api/admin/settings", json={"who_can_share": "admins"})
    assert make_user(app, "stu@uni.edu").post("/api/share/codes", json={}).status_code == 403
    assert admin.post("/api/share/codes", json={}).status_code == 200


def test_owner_earns_a_share_of_what_was_really_paid(app, client, ctx):
    owner = make_user(app, "owner@uni.edu")
    agent, _ = share(owner, client, ctx)
    owner_id = owner.get("/api/me").json()["id"]
    u = make_user(app, "user@uni.edu")
    b = start_job(u, agent, ctx, minutes=60)               # price 30
    clock.advance(10 * 60)
    agent.heartbeat()
    agent.status(b["id"], "finished", exit_code=0)        # 3 of 4 blocks refunded -> paid 8
    assert get_booking(u, b["id"])["refunded"] == 22
    assert earnings(ctx, owner_id) == 8 * 70 // 100       # 5
    # the owner's own sessions earn nothing
    b2 = start_job(owner, agent, ctx, minutes=30)
    agent.status(b2["id"], "finished", exit_code=0)
    assert earnings(ctx, owner_id) == 5
    assert owner.get("/api/share/nodes").json()[0]["earned"] == 5


def test_no_earnings_when_the_shared_pc_drops_out(app, client, ctx):
    owner = make_user(app, "flaky@uni.edu")
    agent, _ = share(owner, client, ctx)
    u = make_user(app, "victim@uni.edu")
    b = start_job(u, agent, ctx, minutes=60)
    clock.advance(30 * 60)
    agent.heartbeat()
    clock.advance(30)                                      # silent: offline, then grace runs out
    tick(ctx)
    clock.advance(60)
    tick(ctx)
    assert get_booking(u, b["id"])["status"] == "node_lost"
    assert earnings(ctx, owner.get("/api/me").json()["id"]) == 0


def test_owner_edits_the_name_but_the_university_sets_the_price(app, client, ctx):
    owner = make_user(app, "editor@uni.edu")
    agent, _ = share(owner, client, ctx)
    r = owner.patch(f"/api/share/nodes/{agent.node_id}", json={"name": "Gaming PC"})
    assert r.status_code == 200 and r.json()["name"] == "Gaming PC" and r.json()["rate"] == 30
    r = owner.patch(f"/api/share/nodes/{agent.node_id}", json={"rate": 5})     # owners cannot set prices
    assert r.status_code == 400 and "GPU model" in r.json()["detail"]
    q = owner.post("/api/quote", json={"mode": "asap", "gpus": 1, "minutes": 60}).json()
    assert q["price"] == 30


def test_pause_keeps_running_sessions_and_blocks_new_ones(app, client, ctx):
    owner = make_user(app, "pause@uni.edu")
    agent, _ = share(owner, client, ctx, gpus=2)
    u = make_user(app, "runner@uni.edu")
    b = start_job(u, agent, ctx, minutes=60)
    assert owner.patch(f"/api/share/nodes/{agent.node_id}", json={"sharing": "paused"}).json()["sharing"] == "paused"
    tick(ctx)
    agent.sync()
    assert get_booking(u, b["id"])["status"] == "running"  # keeps going
    assert book(u, minutes=30).status_code == 409           # the only PC is paused: nothing new goes there
    owner.patch(f"/api/share/nodes/{agent.node_id}", json={"sharing": "on"})
    assert book(u, minutes=30).json()["status"] == "scheduled"  # sharing again: the free GPU is bookable


def test_owner_stopping_sharing_never_cuts_a_running_session(app, client, ctx):
    """Connection draining: 'Not shared' lets the session that is running finish; after it ends the
    computer is the owner's again and nothing new is placed on it."""
    owner = make_user(app, "leave@uni.edu")
    agent, _ = share(owner, client, ctx)
    u = make_user(app, "kept@uni.edu")
    b = start_job(u, agent, ctx, minutes=60)
    r = owner.patch(f"/api/share/nodes/{agent.node_id}", json={"sharing": "off"})
    assert r.status_code == 200 and r.json()["sharing"] == "off"
    assert get_booking(u, b["id"])["status"] == "running"                  # not stopped
    mine = owner.get("/api/share/nodes").json()[0]
    assert mine["sharing"] == "off" and mine["running_now"] == 1 and mine["returns_at"]
    pool = u.get("/api/cluster/overview").json()["nodes"][0]
    assert pool["draining"] is True and pool["gpus"][0]["state"] == "allocated"     # still shown as in use
    assert book(make_user(app, "late@uni.edu"), minutes=30).status_code == 409       # nothing new starts there
    tick(ctx, 30)
    agent.sync()
    assert get_booking(u, b["id"])["status"] == "running"                  # still running a while later
    agent.status(b["id"], "finished", exit_code=0)                         # it ends by itself ...
    assert get_booking(u, b["id"])["status"] == "completed"
    assert owner.get("/api/share/nodes").json()[0]["running_now"] == 0
    assert u.get("/api/cluster/overview").json()["nodes"][0]["draining"] is False
    assert book(u, minutes=30).status_code == 409                          # ... and the computer stays the owner's
    owner.patch(f"/api/share/nodes/{agent.node_id}", json={"sharing": "on"})
    assert book(u, minutes=30).json()["status"] == "scheduled"


def test_reservations_move_when_the_owner_takes_the_pc_back_or_are_cancelled_with_a_refund(app, client, ctx):
    owner = make_user(app, "back@uni.edu")
    mine, _ = share(owner, client, ctx, name="owners-pc")
    u = make_user(app, "booked@uni.edu")
    start = aligned(120)
    first = book(u, mode="reserve", start_at=start, minutes=60).json()
    assert first["node"]["name"] == "owners-pc" and balance(u) == 470
    # no other PC: the reservation cannot move, so it is cancelled at once and paid back in full
    owner.patch(f"/api/share/nodes/{mine.node_id}", json={"sharing": "paused"})
    done = get_booking(u, first["id"])
    assert done["status"] == "cancelled" and "took the computer back" in done["end_reason"] and balance(u) == 500
    owner.patch(f"/api/share/nodes/{mine.node_id}", json={"sharing": "on"})
    # with another PC free at that time it moves there instead and stays booked
    other = FakeAgent(client, ctx, "lab-b", gpus=1)
    other.heartbeat()
    second = book(u, mode="reserve", start_at=start, minutes=60, node_id=None).json()
    on_owner = second["node"]["name"] == "owners-pc"
    owner.patch(f"/api/share/nodes/{mine.node_id}", json={"sharing": "off"})
    moved = get_booking(u, second["id"])
    assert moved["status"] == "scheduled" and moved["node"]["name"] == "lab-b"
    assert (not on_owner) or moved["node"]["name"] != "owners-pc"


# ---- sharing hours -----------------------------------------------------------------------------
def test_off_hours_block_bookings_like_existing_bookings():
    now = clock.parse_iso("2026-11-12T12:00:00Z")
    closed = scheduling.off_hours(18 * 60, 8 * 60, now, 1)      # shared 18:00-08:00 UTC
    assert (clock.parse_iso("2026-11-12T08:00:00Z"), clock.parse_iso("2026-11-12T18:00:00Z")) in closed
    day = scheduling.off_hours(9 * 60, 17 * 60, now, 1)          # shared 09:00-17:00 UTC
    assert (clock.parse_iso("2026-11-12T17:00:00Z"), clock.parse_iso("2026-11-13T09:00:00Z")) in day
    assert scheduling.off_hours(None, None, now, 1) == [] and scheduling.off_hours(60, 60, now, 1) == []


def test_sharing_hours_are_enforced_by_the_scheduler(app, client, ctx):
    owner = make_user(app, "nights@uni.edu")
    agent, _ = share(owner, client, ctx)
    now = clock.now()
    m = now.hour * 60 + now.minute
    closed_now = {"start_min": (m + 120) % 1440, "end_min": (m + 1380) % 1440}   # opens in 2 h, closes 1 h before now
    assert owner.patch(f"/api/share/nodes/{agent.node_id}", json={"hours": closed_now}).status_code == 200
    u = make_user(app, "late@uni.edu")
    assert owner.get("/api/cluster/overview").json()["nodes"][0]["gpus"][0]["state"] == "off_hours"
    q = u.post("/api/quote", json={"mode": "asap", "gpus": 1, "minutes": 60}).json()
    assert q["queued"] is True and clock.parse_iso(q["start_at"]) >= now + timedelta(minutes=119)
    r = book(u, mode="reserve", start_at=aligned(30), minutes=30)    # inside the closed hours
    assert r.status_code == 409
    # back to "always": the same request starts at once
    owner.patch(f"/api/share/nodes/{agent.node_id}", json={"always": True})
    assert u.post("/api/quote", json={"mode": "asap", "gpus": 1, "minutes": 60}).json()["queued"] is False
    assert owner.patch(f"/api/share/nodes/{agent.node_id}", json={"hours": {"start_min": 5, "end_min": 5}}).status_code == 400


# ---- 9b: booked but not used (JupyterLab; scripts run unattended and are never idle-stopped) --------
def real_gpu_job(app, client, ctx, email):
    agent = FakeAgent(client, ctx, f"real-{email[:3]}", gpus=1, gpu_source="nvidia-smi")
    agent.heartbeat()
    u = make_user(app, email)
    b = start_job(u, agent, ctx, minutes=120, workload_type="jupyter")
    u.get(f"/s/{b['id']}/lab")  # the person opens the session (through the tunnel)
    return agent, u, b


def test_idle_session_is_warned_then_released_with_refund(app, client, ctx):
    agent, u, b = real_gpu_job(app, client, ctx, "idle@uni.edu")
    for _ in range(4):                     # 20 minutes with the GPU at 0 %
        clock.advance(5 * 60)
        agent.sync()
        tick(ctx)
    warned = get_booking(u, b["id"])
    assert warned["status"] == "running" and warned["idle_release_at"] is not None
    for _ in range(2):
        clock.advance(5 * 60)
        agent.sync()
        tick(ctx)
    assert get_booking(u, b["id"])["status"] == "stopping"
    agent.status(b["id"], "finished", exit_code=0)
    done = get_booking(u, b["id"])
    assert done["status"] == "completed" and "not used" in done["end_reason"] and done["refunded"] > 0


def test_using_the_gpu_or_keepalive_resets_the_idle_timer(app, client, ctx):
    agent, u, b = real_gpu_job(app, client, ctx, "busy@uni.edu")
    stranger = make_user(app, "other@uni.edu")
    clock.advance(21 * 60)
    agent.sync()
    tick(ctx)
    assert get_booking(u, b["id"])["idle_release_at"] is not None
    agent.util = 85                        # training starts
    agent.sync()
    tick(ctx)
    assert get_booking(u, b["id"])["idle_release_at"] is None
    agent.util = 0
    clock.advance(25 * 60)
    agent.sync()
    tick(ctx)
    assert get_booking(u, b["id"])["idle_release_at"] is not None
    assert u.post(f"/api/bookings/{b['id']}/keepalive").json()["idle_release_at"] is None
    clock.advance(15 * 60)
    agent.sync()
    tick(ctx)
    assert get_booking(u, b["id"])["status"] == "running"
    assert stranger.post(f"/api/bookings/{b['id']}/keepalive").status_code == 404


def test_simulated_gpus_are_never_released_as_idle(app, client, ctx):
    agent = FakeAgent(client, ctx, "sim", gpus=1)
    agent.heartbeat()
    u = make_user(app, "sim@uni.edu")
    b = start_job(u, agent, ctx, minutes=120)
    for _ in range(10):
        clock.advance(6 * 60)
        agent.sync()
        tick(ctx)
    assert get_booking(u, b["id"])["status"] == "running"


def test_idle_release_can_be_switched_off(app, client, ctx):
    make_user(app, "admin@uni.edu").put("/api/admin/settings", json={"idle_release_minutes": "0"})
    agent, u, b = real_gpu_job(app, client, ctx, "off@uni.edu")
    for _ in range(10):
        clock.advance(6 * 60)
        agent.sync()
        tick(ctx)
    assert get_booking(u, b["id"])["status"] == "running"


# ---- double submit -------------------------------------------------------------------------------
def test_same_request_id_books_only_once(app, client, ctx):
    FakeAgent(client, ctx, "lab", gpus=2).heartbeat()
    u = make_user(app, "double@uni.edu")
    first = book(u, minutes=60, request_id="click-123").json()
    again = book(u, minutes=60, request_id="click-123").json()
    assert first["id"] == again["id"] and balance(u) == 470
    other = book(u, minutes=60, request_id="click-456").json()
    assert other["id"] != first["id"] and balance(u) == 440


# ---- 9c: parallel runs and torchrun ------------------------------------------------------------------
def test_parallel_runs_spread_over_gpus_of_several_pcs(app, client, ctx):
    a1, a2 = FakeAgent(client, ctx, "pc1", gpus=2), FakeAgent(client, ctx, "pc2", gpus=2)
    a1.heartbeat(), a2.heartbeat()
    u = make_user(app, "sweep@uni.edu")
    r = book(u, minutes=30, command="python train.py", title="LR sweep",
             variants="--lr 0.1\n--lr 0.01\n\n--lr 0.001\n")
    assert r.status_code == 200, r.text
    gid = r.json()["group_id"]
    g = u.get(f"/api/bookings/groups/{gid}").json()
    runs = g["runs"]
    assert g["title"] == "LR sweep" and len(runs) == 3
    assert [x["args"] for x in runs] == ["--lr 0.1", "--lr 0.01", "--lr 0.001"]
    assert {x["status"] for x in runs} == {"scheduled"}
    assert {x["node"]["name"] for x in runs} == {"pc1", "pc2"}             # distributed over both PCs
    gpus = [(x["node"]["name"], x["gpus"][0]["index"]) for x in runs]
    assert len(set(gpus)) == 3                                           # each run its own GPU
    tick(ctx)
    a1.sync(), a2.sync()
    cmds = {d["command"] for a in (a1, a2) for d in a.desired()}
    assert "python train.py --lr 0.01" in cmds
    env = [d["env"] for d in a1.desired() + a2.desired()]
    assert {e["CAMPUSGPU_RUN_INDEX"] for e in env} == {"1", "2", "3"}
    assert balance(u) == 500 - 3 * 15
    # all runs together count as ONE open booking for the per-user limit
    with ctx.session() as db:
        user = db.scalar(select(Booking).where(Booking.group_id == gid)).user
        assert scheduling.open_booking_count(db, user) == 1
    assert u.post(f"/api/bookings/groups/{gid}/release").status_code == 200
    for a in (a1, a2):
        for d in a.heartbeat()["desired"]:
            a.status(d["booking_id"], "finished", exit_code=0)
    z = zipfile.ZipFile(io.BytesIO(u.get(f"/api/bookings/groups/{gid}/artifacts").content))
    summary = z.read("summary.csv").decode()
    assert summary.splitlines()[0] == "run,booking,status,exit_code,arguments,attempt"
    assert summary.splitlines()[3].endswith(",0,--lr 0.001,1")


def _result_zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def test_split_job_scatters_slices_and_gathers_results(app, client, ctx):
    a1, a2 = FakeAgent(client, ctx, "pc1", gpus=1), FakeAgent(client, ctx, "pc2", gpus=2)
    a1.heartbeat(), a2.heartbeat()
    u = make_user(app, "split@uni.edu")
    r = book(u, minutes=30, command="python shard_work.py", title="Score images", shards="3")
    assert r.status_code == 200, r.text
    gid = r.json()["group_id"]
    g = u.get(f"/api/bookings/groups/{gid}").json()
    assert g["kind"] == "split" and g["title"] == "Score images"
    assert [x["title"] for x in g["runs"]] == [f"Score images (part {i} of 3)" for i in (1, 2, 3)]
    assert {x["node"]["name"] for x in g["runs"]} == {"pc1", "pc2"}            # scattered over both PCs
    tick(ctx)
    a1.sync(), a2.sync()
    desired = a1.desired() + a2.desired()
    assert {d["command"] for d in desired} == {"python shard_work.py"}        # the same program everywhere ...
    assert sorted(d["env"]["CAMPUSGPU_SHARD_INDEX"] for d in desired) == ["0", "1", "2"]   # ... on its own slice
    assert {d["env"]["CAMPUSGPU_SHARD_COUNT"] for d in desired} == {"3"}
    for a in (a1, a2):
        for d in a.desired():
            part = d["env"]["CAMPUSGPU_SHARD_INDEX"]
            a.status(d["booking_id"], "running")
            a.artifacts(d["booking_id"], _result_zip({
                "results.csv": f"item,score\nimg-{part}a,0.{part}\nimg-{part}b,0.{part}5\n",
                "result.json": f'{{"items": 2, "part": {part}}}'}))
            a.status(d["booking_id"], "finished", exit_code=0)
    z = zipfile.ZipFile(io.BytesIO(u.get(f"/api/bookings/groups/{gid}/artifacts").content))
    combined = z.read("combined_results.csv").decode().splitlines()
    assert combined[0] == "run,item,score" and len(combined) == 1 + 6            # one header, every row of every part
    assert {line.split(",")[1] for line in combined[1:]} == {f"img-{p}{s}" for p in "012" for s in "ab"}
    results = z.read("results.csv").decode().splitlines()
    assert results[0] == "run,arguments,items,part" and len(results) == 4
    assert u.get("/api/bookings/groups/" + gid).json()["runs"][0]["status"] == "completed"


def test_part_lost_with_its_pc_is_rerun_elsewhere_on_the_same_slice(app, client, ctx):
    a1, a2 = FakeAgent(client, ctx, "pc1", gpus=1), FakeAgent(client, ctx, "pc2", gpus=1)
    a1.heartbeat(), a2.heartbeat()
    u = make_user(app, "rerun@uni.edu")
    gid = book(u, minutes=60, command="python shard_work.py", title="Score", shards="2").json()["group_id"]
    tick(ctx)
    for a in (a1, a2):
        a.sync()
        for d in a.desired():
            a.status(d["booking_id"], "running")
    lost = next(d for d in a1.desired())
    lost_slice = lost["env"]["CAMPUSGPU_SHARD_INDEX"]
    spare = FakeAgent(client, ctx, "pc3", gpus=1)        # a free PC joins; then pc1 dies
    for wait in (25, 30):                                # offline, then beyond the grace period
        clock.advance(wait)
        a2.sync(), spare.heartbeat()
        tick(ctx)
    g = u.get(f"/api/bookings/groups/{gid}").json()
    assert [r["status"] for r in g["replaced"]] == ["node_lost"]
    assert g["stats"]["retries"] == 1 and g["stats"]["parts"] == 2
    rerun = next(r for r in g["runs"] if r["retry_of"] == lost["booking_id"])
    assert rerun["attempt"] == 2 and rerun["node"]["name"] == "pc3"
    tick(ctx)                                            # the next controller tick dispatches it
    spare.sync()
    (d,) = spare.desired()
    assert d["booking_id"] == rerun["id"]
    assert d["env"]["CAMPUSGPU_SHARD_INDEX"] == lost_slice and d["env"]["CAMPUSGPU_SHARD_COUNT"] == "2"
    spare.status(d["booking_id"], "running")
    clock.advance(600)
    for a in (a2, spare):
        for x in a.desired():
            part = x["env"]["CAMPUSGPU_SHARD_INDEX"]
            a.artifacts(x["booking_id"], _result_zip({"results.csv": f"item,score\nimg-{part},0.{part}\n"}))
            a.status(x["booking_id"], "finished", exit_code=0)
    z = zipfile.ZipFile(io.BytesIO(u.get(f"/api/bookings/groups/{gid}/artifacts").content))
    rows = z.read("combined_results.csv").decode().splitlines()[1:]
    assert sorted(r.split(",")[1] for r in rows) == ["img-0", "img-1"]        # each slice exactly once
    stats = u.get(f"/api/bookings/groups/{gid}").json()["stats"]
    assert stats["done"] and stats["completed"] == 2 and stats["wasted_s"] >= 55
    assert 1.5 < stats["speedup"] <= 2.0 and stats["efficiency"] == round(stats["speedup"] / 2, 2)
    assert "parallel_stats.json" in z.namelist()


def test_job_ended_by_its_pc_going_away_counts_as_lost_not_failed(app, client, ctx):
    """The agent tells 'my computer is going away' apart from 'the program crashed' (lost=True)."""
    a1, a2 = FakeAgent(client, ctx, "pc1", gpus=1), FakeAgent(client, ctx, "pc2", gpus=1)
    a1.heartbeat(), a2.heartbeat()
    u = make_user(app, "closed@uni.edu")
    gid = book(u, minutes=30, command="python shard_work.py", shards="2").json()["group_id"]
    tick(ctx)
    a1.sync(), a2.sync()
    bid = a1.desired()[0]["booking_id"]
    a1.status(bid, "running")
    a2.status(a2.desired()[0]["booking_id"], "running")
    spare = FakeAgent(client, ctx, "pc3", gpus=1)
    spare.heartbeat()
    r = client.post(f"/api/agent/bookings/{bid}/status", headers=a1.headers,
                    json={"state": "finished", "exit_code": 15, "lost": True, "leaving": True,
                          "message": "agent was stopped"})
    assert r.json()["status"] == "node_lost"
    tick(ctx)
    g = u.get(f"/api/bookings/groups/{gid}").json()
    rerun = next(x for x in g["runs"] if x["retry_of"] == bid)
    assert g["stats"]["retries"] == 1 and rerun["attempt"] == 2
    assert rerun["node"]["name"] == "pc3"       # graceful leave: pc1 is offline at once, so never chosen again
    a1.heartbeat()                              # its agent comes back: the PC is online again
    with ctx.session() as db:
        assert db.get(Node, a1.node_id).online


def test_part_whose_program_failed_is_not_rerun(app, client, ctx):
    a1 = FakeAgent(client, ctx, "pc1", gpus=2)
    a1.heartbeat()
    u = make_user(app, "bug@uni.edu")
    gid = book(u, minutes=30, command="python shard_work.py", shards="2").json()["group_id"]
    tick(ctx)
    a1.sync()
    first = a1.desired()[0]["booking_id"]
    a1.status(first, "running")
    a1.status(first, "finished", exit_code=1)       # a bug in the user's code: running it again would fail again
    tick(ctx)
    g = u.get(f"/api/bookings/groups/{gid}").json()
    assert g["replaced"] == [] and g["stats"]["retries"] == 0 and g["stats"]["failed"] == 1


def test_split_needs_two_parts_and_not_settings_too(app, client, ctx):
    FakeAgent(client, ctx, "lab", gpus=4).heartbeat()
    u = make_user(app, "split2@uni.edu")
    assert book(u, command="python t.py", shards="1").status_code == 400
    assert book(u, command="python t.py", shards="2", variants="--a 1\n--a 2").status_code == 400
    assert book(u, command="python t.py", shards="2").status_code == 200


def test_parallel_runs_are_all_or_nothing(app, client, ctx):
    FakeAgent(client, ctx, "big", gpus=4).heartbeat()
    u = make_user(app, "poor@uni.edu")
    r = book(u, minutes=720, gpus=1, command="python t.py", variants="\n".join(f"--seed {i}" for i in range(4)))
    assert r.status_code == 402                            # 4 x 360 credits > 500
    assert u.get("/api/bookings").json() == [] and balance(u) == 500


def test_parallel_runs_limits_and_repeat(app, client, ctx):
    FakeAgent(client, ctx, "lab", gpus=4).heartbeat()
    u = make_user(app, "lim@uni.edu")
    assert book(u, command="python t.py", variants="--a 1").status_code == 400            # needs 2+ lines
    assert book(u, command="python t.py", variants="\n".join(str(i) for i in range(9))).status_code == 400
    one = book(u, minutes=15, command="python t.py", variants="1\n2", request_id="sweep-1").json()
    two = book(u, minutes=15, command="python t.py", variants="1\n2", request_id="sweep-1").json()
    assert one["group_id"] == two["group_id"] and len(u.get("/api/bookings").json()) == 2


def test_one_process_per_gpu_uses_torchrun(app, client, ctx):
    agent = FakeAgent(client, ctx, "multi", gpus=4)
    agent.heartbeat()
    u = make_user(app, "ddp@uni.edu")
    b = start_job(u, agent, ctx, gpus=4, minutes=30, command="python train.py --epochs 3", one_process_per_gpu="true")
    d = [x for x in agent.desired() if x["booking_id"] == b["id"]][0]
    assert d["command"] == "python -m torch.distributed.run --standalone --nproc_per_node=4 train.py --epochs 3"
    assert book(u, gpus=2, command="bash run.sh", one_process_per_gpu="true").status_code == 400
    assert scheduling.one_process_per_gpu("python x.py", 1) == "python x.py"     # one GPU: unchanged


# ---- old databases get the new columns ------------------------------------------------------------
def test_upgrade_schema_adds_new_columns_to_an_old_database(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP INDEX ix_bookings_group_id")
        conn.exec_driver_sql("ALTER TABLE bookings DROP COLUMN group_id")
        conn.exec_driver_sql("ALTER TABLE nodes DROP COLUMN share_start_min")
    assert sorted(upgrade_schema(engine)) == ["bookings.group_id", "nodes.share_start_min"]
    assert upgrade_schema(engine) == []
