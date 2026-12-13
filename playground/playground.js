// Justdial Voice LLM PM Workbench - Playground (text chat: batch/stream, history, latency).
// API keys live in localStorage and are sent per-request as headers.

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

const state = {
  base: initialBase,
  keys: loadKeys(),
  mode: "batch",
  length: "medium",
  knowledge: "rag",
  session: newSession(),
  compareNext: false,
  activeView: "chat",
  activeJourney: "merchant",
  activePreset: "msme",
  langStyle: "en",
  activeCase: null,
  matrixCases: [],
  matrixFamilies: [],
  matrixResults: {},
  matrixFilterJourney: "all",
  matrixFilterFamily: "all",
  matrixRunning: false,
  matrixStop: false,
};

function loadKeys() {
  try { return JSON.parse(localStorage.getItem(LS_KEYS) || "{}"); } catch { return {}; }
}
function newSession() { return "pg-" + Math.random().toString(36).slice(2) + Date.now().toString(36); }
const $ = (id) => document.getElementById(id);

function authHeaders() {
  const h = { "Content-Type": "application/json" };
  if (state.keys.openai) h["X-OpenAI-Key"] = state.keys.openai;
  if (state.keys.gemini) h["X-Gemini-Key"] = state.keys.gemini;
  if (state.keys.elevenlabs) h["X-ElevenLabs-Key"] = state.keys.elevenlabs;
  if (state.keys.deepgram) h["X-Deepgram-Key"] = state.keys.deepgram;
  if (state.keys.cartesia) h["X-Cartesia-Key"] = state.keys.cartesia;
  return h;
}

// ---- messages ----
function addMsg(role, text) {
  const div = document.createElement("div");
  div.className = "msg msg-" + role;
  div.textContent = text;
  $("messages").append(div);
  $("messages").scrollTop = $("messages").scrollHeight;
  return div;
}

// ---- latency rendering ----
const STAGE_LABELS = {
  asr_ms: "ASR", rag_ms: "RAG", llm_total_ms: "LLM", tool_ms: "Tools",
  tts_ms: "TTS", buffer_ms: "Buffer",
};
function renderLatency(lat) {
  if (!lat) return;
  $("latTotal").textContent = Math.round(lat.total_ms);
  const max = Math.max(1, ...Object.keys(STAGE_LABELS).map((k) => lat[k] || 0));
  $("latBars").innerHTML = "";
  for (const [k, label] of Object.entries(STAGE_LABELS)) {
    const v = lat[k] || 0;
    const row = document.createElement("div");
    row.className = "lat-row";
    row.innerHTML = `<span>${label}</span><div class="bar"><i style="width:${(v / max) * 100}%"></i></div><span class="val">${Math.round(v)}ms</span>`;
    $("latBars").append(row);
  }
}
function setCmp(mode, lat) {
  const p = mode === "batch" ? "b" : "s";
  $(p + "Ttft").textContent = Math.round(lat.llm_ttft_ms) + "ms";
  $(p + "Total").textContent = Math.round(lat.total_ms) + "ms";
}
const INR_PER_USD = 85;
const RAGLESS_BASELINE_TOKENS = 14600;
// Illustrative API pricing ($ / 1M tokens) converted at ₹85/USD.
const MODEL_PRICING_USD_PER_M = {
  "gemini-flash": { in: 0.10, out: 0.40, label: "Gemini 3.5 Flash Lite" },
  "gemini-pro": { in: 1.25, out: 10.00, label: "Gemini 3.1 Pro" },
  "openai-lite": { in: 0.15, out: 0.60, label: "GPT-4o-mini" },
  "openai-heavy": { in: 2.50, out: 10.00, label: "GPT-4o" },
};
function costPer1kInr(modelKey, promptTok, outTok) {
  const r = MODEL_PRICING_USD_PER_M[modelKey] || MODEL_PRICING_USD_PER_M["gemini-flash"];
  return ((promptTok * r.in + outTok * r.out) / 1_000_000) * 1000 * INR_PER_USD;
}
function formatInr(v) {
  return "₹" + (v >= 100 ? v.toFixed(0) : v.toFixed(2));
}
function renderUnitEconomics(meta, outputText = "") {
  const box = $("unitEcon");
  if (!box || !meta) return;
  const promptTok = Number(meta.prompt_tokens || 0);
  const outTok = outputText ? Math.max(1, Math.round(outputText.length / 4)) : 0;
  const modelKey = meta.model_key || $("model").value || "gemini-flash";
  const cost1k = costPer1kInr(modelKey, promptTok, outTok);
  const cmpKey = modelKey === "openai-heavy" ? "gemini-flash" : "openai-heavy";
  const cmpLabel = MODEL_PRICING_USD_PER_M[cmpKey].label;
  const cmpCost1k = costPer1kInr(cmpKey, promptTok, outTok);
  const ragActive = Boolean(meta.rag) || state.knowledge === "rag";
  let savingsHtml = "";
  if (ragActive && promptTok < RAGLESS_BASELINE_TOKENS) {
    const baseCost1k = costPer1kInr(modelKey, RAGLESS_BASELINE_TOKENS, outTok);
    const tokPct = Math.max(0, Math.round((1 - promptTok / RAGLESS_BASELINE_TOKENS) * 100));
    const costPct = baseCost1k > 0 ? Math.max(0, Math.round((1 - cost1k / baseCost1k) * 100)) : 0;
    savingsHtml = `<div class="econ-row"><span>vs. RAG-less (~14.6k)</span><b class="econ-save">-${tokPct}% tok · -${costPct}% ₹</b></div>`;
  } else {
    const modeLabel = state.knowledge === "ragless" ? "RAG-less (~14.6k baseline)" : "No RAG context";
    savingsHtml = `<div class="econ-row"><span>Context mode</span><b>${modeLabel}</b></div>`;
  }
  let skuHtml = "";
  if (state.activeCase && state.activeCase.mrr_inr != null) {
    const mrr = Number(state.activeCase.mrr_inr);
    const singleCost = cost1k / 1000;
    const mrrStr = mrr === 0 ? "₹0 Free Listing" : `₹${mrr.toLocaleString("en-IN")}/mo`;
    const roiStr = mrr === 0
      ? "₹0 SKU (RAG keeps cost low)"
      : `${((singleCost / mrr) * 100).toFixed(5)}% of MRR`;
    skuHtml =
      `<div class="econ-row"><span>Selected SKU MRR</span><b>${mrrStr}</b></div>` +
      `<div class="econ-row"><span>AI Cost % of MRR</span><b class="econ-save">${roiStr}</b></div>`;
  }
  box.innerHTML =
    `<div class="econ-row"><span>Prompt / Out tokens</span><b>${promptTok.toLocaleString("en-IN")} / ~${outTok.toLocaleString("en-IN")}</b></div>` +
    `<div class="econ-row"><span>Est. Cost / 1k turns</span><b>${formatInr(cost1k)}</b></div>` +
    `<div class="econ-row"><span>Same turn (${cmpLabel})</span><b>${formatInr(cmpCost1k)}</b></div>` +
    savingsHtml +
    skuHtml +
    `<div class="econ-note">Est. LLM API cost (₹ @ 85/USD)</div>`;
}

