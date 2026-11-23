from __future__ import annotations

import json
import re
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from agri_common.testing import FakeBroker
from agri_exp import collect, prom
from agri_exp.capture import BrokerCapture
from agri_exp.envconfig import build_env
from agri_exp.live import StatePublisher
from agri_exp.matrix import build_matrix
from agri_exp.orchestrator import INFRA_BY_ROLE, INFRA_HEALTHCHECKED, INFRA_SERVICES, Clock, Orchestrator
from agri_exp.remote import CommandError, Result

EXPERIMENTS = Path(__file__).resolve().parents[1]
REPO = EXPERIMENTS.parent
LABEL_HEADER = "run_id,device_id,ts,seq,kind,field,episode\n"
IMAGES = {"mosquitto": "eclipse-mosquitto:2.0", "cadvisor": "gcr.io/cadvisor/cadvisor:v0.49.1", "mosquitto-exporter": "sapcc/mosquitto-exporter:0.8.0"}
LAST_OVER_TIME = re.compile(r"last_over_time\((?P<selector>[a-z_]+\{[^}]*\})\[(?P<seconds>[0-9]+)s\]\)")
CHRONY_OK = "A,ntp,3,1790000000.0,0.0002,0.0001,0.0001,1.0,0.0,0.01,0.001,0.001,64.0,Normal\n"
LOCAL_TRACKING = "7F7F0101,,8,1790000000.0,{system},0.0,0.0,1.0,0.0,0.01,0.0,0.0,64.0,Normal\n"
CLIENT_TRACKING = "0A14000A,{reference},9,1790000000.0,{system},0.0001,0.0001,1.0,0.0,0.01,0.001,0.001,64.0,Normal\n"
SOURCE_LINE = "^,{state},{address},8,6,377,20,{offset},{offset},0.00005\n"
SOURCESTATS_LINE = "{address},12,7,708,0.001,0.034,{offset},{std_dev}\n"
TRACKING_BANNER = (
    "=" * 135 + "\n"
    + "   Date (UTC) Time     IP Address   St   Freq ppm   Skew ppm     Offset L Co  Offset sd Rem. corr. Root delay Root disp. Max. error\n"
    + "=" * 135 + "\n"
)
TRACKING_ROW = "{stamp} {reference:<15}  9     -3.541      0.075 {offset:10.3e} N  1 {sd:10.3e} -2.084e-06  1.534e-04  3.472e-05  8.304e-05\n"


def base_env_data(tmp_path: Path, edges: int = 2) -> dict:
    inventory = yaml.safe_load((REPO / "infra" / "inventory.yml").read_text(encoding="utf-8"))
    inventory["edges"]["count"] = edges
    path = tmp_path / "inventory.yml"
    path.write_text(yaml.safe_dump(inventory), encoding="utf-8")
    return {"inventory": str(path), "state_dir": str(tmp_path / "state"), "textfile_dir": str(tmp_path / "textfile"), "brokers": {"fog": {"user": "orchestrator"}, "cloud": {"user": "orchestrator"}}}


NETEM_VALUES = {
    "good": {"delay": 0.010, "jitter": 0.002, "distribution": "-", "loss": 0.0, "rate": 0},
    "rural": {"delay": 0.060, "jitter": 0.015, "distribution": "normal", "loss": 0.01, "rate": 250000},
    "poor": {"delay": 0.150, "jitter": 0.040, "distribution": "normal", "loss": 0.05, "rate": 64000},
}
NETEM_ALIASES = {"bad": "poor"}
ROUTER_EXIT_DEVICES = ("ens224", "ens256")


def netem_root(handle: str, delay: float, jitter: float, loss: float, rate: int, limit: int = 1000) -> dict:
    options: dict = {"limit": limit}
    if delay or jitter:
        options["delay"] = {"delay": delay, "jitter": jitter, "correlation": 0}
    if loss:
        options["loss-random"] = {"loss": loss, "correlation": 0}
    if rate:
        options["rate"] = {"rate": rate, "packetoverhead": 0, "cellsize": 0, "celloverhead": 0}
    options["ecn"] = False
    options["gap"] = 0
    return {"kind": "netem", "handle": handle, "root": True, "refcnt": 2, "options": options}


