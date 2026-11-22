"""Phase 12: departments and managers, credit requests and budgets, prices by GPU model,
department-only PCs, fair share between departments, and the credit audit."""
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select, update

from app import clock, credits, fairshare, prices
from app.models import Booking, CreditRequest, Department, User
from app.scheduler_core import affordable_rate
from tests.helpers import FakeAgent, balance, book, get_booking, make_user, tick


def admin(app):
    return make_user(app, "admin@uni.edu")


def make_dept(a, name="Computer Science", code="CS", budget=0, share=1) -> int:
    r = a.post("/api/admin/departments", json={"name": name, "code": code, "share": share})
    assert r.status_code == 200, r.text
    did = r.json()["id"]
    if budget:
        assert a.post(f"/api/admin/departments/{did}/budget", json={"amount": budget}).status_code == 200
    return did


def member(app, a, email, dept_id, manager=False):
    """Someone who signed in and chose their department; optionally made a manager by the admin."""
    u = make_user(app, email)
    r = u.patch("/api/me", json={"department_id": dept_id})
    assert r.status_code == 200, r.text
    if manager:
        uid = u.get("/api/me").json()["id"]
        assert a.patch(f"/api/admin/users/{uid}", json={"is_manager": True}).status_code == 200
    return u


def uid(c) -> int:
    return c.get("/api/me").json()["id"]


def audit_ok(a) -> dict:
    report = a.get("/api/credits/audit").json()
    assert report["ok"], report["checks"]
    return report


# ---- departments and managers -------------------------------------------------------------------
def test_people_choose_a_department_once_and_admins_move_them(app, client, ctx):
    a = admin(app)
    cs, ee = make_dept(a), make_dept(a, "Electrical Engineering", "EE")
    assert a.post("/api/admin/departments", json={"name": "computer science"}).status_code == 409   # same name
    u = make_user(app, "sara@uni.edu")
    assert u.get("/api/me").json()["department"] is None
    assert [d["code"] for d in u.get("/api/departments").json()] == ["CS", "EE"]
    assert u.patch("/api/me", json={"department_id": cs}).json()["department"]["name"] == "Computer Science"
    assert u.patch("/api/me", json={"department_id": ee}).status_code == 403          # not twice
    assert u.patch("/api/me", json={"department_id": 999}).status_code == 403
    moved = a.patch(f"/api/admin/users/{uid(u)}", json={"department_id": ee}).json()
    assert moved["department"]["code"] == "EE"
    assert a.patch(f"/api/admin/users/{uid(u)}", json={"department_id": 0}).json()["department"] is None


def test_only_admins_make_managers_and_a_manager_needs_a_department(app, client, ctx):
    a = admin(app)
    cs, ee = make_dept(a), make_dept(a, "Electrical Engineering", "EE")
    u = make_user(app, "prof.khan@uni.edu")
    assert a.patch(f"/api/admin/users/{uid(u)}", json={"is_manager": True}).status_code == 400   # no department yet
    u.patch("/api/me", json={"department_id": cs})
    assert a.patch(f"/api/admin/users/{uid(u)}", json={"is_manager": True}).json()["is_manager"] is True
    assert u.get(f"/api/departments/{cs}").status_code == 200
    assert u.get(f"/api/departments/{ee}").status_code == 403                        # only their own
    assert make_user(app, "stu@uni.edu").get(f"/api/departments/{cs}").status_code == 403
    # moving a manager to another department does not make them a manager there
    assert a.patch(f"/api/admin/users/{uid(u)}", json={"department_id": ee}).json()["is_manager"] is False
    assert a.delete(f"/api/admin/departments/{cs}").status_code == 200               # empty, no history
    assert a.delete(f"/api/admin/departments/{ee}").status_code == 409               # has a member


