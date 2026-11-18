"""A job whose computer goes away continues on another GPU by itself: no double charge, the same
command, and (with checkpoints) from where the old GPU stopped."""
import io
import zipfile

from sqlalchemy import select

from app import clock, files
from app.models import Booking
from tests.helpers import FakeAgent, balance, book, make_user, tick


def zipped(name="ckpt.txt", text="epoch=7") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, text)
    return buf.getvalue()


def cluster(client, ctx, n=2):
    agents = {f"pc{i}": FakeAgent(client, ctx, f"pc{i}", gpus=1) for i in range(1, n + 1)}
    for a in agents.values():
        a.heartbeat()
    return agents


def start(user, agents, ctx, **kw):
    """Book, then let the agent of the chosen PC start the job. Returns (booking dict, its agent)."""
    b = book(user, **kw).json()
    assert b["status"] == "scheduled", b
    agent = agents[b["node"]["name"]]
    tick(ctx)
    agent.sync()
    return b, agent


def work(ctx, agents, minutes):
    """Let `minutes` pass while every given PC reports in (so none of them looks dead)."""
    for _ in range(minutes):
        clock.advance(60)
        for a in agents:
            a.sync()
        tick(ctx)


def lose(ctx, dead, alive):
    """`dead` stops reporting: offline after 20 s, lost after the 45 s grace period."""
    for seconds in (25, 30, 30):
        clock.advance(seconds)
        for a in alive:
            a.sync()
        tick(ctx)


def mine(u):
    # a re-run is queued as if it had already waited, so order by attempt, not by creation time
    return sorted(u.get("/api/bookings").json(), key=lambda b: (b["attempt"], b["created_at"]))


def test_single_script_continues_on_another_gpu_and_the_user_pays_once(app, client, ctx):
    agents = cluster(client, ctx)
    u = make_user(app, "single@uni.edu")
    b, dead = start(u, agents, ctx, minutes=60, command="python train.py --epochs 90")
    alive = [a for a in agents.values() if a is not dead]
    work(ctx, list(agents.values()), 21)                 # it ran for 21 minutes
    lose(ctx, dead, alive)
    old, new = mine(u)
    assert old["id"] == b["id"] and old["status"] == "node_lost" and old["retried_by"] == new["id"]
    assert old["refunded"] == old["price"] == 30          # the lost attempt is paid back in full ...
    assert new["attempt"] == 2 and new["retry_of"] == old["id"] and new["title"] == old["title"]
    assert new["node"]["name"] == alive[0].name and new["duration_min"] == 60   # no checkpoint: the whole time again
    assert balance(u) == 500 - 30                         # ... so the user paid for one run, not two
    tick(ctx)
    alive[0].sync()
    (job,) = alive[0].desired()
    assert job["command"] == "python train.py --epochs 90" and job["env"]["CAMPUSGPU_ATTEMPT"] == "2"
    assert job["resume"] is False and "CAMPUSGPU_RESUME" not in job["env"]


def test_checkpoint_goes_to_the_next_attempt_and_only_the_time_left_is_booked(app, client, ctx):
    agents = cluster(client, ctx)
    u = make_user(app, "resume@uni.edu")
    b, dead = start(u, agents, ctx, minutes=60)
    alive = [a for a in agents.values() if a is not dead]
    work(ctx, list(agents.values()), 21)
    data = zipped()
    assert dead.client.put(f"/api/agent/bookings/{b['id']}/checkpoint", headers=dead.headers, content=data).status_code == 200
    assert alive[0].client.put(f"/api/agent/bookings/{b['id']}/checkpoint", headers=alive[0].headers,
                               content=data).status_code == 404            # not this PC's booking
    lose(ctx, dead, alive)
    old, new = mine(u)
    assert new["attempt"] == 2 and new["duration_min"] == 45                # 60 - 21 minutes, in 15-minute blocks
    assert balance(u) == 500 - 23                                           # only the time still left is paid
    tick(ctx)
    alive[0].sync()
    (job,) = alive[0].desired()
    assert job["resume"] is True and job["env"]["CAMPUSGPU_RESUME"] == "1" and job["env"]["CAMPUSGPU_ATTEMPT"] == "2"
    got = alive[0].client.get(f"/api/agent/bookings/{new['id']}/checkpoint", headers=alive[0].headers)
    assert got.status_code == 200 and got.content == data                   # the new GPU gets the saved state
    # a checkpoint can only be written while the job is running
    alive[0].status(new["id"], "finished", exit_code=0)
    assert alive[0].client.put(f"/api/agent/bookings/{new['id']}/checkpoint", headers=alive[0].headers,
                               content=data).status_code == 409


