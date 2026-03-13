"""
slice_specs.py — OpenAPI 3.x Spec Slicer with Recursive $ref Resolution

Reads workflows.json, and for each workflow:
  1. Loads the full OpenAPI spec.
  2. Keeps only the paths listed in allowed_endpoints.
  3. Recursively crawls all $ref pointers from those paths to collect
     only the transitively-referenced components (schemas, parameters,
     securitySchemes, requestBodies, responses, headers).
  4. Writes a minimal sliced spec that is still internally consistent
     (every $ref in the output resolves to a definition in the output).

Design decisions:
  - Pure Python, no third-party OpenAPI libraries. prance fully inlines
    $refs (opposite of what we want), openapi-core is a validator.
    Our $ref graph walk is ~40 lines and handles the predictable
    #/components/<section>/<name> JSON Pointer format used by OAS 3.x.
  - ZERO try/except blocks. Any error (missing file, broken $ref,
    malformed JSON) crashes immediately with a traceback.
"""

import glob
import json
import os
import sys

import yaml  # PyYAML — must be installed; crashes with ImportError if not.

WORKFLOWS_DIR = "workflows/registry"
SPECS_DIR = "specs"
OUT_DIR = os.path.join(SPECS_DIR, "sliced")

# Top-level keys that are always preserved (small, required for validity).
ALWAYS_KEEP = {"openapi", "info", "servers", "security", "tags", "externalDocs"}

# Component sub-sections that can contain $ref targets.
COMPONENT_SECTIONS = {
    "schemas", "parameters", "securitySchemes",
    "requestBodies", "responses", "headers", "links", "callbacks",
}


# ── File I/O ────────────────────────────────────────────────────────────────

def load_spec(filepath: str) -> dict:
    """Load a JSON or YAML OpenAPI spec. Crashes on any I/O or parse error."""
    with open(filepath, "r", encoding="utf-8") as f:
        if filepath.endswith(".json"):
            return json.load(f)
        if filepath.endswith((".yaml", ".yml")):
            return yaml.safe_load(f)
    raise ValueError(f"Unsupported file extension: {filepath}")


def save_spec(data: dict, filepath: str) -> None:
    """Write a spec to JSON or YAML. Crashes on any I/O error."""
    with open(filepath, "w", encoding="utf-8") as f:
        if filepath.endswith(".json"):
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            return
        if filepath.endswith((".yaml", ".yml")):
            yaml.dump(data, f, sort_keys=False, default_flow_style=False,
                      allow_unicode=True)
            return
    raise ValueError(f"Unsupported file extension: {filepath}")


# ── $ref Collector ──────────────────────────────────────────────────────────

def collect_refs(obj) -> set[str]:
    """Walk a JSON-like object tree and return all $ref strings found."""
    refs = set()
    if isinstance(obj, dict):
        if "$ref" in obj:
            refs.add(obj["$ref"])
        for value in obj.values():
            refs.update(collect_refs(value))
    elif isinstance(obj, list):
        for item in obj:
            refs.update(collect_refs(item))
    return refs


def resolve_pointer(root: dict, pointer: str) -> dict:
    """
    Resolve a JSON Pointer like '#/components/schemas/Customer' against root.
    Crashes with KeyError if the target does not exist.
    """
    parts = pointer.lstrip("#/").split("/")
    node = root
    for part in parts:
        if part not in node:
            raise KeyError(
                f"Broken $ref: '{pointer}' — key '{part}' not found. "
                f"Available keys at this level: {list(node.keys())}"
            )
        node = node[part]
    return node


def compute_transitive_refs(root: dict, seed_refs: set[str]) -> set[str]:
    """
    Starting from seed_refs, recursively resolve each $ref in root and
    collect any nested $refs it contains. Returns the full transitive
    closure of all $ref strings reachable from the seeds.
    """
    all_refs = set()
    queue = list(seed_refs)
    while queue:
        ref = queue.pop()
        if ref in all_refs:
            continue
        all_refs.add(ref)
        # Only resolve internal JSON Pointers; skip external file refs.
        if not ref.startswith("#/"):
            continue
        target = resolve_pointer(root, ref)
        nested = collect_refs(target)
        for nr in nested:
            if nr not in all_refs:
                queue.append(nr)
    return all_refs


# ── Spec Slicer ─────────────────────────────────────────────────────────────

def parse_ref_location(ref: str) -> tuple[str, str] | None:
    """
    Parse '#/components/schemas/Customer' → ('schemas', 'Customer').
    Returns None for refs that don't point into components/.
    """
    if not ref.startswith("#/components/"):
        return None
    parts = ref[len("#/components/"):].split("/", 1)
    if len(parts) != 2:
        return None
    return (parts[0], parts[1])


