"""Protocol modules: one per top-level section of the status output.

The protocol module contract. Each module in PROTOCOLS exposes:

SECTION
    Name of its section in the 3026.x layout ("smb", "nfs").
REQUIRED
    True if a missing or malformed section fails the whole scrape. For an
    optional section the collector only drops that protocol's metrics, logs a
    warning and counts a parse error (record="section").
ERROR_RECORDS
    The ``record`` label values of this protocol's parse errors (record kinds
    and "operation"); the collector pre-seeds them at 0.
parse(section) -> Parsed
    Turn the section's JSON into a Parsed object. Raises
    fusion_exporter.status.LayoutError on structural problems (the section is
    not an object, a list key is not a list). Problems in a single record are
    not structural: the record is skipped or kept and counted in
    Parsed.errors. Parsed has at least:
      errors    dict record kind -> number of records that failed to parse
      node_ids  list of the Node IDs seen on records (str), possibly empty
families(parsed, totals, per_client) -> list of metric families
    Build this protocol's families. ``totals`` is this protocol's own
    fusion_exporter.totals.RunningTotals; it is updated once per successful
    scrape. Aggregate family names never contain "_connection_",
    "_session_", "_client_" or "_gss_context_"; per-client detail families
    (only when per_client is true) always contain one of them.

Adding a protocol = writing a module with this contract and listing it here.
The shared machinery (field tables, record keys, the record parser loop,
running totals and family builders) is in protocols/common.py.
"""

from fusion_exporter.protocols import nfs, smb

PROTOCOLS = (smb, nfs)
