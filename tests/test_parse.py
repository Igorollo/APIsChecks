import json, yaml, sys, os

def load_spec(path):
    with open(path) as f:
        return json.load(f) if path.endswith('.json') else yaml.safe_load(f)

for f in ['specs/spec3_stripe.json', 'specs/openapi_notion.json', 'specs/api.intercom.io.yaml', 'specs/ipgeolocation.api.yaml']:
    if not os.path.exists(f): continue
    s = load_spec(f)
    print(f"--- {f} ---")
    print("global security:", s.get('security'))
    comps = s.get('components', {})
    schemes = comps.get('securitySchemes', {})
    print("securitySchemes:")
    for k, v in schemes.items():
        print(f"  {k}: {v.get('type')} / {v.get('scheme')} / {v.get('in')}")
