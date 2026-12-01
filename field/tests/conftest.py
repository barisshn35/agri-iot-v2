from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

FIELD = Path(__file__).resolve().parent.parent
REPO = FIELD.parent

LOGGER = '#!/usr/bin/env bash\nprintf \'%s\\n\' "$(basename "$0") $*" >> "$FAKE_DIR/events.log"\n'

FAKE_NFT = LOGGER + r"""
if [[ ${1:-} == -f ]]; then
  cat >> "$FAKE_DIR/nft-rules.txt"
  [[ -z ${FAKE_NFT_FAIL:-} ]] || exit 1
  grep -o 'table inet [a-z_]*' "$FAKE_DIR/nft-rules.txt" | tail -n 1 | awk '{print $3}' >> "$FAKE_DIR/nft-tables.txt"
  exit 0
fi
case "${1:-} ${2:-}" in
  "list table")
    grep -qx "$4" "$FAKE_DIR/nft-tables.txt" 2>/dev/null ;;
  "delete table")
    [[ -z ${FAKE_NFT_DELETE_FAIL:-} ]] || exit 1
    grep -vx "$4" "$FAKE_DIR/nft-tables.txt" > "$FAKE_DIR/nft-tables.new" || true
    mv "$FAKE_DIR/nft-tables.new" "$FAKE_DIR/nft-tables.txt" ;;
  "list counter")
    name=$5
    value=$(sed -n "s/^$name=//p" "$FAKE_DIR/counters.txt" 2>/dev/null)
    printf 'table inet agri_wan_counter {\n\tcounter %s {\n\t\tpackets %s\n\t}\n}\n' "$name" "${value:-0 bytes 0}" ;;
esac
"""

FAKE_DOCKER = LOGGER + r"""
if [[ " $* " == *" exec "* ]]; then
  cat "$FAKE_DIR/metrics.txt" 2>/dev/null || exit 1
  exit 0
fi
[[ -z ${FAKE_DOCKER_FAIL:-} ]] || exit 1
"""

FAKE_PUB = LOGGER + r"""
if [[ -n ${XDG_CONFIG_HOME:-} && -f $XDG_CONFIG_HOME/mosquitto_pub ]]; then
  cat "$XDG_CONFIG_HOME/mosquitto_pub" >> "$FAKE_DIR/pub-config.txt"
fi
[[ -z ${FAKE_PUB_FAIL:-} ]] || exit 1
"""


def find_bash():
    if os.name != "nt":
        return shutil.which("bash")
    candidates = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe", shutil.which("bash")]
    for candidate in candidates:
        if candidate and os.path.exists(candidate) and "system32" not in str(candidate).lower():
            return str(candidate)
    return None


BASH = find_bash()
needs_bash = pytest.mark.skipif(not BASH, reason="bash not available")


def posix(path) -> str:
    return re.sub(r"^([A-Za-z]):", lambda match: "/" + match.group(1).lower(), str(path).replace("\\", "/"))


@dataclass
class Result:
    rc: int
    out: str
    err: str


class Lab:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.data = tmp / "data"
        self.hub_env = tmp / "hub.env"
        self.hub_env.write_text("UPSTREAM_MQTT_HOST=203.0.113.10\nUPSTREAM_MQTT_PORT=8883\nFIELD_STATUS_MQTT_PASSWORD=do-not-show-this\nFIELD_SSID=test field ssid\n", encoding="utf-8", newline="\n")
        self.tool("id", "#!/usr/bin/env bash\necho 0\n")
        self.tool("nft", FAKE_NFT)
        self.tool("docker", FAKE_DOCKER)
        self.tool("mosquitto_pub", FAKE_PUB)
        self.tool("sleep", LOGGER)
        for name in ("ufw", "systemctl", "apt-get", "dpkg", "nmcli", "hostname"):
            self.tool(name, LOGGER)

    def tool(self, name: str, text: str) -> None:
        path = self.bin / name
        path.write_text(text, encoding="utf-8", newline="\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def environment(self, extra: dict | None = None) -> dict:
        env = {
            **os.environ,
            "FAKE_DIR": posix(self.tmp),
            "FAKE_BIN": posix(self.bin),
            "PYTHON": sys.executable,
            "HUB_ENV_FILE": posix(self.hub_env),
            "FIELD_DATA_DIR": posix(self.data),
            "FAULT_LOG": posix(self.tmp / "fault.log"),
            "FAULT_STATE_DIR": posix(self.tmp / "run"),
            "UFW_AFTER_RULES": posix(self.tmp / "after.rules"),
            "FIELD_ROOT": posix(self.tmp / "root"),
            "AGRI_VM": "hub",
        }
        env.pop("PYTHONPATH", None)
        env.update(extra or {})
        return env

    def shell(self, script: str, env: dict | None = None, timeout: float = 90) -> Result:
        done = subprocess.run(
            [BASH, "-c", 'export PATH="$FAKE_BIN:$PATH"; ' + script],
            capture_output=True, text=True, env=self.environment(env), timeout=timeout, stdin=subprocess.DEVNULL,
        )
        return Result(done.returncode, done.stdout, done.stderr)

    def run(self, name: str, *args: str, env: dict | None = None) -> Result:
        quoted = " ".join("'" + arg + "'" for arg in args)
        return self.shell(f"bash '{posix(FIELD / name)}' {quoted}", env)

    def events(self) -> list[str]:
        path = self.tmp / "events.log"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def rules(self) -> str:
        path = self.tmp / "nft-rules.txt"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def tables(self) -> list[str]:
        path = self.tmp / "nft-tables.txt"
        return [line for line in path.read_text(encoding="utf-8").splitlines() if line] if path.exists() else []

    def set_counters(self, **values) -> None:
        text = "".join(f"{name}={packets} bytes {size}\n" for name, (packets, size) in values.items())
        (self.tmp / "counters.txt").write_text(text, encoding="utf-8", newline="\n")

    def set_metrics(self, text: str) -> None:
        (self.tmp / "metrics.txt").write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def lab(tmp_path) -> Lab:
    return Lab(tmp_path)


def index_of(events: list[str], fragment: str) -> int:
    for number, event in enumerate(events):
        if fragment in event:
            return number
    raise AssertionError(f"{fragment} not in {events}")
