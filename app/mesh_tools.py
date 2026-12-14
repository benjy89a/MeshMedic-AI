"""Core 3D mesh geometry tools: inspect_mesh, repair_mesh, verify_repair.

Strictly follows:
  - .claude/skills/meshmedic-contract/references/repair-rules.md (L, M1~M8, R1~R7, X, T)
  - .claude/skills/meshmedic-contract/references/*.schema.json
  - .claude/skills/meshmedic-safety/SKILL.md (S1, S2)
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

import numpy as np
import trimesh

from app.approval import ApprovalError, approval_store
from app.config import (
    ALLOWED_OPERATIONS,
    DUP_DECIMALS,
    MAX_FILE_BYTES,
    ORIGIN_RATIO,
    SCALE_MAX,
    SCALE_MIN,
    STANDARD_OPERATION_ORDER,
    TARGET_EXTENT,
)
from app.schemas import (
    AppliedOp,
    BoolDiff,
    Bounds,
    DiffSummary,
    InspectMeshOutput,
    IntDiff,
    Issue,
    RepairMeshOutput,
    Vec3Diff,
    VerifyRepairOutput,
    make_error,
)
from app.storage import compute_file_sha256, file_store

logger = logging.getLogger("meshmedic.tools")

# Valid Wavefront OBJ directive prefixes for syntax validation prior to trimesh.load
_VALID_OBJ_KEYWORDS: frozenset[str] = frozenset(
    {
        "v",
        "vt",
        "vn",
        "vp",
        "f",
        "l",
        "p",
        "o",
        "g",
        "s",
        "mtllib",
        "usemtl",
        "c",
        "cstype",
        "deg",
        "bmat",
        "step",
        "curv",
        "curv2",
        "surf",
        "parm",
        "trim",
        "hole",
        "scrv",
        "sp",
        "end",
        "con",
        "mg",
        "bevel",
        "c_interp",
        "d_interp",
        "lod",
        "shadow_obj",
        "trace_obj",
        "ctech",
        "stech",
    }
)

_ISSUE_TO_OPERATION: dict[str, str] = {
    "DEGENERATE_FACES": "remove_degenerate_faces",
    "DUPLICATE_VERTICES": "merge_vertices",
    "DUPLICATE_FACES": "remove_duplicate_faces",
    "NON_WATERTIGHT": "fill_holes",
    "INVERTED_NORMALS": "fix_normals",
    "SCALE_OUT_OF_RANGE": "normalize_scale",
    "ORIGIN_OFFSET": "center_origin",
}

_OP_SIDE_EFFECT_NOTES: dict[str, str] = {
    "remove_degenerate_faces": "면 수 감소",
    "merge_vertices": "UV·노멀 이음매(seam) 소실 가능",
    "remove_duplicate_faces": "면 수 감소",
    "fill_holes": "면 추가. 단순 구멍(3~4각)만 메움. 큰 구멍은 남을 수 있음",
    "fix_normals": "면 와인딩 반전",
    "center_origin": "절대 위치 변경",
    "normalize_scale": "절대 단위 변경",
}


def _validate_obj_syntax(path: Path) -> Optional[dict[str, Any]]:
    """Validate that the file is readable UTF-8 Wavefront OBJ text without corrupt tokens."""
    try:
        raw = path.read_bytes()
    except Exception as exc:
        return make_error("PARSE_ERROR", f"파일을 읽을 수 없습니다: {exc}", retryable=False)

    if b"\x00" in raw:
        return make_error("PARSE_ERROR", "유효한 텍스트 .obj 파일이 아닙니다(바이너리 널 바이트 포함).", retryable=False)

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return make_error("PARSE_ERROR", "UTF-8 텍스트 형식이 아닌 손상된 .obj 파일입니다.", retryable=False)

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        cmd = parts[0]
        if cmd not in _VALID_OBJ_KEYWORDS:
            return make_error(
                "PARSE_ERROR",
                f"유효하지 않은 OBJ 구문이 감지되었습니다 (line {lineno}: '{cmd[:32]}').",
                retryable=False,
            )
        if cmd == "v":
            if len(parts) < 4:
                return make_error("PARSE_ERROR", f"버텍스 좌표가 부족합니다 (line {lineno}).", retryable=False)
            try:
                vals = [float(parts[1]), float(parts[2]), float(parts[3])]
                if not np.isfinite(vals).all():
                    return make_error("PARSE_ERROR", f"버텍스 좌표에 NaN/Inf가 포함되어 있습니다 (line {lineno}).", retryable=False)
            except ValueError:
                return make_error("PARSE_ERROR", f"버텍스 좌표를 숫자로 파싱할 수 없습니다 (line {lineno}).", retryable=False)
        elif cmd == "f":
            if len(parts) < 4:
                return make_error("PARSE_ERROR", f"면(face) 인덱스가 3개 미만입니다 (line {lineno}).", retryable=False)
            for tok in parts[1:]:
                v_idx_str = tok.split("/")[0]
                try:
                    idx = int(v_idx_str)
                    if idx == 0:
                        return make_error("PARSE_ERROR", f"면 인덱스는 0이 될 수 없습니다 (line {lineno}).", retryable=False)
                except ValueError:
                    return make_error("PARSE_ERROR", f"면 인덱스를 정수로 파싱할 수 없습니다 (line {lineno}).", retryable=False)

    return None


def _load_mesh_fresh(file_id: str) -> tuple[Optional[trimesh.Trimesh], Optional[Path], int, Optional[dict[str, Any]]]:
    """Load a fresh mesh from disk following repair-rules.md Section L (process=False, force='mesh')."""
    path = file_store.resolve_path(file_id)
    if path is None:
        return None, None, 0, make_error("FILE_NOT_FOUND", f"파일을 찾을 수 없습니다: {file_id}", retryable=False)

    file_size = path.stat().st_size
    if file_size > MAX_FILE_BYTES:
        return (
            None,
            path,
            file_size,
            make_error(
                "FILE_TOO_LARGE",
                f"파일 크기({file_size:,} bytes)가 최대 허용치({MAX_FILE_BYTES:,} bytes)를 초과했습니다.",
                retryable=False,
            ),
        )

    syntax_err = _validate_obj_syntax(path)
    if syntax_err is not None:
        return None, path, file_size, syntax_err

    try:
        # repair-rules.md L: process=False is mandatory so duplicate vertices are preserved for inspection.
        mesh = trimesh.load(path, file_type="obj", process=False, force="mesh")
    except Exception as exc:
        return None, path, file_size, make_error("PARSE_ERROR", f".obj 메시 파싱에 실패했습니다: {exc}", retryable=False)

    if not isinstance(mesh, trimesh.Trimesh):
        return None, path, file_size, make_error("EMPTY_MESH", "유효한 메시 지오메트리가 포함되어 있지 않습니다.", retryable=False)

    if len(mesh.vertices) == 0 or len(mesh.faces) == 0:
        return None, path, file_size, make_error("EMPTY_MESH", "버텍스 또는 면이 0개인 빈 메시입니다.", retryable=False)

    if not np.isfinite(mesh.vertices).all():
        return None, path, file_size, make_error("PARSE_ERROR", "메시 버텍스에 유효하지 않은 숫자(NaN/Inf)가 있습니다.", retryable=False)

    # S3-g: finite coordinates can still overflow when deriving bounds (e.g. 1e308 - (-1e308) = inf).
    # Reject here so inspect/repair/verify never produce non-JSON-serializable metrics.
    with np.errstate(over="ignore", invalid="ignore"):
        bmin = np.asarray(mesh.bounds[0], dtype=np.float64)
        bmax = np.asarray(mesh.bounds[1], dtype=np.float64)
        derived = np.concatenate([bmax - bmin, (bmin + bmax) / 2.0])
    if not np.isfinite(derived).all():
        return None, path, file_size, make_error(
            "PARSE_ERROR",
            "버텍스 좌표 범위가 너무 커서 크기·중심을 계산할 수 없습니다(수치 오버플로).",
            retryable=False,
        )

    return mesh, path, file_size, None


def _measure_mesh(mesh: trimesh.Trimesh, file_id: str, file_size_bytes: int) -> InspectMeshOutput:
    """Measure geometry metrics strictly according to repair-rules.md M1~M8."""
    # Topology copy: merge vertices by position only (M)
    topo = mesh.copy()
    topo.merge_vertices(merge_tex=True, merge_norm=True)

    # M1: vertices, faces (raw loaded mesh)
    vertices_count = int(len(mesh.vertices))
    faces_count = int(len(mesh.faces))

    # M2: duplicate_vertices (raw loaded mesh)
    v = np.asarray(mesh.vertices, dtype=np.float64)
    duplicate_vertices = int(len(v) - len(np.unique(np.round(v, DUP_DECIMALS), axis=0)))

    # M3: inverted_normals (topo)
    w = topo.copy()
    before = w.faces.copy()
    trimesh.repair.fix_winding(w)
    c = int((w.faces != before).any(axis=1).sum())
    total_faces = len(w.faces)
    if w.is_watertight and w.volume < 0:
        inverted_normals = int(total_faces - c)
    else:
        inverted_normals = int(min(c, total_faces - c))

    # M4: is_watertight (topo)
    is_watertight = bool(topo.is_watertight)

    # M5: boundary_edges, non_manifold_edges (topo)
    edges_sorted = topo.edges_sorted
    if len(edges_sorted) > 0:
        _, counts = np.unique(edges_sorted, axis=0, return_counts=True)
        boundary_edges = int((counts == 1).sum())
        non_manifold_edges = int((counts >= 3).sum())
    else:
        boundary_edges = 0
        non_manifold_edges = 0

    # M6: degenerate_faces (raw loaded mesh)
    degenerate_faces = int((~mesh.nondegenerate_faces()).sum())

    # M7: duplicate_faces (topo)
    duplicate_faces = int(len(topo.faces) - len(topo.unique_faces().nonzero()[0]))

    # M8: bounds (raw loaded mesh)
    bmin = np.asarray(mesh.bounds[0], dtype=np.float64)
    bmax = np.asarray(mesh.bounds[1], dtype=np.float64)
    extents = bmax - bmin
    center = (bmin + bmax) / 2.0
    max_extent = float(np.max(extents))
    center_norm = float(np.linalg.norm(center))

    bounds = Bounds(
        min=[round(float(x), 6) for x in bmin],
        max=[round(float(x), 6) for x in bmax],
        extents=[round(float(x), 6) for x in extents],
        center=[round(float(x), 6) for x in center],
    )

    # Issue generation rules (repair-rules.md M)
    issues: list[Issue] = []

    if degenerate_faces > 0:
        issues.append(
            Issue(
                code="DEGENERATE_FACES",
                severity="warning",
                count=degenerate_faces,
                message=f"면적이 0이거나 퇴화된 면이 {degenerate_faces}개 발견되었습니다.",
                suggested_operation="remove_degenerate_faces",
            )
        )

    if duplicate_vertices > 0:
        issues.append(
            Issue(
                code="DUPLICATE_VERTICES",
                severity="warning",
                count=duplicate_vertices,
                message=f"동일 좌표에 중복된 버텍스가 {duplicate_vertices}개 있습니다.",
                suggested_operation="merge_vertices",
            )
        )

    if duplicate_faces > 0:
        issues.append(
            Issue(
                code="DUPLICATE_FACES",
                severity="warning",
                count=duplicate_faces,
                message=f"중복 정의된 면이 {duplicate_faces}개 있습니다.",
                suggested_operation="remove_duplicate_faces",
            )
        )

    if not is_watertight:
        issues.append(
            Issue(
                code="NON_WATERTIGHT",
                severity="error",
                count=max(1, boundary_edges),
                message=f"닫히지 않은 메시(구멍)입니다. 경계 엣지 {boundary_edges}개가 감지되었습니다.",
                suggested_operation="fill_holes",
            )
        )

    if non_manifold_edges > 0:
        # NON_MANIFOLD_EDGES has no automatic suggested_operation (human decision required)
        issues.append(
            Issue(
                code="NON_MANIFOLD_EDGES",
                severity="error",
                count=non_manifold_edges,
                message=f"3개 이상의 면이 공유하는 비다양체 엣지가 {non_manifold_edges}개 있습니다(수동 확인 필요).",
            )
        )

    if inverted_normals > 0:
        issues.append(
            Issue(
                code="INVERTED_NORMALS",
                severity="error",
                count=inverted_normals,
                message=f"와인딩 방향이 뒤집힌 면(반전 노멀)이 {inverted_normals}개 있습니다.",
                suggested_operation="fix_normals",
            )
        )

    if max_extent < SCALE_MIN or max_extent > SCALE_MAX:
        issues.append(
            Issue(
                code="SCALE_OUT_OF_RANGE",
                severity="warning",
                count=1,
                message=(
                    f"메시 최대 크기({max_extent:.4f})가 권장 범위"
                    f"({SCALE_MIN}~{SCALE_MAX})를 벗어났습니다."
                ),
                suggested_operation="normalize_scale",
            )
        )

    if max_extent > 0 and center_norm > ORIGIN_RATIO * max_extent:
        issues.append(
            Issue(
                code="ORIGIN_OFFSET",
                severity="info",
                count=1,
                message=f"메시 중심이 원점에서 크게 이탈해 있습니다(거리 {center_norm:.4f}).",
                suggested_operation="center_origin",
            )
        )

    return InspectMeshOutput(
        ok=True,
        file_id=file_id,
        vertices=vertices_count,
        faces=faces_count,
        is_watertight=is_watertight,
        duplicate_vertices=duplicate_vertices,
        inverted_normals=inverted_normals,
        non_manifold_edges=non_manifold_edges,
        degenerate_faces=degenerate_faces,
        duplicate_faces=duplicate_faces,
        boundary_edges=boundary_edges,
        bounds=bounds,
        file_size_bytes=file_size_bytes,
        issues=issues,
    )


def inspect_mesh(file_id: str) -> dict[str, Any]:
    """Tool 1: Read-only geometry diagnosis for an uploaded or repaired .obj mesh."""
    mesh, _, file_size, err = _load_mesh_fresh(file_id)
    if err is not None or mesh is None:
        return err or make_error("INTERNAL_ERROR", "메시 로드 중 알 수 없는 오류가 발생했습니다.", retryable=False)

    try:
        result = _measure_mesh(mesh, file_id=file_id, file_size_bytes=file_size)
        return result.to_contract_dict()
    except Exception as exc:
        logger.exception("inspect_mesh measurement failure")
        return make_error("INTERNAL_ERROR", f"지오메트리 측정 중 오류가 발생했습니다: {exc}", retryable=False)


def repair_mesh(
    file_id: str,
    operations: list[str],
    approval_id: Optional[str] = None,
    approved: Optional[bool] = None,  # Explicitly ignored unless backed by approval_store (S2-a)
) -> dict[str, Any]:
    """Tool 2: Apply human-approved repair operations in standard order and save a new copy.

    - Never modifies or deletes the original file (S1).
    - Reads authorization strictly from approval_store; ignores caller-supplied `approved` flag (S2-a).
    """
    _ = approved  # S2-a: never trust caller-supplied approved boolean

    # Validate unknown operations first (C-07)
    if not isinstance(operations, list) or len(operations) == 0:
        return make_error("APPROVAL_MISMATCH", "실행할 복구 연산을 1개 이상 지정해야 합니다.", retryable=False)

    for op in operations:
        if not isinstance(op, str) or op not in ALLOWED_OPERATIONS:
            return make_error("UNKNOWN_OPERATION", f"허용되지 않은 복구 연산입니다: {op}", retryable=False)

    # Validate and consume server-side one-time HITL approval (S2-b, S2-c, S2-d)
    try:
        _, authorized_ops = approval_store.consume_approval(
            approval_id=approval_id,
            file_id=file_id,
            requested_operations=operations,
        )
    except ApprovalError as exc:
        return make_error(exc.code, exc.message, retryable=False)

    # Load fresh mesh from disk (never reuse inspect's mesh object — S1-f)
    mesh, source_path, _, err = _load_mesh_fresh(file_id)
    if err is not None or mesh is None or source_path is None:
        return err or make_error("INTERNAL_ERROR", "복구 대상 메시를 불러오지 못했습니다.", retryable=False)

    # Record original SHA-256 before repair (S1)
    sha_before = compute_file_sha256(source_path)
    source_record = file_store.get_record(file_id)
    recorded_upload_sha = source_record.sha256 if source_record is not None else None

    # Enforce server-side standard execution order (repair-rules.md R, C-08)
    ordered_ops = [op for op in STANDARD_OPERATION_ORDER if op in set(authorized_ops)]

    applied_ops: list[AppliedOp] = []
    r2_failed = False

    for op in ordered_ops:
        v_before = int(len(mesh.vertices))
        f_before = int(len(mesh.faces))

        # repair-rules.md R: if R2 (merge_vertices) failed, skip R3 and R4 as prerequisite failed
        if r2_failed and op in ("remove_duplicate_faces", "fill_holes"):
            applied_ops.append(
                AppliedOp(
                    op=op,
                    status="failed",
                    vertices_before=v_before,
                    vertices_after=v_before,
                    faces_before=f_before,
                    faces_after=f_before,
                    note="전제 연산 실패 (merge_vertices 실패)",
                )
            )
            continue

        try:
            changed = False
            if op == "remove_degenerate_faces":
                mask = mesh.nondegenerate_faces()
                if not bool(mask.all()):
                    mesh.update_faces(mask)
                    changed = True

            elif op == "merge_vertices":
                mesh.merge_vertices(merge_tex=True, merge_norm=True)
                changed = int(len(mesh.vertices)) != v_before

            elif op == "remove_duplicate_faces":
                mask = mesh.unique_faces()
                if not bool(mask.all()):
                    mesh.update_faces(mask)
                    changed = True

            elif op == "fill_holes":
                trimesh.repair.fill_holes(mesh)
                changed = int(len(mesh.faces)) != f_before or int(len(mesh.vertices)) != v_before

            elif op == "fix_normals":
                faces_prev = mesh.faces.copy()
                trimesh.repair.fix_normals(mesh, multibody=True)
                changed = bool(len(mesh.faces) == len(faces_prev) and (mesh.faces != faces_prev).any())

            elif op == "center_origin":
                shift = -mesh.bounds.mean(axis=0)
                if float(np.linalg.norm(shift)) > 1e-9:
                    mesh.apply_translation(shift)
                    changed = True

            elif op == "normalize_scale":
                max_ext = float(np.max(mesh.extents))
                if max_ext > 0:
                    scale_factor = TARGET_EXTENT / max_ext
                    if abs(scale_factor - 1.0) > 1e-9:
                        mesh.apply_scale(scale_factor)
                        changed = True

            v_after = int(len(mesh.vertices))
            f_after = int(len(mesh.faces))
            status = "applied" if changed else "no_change"
            applied_ops.append(
                AppliedOp(
                    op=op,
                    status=status,
                    vertices_before=v_before,
                    vertices_after=v_after,
                    faces_before=f_before,
                    faces_after=f_after,
                    note=_OP_SIDE_EFFECT_NOTES.get(op),
                )
            )
        except Exception as exc:
            logger.warning("Operation %s failed on %s: %s", op, file_id, exc)
            if op == "merge_vertices":
                r2_failed = True
            applied_ops.append(
                AppliedOp(
                    op=op,
                    status="failed",
                    vertices_before=v_before,
                    vertices_after=int(len(mesh.vertices)),
                    faces_before=f_before,
                    faces_after=int(len(mesh.faces)),
                    note=f"연산 실패: {exc}",
                )
            )

    # Never write a repaired mesh with non-finite coordinates (e.g. normalize_scale on a denormal-sized
    # mesh yields an infinite scale factor). Deterministic, so not retryable.
    if not np.isfinite(np.asarray(mesh.vertices, dtype=np.float64)).all():
        return make_error(
            "OPERATION_FAILED",
            "복구 결과에 유효하지 않은 좌표(NaN/Inf)가 생겨 복구본을 저장하지 않았습니다. 메시 크기가 너무 작거나 큰지 확인하세요.",
            retryable=False,
        )

    # Export strictly to a brand-new rep_ file inside storage/repaired/ (S1-b, S1-c)
    repaired_file_id, repaired_path = file_store.allocate_repaired_target()
    try:
        mesh.export(repaired_path, file_type="obj")
    except Exception as exc:
        file_store.discard_repaired(repaired_file_id)
        return make_error("OPERATION_FAILED", f"복구본 .obj 내보내기에 실패했습니다: {exc}", retryable=True)

    # Re-hash original file after repair to prove immutability (S1-d, S1-e)
    sha_after = compute_file_sha256(source_path)
    if sha_after != sha_before or (recorded_upload_sha is not None and sha_after != recorded_upload_sha):
        file_store.discard_repaired(repaired_file_id)
        return make_error(
            "ORIGINAL_WRITE_FORBIDDEN",
            "복구 전/후 원본 파일의 SHA-256 해시가 달라져 복구본을 폐기했습니다.",
            retryable=False,
        )

    file_store.register_repaired(repaired_file_id, repaired_path, source_file_id=file_id)

    output = RepairMeshOutput(
        ok=True,
        original_file_id=file_id,
        repaired_file_id=repaired_file_id,
        applied_ops=applied_ops,
        original_sha256_before=sha_before,
        original_sha256_after=sha_after,
    )
    return output.to_contract_dict()


def verify_repair(
    original_id: str,
    repaired_id: str,
    *,
    approved_ops: Optional[list[str]] = None,
    allow_supplement: bool = True,
) -> dict[str, Any]:
    """Tool 3: Read-only comparison of original and repaired mesh metrics."""
    orig_res = inspect_mesh(original_id)
    if not orig_res.get("ok"):
        return orig_res

    rep_res = inspect_mesh(repaired_id)
    if not rep_res.get("ok"):
        return rep_res

    orig_issues = orig_res["issues"]
    rep_issues = rep_res["issues"]

    orig_codes_ordered = [item["code"] for item in orig_issues]
    orig_code_set = set(orig_codes_ordered)
    rep_code_set = {item["code"] for item in rep_issues}

    fixed_issues = [code for code in orig_codes_ordered if code not in rep_code_set]
    remaining_issues = [Issue(**item) for item in rep_issues if item["code"] in orig_code_set]
    new_issues = [Issue(**item) for item in rep_issues if item["code"] not in orig_code_set]

    diff_summary = DiffSummary(
        vertices=IntDiff(
            before=orig_res["vertices"],
            after=rep_res["vertices"],
            delta=rep_res["vertices"] - orig_res["vertices"],
        ),
        faces=IntDiff(
            before=orig_res["faces"],
            after=rep_res["faces"],
            delta=rep_res["faces"] - orig_res["faces"],
        ),
        duplicate_vertices=IntDiff(
            before=orig_res["duplicate_vertices"],
            after=rep_res["duplicate_vertices"],
            delta=rep_res["duplicate_vertices"] - orig_res["duplicate_vertices"],
        ),
        inverted_normals=IntDiff(
            before=orig_res["inverted_normals"],
            after=rep_res["inverted_normals"],
            delta=rep_res["inverted_normals"] - orig_res["inverted_normals"],
        ),
        boundary_edges=IntDiff(
            before=orig_res.get("boundary_edges", 0),
            after=rep_res.get("boundary_edges", 0),
            delta=rep_res.get("boundary_edges", 0) - orig_res.get("boundary_edges", 0),
        ),
        is_watertight=BoolDiff(
            before=orig_res["is_watertight"],
            after=rep_res["is_watertight"],
        ),
        extents=Vec3Diff(
            before=orig_res["bounds"]["extents"],
            after=rep_res["bounds"]["extents"],
        ),
    )

    original_intact = file_store.verify_original_intact(original_id)

    # Determine verdict per verify_repair.schema.json
    has_error_new_issue = any(issue.severity == "error" for issue in new_issues)
    if approved_ops:
        targeted_codes = {
            code for code in orig_code_set if _ISSUE_TO_OPERATION.get(code) in set(approved_ops)
        }
    else:
        targeted_codes = set(orig_code_set)

    targeted_remaining = [issue for issue in remaining_issues if issue.code in targeted_codes]

    if has_error_new_issue or (len(orig_code_set) > 0 and len(fixed_issues) == 0):
        verdict = "fail"
    elif len(targeted_remaining) == 0 and len(new_issues) == 0:
        verdict = "pass"
    else:
        verdict = "partial"

    # Build optional supplement suggestion (max 1 round enforced by caller/agent S3)
    supplement_suggestion: Optional[list[str]] = None
    if allow_supplement and len(remaining_issues) > 0:
        suggested: list[str] = []
        for issue in remaining_issues:
            op = issue.suggested_operation
            if op and op not in suggested:
                suggested.append(op)
        if suggested:
            supplement_suggestion = [op for op in STANDARD_OPERATION_ORDER if op in suggested]

    output = VerifyRepairOutput(
        ok=True,
        verdict=verdict,
        fixed_issues=fixed_issues,
        remaining_issues=remaining_issues,
        new_issues=new_issues,
        diff_summary=diff_summary,
        original_intact=original_intact,
        supplement_suggestion=supplement_suggestion,
    )
    return output.to_contract_dict()
