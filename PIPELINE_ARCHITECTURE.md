# Agentic Readiness Pipeline Architecture

This document describes the end-to-end architecture and execution flow of the Agentic Readiness API Auditing Pipeline. The goal is to evaluate how well public HTTP APIs (defined via OpenAPI schemas) can be autonomously navigated and utilized by an LLM agent without human intervention.

---

## Pipeline Stages

> Run the full pipeline via: `python cli/run_pipeline.py --api MyAPI --workflow-index 0 --live`

### Stage 0: Workflow Configuration & Validation
- **OpenAPI Specs (`/specs/`)**: Users add OpenAPI/Swagger specification files (`.json` or `.yaml`) to `specs/`.
- **Workflow Definitions (`workflows/registry/`)**: Maps APIs to multi-step LLM prompts and allowed endpoints. This is the pipeline's configuration manifest.
- **LLM-Powered Generation (`pipeline/generate_workflows_batch.py`)**: When a new spec is added, run:
  ```bash
  python pipeline/generate_workflows_batch.py specs/new_api.yaml --api-name MyAPI -n 20
  ```
  Uses `gemini-3.1-pro-preview` to read the spec, select clustered groups of endpoints, and auto-generate multiple multi-step branching prompts in batches handling rate-limits dynamically.
- **Schema Validation (`pipeline/validate_workflows.py`)**: Ensures the `workflows/registry/` files are well-formed by checking required fields, spec file existence, endpoint presence, duplicates, and prompt quality.
- **Output**: Validated JSON arrays in the registry. These files can be written entirely manually by humans, or it can be a mix of manual entries and auto-generated entries from the LLM generator.

### Stage 1: Semantic Linting (`run_lint.sh` / `pipeline/lint_wrapper.py`)
- **Action**: Uses Stoplight Spectral (`.spectral.yaml`) to statically analyze raw OpenAPI specs for LLM ergonomics.
- **Rules**:
  - `operation-id-length`: `operationId` under 50 chars (save tokens)
  - `description-length-limit`: Descriptions under 200 chars (prevent context bloating)
  - `require-enum-or-example`: Forces `enum` or `example` to ground hallucination
  - `no-inline-schemas`: Forces `$ref` components over deeply nested inline objects
- **Python Wrapper**: `pipeline/lint_wrapper.py` wraps Spectral CLI, returning structured `LintResult` dataclasses with JSON serialization.
- **Output**: `lint_results.csv` + structured JSON. Pipeline can halt on errors via `--fail-on-lint`.

