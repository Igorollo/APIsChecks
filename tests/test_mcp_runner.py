"""
test_mcp_runner.py — Unit tests for the MCP Runner hard-stop logic.

Mocks the MCP session and Gemini client to simulate 5 consecutive
400 Bad Request errors and asserts that run_workflow terminates with
a hard_stop status and logs the trace to traces/.
"""

import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ── Fixtures for faking MCP + Gemini responses ──────────────────────────────


def _make_tool_call(call_id: str, name: str, arguments: str):
    """Build a mock tool_call object matching the OpenAI SDK shape."""
    tc = SimpleNamespace()
    tc.id = call_id
    tc.function = SimpleNamespace(name=name, arguments=arguments)
    tc.model_dump = lambda: {
        "id": tc.id,
        "type": "function",
        "function": {"name": tc.function.name, "arguments": tc.function.arguments},
    }
    return tc


def _make_gemini_response(tool_calls=None, text=None, finish_reason="tool_calls"):
    """Build a mock Gemini chat.completions.create() response."""
    message = SimpleNamespace()
    message.tool_calls = tool_calls
    message.content = text

    choice = SimpleNamespace()
    choice.message = message
    choice.finish_reason = finish_reason

    usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120)

    response = SimpleNamespace()
    response.choices = [choice]
    response.usage = usage
    return response


def _make_mcp_tool(name: str, description: str):
    """Build a mock MCP Tool object."""
    return SimpleNamespace(
        name=name,
        description=description,
        inputSchema={"type": "object", "properties": {}, "required": []},
    )


def _make_mcp_tool_result(text: str, is_error: bool = False):
    """Build a mock MCP call_tool result with a 400-style error message."""
    content_item = SimpleNamespace(text=text)
    return SimpleNamespace(
        isError=is_error,
        content=[content_item],
    )


# ── Test: 5× 400 Bad Request → hard_stop ─────────────────────────────────


@pytest.fixture
def tmp_workspace(tmp_path):
    """Set up a temporary workspace with sliced spec + traces directory."""
    specs_dir = tmp_path / "specs" / "sliced"
    specs_dir.mkdir(parents=True)

    # Write a minimal valid sliced spec.
    sliced_spec = {
        "openapi": "3.0.3",
        "info": {"title": "Test API", "version": "1.0.0"},
        "paths": {
            "/test": {
                "get": {
                    "operationId": "getTest",
                    "responses": {"200": {"description": "OK"}},
                }
            }
        },
    }
    spec_path = specs_dir / "sliced_test_api.json"
    spec_path.write_text(json.dumps(sliced_spec))

    traces_dir = tmp_path / "traces"
    traces_dir.mkdir()

    return tmp_path


@pytest.mark.asyncio
async def test_hard_stop_on_five_consecutive_400_errors(tmp_workspace):
    """
    Simulate Gemini requesting a tool 5 times, each returning a 400 error.
    Assert that run_workflow returns hard_stop and writes the trace.
    """
    from mcp_runner import run_workflow

    workflow = {
        "api_name": "TestAPI",
        "spec_file": "test_api.json",
        "prompt": "Call the test endpoint.",
    }

    trace_path = tmp_workspace / "traces" / "TestAPI_trace.jsonl"

    # ── Mock Gemini: always returns a tool call ─────────────────────────
    call_counter = {"n": 0}

    def fake_gemini_create(**kwargs):
        call_counter["n"] += 1
        tc = _make_tool_call(
            call_id=f"call-{call_counter['n']}",
            name="getTest",
            arguments="{}",
        )
        return _make_gemini_response(tool_calls=[tc])

    mock_gemini = MagicMock()
    mock_gemini.chat.completions.create = MagicMock(side_effect=fake_gemini_create)

    # ── Mock MCP session: always returns 400 Bad Request ────────────────
    mock_session = AsyncMock()
    mock_session.initialize = AsyncMock()
    mock_session.list_tools = AsyncMock(
        return_value=SimpleNamespace(
            tools=[_make_mcp_tool("getTest", "Get test endpoint")]
        )
    )
    mock_session.call_tool = AsyncMock(
        return_value=_make_mcp_tool_result(
            "400 Client Error: Bad Request for url: https://api.test.com/test",
            is_error=False,  # mcp-openapi-proxy reports HTTP errors as non-error
        )
    )

    # ── Patch the MCP stdio_client context manager ──────────────────────
    # We need to mock the nested `async with stdio_client() as (r, w):`
    # and `async with ClientSession(r, w) as session:`.
    mock_read = AsyncMock()
    mock_write = AsyncMock()

    # Create a proper async context manager for stdio_client.
    mock_stdio_ctx = AsyncMock()
    mock_stdio_ctx.__aenter__ = AsyncMock(return_value=(mock_read, mock_write))
    mock_stdio_ctx.__aexit__ = AsyncMock(return_value=False)

    # Create a proper async context manager for ClientSession.
    mock_session_ctx = AsyncMock()
    mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session_ctx.__aexit__ = AsyncMock(return_value=False)

    with (
        patch("mcp_runner.SPECS_DIR", str(tmp_workspace / "specs" / "sliced")),
        patch("mcp_runner.stdio_client", return_value=mock_stdio_ctx),
        patch("mcp_runner.ClientSession", return_value=mock_session_ctx),
        patch("mcp_runner.StdioServerParameters"),
    ):
        result = await run_workflow(workflow, mock_gemini, trace_path, "test-run")

    # ── Assertions ──────────────────────────────────────────────────────
    assert result["status"] == "hard_stop", (
        f"Expected hard_stop, got {result['status']}"
    )
    assert result["sequential_errors"] == 5, (
        f"Expected 5 sequential errors, got {result['sequential_errors']}"
    )
    assert result["api_name"] == "TestAPI"

    # Verify trace file was written and contains the hard_stop entry.
    assert trace_path.exists(), "Trace file was not created"

    trace_lines = trace_path.read_text().strip().split("\n")
    trace_entries = [json.loads(line) for line in trace_lines]

    hard_stop_entries = [e for e in trace_entries if e.get("type") == "hard_stop"]
    assert len(hard_stop_entries) == 1, (
        f"Expected exactly 1 hard_stop trace entry, found {len(hard_stop_entries)}"
    )
    assert hard_stop_entries[0]["sequential_errors"] == 5

    # Verify tool errors were logged.
    tool_results = [e for e in trace_entries if e.get("type") == "tool_result"]
    error_results = [e for e in tool_results if e.get("is_error") is True]
    assert len(error_results) == 5, (
        f"Expected 5 tool_result errors in trace, found {len(error_results)}"
    )

    print(f"\n✓ Hard stop test passed. Trace has {len(trace_entries)} entries.")
    print(f"  Tool errors: {len(error_results)}")
    print(f"  Hard stop entries: {len(hard_stop_entries)}")


