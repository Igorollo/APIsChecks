import os
import sys
import requests
from mcp_openapi_proxy import main

class InjectingSession(requests.Session):
    """
    Custom session to inject query parameters and extra headers,
    fixing structural limitations in mcp-openapi-proxy.
    """
    def request(self, method, url, **kwargs):
        # IPGeolocation: inject apiKey as query param
        if "api.ipgeolocation.io" in url:
            api_key = os.environ.get("RAPIDAPI_IPGEOLOCATION_API_KEY")
            if api_key:
                params = kwargs.get("params") or {}
                params["apiKey"] = api_key
                kwargs["params"] = params

        # Deutsche Bahn: inject both Client-ID and Api-Key headers
        if "apis.deutschebahn.com" in url:
            headers = kwargs.get("headers") or {}
            client_id = os.environ.get("DEUTCHEBAHN_CLIENT_ID", "")
            api_key = os.environ.get("DEUTCHEBAHN_API_KEY", "")
            if client_id:
                headers["DB-Client-ID"] = client_id
            if api_key:
                headers["DB-Api-Key"] = api_key
            kwargs["headers"] = headers

        return super().request(method, url, **kwargs)

if __name__ == '__main__':
    import unittest.mock
    import mcp_openapi_proxy.server_fastmcp
    import mcp_openapi_proxy.server_lowlevel
    
    # Instantiate the custom session
    custom_session = InjectingSession()
    
    # Patch the `requests.request` function globally but safely within the context manager
    with unittest.mock.patch('requests.request', custom_session.request):
        # Hand off execution to the standard mcp-openapi-proxy entrypoint
        sys.exit(main())
