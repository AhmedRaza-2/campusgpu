import time
import subprocess
import torch

def get_gpu_stats():
    """Queries nvidia-smi for live temp, power, and utilization."""
    try:
        output = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=temperature.gpu,power.draw,utilization.gpu,clocks.gr",
                "--format=csv,noheader,nounits",
            ],
            encoding="utf-8",
        )
        temp, power, util, clock = output.strip().split(", ")
        return f"Temp: {temp}°C | Power: {power}W | Load: {util}% | Clock: {clock} MHz"
    except Exception:
        return "Stats unavailable (nvidia-smi error)"

def stress_test(duration_minutes=15):
    if not torch.cuda.is_available():
        print("❌ CUDA GPU not detected.")
        return

    device = torch.device("cuda")
    gpu_name = torch.cuda.get_device_name(0)
    print(f"🔥 Starting {duration_minutes}-minute stress test on: {gpu_name}")

    # Allocate ~6.8 GB of VRAM on an 8GB RTX 4060 to stress memory controllers safely
    # Using float16 engages Ada Lovelace Tensor Cores for maximum heat & power draw
    matrix_size = 16384
    num_buffers = 6
    print(f"📦 Allocating {num_buffers} large FP16 matrices in VRAM...")
    
    try:
        buffers = [
            torch.randn((matrix_size, matrix_size), dtype=torch.float16, device=device)
            for _ in range(num_buffers)
        ]
        result = torch.empty((matrix_size, matrix_size), dtype=torch.float16, device=device)
    except torch.cuda.OutOfMemoryError:
        print("⚠️ Out of memory! Reduce 'num_buffers' from 6 to 4.")
        return

    allocated_gb = torch.cuda.memory_allocated(0) / (1024**3)
    print(f"✅ VRAM Allocated: {allocated_gb:.2f} GB")
    print("🚀 Running at 100% load... Press Ctrl+C to stop early.\n")

    duration_seconds = duration_minutes * 60
    start_time = time.time()
    last_log_time = start_time
    iterations = 0

    try:
        while True:
            elapsed = time.time() - start_time
            if elapsed >= duration_seconds:
                break

            # Continuous heavy Tensor Core GEMM operations
            for i in range(num_buffers - 1):
                torch.matmul(buffers[i], buffers[i + 1], out=result)
                # Add element-wise math to stress CUDA cores alongside Tensor Cores
                result.add_(0.001).clamp_(-10.0, 10.0)

            iterations += 1

            # Sync and log stats every 10 seconds
            if time.time() - last_log_time >= 10.0:
                torch.cuda.synchronize()
                remaining = int(duration_seconds - elapsed)
                mins, secs = divmod(remaining, 60)
                tflops = (iterations * (num_buffers - 1) * 2 * (matrix_size**3)) / (10.0 * 1e12)
                
                print(
                    f"[{mins:02d}:{secs:02d} left] "
                    f"Throughput: {tflops:.1f} TFLOPS | {get_gpu_stats()}"
                )
                
                iterations = 0
                last_log_time = time.time()

    except KeyboardInterrupt:
        print("\n🛑 Stress test stopped manually by user.")
    finally:
        torch.cuda.synchronize()
        del buffers, result
        torch.cuda.empty_cache()
        print("\n✅ Stress test complete. VRAM cleared.")

if __name__ == "__main__":
    stress_test(duration_minutes=15)
