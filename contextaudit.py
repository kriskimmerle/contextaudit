#!/usr/bin/env python3
"""contextaudit - AI Agent Context Quality Analyzer.

Analyze agent instruction files (AGENTS.md, PROMPT.md, .cursorrules, specs/*)
for quality and effectiveness. Complementary to agentlint (security) —
this focuses on whether your instructions will produce good agent output.

Usage:
    python contextaudit.py [OPTIONS] [PATH]

    PATH defaults to current directory (scans for agent instruction files)

Options:
    -f, --file FILE      Specific file to audit
    -j, --json           JSON output
    -c, --ci             CI mode: exit 1 if grade below threshold
    -t, --threshold C    Minimum grade for CI mode (default: C)
    -v, --verbose        Show detailed findings with suggestions
    -q, --quiet          Only show grade
    --no-color           Disable color output
    -h, --help           Show help

Examples:
    contextaudit                      # Audit all instruction files in cwd
    contextaudit -f AGENTS.md -v      # Verbose audit of specific file
    contextaudit --ci --threshold B   # CI mode, require grade B+
    contextaudit --json               # JSON output
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

__version__ = "1.0.0"

# ── Severity ─────────────────────────────────────────────────────────────────

CRITICAL = "critical"
WARNING = "warning"
INFO = "info"
BONUS = "bonus"

SEVERITY_SCORES = {CRITICAL: 12, WARNING: 6, INFO: 3, BONUS: -4}

# ── Color helpers ────────────────────────────────────────────────────────────

_NO_COLOR = False


def _c(code: str, text: str) -> str:
    if _NO_COLOR or not sys.stdout.isatty():
        return text
    return f"\033[{code}m{text}\033[0m"


def red(t: str) -> str:
    return _c("91", t)


def yellow(t: str) -> str:
    return _c("93", t)


def green(t: str) -> str:
    return _c("92", t)


def cyan(t: str) -> str:
    return _c("96", t)


def dim(t: str) -> str:
    return _c("2", t)


def bold(t: str) -> str:
    return _c("1", t)


# ── File detection ───────────────────────────────────────────────────────────

INSTRUCTION_FILES = [
    # Primary instruction files
    "AGENTS.md",
    "CLAUDE.md",
    "CLAUDE.local.md",
    "COPILOT.md",
    "PROMPT.md",
    "PROMPT_plan.md",
    "PROMPT_build.md",
    ".cursorrules",
    ".cursorignore",
    ".windsurfrules",
    ".github/copilot-instructions.md",
    "codex.md",
    "CODEX.md",
    # Plan/spec files
    "IMPLEMENTATION_PLAN.md",
    "PLAN.md",
    "SPEC.md",
    "TASK.md",
]

SPEC_DIRS = ["specs", "spec", "requirements", "docs/specs"]


def find_instruction_files(project_dir: Path) -> list[Path]:
    """Find all agent instruction files in a project."""
    found = []

    # Check primary files
    for name in INSTRUCTION_FILES:
        p = project_dir / name
        if p.is_file():
            found.append(p)

    # Check spec directories
    for dirname in SPEC_DIRS:
        d = project_dir / dirname
        if d.is_dir():
            for f in sorted(d.iterdir()):
                if f.is_file() and f.suffix.lower() in (".md", ".txt", ".rst"):
                    found.append(f)

    return found


# ── File type classification ─────────────────────────────────────────────────


def classify_file(path: Path) -> str:
    """Classify an instruction file by its role."""
    name = path.name.lower()
    if name in ("agents.md", "claude.md", "claude.local.md", "copilot.md",
                ".cursorrules", ".windsurfrules", "codex.md"):
        return "system"  # System-level agent instructions
    elif name in ("prompt.md", "prompt_plan.md", "prompt_build.md"):
        return "prompt"  # Task-level prompts
    elif name in ("implementation_plan.md", "plan.md", "task.md"):
        return "plan"  # Implementation plans
    elif name in ("spec.md",) or "spec" in str(path.parent).lower():
        return "spec"  # Requirement specifications
    else:
        return "other"


# ── Text analysis helpers ────────────────────────────────────────────────────


def extract_code_blocks(text: str) -> list[dict]:
    """Extract fenced code blocks."""
    blocks = []
    in_block = False
    lang = ""
    content_lines = []
    start_line = 0

    for i, line in enumerate(text.split("\n"), 1):
        if re.match(r"^```", line):
            if in_block:
                blocks.append({
                    "language": lang,
                    "content": "\n".join(content_lines),
                    "line": start_line,
                })
                in_block = False
                content_lines = []
            else:
                in_block = True
                lang = line.strip("`").strip()
                start_line = i
                content_lines = []
        elif in_block:
            content_lines.append(line)

    return blocks


def word_count(text: str) -> int:
    """Count words excluding code blocks."""
    cleaned = re.sub(r"```[\s\S]*?```", "", text)
    cleaned = re.sub(r"`[^`]+`", "", cleaned)
    return len(cleaned.split())


def line_count(text: str) -> int:
    """Count non-empty lines."""
    return sum(1 for line in text.split("\n") if line.strip())


# ── Rules ────────────────────────────────────────────────────────────────────


class Finding:
    def __init__(
        self,
        rule_id: str,
        severity: str,
        message: str,
        file: str | None = None,
        line: int | None = None,
        suggestion: str | None = None,
    ):
        self.rule_id = rule_id
        self.severity = severity
        self.message = message
        self.file = file
        self.line = line
        self.suggestion = suggestion

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "rule": self.rule_id,
            "severity": self.severity,
            "message": self.message,
        }
        if self.file:
            d["file"] = self.file
        if self.line:
            d["line"] = self.line
        if self.suggestion:
            d["suggestion"] = self.suggestion
        return d


def audit_file(path: Path, file_type: str) -> list[Finding]:
    """Run quality rules on a single instruction file."""
    findings: list[Finding] = []
    fname = path.name

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        findings.append(Finding("C00", CRITICAL, f"Cannot read file", file=fname))
        return findings

    wc = word_count(text)
    lc = line_count(text)
    code_blocks = extract_code_blocks(text)
    text_lower = text.lower()
    lines = text.split("\n")

    # ── C01: Completion criteria ──────────────────────────────────────────
    completion_patterns = [
        r"\bwhen\s+(?:done|complete|finished)\b",
        r"\bcompletion\s+(?:criteria|condition|promise)\b",
        r"\b(?:exit|stop|end)\s+(?:when|condition|criteria)\b",
        r"\boutput\s*[:]\s*<",  # Output: <promise>
        r"\bsuccess\s+criteria\b",
        r"\bdefinition\s+of\s+done\b",
        r"\bacceptance\s+criteria\b",
        r"\btask_complete\b",
        r"\bloop_complete\b",
        r"\bpromise\b.*\bcomplete\b",
    ]
    has_completion = any(
        re.search(p, text_lower) for p in completion_patterns
    )
    if not has_completion and file_type in ("prompt", "spec"):
        findings.append(Finding(
            "C01", CRITICAL,
            "No completion criteria found",
            file=fname,
            suggestion="Define when the task is done: 'When complete: all tests pass, README updated'",
        ))
    elif not has_completion and file_type == "system":
        findings.append(Finding(
            "C01", WARNING,
            "No completion criteria pattern found",
            file=fname,
            suggestion="Consider adding guidance on when tasks are complete",
        ))

    # ── C02: Backpressure mechanism ───────────────────────────────────────
    backpressure_patterns = [
        r"\brun\s+(?:tests?|pytest|jest|mocha|cargo\s+test|go\s+test|npm\s+test)\b",
        r"\b(?:pytest|jest|mocha|unittest|rspec)\b",
        r"\b(?:lint|eslint|ruff|flake8|pylint|mypy|tsc)\b",
        r"\b(?:build|compile|make)\b",
        r"\btests?\s+(?:pass|passing|green)\b",
        r"\bbackpressure\b",
        r"\bvalidat(?:e|ion)\b",
        r"\bverif(?:y|ication)\b",
    ]
    has_backpressure = any(
        re.search(p, text_lower) for p in backpressure_patterns
    )
    if not has_backpressure:
        findings.append(Finding(
            "C02", CRITICAL,
            "No backpressure mechanism found (tests, lints, builds)",
            file=fname,
            suggestion="Add: 'Run tests before committing. Fix failures before proceeding.'",
        ))
    else:
        findings.append(Finding(
            "C02", BONUS,
            "Has backpressure mechanism (tests/lint/build)",
            file=fname,
        ))

    # ── C03: Scope boundaries ─────────────────────────────────────────────
    scope_patterns = [
        r"\bonly\s+(?:modify|edit|change|touch)\b",
        r"\bdo\s+not\s+(?:modify|edit|change|touch)\b",
        r"\bworking\s+director(?:y|ies)\b",
        r"\bfile\s*(?:s|path)?\s*[:]\s",
        r"\bscope\s*[:]\s",
        r"\brestrict(?:ed)?\s+to\b",
        r"\bproject\s+(?:root|dir|directory)\b",
        r"\bsrc/|lib/|tests?/|spec/",
    ]
    has_scope = any(re.search(p, text_lower) for p in scope_patterns)
    if not has_scope and file_type in ("prompt", "system"):
        findings.append(Finding(
            "C03", WARNING,
            "No scope boundaries defined",
            file=fname,
            suggestion="Specify which files/directories the agent should work in",
        ))

    # ── C04: Task granularity ─────────────────────────────────────────────
    # Check for numbered steps, checklist items, or phase definitions
    step_patterns = [
        r"^\s*\d+\.\s+",  # Numbered lists
        r"^\s*[-*]\s+\[[ x]\]",  # Checkboxes
        r"\bstep\s+\d\b",
        r"\bphase\s+\d\b",
        r"\btask\s+\d\b",
    ]
    has_steps = False
    step_count = 0
    for line in lines:
        for p in step_patterns:
            if re.match(p, line, re.I):
                has_steps = True
                step_count += 1
                break

    if not has_steps and wc > 100:
        findings.append(Finding(
            "C04", WARNING,
            "No structured task breakdown (numbered steps, checkboxes, phases)",
            file=fname,
            suggestion="Break instructions into numbered steps or checklist items",
        ))
    elif step_count >= 3:
        findings.append(Finding(
            "C04", BONUS,
            f"Well-structured task breakdown ({step_count} steps/items)",
            file=fname,
        ))

    # ── C05: Error handling guidance ──────────────────────────────────────
    error_patterns = [
        r"\bif\s+(?:error|fail|stuck|blocked|unable)\b",
        r"\bwhen\s+(?:error|fail|stuck|blocked)\b",
        r"\bon\s+failure\b",
        r"\bfallback\b",
        r"\berror\s+handling\b",
        r"\bif\s+(?:tests?\s+fail|build\s+fails?)\b",
        r"\bescalat(?:e|ion)\b",
        r"\bask\s+(?:for\s+help|the\s+user)\b",
    ]
    has_error_handling = any(
        re.search(p, text_lower) for p in error_patterns
    )
    if not has_error_handling:
        findings.append(Finding(
            "C05", INFO,
            "No error handling guidance",
            file=fname,
            suggestion="Add: 'If tests fail, debug and fix. If stuck after 3 attempts, stop and explain.'",
        ))

    # ── C06: Context size ─────────────────────────────────────────────────
    # Estimate tokens (~4 chars per token for English)
    estimated_tokens = len(text) // 4
    if estimated_tokens > 8000:
        findings.append(Finding(
            "C06", WARNING,
            f"Large instruction file (~{estimated_tokens:,} tokens). May consume too much context window",
            file=fname,
            suggestion="Keep under ~5,000 tokens. Move details to separate spec files.",
        ))
    elif estimated_tokens < 50 and file_type in ("prompt", "system"):
        findings.append(Finding(
            "C06", WARNING,
            f"Very short instruction file (~{estimated_tokens} tokens). May lack sufficient detail",
            file=fname,
            suggestion="Add more context: what to build, how to validate, when to stop",
        ))

    # ── C07: Commit instructions ──────────────────────────────────────────
    commit_patterns = [
        r"\bcommit\b",
        r"\bgit\s+(?:add|commit|push)\b",
        r"\bversion\s+control\b",
        r"\bsave\s+(?:progress|work)\b",
    ]
    has_commit = any(re.search(p, text_lower) for p in commit_patterns)
    if not has_commit and file_type in ("prompt", "system"):
        findings.append(Finding(
            "C07", INFO,
            "No commit/save instructions",
            file=fname,
            suggestion="Add: 'Commit after each completed task with a descriptive message'",
        ))

    # ── C08: Self-correction instructions ─────────────────────────────────
    self_correct_patterns = [
        r"\bcheck\s+(?:your|the)\s+(?:work|output|code)\b",
        r"\breview\s+(?:before|your)\b",
        r"\bverif(?:y|ication)\b",
        r"\bdouble[\s-]check\b",
        r"\bself[\s-]correct\b",
        r"\bread\s+(?:the|your|back)\b.*\b(?:before|after)\b",
        r"\bdon'?t\s+assume\b",
        r"\binvestigat(?:e|ion)\b.*\bbefore\b",
    ]
    has_self_correct = any(
        re.search(p, text_lower) for p in self_correct_patterns
    )
    if not has_self_correct:
        findings.append(Finding(
            "C08", INFO,
            "No self-correction instructions",
            file=fname,
            suggestion="Add: 'Read existing code before making changes. Don't assume not implemented.'",
        ))
    else:
        findings.append(Finding(
            "C08", BONUS,
            "Has self-correction/verification instructions",
            file=fname,
        ))

    # ── C09: Ambiguous language ───────────────────────────────────────────
    vague_patterns = [
        (r"\bmake\s+it\s+(?:better|good|nice|clean)\b", "make it better/good"),
        (r"\bimprove\s+(?:the|this|it)\b", "improve the/this"),
        (r"\bclean\s*up\b(?!\s+(?:by|using|with))", "clean up (without specifics)"),
        (r"\boptimize\b(?!\s+(?:by|using|for))", "optimize (without target)"),
        (r"\brefactor\b(?!\s+(?:by|to|using|into))", "refactor (without direction)"),
        (r"\bfix\s+(?:issues?|problems?|bugs?)\b(?!\s+(?:in|with|by|where))", "fix issues (without location)"),
        (r"\bas\s+needed\b", "as needed (ambiguous scope)"),
        (r"\bwhere\s+appropriate\b", "where appropriate (subjective)"),
    ]
    vague_found = []
    for i, line in enumerate(lines, 1):
        # Skip code blocks
        in_code = False
        for b in code_blocks:
            end_line = b["line"] + b["content"].count("\n") + 2
            if b["line"] <= i <= end_line:
                in_code = True
                break
        if in_code:
            continue

        for pattern, name in vague_patterns:
            if re.search(pattern, line, re.I):
                vague_found.append((i, name))

    if vague_found:
        examples = ", ".join(set(v[1] for v in vague_found[:3]))
        findings.append(Finding(
            "C09", WARNING,
            f"Ambiguous language found: {examples}",
            file=fname,
            line=vague_found[0][0],
            suggestion="Replace with specific, measurable instructions",
        ))

    # ── C10: Tool/command specification ───────────────────────────────────
    tool_patterns = [
        r"\b(?:python|node|npm|pip|cargo|go|ruby|make|docker)\s",
        r"\b(?:pytest|jest|mocha|rspec|unittest)\b",
        r"\b(?:ruff|eslint|flake8|pylint|mypy|tsc|clippy)\b",
        r"\b(?:git|gh|curl|wget)\s",
        r"\b(?:bash|sh|zsh)\s",
    ]
    has_tools = any(re.search(p, text_lower) for p in tool_patterns)
    if has_tools:
        findings.append(Finding(
            "C10", BONUS,
            "Specifies concrete tools/commands",
            file=fname,
        ))
    elif file_type in ("prompt", "system"):
        findings.append(Finding(
            "C10", INFO,
            "No specific tools or commands mentioned",
            file=fname,
            suggestion="Name specific tools: 'Run `pytest` for tests, `ruff check` for linting'",
        ))

    # ── C11: Examples included ────────────────────────────────────────────
    if code_blocks:
        findings.append(Finding(
            "C11", BONUS,
            f"Includes {len(code_blocks)} code example(s)",
            file=fname,
        ))

    # ── C12: Priority/ordering ────────────────────────────────────────────
    priority_patterns = [
        r"\bfirst\b.*\bthen\b",
        r"\bbefore\b.*\bafter\b",
        r"\bpriority\b",
        r"\bmost\s+important\b",
        r"\bstart\s+(?:with|by)\b",
        r"\border\b.*\b(?:matters?|important)\b",
    ]
    has_priority = any(
        re.search(p, text_lower) for p in priority_patterns
    )
    if has_priority:
        findings.append(Finding(
            "C12", BONUS,
            "Has task priority/ordering guidance",
            file=fname,
        ))

    # ── C13: One task per iteration (Ralph pattern) ───────────────────────
    one_task_patterns = [
        r"\bone\s+task\b",
        r"\bsingle\s+task\b",
        r"\bone\s+thing\s+at\s+a\s+time\b",
        r"\bpick\s+(?:the\s+)?(?:most\s+important|one|next)\b",
        r"\batomic\b",
    ]
    has_one_task = any(
        re.search(p, text_lower) for p in one_task_patterns
    )
    if has_one_task:
        findings.append(Finding(
            "C13", BONUS,
            "Follows single-task-per-iteration pattern",
            file=fname,
        ))

    # ── C14: Subagent/delegation instructions ─────────────────────────────
    delegation_patterns = [
        r"\bsubagent\b",
        r"\bdelegate\b",
        r"\bspawn\b",
        r"\bfan\s+out\b",
        r"\bparallel\b.*\btask\b",
    ]
    has_delegation = any(
        re.search(p, text_lower) for p in delegation_patterns
    )
    if has_delegation:
        findings.append(Finding(
            "C14", BONUS,
            "Includes subagent/delegation instructions",
            file=fname,
        ))

    # ── C15: File/content duplication ─────────────────────────────────────
    # Check if the same instruction appears multiple times
    seen_instructions = set()
    duplicates = 0
    for line in lines:
        stripped = line.strip().lower()
        if len(stripped) > 30 and not stripped.startswith("#") and not stripped.startswith("```"):
            if stripped in seen_instructions:
                duplicates += 1
            seen_instructions.add(stripped)

    if duplicates > 2:
        findings.append(Finding(
            "C15", INFO,
            f"Repeated instructions found ({duplicates} duplicates)",
            file=fname,
            suggestion="Remove duplicate instructions to save context window space",
        ))

    return findings


def audit_project(project_dir: Path) -> tuple[list[Finding], list[Path]]:
    """Run project-level checks and return all findings."""
    findings: list[Finding] = []
    files = find_instruction_files(project_dir)

    if not files:
        findings.append(Finding(
            "P01", CRITICAL,
            "No agent instruction files found",
            suggestion="Create an AGENTS.md or CLAUDE.md with project-specific agent instructions",
        ))
        return findings, files

    # ── P02: Has system-level instructions ────────────────────────────────
    file_types = {classify_file(f): f for f in files}
    if "system" not in file_types:
        findings.append(Finding(
            "P02", WARNING,
            "No system-level instruction file (AGENTS.md, CLAUDE.md)",
            suggestion="Create AGENTS.md with project conventions, build commands, and agent guidelines",
        ))

    # ── P03: Has spec files ───────────────────────────────────────────────
    specs = [f for f in files if classify_file(f) == "spec"]
    if specs:
        findings.append(Finding(
            "P03", BONUS,
            f"Has {len(specs)} spec file(s)",
        ))

    # ── P04: Has implementation plan ──────────────────────────────────────
    plans = [f for f in files if classify_file(f) == "plan"]
    if plans:
        findings.append(Finding(
            "P04", BONUS,
            "Has implementation plan",
        ))

    # Audit each file
    for f in files:
        ftype = classify_file(f)
        file_findings = audit_file(f, ftype)
        findings.extend(file_findings)

    return findings, files


# ── Grading ──────────────────────────────────────────────────────────────────


def calculate_grade(findings: list[Finding]) -> tuple[str, int]:
    """Calculate grade from findings."""
    score = 100
    for f in findings:
        score -= SEVERITY_SCORES.get(f.severity, 0)
    score = max(0, min(100, score))

    if score >= 90:
        grade = "A"
    elif score >= 80:
        grade = "B"
    elif score >= 65:
        grade = "C"
    elif score >= 50:
        grade = "D"
    else:
        grade = "F"

    return grade, score


GRADE_COLORS = {"A": green, "B": green, "C": yellow, "D": yellow, "F": red}

SEVERITY_ICONS = {CRITICAL: "🔴", WARNING: "🟡", INFO: "🔵", BONUS: "🟢"}


# ── Output ───────────────────────────────────────────────────────────────────


def print_text_report(
    project_dir: Path,
    findings: list[Finding],
    files: list[Path],
    grade: str,
    score: int,
    quiet: bool = False,
    verbose: bool = False,
) -> None:
    """Print human-readable report."""
    color_fn = GRADE_COLORS.get(grade, dim)

    print()
    print(bold(f"  contextaudit v{__version__}"))
    print(f"  {dim(str(project_dir))}")
    print()

    # Files found
    if files:
        print(f"  Files analyzed: {len(files)}")
        for f in files:
            ftype = classify_file(f)
            rel = f.relative_to(project_dir) if f.is_relative_to(project_dir) else f.name
            print(f"    {dim('•')} {rel} {dim(f'({ftype})')}")
        print()

    # Grade
    print(f"  Grade: {color_fn(bold(grade))} ({score}/100)")
    print()

    if quiet:
        return

    # Findings
    severity_order = {CRITICAL: 0, WARNING: 1, INFO: 2, BONUS: 3}
    sorted_findings = sorted(
        findings, key=lambda f: (severity_order.get(f.severity, 99), f.file or "")
    )

    issues = [f for f in sorted_findings if f.severity != BONUS]
    bonuses = [f for f in sorted_findings if f.severity == BONUS]

    if issues:
        print(f"  Issues ({len(issues)}):")
        for f in issues:
            icon = SEVERITY_ICONS.get(f.severity, "⚪")
            file_str = f" [{f.file}]" if f.file else ""
            line_str = f" (line {f.line})" if f.line else ""
            print(f"    {icon} [{f.rule_id}]{file_str}: {f.message}{line_str}")
            if verbose and f.suggestion:
                print(f"       💡 {dim(f.suggestion)}")
        print()

    if bonuses:
        print(f"  Strengths ({len(bonuses)}):")
        for f in bonuses:
            file_str = f" [{f.file}]" if f.file else ""
            print(f"    🟢{file_str} {f.message}")
        print()

    # Summary
    counts = {}
    for f in issues:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    parts = []
    for sev in [CRITICAL, WARNING, INFO]:
        if sev in counts:
            parts.append(f"{counts[sev]} {sev}")
    if parts:
        print(f"  Summary: {', '.join(parts)}")
    print()


def print_json_report(
    project_dir: Path,
    findings: list[Finding],
    files: list[Path],
    grade: str,
    score: int,
) -> None:
    """Print JSON report."""
    result = {
        "directory": str(project_dir),
        "grade": grade,
        "score": score,
        "files": [
            {
                "path": str(f.relative_to(project_dir) if f.is_relative_to(project_dir) else f),
                "type": classify_file(f),
            }
            for f in files
        ],
        "findings": [f.to_dict() for f in findings],
        "counts": {
            "critical": sum(1 for f in findings if f.severity == CRITICAL),
            "warning": sum(1 for f in findings if f.severity == WARNING),
            "info": sum(1 for f in findings if f.severity == INFO),
            "bonus": sum(1 for f in findings if f.severity == BONUS),
        },
    }
    print(json.dumps(result, indent=2))


# ── CLI ──────────────────────────────────────────────────────────────────────


def main() -> int:
    global _NO_COLOR

    parser = argparse.ArgumentParser(
        prog="contextaudit",
        description="AI Agent Context Quality Analyzer",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Project directory (default: current directory)",
    )
    parser.add_argument(
        "-f", "--file",
        help="Specific instruction file to audit",
    )
    parser.add_argument(
        "-j", "--json",
        action="store_true",
        help="JSON output",
    )
    parser.add_argument(
        "-c", "--ci",
        action="store_true",
        help="CI mode: exit 1 if grade below threshold",
    )
    parser.add_argument(
        "-t", "--threshold",
        default="C",
        choices=["A", "B", "C", "D", "F"],
        help="Minimum grade for CI mode (default: C)",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Show suggestions for each finding",
    )
    parser.add_argument(
        "-q", "--quiet",
        action="store_true",
        help="Only show grade",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable color output",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"contextaudit {__version__}",
    )

    args = parser.parse_args()

    if args.no_color:
        _NO_COLOR = True

    project_dir = Path(args.path).resolve()

    if args.file:
        # Single file mode
        filepath = Path(args.file).resolve()
        if not filepath.is_file():
            print(f"Error: {filepath} not found", file=sys.stderr)
            return 1
        ftype = classify_file(filepath)
        findings = audit_file(filepath, ftype)
        files = [filepath]
        # Use parent dir for project context
        project_dir = filepath.parent
    else:
        if not project_dir.is_dir():
            print(f"Error: {project_dir} is not a directory", file=sys.stderr)
            return 1
        findings, files = audit_project(project_dir)

    grade, score = calculate_grade(findings)

    if args.json:
        print_json_report(project_dir, findings, files, grade, score)
    else:
        print_text_report(
            project_dir, findings, files, grade, score,
            quiet=args.quiet, verbose=args.verbose,
        )

    if args.ci:
        grade_order = {"A": 0, "B": 1, "C": 2, "D": 3, "F": 4}
        if grade_order.get(grade, 99) > grade_order.get(args.threshold, 2):
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
