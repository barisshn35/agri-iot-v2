from __future__ import annotations

import pytest
import yaml

from agri_exp import field_cli
from agri_exp.envconfig import EnvError
from agri_exp.field_collect import parse_dhcp_hosts, parse_station_dump, parse_txpower, stations_by_node
from agri_exp.field_env import build_field_env
from agri_exp.field_matrix import build_field_matrix, load_field_matrix
from agri_exp.matrix import MatrixError
from agri_exp.orchestrator import CampaignAbort
from agri_exp.state import StateFile
from test_field import EXPERIMENTS, MATRICES, START, Rig, env_data, matrix_of, rows

F1_ORDER = (EXPERIMENTS / "tests" / "dry_run" / "field-f1-order.txt").read_text(encoding="utf-8").split()
STATION_DUMP = """Station aa:bb:cc:dd:ee:01 (on wlp2s0)
\tinactive time:\t304 ms
\trx bytes:\t1204331
\trx packets:\t9120
\ttx bytes:\t88213
\ttx packets:\t1203
\ttx retries:\t87
\ttx failed:\t2
\tsignal:  \t-71 [-73, -74] dBm
\tsignal avg:\t-70 [-72, -73] dBm
\ttx bitrate:\t39.0 MBit/s MCS 4
Station AA:BB:CC:DD:EE:02 (on wlp2s0)
\tinactive time:\t20 ms
\ttx retries:\t3
\ttx failed:\t0
\tsignal:  \t-49 dBm
Station 11:22:33:44:55:66 (on wlp2s0)
\tsignal:  \t-80 dBm
"""


def weak_matrix(**factors):
    return matrix_of(wifi=["weak"], **factors)


def texts(rig):
    return rig.bed.texts()


def position(items, fragment):
    return next(index for index, text in enumerate(items) if fragment in text)


def test_f1_keeps_its_ids_seeds_and_order_with_both_methods():
    matrix = load_field_matrix(MATRICES / "field-f1.yml")
    by_id = matrix.by_run_id()
    assert [condition.seed for condition in matrix.plan() if condition.experiment == "f1"] == [by_id[run_id].seed for run_id in F1_ORDER]
    for method in ("txpower", "physical"):
        plan = [condition.run_id for condition in matrix.plan(method)]
        assert [run_id for run_id in plan if not run_id.startswith("f1_weak-")] == F1_ORDER
        assert len(plan) == 27 and len(set(plan)) == 27


def test_physical_puts_the_weak_runs_in_one_block_at_the_end():
    plan = load_field_matrix(MATRICES / "field-f1.yml").plan("physical")
    assert [condition.weak for condition in plan] == [False] * 18 + [True] * 9
    assert [condition.rep for condition in plan[18:]] == [0, 0, 0, 1, 1, 1, 2, 2, 2]


def test_txpower_spreads_the_weak_runs_over_the_rounds():
    plan = load_field_matrix(MATRICES / "field-f1.yml").plan("txpower")
    weak_at = [index for index, condition in enumerate(plan) if condition.weak]
    assert len(weak_at) == 9 and weak_at != list(range(18, 27))
    for rep in (0, 1, 2):
        part = [condition for condition in plan if condition.rep == rep]
        assert len(part) == 9 and sum(condition.weak for condition in part) == 3
    assert [condition.rep for condition in plan] == sorted(condition.rep for condition in plan)
    assert [condition.run_id for condition in plan] == [condition.run_id for condition in load_field_matrix(MATRICES / "field-f1.yml").plan("txpower")]


def test_weak_run_ids_and_the_wifi_factor():
    matrix = load_field_matrix(MATRICES / "field-f1.yml")
    weak = sorted(condition.run_id for condition in matrix.conditions if condition.weak)
    assert weak[0] == "f1_weak-cloud-tls0-wweak-k00"
    assert all("-wweak-" in run_id for run_id in weak)
    assert all(condition.factors()["wifi"] == "normal" for condition in matrix.conditions if condition.experiment == "f1")
    with pytest.raises(MatrixError, match="weak Wi-Fi runs take no fault"):
        matrix_of(wifi=["weak"], fault=["wan"], fault_s=[60])
    with pytest.raises(MatrixError, match="wifi must be one of"):
        matrix_of(wifi=["poor"])
    with pytest.raises(MatrixError, match="weak_method"):
        matrix.plan("radio")


