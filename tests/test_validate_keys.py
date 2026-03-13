import pytest
from validate_keys import extract_env_var_name, parse_security_requirements, build_validation_request


def test_extract_env_var_name_default_suffix():
    assert extract_env_var_name("My-Test API") == "MY_TEST_API_API_KEY"


def test_extract_env_var_name_custom_suffix():
    assert extract_env_var_name("DeutcheBahn", "CLIENT_ID") == "DEUTCHEBAHN_CLIENT_ID"
    assert extract_env_var_name("DeutcheBahn", "CLIENT_SECRET") == "DEUTCHEBAHN_CLIENT_SECRET"


def test_parse_security_requirements_bearer():
    spec = {
        "components": {
            "securitySchemes": {
                "MyAuth": {
                    "type": "http",
                    "scheme": "bearer"
                }
            }
        }
    }
    descriptors = parse_security_requirements(spec)
    assert len(descriptors) == 1
    assert descriptors[0]["method"] == "bearer"


def test_parse_security_requirements_apikey():
    spec = {
        "components": {
            "securitySchemes": {
                "ApiKeyAuth": {
                    "type": "apiKey",
                    "in": "query",
                    "name": "token"
                }
            }
        }
    }
    descriptors = parse_security_requirements(spec)
    assert len(descriptors) == 1
    assert descriptors[0]["method"] == "api-key"
    assert descriptors[0]["in"] == "query"
    assert descriptors[0]["name"] == "token"


def test_parse_security_requirements_none():
    spec = {}
    descriptors = parse_security_requirements(spec)
    assert len(descriptors) == 1
    assert descriptors[0]["method"] == "none"


def test_parse_security_requirements_compound_deutschebahn():
    """Deutsche Bahn spec requires BOTH ClientID and ClientSecret headers."""
    spec = {
        "components": {
            "securitySchemes": {
                "ClientID": {
                    "in": "header",
                    "name": "DB-Client-ID",
                    "type": "apiKey",
                    "x-key-type": "client_id",
                },
                "ClientSecret": {
                    "in": "header",
                    "name": "DB-Api-Key",
                    "type": "apiKey",
                    "x-key-type": "client_secret",
                },
            }
        },
        "security": [
            {"ClientID": [], "ClientSecret": []}
        ],
    }
    descriptors = parse_security_requirements(spec)
    assert len(descriptors) == 2

    # First: ClientID
    assert descriptors[0]["method"] == "api-key"
    assert descriptors[0]["name"] == "DB-Client-ID"
    assert descriptors[0]["env_suffix"] == "CLIENT_ID"

    # Second: ClientSecret
    assert descriptors[1]["method"] == "api-key"
    assert descriptors[1]["name"] == "DB-Api-Key"
    assert descriptors[1]["env_suffix"] == "CLIENT_SECRET"


def test_build_validation_request_bearer():
    spec = {"servers": [{"url": "https://api.test.com/v1"}]}
    credentials = [({"method": "bearer"}, "mysecret")]
    req = build_validation_request(spec, ["/users"], credentials)
    assert req["url"] == "https://api.test.com/v1/users"
    assert req["headers"]["Authorization"] == "Bearer mysecret"


def test_build_validation_request_apikey_query():
    spec = {"servers": [{"url": "https://api.test.com/v1"}]}
    credentials = [({"method": "api-key", "in": "query", "name": "token"}, "mysecret2")]
    req = build_validation_request(spec, ["/users"], credentials)
    assert "token" in req["params"]
    assert req["params"]["token"] == "mysecret2"


def test_build_validation_request_multi_header():
    """Compound security: both headers must appear in the request."""
    spec = {"servers": [{"url": "https://apis.deutschebahn.com/db-api-marketplace/apis/timetables/v1"}]}
    credentials = [
        ({"method": "api-key", "in": "header", "name": "DB-Client-ID"}, "my-client-id"),
        ({"method": "api-key", "in": "header", "name": "DB-Api-Key"}, "my-api-key"),
    ]
    req = build_validation_request(spec, ["/station/{pattern}"], credentials)
    assert req["headers"]["DB-Client-ID"] == "my-client-id"
    assert req["headers"]["DB-Api-Key"] == "my-api-key"
    assert "/station/test" in req["url"]  # {pattern} replaced by 'test'
