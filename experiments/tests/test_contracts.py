from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import REPO, Rig, one_run_matrix

from agri_exp import prom
from agri_exp.capture import topics_for
from agri_exp.orchestrator import OUTAGE_ACTIVE, OUTAGE_NOT_RESTORED, RESTORED_SIGNAL_CODES


def find_bash() -> str | None:
    if os.name == "nt":
        candidate = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
        if candidate.exists():
            return str(candidate)
        return None
    return shutil.which("bash")


BASH = find_bash()


@pytest.mark.skipif(BASH is None, reason="bash is not available, the real switch-placement.sh could not be called")
@pytest.mark.parametrize("arch", ["edge", "fog", "cloud"])
def test_real_switch_placement_accepts_every_generated_call(tmp_path, arch):
    rig = Rig(tmp_path)
    rig.run_single(one_run_matrix(arch=[arch], outage_s=[30], store_forward=[False]))
    calls = [command for command in rig.testbed.log if "switch-placement.sh" in command.argv]
    assert len(calls) == 8
    compose_dir = REPO / "infra" / "compose"
    for command in calls:
        arguments = [BASH, "switch-placement.sh", *command.argv[2:], "--dry-run"]
        done = subprocess.run(arguments, cwd=compose_dir, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        assert f"-> PLACEMENT={arch}" in done.stdout


def test_real_router_scripts_use_the_exit_codes_and_stdout_this_package_reads():
    outage = (REPO / "router" / "outage.sh").read_text(encoding="utf-8")
    common = (REPO / "router" / "lib" / "common.sh").read_text(encoding="utf-8")
    assert "wan_state=%s ts=%s" in outage
    assert f"EXIT_RESTORE_FAILED={OUTAGE_NOT_RESTORED}" in outage
    assert f"EXIT_OUTAGE_ACTIVE={OUTAGE_ACTIVE}" in common
    for code in RESTORED_SIGNAL_CODES:
        assert f"on_signal {code}" in outage
    assert "agri_wan_tx_bytes_total" in (REPO / "router" / "traffic-counters.sh").read_text(encoding="utf-8")


def test_real_profiles_exist_for_every_matrix_profile():
    profiles = (REPO / "router" / "profiles.conf").read_text(encoding="utf-8").split()
    for name in ("good", "rural", "poor"):
        assert name in profiles
    assert "[[ $p == clear" in (REPO / "router" / "lib" / "common.sh").read_text(encoding="utf-8")


def test_capture_topics_are_all_readable_by_the_monitor_role():
    for tier in ("fog", "cloud"):
        acl = (REPO / "broker" / "roles" / tier / "monitor.acl").read_text(encoding="utf-8")
        for topic in topics_for(True):
            assert f"topic read {topic}" in acl


def test_metric_names_exist_in_the_services():
    sources = ""
    for path in ("decision/decision/metrics.py", "gateway/gateway/metrics.py", "gateway/gateway/sync.py", "sfqueue/sfqueue/metrics.py", "vsensors/vsensors/metrics.py"):
        sources += (REPO / "services" / path).read_text(encoding="utf-8")
    sync_queue = 'metric_prefix="sync"' in (REPO / "services" / "gateway" / "gateway" / "sync.py").read_text(encoding="utf-8")
    for metric in (*prom.SERVICE_METRICS, "gw_info", "decision_info", "sf_store_enabled", "sync_info"):
        base = metric
        for suffix in ("_total", "_sum", "_count"):
            base = base.removesuffix(suffix)
        queue_name = sync_queue and base.startswith("sync_") and f'"sf_{base.removeprefix("sync_")}"' in sources
        assert f'"{base}"' in sources or queue_name, metric


def test_prometheus_jobs_match_the_monitor_configuration():
    config = (REPO / "monitor" / "prometheus" / "prometheus.yml").read_text(encoding="utf-8")
    for job in ("cadvisor", "node", "decision", "gateway", "vsensors"):
        assert f"job_name: {job}" in config
    assert "container_cpu_usage_seconds_total|container_memory_working_set_bytes" in config


def test_compose_project_names_match_the_container_pattern():
    for role in ("edge", "fog", "cloud"):
        text = (REPO / "infra" / "compose" / role / "docker-compose.yml").read_text(encoding="utf-8")
        assert f"name: agri-{role}\n" in text
        assert prom.split_container(f"agri-{role}-decision-1") == "decision"


def test_infrastructure_lists_match_the_stacks():
    import yaml

    from agri_exp.orchestrator import INFRA_BY_ROLE, INFRA_HEALTHCHECKED, INFRA_SERVICES

    for role, expected in INFRA_BY_ROLE.items():
        stack = yaml.safe_load((REPO / "infra" / "compose" / role / "docker-compose.yml").read_text(encoding="utf-8"))
        assert set(expected) == INFRA_SERVICES & set(stack["services"]), role
        for service in expected:
            check = stack["services"][service].get("healthcheck") or {}
            enabled = bool(check) and not check.get("disable")
            assert enabled == (service in INFRA_HEALTHCHECKED), (role, service)