# ---- credits: budgets, requests, approvals --------------------------------------------------------
def test_member_asks_manager_pays_from_the_department_budget(app, client, ctx):
    a = admin(app)
    cs = make_dept(a, budget=1000)
    mgr = member(app, a, "prof.khan@uni.edu", cs, manager=True)
    stu = member(app, a, "ali@uni.edu", cs)
    assert stu.get("/api/credits/mine").json()["managers"] == ["prof.khan"]
    assert stu.post("/api/credits/requests", json={"amount": 300, "reason": ""}).status_code == 400
    assert stu.post("/api/credits/requests", json={"amount": 99999, "reason": "x"}).status_code == 400
    req = stu.post("/api/credits/requests", json={"amount": 300, "reason": "Final year project training"}).json()
    assert req["status"] == "pending" and req["department"]["code"] == "CS"
    assert mgr.get("/api/credits/review/count").json()["pending"] == 1
    assert stu.get("/api/credits/review").status_code == 403
    assert stu.post(f"/api/credits/requests/{req['id']}/decide", json={"approve": True}).status_code == 403
    done = mgr.post(f"/api/credits/requests/{req['id']}/decide", json={"approve": True, "amount": 250}).json()
    assert done["status"] == "approved" and done["granted"] == 250 and done["paid_from"] == "department"
    assert balance(stu) == 750
    d = mgr.get(f"/api/departments/{cs}").json()
    assert d["department"]["budget"] == 750 and d["history"][0]["amount"] == -250 and d["history"][0]["who"] == "ali"
    assert stu.get("/api/wallet").json()["ledger"][0]["kind"] == "grant"
    # deciding twice is refused; the money moved once
    assert mgr.post(f"/api/credits/requests/{req['id']}/decide", json={"approve": True}).status_code == 409
    assert balance(stu) == 750
    audit_ok(a)


def test_nobody_approves_their_own_request_and_admins_can_always_decide(app, client, ctx):
    a = admin(app)
    cs = make_dept(a, budget=100)
    mgr = member(app, a, "prof.khan@uni.edu", cs, manager=True)
    own = mgr.post("/api/credits/requests", json={"amount": 50, "reason": "My own research"}).json()
    assert mgr.post(f"/api/credits/requests/{own['id']}/decide", json={"approve": True}).status_code == 403
    assert mgr.get("/api/credits/review").json() == []                 # their own request is not theirs to review
    done = a.post(f"/api/credits/requests/{own['id']}/decide", json={"approve": True}).json()
    assert done["paid_from"] == "university" and balance(mgr) == 550   # new credits; the budget is untouched
    assert a.get(f"/api/departments/{cs}").json()["department"]["budget"] == 100
    # someone without a department asks: only admins see it
    loner = make_user(app, "loner@uni.edu")
    r2 = loner.post("/api/credits/requests", json={"amount": 40, "reason": "Course work"}).json()
    assert r2["id"] in [x["id"] for x in a.get("/api/credits/review").json()]
    assert a.post(f"/api/credits/requests/{r2['id']}/decide", json={"approve": False, "note": "Use lab hours"}).json()["status"] == "rejected"
    assert balance(loner) == 500
    audit_ok(a)


def test_budget_too_small_keeps_the_request_pending(app, client, ctx):
    a = admin(app)
    cs = make_dept(a, budget=100)
    mgr = member(app, a, "prof.khan@uni.edu", cs, manager=True)
    stu = member(app, a, "ali@uni.edu", cs)
    req = stu.post("/api/credits/requests", json={"amount": 300, "reason": "Thesis"}).json()
    r = mgr.post(f"/api/credits/requests/{req['id']}/decide", json={"approve": True})
    assert r.status_code == 409 and "budget is too small" in r.json()["detail"]
    assert stu.get("/api/credits/mine").json()["requests"][0]["status"] == "pending"     # nothing half-done
    assert balance(stu) == 500 and mgr.get(f"/api/departments/{cs}").json()["department"]["budget"] == 100
    # the manager asks the admin for more budget, the admin approves, then the request can be paid
    top = mgr.post("/api/credits/requests", json={"amount": 500, "reason": "Semester budget", "kind": "department"}).json()
    assert stu.post("/api/credits/requests", json={"amount": 5, "reason": "x", "kind": "department"}).status_code == 403
    assert a.post(f"/api/credits/requests/{top['id']}/decide", json={"approve": True}).json()["status"] == "approved"
    assert mgr.get(f"/api/departments/{cs}").json()["department"]["budget"] == 600
    assert balance(mgr) == 500                                           # budget, not the manager's own credits
    assert mgr.post(f"/api/credits/requests/{req['id']}/decide", json={"approve": True}).status_code == 200
    assert balance(stu) == 800
    audit_ok(a)


