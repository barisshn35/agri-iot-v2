from __future__ import annotations

import csv
import gzip
import json
import math

import pytest
from conftest import one_run_matrix

from agri_exp import collect, prom
from agri_exp.orchestrator import PHASES, CampaignAbort
from agri_exp.remote import Result
from agri_exp.state import RUNNING, StateFile


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def header(path):
    return path.read_text(encoding="utf-8").splitlines()[0].split(",")


def outage_factors(**extra):
    return {"outage_s": [30], "store_forward": [True], **extra}


@pytest.mark.parametrize("arch", ["edge", "fog", "cloud"])
def test_clean_run_is_ok_and_writes_every_file(rig, arch):
    status, run_dir, meta = rig.run_single(one_run_matrix(arch=[arch]))
    assert status == "ok"
    assert meta["status"] == "ok"
    assert meta["gaps"] == []
    assert header(run_dir / "results.csv") == collect.RESULT_COLUMNS
    assert header(run_dir / "anomaly.csv") == collect.ANOMALY_COLUMNS
    assert header(run_dir / "labels.csv") == ["run_id", "device_id", "ts", "seq", "kind", "field", "episode"]
    assert header(run_dir / "resources.csv") == collect.RESOURCE_COLUMNS
    assert header(run_dir / "service_metrics.csv") == collect.SERVICE_METRIC_COLUMNS
    assert header(run_dir / "router_counters.csv") == collect.ROUTER_COLUMNS
    assert (run_dir / "mqtt_fog.jsonl.gz").exists()
    assert (run_dir / "mqtt_cloud.jsonl.gz").exists()
    assert not (run_dir / "mqtt_fog.jsonl").exists()
    assert not (run_dir / "outage.csv").exists()
    assert not (run_dir / "readings.csv").exists()
    index = read_csv(rig.campaign_dir / "index.csv")
    assert [row["status"] for row in index] == ["ok"]
    assert header(rig.campaign_dir / "index.csv") == collect.INDEX_COLUMNS


def test_placement_passes_follow_the_interface(rig):
    rig.run_single(one_run_matrix())
    switch = [c for c in rig.testbed.log if "switch-placement.sh" in c.argv]
    assert [c.vm for c in switch] == ["edge1", "edge2", "fog", "cloud", "cloud", "fog", "edge1", "edge2"]
    for command in switch[:4]:
        assert "--reset-state" in command.argv and "--no-up" in command.argv
        assert command.argv[:2] == ("bash", "switch-placement.sh")
    for command in switch[4:]:
        for flag in ("--metrics", "--no-fleet", "--wait"):
            assert flag in command.argv
        assert "--reset-state" not in command.argv
    texts = rig.testbed.texts()
    profile_at = next(i for i, text in enumerate(texts) if "wan-profile.sh good" in text)
    first_switch = next(i for i, text in enumerate(texts) if "switch-placement.sh" in text)
    fleet_up = [i for i, text in enumerate(texts) if "up -d vsensors" in text]
    fleet_stop = [i for i, text in enumerate(texts) if "stop vsensors" in text]
    stack_stop = [i for i, text in enumerate(texts) if "stop-services.sh" in text]
    assert profile_at < first_switch < fleet_up[0] < fleet_stop[0] < stack_stop[0]
    assert len(fleet_up) == len(fleet_stop) == 2
    assert texts[profile_at].startswith("sudo -n /opt/agri-router/wan-profile.sh")


def test_devices_are_split_over_inventory_edges(tmp_path):
    from conftest import Rig

    rig = Rig(tmp_path, edges=3)
    status, _, meta = rig.run_single(one_run_matrix(devices=[10]))
    assert status == "ok"
    assert meta["devices_per_edge"] == {"edge1": 4, "edge2": 3, "edge3": 3}
    assert "edge3/vsensors" in meta["expected_containers"]
    settings = [c for c in rig.testbed.log if "--wait" in c.argv and c.vm == "edge3"][0]
    assert "DEVICES=3" in settings.argv and "EXPERIMENT_DEVICES=10" in settings.argv


