// RAG vector visualization: scatter of all chunk embeddings (PCA->2D, KMeans
// colors), with a query overlay highlighting the retrieved chunks.

const LS_KEYS = "jd_pg_keys";
const LS_BASE = "jd_pg_base";
const IS_LOCAL = location.hostname === "localhost" || location.hostname === "127.0.0.1";
const DEFAULT_BASE = IS_LOCAL
  ? "http://127.0.0.1:8100"
  : (window.JD_API_BASE || "https://justdial-voice-api-production.up.railway.app");
if (!IS_LOCAL && /localhost|127\.0\.0\.1/.test(localStorage.getItem(LS_BASE) || "") && window.JD_API_BASE) {
  localStorage.setItem(LS_BASE, window.JD_API_BASE);
}
const storedBase = localStorage.getItem(LS_BASE);
const initialBase = (IS_LOCAL && (!storedBase || storedBase === window.JD_API_BASE)) ? DEFAULT_BASE : (storedBase || DEFAULT_BASE);

const PALETTE = ["#FF6B00", "#0A4DA2", "#2ea043", "#d29922", "#f85149", "#3fb0c9", "#e06aa8", "#b0b54a"];
const $ = (id) => document.getElementById(id);

function loadKeys() {
  try { return JSON.parse(localStorage.getItem(LS_KEYS) || "{}"); } catch { return {}; }
}

const state = {
  base: initialBase,
  keys: loadKeys(),
  matrixCases: [],
  matrixFamilies: [],
  activeCase: null,
};

const view = { points: [], bounds: null, retrieved: new Set(), queryPoint: null, dpr: 1, labels: [] };

function authHeaders() {
  const h = { "Content-Type": "application/json" };
  if (state.keys.openai) h["X-OpenAI-Key"] = state.keys.openai;
  if (state.keys.gemini) h["X-Gemini-Key"] = state.keys.gemini;
  return h;
}

function computeBounds(points) {
  const xs = points.map((p) => p.x), ys = points.map((p) => p.y);
  const pad = 0.08;
  const minX = Math.min(...xs), maxX = Math.max(...xs);
  const minY = Math.min(...ys), maxY = Math.max(...ys);
  const dx = (maxX - minX) || 1, dy = (maxY - minY) || 1;
  return { minX: minX - dx * pad, maxX: maxX + dx * pad, minY: minY - dy * pad, maxY: maxY + dy * pad };
}

function sizeCanvas() {
  const c = $("plot");
  view.dpr = window.devicePixelRatio || 1;
  c.width = c.clientWidth * view.dpr;
  c.height = c.clientHeight * view.dpr;
}

function toPx(p) {
  const c = $("plot"), b = view.bounds;
  const x = ((p.x - b.minX) / (b.maxX - b.minX)) * c.width;
  const y = (1 - (p.y - b.minY) / (b.maxY - b.minY)) * c.height;
  return [x, y];
}

