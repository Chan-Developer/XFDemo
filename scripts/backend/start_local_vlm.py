"""在 L40 的预留卡空闲后启动正式视觉模型，不停止其他进程。"""
import argparse
import fcntl
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import yaml


ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT.parent / "sglang" / "config_2.yaml"
GPU_IDS = ("2", "3")
PORT = 9300


def query(kind, columns):
    output = subprocess.check_output(
        ["nvidia-smi", f"--query-{kind}={columns}", "--format=csv,nounits,noheader"],
        text=True, timeout=10,
    )
    return [line.strip() for line in output.splitlines() if line.strip()]


def idle_cards():
    """以 GPU UUID 对齐进程表和 CUDA 枚举，避免设备序号映射到其他卡。"""
    cards = {}
    for line in query("gpu", "index,uuid,memory.used,memory.free"):
        index, uuid, used, free = (s.strip() for s in line.split(","))
        cards[index] = (uuid, int(used), int(free))
    busy = set(query("compute-apps", "gpu_uuid"))
    selected = [cards[i] for i in GPU_IDS]
    if any(uuid in busy or used > 512 or free < 43000 for uuid, used, free in selected):
        return None
    return ",".join(uuid for uuid, _, _ in selected)


def wait_for_cards(minutes):
    deadline = time.monotonic() + minutes * 60
    previous = None
    while True:
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", PORT))
            except OSError as exc:
                raise SystemExit(f"端口 {PORT} 不可用，取消重复启动：{exc}") from exc
        devices = idle_cards()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SystemExit("等待 GPU 2、3 空闲超时，未启动模型")
        if devices and devices == previous:
            return devices
        previous = devices
        # 连续两次空闲才加载，避免在其他任务换批或切换进程时抢占显卡。
        time.sleep(min(remaining, 15 if devices else 30))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wait-minutes", type=int, default=10)
    args = parser.parse_args()
    config = yaml.safe_load(CONFIG.read_text())
    if (config["host"], config["port"], config["tensor-parallel-size"], config["served-model-name"]) != (
        "127.0.0.1", PORT, len(GPU_IDS), "XF-VLM"
    ):
        raise SystemExit("正式服务配置不匹配，取消启动")
    if not (Path(config["model-path"]) / "config.json").is_file():
        raise SystemExit("模型目录未就绪")
    lock_dir = ROOT / "runtime" / "pids"
    lock_dir.mkdir(parents=True, exist_ok=True)
    # 启动期间模型尚未监听端口，锁交给主进程，防止重复拉起。
    with (lock_dir / "xf-vlm-9300.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("已有模型启动任务或实例")
        os.set_inheritable(lock.fileno(), True)
        print(f"等待 GPU 2、3 同时空闲，限时 {args.wait_minutes} 分钟", flush=True)
        devices = wait_for_cards(args.wait_minutes)
        os.chdir(CONFIG.parent)
        os.environ.update(
            CUDA_VISIBLE_DEVICES=devices, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
            NCCL_IB_DISABLE="1", NCCL_P2P_DISABLE="1", NCCL_SOCKET_IFNAME="lo",
            MKL_NUM_THREADS="4", OMP_NUM_THREADS="4",
        )
        print("GPU 2、3 已空闲，启动本地模型", flush=True)
        os.execl(sys.executable, sys.executable, "-u", "-m", "sglang.launch_server", "--config", str(CONFIG))


if __name__ == "__main__":
    main()
