# Security policy

fusion-prometheus-exporter runs as root on Fusion nodes (Fusion's status tool needs root) and serves metrics
over HTTP, so security issues matter to us.

## Reporting a vulnerability

Please report security issues privately, through this repository's **Security** tab ("Report a
vulnerability"). Do not open a public issue. Include:

- the exporter version (`fusion-exporter --version`), how it was installed (`.deb`, `.rpm` or without
  packages), the distribution and the Fusion release
- what you did, what happened, and what you expected
- what access it needs: network access to the metrics port, a local user account, or more

We will acknowledge the report within 5 working days and agree on a disclosure date with you. Fixes are
announced as GitHub security advisories on this repository.

## Supported versions

Only the latest release gets security fixes.

## What counts as a vulnerability

We especially want to hear about:

- any way for someone without root to make the exporter run a program or argument other than the configured
  status tool, or to write outside the paths its systemd unit allows
- any way to change the exporter's behaviour through the HTTP endpoint, or to make it start the status tool
  far more often than once per scrape burst
- client addresses, user names, NFS client host names or Kerberos principals in the metrics while
  `per_client_metrics` is off
- an install, upgrade or removal script of the packages that a local user can abuse (for example through
  symbolic links or files in world-writable directories)
- a release file that verifies against `SHA256SUMS` and `gh attestation verify` but was not built by this
  repository's release workflow

## Out of scope

- Anyone who already has root on the node, or can write `/etc/fusion-exporter/config.yml` or the unit's
  environment: these choose the program the exporter runs as root, by design (see Security in the README).
- The metrics endpoint having no authentication or TLS: restrict access with `listen_address` or a firewall,
  as the README describes.
- Client identities in the metrics after `per_client_metrics` has been turned on, which exposes them on
  purpose.
