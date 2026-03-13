import glob
import json
import os
import re
import sys
import httpx
from dotenv import load_dotenv

# We only need yaml to parse the OpenAPI specs
try:
    import yaml
except ImportError:
    print("❌ Error: PyYAML is missing. Please run: pip install pyyaml", file=sys.stderr)
    sys.exit(1)

def load_spec(filepath: str) -> dict:
    with open(filepath, "r", encoding="utf-8") as f:
        if filepath.endswith(".json"):
            return json.load(f)
        if filepath.endswith((".yaml", ".yml")):
            return yaml.safe_load(f)
    raise ValueError(f"Unsupported file extension: {filepath}")

def extract_env_var_name(api_name: str, suffix: str = "API_KEY") -> str:
    """Build an environment variable name from the API name and an optional suffix."""
    clean_name = re.sub(r'[^A-Z0-9]', '_', api_name.upper())
    return f"{clean_name}_{suffix.upper()}"


def _suffix_from_scheme(scheme: dict, scheme_name: str) -> str:
    """Derive an env-var suffix from the scheme's x-key-type or its name."""
    key_type = scheme.get("x-key-type", "").strip()
    if key_type:
        return re.sub(r'[^A-Z0-9]', '_', key_type.upper())
    # Fallback: if the scheme is called something like "ClientID", use that
    return re.sub(r'[^A-Z0-9]', '_', scheme_name.upper())


def parse_security_requirements(spec: dict) -> list[dict]:
    """Extract how this API expects its credentials from the OpenAPI spec.

    Returns a **list** of auth descriptors.  For simple specs this list has
    one item; for compound security (e.g. Deutsche Bahn requiring both
    ClientID *and* ClientSecret) it has multiple items.

    Each descriptor is a dict with at least {"method": ...}.  Additional
    keys depend on the method ("in", "name", "env_suffix").
    """
    schemes = spec.get("components", {}).get("securitySchemes", {})
    if not schemes:
        return [{"method": "none"}]

    # Determine which scheme names are actually required by looking at the
    # top-level ``security`` block.  A single entry with multiple keys is
    # a *compound* requirement (all must be satisfied simultaneously).
    security = spec.get("security", [])
    required_names: list[str] = []
    if security and isinstance(security, list) and isinstance(security[0], dict):
        required_names = list(security[0].keys())
    # If there is no top-level security block, fall back to all defined schemes.
    if not required_names:
        required_names = list(schemes.keys())

    descriptors: list[dict] = []
    for sc_name in required_names:
        scheme = schemes.get(sc_name)
        if scheme is None:
            continue
        scheme_type = scheme.get("type", "")

        if scheme_type == "http" and scheme.get("scheme", "").lower() == "bearer":
            descriptors.append({"method": "bearer", "env_suffix": "API_KEY"})
        elif scheme_type == "http" and scheme.get("scheme", "").lower() == "basic":
            descriptors.append({"method": "basic", "env_suffix": "API_KEY"})
        elif scheme_type == "apiKey":
            descriptors.append({
                "method": "api-key",
                "in": scheme.get("in", "header"),
                "name": scheme.get("name", "Authorization"),
                "env_suffix": _suffix_from_scheme(scheme, sc_name),
            })
        else:
            descriptors.append({"method": "bearer", "env_suffix": "API_KEY"})

    return descriptors if descriptors else [{"method": "none"}]