def test_request_can_be_cancelled_and_open_requests_are_limited(app, client, ctx):
    a = admin(app)
    stu = make_user(app, "ali@uni.edu")
    ids = [stu.post("/api/credits/requests", json={"amount": 10, "reason": f"r{i}"}).json()["id"] for i in range(3)]
    assert stu.post("/api/credits/requests", json={"amount": 10, "reason": "one too many"}).status_code == 429
    assert stu.post(f"/api/credits/requests/{ids[0]}/cancel").json()["status"] == "cancelled"
    assert a.post(f"/api/credits/requests/{ids[0]}/decide", json={"approve": True}).status_code == 409
    assert make_user(app, "other@uni.edu").post(f"/api/credits/requests/{ids[1]}/cancel").status_code == 403
    assert stu.post("/api/credits/requests", json={"amount": 10, "reason": "now there is room"}).status_code == 200


def test_many_reviewers_approving_at_once_pay_exactly_once(app, client, ctx):
    """The race: four managers and an admin all click Approve on the same request at the same moment."""
    a = admin(app)
    cs = make_dept(a, budget=1000)
    managers = [member(app, a, f"prof.m{i}@uni.edu", cs, manager=True) for i in range(4)]
    stu = member(app, a, "ali@uni.edu", cs)
    req = stu.post("/api/credits/requests", json={"amount": 200, "reason": "Race me"}).json()
    reviewers = managers + [a]
    with ThreadPoolExecutor(max_workers=len(reviewers)) as pool:
        results = list(pool.map(lambda c: c.post(f"/api/credits/requests/{req['id']}/decide", json={"approve": True}),
                                reviewers))
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409, 409, 409, 409], [r.text for r in results]
    assert balance(stu) == 700                                           # paid once, not five times
    report = audit_ok(a)
    assert any("paid exactly once" in c["name"] for c in report["checks"])


def test_compare_and_set_refuses_a_stale_approval(app, client, ctx):
    """Even if a reviewer's copy of the request still says 'pending' (read before someone else
    decided), the conditional UPDATE finds no pending row and nothing is paid."""
    a = admin(app)
    stu = make_user(app, "ali@uni.edu")
    req = stu.post("/api/credits/requests", json={"amount": 100, "reason": "Stale"}).json()
    with ctx.session() as db:
        r = db.get(CreditRequest, req["id"])
        reviewer = db.scalar(select(User).where(User.email == "admin@uni.edu"))
        # another transaction decides first; our in-memory object is not told
        db.execute(update(CreditRequest).where(CreditRequest.id == r.id).values(status="rejected")
                   .execution_options(synchronize_session=False))
        assert r.status == "pending"                                     # the stale view
        try:
            credits.decide(db, r, reviewer, True)
            raise AssertionError("a stale approval must be refused")
        except credits.CreditError as exc:
            assert exc.status == 409
        db.rollback()
    assert balance(stu) == 500


def test_concurrent_grants_never_overdraw_the_budget(app, client, ctx):
    a = admin(app)
    cs = make_dept(a, budget=100)
    managers = [member(app, a, f"prof.m{i}@uni.edu", cs, manager=True) for i in range(6)]
    stu = member(app, a, "ali@uni.edu", cs)
    sid = uid(stu)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda c: c.post(f"/api/departments/{cs}/grant", json={"user_id": sid, "amount": 30}),
                                managers))
    assert sorted(r.status_code for r in results) == [200, 200, 200, 409, 409, 409]
    assert balance(stu) == 590 and a.get(f"/api/departments/{cs}").json()["department"]["budget"] == 10
    audit_ok(a)


