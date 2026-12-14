"""Run the evaluation scenarios under one LLM setting and print a JSON summary.

Usage:
  python scripts/eval_settings.py deterministic
  python scripts/eval_settings.py gemini gemini-3.1-flash-lite
  python scripts/eval_settings.py gemini gemini-2.5-flash

Runs in-process through the FastAPI app (same code path as the web UI), so it measures the agent,
not the network. GEMINI_API_KEY is read from .env. A pause between scenarios keeps the free-tier
rate limit from turning real LLM calls into fallbacks; fallbacks are still counted and reported.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.main import app  # noqa: E402
from app.samples import (  # noqa: E402
    generate_broken_text_bytes,
    generate_extreme_scale_bytes,
    generate_large_hole_bytes,
)

PAUSE_S = float(__import__("os").environ.get("EVAL_PAUSE_S", "12"))


def main() -> None:
    provider = sys.argv[1]
    config.LLM_PROVIDER = provider
    if len(sys.argv) > 2:
        config.GEMINI_MODEL = sys.argv[2]
    client = TestClient(app)

    def sample(name: str) -> str:
        return client.post(f"/api/samples/{name}").json()["file_id"]

    def upload(data: bytes, name: str) -> str:
        return client.post("/api/upload", files={"file": (name, data, "text/plain")}).json()["file_id"]

    def start(fid: str) -> dict:
        return client.post("/api/runs", json={"file_id": fid}).json()["run"]

    def approve(run: dict, ops: list[str]) -> dict:
        return client.post(f"/api/runs/{run['run_id']}/approve", json={"operations": ops}).json()["run"]

    scenarios = [
        ("E1 노멀 반전+중복 버텍스", lambda: sample("inverted_dup"), ["merge_vertices", "fix_normals"]),
        ("E2 구멍+스케일 이탈", lambda: sample("hole_scale"), ["fill_holes", "normalize_scale"]),
        ("E3 정상 레퍼런스", lambda: sample("clean_ref"), None),
        ("E4 극단적 스케일", lambda: upload(generate_extreme_scale_bytes(), "e4.obj"), ["normalize_scale"]),
        ("E5 깨진 텍스트 파일", lambda: upload(generate_broken_text_bytes(), "e5.obj"), None),
        ("E6 큰 구멍(보완 판단)", lambda: upload(generate_large_hole_bytes(), "e6.obj"), ["fill_holes"]),
    ]

    rows = []
    for idx, (name, make, ops) in enumerate(scenarios):
        if idx and provider != "deterministic":
            time.sleep(PAUSE_S)
        t0 = time.perf_counter()
        run = start(make())
        if ops and run["status"] == "awaiting_approval":
            run = approve(run, ops)
        wall_s = time.perf_counter() - t0
        trace = run.get("trace", [])
        llm_events = [e for e in trace if e["event"] == "llm_call"]
        verify = run.get("verify_result") or {}
        # Which next action did the LLM pick after verification?
        decision = None
        if any(e["stage"] == "supplement" and e["event"] == "approval_requested" for e in trace):
            decision = "보완 제안 → 재승인 요청"
        elif verify:
            decision = "완료"
        rows.append(
            {
                "scenario": name,
                "status": run["status"],
                "verdict": verify.get("verdict"),
                "original_intact": verify.get("original_intact"),
                "error_code": (run.get("error") or {}).get("code"),
                "next_action": decision,
                "llm_calls": len(llm_events),
                "llm_fallbacks": sum(1 for e in llm_events if e.get("status") == "error"),
                "tokens_in": run.get("tokens_in_total"),
                "tokens_out": run.get("tokens_out_total"),
                "cost_usd": run.get("cost_usd_total"),
                "wall_s": round(wall_s, 2),
                "tool_ms": run.get("total_duration_ms"),
                "final_message": (run.get("final_message") or "")[:160],
            }
        )

    print(json.dumps({"provider": provider, "model": config.GEMINI_MODEL if provider == "gemini" else "deterministic-local", "rows": rows}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
