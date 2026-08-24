#!/usr/bin/env python3
"""
cost_estimator.py — Audit Cost Estimation

Estimates the LLM token cost for an Agentic Readiness audit based on
workflow count, estimated tokens per stage, and model pricing.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path

from pipeline.model_policy import PRICING


# Average token estimates per workflow per stage (empirical).
TOKENS_PER_WORKFLOW = {
    "lint_remediation":   800,   # Flash — summarise lint findings
    "simulation":         3000,  # Flash — avg tool-calling loop
    "grading_summary":    500,   # Flash — remediation text
    "advisory":           1000,  # Pro — final advisory (once per audit)
}


@dataclass
class CostBreakdown:
    stage: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float


@dataclass
class CostEstimate:
    total_usd: float
    breakdowns: list[CostBreakdown] = field(default_factory=list)

    def format(self) -> str:
        lines = ["╔══════════════════════════════════════════════╗",
                 "║           ESTIMATED AUDIT COST               ║",
                 "╠══════════════════════════════════════════════╣"]
        for b in self.breakdowns:
            lines.append(f"║  {b.stage:<22} {b.model:<10} ${b.cost_usd:.4f}  ║")
        lines.append("╠══════════════════════════════════════════════╣")
        lines.append(f"║  TOTAL: ${self.total_usd:.4f}                         ║")
        lines.append("╚══════════════════════════════════════════════╝")
        return "\n".join(lines)


def estimate_cost(num_workflows: int, include_advisory: bool = True) -> CostEstimate:
    """
    Estimate cost for an audit with `num_workflows` workflows.
    Assumes ~60% input / 40% output token split.
    """
    breakdowns = []
    total = 0.0

    for stage, avg_tokens in TOKENS_PER_WORKFLOW.items():
        model = "pro" if stage == "advisory" else "flash"
        count = 1 if stage == "advisory" else num_workflows

        if stage == "advisory" and not include_advisory:
            continue

        input_tok = int(avg_tokens * 0.6) * count
        output_tok = int(avg_tokens * 0.4) * count
        cost = (input_tok / 1_000_000 * PRICING[model]["input"] +
                output_tok / 1_000_000 * PRICING[model]["output"])
        breakdowns.append(CostBreakdown(stage, model, input_tok, output_tok, cost))
        total += cost

    return CostEstimate(total_usd=total, breakdowns=breakdowns)


def estimate_from_workflows_dir(dir_path: str = "workflows/registry",
                                  include_advisory: bool = True) -> CostEstimate:
    """Load workflows from registry and return a cost estimate."""
    workflows = []
    registry = Path(dir_path)
    if registry.exists():
        for wf_file in registry.glob("*_workflows.json"):
            with open(wf_file) as f:
                workflows.extend(json.load(f))
    return estimate_cost(len(workflows), include_advisory)


def estimate_from_workflows_file(file_path: str,
                                 include_advisory: bool = True) -> CostEstimate:
    """Load one workflow JSON array and return a cost estimate."""
    path = Path(file_path)
    with path.open(encoding="utf-8") as handle:
        workflows = json.load(handle)
    if not isinstance(workflows, list):
        raise ValueError(f"{path} must contain a JSON array")
    return estimate_cost(len(workflows), include_advisory)


if __name__ == "__main__":
    est = estimate_from_workflows_dir()
    print(est.format())
