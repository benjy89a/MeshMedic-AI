# MeshMedic AI — 3D 메시 지오메트리 자동 진단·복구 에이전트

게임·VFX 파이프라인의 `.obj` 메시에서 결함(뒤집힌 노멀, 중복 버텍스, 구멍, 스케일·원점 이탈)을 찾아냅니다. 사람이 승인한 연산만 적용해 **원본을 건드리지 않고 사본으로 복구**하고, 복구본을 다시 검증하는 LLM 에이전트입니다.

- **배포 URL:** https://meshmedic-ai.onrender.com
  - 무료 플랜이라 15분 동안 접속이 없으면 서버가 잠듭니다. 첫 접속에 50초 정도 걸릴 수 있습니다.
- **기획 문서:** [PRD.md](PRD.md)
- **사용법:** 3D 툴 없이 상단의 **원클릭 샘플** 버튼 3개로 진단 → 승인 → 복구 → 재검증 흐름을 확인할 수 있습니다.

### 결과물 캡처

| 진단 → 승인 대기 (HITL) | 승인 후 복구·재검증 완료 |
| --- | --- |
| ![진단 후 승인 대기](docs/images/02_awaiting_approval.png) | ![복구와 재검증 완료](docs/images/03_repaired.png) |
| 체크박스는 기본 해제, 권장 연산에만 `권장` 표시. 오른쪽에 Trace와 토큰·비용 메트릭 | 원본 sha256 유지(PASS), 전/후 지표 비교, LLM 최종 리포트 |

| 원본 (주황 = 뒤집힌 면) | 복구본 | LLM이 검증 결과를 보고 보완을 제안 → 재승인 대기 |
| --- | --- | --- |
| ![원본](docs/images/04_original_view.png) | ![복구본](docs/images/05_repaired_view.png) | ![보완 제안](docs/images/06_supplement_proposal.png) |

---

## 1. 문제, 타겟 유저, 워크플로

| 항목 | 내용 |
| --- | --- |
| 문제 | 외주나 다른 툴에서 넘어온 `.obj`의 결함을 DCC 툴로 하나씩 열어 확인하고 손으로 고치는 반복 작업 |
| 1차 유저 | 게임사 TA, 3D 모델러. 엔진에 임포트하기 전에 결함을 1차로 자동 검수·복구 |
| 2차 유저 | 과제 평가자. 3D 툴 없이 배포 URL과 원클릭 샘플로 에이전트 루프와 승인 흐름을 확인 |
| 결과물 | 진단 리포트, 승인 후 복구한 새 `.obj`(원본 보존), Three.js 원본/복구본 비교 뷰어, Trace·시간·토큰·비용 대시보드 |

```mermaid
flowchart LR
    U([사용자: .obj 업로드 / 샘플]) --> P[1 계획<br/>LLM]
    P -->|tool call| I[2 inspect_mesh<br/>읽기 전용]
    I -->|관찰| A[3 복구 계획 제안<br/>LLM]
    A --> H{{4 HITL 승인<br/>체크박스 기본 해제}}
    H -->|승인된 연산만| R[5 repair_mesh<br/>사본만 생성]
    R --> V[6 verify_repair<br/>원본과 비교]
    V -->|관찰| D{LLM이 다음 행동 결정}
    D -->|완료| F([7 최종 리포트·다운로드])
    D -->|보완 제안<br/>최대 1회| H
```

자세한 단계별 주체와 처리 내용은 [PRD.md 5장](PRD.md)에 있습니다.

## 2. 도구 연결: 스키마, 실패 처리, 권한

| 도구 | 권한 | 입력 → 출력 | 실패 처리 |
| --- | --- | --- | --- |
| `inspect_mesh` | 읽기 전용 | `{file_id}` → `{vertices, faces, is_watertight, duplicate_vertices, inverted_normals, bounds, issues[]}` | 파싱 실패, 10MB 초과, 수치 오버플로는 `PARSE_ERROR` 등을 `retryable=false`로 돌려주고 안전 중단 |
| `repair_mesh` | 사본 생성 전용 | `{file_id, operations[]}` → `{repaired_file_id, applied_ops[]}` | 서버에 저장된 1회용 승인 기록이 없으면 `NOT_APPROVED`. 허용 목록 밖 연산은 `UNKNOWN_OPERATION`. 좌표가 유한하지 않으면 저장하지 않음 |
| `verify_repair` | 읽기 전용 | `{original_id, repaired_id}` → `{verdict, fixed_issues[], remaining_issues[], new_issues[], diff_summary, original_intact}` | 원본 sha256이 그대로인지 확인. 잔여 결함이 있으면 보완 연산을 **제안만** 함(실행하지 않음) |

