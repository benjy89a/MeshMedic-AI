# MeshMedic AI

## 하네스: MeshMedic 계약·검수

**목표:** 도구 3개의 계약과 안전 규칙(원본 보존·HITL 승인·루프 제한)을 정하고, Antigravity 구현물을 그 기준으로 검수하며, 실패 로그로 규칙을 진화시킨다. 구현(웹·Three.js·Docker·trimesh 도구 코드)은 Antigravity가 맡는다(PRD.md 3장).

**호출 조건:** 도구 스키마 확정·변경, 구현 검수, 안전 규칙 검사, 테스트 실패 로그 분석을 요청받으면 `meshmedic-review` 스킬을 사용한다. 실패 원인을 규칙에 반영하는 회고는 `harness:evolve`를 사용한다. 단순 질문에는 직접 답해도 된다.

**변경 이력:**
| 날짜 | 변경 내용 | 대상 | 사유 |
| --- | --- | --- | --- |
| 2026-12-14 | Harness v2로 처음 구성 (계약 schema_version 1.0.0) | 전체 | PRD 3장 혼합 개발 전략 |
| 2026-12-14 | 로드·복구 결과의 수치 유한성 규칙, C-13 추가 | skills/meshmedic-contract (repair-rules L) | 좌표 1e308 메시에서 HTTP 500(S3-g FAIL), 작은 메시 정규화로 inf 복구본 저장 |
| 2026-12-14 | LLM 단계 계약(단계별 제공 도구, 결정은 tool 호출로만 인정), C-14, C-03 보충(제공자 호환으로 뺀 제약은 서버 재검증) | skills/meshmedic-contract | E6에서 LLM이 텍스트로만 보완 의사를 밝혀 말과 행동이 5/5 불일치 → 프롬프트 수정 후 0/5 |
| 2026-12-14 | S2-h(동시 승인), S2-i(next_action 제안은 승인 요청으로만), 제안 범위 명시 | skills/meshmedic-safety | 스레드풀 이전으로 동시 승인 경로가 생김, 루프 재검수의 규칙 보완 제안 |
| 2026-12-14 | S3-i(청구 기준 비용·배포 모델 가격표), S3-j(조용한 대체 금지), S3-k(LLM 출력 오류가 성공한 복구를 무효화 금지), S3-l(실행 중 응답성), 감사 시 deterministic 고정 | skills/meshmedic-safety, agents/safety-auditor | S3-c FAIL, 가격표 누락, 형식 오류 인자로 INTERNAL_ERROR, Render 헬스 체크 실패로 502 |
| 2026-12-14 | E6 추가, 측정 방법(세팅 하나씩, 판단 지표 5회 반복, fallback 별도 집계), LOOP·INFRA 신호 확장, 세팅 비교표 | skills/meshmedic-failure-triage, agents/failure-analyst | gemini-2.5-flash가 404로 15/15 대체였는데 완료율은 5/5로 보여 오판할 뻔함 |
| 2026-12-14 | 사용자가 맡기면 메인 세션이 수정 가능하되 해당 검수자 재검수 필수, D 흐름(세팅 비교), 재검수 라운드 이름(`02r{N}_`), 검수자에게 파일 저장 지시 금지 | skills/meshmedic-review | 실제 운영에서 Claude Code가 수정을 맡음, 재검수에서 새 경로 발견, 읽기 전용 검수자에게 파일 저장을 시켜 실패 |
