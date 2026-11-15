"""Public site sign-in: passwords, the invite key, no impersonation, no role picker, admin reset."""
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


def login(c, email, password, key=""):
    return c.post("/api/auth/password-login", json={"email": email, "password": password, "key": key})


def test_config_shows_password_sign_in_and_hides_dev_login(site):
    cfg = site.get("/api/auth/config").json()
    assert cfg["password_login"] and cfg["invite_key_required"] and not cfg["dev_login"]
    # the old test sign-in with a role picker is closed on a public site, even with the right key
    assert site.post("/api/auth/dev-login", json={"email": "x@a.com", "role": "admin", "key": "invite-123"}).status_code == 404


def test_new_account_needs_the_invite_key_then_only_the_password(site):
    assert login(site, "ana@gmail.com", "long-password").status_code == 403            # no key
    assert login(site, "ana@gmail.com", "long-password", "wrong").status_code == 403   # wrong key
    assert login(site, "ana@gmail.com", "short", "invite-123").status_code == 400      # too short
    ok = login(site, "Ana@Gmail.com ", "long-password", "invite-123")
    assert ok.status_code == 200 and ok.json()["email"] == "ana@gmail.com" and ok.json()["sign_in"] == "password"
    site.post("/api/auth/logout")
    assert login(site, "ana@gmail.com", "long-password").status_code == 200            # key not needed any more
    assert site.get("/api/me").json()["email"] == "ana@gmail.com"


def test_nobody_can_take_over_an_existing_account(site):
    assert login(site, "ana@gmail.com", "ana-password", "invite-123").status_code == 200
    site.post("/api/auth/logout")
    site.cookies.clear()
    # someone else with the invite key types Ana's address with their own password
    r = login(site, "ana@gmail.com", "attacker-password", "invite-123")
    assert r.status_code == 403
    assert site.get("/api/me").status_code == 401


def test_admin_comes_from_the_admin_list_not_from_a_picker(site):
    assert login(site, "boss@uni.edu", "boss-password", "invite-123").json()["role"] == "admin"
    site.post("/api/auth/logout")
    assert login(site, "student@uni.edu", "student-pass", "invite-123").json()["role"] == "student"


def test_wrong_passwords_are_throttled(site):
    login(site, "ana@gmail.com", "ana-password", "invite-123")
    site.post("/api/auth/logout")
    codes = [login(site, "ana@gmail.com", "guess-guess").status_code for _ in range(routes_auth.MAX_KEY_FAILURES + 1)]
    assert codes[:routes_auth.MAX_KEY_FAILURES] == [403] * routes_auth.MAX_KEY_FAILURES and codes[-1] == 429
    assert login(site, "ana@gmail.com", "ana-password").status_code == 429   # even the right one while throttled


def test_admin_reset_lets_the_user_choose_a_new_password_with_the_key(site):
    login(site, "ana@gmail.com", "old-password", "invite-123")
    site.post("/api/auth/logout")
    login(site, "boss@uni.edu", "boss-password", "invite-123")
    ana = next(u for u in site.get("/api/admin/users").json() if u["email"] == "ana@gmail.com")
    assert site.patch(f"/api/admin/users/{ana['id']}", json={"reset_password": True}).json()["sign_in"] == ""
    site.post("/api/auth/logout")
    assert login(site, "ana@gmail.com", "old-password").status_code == 403              # old one is gone
    assert login(site, "ana@gmail.com", "new-password", "invite-123").status_code == 200
    site.post("/api/auth/logout")
    assert login(site, "ana@gmail.com", "new-password").status_code == 200


def test_google_accounts_cannot_be_claimed_with_the_invite_key(site):
    with site.app_ctx.session() as db:
        db.add(User(email="gina@uni.edu", name="Gina", role="student", status="active", password_hash=GOOGLE_ONLY))
        db.commit()
    r = login(site, "gina@uni.edu", "whatever-pass", "invite-123")
    assert r.status_code == 403 and "Google" in r.json()["detail"]


def test_password_sign_in_is_off_on_a_normal_server(client):
    assert client.get("/api/auth/config").json()["password_login"] is False
    assert login(client, "x@uni.edu", "long-password").status_code == 404
