"""Reverse tunnel: a browser reaches a session on a lab PC THROUGH the server.

  browser --HTTPS--> server  /s/<booking>/...  ==(the agent's own outbound WebSocket)==>  agent --> 127.0.0.1:<port>

The lab PC never accepts an inbound connection, so it works behind any campus firewall and
from outside the university. Only the owner of a running booking may use its URL.

Wire format (JSON text frames, bodies base64):
  server -> agent  {"t":"req", id, port, method, path, headers, body}
                   {"t":"wsopen", id, port, path, headers, subprotocols}
                   {"t":"wsmsg", id, bin, data}      {"t":"wsclose", id}
  agent -> server  {"t":"res", id, status, headers, body}
                   {"t":"wsopened", id, subprotocol} {"t":"wsmsg", id, bin, data}  {"t":"wsclose", id}
"""
from __future__ import annotations

import asyncio
import base64
import html
import json
import logging
import time
from typing import Optional, Union
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse
from sqlalchemy import select
from starlette.responses import Response

from . import presence
from .models import Booking, Node
from .security import SESSION_COOKIE, hash_token, read_session_token

log = logging.getLogger("campusgpu.tunnel")

HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
              "transfer-encoding", "upgrade", "content-length", "host"}
WS_HEADERS = {"sec-websocket-key", "sec-websocket-version", "sec-websocket-extensions", "sec-websocket-protocol"}
MAX_BODY = 64 * 1024 * 1024
REQUEST_TIMEOUT = 120.0
CACHE_SECONDS = 5.0


class AgentTunnel:
    def __init__(self, node_id: int, ws: WebSocket):
        self.node_id, self.ws = node_id, ws
        self.pending: dict[int, asyncio.Future] = {}
        self.streams: dict[int, asyncio.Queue] = {}
        self.counter = 0
        self.lock = asyncio.Lock()
        self.closed = False

    def _next(self) -> int:
        self.counter += 1
        return self.counter

    async def send(self, msg: dict) -> None:
        if self.closed:
            raise ConnectionError("tunnel closed")
        async with self.lock:
            await self.ws.send_text(json.dumps(msg))

    async def request(self, port: int, method: str, path: str, headers: list, body: bytes) -> dict:
        rid = self._next()
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        try:
            await self.send({"t": "req", "id": rid, "port": port, "method": method, "path": path, "headers": headers,
                             "body": base64.b64encode(body).decode()})
            return await asyncio.wait_for(fut, REQUEST_TIMEOUT)
        finally:
            self.pending.pop(rid, None)

    async def open_ws(self, port: int, path: str, headers: list, subprotocols: list[str]):
        sid = self._next()
        queue: asyncio.Queue = asyncio.Queue()
        self.streams[sid] = queue
        await self.send({"t": "wsopen", "id": sid, "port": port, "path": path, "headers": headers,
                         "subprotocols": subprotocols})
        first = await asyncio.wait_for(queue.get(), 30)
        return sid, queue, first

    def dispatch(self, msg: dict) -> None:
        kind = msg.get("t")
        if kind == "res":
            fut = self.pending.get(msg.get("id"))
            if fut is not None and not fut.done():
                fut.set_result(msg)
        elif kind in ("wsopened", "wsmsg", "wsclose"):
            queue = self.streams.get(msg.get("id"))
            if queue is not None:
                queue.put_nowait(msg)

    def fail_all(self) -> None:
        self.closed = True
        for fut in self.pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("tunnel closed"))
        for queue in self.streams.values():
            queue.put_nowait({"t": "wsclose", "code": 1012})


class TunnelHub:
    def __init__(self) -> None:
        self.tunnels: dict[int, AgentTunnel] = {}
        self._cache: dict[tuple[str, str], tuple[float, tuple[int, int]]] = {}

    def connected(self, node_id: int) -> bool:
        t = self.tunnels.get(node_id)
        return bool(t and not t.closed)

    def get(self, node_id: int) -> Optional[AgentTunnel]:
        t = self.tunnels.get(node_id)
        return t if t and not t.closed else None


router = APIRouter(include_in_schema=False)


def _node_for_token(ctx, token: str) -> Optional[int]:
    if not token:
        return None
    with ctx.session(readonly=True) as db:
        node = db.scalar(select(Node).where(Node.token_hash == hash_token(token)))
        return node.id if node else None


