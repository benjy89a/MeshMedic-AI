# trimesh 측정·복구 규칙

`inspect_mesh`, `repair_mesh`, `verify_repair`가 같은 숫자를 내려면 측정 방법이 하나여야 한다. 이 문서가 그 기준이다. 대상 버전: `trimesh>=4.0`, `numpy>=1.26`.

## 목차
- L. 로드 규칙
- M. 측정 규칙(M1~M8)
- R. 복구 연산과 표준 순서(R1~R7)
- X. 금지 연산
- T. 임계값 상수

---

## L. 로드 규칙

```python
mesh = trimesh.load(path, file_type="obj", process=False, force="mesh")
```

- **`process=False`가 필수다.** 기본값 `process=True`는 로드할 때 중복 버텍스를 자동 병합하므로, 진단에서 `duplicate_vertices`가 항상 0이 되고 복구 전/후 비교가 무의미해진다.
- `force="mesh"`로 여러 오브젝트(`o`/`g`)를 하나로 합친다. 합쳐진 사실은 `issues`가 아니라 로그에 남긴다.
- 로드 전에 파일 크기를 먼저 확인한다(T-MAX_FILE_BYTES 초과 → `FILE_TOO_LARGE`, 파싱하지 않음).
- 로드 예외, 또는 버텍스·면이 0개면 각각 `PARSE_ERROR`, `EMPTY_MESH`로 반환한다. 예외를 HTTP 500으로 흘리지 않는다.
- **로드 직후 수치 유한성을 확인한다.** 버텍스 좌표와 그로부터 파생되는 값(bounds의 extents·center)이 모두 유한하지 않으면 `PARSE_ERROR`(retryable=false)로 반환한다. 파생값까지 보는 이유: 좌표 자체는 유한해도(예: ±1e308) 빼거나 더하는 순간 inf가 되어, 이후 측정이 예외로 터지거나 JSON 직렬화가 실패한다(2026-12-14 S3-g FAIL의 원인).
- **복구 결과도 같은 기준을 지킨다.** 연산 뒤 좌표에 NaN·inf가 생기면(예: 크기가 0에 가까운 메시에 `normalize_scale`) 복구본을 저장하지 않고 `OPERATION_FAILED`(retryable=false)를 반환한다. 유한하지 않은 파일은 DCC 툴과 엔진에서 열리지 않으므로 "복구본"이 아니다.

## M. 측정 규칙

위상(topology) 지표는 **위치 기준으로 병합한 사본**에서 잰다. 원본 그대로 재면 중복 버텍스 때문에 닫힌 메시도 구멍이 있는 것처럼 보이기 때문이다.

```python
topo = mesh.copy()
topo.merge_vertices(merge_tex=True, merge_norm=True)  # 위치만 기준으로 병합
```

| ID | 지표 | 측정 방법 | 잴 대상 |
| --- | --- | --- | --- |
| M1 | `vertices`, `faces` | `len(mesh.vertices)`, `len(mesh.faces)` | 원본 로드 그대로 |
| M2 | `duplicate_vertices` | `len(v) - len(np.unique(np.round(v, T-DUP_DECIMALS), axis=0))` | 원본 로드 그대로 |
| M3 | `inverted_normals` | 아래 별도 설명 | `topo` |
| M4 | `is_watertight` | `topo.is_watertight` | `topo` |
| M5 | `boundary_edges`, `non_manifold_edges` | `topo.edges_sorted`를 행 단위로 세어 1회 = boundary, 3회 이상 = non-manifold | `topo` |
| M6 | `degenerate_faces` | `(~mesh.nondegenerate_faces()).sum()` | 원본 로드 그대로 |
| M7 | `duplicate_faces` | `len(topo.faces) - len(topo.unique_faces().nonzero()[0])` | `topo` |
| M8 | `bounds` | `mesh.bounds` → min/max, `extents = max - min`, `center = (min+max)/2` | 원본 로드 그대로 |

**M3 `inverted_normals` 측정**

```python
w = topo.copy()
before = w.faces.copy()
trimesh.repair.fix_winding(w)
c = int((w.faces != before).any(axis=1).sum())   # 와인딩이 바뀐 면 수
F = len(w.faces)
if w.is_watertight and w.volume < 0:
    inverted = F - c          # 전체가 뒤집혀 있었음: 바뀌지 않은 면이 반전된 면
else:
    inverted = min(c, F - c)  # 전역 방향을 알 수 없으면 소수 쪽을 반전으로 본다
```

**issues 생성 규칙**

