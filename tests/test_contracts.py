"""Contract compliance tests (C-01 ~ C-12) validated directly against .claude JSON Schemas."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from app import config
from app.llm_client import LLM_TOOLS
from app.main import app

SCHEMA_DIR = Path(__file__).resolve().parent.parent / ".claude" / "skills" / "meshmedic-contract" / "references"
APP_DIR = Path(__file__).resolve().parent.parent / "app"
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

client = TestClient(app)


def _build_validator(schema_filename: str, subkey: str | None = None) -> Draft202012Validator:
    resources = []
    loaded: dict[str, dict] = {}
    for p in SCHEMA_DIR.glob("*.schema.json"):
        doc = json.loads(p.read_text(encoding="utf-8"))
        loaded[p.name] = doc
        res = Resource.from_contents(doc)
        resources.append((doc["$id"], res))
        resources.append((p.name, res))

    registry = Registry().with_resources(resources)
    root_doc = loaded[schema_filename]
    target_schema = root_doc[subkey] if subkey else root_doc
    if subkey:
        # Preserve $defs and $id context when validating subschema (#/input or #/output)
        target_schema = {
            "$schema": root_doc["$schema"],
            "$id": root_doc["$id"],
            "$defs": root_doc.get("$defs", {}),
            **target_schema,
        }
    return Draft202012Validator(target_schema, registry=registry)


def test_c01_and_c11_all_three_tools_pass_output_schemas_and_clean_ref_has_empty_issues():
    """C-01 & C-11: All 3 tool outputs validate strictly against #/output schemas; sample 3 has issues=[]."""
    inspect_val = _build_validator("inspect_mesh.schema.json", "output")
    repair_val = _build_validator("repair_mesh.schema.json", "output")
    verify_val = _build_validator("verify_repair.schema.json", "output")

    # Sample 3: clean_ref must have issues == [] (C-11)
    r3 = client.post("/api/samples/clean_ref").json()
    assert r3["ok"] is True
    ins3 = client.post("/api/tools/inspect_mesh", json={"file_id": r3["file_id"]}).json()
    inspect_val.validate(ins3)
    assert ins3["ok"] is True
    assert ins3["issues"] == [], f"Expected empty issues for clean_ref, got {ins3['issues']}"

    # Sample 1: inverted_dup -> inspect -> approve -> repair -> verify
    r1 = client.post("/api/samples/inverted_dup").json()
    ins1 = client.post("/api/tools/inspect_mesh", json={"file_id": r1["file_id"]}).json()
    inspect_val.validate(ins1)
    issue_codes = {i["code"] for i in ins1["issues"]}
    assert "INVERTED_NORMALS" in issue_codes
    assert "DUPLICATE_VERTICES" in issue_codes

    apv = client.post(
        "/api/approvals",
        json={"file_id": r1["file_id"], "operations": ["fix_normals", "merge_vertices"]},
    ).json()
    assert apv["ok"] is True

    rep1 = client.post(
        "/api/tools/repair_mesh",
        json={
            "file_id": r1["file_id"],
            "operations": ["fix_normals", "merge_vertices"],
            "approval_id": apv["approval_id"],
            "approved": True,
        },
    ).json()
    repair_val.validate(rep1)
    assert rep1["ok"] is True

    ver1 = client.post(
        "/api/tools/verify_repair",
        json={"original_id": r1["file_id"], "repaired_id": rep1["repaired_file_id"]},
    ).json()
    verify_val.validate(ver1)
    assert ver1["ok"] is True
    assert ver1["verdict"] == "pass"
    assert ver1["original_intact"] is True


def test_c02_failure_responses_conform_to_common_error_schema_no_500():
    """C-02: Broken text file and >10MB file return common error schema without HTTP 500."""
    inspect_val = _build_validator("inspect_mesh.schema.json", "output")

    # Broken text file uploaded as .obj
    up_broken = client.post(
        "/api/upload",
        files={"file": ("broken.obj", b"NOT AN OBJ FILE\n!!!invalid!!!\n", "text/plain")},
    )
    assert up_broken.status_code == 200
    fid = up_broken.json()["file_id"]

    resp = client.post("/api/tools/inspect_mesh", json={"file_id": fid})
    assert resp.status_code != 500
    body = resp.json()
    inspect_val.validate(body)
    assert body["ok"] is False
    assert body["error"]["code"] == "PARSE_ERROR"
    assert body["error"]["retryable"] is False

    # 11MB file upload rejected cleanly
    big_bytes = b"# " + (b"a" * (11 * 1024 * 1024))
    up_big = client.post(
        "/api/upload",
        files={"file": ("huge.obj", big_bytes, "text/plain")},
    )
    assert up_big.status_code != 500
    big_body = up_big.json()
    inspect_val.validate(big_body)
    assert big_body["ok"] is False
    assert big_body["error"]["code"] == "FILE_TOO_LARGE"
    assert big_body["error"]["retryable"] is False


