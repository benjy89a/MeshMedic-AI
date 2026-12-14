"""Repeat the large-hole scenario (E6) and check whether the LLM's words match its action.

Usage: python scripts/eval_decision.py <model> <prompt: before|after> <runs>

After the first repair the hole is still open, so the LLM must decide: propose a supplement
(a repair_mesh tool call, which becomes a new approval request) or finish. A run is a
*mismatch* when the LLM finishes without a tool call but its report says it will repair more.
`before` replays the original next_action prompt; `after` uses the current one.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config, llm_client  # noqa: E402
from app.agent import AgentOrchestrator  # noqa: E402
from app.samples import generate_large_hole_bytes  # noqa: E402
from app.storage import file_store  # noqa: E402

BEFORE_CHOICE = (
    "잔여 결함을 해소할 보완 연산이 필요하다고 판단되면 repair_mesh 도구로 operations를 제안하세요"
    "(남은 보완 기회 {left}회, 호출해도 즉시 실행되지 않고 사용자 승인을 다시 받습니다). "
    "복구가 충분하거나 보완으로 해결할 수 없다고 판단되면 도구를 호출하지 말고 최종 리포트만 작성하세요."
)
INTENT = re.compile(r"(수행하고자|수행하겠|적용하겠|진행하겠|하겠습니다|보완.*(제안|필요)|fill_holes)")


def main() -> None:
    model, prompt_version, runs = sys.argv[1], sys.argv[2], int(sys.argv[3])
    config.LLM_PROVIDER = "gemini"
    config.GEMINI_MODEL = model
    pause = float(os.environ.get("EVAL_PAUSE_S", "8"))

    if prompt_version == "before":
        original = llm_client._build_stage_prompt

        def old_prompt(stage, context):
            if stage == "next_action" and context.get("can_supplement"):
                return (
                    "복구본을 원본과 비교한 verify_repair 결과를 관찰하고 다음 행동을 결정하세요. "
                    + BEFORE_CHOICE.format(left=context.get("supplement_rounds_left", 0))
                    + " 최종 리포트는 간결한 한국어로, 해소·잔존·신규 결함과 원본 보존 여부를 포함하세요.\n"
                    + f"검증 결과 JSON:\n{json.dumps(context.get('verify_result', {}), ensure_ascii=False)}"
                )
            return original(stage, context)

        llm_client._build_stage_prompt = old_prompt

    rows = []
    orch = AgentOrchestrator()
    for i in range(runs):
        if i:
            time.sleep(pause)
        rec = file_store.save_original(generate_large_hole_bytes(), "e6.obj")
        run = orch.start_run(file_id=rec.file_id, filename=rec.filename)
        run, _ = orch.approve_and_resume(run.run_id, operations=["fill_holes"])
        llm_events = [e for e in run.trace_logger.events if e["event"] == "llm_call"]
        fallback = any(e.get("status") == "error" for e in llm_events)
        proposed = run.status == "awaiting_approval"
        mismatch = (not proposed) and bool(INTENT.search(run.final_message or ""))
        rows.append({"proposed": proposed, "mismatch": mismatch, "fallback": fallback,
                     "report": (run.final_message or "")[:200]})
    valid = [r for r in rows if not r["fallback"]]
    print(json.dumps({
        "model": model, "prompt": prompt_version, "runs": runs, "valid_runs": len(valid),
        "proposed": sum(r["proposed"] for r in valid),
        "finished_consistent": sum((not r["proposed"]) and not r["mismatch"] for r in valid),
        "finished_mismatch": sum(r["mismatch"] for r in valid),
        "rows": rows,
    }, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