def test_give_every_member_credits_is_all_or_nothing(app, client, ctx):
    a = admin(app)
    cs = make_dept(a, budget=250)
    mgr = member(app, a, "prof.khan@uni.edu", cs, manager=True)
    studs = [member(app, a, f"s{i}@uni.edu", cs) for i in range(3)]
    r = mgr.post(f"/api/departments/{cs}/grant-all", json={"amount": 100, "note": "Lab 4"})   # 4 members x 100 > 250
    assert r.status_code == 409 and all(balance(s) == 500 for s in studs)
    r = mgr.post(f"/api/departments/{cs}/grant-all", json={"amount": 50, "note": "Lab 4"})
    assert r.status_code == 200 and r.json() == {"ok": True, "total": 200, "budget": 50}
    assert all(balance(s) == 550 for s in studs) and balance(mgr) == 550
    outsider = member(app, a, "x@uni.edu", make_dept(a, "Physics", "PH"))
    assert mgr.post(f"/api/departments/{cs}/grant", json={"user_id": uid(outsider), "amount": 10}).status_code == 404
    audit_ok(a)


def test_admin_gives_credits_directly_and_the_audit_catches_tampering(app, client, ctx):
    a = admin(app)
    stu = make_user(app, "ali@uni.edu")
    assert a.post(f"/api/admin/users/{uid(stu)}/credits", json={"amount": 200, "note": "Competition prize"}).json()["balance"] == 700
    assert stu.get("/api/wallet").json()["ledger"][0]["kind"] == "grant"
    audit_ok(a)
    with ctx.session() as db:                       # someone edits a balance behind the ledger's back
        db.execute(update(User).where(User.email == "ali@uni.edu").values(balance=999999))
        db.commit()
    report = a.get("/api/credits/audit").json()
    assert not report["ok"] and "ali@uni.edu" in report["checks"][0]["detail"]
    assert stu.get("/api/credits/audit").status_code == 403


# ---- prices by GPU model ------------------------------------------------------------------------------
def test_price_list_matching_and_suggestions():
    plist = sorted([("rtx", 10), ("rtx 4090", 60), ("a1000", 15)], key=lambda x: (-len(x[0]), x[0]))
    assert prices.rate_for(plist, "NVIDIA GeForce RTX 4090", 30) == 60       # the most specific pattern wins
    assert prices.rate_for(plist, "NVIDIA GeForce RTX 3060", 30) == 10
    assert prices.rate_for(plist, "NVIDIA RTX A1000 Laptop GPU", 30) == 15
    assert prices.rate_for(plist, "Tesla T4", 30) == 30                      # not on the list: default
    assert prices.node_rate(plist, ["RTX 3060", "RTX 4090"], 30) == 60       # a mixed PC costs its best GPU
    assert prices.model_key("NVIDIA GeForce RTX 3060 Laptop GPU") == "RTX 3060"
    assert prices.suggest(4 * 1024, 30) < prices.suggest(12 * 1024, 30) < prices.suggest(24 * 1024, 30)
    assert affordable_rate(100, 1, 60, 100) == 100 and affordable_rate(100, 2, 120, 100) == 25
    assert affordable_rate(100, 1, 60, 0) is None                            # free for this role: no limit


