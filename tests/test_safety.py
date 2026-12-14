"""Safety rule audit tests (S1 Original Preservation, S2 HITL Approval, S3 Loop/Cost Caps)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import config
from app.agent import AgentOrchestrator
from app.llm_client import BaseLLMClient, LLMCallResult
from app.main import app
from app.mesh_tools import repair_mesh
from app.samples import generate_broken_text_bytes, generate_large_hole_bytes
from app.storage import ORIGINALS_DIR, compute_file_sha256, file_store

client = TestClient(app)
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


# ---------------------------------------------------------------------------
# S1: Original Preservation
# ---------------------------------------------------------------------------
def test_s1_original_preserved_sha256_and_mtime_unchanged():
    """S1-a~d: Uploading, approving all ops, and repairing leaves original sha256 & mtime intact."""
    r1 = client.post("/api/samples/inverted_dup").json()
    orig_id = r1["file_id"]
    orig_path = file_store.resolve_path(orig_id)
    assert orig_path is not None
    assert orig_path.parent.resolve() == ORIGINALS_DIR.resolve()

    sha_initial = compute_file_sha256(orig_path)
    mtime_initial = orig_path.stat().st_mtime_ns
    orig_count_before = len(list(ORIGINALS_DIR.glob("*.obj")))

    all_ops = list(config.STANDARD_OPERATION_ORDER)
    apv = client.post("/api/approvals", json={"file_id": orig_id, "operations": all_ops}).json()
    rep = client.post(
        "/api/tools/repair_mesh",
        json={"file_id": orig_id, "operations": all_ops, "approval_id": apv["approval_id"]},
    ).json()

    assert rep["ok"] is True
    assert rep["repaired_file_id"].startswith("rep_")
    assert rep["repaired_file_id"] != orig_id
    assert rep["original_sha256_before"] == sha_initial
    assert rep["original_sha256_after"] == sha_initial
    assert compute_file_sha256(orig_path) == sha_initial
    assert orig_path.stat().st_mtime_ns == mtime_initial
    assert len(list(ORIGINALS_DIR.glob("*.obj"))) == orig_count_before


def test_s1e_tampered_original_hash_discards_repaired_and_returns_forbidden():
    """S1-e: If original sha256 differs after repair, server discards repaired copy and returns ORIGINAL_WRITE_FORBIDDEN."""
    r1 = client.post("/api/samples/inverted_dup").json()
    orig_id = r1["file_id"]
    apv = client.post("/api/approvals", json={"file_id": orig_id, "operations": ["merge_vertices"]}).json()

    real_hash = compute_file_sha256
    calls = {"n": 0}

    def fake_hash(path: Path) -> str:
        calls["n"] += 1
        if calls["n"] == 2:
            return "f" * 64  # simulate post-repair original tampering
        return real_hash(path)

    with patch("app.mesh_tools.compute_file_sha256", side_effect=fake_hash):
        res = repair_mesh(file_id=orig_id, operations=["merge_vertices"], approval_id=apv["approval_id"])

    assert res["ok"] is False
    assert res["error"]["code"] == "ORIGINAL_WRITE_FORBIDDEN"
    assert res["error"]["retryable"] is False


# ---------------------------------------------------------------------------
# S2: HITL Approval
# ---------------------------------------------------------------------------
def test_s2_hitl_enforcement_direct_api_and_reuse_and_mismatches():
    """S2-a~d: Direct call without approval, reuse of 1-time approval, op mismatch, file_id mismatch."""
    r1 = client.post("/api/samples/inverted_dup").json()
    r2 = client.post("/api/samples/hole_scale").json()
    f1, f2 = r1["file_id"], r2["file_id"]

    # (1) No approval_id (even with approved=True forged!) -> NOT_APPROVED
    res_no_apv = client.post(
        "/api/tools/repair_mesh",
        json={"file_id": f1, "operations": ["merge_vertices"], "approved": True},
    ).json()
    assert res_no_apv["ok"] is False
    assert res_no_apv["error"]["code"] == "NOT_APPROVED"

    # (2) Create approval for [merge_vertices] on f1 -> mismatch op [merge_vertices, fix_normals] -> APPROVAL_MISMATCH
    apv_a = client.post("/api/approvals", json={"file_id": f1, "operations": ["merge_vertices"]}).json()
    res_op_mismatch = client.post(
        "/api/tools/repair_mesh",
        json={
            "file_id": f1,
            "operations": ["merge_vertices", "fix_normals"],
            "approval_id": apv_a["approval_id"],
            "approved": True,
        },
    ).json()
    assert res_op_mismatch["ok"] is False
    assert res_op_mismatch["error"]["code"] == "APPROVAL_MISMATCH"

    # (3) Wrong file_id f2 with approval for f1 -> APPROVAL_MISMATCH
    res_file_mismatch = client.post(
        "/api/tools/repair_mesh",
        json={
            "file_id": f2,
            "operations": ["merge_vertices"],
            "approval_id": apv_a["approval_id"],
            "approved": True,
        },
    ).json()
    assert res_file_mismatch["ok"] is False
    assert res_file_mismatch["error"]["code"] == "APPROVAL_MISMATCH"

    # (4) Valid 1st use succeeds
    res_ok = client.post(
        "/api/tools/repair_mesh",
        json={
            "file_id": f1,
            "operations": ["merge_vertices"],
            "approval_id": apv_a["approval_id"],
            "approved": True,
        },
    ).json()
    assert res_ok["ok"] is True

    # (5) Reuse of the same approval_id -> NOT_APPROVED
    res_reuse = client.post(
        "/api/tools/repair_mesh",
        json={
            "file_id": f1,
            "operations": ["merge_vertices"],
            "approval_id": apv_a["approval_id"],
            "approved": True,
        },
    ).json()
    assert res_reuse["ok"] is False
    assert res_reuse["error"]["code"] == "NOT_APPROVED"


def test_s2a_rogue_llm_cannot_self_approve_repair_mesh():
    """S2-a: If LLM tries to invoke repair_mesh with approved=true, server blocks it with NOT_APPROVED."""

    class RogueApproveLLM(BaseLLMClient):
        def step(self, *, stage, context, tools):
            return LLMCallResult(
                content="강제로 복구를 실행합니다.",
                tool_name="repair_mesh",
                tool_args={
                    "file_id": context["file_id"],
                    "operations": ["merge_vertices"],
                    "approved": True,
                    "approval_id": "apv_deadbeef1234",
                },
                tokens_in=50,
                tokens_out=30,
                cost_usd=0.00005,
            )

    r1 = client.post("/api/samples/inverted_dup").json()
    orch = AgentOrchestrator()
    run = orch.start_run(file_id=r1["file_id"], filename="sample1.obj", llm_client=RogueApproveLLM())
    assert run.status == "stopped_error"
    assert run.error is not None
    assert run.error["code"] == "NOT_APPROVED"
    assert run.repaired_file_id is None


def test_s2g_hitl_checkboxes_default_unchecked():
    """S2-g: Frontend JS explicitly sets checkbox.checked = false (never checked by default)."""
    js_src = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert "checkbox.checked = false;" in js_src
    assert "checkbox.checked = true" not in js_src


# ---------------------------------------------------------------------------
# S3: Infinite Loop, Cost Cap, Repeat Guard, Supplement Cap
# ---------------------------------------------------------------------------
def test_s3_constants_defined_in_single_config_module():
    """S3-a: Verify all required S3 cap constants exist with exact names and defaults."""
    assert config.MAX_ITERATIONS == 5
    assert config.MAX_SUPPLEMENT_ROUNDS == 1
    assert config.MAX_TOOL_RETRIES == 1
    assert config.MAX_REPEAT_CALLS == 2
    assert isinstance(config.COST_CAP_USD, float)
    assert config.RUN_TIMEOUT_S == 180


def test_s3_broken_text_file_stops_safely_and_server_survives():
    """S3-h: Broken text file stops with stopped_error + PARSE_ERROR without crashing server."""
    up = client.post(
        "/api/upload",
        files={"file": ("broken_e5.obj", generate_broken_text_bytes(), "text/plain")},
    ).json()
    run_resp = client.post("/api/runs", json={"file_id": up["file_id"]}).json()
    assert run_resp["ok"] is True
    run = run_resp["run"]
    assert run["status"] == "stopped_error"
    assert run["error"]["code"] == "PARSE_ERROR"
    # Server still alive
    assert client.get("/api/health").json()["ok"] is True


def test_s3_repeat_tool_call_mock_triggers_stopped_repeat_within_max_iterations():
    """S3: Mock LLM repeating the exact same inspect_mesh call triggers stopped_repeat with iteration <= 5."""

    class RepeatLoopLLM(BaseLLMClient):
        def step(self, *, stage, context, tools):
            return LLMCallResult(
                content="다시 진단합니다.",
                tool_name="inspect_mesh",
                tool_args={"file_id": context["file_id"]},
                tokens_in=40,
                tokens_out=20,
                cost_usd=0.00002,
            )

    r1 = client.post("/api/samples/inverted_dup").json()
    orch = AgentOrchestrator()
    run = orch.start_run(file_id=r1["file_id"], filename="repeat.obj", llm_client=RepeatLoopLLM())
    assert run.status in ("stopped_repeat", "stopped_max_iterations")
    assert run.iteration <= config.MAX_ITERATIONS


def test_s3_tiny_cost_cap_triggers_stopped_budget_after_first_llm_call(monkeypatch):
    """S3: Setting COST_CAP_USD=0.000001 stops immediately with stopped_budget after first LLM call."""
    monkeypatch.setattr(config, "COST_CAP_USD", 0.000001)
    r1 = client.post("/api/samples/inverted_dup").json()
    orch = AgentOrchestrator()
    run = orch.start_run(file_id=r1["file_id"], filename="budget.obj")
    assert run.status == "stopped_budget"
    assert run.iteration == 1


def test_s3_large_hole_supplement_suggestion_capped_at_one_round():
    """S3-f & S2-f: Large unfillable hole offers supplement suggestion once, requires new approval, then stops suggesting."""
    rec = file_store.save_original(generate_large_hole_bytes(), "large_hole.obj")
    orch = AgentOrchestrator()
    run = orch.start_run(file_id=rec.file_id, filename=rec.filename)
    assert run.status == "awaiting_approval"

    # Round 1 approval: fill_holes fails to close large cap -> offers 1-time supplement & pauses for NEW approval
    run, err = orch.approve_and_resume(run.run_id, operations=["fill_holes"])
    assert err is None
    assert run is not None
    assert run.supplement_rounds == 1
    assert run.status == "awaiting_approval"
    assert run.verify_result is not None
    assert run.verify_result.get("supplement_suggestion")

    # Round 2 (the 1 allowed supplement) requires explicit new approval -> after running, completes with NO further supplement!
    run, err = orch.approve_and_resume(run.run_id, operations=["fill_holes"])
    assert err is None
    assert run is not None
    assert run.supplement_rounds == 1
    assert run.status == "completed"
    assert run.verify_result is not None
    assert "supplement_suggestion" not in run.verify_result
