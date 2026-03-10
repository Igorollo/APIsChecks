import os
import sys
import requests
import urllib.parse
from mcp_openapi_proxy import main

# Original `requests.request` function
_original_request = requests.request

def patched_request(method, url, **kwargs):
    """
    Monkeypatch request handler to fix structural limitations in mcp-openapi-proxy.
    - Limitation 1: Proxy forces all apiKeys into headers, ignoring `in: query`.
    - Limitation 2: Proxy ignores query parameters entirely if the endpoint is POST/PUT.
    """
    # 1. IPGeolocation API Key Query Param Fix
    if "api.ipgeolocation.io" in url:
        api_key = os.environ.get("RAPIDAPI_IPGEOLOCATION_API_KEY")
        if api_key:
            params = kwargs.get("params") or {}
            params["apiKey"] = api_key
            kwargs["params"] = params

    return _original_request(method, url, **kwargs)

# Apply the patch globally
requests.request = patched_request

if __name__ == '__main__':
    # Hand off execution to the standard mcp-openapi-proxy entrypoint
    sys.exit(main())