def test_results_deduplicated_across_copies_and_foreign_runs_dropped(rig):
    original_tick = rig.testbed.tick

    def tick_with_extras():
        original_tick()
        if rig.testbed.fleet:
            rig.brokers[rig.env.brokers["cloud"].host].inject(
                "agri/results/fog",
                {"msg_id": "other.vs-edge1-0000.1", "arch": "fog", "profile": "good", "devices": 10, "t_sensor": 1790000000.0, "t_decision": 1790000000.1, "t_actuator": 1790000000.2},
            )
            rig.brokers[rig.env.brokers["fog"].host].inject("agri/results/fog", b"not json")

    rig.testbed.tick = tick_with_extras
    status, run_dir, meta = rig.run_single(one_run_matrix())
    rows = read_csv(run_dir / "results.csv")
    assert status == "invalid"
    assert f"{meta['messages']['foreign_run']} messages of another run arrived during this run (foreign_run)" in meta["error"]
    assert len({row["msg_id"] for row in rows}) == len(rows) > 0
    assert meta["messages"]["results"]["duplicates"] == len(rows)
    assert meta["messages"]["foreign_run"] > 0
    assert meta["messages"]["rejected"]["bad_json"] > 0
    assert rows[0]["latency_ms"] == "200.0"
    with gzip.open(run_dir / "mqtt_fog.jsonl.gz", "rt", encoding="utf-8") as stream:
        assert "agri/results/fog" in stream.readline()


def test_copies_on_both_brokers_prefer_the_primary(rig):
    original_tick = rig.testbed.tick

    def mirrored():
        original_tick()
        if rig.testbed.fleet:
            run_id = rig.testbed.config["run_id"]
            result = {"msg_id": f"{run_id}.vs-edge1-0000.0", "arch": "fog", "profile": "good", "devices": 10, "t_sensor": 1790000000.0, "t_decision": 1790000000.1, "t_actuator": 1790000000.2}
            rig.brokers[rig.env.brokers["cloud"].host].inject("agri/results/fog", result)

    rig.testbed.tick = mirrored
    status, run_dir, meta = rig.run_single(one_run_matrix())
    assert status == "ok"
    rows = read_csv(run_dir / "results.csv")
    assert {row["broker"] for row in rows} == {"fog"}
    assert meta["messages"]["results"]["per_broker"] == {"fog": len(rows)}


def test_missing_expected_container_is_incomplete_and_listed(rig):
    rig.testbed.missing_series = {("fog", "decision")}
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "incomplete"
    assert "fog/decision/cpu_cores" in meta["missing_containers"]
    assert "fog/decision/memory_bytes" in meta["missing_containers"]
    assert any(gap["kind"] == "container_series" for gap in meta["gaps"])


def test_expected_containers_come_from_placement_without_hub_rows(rig):
    _, _, meta = rig.run_single(one_run_matrix(arch=["cloud"]))
    assert meta["expected_containers"] == sorted(
        ["cloud/mosquitto", "cloud/decision", "fog/mosquitto", "fog/gateway", "edge1/vsensors", "edge2/vsensors"]
    )
    assert not any("nodewatch" in name for name in meta["expected_containers"])


def test_overhead_goes_on_separate_rows(rig):
    _, run_dir, _ = rig.run_single(one_run_matrix())
    rows = read_csv(run_dir / "resources.csv")
    series = {row["series"] for row in rows}
    assert {"container_cpu_cores", "container_memory_bytes", "overhead_cadvisor_cpu_cores", "overhead_cadvisor_memory_bytes", "overhead_mosquitto_exporter_cpu_cores", "overhead_mosquitto_exporter_memory_bytes", "vm_cpu_pct"} <= series
    container_services = {row["service"] for row in rows if row["series"].startswith("container_")}
    assert "cadvisor" not in container_services
    assert "mosquitto-exporter" not in container_services


@pytest.mark.parametrize("name", ["fog", "cloud"])
def test_unreachable_broker_fails_the_run_at_the_session_purge(rig, name):
    rig.unreachable = {rig.env.brokers[name].host}
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "failed"
    purge = meta["session_purge"]
    assert purge["status"] == "fail"
    assert purge["purge"]["brokers"][name]["purged"] == 0
    assert "broker sessions not empty before the services" in meta["error"] and f"{name}: no clean connection for" in meta["error"]
    assert "services" not in [phase for _, phase in rig.phases]
    tried = [entry for entry in rig.connections if entry[1] == rig.env.brokers[name].host]
    assert len(tried) == 1


def test_broker_lost_during_run_is_incomplete(rig):
    original_tick = rig.testbed.tick

    def tick_and_drop():
        original_tick()
        if rig.testbed.fleet:
            rig.brokers[rig.env.brokers["cloud"].host].sessions["orchestrator-cloud"].drop()

    rig.testbed.tick = tick_and_drop
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "incomplete"
    assert any("not connected at the end" in gap["detail"] for gap in meta["gaps"])


