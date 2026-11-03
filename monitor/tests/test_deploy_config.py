import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from app.config import load_settings

MONITOR = Path(__file__).resolve().parents[1]
REPO = MONITOR.parent
PROM = yaml.safe_load((MONITOR / "prometheus" / "prometheus.yml").read_text(encoding="utf-8"))
COMPOSE = yaml.safe_load((MONITOR / "docker-compose.yml").read_text(encoding="utf-8"))
DOCKERFILE = (MONITOR / "Dockerfile").read_text(encoding="utf-8")
NGINX = (MONITOR / "nginx" / "nginx.conf").read_text(encoding="utf-8")
JOBS = {job["job_name"]: job for job in PROM["scrape_configs"]}
SERVICES = COMPOSE["services"]


def env_example() -> dict[str, str]:
    out = {}
    for line in (MONITOR / ".env.example").read_text(encoding="utf-8").splitlines():
        if line and "=" in line:
            key, value = line.split("=", 1)
            out[key] = value
    return out


def test_all_jobs_use_their_own_file_sd_file():
    assert set(JOBS) == {"node", "cadvisor", "mosquitto-exporter", "decision", "gateway", "vsensors", "nodewatch"}
    for name, job in JOBS.items():
        assert "static_configs" not in job
        assert job["file_sd_configs"][0]["files"] == [f"/etc/prometheus/targets/{name}.json"]


def test_scrape_intervals():
    assert JOBS["node"]["scrape_interval"] == "5s"
    assert JOBS["cadvisor"]["scrape_interval"] == "10s"


def test_cadvisor_keeps_only_cpu_and_memory():
    keep = JOBS["cadvisor"]["metric_relabel_configs"][0]
    assert keep["action"] == "keep"
    assert keep["regex"] == "container_cpu_usage_seconds_total|container_memory_working_set_bytes"


def test_targets_directory_is_mounted_read_only_as_a_directory():
    mounts = SERVICES["prometheus"]["volumes"]
    target = next(m for m in mounts if ":/etc/prometheus/targets" in m)
    assert target.endswith(":/etc/prometheus/targets:ro")


def test_prometheus_is_only_on_loopback_for_the_orchestrator():
    assert SERVICES["prometheus"]["ports"] == ["127.0.0.1:9090:9090"]
    assert SERVICES["nginx"]["ports"] == ["80:8080", "443:8443"]


@pytest.mark.parametrize("name", ["monitor", "prometheus", "nginx"])
def test_services_are_hardened(name):
    service = SERVICES[name]
    assert service["restart"] == "unless-stopped"
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert "healthcheck" in service
    assert service["logging"]["options"]["max-size"]
    assert "backend" in service["networks"]


def test_every_container_is_non_root():
    assert SERVICES["prometheus"]["user"] == "65534:65534"
    assert "unprivileged" in SERVICES["nginx"]["image"]
    assert "USER 10001:10001" in DOCKERFILE


def test_image_names_follow_the_names_table():
    assert re.fullmatch(r"agri-iot/monitor:\d+\.\d+\.\d+", SERVICES["monitor"]["image"])


def test_image_uses_the_shared_schemas():
    assert "COPY services/common/agri_common agri_common/" in DOCKERFILE
    assert SERVICES["monitor"]["build"] == {"context": "..", "dockerfile": "monitor/Dockerfile"}
    assert (MONITOR / "Dockerfile.dockerignore").is_file()
    assert "-r ../services/common/requirements.txt" in (MONITOR / "requirements.txt").read_text(encoding="utf-8")


def test_only_public_ca_goes_into_the_monitor_container():
    mounts = SERVICES["monitor"]["volumes"]
    assert "./certs/mqtt:/certs:ro" in mounts
    assert "./certs:/certs:ro" not in mounts


def test_experiment_folders_are_mounted_read_only():
    mounts = SERVICES["monitor"]["volumes"]
    for target in ("/experiments/state", "/experiments/data", "/analysis"):
        assert [m for m in mounts if m.endswith(f":{target}:ro")], target


def test_ca_file_is_inside_the_mount():
    assert env_example()["CLOUD_MQTT_CA_FILE"].startswith("/certs/")


