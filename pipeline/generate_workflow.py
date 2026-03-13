#!/usr/bin/env python3
"""
generate_workflow.py — LLM-Powered Workflow Generator

Given a new OpenAPI spec dropped into specs/, this script uses Gemini
to intelligently generate a multi-step workflow entry:
  1. Parses the spec to extract paths, operations, descriptions, and auth
  2. Sends a structured summary to Gemini Pro
  3. Gemini selects the best 2-5 endpoints for a realistic multi-step task
  4. Gemini writes a detailed, branching prompt
  5. The result is validated and appended to workflows.json

Usage:
    python pipeline/generate_workflow.py specs/twilio.yaml
    python pipeline/generate_workflow.py specs/twilio.yaml --api-name Twilio
    python pipeline/generate_workflow.py specs/twilio.yaml --preview  # show without saving
"""

import argparse
import json
import os
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

from dotenv import load_dotenv
from openai import OpenAI

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_FILE = REPO_ROOT / "workflows.json"

GEMINI_MODEL = "gemini-3.1-pro-preview"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"


# ── Spec Summarizer ──────────────────────────────────────────────────────────

def load_spec(filepath: str) -> dict:
    """Load a JSON or YAML OpenAPI spec."""
    with open(filepath, "r", encoding="utf-8") as f:
        if filepath.endswith(".json"):
            return json.load(f)
        if yaml is None:
            raise ImportError("PyYAML required: pip install pyyaml")
        return yaml.safe_load(f)


def summarize_spec(spec: dict, max_endpoints: int = 40) -> str:
    """
    Build a concise text summary of the spec for the LLM.
    Includes: title, description, auth, and a table of endpoints.
    """
    lines = []
    info = spec.get("info", {})
    lines.append(f"API: {info.get('title', 'Unknown')}")
    if info.get("description"):
        desc = info["description"][:300]
        lines.append(f"Description: {desc}")

    # Servers
    servers = spec.get("servers", [])
    if servers:
        lines.append(f"Base URL: {servers[0].get('url', 'N/A')}")

    # Auth
    schemes = spec.get("components", {}).get("securitySchemes", {})
    if schemes:
        auth_summary = []
        for name, s in schemes.items():
            auth_summary.append(f"  {name}: type={s.get('type')}, scheme={s.get('scheme', 'N/A')}")
        lines.append("Authentication:\n" + "\n".join(auth_summary))

    # Endpoints
    paths = spec.get("paths", {})
    lines.append(f"\nEndpoints ({len(paths)} total, showing up to {max_endpoints}):")
    lines.append(f"{'Method':<8} {'Path':<50} {'Summary'}")
    lines.append("-" * 100)

    count = 0
    for path, methods in sorted(paths.items()):
        if count >= max_endpoints:
            lines.append(f"  ... and {len(paths) - count} more endpoints")
            break
        if not isinstance(methods, dict):
            continue
        for method in ("get", "post", "put", "patch", "delete"):
            if method not in methods:
                continue
            op = methods[method]
            summary = op.get("summary", op.get("operationId", ""))[:80]
            lines.append(f"{method.upper():<8} {path:<50} {summary}")
            count += 1

    return "\n".join(lines)


# ── Gemini Workflow Generation ───────────────────────────────────────────────

GENERATION_PROMPT = """\
You are an expert API testing architect. Given the OpenAPI specification summary below, \
design a realistic, multi-step workflow that an LLM agent should execute to test this API's \
"Agentic Readiness" — i.e., how well it can be autonomously navigated.

SPEC SUMMARY:
{spec_summary}

REQUIREMENTS:
1. Select 2-5 endpoints that form a coherent, multi-step workflow (CRUD chain, search→act, etc.)
2. Write a detailed prompt (3-8 sentences) that describes a realistic task with:
   - Concrete test values (emails, names, IDs) — use obviously synthetic data
   - Conditional logic ("if X, do Y; otherwise Z")
   - At least one branch or error-handling instruction
3. The prompt must reference specific endpoint behaviors, not generic instructions
4. Prefer workflows that test: search/list → read → create/update → verify

CRITICAL: "allowed_endpoints" must contain ONLY the path portion (e.g. "/v1/charges", "/v3/ipgeo").
Do NOT include HTTP methods ("GET", "POST", etc.) — just the path.

RESPOND WITH EXACTLY THIS JSON (no markdown, no explanation):
{{
  "api_name": "<short name, e.g. Stripe, Twilio>",
  "spec_file": "{spec_filename}",
  "prompt": "<detailed multi-step prompt>",
  "allowed_endpoints": ["/path/one", "/path/two"]
}}
"""


