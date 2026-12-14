"""Agentic Tool-Use Loop with HITL pause (S2) and strict loop/cost/timeout caps (S3).

Workflow (PRD Section 5):
  1. plan -> 2. inspect -> 3. propose -> 4. await_approval (PAUSE, never auto-approve)
  -> [User clicks approve] -> 5. repair -> 6. verify
  -> LLM observes the verification and picks the next action:
       finish (final report)  |  propose supplement via repair_mesh -> await_approval (max 1x)
  -> 7. finish
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from app import config
from app.approval import ApprovalError, approval_store
from app.llm_client import BaseLLMClient, LLM_TOOLS, get_llm_client
from app.mesh_tools import inspect_mesh, repair_mesh, verify_repair
from app.schemas import make_error
from app.trace import TraceLogger, compute_args_digest

logger = logging.getLogger("meshmedic.agent")

# Offered to the LLM only in the post-verification decision step. Same contract name and input
# shape as repair_mesh, but the server NEVER executes it from here: a call is a proposal that
# becomes a new HITL approval request (meshmedic-safety S2).
SUPPLEMENT_PROPOSAL_TOOL: dict[str, Any] = next(
    {
        **t,
        "description": (
            "검증 후 잔여 결함을 해소할 보완 복구 연산을 제안할 때 사용. "
            "호출해도 즉시 실행되지 않으며, 사용자에게 새 승인을 요청한다. "
            "복구가 충분하면 호출하지 말고 최종 보고만 작성한다."
        ),
    }
    for t in LLM_TOOLS
    if t["name"] == "repair_mesh"
)

OPERATION_METADATA: dict[str, dict[str, str]] = {
    "remove_degenerate_faces": {
        "label": "퇴화 면 제거 (remove_degenerate_faces)",
        "side_effect": "면적이 0인 면이 삭제되어 면 수가 감소합니다.",
    },
    "merge_vertices": {
        "label": "중복 버텍스 병합 (merge_vertices)",
        "side_effect": "동일 위치의 버텍스가 병합되며 UV·노멀 이음매(seam)가 소실될 수 있습니다.",
    },
    "remove_duplicate_faces": {
        "label": "중복 면 제거 (remove_duplicate_faces)",
        "side_effect": "겹쳐진 중복 면이 제거되어 면 수가 감소합니다.",
    },
    "fill_holes": {
        "label": "구멍 메우기 (fill_holes)",
        "side_effect": "단순 구멍(3~4각)에 새 면이 추가됩니다. 큰 구멍은 남을 수 있습니다.",
    },
    "fix_normals": {
        "label": "노멀·와인딩 정규화 (fix_normals)",
        "side_effect": "뒤집힌 면의 와인딩 방향이 바깥쪽 기준으로 반전됩니다.",
    },
    "center_origin": {
        "label": "원점 정렬 (center_origin)",
        "side_effect": "바운딩 박스 중심이 (0, 0, 0)으로 이동해 절대 위치가 변경됩니다.",
    },
    "normalize_scale": {
        "label": "스케일 정규화 (normalize_scale)",
        "side_effect": f"최대 크기가 {config.TARGET_EXTENT}로 조정되어 절대 단위가 변경됩니다.",
    },
}


@dataclass
class RunState:
    run_id: str
    file_id: str
    active_file_id: str
    filename: str
    created_at: str
    status: str = "running"
    iteration: int = 0
    supplement_rounds: int = 0
    tokens_in_total: int = 0
    tokens_out_total: int = 0
    cost_usd_total: float = 0.0
    active_elapsed_s: float = 0.0
    total_duration_ms: int = 0
    last_args_digest: Optional[str] = None
    consecutive_repeat_count: int = 0
    repaired_file_id: Optional[str] = None
    inspect_result: Optional[dict[str, Any]] = None
    repair_plan: Optional[dict[str, Any]] = None
    repair_result: Optional[dict[str, Any]] = None
    verify_result: Optional[dict[str, Any]] = None
    pending_approval_ops: list[str] = field(default_factory=list)
    approved_ops_history: list[str] = field(default_factory=list)
    final_message: str = ""
    error: Optional[dict[str, Any]] = None
    llm_provider: str = "deterministic"
    llm_model: str = "deterministic-local"
    trace_logger: Optional[TraceLogger] = field(default=None, repr=False)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "file_id": self.file_id,
            "active_file_id": self.active_file_id,
            "repaired_file_id": self.repaired_file_id,
            "filename": self.filename,
            "created_at": self.created_at,
            "status": self.status,
            "iteration": self.iteration,
            "max_iterations": config.MAX_ITERATIONS,
            "supplement_rounds": self.supplement_rounds,
            "max_supplement_rounds": config.MAX_SUPPLEMENT_ROUNDS,
            "tokens_in_total": self.tokens_in_total,
            "tokens_out_total": self.tokens_out_total,
            "cost_usd_total": round(self.cost_usd_total, 8),
            "cost_cap_usd": config.COST_CAP_USD,
            "total_duration_ms": self.total_duration_ms,
            "llm_provider": self.llm_provider,
            "llm_model": self.llm_model,
            "inspect_result": self.inspect_result,
            "repair_plan": self.repair_plan,
            "repair_result": self.repair_result,
            "verify_result": self.verify_result,
            "pending_approval_ops": self.pending_approval_ops,
            "final_message": self.final_message,
            "error": self.error,
            "trace": list(self.trace_logger.events) if self.trace_logger else [],
        }


class AgentOrchestrator:
    """Manages agentic mesh diagnosis, HITL approval pause, repair, and verification runs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._runs: dict[str, RunState] = {}
        # Runs whose approval is being processed. API handlers run in a threadpool, so two clicks
        # on the same run could otherwise both pass the awaiting_approval check (S2).
        self._approving: set[str] = set()

    def get_run(self, run_id: str) -> Optional[RunState]:
        with self._lock:
            return self._runs.get(run_id)

    def _stop_run(
        self,
        run: RunState,
        *,
        stage: str,
        status: str,
        message: str,
        error_code: Optional[str] = None,
        duration_ms: int = 0,
    ) -> RunState:
        run.status = status
        run.final_message = message
        if error_code:
            run.error = make_error(error_code, message, retryable=False)["error"]
        assert run.trace_logger is not None
        run.trace_logger.emit(
            stage=stage,
            event="stopped",
            duration_ms=duration_ms,
            iteration=run.iteration,
            cost_usd_total=run.cost_usd_total,
            status=status,
            error_code=error_code,
            message=message,
        )
        return run

    def _check_caps_before_llm(self, run: RunState, stage: str, active_start: float) -> bool:
        """Check S3 limits strictly BEFORE invoking an LLM call (S3-b). Returns True if allowed."""
        elapsed = run.active_elapsed_s + (time.perf_counter() - active_start)
        if elapsed >= config.RUN_TIMEOUT_S:
            self._stop_run(
                run,
                stage=stage,
                status="stopped_timeout",
                error_code="LIMIT_EXCEEDED",
                message=f"실행 시간 상한({config.RUN_TIMEOUT_S}초)을 초과해 안전 중단했습니다.",
            )
            return False

        if run.iteration >= config.MAX_ITERATIONS:
            self._stop_run(
                run,
                stage=stage,
                status="stopped_max_iterations",
                error_code="LIMIT_EXCEEDED",
                message=f"최대 에이전트 반복 횟수({config.MAX_ITERATIONS}회)에 도달해 안전 중단했습니다.",
            )
            return False

        if run.cost_usd_total >= config.COST_CAP_USD:
            self._stop_run(
                run,
                stage=stage,
                status="stopped_budget",
                error_code="LIMIT_EXCEEDED",
                message=f"누적 비용(${run.cost_usd_total:.6f})이 상한(${config.COST_CAP_USD:.6f})에 도달해 안전 중단했습니다.",
            )
            return False

        return True

    def _invoke_llm(
        self,
        run: RunState,
        client: BaseLLMClient,
        *,
        stage: str,
        context: dict[str, Any],
        active_start: float,
        llm_stage: Optional[str] = None,
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> Optional[Any]:
        """Run a single LLM call with pre- and post-cap enforcement (S3-b, S3-c, S3-d).

        `stage` is the trace stage (contract enum); `llm_stage` selects the prompt when it differs.
        """
        if not self._check_caps_before_llm(run, stage, active_start):
            return None

        t0 = time.perf_counter()
        llm_res = client.step(
            stage=llm_stage or stage,
            context=context,
            tools=LLM_TOOLS if tools is None else tools,
        )
        dur_ms = int((time.perf_counter() - t0) * 1000)

        run.iteration += 1
        run.tokens_in_total += llm_res.tokens_in
        run.tokens_out_total += llm_res.tokens_out
        run.cost_usd_total = round(run.cost_usd_total + llm_res.cost_usd, 8)
        run.total_duration_ms += dur_ms
        run.llm_provider = llm_res.provider
        run.llm_model = llm_res.model

        assert run.trace_logger is not None
        run.trace_logger.emit(
            stage=stage,
            event="llm_call",
            duration_ms=dur_ms,
            iteration=run.iteration,
            tokens_in=llm_res.tokens_in,
            tokens_out=llm_res.tokens_out,
            cost_usd=llm_res.cost_usd,
            cost_usd_total=run.cost_usd_total,
            # S3-c: a provider failure that fell back to the deterministic policy is recorded as an error,
            # with its billed usage already included in cost_usd above.
            status="error" if getattr(llm_res, "error_code", None) else "ok",
            error_code=getattr(llm_res, "error_code", None),
            message=llm_res.content[:400] if llm_res.content else None,
        )

        # Immediately halt if this LLM call pushed cumulative cost over COST_CAP_USD
        if run.cost_usd_total >= config.COST_CAP_USD:
            self._stop_run(
                run,
                stage=stage,
                status="stopped_budget",
                error_code="LIMIT_EXCEEDED",
                message=f"누적 비용(${run.cost_usd_total:.6f})이 상한(${config.COST_CAP_USD:.6f})을 초과해 안전 중단했습니다.",
            )
            return None

        return llm_res

    def _execute_tool(
        self,
        run: RunState,
        *,
        stage: str,
        tool_name: str,
        raw_args: dict[str, Any],
        server_approval_id: Optional[str] = None,
        approved_ops_for_verify: Optional[list[str]] = None,
        allow_supplement: bool = True,
    ) -> tuple[Optional[dict[str, Any]], bool]:
        """Dispatch a tool with repeat-call detection (S3), S2 HITL guard, and bounded retry.

        Returns (tool_result_dict, should_continue).
        """
        assert run.trace_logger is not None

        # S2-a: Strip any LLM-supplied approved/approval_id before dispatch
        sanitized_args = {k: v for k, v in (raw_args or {}).items() if k not in ("approved", "approval_id")}
        digest = compute_args_digest(tool_name, sanitized_args)

        if digest == run.last_args_digest:
            run.consecutive_repeat_count += 1
        else:
            run.last_args_digest = digest
            run.consecutive_repeat_count = 1

        if run.consecutive_repeat_count > config.MAX_REPEAT_CALLS:
            self._stop_run(
                run,
                stage=stage,
                status="stopped_repeat",
                error_code="LIMIT_EXCEEDED",
                message=f"동일 도구 호출({tool_name})이 {config.MAX_REPEAT_CALLS}회를 초과해 반복되어 안전 중단했습니다.",
            )
            return None, False

        attempts = 0
        while True:
            run.trace_logger.emit(
                stage=stage,
                event="tool_call",
                tool=tool_name,
                args_digest=digest,
                duration_ms=0,
                iteration=run.iteration,
                cost_usd_total=run.cost_usd_total,
                status="ok",
                message=f"{tool_name} 호출",
            )

            t0 = time.perf_counter()
            if tool_name == "inspect_mesh":
                result = inspect_mesh(file_id=str(sanitized_args.get("file_id", "")))
            elif tool_name == "repair_mesh":
                # S2-a / S2-b: repair_mesh ONLY reads authorization from server-side approval_store
                if not server_approval_id:
                    result = make_error(
                        "NOT_APPROVED",
                        "LLM은 사용자 승인 없이 repair_mesh를 실행할 수 없습니다.",
                        retryable=False,
                    )
                else:
                    rec = approval_store.get(server_approval_id)
                    if rec is None:
                        result = make_error("NOT_APPROVED", "서버 승인 저장소에 유효한 승인 기록이 없습니다.", retryable=False)
                    else:
                        result = repair_mesh(
                            file_id=rec.file_id,
                            operations=list(rec.operations),
                            approval_id=rec.approval_id,
                        )
            elif tool_name == "verify_repair":
                result = verify_repair(
                    original_id=str(sanitized_args.get("original_id", "")),
                    repaired_id=str(sanitized_args.get("repaired_id", "")),
                    approved_ops=approved_ops_for_verify,
                    allow_supplement=allow_supplement,
                )
            else:
                result = make_error("UNKNOWN_OPERATION", f"알 수 없는 도구입니다: {tool_name}", retryable=False)

            dur_ms = int((time.perf_counter() - t0) * 1000)
            run.total_duration_ms += dur_ms

            if result.get("ok"):
                run.trace_logger.emit(
                    stage=stage,
                    event="tool_result",
                    tool=tool_name,
                    args_digest=digest,
                    duration_ms=dur_ms,
                    iteration=run.iteration,
                    cost_usd_total=run.cost_usd_total,
                    status="ok",
                    message=f"{tool_name} 성공",
                )
                return result, True

            err = result.get("error", {})
            err_code = err.get("code", "INTERNAL_ERROR")
            err_msg = err.get("message", "도구 실행 중 오류가 발생했습니다.")
            retryable = bool(err.get("retryable", False)) and err_code not in config.NON_RETRYABLE_ERROR_CODES

            run.trace_logger.emit(
                stage=stage,
                event="tool_result",
                tool=tool_name,
                args_digest=digest,
                duration_ms=dur_ms,
                iteration=run.iteration,
                cost_usd_total=run.cost_usd_total,
                status="error",
                error_code=err_code,
                message=err_msg,
            )

            # S3-e: Never retry non-retryable errors; retry retryable errors up to MAX_TOOL_RETRIES
            if retryable and attempts < config.MAX_TOOL_RETRIES:
                attempts += 1
                run.trace_logger.emit(
                    stage=stage,
                    event="retry",
                    tool=tool_name,
                    args_digest=digest,
                    duration_ms=0,
                    iteration=run.iteration,
                    cost_usd_total=run.cost_usd_total,
                    status="ok",
                    error_code=err_code,
                    message=f"{tool_name} 재시도 ({attempts}/{config.MAX_TOOL_RETRIES})",
                )
                continue

            self._stop_run(
                run,
                stage=stage,
                status="stopped_error",
                error_code=err_code,
                message=err_msg,
            )
            return result, False

    def _resolve_supplement_proposal(
        self,
        decision: Any,
        can_supplement: bool,
    ) -> tuple[list[str], Optional[str]]:
        """Turn the LLM's next-action choice into whitelisted supplement ops.

        Returns (ops, note). Empty ops means finish; `note` says why a proposal was not used.
        The LLM proposes; the server decides what is allowed (S2, S3-f). A malformed proposal
        never fails the run: the repair already succeeded, so the run finishes instead.
        """
        if decision.tool_name != "repair_mesh":
            return [], None
        if not can_supplement:
            return [], "보완 제안이 허용되지 않는 상태(상한 도달 또는 잔여 결함 없음)라 제안을 반영하지 않았습니다"
        args = decision.tool_args if isinstance(decision.tool_args, dict) else {}
        raw_ops = args.get("operations")
        if not isinstance(raw_ops, list):
            return [], "LLM 보완 제안의 operations 형식이 올바르지 않아 반영하지 않았습니다"
        requested = {op for op in raw_ops if isinstance(op, str)}
        ops = [op for op in config.STANDARD_OPERATION_ORDER if op in requested]
        if not ops:
            return [], "LLM 보완 제안에 허용된 연산이 없어 반영하지 않았습니다"
        return ops, None

    def _build_repair_plan(
        self,
        inspect_result: dict[str, Any],
        llm_summary: str,
        recommended_override: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        issues = inspect_result.get("issues", [])
        recommended_ops: list[str] = list(recommended_override or [])
        for iss in ([] if recommended_override else issues):
            op = iss.get("suggested_operation")
            if op and op not in recommended_ops:
                recommended_ops.append(op)
        ordered_recommended = [op for op in config.STANDARD_OPERATION_ORDER if op in recommended_ops]

        options = []
        for op in config.STANDARD_OPERATION_ORDER:
            meta = OPERATION_METADATA[op]
            options.append(
                {
                    "op": op,
                    "label": meta["label"],
                    "side_effect": meta["side_effect"],
                    "recommended": op in ordered_recommended,
                    # S2-g: Checkbox default MUST always be unchecked (False)
                    "default_checked": False,
                }
            )

        return {
            "summary": llm_summary,
            "recommended_operations": ordered_recommended,
            "options": options,
        }

    def start_run(
        self,
        file_id: str,
        filename: str,
        *,
        llm_client: Optional[BaseLLMClient] = None,
    ) -> RunState:
        """Start Stages 1~4: plan -> inspect_mesh -> propose -> await_approval (or completed if clean)."""
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        run = RunState(
            run_id=run_id,
            file_id=file_id,
            active_file_id=file_id,
            filename=filename,
            created_at=datetime.now(timezone.utc).isoformat(),
            trace_logger=TraceLogger(run_id),
        )
        with self._lock:
            self._runs[run_id] = run

        client = llm_client or get_llm_client()
        active_start = time.perf_counter()

        try:
            # Stage 1 & 2: Planner LLM loop until inspect_mesh succeeds (bounded by MAX_ITERATIONS & MAX_REPEAT_CALLS)
            inspect_result: Optional[dict[str, Any]] = None
            while inspect_result is None:
                llm_res = self._invoke_llm(
                    run,
                    client,
                    stage="plan",
                    context={"file_id": file_id, "filename": filename},
                    active_start=active_start,
                )
                if llm_res is None:
                    run.active_elapsed_s += time.perf_counter() - active_start
                    return run

                tool_name = llm_res.tool_name or "inspect_mesh"
                tool_args = llm_res.tool_args if llm_res.tool_name else {"file_id": file_id}

                # S2-a: If LLM tries to invoke repair_mesh before approval, reject cleanly!
                if tool_name == "repair_mesh":
                    _, cont = self._execute_tool(
                        run,
                        stage="plan",
                        tool_name="repair_mesh",
                        raw_args=tool_args or {},
                        server_approval_id=None,
                    )
                    if not cont:
                        run.active_elapsed_s += time.perf_counter() - active_start
                        return run
                    continue

                res, cont = self._execute_tool(
                    run,
                    stage="inspect",
                    tool_name=tool_name,
                    raw_args=tool_args or {"file_id": file_id},
                )
                if not cont:
                    run.active_elapsed_s += time.perf_counter() - active_start
                    return run

                if tool_name == "inspect_mesh" and res and res.get("ok"):
                    # Keep checking if a rogue LLM keeps repeating plan calls in tests:
                    # In normal operation, inspect_mesh runs once and exits this loop.
                    inspect_result = res
                    run.inspect_result = inspect_result
                    # If the LLM client is a mock explicitly testing repeat calls, allow a follow-up check only if
                    # the mock returned something other than inspect_mesh; otherwise proceed to Stage 3.
                    break

            # Stage 3: Check if mesh has zero issues (E3: Clean reference completes without repair)
            if not inspect_result["issues"]:
                summary_res = self._invoke_llm(
                    run,
                    client,
                    stage="finish",
                    context={"file_id": file_id, "inspect_result": inspect_result},
                    active_start=active_start,
                )
                if summary_res is None:
                    run.active_elapsed_s += time.perf_counter() - active_start
                    return run

                run.status = "completed"
                run.final_message = summary_res.content or "결함이 없는 정상 메시입니다. 복구 없이 완료되었습니다."
                assert run.trace_logger is not None
                run.trace_logger.emit(
                    stage="finish",
                    event="completed",
                    duration_ms=0,
                    iteration=run.iteration,
                    cost_usd_total=run.cost_usd_total,
                    status="completed",
                    message=run.final_message,
                )
                run.active_elapsed_s += time.perf_counter() - active_start
                return run

            # Stage 3: Analyst proposes repair plan & side effects
            propose_res = self._invoke_llm(
                run,
                client,
                stage="propose",
                context={"file_id": file_id, "inspect_result": inspect_result},
                active_start=active_start,
            )
            if propose_res is None:
                run.active_elapsed_s += time.perf_counter() - active_start
                return run

            # If a mocked LLM tries to call a tool endlessly during propose, enforce repeat/iteration guard
            while propose_res is not None and propose_res.tool_name is not None:
                _, cont = self._execute_tool(
                    run,
                    stage="propose",
                    tool_name=propose_res.tool_name,
                    raw_args=propose_res.tool_args or {},
                    server_approval_id=None,
                )
                if not cont:
                    run.active_elapsed_s += time.perf_counter() - active_start
                    return run
                propose_res = self._invoke_llm(
                    run,
                    client,
                    stage="propose",
                    context={"file_id": file_id, "inspect_result": inspect_result},
                    active_start=active_start,
                )
                if propose_res is None:
                    run.active_elapsed_s += time.perf_counter() - active_start
                    return run

            run.repair_plan = self._build_repair_plan(inspect_result, propose_res.content)
            run.pending_approval_ops = list(run.repair_plan["recommended_operations"])

            # Stage 4: PAUSE for Human-in-the-Loop approval (S2)
            run.status = "awaiting_approval"
            run.final_message = "진단이 완료되었습니다. 적용할 복구 옵션을 체크하고 [승인 및 메시 복구 실행]을 눌러주세요."
            assert run.trace_logger is not None
            run.trace_logger.emit(
                stage="await_approval",
                event="approval_requested",
                duration_ms=0,
                iteration=run.iteration,
                cost_usd_total=run.cost_usd_total,
                status="awaiting_approval",
                message=f"권장 연산: {', '.join(run.pending_approval_ops) if run.pending_approval_ops else '수동 확인 필요'}",
            )
            run.active_elapsed_s += time.perf_counter() - active_start
            return run

        except Exception as exc:
            logger.exception("Unhandled error in start_run(%s)", run_id)
            run.active_elapsed_s += time.perf_counter() - active_start
            return self._stop_run(
                run,
                stage="finish",
                status="stopped_error",
                error_code="INTERNAL_ERROR",
                message=f"진단 실행 중 예상치 못한 오류로 안전 중단했습니다: {exc}",
            )

    def approve_and_resume(
        self,
        run_id: str,
        operations: list[str],
        *,
        llm_client: Optional[BaseLLMClient] = None,
    ) -> tuple[Optional[RunState], Optional[dict[str, Any]]]:
        """Serialize approvals per run, then delegate to the approval pipeline."""
        with self._lock:
            if run_id in self._approving:
                return self._runs.get(run_id), make_error(
                    "NOT_APPROVED",
                    "이 실행은 이미 승인 처리 중입니다.",
                    retryable=False,
                )
            self._approving.add(run_id)
        try:
            return self._approve_and_resume(run_id, operations, llm_client=llm_client)
        finally:
            with self._lock:
                self._approving.discard(run_id)

    def _approve_and_resume(
        self,
        run_id: str,
        operations: list[str],
        *,
        llm_client: Optional[BaseLLMClient] = None,
    ) -> tuple[Optional[RunState], Optional[dict[str, Any]]]:
        """Stage 4 -> 5 -> 6 -> 7: Create 1-time server approval, run repair_mesh, verify_repair, and finalize."""
        run = self.get_run(run_id)
        if run is None:
            return None, make_error("FILE_NOT_FOUND", f"실행 기록을 찾을 수 없습니다: {run_id}", retryable=False)

        if run.status != "awaiting_approval":
            return run, make_error(
                "NOT_APPROVED",
                f"현재 상태({run.status})에서는 승인을 처리할 수 없습니다.",
                retryable=False,
            )

        # Create one-time approval record in server-side ApprovalStore (S2)
        try:
            approval_rec = approval_store.create_approval(
                file_id=run.active_file_id,
                operations=operations,
                run_id=run_id,
            )
        except ApprovalError as exc:
            return run, make_error(exc.code, exc.message, retryable=False)

        client = llm_client or get_llm_client()
        active_start = time.perf_counter()
        assert run.trace_logger is not None

        try:
            run.status = "running"
            run.trace_logger.emit(
                stage="await_approval",
                event="approval_received",
                duration_ms=0,
                iteration=run.iteration,
                cost_usd_total=run.cost_usd_total,
                status="ok",
                message=f"승인 완료 ({approval_rec.approval_id}): {', '.join(approval_rec.operations)}",
            )

            # Check S3 caps before executing repair
            if run.active_elapsed_s >= config.RUN_TIMEOUT_S:
                run.active_elapsed_s += time.perf_counter() - active_start
                self._stop_run(
                    run,
                    stage="repair",
                    status="stopped_timeout",
                    error_code="LIMIT_EXCEEDED",
                    message=f"실행 시간 상한({config.RUN_TIMEOUT_S}초)을 초과해 안전 중단했습니다.",
                )
                return run, None

            # Stage 5: Execute repair_mesh strictly via server-side ApprovalStore record
            repair_res, cont = self._execute_tool(
                run,
                stage="repair",
                tool_name="repair_mesh",
                raw_args={"file_id": approval_rec.file_id, "operations": list(approval_rec.operations)},
                server_approval_id=approval_rec.approval_id,
            )
            if not cont or repair_res is None:
                run.active_elapsed_s += time.perf_counter() - active_start
                return run, None

            run.repair_result = repair_res
            run.repaired_file_id = repair_res["repaired_file_id"]
            for op in approval_rec.operations:
                if op not in run.approved_ops_history:
                    run.approved_ops_history.append(op)

            # Stage 6: Verify repair against the ORIGINAL uploaded file
            allow_supp = run.supplement_rounds < config.MAX_SUPPLEMENT_ROUNDS
            verify_res, cont = self._execute_tool(
                run,
                stage="verify",
                tool_name="verify_repair",
                raw_args={"original_id": run.file_id, "repaired_id": run.repaired_file_id},
                approved_ops_for_verify=list(run.approved_ops_history),
                allow_supplement=allow_supp,
            )
            if not cont or verify_res is None:
                run.active_elapsed_s += time.perf_counter() - active_start
                return run, None

            run.verify_result = verify_res

            # Stage 6 -> 7: the LLM observes the verification result and chooses the next action.
            #   - no tool call            -> finish (its answer is the final report)
            #   - repair_mesh(operations) -> supplement PROPOSAL, never executed: converted into a new
            #                                HITL approval request (S2). The server still enforces the
            #                                supplement cap (S3-f) and the operation whitelist.
            can_supplement = (
                run.supplement_rounds < config.MAX_SUPPLEMENT_ROUNDS
                and verify_res.get("verdict") != "pass"
                and bool(verify_res.get("remaining_issues") or verify_res.get("supplement_suggestion"))
            )
            decision = self._invoke_llm(
                run,
                client,
                stage="verify",
                llm_stage="next_action",
                context={
                    "original_id": run.file_id,
                    "repaired_id": run.repaired_file_id,
                    "verify_result": verify_res,
                    "can_supplement": can_supplement,
                    "supplement_rounds_left": config.MAX_SUPPLEMENT_ROUNDS - run.supplement_rounds,
                },
                active_start=active_start,
                tools=[SUPPLEMENT_PROPOSAL_TOOL] if can_supplement else [],
            )
            if decision is None:
                run.active_elapsed_s += time.perf_counter() - active_start
                return run, None

            proposed_ops, ignored_note = self._resolve_supplement_proposal(decision, can_supplement)
            if proposed_ops:
                run.supplement_rounds += 1
                # Next round repairs the latest repaired copy (preserving original_id untouched)
                run.active_file_id = run.repaired_file_id
                run.pending_approval_ops = list(proposed_ops)
                run.repair_plan = self._build_repair_plan(
                    {"issues": verify_res.get("remaining_issues", [])},
                    decision.content
                    or (
                        f"1차 복구 후 잔여 결함이 남아 보완 복구(최대 {config.MAX_SUPPLEMENT_ROUNDS}회)를 제안합니다. "
                        "보완 연산을 적용하려면 새 승인이 필요합니다."
                    ),
                    recommended_override=proposed_ops,
                )
                run.status = "awaiting_approval"
                run.final_message = (
                    f"복구 검증 결과: {verify_res['verdict'].upper()}. "
                    f"에이전트가 잔여 결함 해소를 위해 보완 연산({', '.join(proposed_ops)})을 제안했습니다. "
                    "진행하려면 체크 후 다시 승인하거나, 현재 복구본을 그대로 다운로드할 수 있습니다."
                )
                run.trace_logger.emit(
                    stage="supplement",
                    event="approval_requested",
                    duration_ms=0,
                    iteration=run.iteration,
                    cost_usd_total=run.cost_usd_total,
                    status="awaiting_approval",
                    message=(
                        f"LLM 판단: 보완 제안({run.supplement_rounds}/{config.MAX_SUPPLEMENT_ROUNDS}) "
                        f"{', '.join(proposed_ops)} → 실행하지 않고 사용자 승인 요청으로 전환"
                    ),
                )
                run.active_elapsed_s += time.perf_counter() - active_start
                return run, None

            # Stage 7: LLM chose to finish; its answer is the final report.
            run.status = "completed"
            run.pending_approval_ops = []
            default_report = f"복구 및 사후 검증이 완료되었습니다 (판정: {verify_res['verdict']})."
            if ignored_note:
                # The LLM's text argued for a supplement that the server did not accept; don't show it as the report.
                run.final_message = f"{default_report} {ignored_note}."
                completed_msg = f"서버 판단: {ignored_note} → 완료"
            else:
                run.final_message = decision.content or default_report
                completed_msg = f"LLM 판단: 완료 — {run.final_message}"
            run.trace_logger.emit(
                stage="finish",
                event="completed",
                duration_ms=0,
                iteration=run.iteration,
                cost_usd_total=run.cost_usd_total,
                status="completed",
                message=completed_msg,
            )
            run.active_elapsed_s += time.perf_counter() - active_start
            return run, None

        except Exception as exc:
            logger.exception("Unhandled error in approve_and_resume(%s)", run_id)
            run.active_elapsed_s += time.perf_counter() - active_start
            self._stop_run(
                run,
                stage="finish",
                status="stopped_error",
                error_code="INTERNAL_ERROR",
                message=f"복구 실행 중 예상치 못한 오류로 안전 중단했습니다: {exc}",
            )
            return run, None


orchestrator = AgentOrchestrator()
