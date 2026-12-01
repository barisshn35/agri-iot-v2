from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from agri_exp import field_cli
from agri_exp.envconfig import EnvError
from agri_exp.field_ap import (
    CAPABILITIES,
    STATIONS,
    TXPOWER,
    UnsupportedCapability,
    field_ap,
    lease_problems,
    parse_leases,
    parse_registration_table,
    ros_duration_s,
)
from agri_exp.field_collect import parse_fault_verify, parse_wan_row
from agri_exp.field_env import build_field_env
from agri_exp.orchestrator import CampaignAbort
from agri_exp.remote import Result
from agri_exp.state import StateFile
from test_dry_run_unchanged import GOLDEN, dry_run_text
from test_field import EXPERIMENTS, REPO, Bed, FaultHandle, Rig, env_data, matrix_of, rows

MACS = {"n1": "aa:bb:cc:00:00:01", "n2": "aa:bb:cc:00:00:02"}
IPS = {"n1": "192.168.50.10", "n2": "192.168.50.11"}
REGISTRATION = (
    ' 0 interface=wlan1 mac-address=AA:BB:CC:00:00:01 ap=no wds=no bridge=no rx-rate="65Mbps-20MHz/1S/SGI" tx-rate="58.5Mbps-20MHz/1S" '
    'packets=1200,900 bytes=120000,90000 uptime=1h2m3s last-activity=10ms signal-strength=-61@HT20-7 signal-to-noise=34 tx-ccq=88\n'
    ' 1 interface=wlan1 mac-address=AA:BB:CC:00:00:02 ap=no wds=no bridge=no rx-rate="6Mbps" tx-rate="1Mbps" uptime=3d4h5m6s signal-strength=-49@1Mbps\n'
    ' 2 interface=wlan1 mac-address=11:22:33:44:55:66 uptime=5s signal-strength=-80@1Mbps\n'
)
LEASES = (
    ' 0 address=192.168.50.10 mac-address=AA:BB:CC:00:00:01 server=agri-dhcp comment=n1 status=bound\n'
    ' 1 address=192.168.50.11 mac-address=AA:BB:CC:00:00:02 server=agri-dhcp comment=n2 status=bound\n'
)


def lan_data(tmp_path, field_ap="mikrotik", **changes):
    data = env_data(tmp_path, field_ap=field_ap, field_if="enp3s0", node_macs=dict(MACS), node_ips=dict(IPS))
    data.update(changes)
    return data


GOOD_VERIFY = "verify moment=down cloud_tcp=blocked nodes=n1,n2 wg=up\nverify moment=mid cloud_tcp=blocked nodes=n1,n2 wg=up\nverify moment=up cloud_tcp=open nodes=n1,n2 wg=up\n"