def _lookup(ctx, cookie: Optional[str], booking_id: str) -> Union[str, tuple[int, int]]:
    uid = read_session_token(cookie, ctx.settings.secret_key) if cookie else None
    if not uid:
        return "login"
    with ctx.session(readonly=True) as db:
        b = db.get(Booking, booking_id)
        if b is None or b.user_id != uid:
            return "missing"
        if b.status != "running" or not b.port or b.node_id is None:
            return "not_running"
        return b.node_id, b.port


async def _target(ctx, cookie: Optional[str], booking_id: str) -> Union[str, tuple[int, int]]:
    hub: TunnelHub = ctx.tunnel
    key = (booking_id, cookie or "")
    hit = hub._cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    result = await run_in_threadpool(_lookup, ctx, cookie, booking_id)
    if not isinstance(result, str):
        hub._cache[key] = (time.monotonic() + CACHE_SECONDS, result)
    return result


def _strip_portal_cookie(value: str) -> str:
    parts = [p for p in value.split(";") if p.strip() and not p.strip().startswith(SESSION_COOKIE + "=")]
    return ";".join(parts).strip()


def _to_local(url: str, port: int) -> str:
    try:
        parts = urlsplit(url)
        return urlunsplit(("http", f"127.0.0.1:{port}", parts.path, parts.query, parts.fragment))
    except ValueError:
        return url


def _forward_headers(headers, port: int, client: str, scheme: str, ws: bool = False) -> list[list[str]]:
    out: list[list[str]] = []
    for k, v in headers.items():
        lk = k.lower()
        if lk in HOP_BY_HOP or lk == "accept-encoding" or (ws and lk in WS_HEADERS):
            continue
        if lk == "cookie":
            v = _strip_portal_cookie(v)
            if not v:
                continue
        if lk in ("origin", "referer"):
            v = _to_local(v, port)
        out.append([lk, v])
    out += [["host", f"127.0.0.1:{port}"], ["accept-encoding", "identity"],
            ["x-forwarded-for", client], ["x-forwarded-proto", scheme]]
    return out


def _page(status: int, title: str, text: str) -> HTMLResponse:
    html = (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>{title}</title><body style='font-family:system-ui,sans-serif;max-width:36rem;margin:15vh auto;"
            f"padding:0 16px;line-height:1.5'><h1 style='font-size:1.5rem'>{title}</h1><p>{text}</p>"
            f"<p><a href='/sessions'>Back to your sessions</a></p></body>")
    return HTMLResponse(html, status_code=status)


ERRORS = {
    "login": (401, "Sign in first", "Open this session from CampusGPU after signing in."),
    "missing": (404, "Session not found", "This session does not exist or belongs to someone else."),
    "not_running": (409, "Session is not running", "The session has not started yet or has already ended."),
}


async def _presence(ctx, booking_id: str, action: bool) -> None:
    """The owner reached their session: they are there (presence.py). Never breaks the request."""
    try:
        await run_in_threadpool(presence.record, ctx, booking_id, action)
    except Exception:  # noqa: BLE001
        log.exception("presence update failed for %s", booking_id)


async def _presence_write(ctx, booking_id: str) -> None:
    try:
        await run_in_threadpool(presence.write, ctx, booking_id, True)
    except Exception:  # noqa: BLE001
        log.exception("presence update failed for %s", booking_id)


def _is_html(headers: list) -> bool:
    return any(str(k).lower() == "content-type" and "text/html" in str(v).lower() for k, v in headers)


def _with_session_bar(content: bytes, booking_id: str) -> bytes:
    """Add the CampusGPU bar (time left, idle warnings) to JupyterLab's own pages."""
    tag = f'<script src="/campusgpu-session.js" data-booking="{html.escape(booking_id)}" defer></script>'.encode()
    head = content.find(b"</head>")
    if head < 0 or b"campusgpu-session.js" in content:
        return content
    return content[:head] + tag + content[head:]


@router.get("/campusgpu-session.js")
def session_bar_script():
    return PlainTextResponse(SESSION_BAR_JS, media_type="application/javascript",
                             headers={"Cache-Control": "public, max-age=300"})


