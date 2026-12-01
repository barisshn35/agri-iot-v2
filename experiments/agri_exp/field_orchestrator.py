from __future__ import annotations

import base64
import csv
import json
import math
import os
import re
import shutil
import traceback
from pathlib import Path
from typing import Any, Callable

from . import __version__, collect
from .capture import Capture
from .field_collect import (
    FAULT_COLUMNS,
    FIELD_TOPICS,
    INDEX_COLUMNS,
    RAW_BROKERS,
    TRAFFIC_COLUMNS,
    config_check,
    expected_readings,
    fault_row,
    firmware_check,
    link_outages,
    link_summary,
    parse_fault_stdout,
    parse_fault_verify,
    parse_wan_row,
    parse_wifi,
    read_field_messages,
    stations_by_node,
    traffic_row,
    write_f1_files,
    write_f2_files,
)
from .field_ap import STATIONS, TXPOWER, lease_problems, parse_leases
from .field_ap import field_ap as make_field_ap
from .field_env import CLOUD, HUB, MONITORING, FieldEnv
from .field_matrix import FIELD_DEVICES, FIELD_PROFILE, WEAK_PHYSICAL, WEAK_TXPOWER, FieldCondition, FieldMatrix
from .progress import EtaTracker, Progress
from .orchestrator import PANEL_CHECK_ATTEMPTS, PANEL_CHECK_WAIT_S, CampaignAbort, CampaignReport, Clock, RunFailed
from .remote import TIMEOUT_RC, CommandError, Executor, RemoteCmd, Result, SshExecutor
from .state import FAILED, INCOMPLETE, INTERRUPTED, INVALID, OK, RUNNING, StateFile

FIELD_PHASES = (
    "versions",
    "firmware",
    "reset",
    "services",
    "capture",
    "warmup",
    "measure",
    "outage",
    "recovery",
    "drain",
    "capture_stop",
    "teardown",
    "collect",
)
IDLE = "idle"
META_FORMAT = 1
FAULT_GRACE_S = 300.0
FAULT_STOP_WAIT_S = 200.0
FAULT_DURATION_TOLERANCE_S = 5.0
FAULT_NOT_RESTORED = 4
FAULT_TARGETS = {"wan": "hub", "hub": "hub", "node": "n2"}
FAULT_ACTIVE = 3
RESTORED_SIGNAL_CODES = (129, 130, 131, 143)
CONFIG_CHANNELS = ("mqtt", "flash")
NODES = ("n1", "n2")
STIMULUS_NODE = "n1"
STIMULUS_PERIOD_S = 140
STIMULUS_DRY_S = 70
STIMULUS_DRY_PCT = 20
STIMULUS_WET_PCT = 60
FAULT_INTO_DRY_S = 15
CONFIG_SETTLE_S = 30.0
STIMULUS_SLIP_WARN_S = 5.0
DHCP_CONF = "/etc/dnsmasq.d/agri-field.conf"
TXPOWER_TOLERANCE_DBM = 0.01
WIFI_BYTES_IFACE = "iface"
WIFI_PS_NONE = "none"
DRY_PREVIOUS_GOVERNOR = "<previous>"
WIFI_BYTES_NFT = "nft"
POSITION_WEAK = "weak"
POSITION_NORMAL = "normal"
CONFIG_LINE = re.compile(r"^device=(n[12]) cfg=([0-9a-f]{12})$", re.M)
Operator = Callable[[str], Any]


class RunInvalid(Exception):
    pass