- **계약 파일:** JSON Schema draft 2020-12 형식입니다. [.claude/skills/meshmedic-contract/references/](.claude/skills/meshmedic-contract/references/)에 도구별 `*.schema.json`, 공통 오류 형식, trace 이벤트 스키마가 있습니다. [tests/test_contracts.py](tests/test_contracts.py)가 실제 응답을 이 스키마로 검증합니다.
- **공통 오류 형식:** `{ok:false, error:{code, message, retryable}}`. 재시도할 수 있는 오류만 1회 재시도하고, 나머지는 바로 안전 중단합니다.
- **권한 최소화:**
  - LLM은 `repair_mesh`를 호출해도 실행할 수 없습니다. 실행 권한은 사용자가 승인할 때 서버가 만드는 1회용 `approval_id`에만 있습니다.
  - LLM이 보낸 `approved`나 `approval_id` 값은 서버가 버립니다.
  - 원본 파일은 저장한 뒤 읽기만 합니다.

## 3. 에이전트 루프: 상태 관리와 종료 조건

[app/agent.py](app/agent.py)의 `AgentOrchestrator`는 **계획 → 도구 호출 → 결과 관찰 → 다음 행동** 순서로 진행합니다.

- **계획:** LLM이 tool call로 `inspect_mesh`를 고릅니다. 승인 전에 `repair_mesh`를 부르면 서버가 거절하고 루프가 계속됩니다.
- **관찰 → 제안:** LLM이 진단 JSON을 읽고 복구 순서와 부작용을 설명합니다. 그다음 실행을 멈추고 사람의 승인을 기다립니다.
- **관찰 → 다음 행동:** 복구와 검증이 끝나면 LLM이 `verify_repair` 결과를 보고 다음 행동을 직접 고릅니다.
  - 그대로 **완료**하고 최종 리포트를 씁니다.
  - 또는 `repair_mesh` 호출로 **보완 연산을 제안**합니다. 이 제안은 실행되지 않고 새 승인 요청으로 바뀝니다. 서버는 허용 목록과 보완 상한을 계속 적용합니다.
  - 관련 테스트: [tests/test_agent_loop.py](tests/test_agent_loop.py)
- **상태:** 실행마다 `RunState`가 상태(`running` / `awaiting_approval` / `completed` / `stopped_*`), 반복 횟수, 보완 횟수, 토큰, 비용, 진단·복구·검증 결과, 승인 대기 연산을 들고 다닙니다. 승인 버튼을 누르면 같은 실행이 이어서 재개됩니다.

| 종료 조건 | 값 | 넘으면 |
| --- | --- | --- |
| LLM 반복 횟수 | 5회 (`MAX_ITERATIONS`) | `stopped_max_iterations` |
| 같은 도구·같은 인자 연속 호출 | 2회 (`MAX_REPEAT_CALLS`) | `stopped_repeat` |
| 보완 복구 제안 | 1회 (`MAX_SUPPLEMENT_ROUNDS`) | 더 제안하지 않고 완료 |
| 도구 재시도 | 1회, 재시도 가능한 오류만 | `stopped_error` |
| 누적 비용 | $0.50 (`COST_CAP_USD`) | `stopped_budget` |
| 실행 시간 | 180초 (`RUN_TIMEOUT_S`, 승인 대기 시간 제외) | `stopped_timeout` |

## 4. 사람 개입과 관찰 가능성

- **승인 지점:** 진단 리포트 아래에 연산별 체크박스가 있습니다. 각 체크박스에는 부작용 설명과 권장 표시가 붙고, **기본값은 모두 해제**입니다. 사용자가 고른 연산만 `[승인 및 메시 복구 실행]`으로 적용됩니다. 보완 제안도 새로 승인해야 실행됩니다.
- **실행 로그:** 오른쪽 Trace 패널에 단계, 이벤트(`llm_call`, `tool_call`, `tool_result`, `retry`, `approval_requested` 등), 도구, 소요 시간, 누적 비용, 오류 코드가 쌓입니다. 같은 내용이 서버의 `logs/{run_id}.jsonl`에도 저장됩니다.
- **메트릭:** 총 소요 시간, 입력·출력 토큰, 예상 비용(상한 대비), 반복 횟수, 사용한 LLM 엔진을 보여 줍니다. LLM 호출이 실패해 대체 정책을 쓰면 엔진 이름에 `(fallback)`이 붙고 Trace에 `error`로 남습니다.

