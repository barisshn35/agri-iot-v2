import csv
import json

import pytest

from agri_infra import verify

TRACKING = "0A14000A,10.20.0.10,4,1760000000.1,0.000040000,0.000010000,0.000020000,-1.0,0.001,0.05,0.0003,0.0001,64.0,Normal\n"
PING_OK = "--- x ping statistics ---\n5 packets transmitted, 5 received, 0% packet loss, time 801ms\nrtt min/avg/max/mdev = 0.210/0.305/0.420/0.070 ms\n"
PING_DEAD = "--- x ping statistics ---\n2 packets transmitted, 0 received, 100% packet loss, time 1010ms\n"
METRICS = 'node_exporter_build_info{version="1.9.1"} 1\n'


class FakeHost:
    def __init__(self, hostname, addresses, routes, overrides=None):
        self.hostname, self.addresses, self.routes = hostname, addresses, routes
        self.overrides = overrides or {}
        self.calls = []

    def run(self, command, timeout):
        self.calls.append(command)
        joined = " ".join(command)
        for prefix, result in self.overrides.items():
            if joined.startswith(prefix):
                return result
        if command[0] == "hostname":
            return 0, self.hostname + "\n"
        if command[:3] == ["ip", "-j", "addr"]:
            name = command[-1]
            info = [{"family": "inet", "local": self.addresses[name], "prefixlen": 24}]
            return 0, json.dumps([{"ifname": name, "operstate": "UP", "addr_info": info}])
        if command[:3] == ["ip", "-j", "route"]:
            return 0, json.dumps(self.routes)
        if command[0] == "chronyc":
            return 0, TRACKING
        if command[0] == "ping":
            return 0, PING_OK
        if command[0] == "iperf3":
            return 0, json.dumps({"end": {"sum_received": {"bits_per_second": 940e6}}})
        if command[0] == "sysctl":
            return 0, "1\n"
        if command[0] == "stat":
            return 0, "10001\n"
        if command[:2] == ["docker", "info"]:
            return 0, "overlay2\n"
        return 127, "unexpected"

    def fetch(self, url, timeout):
        return 200, METRICS


MGMT_DEFAULT = {"dst": "default", "gateway": "10.20.0.1", "dev": "ens160"}


def edge_host(**overrides):
    return FakeHost("edge1", {"ens192": "10.10.1.11", "ens160": "10.20.0.21"}, [MGMT_DEFAULT], {"ping -n -q -c 2 -i 0.2 -W 1 10.10.3.1": (1, PING_DEAD), **overrides})


def fog_host():
    return FakeHost(
        "fog",
        {"ens192": "10.10.1.1", "ens224": "10.10.2.1", "ens160": "10.20.0.12"},
        [MGMT_DEFAULT, {"dst": "10.10.3.0/24", "gateway": "10.10.2.254", "dev": "ens224"}],
    )


def cloud_host():
    return FakeHost(
        "cloud",
        {"ens192": "10.10.3.1", "ens160": "10.20.0.11"},
        [MGMT_DEFAULT, {"dst": "10.10.2.0/24", "gateway": "10.10.3.254", "dev": "ens192"}, {"dst": "10.10.1.0/24", "gateway": "10.10.3.254", "dev": "ens192"}],
        {"ping -n -q -c 2 -i 0.2 -W 1 10.10.1.1": (1, PING_DEAD)},
    )


def run_host(host, *args, capsys=None):
    code = verify.main(["--host", host.hostname, "--no-csv", *args], runner=host.run, fetcher=host.fetch)
    return code


def test_edge_passes_with_cloud_unreachable(capsys):
    assert run_host(edge_host()) == 0
    assert "isolation:edge-/->cloud" in capsys.readouterr().out


def test_edge_fails_when_fog_forwards_to_cloud(capsys):
    host = edge_host(**{"ping -n -q -c 2 -i 0.2 -W 1 10.10.3.1": (0, PING_OK)})
    assert run_host(host) == 1


