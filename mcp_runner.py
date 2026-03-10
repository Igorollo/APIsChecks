"""
mcp_runner.py — MCP + Gemini Agentic Orchestrator

Reads workflows.json, and for each workflow:
  1. Spawns a local MCP stdio server (mcp-openapi-proxy) that
     exposes the sliced OpenAPI spec as executable tools.
  2. Connects an MCP client, discovers available tools,
     and converts them into OpenAI-compatible function definitions.
  3. Sends the workflow prompt to Gemini 3 Flash Preview via the
     OpenAI-compatible API with those tool definitions.
  4. Executes the tool-calling loop:  Gemini → tool_call → MCP → Gemini …
  5. Logs the full trace (LLM calls, tool payloads, token usage)
     to traces/<api_name>_trace.jsonl.

Hard stop: aborts after MAX_SEQUENTIAL_ERRORS consecutive tool errors
to prevent infinite hallucination loops.

Dependencies:
  pip install "mcp[cli]" openai python-dotenv mcp-openapi-proxy
"""

import asyncio
import copy
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from openai import APIConnectionError, APIError, OpenAI, RateLimitError

# ── Configuration ────────────────────────────────────────────────────────────

WORKFLOWS_FILE = "workflows.json"
SPECS_DIR = os.path.join("specs", "sliced")
TRACES_DIR = "traces"
MAX_SEQUENTIAL_ERRORS = 5
MAX_LOOP_ITERATIONS = 30  # safety cap on tool-calling turns
MAX_TOOL_RESULT_CHARS = 8000  # truncate tool results sent back to the LLM

# Regex to detect HTTP 4xx/5xx errors in tool result text.
# The mcp-openapi-proxy returns these as successful tool results
# (isError=false), so we must detect them ourselves.
_HTTP_ERROR_RE = re.compile(
    r"\b[45]\d{2}\s+(Client|Server)\s+Error\b", re.IGNORECASE
)

GEMINI_MODEL = "gemini-3-flash-preview"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"


# ── Helpers ──────────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _spec_format(filename: str) -> str:
    """Return 'yaml' or 'json' based on extension."""
    if filename.endswith((".yaml", ".yml")):
        return "yaml"
    return "json"


def _append_trace(trace_path: Path, entry: dict) -> None:
    """Append a single JSON line to the trace file."""
    with open(trace_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")


def _load_spec(filepath: str) -> dict:
    """Load a JSON or YAML spec file. Crashes on any error."""
    import yaml  # local import — only needed here
    with open(filepath, "r", encoding="utf-8") as f:
        if filepath.endswith(".json"):
            return json.load(f)
        if filepath.endswith((".yaml", ".yml")):
            return yaml.safe_load(f)
    raise ValueError(f"Unsupported spec extension: {filepath}")


def _inline_refs(
    schema: dict,
    components: dict,
    _seen: set | None = None,
    *,
    max_depth: int = 2,
    _depth: int = 0,
) -> dict:
    """
    Recursively resolve $ref pointers in a JSON Schema object by
    inlining the referenced component definitions.

    Gemini's tool-schema parser does NOT resolve $ref — it requires
    fully inlined JSON Schema.  This function performs that inlining.

    Args:
        max_depth: Maximum number of $ref resolution levels.  After this
                   depth, further $refs are collapsed to {"type": "object"}
                   to prevent combinatorial explosion on large specs
                   (e.g. Notion with 249 cross-referenced schemas).
        _seen:     Tracks visited refs on the current path to break cycles.
        _depth:    Current $ref resolution depth (internal counter).
    """
    if _seen is None:
        _seen = set()

    if not isinstance(schema, dict):
        return schema

    # Handle $ref
    if "$ref" in schema:
        ref = schema["$ref"]
        # Only inline internal component refs.
        if not ref.startswith("#/components/"):
            return schema
        if ref in _seen:
            # Circular reference — break the cycle.
            return {"type": "object", "description": f"(circular: {ref})"}
        if _depth >= max_depth:
            # Depth limit reached — collapse to generic object.
            return {"type": "object"}
        _seen.add(ref)
        parts = ref[len("#/components/"):].split("/")
        node = components
        for part in parts:
            if not isinstance(node, dict) or part not in node:
                # Broken ref — return as-is rather than crashing the whole run.
                return schema
            node = node[part]
        # Inline: deep-copy the target and continue resolving nested $refs.
        inlined = _inline_refs(
            copy.deepcopy(node), components, _seen.copy(),
            max_depth=max_depth, _depth=_depth + 1,
        )
        # Preserve sibling keys (e.g. "description" next to "$ref").
        extras = {k: v for k, v in schema.items() if k != "$ref"}
        if extras:
            inlined.update(extras)
        return inlined

    # Recurse into all dict values.
    result = {}
    for key, value in schema.items():
        if isinstance(value, dict):
            result[key] = _inline_refs(
                value, components, _seen.copy(),
                max_depth=max_depth, _depth=_depth,
            )
        elif isinstance(value, list):
            result[key] = [
                _inline_refs(
                    item, components, _seen.copy(),
                    max_depth=max_depth, _depth=_depth,
                )
                if isinstance(item, dict) else item
                for item in value
            ]
        else:
            result[key] = value
    return result


def _mcp_tools_to_openai(
    mcp_tools: list,
    spec_components: dict | None = None,
) -> list[dict]:
    """
    Convert MCP Tool objects into the OpenAI function-calling format.

    If spec_components is provided, all $ref pointers in the tool's
    inputSchema are recursively inlined so that Gemini (which does not
    resolve $ref) can accept the schema.

    Each MCP tool has:
      - name: str
      - description: str | None
      - inputSchema: dict  (JSON Schema for parameters)

    The OpenAI format expects:
      {"type": "function", "function": {"name", "description", "parameters"}}
    """
    openai_tools = []
    for tool in mcp_tools:
        params = tool.inputSchema if tool.inputSchema else {
            "type": "object", "properties": {}
        }
        # Inline $ref pointers if component definitions are available.
        if spec_components:
            params = _inline_refs(copy.deepcopy(params), spec_components)
        fn_def = {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description or "",
                "parameters": params,
            },
        }
        openai_tools.append(fn_def)
    return openai_tools


