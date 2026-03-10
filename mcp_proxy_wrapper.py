import os
import sys
import requests
from mcp_openapi_proxy import main

class InjectingSession(requests.Session):
    """
    Custom session to inject query parameters, fixing structural limitations 
    in mcp-openapi-proxy where query apiKeys are ignored.
    """
    def request(self, method, url, **kwargs):
        if "api.ipgeolocation.io" in url:
            api_key = os.environ.get("RAPIDAPI_IPGEOLOCATION_API_KEY")
            if api_key:
                params = kwargs.get("params") or {}
                params["apiKey"] = api_key
                kwargs["params"] = params
        return super().request(method, url, **kwargs)

if __name__ == '__main__':
    import unittest.mock
    import mcp_openapi_proxy.server_fastmcp
    import mcp_openapi_proxy.server_lowlevel
    
    # Instantiate the custom session
    custom_session = InjectingSession()
    
    # Patch only the specific modules in mcp-openapi-proxy that make requests
    # using safely scoped context managers
    with unittest.mock.patch('mcp_openapi_proxy.server_fastmcp.requests', custom_session), \
         unittest.mock.patch('mcp_openapi_proxy.server_lowlevel.requests', custom_session):
        # Hand off execution to the standard mcp-openapi-proxy entrypoint
        sys.exit(main())
