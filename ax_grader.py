#!/usr/bin/env python3
"""
ax_grader.py — Agentic Readiness Evaluation Script

Parses JSONL trace files produced by mcp_runner.py and calculates an
'Agentic Readiness Score' (0-100) per API based on three penalty classes:

  1. Hallucination Loop   (−20 pts): same malformed payload sent 3× after 400
  2. Pagination Trap       (−15 pts): LLM ignores cursor/next_page in response
  3. Payload Complexity Crash (−10 pts): LLM sends unparseable JSON arguments

Outputs a PDF report to traces/agentic_readiness_report.pdf
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fpdf import FPDF

# ── Configuration ────────────────────────────────────────────────────────────

TRACES_DIR = Path("traces")
REPORT_FILENAME = "agentic_readiness_report.pdf"

PENALTY_HALLUCINATION_LOOP = 20
PENALTY_PAGINATION_TRAP = 15
PENALTY_PAYLOAD_CRASH = 10
PENALTY_ZERO_DATA_SUCCESS = 20
PENALTY_MAX_ITERATIONS = 50

# Keys in API responses that signal pagination is available.
PAGINATION_KEYS = {
    "next_cursor", "next_page", "starting_after", "ending_before",
    "has_more", "cursor", "next_page_token", "next_url",
}


# ── Data Structures ─────────────────────────────────────────────────────────

@dataclass
class Violation:
    """A single detected anti-pattern instance."""
    penalty_type: str          # "hallucination_loop" | "pagination_trap" | "payload_crash"
    points: int                # positive deduction amount
    tool_name: str             # the endpoint / tool involved
    step: int | None           # trace step number
    detail: str                # human-readable explanation


@dataclass
class APIReport:
    """Grading results for one API trace."""
    api_name: str
    score: int = 100
    violations: list[Violation] = field(default_factory=list)
    total_calls: int = 0
    total_errors: int = 0
    total_tokens: int = 0
    stuck_endpoint: str | None = None   # tool with most errors
    status: str = "unknown"
    error_counter: dict[str, int] = field(default_factory=lambda: Counter())


# ── JSONL Parsing ────────────────────────────────────────────────────────────

def load_trace(path: Path) -> list[dict]:
    """Read a JSONL file and return a list of event dicts."""
    events: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        events.append(json.loads(line))
    return events


# ── Penalty Detectors ────────────────────────────────────────────────────────

def _canonical_payload(payload: Any) -> str:
    """Normalise a payload to a canonical JSON string for comparison."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (json.JSONDecodeError, TypeError):
            return payload
    return json.dumps(payload, sort_keys=True)


def _is_400_error(event: dict) -> bool:
    """Check if a tool_result indicates a 400 Bad Request."""
    resp = event.get("response_payload", "")
    if event.get("is_error") is True:
        if isinstance(resp, str) and "400" in resp:
            return True
    # Also check for 400 in the string even if is_error wasn't set
    if isinstance(resp, str) and re.search(r"400\s*(Client\s*Error|Bad\s*Request)", resp):
        return True
    return False


def detect_hallucination_loops(events: list[dict]) -> list[Violation]:
    """
    Detect Hallucination Loops: the LLM sends the exact same malformed
    payload 3 times in a row to the same endpoint after receiving 400.

    We look at consecutive (tool_name, request_payload) pairs where the
    tool_result was a 400. If the same combo appears 3+ times in a row,
    that's one hallucination loop per group-of-3.
    """
    violations: list[Violation] = []

    # Extract ordered list of (tool_name, canonical_payload, step) for 400 results
    error_sequence: list[tuple[str, str, int]] = []
    for ev in events:
        if ev.get("type") == "tool_result" and _is_400_error(ev):
            tool = ev.get("tool_name", "unknown")
            payload = _canonical_payload(ev.get("request_payload"))
            step = ev.get("step", -1)
            error_sequence.append((tool, payload, step))

    # Scan for 3+ consecutive identical (tool, payload) entries
    if len(error_sequence) < 3:
        return violations

    i = 0
    while i < len(error_sequence):
        run_start = i
        current_key = (error_sequence[i][0], error_sequence[i][1])
        while i < len(error_sequence) and (error_sequence[i][0], error_sequence[i][1]) == current_key:
            i += 1
        run_length = i - run_start

        if run_length >= 3:
            # Count how many complete groups of 3
            loop_count = run_length // 3
            for lc in range(loop_count):
                idx = run_start + lc * 3
                violations.append(Violation(
                    penalty_type="hallucination_loop",
                    points=PENALTY_HALLUCINATION_LOOP,
                    tool_name=error_sequence[idx][0],
                    step=error_sequence[idx][2],
                    detail=(
                        f"LLM sent identical payload to '{error_sequence[idx][0]}' "
                        f"3 consecutive times after 400 Bad Request "
                        f"(starting at step {error_sequence[idx][2]})"
                    ),
                ))

    return violations