class FieldCommands:
    def __init__(self, env: FieldEnv):
        self.env = env
        self.local = env.hub_repo_dir.rstrip("/")
        self.cloud_compose = env.repo_dir.rstrip("/") + "/infra/compose"
        self.state_dir = env.monitoring_state_dir.rstrip("/")

    def hub_reset(self, arch: str) -> RemoteCmd:
        return RemoteCmd(HUB, ("bash", "field/switch-mode.sh", arch, "--reset-state", "--no-up"), f"reset hub, {arch}", cwd=self.local, timeout_s=300)

    def hub_up(self, arch: str, tls: bool, settings: dict[str, str]) -> RemoteCmd:
        arguments = ["bash", "field/switch-mode.sh", arch, "--tls", "on" if tls else "off", "--metrics"]
        if self.env.profile_on:
            arguments += ["--hub-profile", self.env.hub_profile]
        for key, value in settings.items():
            arguments += ["--set", f"{key}={value}"]
        arguments.append("--wait")
        return RemoteCmd(HUB, tuple(arguments), f"start hub, {arch}", cwd=self.local, timeout_s=300)

    def hub_stop(self) -> RemoteCmd:
        return RemoteCmd(HUB, ("bash", "infra/compose/compose.sh", "--vm", "hub", "stop"), "stop hub", cwd=self.local, env=(("AGRI_ALL_PROFILES", "1"),), timeout_s=300, check=False)

    def cloud_reset(self, arch: str) -> RemoteCmd:
        return RemoteCmd(CLOUD, ("bash", "switch-placement.sh", arch, "--vm", "cloud", "--reset-state", "--no-up"), f"reset cloud, {arch}", cwd=self.cloud_compose, timeout_s=300)

    def cloud_up(self, arch: str, settings: dict[str, str]) -> RemoteCmd:
        arguments = ["bash", "switch-placement.sh", arch, "--vm", "cloud", "--metrics", "--no-fleet", "--net-profile", FIELD_PROFILE, "--gateway-publisher", "sf_queue", "--store-and-forward", "on"]
        for key, value in settings.items():
            arguments += ["--set", f"{key}={value}"]
        arguments.append("--wait")
        return RemoteCmd(CLOUD, tuple(arguments), f"start cloud, {arch}", cwd=self.cloud_compose, timeout_s=300)

    def cloud_stop(self) -> RemoteCmd:
        return RemoteCmd(CLOUD, ("bash", "stop-services.sh", "--vm", "cloud"), "stop cloud placement services", cwd=self.cloud_compose, timeout_s=300, check=False)

    def wan_start(self, run_id: str) -> RemoteCmd:
        nodes = self.env.node_args() if self.env.lan_ap else ()
        return RemoteCmd(HUB, (f"{self.local}/field/wan-counter.sh", "start", run_id, "--force", *nodes), "start WAN counter", sudo=True, timeout_s=60)

    def wan_stop(self, run_id: str) -> RemoteCmd:
        return RemoteCmd(HUB, (f"{self.local}/field/wan-counter.sh", "stop", run_id), "stop WAN counter", sudo=True, timeout_s=60, check=False)

    def node_config(self, device: str, arch: str, tls: bool, run_id: str, stimulus: str | None) -> RemoteCmd:
        arguments = ["bash", "field/node-config.sh", device, "--arch", arch, "--tls", "on" if tls else "off", "--run-id", run_id]
        if stimulus:
            arguments += ["--stimulus", stimulus]
        return RemoteCmd(HUB, tuple(arguments), f"configure {device}", cwd=self.local, timeout_s=60)

    def fault(self, kind: str, seconds: int) -> RemoteCmd:
        extra: tuple[str, ...] = ("--block-all", "--verify", *self.env.node_args()) if self.env.lan_ap and kind == "wan" else ()
        return RemoteCmd(HUB, (f"{self.local}/field/fault.sh", kind, str(seconds), *extra), f"fault {kind} {seconds} s", sudo=True, timeout_s=seconds + FAULT_GRACE_S, check=False)

    def fault_stop(self) -> RemoteCmd:
        if self.env.lan_ap:
            return RemoteCmd(HUB, (f"{self.local}/field/fault.sh", "stop"), "stop fault", sudo=True, timeout_s=30, check=False)
        return RemoteCmd(HUB, ("pkill", "-TERM", "-x", "fault.sh"), "stop fault", sudo=True, timeout_s=30, check=False)

    def wifi_counters(self) -> RemoteCmd:
        base = f"/sys/class/net/{self.env.wifi_if}/statistics"
        return RemoteCmd(HUB, ("cat", f"{base}/tx_bytes", f"{base}/rx_bytes"), "Wi-Fi counters", timeout_s=30, check=False)

    def txpower_fixed(self, mbm: int) -> RemoteCmd:
        return RemoteCmd(HUB, ("iw", "dev", self.env.wifi_if, "set", "txpower", "fixed", str(mbm)), f"Wi-Fi transmit power {mbm} mBm", sudo=True, timeout_s=30, check=False)

    def txpower_auto(self) -> RemoteCmd:
        return RemoteCmd(HUB, ("iw", "dev", self.env.wifi_if, "set", "txpower", "auto"), "Wi-Fi transmit power auto", sudo=True, timeout_s=30, check=False)

    def wifi_info(self) -> RemoteCmd:
        return RemoteCmd(HUB, ("iw", "dev", self.env.wifi_if, "info"), "Wi-Fi interface info", timeout_s=30, check=False)

    def station_dump(self) -> RemoteCmd:
        return RemoteCmd(HUB, ("iw", "dev", self.env.wifi_if, "station", "dump"), "Wi-Fi station list", sudo=True, timeout_s=30, check=False)

    def node_macs(self) -> RemoteCmd:
        return RemoteCmd(HUB, ("cat", DHCP_CONF), "node MAC addresses", timeout_s=30, check=False)

    def power_script(self, *arguments: str) -> tuple[str, ...]:
        return ("python3", f"{self.local}/field/hub-power.py", *arguments)

    def power_start(self, run_id: str) -> RemoteCmd:
        return RemoteCmd(HUB, self.power_script("record", "--run-id", run_id), "hub power logger", timeout_s=172800, check=False)

    def power_stop(self) -> RemoteCmd:
        return RemoteCmd(HUB, ("pkill", "-TERM", "-f", "field/hub-power.py record"), "stop hub power logger", timeout_s=30, check=False)

    def power_show(self, run_id: str) -> RemoteCmd:
        return RemoteCmd(HUB, self.power_script("show", "--run-id", run_id), "hub power samples", timeout_s=120, check=False)

    def battery(self) -> RemoteCmd:
        return RemoteCmd(HUB, self.power_script("battery"), "hub battery state", timeout_s=30, check=False)

    def governor(self, value: str) -> RemoteCmd:
        return RemoteCmd(HUB, (f"{self.local}/field/cpu-governor.sh", "set", value), f"CPU governor {value}", sudo=True, timeout_s=30, check=False)

    def chrony(self, vm: str) -> RemoteCmd:
        return RemoteCmd(vm, ("chronyc", "-c", "tracking"), "clock offset", timeout_s=30, check=False)

    def git_head(self, vm: str) -> RemoteCmd:
        directory = self.local if vm == HUB else self.env.repo_dir
        return RemoteCmd(vm, ("git", "-C", directory, "log", "-1", "--format=%H %cI"), "git version", timeout_s=30, check=False)

    def images(self, vm: str) -> RemoteCmd:
        return RemoteCmd(vm, ("docker", "ps", "--filter", f"label=com.docker.compose.project=agri-{vm}", "--format", "{{.Names}} {{.Image}}"), "container images", timeout_s=30, check=False)

    def state_write(self, data: dict[str, Any]) -> RemoteCmd:
        encoded = base64.b64encode(json.dumps(data, separators=(",", ":")).encode()).decode()
        script = 'printf %s "$1" | base64 -d > "$2.tmp" && chmod 0644 "$2.tmp" && mv "$2.tmp" "$2"'
        return RemoteCmd(MONITORING, ("sh", "-c", script, "field-state", encoded, f"{self.state_dir}/current.json"), "panel state", timeout_s=30, check=False)

    def state_read(self) -> RemoteCmd:
        return RemoteCmd(MONITORING, ("cat", f"{self.state_dir}/current.json"), "read panel state", timeout_s=30, check=False)

    def panel_state(self) -> RemoteCmd:
        return RemoteCmd(MONITORING, ("curl", "-fsS", "--max-time", "5", self.env.panel_internal_url), "panel broker state", timeout_s=30, check=False)


