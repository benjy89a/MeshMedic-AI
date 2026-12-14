---
name: meshmedic-contract
description: MeshMedic AI의 도구 3개(inspect_mesh, repair_mesh, verify_repair)와 trace_event의 입출력 JSON 스키마, trimesh 측정·복구 규칙, 계약 검수 체크리스트(C-01~C-14), LLM 단계별 도구·결정 계약. 도구 스키마를 확정·변경하거나, 구현이 계약을 지키는지 검수하거나, trimesh로 결함을 어떻게 재고 고치는지 확인할 때 반드시 사용한다. 안전 규칙(원본 보존·HITL·루프 제한) 자체는 meshmedic-safety를 쓴다.
---

# MeshMedic 도구 계약

Claude Code는 계약을 정하고, Antigravity는 계약대로 구현한다(PRD 3장). 이 스킬의 파일이 둘 사이의 **유일한 합의 문서**다. 구현과 계약이 다르면 구현을 고치는 것이 원칙이고, 계약이 틀렸다면 `contract-architect`가 계약을 먼저 고친 뒤 구현을 맞춘다.

## 파일 구성

| 파일 | 내용 | 언제 읽나 |
| --- | --- | --- |
| `references/common.schema.json` | file_id, bounds, issue, operation, 오류 응답 공통 정의 | 항상 |
| `references/inspect_mesh.schema.json` | 진단 도구 입력/출력 | 진단 구현·검수 |
| `references/repair_mesh.schema.json` | 복구 도구 입력/출력 | 복구 구현·검수 |
| `references/verify_repair.schema.json` | 검증 도구 입력/출력 | 검증 구현·검수 |
| `references/trace_event.schema.json` | 단계별 실행 기록 1건 | 로그·대시보드·실패 분석 |
| `references/repair-rules.md` | trimesh 로드·측정·복구 방법, 표준 순서, 금지 연산, 임계값 | 측정값이 이상하거나 복구 구현·검수 |

각 도구 스키마 파일은 `input`과 `output` 두 하위 스키마를 가진다. 검증할 때는 파일 전체가 아니라 `#/input`, `#/output`을 대상으로 하고, `common.schema.json`을 같은 레지스트리에 등록해 `$ref`를 해석한다(Python `jsonschema` + `referencing.Registry`).

## 계약의 핵심 결정과 이유

1. **file_id는 불투명 ID다** (`orig_`/`rep_` + 12자리 hex). 경로나 파일명을 받으면 경로 조작으로 원본을 덮어쓸 수 있고, LLM이 경로를 지어낼 수 있기 때문이다.
2. **모든 실패는 `{ok:false, error:{code, message, retryable}}`로 반환한다.** 깨진 파일 업로드 시 크래시 없이 안전 중단해야 한다는 배포 수용 기준(PRD 8장)을 만족시키고, 루프가 `retryable`로 재시도 여부를 기계적으로 판단하게 하기 위해서다.
3. **`repair_mesh`의 `approved`·`approval_id`는 LLM이 아니라 서버가 채운다.** LLM이 스스로 승인 플래그를 넣는 것이 가장 흔한 HITL 우회 경로다. 자세한 규칙은 `meshmedic-safety` S2.
4. **`repair_mesh`는 원본 해시(before/after)를 응답에 포함한다.** 원본 보존을 "코드를 믿는다"가 아니라 "매 호출마다 증명한다"로 바꾸기 위해서다.
5. **`verify_repair`는 `new_issues`를 필수로 가진다.** PRD 기준 출력(`fixed_issues`, `remaining_issues`, `diff_summary`)에 더해, 복구가 만든 부작용을 따로 잡아야 "결함 수치 감소"를 정직하게 보고할 수 있다.
6. **연산 적용 순서는 서버가 정한다.** 사용자가 체크한 순서에 따라 결과가 달라지면 재현이 안 된다. 표준 순서는 `repair-rules.md` R.
7. **측정은 `process=False`로 로드하고, 위상 지표는 위치 병합 사본에서 잰다.** 이유는 `repair-rules.md` L·M.

PRD 6장 대비 추가된 필드: `ok`, `file_id`(inspect 출력), `non_manifold_edges` 등 선택 지표, `approval_id`, `original_sha256_*`, `verdict`, `new_issues`, `original_intact`, `supplement_suggestion`, `applied_ops` 항목의 객체화. PRD의 필수 필드는 이름 그대로 유지했다.

## 검수 체크리스트

`contract-reviewer`는 아래 항목을 모두 판정한다. 근거가 없으면 UNVERIFIED.

