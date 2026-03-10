import pytest
from slice_specs import collect_refs, compute_transitive_refs, slice_spec

def test_collect_refs():
    obj = {
        "a": {"$ref": "#/components/schemas/A"},
        "b": [{"$ref": "#/components/schemas/B"}],
        "c": "no ref"
    }
    refs = collect_refs(obj)
    assert refs == {"#/components/schemas/A", "#/components/schemas/B"}

def test_compute_transitive_refs():
    root = {
        "components": {
            "schemas": {
                "A": {"$ref": "#/components/schemas/B"},
                "B": {"type": "string"},
                "C": {"type": "integer"}
            }
        }
    }
    seeds = {"#/components/schemas/A"}
    refs = compute_transitive_refs(root, seeds)
    assert refs == {"#/components/schemas/A", "#/components/schemas/B"}

def test_slice_spec():
    full_spec = {
        "openapi": "3.0.0",
        "info": {"title": "Test API", "version": "1.0.0"},
        "paths": {
            "/keep": {"get": {"responses": {"200": {"$ref": "#/components/responses/OK"}}}},
            "/drop": {"get": {"responses": {"200": {"$ref": "#/components/responses/Drop"}}}},
        },
        "components": {
            "responses": {
                "OK": {"description": "OK"},
                "Drop": {"description": "Drop"}
            }
        }
    }
    
    sliced = slice_spec(full_spec, ["/keep"], "TestAPI", "test.json")
    assert "/keep" in sliced["paths"]
    assert "/drop" not in sliced["paths"]
    assert "OK" in sliced["components"]["responses"]
    assert "Drop" not in sliced["components"]["responses"]
