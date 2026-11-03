from __future__ import annotations

import json
import re
import shlex
import time

import fastjsonschema
import pytest

from conftest import REPO, ROUTER, Lab

RURAL = "qdisc netem 8001: root delay 60ms 15ms distribution normal loss 1% rate 2mbit"
POOR = "qdisc netem 8001: root delay 150ms 40ms distribution normal loss 5% rate 512kbit"
GOOD = "qdisc netem 8001: root delay 10ms 2ms"
STATUS_SCHEMA = REPO / "services" / "common" / "agri_common" / "schemas" / "status.json"


def publishes(lab: Lab) -> list[dict]:
    path = lab.tmp / "publish.log"
    if not path.exists():
        return []
    found = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.search(r"-m (\{.*?\})", line)
        found.append({"line": line, "message": json.loads(match.group(1))})
    return found


def index_of(events: list[str], prefix: str) -> int:
    return next(i for i, e in enumerate(events) if e.startswith(prefix))


@pytest.mark.parametrize("seconds", ["30", "120", "600", "86400", "999999"])
def test_any_duration_in_dry_run(lab: Lab, seconds):
    r = lab.run("outage.sh", "--dry-run", seconds)
    assert r.rc == 0, r.err
    assert r.has("sleep", seconds)
    assert not lab.events() and not lab.state.exists()


def test_dry_run_order_touches_only_wan_b(lab: Lab):
    r = lab.run("outage.sh", "--dry-run", "30")
    commands = r.commands
    down = commands.index(["ip", "link", "set", "dev", lab.wan_b, "down"])
    sleep = commands.index(["sleep", "30"])
    up = commands.index(["ip", "link", "set", "dev", lab.wan_b, "up"])
    pubs = [i for i, c in enumerate(commands) if "mosquitto_pub" in c]
    assert down < pubs[0] < sleep < up < pubs[1]
    assert not any(lab.wan_a in c for c in commands)


@pytest.mark.parametrize("args", [
    [], ["0"], ["-5"], ["abc"], ["30s"], ["2m"], ["1.5"], ["5;reboot"], ["$(id)"],
    ["30", "cut"], ["30", "link", "extra"], ["--bogus", "30"], ["--config"],
])
def test_invalid_arguments_touch_nothing(lab: Lab, args):
    r = lab.run("outage.sh", *args)
    assert r.rc == 2, (r.out, r.err)
    assert not lab.events()


@pytest.mark.parametrize("text", [
    "MQTT_HOST=x;reboot\n", "EVIL=1\n", "MQTT_HOST=h\nMQTT_TLS=yes\n", "MQTT_HOST=h\nMQTT_TLS=on\n",
    "MQTT_HOST=h\nMQTT_PORT=abc\n",
])
def test_invalid_mqtt_settings_are_rejected_before_the_cut(lab: Lab, text):
    lab.set_mqtt(text)
    assert lab.run("outage.sh", "1").rc == 2
    assert not lab.events()


def test_requires_root_without_dry_run(lab: Lab):
    (lab.bin / "id").write_text("#!/usr/bin/env bash\necho 1000\n", encoding="utf-8", newline="\n")
    r = lab.run("outage.sh", "1")
    assert r.rc == 1 and "root" in r.err and not lab.events()


def test_link_outage_sequence_and_exit_code(lab: Lab):
    r = lab.run("outage.sh", "1")
    assert r.rc == 0, r.err
    events = lab.events()
    assert index_of(events, f"ip link set dev {lab.wan_b} down") < index_of(events, f"ip link set dev {lab.wan_b} up")
    assert lab.link_state(lab.wan_b) == "up"
    assert lab.link_state(lab.wan_a) is None
    assert not lab.marker().exists()
    states = [line.split()[0] for line in r.out.splitlines()]
    assert states == ["wan_state=down", "wan_state=up"]