@pytest.mark.parametrize("changes,message", [
    ({"weak_method": "radio"}, "weak_method"),
    ({"weak_txpower_mbm": 550}, "weak_txpower_mbm"),
    ({"weak_txpower_mbm": 0}, "weak_txpower_mbm"),
    ({"weak_txpower_mbm": True}, "weak_txpower_mbm"),
    ({"weak_rssi_dbm": [-60, -70]}, "weak_rssi_dbm"),
    ({"weak_rssi_dbm": [-80]}, "weak_rssi_dbm"),
])
def test_weak_settings_are_checked(tmp_path, changes, message):
    with pytest.raises(EnvError, match=message):
        build_field_env(env_data(tmp_path, **changes), EXPERIMENTS)


def test_weak_settings_default(tmp_path):
    env = build_field_env(env_data(tmp_path), EXPERIMENTS)
    assert (env.weak_method, env.weak_txpower_mbm, env.weak_rssi_dbm) == ("txpower", 500, (-85.0, -72.0))


def test_station_dump_txpower_and_mac_parsing():
    stations = parse_station_dump(STATION_DUMP)
    assert stations["aa:bb:cc:dd:ee:01"] == {"rx_packets": 9120.0, "tx_packets": 1203.0, "tx_retries": 87.0, "tx_failed": 2.0, "signal_dbm": -71.0, "signal_avg_dbm": -70.0}
    assert stations["aa:bb:cc:dd:ee:02"] == {"tx_retries": 3.0, "tx_failed": 0.0, "signal_dbm": -49.0}
    macs = parse_dhcp_hosts("port=0\ndhcp-host=AA:BB:CC:DD:EE:01,192.168.50.10,n1\ndhcp-host=aa:bb:cc:dd:ee:02,192.168.50.11,n2\n")
    assert macs == {"aa:bb:cc:dd:ee:01": "n1", "aa:bb:cc:dd:ee:02": "n2"}
    named = stations_by_node(stations, macs)
    assert named["n1"]["signal_avg_dbm"] == -70.0 and named["n2"]["signal_dbm"] == -49.0
    assert stations_by_node(stations, {}) == {"n1": None, "n2": None}
    assert parse_station_dump("") == {}
    assert parse_txpower("Interface wlp2s0\n\ttype AP\n\ttxpower 5.00 dBm\n") == 5.0
    assert parse_txpower("Interface wlp2s0\n\ttype AP\n") is None


def test_normal_run_records_both_directions_without_touching_the_power(tmp_path):
    rig = Rig(tmp_path)
    status, run_dir, meta = rig.run_single(matrix_of())
    assert status == "ok", meta
    assert not [text for text in texts(rig) if "txpower" in text]
    link = meta["wifi_link"]
    assert link["wifi"] == "normal" and link["method"] is None and link["txpower"] is None and link["band_dbm"] is None
    assert link["warmup_rssi_dbm"] == -55.0 and link["warmup_heartbeats"] > 0
    assert link["stations"]["start"]["n1"]["signal_dbm"] == -48.0 and link["stations"]["start"]["n1"]["signal_avg_dbm"] == -49.0
    assert link["stations"]["end"]["n2"]["signal_dbm"] == -51.0
    assert link["stations"]["end"]["n1"]["tx_retries"] - link["stations"]["start"]["n1"]["tx_retries"] == 50
    assert link["window"]["n1"]["rssi_dbm"] == -55.0 and link["window"]["n2"]["rssi_dbm"] == -60.0
    assert link["window"]["n1"]["link_lost"] == 0 and link["window"]["n1"]["heartbeats"] > 0
    assert rows(tmp_path / "campaign" / "index.csv")[0]["wifi"] == "normal"
    sudo = [text for text in texts(rig) if "station dump" in text]
    assert sudo == ["sudo -n iw dev wlan0 station dump"] * 2


def test_weak_run_lowers_the_power_checks_it_and_restores_it(tmp_path):
    rig = Rig(tmp_path)
    status, run_dir, meta = rig.run_single(weak_matrix())
    assert status == "ok", meta
    assert meta["run_id"] == "unit-fog-tls0-wweak-k00" and meta["condition"]["wifi"] == "weak"
    record = meta["wifi_link"]["txpower"]
    assert record == {"requested_mbm": 500, "set_exit": 0, "start_dbm": 5.0, "end_dbm": 5.0, "ok": True, "detail": "", "restored": True, "restored_dbm": 22.0}
    items = texts(rig)
    lowered = position(items, "iw dev wlan0 set txpower fixed 500")
    assert items[lowered] == "sudo -n iw dev wlan0 set txpower fixed 500" and items[lowered + 1] == "iw dev wlan0 info"
    assert lowered < position(items, "node-config.sh n1")
    assert position(items, "compose.sh --vm hub stop") < position(items, "set txpower auto")
    assert rig.bed.txpower is None
    link = meta["wifi_link"]
    assert link["method"] == "txpower" and link["block"] is False and link["band_dbm"] == [-85.0, -72.0]
    assert link["warmup_rssi_dbm"] == -78.0 and link["window"]["n1"]["rssi_dbm"] == -78.0
    assert not [warning for warning in meta["warnings"] if "rssi" in warning]
    assert rows(tmp_path / "campaign" / "index.csv")[0]["wifi"] == "weak"