def test_pc_price_follows_its_gpu_model(app, client, ctx):
    a = admin(app)
    small = FakeAgent(client, ctx, "lab-3060", gpus=1, gpu_name="NVIDIA GeForce RTX 3060", mem_gb=12)
    big = FakeAgent(client, ctx, "lab-4090", gpus=1, gpu_name="NVIDIA GeForce RTX 4090", mem_gb=24)
    small.heartbeat(), big.heartbeat()
    info = a.get("/api/admin/prices").json()
    assert {m["model"]: m["rate"] for m in info["models"]} == {"RTX 3060": 30, "RTX 4090": 30}   # default until priced
    assert {m["model"]: m["suggested"] for m in info["models"]} == {"RTX 3060": 30, "RTX 4090": 60}
    r = a.put("/api/admin/prices", json=[{"pattern": "RTX 3060", "rate": 20}, {"pattern": "4090", "rate": 80}])
    assert r.status_code == 200, r.text
    rates = {n["name"]: n["rate"] for n in a.get("/api/admin/nodes").json()}
    assert rates == {"lab-3060": 20, "lab-4090": 80}                         # re-priced at once
    assert a.put("/api/admin/prices", json=[{"pattern": "x", "rate": 1}, {"pattern": "X", "rate": 2}]).status_code == 400
    u = make_user(app, "u@uni.edu")
    q = u.post("/api/quote", json={"mode": "asap", "gpus": 1, "minutes": 60, "model": "4090"}).json()
    assert q["price"] == 80 and q["node"] == "lab-4090"
    # an admin fixes the price of one PC; the list no longer changes it, until it is set back to auto
    nid = next(n["id"] for n in a.get("/api/admin/nodes").json() if n["name"] == "lab-3060")
    assert a.patch(f"/api/admin/nodes/{nid}", json={"rate": 5}).json()["rate_mode"] == "manual"
    a.put("/api/admin/prices", json=[{"pattern": "RTX 3060", "rate": 25}])
    small.heartbeat()
    assert next(n for n in a.get("/api/admin/nodes").json() if n["id"] == nid)["rate"] == 5
    assert a.patch(f"/api/admin/nodes/{nid}", json={"rate_mode": "auto"}).json()["rate"] == 25


def test_cheapest_gpu_that_fits_is_used_first(app, client, ctx):
    a = admin(app)
    big = FakeAgent(client, ctx, "a-big", gpus=1, gpu_name="RTX 4090")       # sorts first by name and id
    small = FakeAgent(client, ctx, "b-small", gpus=1, gpu_name="RTX 3060")
    big.heartbeat(), small.heartbeat()
    a.put("/api/admin/prices", json=[{"pattern": "3060", "rate": 20}, {"pattern": "4090", "rate": 80}])
    u = make_user(app, "u@uni.edu")
    first = book(u, minutes=60).json()
    assert first["node"]["name"] == "b-small" and first["price"] == 20       # the big GPU stays free ...
    second = book(u, minutes=60).json()
    assert second["node"]["name"] == "a-big" and second["price"] == 80       # ... until it is the only one left
    assert book(u, minutes=60, model="4090").json()["status"] == "queued"


def test_people_wait_for_a_gpu_they_can_afford(app, client, ctx):
    a = admin(app)
    cheap = FakeAgent(client, ctx, "cheap", gpus=1, gpu_name="RTX 3060")
    dear = FakeAgent(client, ctx, "dear", gpus=1, gpu_name="RTX 4090")
    cheap.heartbeat(), dear.heartbeat()
    a.put("/api/admin/prices", json=[{"pattern": "3060", "rate": 20}, {"pattern": "4090", "rate": 400}])
    other = make_user(app, "other@uni.edu")
    taken = book(other, minutes=60).json()
    assert taken["node"]["name"] == "cheap"                                  # the cheap GPU is taken for an hour
    tick(ctx)
    cheap.sync()
    cheap.status(taken["id"], "running")
    u = make_user(app, "u@uni.edu")                                           # 500 credits
    q = u.post("/api/quote", json={"mode": "asap", "gpus": 1, "minutes": 120}).json()
    assert q["ok"] and q["queued"] and q["price"] == 40                      # 2 h on the 4090 would cost 800
    b = book(u, minutes=120).json()
    assert b["status"] == "queued" and b["price_hold"] == 40                 # waits for the 3060, not placed on the 4090
    assert book(u, minutes=120, model="4090").status_code == 402             # asking for the 4090 by name: cannot pay
    r = book(u, minutes=120, model="4090")
    assert r.json()["needed"] == 800 and "cheapest GPU that fits costs 800" in r.json()["detail"]
    tick(ctx)
    assert get_booking(u, b["id"])["status"] == "queued"                     # still not on the free 4090
    clock.advance(61 * 60)
    cheap.heartbeat(), dear.heartbeat()
    tick(ctx)                                                                # time is up: the job is told to stop
    cheap.status(taken["id"], "finished", exit_code=0)
    tick(ctx)
    done = get_booking(u, b["id"])
    assert done["node"]["name"] == "cheap" and done["price"] == 40
    assert balance(u) == 460


