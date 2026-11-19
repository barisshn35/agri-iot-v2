from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import paho.mqtt.client as mqtt

NETWORK = "decision-memory"
BROKER = "decision-memory-broker"
DECISION = "decision-memory-decision"
IMAGE_BROKER = "eclipse-mosquitto:2.0.20"
METRICS_URL = "http://127.0.0.1:19108/metrics"
SAMPLE_S = 1.0
RSS_SAMPLE_S = 10.0
SETTLE_S = 120.0

RSS_SCRIPT = (
    "import json, os\n"
    "rows = []\n"
    "for pid in sorted(int(p) for p in os.listdir('/proc') if p.isdigit()):\n"
    "    try:\n"
    "        status = open(f'/proc/{pid}/status').read()\n"
    "        cmd = open(f'/proc/{pid}/cmdline', 'rb').read().replace(b'\\0', b' ').decode().strip()\n"
    "    except OSError:\n"
    "        continue\n"
    "    values = dict(line.split(':', 1) for line in status.splitlines() if ':' in line)\n"
    "    if 'VmRSS' not in values:\n"
    "        continue\n"
    "    rows.append({'pid': pid, 'ppid': int(values['PPid']), 'cmd': cmd, 'rss_kb': int(values['VmRSS'].split()[0]), 'hwm_kb': int(values['VmHWM'].split()[0])})\n"
    "print(json.dumps(rows))\n"
)


def docker(*args: str, check: bool = True) -> str:
    result = subprocess.run(["docker", *args], capture_output=True, text=True)
    if check and result.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def cleanup() -> None:
    for name in (DECISION, BROKER):
        docker("rm", "-f", name, check=False)
    docker("network", "rm", NETWORK, check=False)


def read_file(path: Path) -> str | None:
    try:
        return path.read_text()
    except OSError:
        result = subprocess.run(["sudo", "-n", "cat", str(path)], capture_output=True, text=True)
        return result.stdout if result.returncode == 0 else None


def metrics() -> dict[str, float]:
    try:
        text = urllib.request.urlopen(METRICS_URL, timeout=3).read().decode()
    except OSError:
        return {}
    values: dict[str, float] = {}
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        key, _, value = line.rpartition(" ")
        try:
            values[key] = float(value)
        except ValueError:
            continue
    return values


def metric(values: dict[str, float], name: str, labels: str = "") -> float:
    if labels:
        return values.get(f"{name}{{{labels}}}", 0.0)
    return values.get(name, 0.0)


class Sampler:
    def __init__(self, cgroup: Path):
        self.cgroup = cgroup
        self.current_max = 0
        self.current_last = 0
        self.peak = 0
        self.oom_kill = 0
        self.oom = 0
        self.processes: dict[int, dict] = {}
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self) -> None:
        next_rss = 0.0
        while not self.stopped.is_set():
            self.sample_cgroup()
            if time.monotonic() >= next_rss:
                self.sample_rss()
                next_rss = time.monotonic() + RSS_SAMPLE_S
            self.stopped.wait(SAMPLE_S)

    def sample_cgroup(self) -> None:
        current = read_file(self.cgroup / "memory.current")
        if current:
            self.current_last = int(current)
            self.current_max = max(self.current_max, self.current_last)
        peak = read_file(self.cgroup / "memory.peak")
        if peak:
            self.peak = max(self.peak, int(peak))
        events = read_file(self.cgroup / "memory.events")
        if events:
            counts = dict(line.split() for line in events.splitlines() if line.strip())
            self.oom_kill = max(self.oom_kill, int(counts.get("oom_kill", 0)))
            self.oom = max(self.oom, int(counts.get("oom", 0)))

    def sample_rss(self) -> None:
        result = subprocess.run(["docker", "exec", DECISION, "python", "-c", RSS_SCRIPT], capture_output=True, text=True)
        if result.returncode != 0:
            return
        for row in json.loads(result.stdout or "[]"):
            if "python" not in row["cmd"]:
                continue
            known = self.processes.get(row["pid"], {})
            row["hwm_kb"] = max(row["hwm_kb"], known.get("hwm_kb", 0))
            row["rss_max_kb"] = max(row["rss_kb"], known.get("rss_max_kb", 0))
            self.processes[row["pid"]] = row


def reading(device: str, seq: int, rng: random.Random, soil: dict[str, float]) -> bytes:
    soil[device] += rng.gauss(0, 0.3)
    message = {
        "device_id": device,
        "arch": "edge",
        "ts": round(time.time(), 3),
        "soil_moisture": round(soil[device], 2),
        "temp_c": round(20 + rng.gauss(0, 0.5), 2),
        "humidity": round(60 + rng.gauss(0, 1), 2),
        "source": "virtual",
        "msg_id": f"memory-ci.{device}.{seq}",
    }
    return json.dumps(message, separators=(",", ":")).encode()


def start(args: argparse.Namespace, workdir: Path) -> Path:
    config = workdir / "mosquitto.conf"
    config.write_text("listener 1883\nallow_anonymous true\npersistence false\n")
    docker("network", "create", NETWORK)
    docker("run", "-d", "--name", BROKER, "--network", NETWORK, "-p", "127.0.0.1:11883:1883", "-v", f"{config}:/mosquitto/config/mosquitto.conf:ro", IMAGE_BROKER)
    container = docker(
        "run", "-d", "--name", DECISION, "--network", NETWORK,
        "--cpus", args.cpus, "--memory", args.memory, "--memory-swap", args.memory,
        "-p", "127.0.0.1:19108:9108",
        "-e", "PLACEMENT=edge", "-e", "EDGE_ID=edge1", "-e", f"MQTT_HOST={BROKER}", "-e", "MQTT_PORT=1883",
        "-e", f"ANOMALY_MODE={args.mode}", "-e", f"EXPERIMENT_DEVICES={args.devices}", "-e", "LOG_LEVEL=info",
        args.image,
    )
    cgroup = Path(f"/sys/fs/cgroup/system.slice/docker-{container}.scope")
    if not cgroup.exists():
        found = list(Path("/sys/fs/cgroup").glob(f"**/*{container}*"))
        cgroup = found[0] if found else cgroup
    return cgroup