def test_store_forward_off_verified_is_ok(rig):
    status, _, meta = rig.run_single(one_run_matrix(outage_s=[30], store_forward=[False]))
    assert status == "ok"
    check = meta["store_forward_check"]
    assert check["expected"] == "off"
    assert check["verified"] and check["ok"]
    assert {(entry["vm"], entry["service"]) for entry in check["services"]} == {("fog", "gateway"), ("fog", "decision")}
    switch = [c for c in rig.testbed.log if "--wait" in c.argv and c.vm == "fog"][0]
    assert switch.argv[switch.argv.index("--gateway-publisher") + 1] == "direct"
    assert switch.argv[switch.argv.index("--store-and-forward") + 1] == "off"


def test_store_forward_off_with_gateway_still_queueing_is_invalid(rig):
    rig.testbed.forced_publisher = {"fog": "sf_queue"}
    status, _, meta = rig.run_single(one_run_matrix(outage_s=[30], store_forward=[False]))
    assert status == "invalid"
    assert meta["store_forward_check"]["mismatch"]


def test_store_forward_off_with_decision_queue_on_is_invalid(rig):
    rig.testbed.forced_enabled = {("fog", "decision"): 1.0}
    status, _, _ = rig.run_single(one_run_matrix(outage_s=[30], store_forward=[False]))
    assert status == "invalid"


def test_store_forward_off_not_verifiable_is_invalid(rig):
    rig.testbed.no_sf_series = True
    status, _, meta = rig.run_single(one_run_matrix(outage_s=[30], store_forward=[False]))
    assert status == "invalid"
    assert not meta["store_forward_check"]["verified"]
    assert "no metric series" in meta["error"]


def test_store_forward_off_prometheus_down_is_invalid(rig):
    rig.testbed.prometheus_down = True
    status, _, meta = rig.run_single(one_run_matrix(outage_s=[30], store_forward=[False]))
    assert status == "invalid"
    assert any(gap["kind"] == "prometheus" for gap in meta["gaps"])


def test_store_forward_on_not_verifiable_is_incomplete(rig):
    rig.testbed.no_sf_series = True
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "incomplete"
    assert any(gap["kind"] == "store_forward_unverified" for gap in meta["gaps"])


def test_store_forward_on_with_direct_publisher_is_invalid(rig):
    rig.testbed.forced_publisher = {"fog": "direct"}
    status, _, _ = rig.run_single(one_run_matrix())
    assert status == "invalid"


def test_edge_placement_checks_every_edge(rig):
    rig.testbed.forced_publisher = {"edge2": "sf_queue"}
    status, _, meta = rig.run_single(one_run_matrix(arch=["edge"], outage_s=[30], store_forward=[False]))
    assert status == "invalid"
    assert {entry["vm"] for entry in meta["store_forward_check"]["services"]} == {"edge1", "edge2"}


def test_prometheus_down_on_run_is_incomplete(rig):
    rig.testbed.prometheus_down = True
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "incomplete"
    assert {gap["kind"] for gap in meta["gaps"]} >= {"prometheus", "container_series", "service_counters"}


def test_labels_merged_from_all_edges(rig):
    _, run_dir, meta = rig.run_single(one_run_matrix())
    rows = read_csv(run_dir / "labels.csv")
    assert {row["device_id"] for row in rows} == {"vs-edge1-0000", "vs-edge2-0000"}
    assert meta["labels"]["file"] == "labels.csv"
    assert not (run_dir / "partial-labels.csv").exists()


def test_label_missing_from_one_edge_gives_partial_file_and_warning(rig):
    rig.testbed.labels_missing = {"edge2"}
    status, run_dir, meta = rig.run_single(one_run_matrix())
    assert status == "ok"
    assert not (run_dir / "labels.csv").exists()
    assert {row["device_id"] for row in read_csv(run_dir / "partial-labels.csv")} == {"vs-edge1-0000"}
    assert meta["labels"]["missing_edges"] == ["edge2"]
    assert any("partial-labels.csv" in warning for warning in meta["warnings"])


def test_stale_label_rows_are_dropped_with_a_warning(rig):
    rig.testbed.labels_stale = True
    rig.testbed.old_labels = {"edge1"}
    _, run_dir, meta = rig.run_single(one_run_matrix())
    assert read_csv(run_dir / "labels.csv") == []
    assert any("belong to another run" in warning for warning in meta["warnings"])
    assert any("old labels.csv still present on edge1" in warning for warning in meta["warnings"])


def test_anomaly_drops_stay_ok_and_are_in_the_data(rig):
    rig.testbed.metric_values = {"decision_anomaly_dropped_total": 42.0, "sf_lost_messages_total": 3.0}
    status, run_dir, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    assert status == "ok"
    assert meta["counters"]["decision_anomaly_dropped_total"] == 84.0
    rows = [row for row in read_csv(run_dir / "service_metrics.csv") if row["metric"] == "decision_anomaly_dropped_total"]
    assert {row["phase"] for row in rows} == {"start", "end", "final"}
    assert {row["vm"] for row in rows} == {"edge1", "edge2"}
    assert any("anomaly scoring dropped" in warning for warning in meta["warnings"])


