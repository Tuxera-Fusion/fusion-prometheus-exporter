"""Shared machinery of the protocol modules: value parsing, field tables,
record keys, the record parser loop and the family builders.

A protocol module describes its records with tables (Field rows grouped in
Tables) and record kinds (RecordKind), and builds a Schema from them. The
Schema generates the family names, runs the running totals and emits the
aggregate and per-client detail families, so each protocol module only holds
its tables and its per-record parsers.
"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Union

from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, Metric

from fusion_exporter.status import LayoutError
from fusion_exporter.totals import FamilySnapshots, Labels, RecordKey, RunningTotals

log = logging.getLogger(__name__)

GAUGE = "gauge"
COUNTER = "counter"

MetricFamily = Union[GaugeMetricFamily, CounterMetricFamily]

# Counters of the status tool are 64-bit; anything larger is not a real value
# (and a huge int would overflow when converted to float for the exposition).
MAX_VALUE = 2**64 - 1

# Label value for a categorical label whose source value is missing, not a
# string, or empty.
UNKNOWN = "unknown"


# --- values ------------------------------------------------------------------

def to_int(value: Any) -> int:
    """An integer in 0..MAX_VALUE from an int, an integral float or a numeric string."""
    if isinstance(value, bool):
        raise TypeError("boolean")
    if isinstance(value, int):
        result = value
    elif isinstance(value, float) and value.is_integer():
        result = int(value)
    elif isinstance(value, str):
        result = int(value.strip())
    else:
        raise TypeError(type(value).__name__)
    if result < 0:
        raise ValueError("negative")
    if result > MAX_VALUE:
        raise ValueError("larger than a 64-bit counter")
    return result


def to_float(value: Any) -> float:
    """A finite non-negative float from a number or a numeric string."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise TypeError(type(value).__name__)
    result = float(value)  # OverflowError for an int too large for a float
    if not math.isfinite(result) or result < 0:
        raise ValueError("not a finite non-negative number")
    return result


# --- names -------------------------------------------------------------------

_LEADING_TOKEN = re.compile(r"^SMB2? +")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_NON_ALNUM = re.compile(r"[^A-Za-z0-9]+")


def snake_case(name: str) -> str:
    """Split CamelCase boundaries, replace runs of non-alphanumerics with "_",
    lowercase, trim "_" ("QueryDirectory" -> "query_directory",
    "RPCSEC_GSS" -> "rpcsec_gss"). May return ""."""
    result = _CAMEL_BOUNDARY.sub("_", name)
    return _NON_ALNUM.sub("_", result).lower().strip("_")


def normalise_operation(name: Any) -> str:
    """Operation label value: "SMB QueryDirectory" -> "query_directory",
    "EXCHANGE_ID" -> "exchange_id".

    Strip a leading "SMB2 " or "SMB " token, then snake_case. Raises TypeError
    or ValueError for a name that is not a string or normalises to "".
    """
    if not isinstance(name, str):
        raise TypeError(f"operation name {name!r} is not a string")
    result = snake_case(_LEADING_TOKEN.sub("", name))
    if not result:
        raise ValueError(f"operation name {name!r} is empty after normalisation")
    return result


def category(value: Any) -> str:
    """A categorical label value: snake_case of a string, else "unknown"
    ("AUTH_SYS" -> "auth_sys"; None, 3 or "" -> "unknown")."""
    if not isinstance(value, str):
        return UNKNOWN
    return snake_case(value) or UNKNOWN


def text(value: Any) -> str:
    """A free-text label value: a string as it is ("" stays ""), else "unknown"."""
    return value if isinstance(value, str) else UNKNOWN


# --- tables ------------------------------------------------------------------

@dataclass(frozen=True)
class Field:
    """One source field of a record and the metrics it feeds.

    source: the record field; None for a constant 1 (an info metric).
    aggregate: name of the aggregate family (<prefix><aggregate>); defaults
    to ``name``; None means the field only has a detail family. Gauges are
    summed over records, counters become running totals.
    label: optional (label name, label value) this field adds to both families,
    for several source fields that feed one family.
    """

    source: str | None
    name: str
    kind: str
    help: str
    conv: Callable[[Any], float] = to_int
    aggregate: str | None = ""
    label: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.aggregate == "":
            object.__setattr__(self, "aggregate", self.name)


@dataclass(frozen=True)
class Table:
    fields: tuple[Field, ...]
    detail_prefix: str  # detail families are <prefix><detail_prefix>_<name>
    aggregate_labels: tuple[str, ...]
    detail_labels: tuple[str, ...]
    seeds: tuple[Labels, ...] = ((),)  # aggregate label tuples emitted even without records


