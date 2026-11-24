import json
import shutil

import pytest
import yaml

from agri_infra import edge, inventory, netplan, panelsd, promsd, quota
from conftest import INFRA

JOBS = {"node", "cadvisor", "mosquitto-exporter", "decision", "gateway", "vsensors", "nodewatch"}


def write_inventory(tmp_path, change=None):
    raw = yaml.safe_load((INFRA / "inventory.yml").read_text(encoding="utf-8"))
    if change:
        change(raw)
    path = tmp_path / "inventory.yml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return str(path)


def test_spec_addresses():
    inv = inventory.load()
    expected = {
        "access": "10.20.0.5", "monitoring": "10.20.0.10", "cloud": "10.20.0.11",
        "fog": "10.20.0.12", "router": "10.20.0.13", "edge1": "10.20.0.21", "edge2": "10.20.0.22",
    }
    assert {name: host.mgmt_ip for name, host in inv.hosts.items()} == expected
    assert inv.hosts["fog"].ip("field") == "10.10.1.1"
    assert inv.hosts["fog"].ip("wan_a") == "10.10.2.1"
    assert inv.hosts["router"].ip("wan_a") == "10.10.2.254"
    assert inv.hosts["router"].ip("wan_b") == "10.10.3.254"
    assert inv.hosts["cloud"].ip("wan_b") == "10.10.3.1"
    assert inv.hosts["edge1"].ip("field") == "10.10.1.11"
    assert inv.access_host.name == "access"
    assert inv.ntp_server.name == "monitoring"


def test_routes_match_the_testbed_document():
    inv = inventory.load()
    assert [(r.to, r.via) for r in inv.hosts["fog"].routes] == [("10.10.3.0/24", "10.10.2.254")]
    assert [(r.to, r.via) for r in inv.hosts["cloud"].routes] == [("10.10.2.0/24", "10.10.3.254"), ("10.10.1.0/24", "10.10.3.254")]
    assert inv.hosts["edge1"].routes == []


def test_fog_disk_is_thirty_gigabytes():
    assert inventory.load_raw()["sizing"]["fog"]["disk_gb"] == 30


@pytest.mark.parametrize("edges", [0, 1, 2, 3, 10, 25, 234])
def test_any_number_of_edges(edges):
    inv = inventory.load(edge_count=edges)
    assert len(inv.edges()) == edges
    if edges:
        last = inv.edges()[-1]
        assert last.mgmt_ip == f"10.20.0.{20 + edges}"
        assert last.ip("field") == f"10.10.1.{10 + edges}"


def test_edge_beyond_the_subnet_is_rejected():
    with pytest.raises(inventory.InventoryError):
        inventory.load(edge_count=235)


def test_interface_override_per_edge(tmp_path):
    def change(raw):
        raw["vms"].append({"name": "edge2", "role": "edge", "index": 2, "interfaces": {"field": "ens161"}})
    inv = inventory.load(write_inventory(tmp_path, change))
    assert inv.hosts["edge2"].interfaces["field"] == "ens161"
    assert "ens161" in netplan.render(netplan.host_vars(inv, inv.hosts["edge2"]))


def test_unknown_access_host_is_an_error(tmp_path):
    inv = inventory.load(write_inventory(tmp_path, lambda raw: raw.update(access_host="nowhere")))
    with pytest.raises(inventory.InventoryError):
        inv.access_host


def test_export_values_for_shell_scripts():
    values = inventory.export_values(inventory.load())
    assert values["ACCESS_IP"] == "10.20.0.5"
    assert values["MONITORING_IP"] == "10.20.0.10"
    assert values["VPN_CIDR"] == "10.30.0.0/24"
    assert values["FOG_MONITOR_PORT"] == "1884"
    assert values["CADVISOR_PORT"] == "9111"


