from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from agri_common import schema

from .capture import raw_file
from .collect import RESULT_COLUMNS, _records, write_csv
from .field_matrix import FIELD_DEVICES, FIELD_PROFILE

ENERGY_NODE = "n1"
CLIMATE_NODE = "n2"
RAW_BROKERS = ("hub", "cloud")
FIELD_TOPICS = ("agri/results/+", "agri/actuator/+", "agri/anomaly/+", "agri/status/+", "agri/sensors/+", "agri/power/+")
READING_COLUMNS = ["run_id", "msg_id", "device_id", "ts", "soil_moisture", "soil_moisture_30", "soil_temp_c", "temp_c", "humidity", "pressure_hpa", "lux", "rain", "sensor_faults", "stimulus", "probe_moisture", "probe_raw", "probe_raw_30", "rx_ts"]
POWER_COLUMNS = ["run_id", "msg_id", "device_id", "ts", "arch", "tls", "current_ma", "voltage_v", "power_mw", "rx_ts"]
TRAFFIC_COLUMNS = ["run_id", "ts_start", "ts_end", "wan_tx_bytes", "wan_rx_bytes", "wan_messages", "mgmt_bytes", "wifi_tx_bytes", "wifi_rx_bytes"]
FAULT_COLUMNS = ["run_id", "fault", "target", "requested_s", "start_ts", "end_ts", "exit_code"]
ACTUATOR_COLUMNS = ["run_id", "msg_id", "device_id", "ts", "action", "reason", "rx_ts"]
EVENT_COLUMNS = ["run_id", "ts", "node", "event", "target"]
WAN_COUNTER_COLUMNS = ["run_id", "start_ts", "stop_ts", "cloud_address", "cloud_port", "cloud_tx_bytes", "cloud_rx_bytes", "cloud_tx_packets", "cloud_rx_packets", "messages", "mgmt_bytes"]
NODE_COUNTER_COLUMNS = ["node_tx_bytes", "node_rx_bytes", "node_tx_packets", "node_rx_packets"]
VERIFY_LINE = re.compile(r"^verify moment=(down|mid|up) cloud_tcp=(blocked|open|unknown) nodes=([a-z0-9,]*)(?: wg=(up|down|unknown))?\s*$")
INDEX_COLUMNS = ["run_id", "experiment", "rep", "seed", "arch", "tls", "fault", "fault_s", "status", "window_start", "window_end", "results", "gaps", "warnings", "wifi"]
FAULT_TARGETS = {"wan": "hub", "hub": "hub", "node": CLIMATE_NODE}
READING_INTERVAL_S = {ENERGY_NODE: 5.0, CLIMATE_NODE: 10.0}
EDGE_SUMMARY_S = 60.0
RULE_CAUSE = "rule"
LINK_LOST_SUFFIX = "link_lost"
FAULT_SEPARATOR = ";"
MSG_ID = re.compile(r"(n[0-9]+)\.([0-9]+)\.([0-9]+)\.([0-9]+)(?:\.([a-z_]+))?")
TXPOWER_LINE = re.compile(r"^\s*txpower\s+(-?\d+(?:\.\d+)?)\s*dBm\s*$", re.M)
STATION_LINE = re.compile(r"^Station\s+([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})\b")
STATION_FIELDS = {"signal": "signal_dbm", "signal avg": "signal_avg_dbm", "tx retries": "tx_retries", "tx failed": "tx_failed", "tx packets": "tx_packets", "rx packets": "rx_packets"}
DHCP_HOST = re.compile(r"^dhcp-host=([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}),[^,]*,(n[0-9]+)\s*$", re.M)
FIELD_NODES = (ENERGY_NODE, CLIMATE_NODE)
FAULT_LINE = re.compile(r"^fault=(wan|hub|node) state=(down|up) ts=(\d+(?:\.\d+)?)\s*$")


def primary_broker(arch: str) -> str:
    return "cloud" if arch == "cloud" else "hub"