def wait_ready(timeout_s: float = 120.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        values = metrics()
        if any(key.startswith("decision_info") for key in values) and metric(values, "sf_link_up") == 1:
            return
        time.sleep(1)
    logs = subprocess.run(["docker", "logs", DECISION], capture_output=True, text=True)
    raise RuntimeError("decision service did not become ready: " + (logs.stdout + logs.stderr)[-2000:])


def publish(args: argparse.Namespace) -> int:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="memory-ci-load")
    client.connect("127.0.0.1", 11883)
    client.loop_start()
    rng = random.Random(1)
    devices = [f"vs-edge1-{number:04d}" for number in range(args.devices)]
    soil = {device: 38.0 for device in devices}
    total = args.devices * args.readings
    started = time.monotonic()
    for index in range(total):
        device = devices[index % args.devices]
        client.publish(f"agri/sensors/{device}", reading(device, index // args.devices, rng, soil), qos=1)
        delay = started + (index + 1) / args.rate - time.monotonic()
        if delay > 0:
            time.sleep(delay)
    client.loop_stop()
    client.disconnect()
    return total


def settle(total: int) -> dict[str, float]:
    deadline = time.monotonic() + SETTLE_S
    values: dict[str, float] = {}
    while time.monotonic() < deadline:
        values = metrics() or values
        handled = (
            metric(values, "decision_inference_seconds_count")
            + metric(values, "decision_messages_total", 'kind="anomaly",result="no_model"')
            + metric(values, "decision_anomaly_dropped_total")
        )
        if handled >= total or not values:
            break
        time.sleep(1)
    return values


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", required=True, choices=("thread", "process"))
    parser.add_argument("--memory", required=True)
    parser.add_argument("--cpus", default="0.25")
    parser.add_argument("--image", default="agri-iot/decision:ci")
    parser.add_argument("--devices", type=int, default=50)
    parser.add_argument("--rate", type=float, default=10.0)
    parser.add_argument("--readings", type=int, default=130)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    cleanup()
    workdir = Path(tempfile.mkdtemp())
    result: dict = {"mode": args.mode, "memory": args.memory, "cpus": args.cpus, "devices": args.devices, "rate": args.rate, "readings_per_device": args.readings}
    try:
        cgroup = start(args, workdir)
        result["cgroup"] = str(cgroup)
        wait_ready()
        sampler = Sampler(cgroup)
        sampler.thread.start()
        started = time.monotonic()
        total = publish(args)
        values = settle(total)
        sampler.stopped.set()
        sampler.thread.join()
        sampler.sample_cgroup()
        result["elapsed_s"] = round(time.monotonic() - started, 1)
        result["published"] = total
        result["scored"] = metric(values, "decision_inference_seconds_count")
        result["no_model"] = metric(values, "decision_messages_total", 'kind="anomaly",result="no_model"')
        result["dropped"] = metric(values, "decision_anomaly_dropped_total")
        result["trainings"] = metric(values, "decision_training_seconds_count")
        result["accepted"] = metric(values, "decision_messages_total", 'kind="sensor",result="ok"')
        result["mode_metric"] = metric(values, "decision_anomaly_mode", 'mode="process"')
        result["memory_peak_mb"] = round(sampler.peak / 2**20, 1)
        result["memory_current_max_mb"] = round(sampler.current_max / 2**20, 1)
        result["memory_current_end_mb"] = round(sampler.current_last / 2**20, 1)
        result["oom_events"] = sampler.oom
        result["oom_kill"] = sampler.oom_kill
        processes = sorted(sampler.processes.values(), key=lambda row: row["pid"])
        main_process = next((row for row in processes if "-m decision" in row["cmd"]), None)
        children = [row for row in processes if main_process and row["ppid"] == main_process["pid"]]
        result["main_rss_peak_mb"] = round(main_process["hwm_kb"] / 1024, 1) if main_process else None
        result["child_rss_peak_mb"] = round(max(row["hwm_kb"] for row in children) / 1024, 1) if children else None
        result["processes"] = processes
    except Exception as exc:
        result["error"] = str(exc)
    finally:
        state = docker("inspect", "-f", "{{json .State}}", DECISION, check=False)
        result["state"] = json.loads(state) if state.startswith("{") else None
        result["oom_killed"] = bool(result["state"] and result["state"].get("OOMKilled"))
        result["running_at_end"] = bool(result["state"] and result["state"].get("Running"))
        logs = subprocess.run(["docker", "logs", "--tail", "40", DECISION], capture_output=True, text=True)
        result["log_tail"] = (logs.stdout + logs.stderr)[-4000:]
        cleanup()
    Path(args.output).write_text(json.dumps(result, indent=2))
    print(json.dumps({key: value for key, value in result.items() if key not in ("processes", "state", "log_tail")}, indent=2))
    return 0 if "error" not in result else 1


if __name__ == "__main__":
    sys.exit(main())