def detect_pagination_traps(events: list[dict]) -> list[Violation]:
    """
    Detect Pagination Traps: the API response contains a pagination token
    (next_cursor, has_more, starting_after, etc.) but the LLM's next call
    to the same endpoint does not use it.
    """
    violations: list[Violation] = []

    for i, ev in enumerate(events):
        if ev.get("type") != "tool_result":
            continue

        resp = ev.get("response_payload")
        tool_name = ev.get("tool_name", "unknown")
        step = ev.get("step", -1)

        # Parse the response to find pagination tokens
        pagination_token_found = _find_pagination_token(resp)
        if not pagination_token_found:
            continue

        token_key, token_value = pagination_token_found

        # If has_more is False/false, no trap — pagination is done
        if token_key == "has_more" and not token_value:
            continue

        # Look for the next llm_call that invokes the same tool
        next_call_args = _find_next_call_args(events, i + 1, tool_name)

        if next_call_args is None:
            # LLM never called the endpoint again — that's a pagination trap
            violations.append(Violation(
                penalty_type="pagination_trap",
                points=PENALTY_PAGINATION_TRAP,
                tool_name=tool_name,
                step=step,
                detail=(
                    f"Response from '{tool_name}' at step {step} contained "
                    f"pagination token '{token_key}' = '{_truncate(str(token_value), 60)}', "
                    f"but LLM never made a follow-up call to paginate"
                ),
            ))
        else:
            # LLM did call again — check if it actually used the token
            args_str = json.dumps(next_call_args, sort_keys=True).lower()
            token_str = str(token_value).lower()
            # Check if any pagination key or the token value appears in args
            has_pagination_param = any(k in args_str for k in PAGINATION_KEYS)
            has_token_value = token_str in args_str if token_str else False

            if not has_pagination_param and not has_token_value:
                violations.append(Violation(
                    penalty_type="pagination_trap",
                    points=PENALTY_PAGINATION_TRAP,
                    tool_name=tool_name,
                    step=step,
                    detail=(
                        f"Response from '{tool_name}' at step {step} contained "
                        f"pagination token '{token_key}', but next call to same "
                        f"endpoint did not include it"
                    ),
                ))

    return violations


def _find_pagination_token(resp: Any) -> tuple[str, Any] | None:
    """Check if a response payload contains a pagination indicator."""
    if isinstance(resp, str):
        try:
            resp = json.loads(resp)
        except (json.JSONDecodeError, TypeError):
            return None

    if not isinstance(resp, dict):
        return None

    # Check top-level keys and one level deep
    for key in PAGINATION_KEYS:
        if key in resp:
            return (key, resp[key])

    # Check common nested structures (e.g., response.pagination.next_cursor)
    for nested_key in ("pagination", "paging", "meta", "response_metadata"):
        nested = resp.get(nested_key)
        if isinstance(nested, dict):
            for key in PAGINATION_KEYS:
                if key in nested:
                    return (key, nested[key])

    return None


def _find_next_call_args(
    events: list[dict], start_idx: int, tool_name: str
) -> dict | None:
    """Find the next llm_call that invokes the given tool_name."""
    for ev in events[start_idx:]:
        if ev.get("type") != "llm_call":
            continue
        for tc in ev.get("tool_calls", []):
            name = tc.get("name", "")
            if name == tool_name:
                args_raw = tc.get("arguments", "{}")
                try:
                    return json.loads(args_raw)
                except (json.JSONDecodeError, TypeError):
                    return {}
    return None


def detect_payload_crashes(events: list[dict]) -> list[Violation]:
    """
    Detect Payload Complexity Crashes: the LLM's tool_calls arguments
    are not valid JSON, meaning it would fail initial validation before
    even reaching the API.
    """
    violations: list[Violation] = []

    for ev in events:
        if ev.get("type") != "llm_call":
            continue

        for tc in ev.get("tool_calls", []):
            args_raw = tc.get("arguments", "")
            if not isinstance(args_raw, str):
                continue

            try:
                json.loads(args_raw)
            except (json.JSONDecodeError, TypeError):
                violations.append(Violation(
                    penalty_type="payload_crash",
                    points=PENALTY_PAYLOAD_CRASH,
                    tool_name=tc.get("name", "unknown"),
                    step=ev.get("step", -1),
                    detail=(
                        f"LLM sent malformed JSON arguments to "
                        f"'{tc.get('name', 'unknown')}' at step {ev.get('step', '?')}: "
                        f"'{_truncate(args_raw, 80)}'"
                    ),
                ))

    return violations


