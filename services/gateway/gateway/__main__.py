from __future__ import annotations

import signal
import sys
import threading

from agri_common.config import ConfigError, Env, setup_logging
from agri_common.metrics import serve_metrics
from agri_common.mqtt import MqttClient

from .config import load_config
from .service import Gateway


def main() -> int:
    try:
        setup_logging(Env())
        config = load_config()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    device = MqttClient(config.mqtt)
    target = MqttClient(config.upstream) if config.upstream is not None else device
    sync_upstream = MqttClient(config.sync_upstream) if config.sync_upstream is not None else None
    gateway = Gateway(config, device, target, sync_upstream=sync_upstream)
    serve_metrics(gateway.metrics.registry, config.metrics_port)
    stop = threading.Event()
    for signal_number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signal_number, lambda *_: stop.set())
    gateway.start()
    try:
        stop.wait()
    finally:
        gateway.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
