"""Agent side of the reverse tunnel (see server/app/tunnel.py for the wire format).

The agent dials OUT to the server over one WebSocket and relays browser traffic to sessions
(JupyterLab) listening on 127.0.0.1. It only forwards to ports of sessions it is running.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import socket
import ssl
import threading

import httpx
import websockets

from .api import use_ipv6

log = logging.getLogger("campusgpu.tunnel")

SKIP_WS_HEADERS = {"host", "origin", "upgrade", "connection", "sec-websocket-key", "sec-websocket-version",
                   "sec-websocket-extensions", "sec-websocket-protocol"}


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class TunnelClient(threading.Thread):
    def __init__(self, cfg, jobs) -> None:
        super().__init__(name="tunnel", daemon=True)
        self.cfg, self.jobs = cfg, jobs
        self.stop_event = threading.Event()
        self.connected = False
        self._loop = None
        self._ws = None

    def ws_url(self) -> str:
        base = self.cfg.server.rstrip("/")
        if base.startswith("https://"):
            return "wss://" + base[len("https://"):] + "/api/agent/tunnel"
        return "ws://" + base.removeprefix("http://") + "/api/agent/tunnel"

    def run(self) -> None:
        asyncio.run(self._main())

    def stop(self) -> None:
        """Close the tunnel now (also when it is idle) and do not reconnect."""
        self.stop_event.set()
        loop, ws = self._loop, self._ws
        if loop is not None and ws is not None:
            try:
                asyncio.run_coroutine_threadsafe(ws.close(), loop)
            except RuntimeError:
                pass

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        delay, last_error = 1.0, ""
        while not self.stop_event.is_set():
            try:
                extra = {} if use_ipv6() else {"family": socket.AF_INET}   # see api.transport()
                if self.ws_url().startswith("wss://") and not self.cfg.verify_tls:  # --insecure: self-signed certificate
                    ctx = ssl.create_default_context()
                    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
                    extra["ssl"] = ctx
                async with websockets.connect(self.ws_url(), additional_headers={"Authorization": f"Bearer {self.cfg.node_token}"},
                                              max_size=None, ping_interval=20, ping_timeout=20, open_timeout=30, **extra) as ws:
                    self._ws = ws
                    self.connected, delay, last_error = True, 1.0, ""
                    log.info("session tunnel connected")
                    await self._serve(ws)
            except Exception as exc:  # noqa: BLE001
                msg = f"{type(exc).__name__}: {exc}"
                if msg != last_error:
                    log.warning("session tunnel unavailable (%s); retrying", msg)
                    last_error = msg
            finally:
                if self.connected:
                    log.info("session tunnel disconnected")
                self.connected, self._ws = False, None
            for _ in range(int(delay * 10)):
                if self.stop_event.is_set():
                    return
                await asyncio.sleep(0.1)
            delay = min(30.0, delay * 2)

    def _allowed(self, port) -> bool:
        return isinstance(port, int) and port in set(self.jobs.active_ports().values())

    async def _serve(self, ws) -> None:
        lock = asyncio.Lock()
        local: dict[int, object] = {}
        tasks: set[asyncio.Task] = set()

        async def send(msg: dict) -> None:
            async with lock:
                await ws.send(json.dumps(msg))

        def spawn(coro) -> None:
            task = asyncio.create_task(coro)
            tasks.add(task)
            task.add_done_callback(tasks.discard)

        async def handle_request(http: httpx.AsyncClient, msg: dict) -> None:
            rid = msg["id"]
            if not self._allowed(msg.get("port")):
                await send({"t": "res", "id": rid, "status": 403, "headers": [["content-type", "text/plain"]],
                            "body": _b64(b"This session is not running on this lab PC.")})
                return
            try:
                r = await http.request(msg["method"], f"http://127.0.0.1:{msg['port']}{msg['path']}",
                                       headers=[(k, v) for k, v in msg.get("headers", [])],
                                       content=base64.b64decode(msg.get("body", "")))
                headers = [[k, v] for k, v in r.headers.multi_items() if k.lower() != "content-encoding"]
                await send({"t": "res", "id": rid, "status": r.status_code, "headers": headers, "body": _b64(r.content)})
            except Exception as exc:  # noqa: BLE001
                await send({"t": "res", "id": rid, "status": 502, "headers": [["content-type", "text/plain"]],
                            "body": _b64(f"Could not reach the session on the lab PC: {exc}".encode())})

        async def handle_ws(msg: dict) -> None:
            sid, port = msg["id"], msg.get("port")
            if not self._allowed(port):
                await send({"t": "wsclose", "id": sid, "code": 1008})
                return
            headers = [(k, v) for k, v in msg.get("headers", []) if k.lower() not in SKIP_WS_HEADERS]
            try:
                conn = await websockets.connect(f"ws://127.0.0.1:{port}{msg['path']}", additional_headers=headers,
                                                subprotocols=msg.get("subprotocols") or None, max_size=None,
                                                origin=f"http://127.0.0.1:{port}", open_timeout=15, ping_interval=None)
            except Exception as exc:  # noqa: BLE001
                log.info("local websocket refused: %s", exc)
                await send({"t": "wsclose", "id": sid, "code": 1011})
                return
            local[sid] = conn
            await send({"t": "wsopened", "id": sid, "subprotocol": conn.subprotocol})
            try:
                async for m in conn:
                    binary = isinstance(m, (bytes, bytearray))
                    await send({"t": "wsmsg", "id": sid, "bin": binary, "data": _b64(bytes(m) if binary else m.encode())})
            except Exception:  # noqa: BLE001
                pass
            finally:
                if local.pop(sid, None) is not None:
                    try:
                        await send({"t": "wsclose", "id": sid})
                    except Exception:  # noqa: BLE001
                        pass

        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=10), follow_redirects=False) as http:
            try:
                async for raw in ws:
                    if self.stop_event.is_set():
                        break
                    msg = json.loads(raw)
                    kind = msg.get("t")
                    if kind == "req":
                        spawn(handle_request(http, msg))
                    elif kind == "wsopen":
                        spawn(handle_ws(msg))
                    elif kind == "wsmsg":
                        conn = local.get(msg["id"])
                        if conn is not None:
                            data = base64.b64decode(msg.get("data", ""))
                            try:
                                await conn.send(data if msg.get("bin") else data.decode("utf-8", "replace"))
                            except Exception:  # noqa: BLE001
                                pass
                    elif kind == "wsclose":
                        conn = local.pop(msg["id"], None)
                        if conn is not None:
                            spawn(conn.close())
            finally:
                for conn in list(local.values()):
                    spawn(conn.close())
                local.clear()
                for task in list(tasks):
                    task.cancel()
