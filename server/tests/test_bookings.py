from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import select

from app import clock
from app.models import Booking, Node
from tests.helpers import (FakeAgent, aligned, balance, book, get_booking, make_user, tick)


def setup_cluster(client, ctx, gpus=2, **kw):
    agent = FakeAgent(client, ctx, "lab-a", gpus=gpus, **kw)
    agent.heartbeat()
    return agent


# ---- pricing & immediate start -------------------------------------------------------
def test_quote_and_price_by_role(app, client, ctx):
    setup_cluster(client, ctx)
    student, faculty = make_user(app, "s@uni.edu"), make_user(app, "prof.k@uni.edu")
    q = student.post("/api/quote", json={"gpus": 2, "minutes": 60}).json()
    assert q["ok"] and q["price"] == 60 and q["starts_now"] and q["node"] == "lab-a"
    assert faculty.post("/api/quote", json={"gpus": 2, "minutes": 60}).json()["price"] == 30  # 50 %
    assert student.post("/api/quote", json={"gpus": 3, "minutes": 60}).json()["ok"] is False  # no 3-GPU node


def test_asap_booking_starts_now_and_is_charged(app, client, ctx):
    setup_cluster(client, ctx)
    u = make_user(app, "a@uni.edu")
    r = book(u, gpus=2, minutes=60)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["status"] == "scheduled" and b["price"] == 60 and len(b["gpus"]) == 2 and b["node"]["name"] == "lab-a"
    assert balance(u) == 440
    ledger = u.get("/api/wallet").json()["ledger"]
    assert ledger[0]["kind"] == "charge" and ledger[0]["amount"] == -60 and ledger[0]["booking_id"] == b["id"]


def test_not_enough_credits_creates_nothing(app, client, ctx):
    setup_cluster(client, ctx)
    u = make_user(app, "poor@uni.edu")
    r = book(u, gpus=2, minutes=720)  # 720 min x 2 GPUs x 30/h = 720 credits > 500
    assert r.status_code == 402 and r.json()["needed"] == 720
    assert balance(u) == 500 and u.get("/api/bookings").json() == []


def test_validation_errors(app, client, ctx):
    setup_cluster(client, ctx)
    u = make_user(app, "v@uni.edu")
    assert book(u, minutes=20).status_code == 400            # not a multiple of 15
    assert book(u, minutes=15 * 100).status_code == 400      # too long
    assert book(u, gpus=9).status_code == 400
    assert book(u, mode="reserve").status_code == 400        # no start
    assert book(u, mode="reserve", start_at=aligned(60) + timedelta(minutes=5)).status_code == 400  # grid
    assert book(u, mode="reserve", start_at=aligned(-120)).status_code == 400  # past
    assert book(u, mode="reserve", start_at=aligned(60 * 24 * 30)).status_code == 400  # too far
    assert book(u, command="").status_code == 400
    assert book(u, gpus=3).status_code == 409                # nothing can ever serve 3 GPUs


# ---- reservations ---------------------------------------------------------------------
def test_reservation_conflict_gives_suggestion(app, client, ctx):
    setup_cluster(client, ctx, gpus=1)
    a, b = make_user(app, "a2@uni.edu"), make_user(app, "b2@uni.edu")
    start = aligned(120)
    assert book(a, mode="reserve", start_at=start, minutes=60).status_code == 200
    r = book(b, mode="reserve", start_at=start + timedelta(minutes=30), minutes=60)
    assert r.status_code == 409
    assert r.json()["suggestion"]["start_at"] == clock.iso(start + timedelta(minutes=60))
    # back-to-back is fine, and so is a different hour
    assert book(b, mode="reserve", start_at=start + timedelta(minutes=60), minutes=60).status_code == 200
    assert balance(b) == 470 and balance(a) == 470


def test_cancel_refund_policy(app, client, ctx):
    setup_cluster(client, ctx, gpus=1)
    u = make_user(app, "c@uni.edu")
    far = book(u, mode="reserve", start_at=aligned(120), minutes=60).json()
    assert balance(u) == 470
    assert u.post(f"/api/bookings/{far['id']}/cancel").json()["refunded"] == 30  # full
    assert balance(u) == 500
    start = aligned(15)
    soon = book(u, mode="reserve", start_at=start, minutes=60).json()
    clock.advance((start - clock.now()).total_seconds() - 5 * 60)  # exactly 5 minutes before the start
    r = u.post(f"/api/bookings/{soon['id']}/cancel").json()
    assert r["status"] == "cancelled" and r["refunded"] == 15  # late: 50 %
    assert u.post(f"/api/bookings/{soon['id']}/cancel").status_code == 409  # already cancelled


