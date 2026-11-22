"""Public site sign-in: people ask for access, an admin approves or declines; no self sign-up,
no impersonation, no role picker, admin password reset."""
import pytest
from fastapi.testclient import TestClient

from app import routes_auth
from app.main import create_app
from app.models import User
from app.security import GOOGLE_ONLY


@pytest.fixture
def site(settings, tmp_path):
    routes_auth._key_failures.clear()
    s = settings.model_copy(update={"public_site": True, "dev_login_key": "invite-123", "uni_email_rules": "*",
                                    "admin_emails": "boss@uni.edu", "data_dir": str(tmp_path / "site")})
    app = create_app(s)
    with TestClient(app) as c:
        c.app_ctx = app.state.ctx
        yield c
    routes_auth._key_failures.clear()


def login(c, email, password):
    return c.post("/api/auth/password-login", json={"email": email, "password": password})


def ask(c, email, password="long-password", name="Ana", **kw):
    return c.post("/api/auth/request-access", json={"email": email, "password": password, "name": name, **kw})


def boss(site):
    """The admin (on the admin list) is let in at once."""
    r = ask(site, "boss@uni.edu", "boss-password", "Boss")
    if r.status_code == 409:
        r = login(site, "boss@uni.edu", "boss-password")
    assert r.status_code == 200, r.text
    return site


def users(site):
    return {u["email"]: u for u in site.get("/api/admin/users").json()}


def decide(site, email, status):
    """Admin approves ('active') or declines ('blocked') a request, then signs out."""
    routes_auth._key_failures.clear()
    boss(site)
    u = users(site)[email]
    assert site.patch(f"/api/admin/users/{u['id']}", json={"status": status}).status_code == 200
    site.post("/api/auth/logout")
    site.cookies.clear()


def test_config_shows_access_requests_and_hides_dev_login(site):
    cfg = site.get("/api/auth/config").json()
    assert cfg["password_login"] and cfg["access_requests"] and not cfg["invite_key_required"] and not cfg["dev_login"]
    assert site.post("/api/auth/dev-login", json={"email": "x@a.com", "role": "admin", "key": "invite-123"}).status_code == 404


def test_new_people_ask_and_wait_for_an_admin(site):
    assert login(site, "ana@gmail.com", "long-password").status_code == 403         # no account: no self sign-up
    assert ask(site, "ana@gmail.com", "short").status_code == 400                    # password too short
    assert ask(site, "ana@gmail.com", name="").status_code == 400                     # name needed
    r = ask(site, "Ana@Gmail.com ", note="MS student, thesis on speech models")
    assert r.status_code == 200 and r.json() == {"ok": True, "status": "pending"}
    assert site.get("/api/me").status_code == 401                                     # not signed in yet
    waiting = login(site, "ana@gmail.com", "long-password")
    assert waiting.status_code == 403 and "waiting for an admin" in waiting.json()["detail"]
    assert ask(site, "ana@gmail.com").status_code == 409                              # already waiting
    # the admin sees the request with the note, and its count for the menu badge
    boss(site)
    ana = users(site)["ana@gmail.com"]
    assert ana["status"] == "pending" and ana["signup_note"] == "MS student, thesis on speech models"
    assert site.get("/api/credits/review/count").json()["access"] == 1
    site.post("/api/auth/logout")
    decide(site, "ana@gmail.com", "active")
    ok = login(site, "ana@gmail.com", "long-password")
    assert ok.status_code == 200 and ok.json()["balance"] == 500                      # welcome credits on approval
    assert ask(site, "ana@gmail.com").status_code == 409                              # has an account now


def test_declined_request_cannot_sign_in(site):
    ask(site, "spam@gmail.com", name="Spam")
    decide(site, "spam@gmail.com", "blocked")
    r = login(site, "spam@gmail.com", "long-password")
    assert r.status_code == 403 and "not approved" in r.json()["detail"]
    assert ask(site, "spam@gmail.com").status_code == 403                             # cannot just ask again