def test_netplan_is_valid_yaml_for_every_vm():
    inv = inventory.load(edge_count=3)
    for host in inv.hosts.values():
        data = yaml.safe_load(netplan.render(netplan.host_vars(inv, host)))
        ethernets = data["network"]["ethernets"]
        assert set(ethernets) == set(host.interfaces.values()), host.name
        defaults = [(name, r) for name, nic in ethernets.items() for r in nic.get("routes", []) if r["to"] == "default"]
        assert defaults == [(host.interfaces["mgmt"], {"to": "default", "via": "10.20.0.1"})], host.name


def test_netplan_cloud_routes_reach_wan_a_and_field():
    inv = inventory.load()
    data = yaml.safe_load(netplan.render(netplan.host_vars(inv, inv.hosts["cloud"])))
    routes = data["network"]["ethernets"]["ens192"]["routes"]
    assert routes == [{"to": "10.10.2.0/24", "via": "10.10.3.254"}, {"to": "10.10.1.0/24", "via": "10.10.3.254"}]


def test_netplan_fog_has_no_default_on_experiment_networks():
    inv = inventory.load()
    data = yaml.safe_load(netplan.render(netplan.host_vars(inv, inv.hosts["fog"])))
    assert data["network"]["ethernets"]["ens224"]["routes"] == [{"to": "10.10.3.0/24", "via": "10.10.2.254"}]
    assert "routes" not in data["network"]["ethernets"]["ens192"]


