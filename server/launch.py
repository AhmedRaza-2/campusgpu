"""One-command start for tests and small trials.

    python server/launch.py              # this PC only (plus the local network)
    python server/launch.py --tunnel     # plus a public https address: lab PCs and users anywhere can reach it

What it does for you:
  * runs the server with the test sign-in turned on, protected by a random TEST KEY (the key is the only
    thing that keeps strangers from signing in as admin when the address is public);
  * lets every email address in (CGPU_UNI_EMAIL_RULES=*) so you do not need the university pattern yet;
  * with --tunnel: downloads cloudflared once, opens a free Cloudflare "quick tunnel" and uses its
    https address as the public address (agents only ever connect OUT to it, so no router or
    firewall settings are needed on either side);
  * prints the links to open.

Real deployments use run.py with a proper .env (see docs/DEPLOYMENT.md): Google sign-in, no test key.
"""
from __future__ import annotations

import argparse
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
ROOT = SERVER_DIR.parent
CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
# cloudflared also prints https://api.trycloudflare.com (its own API endpoint) while requesting a
# tunnel, so that name must never be taken for the tunnel address.
TUNNEL_RE = re.compile(r"https://(?!api\.)[a-z0-9][a-z0-9-]*\.trycloudflare\.com")


def find_cloudflared() -> str | None:
    on_path = shutil.which("cloudflared")
    if on_path:
        return on_path
    local = ROOT / "tools" / "bin" / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
    return str(local) if local.is_file() else None


def download_cloudflared() -> str | None:
    if os.name != "nt":
        print("cloudflared is not installed. Install it from https://developers.cloudflare.com/cloudflare-one/"
              "connections/connect-networks/downloads/ and run again.")
        return None
    target = ROOT / "tools" / "bin" / "cloudflared.exe"
    target.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading cloudflared (one time, about 40 MB) to {target} ...")
    tmp = target.with_suffix(".part")
    try:
        with urllib.request.urlopen(CLOUDFLARED_URL, timeout=60) as r, open(tmp, "wb") as fh:
            shutil.copyfileobj(r, fh)
        tmp.replace(target)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        print(f"Could not download cloudflared ({exc}). Install it with: winget install Cloudflare.cloudflared")
        return None
    return str(target)


def start_tunnel(port: int, data_dir: Path) -> tuple[subprocess.Popen, str] | None:
    exe = find_cloudflared() or download_cloudflared()
    if not exe:
        return None
    log = open(data_dir / "tunnel.log", "w", encoding="utf-8")
    proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    found: list[str] = []

    def pump() -> None:  # keep draining the pipe, or cloudflared would block on a full buffer
        for line in proc.stdout or []:
            log.write(line)
            log.flush()
            m = TUNNEL_RE.search(line)
            if m and not found:
                found.append(m.group(0))

    threading.Thread(target=pump, daemon=True).start()
    deadline = time.time() + 60
    while time.time() < deadline and not found and proc.poll() is None:
        time.sleep(0.3)
    if not found:
        proc.terminate()
        print(f"The tunnel did not start. Details: {data_dir / 'tunnel.log'}")
        print("Usual causes: no internet, or a firewall/proxy blocking Cloudflare (port 7844 and "
              "api.trycloudflare.com). Try another network or a phone hotspot.")
        return None
    return proc, found[0]


def test_key(data_dir: Path) -> str:
    path = data_dir / "test_key.txt"
    if not path.exists():
        path.write_text(secrets.token_urlsafe(12))
    return path.read_text().strip()


def wait_and_open(local_url: str, open_url: str) -> None:
    import httpx
    for _ in range(100):
        try:
            if httpx.get(local_url + "/api/health", timeout=2).status_code == 200:
                webbrowser.open(open_url)
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.3)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--host", default="", help="default: 127.0.0.1 with --tunnel, else 0.0.0.0")
    p.add_argument("--tunnel", action="store_true", help="open a public https address with a Cloudflare quick tunnel")
    p.add_argument("--admin", default="", help="comma separated admin email addresses (optional)")
    p.add_argument("--only-listed", action="store_true", help="do not let every email in (keep CGPU_UNI_EMAIL_RULES)")
    p.add_argument("--no-browser", action="store_true")
    a = p.parse_args()

    os.chdir(SERVER_DIR)  # so ./data and .env are where run.py would use them
    sys.path.insert(0, str(SERVER_DIR))
    data_dir = Path(os.environ.get("CGPU_DATA_DIR", "./data")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    key = test_key(data_dir)

    tunnel = None
    public = f"http://localhost:{a.port}"
    if a.tunnel:
        print("Opening the public tunnel ...")
        tunnel = start_tunnel(a.port, data_dir)
        if tunnel is None:
            print("Continuing without a tunnel: only this PC and the local network can reach the server.")
        else:
            public = tunnel[1]

    env = os.environ
    env["CGPU_PUBLIC_URL"] = public
    env["CGPU_DEV_LOGIN"] = "true"
    env["CGPU_DEV_LOGIN_KEY"] = key
    if not a.only_listed:
        env["CGPU_UNI_EMAIL_RULES"] = "*"
    if a.admin:
        env["CGPU_ADMIN_EMAILS"] = a.admin
    if public.startswith("https://"):
        env["CGPU_COOKIE_SECURE"] = "true"
    (data_dir / "server-url.txt").write_text(public)

    link = f"{public}/?key={key}"
    line = "=" * 74
    print(f"\n{line}\n  CampusGPU test server\n{line}")
    print(f"  Open this link (sign in with any email; the key is filled in for you):\n\n      {link}\n")
    print(f"  Test key : {key}   (people without it cannot sign in)")
    print(f"  Address  : {public}" + ("   (changes every time this window is restarted)" if tunnel else ""))
    print("  Add a GPU PC: sign in as 'Lab admin' > Admin > Lab PCs > Add a lab PC, then follow the steps")
    print("                on the PC that has the GPU.")
    print(f"  Stop     : press Ctrl+C in this window\n{line}\n")

    host = a.host or ("127.0.0.1" if tunnel else "0.0.0.0")
    if not a.no_browser:
        threading.Thread(target=wait_and_open, args=(f"http://127.0.0.1:{a.port}", link), daemon=True).start()
    try:
        import uvicorn
        uvicorn.run("app.main:create_app", factory=True, host=host, port=a.port, log_level="info",
                    ws_ping_interval=20, ws_ping_timeout=20, proxy_headers=True, forwarded_allow_ips="*")
    finally:
        if tunnel:
            tunnel[0].terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
