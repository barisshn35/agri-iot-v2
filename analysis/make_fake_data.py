from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

ARCHS = ("edge", "fog", "cloud")
PROFILES = ("good", "rural", "poor")
EDGES = ("edge1", "edge2")
BASE_TIME = 1_790_000_000.0
RUN_SPACING_S = 2000.0
MATRIX = "fake"
SCORED_DEVICES = 10
NETWORK_RTT_MS = {"good": 20.0, "rural": 120.0, "poor": 300.0}
PLACEMENT = {
    "edge": {"edge": ("vsensors", "gateway", "decision"), "fog": ("mosquitto",), "cloud": ("mosquitto",)},
    "fog": {"edge": ("vsensors",), "fog": ("mosquitto", "gateway", "decision"), "cloud": ("mosquitto",)},
    "cloud": {"edge": ("vsensors",), "fog": ("mosquitto", "gateway"), "cloud": ("mosquitto", "decision")},
}
SERVICE_CPU = {"vsensors": 0.02, "gateway": 0.03, "decision": 0.08, "mosquitto": 0.04}
SERVICE_MEMORY = {"vsensors": 60e6, "gateway": 55e6, "decision": 180e6, "mosquitto": 12e6}
RESULT_COLUMNS = ["run_id", "msg_id", "arch", "profile", "devices", "t_sensor", "t_decision", "t_actuator", "latency_ms", "decision_ms", "broker", "rx_ts"]
ANOMALY_COLUMNS = ["run_id", "msg_id", "device_id", "ts", "score", "is_anomaly", "broker", "rx_ts"]
READING_COLUMNS = ["run_id", "msg_id", "device_id", "ts", "broker", "rx_ts"]
OUTAGE_COLUMNS = ["run_id", "requested_s", "mode", "down_ts", "up_ts", "duration_s", "exit_code"]
LABEL_COLUMNS = ["run_id", "device_id", "ts", "seq", "kind", "field", "episode"]
ROUTER_COLUMNS = ["run_id", "phase", "ts", "iface", "tx_bytes", "rx_bytes"]
RESOURCE_COLUMNS = ["run_id", "series", "vm", "service", "ts", "value"]
SERVICE_METRIC_COLUMNS = ["run_id", "phase", "ts", "job", "vm", "metric", "labels", "value"]
INDEX_COLUMNS = ["run_id", "experiment", "rep", "seed", "arch", "profile", "devices", "interval_s", "outage_s", "store_forward", "status", "window_start", "window_end", "results", "gaps", "warnings"]
FIELD_READING_COLUMNS = ["run_id", "msg_id", "device_id", "ts", "soil_moisture", "soil_moisture_30", "soil_temp_c", "temp_c", "humidity", "pressure_hpa", "lux", "rain", "sensor_faults", "stimulus", "probe_moisture", "probe_raw", "probe_raw_30", "rx_ts"]
POWER_COLUMNS = ["run_id", "msg_id", "device_id", "ts", "arch", "tls", "current_ma", "voltage_v", "power_mw", "rx_ts"]
TRAFFIC_COLUMNS = ["run_id", "ts_start", "ts_end", "wan_tx_bytes", "wan_rx_bytes", "wan_messages", "mgmt_bytes", "wifi_tx_bytes", "wifi_rx_bytes"]
FAULT_COLUMNS = ["run_id", "fault", "target", "requested_s", "start_ts", "end_ts", "exit_code"]
ACTUATOR_COLUMNS = ["run_id", "msg_id", "device_id", "ts", "action", "reason", "rx_ts"]
EVENT_COLUMNS = ["run_id", "ts", "node", "event", "target"]
POISON_LATENCY_MS = 9_000_000.0
FIELD_INTERVALS = {"n1": 5.0, "n2": 10.0}
FIELD_VALUE_COLUMNS = ["soil_moisture", "soil_moisture_30", "soil_temp_c", "temp_c", "humidity", "pressure_hpa", "lux", "rain"]
FIELD_FAULT_EVERY = 60
FIELD_FAULT_FIELD = {"n1": "soil_moisture_30", "n2": "lux"}
F2_FAULTS = (("wan", 120.0, "hub"), ("wan", 600.0, "hub"), ("hub", 120.0, "hub"), ("node", 120.0, "n2"))


@dataclass
class Options:
    seed: int = 7
    scale: str = "tiny"
    invalid: int = 0
    incomplete: int = 0
    missing_containers: int = 0
    failed: int = 0
    interrupted: int = 0
    partial_labels: int = 0
    dropped_scoring: int = 0
    field_excluded: int = 0
    zero_episode_runs: int = 0
    defects: dict[str, str] = field(default_factory=dict)


def rng_for(seed: int, *key: Any) -> np.random.Generator:
    digest = hashlib.sha256(repr((seed, *[str(item) for item in key])).encode()).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "little"))