class LanBed(Bed):
    def __init__(self, brokers):
        super().__init__(brokers)
        self.ap_txpower = None
        self.ap_set_rc = 0
        self.ap_default_rc = 0
        self.ready_rc = 0
        self.ready_text = "identity=agri-ap\nwlan_running=true\nwlan_disabled=false\n"
        self.leases = LEASES
        self.station_failures = []
        self.verify_text = GOOD_VERIFY
        self.counting_nodes = False
        self.governor = "schedutil"
        self.governor_rc = 0
        self.governors = []
        self.power_running = False
        self.battery_states = [{"present": True, "status": "Discharging", "capacity_pct": 80, "watts": 21.5}]
        summary = {"sources": ["battery", "rapl"], "absent": {}, "samples": 3, "battery_mean_w": 21.0, "battery_j": 63.0, "battery_start_pct": 80, "battery_end_pct": 79,
                   "rapl_j": 30.0, "rapl_mean_w": 10.0, "mean_w": 21.0, "total_j": 63.0, "preferred": "battery", "missing_ratio": 0.0}
        self.power_text = ("ts,battery_w,battery_status,battery_pct,rapl_j,rapl_w,missing\n1.0,21.0,Discharging,80,10.0,10.0,0\n2.0,21.0,Discharging,80,20.0,10.0,0\n"
                           "3.0,21.0,Discharging,79,30.0,10.0,0\nsummary=" + json.dumps(summary) + "\n")

    def n1_rssi(self):
        return -55.0 if self.ap_txpower is None else -78.0

    def mikrotik(self, argv):
        command = argv[2]
        if command == "ready":
            return Result(self.ready_rc, self.ready_text if self.ready_rc == 0 else "", "error: no answer from the MikroTik" if self.ready_rc else "")
        if command == "leases":
            return Result(0, self.leases)
        if command == "stations":
            if self.station_failures and self.station_failures.pop(0):
                return Result(3, "", "error: no answer from the MikroTik 192.168.50.254:22 within 15 s, exit 255")
            return Result(0, REGISTRATION)
        if command == "txpower-set":
            if self.ap_set_rc:
                return Result(self.ap_set_rc, "", "error: RouterOS refused 'txpower-set'")
            self.ap_txpower = int(argv[3])
            return Result(0)
        if command == "txpower-default":
            if self.ap_default_rc:
                return Result(self.ap_default_rc, "", "error: no answer")
            self.ap_txpower = None
            return Result(0)
        if command == "txpower-get":
            if self.ap_txpower is None:
                return Result(0, "tx_power_mode=default\ntx_power=17\n")
            return Result(0, f"tx_power_mode=all-rates-fixed\ntx_power={self.ap_txpower}\n")
        raise AssertionError(f"unexpected ap-mikrotik.sh command: {argv}")

    def _answer(self, command):
        argv = command.argv
        text = command.shell()
        if len(argv) > 2 and argv[1].endswith("ap-mikrotik.sh"):
            return self.mikrotik(argv)
        if argv[0] == "ip":
            return Result(0, "2: enp3s0    inet 192.168.50.1/24 brd 192.168.50.255 scope global enp3s0\n")
        if argv[0].endswith("cpu-governor.sh"):
            self.governors.append(argv[2])
            previous = self.governor
            self.governor = argv[2]
            return Result(self.governor_rc, f"previous={previous} applied={argv[2]}\n")
        if argv[0] == "python3" and argv[1].endswith("hub-power.py"):
            if argv[2] == "battery":
                return Result(0, json.dumps(self.battery_states.pop(0) if len(self.battery_states) > 1 else self.battery_states[0]))
            if argv[2] == "show":
                return Result(0, self.power_text)
        if argv[0] == "pkill" and "hub-power.py record" in argv[-1]:
            self.power_running = False
            return Result(0)
        if "wan-counter.sh" in text and "start" in argv:
            self.counting_nodes = "--node" in argv
        if "wan-counter.sh" in text and "stop" in argv and self.wan_row:
            row = f"{argv[2]},1.0,2.0,203.0.113.10,8883,5000,700,50,40,120,9000"
            header = "run_id,start_ts,stop_ts,cloud_address,cloud_port,cloud_tx_bytes,cloud_rx_bytes,cloud_tx_packets,cloud_rx_packets,messages,mgmt_bytes"
            if self.counting_nodes:
                header += ",node_tx_bytes,node_rx_bytes,node_tx_packets,node_rx_packets"
                row += ",31000,47000,300,410"
            return Result(0, header + "\n" + row + "\n")
        return super()._answer(command)

    def start(self, command):
        self.log.append(command)
        bed = self
        if command.argv[0] == "python3" and "record" in command.argv:
            self.power_running = True

            class PowerHandle:
                def wait(self, timeout_s):
                    return Result(0, "summary={}\n")

            return PowerHandle()

        class Handle(FaultHandle):
            def wait(self, timeout_s):
                result = super().wait(timeout_s)
                if "--verify" in command.argv:
                    return Result(result.rc, result.stdout + bed.verify_text, result.stderr)
                return result

        return Handle(self, command.argv[1], int(command.argv[2]))


class LanRig(Rig):
    def __init__(self, tmp_path, field_ap="mikrotik", **changes):
        self.env = build_field_env(lan_data(tmp_path, field_ap, **changes), EXPERIMENTS)
        from agri_common.testing import FakeBroker
        self.brokers = {broker.host: FakeBroker(name) for name, broker in self.env.brokers.items()}
        self.bed = LanBed(self.brokers)
        self.prompts = []
        self.output = []
        self.campaign_dir = tmp_path / "campaign"
        self.unreachable = set()


