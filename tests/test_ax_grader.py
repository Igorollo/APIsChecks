"""
test_ax_grader.py — Unit tests for the Agentic Readiness Grader.

Uses synthetic JSONL traces to validate all three penalty detectors
and the scoring engine.
"""

import json
import tempfile
from pathlib import Path

import pytest

from ax_grader import (
    detect_hallucination_loops,
    detect_max_iterations,
    detect_pagination_traps,
    detect_payload_crashes,
    grade_trace,
    load_trace,
    generate_pdf,
)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _write_trace(events: list[dict], tmp_path: Path, name: str = "Test_trace.jsonl") -> Path:
    """Write a list of event dicts as a JSONL file."""
    path = tmp_path / name
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    return path


def _tool_result(step, tool_name, payload, response, is_error=True):
    return {
        "step": step, "type": "tool_result",
        "tool_name": tool_name, "request_payload": payload,
        "response_payload": response, "is_error": is_error,
    }


def _llm_call(step, tool_calls=None, text=None, finish="tool_calls"):
    ev = {"step": step, "type": "llm_call", "finish_reason": finish}
    if tool_calls:
        ev["tool_calls"] = tool_calls
    if text:
        ev["assistant_text"] = text
    return ev


def _tc(name, arguments):
    """Shorthand for a tool_call dict."""
    return {"name": name, "arguments": json.dumps(arguments) if isinstance(arguments, dict) else arguments}


# ── Test: Hallucination Loop Detection ───────────────────────────────────────

class TestHallucinationLoop:
    def test_detects_three_identical_400s(self):
        """3 identical payloads with 400 errors → 1 hallucination loop."""
        events = [
            _llm_call(1, [_tc("search", {"q": "test"})]),
            _tool_result(1, "search", {"q": "test"}, "400 Client Error: Bad Request for url: https://api.test.com/search"),
            _llm_call(2, [_tc("search", {"q": "test"})]),
            _tool_result(2, "search", {"q": "test"}, "400 Client Error: Bad Request for url: https://api.test.com/search"),
            _llm_call(3, [_tc("search", {"q": "test"})]),
            _tool_result(3, "search", {"q": "test"}, "400 Client Error: Bad Request for url: https://api.test.com/search"),
        ]
        violations = detect_hallucination_loops(events)
        assert len(violations) == 1
        assert violations[0].penalty_type == "hallucination_loop"
        assert violations[0].points == 20

    def test_no_loop_with_two_identical(self):
        """Only 2 identical 400s → no violation."""
        events = [
            _llm_call(1, [_tc("search", {"q": "test"})]),
            _tool_result(1, "search", {"q": "test"}, "400 Client Error: Bad Request"),
            _llm_call(2, [_tc("search", {"q": "test"})]),
            _tool_result(2, "search", {"q": "test"}, "400 Client Error: Bad Request"),
        ]
        violations = detect_hallucination_loops(events)
        assert len(violations) == 0

    def test_no_loop_when_payload_changes(self):
        """3 × 400 but different payloads → no loop."""
        events = [
            _llm_call(1, [_tc("search", {"q": "a"})]),
            _tool_result(1, "search", {"q": "a"}, "400 Client Error: Bad Request"),
            _llm_call(2, [_tc("search", {"q": "b"})]),
            _tool_result(2, "search", {"q": "b"}, "400 Client Error: Bad Request"),
            _llm_call(3, [_tc("search", {"q": "c"})]),
            _tool_result(3, "search", {"q": "c"}, "400 Client Error: Bad Request"),
        ]
        violations = detect_hallucination_loops(events)
        assert len(violations) == 0

    def test_six_identical_400s_counts_as_two_loops(self):
        """6 identical 400s → 2 loops (each group of 3)."""
        events = []
        for i in range(1, 7):
            events.append(_llm_call(i, [_tc("search", {"q": "x"})]))
            events.append(_tool_result(i, "search", {"q": "x"}, "400 Client Error: Bad Request"))
        violations = detect_hallucination_loops(events)
        assert len(violations) == 2
        assert sum(v.points for v in violations) == 40


# ── Test: Pagination Trap Detection ──────────────────────────────────────────

