from __future__ import annotations

import json
import math
import re
import urllib.parse
import urllib.request
from typing import Any, Callable, Iterable, Mapping

RATE_WINDOW = "60s"
CPU_RATE = 'rate(container_cpu_usage_seconds_total{job="cadvisor",name=~"agri-.+"}[' + RATE_WINDOW + "])"
MEMORY = 'container_memory_working_set_bytes{job="cadvisor",name=~"agri-.+"}'
LAST_SAMPLE = 'max by (vm, name) (timestamp(container_cpu_usage_seconds_total{job="cadvisor",name=~"agri-.+"}))'
NODE_SELECTOR = '{job="node",vm!="hub"}'
TIMEX_QUERIES = {
    "max_offset_s": "max by (vm) (max_over_time(node_timex_offset_seconds" + NODE_SELECTOR + "[{seconds}s]))",
    "min_offset_s": "min by (vm) (min_over_time(node_timex_offset_seconds" + NODE_SELECTOR + "[{seconds}s]))",
    "min_sync_status": "min by (vm) (min_over_time(node_timex_sync_status" + NODE_SELECTOR + "[{seconds}s]))",
    "max_estimated_error_s": "max by (vm) (max_over_time(node_timex_estimated_error_seconds" + NODE_SELECTOR + "[{seconds}s]))",
}
CONTAINER_QUERIES = {
    "cpu_cores": f"sum by (vm, name) ({CPU_RATE})",
    "memory_bytes": f"sum by (vm, name) ({MEMORY})",
}
NET_DEVICES = 'device!~"lo|docker.*|veth.*|br-.*"'
VM_QUERIES = {
    "vm_cpu_pct": f'100 * (1 - avg by (vm) (rate(node_cpu_seconds_total{{job="node",vm!="hub",mode="idle"}}[{RATE_WINDOW}])))',
    "vm_memory_used_bytes": 'sum by (vm) (node_memory_MemTotal_bytes{job="node",vm!="hub"} - node_memory_MemAvailable_bytes{job="node",vm!="hub"})',
    "vm_net_rx_bytes_per_s": f'sum by (vm) (rate(node_network_receive_bytes_total{{job="node",vm!="hub",{NET_DEVICES}}}[{RATE_WINDOW}]))',
    "vm_net_tx_bytes_per_s": f'sum by (vm) (rate(node_network_transmit_bytes_total{{job="node",vm!="hub",{NET_DEVICES}}}[{RATE_WINDOW}]))',
}
SERVICE_JOBS = "decision|gateway|vsensors"
LAST_SAMPLE_PAD_S = 60
SERVICE_METRICS = (
    "decision_anomaly_dropped_total",
    "decision_ack_timeouts_total",
    "decision_messages_total",
    "decision_commands_total",
    "decision_results_total",
    "decision_outputs_total",
    "decision_anomalies_total",
    "decision_inference_seconds_sum",
    "decision_inference_seconds_count",
    "gw_received_messages_total",
    "gw_routed_messages_total",
    "gw_invalid_messages_total",
    "sf_queue_length",
    "sf_lost_messages_total",
    "sf_dropped_messages_total",
    "sf_drain_seconds",
    "sf_drains_total",
    "vs_messages_published_total",
    "vs_publish_errors_total",
    "vs_skipped_ticks_total",
    "sync_produced_messages_total",
    "sync_handoff_messages_total",
    "sync_received_messages_total",
    "sync_forwarded_messages_total",
    "sync_deduplicated_messages_total",
    "sync_queue_length",
    "sync_lost_messages_total",
    "sync_dropped_messages_total",
    "sync_drained_messages_total",
    "sync_drain_seconds",
    "sync_drains_total",
)
REQUIRED_METRICS = {
    "decision": (
        "decision_anomaly_dropped_total",
        "decision_ack_timeouts_total",
        "sf_lost_messages_total",
        "sf_dropped_messages_total",
        "sf_drain_seconds",
    ),
    "gateway": ("sf_lost_messages_total", "sf_dropped_messages_total", "sf_drain_seconds"),
    "vsensors": ("vs_messages_published_total",),
}
COUNTER_TOTALS = (
    "decision_anomaly_dropped_total",
    "decision_ack_timeouts_total",
    "sf_lost_messages_total",
    "sf_dropped_messages_total",
    "vs_messages_published_total",
)
CONTAINER_NAME = re.compile(r"agri-(edge|fog|cloud)-([a-z0-9-]+?)-[0-9]+")
OVERHEAD_SERVICES = {"cadvisor": "cadvisor", "mosquitto-exporter": "mosquitto_exporter"}
LABEL_IGNORED = {"__name__", "instance", "job", "role", "vm"}


