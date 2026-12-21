# fusion-prometheus-exporter

A Prometheus exporter for **Tuxera Fusion** (Fusion File Share by Tuxera, formerly Fusion SMB). It runs Fusion's
built-in status tool (`tfusion-status`, or `tsmb-status` on older releases), turns its JSON statistics into
Prometheus metrics and serves them on `/metrics` (port 9756). A ready-made Grafana dashboard is included.

Fusion serves SMB and NFS. The exporter reports:

- **SMB** — connections by dialect and transport, sessions, open handles, outstanding operations, credits,
  bytes and packets received and sent, per-operation counts, time and data bytes, and received packets by
  protection (plain, signed, encrypted). Per-connection and per-session detail is available as an opt-in.
- **NFS** — connections, sessions by NFS version, clients by authentication flavor and state, GSS contexts by
  state, outstanding operations, bytes and packets received and sent, and per-operation counts, time and data
  bytes. Per-connection, per-client, per-session and per-GSS-context detail is available as an opt-in.
- **The exporter itself** — scrape success and duration, parse errors, version, and the Fusion node ID.

Starting with 2.0.0 the project, command, service, configuration and metric names changed. If you run 1.x, read
[Upgrading from 1.x](#upgrading-from-1x) and the mapping table in [CHANGELOG.md](CHANGELOG.md).

### Supported Fusion releases

| Release | Status tool | JSON layout |
|---|---|---|
| Fusion SMB up to 2025.x | `tsmb-status` | `{"connection": [...], "session": [...]}` (SMB only) |
| Fusion File Share by Tuxera 3026.x and later | `tfusion-status` | `{"smb": {"connection": [...], "session": [...]}, "nfs": {...}}` |

With the default `status_bin: auto` the exporter runs whichever tool is installed (`tfusion-status` is tried
first) and reads either layout. Metric names and labels are the same on both releases; the NFS metrics appear
only with the 3026.x layout (see [NFS](#nfs) for an output without an `nfs` section).

---

## Requirements

- Linux with systemd, and Python 3.9 or later as `/usr/bin/python3`. The packages are built for Ubuntu 22.04,
  24.04 and 26.04, Debian 12 and 13, and RHEL, Rocky Linux and AlmaLinux 9 and 10. RHEL 8 and its rebuilds are
  not supported (their `/usr/bin/python3` is 3.6).
- `tfusion-status` or `tsmb-status` installed on the node
- **root**: the status tool creates its sockets in Fusion's runstate directory (`runstate_dir`: `/var/lib/tsmb`
  or `/var/lib/tfusion`, depending on the release and configuration; the unit allows both), which is owned by
  root with mode `drwxr-xr-x`. See [Security](#security).
- Prometheus 2.x or later, and Grafana 10 or later for the dashboard
- pip (`python3-pip`) and access to PyPI, only for [installing without packages](#installing-without-packages)

Runtime dependencies (`prometheus_client` 0.19 or later, `PyYAML` 5.4 or later) live next to the exporter, not
in the system Python. The packages bundle pinned, pure-Python copies, so they need neither pip nor the
distribution's `python3-yaml` or `python3-prometheus-client`; a manual installation fetches them from PyPI.

---

## Installation

Install the exporter on **every Fusion node** (the status tool only reports the local node; see
[Prometheus configuration](#prometheus-configuration)). Install from the packages where you can; the manual
installation uses the same layout.

| Path | Contents |
|---|---|
| `/usr/lib/fusion-exporter/` | the `fusion_exporter` package and its Python dependencies (a `pip install --target` tree) |
| `/usr/bin/fusion-exporter` | a small launcher (`packaging/fusion-exporter`) that runs `/usr/bin/python3 -I` with that tree on the path |
| `/usr/lib/systemd/system/fusion-exporter.service` | the systemd unit (a manual installation puts it in `/etc/systemd/system/`) |
| `/etc/fusion-exporter/config.yml` | the configuration |
| `/usr/share/fusion-exporter/` | `config.yml.example` and the Grafana dashboard `fusion-dashboard.json` (packages only) |

### Installing from packages

Every [release](https://github.com/Tuxera-Fusion/fusion-prometheus-exporter/releases) has a `.deb` package for
Debian and Ubuntu, an `.rpm` package for RHEL, Rocky Linux and AlmaLinux, and a `SHA256SUMS` file. Both
packages are named `fusion-prometheus-exporter`, contain only Python code and fit every architecture (`all` /
`noarch`). They are not signed: check the checksum, and the build provenance attestation, which shows that the
file was built from this project's repository by its release workflow.

```bash
VERSION=2.0.1
URL=https://github.com/Tuxera-Fusion/fusion-prometheus-exporter/releases/download/v$VERSION
curl -fLO "$URL/SHA256SUMS"
curl -fLO "$URL/fusion-prometheus-exporter_${VERSION}-1_all.deb"       # Debian, Ubuntu
curl -fLO "$URL/fusion-prometheus-exporter-${VERSION}-1.noarch.rpm"    # RHEL, Rocky Linux, AlmaLinux

sha256sum -c --ignore-missing SHA256SUMS
gh attestation verify fusion-prometheus-exporter_${VERSION}-1_all.deb \
    --repo Tuxera-Fusion/fusion-prometheus-exporter \
    --signer-workflow Tuxera-Fusion/fusion-prometheus-exporter/.github/workflows/release.yml
gh attestation verify fusion-prometheus-exporter-${VERSION}-1.noarch.rpm \
    --repo Tuxera-Fusion/fusion-prometheus-exporter \
    --signer-workflow Tuxera-Fusion/fusion-prometheus-exporter/.github/workflows/release.yml
```

`gh attestation verify` needs the [GitHub CLI](https://cli.github.com/) (logged in with `gh auth login`) and
can run on any machine, so you can verify the files before you copy them to nodes without it. Then install the
package on each node. The `./` makes apt and dnf read the argument as a file; both install the `python3`
dependency from the distribution if it is missing.

```bash
sudo apt install ./fusion-prometheus-exporter_${VERSION}-1_all.deb       # Debian, Ubuntu
sudo dnf install ./fusion-prometheus-exporter-${VERSION}-1.noarch.rpm    # RHEL, Rocky Linux, AlmaLinux
```

The package does **not** start the exporter: it runs as root and opens port 9756, so restrict access first (see
[Security](#security)). Review `/etc/fusion-exporter/config.yml` (the defaults suit most nodes; see
[Configuration](#configuration)), then enable and check it:

```bash
sudo systemctl enable --now fusion-exporter

fusion-exporter --version
curl -s http://localhost:9756/metrics | grep fusion_exporter_scrape_success
```

Besides installing its files, the package:

- on the first installation, reloads systemd and prints the command that enables the service. If
  `/usr/lib/fusion-exporter` already exists (a manual installation), it moves that directory to
  `/usr/lib/fusion-exporter.pre-package` and says so; delete it once the package works. See
  [Switching from a manual install to the package](#switching-from-a-manual-install-to-the-package). If that
  first installation then fails, dpkg moves the directory back; rpm cannot, so after a failed `dnf install`
  move `/usr/lib/fusion-exporter.pre-package` back to `/usr/lib/fusion-exporter` yourself if the manual
  installation is still in use.
- warns, without failing, when `/etc/systemd/system/fusion-exporter.service` exists (a unit file there overrides
  the packaged one) and when 1.x is still installed (`tsmb_exporter`, which also uses port 9756; see
  [Upgrading from 1.x](#upgrading-from-1x)).
- compiles the Python bytecode when it is installed and deletes it when it is removed, so removal leaves no
  bytecode behind (the configuration is handled as described in [Removing the package](#removing-the-package)).
- on an upgrade, restarts the exporter if it is running (`systemctl try-restart`), and otherwise leaves the
  service as it is: an upgrade never enables, starts or stops it.
- on removal, stops and disables the service.

**Configuration file:** `/etc/fusion-exporter/config.yml` is a configuration file of the package (a dpkg
conffile, rpm `%config(noreplace)`), so upgrades keep your changes. As installed, it lists every setting
commented out with its default; remove the `#` in front of a setting to change it. The annotated reference
for the installed version is `/usr/share/fusion-exporter/config.yml.example`; compare your file with it after an
upgrade. The packaged `config.yml` itself changes only rarely and on purpose (the CHANGELOG says so). Only an
upgrade to such a release makes dpkg ask about your edited file (non-interactive runs:
`apt install -o Dpkg::Options::=--force-confold ...` keeps yours and writes the new one as
`config.yml.dpkg-dist`) or rpm write the new one as `config.yml.rpmnew`.

**Unit changes:** do not edit `/usr/lib/systemd/system/fusion-exporter.service`, which every upgrade replaces.
Put changes in a drop-in with `sudo systemctl edit fusion-exporter`, which upgrades keep. Settings such as
`ReadWritePaths=` and `Environment=` in a drop-in add to the unit's. On a merged-/usr system such as Ubuntu 22.04,
systemd may show the unit as `/lib/systemd/system/fusion-exporter.service`, which is the same file; `dpkg -S`
knows it only by its `/usr/lib` path.

**Updating:** download and verify the newer release as above and install it the same way (`sudo apt install
./<file>.deb`, `sudo dnf install ./<file>.rpm`). The exporter is restarted if it was running; the configuration
and drop-ins are kept.

### Removing the package

```bash
sudo apt remove fusion-prometheus-exporter    # Debian, Ubuntu: keeps /etc/fusion-exporter/config.yml
sudo apt purge fusion-prometheus-exporter     # Debian, Ubuntu: also deletes /etc/fusion-exporter
sudo dnf remove fusion-prometheus-exporter    # RHEL family: a changed config.yml is kept as config.yml.rpmsave
```

Removal stops and disables the service and deletes the program, the unit and `/usr/share/fusion-exporter`.
Drop-ins you created in `/etc/systemd/system/fusion-exporter.service.d/` and a leftover
`/usr/lib/fusion-exporter.pre-package` are not the package's; delete them by hand. A leftover
`/usr/lib/fusion-exporter.pre-package` is also the copy of a manual installation that the first package
installation moved aside (see above).

### Installing without packages

For a distribution without packages, or to run a checkout that is not released. This needs pip
(`sudo apt install python3-pip` or `sudo dnf install python3-pip`) and access to PyPI on the node.

```bash
git clone https://github.com/Tuxera-Fusion/fusion-prometheus-exporter.git
cd fusion-prometheus-exporter

# Build the package as your own user (not root), from a clean tree: setuptools keeps
# build/ between builds, and a stale build/ would package modules removed upstream.
rm -rf build dist *.egg-info
python3 -m pip wheel --no-deps --wheel-dir dist .

# Code and dependencies into their own directory, as root (needs access to PyPI).
sudo python3 -m pip install --target /usr/lib/fusion-exporter dist/fusion_prometheus_exporter-*.whl
sudo install -m 0755 packaging/fusion-exporter /usr/bin/

# Configuration (root-owned; an existing file is kept) and the service.
sudo install -d -m 0755 /etc/fusion-exporter
[ -e /etc/fusion-exporter/config.yml ] || sudo install -m 0644 config.yml.example /etc/fusion-exporter/config.yml
sudo install -m 0644 fusion-exporter.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now fusion-exporter

# Check
fusion-exporter --version
curl -s http://localhost:9756/metrics | grep fusion_exporter_scrape_success
```

Do not install with a system-wide `pip install` (refused on Ubuntu 24.04 and Debian 12, PEP 668) or into a
virtual environment (`python3-venv` is often missing on servers): `pip install --target` works everywhere and
keeps the exporter's dependencies apart from the system's. The launcher runs Python with `-I`, so
`PYTHONPATH`, the user site directory and the current directory are ignored when it runs as root.

**Updating** an installation made this way: update the checkout (`git pull`), repeat the build commands
(including `rm -rf build dist *.egg-info`), run `sudo rm -rf /usr/lib/fusion-exporter`, repeat the two install
commands for the code and the launcher, then `sudo systemctl restart fusion-exporter`. Compare
`/etc/fusion-exporter/config.yml` and `/etc/systemd/system/fusion-exporter.service` with the new
`config.yml.example` and `fusion-exporter.service` and copy over what changed.

### Switching from a manual install to the package

For a node installed as in [Installing without packages](#installing-without-packages). Do these steps in order;
the exporter is down from step 1 until step 7.

1. Stop and disable the manual service: `sudo systemctl disable --now fusion-exporter`
2. Keep your unit changes: `systemctl cat fusion-exporter` shows the unit file and any drop-ins. Compare the
   unit file (`/etc/systemd/system/fusion-exporter.service`) with the `fusion-exporter.service` of the version
   you installed, and move every line you changed or added (for example `ReadWritePaths=` or `Environment=`) to a
   drop-in with `sudo systemctl edit fusion-exporter`. Drop-ins that already exist in
   `/etc/systemd/system/fusion-exporter.service.d/` are kept and apply to the packaged unit.
3. Remove the manual unit, which would override the packaged one:
   `sudo rm -f /etc/systemd/system/fusion-exporter.service`
4. Remove the manual program: `sudo rm -rf /usr/lib/fusion-exporter /usr/bin/fusion-exporter`
5. `sudo systemctl daemon-reload`
6. Install the package (download and verify it as in [Installing from packages](#installing-from-packages)),
   keeping your configuration file:
   - Debian, Ubuntu:
     `sudo apt install -o Dpkg::Options::=--force-confold ./fusion-prometheus-exporter_${VERSION}-1_all.deb`.
     Without `--force-confold`, dpkg asks whether to replace your `/etc/fusion-exporter/config.yml` with the
     packaged file when the two differ. With it, dpkg keeps your file and, if the two differ, writes the
     packaged one (every setting commented out, at its default) as `/etc/fusion-exporter/config.yml.dpkg-dist`:
     compare the two (`diff /etc/fusion-exporter/config.yml /etc/fusion-exporter/config.yml.dpkg-dist`), copy
     over what you want, then delete the `.dpkg-dist` file.
   - RHEL, Rocky Linux, AlmaLinux: `sudo dnf install ./fusion-prometheus-exporter-${VERSION}-1.noarch.rpm`.
     rpm keeps your `config.yml` and writes the packaged file (every setting commented out, at its default) as
     `/etc/fusion-exporter/config.yml.rpmnew`: compare the two
     (`diff /etc/fusion-exporter/config.yml /etc/fusion-exporter/config.yml.rpmnew`), copy over what you want,
     then delete the `.rpmnew` file.
7. Start it: `sudo systemctl enable --now fusion-exporter`, and check it as in
   [Installing from packages](#installing-from-packages).

If you skip step 4, the package moves the old `/usr/lib/fusion-exporter` to `/usr/lib/fusion-exporter.pre-package`
and replaces the launcher; if you skip step 3, it warns that the manual unit overrides the packaged one. Then,
before step 7, delete `/etc/systemd/system/fusion-exporter.service` and run `sudo systemctl daemon-reload` (steps
3 and 5), and delete `/usr/lib/fusion-exporter.pre-package` once the package works.

### Fusion upgrades

Restart the exporter after every Fusion upgrade that creates a new runstate directory. systemd applies
`ReadWritePaths` when the service starts, so a directory that did not exist then stays read-only for the
exporter, and every scrape fails until the restart. If the Fusion configuration sets a different
`runstate_dir`, add it to `ReadWritePaths` with a drop-in (`sudo systemctl edit fusion-exporter`; see step 7 of
[Upgrading from 1.x](#upgrading-from-1x) for an example).

---

## Upgrading from 1.x

2.0.0 is a clean break: new command, service, configuration path, configuration keys, environment variables and
metric names, with no compatibility layer. Do these steps in order on every node:

1. Note what you changed in the 1.x unit: `systemctl cat tsmb_exporter` shows the unit and any drop-in
   (`/etc/systemd/system/tsmb_exporter.service.d/`). Write down custom `ReadWritePaths=` (for example a
   `runstate_dir` you added, as the 1.x README advised) and `Environment=` / `EnvironmentFile=` lines; they are
   re-applied in step 7.
2. Stop and disable the 1.x service: `sudo systemctl disable --now tsmb_exporter`
3. Remove its unit, drop-ins and script:
   `sudo rm -rf /etc/systemd/system/tsmb_exporter.service /etc/systemd/system/tsmb_exporter.service.d /usr/local/bin/tsmb_exporter.py`,
   then `sudo systemctl daemon-reload`
4. Install 2.0, **before** you move the configuration (step 5), and do not start it yet:
   - **From the package** (recommended): download, verify and install it as in
     [Installing from packages](#installing-from-packages), without the `systemctl enable` step. The package
     installs a default `/etc/fusion-exporter/config.yml`, which step 5 replaces. Until step 5 has removed
     `/etc/tsmb_exporter`, the package warns that 1.x is still installed.
   - **Without packages:** run the build commands and the two install commands for the code and the launcher
     from [Installing without packages](#installing-without-packages), then
     `sudo install -d -m 0755 /etc/fusion-exporter`,
     `sudo install -m 0644 fusion-exporter.service /etc/systemd/system/` and `sudo systemctl daemon-reload`.
     Do not copy `config.yml.example` (step 5 says when you need it).
5. Move the 1.x configuration over the new file and rename the keys:
   `sudo mv /etc/tsmb_exporter/config.yml /etc/fusion-exporter/config.yml`,
   then in that file rename `tsmb_status_bin` to `status_bin` and `tsmb_status_args` to `status_args`.
   **Change `scrape_timeout_seconds: 10` to `8`** (or delete the line): the 1.x example file set it to 10
   explicitly, which equals Prometheus' default `scrape_timeout`, so a hanging status tool would make Prometheus
   give up first and record `up 0` instead of `fusion_exporter_scrape_success 0`. Compare the file with
   `config.yml.example` (with the package: `/usr/share/fusion-exporter/config.yml.example`;
   `per_client_metrics` is new). Remove the empty `/etc/tsmb_exporter` directory; 2.0 warns while
   `/etc/tsmb_exporter/config.yml` exists. Installing the package first means nothing asks about this file
   now, and package upgrades keep it as your configuration. Only an upgrade to a release that changes the
   packaged `config.yml` (rare, and noted in the CHANGELOG) makes dpkg ask about it or rpm write
   `config.yml.rpmnew` next to it. **Without a 1.x configuration file,** keep the package's default file, or
   without packages install the example:
   `sudo install -m 0644 config.yml.example /etc/fusion-exporter/config.yml`. The unit needs the file (see
   [Configuration](#configuration)).
6. Rename environment variables: `TSMB_EXPORTER_TSMB_STATUS_BIN` becomes `FUSION_EXPORTER_STATUS_BIN`,
   `TSMB_EXPORTER_TSMB_STATUS_ARGS` becomes `FUSION_EXPORTER_STATUS_ARGS`, and every other `TSMB_EXPORTER_*`
   becomes `FUSION_EXPORTER_*`. 2.0 ignores the old names and logs a warning naming the replacement, but only
   for variables that reach the new service, so settings that lived in the removed 1.x unit are lost silently.
7. Re-apply the unit settings from step 1 with `sudo systemctl edit fusion-exporter` (a drop-in), using the new
   variable names, for example:

   ```ini
   [Service]
   ReadWritePaths=/srv/fusion/run
   Environment=FUSION_EXPORTER_LOG_LEVEL=debug
   ```

   Then start it: `sudo systemctl enable --now fusion-exporter`, and check it as in
   [Installing from packages](#installing-from-packages).
8. Update dashboards, recording rules and alerts with the mapping table in [CHANGELOG.md](CHANGELOG.md)
   (for example `tsmb_scrape_success` is now `fusion_exporter_scrape_success`), and import the new dashboard
   (`grafana/fusion-dashboard.json`, or `/usr/share/fusion-exporter/fusion-dashboard.json` with the package).

---

## Configuration

`/etc/fusion-exporter/config.yml` (another path with `--config PATH`). If the default file is missing the
exporter logs a warning and uses the defaults; a file given with `--config` must exist. The systemd unit passes
`--config /etc/fusion-exporter/config.yml`, so under the service that file must exist (it may be empty or fully
commented out); if it is missing the service fails with exit code 2. A file that is not
valid YAML, or not a mapping, stops the exporter. Unknown keys are reported in one warning. The annotated
[`config.yml.example`](config.yml.example) describes every key; the packages install it as
`/usr/share/fusion-exporter/config.yml.example`.

| Key | Default | Environment variable | Meaning |
|---|---|---|---|
| `status_bin` | `auto` | `FUSION_EXPORTER_STATUS_BIN` | Status tool. `auto` tries `tfusion-status`, then `tsmb-status`, on PATH. A bare `tfusion-status` / `tsmb-status` is tried first, then the other name. An absolute path (or any other value, such as `sudo`) is run as given. |
| `status_args` | `["stats", "--format", "json"]` | `FUSION_EXPORTER_STATUS_ARGS` (JSON array) | Arguments for the status tool. |
| `listen_address` | `0.0.0.0:9756` | `FUSION_EXPORTER_LISTEN_ADDRESS` | `host:port`, `[ipv6]:port` or `:port` (all IPv4 addresses, the same as `0.0.0.0:port`; use `[::]:port` for IPv6). |
| `scrape_timeout_seconds` | `8` | `FUSION_EXPORTER_SCRAPE_TIMEOUT_SECONDS` | Kill the status tool and report a failed scrape after this many seconds. Must be **below** the Prometheus job's `scrape_timeout` (10 s by default). |
| `per_client_metrics` | `false` | `FUSION_EXPORTER_PER_CLIENT_METRICS` (`true`/`false`, `1`/`0`, `yes`/`no`) | Also export per-connection, per-session and (NFS) per-client and per-GSS-context series. See [Security](#security). |
| `log_level` | `info` | `FUSION_EXPORTER_LOG_LEVEL` | `debug`, `info`, `warning` or `error`. |

Environment variables override the file; an empty variable counts as unset. An invalid value stops the
exporter with exit code 2 and one line naming the key, the value and the expected form.

`fusion-exporter --version` prints the version.

---

## Prometheus configuration

```yaml
scrape_configs:
  - job_name: fusion
    scrape_interval: 15s
    scrape_timeout: 10s   # keep it above the exporter's scrape_timeout_seconds (8)
    static_configs:
      - targets:
          - 'node-01:9756'
          - 'node-02:9756'
          - 'node-03:9756'
```

> **One target per node — never the cluster VIP.** The status tool talks to the local Fusion server over local
> IPC and reports only that node's connections and sessions. Run one exporter on every node and scrape each node
> by its own management address or hostname. A VIP floats between nodes, so scraping it gives you whichever node
> holds it at the time and nothing from the others.

If a scrape takes longer than the Prometheus `scrape_timeout`, Prometheus drops it and records `up 0`; keeping
the exporter's timeout lower means you still receive `fusion_exporter_scrape_success 0` and can tell a slow
or hanging status tool from an exporter that is down.

---

## Metrics reference

All SMB aggregates are emitted on every successful scrape, also with zero connections; the NFS aggregates on
every successful scrape whose output has an `nfs` section. There is no `node_id` label: every exporter reports
only its own node, so use the `instance` label (or join with `fusion_node_info`).

Counters marked *running total* are kept by the exporter: it adds up what it observes from the status tool's
per-connection and per-session counters, so they do not fall when a client disconnects or when Fusion restarts.
They start at 0 when the exporter starts. See [Known limitations](#known-limitations).

### SMB (always on)

| Metric | Type | Labels | Description |
|---|---|---|---|
| `fusion_smb_connections` | gauge | `dialect`, `transport` | SMB connections. A (dialect, transport) pair stays at 0 once seen. No series until the first connection; query with `sum(fusion_smb_connections) or vector(0)`. |
| `fusion_smb_sessions` | gauge | — | SMB sessions |
| `fusion_smb_open_handles` | gauge | — | Open file handles, summed over connections |
| `fusion_smb_outstanding_operations` | gauge | — | Operations in flight (queue depth) |
| `fusion_smb_credits` | gauge | — | SMB2 credits granted |
| `fusion_smb_received_bytes_total` | counter | — | Bytes received from clients (running total) |
| `fusion_smb_sent_bytes_total` | counter | — | Bytes sent to clients (running total) |
| `fusion_smb_received_packets_total` | counter | — | Packets received (running total) |
| `fusion_smb_sent_packets_total` | counter | — | Packets sent (running total) |
| `fusion_smb_operations_total` | counter | `operation` | Requests by operation (running total) |
| `fusion_smb_operation_duration_seconds_total` | counter | `operation` | Time spent on requests by operation (running total) |
| `fusion_smb_operation_data_bytes_total` | counter | `operation` | Payload bytes by operation (running total) |
| `fusion_smb_received_packets_by_protection_total` | counter | `protection` | Received session packets by `plain`, `signed` or `encrypted` (running total). The three are mutually exclusive: each packet is counted once. |

`operation` values: `open`, `close`, `read`, `write`, `flush`, `lock`, `set_info`, `query_directory`,
`query_info`, `unclassified` (all present from the first successful scrape). They are derived from the status
tool's names (`SMB QueryDirectory` becomes `query_directory`); a name a future Fusion release adds appears the
same way.

`fusion_smb_operation_data_bytes_total` stayed at 0 on Fusion SMB even during file copies, while
`fusion_smb_received_bytes_total` showed the traffic; use the byte counters for throughput.

### SMB per-client detail (`per_client_metrics: true`)

These are exported in addition to the aggregates. They carry the status tool's raw per-connection and
per-session values (not running totals): a series disappears with its connection or session, and restarts from
0 when Fusion restarts.

| Metric | Type | Labels |
|---|---|---|
| `fusion_smb_connection_open_handles` | gauge | `connection_id`, `client_address`, `dialect` |
| `fusion_smb_connection_sessions` | gauge | `connection_id`, `client_address`, `dialect` |
| `fusion_smb_connection_outstanding_operations` | gauge | `connection_id`, `client_address`, `dialect` |
| `fusion_smb_connection_credits` | gauge | `connection_id`, `client_address`, `dialect` |
| `fusion_smb_connection_received_bytes_total` | counter | `connection_id`, `client_address`, `dialect` |
| `fusion_smb_connection_sent_bytes_total` | counter | `connection_id`, `client_address`, `dialect` |
| `fusion_smb_connection_received_packets_total` | counter | `connection_id`, `client_address`, `dialect` |
| `fusion_smb_connection_sent_packets_total` | counter | `connection_id`, `client_address`, `dialect` |
| `fusion_smb_connection_operations_total` | counter | `connection_id`, `operation` |
| `fusion_smb_connection_operation_duration_seconds_total` | counter | `connection_id`, `operation` |
| `fusion_smb_connection_operation_data_bytes_total` | counter | `connection_id`, `operation` |
| `fusion_smb_session_open_handles` | gauge | `session_id`, `username` |
| `fusion_smb_session_received_packets_total` | counter | `session_id`, `username`, `protection` |

Aggregate metric names never contain `_connection_`, `_session_`, `_client_` or `_gss_context_`, and detail
metric names always contain one of them, so turning the detail on never changes an aggregate series.

### NFS

Emitted when the status tool's output has an `nfs` section (Fusion File Share 3026.x and later), also with zero
connections. The source is the status tool's NFS `connection`, `session`, `client` and `gss-context` records.

| Metric | Type | Labels | Description |
|---|---|---|---|
| `fusion_nfs_connections` | gauge | — | NFS connections (connection records) |
| `fusion_nfs_sessions` | gauge | `version` | NFS sessions by protocol version, `4.1` from the session's Major and Minor Version. A version stays at 0 once seen. |
| `fusion_nfs_clients` | gauge | `auth_flavor`, `state` | NFS clients by authentication flavor (`auth_sys`, `rpcsec_gss`, ...) and client state (`confirmed`, ...). A pair stays at 0 once seen. |
| `fusion_nfs_gss_contexts` | gauge | `state` | RPCSEC_GSS (Kerberos) contexts by state (`established`, ...). A state stays at 0 once seen. |
| `fusion_nfs_outstanding_operations` | gauge | — | Operations in flight, summed over connections (`Outstanding ops`) |
| `fusion_nfs_received_bytes_total` | counter | — | Bytes received from clients (`RX bytes`, running total) |
| `fusion_nfs_sent_bytes_total` | counter | — | Bytes sent to clients (`TX bytes`, running total) |
| `fusion_nfs_received_packets_total` | counter | — | Packets received (`RX packets`, running total) |
| `fusion_nfs_sent_packets_total` | counter | — | Packets sent (`TX packets`, running total) |
| `fusion_nfs_operations_total` | counter | `operation` | Requests by operation (`Count`, running total) |
| `fusion_nfs_operation_duration_seconds_total` | counter | `operation` | Time spent on requests by operation (`Total duration`, running total) |
| `fusion_nfs_operation_data_bytes_total` | counter | `operation` | Payload bytes by operation (`Data bytes`, running total) |

The labelled gauges have no series until the first session, client or GSS context has been seen; query them
with `sum(fusion_nfs_clients) or vector(0)`. The `auth_flavor` and `state` values are the status tool's values
in lower snake case (`AUTH_SYS` becomes `auth_sys`, `RPCSEC_GSS` becomes `rpcsec_gss`); a missing, empty or
non-string value is reported as `unknown`, as is a `version` whose Major or Minor Version is not an integer.

`operation` values are the NFSv4 operation names, normalised the same way as for SMB: `READ` becomes `read`,
`GETATTR` becomes `getattr`, `EXCHANGE_ID` becomes `exchange_id`. They are not pre-seeded (the set is large and
depends on the NFS version): an operation appears the first time a client uses it and then stays. Its series
starts at a non-zero value, so `rate()` and `increase()` (and the dashboard's NFS IOPS and latency panels) miss
the operations of the scrape interval in which it first appears; see [Known limitations](#known-limitations).
Every NFSv4
request is a compound that carries bookkeeping operations (`sequence`, `putfh`, `putrootfh`, `getfh`, ...), so
these have high counts that do not stand for client work.

A malformed `nfs` section drops only the NFS metrics for that scrape (with a warning and a parse error); the SMB
metrics are still exported. With the 3026.x layout a **missing** `nfs` section counts as malformed: every scrape
then logs a warning ("no 'nfs' section in the status output") and increments
`fusion_exporter_record_parse_errors_total{protocol="nfs",record="section"}`, while
`fusion_exporter_scrape_success` stays 1. A steadily rising NFS section error count therefore can mean that
the status output has no NFS statistics at all. The legacy (2025.x) layout has no NFS and counts no error.

### NFS per-client detail (`per_client_metrics: true`)

In addition to the NFS aggregates, raw per-record values (not running totals); a series disappears with its
record. The connection series are the counterparts of the SMB connection series, without `dialect`; the
`_info` gauges are always 1 and carry the record's identity in their labels.

| Metric | Type | Labels | Source |
|---|---|---|---|
| `fusion_nfs_connection_sessions` | gauge | `connection_id`, `client_address` | connection `Sessions` |
| `fusion_nfs_connection_outstanding_operations` | gauge | `connection_id`, `client_address` | connection `Outstanding ops` |
| `fusion_nfs_connection_received_bytes_total` | counter | `connection_id`, `client_address` | connection `RX bytes` |
| `fusion_nfs_connection_sent_bytes_total` | counter | `connection_id`, `client_address` | connection `TX bytes` |
| `fusion_nfs_connection_received_packets_total` | counter | `connection_id`, `client_address` | connection `RX packets` |
| `fusion_nfs_connection_sent_packets_total` | counter | `connection_id`, `client_address` | connection `TX packets` |
| `fusion_nfs_connection_operations_total` | counter | `connection_id`, `operation` | operation `Count` |
| `fusion_nfs_connection_operation_duration_seconds_total` | counter | `connection_id`, `operation` | operation `Total duration` |
| `fusion_nfs_connection_operation_data_bytes_total` | counter | `connection_id`, `operation` | operation `Data bytes` |
| `fusion_nfs_client_info` | gauge | `client_id`, `client_owner`, `auth_flavor`, `principal`, `state` | one per client record |
| `fusion_nfs_session_info` | gauge | `session_id`, `client_id`, `version` | one per session record |
| `fusion_nfs_gss_context_info` | gauge | `context_id`, `username`, `state` | one per GSS context record |

`client_owner` is the NFS client's owner string, which contains the client's host name (for a Linux client
`Linux NFSv4.1 <hostname>`); `principal` and `username` are Kerberos principals (`principal` is empty for an
`auth_sys` client; a non-string value becomes `unknown`). `auth_flavor`, `state` and `version` have the same
values as on the aggregates. `client_id`
links a client to its sessions. As for SMB, if two live records share a label set only the first is exposed,
and a warning is logged.

### Exporter

Emitted on every scrape, also when it fails.

| Metric | Type | Labels | Description |
|---|---|---|---|
| `fusion_exporter_scrape_success` | gauge | — | 1 if the status tool ran and its SMB statistics parsed, otherwise 0 |
| `fusion_exporter_scrape_duration_seconds` | gauge | — | Time taken to run the status tool and parse its output |
| `fusion_exporter_build_info` | gauge | `version` | Always 1 |
| `fusion_exporter_record_parse_errors_total` | counter | `protocol`, `record` | Records (`connection`, `session`, `operation`, and for NFS also `client`, `gss_context`) or sections (`section`) that could not be parsed |
| `fusion_node_info` | gauge | `node_id` | Always 1; the Fusion node ID last seen in an SMB or NFS record (0 on a standalone server). Absent until a record has been seen. |

When a scrape fails (status tool missing, failing or timing out, invalid JSON, no SMB statistics in the
output) only the exporter metrics are returned, with `fusion_exporter_scrape_success 0` and without
`fusion_node_info`; the running totals are left as they were.

---

## Grafana dashboard

[`grafana/fusion-dashboard.json`](grafana/fusion-dashboard.json) (title **Fusion**, uid `fusion-overview`) needs
Grafana 10 or later and a Prometheus data source. It is generated by
[`grafana/build_dashboard.py`](grafana/build_dashboard.py); edit the generator, not the JSON. The packages
install it as `/usr/share/fusion-exporter/fusion-dashboard.json`.

**Import it:** in Grafana, go to **Dashboards → New → Import**, upload the file and click **Import**. Choose the
Prometheus data source from the **Data source** drop-down at the top of the dashboard.

**Or provision it** with a file provider pointing at a directory that holds the file:

```yaml
# /etc/grafana/provisioning/dashboards/fusion.yml
apiVersion: 1
providers:
  - name: fusion
    type: file
    options:
      path: /var/lib/grafana/dashboards/fusion   # copy fusion-dashboard.json here
```

The **Job** and **Node** drop-downs filter every panel; Node lists the scrape targets.

| Row | What it shows |
|---|---|
| Overview | Nodes not reporting, connections (SMB + NFS), SMB sessions, SMB open handles, throughput, IOPS and average latency (SMB + NFS), encrypted share |
| Throughput | Bytes and packets received and sent and throughput per node (SMB + NFS), throughput by protocol (SMB vs NFS) |
| SMB operations | IOPS and average latency by operation, read/write data rate, average I/O size, IOPS per node |
| Load and connections | SMB only: outstanding SMB operations, SMB2 credits and SMB connections per node, connections by dialect and by transport |
| Sessions and security | Received packets by protection (stacked), sessions per node |
| NFS | Connections and sessions per node, clients by auth flavor, GSS contexts by state, NFS throughput (received / sent), NFS IOPS and average latency by operation, outstanding NFS operations per node |
| Exporter health | Scrape status per node (OK / status tool failed / exporter down), status tool call duration against the 8 s timeout, record parse errors |
| Per-client detail (requires per_client_metrics: true) | Collapsed by default: top clients by throughput (SMB and NFS), top SMB users by open handles, a table of every SMB connection, a table of NFS clients (owner, auth flavor, principal, state) |

On the SMB operation panels flush, lock, set_info and unclassified are grouped as **Other**. The NFS operation
panels show Read, Write, GetAttr, Lookup, Access, Open/Close and Other (every other operation); **NFS Other
leaves out the NFSv4 compound framing operations** (`sequence`, `putfh`, `putrootfh`, `putpubfh`, `savefh`,
`restorefh`, `getfh`), which every request carries as bookkeeping and which would otherwise dominate the panel.
The Overview IOPS and average latency tiles leave them out too.

---

## Useful PromQL queries

**Received throughput per node (bytes/s):**
```promql
sum by (instance) (rate(fusion_smb_received_bytes_total[5m]))
```

**IOPS by operation:**
```promql
sum by (operation) (rate(fusion_smb_operations_total[5m]))
```

**Average latency by operation (ms):**
```promql
1000 * sum by (operation) (rate(fusion_smb_operation_duration_seconds_total[5m]))
  / sum by (operation) (rate(fusion_smb_operations_total[5m]))
```

**NFS IOPS by operation, without the compound framing operations:**
```promql
sum by (operation) (rate(fusion_nfs_operations_total{operation!~"sequence|putfh|putrootfh|putpubfh|savefh|restorefh|getfh"}[5m]))
```

**NFS clients by authentication flavor:**
```promql
sum by (auth_flavor) (fusion_nfs_clients)
```

**Queue depth per node:**
```promql
sum by (instance) (fusion_smb_outstanding_operations)
```

**Connections in the cluster (0 when there are none):**
```promql
sum(fusion_smb_connections) or vector(0)
```

**Encrypted share of received packets** (the denominator sums all protection values, plain + signed +
encrypted, which are mutually exclusive):
```promql
sum(rate(fusion_smb_received_packets_by_protection_total{protection="encrypted"}[5m]))
/
sum(rate(fusion_smb_received_packets_by_protection_total[5m]))
```

**Fusion node ID next to a per-instance result:**
```promql
sum by (instance) (fusion_smb_sessions) * on (instance) group_left (node_id) fusion_node_info
```

**Alert on a failing exporter.** During a planned Fusion restart the status tool can hang until the scrape
timeout, so one failed scrape is normal; alert on sustained failure:
```yaml
- alert: FusionExporterScrapeFailing
  expr: fusion_exporter_scrape_success == 0 or up{job="fusion"} == 0
  for: 2m
```

---

## Security

- **The exporter runs as root**, because the status tool needs root. The unit limits what it can write
  (`ProtectSystem=strict`, `ProtectHome=true`, writes only to the runstate directories and `/var/log`). The
  unit's comments describe an alternative: a dedicated `fusion-exporter` user with a sudoers rule for the
  status tool.
- **The configuration file chooses the program that runs as root** (`status_bin`, `status_args`). Keep
  `/etc/fusion-exporter/config.yml` and its directory owned by root and not writable by anyone else, and protect
  the unit's environment the same way.
- **SELinux does not confine the exporter.** On RHEL-family systems with SELinux enforcing, the packaged files
  get standard labels (`bin_t`, `lib_t`, `systemd_unit_file_t`) and no policy module is needed, but the service
  runs in the `unconfined_service_t` domain, like other services without their own SELinux policy. The systemd
  hardening above still applies.
- **Restrict access to port 9756** to your Prometheus servers, with `listen_address` and/or the firewall. The
  endpoint has no authentication or TLS. The packages do not start the exporter, so you can do this first.
- **The packages are not signed.** Check every downloaded file against `SHA256SUMS` and its build provenance
  with `gh attestation verify` (see [Installing from packages](#installing-from-packages)) before you install
  it.
- **`per_client_metrics: true` exposes client identities** to everyone who can read the metrics, in
  Prometheus and in Grafana: SMB client IP addresses and user names, and NFS client IP addresses, **NFS client
  host names** (`client_owner`) and **Kerberos principals** (`principal`, `username`). It is off by default; the
  default aggregates carry none of these.

---

## Known limitations

- **Running totals are approximate at the edges.** The aggregate counters add up the changes the exporter sees
  between scrapes. Traffic on a connection after the last scrape that saw it, and connections that open and
  close between two scrapes, are not counted. A shorter scrape interval narrows the gap.
- **Counters start at 0 when the exporter starts**; Prometheus treats that as a counter reset, which `rate()` and
  `increase()` handle. Fusion itself resets its per-connection counters to 0 when the Fusion service restarts;
  the aggregates do not fall then, but the per-client detail series do.
- **During a Fusion restart** (for example a Pacemaker resource restart) the status tool does not fail at once:
  it hangs until the exporter kills it at `scrape_timeout_seconds`. That scrape reports
  `fusion_exporter_scrape_success 0` with a duration close to the timeout. After the restart scrapes succeed
  again, with no connections until clients reconnect.
- **NFS** counters are running totals like the SMB ones, with the same limitation. NFS operations appear only
  after a client has used them (no pre-seeded list), so a new `operation` series starts at a non-zero value and
  `rate()` / `increase()` do not count the operations of the scrape interval in which that operation is first
  seen. After an exporter restart on an idle node, for example, the first NFS mount's first interval
  (`exchange_id`, `create_session`, the first reads and writes) is missing from the NFS IOPS and latency panels
  and the Overview IOPS tile. The NFS byte and packet counters are not affected.
- **NFS clients can briefly count twice.** While a client mounts, Fusion can list two client records for it for a
  short time (the extra one expires), so `fusion_nfs_clients` and `fusion_nfs_client_info` can briefly count one
  client twice.
- **A missing or malformed `nfs` section when the exporter starts** delays the NFS baseline to the first scrape
  where the section parses: NFS connections opened in between are counted from that scrape, not in full (SMB
  and NFS have separate running totals, so a bad `nfs` section never disturbs the NFS totals already kept).
- **Per-client detail** can produce many series on busy servers (one set per connection and per session, and
  for NFS per client and GSS context). If two live records share a connection or session ID (an ID reused while
  the old record is still listed), only the first is exposed in the detail metrics, and a warning is logged.
- **A connection or session with a malformed value** is counted in
  `fusion_exporter_record_parse_errors_total`. It still counts in the connection and session gauges, but its
  counters stay at their last good values until it parses again, and it has no per-client detail series
  meanwhile.

---

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
python -m pip install --upgrade pip   # the editable install needs pip 21.3 or later (RHEL 9 ships 21.2)
pip install -e . -r requirements-dev.txt

ruff check .
mypy
python grafana/build_dashboard.py --check   # the committed dashboard matches the generator
```

The unit tests, their recorded status tool output and the test procedures for live Fusion nodes and for the
packages are kept with the project's development sources; they are not published with the source releases.

After changing `grafana/build_dashboard.py`, regenerate the dashboard with `python grafana/build_dashboard.py`.
Release notes are in [CHANGELOG.md](CHANGELOG.md).

### Building the packages

[`packaging/build.sh`](packaging/build.sh) builds the `.deb` and the `.rpm` on Linux. It needs `python3` 3.9
or later, git, curl and network access to PyPI and GitHub, but neither pip nor `python3-venv`: it builds in a
throw-away virtual environment under `build/` with pip bootstrapped from the pinned wheel. pip honours
`PIP_INDEX_URL` (a PyPI mirror), but that pip wheel itself always comes from pypi.org. It does not need
root and installs nothing on the build host. Build release packages from a clean checkout: `build.sh` packages
uncommitted changes too, with a warning.

```bash
bash packaging/build.sh
ls dist/
# fusion-prometheus-exporter_2.0.1-1_all.deb  fusion-prometheus-exporter-2.0.1-1.noarch.rpm  SHA256SUMS
```

- The package version is `fusion_exporter.__version__` (plain `X.Y.Z` only); the package release is
  `PKG_RELEASE` (default `1`).
- Build tools come from [`packaging/build-requirements.lock`](packaging/build-requirements.lock) and the bundled
  runtime dependencies from [`packaging/requirements.lock`](packaging/requirements.lock), both pinned with
  hashes and resolved for Python 3.9, the oldest supported `python3`. Their headers say how to refresh them
  (with [uv](https://docs.astral.sh/uv/), on any OS). PyYAML is built without its C extension, so the packages
  are pure Python.
- The packages are made with [nfpm](https://nfpm.goreleaser.com/), using the version and checksum pinned in
  [`packaging/nfpm.version`](packaging/nfpm.version). `build.sh` downloads that version (for x86_64) and
  verifies it; on another architecture, or to use a binary you have, set `NFPM=/path/to/nfpm` (it must be the
  pinned version). The package definition is
  [`packaging/nfpm.yaml`](packaging/nfpm.yaml), the install and removal scripts are in `packaging/scripts/`.
- Before packaging, `build.sh` checks the staged tree and stops on any compiled extension or bytecode file, a
  C-accelerated PyYAML, a group- or world-writable file, or a build path left in a file, and imports the staged
  exporter to run `--version`. The packaged `/etc/fusion-exporter/config.yml` comes from
  [`packaging/config.yml`](packaging/config.yml), not from `config.yml.example`: every change to it makes dpkg
  ask (or rpm write `.rpmnew`) on upgrade wherever the file was edited, so `build.sh` stops unless its SHA-256
  matches `packaging/config.yml.sha256`. Change both only on purpose, and say so in the CHANGELOG.
  Every file date and package header date is the time of the last commit
  (`SOURCE_DATE_EPOCH`, which you can also set), so two builds of the same commit give byte-identical packages;
  every release is built twice and the two builds are compared.

On Windows, run it in WSL 2 (Ubuntu) in a clone inside the WSL file system; on macOS or Windows you can also
use a Linux container with the checkout mounted, for example:

```bash
docker run --rm -v "$PWD:/src" -w /src ubuntu:24.04 sh -c '
  apt-get update && apt-get install -y --no-install-recommends python3 git curl ca-certificates &&
  git config --global --add safe.directory /src && bash packaging/build.sh'
```

(`build/` and `dist/` then belong to root.)

### Releasing

Release notes come from [CHANGELOG.md](CHANGELOG.md): every release has a section with the heading
`## X.Y.Z (YYYY-MM-DD)`. A version in progress is headed `## X.Y.Z (unreleased)`.

Releases are built by the [release workflow](.github/workflows/release.yml) of
[Tuxera-Fusion/fusion-prometheus-exporter](https://github.com/Tuxera-Fusion/fusion-prometheus-exporter) from a
`vX.Y.Z` tag on `main`. It checks that the tag equals `fusion_exporter.__version__` and has a dated CHANGELOG
section and that a package maintainer is set, builds the packages and `SHA256SUMS` twice and requires
byte-identical results, creates a build provenance attestation for every file, and creates a **draft** GitHub
release with the CHANGELOG section as its notes, which is reviewed and published by hand.

An attestation names the repository and the workflow that built the file, so `gh attestation verify --repo
Tuxera-Fusion/fusion-prometheus-exporter --signer-workflow
Tuxera-Fusion/fusion-prometheus-exporter/.github/workflows/release.yml` accepts only files released from this
project's repository; a release made from a fork or a copy is a test build.

---

## License

MIT — see [LICENSE](LICENSE).
