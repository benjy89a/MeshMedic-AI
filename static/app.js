/**
 * MeshMedic AI Frontend — Three.js 3D Previewer, HITL Approval UI, and Live Trace Panel.
 *
 * Contract compliance (C-12): All response fields read strictly match snake_case names
 * defined in .claude/skills/meshmedic-contract/references/*.schema.json.
 * Safety compliance (S2-g): All HITL checkboxes default to UNCHECKED (checked = false).
 */

import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { OBJLoader } from "three/addons/loaders/OBJLoader.js";

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
const state = {
  currentRun: null,
  originalFileId: null,
  repairedFileId: null,
  activeView: "original", // "original" | "repaired"
  wireframe: false,
  meshCache: new Map(), // file_id -> raw OBJ text
};

// ---------------------------------------------------------------------------
// DOM References
// ---------------------------------------------------------------------------
const el = {
  alertBanner: document.getElementById("alert-banner"),
  fileInput: document.getElementById("file-input"),
  sampleButtons: document.querySelectorAll(".btn-sample"),
  viewerFilename: document.getElementById("viewer-filename"),
  viewerEmpty: document.getElementById("viewer-empty"),
  viewerOverlay: document.getElementById("viewer-overlay"),
  threeContainer: document.getElementById("three-container"),
  btnViewOriginal: document.getElementById("btn-view-original"),
  btnViewRepaired: document.getElementById("btn-view-repaired"),
  btnWireframe: document.getElementById("btn-wireframe"),
  btnResetCam: document.getElementById("btn-reset-cam"),

  diagnosisCard: document.getElementById("diagnosis-card"),
  runStatusPill: document.getElementById("run-status-pill"),
  metricsGrid: document.getElementById("metrics-grid"),
  issuesList: document.getElementById("issues-list"),

  hitlSection: document.getElementById("hitl-section"),
  planSummary: document.getElementById("plan-summary"),
  opsChecklist: document.getElementById("ops-checklist"),
  btnApproveRepair: document.getElementById("btn-approve-repair"),
  selectedOpsCount: document.getElementById("selected-ops-count"),

  verifyCard: document.getElementById("verify-card"),
  verdictPill: document.getElementById("verdict-pill"),
  btnDownloadRepaired: document.getElementById("btn-download-repaired"),
  btnDownloadOriginal: document.getElementById("btn-download-original"),
  finalMessage: document.getElementById("final-message"),
  integrityBox: document.getElementById("integrity-box"),
  diffTbody: document.getElementById("diff-tbody"),
  appliedOpsList: document.getElementById("applied-ops-list"),
  fixedIssuesList: document.getElementById("fixed-issues-list"),
  remainingIssuesList: document.getElementById("remaining-issues-list"),
  newIssuesList: document.getElementById("new-issues-list"),

  mStatus: document.getElementById("m-status"),
  mDuration: document.getElementById("m-duration"),
  mIterations: document.getElementById("m-iterations"),
  mSupplements: document.getElementById("m-supplements"),
  mTokens: document.getElementById("m-tokens"),
  mCost: document.getElementById("m-cost"),
  mModel: document.getElementById("m-model"),
  mRunId: document.getElementById("m-run-id"),
  traceCount: document.getElementById("trace-count"),
  traceList: document.getElementById("trace-list"),
};

// ---------------------------------------------------------------------------
// Three.js Scene Setup
// ---------------------------------------------------------------------------
let scene, camera, renderer, controls, meshGroup, gridHelper, axesHelper;
let lastCameraTarget = new THREE.Vector3(0, 0, 0);
let lastCameraPos = new THREE.Vector3(2.4, 1.9, 2.8);

