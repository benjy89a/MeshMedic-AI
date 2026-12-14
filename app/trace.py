"""JSONL trace event logger strictly conforming to trace_event.schema.json."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.config import LOGS_DIR, ensure_runtime_dirs
from app.schemas import RunStatus, ToolName, TraceEvent, TraceEventType, TraceStage


def compute_args_digest(tool_name: str, args: dict[str, Any]) -> str:
    """Compute a deterministic normalized hash of (tool_name, args) for S3 repeat detection."""
    normalized = json.dumps({"tool": tool_name, "args": args}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


class TraceLogger:
    """Appends validated TraceEvent records to logs/{run_id}.jsonl."""

    def __init__(self, run_id: str) -> None:
        ensure_runtime_dirs()
        self.run_id = run_id
        self.log_path: Path = LOGS_DIR / f"{run_id}.jsonl"
        self._seq: int = 0
        self.events: list[dict[str, Any]] = []

    def emit(
        self,
        *,
        stage: TraceStage,
        event: TraceEventType,
        duration_ms: int,
        iteration: int,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_usd: float = 0.0,
        cost_usd_total: float = 0.0,
        tool: Optional[ToolName] = None,
        args_digest: Optional[str] = None,
        status: Optional[RunStatus] = None,
        error_code: Optional[str] = None,
        message: Optional[str] = None,
    ) -> dict[str, Any]:
        record = TraceEvent(
            run_id=self.run_id,
            seq=self._seq,
            ts=datetime.now(timezone.utc).isoformat(),
            stage=stage,
            event=event,
            tool=tool,
            args_digest=args_digest,
            duration_ms=max(0, int(duration_ms)),
            iteration=max(0, int(iteration)),
            tokens_in=max(0, int(tokens_in)),
            tokens_out=max(0, int(tokens_out)),
            cost_usd=round(max(0.0, float(cost_usd)), 8),
            cost_usd_total=round(max(0.0, float(cost_usd_total)), 8),
            status=status,
            error_code=error_code,
            message=message,
        )
        payload = record.to_contract_dict()
        self._seq += 1
        self.events.append(payload)

        ensure_runtime_dirs()
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")

        return payload


def read_trace_file(run_id: str) -> list[dict[str, Any]]:
    path = LOGS_DIR / f"{run_id}.jsonl"
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out
