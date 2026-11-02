import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import readings, run_fleet, settings

from agri_common.testing import FakeBroker
from vsensors import download_dataset
from vsensors.datasets import DatasetError, load_scan, parse_esp32, parse_scan
from vsensors.fleet import Fleet

SCAN = """#---- WARNING ----
# The data you have obtained are subject to revision.
#-----------------
Date,Soil Moisture Percent -2in (pct) Start of Hour Values,Air Temperature Observed (degF) Start of Hour Values,Relative Humidity (pct) Start of Hour Values
2025-06-01 00:00,31.2,68.0,80.1
2025-06-01 01:00,31.1,66.2,82.0
2025-06-01 02:00,,65.0,83.0
2025-06-01 03:00,30.9,-99.9,84.0
2025-06-01 04:00,30.8,64.4,85.5
2025-06-02 00:00,30.1,64.4,85.5
"""

ESP32 = """ts,device_id,soil_moisture,temp_c,humidity
2025-06-01T10:00:00Z,esp32-01,40.0,20.0,50.0
2025-06-01T10:00:05Z,esp32-02,10.0,10.0,10.0
2025-06-01T10:00:05Z,esp32-01,39.0,21.0,51.0
2025-06-01T10:00:10Z,esp32-01,38.0,22.0,52.0
"""


def test_scan_parsing_fahrenheit_and_missing():
    series = parse_scan(SCAN)
    assert len(series.t) == 4
    assert series.t[:3] == [0.0, 3600.0, 4 * 3600.0]
    assert series.temp[0] == pytest.approx(20.0)
    assert series.soil[0] == 31.2
    assert series.step == 10800.0


def test_scan_date_range_comes_from_configuration(tmp_path):
    path = tmp_path / "scan.csv"
    path.write_text(SCAN, encoding="utf-8")
    assert len(load_scan(path).t) == 4
    assert len(load_scan(path, start="2025-06-01", end="2025-06-01").t) == 3
    with pytest.raises(DatasetError):
        load_scan(path, start="2025-06-02", end="2025-06-02")


def test_scan_bad_header():
    with pytest.raises(DatasetError):
        parse_scan("Date,Foo\n2025-01-01,1\n")


def test_missing_file():
    with pytest.raises(DatasetError):
        load_scan("does-not-exist.csv")


def test_esp32_filter_and_iso_ts():
    series = parse_esp32(ESP32, device_id="esp32-01")
    assert series.t == [0.0, 5.0, 10.0]
    assert series.soil == [40.0, 39.0, 38.0]


def test_esp32_epoch_and_no_ts():
    assert parse_esp32("ts,soil_moisture,temp_c,humidity\n1760000000,30,20,50\n1760000002,32,21,52\n").t == [0.0, 2.0]
    assert parse_esp32("soil,temperature,rh\n30,20,50\n31,21,51\n32,22,52\n").t == [0.0, 1.0, 2.0]


def test_interpolation_and_loop():
    series = parse_esp32(ESP32, device_id="esp32-01")
    assert series.at(2.5)[0] == pytest.approx(39.5)
    assert series.span == 15.0
    assert series.at(15.0) == series.at(0.0)
    assert series.at(12.5)[0] == pytest.approx(39.0)


@pytest.mark.parametrize("mode, text, parser", [("dataset", SCAN, parse_scan), ("replay", ESP32, parse_esp32)])
def test_series_modes_are_reproducible(mode, text, parser):
    series = parser(text)
    first = readings(run_fleet(settings(mode=mode, duration_s=60, seed=9), series=series)[1])
    second = readings(run_fleet(settings(mode=mode, duration_s=60, seed=9), series=series)[1])
    assert first == second and first
    low, high = min(series.soil) - 3, max(series.soil) + 3
    assert all(low <= row["soil_moisture"] <= high for row in first)


def test_build_url_contains_station_and_dates():
    url = download_dataset.build_url("2057:AL", "2025-06-01", "2025-08-31")
    assert "2057:AL:SCAN" in url and "2025-06-01,2025-08-31" in url and "SMS:-2:value" in url


def test_download_validates_an_existing_file(tmp_path):
    source, output = tmp_path / "in.csv", tmp_path / "sub" / "out.csv"
    source.write_text(SCAN, encoding="utf-8")
    assert download_dataset.main(["--from-file", str(source), "--out", str(output)]) == 0
    assert output.read_text(encoding="utf-8") == SCAN
    source.write_text("not,a,scan\n", encoding="utf-8")
    assert download_dataset.main(["--from-file", str(source), "--out", str(output)]) == 1


def test_asyncio_run_on_the_real_clock_stops_at_duration():
    broker = FakeBroker()
    fleet = Fleet(settings(devices=2, duration_s=1.5, interval_s=1.0), broker.client("v"))
    summary = asyncio.run(fleet.run())
    assert summary["elapsed_s"] == pytest.approx(1.5, abs=0.5)
    assert summary["published"] >= 2
    assert json.loads(json.dumps(summary)) == summary


def test_stop_ends_the_real_clock_loop_early():
    broker = FakeBroker()
    fleet = Fleet(settings(devices=1, duration_s=0.0), broker.client("v"))

    async def scenario():
        task = asyncio.create_task(fleet.run())
        await asyncio.sleep(0.05)
        fleet.stop()
        return await asyncio.wait_for(task, 5)

    assert asyncio.run(scenario())["devices"] == 1


def test_process_exits_with_2_on_bad_configuration():
    roots = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2] / "common")]
    code = f"import sys; sys.path[:0] = {roots!r}; import runpy; runpy.run_module('vsensors', run_name='__main__')"
    env = {"PLACEMENT": "fog", "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
    process = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60)
    assert process.returncode == 2
    assert "EDGE_ID" in process.stderr
