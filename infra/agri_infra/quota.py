from __future__ import annotations

import argparse
import sys

from .inventory import InventoryError, load_raw

RESOURCES = ("vcpu", "ram_gb", "disk_gb")


def rows_of(raw: dict, edges: int) -> list[tuple[str, int, dict]]:
    sizing = raw["sizing"]
    counts: dict[str, int] = {}
    for vm in raw.get("vms") or []:
        if vm.get("role") != "edge":
            counts[vm["role"]] = counts.get(vm["role"], 0) + 1
    rows = [(role, counts[role], sizing[role]) for role in sizing if role in counts]
    rows.append(("edge", edges, sizing["edge"]))
    return rows


def totals(raw: dict, edges: int) -> dict[str, int]:
    return {resource: sum(count * size[resource] for _, count, size in rows_of(raw, edges)) for resource in RESOURCES}


def max_edges(raw: dict, limits: dict[str, float | None]) -> int | None:
    base = totals(raw, 0)
    best = None
    for resource, limit in limits.items():
        if limit is None:
            continue
        room = limit - base[resource]
        if room < 0:
            return None
        fits = int(room // raw["sizing"]["edge"][resource])
        best = fits if best is None else min(best, fits)
    return best


def report(raw: dict, edges: int, limits: dict[str, float | None]) -> tuple[str, bool]:
    lines = [f"{'VM':<12}{'count':>6}{'vCPU':>8}{'RAM GB':>9}{'disk GB':>9}"]
    for role, count, size in rows_of(raw, edges):
        lines.append(f"{role:<12}{count:>6}{count * size['vcpu']:>8}{count * size['ram_gb']:>9}{count * size['disk_gb']:>9}")
    total = totals(raw, edges)
    lines.append(f"{'TOTAL':<12}{'':>6}{total['vcpu']:>8}{total['ram_gb']:>9}{total['disk_gb']:>9}")
    ok = True
    if any(limit is not None for limit in limits.values()):
        lines.append("")
        for resource in RESOURCES:
            if limits.get(resource) is None:
                continue
            fits = total[resource] <= limits[resource]
            ok = ok and fits
            lines.append(f"{resource:<8} {total[resource]:>6} / {limits[resource]:<6} {'PASS' if fits else 'FAIL'}")
        most = max_edges(raw, limits)
        lines.append(f"max Edge VMs within these limits: {most if most is not None else 0}")
    return "\n".join(lines), ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quota", description="Org VDC quota for N Edge VMs")
    parser.add_argument("--edges", type=int)
    parser.add_argument("--vcpu", type=float)
    parser.add_argument("--ram-gb", type=float)
    parser.add_argument("--disk-gb", type=float)
    parser.add_argument("--inventory")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        raw = load_raw(args.inventory)
        edges = args.edges if args.edges is not None else int((raw.get("edges") or {}).get("count", 0))
        if edges < 0:
            parser.error("--edges must not be negative")
        text, ok = report(raw, edges, {"vcpu": args.vcpu, "ram_gb": args.ram_gb, "disk_gb": args.disk_gb})
    except (InventoryError, OSError, KeyError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
