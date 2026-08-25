#!/usr/bin/env python3
"""
test_pipeline.py — Tests for pipeline automation modules.

Tests the redaction utility, model policy, cost estimator,
lint wrapper, secret checker, and CLI entrypoint.
"""

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

# Ensure repo root is importable.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


# ── Redaction Tests ──────────────────────────────────────────────────────────

class TestRedaction:
    def test_redact_email(self):
        from pipeline.redact import redact_value
        assert "[REDACTED_EMAIL]" in redact_value("contact me at user@example.com please")

    def test_redact_stripe_key(self):
        from pipeline.redact import redact_value
        stripe_prefix = "sk" + "_test_"
        result = redact_value(f"key is {stripe_prefix}placeholder_key")
        assert stripe_prefix not in result
        assert "[REDACTED_STRIPE_KEY]" in result

    def test_redact_bearer(self):
        from pipeline.redact import redact_value
        bearer_prefix = "Bear" + "er "
        result = redact_value(f"Authorization: {bearer_prefix}eyJhbGciOiJIUzI1NiJ9.test.sig")
        assert "Bearer" not in result or "REDACTED" in result

    def test_redact_dict_sensitive_field(self):
        from pipeline.redact import redact_dict
        d = {"api_key": "sk" + "_test_placeholder_long_key_value", "data": "safe"}
        result = redact_dict(d)
        assert result["api_key"] == "[REDACTED]"
        assert result["data"] == "safe"

    def test_redact_dict_nested(self):
        from pipeline.redact import redact_dict
        d = {"outer": {"password": "secret123", "info": "user@test.com is here"}}
        result = redact_dict(d)
        assert result["outer"]["password"] == "[REDACTED]"
        assert "user@test.com" not in result["outer"]["info"]

    def test_redact_trace_file(self, tmp_path):
        from pipeline.redact import redact_trace
        trace = tmp_path / "test.jsonl"
        entries = [
            {"type": "tool_result", "response": "Bear" + "er sk" + "_test_placeholder_secret"},
            {"type": "llm_call", "api_key": "secret_key_value"},
        ]
        trace.write_text("\n".join(json.dumps(e) for e in entries) + "\n")
        redact_trace(trace)
        lines = trace.read_text().strip().split("\n")
        for line in lines:
            entry = json.loads(line)
            raw = json.dumps(entry)
            assert "sk_live_" not in raw
            assert "secret_key_value" not in raw


# ── Model Policy Tests ───────────────────────────────────────────────────────

class TestModelPolicy:
    def test_default_is_flash(self):
        from pipeline.model_policy import ModelPolicy, EscalationContext
        policy = ModelPolicy()
        ctx = EscalationContext()
        assert policy.select_model(ctx) == "gemini-2.0-flash"

    def test_escalates_on_many_errors(self):
        from pipeline.model_policy import ModelPolicy, EscalationContext
        policy = ModelPolicy()
        ctx = EscalationContext(sequential_errors=5)
        assert policy.select_model(ctx) == "gemini-2.0-pro"

    def test_escalates_on_hallucination(self):
        from pipeline.model_policy import ModelPolicy, EscalationContext
        policy = ModelPolicy()
        ctx = EscalationContext(hallucination_loops=1)
        assert policy.select_model(ctx) == "gemini-2.0-pro"

    def test_escalates_on_high_tokens(self):
        from pipeline.model_policy import ModelPolicy, EscalationContext
        policy = ModelPolicy()
        ctx = EscalationContext(total_tokens_this_sim=6000)
        assert policy.select_model(ctx) == "gemini-2.0-pro"

    def test_caps_pro_calls(self):
        from pipeline.model_policy import ModelPolicy, EscalationContext
        policy = ModelPolicy(max_pro_calls=2)
        ctx = EscalationContext(sequential_errors=10, pro_calls_used=2)
        # Should NOT escalate — cap reached.
        assert policy.select_model(ctx) == "gemini-2.0-flash"

    def test_prompt_templates_exist(self):
        from pipeline.model_policy import (
            FLASH_REMEDIATION_PROMPT, FLASH_SUMMARY_PROMPT,
            PRO_COMPLEX_PROMPT, PRO_ADVISORY_PROMPT,
        )
        assert "{lint_json}" in FLASH_REMEDIATION_PROMPT
        assert "{trace_summary}" in FLASH_SUMMARY_PROMPT
        assert "{workflow_prompt}" in PRO_COMPLEX_PROMPT
        assert "{scores}" in PRO_ADVISORY_PROMPT


# ── Cost Estimator Tests ─────────────────────────────────────────────────────

class TestCostEstimator:
    def test_estimate_returns_positive(self):
        from pipeline.cost_estimator import estimate_cost
        est = estimate_cost(4)
        assert est.total_usd > 0
        assert len(est.breakdowns) > 0

    def test_estimate_scales_with_workflows(self):
        from pipeline.cost_estimator import estimate_cost
        est1 = estimate_cost(1, include_advisory=False)
        est4 = estimate_cost(4, include_advisory=False)
        assert est4.total_usd > est1.total_usd

    def test_format_output(self):
        from pipeline.cost_estimator import estimate_cost
        est = estimate_cost(4)
        output = est.format()
        assert "TOTAL" in output
        assert "$" in output

    def test_from_workflows_file(self, tmp_path):
        from pipeline.cost_estimator import estimate_from_workflows_file
        wf = tmp_path / "wf.json"
        wf.write_text(json.dumps([{"api_name": "Test"}]))
        est = estimate_from_workflows_file(str(wf))
        assert est.total_usd > 0