def test_up_is_published_after_the_link_is_back(lab: Lab):
    lab.run("outage.sh", "1")
    events = lab.events()
    up = index_of(events, f"ip link set dev {lab.wan_b} up")
    pubs = [i for i, e in enumerate(events) if e.startswith("mosquitto_pub")]
    assert len(pubs) == 2
    assert pubs[0] < up < pubs[1]
    assert '"wan_state":"up"' in events[pubs[1]]


def test_status_messages_match_the_contract_schema(lab: Lab):
    validate = fastjsonschema.compile(json.loads(STATUS_SCHEMA.read_text(encoding="utf-8")))
    lab.run("outage.sh", "1")
    down, up = publishes(lab)
    for item, state in ((down, "down"), (up, "up")):
        message = validate(item["message"])
        assert set(message) == {"node", "ts", "wan_state", "queue_len"}
        assert message["node"] == "router" and message["wan_state"] == state and message["queue_len"] == 0
        assert isinstance(message["ts"], float)
        argv = shlex.split(item["line"].replace(json.dumps(message, separators=(",", ":")), "PAYLOAD"))
        assert argv[argv.index("-t") + 1] == "agri/status/router"
        assert argv[argv.index("-q") + 1] == "1"
        assert argv[argv.index("-h") + 1] == "10.20.0.11"
        assert argv[argv.index("-p") + 1] == "8883"
        assert argv[argv.index("-u") + 1] == "router"
        assert argv[argv.index("--cafile") + 1] == "/etc/agri-router/ca.crt"
    assert up["message"]["ts"] >= down["message"]["ts"]


def test_password_is_never_on_the_command_line_or_output(lab: Lab):
    r = lab.run("outage.sh", "1")
    assert "Sup3r-s3cret" not in r.out + r.err
    assert "Sup3r-s3cret" not in "\n".join(lab.events())
    assert "-P Sup3r-s3cret" in (lab.tmp / "mosquitto_config.log").read_text(encoding="utf-8")
    dry = lab.run("outage.sh", "--dry-run", "1")
    assert "Sup3r-s3cret" not in dry.out + dry.err


def test_no_broker_configured_still_runs_the_outage(lab: Lab):
    lab.mqtt_env.unlink()
    r = lab.run("outage.sh", "1")
    assert r.rc == 0 and lab.link_state(lab.wan_b) == "up"
    assert publishes(lab) == [] and "not be published" in r.err


@pytest.mark.parametrize("mode", ["refused", "missing"])
def test_failing_publish_does_not_change_the_outage(lab: Lab, mode):
    lab.run("wan-profile.sh", "rural")
    r = lab.run("outage.sh", "1", env={"FAKE_MQTT_MODE": mode})
    assert r.rc == 0, r.err
    assert lab.link_state(lab.wan_b) == "up" and lab.qdisc(lab.wan_b) == RURAL
    assert len(publishes(lab)) == 2


def test_hanging_broker_does_not_extend_the_outage(lab: Lab):
    lab.set_conf(MQTT_PUBLISH_TIMEOUT_S="3")
    r = lab.shell(
        f"bash '{ROUTER.as_posix()}/outage.sh' 1; echo rc=$?",
        env={"FAKE_MQTT_MODE": "hang"}, timeout=40)
    assert "rc=0" in r.out, (r.out, r.err)
    down_ts = float(re.search(r"wan_state=down ts=([\d.]+)", r.out).group(1))
    assert lab.link_time(lab.wan_b) - down_ts < 2.5
    assert len(publishes(lab)) == 2


@pytest.mark.parametrize("profile, expected", [("good", GOOD), ("rural", RURAL), ("poor", POOR), ("bad", POOR)])
@pytest.mark.parametrize("mode", ["link", "loss"])
def test_active_profile_survives_the_outage(lab: Lab, profile, expected, mode):
    assert lab.run("wan-profile.sh", profile).rc == 0
    assert lab.run("outage.sh", "1", mode).rc == 0
    assert lab.qdisc(lab.wan_b) == expected
    assert lab.qdisc(lab.wan_a) == expected
    assert lab.link_state(lab.wan_b) in (None, "up")


