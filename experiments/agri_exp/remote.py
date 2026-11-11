from __future__ import annotations

import os
import shlex
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable, Mapping, Protocol, Sequence

from .collect import TRACKING_LOG, TRACKING_MISSING
from .envconfig import MONITORING, Env

TIMEOUT_RC = 124
MISSING_RC = 127
ROUTER_INSTALLED_FILES = (
    "setup-router.sh",
    "wan-profile.sh",
    "outage.sh",
    "traffic-counters.sh",
    "boot.sh",
    "lib/common.sh",
    "profiles.conf",
    "router.conf",
)


@dataclass(frozen=True)
class Result:
    rc: int
    stdout: str = ""
    stderr: str = ""


def _quote(argument: str) -> str:
    if argument == "~":
        return "~"
    if argument.startswith("~/"):
        return "~/" + shlex.quote(argument[2:])
    return shlex.quote(argument)


@dataclass(frozen=True)
class RemoteCmd:
    vm: str
    argv: tuple[str, ...]
    what: str
    cwd: str = ""
    env: tuple[tuple[str, str], ...] = ()
    sudo: bool = False
    timeout_s: float = 120.0
    check: bool = True

    def shell(self) -> str:
        parts = []
        if self.cwd:
            parts.append(f"cd {_quote(self.cwd)} &&")
        if self.sudo:
            parts.append("sudo -n")
        if self.env:
            parts.append("env " + " ".join(f"{key}={shlex.quote(value)}" for key, value in self.env))
        parts.append(" ".join(_quote(argument) for argument in self.argv))
        return " ".join(parts)


class CommandError(RuntimeError):
    def __init__(self, command: RemoteCmd, result: Result):
        tail = (result.stderr or result.stdout).strip().splitlines()[-3:]
        super().__init__(f"{command.vm}: {command.what} failed with exit {result.rc}: {' | '.join(tail)}")
        self.command = command
        self.result = result


class Handle(Protocol):
    def wait(self, timeout_s: float) -> Result: ...


class Executor(Protocol):
    dry_run: bool

    def run(self, command: RemoteCmd) -> Result: ...

    def start(self, command: RemoteCmd) -> Handle: ...


def _drain(stream, sink: list[str]) -> None:
    for line in stream:
        sink.append(line)


