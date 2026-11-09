from sqlalchemy import select

from app import clock
from app.models import Event, Gpu, Node
from tests.helpers import FakeAgent, make_code, tick


def test_health(client):
    assert client.get("/api/health").json()["ok"] is True


def test_register_and_heartbeat(client, ctx):
    agent = FakeAgent(client, ctx, "lab-a-01", gpus=2)
    data = agent.heartbeat()
    assert data["desired"] == []
    with ctx.session() as db:
        node = db.scalar(select(Node).where(Node.name == "lab-a-01"))
        assert node.online and node.status == "online"
        assert [g.index for g in node.gpus] == [0, 1]
        assert node.gpus[0].memory_mb == 24 * 1024


def test_code_is_single_use_and_validated(client, ctx):
    code = make_code(ctx)
    body = {"code": code, "name": "x", "hostname": "x"}
    assert client.post("/api/agent/register", json=body).status_code == 200
    assert client.post("/api/agent/register", json=body).status_code == 400
    assert client.post("/api/agent/register", json={**body, "code": "NOPE1234"}).status_code == 400


def test_duplicate_node_names_get_suffix(client, ctx):
    a = FakeAgent(client, ctx, "dup")
    b = FakeAgent(client, ctx, "dup")
    assert a.node_id != b.node_id
    with ctx.session() as db:
        names = sorted(n.name for n in db.scalars(select(Node)))
    assert names == ["dup", "dup-2"]


def test_heartbeat_requires_valid_token(client):
    assert client.post("/api/agent/heartbeat", json={}).status_code == 401
    r = client.post("/api/agent/heartbeat", json={}, headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_silent_node_goes_offline_and_recovers(client, ctx):
    agent = FakeAgent(client, ctx, "lab-a-02")
    agent.heartbeat()
    tick(ctx, 10)
    with ctx.session() as db:
        assert db.scalar(select(Node.online).where(Node.id == agent.node_id)) is True
    tick(ctx, 15)  # 25 s of silence > 20 s limit
    with ctx.session() as db:
        node = db.get(Node, agent.node_id)
        assert node.online is False and node.status == "offline"
        assert any("OFFLINE" in e.message for e in db.scalars(select(Event)))
    agent.heartbeat()
    with ctx.session() as db:
        assert db.get(Node, agent.node_id).online is True


def test_gpu_that_stops_reporting_is_marked_unhealthy(client, ctx):
    agent = FakeAgent(client, ctx, "lab-a-03", gpus=2)
    agent.heartbeat()
    agent.gpu_count = 1
    agent.heartbeat()
    with ctx.session() as db:
        gpus = {g.index: g for g in db.scalars(select(Gpu).where(Gpu.node_id == agent.node_id))}
        assert gpus[0].healthy and not gpus[1].healthy
