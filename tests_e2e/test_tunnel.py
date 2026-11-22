"""Remote sessions through the reverse tunnel: browser -> server -> agent WebSocket -> 127.0.0.1 on the lab PC."""
import asyncio
import importlib.util
import json
import threading
import uuid

import httpx
import pytest
import uvicorn
import websockets
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route, WebSocketRoute

from tests_e2e.conftest import free_port, wait_for

SLEEPER = b"import time\nwhile True:\n    time.sleep(1)\n"


def start_stub():
    """A tiny stand-in for JupyterLab: echoes what it receives over HTTP and WebSocket."""
    port = free_port()

    async def any_http(request: Request):
        if request.url.path.endswith("/redirect"):
            return RedirectResponse(f"http://127.0.0.1:{port}{request.url.path.rsplit('/', 1)[0]}/hello", status_code=302)
        return JSONResponse({"method": request.method, "path": request.url.path, "query": request.url.query,
                             "host": request.headers.get("host"), "cookie": request.headers.get("cookie", ""),
                             "body": (await request.body()).decode()},
                            headers={"set-cookie": "stub=1; Path=/"})

    async def ws_echo(ws):
        protos = ws.scope.get("subprotocols") or []
        await ws.accept(subprotocol=protos[0] if protos else None)
        try:
            while True:
                m = await ws.receive()
                if m["type"] == "websocket.disconnect":
                    return
                if m.get("text") is not None:
                    await ws.send_text("echo:" + m["text"])
                else:
                    await ws.send_bytes(b"echo:" + m["bytes"])
        except Exception:
            return

    app = Starlette(routes=[WebSocketRoute("/{p:path}", ws_echo),
                            Route("/{p:path}", any_http, methods=["GET", "POST", "PUT", "DELETE"])])
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    wait_for(lambda: server.started, 10, desc="stub start")
    return server, port


def cookie_of(client: httpx.Client) -> str:
    return f"cgpu_session={client.cookies.get('cgpu_session')}"


def running_session(live, user):
    """A real running booking whose 'session port' is the stub server."""
    r = user.post("/api/bookings", data={"mode": "asap", "gpus": 1, "minutes": 30, "workload_type": "script"},
                  files={"bundle": ("sleep.py", SLEEPER)})
    b = r.json()
    wait_for(lambda: user.get(f"/api/bookings/{b['id']}").json()["status"] == "running", desc="running")
    return b["id"]


def point_session_at(live, agent, booking_id, port):
    from app.models import Booking
    with live.ctx.session() as db:
        db.get(Booking, booking_id).port = port
        db.commit()
    agent.agent.jobs.active_ports = lambda: {booking_id: port}


def test_http_and_websocket_through_the_tunnel(live):
    h = live.add_agent("lab-a", 1)
    wait_for(lambda: h.agent.tunnel.connected, 15, desc="tunnel connected")
    owner, other = live.user("owner@uni.edu"), live.user("other@uni.edu")
    stub, port = start_stub()
    try:
        bid = running_session(live, owner)
        point_session_at(live, h, bid, port)

        r = owner.get(f"/s/{bid}/hello?x=1")
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["path"] == f"/s/{bid}/hello" and data["query"] == "x=1"
        assert data["host"] == f"127.0.0.1:{port}"                       # host rewritten for the local server
        assert "cgpu_session" not in data["cookie"]                       # the portal login never reaches the session
        assert r.headers.get("set-cookie", "").startswith("stub=1")       # cookies from the session pass back

        assert owner.post(f"/s/{bid}/echo", content=b"payload").json()["body"] == "payload"
        red = owner.get(f"/s/{bid}/redirect", follow_redirects=False)
        assert red.status_code == 302 and red.headers["location"] == f"/s/{bid}/hello"   # no 127.0.0.1 leaks out

        assert other.get(f"/s/{bid}/hello").status_code == 404           # only the owner
        assert httpx.get(f"{live.url}/s/{bid}/hello").status_code == 401  # and only when signed in

        async def ws_round_trip():
            uri = live.url.replace("http://", "ws://") + f"/s/{bid}/api/kernels/k1/channels?token=t"
            async with websockets.connect(uri, additional_headers={"Cookie": cookie_of(owner)},
                                          subprotocols=["v1.test"]) as ws:
                assert ws.subprotocol == "v1.test"
                await ws.send("hello")
                assert await asyncio.wait_for(ws.recv(), 10) == "echo:hello"
                await ws.send(b"\x00\x01binary")
                assert await asyncio.wait_for(ws.recv(), 10) == b"echo:\x00\x01binary"

        asyncio.run(ws_round_trip())

        async def ws_stranger():
            uri = live.url.replace("http://", "ws://") + f"/s/{bid}/ws"
            async with websockets.connect(uri, additional_headers={"Cookie": cookie_of(other)}) as ws:
                await ws.recv()

        with pytest.raises(Exception):
            asyncio.run(ws_stranger())

        h.agent.jobs.active_ports = lambda: {}                           # the agent refuses ports it does not own
        assert owner.get(f"/s/{bid}/hello?again=1").status_code == 403
    finally:
        stub.should_exit = True