def test_profile_survives_even_if_link_up_drops_the_qdisc(lab: Lab):
    lab.run("wan-profile.sh", "rural")
    assert lab.run("outage.sh", "1", env={"FAKE_IP_UP_WIPES_QDISC": "1"}).rc == 0
    assert lab.qdisc(lab.wan_b) == RURAL


@pytest.mark.parametrize("mode", ["link", "loss"])
def test_clear_stays_clear_after_the_outage(lab: Lab, mode):
    lab.run("wan-profile.sh", "clear")
    assert lab.run("outage.sh", "1", mode).rc == 0
    assert lab.qdisc(lab.wan_b) is None


def test_loss_mode_uses_one_netem_and_never_touches_the_link(lab: Lab):
    lab.run("wan-profile.sh", "rural")
    assert lab.run("outage.sh", "1", "loss").rc == 0
    events = lab.events()
    assert f"tc qdisc replace dev {lab.wan_b} root netem loss 100%" in events
    assert not [e for e in events if e.startswith("ip link")]
    assert not [e for e in events if lab.wan_a in e and "netem loss 100%" in e]


def signal_script(sig: str, wait_for: str, script_args: str) -> str:
    return f"""
set -m
bash '{ROUTER.as_posix()}/outage.sh' {script_args} > "$FAKE_DIR/out.txt" 2> "$FAKE_DIR/err.txt" &
pid=$!
for i in $(seq 200); do grep -q '{wait_for}' "$FAKE_DIR/events.log" 2>/dev/null && break; sleep 0.05; done
sleep 0.2
kill -{sig} $pid
wait $pid
echo "rc=$?"
"""


@pytest.mark.parametrize("sig, code", [("TERM", 143), ("HUP", 129), ("INT", 130), ("QUIT", 131)])
@pytest.mark.parametrize("mode", ["link", "loss"])
def test_signal_restores_the_link_and_the_profile(lab: Lab, sig, code, mode):
    lab.run("wan-profile.sh", "rural")
    started = time.monotonic()
    r = lab.shell(signal_script(sig, "mosquitto_pub", f"600 {mode}"), timeout=60)
    assert f"rc={code}" in r.out, (r.out, r.err, (lab.tmp / "err.txt").read_text())
    assert time.monotonic() - started < 30
    assert lab.link_state(lab.wan_b) in (None, "up")
    assert lab.qdisc(lab.wan_b) == RURAL
    assert not lab.marker().exists()
    assert [p["message"]["wan_state"] for p in publishes(lab)] == ["down", "up"]


def test_signal_during_a_hanging_publish_restores_at_once(lab: Lab):
    lab.set_conf(MQTT_PUBLISH_TIMEOUT_S="3")
    lab.run("wan-profile.sh", "poor")
    r = lab.shell(signal_script("TERM", "mosquitto_pub", "600"), env={"FAKE_MQTT_MODE": "hang"}, timeout=60)
    assert "rc=143" in r.out, (r.out, r.err)
    assert lab.link_state(lab.wan_b) == "up" and lab.qdisc(lab.wan_b) == POOR


def test_second_signal_during_restore_does_not_abort_it(lab: Lab):
    lab.run("wan-profile.sh", "rural")
    script = f"""
set -m
bash '{ROUTER.as_posix()}/outage.sh' 600 > "$FAKE_DIR/out.txt" 2> "$FAKE_DIR/err.txt" &
pid=$!
for i in $(seq 200); do grep -q mosquitto_pub "$FAKE_DIR/events.log" 2>/dev/null && break; sleep 0.05; done
sleep 0.2
kill -TERM $pid
for i in $(seq 200); do grep -q ' up$' "$FAKE_DIR/events.log" 2>/dev/null && break; sleep 0.05; done
kill -TERM $pid 2>/dev/null
kill -HUP $pid 2>/dev/null
wait $pid
echo "rc=$?"
"""
    r = lab.shell(script, env={"FAKE_IP_UP_SLEEP": "1"}, timeout=60)
    assert "rc=143" in r.out, (r.out, r.err)
    assert lab.link_state(lab.wan_b) == "up" and lab.qdisc(lab.wan_b) == RURAL
    assert [p["message"]["wan_state"] for p in publishes(lab)] == ["down", "up"]


