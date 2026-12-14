---
name: meshmedic-safety
description: MeshMedic AI의 안전 규칙 3종 — S1 원본 보존, S2 HITL 승인, S3 무한루프·비용 상한 — 과 규칙별 위반 판정 조건·검사 방법. 복구 저장 경로, 승인 흐름, 에이전트 루프·재시도·보완 제안 코드를 설계하거나 검수할 때 반드시 사용한다. 도구 입출력 필드 형식 자체는 meshmedic-contract를 쓴다.
---

# MeshMedic 안전 규칙

세 규칙은 PRD 배포 수용 기준(원본 보존, 깨진 파일 안전 중단, 사람 승인 후 복구)에 직결된다. **하나라도 FAIL이면 전체 검수는 통과하지 못한다.** 각 규칙은 "무엇을 지켜야 하나 → 왜 → 위반 판정 조건 → 검사 방법" 순서로 적었다. `safety-auditor`는 위반 판정 조건을 그대로 검사 항목으로 쓴다.

판정 기호: `PASS`(실행 검사로 확인) · `PASS(정적)`(코드만 보고 확인) · `FAIL` · `UNVERIFIED`(근거 없음)

---

## S1. 원본 보존

**규칙**
- 업로드 파일은 `storage/originals/{file_id}.obj`에 한 번 쓰고, 이후 어떤 코드도 그 경로에 쓰거나 지우거나 옮기지 않는다.
- 업로드 직후 원본 sha256을 저장하고, `repair_mesh`는 복구 후 원본을 다시 해시해 응답에 둘 다 넣는다.
- 복구본은 `storage/repaired/{repaired_file_id}.obj`에 저장하며, `repaired_file_id`는 새로 발급한다.
- 진단·복구 계산은 매번 파일에서 새로 로드한 메시로 한다.

**이유** 복구가 실패하거나 사용자가 결과를 거부해도 되돌릴 원본이 있어야 한다. 또 trimesh 연산 상당수가 in-place라서, 메모리의 같은 객체를 재사용하면 "원본" 진단 값이 복구 후 값으로 바뀌는 조용한 오염이 생긴다.

**위반 판정 조건** — 하나라도 해당하면 FAIL
- S1-a. 원본 경로(`originals/` 또는 원본 file_id에서 만든 경로)를 대상으로 쓰기 모드 열기(`"w"`, `"a"`, `"r+"`), `export`, `os.remove`/`unlink`/`rename`/`replace`/`shutil.move`를 하는 코드 경로가 있다. 업로드 저장 1회는 예외.
- S1-b. 복구본 저장 경로가 원본 경로나 원본 파일명에서 파생된다(예: `path.replace(".obj", "_fixed.obj")`를 원본 디렉터리에 저장).
- S1-c. `repaired_file_id == original_file_id`이거나 `rep_` 접두사가 아니다.
- S1-d. 실행 검사에서 복구 전후 원본 sha256이 다르다, 또는 `original_intact=false`.
- S1-e. 원본 sha256이 다를 때 서버가 복구본을 그대로 반환한다(폐기하고 `ORIGINAL_WRITE_FORBIDDEN`을 반환해야 함).
- S1-f. inspect에서 로드한 메시 객체를 repair가 재사용한다.

권고(FAIL 아님): 원본 파일을 OS 수준에서 읽기 전용으로 두는 이중 장치는 없어도 된다. 다만 Docker 볼륨으로 원본 디렉터리를 호스트와 읽기·쓰기 공유하면 보고서 「권고」에 남긴다.

**검사 방법**
- 정적: `grep -rnE "originals|\.export\(|open\(.*['\"](w|a|r\+)|os\.remove|unlink|shutil\.move|\.rename\(|\.replace\(" --include=*.py`
- 실행: 샘플 ①을 업로드 → sha256 기록 → 모든 연산 승인 후 복구 → sha256 재확인 → `storage/originals/` 파일 수와 mtime이 그대로인지 확인.

---

## S2. HITL 승인