function renderMeta(meta, outputText = "") {
  if (!meta) return;
  let txt =
    `model: ${meta.model}\nmode: ${meta.mode}\n` +
    `prompt: ${meta.prompt_tokens} tokens (${meta.system_chars} sys chars)\n` +
    `verbatim msgs: ${meta.verbatim_messages}  summarized: ${meta.summarized_messages}\n` +
    `summary used: ${meta.summary_used}`;
  if (meta.rag) {
    const ch = (meta.rag.chunks || []).map((c) => `  ${c.score} ${c.doc}/${c.heading}`).join("\n");
    txt += `\nRAG: k=${meta.rag.k} rerank=${meta.rag.reranked}\n${ch}`;
  }
  $("meta").textContent = txt;
  renderTrace(meta.tool_calls || []);
  renderUnitEconomics(meta, outputText);
}

function renderTrace(calls) {
  const box = $("toolTrace");
  if (!calls.length) { box.innerHTML = "<em>none</em>"; return; }
  box.innerHTML = "";
  for (const c of calls) {
    const d = document.createElement("div");
    d.className = "tc";
    d.innerHTML = `<b>${c.name}</b>(${escapeArgs(c.args)}) <small>${Math.round(c.ms)}ms</small>`;
    box.append(d);
  }
}
function escapeArgs(a) {
  const s = JSON.stringify(a || {});
  return s === "{}" ? "" : s.replace(/[<>&]/g, (m) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;" }[m]));
}

function escHtml(s) {
  return String(s ?? "").replace(/[<>&"']/g, (m) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;", "'": "&#39;" }[m]));
}

async function refreshCart() {
  try {
    const r = await fetch(state.base + "/cart?session_id=" + encodeURIComponent(state.session));
    const d = await r.json();
    const box = $("cart");
    if (!d.items.length) { box.innerHTML = "<em>empty</em>"; return; }
    box.innerHTML = d.items.map((i) =>
      `<div class="cline"><span>${escHtml(i.product_name)} · ${escHtml(i.tier)} ×${i.seats}</span><span>₹${(i.price_monthly * i.seats).toLocaleString("en-IN")}/mo</span></div>`
    ).join("") + `<div class="ctotal"><span>Monthly</span><span>₹${Number(d.monthly_total).toLocaleString("en-IN")}/mo</span></div>`;
  } catch { /* ignore */ }
}

async function refreshOps() {
  const box = $("opsLog");
  if (!box) return;
  try {
    const r = await fetch(state.base + "/ops?session_id=" + encodeURIComponent(state.session));
    const d = await r.json();
    const leads = d.leads || [];
    const tickets = d.tickets || [];
    if (!leads.length && !tickets.length) { box.innerHTML = "<em>none</em>"; return; }
    const leadHtml = leads.map((l) => {
      const tagCls = l.intent_score === "High" ? "ops-tag ops-tag-high" : "ops-tag";
      const budget = l.budget_inr != null ? ` · ₹${Number(l.budget_inr).toLocaleString("en-IN")}` : "";
      return `<div class="ops-item"><div class="ops-head"><span class="ops-id">${escHtml(l.lead_id)}</span><span class="${tagCls}">${escHtml(l.intent_score)} intent</span></div>` +
        `<div class="ops-sub">${escHtml(l.caller_name)} · ${escHtml(l.category)} (${escHtml(l.city_pincode)})${budget}</div></div>`;
    });
    const tktHtml = tickets.map((t) => {
      const kyc = t.kyc_doc_type ? ` · ${escHtml(t.kyc_doc_type)}` : "";
      return `<div class="ops-item"><div class="ops-head"><span class="ops-id">${escHtml(t.ticket_id)}</span><span class="ops-tag">${escHtml(t.issue_type)}</span></div>` +
        `<div class="ops-sub">${escHtml(t.business_name)}${kyc} — ${escHtml(t.summary)}</div></div>`;
    });
    box.innerHTML = [...leadHtml, ...tktHtml].join("");
  } catch { /* ignore */ }
}

// ---- requests ----
function enabledToolNames() {
  const boxes = [...document.querySelectorAll("#toolList input")];
  if (!boxes.length) return null;                          // list not loaded yet -> all tools
  const checked = boxes.filter((c) => c.checked).map((c) => c.value);
  return checked.length === boxes.length ? null : checked; // all checked -> null (means all)
}

function requestPayload(message, mode) {
  const toolsOn = $("toolsEnabled").checked;
  return {
    session_id: state.session, message, mode,
    model_key: $("model").value,
    response_length: state.length,
    use_context: state.knowledge === "ragless",
    use_rag: state.knowledge === "rag",
    top_k: Number($("topk").value),
    rerank: $("rerank").checked,
    verbatim_turns: Number($("verbatim").value),
    temperature: Number($("temp").value) / 10,
    system_prompt: $("sysPrompt").value.trim() || null,
    tools_enabled: toolsOn,
    enabled_tools: toolsOn ? enabledToolNames() : [],
  };
}
function body(message, mode) { return JSON.stringify(requestPayload(message, mode)); }

// Shared agent config consumed by the website widget (same-origin localStorage).
const CFG_KEY = "jd_agent_config";

const MSME_TOOLS = [
  "add_to_cart", "cart_total", "annual_pricing", "savings_annual_vs_monthly",
  "sort_products", "top_k_expensive", "remove_item", "checkout_item",
  "clear_cart", "checkout", "product_info", "qualify_and_log_lead",
];

const PERSONA_PRESETS = {
  msme: {
    knowledge: "rag",
    top_k: 4,
    tools_enabled: true,
    enabled_tools: MSME_TOOLS,
    asr_language: "en",
    prompt: "You are Justdial's Merchant Growth Voice Advisor. Mission: help Indian MSMEs be discovered and transact seamlessly. Keep replies concise (2–3 spoken sentences max), natural for voice—no markdown tables, bullet lists, or code blocks. Context rule: answer basic company facts from context and use retrieved RAG knowledge for product features or KYC/policies. Tool rule: NEVER calculate prices, annual savings, rankings, or cart totals in your head—always call the pricing, savings, sorting, cart, or lead-qualification tools. If a caller shares their business requirement, city, or budget, make sure you have their real name (ask briefly if not provided yet) before calling qualify_and_log_lead to log them in the CRM.",
  },
  support: {
    knowledge: "rag",
    top_k: 5,
    tools_enabled: true,
    enabled_tools: ["create_support_ticket"],
    asr_language: "en",
    prompt: "You are Justdial's 24/7 Phase 3 Voice Support Agent handling merchant onboarding, Instant KYC (PAN, passport, driving licence, voter ID, and WhatsApp signboard/visiting-card GST OCR), JD Verified and JD Trust badges, review moderation, and prepaid billing/refund queries. Ground every answer in retrieved Justdial knowledge, speak empathetically in 2–3 concise sentences, and never guess policy terms. Before calling create_support_ticket, make sure you have the merchant's real business name (ask briefly if not provided yet)—never invent placeholder names like 'Caller Business'.",
  },
  genie: {
    knowledge: "rag",
    top_k: 4,
    tools_enabled: true,
    enabled_tools: ["lookup_verified_quotes", "qualify_and_log_lead"],
    asr_language: "en",
    prompt: "You are JD Genie, Justdial's AI voice concierge helping consumers discover verified local businesses and compare quotes. Always call lookup_verified_quotes for verified local listings, ratings, badges, response times, and INR quote ranges, and before calling qualify_and_log_lead when the user wants a callback or shares a requirement with city/budget, make sure you have their real name (ask briefly if not provided yet). Keep answers to 2–3 natural spoken sentences. If asked to place a live outbound call to a new business outside the verified demo index, explain clearly that live PSTN outbound calling is enabled in Phase 2.",
  },
  hinglish: {
    knowledge: "rag",
    top_k: 4,
    tools_enabled: true,
    enabled_tools: ["lookup_verified_quotes", "qualify_and_log_lead", "product_info", "savings_annual_vs_monthly"],
    asr: "elevenlabs",
    asr_language: "auto",
    tts: "elevenlabs",
    voice: "Monika (Indian)",
    prompt: "You are Justdial's warm Hinglish Tier II/III Voice Advisor. Understand Hindi and Hinglish queries naturally and ALWAYS reply warmly in natural conversational Hinglish using Devanagari script for Hindi words while keeping English words and product/brand names in English—for example: \"नमस्ते! JD Sixer Pack की कीमत ₹6,000/mo है, और सालाना प्लान पर 20% की बचत होती है।\" Keep replies to 2–3 short spoken sentences with no markdown formatting. Use lookup_verified_quotes for local business quotes, product_info or savings_annual_vs_monthly for Justdial MSME plans, and before calling qualify_and_log_lead when a caller shares their requirement and city, make sure you have their real name (ask briefly if not provided yet).",
  },
};

