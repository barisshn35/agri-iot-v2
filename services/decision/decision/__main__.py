from __future__ import annotations

import signal
import sys
import threading

from agri_common.config import ConfigError, Env, setup_logging
from agri_common.metrics import serve_metrics
from agri_common.mqtt import MqttClient

from .anomaly import AnomalyDetector
from .config import load_config
from .service import DecisionService


def main() -> int:
    try:
        env = Env()
        setup_logging(env)
        config = load_config()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    service = DecisionService(config, MqttClient(config.mqtt), detector=AnomalyDetector())
    serve_metrics(service.metrics.registry, config.metrics_port)
    stop = threading.Event()
    for signal_number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signal_number, lambda *_: stop.set())
    service.start()
    try:
        while not stop.wait(1.0):
            service.tick()
    finally:
        service.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
