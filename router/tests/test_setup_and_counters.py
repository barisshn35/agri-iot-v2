from __future__ import annotations

import pytest

from conftest import ROUTER, Lab

PROM = """\
# HELP agri_wan_tx_bytes_total IP bytes sent on a WAN link, counted before netem.
# TYPE agri_wan_tx_bytes_total counter
agri_wan_tx_bytes_total{iface="wan-a"} 2000
agri_wan_tx_bytes_total{iface="wan-b"} 4000
# HELP agri_wan_rx_bytes_total IP bytes received on a WAN link.
# TYPE agri_wan_rx_bytes_total counter
agri_wan_rx_bytes_total{iface="wan-a"} 1000
agri_wan_rx_bytes_total{iface="wan-b"} 3000
# HELP agri_router_profile_info Netem profile saved by wan-profile.sh; the active one has the value 1.
# TYPE agri_router_profile_info gauge
agri_router_profile_info{profile="clear"} 1
"""


def test_export_names_the_saved_profile(lab: Lab):
    assert lab.run("wan-profile.sh", "rural").rc == 0
    assert lab.run("traffic-counters.sh", "export").rc == 0
    text = prom_file(lab).read_text(encoding="utf-8")
    assert 'agri_router_profile_info{profile="rural"} 1\n' in text
    assert text.count("agri_router_profile_info{") == 1


def test_invalid_saved_profile_counts_as_clear(lab: Lab):
    lab.state.mkdir(parents=True, exist_ok=True)
    (lab.state / "profile").write_text("bogus\n", encoding="utf-8")
    assert lab.run("traffic-counters.sh", "export").rc == 0
    assert 'agri_router_profile_info{profile="clear"} 1\n' in prom_file(lab).read_text(encoding="utf-8")


def prom_file(lab: Lab):
    return lab.textfile / "agri_router.prom"


def test_export_writes_the_textfile(lab: Lab):
    r = lab.run("traffic-counters.sh", "export")
    assert r.rc == 0, r.err
    assert prom_file(lab).read_text(encoding="utf-8") == PROM
    assert [p.name for p in lab.textfile.iterdir()] == ["agri_router.prom"]


def test_show_prints_the_same_text(lab: Lab):
    r = lab.run("traffic-counters.sh", "show")
    assert r.rc == 0 and r.out == PROM


def test_unreadable_counters_remove_the_file(lab: Lab):
    assert lab.run("traffic-counters.sh", "export").rc == 0
    r = lab.run("traffic-counters.sh", "export", env={"FAKE_NFT_FAIL": "1"})
    assert r.rc == 1
    assert not prom_file(lab).exists()


def test_load_uses_the_resolved_interfaces(lab: Lab):
    assert lab.run("traffic-counters.sh", "load").rc == 0
    rules = (lab.tmp / "nft_applied.txt").read_text(encoding="utf-8")
    assert f'iifname "{lab.wan_a}" counter name "rx_wan_a"' in rules
    assert f'oifname "{lab.wan_b}" counter name "tx_wan_b"' in rules
    assert "enp3s0" not in rules


def test_export_does_not_need_the_interface_addresses(lab: Lab):
    lab.set_conf(WAN_A_ADDR="10.99.0.1", WAN_B_ADDR="10.99.0.2")
    assert lab.run("traffic-counters.sh", "export").rc == 0


def test_counters_dry_run(lab: Lab):
    r = lab.run("traffic-counters.sh", "--dry-run", "export")
    assert r.rc == 0 and r.has("nft", "list", "table", "inet", "agri_acct")
    assert not lab.textfile.exists() and not lab.events()
    assert "table inet agri_acct {" in lab.run("traffic-counters.sh", "--dry-run", "load").out


@pytest.mark.parametrize("args", [[], ["reset"], ["load", "show"], ["--bogus"]])
def test_counters_invalid_arguments(lab: Lab, args):
    assert lab.run("traffic-counters.sh", *args).rc == 2


