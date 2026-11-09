import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import ledger
from app.config import email_matches
from app.models import LedgerEntry, User
from tests.helpers import login


def other_client(app, email, role=None):
    c = TestClient(app)
    login(c, email, role=role)
    return c


# ---- email rules ----------------------------------------------------------
@pytest.mark.parametrize("email,rules,expected", [
    ("a@uni.edu", "@uni.edu", True),
    ("a@cs.uni.edu", "@uni.edu", True),
    ("a@evil-uni.edu", "@uni.edu", False),
    ("a@notuni.edu", "uni.edu", False),
    ("Bob@Uni.EDU", "@uni.edu", True),
    ("x@gmail.com", "x@gmail.com, @uni.edu", True),
    ("y@gmail.com", "x@gmail.com, @uni.edu", False),
    ("ali123.pgc@gmail.com", r"regex:\.pgc@gmail\.com$", True),
    ("ali123@gmail.com", r"regex:\.pgc@gmail\.com$", False),
    ("a@uni.edu", "", False),
    ("not-an-email", "@uni.edu", False),
])
def test_email_rules(email, rules, expected):
    assert email_matches(email, rules) is expected


# ---- login / roles ----------------------------------------------------------
def test_me_requires_login(client):
    assert client.get("/api/me").status_code == 401


def test_roles_from_email_rules(app):
    student = other_client(app, "sara@uni.edu")
    assert student.get("/api/me").json()["role"] == "student"
    assert other_client(app, "prof.khan@uni.edu").get("/api/me").json()["role"] == "faculty"
    assert other_client(app, "admin@uni.edu").get("/api/me").json()["role"] == "admin"


def test_outsiders_are_rejected_by_default(client):
    r = client.post("/api/auth/dev-login", json={"email": "random@gmail.com"})
    assert r.status_code == 403
    assert "university" in r.json()["detail"].lower()


def test_outsiders_allowed_when_enabled_are_pending(app, settings):
    settings.allow_external = True
    c = TestClient(app)
    r = c.post("/api/auth/dev-login", json={"email": "guest@gmail.com"})
    assert r.status_code == 200
    me = c.get("/api/me").json()
    assert me["role"] == "external" and me["status"] == "pending" and me["balance"] == 0
    # pending users cannot top up
    assert c.post("/api/wallet/topup", json={"amount": 100}).status_code == 403


def test_welcome_credits_granted_once(app, ctx):
    c = other_client(app, "once@uni.edu")
    assert c.get("/api/me").json()["balance"] == 500
    login(c, "once@uni.edu")
    assert c.get("/api/me").json()["balance"] == 500
    with ctx.session() as db:
        assert len(db.scalars(select(LedgerEntry).where(LedgerEntry.kind == "bonus")).all()) == 1


def test_dev_login_can_be_disabled(app, settings):
    settings.dev_login = False
    assert TestClient(app).post("/api/auth/dev-login", json={"email": "a@uni.edu"}).status_code == 404


def test_logout(client):
    login(client, "bye@uni.edu")
    assert client.get("/api/me").status_code == 200
    client.post("/api/auth/logout")
    assert client.get("/api/me").status_code == 401


def test_auth_config_is_public(client):
    cfg = client.get("/api/auth/config").json()
    assert cfg["dev_login"] is True and cfg["google"] is False and cfg["uni_rules_configured"] is True


# ---- wallet -----------------------------------------------------------------
def test_topup_flow(client):
    login(client, "pay@uni.edu")
    intent = client.post("/api/wallet/topup", json={"amount": 300}).json()
    assert intent["status"] == "pending" and intent["checkout_url"].startswith("/pay/")
    r = client.post(f"/api/wallet/intents/{intent['id']}/confirm", json={"card": "4242 4242 4242 4242"}).json()
    assert r["ok"] and r["balance"] == 800
    w = client.get("/api/wallet").json()
    assert w["balance"] == 800 and [e["kind"] for e in w["ledger"]][:2] == ["topup", "bonus"]
    assert client.post(f"/api/wallet/intents/{intent['id']}/confirm", json={"card": "4242424242424242"}).status_code == 409


def test_declined_card_does_not_credit(client):
    login(client, "decl@uni.edu")
    intent = client.post("/api/wallet/topup", json={"amount": 100}).json()
    r = client.post(f"/api/wallet/intents/{intent['id']}/confirm", json={"card": "4000 0000 0000 0002"}).json()
    assert r["ok"] is False and r["status"] == "failed"
    assert client.get("/api/wallet").json()["balance"] == 500


def test_topup_limits_and_ownership(app):
    a = other_client(app, "a1@uni.edu")
    b = other_client(app, "b1@uni.edu")
    assert a.post("/api/wallet/topup", json={"amount": 1}).status_code == 400
    assert a.post("/api/wallet/topup", json={"amount": 10**6}).status_code == 400
    intent = a.post("/api/wallet/topup", json={"amount": 100}).json()
    assert b.get(f"/api/wallet/intents/{intent['id']}").status_code == 404
    assert b.post(f"/api/wallet/intents/{intent['id']}/confirm", json={"card": "4242424242424242"}).status_code == 404


# ---- ledger -------------------------------------------------------------------
def test_ledger_never_overdraws(app, ctx):
    other_client(app, "led@uni.edu")
    with ctx.session() as db:
        user = db.scalar(select(User).where(User.email == "led@uni.edu"))
        with pytest.raises(ledger.InsufficientCredits):
            ledger.post(db, user.id, -501, "charge")
        db.rollback()
    with ctx.session() as db:
        user = db.scalar(select(User).where(User.email == "led@uni.edu"))
        ledger.post(db, user.id, -500, "charge")
        assert user.balance == 0
        user.credit_limit = 100  # department credit line
        ledger.post(db, user.id, -80, "charge")
        assert user.balance == -80
        assert ledger.available(db, user) == 20
        db.commit()
