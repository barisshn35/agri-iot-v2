from __future__ import annotations

import json

import pytest
import yaml

from agri_exp import cli, field_cli
from agri_exp.capture import BrokerCapture
from agri_exp.envconfig import EnvError
from agri_exp.field_env import build_field_env
from agri_exp.field_matrix import load_field_matrix
from agri_exp.remote import Result
from test_field import EXPERIMENTS, Rig, matrix_of
from test_field_lan import LanRig, lan_data, texts


def test_hub_power_and_governor_on_a_lan_run(tmp_path):
    rig = LanRig(tmp_path)
    status, run_dir, meta = rig.run_single(matrix_of())
    assert status == "ok", meta
    assert meta["hub_label"] == "desktop" and meta["hub_profile"] == "full"
    power = meta["hub_power"]
    assert power["sources"] == ["battery", "rapl"] and power["mean_w"] == 21.0 and power["battery_start_pct"] == 80 and power["missing_ratio"] == 0.0
    assert (run_dir / "hub_power.csv").read_text(encoding="utf-8").startswith("ts,battery_w,battery_status")
    assert meta["cpu_governor"] == {"requested": "performance", "previous": "schedutil", "applied": "performance", "reason": "", "restored": True}
    assert rig.bed.governors == ["performance", "schedutil"] and not rig.bed.power_running
    items = texts(rig)
    record = items.index("python3 ~/agri-iot-v2/field/hub-power.py record --run-id unit-fog-tls0-k00")
    assert items.index("pkill -TERM -f 'field/hub-power.py record'") > record
    assert meta["battery_gate"] is None


def test_hostapd_runs_do_not_measure_the_hub_unless_asked(tmp_path):
    rig = Rig(tmp_path)
    status, run_dir, meta = rig.run_single(matrix_of())
    assert status == "ok"
    assert meta["hub_power"] is None and meta["cpu_governor"] is None
    assert not [text for text in texts(rig) if "hub-power.py" in text or "cpu-governor.sh" in text]


def test_missing_power_source_is_written_to_the_meta(tmp_path):
    rig = LanRig(tmp_path)
    rig.bed.power_text = 'summary={"sources": [], "absent": {"battery": "no /sys/class/power_supply/BAT*", "rapl": "no package zone"}, "samples": 0}\n'
    status, run_dir, meta = rig.run_single(matrix_of())
    assert meta["hub_power"]["sources"] == [] and "battery" in meta["hub_power"]["absent"]
    assert any(warning.startswith("hub_power: no source on the hub: battery: no /sys/class/power_supply/BAT*") for warning in meta["warnings"])


def test_governor_and_logger_stop_on_ctrl_c(tmp_path):
    rig = LanRig(tmp_path)
    matrix = matrix_of()
    orchestrator = rig.orchestrator(matrix)
    real_sleep = rig.bed.clock.sleep

    def interrupted(seconds):
        if rig.bed.power_running:
            raise KeyboardInterrupt
        real_sleep(seconds)

    rig.bed.clock.sleep = interrupted
    report = orchestrator.run([matrix.conditions[0].run_id])
    assert report.interrupted
    assert rig.bed.governor == "schedutil" and not rig.bed.power_running


@pytest.mark.parametrize("states,prompts", [
    ([{"present": True, "status": "Discharging", "capacity_pct": 80}], 0),
    ([{"present": True, "status": "Charging", "capacity_pct": 90}, {"present": True, "status": "Discharging", "capacity_pct": 30},
      {"present": True, "status": "Discharging", "capacity_pct": 80}], 2),
])
def test_battery_gate_waits_for_the_operator(tmp_path, states, prompts):
    rig = LanRig(tmp_path, hub_label="laptop")
    rig.bed.battery_states = states
    status, run_dir, meta = rig.run_single(matrix_of())
    assert status == "ok", meta
    gate = [prompt for prompt in rig.prompts if prompt.startswith("Hub battery")]
    assert len(gate) == prompts
    if prompts:
        assert "Charging, not Discharging" in gate[0] and "below 40 %" in gate[1]
    assert meta["battery_gate"]["capacity_pct"] == 80 and meta["hub_label"] == "laptop"