@pytest.mark.parametrize("arch", ["edge", "fog", "cloud"])
def test_stopped_vsensors_counters_come_from_their_last_sample(rig, arch):
    status, run_dir, meta = rig.run_single(one_run_matrix(arch=[arch]))
    assert status == "ok", meta["gaps"]
    assert not [gap for gap in meta["gaps"] if gap["kind"] == "service_counters"]
    rows = [row for row in read_csv(run_dir / "service_metrics.csv") if row["metric"] == "vs_messages_published_total"]
    by_phase = {(row["phase"], row["vm"]): float(row["value"]) for row in rows}
    assert {vm for phase, vm in by_phase if phase == "final"} == {"edge1", "edge2"}
    for vm in ("edge1", "edge2"):
        assert by_phase[("start", vm)] < by_phase[("end", vm)] == by_phase[("final", vm)]
    assert meta["counters"]["vs_messages_published_total"] == by_phase[("final", "edge1")] + by_phase[("final", "edge2")] > 0


def test_final_moment_asks_for_the_last_sample_since_the_window_start(rig):
    _, run_dir, meta = rig.run_single(one_run_matrix())
    final_ts = float(next(row["ts"] for row in read_csv(run_dir / "service_metrics.csv") if row["phase"] == "final"))
    seconds = math.ceil(final_ts - meta["window"]["start"]) + prom.LAST_SAMPLE_PAD_S
    queries = rig.testbed.service_queries
    assert len(queries) == 3 * len(prom.SERVICE_METRICS)
    assert queries[: 2 * len(prom.SERVICE_METRICS)] == [f"{metric} 0" for metric in prom.SERVICE_METRICS] * 2
    assert queries[2 * len(prom.SERVICE_METRICS):] == [f"{metric} {seconds}" for metric in prom.SERVICE_METRICS]


def test_decision_and_gateway_final_values_are_unchanged(rig):
    rig.testbed.metric_values = {"sf_lost_messages_total": 3.0, "decision_ack_timeouts_total": 2.0, "gw_routed_messages_total": 9.0}
    _, run_dir, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    final = [row for row in read_csv(run_dir / "service_metrics.csv") if row["phase"] == "final" and row["job"] in ("decision", "gateway")]
    values = {(row["job"], row["vm"], row["metric"]): float(row["value"]) for row in final}
    for vm in ("edge1", "edge2"):
        assert values[("decision", vm, "sf_lost_messages_total")] == 3.0
        assert values[("gateway", vm, "sf_lost_messages_total")] == 3.0
        assert values[("decision", vm, "decision_ack_timeouts_total")] == 2.0
        assert values[("gateway", vm, "gw_routed_messages_total")] == 9.0
    assert meta["counters"]["sf_lost_messages_total"] == 12.0
    assert meta["counters"]["decision_ack_timeouts_total"] == 4.0


def test_missing_required_counter_is_incomplete(rig):
    rig.testbed.missing_metrics = {"decision_anomaly_dropped_total"}
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "incomplete"
    assert any("decision_anomaly_dropped_total" in gap["detail"] for gap in meta["gaps"])


def test_router_counters_and_deltas(rig):
    _, run_dir, meta = rig.run_single(one_run_matrix())
    rows = read_csv(run_dir / "router_counters.csv")
    assert {(row["phase"], row["iface"]) for row in rows} == {(phase, iface) for phase in ("start", "end") for iface in ("wan-a", "wan-b")}
    assert meta["router_wan"]["wan-b"]["tx_bytes"] == 1000
    assert meta["router_wan"]["wan-b"]["rx_bytes"] == 2000


def test_unreadable_router_counters_are_incomplete(rig):
    rig.testbed.router_unreadable = True
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "incomplete"
    assert any(gap["kind"] == "router_counters" for gap in meta["gaps"])


def test_clock_offset_and_versions_recorded(rig):
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "ok"
    assert set(meta["clock_offset"]["start"]) == {"cloud", "fog", "edge1", "edge2", "router", "monitoring"}
    assert meta["clock_offset"]["max_abs_offset_ms"] == pytest.approx(0.12)
    assert meta["versions"]["vms"]["fog"]["commit"] == "0123456789012345678901234567890123456789"
    assert "agri-fog-mosquitto-1 eclipse-mosquitto:2.0" in meta["versions"]["images"]["fog"]


