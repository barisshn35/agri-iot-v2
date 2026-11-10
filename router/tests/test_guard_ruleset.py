from __future__ import annotations

import os
import re
import shutil
import subprocess

import pytest

from conftest import BASH, ROUTER, Lab, posix

CHAIN_RE = re.compile(r"^\s*chain\s+(\S+)\s*\{", re.MULTILINE)


def ruleset(lab: Lab, router_dir=ROUTER, function: str = "guard_ruleset") -> str:
    script = (
        f'source "{posix(router_dir)}/lib/common.sh"; '
        'WAN_A_IF=enp7s0 WAN_B_IF=enp9s0 WAN_A_NET=10.10.2.0/24 WAN_B_NET=10.10.3.0/24; '
        f"{function}"
    )
    r = lab.shell(script)
    assert r.rc == 0, r.err
    return r.out


def copy_router(lab: Lab, chain: str):
    target = lab.tmp / "router-copy"
    shutil.copytree(ROUTER, target, ignore=shutil.ignore_patterns(".venv", "tests", "__pycache__", ".pytest_cache"))
    common = target / "lib" / "common.sh"
    text = common.read_text(encoding="utf-8")
    assert "\tchain guard_fwd {" in text
    common.write_text(text.replace("\tchain guard_fwd {", f"\tchain {chain} {{"), encoding="utf-8", newline="\n")
    return target


def run_boot(lab: Lab, router_dir):
    return lab.shell(f'exec bash "{posix(router_dir)}/boot.sh"')


def test_guard_chains_avoid_the_reserved_word():
    chains = CHAIN_RE.findall((ROUTER / "lib" / "common.sh").read_text(encoding="utf-8"))
    assert "guard_fwd" in chains
    assert not {"fwd", '"fwd"'} & set(chains)


def test_guard_ruleset_uses_guard_fwd(lab: Lab):
    rules = ruleset(lab)
    assert CHAIN_RE.findall(rules) == ["guard_fwd", "out"]
    assert "type filter hook forward priority 0; policy accept;" in rules


@pytest.mark.parametrize("chain", ["fwd", '"fwd"'])
def test_fake_nft_rejects_fwd_as_a_chain_name(lab: Lab, chain):
    r = lab.shell(f"printf 'table inet t {{\\n\\tchain {chain} {{\\n\\t}}\\n}}\\n' | nft -f -")
    assert r.rc == 1
    assert "unexpected fwd" in r.err


@pytest.mark.parametrize("chain", ["fwd", '"fwd"'])
def test_boot_fails_with_the_old_chain_name(lab: Lab, chain):
    r = run_boot(lab, copy_router(lab, chain))
    assert r.rc == 1
    assert "unexpected fwd" in r.err


def test_boot_succeeds_with_guard_fwd(lab: Lab):
    r = run_boot(lab, copy_router(lab, "guard_fwd"))
    assert r.rc == 0, r.err
    rules = (lab.tmp / "nft_applied.txt").read_text(encoding="utf-8")
    assert "chain guard_fwd {" in rules


def real_nft():
    if os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None
    return shutil.which("nft")


@pytest.mark.parametrize("function", ["guard_ruleset", "acct_ruleset"])
def test_real_nft_accepts_the_boot_rulesets(tmp_path, function):
    nft = real_nft()
    if nft is None or BASH is None:
        pytest.skip("needs the real nft binary and root")
    lab = Lab(tmp_path)
    rules = ruleset(lab, function=function)
    done = subprocess.run([nft, "-c", "-f", "-"], input=rules, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
