#!/usr/bin/env python3
"""
generate_workflows_batch.py — Scalable LLM-Powered Workflow Generator

Generates N distinct workflows for a given API by sending small,
randomized clusters of endpoints to the LLM. 
Statefully appends to `workflows/registry/<api>_workflows.json` until
the requested quota is reached. Includes automatic retries for rate limits.

Usage:
    python pipeline/generate_workflows_batch.py specs/stripe.yaml --api-name Stripe -n 20
"""

import argparse
import json
import os
import random
import sys
import time
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

from dotenv import load_dotenv
from openai import OpenAI, RateLimitError

REPO_ROOT = Path(__file__).resolve().parent.parent
REGISTRY_DIR = REPO_ROOT / "workflows" / "registry"

GEMINI_MODEL = "gemini-3.1-pro-preview"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"

BATCH_PROMPT = """\
You are an expert API testing architect. Given the OpenAPI specification summary below, \
design a set of realistic, multi-step workflows that an LLM agent should execute to test this API's \
"Agentic Readiness" — i.e., how well it can be autonomously navigated.

SPEC SUMMARY:
{spec_summary}

REQUIREMENTS:
1. Generate exactly {batch_size} distinct workflows.
2. For each workflow, select 2-5 endpoints from the spec summary that form a coherent, multi-step chain (CRUD, search→act).
3. Write a detailed prompt (3-8 sentences) that describes a realistic task with:
   - Concrete test values (emails, names, IDs) — use obviously synthetic data
   - Conditional logic ("if X, do Y; otherwise Z")
   - At least one branch or error-handling instruction
4. The prompt must reference specific endpoint behaviors.
5. "allowed_endpoints" must contain ONLY the path portion (e.g. "/v1/charges"). Do NOT include HTTP methods.

RESPOND WITH EXACTLY A JSON ARRAY OF OBJECTS (no markdown, no explanation):
[
  {{
    "api_name": "{api_name}",
    "spec_file": "{spec_filename}",
    "prompt": "<detailed multi-step prompt>",
    "allowed_endpoints": ["/path/one", "/path/two"]
  }},
  ...
]
"""

# ── Helpers ──────────────────────────────────────────────────────────────────

def load_spec(filepath: str) -> dict:
    with open(filepath, "r", encoding="utf-8") as f:
        if filepath.endswith(".json"):
            return json.load(f)
        return yaml.safe_load(f)

def summarize_spec_subset(spec: dict, subset_paths: list[str]) -> str:
    """Summarize only a specific subset of paths to encourage diversity."""
    lines = []
    info = spec.get("info", {})
    lines.append(f"API: {info.get('title', 'Unknown')}")
    if info.get("description"):
        lines.append(f"Description: {info['description'][:300]}")

    schemes = spec.get("components", {}).get("securitySchemes", {})
    if schemes:
        auth_summary = [f"  {name}: type={s.get('type')}" for name, s in schemes.items()]
        lines.append("Authentication:\n" + "\n".join(auth_summary))

    lines.append(f"\nEndpoints ({len(subset_paths)} provided for this batch):")
    lines.append(f"{'Method':<8} {'Path':<50} {'Summary'}")
    lines.append("-" * 100)

    paths = spec.get("paths", {})
    for path in subset_paths:
        methods = paths.get(path)
        if not isinstance(methods, dict): continue
        for method in ("get", "post", "put", "patch", "delete"):
            if method not in methods: continue
            op = methods[method]
            summary = op.get("summary", op.get("operationId", ""))[:80]
            lines.append(f"{method.upper():<8} {path:<50} {summary}")

    return "\n".join(lines)

def load_registry(api_name: str) -> list[dict]:
    REGISTRY_DIR.mkdir(parents=True, exist_ok=True)
    registry_file = REGISTRY_DIR / f"{api_name}_workflows.json"
    if registry_file.exists():
        try:
             with open(registry_file, "r") as f:
                 return json.load(f)
        except json.JSONDecodeError:
             return []
    return []

def save_registry(api_name: str, workflows: list[dict]):
    REGISTRY_DIR.mkdir(parents=True, exist_ok=True)
    registry_file = REGISTRY_DIR / f"{api_name}_workflows.json"
    with open(registry_file, "w") as f:
        json.dump(workflows, f, indent=2, ensure_ascii=False)
        f.write("\n")