function initThree() {
  scene = new THREE.Scene();

  const w = el.threeContainer.clientWidth || 720;
  const h = el.threeContainer.clientHeight || 410;
  camera = new THREE.PerspectiveCamera(45, w / h, 0.001, 1000000);
  camera.position.copy(lastCameraPos);

  renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(w, h);
  el.threeContainer.appendChild(renderer.domElement);

  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;

  const hemiLight = new THREE.HemisphereLight(0xdbeafe, 0x1e293b, 1.0);
  scene.add(hemiLight);

  const dirLight1 = new THREE.DirectionalLight(0xffffff, 1.1);
  dirLight1.position.set(5, 8, 6);
  scene.add(dirLight1);

  const dirLight2 = new THREE.DirectionalLight(0x93c5fd, 0.5);
  dirLight2.position.set(-5, -4, -6);
  scene.add(dirLight2);

  gridHelper = new THREE.GridHelper(4, 16, 0x334155, 0x1e293b);
  scene.add(gridHelper);

  axesHelper = new THREE.AxesHelper(1.2);
  scene.add(axesHelper);

  meshGroup = new THREE.Group();
  scene.add(meshGroup);

  window.addEventListener("resize", () => {
    const nw = el.threeContainer.clientWidth;
    const nh = el.threeContainer.clientHeight;
    if (nw > 0 && nh > 0) {
      camera.aspect = nw / nh;
      camera.updateProjectionMatrix();
      renderer.setSize(nw, nh);
    }
  });

  function animate() {
    requestAnimationFrame(animate);
    controls.update();
    renderer.render(scene, camera);
  }
  animate();
}

function clearMeshGroup() {
  while (meshGroup.children.length > 0) {
    const child = meshGroup.children[0];
    meshGroup.remove(child);
    child.traverse?.((node) => {
      if (node.geometry) node.geometry.dispose();
      if (node.material) {
        if (Array.isArray(node.material)) node.material.forEach((m) => m.dispose());
        else node.material.dispose();
      }
    });
  }
}

async function renderMeshInViewer(fileId, label) {
  if (!fileId) return;
  try {
    let objText = state.meshCache.get(fileId);
    if (!objText) {
      const resp = await fetch(`/api/files/${encodeURIComponent(fileId)}`);
      if (!resp.ok) throw new Error("OBJ 파일을 불러오지 못했습니다.");
      objText = await resp.text();
      state.meshCache.set(fileId, objText);
    }

    const loader = new OBJLoader();
    const parsed = loader.parse(objText);
    clearMeshGroup();

    const frontMat = new THREE.MeshStandardMaterial({
      color: 0x60a5fa,
      roughness: 0.45,
      metalness: 0.15,
      side: THREE.FrontSide,
      wireframe: state.wireframe,
      flatShading: true,
    });
    const backMat = new THREE.MeshStandardMaterial({
      color: 0xf97316,
      roughness: 0.55,
      metalness: 0.1,
      side: THREE.BackSide,
      wireframe: state.wireframe,
      flatShading: true,
    });

    const displayGroup = new THREE.Group();
    parsed.traverse((child) => {
      if (child.isMesh && child.geometry) {
        child.geometry.computeVertexNormals();
        const frontMesh = new THREE.Mesh(child.geometry, frontMat);
        const backMesh = new THREE.Mesh(child.geometry, backMat);
        displayGroup.add(frontMesh);
        displayGroup.add(backMesh);
      }
    });

    meshGroup.add(displayGroup);
    el.viewerEmpty.classList.add("hidden");

    // Compute bounds to auto-fit camera & helpers cleanly even for extreme scales
    const box = new THREE.Box3().setFromObject(displayGroup);
    const size = new THREE.Vector3();
    const center = new THREE.Vector3();
    box.getSize(size);
    box.getCenter(center);
    const maxDim = Math.max(size.x, size.y, size.z, 0.001);

    // Rescale reference grid & axes to match mesh scale
    scene.remove(gridHelper);
    scene.remove(axesHelper);
    gridHelper = new THREE.GridHelper(maxDim * 2.5, 16, 0x334155, 0x1e293b);
    gridHelper.position.y = box.min.y;
    scene.add(gridHelper);

    axesHelper = new THREE.AxesHelper(maxDim * 0.75);
    scene.add(axesHelper);

    const dist = maxDim * 2.1;
    camera.near = Math.max(maxDim * 0.0005, 0.0001);
    camera.far = Math.max(maxDim * 200, 1000);
    camera.updateProjectionMatrix();

    lastCameraTarget.copy(center);
    lastCameraPos.set(center.x + dist * 0.75, center.y + dist * 0.6, center.z + dist * 0.85);
    camera.position.copy(lastCameraPos);
    controls.target.copy(lastCameraTarget);
    controls.update();

    el.viewerOverlay.classList.remove("hidden");
    el.viewerOverlay.textContent = `${label} · file_id: ${fileId} · extents: [${size.x.toFixed(3)}, ${size.y.toFixed(3)}, ${size.z.toFixed(3)}]`;
  } catch (err) {
    clearMeshGroup();
    el.viewerOverlay.classList.add("hidden");
    el.viewerEmpty.classList.remove("hidden");
    el.viewerEmpty.innerHTML = `<p>3D 프리뷰를 렌더링할 수 없는 파일입니다.</p><p class="muted">${escapeHtml(err.message)}</p>`;
  }
}