@router.websocket("/api/agent/tunnel")
async def agent_tunnel(ws: WebSocket):
    ctx = ws.app.state.ctx
    auth = ws.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    node_id = await run_in_threadpool(_node_for_token, ctx, token)
    if node_id is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    hub: TunnelHub = ctx.tunnel
    previous = hub.tunnels.get(node_id)
    if previous is not None:
        previous.fail_all()
    tunnel = AgentTunnel(node_id, ws)
    hub.tunnels[node_id] = tunnel
    log.info("tunnel up for node %s", node_id)
    try:
        while True:
            tunnel.dispatch(json.loads(await ws.receive_text()))
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        log.exception("tunnel for node %s failed", node_id)
    finally:
        tunnel.fail_all()
        if hub.tunnels.get(node_id) is tunnel:
            del hub.tunnels[node_id]
        log.info("tunnel down for node %s", node_id)


@router.api_route("/s/{booking_id}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
async def proxy_http(booking_id: str, path: str, request: Request):
    ctx = request.app.state.ctx
    target = await _target(ctx, request.cookies.get(SESSION_COOKIE), booking_id)
    if isinstance(target, str):
        return _page(*ERRORS[target])
    node_id, port = target
    await _presence(ctx, booking_id, request.method in presence.MUTATING)
    tunnel = ctx.tunnel.get(node_id)
    if tunnel is None:
        return _page(502, "Lab PC not reachable", "The lab PC running this session is not connected right now. Try again in a minute.")
    body = await request.body()
    if len(body) > MAX_BODY:
        return _page(413, "Too large", "That upload is too large to send through the session link.")
    full = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    headers = _forward_headers(request.headers, port, request.client.host if request.client else "", request.url.scheme)
    try:
        res = await tunnel.request(port, request.method, full, headers, body)
    except asyncio.TimeoutError:
        return _page(504, "The session did not answer", "The lab PC took too long to respond.")
    except ConnectionError:
        return _page(502, "Lab PC not reachable", "The connection to the lab PC dropped. Try again in a minute.")
    content = base64.b64decode(res.get("body", ""))
    status = int(res.get("status", 502))
    if request.method == "GET" and status == 200 and _is_html(res.get("headers", [])):
        content = _with_session_bar(content, booking_id)
    response = Response(content=content, status_code=status)
    for k, v in res.get("headers", []):
        lk = k.lower()
        if lk in HOP_BY_HOP or lk == "content-encoding":
            continue
        if lk == "location" and v.startswith(f"http://127.0.0.1:{port}"):
            v = v[len(f"http://127.0.0.1:{port}"):] or "/"
        response.raw_headers.append((lk.encode("latin-1"), v.encode("latin-1", "replace")))
    return response


@router.websocket("/s/{booking_id}/{path:path}")
async def proxy_ws(ws: WebSocket, booking_id: str, path: str):
    ctx = ws.app.state.ctx
    target = await _target(ctx, ws.cookies.get(SESSION_COOKIE), booking_id)
    if isinstance(target, str):
        await ws.close(code=4403)
        return
    node_id, port = target
    await _presence(ctx, booking_id, False)
    tunnel = ctx.tunnel.get(node_id)
    if tunnel is None:
        await ws.close(code=1013)
        return
    full = ws.url.path + (f"?{ws.url.query}" if ws.url.query else "")
    protocols = [p.strip() for p in ws.headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
    headers = _forward_headers(ws.headers, port, ws.client.host if ws.client else "", "http", ws=True)
    try:
        sid, queue, first = await tunnel.open_ws(port, full, headers, protocols)
    except (asyncio.TimeoutError, ConnectionError):
        await ws.close(code=1011)
        return
    if first.get("t") != "wsopened":
        tunnel.streams.pop(sid, None)
        await ws.close(code=1011)
        return
    await ws.accept(subprotocol=first.get("subprotocol") or None)

    async def browser_to_agent():
        while True:
            m = await ws.receive()
            if m["type"] == "websocket.disconnect":
                return
            if m.get("text") is not None:
                data, binary = m["text"].encode("utf-8"), False
            else:
                data, binary = m.get("bytes") or b"", True
            if presence.is_user_action_frame(data) and ctx.presence.due(booking_id, True):
                asyncio.get_running_loop().create_task(_presence_write(ctx, booking_id))
            await tunnel.send({"t": "wsmsg", "id": sid, "bin": binary, "data": base64.b64encode(data).decode()})

    async def agent_to_browser():
        while True:
            m = await queue.get()
            if m.get("t") == "wsclose":
                return
            data = base64.b64decode(m.get("data", ""))
            if m.get("bin"):
                await ws.send_bytes(data)
            else:
                await ws.send_text(data.decode("utf-8", "replace"))

    tasks = [asyncio.create_task(browser_to_agent()), asyncio.create_task(agent_to_browser())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        tunnel.streams.pop(sid, None)
        try:
            await tunnel.send({"t": "wsclose", "id": sid})
        except ConnectionError:
            pass
        try:
            await ws.close()
        except RuntimeError:
            pass


# The bar shown at the bottom of a JupyterLab page opened through CampusGPU (time left, idle and
# no-show warnings, "I'm still here"). Plain JavaScript, no library: it asks the portal API (same
# site, same sign-in) about the booking every 20 seconds.
SESSION_BAR_JS = r"""(function () {
  var me = document.currentScript, id = me && me.getAttribute("data-booking");
  if (!id || window.__campusgpuBar) return;
  window.__campusgpuBar = true;
  var bar = document.createElement("div"), text = document.createElement("span"), act = document.createElement("button");
  var link = document.createElement("a"), hide = document.createElement("button"), hidden = false, last = null, wasUrgent = false;
  bar.setAttribute("role", "status");
  bar.style.cssText = "position:fixed;right:12px;bottom:12px;z-index:2147483647;display:flex;gap:10px;align-items:center;" +
    "font:13px/1.35 system-ui,-apple-system,'Segoe UI',sans-serif;background:#0f3b34;color:#fff;padding:7px 8px 7px 12px;" +
    "border-radius:10px;box-shadow:0 4px 16px rgba(0,0,0,.25);max-width:min(560px,calc(100vw - 24px))";
  act.type = "button";
  act.style.cssText = "font:inherit;font-weight:600;border:0;border-radius:7px;padding:5px 10px;cursor:pointer;background:#f2a93b;color:#1d1d1b;white-space:nowrap";
  link.style.cssText = "color:#fff;text-decoration:underline;white-space:nowrap";
  link.target = "_blank"; link.rel = "noopener"; link.href = "/sessions/" + encodeURIComponent(id);
  hide.type = "button"; hide.textContent = "×"; hide.title = "Hide"; hide.setAttribute("aria-label", "Hide the CampusGPU bar");
  hide.style.cssText = "font:18px/1 system-ui;border:0;background:transparent;color:#fff;cursor:pointer;padding:2px 6px";
  bar.appendChild(text); bar.appendChild(act); bar.appendChild(link); bar.appendChild(hide);
  hide.onclick = function () { hidden = true; bar.style.display = "none"; };
  function at(iso) { return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); }
  function left(iso) { return Math.max(0, Math.round((new Date(iso).getTime() - Date.now()) / 60000)); }
  function dur(m) { return m < 60 ? m + " min" : Math.floor(m / 60) + " h" + (m % 60 ? " " + (m % 60) + " min" : ""); }
  function render(b) {
    last = b;
    var urgent = false;
    act.style.display = "none"; link.style.display = "";
    if (b.status !== "running") {
      text.textContent = "This CampusGPU session has ended. Your files are on CampusGPU as results.";
      link.textContent = "Open results"; urgent = true;
    } else if (b.idle_release_at) {
      text.textContent = "Nothing has happened here for a while. The GPU goes back to the pool at " + at(b.idle_release_at) + ".";
      act.textContent = "I'm still here"; act.style.display = ""; link.style.display = "none"; urgent = true;
    } else {
      var m = left(b.end_at);
      text.textContent = "CampusGPU: " + dur(m) + " left, until " + at(b.end_at) + "." +
        (m <= 10 ? " Save your work now: files in this folder become your results." : "");
      link.textContent = "Add time"; urgent = m <= 10;
    }
    bar.style.background = urgent ? "#7a3d00" : "#0f3b34";
    if (urgent && !wasUrgent) hidden = false;  // a new warning always shows, even after hiding the bar
    wasUrgent = urgent;
    bar.style.display = hidden ? "none" : "flex";
  }
  act.onclick = function () {
    act.disabled = true;
    fetch("/api/bookings/" + encodeURIComponent(id) + "/keepalive", { method: "POST", credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (b) { if (b) render(b); })
      .catch(function () {})
      .then(function () { act.disabled = false; });
  };
  function poll() {
    fetch("/api/bookings/" + encodeURIComponent(id), { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (b) { if (b) render(b); })
      .catch(function () {});
  }
  function start() {
    document.body.appendChild(bar);
    poll();
    setInterval(poll, 20000);
    setInterval(function () { if (last) render(last); }, 30000);
  }
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();
"""
