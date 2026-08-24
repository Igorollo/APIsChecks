#!/usr/bin/env python3
"""
check_no_secrets.py — Pre-commit hook to block secrets from entering git.

Scans staged files for common API key patterns and sensitive filenames.
Exit 0 = clean, exit 1 = secrets detected.

Usage (pre-commit hook):
    python pipeline/check_no_secrets.py <file1> <file2> ...
"""

import re
import sys
from pathlib import Path

# Files that must NEVER be committed.
BLOCKED_FILENAMES = {"keys.env", ".env", ".env.local", ".env.production"}

# Patterns that indicate a leaked secret (applied to file content).
SECRET_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("Stripe secret key",  re.compile(r"sk_(live|test)_[A-Za-z0-9_-]{8,}")),
    ("AWS access key",     re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Generic Bearer tok", re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]{20,}=*")),
    ("JWT token",          re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.")),
    ("Private key header", re.compile(r"-----BEGIN (RSA |EC |DSA )?PRIVATE KEY-----")),
]


def check_file(filepath: str) -> list[str]:
    """Return a list of violation messages for a single file."""
    p = Path(filepath)
    violations = []

    # Check blocked filenames.
    if p.name in BLOCKED_FILENAMES:
        violations.append(f"🚫 BLOCKED FILE: {filepath} — must not be committed")
        return violations

    # Skip binary files.
    try:
        content = p.read_text(errors="ignore")
    except Exception:
        return violations

    for label, pattern in SECRET_PATTERNS:
        matches = pattern.findall(content)
        if matches:
            violations.append(
                f"🔑 {label} found in {filepath} ({len(matches)} match(es))"
            )

    return violations


def main() -> int:
    files = sys.argv[1:]
    if not files:
        return 0

    all_violations = []
    for f in files:
        all_violations.extend(check_file(f))

    if all_violations:
        print("⛔ SECRET CHECK FAILED — the following issues were found:\n")
        for v in all_violations:
            print(f"  {v}")
        print("\n❌ Commit blocked. Remove secrets before committing.")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