def build_validation_request(
    spec: dict,
    allowed_endpoints: list,
    credentials: list[tuple[dict, str]],
) -> dict:
    """Dynamically determine a validation URL from the OpenAPI spec.

    Args:
        spec:              The parsed OpenAPI spec.
        allowed_endpoints: Endpoints from the workflow definition.
        credentials:       A list of ``(auth_descriptor, key_value)`` pairs
                           — one entry per required security scheme.
    """
    servers = spec.get("servers", [])
    base_url = servers[0].get("url", "").rstrip("/") if servers else "https://api.example.com"

    endpoint = allowed_endpoints[0] if allowed_endpoints else "/"
    clean_endpoint = re.sub(r'\{[^}]+\}', 'test', endpoint)

    url = f"{base_url}{clean_endpoint}"
    headers = {}
    params = {}

    for auth_config, key_value in credentials:
        method = auth_config.get("method")
        if method == "bearer":
            headers["Authorization"] = f"Bearer {key_value}"
        elif method == "basic":
            import base64
            encoded = base64.b64encode(f"{key_value}:".encode()).decode()
            headers["Authorization"] = f"Basic {encoded}"
        elif method == "api-key":
            name = auth_config.get("name", "apikey")
            if auth_config.get("in") == "query":
                params[name] = key_value
            else:
                headers[name] = key_value

    # Add common API versioning headers
    if "notion" in base_url:
        headers["Notion-Version"] = "2022-06-28"
    if "intercom" in base_url:
        headers["Intercom-Version"] = "2.15"

    return {"url": url, "headers": headers, "params": params}

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Auth pre-flight validator")
    parser.add_argument("--api", help="Specific API name to run (e.g. Stripe)")
    parser.add_argument("--workflow-index", type=str, help="The 0-based index of the workflow to run")
    args = parser.parse_args()

    print("🚀 Starting Dynamic Pre-flight Key Validation...")
    
    # Load environment variables
    load_dotenv("keys.env")
    
    workflows_dir = "workflows/registry"
    if not os.path.exists(workflows_dir):
        print(f"❌ Error: {workflows_dir} not found.", file=sys.stderr)
        sys.exit(1)

    workflows = []
    for wf_file in glob.glob(os.path.join(workflows_dir, "*_workflows.json")):
        with open(wf_file, "r", encoding="utf-8") as f:
            workflows.extend(json.load(f))

    if args.api is not None and args.workflow_index is not None:
        filtered = [w for w in workflows if w["api_name"] == args.api]
        if str(args.workflow_index) == "all":
            workflows = filtered
        elif 0 <= int(args.workflow_index) < len(filtered):
            workflows = [filtered[int(args.workflow_index)]]
        else:
            print(f"⚠️ Error: Workflow index {args.workflow_index} is out of bounds for API {args.api}.")
            sys.exit(1)

    missing_keys = []
    keys_to_validate = []
    example_env_lines = [
        "# Example Environment Variables File (Dynamically Generated)",
        "# Copy this file to `keys.env` and fill in your actual API keys.",
        ""
    ]

    for wf in workflows:
        api_name = wf["api_name"]
        spec_filename = wf["spec_file"]
        
        sliced_spec_path = os.path.join("specs", "sliced", f"sliced_{spec_filename}")
        if not os.path.exists(sliced_spec_path):
            print(f"⚠️ Warning: Sliced spec not found for {api_name}: {sliced_spec_path}. Make sure slice_specs.py has run.")
            continue
            
        spec = load_spec(sliced_spec_path)
        auth_descriptors = parse_security_requirements(spec)
        if len(auth_descriptors) == 1 and auth_descriptors[0]["method"] == "none":
            continue

        # Resolve credentials for every required scheme.
        credentials: list[tuple[dict, str]] = []
        all_present = True
        env_var_names: list[str] = []
        for desc in auth_descriptors:
            suffix = desc.get("env_suffix", "API_KEY")
            env_var_name = extract_env_var_name(api_name, suffix)
            env_var_names.append(env_var_name)
            example_env_lines.append(f"# {api_name} ({desc['method']}, suffix={suffix})")
            example_env_lines.append(f"{env_var_name}=")
            example_env_lines.append("")

            key_value = os.environ.get(env_var_name, "").strip()
            if not key_value:
                missing_keys.append(env_var_name)
                all_present = False
            else:
                credentials.append((desc, key_value))

        if all_present:
            req_data = build_validation_request(spec, wf.get("allowed_endpoints", []), credentials)
            keys_to_validate.append((api_name, ", ".join(env_var_names), req_data))

    example_env_lines.append("# Gemini API Key for the LLM Runner")
    example_env_lines.append("GEMINI_API_KEY=")
    
    # Always generate the example file dynamically
    with open("keys.env.example", "w", encoding="utf-8") as f:
        f.write("\n".join(example_env_lines) + "\n")

    if missing_keys:
        print("\n❌ MISSING REQUIRED API KEYS:")
        for mk in missing_keys:
            print(f"  - {mk}")
        print("\nPlease update 'keys.env' with the missing keys and try again.")
        print("A dynamically generated 'keys.env.example' has been created for your reference.")
        sys.exit(1)

    print("✅ All required keys are present in the environment.")
    print("⏳ Beginning Live HTTP Validation via dynamic endpoints...\n")

    with httpx.Client(timeout=10.0) as client:
        failed_validations = False
        for api_name, var_name, req_data in keys_to_validate:
            print(f"🔍 Validating {api_name} ({var_name})...", end=" ")
            
            try:
                # We do a GET request. We anticipate 400 Bad Request or 404 Not Found since 
                # we are passing dummy params or no body. 
                # What we care about is that it DOES NOT return 401 Unauthorized.
                response = client.get(req_data["url"], headers=req_data["headers"], params=req_data["params"])
                
                if response.status_code in [401, 403]:
                    print(f"❌ FAILED! Endpoint returned HTTP {response.status_code} Unauthorized/Forbidden.")
                    print(f"   Reason: {response.text}")
                    failed_validations = True
                else:
                    # 200, 400, 404, 405 etc. are all considered "Authenticated" because the auth layer let us through
                    print(f"✅ OK (Auth passed, returned HTTP {response.status_code})")
            except Exception as e:
                print(f"❌ FAILED! Network error: {str(e)}")
                failed_validations = True

    if failed_validations:
        print("\n⛔ Pre-flight validation failed due to invalid API keys.")
        sys.exit(1)

    print("\n🎉 All keys successfully validated dynamically! The runner is cleared for launch.")

if __name__ == "__main__":
    main()
