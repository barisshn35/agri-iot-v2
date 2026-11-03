from __future__ import annotations

from prometheus_client import CollectorRegistry, disable_created_metrics, start_http_server

disable_created_metrics()


def new_registry() -> CollectorRegistry:
    return CollectorRegistry()


def serve_metrics(registry: CollectorRegistry, port: int, addr: str = "0.0.0.0"):
    if port:
        return start_http_server(port, addr=addr, registry=registry)
    return None