def expected_running(rig, arch):
    running = {}
    for vm in rig.env.stack_vms():
        role = rig.env.role_of(vm)
        services = set(rig.testbed.table[(arch, role)]) | {"cadvisor"}
        if role in ("fog", "cloud"):
            services.add("mosquitto-exporter")
        running[vm] = services
    return running


def run_in_order(rig, first, second):
    matrix = one_run_matrix(arch=[first, second])
    by_arch = {condition.arch: condition.run_id for condition in matrix.conditions}
    report = rig.orchestrator(matrix).run([by_arch[first], by_arch[second]])
    metas = {arch: json.loads((rig.campaign_dir / run_id / "meta.json").read_text(encoding="utf-8")) for arch, run_id in by_arch.items()}
    return report, by_arch, metas


@pytest.mark.parametrize("first,second", [("cloud", "fog"), ("edge", "cloud")])
def test_only_the_placement_runs_when_the_measurement_starts(rig, first, second):
    report, run_ids, metas = run_in_order(rig, first, second)
    assert report.statuses == {run_ids[first]: "ok", run_ids[second]: "ok"}
    for arch in (first, second):
        assert rig.running_at_measure[run_ids[arch]] == expected_running(rig, arch)
        assert metas[arch]["placement_check"]["status"] == "pass"
        assert metas[arch]["placement_check"]["unexpected"] == []
        assert not [warning for warning in metas[arch]["warnings"] if "outside the placement" in warning]
    stale = {(vm, service) for vm, services in expected_running(rig, first).items() for service in services} - {
        (vm, service) for vm, services in expected_running(rig, second).items() for service in services
    }
    assert stale
    for vm, service in stale:
        assert service not in rig.running_at_measure[run_ids[second]][vm]


@pytest.mark.parametrize("first,second,leftover", [("cloud", "fog", ("cloud", "decision")), ("edge", "cloud", ("edge1", "gateway"))])
def test_a_leftover_container_stops_the_run_before_the_measurement(rig, first, second, leftover):
    rig.testbed.leftover = {leftover}
    report, run_ids, metas = run_in_order(rig, first, second)
    second_id = run_ids[second]
    assert report.statuses[second_id] == "failed"
    meta = metas[second]
    vm, service = leftover
    assert meta["placement_check"]["status"] == "fail"
    assert meta["placement_check"]["unexpected"] == [f"{vm}/{service}"]
    assert service in meta["placement_check"]["running"][vm]
    assert f"containers outside the placement: {vm}/{service}" in meta["error"]
    phases = [phase for run_id, phase in rig.phases if run_id == second_id]
    assert phases[-1] == "services"
    assert second_id not in rig.running_at_measure
    assert meta["window"] is None


def test_unreadable_container_list_stops_the_run(rig):
    rig.testbed.fail_on["docker ps --filter"] = Result(1, "", "Cannot connect to the Docker daemon")
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "failed"
    assert meta["placement_check"]["status"] == "fail"
    assert "docker ps failed with exit 1" in meta["error"]
    assert not [phase for _, phase in rig.phases if phase in ("fleet", "measure")]


def test_clock_check_is_relative_to_monitoring_not_utc(rig):
    rig.testbed.monitoring_system_s = 0.030
    rig.testbed.client_system_s["edge1"] = 0.0004
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "ok"
    clocks = meta["clock_offset"]
    assert clocks["reference"] == "monitoring" and clocks["threshold_ms"] == 1.0
    assert clocks["start"]["monitoring"]["basis"] == "reference" and clocks["start"]["monitoring"]["offset_ms"] == 0.0
    assert clocks["start"]["monitoring"]["system_offset_ms"] == pytest.approx(30.0)
    assert clocks["start"]["edge1"]["basis"] == "sourcestats" and clocks["start"]["edge1"]["offset_ms"] == pytest.approx(0.12)
    assert clocks["start"]["edge1"]["last_sample_ms"] == pytest.approx(0.15)
    assert clocks["max_abs_offset_ms"] == pytest.approx(0.12)
    assert not [warning for warning in meta["warnings"] if warning.startswith("clock:")]


def test_clock_warns_when_a_vm_is_far_from_monitoring(rig):
    rig.testbed.stats_offsets["fog"] = -0.0042
    _, _, meta = rig.run_single(one_run_matrix())
    assert meta["clock_offset"]["max_abs_offset_ms"] == pytest.approx(4.2)
    assert "clock: fog at start offset to monitoring -4.200 ms, std dev 0.032 ms, system 0.200 ms, stratum 9, leap Normal" in meta["warnings"]