// ---------------------------------------------------------------------------
// UI Helpers
// ---------------------------------------------------------------------------
function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showAlert(message, type = "error") {
  el.alertBanner.textContent = message;
  el.alertBanner.className = `alert-banner ${type === "info" ? "info" : ""}`;
  el.alertBanner.classList.remove("hidden");
}

function hideAlert() {
  el.alertBanner.classList.add("hidden");
}

function statusPillClass(status) {
  if (status === "completed" || status === "pass" || status === "ok") return "pill pill-ok";
  if (status === "awaiting_approval" || status === "partial") return "pill pill-warn";
  if (String(status).startsWith("stopped_") || status === "fail" || status === "error") return "pill pill-danger";
  return "pill pill-info";
}

function setLoading(isLoading) {
  el.sampleButtons.forEach((btn) => (btn.disabled = isLoading));
  el.fileInput.disabled = isLoading;
  if (isLoading) {
    el.btnApproveRepair.disabled = true;
  }
}

// ---------------------------------------------------------------------------
// Render Run State (strictly using schema snake_case fields — C-12)
// ---------------------------------------------------------------------------
function renderRun(run) {
  state.currentRun = run;
  state.originalFileId = run.file_id;
  state.repairedFileId = run.repaired_file_id || null;

  el.viewerFilename.textContent = `${run.filename} (${run.file_id})`;

  // Toggle buttons
  el.btnViewOriginal.disabled = !state.originalFileId;
  el.btnViewRepaired.disabled = !state.repairedFileId;

  // Side Metrics Bar
  el.mStatus.textContent = run.status;
  el.mDuration.textContent = `${run.total_duration_ms} ms`;
  el.mIterations.textContent = `${run.iteration} / ${run.max_iterations}`;
  el.mSupplements.textContent = `${run.supplement_rounds} / ${run.max_supplement_rounds}`;
  el.mTokens.textContent = `${run.tokens_in_total} / ${run.tokens_out_total}`;
  el.mCost.textContent = `$${Number(run.cost_usd_total).toFixed(5)} / $${Number(run.cost_cap_usd).toFixed(2)}`;
  el.mModel.textContent = `${run.llm_provider} (${run.llm_model})`;
  el.mRunId.textContent = run.run_id;

  // Trace List (reads exact trace_event.schema.json fields)
  renderTrace(run.trace || []);

  // Error banner if stopped_*
  if (String(run.status).startsWith("stopped_")) {
    const code = run.error?.code ? `[${run.error.code}] ` : "";
    showAlert(`${code}${run.final_message || run.error?.message || "실행이 중단되었습니다."}`, "error");
  } else {
    hideAlert();
  }

  // Diagnosis Report (reads exact inspect_mesh.schema.json fields)
  if (run.inspect_result && run.inspect_result.ok) {
    renderDiagnosis(run);
  } else {
    el.diagnosisCard.classList.add("hidden");
  }

  // Verification & Comparison (reads exact verify_repair.schema.json & repair_mesh.schema.json fields)
  if (run.verify_result && run.verify_result.ok) {
    renderVerification(run);
  } else {
    el.verifyCard.classList.add("hidden");
  }
}

