# PRD: 3D 메시 지오메트리 자동 분석 및 복구 에이전트 (MeshMedic AI) — 혼합 개발형

## 1. 문제 정의 (Problem Statement)
* **반복 업무:** 게임·VFX 파이프라인에서 넘어온 `.obj` 메시 파일에는 뒤집힌 노멀, 중복 버텍스, 구멍(Non-watertight), 비다양체 엣지, 스케일·원점 이탈 등 결함이 빈번하다. 이를 DCC 툴로 매번 열어 확인하고 수동 복구하는 반복 공수를 자동화한다.
* **입력 (Input):**
  * 실제 3D 메시 파일(`.obj`) 업로드
  * 비전공자·평가자 테스트용 **원클릭 결함 샘플 `.obj` 3종** (Stanford Bunny를 백엔드 Python으로 변형해 생성: ① 노멀 반전+중복 버텍스, ② 구멍+스케일 이탈, ③ 정상 레퍼런스)
* **결과물 (Output):**
  1. `trimesh` + `numpy` 기반 **지오메트리 결함 진단 리포트**
  2. 사람 승인(HITL) 후 파이썬으로 실제 복구한 **신규 `.obj` 파일** (원본 보존, 전/후 수치 비교)
  3. 웹 내 **Three.js 3D 프리뷰어** (원본/복구본 토글)
  4. 단계별 실행 추적 로그(Trace), 소요 시간, 토큰 및 예상 비용 대시보드

## 2. 타겟 유저 (Target Users)
* **1차 유저:** 게임사 TA 및 3D 모델러 (엔진 임포트 전 메시 결함 1차 자동 검수·복구)
* **2차 유저 (과제 평가자):** 3D 툴 없이 배포 URL에 접속해 원클릭 샘플로 에이전트 루프, 승인 흐름, 복구 결과를 확인하는 사용자

## 3. 도구 분업 전략 (Claude Code + Antigravity 혼합 운영)
Claude Code 토큰을 아끼기 위해 **고차원 설계·규칙 관리**와 **반복 구현·시각적 디버깅**을 명확히 분리한다.

| 담당 도구 | 역할 및 작업 범위 | 토큰 절약 포인트 |
| :--- | :--- | :--- |
| **Claude Code** (`revfactory/harness`) | 1. `하네스 구성해줘`로 `.claude/agents/`, `.claude/skills/` 팀 및 검수 규칙 생성<br>2. 도구 입출력 스키마(Contract) 및 `trimesh` 핵심 복구 규칙 확정<br>3. 테스트 실패 로그 기반 `/harness:evolve`로 규칙 개선 및 회고 | UI·CSS·Docker 반복 수정에 토큰을 쓰지 않고, **설계·검수·규칙 진화**에만 집중 |
| **Antigravity** | 1. Python 가상환경(`uv`/`venv`), FastAPI 서버, `Dockerfile` 스캐폴딩<br>2. `trimesh`/`numpy` 도구 구현 및 샘플 `.obj` 생성 스크립트 작성<br>3. HTML/JS + Three.js 3D 뷰어, HITL 승인 UI, Trace 대시보드 구현 및 시각적 디버깅<br>4. 로컬 실행·Docker 빌드·배포 오류 수정 | 코드 생성량이 많고 반복 수정이 잦은 **웹/UI/인프라 구현**을 전담 |

## 4. 기술 스택 및 실행 환경
* **Python 환경:** Python 3.11+ (`uv` 또는 `venv` 가상환경, `requirements.txt` 관리)
* **백엔드 & 3D 연산:** FastAPI + `trimesh` + `numpy` + `scipy`
* **에이전트 루프:** LLM Tool-Use 루프 (최대 반복 5회, 비용 상한 설정, 단계별 상태 저장). LLM은 Gemini(`gemini-3.1-flash-lite`, OpenAI 호환 엔드포인트)를 쓰고, 키가 없거나 호출이 실패하면 결정론 정책으로 대체한다
* **프론트엔드:** 단일 HTML/JS (FastAPI Static 서빙) + CDN Three.js
* **컨테이너 & 배포:** `Dockerfile` + `docker-compose.yml` → Render(`render.yaml`)로 https://meshmedic-ai.onrender.com 배포 (API 키는 환경변수 관리). 푸시마다 GitHub Actions로 테스트 자동 실행

## 5. 워크플로 설계 (Agentic Workflow)

