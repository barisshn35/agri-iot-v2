from __future__ import annotations

import csv
import gzip
import io
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from agri_common import schema
from agri_common import sync as sync_messages

from .capture import raw_file

RESULT_COLUMNS = ["run_id", "msg_id", "arch", "profile", "devices", "t_sensor", "t_decision", "t_actuator", "latency_ms", "decision_ms", "broker", "rx_ts"]
ANOMALY_COLUMNS = ["run_id", "msg_id", "device_id", "ts", "score", "is_anomaly", "broker", "rx_ts"]
READING_COLUMNS = ["run_id", "msg_id", "device_id", "ts", "broker", "rx_ts"]
LABEL_COLUMNS = ["run_id", "device_id", "ts", "seq", "kind", "field", "episode"]
ROUTER_COLUMNS = ["run_id", "phase", "ts", "iface", "tx_bytes", "rx_bytes"]
RESOURCE_COLUMNS = ["run_id", "series", "vm", "service", "ts", "value"]
SERVICE_METRIC_COLUMNS = ["run_id", "phase", "ts", "job", "vm", "metric", "labels", "value"]
SYNC_COLUMNS = ["run_id", "msg_id", "kind", "event", "device_id", "ts", "window_start", "window_end", "payload_bytes", "rx_ts"]
OUTAGE_COLUMNS = ["run_id", "requested_s", "mode", "down_ts", "up_ts", "duration_s", "exit_code"]
INDEX_COLUMNS = [
    "run_id", "experiment", "rep", "seed", "arch", "profile", "devices", "interval_s", "outage_s",
    "store_forward", "status", "window_start", "window_end", "results", "gaps", "warnings",
]
CHRONY_TARGET_MS = 1.0
LOCAL_REFERENCE_ID = "7F7F0101"
REFERENCE_STRATUM = 8
JUMP_TOLERANCE_S = 64.0
WAN_LINE = re.compile(r'^agri_wan_(tx|rx)_bytes_total\{iface="(wan-[ab])"\}\s+(\d+)\s*$')
OUTAGE_LINE = re.compile(r"^wan_state=(down|up) ts=(\d+(?:\.\d+)?)\s*$")
TABLE_VMS = ("edge", "fog", "cloud")
SYNC_PREFIX = f"{sync_messages.ROOT}/"
ROUTER_EXITS = 2
NETEM_DEFAULT_LIMIT = 1000
NETEM_VALUES = {"delay": ("delay", "jitter"), "loss-random": ("loss",), "rate": ("rate",)}
NETEM_IGNORED = ("seed",)
TRACKING_LOG = "/var/log/chrony/tracking.log"
TRACKING_MISSING = "NO_TRACKING_LOG"
TRACKING_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(\S+)\s+(\d+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S)\s+(\d+)\s+(\S+)")
TIME_VALUE = r"(\d+(?:\.\d+)?)(us|ms|s)"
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


def expected_services(
    arch: str,
    edges: Sequence[str],
    table: Mapping[tuple[str, str], list[str]],
    extra: Mapping[tuple[str, str], list[str]] | None = None,
) -> list[tuple[str, str]]:
    expected = []
    for vm in ("cloud", "fog", *edges):
        role = vm if vm in ("cloud", "fog") else "edge"
        if (arch, role) not in table:
            raise ValueError(f"placement table has no row for {arch} and {role}")
        services = list(table[(arch, role)])
        services.extend(service for service in (extra or {}).get((arch, role), []) if service not in services)
        expected.extend((vm, service) for service in services)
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
    stats = parse_chrony_sourcestats(text).get(reference)
    tracks = tracking["reference"] == reference and source is not None and source["state"] == "*"
    offset = stats["offset_ms"] if stats is not None else None
    entry.update(
        basis="sourcestats",
        offset_ms=offset,
        std_dev_ms=stats["std_dev_ms"] if stats is not None else None,
        last_sample_ms=source["offset_ms"] if source is not None else None,
        source=source,
        sourcestats=stats,
        tracks_reference=tracks,
        ok=synchronised and tracks and offset is not None and abs(offset) < CHRONY_TARGET_MS and abs(tracking["offset_ms"]) < CHRONY_TARGET_MS,
    )
    return entry