function renderDiagnosis(run) {
  const ins = run.inspect_result;
  el.diagnosisCard.classList.remove("hidden");
  el.runStatusPill.className = statusPillClass(run.status);
  el.runStatusPill.textContent = run.status;

  const extentsStr = ins.bounds.extents.map((v) => Number(v).toFixed(2)).join(" × ");
  const kpis = [
    { label: "버텍스 (vertices)", value: ins.vertices.toLocaleString(), cls: "" },
    { label: "면 수 (faces)", value: ins.faces.toLocaleString(), cls: "" },
    { label: "닫힌 메시 (is_watertight)", value: ins.is_watertight ? "YES" : "NO", cls: ins.is_watertight ? "good" : "bad" },
    { label: "중복 버텍스 (duplicate_vertices)", value: ins.duplicate_vertices.toLocaleString(), cls: ins.duplicate_vertices > 0 ? "warn" : "good" },
    { label: "반전 노멀 (inverted_normals)", value: ins.inverted_normals.toLocaleString(), cls: ins.inverted_normals > 0 ? "bad" : "good" },
    { label: "경계 엣지 (boundary_edges)", value: (ins.boundary_edges ?? 0).toLocaleString(), cls: (ins.boundary_edges ?? 0) > 0 ? "bad" : "good" },
    { label: "비다양체 (non_manifold_edges)", value: (ins.non_manifold_edges ?? 0).toLocaleString(), cls: (ins.non_manifold_edges ?? 0) > 0 ? "bad" : "good" },
    { label: "크기 (bounds.extents)", value: extentsStr, cls: "" },
  ];

  el.metricsGrid.innerHTML = kpis
    .map(
      (k) => `
      <div class="kpi">
        <span class="kpi-label">${escapeHtml(k.label)}</span>
        <span class="kpi-value ${k.cls}">${escapeHtml(k.value)}</span>
      </div>`
    )
    .join("");

  // Issues list
  if (!ins.issues || ins.issues.length === 0) {
    el.issuesList.innerHTML = `<div class="issue-item clean">결함이 감지되지 않은 정상 메시입니다 (issues = []).</div>`;
  } else {
    el.issuesList.innerHTML = ins.issues
      .map(
        (iss) => `
        <div class="issue-item ${escapeHtml(iss.severity)}">
          <div>
            <strong>${escapeHtml(iss.code)}</strong>
            <span class="pill ${iss.severity === "error" ? "pill-danger" : iss.severity === "warning" ? "pill-warn" : "pill-info"}">${escapeHtml(iss.severity)}</span>
            <span class="muted">count: ${iss.count}</span>
            <div>${escapeHtml(iss.message)}</div>
          </div>
          <div>
            ${iss.suggested_operation ? `<code>${escapeHtml(iss.suggested_operation)}</code>` : `<span class="muted">수동 확인</span>`}
          </div>
        </div>`
      )
      .join("");
  }

  // HITL Approval Section (S2-g: ALL checkboxes MUST start unchecked!)
  if (run.status === "awaiting_approval" && run.repair_plan) {
    el.hitlSection.classList.remove("hidden");
    el.planSummary.textContent = run.repair_plan.summary || "";

    el.opsChecklist.innerHTML = "";
    const options = run.repair_plan.options || [];
    for (const opt of options) {
      const label = document.createElement("label");
      label.className = `op-row ${opt.recommended ? "recommended" : ""}`;

      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.name = "repair_op";
      checkbox.value = opt.op;
      // S2-g: ALWAYS unchecked by default!
      checkbox.checked = false;
      checkbox.addEventListener("change", updateApproveButtonState);

      const info = document.createElement("div");
      info.className = "op-info";
      info.innerHTML = `
        <div class="op-title">
          <span>${escapeHtml(opt.label)}</span>
          ${opt.recommended ? `<span class="pill pill-warn">권장</span>` : ""}
        </div>
        <div class="op-side-effect">예상 부작용: ${escapeHtml(opt.side_effect)}</div>
      `;

      label.appendChild(checkbox);
      label.appendChild(info);
      el.opsChecklist.appendChild(label);
    }
    updateApproveButtonState();
  } else {
    el.hitlSection.classList.add("hidden");
  }
}