| 단계 | 수행 주체 | 핵심 역할 및 처리 내용 |
| :--- | :--- | :--- |
| **1. 트리거 & 계획** | **에이전트 (Planner)** | `.obj` 파일 형식·용량 확인 후 지오메트리 검사 순서 수립 |
| **2. 지오메트리 분석** | **도구 1 (`inspect_mesh`)** | `trimesh`/`numpy`로 버텍스·페이스 수, 노멀, 중복 버텍스, watertight 여부, 바운딩 박스 추출 |
| **3. 복구 계획 제안** | **에이전트 (Analyst)** | 결함 수치 기반 복구 순서와 예상 부작용(토폴로지 변경 등) 정리 |
| **4. 사람 개입 (HITL)** | **사용자 (Human)** | 진단 리포트 확인 후 **적용할 복구 옵션을 체크·승인** (`[승인 및 메시 복구 실행]`) |
| **5. 실제 메시 복구** | **도구 2 (`repair_mesh`)** | 승인된 연산만 순서대로 적용해 신규 `.obj` 생성 (원본 덮어쓰기 금지) |
| **6. 사후 재검증 루프** | **도구 3 (`verify_repair`)** | 복구 전/후 지표 비교 및 결함 해소 검증. 이어서 **에이전트가 검증 결과를 관찰해 다음 행동(완료 또는 보완 제안)을 결정**한다. 보완 제안은 실행되지 않고 새 HITL 승인으로 넘어간다 *(최대 1회)* |
| **7. 최종 출력 & 기록** | **시스템 (Logger)** | 복구 `.obj` 다운로드, 3D 뷰어 갱신, 전체 Trace·시간·토큰·비용 로그 표시 |

## 6. 도구 연결 및 안전 규칙 (Tooling & Safety)

| 도구명 | 설명 (Description) | 입력 → 출력 스키마 | 권한 및 실패 처리 |
| :--- | :--- | :--- | :--- |
| **`inspect_mesh`** | `.obj` 메시의 지오메트리 결함(노멀, 중복 버텍스, 구멍, 스케일)을 진단할 때 사용 | `{ file_id }` → `{ vertices, faces, is_watertight, duplicate_vertices, inverted_normals, bounds, issues[] }` | **읽기 전용.** 파싱 실패·10MB 초과 시 에러 반환 후 안전 중단 |
| **`repair_mesh`** | 사용자 승인 후 실제 `.obj` 메시를 복구해 사본으로 저장할 때 사용 | `{ file_id, operations[] }` → `{ repaired_file_id, applied_ops[] }` | **사본 생성 전용.** 사용자 승인 시 서버가 발급한 1회용 `approval_id` 필수(LLM이 보낸 `approved` 값은 무시). 원본 수정/삭제 금지 |
| **`verify_repair`** | 복구 전/후 메시 지표를 비교해 복구 성공 여부를 검증할 때 사용 | `{ original_id, repaired_id }` → `{ verdict, fixed_issues[], remaining_issues[], new_issues[], diff_summary, original_intact }` | **읽기 전용.** 실패 시 원인 기록 후 재시도 상한 내 대체안 제시 |

## 7. 핵심 기능(MVP) 및 화면 구성 (6시간 목표)
1. **상단 헤더:** 서비스명 + **원클릭 결함 샘플 `.obj` 버튼 3개** + 파일 업로드
2. **좌측 메인 영역:** Three.js 3D 프리뷰어(원본/복구 토글) + 진단 리포트 & HITL 승인 체크박스 + 복구 결과 비교표 및 `.obj` 다운로드
3. **우측 사이드 패널:** 실시간 에이전트 실행 로그(Trace) + 총 소요 시간·토큰·비용 메트릭 바

## 8. 실험·평가 및 `/harness:evolve` 개선 계획
* **평가 시나리오 5종:** 샘플 3종 + 극단적 스케일 메시 1종 + 깨진 텍스트 파일 1종
* **개선 사이클:** Antigravity에서 5종 테스트 실행 후 실패 로그를 수집 → **Claude Code에서 `/harness:evolve`**를 실행해 실패 원인을 `.claude/` 규칙과 도구 설명에 반영 → 수정 전/후 완료율·정확도·소요 시간·비용 비교표 작성
* **배포 수용 기준:** 대표 시나리오 5개 중 4개 이상 끝까지 완료, 깨진 파일 업로드 시 크래시 없이 안전 중단, 원본 보존 및 결함 수치 감소 검증
* **실행 결과(2026-12-14):** 배포 URL에서 E1~E5 5/5 통과. 세팅별 성능 비교, 실패 사례, 개선 전후 수치는 [README.md 5장](README.md#5-평가)에 정리했다. 평가 시나리오에 E6(자동으로 못 메우는 큰 구멍, 다음 행동 판단)을 추가했다.