# ── Core Loop ────────────────────────────────────────────────────────────────

async def run_workflow(
    workflow: dict,
    gemini_client: OpenAI,
    trace_path: Path,
) -> dict:
    """
    Execute a single workflow:
      - spawn MCP server for the sliced spec
      - discover tools
      - run the agentic tool-calling loop against Gemini
    Returns a summary dict.
    """
    api_name: str = workflow["api_name"]
    spec_file: str = workflow["spec_file"]
    prompt: str = workflow["prompt"]

    # Build the sliced spec filename (matches slice_specs.py output convention).
    sliced_filename = f"sliced_{spec_file}"
    spec_path = os.path.join(SPECS_DIR, sliced_filename)
    abs_spec_path = os.path.abspath(spec_path)

    if not os.path.exists(abs_spec_path):
        msg = f"[{api_name}] Sliced spec not found: {abs_spec_path}"
        print(f"  ✗ {msg}", file=sys.stderr)
        _append_trace(trace_path, {
            "step": 0, "timestamp": _now_iso(), "type": "error",
            "api_name": api_name, "error": msg,
        })
        return {"api_name": api_name, "status": "skipped", "reason": msg}

    # Load the sliced spec so we can inline $ref pointers in tool schemas.
    sliced_spec = _load_spec(abs_spec_path)
    spec_components = sliced_spec.get("components", {})

    # MCP server env configuration for mcp-openapi-proxy.
    server_env = {
        **os.environ,
        "OPENAPI_SPEC_URL": f"file://{abs_spec_path}",
        "OPENAPI_SPEC_FORMAT": _spec_format(sliced_filename),
    }

    # Dynamically extract auth configurations from the spec
    def parse_auth(spec: dict):
        schemes = spec.get("components", {}).get("securitySchemes", {})
        if not schemes: 
            return None, "none", None
        sc_name = list(schemes.keys())[0]
        for name in schemes:
            if name.lower() == "bearerauth" or schemes[name].get("scheme", "").lower() == "bearer":
                sc_name = name
                break
        scheme = schemes[sc_name]
        stype = scheme.get("type", "")
        if stype == "http" and scheme.get("scheme", "").lower() == "bearer": 
            return "bearer", None
        elif stype == "http" and scheme.get("scheme", "").lower() == "basic": 
            return "basic", None
        elif stype == "apiKey": 
            return "api-key", scheme.get("name")
        return "bearer", None

    auth_type, auth_header = parse_auth(sliced_spec)
    if auth_type and auth_type != "none":
        env_var_name = re.sub(r'[^A-Z0-9]', '_', api_name.upper()) + "_API_KEY"
        key_value = os.environ.get(env_var_name, "").strip()
        if key_value:
            server_env["API_KEY"] = key_value
            server_env["API_AUTH_TYPE"] = auth_type
            if auth_header:
                server_env["API_AUTH_HEADER"] = auth_header

    if api_name.lower() == "notion":
        server_env["EXTRA_HEADERS"] = "Notion-Version: 2022-06-28"

    # Launch via our custom wrapper to overcome mcp-openapi-proxy query param bugs
    wrapper_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_proxy_wrapper.py")
    if not os.path.exists(wrapper_path):
        raise FileNotFoundError(f"Proxy wrapper not found at {wrapper_path}")
    
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[wrapper_path],
        env=server_env,
    )

    print(f"  → Spawning MCP server for {api_name} ({sliced_filename})…")

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            # Initialize the MCP session.
            await session.initialize()

            # Discover tools exposed by the MCP server.
            tools_result = await session.list_tools()
            mcp_tools = tools_result.tools
            print(f"    Discovered {len(mcp_tools)} MCP tool(s): "
                  f"{[t.name for t in mcp_tools]}")

            if not mcp_tools:
                msg = f"[{api_name}] No tools discovered from spec"
                _append_trace(trace_path, {
                    "step": 0, "timestamp": _now_iso(), "type": "error",
                    "api_name": api_name, "error": msg,
                })
                return {"api_name": api_name, "status": "no_tools", "reason": msg}

            openai_tools = _mcp_tools_to_openai(mcp_tools, spec_components)

            # Log tool definitions.
            _append_trace(trace_path, {
                "step": 0, "timestamp": _now_iso(), "type": "tools_discovered",
                "api_name": api_name,
                "tools": [t["function"]["name"] for t in openai_tools],
                "tool_definitions": openai_tools,
            })

            # ── Agentic loop ────────────────────────────────────────────
            messages: list[dict] = [
                {
                    "role": "system",
                    "content": (
                        f"You are an API testing agent for the {api_name} API. "
                        "Execute the user's task by calling the available tools. "
                        "Inspect every response carefully before deciding the "
                        "next step. When the task is complete, return your final "
                        "answer as plain text."
                    ),
                },
                {"role": "user", "content": prompt},
            ]

            sequential_errors = 0
            step = 0

            while step < MAX_LOOP_ITERATIONS:
                step += 1

                # ── Call Gemini ──────────────────────────────────────────
                t0 = time.monotonic()
                try:
                    response = gemini_client.chat.completions.create(
                        model=GEMINI_MODEL,
                        messages=messages,
                        tools=openai_tools,
                        tool_choice="auto",
                    )
                except (APIError, APIConnectionError, RateLimitError) as exc:
                    msg = f"Gemini API error ({type(exc).__name__}): {exc}"
                    print(f"    ✗ Step {step}: {msg}", file=sys.stderr)
                    _append_trace(trace_path, {
                        "step": step, "timestamp": _now_iso(),
                        "type": "llm_error", "api_name": api_name,
                        "error": msg,
                        "traceback": traceback.format_exc(),
                    })
                    sequential_errors += 1
                    if sequential_errors >= MAX_SEQUENTIAL_ERRORS:
                        print(f"    ✗ Hard stop: {MAX_SEQUENTIAL_ERRORS} "
                              "sequential errors reached", file=sys.stderr)
                        _append_trace(trace_path, {
                            "step": step, "timestamp": _now_iso(),
                            "type": "hard_stop", "api_name": api_name,
                            "sequential_errors": sequential_errors,
                        })
                        return {
                            "api_name": api_name,
                            "status": "hard_stop",
                            "steps": step,
                            "sequential_errors": sequential_errors,
                        }
                    continue

                elapsed = time.monotonic() - t0
                usage = response.usage

                # Guard against empty choices (content filter blocks, etc.).
                if not response.choices:
                    error_msg = (
                        f"[{api_name}] Gemini returned empty choices "
                        f"(possible content filter block). "
                        f"Raw response: {response.model_dump_json()[:500]}"
                    )
                    print(f"    ✗ Step {step}: {error_msg}", file=sys.stderr)
                    _append_trace(trace_path, {
                        "step": step, "timestamp": _now_iso(),
                        "type": "llm_error", "api_name": api_name,
                        "error": error_msg,
                    })
                    sequential_errors += 1
                    if sequential_errors >= MAX_SEQUENTIAL_ERRORS:
                        _append_trace(trace_path, {
                            "step": step, "timestamp": _now_iso(),
                            "type": "hard_stop", "api_name": api_name,
                            "sequential_errors": sequential_errors,
                        })
                        return {
                            "api_name": api_name, "status": "hard_stop",
                            "steps": step,
                            "sequential_errors": sequential_errors,
                        }
                    continue

                choice = response.choices[0]

                # Log the LLM call.
                llm_trace: dict = {
                    "step": step,
                    "timestamp": _now_iso(),
                    "type": "llm_call",
                    "api_name": api_name,
                    "model": GEMINI_MODEL,
                    "elapsed_s": round(elapsed, 3),
                    "finish_reason": choice.finish_reason,
                    "prompt_tokens": usage.prompt_tokens if usage else None,
                    "completion_tokens": usage.completion_tokens if usage else None,
                    "total_tokens": usage.total_tokens if usage else None,
                }

                tool_calls = choice.message.tool_calls
                if tool_calls:
                    llm_trace["tool_calls"] = [
                        {"name": tc.function.name,
                         "arguments": tc.function.arguments}
                        for tc in tool_calls
                    ]
                else:
                    llm_trace["assistant_text"] = choice.message.content

                _append_trace(trace_path, llm_trace)
                print(f"    Step {step}: finish_reason={choice.finish_reason}, "
                      f"tokens={usage.total_tokens if usage else '?'}")

                # ── No tool calls → model is done ────────────────────────
                if not tool_calls:
                    final_text = choice.message.content or ""
                    print(f"    ✓ Final answer received ({len(final_text)} chars)")
                    _append_trace(trace_path, {
                        "step": step, "timestamp": _now_iso(),
                        "type": "final_answer", "api_name": api_name,
                        "answer": final_text,
                    })
                    return {
                        "api_name": api_name,
                        "status": "completed",
                        "steps": step,
                        "final_answer": final_text,
                    }

                # ── Execute tool calls via MCP ───────────────────────────
                # Add the assistant message with tool_calls to the history.
                # IMPORTANT: Gemini 3 Flash (thinking model) returns
                # extra_content.google.thought_signature on each tool call.
                # Using model_dump() preserves these fields automatically.
                messages.append({
                    "role": "assistant",
                    "content": choice.message.content,
                    "tool_calls": [tc.model_dump() for tc in tool_calls],
                })

                for tc in tool_calls:
                    fname = tc.function.name
                    try:
                        fargs = json.loads(tc.function.arguments)
                    except json.JSONDecodeError as exc:
                        sequential_errors += 1
                        raw_args = tc.function.arguments
                        error_msg = (
                            f"LLM hallucinated unparseable JSON for "
                            f"tool '{fname}': {raw_args!r} — {exc}"
                        )
                        print(
                            f"      ✗ JSON decode error "
                            f"({sequential_errors}/{MAX_SEQUENTIAL_ERRORS}): "
                            f"{error_msg}",
                            file=sys.stderr,
                        )
                        _append_trace(trace_path, {
                            "step": step, "timestamp": _now_iso(),
                            "type": "tool_error", "api_name": api_name,
                            "tool_name": fname, "tool_call_id": tc.id,
                            "raw_arguments": raw_args,
                            "error": error_msg,
                        })
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": error_msg,
                        })
                        if sequential_errors >= MAX_SEQUENTIAL_ERRORS:
                            _append_trace(trace_path, {
                                "step": step, "timestamp": _now_iso(),
                                "type": "hard_stop", "api_name": api_name,
                                "sequential_errors": sequential_errors,
                            })
                            return {
                                "api_name": api_name,
                                "status": "hard_stop",
                                "steps": step,
                                "sequential_errors": sequential_errors,
                            }
                        continue

                    print(f"      → Calling tool: {fname}({json.dumps(fargs, default=str)[:120]}…)")

                    # Call the MCP tool.
                    t1 = time.monotonic()
                    try:
                        result = await session.call_tool(fname, fargs)
                        tool_elapsed = time.monotonic() - t1

                        # Extract text content from the MCP result.
                        result_texts = []
                        is_error = getattr(result, "isError", False)
                        for content_item in result.content:
                            if hasattr(content_item, "text"):
                                result_texts.append(content_item.text)
                            else:
                                result_texts.append(str(content_item))

                        result_str = "\n".join(result_texts)

                        # Detect HTTP 4xx/5xx errors that mcp-openapi-proxy
                        # reports as successful tool results (isError=false).
                        if not is_error and _HTTP_ERROR_RE.search(result_str):
                            is_error = True

                        tool_trace = {
                            "step": step,
                            "timestamp": _now_iso(),
                            "type": "tool_result",
                            "api_name": api_name,
                            "tool_name": fname,
                            "tool_call_id": tc.id,
                            "request_payload": fargs,
                            "response_payload": result_str[:5000],
                            "is_error": is_error,
                            "elapsed_s": round(tool_elapsed, 3),
                        }
                        _append_trace(trace_path, tool_trace)

                        if is_error:
                            sequential_errors += 1
                            print(f"      ✗ Tool error ({sequential_errors}/{MAX_SEQUENTIAL_ERRORS}): "
                                  f"{result_str[:200]}")
                        else:
                            sequential_errors = 0
                            print(f"      ✓ Tool OK ({len(result_str)} chars, "
                                  f"{round(tool_elapsed, 2)}s)")

                    except Exception as exc:
                        tool_elapsed = time.monotonic() - t1
                        sequential_errors += 1
                        result_str = f"MCP call_tool exception: {exc}"
                        full_tb = traceback.format_exc()
                        print(
                            f"      ✗ Tool exception ({sequential_errors}/"
                            f"{MAX_SEQUENTIAL_ERRORS}):\n{full_tb}",
                            file=sys.stderr,
                        )
                        _append_trace(trace_path, {
                            "step": step, "timestamp": _now_iso(),
                            "type": "tool_error", "api_name": api_name,
                            "tool_name": fname, "tool_call_id": tc.id,
                            "request_payload": fargs,
                            "error": str(exc),
                            "traceback": full_tb,
                            "elapsed_s": round(tool_elapsed, 3),
                        })

                    # Add the tool result to the conversation (truncated
                    # to avoid blowing the LLM context window).
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": result_str[:MAX_TOOL_RESULT_CHARS],
                    })

                    # ── Hard stop check ──────────────────────────────────
                    if sequential_errors >= MAX_SEQUENTIAL_ERRORS:
                        print(f"    ✗ Hard stop: {MAX_SEQUENTIAL_ERRORS} "
                              "sequential errors reached", file=sys.stderr)
                        _append_trace(trace_path, {
                            "step": step, "timestamp": _now_iso(),
                            "type": "hard_stop", "api_name": api_name,
                            "sequential_errors": sequential_errors,
                        })
                        return {
                            "api_name": api_name,
                            "status": "hard_stop",
                            "steps": step,
                            "sequential_errors": sequential_errors,
                        }

            # Exhausted MAX_LOOP_ITERATIONS without a final answer.
            _append_trace(trace_path, {
                "step": step, "timestamp": _now_iso(),
                "type": "max_iterations", "api_name": api_name,
            })
            return {
                "api_name": api_name,
                "status": "max_iterations",
                "steps": step,
            }


