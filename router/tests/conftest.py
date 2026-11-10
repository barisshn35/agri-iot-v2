from __future__ import annotations

import os
import shlex
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

ROUTER = Path(__file__).resolve().parent.parent
REPO = ROUTER.parent

FAKE_LOG = r"""#!/usr/bin/env bash
printf '%s\n' "$(basename "$0") $*" >> "$FAKE_DIR/events.log"
"""

FAKE_ID = """#!/usr/bin/env bash
echo 0
"""

FAKE_TC = r"""#!/usr/bin/env bash
printf 'tc %s\n' "$*" >> "$FAKE_DIR/events.log"
[[ -z ${FAKE_TC_FAIL:-} ]] || exit 1
[[ $1 == qdisc ]] || { echo "unsupported" >&2; exit 1; }
action=$2
[[ $3 == dev ]] || { echo "expected dev" >&2; exit 1; }
iface=$4
state=$FAKE_DIR/qdisc.$iface
case $action in
  show)
    if [[ -f $state ]]; then cat "$state"; else echo "qdisc fq_codel 0: root"; fi
    exit 0 ;;
  del)
    [[ -f $state ]] || { echo "Error: Cannot delete qdisc with handle of zero." >&2; exit 2; }
    rm -f "$state"
    exit 0 ;;
  replace) ;;
  *) echo "unsupported action" >&2; exit 1 ;;
esac
[[ $5 == root && $6 == netem ]] || { echo "only root netem" >&2; exit 1; }
shift 6
args="$*"
time_re='^[0-9]+(\.[0-9]+)?(us|ms|s)$'
seen_delay=0
seen_jitter=0
while (( $# > 0 )); do
  case $1 in
    delay)
      (( $# >= 2 )) && [[ $2 =~ $time_re ]] || { echo "bad delay" >&2; exit 1; }
      seen_delay=1
      shift 2
      if (( $# > 0 )) && [[ $1 =~ $time_re ]]; then seen_jitter=1; shift; fi ;;
    distribution)
      (( seen_delay == 1 && seen_jitter == 1 )) || { echo "distribution needs delay and jitter" >&2; exit 1; }
      [[ ${2:-} =~ ^(uniform|normal|pareto|paretonormal)$ ]] || { echo "bad distribution" >&2; exit 1; }
      shift 2 ;;
    loss)
      [[ ${2:-} =~ ^[0-9]+(\.[0-9]+)?%$ ]] || { echo "bad loss" >&2; exit 1; }
      shift 2 ;;
    rate)
      [[ ${2:-} =~ ^[0-9]+(\.[0-9]+)?(bit|kbit|mbit|gbit)$ ]] || { echo "bad rate" >&2; exit 1; }
      shift 2 ;;
    *) echo "What is \"$1\"?" >&2; exit 1 ;;
  esac
done
printf 'qdisc netem 8001: root %s\n' "$args" > "$state"
"""

