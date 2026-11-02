from __future__ import annotations

import json

import pytest

from agri_exp.state import FAILED, INCOMPLETE, INTERRUPTED, INVALID, OK, RUN_STATUSES, RUNNING, StateError, StateFile


def opened(tmp_path, sha="a", plan=("r1", "r2", "r3")):
    return StateFile.open(tmp_path / "state.json", matrix_name="m", matrix_sha=sha, seed=1, plan=plan)


def test_status_values_are_exactly_the_binding_ones():
    assert RUN_STATUSES == ("ok", "invalid", "incomplete", "failed", "interrupted")


def test_new_state_is_written_and_all_pending(tmp_path):
    state = opened(tmp_path)
    assert state.pending() == ["r1", "r2", "r3"]
    assert json.loads((tmp_path / "state.json").read_text())["plan"] == ["r1", "r2", "r3"]


def test_resume_keeps_stored_order_and_skips_finished(tmp_path):
    state = opened(tmp_path)
    state.mark("r1", RUNNING, 1.0)
    state.mark("r1", OK, 2.0)
    again = StateFile.open(tmp_path / "state.json", matrix_name="m", matrix_sha="a", seed=1, plan=("r3", "r2", "r1"))
    assert again.plan == ["r1", "r2", "r3"]
    assert again.pending() == ["r2", "r3"]
    assert again.data["resumed"] == 1


def test_running_at_start_becomes_interrupted_and_runs_again(tmp_path):
    state = opened(tmp_path)
    state.mark("r1", RUNNING, 1.0)
    state.mark_phase("r1", "window", 2.0)
    again = opened(tmp_path)
    assert again.status("r1") == INTERRUPTED
    assert "r1" in again.pending()
    assert again.attempts("r1") == 1


@pytest.mark.parametrize("status", [FAILED, INCOMPLETE, INVALID])
def test_bad_outcomes_need_retry_flag(tmp_path, status):
    state = opened(tmp_path)
    state.mark("r1", status, 1.0)
    assert "r1" not in state.pending()
    assert "r1" in state.pending(retry_failed=True)


def test_interrupted_always_runs_again(tmp_path):
    state = opened(tmp_path)
    state.mark("r1", INTERRUPTED, 1.0)
    assert "r1" in state.pending()


def test_changed_matrix_is_refused(tmp_path):
    opened(tmp_path)
    with pytest.raises(StateError):
        opened(tmp_path, sha="b")
    with pytest.raises(StateError):
        opened(tmp_path, plan=("r1",))


def test_corrupt_file_is_refused(tmp_path):
    (tmp_path / "state.json").write_text("{", encoding="utf-8")
    with pytest.raises(StateError):
        opened(tmp_path)
    assert StateFile.peek(tmp_path / "state.json") is None


def test_phase_is_recorded_and_cleared(tmp_path):
    state = opened(tmp_path)
    state.mark("r1", RUNNING, 1.0)
    state.mark_phase("r1", "warmup", 2.0)
    stored = json.loads((tmp_path / "state.json").read_text())
    assert stored["runs"]["r1"]["phase"] == "warmup"
    state.mark("r1", OK, 3.0)
    assert state.data["runs"]["r1"]["phase"] is None
    assert state.counts()["ok"] == 1
    assert state.counts()["pending"] == 2