def texts(rig):
    return rig.bed.texts()


def test_capabilities_are_explicit():
    assert CAPABILITIES["hostapd"] == {"ready", "stations", "txpower", "wifi_bytes"}
    assert CAPABILITIES["mikrotik"] == {"ready", "stations", "txpower", "wifi_bytes"}
    assert CAPABILITIES["external"] == {"ready", "wifi_bytes"}


def test_registration_table_is_parsed(tmp_path):
    stations = parse_registration_table(REGISTRATION)
    assert stations["aa:bb:cc:00:00:01"] == {"source": "mikrotik", "signal_dbm": -61.0, "tx_rate_mbps": 58.5, "rx_rate_mbps": 65.0, "uptime_s": 3723.0}
    assert stations["aa:bb:cc:00:00:02"] == {"source": "mikrotik", "signal_dbm": -49.0, "tx_rate_mbps": 1.0, "rx_rate_mbps": 6.0, "uptime_s": 273906.0}
    assert stations["11:22:33:44:55:66"]["uptime_s"] == 5.0
    assert parse_registration_table("") == {}
    assert parse_registration_table("Flags: X - disabled\n 0 interface=wlan1 mac-address=broken\n") == {}


@pytest.mark.parametrize("text,seconds", [("1h2m3s", 3723.0), ("2w", 1209600.0), ("5s250ms", 5.25), ("00:01:02", 62.0), ("", None), ("soon", None), ("1x", None)])
def test_routeros_durations(text, seconds):
    assert ros_duration_s(text) == seconds


def test_leases_are_compared_with_the_environment():
    leases = parse_leases(LEASES)
    assert lease_problems(leases, MACS, IPS) == []
    assert lease_problems(leases, MACS, {"n1": "192.168.50.12", "n2": "192.168.50.11"}) == ["n1: the MikroTik lease gives 192.168.50.10, node_ips says 192.168.50.12"]
    assert lease_problems({}, MACS, IPS)[0] == "n1: no static lease for aa:bb:cc:00:00:01 on the MikroTik"


@pytest.mark.parametrize("changes,message", [
    ({"field_ap": "openwrt"}, "field_ap must be one of"),
    ({"field_if": ""}, "field_if is required"),
    ({"node_macs": {"n1": "aa:bb:cc:00:00:01"}}, "node_macs must map exactly"),
    ({"node_macs": {"n1": "nope", "n2": "aa:bb:cc:00:00:02"}}, "is not a MAC address"),
    ({"node_ips": {"n1": "192.168.50.120", "n2": "192.168.50.11"}}, "inside the DHCP pool"),
    ({"node_ips": {"n1": "192.168.51.10", "n2": "192.168.50.11"}}, "outside the field network"),
    ({"node_ips": {"n1": "192.168.50.254", "n2": "192.168.50.11"}}, "belongs to the hub or the gateway"),
    ({"node_ips": {"n1": "192.168.50.12", "n2": "192.168.50.11"}}, "the inventory says 192.168.50.10"),
    ({"node_ips": {"n1": "192.168.50.11", "n2": "192.168.50.11"}}, "need different values"),
])
def test_lan_settings_are_checked(tmp_path, changes, message):
    with pytest.raises(EnvError, match=message):
        build_field_env(lan_data(tmp_path, **changes), EXPERIMENTS)


def test_hostapd_refuses_the_lan_keys(tmp_path):
    with pytest.raises(EnvError, match="field_if is for field_ap mikrotik or external"):
        build_field_env(env_data(tmp_path, field_if="enp3s0"), EXPERIMENTS)


def test_lan_env_does_not_need_a_wifi_interface(tmp_path):
    data = lan_data(tmp_path)
    data.pop("wifi_if")
    env = build_field_env(data, EXPERIMENTS)
    assert env.lan_ap and env.field_if == "enp3s0" and env.node_ips == IPS
    assert env.node_args() == ("--node", "n1=192.168.50.10", "--node", "n2=192.168.50.11")
    assert build_field_env(env_data(tmp_path), EXPERIMENTS).field_ap == "hostapd"


