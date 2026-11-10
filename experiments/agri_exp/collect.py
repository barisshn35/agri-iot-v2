from __future__ import annotations

import csv
import gzip
import io
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from agri_common import schema

from .capture import raw_file

RESULT_COLUMNS = ["run_id", "msg_id", "arch", "profile", "devices", "t_sensor", "t_decision", "t_actuator", "latency_ms", "decision_ms", "broker", "rx_ts"]
ANOMALY_COLUMNS = ["run_id", "msg_id", "device_id", "ts", "score", "is_anomaly", "broker", "rx_ts"]
READING_COLUMNS = ["run_id", "msg_id", "device_id", "ts", "broker", "rx_ts"]
LABEL_COLUMNS = ["run_id", "device_id", "ts", "seq", "kind", "field", "episode"]
ROUTER_COLUMNS = ["run_id", "phase", "ts", "iface", "tx_bytes", "rx_bytes"]
RESOURCE_COLUMNS = ["run_id", "series", "vm", "service", "ts", "value"]
SERVICE_METRIC_COLUMNS = ["run_id", "phase", "ts", "job", "vm", "metric", "labels", "value"]
OUTAGE_COLUMNS = ["run_id", "requested_s", "mode", "down_ts", "up_ts", "duration_s", "exit_code"]
INDEX_COLUMNS = [
    "run_id", "experiment", "rep", "seed", "arch", "profile", "devices", "interval_s", "outage_s",
    "store_forward", "status", "window_start", "window_end", "results", "gaps", "warnings",
]
CHRONY_TARGET_MS = 1.0
LOCAL_REFERENCE_ID = "7F7F0101"
WAN_LINE = re.compile(r'^agri_wan_(tx|rx)_bytes_total\{iface="(wan-[ab])"\}\s+(\d+)\s*$')
OUTAGE_LINE = re.compile(r"^wan_state=(down|up) ts=(\d+(?:\.\d+)?)\s*$")
TABLE_VMS = ("edge", "fog", "cloud")
ROUTER_EXITS = 2
NETEM_LINE = re.compile(r"^qdisc netem \S+ dev (\S+) (.*)$")
TIME_VALUE = r"(\d+(?:\.\d+)?)(us|ms|s)"
NETEM_DELAY = re.compile(rf"\bdelay\s+{TIME_VALUE}(?:\s+{TIME_VALUE})?")
NETEM_LOSS = re.compile(r"\bloss\s+(?:random\s+)?(\d+(?:\.\d+)?)%")
NETEM_RATE = re.compile(r"\brate\s+(\d+(?:\.\d+)?)([KMG]?)bit\b", re.IGNORECASE)
TIME_MS = {"us": 0.001, "ms": 1.0, "s": 1000.0}
RATE_KBIT = {"": 0.001, "K": 1.0, "M": 1000.0, "G": 1000000.0}


