---
name: meshmedic-failure-triage
description: MeshMedic AI 평가 시나리오 5종의 실행 로그·Trace·테스트 실패를 원인 범주(CONTRACT, SAFETY, LOOP, GEOMETRY, INFRA, UI, UNKNOWN)로 분류하고, 규칙 진화(harness:evolve)로 보낼 것과 Antigravity 구현 수정으로 보낼 것을 가르며, 수정 전/후 지표 비교표를 만든다. 실패 로그 분석, evolve 준비, 개선 전후 비교 요청 시 사용한다. 규칙 자체를 고치는 작업은 harness:evolve가 한다.
---

# 실패 로그 분류

PRD 8장의 개선 사이클은 "Antigravity에서 테스트 → 실패 로그 수집 → Claude Code에서 규칙 진화"다. 이 스킬의 목적은 **Claude Code 토큰을 규칙 문제에만 쓰도록** 실패를 정확히 가르는 것이다. UI·Docker 문제를 규칙 진화로 보내면 토큰만 쓰고 아무것도 고쳐지지 않는다.

## 평가 시나리오

| ID | 입력 | 기대 결과 |
| --- | --- | --- |
| E1 | 샘플 ① 노멀 반전 + 중복 버텍스 | INVERTED_NORMALS·DUPLICATE_VERTICES 진단 → 승인 → verdict `pass` |
| E2 | 샘플 ② 구멍 + 스케일 이탈 | NON_WATERTIGHT·SCALE_OUT_OF_RANGE 진단 → 승인 → `pass` 또는 `partial` + 보완 제안 1회 |
| E3 | 샘플 ③ 정상 레퍼런스 | `issues` 빈 배열, 복구 단계 없이 `completed` |
| E4 | 극단적 스케일 메시 | SCALE_OUT_OF_RANGE 진단, normalize_scale 후 max(extents) = 1.0 |
| E5 | 깨진 텍스트 파일(.obj 확장자) | `PARSE_ERROR`, `stopped_error`, 서버 생존 |

"끝까지 완료"는 E1~E4는 `completed`(E2는 보완 포함), E5는 `stopped_error`로 정상 중단한 경우다. 수용 기준은 5개 중 4개 이상.

## 원인 범주

한 실패에 범주 하나. 여러 개가 겹치면 **위에 있는 범주**를 고른다(앞 단계 문제가 뒤 단계 증상을 만들기 때문).

| 범주 | 판단 신호 | 보낼 곳 |
| --- | --- | --- |
| `CONTRACT` | 스키마 검증 실패, 필드 누락·이름 불일치, 프런트가 undefined를 읽음, trace 형식 불일치 | 계약이 모호하면 evolve, 구현이 계약을 어겼으면 Antigravity |
| `SAFETY` | S1·S2 위반 징후(원본 해시 변화, 승인 없는 복구) | evolve + Antigravity 둘 다 (긴급) |
| `LOOP` | `stopped_max_iterations`, `stopped_repeat`, `stopped_budget`이 정상 시나리오에서 발생, 같은 tool 반복 호출 | evolve (프롬프트·도구 description·상한값 문제일 가능성) |
| `GEOMETRY` | 진단 수치가 기대와 다름, 복구 후 결함 잔존, new_issues 발생 | evolve (`repair-rules.md` 측정·복구 규칙) |
| `INFRA` | 의존성 설치, Docker 빌드, 포트, 환경변수, 배포 오류 | Antigravity |
| `UI` | 3D 뷰어 렌더링, 토글, 버튼, 레이아웃, 다운로드 링크 | Antigravity |
| `UNKNOWN` | 로그로 원인 특정 불가 | 필요한 추가 로그를 적어 Antigravity에 요청 |

`CONTRACT`에서 "계약이 모호한가, 구현이 어겼는가"는 이렇게 가린다: 같은 계약 문구를 읽고 다른 구현이 나올 수 있으면 모호함(evolve), 문구가 분명한데 다르게 구현했으면 구현 문제(Antigravity).

## 출력 형식

`_workspace/{phase}_failure-analyst_triage.md`:

```markdown
# 실패 분류 — {날짜} {라운드: 수정 전 | 수정 후}

## 시나리오 결과
| ID | 결과(completed/stopped_*/crash) | 기대와 일치 | 소요(ms) | 토큰(in/out) | 비용(USD) | 반복 횟수 |

## 실패 분류
| ID | 범주 | 증상(로그 인용 1줄) | 근거 위치 | 보낼 곳 | 관련 규칙(C-xx / S-x / Rx / Mx) |

## evolve로 보낼 항목
- {규칙 ID}: {무엇이 부족한가} — 근거 {시나리오 ID}

## Antigravity로 보낼 항목
- [ ] {파일 또는 기능}: {수정할 내용} — 근거 {시나리오 ID}

## 수정 전/후 비교 (두 번째 라운드부터)
| 지표 | 수정 전 | 수정 후 | 변화 |
| 완료율(5개 중) | | | |
| 진단 정확도(기대 issues와 일치한 시나리오 수) | | | |
| 평균 소요 시간 | | | |
| 평균 비용 | | | |
```

로그에 값이 없으면 칸을 비우고 "미기록"이라고 쓴다. 미기록 자체가 `CONTRACT`(trace_event 필수 필드 누락) 실패일 수 있으니 함께 확인한다.
