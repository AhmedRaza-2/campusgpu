"""Example for "Split the work across several GPUs" (data parallelism over several computers).

Book it with the command `python shard_work.py` and, for example, 4 parts. CampusGPU starts the
same script 4 times at the same time, each on its own GPU, possibly on 4 different computers, and
tells each copy which slice is its own:

    CAMPUSGPU_SHARD_INDEX   0, 1, 2 or 3   (which part this copy is)
    CAMPUSGPU_SHARD_COUNT   4              (how many parts there are)

Each part processes items[index::count] (scatter) and writes results.csv. "Download all results"
merges every part's results.csv into combined_results.csv (gather). With N parts the wall-clock
time is about 1/N of running everything on one GPU, plus the start-up of each part.

Here an "item" is a synthetic workload (a seeded matrix whose largest singular value we compute),
standing in for one image to classify, one file to process, one simulation to run. Uses PyTorch on
the GPU when available, otherwise plain Python, so it also runs on simulated GPUs.
"""
import argparse
import csv
import json
import math
import os
import random
import time


def score_torch(items: list[int], size: int) -> tuple[list[float], str]:
    import torch
    device = "cuda" if torch.cuda.is_available() else "cpu"
    out = []
    for item in items:
        g = torch.Generator(device="cpu").manual_seed(item)
        m = torch.randn(size, size, generator=g).to(device)
        out.append(float(torch.linalg.matrix_norm(m @ m.T, ord=2).item()))  # largest singular value
    name = torch.cuda.get_device_name(0) if device == "cuda" else "CPU"
    return out, name


def score_plain(items: list[int], size: int) -> tuple[list[float], str]:
    out = []
    for item in items:
        rnd = random.Random(item)
        v = [rnd.gauss(0, 1) for _ in range(size)]
        for _ in range(30):  # power iteration on a random symmetric-ish operator: deterministic busy work
            w = [sum(math.sin(i * j + item) * v[j] for j in range(size)) for i in range(size)]
            norm = math.sqrt(sum(x * x for x in w)) or 1.0
            v = [x / norm for x in w]
        out.append(round(norm, 6))
    return out, "CPU (no PyTorch)"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--items", type=int, default=64, help="total number of items across ALL parts")
    p.add_argument("--size", type=int, default=1024, help="matrix size per item (work per item)")
    a = p.parse_args()

    index = int(os.environ.get("CAMPUSGPU_SHARD_INDEX", "0"))
    count = int(os.environ.get("CAMPUSGPU_SHARD_COUNT", "1"))
    mine = list(range(a.items))[index::count]          # this part's slice of the data
    print(f"part {index + 1} of {count}: {len(mine)} of {a.items} items", flush=True)

    start = time.time()
    try:
        scores, device = score_torch(mine, a.size)
    except ImportError:
        scores, device = score_plain(mine, min(a.size, 160))
    seconds = round(time.time() - start, 2)

    out = os.environ.get("CAMPUSGPU_OUTPUT", "output")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "results.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["item", "score", "part"])
        w.writerows([item, score, index] for item, score in zip(mine, scores))
    summary = {"part": index, "parts": count, "items": len(mine), "seconds": seconds, "device": device}
    with open(os.path.join(out, "result.json"), "w") as fh:
        json.dump(summary, fh, indent=2)
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