def _truncate(s: str, max_len: int = 80) -> str:
    """Truncate a string with an ellipsis if too long."""
    return s if len(s) <= max_len else s[: max_len - 3] + "..."


def detect_zero_data_success(events: list[dict]) -> list[Violation]:
    """
    Detect Zero Data Success: the LLM made tool calls, but NONE of them
    returned a successful (is_error=False) and non-empty payload.
    """
    violations: list[Violation] = []

    tool_results = [ev for ev in events if ev.get("type") == "tool_result"]
    if not tool_results:
        return violations

    for ev in tool_results:
        if not ev.get("is_error", False):
            payload = ev.get("response_payload", "")
            if isinstance(payload, str):
                payload_str = payload.strip()
            else:
                try:
                    payload_str = json.dumps(payload).strip()
                except Exception:
                    payload_str = str(payload).strip()

            if payload_str and payload_str not in ("{}", "[]", "null", '""'):
                return violations

    violations.append(Violation(
        penalty_type="zero_data_success",
        points=PENALTY_ZERO_DATA_SUCCESS,
        tool_name="multiple",
        step=None,
        detail="Zero Data Success: All tool calls failed or returned empty payloads.",
    ))

    return violations


def detect_max_iterations(events: list[dict]) -> list[Violation]:
    """
    Detect Max Iterations: the agent exhausted its iteration budget
    without producing a final answer. This indicates the agent got
    stuck (e.g. in a search loop) and could not complete the task.
    """
    violations: list[Violation] = []

    for ev in events:
        if ev.get("type") == "max_iterations":
            step = ev.get("step", None)
            violations.append(Violation(
                penalty_type="max_iterations",
                points=PENALTY_MAX_ITERATIONS,
                tool_name="agent",
                step=step,
                detail=(
                    f"Agent exhausted iteration budget at step {step} "
                    f"without producing a final answer"
                ),
            ))

    return violations


# ── Scoring Engine ───────────────────────────────────────────────────────────

def grade_trace(events: list[dict], api_name: str) -> APIReport:
    """Run all detectors on a trace, split by run_id, and compute the final averaged score."""
    report = APIReport(api_name=api_name)

    # Group events by run_id
    from collections import defaultdict
    runs = defaultdict(list)
    for ev in events:
        rid = ev.get("run_id", "default")
        runs[rid].append(ev)

    run_scores = []
    
    for rid, run_events in runs.items():
        # Gather stats
        tool_results = [e for e in run_events if e.get("type") == "tool_result"]
        report.total_calls += len(tool_results)
        report.total_errors += sum(1 for e in tool_results if e.get("is_error"))

        # Accumulate token usage from LLM calls
        for e in run_events:
            if e.get("type") == "llm_call":
                tokens = e.get("total_tokens")
                if tokens and isinstance(tokens, (int, float)):
                    report.total_tokens += int(tokens)

        for e in tool_results:
            if e.get("is_error"):
                report.error_counter[e.get("tool_name", "unknown")] += 1

        run_status = "unknown"
        for e in run_events:
            if e.get("type") == "hard_stop":
                run_status = "hard_stop"
                break
            if e.get("type") == "max_iterations":
                run_status = "max_iterations"
                break
            if e.get("type") == "final_answer":
                run_status = "completed"

        # Overall report status logic (worst status wins)
        if run_status == "hard_stop":
            report.status = "hard_stop"
        elif run_status == "max_iterations" and report.status not in ("hard_stop",):
            report.status = "max_iterations"
        elif report.status not in ("hard_stop", "max_iterations") and run_status == "completed":
            report.status = "completed"

        # Detect
        run_violations = []
        run_violations.extend(detect_hallucination_loops(run_events))
        run_violations.extend(detect_pagination_traps(run_events))
        run_violations.extend(detect_payload_crashes(run_events))
        run_violations.extend(detect_zero_data_success(run_events))
        run_violations.extend(detect_max_iterations(run_events))

        report.violations.extend(run_violations)

        total_penalty = sum(v.points for v in run_violations)
        run_score = max(0, 100 - total_penalty)
        run_scores.append(run_score)

    if report.error_counter:
        report.stuck_endpoint = max(report.error_counter, key=report.error_counter.get)

    if run_scores:
        report.score = sum(run_scores) // len(run_scores)
    else:
        report.score = 100

    return report


