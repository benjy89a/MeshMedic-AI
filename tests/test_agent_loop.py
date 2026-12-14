"""Agent loop: after verify_repair the LLM observes the result and picks the next action.

The LLM may finish or propose a supplement; a proposal is never executed directly — it becomes a
new HITL approval request, and the server keeps the supplement cap and operation whitelist (S2, S3-f).
"""

from __future__ import annotations

from typing import Any

import pytest

from app import config
from app.agent import AgentOrchestrator
from app.llm_client import BaseLLMClient, DeterministicLLMClient, LLMCallResult
from app.samples import generate_large_hole_bytes
from app.storage import file_store


class ScriptedNextActionLLM(BaseLLMClient):
    """Deterministic for every stage except next_action, where it returns a scripted decision."""

    def __init__(self, decision: LLMCallResult) -> None:
        self.decision = decision
        self.inner = DeterministicLLMClient()
        self.next_action_calls: list[dict[str, Any]] = []

    def step(self, *, stage: str, context: dict[str, Any], tools: list[dict[str, Any]]) -> LLMCallResult:
        if stage == "next_action":
            self.next_action_calls.append({"context": context, "tool_names": [t["name"] for t in tools]})
            return self.decision
        return self.inner.step(stage=stage, context=context, tools=tools)


def _large_hole_run(orch: AgentOrchestrator, llm: BaseLLMClient):
    rec = file_store.save_original(generate_large_hole_bytes(), "large_hole.obj")
    run = orch.start_run(file_id=rec.file_id, filename=rec.filename, llm_client=llm)
    assert run.status == "awaiting_approval"
    return orch.approve_and_resume(run.run_id, operations=["fill_holes"], llm_client=llm)


def test_llm_observes_verification_and_can_choose_to_finish():
    """Even when a supplement is possible, the LLM's decision to finish is respected."""
    llm = ScriptedNextActionLLM(LLMCallResult(content="큰 구멍은 자동으로 메울 수 없어 현재 복구본으로 마칩니다."))
    run, err = _large_hole_run(AgentOrchestrator(), llm)
    assert err is None
    assert run.status == "completed"
    assert run.supplement_rounds == 0
    assert run.final_message.startswith("큰 구멍은")
    # The LLM saw the verification result and was offered the proposal tool
    assert llm.next_action_calls[0]["context"]["verify_result"]["verdict"] != "pass"
    assert llm.next_action_calls[0]["tool_names"] == ["repair_mesh"]
    stages = [(e["stage"], e["event"]) for e in run.trace_logger.events]
    assert ("verify", "llm_call") in stages


def test_llm_supplement_proposal_becomes_approval_request_not_execution():
    llm = ScriptedNextActionLLM(
        LLMCallResult(
            content="잔여 구멍 보완을 제안합니다.",
            tool_name="repair_mesh",
            tool_args={"file_id": "x", "operations": ["fill_holes", "delete_everything"], "approved": True},
        )
    )
    orch = AgentOrchestrator()
    run, err = _large_hole_run(orch, llm)
    assert err is None
    assert run.status == "awaiting_approval"
    assert run.supplement_rounds == 1
    # Unknown op dropped by the server whitelist; LLM-sent `approved` has no effect
    assert run.pending_approval_ops == ["fill_holes"]
    repair_calls = [e for e in run.trace_logger.events if e["event"] == "tool_call" and e.get("tool") == "repair_mesh"]
    assert len(repair_calls) == 1  # only the user-approved first repair ran

    # After the one allowed supplement, the LLM is no longer offered the proposal tool and a
    # proposal anyway is ignored: the run completes (S3-f).
    run, err = orch.approve_and_resume(run.run_id, operations=["fill_holes"], llm_client=llm)
    assert err is None
    assert run.status == "completed"
    assert run.supplement_rounds == 1
    assert llm.next_action_calls[-1]["tool_names"] == []
    assert llm.next_action_calls[-1]["context"]["can_supplement"] is False


@pytest.mark.parametrize(
    "tool_args",
    [
        "not-a-dict",
        {"operations": "fill_holes"},
        {"operations": [1, 2]},
        {"operations": ["delete_everything"]},
        {},
    ],
)
def test_malformed_or_empty_supplement_proposal_finishes_cleanly(tool_args):
    """A bad proposal is not executed, not silently replaced, and does not fail a repair that succeeded."""
    llm = ScriptedNextActionLLM(
        LLMCallResult(content="보완을 제안합니다.", tool_name="repair_mesh", tool_args=tool_args)
    )
    run, err = _large_hole_run(AgentOrchestrator(), llm)
    assert err is None
    assert run.status == "completed"
    assert run.supplement_rounds == 0
    assert run.pending_approval_ops == []
    assert "보완을 제안합니다" not in run.final_message
    done = [e for e in run.trace_logger.events if e["event"] == "completed"][-1]
    assert done["message"].startswith("서버 판단:")


def test_next_action_llm_call_respects_budget_cap(monkeypatch):
    """The decision call goes through the S3 pre-call caps like every other LLM call."""
    llm = ScriptedNextActionLLM(LLMCallResult(content="완료"))
    orch = AgentOrchestrator()
    rec = file_store.save_original(generate_large_hole_bytes(), "large_hole.obj")
    run = orch.start_run(file_id=rec.file_id, filename=rec.filename, llm_client=llm)
    monkeypatch.setattr(config, "COST_CAP_USD", run.cost_usd_total)  # already at the cap
    run, err = orch.approve_and_resume(run.run_id, operations=["fill_holes"], llm_client=llm)
    assert err is None
    assert run.status == "stopped_budget"
    assert llm.next_action_calls == []
