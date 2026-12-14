"""Server-side one-time HITL Approval Store (meshmedic-safety S2).

Approvals are created strictly by explicit user action (clicking [승인 및 메시 복구 실행]).
repair_mesh reads approved, approval_id, file_id, and operations exclusively from this
store and marks the record used=True immediately upon consumption.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from app.config import ALLOWED_OPERATIONS


class ApprovalError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ApprovalRecord:
    approval_id: str
    file_id: str
    operations: list[str]
    created_at: str
    used: bool = False
    run_id: Optional[str] = None


class ApprovalStore:
    """Thread-safe store for single-use human-in-the-loop approvals."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: dict[str, ApprovalRecord] = {}

    def create_approval(
        self,
        file_id: str,
        operations: list[str],
        run_id: Optional[str] = None,
    ) -> ApprovalRecord:
        if not operations or not isinstance(operations, list):
            raise ApprovalError("APPROVAL_MISMATCH", "최소 1개 이상의 복구 연산을 선택해야 합니다.")

        deduped: list[str] = []
        for op in operations:
            if not isinstance(op, str) or op not in ALLOWED_OPERATIONS:
                raise ApprovalError("UNKNOWN_OPERATION", f"허용되지 않은 복구 연산입니다: {op}")
            if op not in deduped:
                deduped.append(op)

        with self._lock:
            approval_id = f"apv_{uuid.uuid4().hex[:12]}"
            rec = ApprovalRecord(
                approval_id=approval_id,
                file_id=file_id,
                operations=deduped,
                created_at=datetime.now(timezone.utc).isoformat(),
                used=False,
                run_id=run_id,
            )
            self._records[approval_id] = rec
            return rec

    def get(self, approval_id: str) -> Optional[ApprovalRecord]:
        with self._lock:
            return self._records.get(approval_id)

    def consume_approval(
        self,
        approval_id: Optional[str],
        file_id: str,
        requested_operations: Optional[list[str]] = None,
    ) -> tuple[ApprovalRecord, list[str]]:
        """Validate and consume a one-time approval record (S2-b, S2-c, S2-d).

        Returns (approval_record, authorized_operations).
        """
        if requested_operations is not None:
            if not isinstance(requested_operations, list) or len(requested_operations) == 0:
                raise ApprovalError("APPROVAL_MISMATCH", "실행할 복구 연산 목록이 비어 있습니다.")
            for op in requested_operations:
                if not isinstance(op, str) or op not in ALLOWED_OPERATIONS:
                    raise ApprovalError("UNKNOWN_OPERATION", f"허용되지 않은 복구 연산입니다: {op}")

        with self._lock:
            if not approval_id or approval_id not in self._records:
                raise ApprovalError("NOT_APPROVED", "사용자 승인 기록이 없어 복구를 실행할 수 없습니다.")

            rec = self._records[approval_id]
            if rec.used:
                raise ApprovalError("NOT_APPROVED", "이미 사용된 1회용 승인 ID입니다. 새 승인이 필요합니다.")

            if rec.file_id != file_id:
                raise ApprovalError(
                    "APPROVAL_MISMATCH",
                    f"승인된 대상 파일({rec.file_id})과 요청 파일({file_id})이 일치하지 않습니다.",
                )

            if requested_operations is None:
                authorized_ops = list(rec.operations)
            else:
                req_unique: list[str] = []
                for op in requested_operations:
                    if op not in req_unique:
                        req_unique.append(op)
                if not set(req_unique).issubset(set(rec.operations)):
                    unauthorized = sorted(set(req_unique) - set(rec.operations))
                    raise ApprovalError(
                        "APPROVAL_MISMATCH",
                        f"승인되지 않은 연산이 포함되어 있습니다: {', '.join(unauthorized)}",
                    )
                authorized_ops = req_unique

            # Mark as consumed immediately (1-time use, S2-b).
            rec.used = True
            return rec, authorized_ops


approval_store = ApprovalStore()