def write_csv(path: Path, columns: Sequence[str], rows: Iterable[Sequence[Any]]) -> int:
    count = 0
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(columns)
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def write_json(path: Path, data: Any) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(data, indent=1, sort_keys=True) + "\n")


def ms(value: float) -> float:
    return round(float(value), 3)


def latency_design(scale: str) -> list[dict[str, Any]]:
    devices = (10, 100, 500) if scale == "tiny" else (10, 50, 100, 500, 1000)
    intervals = (5,) if scale == "tiny" else (5, 1)
    return [{"experiment": "latency", "arch": arch, "profile": profile, "devices": count, "interval_s": interval, "outage_s": 0, "store_forward": True, "rep": rep}
            for arch in ARCHS for profile in PROFILES for count in devices for interval in intervals for rep in range(3)]


def outage_design(scale: str) -> list[dict[str, Any]]:
    lengths = (30, 120) if scale == "tiny" else (30, 120, 600)
    return [{"experiment": "outage", "arch": arch, "profile": "rural", "devices": 100, "interval_s": 5, "outage_s": length, "store_forward": forward, "rep": rep}
            for arch in ARCHS for length in lengths for forward in (True, False) for rep in range(3)]


def run_identifier(condition: dict[str, Any]) -> str:
    outage = f"-o{condition['outage_s']}" if condition["outage_s"] else ""
    forward = "-sf1" if condition["store_forward"] else "-sf0"
    return f"{condition['experiment'][:3]}-{condition['arch']}-{condition['profile']}-n{condition['devices']}-i{condition['interval_s']}{outage}{forward}-k{condition['rep']}"


def primary(arch: str) -> str:
    return "cloud" if arch == "cloud" else "fog"


def mean_latency_ms(arch: str, profile: str, devices: int) -> float:
    load = devices / 100.0
    if arch == "edge":
        return 25.0 + 3.0 * load
    if arch == "fog":
        return 35.0 + 2.0 * load
    pressure = {"good": 0.4, "rural": 4.0, "poor": 60.0}[profile]
    return 45.0 + NETWORK_RTT_MS[profile] * 2 + pressure * load


def result_rows(run_id: str, condition: dict[str, Any], start: float, window_s: float, rng: np.random.Generator, poison: bool) -> list[list[Any]]:
    expected = condition["devices"] * 2.9 * window_s / 600.0
    count = max(3, int(rng.poisson(expected)))
    mean = mean_latency_ms(condition["arch"], condition["profile"], condition["devices"])
    latency = rng.lognormal(np.log(mean), 0.25, count)
    if poison:
        latency = np.full(count, POISON_LATENCY_MS)
    moments = np.sort(rng.uniform(start, start + window_s, count))
    rows = []
    for index in range(count):
        device = f"vs-edge1-{index % condition['devices']:04d}"
        decision = 0.2 * latency[index] / 1000.0
        rows.append([run_id, f"{run_id}.{device}.{index}", condition["arch"], condition["profile"], condition["devices"], ms(moments[index]), ms(moments[index] + decision),
                     ms(moments[index] + latency[index] / 1000.0), ms(latency[index]), ms(decision * 1000.0), primary(condition["arch"]), ms(moments[index] + latency[index] / 1000.0 + 0.01)])
    return rows