class FieldOrchestrator:
    def __init__(
        self,
        env: FieldEnv,
        matrix: FieldMatrix,
        executor: Executor,
        capture: Capture,
        *,
        campaign_dir: Path,
        state: StateFile | None,
        clock: Clock | None = None,
        out: Callable[[str], None] = print,
        operator: Operator = input,
        max_consecutive_failures: int = 3,
        config_channel: str = "mqtt",
        progress: Progress | None = None,
        block_reps: int | None = None,
    ):
        if config_channel not in CONFIG_CHANNELS:
            raise ValueError(f"config channel must be one of {CONFIG_CHANNELS}")
        self.env = env
        self.matrix = matrix
        self.executor = executor
        self.capture = capture
        self.commands = FieldCommands(env)
        self.campaign_dir = Path(campaign_dir)
        self.state = state
        self.clock = clock or Clock()
        self.out = out
        self.operator = operator
        self.max_consecutive_failures = max_consecutive_failures
        self.config_channel = config_channel
        self.block_reps = block_reps
        self._heartbeats: dict[str, dict[str, Any]] = {}
        self.dry = executor.dry_run
        self._capture_active = False
        self._capture_status: dict[str, Any] = {}
        self._fault_handle = None
        self._counter_run: str | None = None
        self._current_meta: dict[str, Any] | None = None
        self._versions: dict[str, Any] | None = None
        self._finished: set[str] = set()
        self._remaining: list[FieldCondition] = []
        self._run_started = 0.0
        self._wan_state: str | None = None
        self._flashed = self._stored_firmware()
        self.state_failures = 0
        self.weak_method = env.weak_method
        self.progress = progress
        self._eta = EtaTracker()
        self._uses_txpower = matrix.has_weak() and env.weak_method == WEAK_TXPOWER
        self.ap = make_field_ap(env)
        if self._uses_txpower:
            self.ap.require(TXPOWER, "weak_method txpower")
        self._txpower_dirty = False
        self._macs: dict[str, str] | None = None
        self._leases_checked = False
        self._power_handle: Any = None
        self._power_run: str | None = None
        self._governor_previous: str | None = None
        self._gate_state: dict[str, Any] | None = None
        self._rssi_samples: list[tuple[str, float, float]] = []
        self._n1_weak = bool(self.state and self.state.data.get("n1_position") == POSITION_WEAK)

    def _stored_firmware(self) -> tuple[str, bool] | None:
        stored = self.state.data.get("firmware") if self.state else None
        return (stored["arch"], stored["tls"]) if stored else None

    def _say(self, text: str) -> None:
        if self.dry:
            self.out(f"    [operator] {text}")
            return
        if self.progress:
            self.progress.wait_operator(text)
        try:
            self.operator(text)
        except EOFError as error:
            raise CampaignAbort(f"no operator to answer: {text}") from error
        finally:
            if self.progress:
                self.progress.operator_done()

    def publish_idle(self) -> None:
        self._push_state(
            {
                "phase": IDLE,
                "run_id": None,
                "family": None,
                "condition": None,
                "round": None,
                "phase_started_at": self.clock.now(),
                "phase_ends_at": None,
                "done": self._done_count(),
                "total": len(self.matrix.conditions),
                "eta_s": None,
                "placement": None,
                "profile": None,
                "wan_state": self._wan_state,
                "updated_at": self.clock.now(),
            }
        )

    def _push_state(self, data: dict[str, Any]) -> bool:
        try:
            result = self.executor.run(self.commands.state_write(data))
        except KeyboardInterrupt:
            raise
        except Exception as error:
            result = Result(1, "", str(error))
        if result.rc != 0:
            self.state_failures += 1
            self.out(f"  warning: panel state not written on Monitoring: {result.stderr.strip()[:200]}")
            return False
        return True

    def _done_count(self) -> int:
        if self.state:
            return sum(1 for run_id in self.state.plan if self.state.status(run_id) in (OK, INVALID, INCOMPLETE, FAILED))
        return len(self._finished)

    def _publish_phase(self, condition: FieldCondition, phase: str, moment: float, duration_s: float | None) -> None:
        elapsed = max(0.0, moment - self._run_started)
        eta = max(0.0, condition.estimate_s() - elapsed) + sum(item.estimate_s() for item in self._remaining)
        self._push_state(
            {
                "phase": phase,
                "run_id": condition.run_id,
                "family": condition.experiment,
                "condition": {
                    "arch": condition.arch,
                    "profile": FIELD_PROFILE,
                    "devices": FIELD_DEVICES,
                    "outage_s": condition.fault_s,
                    "store_forward": True,
                },
                "round": condition.rep + 1,
                "phase_started_at": moment,
                "phase_ends_at": None if duration_s is None else moment + duration_s,
                "done": self._done_count(),
                "total": len(self.matrix.conditions),
                "eta_s": round(eta, 1),
                "placement": condition.arch,
                "profile": FIELD_PROFILE,
                "wan_state": self._wan_state,
                "updated_at": moment,
            }
        )

    def run(self, run_ids: list[str]) -> CampaignReport:
        self.publish_idle()
        if self.progress:
            self.progress.start_heartbeat()
        report = CampaignReport()
        conditions = self.matrix.by_run_id()
        consecutive = 0
        self._remaining = [conditions[run_id] for run_id in run_ids]
        try:
            if run_ids and self._uses_txpower and not self.dry and not self._restore_txpower():
                report.aborted = self._power_text("is not on auto before the campaign, check 'iw dev {wifi_if} info' on the hub",
                                                  "is not on default before the campaign, check it with 'bash field/ap-mikrotik.sh txpower-get' on the hub")
                self.out(f"campaign stopped: {report.aborted}")
                if self.progress:
                    self.progress.fail(report.aborted)
                return report
            for number, run_id in enumerate(run_ids, 1):
                self.out(f"=== [{number}/{len(run_ids)}] {run_id}")
                self._remaining = self._remaining[1:]
                try:
                    status = self.run_one(conditions[run_id], number)
                except KeyboardInterrupt:
                    report.statuses[run_id] = INTERRUPTED
                    report.interrupted = run_id
                    self._note_position()
                    if self.progress:
                        self.progress.fail(f"{run_id}: stopped by the operator", kind="interrupted")
                    return report
                except CampaignAbort as error:
                    report.statuses[run_id] = FAILED
                    report.aborted = str(error)
                    self.out(f"campaign stopped: {error}")
                    self._note_position()
                    if self.progress:
                        self.progress.fail(f"{run_id}: {error}")
                    return report
                self._eta.record(self.clock.now() - self._run_started, conditions[run_id].estimate_s())
                report.statuses[run_id] = status
                consecutive = consecutive + 1 if status == FAILED else 0
                if consecutive >= self.max_consecutive_failures:
                    report.aborted = f"{consecutive} runs failed in a row"
                    self.out(f"campaign stopped: {report.aborted}")
                    if self.progress:
                        self.progress.fail(report.aborted)
                    self.reset_testbed()
                    self._note_position()
                    return report
            if run_ids and not self.dry:
                self.reset_testbed()
                self.leave_weak_position()
            return report
        finally:
            if self._txpower_dirty and not self.dry and not self._restore_txpower(self._current_meta):
                self.out(f"  warning: {self._power_text('is not back on auto', 'is not back on default')}, run '{self.ap.restore_hint()}' on the hub")
            self.publish_idle()
            if self.progress:
                self.progress.stop_heartbeat()
                self.progress.idle(self._campaign_progress())

    def _power_text(self, hostapd: str, other: str) -> str:
        if self.env.lan_ap:
            return f"the {self.ap.name} transmit power {other}"
        return f"the Wi-Fi transmit power of {self.env.wifi_if} " + hostapd.format(wifi_if=self.env.wifi_if)

    def check_field_ap(self) -> None:
        command = self.ap.ready_cmd()
        if command is None:
            return
        result = self._soft(command)
        if not self.dry:
            problem = self.ap.ready_problem(result)
            if problem:
                raise CampaignAbort(f"field AP not ready, the run did not start: {problem}")
        if self._leases_checked:
            return
        leases = self.ap.leases_cmd()
        if leases is not None:
            answer = self._soft(leases)
            if not self.dry:
                if answer.rc != 0:
                    raise CampaignAbort(f"cannot read the MikroTik static leases, exit {answer.rc}: {answer.stderr.strip()[:200]}")
                problems = lease_problems(parse_leases(answer.stdout), self.env.node_macs, self.env.node_ips)
                if problems:
                    raise CampaignAbort("node_macs and node_ips do not match the MikroTik leases: " + "; ".join(problems))
        self._leases_checked = True

    def block_index(self, condition: FieldCondition) -> int | None:
        return None if self.block_reps is None else condition.rep // self.block_reps + 1

    def battery_gate(self) -> dict[str, Any] | None:
        if not self.env.gate_on:
            return None
        while True:
            result = self._soft(self.commands.battery())
            if self.dry:
                self.out(f"    [operator] when the hub is not on battery or below {self.env.battery_min_pct} %: wait for the operator")
                return None
            try:
                state = json.loads(result.stdout) if result.rc == 0 else {}
            except ValueError:
                state = {}
            capacity = state.get("capacity_pct")
            if not state:
                problem = f"the hub battery state is unreadable, exit {result.rc}: {result.stderr.strip()[:200]}"
            elif not state.get("present"):
                problem = "the hub has no battery, this run measures the hub on battery"
            elif state.get("status") != "Discharging":
                problem = f"the hub battery is {state.get('status')}, not Discharging: unplug the charger"
            elif not isinstance(capacity, int) or capacity < self.env.battery_min_pct:
                problem = f"the hub battery is at {capacity} %, below {self.env.battery_min_pct} %: charge it, then unplug the charger"
            else:
                return state
            self._say(f"Hub battery: {problem}. Press Enter to check again")

    def _set_governor(self, meta: dict[str, Any]) -> None:
        if not self.env.governor_on:
            return
        result = self.executor.run(self.commands.governor("performance"))
        if self.dry:
            self._governor_previous = DRY_PREVIOUS_GOVERNOR
            return
        values = dict(re.findall(r"(\w+)=(\S*)", result.stdout.split(" reason=")[0]))
        reason = result.stdout.split(" reason=", 1)[1].strip() if " reason=" in result.stdout else ("" if result.rc == 0 else f"exit {result.rc}: {result.stderr.strip()[:200]}")
        meta["cpu_governor"] = {"requested": "performance", "previous": values.get("previous") or None, "applied": values.get("applied") or None, "reason": reason, "restored": None}
        previous = values.get("previous")
        self._governor_previous = previous if previous and previous != values.get("applied") else None
        if self._governor_previous is None:
            meta["cpu_governor"]["restored"] = True

    def _restore_governor(self, meta: dict[str, Any] | None) -> None:
        previous, self._governor_previous = self._governor_previous, None
        if previous is None:
            return
        result = self._soft(self.commands.governor(previous))
        if meta is not None and isinstance(meta.get("cpu_governor"), dict):
            meta["cpu_governor"]["restored"] = result.rc == 0
        if result.rc != 0 and not self.dry:
            self.out(f"  warning: the CPU governor did not go back to {previous}, run 'sudo {self.commands.local}/field/cpu-governor.sh set {previous}' on the hub")

    def _start_power(self, condition: FieldCondition) -> None:
        if not self.env.power_on:
            return
        self._power_handle = self.executor.start(self.commands.power_start(condition.run_id))
        self._power_run = condition.run_id

    def _stop_power(self, run_dir: Path | None, meta: dict[str, Any] | None) -> None:
        handle, self._power_handle = self._power_handle, None
        run_id, self._power_run = self._power_run, None
        if handle is None or run_id is None:
            return
        self._soft(self.commands.power_stop())
        try:
            handle.wait(60)
        except (Exception, KeyboardInterrupt) as error:
            self.out(f"  warning: the hub power logger did not end: {error}")
        if run_dir is None or meta is None:
            return
        result = self._soft(self.commands.power_show(run_id))
        if self.dry:
            return
        lines = result.stdout.splitlines()
        summary_lines = [line for line in lines if line.startswith("summary=")]
        try:
            summary = json.loads(summary_lines[-1][len("summary="):]) if summary_lines else None
        except ValueError:
            summary = None
        if summary is None:
            meta["hub_power"] = {"sources": [], "absent": {"all": f"hub-power.py show gave no summary, exit {result.rc}: {result.stderr.strip()[:200]}"}, "samples": 0}
            meta["warnings"].append("hub_power: no samples from the hub")
            return
        csv_text = "\n".join(line for line in lines if not line.startswith("summary=")) + "\n"
        (run_dir / "hub_power.csv").write_text(csv_text, encoding="utf-8")
        meta["hub_power"] = summary
        if not summary.get("sources"):
            meta["warnings"].append("hub_power: no source on the hub: " + "; ".join(f"{key}: {value}" for key, value in (summary.get("absent") or {}).items()))

    def run_one(self, condition: FieldCondition, plan_index: int = 0) -> str:
        self.check_field_ap()
        self._gate_state = self.battery_gate()
        run_dir = self.campaign_dir / condition.run_id
        attempt = self.state.attempts(condition.run_id) + 1 if self.state else 1
        if not self.dry:
            self._retire_old_attempt(condition, run_dir, attempt)
            run_dir.mkdir(parents=True)
        meta = self._new_meta(condition, plan_index, attempt)
        self._current_meta = meta
        self._run_started = self.clock.now()
        if self.progress:
            self.progress.start_run(condition.run_id, FIELD_PHASES)
        if self.state:
            self.state.mark(condition.run_id, RUNNING, self.clock.now())
        try:
            self._lifecycle(condition, run_dir, meta)
            status = self._classify(meta)
        except KeyboardInterrupt:
            meta["error"] = "stopped by the operator"
            self.out("stopping: restoring the fault and stopping services")
            self.reset_testbed()
            self._finish(condition, run_dir, meta, INTERRUPTED)
            raise
        except CampaignAbort as error:
            meta["error"] = str(error)
            self.reset_testbed()
            self._finish(condition, run_dir, meta, FAILED)
            raise
        except RunInvalid as error:
            meta["error"] = str(error)
            self.out(f"run invalid: {error}")
            self.reset_testbed()
            self._finish(condition, run_dir, meta, INVALID)
            return INVALID
        except Exception as error:
            meta["error"] = f"{type(error).__name__}: {error}"
            meta["traceback"] = traceback.format_exc(limit=5)
            self.out(f"run failed: {meta['error']}")
            self.reset_testbed()
            self._finish(condition, run_dir, meta, FAILED)
            return FAILED
        self._finish(condition, run_dir, meta, status)
        return status

    def _retire_old_attempt(self, condition: FieldCondition, run_dir: Path, attempt: int) -> None:
        if not run_dir.exists():
            return
        attempts_dir = self.campaign_dir / "_attempts"
        attempts_dir.mkdir(parents=True, exist_ok=True)
        target = attempts_dir / f"{condition.run_id}.{attempt - 1}"
        suffix = 0
        while target.exists():
            suffix += 1
            target = attempts_dir / f"{condition.run_id}.{attempt - 1}.{suffix}"
        shutil.move(str(run_dir), str(target))

    def _new_meta(self, condition: FieldCondition, plan_index: int, attempt: int) -> dict[str, Any]:
        return {
            "format": META_FORMAT,
            "target": "field",
            "run_id": condition.run_id,
            "status": RUNNING,
            "error": None,
            "seed": condition.seed,
            "attempt": attempt,
            "plan_index": plan_index,
            "block_index": self.block_index(condition),
            "matrix": {"name": self.matrix.name, "sha256": self.matrix.sha256, "seed": self.matrix.seed},
            "condition": condition.factors(),
            "timing": condition.timing_dict(),
            "phases": {},
            "window": None,
            "fault": None,
            "firmware": None,
            "firmware_check": None,
            "config": None,
            "config_check": None,
            "panel_check": None,
            "panel_state_failures": 0,
            "gaps": [],
            "warnings": [],
            "brokers": {},
            "messages": None,
            "wan": None,
            "wifi": None,
            "expected_readings": None,
            "clock_offset": {"start": {}, "end": {}, "max_abs_offset_ms": None},
            "versions": {},
            "hub_label": self.env.hub_label,
            "hub_profile": self.env.hub_profile,
            "hub_power": None,
            "battery_gate": self._gate_state,
            "cpu_governor": None,
            "wifi_link": {
                "wifi": condition.wifi,
                "method": self.weak_method if self.matrix.has_weak() else None,
                "block": condition.weak and self.weak_method == WEAK_PHYSICAL,
                "position_prompt": None,
                "txpower": None,
                "band_dbm": list(self.env.weak_rssi_dbm) if condition.weak else None,
                "warmup_rssi_dbm": None,
                "warmup_heartbeats": None,
                "stations": {"start": None, "end": None},
                "window": None,
            },
        }

    def _place_n1(self, condition: FieldCondition, meta: dict[str, Any]) -> None:
        if self.weak_method != WEAK_PHYSICAL or condition.has_fault or condition.weak == self._n1_weak:
            return
        if condition.weak:
            self._say("Move N1 to the weak Wi-Fi position, then press Enter. It stays there for the whole weak block")
            meta["wifi_link"]["position_prompt"] = "to_weak"
        else:
            self._say("Move N1 back to its normal position, then press Enter")
            meta["wifi_link"]["position_prompt"] = "to_normal"
        self._set_position(condition.weak)

    def _set_position(self, weak: bool) -> None:
        self._n1_weak = weak
        if self.state:
            self.state.data["n1_position"] = POSITION_WEAK if weak else POSITION_NORMAL
            self.state.save()

    def leave_weak_position(self) -> None:
        if not self._n1_weak:
            return
        self._say("The weak block is over. Move N1 back to its normal position, then press Enter")
        self._set_position(False)

    def _note_position(self) -> None:
        if self._n1_weak:
            self.out("note: N1 is still in the weak Wi-Fi position; the next normal run asks to move it back")

    def _apply_txpower(self, meta: dict[str, Any]) -> None:
        mbm = self.env.weak_txpower_mbm
        record: dict[str, Any] = {"requested_mbm": mbm, "set_exit": None, "start_dbm": None, "end_dbm": None, "ok": None, "detail": "", "restored": None, "restored_dbm": None}
        meta["wifi_link"]["txpower"] = record
        self._txpower_dirty = True
        result = self.executor.run(self.ap.txpower_set_cmd(mbm))
        record["set_exit"] = result.rc
        if not self.dry and result.rc != 0:
            detail = self.ap.set_detail(mbm, result)
            record.update(ok=False, detail=detail)
            self._gap(meta, "wifi_txpower", detail)
            raise RunInvalid(f"wifi_txpower: {detail}")
        if not self._check_txpower(meta, "start"):
            raise RunInvalid(f"wifi_txpower: {record['detail']}")

    def _check_txpower(self, meta: dict[str, Any], moment: str) -> bool:
        record = meta["wifi_link"]["txpower"]
        result = self.executor.run(self.ap.txpower_read_cmd())
        if self.dry:
            return True
        value = self.ap.txpower_value(result)
        record[f"{moment}_dbm"] = value
        wanted = self.env.weak_txpower_mbm / 100
        if value is not None and abs(value - wanted) < TXPOWER_TOLERANCE_DBM:
            record["ok"] = record["ok"] is not False
            return True
        shown = "no txpower line" if value is None else f"txpower {value:.2f} dBm"
        detail = self.ap.read_detail(moment, shown, wanted, result)
        record.update(ok=False, detail=detail)
        self._gap(meta, "wifi_txpower", detail)
        return False

    def _restore_txpower(self, meta: dict[str, Any] | None = None) -> bool:
        result = self._soft(self.ap.txpower_default_cmd())
        info = self._soft(self.ap.txpower_read_cmd())
        if self.dry:
            self._txpower_dirty = False
            return True
        value = self.ap.txpower_value(info)
        restored = result.rc == 0 and self.ap.txpower_restored(info, self.env.weak_txpower_mbm / 100)
        if meta is not None and meta["wifi_link"]["txpower"] is not None:
            meta["wifi_link"]["txpower"].update(restored=restored, restored_dbm=value)
        self._txpower_dirty = not restored
        return restored

    def _check_warmup_rssi(self, condition: FieldCondition, meta: dict[str, Any], since: float) -> None:
        if self.dry:
            return
        record = meta["wifi_link"]
        values = [rssi for node, rx_ts, rssi in self._rssi_samples if node == NODES[0] and rx_ts >= since]
        mean = sum(values) / len(values) if values else None
        record["warmup_rssi_dbm"] = None if mean is None else round(mean, 2)
        record["warmup_heartbeats"] = len(values)
        if not condition.weak:
            return
        low, high = self.env.weak_rssi_dbm
        if mean is None:
            meta["warnings"].append("rssi_out_of_band: no N1 heartbeat with wifi_rssi in the warmup")
        elif not low <= mean <= high:
            meta["warnings"].append(f"rssi_out_of_band: N1 mean RSSI {mean:.1f} dBm in the warmup, target band [{low:.0f}, {high:.0f}] dBm")

    def _read_stations(self, meta: dict[str, Any], moment: str) -> None:
        if self._macs is None:
            command = self.ap.macs_cmd()
            self._macs = self.ap.parse_macs(self.executor.run(command) if command else Result(0))
        if not self.ap.supports(STATIONS):
            if not self.dry:
                meta["wifi_link"]["stations"][moment] = None
                meta["wifi_link"]["uplink_measured"] = False
            return
        result = self.executor.run(self.ap.stations_cmd())
        if self.dry:
            return
        read = self.ap.read_stations(result)
        detail = read.detail.replace("{moment}", moment)
        if read.unreachable:
            meta["wifi_link"]["stations"][moment] = {"status": "unreachable", "detail": detail}
            meta["warnings"].append(f"ap_unreachable: {detail}")
            return
        named = stations_by_node(read.stations or {}, self._macs)
        meta["wifi_link"]["stations"][moment] = named
        if not read.ok:
            self._gap(meta, "station_dump", detail)
            return
        hint = "" if self._macs else (f", {DHCP_CONF} has no dhcp-host lines" if not self.env.lan_ap else ", node_macs is empty")
        if named[NODES[0]] is None:
            self._gap(meta, "station_dump", f"n1 not in the station list at the {moment}{hint}")
        if named[NODES[1]] is None:
            meta["warnings"].append(f"n2 not in the station list at the {moment}{hint}")

    def _phase(self, condition: FieldCondition, meta: dict[str, Any], phase: str, duration_s: float | None = None) -> None:
        moment = self.clock.now()
        meta["phases"][phase] = moment
        self.out(f"  phase {phase}")
        self._publish_phase(condition, phase, moment, duration_s)
        if self.state:
            self.state.mark_phase(condition.run_id, phase, moment)
        self._progress_update(condition, meta, None if duration_s is None else moment + duration_s)

    def _campaign_progress(self) -> dict[str, Any]:
        return {"matrix": self.matrix.name, "done": self._done_count(), "total": len(self.matrix.conditions)}

    def _progress_update(self, condition: FieldCondition, meta: dict[str, Any], phase_end: float | None) -> None:
        if not self.progress:
            return
        now = self.clock.now()
        eta = self._eta.eta(now, self._run_started, condition.estimate_s(), [item.estimate_s() for item in self._remaining], phase_end)
        self.progress.update(meta, eta, self._campaign_progress())

    def _settings(self, condition: FieldCondition) -> dict[str, str]:
        return {"EXPERIMENT_DEVICES": str(FIELD_DEVICES), "RUN_ID": condition.run_id, "SEED": str(condition.seed)}

    def _firmware_gate(self, condition: FieldCondition, meta: dict[str, Any]) -> None:
        wanted = (condition.arch, condition.tls)
        meta["firmware"] = {"arch": condition.arch, "tls": condition.tls, "reflash_asked": self._flashed != wanted}
        if self._flashed == wanted:
            return
        tls = "on" if condition.tls else "off"
        self._say(
            f"Reflash both nodes, then press Enter. cd firmware; "
            f"AGRI_MODE={condition.arch} pio run -e field-tls-{tls} -t upload --upload-port <N1 port>; "
            f"AGRI_MODE={condition.arch} pio run -e climate-tls-{tls} -t upload --upload-port <N2 port>"
        )
        self._flashed = wanted
        if self.state:
            self.state.data["firmware"] = {"arch": condition.arch, "tls": condition.tls}
            self.state.save()

    def _lifecycle(self, condition: FieldCondition, run_dir: Path, meta: dict[str, Any]) -> None:
        timing = condition.timing
        self._wan_state = "up"

        if self._txpower_dirty:
            raise CampaignAbort(f"{self._power_text('is not back on auto', 'is not back on default')}, run '{self.ap.restore_hint()}' on the hub")
        self._phase(condition, meta, "versions")
        meta["versions"] = self._read_versions()
        self._set_governor(meta)
        meta["clock_offset"]["start"] = self._read_clocks()

        self._phase(condition, meta, "firmware")
        if self.config_channel == "flash":
            self._firmware_gate(condition, meta)
        else:
            meta["firmware"] = {"arch": condition.arch, "tls": condition.tls, "reflash_asked": False, "channel": "mqtt"}
        self._place_n1(condition, meta)

        self._phase(condition, meta, "reset")
        self.executor.run(self.commands.hub_reset(condition.arch))
        self.executor.run(self.commands.cloud_reset(condition.arch))

        self._phase(condition, meta, "services")
        settings = self._settings(condition)
        self.executor.run(self.commands.cloud_up(condition.arch, {**settings, "DEVICE_FILTER": "n1"}))
        self.executor.run(self.commands.hub_up(condition.arch, condition.tls, settings))
        meta["versions"]["images"] = {vm: self.executor.run(self.commands.images(vm)).stdout.splitlines() for vm in (HUB, CLOUD)}
        if condition.weak and self.weak_method == WEAK_TXPOWER:
            self._apply_txpower(meta)

        self._phase(condition, meta, "capture")
        self.capture.start(run_dir, FIELD_TOPICS)
        self._capture_active = True
        self._start_power(condition)
        counted = not condition.has_fault
        self._rssi_samples = []
        if counted:
            self.capture.set_listener(self._on_live_message)
        window_plan = self._configure_nodes(condition, meta)

        self._phase(condition, meta, "warmup", timing.warmup_s)
        warmup_started = self.clock.now()
        self._warmup_with_panel_check(meta, timing.warmup_s)
        if counted:
            self._check_warmup_rssi(condition, meta, warmup_started)
            if window_plan is None:
                self.capture.set_listener(None)
        if window_plan is not None:
            self._verify_config(condition, meta)
            self._align_window(meta, window_plan)

        self._phase(condition, meta, "measure", timing.outage_at_s if condition.has_fault else timing.measure_s)
        if counted:
            self.executor.run(self.commands.wan_start(condition.run_id))
            self._counter_run = condition.run_id
        window_start = self.clock.now()
        wifi_start = self._read_wifi("start", meta) if counted else None
        if counted:
            self._read_stations(meta, "start")
        if condition.has_fault:
            self.clock.sleep(timing.outage_at_s)
            self._wan_state = "down" if condition.fault == "wan" else "up"
            self._phase(condition, meta, "outage", condition.fault_s)
            self._run_fault(condition, run_dir, meta)
            self._phase(condition, meta, "recovery", timing.recovery_s)
            self.clock.sleep(timing.recovery_s)
        else:
            self.clock.sleep(timing.measure_s)
        window_end = self.clock.now()
        meta["window"] = {"start": window_start, "end": window_end, "seconds": round(window_end - window_start, 3)}
        if counted:
            wifi_end = self._read_wifi("end", meta)
            self._read_stations(meta, "end")
            if meta["wifi_link"]["txpower"] is not None:
                self._check_txpower(meta, "end")
            self._write_traffic(condition, run_dir, meta, wifi_start, wifi_end)

        self._phase(condition, meta, "drain", timing.drain_s)
        self.clock.sleep(timing.drain_s)

        self._phase(condition, meta, "capture_stop")
        self._capture_status = dict(self.capture.stop())
        self._capture_active = False
        self._stop_power(run_dir, meta)

        self._phase(condition, meta, "teardown")
        self._stop_stacks()
        self._restore_governor(meta)
        if self._txpower_dirty and not self._restore_txpower(meta):
            raise CampaignAbort(f"{self._power_text('did not go back to auto', 'did not go back to default')}, run '{self.ap.restore_hint()}' on the hub")
        self.clock.sleep(timing.cooldown_s)

        self._phase(condition, meta, "collect")
        if not self.dry:
            self._collect(condition, run_dir, meta)

    def _configure_nodes(self, condition: FieldCondition, meta: dict[str, Any]) -> float | None:
        if self.config_channel != "mqtt":
            meta["config"] = {"channel": "flash"}
            return None
        timing = condition.timing
        window_plan = float(math.ceil(self.clock.now() + CONFIG_SETTLE_S + timing.warmup_s))
        epoch = int(window_plan + timing.outage_at_s - FAULT_INTO_DRY_S) if condition.has_fault else int(window_plan)
        stimulus = {"on": True, "epoch": epoch, "period_s": STIMULUS_PERIOD_S, "dry_s": STIMULUS_DRY_S, "dry_pct": STIMULUS_DRY_PCT, "wet_pct": STIMULUS_WET_PCT}
        wave = f"{epoch}:{STIMULUS_PERIOD_S}:{STIMULUS_DRY_S}:{STIMULUS_DRY_PCT}:{STIMULUS_WET_PCT}"
        record: dict[str, Any] = {"channel": "mqtt", "cfg": {}, "stimulus": stimulus, "stimulus_node": STIMULUS_NODE, "window_plan": window_plan, "slip_s": None, "fault_phase_s": None}
        meta["config"] = record
        self._heartbeats = {}
        self.capture.set_listener(self._on_live_message)
        for device in NODES:
            result = self.executor.run(self.commands.node_config(device, condition.arch, condition.tls, condition.run_id, wave if device == STIMULUS_NODE else None))
            found = dict(CONFIG_LINE.findall(result.stdout))
            if not self.dry and device not in found:
                raise RunFailed(f"node-config.sh gave no cfg for {device}: {result.stdout.strip()[:200]}")
            record["cfg"][device] = found.get(device)
        record["published_at"] = self.clock.now()
        self.clock.sleep(CONFIG_SETTLE_S)
        return window_plan

    def _on_live_message(self, topic: str, payload: bytes, rx_ts: float) -> None:
        parts = topic.split("/")
        if len(parts) != 3 or parts[0] != "agri" or parts[1] != "status" or parts[2] not in NODES:
            return
        try:
            message = json.loads(payload)
        except ValueError:
            return
        if isinstance(message, dict) and "event" not in message:
            self._heartbeats[parts[2]] = {"cfg": message.get("cfg"), "arch": message.get("arch"), "tls": message.get("tls"), "rx_ts": rx_ts}
            if isinstance(message.get("wifi_rssi"), (int, float)) and not isinstance(message.get("wifi_rssi"), bool):
                self._rssi_samples.append((parts[2], rx_ts, float(message["wifi_rssi"])))

    def _verify_config(self, condition: FieldCondition, meta: dict[str, Any]) -> None:
        self.capture.set_listener(None)
        if self.dry:
            return
        record = meta["config"]
        seen = {device: dict(value) for device, value in self._heartbeats.items()}
        record["heartbeats"] = seen
        problems = []
        for device in NODES:
            beat = seen.get(device)
            if beat is None:
                problems.append(f"{device}: no heartbeat after the configuration")
                continue
            if beat["cfg"] != record["cfg"][device]:
                problems.append(f"{device}: cfg {beat['cfg']}, published {record['cfg'][device]}")
            if beat["arch"] != condition.arch:
                problems.append(f"{device}: arch {beat['arch']}, planned {condition.arch}")
            if beat["tls"] is not condition.tls:
                problems.append(f"{device}: tls {beat['tls']}, planned {condition.tls}")
        if problems:
            raise RunInvalid("configuration not applied: " + "; ".join(problems))

    def _align_window(self, meta: dict[str, Any], window_plan: float) -> None:
        record = meta["config"]
        now = self.clock.now()
        if now < window_plan:
            self.clock.sleep(window_plan - now)
            now = self.clock.now()
        record["slip_s"] = round(now - window_plan, 3)
        if record["slip_s"] > STIMULUS_SLIP_WARN_S:
            meta["warnings"].append(f"the window started {record['slip_s']} s after the stimulus plan")

    def _warmup_with_panel_check(self, meta: dict[str, Any], warmup_s: float) -> None:
        budget = PANEL_CHECK_ATTEMPTS * PANEL_CHECK_WAIT_S
        started = self.clock.now()
        self.clock.sleep(max(0.0, warmup_s - budget))
        meta["panel_check"] = self._check_panel()
        self.clock.sleep(max(0.0, warmup_s - (self.clock.now() - started)))

    def _check_panel(self) -> dict[str, Any]:
        url = self.env.panel_internal_url
        record: dict[str, Any] = {"status": "skipped", "url": url, "checked_at": self.clock.now(), "attempts": 0, "brokers": None, "detail": "", "via": MONITORING}
        if not url:
            record["detail"] = "panel_internal_url is empty, no panel deployed"
            return record
        if self.dry:
            self.executor.run(self.commands.panel_state())
            return record
        for attempt in range(1, PANEL_CHECK_ATTEMPTS + 1):
            record["attempts"] = attempt
            record["checked_at"] = self.clock.now()
            answer = self.executor.run(self.commands.panel_state())
            try:
                if answer.rc != 0:
                    raise OSError(f"curl exit {answer.rc}: {answer.stderr.strip()[:200]}")
                data = json.loads(answer.stdout)
                brokers = data.get("brokers") or {}
                if "hub" not in brokers:
                    raise KeyError("the answer has no hub broker")
                connected = data["connected"] is True or any(value is True for value in brokers.values())
            except (OSError, ValueError, KeyError, AttributeError) as error:
                record.update(status="unreachable", brokers=None, detail=f"{type(error).__name__}: {error}")
            else:
                record.update(status="connected" if connected else "clear", brokers=brokers, detail="")
                if not connected:
                    return record
            if attempt < PANEL_CHECK_ATTEMPTS:
                self.clock.sleep(PANEL_CHECK_WAIT_S)
        return record

    def _run_fault(self, condition: FieldCondition, run_dir: Path, meta: dict[str, Any]) -> None:
        config = meta.get("config") or {}
        if config.get("stimulus"):
            config["fault_phase_s"] = round((self.clock.now() - config["stimulus"]["epoch"]) % STIMULUS_PERIOD_S, 3)
        if condition.fault == "node":
            self._say(f"Cut the power of N2 and press Enter at the same moment. It stays off for {condition.fault_s} s")
        command = self.commands.fault(condition.fault, condition.fault_s)
        record: dict[str, Any] = {
            "fault": condition.fault,
            "requested_s": condition.fault_s,
            "down_ts": None,
            "up_ts": None,
            "duration_s": None,
            "exit_code": None,
            "operator_restore_ts": None,
            "target": FAULT_TARGETS[condition.fault],
            "source": "fault.sh stdout",
        }
        meta["fault"] = record
        self._fault_handle = self.executor.start(command)
        result = self._fault_handle.wait(command.timeout_s)
        self._fault_handle = None
        self._wan_state = "down" if result.rc == FAULT_NOT_RESTORED and condition.fault == "wan" else "up"
        if condition.fault == "node" and result.rc == 0:
            self._say("Restore the power of N2 now and press Enter")
            record["operator_restore_ts"] = self.clock.now()
        self._record_fault(condition, run_dir, record, result, meta)
        if result.rc == 0:
            return
        if result.rc == FAULT_NOT_RESTORED:
            raise CampaignAbort(f"fault.sh could not restore the {condition.fault} fault, exit 4")
        if result.rc in RESTORED_SIGNAL_CODES:
            raise RunFailed(f"fault.sh got a signal, exit {result.rc}, restored, fault cut short")
        if result.rc == FAULT_ACTIVE:
            raise RunFailed("fault.sh: a fault is already active")
        if result.rc == TIMEOUT_RC:
            self._soft(self.commands.fault_stop())
            raise RunFailed("fault.sh did not end in time, sent TERM")
        raise RunFailed(f"fault.sh failed with exit {result.rc}: {result.stderr.strip()[:200]}")

    def _record_fault(self, condition: FieldCondition, run_dir: Path, record: dict[str, Any], result: Result, meta: dict[str, Any]) -> None:
        if self.dry:
            return
        record.update(parse_fault_stdout(result.stdout))
        record["exit_code"] = result.rc
        if self.env.lan_ap and condition.fault == "wan":
            record["verify"] = parse_fault_verify(result.stdout)
        down_ts, up_ts = record["down_ts"], record["up_ts"]
        if down_ts is not None and up_ts is not None:
            record["duration_s"] = round(up_ts - down_ts, 3)
            if result.rc == 0 and abs(record["duration_s"] - condition.fault_s) > FAULT_DURATION_TOLERANCE_S:
                meta["warnings"].append(f"fault lasted {record['duration_s']} s, requested {condition.fault_s} s")
        elif result.rc == 0:
            self._gap(meta, "fault_times", "fault.sh ended with 0 but stdout has no down and up times")
        collect.write_csv(run_dir / "fault.csv", FAULT_COLUMNS, [fault_row(condition.run_id, record)])

    def _stop_fault(self) -> None:
        handle, self._fault_handle = self._fault_handle, None
        if handle is None:
            return
        self._soft(self.commands.fault_stop())
        try:
            result = handle.wait(FAULT_STOP_WAIT_S)
        except (Exception, KeyboardInterrupt) as error:
            self.out(f"  warning: fault process did not end: {error}")
            return
        meta = self._current_meta
        if meta is not None and meta.get("fault") is not None:
            meta["fault"].update(parse_fault_stdout(result.stdout))
            meta["fault"]["exit_code"] = result.rc
        if result.rc == FAULT_NOT_RESTORED:
            self.out("  warning: fault.sh could not restore, exit 4")

    def _write_traffic(self, condition: FieldCondition, run_dir: Path, meta: dict[str, Any], wifi_start: dict[str, int] | None, wifi_end: dict[str, int] | None) -> None:
        result = self.executor.run(self.commands.wan_stop(condition.run_id))
        self._counter_run = None
        if self.dry:
            return
        wan = parse_wan_row(result.stdout) if result.rc == 0 else None
        if wan is None:
            self._gap(meta, "wan_counter", f"wan-counter.sh stop gave no row, exit {result.rc}")
        else:
            meta["wan"] = {key: wan[key] for key in ("cloud_tx_bytes", "cloud_rx_bytes", "messages", "mgmt_bytes")}
        if self.env.lan_ap:
            meta["wifi_bytes_source"] = WIFI_BYTES_NFT
            if wan is not None and str(wan.get("node_tx_bytes", "")).isdigit() and str(wan.get("node_rx_bytes", "")).isdigit():
                meta["wifi"] = {"tx_bytes": int(wan["node_tx_bytes"]), "rx_bytes": int(wan["node_rx_bytes"])}
            elif wan is not None:
                self._gap(meta, "wifi_counters", "wan-counter.sh stop gave no node byte counters")
        elif wifi_start and wifi_end:
            meta["wifi_bytes_source"] = WIFI_BYTES_IFACE
            meta["wifi"] = {key: wifi_end[key] - wifi_start[key] for key in ("tx_bytes", "rx_bytes")}
        if wan is not None and meta["wifi"] is not None:
            collect.write_csv(run_dir / "traffic.csv", TRAFFIC_COLUMNS, [traffic_row(condition.run_id, meta["window"], wan, meta["wifi"])])

    def _read_wifi(self, phase: str, meta: dict[str, Any]) -> dict[str, int] | None:
        command = self.ap.wifi_counters_cmd()
        if command is None:
            return None
        result = self.executor.run(command)
        if self.dry:
            return None
        values = parse_wifi(result.stdout) if result.rc == 0 else None
        if values is None:
            self._gap(meta, "wifi_counters", f"Wi-Fi counters unreadable at {phase}, exit {result.rc}")
        return values

    def _gap(self, meta: dict[str, Any], kind: str, detail: str) -> None:
        meta["gaps"].append({"kind": kind, "detail": detail})

    def _soft(self, command: RemoteCmd) -> Result:
        try:
            return self.executor.run(command)
        except CommandError as error:
            self.out(f"  warning: {error}")
            return error.result
        except KeyboardInterrupt:
            return Result(130)

    def _stop_stacks(self) -> None:
        self._soft(self.commands.hub_stop())
        self._soft(self.commands.cloud_stop())

    def reset_testbed(self) -> None:
        self._stop_fault()
        if self._counter_run:
            self._soft(self.commands.wan_stop(self._counter_run))
            self._counter_run = None
        if self._capture_active:
            try:
                self._capture_status = dict(self.capture.stop())
            except KeyboardInterrupt:
                pass
            except Exception as error:
                self.out(f"  warning: capture did not stop cleanly: {error}")
            self._capture_active = False
        self._stop_power(None, None)
        self._stop_stacks()
        self._restore_governor(self._current_meta)
        if self._uses_txpower and not self._restore_txpower(self._current_meta):
            if self.env.lan_ap:
                self.out(f"  warning: the {self.ap.name} transmit power is not back on default, run '{self.ap.restore_hint()}' on the hub")
            else:
                self.out(f"  warning: the Wi-Fi transmit power is not back on auto, run 'sudo iw dev {self.env.wifi_if} set txpower auto' on the hub")

    def _read_versions(self) -> dict[str, Any]:
        if self._versions is None:
            vms = {vm: collect.parse_git_head(self.executor.run(self.commands.git_head(vm)).stdout) for vm in (HUB, CLOUD)}
            self._versions = {"orchestrator": {"package": __version__, **vms[HUB]}, "vms": vms}
        return dict(self._versions)

    def _read_clocks(self) -> dict[str, Any]:
        return {vm: collect.parse_chrony(self.executor.run(self.commands.chrony(vm)).stdout) for vm in (HUB, CLOUD)}

    def _collect(self, condition: FieldCondition, run_dir: Path, meta: dict[str, Any]) -> None:
        self._collect_brokers(condition, meta)
        messages = read_field_messages(run_dir, condition.run_id, condition.arch)
        meta["messages"] = messages.info()
        meta["firmware_check"] = firmware_check(messages, condition.arch, condition.tls)
        for node in NODES:
            mode = meta["firmware_check"].get(f"{node}_wifi_ps")
            if mode is not None and mode != WIFI_PS_NONE:
                meta["warnings"].append(f"wifi_ps: {node} reports power save {mode} in its first heartbeat, not none")
        config = meta.get("config") or {}
        if config.get("channel") == "mqtt":
            meta["config_check"] = config_check(messages, config["cfg"], condition.arch, condition.tls, meta["window"]["start"], meta["window"]["end"])
            if meta["config_check"]["status"] == "missing":
                self._gap(meta, "config_heartbeat", meta["config_check"]["detail"])
        if condition.has_fault:
            write_f2_files(run_dir, condition.run_id, messages, meta["fault"])
            meta["expected_readings"] = expected_readings(messages, condition.arch, meta["window"]["start"], meta["window"]["end"])
        else:
            write_f1_files(run_dir, messages)
            meta["wifi_link"]["window"] = link_summary(messages, meta["window"]["start"], meta["window"]["end"])
        meta["link_outages"] = link_outages(messages, meta["window"]["start"], meta["window"]["end"])
        if meta["firmware_check"]["status"] == "missing":
            self._gap(meta, "node_missing", meta["firmware_check"]["detail"])
        if meta["messages"]["results"]["rows"] == 0:
            meta["warnings"].append("no result records in this run, the rule made no decision or none was confirmed")
        collect.compress_raw(run_dir, RAW_BROKERS)
        meta["clock_offset"]["end"] = self._read_clocks()
        self._check_clocks(condition, meta)
        meta["panel_state_failures"] = self.state_failures

    def _collect_brokers(self, condition: FieldCondition, meta: dict[str, Any]) -> None:
        meta["brokers"] = self._capture_status
        needed = {HUB, CLOUD} if condition.arch == "cloud" else {HUB}
        for name in RAW_BROKERS:
            status = self._capture_status.get(name)
            problem = None
            if status is None or not status["ever_connected"]:
                problem = f"{name}: never connected"
            elif not status["connected_at_stop"]:
                problem = f"{name}: not connected at the end of the run"
            if problem and name in needed:
                self._gap(meta, "broker", problem)
            elif problem:
                meta["warnings"].append(f"broker {problem}, not used in {condition.arch}")
            elif status["disconnects"]:
                meta["warnings"].append(f"broker {name}: {status['disconnects']} disconnects, the session is persistent")

    def _check_clocks(self, condition: FieldCondition, meta: dict[str, Any]) -> None:
        offsets = []
        for moment in ("start", "end"):
            for vm, value in meta["clock_offset"][moment].items():
                if value is None:
                    if vm == HUB or condition.arch == "cloud":
                        self._gap(meta, "clock_offset", f"{vm}: chronyc unreadable at {moment}")
                    continue
                offsets.append(abs(value["offset_ms"]))
                if not value["ok"]:
                    meta["warnings"].append(f"clock: {vm} at {moment} offset {value['offset_ms']:.3f} ms, stratum {value['stratum']}, leap {value['leap']}")
        meta["clock_offset"]["max_abs_offset_ms"] = round(max(offsets), 4) if offsets else None

    def _classify(self, meta: dict[str, Any]) -> str:
        if self.dry:
            return OK
        reasons = []
        check = meta["firmware_check"]
        if check["status"] == "fail":
            reasons.append("firmware not as planned: " + check["detail"])
        config = meta.get("config_check")
        if config and config["status"] == "fail":
            reasons.append("configuration not as planned: " + config["detail"])
        txpower = meta["wifi_link"]["txpower"]
        if txpower is not None and txpower["ok"] is False:
            reasons.append(f"wifi_txpower: {txpower['detail']}")
        verify = (meta.get("fault") or {}).get("verify")
        if verify is not None and not verify["ok"]:
            reasons.append(f"fault verify: {verify['detail']}")
        panel = meta["panel_check"]
        if panel["status"] == "connected":
            reasons.append(f"panel holds a broker connection during the run: {panel['brokers']}")
        elif panel["status"] == "unreachable":
            reasons.append(f"panel state unreachable, non-interference cannot be shown: {panel['detail']}")
        if reasons:
            meta["error"] = " | ".join(reasons)
            return INVALID
        return INCOMPLETE if meta["gaps"] else OK

    def _finish(self, condition: FieldCondition, run_dir: Path, meta: dict[str, Any], status: str) -> None:
        meta["status"] = status
        meta["phases"]["finished"] = self.clock.now()
        self._current_meta = None
        self._finished.add(condition.run_id)
        self._progress_update(condition, meta, None)
        if self.dry:
            return
        collect.write_json(run_dir / "meta.json", meta)
        window = meta["window"] or {}
        messages = meta["messages"] or {}
        self._update_index(
            {
                "run_id": condition.run_id,
                "experiment": condition.experiment,
                "rep": condition.rep,
                "seed": condition.seed,
                "arch": condition.arch,
                "tls": str(condition.tls).lower(),
                "fault": condition.fault or "",
                "fault_s": condition.fault_s,
                "status": status,
                "window_start": window.get("start", ""),
                "window_end": window.get("end", ""),
                "results": (messages.get("results") or {}).get("rows", ""),
                "gaps": len(meta["gaps"]),
                "warnings": len(meta["warnings"]),
                "wifi": condition.wifi,
            }
        )
        for warning in meta["warnings"]:
            self.out(f"  warning: {warning}")
        for gap in meta["gaps"]:
            self.out(f"  gap {gap['kind']}: {gap['detail']}")
        self.out(f"  status {status}")
        if self.state:
            extra = {"error": meta["error"]} if meta["error"] else {}
            self.state.mark(condition.run_id, status, self.clock.now(), **extra)

    def _update_index(self, row: dict[str, Any]) -> None:
        path = self.campaign_dir / "index.csv"
        rows: list[dict[str, Any]] = []
        if path.exists():
            with path.open(encoding="utf-8", newline="") as stream:
                rows = [existing for existing in csv.DictReader(stream) if existing["run_id"] != row["run_id"]]
        rows.append(row)
        temporary = path.with_suffix(".csv.tmp")
        collect.write_csv(temporary, INDEX_COLUMNS, rows)
        os.replace(temporary, path)