def test_mikrotik_example_environment_loads():
    from agri_exp.field_env import load_field_env
    env = load_field_env(EXPERIMENTS / "env-field-mikrotik.example.yml")
    assert env.field_ap == "mikrotik" and env.weak_method == "physical" and env.node_ips == IPS


def test_external_refuses_the_txpower_method_before_any_run(tmp_path):
    rig = LanRig(tmp_path, "external", weak_method="txpower")
    with pytest.raises(UnsupportedCapability, match="field_ap external cannot do txpower"):
        rig.orchestrator(matrix_of(wifi=["weak"]))
    assert texts(rig) == []
    with pytest.raises(UnsupportedCapability):
        field_ap(rig.env).txpower_set_cmd(500)
    assert not field_ap(rig.env).supports(STATIONS) and field_ap(rig.env).supports("ready")


def test_external_refusal_is_a_cli_error(tmp_path):
    env_file = tmp_path / "env.yml"
    import yaml
    env_file.write_text(yaml.safe_dump(lan_data(tmp_path, "external", weak_method="txpower")), encoding="utf-8")
    lines = []
    code = field_cli.main([str(EXPERIMENTS / "matrices" / "field-f1.yml"), "--dry-run", "--env", str(env_file), "--data", str(tmp_path / "data")], out=lines.append)
    assert code == 2
    assert any("field_ap external cannot do txpower" in line for line in lines)


def test_external_run_records_only_the_downlink(tmp_path):
    rig = LanRig(tmp_path, "external", weak_method="physical")
    status, run_dir, meta = rig.run_single(matrix_of())
    assert status == "ok", meta
    link = meta["wifi_link"]
    assert link["stations"] == {"start": None, "end": None} and link["uplink_measured"] is False
    assert link["window"]["n1"]["rssi_dbm"] == -55.0
    assert texts(rig)[0] == "ip -4 -o addr show dev enp3s0 up"
    assert not [text for text in texts(rig) if "ap-mikrotik.sh" in text or text.startswith("iw ")]
    assert meta["wifi_bytes_source"] == "nft" and meta["wifi"] == {"tx_bytes": 31000, "rx_bytes": 47000}


def test_mikrotik_normal_run_reads_the_registration_table(tmp_path):
    rig = LanRig(tmp_path)
    status, run_dir, meta = rig.run_single(matrix_of())
    assert status == "ok", meta
    items = texts(rig)
    assert items[:2] == ["bash ~/agri-iot-v2/field/ap-mikrotik.sh ready", "bash ~/agri-iot-v2/field/ap-mikrotik.sh leases"]
    assert items.count("bash ~/agri-iot-v2/field/ap-mikrotik.sh stations") == 2
    assert not [text for text in items if "iw dev" in text or "dnsmasq" in text or "/sys/class/net" in text]
    start = meta["wifi_link"]["stations"]["start"]
    assert start["n1"] == {"source": "mikrotik", "signal_dbm": -61.0, "tx_rate_mbps": 58.5, "rx_rate_mbps": 65.0, "uptime_s": 3723.0}
    assert start["n2"]["signal_dbm"] == -49.0
    counter = next(text for text in items if "wan-counter.sh start" in text)
    assert counter.endswith("--force --node n1=192.168.50.10 --node n2=192.168.50.11")
    assert meta["wifi_bytes_source"] == "nft" and meta["wifi"] == {"tx_bytes": 31000, "rx_bytes": 47000}
    assert rows(run_dir / "traffic.csv")[0]["wifi_tx_bytes"] == "31000"


def test_unreachable_mikrotik_in_the_window_is_a_warning_not_a_gap(tmp_path):
    rig = LanRig(tmp_path)
    rig.bed.station_failures = [True, False]
    status, run_dir, meta = rig.run_single(matrix_of())
    assert status == "ok", meta
    assert meta["gaps"] == []
    assert meta["wifi_link"]["stations"]["start"]["status"] == "unreachable"
    assert "at the start" in meta["wifi_link"]["stations"]["start"]["detail"]
    assert meta["wifi_link"]["stations"]["end"]["n1"]["signal_dbm"] == -61.0
    assert [warning for warning in meta["warnings"] if warning.startswith("ap_unreachable: the MikroTik was unreachable at the start")]


