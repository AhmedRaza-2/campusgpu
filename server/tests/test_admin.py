from sqlalchemy import select

from app.models import Node
from tests.helpers import FakeAgent, book, make_user, tick


def admin(app):
    return make_user(app, "admin@uni.edu")


def test_admin_endpoints_require_admin(app, client):
    student = make_user(app, "s@uni.edu")
    for path in ("/api/admin/nodes", "/api/admin/users", "/api/admin/settings", "/api/admin/events",
                 "/api/admin/overview", "/api/admin/bookings"):
        assert student.get(path).status_code == 403, path
        assert client.get(path).status_code == 401, path


def test_enroll_a_node_with_a_code_from_the_portal(app, client, ctx):
    a = admin(app)
    made = a.post("/api/admin/enrollment-codes", json={"label": "CS Lab 3"}).json()
    assert len(made["code"]) == 8 and "register --server" in made["register_command"]
    assert a.get("/api/admin/enrollment-codes").json()[0]["code"] == made["code"]
    r = client.post("/api/agent/register", json={"code": made["code"], "name": "cs3-pc01", "hostname": "x"})
    assert r.status_code == 200
    assert a.get("/api/admin/enrollment-codes").json() == []          # used codes disappear
    nodes = a.get("/api/admin/nodes").json()
    assert nodes[0]["name"] == "cs3-pc01" and nodes[0]["lab"] == "CS Lab 3"


def test_edit_node_rate_and_maintenance(app, client, ctx):
    agent = FakeAgent(client, ctx, "lab-a", gpus=1)
    agent.heartbeat()
    a, s = admin(app), make_user(app, "stud@uni.edu")
    assert a.patch(f"/api/admin/nodes/{agent.node_id}", json={"rate": 60}).json()["rate"] == 60
    assert s.post("/api/quote", json={"gpus": 1, "minutes": 60}).json()["price"] == 60
    a.patch(f"/api/admin/nodes/{agent.node_id}", json={"admin_state": "maintenance"})
    assert s.post("/api/quote", json={"gpus": 1, "minutes": 60}).json()["ok"] is False
    overview = s.get("/api/cluster/overview").json()
    assert overview["nodes"][0]["status"] == "maintenance" and overview["totals"]["free"] == 0
    assert a.patch(f"/api/admin/nodes/{agent.node_id}", json={"admin_state": "broken"}).status_code == 400
    assert a.patch(f"/api/admin/nodes/{agent.node_id}", json={"rate": -1}).status_code == 400


def test_approve_external_user_grants_welcome_credits(app, settings):
    settings.allow_external = True
    from fastapi.testclient import TestClient
    guest = TestClient(app)
    assert guest.post("/api/auth/dev-login", json={"email": "guest@gmail.com"}).status_code == 200
    me = guest.get("/api/me").json()
    assert me["status"] == "pending" and me["balance"] == 0
    a = admin(app)
    pending = a.get("/api/admin/users?status=pending").json()
    assert [u["email"] for u in pending] == ["guest@gmail.com"]
    a.patch(f"/api/admin/users/{me['id']}", json={"status": "active"})
    after = guest.get("/api/me").json()
    assert after["status"] == "active" and after["balance"] == 100      # external welcome credits
    a.patch(f"/api/admin/users/{me['id']}", json={"status": "pending"})
    a.patch(f"/api/admin/users/{me['id']}", json={"status": "active"})
    assert guest.get("/api/me").json()["balance"] == 100                # only granted once


def test_user_management(app):
    a = admin(app)
    make_user(app, "target@uni.edu")
    users = a.get("/api/admin/users?q=target").json()
    uid = users[0]["id"]
    assert a.patch(f"/api/admin/users/{uid}", json={"role": "faculty", "credit_limit": 200}).json()["role"] == "faculty"
    assert a.post(f"/api/admin/users/{uid}/credits", json={"amount": 250, "note": "grant"}).json()["balance"] == 750
    assert a.post(f"/api/admin/users/{uid}/credits", json={"amount": -50}).json()["balance"] == 700
    assert a.post(f"/api/admin/users/{uid}/credits", json={"amount": 0}).status_code == 400
    ledger = a.get(f"/api/admin/users/{uid}/ledger").json()
    assert ledger[0]["kind"] == "adjust" and ledger[0]["amount"] == -50
    a.patch(f"/api/admin/users/{uid}", json={"status": "blocked"})
    from fastapi.testclient import TestClient
    assert TestClient(app).post("/api/auth/dev-login", json={"email": "target@uni.edu"}).status_code == 403
    me = a.get("/api/me").json()
    assert a.patch(f"/api/admin/users/{me['id']}", json={"role": "student"}).status_code == 400
    assert a.patch(f"/api/admin/users/{me['id']}", json={"status": "blocked"}).status_code == 400


def test_settings_validation_and_effect(app, client, ctx):
    agent = FakeAgent(client, ctx, "lab-a", gpus=1)
    agent.heartbeat()
    a, s = admin(app), make_user(app, "set@uni.edu")
    cfg = a.get("/api/admin/settings").json()
    assert cfg["values"]["price_multiplier_student"] == "100" and "kind" in cfg["meta"]["scheduler_strategy"]
    assert a.put("/api/admin/settings", json={"price_multiplier_student": "200"}).status_code == 200
    assert s.post("/api/quote", json={"gpus": 1, "minutes": 60}).json()["price"] == 60
    assert a.put("/api/admin/settings", json={"scheduler_strategy": "nonsense"}).status_code == 400
    assert a.put("/api/admin/settings", json={"no_such_key": "1"}).status_code == 400
    assert a.put("/api/admin/settings", json={"max_gpus_per_booking": "abc"}).status_code == 400


def test_overview_events_and_force_stop(app, client, ctx):
    agent = FakeAgent(client, ctx, "lab-a", gpus=2)
    agent.heartbeat()
    a, u = admin(app), make_user(app, "work@uni.edu")
    b = book(u, minutes=60).json()
    tick(ctx)
    agent.sync()
    ov = a.get("/api/admin/overview").json()
    assert ov["gpus"] == 2 and ov["bookings"]["running"] == 1 and ov["utilization_now"] == 50.0
    assert ov["users"]["total"] >= 2 and len(ov["series"]) >= 1
    kinds = {e["kind"] for e in a.get("/api/admin/events").json()}
    assert {"node", "job", "user"} <= kinds
    assert a.get("/api/admin/bookings?status=open").json()[0]["user"]["email"] == "work@uni.edu"
    assert a.post(f"/api/admin/bookings/{b['id']}/stop").json()["status"] == "stopping"
    agent.status(b["id"], "finished", exit_code=0)
    assert a.post(f"/api/admin/bookings/{b['id']}/stop").status_code == 409
    assert a.get(f"/api/admin/node-metrics/{agent.node_id}").json()[0]["samples"]
