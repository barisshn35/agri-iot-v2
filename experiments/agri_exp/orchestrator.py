from __future__ import annotations

import json
import shutil
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import __version__, collect, prom, sessions
from .capture import Capture, sync_topics, topics_for
from .envconfig import MONITORING, Env
from .live import LiveMonitor, StatePublisher
from .matrix import Condition, Matrix
from .progress import EtaTracker, Progress
from .remote import TIMEOUT_RC, CommandError, Commands, Executor, Result, split_devices
from .state import FAILED, INCOMPLETE, INTERRUPTED, INVALID, OK, RUNNING, StateFile

PHASES = (
    "versions",
    "profile",
    "reset",
    "services",
    "capture",
    "fleet",
    "warmup",
    "measure",
    "outage",
    "recovery",
    "fleet_stop",
    "drain",
    "capture_stop",
    "teardown",
    "collect",
)
OUTAGE_GRACE_S = 120.0
OUTAGE_STOP_WAIT_S = 60.0
OUTAGE_DURATION_TOLERANCE_S = 5.0
OUTAGE_NOT_RESTORED = 4
OUTAGE_ACTIVE = 3
RESTORED_SIGNAL_CODES = (129, 130, 131, 143)
PROFILE_RETRIES = 3
PROFILE_RETRY_WAIT_S = 2.0
META_FORMAT = 1
PANEL_CHECK_ATTEMPTS = 5
PANEL_CHECK_WAIT_S = 2.0
RAW_BROKERS = ("fog", "cloud")
INFRA_SERVICES = frozenset({"mosquitto", "mosquitto-exporter", "cadvisor"})
INFRA_HEALTHCHECKED = frozenset({"mosquitto", "cadvisor"})
INFRA_BY_ROLE = {"edge": ("cadvisor",), "fog": ("mosquitto", "mosquitto-exporter", "cadvisor"), "cloud": ("mosquitto", "mosquitto-exporter", "cadvisor")}
PhaseListener = Callable[[str, str, float], None]


class RunFailed(RuntimeError):
    pass


class CampaignAbort(RuntimeError):
    pass


