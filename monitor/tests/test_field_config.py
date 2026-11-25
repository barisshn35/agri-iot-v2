import sqlite3

from app.db import Database
from app.field import field_nodes

NOW = 1_790_000_100.0


def sensor_row(**changes):
    row = {"msg_id": "n1.7.1790000090.1", "device_id": "n1", "arch": "fog", "ts": NOW - 10, "soil_moisture": 20.0, "temp_c": None, "humidity": None, "source": "esp32",
           "soil_moisture_30": 39.0, "soil_temp_c": 21.0, "pressure_hpa": None, "lux": None, "rain": None, "sensor_faults": None}
    row.update(changes)
    return row


def status_row(**changes):
    row = {"node": "n1", "ts": NOW - 5, "wan_state": "up", "queue_len": 0, "uptime_s": 40.0, "buffer_len": 0, "wifi_rssi": -55.0}
    row.update(changes)
    return row


def test_node_card_carries_the_config_id_and_the_stimulus(tmp_path):
    db = Database(tmp_path / "panel.db")
    assert db.insert("sensor", sensor_row(stimulus=True, probe_moisture=41.5), "hub")
    assert db.insert("status", status_row(cfg="3f9a1c0e7b2d"), "hub")
    assert db.insert("status", status_row(ts=NOW - 2, uptime_s=None, buffer_len=None, wifi_rssi=None, queue_len=0, event="link_lost", target="hub"), "hub")
    assert db.insert("status", status_row(node="n2", cfg=None), "hub")
    devices = field_nodes(db, NOW, 60)["devices"]
    assert devices["n1"]["heartbeat"]["cfg"] == "3f9a1c0e7b2d"
    assert devices["n1"]["heartbeat"]["uptime_s"] == 40.0
    assert devices["n1"]["reading"]["stimulus"] is True
    assert devices["n1"]["reading"]["probe_moisture"] == 41.5
    assert devices["n2"]["heartbeat"]["cfg"] is None
    assert devices["n2"]["reading"] is None


def test_readings_without_the_stimulus_keep_it_empty(tmp_path):
    db = Database(tmp_path / "panel.db")
    assert db.insert("sensor", sensor_row(), "hub")
    reading = field_nodes(db, NOW, 60)["devices"]["n1"]["reading"]
    assert reading["stimulus"] is None and reading["probe_moisture"] is None


def test_an_older_database_gets_the_new_columns(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE node_status (node TEXT NOT NULL, ts REAL NOT NULL, wan_state TEXT NOT NULL, queue_len INTEGER NOT NULL, uptime_s REAL, buffer_len INTEGER, wifi_rssi REAL,"
        " event TEXT, target TEXT, broker TEXT NOT NULL);"
        "INSERT INTO node_status VALUES ('n1', 1790000000.0, 'up', 0, 9.0, 0, -50.0, NULL, NULL, 'hub');"
    )
    conn.commit()
    conn.close()
    db = Database(path)
    columns = {row["name"] for row in db.query("PRAGMA table_info(node_status)")}
    assert "cfg" in columns
    assert {"stimulus", "probe_moisture"} <= {row["name"] for row in db.query("PRAGMA table_info(sensor_readings)")}
    assert db.query("SELECT cfg FROM node_status")[0]["cfg"] is None
