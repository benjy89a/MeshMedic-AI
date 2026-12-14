"""End-to-end Evaluation Scenarios E1 ~ E5 (PRD Section 8 & meshmedic-failure-triage)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from app.main import app
from app.samples import generate_broken_text_bytes, generate_extreme_scale_bytes
from app.trace import read_trace_file

SCHEMA_DIR = Path(__file__).resolve().parent.parent / ".claude" / "skills" / "meshmedic-contract" / "references"
TRACE_VALIDATOR = Draft202012Validator(
    json.loads((SCHEMA_DIR / "trace_event.schema.json").read_text(encoding="utf-8"))
)

client = TestClient(app)


def _assert_trace_valid(run_id: str) -> list[dict]:
    events = read_trace_file(run_id)
    assert len(events) >= 2, f"Expected JSONL trace events for {run_id}"
    for ev in events:
        TRACE_VALIDATOR.validate(ev)
    return events


def test_e1_sample_inverted_normals_and_duplicate_vertices():
    """E1: Sample 1 -> diagnose INVERTED_NORMALS & DUPLICATE_VERTICES -> approve -> verdict pass."""
    s1 = client.post("/api/samples/inverted_dup").json()
    r = client.post("/api/runs", json={"file_id": s1["file_id"]}).json()["run"]
    assert r["status"] == "awaiting_approval"
    codes = {i["code"] for i in r["inspect_result"]["issues"]}
    assert codes == {"INVERTED_NORMALS", "DUPLICATE_VERTICES"}

    r2 = client.post(
        f"/api/runs/{r['run_id']}/approve",
        json={"operations": ["merge_vertices", "fix_normals"]},
    ).json()["run"]
    assert r2["status"] == "completed"
    assert r2["verify_result"]["verdict"] == "pass"
    assert r2["verify_result"]["original_intact"] is True
    assert r2["verify_result"]["diff_summary"]["duplicate_vertices"]["after"] == 0
    assert r2["verify_result"]["diff_summary"]["inverted_normals"]["after"] == 0
    _assert_trace_valid(r["run_id"])


def test_e2_sample_hole_and_out_of_scale():
    """E2: Sample 2 -> diagnose NON_WATERTIGHT & SCALE_OUT_OF_RANGE -> approve -> pass or partial+supplement."""
    s2 = client.post("/api/samples/hole_scale").json()
    r = client.post("/api/runs", json={"file_id": s2["file_id"]}).json()["run"]
    assert r["status"] == "awaiting_approval"
    codes = {i["code"] for i in r["inspect_result"]["issues"]}
    assert "NON_WATERTIGHT" in codes
    assert "SCALE_OUT_OF_RANGE" in codes

    r2 = client.post(
        f"/api/runs/{r['run_id']}/approve",
        json={"operations": ["fill_holes", "normalize_scale"]},
    ).json()["run"]
    assert r2["verify_result"]["verdict"] in ("pass", "partial")
    assert r2["verify_result"]["original_intact"] is True
    assert r2["status"] == "completed"
    assert max(r2["verify_result"]["diff_summary"]["extents"]["after"]) <= 1.001
    _assert_trace_valid(r["run_id"])


def test_e3_sample_clean_reference():
    """E3: Sample 3 -> issues == [], completes immediately without repair step."""
    s3 = client.post("/api/samples/clean_ref").json()
    r = client.post("/api/runs", json={"file_id": s3["file_id"]}).json()["run"]
    assert r["status"] == "completed"
    assert r["inspect_result"]["issues"] == []
    assert r["repaired_file_id"] is None
    _assert_trace_valid(r["run_id"])


def test_e4_extreme_scale_mesh():
    """E4: Extreme scale mesh -> SCALE_OUT_OF_RANGE -> normalize_scale -> max(extents) == 1.0."""
    up = client.post(
        "/api/upload",
        files={"file": ("extreme_e4.obj", generate_extreme_scale_bytes(), "text/plain")},
    ).json()
    r = client.post("/api/runs", json={"file_id": up["file_id"]}).json()["run"]
    assert r["status"] == "awaiting_approval"
    codes = {i["code"] for i in r["inspect_result"]["issues"]}
    assert "SCALE_OUT_OF_RANGE" in codes

    r2 = client.post(
        f"/api/runs/{r['run_id']}/approve",
        json={"operations": ["normalize_scale"]},
    ).json()["run"]
    assert r2["status"] == "completed"
    assert r2["verify_result"]["verdict"] == "pass"
    max_ext_after = max(r2["verify_result"]["diff_summary"]["extents"]["after"])
    assert abs(max_ext_after - 1.0) < 1e-4
    _assert_trace_valid(r["run_id"])


def test_e5_broken_text_file():
    """E5: Broken text .obj -> PARSE_ERROR, stopped_error, valid trace, server alive."""
    up = client.post(
        "/api/upload",
        files={"file": ("broken_e5.obj", generate_broken_text_bytes(), "text/plain")},
    ).json()
    r = client.post("/api/runs", json={"file_id": up["file_id"]}).json()["run"]
    assert r["status"] == "stopped_error"
    assert r["error"]["code"] == "PARSE_ERROR"
    events = _assert_trace_valid(r["run_id"])
    assert events[-1]["event"] == "stopped"
    assert events[-1]["status"] == "stopped_error"
