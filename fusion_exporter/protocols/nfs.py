"""NFS: the "nfs" section of the 3026.x status output.

Table-driven like smb.py, on the same machinery (protocols/common.py):

- connections feed the aggregate gauges and running totals (bytes, packets,
  operations) and the per-connection detail families;
- sessions, clients and GSS contexts are counted (by version, by auth flavor
  and state, by state) and, as per-client detail, exposed as info metrics.

Categorical label values (version, auth_flavor, state) are normalised to
lower-case snake case; a value that is missing, not a string, or empty
becomes "unknown". NFS operations are not pre-seeded (the set is large and
depends on the NFS version); every operation seen stays through the running
totals.
"""

from __future__ import annotations

from typing import Any

from prometheus_client.core import Metric

from fusion_exporter.protocols.common import (
    COUNTER,
    GAUGE,
    UNKNOWN,
    Count,
    Field,
    Parsed,
    Record,
    RecordError,
    RecordKind,
    Row,
    Schema,
    Table,
    category,
    field_values,
    ident_label,
    operation_fields,
    operation_rows,
    parse_records,
    text,
    to_int,
)
from fusion_exporter.status import LayoutError
from fusion_exporter.totals import RecordKey, RunningTotals

SECTION = "nfs"
REQUIRED = False
# Record kinds whose parse errors are counted (pre-seeded at 0, with "section").
ERROR_RECORDS = ("connection", "session", "client", "gss_context", "operation")

PREFIX = "fusion_nfs_"

CONNECTION_FIELDS = (
    Field("Sessions", "sessions", GAUGE, "NFS sessions on the connection", aggregate=None),
    Field("Outstanding ops", "outstanding_operations", GAUGE, "NFS operations in progress"),
    Field("RX bytes", "received_bytes", COUNTER, "Bytes received from NFS clients"),
    Field("TX bytes", "sent_bytes", COUNTER, "Bytes sent to NFS clients"),
    Field("RX packets", "received_packets", COUNTER, "Packets received from NFS clients"),
    Field("TX packets", "sent_packets", COUNTER, "Packets sent to NFS clients"),
)


def _info(help_text: str) -> tuple[Field, ...]:
    """The table of an info metric: a detail gauge = 1 per record."""
    return (Field(None, "info", GAUGE, help_text, aggregate=None),)


CONNECTIONS = Table(CONNECTION_FIELDS, "connection", (), ("connection_id", "client_address"))
OPERATIONS = Table(operation_fields("NFS"), "connection", ("operation",),
                   ("connection_id", "operation"), seeds=())
SESSION_INFO = Table(_info("NFS session (always 1), with its client and NFS version"),
                     "session", (), ("session_id", "client_id", "version"))
CLIENT_INFO = Table(
    _info("NFS client (always 1), with its owner (contains the client hostname), "
          "auth flavor, Kerberos principal and state"),
    "client", (), ("client_id", "client_owner", "auth_flavor", "principal", "state"))
GSS_CONTEXT_INFO = Table(_info("NFS RPCSEC_GSS context (always 1), with its principal and state"),
                         "gss_context", (), ("context_id", "username", "state"))

COUNTS = (
    Count("connections", "connection", "NFS connections"),
    Count("sessions", "session", "NFS sessions, by NFS version", ("version",)),
    Count("clients", "client", "NFS clients, by auth flavor and state", ("auth_flavor", "state")),
    Count("gss_contexts", "gss_context", "NFS RPCSEC_GSS contexts, by state", ("state",)),
)

SCHEMA = Schema("NFS", PREFIX, COUNTS,
                (CONNECTIONS, OPERATIONS, SESSION_INFO, CLIENT_INFO, GSS_CONTEXT_INFO))
AGGREGATE_FAMILIES = SCHEMA.aggregate_families
DETAIL_FAMILIES = SCHEMA.detail_families


# --- parsing -----------------------------------------------------------------

def _version(raw: dict[str, Any]) -> str:
    """"4.1" from Major Version 4 and Minor Version 1, else "unknown"."""
    try:
        return f"{to_int(raw.get('Major Version'))}.{to_int(raw.get('Minor Version'))}"
    except (TypeError, ValueError):
        return UNKNOWN


def _parse_connection(key: RecordKey, raw: dict[str, Any]) -> Record:
    errors: list[RecordError] = []
    conn_id = ident_label(raw, "Conn ID", "connection", errors)
    address = ident_label(raw, "Src Address", "connection", errors)
    rows = [Row(CONNECTIONS, (), (conn_id, address),
                field_values(raw, CONNECTION_FIELDS, "connection", errors))]
    try:
        rows.extend(operation_rows(OPERATIONS, conn_id, raw))
    except RecordError as e:
        errors.append(e)
    return Record(key, rows, error=errors[0] if errors else None)


def _parse_session(key: RecordKey, raw: dict[str, Any]) -> Record:
    errors: list[RecordError] = []
    version = _version(raw)
    labels = (ident_label(raw, "Session ID", "session", errors),
              ident_label(raw, "Client ID", "session", errors), version)
    rows = [Row(SESSION_INFO, (), labels, field_values(raw, SESSION_INFO.fields, "session", errors))]
    return Record(key, rows, (version,), errors[0] if errors else None)


def _parse_client(key: RecordKey, raw: dict[str, Any]) -> Record:
    errors: list[RecordError] = []
    flavor, state = category(raw.get("Auth Flavor")), category(raw.get("State"))
    labels = (ident_label(raw, "Client ID", "client", errors), text(raw.get("Client Owner")),
              flavor, text(raw.get("Principal")), state)
    rows = [Row(CLIENT_INFO, (), labels, field_values(raw, CLIENT_INFO.fields, "client", errors))]
    return Record(key, rows, (flavor, state), errors[0] if errors else None)


def _parse_gss_context(key: RecordKey, raw: dict[str, Any]) -> Record:
    errors: list[RecordError] = []
    state = category(raw.get("State"))
    labels = (ident_label(raw, "Context ID", "gss_context", errors), text(raw.get("Username")),
              state)
    rows = [Row(GSS_CONTEXT_INFO, (), labels,
                field_values(raw, GSS_CONTEXT_INFO.fields, "gss_context", errors))]
    return Record(key, rows, (state,), errors[0] if errors else None)


# Record key kinds start with "nfs-", so they never collide with SMB keys.
CONNECTION = RecordKind("connection", "connection", "nfs-connection", "Conn ID",
                        "Time of Connection", _parse_connection)
SESSION = RecordKind("session", "session", "nfs-session", "Session ID",
                     "Time of Session", _parse_session)
CLIENT = RecordKind("client", "client", "nfs-client", "Client ID",
                    "Time of Client", _parse_client)
GSS_CONTEXT = RecordKind("gss_context", "gss-context", "nfs-gss-context", "Context ID",
                         "Time of Context", _parse_gss_context)
KINDS = (CONNECTION, SESSION, CLIENT, GSS_CONTEXT)


def parse(section: Any) -> Parsed:
    if not isinstance(section, dict):
        raise LayoutError(f"nfs section is {type(section).__name__}, expected an object")
    return parse_records("NFS", section, KINDS)


def families(parsed: Parsed, totals: RunningTotals, per_client: bool) -> list[Metric]:
    return SCHEMA.families(parsed, totals, per_client)