def id_parts(msg_id: str) -> dict[str, str]:
    match = MSG_ID.fullmatch(msg_id)
    if not match:
        return {"boot": "", "seq": "", "cause": RULE_CAUSE}
    return {"boot": match.group(2), "seq": match.group(4), "cause": match.group(5) or RULE_CAUSE}


def parse_fault_stdout(text: str) -> dict[str, float | None]:
    times: dict[str, float | None] = {"down": None, "up": None}
    for line in text.splitlines():
        match = FAULT_LINE.match(line.strip())
        if match:
            times[match.group(2)] = float(match.group(3))
    return {"down_ts": times["down"], "up_ts": times["up"]}


def parse_wan_row(text: str) -> dict[str, str] | None:
    lines = [line for line in text.splitlines() if line.strip()]
    for position, line in enumerate(lines):
        header = line.strip().split(",")
        if header[:len(WAN_COUNTER_COLUMNS)] == WAN_COUNTER_COLUMNS and set(header[len(WAN_COUNTER_COLUMNS):]) <= set(NODE_COUNTER_COLUMNS) and position + 1 < len(lines):
            rows = list(csv.DictReader(io.StringIO("\n".join(lines[position:position + 2]))))
            if rows and rows[0]["cloud_tx_bytes"] not in (None, ""):
                return rows[0]
    return None


def parse_fault_verify(text: str, nodes: Sequence[str] = ("n1", "n2")) -> dict[str, Any]:
    seen: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        match = VERIFY_LINE.match(line.strip())
        if match:
            seen[match.group(1)] = {"cloud_tcp": match.group(2), "nodes": [node for node in match.group(3).split(",") if node], "wg": match.group(4)}
    problems = []
    for moment, wanted in (("down", "blocked"), ("mid", "blocked"), ("up", "open")):
        entry = seen.get(moment)
        if entry is None:
            if moment != "mid":
                problems.append(f"no verify line at {moment}")
            continue
        if entry["cloud_tcp"] != wanted:
            problems.append(f"cloud_tcp {entry['cloud_tcp']} at {moment}, wanted {wanted}")
        missing = [node for node in nodes if node not in entry["nodes"]]
        if missing:
            problems.append(f"{', '.join(missing)} not connected to the hub broker at {moment}")
        if entry["wg"] != "up":
            problems.append(f"WireGuard {entry['wg'] or 'not reported'} at {moment}, no handshake in the last 180 s")
    return {"down": seen.get("down"), "mid": seen.get("mid"), "up": seen.get("up"), "ok": not problems, "detail": "; ".join(problems)}


def parse_wifi(text: str) -> dict[str, int] | None:
    values = text.split()
    if len(values) != 2 or not all(value.isdigit() for value in values):
        return None
    return {"tx_bytes": int(values[0]), "rx_bytes": int(values[1])}


def traffic_row(run_id: str, window: Mapping[str, float], wan: Mapping[str, str], wifi: Mapping[str, int]) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "ts_start": window["start"],
        "ts_end": window["end"],
        "wan_tx_bytes": wan["cloud_tx_bytes"],
        "wan_rx_bytes": wan["cloud_rx_bytes"],
        "wan_messages": wan["messages"],
        "mgmt_bytes": wan["mgmt_bytes"],
        "wifi_tx_bytes": wifi["tx_bytes"],
        "wifi_rx_bytes": wifi["rx_bytes"],
    }


def parse_txpower(text: str) -> float | None:
    match = TXPOWER_LINE.search(text)
    return float(match.group(1)) if match else None


def parse_station_dump(text: str) -> dict[str, dict[str, float]]:
    stations: dict[str, dict[str, float]] = {}
    current: dict[str, float] | None = None
    for line in text.splitlines():
        match = STATION_LINE.match(line.strip())
        if match:
            current = stations.setdefault(match.group(1).lower(), {})
            continue
        if current is None or ":" not in line:
            continue
        name, _, value = line.partition(":")
        key = STATION_FIELDS.get(name.strip())
        number = re.match(r"\s*(-?\d+(?:\.\d+)?)", value)
        if key and number:
            current[key] = float(number.group(1))
    return stations


