# Agentic Readiness API Auditing Pipeline

This project evaluates how well OpenAPI-defined HTTP APIs can be autonomously navigated by an LLM agent without human intervention. The pipeline uses the Model Context Protocol (MCP) to proxy tool executions dynamically.

## Architecture

Please see [PIPELINE_ARCHITECTURE.md](./PIPELINE_ARCHITECTURE.md) for details on the pipeline stages, architecture constraints, and data flows.

## Quickstart

### 1. Requirements

Ensure you have Python 3.9+ and Node.js installed on your machine.
- Node.js is required for Stoplight Spectral (linting OpenAPI schemas).
- `jq` is required for spectral lint runner (install via `brew install jq` or `apt-get install jq`).

### 2. Setup

Create and activate a virtual environment:
```bash
python3 -m venv .venv
source .venv/bin/activate
```

Install the dependencies utilizing `pyproject.toml` (or use `uv` for faster installations):
```bash
pip install -e .
```

Install Spectral CLI for OpenAPI linting:
```bash
npm install -g @stoplight/spectral-cli
```

### 3. API Keys

Copy the placeholder environment file and fill in your actual API keys:
```bash
cp keys.env.example keys.env
```

### 4. Running the Pipeline

1. **Lint OpenAPI Specs**:
   ```bash
   FAIL_ON_ERROR=true ./run_lint.sh
   ```

2. **Slice Specs for LLM Use**:
   ```bash
   python slice_specs.py
   ```

3. **Validate Keys dynamically**:
   ```bash
   python validate_keys.py
   ```

4. **Launch Agentic Runner**:
   ```bash
   python mcp_runner.py
   ```

5. **Grade the Results**:
   ```bash
   python ax_grader.py traces/
   ```

## Development & Testing

Run unit tests via `pytest`:
```bash
pytest
```