function draw() {
  const c = $("plot"), ctx = c.getContext("2d");
  ctx.clearRect(0, 0, c.width, c.height);
  if (!view.bounds) return;
  const r = 3 * view.dpr;
  // base points
  for (const p of view.points) {
    const [x, y] = toPx(p);
    const hit = view.retrieved.has(p.id);
    ctx.beginPath();
    ctx.arc(x, y, hit ? r * 2.2 : r, 0, Math.PI * 2);
    ctx.fillStyle = PALETTE[p.cluster % PALETTE.length];
    ctx.globalAlpha = hit ? 1 : (view.retrieved.size ? 0.28 : 0.75);
    ctx.fill();
    if (hit) {
      ctx.globalAlpha = 1; ctx.lineWidth = 2 * view.dpr; ctx.strokeStyle = "#fff"; ctx.stroke();
    }
  }
  ctx.globalAlpha = 1;
  // query point + connectors to each retrieved chunk
  if (view.queryPoint) {
    const [qx, qy] = toPx(view.queryPoint);
    const retrieved = view.points.filter((p) => view.retrieved.has(p.id));
    retrieved.forEach((p, i) => {
      const [x, y] = toPx(p);
      ctx.beginPath(); ctx.moveTo(qx, qy); ctx.lineTo(x, y);
      ctx.strokeStyle = "#ffd166"; ctx.globalAlpha = 0.85;
      ctx.lineWidth = 2 * view.dpr; ctx.stroke();
      ctx.globalAlpha = 1;
      // rank badge near the chunk end of the connector
      const bx = qx + (x - qx) * 0.86, by = qy + (y - qy) * 0.86;
      ctx.fillStyle = "#ffd166"; ctx.beginPath(); ctx.arc(bx, by, 8 * view.dpr, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = "#0d1117"; ctx.font = `${10 * view.dpr}px system-ui`;
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.fillText(String(i + 1), bx, by);
    });
    // query marker (white diamond with outline)
    ctx.save(); ctx.translate(qx, qy); ctx.rotate(Math.PI / 4);
    const s = 8 * view.dpr;
    ctx.fillStyle = "#fff"; ctx.strokeStyle = "#ffd166"; ctx.lineWidth = 2 * view.dpr;
    ctx.fillRect(-s, -s, s * 2, s * 2); ctx.strokeRect(-s, -s, s * 2, s * 2);
    ctx.restore();
  }
}

async function loadViz() {
  try {
    const r = await fetch(state.base + "/rag/visualization");
    const d = await r.json();
    if (d.error) { $("ragInfo").className = "pill pill-bad"; $("ragInfo").textContent = "index not built"; $("buildHint").textContent = d.error; return; }
    view.points = d.points;
    view.labels = d.cluster_labels || [];
    view.bounds = computeBounds(d.points);
    $("ragInfo").className = "pill pill-ok";
    $("ragInfo").textContent = `${d.points.length} chunks · ${d.model} (${d.dim}-d) · ${d.profile}`;
    sizeCanvas(); draw(); renderLegend(d.clusters);
  } catch (e) {
    $("ragInfo").className = "pill pill-bad"; $("ragInfo").textContent = "backend unreachable";
  }
}

function renderLegend(k) {
  $("legend").innerHTML = "";
  for (let i = 0; i < k; i++) {
    const el = document.createElement("span");
    el.className = "lg";
    const name = view.labels[i] || `cluster ${i}`;
    el.innerHTML = `<span class="dot" style="background:${PALETTE[i % PALETTE.length]}"></span>${escapeHtml(name)}`;
    $("legend").append(el);
  }
  const q = document.createElement("span");
  q.className = "lg"; q.innerHTML = `<span class="dot" style="background:#fff;border-radius:2px"></span>query`;
  $("legend").append(q);
}

async function runQuery() {
  const q = $("q").value.trim();
  if (!q) return;
  $("run").disabled = true; $("results").innerHTML = "<em>retrieving...</em>";
  try {
    const r = await fetch(state.base + "/rag/query", {
      method: "POST", headers: authHeaders(),
      body: JSON.stringify({ query: q, top_k: Number($("topk").value), rerank: $("rerank").checked }),
    });
    const d = await r.json();
    if (d.error) { $("results").innerHTML = `<span style="color:#f85149">${d.error}</span>`; return; }
    view.retrieved = new Set(d.retrieved_ids);
    view.queryPoint = d.query_point;
    draw();
    const L = d.latency;
    $("latency").innerHTML =
      `<div>embed: <b>${Math.round(L.embed_ms)}ms</b></div>` +
      `<div>search: <b>${Math.round(L.search_ms)}ms</b></div>` +
      `<div>rerank: <b>${Math.round(L.rerank_ms)}ms</b></div>` +
      `<div>total RAG: <b>${Math.round(L.rag_ms)}ms</b></div>`;
    $("results").innerHTML = d.results.map((c) =>
      `<div class="rc"><div class="rh"><span class="src">${c.doc} / ${c.heading}</span><span class="sc">${c.score.toFixed(3)}</span></div><div class="tx">${escapeHtml(c.text.slice(0, 220))}</div></div>`
    ).join("");
  } catch (e) {
    $("results").innerHTML = `<span style="color:#f85149">query failed: ${e.message}</span>`;
  } finally { $("run").disabled = false; }
}

function escapeHtml(s) { return s.replace(/[<>&]/g, (m) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;" }[m])); }

async function rebuild() {
  $("buildHint").textContent = "building index (embedding all chunks)...";
  $("buildBtn").disabled = true;
  try {
    const r = await fetch(state.base + "/rag/build", { method: "POST", headers: authHeaders(), body: "{}" });
    const d = await r.json();
    $("buildHint").textContent = d.error || `built ${d.chunks} chunks · ${d.model} (${d.dim}-d)`;
    view.retrieved = new Set(); view.queryPoint = null;
    await loadViz();
  } catch (e) { $("buildHint").textContent = "build failed: " + e.message; }
  finally { $("buildBtn").disabled = false; }
}

// hover: find nearest point and show its full chunk in the side panel
function nearestPoint(e) {
  const c = $("plot"), rect = c.getBoundingClientRect();
  const mx = (e.clientX - rect.left) * view.dpr, my = (e.clientY - rect.top) * view.dpr;
  let best = null, bd = 14 * view.dpr;
  for (const p of view.points) {
    const [x, y] = toPx(p);
    const dist = Math.hypot(x - mx, y - my);
    if (dist < bd) { bd = dist; best = p; }
  }
  return best;
}

function showHover(p) {
  if (!p) return;
  const color = PALETTE[p.cluster % PALETTE.length];
  const label = view.labels[p.cluster] || `cluster ${p.cluster}`;
  $("hover").innerHTML =
    `<div class="hh"><span class="src">${escapeHtml(p.doc)} / ${escapeHtml(p.heading)}</span>` +
    `<span class="clab" style="background:${color}">${escapeHtml(label)}</span></div>` +
    `<div class="body">${escapeHtml(p.text)}</div>`;
}

function renderRagExpectedPill() {
  const pill = $("ragExpectedPill");
  if (!pill) return;
  const c = state.activeCase;
  if (!c) { pill.hidden = true; pill.innerHTML = ""; return; }
  const expTools = (c.expected_tools || []).join(", ") || "RAG chunk only";
  const facts = [...(c.must_contain_all || []), ...(c.must_contain_any || []).slice(0, 3)].slice(0, 4).join(" · ");
  pill.innerHTML =
    `<b>${escapeHtml(c.name)}</b>` +
    `<span>· ${escapeHtml(c.item_type || "")}</span>` +
    `<span>· Exp: <code>${escapeHtml(expTools)}</code></span>` +
    (facts ? `<span>· Grounding: <code>${escapeHtml(facts)}</code></span>` : "");
  pill.hidden = false;
}

function ragFilteredCases() {
  const j = $("ragJourney")?.value || "all";
  const f = $("ragFamily")?.value || "all";
  return state.matrixCases.filter((c) => {
    if (j !== "all" && c.journey_id !== j) return false;
    if (j === "merchant" && f !== "all" && c.family_id !== f) return false;
    return true;
  });
}

function populateRagItems() {
  const sel = $("ragItem");
  if (!sel) return;
  const rows = ragFilteredCases();
  const j = $("ragJourney")?.value || "all";
  if ($("ragItemLabel")) {
    $("ragItemLabel").textContent = j === "merchant"
      ? `Product SKU (${rows.length})`
      : (j === "consumer" ? `Consumer Service (${rows.length})` : (j === "support" ? `Support & Trust Service (${rows.length})` : `Product / Service (${rows.length})`));
  }
  sel.innerHTML =
    `<option value="">Select any item (${rows.length} available)...</option>` +
    rows.map((c) => {
      const tag = c.mrr_inr == null ? "Service" : (Number(c.mrr_inr) === 0 ? "₹0 Free" : `₹${Number(c.mrr_inr).toLocaleString("en-IN")}/mo`);
      return `<option value="${escapeHtml(c.id)}">${escapeHtml(c.name)} · ${escapeHtml(tag)}</option>`;
    }).join("");
  if (state.activeCase && rows.some((r) => r.id === state.activeCase.id)) {
    sel.value = state.activeCase.id;
  }
}

function syncRagLauncher() {
  const j = $("ragJourney")?.value || "all";
  const isMerchant = j === "merchant";
  if ($("ragFamilyWrap")) $("ragFamilyWrap").hidden = !isMerchant;
  if (!isMerchant && $("ragFamily")) $("ragFamily").value = "all";
  populateRagItems();
}

function selectRagCase(caseId) {
  const c = state.matrixCases.find((x) => x.id === caseId);
  if (!c) return;
  state.activeCase = c;
  renderRagExpectedPill();
  const inp = $("q");
  if (inp) {
    inp.value = c.query || "";
    inp.focus();
    inp.classList.remove("input-flash");
    void inp.offsetWidth;
    inp.classList.add("input-flash");
    setTimeout(() => inp.classList.remove("input-flash"), 950);
  }
}

async function loadMatrixCatalog() {
  try {
    const r = await fetch(state.base + "/evals/matrix");
    const d = await r.json();
    state.matrixCases = d.cases || [];
    state.matrixFamilies = d.families || [];
    if ($("ragFamily")) {
      const mCount = state.matrixCases.filter((c) => c.journey_id === "merchant").length || 18;
      $("ragFamily").innerHTML =
        `<option value="all">All 5 Families (${mCount} SKUs)</option>` +
        state.matrixFamilies.map((f) => {
          const n = state.matrixCases.filter((c) => c.family_id === f.id).length;
          return `<option value="${escapeHtml(f.id)}">${escapeHtml(f.label)} (${n})</option>`;
        }).join("");
    }
    syncRagLauncher();
  } catch { /* launcher stays minimal if offline */ }
}

function initSettings() {
  const dlg = $("settings");
  if (!dlg || !$("settingsBtn")) return;
  $("settingsBtn").addEventListener("click", () => {
    $("k_openai").value = state.keys.openai || "";
    $("k_gemini").value = state.keys.gemini || "";
    $("apiBase").value = state.base;
    dlg.showModal();
  });
  dlg.addEventListener("close", () => {
    if (dlg.returnValue !== "save") return;
    state.keys = {
      ...state.keys,
      openai: $("k_openai").value.trim(),
      gemini: $("k_gemini").value.trim(),
    };
    localStorage.setItem(LS_KEYS, JSON.stringify(state.keys));
    state.base = ($("apiBase").value.trim() || DEFAULT_BASE).replace(/\/+$/, "");
    localStorage.setItem(LS_BASE, state.base);
    loadViz();
    loadMatrixCatalog();
  });
}

$("plot").addEventListener("mousemove", (e) => {
  if (!view.bounds) return;
  const p = nearestPoint(e);
  $("plot").style.cursor = p ? "pointer" : "crosshair";
  if (p) showHover(p);
});

$("run").addEventListener("click", runQuery);
$("q").addEventListener("keydown", (e) => { if (e.key === "Enter") runQuery(); });
if ($("ragJourney")) $("ragJourney").addEventListener("change", () => { state.activeCase = null; renderRagExpectedPill(); syncRagLauncher(); });
if ($("ragFamily")) $("ragFamily").addEventListener("change", () => { state.activeCase = null; renderRagExpectedPill(); populateRagItems(); });
if ($("ragItem")) $("ragItem").addEventListener("change", (e) => { if (e.target.value) selectRagCase(e.target.value); });
$("buildBtn").addEventListener("click", rebuild);
window.addEventListener("resize", () => { sizeCanvas(); draw(); });

initSettings();
loadViz();
loadMatrixCatalog();
