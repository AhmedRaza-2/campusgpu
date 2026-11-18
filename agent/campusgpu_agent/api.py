"""HTTP client for the CampusGPU server. The agent only ever makes outbound requests."""
from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Optional

import httpx


class ServerError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(f"HTTP {status}: {text[:300]}")
        self.status = status


def _check(r: httpx.Response) -> httpx.Response:
    if r.status_code >= 400:
        raise ServerError(r.status_code, r.text)
    return r


def use_ipv6() -> bool:
    return os.environ.get("CAMPUSGPU_IPV6", "") not in ("", "0")


def transport(verify: bool = True) -> httpx.HTTPTransport:
    """Connect over IPv4 only. Many networks advertise IPv6 but do not route it; Python then waits for
    the 21 second Windows connect timeout on IPv6 before it tries IPv4, and the agent times out first.
    Set CAMPUSGPU_IPV6=1 for the rare IPv6-only network."""
    return httpx.HTTPTransport(verify=verify, retries=2, local_address=None if use_ipv6() else "0.0.0.0")


def register(server: str, payload: dict, verify: bool = True) -> dict:
    with httpx.Client(base_url=server.rstrip("/"), timeout=30, transport=transport(verify)) as c:
        return _check(c.post("/api/agent/register", json=payload)).json()


class ServerClient:
    def __init__(self, server: str, token: str, verify: bool = True) -> None:
        self.server = server.rstrip("/")
        self.http = httpx.Client(base_url=self.server, timeout=httpx.Timeout(20, connect=10),
                                 transport=transport(verify), headers={"Authorization": f"Bearer {token}"})
        self.token = token

    def close(self) -> None:
        self.http.close()

    def heartbeat(self, payload: dict) -> dict:
        return _check(self.http.post("/api/agent/heartbeat", json=payload)).json()

    def post_status(self, booking_id: str, payload: dict) -> dict:
        return _check(self.http.post(f"/api/agent/bookings/{booking_id}/status", json=payload)).json()

    def post_logs(self, booking_id: str, offset: int, data: bytes) -> dict:
        return _check(self.http.post(f"/api/agent/bookings/{booking_id}/logs",
                                     json={"offset": offset, "b64": base64.b64encode(data).decode()})).json()

    def download_bundle(self, booking_id: str, dest: Path) -> Optional[Path]:
        with self.http.stream("GET", f"/api/agent/bookings/{booking_id}/bundle") as r:
            if r.status_code == 404:
                return None
            _check_stream(r)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as fh:
                for chunk in r.iter_bytes(1 << 20):
                    fh.write(chunk)
        return dest

    def upload_checkpoint(self, booking_id: str, path: Path) -> dict:
        with path.open("rb") as fh:
            r = self.http.put(f"/api/agent/bookings/{booking_id}/checkpoint", content=fh,
                              headers={"Content-Type": "application/zip"}, timeout=httpx.Timeout(300, connect=10))
        return _check(r).json()

    def download_checkpoint(self, booking_id: str, dest: Path) -> Optional[Path]:
        with self.http.stream("GET", f"/api/agent/bookings/{booking_id}/checkpoint") as r:
            if r.status_code == 404:
                return None
            _check_stream(r)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as fh:
                for chunk in r.iter_bytes(1 << 20):
                    fh.write(chunk)
        return dest

    def upload_artifacts(self, booking_id: str, path: Path) -> dict:
        with path.open("rb") as fh:
            r = self.http.put(f"/api/agent/bookings/{booking_id}/artifacts", content=fh,
                              headers={"Content-Type": "application/zip"}, timeout=httpx.Timeout(600, connect=10))
        return _check(r).json()


def _check_stream(r: httpx.Response) -> None:
    if r.status_code >= 400:
        r.read()
        raise ServerError(r.status_code, r.text)
