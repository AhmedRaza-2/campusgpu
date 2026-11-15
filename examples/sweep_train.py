"""Example for "Try several settings in parallel" (a parameter sweep).

Book it with the command `python sweep_train.py` and one line per run, for example:
    --lr 0.1
    --lr 0.01
    --lr 0.001
Every line becomes its own job on its own GPU, possibly on different lab PCs, all at the same time.
Each run writes its result to the output folder; "Download all results" collects every run.

Uses PyTorch on the GPU when available, otherwise plain Python (so it also runs on simulated GPUs).
"""
import argparse
import json
import os
import random
import time


def train_torch(lr: float, epochs: int, seed: int) -> dict:
    import torch
    torch.manual_seed(seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    x = torch.randn(4096, 64, device=device)
    true_w = torch.randn(64, 1, device=device)
    y = x @ true_w + 0.1 * torch.randn(4096, 1, device=device)
    model = torch.nn.Linear(64, 1).to(device)
    opt = torch.optim.SGD(model.parameters(), lr=lr)
    for epoch in range(epochs):
        opt.zero_grad()
        loss = torch.nn.functional.mse_loss(model(x), y)
        loss.backward()
        opt.step()
        if epoch % max(1, epochs // 5) == 0:
            print(f"epoch {epoch:4d}  loss {loss.item():.5f}", flush=True)
    name = torch.cuda.get_device_name(0) if device == "cuda" else "CPU"
    return {"final_loss": loss.item(), "device": name}


def train_plain(lr: float, epochs: int, seed: int) -> dict:
    rnd = random.Random(seed)
    data = [(x, 3.0 * x + 0.5 + rnd.gauss(0, 0.1)) for x in (rnd.uniform(-1, 1) for _ in range(512))]
    w = b = 0.0
    loss = 0.0
    for epoch in range(epochs):
        gw = gb = loss = 0.0
        for x, y in data:
            err = w * x + b - y
            gw += 2 * err * x / len(data)
            gb += 2 * err / len(data)
            loss += err * err / len(data)
        w, b = w - lr * gw, b - lr * gb
        if epoch % max(1, epochs // 5) == 0:
            print(f"epoch {epoch:4d}  loss {loss:.5f}", flush=True)
    return {"final_loss": loss, "device": "CPU (no PyTorch)"}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--lr", type=float, default=0.01)
    p.add_argument("--epochs", type=int, default=200)
    p.add_argument("--seed", type=int, default=0)
    a = p.parse_args()
    run = os.environ.get("CAMPUSGPU_RUN_INDEX", "1")
    print(f"run {run} of {os.environ.get('CAMPUSGPU_RUN_COUNT', '1')}: lr={a.lr} epochs={a.epochs}", flush=True)
    start = time.time()
    try:
        result = train_torch(a.lr, a.epochs, a.seed)
    except ImportError:
        result = train_plain(a.lr, a.epochs, a.seed)
    result.update(lr=a.lr, epochs=a.epochs, seconds=round(time.time() - start, 2), run=run)
    out = os.environ.get("CAMPUSGPU_OUTPUT", "output")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "result.json"), "w") as fh:
        json.dump(result, fh, indent=2)
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
