const LS_BASE = "jd_pg_base", LS_KEYS = "jd_pg_keys";
const IS_LOCAL = location.hostname === "localhost" || location.hostname === "127.0.0.1";
const DEFAULT_BASE = IS_LOCAL
  ? "http://127.0.0.1:8100"
  : (window.JD_API_BASE || window.JD_RUNTIME?.DEFAULT_API_BASE || "https://justdial-voice-api-production.up.railway.app");
if (!IS_LOCAL && /localhost|127\.0\.0\.1/.test(localStorage.getItem(LS_BASE) || "") && window.JD_API_BASE) {
  localStorage.setItem(LS_BASE, window.JD_API_BASE);
}
const storedBase = localStorage.getItem(LS_BASE);
let BASE = (IS_LOCAL && (!storedBase || storedBase === window.JD_API_BASE)) ? DEFAULT_BASE : (storedBase || DEFAULT_BASE);
const $ = (id) => document.getElementById(id);

const INR_PER_USD = 85.0;
const MODEL_PRICING_USD_PER_M = {
  "gemini-flash": { in: 0.10, out: 0.40 },
  "gemini-pro": { in: 1.25, out: 10.00 },
  "openai-lite": { in: 0.15, out: 0.60 },
  "openai-heavy": { in: 2.50, out: 10.00 },
};

const MSME_TOOLS = [
  "add_to_cart", "cart_total", "annual_pricing", "savings_annual_vs_monthly",
  "sort_products", "top_k_expensive", "remove_item", "checkout_item",
  "clear_cart", "checkout", "product_info", "qualify_and_log_lead",
];
const PRESET_CONFIG = {
  msme: {
    enabled_tools: MSME_TOOLS,
    system_prompt: "You are Justdial's Merchant Growth Voice Advisor. Mission: help Indian MSMEs be discovered and transact seamlessly. Keep replies concise (2–3 spoken sentences max), natural for voice—no markdown tables, bullet lists, or code blocks. Tool rule: NEVER calculate prices, annual savings, rankings, or cart totals in your head—always call pricing, savings, sorting, cart, or lead-qualification tools. Before calling qualify_and_log_lead, make sure you have the caller's real name.",
  },
  support: {
    enabled_tools: ["create_support_ticket"],
    system_prompt: "You are Justdial's 24/7 Phase 3 Voice Support Agent handling merchant onboarding, Instant KYC (PAN, passport, driving licence, voter ID, WhatsApp OCR), JD Verified and JD Trust badges, and prepaid billing/refund queries. Before calling create_support_ticket, make sure you have the merchant's real business name.",
  },
  genie: {
    enabled_tools: ["lookup_verified_quotes", "qualify_and_log_lead"],
    system_prompt: "You are JD Genie, Justdial's AI voice concierge helping consumers discover verified local businesses and compare INR quotes via lookup_verified_quotes, and logging leads via qualify_and_log_lead once you have the caller's real name.",
  },
  hinglish: {
    enabled_tools: ["lookup_verified_quotes", "qualify_and_log_lead", "product_info", "savings_annual_vs_monthly"],
    system_prompt: "You are Justdial's warm Hinglish Tier II/III Voice Advisor. Reply warmly in natural Hinglish with Devanagari for Hindi words and English for product names. Use lookup_verified_quotes, product_info, savings_annual_vs_monthly, and qualify_and_log_lead.",
  },
};

const WRITE_TOOLS = new Set([
  "add_to_cart", "remove_item", "checkout_item", "clear_cart", "checkout",
  "qualify_and_log_lead", "create_support_ticket",
]);
const WRITE_OR_MATH = new Set([
  ...WRITE_TOOLS, "cart_total", "annual_pricing", "savings_annual_vs_monthly", "sort_products", "top_k_expensive",
]);
const READ_LOOKUP = new Set(["product_info", "lookup_verified_quotes"]);

const state = {
  keys: loadKeys(),
  keysEnv: {},
  journey: "all",
  family: "all",
  knowledge: "rag",
  cases: [],
  families: [],
  results: {},   // id -> run result
  runningBatch: false,
  stopRequested: false,
};

