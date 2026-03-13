# Agentic Readiness API Auditing Pipeline

Evaluates how well OpenAPI-defined HTTP APIs can be autonomously navigated by an LLM agent. Uses the Model Context Protocol (MCP) to proxy tool executions dynamically.

## Architecture

See [PIPELINE_ARCHITECTURE.md](./PIPELINE_ARCHITECTURE.md) for full stage details.

```
Stage 0        Stage 1       Stage 2       Stage 3       Stage 4       Stage 5       Stage 6
Validate  →    Lint      →   Slice     →   Auth      →   Simulate  →   Grade     →   Redact
Registry        Spectral      $ref deps     HTTP ping     MCP+Gemini    Score/PDF     PII scrub
```

## Quickstart

### 1. Requirements

- Python 3.9+
- Node.js 18+ (for Spectral CLI)
- `jq` (install: `brew install jq` or `apt-get install jq`)

### 2. Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
npm install -g @stoplight/spectral-cli
```

### 3. API Keys

```bash
cp keys.env.example keys.env
# Fill in your actual API keys
```

### 4. Running the Pipeline

**One-command execution** via the unified CLI:

```bash
# Dry run — lint + slice + grade existing traces (no API calls)
python cli/run_pipeline.py --api Stripe --workflow-index 0 --dry-run

# Live run — full pipeline with real API keys
python cli/run_pipeline.py --api Stripe --workflow-index 0 --live

# With options
python cli/run_pipeline.py --live --api Stripe --workflow-index 0 --fail-on-lint --estimate-cost
```

Output: `reports/<api_name>/workflow_<N>/pipeline_summary.json` + `agentic_readiness_report.pdf`

### 5. Adding a New API

Drop your OpenAPI spec into `specs/`, then auto-generate a batch of targeted testing workflows:

```bash
python pipeline/generate_workflows_batch.py specs/your_api.yaml --api-name YourAPI -n 20
```

This uses `gemini-3.1-pro-preview` to read the spec and generate multi-step testing prompts in small valid chunks (handling rate limits). Validate with:

```bash
python pipeline/validate_workflows.py
```

### 6. Running Individual Stages

You can also run each stage independently:

```bash
# Lint
./run_lint.sh                         # or: python -m pipeline.lint_wrapper

# Slice
python slice_specs.py

# Validate keys
python validate_keys.py

# Agentic simulation
python mcp_runner.py

# Grade traces
python ax_grader.py

# Estimate workflow tests capacity
python pipeline/capacity_planner.py

# Estimate test cost
python -m pipeline.cost_estimator
```

## Development & Testing

```bash
# Run all tests (55 tests)
pytest tests/ -v

# Run only pipeline module tests
pytest tests/test_pipeline.py -v

# Install pre-commit hooks for secret protection
pip install pre-commit
pre-commit install
```

## Project Structure

| Directory/File             | Purpose                                                                             |
| -------------------------- | ----------------------------------------------------------------------------------- |
| `cli/run_pipeline.py`      | Unified CLI entrypoint (`--dry-run` / `--live`)                                     |
| `pipeline/`                | Automation modules (redact, cost, lint, model policy, secrets, workflow generation) |
| `specs/`                   | Raw OpenAPI specs                                                                   |
| `traces/`                  | JSONL telemetry from agent runs                                                     |
| `reports/`                 | PDF reports + JSON summaries                                                        |
| `tests/`                   | Pytest suite                                                                        |
| `workflows/registry/`      | Workflow definitions per API                                                        |
| `RUNBOOK.md`               | Operator runbook with go/no-go checklist                                            |
| `PIPELINE_ARCHITECTURE.md` | Full architecture documentation                                                     |

## Further Reading

- [RUNBOOK.md](./RUNBOOK.md) — Operator runbook, troubleshooting, go/no-go decision matrix
- [PIPELINE_ARCHITECTURE.md](./PIPELINE_ARCHITECTURE.md) — Detailed stage-by-stage architecture