def http_get(url: str, timeout: float = 15.0) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def quick_http_get(url: str) -> str:
    return http_get(url, timeout=3.0)


class Prometheus:
    def __init__(self, url: str, get: Callable[[str], str] = http_get, attempts: int = 2):
        self.url = url.rstrip("/")
        self.get = get
        self.attempts = attempts
        self.failures: list[str] = []

    def reset(self) -> None:
        self.failures = []

    def _call(self, path: str, parameters: Mapping[str, str]) -> dict[str, Any] | None:
        url = f"{self.url}{path}?{urllib.parse.urlencode(parameters)}"
        reason = ""
        for _ in range(self.attempts):
            try:
                data = json.loads(self.get(url))
            except (OSError, ValueError) as error:
                reason = f"{type(error).__name__}: {error}"
                continue
            if isinstance(data, dict) and data.get("status") == "success":
                return data.get("data") or {}
            reason = f"status {data.get('status') if isinstance(data, dict) else 'not an object'}"
        if len(self.failures) < 5:
            self.failures.append(f"{parameters.get('query', path)[:80]}: {reason}")
        return None

    def query_range(self, query: str, start: float, end: float, step: float) -> list[tuple[dict[str, str], list[tuple[float, float]]]]:
        data = self._call(
            "/api/v1/query_range",
            {"query": query, "start": f"{start:.3f}", "end": f"{end:.3f}", "step": f"{step:g}"},
        )
        series = []
        for entry in (data or {}).get("result", []):
            series.append((entry.get("metric", {}), [(float(ts), float(value)) for ts, value in entry.get("values", [])]))
        return series

    def query(self, query: str, at: float) -> list[tuple[dict[str, str], float]]:
        data = self._call("/api/v1/query", {"query": query, "time": f"{at:.3f}"})
        return [(entry.get("metric", {}), float(entry["value"][1])) for entry in (data or {}).get("result", []) if "value" in entry]


def split_container(name: str) -> str | None:
    match = CONTAINER_NAME.fullmatch(name)
    return match.group(2) if match else None


def collect_resources(
    prometheus: Prometheus, run_id: str, start: float, end: float, step: float
) -> tuple[list[dict[str, Any]], dict[str, set[tuple[str, str]]], set[tuple[str, str]] | None]:
    rows: list[dict[str, Any]] = []
    seen: dict[str, set[tuple[str, str]]] = {kind: set() for kind in CONTAINER_QUERIES}
    for kind, query in CONTAINER_QUERIES.items():
        for labels, values in prometheus.query_range(query, start, end, step):
            service = split_container(str(labels.get("name", "")))
            if service is None or not values:
                continue
            vm = str(labels.get("vm", ""))
            overhead = OVERHEAD_SERVICES.get(service)
            if overhead:
                series = f"overhead_{overhead}_{kind}"
            else:
                series = f"container_{kind}"
                seen[kind].add((vm, service))
            rows.extend({"run_id": run_id, "series": series, "vm": vm, "service": service, "ts": ts, "value": value} for ts, value in values)
    for series, query in VM_QUERIES.items():
        for labels, values in prometheus.query_range(query, start, end, step):
            vm = str(labels.get("vm", ""))
            rows.extend({"run_id": run_id, "series": series, "vm": vm, "service": "", "ts": ts, "value": value} for ts, value in values)
    return rows, seen, running_in_window(prometheus, start, end, step)