def test_clock_warns_when_a_vm_does_not_track_monitoring(rig):
    rig.testbed.client_reference["edge2"] = "185.125.190.57"
    _, _, meta = rig.run_single(one_run_matrix())
    assert "clock: edge2 at start does not track monitoring, reference 185.125.190.57, stratum 9" in meta["warnings"]


def test_clock_warns_when_monitoring_follows_an_internet_source(rig):
    rig.testbed.monitoring_tracking = "B97DBE38,185.125.190.56,3,1790000000.0,0.0021,0.0003,0.053,1.0,0.0,0.01,0.02,0.001,64.0,Normal\n"
    _, _, meta = rig.run_single(one_run_matrix())
    assert "clock: monitoring at start follows 185.125.190.56, not its local clock" in meta["warnings"]
    assert meta["clock_offset"]["max_abs_offset_ms"] == pytest.approx(0.12)


INFRA_WORDS = ("mosquitto", "mosquitto-exporter", "cadvisor")


def test_teardown_stops_only_placement_services_and_keeps_the_infrastructure(rig):
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "ok"
    for vm in rig.env.stack_vms():
        assert rig.testbed.running[vm] == rig.testbed.infra_of(vm), vm
    assert rig.testbed.infra_stopped_by == []
    assert meta["infra_check"]["status"] == "pass"
    stops = [text for text in rig.testbed.texts() if "stop-services.sh" in text]
    assert len(stops) == len(rig.env.stack_vms())


def test_three_runs_in_a_row_never_stop_the_infrastructure(rig):
    matrix = one_run_matrix(arch=["cloud", "fog", "edge"])
    by_arch = {condition.arch: condition.run_id for condition in matrix.conditions}
    order = [by_arch["cloud"], by_arch["fog"], by_arch["edge"]]
    report = rig.orchestrator(matrix).run(order)
    assert report.statuses == {run_id: "ok" for run_id in order}
    assert rig.testbed.infra_stopped_by == []
    for run_id, arch in zip(order, ("cloud", "fog", "edge")):
        running = rig.running_at_measure[run_id]
        for vm in rig.env.stack_vms():
            assert rig.testbed.infra_of(vm) <= running[vm], (arch, vm)
    for vm in rig.env.stack_vms():
        assert rig.testbed.running[vm] == rig.testbed.infra_of(vm)


def test_no_command_names_the_infrastructure_or_takes_a_stack_down(rig):
    matrix = one_run_matrix(arch=["cloud", "fog", "edge"])
    rig.orchestrator(matrix).run([condition.run_id for condition in matrix.plan()])
    for command in rig.testbed.log:
        if command.vm not in rig.env.stack_vms() or command.argv[0] == "docker":
            continue
        text = command.shell()
        assert "AGRI_ALL_PROFILES" not in text, text
        assert " down" not in text, text
        assert not [word for word in command.argv if word in INFRA_WORDS], text
    ups = [command for command in rig.testbed.log if "switch-placement.sh" in command.argv and "--reset-state" not in command.argv]
    assert ups and all("--no-infra" in command.argv for command in ups)


@pytest.mark.parametrize("vm,service,health", [("fog", "mosquitto", None), ("cloud", "mosquitto-exporter", None), ("edge2", "cadvisor", None), ("cloud", "mosquitto", "unhealthy"), ("fog", "cadvisor", "health: starting")])
def test_infrastructure_down_or_unhealthy_fails_the_run_before_the_services(rig, vm, service, health):
    if health is None:
        rig.testbed.running[vm].discard(service)
    else:
        rig.testbed.infra_health[(vm, service)] = health
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "failed"
    assert meta["infra_check"]["status"] == "fail"
    assert f"{vm}/{service}" in meta["error"]
    assert "infrastructure not running before the services" in meta["error"]
    phases = [phase for _, phase in rig.phases]
    assert phases[-1] == "reset" and "services" not in phases
    assert not [command for command in rig.testbed.log if "switch-placement.sh" in command.argv and "--reset-state" not in command.argv]


def test_unreadable_infrastructure_list_fails_the_run(rig):
    rig.testbed.fail_on["docker ps -a"] = Result(1, "", "Cannot connect to the Docker daemon")
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "failed"
    assert meta["infra_check"]["status"] == "fail"
    assert "docker ps failed with exit 1" in meta["error"]


def test_unreadable_clock_is_incomplete(rig):
    rig.testbed.chrony_unreadable = True
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "incomplete"
    assert any(gap["kind"] == "clock_offset" for gap in meta["gaps"])


