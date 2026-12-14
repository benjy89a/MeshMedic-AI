"""Pydantic v2 models strictly aligned with .claude/skills/meshmedic-contract/references/*.schema.json."""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Common Types (common.schema.json)
# ---------------------------------------------------------------------------
IssueCode = Literal[
    "INVERTED_NORMALS",
    "DUPLICATE_VERTICES",
    "NON_WATERTIGHT",
    "NON_MANIFOLD_EDGES",
    "DEGENERATE_FACES",
    "DUPLICATE_FACES",
    "SCALE_OUT_OF_RANGE",
    "ORIGIN_OFFSET",
]

Severity = Literal["info", "warning", "error"]

OperationName = Literal[
    "remove_degenerate_faces",
    "merge_vertices",
    "remove_duplicate_faces",
    "fill_holes",
    "fix_normals",
    "center_origin",
    "normalize_scale",
]

ErrorCode = Literal[
    "FILE_NOT_FOUND",
    "FILE_TOO_LARGE",
    "PARSE_ERROR",
    "EMPTY_MESH",
    "NOT_APPROVED",
    "APPROVAL_MISMATCH",
    "UNKNOWN_OPERATION",
    "ORIGINAL_WRITE_FORBIDDEN",
    "OPERATION_FAILED",
    "LIMIT_EXCEEDED",
    "INTERNAL_ERROR",
]

TraceStage = Literal[
    "plan",
    "inspect",
    "propose",
    "await_approval",
    "repair",
    "verify",
    "supplement",
    "finish",
]

TraceEventType = Literal[
    "llm_call",
    "tool_call",
    "tool_result",
    "approval_requested",
    "approval_received",
    "retry",
    "stopped",
    "completed",
]

ToolName = Literal["inspect_mesh", "repair_mesh", "verify_repair"]

RunStatus = Literal[
    "ok",
    "error",
    "completed",
    "awaiting_approval",
    "stopped_max_iterations",
    "stopped_budget",
    "stopped_repeat",
    "stopped_timeout",
    "stopped_error",
]

FILE_ID_PATTERN = r"^(orig|rep)_[a-f0-9]{12}$"
APPROVAL_ID_PATTERN = r"^apv_[a-f0-9]{12}$"
RUN_ID_PATTERN = r"^run_[a-f0-9]{12}$"
SHA256_PATTERN = r"^[a-f0-9]{64}$"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    def to_contract_dict(self) -> dict[str, Any]:
        """Serialize omitting None optional fields so JSON Schema additionalProperties/types pass strictly."""
        return self.model_dump(exclude_none=True)


class Bounds(StrictModel):
    min: list[float] = Field(..., min_length=3, max_length=3)
    max: list[float] = Field(..., min_length=3, max_length=3)
    extents: list[float] = Field(..., min_length=3, max_length=3)
    center: list[float] = Field(..., min_length=3, max_length=3)


class Issue(StrictModel):
    code: IssueCode
    severity: Severity
    count: int = Field(..., ge=0)
    message: str
    suggested_operation: Optional[OperationName] = None


class ErrorBody(StrictModel):
    code: ErrorCode
    message: str
    retryable: bool
    detail: Optional[dict[str, Any]] = None


class ErrorResponse(StrictModel):
    ok: Literal[False] = False
    error: ErrorBody