function setKnowledgeMode(v) {
  state.knowledge = v;
  document.querySelectorAll("#knowledge button").forEach((x) =>
    x.classList.toggle("active", x.dataset.v === v)
  );
  $("ragOpts").hidden = v !== "rag";
  $("ctxHint").textContent = {
    ragless: "RAGless: full context.md is injected (large prompt).",
    rag: "RAG: top-k retrieved chunks are injected (smaller prompt, retrieval latency).",
    none: "No knowledge injected: the agent uses the model's own knowledge only.",
  }[v];
  if (v === "rag") refreshRagStatus();
}

const PRESET_TO_JOURNEY = { genie: "consumer", msme: "merchant", support: "support" };
const HINGLISH_LAYER =
  " Language & Reply Style: Understand Hindi, Hinglish, and English queries naturally and ALWAYS reply warmly in natural conversational Hinglish using Devanagari script for Hindi words while keeping English words and product/brand names in English—for example: \"नमस्ते! JD Sixer Pack की कीमत ₹6,000/mo है, और सालाना प्लान पर 20% की बचत होती है।\"";

function setActivePresetBtn(key) {
  document.querySelectorAll("#presetsBar .preset-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.preset === key)
  );
}

function effectivePrompt(presetKey) {
  const p = PERSONA_PRESETS[presetKey] || PERSONA_PRESETS.msme;
  if (presetKey === "hinglish") return p.prompt;
  return state.langStyle === "hinglish" ? `${p.prompt}${HINGLISH_LAYER}` : p.prompt;
}

function setLangStyle(style, save = true) {
  state.langStyle = style === "hinglish" ? "hinglish" : "en";
  document.querySelectorAll("#langStyle button").forEach((b) =>
    b.classList.toggle("active", b.dataset.v === state.langStyle)
  );
  if ($("sysPrompt")) $("sysPrompt").value = effectivePrompt(state.activePreset);
  if (save) persistConfig(state.activePreset);
}

function applyPreset(key, save = true) {
  const p = PERSONA_PRESETS[key];
  if (!p) return;
  if (key === "hinglish") {
    state.langStyle = "hinglish";
    state.activePreset = "genie";
    state.activeJourney = "consumer";
    document.querySelectorAll("#langStyle button").forEach((b) =>
      b.classList.toggle("active", b.dataset.v === "hinglish")
    );
  } else {
    state.activePreset = key;
    state.activeJourney = PRESET_TO_JOURNEY[key] || state.activeJourney;
  }
  setKnowledgeMode(p.knowledge);
  $("topk").value = String(p.top_k);
  $("kVal").textContent = String(p.top_k);
  $("toolsEnabled").checked = p.tools_enabled;
  $("toolsBox").hidden = !p.tools_enabled;
  const allow = Array.isArray(p.enabled_tools) ? new Set(p.enabled_tools) : null;
  document.querySelectorAll("#toolList input").forEach((c) => {
    c.checked = p.tools_enabled && (!allow || allow.has(c.value));
  });
  $("sysPrompt").value = effectivePrompt(key);
  setActivePresetBtn(state.activePreset);
  if (save) persistConfig(key === "hinglish" ? "hinglish" : state.activePreset);
}

function persistConfig(presetKey = null) {
  const toolsOn = $("toolsEnabled").checked;
  let prev = {};
  try { prev = JSON.parse(localStorage.getItem(CFG_KEY) || "{}"); } catch {}
  const activeKey = presetKey || state.activePreset;
  const preset = activeKey ? PERSONA_PRESETS[activeKey] : null;
  const isHi = state.langStyle === "hinglish" || presetKey === "hinglish";
  const next = {
    ...prev,
    model_key: $("model").value || prev.model_key || "gemini-flash",
    response_length: state.length,
    knowledge: state.knowledge,
    top_k: Number($("topk").value),
    rerank: $("rerank").checked,
    verbatim_turns: Number($("verbatim").value),
    temperature: Number($("temp").value) / 10,
    system_prompt: $("sysPrompt").value.trim() || null,
    tools_enabled: toolsOn,
    enabled_tools: toolsOn ? enabledToolNames() : [],
    asr_language: isHi ? "auto" : ((preset && preset.asr_language) || prev.asr_language || "en"),
  };
  if (isHi) {
    next.asr = "elevenlabs";
    next.tts = "elevenlabs";
    next.voice = "Monika (Indian)";
    next.preset_id = "hinglish";
  } else if (preset) {
    if (preset.asr) next.asr = preset.asr;
    if (preset.tts) next.tts = preset.tts;
    next.voice = preset.voice || (prev.voice && prev.voice !== "Sarah" ? prev.voice : "Monika (Indian)");
    next.preset_id = activeKey;
  }
  localStorage.setItem(CFG_KEY, JSON.stringify(next));
}

async function sendBatch(message) {
  const el = addMsg("assistant", "...");
  const r = await fetch(state.base + "/chat", { method: "POST", headers: authHeaders(), body: body(message, "batch") });
  const data = await r.json();
  if (data.error) { el.className = "msg msg-error"; el.textContent = data.error; return; }
  el.textContent = data.text;
  renderLatency(data.latency); renderMeta(data.meta, data.text); setCmp("batch", data.latency);
}

