from __future__ import annotations

import math
from typing import Any

VIRTUAL_STEPS = ("versions", "profile", "reset", "services", "capture", "fleet", "warmup", "measure", "outage", "recovery",
                 "fleet_stop", "drain", "capture_stop", "teardown", "collect")
FIELD_STEPS = ("versions", "firmware", "reset", "services", "capture", "warmup", "measure", "outage", "recovery", "drain",
               "capture_stop", "teardown", "collect")
FAULT_STEPS = ("outage", "recovery")
END_KEY = "finished"
FAILED_STATUSES = ("invalid", "failed", "interrupted")
PASS, WARN, FAIL, PENDING = "pass", "warn", "fail", "pending"
TEXT_LIMIT = 300

VIRTUAL_CHECKS = (
    ("profile", "profile_check"), ("infra", "infra_check"), ("sessions", "session_purge"), ("placement", "placement_check"),
    ("panel", "panel_check"), ("clock", "clock_window"), ("store_forward", "store_forward_check"), ("sync", "sync_check"),
    ("anomaly_mode", "anomaly_mode_check"),
)
FIELD_CHECKS = (("firmware", "firmware_check"), ("config", "config_check"), ("panel", "panel_check"))
STATUS_MAP = {"pass": PASS, "clear": PASS, "ok": PASS, "fail": FAIL, "connected": FAIL, "unreachable": FAIL, "missing": WARN}


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _text(value: Any) -> str:
    return str(value)[:TEXT_LIMIT] if value is not None else ""


def _detail(block: dict[str, Any]) -> str:
    for key in ("detail", "problems", "missing"):
        value = block.get(key)
        if isinstance(value, list) and value:
            return _text("; ".join(str(item) for item in value))
        if isinstance(value, str) and value:
            return _text(value)
    return ""


def _check_from_block(name: str, block: Any) -> dict[str, Any]:
    if not isinstance(block, dict):
        return {"name": name, "status": PENDING, "reason": ""}
    if isinstance(block.get("ok"), bool) and "status" not in block:
        return {"name": name, "status": PASS if block["ok"] else FAIL, "reason": "" if block["ok"] else _detail(block)}
    if "mismatch" in block or "verified" in block:
        if block.get("mismatch"):
            return {"name": name, "status": FAIL, "reason": _detail(block)}
        return {"name": name, "status": PASS if block.get("verified") else WARN, "reason": "" if block.get("verified") else _detail(block)}
    status = STATUS_MAP.get(str(block.get("status")), PENDING)
    return {"name": name, "status": status, "reason": _detail(block) if status != PASS else ""}


def checks(target: str, meta: dict[str, Any]) -> list[dict[str, Any]]:
    finished = isinstance(meta.get("phases"), dict) and END_KEY in meta["phases"]
    out = [_check_from_block(name, meta.get(key)) for name, key in (FIELD_CHECKS if target == "field" else VIRTUAL_CHECKS)
           if not (finished and not isinstance(meta.get(key), dict))]
    if target != "field":
        return out
    link = meta.get("wifi_link") if isinstance(meta.get("wifi_link"), dict) else {}
    txpower = link.get("txpower")
    if isinstance(txpower, dict):
        status = PASS if txpower.get("ok") is True else FAIL if txpower.get("ok") is False else PENDING
        out.append({"name": "wifi_txpower", "status": status, "reason": _text(txpower.get("detail")) if status == FAIL else ""})
    if link.get("wifi") == "weak":
        warnings = [str(item) for item in meta.get("warnings") or [] if str(item).startswith("rssi_out_of_band")]
        rssi = link.get("warmup_rssi_dbm")
        status = WARN if warnings else PASS if rssi is not None else PENDING
        out.append({"name": "rssi_band", "status": status, "reason": _text(warnings[0]) if warnings else ""})
    return out


def target_of(meta: dict[str, Any]) -> str:
    return "field" if meta.get("target") == "field" or "firmware_check" in meta or "wifi_link" in meta else "virtual"


def steps(target: str, meta: dict[str, Any], planned: list[str] | None = None, now: float | None = None) -> list[dict[str, Any]]:
    phases = meta.get("phases") if isinstance(meta.get("phases"), dict) else {}
    moments = {name: _number(value) for name, value in phases.items() if _number(value) is not None}
    order = list(planned or (FIELD_STEPS if target == "field" else VIRTUAL_STEPS))
    for name in sorted(moments, key=lambda key: moments[key]):
        if name not in order and name != END_KEY:
            order.append(name)
    started = sorted((moments[name], name) for name in order if name in moments)
    ends = {name: (started[i + 1][0] if i + 1 < len(started) else moments.get(END_KEY)) for i, (_, name) in enumerate(started)}
    status = str(meta.get("status") or "running")
    finished = END_KEY in moments
    last = started[-1][1] if started else None
    gaps = [gap for gap in meta.get("gaps") or [] if isinstance(gap, dict)]
    out = []
    for name in order:
        start = moments.get(name)
        end = ends.get(name)
        if start is None:
            state = "skipped" if finished or (name in FAULT_STEPS and last and order.index(last) > order.index(name)) else "pending"
            out.append({"name": name, "status": state, "started_at": None, "duration_s": None, "detail": ""})
            continue
        if name == last and not finished:
            state, end = "running", None
        elif name == last and status in FAILED_STATUSES:
            state = "fail"
        else:
            state = "done"
        detail = ""
        if state == "fail":
            detail = _text(meta.get("error"))
        elif name == "collect" and gaps:
            state, detail = "warn", _text("; ".join(f"{gap.get('kind')}: {gap.get('detail')}" for gap in gaps))
        duration = (end - start) if end is not None else ((now - start) if now is not None and state == "running" else None)
        out.append({"name": name, "status": state, "started_at": start, "duration_s": round(duration, 1) if duration is not None else None,
                    "detail": detail})
    return out


def failed_step(meta: dict[str, Any]) -> str | None:
    if str(meta.get("status")) not in FAILED_STATUSES:
        return None
    phases = meta.get("phases") if isinstance(meta.get("phases"), dict) else {}
    moments = sorted((_number(v), k) for k, v in phases.items() if _number(v) is not None and k != END_KEY)
    return moments[-1][1] if moments else None


def run_view(meta: dict[str, Any], planned: list[str] | None = None, now: float | None = None, target: str | None = None) -> dict[str, Any]:
    kind = target or target_of(meta)
    return {"target": kind, "steps": steps(kind, meta, planned, now), "checks": checks(kind, meta)}
