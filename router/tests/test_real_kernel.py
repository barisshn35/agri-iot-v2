from __future__ import annotations

import json
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from conftest import ROUTER

EXPECTED = {
    "good": {"delay": 0.010, "jitter": 0.002, "loss": None, "rate": None},
    "rural": {"delay": 0.060, "jitter": 0.015, "loss": 0.01, "rate": 250000},
    "poor": {"delay": 0.150, "jitter": 0.040, "loss": 0.05, "rate": 64000},
}


def sudo(*argv: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["sudo", "-n", *argv], capture_output=True, text=True, timeout=60, check=check)


def kernel_available() -> str | None:
    if not sys.platform.startswith("linux"):
        return "not Linux"
    for tool in ("sudo", "ip", "tc"):
        if shutil.which(tool) is None:
            return f"{tool} not found"
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0:
        return "no passwordless sudo"
    return None


class Namespace:
    def __init__(self, tmp: Path):
        self.name = f"agri-test-{uuid.uuid4().hex[:8]}"
        self.tmp = tmp
        self.state = tmp / "state"
        self.conf = tmp / "router.conf"
        self.wan_a = "wana0"
        self.wan_b = "wanb0"

    def ns(self, *argv: str, check: bool = True) -> subprocess.CompletedProcess:
        return sudo("ip", "netns", "exec", self.name, *argv, check=check)

    def setup(self) -> None:
        sudo("ip", "netns", "add", self.name)
        for iface, address in ((self.wan_a, "10.10.2.254/24"), (self.wan_b, "10.10.3.254/24")):
            self.ns("ip", "link", "add", iface, "type", "dummy")
            self.ns("ip", "addr", "add", address, "dev", iface)
            self.ns("ip", "link", "set", iface, "up")
        self.conf.write_text(
            "WAN_A_IF=auto\nWAN_B_IF=auto\nWAN_A_ADDR=10.10.2.254\nWAN_B_ADDR=10.10.3.254\n"
            "WAN_A_NET=10.10.2.0/24\nWAN_B_NET=10.10.3.0/24\nOFFLOAD_OFF=0\n"
            f"STATE_DIR={self.state}\nTEXTFILE_DIR={self.tmp}/textfile\nMQTT_ENV={self.tmp}/mqtt.env\n"
            "MQTT_PUBLISH_TIMEOUT_S=1\nINSTALL_DIR=/opt/agri-router\nSYSTEMD_DIR=/etc/systemd/system\n"
            "SYSCTL_FILE=/etc/sysctl.d/90-agri-router.conf\n",
            encoding="utf-8",
        )

    def teardown(self) -> None:
        sudo("ip", "netns", "del", self.name, check=False)
        sudo("rm", "-rf", str(self.state), check=False)

    def script(self, name: str, *args: str) -> subprocess.CompletedProcess:
        return self.ns("env", f"ROUTER_CONF={self.conf}", "bash", str(ROUTER / name), *args, check=False)

    def root(self, iface: str) -> dict:
        return json.loads(self.ns("tc", "-j", "qdisc", "show", "dev", iface, "root").stdout)[0]


@pytest.fixture
def kernel(tmp_path):
    reason = kernel_available()
    if reason:
        pytest.skip(f"real tc test needs root and tc: {reason}")
    tmp_path.chmod(0o755)
    space = Namespace(tmp_path)
    try:
        space.setup()
    except subprocess.CalledProcessError as error:
        space.teardown()
        pytest.skip(f"cannot create a network namespace with dummy links: {error.stderr.strip()}")
    sudo("modprobe", "sch_netem", check=False)
    probe = space.ns("tc", "qdisc", "add", "dev", space.wan_a, "root", "netem", "delay", "1ms", check=False)
    if probe.returncode != 0:
        space.teardown()
        pytest.skip(f"netem not available in this kernel: {probe.stderr.strip()}")
    space.ns("tc", "qdisc", "del", "dev", space.wan_a, "root")
    yield space
    space.teardown()


def assert_profile(root: dict, profile: str) -> None:
    expected = EXPECTED[profile]
    assert root["kind"] == "netem"
    options = root["options"]
    assert set(options) <= {"limit", "delay", "loss-random", "rate", "ecn", "gap", "seed"}, options
    assert options["limit"] == 1000
    assert options["delay"]["delay"] == pytest.approx(expected["delay"])
    assert options["delay"]["jitter"] == pytest.approx(expected["jitter"])
    if expected["loss"] is None:
        assert "loss-random" not in options
    else:
        assert options["loss-random"]["loss"] == pytest.approx(expected["loss"])
    if expected["rate"] is None:
        assert "rate" not in options or not options["rate"]["rate"]
    else:
        assert options["rate"]["rate"] == expected["rate"]


def test_kernel_replace_keeps_the_old_rate(kernel):
    iface = kernel.wan_a
    kernel.ns("tc", "qdisc", "replace", "dev", iface, "root", "netem", "delay", "150ms", "40ms", "distribution", "normal", "loss", "5%", "rate", "512kbit")
    kernel.ns("tc", "qdisc", "replace", "dev", iface, "root", "netem", "delay", "10ms", "2ms")
    options = kernel.root(iface)["options"]
    assert options["rate"]["rate"] == 64000
    assert "loss-random" not in options


@pytest.mark.parametrize("before,after", [("poor", "good"), ("poor", "rural"), ("rural", "good")])
def test_kernel_profile_change_leaves_nothing_behind(kernel, before, after):
    assert kernel.script("wan-profile.sh", before).returncode == 0
    old = {iface: kernel.root(iface)["handle"] for iface in (kernel.wan_a, kernel.wan_b)}
    result = kernel.script("wan-profile.sh", after)
    assert result.returncode == 0, result.stderr
    for iface in (kernel.wan_a, kernel.wan_b):
        root = kernel.root(iface)
        assert_profile(root, after)
        assert root["handle"] != old[iface]
    status = json.loads(kernel.script("wan-profile.sh", "--status").stdout)
    for iface in (kernel.wan_a, kernel.wan_b):
        assert status[iface]["record"].split()[1] == after
        assert status[iface]["record"].split()[0] == status[iface]["qdisc"][0]["handle"]


@pytest.mark.parametrize("mode", ["link", "loss"])
def test_kernel_outage_restores_the_profile(kernel, mode):
    assert kernel.script("wan-profile.sh", "poor").returncode == 0
    assert kernel.script("wan-profile.sh", "good").returncode == 0
    result = kernel.script("outage.sh", "1", mode)
    assert result.returncode == 0, result.stderr
    assert_profile(kernel.root(kernel.wan_b), "good")
    assert_profile(kernel.root(kernel.wan_a), "good")


def test_kernel_clear_removes_netem(kernel):
    assert kernel.script("wan-profile.sh", "rural").returncode == 0
    assert kernel.script("wan-profile.sh", "clear").returncode == 0
    for iface in (kernel.wan_a, kernel.wan_b):
        assert kernel.root(iface)["kind"] != "netem"


LIVE = json.loads((Path(__file__).parent / "fixtures" / "iproute2-6.1-netem.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("profile", ["good", "rural", "poor"])
def test_kernel_json_equals_the_live_iproute2_fixture(kernel, profile):
    assert kernel.script("wan-profile.sh", profile).returncode == 0
    for iface in (kernel.wan_a, kernel.wan_b):
        root = kernel.root(iface)
        options = {key: value for key, value in root["options"].items() if key != "seed"}
        assert options == LIVE[profile][0]["options"], (iface, root)