def test_closed_output_pipe_does_not_leave_the_link_down(lab: Lab):
    lab.run("wan-profile.sh", "rural")
    r = lab.shell(f"bash '{ROUTER.as_posix()}/outage.sh' 1 2>&1 | true; echo \"rc=${{PIPESTATUS[0]}}\"", timeout=30)
    assert "rc=0" in r.out, (r.out, r.err)
    assert lab.link_state(lab.wan_b) == "up" and lab.qdisc(lab.wan_b) == RURAL


def test_link_up_is_retried(lab: Lab):
    r = lab.run("outage.sh", "1", env={"FAKE_IP_UP_FAIL_TIMES": "1"})
    assert r.rc == 0, r.err
    assert lab.link_state(lab.wan_b) == "up"


def test_restore_failure_is_exit_4_and_keeps_the_marker(lab: Lab):
    r = lab.run("outage.sh", "1", env={"FAKE_IP_UP_FAIL_TIMES": "99"})
    assert r.rc == 4, r.err
    assert lab.link_state(lab.wan_b) == "down"
    assert lab.marker().exists()
    assert [p["message"]["wan_state"] for p in publishes(lab)] == ["down"]


def test_failed_cut_is_exit_1_without_status_messages(lab: Lab):
    lab.run("wan-profile.sh", "good")
    r = lab.run("outage.sh", "30", env={"FAKE_IP_DOWN_FAIL": "1"})
    assert r.rc == 1, r.err
    assert publishes(lab) == []
    assert lab.qdisc(lab.wan_b) == GOOD and not lab.marker().exists()


def active_outage(lab: Lab, command: str) -> str:
    return f"""
bash '{ROUTER.as_posix()}/outage.sh' 3 > /dev/null 2>&1 &
pid=$!
for i in $(seq 200); do grep -q ' down$' "$FAKE_DIR/events.log" 2>/dev/null && break; sleep 0.05; done
{command}
echo "inner=$?"
wait $pid
echo "outer=$?"
"""


def test_second_outage_is_refused_while_one_is_active(lab: Lab):
    r = lab.shell(active_outage(lab, f"bash '{ROUTER.as_posix()}/outage.sh' 1"), timeout=40)
    assert "inner=3" in r.out and "outer=0" in r.out, (r.out, r.err)


def test_wan_profile_is_refused_during_an_outage(lab: Lab):
    lab.run("wan-profile.sh", "good")
    r = lab.shell(active_outage(lab, f"bash '{ROUTER.as_posix()}/wan-profile.sh' poor"), timeout=40)
    assert "inner=3" in r.out and "outer=0" in r.out, (r.out, r.err)
    assert lab.qdisc(lab.wan_b) == GOOD
    assert (lab.state / "profile").read_text().strip() == "good"


@pytest.mark.parametrize("script, args", [("outage.sh", ["1"]), ("wan-profile.sh", ["rural"])])
def test_stale_marker_from_a_killed_outage_is_recovered(lab: Lab, script, args):
    lab.run("wan-profile.sh", "rural")
    lab.marker().write_text(f"999999 link {lab.wan_b}\n", encoding="utf-8", newline=chr(10))
    (lab.tmp / f"link.{lab.wan_b}").write_text("down 0\n", encoding="utf-8", newline=chr(10))
    r = lab.run(script, *args)
    assert r.rc == 0, r.err
    assert "stale outage marker" in r.err
    assert lab.link_state(lab.wan_b) == "up" and lab.qdisc(lab.wan_b) == RURAL
    assert not lab.marker().exists()


def test_invalid_saved_profile_falls_back_to_clear(lab: Lab):
    lab.state.mkdir()
    (lab.state / "profile").write_text("$(reboot)\n", encoding="utf-8")
    r = lab.run("outage.sh", "1")
    assert r.rc == 0 and "invalid state" in r.err
    assert lab.qdisc(lab.wan_b) is None
