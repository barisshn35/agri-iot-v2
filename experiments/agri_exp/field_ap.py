from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

from .field_collect import parse_dhcp_hosts, parse_station_dump, parse_txpower
from .field_env import FIELD_AP_EXTERNAL, FIELD_AP_HOSTAPD, FIELD_AP_MIKROTIK, FIELD_NODES, HUB, FieldEnv
from .remote import RemoteCmd, Result

READY = "ready"
STATIONS = "stations"
TXPOWER = "txpower"
WIFI_BYTES = "wifi_bytes"
CAPABILITIES = {
    FIELD_AP_HOSTAPD: frozenset({READY, STATIONS, TXPOWER, WIFI_BYTES}),
    FIELD_AP_MIKROTIK: frozenset({READY, STATIONS, TXPOWER, WIFI_BYTES}),
    FIELD_AP_EXTERNAL: frozenset({READY, WIFI_BYTES}),
}
DHCP_CONF = "/etc/dnsmasq.d/agri-field.conf"
AP_UNREACHABLE = 3
TXPOWER_TOLERANCE_DBM = 0.01
TERSE_PAIR = re.compile(r'([A-Za-z0-9-]+)=("(?:[^"\\]|\\.)*"|\S*)')
LEADING_NUMBER = re.compile(r"\s*(-?\d+(?:\.\d+)?)")
DURATION_PART = re.compile(r"(\d+)(ms|w|d|h|m|s)")
DURATION_UNITS = {"w": 604800.0, "d": 86400.0, "h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
KEY_VALUE = re.compile(r"^([a-z_]+)=(.*)$", re.M)


class UnsupportedCapability(Exception):
    pass


@dataclass(frozen=True)
class StationRead:
    stations: dict[str, dict[str, Any]] | None
    ok: bool
    unreachable: bool
    detail: str


def terse_records(text: str) -> list[dict[str, str]]:
    records = []
    for line in text.splitlines():
        pairs = TERSE_PAIR.findall(line)
        if not pairs:
            continue
        records.append({key: value[1:-1] if len(value) >= 2 and value[0] == '"' == value[-1] else value for key, value in pairs})
    return records


def _leading(value: str | None) -> float | None:
    match = LEADING_NUMBER.match(value or "")
    return float(match.group(1)) if match else None


def ros_duration_s(value: str | None) -> float | None:
    text = (value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d+:\d{2}:\d{2}", text):
        hours, minutes, seconds = (int(part) for part in text.split(":"))
        return float(hours * 3600 + minutes * 60 + seconds)
    parts = DURATION_PART.findall(text)
    if not parts or "".join(number + unit for number, unit in parts) != text:
        return None
    return round(sum(int(number) * DURATION_UNITS[unit] for number, unit in parts), 3)


def parse_registration_table(text: str) -> dict[str, dict[str, Any]]:
    stations = {}
    for record in terse_records(text):
        mac = record.get("mac-address", "")
        if not re.fullmatch(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}", mac):
            continue
        values: dict[str, Any] = {"source": FIELD_AP_MIKROTIK}
        signal = _leading(record.get("signal-strength"))
        if signal is not None:
            values["signal_dbm"] = signal
        for key, name in (("tx-rate", "tx_rate_mbps"), ("rx-rate", "rx_rate_mbps")):
            rate = _leading(record.get(key))
            if rate is not None:
                values[name] = rate
        uptime = ros_duration_s(record.get("uptime"))
        if uptime is not None:
            values["uptime_s"] = uptime
        stations[mac.lower()] = values
    return stations


def parse_leases(text: str) -> dict[str, dict[str, str]]:
    leases = {}
    for record in terse_records(text):
        mac = record.get("mac-address", "").lower()
        if mac:
            leases[mac] = {"address": record.get("address", ""), "comment": record.get("comment", "")}
    return leases


def lease_problems(leases: Mapping[str, Mapping[str, str]], macs: Mapping[str, str], ips: Mapping[str, str]) -> list[str]:
    problems = []
    for node in FIELD_NODES:
        lease = leases.get(macs[node])
        if lease is None:
            problems.append(f"{node}: no static lease for {macs[node]} on the MikroTik")
        elif lease["address"] != ips[node]:
            problems.append(f"{node}: the MikroTik lease gives {lease['address']}, node_ips says {ips[node]}")
    return problems


def key_values(text: str) -> dict[str, str]:
    return {key: value.strip() for key, value in KEY_VALUE.findall(text)}


class FieldAp:
    name = ""

    def __init__(self, env: FieldEnv, hub_repo_dir: str):
        self.env = env
        self.local = hub_repo_dir.rstrip("/")

    @property
    def capabilities(self) -> frozenset[str]:
        return CAPABILITIES[self.name]

    def supports(self, capability: str) -> bool:
        return capability in self.capabilities

    def require(self, capability: str, purpose: str) -> None:
        if not self.supports(capability):
            raise UnsupportedCapability(f"field_ap {self.name} cannot do {capability}, needed for {purpose}; supported: {', '.join(sorted(self.capabilities))}")

    def ready_cmd(self) -> RemoteCmd | None:
        return None

    def ready_problem(self, result: Result) -> str | None:
        return None

    def leases_cmd(self) -> RemoteCmd | None:
        return None

    def macs_cmd(self) -> RemoteCmd | None:
        return None

    def parse_macs(self, result: Result) -> dict[str, str]:
        return {mac: node for node, mac in self.env.node_macs.items()}

    def stations_cmd(self) -> RemoteCmd:
        raise UnsupportedCapability(f"field_ap {self.name} has no station list")

    def read_stations(self, result: Result) -> StationRead:
        raise UnsupportedCapability(f"field_ap {self.name} has no station list")

    def txpower_set_cmd(self, mbm: int) -> RemoteCmd:
        raise UnsupportedCapability(f"field_ap {self.name} cannot set the transmit power")

    def txpower_default_cmd(self) -> RemoteCmd:
        raise UnsupportedCapability(f"field_ap {self.name} cannot set the transmit power")

    def txpower_read_cmd(self) -> RemoteCmd:
        raise UnsupportedCapability(f"field_ap {self.name} cannot read the transmit power")

    def txpower_value(self, result: Result) -> float | None:
        return None

    def txpower_restored(self, result: Result, weak_dbm: float) -> bool:
        return False

    def set_detail(self, mbm: int, result: Result) -> str:
        return f"transmit power {mbm} mBm failed, exit {result.rc}: {(result.stderr or result.stdout).strip()[:200]}"

    def read_detail(self, moment: str, shown: str, wanted: float, result: Result) -> str:
        return f"transmit power at the {moment} shows {shown}, wanted {wanted:.2f} dBm" + (f", exit {result.rc}" if result.rc else "")

    def restore_hint(self) -> str:
        return f"bash {self.local}/field/ap-mikrotik.sh txpower-default"

    def stations_detail(self, moment: str, result: Result) -> str:
        return f"station list at the {moment} failed, exit {result.rc}: {result.stderr.strip()[:200]}"

    def wifi_counters_cmd(self) -> RemoteCmd | None:
        return None


class HostapdAp(FieldAp):
    name = FIELD_AP_HOSTAPD

    def macs_cmd(self) -> RemoteCmd:
        return RemoteCmd(HUB, ("cat", DHCP_CONF), "node MAC addresses", timeout_s=30, check=False)

    def parse_macs(self, result: Result) -> dict[str, str]:
        return parse_dhcp_hosts(result.stdout) if result.rc == 0 else {}

    def stations_cmd(self) -> RemoteCmd:
        return RemoteCmd(HUB, ("iw", "dev", self.env.wifi_if, "station", "dump"), "Wi-Fi station list", sudo=True, timeout_s=30, check=False)

    def read_stations(self, result: Result) -> StationRead:
        if result.rc != 0:
            return StationRead({}, False, False, f"iw station dump at the {{moment}} failed, exit {result.rc}: {result.stderr.strip()[:200]}")
        return StationRead(parse_station_dump(result.stdout), True, False, "")

    def txpower_set_cmd(self, mbm: int) -> RemoteCmd:
        return RemoteCmd(HUB, ("iw", "dev", self.env.wifi_if, "set", "txpower", "fixed", str(mbm)), f"Wi-Fi transmit power {mbm} mBm", sudo=True, timeout_s=30, check=False)

    def txpower_default_cmd(self) -> RemoteCmd:
        return RemoteCmd(HUB, ("iw", "dev", self.env.wifi_if, "set", "txpower", "auto"), "Wi-Fi transmit power auto", sudo=True, timeout_s=30, check=False)

    def txpower_read_cmd(self) -> RemoteCmd:
        return RemoteCmd(HUB, ("iw", "dev", self.env.wifi_if, "info"), "Wi-Fi interface info", timeout_s=30, check=False)

    def txpower_value(self, result: Result) -> float | None:
        return parse_txpower(result.stdout) if result.rc == 0 else None

    def txpower_restored(self, result: Result, weak_dbm: float) -> bool:
        value = self.txpower_value(result)
        return value is not None and abs(value - weak_dbm) >= TXPOWER_TOLERANCE_DBM

    def set_detail(self, mbm: int, result: Result) -> str:
        return f"iw dev {self.env.wifi_if} set txpower fixed {mbm} failed, exit {result.rc}: {(result.stderr or result.stdout).strip()[:200]}"

    def read_detail(self, moment: str, shown: str, wanted: float, result: Result) -> str:
        return f"iw dev {self.env.wifi_if} info at the {moment} shows {shown}, wanted {wanted:.2f} dBm" + (f", exit {result.rc}" if result.rc else "")

    def restore_hint(self) -> str:
        return f"sudo iw dev {self.env.wifi_if} set txpower auto"

    def wifi_counters_cmd(self) -> RemoteCmd:
        base = f"/sys/class/net/{self.env.wifi_if}/statistics"
        return RemoteCmd(HUB, ("cat", f"{base}/tx_bytes", f"{base}/rx_bytes"), "Wi-Fi counters", timeout_s=30, check=False)


class MikrotikAp(FieldAp):
    name = FIELD_AP_MIKROTIK

    def _script(self, *arguments: str, description: str) -> RemoteCmd:
        return RemoteCmd(HUB, ("bash", f"{self.local}/field/ap-mikrotik.sh", *arguments), description, timeout_s=40, check=False)

    def ready_cmd(self) -> RemoteCmd:
        return self._script("ready", description="MikroTik access point ready")

    def ready_problem(self, result: Result) -> str | None:
        values = key_values(result.stdout)
        if result.rc == AP_UNREACHABLE:
            return f"the MikroTik is unreachable from the hub: {result.stderr.strip()[:200]}"
        if result.rc != 0:
            return f"ap-mikrotik.sh ready failed, exit {result.rc}: {result.stderr.strip()[:200]}"
        if values.get("wlan_running") != "true":
            return f"the MikroTik answers but its Wi-Fi interface is not running: {result.stdout.strip()[:200]}"
        return None

    def leases_cmd(self) -> RemoteCmd:
        return self._script("leases", description="MikroTik static leases")

    def stations_cmd(self) -> RemoteCmd:
        return self._script("stations", description="MikroTik registration table")

    def read_stations(self, result: Result) -> StationRead:
        if result.rc == AP_UNREACHABLE:
            return StationRead(None, False, True, f"the MikroTik was unreachable at the {{moment}}: {result.stderr.strip()[:200]}")
        if result.rc != 0:
            return StationRead(None, False, True, f"ap-mikrotik.sh stations at the {{moment}} failed, exit {result.rc}: {result.stderr.strip()[:200]}")
        return StationRead(parse_registration_table(result.stdout), True, False, "")

    def txpower_set_cmd(self, mbm: int) -> RemoteCmd:
        return self._script("txpower-set", str(mbm // 100), description=f"MikroTik transmit power {mbm // 100} dBm")

    def txpower_default_cmd(self) -> RemoteCmd:
        return self._script("txpower-default", description="MikroTik transmit power default")

    def txpower_read_cmd(self) -> RemoteCmd:
        return self._script("txpower-get", description="MikroTik transmit power")

    def txpower_value(self, result: Result) -> float | None:
        values = key_values(result.stdout)
        if result.rc != 0 or values.get("tx_power_mode") != "all-rates-fixed":
            return None
        return _leading(values.get("tx_power"))

    def txpower_restored(self, result: Result, weak_dbm: float) -> bool:
        return result.rc == 0 and key_values(result.stdout).get("tx_power_mode") == "default"


class ExternalAp(FieldAp):
    name = FIELD_AP_EXTERNAL

    def ready_cmd(self) -> RemoteCmd:
        return RemoteCmd(HUB, ("ip", "-4", "-o", "addr", "show", "dev", self.env.field_if, "up"), "field interface address", timeout_s=30, check=False)

    def ready_problem(self, result: Result) -> str | None:
        if result.rc != 0 or f"inet {self.env.field_ip}/" not in result.stdout:
            return f"{self.env.field_if} is not up with {self.env.field_ip} on the hub, exit {result.rc}: {(result.stderr or result.stdout).strip()[:200]}"
        return None


def field_ap(env: FieldEnv) -> FieldAp:
    backends = {FIELD_AP_HOSTAPD: HostapdAp, FIELD_AP_MIKROTIK: MikrotikAp, FIELD_AP_EXTERNAL: ExternalAp}
    return backends[env.field_ap](env, env.hub_repo_dir)
