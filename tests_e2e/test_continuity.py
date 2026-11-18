"""A real job on a real agent: its computer goes away mid-run, the job continues on the other
computer from where it stopped, and the user pays for one run."""
import io
import json
import zipfile

from app import files
from campusgpu_agent import jobs as agent_jobs
from tests_e2e.conftest import wait_for

# Counts to 40, saving its progress (atomically) after every step. When it is started again it
# finds the restored progress file and carries on from there: exactly what a training script does
# with a checkpoint.
COUNTER = b"""import json, os, time
out = os.environ["CAMPUSGPU_OUTPUT"]
os.makedirs(out, exist_ok=True)
state = os.path.join(out, "progress.txt")
start = int(open(state).read()) if os.path.exists(state) else 0
for i in range(start, 40):
    time.sleep(0.5)
    open(state + ".tmp", "w").write(str(i + 1))
    os.replace(state + ".tmp", state)
with open(os.path.join(out, "result.json"), "w") as fh:
    json.dump({"resumed_from": start, "attempt": os.environ.get("CAMPUSGPU_ATTEMPT", "1"), "counted_to": 40}, fh)
"""


def test_job_continues_on_the_other_computer_from_its_checkpoint(live, monkeypatch):
    monkeypatch.setattr(agent_jobs, "CHECKPOINT_EVERY", 0.3)    # copy the folder far more often than a real agent,
    monkeypatch.setattr(agent_jobs, "CHECKPOINT_SETTLE", 0.0)   # even while the script is saving (the worst case)
    agents = {"lab-a": live.add_agent("lab-a", 1), "lab-b": live.add_agent("lab-b", 1)}
    u = live.user("continue@uni.edu")
    r = u.post("/api/bookings", data={"mode": "asap", "gpus": 1, "minutes": 60, "workload_type": "script",
                                      "title": "Count to 40", "command": "python counter.py"},
               files={"bundle": ("counter.py", COUNTER)})
    assert r.status_code == 200, r.text
    first = r.json()

    def running():
        b = u.get(f"/api/bookings/{first['id']}").json()
        return b if b["status"] == "running" else None

    b = wait_for(running, 30, interval=0.3, desc="the job is running")
    host = b["node"]["name"]
    other = "lab-b" if host == "lab-a" else "lab-a"
    # the agent uploads the output folder while the job runs: wait for the first checkpoint
    wait_for(lambda: files.checkpoint_path(live.ctx.settings, first["id"]).is_file() or None, 30, interval=0.3,
             desc="a checkpoint reached the server while the job was running")
    agents[host].stop()                                     # the computer is switched off in the middle of the run

    def continued():
        rows = u.get("/api/bookings").json()
        new = next((x for x in rows if x["attempt"] == 2), None)
        if new and new["status"] == "failed":
            logs = u.get(f"/api/bookings/{new['id']}/logs").json()["data"]
            raise AssertionError("the continued job failed: " + repr(logs[-1500:]))
        return new if new and new["status"] == "completed" and new["has_artifacts"] else None

    new = wait_for(continued, 90, interval=1, desc="the job finished on the other computer")
    old = u.get(f"/api/bookings/{first['id']}").json()
    assert old["status"] == "node_lost" and old["retried_by"] == new["id"]
    assert new["node"]["name"] == other and new["retry_of"] == old["id"]
    z = zipfile.ZipFile(io.BytesIO(u.get(f"/api/bookings/{new['id']}/artifacts").content))
    result = json.loads(z.read("result.json"))
    assert result["attempt"] == "2" and result["counted_to"] == 40
    assert result["resumed_from"] > 0                       # it did not start from 0: the checkpoint was restored
    assert int(z.read("progress.txt").decode()) == 40
    # the user paid for one run: the lost attempt was paid back, only the time that was left was booked
    wallet = u.get("/api/wallet").json()
    assert old["refunded"] == old["price"] and new["duration_min"] <= 60
    assert wallet["balance"] == 500 - new["price"] + new["refunded"]
