#!/usr/bin/env python3
"""
capacity_planner.py — Estimate Workflow Generation Capacity

Reads all OpenAPI specifications in the `specs/` directory and analyzes
the number of available paths and operations. It provides a recommended
upper bound on how many workflows you should generate (`-n`) for each API
to achieve good coverage without excessive repetition.
"""

import glob
import json
import os
import sys

try:
    import yaml
except ImportError:
    yaml = None


def load_spec(filepath: str) -> dict:
    with open(filepath, "r", encoding="utf-8") as f:
        if filepath.endswith(".json"):
            return json.load(f)
        if yaml and filepath.endswith((".yaml", ".yml")):
            return yaml.safe_load(f)
    raise ValueError(f"Unsupported or unparseable file: {filepath}")


def analyze_specs(specs_dir: str = "specs"):
    print("📊 API Workflow Capacity Planner")
    print("=" * 80)
    print(f"{'API Spec':<30} | {'Paths':<8} | {'Operations':<10} | {'Rec. Workflows (-n)':<20}")
    print("-" * 80)

    total_paths = 0
    total_ops = 0
    total_rec = 0

    # Grab all yaml/json files built directly in specs/, not subdirectories
    spec_files = []
    for ext in ("*.yaml", "*.yml", "*.json"):
        spec_files.extend(glob.glob(os.path.join(specs_dir, ext)))

    for filepath in sorted(spec_files):
        # Skip sliced specs if they accidentally ended up in the root
        if "sliced_" in filepath:
            continue

        filename = os.path.basename(filepath)
        try:
            spec = load_spec(filepath)
            paths = spec.get("paths", {})
            
            num_paths = len(paths)
            num_ops = 0
            for path, methods in paths.items():
                if isinstance(methods, dict):
                    num_ops += sum(1 for m in methods if m.lower() in ["get", "post", "put", "patch", "delete"])
            
            # Recommendation logic:
            # We assume an average of 3 endpoints per workflow.
            # To get full coverage of all paths, we need at least num_paths / 3.
            # To get diverse combinations without overwhelming redundancy, capping at ~num_paths is a good rule of thumb.
            # If the API is very small (e.g., 2 paths), we just need 1 workflow.
            rec_workflows = max(1, num_paths)
            
            total_paths += num_paths
            total_ops += num_ops
            total_rec += rec_workflows

            print(f"{filename[0:28]:<30} | {num_paths:<8} | {num_ops:<10} | {rec_workflows:<20}")

        except Exception as e:
            print(f"{filename[0:28]:<30} | {'ERROR':<8} | {'ERROR':<10} | {str(e)[:20]}")

    print("-" * 80)
    print(f"{'TOTAL':<30} | {total_paths:<8} | {total_ops:<10} | {total_rec:<20}")
    print("=" * 80)
    print("\n💡 Tip: Run `python pipeline/generate_workflows_batch.py specs/<filename> --api-name <Name> -n <Rec. Workflows>`")
    print("   to generate the recommended number of diverse test cases for an API.")


if __name__ == "__main__":
    if yaml is None:
        print("❌ Error: PyYAML is missing. Please run: pip install pyyaml", file=sys.stderr)
        sys.exit(1)
        
    specs_dir = "specs"
    if not os.path.exists(specs_dir):
        print(f"❌ Error: Directory '{specs_dir}' not found.", file=sys.stderr)
        sys.exit(1)

    analyze_specs(specs_dir)