# ── Main ─────────────────────────────────────────────────────────────────────

async def main() -> None:
    # Load environment.
    env_path = os.path.join(os.path.dirname(__file__), "keys.env")
    load_dotenv(env_path)
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print("ERROR: GEMINI_API_KEY not found in keys.env", file=sys.stderr)
        sys.exit(1)

    # Load workflows.
    with open(WORKFLOWS_FILE, "r", encoding="utf-8") as f:
        workflows = json.load(f)

    # Create traces directory.
    os.makedirs(TRACES_DIR, exist_ok=True)

    # Initialize Gemini client (OpenAI-compatible).
    gemini = OpenAI(
        api_key=api_key,
        base_url=GEMINI_BASE_URL,
    )

    print(f"MCP Runner — {len(workflows)} workflow(s), model={GEMINI_MODEL}")
    print(f"Traces → {os.path.abspath(TRACES_DIR)}/\n")

    summaries = []

    for i, wf in enumerate(workflows, 1):
        api_name = wf["api_name"]
        print(f"[{i}/{len(workflows)}] Processing workflow: {api_name}")

        trace_file = Path(TRACES_DIR) / f"{api_name}_trace.jsonl"
        # Wipe previous trace for this API.
        if trace_file.exists():
            trace_file.unlink()

        summary = await run_workflow(wf, gemini, trace_file)
        summaries.append(summary)
        print()

    # ── Summary ─────────────────────────────────────────────────────────
    print("=" * 60)
    print("Run Summary")
    print("=" * 60)
    for s in summaries:
        status_icon = {
            "completed": "✓",
            "hard_stop": "✗",
            "max_iterations": "⚠",
            "skipped": "–",
            "no_tools": "–",
        }.get(s["status"], "?")
        info = f"  {status_icon} {s['api_name']}: {s['status']}"
        if "steps" in s:
            info += f" ({s['steps']} steps)"
        print(info)
    print()

    # Write combined summary trace.
    summary_path = Path(TRACES_DIR) / "_run_summary.json"
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump({
            "timestamp": _now_iso(),
            "model": GEMINI_MODEL,
            "workflows": summaries,
        }, f, indent=2, ensure_ascii=False, default=str)
    print(f"Summary written to {summary_path}")


if __name__ == "__main__":
    asyncio.run(main())