def operation_fields(protocol: str) -> tuple[Field, ...]:
    """The table of an operation list entry (Name, Count, Total duration, Data bytes)."""
    return (
        Field("Count", "operations", COUNTER, f"{protocol} operations, by operation"),
        Field("Total duration", "operation_duration_seconds", COUNTER,
              f"Time spent in {protocol} operations, by operation", conv=to_float),
        Field("Data bytes", "operation_data_bytes", COUNTER,
              f"Data bytes read or written by {protocol} operations, by operation"),
    )


@dataclass(frozen=True)
class Count:
    """A gauge family counting the records of one kind.

    Unlabelled: the number of records. Labelled: the records by their
    Record.group; every label tuple seen since start stays, at 0 when no
    record has it.
    """

    name: str  # family name without the prefix
    record: str  # RecordKind.name
    help: str
    labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class FamilySpec:
    name: str
    kind: str
    help: str
    labels: tuple[str, ...]
    seeds: tuple[Labels, ...] = ()

    def new(self) -> MetricFamily:
        if self.kind == GAUGE:
            return GaugeMetricFamily(self.name, self.help, labels=list(self.labels))
        # Counter families are named without _total; prometheus_client appends it.
        return CounterMetricFamily(self.name, self.help, labels=list(self.labels))


# --- records -----------------------------------------------------------------

class RecordError(ValueError):
    """A record (or one of its operations) has a missing or malformed value."""

    def __init__(self, record: str, message: str) -> None:
        super().__init__(message)
        self.record = record


@dataclass
class Row:
    """Values of one table for one record, with that row's label values."""

    table: Table
    aggregate_labels: Labels
    detail_labels: Labels
    values: dict[Field, float]


@dataclass
class Record:
    """One record (connection, session, ...).

    group: the label values of the record's Count family; () when it is
    unlabelled, None if the labels did not parse (then it is in no group).
    error is the first problem found in the record, or None. A record with an
    error still counts in the Count gauges and feeds the gauge fields that
    parsed (its rows hold only the values that parsed); its counters are held
    at their last values by RunningTotals (keep_keys) and it has no detail
    series.
    """

    key: RecordKey
    rows: list[Row]
    group: Labels | None = ()
    error: RecordError | None = None


@dataclass
class Parsed:
    records: dict[str, list[Record]] = field(default_factory=dict)  # RecordKind.name -> records
    keep_keys: set[RecordKey] = field(default_factory=set)
    errors: dict[str, int] = field(default_factory=dict)
    node_ids: list[str] = field(default_factory=list)

    def of(self, kind: str) -> list[Record]:
        return self.records.get(kind, [])

    def all_records(self) -> list[Record]:
        return [record for records in self.records.values() for record in records]

    def count_error(self, record: str) -> None:
        self.errors[record] = self.errors.get(record, 0) + 1


def _scalar(value: Any, source: str) -> int | str:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise TypeError(f"{source!r} is {value!r}")
    return value


def record_identity(key: RecordKey) -> RecordKey | None:
    """The key without its time part, for keys that have one.

    RunningTotals uses it to follow a record whose "Time of ..." string
    changed between two runs of the tool (see totals.py, rule 6).
    """
    if isinstance(key, tuple) and len(key) == 3:
        return key[:2]
    return None


@dataclass(frozen=True)
class RecordKind:
    """One list of records in a protocol section.

    name: Parsed.records key and the ``record`` label of parse errors.
    source: the list's name in the section.
    key_kind: first element of the record keys; unique over all protocols,
    so keys of different protocols never collide.
    """

    name: str
    source: str
    key_kind: str
    id_field: str
    time_field: str
    parse: Callable[[RecordKey, dict[str, Any]], Record]

    def key(self, raw: Any) -> RecordKey:
        """(kind, Key, Time) when both exist, else (kind, ID, Time), else (kind, ID).

        Raises TypeError or ValueError if no key can be computed.
        """
        if not isinstance(raw, dict):
            raise TypeError(f"record is {type(raw).__name__}, expected an object")
        time = raw.get(self.time_field)
        if raw.get("Key") is not None and time is not None:
            return (self.key_kind, _scalar(raw["Key"], "Key"), _scalar(time, self.time_field))
        if raw.get(self.id_field) is None:
            raise ValueError(f"no {self.id_field!r}")
        ident = _scalar(raw[self.id_field], self.id_field)
        if time is not None:
            return (self.key_kind, ident, _scalar(time, self.time_field))
        return (self.key_kind, ident)


