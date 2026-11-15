"""Command line:  python -m campusgpu_agent  register|run|probe|status"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import platform
import signal
import sys

import psutil

from . import __version__, api, full_version
from .agent import Agent, make_probe
from .config import AgentConfig, default_home
from .gpu import NvidiaSmiProbe, SimulatedProbe


def setup_logging(home, verbose: bool = False) -> None:
    home.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)
    try:
        fileh = logging.handlers.RotatingFileHandler(home / "agent.log", maxBytes=2_000_000, backupCount=3,
                                                     encoding="utf-8")
        fileh.setFormatter(fmt)
        root.addHandler(fileh)
    except OSError:
        pass
    logging.getLogger("httpx").setLevel(logging.WARNING)


def cmd_register(args) -> int:
    home = os.path.abspath(args.home) if args.home else str(default_home())
    cfg = AgentConfig(server=args.server.rstrip("/"), runner=args.runner, home=home,
                      simulate_gpus=args.simulate_gpus, verify_tls=not args.insecure)
    cfg.gpu_source = "simulated" if args.simulate_gpus > 0 else "nvidia-smi"
    if args.simulate_name:
        cfg.simulate_gpu_name = args.simulate_name
    if args.simulate_mem_gb:
        cfg.simulate_gpu_mem_gb = args.simulate_mem_gb
    if args.python:
        cfg.python_exe = args.python
    if args.docker_image:
        cfg.docker_image = args.docker_image
    if args.no_docker_gpus:
        cfg.docker_gpus = False
    if cfg.gpu_source == "nvidia-smi" and not NvidiaSmiProbe().available():
        print("WARNING: nvidia-smi not found - install the NVIDIA driver, or use --simulate-gpus N for testing.")
    payload = {
        "code": args.code, "name": args.name or platform.node(), "hostname": platform.node(),
        "os": f"{platform.system()} {platform.release()}", "lab": args.lab, "runner": args.runner,
        "gpu_source": cfg.gpu_source, "agent_version": full_version(), "cpu_count": os.cpu_count() or 0,
        "ram_gb": round(psutil.virtual_memory().total / 2**30),
    }
    try:
        resp = api.register(cfg.server, payload, verify=cfg.verify_tls)
    except Exception as exc:
        print(f"Registration failed: {exc}")
        return 1
    cfg.node_token, cfg.node_id, cfg.name = resp["node_token"], resp["node_id"], resp["name"]
    path = cfg.save()
    print(f"Registered as node '{cfg.name}' (id {cfg.node_id}). Config saved to {path}")
    return 0


def cmd_set_server(args) -> int:
    """Point an enrolled agent at a new server address (same server, new URL: e.g. a new tunnel address)."""
    cfg = AgentConfig.load(args.home)
    old, cfg.server = cfg.server, args.server.rstrip("/")
    if args.python:
        cfg.python_exe = args.python
    cfg.save()
    print(f"Server address changed from {old} to {cfg.server}. Restart the agent to use it.")
    return 0


def cmd_run(args) -> int:
    cfg = AgentConfig.load(args.home)
    setup_logging(cfg.home_path, args.verbose)
    from .winjob import kill_children_with_me
    kill_children_with_me()  # Windows: jobs never outlive a crashed agent
    agent = Agent(cfg)

    def _stop(*_):
        agent.stop.set()

    signal.signal(signal.SIGINT, _stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _stop)
    agent.run()
    return 0


def cmd_probe(args) -> int:
    try:
        cfg = AgentConfig.load(args.home)
        probe = make_probe(cfg)
    except FileNotFoundError:
        probe = NvidiaSmiProbe()
    gpus = probe.read(()) if isinstance(probe, SimulatedProbe) else probe.read()
    print(json.dumps(gpus, indent=2) if gpus else "No GPUs detected (is the NVIDIA driver installed?)")
    return 0 if gpus else 2


def cmd_status(args) -> int:
    cfg = AgentConfig.load(args.home)
    data = {k: v for k, v in vars(cfg).items() if k != "node_token"}
    print(json.dumps(data, indent=2))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="campusgpu_agent", description="CampusGPU lab-PC agent")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("register", help="enrol this PC with the server")
    r.add_argument("--server", required=True, help="e.g. http://192.168.1.10:8000")
    r.add_argument("--code", required=True, help="enrollment code from the admin portal")
    r.add_argument("--name", default="")
    r.add_argument("--lab", default="")
    r.add_argument("--runner", choices=["process", "docker"], default="process")
    r.add_argument("--simulate-gpus", type=int, default=0, help="pretend to have N GPUs (testing)")
    r.add_argument("--simulate-name", default="", help="model name of the simulated GPUs")
    r.add_argument("--simulate-mem-gb", type=int, default=0, help="memory of each simulated GPU")
    r.add_argument("--python", default="", help="python used to run jobs (default: this one)")
    r.add_argument("--docker-image", default="")
    r.add_argument("--no-docker-gpus", action="store_true", help="docker runner without --gpus (testing)")
    r.add_argument("--insecure", action="store_true", help="skip TLS verification")
    r.add_argument("--home", default="", help="agent folder (default: %%ProgramData%%\\CampusGPU)")
    r.set_defaults(fn=cmd_register)

    ss = sub.add_parser("set-server", help="change the server address of an enrolled PC")
    ss.add_argument("--server", required=True)
    ss.add_argument("--python", default="", help="also change the python used to run jobs")
    ss.add_argument("--home", default="")
    ss.set_defaults(fn=cmd_set_server)

    for name, fn, helptext in (("run", cmd_run, "run the agent"), ("probe", cmd_probe, "show detected GPUs"),
                               ("status", cmd_status, "show configuration")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("--home", default="")
        s.add_argument("-v", "--verbose", action="store_true")
        s.set_defaults(fn=fn)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
