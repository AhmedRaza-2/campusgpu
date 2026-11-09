"""Screenshot portal pages with headless Edge/Chrome (developer tool for reviewing the UI).

    python tools/shot.py --email ayesha@uni.edu / /book /sessions --out shots
    python tools/shot.py --width 390 --dark /            # phone width, dark mode
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import httpx
import websockets

BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "google-chrome", "chromium", "msedge",
]


def find_browser() -> str:
    for b in BROWSERS:
        if Path(b).is_file() or shutil.which(b):
            return b
    raise SystemExit("No Edge/Chrome found")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CDP:
    def __init__(self, ws):
        self.ws, self.n = ws, 0

    async def call(self, method: str, params: dict | None = None) -> dict:
        self.n += 1
        my = self.n
        await self.ws.send(json.dumps({"id": my, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") == my:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})


async def run(a) -> None:
    base = a.base.rstrip("/")
    token = None
    if a.email:
        r = httpx.post(f"{base}/api/auth/dev-login", json={"email": a.email})
        r.raise_for_status()
        token = r.cookies.get("cgpu_session")
    port = free_port()
    profile = tempfile.mkdtemp(prefix="shot-")
    proc = subprocess.Popen([find_browser(), "--headless=new", "--disable-gpu", "--hide-scrollbars",
                             f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
                             f"--window-size={a.width},{a.height}", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ws_url = None
        for _ in range(60):
            try:
                pages = [t for t in httpx.get(f"http://127.0.0.1:{port}/json/list", timeout=1).json() if t["type"] == "page"]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.25)
        if not ws_url:
            raise SystemExit("browser did not start")
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        async with websockets.connect(ws_url, max_size=64 * 1024 * 1024) as ws:
            cdp = CDP(ws)
            await cdp.call("Page.enable")
            await cdp.call("Network.enable")
            if token:
                await cdp.call("Network.setCookie", {"name": "cgpu_session", "value": token, "url": base})
            await cdp.call("Emulation.setDeviceMetricsOverride", {"width": a.width, "height": a.height,
                                                                  "deviceScaleFactor": 1, "mobile": a.width < 700})
            await cdp.call("Emulation.setEmulatedMedia", {"features": [
                {"name": "prefers-color-scheme", "value": "dark" if a.dark else "light"}]})
            for path in a.paths:
                await cdp.call("Page.navigate", {"url": base + path})
                await asyncio.sleep(a.wait)
                metrics = await cdp.call("Page.getLayoutMetrics")
                size = metrics.get("cssContentSize") or metrics["contentSize"]
                height = min(int(size["height"]), 6000) if a.full else a.height
                shot = await cdp.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": True,
                                                                 "clip": {"x": 0, "y": 0, "width": a.width,
                                                                          "height": height, "scale": 1}})
                name = (path.strip("/").replace("/", "_").replace("?", "_").replace("=", "-") or "home")
                file = out / f"{name}{'-dark' if a.dark else ''}-{a.width}.png"
                file.write_bytes(base64.b64decode(shot["data"]))
                print(file)
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*", default=["/"])
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--email", default="")
    ap.add_argument("--out", default="shots")
    ap.add_argument("--width", type=int, default=1366)
    ap.add_argument("--height", type=int, default=900)
    ap.add_argument("--dark", action="store_true")
    ap.add_argument("--full", action="store_true", help="capture the whole page height")
    ap.add_argument("--wait", type=float, default=2.5)
    asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    main()