def test_refused_power_makes_the_run_invalid_before_the_capture(tmp_path):
    rig = Rig(tmp_path)
    rig.bed.txpower_rc = 161
    status, run_dir, meta = rig.run_single(weak_matrix())
    assert status == "invalid"
    assert [gap["kind"] for gap in meta["gaps"]] == ["wifi_txpower"]
    assert "exit 161" in meta["gaps"][0]["detail"] and "Operation not supported (-95)" in meta["gaps"][0]["detail"]
    assert meta["error"].startswith("wifi_txpower: iw dev wlan0 set txpower fixed 500 failed")
    assert not [text for text in texts(rig) if "node-config.sh" in text]
    assert texts(rig)[-2:] == ["sudo -n iw dev wlan0 set txpower auto", "iw dev wlan0 info"]


def test_power_accepted_but_not_shown_makes_the_run_invalid(tmp_path):
    rig = Rig(tmp_path)
    rig.bed.txpower_ignored = True
    status, run_dir, meta = rig.run_single(weak_matrix())
    assert status == "invalid"
    assert meta["wifi_link"]["txpower"]["start_dbm"] == 22.0
    assert meta["gaps"] == [{"kind": "wifi_txpower", "detail": "iw dev wlan0 info at the start shows txpower 22.00 dBm, wanted 5.00 dBm"}]


def test_power_back_to_normal_during_the_window_makes_the_run_invalid(tmp_path):
    rig = Rig(tmp_path)
    rig.bed.revert_txpower_at = START + 120
    status, run_dir, meta = rig.run_single(weak_matrix())
    assert status == "invalid"
    record = meta["wifi_link"]["txpower"]
    assert record["start_dbm"] == 5.0 and record["end_dbm"] == 22.0 and record["ok"] is False
    assert "wifi_txpower: iw dev wlan0 info at the end shows txpower 22.00 dBm" in meta["error"]


def test_power_not_restored_stops_the_campaign(tmp_path):
    rig = Rig(tmp_path)
    rig.bed.auto_rc = 1
    matrix = weak_matrix()
    orchestrator = rig.orchestrator(matrix)
    with pytest.raises(CampaignAbort, match="did not go back to auto"):
        orchestrator.run_one(matrix.conditions[0], 1)
    assert any("not back on auto" in line for line in rig.output)
    rig.bed.auto_rc = 0
    report = rig.orchestrator(matrix).run([matrix.conditions[0].run_id])
    assert report.statuses == {matrix.conditions[0].run_id: "ok"}


def test_campaign_does_not_start_when_the_power_cannot_be_put_on_auto(tmp_path):
    rig = Rig(tmp_path)
    rig.bed.auto_rc = 1
    matrix = weak_matrix()
    report = rig.orchestrator(matrix).run([matrix.conditions[0].run_id])
    assert "not on auto before the campaign" in report.aborted and report.statuses == {}
    assert not [text for text in texts(rig) if "switch-mode.sh" in text]


def test_rssi_out_of_the_band_is_a_warning_only(tmp_path):
    rig = Rig(tmp_path, weak_rssi_dbm=[-70, -60])
    status, run_dir, meta = rig.run_single(weak_matrix())
    assert status == "ok"
    assert "rssi_out_of_band: N1 mean RSSI -78.0 dBm in the warmup, target band [-70, -60] dBm" in meta["warnings"]


def test_missing_stations(tmp_path):
    rig = Rig(tmp_path)
    rig.bed.stations = {"n2": "aa:bb:cc:dd:ee:02"}
    status, run_dir, meta = rig.run_single(matrix_of())
    assert status == "incomplete"
    assert {gap["detail"] for gap in meta["gaps"]} == {"n1 not in the station list at the start", "n1 not in the station list at the end"}
    rig = Rig(tmp_path / "second")
    rig.bed.stations = {"n1": "aa:bb:cc:dd:ee:01"}
    status, run_dir, meta = rig.run_single(matrix_of())
    assert status == "ok" and "n2 not in the station list at the start" in meta["warnings"]
    rig = Rig(tmp_path / "third")
    rig.bed.station_rc = 1
    status, run_dir, meta = rig.run_single(matrix_of())
    assert status == "incomplete" and meta["gaps"][0]["detail"].startswith("iw station dump at the start failed, exit 1")