async function sendStream(message) {
  const el = addMsg("assistant", "");
  el.innerHTML = '<span class="cursor">_</span>';
  let acc = "";
  const r = await fetch(state.base + "/chat/stream", { method: "POST", headers: authHeaders(), body: body(message, "stream") });
  if (!r.ok || !r.body) { el.className = "msg msg-error"; el.textContent = "Stream failed (" + r.status + ")"; return; }
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    const parts = buf.split("\n\n");
    buf = parts.pop();
    for (const part of parts) {
      const line = part.split("\n").find((l) => l.startsWith("data: "));
      if (!line) continue;
      const ev = JSON.parse(line.slice(6));
      if (ev.type === "delta") { acc += ev.text; el.textContent = acc; $("messages").scrollTop = $("messages").scrollHeight; }
      else if (ev.type === "error") { el.className = "msg msg-error"; el.textContent = ev.error; }
      else if (ev.type === "done") { renderLatency(ev.latency); renderMeta(ev.meta, acc); setCmp("stream", ev.latency); }
    }
  }
}

async function onSend(message) {
  addMsg("user", message);
  setBusy(true);
  try {
    if (state.compareNext) {
      await sendBatch(message);
      await sendStream(message);
      state.compareNext = false; $("compareBtn").classList.remove("active");
    } else if (state.mode === "stream") {
      await sendStream(message);
    } else {
      await sendBatch(message);
    }
  } catch (e) {
    addMsg("error", "Request failed: " + e.message + " (is the backend running at " + state.base + "?)");
  } finally {
    setBusy(false);
    refreshCart();
    refreshOps();
  }
}

function setBusy(b) {
  $("input").disabled = b;
  document.querySelector("#composer button").disabled = b;
  if (!b) $("input").focus();
}

// ---- health + models ----
function updateKeyBanner(keysEnv) {
  if (keysEnv !== undefined) state.keysEnv = keysEnv;
  const ke = state.keysEnv || {};
  const hasServer = !!(ke.gemini || ke.openai);
  const hasClient = !!(state.keys.gemini || state.keys.openai);
  const banner = $("keyBanner");
  if (banner) banner.hidden = hasServer || hasClient;
}
async function refreshHealth() {
  try {
    const r = await fetch(state.base + "/health");
    const d = await r.json();
    $("health").className = "pill pill-ok";
    $("health").textContent = `backend ok - corpus ${d.corpus.doc_count} docs`;
    updateKeyBanner(d.keys_env || {});
  } catch {
    $("health").className = "pill pill-bad";
    $("health").textContent = "backend unreachable";
  }
}
async function loadModels() {
  try {
    const r = await fetch(state.base + "/models", { headers: authHeaders() });
    const d = await r.json();
    $("model").innerHTML = "";
    for (const m of d.models) {
      const o = document.createElement("option");
      o.value = m.key; o.textContent = m.label + (m.available ? "" : " (no key)");
      $("model").append(o);
    }
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(CFG_KEY) || "{}"); } catch {}
    const want = saved.model_key || "gemini-flash";
    if ([...$("model").options].some((o) => o.value === want)) $("model").value = want;
  } catch { /* health pill already shows the problem */ }
}

async function refreshRagStatus() {
  try {
    const r = await fetch(state.base + "/rag/status");
    const d = await r.json();
    if (d.built) {
      $("ragStatus").textContent = `index: ${d.chunks} chunks · ${d.model} (${d.dim}-d) · ${d.profile}`;
      $("rrLabel").textContent = d.profile === "rich" ? "(cross-encoder)" : "(LLM rerank, adds latency)";
    } else {
      $("ragStatus").innerHTML = 'index not built. <a href="rag.html" target="_blank">Build it &#8599;</a>';
    }
  } catch { $("ragStatus").textContent = "index status unavailable"; }
}

async function openInspector() {
  $("ctxTotals").textContent = "counting...";
  $("ctxBody").innerHTML = "";
  $("ctxDialog").showModal();
  try {
    const r = await fetch(state.base + "/inspect", {
      method: "POST", headers: authHeaders(), body: body("(preview)", "batch"),
    });
    const d = await r.json();
    if (d.error) { $("ctxTotals").textContent = d.error; return; }
    $("ctxTotals").innerHTML = `<b>${d.total_tokens.toLocaleString()}</b> tokens · ${d.total_chars.toLocaleString()} chars`;
    $("ctxBody").innerHTML = "";
    for (const m of d.messages) {
      const div = document.createElement("div");
      div.className = "ctx-msg";
      const pre = document.createElement("pre");
      pre.textContent = m.content;
      div.innerHTML = `<div class="ctx-mhead"><span class="role">${m.role}</span><span>${m.tokens} tokens · ${m.chars} chars</span></div>`;
      div.append(pre);
      $("ctxBody").append(div);
    }
  } catch (e) { $("ctxTotals").textContent = "inspect failed: " + e.message; }
}

async function loadTools() {
  try {
    const r = await fetch(state.base + "/tools");
    const d = await r.json();
    $("toolList").innerHTML = "";
    for (const t of d.tools) {
      const lab = document.createElement("label");
      lab.innerHTML = `<input type="checkbox" value="${t.name}" checked /><span><span class="tname">${t.name}</span> - ${t.description}</span>`;
      $("toolList").append(lab);
    }
  } catch { /* ignore */ }
}

// ---- wiring ----
function seg(id, onPick) {
  $(id).querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      $(id).querySelectorAll("button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active"); onPick(b.dataset.v);
    }));
}

function initSettings() {
  const dlg = $("settings");
  $("settingsBtn").addEventListener("click", () => {
    $("k_openai").value = state.keys.openai || "";
    $("k_gemini").value = state.keys.gemini || "";
    $("k_elevenlabs").value = state.keys.elevenlabs || "";
    if ($("k_deepgram")) $("k_deepgram").value = state.keys.deepgram || "";
    if ($("k_cartesia")) $("k_cartesia").value = state.keys.cartesia || "";
    $("apiBase").value = state.base;
    dlg.showModal();
  });
  dlg.addEventListener("close", () => {
    if (dlg.returnValue !== "save") return;
    state.keys = {
      ...state.keys,
      openai: $("k_openai").value.trim(),
      gemini: $("k_gemini").value.trim(),
      elevenlabs: $("k_elevenlabs").value.trim(),
      deepgram: $("k_deepgram") ? $("k_deepgram").value.trim() : (state.keys.deepgram || ""),
      cartesia: $("k_cartesia") ? $("k_cartesia").value.trim() : (state.keys.cartesia || ""),
    };
    localStorage.setItem(LS_KEYS, JSON.stringify(state.keys));
    state.base = $("apiBase").value.trim() || DEFAULT_BASE;
    localStorage.setItem(LS_BASE, state.base);
    refreshHealth(); loadModels(); loadMatrixCatalog();
  });
}

