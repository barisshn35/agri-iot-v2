from __future__ import annotations

import argparse
import dataclasses
import json
import re
import signal
import time
from pathlib import Path
from typing import Callable, Sequence

from . import collect
from .capture import BrokerCapture, NullCapture
from .envconfig import EXPERIMENTS_DIR, EnvError
from .field_ap import TXPOWER, UnsupportedCapability, field_ap
from .field_env import DEFAULT_ENV_NAME, FieldEnv, load_field_env
from .field_matrix import WEAK_PHYSICAL, WEAK_TXPOWER, is_field_matrix, load_field_matrix
from .field_orchestrator import CONFIG_CHANNELS, IDLE, FieldCommands, FieldOrchestrator
from .matrix import MatrixError, format_duration, summary_lines
from .orchestrator import Clock, VirtualClock
from .progress import Progress
from .remote import DryRunExecutor, SshExecutor
from .state import OK, StateError, StateFile, pending_runs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="run.py", description="Agri-IoT field orchestrator, runs on the Monitoring VM")
    parser.add_argument("matrix", help="matrices/field-f1.yml or matrices/field-f2.yml")
    parser.add_argument("--env", default=str(EXPERIMENTS_DIR / DEFAULT_ENV_NAME), help="environment file")
    parser.add_argument("--dry-run", action="store_true", help="print the plan, condition count, duration and commands, run nothing")
    parser.add_argument("--detail", default="1", help="runs whose commands --dry-run prints, a number or all")
    parser.add_argument("--yes", "-y", action="store_true", help="do not ask before starting; N2 power prompts, and reflash prompts with --config-channel flash, still come")
    parser.add_argument("--data", help="data root, default data_dir of the environment file")
    parser.add_argument("--retry-failed", action="store_true", help="run failed, incomplete and invalid runs again")
    parser.add_argument("--only", nargs="+", metavar="RUN_ID", help="only these runs")
    parser.add_argument("--limit", type=int, help="at most this many runs")
    parser.add_argument("--list", action="store_true", help="print the plan and exit")
    parser.add_argument("--config-channel", choices=CONFIG_CHANNELS, default="mqtt", help="mqtt: mode, TLS and stimulus through the retained hub topic; flash: reflash prompt whenever mode or TLS changes")
    parser.add_argument("--operator-last", action="store_true", help="runs that need the operator (N2 power cut) after all others, each group in plan order")
    parser.add_argument("--hub-label", help="which machine is the hub, for example desktop or laptop; data goes to <data>/<matrix>/<hub_label>")
    parser.add_argument("--block-size", type=int, help="runs of one battery block, a multiple of the runs of one repetition (one per architecture); the block holds whole repetitions, then the run stops so the hub battery can be charged; run the same command again to go on")
    parser.add_argument("--idle-per-block", action="store_true", help="with --block-size: 5 min hub idle with the containers stopped at the start of each block")
    return parser


def with_hub_label(env: FieldEnv, label: str | None) -> FieldEnv:
    if label is None:
        return env
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,15}", label):
        raise EnvError(f"--hub-label must be lower-case letters, digits, '_' or '-', at most 16, got {label!r}")
    return dataclasses.replace(env, hub_label=label, hub_label_given=True)


def campaign_folder(data_root: Path, matrix_name: str, env: FieldEnv) -> Path:
    folder = data_root / matrix_name
    return folder / env.hub_label if env.label_folders else folder


def operator_last(conditions):
    return [condition for condition in conditions if condition.fault != "node"] + [condition for condition in conditions if condition.fault == "node"]


def weak_line(method: str, conditions) -> str | None:
    weak = [condition for condition in conditions if condition.weak]
    if not weak:
        return None
    if method == WEAK_PHYSICAL:
        return f"weak_wifi: physical, {len(weak)} runs as one block at the end, 2 operator prompts to move N1"
    return f"weak_wifi: txpower, {len(weak)} runs between the normal runs, hub transmit power lowered, no operator"


def list_method(env_path: Path) -> str:
    if not env_path.exists():
        return WEAK_TXPOWER
    try:
        return load_field_env(env_path).weak_method
    except (OSError, EnvError):
        return WEAK_TXPOWER


IDLE_DIR = "_idle"
BLOCK_IDLE_MINUTES = 5.0


def round_size(matrix) -> int:
    reps: dict[int, int] = {}
    for condition in matrix.conditions:
        reps[condition.rep] = reps.get(condition.rep, 0) + 1
    return min(reps.values()) if reps else 0