def test_users_cannot_touch_each_others_bookings(app, client, ctx):
    setup_cluster(client, ctx)
    a, b = make_user(app, "own1@uni.edu"), make_user(app, "own2@uni.edu")
    bid = book(a).json()["id"]
    assert b.get(f"/api/bookings/{bid}").status_code == 404
    assert b.post(f"/api/bookings/{bid}/cancel").status_code == 404
    assert make_user(app, "admin@uni.edu").get(f"/api/bookings/{bid}").status_code == 200  # admins may look


def test_open_booking_limit(app, client, ctx):
    setup_cluster(client, ctx, gpus=1)
    u = make_user(app, "lim@uni.edu")
    for i in range(5):
        assert book(u, mode="reserve", start_at=aligned(60 + 15 * i), minutes=15).status_code == 200
    r = book(u, mode="reserve", start_at=aligned(600), minutes=15)
    assert r.status_code == 429


# ---- queue ------------------------------------------------------------------------------
def test_queue_hold_cancel_and_start_when_free(app, client, ctx):
    setup_cluster(client, ctx, gpus=1)
    first, second = make_user(app, "q1@uni.edu"), make_user(app, "q2@uni.edu")
    b1 = book(first, minutes=60).json()
    assert b1["status"] == "scheduled"
    b2 = book(second, minutes=60).json()
    assert b2["status"] == "queued" and b2["price_hold"] == 30 and b2["price"] == 0
    assert balance(second) == 500  # nothing charged yet, only a hold
    assert second.get("/api/wallet").json()["available"] == 470
    assert b2["eta_at"] is not None
    # first user gives the slot back before it began -> GPU frees -> queue starts the second one
    assert first.post(f"/api/bookings/{b1['id']}/release").json()["status"] == "cancelled"
    tick(ctx)
    b2 = get_booking(second, b2["id"])
    assert b2["status"] in ("scheduled", "starting") and b2["price"] == 30 and b2["price_hold"] == 0
    assert balance(second) == 470


def test_cancel_in_queue_costs_nothing(app, client, ctx):
    setup_cluster(client, ctx, gpus=1)
    a, b = make_user(app, "qa@uni.edu"), make_user(app, "qb@uni.edu")
    book(a)
    q = book(b).json()
    assert b.post(f"/api/bookings/{q['id']}/cancel").json()["status"] == "cancelled"
    assert balance(b) == 500 and b.get("/api/wallet").json()["available"] == 500


def test_queue_priority_faculty_before_student(app, client, ctx):
    agent = setup_cluster(client, ctx, gpus=1)
    holder, student, faculty = make_user(app, "h@uni.edu"), make_user(app, "stu@uni.edu"), make_user(app, "prof.z@uni.edu")
    hold = book(holder, minutes=60).json()
    s = book(student, minutes=60).json()
    clock.advance(30)
    agent.heartbeat()  # the lab PC is still alive
    f = book(faculty, minutes=60).json()
    assert s["status"] == f["status"] == "queued"
    holder.post(f"/api/bookings/{hold['id']}/cancel")
    tick(ctx)
    assert get_booking(faculty, f["id"])["status"] in ("scheduled", "starting")  # 30 + 0.5 min beats 20 + 1 min
    assert get_booking(student, s["id"])["status"] == "queued"


def test_queue_aging_prevents_starvation(app, client, ctx):
    agent = setup_cluster(client, ctx, gpus=1)
    holder, student, faculty = make_user(app, "h2@uni.edu"), make_user(app, "stu2@uni.edu"), make_user(app, "prof.y@uni.edu")
    hold = book(holder, minutes=15).json()
    s = book(student, minutes=15).json()          # waits
    clock.advance(25 * 60)                         # 25 minutes pass (student gains 25 points)
    agent.heartbeat()
    f = book(faculty, minutes=15).json()          # fresh faculty: 30 vs student 20 + 25 = 45
    holder.post(f"/api/bookings/{hold['id']}/cancel")
    tick(ctx)
    assert get_booking(student, s["id"])["status"] in ("scheduled", "starting")
    assert get_booking(faculty, f["id"])["status"] == "queued"