@pytest.mark.asyncio
async def test_error_counter_resets_on_success(tmp_workspace):
    """
    Simulate alternating errors and successes.
    The counter must reset on success, so 4 errors → 1 success → 4 errors
    should NOT trigger a hard stop (never reaches 5 consecutive).
    """
    from mcp_runner import run_workflow

    workflow = {
        "api_name": "TestAPI",
        "spec_file": "test_api.json",
        "prompt": "Call the test endpoint.",
    }

    trace_path = tmp_workspace / "traces" / "TestAPI_trace.jsonl"

    # ── Mock Gemini: returns tool calls, then a final text answer ────────
    call_counter = {"n": 0}

    def fake_gemini_create(**kwargs):
        call_counter["n"] += 1
        # After 10 tool calls, return a final text answer to end the loop.
        if call_counter["n"] > 10:
            return _make_gemini_response(
                tool_calls=None,
                text="Done.",
                finish_reason="stop",
            )
        tc = _make_tool_call(
            call_id=f"call-{call_counter['n']}",
            name="getTest",
            arguments="{}",
        )
        return _make_gemini_response(tool_calls=[tc])

    mock_gemini = MagicMock()
    mock_gemini.chat.completions.create = MagicMock(side_effect=fake_gemini_create)

    # ── Mock MCP: 4 errors, 1 success, 4 errors, 1 success, ... ────────
    tool_call_counter = {"n": 0}

    async def fake_call_tool(name, args):
        tool_call_counter["n"] += 1
        # Every 5th call succeeds.
        if tool_call_counter["n"] % 5 == 0:
            return _make_mcp_tool_result('{"status": "ok"}', is_error=False)
        return _make_mcp_tool_result(
            "400 Client Error: Bad Request for url: https://api.test.com/test",
            is_error=False,
        )

    mock_session = AsyncMock()
    mock_session.initialize = AsyncMock()
    mock_session.list_tools = AsyncMock(
        return_value=SimpleNamespace(
            tools=[_make_mcp_tool("getTest", "Get test endpoint")]
        )
    )
    mock_session.call_tool = AsyncMock(side_effect=fake_call_tool)

    mock_read = AsyncMock()
    mock_write = AsyncMock()

    mock_stdio_ctx = AsyncMock()
    mock_stdio_ctx.__aenter__ = AsyncMock(return_value=(mock_read, mock_write))
    mock_stdio_ctx.__aexit__ = AsyncMock(return_value=False)

    mock_session_ctx = AsyncMock()
    mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session_ctx.__aexit__ = AsyncMock(return_value=False)

    with (
        patch("mcp_runner.SPECS_DIR", str(tmp_workspace / "specs" / "sliced")),
        patch("mcp_runner.stdio_client", return_value=mock_stdio_ctx),
        patch("mcp_runner.ClientSession", return_value=mock_session_ctx),
        patch("mcp_runner.StdioServerParameters"),
    ):
        result = await run_workflow(workflow, mock_gemini, trace_path, "test-run")

    # Should complete normally — never 5 consecutive errors.
    assert result["status"] == "completed", (
        f"Expected completed, got {result['status']}. "
        f"The error counter should have reset on successes."
    )

    print(f"\n✓ Counter-reset test passed. Status: {result['status']}")
