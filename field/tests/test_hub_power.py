import csv
import importlib.util
import json
import sys

import pytest

from conftest import FIELD, needs_bash, posix

WINDOWS = sys.platform == "win32"


def load(monkeypatch, sysfs, out=None):
    monkeypatch.setenv("HUB_POWER_SYSFS", str(sysfs))
    monkeypatch.setenv("HUB_POWER_DIR", str(out or sysfs / "out"))
    spec = importlib.util.spec_from_file_location("hub_power", FIELD / "hub-power.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def battery(root, name="BAT0", **files):
    folder = root / "class" / "power_supply" / name
    folder.mkdir(parents=True)
    (folder / "type").write_text("Battery\n", encoding="utf-8")
    for key, value in files.items():
        (folder / key).write_text(f"{value}\n", encoding="utf-8")
    return folder


def zone(root, index, energy, max_range=262143328850):
    folder = root / "class" / "powercap" / f"intel-rapl:{index}"
    folder.mkdir(parents=True)
    (folder / "energy_uj").write_text(f"{energy}\n", encoding="utf-8")
    (folder / "max_energy_range_uj").write_text(f"{max_range}\n", encoding="utf-8")
    return folder


def test_power_now_is_used_first(tmp_path, monkeypatch):
    battery(tmp_path, power_now=12500000, current_now=1000000, voltage_now=11000000, status="Discharging", capacity=77)
    module = load(monkeypatch, tmp_path)
    assert module.battery_state() == {"present": True, "name": "BAT0", "status": "Discharging", "capacity_pct": 77, "watts": 12.5}


def test_without_power_now_current_times_voltage_is_used(tmp_path, monkeypatch):
    battery(tmp_path, current_now=1500000, voltage_now=12000000, status="Discharging", capacity=50)
    module = load(monkeypatch, tmp_path)
    assert module.battery_state()["watts"] == pytest.approx(18.0)


def test_no_battery_is_reported(tmp_path, monkeypatch):
    (tmp_path / "class" / "power_supply" / "AC").mkdir(parents=True)
    module = load(monkeypatch, tmp_path)
    assert module.battery_state()["present"] is False
    used, absent = module.sources()
    assert used == [] and absent["battery"] == "no /sys/class/power_supply/BAT*" and "rapl" in absent


@pytest.mark.parametrize("before,after,max_range,delta", [(100, 400, 1000, 300), (900, 50, 1000, 150), (900, 50, None, 0), (5, 5, 1000, 0)])
def test_rapl_counter_wrap_is_corrected(tmp_path, monkeypatch, before, after, max_range, delta):
    module = load(monkeypatch, tmp_path)
    assert module.rapl_delta_uj(before, after, max_range) == delta


@pytest.mark.skipif(WINDOWS, reason="powercap zone names have a colon, which Windows paths refuse")
def test_rapl_samples_sum_the_packages_and_survive_the_wrap(tmp_path, monkeypatch):
    first = zone(tmp_path, 0, 999_000_000, max_range=1_000_000_000)
    second = zone(tmp_path, 1, 10_000_000)
    (tmp_path / "class" / "powercap" / "intel-rapl:0:0").mkdir()
    module = load(monkeypatch, tmp_path)
    recorder = module.Recorder(tmp_path / "out" / "r.csv", 1.0)
    assert recorder.used == ["rapl"] and [path.name for path in recorder.zones] == ["intel-rapl:0", "intel-rapl:1"]
    (first / "energy_uj").write_text("4000000\n", encoding="utf-8")
    (second / "energy_uj").write_text("15000000\n", encoding="utf-8")
    row = recorder.sample()
    assert row["rapl_j"] == pytest.approx(10.0) and row["missing"] == 0


@pytest.mark.skipif(WINDOWS, reason="powercap zone names have a colon, which Windows paths refuse")
def test_unreadable_rapl_names_the_permission(tmp_path, monkeypatch):
    folder = zone(tmp_path, 0, 1)
    (folder / "energy_uj").unlink()
    (folder / "energy_uj").mkdir()
    module = load(monkeypatch, tmp_path)
    used, absent = module.sources()
    assert "rapl" not in used and "agri-power" in absent["rapl"]


def test_battery_samples_and_summary(tmp_path, monkeypatch):
    folder = battery(tmp_path, power_now=20000000, status="Discharging", capacity=81)
    module = load(monkeypatch, tmp_path)
    recorder = module.Recorder(tmp_path / "out" / "r.csv", 1.0)
    rows = [recorder.sample()]
    (folder / "power_now").write_text("22000000\n", encoding="utf-8")
    (folder / "capacity").write_text("80\n", encoding="utf-8")
    rows.append(recorder.sample())
    (folder / "power_now").unlink()
    rows.append(recorder.sample())
    for number, row in enumerate(rows):
        row["ts"] = 100.0 + number
    rows.append({**rows[-1], "ts": 104.0, "missing": 0, "battery_w": 21.0})
    path = tmp_path / "out" / "r.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, module.COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    summary = module.summarize(path)
    assert summary["sources"] == ["battery"] and summary["samples"] == 4
    assert summary["battery_mean_w"] == pytest.approx(21.0) and summary["preferred"] == "battery" and summary["mean_w"] == pytest.approx(21.0)
    assert summary["battery_start_pct"] == 81 and summary["battery_end_pct"] == 80
    assert summary["missing_ratio"] == pytest.approx(0.4)


def test_show_prints_the_samples_and_a_summary(tmp_path, monkeypatch, capsys):
    battery(tmp_path, power_now=20000000, status="Discharging", capacity=81)
    module = load(monkeypatch, tmp_path)
    path = tmp_path / "out" / "r1.csv"
    path.parent.mkdir(parents=True)
    path.write_text("ts,battery_w,battery_status,battery_pct,rapl_j,rapl_w,missing\n1.0,20.0,Discharging,81,,,0\n2.0,20.0,Discharging,81,,,0\n", encoding="utf-8")
    assert module.main(["show", "--run-id", "r1"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("ts,battery_w") and out[-1].startswith("summary=")
    assert json.loads(out[-1][8:])["mean_w"] == 20.0
    with pytest.raises(SystemExit):
        module.main(["show", "--run-id", "../etc"])


def test_battery_command_prints_json(tmp_path, monkeypatch, capsys):
    battery(tmp_path, power_now=1, status="Charging", capacity=99)
    module = load(monkeypatch, tmp_path)
    assert module.main(["battery"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "Charging"


def governor_tree(tmp_path, values, available="performance powersave schedutil"):
    for index, value in enumerate(values):
        folder = tmp_path / "devices" / "system" / "cpu" / f"cpu{index}" / "cpufreq"
        folder.mkdir(parents=True)
        (folder / "scaling_governor").write_text(f"{value}\n", encoding="utf-8")
        (folder / "scaling_available_governors").write_text(f"{available}\n", encoding="utf-8")
    return {"CPU_GOVERNOR_SYSFS": posix(tmp_path)}


@needs_bash
def test_governor_set_and_restore(lab, tmp_path):
    env = governor_tree(tmp_path / "sys", ["schedutil", "schedutil"])
    result = lab.run("cpu-governor.sh", "set", "performance", env=env)
    assert result.rc == 0, result.err
    assert result.out.strip() == "previous=schedutil applied=performance"
    assert (tmp_path / "sys" / "devices/system/cpu/cpu1/cpufreq/scaling_governor").read_text(encoding="utf-8").strip() == "performance"
    back = lab.run("cpu-governor.sh", "set", "schedutil", env=env)
    assert back.out.strip() == "previous=performance applied=schedutil"


@needs_bash
def test_governor_without_cpufreq_or_choice(lab, tmp_path):
    assert "reason=no cpufreq" in lab.run("cpu-governor.sh", "set", "performance", env={"CPU_GOVERNOR_SYSFS": posix(tmp_path / "none")}).out
    env = governor_tree(tmp_path / "sys", ["powersave"], available="powersave")
    result = lab.run("cpu-governor.sh", "set", "performance", env=env)
    assert "previous=powersave applied=powersave reason=performance not in: powersave" in result.out
    assert lab.run("cpu-governor.sh", "set", "turbo; reboot", env=env).rc == 2