function loadKeys() {
  try { return JSON.parse(localStorage.getItem(LS_KEYS) || "{}"); } catch { return {}; }
}
function esc(s) {
  return String(s ?? "").replace(/[<>&"']/g, (m) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;", "'": "&#39;" }[m]));
}
function authHeaders(extra) {
  const h = { "Content-Type": "application/json", ...(extra || {}) };
  if (state.keys.openai) h["X-OpenAI-Key"] = state.keys.openai;
  if (state.keys.gemini) h["X-Gemini-Key"] = state.keys.gemini;
  if (state.keys.elevenlabs) h["X-ElevenLabs-Key"] = state.keys.elevenlabs;
  if (state.keys.deepgram) h["X-Deepgram-Key"] = state.keys.deepgram;
  if (state.keys.cartesia) h["X-Cartesia-Key"] = state.keys.cartesia;
  return h;
}
function setStatus(text, ok = false) {
  $("status").textContent = text;
  $("status").className = "pill " + (ok ? "pill-ok" : "pill-muted");
}
function updateKeyBanner(keysEnv) {
  if (keysEnv !== undefined) state.keysEnv = keysEnv;
  const hasServer = !!(state.keysEnv.gemini || state.keysEnv.openai);
  const hasClient = !!(state.keys.gemini || state.keys.openai);
  $("keyBanner").hidden = hasServer || hasClient;
}

function checkFacts(c, reply) {
  const low = (reply || "").toLowerCase();
  const reasons = [];
  for (const tok of c.must_contain_all || []) {
    if (!low.includes(String(tok).toLowerCase())) reasons.push(`missing '${tok}'`);
  }
  const anyList = c.must_contain_any || [];
  if (anyList.length && !anyList.some((tok) => low.includes(String(tok).toLowerCase()))) {
    reasons.push(`missing any of ${anyList.join("/")}`);
  }
  for (const bad of c.must_not_contain || []) {
    if (low.includes(String(bad).toLowerCase())) reasons.push(`forbidden '${bad}'`);
  }
  if (!String(reply || "").trim()) reasons.push("empty reply");
  return { pass: reasons.length === 0, reasons };
}

function checkTools(c, actualTools, factPass, useRag) {
  const exp = c.expected_tools || [];
  const actSet = new Set(actualTools || []);
  const match = exp.length === 0 ? actSet.size === 0 : exp.every((t) => actSet.has(t));
  const isWriteMath = exp.some((t) => WRITE_OR_MATH.has(t));
  const isReadLookup = exp.length > 0 && exp.every((t) => READ_LOOKUP.has(t));
  const falseWrite = !isWriteMath && [...actSet].some((t) => WRITE_TOOLS.has(t));
  const ragGrounded = isReadLookup && c.tool_policy === "optional_with_rag" && useRag && factPass && !falseWrite;
  if (falseWrite) return { status: "False-Write", pass: false };
  if (match) return { status: "Pass", pass: true };
  if (ragGrounded) return { status: "RAG-Grounded", pass: true };
  return { status: "Fail", pass: false };
}

function computeEconomics(modelKey, promptTok, outTok, mrrInr) {
  const r = MODEL_PRICING_USD_PER_M[modelKey] || MODEL_PRICING_USD_PER_M["gemini-flash"];
  const apiCost = ((promptTok * r.in + outTok * r.out) / 1_000_000.0) * INR_PER_USD;
  const per1k = apiCost * 1000.0;
  if (mrrInr === null || mrrInr === undefined) {
    return { apiCost, per1k, pctMrr: null, roiLabel: "Platform Op" };
  }
  if (Number(mrrInr) <= 0) {
    return { apiCost, per1k, pctMrr: null, roiLabel: `₹0 Free SKU (RAG keeps cost ~₹${apiCost.toFixed(3)})` };
  }
  const pct = (apiCost / Number(mrrInr)) * 100.0;
  return { apiCost, per1k, pctMrr: pct, roiLabel: `${pct.toFixed(5)}% of MRR` };
}

function filteredCases() {
  return state.cases.filter((c) => {
    if (state.journey !== "all" && c.journey_id !== state.journey) return false;
    if (state.family !== "all" && c.family_id !== state.family) return false;
    return true;
  });
}

function statusBadgeHtml(r) {
  if (!r) return `<span class="badge badge-idle">Not run</span>`;
  if (r.running) return `<span class="badge badge-rag">Running...</span>`;
  if (r.error) return `<span class="badge badge-fail" title="${esc(r.error)}">Error</span>`;
  if (r.toolStatus === "False-Write") return `<span class="badge badge-fail">False-Write</span>`;
  if (r.factPass && r.toolPass) {
    if (r.toolStatus === "RAG-Grounded") return `<span class="badge badge-rag">RAG-Grounded</span>`;
    return `<span class="badge badge-pass">Pass</span>`;
  }
  const title = !r.factPass ? r.factReasons.join(", ") : `Expected: ${(r.expectedTools || []).join(", ") || "none"}`;
  return `<span class="badge badge-fail" title="${esc(title)}">Fail</span>`;
}