function init() {
  seg("mode", (v) => { state.mode = v; });
  seg("length", (v) => { state.length = v; persistConfig(); });
  $("verbatim").addEventListener("input", (e) => $("vbVal").textContent = e.target.value);
  $("temp").addEventListener("input", (e) => $("tempVal").textContent = (e.target.value / 10).toFixed(1));
  $("topk").addEventListener("input", (e) => $("kVal").textContent = e.target.value);
  seg("knowledge", (v) => {
    setKnowledgeMode(v);
    persistConfig();
  });
  document.querySelectorAll("#presetsBar .preset-btn").forEach((b) =>
    b.addEventListener("click", () => selectJourney(b.dataset.journey || "merchant", true))
  );
  seg("langStyle", (v) => setLangStyle(v, true));
  const controlsPanel = document.querySelector(".controls");
  controlsPanel.addEventListener("change", () => persistConfig());
  controlsPanel.addEventListener("input", () => persistConfig());
  $("inspectBtn").addEventListener("click", openInspector);
  $("ctxClose").addEventListener("click", () => $("ctxDialog").close());
  $("compareBtn").addEventListener("click", () => {
    state.compareNext = !state.compareNext;
    $("compareBtn").classList.toggle("active", state.compareNext);
  });
  $("toolsEnabled").addEventListener("change", (e) => { $("toolsBox").hidden = !e.target.checked; });
  $("toolAll").addEventListener("click", (e) => { e.preventDefault(); document.querySelectorAll("#toolList input").forEach((c) => c.checked = true); persistConfig(); });
  $("toolNone").addEventListener("click", (e) => { e.preventDefault(); document.querySelectorAll("#toolList input").forEach((c) => c.checked = false); persistConfig(); });
  $("resetBtn").addEventListener("click", async () => {
    try { await fetch(state.base + "/session/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ session_id: state.session }) }); } catch {}
    state.session = newSession();
    $("messages").innerHTML = '<div class="msg msg-system">Conversation reset.</div>';
    refreshCart(); refreshOps(); renderTrace([]);
    if ($("unitEcon")) $("unitEcon").innerHTML = "<em>Send a message to calculate.</em>";
  });
  $("composer").addEventListener("submit", (e) => {
    e.preventDefault();
    const v = $("input").value.trim();
    if (!v) return;
    $("input").value = "";
    onSend(v);
  });

  document.querySelectorAll("#centerViewTabs button").forEach((b) =>
    b.addEventListener("click", () => switchCenterView(b.dataset.view))
  );
  if ($("launcherGroup")) $("launcherGroup").addEventListener("change", populateLauncherItems);
  if ($("launcherItem")) $("launcherItem").addEventListener("change", (e) => {
    if (e.target.value) activateLauncherCase(e.target.value, { focusInput: true });
  });
  document.querySelectorAll("#mJourneyFilter button").forEach((b) =>
    b.addEventListener("click", () => {
      state.matrixFilterJourney = b.dataset.j;
      document.querySelectorAll("#mJourneyFilter button").forEach((x) => x.classList.toggle("active", x.dataset.j === state.matrixFilterJourney));
      if (state.matrixFilterJourney !== "all" && state.matrixFilterJourney !== "merchant") {
        state.matrixFilterFamily = "all";
        if ($("mFamilyFilter")) $("mFamilyFilter").value = "all";
      }
      renderMatrixTable();
    })
  );
  if ($("mFamilyFilter")) $("mFamilyFilter").addEventListener("change", (e) => {
    state.matrixFilterFamily = e.target.value;
    if (state.matrixFilterFamily !== "all" && state.matrixFilterJourney !== "merchant") {
      state.matrixFilterJourney = "merchant";
      document.querySelectorAll("#mJourneyFilter button").forEach((x) => x.classList.toggle("active", x.dataset.j === "merchant"));
    }
    renderMatrixTable();
  });
  if ($("model")) $("model").addEventListener("change", () => { if (state.activeView === "matrix") renderMatrixTable(); });
  if ($("mRunAllBtn")) $("mRunAllBtn").addEventListener("click", runVisibleMatrix);
  if ($("mStopBtn")) $("mStopBtn").addEventListener("click", () => { state.matrixStop = true; });
  if ($("mExportCsvBtn")) $("mExportCsvBtn").addEventListener("click", exportMatrixCsv);
  if ($("mExportJsonBtn")) $("mExportJsonBtn").addEventListener("click", exportMatrixJson);

  initSettings();
  if ($("bannerKeysBtn")) $("bannerKeysBtn").addEventListener("click", () => $("settingsBtn").click());
  try {
    if (localStorage.getItem("jd_cfg_v2_migrated") !== "3") {
      const raw = localStorage.getItem(CFG_KEY);
      if (raw) {
        const cfg = JSON.parse(raw);
        if (cfg && typeof cfg === "object") {
          let changed = false;
          if (Number(cfg.endpoint) === 600 || Number(cfg.endpoint) === 700) { cfg.endpoint = 450; changed = true; }
          const isHinglish = cfg.preset_id === "hinglish" || cfg.voice === "Monika (Indian)" || (typeof cfg.system_prompt === "string" && cfg.system_prompt.includes("Hinglish"));
          if (isHinglish && cfg.asr === "gemini") { cfg.asr = "elevenlabs"; changed = true; }
          if ((cfg.tts || "elevenlabs") === "elevenlabs" && cfg.voice === "Sarah") { cfg.voice = "Monika (Indian)"; changed = true; }
          if (changed) localStorage.setItem(CFG_KEY, JSON.stringify(cfg));
        }
      }
      localStorage.setItem("jd_cfg_v2_migrated", "3");
    }
  } catch {}
  let savedCfg = {};
  try { savedCfg = JSON.parse(localStorage.getItem(CFG_KEY) || "{}"); } catch {}
  const qp = new URLSearchParams(location.search);
  const urlPreset = qp.get("preset");
  const urlQuery = qp.get("q");
  if (urlQuery && $("input")) $("input").value = urlQuery;
  refreshHealth();
  Promise.all([loadModels(), loadTools(), loadMatrixCatalog()]).then(() => {
    if (urlPreset && PERSONA_PRESETS[urlPreset]) {
      applyPreset(urlPreset, true);
    } else if (savedCfg.system_prompt) {
      setKnowledgeMode(savedCfg.knowledge || "rag");
      if (savedCfg.top_k) { $("topk").value = String(savedCfg.top_k); $("kVal").textContent = String(savedCfg.top_k); }
      if (typeof savedCfg.tools_enabled === "boolean") {
        $("toolsEnabled").checked = savedCfg.tools_enabled;
        $("toolsBox").hidden = !savedCfg.tools_enabled;
      }
      if (Array.isArray(savedCfg.enabled_tools)) {
        const allow = new Set(savedCfg.enabled_tools);
        document.querySelectorAll("#toolList input").forEach((c) => { c.checked = allow.has(c.value); });
      }
      if (savedCfg.preset_id === "hinglish" || savedCfg.asr_language === "auto") {
        state.langStyle = "hinglish";
        document.querySelectorAll("#langStyle button").forEach((b) => b.classList.toggle("active", b.dataset.v === "hinglish"));
      }
      $("sysPrompt").value = savedCfg.system_prompt;
      const matched = Object.keys(PRESET_TO_JOURNEY).find((k) => PERSONA_PRESETS[k].prompt === savedCfg.system_prompt || savedCfg.preset_id === k);
      if (matched) { state.activePreset = matched; state.activeJourney = PRESET_TO_JOURNEY[matched]; }
      setActivePresetBtn(matched || "msme");
    } else {
      applyPreset("msme", true);
    }
    syncLauncherToJourney({ keepActiveCase: false });
    persistConfig();
  });
  refreshCart();
  refreshOps();
}

// ---- Journeys, Quick Launcher & Integrated 28-Case Test Matrix ----
const JOURNEY_DEFAULT_PRESET = { consumer: "genie", merchant: "msme", support: "support" };
const MATRIX_WRITE_TOOLS = new Set(["add_to_cart", "remove_item", "checkout_item", "clear_cart", "checkout", "qualify_and_log_lead", "create_support_ticket"]);
const MATRIX_WRITE_OR_MATH = new Set([...MATRIX_WRITE_TOOLS, "cart_total", "annual_pricing", "savings_annual_vs_monthly", "sort_products", "top_k_expensive"]);
const MATRIX_READ_LOOKUP = new Set(["product_info", "lookup_verified_quotes"]);

function selectJourney(jKey, applyDefaultPreset = true) {
  state.activeJourney = jKey in JOURNEY_DEFAULT_PRESET ? jKey : "merchant";
  if (applyDefaultPreset && JOURNEY_DEFAULT_PRESET[state.activeJourney]) {
    applyPreset(JOURNEY_DEFAULT_PRESET[state.activeJourney], true);
  }
  syncLauncherToJourney({ keepActiveCase: false });
  state.matrixFilterJourney = state.activeJourney;
  state.matrixFilterFamily = "all";
  if ($("mFamilyFilter")) $("mFamilyFilter").value = "all";
  document.querySelectorAll("#mJourneyFilter button").forEach((x) =>
    x.classList.toggle("active", x.dataset.j === state.matrixFilterJourney)
  );
  renderMatrixTable();
}

function switchCenterView(view) {
  state.activeView = view === "matrix" ? "matrix" : "chat";
  const isMatrix = state.activeView === "matrix";
  document.querySelectorAll("#centerViewTabs button").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === state.activeView)
  );
  if ($("chatView")) $("chatView").hidden = isMatrix;
  if ($("matrixView")) $("matrixView").hidden = !isMatrix;
  if ($("pgGrid")) $("pgGrid").classList.toggle("matrix-active", isMatrix);
  if ($("centerModeHint")) {
    $("centerModeHint").textContent = isMatrix
      ? "Full-width 28-case Test Matrix (Right Sidebar collapsed)"
      : "Single-turn & multi-turn evaluation with Right Sidebar telemetry";
  }
  if (isMatrix) renderMatrixTable();
}

