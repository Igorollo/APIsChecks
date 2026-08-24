#!/usr/bin/env python3
"""
validate_workflows.py — Stage 0: Validate & Create workflows.json

Validates that workflows.json is well-formed:
  - Required fields present (api_name, spec_file, prompt, allowed_endpoints)
  - spec_file actually exists in specs/
  - allowed_endpoints are found in the spec
  - No duplicate api_names
  - Prompt is non-trivial (> 20 chars)

Can also scaffold a new workflow entry interactively.

Usage:
    python pipeline/validate_workflows.py                    # Validate
    python pipeline/validate_workflows.py --scaffold Twilio   # Add new entry
"""

import json
import os
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = REPO_ROOT / "workflows" / "registry"
SPECS_DIR = REPO_ROOT / "specs"

REQUIRED_FIELDS = {"api_name", "spec_file", "prompt", "allowed_endpoints"}

# Minimal valid workflow for reference / smoke testing.
EXAMPLE_WORKFLOW = {
    "api_name": "Postman_Echo",
    "spec_file": "postman_echo.yaml",
    "prompt": "Send a GET request to the /get endpoint with query parameter 'foo=bar'. Return the response args.",
    "allowed_endpoints": ["/get", "/post"],
}


# ── Spec Loader ─────────────────────────────────────────────────────────────

def _load_spec(filepath: str) -> dict:
    """Load a JSON or YAML spec file."""
    with open(filepath, "r", encoding="utf-8") as f:
        if filepath.endswith(".json"):
            return json.load(f)
        if yaml is None:
            raise ImportError("PyYAML is required: pip install pyyaml")
        return yaml.safe_load(f)


def _get_spec_paths(spec: dict) -> set[str]:
    """Extract all path keys from a spec."""
    return set(spec.get("paths", {}).keys())


# ── Validator ────────────────────────────────────────────────────────────────

class ValidationError:
    def __init__(self, workflow_idx: int, api_name: str, message: str, severity: str = "error"):
        self.workflow_idx = workflow_idx
        self.api_name = api_name
        self.message = message
        self.severity = severity  # "error" or "warning"

    def __str__(self):
        icon = "❌" if self.severity == "error" else "⚠️"
        return f"  {icon} [{self.api_name}] {self.message}"


def validate_workflows(workflows_dir: str | Path = WORKFLOWS_DIR,
                        specs_dir: str | Path = SPECS_DIR) -> list[ValidationError]:
    """
    Validate workflow JSON files against schema rules and spec files.
    Returns a list of ValidationError — empty list means valid.
    """
    workflows_dir = Path(workflows_dir)
    specs_dir = Path(specs_dir)
    errors: list[ValidationError] = []

    # 1. Source exists. Accept either a registry directory or one JSON file.
    if not workflows_dir.exists():
        return [ValidationError(0, "N/A", f"Workflow source not found: {workflows_dir}")]

    workflows = []
    workflow_files = [workflows_dir] if workflows_dir.is_file() else list(workflows_dir.glob("*_workflows.json"))
    for wf_file in workflow_files:
        try:
            with open(wf_file) as f:
                data = json.load(f)
                if not isinstance(data, list):
                    errors.append(ValidationError(0, "N/A", f"{wf_file.name} must be a JSON array"))
                    continue
                workflows.extend(data)
        except json.JSONDecodeError as e:
            errors.append(ValidationError(0, "N/A", f"Invalid JSON in {wf_file.name}: {e}"))

    if len(workflows) == 0:
        return [ValidationError(0, "N/A", "workflows registry is empty — add at least one workflow")]

    # 2. Per-workflow validation.
    seen_workflows: set[str] = set()

    for idx, wf in enumerate(workflows):
        name = wf.get("api_name", f"workflow[{idx}]")

        # Required fields.
        missing = REQUIRED_FIELDS - set(wf.keys())
        if missing:
            errors.append(ValidationError(idx, name, f"Missing required field(s): {', '.join(sorted(missing))}"))
            continue

        # Multiple workflows may target the same API, but exact duplicate
        # definitions add no coverage and usually indicate generation drift.
        fingerprint = json.dumps(wf, sort_keys=True, separators=(",", ":"))
        if fingerprint in seen_workflows:
            errors.append(ValidationError(idx, name, "Duplicate workflow definition"))
        seen_workflows.add(fingerprint)

        # spec_file exists.
        spec_path = specs_dir / wf["spec_file"]
        if not spec_path.exists():
            errors.append(ValidationError(idx, name, f"Spec file not found: specs/{wf['spec_file']}"))
        else:
            # Endpoints exist in spec.
            try:
                spec = _load_spec(str(spec_path))
                spec_paths = _get_spec_paths(spec)
                for ep in wf["allowed_endpoints"]:
                    if ep not in spec_paths:
                        errors.append(ValidationError(
                            idx, name, f"Endpoint '{ep}' not found in spec (available: {len(spec_paths)} paths)",
                            severity="warning",
                        ))
            except Exception as e:
                errors.append(ValidationError(idx, name, f"Could not parse spec: {e}"))

        # allowed_endpoints non-empty.
        if not wf.get("allowed_endpoints"):
            errors.append(ValidationError(idx, name, "allowed_endpoints is empty"))

        # Prompt is non-trivial.
        prompt = wf.get("prompt", "")
        if len(prompt) < 20:
            errors.append(ValidationError(idx, name,
                f"Prompt too short ({len(prompt)} chars) — should be a detailed instruction"))

        # Prompt mentions at least one endpoint (heuristic).
        endpoints_mentioned = any(
            ep.split("/")[-1].strip("{}") in prompt.lower()
            for ep in wf.get("allowed_endpoints", [])
            if len(ep.split("/")[-1].strip("{}")) > 2
        )
        if not endpoints_mentioned:
            errors.append(ValidationError(idx, name,
                "Prompt doesn't reference any endpoint name — consider being more specific",
                severity="warning",
            ))

        # Prompt contains hardcoded date literals (common cause of 404s
        # when dates fall outside the API's supported range).
        date_patterns = [
            # YYMMDD: 2-digit year, month 01-12, day 01-31
            (r"'(\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))'", "YYMMDD"),
            (r"'(\d{4}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))'", "YYYYMMDD"),
            (r"'\d{4}-\d{2}-\d{2}'", "YYYY-MM-DD"),
            (r"'\d{2}\.\d{2}\.\d{4}'", "DD.MM.YYYY"),
            (r"'\d{2}/\d{2}/\d{4}'", "MM/DD/YYYY"),
        ]
        for pattern, fmt in date_patterns:
            matches = re.findall(pattern, prompt)
            if matches:
                errors.append(ValidationError(idx, name,
                    f"Prompt contains hardcoded date ({fmt}: {matches[0]!r}) "
                    f"— use relative dates (e.g. 'today's date') to avoid "
                    f"time-dependent 404s",
                    severity="warning",
                ))

    return errors


