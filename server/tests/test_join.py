"""Test sign-in (allow-all + test key) and the web-based onboarding of lab PCs (/join, /agent/package.zip)."""
import io
import os
import pathlib
import shutil
import subprocess
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import routes_auth, routes_join
from app.config import Settings, email_matches, rules_allow_all
from app.main import create_app
from app.models import Node

from .helpers import FakeAgent, make_user


# ---- allow-all rule ---------------------------------------------------------------------------
def test_star_rule_matches_every_address():
    assert email_matches("anyone@gmail.com", "*")
    assert email_matches("x@y.edu", "@other.edu, *")
    assert not email_matches("not-an-email", "*")
    assert rules_allow_all("@a.edu\n*") and not rules_allow_all("@a.edu, regex:.*")


# ---- test key ---------------------------------------------------------------------------------
@pytest.fixture
def keyed(settings, tmp_path):
    routes_auth._key_failures.clear()
    s = settings.model_copy(update={"dev_login_key": "s3cret-key", "uni_email_rules": "*", "data_dir": str(tmp_path / "keyed")})
    with TestClient(create_app(s)) as c:
        yield c
    routes_auth._key_failures.clear()


def test_dev_login_needs_the_key_when_one_is_set(keyed):
    cfg = keyed.get("/api/auth/config").json()
    assert cfg["dev_login"] and cfg["dev_login_key_required"] and cfg["allow_all"]
    who = {"email": "someone@gmail.com"}
    assert keyed.post("/api/auth/dev-login", json=who).status_code == 403
    assert keyed.post("/api/auth/dev-login", json={**who, "key": "wrong"}).status_code == 403
    ok = keyed.post("/api/auth/dev-login", json={**who, "key": " s3cret-key "})
    assert ok.status_code == 200
    assert ok.json()["role"] == "student"          # allow-all: counts as a university member, not an outsider
    assert keyed.get("/api/me").json()["email"] == "someone@gmail.com"


def test_wrong_keys_are_throttled(keyed):
    body = {"email": "a@gmail.com", "key": "nope"}
    codes = [keyed.post("/api/auth/dev-login", json=body).status_code for _ in range(routes_auth.MAX_KEY_FAILURES + 2)]
    assert codes[:routes_auth.MAX_KEY_FAILURES] == [403] * routes_auth.MAX_KEY_FAILURES
    assert codes[-1] == 429
    # even the right key is refused while throttled: guessing gains nothing
    assert keyed.post("/api/auth/dev-login", json={"email": "a@gmail.com", "key": "s3cret-key"}).status_code == 429


def test_no_key_configured_keeps_dev_login_open(client):
    assert client.get("/api/auth/config").json()["dev_login_key_required"] is False
    assert client.post("/api/auth/dev-login", json={"email": "x@uni.edu"}).status_code == 200


# ---- join endpoints ---------------------------------------------------------------------------
@pytest.fixture
def admin(app):
    return make_user(app, "admin@uni.edu")


def _new_code(admin, **body):
    r = admin.post("/api/admin/enrollment-codes", json={"label": "CS Lab 2", **body})
    assert r.status_code == 200, r.text
    return r.json()


def test_create_code_returns_one_line_setup(admin):
    made = _new_code(admin)
    code = made["code"]
    assert made["server"] == "http://testserver" and made["reach"] == "local-network"
    assert f"http://testserver/join/{code}.ps1" in made["join_command"] and "irm" in made["join_command"]
    assert made["join_file_url"] == f"http://testserver/join/{code}.cmd"
    no_ml = _new_code(admin, install_ml=False)
    assert "ml=0" in no_ml["join_command"] and "ml=0" in no_ml["join_file_url"]


def test_join_script_embeds_server_code_and_lab(admin, client):
    code = _new_code(admin)["code"]
    text = client.get(f"/join/{code}.ps1").text
    assert f"$Code   = '{code}'" in text and "$Server = 'http://testserver'" in text and "$Lab    = 'CS Lab 2'" in text
    assert "$InstallMl = $true" in text and f"http://testserver/join/{code}.ps1" in text
    assert "$InstallMl = $false" in client.get(f"/join/{code}.ps1?ml=0").text
    assert "\r\n" in text