def test_netplan_cli_writes_files(tmp_path):
    assert netplan.main(["--all", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "edge2.yaml").is_file() and (tmp_path / "access.yaml").is_file()
    assert netplan.main(["nowhere", "--out", str(tmp_path)]) == 2


def test_job_file_names_and_ports():
    targets = promsd.all_targets(inventory.load())
    assert set(targets) == JOBS
    assert targets["cadvisor"][0]["targets"][0].endswith(":9111")
    assert targets["mosquitto-exporter"][0]["targets"][0].endswith(":9234")
    assert targets["decision"][0]["targets"][0].endswith(":9108")
    assert targets["gateway"][0]["targets"][0].endswith(":9110")
    assert targets["vsensors"][0]["targets"][0].endswith(":9109")
    assert targets["node"][0]["targets"][0].endswith(":9100")
    assert targets["nodewatch"] == [{"targets": ["10.30.0.2:9112"], "labels": {"vm": "hub", "role": "hub"}}]


def vms_of(groups):
    return [group["labels"]["vm"] for group in groups]


def test_targets_per_job():
    targets = promsd.all_targets(inventory.load())
    assert vms_of(targets["node"]) == ["access", "monitoring", "router", "fog", "cloud", "edge1", "edge2", "hub"]
    assert vms_of(targets["cadvisor"]) == ["fog", "cloud", "edge1", "edge2", "hub"]
    assert vms_of(targets["mosquitto-exporter"]) == ["fog", "cloud", "hub"]
    assert vms_of(targets["decision"]) == ["fog", "cloud", "edge1", "edge2", "hub"]
    assert vms_of(targets["gateway"]) == ["fog", "edge1", "edge2", "hub"]
    assert vms_of(targets["vsensors"]) == ["edge1", "edge2"]


def test_targets_follow_the_edge_count():
    targets = promsd.all_targets(inventory.load(edge_count=7))
    assert vms_of(targets["vsensors"])[-1] == "edge7"
    assert len(targets["vsensors"]) == 7
    assert len(targets["node"]) == 13


def test_hub_targets_come_from_the_hub_entry(tmp_path):
    path = write_inventory(tmp_path, lambda raw: raw["field_hub"].update(vpn_ip="10.30.0.9"))
    targets = promsd.all_targets(inventory.load(path))
    assert targets["nodewatch"] == [{"targets": ["10.30.0.9:9112"], "labels": {"vm": "hub", "role": "hub"}}]
    assert targets["node"][-1] == {"targets": ["10.30.0.9:9100"], "labels": {"vm": "hub", "role": "hub"}}
    assert "hub" not in vms_of(targets["vsensors"])


def test_no_hub_targets_without_a_vpn_address(tmp_path):
    path = write_inventory(tmp_path, lambda raw: raw["field_hub"].update(vpn_ip=None))
    targets = promsd.all_targets(inventory.load(path))
    assert targets["nodewatch"] == []
    assert "hub" not in vms_of(targets["node"])


def test_committed_targets_are_current():
    targets = promsd.all_targets(inventory.load())
    folder = INFRA / "prometheus" / "targets"
    assert {path.stem for path in folder.glob("*.json")} == JOBS
    for job, groups in targets.items():
        assert json.loads((folder / f"{job}.json").read_text(encoding="utf-8")) == groups


def test_committed_topology_is_current():
    committed = json.loads((INFRA.parent / "monitor" / "app" / "topology.json").read_text(encoding="utf-8"))
    assert committed == panelsd.topology(inventory.load())


def test_topology_nodes_links_and_layers():
    data = panelsd.topology(inventory.load())
    assert [node["name"] for node in data["nodes"]] == [
        "access", "monitoring", "router", "fog", "cloud", "edge1", "edge2", "hub", "n1", "n2",
    ]
    assert data["layers"] == ["field", "edge", "fog", "wan", "cloud", "mgmt"]
    layer = {node["name"]: node["layer"] for node in data["nodes"]}
    assert layer == {"access": "mgmt", "monitoring": "mgmt", "router": "wan", "fog": "fog", "cloud": "cloud",
                     "edge1": "edge", "edge2": "edge", "hub": "field", "n1": "field", "n2": "field"}
    kinds = {(link["kind"], link["a"], link["b"]) for link in data["links"]}
    assert ("wan-a", "fog", "router") in kinds
    assert ("wan-b", "router", "cloud") in kinds
    assert ("field-net", "edge2", "fog") in kinds
    assert ("wireguard", "hub", "access") in kinds
    assert ("wifi", "n1", "hub") in kinds
    assert ("mgmt-net", "cloud", "monitoring") in kinds
    assert data["jobs"]["vsensors"] == ["edge1", "edge2"]


def test_topology_placement_matches_the_placement_table():
    placement = panelsd.topology(inventory.load())["placement"]
    assert placement["services"]["fog"]["fog"] == ["gateway", "decision"]
    assert placement["services"]["cloud"]["cloud"] == ["decision"]
    assert placement["services"]["edge"]["edge2"] == ["vsensors", "gateway", "decision"]
    assert placement["services"]["edge"]["cloud"] == []
    assert placement["sync"] == {"edge": {"fog": ["gateway"]}}


def test_topology_without_a_hub(tmp_path):
    path = write_inventory(tmp_path, lambda raw: raw["field_hub"].update(vpn_ip=None))
    data = panelsd.topology(inventory.load(path))
    assert {node["name"] for node in data["nodes"]}.isdisjoint({"hub", "n1", "n2"})
    assert not any(link["kind"] in ("wireguard", "wifi") for link in data["links"])
    assert "hub" not in data["placement"]["services"]["fog"]


def test_topology_generator_follows_out_dir_and_dry_run(tmp_path, capsys):
    assert panelsd.main(["--out-dir", str(tmp_path), "--edges", "3"]) == 0
    data = json.loads((tmp_path / "topology.json").read_text(encoding="utf-8"))
    assert [node["name"] for node in data["nodes"] if node["role"] == "edge"] == ["edge1", "edge2", "edge3"]
    out = tmp_path / "dry"
    assert panelsd.main(["--out-dir", str(out), "--dry-run"]) == 0
    assert not out.exists()
    assert '"layers"' in capsys.readouterr().out


def test_generator_writes_every_job(tmp_path):
    assert promsd.main(["--out-dir", str(tmp_path), "--edges", "4"]) == 0
    assert {path.name for path in tmp_path.iterdir()} == {f"{job}.json" for job in JOBS}
    assert len(json.loads((tmp_path / "vsensors.json").read_text())) == 4


def test_generator_dry_run_writes_nothing(tmp_path, capsys):
    out = tmp_path / "targets"
    assert promsd.main(["--out-dir", str(out), "--dry-run"]) == 0
    assert not out.exists()
    assert "--- cadvisor.json" in capsys.readouterr().out


@pytest.mark.parametrize("edges", [0, 1, 2, 3, 7, 50, 234])
def test_quota_formula(edges):
    total = quota.totals(inventory.load_raw(), edges)
    assert total == {"vcpu": 10 + edges, "ram_gb": 18 + edges, "disk_gb": 150 + 20 * edges}


def test_quota_without_a_dedicated_access_vm(tmp_path):
    def change(raw):
        raw["vms"] = [vm for vm in raw["vms"] if vm["role"] != "access"]
        raw["access_host"] = "monitoring"
    raw = inventory.load_raw(write_inventory(tmp_path, change))
    assert quota.totals(raw, 2) == {"vcpu": 11, "ram_gb": 19, "disk_gb": 170}
    assert inventory.load(write_inventory(tmp_path, change)).access_host.name == "monitoring"


def test_quota_limits_and_maximum():
    raw = inventory.load_raw()
    text, ok = quota.report(raw, 2, {"vcpu": 12, "ram_gb": 20, "disk_gb": 190})
    assert ok and "PASS" in text and "max Edge VMs within these limits: 2" in text
    text, ok = quota.report(raw, 3, {"vcpu": 12, "ram_gb": 20, "disk_gb": 190})
    assert not ok and "FAIL" in text
    assert quota.max_edges(raw, {"vcpu": 5}) is None


def test_quota_cli_exit_codes(capsys):
    assert quota.main(["--edges", "2"]) == 0
    assert "TOTAL" in capsys.readouterr().out
    assert quota.main(["--edges", "2", "--vcpu", "1"]) == 1


def test_edge_files(tmp_path):
    _, host, files = edge.plan(5)
    assert host.name == "edge5"
    env = files["edge.env"]
    assert "EDGE_ID=edge5\n" in env and "NODE_ID=edge5\n" in env and "MGMT_IP=10.20.0.25\n" in env
    assert "MQTT_HOST=10.10.1.1\n" in env and "FIELD_IP=10.10.1.15\n" in env
    assert "PASSWORD" not in env
    out = edge.write_files(str(tmp_path), host, files)
    assert (tmp_path / "edge5" / "hostname").read_text() == "edge5\n"
    assert yaml.safe_load((tmp_path / "edge5" / "netplan" / "60-agri-iot.yaml").read_text())
    assert out.endswith("edge5")


def test_edge_new_updates_inventory_and_targets(tmp_path, capsys):
    path = tmp_path / "inventory.yml"
    shutil.copy(INFRA / "inventory.yml", path)
    targets = tmp_path / "targets"
    args = ["3", "--inventory", str(path), "--out", str(tmp_path / "out"), "--targets-dir", str(targets), "--update-inventory"]
    assert edge.main(args) == 0
    assert inventory.load_raw(str(path))["edges"]["count"] == 3
    assert len(json.loads((targets / "vsensors.json").read_text())) == 3
    output = capsys.readouterr().out
    assert "broker/add-user.sh fog edge3 edge-vm" in output
    assert "broker/add-user.sh fog gateway-edge3 gateway" in output
    assert "broker/add-user.sh fog decision-edge3 decision" in output
    assert edge.main(["2", *args[1:]]) == 0
    assert inventory.load_raw(str(path))["edges"]["count"] == 3


def test_edge_new_dry_run_changes_nothing(tmp_path, capsys):
    path = tmp_path / "inventory.yml"
    shutil.copy(INFRA / "inventory.yml", path)
    before = path.read_text()
    assert edge.main(["9", "--inventory", str(path), "--out", str(tmp_path / "out"), "--update-inventory", "--dry-run"]) == 0
    assert path.read_text() == before
    assert not (tmp_path / "out").exists()
    assert "EDGE_ID=edge9" in capsys.readouterr().out


@pytest.mark.parametrize("index", [0, -1, 235])
def test_edge_new_rejects_bad_index(index, tmp_path):
    assert edge.main([str(index), "--out", str(tmp_path)]) == 2
