from __future__ import annotations

from typing import Any

THRESHOLDS: tuple[tuple[str, float, float], ...] = (
    ("cpu", 85.0, 95.0),
    ("ram_pct", 90.0, 97.0),
    ("disk_pct", 85.0, 95.0),
    ("steal", 5.0, 10.0),
)
OFFSET_WARNING_MS = 1.0
TOP_CONTAINERS = 2


def flags(values: dict[str, Any]) -> list[dict[str, str]]:
    out = []
    for metric, warning, critical in THRESHOLDS:
        value = values.get(metric)
        if value is None:
            continue
        if value >= critical:
            out.append({"metric": metric, "level": "critical"})
        elif value >= warning:
            out.append({"metric": metric, "level": "warning"})
    offset = values.get("offset_ms")
    if offset is not None and abs(offset) >= OFFSET_WARNING_MS:
        out.append({"metric": "offset_ms", "level": "warning"})
    return out


def _pct(used: float | None, total: float | None) -> float | None:
    if used is None or not total:
        return None
    return round(100.0 * used / total, 2)


def build(topology: dict[str, Any], health: dict[str, str], values: dict[str, dict[str, float]],
          containers: list[dict[str, Any]], history: dict[str, dict[str, list[list[float]]]], now: float) -> list[dict[str, Any]]:
    servers = []
    for node in topology.get("nodes") or []:
        if node.get("kind") == "esp32":
            continue
        vm = node["name"]

        def get(key: str, vm: str = vm) -> float | None:
            return values.get(key, {}).get(vm)

        ram_total, ram_avail = get("mem_total"), get("mem_avail")
        ram_used = ram_total - ram_avail if ram_total is not None and ram_avail is not None else None
        disk_total, disk_avail = get("root_size"), get("root_avail")
        disk_used = disk_total - disk_avail if disk_total is not None and disk_avail is not None else None
        boot = get("boot")
        own = sorted((c for c in containers if c.get("vm") == vm), key=lambda c: c.get("cpu_cores") or 0, reverse=True)
        row = {
            "vm": vm,
            "role": node.get("role"),
            "layer": node.get("layer"),
            "health": health.get(vm, "unknown"),
            "cpu": get("cpu"),
            "cores": int(get("cores")) if get("cores") is not None else None,
            "load1": get("load1"),
            "ram_total": ram_total,
            "ram_used": ram_used,
            "ram_pct": _pct(ram_used, ram_total),
            "disk_total": disk_total,
            "disk_used": disk_used,
            "disk_pct": _pct(disk_used, disk_total),
            "net_rx": get("net_rx"),
            "net_tx": get("net_tx"),
            "steal": get("steal"),
            "offset_ms": get("offset_ms"),
            "uptime_s": round(now - boot) if boot is not None else None,
            "containers": {
                "count": len(own),
                "top": [{"name": c.get("name"), "cpu_cores": c.get("cpu_cores"), "memory_bytes": c.get("memory_bytes")}
                        for c in own[:TOP_CONTAINERS]],
            },
            "history": {key: history.get(key, {}).get(vm, []) for key in ("cpu", "ram_pct")},
        }
        row["flags"] = flags(row)
        servers.append(row)
    return servers
