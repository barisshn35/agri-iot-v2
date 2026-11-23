from __future__ import annotations

import http.server
import json
import re
import threading
import urllib.parse
from types import SimpleNamespace

import pytest
from conftest import CHRONY_OK, EXPERIMENTS, REPO, Rig

from agri_exp import collect, prom
from agri_exp.envconfig import PLACEMENT_TABLE


def test_cpu_query_uses_a_60_second_rate_and_memory_is_working_set():
    assert "rate(container_cpu_usage_seconds_total" in prom.CONTAINER_QUERIES["cpu_cores"]
    assert "[60s]" in prom.CONTAINER_QUERIES["cpu_cores"]
    assert "container_memory_working_set_bytes" in prom.CONTAINER_QUERIES["memory_bytes"]
    assert 'job="cadvisor"' in prom.CONTAINER_QUERIES["memory_bytes"]


def test_service_metric_query_wraps_only_the_moments_with_a_since():
    plain = prom.service_metric_query("vs_messages_published_total", 1000.0)
    assert plain == 'vs_messages_published_total{job=~"decision|gateway|vsensors",vm!="hub"}'
    wrapped = prom.service_metric_query("vs_messages_published_total", 1000.0, 879.4)
    assert wrapped == f"last_over_time({plain}[{121 + prom.LAST_SAMPLE_PAD_S}s])"


def test_real_http_client_against_a_local_fake_prometheus(tmp_path):
    rig = Rig(tmp_path)
    rig.testbed.config = {"arch": "fog", "publisher": "direct", "store_forward": "off"}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = rig.testbed.http_get(f"http://fake{self.path}").encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *arguments):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = prom.Prometheus(f"http://127.0.0.1:{server.server_address[1]}")
        services = collect.expected_services("fog", rig.env.edges, rig.testbed.table)
        check = prom.check_store_forward(client, 1790000000.0, "fog", services, False)
        rows, seen, running = prom.collect_resources(client, "r", 1790000000.0, 1790000100.0, 10)
    finally:
        server.shutdown()
        server.server_close()
    assert check["ok"]
    assert ("fog", "decision") in seen["cpu_cores"]
    assert ("fog", "decision") in running
    assert any(row["series"] == "vm_cpu_pct" for row in rows)
    assert client.failures == []


def test_prometheus_error_answers_are_recorded_after_retry():
    calls = []

    def get(url):
        calls.append(url)
        return json.dumps({"status": "error", "error": "bad"})

    client = prom.Prometheus("http://x", get=get)
    assert client.query("up", 1.0) == []
    assert len(calls) == 2
    assert "status error" in client.failures[0]


def test_prometheus_not_json_is_a_failure():
    client = prom.Prometheus("http://x", get=lambda url: "<html>", attempts=1)
    assert client.query_range("up", 1.0, 2.0, 1) == []
    assert client.failures


def test_placement_filters_hub_rows():
    table = collect.load_placement(PLACEMENT_TABLE)
    assert {vm for _, vm in table} == {"edge", "fog", "cloud"}
    assert table[("edge", "edge")] == ["vsensors", "gateway", "decision"]
    assert table[("fog", "fog")] == ["mosquitto", "gateway", "decision"]
    assert table[("cloud", "cloud")] == ["mosquitto", "decision"]


def test_expected_services_expand_every_edge():
    table = collect.load_placement(PLACEMENT_TABLE)
    expected = collect.expected_services("edge", ("edge1", "edge2", "edge3"), table)
    assert ("edge3", "decision") in expected
    assert ("fog", "mosquitto") in expected
    assert ("fog", "gateway") not in expected


def test_bad_placement_row_is_an_error(tmp_path):
    path = tmp_path / "placement.tsv"
    path.write_text("edge edge vsensors\n", encoding="utf-8")
    with pytest.raises(ValueError):
        collect.load_placement(path)
    with pytest.raises(ValueError):
        collect.expected_services("edge", ("edge1",), {})


