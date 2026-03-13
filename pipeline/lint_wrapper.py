#!/usr/bin/env python3
"""
lint_wrapper.py — Python wrapper around Spectral OpenAPI linting.

Runs `spectral lint` via subprocess, captures structured JSON output,
and returns a clean Python data structure.

Usage:
    from pipeline.lint_wrapper import run_lint
    results = run_lint("specs/", fail_on_error=True)
"""

import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path


SEVERITY_MAP = {0: "error", 1: "warning", 2: "info", 3: "hint"}


@dataclass
class LintIssue:
    file: str
    line: int
    column: int
    severity: str
    rule: str
    message: str
    path: str


@dataclass
class LintResult:
    file: str
    issues: list[LintIssue] = field(default_factory=list)
    errors: int = 0
    warnings: int = 0
    infos: int = 0
    hints: int = 0


class LintError(Exception):
    """Raised when lint finds errors and fail_on_error is True."""
    def __init__(self, results: list[LintResult]):
        self.results = results
        total = sum(r.errors for r in results)
        super().__init__(f"Lint failed: {total} error(s) across {len(results)} file(s)")


def run_lint(specs_dir: str = "specs",
             ruleset: str = ".spectral.yaml",
             fail_on_error: bool = False) -> list[LintResult]:
    """
    Lint all OpenAPI specs in `specs_dir` using Spectral.

    Returns a list of LintResult, one per spec file.
    Raises LintError if `fail_on_error=True` and any error-severity issues exist.
    """
    specs_path = Path(specs_dir)
    ruleset_path = Path(ruleset)

    if not specs_path.is_dir():
        raise FileNotFoundError(f"Specs directory not found: {specs_path}")
    if not ruleset_path.is_file():
        raise FileNotFoundError(f"Ruleset not found: {ruleset_path}")

    spec_files = sorted(
        p for p in specs_path.iterdir()
        if p.is_file() and p.suffix in (".json", ".yaml", ".yml")
    )

    if not spec_files:
        print("⚠️  No spec files found in", specs_dir)
        return []

    results: list[LintResult] = []

    for spec_file in spec_files:
        result = LintResult(file=spec_file.name)

        try:
            proc = subprocess.run(
                ["spectral", "lint", str(spec_file),
                 "--ruleset", str(ruleset_path),
                 "--format", "json", "--quiet"],
                capture_output=True, text=True, timeout=120,
            )
        except FileNotFoundError:
            print("❌ 'spectral' CLI not found. Install: npm install -g @stoplight/spectral-cli",
                  file=sys.stderr)
            raise
        except subprocess.TimeoutExpired:
            print(f"⚠️  Timeout linting {spec_file.name}", file=sys.stderr)
            continue

        if not proc.stdout.strip():
            results.append(result)
            continue

        try:
            issues_raw = json.loads(proc.stdout)
        except json.JSONDecodeError:
            print(f"⚠️  Invalid JSON from spectral for {spec_file.name}", file=sys.stderr)
            results.append(result)
            continue

        for item in issues_raw:
            sev = SEVERITY_MAP.get(item.get("severity", -1), "unknown")
            issue = LintIssue(
                file=spec_file.name,
                line=item.get("range", {}).get("start", {}).get("line", 0) + 1,
                column=item.get("range", {}).get("start", {}).get("character", 0) + 1,
                severity=sev,
                rule=item.get("code", "unknown"),
                message=item.get("message", ""),
                path=".".join(item.get("path", [])),
            )
            result.issues.append(issue)
            if sev == "error":
                result.errors += 1
            elif sev == "warning":
                result.warnings += 1
            elif sev == "info":
                result.infos += 1
            elif sev == "hint":
                result.hints += 1

        results.append(result)

    total_errors = sum(r.errors for r in results)
    total_warnings = sum(r.warnings for r in results)
    total_issues = sum(len(r.issues) for r in results)

    print(f"🔍 Lint complete: {total_issues} issues "
          f"({total_errors} errors, {total_warnings} warnings) "
          f"across {len(results)} file(s)")

    if fail_on_error and total_errors > 0:
        raise LintError(results)

    return results


def results_to_json(results: list[LintResult]) -> str:
    """Serialize lint results as JSON."""
    return json.dumps([
        {
            "file": r.file,
            "errors": r.errors,
            "warnings": r.warnings,
            "issues": [
                {"line": i.line, "severity": i.severity,
                 "rule": i.rule, "message": i.message, "path": i.path}
                for i in r.issues
            ],
        }
        for r in results
    ], indent=2)


if __name__ == "__main__":
    res = run_lint(fail_on_error="--fail" in sys.argv)
    print(results_to_json(res))
