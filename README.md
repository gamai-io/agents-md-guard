# agents-md-guard

[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Blocks silent weakening of `AGENTS.md` / `CLAUDE.md` / `.cursorrules` by an agent.

The problem is measured, not hypothetical: GitHub has roughly 719,000 repositories with
agent instruction files, and in the 100 most-starred repositories 33 have at least one
commit to those files authored or co-authored by an agent
([Sharma, 2026](https://homes.cs.washington.edu/~reshabh/posts/exponential-rise-of-agent-instruction-files.html)).
A one-word change - "MUST ask" to "may ask" - rewrites what the agent is allowed to do,
and prose diffs rarely get read.

## What it does

On every push or pull request it checks:

1. which instruction files changed;
2. whether the commit carries `Human-Reviewed-By: Name <email>`;
3. whether a line with a normative keyword (`MUST`, `NEVER`, `ALWAYS`, `FORBIDDEN`,
   `OBAVEZNO`, `NIKAD`, `NE SMIJE` ...) was removed or rewritten.

Unapproved changes are blocked. Approved ones pass, with the removed rules printed in the log.

## Use

```yaml
# .github/workflows/agents-md.yml
name: agents-md-guard
on: [push, pull_request]
jobs:
  guard:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }
      - uses: gamai-io/agents-md-guard@v1
        with: { base: origin/main }
```

Local check before committing:

```bash
python3 agents_md_guard.py --staged
```

## Tests

`python3 -m pytest -q tests` builds throw-away git repositories and asserts the
exit codes: an unrelated commit passes, an unapproved weakening is blocked, an
approved one passes and prints the rule it removed, `.github/copilot-instructions.md`
is guarded, and the forty-zeros `event.before` of a first push is not a usage error.

## What it is not

It does not verify at runtime that the agent obeyed a rule. This is a diff-time gate on the
rules themselves; runtime proof of an action is a different artefact (see
[gamai-io/gama-mandate](https://github.com/gamai-io/gama-mandate) for signed receipts).

MIT.
