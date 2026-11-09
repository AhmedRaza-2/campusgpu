"""Pull the plug on (or restart) one simulated lab PC while scripts/demo.py is running.

    python scripts/labpc.py list
    python scripts/labpc.py stop cs-lab1-pc02     # like pulling the network cable / power
    python scripts/labpc.py start cs-lab1-pc02    # the lab PC comes back
    python scripts/labpc.py walkin ai-lab-ws01 0  # pretend a student sat down and uses GPU 0
    python scripts/labpc.py walkin ai-lab-ws01    # ...and leaves again
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "demo-data" / "agents"


def agent_procs(name: str) -> list[psutil.Process]:
    home = str(AGENTS / name)
    out = []
    for p in psutil.process_iter(["cmdline"]):
        try:
            cmd = p.info["cmdline"] or []
            if "campusgpu_agent" in " ".join(cmd) and "run" in cmd and any(part == home for part in cmd):
                out.append(p)
        except psutil.Error:
            pass
    return out


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("list", "stop", "start", "walkin"):
        print(__doc__)
        raise SystemExit(1)
    cmd = sys.argv[1]
    names = sorted(p.name for p in AGENTS.iterdir()) if AGENTS.exists() else []
    if cmd == "list":
        for n in names:
            print(f"{n:<16} {'running' if agent_procs(n) else 'stopped'}")
        return
    name = sys.argv[2] if len(sys.argv) > 2 else ""
    if name not in names:
        raise SystemExit(f"unknown lab PC '{name}'. Known: {', '.join(names) or 'none (start scripts/demo.py first)'}")
    if cmd == "stop":
        procs = agent_procs(name)
        for p in procs:
            p.kill()  # brutal on purpose: the server only notices the missing heartbeats
        print(f"{name}: stopped {len(procs)} process(es). The server marks it offline in about 20 s,"
              " then fails its running jobs (with refunds) and moves its reservations.")
    elif cmd == "start":
        if agent_procs(name):
            raise SystemExit(f"{name} is already running")
        flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
        log = open(ROOT / "demo-data" / f"{name}.log", "a", encoding="utf-8")
        subprocess.Popen([sys.executable, "-m", "campusgpu_agent", "run", "--home", str(AGENTS / name)],
                         cwd=ROOT / "agent", stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
        print(f"{name}: started. It reports in within a few seconds.")
    else:
        gpus = sys.argv[3] if len(sys.argv) > 3 else ""
        (AGENTS / name / "walkin.txt").write_text(gpus)
        print(f"{name}: " + (f"GPU {gpus} now busy with a local user" if gpus else "local user left"))


if __name__ == "__main__":
    main()