def write_csv(path: Path, columns: Sequence[str], rows: Iterable[Mapping[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(columns), extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
    os.replace(temporary, path)


def update_index(path: Path, row: Mapping[str, Any]) -> None:
    rows: list[dict[str, Any]] = []
    if path.exists():
        with path.open(encoding="utf-8", newline="") as stream:
            rows = [existing for existing in csv.DictReader(stream) if existing["run_id"] != row["run_id"]]
    rows.append(dict(row))
    temporary = path.with_suffix(".csv.tmp")
    write_csv(temporary, INDEX_COLUMNS, rows)
    os.replace(temporary, path)


def load_placement(path: Path) -> dict[tuple[str, str], list[str]]:
    table: dict[tuple[str, str], list[str]] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        columns = line.split("\t")
        if len(columns) != 3:
            raise ValueError(f"{path}: bad row {line!r}")
        placement, vm, services = columns
        if vm in TABLE_VMS:
            table[(placement, vm)] = services.split()
    return table


def expected_services(arch: str, edges: Sequence[str], table: Mapping[tuple[str, str], list[str]]) -> list[tuple[str, str]]:
    expected = []
    for vm in ("cloud", "fog", *edges):
        role = vm if vm in ("cloud", "fog") else "edge"
        if (arch, role) not in table:
            raise ValueError(f"placement table has no row for {arch} and {role}")
        expected.extend((vm, service) for service in table[(arch, role)])
    return expected


def parse_chrony(text: str) -> dict[str, Any] | None:
    for row in csv.reader(io.StringIO(text.strip())):
        if len(row) < 14:
            continue
        try:
            stratum = int(row[2])
            system_s = float(row[4])
            last_s = float(row[5])
            rms_s = float(row[6])
            root_delay = float(row[10])
            root_dispersion = float(row[11])
        except ValueError:
            continue
        leap = row[13].strip()
        return {
            "reference_id": row[0],
            "reference": row[1],
            "stratum": stratum,
            "offset_ms": system_s * 1000,
            "last_offset_ms": last_s * 1000,
            "rms_offset_ms": rms_s * 1000,
            "max_error_ms": (abs(system_s) + root_dispersion + root_delay / 2) * 1000,
            "leap": leap,
            "ok": stratum < 16 and leap == "Normal" and abs(system_s) * 1000 < CHRONY_TARGET_MS,
        }
    return None


def parse_chrony_sources(text: str) -> dict[str, dict[str, Any]]:
    sources: dict[str, dict[str, Any]] = {}
    for row in csv.reader(io.StringIO(text.strip())):
        if len(row) != 10 or len(row[0]) != 1:
            continue
        try:
            stratum = int(row[3])
            reach = int(row[5])
            adjusted_s = float(row[7])
            error_s = float(row[9])
        except ValueError:
            continue
        sources[row[2]] = {"state": row[1], "stratum": stratum, "reach": reach, "offset_ms": adjusted_s * 1000, "error_ms": error_s * 1000}
    return sources


def clock_against_reference(text: str, reference: str, is_reference: bool) -> dict[str, Any] | None:
    tracking = parse_chrony(text)
    if tracking is None:
        return None
    synchronised = tracking["stratum"] < 16 and tracking["leap"] == "Normal"
    entry = {
        "reference_id": tracking["reference_id"],
        "reference": tracking["reference"],
        "stratum": tracking["stratum"],
        "leap": tracking["leap"],
        "system_offset_ms": tracking["offset_ms"],
        "last_offset_ms": tracking["last_offset_ms"],
        "rms_offset_ms": tracking["rms_offset_ms"],
        "max_error_ms": tracking["max_error_ms"],
    }
    if is_reference:
        local = tracking["reference_id"].upper() == LOCAL_REFERENCE_ID
        entry.update(basis="reference", offset_ms=0.0, source=None, local_reference=local, ok=synchronised)
        return entry
    source = parse_chrony_sources(text).get(reference)
    tracks = tracking["reference"] == reference and source is not None and source["state"] == "*"
    offset = source["offset_ms"] if source is not None else None
    entry.update(
        basis="source",
        offset_ms=offset,
        source=source,
        tracks_reference=tracks,
        ok=synchronised and tracks and offset is not None and abs(offset) < CHRONY_TARGET_MS,
    )
    return entry


def _time_ms(number: str, unit: str) -> float:
    return float(number) * TIME_MS[unit]


def _conf_time(text: str) -> float:
    if text == "-":
        return 0.0
    match = re.fullmatch(TIME_VALUE, text)
    if not match:
        raise ValueError(f"bad time {text!r}")
    return _time_ms(match.group(1), match.group(2))


def _conf_rate(text: str) -> float | None:
    if text == "-":
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([kmg]?)bit", text)
    if not match:
        raise ValueError(f"bad rate {text!r}")
    return float(match.group(1)) * RATE_KBIT[match.group(2).upper()]


def load_profiles(path: Path) -> dict[str, dict[str, Any]]:
    profiles: dict[str, dict[str, Any]] = {}
    aliases: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if not fields:
            continue
        if fields[0] == "alias" and len(fields) == 3:
            aliases[fields[1]] = fields[2]
            continue
        if len(fields) != 6:
            raise ValueError(f"{path}: bad row {line!r}")
        name, delay, jitter, _distribution, loss, rate = fields
        profiles[name] = {
            "delay_ms": _conf_time(delay),
            "jitter_ms": _conf_time(jitter),
            "loss_pct": 0.0 if loss == "-" else float(loss.rstrip("%")),
            "rate_kbit": _conf_rate(rate),
        }
    for alias, target in aliases.items():
        profiles[alias] = profiles[target]
    return profiles


def parse_netem(text: str) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        match = NETEM_LINE.match(line.strip())
        if not match:
            continue
        options = match.group(2)
        delay = NETEM_DELAY.search(options)
        loss = NETEM_LOSS.search(options)
        rate = NETEM_RATE.search(options)
        found[match.group(1)] = {
            "delay_ms": _time_ms(delay.group(1), delay.group(2)) if delay else 0.0,
            "jitter_ms": _time_ms(delay.group(3), delay.group(4)) if delay and delay.group(3) else 0.0,
            "loss_pct": float(loss.group(1)) if loss else 0.0,
            "rate_kbit": float(rate.group(1)) * RATE_KBIT[rate.group(2).upper()] if rate else None,
        }
    return found


def _close(observed: float | None, wanted: float | None) -> bool:
    if observed is None or wanted is None:
        return observed is None and wanted is None
    return abs(observed - wanted) <= max(0.01, abs(wanted) * 0.01)


def check_profile(profile: str, answer: Any, profiles_conf: Path) -> dict[str, str]:
    try:
        wanted = load_profiles(profiles_conf)[profile]
    except (OSError, ValueError, KeyError) as error:
        return {"status": "fail", "detail": f"expected profile {profile} unknown: {type(error).__name__}: {error}"}
    if answer.rc != 0:
        return {"status": "fail", "detail": f"tc qdisc show failed with exit {answer.rc}: {answer.stderr.strip()[:200]}"}
    active = parse_netem(answer.stdout)
    if len(active) != ROUTER_EXITS:
        return {"status": "fail", "detail": f"profile {profile}: expected netem on {ROUTER_EXITS} exits, found {sorted(active) or 'none'}"}
    problems = []
    for device, observed in sorted(active.items()):
        for key, value in wanted.items():
            if not _close(observed[key], value):
                problems.append(f"{device} {key} {observed[key]}, expected {value}")
    if problems:
        return {"status": "fail", "detail": f"profile {profile}: " + "; ".join(problems)}
    values = ", ".join(f"{key} {value}" for key, value in wanted.items())
    return {"status": "pass", "detail": f"profile {profile} on {', '.join(sorted(active))}: {values}. tc does not show the distribution"}


def parse_git_head(text: str) -> dict[str, Any]:
    parts = text.strip().split()
    if parts and re.fullmatch(r"[0-9a-f]{40}", parts[0]):
        return {"commit": parts[0], "date": parts[1] if len(parts) > 1 else None}
    return {"commit": None, "date": None}


def parse_outage_stdout(text: str) -> dict[str, float | None]:
    times: dict[str, float | None] = {"down": None, "up": None}
    for line in text.splitlines():
        match = OUTAGE_LINE.match(line.strip())
        if match:
            times[match.group(1)] = float(match.group(2))
    return {"down_ts": times["down"], "up_ts": times["up"]}


def parse_wan_counters(text: str) -> dict[str, dict[str, int]]:
    counters: dict[str, dict[str, int]] = {}
    for line in text.splitlines():
        match = WAN_LINE.match(line.strip())
        if match:
            counters.setdefault(match.group(2), {})[f"{match.group(1)}_bytes"] = int(match.group(3))
    complete = {iface: values for iface, values in counters.items() if set(values) == {"tx_bytes", "rx_bytes"}}
    return complete if set(complete) == {"wan-a", "wan-b"} else {}


def router_rows(run_id: str, phase: str, ts: float, counters: Mapping[str, Mapping[str, int]]) -> list[dict[str, Any]]:
    return [{"run_id": run_id, "phase": phase, "ts": ts, "iface": iface, **values} for iface, values in sorted(counters.items())]


def router_deltas(start: Mapping[str, Mapping[str, int]], end: Mapping[str, Mapping[str, int]]) -> dict[str, dict[str, int]]:
    return {
        iface: {key: end[iface][key] - start[iface][key] for key in ("tx_bytes", "rx_bytes")}
        for iface in sorted(set(start) & set(end))
    }


def parse_labels(text: str) -> list[dict[str, str]] | None:
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines or lines[0].strip().split(",") != LABEL_COLUMNS:
        return None
    return [{key: row.get(key, "") for key in LABEL_COLUMNS} for row in csv.DictReader(lines)]


def merge_labels(run_dir: Path, run_id: str, answers: Mapping[str, Any], warnings: list[str]) -> dict[str, Any]:
    edges: dict[str, dict[str, Any]] = {}
    merged: list[dict[str, str]] = []
    for vm, answer in answers.items():
        rows = parse_labels(answer.stdout) if answer.rc == 0 else None
        if rows is None:
            edges[vm] = {"found": False, "rows": 0, "stale_rows": 0}
            continue
        fresh = [row for row in rows if row["run_id"] == run_id]
        stale = len(rows) - len(fresh)
        edges[vm] = {"found": True, "rows": len(fresh), "stale_rows": stale}
        merged.extend(fresh)
        if stale:
            warnings.append(f"labels: {stale} rows on {vm} belong to another run and were dropped")
    missing = sorted(vm for vm, entry in edges.items() if not entry["found"])
    merged.sort(key=lambda row: (float(row["ts"]), row["device_id"], int(row["seq"])))
    target = "partial-labels.csv" if missing else "labels.csv"
    write_csv(run_dir / target, LABEL_COLUMNS, merged)
    if missing:
        warnings.append(f"labels: no labels.csv from {', '.join(missing)}, wrote partial-labels.csv")
    return {"file": target, "rows": len(merged), "missing_edges": missing, "edges": edges}


def _records(path: Path) -> Iterator[tuple[float, str, str]]:
    if not path.exists():
        return
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                record = json.loads(line)
                yield float(record["rx_ts"]), str(record["topic"]), str(record["payload"])
            except (ValueError, KeyError, TypeError):
                continue


def results_broker(arch: str) -> str:
    return "cloud" if arch == "cloud" else "fog"


class _Derived:
    def __init__(self, columns: Sequence[str], path: Path):
        self.stream = path.open("w", encoding="utf-8", newline="")
        self.writer = csv.DictWriter(self.stream, fieldnames=list(columns), extrasaction="ignore", lineterminator="\n")
        self.writer.writeheader()
        self.seen: set[str] = set()
        self.rows = 0
        self.duplicates = 0
        self.per_broker: dict[str, int] = {}

    def add(self, key: str, row: Mapping[str, Any]) -> None:
        if key in self.seen:
            self.duplicates += 1
            return
        self.seen.add(key)
        self.rows += 1
        broker = str(row["broker"])
        self.per_broker[broker] = self.per_broker.get(broker, 0) + 1
        self.writer.writerow(row)

    def info(self) -> dict[str, Any]:
        return {"rows": self.rows, "duplicates": self.duplicates, "per_broker": self.per_broker}

    def close(self) -> None:
        self.stream.close()


def derive_messages(run_dir: Path, run_id: str, arch: str, has_outage: bool, brokers: Sequence[str]) -> dict[str, Any]:
    primary = results_broker(arch)
    order = sorted(brokers, key=lambda name: name != primary)
    results = _Derived(RESULT_COLUMNS, run_dir / "results.csv")
    anomaly = _Derived(ANOMALY_COLUMNS, run_dir / "anomaly.csv")
    readings = _Derived(READING_COLUMNS, run_dir / "readings.csv") if has_outage else None
    rejected: dict[str, int] = {}
    foreign = 0
    wrong_arch = 0
    prefix = f"{run_id}."
    try:
        for broker in order:
            for rx_ts, topic, payload in _records(raw_file(run_dir, broker)):
                try:
                    kind, _key = schema.split_topic(topic, "agri")
                    if kind not in ("results", "anomaly", "sensor") or (kind == "sensor" and readings is None):
                        continue
                    message = schema.parse(kind, payload)
                except schema.InvalidMessage as error:
                    rejected[error.reason] = rejected.get(error.reason, 0) + 1
                    continue
                if not str(message["msg_id"]).startswith(prefix):
                    foreign += 1
                    continue
                base = {**message, "run_id": run_id, "broker": broker, "rx_ts": rx_ts}
                if kind == "results":
                    if message["arch"] != arch:
                        wrong_arch += 1
                        continue
                    base["latency_ms"] = round((message["t_actuator"] - message["t_sensor"]) * 1000, 3)
                    base["decision_ms"] = round((message["t_decision"] - message["t_sensor"]) * 1000, 3)
                    results.add(message["msg_id"], base)
                elif kind == "anomaly":
                    anomaly.add(f"{message['device_id']}|{message['msg_id']}", base)
                else:
                    readings.add(f"{message['device_id']}|{message['msg_id']}", base)
    finally:
        results.close()
        anomaly.close()
        if readings is not None:
            readings.close()
    return {
        "primary_broker": primary,
        "results": results.info(),
        "anomaly": anomaly.info(),
        "readings": readings.info() if readings is not None else None,
        "rejected": rejected,
        "foreign_run": foreign,
        "wrong_arch": wrong_arch,
    }


def compress_raw(run_dir: Path, brokers: Sequence[str]) -> list[str]:
    done = []
    for broker in brokers:
        source = raw_file(run_dir, broker)
        if not source.exists():
            continue
        target = source.with_suffix(".jsonl.gz")
        with source.open("rb") as reader, target.open("wb") as sink:
            with gzip.GzipFile(filename="", mode="wb", fileobj=sink, mtime=0) as writer:
                shutil.copyfileobj(reader, writer)
        source.unlink()
        done.append(target.name)
    return done
