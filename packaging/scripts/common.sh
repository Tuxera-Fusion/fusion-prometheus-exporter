# Shared logic of the fusion-prometheus-exporter maintainer scripts (.deb and .rpm).
#
# Maintainer scripts cannot source a file at run time (preinst runs before any file
# of the package is on disk), so packaging/build.sh copies this file into every
# script in place of the line that ends in "@COMMON@". The entry points are
# packaging/scripts/deb/* and packaging/scripts/rpm/*; they only decide which of
# these functions to call for the action dpkg or rpm announces.
#
# POSIX sh (dash on Debian/Ubuntu, bash on RHEL). Nothing here may fail the package
# transaction: every command is non-fatal, except the guarded abort in
# fe_move_manual_install.
#
# systemd: daemon-reload, stop and try-restart only run while systemd is the running
# init ([ -d /run/systemd/system ]); "disable" runs whenever systemctl exists, with
# --no-reload, because it only edits symlinks and also works offline (containers,
# chroots). The service is never started or enabled by the package.

FE_UNIT=fusion-exporter.service
FE_LIB=/usr/lib/fusion-exporter
FE_LIB_ASIDE=/usr/lib/fusion-exporter.pre-package
FE_PYTHON=/usr/bin/python3
FE_LOCAL_UNIT=/etc/systemd/system/fusion-exporter.service
# rpm only: %post (upgrade) leaves this for %posttrans, where $1 is always 0.
# shellcheck disable=SC2034 # used by the rpm entry points
FE_RPM_UPGRADE_MARK=/var/lib/rpm-state/fusion-prometheus-exporter.upgrade
# deb only: preinst moved a manual install aside in this dpkg run (for postrm
# abort-install). In /run, so a reboot cannot leave a stale one behind.
FE_DEB_MOVED_MARK=/run/fusion-prometheus-exporter.moved-manual-install
# Set to "yes" by fe_move_manual_install when it moved something.
FE_MOVED=

fe_say() {
    echo "fusion-prometheus-exporter: $*" || true
}

fe_warn() {
    echo "fusion-prometheus-exporter: WARNING: $*" >&2 || true
}

fe_have_systemctl() {
    command -v systemctl >/dev/null 2>&1
}

fe_systemd_running() {
    [ -d /run/systemd/system ] && fe_have_systemctl
}

fe_daemon_reload() {
    if fe_systemd_running; then
        systemctl daemon-reload >/dev/null 2>&1 || true
    fi
}

# Restarts the service only if it is running; never starts a stopped one.
fe_try_restart() {
    if fe_systemd_running; then
        systemctl try-restart "$FE_UNIT" >/dev/null 2>&1 || true
    fi
}

# Removal (not upgrade): disable while the unit file still exists, so the
# multi-user.target.wants symlink goes away, then stop.
fe_disable_and_stop() {
    if fe_have_systemctl; then
        systemctl --no-reload disable "$FE_UNIT" >/dev/null 2>&1 || true
    fi
    if fe_systemd_running; then
        systemctl stop "$FE_UNIT" >/dev/null 2>&1 || true
    fi
}

# The package ships no bytecode. Caches written by fe_compile_bytecode (or by
# the running exporter) are not owned by the package; delete them before the
# package manager removes or replaces the tree, so no directory is left behind.
# find (findutils) is not a declared dependency; minimal images may lack it, so
# fall back to python3 (a dependency, still installed while these scripts run).
fe_remove_bytecode() {
    if [ ! -d "$FE_LIB" ]; then
        return 0
    fi
    if command -v find >/dev/null 2>&1; then
        find "$FE_LIB" -type d -name __pycache__ -prune -exec rm -rf {} + >/dev/null 2>&1 || true
    elif [ -x "$FE_PYTHON" ]; then
        "$FE_PYTHON" -I -B -c '
import os, shutil, sys
for top, dirs, _ in os.walk(sys.argv[1]):
    if "__pycache__" in dirs:
        dirs.remove("__pycache__")
        shutil.rmtree(os.path.join(top, "__pycache__"), ignore_errors=True)
' "$FE_LIB" >/dev/null 2>&1 || true
    fi
}

