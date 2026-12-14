---
name: meshmedic-review
description: MeshMedic AI 하네스 오케스트레이터. Claude Code 쪽 작업(도구 계약 확정·변경, Antigravity 구현물 검수, 테스트 실패 로그 분석 후 evolve 준비)을 에이전트 팀에 배분한다. "계약 확정", "스키마 변경", "구현 검수", "안전 규칙 검사", "Antigravity 결과 리뷰", "실패 로그 분석", "모델 비교", "세팅 비교", "다시 검수", "이전 결과 바탕으로 재검수", "검수만 다시", "고친 거 재검수" 요청 시 사용한다. 웹·Three.js·Docker 구현 자체는 하지 않는다(Antigravity 담당).
---

# MeshMedic 리뷰 오케스트레이터

PRD 3장의 분업을 따른다: **Claude Code는 설계·검수·규칙 진화**, 구현과 시각적 디버깅은 Antigravity. 산하 에이전트는 구현 코드(.py, .js, .html, Dockerfile, compose)를 만들거나 고치지 않는다. 기본적으로 고칠 내용은 Antigravity 작업 목록으로 넘긴다.

**예외: 사용자가 Claude Code에 직접 수정을 맡긴 경우.** 메인 세션이 고칠 수 있다(2026-12-14 실제 운영에서 S3-c·S3-g 수정, 스레드풀 이전, 에이전트 루프 보강을 이렇게 처리했다). 이때도 **고친 쪽이 스스로 통과를 선언하지 않는다.** 수정이 건드린 규칙의 검수자(복구·승인·루프 경로면 `safety-auditor`, 도구 입출력·tool 정의면 `contract-reviewer`)를 다시 호출해 판정을 받는다. 이유: 수정한 쪽은 자기 가설로 테스트를 짜기 쉬워, 공격 경로를 놓친다. 실제로 루프 수정 뒤 재검수에서 형식 오류 인자 경로가 새로 발견됐다.

## 팀 구성

| 에이전트 | 모델 | 역할 | 사용 스킬 |
| --- | --- | --- | --- |
| `contract-architect` | opus | 도구 스키마·복구 규칙 작성/변경 | meshmedic-contract |
| `contract-reviewer` | opus | 계약 준수 검수(C-01~C-14), 계약 변경안 교차 검토 | meshmedic-contract |
| `safety-auditor` | opus | 안전 규칙 S1~S3 감사 | meshmedic-safety |
| `failure-analyst` | sonnet | 시나리오 E1~E6 실패 분류, 전후·세팅 비교 | meshmedic-failure-triage |

**실행 모드: 서브에이전트 위임.** 각 검수는 결과를 한 번 받으면 되고 검수자끼리 대화할 필요가 없다. 작업 수가 작아(최대 4건) 워크플로가 주는 이득보다 사용자 동의 비용이 크다. 병렬 호출은 한 메시지에 묶는다.

## 0단계: 요청 분류와 기존 결과 확인

1. 요청을 다음 중 하나로 분류한다. 애매하면 사용자에게 묻는다.
   - **A. 계약 확정·변경**: 스키마, 복구 연산, 임계값을 바꾸는 요청
   - **B. 구현 검수**: Antigravity가 만든 코드를 검사하는 요청
   - **C. 실패 로그 분석**: 테스트 결과·로그를 주며 원인 분석·evolve 준비를 요청
   - **D. 세팅 비교**: 모델·프롬프트·배포 환경을 바꿨을 때 성능 차이를 재 달라는 요청
2. `_workspace/`를 확인한다.
   - 없으면 새로 만들고 처음부터 실행한다.
   - 있고 "다시", "~만 다시" 같은 부분 재실행 요청이면 해당 에이전트만 다시 호출하고, 이전 보고서를 프롬프트에 넘겨 바뀐 항목만 갱신하게 한다.
   - 있고 새 라운드(새 구현·새 로그)이면 기존 디렉터리를 `_workspace_{YYYYMMDD_HHMM}/`으로 옮긴 뒤 새로 시작한다. 단 C 흐름의 두 번째 라운드는 이전 triage를 "수정 전" 기준으로 읽어야 하므로 옮긴 경로를 `failure-analyst`에 알려준다.

`{phase}` 번호: A=01, B=02, C=03, D=04. 같은 흐름을 같은 `_workspace/`에서 다시 돌리면(예: 수정 후 재검수) 라운드를 붙인다: `02r2_safety-auditor_report.md`. 다른 흐름 번호를 빌려 쓰지 않는다(2026-12-14 B 흐름 재검수를 `03_`으로 저장해 C 흐름 산출물과 헷갈린 적이 있다).

