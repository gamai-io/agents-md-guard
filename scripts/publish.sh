#!/usr/bin/env bash
# Idempotent release for agents-md-guard: tests -> build -> PyPI -> MCP registry.
#
# Safe to rerun: an already-uploaded version is skipped (--skip-existing) and an
# already-published registry entry returns a conflict, which is reported, not fatal.
#
# PyPI allows a limited number of NEW project names per rolling 24 h per account.
# When that quota is exhausted the upload returns:
#   429 Too Many Requests ... "Too many new projects created"
# The script treats that as "waiting", exits 3, and touches nothing else.
#
# Usage:
#   scripts/publish.sh            # full release
#   scripts/publish.sh --check    # build + validate only, no network writes
#
# Needs: PYPI_TOKEN (from /root/.gama_api_keys.env), /root/.secrets/github_classic_pat,
#        /tmp/mcp-publisher (https://github.com/modelcontextprotocol/registry releases).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

MCP_NAME="io.github.gamai-io/agents-md-guard"
MCP_PUBLISHER="${MCP_PUBLISHER:-/tmp/mcp-publisher}"
CHECK_ONLY=0
[[ "${1:-}" == "--check" ]] && CHECK_ONLY=1

log() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
die() { printf '\033[31mFAIL: %s\033[0m\n' "$*" >&2; exit 1; }

VERSION="$(python3 -c 'import tomllib;print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')"
PKG="$(python3 -c 'import tomllib;print(tomllib.load(open("pyproject.toml","rb"))["project"]["name"])')"
log "package $PKG $VERSION"

# 1. tests -------------------------------------------------------------------
log "tests"
python3 -m pytest -q tests || die "tests failed"

# 2. marker (the registry reads it from the PyPI description) ------------------
log "marker"
grep -q "mcp-name: $MCP_NAME" README.md || die "README.md lacks '<!-- mcp-name: $MCP_NAME -->'"
head -1 README.md | grep -q "mcp-name: $MCP_NAME" || die "marker must be the first line of README.md"

# 3. build -------------------------------------------------------------------
log "build"
rm -rf dist build ./*.egg-info
python3 -m build --quiet
ls -l dist/
python3 - "$VERSION" <<'PY'
import glob, sys, zipfile
want = sys.argv[1]
wheel = glob.glob("dist/*.whl")[0]
z = zipfile.ZipFile(wheel)
meta = z.read(next(n for n in z.namelist() if n.endswith("METADATA"))).decode()
assert f"Version: {want}" in meta, "wheel version mismatch"
assert "mcp-name: io.github.gamai-io/agents-md-guard" in meta, "marker missing from METADATA"
print("wheel ok:", wheel, "| marker in METADATA")
PY

# 4. server.json -------------------------------------------------------------
log "server.json"
python3 - "$MCP_NAME" "$VERSION" <<'PY'
import json, sys
name, version = sys.argv[1], sys.argv[2]
d = json.load(open("server.json"))
assert d["name"] == name, d["name"]
assert d["version"] == version, d["version"]
assert len(d["description"]) <= 100, len(d["description"])
assert d["packages"][0]["identifier"] == "agents-md-guard"
assert d["packages"][0]["transport"]["type"] == "stdio"
print("server.json ok | description", len(d["description"]), "chars")
PY
"$MCP_PUBLISHER" validate server.json

# 5. PyPI --------------------------------------------------------------------
if [[ $CHECK_ONLY == 1 ]]; then
  log "check-only: stopping before upload/publish"
  exit 0
fi

[[ -n "${PYPI_TOKEN:-}" ]] || { set -a; . /root/.gama_api_keys.env; set +a; }
[[ -n "${PYPI_TOKEN:-}" ]] || die "PYPI_TOKEN not set"

log "twine upload"
set +e
UPLOAD_OUT="$(TWINE_USERNAME=__token__ TWINE_PASSWORD="$PYPI_TOKEN" \
  python3 -m twine upload --non-interactive --skip-existing --disable-progress-bar dist/* 2>&1)"
UPLOAD_RC=$?
set -e
echo "$UPLOAD_OUT"
if [[ $UPLOAD_RC -ne 0 ]]; then
  if grep -q "Too many new projects created" <<<"$UPLOAD_OUT"; then
    printf '\n\033[33mWAITING: PyPI new-project slot is exhausted (4 new projects / 24 h).\n'
    printf 'Next slot opens 2026-12-05 20:22Z. Rerun: scripts/publish.sh\033[0m\n'
    exit 3
  fi
  if grep -q "already exists" <<<"$UPLOAD_OUT"; then
    echo "version already on PyPI, continuing"
  else
    die "twine upload failed (rc=$UPLOAD_RC)"
  fi
fi

# 6. verify PyPI -------------------------------------------------------------
log "verify PyPI"
python3 - "$PKG" "$VERSION" "$MCP_NAME" <<'PY'
import json, sys, time, urllib.request
pkg, version, marker = sys.argv[1], sys.argv[2], sys.argv[3]
url = f"https://pypi.org/pypi/{pkg}/{version}/json"
for attempt in range(20):
    try:
        d = json.load(urllib.request.urlopen(url, timeout=15))
        desc = d["info"].get("description") or ""
        assert marker in desc, "marker missing from PyPI description"
        print("PyPI ok:", d["info"]["version"], "|", url.replace(".json", "/"))
        break
    except Exception as exc:
        if attempt == 19:
            raise SystemExit(f"PyPI not visible yet: {exc}")
        time.sleep(6)
PY

# 7. MCP registry ------------------------------------------------------------
log "MCP registry publish"
[[ -f /root/.secrets/github_classic_pat ]] || die "missing GitHub PAT"
"$MCP_PUBLISHER" login github --token "$(cat /root/.secrets/github_classic_pat)"
set +e
"$MCP_PUBLISHER" publish server.json
PUB_RC=$?
set -e
[[ $PUB_RC -eq 0 ]] || echo "publish returned $PUB_RC (already published versions report a conflict)"

log "verify registry"
python3 - "$MCP_NAME" <<'PY'
import json, sys, urllib.parse, urllib.request
name = sys.argv[1]
q = urllib.parse.quote(name)
url = f"https://registry.modelcontextprotocol.io/v0/servers?search={q}"
d = json.load(urllib.request.urlopen(url, timeout=20))
servers = d.get("servers", d if isinstance(d, list) else [])
seen = []
for s in servers:
    srv = s.get("server", s)
    if srv.get("name"):
        seen.append((srv["name"], (srv.get("version") or (s.get("_meta") or {}).get("version") or "?")))
print("registry search:", len(seen), "hit(s)")
for n, v in seen[:5]:
    print(" ", n, v)
assert any(n == name for n, _ in seen), "server not visible in registry yet (indexing can lag ~1 min)"
PY

log "done: https://pypi.org/project/$PKG/ | $MCP_NAME"
