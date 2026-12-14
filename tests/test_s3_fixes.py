"""Regression tests for safety-auditor findings S3-g (overflowing bounds) and S3-c (fallback cost accounting)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import config, llm_client
from app.agent import AgentOrchestrator
from app.llm_client import OpenAILLMClient, _estimate_cost
from app.main import app
from app.trace import read_trace_file

client = TestClient(app)

OVERFLOW_OBJ = b"v 1e308 1e308 1e308\nv -1e308 0 0\nv 0 1 0\nf 1 2 3\n"


# ---------------------------------------------------------------------------
# S3-g: finite coordinates whose bounds overflow must stop safely, never HTTP 500
# ---------------------------------------------------------------------------
def test_s3g_overflowing_bounds_run_stops_with_parse_error():
    up = client.post("/api/upload", files={"file": ("overflow.obj", OVERFLOW_OBJ, "text/plain")}).json()
    resp = client.post("/api/runs", json={"file_id": up["file_id"]})
    assert resp.status_code == 200
    run = resp.json()["run"]
    assert run["status"] == "stopped_error"
    assert run["error"]["code"] == "PARSE_ERROR"
    events = read_trace_file(run["run_id"])
    assert events[-1]["event"] == "stopped"
    # Run stays readable afterwards
    assert client.get(f"/api/runs/{run['run_id']}").status_code == 200


def test_s3g_overflowing_bounds_inspect_tool_returns_contract_error():
    up = client.post("/api/upload", files={"file": ("overflow.obj", OVERFLOW_OBJ, "text/plain")}).json()
    resp = client.post("/api/tools/inspect_mesh", json={"file_id": up["file_id"]})
    body = resp.json()
    assert resp.status_code == 400
    assert body["ok"] is False
    assert body["error"]["code"] == "PARSE_ERROR"
    assert body["error"]["retryable"] is False


def test_concurrent_approvals_on_same_run_execute_once():
    """Handlers run in a threadpool: a double-click must not run two repairs for one run (S2)."""
    import threading

    sample = client.post("/api/samples/inverted_dup").json()
    run = client.post("/api/runs", json={"file_id": sample["file_id"]}).json()["run"]
    barrier = threading.Barrier(2)
    results: list[dict] = []

    def approve() -> None:
        barrier.wait()
        results.append(
            client.post(f"/api/runs/{run['run_id']}/approve", json={"operations": ["merge_vertices"]}).json()
        )

    threads = [threading.Thread(target=approve) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ok = [r for r in results if r.get("ok")]
    rejected = [r for r in results if not r.get("ok")]
    assert len(ok) == 1 and len(rejected) == 1
    assert rejected[0]["error"]["code"] == "NOT_APPROVED"
    events = read_trace_file(run["run_id"])
    assert sum(1 for e in events if e["event"] == "tool_call" and e.get("tool") == "repair_mesh") == 1


def test_repair_never_writes_non_finite_coordinates():
    """normalize_scale on a denormal-sized mesh would scale to inf: must fail, not save a corrupt copy."""
    from app.storage import REPAIRED_DIR

    tiny = b"v 0 0 0\nv 5e-324 0 0\nv 0 5e-324 0\nf 1 2 3\n"
    up = client.post("/api/upload", files={"file": ("tiny.obj", tiny, "text/plain")}).json()
    before = set(REPAIRED_DIR.glob("*.obj"))
    apv = client.post("/api/approvals", json={"file_id": up["file_id"], "operations": ["normalize_scale"]}).json()
    resp = client.post(
        "/api/tools/repair_mesh",
        json={"file_id": up["file_id"], "operations": ["normalize_scale"], "approval_id": apv["approval_id"]},
    )
    body = resp.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "OPERATION_FAILED"
    assert body["error"]["retryable"] is False
    assert set(REPAIRED_DIR.glob("*.obj")) == before


# ---------------------------------------------------------------------------
# S3-c: provider failures must keep billed usage and be distinguishable
# ---------------------------------------------------------------------------
class _FakeResponse:
    def __init__(self, status_code: int, payload: dict[str, Any]):
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict[str, Any]:
        return self._payload


def _patch_transport(monkeypatch, response: _FakeResponse) -> None:
    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, *a, **kw):
            return response

    monkeypatch.setattr(llm_client.httpx, "Client", _FakeClient)


BROKEN_TOOL_CALL = {
    "usage": {"prompt_tokens": 200_000, "completion_tokens": 50_000},
    "choices": [
        {
            "message": {
                "content": None,
                "tool_calls": [{"function": {"name": "inspect_mesh", "arguments": "{not json"}}],
            }
        }
    ],
}


def _gemini() -> OpenAILLMClient:
    return OpenAILLMClient("test-key", "gemini-2.5-flash", url="http://mock.invalid", provider="gemini")


def test_s3c_parse_failure_keeps_billed_cost_and_marks_fallback(monkeypatch):
    _patch_transport(monkeypatch, _FakeResponse(200, BROKEN_TOOL_CALL))
    res = _gemini().step(stage="plan", context={"file_id": "orig_0123456789ab"}, tools=llm_client.LLM_TOOLS)
    assert res.provider == "gemini(fallback)"
    assert res.error_code == "LLM_RESPONSE_INVALID"
    assert res.tokens_in == 200_000 and res.tokens_out == 50_000
    assert res.cost_usd == pytest.approx(_estimate_cost("gemini-2.5-flash", 200_000, 50_000))
    # The deterministic policy still drives the step
    assert res.tool_name == "inspect_mesh"


def test_s3c_http_error_fallback_counts_zero_cost(monkeypatch):
    _patch_transport(monkeypatch, _FakeResponse(429, {"error": "rate limited"}))
    res = _gemini().step(stage="plan", context={"file_id": "orig_0123456789ab"}, tools=llm_client.LLM_TOOLS)
    assert res.provider == "gemini(fallback)"
    assert res.error_code == "LLM_CALL_FAILED"
    assert res.cost_usd == 0.0 and res.tokens_in == 0


def test_s3c_billed_fallback_cost_triggers_budget_stop_and_error_trace(monkeypatch):
    _patch_transport(monkeypatch, _FakeResponse(200, BROKEN_TOOL_CALL))
    monkeypatch.setattr(config, "COST_CAP_USD", 0.10)  # one broken call bills ~$0.185
    sample = client.post("/api/samples/inverted_dup").json()
    run = AgentOrchestrator().start_run(file_id=sample["file_id"], filename="s3c.obj", llm_client=_gemini())
    assert run.status == "stopped_budget"
    assert run.iteration == 1
    assert run.cost_usd_total == pytest.approx(_estimate_cost("gemini-2.5-flash", 200_000, 50_000))
    assert run.llm_provider == "gemini(fallback)"
    llm_events = [e for e in read_trace_file(run.run_id) if e["event"] == "llm_call"]
    assert llm_events[0]["status"] == "error"
    assert llm_events[0]["error_code"] == "LLM_RESPONSE_INVALID"
    json.dumps(run.to_public_dict(), allow_nan=False)