def test_outage_times_come_from_outage_stdout_not_the_local_clock(rig):
    rig.testbed.router_clock_shift = 50.0
    status, run_dir, meta = rig.run_single(one_run_matrix(**outage_factors()))
    assert status == "ok"
    record = meta["outage"]
    assert record["duration_s"] == 30.25
    assert record["down_ts"] == pytest.approx(meta["phases"]["outage"] + 50.0, abs=0.01)
    assert record["source"] == "outage.sh stdout"
    rows = read_csv(run_dir / "outage.csv")
    assert rows[0]["down_ts"] == str(record["down_ts"])
    assert rows[0]["up_ts"] == str(record["up_ts"])
    assert rows[0]["exit_code"] == "0"
    assert header(run_dir / "readings.csv") == collect.READING_COLUMNS
    assert read_csv(run_dir / "readings.csv")
    command = next(c for c in rig.testbed.log if c.argv[0].endswith("outage.sh"))
    assert command.shell() == "sudo -n /opt/agri-router/outage.sh 30 link"


def test_outage_stdout_without_times_is_incomplete(rig):
    rig.testbed.outage_result = Result(0, "garbage\n", "")
    status, _, meta = rig.run_single(one_run_matrix(**outage_factors()))
    assert status == "incomplete"
    assert any(gap["kind"] == "outage_times" for gap in meta["gaps"])
    assert meta["outage"]["down_ts"] is None


def test_outage_exit_code_1_fails_the_run_and_resets(rig):
    rig.testbed.outage_result = Result(1, "", "cannot cut")
    status, _, meta = rig.run_single(one_run_matrix(**outage_factors()))
    assert status == "failed"
    assert "exit 1" in meta["error"]
    assert any("wan-profile.sh clear" in text for text in rig.testbed.texts())


def test_outage_active_fails_the_run(rig):
    rig.testbed.outage_result = Result(3, "", "active")
    status, _, meta = rig.run_single(one_run_matrix(**outage_factors()))
    assert status == "failed"
    assert "already active" in meta["error"]


def test_outage_signal_exit_fails_the_run_with_times_kept(rig):
    rig.testbed.outage_result = Result(143, "wan_state=down ts=1790000100.000\nwan_state=up ts=1790000105.000\n", "")
    status, _, meta = rig.run_single(one_run_matrix(**outage_factors()))
    assert status == "failed"
    assert meta["outage"]["duration_s"] == 5.0
    assert meta["outage"]["exit_code"] == 143


def test_lost_ssh_during_outage_sends_term(rig):
    rig.testbed.outage_result = Result(255, "wan_state=down ts=1790000100.000\n", "connection closed")
    status, _, _ = rig.run_single(one_run_matrix(**outage_factors()))
    assert status == "failed"
    assert any("pkill -TERM -x outage.sh" in text for text in rig.testbed.texts())


def test_outage_not_restored_stops_the_campaign(rig):
    rig.testbed.outage_result = Result(4, "wan_state=down ts=1790000100.000\n", "cannot restore")
    matrix = one_run_matrix(outage_s=[30], store_forward=[True, False])
    report = rig.orchestrator(matrix).run([c.run_id for c in matrix.plan()])
    assert report.aborted and "exit 4" in report.aborted
    assert len(report.statuses) == 1
    with pytest.raises(CampaignAbort):
        rig.orchestrator(matrix).run_one(matrix.conditions[0], 1)


def test_interrupt_during_outage_terms_it_and_resets_everything(rig):
    rig.testbed.interrupt_outage = True
    matrix = one_run_matrix(**outage_factors())
    condition = matrix.conditions[0]
    with pytest.raises(KeyboardInterrupt):
        rig.orchestrator(matrix).run_one(condition, 1)
    run_dir = rig.campaign_dir / condition.run_id
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "interrupted"
    assert meta["outage"]["exit_code"] == 143
    assert meta["outage"]["up_ts"] is not None
    assert meta["outage"]["duration_s"] == pytest.approx(3.0)
    texts = rig.testbed.texts()
    pkill = next(i for i, text in enumerate(texts) if "pkill -TERM -x outage.sh" in text)
    clear = next(i for i, text in enumerate(texts) if "wan-profile.sh clear" in text)
    assert pkill < clear
    tail = texts[clear:]
    assert sum("stop vsensors" in text for text in tail) == 2
    assert sum("stop-services.sh" in text for text in tail) == 4
    assert read_csv(rig.campaign_dir / "index.csv")[0]["status"] == "interrupted"


def test_interrupt_in_warmup_resets_profile_and_services(rig):
    rig.testbed.interrupt_on = "up -d vsensors"
    matrix = one_run_matrix()
    with pytest.raises(KeyboardInterrupt):
        rig.orchestrator(matrix).run_one(matrix.conditions[0], 1)
    texts = rig.testbed.texts()
    assert any("wan-profile.sh clear" in text for text in texts)
    assert any("stop-services.sh" in text for text in texts)