def test_request_can_name_a_department(site):
    boss(site)
    dept = site.post("/api/admin/departments", json={"name": "Physics", "code": "PH"}).json()["id"]
    site.post("/api/auth/logout")
    site.cookies.clear()
    ask(site, "phy@uni.edu", name="Phy", department_id=dept)
    boss(site)
    assert users(site)["phy@uni.edu"]["department"]["code"] == "PH"


def test_nobody_can_take_over_an_existing_account(site):
    ask(site, "ana@gmail.com", "ana-password")
    decide(site, "ana@gmail.com", "active")
    r = ask(site, "ana@gmail.com", "attacker-password", "Mallory")       # someone else asks with Ana's address
    assert r.status_code == 409
    assert login(site, "ana@gmail.com", "attacker-password").status_code == 403
    assert login(site, "ana@gmail.com", "ana-password").status_code == 200


def test_admin_comes_from_the_admin_list_not_from_a_picker(site):
    r = ask(site, "boss@uni.edu", "boss-password", "Boss")
    assert r.json()["status"] == "active" and r.json()["user"]["role"] == "admin"
    site.post("/api/auth/logout")
    ask(site, "student@uni.edu", "student-pass", "Stu")
    decide(site, "student@uni.edu", "active")
    assert login(site, "student@uni.edu", "student-pass").json()["role"] == "student"


def test_wrong_passwords_are_throttled(site):
    ask(site, "ana@gmail.com", "ana-password")
    decide(site, "ana@gmail.com", "active")
    codes = [login(site, "ana@gmail.com", "guess-guess").status_code for _ in range(routes_auth.MAX_KEY_FAILURES + 1)]
    assert codes[:routes_auth.MAX_KEY_FAILURES] == [403] * routes_auth.MAX_KEY_FAILURES and codes[-1] == 429
    assert login(site, "ana@gmail.com", "ana-password").status_code == 429   # even the right one while throttled


def test_access_requests_are_limited_per_address(site):
    codes = [ask(site, f"p{i}@gmail.com", name=f"P{i}").status_code for i in range(routes_auth.MAX_ACCESS_REQUESTS + 1)]
    assert codes[-1] == 429 and codes[:-1] == [200] * routes_auth.MAX_ACCESS_REQUESTS


def test_after_a_password_reset_the_new_password_needs_approval_again(site):
    ask(site, "ana@gmail.com", "old-password")
    decide(site, "ana@gmail.com", "active")
    boss(site)
    ana = users(site)["ana@gmail.com"]
    assert site.patch(f"/api/admin/users/{ana['id']}", json={"reset_password": True}).json()["sign_in"] == ""
    site.post("/api/auth/logout")
    site.cookies.clear()
    assert login(site, "ana@gmail.com", "old-password").status_code == 403              # old one is gone
    assert ask(site, "ana@gmail.com", "new-password").json()["status"] == "pending"
    decide(site, "ana@gmail.com", "active")
    assert login(site, "ana@gmail.com", "new-password").status_code == 200


def test_google_accounts_cannot_be_claimed_by_a_request(site):
    with site.app_ctx.session() as db:
        db.add(User(email="gina@uni.edu", name="Gina", role="student", status="active", password_hash=GOOGLE_ONLY))
        db.commit()
    r = ask(site, "gina@uni.edu", "whatever-pass", "Not Gina")
    assert r.status_code == 403 and "Google" in r.json()["detail"]
    assert login(site, "gina@uni.edu", "whatever-pass").status_code == 403


def test_password_sign_in_is_off_on_a_normal_server(client):
    assert client.get("/api/auth/config").json()["password_login"] is False
    assert login(client, "x@uni.edu", "long-password").status_code == 404
    assert ask(client, "x@uni.edu").status_code == 404


def test_public_site_has_no_pretend_payments(site):
    """The demo payment page would hand out free credits on a real site: it is off there."""
    boss(site)
    assert site.get("/api/wallet").json()["can_buy"] is False
    r = site.post("/api/wallet/topup", json={"amount": 100})
    assert r.status_code == 403 and "manager" in r.json()["detail"]