def test_split_container_names():
    assert prom.split_container("agri-edge-vsensors-1") == "vsensors"
    assert prom.split_container("agri-fog-mosquitto-exporter-1") == "mosquitto-exporter"
    assert prom.split_container("agri-monitor-prometheus-1") is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("wan_state=down ts=100.5\nwan_state=up ts=130.75\n", {"down_ts": 100.5, "up_ts": 130.75}),
        ("wan_state=down ts=100\n", {"down_ts": 100.0, "up_ts": None}),
        ("noise\nwan_state=sideways ts=1\n", {"down_ts": None, "up_ts": None}),
        ("", {"down_ts": None, "up_ts": None}),
    ],
)
def test_parse_outage_stdout(text, expected):
    assert collect.parse_outage_stdout(text) == expected


def test_parse_wan_counters_needs_all_four():
    full = (
        '# HELP x\nagri_wan_tx_bytes_total{iface="wan-a"} 1\nagri_wan_tx_bytes_total{iface="wan-b"} 2\n'
        'agri_wan_rx_bytes_total{iface="wan-a"} 3\nagri_wan_rx_bytes_total{iface="wan-b"} 4\n'
    )
    assert collect.parse_wan_counters(full)["wan-b"] == {"tx_bytes": 2, "rx_bytes": 4}
    assert collect.parse_wan_counters('agri_wan_tx_bytes_total{iface="wan-a"} 1\n') == {}


MONITORING_IP = "10.20.0.10"
CLIENT = "0A14000A,10.20.0.10,9,1790000000.0,0.0000021,0.0000012,0.0000030,1.0,0.0,0.01,0.0004,0.0002,64.0,Normal\n"
SOURCES = "^,*,10.20.0.10,8,6,377,20,-0.000180,-0.000190,0.000050\n^,?,10.20.0.99,3,6,0,-,0.020,0.020,0.001\n"
STATS = "10.20.0.10,12,7,708,0.001,0.034,-0.000004,0.000032\n10.20.0.99,0,0,0,0.000,2000.000,0.000000,4.000000\n"
LOCAL = "7F7F0101,,8,1790000000.0,0.031,0.0,0.0,1.0,0.0,0.01,0.0,0.0,64.0,Normal\n"
POOL = "B97DBE38,185.125.190.56,3,1790000000.0,0.0021,0.0003,0.053,1.0,0.0,0.01,0.02,0.001,64.0,Normal\n"


def test_parse_chrony_sources_keys_by_address():
    sources = collect.parse_chrony_sources(CLIENT + SOURCES)
    assert set(sources) == {"10.20.0.10", "10.20.0.99"}
    assert sources["10.20.0.10"]["state"] == "*"
    assert sources["10.20.0.10"]["offset_ms"] == pytest.approx(-0.18)
    assert collect.parse_chrony_sources(CLIENT) == {}


def test_client_offset_is_the_filtered_sourcestats_estimate_not_the_last_sample():
    clock = collect.clock_against_reference(CLIENT + SOURCES + STATS, MONITORING_IP, False)
    assert clock["basis"] == "sourcestats" and clock["tracks_reference"] is True and clock["ok"] is True
    assert clock["offset_ms"] == pytest.approx(-0.004)
    assert clock["std_dev_ms"] == pytest.approx(0.032)
    assert clock["last_sample_ms"] == pytest.approx(-0.18)
    assert clock["system_offset_ms"] == pytest.approx(0.0021)


def test_one_wild_last_sample_does_not_change_the_offset():
    wild = SOURCES.replace("-0.000180", "0.017781", 1)
    clock = collect.clock_against_reference(CLIENT + wild + STATS, MONITORING_IP, False)
    assert clock["last_sample_ms"] == pytest.approx(17.781)
    assert clock["offset_ms"] == pytest.approx(-0.004)
    assert clock["ok"] is True


def test_client_far_from_monitoring_fails_even_with_small_system_time():
    far = STATS.replace("-0.000004", "0.004500", 1)
    clock = collect.clock_against_reference(CLIENT + SOURCES + far, MONITORING_IP, False)
    assert clock["offset_ms"] == pytest.approx(4.5)
    assert clock["system_offset_ms"] < collect.CHRONY_TARGET_MS
    assert clock["ok"] is False


