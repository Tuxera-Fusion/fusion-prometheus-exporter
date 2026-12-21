"""Command line entry point: fusion-exporter [--config PATH] [--version]."""

from __future__ import annotations

import argparse
import logging
import sys
import time

from prometheus_client import REGISTRY, start_http_server

from fusion_exporter import __version__
from fusion_exporter.collector import FusionCollector
from fusion_exporter.config import (
    DEFAULT_PATH,
    ConfigError,
    load_config,
    parse_listen_address,
)

log = logging.getLogger("fusion_exporter")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fusion-exporter", description="Prometheus exporter for Tuxera Fusion"
    )
    parser.add_argument(
        "--config", help=f"path to the config file (default: {DEFAULT_PATH})"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    # Configure logging first so warnings from loading the config are shown;
    # the configured level is applied once the config is loaded.
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    try:
        config = load_config(args.config, explicit=args.config is not None)
    except ConfigError as e:
        print(f"{parser.prog}: error: {e}", file=sys.stderr)
        return 2
    logging.getLogger().setLevel(config["log_level"].upper())

    host, port = parse_listen_address(config["listen_address"])
    REGISTRY.register(FusionCollector(config))
    try:
        start_http_server(port, addr=host, registry=REGISTRY)
    except OSError as e:
        log.error("Cannot listen on %s: %s", config["listen_address"], e)
        return 1
    log.info("fusion-exporter %s listening on %s", __version__, config["listen_address"])

    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0
