from __future__ import annotations

import socket
import subprocess
import time
from typing import Callable, Sequence

from .field_env import HUB, HUB_BROKER_HOST, FieldEnv
from .field_orchestrator import FieldExecutor

HUB_BROKER_PORT = 1883
OPEN_WAIT_S = 15.0
OPEN_POLL_S = 0.2
STOP_WAIT_S = 5.0


class ForwardError(RuntimeError):
    pass


def port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


class HubForward:
    def __init__(
        self,
        env: FieldEnv,
        spawn: Callable[[Sequence[str]], subprocess.Popen] = subprocess.Popen,
        is_open: Callable[[str, int], bool] = port_open,
        sleep: Callable[[float], None] = time.sleep,
        open_wait_s: float = OPEN_WAIT_S,
    ):
        self.env = env
        self.spawn = spawn
        self.is_open = is_open
        self.sleep = sleep
        self.open_wait_s = open_wait_s
        self.process = None

    def argv(self) -> list[str]:
        base = FieldExecutor(self.env).ssh_argv(self.env.host_of(HUB))
        options = ["-N", "-o", "ExitOnForwardFailure=yes", "-L", f"{HUB_BROKER_HOST}:{self.env.hub_forward_port}:{HUB_BROKER_HOST}:{HUB_BROKER_PORT}"]
        return [*base[:-2], *options, base[-2]]

    def start(self) -> None:
        port = self.env.hub_forward_port
        if self.is_open(HUB_BROKER_HOST, port):
            raise ForwardError(f"local port {port} is already in use, set hub_forward_port")
        self.process = self.spawn(self.argv())
        waited = 0.0
        while waited < self.open_wait_s:
            if self.process.poll() is not None:
                raise ForwardError(f"ssh forward to the hub broker ended with exit {self.process.returncode}")
            if self.is_open(HUB_BROKER_HOST, port):
                return
            self.sleep(OPEN_POLL_S)
            waited += OPEN_POLL_S
        self.stop()
        raise ForwardError(f"ssh forward to the hub broker did not open port {port} in {self.open_wait_s:.0f} s")

    def stop(self) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            self.process.kill()
