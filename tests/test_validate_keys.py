import pytest
from validate_keys import extract_env_var_name, parse_security_requirements, build_validation_request

def test_extract_env_var_name():
    assert extract_env_var_name("My-Test API") == "MY_TEST_API_API_KEY"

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
    config = parse_security_requirements(spec)
    assert config["method"] == "bearer"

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
    config = parse_security_requirements(spec)
    assert config["method"] == "api-key"
    assert config["in"] == "query"
    assert config["name"] == "token"

def test_parse_security_requirements_none():
    spec = {}
    config = parse_security_requirements(spec)
    assert config["method"] == "none"

def test_build_validation_request():
    spec = {"servers": [{"url": "https://api.test.com/v1"}]}
    auth_config = {"method": "bearer"}
    req = build_validation_request(spec, ["/users"], "mysecret", auth_config)
    assert req["url"] == "https://api.test.com/v1/users"
    assert req["headers"]["Authorization"] == "Bearer mysecret"
    
    auth_config_apikey = {"method": "api-key", "in": "query", "name": "token"}
    req2 = build_validation_request(spec, ["/users"], "mysecret2", auth_config_apikey)
    assert "token" in req2["params"]
    assert req2["params"]["token"] == "mysecret2"