## A. 계약 확정·변경 (생성·검증)

**실행 모드: 서브에이전트 위임, 순차**

1. `contract-architect` 호출 → 스키마·규칙 수정, `_workspace/01_contract-architect_change.md` 작성.
2. `contract-reviewer` 호출(교차 검토 모드) → change 파일과 수정된 스키마만 검토.
3. FAIL 항목이 있으면 그 항목만 `contract-architect`에 다시 맡긴다. **최대 2회**. 그래도 FAIL이면 멈추고 남은 쟁점을 사용자에게 보고한다(오케스트레이터 자체도 무한루프를 만들지 않는다).
4. 통과하면 프로젝트 `CLAUDE.md` 변경 이력에 한 줄 추가하고, Antigravity가 고쳐야 할 목록을 사용자에게 보여 준다.

## B. 구현 검수 (병렬 검수 → 종합)

**실행 모드: 서브에이전트 위임, 병렬 2건**

1. 검수 범위(경로, 변경된 모듈)를 정한다. 지정이 없으면 프로젝트 루트의 구현 코드 전체.
2. 한 메시지에서 `contract-reviewer`와 `safety-auditor`를 동시에 호출한다. 프롬프트에 범위, 실행 검사 가능 여부(서버 실행 중인지, 샘플 파일 위치), 아래 「검수 보고 형식」을 넣는다.
   - 실행 검사는 `LLM_PROVIDER=deterministic`으로 고정하라고 적는다(`tests/conftest.py`와 같은 방식). 실제 API로 감사하면 한도(429)와 비결정성 때문에 같은 코드에 다른 판정이 나온다.
   - 보고서를 **파일로 쓰라고 지시하지 않는다.** 검수자는 읽기 전용(Write 없음)이라 반환 메시지로만 돌려준다. 저장은 3번에서 오케스트레이터가 한다.
   - 부분 재검수(수정 후)라면 바뀐 diff 범위와 확인할 질문을 구체적으로 준다. 전체 재검수보다 공격 시나리오를 더 깊게 판다.
3. 반환된 보고서를 각각 `_workspace/02_contract-reviewer_report.md`, `_workspace/02_safety-auditor_report.md`로 저장한다.
4. 두 보고서의 「다른 검수자에게 넘길 관찰」을 교차 확인한다. 상대가 놓친 항목이면 종합 보고서에 반영한다.
5. `_workspace/02_review_summary.md`를 작성한다:
   - **종합 판정** (위에서부터 먼저 해당하는 것):
     1. S 항목 중 FAIL이 하나라도 있으면 `REJECT`
     2. C 항목 중 FAIL이 있으면 `CHANGES_REQUESTED`
     3. S 항목 중 UNVERIFIED가 있으면 `INCOMPLETE` (안전은 확인되지 않으면 통과로 보지 않는다)
     4. 나머지는 `ACCEPT`. C 항목 UNVERIFIED가 있으면 개수를 판정 옆에 적는다.
   - **Antigravity 작업 목록**: FAIL 항목별 체크박스(파일:줄, 기대 동작, 근거 규칙 ID). Antigravity에 그대로 붙여 넣을 수 있게 쓴다.
   - **규칙 보완 제안**: 검수자가 규칙 문구의 공백을 지적한 항목. evolve 후보.

## C. 실패 로그 분석 (분류 → 라우팅)

**실행 모드: 서브에이전트 위임, 단일**

1. `failure-analyst` 호출 → `_workspace/03_failure-analyst_triage.md`.
2. 「evolve로 보낼 항목」이 있으면 사용자에게 `harness:evolve` 실행을 제안한다. 직접 규칙을 고치지 않는다.
3. 「Antigravity로 보낼 항목」은 체크리스트 그대로 사용자에게 전달한다.
4. SAFETY 범주가 하나라도 있으면 B 흐름의 `safety-auditor` 실행도 함께 제안한다.

## D. 세팅 비교 (모델·프롬프트·배포 환경)

**실행 모드: 메인 세션이 직접 실행 → `failure-analyst`가 분류**

1. `meshmedic-failure-triage`「측정 방법」대로 `scripts/eval_settings.py`를 세팅마다 돌려 `_workspace/eval/{세팅}.json`에 저장한다. 실제 API를 쓰는 측정은 하나씩 차례로 돌린다.
2. LLM 판단이 걸린 차이는 `scripts/eval_decision.py`로 5회 이상 반복한다.
3. `failure-analyst`에 결과 경로를 넘겨 세팅 비교표와 실패 분류를 받는다. LOOP 범주(말과 행동 불일치 등)는 evolve 후보로 올린다.