def parse_dhcp_hosts(text: str) -> dict[str, str]:
    return {mac.lower(): node for mac, node in DHCP_HOST.findall(text)}


def stations_by_node(stations: Mapping[str, Mapping[str, float]], macs: Mapping[str, str]) -> dict[str, dict[str, float] | None]:
    named = {node: None for node in FIELD_NODES}
    for mac, values in stations.items():
        node = macs.get(mac)
        if node in named:
            named[node] = dict(values)
    return named


def link_summary(messages: "FieldMessages", start: float, end: float) -> dict[str, dict[str, Any]]:
    summary = {}
    for node in FIELD_NODES:
        rows = [row for row in messages.status.rows if row["node"] == node and start <= float(row["ts"]) <= end]
        rssi = [float(row["wifi_rssi"]) for row in rows if "event" not in row and row.get("wifi_rssi") is not None]
        summary[node] = {
            "rssi_dbm": round(sum(rssi) / len(rssi), 2) if rssi else None,
            "heartbeats": len(rssi),
            "link_lost": sum(1 for row in rows if row.get("event") == LINK_LOST_SUFFIX),
        }
    return summary


def link_outages(messages: "FieldMessages", start: float, end: float) -> dict[str, dict[str, Any]]:
    outages = {}
    for node in FIELD_NODES:
        arrivals = sorted(float(row["rx_ts"]) for row in messages.status.rows if row["node"] == node)
        for rows in (messages.readings.rows, messages.power.rows, messages.actuators.rows):
            arrivals += [float(row["rx_ts"]) for row in rows if row.get("device_id") == node]
        arrivals.sort()
        losses = sorted(float(row["ts"]) for row in messages.status.rows if row["node"] == node and row.get("event") == LINK_LOST_SUFFIX and start <= float(row["ts"]) <= end)
        durations = []
        still_open = 0
        for lost in losses:
            back = next((moment for moment in arrivals if moment >= lost), None)
            if back is None or back > end:
                still_open += 1
                back = end
            durations.append(max(0.0, back - lost))
        outages[node] = {"link_lost": len(losses), "down_total_s": round(sum(durations), 3), "down_max_s": round(max(durations), 3) if durations else 0.0, "open": still_open}
    return outages


def fault_row(run_id: str, record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "fault": record["fault"],
        "target": FAULT_TARGETS[record["fault"]],
        "requested_s": record["requested_s"],
        "start_ts": "" if record["down_ts"] is None else record["down_ts"],
        "end_ts": "" if record["up_ts"] is None else record["up_ts"],
        "exit_code": record["exit_code"],
    }


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.seen: set[str] = set()
        self.duplicates = 0
        self.per_broker: dict[str, int] = {}

    def add(self, key: str, row: dict[str, Any]) -> None:
        if key in self.seen:
            self.duplicates += 1
            return
        self.seen.add(key)
        self.rows.append(row)
        broker = str(row["broker"])
        self.per_broker[broker] = self.per_broker.get(broker, 0) + 1

    def info(self) -> dict[str, Any]:
        return {"rows": len(self.rows), "duplicates": self.duplicates, "per_broker": self.per_broker}

    def sort(self) -> None:
        self.rows.sort(key=lambda row: float(row.get("t_sensor", row.get("ts", row.get("rx_ts", 0)))))