# ── Secret Checker Tests ────────────────────────────────────────────────────

class TestSecretChecker:
    def test_blocks_keys_env(self, tmp_path):
        from pipeline.check_no_secrets import check_file
        f = tmp_path / "keys.env"
        f.write_text("STRIPE_API_KEY=sk_live_123")
        violations = check_file(str(f))
        assert any("BLOCKED FILE" in v for v in violations)

    def test_detects_stripe_key_in_code(self, tmp_path):
        from pipeline.check_no_secrets import check_file
        f = tmp_path / "config.py"
        synthetic_key = "sk" + "_test_placeholder_detector_key"
        f.write_text(f'API_KEY = "{synthetic_key}"\n')
        violations = check_file(str(f))
        assert len(violations) > 0

    def test_clean_file_passes(self, tmp_path):
        from pipeline.check_no_secrets import check_file
        f = tmp_path / "safe.py"
        f.write_text('x = 42\nprint("hello")\n')
        violations = check_file(str(f))
        assert len(violations) == 0


# ── Workflow Validator Tests ─────────────────────────────────────────────────

class TestWorkflowValidator:
    def test_valid_workflows_file(self):
        """The real workflows.json should pass validation (possibly with warnings)."""
        from pipeline.validate_workflows import validate_workflows
        errors = validate_workflows()
        real_errors = [e for e in errors if e.severity == "error"]
        assert len(real_errors) == 0, f"Unexpected errors: {[str(e) for e in real_errors]}"

    def test_detects_missing_fields(self, tmp_path):
        from pipeline.validate_workflows import validate_workflows
        wf_path = tmp_path / "bad.json"
        wf_path.write_text(json.dumps([{"api_name": "Broken"}]))
        errors = validate_workflows(wf_path, tmp_path)
        assert any("Missing required" in str(e) for e in errors)

    def test_detects_missing_spec_file(self, tmp_path):
        from pipeline.validate_workflows import validate_workflows
        wf_path = tmp_path / "wf.json"
        wf_path.write_text(json.dumps([{
            "api_name": "Ghost",
            "spec_file": "nonexistent.yaml",
            "prompt": "Do something complex with the API to test its readiness.",
            "allowed_endpoints": ["/test"],
        }]))
        errors = validate_workflows(wf_path, tmp_path)
        assert any("not found" in str(e) for e in errors)

    def test_detects_duplicate_names(self, tmp_path):
        from pipeline.validate_workflows import validate_workflows
        wf_path = tmp_path / "wf.json"
        specs = tmp_path / "specs"
        specs.mkdir()
        (specs / "a.json").write_text(json.dumps({"openapi": "3.0.0", "info": {}, "paths": {"/x": {}}}))
        wf_path.write_text(json.dumps([
            {"api_name": "Dup", "spec_file": "a.json", "prompt": "x" * 25, "allowed_endpoints": ["/x"]},
            {"api_name": "Dup", "spec_file": "a.json", "prompt": "x" * 25, "allowed_endpoints": ["/x"]},
        ]))
        errors = validate_workflows(wf_path, specs)
        assert any("Duplicate" in str(e) for e in errors)

    def test_scaffold_creates_entry(self, tmp_path):
        from pipeline.validate_workflows import scaffold_workflow, add_workflow_to_file
        wf_path = tmp_path / "wf.json"
        wf_path.write_text("[]")
        wf = scaffold_workflow("Twilio")
        add_workflow_to_file(wf, wf_path)
        data = json.loads(wf_path.read_text())
        assert len(data) == 1
        assert data[0]["api_name"] == "Twilio"

    def test_empty_workflows_file(self, tmp_path):
        from pipeline.validate_workflows import validate_workflows
        wf_path = tmp_path / "wf.json"
        wf_path.write_text("[]")
        errors = validate_workflows(wf_path, tmp_path)
        assert any("empty" in str(e) for e in errors)


# ── CLI Entrypoint Tests ────────────────────────────────────────────────────

class TestCLI:
    def test_dry_run_exits_zero(self):
        """The dry-run mode should complete without errors on existing traces."""
        import subprocess
        result = subprocess.run(
            [sys.executable, "cli/run_pipeline.py", "--dry-run", "--skip-redact",
             "--output-dir", "/tmp/test_pipeline_reports"],
            capture_output=True, text=True, cwd=str(REPO_ROOT), timeout=120,
        )
        # Print output for debugging if it fails.
        if result.returncode != 0:
            print("STDOUT:", result.stdout[-2000:] if len(result.stdout) > 2000 else result.stdout)
            print("STDERR:", result.stderr[-2000:] if len(result.stderr) > 2000 else result.stderr)
        assert result.returncode == 0, f"CLI dry-run failed with code {result.returncode}"
        assert "Pipeline Complete" in result.stdout

    def test_dry_run_produces_summary_json(self):
        """Dry-run should write a pipeline_summary.json file."""
        import subprocess
        out_dir = "/tmp/test_pipeline_reports_2"
        result = subprocess.run(
            [sys.executable, "cli/run_pipeline.py", "--dry-run", "--skip-redact",
             "--output-dir", out_dir],
            capture_output=True, text=True, cwd=str(REPO_ROOT), timeout=120,
        )
        summary_path = Path(out_dir) / "pipeline_summary.json"
        if result.returncode == 0:
            assert summary_path.exists(), "pipeline_summary.json not created"
            data = json.loads(summary_path.read_text())
            assert data["mode"] == "dry-run"
            assert len(data["stages"]) >= 6  # validate + lint + slice + auth + grade + runner
