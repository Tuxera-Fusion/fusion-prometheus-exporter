"""The Prometheus collector: one status tool run per scrape, single-flight."""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, Callable, Optional

from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, Metric

from fusion_exporter import __version__
from fusion_exporter.protocols import PROTOCOLS
from fusion_exporter.status import LayoutError, run_status_tool, split_sections
from fusion_exporter.totals import RunningTotals

log = logging.getLogger(__name__)

RunTool = Callable[[str, Sequence[str], float], Optional[dict[str, Any]]]

# A result younger than this is reused instead of running the tool again.
REUSE_SECONDS = 1.0

# Parse error series that exist from the start, at 0: every record kind of
# every protocol, and the section of each optional protocol.
PARSE_ERROR_SEEDS = tuple(
    (proto.SECTION, record)
    for proto in PROTOCOLS
    for record in proto.ERROR_RECORDS + (() if proto.REQUIRED else ("section",))
)


class FusionCollector:
    """Runs the status tool and turns its output into metric families.

    Single-flight: one lock covers running the tool, parsing, updating the
    running totals and building the families. A collect() that arrives while
    a run is in progress waits for it and reuses its result, and a result less
    than REUSE_SECONDS old is reused, so bursts of scrapes cannot multiply root
    subprocesses and snapshots are applied in the order they were taken.
    """

    def __init__(
        self,
        config: Mapping[str, Any],
        run_tool: RunTool | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._bin = config["status_bin"]
        self._args = list(config["status_args"])
        self._timeout = float(config["scrape_timeout_seconds"])
        self._per_client = bool(config["per_client_metrics"])
        self._run_tool: RunTool = run_tool or run_status_tool
        self._clock = clock

        self._lock = threading.Lock()
        self._generation = 0
        self._result: list[Metric] | None = None
        self._result_time = 0.0

        # One RunningTotals per protocol: a scrape whose optional section did
        # not parse leaves that protocol's totals untouched (no retirement of
        # its records), and record keys of different protocols cannot meet.
        self._totals = {proto.SECTION: RunningTotals() for proto in PROTOCOLS}
        self._parse_errors: dict[tuple[str, str], int] = dict.fromkeys(PARSE_ERROR_SEEDS, 0)
        self._node_id: str | None = None
        self._warned_node_sets: set[frozenset[str]] = set()

    def describe(self) -> list[Metric]:
        # Registering must not run the status tool.
        return []

    def collect(self) -> list[Metric]:
        generation = self._generation
        with self._lock:
            reuse = self._result is not None and (
                self._generation != generation  # a run finished while we waited
                or self._clock() - self._result_time < REUSE_SECONDS
            )
            if not reuse:
                self._result = self._scrape()
                self._result_time = self._clock()
                self._generation += 1
            assert self._result is not None
            return list(self._result)

    def _scrape(self) -> list[Metric]:
        start = self._clock()
        try:
            protocol_families = self._run_and_parse()
        except Exception:
            # Never let an unexpected problem in the output fail the HTTP
            # request: report a failed scrape with the self-metrics instead.
            log.exception("Scrape failed: unexpected error while processing the status output")
            protocol_families = None
        duration = self._clock() - start
        success = protocol_families is not None
        return self._self_metrics(success, duration) + (protocol_families or [])

    def _run_and_parse(self) -> list[Metric] | None:
        """Protocol families, or None if the scrape failed (totals untouched)."""
        data = self._run_tool(self._bin, self._args, self._timeout)
        if data is None:
            return None
        try:
            sections = split_sections(data)
        except LayoutError as e:
            log.error("Unrecognised status output layout: %s", e)
            return None

        parsed = []
        failed_optional = []
        for proto in PROTOCOLS:
            if proto.SECTION not in sections:
                continue  # not in this layout (legacy output is SMB only)
            try:
                section = sections[proto.SECTION]
                if section is None:
                    raise LayoutError(f"no {proto.SECTION!r} section in the status output")
                parsed.append((proto, proto.parse(section)))
            except LayoutError as e:
                if proto.REQUIRED:
                    log.error("Scrape failed: %s", e)
                    return None
                log.warning("%s; %s metrics skipped", e, proto.SECTION)
                failed_optional.append(proto.SECTION)

        # Success: from here on, state changes.
        for section_name in failed_optional:
            self._count_parse_errors(section_name, "section", 1)
        families: list[Metric] = []
        node_ids: list[str] = []
        for proto, result in parsed:
            for record, count in result.errors.items():
                self._count_parse_errors(proto.SECTION, record, count)
            node_ids.extend(result.node_ids)
            families.extend(
                proto.families(result, self._totals[proto.SECTION], self._per_client)
            )
        self._observe_node_ids(node_ids)
        return families

    def _count_parse_errors(self, protocol: str, record: str, count: int) -> None:
        key = (protocol, record)
        self._parse_errors[key] = self._parse_errors.get(key, 0) + count

    def _observe_node_ids(self, node_ids: list[str]) -> None:
        if not node_ids:
            return
        counts = Counter(node_ids)
        most_common = counts.most_common(1)[0][0]
        if len(counts) > 1:
            distinct = frozenset(counts)
            if distinct not in self._warned_node_sets:
                self._warned_node_sets.add(distinct)
                log.warning(
                    "Status output has records from several nodes (Node IDs %s); expected "
                    "only the local node. Metrics are summed; fusion_node_info uses %s",
                    ", ".join(sorted(distinct)),
                    most_common,
                )
        self._node_id = most_common

    def _self_metrics(self, success: bool, duration: float) -> list[Metric]:
        out: list[Metric] = [
            GaugeMetricFamily(
                "fusion_exporter_scrape_success",
                "1 if the status tool ran and its SMB section parsed, else 0",
                value=1.0 if success else 0.0,
            ),
            GaugeMetricFamily(
                "fusion_exporter_scrape_duration_seconds",
                "Time spent running the status tool and parsing its output",
                value=duration,
            ),
        ]
        build = GaugeMetricFamily(
            "fusion_exporter_build_info", "Exporter version", labels=["version"]
        )
        build.add_metric([__version__], 1.0)
        out.append(build)
        errors = CounterMetricFamily(
            "fusion_exporter_record_parse_errors",
            "Records (or optional sections) of the status output that could not be parsed",
            labels=["protocol", "record"],
        )
        for (protocol, record), count in sorted(self._parse_errors.items()):
            errors.add_metric([protocol, record], count)
        out.append(errors)
        if success and self._node_id is not None:
            node = GaugeMetricFamily(
                "fusion_node_info",
                "Node ID the status tool reports for this Fusion node",
                labels=["node_id"],
            )
            node.add_metric([self._node_id], 1.0)
            out.append(node)
        return out