def running_in_window(prometheus: Prometheus, start: float, end: float, step: float) -> set[tuple[str, str]] | None:
    series = prometheus.query_range(LAST_SAMPLE, start, end, step)
    if not series:
        return None
    running = set()
    for labels, values in series:
        service = split_container(str(labels.get("name", "")))
        if service is not None and any(value >= start for _, value in values):
            running.add((str(labels.get("vm", "")), service))
    return running


def clock_window(prometheus: Prometheus, start: float, end: float) -> dict[str, dict[str, float]]:
    seconds = max(1, math.ceil(end - start))
    values: dict[str, dict[str, float]] = {}
    for key, template in TIMEX_QUERIES.items():
        for labels, value in prometheus.query(template.replace("{seconds}", str(seconds)), end):
            vm = labels.get("vm")
            if vm:
                values.setdefault(str(vm), {})[key] = value
    return values


def service_metric_query(metric: str, at: float, last_sample_since: float | None = None) -> str:
    selector = f'{metric}{{job=~"{SERVICE_JOBS}",vm!="hub"}}'
    if last_sample_since is None:
        return selector
    seconds = max(0, math.ceil(at - last_sample_since)) + LAST_SAMPLE_PAD_S
    return f"last_over_time({selector}[{seconds}s])"


def collect_service_metrics(
    prometheus: Prometheus,
    run_id: str,
    moments: Mapping[str, float],
    last_sample_since: Mapping[str, float] | None = None,
) -> list[dict[str, Any]]:
    rows = []
    since = last_sample_since or {}
    for phase, at in moments.items():
        for metric in SERVICE_METRICS:
            for labels, value in prometheus.query(service_metric_query(metric, at, since.get(phase)), at):
                extra = ",".join(f"{key}={labels[key]}" for key in sorted(labels) if key not in LABEL_IGNORED)
                rows.append(
                    {
                        "run_id": run_id,
                        "phase": phase,
                        "ts": at,
                        "job": labels.get("job", ""),
                        "vm": labels.get("vm", ""),
                        "metric": metric,
                        "labels": extra,
                        "value": value,
                    }
                )
    return rows


def missing_service_metrics(rows: Iterable[Mapping[str, Any]], services: Iterable[tuple[str, str]]) -> list[str]:
    present = {(row["job"], row["vm"], row["metric"]) for row in rows if row["phase"] == "final"}
    missing = []
    for vm, service in services:
        for metric in REQUIRED_METRICS.get(service, ()):
            if (service, vm, metric) not in present:
                missing.append(f"{vm}/{service}/{metric}")
    return missing