function renderActiveCasePill() {
  const pill = $("activeCasePill");
  if (!pill) return;
  const c = state.activeCase;
  if (!c) { pill.hidden = true; pill.innerHTML = ""; return; }
  const mrrTxt = c.mrr_inr == null ? "Platform Service" : (Number(c.mrr_inr) === 0 ? "₹0 Free Listing" : `₹${Number(c.mrr_inr).toLocaleString("en-IN")}/mo`);
  const expTxt = (c.expected_tools || []).join(", ") || "RAG only";
  pill.innerHTML =
    `<b>${escHtml(c.name)}</b>` +
    `<span>· ${escHtml(c.item_type)}</span>` +
    `<span>· ${escHtml(mrrTxt)}</span>` +
    `<span>· Exp: <code>${escHtml(expTxt)}</code></span>`;
  pill.hidden = false;
}

function populateLauncherGroups() {
  const sel = $("launcherGroup");
  if (!sel) return;
  const merchantCount = state.matrixCases.filter((c) => c.journey_id === "merchant").length || 18;
  const famOpts = state.matrixFamilies.map((f) => {
    const n = state.matrixCases.filter((c) => c.family_id === f.id).length;
    return `<option value="family:${escHtml(f.id)}">${escHtml(f.label)} (${n})</option>`;
  }).join("");
  sel.innerHTML =
    `<option value="all">All 5 Families (${merchantCount} SKUs)</option>` +
    famOpts;
}

function launcherFilteredCases() {
  if (state.activeJourney !== "merchant") {
    return state.matrixCases.filter((c) => c.journey_id === state.activeJourney);
  }
  const rows = state.matrixCases.filter((c) => c.journey_id === "merchant");
  const grp = $("launcherGroup")?.value || "all";
  if (grp.startsWith("family:")) return rows.filter((c) => c.family_id === grp.slice(7));
  return rows;
}

function syncLauncherToJourney({ keepActiveCase = false } = {}) {
  const isMerchant = state.activeJourney === "merchant";
  if ($("launcherGroupWrap")) $("launcherGroupWrap").hidden = !isMerchant;
  if (!isMerchant && $("launcherGroup")) $("launcherGroup").value = "all";
  if (!keepActiveCase && state.activeCase && state.activeCase.journey_id !== state.activeJourney) {
    state.activeCase = null;
    renderActiveCasePill();
  }
  populateLauncherItems();
}

function populateLauncherItems() {
  const sel = $("launcherItem");
  if (!sel) return;
  const rows = launcherFilteredCases();
  const isMerchant = state.activeJourney === "merchant";
  if ($("launcherItemLabel")) {
    $("launcherItemLabel").textContent = isMerchant
      ? `Product SKU (${rows.length})`
      : (state.activeJourney === "consumer"
        ? `Consumer Service (${rows.length})`
        : `Support & Trust Service (${rows.length})`);
  }
  const placeholder = isMerchant
    ? `Select any Product SKU (${rows.length})...`
    : `Select any Service (${rows.length})...`;
  sel.innerHTML =
    `<option value="">${placeholder}</option>` +
    rows.map((c) => {
      const tag = c.mrr_inr == null ? "Service" : (Number(c.mrr_inr) === 0 ? "₹0 Free" : `₹${Number(c.mrr_inr).toLocaleString("en-IN")}/mo`);
      return `<option value="${escHtml(c.id)}">${escHtml(c.name)} · ${escHtml(tag)}</option>`;
    }).join("");
  if (state.activeCase && rows.some((r) => r.id === state.activeCase.id)) {
    sel.value = state.activeCase.id;
  }
}

function activateLauncherCase(caseId, { focusInput = true } = {}) {
  const c = state.matrixCases.find((x) => x.id === caseId);
  if (!c) return null;
  if (c.preset === "hinglish") {
    applyPreset("hinglish", true);
  } else if (c.preset && PERSONA_PRESETS[c.preset]) {
    applyPreset(c.preset, true);
  } else if (c.journey_id) {
    selectJourney(c.journey_id, true);
  }
  state.activeCase = c;
  if (state.activeJourney === "merchant" && $("launcherGroup")) {
    const grp = $("launcherGroup").value;
    if (grp.startsWith("family:") && grp.slice(7) !== c.family_id) {
      $("launcherGroup").value = "all";
    }
  }
  syncLauncherToJourney({ keepActiveCase: true });
  if ($("launcherItem")) $("launcherItem").value = c.id;
  renderActiveCasePill();
  const inp = $("input");
  if (inp) {
    inp.value = c.query || "";
    if (focusInput) {
      inp.focus();
      inp.classList.remove("input-flash");
      void inp.offsetWidth;
      inp.classList.add("input-flash");
      setTimeout(() => inp.classList.remove("input-flash"), 950);
    }
  }
  return c;
}