### Stage 2: Schema Slicing (`slice_specs.py`)
- **Action**: Parses `workflows/registry/` files, locates requested endpoints, and extracts only those paths from massive specs (e.g., Stripe's 7MB spec).
- **Dependency Resolution**: Recursively traverses all `$ref` pointers (schemas, parameters, responses, security schemes).
- **Gemini Compatibility & `$ref` Inlining**: 
  - **The Problem**: OpenAPI specs heavily use `$ref: "#/components/schemas/UserModel"` to avoid repeating structures. However, Gemini's `FunctionDeclaration` API (used to tell the LLM what tools exist) does not understand `$ref` pointers; it requires the entire parameter schema to be fully defined inline.
  - **The Solution**: The slicer (and the runtime) traverse the JSON schema tree. Whenever they find a `$ref` string, they look up that component in the spec, deep-copy its contents, and replace the `$ref` pointer with the actual object. This ensures Gemini sees the complete parameter structure.
- **Output**: Minimized specs in `specs/sliced/sliced_<filename>`.

### Stage 3: Auth Pre-Flight Validation (`validate_keys.py`)
- **Action**: Parses `securitySchemes` from sliced specs. Discovers required auth (Bearer, API Key, Basic).
- **Environment Generation**: Dynamically generates `keys.env.example` listing required keys.
- **HTTP Ping**: Reads active keys from `keys.env` and executes a lightweight HTTP GET request. A 401 or 403 response stops the pipeline.

### Stage 4: MCP Simulation Loop (`mcp_runner.py`)
- **Action**: Core LLM interaction layer. Iterates workflows, spawns local MCP servers via `mcp-openapi-proxy`.
- **Auth Injection (`mcp_proxy_wrapper.py`)**: Patched wrapper that fixes `mcp-openapi-proxy` query parameter bugs and injects API keys correctly. Custom headers (e.g., Notion's `Notion-Version`) passed via `EXTRA_HEADERS`.
- **Agentic Loop**: Binds sliced tools to Gemini (`gemini-3-flash-preview`). LLM iterates in a tool-calling loop.
- **Failsafe**: Hard-stop after 5 sequential HTTP errors (4xx/5xx) to prevent infinite hallucination loops.
- **Output**: Full JSONL telemetry in `traces/<api_name>/workflow_<N>/<api_name>_trace.jsonl`, including thoughts, steps, tokens, and HTTP payloads.

### Stage 5: Agentic Readiness Grader (`ax_grader.py`)
- **Action**: Automated judge parsing JSONL trace telemetry.
- **Detectors**:
  - **Hallucination Loop**: LLM calling same non-existent parameters repeatedly
  - **Pagination Trap**: LLM stuck navigating `next_cursor` lists without filters
  - **Payload Crash**: Failed to format nested dicts, causing 400 errors
- **Scoring**: `Agentic Readiness Score` from 0 to 100 for each API.
- **Output**: `reports/<api_name>/workflow_<N>/agentic_readiness_report.pdf` with score breakdown.

### Stage 6: Trace Redaction (`pipeline/redact.py`)
- **Purpose**: To completely sanitize the agent's interaction logs, ensuring that no sensitive user data, PII, or authentic API keys are ever committed to version control, exposed in PDF reports, or leaked in logs shared with third parties.
- **How it Works**: 
  - It opens each `JSONL` trace file in `traces/` and processes it line-by-line.
  - **Regex Scanning**: It scans all string values for recognizable patterns like email addresses, Stripe API keys (`sk_live_...`), JSON Web Tokens (JWTs), and credit card numbers, replacing them with generic tags like `[REDACTED_EMAIL]`.
  - **Key-Based Filtering**: It recursively traverses the JSON dictionaries. If it finds any JSON key that implies sensitive data (e.g., `password`, `secret`, `token`, `api_key`), it completely overwrites the value with `[REDACTED]`.
- **Output**: Trace files safely sanitized and overwritten in-place.

---

## Safety and Cost Controls

### Secret Protection
- **Pre-commit hooks** (`.pre-commit-config.yaml`): `detect-secrets` + custom `pipeline/check_no_secrets.py` block API keys from git.
- **`.gitignore`**: Excludes `keys.env`, traces, reports, sliced specs.

### LLM Model Policy (`pipeline/model_policy.py`)
- **Default**: Gemini Flash (~$0.075/1M input tokens)
- **Escalation**: Gemini Pro for complex failures (max 3 Pro calls/audit)
- **Triggers**: >3 sequential errors, hallucination loop detected, >5k tokens in single sim

### Cost Estimation (`pipeline/cost_estimator.py`)
- Per-audit cost estimates with per-stage and per-model pricing.
- Typical 4-workflow audit: approximately $0.01-$0.05.

---

## Known Limitations and Exceptions

1. **Proxy Framework Hardcoding:** `mcp-openapi-proxy` is fragile with advanced auth. Mitigated by `mcp_proxy_wrapper.py`, but AWS sigv4 or complex signature auth will need deep extensions.

2. **Strict Custom Headers (e.g., Notion):** APIs requiring mandatory non-standard headers (like `Notion-Version: 2022-06-28`) are explicitly injected in `mcp_runner.py` via `EXTRA_HEADERS`.

3. **Gemini Schema Parser Strictness:** Gemini requires fully inlined `inputSchema`. Any `$ref` pointer in tool parameters causes `400 Invalid JSON payload`. The slicer inlines all parameter `$ref`s.

---

## Repository Structure

```
check_APIs/
+-- cli/
|   +-- run_pipeline.py          # Unified CLI entrypoint (--dry-run / --live)
+-- pipeline/
|   +-- redact.py                # PII/secret redaction
|   +-- model_policy.py          # Flash/Pro model selection + prompts
|   +-- cost_estimator.py        # Per-audit cost estimates
|   +-- lint_wrapper.py          # Python wrapper for Spectral CLI
|   +-- check_no_secrets.py      # Pre-commit secret scanner
|   +-- validate_workflows.py    # Registry schema validator
|   +-- generate_workflows_batch.py # Scalable LLM-powered batch workflow generator
+-- specs/                       # Raw OpenAPI specs
|   +-- sliced/                  # Slicer output
+-- traces/                      # JSONL telemetry (gitignored)
+-- reports/                     # PDF reports + JSON summaries (gitignored)
+-- tests/                       # Pytest suite (65 tests)
+-- slice_specs.py               # Schema slicer
+-- validate_keys.py             # Auth pre-flight checker
+-- mcp_runner.py                # MCP + Gemini agentic loop
+-- mcp_proxy_wrapper.py         # Auth injection wrapper
+-- ax_grader.py                 # Trace grader + PDF reporter
+-- run_lint.sh                  # Spectral lint runner (bash)
+-- workflows/                   # Workflow definitions (registry)
+-- .spectral.yaml               # Spectral ruleset
+-- .pre-commit-config.yaml      # Pre-commit hooks
+-- RUNBOOK.md                   # Operator runbook
+-- PIPELINE_ARCHITECTURE.md     # This file
```
