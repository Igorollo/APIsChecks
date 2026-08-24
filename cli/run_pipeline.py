#!/usr/bin/env python3
"""
run_pipeline.py — Unified CLI Entrypoint for Agentic Readiness Pipeline

Orchestrates: validate → lint → slice → auth-check → agent simulation → grading → report

Modes:
    --dry-run   Skip real HTTP calls (auth-check & runner skipped); lint + slice + grade only
    --live      Full pipeline with real API keys

Usage:
    python cli/run_pipeline.py --dry-run
    python cli/run_pipeline.py --live
    python cli/run_pipeline.py --live --fail-on-lint
"""

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

# Ensure repo root is on the path so all modules resolve.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


def banner(text: str):
    width = 60
    print(f"\n{'═' * width}")
    print(f"  {text}")
    print(f"{'═' * width}\n")


def stage_header(num: int, name: str):
    print(f"\n{'─' * 50}")
    print(f"  Stage {num}: {name}")
    print(f"{'─' * 50}")


# ── Stage 0: Workflow Validation ─────────────────────────────────────────────

def run_stage_validate_workflows() -> dict:
    stage_header(0, "Workflow Validation")
    from pipeline.validate_workflows import validate_workflows
    errors = validate_workflows()
    real_errors = [e for e in errors if e.severity == "error"]
    warnings = [e for e in errors if e.severity == "warning"]
    if errors:
        for e in errors:
            print(f"  {e}")
    if real_errors:
        print(f"  ❌ {len(real_errors)} error(s), {len(warnings)} warning(s)")
        return {"stage": "validate_workflows", "status": "failed",
                "errors": len(real_errors), "warnings": len(warnings)}
    if warnings:
        print(f"  ⚠️  {len(warnings)} warning(s), no errors")
    else:
        print("  ✅ workflows.json is valid")
    return {"stage": "validate_workflows", "status": "passed", "warnings": len(warnings)}


# ── Stage 1: Lint ────────────────────────────────────────────────────────────

def run_stage_lint(fail_on_lint: bool = False) -> dict:
    stage_header(1, "Semantic Linting (Spectral)")
    from pipeline.lint_wrapper import run_lint, results_to_json, LintError
    try:
        results = run_lint(
            specs_dir=str(REPO_ROOT / "specs"),
            ruleset=str(REPO_ROOT / ".spectral.yaml"),
            fail_on_error=fail_on_lint,
        )
        summary = {
            "stage": "lint",
            "status": "passed",
            "files": len(results),
            "total_errors": sum(r.errors for r in results),
            "total_warnings": sum(r.warnings for r in results),
            "total_issues": sum(len(r.issues) for r in results),
        }
        print(f"  ✅ Lint passed ({summary['total_issues']} issues, {summary['total_errors']} errors)")
        return summary
    except LintError as e:
        print(f"  ❌ Lint FAILED: {e}")
        return {"stage": "lint", "status": "failed", "error": str(e)}


# ── Stage 2: Slice ───────────────────────────────────────────────────────────

def run_stage_slice(api: str = None, workflow_index: str = None) -> dict:
    stage_header(2, "Schema Slicing")
    import subprocess
    cmd = [sys.executable, "slice_specs.py"]
    if api:
        cmd.extend(["--api", api])
    if workflow_index is not None:
        cmd.extend(["--workflow-index", str(workflow_index)])
    
    try:
        subprocess.run(cmd, check=True)
        # Count produced files
        sliced_dir = REPO_ROOT / "specs" / "sliced"
        count = len(list(sliced_dir.glob("sliced_*"))) if sliced_dir.exists() else 0
        print(f"  ✅ Sliced {count} spec file(s)")
        return {"stage": "slice", "status": "passed", "files_produced": count}
    except subprocess.CalledProcessError as e:
        print(f"  ❌ Slice FAILED: exit code {e.returncode}")
        return {"stage": "slice", "status": "failed", "exit_code": e.returncode}
    except Exception as e:
        print(f"  ❌ Slice FAILED: {e}")
        return {"stage": "slice", "status": "failed", "error": str(e)}


# ── Stage 3: Auth Pre-flight ─────────────────────────────────────────────────