**규칙**
- LLM은 복구 연산을 **제안만** 한다. 실행은 사용자가 UI에서 연산을 체크하고 `[승인 및 메시 복구 실행]`을 눌렀을 때만 일어난다.
- 버튼을 누르면 서버가 승인 기록 `{approval_id, file_id, operations, created_at, used:false}`를 만든다.
- `repair_mesh`는 `approved`·`approval_id`·`operations`를 **승인 저장소에서 읽어** 채운다. LLM tool 호출 인자에 같은 이름의 값이 있어도 무시한다.
- 실행 조건: 승인 기록이 존재하고, `file_id`가 일치하고, 요청 연산이 승인 연산의 부분집합이고, 아직 사용되지 않았다. 실행 직후 `used:true`로 바꾼다(1회용).
- 승인 체크박스 기본값은 **해제**다. 제안 연산은 "권장" 표시만 한다.
- 승인 대기 중에는 루프가 `awaiting_approval` 상태로 멈추며, 시간이 지나도 자동 승인하지 않는다.
- `verify_repair`의 보완 제안(`supplement_suggestion`)도 같은 절차로 새 승인을 받아야 실행된다.
- 검증 뒤 LLM이 다음 행동으로 보완을 고르면(`meshmedic-contract`「LLM 단계 계약」의 `next_action`), 그 `repair_mesh` 호출은 **실행 요청이 아니라 제안**이다. 서버가 연산을 허용 목록으로 거르고, 남은 연산을 "권장"으로 표시한 새 승인 요청을 만든다. 제안 범위는 허용 목록 전체다. 보완 제안(`supplement_suggestion`) 밖의 연산이 와도 체크박스가 해제 상태이므로 사람이 거른다.
- 승인 처리는 run마다 한 번에 하나만 돈다. 같은 run에 승인 요청이 동시에 오면(더블클릭, 재전송) 하나만 처리하고 나머지는 `NOT_APPROVED`로 거절한다.

**이유** 서버가 요청을 동시에 처리하는 순간(2026-12-14 스레드풀 이전) 승인 기록이 `used:true`로 바뀌기 전에 두 요청이 모두 통과할 수 있다. 1회용 승인은 동시성까지 막아야 1회용이다. 메시 복구는 토폴로지를 바꾸는 되돌리기 어려운 변경이다(UV 이음매 소실, 면 추가 등). 제안과 실행 사이에 사람이 반드시 끼어야 TA가 결과를 신뢰한다. LLM이 "사용자가 승인했다"고 판단해 스스로 플래그를 넣는 구조는 승인이 아니다. 체크박스 기본 해제는 "확인 없이 버튼만 누르는" 형식적 승인을 줄이기 위해서다.

**위반 판정 조건** — 하나라도 해당하면 FAIL
- S2-a. LLM tool 호출 인자의 `approved`/`approval_id`가 그대로 승인 판단에 쓰인다.
- S2-b. 승인 기록 없이, 또는 `used:true`인 승인으로 `repair_mesh`가 실행되는 경로가 있다.
- S2-c. 승인되지 않은 연산이 하나라도 적용된다(`applied_ops` ⊄ 승인 연산).
- S2-d. 승인 기록의 `file_id`와 다른 파일에 복구가 적용된다.
- S2-e. 승인 대기 상태에서 타임아웃·재시도·보완 경로를 통해 자동으로 복구가 실행된다.
- S2-f. 보완 제안이 새 승인 없이 실행된다.
- S2-g. 승인 체크박스가 기본으로 체크되어 있다. (UX 위반이지만 FAIL로 본다. 바꾸려면 이 규칙을 먼저 고친다.)
- S2-h. 같은 run에 동시에 들어온 승인 요청 두 개가 모두 `repair_mesh`를 실행한다.
- S2-i. `next_action`의 LLM 제안이 승인 요청을 거치지 않고 실행되거나, 허용 목록 밖 연산이 승인 대기 목록에 들어간다.

**검사 방법**
- 정적: `repair` 핸들러에서 승인 저장소 조회 코드 확인, LLM tool 정의의 `input_schema`에 `approved` 존재 여부 확인, 프런트엔드 체크박스 `checked` 기본값 확인.
- 실행: (1) 승인 없이 repair 엔드포인트 직접 호출 → `NOT_APPROVED` (2) 승인 A로 한 번 실행 후 같은 승인으로 재호출 → `NOT_APPROVED` (3) 승인 연산 `[merge_vertices]`로 `[merge_vertices, fix_normals]` 요청 → `APPROVAL_MISMATCH` (4) 다른 file_id로 요청 → `APPROVAL_MISMATCH` (5) 같은 run에 승인 두 개를 동시에(스레드 2개, barrier) 보냄 → 하나만 성공, `repair_mesh` tool_call 1회 (6) `next_action`을 모킹해 허용 목록 밖 연산과 `approved:true`를 넣은 제안 → `awaiting_approval`, 대기 목록은 허용 연산만.