def block_problem(matrix, block_size: int) -> str | None:
    size = round_size(matrix)
    reps = len({condition.rep for condition in matrix.conditions})
    if size == 0 or block_size % size:
        return f"--block-size must be a multiple of {size}, the runs of one repetition (one per architecture), got {block_size}"
    per_block = block_size // size
    if reps % per_block:
        return f"--block-size {block_size} holds {per_block} repetitions, {reps} repetitions do not split into whole blocks"
    return None


def take_block(pending: list[str], conditions, reps_per_block: int) -> tuple[list[str], int]:
    if not pending:
        return [], 0
    block = conditions[pending[0]].rep // reps_per_block
    chosen = [run_id for run_id in pending if conditions[run_id].rep // reps_per_block == block]
    return chosen, len(pending) - len(chosen)


def hub_idle_main(argv: Sequence[str] | None = None, *, out: Callable[[str], None] = print, executor_factory=None, clock: Clock | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run.py hub-idle", description="Hub power with the containers stopped, the idle reference of the hub energy")
    parser.add_argument("--env", default=str(EXPERIMENTS_DIR / DEFAULT_ENV_NAME))
    parser.add_argument("--minutes", type=float, default=10.0)
    parser.add_argument("--hub-label")
    parser.add_argument("--data", help="data root, default data_dir of the environment file")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.minutes <= 240:
        out("error: --minutes must be 1 to 240")
        return 2
    try:
        env = with_hub_label(load_field_env(Path(args.env)), args.hub_label)
    except (OSError, EnvError) as error:
        out(f"environment error: {error}")
        return 2
    run_clock = clock or (VirtualClock(out=out) if args.dry_run else Clock())
    data_root = Path(args.data or env.data_dir)
    if not data_root.is_absolute():
        data_root = EXPERIMENTS_DIR / data_root
    executor = DryRunExecutor(env, out) if args.dry_run else (executor_factory(env) if executor_factory else SshExecutor(env))
    return measure_idle(env, executor, run_clock, args.minutes, data_root, out, args.dry_run)


def idle_battery_problem(env: FieldEnv, lines: Sequence[str]) -> str | None:
    if not env.gate_on:
        return None
    rows = [line for line in lines if line and not line.startswith("summary=")]
    if len(rows) < 2 or "battery_status" not in rows[0].split(","):
        return "no battery status in hub_power.csv"
    column = rows[0].split(",").index("battery_status")
    statuses = sorted({row.split(",")[column] for row in rows[1:] if len(row.split(",")) > column} - {""})
    if statuses != ["Discharging"]:
        return f"the hub battery was {', '.join(statuses) or 'unknown'} during the idle, not only Discharging"
    return None


def measure_idle(env: FieldEnv, executor, run_clock: Clock, minutes: float, data_root: Path, out: Callable[[str], None], dry_run: bool, block_index: int | None = None,
                 battery_gate: dict | None = None) -> int:
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(run_clock.now()))
    run_id = f"idle-{env.hub_label}-{stamp}"
    folder = data_root / IDLE_DIR / env.hub_label / stamp
    commands = FieldCommands(env)
    out(f"hub idle: {minutes:g} min with the containers stopped, hub_label {env.hub_label}, data {folder}")
    executor.run(commands.hub_stop())
    governor = None
    if env.governor_on:
        governor = executor.run(commands.governor("performance")).stdout.strip()
    started = run_clock.now()
    handle = executor.start(commands.power_start(run_id))
    try:
        run_clock.sleep(minutes * 60)
    finally:
        executor.run(commands.power_stop())
        handle.wait(60)
        if dry_run and env.governor_on:
            executor.run(commands.governor("<previous>"))
        elif governor and "previous=" in governor:
            previous = governor.split("previous=", 1)[1].split()[0] if governor.split("previous=", 1)[1].split() else ""
            if previous and previous != "performance":
                executor.run(commands.governor(previous))
    result = executor.run(commands.power_show(run_id))
    if dry_run:
        return 0
    lines = result.stdout.splitlines()
    summary_lines = [line for line in lines if line.startswith("summary=")]
    summary = json.loads(summary_lines[-1][len("summary="):]) if summary_lines else {"sources": [], "absent": {"all": f"no summary, exit {result.rc}"}, "samples": 0}
    problem = idle_battery_problem(env, lines)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "hub_power.csv").write_text("\n".join(line for line in lines if not line.startswith("summary=")) + "\n", encoding="utf-8")
    collect.write_json(folder / "idle.json", {"format": 1, "kind": "hub_idle", "run_id": run_id, "hub_label": env.hub_label, "hub_profile": env.hub_profile,
                                             "window": {"start": started, "end": run_clock.now()}, "minutes": minutes, "block_index": block_index, "battery_gate": battery_gate,
                                             "valid": problem is None, "invalid_reason": problem, "cpu_governor": governor, "hub_power": summary})
    if problem:
        out(f"hub idle invalid: {problem}; written to {folder} with valid false, the analysis leaves it out")
        return 1
    out(f"hub idle: mean {summary.get('mean_w')} W from {summary.get('preferred')}, {summary.get('samples', 0)} samples, written to {folder}")
    return 0 if summary.get("sources") else 1