def test_clear_is_retried_while_an_outage_is_active(rig):
    calls = []
    original = rig.testbed._answer

    def answer(command):
        if "wan-profile.sh clear" in command.shell():
            calls.append(1)
            return Result(3 if len(calls) == 1 else 0, "", "active")
        return original(command)

    rig.testbed._answer = answer
    matrix = one_run_matrix()
    rig.orchestrator(matrix).reset_testbed()
    assert len(calls) == 2


def test_command_failure_is_failed_with_error(rig):
    rig.testbed.fail_on = {"switch-placement.sh fog --vm fog --metrics": Result(2, "", "bad argument")}
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "failed"
    assert "bad argument" in meta["error"]
    assert any("wan-profile.sh clear" in text for text in rig.testbed.texts())


def test_three_failures_in_a_row_stop_the_campaign(rig):
    rig.testbed.fail_on = {"wan-profile.sh good": Result(1, "", "tc failed")}
    matrix = one_run_matrix(devices=[10, 20, 30, 40])
    report = rig.orchestrator(matrix).run([c.run_id for c in matrix.plan()])
    assert len(report.statuses) == 3
    assert report.aborted


def test_phases_are_observable_in_order_and_in_state(rig, tmp_path):
    matrix = one_run_matrix(**outage_factors())
    state = StateFile.open(tmp_path / "state.json", matrix_name="unit", matrix_sha="x", seed=7, plan=[c.run_id for c in matrix.conditions])
    seen_in_state = []
    condition = matrix.conditions[0]
    orchestrator = rig.orchestrator(matrix, state)
    listener = orchestrator.on_phase

    def observe(run_id, phase, moment):
        listener(run_id, phase, moment)
        stored = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["runs"][run_id]
        seen_in_state.append((stored["status"], stored["phase"]))

    orchestrator.on_phase = observe
    assert orchestrator.run_one(condition, 1) == "ok"
    assert [phase for _, phase in rig.phases] == list(PHASES)
    assert seen_in_state[0] == (RUNNING, "versions")
    assert seen_in_state[-1] == (RUNNING, "collect")
    assert state.status(condition.run_id) == "ok"
    meta = json.loads((rig.campaign_dir / condition.run_id / "meta.json").read_text(encoding="utf-8"))
    assert list(meta["phases"]) == [*PHASES, "finished"]
    no_outage = [phase for phase in PHASES if phase not in ("outage", "recovery")]
    rig.phases.clear()
    plain = one_run_matrix()
    rig.orchestrator(plain).run_one(plain.conditions[0], 1)
    assert [phase for _, phase in rig.phases] == no_outage


def test_window_length_covers_outage_and_recovery(rig):
    _, _, meta = rig.run_single(one_run_matrix(**outage_factors()))
    assert meta["window"]["seconds"] == pytest.approx(30 + 30 + 1.5 + 60)


def test_second_attempt_moves_the_old_folder(rig, tmp_path):
    matrix = one_run_matrix()
    condition = matrix.conditions[0]
    state = StateFile.open(tmp_path / "state.json", matrix_name="unit", matrix_sha="x", seed=7, plan=[condition.run_id])
    rig.testbed.router_unreadable = True
    assert rig.orchestrator(matrix, state).run_one(condition, 1) == "incomplete"
    rig.testbed.router_unreadable = False
    assert state.pending(retry_failed=True) == [condition.run_id]
    assert rig.orchestrator(matrix, state).run_one(condition, 1) == "ok"
    assert (rig.campaign_dir / "_attempts" / f"{condition.run_id}.1" / "meta.json").exists()
    meta = json.loads((rig.campaign_dir / condition.run_id / "meta.json").read_text(encoding="utf-8"))
    assert meta["attempt"] == 2
    assert [row["status"] for row in read_csv(rig.campaign_dir / "index.csv")] == ["ok"]
    assert state.attempts(condition.run_id) == 2


def test_campaign_end_resets_the_testbed(rig):
    matrix = one_run_matrix()
    report = rig.orchestrator(matrix).run([c.run_id for c in matrix.plan()])
    assert report.statuses == {matrix.conditions[0].run_id: "ok"}
    assert any("wan-profile.sh clear" in text for text in rig.testbed.texts()[-8:])


def test_no_results_is_a_warning_not_a_status(rig):
    rig.testbed.emit_results = False
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "ok"
    assert "no result records in this run" in meta["warnings"]