function getSelectedOperations() {
  const boxes = el.opsChecklist.querySelectorAll('input[name="repair_op"]:checked');
  return Array.from(boxes).map((b) => b.value);
}

function updateApproveButtonState() {
  const selected = getSelectedOperations();
  el.selectedOpsCount.textContent = `${selected.length}개 연산 선택됨`;
  el.btnApproveRepair.disabled = selected.length === 0;
}

function renderVerification(run) {
  const ver = run.verify_result;
  const rep = run.repair_result;
  el.verifyCard.classList.remove("hidden");

  el.verdictPill.className = statusPillClass(ver.verdict);
  el.verdictPill.textContent = `verdict: ${ver.verdict.toUpperCase()}`;
  el.finalMessage.textContent = run.final_message || "";

  if (run.repaired_file_id) {
    el.btnDownloadRepaired.href = `/api/files/${encodeURIComponent(run.repaired_file_id)}`;
    el.btnDownloadRepaired.classList.remove("hidden");
  }
  if (run.file_id) {
    el.btnDownloadOriginal.href = `/api/files/${encodeURIComponent(run.file_id)}`;
    el.btnDownloadOriginal.classList.remove("hidden");
  }

  // Original preservation proof (S1)
  const intactClass = ver.original_intact ? "pill pill-ok" : "pill pill-danger";
  const shaBefore = rep?.original_sha256_before ? `${rep.original_sha256_before.slice(0, 16)}…` : "-";
  const shaAfter = rep?.original_sha256_after ? `${rep.original_sha256_after.slice(0, 16)}…` : "-";
  el.integrityBox.innerHTML = `
    <span class="${intactClass}">원본 무결성(original_intact): ${ver.original_intact ? "PASS (원본 보존됨)" : "FAIL"}</span>
    <span class="muted">SHA-256 before: <code>${escapeHtml(shaBefore)}</code></span>
    <span class="muted">SHA-256 after: <code>${escapeHtml(shaAfter)}</code></span>
    <span class="muted">복구 ID: <code>${escapeHtml(rep?.repaired_file_id || "-")}</code></span>
  `;

  // Diff Summary Table (exact verify_repair.schema.json fields)
  const d = ver.diff_summary;
  const rows = [
    ["vertices", d.vertices.before, d.vertices.after, formatDelta(d.vertices.delta)],
    ["faces", d.faces.before, d.faces.after, formatDelta(d.faces.delta)],
    ["duplicate_vertices", d.duplicate_vertices.before, d.duplicate_vertices.after, formatDelta(d.duplicate_vertices.delta)],
    ["inverted_normals", d.inverted_normals.before, d.inverted_normals.after, formatDelta(d.inverted_normals.delta)],
    [
      "boundary_edges",
      d.boundary_edges ? d.boundary_edges.before : "-",
      d.boundary_edges ? d.boundary_edges.after : "-",
      d.boundary_edges ? formatDelta(d.boundary_edges.delta) : "-",
    ],
    ["is_watertight", String(d.is_watertight.before), String(d.is_watertight.after), d.is_watertight.before === d.is_watertight.after ? "유지" : "변경됨"],
    [
      "extents",
      d.extents.before.map((v) => Number(v).toFixed(3)).join(", "),
      d.extents.after.map((v) => Number(v).toFixed(3)).join(", "),
      "-",
    ],
  ];

  el.diffTbody.innerHTML = rows
    .map(
      ([name, before, after, delta]) => `
      <tr>
        <td><code>${escapeHtml(name)}</code></td>
        <td>${escapeHtml(before)}</td>
        <td>${escapeHtml(after)}</td>
        <td>${delta}</td>
      </tr>`
    )
    .join("");

  // Applied Ops (exact repair_mesh.schema.json applied_ops item fields)
  const ops = rep?.applied_ops || [];
  el.appliedOpsList.innerHTML = ops
    .map(
      (item) => `
      <div class="applied-op-item">
        <div>
          <code>${escapeHtml(item.op)}</code>
          <span class="pill ${item.status === "applied" ? "pill-ok" : item.status === "no_change" ? "pill-info" : "pill-danger"}">${escapeHtml(item.status)}</span>
          ${item.note ? `<span class="muted"> · ${escapeHtml(item.note)}</span>` : ""}
        </div>
        <div class="muted">
          V: ${item.vertices_before} → ${item.vertices_after} | F: ${item.faces_before} → ${item.faces_after}
        </div>
      </div>`
    )
    .join("");

  // Fixed / Remaining / New issues
  el.fixedIssuesList.innerHTML =
    ver.fixed_issues.length > 0
      ? ver.fixed_issues.map((c) => `<span class="pill pill-ok">${escapeHtml(c)}</span>`).join(" ")
      : `<span class="muted">없음</span>`;

  el.remainingIssuesList.innerHTML =
    ver.remaining_issues.length > 0
      ? ver.remaining_issues.map((i) => `<span class="pill pill-warn">${escapeHtml(i.code)} (${i.count})</span>`).join(" ")
      : `<span class="muted">없음</span>`;

  el.newIssuesList.innerHTML =
    ver.new_issues.length > 0
      ? ver.new_issues.map((i) => `<span class="pill pill-danger">${escapeHtml(i.code)} (${i.count})</span>`).join(" ")
      : `<span class="muted">없음 (부작용 없음)</span>`;
}

