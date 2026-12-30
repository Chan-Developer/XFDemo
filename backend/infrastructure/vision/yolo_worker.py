"""一个后端进程复用一个独立的 YOLO 解释器，串行读取结果，不对外监听。"""
import atexit
import json
import socket
import subprocess
import threading
import time
from pathlib import Path


class DetectionWorker:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = self.channel = self.key = None
        self.sequence = 0

    def _stop(self):
        if self.channel:
            self.channel.close()
        if self.process:
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
        self.process = self.channel = self.key = None

    def close(self):
        with self.lock:
            self._stop()

    def _start(self, command, key):
        self._stop()
        self.channel, child = socket.socketpair()
        with child:
            fd = child.fileno()
            self.process = subprocess.Popen(
                [*command, "--worker-fd", str(fd)], pass_fds=(fd,),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            )
        self.key = key

    def predict(self, command, timeout):
        deadline = time.monotonic() + timeout
        if not self.lock.acquire(timeout=timeout):
            raise TimeoutError("YOLO worker queue timeout")
        try:
            # 参数中只有图片路径随请求变化；替换同路径权重也必须重新加载。
            args = list(command)
            index = args.index("--image")
            image = args[index+1]
            del args[index:index+2]
            weights = Path(args[args.index("--weights")+1]).stat()
            key = (tuple(args), weights.st_ino, weights.st_size, weights.st_mtime_ns)
            if self.key != key or self.process.poll() is not None:
                self._start(args, key)
            self.sequence += 1
            self.channel.settimeout(max(.01, deadline-time.monotonic()))
            self.channel.sendall((json.dumps([self.sequence, image])+"\n").encode())
            data = bytearray()
            while not data.endswith(b"\n"):
                if deadline <= time.monotonic():
                    raise TimeoutError("YOLO worker timeout")
                self.channel.settimeout(max(.01, deadline-time.monotonic()))
                chunk = self.channel.recv(65536)
                if not chunk or len(data)+len(chunk) > 1024*1024:
                    raise RuntimeError("invalid YOLO worker reply")
                data.extend(chunk)
            seq, result = json.loads(data)
            if seq != self.sequence or result.get("image") != image or not isinstance(result.get("detections"), list):
                raise RuntimeError("YOLO worker request mismatch")
            return result
        except Exception:
            # 超时或协议异常后丢弃旧连接，以免下一次读到上一次的响应。
            self._stop()
            raise
        finally:
            self.lock.release()


worker = DetectionWorker()
atexit.register(worker.close)