@dataclass
class FieldMessages:
    arch: str
    results: _Rows = field(default_factory=_Rows)
    anomaly: _Rows = field(default_factory=_Rows)
    readings: _Rows = field(default_factory=_Rows)
    actuators: _Rows = field(default_factory=_Rows)
    power: _Rows = field(default_factory=_Rows)
    status: _Rows = field(default_factory=_Rows)
    rejected: dict[str, int] = field(default_factory=dict)
    wrong_arch: int = 0
    edge_unjoined: int = 0

    def info(self) -> dict[str, Any]:
        return {
            "primary_broker": primary_broker(self.arch),
            "results": self.results.info(),
            "anomaly": self.anomaly.info(),
            "readings": self.readings.info(),
            "actuator": self.actuators.info(),
            "power": self.power.info(),
            "status": self.status.info(),
            "rejected": self.rejected,
            "wrong_arch": self.wrong_arch,
            "edge_unjoined": self.edge_unjoined,
        }


def _result_row(run_id: str, message: Mapping[str, Any], broker: str, rx_ts: float) -> dict[str, Any]:
    return {
        **message,
        "run_id": run_id,
        "broker": broker,
        "rx_ts": rx_ts,
        "latency_ms": round((message["t_actuator"] - message["t_sensor"]) * 1000, 3),
        "decision_ms": round((message["t_decision"] - message["t_sensor"]) * 1000, 3),
    }


def _join_edge_results(run_id: str, messages: FieldMessages) -> None:
    sensed = {(row["device_id"], row["msg_id"]): row for row in messages.readings.rows}
    for row in messages.actuators.rows:
        if id_parts(row["msg_id"])["cause"] != RULE_CAUSE:
            continue
        reading = sensed.get((row["device_id"], row["msg_id"]))
        if reading is None:
            messages.edge_unjoined += 1
            continue
        t_sensor = float(reading["ts"])
        t_actuator = float(row["ts"])
        messages.results.add(
            row["msg_id"],
            {
                "run_id": run_id,
                "msg_id": row["msg_id"],
                "arch": "edge",
                "profile": FIELD_PROFILE,
                "devices": FIELD_DEVICES,
                "t_sensor": t_sensor,
                "t_decision": round(t_sensor + float(row["decision_ms"]) / 1000, 6),
                "t_actuator": t_actuator,
                "latency_ms": round((t_actuator - t_sensor) * 1000, 3),
                "decision_ms": row["decision_ms"],
                "broker": row["broker"],
                "rx_ts": row["rx_ts"],
            },
        )


def read_field_messages(run_dir: Path, run_id: str, arch: str, brokers: Sequence[str] = RAW_BROKERS) -> FieldMessages:
    messages = FieldMessages(arch)
    order = sorted(brokers, key=lambda name: name != primary_broker(arch))
    for broker in order:
        for rx_ts, topic, payload in _records(raw_file(run_dir, broker)):
            try:
                kind, _key = schema.split_topic(topic, "agri")
                if kind == "cmd":
                    continue
                message = schema.parse(kind, payload)
            except schema.InvalidMessage as error:
                messages.rejected[error.reason] = messages.rejected.get(error.reason, 0) + 1
                continue
            base = {**message, "run_id": run_id, "broker": broker, "rx_ts": rx_ts}
            if kind == "status":
                messages.status.add(f"{message['node']}|{message['ts']}|{message.get('event', '')}|{message.get('target', '')}", base)
            elif kind == "results":
                if message["arch"] != arch:
                    messages.wrong_arch += 1
                else:
                    messages.results.add(message["msg_id"], _result_row(run_id, message, broker, rx_ts))
            elif kind == "anomaly":
                messages.anomaly.add(f"{message['device_id']}|{message['msg_id']}", base)
            elif kind == "sensor":
                row = {**base, "sensor_faults": FAULT_SEPARATOR.join(message.get("sensor_faults", []))}
                if "stimulus" in message:
                    row["stimulus"] = str(message["stimulus"]).lower()
                messages.readings.add(f"{message['device_id']}|{message['msg_id']}", row)
            elif kind == "actuator":
                messages.actuators.add(f"{message['device_id']}|{message['msg_id']}|{message['action']}", base)
            elif kind == "power":
                messages.power.add(f"{message['device_id']}|{message['msg_id']}", {**base, "tls": str(message["tls"]).lower()})
    if arch == "edge":
        _join_edge_results(run_id, messages)
    for rows in (messages.results, messages.readings, messages.actuators, messages.power, messages.status):
        rows.sort()
    return messages


