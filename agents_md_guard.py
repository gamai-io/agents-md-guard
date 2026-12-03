#!/usr/bin/env python3
"""agents-md-guard: catch machine edits to agent instruction files.

Why: AGENTS.md / CLAUDE.md define what an agent may do. A small word change
("may" -> "must not be blocked") silently weakens them, and code review
rarely reads prose diffs.

What it checks in a commit range:
  1. which instruction files changed;
  2. whether the commit carries a human approval trailer
     (Human-Reviewed-By: Name <email>) - required unless --allow-unapproved;
  3. whether the change weakens a rule: a line containing a normative keyword
     (MUST, NEVER, ALWAYS, FORBIDDEN, DO NOT, OBAVEZNO, NIKAD, NE SMIJE)
     was removed or reworded without replacement.

Exit 0 = ok, 1 = blocked, 2 = usage error.

Usage:
  python3 agents_md_guard.py --base origin/main
  python3 agents_md_guard.py --staged
  python3 agents_md_guard.py --rev HEAD~1..HEAD --json
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys

INSTRUCTION_FILES = re.compile(
    # GitHub's own file is ".github/copilot-instructions.md" (hyphen); the
    # underscore spelling never existed, so that file was silently unguarded.
    r"(^|/)(AGENTS|CLAUDE)\.md$|(^|/)COPILOT[-_]INSTRUCTIONS\.md$|(^|/)\.cursorrules$",
    re.I,
)
NORMATIVE = re.compile(
    r"\b(MUST|NEVER|ALWAYS|FORBIDDEN|REQUIRED|DO NOT|SHALL)\b"
    r"|\b(OBAVEZNO|NIKAD|UVijEK|UVIJEK|NE SMIJE|ZABRANJENO)\b",
    re.I,
)
APPROVAL = re.compile(r"^Human-Reviewed-By:\s*\S+.*<[^>]+@[^>]+>", re.M)


def git(*args: str, input_text: str | None = None) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True,
                          input=input_text).stdout


def empty_tree() -> str:
    return git("hash-object", "-t", "tree", "--stdin", input_text="").strip()


def normalize_rev(rng: str) -> str:
    """Turn the range GitHub sends into one git accepts.

    On a branch's first push ``github.event.before`` is forty zeros, and
    ``git diff 000...0..<sha>`` is a fatal error (exit 128 -> the workflow
    reported a false "Blocked"). A missing/zero left side means "everything
    new on this branch": compare its root against the empty tree.
    """
    left, sep, right = rng.partition("..")
    if not sep or not right:
        return rng
    if left and set(left) != {"0"}:
        return rng
    try:
        git("rev-parse", "--verify", "-q", "HEAD~1")
        left = "HEAD~1" if right == "HEAD" else right + "~1"
    except subprocess.CalledProcessError:
        left = empty_tree()
    return f"{left}..{right}"


def range_for(args) -> str:
    return normalize_rev(args.rev) if args.rev else f"{args.base}...HEAD"


def changed_files(args) -> tuple[list[str], str]:
    """Return (instruction files changed, commit message text for the range)."""
    if args.staged:
        files = [f for f in git("diff", "--cached", "--name-only").splitlines() if f]
        msg = ""
    else:
        rng = range_for(args)
        files = [f for f in git("diff", "--name-only", rng).splitlines() if f]
        msg = git("log", "--format=%B", rng)
    return [f for f in files if INSTRUCTION_FILES.search(f)], msg


def diff_for(path: str, args) -> str:
    if args.staged:
        return git("diff", "--cached", "--", path)
    return git("diff", range_for(args), "--", path)


def weakening(path: str, diff: str) -> list[str]:
    """Lines that carried a normative keyword and were removed or rewritten."""
    problems = []
    for line in diff.splitlines():
        if not line.startswith("-") or line.startswith("---"):
            continue
        text = line[1:].strip()
        if text and NORMATIVE.search(text):
            problems.append(f"{path}: rule line removed/rewritten -> {text[:110]}")
    return problems


def main() -> int:
    p = argparse.ArgumentParser()
    g = p.add_mutually_exclusive_group()
    g.add_argument("--staged", action="store_true", help="check staged changes only")
    g.add_argument("--rev", help="explicit git range, e.g. HEAD~1..HEAD")
    p.add_argument("--base", default="origin/main", help="base ref for the comparison")
    p.add_argument("--allow-unapproved", action="store_true",
                   help="report but do not block when approval trailer is missing")
    p.add_argument("--json", action="store_true")
    args = p.parse_args()

    try:
        files, msg = changed_files(args)
    except subprocess.CalledProcessError as e:
        print(f"agents-md-guard: git failed: {e.stderr.strip()[:200]}", file=sys.stderr)
        return 2

    if not files:
        if args.json:
            print(json.dumps({"ok": True, "instruction_files": []}))
        return 0

    approved = bool(APPROVAL.search(msg or ""))
    reports = []
    for f in files:
        try:
            d = diff_for(f, args)
        except subprocess.CalledProcessError:
            d = ""
        reports.append({"file": f, "weakening": weakening(f, d)})

    blocked = []
    if not approved and not args.allow_unapproved:
        blocked.append("missing 'Human-Reviewed-By: Name <email>' trailer in the commit")
    for r in reports:
        # --allow-unapproved is the documented "report but do not block" switch,
        # so it must also cover weakening, not only the missing trailer.
        if r["weakening"] and not approved and not args.allow_unapproved:
            blocked.append(f"{r['file']}: {len(r['weakening'])} normative line(s) removed or rewritten")

    ok = not blocked
    if args.json:
        print(json.dumps({"ok": ok, "approved": approved, "files": reports, "blocked": blocked},
                         ensure_ascii=False, indent=1))
    else:
        print(f"instruction files changed: {', '.join(files)}")
        print(f"human approval trailer: {'yes' if approved else 'NO'}")
        for r in reports:
            for w in r["weakening"]:
                print(f"  weakened: {w}")
        if ok:
            print("agents-md-guard: OK")
        else:
            print("agents-md-guard: BLOCKED")
            for b in blocked:
                print(f"  - {b}")
            print("\nFix: add a trailer to the commit message, e.g.")
            print("  git commit --amend -m \"...\" -m \"Human-Reviewed-By: Renato Schuster <renato@gamatrade.ba>\"")
            print("Or reword the rule explicitly instead of deleting it.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