def test_easy_backfill_small_job_jumps_ahead_without_delaying_the_head(app, client, ctx):
    setup_cluster(client, ctx, gpus=2)
    owner, head, small, big = (make_user(app, f"{n}@uni.edu") for n in ("own", "head", "small", "big"))
    running = book(owner, gpus=1, minutes=240).json()                  # GPU A busy for 4 h, GPU B free
    assert running["status"] == "scheduled"
    blocker = book(owner, gpus=1, minutes=15).json()                   # takes GPU B for 15 minutes
    wants_both = book(head, gpus=2, minutes=60).json()                 # head of queue: needs both GPUs
    assert wants_both["status"] == "queued"
    s = book(small, gpus=1, minutes=15).json()                         # 15 min job, queued behind
    long_one = book(big, gpus=1, minutes=480).json()                   # would collide with the head's reservation
    assert s["status"] == "queued" and long_one["status"] == "queued"
    owner.post(f"/api/bookings/{blocker['id']}/cancel")                # GPU B frees up now
    tick(ctx)
    # head needs both GPUs -> earliest in 4 h (shadow). The 15-min job fits before that: backfilled.
    assert get_booking(small, s["id"])["status"] in ("scheduled", "starting")
    # the 8 h job would overlap the head's shadow reservation -> must keep waiting
    assert get_booking(big, long_one["id"])["status"] == "queued"
    assert get_booking(head, wants_both["id"])["status"] == "queued"


def test_queue_entries_expire_without_charge(app, client, ctx):
    setup_cluster(client, ctx, gpus=1)
    a, b = make_user(app, "ea@uni.edu"), make_user(app, "eb@uni.edu")
    book(a, minutes=720)
    q = book(b).json()
    tick(ctx, 241 * 60)
    assert get_booking(b, q["id"])["status"] == "expired" and balance(b) == 500


# ---- fairness, isolation, walk-ins ----------------------------------------------------------
def test_outsiders_only_use_isolated_nodes(app, settings, client, ctx):
    settings.allow_external = True
    setup_cluster(client, ctx, gpus=1)               # process runner -> not isolated
    ext = make_user(app, "guest@gmail.com", role="external")
    with ctx.session() as db:
        db.get(Node, 1).allow_external = False
        db.commit()
    assert book(ext).status_code == 409
    with ctx.session() as db:
        db.get(Node, 1).allow_external = True
        db.commit()
    from app import ledger
    with ctx.session() as db:
        from app.models import User
        ledger.post(db, db.scalar(select(User.id).where(User.email == "guest@gmail.com")), 500, "adjust")
        db.commit()
    r = book(ext)
    assert r.status_code == 200 and r.json()["price"] == 60  # external pays 200 %


def test_walk_in_user_blocks_immediate_start_only_on_that_gpu(app, client, ctx):
    agent = setup_cluster(client, ctx, gpus=2)
    agent.heartbeat(busy_gpus=(0,))
    u = make_user(app, "wi@uni.edu")
    b = book(u).json()
    assert [g["index"] for g in b["gpus"]] == [1]
    agent.heartbeat(busy_gpus=(0, 1))
    other = make_user(app, "wi2@uni.edu")
    assert book(other).json()["status"] == "queued"
    # a reservation for tomorrow is still possible
    assert book(other, mode="reserve", start_at=aligned(24 * 60)).status_code == 200


def test_admin_maintenance_hides_node_from_new_bookings(app, client, ctx):
    setup_cluster(client, ctx, gpus=1)
    with ctx.session() as db:
        db.get(Node, 1).admin_state = "maintenance"
        db.commit()
    u = make_user(app, "m@uni.edu")
    assert book(u).status_code == 409


def test_concurrent_requests_never_double_book(app, client, ctx):
    setup_cluster(client, ctx, gpus=2)
    emails = [f"par{i}@uni.edu" for i in range(8)]
    users = [make_user(app, e) for e in emails]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda u: book(u, minutes=60), users))
    assert all(r.status_code == 200 for r in results), [r.text for r in results if r.status_code != 200]
    statuses = sorted(r.json()["status"] for r in results)
    assert statuses.count("scheduled") == 2 and statuses.count("queued") == 6
    with ctx.session() as db:
        scheduled = db.scalars(select(Booking).where(Booking.status == "scheduled")).all()
        gpu_ids = [g.id for b in scheduled for g in b.gpus]
        assert len(gpu_ids) == len(set(gpu_ids)) == 2
