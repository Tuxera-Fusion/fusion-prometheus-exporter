#!/usr/bin/env bash
# Build the fusion-prometheus-exporter .deb and .rpm with nfpm.
#
# Usage:   packaging/build.sh            (from any directory; builds the checkout it is in)
# Needs:   Linux, bash, python3 >= 3.9 with the venv module (ensurepip / python3-venv
#          is not needed), curl, coreutils, findutils, tar, git (for the default
#          SOURCE_DATE_EPOCH), network access to PyPI and, unless NFPM is set, GitHub.
# Environment:
#   PKG_RELEASE        package release, a positive integer (default 1)
#   NFPM               path to an nfpm binary of the version pinned in packaging/nfpm.version
#                      (default: download that version and verify its SHA-256; linux x86_64 only)
#   SOURCE_DATE_EPOCH  timestamp of every file and header in the packages
#                      (default: commit time of HEAD)
#   PYTHON             interpreter for the build venv and the import check (default python3)
#   PIP_INDEX_URL etc. are honoured by pip (it still verifies the locked hashes),
#                      but pip itself is always bootstrapped from pypi.org
#                      (https://pypi.org/pypi/pip/<version>/json and the wheel URL
#                      listed there; the wheel is checked against the locked hashes)
#   INSTALL_TEST_EXTRA_MODULE=yes
#                      TEST BUILDS ONLY (the install test's PKG_RELEASE=2 build): adds the module
#                      fusion_exporter_install_test/ to the tree, so that the
#                      install test has a directory that one release has and the
#                      other has not. Never set it for packages that are published.
# Output, in dist/ (deleted and recreated):
#   fusion-prometheus-exporter_<version>-<release>_all.deb
#   fusion-prometheus-exporter-<version>-<release>.noarch.rpm
#   SHA256SUMS
# Work files are in build/ (deleted and recreated; kept afterwards for inspection).
#
# The packages vendor the dependencies pinned in packaging/requirements.lock into
# /usr/lib/fusion-exporter, built with the tools pinned in
# packaging/build-requirements.lock. Building twice from the same commit gives
# byte-identical packages (every release is built twice and compared).

set -euo pipefail
umask 022
export LC_ALL=C TZ=UTC
export PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 PIP_NO_CACHE_DIR=1
# PyYAML without its libyaml extension and without Cython: pure Python.
export PYYAML_FORCE_LIBYAML=0
unset PYYAML_FORCE_CYTHON PYTHONPATH PYTHONHOME PYTHONSTARTUP PYTHONUSERBASE

die() {
    echo "build.sh: error: $*" >&2
    exit 1
}
step() {
    echo "==> $*" >&2
}

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
root=$(cd "$here/.." && pwd -P)
cd "$root"

build=$root/build
stage=$build/stage
lib=$stage/usr/lib/fusion-exporter
venv=$build/venv
vpy=$venv/bin/python
dist=$root/dist
name=fusion-prometheus-exporter

[[ $(uname -s) == Linux ]] || die "build on Linux (on Windows use WSL or a Linux container)"

PKG_RELEASE=${PKG_RELEASE:-1}
[[ $PKG_RELEASE =~ ^[1-9][0-9]*$ ]] || die "PKG_RELEASE must be a positive integer, not '$PKG_RELEASE'"

PYTHON=${PYTHON:-python3}
command -v "$PYTHON" >/dev/null || die "$PYTHON not found"
"$PYTHON" -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' ||
    die "$PYTHON is older than 3.9"

# Version: fusion_exporter.__version__, read without importing the package.
version=$("$PYTHON" -I - "$root/fusion_exporter/__init__.py" <<'PY'
import ast
import sys

with open(sys.argv[1], encoding="utf-8") as f:
    tree = ast.parse(f.read())
for node in tree.body:
    if isinstance(node, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets
    ):
        print(ast.literal_eval(node.value))
        break
else:
    sys.exit("no __version__ in " + sys.argv[1])
PY
)
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
    die "version '$version' is not a plain X.Y.Z release version (prereleases are not packaged)"

if [[ -z ${SOURCE_DATE_EPOCH:-} ]]; then
    git -C "$root" rev-parse --git-dir >/dev/null 2>&1 ||
        die "not a git checkout: set SOURCE_DATE_EPOCH"
    SOURCE_DATE_EPOCH=$(git -C "$root" log -1 --format=%ct)
    if [[ -n $(git -C "$root" status --porcelain) ]]; then
        echo "build.sh: WARNING: the working tree has changes or untracked files; they are packaged (release builds come from a clean checkout)" >&2
    fi