def netem_status_data(profile: str) -> dict:
    name = NETEM_ALIASES.get(profile, profile)
    values = NETEM_VALUES[name]
    status = {}
    for index, device in enumerate(ROUTER_EXIT_DEVICES):
        handle = f"800{index + 1}:"
        root = netem_root(handle, values["delay"], values["jitter"], values["loss"], values["rate"])
        status[device] = {"record": f"{handle} {name} {values['distribution']}", "qdisc": [root]}
    return status


def netem_status(profile: str) -> str:
    return json.dumps(netem_status_data(profile))


class FakeClock(Clock):
    def __init__(self, testbed: "Testbed | None" = None, start: float = 1_790_000_000.0):
        self.current = start
        self.testbed = testbed

    def now(self) -> float:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.current += max(0.0, seconds)
        if self.testbed:
            self.testbed.tick()


class OutageHandle:
    def __init__(self, testbed: "Testbed", seconds: int):
        self.testbed = testbed
        self.seconds = seconds
        self.waits = 0

    def wait(self, timeout_s: float) -> Result:
        testbed = self.testbed
        self.waits += 1
        down = testbed.clock.now() + testbed.router_clock_shift
        if testbed.interrupt_outage and self.waits == 1:
            testbed.outage_down_ts = down
            raise KeyboardInterrupt
        if testbed.interrupt_outage:
            return Result(143, f"wan_state=down ts={testbed.outage_down_ts:.3f}\nwan_state=up ts={down + 3:.3f}\n", "")
        testbed.clock.current += self.seconds + 1.5
        testbed.tick()
        if testbed.outage_result is not None:
            return testbed.outage_result
        return Result(0, f"wan_state=down ts={down:.3f}\nwan_state=up ts={down + self.seconds + 0.25:.3f}\n", "")