def test_battery_gate_threshold_is_configurable(tmp_path):
    rig = LanRig(tmp_path, hub_label="laptop", battery_min_pct=85)
    rig.bed.battery_states = [{"present": True, "status": "Discharging", "capacity_pct": 80}, {"present": True, "status": "Discharging", "capacity_pct": 90}]
    rig.run_single(matrix_of())
    assert [prompt for prompt in rig.prompts if "below 85 %" in prompt]


@pytest.mark.parametrize("changes,message", [
    ({"hub_label": "Laptop"}, "hub_label must be"),
    ({"hub_power": "maybe"}, "hub_power must be one of"),
    ({"battery_min_pct": 0}, "battery_min_pct"),
    ({"hub_profile": "tiny"}, "hub_profile must be one of"),
])
def test_hub_settings_are_checked(tmp_path, changes, message):
    with pytest.raises(EnvError, match=message):
        build_field_env(lan_data(tmp_path, **changes), EXPERIMENTS)


def dry_lines(tmp_path, *extra, env=None, matrix="field-f1.yml"):
    lines = []
    code = field_cli.main([str(EXPERIMENTS / "matrices" / matrix), "--dry-run", "--detail", "1", "--env", str(env or EXPERIMENTS / "env-field-mikrotik.example.yml"),
                           "--data", str(tmp_path), *extra], out=lines.append)
    return code, lines


def test_hub_label_separates_the_data_folder(tmp_path):
    code, lines = dry_lines(tmp_path)
    assert code == 0 and f"data: {tmp_path / 'field-f1' / 'desktop'}" in lines
    code, lines = dry_lines(tmp_path, "--hub-label", "laptop")
    assert code == 0 and f"data: {tmp_path / 'field-f1' / 'laptop'}" in lines
    code, lines = dry_lines(tmp_path, env=EXPERIMENTS / "env-field.example.yml")
    assert f"data: {tmp_path / 'field-f1'}" in lines


def test_laptop_matrix_needs_the_laptop_label(tmp_path):
    matrix = load_field_matrix(EXPERIMENTS / "matrices" / "field-laptop-energy.yml")
    assert matrix.hub_label == "laptop" and len(matrix.conditions) == 9
    assert {(c.arch, c.tls, c.wifi) for c in matrix.conditions} == {(arch, False, "normal") for arch in ("edge", "fog", "cloud")}
    code, lines = dry_lines(tmp_path, matrix="field-laptop-energy.yml")
    assert code == 2 and any("give --hub-label laptop" in line for line in lines)
    code, lines = dry_lines(tmp_path, "--hub-label", "laptop", matrix="field-laptop-energy.yml")
    assert code == 0 and any("hub-power.py battery" in line for line in lines)


def test_a_block_holds_one_run_per_architecture(tmp_path):
    code, lines = dry_lines(tmp_path, "--hub-label", "laptop", "--block-size", "3", matrix="field-laptop-energy.yml")
    assert code == 0
    plan = next(line for line in lines if line.startswith("plan: "))[len("plan: "):].split(", ")
    assert sorted(run_id.split("-")[1] for run_id in plan) == ["cloud", "edge", "fog"]
    assert all(run_id.endswith("-k00") for run_id in plan)
    assert "battery block 1 of 3: 3 runs, one per architecture and repetition" in lines
    matrix = load_field_matrix(EXPERIMENTS / "matrices" / "field-laptop-energy.yml")
    orders = [[c.arch for c in matrix.plan() if c.rep == rep] for rep in (0, 1, 2)]
    assert all(sorted(order) == ["cloud", "edge", "fog"] for order in orders) and len({tuple(order) for order in orders}) > 1
    code, lines = dry_lines(tmp_path, "--hub-label", "laptop", "--block-size", "9", matrix="field-laptop-energy.yml")
    assert code == 0 and "battery block 1 of 1: 9 runs, one per architecture and repetition" in lines


@pytest.mark.parametrize("size,error", [
    ("0", "error: --block-size must be at least 1"),
    ("4", "error: --block-size must be a multiple of 3, the runs of one repetition (one per architecture), got 4"),
    ("6", "error: --block-size 6 holds 2 repetitions, 3 repetitions do not split into whole blocks"),
])
def test_a_block_size_that_breaks_the_balance_is_refused(tmp_path, size, error):
    code, lines = dry_lines(tmp_path, "--hub-label", "laptop", "--block-size", size, matrix="field-laptop-energy.yml")
    assert code == 2 and error in lines