function formatDelta(val) {
  if (val === 0) return `<span class="muted">0</span>`;
  if (val > 0) return `<span class="delta-pos">+${val}</span>`;
  return `<span class="delta-neg">${val}</span>`;
}

function renderTrace(events) {
  el.traceCount.textContent = `${events.length} events`;
  if (!events.length) {
    el.traceList.innerHTML = `<p class="muted empty-trace">아직 실행 기록이 없습니다.</p>`;
    return;
  }

  el.traceList.innerHTML = events
    .map((ev) => {
      const toolTag = ev.tool ? `<code>${escapeHtml(ev.tool)}</code>` : "";
      const errTag = ev.error_code ? `<span class="pill pill-danger">${escapeHtml(ev.error_code)}</span>` : "";
      const statusTag = ev.status ? `<span class="pill ${statusPillClass(ev.status).replace("pill ", "")}">${escapeHtml(ev.status)}</span>` : "";
      return `
        <div class="trace-item event-${escapeHtml(ev.event)} status-${escapeHtml(ev.status || "ok")}">
          <div class="trace-head">
            <span>#${ev.seq} [${escapeHtml(ev.stage)}] ${escapeHtml(ev.event)} ${toolTag}</span>
            ${statusTag}
          </div>
          ${ev.message ? `<div class="trace-msg">${escapeHtml(ev.message)}</div>` : ""}
          ${errTag}
          <div class="trace-meta">
            <span>iter: ${ev.iteration}</span>
            <span>${ev.duration_ms}ms</span>
            <span>tok: ${ev.tokens_in}/${ev.tokens_out}</span>
            <span>$${Number(ev.cost_usd_total).toFixed(5)}</span>
          </div>
        </div>`;
    })
    .join("");
}

// ---------------------------------------------------------------------------
// API Calls & Event Handlers
// ---------------------------------------------------------------------------
async function startRunForFile(fileId) {
  const resp = await fetch("/api/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ file_id: fileId }),
  });
  const data = await resp.json();
  if (!data.ok) {
    showAlert(`[${data.error?.code || "ERROR"}] ${data.error?.message || "진단 실행에 실패했습니다."}`, "error");
    return;
  }

  renderRun(data.run);
  state.activeView = "original";
  el.btnViewOriginal.classList.add("active");
  el.btnViewRepaired.classList.remove("active");

  if (data.run.inspect_result?.ok) {
    await renderMeshInViewer(data.run.file_id, "원본 (Original)");
  } else {
    clearMeshGroup();
    el.viewerOverlay.classList.add("hidden");
    el.viewerEmpty.classList.remove("hidden");
    el.viewerEmpty.innerHTML = `<p>유효한 3D 메시를 불러올 수 없습니다 (${escapeHtml(data.run.error?.code || "ERROR")}).</p>`;
  }
}