# ── Scaffold ─────────────────────────────────────────────────────────────────

def scaffold_workflow(api_name: str, spec_file: str = "",
                       endpoints: list[str] | None = None,
                       prompt: str = "") -> dict:
    """Create a minimal workflow entry."""
    return {
        "api_name": api_name,
        "spec_file": spec_file or f"{api_name.lower()}.yaml",
        "prompt": prompt or f"TODO: Describe a multi-step task for the {api_name} API.",
        "allowed_endpoints": endpoints or [],
    }


def add_workflow_to_file(workflow: dict,
                          workflows_dir: str | Path = WORKFLOWS_DIR):
    """Append a workflow entry to its registry file."""
    workflows_dir = Path(workflows_dir)
    api_name = workflow["api_name"]
    wf_path = workflows_dir if workflows_dir.suffix == ".json" else workflows_dir / f"{api_name}_workflows.json"
    wf_path.parent.mkdir(parents=True, exist_ok=True)

    if wf_path.exists():
        with open(wf_path) as f:
            workflows = json.load(f)
    else:
        workflows = []

    workflows.append(workflow)
    with open(wf_path, "w") as f:
        json.dump(workflows, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print(f"✅ Added workflow '{api_name}' to {wf_path}")


# ── CLI ──────────────────────────────────────────────────────────────────────

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Validate or scaffold workflows.json")
    parser.add_argument("--scaffold", metavar="API_NAME",
                         help="Scaffold a new workflow entry for the given API")
    parser.add_argument("--spec-file", default="",
                         help="Spec filename for scaffold (default: <api_name>.yaml)")
    parser.add_argument("--workflows", default=str(WORKFLOWS_DIR),
                         help="Path to workflows directory")
    args = parser.parse_args()

    if args.scaffold:
        wf = scaffold_workflow(args.scaffold, spec_file=args.spec_file)
        add_workflow_to_file(wf, args.workflows)
        print(f"\n📝 Scaffolded entry:\n{json.dumps(wf, indent=2)}")
        print("\n⚠️  Remember to fill in the prompt and allowed_endpoints!")
        return

    # Validation mode.
    print("🔍 Validating workflows registry...\n")
    errors = validate_workflows(args.workflows)

    if not errors:
        # Count workflows.
        count = 0
        for wf_file in Path(args.workflows).glob("*_workflows.json"):
            with open(wf_file) as f:
                count += len(json.load(f))
        print(f"✅ workflows registry is valid ({count} workflow(s))")
        sys.exit(0)
    else:
        real_errors = [e for e in errors if e.severity == "error"]
        warnings = [e for e in errors if e.severity == "warning"]
        for e in errors:
            print(str(e))
        print(f"\n{'❌' if real_errors else '⚠️'} "
              f"{len(real_errors)} error(s), {len(warnings)} warning(s)")
        sys.exit(1 if real_errors else 0)


if __name__ == "__main__":
    main()
