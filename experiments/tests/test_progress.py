from __future__ import annotations

import json
import threading

from agri_exp.orchestrator import PHASES
from agri_exp.progress import PROGRESS_FILE, EtaTracker, Progress, meta_snapshot
from conftest import Rig as VirtualRig
from conftest import one_run_matrix
from test_field import Rig as FieldRig
from test_field import matrix_of
from test_field_wifi import physical_matrix, weak_matrix


def read(path):
    return json.loads((path / PROGRESS_FILE).read_text(encoding="utf-8"))


def virtual_meta(tmp_path, progress_dir=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    rig = VirtualRig(tmp_path)
    matrix = one_run_matrix()
    orchestrator = rig.orchestrator(matrix)
    if progress_dir is not None:
        orchestrator.progress = Progress(progress_dir, "virtual", rig.testbed.clock.now, rig.output.append)
    condition = matrix.conditions[0]
    status = orchestrator.run_one(condition, 1)
    text = (rig.campaign_dir / condition.run_id / "meta.json").read_text(encoding="utf-8")
    return status, text.replace(str(tmp_path).replace("\\", "\\\\"), "<tmp>"), rig


def field_meta(tmp_path, progress_dir=None, matrix=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    rig = FieldRig(tmp_path)
    matrix = matrix or matrix_of()
    orchestrator = rig.orchestrator(matrix)
    if progress_dir is not None:
        orchestrator.progress = Progress(progress_dir, "field", rig.bed.clock.now, rig.output.append)
    condition = matrix.conditions[0]
    status = orchestrator.run_one(condition, 1)
    text = (rig.campaign_dir / condition.run_id / "meta.json").read_text(encoding="utf-8")
    return status, text.replace(str(tmp_path).replace("\\", "\\\\"), "<tmp>"), rig


def test_virtual_meta_is_the_same_with_and_without_progress(tmp_path):
    plain = virtual_meta(tmp_path / "a")
    tracked = virtual_meta(tmp_path / "b", tmp_path / "state")
    assert plain[0] == tracked[0] == "ok"
    assert plain[1].replace("<tmp>", "") == tracked[1].replace("<tmp>", "")
    body = read(tmp_path / "state")
    assert body["target"] == "virtual" and body["planned"] == list(PHASES)
    assert body["meta"]["status"] == "ok" and "measure" in body["meta"]["phases"] and "finished" in body["meta"]["phases"]
    assert "status" in body["meta"]["panel_check"] and body["last_error"] is None


def test_field_meta_is_the_same_with_and_without_progress(tmp_path):
    plain = field_meta(tmp_path / "a", matrix=weak_matrix())
    tracked = field_meta(tmp_path / "b", tmp_path / "state", matrix=weak_matrix())
    assert plain[0] == tracked[0] == "ok"
    assert plain[1].replace("<tmp>", "") == tracked[1].replace("<tmp>", "")
    body = read(tmp_path / "state")
    assert body["target"] == "field" and body["meta"]["wifi_link"]["txpower"]["ok"] is True
    assert body["eta"]["remaining_runs"] == 0 and body["eta"]["run_end"] >= body["eta"]["phase_end"] if body["eta"]["phase_end"] else True


def test_a_progress_write_error_only_reaches_the_log(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the state folder should be", encoding="utf-8")
    status, text, rig = field_meta(tmp_path / "run", blocker)
    meta = json.loads(text)
    assert status == "ok" and meta["status"] == "ok" and meta["gaps"] == []
    assert any(PROGRESS_FILE in line and "not written" in line for line in rig.output)


def test_operator_wait_is_visible_while_the_prompt_is_open(tmp_path):
    rig = FieldRig(tmp_path, weak_method="physical")
    matrix = physical_matrix()
    orchestrator = rig.orchestrator(matrix)
    state = tmp_path / "state"
    orchestrator.progress = Progress(state, "field", rig.bed.clock.now, rig.output.append)
    seen = []

    def operator(text):
        seen.append(read(state)["operator"])
        return ""

    orchestrator.operator = operator
    orchestrator.run([c.run_id for c in matrix.plan("physical")])
    assert [item["text"] for item in seen] == [
        "Move N1 to the weak Wi-Fi position, then press Enter. It stays there for the whole weak block",
        "The weak block is over. Move N1 back to its normal position, then press Enter",
    ]
    assert all(isinstance(item["since"], float) for item in seen)
    assert read(state)["operator"] is None


def test_a_campaign_abort_is_kept_as_the_last_error(tmp_path):
    rig = FieldRig(tmp_path)
    matrix = weak_matrix()
    orchestrator = rig.orchestrator(matrix)
    state = tmp_path / "state"
    orchestrator.progress = Progress(state, "field", rig.bed.clock.now, rig.output.append)
    rig.bed.auto_rc = 0
    orchestrator.run([])
    rig.bed.auto_rc = 1
    orchestrator._txpower_dirty = True
    report = orchestrator.run([matrix.conditions[0].run_id])
    body = read(state)
    assert report.aborted or report.statuses
    assert body["last_error"]["kind"] == "campaign" and "transmit power" in body["last_error"]["message"]
    assert body["run_id"] is None and body["campaign"]["total"] == 1


def test_heartbeat_rewrites_the_file(tmp_path):
    ticks = iter(range(1_000_000))
    progress = Progress(tmp_path, "field", lambda: float(next(ticks)), print, heartbeat_s=0.01)
    progress.write()
    first = read(tmp_path)["updated_at"]
    done = threading.Event()
    progress.start_heartbeat()
    done.wait(0.2)
    progress.stop_heartbeat()
    assert read(tmp_path)["updated_at"] > first


def test_eta_scales_the_plan_with_the_observed_ratio():
    eta = EtaTracker()
    assert eta.eta(100.0, 50.0, 100.0, [100.0, 100.0], 120.0)["campaign_end"] == 350.0
    eta.record(150.0, 100.0)
    out = eta.eta(100.0, 50.0, 100.0, [100.0, 100.0], 120.0)
    assert out == {"phase_end": 120.0, "run_end": 200.0, "campaign_end": 500.0, "remaining_runs": 2, "ratio": 1.5}


def test_snapshot_keeps_only_the_listed_fields():
    meta = {"phases": {"a": 1.0}, "status": "running", "brokers": {"x": 1}, "wifi_link": {"wifi": "weak", "stations": {"start": {}}, "txpower": {"ok": True}},
            "config": {"channel": "mqtt", "cfg": {"n1": "abc"}, "stimulus": {"epoch": 1}}}
    snap = meta_snapshot(meta)
    assert set(snap) == {"phases", "status", "wifi_link", "config"}
    assert "stations" not in snap["wifi_link"] and "stimulus" not in snap["config"]


class Ticks:
    def __init__(self):
        self.value = 1_000.0
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            self.value += 1.0
            return self.value


def wait_for(condition, timeout_s=5.0):
    deadline = threading.Event()
    timer = threading.Timer(timeout_s, deadline.set)
    timer.start()
    try:
        while not deadline.is_set():
            if condition():
                return True
            deadline.wait(0.005)
        return condition()
    finally:
        timer.cancel()


def heartbeat_rig(tmp_path):
    rig = FieldRig(tmp_path, weak_method="physical")
    matrix = physical_matrix()
    orchestrator = rig.orchestrator(matrix)
    state = tmp_path / "state"
    orchestrator.progress = Progress(state, "field", Ticks(), rig.output.append, heartbeat_s=0.01)
    return orchestrator, matrix, state


def test_heartbeat_goes_on_while_the_prompt_is_open(tmp_path):
    orchestrator, matrix, state = heartbeat_rig(tmp_path)
    seen = []

    def operator(text):
        first = read(state)
        moved = wait_for(lambda: read(state)["updated_at"] >= first["updated_at"] + 3)
        seen.append((moved, first["operator"], read(state)["operator"]))
        return ""

    orchestrator.operator = operator
    orchestrator.run([condition.run_id for condition in matrix.plan("physical")])
    assert len(seen) == 2
    for moved, before, after in seen:
        assert moved
        assert before is not None and after is not None and before == after
    assert read(state)["operator"] is None


def test_ctrl_c_at_the_prompt_keeps_the_heartbeat_through_the_cleanup(tmp_path):
    orchestrator, matrix, state = heartbeat_rig(tmp_path)
    seen = {}

    def operator(text):
        seen["operator"] = read(state)["operator"]
        raise KeyboardInterrupt

    cleanup = orchestrator.reset_testbed

    def slow_cleanup():
        first = read(state)["updated_at"]
        seen["beat"] = wait_for(lambda: read(state)["updated_at"] >= first + 3)
        cleanup()

    orchestrator.operator = operator
    orchestrator.reset_testbed = slow_cleanup
    report = orchestrator.run([condition.run_id for condition in matrix.plan("physical")])
    body = read(state)
    assert report.interrupted
    assert seen["operator"] is not None and seen["operator"]["text"].startswith("Move N1 to the weak Wi-Fi position")
    assert seen["beat"]
    assert body["operator"] is None
    assert body["last_error"]["kind"] == "interrupted" and body["last_error"]["message"].endswith("stopped by the operator")
    assert body["run_id"] is None
    assert orchestrator.progress._thread is None
    written = read(state)["updated_at"]
    assert not wait_for(lambda: read(state)["updated_at"] != written, timeout_s=0.1)
