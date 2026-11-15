"""GPU discovery. Real GPUs through nvidia-smi, or simulated ones for development."""
from __future__ import annotations

import csv
import io
import math
import random
import shutil
import subprocess
import time
from pathlib import Path
from typing import Iterable

QUERY = "index,uuid,name,memory.total,memory.used,utilization.gpu,temperature.gpu"

# A GPU is "busy by a local user" when something we did not start is using it.
WALKIN_UTIL = 30
WALKIN_MEM_MB = 2500


def _num(text: str) -> int:
    try:
        return int(float(text.strip()))
    except ValueError:
        return 0  # "[N/A]" etc.


def parse_nvidia_smi(output: str) -> list[dict]:
    gpus = []
    for row in csv.reader(io.StringIO(output)):
        if len(row) < 7:
            continue
        gpus.append({
            "index": _num(row[0]), "uuid": row[1].strip(), "name": row[2].strip(),
            "memory_mb": _num(row[3]), "mem_used_mb": _num(row[4]), "util": _num(row[5]), "temp_c": _num(row[6]),
        })
    return gpus


class NvidiaSmiProbe:
    def __init__(self) -> None:
        self.exe = shutil.which("nvidia-smi") or r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe"

    def available(self) -> bool:
        return bool(shutil.which("nvidia-smi")) or Path(self.exe).is_file()

    def read(self) -> list[dict]:
        try:
            # no console window: the agent may run in the PC owner's session (pythonw), every few seconds
            out = subprocess.run([self.exe, f"--query-gpu={QUERY}", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=15, check=True,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        return parse_nvidia_smi(out)


class SimulatedProbe:
    """Pretends to have N GPUs. Utilisation follows the jobs that hold them.

    Put GPU numbers (comma separated) in '<home>/walkin.txt' to pretend a local
    student started using those GPUs - handy to demo the walk-in guard.
    """

    def __init__(self, count: int, name: str, mem_gb: int, home: Path, node_key: str = "sim") -> None:
        self.count, self.name, self.mem_mb = count, name, mem_gb * 1024
        self.home, self.node_key = home, node_key
        self.rng = random.Random(hash(node_key) & 0xFFFF)

    def _walkin(self) -> set[int]:
        try:
            text = (self.home / "walkin.txt").read_text().strip()
            return {int(x) for x in text.split(",") if x.strip()}
        except (OSError, ValueError):
            return set()

    def read(self, managed: Iterable[int] = ()) -> list[dict]:
        managed = set(managed)
        walkin = self._walkin()
        t = time.time()
        gpus = []
        for i in range(self.count):
            if i in managed:
                util = int(70 + 25 * math.sin(t / 7 + i) + self.rng.randint(-3, 3))
                used = int(self.mem_mb * (0.55 + 0.2 * math.sin(t / 11 + i)))
            elif i in walkin:
                util, used = 85, int(self.mem_mb * 0.4)
            else:
                util, used = self.rng.randint(0, 2), 300
            gpus.append({"index": i, "uuid": f"SIM-{self.node_key}-{i}", "name": self.name,
                         "memory_mb": self.mem_mb, "mem_used_mb": used, "util": max(0, min(100, util)),
                         "temp_c": 38 + util // 4})
        return gpus


def mark_unmanaged(gpus: list[dict], managed: Iterable[int]) -> list[dict]:
    managed = set(managed)
    for g in gpus:
        g["unmanaged_busy"] = (g["index"] not in managed
                               and (g["util"] >= WALKIN_UTIL or g["mem_used_mb"] >= WALKIN_MEM_MB))
    return gpus
