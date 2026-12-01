import json
import re
from pathlib import Path

import fastjsonschema
import pytest

from conftest import FIELD, REPO, Lab, index_of, needs_bash, posix

STATUS_SCHEMA = REPO / "services" / "common" / "agri_common" / "schemas" / "status.json"
pytestmark = needs_bash


def payloads(lab: Lab) -> list[dict]:
    found = []
    for event in lab.events():
        if event.startswith("mosquitto_pub"):
            found.append(json.loads(re.search(r"-m (\{.*\})", event).group(1)))
    return found


def signal_script(sig: str, wait_for: str, args: str) -> str:
    return f"""
set -m
bash '{posix(FIELD)}/fault.sh' {args} > "$FAKE_DIR/out.txt" 2> "$FAKE_DIR/err.txt" &
pid=$!
for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do grep -q '{wait_for}' "$FAKE_DIR/events.log" 2>/dev/null && break; /usr/bin/sleep 0.2; done
kill -{sig} $pid
wait $pid
echo "rc=$?"
"""


@pytest.mark.parametrize("value,seconds", [("30s", 30), ("2m", 120), ("10m", 600), ("45", 45)])
def test_duration_shortcuts(lab, value, seconds):
    result = lab.run("fault.sh", "node", value, "--dry-run")
    assert result.rc == 0, result.err
    assert f"sleep {seconds}" in result.out


@pytest.mark.parametrize("args", [[], ["wan"], ["moon", "2m"], ["wan", "0"], ["wan", "1h"], ["wan", "-5"], ["wan", "2m", "x"], ["wan", "2m", "--bogus"]])
def test_argument_validation(lab, args):
    assert lab.run("fault.sh", *args, "--dry-run").rc == 2


def test_dry_run_changes_nothing(lab):
    result = lab.run("fault.sh", "wan", "2m", "--dry-run")
    assert result.rc == 0, result.err
    assert lab.events() == []
    assert "fault=wan state=down" in result.out and "fault=wan state=up" in result.out


def test_requires_root(lab):
    lab.tool("id", "#!/usr/bin/env bash\necho 1000\n")
    result = lab.run("fault.sh", "wan", "1")
    assert result.rc == 1 and "root" in result.err
    assert lab.rules() == ""


def test_wan_needs_a_cloud_address(lab):
    lab.hub_env.write_text("", encoding="utf-8")
    assert lab.run("fault.sh", "wan", "1").rc == 2


def test_wan_drops_only_cloud_8883_on_every_path(lab):
    result = lab.run("fault.sh", "wan", "1")
    assert result.rc == 0, result.err
    rules = lab.rules()
    for chain in ("forward", "output", "input"):
        assert f"chain {chain}" in rules
    forward = rules.split("chain forward", 1)[1].split("}", 1)[0]
    assert "ip daddr 203.0.113.10 tcp dport 8883 drop" in forward
    assert "ip saddr 203.0.113.10 tcp sport 8883 drop" in forward
    dropped = [line.strip() for line in rules.splitlines() if line.strip().endswith("drop")]
    assert all("203.0.113.10" in line and "8883" in line and line.split()[3] == "tcp" for line in dropped)
    assert "udp" not in rules


def test_wan_table_is_removed_after_the_fault(lab):
    assert lab.run("fault.sh", "wan", "1").rc == 0
    assert lab.tables() == []
    events = lab.events()
    assert index_of(events, "nft -f -") < index_of(events, "sleep 1") < index_of(events, "nft delete table inet agri_fault")


def test_cut_runs_before_the_wan_counter_chain():
    fault = (FIELD / "fault.sh").read_text(encoding="utf-8")
    counter = (FIELD / "wan-counter.sh").read_text(encoding="utf-8")
    assert re.findall(r"hook \w+ priority (-?\d+)", fault) == ["-20"] * 6
    assert re.findall(r"hook \w+ priority (-?\d+)", counter) == ["-10"] * 3


def test_stdout_gives_the_times(lab):
    result = lab.run("fault.sh", "wan", "1")
    lines = result.out.splitlines()
    assert re.fullmatch(r"fault=wan state=down ts=\d+\.\d{3}", lines[0])
    assert re.fullmatch(r"fault=wan state=up ts=\d+\.\d{3}", lines[1])


def test_events_are_logged(lab):
    lab.run("fault.sh", "wan", "1")
    log = (lab.tmp / "fault.log").read_text(encoding="utf-8").splitlines()
    assert len(log) == 2
    assert "fault=wan state=down requested_s=1" in log[0]
    assert "fault=wan state=up requested_s=1" in log[1]


def test_status_messages_follow_the_contract(lab):
    validate = fastjsonschema.compile(json.loads(STATUS_SCHEMA.read_text(encoding="utf-8")))
    lab.run("fault.sh", "wan", "1")
    down, up = payloads(lab)
    assert validate(down)["wan_state"] == "down" and validate(up)["wan_state"] == "up"
    assert down["node"] == "fieldfog"
    assert "agri/status/fieldfog" in next(event for event in lab.events() if event.startswith("mosquitto_pub"))