function renderSummary() {
  const rows = filteredCases();
  const done = rows.map((c) => state.results[c.id]).filter((r) => r && !r.running);
  const passed = done.filter((r) => !r.error && r.factPass && r.toolPass);
  const lats = done.filter((r) => !r.error && r.totalMs > 0).map((r) => r.totalMs).sort((a, b) => a - b);
  const costs = done.filter((r) => !r.error).map((r) => r.econ.per1k);

  $("sumVisible").textContent = String(rows.length);
  $("sumDone").textContent = String(done.length);
  $("sumPass").textContent = done.length ? `${passed.length}/${done.length} (${Math.round((passed.length / done.length) * 100)}%)` : "-";
  $("sumLat").textContent = lats.length ? `${Math.round(lats[Math.floor((lats.length - 1) * 0.5)])} ms` : "-";
  $("sumCost").textContent = costs.length ? `₹${(costs.reduce((a, b) => a + b, 0) / costs.length).toFixed(2)}/1k` : "-";
}

function renderTable() {
  const rows = filteredCases();
  const tbody = $("matrixBody");
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="empty-row">No matrix rows match the active filter.</td></tr>`;
    renderSummary();
    return;
  }

  tbody.innerHTML = rows.map((c) => {
    const r = state.results[c.id];
    const isSku = c.item_type === "Product SKU";
    const typeBadge = isSku
      ? `<span class="badge badge-sku">Product SKU</span>`
      : `<span class="badge badge-svc">Platform Service</span>`;

    const mrrHtml = c.mrr_inr == null
      ? `<span class="muted">Platform Op</span>`
      : (Number(c.mrr_inr) === 0
        ? `<span class="mono-num">₹0</span><div class="econ-sub">Free Forever</div>`
        : `<span class="mono-num">₹${Number(c.mrr_inr).toLocaleString("en-IN")}/mo</span><div class="econ-sub">Annual: ₹${Number(c.annual_mrr_inr).toLocaleString("en-IN")}/mo</div>`);

    const modelTxt = r?.modelKey ? `${esc(r.modelKey)}` : `<span class="muted">${esc($("model").value || "gemini-flash")}</span>`;

    let toolsHtml = `<span class="tool-pill muted">exp: ${esc((c.expected_tools || []).join(", ") || "RAG only")}</span>`;
    if (r && !r.running && !r.error) {
      toolsHtml = r.actualTools.length
        ? `<div class="tool-pills">${r.actualTools.map((t) => `<span class="tool-pill">${esc(t)}</span>`).join("")}</div>`
        : `<span class="tool-pill muted">${r.toolStatus === "RAG-Grounded" ? "RAG chunk" : "(none)"}</span>`;
    }

    let econHtml = `<span class="muted">Run to measure</span>`;
    if (r && !r.running && !r.error) {
      econHtml =
        `<div class="mono-num">₹${r.econ.apiCost.toFixed(4)}/turn · ₹${r.econ.per1k.toFixed(2)}/1k</div>` +
        `<div class="roi-good">${esc(r.econ.roiLabel)}</div>` +
        `<div class="econ-sub">${r.promptTok} in + ${r.outTok} out tok</div>`;
    }

    const latHtml = r && !r.running && !r.error
      ? `<div class="mono-num">${Math.round(r.totalMs)} ms</div><div class="econ-sub">RAG: ${Math.round(r.ragMs)} ms</div>`
      : (r?.error ? `<div class="econ-sub" style="color:var(--bad)">${esc(r.error)}</div>` : "");

    const replyBox = r?.reply ? `<div class="reply-preview">${esc(r.reply)}</div>` : "";
    const pgUrl = `playground.html?preset=${encodeURIComponent(c.preset || "msme")}&q=${encodeURIComponent(c.query || "")}`;

    return `<tr data-id="${esc(c.id)}">
      <td class="item-cell">
        <div class="item-title">${esc(c.name)}</div>
        <div class="item-sub">${esc(c.journey)} · ${esc(c.family_label || c.journey)}</div>
        <div class="item-q" title="${esc(c.query)}">${esc(c.query)}</div>
        ${replyBox}
      </td>
      <td>${typeBadge}</td>
      <td>${mrrHtml}</td>
      <td>${modelTxt}</td>
      <td>${toolsHtml}</td>
      <td>${econHtml}</td>
      <td>${statusBadgeHtml(r)}${latHtml}</td>
      <td>
        <div class="row-actions">
          <button type="button" class="btn btn-primary run-one" data-id="${esc(c.id)}" ${r?.running ? "disabled" : ""}>${r?.running ? "Running..." : "Run &#9654;"}</button>
          <a class="btn btn-ghost" href="${pgUrl}">Open in Playground &#8599;</a>
        </div>
      </td>
    </tr>`;
  }).join("");

  tbody.querySelectorAll(".run-one").forEach((btn) =>
    btn.addEventListener("click", () => runSingleCase(btn.dataset.id))
  );
  renderSummary();
}

async function runSingleCase(caseId) {
  const c = state.cases.find((x) => x.id === caseId);
  if (!c) return;
  const modelKey = $("model").value || "gemini-flash";
  const toolsOn = $("toolsEnabled").checked;
  const preset = PRESET_CONFIG[c.preset] || PRESET_CONFIG.msme;
  const useRag = state.knowledge === "rag";
  const sid = `matrix-${state.knowledge}-${c.id}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;

  state.results[c.id] = { running: true };
  renderTable();

  try {
    const r = await fetch(BASE + "/chat", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({
        session_id: sid,
        message: c.query,
        model_key: modelKey,
        mode: "batch",
        system_prompt: preset.system_prompt,
        response_length: "low",
        verbatim_turns: 6,
        use_context: state.knowledge === "ragless",
        use_rag: useRag,
        top_k: 4,
        rerank: false,
        temperature: 0.2,
        tools_enabled: toolsOn,
        enabled_tools: toolsOn ? preset.enabled_tools : [],
      }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.error || d.detail) {
      state.results[c.id] = {
        running: false,
        error: d.error || d.detail || `HTTP ${r.status}`,
        modelKey,
        expectedTools: c.expected_tools,
      };
    } else {
      const reply = d.text || "";
      const meta = d.meta || {};
      const lat = d.latency || {};
      const promptTok = Number(meta.prompt_tokens || 0);
      const outTok = reply ? Math.max(1, Math.round(reply.length / 4)) : 0;
      const actualTools = (meta.tool_calls || []).map((t) => t.name).filter(Boolean);
      const fc = checkFacts(c, reply);
      const tc = checkTools(c, actualTools, fc.pass, useRag);
      const econ = computeEconomics(modelKey, promptTok, outTok, c.mrr_inr);
      state.results[c.id] = {
        running: false,
        error: null,
        modelKey,
        reply,
        actualTools,
        expectedTools: c.expected_tools,
        toolStatus: tc.status,
        toolPass: tc.pass,
        factPass: fc.pass,
        factReasons: fc.reasons,
        promptTok,
        outTok,
        totalMs: Number(lat.total_ms || 0),
        ragMs: Number(lat.rag_ms || 0),
        econ,
      };
    }
  } catch (e) {
    state.results[c.id] = { running: false, error: e.message, modelKey, expectedTools: c.expected_tools };
  }
  renderTable();
}

async function runVisibleRows() {
  if (state.runningBatch) return;
  const rows = filteredCases();
  if (!rows.length) return;
  state.runningBatch = true;
  state.stopRequested = false;
  $("runAllBtn").disabled = true;
  $("stopBtn").hidden = false;

  for (let i = 0; i < rows.length; i++) {
    if (state.stopRequested) break;
    $("runState").textContent = `Running ${i + 1} / ${rows.length}: ${rows[i].name}...`;
    await runSingleCase(rows[i].id);
    if (state.stopRequested) break;
    if (i < rows.length - 1) {
      await new Promise((res) => setTimeout(res, 1500));
    }
  }

  state.runningBatch = false;
  $("runAllBtn").disabled = false;
  $("stopBtn").hidden = true;
  $("runState").textContent = state.stopRequested ? "Stopped." : `Completed ${rows.length} visible rows.`;
}

function downloadBlob(filename, content, type) {
  const blob = new Blob([content], { type });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function exportJson() {
  const rows = filteredCases().map((c) => ({ case: c, result: state.results[c.id] || null }));
  downloadBlob("justdial-test-matrix.json", JSON.stringify({ model: $("model").value, knowledge: state.knowledge, rows }, null, 2), "application/json");
}

function exportCsv() {
  const hdr = ["id", "name", "item_type", "journey", "family", "mrr_inr", "model", "actual_tools", "status", "total_ms", "rag_ms", "api_cost_inr", "inr_per_1k", "roi_label"];
  const lines = [hdr.join(",")];
  for (const c of filteredCases()) {
    const r = state.results[c.id];
    const cols = [
      c.id,
      c.name,
      c.item_type,
      c.journey,
      c.family_label || "",
      c.mrr_inr == null ? "" : c.mrr_inr,
      r?.modelKey || $("model").value || "",
      r?.actualTools ? r.actualTools.join(";") : "",
      r ? (r.error ? "Error" : r.toolStatus) : "Not run",
      r && !r.error ? Math.round(r.totalMs) : "",
      r && !r.error ? Math.round(r.ragMs) : "",
      r && !r.error ? r.econ.apiCost.toFixed(6) : "",
      r && !r.error ? r.econ.per1k.toFixed(2) : "",
      r && !r.error ? r.econ.roiLabel : "",
    ].map((v) => `"${String(v).replace(/"/g, '""')}"`);
    lines.push(cols.join(","));
  }
  downloadBlob("justdial-test-matrix.csv", lines.join("\n"), "text/csv;charset=utf-8");
}

async function refreshHealth() {
  try {
    const d = await (await fetch(BASE + "/health")).json();
    updateKeyBanner(d.keys_env || {});
  } catch {}
}

async function loadModels() {
  try {
    const d = await (await fetch(BASE + "/models", { headers: authHeaders() })).json();
    $("model").innerHTML = (d.models || []).map((m) => `<option value="${esc(m.key)}">${esc(m.label)}${m.available ? "" : " (no key)"}</option>`).join("");
    if ([...$("model").options].some((o) => o.value === "gemini-flash")) $("model").value = "gemini-flash";
  } catch {
    $("model").innerHTML = `<option value="gemini-flash">Gemini - flash lite (3.5)</option>`;
  }
}

async function loadMatrix() {
  try {
    const r = await fetch(BASE + "/evals/matrix");
    const d = await r.json();
    state.cases = d.cases || [];
    state.families = d.families || [];
    $("familyFilter").innerHTML =
      `<option value="all">All 5 Families (${state.cases.filter((x) => x.item_type === "Product SKU").length} SKUs)</option>` +
      state.families.map((f) => `<option value="${esc(f.id)}">${esc(f.label)}</option>`).join("");
    setStatus(`${d.summary?.product_count || 18} SKUs · ${d.summary?.service_count || 10} Services`, true);
    renderTable();
  } catch (e) {
    setStatus("unavailable", false);
    $("matrixBody").innerHTML = `<tr><td colspan="8" class="empty-row">Failed to load matrix: ${esc(e.message)}</td></tr>`;
  }
}

function initSettings() {
  const dlg = $("settings");
  $("settingsBtn").addEventListener("click", () => {
    $("k_openai").value = state.keys.openai || "";
    $("k_gemini").value = state.keys.gemini || "";
    $("k_elevenlabs").value = state.keys.elevenlabs || "";
    $("k_deepgram").value = state.keys.deepgram || "";
    $("k_cartesia").value = state.keys.cartesia || "";
    $("apiBase").value = BASE;
    dlg.showModal();
  });
  dlg.addEventListener("close", () => {
    if (dlg.returnValue !== "save") return;
    state.keys = {
      ...state.keys,
      openai: $("k_openai").value.trim(),
      gemini: $("k_gemini").value.trim(),
      elevenlabs: $("k_elevenlabs").value.trim(),
      deepgram: $("k_deepgram").value.trim(),
      cartesia: $("k_cartesia").value.trim(),
    };
    localStorage.setItem(LS_KEYS, JSON.stringify(state.keys));
    if ($("apiBase").value.trim()) {
      BASE = $("apiBase").value.trim().replace(/\/+$/, "");
      localStorage.setItem(LS_BASE, BASE);
    }
    refreshHealth(); loadModels(); loadMatrix();
  });
}

function init() {
  document.querySelectorAll("#journeyFilter button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("#journeyFilter button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.journey = b.dataset.j;
      if (state.journey !== "all" && state.journey !== "merchant") {
        state.family = "all";
        $("familyFilter").value = "all";
      }
      renderTable();
    })
  );
  $("familyFilter").addEventListener("change", (e) => {
    state.family = e.target.value;
    if (state.family !== "all" && state.journey !== "merchant") {
      state.journey = "merchant";
      document.querySelectorAll("#journeyFilter button").forEach((x) =>
        x.classList.toggle("active", x.dataset.j === "merchant")
      );
    }
    renderTable();
  });
  document.querySelectorAll("#knowledge button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("#knowledge button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.knowledge = b.dataset.v;
    })
  );
  $("model").addEventListener("change", () => renderTable());
  $("runAllBtn").addEventListener("click", runVisibleRows);
  $("stopBtn").addEventListener("click", () => { state.stopRequested = true; });
  $("exportCsvBtn").addEventListener("click", exportCsv);
  $("exportJsonBtn").addEventListener("click", exportJson);
  $("bannerKeysBtn").addEventListener("click", () => $("settingsBtn").click());

  initSettings();
  updateKeyBanner();
  Promise.all([refreshHealth(), loadModels(), loadMatrix()]);
}

init();
