"""LLM client abstraction & exact contract-aligned tool definitions (C-03, C-04, S2-a).

Supports OpenAI, Anthropic, and a built-in deterministic fallback when no API key is set.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from app import config

logger = logging.getLogger("meshmedic.llm")

# ---------------------------------------------------------------------------
# LLM Tool Definitions (C-03 & C-04)
# - Names and descriptions match .claude/skills/meshmedic-contract/references/*.schema.json
# - repair_mesh omits `approved` and `approval_id` from LLM input_schema (C-04, S2-a),
#   and the server additionally ignores any caller-supplied approval fields.
# ---------------------------------------------------------------------------
FILE_ID_SCHEMA = {
    "type": "string",
    "description": "서버가 업로드·복구 시 발급하는 불투명 ID. 파일 경로나 파일명이 아니다. 복구본은 반드시 원본과 다른 ID를 받는다.",
    "pattern": "^(orig|rep)_[a-f0-9]{12}$",
}

OPERATION_ENUM = list(config.STANDARD_OPERATION_ORDER)

LLM_TOOLS: list[dict[str, Any]] = [
    {
        "name": "inspect_mesh",
        "description": ".obj 메시의 지오메트리 결함(노멀, 중복 버텍스, 구멍, 스케일)을 진단할 때 사용. 읽기 전용: 파일을 쓰거나 바꾸지 않는다.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["file_id"],
            "properties": {
                "file_id": FILE_ID_SCHEMA,
            },
        },
    },
    {
        "name": "repair_mesh",
        "description": (
            "사용자 승인 후 .obj 메시를 복구해 사본으로 저장할 때 사용. "
            "사본 생성 전용: 원본을 수정·삭제하지 않는다. "
            "approved와 approval_id는 서버가 승인 저장소에서 채우며, LLM이 넘긴 값은 무시한다(meshmedic-safety S2)."
        ),
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["file_id", "operations"],
            "properties": {
                "file_id": FILE_ID_SCHEMA,
                "operations": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {"type": "string", "enum": OPERATION_ENUM},
                    "description": "사용자가 체크한 연산만. 순서는 무시되고 서버가 표준 순서로 정렬해 적용한다.",
                },
            },
        },
    },
    {
        "name": "verify_repair",
        "description": "복구 전/후 메시 지표를 비교해 복구 성공 여부를 검증할 때 사용. 읽기 전용. 내부적으로 두 파일에 inspect_mesh와 같은 측정을 하고 결과를 비교한다.",
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["original_id", "repaired_id"],
            "properties": {
                "original_id": FILE_ID_SCHEMA,
                "repaired_id": FILE_ID_SCHEMA,
            },
        },
    },
]

# Approximate per-token pricing (USD)
_PRICING_PER_TOKEN: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15 / 1_000_000, 0.60 / 1_000_000),
    "gpt-4o": (2.50 / 1_000_000, 10.00 / 1_000_000),
    "claude-3-5-haiku-latest": (0.80 / 1_000_000, 4.00 / 1_000_000),
    "claude-3-5-sonnet-latest": (3.00 / 1_000_000, 15.00 / 1_000_000),
    # Gemini API standard paid tier (ai.google.dev/gemini-api/docs/pricing, checked 2026-12-14)
    "gemini-3.1-flash-lite": (0.25 / 1_000_000, 1.50 / 1_000_000),
    "gemini-3.5-flash": (1.50 / 1_000_000, 9.00 / 1_000_000),
    "gemini-2.5-flash": (0.30 / 1_000_000, 2.50 / 1_000_000),
    "gemini-2.5-flash-lite": (0.10 / 1_000_000, 0.40 / 1_000_000),
    "gemini-2.5-pro": (1.25 / 1_000_000, 10.00 / 1_000_000),
    "deterministic-local": (0.15 / 1_000_000, 0.60 / 1_000_000),
}

SYSTEM_PROMPT = """당신은 3D 메시 지오메트리 자동 진단·복구 에이전트 MeshMedic AI입니다.
규칙:
1. 먼저 inspect_mesh 도구로 업로드된 .obj 메시의 지오메트리 결함을 진단합니다.
2. 결함이 발견되면 복구 연산을 직접 실행하지 말고, 복구 순서와 예상 부작용을 한국어로 명확히 설명하여 사용자(HITL) 승인을 요청합니다.
3. 사용자가 승인한 후 복구가 완료되면 verify_repair 결과를 바탕으로 전/후 변화와 잔여 결함 여부를 간결하게 보고합니다.
4. 원본 파일은 절대 수정하지 않으며, 허용된 연산 외의 변형(convex hull, 데시메이션 등)은 제안하지 않습니다."""


@dataclass
class LLMCallResult:
    content: str
    tool_name: Optional[str] = None
    tool_args: Optional[dict[str, Any]] = None
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    provider: str = "deterministic"
    model: str = "deterministic-local"
    # Set when a real provider call failed and the deterministic policy was used instead (S3-c).
    error_code: Optional[str] = None


def _fallback_result(
    fallback: "DeterministicLLMClient",
    *,
    provider: str,
    model: str,
    stage: str,
    context: dict[str, Any],
    tools: list[dict[str, Any]],
    billed_in: int,
    billed_out: int,
    billed_cost: float,
    error_code: str,
) -> "LLMCallResult":
    """Deterministic fallback that still accounts for what the provider actually billed (S3-c).

    The fallback's own token/cost figures are local estimates and are NOT billed, so only the
    provider's reported usage (0 when no response arrived) is counted toward COST_CAP_USD.
    """
    res = fallback.step(stage=stage, context=context, tools=tools)
    res.tokens_in = billed_in
    res.tokens_out = billed_out
    res.cost_usd = billed_cost
    res.provider = f"{provider}(fallback)"
    res.model = model
    res.error_code = error_code
    return res


def _estimate_cost(model: str, tokens_in: int, tokens_out: int) -> float:
    in_rate, out_rate = _PRICING_PER_TOKEN.get(model, (0.15 / 1_000_000, 0.60 / 1_000_000))
    return round(tokens_in * in_rate + tokens_out * out_rate, 8)


class BaseLLMClient:
    """Interface for LLM providers (and test mocks)."""

    def step(
        self,
        *,
        stage: str,
        context: dict[str, Any],
        tools: list[dict[str, Any]],
    ) -> LLMCallResult:
        raise NotImplementedError


def _issue_codes(issues: Any) -> list[str]:
    """verify_repair issue lists hold issue objects (contract) or bare codes; return codes."""
    return [i.get("code", "?") if isinstance(i, dict) else str(i) for i in (issues or [])]


class DeterministicLLMClient(BaseLLMClient):
    """Offline deterministic agent policy when no external API key is configured."""

    def step(
        self,
        *,
        stage: str,
        context: dict[str, Any],
        tools: list[dict[str, Any]],
    ) -> LLMCallResult:
        prompt_text = json.dumps(context, ensure_ascii=False)
        tokens_in = max(60, len(prompt_text) // 4)

        if stage == "plan":
            file_id = context["file_id"]
            content = f"메시({file_id})의 지오메트리 결함(노멀, 중복 버텍스, 구멍, 스케일, 원점)을 점검하기 위해 inspect_mesh를 실행합니다."
            tokens_out = max(35, len(content) // 2)
            return LLMCallResult(
                content=content,
                tool_name="inspect_mesh",
                tool_args={"file_id": file_id},
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_usd=_estimate_cost("deterministic-local", tokens_in, tokens_out),
                provider="deterministic",
                model="deterministic-local",
            )

        if stage == "propose":
            inspect_res = context.get("inspect_result", {})
            issues = inspect_res.get("issues", [])
            if not issues:
                content = "지오메트리 진단 결과 결함이 발견되지 않았습니다. 별도의 복구 작업이 필요 없는 정상 메시입니다."
            else:
                lines = [f"총 {len(issues)}종의 지오메트리 결함이 감지되었습니다. 권장 복구 계획(표준 순서 적용):"]
                for idx, iss in enumerate(issues, start=1):
                    op = iss.get("suggested_operation")
                    op_str = f" → 권장 연산: `{op}`" if op else " → 자동 복구 대상 아님(수동 확인 필요)"
                    lines.append(f"{idx}. [{iss['severity'].upper()}] {iss['code']}: {iss['message']}{op_str}")
                lines.append("아래 체크박스에서 적용할 복구 연산을 직접 선택한 뒤 [승인 및 메시 복구 실행] 버튼을 눌러주세요.")
                content = "\n".join(lines)
            tokens_out = max(45, len(content) // 2)
            return LLMCallResult(
                content=content,
                tool_name=None,
                tool_args=None,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_usd=_estimate_cost("deterministic-local", tokens_in, tokens_out),
                provider="deterministic",
                model="deterministic-local",
            )

        if stage == "next_action":
            # Observe the verification result and pick the next action: propose a supplement
            # (repair_mesh call -> becomes a new HITL approval request) or finish with a report.
            verify_res = context.get("verify_result") or {}
            suggestion = verify_res.get("supplement_suggestion") or []
            if context.get("can_supplement") and suggestion and any(t["name"] == "repair_mesh" for t in tools):
                content = (
                    f"검증 판정이 {str(verify_res.get('verdict', '')).upper()}이고 잔여 결함"
                    f"({', '.join(_issue_codes(verify_res.get('remaining_issues'))) or '없음'})이 남아 있어 "
                    f"보완 연산({', '.join(suggestion)})을 제안합니다. 실행 전 사용자 승인이 필요합니다."
                )
                tokens_out = max(35, len(content) // 2)
                return LLMCallResult(
                    content=content,
                    tool_name="repair_mesh",
                    tool_args={"file_id": context.get("repaired_id", ""), "operations": list(suggestion)},
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    cost_usd=_estimate_cost("deterministic-local", tokens_in, tokens_out),
                    provider="deterministic",
                    model="deterministic-local",
                )
            # otherwise fall through to the final report below

        if stage == "verify_decision":
            original_id = context["original_id"]
            repaired_id = context["repaired_id"]
            content = f"원본({original_id})과 복구본({repaired_id})의 지오메트리 지표를 비교 검증하기 위해 verify_repair를 실행합니다."
            tokens_out = max(35, len(content) // 2)
            return LLMCallResult(
                content=content,
                tool_name="verify_repair",
                tool_args={"original_id": original_id, "repaired_id": repaired_id},
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_usd=_estimate_cost("deterministic-local", tokens_in, tokens_out),
                provider="deterministic",
                model="deterministic-local",
            )

        # finish / summary
        verify_res = context.get("verify_result")
        if verify_res:
            verdict = verify_res.get("verdict", "pass")
            fixed = verify_res.get("fixed_issues", [])
            rem = verify_res.get("remaining_issues", [])
            new_iss = verify_res.get("new_issues", [])
            content = (
                f"사후 재검증 완료 (판정: {verdict.upper()}). "
                f"해소된 결함 {len(fixed)}건({', '.join(fixed) if fixed else '없음'}), "
                f"잔존 결함 {len(rem)}건, 신규 부작용 {len(new_iss)}건, "
                f"원본 무결성={'유지' if verify_res.get('original_intact') else '손상'}."
            )
        else:
            content = "지오메트리 진단 결과 결함이 없는 정상 메시로 확인되어 복구 없이 완료되었습니다."
        tokens_out = max(40, len(content) // 2)
        return LLMCallResult(
            content=content,
            tool_name=None,
            tool_args=None,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=_estimate_cost("deterministic-local", tokens_in, tokens_out),
            provider="deterministic",
            model="deterministic-local",
        )


def _strip_unsupported_schema_keys(schema: Any) -> Any:
    """Gemini function declarations accept an OpenAPI subset; drop keys it may reject.

    The server still validates tool args against the full contract, so nothing is lost.
    """
    if isinstance(schema, dict):
        return {
            k: _strip_unsupported_schema_keys(v)
            for k, v in schema.items()
            if k not in ("additionalProperties", "uniqueItems", "pattern")
        }
    if isinstance(schema, list):
        return [_strip_unsupported_schema_keys(v) for v in schema]
    return schema


class OpenAILLMClient(BaseLLMClient):
    """OpenAI Chat Completions client with tool-calling support.

    Also used for Gemini via its OpenAI-compatible endpoint (provider="gemini").
    Constraints stripped for Gemini are compensated server-side: file_id is re-checked by
    storage's ID regex, repair operations come only from the approval store, and unknown
    argument keys are ignored. Args are NOT re-validated against the full #/input schema.
    """

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        url: str = "https://api.openai.com/v1/chat/completions",
        provider: str = "openai",
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.url = url
        self.provider = provider
        self._fallback = DeterministicLLMClient()

    def step(
        self,
        *,
        stage: str,
        context: dict[str, Any],
        tools: list[dict[str, Any]],
    ) -> LLMCallResult:
        openai_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": (
                        _strip_unsupported_schema_keys(t["input_schema"])
                        if self.provider == "gemini"
                        else t["input_schema"]
                    ),
                },
            }
            for t in tools
        ]

        user_prompt = _build_stage_prompt(stage, context)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
        }
        if stage in TOOL_STAGES and openai_tools:
            payload["tools"] = openai_tools
            payload["tool_choice"] = "auto"

        tokens_in = tokens_out = 0
        cost_usd = 0.0
        error_code = "LLM_CALL_FAILED"
        try:
            with httpx.Client(timeout=30.0) as client:
                resp = client.post(
                    self.url,
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()

            usage = data.get("usage") or {}
            tokens_in = int(usage.get("prompt_tokens", 0))
            tokens_out = int(usage.get("completion_tokens", 0))
            cost_usd = _estimate_cost(self.model, tokens_in, tokens_out)
            # From here on the call is billed; a failure is a response-parsing problem.
            error_code = "LLM_RESPONSE_INVALID"

            msg = data["choices"][0]["message"]
            content = msg.get("content") or ""
            tool_calls = msg.get("tool_calls") or []
            if tool_calls:
                fn = tool_calls[0]["function"]
                parsed_args = json.loads(fn.get("arguments") or "{}")
                return LLMCallResult(
                    content=content or f"도구 `{fn['name']}` 호출을 요청합니다.",
                    tool_name=fn["name"],
                    tool_args=parsed_args,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    cost_usd=cost_usd,
                    provider=self.provider,
                    model=self.model,
                )
            return LLMCallResult(
                content=content,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_usd=cost_usd,
                provider=self.provider,
                model=self.model,
            )
        except Exception as exc:
            logger.warning("%s API call failed (%s), falling back to deterministic policy: %s", self.provider, error_code, exc)
            return _fallback_result(
                self._fallback,
                provider=self.provider,
                model=self.model,
                stage=stage,
                context=context,
                tools=tools,
                billed_in=tokens_in,
                billed_out=tokens_out,
                billed_cost=cost_usd,
                error_code=error_code,
            )


class AnthropicLLMClient(BaseLLMClient):
    """Anthropic Messages API client with tool-use support."""

    def __init__(self, api_key: str, model: str) -> None:
        self.api_key = api_key
        self.model = model
        self._fallback = DeterministicLLMClient()

    def step(
        self,
        *,
        stage: str,
        context: dict[str, Any],
        tools: list[dict[str, Any]],
    ) -> LLMCallResult:
        user_prompt = _build_stage_prompt(stage, context)
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 512,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        if stage in TOOL_STAGES and tools:
            payload["tools"] = tools

        tokens_in = tokens_out = 0
        cost_usd = 0.0
        error_code = "LLM_CALL_FAILED"
        try:
            with httpx.Client(timeout=30.0) as client:
                resp = client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={
                        "x-api-key": self.api_key,
                        "anthropic-version": "2023-06-01",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()

            usage = data.get("usage") or {}
            tokens_in = int(usage.get("input_tokens", 0))
            tokens_out = int(usage.get("output_tokens", 0))
            cost_usd = _estimate_cost(self.model, tokens_in, tokens_out)
            error_code = "LLM_RESPONSE_INVALID"

            text_parts: list[str] = []
            tool_name = None
            tool_args = None
            for block in data.get("content", []):
                if block.get("type") == "text":
                    text_parts.append(block.get("text", ""))
                elif block.get("type") == "tool_use" and tool_name is None:
                    tool_name = block.get("name")
                    tool_args = block.get("input", {})

            return LLMCallResult(
                content="\n".join(text_parts).strip() or (f"도구 `{tool_name}` 호출을 요청합니다." if tool_name else ""),
                tool_name=tool_name,
                tool_args=tool_args,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_usd=cost_usd,
                provider="anthropic",
                model=self.model,
            )
        except Exception as exc:
            logger.warning("anthropic API call failed (%s), falling back to deterministic policy: %s", error_code, exc)
            return _fallback_result(
                self._fallback,
                provider="anthropic",
                model=self.model,
                stage=stage,
                context=context,
                tools=tools,
                billed_in=tokens_in,
                billed_out=tokens_out,
                billed_cost=cost_usd,
                error_code=error_code,
            )


# Stages whose LLM call may return a tool call (others are text-only).
TOOL_STAGES = ("plan", "verify_decision", "next_action")


def _build_stage_prompt(stage: str, context: dict[str, Any]) -> str:
    if stage == "plan":
        return (
            f"업로드된 .obj 메시 file_id=`{context['file_id']}`의 결함을 진단해야 합니다. "
            "inspect_mesh 도구를 호출해 지오메트리 진단을 시작하세요."
        )
    if stage == "propose":
        return (
            "inspect_mesh 진단 결과를 분석해 한국어로 복구 순서와 예상 부작용을 요약해 주세요. "
            "repair_mesh는 호출하지 말고 사용자 승인을 요청하세요.\n"
            f"진단 결과 JSON:\n{json.dumps(context.get('inspect_result', {}), ensure_ascii=False)}"
        )
    if stage == "next_action":
        if context.get("can_supplement"):
            choice = (
                "잔여 결함을 해소할 보완 연산이 필요하다고 판단되면 반드시 repair_mesh 도구를 호출해 operations를 제안하세요"
                f"(남은 보완 기회 {context.get('supplement_rounds_left', 0)}회, 호출해도 즉시 실행되지 않고 사용자 승인을 다시 받습니다). "
                "텍스트로 보완 의사를 쓰는 것만으로는 제안이 되지 않으며, 도구를 호출하지 않으면 이 실행은 완료로 처리됩니다. "
                "복구가 충분하거나 보완으로 해결할 수 없다고 판단되면 도구를 호출하지 말고 최종 리포트만 작성하되, "
                "리포트에 추가 복구를 하겠다는 문장은 쓰지 마세요."
            )
        else:
            choice = "더 이상 보완 복구를 제안할 수 없으니 도구를 호출하지 말고 최종 리포트만 작성하세요."
        return (
            "복구본을 원본과 비교한 verify_repair 결과를 관찰하고 다음 행동을 결정하세요. "
            f"{choice} 최종 리포트는 간결한 한국어로, 해소·잔존·신규 결함과 원본 보존 여부를 포함하세요.\n"
            f"검증 결과 JSON:\n{json.dumps(context.get('verify_result', {}), ensure_ascii=False)}"
        )
    if stage == "verify_decision":
        return (
            f"복구가 완료되었습니다. original_id=`{context['original_id']}`, repaired_id=`{context['repaired_id']}`에 대해 "
            "verify_repair 도구를 호출해 복구 전/후 지표를 검증하세요."
        )
    return (
        "최종 검증 결과를 바탕으로 사용자에게 간결한 한국어 완료 리포트를 작성해 주세요.\n"
        f"검증 결과 JSON:\n{json.dumps(context.get('verify_result', {}), ensure_ascii=False)}"
    )


def _gemini_client() -> OpenAILLMClient:
    return OpenAILLMClient(
        config.GEMINI_API_KEY,
        config.GEMINI_MODEL,
        url=config.GEMINI_CHAT_URL,
        provider="gemini",
    )


def get_llm_client() -> BaseLLMClient:
    """Resolve active LLM client from environment variables."""
    provider = config.LLM_PROVIDER
    if provider == "openai" and config.OPENAI_API_KEY:
        return OpenAILLMClient(config.OPENAI_API_KEY, config.OPENAI_MODEL)
    if provider == "anthropic" and config.ANTHROPIC_API_KEY:
        return AnthropicLLMClient(config.ANTHROPIC_API_KEY, config.ANTHROPIC_MODEL)
    if provider == "gemini" and config.GEMINI_API_KEY:
        return _gemini_client()
    if provider == "auto":
        if config.GEMINI_API_KEY:
            return _gemini_client()
        if config.OPENAI_API_KEY:
            return OpenAILLMClient(config.OPENAI_API_KEY, config.OPENAI_MODEL)
        if config.ANTHROPIC_API_KEY:
            return AnthropicLLMClient(config.ANTHROPIC_API_KEY, config.ANTHROPIC_MODEL)
    return DeterministicLLMClient()
