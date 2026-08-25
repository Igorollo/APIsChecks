# Agentic Readiness Pipeline - Operator Runbook

## Pre-requisites

| Requirement  | Check                                                              |
| ------------ | ------------------------------------------------------------------ |
| Python 3.9+  | `python3 --version`                                                |
| Node.js 18+  | `node --version`                                                   |
| Spectral CLI | `spectral --version` (install: `npm i -g @stoplight/spectral-cli`) |
| jq           | `jq --version` (install: `brew install jq`)                        |
| Virtual env  | `source .venv/bin/activate`                                        |
| Dependencies | `pip install -e .`                                                 |
| API keys     | `keys.env` populated (copy from `keys.env.example`)                |
| Pre-commit   | `pre-commit install` (install: `pip install pre-commit`)           |

## Running the Pipeline

### Dry Run (no API calls, lint + slice + grade existing traces)
```bash
python cli/run_pipeline.py --api Stripe --workflow-index 0 --dry-run
```

### Live Run (full pipeline with real API keys)
```bash
python cli/run_pipeline.py --api Stripe --workflow-index 0 --live
```

### With options
```bash
# Halt on lint errors
python cli/run_pipeline.py --api Stripe --workflow-index 0 --live --fail-on-lint

# Show cost estimate first
python cli/run_pipeline.py --api Stripe --workflow-index 0 --live --estimate-cost

# Custom root output directory
python cli/run_pipeline.py --api Stripe --workflow-index 0 --live --output-dir reports/2026-03-10

# Skip trace redaction
python cli/run_pipeline.py --api Stripe --workflow-index 0 --live --skip-redact
```

## Pipeline Stages

| #   | Stage        | Script                           | What it does                          | Failure action                                |
| --- | ------------ | -------------------------------- | ------------------------------------- | --------------------------------------------- |
| 0   | **Validate** | `pipeline/validate_workflows.py` | Validates registry schema + spec refs | Fix registry JSON fields                      |
| 1   | **Lint**     | `pipeline/lint_wrapper.py`       | Spectral lints all specs in `specs/`  | Review `lint_results.csv`, fix specs          |
| 2   | **Slice**    | `slice_specs.py`                 | Extracts endpoints + $ref deps        | Check registry paths match specs              |
| 3   | **Auth**     | `validate_keys.py`               | Validates API keys via HTTP ping      | Update `keys.env` with valid keys             |
| 4   | **Runner**   | `mcp_runner.py`                  | LLM agent executes workflows via MCP  | Check `traces/` for errors                    |
| 5   | **Grade**    | `ax_grader.py`                   | Scores traces, generates PDF report   | Review `reports/agentic_readiness_report.pdf` |
| 6   | **Redact**   | `pipeline/redact.py`             | Removes PII/secrets from trace files  | Manual review if redaction fails              |

## Adding a New API

1. **Add the spec**: Drop the OpenAPI JSON/YAML file into `specs/`.

2. **Estimate Workflow Capacity**:
   ```bash
   python pipeline/capacity_planner.py
   ```
   *Run this before generating workflows to see the recommended targeted `-n` generation count for the given API.*

3. **Generate workflows** (LLM-powered):
   ```bash
   python pipeline/generate_workflows_batch.py specs/new_api.yaml --api-name MyAPI -n 20
   ```
   This uses `gemini-3.1-pro-preview` to analyze the spec and auto-generate batches of multi-step workflow entries with branching logic, safely handling rate-limits.

3. **Or create manually**: Add an entry to `workflows/registry/<api>_workflows.json`:
   ```json
   {
     "api_name": "MyAPI",
     "spec_file": "my_api.yaml",
     "prompt": "Search for... then create... if X, do Y...",
     "allowed_endpoints": ["/v1/resource", "/v1/resource/{id}"]
   }
   ```

4. **Validate**:
   ```bash
   python pipeline/validate_workflows.py
   ```

5. **Add the API key** to `keys.env`:
   ```
   MYAPI_API_KEY=your_key_here
   ```

6. **Run the pipeline for a specific workflow**:
   ```bash
   # Run the first generated workflow (index 0)
   python cli/run_pipeline.py --api MyAPI --workflow-index 0 --live
   ```
   *Note: To run the next generated workflow for this API, increment the index (e.g., `--workflow-index 1`). Output reports are saved in `reports/MyAPI/workflow_<N>/`.*

## Go/No-Go Decision for Paid Pilots

| Criterion                           | Threshold      | Status |
| ----------------------------------- | -------------- | ------ |
| Dry run exits 0                     | Required       | [ ]    |
| All tests pass (`pytest tests/ -v`) | Required       | [ ]    |
| Auth pre-flight passes (no 401/403) | Required       | [ ]    |
| Average Agentic Readiness Score     | >= 60/100      | [ ]    |
| No unredacted PII in traces         | Required       | [ ]    |
| Cost estimate within budget         | < $5 per audit | [ ]    |
| Pre-commit hooks installed          | Required       | [ ]    |

**Decision**: Proceed to paid pilot ONLY when all "Required" items are checked.

## Cost Control

- **Default model**: Gemini Flash (~$0.075/1M input tokens)
- **Escalation**: Gemini Pro for complex failures (max 3 calls per audit)
- **Workflow generation**: Gemini 3.1 Pro Preview (one-time per new API)
- **Run estimate**: `python -m pipeline.cost_estimator`
- **Typical 4-workflow audit**: approximately $0.01-$0.05

## Secret Protection

| Layer        | Tool                           | What it blocks                            |
| ------------ | ------------------------------ | ----------------------------------------- |
| Pre-commit   | `detect-secrets`               | Known secret patterns                     |
| Pre-commit   | `pipeline/check_no_secrets.py` | `keys.env`, Stripe keys, Bearer tokens    |
| `.gitignore` | Git                            | `keys.env`, `traces/`, `reports/`         |
| CI           | `pipeline/check_no_secrets.py` | Same as pre-commit, run in GitHub Actions |

Install pre-commit hooks:
```bash
pip install pre-commit
pre-commit install
```

## Troubleshooting

| Symptom                         | Fix                                                                  |
| ------------------------------- | -------------------------------------------------------------------- |
| `spectral: command not found`   | `npm i -g @stoplight/spectral-cli`                                   |
| `ModuleNotFoundError`           | Activate venv: `source .venv/bin/activate && pip install -e .`       |
| Auth returns 401/403            | Rotate key in `keys.env`, re-run `python validate_keys.py`           |
| Runner hangs                    | Check `traces/` for last JSONL entry; likely rate-limited            |
| Score is 0                      | Review trace for `hard_stop`; agent hit 5 consecutive errors         |
| LLM generates invalid endpoints | Generator auto-strips method prefixes; check spec has expected paths |
| Registry validation error       | Run `python pipeline/validate_workflows.py` for details              |
| LLM generates invalid endpoints | Generator auto-strips method prefixes; check spec has expected paths |
