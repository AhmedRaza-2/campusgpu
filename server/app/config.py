"""Server configuration (environment variables, prefix CGPU_, or server/.env)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="CGPU_", extra="ignore")

    app_name: str = "CampusGPU"
    secret_key: str = "dev-secret-change-me"
    data_dir: str = "./data"
    database_url: str = ""  # empty -> SQLite file inside data_dir
    public_url: str = "http://localhost:8000"
    cookie_secure: bool = False
    web_dist: str = ""  # folder with the built React app (auto-detected when empty)

    # --- identity -----------------------------------------------------
    # A permanent site on the internet: accounts have passwords, a new account needs the invite key
    # (CGPU_DEV_LOGIN_KEY) once, and there is no "try it as" role picker. Admins come from admin_emails.
    public_site: bool = False
    # The pretend payment page ("buy credits", no real money). Handy for demos and tests, but on a
    # real site it would hand out free credits, so it is off on a public site unless set to true.
    demo_payments: Optional[bool] = None
    invite_key: str = ""  # public site: needed once to create an account (falls back to dev_login_key)
    dev_login: bool = False
    # When set, dev login (the "test sign-in") also needs this key. Always set it when the server is
    # reachable from the internet, otherwise anybody could sign in as an admin.
    dev_login_key: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""
    # Comma / newline separated rules. Examples:
    #   @uni.edu.pk            every address at that domain (sub-domains too)
    #   someone@gmail.com      one exact address
    #   regex:\.pgc@gmail\.com$  any regular expression (case-insensitive)
    #   *                      every address (for tests; everybody counts as a university member)
    uni_email_rules: str = ""
    faculty_email_rules: str = ""
    admin_emails: str = ""
    allow_external: bool = False  # False = only university accounts may sign in
    auto_approve_external: bool = False
    external_requires_isolation: bool = True

    # --- cluster behaviour -------------------------------------------
    offline_after_seconds: int = 20
    node_grace_seconds: int = 45
    start_timeout_seconds: int = 120
    stop_timeout_seconds: int = 90
    heartbeat_interval: int = 5
    controller_interval: float = 2.0
    run_controller: bool = True
    # Requests waiting for the database write lock park a worker thread. The pool must be larger
    # than the number of requests that can wait at once, or the lock holder could not get a thread
    # to finish its request (FastAPI runs dependencies and the endpoint as separate thread hops).
    threadpool_size: int = 400
    max_upload_mb: int = 100
    max_artifact_mb: int = 500

    def data_path(self) -> Path:
        path = Path(self.data_dir).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def db_url(self) -> str:
        if self.database_url:
            return self.database_url
        return "sqlite:///" + (self.data_path() / "campusgpu.db").as_posix()

    @property
    def payments_enabled(self) -> bool:
        return self.demo_payments if self.demo_payments is not None else not self.public_site

    def account_key(self) -> str:
        """The key a new account needs: the invite key on a public site, the test key otherwise."""
        return self.invite_key or self.dev_login_key

    def admin_list(self) -> list[str]:
        return [e.strip().lower() for e in re.split(r"[,\n;\s]+", self.admin_emails) if e.strip()]


def rules_allow_all(rules: str) -> bool:
    return any(r.strip() == "*" for r in re.split(r"[,\n;]+", rules or ""))


def email_matches(email: str, rules: str) -> bool:
    """True if `email` matches any rule in the comma/newline separated `rules` text."""
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        return False
    domain = email.rsplit("@", 1)[1]
    for raw in re.split(r"[,\n;]+", rules or ""):
        rule = raw.strip()
        if not rule:
            continue
        if rule == "*":
            return True
        if rule.lower().startswith("regex:"):
            try:
                if re.search(rule[6:], email, re.IGNORECASE):
                    return True
            except re.error:
                continue
        elif "@" in rule and not rule.startswith("@"):
            if email == rule.lower():
                return True
        else:
            dom = rule.lower().lstrip("*").lstrip(".").lstrip("@")
            if dom and (domain == dom or domain.endswith("." + dom)):
                return True
    return False