def test_configured_public_url_wins_over_the_address_in_the_browser(settings, tmp_path):
    s = settings.model_copy(update={"public_url": "https://gpu.example.org/", "data_dir": str(tmp_path / "pub")})
    with TestClient(create_app(s)) as c:
        c.post("/api/auth/dev-login", json={"email": "admin@uni.edu"})
        made = c.post("/api/admin/enrollment-codes", json={}).json()
        assert made["server"] == "https://gpu.example.org" and made["reach"] == "internet"
        assert "$Server = 'https://gpu.example.org'" in c.get(f"/join/{made['code']}.ps1").text


def test_join_script_is_not_injectable(admin, client):
    code = _new_code(admin, label="x'; Remove-Item C:\\ -Recurse; '")["code"]
    text = client.get(f"/join/{code}.ps1").text
    assert "x''; Remove-Item" in text                # the quote is doubled, so it stays inside the string
    assert client.get("/join/ABC'$(calc).ps1").text.count("not valid") == 1


def test_unknown_or_used_code_gets_a_friendly_script_not_an_error(admin, client):
    assert "not valid any more" in client.get("/join/NOSUCHCODE.ps1").text
    assert client.get("/join/NOSUCHCODE.cmd").status_code == 404
    code = _new_code(admin)["code"]
    assert client.post("/api/agent/register", json={"code": code, "name": "pc"}).status_code == 200
    assert "not valid any more" in client.get(f"/join/{code}.ps1").text


def test_cmd_file_downloads_and_calls_the_script(admin, client):
    code = _new_code(admin)["code"]
    r = client.get(f"/join/{code}.cmd")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert "Join-CampusGPU.cmd" in r.headers["content-disposition"]
    assert f"irm 'http://testserver/join/{code}.ps1' | iex" in r.text and "-Verb RunAs" in r.text


def test_no_admin_link_installs_for_the_user_and_never_asks_for_admin(admin, client):
    made = _new_code(admin, no_admin=True)
    code = made["code"]
    assert made["no_admin"] is True and "admin=0" in made["join_command"] and "admin=0" in made["join_file_url"]
    text = client.get(f"/join/{code}.ps1?admin=0").text
    assert "$NoAdmin = $true" in text and "'-NoService'" in text and "LOCALAPPDATA" in text
    assert f"/join/{code}.ps1?admin=0" in text                         # the script points at itself correctly
    cmd = client.get(f"/join/{code}.cmd?admin=0").text
    assert "RunAs" not in cmd and "net session" not in cmd and f"/join/{code}.ps1?admin=0" in cmd
    both = _new_code(admin, no_admin=True, install_ml=False)
    assert both["join_file_url"].endswith(f"/join/{both['code']}.cmd?ml=0&admin=0")
    assert "$NoAdmin = $false" in client.get(f"/join/{code}.ps1").text  # the normal link still elevates


def test_package_zip_contains_the_agent(client):
    r = client.get("/agent/package.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    for need in ("agent/install_agent.ps1", "agent/requirements.txt", "agent/campusgpu_agent/__main__.py",
                 "agent/campusgpu_agent/agent.py"):
        assert need in names, need
    assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)


def test_code_status_goes_from_waiting_to_connected(admin, client):
    code = _new_code(admin)["code"]
    assert admin.get(f"/api/admin/enrollment-codes/{code}").json()["status"] == "waiting"
    assert admin.get("/api/admin/enrollment-codes/NOPE").status_code == 404
    reg = client.post("/api/agent/register", json={"code": code, "name": "gpu-laptop", "gpu_source": "simulated"}).json()
    st = admin.get(f"/api/admin/enrollment-codes/{code}").json()
    assert st["status"] == "connected" and st["node"]["name"] == "gpu-laptop"
    client.post("/api/agent/heartbeat", headers={"Authorization": f"Bearer {reg['node_token']}"}, json={
        "gpus": [{"index": 0, "uuid": "g0", "name": "NVIDIA RTX A1000 Laptop GPU", "memory_mb": 4096, "util": 0,
                  "mem_used_mb": 0, "temp_c": 40}]})
    st = admin.get(f"/api/admin/enrollment-codes/{code}").json()
    assert st["node"]["gpus"][0]["name"].endswith("A1000 Laptop GPU")


def test_whoami_lets_the_installer_detect_a_token_this_server_does_not_know(admin, client):
    code = _new_code(admin)["code"]
    reg = client.post("/api/agent/register", json={"code": code, "name": "gpu-laptop", "gpu_source": "simulated"}).json()
    ok = client.get("/api/agent/whoami", headers={"Authorization": f"Bearer {reg['node_token']}"})
    assert ok.status_code == 200 and ok.json()["name"] == "gpu-laptop"
    stale = client.get("/api/agent/whoami", headers={"Authorization": "Bearer token-from-another-server"})
    assert stale.status_code == 401   # the installer enrolls again on exactly this answer
    assert client.get("/api/agent/whoami").status_code == 401