def run_stage_auth(skip: bool = False, api: str = None, workflow_index: str = None) -> dict:
    stage_header(3, "Auth Pre-flight Validation")
    if skip:
        print("  ⏭️  Skipped (dry-run mode)")
        return {"stage": "auth", "status": "skipped"}
    import subprocess
    cmd = [sys.executable, "validate_keys.py"]
    if api:
        cmd.extend(["--api", api])
    if workflow_index is not None:
        cmd.extend(["--workflow-index", str(workflow_index)])
        
    try:
        subprocess.run(cmd, check=True)
        print("  ✅ All keys validated")
        return {"stage": "auth", "status": "passed"}
    except subprocess.CalledProcessError as e:
        print(f"  ❌ Auth validation FAILED (exit {e.returncode})")
        return {"stage": "auth", "status": "failed", "exit_code": e.returncode}
    except Exception as e:
        print(f"  ❌ Auth validation FAILED: {e}")
        return {"stage": "auth", "status": "failed", "error": str(e)}


# ── Stage 4: MCP Simulation ─────────────────────────────────────────────────

def run_stage_runner(skip: bool = False, api: str = None, workflow_index: str = None, sample: int = None) -> dict:
    stage_header(4, "MCP Agent Simulation")
    if skip:
        print("  ⏭️  Skipped (dry-run mode)")
        return {"stage": "runner", "status": "skipped"}
    import subprocess
    cmd = [sys.executable, "mcp_runner.py"]
    if api:
        cmd.extend(["--api", api])
    if workflow_index is not None:
        cmd.extend(["--workflow-index", str(workflow_index)])
    if sample:
        cmd.extend(["--sample", str(sample)])
    try:
        subprocess.run(cmd, check=True)
        print("  ✅ Agent simulation complete")
        return {"stage": "runner", "status": "passed"}
    except subprocess.CalledProcessError as e:
        print(f"  ❌ Runner FAILED: exit code {e.returncode}")
        return {"stage": "runner", "status": "failed", "exit_code": e.returncode}
    except Exception as e:
        print(f"  ❌ Runner FAILED: {e}")
        return {"stage": "runner", "status": "failed", "error": str(e)}


# ── Stage 5: Grading & Reporting ─────────────────────────────────────────────

def run_stage_grade(output_dir: str = "reports", api: str = None, workflow_index: str = None) -> dict:
    stage_header(5, "Grading & Report Generation")
    from ax_grader import run as grader_run
    
    traces_dir = REPO_ROOT / "traces"
    if api and workflow_index is not None:
        if str(workflow_index) == "all":
            traces_dir = traces_dir / api
        else:
            traces_dir = traces_dir / api / f"workflow_{workflow_index}"
        
    out_dir = Path(output_dir)
    if api and workflow_index is not None:
        if str(workflow_index) == "all":
            out_dir = out_dir / api / "all"
        else:
            out_dir = out_dir / api / f"workflow_{workflow_index}"
        
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "agentic_readiness_report.pdf"

    if not traces_dir.exists() or not any(traces_dir.rglob("*.jsonl")):
        print("  ⚠️  No traces found to grade")
        return {"stage": "grade", "status": "no_traces"}

    try:
        reports = grader_run(traces_dir=traces_dir, output_path=report_path)
        if not reports:
            print("  ⚠️  No traces found to grade")
            return {"stage": "grade", "status": "no_traces"}
        scores = {r.api_name: r.score for r in reports}
        avg = sum(scores.values()) / len(scores) if scores else 0
        print(f"  ✅ Graded {len(reports)} API(s), avg score: {avg:.0f}/100")
        print(f"     Scores: {json.dumps(scores)}")
        print(f"     Report: {report_path}")
        return {"stage": "grade", "status": "passed", "scores": scores, "report": str(report_path)}
    except Exception as e:
        print(f"  ❌ Grading FAILED: {e}")
        return {"stage": "grade", "status": "failed", "error": str(e)}


# ── Stage 6: Redaction ───────────────────────────────────────────────────────

def run_stage_redact(api: str = None, workflow_index: str = None) -> dict:
    stage_header(6, "Trace Redaction (PII & Secrets)")
    from pipeline.redact import redact_trace
    traces_dir = REPO_ROOT / "traces"
    if api and workflow_index is not None:
        if str(workflow_index) == "all":
            traces_dir = traces_dir / api
        else:
            traces_dir = traces_dir / api / f"workflow_{workflow_index}"
        
    trace_files = list(traces_dir.rglob("*.jsonl")) if traces_dir.exists() else []
    if not trace_files:
        print("  ⚠️  No trace files to redact")
        return {"stage": "redact", "status": "no_traces"}
    for tf in trace_files:
        redact_trace(tf)
        print(f"  🔒 Redacted: {tf.name}")
        
    print(f"  ✅ Redacted {len(trace_files)} trace file(s)")
    return {"stage": "redact", "status": "passed", "files": len(trace_files)}