def firmware_check(messages: FieldMessages, arch: str, tls: bool) -> dict[str, Any]:
    energy_arch = sorted({row["arch"] for row in messages.power.rows if row["device_id"] == ENERGY_NODE})
    energy_tls = sorted({row["tls"] == "true" for row in messages.power.rows if row["device_id"] == ENERGY_NODE})
    climate_arch = sorted({row["arch"] for row in messages.readings.rows if row["device_id"] == CLIMATE_NODE})
    problems = []
    if energy_arch and energy_arch != [arch]:
        problems.append(f"n1 reports arch {energy_arch}, planned {arch}")
    if energy_tls and energy_tls != [tls]:
        problems.append(f"n1 reports tls {energy_tls}, planned {tls}")
    if climate_arch and climate_arch != [arch]:
        problems.append(f"n2 reports arch {climate_arch}, planned {arch}")
    wifi_ps = {}
    for node in FIELD_NODES:
        beats = sorted((row for row in messages.status.rows if row["node"] == node and "event" not in row), key=lambda row: float(row["ts"]))
        wifi_ps[f"{node}_wifi_ps"] = beats[0].get("wifi_ps") if beats else None
    missing = []
    if not energy_arch:
        missing.append("no agri/power/n1")
    if not climate_arch:
        missing.append("no agri/sensors/n2")
    return {
        "status": "fail" if problems else "missing" if missing else "pass",
        "expected_arch": arch,
        "expected_tls": tls,
        "n1_arch": energy_arch,
        "n1_tls": energy_tls,
        "n2_arch": climate_arch,
        "n2_tls_checked": False,
        **wifi_ps,
        "detail": "; ".join(problems + missing),
    }


def config_check(messages: FieldMessages, cfgs: Mapping[str, str | None], arch: str, tls: bool, start: float, end: float) -> dict[str, Any]:
    problems = []
    heartbeats = {}
    for device in (ENERGY_NODE, CLIMATE_NODE):
        beats = [row for row in messages.status.rows if row["node"] == device and "event" not in row and start <= float(row["ts"]) <= end]
        heartbeats[device] = len(beats)
        wrong_cfg = sorted({str(row.get("cfg")) for row in beats if row.get("cfg") != cfgs.get(device)})
        if wrong_cfg:
            problems.append(f"{device} heartbeats carry cfg {wrong_cfg}, published {cfgs.get(device)}")
        wrong_arch = sorted({str(row.get("arch")) for row in beats if row.get("arch") != arch})
        if wrong_arch:
            problems.append(f"{device} heartbeats report arch {wrong_arch}, planned {arch}")
        wrong_tls = sorted({str(row.get("tls")) for row in beats if row.get("tls") is not tls})
        if wrong_tls:
            problems.append(f"{device} heartbeats report tls {wrong_tls}, planned {tls}")
    readings = [row for row in messages.readings.rows if row["device_id"] == ENERGY_NODE and start <= float(row["ts"]) <= end]
    plain = sum(1 for row in readings if row.get("stimulus") != "true")
    if plain:
        problems.append(f"{ENERGY_NODE} sent {plain} readings without the stimulus")
    missing = [f"no heartbeat from {device} in the window" for device, count in heartbeats.items() if count == 0]
    return {
        "status": "fail" if problems else "missing" if missing else "pass",
        "cfg": dict(cfgs),
        "heartbeats": heartbeats,
        "stimulus_readings": len(readings) - plain,
        "detail": "; ".join(problems + missing),
    }


