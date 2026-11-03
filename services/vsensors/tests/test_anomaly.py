import csv
import random

import pytest
from conftest import readings, run_fleet, settings

from vsensors.anomaly import FIELDS, AnomalyInjector, start_probability


@pytest.mark.parametrize("rate", [0.01, 0.05, 0.2])
def test_injector_long_run_rate(rate):
    injector = AnomalyInjector(rate, random.Random(1))
    count = 200_000
    hits = sum(injector.apply((30.0, 20.0, 60.0))[1] is not None for _ in range(count))
    assert abs(hits / count - rate) / rate < 0.1


def test_zero_rate_never_injects():
    injector = AnomalyInjector(0.0, random.Random(1))
    assert all(injector.apply((1.0, 2.0, 3.0)) == ((1.0, 2.0, 3.0), None) for _ in range(1000))
    assert start_probability(0) == 0


def test_kinds_behave():
    injector = AnomalyInjector(0.5, random.Random(5))
    seen = {}
    base = (30.0, 20.0, 60.0)
    for _ in range(5000):
        output, label = injector.apply(base)
        if label:
            seen.setdefault(label.kind, []).append((label.field, output))
    assert set(seen) == {"spike", "stuck", "drift"}
    for field, output in seen["spike"]:
        index = FIELDS.index(field)
        assert abs(output[index] - base[index]) >= 10
    for field, output in seen["stuck"]:
        index = FIELDS.index(field)
        assert output[index] == base[index]


def test_labels_file_has_the_exact_columns_and_joins_to_readings(labels_file):
    rate = 0.05
    summary, broker, _ = run_fleet(settings(devices=30, duration_s=600, anomaly_rate=rate, labels_path=labels_file, run_id="t1"))
    with open(labels_file, newline="", encoding="utf-8") as file:
        header = file.readline().strip()
        file.seek(0)
        rows = list(csv.DictReader(file))
    assert header == "run_id,device_id,ts,seq,kind,field,episode"
    sent = readings(broker)
    assert len(rows) == summary["labels_written"] == sum(summary["anomalies"].values())
    assert abs(len(rows) / len(sent) - rate) / rate < 0.25
    assert {r["kind"] for r in rows} == {"spike", "stuck", "drift"}
    assert {r["field"] for r in rows} == set(FIELDS)
    assert {r["run_id"] for r in rows} == {"t1"}
    by_id = {r["msg_id"]: r for r in sent}
    for row in rows:
        reading = by_id[f"t1.{row['device_id']}.{row['seq']}"]
        assert reading["device_id"] == row["device_id"]
        assert float(row["ts"]) == reading["ts"]
        assert int(row["episode"]) >= 1


def test_labels_are_not_in_the_message(labels_file):
    _, broker, _ = run_fleet(settings(duration_s=100, anomaly_rate=0.3, labels_path=labels_file))
    assert all(set(r) == {"device_id", "arch", "ts", "soil_moisture", "temp_c", "humidity", "source", "msg_id"} for r in readings(broker))


def test_labels_file_reset_each_run(labels_file):
    run_fleet(settings(duration_s=100, anomaly_rate=0.3, labels_path=labels_file))
    run_fleet(settings(duration_s=100, anomaly_rate=0.0, labels_path=labels_file))
    with open(labels_file, encoding="utf-8") as file:
        assert file.read() == "run_id,device_id,ts,seq,kind,field,episode\n"


def test_injected_values_stay_inside_the_schema(labels_file):
    _, broker, _ = run_fleet(settings(devices=20, duration_s=300, anomaly_rate=0.5, labels_path=labels_file))
    assert all(0 <= r["soil_moisture"] <= 100 and 0 <= r["humidity"] <= 100 and -50 <= r["temp_c"] <= 100 for r in readings(broker))