fi
[[ $SOURCE_DATE_EPOCH =~ ^[0-9]+$ ]] || die "SOURCE_DATE_EPOCH must be a Unix time"
export SOURCE_DATE_EPOCH

step "fusion-prometheus-exporter $version-$PKG_RELEASE, SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH ($(date -u -d "@$SOURCE_DATE_EPOCH" '+%Y-%m-%d %H:%M:%S UTC'))"

# --------------------------------------------------------------------------- clean
rm -rf "$build" "$dist" "$root"/*.egg-info
mkdir -p "$build" "$dist"

# ---------------------------------------------------------------------------- nfpm
nfpm_version=$(sed -n 's/^NFPM_VERSION=\([0-9.]*\)$/\1/p' "$here/nfpm.version")
nfpm_sha256=$(sed -n 's/^NFPM_SHA256=\([0-9a-f]\{64\}\)$/\1/p' "$here/nfpm.version")
[[ -n $nfpm_version && -n $nfpm_sha256 ]] || die "cannot read packaging/nfpm.version"
if [[ -n ${NFPM:-} ]]; then
    nfpm=$NFPM
else
    [[ $(uname -m) == x86_64 ]] ||
        die "the pinned nfpm download is for x86_64 only; set NFPM to an nfpm $nfpm_version binary"
    step "downloading nfpm $nfpm_version"
    tarball=$build/nfpm_${nfpm_version}_Linux_x86_64.tar.gz
    curl -fsSL --retry 3 -o "$tarball" \
        "https://github.com/goreleaser/nfpm/releases/download/v${nfpm_version}/nfpm_${nfpm_version}_Linux_x86_64.tar.gz"
    echo "$nfpm_sha256  $tarball" | sha256sum -c --quiet - ||
        die "nfpm download does not match NFPM_SHA256 in packaging/nfpm.version"
    mkdir -p "$build/nfpm"
    tar -xzf "$tarball" -C "$build/nfpm" nfpm
    nfpm=$build/nfpm/nfpm
fi
nfpm_found=$("$nfpm" --version 2>&1 | sed -n 's/^GitVersion:[[:space:]]*v\{0,1\}\([^[:space:]]*\).*/\1/p')
[[ $nfpm_found == "$nfpm_version" ]] ||
    die "nfpm $nfpm_version required (packaging/nfpm.version), $nfpm is '${nfpm_found:-unknown}'"

# ---------------------------------------------------------------- build environment
# A throwaway venv without ensurepip: pip is bootstrapped from the wheel pinned
# (with hashes) in build-requirements.lock, then the locked build tools are installed.
step "build environment ($("$PYTHON" -I -c 'import platform; print(platform.python_version())'))"
"$PYTHON" -m venv --without-pip "$venv"
pip_wheel=$("$vpy" -I - "$here/build-requirements.lock" "$build/pip-bootstrap" <<'PY'
import hashlib
import json
import os
import re
import sys
import urllib.request

lock, outdir = sys.argv[1], sys.argv[2]
with open(lock, encoding="utf-8") as f:
    text = f.read()
m = re.search(r"^pip==(\S+)((?:[ \t]*\\\n[ \t]+--hash=sha256:[0-9a-f]{64})+)", text, re.M)
if not m:
    sys.exit("no hash-pinned pip in " + lock)
version, hashes = m.group(1), set(re.findall(r"[0-9a-f]{64}", m.group(2)))
with urllib.request.urlopen(f"https://pypi.org/pypi/pip/{version}/json", timeout=60) as r:
    files = json.load(r)["urls"]
for f in files:
    if f["filename"].endswith("-py3-none-any.whl") and f["digests"]["sha256"] in hashes:
        with urllib.request.urlopen(f["url"], timeout=120) as r:
            data = r.read()
        if hashlib.sha256(data).hexdigest() not in hashes:
            sys.exit(f"{f['filename']}: SHA-256 does not match {lock}")
        os.makedirs(outdir)
        path = os.path.join(outdir, f["filename"])
        with open(path, "wb") as out:
            out.write(data)
        print(path)
        break
else:
    sys.exit(f"no pip {version} wheel with a hash from {lock}")
PY
)
# A wheel is a zip file Python can run: install pip with itself.
"$vpy" -I "$pip_wheel/pip" install --quiet --no-index --no-deps "$pip_wheel"
"$vpy" -I -m pip install --quiet --require-hashes --only-binary :all: \
    -r "$here/build-requirements.lock"

