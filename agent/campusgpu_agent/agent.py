"""The agent main loop: heartbeat -> reconcile -> repeat. Survives server outages."""
from __future__ import annotations

import logging
import os
import threading

import psutil

from . import __version__, full_version
from .api import ServerClient, ServerError
from .config import AgentConfig
from .gpu import NvidiaSmiProbe, SimulatedProbe, mark_unmanaged
from .jobs import JobManager
from .tunnel import TunnelClient

log = logging.getLogger("campusgpu.agent")


def make_probe(cfg: AgentConfig):
    if cfg.gpu_source == "simulated" or cfg.simulate_gpus > 0:
        return SimulatedProbe(cfg.simulate_gpus or 1, cfg.simulate_gpu_name, cfg.simulate_gpu_mem_gb,
                              cfg.home_path, node_key=cfg.name or "sim")
    return NvidiaSmiProbe()


class Agent:
    def __init__(self, cfg: AgentConfig) -> None:
        self.cfg = cfg
        self.version = full_version()  # fingerprint of the code this process loaded (the portal offers updates)
        self.client = ServerClient(cfg.server, cfg.node_token, verify=cfg.verify_tls)
        self.probe = make_probe(cfg)
        self.jobs = JobManager(cfg, self.client)
        self.tunnel = TunnelClient(cfg, self.jobs)
        self.stop = threading.Event()
        self._last_error = ""
        self._announced = False
        self.gpu_count = 0
        self.interval = cfg.heartbeat_seconds

    def read_gpus(self) -> list[dict]:
        managed = self.jobs.managed_gpu_indices()
        gpus = self.probe.read(managed) if isinstance(self.probe, SimulatedProbe) else self.probe.read()
        return mark_unmanaged(gpus, managed)

    def heartbeat_once(self) -> dict:
        gpus = self.read_gpus()
        self.gpu_count = len(gpus)
        payload = {
            "gpus": gpus,
            "running": self.jobs.report(),
            "agent_version": self.version,
            "cpu_count": os.cpu_count() or 0,
            "ram_gb": round(psutil.virtual_memory().total / 2**30),
        }
        resp = self.client.heartbeat(payload)
        self.interval = int(resp.get("heartbeat_interval") or self.cfg.heartbeat_seconds)
        if resp.get("server_time"):
            self.jobs.set_server_time(resp["server_time"])
        self.jobs.reconcile(resp.get("desired", []))
        return resp

    def run(self) -> None:
        log.info("CampusGPU agent %s starting: node=%s server=%s runner=%s gpus=%s",
                 self.version, self.cfg.name, self.cfg.server, self.cfg.runner, self.cfg.gpu_source)
        self.tunnel.start()
        delay = 1.0
        while not self.stop.is_set():
            try:
                self.heartbeat_once()
                if not self._announced:  # the installer waits for this line
                    self._announced = True
                    log.info("CONNECTED to the server as '%s' with %d GPU(s)", self.cfg.name, self.gpu_count)
                if self._last_error:
                    log.info("connection to server restored")
                    self._last_error = ""
                delay = float(self.interval)
            except ServerError as exc:
                self._note_error(f"server rejected heartbeat: {exc}")
                delay = min(30.0, delay * 2)
            except Exception as exc:  # network down, DNS, TLS, ...
                self._note_error(f"cannot reach server ({type(exc).__name__}: {exc}); jobs keep running")
                delay = min(15.0, max(2.0, delay * 1.5))
            self.stop.wait(delay)
        self.shutdown()

    def _note_error(self, message: str) -> None:
        if message != self._last_error:
            log.warning(message)
            self._last_error = message

    def shutdown(self) -> None:
        self.tunnel.stop()
        self.jobs.shutdown()
        self.client.close()
        log.info("agent stopped")