async function handleSampleClick(sampleKey) {
  hideAlert();
  setLoading(true);
  try {
    const resp = await fetch(`/api/samples/${encodeURIComponent(sampleKey)}`, { method: "POST" });
    const data = await resp.json();
    if (!data.ok) {
      showAlert(`[${data.error?.code}] ${data.error?.message}`, "error");
      return;
    }
    await startRunForFile(data.file_id);
  } catch (err) {
    showAlert(`샘플 로드 중 오류: ${err.message}`, "error");
  } finally {
    setLoading(false);
  }
}

async function handleFileUpload(file) {
  if (!file) return;
  hideAlert();
  setLoading(true);
  try {
    const formData = new FormData();
    formData.append("file", file);
    const resp = await fetch("/api/upload", { method: "POST", body: formData });
    const data = await resp.json();
    if (!data.ok) {
      showAlert(`[${data.error?.code}] ${data.error?.message}`, "error");
      return;
    }
    await startRunForFile(data.file_id);
  } catch (err) {
    showAlert(`파일 업로드 중 오류: ${err.message}`, "error");
  } finally {
    el.fileInput.value = "";
    setLoading(false);
  }
}

async function handleApproveRepair() {
  if (!state.currentRun) return;
  const operations = getSelectedOperations();
  if (operations.length === 0) return;

  hideAlert();
  setLoading(true);
  try {
    const resp = await fetch(`/api/runs/${encodeURIComponent(state.currentRun.run_id)}/approve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ operations }),
    });
    const data = await resp.json();
    if (!data.ok) {
      showAlert(`[${data.error?.code}] ${data.error?.message}`, "error");
      return;
    }
    renderRun(data.run);

    // Switch 3D viewer to the repaired mesh automatically once repair succeeds
    if (data.run.repaired_file_id) {
      state.activeView = "repaired";
      el.btnViewOriginal.classList.remove("active");
      el.btnViewRepaired.classList.add("active");
      await renderMeshInViewer(data.run.repaired_file_id, "복구본 (Repaired)");
    }
  } catch (err) {
    showAlert(`복구 실행 중 오류: ${err.message}`, "error");
  } finally {
    setLoading(false);
  }
}

// ---------------------------------------------------------------------------
// Bindings & Init
// ---------------------------------------------------------------------------
el.sampleButtons.forEach((btn) => {
  btn.addEventListener("click", () => handleSampleClick(btn.dataset.sample));
});

el.fileInput.addEventListener("change", (e) => {
  const file = e.target.files?.[0];
  if (file) handleFileUpload(file);
});

el.btnApproveRepair.addEventListener("click", handleApproveRepair);

el.btnViewOriginal.addEventListener("click", async () => {
  if (!state.originalFileId) return;
  state.activeView = "original";
  el.btnViewOriginal.classList.add("active");
  el.btnViewRepaired.classList.remove("active");
  await renderMeshInViewer(state.originalFileId, "원본 (Original)");
});

el.btnViewRepaired.addEventListener("click", async () => {
  if (!state.repairedFileId) return;
  state.activeView = "repaired";
  el.btnViewRepaired.classList.add("active");
  el.btnViewOriginal.classList.remove("active");
  await renderMeshInViewer(state.repairedFileId, "복구본 (Repaired)");
});

el.btnWireframe.addEventListener("click", () => {
  state.wireframe = !state.wireframe;
  el.btnWireframe.classList.toggle("active", state.wireframe);
  meshGroup.traverse((node) => {
    if (node.isMesh && node.material) {
      node.material.wireframe = state.wireframe;
    }
  });
});

el.btnResetCam.addEventListener("click", () => {
  camera.position.copy(lastCameraPos);
  controls.target.copy(lastCameraTarget);
  controls.update();
});

initThree();