class Testbed:
    dry_run = False
    __test__ = False

    def __init__(self, env, brokers):
        self.env = env
        self.brokers = brokers
        self.clock = FakeClock(self)
        self.log: list = []
        self.config: dict = {}
        self.fleet: set[str] = set()
        self.fleet_spans: dict[str, list[float]] = {}
        self.service_queries: list[str] = []
        self.seq = 0
        self.router_bytes = 1000
        self.table = collect.load_placement(env.placement_table)
        self.sync_table = collect.load_placement(env.sync_table)
        self.emit_sync = True
        self.stray_sync = False
        self.sync_pause: tuple[float, float] | None = None
        self.sync_seq = 0
        self.results = {}
        self.fail_on: dict[str, Result] = {}
        self.labels_missing: set[str] = set()
        self.labels_stale = False
        self.old_labels: set[str] = set()
        self.router_unreadable = False
        self.chrony_unreadable = False
        self.monitoring_ip = env.host_of("monitoring")
        self.monitoring_tracking: str | None = None
        self.monitoring_system_s = 0.030
        self.source_offsets: dict[str, float] = {}
        self.client_system_s: dict[str, float] = {}
        self.client_reference: dict[str, str] = {}
        self.stats_offsets: dict[str, float] = {}
        self.no_sourcestats: set[str] = set()
        self.timex: dict[str, tuple[float, float]] = {}
        self.timex_unsynced: set[str] = set()
        self.timex_missing: set[str] = set()
        self.timex_queries: list[str] = []
        self.tracking_offsets: dict[str, float] = {}
        self.tracking_reference: dict[str, str] = {}
        self.tracking_empty: set[str] = set()
        self.tracking_missing: set[str] = set()
        self.tracking_reads: list[tuple[str, str, str]] = []
        self.stale_containers: set[tuple[str, str]] = set()
        self.extra_containers: set[tuple[str, str]] = set()
        self.no_last_sample = False
        self.running: dict[str, set[str]] = {vm: set(INFRA_BY_ROLE[env.role_of(vm)]) for vm in env.stack_vms()}
        self.leftover: set[tuple[str, str]] = set()
        self.infra_health: dict[tuple[str, str], str] = {}
        self.infra_stopped_by: list[str] = []
        self.outage_result = None
        self.router_clock_shift = 0.7
        self.interrupt_outage = False
        self.interrupt_on: str | None = None
        self.outage_down_ts = 0.0
        self.prometheus_down = False
        self.missing_series: set[tuple[str, str]] = set()
        self.forced_publisher: dict[str, str] = {}
        self.forced_enabled: dict[tuple[str, str], float] = {}
        self.no_sf_series = False
        self.forced_anomaly_mode: dict[str, str] = {}
        self.metric_values: dict[str, float] = {}
        self.missing_metrics: set[str] = set()
        self.emit_results = True
        self.commands_by_time: dict[float, float] | None = None
        self.retained = 3
        self.broker_queries: list[str] = []
        self.broker_metrics_missing: set[str] = set()
        self.broker_metrics_lag_s = 0.0
        self.applied_profile = "clear"
        self.tc_answer: Result | None = None

    def _publish_for_arch(self) -> str:
        return self.env.brokers["cloud" if self.config["arch"] == "cloud" else "fog"].host

    def _sync_tick(self) -> None:
        wanted = self.config.get("sync") and self.config["arch"] in ("edge", "fog") and self.emit_sync
        if not (wanted or self.stray_sync) or not self.fleet:
            return
        now = self.clock.now()
        if self.sync_pause and self.sync_pause[0] <= now <= self.sync_pause[1]:
            return
        cloud = self.brokers[self.env.brokers["cloud"].host]
        for edge in sorted(self.fleet):
            device = f"vs-{edge}-0000"
            self.sync_seq += 1
            msg_id = f"{self.config.get('run_id', 'x')}.{device}.{self.sync_seq}"
            body = {"kind": "event", "event": "result", "sync_id": f"result.{msg_id}", "msg_id": msg_id, "device_id": device,
                    "arch": self.config["arch"], "node": edge, "t_actuator": round(now, 3)}
            cloud.inject(f"sync/event/{device}", body)
            if self.sync_seq % 5 == 0:
                cloud.inject(f"sync/event/{device}", body)

    def tick(self) -> None:
        self._sync_tick()
        if not self.fleet or not self.emit_results:
            return
        run_id = self.config["run_id"]
        arch = self.config["arch"]
        now = self.clock.now()
        for edge in sorted(self.fleet):
            device = f"vs-{edge}-0000"
            msg_id = f"{run_id}.{device}.{self.seq}"
            self.seq += 1
            result = {
                "msg_id": msg_id,
                "arch": arch,
                "profile": self.config["profile"],
                "devices": self.config["devices"],
                "t_sensor": round(now - 0.2, 3),
                "t_decision": round(now - 0.1, 3),
                "t_actuator": round(now, 3),
            }
            primary = self.brokers[self._publish_for_arch()]
            primary.inject(f"agri/results/{arch}", result)
            primary.inject(f"agri/results/{arch}", result)
            primary.inject(
                f"agri/anomaly/{device}",
                {"device_id": device, "arch": arch, "ts": round(now, 3), "score": 0.1, "is_anomaly": False, "msg_id": msg_id},
            )
            primary.inject(
                f"agri/sensors/{device}",
                {
                    "device_id": device,
                    "arch": arch,
                    "ts": round(now, 3),
                    "soil_moisture": 40.0,
                    "temp_c": 20.0,
                    "humidity": 50.0,
                    "source": "virtual",
                    "msg_id": msg_id,
                },
            )

    def texts(self) -> list[str]:
        return [command.shell() for command in self.log]

    def _answer(self, command) -> Result:
        text = command.shell()
        for fragment, result in self.fail_on.items():
            if fragment in text:
                return result
        argv = command.argv
        if "wan-profile.sh" in text and "--status" in argv:
            return self.tc_answer or Result(0, netem_status(self.applied_profile))
        if "wan-profile.sh" in text:
            self.applied_profile = argv[1]
            return Result(0)
        if "switch-placement.sh" in argv:
            self._switch(argv, command.vm)
            return Result(0)
        if "compose.sh" in argv and "vsensors" in argv:
            if "up" in argv:
                self.fleet.add(command.vm)
                self.fleet_spans[command.vm] = [self.clock.now(), float("inf")]
                self.running.setdefault(command.vm, set()).add("vsensors")
                self.tick()
            else:
                self.fleet.discard(command.vm)
                if command.vm in self.fleet_spans:
                    self.fleet_spans[command.vm][1] = self.clock.now()
                self._remove(command.vm, {"vsensors"})
            return Result(0)
        if "stop-services.sh" in argv:
            self._remove(command.vm, self.running.get(command.vm, set()) - INFRA_SERVICES)
            return Result(0)
        if "compose.sh" in argv:
            if "stop" in argv and "AGRI_ALL_PROFILES=1" in text:
                self._remove(command.vm, set(self.running.get(command.vm, set())))
            return Result(0)
        if argv[:2] == ("test", "-e"):
            return Result(0 if command.vm in self.old_labels else 1)
        if argv[0] == "sh" and collect.TRACKING_LOG in argv[2]:
            return self._tracking(command.vm, argv[-2], argv[-1])
        if argv[0] == "cat":
            return self._labels(command.vm)
        if argv[0] == "chronyc":
            return Result(1) if self.chrony_unreadable else Result(0, self._chrony(command.vm))
        if "traffic-counters.sh" in text:
            return self._counters()
        if argv[0] == "git":
            return Result(0, "0123456789012345678901234567890123456789 2026-11-01T00:00:00+00:00\n")
        if argv[0] == "sha256sum":
            return Result(0, "abc  /opt/agri-router/outage.sh\n")
        if argv[0] == "docker" and "-a" in argv:
            return Result(0, self._infra_status(command.vm))
        if argv[0] == "docker":
            role = self.env.role_of(command.vm)
            lines = [f"agri-{role}-{service}-1 {IMAGES.get(service, f'agri-iot/{service}:0.1.0')}\n" for service in sorted(self.running.get(command.vm, set()))]
            return Result(0, "".join(lines))
        if argv[0] == "pkill":
            return Result(0)
        raise AssertionError(f"unexpected command: {text}")

    def _remove(self, vm: str, services: set[str]) -> None:
        kept = {service for service in services if (vm, service) in self.leftover}
        self.running[vm] = (self.running.get(vm, set()) - services) | kept

    def infra_of(self, vm: str) -> set[str]:
        return set(INFRA_BY_ROLE[self.env.role_of(vm)])

    def _infra_status(self, vm: str) -> str:
        role = self.env.role_of(vm)
        lines = []
        for service in sorted(self.infra_of(vm)):
            name = f"agri-{role}-{service}-1"
            if service in self.running.get(vm, set()):
                health = self.infra_health.get((vm, service), "healthy" if service in INFRA_HEALTHCHECKED else None)
                suffix = f" ({health})" if health else ""
                lines.append(f"{name}\trunning\tUp 5 minutes{suffix}\n")
            else:
                lines.append(f"{name}\texited\tExited (2) 1 minute ago\n")
        return "".join(lines)

    def _switch(self, argv, vm: str) -> None:
        arguments = list(argv)
        arch = arguments[2]
        role = self.env.role_of(vm)
        if "--reset-state" in arguments:
            self._remove(vm, self.running.get(vm, set()) - INFRA_SERVICES)
            self.config = {"arch": arch}
            return
        settings = dict(arguments[index + 1].split("=", 1) for index, value in enumerate(arguments) if value == "--set")
        sync = settings.get("UPSTREAM_SYNC") == "on"
        wanted = set(self.table[(arch, role)]) - {"vsensors", "mosquitto"}
        if sync:
            wanted |= set(self.sync_table.get((arch, role), []))
        self._remove(vm, self.running.get(vm, set()) - wanted - INFRA_SERVICES)
        self.running[vm] = self.running.get(vm, set()) | wanted
        if "--no-infra" not in arguments:
            self.running[vm] |= self.infra_of(vm)
        self.config.update(
            arch=arch,
            profile=arguments[arguments.index("--net-profile") + 1],
            publisher=arguments[arguments.index("--gateway-publisher") + 1],
            store_forward=arguments[arguments.index("--store-and-forward") + 1],
            run_id=settings["RUN_ID"],
            devices=int(settings["EXPERIMENT_DEVICES"]),
            sync=sync,
            upstream_sync=settings.get("UPSTREAM_SYNC"),
            anomaly_mode=settings.get("ANOMALY_MODE", "thread"),
        )

    def _chrony(self, vm: str) -> str:
        if vm == "monitoring":
            return self.monitoring_tracking or LOCAL_TRACKING.format(system=self.monitoring_system_s)
        reference = self.client_reference.get(vm, self.monitoring_ip)
        tracking = CLIENT_TRACKING.format(reference=reference, system=self.client_system_s.get(vm, 0.0002))
        state = "*" if reference == self.monitoring_ip else "-"
        source = SOURCE_LINE.format(state=state, address=self.monitoring_ip, offset=self.source_offsets.get(vm, 0.00015))
        if vm in self.no_sourcestats:
            return tracking + source
        stats = SOURCESTATS_LINE.format(address=self.monitoring_ip, offset=self.stats_offsets.get(vm, 0.00012), std_dev=0.000032)
        return tracking + source + stats

    def _tracking(self, vm: str, since: str, until: str) -> Result:
        self.tracking_reads.append((vm, since, until))
        if vm in self.tracking_missing:
            return Result(0, collect.TRACKING_MISSING + "\n")
        if vm in self.tracking_empty:
            return Result(0, TRACKING_BANNER)
        first, last = (datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() for text in (since, until))
        reference = self.tracking_reference.get(vm, self.monitoring_ip)
        rows = [TRACKING_BANNER]
        moment, index = first + 1, 0
        while moment < last:
            offset = self.tracking_offsets.get(vm, 0.000041) if index == 0 else 0.000012 * (-1) ** index
            stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(moment))
            rows.append(TRACKING_ROW.format(stamp=stamp, reference=reference, offset=offset, sd=0.0000294 if index else 0.0000351))
            moment, index = moment + 16, index + 1
        return Result(0, "".join(rows))

    def _labels(self, vm: str) -> Result:
        if vm in self.labels_missing:
            return Result(1, "", "cat: no such file")
        run_id = "older-run" if self.labels_stale else self.config.get("run_id", "x")
        ts = self.clock.now() - 5
        return Result(0, LABEL_HEADER + f"{run_id},vs-{vm}-0000,{ts:.3f},3,spike,soil_moisture,1\n")

    def _counters(self) -> Result:
        if self.router_unreadable:
            return Result(1, "", "cannot read table")
        self.router_bytes += 500
        value = self.router_bytes
        return Result(
            0,
            f'agri_wan_tx_bytes_total{{iface="wan-a"}} {value}\nagri_wan_tx_bytes_total{{iface="wan-b"}} {value * 2}\n'
            f'agri_wan_rx_bytes_total{{iface="wan-a"}} {value * 3}\nagri_wan_rx_bytes_total{{iface="wan-b"}} {value * 4}\n',
        )

    def run(self, command) -> Result:
        self.log.append(command)
        if self.interrupt_on and self.interrupt_on in command.shell():
            self.interrupt_on = None
            raise KeyboardInterrupt
        infra_before = {vm: self.infra_of(vm) <= self.running.get(vm, set()) for vm in self.env.stack_vms()}
        result = self._answer(command)
        for vm in self.env.stack_vms():
            if infra_before[vm] and not self.infra_of(vm) <= self.running.get(vm, set()):
                self.infra_stopped_by.append(command.shell())
        if command.check and result.rc != 0:
            raise CommandError(command, result)
        return result

    def start(self, command) -> OutageHandle:
        self.log.append(command)
        return OutageHandle(self, int(command.argv[1]))

    def services(self):
        extra = self.sync_table if self.config.get("sync") else None
        return collect.expected_services(self.config["arch"], self.env.edges, self.table, extra)

    def http_get(self, url: str) -> str:
        if self.prometheus_down:
            raise OSError("connection refused")
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query)["query"][0]
        if parsed.path.endswith("query_range"):
            start = float(urllib.parse.parse_qs(parsed.query)["start"][0])
            series = self._range(query, start)
            return json.dumps({"status": "success", "data": {"resultType": "matrix", "result": series}})
        at = float(urllib.parse.parse_qs(parsed.query)["time"][0])
        return json.dumps({"status": "success", "data": {"resultType": "vector", "result": self._instant(query, at)}})

    def _range(self, query: str, start: float) -> list[dict]:
        if query.startswith("max by (vm, name) (timestamp(container_cpu_usage_seconds_total"):
            series = []
            if self.no_last_sample:
                return series
            for vm, service in [*self.services(), *self.stale_containers, *self.extra_containers, *((vm, "cadvisor") for vm in self.env.stack_vms())]:
                stale = (vm, service) in self.stale_containers
                values = [[start, str(start - 120)], [start + 10, str(start - 120)]] if stale else [[start, str(start)], [start + 10, str(start + 10)]]
                series.append({"metric": {"vm": vm, "name": f"agri-{self.env.role_of(vm)}-{service}-1"}, "values": values})
            for vm in ("fog", "cloud"):
                series.append({"metric": {"vm": vm, "name": f"agri-{vm}-mosquitto-exporter-1"}, "values": [[start, str(start)]]})
            return series
        if "container_" in query:
            value = "0.25" if "cpu" in query else "1048576"
            series = []
            for vm, service in [*self.services(), *self.stale_containers, *self.extra_containers]:
                if (vm, service) not in self.missing_series:
                    name = f"agri-{self.env.role_of(vm)}-{service}-1"
                    series.append({"metric": {"vm": vm, "name": name}, "values": [[start, value], [start + 10, value]]})
            for vm in self.env.stack_vms():
                name = f"agri-{self.env.role_of(vm)}-cadvisor-1"
                series.append({"metric": {"vm": vm, "name": name}, "values": [[start, "0.01"]]})
            for vm in ("fog", "cloud"):
                series.append({"metric": {"vm": vm, "name": f"agri-{vm}-mosquitto-exporter-1"}, "values": [[start, "0.02"]]})
            return series
        return [{"metric": {"vm": vm}, "values": [[start, "12.5"]]} for vm in self.env.stack_vms()]

    def broker_gauges(self, name: str) -> dict[str, float]:
        broker = self.brokers[self.env.brokers[name].host]
        offline = [client for client in broker.sessions.values() if not client.connected and not client.clean_session]
        queued = sum(len(client.offline) for client in broker.sessions.values())
        return {"broker_store_messages_count": float(queued + self.retained), "broker_retained_messages_count": float(self.retained), "broker_clients_disconnected": float(len(offline))}

    def _broker_metrics(self, query: str, at: float) -> list[dict]:
        self.broker_queries.append(query)
        stamp = query.startswith("timestamp(")
        name = query.removeprefix("timestamp(").split("{", 1)[0]
        rows = []
        for vm in ("fog", "cloud"):
            if vm in self.broker_metrics_missing:
                continue
            value = at - self.broker_metrics_lag_s if stamp else self.broker_gauges(vm)[name]
            rows.append({"metric": {"job": "mosquitto-exporter", "vm": vm, "role": vm}, "value": [at, str(value)]})
        return rows

    def _timex(self, query: str, at: float) -> list[dict]:
        self.timex_queries.append(query)
        rows = []
        for vm in self.env.clock_vms():
            if vm in self.timex_missing:
                continue
            low, high = self.timex.get(vm, (-0.00002, 0.00003))
            if "node_timex_sync_status" in query:
                value = 0.0 if vm in self.timex_unsynced else 1.0
            elif "estimated_error" in query:
                value = 0.0004
            else:
                value = low if "min_over_time" in query else high
            rows.append({"metric": {"vm": vm}, "value": [at, str(value)]})
        return rows

    def _instant(self, query: str, at: float) -> list[dict]:
        if "node_timex" in query:
            return self._timex(query, at)
        if "broker_" in query:
            return self._broker_metrics(query, at)
        if query.startswith("sum("):
            return self._live_instant(query, at)
        lookback = 0.0
        wrapped = LAST_OVER_TIME.fullmatch(query)
        if wrapped:
            query, lookback = wrapped.group("selector"), float(wrapped.group("seconds"))
        name = query.split("{", 1)[0]
        if name in prom.SERVICE_METRICS:
            self.service_queries.append(f"{name} {lookback:g}")
        rows = []
        for vm, service in self.services():
            if service not in ("gateway", "decision", "vsensors"):
                continue
            base = {"job": service, "vm": vm, "instance": f"{vm}:1"}
            if name == "gw_info" and service == "gateway" and not self.no_sf_series:
                publisher = self.forced_publisher.get(vm, self.config["publisher"])
                rows.append({"metric": {**base, "placement": self.config["arch"], "publisher": publisher}, "value": [at, "1"]})
            elif name == "decision_info" and service == "decision" and not self.no_sf_series:
                rows.append({"metric": {**base, "placement": self.config["arch"], "store_and_forward": self.config["store_forward"]}, "value": [at, "1"]})
            elif name == "decision_anomaly_mode" and service == "decision" and not self.no_sf_series:
                mode = self.forced_anomaly_mode.get(vm, self.config.get("anomaly_mode", "thread"))
                if mode != "thread":
                    rows.append({"metric": {**base, "mode": mode}, "value": [at, "1"]})
            elif name == "sync_info" and service != "vsensors" and self.config.get("sync") and self.config["arch"] in ("edge", "fog"):
                role = "producer" if service == "decision" else "forwarder"
                if service == "gateway" and vm != "fog":
                    continue
                summary = "60" if role == "producer" else "-"
                rows.append({"metric": {**base, "role": role, "upstream_sync": "on", "summary_s": summary}, "value": [at, "1"]})
            elif name == "sf_store_enabled" and service != "vsensors" and not self.no_sf_series:
                wanted = 1.0 if self.config["store_forward"] == "on" else 0.0
                rows.append({"metric": base, "value": [at, str(self.forced_enabled.get((vm, service), wanted))]})
            elif name in prom.SERVICE_METRICS and name not in self.missing_metrics and _metric_job(name, service):
                if service == "vsensors" and not self._fleet_scraped(vm, at - lookback, at):
                    continue
                value = self.metric_values.get(name, 0.0)
                if service == "vsensors" and name == "vs_messages_published_total" and name not in self.metric_values:
                    start, stop = self.fleet_spans[vm]
                    value = float(round(min(at, stop) - start))
                rows.append({"metric": base, "value": [at, str(value)]})
        return rows

    def _fleet_scraped(self, vm: str, since: float, at: float) -> bool:
        span = self.fleet_spans.get(vm)
        return span is not None and span[0] <= at and span[1] >= since


    def _live_value(self, query: str, at: float):
        if "decision_commands_total" in query:
            if self.commands_by_time is None:
                return 100.0 + (at - 1_790_000_000.0) / 10.0
            return self.commands_by_time.get(at)
        if "sf_queue_length" in query:
            return 7.0
        return 0.25

    def _live_instant(self, query: str, at: float) -> list[dict]:
        value = self._live_value(query, at)
        return [] if value is None else [{"metric": {}, "value": [at, str(value)]}]


