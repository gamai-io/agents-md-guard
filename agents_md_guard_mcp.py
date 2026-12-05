#!/usr/bin/env python3
"""MCP (Model Context Protocol) server for agents-md-guard.

Speaks JSON-RPC 2.0 over stdio, so any MCP client (Claude Desktop, Cursor,
OpenCode, Glama, ...) can lint agent instruction files and run the guard on a
git range without an SDK and without third-party dependencies.

Tools:
  agents_md_check            -- lint one file / text, or run the guard on a git range
  agents_md_rules            -- the rule set: guarded files, normative keywords, codes
  agents_md_fix_suggestions  -- concrete rewrite hints for the findings

Protocol: https://modelcontextprotocol.io/specification (2025-06-18 core, stdio).
No third-party dependencies.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

from agents_md_guard import APPROVAL, INSTRUCTION_FILES, NORMATIVE

SERVER_NAME = "agents-md-guard"
SERVER_VERSION = "0.1.0"
PROTOCOL = "2025-06-18"

GUARD = Path(__file__).resolve().with_name("agents_md_guard.py")

# A line that reads like an instruction but leaves the agent free to ignore it.
WEAK = re.compile(
    r"\b(may|might|can|could|should|try to|optionally|prefer(?:ably)?|if possible|nice to)\b"
    r"|\b(može|mogao bi|po mogućnosti|preporučeno|ako je moguće)\b",
    re.I,
)
NEGATED = re.compile(
    r"\b(MUST\s+NOT|NEVER|FORBIDDEN|DO\s+NOT|NE\s+SMIJE|NIKAD|ZABRANJENO)\b", re.I
)
BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+")
STOP = {"the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "is", "are",
        "be", "it", "this", "that", "with", "as", "at", "by", "not", "da", "se",
        "je", "su", "na", "za", "u", "i", "ili", "ne", "od", "sa", "koji", "koja"}

MAX_RULES = 60        # beyond this the file competes with itself for attention
MAX_RULE_CHARS = 240  # a rule nobody finishes reading is not a rule

RULES: List[Dict[str, str]] = [
    {
        "code": "no_rules",
        "severity": "error",
        "description": "The file contains no normative keyword, so nothing in it is binding.",
        "fix": "State at least one rule with MUST / NEVER / DO NOT / OBAVEZNO / NIKAD.",
    },
    {
        "code": "weak_rule",
        "severity": "warning",
        "description": "A bullet reads like a rule but uses permissive wording (may, should, optionally).",
        "fix": "Replace the modal with MUST / MUST NOT, or delete the bullet.",
    },
    {
        "code": "negation_conflict",
        "severity": "error",
        "description": "Two rules cover the same action, one requiring it and one forbidding it.",
        "fix": "Keep one of the two rules and delete the other.",
    },
    {
        "code": "duplicate_rule",
        "severity": "warning",
        "description": "The same rule is stated twice; later edits tend to change only one copy.",
        "fix": "Merge the duplicates into one line.",
    },
    {
        "code": "long_rule",
        "severity": "warning",
        "description": "A rule line is longer than %d characters." % MAX_RULE_CHARS,
        "fix": "Split it into one imperative sentence per line.",
    },
    {
        "code": "too_many_rules",
        "severity": "warning",
        "description": "More than %d normative rules; attention per rule collapses." % MAX_RULES,
        "fix": "Keep the rules that prevent damage and move the rest to a linked document.",
    },
    {
        "code": "unapproved_rule_file",
        "severity": "info",
        "description": "The file name is not one of the guarded instruction files.",
        "fix": "Name it AGENTS.md, CLAUDE.md, .cursorrules or .github/copilot-instructions.md.",
    },
    {
        "code": "empty_file",
        "severity": "error",
        "description": "The file exists but has no content.",
        "fix": "Write the rules, or delete the file so it stops implying a policy.",
    },
]

CODES = {r["code"]: r for r in RULES}


def _norm(line: str) -> str:
    return re.sub(r"[^a-z0-9\u00c0-\u024f ]+", " ", line.lower()).strip()


def _tokens(line: str) -> set:
    return {w for w in re.findall(r"[a-z0-9\u00c0-\u024f]{4,}", line.lower()) if w not in STOP}


def _excerpt(line: str, limit: int = 140) -> str:
    text = line.strip()
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def lint_text(text: str, name: str | None = None) -> Dict[str, Any]:
    """Deterministic static lint of one instruction file. No git, no network."""
    lines = text.splitlines()
    findings: List[Dict[str, Any]] = []

    def add(code: str, lineno: int, line: str) -> None:
        findings.append({
            "code": code,
            "severity": CODES[code]["severity"],
            "line": lineno,
            "excerpt": _excerpt(line),
            "message": CODES[code]["description"],
        })

    if not text.strip():
        add("empty_file", 0, "")
        return _summary(findings, lines, text, name)

    rule_lines: List[tuple] = []
    for i, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or HEADING.match(raw):
            continue
        if NORMATIVE.search(line):
            rule_lines.append((i, line))
            if len(line) > MAX_RULE_CHARS:
                add("long_rule", i, line)
        elif BULLET.match(raw) and WEAK.search(line):
            add("weak_rule", i, line)

    if not rule_lines:
        add("no_rules", 0, "")

    seen: Dict[str, int] = {}
    for i, line in rule_lines:
        key = _norm(BULLET.sub("", line))
        if len(key) < 12:
            continue
        if key in seen:
            add("duplicate_rule", i, line)
        else:
            seen[key] = i

    for a in range(len(rule_lines)):
        for b in range(a + 1, len(rule_lines)):
            (ia, la), (ib, lb) = rule_lines[a], rule_lines[b]
            ta, tb = _tokens(la), _tokens(lb)
            if not ta or not tb:
                continue
            overlap = len(ta & tb) / min(len(ta), len(tb))
            if overlap >= 0.75 and bool(NEGATED.search(la)) != bool(NEGATED.search(lb)):
                add("negation_conflict", ib, lb)
                findings[-1]["conflicts_with_line"] = ia

    if len(rule_lines) > MAX_RULES:
        add("too_many_rules", rule_lines[MAX_RULES][0], rule_lines[MAX_RULES][1])

    if name and not INSTRUCTION_FILES.search(name.replace("\\", "/")):
        add("unapproved_rule_file", 0, name)

    return _summary(findings, lines, text, name)


def _summary(findings, lines, text, name) -> Dict[str, Any]:
    findings.sort(key=lambda f: (f["line"], f["code"]))
    errors = sum(1 for f in findings if f["severity"] == "error")
    warnings = sum(1 for f in findings if f["severity"] == "warning")
    return {
        "ok": errors == 0,
        "file": name,
        "lines": len(lines),
        "chars": len(text),
        "normative_rules": sum(1 for ln in lines if NORMATIVE.search(ln)),
        "errors": errors,
        "warnings": warnings,
        "findings": findings,
    }


def check(args: Dict[str, Any]) -> Dict[str, Any]:
    """Static lint when given path/text; git diff mode when given rev/base/staged."""
    repo = args.get("repo")
    rev = args.get("rev")
    staged = bool(args.get("staged"))
    base = args.get("base")
    if repo or rev or staged or base:
        return _diff_check(repo=repo, rev=rev, base=base, staged=staged,
                           allow_unapproved=bool(args.get("allow_unapproved")))

    text = args.get("text")
    path = args.get("path")
    if text is None and not path:
        raise ValueError("provide 'path', 'text', or a git mode ('repo' + 'rev'/'base'/'staged')")
    if text is None:
        p = Path(str(path)).expanduser()
        if not p.is_file():
            raise ValueError("not a file: %s" % p)
        text = p.read_text(encoding="utf-8", errors="replace")
        name = str(p)
    else:
        name = str(path) if path else None
    return lint_text(str(text), name)


def _diff_check(repo, rev, base, staged, allow_unapproved) -> Dict[str, Any]:
    cwd = str(Path(str(repo or ".")).expanduser().resolve())
    if not Path(cwd).is_dir():
        raise ValueError("not a directory: %s" % cwd)
    cmd = [sys.executable, str(GUARD), "--json"]
    if staged:
        cmd.append("--staged")
    elif rev:
        cmd += ["--rev", str(rev)]
    else:
        cmd += ["--base", str(base or "origin/main")]
    if allow_unapproved:
        cmd.append("--allow-unapproved")
    done = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=60)
    try:
        payload = json.loads(done.stdout or "{}")
    except json.JSONDecodeError:
        payload = {"ok": False, "raw": done.stdout[-2000:]}
    payload["mode"] = "diff"
    payload["exit_code"] = done.returncode
    if done.stderr.strip():
        payload["stderr"] = done.stderr.strip()[-1000:]
    return payload


def fix_suggestions(args: Dict[str, Any]) -> Dict[str, Any]:
    report = check(args)
    suggestions = []
    for f in report.get("findings", []):
        rule = CODES.get(f["code"])
        if not rule:
            continue
        suggestions.append({
            "line": f["line"],
            "code": f["code"],
            "severity": f["severity"],
            "current": f["excerpt"],
            "suggestion": rule["fix"],
        })
    return {"ok": report.get("ok", False), "file": report.get("file"),
            "suggestions": suggestions, "count": len(suggestions)}


TOOLS = [
    {
        "name": "agents_md_check",
        "description": (
            "Lint an agent instruction file (AGENTS.md, CLAUDE.md, .cursorrules, "
            "copilot-instructions.md) for rules that are not binding: missing normative "
            "keywords, weak wording, duplicated rules, contradictions, oversized files. "
            "With 'repo' + 'rev'/'base'/'staged' it runs the real diff gate instead and "
            "reports whether a commit weakens a rule or lacks the Human-Reviewed-By trailer."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "instruction file to lint"},
                "text": {"type": "string", "description": "inline file content instead of a path"},
                "repo": {"type": "string", "description": "repository for diff mode"},
                "rev": {"type": "string", "description": "git range, e.g. HEAD~1..HEAD"},
                "base": {"type": "string", "description": "base ref, default origin/main"},
                "staged": {"type": "boolean", "description": "check staged changes only"},
                "allow_unapproved": {"type": "boolean", "description": "report but do not block"},
            },
        },
    },
    {
        "name": "agents_md_rules",
        "description": (
            "Return the rule set agents-md-guard enforces: guarded file names, normative "
            "keywords (EN + BS), the human approval trailer, lint codes and exit codes."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "agents_md_fix_suggestions",
        "description": (
            "Lint the same input as agents_md_check and return one concrete rewrite hint "
            "per finding, with the offending line."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "text": {"type": "string"},
            },
        },
    },
]


def call_tool(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "agents_md_check":
        return check(args)
    if name == "agents_md_rules":
        return {
            "guarded_files": INSTRUCTION_FILES.pattern,
            "normative_keywords": NORMATIVE.pattern,
            "approval_trailer": APPROVAL.pattern,
            "approval_example": "Human-Reviewed-By: Renato Schuster <renato@gamatrade.ba>",
            "lint_rules": RULES,
            "exit_codes": {"0": "ok", "1": "blocked", "2": "usage error"},
            "tools": [t["name"] for t in TOOLS],
        }
    if name == "agents_md_fix_suggestions":
        return fix_suggestions(args)
    raise ValueError("unknown tool: %s" % name)


def _reply(msg_id: Any, result: Any) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result},
                                ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _error(msg_id: Any, code: int, message: str) -> None:
    sys.stdout.write(json.dumps(
        {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}) + "\n")
    sys.stdout.flush()


def handle(msg: Dict[str, Any]) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        _reply(msg_id, {
            "protocolVersion": PROTOCOL,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })
        return
    if method in ("notifications/initialized", "notifications/cancelled"):
        return
    if method == "ping":
        _reply(msg_id, {})
        return
    if method == "tools/list":
        _reply(msg_id, {"tools": TOOLS})
        return
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            result = call_tool(str(name), args if isinstance(args, dict) else {})
            _reply(msg_id, {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                            "isError": False})
        except Exception as exc:  # noqa: BLE001 - surface the error to the client
            _reply(msg_id, {"content": [{"type": "text", "text": "error: %s" % exc}],
                            "isError": True})
        return
    if msg_id is not None:
        _error(msg_id, -32601, "method not found: %s" % method)


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        if isinstance(msg, list):
            for m in msg:
                handle(m)
        else:
            handle(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
