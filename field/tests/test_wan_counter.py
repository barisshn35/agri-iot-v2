import csv
import io
import re

import pytest

from conftest import needs_bash, posix

pytestmark = needs_bash
METRICS_START = 'gw_routed_messages_total{kind="sensors",outcome="queued"} 10.0\n'
METRICS_STOP = 'gw_routed_messages_total{kind="sensors",outcome="queued"} 40.0\ngw_routed_messages_total{kind="power",outcome="queued"} 5.0\ngw_routed_messages_total{kind="sensors",outcome="lost"} 7.0\n'


def fake_compose(lab, mode, broken=False):
    folder = lab.tmp / "compose"
    (folder / "hub").mkdir(parents=True, exist_ok=True)
    (folder / "hub" / "placement.env").write_text(f"PLACEMENT={mode}\n", encoding="utf-8", newline="\n")
    body = "exit 1\n" if broken else 'cat "$FAKE_DIR/metrics.txt"\n'
    (folder / "compose.sh").write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8", newline="\n")
    return {"COMPOSE_DIR": posix(folder)}


def counters(lab):
    lab.set_counters(cloud_tx=(11, 2200), cloud_rx=(9, 900), mgmt_tx=(100, 12000), mgmt_rx=(50, 3000))


def row(lab, run_id="f1-cloud-tls1-k00"):
    text = (lab.data / "wan-counter" / f"{run_id}.csv").read_text(encoding="utf-8")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == 1
    return rows[0]


@pytest.mark.parametrize("args", [[], ["start"], ["moon", "a"], ["start", "bad id"], ["stop"], ["start", "a", "b"], ["start", "a", "--bogus"]])
def test_argument_validation(lab, args):
    assert lab.run("wan-counter.sh", *args, "--dry-run").rc == 2


def test_dry_run_writes_nothing(lab):
    start = lab.run("wan-counter.sh", "start", "r1", "--dry-run")
    stop = lab.run("wan-counter.sh", "stop", "r1", "--dry-run")
    assert start.rc == 0 and stop.rc == 0, start.err + stop.err
    assert lab.events() == []
    assert not lab.data.exists()
    assert "cloud_tx_bytes" in stop.out and "mgmt_bytes" in stop.out


def test_counts_the_docker_path_and_the_host_path(lab):
    assert lab.run("wan-counter.sh", "start", "r1").rc == 0
    rules = lab.rules()
    forward = rules.split("chain forward", 1)[1].split("}", 1)[0]
    assert "ip daddr 203.0.113.10 tcp dport 8883 counter name cloud_tx" in forward
    assert "ip saddr 203.0.113.10 tcp sport 8883 counter name cloud_rx" in forward
    output = rules.split("chain output", 1)[1].split("}", 1)[0]
    assert "ip daddr 203.0.113.10 tcp dport 8883 counter name cloud_tx" in output


def test_tunnel_is_counted_only_in_mgmt(lab):
    lab.run("wan-counter.sh", "start", "r1")
    rules = lab.rules()
    assert "udp dport 51820 counter name mgmt_tx" in rules
    assert "udp sport 51820 counter name mgmt_rx" in rules
    for line in rules.splitlines():
        if "cloud_" in line and "counter name" in line:
            assert "udp" not in line
            assert "tcp" in line and "8883" in line
    assert "mgmt" not in rules.split("chain forward", 1)[1].split("}", 1)[0]


def test_stop_writes_the_row_and_removes_the_table(lab):
    counters(lab)
    lab.run("wan-counter.sh", "start", "f1-cloud-tls1-k00")
    assert lab.tables() == ["agri_wan_counter"]
    result = lab.run("wan-counter.sh", "stop", "f1-cloud-tls1-k00")
    assert result.rc == 0, result.err
    values = row(lab)
    assert values["cloud_tx_bytes"] == "2200" and values["cloud_rx_bytes"] == "900"
    assert values["cloud_tx_packets"] == "11" and values["cloud_rx_packets"] == "9"
    assert values["mgmt_bytes"] == "15000"
    assert values["cloud_address"] == "203.0.113.10" and values["cloud_port"] == "8883"
    assert re.fullmatch(r"\d+\.\d{3}", values["start_ts"]) and re.fullmatch(r"\d+\.\d{3}", values["stop_ts"])
    assert lab.tables() == []
    assert "cloud_tx_bytes" in result.out and "2200" in result.out