def counter_totals(rows: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    totals: dict[str, float] = {name: 0.0 for name in COUNTER_TOTALS}
    for row in rows:
        if row["phase"] == "final" and row["metric"] in totals:
            totals[row["metric"]] += float(row["value"])
    return totals


def _info_values(series: Iterable[tuple[dict[str, str], float]], vm: str, label: str) -> list[str]:
    return sorted({labels.get(label, "") for labels, value in series if labels.get("vm") == vm and value == 1})


def check_store_forward(prometheus: Prometheus, at: float, arch: str, services: Iterable[tuple[str, str]], store_forward: bool) -> dict[str, Any]:
    gateway_info = prometheus.query('gw_info{job="gateway"}', at)
    decision_info = prometheus.query('decision_info{job="decision"}', at)
    enabled = prometheus.query('sf_store_enabled{job=~"gateway|decision"}', at)
    wanted_enabled = 1.0 if store_forward else 0.0
    entries = []
    for vm, service in services:
        if service == "gateway":
            info_series, info_label, wanted_info = gateway_info, "publisher", "sf_queue" if store_forward else "direct"
        elif service == "decision":
            info_series, info_label, wanted_info = decision_info, "store_and_forward", "on" if store_forward else "off"
        else:
            continue
        observed_info = _info_values(info_series, vm, info_label)
        observed_placement = _info_values(info_series, vm, "placement")
        observed_enabled = sorted({value for labels, value in enabled if labels.get("vm") == vm and labels.get("job") == service})
        verifiable = bool(observed_info) and bool(observed_enabled)
        matches = observed_info == [wanted_info] and observed_enabled == [wanted_enabled] and observed_placement == [arch]
        entries.append(
            {
                "vm": vm,
                "service": service,
                "observed_info": observed_info,
                "observed_placement": observed_placement,
                "observed_store_enabled": observed_enabled,
                "expected_info": wanted_info,
                "expected_store_enabled": wanted_enabled,
                "verifiable": verifiable,
                "ok": verifiable and matches,
            }
        )
    verified = bool(entries) and all(entry["verifiable"] for entry in entries)
    mismatches = [entry for entry in entries if entry["verifiable"] and not entry["ok"]]
    problems = [
        f"{entry['vm']}/{entry['service']}: observed {entry['observed_info']} {entry['observed_store_enabled']} "
        f"placement {entry['observed_placement']}, expected {entry['expected_info']} {wanted_enabled:g} {arch}"
        for entry in mismatches
    ]
    problems += [f"{entry['vm']}/{entry['service']}: no metric series" for entry in entries if not entry["verifiable"]]
    return {
        "expected": "on" if store_forward else "off",
        "checked_at": at,
        "verified": verified,
        "ok": verified and not mismatches,
        "mismatch": bool(mismatches),
        "services": entries,
        "problems": problems,
    }


SYNC_FORWARDER_VM = "fog"


def anomaly_mode_settings(prometheus: Prometheus, at: float, services: Iterable[tuple[str, str]]) -> list[dict[str, Any]]:
    modes = prometheus.query('decision_anomaly_mode{job="decision"}', at)
    present = {str(labels.get("vm", "")) for labels, value in prometheus.query('decision_info{job="decision"}', at) if value == 1}
    entries = []
    for vm, service in services:
        if service != "decision":
            continue
        found = [str(labels.get("mode", "")) for labels, value in modes if labels.get("vm") == vm and value == 1]
        verifiable = bool(found) or vm in present
        entries.append({"vm": vm, "service": service, "verifiable": verifiable, "anomaly_mode": found[0] if found else ("thread" if verifiable else None)})
    return entries


def sync_settings(prometheus: Prometheus, at: float, services: Iterable[tuple[str, str]]) -> list[dict[str, Any]]:
    info = prometheus.query('sync_info{job=~"gateway|decision"}', at)
    present = {
        (str(labels.get("vm", "")), service)
        for service, query in (("gateway", 'gw_info{job="gateway"}'), ("decision", 'decision_info{job="decision"}'))
        for labels, value in prometheus.query(query, at)
        if value == 1
    }
    entries = []
    for vm, service in services:
        if service not in ("gateway", "decision"):
            continue
        found = [labels for labels, value in info if labels.get("vm") == vm and labels.get("job") == service and value == 1]
        participant = service == "decision" or vm == SYNC_FORWARDER_VM
        entry: dict[str, Any] = {"vm": vm, "service": service, "participant": participant, "verifiable": bool(found) or (vm, service) in present}
        if found:
            labels = found[0]
            entry.update(role=labels.get("role", ""), upstream_sync=labels.get("upstream_sync", ""), summary_s=labels.get("summary_s", ""))
        else:
            entry.update(role="", upstream_sync="off" if entry["verifiable"] else None, summary_s=None)
        entries.append(entry)
    return entries