def slice_spec(full_spec: dict, allowed_endpoints: list[str],
               api_name: str, spec_filename: str) -> dict:
    """
    Build a minimal spec containing only the allowed endpoints and their
    transitively-referenced component definitions.
    """
    original_paths = full_spec.get("paths", {})

    # ── 1. Extract allowed paths ────────────────────────────────────────
    sliced_paths = {}
    for endpoint in allowed_endpoints:
        if endpoint not in original_paths:
            raise ValueError(
                f"[{api_name}] Endpoint '{endpoint}' not found in "
                f"'{spec_filename}'. Available paths ({len(original_paths)}): "
                f"{list(original_paths.keys())[:20]}..."
            )
        sliced_paths[endpoint] = original_paths[endpoint]

    # ── 2. Collect seed $refs from the sliced paths ─────────────────────
    seed_refs = collect_refs(sliced_paths)

    # Also collect $refs from top-level security (if present), since
    # those point into components/securitySchemes.
    if "security" in full_spec:
        seed_refs.update(collect_refs(full_spec["security"]))

    # ── 3. Compute transitive closure ───────────────────────────────────
    all_refs = compute_transitive_refs(full_spec, seed_refs)

    # ── 4. Build minimal components ─────────────────────────────────────
    full_components = full_spec.get("components", {})
    sliced_components: dict = {}

    for ref in all_refs:
        parsed = parse_ref_location(ref)
        if parsed is None:
            continue
        section, name = parsed
        if section not in full_components:
            raise KeyError(
                f"[{api_name}] $ref '{ref}' points to components/{section} "
                f"which does not exist in '{spec_filename}'."
            )
        if name not in full_components[section]:
            raise KeyError(
                f"[{api_name}] $ref '{ref}' points to "
                f"components/{section}/{name} which does not exist in "
                f"'{spec_filename}'. Available: "
                f"{list(full_components[section].keys())[:15]}..."
            )
        sliced_components.setdefault(section, {})[name] = (
            full_components[section][name]
        )

    # ── 5. Preserve securitySchemes referenced by name ──────────────────
    # OpenAPI security requirements reference scheme names directly
    # (not via $ref), e.g. {"BearerAuth": []}. We need to detect these.
    security_blocks = []
    if "security" in full_spec:
        security_blocks.append(full_spec["security"])
    for path_item in sliced_paths.values():
        for operation in path_item.values():
            if isinstance(operation, dict) and "security" in operation:
                security_blocks.append(operation["security"])
    if security_blocks and "securitySchemes" in full_components:
        for sec_block in security_blocks:
            if isinstance(sec_block, list):
                for req in sec_block:
                    if isinstance(req, dict):
                        for scheme_name in req:
                            if scheme_name in full_components["securitySchemes"]:
                                sliced_components.setdefault(
                                    "securitySchemes", {}
                                )[scheme_name] = (
                                    full_components["securitySchemes"][scheme_name]
                                )

    # ── 6. Assemble output ──────────────────────────────────────────────
    sliced = {}
    for key in ALWAYS_KEEP:
        if key in full_spec:
            sliced[key] = full_spec[key]

    sliced["paths"] = sliced_paths

    if sliced_components:
        sliced["components"] = sliced_components

    return sliced


# ── Main ────────────────────────────────────────────────────────────────────

def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Schema slicer")
    parser.add_argument("--api", help="Specific API name to run (e.g. Stripe)")
    parser.add_argument("--workflow-index", type=str, help="The 0-based index of the workflow to run")
    args = parser.parse_args()

    if not os.path.exists(WORKFLOWS_DIR):
        raise FileNotFoundError(
            f"Workflows directory not found: {os.path.abspath(WORKFLOWS_DIR)}"
        )

    workflows = []
    for wf_file in glob.glob(os.path.join(WORKFLOWS_DIR, "*_workflows.json")):
        with open(wf_file, "r", encoding="utf-8") as f:
            workflows.extend(json.load(f))

    if args.api is not None and args.workflow_index is not None:
        # Filter down exactly to the target workflow
        filtered = [w for w in workflows if w["api_name"] == args.api]
        if str(args.workflow_index) == "all":
            workflows = filtered
        elif 0 <= int(args.workflow_index) < len(filtered):
            workflows = [filtered[int(args.workflow_index)]]
        else:
            print(f"⚠️ Error: Workflow index {args.workflow_index} is out of bounds for API {args.api}.")
            sys.exit(1)

    os.makedirs(OUT_DIR, exist_ok=True)

    # Group workflows by API to union allowed endpoints
    from collections import defaultdict
    api_groups = defaultdict(lambda: {"spec_file": "", "allowed_endpoints": set()})

    for wf in workflows:
        api_name: str = wf["api_name"]
        api_groups[api_name]["spec_file"] = wf["spec_file"]
        api_groups[api_name]["allowed_endpoints"].update(wf["allowed_endpoints"])

    for api_name, group in api_groups.items():
        spec_filename: str = group["spec_file"]
        allowed: list[str] = list(group["allowed_endpoints"])

        spec_path = os.path.join(SPECS_DIR, spec_filename)

        if not os.path.exists(spec_path):
            raise FileNotFoundError(
                f"[{api_name}] Spec file not found: "
                f"{os.path.abspath(spec_path)}"
            )

        print(f"Processing {api_name} ({spec_filename})...")
        full_spec = load_spec(spec_path)

        sliced = slice_spec(full_spec, allowed, api_name, spec_filename)

        # Stats
        orig_schema_count = len(
            full_spec.get("components", {}).get("schemas", {})
        )
        sliced_schema_count = len(
            sliced.get("components", {}).get("schemas", {})
        )
        orig_path_count = len(full_spec.get("paths", {}))
        sliced_path_count = len(sliced.get("paths", {}))

        out_path = os.path.join(OUT_DIR, f"sliced_{spec_filename}")
        save_spec(sliced, out_path)

        print(
            f"  → {out_path}\n"
            f"    Paths:   {sliced_path_count}/{orig_path_count}\n"
            f"    Schemas: {sliced_schema_count}/{orig_schema_count}"
        )

    print("\nDone. All specs sliced successfully.")


if __name__ == "__main__":
    main()
