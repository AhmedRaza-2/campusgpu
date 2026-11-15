"""Parallel runs with real agents and real processes: one form, several runs on several lab PCs at once."""
import io
import json
import zipfile
from pathlib import Path

from tests_e2e.conftest import wait_for

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "sweep_train.py"
SHARD_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "shard_work.py"


def test_sweep_runs_in_parallel_on_two_lab_pcs(live):
    live.add_agent("lab-a", 2)
    live.add_agent("lab-b", 1)
    u = live.user("sweeper@uni.edu")
    r = u.post("/api/bookings", data={"mode": "asap", "gpus": 1, "minutes": 15, "workload_type": "script",
                                      "title": "LR sweep", "command": "python sweep_train.py --epochs 15000",
                                      "variants": "--lr 0.3\n--lr 0.1\n--lr 0.01", "request_id": "e2e-sweep"},
               files={"bundle": ("sweep_train.py", EXAMPLE.read_bytes())})
    assert r.status_code == 200, r.text
    gid = r.json()["group_id"]

    def all_done():
        runs = u.get(f"/api/bookings/groups/{gid}").json()["runs"]
        return runs if all(x["status"] in ("completed", "failed") and x["has_artifacts"] for x in runs) else None

    runs = wait_for(all_done, 120, interval=1, desc="all runs finished")
    assert [x["status"] for x in runs] == ["completed"] * 3, [x["end_reason"] for x in runs]
    assert {x["node"]["name"] for x in runs} == {"lab-a", "lab-b"}          # spread over both PCs
    starts = sorted(x["started_at"] for x in runs)
    ends = sorted(x["finished_at"] for x in runs)
    assert starts[-1] < ends[0]                                              # all three were running at once

    z = zipfile.ZipFile(io.BytesIO(u.get(f"/api/bookings/groups/{gid}/artifacts").content))
    names = z.namelist()
    assert "summary.csv" in names and len([n for n in names if n.startswith("run-")]) == 3
    lrs = []
    for n in sorted(x for x in names if x.startswith("run-")):
        inner = zipfile.ZipFile(io.BytesIO(z.read(n)))
        result = json.loads(inner.read(next(m for m in inner.namelist() if m.endswith("result.json"))))
        lrs.append(result["lr"])
        assert result["run"] == n[4:6].lstrip("0")                         # the run number reached the job
    assert lrs == [0.3, 0.1, 0.01]
    assert len(z.read("results.csv").decode().splitlines()) == 4            # every run's result side by side
    # the same request again (a retried click) does not book anything new
    again = u.post("/api/bookings", data={"mode": "asap", "gpus": 1, "minutes": 15, "workload_type": "script",
                                          "command": "python sweep_train.py", "variants": "a\nb\nc",
                                          "request_id": "e2e-sweep"})
    assert again.json()["group_id"] == gid


def test_split_job_gives_each_part_its_own_slice(live):
    live.add_agent("lab-a", 1)
    live.add_agent("lab-b", 2)
    u = live.user("splitter@uni.edu")
    r = u.post("/api/bookings", data={"mode": "asap", "gpus": 1, "minutes": 15, "workload_type": "script",
                                      "title": "Score items", "command": "python shard_work.py --items 9 --size 30",
                                      "shards": 3, "request_id": "e2e-split"},
               files={"bundle": ("shard_work.py", SHARD_EXAMPLE.read_bytes())})
    assert r.status_code == 200, r.text
    gid = r.json()["group_id"]

    def all_done():
        runs = u.get(f"/api/bookings/groups/{gid}").json()["runs"]
        return runs if all(x["status"] in ("completed", "failed") and x["has_artifacts"] for x in runs) else None

    runs = wait_for(all_done, 120, interval=1, desc="all parts finished")
    assert [x["status"] for x in runs] == ["completed"] * 3, [x["end_reason"] for x in runs]
    assert {x["node"]["name"] for x in runs} == {"lab-a", "lab-b"}
    z = zipfile.ZipFile(io.BytesIO(u.get(f"/api/bookings/groups/{gid}/artifacts").content))
    rows = [line.split(",") for line in z.read("combined_results.csv").decode().splitlines()]
    assert rows[0] == ["run", "item", "score", "part"]
    items = sorted(int(row[1]) for row in rows[1:])
    assert items == list(range(9))                         # every item exactly once: the slices do not overlap
    assert {(row[0], row[3]) for row in rows[1:]} == {("1", "0"), ("2", "1"), ("3", "2")}   # part i did slice i-1


SLOW_PART = b"""import csv, json, os, time
i, n = int(os.environ["CAMPUSGPU_SHARD_INDEX"]), int(os.environ["CAMPUSGPU_SHARD_COUNT"])
time.sleep(4)                                   # long enough to kill its PC in the middle
os.makedirs("output", exist_ok=True)
with open("output/results.csv", "w", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["item", "part"])
    for item in range(8)[i::n]:
        w.writerow([item, i])
with open("output/result.json", "w") as fh:
    json.dump({"part": i}, fh)
"""


def test_part_lost_with_a_crashed_pc_is_rerun_and_counted_once(live):
    """Fault tolerance with real agents: a PC dies mid-part; the part re-runs elsewhere on the same slice."""
    a = live.add_agent("lab-a", 1)
    live.add_agent("lab-b", 1)
    u = live.user("faulty@uni.edu")
    r = u.post("/api/bookings", data={"mode": "asap", "gpus": 1, "minutes": 15, "workload_type": "script",
                                      "title": "Survive a crash", "command": "python slow_part.py", "shards": 2},
               files={"bundle": ("slow_part.py", SLOW_PART)})
    assert r.status_code == 200, r.text
    gid = r.json()["group_id"]

    def both_running():
        runs = u.get(f"/api/bookings/groups/{gid}").json()["runs"]
        return runs if all(x["status"] == "running" for x in runs) else None

    runs = wait_for(both_running, 30, interval=0.3, desc="both parts running")
    on_a = next(x for x in runs if x["node"]["name"] == "lab-a")
    live.add_agent("lab-c", 1)            # a free PC is available ...
    a.stop()                              # ... and lab-a crashes in the middle of its part

    def finished():
        g = u.get(f"/api/bookings/groups/{gid}").json()
        done = g["stats"]["done"] and all(x["has_artifacts"] for x in g["runs"])
        return g if done else None

    g = wait_for(finished, 90, interval=1, desc="the lost part re-ran and every part finished")
    assert [x["status"] for x in g["runs"]] == ["completed", "completed"], [x["end_reason"] for x in g["runs"]]
    rerun = next(x for x in g["runs"] if x["retry_of"] == on_a["id"])
    assert rerun["attempt"] == 2 and rerun["node"]["name"] != "lab-a"
    assert [x["status"] for x in g["replaced"]] == ["node_lost"] and g["stats"]["retries"] == 1
    z = zipfile.ZipFile(io.BytesIO(u.get(f"/api/bookings/groups/{gid}/artifacts").content))
    rows = [line.split(",") for line in z.read("combined_results.csv").decode().splitlines()]
    assert sorted(int(row[1]) for row in rows[1:]) == list(range(8))     # every item exactly once, despite the crash
    stats = json.loads(z.read("parallel_stats.json"))
    assert stats["completed"] == 2 and stats["wasted_s"] > 0
