from __future__ import annotations

import re
from typing import Any

import httpx

from .analytics import SOURCE_SUMMARY, Window, mark_gaps, rate_interval

_NET_FILTER = 'job="node",device!~"lo|veth.*|docker.*|br-.*|virbr.*"'

QUERIES: dict[str, str] = {
    "up": 'up{job="node"}',
    "cpu": ('100 * (1 - sum by (vm, instance) (rate(node_cpu_seconds_total{job="node",mode="idle"}[{w}s]))'
            ' / (sum by (vm, instance) (rate(node_cpu_seconds_total{job="node"}[{w}s])) > 0))'),
    "ram": '100 * (1 - node_memory_MemAvailable_bytes{job="node"} / node_memory_MemTotal_bytes{job="node"})',
    "net_tx": "sum by (vm, instance) (rate(node_network_transmit_bytes_total{" + _NET_FILTER + "}[{w}s]))",
    "net_rx": "sum by (vm, instance) (rate(node_network_receive_bytes_total{" + _NET_FILTER + "}[{w}s]))",
}
_FS_FILTER = 'job="node",fstype!~"tmpfs|devtmpfs|overlay|squashfs|ramfs|nsfs"'
QUERIES["offset_ms"] = '1000 * max by (vm, instance) (node_timex_offset_seconds{job="node"})'
QUERIES["disk"] = ("100 * max by (vm, instance) (1 - node_filesystem_avail_bytes{" + _FS_FILTER
                   + "} / node_filesystem_size_bytes{" + _FS_FILTER + "})")
QUERIES["steal"] = '100 * avg by (vm, instance) (rate(node_cpu_seconds_total{job="node",mode="steal"}[{w}s]))'
QUERIES["freq_ppm"] = "1000000 * max by (vm, instance) (node_timex_frequency_adjustment_ratio{job=\"node\"})"
SERIES_METRICS = ("cpu", "ram", "net_tx", "net_rx", "offset_ms", "disk", "steal", "freq_ppm")
RATE_METRICS = ("cpu", "net_tx", "net_rx", "steal")
PEAK_QUERIES: dict[str, str] = {
    "cpu": ('100 * (1 - sum by (vm, instance) (irate(node_cpu_seconds_total{job="node",mode="idle"}[{w}s]))'
            ' / (sum by (vm, instance) (irate(node_cpu_seconds_total{job="node"}[{w}s])) > 0))'),
    "net_tx": "sum by (vm, instance) (irate(node_network_transmit_bytes_total{" + _NET_FILTER + "}[{w}s]))",
    "net_rx": "sum by (vm, instance) (irate(node_network_receive_bytes_total{" + _NET_FILTER + "}[{w}s]))",
    "steal": '100 * avg by (vm, instance) (irate(node_cpu_seconds_total{job="node",mode="steal"}[{w}s]))',
}
LT_PEAK_WINDOW_S = 15
LT_PEAK_RES_S = 5
LT_GAUGE_RES_S = 15
LT_PREFIX = "agri_lt:"


def lt_name(key: str, agg: str) -> str:
    return f"{LT_PREFIX}{key}:{agg}5m"


def lt_rules() -> dict[str, str]:
    rules: dict[str, str] = {}
    for key in SERIES_METRICS:
        if key in RATE_METRICS:
            rules[lt_name(f"vm_{key}", "avg")] = QUERIES[key].replace("{w}", "300")
            rules[lt_name(f"vm_{key}", "max")] = f"max_over_time(({PEAK_QUERIES[key].replace('{w}', str(LT_PEAK_WINDOW_S))})[5m:{LT_PEAK_RES_S}s])"
        else:
            rules[lt_name(f"vm_{key}", "avg")] = f"avg_over_time(({QUERIES[key]})[5m:{LT_GAUGE_RES_S}s])"
            rules[lt_name(f"vm_{key}", "max")] = f"max_over_time(({QUERIES[key]})[5m:{LT_GAUGE_RES_S}s])"
    rules[lt_name("wan", "avg")] = wan_expr("rate", "5m")
    rules[lt_name("wan", "max")] = f"max_over_time(({wan_expr('irate', f'{LT_PEAK_WINDOW_S}s')})[5m:{LT_PEAK_RES_S}s])"
    rules[lt_name("alerts_firing", "max")] = "max by (alertname, severity, vm, job, role) (max_over_time(ALERTS{alertstate=\"firing\"}[5m]))"
    return rules
