#!/usr/bin/env python3
"""
redact.py — PII & Secret Redaction Utility

Scans JSONL trace files (or arbitrary dicts) and replaces sensitive patterns
(emails, API keys, tokens, credit-card numbers) with [REDACTED] markers.

Usage:
    python -m pipeline.redact traces/Stripe_trace.jsonl
    # → overwrites in-place with redacted content
"""

import json
import re
import sys
from pathlib import Path

# ── Regex patterns for sensitive data ────────────────────────────────────────

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("email",       re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")),
    ("bearer",      re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)),
    ("jwt",         re.compile(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")),
    ("stripe_key",  re.compile(r"sk_(live|test)_[A-Za-z0-9_-]{8,}")),
    ("api_key_hex", re.compile(r"(?<![A-Za-z0-9])[A-Fa-f0-9]{32,}(?![A-Za-z0-9])")),
    ("credit_card", re.compile(r"\b(?:\d[ -]*?){13,19}\b")),
    ("aws_key",     re.compile(r"AKIA[0-9A-Z]{16}")),
]

# Field names whose values should always be fully redacted.
SENSITIVE_FIELDS: set[str] = {
    "token", "api_key", "apikey", "api-key", "secret", "password",
    "authorization", "x-api-key", "access_token", "refresh_token",
    "client_secret", "private_key", "secret_key",
}


def redact_value(value: str) -> str:
    """Apply all regex patterns to a string value."""
    for label, pattern in PATTERNS:
        value = pattern.sub(f"[REDACTED_{label.upper()}]", value)
    return value


def redact_dict(obj, *, _depth: int = 0):
    """Recursively redact sensitive data in a dict/list structure."""
    if _depth > 50:
        return obj
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k.lower() in SENSITIVE_FIELDS:
                out[k] = "[REDACTED]"
            else:
                out[k] = redact_dict(v, _depth=_depth + 1)
        return out
    if isinstance(obj, list):
        return [redact_dict(item, _depth=_depth + 1) for item in obj]
    if isinstance(obj, str):
        return redact_value(obj)
    return obj


def redact_trace(path: Path) -> Path:
    """Read a JSONL trace file, redact all entries, overwrite in place."""
    path = Path(path)
    lines = path.read_text().strip().split("\n")
    redacted = []
    for line in lines:
        if not line.strip():
            continue
        entry = json.loads(line)
        redacted.append(json.dumps(redact_dict(entry), ensure_ascii=False))
    path.write_text("\n".join(redacted) + "\n")
    return path


# ── CLI ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m pipeline.redact <trace.jsonl> [trace2.jsonl ...]")
        sys.exit(1)
    for fpath in sys.argv[1:]:
        p = Path(fpath)
        if not p.exists():
            print(f"⚠️  Skipping {fpath}: not found")
            continue
        redact_trace(p)
        print(f"✅ Redacted: {p}")