def test_unreachable_mikrotik_before_the_run_does_not_start_it(tmp_path):
    rig = LanRig(tmp_path)
    rig.bed.ready_rc = 3
    matrix = matrix_of()
    state = StateFile.open(tmp_path / "state.json", matrix_name=matrix.name, matrix_sha="x", seed=matrix.seed, plan=[c.run_id for c in matrix.conditions])
    orchestrator = rig.orchestrator(matrix, state)
    report = orchestrator.run([matrix.conditions[0].run_id])
    assert "field AP not ready, the run did not start" in report.aborted and "unreachable" in report.aborted
    assert state.status(matrix.conditions[0].run_id) is None and matrix.conditions[0].run_id in state.pending()
    assert not (tmp_path / "campaign" / matrix.conditions[0].run_id).exists()


def test_leases_that_differ_from_the_environment_stop_the_campaign(tmp_path):
    rig = LanRig(tmp_path)
    rig.bed.leases = LEASES.replace("192.168.50.11", "192.168.50.12")
    with pytest.raises(CampaignAbort, match="n2: the MikroTik lease gives 192.168.50.12, node_ips says 192.168.50.11"):
        rig.orchestrator(matrix_of()).run_one(matrix_of().conditions[0], 1)


def test_mikrotik_txpower_is_set_checked_and_restored(tmp_path):
    rig = LanRig(tmp_path, weak_method="txpower")
    status, run_dir, meta = rig.run_single(matrix_of(wifi=["weak"]))
    assert status == "ok", meta
    record = meta["wifi_link"]["txpower"]
    assert record == {"requested_mbm": 500, "set_exit": 0, "start_dbm": 5.0, "end_dbm": 5.0, "ok": True, "detail": "", "restored": True, "restored_dbm": None}
    items = texts(rig)
    assert "bash ~/agri-iot-v2/field/ap-mikrotik.sh txpower-set 5" in items
    assert items.index("bash ~/agri-iot-v2/field/ap-mikrotik.sh txpower-default") > items.index("bash ~/agri-iot-v2/field/ap-mikrotik.sh txpower-set 5")
    assert rig.bed.ap_txpower is None


def test_mikrotik_txpower_refused_makes_the_run_invalid_and_restores(tmp_path):
    rig = LanRig(tmp_path, weak_method="txpower")
    rig.bed.ap_set_rc = 1
    status, run_dir, meta = rig.run_single(matrix_of(wifi=["weak"]))
    assert status == "invalid"
    assert meta["error"].startswith("wifi_txpower: transmit power 500 mBm failed, exit 1")
    assert texts(rig)[-2:] == ["bash ~/agri-iot-v2/field/ap-mikrotik.sh txpower-default", "bash ~/agri-iot-v2/field/ap-mikrotik.sh txpower-get"]


def test_ctrl_c_puts_the_mikrotik_power_back(tmp_path):
    rig = LanRig(tmp_path, weak_method="txpower")
    matrix = matrix_of(wifi=["weak"])
    orchestrator = rig.orchestrator(matrix)
    real_sleep = rig.bed.clock.sleep

    def interrupted(seconds):
        if rig.bed.ap_txpower is not None:
            raise KeyboardInterrupt
        real_sleep(seconds)

    rig.bed.clock.sleep = interrupted
    report = orchestrator.run([matrix.conditions[0].run_id])
    assert report.interrupted == matrix.conditions[0].run_id
    assert rig.bed.ap_txpower is None
    assert "bash ~/agri-iot-v2/field/ap-mikrotik.sh txpower-default" in texts(rig)


def test_a_crash_in_the_campaign_loop_still_restores_the_power(tmp_path):
    rig = LanRig(tmp_path, weak_method="txpower")
    matrix = matrix_of(wifi=["weak"])
    orchestrator = rig.orchestrator(matrix)

    def crash(condition, number=0):
        orchestrator._txpower_dirty = True
        rig.bed.ap_txpower = 5
        raise RuntimeError("boom")

    orchestrator.run_one = crash
    with pytest.raises(RuntimeError):
        orchestrator.run([matrix.conditions[0].run_id])
    assert rig.bed.ap_txpower is None


