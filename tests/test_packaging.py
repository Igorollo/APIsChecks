from pathlib import Path
import tomllib


def test_setuptools_package_discovery_is_explicit() -> None:
    config = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    setuptools = config["tool"]["setuptools"]

    assert setuptools["packages"] == ["cli", "pipeline"]
    assert set(setuptools["py-modules"]) == {
        "ax_grader",
        "mcp_proxy_wrapper",
        "mcp_runner",
        "slice_specs",
        "validate_keys",
    }