def _metric_job(metric: str, service: str) -> bool:
    if metric.startswith("sf_"):
        return service in ("gateway", "decision")
    return {"decision": "decision_", "gateway": "gw_", "vsensors": "vs_"}[service] == metric[: len({"decision": "decision_", "gateway": "gw_", "vsensors": "vs_"}[service])]


def one_run_matrix(**factors) -> object:
    chosen = {"arch": ["fog"], "profile": ["good"], "devices": [10], "interval_s": [5]}
    chosen.update(factors)
    return build_matrix(
        {
            "name": "unit",
            "seed": 7,
            "defaults": {
                "anomaly_rate": 0.02,
                "timing": {"warmup_s": 30, "measure_s": 120, "outage_at_s": 30, "recovery_s": 60, "drain_s": 10, "cooldown_s": 5, "overhead_s": 10},
            },
            "experiments": [{"name": "unit", "factors": chosen}],
        }
    )


class Rig:
    def __init__(self, tmp_path: Path, edges: int = 2, **env_values):
        self.tmp_path = tmp_path
        self.env = build_env({**base_env_data(tmp_path, edges), **env_values})
        self.brokers = {broker.host: FakeBroker(name) for name, broker in self.env.brokers.items()}
        self.testbed = Testbed(self.env, self.brokers)
        self.unreachable: set[str] = set()
        self.output: list[str] = []
        self.phases: list[tuple[str, str]] = []
        self.connections: list[tuple[str, str, str, bool]] = []
        self.running_at_measure: dict[str, dict[str, set[str]]] = {}
        self.campaign_dir = tmp_path / "campaign"
        self.panel_answers: list = []
        self.panel_calls: list[str] = []
        self.publisher = StatePublisher(self.env.state_path(), self.env.textfile_dir, self.testbed.clock.now, self.output.append)

    def panel_get(self, url: str) -> str:
        self.panel_calls.append(url)
        answer = self.panel_answers.pop(0) if len(self.panel_answers) > 1 else self.panel_answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, str) else json.dumps(answer)

    def on_phase(self, run_id: str, phase: str, moment: float) -> None:
        self.phases.append((run_id, phase))
        if phase == "measure":
            self.running_at_measure[run_id] = {vm: set(services) for vm, services in self.testbed.running.items()}

    def client_factory(self, settings):
        connected = settings.host not in self.unreachable
        self.connections.append((self.phases[-1][1] if self.phases else "", settings.host, settings.client_id, settings.clean_session))
        return self.brokers[settings.host].client(settings.client_id, settings.clean_session, connected=connected)

    def orchestrator(self, matrix, state=None) -> Orchestrator:
        capture = BrokerCapture(self.env, client_factory=self.client_factory, clock=self.testbed.clock.now, connect_wait_s=0, log=self.output.append)
        prometheus = prom.Prometheus(self.env.prometheus_url, get=self.testbed.http_get, attempts=1)
        return Orchestrator(
            self.env,
            matrix,
            self.testbed,
            capture,
            prometheus,
            campaign_dir=self.campaign_dir,
            state=state,
            clock=self.testbed.clock,
            out=self.output.append,
            on_phase=self.on_phase,
            publisher=self.publisher,
            panel_get=self.panel_get,
            live_interval_s=3600.0,
        )

    def run_single(self, matrix) -> tuple[str, Path, dict]:
        condition = matrix.conditions[0]
        status = self.orchestrator(matrix).run_one(condition, 1)
        run_dir = self.campaign_dir / condition.run_id
        return status, run_dir, json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))


@pytest.fixture
def rig(tmp_path) -> Rig:
    return Rig(tmp_path)