# ── Cost Estimate ────────────────────────────────────────────────────────────

def show_cost_estimate():
    from pipeline.cost_estimator import estimate_from_workflows_dir
    try:
        est = estimate_from_workflows_dir(str(REPO_ROOT / "workflows" / "registry"))
        print(est.format())
    except Exception:
        pass  # non-critical


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Agentic Readiness Pipeline — End-to-End Runner",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true",
                       help="Lint + slice + grade existing traces only (no HTTP calls)")
    mode.add_argument("--live", action="store_true",
                       help="Full pipeline with real API keys")

    parser.add_argument("--fail-on-lint", action="store_true",
                         help="Halt pipeline if lint finds error-severity issues")
    parser.add_argument("--output-dir", default="reports",
                         help="Directory for report output (default: reports/)")
    parser.add_argument("--skip-redact", action="store_true",
                         help="Skip PII redaction step")
    parser.add_argument("--estimate-cost", action="store_true",
                         help="Show cost estimate before running")
    parser.add_argument("--api", help="Specific API name to run (e.g. Stripe)")
    parser.add_argument("--workflow-index", type=str, help="The 0-based index of the workflow to run, or 'all'")
    parser.add_argument("--sample", type=int, help="Number of workflows to randomly sample (legacy/deprecated)")

    args = parser.parse_args()
    if args.live and (not args.api or args.workflow_index is None):
        parser.error("--live requires both --api and --workflow-index")
    is_dry_run = args.dry_run

    banner("Agentic Readiness Pipeline" + (" [DRY RUN]" if is_dry_run else " [LIVE]"))

    if args.estimate_cost:
        show_cost_estimate()

    start = time.time()
    results = []

    # Change to repo root for consistent relative paths.
    os.chdir(REPO_ROOT)

    # Stage 0: Validate workflows.json
    r = run_stage_validate_workflows()
    results.append(r)
    if r.get("status") == "failed":
        print("\n⛔ Pipeline halted: invalid workflows.json")
        sys.exit(1)

    # Stage 1: Lint
    r = run_stage_lint(fail_on_lint=args.fail_on_lint)
    results.append(r)
    if r.get("status") == "failed" and args.fail_on_lint:
        print("\n⛔ Pipeline halted due to lint errors.")
        sys.exit(1)

    # Stage 2: Slice
    r = run_stage_slice(api=args.api, workflow_index=args.workflow_index)
    results.append(r)
    if r.get("status") == "failed":
        print("\n⛔ Pipeline halted: slicing failed.")
        sys.exit(1)

    # Stage 3: Auth
    r = run_stage_auth(skip=is_dry_run, api=args.api, workflow_index=args.workflow_index)
    results.append(r)
    if r.get("status") == "failed":
        print("\n⛔ Pipeline halted: auth validation failed.")
        sys.exit(1)

    # Stage 4: Runner
    r = run_stage_runner(skip=is_dry_run, api=args.api, workflow_index=args.workflow_index, sample=args.sample)
    results.append(r)

    # Stage 5: Grade
    r = run_stage_grade(output_dir=args.output_dir, api=args.api, workflow_index=args.workflow_index)
    results.append(r)

    # Stage 6: Redact
    if not args.skip_redact:
        r = run_stage_redact(api=args.api, workflow_index=args.workflow_index)
        results.append(r)

    elapsed = time.time() - start

    # ── Summary ──────────────────────────────────────────────────────────
    banner("Pipeline Complete")
    for r in results:
        status_icon = {"passed": "✅", "failed": "❌", "skipped": "⏭️",
                        "no_traces": "⚠️"}.get(r.get("status", ""), "❓")
        print(f"  {status_icon} {r['stage']}: {r.get('status', 'unknown')}")
    print(f"\n  ⏱  Total time: {elapsed:.1f}s")

    # Write JSON summary.
    summary = {"mode": "dry-run" if is_dry_run else "live",
               "api": args.api,
               "workflow_index": args.workflow_index,
               "elapsed_seconds": round(elapsed, 1),
               "stages": results}
    
    out_dir = Path(args.output_dir)
    if args.api and args.workflow_index is not None:
        if str(args.workflow_index) == "all":
            out_dir = out_dir / args.api / "all"
        else:
            out_dir = out_dir / args.api / f"workflow_{args.workflow_index}"
        
    summary_path = out_dir / "pipeline_summary.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, indent=2) + "\n")
    print(f"  📄 Summary: {summary_path}")

    # Exit code: 0 if no failures.
    failed = any(r.get("status") == "failed" for r in results)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