class TestPaginationTrap:
    def test_detects_ignored_cursor(self):
        """Response has next_cursor, LLM doesn't use it → trap."""
        events = [
            _llm_call(1, [_tc("list_items", {"limit": 10})]),
            _tool_result(
                1, "list_items", {"limit": 10},
                json.dumps({"results": [], "next_cursor": "abc123", "has_more": True}),
            ),
            # LLM calls something else entirely
            _llm_call(2, [_tc("get_item", {"id": "1"})]),
        ]
        violations = detect_pagination_traps(events)
        assert len(violations) == 1
        assert violations[0].penalty_type == "pagination_trap"
        assert violations[0].points == 15

    def test_no_trap_when_cursor_used(self):
        """LLM correctly uses start_cursor from response → no trap."""
        events = [
            _llm_call(1, [_tc("list_items", {"limit": 10})]),
            _tool_result(
                1, "list_items", {"limit": 10},
                json.dumps({"results": [], "next_cursor": "abc123", "has_more": True}),
            ),
            _llm_call(2, [_tc("list_items", {"limit": 10, "start_cursor": "abc123"})]),
        ]
        violations = detect_pagination_traps(events)
        assert len(violations) == 0

    def test_no_trap_when_has_more_false(self):
        """has_more=False means pagination is done → no trap."""
        events = [
            _llm_call(1, [_tc("list_items", {})]),
            _tool_result(
                1, "list_items", {},
                json.dumps({"results": [], "has_more": False}),
            ),
        ]
        violations = detect_pagination_traps(events)
        assert len(violations) == 0

    def test_detects_stripe_starting_after_ignored(self):
        """Stripe-style: response has starting_after hint, LLM ignores."""
        events = [
            _llm_call(1, [_tc("get_v1_charges", {"limit": 10})]),
            _tool_result(
                1, "get_v1_charges", {"limit": 10},
                json.dumps({
                    "data": [{"id": "ch_1"}, {"id": "ch_2"}],
                    "has_more": True,
                }),
            ),
            # LLM calls the same endpoint but without starting_after
            _llm_call(2, [_tc("get_v1_charges", {"limit": 10})]),
        ]
        violations = detect_pagination_traps(events)
        assert len(violations) == 1


# ── Test: Payload Complexity Crash Detection ─────────────────────────────────

class TestPayloadCrash:
    def test_detects_malformed_json(self):
        """Unparseable arguments string → crash."""
        events = [
            _llm_call(1, [{"name": "search", "arguments": "{invalid json!!!"}]),
        ]
        violations = detect_payload_crashes(events)
        assert len(violations) == 1
        assert violations[0].penalty_type == "payload_crash"
        assert violations[0].points == 10

    def test_no_crash_for_valid_json(self):
        """Valid JSON arguments → no crash."""
        events = [
            _llm_call(1, [_tc("search", {"q": "test"})]),
        ]
        violations = detect_payload_crashes(events)
        assert len(violations) == 0

    def test_multiple_bad_args_in_one_call(self):
        """Multiple tool calls with bad JSON in one llm_call."""
        events = [
            _llm_call(1, [
                {"name": "a", "arguments": "{bad1"},
                {"name": "b", "arguments": "not json at all"},
            ]),
        ]
        violations = detect_payload_crashes(events)
        assert len(violations) == 2


# ── Test: Full Scoring Engine ────────────────────────────────────────────────

class TestScoring:
    def test_clean_trace_scores_100(self):
        """A trace with no violations should score 100."""
        events = [
            {"step": 0, "type": "tools_discovered", "api_name": "CleanAPI", "tools": ["search"]},
            _llm_call(1, [_tc("search", {"q": "test"})]),
            _tool_result(1, "search", {"q": "test"}, '{"results": []}', is_error=False),
            _llm_call(2, text="Done.", finish="stop"),
            {"step": 2, "type": "final_answer", "api_name": "CleanAPI", "answer": "Done."},
        ]
        report = grade_trace(events, "CleanAPI")
        assert report.score == 100
        assert len(report.violations) == 0
        assert report.status == "completed"

    def test_hallucination_loop_deducts_20(self):
        """One hallucination loop → score 60 (hallucination −20 + zero_data −20)."""
        events = [
            {"step": 0, "type": "tools_discovered", "api_name": "Test", "tools": ["search"]},
        ]
        for i in range(1, 4):
            events.append(_llm_call(i, [_tc("search", {"q": "same"})]))
            events.append(_tool_result(i, "search", {"q": "same"}, "400 Client Error: Bad Request"))
        events.append({"step": 4, "type": "hard_stop", "api_name": "Test"})
        report = grade_trace(events, "Test")
        assert report.score == 60  # 100 - 20 (halluc) - 20 (zero_data)
        assert report.status == "hard_stop"

    def test_combined_penalties_stack(self):
        """Hallucination (−20) + crash (−10) + zero_data (−20) → score 50."""
        events = [
            {"step": 0, "type": "tools_discovered", "api_name": "Test", "tools": ["search"]},
            # Payload crash
            _llm_call(1, [{"name": "search", "arguments": "bad json{{{"}]),
            _tool_result(1, "search", {}, "400 Client Error: Bad Request"),
            # Hallucination loop: 3 identical 400s
            _llm_call(2, [_tc("search", {"q": "x"})]),
            _tool_result(2, "search", {"q": "x"}, "400 Client Error: Bad Request"),
            _llm_call(3, [_tc("search", {"q": "x"})]),
            _tool_result(3, "search", {"q": "x"}, "400 Client Error: Bad Request"),
            _llm_call(4, [_tc("search", {"q": "x"})]),
            _tool_result(4, "search", {"q": "x"}, "400 Client Error: Bad Request"),
        ]
        report = grade_trace(events, "Test")
        assert report.score == 50   # 100 - 20 - 10 - 20

    def test_score_clamps_to_zero(self):
        """Enough penalties to go below 0 → clamped at 0."""
        events = [
            {"step": 0, "type": "tools_discovered", "api_name": "Test", "tools": ["search"]},
        ]
        # 6 identical → 2 loops (−40) + add 7 payload crashes (−70) = −110 total → clamped to 0
        for i in range(1, 7):
            events.append(_llm_call(i, [_tc("search", {"q": "x"})]))
            events.append(_tool_result(i, "search", {"q": "x"}, "400 Client Error: Bad Request"))
        for i in range(7, 14):
            events.append(_llm_call(i, [{"name": "search", "arguments": "{bad"}]))
        report = grade_trace(events, "Test")
        assert report.score == 0


