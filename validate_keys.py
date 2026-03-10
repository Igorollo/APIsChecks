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

def extract_env_var_name(api_name: str) -> str:
    # Standardize to uppercase and underscores
    clean_name = re.sub(r'[^A-Z0-9]', '_', api_name.upper())
    return f"{clean_name}_API_KEY"

def parse_security_requirements(spec: dict) -> dict:
    """Extract how this API expects its credentials from the OpenAPI spec."""
    schemes = spec.get("components", {}).get("securitySchemes", {})
    if not schemes:
        return {"method": "none"}
        
    # We just grab the first security scheme defined for simplicity
    sc_name = list(schemes.keys())[0]
    # Small heuristic: if there's a bearerAuth, prefer it
    for name in schemes:
        if name.lower() == "bearerauth" or schemes[name].get("scheme", "").lower() == "bearer":
            sc_name = name
            break

    scheme = schemes[sc_name]
    scheme_type = scheme.get("type", "")
    
    if scheme_type == "http" and scheme.get("scheme", "").lower() == "bearer":
        return {"method": "bearer"}
    elif scheme_type == "http" and scheme.get("scheme", "").lower() == "basic":
        return {"method": "basic"}
    elif scheme_type == "apiKey":
        return {
            "method": "api-key",
            "in": scheme.get("in", "header"),
            "name": scheme.get("name", "Authorization")
        }
    
    return {"method": "bearer"} # Fallback

def build_validation_request(spec: dict, allowed_endpoints: list, key_value: str, auth_config: dict) -> dict:
    """Dynamically determine a validation URL from the OpenAPI spec."""
    servers = spec.get("servers", [])
    base_url = servers[0].get("url", "").rstrip("/") if servers else "https://api.example.com"
    
    endpoint = allowed_endpoints[0] if allowed_endpoints else "/"
    # Replace path parameters like {customer_id} with a dummy string
    clean_endpoint = re.sub(r'\{[^}]+\}', 'test', endpoint)
    
    url = f"{base_url}{clean_endpoint}"
    headers = {}
    params = {}
    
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
        else: # header
            headers[name] = key_value
            
    # Add common API versioning headers if we know them (as fallback hardcodes just in case)
    if "notion" in base_url:
        headers["Notion-Version"] = "2022-06-28"
    if "intercom" in base_url:
        headers["Intercom-Version"] = "2.15"
            
    return {"url": url, "headers": headers, "params": params}

def main():
    print("🚀 Starting Dynamic Pre-flight Key Validation...")
    
    # Load environment variables
    load_dotenv("keys.env")
    
    config_path = "workflows.json"
    if not os.path.exists(config_path):
        print(f"❌ Error: {config_path} not found.", file=sys.stderr)
        sys.exit(1)

    with open(config_path, "r", encoding="utf-8") as f:
        workflows = json.load(f)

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
        auth_config = parse_security_requirements(spec)
        if auth_config["method"] == "none":
            continue
            
        env_var_name = extract_env_var_name(api_name)
        
        # Build example .env file dynamically
        example_env_lines.append(f"# {api_name} API Key (Auth Type: {auth_config['method']})")
        example_env_lines.append(f"{env_var_name}=")
        example_env_lines.append("")
        
        key_value = os.environ.get(env_var_name, "").strip()
        if not key_value:
            missing_keys.append(env_var_name)
        else:
            req_data = build_validation_request(spec, wf.get("allowed_endpoints", []), key_value, auth_config)
            keys_to_validate.append((api_name, env_var_name, req_data))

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