def test_header_is_exact(lab):
    counters(lab)
    lab.run("wan-counter.sh", "start", "r1")
    lab.run("wan-counter.sh", "stop", "r1")
    header = (lab.data / "wan-counter" / "r1.csv").read_text(encoding="utf-8").splitlines()[0]
    assert header == "run_id,start_ts,stop_ts,cloud_address,cloud_port,cloud_tx_bytes,cloud_rx_bytes,cloud_tx_packets,cloud_rx_packets,messages,mgmt_bytes"


def test_stop_without_start_fails(lab):
    assert lab.run("wan-counter.sh", "stop", "r1").rc == 1


def test_stop_of_another_run_fails(lab):
    counters(lab)
    lab.run("wan-counter.sh", "start", "r1")
    result = lab.run("wan-counter.sh", "stop", "r2")
    assert result.rc == 1 and "r1" in result.err
    assert lab.tables() == ["agri_wan_counter"]


def test_start_refuses_a_running_counter_unless_forced(lab):
    lab.run("wan-counter.sh", "start", "r1")
    assert lab.run("wan-counter.sh", "start", "r2").rc == 3
    assert lab.run("wan-counter.sh", "start", "r2", "--force").rc == 0
    assert lab.tables() == ["agri_wan_counter"]


def test_requires_root(lab):
    lab.tool("id", "#!/usr/bin/env bash\necho 1000\n")
    assert lab.run("wan-counter.sh", "start", "r1").rc == 1


def test_needs_a_cloud_address(lab):
    lab.hub_env.write_text("", encoding="utf-8")
    assert lab.run("wan-counter.sh", "start", "r1").rc == 2


def test_cloud_mode_messages_are_routed_minus_lost(lab):
    counters(lab)
    env = fake_compose(lab, "cloud")
    lab.set_metrics(METRICS_START)
    lab.run("wan-counter.sh", "start", "r1", env=env)
    lab.set_metrics(METRICS_STOP)
    assert lab.run("wan-counter.sh", "stop", "r1", env=env).rc == 0
    assert row(lab, "r1")["messages"] == "35"


@pytest.mark.parametrize("mode", ["edge", "fog"])
def test_other_modes_send_no_messages_to_the_cloud(lab, mode):
    counters(lab)
    env = fake_compose(lab, mode)
    lab.set_metrics(METRICS_STOP)
    lab.run("wan-counter.sh", "start", "r1", env=env)
    lab.run("wan-counter.sh", "stop", "r1", env=env)
    assert row(lab, "r1")["messages"] == "0"


def test_gateway_without_a_sample_yet_counts_from_zero(lab):
    counters(lab)
    env = fake_compose(lab, "cloud")
    lab.set_metrics("gw_info 1\n")
    lab.run("wan-counter.sh", "start", "r1", env=env)
    lab.set_metrics(METRICS_START)
    lab.run("wan-counter.sh", "stop", "r1", env=env)
    assert row(lab, "r1")["messages"] == "10"


def test_gateway_restart_leaves_messages_empty_and_warns(lab):
    counters(lab)
    env = fake_compose(lab, "cloud")
    lab.set_metrics(METRICS_STOP)
    lab.run("wan-counter.sh", "start", "r1", env=env)
    lab.set_metrics(METRICS_START)
    result = lab.run("wan-counter.sh", "stop", "r1", env=env)
    assert result.rc == 0
    assert "messages left empty" in result.err
    assert row(lab, "r1")["messages"] == ""
    assert row(lab, "r1")["cloud_tx_bytes"] == "2200"


def test_unreadable_gateway_leaves_messages_empty(lab):
    counters(lab)
    env = fake_compose(lab, "cloud", broken=True)
    lab.run("wan-counter.sh", "start", "r1", env=env)
    assert lab.run("wan-counter.sh", "stop", "r1", env=env).rc == 0
    assert row(lab, "r1")["messages"] == ""