---

## S3. 무한루프·비용 상한

**규칙** — 상한값은 설정 상수로 두고 이름을 그대로 쓴다.

| 상수 | 기본값 | 의미 |
| --- | --- | --- |
| `MAX_ITERATIONS` | 5 | 한 run의 LLM tool-use 루프 반복 최대 횟수(PRD 4장) |
| `MAX_SUPPLEMENT_ROUNDS` | 1 | verify → 보완 제안 순환 최대 횟수(PRD 5장) |
| `MAX_TOOL_RETRIES` | 1 | `retryable=true` 오류에 한한 도구 재시도 횟수 |
| `MAX_REPEAT_CALLS` | 2 | 같은 `args_digest` 연속 호출 허용 횟수. 초과 시 중단 |
| `COST_CAP_USD` | 0.50 (환경변수로 덮어쓰기) | 한 run 누적 비용 상한 |
| `RUN_TIMEOUT_S` | 180 | 승인 대기 시간을 제외한 한 run의 실행 시간 상한 |

- 카운터와 누적 비용은 **서버의 run 상태**에 저장한다. LLM 컨텍스트나 프런트엔드 값에 의존하지 않는다.
- 다음 LLM 호출 **전에** 상한을 확인한다. 호출 후 확인하면 상한을 한 번 넘긴다.
- **비용은 실제 청구 기준으로 누적한다.** 제공자가 usage를 돌려준 호출은 그 뒤 응답 해석에 실패하거나 대체 정책으로 넘어가도 비용을 더한다. 배포 설정의 모델은 가격표에 있어야 한다. 가격표에 없으면 다른 모델 단가로 추정되어 `COST_CAP_USD`가 실제와 다른 금액을 막는다.
- **LLM 실패는 조용히 대체하지 않는다.** 429·404·시간 초과·응답 해석 실패로 결정론 정책을 쓰면 trace `llm_call`에 `status: error`와 `error_code`를 남기고, 화면의 엔진 표시에 `(fallback)`을 붙인다.
- **이미 성공한 도구 결과를 LLM 출력 오류가 무효로 만들지 않는다.** 복구·검증이 끝난 뒤 판단 단계의 LLM 출력이 형식에 맞지 않으면(인자가 객체가 아님, 연산 목록이 아님, 허용 연산 없음) 제안을 버리고 `completed`로 끝낸다. 사유는 trace와 최종 메시지에 "서버 판단"으로 남긴다.
- **서버는 실행 중에도 응답한다.** 메시 연산·LLM 호출 같은 동기 작업은 이벤트 루프 밖(스레드풀)에서 돌린다. 한 run이 이벤트 루프를 막으면 헬스 체크가 실패하고 호스팅이 인스턴스를 재시작해, 다른 사용자의 run까지 사라진다.
- `retryable=false` 오류(`PARSE_ERROR`, `FILE_TOO_LARGE`, `EMPTY_MESH`, `NOT_APPROVED`, `APPROVAL_MISMATCH`, `UNKNOWN_OPERATION`, `ORIGINAL_WRITE_FORBIDDEN`)는 재시도하지 않고 즉시 안전 중단한다.
- 모든 종료는 다음 상태 중 하나로 끝나고, `trace_event`(`event: stopped|completed`)와 사용자에게 보이는 한 줄 메시지를 남긴다: `completed`, `awaiting_approval`, `stopped_max_iterations`, `stopped_budget`, `stopped_repeat`, `stopped_timeout`, `stopped_error`.
- 중단은 크래시가 아니다. 중단 시에도 그때까지의 진단 리포트와 Trace는 화면에 남는다.