def test_edge_fails_when_labels_directory_has_the_wrong_owner(capsys):
    assert run_host(edge_host(**{"stat": (0, "0\n")})) == 1
    assert "labels-dir" in capsys.readouterr().out


def test_fog_passes(capsys):
    assert run_host(fog_host()) == 0


def test_fog_fails_without_the_static_route(capsys):
    host = fog_host()
    host.routes = [MGMT_DEFAULT]
    assert run_host(host) == 1


def test_default_route_on_experiment_network_fails(capsys):
    host = fog_host()
    host.routes.append({"dst": "default", "gateway": "10.10.2.254", "dev": "ens224"})
    assert run_host(host) == 1


def test_cloud_checks_field_isolation(capsys):
    assert run_host(cloud_host()) == 0
    assert "isolation:cloud-/->field" in capsys.readouterr().out


def test_router_checks_forwarding(capsys):
    host = FakeHost("router", {"ens192": "10.10.2.254", "ens224": "10.10.3.254", "ens160": "10.20.0.13"}, [MGMT_DEFAULT], {"sysctl": (0, "0\n")})
    assert run_host(host) == 1
    assert "ip-forward" in capsys.readouterr().out


def test_access_vm_is_known(capsys):
    host = FakeHost("access", {"ens160": "10.20.0.5"}, [MGMT_DEFAULT])
    assert run_host(host) == 0


@pytest.mark.parametrize("make", [edge_host, fog_host, cloud_host])
def test_docker_driver_must_be_overlay2(make, capsys):
    host = make()
    assert run_host(host) == 0
    assert ["docker", "info", "--format", "{{.Driver}}"] in host.calls
    host = make()
    host.overrides["docker info"] = (0, "overlayfs\n")
    assert run_host(host) == 1
    out = capsys.readouterr().out
    assert "docker-driver" in out and "overlayfs" in out


def test_docker_driver_fails_when_docker_info_fails(capsys):
    assert run_host(edge_host(**{"docker info": (1, "permission denied while trying to connect to the Docker daemon socket")})) == 1
    assert "permission denied" in capsys.readouterr().out


def test_docker_driver_is_not_checked_on_access(capsys):
    host = FakeHost("access", {"ens160": "10.20.0.5"}, [MGMT_DEFAULT])
    run_host(host)
    assert not [call for call in host.calls if call[0] == "docker"]


def monitoring_host(stat):
    return FakeHost("monitoring", {"ens160": "10.20.0.10"}, [MGMT_DEFAULT, {"dst": "10.30.0.0/24", "gateway": "10.20.0.5", "dev": "ens160"}], {"stat -c %U:%G %a /var/lib/node_exporter/textfile_collector": (0, stat)})


@pytest.mark.parametrize("stat,code", [
    ("root:agri 2775\n", 0),
    ("root:node_exporter 755\n", 1),
    ("root:node_exporter 2775\n", 1),
    ("root:root 2775\n", 1),
    ("root:agri 755\n", 1),
])
def test_monitoring_textfile_directory_must_be_open_to_the_writer_group(stat, code, capsys):
    assert run_host(monitoring_host(stat), "--no-iperf") == code
    assert "textfile-dir" in capsys.readouterr().out


def test_unknown_host_is_an_argument_error(capsys):
    assert verify.main(["--host", "moon", "--no-csv", "--dry-run"]) == 2


def test_dry_run_runs_nothing_and_writes_no_csv(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    host = fog_host()
    assert verify.main(["--host", "fog", "--dry-run"], runner=host.run, fetcher=host.fetch) == 0
    assert host.calls == []
    assert list(tmp_path.iterdir()) == []
    assert "DRY" in capsys.readouterr().out


def test_csv_output(tmp_path, capsys):
    path = tmp_path / "out.csv"
    host = fog_host()
    assert verify.main(["--host", "fog", "--csv", str(path)], runner=host.run, fetcher=host.fetch) == 0
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert rows and {"ts", "host", "check", "status"} <= set(rows[0])