def _sequence_estimate(messages: FieldMessages, device: str, start: float, end: float) -> int:
    per_boot: dict[str, dict[str, set[int]]] = {}
    for kind, rows in (("reading", messages.readings.rows), ("other", messages.power.rows), ("other", messages.actuators.rows)):
        for row in rows:
            parts = id_parts(row["msg_id"])
            if row["device_id"] != device or not parts["seq"] or not start <= float(row["ts"]) <= end:
                continue
            if kind == "other" and rows is messages.actuators.rows and parts["cause"] == RULE_CAUSE:
                continue
            per_boot.setdefault(parts["boot"], {"reading": set(), "other": set()})[kind].add(int(parts["seq"]))
    total = 0
    for sets in per_boot.values():
        everything = sets["reading"] | sets["other"]
        total += max(everything) - min(everything) + 1 - len(sets["other"] - sets["reading"])
    return total


def expected_readings(messages: FieldMessages, arch: str, start: float, end: float) -> dict[str, int]:
    window_s = end - start
    expected = {}
    for device, interval in READING_INTERVAL_S.items():
        cadence = EDGE_SUMMARY_S if arch == "edge" else interval
        expected[device] = max(int(window_s // cadence), _sequence_estimate(messages, device, start, end))
    return expected


def fault_events(run_id: str, messages: FieldMessages, fault: str, start: float | None, end: float | None) -> list[dict[str, Any]]:
    events = [
        {"run_id": run_id, "ts": row["ts"], "node": row["node"], "event": row["event"], "target": row["target"]}
        for row in messages.status.rows
        if row.get("event") and row.get("target")
    ]
    if fault == "wan":
        for row in messages.status.rows:
            if row["node"] == "fieldfog":
                events.append({"run_id": run_id, "ts": row["ts"], "node": "fieldfog", "event": f"wan_{row['wan_state']}", "target": "hub"})
        if messages.arch == "cloud" and end is not None:
            arrivals = [row["rx_ts"] for rows in (messages.readings, messages.power) for row in rows.rows if row["broker"] == "cloud" and row["rx_ts"] >= end]
            if arrivals:
                events = [event for event in events if event["event"] != "wan_up"]
                events.append({"run_id": run_id, "ts": min(arrivals), "node": "gateway-hub", "event": "wan_up", "target": "hub"})
    elif fault == "hub" and start is not None and end is not None:
        lost = [row["ts"] for row in messages.actuators.rows if row["device_id"] == ENERGY_NODE and id_parts(row["msg_id"])["cause"] == LINK_LOST_SUFFIX and row["ts"] >= start]
        if lost:
            events.append({"run_id": run_id, "ts": min(lost), "node": ENERGY_NODE, "event": "link_lost", "target": "hub"})
        back = [row["rx_ts"] for row in messages.status.rows if row["node"] == ENERGY_NODE and row["rx_ts"] >= end]
        if back:
            events.append({"run_id": run_id, "ts": min(back), "node": ENERGY_NODE, "event": "link_back", "target": "hub"})
    events.sort(key=lambda event: float(event["ts"]))
    return events


def write_f1_files(run_dir: Path, messages: FieldMessages) -> None:
    write_csv(run_dir / "power.csv", POWER_COLUMNS, messages.power.rows)
    write_csv(run_dir / "results.csv", RESULT_COLUMNS, messages.results.rows)
    write_csv(run_dir / "readings.csv", READING_COLUMNS, messages.readings.rows)


def write_f2_files(run_dir: Path, run_id: str, messages: FieldMessages, record: Mapping[str, Any]) -> None:
    write_csv(run_dir / "actuator.csv", ACTUATOR_COLUMNS, messages.actuators.rows)
    write_csv(run_dir / "events.csv", EVENT_COLUMNS, fault_events(run_id, messages, record["fault"], record["down_ts"], record["up_ts"]))
    write_csv(run_dir / "readings.csv", READING_COLUMNS, messages.readings.rows)
