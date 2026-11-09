"""Agent configuration, stored as JSON in the agent home folder."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


def default_home() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "CampusGPU"
    return Path.home() / ".campusgpu"


@dataclass
class AgentConfig:
    server: str = ""
    node_token: str = ""
    node_id: int = 0
    name: str = ""
    runner: str = "process"            # process | docker
    gpu_source: str = "nvidia-smi"     # nvidia-smi | simulated
    simulate_gpus: int = 0
    simulate_gpu_name: str = "NVIDIA RTX 3060 (simulated)"
    simulate_gpu_mem_gb: int = 12
    python_exe: str = ""               # interpreter used for jobs (default: the agent's own)
    docker_image: str = "pytorch/pytorch:2.4.1-cuda12.1-cudnn9-runtime"
    docker_gpus: bool = True           # False only for testing the docker path without a GPU
    docker_memory: str = "32g"
    docker_cpus: str = "8"
    docker_shm: str = "8g"
    docker_network: str = "bridge"     # bridge | none
    heartbeat_seconds: int = 5
    max_artifact_mb: int = 500
    verify_tls: bool = True
    extra_env: dict = field(default_factory=dict)
    home: str = ""

    # ---- helpers ------------------------------------------------------
    @property
    def home_path(self) -> Path:
        return Path(self.home) if self.home else default_home()

    @property
    def work_path(self) -> Path:
        return self.home_path / "work"

    @property
    def jobs_python(self) -> str:
        return self.python_exe or sys.executable

    def save(self) -> Path:
        self.home_path.mkdir(parents=True, exist_ok=True)
        path = self.home_path / "config.json"
        data = asdict(self)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return path

    @classmethod
    def load(cls, home: str | Path | None = None) -> "AgentConfig":
        base = Path(home) if home else default_home()
        path = base / "config.json"
        if not path.is_file():
            raise FileNotFoundError(f"No agent config at {path}. Run 'register' first.")
        raw = json.loads(path.read_text(encoding="utf-8"))
        known = {f.name for f in fields(cls)}
        cfg = cls(**{k: v for k, v in raw.items() if k in known})
        cfg.home = str(base)
        return cfg
