"""Which agent code does the server hand out, and is a PC running it?

The agent sends "<version>+<build>" as agent_version, where <build> is a fingerprint of its own
Python files (campusgpu_agent.build_id()). The server computes the same fingerprint over the agent
folder it serves at /agent/package.zip. Different fingerprint = the PC should update.
"""
from __future__ import annotations

import hashlib
import threading
from pathlib import Path

AGENT_DIR = Path(__file__).resolve().parents[2] / "agent"
PACKAGE_DIR = AGENT_DIR / "campusgpu_agent"

_lock = threading.Lock()
_cache: dict = {"key": None, "build": ""}


def fingerprint(package_dir: Path) -> str:
    """Same algorithm as campusgpu_agent.build_id() - keep the two in step."""
    h = hashlib.sha256()
    for p in sorted(package_dir.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        h.update(p.relative_to(package_dir).as_posix().encode())
        h.update(b"\0")
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
        h.update(b"\0")
    return h.hexdigest()[:12]


def current_build() -> str:
    """Fingerprint of the agent this server hands out ("" when the agent folder is missing)."""
    if not PACKAGE_DIR.is_dir():
        return ""
    files = sorted(PACKAGE_DIR.rglob("*.py"))
    key = tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in files)
    with _lock:
        if _cache["key"] != key:
            _cache.update(key=key, build=fingerprint(PACKAGE_DIR))
        return _cache["build"]


def is_outdated(agent_version: str) -> bool:
    """True when the PC reported a build and it is not the one this server hands out.
    Agents from before builds were reported ("1.0.0" without "+") count as outdated."""
    if not agent_version:
        return False
    current = current_build()
    if not current:
        return False
    return agent_version.rsplit("+", 1)[-1] != current if "+" in agent_version else True