FAKE_IP = r"""#!/usr/bin/env bash
if [[ ${1:-} == -o && ${2:-} == -4 && ${3:-} == addr ]]; then
  printf '1: lo    inet 127.0.0.1/8 scope host lo\n'
  printf '2: %s    inet 10.20.0.13/24 brd 10.20.0.255 scope global %s\n' "$FAKE_MGMT_IF" "$FAKE_MGMT_IF"
  printf '3: %s    inet 10.10.2.254/24 brd 10.10.2.255 scope global %s\n' "$FAKE_WAN_A_IF" "$FAKE_WAN_A_IF"
  printf '4: %s    inet 10.10.3.254/24 brd 10.10.3.255 scope global %s\n' "$FAKE_WAN_B_IF" "$FAKE_WAN_B_IF"
  exit 0
fi
printf 'ip %s\n' "$*" >> "$FAKE_DIR/events.log"
[[ $1 == link && $2 == set && $3 == dev ]] || { echo "unsupported" >&2; exit 1; }
if [[ $5 == up ]]; then
  if [[ -n ${FAKE_IP_UP_SLEEP:-} ]]; then sleep "$FAKE_IP_UP_SLEEP"; fi
  if [[ -n ${FAKE_IP_UP_FAIL_TIMES:-} ]]; then
    count=0
    [[ ! -f $FAKE_DIR/up_failures ]] || count=$(cat "$FAKE_DIR/up_failures")
    if (( count < FAKE_IP_UP_FAIL_TIMES )); then
      echo $((count + 1)) > "$FAKE_DIR/up_failures"
      exit 1
    fi
  fi
  if [[ -n ${FAKE_IP_UP_WIPES_QDISC:-} ]]; then rm -f "$FAKE_DIR/qdisc.$4"; fi
fi
if [[ $5 == down && -n ${FAKE_IP_DOWN_FAIL:-} ]]; then exit 1; fi
printf '%s %s\n' "$5" "$(date +%s.%3N)" > "$FAKE_DIR/link.$4"
"""

FAKE_MOSQUITTO_PUB = r"""#!/usr/bin/env bash
printf 'mosquitto_pub %s\n' "$*" >> "$FAKE_DIR/events.log"
printf '%s\n' "$*" >> "$FAKE_DIR/publish.log"
if [[ -n ${XDG_CONFIG_HOME:-} && -f $XDG_CONFIG_HOME/mosquitto_pub ]]; then
  cat "$XDG_CONFIG_HOME/mosquitto_pub" >> "$FAKE_DIR/mosquitto_config.log"
fi
case ${FAKE_MQTT_MODE:-ok} in
  ok) exit 0 ;;
  refused) echo "Error: Connection refused" >&2; exit 1 ;;
  missing) exit 127 ;;
  hang) exec sleep 1000 ;;
esac
"""

FAKE_NFT = r"""#!/usr/bin/env bash
if [[ $1 == -f ]]; then
  rules=$(cat)
  printf 'nft -f -\n' >> "$FAKE_DIR/events.log"
  if grep -Eq '^[[:space:]]*chain[[:space:]]+("fwd"|fwd)[[:space:]]*\{' <<<"$rules"; then
    echo "/dev/stdin:4:8-10: Error: syntax error, unexpected fwd, expecting string or last" >&2
    exit 1
  fi
  printf '%s\n' "$rules" >> "$FAKE_DIR/nft_applied.txt"
  exit 0
fi
printf 'nft %s\n' "$*" >> "$FAKE_DIR/events.log"
[[ -z ${FAKE_NFT_FAIL:-} ]] || { echo "Error: No such file or directory" >&2; exit 1; }
cat <<'TEXT'
table inet agri_acct {
	counter rx_wan_a {
		packets 10 bytes 1000
	}
	counter tx_wan_a {
		packets 20 bytes 2000
	}
	counter rx_wan_b {
		packets 30 bytes 3000
	}
	counter tx_wan_b {
		packets 40 bytes 4000
	}
	chain pre {
		type filter hook prerouting priority -150; policy accept;
		iifname "ens999" counter name "rx_wan_a"
	}
}
TEXT
"""

FAKE_IPTABLES = r"""#!/usr/bin/env bash
printf 'iptables %s\n' "$*" >> "$FAKE_DIR/events.log"
[[ $1 == -C ]] && exit 1
exit 0
"""