# ── Generator Loop ───────────────────────────────────────────────────────────

def generate_batch(client: OpenAI, spec: dict, api_name: str, spec_filename: str, batch_size: int, cluster_size: int = 20) -> list[dict]:
    # Select a random subset of paths
    all_paths = list(spec.get("paths", {}).keys())
    if not all_paths: return []
    subset_paths = random.sample(all_paths, min(cluster_size, len(all_paths)))
    
    spec_summary = summarize_spec_subset(spec, subset_paths)
    prompt = BATCH_PROMPT.format(
        spec_summary=spec_summary,
        batch_size=batch_size,
        api_name=api_name,
        spec_filename=spec_filename,
    )

    print(f"🤖 Requesting batch of {batch_size} workflows (clustered over {len(subset_paths)} paths)...")
    
    backoff = 2
    for attempt in range(5):
        try:
            response = client.chat.completions.create(
                model=GEMINI_MODEL,
                messages=[
                    {"role": "system", "content": "You are an API testing architect. Respond ONLY with a valid JSON array. No markdown fences."},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.7,
            )
            raw = response.choices[0].message.content.strip()
            if raw.startswith("```"):
                raw = raw.split("\n", 1)[1]
                if raw.endswith("```"): raw = raw[:-3]
                raw = raw.strip()
            
            workflows = json.loads(raw)
            if not isinstance(workflows, list):
                raise ValueError("LLM did not return a JSON array.")
            
            # Clean up paths just in case
            import re
            spec_paths = set(all_paths)
            valid_workflows = []
            for wf in workflows:
                cleaned = []
                for ep in wf.get("allowed_endpoints", []):
                    ep = re.sub(r'^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+', '', ep, flags=re.IGNORECASE)
                    if not ep.startswith('/'): ep = '/' + ep
                    if ep in spec_paths: cleaned.append(ep)
                if cleaned:
                    wf["allowed_endpoints"] = cleaned
                    wf["api_name"] = api_name
                    wf["spec_file"] = spec_filename
                    valid_workflows.append(wf)
                    
            return valid_workflows

        except RateLimitError:
            print(f"   ⏳ Rate limited. Backing off for {backoff}s...")
            time.sleep(backoff)
            backoff *= 2
        except (json.JSONDecodeError, ValueError) as e:
            print(f"   ⚠️ Bad JSON format from LLM: {e}")
            time.sleep(2)
        except Exception as e:
            print(f"   ❌ API Error: {e}")
            time.sleep(2)
            
    print("   ❌ Failed to generate batch after max retries.")
    return []

# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Generate N diverse workflows for an API spec")
    parser.add_argument("spec", help="Path to the OpenAPI spec")
    parser.add_argument("--api-name", required=True, help="API Name (e.g. Stripe)")
    parser.add_argument("-n", "--count", type=int, required=True, help="Target total number of workflows")
    args = parser.parse_args()

    load_dotenv(REPO_ROOT / "keys.env")
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print("❌ GEMINI_API_KEY not found in keys.env", file=sys.stderr)
        sys.exit(1)

    spec = load_spec(args.spec)
    spec_filename = Path(args.spec).name
    client = OpenAI(api_key=api_key, base_url=GEMINI_BASE_URL)

    existing = load_registry(args.api_name)
    current_count = len(existing)
    
    if current_count >= args.count:
        print(f"✅ Registry already has {current_count} tools for {args.api_name}. No more generation needed.")
        sys.exit(0)

    target_needed = args.count - current_count
    print(f"📊 {args.api_name}: Have {current_count}, need {target_needed} more to reach {args.count}")

    while target_needed > 0:
        batch_size = min(3, target_needed) # Request max 3 per LLM call to prevent parsing crashes
        new_wfs = generate_batch(client, spec, args.api_name, spec_filename, batch_size)
        
        if not new_wfs:
            print("❌ Stopping generation loop due to repeated failures.")
            break
            
        print(f"   ✓ Generated {len(new_wfs)} valid workflows in this batch.")
        existing.extend(new_wfs)
        save_registry(args.api_name, existing)
        target_needed -= len(new_wfs)
        
        if target_needed > 0:
            time.sleep(2) # Small safety pause between successful requests
            
    print(f"✅ Done. {args.api_name} registry now holds {len(existing)} workflows.")

if __name__ == "__main__":
    main()