def generate_workflow(spec_path: str, api_name: str | None = None) -> dict:
    """
    Use Gemini to generate a workflow entry from an OpenAPI spec.
    Returns a validated workflow dict.
    """
    # Load keys.
    load_dotenv(REPO_ROOT / "keys.env")
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise EnvironmentError("GEMINI_API_KEY not found in keys.env")

    # Load and summarize spec.
    spec = load_spec(spec_path)
    spec_summary = summarize_spec(spec)
    spec_filename = Path(spec_path).name

    # Override api_name if provided.
    if api_name:
        spec_summary = f"API Name Override: {api_name}\n\n" + spec_summary

    print(f"📄 Spec: {spec_filename}")
    print(f"📊 Extracted {len(spec.get('paths', {}))} endpoints")
    print(f"🤖 Sending to {GEMINI_MODEL}...")

    # Call Gemini.
    client = OpenAI(api_key=api_key, base_url=GEMINI_BASE_URL)

    response = client.chat.completions.create(
        model=GEMINI_MODEL,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are an API testing architect. Respond ONLY with valid JSON. "
                    "No markdown, no explanation, no code fences."
                ),
            },
            {
                "role": "user",
                "content": GENERATION_PROMPT.format(
                    spec_summary=spec_summary,
                    spec_filename=spec_filename,
                ),
            },
        ],
        temperature=0.3,  # Low for deterministic-ish output
    )

    raw = response.choices[0].message.content.strip()
    # Strip markdown fences if the model wraps it.
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1]
        if raw.endswith("```"):
            raw = raw[:-3]
        raw = raw.strip()

    tokens = response.usage
    print(f"✅ Response received ({tokens.total_tokens if tokens else '?'} tokens)")

    # Parse and validate.
    try:
        workflow = json.loads(raw)
    except json.JSONDecodeError as e:
        print(f"\n❌ Gemini returned invalid JSON:\n{raw[:500]}", file=sys.stderr)
        raise ValueError(f"Failed to parse Gemini response: {e}") from e

    # Apply overrides.
    if api_name:
        workflow["api_name"] = api_name
    workflow["spec_file"] = spec_filename

    # Validate required fields.
    required = {"api_name", "spec_file", "prompt", "allowed_endpoints"}
    missing = required - set(workflow.keys())
    if missing:
        raise ValueError(f"Generated workflow missing fields: {missing}")

    # Clean endpoints: strip HTTP method prefixes if the LLM included them.
    import re
    cleaned = []
    for ep in workflow["allowed_endpoints"]:
        # Strip patterns like "GET ", "POST ", etc.
        ep = re.sub(r'^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+', '', ep, flags=re.IGNORECASE)
        # Ensure leading slash.
        if ep and not ep.startswith('/'):
            ep = '/' + ep
        cleaned.append(ep)
    workflow["allowed_endpoints"] = cleaned

    # Validate endpoints exist in spec.
    spec_paths = set(spec.get("paths", {}).keys())
    bad_endpoints = [ep for ep in workflow["allowed_endpoints"] if ep not in spec_paths]
    if bad_endpoints:
        print(f"⚠️  Warning: {len(bad_endpoints)} endpoint(s) not found in spec: {bad_endpoints}")
        print("   Removing invalid endpoints...")
        workflow["allowed_endpoints"] = [
            ep for ep in workflow["allowed_endpoints"] if ep in spec_paths
        ]
        if not workflow["allowed_endpoints"]:
            raise ValueError("All generated endpoints were invalid — spec may be too unusual")

    return workflow


# ── CLI ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Generate a workflow entry from an OpenAPI spec using Gemini",
    )
    parser.add_argument("spec", help="Path to the OpenAPI spec file (JSON or YAML)")
    parser.add_argument("--api-name", help="Override the API name (default: auto-inferred)")
    parser.add_argument("--preview", action="store_true",
                         help="Show the generated workflow without saving")
    parser.add_argument("--workflows", default=str(WORKFLOWS_FILE),
                         help="Path to workflows.json (default: ./workflows.json)")
    args = parser.parse_args()

    if not os.path.exists(args.spec):
        print(f"❌ Spec file not found: {args.spec}", file=sys.stderr)
        sys.exit(1)

    try:
        workflow = generate_workflow(args.spec, api_name=args.api_name)
    except Exception as e:
        print(f"\n❌ Generation failed: {e}", file=sys.stderr)
        sys.exit(1)

    print(f"\n{'─' * 60}")
    print("Generated Workflow:")
    print(f"{'─' * 60}")
    print(json.dumps(workflow, indent=2))
    print(f"{'─' * 60}\n")

    if args.preview:
        print("(Preview mode — not saved)")
        return

    # Append to workflows.json
    wf_path = Path(args.workflows)
    if wf_path.exists():
        with open(wf_path) as f:
            workflows = json.load(f)
    else:
        workflows = []

    # Check for duplicate api_name.
    existing_names = {w["api_name"] for w in workflows}
    if workflow["api_name"] in existing_names:
        print(f"⚠️  '{workflow['api_name']}' already exists in {wf_path.name}. Overwrite? [y/N] ", end="")
        if input().strip().lower() != "y":
            print("Aborted.")
            return
        workflows = [w for w in workflows if w["api_name"] != workflow["api_name"]]

    workflows.append(workflow)
    with open(wf_path, "w") as f:
        json.dump(workflows, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print(f"✅ Saved to {wf_path} ({len(workflows)} workflow(s) total)")

    # Run validation.
    from pipeline.validate_workflows import validate_workflows
    errors = validate_workflows(wf_path)
    if errors:
        real_errors = [e for e in errors if e.severity == "error"]
        if real_errors:
            print(f"\n⚠️  Post-generation validation found {len(real_errors)} error(s):")
            for e in real_errors:
                print(f"  {e}")


if __name__ == "__main__":
    main()