def test_idle_per_block_needs_a_block(tmp_path):
    code, lines = dry_lines(tmp_path, "--hub-label", "laptop", "--idle-per-block", matrix="field-laptop-energy.yml")
    assert code == 2 and "error: --idle-per-block needs --block-size" in lines


def laptop_block(tmp_path, *extra, states=None, prompts=None):
    rig = LanRig(tmp_path, hub_label="laptop")
    if states is not None:
        rig.bed.battery_states = states
    pass_file = tmp_path / "pass"
    pass_file.write_text("secret\n", encoding="utf-8")
    brokers = {"hub": {"user": "orchestrator", "password_file": str(pass_file)}, "cloud": {"user": "orchestrator", "password_file": str(pass_file)}}
    env_file = tmp_path / "env.yml"
    env_file.write_text(yaml.safe_dump(lan_data(tmp_path, hub_label="laptop", brokers=brokers)), encoding="utf-8")
    bed = rig.bed
    bed.emit_rule = False
    original = bed._answer

    def answer(command):
        if command.argv[0] == "cat" and "current.json" in command.argv[1]:
            return Result(1, "", "cat: No such file or directory")
        return original(command)

    bed._answer = answer
    lines = []
    field_cli.main([str(EXPERIMENTS / "matrices" / "field-laptop-energy.yml"), "--env", str(env_file), "--data", str(tmp_path / "d"), "--yes", "--block-size", "3", *extra],
                   out=lines.append, prompt=lambda text: (prompts.append(text) if prompts is not None else None) or "", executor_factory=lambda env: bed,
                   capture_factory=lambda env: BrokerCapture(env, client_factory=rig.client_factory, clock=bed.clock.now, connect_wait_s=0, log=lambda line: None), clock=bed.clock)
    return rig, lines


def test_block_size_tells_the_operator_to_charge(tmp_path):
    rig, lines = laptop_block(tmp_path)
    assert any(line.startswith("battery block done, 6 runs left") for line in lines), lines
    campaign = tmp_path / "d" / "field-laptop-energy" / "laptop"
    assert (campaign / "state.json").exists()
    metas = [json.loads(path.read_text(encoding="utf-8")) for path in campaign.glob("*/meta.json")]
    assert sorted(meta["condition"]["arch"] for meta in metas) == ["cloud", "edge", "fog"]
    assert {meta["block_index"] for meta in metas} == {1} and {meta["condition"]["rep"] for meta in metas} == {0}
    assert not (tmp_path / "d" / "_idle").exists()


def test_idle_per_block_measures_the_hub_before_the_block(tmp_path):
    rig, lines = laptop_block(tmp_path, "--idle-per-block")
    assert "hub idle at the start of battery block 1" in lines
    items = texts(rig)
    idle = next(number for number, text in enumerate(items) if "hub-power.py record --run-id idle-laptop-" in text)
    first_run = next(number for number, text in enumerate(items) if "hub-power.py record --run-id le-" in text)
    assert idle < first_run
    record = json.loads(next((tmp_path / "d" / "_idle" / "laptop").glob("*/idle.json")).read_text(encoding="utf-8"))
    assert record["block_index"] == 1 and record["minutes"] == 5.0
    assert record["valid"] is True and record["invalid_reason"] is None and record["battery_gate"]["status"] == "Discharging"


def test_block_idle_does_not_start_while_the_hub_charges(tmp_path):
    prompts = []
    charging = {"present": True, "status": "Charging", "capacity_pct": 90}
    discharging = {"present": True, "status": "Discharging", "capacity_pct": 88}
    rig, lines = laptop_block(tmp_path, "--idle-per-block", states=[charging, charging, discharging], prompts=prompts)
    gate = [prompt for prompt in prompts if prompt.startswith("Hub battery")]
    assert len(gate) == 2 and all("Charging, not Discharging" in prompt for prompt in gate)
    items = texts(rig)
    checks = [number for number, text in enumerate(items) if "hub-power.py battery" in text]
    idle = next(number for number, text in enumerate(items) if "hub-power.py record --run-id idle-laptop-" in text)
    assert len([number for number in checks if number < idle]) == 3
    assert not [text for text in items[:checks[2]] if "compose.sh --vm hub stop" in text or "hub-power.py record" in text]
    assert lines.index("hub idle at the start of battery block 1") > 0