# ------------------------------------------------------------------------- staging
step "project wheel"
"$vpy" -I -m pip wheel --quiet --no-deps --no-build-isolation --wheel-dir "$build/wheel" "$root"
wheels=("$build"/wheel/fusion_prometheus_exporter-"$version"-py3-none-any.whl)
[[ -f ${wheels[0]} ]] || die "expected wheel fusion_prometheus_exporter-$version-py3-none-any.whl in build/wheel"

step "staging /usr/lib/fusion-exporter"
mkdir -p "$stage"
"$vpy" -I -m pip install --quiet --target "$lib" --no-compile --require-hashes \
    --no-binary PyYAML --no-build-isolation -r "$here/requirements.lock"
"$vpy" -I -m pip install --quiet --target "$lib" --no-compile --no-deps "${wheels[0]}"

# pip's console script (its shebang names the build venv) and anything else
# outside the import tree.
rm -rf "${lib:?}/bin"
# direct_url.json records where a package was installed from (a file:// URL into
# build/). Drop it, and every RECORD line for a file that is not in the tree.
"$vpy" -I - "$lib" <<'PY'
import csv
import glob
import io
import os
import sys

lib = sys.argv[1]
for path in glob.glob(os.path.join(lib, "*.dist-info", "direct_url.json")):
    os.remove(path)