class SshProcess:
    def __init__(self, process: subprocess.Popen):
        self.process = process
        self._stdout: list[str] = []
        self._stderr: list[str] = []
        self._readers = [
            threading.Thread(target=_drain, args=(process.stdout, self._stdout), daemon=True),
            threading.Thread(target=_drain, args=(process.stderr, self._stderr), daemon=True),
        ]
        for reader in self._readers:
            reader.start()

    def _join(self) -> None:
        for reader in self._readers:
            reader.join(timeout=5)

    def wait(self, timeout_s: float) -> Result:
        try:
            rc = self.process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            self.kill()
            self._join()
            return Result(TIMEOUT_RC, "".join(self._stdout), f"timeout after {timeout_s:g} s")
        self._join()
        return Result(rc, "".join(self._stdout), "".join(self._stderr))

    def kill(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()


class SshExecutor:
    dry_run = False

    def __init__(self, env: Env, ssh_program: Sequence[str] = ("ssh",), local_shell: Sequence[str] = ("sh", "-c")):
        self.env = env
        self.ssh_program = tuple(ssh_program)
        self.local_shell = tuple(local_shell)

    def ssh_argv(self, host: str) -> list[str]:
        env = self.env
        argv = [
            *self.ssh_program,
            "-o", "BatchMode=yes",
            "-o", f"ConnectTimeout={env.connect_timeout_s}",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=4",
        ]
        if env.identity_file:
            argv += ["-i", os.path.expanduser(env.identity_file), "-o", "IdentitiesOnly=yes"]
        argv += list(env.ssh_options)
        argv += [f"{env.ssh_user}@{host}" if env.ssh_user else host, "--"]
        return argv

    def argv(self, command: RemoteCmd) -> list[str]:
        if command.vm == MONITORING:
            return [*self.local_shell, command.shell()]
        return [*self.ssh_argv(self.env.host_of(command.vm)), command.shell()]

    def start(self, command: RemoteCmd) -> SshProcess:
        process = subprocess.Popen(
            self.argv(command),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=os.name != "nt",
        )
        return SshProcess(process)

    def run(self, command: RemoteCmd) -> Result:
        try:
            process = self.start(command)
        except OSError as error:
            result = Result(MISSING_RC, "", str(error))
        else:
            try:
                result = process.wait(command.timeout_s)
            except BaseException:
                process.kill()
                raise
        if command.check and result.rc != 0:
            raise CommandError(command, result)
        return result


class _DoneHandle:
    def wait(self, timeout_s: float) -> Result:
        return Result(0)


class DryRunExecutor:
    dry_run = True

    def __init__(self, env: Env, out: Callable[[str], None] = print):
        self.env = env
        self.out = out
        self.commands: list[RemoteCmd] = []

    def _show(self, command: RemoteCmd) -> None:
        self.commands.append(command)
        self.out(f"    [{command.vm} {self.env.host_of(command.vm)}] $ {command.shell()}")

    def run(self, command: RemoteCmd) -> Result:
        self._show(command)
        return Result(1 if command.argv[:2] == ("test", "-e") else 0)

    def start(self, command: RemoteCmd) -> _DoneHandle:
        self._show(command)
        return _DoneHandle()


def split_devices(total: int, parts: int) -> list[int]:
    if parts < 1:
        raise ValueError("at least one Edge VM is needed")
    base, extra = divmod(total, parts)
    return [base + (1 if index < extra else 0) for index in range(parts)]


class Commands:
    def __init__(self, env: Env):
        self.env = env
        self.router_dir = env.router_dir.rstrip("/")
        self.compose_dir = env.repo_dir.rstrip("/") + "/infra/compose"

    def _router(self, script: str, *arguments: str, what: str, timeout_s: float = 60, check: bool = True) -> RemoteCmd:
        return RemoteCmd("router", (f"{self.router_dir}/{script}", *arguments), what, sudo=True, timeout_s=timeout_s, check=check)

    def wan_profile(self, profile: str) -> RemoteCmd:
        return self._router("wan-profile.sh", profile, what=f"wan-profile {profile}")

    def netem_show(self) -> RemoteCmd:
        return self._router("wan-profile.sh", "--status", what="read netem state", timeout_s=30, check=False)

    def outage(self, seconds: int, mode: str, grace_s: float) -> RemoteCmd:
        return self._router("outage.sh", str(seconds), mode, what=f"outage {seconds} s {mode}", timeout_s=seconds + grace_s, check=False)

    def outage_stop(self) -> RemoteCmd:
        return RemoteCmd("router", ("pkill", "-TERM", "-x", "outage.sh"), "stop outage", sudo=True, timeout_s=30, check=False)

    def counters_show(self) -> RemoteCmd:
        return self._router("traffic-counters.sh", "show", what="router counters", check=False)

    def switch_reset(self, vm: str, arch: str) -> RemoteCmd:
        return RemoteCmd(
            vm,
            ("bash", "switch-placement.sh", arch, "--vm", self.env.role_of(vm), "--reset-state", "--no-up"),
            f"reset state, {arch}",
            cwd=self.compose_dir,
            timeout_s=300,
        )

    def switch_up(self, vm: str, arch: str, profile: str, publisher: str, store_forward: str, settings: Mapping[str, str]) -> RemoteCmd:
        arguments = [
            "bash", "switch-placement.sh", arch, "--vm", self.env.role_of(vm), "--metrics", "--no-fleet", "--no-infra",
            "--net-profile", profile, "--gateway-publisher", publisher, "--store-and-forward", store_forward,
        ]
        for key, value in settings.items():
            arguments += ["--set", f"{key}={value}"]
        arguments.append("--wait")
        return RemoteCmd(vm, tuple(arguments), f"start services, {arch}", cwd=self.compose_dir, timeout_s=300)

    def fleet_start(self, vm: str) -> RemoteCmd:
        return RemoteCmd(vm, ("bash", "compose.sh", "--vm", "edge", "up", "-d", "vsensors"), "start fleet", cwd=self.compose_dir, timeout_s=180)

    def fleet_stop(self, vm: str) -> RemoteCmd:
        return RemoteCmd(vm, ("bash", "compose.sh", "--vm", "edge", "stop", "vsensors"), "stop fleet", cwd=self.compose_dir, timeout_s=120)

    def stack_stop(self, vm: str) -> RemoteCmd:
        return RemoteCmd(
            vm,
            ("bash", "stop-services.sh", "--vm", self.env.role_of(vm)),
            "stop placement services",
            cwd=self.compose_dir,
            timeout_s=300,
            check=False,
        )

    def infra_status(self, vm: str) -> RemoteCmd:
        return RemoteCmd(
            vm,
            ("docker", "ps", "-a", "--filter", f"label=com.docker.compose.project=agri-{self.env.role_of(vm)}", "--format", "{{.Names}}\t{{.State}}\t{{.Status}}"),
            "infrastructure containers",
            timeout_s=30,
            check=False,
        )

    def labels_present(self, vm: str) -> RemoteCmd:
        return RemoteCmd(vm, ("test", "-e", self.env.labels_csv), "check old labels", timeout_s=30, check=False)

    def labels_read(self, vm: str) -> RemoteCmd:
        return RemoteCmd(vm, ("cat", self.env.labels_csv), "read labels", timeout_s=120, check=False)

    def chrony(self, vm: str) -> RemoteCmd:
        return RemoteCmd(vm, ("chronyc", "-n", "-c", "-m", "tracking", "sources", "sourcestats"), "clock offset", timeout_s=30, check=False)

    def tracking_log(self, vm: str, start: float, end: float) -> RemoteCmd:
        since = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(int(start)))
        until = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(int(end) + 1))
        script = (
            f'test -r {TRACKING_LOG} || echo {TRACKING_MISSING}; '
            f'cat {TRACKING_LOG}.1 {TRACKING_LOG} 2>/dev/null | awk -v from="$1" -v to="$2" '
            "'($1 \" \" $2) >= from && ($1 \" \" $2) <= to'"
        )
        return RemoteCmd(vm, ("sh", "-c", script, "sh", since, until), "chrony tracking log", timeout_s=60, check=False)

    def git_head(self, vm: str) -> RemoteCmd:
        return RemoteCmd(vm, ("git", "-C", self.env.repo_dir, "log", "-1", "--format=%H %cI"), "git version", timeout_s=30, check=False)

    def router_scripts_hash(self) -> RemoteCmd:
        files = [f"{self.router_dir}/{name}" for name in ROUTER_INSTALLED_FILES]
        return RemoteCmd("router", ("sha256sum", *files), "router script hashes", timeout_s=30, check=False)

    def images(self, vm: str) -> RemoteCmd:
        return RemoteCmd(
            vm,
            ("docker", "ps", "--filter", f"label=com.docker.compose.project=agri-{self.env.role_of(vm)}", "--format", "{{.Names}} {{.Image}}"),
            "container images",
            timeout_s=30,
            check=False,
        )