## 검수 보고 형식

검수자 두 명이 같은 형식으로 반환한다.

```markdown
# {contract-reviewer | safety-auditor} 보고서 — {날짜}
검수 범위: {경로}
실행 검사: {가능 | 불가 — 이유}
사용 가능 도구: {실제로 쓸 수 있었던 도구}

## 판정
| ID | 판정 | 근거(파일:줄 또는 실행 결과 요약) | 수정 제안 |
| C-01 / S1-a ... | PASS / PASS(정적) / FAIL / UNVERIFIED | | |

## 다른 검수자에게 넘길 관찰
- ...

## 규칙 보완 제안
- {규칙 ID}: {현재 문구가 다루지 못하는 상황}

## 권고
- ...
```

## 데이터 전달

- 에이전트 → 오케스트레이터: 반환 메시지(검수자), 파일(`contract-architect`, `failure-analyst`)
- 중간 산출물: `_workspace/{phase}_{agent}_{artifact}.md`. 사후 확인용으로 지우지 않는다.
- 최종 산출물: 계약 파일은 `.claude/skills/meshmedic-contract/`, 검수 결과는 `_workspace/02_review_summary.md`.

## 오류 처리

- 에이전트가 실패하면 한 번 다시 호출한다. 또 실패하면 해당 결과 없이 진행하고 종합 보고서에 "누락: {에이전트}"를 적는다.
- 사용량 한도, 인증 만료, 권한 거부는 재시도하지 않는다. 부분 산출물을 열어 진행 범위를 확인해 기록하고 사용자에게 보고한다.
- 검수자가 멈춰 판정이 비면 오케스트레이터가 추측해 채우지 않는다. 해당 항목은 UNVERIFIED.
- 두 검수자의 판정이 충돌하면 지우지 말고 둘 다 남기고, 더 엄격한 판정으로 종합한다.
- 검수 대상 코드가 아직 없으면 B를 실행하지 않고 "Antigravity 구현 후 실행"이라고 알린다.

## 테스트 시나리오

**정상 흐름 (B)** — 사용자: "Antigravity에서 repair 엔드포인트 만들었어. 검수해줘."
→ 0단계에서 B로 분류, `_workspace/` 없음 → 생성 → 두 검수자 병렬 호출 → 보고서 2개 저장 → S2-a FAIL(LLM이 approved를 넘김) 발견 → 종합 판정 `REJECT`, Antigravity 작업 목록에 "repair 핸들러가 승인 저장소에서 approved를 읽도록 수정" 체크박스.

**정상 흐름 (A)** — 사용자: "fill_holes로 안 메워지는 큰 구멍 때문에 보완 루프가 매번 돌아. 계약 좀 손봐줘."
→ A로 분류 → `contract-architect`가 `NON_WATERTIGHT`의 boundary_edges 임계값에 따라 보완 제안을 막는 규칙 추가안 작성 → `contract-reviewer` 교차 검토 → 통과 → CLAUDE.md 변경 이력 추가.

**수정 후 재검수 흐름 (B, 부분)** — 사용자가 "그냥 너가 고쳐줘"라고 해서 메인 세션이 에이전트 루프를 고침.
→ 메인 세션이 수정과 자체 테스트를 마친 뒤, `safety-auditor`만 부분 재검수로 호출(diff 범위 + "LLM 출력만으로 repair가 실행되는가" 등 질문 목록, deterministic 고정, 파일 저장 지시 없음) → 반환 보고서를 `_workspace/02r3_safety-auditor_report.md`로 저장 → 권고 중 바로 고칠 것은 반영하고 회귀 테스트 추가 → 규칙 공백은 evolve 후보로 남김.

**오류 흐름** — 사용자: "로그 분석해줘" 했지만 로그 경로가 없음.
→ C로 분류 → `failure-analyst`가 기본 경로를 찾다가 실패, 찾아본 경로 목록을 반환 → 오케스트레이터는 재시도하지 않고(같은 입력이면 결과가 같음) 사용자에게 로그 위치를 묻는다.

**오류 흐름** — 검수 중 `safety-auditor`가 한도 초과로 중단.
→ 재시도하지 않음 → `contract-reviewer` 결과만으로 종합하되 S1~S3 전부 UNVERIFIED, 종합 판정 `INCOMPLETE` → "안전 감사 누락, 한도 해제 후 `safety-auditor`만 다시" 안내.
