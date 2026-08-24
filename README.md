# Agentic API Readiness

A safety-conscious auditing pipeline for a practical question: **can an LLM agent use an OpenAPI-defined API reliably, economically, and without leaking sensitive data?**

The system turns OpenAPI operations into MCP tools, generates multi-step workflows, executes or replays them, grades the resulting traces, estimates cost and capacity, and redacts the final artifacts. It supports a fully offline dry-run for development and CI; live execution is always explicit.

## Why it matters

An API can be valid for human developers and still be difficult for an agent: ambiguous operation names, missing authentication context, oversized schemas, weak error messages, or unsafe trace handling can all break autonomous workflows. This project evaluates that layer before a tool is exposed to an agent.

## Architecture

See [PIPELINE_ARCHITECTURE.md](./PIPELINE_ARCHITECTURE.md) for full stage details.

```
Stage 0        Stage 1       Stage 2       Stage 3       Stage 4       Stage 5       Stage 6
Validate  →    Lint      →   Slice     →   Auth      →   Simulate  →   Grade     →   Redact
Registry        Spectral      $ref deps     HTTP ping     MCP runner    Score/report  PII scrub
```

Each stage writes an inspectable artifact. A failure stops or degrades the run according to the selected policy instead of silently producing a misleading score.

## Quick start

### 1. Requirements

- Python 3.9+
- Node.js 18+ (for Spectral CLI)
- `jq`

### 2. Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
npm install -g @stoplight/spectral-cli
```

### 3. API Keys

```bash
cp keys.env.example keys.env
# Add only the credentials needed for the API you are testing.
# The offline dry-run below needs no real credentials.
```

### 4. Running the Pipeline

Run the unified CLI:

```bash
# Offline dry run — lint, slice, and grade fixtures; no external API calls
python cli/run_pipeline.py --api Stripe --workflow-index 0 --dry-run

# Live run — full pipeline with real API keys
python cli/run_pipeline.py --api Stripe --workflow-index 0 --live

# With options
python cli/run_pipeline.py --live --api Stripe --workflow-index 0 --fail-on-lint --estimate-cost
```

Output: `reports/<api_name>/workflow_<N>/pipeline_summary.json` and, when enabled, an `agentic_readiness_report.pdf`. See a [sanitized example summary](docs/example-pipeline-summary.json).

### 5. Adding a New API

Drop your OpenAPI spec into `specs/`, then auto-generate a batch of targeted testing workflows:

```bash
python pipeline/generate_workflows_batch.py specs/your_api.yaml --api-name YourAPI -n 20
```

Workflow generation uses a configured model to read the spec and propose focused multi-step tests. Generated workflows must be validated before execution:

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

## Safety defaults

- `--dry-run` is the development and CI default.
- `--live` is required before any real endpoint is called.
- `keys.env` and common secret formats are blocked by pre-commit and CI checks.
- Trace/report stages redact likely credentials and personal data.
- Example credentials are empty placeholders; no production keys belong in the repository.

Read the [operator runbook](RUNBOOK.md) before a live evaluation.

## Development and testing

```bash
# Run the complete test suite
pytest tests/ -v

# Run only pipeline module tests
pytest tests/test_pipeline.py -v

# Install pre-commit hooks for secret protection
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

CI performs secret scanning across every tracked file, OpenAPI linting, unit/pipeline tests, and an offline CLI smoke run.

## Limitations

- A high readiness score does not prove an API or agent is secure.
- Simulation quality depends on workflow coverage and the behavior of the selected model.
- Live endpoints can change independently of their OpenAPI specification.
- The included third-party specifications and workflow fixtures are examples; review their terms and authorization requirements before use.

## Further reading

- [RUNBOOK.md](./RUNBOOK.md) — Operator runbook, troubleshooting, go/no-go decision matrix
- [PIPELINE_ARCHITECTURE.md](./PIPELINE_ARCHITECTURE.md) — Detailed stage-by-stage architecture

## Author

[Igor Kołodziej](https://igor-kolodziej.github.io/) · [LinkedIn](https://www.linkedin.com/in/igor-kolodziej/)