def test_node_status_names_the_target(lab):
    validate = fastjsonschema.compile(json.loads(STATUS_SCHEMA.read_text(encoding="utf-8")))
    result = lab.run("fault.sh", "node", "1")
    assert result.rc == 0, result.err
    assert "cut the power of N2" in result.err and "restore the power of N2" in result.err
    down, up = payloads(lab)
    assert validate(down)["target"] == "n2" and validate(up)["target"] == "n2"
    assert down["wan_state"] == "up" and up["wan_state"] == "up"
    assert lab.rules() == ""
    assert not [event for event in lab.events() if event.startswith("docker")]


def test_password_is_never_on_the_command_line(lab):
    result = lab.run("fault.sh", "wan", "1")
    assert "do-not-show-this" not in " ".join(lab.events()) + result.out + result.err
    assert "-P do-not-show-this" in (lab.tmp / "pub-config.txt").read_text(encoding="utf-8")


def test_a_failed_publish_changes_nothing(lab):
    result = lab.run("fault.sh", "wan", "1", env={"FAKE_PUB_FAIL": "1"})
    assert result.rc == 0
    assert "not published" in result.err
    assert lab.tables() == []


def test_hub_stops_and_starts_the_stack_without_publishing_while_down(lab):
    result = lab.run("fault.sh", "hub", "1")
    assert result.rc == 0, result.err
    events = lab.events()
    stop = index_of(events, " stop")
    start = index_of(events, " up -d")
    assert stop < index_of(events, "sleep 1") < start
    assert "--project-directory" in events[stop]
    assert "--wait" in events[start]
    publishes = [number for number, event in enumerate(events) if event.startswith("mosquitto_pub")]
    assert len(publishes) == 1 and publishes[0] > start
    assert payloads(lab)[0]["wan_state"] == "up"


def test_hub_records_down_only_after_the_stop(lab):
    result = lab.run("fault.sh", "hub", "1")
    assert result.out.splitlines()[0].startswith("fault=hub state=down")


def test_failed_cut_exits_one_and_leaves_no_marker(lab):
    result = lab.run("fault.sh", "wan", "1", env={"FAKE_NFT_FAIL": "1"})
    assert result.rc == 1
    assert "state=down" not in result.out
    assert not (lab.tmp / "run" / "fault").exists()


def test_failed_restore_exits_four_and_keeps_the_marker(lab):
    result = lab.run("fault.sh", "wan", "1", env={"FAKE_NFT_DELETE_FAIL": "1"})
    assert result.rc == 4
    assert "state=up" not in result.out
    assert (lab.tmp / "run" / "fault").exists()


def test_second_fault_is_refused_while_one_runs(lab):
    marker = lab.tmp / "run"
    marker.mkdir()
    script = f"""
/usr/bin/sleep 30 &
holder=$!
printf 'pid=%s\\nfault=wan\\n' "$holder" > '{posix(marker)}/fault'
bash '{posix(FIELD)}/fault.sh' wan 1
code=$?
kill "$holder" 2>/dev/null
echo "rc=$code"
"""
    result = lab.shell(script)
    assert "rc=3" in result.out
    assert lab.rules() == ""


def test_marker_of_a_dead_run_is_cleaned(lab):
    marker = lab.tmp / "run"
    marker.mkdir()
    (marker / "fault").write_text("pid=999999\nfault=wan\n", encoding="utf-8", newline="\n")
    result = lab.run("fault.sh", "wan", "1")
    assert result.rc == 0, result.err
    assert "dead fault.sh" in result.err


@pytest.mark.parametrize("sig,code", [("TERM", 143), ("INT", 130), ("HUP", 129), ("QUIT", 131)])
def test_signal_restores_the_wan(lab, sig, code):
    lab.tool("sleep", '#!/usr/bin/env bash\nprintf "sleep $*\\n" >> "$FAKE_DIR/events.log"\nexec /usr/bin/sleep 30\n')
    result = lab.shell(signal_script(sig, "sleep 600", "wan 10m"))
    assert f"rc={code}" in result.out, result.out + result.err
    assert lab.tables() == []
    output = (lab.tmp / "out.txt").read_text(encoding="utf-8")
    assert "state=down" in output and "state=up" in output
    assert not (lab.tmp / "run" / "fault").exists()


def test_signal_restarts_the_hub_stack(lab):
    lab.tool("sleep", '#!/usr/bin/env bash\nprintf "sleep $*\\n" >> "$FAKE_DIR/events.log"\nexec /usr/bin/sleep 30\n')
    result = lab.shell(signal_script("TERM", "sleep 120", "hub 2m"))
    assert "rc=143" in result.out, result.out + result.err
    events = lab.events()
    assert index_of(events, " stop") < index_of(events, " up -d")


def test_script_has_lf_and_strict_mode():
    for name in ("fault.sh", "wan-counter.sh", "switch-mode.sh", "prepare-hub.sh", "lib/common.sh"):
        data = Path(FIELD / name).read_bytes()
        assert data.startswith(b"#!/usr/bin/env bash\n")
        assert b"\r" not in data
        assert b"set -euo pipefail" in data