## 5. 평가

평가 데이터는 [scripts/eval_settings.py](scripts/eval_settings.py)와 [scripts/eval_decision.py](scripts/eval_decision.py)로 측정했습니다(2026-12-14). 두 스크립트는 웹 UI와 같은 API 경로로 실행합니다.

### 5-1. 시나리오와 수용 기준

| # | 시나리오 | 사람이 승인한 연산 | 기대 결과 |
| --- | --- | --- | --- |
| E1 | 바니: 노멀 반전 + 중복 버텍스 | merge_vertices, fix_normals | 완료, verdict PASS, 원본 보존 |
| E2 | 바니: 구멍 + 스케일 이탈 | fill_holes, normalize_scale | 완료, PASS, 최대 크기 1.0 |
| E3 | 바니: 정상 레퍼런스 | (승인 없음) | 결함 0건, 복구 없이 완료 |
| E4 | 극단적 스케일 메시 | normalize_scale | 완료, PASS |
| E5 | 깨진 텍스트 파일 | (승인 없음) | 크래시 없이 `stopped_error`(PARSE_ERROR) |
| E6 | 자동으로 못 메우는 큰 구멍 | fill_holes | 1차 복구 후 잔여 결함 → **LLM이 다음 행동을 판단** |

**배포 수용 기준(PRD 8장):**
- 기준: 5개 중 4개 이상 완료, 깨진 파일은 안전 중단, 원본 보존과 결함 감소
- 결과: **배포 URL에서 E1~E5 5/5 통과**(gemini-3.1-flash-lite, 5개 전체 약 50초). 로컬 pytest는 37개가 모두 통과했습니다.

### 5-2. 세팅 변화에 따른 성능 차이

LLM 세팅만 바꾸고 E1~E6을 같은 조건으로 돌렸습니다. 비용은 E1~E5 실행당 평균이고, 시간은 승인까지 포함한 실행 1회의 벽시계 시간입니다.

| 세팅 | E1~E5 완료 | E6 다음 행동 판단 | LLM 호출 / 대체(fallback) | 실행당 비용 | 평균 시간 (최대) |
| --- | --- | --- | --- | --- | --- |
| 결정론 정책 (LLM 없음, 기준선) | 5/5 | 보완 제안 (규칙대로) | 15 / 0 | $0 (API 호출 없음) | 0.3초 (1.2) |
| **gemini-3.1-flash-lite, 프롬프트 수정 후 (배포 세팅)** | **5/5** | **보완 제안 (도구 호출)** | 15 / 0 | **$0.0010** | 4.9초 (7.7) |
| gemini-3.1-flash-lite, 프롬프트 수정 전 | 5/5 | 완료 처리. 단 리포트에는 "보완하겠다"고 씀 (불일치) | 15 / 0 | $0.0010 | 4.0초 (6.8) |
| gemini-3.5-flash (상위 모델) | 5/5 | 보완 제안 | 15 / **2** (30초 시간 초과) | $0.0071 (약 7배) | 30.1초 (59.6) |
| gemini-2.5-flash (이 키로는 404) | 5/5 | 보완 제안 (대체 정책이 결정) | 15 / **15** | $0 | 0.9초 (2.0) |

**E6 판단 반복 측정 (gemini-3.1-flash-lite, 5회씩):**

| 프롬프트 | 도구 호출로 보완 제안 | 말과 행동 불일치 |
| --- | --- | --- |
| 수정 전 | 0/5 | **5/5**: 텍스트로만 "fill_holes를 수행하고자 합니다"라고 쓰고 도구는 부르지 않음 |
| 수정 후 | **5/5** | **0/5** |

**배포 환경 비교 (같은 코드):**

| 세팅 | E1~E5 | 실행 중 헬스 체크 응답 |
| --- | --- | --- |
| Render, 스레드풀 적용 전 | E3에서 502(인스턴스 재시작) | 6~8초 (Render 기준 5초 초과) |
| Render, 스레드풀 적용 후 | 5/5 | 0.3초 |

**해석:**
- **완료율은 모든 세팅에서 같습니다.** 도구 실행과 안전 규칙은 서버 코드가 맡고, LLM이 실패해도 대체 정책이 이어받기 때문입니다.
- **차이는 판단의 질, 비용, 시간에서 납니다.**
  - 상위 모델(3.5-flash)은 이 작업에서는 결과가 같은데, 비용은 약 7배이고 시간 초과도 생겼습니다. 그래서 배포 세팅은 flash-lite로 정했습니다.
  - 가장 큰 개선은 모델 교체가 아니라 다음 행동 단계의 프롬프트였습니다. "제안하려면 반드시 도구를 호출하라. 텍스트만으로는 제안이 아니다"라는 문장 하나로 불일치가 5/5에서 0/5로 줄었습니다.