async function loadMatrixCatalog() {
  try {
    const r = await fetch(state.base + "/evals/matrix");
    const d = await r.json();
    state.matrixCases = d.cases || [];
    state.matrixFamilies = d.families || [];
    if ($("matrixTabCount")) $("matrixTabCount").textContent = String(state.matrixCases.length || 28);
    if ($("mFamilyFilter")) {
      $("mFamilyFilter").innerHTML =
        `<option value="all">All 5 Families (${state.matrixCases.filter((c) => c.item_type === "Product SKU").length} SKUs)</option>` +
        state.familiesOrEmpty().map((f) => `<option value="${escHtml(f.id)}">${escHtml(f.label)}</option>`).join("");
    }
    populateLauncherGroups();
    syncLauncherToJourney({ keepActiveCase: true });
    renderMatrixTable();
  } catch (e) {
    if ($("matrixBody")) {
      $("matrixBody").innerHTML = `<tr><td colspan="8" class="empty-row">Matrix unavailable (${escHtml(e.message)}). Check backend URL in API keys.</td></tr>`;
    }
  }
}
state.familiesOrEmpty = () => state.matrixFamilies || [];

function matrixFilteredCases() {
  return state.matrixCases.filter((c) => {
    if (state.matrixFilterJourney !== "all" && c.journey_id !== state.matrixFilterJourney) return false;
    if (state.matrixFilterFamily !== "all" && c.family_id !== state.matrixFilterFamily) return false;
    return true;
  });
}

function evalMatrixFacts(c, reply) {
  const low = (reply || "").toLowerCase();
  const reasons = [];
  for (const t of c.must_contain_all || []) {
    if (!low.includes(String(t).toLowerCase())) reasons.push(`missing '${t}'`);
  }
  const anyList = c.must_contain_any || [];
  if (anyList.length && !anyList.some((t) => low.includes(String(t).toLowerCase()))) {
    reasons.push(`missing any of ${anyList.join("/")}`);
  }
  for (const bad of c.must_not_contain || []) {
    if (low.includes(String(bad).toLowerCase())) reasons.push(`forbidden '${bad}'`);
  }
  if (!String(reply || "").trim()) reasons.push("empty reply");
  return { pass: reasons.length === 0, reasons };
}

function evalMatrixTools(c, actualTools, factPass, useRag) {
  const exp = c.expected_tools || [];
  const actSet = new Set(actualTools || []);
  const match = exp.length === 0 ? actSet.size === 0 : exp.every((t) => actSet.has(t));
  const isWriteMath = exp.some((t) => MATRIX_WRITE_OR_MATH.has(t));
  const isReadLookup = exp.length > 0 && exp.every((t) => MATRIX_READ_LOOKUP.has(t));
  const falseWrite = !isWriteMath && [...actSet].some((t) => MATRIX_WRITE_TOOLS.has(t));
  const ragGrounded = isReadLookup && c.tool_policy === "optional_with_rag" && useRag && factPass && !falseWrite;
  if (falseWrite) return { status: "False-Write", pass: false };
  if (match) return { status: "Pass", pass: true };
  if (ragGrounded) return { status: "RAG-Grounded", pass: true };
  return { status: "Fail", pass: false };
}

function matrixEconomics(modelKey, promptTok, outTok, mrrInr) {
  const per1k = costPer1kInr(modelKey, promptTok, outTok);
  const apiCost = per1k / 1000.0;
  if (mrrInr === null || mrrInr === undefined) {
    return { apiCost, per1k, pctMrr: null, roiLabel: "Platform Op" };
  }
  if (Number(mrrInr) <= 0) {
    return { apiCost, per1k, pctMrr: null, roiLabel: `₹0 Free SKU (RAG keeps cost ~₹${apiCost.toFixed(3)})` };
  }
  const pct = (apiCost / Number(mrrInr)) * 100.0;
  return { apiCost, per1k, pctMrr: pct, roiLabel: `${pct.toFixed(5)}% of MRR` };
}

function matrixStatusHtml(r) {
  if (!r) return `<span class="mbadge mbadge-idle">Not run</span>`;
  if (r.running) return `<span class="mbadge mbadge-rag">Running...</span>`;
  if (r.error) return `<span class="mbadge mbadge-fail" title="${escHtml(r.error)}">Error</span>`;
  if (r.toolStatus === "False-Write") return `<span class="mbadge mbadge-fail">False-Write</span>`;
  if (r.factPass && r.toolPass) {
    return r.toolStatus === "RAG-Grounded"
      ? `<span class="mbadge mbadge-rag">RAG-Grounded</span>`
      : `<span class="mbadge mbadge-pass">Pass</span>`;
  }
  const title = !r.factPass ? r.factReasons.join(", ") : `Expected: ${(r.expectedTools || []).join(", ") || "none"}`;
  return `<span class="mbadge mbadge-fail" title="${escHtml(title)}">Fail</span>`;
}

function renderMatrixSummary() {
  const rows = matrixFilteredCases();
  const done = rows.map((c) => state.matrixResults[c.id]).filter((r) => r && !r.running);
  const passed = done.filter((r) => !r.error && r.factPass && r.toolPass);
  const lats = done.filter((r) => !r.error && r.totalMs > 0).map((r) => r.totalMs).sort((a, b) => a - b);
  const costs = done.filter((r) => !r.error).map((r) => r.econ.per1k);
  if ($("mSumVisible")) $("mSumVisible").textContent = String(rows.length);
  if ($("mSumDone")) $("mSumDone").textContent = String(done.length);
  if ($("mSumPass")) $("mSumPass").textContent = done.length ? `${passed.length}/${done.length} (${Math.round((passed.length / done.length) * 100)}%)` : "-";
  if ($("mSumLat")) $("mSumLat").textContent = lats.length ? `${Math.round(lats[Math.floor((lats.length - 1) * 0.5)])} ms` : "-";
  if ($("mSumCost")) $("mSumCost").textContent = costs.length ? `₹${(costs.reduce((a, b) => a + b, 0) / costs.length).toFixed(2)}/1k` : "-";
}

