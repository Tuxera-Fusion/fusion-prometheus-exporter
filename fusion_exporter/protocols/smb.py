"""SMB: the "smb" section of the status output (or the whole legacy output).

Fields are table-driven. Each table row maps one source field of a record to
a metric name; the aggregate family (fusion_smb_<aggregate>) and the
per-client detail family (fusion_smb_connection_<name> or
fusion_smb_session_<name>) are generated from the tables, and the record
parser iterates them. Adding a field is one table row. The machinery is
shared with the other protocols (protocols/common.py).
"""

from __future__ import annotations

from typing import Any

from prometheus_client.core import Metric

from fusion_exporter.protocols.common import (
    COUNTER,
    GAUGE,
    Count,
    Field,
    Parsed,
    Record,
    RecordError,
    RecordKind,
    Row,
    Schema,
    Table,
    field_values,
    ident_label,
    operation_fields,
    operation_rows,
    parse_records,
)
from fusion_exporter.status import LayoutError
from fusion_exporter.totals import RecordKey, RunningTotals

SECTION = "smb"
REQUIRED = True
# Record kinds whose parse errors are counted (pre-seeded at 0).
ERROR_RECORDS = ("connection", "session", "operation")

PREFIX = "fusion_smb_"

KNOWN_OPERATIONS = (
    "open", "close", "read", "write", "flush", "lock",
    "set_info", "query_directory", "query_info", "unclassified",
)

PROTECTION_HELP = (
    "Packets received in SMB sessions, by protection "
    "(each packet is counted once: plain, signed or encrypted)"
)

CONNECTION_FIELDS = (
    Field("Opens", "open_handles", GAUGE, "Open file handles"),
    Field("Sessions", "sessions", GAUGE, "SMB sessions on the connection", aggregate=None),
    Field("Outstanding ops", "outstanding_operations", GAUGE, "SMB operations in progress"),
    Field("SMB2 Credits", "credits", GAUGE, "SMB2 credits granted to clients"),
    Field("RX bytes", "received_bytes", COUNTER, "Bytes received from clients"),
    Field("TX bytes", "sent_bytes", COUNTER, "Bytes sent to clients"),
    Field("RX packets", "received_packets", COUNTER, "Packets received from clients"),
    Field("TX packets", "sent_packets", COUNTER, "Packets sent to clients"),
)

OPERATION_FIELDS = operation_fields("SMB")

SESSION_FIELDS = (
    Field("Opens", "open_handles", GAUGE, "Open file handles in the session", aggregate=None),
    Field("Rx plain pkts", "received_packets", COUNTER, PROTECTION_HELP,
          aggregate="received_packets_by_protection", label=("protection", "plain")),
    Field("Rx signed pkts", "received_packets", COUNTER, PROTECTION_HELP,
          aggregate="received_packets_by_protection", label=("protection", "signed")),
    Field("Rx encrypted pkts", "received_packets", COUNTER, PROTECTION_HELP,
          aggregate="received_packets_by_protection", label=("protection", "encrypted")),
)

CONNECTIONS = Table(CONNECTION_FIELDS, "connection", (),
                    ("connection_id", "client_address", "dialect"))
OPERATIONS = Table(OPERATION_FIELDS, "connection", ("operation",),
                   ("connection_id", "operation"), tuple((op,) for op in KNOWN_OPERATIONS))
SESSIONS = Table(SESSION_FIELDS, "session", (), ("session_id", "username"))

COUNTS = (
    Count("connections", "connection", "SMB connections, by dialect and transport",
          ("dialect", "transport")),
    Count("sessions", "session", "SMB sessions"),
)

SCHEMA = Schema("SMB", PREFIX, COUNTS, (CONNECTIONS, OPERATIONS, SESSIONS))
AGGREGATE_FAMILIES = SCHEMA.aggregate_families
DETAIL_FAMILIES = SCHEMA.detail_families


# --- parsing -----------------------------------------------------------------

def _parse_connection(key: RecordKey, raw: dict[str, Any]) -> Record:
    errors: list[RecordError] = []
    conn_id = ident_label(raw, "Conn ID", "connection", errors)
    address = ident_label(raw, "Src Address", "connection", errors)
    before_group = len(errors)
    dialect = ident_label(raw, "Dialect", "connection", errors)
    # Not every release reports the transport.
    transport = ("unknown" if raw.get("Transport") is None
                 else ident_label(raw, "Transport", "connection", errors))
    group = (dialect, transport) if len(errors) == before_group else None
    rows = [Row(CONNECTIONS, (), (conn_id, address, dialect),
                field_values(raw, CONNECTION_FIELDS, "connection", errors))]
    try:
        rows.extend(operation_rows(OPERATIONS, conn_id, raw))
    except RecordError as e:
        errors.append(e)
    return Record(key, rows, group, errors[0] if errors else None)


def _parse_session(key: RecordKey, raw: dict[str, Any]) -> Record:
    errors: list[RecordError] = []
    labels = (ident_label(raw, "Session ID", "session", errors),
              ident_label(raw, "Username", "session", errors))
    rows = [Row(SESSIONS, (), labels, field_values(raw, SESSION_FIELDS, "session", errors))]
    return Record(key, rows, error=errors[0] if errors else None)


CONNECTION = RecordKind("connection", "connection", "connection", "Conn ID",
                        "Time of Connection", _parse_connection)
SESSION = RecordKind("session", "session", "session", "Session ID",
                     "Time of Session", _parse_session)
KINDS = (CONNECTION, SESSION)


def parse(section: Any) -> Parsed:
    if not isinstance(section, dict):
        raise LayoutError(f"smb section is {type(section).__name__}, expected an object")
    if "connection" not in section and "session" not in section:
        raise LayoutError(
            f"smb section has no 'connection' or 'session' list (keys: {sorted(section)})"
        )
    return parse_records("SMB", section, KINDS)


def families(parsed: Parsed, totals: RunningTotals, per_client: bool) -> list[Metric]:
    return SCHEMA.families(parsed, totals, per_client)
