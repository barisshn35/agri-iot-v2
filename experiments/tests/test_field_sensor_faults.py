import csv
import json

from agri_exp.field_collect import READING_COLUMNS, read_field_messages
from agri_exp.collect import write_csv

NOW = 1_760_000_000.0


def write_raw(run_dir, messages):
    with (run_dir / "mqtt_hub.jsonl").open("w", encoding="utf-8") as stream:
        for message in messages:
            stream.write(json.dumps({"rx_ts": NOW, "topic": f"agri/sensors/{message['device_id']}", "payload": json.dumps(message)}) + "\n")


def reading(msg_id, **fields):
    return {"device_id": "n1", "arch": "fog", "ts": NOW, "source": "esp32", "msg_id": msg_id, **fields}


def collected(run_dir, messages):
    write_raw(run_dir, messages)
    result = read_field_messages(run_dir, "r", "fog", ("hub",))
    write_csv(run_dir / "readings.csv", READING_COLUMNS, result.readings.rows)
    with (run_dir / "readings.csv").open(encoding="utf-8", newline="") as stream:
        return result, {row["msg_id"]: row for row in csv.DictReader(stream)}


def test_sensor_faults_become_one_cell_and_the_value_stays_empty(tmp_path):
    _, rows = collected(tmp_path, [reading("n1.1.1.1", soil_moisture=30.0, sensor_faults=["soil_moisture_30", "soil_temp_c"])])
    assert rows["n1.1.1.1"]["sensor_faults"] == "soil_moisture_30;soil_temp_c"
    assert rows["n1.1.1.1"]["soil_temp_c"] == ""
    assert rows["n1.1.1.1"]["soil_moisture"] == "30.0"


def test_reading_without_faults_has_an_empty_cell(tmp_path):
    _, rows = collected(tmp_path, [reading("n1.1.1.1", soil_moisture=30.0, soil_temp_c=18.0)])
    assert rows["n1.1.1.1"]["sensor_faults"] == ""


def test_invalid_sensor_faults_are_rejected_and_not_collected(tmp_path):
    result, rows = collected(tmp_path, [reading("n1.1.1.1", soil_moisture=30.0, sensor_faults=["battery"]), reading("n1.1.1.2", soil_moisture=30.0, sensor_faults=["soil_moisture"])])
    assert rows == {}
    assert result.rejected == {"bad_field": 2}