def ident_label(raw: dict[str, Any], source: str, record: str, errors: list[RecordError]) -> str:
    """An identifier label value (int or string), or "" with an error appended."""
    value = raw.get(source)
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        errors.append(RecordError(record, f"bad or missing {source!r}: {value!r}"))
        return ""
    return str(value)


def field_values(
    raw: dict[str, Any], fields: tuple[Field, ...], record: str, errors: list[RecordError]
) -> dict[Field, float]:
    """The fields that parse; an error is appended to errors for each one that does not."""
    out: dict[Field, float] = {}
    for f in fields:
        if f.source is None:
            out[f] = 1
            continue
        if f.source not in raw:
            errors.append(RecordError(record, f"missing {f.source!r}"))
            continue
        try:
            out[f] = f.conv(raw[f.source])
        except (TypeError, ValueError, OverflowError):
            errors.append(RecordError(record, f"bad {f.source!r}: {raw[f.source]!r}"))
    return out


def operation_rows(table: Table, conn_id: str, raw: dict[str, Any]) -> list[Row]:
    """Rows of a connection's "Operations"; RecordError if any operation is bad.

    Names that normalise to the same label are summed.
    """
    raw_ops = raw.get("Operations")
    if raw_ops is None:
        raw_ops = []
    if not isinstance(raw_ops, list):
        raise RecordError("operation", f"'Operations' is {type(raw_ops).__name__}, expected a list")
    operations: dict[str, dict[Field, float]] = {}
    for op in raw_ops:
        if not isinstance(op, dict):
            raise RecordError("operation", f"operation is {type(op).__name__}, expected an object")
        try:
            name = normalise_operation(op.get("Name"))
        except (TypeError, ValueError) as e:
            raise RecordError("operation", str(e)) from None
        errors: list[RecordError] = []
        values = field_values(op, table.fields, "operation", errors)
        if errors:
            raise errors[0]
        # Start from int 0 so integer fields stay exact.
        sums = operations.setdefault(name, dict.fromkeys(table.fields, 0))
        for f, value in values.items():
            sums[f] += value
    return [Row(table, (name,), (conn_id, name), values) for name, values in operations.items()]


def parse_records(protocol: str, section: dict[str, Any], kinds: tuple[RecordKind, ...]) -> Parsed:
    """Parse every record list of a section.

    Raises LayoutError if a list is not a list. A record without a usable key
    (or with a duplicate key) is skipped and counted as a parse error; a
    record with a key but a bad value is kept (see Record) and counted.
    """
    parsed = Parsed()
    seen: set[RecordKey] = set()
    for kind in kinds:
        raw_records = section.get(kind.source)
        if raw_records is None:
            raw_records = []
        if not isinstance(raw_records, list):
            raise LayoutError(
                f"{protocol.lower()} {kind.source} is {type(raw_records).__name__}, expected a list"
            )
        out = parsed.records.setdefault(kind.name, [])
        for raw in raw_records:
            try:
                key = kind.key(raw)
                if key in seen:
                    raise ValueError(f"duplicate record {key!r}")
            except (TypeError, ValueError) as e:
                parsed.count_error(kind.name)
                log.warning("Skipping an %s %s record: %s", protocol, kind.name, e)
                continue
            seen.add(key)
            node_id = raw.get("Node ID")
            if isinstance(node_id, (int, str)) and not isinstance(node_id, bool):
                parsed.node_ids.append(str(node_id))
            record = kind.parse(key, raw)
            if record.error is not None:
                parsed.count_error(record.error.record)
                parsed.keep_keys.add(key)
                log.warning("Could not parse %s %s %r (keeping its last counter values): %s",
                            protocol, kind.name, key, record.error)
            out.append(record)
    return parsed


# --- families ----------------------------------------------------------------