# ── Test: PDF Generation ────────────────────────────────────────────────────

class TestPDF:
    def test_pdf_is_created(self, tmp_path):
        """Verify PDF file is written with non-zero size."""
        events = [
            {"step": 0, "type": "tools_discovered", "api_name": "Test", "tools": ["s"]},
            _llm_call(1, [_tc("s", {})]),
            _tool_result(1, "s", {}, '{"ok": true}', is_error=False),
            {"step": 1, "type": "final_answer", "api_name": "Test", "answer": "Done"},
        ]
        report = grade_trace(events, "TestAPI")
        pdf_path = tmp_path / "report.pdf"
        generate_pdf([report], pdf_path)
        assert pdf_path.exists()
        assert pdf_path.stat().st_size > 500  # non-trivial PDF


# ── Test: Load Trace ─────────────────────────────────────────────────────────

class TestLoadTrace:
    def test_loads_jsonl(self, tmp_path):
        events = [{"type": "a", "step": 0}, {"type": "b", "step": 1}]
        path = _write_trace(events, tmp_path)
        loaded = load_trace(path)
        assert len(loaded) == 2
        assert loaded[0]["type"] == "a"


# ── Test: Max Iterations Detection ───────────────────────────────────────────

class TestMaxIterations:
    def test_detects_max_iterations(self):
        """A trace with max_iterations event → 1 violation."""
        events = [
            {"step": 30, "type": "max_iterations", "api_name": "TestAPI"},
        ]
        violations = detect_max_iterations(events)
        assert len(violations) == 1
        assert violations[0].penalty_type == "max_iterations"
        assert violations[0].points == 50
        assert violations[0].step == 30

    def test_no_violation_without_max_iterations(self):
        """A normal trace with final_answer → no max_iterations violation."""
        events = [
            _llm_call(1, [_tc("search", {"q": "test"})]),
            _tool_result(1, "search", {"q": "test"}, '{"results": []}', is_error=False),
            {"step": 2, "type": "final_answer", "api_name": "TestAPI", "answer": "Done."},
        ]
        violations = detect_max_iterations(events)
        assert len(violations) == 0

    def test_max_iterations_score_deducts_50(self):
        """Scoring: a run hitting max_iterations should get ≤ 50."""
        events = [
            {"step": 0, "type": "tools_discovered", "api_name": "Test", "tools": ["search"]},
            _llm_call(1, [_tc("search", {"q": "test"})]),
            _tool_result(1, "search", {"q": "test"}, '{"results": []}', is_error=False),
            {"step": 30, "type": "max_iterations", "api_name": "Test"},
        ]
        report = grade_trace(events, "Test")
        assert report.score == 50
        assert report.status == "max_iterations"
        assert any(v.penalty_type == "max_iterations" for v in report.violations)

    def test_max_iterations_plus_other_penalties(self):
        """max_iterations (−50) + payload crash (−10) → score 40."""
        events = [
            {"step": 0, "type": "tools_discovered", "api_name": "Test", "tools": ["s"]},
            _llm_call(1, [{"name": "s", "arguments": "{bad json"}]),
            _tool_result(1, "s", {}, '{"ok": true}', is_error=False),
            {"step": 30, "type": "max_iterations", "api_name": "Test"},
        ]
        report = grade_trace(events, "Test")
        assert report.score == 40   # 100 - 50 - 10


# ── Test: Token Tracking ────────────────────────────────────────────────────

class TestTokenTracking:
    def test_tokens_accumulated(self):
        """Token usage from llm_call events should be summed in report."""
        events = [
            {"step": 0, "type": "tools_discovered", "api_name": "Test", "tools": ["s"]},
            {"step": 1, "type": "llm_call", "api_name": "Test", "model": "test",
             "finish_reason": "tool_calls", "total_tokens": 500,
             "tool_calls": [{"name": "s", "arguments": "{}"}]},
            _tool_result(1, "s", {}, '{"ok": true}', is_error=False),
            {"step": 2, "type": "llm_call", "api_name": "Test", "model": "test",
             "finish_reason": "stop", "total_tokens": 800,
             "assistant_text": "Done."},
            {"step": 2, "type": "final_answer", "api_name": "Test", "answer": "Done."},
        ]
        report = grade_trace(events, "Test")
        assert report.total_tokens == 1300
        assert report.score == 100