| code | 조건 | severity | suggested_operation |
| --- | --- | --- | --- |
| `DEGENERATE_FACES` | M6 > 0 | warning | `remove_degenerate_faces` |
| `DUPLICATE_VERTICES` | M2 > 0 | warning | `merge_vertices` |
| `DUPLICATE_FACES` | M7 > 0 | warning | `remove_duplicate_faces` |
| `NON_WATERTIGHT` | M4 false | error | `fill_holes` |
| `NON_MANIFOLD_EDGES` | non_manifold_edges > 0 | error | (없음: 자동 복구 대상 아님, 사람 판단) |
| `INVERTED_NORMALS` | M3 > 0 | error | `fix_normals` |
| `SCALE_OUT_OF_RANGE` | `max(extents)` < T-SCALE_MIN 또는 > T-SCALE_MAX | warning | `normalize_scale` |
| `ORIGIN_OFFSET` | `‖center‖ > T-ORIGIN_RATIO × max(extents)` | info | `center_origin` |

정상 레퍼런스 샘플은 `issues`가 빈 배열이어야 한다. 그렇지 않으면 측정 규칙이나 샘플 생성기 중 하나가 틀린 것이다.

## R. 복구 연산과 표준 순서

`repair_mesh`는 승인된 연산을 **입력 순서와 무관하게 아래 순서로** 적용한다. 앞 연산이 뒤 연산의 전제 조건을 만들기 때문이다(예: 병합 전에는 구멍 경계를 찾을 수 없다).

| 순서 | ID | operation | trimesh 구현 | 부작용(applied_ops.note에 기록) |
| --- | --- | --- | --- | --- |
| 1 | R1 | `remove_degenerate_faces` | `m.update_faces(m.nondegenerate_faces())` | 면 수 감소 |
| 2 | R2 | `merge_vertices` | `m.merge_vertices(merge_tex=True, merge_norm=True)` | UV·노멀 이음매(seam) 소실 가능 |
| 3 | R3 | `remove_duplicate_faces` | `m.update_faces(m.unique_faces())` | 면 수 감소 |
| 4 | R4 | `fill_holes` | `trimesh.repair.fill_holes(m)` | 면 추가. 단순 구멍(3~4각)만 메움. 큰 구멍은 남을 수 있음 |
| 5 | R5 | `fix_normals` | `trimesh.repair.fix_normals(m, multibody=True)` | 면 와인딩 반전 |
| 6 | R6 | `center_origin` | `m.apply_translation(-m.bounds.mean(axis=0))` | 절대 위치 변경 |
| 7 | R7 | `normalize_scale` | `m.apply_scale(T-TARGET_EXTENT / max(m.extents))` | 절대 단위 변경 |

- 연산마다 적용 전/후 버텍스·면 수를 `applied_ops`에 기록한다. 변화가 없으면 `status: "no_change"`.
- 한 연산이 예외를 던지면 그 연산은 `failed`로 기록하고 **나머지 연산을 계속할지 멈출지**는 다음과 같이 정한다: R2가 실패하면 R3·R4는 전제가 깨졌으므로 건너뛰고(`failed`, note에 "전제 연산 실패"), 나머지는 계속한다.
- 내보내기: `m.export(repaired_path, file_type="obj")`. `repaired_path`는 `storage/repaired/{repaired_file_id}.obj`이며, 원본 경로에서 파생하지 않는다(meshmedic-safety S1).
- 계산은 **새로 로드한 메시**에서 한다. inspect 단계에서 메모리에 올린 객체를 재사용하지 않는다(in-place 연산이 진단 결과를 오염시킨다).

## X. 금지 연산

다음은 결함을 "고치는" 대신 형태를 바꾸므로 enum에 넣지 않는다. 추가하려면 contract-architect가 계약 변경 절차를 밟아야 한다.

- 볼록 껍질(`convex_hull`)로 대체, 복셀화 후 재메시
- 데시메이션·리메시·스무딩
- 노멀 벡터만 덮어쓰기(와인딩을 고치지 않고 `vn`만 뒤집기)
- 비다양체 엣지 자동 절단

## T. 임계값 상수

구현은 이 이름 그대로 설정 상수로 둔다. 바꿀 때는 이 표와 코드를 함께 고친다.

| 이름 | 기본값 | 의미 |
| --- | --- | --- |
| `MAX_FILE_BYTES` | 10 × 1024 × 1024 | PRD 6장 10MB 제한 |
| `DUP_DECIMALS` | 6 | 중복 버텍스 판정 소수점 자릿수 |
| `SCALE_MIN` | 0.01 | max(extents) 하한 |
| `SCALE_MAX` | 100.0 | max(extents) 상한 |
| `ORIGIN_RATIO` | 0.5 | 원점 이탈 판정 비율 |
| `TARGET_EXTENT` | 1.0 | normalize_scale 후 max(extents) |