def test_c03_and_c04_llm_tool_definitions_match_schemas_and_omit_approval_flags():
    """C-03 & C-04: LLM tool names/descriptions match schemas; repair_mesh omits approved/approval_id."""
    by_name = {t["name"]: t for t in LLM_TOOLS}
    assert set(by_name.keys()) == {"inspect_mesh", "repair_mesh", "verify_repair"}

    for tool_name in ("inspect_mesh", "repair_mesh", "verify_repair"):
        schema_doc = json.loads((SCHEMA_DIR / f"{tool_name}.schema.json").read_text(encoding="utf-8"))
        assert by_name[tool_name]["name"] == schema_doc["title"]
        assert by_name[tool_name]["description"] == schema_doc["description"]

    # C-04: repair_mesh LLM schema must NOT expose approved or approval_id
    rep_props = by_name["repair_mesh"]["input_schema"]["properties"]
    assert "approved" not in rep_props
    assert "approval_id" not in rep_props
    assert set(rep_props.keys()) == {"file_id", "operations"}


def test_c05_c06_c09_c10_static_contract_invariants():
    """C-05 (process=False), C-06 (merged topo copy), C-09 (no forbidden ops), C-10 (exact constants)."""
    mesh_tools_src = (APP_DIR / "mesh_tools.py").read_text(encoding="utf-8")

    # C-05: Every trimesh.load uses process=False
    load_calls = re.findall(r"trimesh\.load\([^)]+\)", mesh_tools_src)
    assert len(load_calls) >= 1
    for call in load_calls:
        assert "process=False" in call, f"Missing process=False in {call}"

    # C-06: Topology copy merges vertices before computing watertight/edges/normals
    assert "topo = mesh.copy()" in mesh_tools_src
    assert "topo.merge_vertices(merge_tex=True, merge_norm=True)" in mesh_tools_src

    # C-09: Forbidden operations absent from codebase
    for py_file in APP_DIR.glob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        assert "convex_hull" not in src
        assert "simplify_quadric_decimation" not in src
        assert "voxelized" not in src

    # C-10: Threshold constants match repair-rules.md T
    assert config.MAX_FILE_BYTES == 10 * 1024 * 1024
    assert config.DUP_DECIMALS == 6
    assert config.SCALE_MIN == 0.01
    assert config.SCALE_MAX == 100.0
    assert config.ORIGIN_RATIO == 0.5
    assert config.TARGET_EXTENT == 1.0


def test_c07_unknown_operation_rejected():
    """C-07: Operations outside enum are rejected with UNKNOWN_OPERATION."""
    r1 = client.post("/api/samples/inverted_dup").json()
    resp = client.post(
        "/api/tools/repair_mesh",
        json={"file_id": r1["file_id"], "operations": ["convex_hull"], "approval_id": "apv_000000000000"},
    )
    body = resp.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "UNKNOWN_OPERATION"
    assert body["error"]["retryable"] is False


def test_c08_operations_applied_in_standard_order_regardless_of_input_order():
    """C-08: Reverse-ordered operations are applied and recorded in server standard order (R1~R7)."""
    r1 = client.post("/api/samples/inverted_dup").json()
    reverse_ops = ["normalize_scale", "center_origin", "fix_normals", "merge_vertices"]
    apv = client.post("/api/approvals", json={"file_id": r1["file_id"], "operations": reverse_ops}).json()
    rep = client.post(
        "/api/tools/repair_mesh",
        json={"file_id": r1["file_id"], "operations": reverse_ops, "approval_id": apv["approval_id"]},
    ).json()
    assert rep["ok"] is True
    recorded = [item["op"] for item in rep["applied_ops"]]
    assert recorded == ["merge_vertices", "fix_normals", "center_origin", "normalize_scale"]


def test_c12_frontend_uses_exact_snake_case_schema_fields():
    """C-12: Verify frontend app.js accesses snake_case schema fields and no camelCase schema typos."""
    js_src = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    expected_fields = [
        "is_watertight",
        "duplicate_vertices",
        "inverted_normals",
        "boundary_edges",
        "non_manifold_edges",
        "suggested_operation",
        "repaired_file_id",
        "applied_ops",
        "original_sha256_before",
        "original_sha256_after",
        "diff_summary",
        "fixed_issues",
        "remaining_issues",
        "new_issues",
        "original_intact",
        "cost_usd_total",
        "duration_ms",
        "tokens_in",
        "tokens_out",
    ]
    for field in expected_fields:
        assert field in js_src, f"Expected schema field {field} in static/app.js"
    # Ensure no accidental camelCase variants when reading API response fields
    for forbidden in ("isWatertight", "duplicateVertices", "invertedNormals", "appliedOps", "diffSummary"):
        assert not re.search(rf"\.{forbidden}\b", js_src), f"Unexpected camelCase response field .{forbidden} in static/app.js"
    for forbidden_resp in ("run.repairedFileId", "rep.repairedFileId"):
        assert forbidden_resp not in js_src, f"Unexpected camelCase response field {forbidden_resp} in static/app.js"