# ---- department-only PCs -----------------------------------------------------------------------------------
def test_department_only_pc_serves_only_that_department(app, client, ctx):
    a = admin(app)
    cs, ee = make_dept(a), make_dept(a, "Electrical Engineering", "EE")
    owner = member(app, a, "owner@uni.edu", ee)
    made = owner.post("/api/share/codes", json={"label": "EE lab laptop", "install_ml": False}).json()
    agent = FakeAgent(client, ctx, "ee-laptop", gpus=1, code=made["code"])
    agent.heartbeat()
    cs_user, ee_user = member(app, a, "cs@uni.edu", cs), member(app, a, "ee@uni.edu", ee)
    assert book(cs_user, minutes=30).status_code == 200                      # shared with everyone at first
    r = owner.patch(f"/api/share/nodes/{agent.node_id}", json={"department_only": True})
    assert r.status_code == 200 and r.json()["department"]["code"] == "EE"
    nodes = cs_user.get("/api/cluster/overview").json()["nodes"]
    assert nodes[0]["usable"] is False and nodes[0]["department"]["code"] == "EE"
    assert ee_user.get("/api/cluster/overview").json()["nodes"][0]["usable"] is True
    refused = book(cs_user, minutes=30)
    assert refused.status_code == 409 and "No lab PC can take this booking" in refused.json()["detail"]
    assert cs_user.post("/api/quote", json={"mode": "asap", "gpus": 1, "minutes": 30}).json()["ok"] is False
    assert book(ee_user, minutes=30).status_code == 200                      # a member
    assert book(a, minutes=30).status_code == 200                            # admins can always use it
    # someone without a department cannot make a PC department-only
    loner = make_user(app, "loner@uni.edu")
    m2 = loner.post("/api/share/codes", json={"label": "Loner PC", "install_ml": False}).json()
    a2 = FakeAgent(client, ctx, "loner-pc", gpus=1, code=m2["code"])
    assert loner.patch(f"/api/share/nodes/{a2.node_id}", json={"department_only": True}).status_code == 400
    # the admin limits a lab PC to a department, and opens it again
    assert a.patch(f"/api/admin/nodes/{a2.node_id}", json={"department_id": cs}).json()["department"]["code"] == "CS"
    assert a.patch(f"/api/admin/nodes/{a2.node_id}", json={"department_id": 0}).json()["department"] is None


# ---- fair share ---------------------------------------------------------------------------------------------
def test_fairshare_factor_and_decay():
    assert fairshare.factor(0.0, 0.5) == 1.0                 # used nothing
    assert fairshare.factor(0.5, 0.5) == 0.5                 # used exactly its share
    assert fairshare.factor(1.0, 0.25) == 2.0 ** -4          # used four times its share
    assert fairshare.decayed_hours(8, 0, 168) == 8
    assert fairshare.decayed_hours(8, 168, 168) == 4         # one half-life ago counts half
    assert fairshare.decayed_hours(8, 336, 168) == 2