def test_a_third_attempt_restores_the_last_checkpoint_that_exists(app, client, ctx):
    agents = cluster(client, ctx, n=3)
    u = make_user(app, "chain@uni.edu")
    b1, a1 = start(u, agents, ctx, minutes=60)
    work(ctx, list(agents.values()), 10)
    data = zipped(text="epoch=3")
    a1.client.put(f"/api/agent/bookings/{b1['id']}/checkpoint", headers=a1.headers, content=data)
    rest = [a for a in agents.values() if a is not a1]
    lose(ctx, a1, rest)
    b2 = mine(u)[1]
    a2 = agents[b2["node"]["name"]]
    tick(ctx)
    a2.sync()
    lose(ctx, a2, [a for a in rest if a is not a2])                        # the second PC dies before saving anything
    b3 = mine(u)[2]
    a3 = agents[b3["node"]["name"]]
    assert b3["attempt"] == 3 and a3 not in (a1, a2)
    tick(ctx)
    a3.sync()
    assert a3.desired()[0]["resume"] is True
    got = a3.client.get(f"/api/agent/bookings/{b3['id']}/checkpoint", headers=a3.headers)
    assert got.content == data                                              # it falls back to the first attempt's
    assert balance(u) <= 500                                                # never charged more than once


def test_jupyter_sessions_and_program_errors_are_not_rerun(app, client, ctx):
    agents = cluster(client, ctx)
    u = make_user(app, "nope@uni.edu")
    j, dead = start(u, agents, ctx, minutes=30, workload_type="jupyter", command="")
    lose(ctx, dead, [a for a in agents.values() if a is not dead])
    assert [x["status"] for x in mine(u)] == ["node_lost"]                  # an interactive session cannot be resumed
    assert balance(u) == 500                                                # but it is refunded
    # the user's own program failing is not the computer's fault: no automatic re-run
    b, agent = start(u, agents, ctx, minutes=30, command="python broken.py")
    agent.status(b["id"], "finished", exit_code=1)
    tick(ctx)
    assert [x["status"] for x in mine(u)] == ["node_lost", "failed"]


def test_automatic_continuation_can_be_switched_off(app, client, ctx):
    admin = make_user(app, "admin@uni.edu")
    assert admin.put("/api/admin/settings", json={"max_part_retries": "0"}).status_code == 200
    agents = cluster(client, ctx)
    u = make_user(app, "off@uni.edu")
    b, dead = start(u, agents, ctx, minutes=60)
    lose(ctx, dead, [a for a in agents.values() if a is not dead])
    (only,) = mine(u)
    assert only["status"] == "node_lost" and only["retried_by"] is None
    assert balance(u) == 500                                                # refunded, nothing re-booked
    with ctx.session() as db:
        assert len(db.scalars(select(Booking)).all()) == 1


def test_old_losses_are_never_rerun_after_an_update(app, client, ctx):
    """Only a loss from the last 30 minutes is continued: history from before is left alone."""
    agents = cluster(client, ctx)
    u = make_user(app, "history@uni.edu")
    admin = make_user(app, "admin@uni.edu")
    admin.put("/api/admin/settings", json={"max_part_retries": "0"})          # lost while continuation is off
    b, dead = start(u, agents, ctx, minutes=60)
    lose(ctx, dead, [a for a in agents.values() if a is not dead])
    assert [x["status"] for x in mine(u)] == ["node_lost"]
    admin.put("/api/admin/settings", json={"max_part_retries": "2"})
    clock.advance(40 * 60)
    for a in agents.values():
        a.sync()
    tick(ctx)
    assert len(mine(u)) == 1                                                  # an old loss is not resurrected


def test_checkpoint_files_are_cleaned_up_later(app, client, ctx):
    agents = cluster(client, ctx)
    u = make_user(app, "clean@uni.edu")
    b, agent = start(u, agents, ctx, minutes=30)
    agent.client.put(f"/api/agent/bookings/{b['id']}/checkpoint", headers=agent.headers, content=zipped())
    path = files.checkpoint_path(ctx.settings, b["id"])
    assert path.is_file()
    agent.status(b["id"], "finished", exit_code=0)
    clock.advance(3 * 24 * 3600)
    for a in agents.values():
        a.sync()
    tick(ctx)
    assert not path.exists()
