"""FastAPI server for MeshMedic AI — REST API, tool endpoints, and static SPA serving."""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from app.agent import orchestrator
from app.approval import ApprovalError, approval_store
from app.config import MAX_FILE_BYTES, STATIC_DIR, ensure_runtime_dirs
from app.mesh_tools import inspect_mesh, repair_mesh, verify_repair
from app.samples import SAMPLES, generate_sample_bytes
from app.schemas import make_error
from app.storage import StorageError, file_store

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("meshmedic.api")

ensure_runtime_dirs()

app = FastAPI(
    title="MeshMedic AI",
    description="3D Mesh Geometry Auto-Diagnosis & Repair Agent",
    version="1.0.0",
)


# ---------------------------------------------------------------------------
# Global Exception Handlers (C-02, S3-g, S3-h: NEVER leak raw HTTP 500 tracebacks)
# ---------------------------------------------------------------------------
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content=make_error(
            code="PARSE_ERROR",
            message="요청 본문 형식이 올바르지 않습니다.",
            retryable=False,
            detail={"errors": [str(e.get("msg", "")) for e in exc.errors()]},
        ),
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled API exception on %s", request.url.path)
    return JSONResponse(
        status_code=500,
        content=make_error(
            code="INTERNAL_ERROR",
            message="서버 처리 중 내부 오류가 발생했습니다. 안전하게 중단되었습니다.",
            retryable=False,
        ),
    )


# ---------------------------------------------------------------------------
# Health & Samples
# ---------------------------------------------------------------------------
@app.get("/api/health")
async def health_check() -> dict[str, Any]:
    return {"ok": True, "service": "MeshMedic AI", "schema_version": "1.0.0"}


@app.get("/api/samples")
async def list_samples() -> dict[str, Any]:
    return {
        "ok": True,
        "samples": [
            {
                "key": spec.key,
                "label": spec.label,
                "filename": spec.filename,
                "description": spec.description,
            }
            for spec in SAMPLES.values()
        ],
    }


@app.post("/api/samples/{sample_key}")
async def load_sample(sample_key: str) -> JSONResponse:
    if sample_key not in SAMPLES:
        return JSONResponse(
            status_code=404,
            content=make_error("FILE_NOT_FOUND", f"존재하지 않는 샘플입니다: {sample_key}", retryable=False),
        )
    data, spec = await run_in_threadpool(generate_sample_bytes, sample_key)
    try:
        rec = await run_in_threadpool(file_store.save_original, data, spec.filename)
    except StorageError as exc:
        return JSONResponse(
            status_code=400,
            content=make_error(exc.code, exc.message, retryable=exc.retryable),
        )
    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "file_id": rec.file_id,
            "filename": rec.filename,
            "file_size_bytes": rec.size_bytes,
            "sha256": rec.sha256,
            "sample_key": sample_key,
        },
    )


# ---------------------------------------------------------------------------
# File Upload & Download
# ---------------------------------------------------------------------------
@app.post("/api/upload")
async def upload_obj(file: UploadFile = File(...)) -> JSONResponse:
    # Read up to MAX_FILE_BYTES + 1 to enforce limit safely without loading huge files into RAM
    data = await file.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        return JSONResponse(
            status_code=413,
            content=make_error(
                "FILE_TOO_LARGE",
                f"업로드 파일이 최대 허용 크기({MAX_FILE_BYTES:,} bytes)를 초과했습니다.",
                retryable=False,
            ),
        )
    try:
        rec = await run_in_threadpool(file_store.save_original, data, file.filename or "uploaded.obj")
    except StorageError as exc:
        return JSONResponse(
            status_code=400,
            content=make_error(exc.code, exc.message, retryable=exc.retryable),
        )

    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "file_id": rec.file_id,
            "filename": rec.filename,
            "file_size_bytes": rec.size_bytes,
            "sha256": rec.sha256,
        },
    )


@app.get("/api/files/{file_id}")
async def download_file(file_id: str) -> Any:
    path = file_store.resolve_path(file_id)
    if path is None:
        return JSONResponse(
            status_code=404,
            content=make_error("FILE_NOT_FOUND", f"파일을 찾을 수 없습니다: {file_id}", retryable=False),
        )
    rec = file_store.get_record(file_id)
    download_name = rec.filename if rec else f"{file_id}.obj"
    return FileResponse(
        path=path,
        media_type="text/plain; charset=utf-8",
        filename=download_name,
    )