def test_session_link_when_lab_pc_tunnel_is_down(live):
    h = live.add_agent("lab-a", 1)
    wait_for(lambda: h.agent.tunnel.connected, 15, desc="tunnel connected")
    owner = live.user("down@uni.edu")
    bid = running_session(live, owner)
    point_session_at(live, h, bid, 9)
    h.agent.tunnel.stop()
    wait_for(lambda: not live.ctx.tunnel.connected(h.agent.cfg.node_id), 40, desc="tunnel gone")
    r = owner.get(f"/s/{bid}/lab?x={uuid.uuid4().hex}")
    assert r.status_code == 502 and "not connected" in r.text


@pytest.mark.skipif(importlib.util.find_spec("jupyterlab") is None, reason="jupyterlab not installed")
def test_real_jupyterlab_session_runs_code_through_the_tunnel(live):
    live.add_agent("lab-a", 1)
    u = live.user("nb@uni.edu")
    b = u.post("/api/bookings", data={"mode": "asap", "gpus": 1, "minutes": 30, "workload_type": "jupyter",
                                      "title": "Notebook"}).json()
    session = wait_for(lambda: u.get(f"/api/bookings/{b['id']}").json().get("session_url"), 150, interval=1,
                       desc="JupyterLab ready")
    token = session.split("token=", 1)[1]
    page = u.get(session)
    assert page.status_code == 200 and "JupyterLab" in page.text
    assert 'src="/campusgpu-session.js"' in page.text                 # the CampusGPU bar (time left, warnings)
    assert u.get(f"/api/bookings/{b['id']}").json()["opened_at"]        # the person showed up: no no-show
    assert u.get(f"/s/{b['id']}/api/status?token={token}").status_code == 200
    kernel = u.post(f"/s/{b['id']}/api/kernels?token={token}", json={"name": "python3"})
    assert kernel.status_code in (200, 201), kernel.text
    kid = kernel.json()["id"]

    async def run_code() -> str:
        uri = live.url.replace("http://", "ws://") + f"/s/{b['id']}/api/kernels/{kid}/channels?token={token}"
        async with websockets.connect(uri, additional_headers={"Cookie": cookie_of(u)}, max_size=None) as ws:
            msg = {"header": {"msg_id": uuid.uuid4().hex, "username": "t", "session": uuid.uuid4().hex,
                              "msg_type": "execute_request", "version": "5.3", "date": ""},
                   "parent_header": {}, "metadata": {}, "channel": "shell", "buffers": [],
                   "content": {"code": "print(6 * 7)", "silent": False, "store_history": False,
                               "user_expressions": {}, "allow_stdin": False, "stop_on_error": True}}
            await ws.send(json.dumps(msg))
            while True:
                reply = json.loads(await asyncio.wait_for(ws.recv(), 60))
                if reply.get("msg_type") == "stream" or reply.get("header", {}).get("msg_type") == "stream":
                    return reply["content"]["text"]

    assert asyncio.run(run_code()).strip() == "42"
    from app.models import Booking
    with live.ctx.session() as db:                                       # running a cell counts as being there
        assert db.get(Booking, b["id"]).user_active_at is not None
    assert u.post(f"/api/bookings/{b['id']}/release").status_code == 200
    wait_for(lambda: u.get(f"/api/bookings/{b['id']}").json()["status"] == "completed", 60, desc="session ended")