def _hog_then_queue(app, client, ctx, a):
    """CS used the only GPU for 4 hours; then a CS and an EE student both wait for it."""
    cs, ee = make_dept(a), make_dept(a, "Electrical Engineering", "EE")
    agent = FakeAgent(client, ctx, "lab", gpus=1)
    agent.heartbeat()
    hog = member(app, a, "hog@uni.edu", cs)
    blocker_u, cs2, ee1 = (member(app, a, "blocker@uni.edu", cs), member(app, a, "cs2@uni.edu", cs),
                           member(app, a, "ee1@uni.edu", ee))
    first = book(hog, minutes=240).json()
    tick(ctx)
    agent.sync()
    agent.status(first["id"], "running")
    clock.advance(239 * 60)
    agent.heartbeat()
    blocker = book(blocker_u, minutes=15)                                    # cannot start: the GPU is busy
    assert blocker.json()["status"] == "queued"
    cs_wait = book(cs2, minutes=15).json()
    clock.advance(5)
    ee_wait = book(ee1, minutes=15).json()                                   # asked last
    return agent, first, blocker.json(), cs_wait, ee_wait


def test_department_that_used_less_goes_first_when_the_pool_is_full(app, client, ctx):
    a = admin(app)
    agent, first, blocker, cs_wait, ee_wait = _hog_then_queue(app, client, ctx, a)
    table = {d["code"]: d["fairshare"] for d in a.get("/api/admin/departments").json()["departments"]}
    assert table["EE"]["factor"] == 1.0 and table["CS"]["factor"] < 0.2      # CS used all of the recent GPU time
    agent.status(first["id"], "finished", exit_code=0)
    tick(ctx)
    with ctx.session() as db:
        assert db.get(Booking, ee_wait["id"]).status in ("scheduled", "starting")   # EE jumps ahead of both CS requests
        assert db.get(Booking, blocker["id"]).status == "queued" and db.get(Booking, cs_wait["id"]).status == "queued"


def test_without_fair_share_the_queue_is_first_come_first_served(app, client, ctx):
    a = admin(app)
    assert a.put("/api/admin/settings", json={"fairshare_weight": "0"}).status_code == 200
    agent, first, blocker, cs_wait, ee_wait = _hog_then_queue(app, client, ctx, a)
    agent.status(first["id"], "finished", exit_code=0)
    tick(ctx)
    with ctx.session() as db:
        assert db.get(Booking, blocker["id"]).status in ("scheduled", "starting")    # who asked first
        assert db.get(Booking, ee_wait["id"]).status == "queued"


def test_manager_page_shows_members_use_and_department_pcs(app, client, ctx):
    a = admin(app)
    cs = make_dept(a, budget=500)
    mgr = member(app, a, "prof.khan@uni.edu", cs, manager=True)
    stu = member(app, a, "ali@uni.edu", cs)
    agent = FakeAgent(client, ctx, "cs-lab-pc1", gpus=1)
    agent.heartbeat()
    a.patch(f"/api/admin/nodes/{agent.node_id}", json={"department_id": cs})
    b = book(stu, minutes=60).json()
    tick(ctx)
    agent.sync()
    agent.status(b["id"], "running")
    clock.advance(29 * 60)
    agent.heartbeat()
    agent.status(b["id"], "finished", exit_code=0)
    d = mgr.get(f"/api/departments/{cs}").json()
    ali = next(m for m in d["members"] if m["email"] == "ali@uni.edu")
    assert ali["gpu_hours"] == 0.5 and ali["sessions"] == 1 and ali["spent"] == 15       # half refunded
    assert d["totals"]["members"] == 2 and d["totals"]["gpu_hours_30d"] == 0.5
    assert [p["name"] for p in d["pcs"]] == ["cs-lab-pc1"] and d["managers"][0]["email"] == "prof.khan@uni.edu"
    assert mgr.post(f"/api/departments/{cs}/members/{uid(stu)}/remove").status_code == 200
    assert stu.get("/api/me").json()["department"] is None
    with ctx.session() as db:
        assert db.scalar(select(Department.budget).where(Department.id == cs)) == 500