def test_large_system_time_fails_even_with_a_small_source_offset():
    slewing = CLIENT.replace("0.0000021", "0.0031", 1)
    clock = collect.clock_against_reference(slewing + SOURCES + STATS, MONITORING_IP, False)
    assert clock["system_offset_ms"] == pytest.approx(3.1) and clock["ok"] is False


def test_no_sourcestats_means_no_offset():
    clock = collect.clock_against_reference(CLIENT + SOURCES, MONITORING_IP, False)
    assert clock["offset_ms"] is None and clock["ok"] is False


def test_leap_not_normal_fails():
    clock = collect.clock_against_reference(CLIENT.replace("Normal", "Not synchronised") + SOURCES + STATS, MONITORING_IP, False)
    assert clock["ok"] is False


@pytest.mark.parametrize(
    "arch,outage,path",
    [
        ("edge", False, ["edge1", "edge2"]),
        ("fog", False, ["edge1", "edge2", "fog"]),
        ("cloud", False, ["edge1", "edge2", "cloud"]),
        ("fog", True, ["edge1", "edge2", "fog", "router", "monitoring"]),
        ("cloud", True, ["edge1", "edge2", "cloud", "router", "monitoring"]),
    ],
)
def test_timestamp_path_follows_the_placement(arch, outage, path):
    table = collect.load_placement(collect_table())
    assert collect.timestamp_path(arch, ["edge1", "edge2"], table, outage) == path


def test_client_on_another_source_does_not_track_monitoring():
    other = CLIENT.replace("0A14000A,10.20.0.10", "B97DBE38,185.125.190.56", 1)
    clock = collect.clock_against_reference(other + SOURCES.replace("^,*,", "^,-,", 1), MONITORING_IP, False)
    assert clock["tracks_reference"] is False and clock["ok"] is False
    missing = collect.clock_against_reference(CLIENT, MONITORING_IP, False)
    assert missing["offset_ms"] is None and missing["tracks_reference"] is False and missing["ok"] is False


def test_monitoring_is_the_reference_and_its_utc_offset_is_not_counted():
    clock = collect.clock_against_reference(LOCAL, MONITORING_IP, True)
    assert clock["basis"] == "reference" and clock["offset_ms"] == 0.0
    assert clock["system_offset_ms"] == pytest.approx(31.0)
    assert clock["local_reference"] is True and clock["ok"] is True
    assert collect.clock_against_reference(POOL, MONITORING_IP, True)["local_reference"] is False
    assert collect.clock_against_reference("506 Cannot talk to chronyd", MONITORING_IP, True) is None


def test_parse_chrony():
    parsed = collect.parse_chrony(CHRONY_OK)
    assert parsed["offset_ms"] == pytest.approx(0.2)
    assert parsed["ok"] is True
    assert collect.parse_chrony("506 Cannot talk to chronyd") is None
    far = CHRONY_OK.replace("0.0002,", "0.5,", 1)
    assert collect.parse_chrony(far)["ok"] is False


def test_parse_labels_requires_the_exact_header():
    assert collect.parse_labels("") is None
    assert collect.parse_labels("device_id,ts\nx,1\n") is None
    rows = collect.parse_labels("run_id,device_id,ts,seq,kind,field,episode\nr,d,1.5,2,stuck,temp_c,4\n")
    assert rows == [{"run_id": "r", "device_id": "d", "ts": "1.5", "seq": "2", "kind": "stuck", "field": "temp_c", "episode": "4"}]
    assert collect.parse_labels("run_id,device_id,ts,seq,kind,field,episode\n") == []


def test_merge_labels_is_sorted_by_time(tmp_path):
    head = "run_id,device_id,ts,seq,kind,field,episode\n"
    answers = {
        "edge1": SimpleNamespace(rc=0, stdout=head + "r,a,5.0,1,spike,temp_c,1\n"),
        "edge2": SimpleNamespace(rc=0, stdout=head + "r,b,2.0,1,spike,temp_c,1\n"),
    }
    warnings = []
    info = collect.merge_labels(tmp_path, "r", answers, warnings)
    assert info["file"] == "labels.csv"
    assert (tmp_path / "labels.csv").read_text(encoding="utf-8").splitlines()[1].startswith("r,b,2.0")
    assert warnings == []