def parse_chrony_sourcestats(text: str) -> dict[str, dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    for row in csv.reader(io.StringIO(text.strip())):
        if len(row) != 8:
            continue
        try:
            samples = int(row[1])
            span_s = float(row[3])
            offset_s = float(row[6])
            std_dev_s = float(row[7])
        except ValueError:
            continue
        stats[row[0]] = {"samples": samples, "span_s": span_s, "offset_ms": offset_s * 1000, "std_dev_ms": std_dev_s * 1000}
    return stats


def timestamp_path(arch: str, edges: Sequence[str], table: Any, has_outage: bool) -> list[str]:
    hosts = {vm for vm, service in expected_services(arch, edges, table) if service == "decision"}
    path = [*edges, *sorted(hosts - set(edges))]
    if has_outage:
        path.extend(["router", "monitoring"])
    return path


def parse_tracking_log(text: str, start: float, end: float) -> list[dict[str, Any]]:
    updates = []
    for line in text.splitlines():
        match = TRACKING_LINE.match(line.strip())
        if not match:
            continue
        try:
            moment = datetime.strptime(match[1], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
            entry = {"at": moment, "reference": match[2], "stratum": int(match[3]), "offset_s": float(match[6]), "leap": match[7], "offset_sd_s": float(match[9])}
        except ValueError:
            continue
        if int(start) <= moment <= end:
            updates.append(entry)
    return updates


def tracking_summary(updates: Sequence[Mapping[str, Any]], threshold_ms: float = CHRONY_TARGET_MS) -> dict[str, Any]:
    over = [update["at"] for update in updates if abs(update["offset_s"]) * 1000 >= threshold_ms]
    return {
        "updates": len(updates),
        "references": sorted({update["reference"] for update in updates}),
        "max_abs_offset_ms": round(max(abs(update["offset_s"]) for update in updates) * 1000, 4) if updates else None,
        "max_offset_sd_ms": round(max(update["offset_sd_s"] for update in updates) * 1000, 4) if updates else None,
        "over_threshold_from": min(over) if over else None,
        "over_threshold_to": max(over) if over else None,
    }


def jump_suspicion(intervals: Mapping[str, tuple[float, float]], tolerance_s: float = JUMP_TOLERANCE_S) -> dict[str, Any]:
    result: dict[str, Any] = {"reference_jump_suspected": False, "vm_jump_suspected": None}
    if len(intervals) == 1:
        result["vm_jump_suspected"] = next(iter(intervals))
    elif len(intervals) > 1:
        latest_start = max(start for start, _ in intervals.values())
        earliest_end = min(end for _, end in intervals.values())
        result["reference_jump_suspected"] = latest_start <= earliest_end + tolerance_s
    return result


def reference_problems(entry: Mapping[str, Any]) -> list[str]:
    problems = []
    if str(entry["reference_id"]).upper() != LOCAL_REFERENCE_ID:
        problems.append(f"reference ID {entry['reference_id']} ({entry['reference']}), not {LOCAL_REFERENCE_ID} (LOCL)")
    if entry["stratum"] != REFERENCE_STRATUM:
        problems.append(f"stratum {entry['stratum']}, not {REFERENCE_STRATUM}")
    if entry["leap"] != "Normal":
        problems.append(f"leap {entry['leap']}, not Normal")
    return problems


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
        name, delay, jitter, distribution, loss, rate = fields
        profiles[name] = {
            "name": name,
            "delay_ms": _conf_time(delay),
            "jitter_ms": _conf_time(jitter),
            "distribution": None if distribution == "-" else distribution,
            "loss_pct": 0.0 if loss == "-" else float(loss.rstrip("%")),
            "rate_kbit": _conf_rate(rate),
            "limit": NETEM_DEFAULT_LIMIT,
        }
    for alias, target in aliases.items():
        profiles[alias] = profiles[target]
    return profiles


def _zero(value: Any) -> bool:
    return value in (None, 0, 0.0, False, "")


def _nonzero(prefix: str, value: Any) -> list[str]:
    if isinstance(value, Mapping):
        return [item for key in sorted(value) for item in _nonzero(f"{prefix} {key}", value[key])]
    if isinstance(value, list):
        return [item for index, entry in enumerate(value) for item in _nonzero(f"{prefix} {index}", entry)]
    return [] if _zero(value) else [f"{prefix} {value}"]


def netem_observed(root: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    options = root.get("options") or {}
    extras: list[str] = []
    for key in sorted(options):
        if key in NETEM_IGNORED or key == "limit":
            continue
        value = options[key]
        kept = NETEM_VALUES.get(key) or ()
        if isinstance(value, Mapping) and kept:
            value = {name: entry for name, entry in value.items() if name not in kept}
        extras.extend(_nonzero(key, value))
    delay = options.get("delay") or {}
    loss = options.get("loss-random") or {}
    rate = options.get("rate") or {}
    observed = {
        "delay_ms": float(delay.get("delay") or 0.0) * 1000,
        "jitter_ms": float(delay.get("jitter") or 0.0) * 1000,
        "loss_pct": float(loss.get("loss") or 0.0) * 100,
        "rate_kbit": float(rate["rate"]) * 8 / 1000 if rate.get("rate") else None,
        "limit": options.get("limit"),
    }
    return observed, extras


def _close(observed: float | None, wanted: float | None) -> bool:
    if observed is None or wanted is None:
        return observed is None and wanted is None
    return abs(observed - wanted) <= max(0.001, abs(wanted) * 0.001)


def check_profile(profile: str, answer: Any, profiles_conf: Path) -> dict[str, Any]:
    try:
        wanted = load_profiles(profiles_conf)[profile]
    except (OSError, ValueError, KeyError) as error:
        return {"status": "fail", "detail": f"expected profile {profile} unknown: {type(error).__name__}: {error}"}
    if answer.rc != 0:
        return {"status": "fail", "detail": f"wan-profile.sh --status failed with exit {answer.rc}: {answer.stderr.strip()[:200]}"}
    try:
        status = json.loads(answer.stdout)
    except ValueError as error:
        return {"status": "fail", "detail": f"wan-profile.sh --status is not JSON: {error}"}
    if not isinstance(status, dict) or len(status) != ROUTER_EXITS:
        found = sorted(status) if isinstance(status, dict) else type(status).__name__
        return {"status": "fail", "detail": f"profile {profile}: expected {ROUTER_EXITS} exits, found {found}"}
    problems: list[str] = []
    exits: dict[str, Any] = {}
    for device, entry in sorted(status.items()):
        roots = [item for item in (entry.get("qdisc") or []) if item.get("root")]
        if len(roots) != 1 or roots[0].get("kind") != "netem":
            problems.append(f"{device} root qdisc {roots[0].get('kind') if roots else 'missing'}, expected netem")
            continue
        root = roots[0]
        observed, extras = netem_observed(root)
        record = str(entry.get("record") or "").split()
        handle, recorded_profile, recorded_distribution = (record + ["", "", ""])[:3]
        observed["distribution"] = None if recorded_distribution in ("", "-") else recorded_distribution
        exits[device] = {**observed, "handle": root.get("handle"), "record": " ".join(record)}
        for key in ("delay_ms", "jitter_ms", "loss_pct", "rate_kbit"):
            if not _close(observed[key], wanted[key]):
                problems.append(f"{device} {key} {observed[key]}, expected {wanted[key]}")
        if observed["limit"] != wanted["limit"]:
            problems.append(f"{device} limit {observed['limit']}, expected {wanted['limit']}")
        if not record:
            problems.append(f"{device} no record of the last add, distribution unknown")
        elif handle != root.get("handle"):
            problems.append(f"{device} qdisc {root.get('handle')} is not the one added last ({handle}), distribution unknown")
        elif recorded_profile != wanted["name"]:
            problems.append(f"{device} added as {recorded_profile}, expected {wanted['name']}")
        elif observed["distribution"] != wanted["distribution"]:
            problems.append(f"{device} distribution {observed['distribution']}, expected {wanted['distribution']}")
        problems.extend(f"{device} unexpected {extra}" for extra in extras)
    if problems:
        return {"status": "fail", "detail": f"profile {profile}: " + "; ".join(problems), "exits": exits}
    values = ", ".join(f"{key} {wanted[key]}" for key in ("delay_ms", "jitter_ms", "distribution", "loss_pct", "rate_kbit", "limit"))
    return {"status": "pass", "detail": f"profile {profile} on {', '.join(sorted(status))}: {values}", "exits": exits}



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
                if topic.startswith(SYNC_PREFIX):
                    continue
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


def derive_sync(run_dir: Path, run_id: str, broker: str = "cloud") -> dict[str, Any]:
    seen: set[str] = set()
    rows = []
    stats: dict[str, Any] = {"rows": 0, "duplicates": 0, "invalid": 0, "events": 0, "summaries": 0, "rx_ts": []}
    for rx_ts, topic, payload in _records(raw_file(run_dir, broker)):
        if not topic.startswith(SYNC_PREFIX):
            continue
        data = payload.encode("utf-8")
        try:
            kind, device_id = sync_messages.split_topic(topic)
            message = sync_messages.parse(kind, device_id, data)
        except schema.InvalidMessage:
            stats["invalid"] += 1
            continue
        stats["rx_ts"].append(rx_ts)
        sync_id = message["sync_id"]
        if sync_id in seen:
            stats["duplicates"] += 1
            continue
        seen.add(sync_id)
        if kind == "event":
            stats["events"] += 1
            ts = message.get("t_actuator") if message.get("event") == "result" else message.get("ts")
            window_start = window_end = ""
        else:
            stats["summaries"] += 1
            ts = ""
            window_start, window_end = message.get("window_start", ""), message.get("window_end", "")
        rows.append(
            {
                "run_id": run_id,
                "msg_id": sync_id,
                "kind": kind,
                "event": message.get("event", ""),
                "device_id": device_id,
                "ts": ts,
                "window_start": window_start,
                "window_end": window_end,
                "payload_bytes": len(data),
                "rx_ts": rx_ts,
            }
        )
    stats["rows"] = write_csv(run_dir / "sync.csv", SYNC_COLUMNS, rows)
    return stats


def sync_segments(start: float, end: float, outage: Mapping[str, Any] | None) -> list[tuple[float, float]]:
    down = (outage or {}).get("down_ts")
    up = (outage or {}).get("up_ts")
    if down is None or up is None:
        return [(start, end)]
    segments = []
    if down > start:
        segments.append((start, min(down, end)))
    if up < end:
        segments.append((max(up, start), end))
    return segments


def check_sync(
    sync: bool,
    arch: str,
    rx_times: Sequence[float],
    window: Mapping[str, float],
    outage: Mapping[str, Any] | None,
    settings: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    start, end = window["start"], window["end"]
    in_window = [ts for ts in rx_times if start <= ts <= end]
    record: dict[str, Any] = {
        "expected": "on" if sync else "off",
        "status": "pass",
        "arrivals": len(rx_times),
        "arrivals_in_window": len(in_window),
        "segments": [],
        "settings": list(settings),
        "problems": [],
        "warnings": [],
    }
    if not sync:
        if rx_times:
            record["status"] = "warning"
            record["warnings"].append(f"{len(rx_times)} sync messages reached the cloud in a run without sync")
        on = [f"{entry['vm']}/{entry['service']}" for entry in settings if entry.get("upstream_sync") == "on"]
        if on:
            record["status"] = "warning"
            record["warnings"].append("UPSTREAM_SYNC on in a run without sync: " + ", ".join(on))
        return record
    if arch not in sync_messages.SYNC_PLACEMENTS:
        record["status"] = "not_applicable"
        record["warnings"].append(f"UPSTREAM_SYNC has no effect in the {arch} placement")
        return record
    for entry in settings:
        if not entry.get("participant", True):
            continue
        if entry["verifiable"] and entry.get("upstream_sync") != "on":
            record["problems"].append(f"{entry['vm']}/{entry['service']} runs with UPSTREAM_SYNC {entry.get('upstream_sync')}")
        elif not entry["verifiable"]:
            record["warnings"].append(f"{entry['vm']}/{entry['service']}: no sync_info series, setting not verified")
    for low, high in sync_segments(start, end, outage):
        count = sum(1 for ts in rx_times if low <= ts <= high)
        record["segments"].append({"start": low, "end": high, "arrivals": count})
        if high > low and count == 0:
            record["problems"].append(f"no sync message reached the cloud between {low:.3f} and {high:.3f}")
    record["status"] = "fail" if record["problems"] else "pass"
    return record


def check_anomaly_mode(expected: str, settings: list[dict[str, Any]]) -> dict[str, Any]:
    record: dict[str, Any] = {"expected": expected, "status": "pass", "settings": settings, "problems": []}
    for entry in settings:
        name = f"{entry['vm']}/{entry['service']}"
        if not entry["verifiable"]:
            if expected != "thread":
                record["problems"].append(f"{name}: no decision_info or decision_anomaly_mode series")
            continue
        if entry["anomaly_mode"] != expected:
            record["problems"].append(f"{name} scores in mode {entry['anomaly_mode']}, expected {expected}")
    if record["problems"]:
        record["status"] = "fail"
    elif not settings or not all(entry["verifiable"] for entry in settings):
        record["status"] = "unverified"
    return record