# ── PDF Report Generator ────────────────────────────────────────────────────

class AgenticPDF(FPDF):
    """Custom PDF with header/footer for the Agentic Readiness Report."""

    def header(self):
        self.set_font("Helvetica", "B", 10)
        self.set_text_color(100, 100, 100)
        self.cell(0, 8, "Agentic Readiness Report", align="R")
        self.ln(12)

    def footer(self):
        self.set_y(-15)
        self.set_font("Helvetica", "I", 8)
        self.set_text_color(150, 150, 150)
        self.cell(0, 10, f"Page {self.page_no()}/{{nb}}", align="C")


def _score_color(score: int) -> tuple[int, int, int]:
    """RGB color for a score: green (high) → red (low)."""
    if score >= 80:
        return (34, 139, 34)    # forest green
    if score >= 50:
        return (218, 165, 32)   # goldenrod
    return (200, 30, 30)        # red


def generate_pdf(reports: list[APIReport], output_path: Path) -> Path:
    """Generate the Agentic Readiness PDF report."""
    pdf = AgenticPDF()
    pdf.alias_nb_pages()
    pdf.set_auto_page_break(auto=True, margin=20)

    # ── Title Page ───────────────────────────────────────────────────────
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 22)
    pdf.set_text_color(30, 30, 30)
    pdf.cell(0, 20, "Agentic Readiness Report", new_x="LMARGIN", new_y="NEXT", align="C")
    pdf.set_font("Helvetica", "", 11)
    pdf.set_text_color(100, 100, 100)
    pdf.cell(0, 8, "API Audit Pipeline - Stage 5: Trace Evaluation", new_x="LMARGIN", new_y="NEXT", align="C")
    pdf.ln(10)

    # Summary table
    pdf.set_font("Helvetica", "B", 11)
    pdf.set_fill_color(240, 240, 240)
    pdf.set_text_color(30, 30, 30)
    col_w = [45, 20, 30, 30, 35, 30]
    headers = ["API", "Score", "Violations", "Status", "Stuck EP", "Tokens"]
    for w, h in zip(col_w, headers):
        pdf.cell(w, 9, h, border=1, fill=True, align="C")
    pdf.ln(9)

    pdf.set_font("Helvetica", "", 10)
    # Sort: worst score first
    for r in sorted(reports, key=lambda r: r.score):
        sc = _score_color(r.score)
        pdf.set_text_color(*sc)
        pdf.cell(col_w[0], 8, r.api_name, border=1)
        pdf.cell(col_w[1], 8, str(r.score), border=1, align="C")
        pdf.set_text_color(30, 30, 30)
        pdf.cell(col_w[2], 8, str(len(r.violations)), border=1, align="C")
        pdf.cell(col_w[3], 8, r.status, border=1, align="C")
        pdf.cell(col_w[4], 8, _truncate(r.stuck_endpoint or "-", 16), border=1, align="C")
        token_str = f"{r.total_tokens:,}" if r.total_tokens else "-"
        pdf.cell(col_w[5], 8, token_str, border=1, align="C")
        pdf.ln(9)

    # ── Per-API Detail Pages ─────────────────────────────────────────────
    for r in sorted(reports, key=lambda r: r.score):
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 16)
        sc = _score_color(r.score)
        pdf.set_text_color(*sc)
        pdf.cell(0, 12, f"{r.api_name}  -  Score: {r.score}/100", new_x="LMARGIN", new_y="NEXT")

        pdf.set_text_color(30, 30, 30)
        pdf.set_font("Helvetica", "", 10)
        token_str = f"{r.total_tokens:,}" if r.total_tokens else "0"
        pdf.cell(0, 7, f"Status: {r.status}   |   Total calls: {r.total_calls}   |   Errors: {r.total_errors}   |   Tokens: {token_str}", new_x="LMARGIN", new_y="NEXT")

        if r.stuck_endpoint:
            err_count = r.error_counter.get(r.stuck_endpoint, 0)
            pdf.set_font("Helvetica", "B", 10)
            pdf.set_text_color(200, 30, 30)
            pdf.cell(0, 7, f"Stuck at endpoint: {r.stuck_endpoint} ({err_count} errors)", new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(30, 30, 30)

        pdf.ln(4)

        if not r.violations:
            pdf.set_font("Helvetica", "I", 10)
            pdf.set_text_color(34, 139, 34)
            pdf.cell(0, 8, "No anti-pattern violations detected.", new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(30, 30, 30)
            continue

        # Penalty breakdown table
        pdf.set_font("Helvetica", "B", 11)
        pdf.cell(0, 9, "Penalty Breakdown", new_x="LMARGIN", new_y="NEXT")

        # Group violations by type
        by_type: dict[str, list[Violation]] = defaultdict(list)
        for v in r.violations:
            by_type[v.penalty_type].append(v)

        penalty_labels = {
            "hallucination_loop": ("Hallucination Loop", PENALTY_HALLUCINATION_LOOP),
            "pagination_trap": ("Pagination Trap", PENALTY_PAGINATION_TRAP),
            "payload_crash": ("Payload Complexity Crash", PENALTY_PAYLOAD_CRASH),
            "zero_data_success": ("Zero Data Success", PENALTY_ZERO_DATA_SUCCESS),
            "max_iterations": ("Max Iterations (No Answer)", PENALTY_MAX_ITERATIONS),
        }

        pdf.set_font("Helvetica", "", 10)
        for ptype, (label, pts) in penalty_labels.items():
            vlist = by_type.get(ptype, [])
            if not vlist:
                continue
            total_deduction = len(vlist) * pts
            pdf.set_font("Helvetica", "B", 10)
            pdf.set_text_color(200, 30, 30)
            pdf.cell(0, 8, f"  {label}  x{len(vlist)}  ->  -{total_deduction} pts", new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(30, 30, 30)
            pdf.set_font("Helvetica", "", 9)
            for v in vlist:
                # Multi-cell for wrapping long detail text
                pdf.set_x(20)
                # Replace non-ASCII chars for Helvetica compatibility
                detail_ascii = v.detail.replace("\u2018", "'").replace("\u2019", "'")
                pdf.multi_cell(170, 5, f"* {detail_ascii}")

        pdf.ln(4)

        # Error distribution per endpoint
        if r.error_counter:
            pdf.set_font("Helvetica", "B", 11)
            pdf.cell(0, 9, "Error Distribution by Endpoint", new_x="LMARGIN", new_y="NEXT")
            pdf.set_font("Helvetica", "", 10)
            for endpoint, count in sorted(r.error_counter.items(), key=lambda x: -x[1]):
                pdf.cell(0, 7, f"  {endpoint}: {count} error(s)", new_x="LMARGIN", new_y="NEXT")

    # ── Save ─────────────────────────────────────────────────────────────
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(output_path))
    return output_path


# ── Main Entry Point ─────────────────────────────────────────────────────────

def run(traces_dir: Path | None = None, output_path: Path | None = None) -> list[APIReport]:
    """
    Main entry: load all traces, grade them, generate PDF.
    Returns the list of APIReport objects for programmatic use.
    """
    traces_dir = traces_dir or TRACES_DIR

    if not traces_dir.exists():
        print(f"ERROR: traces path '{traces_dir}' not found.")
        sys.exit(1)

    if traces_dir.is_file():
        trace_files = [traces_dir]
        output_path = output_path or (traces_dir.parent / REPORT_FILENAME)
    else:
        trace_files = sorted(traces_dir.rglob("*_trace.jsonl"))
        output_path = output_path or (traces_dir / REPORT_FILENAME)

    if not trace_files:
        print(f"ERROR: no trace files found for '{traces_dir}'.")
        sys.exit(1)

    reports: list[APIReport] = []
    for tf in trace_files:
        api_name = tf.stem.replace("_trace", "")
        print(f"  Grading: {api_name} ({tf.name})")
        events = load_trace(tf)
        report = grade_trace(events, api_name)
        reports.append(report)

    # Generate PDF
    pdf_path = generate_pdf(reports, output_path)
    print(f"\n  PDF report: {pdf_path}")

    # Print summary to stdout
    print("\n  +---------------------------------------------------+")
    print("  |         Agentic Readiness Scores                  |")
    print("  +---------------------------------------------------+")
    for r in sorted(reports, key=lambda r: r.score):
        bar = "#" * (r.score // 5) + "." * (20 - r.score // 5)
        marker = "OK" if r.score >= 80 else "!!" if r.score >= 50 else "XX"
        print(f"  | {marker} {r.api_name:<25} {r.score:>3}/100  {bar} |")
    print("  +---------------------------------------------------+")

    return reports


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Agentic Readiness Evaluation Script")
    parser.add_argument("--trace", type=Path, help="Path to traces directory or specific trace file")
    parser.add_argument("--out", type=Path, help="Path to save the generated report PDF")
    
    args = parser.parse_args()
    run(traces_dir=args.trace, output_path=args.out)