def foreign_campaign(env: FieldEnv, executor, plan_ids: Sequence[str]) -> str | None:
    answer = executor.run(FieldCommands(env).state_read())
    if answer.rc != 0:
        if "No such file" in answer.stderr:
            return None
        return f"cannot read the panel state on Monitoring, exit {answer.rc}: {answer.stderr.strip()[:200]}"
    try:
        current = json.loads(answer.stdout)
    except ValueError:
        return "the panel state on Monitoring is not valid JSON"
    if current.get("phase") in (IDLE, None) or current.get("run_id") in plan_ids:
        return None
    return f"another campaign runs: {current.get('run_id')} in phase {current.get('phase')}"


def main(
    argv: Sequence[str] | None = None,
    *,
    prompt: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
    executor_factory=None,
    capture_factory=None,
    clock: Clock | None = None,
    progress_factory=None,
) -> int:
    args = build_parser().parse_args(argv)
    try:
        matrix = load_field_matrix(args.matrix)
    except (OSError, MatrixError) as error:
        out(f"matrix error: {error}")
        return 2
    if args.list:
        method = list_method(Path(args.env))
        plan = matrix.plan(method)
        for number, condition in enumerate(operator_last(plan) if args.operator_last else plan, 1):
            out(f"{number:>4}  {condition.run_id:<42} seed {condition.seed:<11} {format_duration(condition.estimate_s())}")
        for line in summary_lines(matrix, plan):
            out(line)
        line = weak_line(method, plan)
        if line:
            out(line)
        return 0

    env_path = Path(args.env)
    if args.dry_run and not env_path.exists():
        env_path = EXPERIMENTS_DIR / "env-field.example.yml"
        out(f"note: {args.env} not found, the dry run uses {env_path.name}")
    try:
        env = with_hub_label(load_field_env(env_path), args.hub_label)
    except (OSError, EnvError) as error:
        out(f"environment error: {error}")
        return 2
    if matrix.hub_label is not None and matrix.hub_label != env.hub_label:
        out(f"matrix error: {matrix.name} is for hub_label {matrix.hub_label}, the environment says {env.hub_label}; give --hub-label {matrix.hub_label}")
        return 2
    if args.block_size is not None and args.block_size < 1:
        out("error: --block-size must be at least 1")
        return 2
    if args.idle_per_block and args.block_size is None:
        out("error: --idle-per-block needs --block-size")
        return 2
    reps_per_block = None
    if args.block_size is not None:
        problem = block_problem(matrix, args.block_size)
        if problem:
            out(f"error: {problem}")
            return 2
        reps_per_block = args.block_size // round_size(matrix)
    plan = matrix.plan(env.weak_method)
    if matrix.has_weak() and env.weak_method == WEAK_TXPOWER:
        try:
            field_ap(env).require(TXPOWER, "weak_method txpower")
        except UnsupportedCapability as error:
            out(f"configuration error: {error}")
            return 2

    data_root = Path(args.data or env.data_dir)
    if not data_root.is_absolute():
        data_root = EXPERIMENTS_DIR / data_root
    campaign_dir = campaign_folder(data_root, matrix.name, env)
    state_path = campaign_dir / "state.json"
    plan_ids = [condition.run_id for condition in plan]
    state = None
    if args.dry_run:
        peek = StateFile.peek(state_path) or {}
        pending = pending_runs(plan_ids, peek.get("runs", {}), args.retry_failed)
    else:
        missing = env.missing_broker_secrets()
        if missing and capture_factory is None:
            out("environment error: " + "; ".join(missing))
            return 2
        try:
            state = StateFile.open(state_path, matrix_name=matrix.name, matrix_sha=matrix.sha256, seed=matrix.seed, plan=plan_ids)
        except StateError as error:
            out(f"state error: {error}")
            return 2
        pending = state.pending(retry_failed=args.retry_failed)
        waiting = set(pending)
        pending = [run_id for run_id in plan_ids if run_id in waiting]
        if state.data.get("resumed"):
            out(f"resume: {state.counts()} from {state_path}")
    if args.only:
        unknown = [run_id for run_id in args.only if run_id not in set(plan_ids)]
        if unknown:
            out(f"unknown run: {', '.join(unknown)}")
            return 2
        pending = [run_id for run_id in pending if run_id in set(args.only)]
    if args.operator_last:
        by_id = matrix.by_run_id()
        pending = [condition.run_id for condition in operator_last([by_id[run_id] for run_id in pending])]
    if args.limit is not None:
        pending = pending[: max(0, args.limit)]
    conditions = matrix.by_run_id()
    block_left = 0
    block_index = None
    if reps_per_block is not None:
        pending, block_left = take_block(pending, conditions, reps_per_block)
        if pending:
            block_index = conditions[pending[0]].rep // reps_per_block + 1
            out(f"battery block {block_index} of {len({condition.rep for condition in matrix.conditions}) // reps_per_block}: {len(pending)} runs, one per architecture and repetition")
    todo = [conditions[run_id] for run_id in pending]
    for line in summary_lines(matrix, todo):
        out(line)
    line = weak_line(env.weak_method, todo)
    if line:
        out(line)
    if not todo:
        out("nothing to run")
        return 0
    out(f"plan: {', '.join(condition.run_id for condition in todo[:5])}{' ...' if len(todo) > 5 else ''}")
    out(f"data: {campaign_dir}")

    if args.dry_run:
        detail = len(todo) if args.detail == "all" else max(0, int(args.detail))
        orchestrator = FieldOrchestrator(
            env, matrix, DryRunExecutor(env, out), NullCapture(env, out), campaign_dir=campaign_dir, state=None, clock=clock or VirtualClock(out=out), out=out,
            config_channel=args.config_channel, block_reps=reps_per_block,
        )
        if args.idle_per_block:
            out(f"--- dry run: battery gate, then hub idle at the start of battery block {block_index}, {BLOCK_IDLE_MINUTES:g} min ---")
            orchestrator.battery_gate()
            measure_idle(env, orchestrator.executor, orchestrator.clock, BLOCK_IDLE_MINUTES, data_root, out, True, block_index)
        out(f"--- dry run: commands of the first {min(detail, len(todo))} runs, none executed ---")
        for number, condition in enumerate(todo[:detail], 1):
            orchestrator.run_one(condition, number)
        orchestrator.leave_weak_position()
        out("--- dry run: commands when stopped ---")
        orchestrator.reset_testbed()
        if block_left:
            out(f"--- dry run: the battery block ends here, {block_left} runs left: charge the hub battery, unplug the charger, then run the same command again ---")
        return 0

    if not args.yes:
        try:
            answer = prompt("Start? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes"):
            out("cancelled")
            return 1

    executor = executor_factory(env) if executor_factory else SshExecutor(env)
    if env.panel_internal_url:
        problem = foreign_campaign(env, executor, plan_ids)
        if problem:
            out(f"refused: {problem}")
            return 2
    capture = capture_factory(env) if capture_factory else BrokerCapture(env, log=out)
    collect.write_json(
        campaign_dir / "campaign.json",
        {"format": 1, "target": "field", "matrix": matrix.name, "matrix_sha256": matrix.sha256, "seed": matrix.seed, "edges": [], "plan": plan_ids},
    )
    run_clock = clock or Clock()
    progress = progress_factory(env, run_clock) if progress_factory else (None if executor_factory else Progress(Path(env.monitoring_state_dir).expanduser(), "field", run_clock.now, out))
    orchestrator = FieldOrchestrator(env, matrix, executor, capture, campaign_dir=campaign_dir, state=state, clock=run_clock, out=out, operator=prompt,
                                     config_channel=args.config_channel, progress=progress, block_reps=reps_per_block)

    def on_terminate(signum, frame):
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, on_terminate)
    except (ValueError, AttributeError):
        pass

    if args.idle_per_block:
        gate = orchestrator.battery_gate()
        out(f"hub idle at the start of battery block {block_index}")
        if measure_idle(env, executor, run_clock, BLOCK_IDLE_MINUTES, data_root, out, False, block_index, gate) != 0:
            out("warning: the block idle measurement is not valid or has no hub power source")
    report = orchestrator.run([condition.run_id for condition in todo])
    totals: dict[str, int] = {}
    for status in report.statuses.values():
        totals[status] = totals.get(status, 0) + 1
    out(f"finished: {totals}")
    if block_left and not report.aborted and not report.interrupted:
        out(f"battery block done, {block_left} runs left: charge the hub battery, unplug the charger, then run the same command again")
    if report.interrupted:
        out(f"run the same command again to resume, state: {state_path}")
        return 130
    return 1 if report.aborted or any(status != OK for status in report.statuses.values()) else 0