def make_error(
    code: ErrorCode,
    message: str,
    retryable: bool = False,
    detail: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Build a schema-compliant failure response dictionary."""
    resp = ErrorResponse(
        ok=False,
        error=ErrorBody(code=code, message=message, retryable=retryable, detail=detail),
    )
    return resp.to_contract_dict()


# ---------------------------------------------------------------------------
# inspect_mesh (inspect_mesh.schema.json)
# ---------------------------------------------------------------------------
class InspectMeshInput(StrictModel):
    file_id: str = Field(..., pattern=FILE_ID_PATTERN)


class InspectMeshOutput(StrictModel):
    ok: Literal[True] = True
    file_id: str = Field(..., pattern=FILE_ID_PATTERN)
    vertices: int = Field(..., ge=0)
    faces: int = Field(..., ge=0)
    is_watertight: bool
    duplicate_vertices: int = Field(..., ge=0)
    inverted_normals: int = Field(..., ge=0)
    non_manifold_edges: Optional[int] = Field(default=None, ge=0)
    degenerate_faces: Optional[int] = Field(default=None, ge=0)
    duplicate_faces: Optional[int] = Field(default=None, ge=0)
    boundary_edges: Optional[int] = Field(default=None, ge=0)
    bounds: Bounds
    file_size_bytes: Optional[int] = Field(default=None, ge=0)
    issues: list[Issue]


# ---------------------------------------------------------------------------
# repair_mesh (repair_mesh.schema.json)
# ---------------------------------------------------------------------------
class RepairMeshInput(StrictModel):
    file_id: str = Field(..., pattern=FILE_ID_PATTERN)
    operations: list[OperationName] = Field(..., min_length=1)
    approved: Literal[True]
    approval_id: str = Field(..., pattern=APPROVAL_ID_PATTERN)


class AppliedOp(StrictModel):
    op: OperationName
    status: Literal["applied", "no_change", "failed"]
    vertices_before: int = Field(..., ge=0)
    vertices_after: int = Field(..., ge=0)
    faces_before: int = Field(..., ge=0)
    faces_after: int = Field(..., ge=0)
    note: Optional[str] = None


class RepairMeshOutput(StrictModel):
    ok: Literal[True] = True
    original_file_id: str = Field(..., pattern=FILE_ID_PATTERN)
    repaired_file_id: str = Field(..., pattern=FILE_ID_PATTERN)
    applied_ops: list[AppliedOp]
    original_sha256_before: str = Field(..., pattern=SHA256_PATTERN)
    original_sha256_after: str = Field(..., pattern=SHA256_PATTERN)


# ---------------------------------------------------------------------------
# verify_repair (verify_repair.schema.json)
# ---------------------------------------------------------------------------
class VerifyRepairInput(StrictModel):
    original_id: str = Field(..., pattern=FILE_ID_PATTERN)
    repaired_id: str = Field(..., pattern=FILE_ID_PATTERN)


class IntDiff(StrictModel):
    before: int
    after: int
    delta: int


class BoolDiff(StrictModel):
    before: bool
    after: bool


class Vec3Diff(StrictModel):
    before: list[float] = Field(..., min_length=3, max_length=3)
    after: list[float] = Field(..., min_length=3, max_length=3)


class DiffSummary(StrictModel):
    vertices: IntDiff
    faces: IntDiff
    duplicate_vertices: IntDiff
    inverted_normals: IntDiff
    boundary_edges: Optional[IntDiff] = None
    is_watertight: BoolDiff
    extents: Vec3Diff


class VerifyRepairOutput(StrictModel):
    ok: Literal[True] = True
    verdict: Literal["pass", "partial", "fail"]
    fixed_issues: list[IssueCode]
    remaining_issues: list[Issue]
    new_issues: list[Issue]
    diff_summary: DiffSummary
    original_intact: bool
    supplement_suggestion: Optional[list[OperationName]] = None


# ---------------------------------------------------------------------------
# trace_event (trace_event.schema.json)
# ---------------------------------------------------------------------------
class TraceEvent(StrictModel):
    run_id: str = Field(..., pattern=RUN_ID_PATTERN)
    seq: int = Field(..., ge=0)
    ts: str
    stage: TraceStage
    event: TraceEventType
    tool: Optional[ToolName] = None
    args_digest: Optional[str] = None
    duration_ms: int = Field(..., ge=0)
    iteration: int = Field(..., ge=0)
    tokens_in: int = Field(..., ge=0)
    tokens_out: int = Field(..., ge=0)
    cost_usd: float = Field(..., ge=0.0)
    cost_usd_total: float = Field(..., ge=0.0)
    status: Optional[RunStatus] = None
    error_code: Optional[str] = None
    message: Optional[str] = None