def test_block_idle_on_the_charger_is_invalid(tmp_path):
    rig = LanRig(tmp_path, hub_label="laptop")
    rig.bed.power_text = rig.bed.power_text.replace("2.0,21.0,Discharging", "2.0,21.0,Charging")
    lines = []
    code = field_cli.measure_idle(rig.env, rig.bed, rig.bed.clock, 5.0, tmp_path / "d", lines.append, False, 2, {"status": "Discharging"})
    record = json.loads(next((tmp_path / "d" / "_idle" / "laptop").glob("*/idle.json")).read_text(encoding="utf-8"))
    assert code == 1 and record["valid"] is False and record["block_index"] == 2
    assert record["invalid_reason"] == "the hub battery was Charging, Discharging during the idle, not only Discharging"
    assert any(line.startswith("hub idle invalid: ") for line in lines)


def test_dry_run_shows_the_block_idle(tmp_path):
    code, lines = dry_lines(tmp_path, "--hub-label", "laptop", "--block-size", "3", "--idle-per-block", matrix="field-laptop-energy.yml")
    assert code == 0
    text = "\n".join(lines)
    marker = text.index("--- dry run: battery gate, then hub idle at the start of battery block 1, 5 min ---")
    assert marker < text.index("hub-power.py battery") < text.index("compose.sh --vm hub stop", marker) < text.index("hub-power.py record --run-id idle-laptop-") < text.index("--- dry run: commands of the first")


def test_hub_idle_records_with_the_containers_stopped(tmp_path):
    rig = LanRig(tmp_path)
    env_file = tmp_path / "env.yml"
    env_file.write_text(yaml.safe_dump(lan_data(tmp_path)), encoding="utf-8")
    lines = []
    code = cli.main(["hub-idle", "--env", str(env_file), "--minutes", "2", "--data", str(tmp_path / "d")], out=lines.append, executor_factory=lambda env: rig.bed, clock=rig.bed.clock)
    assert code == 0, lines
    items = texts(rig)
    assert items[0].endswith("compose.sh --vm hub stop") and "hub-power.py record --run-id idle-desktop-" in items[2]
    folders = list((tmp_path / "d" / "_idle" / "desktop").iterdir())
    record = json.loads((folders[0] / "idle.json").read_text(encoding="utf-8"))
    assert record["kind"] == "hub_idle" and record["hub_power"]["mean_w"] == 21.0 and record["minutes"] == 2.0
    assert rig.bed.governors == ["performance", "schedutil"]
    assert (folders[0] / "hub_power.csv").exists()


def test_constrained_profile_reaches_the_hub_and_the_meta(tmp_path):
    rig = LanRig(tmp_path, hub_profile="constrained")
    status, run_dir, meta = rig.run_single(matrix_of())
    assert status == "ok", meta
    assert meta["hub_profile"] == "constrained"
    up = next(text for text in texts(rig) if "switch-mode.sh fog" in text and "--wait" in text)
    assert "--hub-profile constrained" in up
    plain = LanRig(tmp_path / "plain")
    plain.run_single(matrix_of())
    assert not [text for text in texts(plain) if "--hub-profile" in text]


def test_dry_run_shows_the_governor_going_back_and_the_block_end(tmp_path):
    code, lines = dry_lines(tmp_path, "--hub-label", "laptop", "--block-size", "3", matrix="field-laptop-energy.yml")
    assert code == 0
    text = "\n".join(lines)
    first = text.index("cpu-governor.sh set performance")
    back = text.index("cpu-governor.sh set '<previous>'")
    assert first < text.index("hub-power.py show") < back
    assert lines[-1] == "--- dry run: the battery block ends here, 6 runs left: charge the hub battery, unplug the charger, then run the same command again ---"
    lines = []
    assert cli.main(["hub-idle", "--env", str(EXPERIMENTS / "env-field-mikrotik.example.yml"), "--dry-run", "--data", str(tmp_path)], out=lines.append) == 0
    idle = "\n".join(lines)
    assert idle.index("cpu-governor.sh set performance") < idle.index("cpu-governor.sh set '<previous>'")
