"""Where uploads, logs and results live on the server's disk."""
from __future__ import annotations

import re
from pathlib import Path

from .config import Settings

MAX_LOG_BYTES = 20 * 1024 * 1024


def uploads_dir(s: Settings, booking_id: str) -> Path:
    return s.data_path() / "uploads" / booking_id


def log_path(s: Settings, booking_id: str) -> Path:
    return s.data_path() / "logs" / f"{booking_id}.log"


def artifact_path(s: Settings, booking_id: str) -> Path:
    return s.data_path() / "artifacts" / f"{booking_id}.zip"


def checkpoint_path(s: Settings, booking_id: str) -> Path:
    """The last saved state of a running job (its output folder), so a re-run can continue from it."""
    return s.data_path() / "checkpoints" / f"{booking_id}.zip"


def safe_name(name: str) -> str:
    base = Path(name.replace("\\", "/")).name
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip(". ")
    return base[:120] or "upload"