def test_installer_reenrolls_when_the_saved_identity_is_stale():
    ps1 = (pathlib.Path(__file__).resolve().parents[2] / "agent" / "install_agent.ps1").read_text(encoding="utf-8")
    assert "/api/agent/whoami" in ps1 and "enrolling again" in ps1


def test_students_cannot_create_codes_or_read_status(app, admin):
    code = _new_code(admin)["code"]
    student = make_user(app, "stu@uni.edu")
    assert student.post("/api/admin/enrollment-codes", json={}).status_code == 403
    assert student.get(f"/api/admin/enrollment-codes/{code}").status_code == 403


@pytest.mark.parametrize("url,expected", [
    ("http://localhost:8000", "this-computer"), ("http://127.0.0.1:8000", "this-computer"),
    ("http://192.168.1.20:8000", "local-network"), ("http://labserver:8000", "local-network"),
    ("https://abc-def.trycloudflare.com", "internet"), ("http://8.8.8.8", "internet"),
])
def test_reach_classification(url, expected):
    assert routes_join.reach_of(url) == expected


# ---- the PowerShell must at least parse -------------------------------------------------------
_WINPS = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh") or (_WINPS if os.path.isfile(_WINPS) else None)


def _parse_errors(path) -> str:
    cmd = ("$e = $null; $t = $null; [System.Management.Automation.Language.Parser]::ParseFile("
           f"'{path}', [ref]$t, [ref]$e) | Out-Null; if ($e) {{ $e | ForEach-Object {{ $_.Message + ' @' + $_.Extent.StartLineNumber }} }}")
    out = subprocess.run([POWERSHELL, "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=60)
    return out.stdout.strip()


@pytest.mark.skipif(POWERSHELL is None, reason="PowerShell not available")
def test_powershell_scripts_parse(admin, client, tmp_path):
    code = _new_code(admin)["code"]
    generated = tmp_path / "join.ps1"
    generated.write_bytes(client.get(f"/join/{code}.ps1").content)
    invalid = tmp_path / "invalid.ps1"
    invalid.write_bytes(client.get("/join/NOSUCHCODE.ps1").content)
    no_admin = tmp_path / "noadmin.ps1"
    no_admin.write_bytes(client.get(f"/join/{code}.ps1?admin=0").content)
    update = tmp_path / "update.ps1"
    update.write_bytes(client.get("/agent/update.ps1").content)
    for path in (generated, invalid, no_admin, update, routes_join.AGENT_DIR / "install_agent.ps1", routes_join.AGENT_DIR / "uninstall_agent.ps1"):
        assert _parse_errors(path) == "", path


# ---- updates: the portal knows which PCs run older agent code -------------------------------------
def test_update_scripts_point_at_this_server(client):
    ps1 = client.get("/agent/update.ps1").text
    assert "$Server = 'http://testserver'" in ps1 and "/agent/package.zip" in ps1
    assert client.get("/agent/update.ps1").content.count(b"\r\n") > 10      # Windows line endings
    cmd = client.get("/agent/update.cmd")
    assert cmd.headers["content-disposition"].endswith('filename="Update-CampusGPU.cmd"')
    assert "irm 'http://testserver/agent/update.ps1' | iex" in cmd.text


def test_outdated_agents_are_flagged_for_their_owner(app, client, ctx):
    import campusgpu_agent
    from app import agent_build
    assert campusgpu_agent.build_id() == agent_build.current_build()        # same fingerprint on both sides
    owner = make_user(app, "owner@uni.edu")
    owner_id = owner.get("/api/me").json()["id"]
    current = FakeAgent(client, ctx, "new-pc")
    old = FakeAgent(client, ctx, "old-pc")
    for agent, version in ((current, campusgpu_agent.full_version()), (old, "1.0.0")):
        with ctx.session() as db:
            node = db.get(Node, agent.node_id)
            node.owner_id, node.agent_version = owner_id, version
            db.commit()
    nodes = {n["name"]: n for n in owner.get("/api/share/nodes").json()}
    assert nodes["new-pc"]["agent_outdated"] is False and nodes["old-pc"]["agent_outdated"] is True
    info = owner.get("/api/share/info").json()
    assert info["update_command"].endswith("irm 'http://testserver/agent/update.ps1' | iex\"")
    assert agent_build.is_outdated("") is False                                # unknown: never nag