### 5-3. 실패 사례와 대응

| # | 실패 사례 | 발견 경로 | 원인 | 대응 | 수정 후 |
| --- | --- | --- | --- | --- | --- |
| 1 | 좌표가 1e308인 메시 업로드 시 HTTP 500 | 하네스 1차 안전 검수(S3-g FAIL) | 바운딩 박스 계산이 inf로 넘침 | 로드 직후 유한성 검사 → `PARSE_ERROR` | 200 + `stopped_error`, 크래시 없음 |
| 2 | LLM 응답 파싱 실패 시 이미 청구된 비용 누락 | 하네스 1차 안전 검수(S3-c FAIL) | 대체 정책으로 넘어가며 usage를 버림 | 청구된 토큰·비용 유지, `(fallback)` 표시, trace `error` | 비용 상한이 실제 청구액 기준으로 동작 |
| 3 | 아주 작은 메시에 스케일 정규화 시 inf 좌표 복구본 저장 | 2차 검수 관찰 | 0에 가까운 크기로 나눔 | 저장 전 유한성 검사 → `OPERATION_FAILED` | 잘못된 파일을 저장하지 않음 |
| 4 | 배포 서버에서 평가 중 502 | 배포 URL에서 E1~E5 재확인 | 동기 연산이 이벤트 루프를 막아 헬스 체크가 시간 초과 → Render가 재시작 | 무거운 엔드포인트를 스레드풀로 이동 | 5/5, 헬스 체크 0.3초 |
| 5 | 같은 실행에 승인이 동시에 두 번 들어올 수 있음(더블클릭) | 4번 수정의 부작용 검토 | 스레드풀로 요청이 동시에 처리됨 | 실행별 승인 처리 잠금 | 복구 1회만 실행, 두 번째는 `NOT_APPROVED`(테스트로 고정) |
| 6 | LLM이 말로는 보완하겠다고 하고 도구는 안 부름 | 세팅 비교(E6) | 텍스트 응답만으로 끝낼 수 있는 프롬프트 | 다음 행동 프롬프트에 도구 호출 의무와 "완료면 추가 복구 문장 금지"를 명시 | 불일치 5/5 → 0/5 |
| 7 | LLM이 형식이 잘못된 보완 제안을 보내면 성공한 복구가 `INTERNAL_ERROR`로 끝남 | 하네스 3차 안전 검수(공격 시나리오 19종) | 인자 타입 미검사 | 타입 검사 후 완료 처리, "서버 판단"으로 출처 표시 | 회귀 테스트 5종 통과 |
| 8 | Gemini 429(분당 한도), 404(모델 없음), 30초 시간 초과 | 로컬·세팅 비교 | 외부 API 한도와 가용성 | 대체 정책으로 이어서 진행, 엔진에 `(fallback)` 표시, Trace에 오류 코드 | 모든 경우 크래시 없이 완료 |
| 9 | flash-lite 비용이 실제와 다르게 계산됨 | 하네스 2차 검수 권고 | 가격표에 모델이 없어 기본 단가 사용 | 공식 단가 추가(3.1-flash-lite, 3.5-flash) | 비용 상한이 실제 단가 기준 |

검수 원문은 하네스 산출물 폴더(`_workspace/`, 저장소 제외)에 있습니다. 요약은 6장에 있습니다.

## 6. 배포와 확장 시도

- **배포:**
  - Docker 이미지를 Render에 [render.yaml](render.yaml) 블루프린트로 배포했습니다. API 키는 Render 환경변수로만 넣습니다.
  - 512MB 메모리, CPU 0.1개 제약 컨테이너로 로컬에서 먼저 확인했습니다.
  - 배포 URL에서 수용 기준(E1~E5)을 다시 확인했습니다(5장).
