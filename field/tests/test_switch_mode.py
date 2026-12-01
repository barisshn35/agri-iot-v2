import pytest

from conftest import REPO, needs_bash, posix

pytestmark = needs_bash


def fake_switch(lab, previous=""):
    folder = lab.tmp / "compose"
    (folder / "hub").mkdir(parents=True)
    if previous:
        (folder / "hub" / "placement.env").write_text(f"PLACEMENT={previous}\n", encoding="utf-8", newline="\n")
    (folder / "switch-placement.sh").write_text('#!/usr/bin/env bash\necho "switch-placement $*" >> "$FAKE_DIR/events.log"\n', encoding="utf-8", newline="\n")
    return {"COMPOSE_DIR": posix(folder)}


@pytest.mark.parametrize("args", [[], ["moon"], ["fog", "edge"], ["fog", "--tls", "maybe"], ["fog", "--bogus"], ["fog", "--set", "DEVICE_FILTER=*"]])
def test_argument_validation(lab, args):
    assert lab.run("switch-mode.sh", *args, "--dry-run").rc == 2


def test_edge_stops_the_hub_decision_service(lab):
    result = lab.run("switch-mode.sh", "edge", "--dry-run")
    assert result.rc == 0, result.err
    assert "up:       mosquitto gateway nodewatch" in result.out
    assert "down:     decision" in result.out
    assert "rm --stop --force decision" in result.out


@pytest.mark.parametrize("mode,decision", [("fog", True), ("cloud", False)])
def test_other_modes_use_the_table(lab, mode, decision):
    result = lab.run("switch-mode.sh", mode, "--dry-run")
    assert result.rc == 0, result.err
    assert ("decision" in result.out.split("up:", 1)[1].splitlines()[0]) is decision


@pytest.mark.parametrize("mode", ["edge", "fog", "cloud"])
def test_wraps_switch_placement_with_the_device_filter(lab, mode):
    env = {**fake_switch(lab), "HUB_ENV_FILE": posix(lab.hub_env)}
    result = lab.run("switch-mode.sh", mode, "--metrics", "--wait", "--set", "RUN_ID=r1", env=env)
    assert result.rc == 0, result.err
    call = lab.events()[-1]
    assert call.startswith(f"switch-placement {mode} --vm hub --net-profile clear --set DEVICE_FILTER=n1")
    assert "--metrics --wait --set RUN_ID=r1" in call


def test_change_of_mode_asks_for_a_reflash(lab):
    env = fake_switch(lab, previous="fog")
    result = lab.run("switch-mode.sh", "edge", "--tls", "on", env=env)
    assert "not finished until both nodes are reflashed" in result.out
    assert "AGRI_MODE=edge pio run -e field-tls-on -t upload" in result.out
    assert "AGRI_MODE=edge pio run -e climate-tls-on -t upload" in result.out


def test_same_mode_does_not_ask_for_a_reflash_of_the_mode(lab):
    env = fake_switch(lab, previous="fog")
    result = lab.run("switch-mode.sh", "fog", env=env)
    assert "MODE is unchanged" in result.out


def test_first_use_asks_for_a_reflash(lab):
    assert "reflashed" in lab.run("switch-mode.sh", "fog", env=fake_switch(lab)).out


def test_cloud_needs_the_cloud_address(lab):
    lab.hub_env.write_text("", encoding="utf-8")
    result = lab.run("switch-mode.sh", "cloud", env=fake_switch(lab))
    assert result.rc == 2
    assert "UPSTREAM_MQTT_HOST" in result.err
    assert lab.events() == []


def test_firmware_build_names_exist():
    text = (REPO / "firmware" / "platformio.ini").read_text(encoding="utf-8")
    for name in ("field-tls-on", "field-tls-off", "climate-tls-on", "climate-tls-off"):
        assert f"[env:{name}]" in text


def test_real_switch_placement_accepts_the_device_filter(lab):
    result = lab.shell(f"bash '{posix(REPO / 'infra' / 'compose' / 'switch-placement.sh')}' fog --vm hub --set DEVICE_FILTER=n1 --dry-run")
    assert result.rc == 0, result.err


def test_hub_profile_is_written_for_the_compose_wrapper(lab):
    env = {**fake_switch(lab), "HUB_ENV_FILE": posix(lab.hub_env)}
    result = lab.run("switch-mode.sh", "fog", "--hub-profile", "constrained", env=env)
    assert result.rc == 0, result.err
    assert (lab.tmp / "compose" / "hub" / "profile.env").read_text(encoding="utf-8") == "HUB_PROFILE=constrained\n"
    assert "cpus 0.5 and 512m" in result.out
    back = lab.run("switch-mode.sh", "fog", "--hub-profile", "full", env=env)
    assert back.rc == 0 and (lab.tmp / "compose" / "hub" / "profile.env").read_text(encoding="utf-8") == "HUB_PROFILE=full\n"
    assert lab.run("switch-mode.sh", "fog", "--hub-profile", "tiny", "--dry-run").rc == 2


def test_no_hub_profile_leaves_the_file_alone(lab):
    env = {**fake_switch(lab), "HUB_ENV_FILE": posix(lab.hub_env)}
    assert lab.run("switch-mode.sh", "fog", env=env).rc == 0
    assert not (lab.tmp / "compose" / "hub" / "profile.env").exists()