def test_power_not_restored_names_the_mikrotik_command(tmp_path):
    rig = LanRig(tmp_path, weak_method="txpower")
    rig.bed.ap_default_rc = 3
    matrix = matrix_of(wifi=["weak"])
    with pytest.raises(CampaignAbort, match="the mikrotik transmit power did not go back to default, run 'bash ~/agri-iot-v2/field/ap-mikrotik.sh txpower-default'"):
        rig.orchestrator(matrix).run_one(matrix.conditions[0], 1)


def test_wan_fault_on_one_nic_blocks_the_cloud_and_is_verified(tmp_path):
    rig = LanRig(tmp_path)
    status, run_dir, meta = rig.run_single(matrix_of(fault=["wan"], fault_s=[60]))
    assert status == "ok", meta
    command = next(text for text in texts(rig) if "fault.sh wan" in text)
    assert command.endswith("fault.sh wan 60 --block-all --verify --node n1=192.168.50.10 --node n2=192.168.50.11")
    verify = meta["fault"]["verify"]
    assert verify["ok"] is True and verify["down"] == {"cloud_tcp": "blocked", "nodes": ["n1", "n2"], "wg": "up"}
    assert verify["mid"] == {"cloud_tcp": "blocked", "nodes": ["n1", "n2"], "wg": "up"}


@pytest.mark.parametrize("text,detail", [
    ("verify moment=down cloud_tcp=open nodes=n1,n2 wg=up\nverify moment=up cloud_tcp=open nodes=n1,n2 wg=up\n", "cloud_tcp open at down, wanted blocked"),
    ("verify moment=down cloud_tcp=blocked nodes=n1 wg=up\nverify moment=up cloud_tcp=open nodes=n1,n2 wg=up\n", "n2 not connected to the hub broker at down"),
    ("verify moment=down cloud_tcp=blocked nodes=n1,n2 wg=up\n", "no verify line at up"),
    ("verify moment=down cloud_tcp=blocked nodes=n1,n2 wg=up\nverify moment=mid cloud_tcp=blocked nodes=n1,n2 wg=down\nverify moment=up cloud_tcp=open nodes=n1,n2 wg=up\n", "WireGuard down at mid, no handshake in the last 180 s"),
    ("verify moment=down cloud_tcp=blocked nodes=n1,n2\nverify moment=up cloud_tcp=open nodes=n1,n2 wg=up\n", "WireGuard not reported at down"),
])
def test_failed_fault_verification_makes_the_run_invalid(tmp_path, text, detail):
    rig = LanRig(tmp_path)
    rig.bed.verify_text = text
    status, run_dir, meta = rig.run_single(matrix_of(fault=["wan"], fault_s=[60]))
    assert status == "invalid"
    assert meta["fault"]["verify"]["ok"] is False and detail in meta["fault"]["verify"]["detail"]
    assert f"fault verify: " in meta["error"] and detail in meta["error"]


def test_hub_and_node_faults_take_no_verify_arguments(tmp_path):
    rig = LanRig(tmp_path)
    status, run_dir, meta = rig.run_single(matrix_of(fault=["hub"], fault_s=[60]))
    assert status == "ok", meta
    assert next(text for text in texts(rig) if "fault.sh hub" in text).endswith("fault.sh hub 60")
    assert "verify" not in meta["fault"]


def test_fault_verify_parser():
    good = parse_fault_verify("fault=wan state=down ts=1.0\n" + GOOD_VERIFY)
    assert good["ok"] and good["detail"] == ""
    assert parse_fault_verify("")["detail"] == "no verify line at down; no verify line at up"


def test_wan_rows_with_node_counters_are_read():
    header = "run_id,start_ts,stop_ts,cloud_address,cloud_port,cloud_tx_bytes,cloud_rx_bytes,cloud_tx_packets,cloud_rx_packets,messages,mgmt_bytes"
    row = parse_wan_row(f"{header},node_tx_bytes,node_rx_bytes,node_tx_packets,node_rx_packets\nr,1,2,a,8883,5,6,7,8,9,10,11,12,13,14\n")
    assert row["node_tx_bytes"] == "11" and row["cloud_tx_bytes"] == "5"
    assert parse_wan_row(f"{header},bogus\nr,1,2,a,8883,5,6,7,8,9,10,11\n") is None


