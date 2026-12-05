# Release 0.1.0 — status and the exact PyPI slot

Everything except the PyPI upload is finished and pushed. The upload is blocked by
PyPI's per-account limit on **new project names**, not by anything in this repo.

## Blocker

`twine upload` returns:

```
HTTPError: 429 Too Many Requests
429 Too many new projects created
```

PyPI allows **4 new project names per rolling 24 h** for this account. Four were
opened in the last day:

| project | created (UTC) |
| --- | --- |
| gamacua | 2026-12-04 20:22 |
| formfill-broker | 2026-12-04 21:22 |
| gama-decision-os | 2026-12-04 23:48 |
| gama-fastpath | 2026-12-05 00:34 |

`agents-md-guard` is the fifth, so the request is rejected until the oldest of
those ages out.

**Next slot: 2026-12-05 20:22Z** (the gamacua project turns 24 h old).

## What is already done (verified)

- `agents_md_guard_mcp.py` — stdlib JSON-RPC 2.0 stdio server, protocol `2025-06-18`,
  `initialize` / `ping` / `tools/list` / `tools/call`.
- Tools: `agents_md_check` (path / text / git range), `agents_md_rules`,
  `agents_md_fix_suggestions`.
- `tests/test_mcp_server.py` — 10 protocol tests; full suite 19 tests, all pass.
- `pyproject.toml` — `agents-md-guard` 0.1.0, scripts `agents-md-guard`,
  `agents-md-guard-mcp`; wheel builds and installs in a clean venv.
- `README.md` first line `<!-- mcp-name: io.github.gamai-io/agents-md-guard -->`;
  marker confirmed inside the built wheel's METADATA.
- `server.json` — schema `2025-12-11`, name `io.github.gamai-io/agents-md-guard`,
  description 84 chars; `mcp-publisher validate` → valid.
- Secret scan over the repo: no tokens, keys or private keys.
- Pushed to `gamai-io/agents-md-guard` `master`.

## To finish, after 20:22Z

```bash
cd /root/repos/agents-md-guard
scripts/publish.sh
```

The script is idempotent and does, in order: tests → marker check → clean build →
wheel/METADATA assertions → `server.json` validation → single `twine upload`
(429 exits 3 with the waiting message, no retry loop) → PyPI visibility + marker
check → `mcp-publisher login github` → `mcp-publisher publish server.json` →
registry search check.

If the name somehow exists already (upload returns "already exists"), the script
continues to the registry step, which is what the task wants in that case.

## Expected result

- https://pypi.org/project/agents-md-guard/0.1.0/
- `io.github.gamai-io/agents-md-guard` visible in
  `https://registry.modelcontextprotocol.io/v0/servers?search=agents-md-guard`
