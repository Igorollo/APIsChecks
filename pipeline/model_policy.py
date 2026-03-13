#!/usr/bin/env python3
"""
model_policy.py — LLM Model Selection Policy & Prompt Templates

Defines when to use Flash vs Pro, escalation triggers, and reusable
prompt templates for each pipeline stage.
"""

from dataclasses import dataclass, field

# ── Pricing (per 1M tokens, approximate as of 2025-Q4) ──────────────────────

PRICING = {
    "flash": {"input": 0.075, "output": 0.30},   # Gemini 2.0 Flash
    "pro":   {"input": 1.25,  "output": 5.00},    # Gemini 2.0 Pro
}

# ── Prompt Templates ─────────────────────────────────────────────────────────

FLASH_REMEDIATION_PROMPT = """\
You are an API quality analyst. Below are OpenAPI lint findings (Spectral output).
For each finding, write ONE concise remediation bullet (max 30 words).
Group by rule name. Output as a markdown list.

Lint findings:
{lint_json}
"""

FLASH_SUMMARY_PROMPT = """\
You are an API readiness analyst. Summarize the following agentic audit trace
results in 3-5 bullet points for a technical product manager.
Focus on: pass/fail patterns, common failure modes, and top recommendations.

Trace summary:
{trace_summary}
"""

PRO_COMPLEX_PROMPT = """\
You are an expert API integration architect. The LLM agent failed to complete
the following multi-step workflow after multiple attempts:

Workflow: {workflow_prompt}
API: {api_name}
Failure trace (last 5 steps): {recent_steps}

Analyze the root cause and produce:
1. A corrected tool-call sequence (JSON)
2. Explanation of why the agent failed
3. Recommended spec improvements
"""

PRO_ADVISORY_PROMPT = """\
You are a senior API consultant. Given the following Agentic Readiness scores
and violation summaries for a client's API portfolio, write a professional
1-paragraph advisory suitable for inclusion in a paid pilot report.

Scores: {scores}
Violations: {violations}
"""


# ── Escalation Policy ───────────────────────────────────────────────────────

@dataclass
class EscalationContext:
    """Tracks state for deciding whether to escalate from Flash to Pro."""
    sequential_errors: int = 0
    hallucination_loops: int = 0
    total_tokens_this_sim: int = 0
    pro_calls_used: int = 0


@dataclass
class ModelPolicy:
    """
    Model selection policy.

    Defaults to Flash. Escalates to Pro when any of the thresholds
    are breached. Caps total Pro calls per audit.
    """
    default_model: str = "gemini-2.0-flash"
    escalation_model: str = "gemini-2.0-pro"
    max_pro_calls: int = 3

    # Escalation thresholds
    error_threshold: int = 3           # >3 sequential 4xx/5xx
    hallucination_threshold: int = 1   # any hallucination loop detected
    token_threshold: int = 5000        # single sim > 5k tokens

    def should_escalate(self, ctx: EscalationContext) -> bool:
        """Return True if conditions warrant escalation to Pro."""
        if ctx.pro_calls_used >= self.max_pro_calls:
            return False  # cap reached
        if ctx.sequential_errors > self.error_threshold:
            return True
        if ctx.hallucination_loops >= self.hallucination_threshold:
            return True
        if ctx.total_tokens_this_sim > self.token_threshold:
            return True
        return False

    def select_model(self, ctx: EscalationContext) -> str:
        """Return the model name to use for the next call."""
        if self.should_escalate(ctx):
            return self.escalation_model
        return self.default_model
