from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

TIME = re.compile(r"^(\d+(?:\.\d+)?)(us|ms|s)$")
LOSS = re.compile(r"^(\d+(?:\.\d+)?)%$")
RATE = re.compile(r"^(\d+(?:\.\d+)?)(bit|kbit|mbit|gbit)$")
DISTRIBUTIONS = ("uniform", "normal", "pareto", "paretonormal")
TIME_S = {"us": 1e-6, "ms": 1e-3, "s": 1.0}
RATE_BIT = {"bit": 1, "kbit": 1000, "mbit": 1000 ** 2, "gbit": 1000 ** 3}
FIELDS = ("delay", "jitter", "distribution", "loss", "rate")


def native(path: str) -> Path:
    match = re.match(r"^/([A-Za-z])/(.*)$", path)
    if os.name == "nt" and match:
        return Path(f"{match.group(1)}:/{match.group(2)}")
    return Path(path)


FAKE_DIR = native(os.environ["FAKE_DIR"])


def fail(message: str, code: int = 1) -> None:
    print(message, file=sys.stderr)
    sys.exit(code)


def state_path(iface: str) -> Path:
    return FAKE_DIR / f"netem.{iface}.json"


def load(iface: str) -> dict | None:
    path = state_path(iface)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def save(iface: str, state: dict) -> None:
    state_path(iface).write_text(json.dumps(state), encoding="utf-8")


def next_handle() -> str:
    counter = FAKE_DIR / "netem.handle"
    value = int(counter.read_text(encoding="utf-8")) + 1 if counter.exists() else 0x8001
    counter.write_text(str(value), encoding="utf-8")
    return f"{value:x}:"


def parse(args: list[str]) -> dict:
    given: dict = {}
    index = 0
    while index < len(args):
        word = args[index]
        value = args[index + 1] if index + 1 < len(args) else ""
        if word == "delay":
            if not TIME.match(value):
                fail("bad delay")
            given["delay"] = value
            index += 2
            if index < len(args) and TIME.match(args[index]):
                given["jitter"] = args[index]
                index += 1
        elif word == "distribution":
            if "jitter" not in given:
                fail("distribution needs delay and jitter")
            if value not in DISTRIBUTIONS:
                fail("bad distribution")
            given["distribution"] = value
            index += 2
        elif word == "loss":
            if not LOSS.match(value):
                fail("bad loss")
            given["loss"] = value
            index += 2
        elif word == "rate":
            if not RATE.match(value):
                fail("bad rate")
            given["rate"] = value
            index += 2
        elif word == "limit":
            if not value.isdigit():
                fail("bad limit")
            given["limit"] = int(value)
            index += 2
        else:
            fail(f'What is "{word}"?')
    return given


def fresh(given: dict) -> dict:
    return {**{field: given.get(field) for field in FIELDS}, "limit": given.get("limit", 1000)}


def changed(old: dict, given: dict) -> dict:
    state = fresh(given)
    if "rate" not in given:
        state["rate"] = old["rate"]
    if "distribution" not in given:
        state["distribution"] = old["distribution"]
    state["handle"] = old["handle"]
    return state


def seconds(token: str | None) -> float:
    if not token:
        return 0.0
    match = TIME.match(token)
    return float(match.group(1)) * TIME_S[match.group(2)]


def text(state: dict | None) -> str:
    if state is None:
        return "qdisc fq_codel 0: root refcnt 2 limit 10240p flows 1024"
    parts = [f"qdisc netem {state['handle']} root refcnt 2 limit {state['limit']}"]
    if state["delay"] or state["jitter"]:
        parts.append(f"delay {state['delay'] or '0us'}" + (f"  {state['jitter']}" if state["jitter"] else ""))
    if state["loss"]:
        parts.append(f"loss {state['loss']}")
    if state["rate"]:
        parts.append(f"rate {state['rate']}")
    return " ".join(parts)


def as_json(state: dict | None) -> list:
    if state is None:
        return [{"kind": "fq_codel", "handle": "0:", "root": True, "refcnt": 2, "options": {"limit": 10240, "flows": 1024}}]
    options: dict = {"limit": state["limit"]}
    if state["delay"] or state["jitter"]:
        options["delay"] = {"delay": seconds(state["delay"]), "jitter": seconds(state["jitter"]), "correlation": 0}
    if state["loss"]:
        options["loss-random"] = {"loss": float(LOSS.match(state["loss"]).group(1)) / 100, "correlation": 0}
    options["ecn"] = False
    options["gap"] = 0
    if state["rate"]:
        match = RATE.match(state["rate"])
        options["rate"] = {"rate": int(float(match.group(1)) * RATE_BIT[match.group(2)] / 8), "packetoverhead": 0, "cellsize": 0, "cell_overhead": 0}
    return [{"kind": "netem", "handle": state["handle"], "root": True, "refcnt": 2, "options": options}]


def main(argv: list[str]) -> None:
    with (FAKE_DIR / "events.log").open("a", encoding="utf-8", newline="\n") as log:
        log.write("tc " + " ".join(argv) + "\n")
    if os.environ.get("FAKE_TC_FAIL"):
        sys.exit(1)
    as_json_output = argv[:1] == ["-j"]
    if as_json_output:
        argv = argv[1:]
    if len(argv) < 4 or argv[0] != "qdisc" or argv[2] != "dev":
        fail("unsupported")
    action, iface, rest = argv[1], argv[3], argv[4:]
    state = load(iface)
    if action == "show":
        if as_json_output:
            print(json.dumps(as_json(state)))
        else:
            print(text(state))
        return
    if action == "del":
        if state is None:
            fail("Error: Cannot delete qdisc with handle of zero.", 2)
        state_path(iface).unlink()
        return
    if action not in ("add", "replace", "change") or rest[:2] != ["root", "netem"]:
        fail("only root netem add, replace or change")
    given = parse(rest[2:])
    if action == "add":
        if state is not None:
            fail("Error: Exclusivity flag on, cannot modify.", 2)
        save(iface, {**fresh(given), "handle": next_handle()})
    elif state is None:
        if action == "change":
            fail("Error: Qdisc not found.", 2)
        save(iface, {**fresh(given), "handle": next_handle()})
    else:
        save(iface, changed(state, given))


if __name__ == "__main__":
    main(sys.argv[1:])
