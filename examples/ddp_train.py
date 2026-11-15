"""Example for a multi-GPU booking with "Use all GPUs together" (torchrun, DistributedDataParallel).

Book 2 or more GPUs, command `python ddp_train.py --epochs 5`, and tick "Use all N GPUs together".
CampusGPU then starts it as
    python -m torch.distributed.run --standalone --nproc_per_node=N ddp_train.py --epochs 5
which runs one process per GPU. Each process trains on its own slice of the data and the gradients
are averaged across GPUs after every step (all-reduce), so N GPUs finish an epoch about N times
faster. That is data parallelism, the most common way to train on several GPUs.

Falls back to the gloo backend on the CPU when there is no GPU (useful for testing).
"""
import argparse
import os
import time

import torch
import torch.distributed as dist
from torch.nn.parallel import DistributedDataParallel as DDP
from torch.utils.data import DataLoader, TensorDataset
from torch.utils.data.distributed import DistributedSampler


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--epochs", type=int, default=5)
    p.add_argument("--batch", type=int, default=256)
    a = p.parse_args()

    use_cuda = torch.cuda.is_available()
    dist.init_process_group("nccl" if use_cuda and os.name != "nt" else "gloo")  # NCCL is not available on Windows
    rank, world = dist.get_rank(), dist.get_world_size()
    local = int(os.environ.get("LOCAL_RANK", 0))
    device = torch.device(f"cuda:{local}" if use_cuda else "cpu")
    if use_cuda:
        torch.cuda.set_device(device)

    torch.manual_seed(0)  # same data on every process; the sampler gives each one a different slice
    x = torch.randn(65536, 256)
    y = (x[:, :8].sum(dim=1) > 0).long()
    data = TensorDataset(x, y)
    sampler = DistributedSampler(data, num_replicas=world, rank=rank, shuffle=True)
    loader = DataLoader(data, batch_size=a.batch, sampler=sampler)

    model = torch.nn.Sequential(torch.nn.Linear(256, 512), torch.nn.ReLU(), torch.nn.Linear(512, 2)).to(device)
    model = DDP(model, device_ids=[local] if use_cuda else None)
    opt = torch.optim.Adam(model.parameters(), lr=1e-3)
    loss_fn = torch.nn.CrossEntropyLoss()

    if rank == 0:
        names = [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())] if use_cuda else ["CPU"]
        print(f"{world} processes, devices: {names}", flush=True)
    for epoch in range(a.epochs):
        sampler.set_epoch(epoch)
        start, total, correct, seen = time.time(), 0.0, 0, 0
        for xb, yb in loader:
            xb, yb = xb.to(device), yb.to(device)
            opt.zero_grad()
            out = model(xb)
            loss = loss_fn(out, yb)
            loss.backward()            # DDP averages the gradients of all processes here
            opt.step()
            total += loss.item() * len(yb)
            correct += (out.argmax(1) == yb).sum().item()
            seen += len(yb)
        stats = torch.tensor([total, correct, seen], dtype=torch.float64, device=device)
        dist.all_reduce(stats)          # combine the numbers of every process
        if rank == 0:
            print(f"epoch {epoch}: loss {stats[0] / stats[2]:.4f}, accuracy {stats[1] / stats[2]:.3f}, "
                  f"{time.time() - start:.1f}s", flush=True)
    if rank == 0:
        out = os.environ.get("CAMPUSGPU_OUTPUT", "output")
        os.makedirs(out, exist_ok=True)
        torch.save(model.module.state_dict(), os.path.join(out, "model.pt"))
        print(f"saved {out}/model.pt", flush=True)
    dist.destroy_process_group()


if __name__ == "__main__":
    main()