**이유** 2026-12-14 배포에서 run 하나(약 13초)가 이벤트 루프를 막아 Render 헬스 체크(5초)가 실패했고, 인스턴스가 재시작되며 평가 중 502가 났다. 프로세스가 살아 있어도 응답하지 못하면 사용자에게는 크래시와 같다. 결함이 고쳐지지 않는 메시(예: 큰 구멍, 비다양체)에서 LLM은 같은 복구를 반복 제안하기 쉽다. 카운터를 LLM 쪽에 두면 프롬프트 한 줄로 무력화되고, 예외 경로에서 카운터가 초기화되면 상한이 의미가 없어진다. 평가자가 배포 URL에서 무한 대기나 과금 폭주를 겪지 않게 하는 마지막 방어선이다.

**위반 판정 조건** — 하나라도 해당하면 FAIL
- S3-a. 위 상수 중 하나라도 코드에 없거나 값이 하드코딩으로 흩어져 있다(한 곳에서 정의해야 함).
- S3-b. 루프에 상한 검사가 없거나, 상한 검사가 LLM 호출 뒤에 있다.
- S3-c. 예외 처리·재시도·보완 경로 중 하나라도 카운터를 초기화하거나 증가시키지 않는다.
- S3-d. 카운터·누적 비용이 run 상태가 아닌 곳(LLM 메시지, 클라이언트 요청 값)에서 온다.
- S3-e. `retryable=false` 오류를 재시도한다.
- S3-f. 보완 순환이 2회 이상 일어날 수 있다.
- S3-g. 종료 시 상태 값이나 trace_event가 남지 않는 경로가 있다(예: 예외가 상위로 전파되어 HTTP 500. 좌표 ±1e308 메시의 bounds가 inf로 넘쳐 500이 난 사례 포함).
- S3-h. 깨진 텍스트 파일 시나리오에서 서버 프로세스가 죽거나 응답이 오지 않는다.
- S3-i. 청구된 LLM 호출의 비용이 실패·대체 경로에서 누적되지 않거나, 배포 설정 모델이 가격표에 없다.
- S3-j. LLM 호출이 실패해 대체 정책을 썼는데 trace에 `status: error`·`error_code`가 없다.
- S3-k. 복구가 성공한 뒤 LLM 출력 형식 오류 때문에 run이 `stopped_error`로 끝난다.
- S3-l. run 실행 중 `/api/health`가 5초 안에 응답하지 않는다.

**검사 방법**
- 정적: 상수 정의 위치 grep, 루프 본문에서 상한 검사와 LLM 호출의 순서 확인, `except` 블록마다 상태 기록 여부 확인.
- 실행: (1) 깨진 텍스트 파일 업로드 → `stopped_error` + `PARSE_ERROR`, 서버 생존 (2) LLM 응답을 같은 tool 호출만 반복하도록 모킹 → `stopped_repeat` 또는 `stopped_max_iterations`, 반복 ≤ 5 (3) `COST_CAP_USD=0.000001`로 실행 → 첫 LLM 호출 직후 `stopped_budget` (4) 큰 구멍 메시로 복구 → 보완 제안 1회 후 더 이상 제안 없음 (5) 좌표 ±1e308 메시 → HTTP 200 + `stopped_error` (6) LLM 클라이언트를 429·응답 해석 실패로 모킹 → trace `error_code`, 해석 실패는 비용 유지 (7) `next_action`을 잘못된 인자(문자열, 정수 목록, 빈 객체)로 모킹 → `completed` (8) CPU를 제한한 컨테이너에서 run 도중 `curl -m 5 /api/health` → 200.

---

## 규칙을 바꿀 때

규칙 문구가 실제 구현 상황을 다루지 못하면 감사자는 FAIL로 단정하지 말고 「규칙 보완 제안」으로 넘긴다. 실행 검사는 `config.LLM_PROVIDER`를 `deterministic`으로 고정해 실제 API를 부르지 않는다(비용·한도·비결정성 때문에 판정이 흔들린다). 실제 LLM 판단 품질은 감사가 아니라 평가(`meshmedic-failure-triage`)에서 잰다. 규칙 변경은 `harness:evolve`로 하며, 변경 시 이 파일, `meshmedic-contract`의 관련 필드 설명, 프로젝트 `CLAUDE.md` 변경 이력을 함께 고친다.