NODES_UP = 'up{job=~"node|nodewatch"}'
CONTAINER_QUERIES = {
    "cpu_cores": 'sum by (vm, name) (rate(container_cpu_usage_seconds_total{job="cadvisor",name!=""}[{w}s]))',
    "memory_bytes": 'sum by (vm, name) (container_memory_working_set_bytes{job="cadvisor",name!=""})',
}
BROKER_QUERIES = {
    "messages_in": 'sum by (vm) (rate(broker_messages_received{job="mosquitto-exporter"}[{w}s]))',
    "messages_out": 'sum by (vm) (rate(broker_messages_sent{job="mosquitto-exporter"}[{w}s]))',
    "bytes_in": 'sum by (vm) (rate(broker_bytes_received{job="mosquitto-exporter"}[{w}s]))',
    "bytes_out": 'sum by (vm) (rate(broker_bytes_sent{job="mosquitto-exporter"}[{w}s]))',
    "clients": 'sum by (vm) (broker_clients_connected{job="mosquitto-exporter"})',
}
ALERT_LIMIT = 200
UP_ALL = "up"
EVER_UP = 'max_over_time(up{vm="{vm}"}[30d])'
RESOURCE_QUERIES: dict[str, str] = {
    "load1": 'max by (vm, instance) (node_load1{job="node"})',
    "cores": 'count by (vm, instance) (node_cpu_seconds_total{job="node",mode="idle"})',
    "mem_total": 'max by (vm, instance) (node_memory_MemTotal_bytes{job="node"})',
    "mem_avail": 'max by (vm, instance) (node_memory_MemAvailable_bytes{job="node"})',
    "root_size": 'max by (vm, instance) (node_filesystem_size_bytes{job="node",mountpoint="/"})',
    "root_avail": 'max by (vm, instance) (node_filesystem_avail_bytes{job="node",mountpoint="/"})',
    "boot": 'max by (vm, instance) (node_boot_time_seconds{job="node"})',
    "ram_pct": '100 * (1 - max by (vm, instance) (node_memory_MemAvailable_bytes{job="node"}) / max by (vm, instance) (node_memory_MemTotal_bytes{job="node"}))',
}
RESOURCE_KEYS = ("cpu", "net_rx", "net_tx", "steal", "offset_ms", "load1", "cores", "mem_total", "mem_avail",
                 "root_size", "root_avail", "boot")
ROUTER_PROFILE ="agri_router_profile_info == 1"
WAN_METRICS = (("tx", "agri_wan_tx_bytes_total"), ("rx", "agri_wan_rx_bytes_total"))


def wan_expr(function: str, window: str) -> str:
    return " or ".join(f'label_replace({function}({metric}[{window}]), "direction", "{direction}", "", "")' for direction, metric in WAN_METRICS)


WAN_DIRECTIONS = wan_expr("rate", "{w}s")
ALERTS_FIRING = 'ALERTS{alertstate="firing"}'
WAN_RATE = "sum by (iface) (" + wan_expr("rate", "{w}s") + ")"
ANOMALY_DETECTED ="sum(increase(decision_anomalies_total[{w}s]))"
ANOMALY_INJECTED = "sum(increase(vs_anomalies_injected_total[{w}s]))"
NODEWATCH ='{__name__=~"nodewatch_node_up|nodewatch_last_seen_timestamp_seconds"}'
VM_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
JOBS_UP = "sum by (job) (up)"
JOBS_TOTAL = "count by (job) (up)"


class PromError(RuntimeError):
    pass


def build_query(key: str, rate_window_s: int) -> str:
    template = QUERIES[key]
    return template.replace("{w}", str(int(rate_window_s)))


def _vm_name(labels: dict[str, str]) -> str:
    name = labels.get("vm") or labels.get("instance") or "unknown"
    return name[:64]


