from __future__ import annotations

import asyncio
import json
import signal
import sys

from agri_common.config import ConfigError, Env, setup_logging
from agri_common.metrics import serve_metrics
from agri_common.mqtt import MqttClient

from .config import Settings, load_settings
from .datasets import DatasetError, Series, load_esp32, load_scan
from .fleet import Fleet


def load_series(settings: Settings) -> Series | None:
    if settings.mode == "dataset":
        return load_scan(settings.dataset_path, settings.scan_start, settings.scan_end)
    if settings.mode == "replay":
        return load_esp32(settings.replay_path, settings.replay_device)
    return None


async def run(settings: Settings, series: Series | None) -> dict:
    fleet = Fleet(settings, MqttClient(settings.mqtt), series=series)
    serve_metrics(fleet.metrics.registry, settings.metrics_port)
    loop = asyncio.get_running_loop()
    for signal_number in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signal_number, fleet.stop)
        except (NotImplementedError, RuntimeError):
            pass
    return await fleet.run()


def main() -> int:
    try:
        setup_logging(Env())
        settings = load_settings()
        series = load_series(settings)
    except (ConfigError, DatasetError) as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    try:
        summary = asyncio.run(run(settings, series))
    except KeyboardInterrupt:
        return 130
    print(json.dumps(summary), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