- **자동 트리거:** 푸시와 PR마다 [GitHub Actions](.github/workflows/tests.yml)가 계약·안전·시나리오 테스트를 자동으로 실행합니다. Render도 `main` 브랜치에서 배포합니다.
- **멀티 에이전트 검수 하네스 (Claude Code):**
  - [PRD 3장](PRD.md)의 혼합 개발 전략에 따라 역할을 나눴습니다. 구현은 Antigravity가 맡고, 계약·검수·규칙 진화는 Claude Code 하네스가 맡습니다.

  | 에이전트 | 역할 | 모델 |
  | --- | --- | --- |
  | contract-architect | 도구 3개의 JSON Schema 계약과 trimesh 복구 규칙 설계 | opus |
  | contract-reviewer | 구현이 계약(C-01~C-12)을 지키는지 읽기 전용으로 검수 | opus |
  | safety-auditor | S1 원본 보존, S2 HITL, S3 루프·비용 상한을 정적 검사와 공격 시나리오로 감사 | opus |
  | failure-analyst | 실행 로그·Trace를 원인 범주로 분류하고 개선 전후 비교표 작성 | sonnet |

  - 오케스트레이터 스킬 [meshmedic-review](.claude/skills/meshmedic-review/SKILL.md)가 이 에이전트들을 병렬로 부르고, 판정을 REJECT → CHANGES_REQUESTED → ACCEPT 순서로 종합합니다.
  - **실제 효과:**
    - 1차 검수가 REJECT를 내며 실패 사례 1·2를 찾았고, 수정 후 2차 검수에서 ACCEPT를 받았습니다.
    - 에이전트 루프를 바꾼 뒤 3차 안전 검수가 공격 시나리오 19종을 직접 실행해 ACCEPT를 냈고, 그때 나온 권고로 실패 사례 7을 고쳤습니다.
    - **개선 사이클을 한 번 끝까지 돌렸습니다(PRD 8장).** 위 실패 사례 1~9를 `/harness:evolve`로 회고했습니다.
      - 사례마다 규칙 하나를 덧붙이지 않고, 원인을 6개 원리로 묶어 규칙으로 반영했습니다. 예: "수치는 로드와 저장 시점 모두 유한해야 한다", "LLM의 결정은 tool 호출로만 인정한다", "LLM 실패는 조용히 대체하지 않는다".
      - 안전 규칙 S2-h·S2-i·S3-i~S3-l, 계약 체크리스트 C-13·C-14, 평가 시나리오 E6, 세팅 비교 흐름이 이렇게 추가됐습니다.
      - 새 규칙 11개 중 10개는 기존 테스트로 바로 검증되고, 나머지 1개(실행 중 응답성)는 배포 URL에서 수동으로 확인했습니다.
      - 변경 내용과 이유는 [CLAUDE.md](CLAUDE.md) 변경 이력에 있습니다.
- **아직 하지 않은 것:** 도구 3개를 외부 에이전트에 MCP 서버로 노출하는 작업은 하지 않았습니다. 도구가 이미 JSON Schema 계약으로 분리돼 있어 다음 확장 후보입니다.

## 7. 로컬 실행

```powershell
uv venv; uv pip install -r requirements.txt
copy .env.example .env   # GEMINI_API_KEY를 넣으면 Gemini, 비워 두면 결정론 정책으로 동작
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

```powershell
docker compose up --build   # http://localhost:8000
```

```powershell
.venv\Scripts\python -m pytest -q   # 테스트는 항상 결정론 정책으로 실행되며 실제 API를 호출하지 않음
```

## 8. 저장소 구조

| 경로 | 내용 |
| --- | --- |
| `app/agent.py` | 에이전트 루프, HITL 일시정지, S3 상한 |
| `app/mesh_tools.py` | 도구 3개(trimesh + numpy) |
| `app/llm_client.py` | Gemini(OpenAI 호환), OpenAI, Anthropic, 결정론 정책 클라이언트 |
| `app/approval.py`, `app/storage.py`, `app/trace.py` | 1회용 승인 저장소, 원본 보존 저장소(sha256), Trace 로거 |
| `static/` | 단일 페이지 UI(Three.js 뷰어, 승인 패널, Trace 패널) |
| `tests/` | 계약, 안전 규칙, 시나리오, 에이전트 루프 테스트 (37개) |
| `scripts/eval_settings.py`, `scripts/eval_decision.py` | 세팅별 평가, E6 판단 반복 측정(5장 표의 출처) |
| `docs/images/` | 결과물 캡처 ([scripts/capture_screens.py](scripts/capture_screens.py)로 생성) |
| `.claude/agents/`, `.claude/skills/` | 계약·검수 하네스(6장) |

## 출처

- Stanford Bunny: Stanford Computer Graphics Laboratory, [The Stanford 3D Scanning Repository](https://graphics.stanford.edu/data/3Dscanrep/). 원클릭 샘플용으로 구멍을 막고 8,000면으로 줄였습니다([scripts/build_bunny_asset.py](scripts/build_bunny_asset.py)).