def test_index_keeps_one_row_per_run(tmp_path):
    path = tmp_path / "index.csv"
    collect.update_index(path, {"run_id": "a", "status": "failed"})
    collect.update_index(path, {"run_id": "b", "status": "ok"})
    collect.update_index(path, {"run_id": "a", "status": "ok"})
    text = path.read_text(encoding="utf-8").splitlines()
    assert text[0].split(",") == collect.INDEX_COLUMNS
    assert len(text) == 3


def test_git_head_parser():
    assert collect.parse_git_head("nonsense") == {"commit": None, "date": None}
    assert collect.parse_git_head("a" * 40 + " 2026-01-01\n")["commit"] == "a" * 40


def test_readme_lists_every_column_and_meta_key(tmp_path):
    readme = (EXPERIMENTS / "README.md").read_text(encoding="utf-8")
    section = readme.split("## Run data layout", 1)[1]
    for columns in (
        collect.RESULT_COLUMNS,
        collect.ANOMALY_COLUMNS,
        collect.READING_COLUMNS,
        collect.LABEL_COLUMNS,
        collect.ROUTER_COLUMNS,
        collect.RESOURCE_COLUMNS,
        collect.SERVICE_METRIC_COLUMNS,
        collect.OUTAGE_COLUMNS,
        collect.INDEX_COLUMNS,
    ):
        assert ",".join(columns) in section
    rig = Rig(tmp_path)
    from conftest import one_run_matrix

    _, _, meta = rig.run_single(one_run_matrix())
    for key in meta:
        assert f"`{key}`" in section, key
    for series in ("container_cpu_cores", "overhead_cadvisor_cpu_cores", "overhead_mosquitto_exporter_memory_bytes", "vm_cpu_pct"):
        assert f"`{series}`" in section
    for metric in prom.SERVICE_METRICS:
        assert f"`{metric}`" in section


def collect_table():
    from agri_exp.envconfig import PLACEMENT_TABLE

    return PLACEMENT_TABLE


def last_sample_client(series):
    def get(url):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["query"][0]
        result = series if query == prom.LAST_SAMPLE else []
        return json.dumps({"status": "success", "data": {"resultType": "matrix", "result": result}})

    return prom.Prometheus("http://x", get=get)


def test_series_whose_last_sample_is_before_the_window_is_not_running():
    start = 1790000000.0
    stale = {"metric": {"vm": "cloud", "name": "agri-cloud-decision-1"}, "values": [[start, str(start - 90)], [start + 60, str(start - 90)]]}
    live = {"metric": {"vm": "fog", "name": "agri-fog-decision-1"}, "values": [[start, str(start - 4)], [start + 60, str(start + 58)]]}
    running = prom.running_in_window(last_sample_client([stale, live]), start, start + 600, 10)
    assert running == {("fog", "decision")}


def test_foreign_container_with_samples_inside_the_window_is_running():
    start = 1790000000.0
    foreign = {"metric": {"vm": "edge1", "name": "agri-edge-gateway-1"}, "values": [[start + 10, str(start + 9)]]}
    assert prom.running_in_window(last_sample_client([foreign]), start, start + 600, 10) == {("edge1", "gateway")}


def test_no_last_sample_series_gives_no_filter():
    assert prom.running_in_window(last_sample_client([]), 1790000000.0, 1790000600.0, 10) is None


def test_container_queries_use_only_cadvisor_metrics_prometheus_keeps():
    config = (REPO / "monitor" / "prometheus" / "prometheus.yml").read_text(encoding="utf-8")
    kept = set(re.search(r"regex: (container_\S+)", config).group(1).split("|"))
    used = set(re.findall(r"(container_[a-z_]+)\{", " ".join([prom.LAST_SAMPLE, *prom.CONTAINER_QUERIES.values()])))
    assert used and used <= kept
