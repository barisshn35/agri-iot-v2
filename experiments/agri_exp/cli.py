from __future__ import annotations

import argparse
import sys
import signal
from pathlib import Path
from typing import Callable, Sequence

from . import collect, field_cli, prom
from .capture import BrokerCapture, NullCapture
from .progress import Progress
from .live import StatePublisher
from .envconfig import EXPERIMENTS_DIR, EnvError, load_env
from .matrix import MatrixError, format_duration, load_matrix, summary_lines
from .orchestrator import Clock, Orchestrator, VirtualClock
from .remote import DryRunExecutor, SshExecutor
from .state import OK, StateError, StateFile, pending_runs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="run.py", description="Agri-IoT experiment orchestrator")
    parser.add_argument("matrix", help="matrix file, for example matrices/pilot.yml")
    parser.add_argument("--env", default=str(EXPERIMENTS_DIR / "env.yml"), help="environment file")
    parser.add_argument("--dry-run", action="store_true", help="print the plan, condition count, duration and commands, run nothing")
    parser.add_argument("--detail", default="1", help="runs whose commands --dry-run prints, a number or all")
    parser.add_argument("--yes", "-y", action="store_true", help="do not ask for confirmation")
    parser.add_argument("--data", help="data root, default data_dir of the environment file")
    parser.add_argument("--retry-failed", action="store_true", help="run failed, incomplete and invalid runs again")
    parser.add_argument("--only", nargs="+", metavar="RUN_ID", help="only these runs")
    parser.add_argument("--limit", type=int, help="at most this many runs")
    parser.add_argument("--list", action="store_true", help="print the plan and exit")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    prompt: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
    executor_factory=None,
    capture_factory=None,
    prometheus_factory=None,
    clock: Clock | None = None,
    on_phase=None,
    panel_get=None,
    live_interval_s: float = 5.0,
) -> int:
    items = list(sys.argv[1:] if argv is None else argv)
    if items and items[0] == "hub-idle":
        return field_cli.hub_idle_main(items[1:], out=out, executor_factory=executor_factory, clock=clock)
    parser = build_parser()
    args, unknown = parser.parse_known_args(argv)
    if field_cli.is_field_matrix(args.matrix):
        return field_cli.main(argv, prompt=prompt, out=out, executor_factory=executor_factory, capture_factory=capture_factory, clock=clock)
    if unknown:
        parser.error(f"unrecognized arguments: {' '.join(unknown)}")
    try:
        matrix = load_matrix(args.matrix)
    except (OSError, MatrixError) as error:
        out(f"matrix error: {error}")
        return 2
    for warning in matrix.warnings:
        out(f"warning: {warning}")
    plan = matrix.plan()
    if args.list:
        for number, condition in enumerate(plan, 1):
            out(f"{number:>4}  {condition.run_id:<42} seed {condition.seed:<11} {format_duration(condition.estimate_s())}")
        for line in summary_lines(matrix, plan):
            out(line)
        return 0

    env_path = Path(args.env)
    if args.dry_run and not env_path.exists():
        env_path = EXPERIMENTS_DIR / "env.example.yml"
        out(f"note: {args.env} not found, the dry run uses {env_path.name}")
    try:
        env = load_env(env_path)
    except (OSError, EnvError) as error:
        out(f"environment error: {error}")
        return 2
    smallest = min(condition.devices for condition in plan)
    if smallest < len(env.edges):
        out(f"matrix error: {smallest} devices cannot be split over {len(env.edges)} Edge VMs")
        return 2

    data_root = Path(args.data or env.data_dir)
    if not data_root.is_absolute():
        data_root = EXPERIMENTS_DIR / data_root
    campaign_dir = data_root / matrix.name
    state_path = campaign_dir / "state.json"
    plan_ids = [condition.run_id for condition in plan]
    state = None
    publisher = None
    run_clock = clock or Clock()
    if not args.dry_run:
        publisher = StatePublisher(env.state_path(), env.textfile_dir, run_clock.now, out)
        publisher.idle(total=len(plan))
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
        if state.data.get("resumed"):
            out(f"resume: {state.counts()} from {state_path}")
    if args.only:
        unknown = [run_id for run_id in args.only if run_id not in set(plan_ids)]
        if unknown:
            out(f"unknown run: {', '.join(unknown)}")
            return 2
        pending = [run_id for run_id in pending if run_id in set(args.only)]
    if args.limit is not None:
        pending = pending[: max(0, args.limit)]

    conditions = matrix.by_run_id()
    todo = [conditions[run_id] for run_id in pending]
    for line in summary_lines(matrix, todo):
        out(line)
    if not todo:
        out("nothing to run")
        return 0
    out(f"plan: {', '.join(condition.run_id for condition in todo[:5])}{' ...' if len(todo) > 5 else ''}")
    out(f"data: {campaign_dir}")

    prometheus = prometheus_factory(env) if prometheus_factory else prom.Prometheus(env.prometheus_url)
    if args.dry_run:
        detail = len(todo) if args.detail == "all" else max(0, int(args.detail))
        orchestrator = Orchestrator(
            env,
            matrix,
            DryRunExecutor(env, out),
            NullCapture(env, out),
            prometheus,
            campaign_dir=campaign_dir,
            state=None,
            clock=clock or VirtualClock(out=out),
            out=out,
        )
        out(f"--- dry run: commands of the first {min(detail, len(todo))} runs, none executed ---")
        for number, condition in enumerate(todo[:detail], 1):
            orchestrator.run_one(condition, number)
        out("--- dry run: commands when stopped ---")
        orchestrator.reset_testbed()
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
    capture = capture_factory(env) if capture_factory else BrokerCapture(env, log=out)
    collect.write_json(
        campaign_dir / "campaign.json",
        {
            "format": 1,
            "matrix": matrix.name,
            "matrix_sha256": matrix.sha256,
            "seed": matrix.seed,
            "edges": list(env.edges),
            "plan": plan_ids,
        },
    )
    orchestrator = Orchestrator(
        env,
        matrix,
        executor,
        capture,
        prometheus,
        campaign_dir=campaign_dir,
        state=state,
        clock=run_clock,
        out=out,
        on_phase=on_phase,
        publisher=publisher,
        progress=Progress(env.state_path(), "virtual", run_clock.now, out) if publisher else None,
        panel_get=panel_get or prom.quick_http_get,
        live_interval_s=live_interval_s,
    )

    def on_terminate(signum, frame):
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, on_terminate)
    except (ValueError, AttributeError):
        pass

    report = orchestrator.run([condition.run_id for condition in todo])
    totals: dict[str, int] = {}
    for status in report.statuses.values():
        totals[status] = totals.get(status, 0) + 1
    out(f"finished: {totals}")
    if report.interrupted:
        out(f"run the same command again to resume, state: {state_path}")
        return 130
    return 1 if report.aborted or any(status != OK for status in report.statuses.values()) else 0