def physical_matrix():
    return build_field_matrix({
        "name": "unit",
        "target": "field",
        "seed": 3,
        "defaults": {"repetitions": 2, "timing": {"warmup_s": 30, "measure_s": 100, "drain_s": 10, "cooldown_s": 5, "overhead_s": 10}},
        "experiments": [{"name": "unit", "factors": {"arch": ["fog", "edge"], "tls": [False]}}, {"name": "weak", "factors": {"arch": ["fog", "edge"], "tls": [False], "wifi": ["weak"]}}],
    })


def test_physical_method_asks_twice_and_never_touches_the_power(tmp_path):
    rig = Rig(tmp_path, weak_method="physical")
    matrix = physical_matrix()
    plan = [condition.run_id for condition in matrix.plan("physical")]
    report = rig.orchestrator(matrix).run(plan)
    assert set(report.statuses.values()) == {"ok"}
    assert rig.prompts == ["Move N1 to the weak Wi-Fi position, then press Enter. It stays there for the whole weak block",
                           "The weak block is over. Move N1 back to its normal position, then press Enter"]
    assert not [text for text in texts(rig) if "txpower" in text]
    metas = {run_id: (tmp_path / "campaign" / run_id / "meta.json").read_text(encoding="utf-8") for run_id in plan}
    first_weak = next(run_id for run_id in plan if "-wweak-" in run_id)
    assert '"position_prompt": "to_weak"' in metas[first_weak]
    assert all('"block": true' in text for run_id, text in metas.items() if "-wweak-" in run_id)
    assert all('"block": false' in text and '"method": "physical"' in text for run_id, text in metas.items() if "-wweak-" not in run_id)


def test_physical_position_survives_a_restart(tmp_path):
    rig = Rig(tmp_path, weak_method="physical")
    matrix = physical_matrix()
    plan = [condition.run_id for condition in matrix.plan("physical")]
    state = StateFile.open(tmp_path / "state.json", matrix_name="unit", matrix_sha="x", seed=3, plan=plan)
    state.data["n1_position"] = "weak"
    state.save()
    rig.orchestrator(matrix, state).run([plan[0]])
    assert rig.prompts == ["Move N1 back to its normal position, then press Enter"]
    assert state.data["n1_position"] == "normal"


def env_file(tmp_path, **changes):
    path = tmp_path / "env-field.yml"
    path.write_text(yaml.safe_dump(env_data(tmp_path, **changes)), encoding="utf-8")
    return str(path)


def test_dry_run_with_the_physical_method(tmp_path):
    lines = []
    code = field_cli.main([str(MATRICES / "field-f1.yml"), "--dry-run", "--detail", "all", "--env", env_file(tmp_path, weak_method="physical"), "--data", str(tmp_path / "d")], out=lines.append)
    assert code == 0
    prompts = [line for line in lines if "[operator]" in line]
    assert len(prompts) == 2 and "weak Wi-Fi position" in prompts[0] and "back to its normal position" in prompts[1]
    last_normal = max(index for index, line in enumerate(lines) if "--run-id f1-" in line)
    assert lines.index(prompts[0]) > last_normal
    assert "weak_wifi: physical, 9 runs as one block at the end, 2 operator prompts to move N1" in lines
    assert not [line for line in lines if "txpower" in line]


def test_dry_run_with_the_txpower_method(tmp_path):
    lines = []
    code = field_cli.main([str(MATRICES / "field-f1.yml"), "--dry-run", "--detail", "all", "--env", env_file(tmp_path), "--data", str(tmp_path / "d")], out=lines.append)
    assert code == 0
    assert not [line for line in lines if "[operator]" in line]
    assert sum("set txpower fixed 500" in line for line in lines) == 9
    assert sum("station dump" in line for line in lines) == 54
    assert "runs: 27" in lines and "estimated_total: 10 h 57 min" in lines


def test_list_follows_the_method_of_the_environment(tmp_path):
    lines = []
    assert field_cli.main([str(MATRICES / "field-f1.yml"), "--list", "--env", env_file(tmp_path, weak_method="physical")], out=lines.append) == 0
    listed = [line.split()[1] for line in lines if line.strip()[:1].isdigit() and " seed " in line]
    assert listed[:18] == F1_ORDER and all("-wweak-" in run_id for run_id in listed[18:])