class PromClient:
    def __init__(self, base_url: str, scrape_s: int, timeout_s: float = 5.0,
                 transport: httpx.BaseTransport | None = None, lt_url: str | None = None, long_timeout_s: float = 20.0):
        self.base_url = base_url
        self.scrape_s = scrape_s
        self._client = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport)
        self._long = httpx.Client(base_url=base_url, timeout=long_timeout_s, transport=transport)
        self._lt = httpx.Client(base_url=lt_url, timeout=long_timeout_s, transport=transport) if lt_url else None
        self._first: dict[str, tuple[float, float | None]] = {}

    def close(self) -> None:
        self._client.close()
        self._long.close()
        if self._lt is not None:
            self._lt.close()

    def _client_for(self, window: Window | None) -> httpx.Client:
        if window is None:
            return self._client
        if window.source == SOURCE_SUMMARY:
            if self._lt is None:
                raise PromError("summary_unavailable")
            return self._lt
        return self._long if window.range_s > 7 * 86400 else self._client

    def _get(self, path: str, params: dict[str, Any], window: Window | None = None) -> list[dict[str, Any]]:
        client = self._client_for(window)
        try:
            resp = client.get(path, params=params)
            resp.raise_for_status()
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PromError("prometheus_unavailable") from exc
        if body.get("status") != "success":
            raise PromError("prometheus_error")
        return body.get("data", {}).get("result", [])

    def instant(self, key: str, rate_window_s: int, at: float | None = None) -> dict[str, float]:
        params: dict[str, Any] = {"query": build_query(key, rate_window_s)}
        if at is not None:
            params["time"] = at
        out: dict[str, float] = {}
        for item in self._get("/api/v1/query", params):
            try:
                out[_vm_name(item.get("metric", {}))] = float(item["value"][1])
            except (KeyError, IndexError, TypeError, ValueError):
                continue
        return out

    def vm_status(self, now: float) -> list[dict[str, Any]]:
        win = rate_interval(self.scrape_s, self.scrape_s)
        up = self.instant("up", win, now)
        values = {k: self.instant(k, win, now) for k in SERIES_METRICS}
        known = {row["vm"] for row in self.nodes(now)}
        rows = []
        for vm in sorted(set(up) | known):
            rows.append({
                "vm": vm,
                "up": up[vm] >= 1 if vm in up else None,
                **{k: _finite(values[k].get(vm)) for k in SERIES_METRICS},
            })
        return rows

    def _job_values(self, query: str, at: float) -> dict[str, int]:
        out: dict[str, int] = {}
        for item in self._get("/api/v1/query", {"query": query, "time": at}):
            try:
                out[item["metric"]["job"][:64]] = int(float(item["value"][1]))
            except (KeyError, IndexError, TypeError, ValueError):
                continue
        return out

    def job_health(self, now: float) -> list[dict[str, Any]]:
        up = self._job_values(JOBS_UP, now)
        total = self._job_values(JOBS_TOTAL, now)
        return [{"job": job, "up": up.get(job, 0), "total": total[job]} for job in sorted(total)]

    def nodes(self, now: float) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for item in self._get("/api/v1/query", {"query": NODES_UP, "time": now}):
            labels = item.get("metric", {})
            try:
                value = float(item["value"][1])
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            name = _vm_name(labels)
            entry = found.setdefault(name, {"vm": name, "role": labels.get("role", "")[:32], "up": False})
            entry["up"] = entry["up"] or value >= 1
        return [found[name] for name in sorted(found)]

    def targets_up(self, now: float) -> list[dict[str, Any]]:
        rows = []
        for item in self._get("/api/v1/query", {"query": UP_ALL, "time": now}):
            labels = item.get("metric", {})
            try:
                value = float(item["value"][1])
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            rows.append({"job": str(labels.get("job", ""))[:64], "vm": _vm_name(labels), "up": value >= 1})
        return rows

    def resource_values(self, now: float) -> dict[str, dict[str, float]]:
        window = rate_interval(self.scrape_s, self.scrape_s)
        out: dict[str, dict[str, float]] = {}
        for key in RESOURCE_KEYS:
            query = (QUERIES.get(key) or RESOURCE_QUERIES[key]).replace("{w}", str(int(window)))
            values: dict[str, float] = {}
            for item in self._get("/api/v1/query", {"query": query, "time": now}):
                value = _finite((item.get("value") or [None, None])[1])
                if value is not None:
                    values[_vm_name(item.get("metric", {}))] = value
            out[key] = values
        return out

    def resource_history(self, window: Window) -> dict[str, dict[str, list[list[float]]]]:
        out: dict[str, dict[str, list[list[float]]]] = {}
        for key, query in (("cpu", QUERIES["cpu"]), ("ram_pct", RESOURCE_QUERIES["ram_pct"])):
            params = {"query": query.replace("{w}", str(window.rate_window)), "start": window.start,
                      "end": window.end, "step": window.step}
            series: dict[str, list[list[float]]] = {}
            for item in self._get("/api/v1/query_range", params):
                points = [[float(t), f] for t, v in item.get("values", []) if (f := _finite(v)) is not None]
                series[_vm_name(item.get("metric", {}))] = points
            out[key] = series
        return out

    def router_profile(self, now: float) -> str | None:
        for item in self._get("/api/v1/query", {"query": ROUTER_PROFILE, "time": now}):
            profile = str(item.get("metric", {}).get("profile", ""))[:32]
            if profile:
                return profile
        return None

    def wan_directions(self, now: float) -> dict[str, dict[str, float | None]]:
        window = str(rate_interval(self.scrape_s, self.scrape_s))
        out: dict[str, dict[str, float | None]] = {iface: {"tx": None, "rx": None} for iface in ("wan-a", "wan-b")}
        for item in self._get("/api/v1/query", {"query": WAN_DIRECTIONS.replace("{w}", window), "time": now}):
            labels = item.get("metric", {})
            iface = labels.get("iface")
            direction = labels.get("direction") or ("tx" if "tx" in str(labels.get("__name__", "")) else "rx")
            if iface in out:
                out[iface][direction] = _finite((item.get("value") or [None, None])[1])
        return out

    def wan_series(self, window: Window, agg: str = "avg") -> list[dict[str, Any]]:
        if window.source == SOURCE_SUMMARY:
            query = f"{agg}_over_time({lt_name('wan', agg)}[{window.step}s])"
        elif agg == "max" and window.step > 2 * self.scrape_s:
            query = f"max_over_time(({wan_expr('irate', f'{LT_PEAK_WINDOW_S}s')})[{window.step}s:{self._res(window)}s])"
        else:
            query = WAN_DIRECTIONS.replace("{w}", str(window.rate_window))
        params = {"query": query, "start": window.start, "end": window.end, "step": window.step}
        series = []
        for item in self._get("/api/v1/query_range", params, window):
            labels = item.get("metric", {})
            direction = labels.get("direction") or ("tx" if "tx" in str(labels.get("__name__", "")) else "rx")
            points = [(float(t), f) for t, v in item.get("values", []) if (f := _finite(v)) is not None]
            series.append({"name": f"{labels.get('iface', '')} {direction}"[:32],
                           "points": mark_gaps(points, window.step, floor_s=4 * self.scrape_s)})
        series.sort(key=lambda s: s["name"])
        return series

    def alert_history(self, now: float, window_s: int, step_s: int, window: Window | None = None) -> list[dict[str, Any]]:
        if window is not None and window.source == SOURCE_SUMMARY:
            query = f"max_over_time({lt_name('alerts_firing', 'max')}[{step_s}s]) > 0"
        elif step_s > 2 * self.scrape_s:
            query = f"max_over_time({ALERTS_FIRING}[{step_s}s])"
        else:
            query = ALERTS_FIRING
        params = {"query": query, "start": now - window_s, "end": now, "step": step_s}
        items = []
        for item in self._get("/api/v1/query_range", params, window):
            labels = item.get("metric", {})
            times = sorted(float(t) for t, v in item.get("values", []) if _finite(v))
            start = None
            previous = None
            for t in times:
                if start is None:
                    start = t
                elif t - previous > step_s * 1.5:
                    items.append(_interval(labels, start, previous))
                    start = t
                previous = t
            if start is not None:
                items.append(_interval(labels, start, None if now - previous <= step_s * 1.5 else previous))
        items.sort(key=lambda i: (i["end"] is not None, -(i["end"] or now), -i["start"]))
        return items[:ALERT_LIMIT]

    def link_rates(self, now: float) -> dict[str, Any]:
        window = str(rate_interval(self.scrape_s, self.scrape_s))
        brokers: dict[str, float] = {}
        for item in self._get("/api/v1/query", {"query": BROKER_QUERIES["messages_in"].replace("{w}", window), "time": now}):
            value = _finite((item.get("value") or [None, None])[1])
            if value is not None:
                brokers[_vm_name(item.get("metric", {}))] = value
        wan: dict[str, float] = {}
        for item in self._get("/api/v1/query", {"query": WAN_RATE.replace("{w}", window), "time": now}):
            value = _finite((item.get("value") or [None, None])[1])
            iface = str(item.get("metric", {}).get("iface", ""))
            if value is not None and iface in ("wan-a", "wan-b"):
                wan[iface] = value
        return {"field-net": brokers.get("fog"), "wan-a": wan.get("wan-a"), "wan-b": wan.get("wan-b"), "brokers": brokers}

    def scalar(self, query: str, now: float) -> float:
        total = 0.0
        for item in self._get("/api/v1/query", {"query": query, "time": now}):
            value = _finite((item.get("value") or [None, None])[1])
            if value is not None:
                total += value
        return total

    def anomalies(self, now: float, window_s: int) -> dict[str, float]:
        return {
            "detected": self.scalar(ANOMALY_DETECTED.replace("{w}", str(int(window_s))), now),
            "injected": self.scalar(ANOMALY_INJECTED.replace("{w}", str(int(window_s))), now),
        }

    def nodewatch(self, now: float) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for item in self._get("/api/v1/query", {"query": NODEWATCH, "time": now}):
            labels = item.get("metric", {})
            target = str(labels.get("target", ""))[:32]
            if not target:
                continue
            value = _finite((item.get("value") or [None, None])[1])
            entry = out.setdefault(target, {"up": None, "last_seen": None})
            if labels.get("__name__") == "nodewatch_node_up":
                entry["up"] = None if value is None else value >= 1
            else:
                entry["last_seen"] = value
        return out

    def ever_up(self, vm: str, now: float) -> bool:
        if not VM_NAME.fullmatch(vm):
            return False
        for item in self._get("/api/v1/query", {"query": EVER_UP.replace("{vm}", vm), "time": now}):
            try:
                if float(item["value"][1]) >= 1:
                    return True
            except (KeyError, IndexError, TypeError, ValueError):
                continue
        return False

    def _grouped(self, queries: dict[str, str], keys: tuple[str, ...], at: float) -> list[dict[str, Any]]:
        window = str(rate_interval(self.scrape_s, self.scrape_s))
        rows: dict[tuple[str, ...], dict[str, Any]] = {}
        for metric, template in queries.items():
            query = template.replace("{w}", window)
            for item in self._get("/api/v1/query", {"query": query, "time": at}):
                labels = item.get("metric", {})
                key = tuple(str(labels.get(name, ""))[:64] for name in keys)
                row = rows.setdefault(key, {**dict(zip(keys, key)), **{m: None for m in queries}})
                try:
                    row[metric] = _finite(item["value"][1])
                except (KeyError, IndexError):
                    continue
        return [rows[key] for key in sorted(rows)]

    def containers(self, now: float) -> list[dict[str, Any]]:
        return self._grouped(CONTAINER_QUERIES, ("vm", "name"), now)

    def brokers(self, now: float) -> list[dict[str, Any]]:
        return self._grouped(BROKER_QUERIES, ("vm",), now)

    def alerts(self) -> list[dict[str, Any]]:
        try:
            resp = self._client.get("/api/v1/alerts")
            resp.raise_for_status()
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PromError("prometheus_unavailable") from exc
        if body.get("status") != "success":
            raise PromError("prometheus_error")
        out = []
        for alert in (body.get("data", {}).get("alerts") or [])[:ALERT_LIMIT]:
            labels = alert.get("labels", {})
            if alert.get("state") not in ("firing", "pending"):
                continue
            out.append({
                "name": str(labels.get("alertname", ""))[:64],
                "severity": str(labels.get("severity", ""))[:16],
                "state": alert["state"],
                "active_at": str(alert.get("activeAt", ""))[:40],
                "subject": _alert_subject(labels),
                "vm": str(labels.get("vm", ""))[:64],
                "target": str(labels.get("target", ""))[:64],
            })
        rank = {"critical": 0, "warning": 1}
        out.sort(key=lambda a: (a["state"] != "firing", rank.get(a["severity"], 2), a["name"], a["subject"]))
        return out

    def _res(self, window: Window) -> int:
        return max(self.scrape_s, min(60, window.step // 10))

    def series_query(self, key: str, window: Window, agg: str = "avg") -> str:
        if key not in SERIES_METRICS or agg not in ("avg", "max"):
            raise KeyError(key)
        if window.source == SOURCE_SUMMARY:
            return f"{agg}_over_time({lt_name('vm_' + key, agg)}[{window.step}s])"
        if window.step <= 2 * self.scrape_s:
            return build_query(key, window.rate_window)
        res = self._res(window)
        if agg == "max":
            inner = PEAK_QUERIES[key].replace("{w}", str(LT_PEAK_WINDOW_S)) if key in RATE_METRICS else QUERIES[key]
            return f"max_over_time(({inner})[{window.step}s:{res}s])"
        if key in RATE_METRICS:
            return build_query(key, window.rate_window)
        return f"avg_over_time(({QUERIES[key]})[{window.step}s:{res}s])"

    def first_sample(self, source: str, now: float, ttl_s: float = 600.0) -> float | None:
        cached = self._first.get(source)
        if cached is not None and 0 <= now - cached[0] < ttl_s:
            return cached[1]
        if source == SOURCE_SUMMARY:
            if self._lt is None:
                return None
            query, client = f"min_over_time(timestamp({lt_name('vm_cpu', 'avg')})[400d:1h])", self._lt
        else:
            query, client = 'min_over_time(timestamp(up{job="node"})[31d:10m])', self._long
        value: float | None = None
        try:
            resp = client.get("/api/v1/query", params={"query": query, "time": now})
            resp.raise_for_status()
            found = [_finite((item.get("value") or [None, None])[1]) for item in resp.json().get("data", {}).get("result", [])]
            found = [v for v in found if v is not None]
            value = min(found) if found else None
        except (httpx.HTTPError, ValueError):
            value = None
        self._first[source] = (now, value)
        return value

    def range_series(self, key: str, window: Window, agg: str = "avg") -> list[dict[str, Any]]:
        params = {
            "query": self.series_query(key, window, agg),
            "start": window.start,
            "end": window.end,
            "step": window.step,
        }
        series = []
        for item in self._get("/api/v1/query_range", params, window):
            pts: list[tuple[float, float]] = []
            for t, v in item.get("values", []):
                fv = _finite(v)
                if fv is not None:
                    pts.append((float(t), fv))
            series.append({"name": _vm_name(item.get("metric", {})),
                           "points": mark_gaps(pts, window.step, floor_s=4 * self.scrape_s)})
        series.sort(key=lambda s: s["name"])
        return series


def _interval(labels: dict[str, str], start: float, end: float | None) -> dict[str, Any]:
    return {
        "name": str(labels.get("alertname", ""))[:64],
        "severity": str(labels.get("severity", ""))[:16],
        "vm": str(labels.get("target") or labels.get("vm") or "")[:64],
        "subject": _alert_subject(labels),
        "start": start,
        "end": end,
    }


def _alert_subject(labels: dict[str, str]) -> str:
    parts = [labels[key] for key in ("target", "vm", "name", "mountpoint") if labels.get(key)]
    if not parts and labels.get("instance"):
        parts.append(labels["instance"])
    return " ".join(parts)[:128]


def _finite(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return round(f, 4)
