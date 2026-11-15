__version__ = "1.0.0"


def build_id() -> str:
    """Fingerprint of this agent's code; the server compares it with the agent it hands out
    (server/app/agent_build.py uses the same algorithm) and offers an update when they differ."""
    import hashlib
    from pathlib import Path
    root = Path(__file__).resolve().parent
    h = hashlib.sha256()
    for p in sorted(root.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        h.update(p.relative_to(root).as_posix().encode())
        h.update(b"\x00")
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
        h.update(b"\x00")
    return h.hexdigest()[:12]


def full_version() -> str:
    return f"{__version__}+{build_id()}"
