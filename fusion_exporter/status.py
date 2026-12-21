"""Running the Fusion status tool and splitting its output into protocol sections."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from collections.abc import Sequence
from typing import Any

log = logging.getLogger(__name__)

# Fusion File Share by Tuxera 3026.x ships tfusion-status; Fusion SMB up to 2025.x
# ships tsmb-status. Same "stats --format json" invocation. The new name goes first
# because tfusion-status never exists on older releases, while a leftover
# tsmb-status might still be on PATH after an upgrade.
STATUS_BIN_CANDIDATES = ("tfusion-status", "tsmb-status")

# Top-level sections of the 3026.x layout, one per protocol module.
SECTIONS = ("smb", "nfs")


class LayoutError(ValueError):
    """The status output does not have the expected structure."""


def resolve_status_bin(configured: str) -> str | None:
    """Return the status binary to run, or None if nothing suitable is on PATH.

    "auto" searches PATH for STATUS_BIN_CANDIDATES in order. A bare candidate
    name (e.g. "tsmb-status") is searched first, then the other candidates, so a
    config naming one tool keeps working after Fusion renames it. Anything else
    (an absolute path, another name, "sudo") is returned unchanged.
    """
    if configured == "auto":
        names = list(STATUS_BIN_CANDIDATES)
    elif configured in STATUS_BIN_CANDIDATES:
        names = [configured] + [n for n in STATUS_BIN_CANDIDATES if n != configured]
    else:
        return configured
    for name in names:
        path = shutil.which(name)
        if path:
            return path
    return None


def run_status_tool(
    binary: str, args: Sequence[str], timeout: float
) -> dict[str, Any] | None:
    """Run the status tool and return its decoded JSON object.

    Returns None (after logging the reason) if the tool is not found, fails,
    times out, or prints something that is not a JSON object.
    """
    # Resolved on every scrape so a renamed binary is found without a restart.
    # Under the systemd unit a restart is still needed after a Fusion upgrade,
    # because ReadWritePaths is fixed when the service starts.
    resolved = resolve_status_bin(binary)
    if resolved is None:
        log.error(
            "No status binary found on PATH (tried %s); set status_bin",
            ", ".join(STATUS_BIN_CANDIDATES),
        )
        return None
    cmd = [resolved] + list(args)
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
    except FileNotFoundError:
        searched = binary == "auto" or binary in STATUS_BIN_CANDIDATES
        hint = "" if searched else (
            f" (set status_bin: auto to try {', '.join(STATUS_BIN_CANDIDATES)})"
        )
        log.error("Status binary not found: %s%s", resolved, hint)
        return None
    except subprocess.TimeoutExpired:
        log.error("%s timed out after %s seconds", resolved, timeout)
        return None
    except Exception:
        log.exception("Unexpected error running %s", resolved)
        return None

    if result.returncode != 0:
        log.error(
            "%s exited with code %d: %s",
            resolved,
            result.returncode,
            (result.stderr or "").strip(),
        )
        return None

    try:
        data = json.loads(result.stdout)
    except ValueError as e:
        log.error("Failed to parse %s JSON output: %s", resolved, e)
        return None
    if not isinstance(data, dict):
        log.error(
            "Unrecognised %s output: top-level JSON is %s, expected an object",
            resolved,
            type(data).__name__,
        )
        return None
    return data


def split_sections(data: Any) -> dict[str, Any]:
    """Split the status output into protocol sections.

    - 3026.x and later: {"smb": {...}, "nfs": {...}}. Every name in SECTIONS is
      returned; a section missing from the output maps to None, so the
      collector can tell "missing" (None) from "not applicable" (absent key).
    - Earlier releases: {"connection": [...], "session": [...]}, SMB only;
      returned as {"smb": data}.

    Raises LayoutError if the output matches neither layout.
    """
    if not isinstance(data, dict):
        raise LayoutError(f"top-level JSON is {type(data).__name__}, expected an object")
    if any(name in data for name in SECTIONS):
        return {name: data.get(name) for name in SECTIONS}
    if "connection" in data or "session" in data:
        return {"smb": data}
    raise LayoutError(
        f"top-level keys {sorted(data)}; expected {', '.join(SECTIONS)} sections "
        "or top-level 'connection'/'session' lists"
    )