class Schema:
    """The families of one protocol, generated from its Count families and tables."""

    def __init__(self, protocol: str, prefix: str, counts: tuple[Count, ...],
                 tables: tuple[Table, ...]) -> None:
        self.protocol = protocol
        self.prefix = prefix
        self.counts = counts
        self.tables = tables
        self.aggregate_families, self.detail_families = self._build_specs()
        # Detail label sets that were duplicated in the previous scrape (to log
        # a change once instead of on every scrape).
        self._last_duplicates: frozenset[tuple[str, Labels]] = frozenset()

    def detail_name(self, table: Table, f: Field) -> str:
        return f"{self.prefix}{table.detail_prefix}_{f.name}"

    def _build_specs(self) -> tuple[tuple[FamilySpec, ...], tuple[FamilySpec, ...]]:
        aggregate: dict[str, FamilySpec] = {}
        for count in self.counts:
            name = self.prefix + count.name
            seeds: tuple[Labels, ...] = () if count.labels else ((),)
            aggregate[name] = FamilySpec(name, GAUGE, count.help, count.labels, seeds)
        detail: dict[str, FamilySpec] = {}
        for table in self.tables:
            for f in table.fields:
                if f.aggregate:
                    name = self.prefix + f.aggregate
                    seeds = tuple(s + f.label[1:] for s in table.seeds)
                    spec = aggregate.get(name)
                    if spec is None:
                        labels = table.aggregate_labels + f.label[:1]
                        aggregate[name] = FamilySpec(name, f.kind, f.help, labels, seeds)
                    else:
                        aggregate[name] = replace(spec, seeds=spec.seeds + seeds)
                name = self.detail_name(table, f)
                if name not in detail:
                    labels = table.detail_labels + f.label[:1]
                    detail[name] = FamilySpec(name, f.kind, f.help, labels)
        return tuple(aggregate.values()), tuple(detail.values())

    def families(self, parsed: Parsed, totals: RunningTotals, per_client: bool) -> list[Metric]:
        out = self._aggregate(parsed, totals)
        if per_client:
            out.extend(self._detail(parsed))
        return out

    def _aggregate(self, parsed: Parsed, totals: RunningTotals) -> list[Metric]:
        gauges: dict[str, dict[Labels, float]] = {}
        snapshots: FamilySnapshots = {}
        for record in parsed.all_records():
            for row in record.rows:
                for f, value in row.values.items():
                    if not f.aggregate:
                        continue
                    name = self.prefix + f.aggregate
                    labels = row.aggregate_labels + f.label[1:]
                    if f.kind == GAUGE:
                        target = gauges.setdefault(name, {})
                    elif record.error is None:
                        target = snapshots.setdefault(name, {}).setdefault(record.key, {})
                    else:
                        continue  # RunningTotals holds its last values (keep_keys)
                    target[labels] = target.get(labels, 0) + value

        values = totals.update(snapshots, parsed.keep_keys, identity=record_identity)
        values.update(gauges)
        for count in self.counts:
            name = self.prefix + count.name
            # Records that did not fully parse still count; one whose labels
            # did not parse (group None) cannot be placed in a group.
            by_group = Counter(r.group for r in parsed.of(count.record) if r.group is not None)
            groups = totals.remember_labels(name, by_group) if count.labels else set(by_group)
            values[name] = {g: float(by_group.get(g, 0)) for g in groups}

        out: list[Metric] = []
        for spec in self.aggregate_families:
            family = spec.new()
            family_values = values.get(spec.name, {})
            for labels in sorted(set(spec.seeds) | set(family_values)):
                family.add_metric(list(labels), family_values.get(labels, 0.0))
            out.append(family)
        return out

    def _detail(self, parsed: Parsed) -> list[Metric]:
        """Raw per-record values; a series disappears with its record.

        Records that did not fully parse have no detail series. Record keys
        include Key and Time, but detail labels carry only the IDs, so two
        live records can share a label set (an ID reused while the old record
        is still listed): the first one is exposed and the others are
        skipped, because Prometheus rejects duplicate series.
        """
        detail: dict[str, MetricFamily] = {spec.name: spec.new() for spec in self.detail_families}
        emitted: dict[str, set[Labels]] = {}
        duplicates: set[tuple[str, Labels]] = set()
        for record in parsed.all_records():
            if record.error is not None:
                continue
            for row in record.rows:
                for f, value in row.values.items():
                    name = self.detail_name(row.table, f)
                    labels = row.detail_labels + f.label[1:]
                    seen = emitted.setdefault(name, set())
                    if labels in seen:
                        duplicates.add((row.table.detail_prefix, row.detail_labels))
                        continue
                    seen.add(labels)
                    detail[name].add_metric(list(labels), value)
        current = frozenset(duplicates)
        if current and current != self._last_duplicates:
            log.warning(
                "Several live %s records share the same per-client labels; only the first is "
                "exposed in the detail metrics: %s",
                self.protocol,
                ", ".join(f"{kind} {labels}" for kind, labels in sorted(current)),
            )
        self._last_duplicates = current
        return list(detail.values())
