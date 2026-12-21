"""Running totals: monotonic aggregate counters built from per-record counters.

The status tool reports cumulative counters per connection and per session.
Those records come and go, and their counters restart when a record is
replaced, so a plain sum over the live records would go up and down. A
RunningTotals keeps, per counter family and label tuple, the sum of

- the increments of records that have gone (``retired``), plus
- the increments of the live records since they were first seen.

Rules:

1. Records are identified by a key built by the protocol module.
2. At the first update after start every live record is a baseline: it is
   stored but contributes 0, so each total starts at 0 after an exporter
   restart. Records first seen later contribute their full value.
3. A record absent from an update (and not in ``keep_keys``) is retired: its
   last values minus its baseline are added to ``retired``.
4. If any value of a record decreased, the record was reset: its previous
   values are retired and it is treated as new (no baseline).
5. A record in ``keep_keys`` (present, but its values did not parse) keeps its
   last values unchanged.
6. Key changes: the protocol module may pass ``identity``, a looser identity
   of a key (for SMB: the key without its "Time of ..." part). If exactly one
   key with a given identity vanished and exactly one key with the same
   identity appeared in the same update, the record is taken to be the same
   one under a new key (for example a time string rendered differently) and
   keeps its values and baseline. If its values decreased, rule 4 still
   treats it as a reset, so a real replacement is counted as one. Without
   this, a key change would retire every record and re-add its full value,
   adding the lifetime of every live record to the totals at once.

Arithmetic is exact: integer values stay Python ints and float values are
summed as Fractions, converted to float only in the result. Float addition
is not associative, so summing the same increments in a different order
(records retire and the order of the sum changes) could otherwise return a
total one rounding step lower than the previous one, which Prometheus reads
as a counter reset. With exact sums a total never decreases.

Known limitation: increments after a record's last update, and records that
appear and disappear between two updates, are not counted.
"""

from __future__ import annotations

from collections.abc import Collection, Hashable, Iterable
from fractions import Fraction
from typing import Callable, Optional, Union

Labels = tuple[str, ...]
RecordKey = Hashable
# family -> label tuple -> value
FamilyValues = dict[str, dict[Labels, float]]
# family -> record key -> label tuple -> value
FamilySnapshots = dict[str, dict[RecordKey, dict[Labels, float]]]
Identity = Callable[[RecordKey], Optional[Hashable]]

Exact = Union[int, Fraction]
ExactValues = dict[str, dict[Labels, Exact]]


class RunningTotals:
    def __init__(self) -> None:
        self.retired: ExactValues = {}
        self.last_seen: dict[RecordKey, FamilyValues] = {}
        self.baseline: dict[RecordKey, FamilyValues] = {}
        self.baseline_done = False
        # Records live at the baseline update whose values did not parse yet:
        # they become baselines when they first parse.
        self._baseline_pending: set[RecordKey] = set()
        self._seen_labels: dict[str, set[Labels]] = {}

    def update(
        self,
        family_snapshots: FamilySnapshots,
        keep_keys: Collection[RecordKey] = (),
        identity: Identity | None = None,
    ) -> FamilyValues:
        """Apply one successful scrape and return the totals for every family."""
        current = _by_record(family_snapshots)
        keep = set(keep_keys) - set(current)
        first = not self.baseline_done

        if identity is not None:
            self._follow_key_changes(set(current) | keep, identity)

        for key in [k for k in self.last_seen if k not in current and k not in keep]:
            self._retire(key)

        for key, values in current.items():
            old = self.last_seen.get(key)
            if old is not None and _decreased(old, values):
                self._retire(key)
                old = None
            if old is None:
                if first or key in self._baseline_pending:
                    self.baseline[key] = _copy(values)
                self.last_seen[key] = _copy(values)
            else:
                # Merge, so a value missing from this snapshot keeps its last
                # value instead of dropping out of the total.
                for family, labels_values in values.items():
                    old.setdefault(family, {}).update(labels_values)

        if first:
            self._baseline_pending = keep - set(self.last_seen)
        else:
            self._baseline_pending &= keep
        self.baseline_done = True
        return self.totals()

    def totals(self) -> FamilyValues:
        """retired + sum over live records of (value - baseline), as floats."""
        exact: ExactValues = {family: dict(lv) for family, lv in self.retired.items()}
        for key, values in self.last_seen.items():
            _add_increments(exact, values, self.baseline.get(key, {}))
        return {
            family: {labels: float(value) for labels, value in labels_values.items()}
            for family, labels_values in exact.items()
        }

    def remember_labels(self, family: str, labels: Iterable[Labels]) -> set[Labels]:
        """Record label tuples seen for a family; return all seen since start.

        Lets a gauge keep a series at 0 once its labels have been seen.
        """
        seen = self._seen_labels.setdefault(family, set())
        seen.update(labels)
        return set(seen)

    def _follow_key_changes(self, present: set[RecordKey], identity: Identity) -> None:
        """Rule 6: move a record whose key changed (same identity) to its new key."""
        vanished: dict[Hashable, list[RecordKey]] = {}
        for key in self.last_seen:
            if key not in present:
                ident = identity(key)
                if ident is not None:
                    vanished.setdefault(ident, []).append(key)
        if not vanished:
            return
        appeared: dict[Hashable, list[RecordKey]] = {}
        for key in present:
            if key not in self.last_seen:
                ident = identity(key)
                if ident in vanished:
                    appeared.setdefault(ident, []).append(key)
        for ident, new_keys in appeared.items():
            old_keys = vanished[ident]
            if len(old_keys) == 1 and len(new_keys) == 1:
                self._rename(old_keys[0], new_keys[0])

    def _rename(self, old: RecordKey, new: RecordKey) -> None:
        self.last_seen[new] = self.last_seen.pop(old)
        if old in self.baseline:
            self.baseline[new] = self.baseline.pop(old)
        if old in self._baseline_pending:
            self._baseline_pending.discard(old)
            self._baseline_pending.add(new)

    def _retire(self, key: RecordKey) -> None:
        last = self.last_seen.pop(key)
        base = self.baseline.pop(key, {})
        _add_increments(self.retired, last, base)


def _by_record(family_snapshots: FamilySnapshots) -> dict[RecordKey, FamilyValues]:
    """Pivot {family: {key: values}} to {key: {family: values}}."""
    out: dict[RecordKey, FamilyValues] = {}
    for family, records in family_snapshots.items():
        for key, labels_values in records.items():
            out.setdefault(key, {})[family] = dict(labels_values)
    return out


def _decreased(old: FamilyValues, new: FamilyValues) -> bool:
    for family, labels_values in new.items():
        previous = old.get(family, {})
        for labels, value in labels_values.items():
            if labels in previous and value < previous[labels]:
                return True
    return False


def _exact(value: float) -> Exact:
    # bool is excluded by the parsers; an int is already exact.
    return value if isinstance(value, int) else Fraction(value)


def _add_increments(out: ExactValues, values: FamilyValues, base: FamilyValues) -> None:
    for family, labels_values in values.items():
        target = out.setdefault(family, {})
        family_base = base.get(family, {})
        for labels, value in labels_values.items():
            increment = _exact(value) - _exact(family_base.get(labels, 0))
            target[labels] = target.get(labels, 0) + increment


def _copy(values: FamilyValues) -> FamilyValues:
    return {family: dict(labels_values) for family, labels_values in values.items()}
