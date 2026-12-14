# MeshMedic AI

## 하네스: MeshMedic 계약·검수

**목표:** 도구 3개의 계약과 안전 규칙(원본 보존·HITL 승인·루프 제한)을 정하고, Antigravity 구현물을 그 기준으로 검수하며, 실패 로그로 규칙을 진화시킨다. 구현(웹·Three.js·Docker·trimesh 도구 코드)은 Antigravity가 맡는다(PRD.md 3장).

**호출 조건:** 도구 스키마 확정·변경, 구현 검수, 안전 규칙 검사, 테스트 실패 로그 분석을 요청받으면 `meshmedic-review` 스킬을 사용한다. 실패 원인을 규칙에 반영하는 회고는 `harness:evolve`를 사용한다. 단순 질문에는 직접 답해도 된다.

**변경 이력:**
| 날짜 | 변경 내용 | 대상 | 사유 |
| --- | --- | --- | --- |
| 2026-12-14 | Harness v2로 처음 구성 (계약 schema_version 1.0.0) | 전체 | PRD 3장 혼합 개발 전략 |