FAKE_PING = r"""#!/usr/bin/env bash
printf 'ping %s\n' "$*" >> "$FAKE_DIR/events.log"
profile=$(cat "$FAKE_DIR/remote_profile")
sent=1000
case $profile in
  clear) avg=0.400; mdev=0.100; sent=100; received=100 ;;
  good) avg=20.400; mdev=1.700; received=1000 ;;
  rural) avg=121.000; mdev=21.000; received=980 ;;
  poor) avg=302.000; mdev=56.000; received=902 ;;
esac
if [[ -n ${FAKE_PING_AVG:-} ]]; then avg=$FAKE_PING_AVG; fi
if [[ -n ${FAKE_PING_RECEIVED:-} ]]; then received=$FAKE_PING_RECEIVED; fi
printf '%s packets transmitted, %s received, x%% packet loss, time 199805ms\n' "$sent" "$received"
printf 'rtt min/avg/max/mdev = 0.100/%s/900.000/%s ms\n' "$avg" "$mdev"
[[ $received == "$sent" ]]
"""

FAKE_IPERF3 = r"""#!/usr/bin/env bash
printf 'iperf3 %s\n' "$*" >> "$FAKE_DIR/events.log"
profile=$(cat "$FAKE_DIR/remote_profile")
case $profile in
  good) lost=0.0; limit=94000000 ;;
  rural) lost=1.0; limit=1941747 ;;
  poor) lost=5.0; limit=497087 ;;
esac
offered=0
while (( $# > 0 )); do
  case $1 in
    -b) offered=$2; shift ;;
  esac
  shift
done
rx=$offered
(( rx <= limit )) || rx=$limit
if [[ -n ${FAKE_IPERF_RX:-} ]]; then rx=$FAKE_IPERF_RX; fi
printf '{"end": {"sum_received": {"bits_per_second": %s, "lost_percent": %s, "packets": 20000}}}\n' "$rx" "$lost"
"""

FAKE_SSH = r"""#!/usr/bin/env bash
printf 'ssh %s\n' "$*" >> "$FAKE_DIR/events.log"
[[ -z ${FAKE_SSH_FAIL:-} ]] || exit 255
for last; do :; done
printf '%s\n' "$last" > "$FAKE_DIR/remote_profile"
"""


def find_bash() -> str | None:
    configured = os.environ.get("ROUTER_TEST_BASH")
    if configured:
        return configured
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    candidates = []
    if git:
        root = Path(git).resolve().parent.parent
        candidates += [root / "bin" / "bash.exe", root / "usr" / "bin" / "bash.exe"]
    candidates.append(Path(r"C:\Program Files\Git\bin\bash.exe"))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


BASH = find_bash()


def posix(path: Path) -> str:
    text = path.as_posix()
    if len(text) > 1 and text[1] == ":":
        return "/" + text[0].lower() + text[2:]
    return text


@dataclass
class Result:
    rc: int
    out: str
    err: str

    @property
    def commands(self) -> list[list[str]]:
        commands, in_document = [], False
        for line in self.out.splitlines():
            if in_document:
                in_document = line != "END"
                continue
            if not line.strip():
                continue
            if "<<'END'" in line:
                in_document = True
                line = line.replace("<<'END'", "")
            commands.append(shlex.split(line))
        return commands

    def has(self, *argv: str) -> bool:
        return list(argv) in self.commands


