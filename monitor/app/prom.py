from __future__ import annotations

from typing import Any

import httpx

from .analytics import Window, mark_gaps, rate_interval

_NET_FILTER = 'job="node",device!~"lo|veth.*|docker.*|br-.*|virbr.*"'

QUERIES: dict[str, str] = {
    "up": 'up{job="node"}',
    "cpu": '100 * (1 - avg by (vm, instance) (rate(node_cpu_seconds_total{job="node",mode="idle"}[{w}s])))',
    "ram": '100 * (1 - node_memory_MemAvailable_bytes{job="node"} / node_memory_MemTotal_bytes{job="node"})',
    "net_tx": "sum by (vm, instance) (rate(node_network_transmit_bytes_total{" + _NET_FILTER + "}[{w}s]))",
    "net_rx": "sum by (vm, instance) (rate(node_network_receive_bytes_total{" + _NET_FILTER + "}[{w}s]))",
}
SERIES_METRICS = ("cpu", "ram", "net_tx", "net_rx")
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
                 transport: httpx.BaseTransport | None = None):
        self.base_url = base_url
        self.scrape_s = scrape_s
        self._client = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport)

    def close(self) -> None:
        self._client.close()

    def _get(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            resp = self._client.get(path, params=params)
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
        rows = []
        for vm in sorted(up):
            rows.append({
                "vm": vm,
                "up": up[vm] >= 1,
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

    def range_series(self, key: str, window: Window) -> list[dict[str, Any]]:
        if key not in SERIES_METRICS:
            raise KeyError(key)
        params = {
            "query": build_query(key, window.rate_window),
            "start": window.start,
            "end": window.end,
            "step": window.step,
        }
        series = []
        for item in self._get("/api/v1/query_range", params):
            pts: list[tuple[float, float]] = []
            for t, v in item.get("values", []):
                fv = _finite(v)
                if fv is not None:
                    pts.append((float(t), fv))
            series.append({"name": _vm_name(item.get("metric", {})),
                           "points": mark_gaps(pts, window.step, floor_s=4 * self.scrape_s)})
        series.sort(key=lambda s: s["name"])
        return series


def _finite(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return round(f, 4)