def test_trusted_proxy_is_the_nginx_container():
    assert SERVICES["nginx"]["networks"]["backend"]["ipv4_address"] == "172.28.0.10"
    assert '"--forwarded-allow-ips", "172.28.0.10"' in DOCKERFILE
    assert SERVICES["monitor"]["networks"]["backend"]["ipv4_address"] + ":8080" in NGINX


def test_nginx_terminates_tls_and_limits_login():
    assert "listen 8443 ssl" in NGINX
    assert "ssl_protocols       TLSv1.2 TLSv1.3" in NGINX
    assert "Strict-Transport-Security" in NGINX
    assert "limit_req zone=login" in NGINX
    assert "return 301 https://" in NGINX
    params = (MONITOR / "nginx" / "proxy_params").read_text(encoding="utf-8")
    assert "proxy_set_header X-Forwarded-For   $remote_addr;" in params


def test_env_example_holds_no_secrets_and_loads_once_filled(tmp_path):
    env = env_example()
    for key in ("SESSION_SECRET", "FOG_MQTT_PASSWORD", "CLOUD_MQTT_PASSWORD"):
        assert env[key] == "", key
    (tmp_path / "ca.crt").write_text("placeholder", encoding="utf-8")
    filled = {**env, "SESSION_SECRET": "x" * 40, "FOG_MQTT_PASSWORD": "a", "CLOUD_MQTT_PASSWORD": "b",
              "CLOUD_MQTT_CA_FILE": str(tmp_path / "ca.crt")}
    settings = load_settings(filled)
    assert settings.fog.host == "10.20.0.12" and settings.fog.port == 1884 and settings.fog.tls is False
    assert settings.cloud.host == "10.20.0.11" and settings.cloud.port == 8883 and settings.cloud.tls is True


def test_secrets_are_required(monkeypatch):
    from app.config import ConfigError
    with pytest.raises(ConfigError, match="SESSION_SECRET"):
        load_settings({})
    with pytest.raises(ConfigError, match="32"):
        load_settings({"SESSION_SECRET": "short"})


@pytest.mark.skipif(not shutil.which("git"), reason="git not found")
@pytest.mark.parametrize("path", ["monitor/.env", "monitor/certs/privkey.pem", "monitor/certs/mqtt/mqtt-ca.crt",
                                  "monitor/app/static/index.html", "monitor/monitor.db",
                                  "monitor/frontend/node_modules/x"])
def test_generated_and_secret_files_are_ignored(path):
    assert subprocess.run(["git", "check-ignore", "-q", path], cwd=REPO).returncode == 0


def _bash():
    if shutil.which("bash") is None:
        pytest.fail("bash is required for the gen-cert.sh tests; Git Bash on Windows")
    return "bash"


def _run(*args):
    return subprocess.run([_bash(), "gen-cert.sh", *args], cwd=MONITOR, capture_output=True, text=True)


def test_gen_cert_validates_arguments():
    assert _run().returncode == 2
    assert _run("bad name!").returncode == 2
    assert _run("monitor.example.org", "not-an-ip").returncode == 2
    assert _run("--bogus").returncode == 2


def test_gen_cert_dry_run_writes_nothing():
    before = (MONITOR / "certs").exists()
    result = _run("--dry-run", "monitor.example.org", "203.0.113.10")
    assert result.returncode == 0, result.stderr
    assert "subjectAltName=DNS:monitor.example.org,IP:203.0.113.10" in result.stdout
    assert (MONITOR / "certs").exists() == before


def test_lock_file_is_committed_ready():
    lock = (MONITOR / "frontend" / "package-lock.json").read_text(encoding="utf-8")
    for binary in ("@rolldown/binding-linux-x64-gnu", "@tailwindcss/oxide-linux-x64-gnu", "lightningcss-linux-x64-gnu",
                   "@rolldown/binding-linux-x64-musl"):
        assert f"node_modules/{binary}" in lock
    package = (MONITOR / "frontend" / "package.json").read_text(encoding="utf-8")
    assert '"lint"' in package and '"typecheck"' in package and '"recharts": "3.10.1"' in package
    assert not re.search(r'"[^"]+": "[\^~]', package), "dependencies must be pinned exactly"
