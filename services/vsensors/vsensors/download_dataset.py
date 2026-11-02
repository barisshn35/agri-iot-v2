from __future__ import annotations

import argparse
import datetime as dt
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from agri_common.config import Env

from .datasets import DatasetError, parse_scan

BASE = "https://wcc.sc.egov.usda.gov/reportGenerator/view_csv/customSingleStationReport/hourly/start_of_period"
ELEMENTS = "SMS:-2:value,TOBS:value,RHUMV:value"
DEFAULT_STATION = "2057:AL"


def build_url(station: str, start: str, end: str) -> str:
    station_id, state = station.split(":")
    triplet = urllib.parse.quote(f'{station_id}:{state}:SCAN|id=""|name', safe=":")
    return f"{BASE}/{triplet}/{start},{end}/{ELEMENTS}"


def main(argv: list[str] | None = None) -> int:
    env = Env()
    today = dt.date.today()
    parser = argparse.ArgumentParser(prog="python -m vsensors.download_dataset")
    parser.add_argument("--station", default=env.text("SCAN_STATION", DEFAULT_STATION))
    parser.add_argument("--start", default=env.text("SCAN_START", (today - dt.timedelta(days=90)).isoformat()))
    parser.add_argument("--end", default=env.text("SCAN_END", today.isoformat()))
    parser.add_argument("--out", default=env.text("DATASET_PATH", "scan.csv"))
    parser.add_argument("--from-file")
    args = parser.parse_args(argv)

    output = Path(args.out)
    if args.from_file:
        text = Path(args.from_file).read_text(encoding="utf-8-sig", errors="replace")
    else:
        url = build_url(args.station, args.start, args.end)
        print(f"GET {url}", file=sys.stderr)
        request = urllib.request.Request(url, headers={"User-Agent": "agri-iot-vsensors/0.1 (research)"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                text = response.read(50_000_000).decode("utf-8", errors="replace")
        except OSError as exc:
            print(f"download failed: {exc}. Save the CSV from the Report Generator and use --from-file.", file=sys.stderr)
            return 1
    try:
        series = parse_scan(text)
    except DatasetError as exc:
        print(f"not a usable SCAN CSV: {exc}", file=sys.stderr)
        return 1
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")
    print(f"wrote {output}: {len(series.t)} valid rows, {series.span / 86400:.1f} days, step {series.step:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