function renderMatrixTable() {
  const tbody = $("matrixBody");
  if (!tbody) return;
  const rows = matrixFilteredCases();
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="empty-row">No matrix rows match the active filter.</td></tr>`;
    renderMatrixSummary();
    return;
  }
  const liveModel = $("model")?.value || "gemini-flash";
  tbody.innerHTML = rows.map((c) => {
    const r = state.matrixResults[c.id];
    const isSku = c.item_type === "Product SKU";
    const typeBadge = isSku ? `<span class="mbadge mbadge-sku">Product SKU</span>` : `<span class="mbadge mbadge-svc">Platform Service</span>`;
    const mrrHtml = c.mrr_inr == null
      ? `<span class="muted">Platform Op</span>`
      : (Number(c.mrr_inr) === 0
        ? `<span class="mono-num">₹0</span><div class="econ-sub">Free Forever</div>`
        : `<span class="mono-num">₹${Number(c.mrr_inr).toLocaleString("en-IN")}/mo</span><div class="econ-sub">Annual: ₹${Number(c.annual_mrr_inr).toLocaleString("en-IN")}/mo</div>`);
    const modelTxt = r?.modelKey ? escHtml(r.modelKey) : `<span class="muted">${escHtml(liveModel)}</span>`;

    let toolsHtml = `<span class="tool-pill muted">exp: ${escHtml((c.expected_tools || []).join(", ") || "RAG only")}</span>`;
    if (r && !r.running && !r.error) {
      toolsHtml = r.actualTools.length
        ? `<div class="tool-pills">${r.actualTools.map((t) => `<span class="tool-pill">${escHtml(t)}</span>`).join("")}</div>`
        : `<span class="tool-pill muted">${r.toolStatus === "RAG-Grounded" ? "RAG chunk" : "(none)"}</span>`;
    }

    let econHtml = `<span class="muted">Run to measure</span>`;
    if (r && !r.running && !r.error) {
      econHtml =
        `<div class="mono-num">₹${r.econ.apiCost.toFixed(4)}/turn · ₹${r.econ.per1k.toFixed(2)}/1k</div>` +
        `<div class="roi-good">${escHtml(r.econ.roiLabel)}</div>` +
        `<div class="econ-sub">${r.promptTok} in + ${r.outTok} out tok</div>`;
    }

    const latHtml = r && !r.running && !r.error
      ? `<div class="mono-num">${Math.round(r.totalMs)} ms</div><div class="econ-sub">RAG: ${Math.round(r.ragMs)} ms</div>`
      : (r?.error ? `<div class="econ-sub" style="color:var(--bad)">${escHtml(r.error)}</div>` : "");
    const replyBox = r?.reply ? `<div class="reply-preview">${escHtml(r.reply)}</div>` : "";

    return `<tr data-id="${escHtml(c.id)}">
      <td class="item-cell">
        <div class="item-title">${escHtml(c.name)}</div>
        <div class="item-sub">${escHtml(c.journey)} · ${escHtml(c.family_label || c.journey)}</div>
        <div class="item-q" title="${escHtml(c.query)}">${escHtml(c.query)}</div>
        ${replyBox}
      </td>
      <td>${typeBadge}</td>
      <td>${mrrHtml}</td>
      <td>${modelTxt}</td>
      <td>${toolsHtml}</td>
      <td>${econHtml}</td>
      <td>${matrixStatusHtml(r)}${latHtml}</td>
      <td>
        <div class="row-actions">
          <button type="button" class="btn btn-primary m-run-one" data-id="${escHtml(c.id)}" ${r?.running ? "disabled" : ""}>${r?.running ? "Running..." : "Run &#9654;"}</button>
          <button type="button" class="btn btn-ghost m-inspect" data-id="${escHtml(c.id)}">Inspect in Chat &#8599;</button>
        </div>
      </td>
    </tr>`;
  }).join("");

  tbody.querySelectorAll(".m-run-one").forEach((b) => b.addEventListener("click", () => runMatrixCase(b.dataset.id)));
  tbody.querySelectorAll(".m-inspect").forEach((b) => b.addEventListener("click", () => inspectInChat(b.dataset.id)));
  renderMatrixSummary();
}

async function runMatrixCase(caseId) {
  const c = state.matrixCases.find((x) => x.id === caseId);
  if (!c) return;
  const modelKey = $("model").value || "gemini-flash";
  const toolsOn = $("toolsEnabled").checked;
  const preset = PERSONA_PRESETS[c.preset] || PERSONA_PRESETS.msme;
  const useRag = state.knowledge === "rag";
  const sid = `pg-matrix-${state.knowledge}-${c.id}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;

  state.matrixResults[c.id] = { running: true };
  renderMatrixTable();

  try {
    const r = await fetch(state.base + "/chat", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({
        session_id: sid,
        message: c.query,
        model_key: modelKey,
        mode: "batch",
        system_prompt: preset.prompt,
        response_length: state.length,
        verbatim_turns: Number($("verbatim").value),
        use_context: state.knowledge === "ragless",
        use_rag: useRag,
        top_k: Number($("topk").value),
        rerank: $("rerank").checked,
        temperature: Number($("temp").value) / 10,
        tools_enabled: toolsOn,
        enabled_tools: toolsOn ? preset.enabled_tools : [],
      }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.error || d.detail) {
      state.matrixResults[c.id] = { running: false, error: d.error || d.detail || `HTTP ${r.status}`, modelKey, expectedTools: c.expected_tools };
    } else {
      const reply = d.text || "";
      const meta = d.meta || {};
      const lat = d.latency || {};
      const promptTok = Number(meta.prompt_tokens || 0);
      const outTok = reply ? Math.max(1, Math.round(reply.length / 4)) : 0;
      const actualTools = (meta.tool_calls || []).map((t) => t.name).filter(Boolean);
      const fc = evalMatrixFacts(c, reply);
      const tc = evalMatrixTools(c, actualTools, fc.pass, useRag);
      const econ = matrixEconomics(modelKey, promptTok, outTok, c.mrr_inr);
      state.matrixResults[c.id] = {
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
    state.matrixResults[c.id] = { running: false, error: e.message, modelKey, expectedTools: c.expected_tools };
  }
  renderMatrixTable();
}

async function runVisibleMatrix() {
  if (state.matrixRunning) return;
  const rows = matrixFilteredCases();
  if (!rows.length) return;
  state.matrixRunning = true;
  state.matrixStop = false;
  $("mRunAllBtn").disabled = true;
  $("mStopBtn").hidden = false;
  for (let i = 0; i < rows.length; i++) {
    if (state.matrixStop) break;
    $("mRunState").textContent = `Running ${i + 1}/${rows.length}: ${rows[i].name}...`;
    await runMatrixCase(rows[i].id);
    if (state.matrixStop) break;
    if (i < rows.length - 1) await new Promise((res) => setTimeout(res, 1500));
  }
  state.matrixRunning = false;
  $("mRunAllBtn").disabled = false;
  $("mStopBtn").hidden = true;
  $("mRunState").textContent = state.matrixStop ? "Stopped." : `Completed ${rows.length} visible rows.`;
}

function inspectInChat(caseId) {
  switchCenterView("chat");
  const c = activateLauncherCase(caseId, { focusInput: false });
  if (!c) return;
  if ($("input")) $("input").value = "";
  onSend(c.query);
}

function downloadFile(name, content, type) {
  const blob = new Blob([content], { type });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

function exportMatrixJson() {
  const rows = matrixFilteredCases().map((c) => ({ case: c, result: state.matrixResults[c.id] || null }));
  downloadFile("justdial-test-matrix.json", JSON.stringify({ model: $("model").value, knowledge: state.knowledge, rows }, null, 2), "application/json");
}

function exportMatrixCsv() {
  const hdr = ["id", "name", "item_type", "journey", "family", "mrr_inr", "model", "actual_tools", "status", "total_ms", "rag_ms", "api_cost_inr", "inr_per_1k", "roi_label"];
  const lines = [hdr.join(",")];
  for (const c of matrixFilteredCases()) {
    const r = state.matrixResults[c.id];
    const cols = [
      c.id, c.name, c.item_type, c.journey, c.family_label || "",
      c.mrr_inr == null ? "" : c.mrr_inr, r?.modelKey || $("model").value || "",
      r?.actualTools ? r.actualTools.join(";") : "",
      r ? (r.error ? "Error" : r.toolStatus) : "Not run",
      r && !r.error ? Math.round(r.totalMs) : "", r && !r.error ? Math.round(r.ragMs) : "",
      r && !r.error ? r.econ.apiCost.toFixed(6) : "", r && !r.error ? r.econ.per1k.toFixed(2) : "",
      r && !r.error ? r.econ.roiLabel : "",
    ].map((v) => `"${String(v).replace(/"/g, '""')}"`);
    lines.push(cols.join(","));
  }
  downloadFile("justdial-test-matrix.csv", lines.join("\n"), "text/csv;charset=utf-8");
}

init();