# ---------------------------------------------------------------------------
# Agentic Workflow Endpoints
# ---------------------------------------------------------------------------
@app.post("/api/runs")
async def create_run(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content=make_error("PARSE_ERROR", "유효한 JSON 본문이 필요합니다.", retryable=False))

    file_id = body.get("file_id")
    if not isinstance(file_id, str):
        return JSONResponse(status_code=400, content=make_error("FILE_NOT_FOUND", "file_id가 필요합니다.", retryable=False))

    rec = file_store.get_record(file_id)
    filename = rec.filename if rec else f"{file_id}.obj"
    run = await run_in_threadpool(orchestrator.start_run, file_id=file_id, filename=filename)
    return JSONResponse(status_code=200, content={"ok": True, "run": run.to_public_dict()})


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str) -> JSONResponse:
    run = orchestrator.get_run(run_id)
    if run is None:
        return JSONResponse(
            status_code=404,
            content=make_error("FILE_NOT_FOUND", f"실행 기록을 찾을 수 없습니다: {run_id}", retryable=False),
        )
    return JSONResponse(status_code=200, content={"ok": True, "run": run.to_public_dict()})


@app.post("/api/runs/{run_id}/approve")
async def approve_run(run_id: str, request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content=make_error("PARSE_ERROR", "유효한 JSON 본문이 필요합니다.", retryable=False))

    operations = body.get("operations")
    if not isinstance(operations, list) or len(operations) == 0:
        return JSONResponse(
            status_code=400,
            content=make_error("APPROVAL_MISMATCH", "승인할 복구 연산을 1개 이상 선택해야 합니다.", retryable=False),
        )

    run, err = await run_in_threadpool(orchestrator.approve_and_resume, run_id=run_id, operations=operations)
    if err is not None:
        return JSONResponse(status_code=400, content=err)
    assert run is not None
    return JSONResponse(status_code=200, content={"ok": True, "run": run.to_public_dict()})


# ---------------------------------------------------------------------------
# Direct Contract Tool Endpoints (for contract-reviewer / safety-auditor & API tests)
# ---------------------------------------------------------------------------
@app.post("/api/approvals")
async def create_approval_endpoint(request: Request) -> JSONResponse:
    """Create a 1-time server-side HITL approval record."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content=make_error("PARSE_ERROR", "유효한 JSON 본문이 필요합니다.", retryable=False))

    file_id = body.get("file_id")
    operations = body.get("operations")
    if not isinstance(file_id, str) or file_store.resolve_path(file_id) is None:
        return JSONResponse(status_code=404, content=make_error("FILE_NOT_FOUND", f"파일을 찾을 수 없습니다: {file_id}", retryable=False))
    try:
        rec = approval_store.create_approval(file_id=file_id, operations=operations)
    except ApprovalError as exc:
        return JSONResponse(status_code=400, content=make_error(exc.code, exc.message, retryable=False))

    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "approval_id": rec.approval_id,
            "file_id": rec.file_id,
            "operations": rec.operations,
            "created_at": rec.created_at,
            "used": rec.used,
        },
    )


@app.post("/api/tools/inspect_mesh")
async def tool_inspect_mesh(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content=make_error("PARSE_ERROR", "유효한 JSON 본문이 필요합니다.", retryable=False))

    file_id = body.get("file_id", "")
    result = await run_in_threadpool(inspect_mesh, file_id=str(file_id))
    return JSONResponse(status_code=200 if result.get("ok") else 400, content=result)


@app.post("/api/tools/repair_mesh")
async def tool_repair_mesh(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content=make_error("PARSE_ERROR", "유효한 JSON 본문이 필요합니다.", retryable=False))

    file_id = str(body.get("file_id", ""))
    operations = body.get("operations", [])
    approval_id: Optional[str] = body.get("approval_id")
    # Note: body.get("approved") is intentionally ignored by repair_mesh (S2-a)
    result = await run_in_threadpool(repair_mesh, file_id=file_id, operations=operations, approval_id=approval_id)
    return JSONResponse(status_code=200 if result.get("ok") else 400, content=result)


@app.post("/api/tools/verify_repair")
async def tool_verify_repair(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content=make_error("PARSE_ERROR", "유효한 JSON 본문이 필요합니다.", retryable=False))

    original_id = str(body.get("original_id", ""))
    repaired_id = str(body.get("repaired_id", ""))
    result = await run_in_threadpool(verify_repair, original_id=original_id, repaired_id=repaired_id)
    return JSONResponse(status_code=200 if result.get("ok") else 400, content=result)


# ---------------------------------------------------------------------------
# Static Frontend Serving
# ---------------------------------------------------------------------------
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def serve_index() -> Any:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        return JSONResponse(status_code=404, content=make_error("FILE_NOT_FOUND", "프런트엔드 index.html을 찾을 수 없습니다.", retryable=False))
    return FileResponse(path=index_path, media_type="text/html; charset=utf-8")