class Clock:
    def now(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class VirtualClock(Clock):
    def __init__(self, start: float = 1_790_000_000.0, out: Callable[[str], None] | None = None):
        self.current = start
        self.out = out

    def now(self) -> float:
        return self.current

    def sleep(self, seconds: float) -> None:
        if self.out and seconds > 0:
            self.out(f"    wait {seconds:g} s")
        self.current += max(0.0, seconds)


@dataclass
class CampaignReport:
    statuses: dict[str, str] = field(default_factory=dict)
    interrupted: str | None = None
    aborted: str | None = None


class Orchestrator:
    def __init__(
        self,
        env: Env,
        matrix: Matrix,
        executor: Executor,
        capture: Capture,
        prometheus: prom.Prometheus,
        *,
        campaign_dir: Path,
        state: StateFile | None,
        clock: Clock | None = None,
        out: Callable[[str], None] = print,
        on_phase: PhaseListener | None = None,
        max_consecutive_failures: int = 3,
        publisher: StatePublisher | None = None,
        panel_get: Callable[[str], str] = prom.quick_http_get,
        live_interval_s: float = 5.0,
        purge: sessions.SessionPurge | None = None,
        progress: Progress | None = None,
    ):
        self.env = env
        self.matrix = matrix
        self.executor = executor
        self.capture = capture
        self.prometheus = prometheus
        self.commands = Commands(env)
        self.campaign_dir = Path(campaign_dir)
        self.state = state
        self.clock = clock or Clock()
        self.out = out
        self.on_phase = on_phase
        self.max_consecutive_failures = max_consecutive_failures
        self.dry = executor.dry_run
        self._capture_active = False
        self._capture_status: dict[str, Any] = {}
        self._outage_handle = None
        self._current_meta: dict[str, Any] | None = None
        self._versions: dict[str, Any] | None = None
        self.publisher = publisher
        self.panel_get = panel_get
        self.live_interval_s = live_interval_s
        quick_get = prom.quick_http_get if prometheus.get is prom.http_get else prometheus.get
        self.live_prometheus = prom.Prometheus(prometheus.url, get=quick_get, attempts=1)
        self._monitor: LiveMonitor | None = None
        self._remaining: list[Condition] = []
        self._finished: set[str] = set()
        self._active_profile: str | None = None
        self._wan_state: str | None = None
        self._run_started = 0.0
        self.progress = progress
        self._eta = EtaTracker()
        self.purge = purge or sessions.SessionPurge(env, client_factory=getattr(capture, "client_factory", sessions.MqttClient))

    def run(self, run_ids: list[str]) -> CampaignReport:
        self.publish_idle()
        if self.progress:
            self.progress.start_heartbeat()
        try:
            return self._run_campaign(run_ids)
        finally:
            self.publish_idle()
            if self.progress:
                self.progress.stop_heartbeat()
                self.progress.idle(self._campaign_progress())

    def _run_campaign(self, run_ids: list[str]) -> CampaignReport:
        report = CampaignReport()
        conditions = self.matrix.by_run_id()
        consecutive = 0
        self._remaining = [conditions[run_id] for run_id in run_ids]
        for number, run_id in enumerate(run_ids, 1):
            self.out(f"=== [{number}/{len(run_ids)}] {run_id}")
            self._remaining = self._remaining[1:]
            try:
                status = self.run_one(conditions[run_id], number)
            except KeyboardInterrupt:
                report.statuses[run_id] = INTERRUPTED
                report.interrupted = run_id
                if self.progress:
                    self.progress.fail(f"{run_id}: stopped by the operator", kind="interrupted")
                return report
            except CampaignAbort as error:
                report.statuses[run_id] = FAILED
                report.aborted = str(error)
                self.out(f"campaign stopped: {error}")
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
                return report
        if run_ids and not self.dry:
            self.reset_testbed()
        return report

    def _done_count(self) -> int:
        if self.state:
            return sum(1 for run_id in self.state.plan if self.state.status(run_id) in (OK, INVALID, INCOMPLETE, FAILED))
        return len(self._finished)

    def publish_idle(self) -> None:
        if self.publisher:
            self.publisher.idle(self._active_profile, self._wan_state, self._done_count(), len(self.matrix.conditions))

    def _publish_phase(self, condition: Condition, phase: str, moment: float, duration_s: float | None) -> None:
        if not self.publisher:
            return
        elapsed = max(0.0, moment - self._run_started)
        eta = max(0.0, condition.estimate_s() - elapsed) + sum(item.estimate_s() for item in self._remaining)
        self.publisher.write_current(
            {
                "phase": phase,
                "run_id": condition.run_id,
                "family": condition.experiment,
                "condition": {
                    "arch": condition.arch,
                    "profile": condition.profile,
                    "devices": condition.devices,
                    "outage_s": condition.outage_s,
                    "store_forward": condition.store_forward,
                },
                "round": condition.rep + 1,
                "phase_started_at": moment,
                "phase_ends_at": None if duration_s is None else moment + duration_s,
                "done": self._done_count(),
                "total": len(self.matrix.conditions),
                "eta_s": round(eta, 1),
                "placement": condition.arch,
                "profile": self._active_profile,
                "wan_state": self._wan_state,
            }
        )

    def _start_monitor(self, condition: Condition, expected: list[tuple[str, str]]) -> None:
        if not self.publisher:
            return
        decision_vms = [vm for vm, service in expected if service == "decision"]
        queue_vms = [vm for vm, service in expected if service in ("decision", "gateway")]
        self._monitor = LiveMonitor(
            condition.run_id,
            self.publisher,
            self.live_prometheus,
            self.clock.now,
            decision_vms,
            sorted(set(queue_vms)),
            self.live_interval_s,
            self.out,
        )
        self.capture.set_listener(self._monitor.on_message)
        self._monitor.start()

    def _stop_monitor(self) -> None:
        monitor, self._monitor = self._monitor, None
        if monitor is None:
            return
        self.capture.set_listener(None)
        monitor.stop()

    def run_one(self, condition: Condition, plan_index: int = 0) -> str:
        run_dir = self.campaign_dir / condition.run_id
        attempt = self.state.attempts(condition.run_id) + 1 if self.state else 1
        if not self.dry:
            self._retire_old_attempt(condition, run_dir, attempt)
            run_dir.mkdir(parents=True)
        meta = self._new_meta(condition, plan_index, attempt)
        self._current_meta = meta
        self._run_started = self.clock.now()
        if self.progress:
            self.progress.start_run(condition.run_id, PHASES)
        if self.state:
            self.state.mark(condition.run_id, RUNNING, self.clock.now())
        try:
            self._lifecycle(condition, run_dir, meta)
            status = self._classify(meta)
        except KeyboardInterrupt:
            meta["error"] = "stopped by the operator"
            self.out("stopping: resetting profile and services")
            self.reset_testbed()
            self._finish(condition, run_dir, meta, INTERRUPTED)
            raise
        except CampaignAbort as error:
            meta["error"] = str(error)
            self.reset_testbed()
            self._finish(condition, run_dir, meta, FAILED)
            raise
        except Exception as error:
            meta["error"] = f"{type(error).__name__}: {error}"
            meta["traceback"] = traceback.format_exc(limit=5)
            self.out(f"run failed: {meta['error']}")
            self.reset_testbed()
            self._finish(condition, run_dir, meta, FAILED)
            return FAILED
        self._finish(condition, run_dir, meta, status)
        return status

    def _retire_old_attempt(self, condition: Condition, run_dir: Path, attempt: int) -> None:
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

    def _new_meta(self, condition: Condition, plan_index: int, attempt: int) -> dict[str, Any]:
        return {
            "format": META_FORMAT,
            "run_id": condition.run_id,
            "status": RUNNING,
            "error": None,
            "seed": condition.seed,
            "attempt": attempt,
            "plan_index": plan_index,
            "matrix": {"name": self.matrix.name, "sha256": self.matrix.sha256, "seed": self.matrix.seed},
            "condition": condition.factors(),
            "timing": condition.timing_dict(),
            "edges": list(self.env.edges),
            "devices_per_edge": {},
            "phases": {},
            "window": None,
            "outage": None,
            "store_forward_check": None,
            "sync_check": None,
            "anomaly_mode_check": None,
            "sync_settings": [],
            "panel_check": None,
            "profile_check": {"status": "skipped", "detail": "the run ended before the check"},
            "expected_containers": [],
            "infra_check": {"status": "skipped", "containers": {}, "problems": []},
            "placement_check": {"status": "skipped", "running": {}, "unexpected": [], "problems": []},
            "session_purge": {"status": "skipped", "purge": None, "queues": None, "problems": []},
            "missing_containers": [],
            "unexpected_containers": [],
            "gaps": [],
            "warnings": [],
            "brokers": {},
            "messages": None,
            "labels": None,
            "clock_offset": {"start": {}, "end": {}, "max_abs_offset_ms": None},
            "clock_window": {"status": "skipped", "threshold_ms": collect.CHRONY_TARGET_MS, "reference": None, "path": [], "vms": {}, "problems": [], "missing": [], "reference_jump_suspected": False, "vm_jump_suspected": None},
            "versions": {},
            "router_wan": {},
            "counters": {},
        }

    def _phase(self, condition: Condition, meta: dict[str, Any], phase: str, duration_s: float | None = None) -> None:
        moment = self.clock.now()
        meta["phases"][phase] = moment
        self.out(f"  phase {phase}")
        self._publish_phase(condition, phase, moment, duration_s)
        if self.state:
            self.state.mark_phase(condition.run_id, phase, moment)
        if self.on_phase:
            self.on_phase(condition.run_id, phase, moment)
        self._progress_update(condition, meta, None if duration_s is None else moment + duration_s)

    def _campaign_progress(self) -> dict[str, Any]:
        return {"matrix": self.matrix.name, "done": self._done_count(), "total": len(self.matrix.conditions)}

    def _progress_update(self, condition: Condition, meta: dict[str, Any], phase_end: float | None) -> None:
        if not self.progress:
            return
        now = self.clock.now()
        eta = self._eta.eta(now, self._run_started, condition.estimate_s(), [item.estimate_s() for item in self._remaining], phase_end)
        self.progress.update(meta, eta, self._campaign_progress())

    def _lifecycle(self, condition: Condition, run_dir: Path, meta: dict[str, Any]) -> None:
        timing = condition.timing
        table = collect.load_placement(self.env.placement_table)
        extra = collect.load_placement(self.env.sync_table) if condition.sync else None
        expected = collect.expected_services(condition.arch, self.env.edges, table, extra)
        meta["expected_containers"] = sorted(f"{vm}/{service}" for vm, service in expected)
        per_edge = split_devices(condition.devices, len(self.env.edges))
        meta["devices_per_edge"] = dict(zip(self.env.edges, per_edge))

        self._phase(condition, meta, "versions")
        meta["versions"] = self._read_versions()
        meta["clock_offset"]["start"] = self._read_clocks()

        self._phase(condition, meta, "profile")
        self.executor.run(self.commands.wan_profile(condition.profile))
        self._active_profile = condition.profile
        self._wan_state = "up"
        answer = self.executor.run(self.commands.netem_show())
        if self.dry:
            meta["profile_check"] = {"status": "skipped", "detail": "dry run"}
        else:
            meta["profile_check"] = collect.check_profile(condition.profile, answer, self.env.profiles_conf)
            if meta["profile_check"]["status"] == "fail":
                raise RunFailed("network profile not as planned before the measurement: " + meta["profile_check"]["detail"])

        self._phase(condition, meta, "reset")
        for vm in [*self.env.edges, "fog", "cloud"]:
            self.executor.run(self.commands.switch_reset(vm, condition.arch))
        for vm in self.env.edges:
            if self.executor.run(self.commands.labels_present(vm)).rc == 0:
                meta["warnings"].append(f"labels: old labels.csv still present on {vm} after the reset")
        meta["infra_check"] = self._check_infra()
        if meta["infra_check"]["status"] == "fail":
            raise RunFailed("infrastructure not running before the services: " + "; ".join(meta["infra_check"]["problems"]))
        meta["session_purge"] = self._purge_sessions(meta)
        if meta["session_purge"]["status"] == "fail":
            raise RunFailed("broker sessions not empty before the services: " + "; ".join(meta["session_purge"]["problems"]))

        self._phase(condition, meta, "services")
        self._start_services(condition, per_edge)
        containers = {vm: self.executor.run(self.commands.images(vm)) for vm in self.env.stack_vms()}
        meta["versions"]["images"] = {vm: result.stdout.splitlines() for vm, result in containers.items()}
        meta["placement_check"] = self._check_placement(expected, containers)
        if meta["placement_check"]["status"] == "fail":
            check = meta["placement_check"]
            details = []
            if check["unexpected"]:
                details.append("containers outside the placement: " + ", ".join(check["unexpected"]))
            details.extend(check["problems"])
            raise RunFailed("placement check before the measurement failed, " + "; ".join(details))

        self._phase(condition, meta, "capture")
        self._start_monitor(condition, expected)
        self.capture.start(run_dir, topics_for(condition.has_outage), sync_topics())
        self._capture_active = True

        self._phase(condition, meta, "fleet")
        for vm in self.env.edges:
            self.executor.run(self.commands.fleet_start(vm))

        self._phase(condition, meta, "warmup", timing.warmup_s)
        self._warmup_with_panel_check(meta, timing.warmup_s)

        self._phase(condition, meta, "measure", timing.outage_at_s if condition.has_outage else timing.measure_s)
        window_start = self.clock.now()
        counters_start = self._read_router("start", condition, meta, window_start)
        if condition.has_outage:
            self.clock.sleep(timing.outage_at_s)
            self._wan_state = "down"
            self._phase(condition, meta, "outage", condition.outage_s)
            self._run_outage(condition, run_dir, meta)
            self._phase(condition, meta, "recovery", timing.recovery_s)
            self.clock.sleep(timing.recovery_s)
        else:
            self.clock.sleep(timing.measure_s)
        window_end = self.clock.now()
        meta["window"] = {"start": window_start, "end": window_end, "seconds": round(window_end - window_start, 3)}
        counters_end = self._read_router("end", condition, meta, window_end)

        self._phase(condition, meta, "fleet_stop")
        for vm in self.env.edges:
            self.executor.run(self.commands.fleet_stop(vm))

        self._phase(condition, meta, "drain", timing.drain_s)
        self.clock.sleep(timing.drain_s)
        final_moment = self.clock.now()

        self._phase(condition, meta, "capture_stop")
        self._capture_status = dict(self.capture.stop())
        self._capture_active = False
        self._stop_monitor()

        self._phase(condition, meta, "teardown")
        self._stop_stacks()
        self.clock.sleep(timing.cooldown_s)

        self._phase(condition, meta, "collect")
        if not self.dry:
            self._collect(condition, run_dir, meta, expected, final_moment, counters_start, counters_end)

    def _warmup_with_panel_check(self, meta: dict[str, Any], warmup_s: float) -> None:
        budget = PANEL_CHECK_ATTEMPTS * PANEL_CHECK_WAIT_S
        started = self.clock.now()
        self.clock.sleep(max(0.0, warmup_s - budget))
        meta["panel_check"] = self._check_panel()
        self.clock.sleep(max(0.0, warmup_s - (self.clock.now() - started)))

    def _check_panel(self) -> dict[str, Any]:
        url = self.env.panel_internal_url
        record: dict[str, Any] = {"status": "skipped", "url": url, "checked_at": self.clock.now(), "attempts": 0, "brokers": None, "detail": ""}
        if not url:
            record["detail"] = "panel_internal_url is empty, no panel deployed"
            return record
        if self.dry:
            self.out(f"    [panel] GET {url}")
            return record
        for attempt in range(1, PANEL_CHECK_ATTEMPTS + 1):
            record["attempts"] = attempt
            record["checked_at"] = self.clock.now()
            try:
                answer = json.loads(self.panel_get(url))
                brokers = answer.get("brokers") or {}
                connected = answer["connected"] is True or any(value is True for value in brokers.values())
            except (OSError, ValueError, KeyError, AttributeError) as error:
                record.update(status="unreachable", brokers=None, detail=f"{type(error).__name__}: {error}")
            else:
                record.update(status="connected" if connected else "clear", brokers=brokers, detail="")
                if not connected:
                    return record
            if attempt < PANEL_CHECK_ATTEMPTS:
                self.clock.sleep(PANEL_CHECK_WAIT_S)
        return record

    def _check_infra(self) -> dict[str, Any]:
        record: dict[str, Any] = {"status": "skipped", "containers": {}, "problems": []}
        answers = {vm: self.executor.run(self.commands.infra_status(vm)) for vm in self.env.stack_vms()}
        if self.dry:
            return record
        for vm, result in answers.items():
            if result.rc != 0:
                record["problems"].append(f"{vm}: docker ps failed with exit {result.rc}")
                continue
            states = {}
            for line in result.stdout.splitlines():
                fields = line.split("\t")
                if len(fields) != 3:
                    continue
                service = prom.split_container(fields[0])
                if service in INFRA_SERVICES:
                    states[service] = {"state": fields[1], "status": fields[2]}
            record["containers"][vm] = states
            for service in INFRA_BY_ROLE[self.env.role_of(vm)]:
                found = states.get(service)
                if found is None:
                    record["problems"].append(f"{vm}/{service} missing")
                elif found["state"] != "running":
                    record["problems"].append(f"{vm}/{service} {found['state']}: {found['status']}")
                elif "(unhealthy)" in found["status"] or (service in INFRA_HEALTHCHECKED and "(healthy)" not in found["status"]):
                    record["problems"].append(f"{vm}/{service} not healthy: {found['status']}")
        record["status"] = "fail" if record["problems"] else "pass"
        return record

    def _purge_sessions(self, meta: dict[str, Any]) -> dict[str, Any]:
        record: dict[str, Any] = {"status": "skipped", "purge": None, "queues": None, "problems": []}
        if self.dry:
            for line in sessions.plan_lines(self.env):
                self.out(line)
            return record
        record["purge"] = self.purge.purge()
        record["problems"].extend(record["purge"]["problems"])
        if not record["problems"]:
            record["queues"] = sessions.check_queues(self.prometheus, self.clock.now(), self.clock.now, self.clock.sleep)
            record["problems"].extend(record["queues"]["problems"])
            meta["warnings"].extend(f"broker sessions: {warning}" for warning in record["queues"]["warnings"])
        if record["problems"]:
            record["status"] = "fail"
        elif record["queues"]["unverified"]:
            record["status"] = "unverified"
            self._gap(meta, "session_queue_unverified", "; ".join(record["queues"]["unverified"]))
        else:
            record["status"] = "pass"
        return record

    def _check_placement(self, expected: list[tuple[str, str]], containers: dict[str, Result]) -> dict[str, Any]:
        record: dict[str, Any] = {"status": "skipped", "running": {}, "unexpected": [], "problems": []}
        if self.dry:
            return record
        wanted = set(expected)
        for vm, result in containers.items():
            if result.rc != 0:
                record["problems"].append(f"{vm}: docker ps failed with exit {result.rc}")
                continue
            services = sorted(prom.split_container(line.split()[0]) or line.split()[0] for line in result.stdout.splitlines() if line.strip())
            record["running"][vm] = services
            record["unexpected"].extend(f"{vm}/{service}" for service in services if service not in INFRA_SERVICES and (vm, service) not in wanted)
        record["unexpected"].sort()
        record["status"] = "fail" if record["unexpected"] or record["problems"] else "pass"
        return record

    def _start_services(self, condition: Condition, per_edge: list[int]) -> None:
        publisher = "sf_queue" if condition.store_forward else "direct"
        store_forward = "on" if condition.store_forward else "off"
        devices_by_edge = dict(zip(self.env.edges, per_edge))
        for vm in self.env.stack_vms():
            settings = {
                "EXPERIMENT_DEVICES": str(condition.devices),
                "RUN_ID": condition.run_id,
                "SEED": str(condition.seed),
                "ANOMALY_RATE": f"{condition.anomaly_rate:g}",
                "SENSOR_INTERVAL_S": f"{condition.interval_s:g}",
                "TIME_SCALE": f"{condition.time_scale:g}",
                "UPSTREAM_SYNC": "on" if condition.sync else "off",
            }
            if condition.anomaly_mode != "thread":
                settings["ANOMALY_MODE"] = condition.anomaly_mode
            if vm in devices_by_edge:
                settings["DEVICES"] = str(devices_by_edge[vm])
            self.executor.run(self.commands.switch_up(vm, condition.arch, condition.profile, publisher, store_forward, settings))

    def _run_outage(self, condition: Condition, run_dir: Path, meta: dict[str, Any]) -> None:
        command = self.commands.outage(condition.outage_s, condition.outage_mode, OUTAGE_GRACE_S)
        record: dict[str, Any] = {
            "requested_s": condition.outage_s,
            "mode": condition.outage_mode,
            "down_ts": None,
            "up_ts": None,
            "duration_s": None,
            "exit_code": None,
            "source": "outage.sh stdout",
        }
        meta["outage"] = record
        self._outage_handle = self.executor.start(command)
        result = self._outage_handle.wait(command.timeout_s)
        self._outage_handle = None
        self._wan_state = "down" if result.rc == OUTAGE_NOT_RESTORED else "up"
        self._record_outage(condition, run_dir, record, result, meta)
        if result.rc == 0:
            return
        if result.rc == OUTAGE_NOT_RESTORED:
            raise CampaignAbort("outage.sh could not restore the link or profile, exit 4")
        if result.rc in RESTORED_SIGNAL_CODES:
            raise RunFailed(f"outage.sh got a signal, exit {result.rc}, link restored, outage cut short")
        if result.rc == OUTAGE_ACTIVE:
            raise RunFailed("outage.sh: an outage is already active")
        if result.rc == TIMEOUT_RC:
            self._soft(self.commands.outage_stop())
            raise RunFailed("outage.sh did not end in time, sent TERM")
        if result.rc not in (1, 2):
            self._soft(self.commands.outage_stop())
        raise RunFailed(f"outage.sh failed with exit {result.rc}: {result.stderr.strip()[:200]}")

    def _record_outage(self, condition: Condition, run_dir: Path, record: dict[str, Any], result: Result, meta: dict[str, Any]) -> None:
        if self.dry:
            return
        times = collect.parse_outage_stdout(result.stdout)
        record.update(times)
        record["exit_code"] = result.rc
        down_ts, up_ts = times["down_ts"], times["up_ts"]
        if down_ts is not None and up_ts is not None:
            record["duration_s"] = round(up_ts - down_ts, 3)
            if result.rc == 0 and abs(record["duration_s"] - condition.outage_s) > OUTAGE_DURATION_TOLERANCE_S:
                meta["warnings"].append(f"outage lasted {record['duration_s']} s, requested {condition.outage_s} s")
        elif result.rc == 0:
            self._gap(meta, "outage_times", "outage.sh ended with 0 but stdout has no down and up times")
        collect.write_csv(run_dir / "outage.csv", collect.OUTAGE_COLUMNS, [{"run_id": condition.run_id, **record}])

    def _stop_outage(self) -> None:
        handle, self._outage_handle = self._outage_handle, None
        if handle is None:
            return
        self._soft(self.commands.outage_stop())
        try:
            result = handle.wait(OUTAGE_STOP_WAIT_S)
        except (Exception, KeyboardInterrupt) as error:
            self.out(f"  warning: outage process did not end: {error}")
            return
        meta = self._current_meta
        if meta is not None and meta.get("outage") is not None:
            times = collect.parse_outage_stdout(result.stdout)
            meta["outage"].update(times)
            meta["outage"]["exit_code"] = result.rc
            if times["down_ts"] is not None and times["up_ts"] is not None:
                meta["outage"]["duration_s"] = round(times["up_ts"] - times["down_ts"], 3)
        if result.rc == OUTAGE_NOT_RESTORED:
            self.out("  warning: outage.sh could not restore the link, exit 4")

    def _gap(self, meta: dict[str, Any], kind: str, detail: str) -> None:
        meta["gaps"].append({"kind": kind, "detail": detail})

    def _soft(self, command, attempts: int = 1) -> Result:
        result = Result(1)
        for attempt in range(attempts):
            try:
                result = self.executor.run(command)
            except CommandError as error:
                result = error.result
                self.out(f"  warning: {error}")
            except KeyboardInterrupt:
                result = Result(130)
            if result.rc != OUTAGE_ACTIVE:
                return result
            if attempt + 1 < attempts:
                self.clock.sleep(PROFILE_RETRY_WAIT_S)
        return result

    def _stop_stacks(self) -> None:
        for vm in [*self.env.edges, "fog", "cloud"]:
            self._soft(self.commands.stack_stop(vm))

    def reset_testbed(self) -> None:
        self._stop_outage()
        if self._capture_active:
            try:
                self._capture_status = dict(self.capture.stop())
            except KeyboardInterrupt:
                pass
            except Exception as error:
                self.out(f"  warning: capture did not stop cleanly: {error}")
            self._capture_active = False
        self._stop_monitor()
        cleared = self._soft(self.commands.wan_profile("clear"), attempts=PROFILE_RETRIES)
        if cleared.rc == 0:
            self._active_profile = "clear"
        for vm in self.env.edges:
            self._soft(self.commands.fleet_stop(vm))
        self._stop_stacks()

    def _read_versions(self) -> dict[str, Any]:
        if self._versions is None:
            vms = {vm: collect.parse_git_head(self.executor.run(self.commands.git_head(vm)).stdout) for vm in self.env.stack_vms()}
            router = self.executor.run(self.commands.router_scripts_hash())
            orchestrator = self.executor.run(self.commands.git_head(MONITORING))
            self._versions = {
                "orchestrator": {"package": __version__, **collect.parse_git_head(orchestrator.stdout)},
                "vms": vms,
                "router_scripts": router.stdout.strip().splitlines(),
            }
        return dict(self._versions)

    def _read_clocks(self) -> dict[str, Any]:
        reference = self.env.host_of(MONITORING)
        return {
            vm: collect.clock_against_reference(self.executor.run(self.commands.chrony(vm)).stdout, reference, vm == MONITORING)
            for vm in self.env.clock_vms()
        }

    def _read_router(self, phase: str, condition: Condition, meta: dict[str, Any], moment: float) -> dict[str, dict[str, int]]:
        result = self.executor.run(self.commands.counters_show())
        if self.dry:
            return {}
        counters = collect.parse_wan_counters(result.stdout) if result.rc == 0 else {}
        meta.setdefault("_router_rows", []).extend(collect.router_rows(condition.run_id, phase, moment, counters))
        if not counters:
            self._gap(meta, "router_counters", f"traffic-counters.sh show unreadable at {phase}, exit {result.rc}")
        return counters

    def _collect(self, condition, run_dir, meta, expected, final_moment, counters_start, counters_end) -> None:
        run_id = condition.run_id
        window_start, window_end = meta["window"]["start"], meta["window"]["end"]
        self._collect_brokers(meta)
        meta["messages"] = collect.derive_messages(run_dir, run_id, condition.arch, condition.has_outage, RAW_BROKERS)
        if meta["messages"]["results"]["rows"] == 0:
            meta["warnings"].append("no result records in this run")
        sync_stats = collect.derive_sync(run_dir, run_id)
        sync_times = sync_stats.pop("rx_ts")
        meta["messages"]["sync"] = sync_stats
        collect.compress_raw(run_dir, RAW_BROKERS)

        collect.write_csv(run_dir / "router_counters.csv", collect.ROUTER_COLUMNS, meta.pop("_router_rows", []))
        if counters_start and counters_end:
            deltas = collect.router_deltas(counters_start, counters_end)
            meta["router_wan"] = deltas
            if any(value < 0 for entry in deltas.values() for value in entry.values()):
                self._gap(meta, "router_counters", "a router counter went backwards inside the window")

        answers = {vm: self.executor.run(self.commands.labels_read(vm)) for vm in self.env.edges}
        meta["labels"] = collect.merge_labels(run_dir, run_id, answers, meta["warnings"])

        meta["clock_offset"]["end"] = self._read_clocks()
        self._check_clocks(meta)

        self.prometheus.reset()
        meta["clock_window"] = self._check_clock_window(condition, meta, window_start, window_end)
        self._collect_resources(condition, run_dir, meta, expected, window_start, window_end)
        moments = {"start": window_start, "end": window_end, "final": final_moment}
        rows = prom.collect_service_metrics(self.prometheus, run_id, moments, {"final": window_start})
        collect.write_csv(run_dir / "service_metrics.csv", collect.SERVICE_METRIC_COLUMNS, rows)
        missing = prom.missing_service_metrics(rows, expected)
        if missing:
            self._gap(meta, "service_counters", "missing " + ", ".join(missing))
        meta["counters"] = prom.counter_totals(rows)
        dropped = meta["counters"]["decision_anomaly_dropped_total"]
        if dropped:
            meta["warnings"].append(f"anomaly scoring dropped {dropped:g} readings")
        self._verify_store_forward(condition, meta, expected, window_start, window_end)
        self._verify_sync(condition, meta, expected, sync_times)
        self._verify_anomaly_mode(condition, meta, expected)
        if self.prometheus.failures:
            self._gap(meta, "prometheus", "; ".join(self.prometheus.failures))

    def _collect_brokers(self, meta: dict[str, Any]) -> None:
        meta["brokers"] = self._capture_status
        for name in RAW_BROKERS:
            status = self._capture_status.get(name)
            if status is None or not status["ever_connected"]:
                self._gap(meta, "broker", f"{name}: never connected")
            elif not status["connected_at_stop"]:
                self._gap(meta, "broker", f"{name}: not connected at the end of the run")
            elif status["disconnects"]:
                meta["warnings"].append(f"broker {name}: {status['disconnects']} disconnects, the session is persistent")

    def _check_clocks(self, meta: dict[str, Any]) -> None:
        offsets = []
        for moment in ("start", "end"):
            for vm, value in meta["clock_offset"][moment].items():
                if value is None:
                    self._gap(meta, "clock_offset", f"{vm}: chronyc unreadable at {moment}")
                    continue
                if value["offset_ms"] is not None:
                    offsets.append(abs(value["offset_ms"]))
                if vm == MONITORING:
                    if not value["ok"]:
                        meta["warnings"].append(f"clock: monitoring at {moment} not synchronised, stratum {value['stratum']}, leap {value['leap']}")
                    if not value["local_reference"]:
                        meta["warnings"].append(f"clock: monitoring at {moment} follows {value['reference'] or value['reference_id']}, not its local clock")
                elif not value["tracks_reference"]:
                    meta["warnings"].append(f"clock: {vm} at {moment} does not track monitoring, reference {value['reference']}, stratum {value['stratum']}")
                elif value["offset_ms"] is None:
                    meta["warnings"].append(f"clock: {vm} at {moment} has no sourcestats for monitoring")
                elif not value["ok"]:
                    meta["warnings"].append(
                        f"clock: {vm} at {moment} offset to monitoring {value['offset_ms']:.3f} ms, std dev {value['std_dev_ms']:.3f} ms, "
                        f"system {value['system_offset_ms']:.3f} ms, stratum {value['stratum']}, leap {value['leap']}"
                    )
        meta["clock_offset"]["reference"] = MONITORING
        meta["clock_offset"]["threshold_ms"] = collect.CHRONY_TARGET_MS
        meta["clock_offset"]["max_abs_offset_ms"] = round(max(offsets), 4) if offsets else None

    def _check_clock_window(self, condition: Condition, meta: dict[str, Any], start: float, end: float) -> dict[str, Any]:
        threshold = collect.CHRONY_TARGET_MS
        reference = self.env.host_of(MONITORING)
        table = collect.load_placement(self.env.placement_table)
        path = collect.timestamp_path(condition.arch, self.env.edges, table, condition.has_outage)
        record: dict[str, Any] = {"status": "pass", "threshold_ms": threshold, "reference": reference, "path": path, "vms": {}, "problems": [], "missing": []}
        timex = prom.clock_window(self.prometheus, start, end)
        for vm in self.env.clock_vms():
            on_path = vm in path
            entry: dict[str, Any] = {"on_path": on_path}
            found: list[str] = []
            missing: list[str] = []
            if vm == MONITORING:
                entry["basis"] = "chronyc tracking"
                entry["tracking"] = {}
                for moment in ("start", "end"):
                    value = meta["clock_offset"][moment].get(MONITORING)
                    if value is None:
                        missing.append(f"{vm}: chronyc tracking unreadable at {moment}")
                        continue
                    entry["tracking"][moment] = {key: value[key] for key in ("reference_id", "reference", "stratum", "leap")}
                    found.extend(f"{vm} at {moment}: {problem}" for problem in collect.reference_problems(value))
            else:
                entry["basis"] = "tracking.log"
                result = self.executor.run(self.commands.tracking_log(vm, start, end))
                if result.rc != 0 or collect.TRACKING_MISSING in result.stdout:
                    missing.append(f"{vm}: {collect.TRACKING_LOG} not readable")
                else:
                    entry.update(collect.tracking_summary(collect.parse_tracking_log(result.stdout, start, end)))
                    if not entry["updates"]:
                        missing.append(f"{vm}: no tracking.log update in the window")
                    else:
                        others = [address for address in entry["references"] if address != reference]
                        if others:
                            found.append(f"{vm} tracked {', '.join(others)}, not {reference}")
                        if entry["max_abs_offset_ms"] >= threshold:
                            found.append(f"{vm} offset up to {entry['max_abs_offset_ms']:.3f} ms")
            series = timex.get(vm, {})
            if "min_sync_status" in series:
                entry["sync_status_min"] = series["min_sync_status"]
                if series["min_sync_status"] < 1 and vm != MONITORING:
                    found.append(f"{vm} not synchronised (node_timex_sync_status 0)")
            elif vm != MONITORING:
                missing.append(f"{vm}: no node_timex_sync_status series in the window")
            if {"max_offset_s", "min_offset_s"} <= set(series):
                entry["timex_max_abs_offset_ms"] = round(max(abs(series["max_offset_s"]), abs(series["min_offset_s"])) * 1000, 4)
            error = series.get("max_estimated_error_s")
            entry["timex_max_estimated_error_ms"] = round(error * 1000, 4) if error is not None else None
            record["vms"][vm] = entry
            if on_path:
                record["problems"].extend(found)
                record["missing"].extend(missing)
            else:
                meta["warnings"].extend(f"clock window: {item}, off the timestamp path" for item in found)
                meta["warnings"].extend(f"clock window: {item}" for item in missing)
        over = {vm: (entry["over_threshold_from"], entry["over_threshold_to"]) for vm, entry in record["vms"].items() if entry.get("over_threshold_from") is not None}
        record.update(collect.jump_suspicion(over))
        if record["missing"]:
            self._gap(meta, "clock_window", "; ".join(record["missing"]))
        record["status"] = "fail" if record["problems"] else ("incomplete" if record["missing"] else "pass")
        return record

    def _collect_resources(self, condition, run_dir, meta, expected, window_start, window_end) -> None:
        rows, seen, running = prom.collect_resources(self.prometheus, condition.run_id, window_start, window_end, self.env.prometheus_step_s)
        collect.write_csv(run_dir / "resources.csv", collect.RESOURCE_COLUMNS, rows)
        wanted = set(expected)
        missing = sorted({f"{vm}/{service}/{kind}" for kind, found in seen.items() for vm, service in wanted - found})
        meta["missing_containers"] = missing
        if missing:
            self._gap(meta, "container_series", "missing " + ", ".join(missing))
        present = set().union(*seen.values())
        if running is not None:
            present &= running
        unexpected = sorted(f"{vm}/{service}" for vm, service in present - wanted)
        meta["unexpected_containers"] = unexpected
        if unexpected:
            meta["warnings"].append("containers outside the placement: " + ", ".join(unexpected))
        overhead = {(row["series"], row["vm"]) for row in rows if row["series"].startswith("overhead_")}
        for vm in self.env.stack_vms():
            if ("overhead_cadvisor_cpu_cores", vm) not in overhead:
                meta["warnings"].append(f"no cadvisor overhead series on {vm}")
        for vm in ("fog", "cloud"):
            if ("overhead_mosquitto_exporter_cpu_cores", vm) not in overhead:
                meta["warnings"].append(f"no mosquitto-exporter overhead series on {vm}")

    def _verify_store_forward(self, condition, meta, expected, window_start, window_end) -> None:
        check = prom.check_store_forward(self.prometheus, window_start, condition.arch, expected, condition.store_forward)
        if not check["verified"]:
            check = prom.check_store_forward(self.prometheus, window_end, condition.arch, expected, condition.store_forward)
        meta["store_forward_check"] = check
        if not check["verified"] and condition.store_forward:
            self._gap(meta, "store_forward_unverified", "; ".join(check["problems"]))

    def _verify_sync(self, condition, meta, expected, sync_times) -> None:
        window_start, window_end = meta["window"]["start"], meta["window"]["end"]
        settings = prom.sync_settings(self.prometheus, window_start, expected)
        if not any(entry["verifiable"] for entry in settings):
            settings = prom.sync_settings(self.prometheus, window_end, expected)
        meta["sync_settings"] = settings
        check = collect.check_sync(condition.sync, condition.arch, sync_times, meta["window"], meta["outage"], settings)
        meta["sync_check"] = check
        meta["warnings"].extend(f"sync: {warning}" for warning in check["warnings"])

    def _verify_anomaly_mode(self, condition, meta, expected) -> None:
        window_start, window_end = meta["window"]["start"], meta["window"]["end"]
        settings = prom.anomaly_mode_settings(self.prometheus, window_start, expected)
        if not any(entry["verifiable"] for entry in settings):
            settings = prom.anomaly_mode_settings(self.prometheus, window_end, expected)
        meta["anomaly_mode_check"] = collect.check_anomaly_mode(condition.anomaly_mode, settings)

    def _classify(self, meta: dict[str, Any]) -> str:
        if self.dry:
            return OK
        reasons = []
        panel = meta["panel_check"]
        if panel["status"] == "connected":
            reasons.append(f"panel holds a broker connection during the run: {panel['brokers']}")
        elif panel["status"] == "unreachable":
            reasons.append(f"panel state unreachable, non-interference cannot be shown: {panel['detail']}")
        window = meta["clock_window"]
        if window["status"] == "fail":
            reasons.append(f"clock above {window['threshold_ms']:g} ms on the timestamp path during the window: " + "; ".join(window["problems"]))
        foreign = (meta.get("messages") or {}).get("foreign_run", 0)
        if foreign:
            reasons.append(f"{foreign} messages of another run arrived during this run (foreign_run)")
        check = meta["store_forward_check"]
        expected_off = not meta["condition"]["store_forward"]
        if check["mismatch"] or (expected_off and not check["verified"]):
            reasons.append("store-and-forward setting not verified: " + "; ".join(check["problems"]))
        sync_check = meta.get("sync_check") or {}
        if sync_check.get("status") == "fail":
            reasons.append("upstream sync check failed: " + "; ".join(sync_check["problems"]))
        mode_check = meta.get("anomaly_mode_check") or {}
        if mode_check.get("status") == "fail":
            reasons.append("anomaly mode check failed: " + "; ".join(mode_check["problems"]))
        if reasons:
            meta["error"] = " | ".join(reasons)
            return INVALID
        return INCOMPLETE if meta["gaps"] else OK

    def _finish(self, condition: Condition, run_dir: Path, meta: dict[str, Any], status: str) -> None:
        meta.pop("_router_rows", None)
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
        collect.update_index(
            self.campaign_dir / "index.csv",
            {
                "run_id": condition.run_id,
                "experiment": condition.experiment,
                "rep": condition.rep,
                "seed": condition.seed,
                "arch": condition.arch,
                "profile": condition.profile,
                "devices": condition.devices,
                "interval_s": f"{condition.interval_s:g}",
                "outage_s": condition.outage_s,
                "store_forward": str(condition.store_forward).lower(),
                "status": status,
                "window_start": window.get("start", ""),
                "window_end": window.get("end", ""),
                "results": (messages.get("results") or {}).get("rows", ""),
                "gaps": len(meta["gaps"]),
                "warnings": len(meta["warnings"]),
            },
        )
        for warning in meta["warnings"]:
            self.out(f"  warning: {warning}")
        for gap in meta["gaps"]:
            self.out(f"  gap {gap['kind']}: {gap['detail']}")
        self.out(f"  status {status}")
        if self.state:
            extra = {"error": meta["error"]} if meta["error"] else {}
            self.state.mark(condition.run_id, status, self.clock.now(), **extra)