def anomaly_and_labels(run_id: str, condition: dict[str, Any], start: float, window_s: float, rng: np.random.Generator, with_episodes: bool = True) -> tuple[list[list[Any]], list[list[Any]]]:
    scores, labels = [], []
    tick = condition["interval_s"]
    broker = primary(condition["arch"])
    steps = int(window_s // tick)
    for number in range(min(SCORED_DEVICES, condition["devices"])):
        device = f"vs-edge1-{number:04d}"
        remaining = 0
        episode = 0
        for seq in range(steps):
            moment = start + seq * tick + 0.5
            if with_episodes and remaining == 0 and rng.random() < 0.008:
                remaining = 3
                episode += 1
            flagged = remaining > 0
            if flagged:
                labels.append([run_id, device, ms(moment), seq, "spike", "soil_moisture", episode])
                remaining -= 1
            predicted = bool(rng.random() < (0.7 if flagged else 0.01))
            scores.append([run_id, f"{run_id}.{device}.{seq}", device, ms(moment + 0.02), round(float(rng.uniform(-0.3, 0.3)), 4), "True" if predicted else "False", broker, ms(moment + 0.03)])
    return scores, labels


def router_rows(run_id: str, condition: dict[str, Any], start: float, window_s: float) -> list[list[Any]]:
    per_reading = 260 if condition["arch"] == "cloud" else 4
    to_cloud = int(condition["devices"] / condition["interval_s"] * window_s * per_reading + 5000)
    from_cloud = int(to_cloud * 0.2)
    return [[run_id, "start", ms(start), "wan-a", 1000, 2000], [run_id, "start", ms(start), "wan-b", 3000, 4000],
            [run_id, "end", ms(start + window_s), "wan-a", 1000 + from_cloud, 2000 + to_cloud], [run_id, "end", ms(start + window_s), "wan-b", 3000 + to_cloud, 4000 + from_cloud]]


def resource_rows(run_id: str, condition: dict[str, Any], start: float, window_s: float, rng: np.random.Generator, skip: str = "") -> list[list[Any]]:
    rows: list[list[Any]] = []
    load = condition["devices"] / 100.0
    times = [start + step for step in np.arange(0.0, window_s + 1.0, 60.0)]
    vms = (*EDGES, "fog", "cloud")
    for vm in vms:
        role = "edge" if vm.startswith("edge") else vm
        cpu_total = 0.0
        for service in PLACEMENT[condition["arch"]][role]:
            cores = SERVICE_CPU[service] * (1 + load)
            cpu_total += cores
            memory = SERVICE_MEMORY[service] * (1 + 0.1 * load)
            if skip != f"{vm}/{service}":
                for moment in times:
                    rows.append([run_id, "container_cpu_cores", vm, service, ms(moment), round(float(rng.normal(cores, cores * 0.05)), 6)])
                    rows.append([run_id, "container_memory_bytes", vm, service, ms(moment), int(rng.normal(memory, memory * 0.01))])
        tools = [("cadvisor", "overhead_cadvisor")]
        if role in ("fog", "cloud"):
            tools.append(("mosquitto-exporter", "overhead_mosquitto_exporter"))
        for service, prefix in tools:
            for moment in times:
                rows.append([run_id, f"{prefix}_cpu_cores", vm, service, ms(moment), 0.05])
                rows.append([run_id, f"{prefix}_memory_bytes", vm, service, ms(moment), 64000000])
        vcpus = {"edge": 1, "fog": 2, "cloud": 4}[role]
        for moment in times:
            rows.append([run_id, "vm_cpu_pct", vm, "", ms(moment), round(min(100.0, 100.0 * (cpu_total + 0.05) / vcpus), 4)])
            rows.append([run_id, "vm_memory_used_bytes", vm, "", ms(moment), 500000000])
    for vm, percent in (("router", 12.0), ("monitoring", 20.0), ("access", 1.0)):
        for moment in times:
            rows.append([run_id, "vm_cpu_pct", vm, "", ms(moment), percent])
            rows.append([run_id, "vm_memory_used_bytes", vm, "", ms(moment), 300000000])
            rows.append([run_id, "vm_net_rx_bytes_per_s", vm, "", ms(moment), 1000])
            rows.append([run_id, "vm_net_tx_bytes_per_s", vm, "", ms(moment), 1000])
    return rows


def loss_share(condition: dict[str, Any]) -> float:
    if condition["arch"] == "cloud" and condition["profile"] == "poor" and condition["devices"] >= 500:
        return 0.04
    return 0.0


def metric_rows(run_id: str, condition: dict[str, Any], start: float, window_s: float, drain_end: float, published_final: int, processed_final: int, dropped: int, drain_s: float, lost: int) -> list[list[Any]]:
    rows: list[list[Any]] = []
    deciders = list(EDGES) if condition["arch"] == "edge" else [("cloud" if condition["arch"] == "cloud" else "fog")]
    gateways = list(EDGES) if condition["arch"] == "edge" else ["fog"]
    for phase, moment, share in (("start", start, 0.05), ("end", start + window_s, 0.95), ("final", drain_end, 1.0)):
        for vm in EDGES:
            value = published_final * share / len(EDGES)
            rows.append([run_id, phase, ms(moment), "vsensors", vm, "vs_messages_published_total", "", int(value)])
        for vm in deciders:
            part = 1 / len(deciders)
            samples = processed_final * share * part
            rows += [[run_id, phase, ms(moment), "decision", vm, "decision_messages_total", "kind=sensor,result=ok", int(processed_final * share * part) if share < 1 else processed_final // len(deciders)],
                     [run_id, phase, ms(moment), "decision", vm, "decision_anomaly_dropped_total", "", int(dropped * share * part)],
                     [run_id, phase, ms(moment), "decision", vm, "decision_ack_timeouts_total", "", 0],
                     [run_id, phase, ms(moment), "decision", vm, "decision_inference_seconds_sum", "", round(samples * {"edge": 0.0042, "fog": 0.0021, "cloud": 0.0012}[condition["arch"]], 6)],
                     [run_id, phase, ms(moment), "decision", vm, "decision_inference_seconds_count", "", int(samples)],
                     [run_id, phase, ms(moment), "decision", vm, "sf_lost_messages_total", "", int(lost * share * part)],
                     [run_id, phase, ms(moment), "decision", vm, "sf_dropped_messages_total", "", 0],
                     [run_id, phase, ms(moment), "decision", vm, "sf_drain_seconds", "", round(drain_s, 3) if phase == "final" else 0]]
        for vm in gateways:
            rows += [[run_id, phase, ms(moment), "gateway", vm, "sf_lost_messages_total", "", 0],
                     [run_id, phase, ms(moment), "gateway", vm, "sf_dropped_messages_total", "", 0],
                     [run_id, phase, ms(moment), "gateway", vm, "sf_drain_seconds", "", 0]]
    return rows


def _fix_final_totals(rows: list[list[Any]], published: int) -> list[list[Any]]:
    final = [row for row in rows if row[1] == "final" and row[5] == "vs_messages_published_total"]
    if final:
        final[0][7] = published - sum(row[7] for row in final[1:])
    return rows


def raw_capture(run_dir: Path, name: str, lines: list[str], compressed: bool) -> None:
    payload = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    if compressed:
        with (run_dir / f"mqtt_{name}.jsonl.gz").open("wb") as sink:
            with gzip.GzipFile(filename="", mode="wb", fileobj=sink, mtime=0) as writer:
                writer.write(payload)
    else:
        (run_dir / f"mqtt_{name}.jsonl").write_bytes(payload)


def meta_for(run_id: str, condition: dict[str, Any], status: str, start: float, window_s: float, seed: int, plan_index: int) -> dict[str, Any]:
    timing = {"warmup_s": 60, "measure_s": window_s, "outage_at_s": 60, "recovery_s": 240, "drain_s": 30, "cooldown_s": 15, "overhead_s": 120}
    return {
        "format": 1, "run_id": run_id, "status": status, "error": None, "seed": seed, "attempt": 1, "plan_index": plan_index,
        "matrix": {"name": MATRIX, "sha256": "0" * 64, "seed": 7},
        "condition": {**condition, "anomaly_rate": 0.02, "time_scale": 360, "outage_mode": "link" if condition["outage_s"] else None},
        "timing": timing, "edges": list(EDGES), "devices_per_edge": {EDGES[0]: condition["devices"] - condition["devices"] // 2, EDGES[1]: condition["devices"] // 2},
        "phases": {"warmup": start - 60, "measure": start, "finished": start + window_s + 60}, "window": {"start": start, "end": start + window_s, "seconds": window_s},
        "outage": None, "store_forward_check": {"ok": True}, "panel_check": {"status": "skipped"}, "profile_check": {"status": "pass", "detail": "fake"},
        "expected_containers": [], "missing_containers": [], "unexpected_containers": [], "gaps": [], "warnings": [],
        "brokers": {}, "messages": None, "labels": None, "clock_offset": {"start": {}, "end": {}, "max_abs_offset_ms": 0.4}, "versions": {}, "router_wan": {}, "counters": {},
    }


def outage_readings(run_id: str, condition: dict[str, Any], start: float, window_s: float, down: float, up: float, rng: np.random.Generator) -> tuple[list[list[Any]], int, float]:
    rows: list[list[Any]] = []
    arch, forward = condition["arch"], condition["store_forward"]
    broker = primary(arch)
    tick = condition["interval_s"]
    published = 0
    drain = 0.0
    wan_dependent = arch == "cloud"
    for number in range(condition["devices"]):
        device = f"vs-edge1-{number:04d}"
        for seq, moment in enumerate(np.arange(start - 60.0, start + window_s, tick)):
            moment = float(moment) + number * 0.01
            published += 1
            if wan_dependent and down <= moment < up:
                if not forward:
                    continue
                arrival = up + 0.5 + (moment - down) * 0.04
                drain = max(drain, arrival - up)
            elif wan_dependent and moment >= up and forward:
                arrival = moment + 0.1
            else:
                arrival = moment + 0.05
            rows.append([run_id, f"{run_id}.{device}.{seq}", device, ms(moment), broker, ms(arrival + float(rng.uniform(0, 0.01)))])
    if wan_dependent and forward:
        late = up + drain
        rows = [[*row[:5], ms(max(float(row[5]), late + 0.1))] if float(row[3]) >= up else row for row in rows]
    return rows, published, drain


def write_virtual_run(root: Path, condition: dict[str, Any], index: int, defect: str, options: Options) -> dict[str, Any]:
    run_id = run_identifier(condition)
    seed = int.from_bytes(hashlib.sha256(f"{options.seed}:{run_id}".encode()).digest()[:4], "little") >> 1
    rng = rng_for(options.seed, run_id)
    window_s = 600.0 if not condition["outage_s"] else 60.0 + condition["outage_s"] + 240.0
    start = BASE_TIME + index * RUN_SPACING_S
    status = {"": "ok", "dropped": "ok", "partial": "ok", "zero_episode": "ok", "missing_container": "incomplete"}.get(defect, defect)
    run_dir = root / run_id
    run_dir.mkdir(parents=True)
    meta = meta_for(run_id, condition, status, start, window_s, seed, index + 1)
    poison = defect in ("invalid", "incomplete", "missing_container")
    if defect in ("failed", "interrupted"):
        meta["error"] = f"fake {defect} run"
        meta["window"] = None
        write_json(run_dir / "meta.json", meta)
        raw_capture(run_dir, "fog", [json.dumps({"rx_ts": start, "topic": "agri/status/router", "payload": "{}"})], False)
        return _index_row(meta, condition, seed, 0)
    if defect == "invalid":
        meta["error"] = "store-and-forward setting contradicted by the metrics"
    if defect == "incomplete":
        meta["gaps"] = [{"kind": "prometheus", "detail": "a query failed twice"}]
    skipped = ""
    if defect == "missing_container":
        skipped = f"fog/{PLACEMENT[condition['arch']]['fog'][0]}"
        meta["missing_containers"] = [f"{skipped}/cpu_cores", f"{skipped}/memory_bytes"]
        meta["gaps"] = [{"kind": "container_series", "detail": f"{skipped} has no series"}]
    results = result_rows(run_id, condition, start, window_s, rng, poison)
    down = up = None
    drain_s = 0.0
    published = int(condition["devices"] / condition["interval_s"] * (window_s + 60))
    lost = 0
    if condition["outage_s"]:
        down = start + 60.0
        up = down + condition["outage_s"]
        if condition["arch"] == "cloud":
            results = [row for row in results if not down <= row[6] <= up]
        readings, published, drain_s = outage_readings(run_id, condition, start, window_s, down, up, rng)
        lost = published - len(readings)
        write_csv(run_dir / "readings.csv", READING_COLUMNS, readings)
        write_csv(run_dir / "outage.csv", OUTAGE_COLUMNS, [[run_id, condition["outage_s"], "link", ms(down), ms(up), ms(up - down), 0]])
        meta["outage"] = {"requested_s": condition["outage_s"], "mode": "link", "down_ts": down, "up_ts": up, "duration_s": up - down, "exit_code": 0, "source": "outage.sh stdout"}
    write_csv(run_dir / "results.csv", RESULT_COLUMNS, results)
    scores, labels = anomaly_and_labels(run_id, condition, start, window_s, rng, defect != "zero_episode")
    write_csv(run_dir / "anomaly.csv", ANOMALY_COLUMNS, scores)
    label_file = "partial-labels.csv" if defect == "partial" else "labels.csv"
    write_csv(run_dir / label_file, LABEL_COLUMNS, labels)
    meta["labels"] = {"file": label_file, "rows": len(labels), "missing_edges": ["edge2"] if defect == "partial" else [], "edges": {}}
    write_csv(run_dir / "router_counters.csv", ROUTER_COLUMNS, router_rows(run_id, condition, start, window_s))
    write_csv(run_dir / "resources.csv", RESOURCE_COLUMNS, resource_rows(run_id, condition, start, window_s, rng, skipped))
    dropped = 37 if defect == "dropped" else 0
    processed = published - lost - int(published * loss_share(condition))
    metrics = metric_rows(run_id, condition, start, window_s, start + window_s + 30, published, processed, dropped, drain_s, lost if not condition["store_forward"] else 0)
    write_csv(run_dir / "service_metrics.csv", SERVICE_METRIC_COLUMNS, _fix_final_totals(metrics, published))
    meta["counters"] = {"decision_anomaly_dropped_total": dropped, "decision_ack_timeouts_total": 0, "sf_lost_messages_total": lost if not condition["store_forward"] else 0, "sf_dropped_messages_total": 0, "vs_messages_published_total": published}
    if dropped:
        meta["warnings"] = [f"anomaly scoring dropped {dropped} readings"]
    captured = [json.dumps({"rx_ts": row[11], "topic": f"agri/results/{condition['arch']}", "payload": "{}"}) for row in results[:20]]
    raw_capture(run_dir, "fog", captured if condition["arch"] != "cloud" else [], True)
    raw_capture(run_dir, "cloud", captured if condition["arch"] == "cloud" else [], True)
    write_json(run_dir / "meta.json", meta)
    return _index_row(meta, condition, seed, len(results))


def _index_row(meta: dict[str, Any], condition: dict[str, Any], seed: int, results: int) -> list[Any]:
    window = meta["window"] or {"start": "", "end": ""}
    return [meta["run_id"], condition["experiment"], condition["rep"], seed, condition["arch"], condition["profile"], condition["devices"], condition["interval_s"], condition["outage_s"],
            "true" if condition["store_forward"] else "false", meta["status"], window["start"], window["end"], results, len(meta["gaps"]), len(meta["warnings"])]


def write_attempt(root: Path, condition: dict[str, Any], options: Options) -> None:
    run_id = run_identifier(condition)
    attempt = root / "_attempts" / f"{run_id}.1"
    attempt.mkdir(parents=True)
    meta = meta_for(run_id, condition, "ok", BASE_TIME, 600.0, 1, 1)
    write_json(attempt / "meta.json", meta)
    write_csv(attempt / "results.csv", RESULT_COLUMNS, [[run_id, f"{run_id}.x.0", condition["arch"], condition["profile"], condition["devices"], BASE_TIME + 1, BASE_TIME + 1, BASE_TIME + 1, POISON_LATENCY_MS, 1.0, "fog", BASE_TIME + 1]])


def assign_defects(plan: list[dict[str, Any]], options: Options) -> dict[str, str]:
    defects: dict[str, str] = {}
    latency = [run_identifier(condition) for condition in plan if condition["experiment"] == "latency" and condition["rep"] == 2]
    latency += [run_identifier(condition) for condition in plan if condition["experiment"] == "latency" and condition["rep"] == 1]
    outage = [run_identifier(condition) for condition in plan if condition["experiment"] == "outage" and condition["rep"] == 2]
    requested = (("invalid", options.invalid), ("incomplete", options.incomplete), ("missing_container", options.missing_containers), ("failed", options.failed), ("interrupted", options.interrupted),
                 ("dropped", options.dropped_scoring), ("partial", options.partial_labels), ("zero_episode", options.zero_episode_runs))
    pool = iter(latency)
    for defect, count in requested:
        for _ in range(count):
            defects[next(pool)] = defect
    if outage and options.invalid:
        defects[outage[0]] = "invalid"
    return defects


def f1_conditions() -> list[dict[str, Any]]:
    normal = [{"experiment": "field-f1", "arch": arch, "tls": tls, "rep": rep, "wifi": "normal"} for arch in ARCHS for tls in (False, True) for rep in range(3)]
    weak = [{"experiment": "field-f1", "arch": arch, "tls": False, "rep": rep, "wifi": "weak"} for arch in ARCHS for rep in range(3)]
    return normal + weak


def f1_wifi_link(condition: dict[str, Any], rng: np.random.Generator) -> dict[str, Any]:
    weak = condition["wifi"] == "weak"
    downlink = (-78.0 if weak else -55.0) + float(rng.normal(0, 0.5))
    uplink = -52.0 + float(rng.normal(0, 0.5))
    stations = {moment: {node: {"signal_dbm": round(uplink - 1, 1), "signal_avg_dbm": round(uplink, 1), "tx_retries": float(retries), "tx_failed": 0.0, "tx_packets": float(retries * 10)}
                         for node in ("n1", "n2")} for moment, retries in (("start", 100), ("end", 400 if weak else 150))}
    return {"wifi": condition["wifi"], "method": "txpower", "block": False, "position_prompt": None,
            "txpower": {"requested_mbm": 500, "set_exit": 0, "start_dbm": 5.0, "end_dbm": 5.0, "ok": True, "detail": "", "restored": True, "restored_dbm": 22.0} if weak else None,
            "band_dbm": [-85.0, -72.0] if weak else None, "warmup_rssi_dbm": round(downlink, 2), "warmup_heartbeats": 4, "stations": stations,
            "window": {"n1": {"rssi_dbm": round(downlink, 2), "heartbeats": 30, "link_lost": 2 if weak else 0}, "n2": {"rssi_dbm": round(downlink - 3, 2), "heartbeats": 30, "link_lost": 0}}}


def f2_conditions() -> list[dict[str, Any]]:
    return [{"experiment": "field-f2", "arch": arch, "fault": fault, "fault_s": seconds, "target": target, "rep": rep} for fault, seconds, target in F2_FAULTS for arch in ARCHS for rep in range(3)]


def field_identifier(condition: dict[str, Any]) -> str:
    if condition["experiment"] == "field-f1" and condition.get("wifi") == "weak":
        return f"f1_weak-{condition['arch']}-tls0-wweak-k{condition['rep']}"
    if condition["experiment"] == "field-f1":
        return f"f1-{condition['arch']}-tls{int(condition['tls'])}-k{condition['rep']}"
    return f"f2-{condition['fault']}-{condition['arch']}-f{int(condition['fault_s'])}-k{condition['rep']}"


def field_readings(run_id: str, start: float, end: float, rng: np.random.Generator, gaps: dict[str, tuple[float, float]]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for device, tick in FIELD_INTERVALS.items():
        hole = gaps.get(device)
        for seq, moment in enumerate(np.arange(start, end, tick)):
            moment = float(moment)
            if hole and hole[0] <= moment <= hole[1]:
                continue
            if device == "n1":
                soil = round(float(rng.normal(38, 1.5)), 2)
                temp = round(float(rng.normal(21, 0.3)), 2)
                values = [soil, round(float(rng.normal(41, 1.5)), 2), temp, "", "", "", "", ""]
            else:
                values = ["", "", "", round(float(rng.normal(24, 0.5)), 2), round(float(rng.normal(55, 2)), 2), round(float(rng.normal(1008, 1)), 2), round(float(rng.normal(900, 40)), 1), round(float(rng.uniform(0, 5)), 2)]
            faults = ""
            if seq % FIELD_FAULT_EVERY == FIELD_FAULT_EVERY - 1:
                faults = FIELD_FAULT_FIELD[device]
                values[FIELD_VALUE_COLUMNS.index(faults)] = ""
            rows.append([run_id, f"{run_id}.{device}.{seq}", device, ms(moment), *values, faults, "", "", "", "", ms(moment + 0.02)])
    return rows


def field_meta(run_id: str, matrix: str, condition: dict[str, Any], status: str, start: float, window_s: float) -> dict[str, Any]:
    return {"format": 1, "run_id": run_id, "status": status, "error": f"fake {status} run" if status != "ok" else None, "matrix": {"name": matrix}, "condition": condition,
            "window": {"start": start, "end": start + window_s, "seconds": window_s}, "gaps": [], "warnings": [],
            "firmware_check": {"status": "pass", "n1_wifi_ps": "none", "n2_wifi_ps": "none"}}


def write_f1_run(root: Path, condition: dict[str, Any], index: int, status: str, options: Options) -> None:
    run_id = field_identifier(condition)
    rng = rng_for(options.seed, run_id)
    start = BASE_TIME + index * RUN_SPACING_S
    window_s = 900.0
    run_dir = root / run_id
    run_dir.mkdir(parents=True)
    arch, tls = condition["arch"], condition["tls"]
    weak = condition["wifi"] == "weak"
    mean_power = {"edge": 480.0, "fog": 560.0, "cloud": 575.0}[arch] + (45.0 if tls else 0.0) + (30.0 if weak else 0.0)
    rows = []
    for number, moment in enumerate(np.arange(start, start + window_s, 1.0)):
        power = float(rng.normal(mean_power, 8.0))
        rows.append([run_id, f"{run_id}.p.{number}", "n1", ms(moment), arch, "true" if tls else "false", round(power / 5.0, 2), 5.0, round(power, 2), ms(moment + 0.02)])
    write_csv(run_dir / "power.csv", POWER_COLUMNS, rows)
    mean = ({"edge": 8.0, "fog": 45.0, "cloud": 180.0}[arch] + (12.0 if tls else 0.0)) * (1.5 if weak else 1.0)
    moments = np.sort(rng.uniform(start, start + window_s, 12))
    results = []
    for number, moment in enumerate(moments):
        latency = float(rng.lognormal(np.log(mean), 0.15))
        results.append([run_id, f"{run_id}.n1.{number}", arch, "field", 2, ms(moment), ms(moment + 0.001), ms(moment + latency / 1000), ms(latency), 1.0, "hub", ms(moment + latency / 1000)])
    write_csv(run_dir / "results.csv", RESULT_COLUMNS, results)
    factor = {"edge": 0.02, "fog": 0.1, "cloud": 1.0}[arch] * (1.3 if tls else 1.0)
    wan = int(4_000_000 * factor)
    write_csv(run_dir / "traffic.csv", TRAFFIC_COLUMNS, [[run_id, ms(start), ms(start + window_s), wan, int(wan * 0.3), int(wan / 300), 900000, 1500000, 400000]])
    write_csv(run_dir / "readings.csv", FIELD_READING_COLUMNS, field_readings(run_id, start, start + window_s, rng, {}))
    meta = field_meta(run_id, "field-f1", condition, status, start, window_s)
    meta["wifi_link"] = f1_wifi_link(condition, rng_for(options.seed, run_id, "wifi"))
    lost = 2 if weak else 0
    meta["link_outages"] = {"n1": {"link_lost": lost, "down_total_s": 14.0 if weak else 0.0, "down_max_s": 9.0 if weak else 0.0, "open": 0},
                            "n2": {"link_lost": 0, "down_total_s": 0.0, "down_max_s": 0.0, "open": 0}}
    write_json(run_dir / "meta.json", meta)


def write_f2_run(root: Path, condition: dict[str, Any], index: int, status: str, options: Options) -> None:
    run_id = field_identifier(condition)
    rng = rng_for(options.seed, run_id)
    start = BASE_TIME + index * RUN_SPACING_S
    fault_at = start + 120.0
    fault_end = fault_at + condition["fault_s"]
    window_s = condition["fault_s"] + 360.0
    run_dir = root / run_id
    run_dir.mkdir(parents=True)
    arch, fault = condition["arch"], condition["fault"]
    write_csv(run_dir / "fault.csv", FAULT_COLUMNS, [[run_id, fault, condition["target"], condition["fault_s"], ms(fault_at), ms(fault_end), 0]])
    keeps_deciding = arch == "edge" or (arch == "fog" and fault != "hub") or fault == "node"
    actions = [("open", start + 30.0, ".a"), ("close", fault_at + 15.0, ".b"), ("open", fault_at + 45.0, ".c")] if keeps_deciding else [("open", start + 30.0, ".a"), ("close", fault_at + 2.0, ".link_lost")]
    actions.append(("close", fault_end + 40.0, ".d"))
    write_csv(run_dir / "actuator.csv", ACTUATOR_COLUMNS, [[run_id, f"{run_id}{suffix}", "n1", ms(moment), action, "threshold", ms(moment + 0.05)] for action, moment, suffix in actions])
    down, up = {"wan": ("wan_down", "wan_up"), "hub": ("link_lost", "link_back"), "node": ("node_lost", "node_back")}[fault]
    node = {"wan": "fieldfog", "hub": "n1", "node": "nodewatch"}[fault]
    write_csv(run_dir / "events.csv", EVENT_COLUMNS, [[run_id, ms(fault_at + float(rng.uniform(1, 25))), node, down, condition["target"]], [run_id, ms(fault_end + float(rng.uniform(1, 20))), node, up, condition["target"]]])
    gaps: dict[str, tuple[float, float]] = {}
    if fault == "node":
        gaps["n2"] = (fault_at, fault_end)
    if fault == "hub":
        gaps = {"n1": (fault_at, fault_end), "n2": (fault_at, fault_end)}
    if fault == "wan" and arch == "cloud":
        gaps = {"n1": (fault_at, fault_at + condition["fault_s"] / 4)}
    write_csv(run_dir / "readings.csv", FIELD_READING_COLUMNS, field_readings(run_id, start, start + window_s, rng, gaps))
    meta = field_meta(run_id, "field-f2", condition, status, start, window_s)
    meta["expected_readings"] = {device: int(window_s // tick) for device, tick in FIELD_INTERVALS.items()}
    write_json(run_dir / "meta.json", meta)


def generate(out: Path, options: Options | None = None) -> None:
    options = options or Options()
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    matrix_dir = out / MATRIX
    matrix_dir.mkdir(parents=True)
    plan = latency_design(options.scale) + outage_design(options.scale)
    defects = assign_defects(plan, options)
    index_rows = []
    for index, condition in enumerate(plan):
        defect = defects.get(run_identifier(condition), "")
        index_rows.append(write_virtual_run(matrix_dir, condition, index, defect, options))
    write_csv(matrix_dir / "index.csv", INDEX_COLUMNS, index_rows)
    write_attempt(matrix_dir, plan[0], options)
    write_json(matrix_dir / "campaign.json", {"format": 1, "matrix": MATRIX, "matrix_sha256": "0" * 64, "seed": options.seed, "edges": list(EDGES), "plan": [run_identifier(condition) for condition in plan]})
    write_json(matrix_dir / "state.json", {"format": 1, "matrix": MATRIX, "matrix_sha": "0" * 64, "seed": options.seed, "plan": [run_identifier(condition) for condition in plan], "runs": {}})
    f1_dir, f2_dir = out / "field-f1", out / "field-f2"
    for index, condition in enumerate(f1_conditions()):
        status = "invalid" if options.field_excluded and condition["rep"] == 2 and condition["arch"] == "edge" and not condition["tls"] and condition["wifi"] == "normal" else "ok"
        write_f1_run(f1_dir, condition, index, status, options)
    for index, condition in enumerate(f2_conditions()):
        status = "incomplete" if options.field_excluded and condition["rep"] == 2 and condition["arch"] == "edge" and condition["fault"] == "hub" else "ok"
        write_f2_run(f2_dir, condition, index, status, options)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m analysis.make_fake_data")
    parser.add_argument("out", type=Path)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--scale", choices=["tiny", "small"], default="tiny")
    parser.add_argument("--invalid", type=int, default=0)
    parser.add_argument("--incomplete", type=int, default=0)
    parser.add_argument("--missing-containers", type=int, default=0)
    parser.add_argument("--failed", type=int, default=0)
    parser.add_argument("--interrupted", type=int, default=0)
    parser.add_argument("--partial-labels", type=int, default=0)
    parser.add_argument("--dropped-scoring", type=int, default=0)
    parser.add_argument("--field-excluded", type=int, default=0)
    parser.add_argument("--zero-episode-runs", type=int, default=0)
    args = parser.parse_args(argv)
    generate(args.out, Options(seed=args.seed, scale=args.scale, invalid=args.invalid, incomplete=args.incomplete, missing_containers=args.missing_containers, failed=args.failed,
                               interrupted=args.interrupted, partial_labels=args.partial_labels, dropped_scoring=args.dropped_scoring, field_excluded=args.field_excluded, zero_episode_runs=args.zero_episode_runs))
    print(f"synthetic campaign: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