# Compile for the interpreter the launcher uses. checked-hash pycs are validated
# against the source content, not its mtime. Without this, root would write
# timestamp-based caches on first start (the launcher's -I ignores
# PYTHONDONTWRITEBYTECODE).
fe_compile_bytecode() {
    if [ -d "$FE_LIB" ] && [ -x "$FE_PYTHON" ]; then
        "$FE_PYTHON" -I -m compileall -q --invalidation-mode checked-hash "$FE_LIB" >/dev/null || true
    fi
}

fe_first_install_hint() {
    fe_say "installed; the service is not enabled or started automatically."
    echo "  Review /etc/fusion-exporter/config.yml, then run:" || true
    echo "    systemctl enable --now fusion-exporter" || true
}

# First install only: /usr/lib/fusion-exporter cannot belong to this package
# yet, so it is left over from a manual install. Move it aside instead of
# unpacking over it (stale modules would stay importable). If that is not
# possible, abort the installation: this is the only fatal path.
fe_move_manual_install() {
    FE_MOVED=
    if [ -e "$FE_LIB" ] || [ -L "$FE_LIB" ]; then
        rm -rf "$FE_LIB_ASIDE" 2>/dev/null || true
        if [ -e "$FE_LIB_ASIDE" ] || [ -L "$FE_LIB_ASIDE" ]; then
            echo "fusion-prometheus-exporter: ERROR: cannot delete $FE_LIB_ASIDE to move the existing $FE_LIB aside; delete both, then install again." >&2
            exit 1
        fi
        if mv "$FE_LIB" "$FE_LIB_ASIDE"; then
            # shellcheck disable=SC2034 # read by deb/preinst
            FE_MOVED=yes
            fe_say "moved the existing $FE_LIB (not installed by this package, probably a manual install) to $FE_LIB_ASIDE. It is no longer used and can be deleted."
        else
            echo "fusion-prometheus-exporter: ERROR: cannot move the existing $FE_LIB to $FE_LIB_ASIDE; move or delete it, then install again." >&2
            exit 1
        fi
    fi
}

# deb postrm abort-install: the first install failed after preinst moved a
# manual install aside. dpkg has removed what it unpacked (empty directories
# may be left); put the manual install back, so the node keeps working.
# Only if this dpkg run moved it (an older .pre-package copy stays where it is).
# rpm has no such hook: after a failed rpm transaction the copy stays in
# /usr/lib/fusion-exporter.pre-package (see the README).
fe_restore_manual_install() {
    if [ ! -e "$FE_DEB_MOVED_MARK" ]; then
        return 0
    fi
    rm -f "$FE_DEB_MOVED_MARK" 2>/dev/null || true
    if [ ! -e "$FE_LIB_ASIDE" ] && [ ! -L "$FE_LIB_ASIDE" ]; then
        return 0
    fi
    if [ -d "$FE_LIB" ] && [ ! -L "$FE_LIB" ]; then
        # deb only, and findutils is Essential on Debian and Ubuntu.
        find "$FE_LIB" -depth -type d -empty -delete >/dev/null 2>&1 || true
    fi
    if [ ! -e "$FE_LIB" ] && [ ! -L "$FE_LIB" ] && mv "$FE_LIB_ASIDE" "$FE_LIB" 2>/dev/null; then
        fe_say "the installation failed; moved $FE_LIB_ASIDE back to $FE_LIB."
    else
        fe_warn "the installation failed; the earlier $FE_LIB is in $FE_LIB_ASIDE. Move it back by hand if it is still needed."
    fi
}

# Warnings only; never fail.
fe_warn_conflicts() {
    if [ -f "$FE_LOCAL_UNIT" ] && [ ! -L "$FE_LOCAL_UNIT" ]; then
        fe_warn "$FE_LOCAL_UNIT (probably from a manual install) overrides the packaged unit /usr/lib/systemd/system/$FE_UNIT. Move local changes to a drop-in (systemctl edit fusion-exporter), delete that file and run systemctl daemon-reload. See \"Switching from a manual install to the package\" in the README."
    fi
    if [ -e /etc/systemd/system/tsmb_exporter.service ] || [ -e /usr/local/bin/tsmb_exporter.py ] || [ -e /etc/tsmb_exporter ]; then
        fe_warn "tsmb_exporter 1.x is installed. It uses the same port (9756); follow \"Upgrading from 1.x\" in the README before starting fusion-exporter."
    fi
}
