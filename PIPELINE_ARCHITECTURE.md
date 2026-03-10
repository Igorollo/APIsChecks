# Agentic Readiness Pipeline Architecture

This document describes the end-to-end architecture and execution flow of the Agentic Readiness API Auditing Pipeline. The goal of this pipeline is to evaluate how well public HTTP APIs (defined via OpenAPI schemas) can be autonomously navigated and utilized by an LLM agent without human intervention.

---

## 🏗 Pipeline Stages

### Stage 0: Manual Configuration & Input
- **OpenAPI Specs (`/specs/`)**: The pipeline begins by the user manually dumping OpenAPI/Swagger specification files (`.json` or `.yaml`) into the `specs/` directory.
- **Workflow Definitions (`workflows.json`)**: The user configures `workflows.json` to map specific API definitions to target LLM prompts (e.g., "Find the user 'test@demo.com' and delete them"). This file acts as the configuration manifest for the entire pipeline.

### Stage 1: Semantic Linting (`run_lint.sh`)
- **Action**: Uses Stoplight Spectral (`.spectral.yaml`) to statically analyze the raw OpenAPI specifications in the `specs/` directory to ensure they are ergonomically optimal for an LLM context window.
- **Rules applied**:
  - `operation-id-length`: Ensures `operationId` is under 50 characters to save tokens.
  - `description-length-limit`: Ensures parameter descriptions do not exceed 200 characters to prevent context bloating.
  - `require-enum-or-example`: Forces parameters to have an `enum` or `example` to ground LLM hallucination.
  - `no-inline-schemas`: Forces the use of `$ref` components rather than deeply nested inline objects.
- **Output**: Generates a `lint_results.csv` highlighting structural schema flaws. *(Note: The pipeline currently does not halt if linting fails).*

### Stage 2: Schema Slicing (`slice_specs.py`)
- **Action**: OpenAPI files are often massive (e.g., Stripe's 3MB spec). This script parses `workflows.json`, locates the requested endpoints for each API, and statically extracts **only** those specific paths.
- **Dependency Resolution**: It recursively traverses and extracts all necessary `$ref` pointers (schemas, parameters, responses, security schemes) so that the sliced schema remains fully valid.
- **Exception/Quirk**: Gemini's `FunctionDeclaration` parser struggles with deeply nested `$ref` properties inside `inputSchema`. Therefore, the slicer explicitly **inlines the `$ref` pointers** inside tool execution definitions while keeping global `components` intact.
- **Output**: Writes minimized spec schemas to `specs/sliced/sliced_<filename>`.

### Stage 3: Auth Pre-Flight Validation (`validate_keys.py`)
- **Action**: Ensuring the LLM doesn't waste time and tokens failing on `401 Unauthorized` responses. The script parses the `securitySchemes` natively from the sliced specifications to discover what authentication mechanisms exist (Bearer, API Key, Basic, etc.).
- **Environment Generation**: Generates `keys.env.example` dynamically explicitly listing the required API keys.
- **HTTP Ping**: Reads the active keys from `keys.env` and executes a lightweight live HTTP GET request to the target API using the extracted auth rules. If the API returns a 401 or 403, validation fails, and the pipeline halts.

### Stage 4: MCP Simulation Loop (`mcp_runner.py`)
- **Action**: The core LLM interaction layer. It iterates through the workflows and spins up a local instance of the Model Context Protocol (MCP) using a modified `mcp-openapi-proxy`.
- **Auth Injection Engine (`mcp_proxy_wrapper.py`)**: 
  - Standard `mcp-openapi-proxy` has hardcoded bugs: it forces all `api-key` auth types into the HTTP headers (ignoring `in: query` OpenAPI directives) and drops query parameters on POST requests.
  - Our wrapper (`mcp_proxy_wrapper.py`) intercepts the underlying `requests.request` module via monkey-patching and dynamically patches query string parameters (like for `RapidAPI IPGeolocation`) before the proxy fires the network request.
  - Custom exceptions (like Notion's mandatory `Notion-Version` header) are natively passed via standard proxy `EXTRA_HEADERS`.
- **Agentic Loop**: Binds the sliced tools to the Google Gemini (`gemini-3-flash-preview`) client. The LLM iterates in a recursive tool-calling loop, attempting to fulfill the string `prompt`.
- **Failsafe**: To prevent infinite LLM hallucination loops or persistent API failures, the runner implements a hard-stop if it receives 5 sequential HTTP Error codes (4xx/5xx).
- **Output**: Emits full JSONL telemetry into `traces/<api_name>_trace.jsonl` tracking thoughts, steps, tokens, and raw HTTP payloads.

### Stage 5: Agentic Readiness Grader (`ax_grader.py`)
- **Action**: Acts as an automated judge parsing the resulting `JSONL` trace telemetry.
- **Evaluation Criteria**: 
  - Measures total steps taken and tokens consumed.
  - Detects **"Hallucination Loops"** (the model calling the same non-existent parameters repeatedly).
  - Detects **"Pagination Traps"** (the model getting stuck navigating high-volume `next_cursor` lists without utilizing filters).
  - Detects **"Payload Crash"** (the ability to successfully format heavily nested dictionaries without receiving 400 Bad Request errors).
- **Reporting**: Calculates an explicit out-of-100 `Agentic Readiness Score` for each API.
- **Output**: Renders `traces/agentic_readiness_report.pdf` visualizing the pipeline results and final score breakdown.

---

## ⚠️ Known Limitations & Exceptions

1. **Proxy Framework Hardcoding:**
   The `mcp-openapi-proxy` module used for the bridging standard is structurally fragile regarding advanced authentication schemes. We mitigate this using `mcp_proxy_wrapper.py`, but any future APIs requiring complex signature-based authentication (e.g., AWS sigv4) will require deep extensions to the wrapper. 

2. **Strict Custom Headers (e.g., Notion):**
   APIs that require mandatory, non-standard workflow headers (like `Notion-Version: 2022-06-28`) cannot be inferred entirely by the LLM natively. Currently, these are explicitly injected in `mcp_runner.py` via `EXTRA_HEADERS`.

3. **Gemini Schema Parser Strictness:**
   Gemini requires `inputSchema` schemas to be perfectly defined inline within the Tool description. Any schema definition pointing to `#components/schemas/...` inside an endpoint parameter will cause a `400 Invalid JSON payload` at the SDK layer. The slicer specifically targets and inlines parameter `$refs` to bypass this constraint.