class Lab:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.state = tmp / "state"
        self.textfile = tmp / "textfile"
        self.mqtt_env = tmp / "mqtt.env"
        self.install = tmp / "opt"
        self.systemd = tmp / "systemd"
        self.etc = tmp / "etc"
        self.wan_a = "enp7s0"
        self.wan_b = "enp9s0"
        self.env = {
            "FAKE_DIR": posix(tmp),
            "FAKE_BIN": posix(self.bin),
            "FAKE_WAN_A_IF": self.wan_a,
            "FAKE_WAN_B_IF": self.wan_b,
            "FAKE_MGMT_IF": "enp3s0",
        }
        for name, body in {
            "id": FAKE_ID, "tc": FAKE_TC, "ip": FAKE_IP, "mosquitto_pub": FAKE_MOSQUITTO_PUB, "nft": FAKE_NFT,
            "iptables": FAKE_IPTABLES, "ping": FAKE_PING, "iperf3": FAKE_IPERF3, "ssh": FAKE_SSH,
            "ethtool": FAKE_LOG, "modprobe": FAKE_LOG, "sysctl": FAKE_LOG, "systemctl": FAKE_LOG,
            "apt-get": FAKE_LOG,
        }.items():
            self.fake(name, body)
        self.fake("python3", f'#!/usr/bin/env bash\nexec "{posix(Path(sys.executable))}" "$@"\n')
        self.conf = tmp / "router.conf"
        self.conf_values = {
            "WAN_A_IF": "auto", "WAN_B_IF": "auto",
            "WAN_A_ADDR": "10.10.2.254", "WAN_B_ADDR": "10.10.3.254",
            "WAN_A_NET": "10.10.2.0/24", "WAN_B_NET": "10.10.3.0/24",
            "OFFLOAD_OFF": "1",
            "STATE_DIR": posix(self.state), "TEXTFILE_DIR": posix(self.textfile),
            "MQTT_ENV": posix(self.mqtt_env), "MQTT_PUBLISH_TIMEOUT_S": "1",
            "INSTALL_DIR": posix(self.install), "SYSTEMD_DIR": posix(self.systemd),
            "SYSCTL_FILE": posix(self.etc / "90-agri-router.conf"),
        }
        self.write_conf()
        self.set_mqtt("MQTT_HOST=10.20.0.11\nMQTT_PORT=8883\nMQTT_USER=router\nMQTT_PASSWORD=Sup3r-s3cret\n"
                      "MQTT_TLS=on\nMQTT_CA_FILE=/etc/agri-router/ca.crt\n")

    def fake(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(body, encoding="utf-8", newline="\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def write_conf(self) -> None:
        text = "".join(f"{k}={v}\n" for k, v in self.conf_values.items())
        self.conf.write_text(text, encoding="utf-8", newline="\n")

    def set_conf(self, **values: str) -> None:
        self.conf_values.update(values)
        self.write_conf()

    def set_mqtt(self, text: str) -> None:
        self.mqtt_env.write_text(text, encoding="utf-8", newline="\n")

    def environment(self, extra: dict | None = None) -> dict:
        env = dict(os.environ)
        env.pop("XDG_CONFIG_HOME", None)
        env.update(self.env)
        env["ROUTER_CONF"] = posix(self.conf)
        if extra:
            env.update(extra)
        return env

    def run(self, script: str, *args: str, env: dict | None = None, timeout: float = 60) -> Result:
        argv = [BASH, "-c", 'export PATH="$FAKE_BIN:$PATH"; exec bash "$0" "$@"', (ROUTER / script).as_posix(), *args]
        done = subprocess.run(argv, capture_output=True, text=True, env=self.environment(env), timeout=timeout,
                              stdin=subprocess.DEVNULL)
        return Result(done.returncode, done.stdout, done.stderr)

    def shell(self, script: str, env: dict | None = None, timeout: float = 60) -> Result:
        done = subprocess.run([BASH, "-c", 'export PATH="$FAKE_BIN:$PATH"; ' + script], capture_output=True, text=True, env=self.environment(env),
                              timeout=timeout, stdin=subprocess.DEVNULL)
        return Result(done.returncode, done.stdout, done.stderr)

    def events(self) -> list[str]:
        path = self.tmp / "events.log"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def qdisc(self, iface: str) -> str | None:
        path = self.tmp / f"qdisc.{iface}"
        return path.read_text(encoding="utf-8").strip() if path.exists() else None

    def link_state(self, iface: str) -> str | None:
        path = self.tmp / f"link.{iface}"
        return path.read_text(encoding="utf-8").split()[0] if path.exists() else None

    def link_time(self, iface: str) -> float:
        return float((self.tmp / f"link.{iface}").read_text(encoding="utf-8").split()[1])

    def marker(self) -> Path:
        return self.state / "outage"


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    if BASH is None:
        pytest.skip("bash not found, set ROUTER_TEST_BASH")
    return Lab(tmp_path)
