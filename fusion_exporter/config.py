"""Configuration: defaults, the YAML file and FUSION_EXPORTER_* environment variables."""

from __future__ import annotations

import json
import logging
import math
import os
import re
from collections.abc import Mapping
from typing import Any

import yaml

log = logging.getLogger(__name__)

DEFAULT_PATH = "/etc/fusion-exporter/config.yml"
LEGACY_PATH = "/etc/tsmb_exporter/config.yml"
ENV_PREFIX = "FUSION_EXPORTER_"
LEGACY_ENV_PREFIX = "TSMB_EXPORTER_"

DEFAULTS: dict[str, Any] = {
    # "auto" tries each name in status.STATUS_BIN_CANDIDATES on PATH, in order.
    "status_bin": "auto",
    "status_args": ["stats", "--format", "json"],
    "listen_address": "0.0.0.0:9756",
    # Keep below the Prometheus job's scrape_timeout (default 10 s).
    "scrape_timeout_seconds": 8,
    "per_client_metrics": False,
    "log_level": "info",
}

# 1.x keys that were renamed in 2.0.
RENAMED_KEYS = {
    "tsmb_status_bin": "status_bin",
    "tsmb_status_args": "status_args",
}

LOG_LEVELS = ("debug", "info", "warning", "error")
_BOOL_STRINGS = {"true": True, "1": True, "yes": True, "false": False, "0": False, "no": False}
_BRACKETED = re.compile(r"^\[([^\[\]]+)\]:([0-9]+)$")


class ConfigError(Exception):
    """An invalid configuration; the message is one line for the user."""


def env_name(key: str) -> str:
    return ENV_PREFIX + key.upper()


def load_config(
    path: str | None = None,
    explicit: bool = False,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Return the validated configuration: DEFAULTS < YAML file < environment.

    A missing file at the default path only logs a warning; a missing
    ``explicit`` path, unreadable or invalid YAML, a top-level value that is
    not a mapping, or an invalid value raises ConfigError.
    """
    path = path or DEFAULT_PATH
    environ = os.environ if environ is None else environ
    config = dict(DEFAULTS)
    config.update(_read_file(path, explicit))
    _warn_legacy(environ)
    sources = {}
    for key in DEFAULTS:
        name = env_name(key)
        raw = environ.get(name, "")
        if raw != "":
            sources[key] = name
            config[key] = _from_env(key, name, raw)
    return validate(config, sources)


def _read_file(path: str, explicit: bool) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except FileNotFoundError:
        if explicit:
            raise ConfigError(f"config file {path} not found") from None
        log.warning("Config file %s not found, using defaults", path)
        return {}
    except OSError as e:
        raise ConfigError(f"cannot read config file {path}: {e}") from None
    except yaml.YAMLError as e:
        detail = " ".join(str(e).split())
        raise ConfigError(f"invalid YAML in config file {path}: {detail}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(
            f"config file {path} must contain a mapping of keys to values, "
            f"not {type(data).__name__}"
        )
    unknown = [str(k) for k in data if k not in DEFAULTS]
    if unknown:
        names = ", ".join(
            f"{k} (renamed to {RENAMED_KEYS[k]} in 2.0)" if k in RENAMED_KEYS else k
            for k in unknown
        )
        log.warning("Ignoring unknown keys in %s: %s", path, names)
    return {k: v for k, v in data.items() if k in DEFAULTS}


def _warn_legacy(environ: Mapping[str, str]) -> None:
    if os.path.exists(LEGACY_PATH):
        log.warning(
            "Found the 1.x config file %s; move its settings to %s "
            "(tsmb_status_bin and tsmb_status_args are now status_bin and status_args)",
            LEGACY_PATH,
            DEFAULT_PATH,
        )
    for name in sorted(environ):
        if name.startswith(LEGACY_ENV_PREFIX):
            key = name[len(LEGACY_ENV_PREFIX):]
            key = key.removeprefix("TSMB_")
            log.warning("Ignoring %s; use %s%s instead", name, ENV_PREFIX, key)


def _invalid(key: str, value: Any, expected: str, source: str | None = None) -> ConfigError:
    where = f"{key} (from {source})" if source else key
    return ConfigError(f"invalid {where}: {value!r} (expected {expected})")


def _from_env(key: str, source: str, raw: str) -> Any:
    if key == "status_args":
        try:
            return json.loads(raw)
        except ValueError:
            raise _invalid(key, raw, "a JSON array of strings", source) from None
    if key == "scrape_timeout_seconds":
        try:
            return float(raw)
        except ValueError:
            raise _invalid(key, raw, "a number of seconds greater than 0", source) from None
    if key == "per_client_metrics":
        value = _BOOL_STRINGS.get(raw.strip().lower())
        if value is None:
            raise _invalid(key, raw, "true/false, 1/0 or yes/no", source)
        return value
    return raw


def parse_listen_address(value: Any) -> tuple[str, int]:
    """Split host:port, [v6]:port or :port into (host, port).

    An empty host means all IPv4 addresses (0.0.0.0). Raises TypeError or ValueError.
    """
    if not isinstance(value, str):
        raise TypeError(value)
    match = _BRACKETED.match(value)
    if match:
        host, port_text = match.group(1), match.group(2)
    else:
        host, sep, port_text = value.rpartition(":")
        if not sep or ":" in host or "[" in host or "]" in host:
            raise ValueError(value)
    if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        raise ValueError(value)
    return host or "0.0.0.0", int(port_text)


def validate(config: dict[str, Any], sources: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Check every value; return the config with normalised values.

    ``sources`` maps keys set from the environment to their variable names,
    for the error message.
    """
    sources = sources or {}

    def fail(key: str, expected: str) -> ConfigError:
        return _invalid(key, config[key], expected, sources.get(key))

    out = dict(config)
    status_bin = config["status_bin"]
    if not isinstance(status_bin, str) or not status_bin.strip():
        raise fail("status_bin", "a non-empty string: auto, a command name or an absolute path")

    status_args = config["status_args"]
    if not isinstance(status_args, list) or not all(isinstance(a, str) for a in status_args):
        raise fail("status_args", 'a list of strings, e.g. ["stats", "--format", "json"]')
    out["status_args"] = list(status_args)

    try:
        parse_listen_address(config["listen_address"])
    except (TypeError, ValueError):
        raise fail(
            "listen_address", "host:port, [ipv6]:port or :port with a port from 1 to 65535"
        ) from None

    timeout = config["scrape_timeout_seconds"]
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise fail("scrape_timeout_seconds", "a number of seconds greater than 0")

    if not isinstance(config["per_client_metrics"], bool):
        raise fail("per_client_metrics", "true or false")

    level = config["log_level"]
    if not isinstance(level, str) or level.lower() not in LOG_LEVELS:
        raise fail("log_level", " | ".join(LOG_LEVELS))
    out["log_level"] = level.lower()
    return out