def test_boot_clears_the_profile_and_loads_everything(lab: Lab):
    assert lab.run("wan-profile.sh", "rural").rc == 0
    lab.marker().write_text("1 link x\n", encoding="utf-8")
    r = lab.run("boot.sh")
    assert r.rc == 0, r.err
    assert lab.qdisc(lab.wan_a) is None and lab.qdisc(lab.wan_b) is None
    assert (lab.state / "profile").read_text().strip() == "clear"
    assert not lab.marker().exists()
    events = lab.events()
    assert f"ethtool -K {lab.wan_b} gro off gso off tso off" in events
    assert f"iptables -I FORWARD 1 -i {lab.wan_a} -o {lab.wan_b} -j ACCEPT" in events
    assert f"iptables -I FORWARD 1 -i {lab.wan_b} -o {lab.wan_a} -j ACCEPT" in events
    rules = (lab.tmp / "nft_applied.txt").read_text(encoding="utf-8")
    assert "table inet agri_guard {" in rules and "table inet agri_acct {" in rules


def test_boot_service_runs_boot_and_exporter_runs_every_5_seconds():
    assert "ExecStart=/opt/agri-router/boot.sh" in (ROUTER / "systemd/agri-router-boot.service").read_text()
    assert "traffic-counters.sh export" in (ROUTER / "systemd/agri-router-exporter.service").read_text()
    assert "OnUnitActiveSec=5s" in (ROUTER / "systemd/agri-router-exporter.timer").read_text()


def test_setup_installs_and_enables(lab: Lab):
    r = lab.run("setup-router.sh")
    assert r.rc == 0, r.err
    sysctl = (lab.etc / "90-agri-router.conf").read_text(encoding="utf-8")
    assert "net.ipv4.ip_forward = 1" in sysctl
    for name in ("wan-profile.sh", "outage.sh", "traffic-counters.sh", "boot.sh", "setup-router.sh",
                 "profiles.conf", "router.conf", "lib/common.sh"):
        assert (lab.install / name).is_file(), name
    assert (lab.systemd / "agri-router-boot.service").is_file()
    assert lab.mqtt_env.read_text(encoding="utf-8").startswith("MQTT_HOST=")
    events = lab.events()
    assert "modprobe sch_netem" in events
    assert "systemctl enable agri-router-boot.service agri-router-exporter.timer" in events
    assert "systemctl restart agri-router-boot.service" in events


def test_setup_keeps_existing_mqtt_env_and_can_skip_enable(lab: Lab):
    lab.set_mqtt("MQTT_HOST=keep.me\n")
    assert lab.run("setup-router.sh", "--no-enable").rc == 0
    assert lab.mqtt_env.read_text(encoding="utf-8") == "MQTT_HOST=keep.me\n"
    assert not [e for e in lab.events() if e.startswith("systemctl enable")]


def test_setup_dry_run_changes_nothing(lab: Lab):
    r = lab.run("setup-router.sh", "--dry-run", "--install-deps")
    assert r.rc == 0, r.err
    assert not lab.install.exists() and not lab.etc.exists() and not lab.events()
    assert any(c[:2] == ["apt-get", "install"] for c in r.commands)
    assert r.has("sysctl", "-p", lab.conf_values["SYSCTL_FILE"])


def test_setup_without_netplan_addresses_fails(lab: Lab):
    lab.set_conf(WAN_B_ADDR="10.99.0.2")
    r = lab.run("setup-router.sh")
    assert r.rc == 1 and "netplan" in r.err


@pytest.mark.parametrize("script", ["setup-router.sh", "boot.sh"])
def test_invalid_arguments(lab: Lab, script):
    assert lab.run(script, "--bogus").rc == 2
    assert lab.run(script, "--config").rc == 2


@pytest.mark.parametrize("key, value", [
    ("WAN_A_IF", "bad name"), ("WAN_A_ADDR", "10.10.2"), ("WAN_A_NET", "x"), ("OFFLOAD_OFF", "2"),
    ("STATE_DIR", "relative"), ("MQTT_PUBLISH_TIMEOUT_S", "0"),
])
def test_invalid_config_values(lab: Lab, key, value):
    lab.set_conf(**{key: value})
    assert lab.run("boot.sh", "--dry-run").rc == 2


def test_scripts_use_lf_and_have_no_fixed_interface_names():
    for path in [*ROUTER.glob("*.sh"), ROUTER / "lib/common.sh", ROUTER / "router.conf"]:
        data = path.read_bytes()
        assert b"\r\n" not in data, path
        assert b"ens192" not in data and b"ens224" not in data and b"ens256" not in data, path