for record in glob.glob(os.path.join(lib, "*.dist-info", "RECORD")):
    with open(record, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    keep = []
    for row in rows:
        path = os.path.normpath(os.path.join(lib, row[0]))
        if path == record or (path.startswith(lib + os.sep) and os.path.isfile(path)):
            keep.append(row)
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(keep)
    with open(record, "w", newline="", encoding="utf-8") as f:
        f.write(out.getvalue())
PY

if [[ ${INSTALL_TEST_EXTRA_MODULE:-} == yes ]]; then
    echo "build.sh: WARNING: INSTALL_TEST_EXTRA_MODULE=yes: test build with fusion_exporter_install_test/; never publish it" >&2
    mkdir "$lib/fusion_exporter_install_test"
    echo '"""Only in test builds (INSTALL_TEST_EXTRA_MODULE=yes, packaging/build.sh)."""' \
        >"$lib/fusion_exporter_install_test/__init__.py"
elif [[ -n ${INSTALL_TEST_EXTRA_MODULE:-} ]]; then
    die "INSTALL_TEST_EXTRA_MODULE must be 'yes' or unset, not '$INSTALL_TEST_EXTRA_MODULE'"
fi

# The rest of the package, at its final paths.
# The conffile /etc/fusion-exporter/config.yml has its own source,
# packaging/config.yml, kept stable on purpose: every change to it makes dpkg ask
# (and fail without a terminal) or rpm write config.yml.rpmnew on the next
# upgrade of every node whose copy was edited. Its SHA-256 is recorded in
# packaging/config.yml.sha256; change both only deliberately. Documentation
# changes go to config.yml.example (/usr/share/fusion-exporter/config.yml.example).
sha256sum -c --quiet --strict packaging/config.yml.sha256 ||
    die "packaging/config.yml does not match packaging/config.yml.sha256: the shipped conffile changes only deliberately (see the comment above this check)"
docdir=$stage/usr/share/doc/$name
install -D -m 0755 packaging/fusion-exporter "$stage/usr/bin/fusion-exporter"
install -D -m 0644 fusion-exporter.service "$stage/usr/lib/systemd/system/fusion-exporter.service"
install -D -m 0644 packaging/config.yml "$stage/etc/fusion-exporter/config.yml"
install -D -m 0644 config.yml.example "$stage/usr/share/fusion-exporter/config.yml.example"
install -D -m 0644 grafana/fusion-dashboard.json "$stage/usr/share/fusion-exporter/fusion-dashboard.json"
install -D -m 0644 README.md "$docdir/README.md"
install -D -m 0644 CHANGELOG.md "$docdir/CHANGELOG.md"
install -D -m 0644 LICENSE "$docdir/LICENSE"
install -D -m 0644 LICENSE "$docdir/copyright"

# ------------------------------------------------------------------------- checks
step "checking the staged tree"
# Imports from the staged tree with the build host's python3 (bytecode off), the
# vendored PyYAML is pure Python, and the version is the one being packaged.
# The launcher itself is not run here: it hard-codes /usr/lib/fusion-exporter.
got=$("$PYTHON" -I -B -c '
import sys
lib = sys.argv[1]
sys.path.insert(0, lib)
import fusion_exporter, prometheus_client, yaml
for mod in (fusion_exporter, prometheus_client, yaml):
    assert mod.__file__.startswith(lib + "/"), mod.__file__
assert yaml.__with_libyaml__ is False, "PyYAML was built with libyaml"
from fusion_exporter.cli import main
sys.exit(main(["--version"]))
' "$lib") || die "import check of the staged tree failed"
[[ $got == "fusion-exporter $version" ]] || die "staged --version printed '$got', expected 'fusion-exporter $version'"

# The vendored versions satisfy the project's dependency ranges (pyproject.toml).
"$vpy" -I -B - "$lib" <<'PY' || die "requirements.lock does not satisfy the project's dependencies"
import sys
from importlib.metadata import distribution, distributions

from packaging.requirements import Requirement

lib = sys.argv[1]
found = {d.metadata["Name"].lower().replace("_", "-"): d.version for d in distributions(path=[lib])}
project = next(d for d in distributions(path=[lib]) if d.metadata["Name"] == "fusion-prometheus-exporter")
ok = True
for spec in project.requires or []:
    req = Requirement(spec)
    if req.marker and not req.marker.evaluate({"extra": ""}):
        continue
    have = found.get(req.name.lower().replace("_", "-"))
    if have is None or not req.specifier.contains(have, prereleases=True):
        print(f"{req}: vendored {have}", file=sys.stderr)
        ok = False
sys.exit(0 if ok else 1)
PY

bad=$(find "$stage" \( -name '*.so' -o -name '*.so.*' -o -name '*.pyd' -o -name '*.pyc' \
    -o -name '*.pyo' -o -name __pycache__ -o -name '*.exe' \) -print)
[[ -z $bad ]] || die "not pure Python / bytecode in the stage:"$'\n'"$bad"
bad=$(find "$stage" ! -type f ! -type d -print)
[[ -z $bad ]] || die "unexpected file types (symlinks, ...) in the stage:"$'\n'"$bad"
bad=$(find "$stage" -perm /022 -print)
[[ -z $bad ]] || die "group- or world-writable paths in the stage:"$'\n'"$bad"
leaks=(-e "$stage" -e "$build" -e "file://")
if [[ -n ${HOME:-} && $HOME != / ]]; then
    leaks+=(-e "$HOME")
fi
bad=$(grep -r -l -F "${leaks[@]}" "$stage" || true)
[[ -z $bad ]] || die "build paths, file:// URLs or \$HOME in staged files:"$'\n'"$bad"

# ----------------------------------------------------------------- maintainer scripts
# Each entry point gets packaging/scripts/common.sh inlined in place of its @COMMON@ line.
step "maintainer scripts"
for src in "$here"/scripts/deb/* "$here"/scripts/rpm/*; do
    rel=${src#"$here/scripts/"}
    out=$build/scripts/$rel
    mkdir -p "$(dirname "$out")"
    [[ $(grep -c '# @COMMON@$' "$src") == 1 ]] || die "$src: needs exactly one '# @COMMON@' line"
    awk -v common="$here/scripts/common.sh" '
        /# @COMMON@$/ { while ((getline line < common) > 0) print line; close(common); next }
        { print }' "$src" >"$out"
    chmod 0755 "$out"
    sh -n "$out" || die "$out: syntax error"
done

# ---------------------------------------------------------------------- packages
# Every staged path gets the same mtime (nfpm takes file mtimes from the files;
# SOURCE_DATE_EPOCH covers directories it adds and the package headers).
find "$stage" "$build/scripts" -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +

export PKG_VERSION=$version PKG_RELEASE
for packager in deb rpm; do
    step "nfpm package --packager $packager"
    "$nfpm" package --config "$here/nfpm.yaml" --packager "$packager" --target "$dist/" >&2
done
deb=${name}_${version}-${PKG_RELEASE}_all.deb
rpm=${name}-${version}-${PKG_RELEASE}.noarch.rpm
[[ -f $dist/$deb && -f $dist/$rpm ]] || die "expected $deb and $rpm in dist/, got: $(ls "$dist")"
(cd "$dist" && sha256sum "$deb" "$rpm" >SHA256SUMS)

# setuptools leaves its egg-info in the source tree.
rm -rf "$root"/*.egg-info
step "done"
cat "$dist/SHA256SUMS"