def test_hostapd_physical_dry_run_is_byte_for_byte_the_output_of_main(tmp_path):
    expected = (GOLDEN / "field-f1-physical.txt").read_bytes().replace(b"\r\n", b"\n")
    text = (EXPERIMENTS / "env-field.example.yml").read_text(encoding="utf-8")
    text = text.replace("weak_method: txpower", "weak_method: physical").replace("inventory: ../infra/inventory.yml", "inventory: " + str(REPO / "infra" / "inventory.yml").replace("\\", "/"))
    with tempfile.TemporaryDirectory() as folder:
        env = Path(folder) / "env-field-physical.yml"
        env.write_text(text, encoding="utf-8")
        data = tmp_path / "data"
        data.mkdir()
        assert dry_run_text("field-f1", data, "all", str(env)).encode() == expected
        assert not list(data.iterdir())


def test_mikrotik_dry_run_shows_the_access_point_commands(tmp_path):
    lines = []
    code = field_cli.main([str(EXPERIMENTS / "matrices" / "field-f1.yml"), "--dry-run", "--detail", "1", "--env", str(EXPERIMENTS / "env-field-mikrotik.example.yml"),
                           "--data", str(tmp_path)], out=lines.append)
    text = "\n".join(lines)
    assert code == 0
    assert "ap-mikrotik.sh ready" in text and "ap-mikrotik.sh leases" in text and "ap-mikrotik.sh stations" in text
    assert "--node n1=192.168.50.10 --node n2=192.168.50.11" in text
    assert "iw dev" not in text and "/sys/class/net/" not in text
    assert not list(tmp_path.iterdir())


def test_meta_snapshot_of_a_lan_run_is_json(tmp_path):
    rig = LanRig(tmp_path)
    status, run_dir, meta = rig.run_single(matrix_of())
    assert json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))["wifi_bytes_source"] == "nft"


def test_first_heartbeat_power_save_reaches_the_meta(tmp_path):
    rig = LanRig(tmp_path)
    original = rig.bed.beat
    modes = iter(["min_modem"] + ["none"] * 1000)

    def beat(node, now, rssi):
        message = original(node, now, rssi)
        if node == "n1":
            message["wifi_ps"] = next(modes)
        return message

    rig.bed.beat = beat
    status, run_dir, meta = rig.run_single(matrix_of())
    check = meta["firmware_check"]
    assert check["n1_wifi_ps"] == "min_modem" and check["n2_wifi_ps"] is None
    assert "wifi_ps: n1 reports power save min_modem in its first heartbeat, not none" in meta["warnings"]


def test_link_outages_run_from_the_node_noticing_to_the_next_arrival():
    from types import SimpleNamespace
    from agri_exp.field_collect import link_outages

    def rows(items):
        return SimpleNamespace(rows=items)

    status = [
        {"node": "n1", "ts": 100.0, "rx_ts": 100.1},
        {"node": "n1", "ts": 200.0, "event": "link_lost", "rx_ts": 212.0},
        {"node": "n1", "ts": 300.0, "event": "link_lost", "rx_ts": 305.5},
        {"node": "n1", "ts": 890.0, "event": "link_lost", "rx_ts": 950.0},
        {"node": "n2", "ts": 50.0, "event": "link_lost", "rx_ts": 51.0},
    ]
    readings = [{"device_id": "n1", "rx_ts": 209.0}]
    messages = SimpleNamespace(status=rows(status), readings=rows(readings), power=rows([]), actuators=rows([]))
    outages = link_outages(messages, 60.0, 900.0)
    assert outages["n1"] == {"link_lost": 3, "down_total_s": 24.5, "down_max_s": 10.0, "open": 1}
    assert outages["n2"] == {"link_lost": 0, "down_total_s": 0.0, "down_max_s": 0.0, "open": 0}


def test_every_run_records_the_link_outages(tmp_path):
    rig = LanRig(tmp_path)
    status, run_dir, meta = rig.run_single(matrix_of())
    assert meta["link_outages"]["n1"] == {"link_lost": 0, "down_total_s": 0.0, "down_max_s": 0.0, "open": 0}