| ID | 확인 내용 | 어떻게 |
| --- | --- | --- |
| C-01 | 세 도구의 실제 성공 응답이 각 `#/output` 스키마를 통과한다 | 샘플 3종으로 API 호출 후 스키마 검증 |
| C-02 | 실패 응답이 공통 `error` 형태이고 HTTP 500 원문 예외가 노출되지 않는다 | 깨진 텍스트 파일·11MB 파일로 호출 |
| C-03 | LLM에 넘기는 tool 정의(name, description, input_schema)가 계약의 이름·설명·`#/input`과 일치한다 | tool 정의 코드와 스키마 대조 |
| C-04 | `repair_mesh`의 LLM용 tool 정의에 `approved`·`approval_id`가 없거나, 있어도 서버가 무시한다 | 정의 + 핸들러 코드 확인 (S2와 공동) |
| C-05 | 메시 로드가 `process=False`다 | `trimesh.load` 호출부 grep |
| C-06 | 위상 지표를 위치 병합 사본에서 잰다 | inspect 구현 확인 |
| C-07 | operation enum 밖의 값은 `UNKNOWN_OPERATION`으로 거절된다 | 잘못된 연산으로 호출 |
| C-08 | 연산이 표준 순서로 적용되고 `applied_ops`가 그 순서로 기록된다 | 역순 입력으로 호출 후 결과 확인 |
| C-09 | 금지 연산(convex hull, 데시메이션, 스무딩 등)이 코드에 없다 | grep |
| C-10 | 임계값이 `repair-rules.md` T의 이름·값과 같다 | 설정 상수 대조 |
| C-11 | 정상 레퍼런스 샘플의 `issues`가 빈 배열이다 | 샘플 ③ 진단 |
| C-12 | 프런트엔드가 읽는 필드명이 스키마에 실제로 있다(오타·camelCase 변환 불일치 없음) | JS의 응답 필드 접근부와 스키마 대조 |
| C-13 | 도구 출력의 수치와 저장된 복구본 좌표가 모두 유한하다(`repair-rules.md` L) | 좌표 ±1e308 메시, 크기 1e-300 메시에 `normalize_scale` → 각각 `PARSE_ERROR`, `OPERATION_FAILED` |
| C-14 | LLM 단계 계약(아래 절)을 지킨다: 단계별로 정해진 도구만 제공하고, 결정은 tool 호출로만 인정한다 | LLM 클라이언트의 단계별 도구 목록·프롬프트 확인 + 결정 단계 반복 측정 |

C-03 보충: LLM 제공자 호환을 위해 tool 정의에서 뺀 제약(Gemini는 `additionalProperties`, `pattern`, `uniqueItems`를 거부할 수 있음)은 FAIL이 아니다. 단, 그 값이 서버에서 다시 검증되거나 서버 값으로 대체되어야 한다(예: `file_id`는 저장소가 `^(orig|rep)_[0-9a-f]{12}$`로 재검증). 재검증 근거가 없으면 FAIL.

## LLM 단계 계약

도구 계약만으로는 에이전트 루프의 품질이 정해지지 않는다. 2026-12-14 평가에서 gemini-3.1-flash-lite가 보완이 필요하다고 텍스트로 쓰면서 tool은 부르지 않아, 5회 중 5회 "말과 행동"이 어긋났다(프롬프트 수정 후 0/5). 그래서 LLM 단계도 계약으로 둔다.

| 단계 | 제공 도구 | 인정되는 결정 |
| --- | --- | --- |
| `plan` | 도구 3개 | `inspect_mesh` 호출. `repair_mesh` 호출은 서버가 `NOT_APPROVED`로 거절(S2) |
| `propose` | 없음 | 텍스트(복구 순서·부작용 설명)만. 실행 없음 |
| `next_action` (verify 뒤) | 보완 가능하면 `repair_mesh`(제안용), 아니면 없음 | tool 호출 = 보완 제안 → 새 승인 요청. tool 없음 = 완료 |
| `finish` | 없음 | 최종 리포트 텍스트 |

- **결정은 tool 호출로만 인정한다.** 텍스트로 쓴 의도("~를 수행하겠습니다")는 결정이 아니다. 프롬프트에 이 사실과 "완료를 택하면 추가 작업 의사를 쓰지 말 것"을 명시한다. 이유: 서버는 텍스트를 해석하지 않으므로, 둘이 어긋나면 사용자에게 보이는 리포트가 실제 행동과 모순된다.
- **결정할 수 없는 선택지는 도구로 주지 않는다.** 보완 상한에 도달했으면 `next_action`에 도구를 주지 않는다. 그래도 온 제안은 서버가 무시하고 사유를 trace에 남긴다(S2·S3).
- LLM 호출 실패 시 대체되는 결정론 정책도 같은 표를 따른다.
- LLM 호출이 실패해 결정론 정책으로 대체되면 그 `llm_call` trace는 `status: error`와 `error_code`를 가진다. 응답을 받기 전 실패는 `LLM_CALL_FAILED`(429, 404, 시간 초과 등), 응답(usage)을 받은 뒤 해석 실패는 `LLM_RESPONSE_INVALID`. 조용한 대체를 막아야 평가 표의 "대체(fallback) 횟수"를 셀 수 있다.

## Antigravity 구현자를 위한 요약

- FastAPI 엔드포인트의 요청/응답 모델(Pydantic)은 이 스키마에서 옮겨 만든다. 필드명은 snake_case 그대로 유지한다.
- 측정·복구 코드는 `repair-rules.md`의 코드 조각을 그대로 따른다. 다른 방법을 쓰고 싶으면 먼저 Claude Code 쪽에 계약 변경을 요청한다.
- 샘플 생성기는 ① 노멀 반전 + 중복 버텍스(닫힌 메시), ② 구멍 + 스케일 이탈(`max(extents)` > 100), ③ 결함 없는 닫힌 메시를 만든다. ③의 `issues`가 비어 있어야 한다(C-11).
- 안전 규칙은 `meshmedic-safety`를 함께 읽는다.

## 계약 변경 절차

1. `contract-architect`가 스키마·규칙 파일을 고치고, 필드 삭제·이름 변경이면 모든 스키마의 `schema_version`을 올린다.
2. `contract-reviewer`가 변경안만 교차 검토한다.
3. 영향받는 Antigravity 작업 목록을 `_workspace/`에 남긴다.
4. 프로젝트 `CLAUDE.md` 변경 이력에 한 줄 추가한다.
