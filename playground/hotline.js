const LS_BASE = "jd_pg_base", LS_KEYS = "jd_pg_keys", LS_PHONE = "jd_hotline_to";
const DEFAULT_BASE = (location.hostname === "localhost" || location.hostname === "127.0.0.1")
  ? "http://127.0.0.1:8100"
  : (window.JD_API_BASE || window.JD_RUNTIME?.DEFAULT_API_BASE || "https://justdial-voice-api-production.up.railway.app");
if (location.hostname !== "localhost" && location.hostname !== "127.0.0.1" && /localhost|127\.0\.0\.1/.test(localStorage.getItem(LS_BASE) || "") && window.JD_API_BASE) {
  localStorage.setItem(LS_BASE, window.JD_API_BASE);
}
const storedBase = localStorage.getItem(LS_BASE);
let BASE = (storedBase === "http://localhost:8100" && (location.hostname === "localhost" || location.hostname === "127.0.0.1"))
  ? DEFAULT_BASE
  : (storedBase || DEFAULT_BASE);
const $ = (id) => document.getElementById(id);

const CFG_KEY = "jd_agent_config";
const INR_PER_USD = 85.0;
const RAGLESS_BASELINE_TOKENS = 14622;
const MODEL_PRICING_USD_PER_M = {
  "gemini-flash": { in: 0.10, out: 0.40 },
  "gemini-pro": { in: 1.25, out: 10.00 },
  "openai-lite": { in: 0.15, out: 0.60 },
  "openai-heavy": { in: 2.50, out: 10.00 },
};

const LIVE_VOICES = ["Aoede", "Puck", "Charon", "Kore", "Fenrir"];
const MSME_TOOLS = [
  "add_to_cart", "cart_total", "annual_pricing", "savings_annual_vs_monthly",
  "sort_products", "top_k_expensive", "remove_item", "checkout_item",
  "clear_cart", "prepare_checkout", "checkout", "product_info", "qualify_and_log_lead",
  "end_call",
];
const HINGLISH_LAYER =
  " Language & Reply Style: Understand Hindi, Hinglish, and English queries naturally and ALWAYS reply warmly in natural conversational Hinglish using Devanagari script for Hindi words while keeping English words and product/brand names in English—for example: \"नमस्ते! JD Sixer Pack की कीमत ₹6,000/mo है, और सालाना प्लान पर 20% की बचत होती है।\"";
const PRESETS = {
  msme: {
    knowledge: "rag",
    top_k: 4,
    tools_enabled: true,
    enabled_tools: MSME_TOOLS,
    asr_language: "en",
    tts: "elevenlabs",
    voice: "Monika (Indian)",
    prompt: "You are Justdial's Merchant Growth Voice Advisor. Help Indian MSMEs with packages (JD Sixer Pack, Smart Assist, JD Verified), pricing, annual savings, cart actions, and lead logging. For cart checkout, always call prepare_checkout first, read the ₹ total to the user, and call checkout(draft_id) only after explicit confirmation (and make sure you have the caller's real name before calling qualify_and_log_lead).",
  },
  support: {
    knowledge: "rag",
    top_k: 5,
    tools_enabled: true,
    enabled_tools: ["create_support_ticket", "end_call"],
    asr_language: "en",
    tts: "elevenlabs",
    voice: "Monika (Indian)",
    prompt: "You are Justdial's 24/7 Phase 3 Voice Support Agent handling Instant KYC (PAN, passport, driving licence, voter ID, WhatsApp OCR), JD Verified vs JD Trust badges, and prepaid billing tickets (make sure you have the merchant's real business name before calling create_support_ticket).",
  },
  genie: {
    knowledge: "rag",
    top_k: 4,
    tools_enabled: true,
    enabled_tools: ["lookup_verified_quotes", "qualify_and_log_lead", "end_call"],
    asr_language: "en",
    tts: "elevenlabs",
    voice: "Monika (Indian)",
    prompt: "You are JD Genie, Justdial's AI voice concierge helping callers compare verified local businesses and INR quote ranges via lookup_verified_quotes (make sure you have the caller's real name before calling qualify_and_log_lead).",
  },
};

const CASCADED_PIE = {
  asr_ms: ["ASR", "#3fb0c9"],
  rag_ms: ["RAG", "#0A4DA2"],
  llm_ms: ["LLM", "#FF6B00"],
  tool_ms: ["Tools", "#2ea043"],
  tts_ms: ["TTS", "#d29922"],
  buffer_ms: ["Stream Buf", "#e06aa8"],
  other_ms: ["Other/net", "#8b93a7"],
};
const STREAM_PIE = {
  ws_ms: ["Gemini S2S", "#3fb0c9"],
  tool_ms: ["Tools", "#2ea043"],
  buffer_ms: ["Stream Buf", "#e06aa8"],
  other_ms: ["Other/net", "#8b93a7"],
};

const state = {
  engine: "stream",
  preset: "msme",
  langStyle: "english",
  knowledge: "rag",
  respLen: "low",
  keys: loadKeys(),
  keysEnv: {},
  voices: {},
  activeCallSid: "",
  pollTimer: null,
  lastTrace: null,
  streamTtfa: [],
  cascadedTtfa: [],
};

function loadKeys() {
  try { return JSON.parse(localStorage.getItem(LS_KEYS) || "{}"); } catch { return {}; }
}
function loadSavedCfg() {
  try { return JSON.parse(localStorage.getItem(CFG_KEY) || "{}"); } catch { return {}; }
}
function escHtml(s) {
  return String(s ?? "").replace(/[<>&"']/g, (m) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;", "'": "&#39;" }[m]));
}

function authHeaders(extra) {
  const h = { ...(extra || {}) };
  if (state.keys.openai) h["X-OpenAI-Key"] = state.keys.openai;
  if (state.keys.gemini) h["X-Gemini-Key"] = state.keys.gemini;
  if (state.keys.elevenlabs) h["X-ElevenLabs-Key"] = state.keys.elevenlabs;
  if (state.keys.deepgram) h["X-Deepgram-Key"] = state.keys.deepgram;
  if (state.keys.cartesia) h["X-Cartesia-Key"] = state.keys.cartesia;
  if (state.keys.vobiz_auth_id) h["X-Vobiz-Auth-Id"] = state.keys.vobiz_auth_id;
  if (state.keys.vobiz_auth_token) h["X-Vobiz-Auth-Token"] = state.keys.vobiz_auth_token;
  if (state.keys.vobiz_from) h["X-Vobiz-From"] = state.keys.vobiz_from;
  if (state.keys.inbound_admin) h["X-Inbound-Admin-Key"] = state.keys.inbound_admin;
  return h;
}

function setStatusPill(text, ok = false) {
  $("status").textContent = text;
  $("status").className = "pill " + (ok ? "pill-ok" : "pill-muted");
}

function segValue(id, dflt) {
  return document.querySelector(`#${id} .active`)?.dataset.v || dflt;
}

function enabledToolNames() {
  const boxes = [...document.querySelectorAll("#toolList input")];
  if (!boxes.length) return null;
  const checked = boxes.filter((c) => c.checked).map((c) => c.value);
  return checked.length === boxes.length ? null : checked;
}

function setToolCheckboxes(names) {
  const boxes = [...document.querySelectorAll("#toolList input")];
  if (!boxes.length) return;
  const wantAll = names == null;
  const set = wantAll ? null : new Set(names);
  for (const b of boxes) b.checked = wantAll || set.has(b.value);
}

function currentPayload(withNumber = false) {
  const toolsOn = $("toolsEnabled").checked;
  const rawSys = $("sysPrompt").value.trim();
  let sysPrompt = rawSys || null;
  if (state.langStyle === "hinglish") {
    const base = rawSys || PRESETS[state.preset]?.prompt || PRESETS.msme.prompt;
    sysPrompt = /Hinglish|Devanagari/i.test(base) ? base : `${base}${HINGLISH_LAYER}`;
  }
  const payload = {
    engine: state.engine,
    preset: state.preset,
    lang_style: state.langStyle,
    knowledge: state.knowledge,
    model_key: $("model").value || "gemini-flash",
    voice: state.engine === "cascaded_stream" ? ($("voice").value || "Monika (Indian)") : "Monika (Indian)",
    live_voice: state.engine === "stream" ? ($("voice").value || "Aoede") : "Aoede",
    asr_provider: $("asr").value || "elevenlabs",
    tts_provider: $("tts").value || "elevenlabs",
    asr_language: $("asrLang").value || (state.langStyle === "hinglish" ? "auto" : "en"),
    endpoint_ms: Number($("endpoint").value || 550),
    barge_in: $("barge").value || "medium",
    tools_enabled: toolsOn,
    enabled_tools: toolsOn ? enabledToolNames() : [],
    system_prompt: sysPrompt,
    top_k: Number($("topk").value || 4),
    response_length: state.respLen,
    temperature: Number($("temp").value || 3) / 10,
  };
  if (withNumber) {
    payload.to_number = ($("callTo").value || "").trim();
  }
  return payload;
}

function setEngine(eng) {
  state.engine = eng === "cascaded_stream" ? "cascaded_stream" : "stream";
  const isCascaded = state.engine === "cascaded_stream";
  document.querySelectorAll("#engine button").forEach((b) =>
    b.classList.toggle("active", b.dataset.v === state.engine)
  );
  document.querySelectorAll(".cascaded-only").forEach((el) => {
    el.classList.toggle("is-disabled", !isCascaded);
    el.querySelectorAll("select, input, button").forEach((c) => { c.disabled = !isCascaded; });
  });
  $("engineHint").textContent = isCascaded
    ? "Cascaded Stream (~3–6s on multi-step tool turns): trades latency for swappable Deepgram/ElevenLabs ASR/TTS & 7-slice visibility."
    : "Live S2S (~1.5s p50): Vobiz 16kHz PCM -> Gemini Live -> 24kHz audio + tools over one WebSocket.";
  syncVoices();
  updateTtsHint();
}

function updateTtsHint() {
  const el = $("ttsHint");
  if (!el) return;
  const tts = $("tts")?.value || "";
  const lang = $("asrLang")?.value || "en";
  const show = state.engine === "cascaded_stream" && tts === "deepgram" && (lang === "hi" || lang === "auto" || state.langStyle === "hinglish");
  el.textContent = show
    ? "Tip: Deepgram Aura-2 is English-focused (~4.6s on Hindi). For Hindi/Hinglish, use ElevenLabs Flash (~380ms) or Cartesia Sonic-3 (~780ms)."
    : "";
  el.hidden = !show;
}

function persistHotlineJourney() {
  const prev = loadSavedCfg();
  const isHi = state.langStyle === "hinglish";
  const next = {
    ...prev,
    preset_id: state.preset,
    lang_style: isHi ? "hinglish" : "english",
    asr_language: $("asrLang")?.value || (isHi ? "auto" : "en"),
  };
  if ($("asr")?.value) next.asr = $("asr").value;
  if ($("tts")?.value) next.tts = $("tts").value;
  if (state.engine === "cascaded_stream" && $("voice")?.value) next.voice = $("voice").value;
  else if (isHi) next.voice = "Monika (Indian)";
  localStorage.setItem(CFG_KEY, JSON.stringify(next));
}

function setLangStyle(style, save = true) {
  state.langStyle = style === "hinglish" ? "hinglish" : "english";
  document.querySelectorAll("#langStyle button").forEach((b) =>
    b.classList.toggle("active", b.dataset.v === state.langStyle)
  );
  if (state.langStyle === "hinglish") {
    if ($("asrLang")) $("asrLang").value = "auto";
    if ($("asr")?.options.length && [...$("asr").options].some((o) => o.value === "elevenlabs")) {
      $("asr").value = "elevenlabs";
    }
    if ($("tts")?.options.length && [...$("tts").options].some((o) => o.value === "elevenlabs")) {
      $("tts").value = "elevenlabs";
    }
    if (state.engine === "cascaded_stream") syncVoices("Monika (Indian)");
  } else {
    const p = PRESETS[state.preset] || PRESETS.msme;
    if ($("asrLang")) $("asrLang").value = p.asr_language;
  }
  updateTtsHint();
  if (save) persistHotlineJourney();
}

function applyPreset(key, save = true) {
  if (key === "hinglish") {
    state.langStyle = "hinglish";
    key = "genie";
  }
  const p = PRESETS[key] || PRESETS.msme;
  state.preset = PRESETS[key] ? key : "msme";
  document.querySelectorAll("#presetsBar .preset-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.preset === state.preset)
  );
  document.querySelectorAll("#langStyle button").forEach((b) =>
    b.classList.toggle("active", b.dataset.v === state.langStyle)
  );
  state.knowledge = p.knowledge;
  document.querySelectorAll("#knowledge button").forEach((b) =>
    b.classList.toggle("active", b.dataset.v === state.knowledge)
  );
  $("topk").value = p.top_k;
  $("topkVal").textContent = String(p.top_k);
  $("toolsEnabled").checked = p.tools_enabled;
  setToolCheckboxes(p.enabled_tools);
  if (state.langStyle === "hinglish") {
    $("asrLang").value = "auto";
    if ($("asr").options.length && [...$("asr").options].some((o) => o.value === "elevenlabs")) {
      $("asr").value = "elevenlabs";
    }
    if ($("tts").options.length && [...$("tts").options].some((o) => o.value === "elevenlabs")) {
      $("tts").value = "elevenlabs";
    }
    if (state.engine === "cascaded_stream") syncVoices("Monika (Indian)");
  } else {
    $("asrLang").value = p.asr_language;
    if ($("tts").options.length && [...$("tts").options].some((o) => o.value === p.tts)) {
      $("tts").value = p.tts;
    }
    if (state.engine === "cascaded_stream") syncVoices(p.voice);
  }
  updateTtsHint();
  if (save) persistHotlineJourney();
}

function syncVoices(preferred) {
  if (state.engine === "stream") {
    $("voice").innerHTML = LIVE_VOICES.map((v) => `<option value="${v}">${v}</option>`).join("");
    const want = preferred && LIVE_VOICES.includes(preferred) ? preferred : "Aoede";
    $("voice").value = want;
    return;
  }
  const list = state.voices[$("tts").value] || ["Monika (Indian)"];
  $("voice").innerHTML = list.map((v) => `<option value="${escHtml(v)}">${escHtml(v)}</option>`).join("");
  const want = preferred || ($("tts").value === "elevenlabs" ? "Monika (Indian)" : list[0]);
  if (want && list.includes(want)) $("voice").value = want;
}

// ---- Performance rendering ----
function renderPie(lat, isStream = true) {
  const spec = isStream ? STREAM_PIE : CASCADED_PIE;
  const ctx = $("pie").getContext("2d");
  const W = $("pie").width, cx = W / 2, cy = W / 2, r = W / 2 - 6;
  ctx.clearRect(0, 0, W, W);
  const entries = Object.keys(spec).map((k) => [k, Number(lat?.[k] || 0)]);
  const total = entries.reduce((s, [, v]) => s + v, 0);
  if (total <= 0) {
    ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.fillStyle = "#2a3340"; ctx.fill();
    ctx.beginPath(); ctx.arc(cx, cy, r * 0.55, 0, Math.PI * 2); ctx.fillStyle = "#161b22"; ctx.fill();
    $("latTotal").textContent = "0";
    $("pieLegend").innerHTML = Object.entries(spec).map(([, [label, color]]) =>
      `<div class="pl"><span class="dot" style="background:${color}"></span><span>${label}</span><span>0ms (0%)</span></div>`
    ).join("");
    return;
  }
  let a = -Math.PI / 2;
  for (const [k, v] of entries) {
    if (v <= 0) continue;
    const slice = (v / total) * Math.PI * 2;
    ctx.beginPath(); ctx.moveTo(cx, cy); ctx.arc(cx, cy, r, a, a + slice);
    ctx.closePath(); ctx.fillStyle = spec[k][1]; ctx.fill();
    a += slice;
  }
  ctx.beginPath(); ctx.arc(cx, cy, r * 0.55, 0, Math.PI * 2); ctx.fillStyle = "#161b22"; ctx.fill();
  $("latTotal").textContent = String(Math.round(lat?.ttfa_ms || total));
  $("latSub").textContent = isStream ? "ms TTFA (Live S2S)" : "ms TTFA (Cascaded Stream)";
  $("pieLegend").innerHTML = entries.map(([k, v]) =>
    `<div class="pl"><span class="dot" style="background:${spec[k][1]}"></span><span>${spec[k][0]}</span><span>${Math.round(v)}ms (${Math.round((v / total) * 100)}%)</span></div>`
  ).join("");
}

function percentile(arr, pct) {
  if (!arr.length) return 0;
  const s = [...arr].sort((a, b) => a - b);
  return Math.round(s[Math.min(s.length - 1, Math.max(0, Math.ceil(pct * s.length) - 1))]);
}

function formatInr(v) {
  return "₹" + (v >= 100 ? v.toFixed(0) : v.toFixed(2));
}

function formatOutcomeInr(v) {
  if (v == null) return "Pending outcome";
  return "₹" + (v >= 10 ? v.toFixed(2) : v.toFixed(3));
}

function maskPhone(p) {
  const s = String(p || "").trim();
  if (!s) return s;
  if (s.length <= 6) return "***";
  if (s.startsWith("+") && s.length >= 10) {
    return `${s.slice(0, 5)}${"*".repeat(s.length - 8)}${s.slice(-3)}`;
  }
  return `${s.slice(0, 2)}${"*".repeat(Math.max(3, s.length - 5))}${s.slice(-3)}`;
}

function redactTracePii(node) {
  const PHONE_KEYS = new Set(["to", "to_number", "from", "from_number", "caller", "caller_number", "phone", "phone_number"]);
  if (Array.isArray(node)) return node.map(redactTracePii);
  if (node && typeof node === "object") {
    const out = {};
    for (const [k, v] of Object.entries(node)) {
      if (PHONE_KEYS.has(k.toLowerCase()) && typeof v === "string") {
        out[k] = maskPhone(v);
      } else {
        out[k] = redactTracePii(v);
      }
    }
    return out;
  }
  if (typeof node === "string") {
    return node.replace(/\+\d{8,15}\b|(?<!\d)[6-9]\d{9}\b/g, (m) => maskPhone(m));
  }
  return node;
}

function renderEconomics(summary, turns, cfg) {
  const box = $("econCard");
  if (!turns.length && !summary?.dial_ms) {
    box.innerHTML = "<em>place a call to capture metrics</em>";
    return;
  }
  const dialStr = summary?.dial_ms != null ? `${Math.round(summary.dial_ms)} ms` : "-";
  const p50 = summary?.p50_ttfa_ms ? `${Math.round(summary.p50_ttfa_ms)} ms` : "-";
  const p95 = summary?.p95_ttfa_ms ? `${Math.round(summary.p95_ttfa_ms)} ms` : "-";
  const avgTok = Number(summary?.avg_prompt_tokens || 0);
  const cost1k = Number(summary?.avg_cost_inr_per_1k || 0);
  const lastTurn = [...turns].reverse().find((t) => t.meta) || {};
  const lastMeta = lastTurn.meta || {};
  const eng = lastTurn.engine || cfg?.engine || state.engine;
  const modelKey = lastMeta.model_key || cfg?.model_key || (eng === "stream" ? "gemini-3.8-live" : "gemini-flash");
  const asrProv = lastMeta.asr_provider || cfg?.asr_provider || (eng === "stream" ? "gemini-live" : $("asr").value || "elevenlabs");
  const ttsProv = lastMeta.tts_provider || cfg?.tts_provider || (eng === "stream" ? "gemini-live" : $("tts").value || "elevenlabs");
  const voiceUsed = lastMeta.voice || cfg?.voice || $("voice").value || "Monika (Indian)";
  const lastLat = [...turns].reverse().find((t) => t.latency)?.latency || {};
  const epStr = lastLat.endpoint_ms != null ? `${Math.round(lastLat.endpoint_ms)} ms` : `${$("endpoint")?.value || 550} ms`;
  const bargeCnt = lastLat.barge_ins || 0;

  let stackHtml = `<div class="econ-row"><span>Engine</span><b>${escHtml(eng)}</b></div>`;
  if (eng === "stream") {
    stackHtml += `<div class="econ-row"><span>Model · Voice</span><b>${escHtml(modelKey)} (${escHtml(voiceUsed)})</b></div>`;
  } else {
    stackHtml +=
      `<div class="econ-row"><span>ASR · LLM</span><b>${escHtml(asrProv)} · ${escHtml(modelKey)}</b></div>` +
      `<div class="econ-row"><span>TTS Voice</span><b>${escHtml(ttsProv)} (${escHtml(voiceUsed)})</b></div>` +
      `<div class="econ-row"><span>VAD Endpoint · Barge</span><b>${escHtml(epStr)} · ${bargeCnt}</b></div>`;
  }

  let costRow = "";
  if (avgTok > 0) {
    costRow += `<div class="econ-row"><span>Avg Prompt Tokens</span><b>${Math.round(avgTok).toLocaleString("en-IN")}</b></div>`;
    costRow += `<div class="econ-row"><span>Est. Cost / 1k turns</span><b>${formatInr(cost1k)}</b></div>`;
    if (avgTok < RAGLESS_BASELINE_TOKENS && (cfg?.knowledge || state.knowledge) === "rag") {
      const r = MODEL_PRICING_USD_PER_M[modelKey] || MODEL_PRICING_USD_PER_M["gemini-flash"];
      const baseCost = ((RAGLESS_BASELINE_TOKENS * r.in) / 1_000_000) * 1000 * INR_PER_USD;
      const tokSave = Math.round((1 - avgTok / RAGLESS_BASELINE_TOKENS) * 100);
      const rsSave = baseCost > 0 ? Math.max(0, Math.round((1 - cost1k / baseCost) * 100)) : tokSave;
      costRow += `<div class="econ-row"><span>vs. RAG-less (~14.6k)</span><b class="econ-save">-${tokSave}% tok · -${rsSave}% ₹</b></div>`;
    }
  }
  const llmTotal = Number(summary?.llm_cost_inr || 0);
  const telTotal = Number(summary?.telecom_cost_inr || 0);
  const grandTotal = Number(summary?.total_cost_inr ?? (llmTotal + telTotal));
  const outcomes = Number(summary?.completed_outcomes || 0);
  const perOutcome = summary?.cost_per_outcome_inr;
  const outcomeRow =
    `<div class="econ-row"><span>Call Total (LLM + Tel)</span><b>${formatOutcomeInr(grandTotal)}</b></div>` +
    `<div class="econ-row"><span>Completed Outcomes</span><b>${outcomes}</b></div>` +
    `<div class="econ-row"><span>₹ / Completed Outcome</span><b class="${outcomes > 0 ? "econ-save" : ""}">${formatOutcomeInr(perOutcome)}</b></div>`;
  box.innerHTML =
    `<div class="econ-row"><span>Turns · Tools Fired</span><b>${summary?.turn_count || turns.length} · ${summary?.total_tools || 0}</b></div>` +
    `<div class="econ-row"><span>Vobiz Dial Setup</span><b>${dialStr}</b></div>` +
    `<div class="econ-row"><span>TTFA p50 / p95</span><b>${p50} / ${p95}</b></div>` +
    stackHtml +
    costRow +
    outcomeRow +
    `<div class="econ-note">Est. LLM @ ₹85/USD + Vobiz ₹0.45/min</div>`;
}

function renderCartAndOps(d) {
  const cBox = $("hotlineCart"), oBox = $("hotlineOps");
  const cart = d.cart || { items: [], monthly_total: 0 };
  if (!cart.items.length) {
    cBox.innerHTML = "<em>empty</em>";
  } else {
    cBox.innerHTML = cart.items.map((i) =>
      `<div class="cline"><span>${escHtml(i.product_name)} · ${escHtml(i.tier)} ×${i.seats}</span><span>₹${(i.price_monthly * i.seats).toLocaleString("en-IN")}/mo</span></div>`
    ).join("") + `<div class="ctotal"><span>Monthly</span><span>₹${Number(cart.monthly_total || 0).toLocaleString("en-IN")}/mo</span></div>`;
  }
  const ops = d.ops || { leads: [], tickets: [] };
  if (!ops.leads.length && !ops.tickets.length) {
    oBox.innerHTML = "<em>no leads/tickets</em>";
  } else {
    const lHtml = ops.leads.map((l) => {
      const cls = l.intent_score === "High" ? "ops-tag ops-tag-high" : "ops-tag";
      const budget = l.budget_inr != null ? ` · ₹${Number(l.budget_inr).toLocaleString("en-IN")}` : "";
      return `<div class="ops-item"><div class="ops-head"><span class="ops-id">${escHtml(l.lead_id)}</span><span class="${cls}">${escHtml(l.intent_score)} intent</span></div>` +
        `<div class="ops-sub">${escHtml(l.caller_name)} · ${escHtml(l.category)} (${escHtml(l.city_pincode)})${budget}</div></div>`;
    });
    const tHtml = ops.tickets.map((t) => {
      const kyc = t.kyc_doc_type ? ` · ${escHtml(t.kyc_doc_type)}` : "";
      return `<div class="ops-item"><div class="ops-head"><span class="ops-id">${escHtml(t.ticket_id)}</span><span class="ops-tag">${escHtml(t.issue_type)}</span></div>` +
        `<div class="ops-sub">${escHtml(t.business_name)}${kyc} — ${escHtml(t.summary)}</div></div>`;
    });
    oBox.innerHTML = [...lHtml, ...tHtml].join("");
  }
}

function formatTurnLatency(t) {
  const l = t.latency || {};
  const eng = t.engine || (l.ws_ms != null ? "stream" : "cascaded_stream");
  const tools = (t.tools && t.tools.length) ? ` · tools: ${t.tools.join(", ")}` : "";
  const bufPart = l.buffer_ms ? ` + Buf ${Math.round(l.buffer_ms)}` : "";
  const othPart = l.other_ms ? ` + Other ${Math.round(l.other_ms)}` : "";
  if (eng === "stream") {
    const ttfa = Math.round(l.ttfa_ms || 0);
    return `[live s2s] TTFA ${ttfa}ms = S2S ${Math.round(l.ws_ms || 0)} + Tools ${Math.round(l.tool_ms || 0)}${bufPart} · ${l.audio_chunks || 0} chunks${tools}`;
  }
  const barge = l.barge_ins ? ` · barge-ins ${l.barge_ins}` : "";
  return `[${eng}] TTFA ${Math.round(l.ttfa_ms || l.total_ms || 0)}ms = ASR ${Math.round(l.asr_ms || 0)} + RAG ${Math.round(l.rag_ms || 0)} + LLM ${Math.round(l.llm_ms || 0)} + Tools ${Math.round(l.tool_ms || 0)} + TTS ${Math.round(l.tts_ms || 0)}${bufPart}${othPart}ms${tools}${barge}`;
}

function renderCallLog(d) {
  state.lastTrace = d;
  $("downloadTraceBtn").disabled = !d || !d.call_sid;
  const turns = d.turns || [];
  $("pinBadge").textContent = d.verified ? "PIN Verified" : "Read-only (PIN unverified)";
  $("pinBadge").className = d.verified ? "ops-tag ops-tag-high" : "ops-tag";

  const box = $("callTranscript");
  if (!turns.length) {
    box.innerHTML = '<div class="t-meta">Call initiated — waiting for caller speech...</div>';
  } else {
    box.innerHTML = "";
    for (const t of turns) {
      if (t.speech) {
        const u = document.createElement("div");
        u.className = "t-msg t-user";
        u.textContent = t.speech;
        box.append(u);
      }
      const a = document.createElement("div");
      a.className = "t-msg t-assistant";
      const replyDiv = document.createElement("div");
      replyDiv.textContent = t.reply || (t.error ? `Error: ${t.error}` : "(audio reply)");
      const latDiv = document.createElement("div");
      latDiv.className = "turn-lat";
      latDiv.textContent = formatTurnLatency(t);
      a.append(replyDiv, latDiv);
      box.append(a);
    }
    box.scrollTop = box.scrollHeight;
  }

  // Update Pie + A/B Comparison
  const lastTimed = [...turns].reverse().find((t) => t.latency && (t.latency.ttfa_ms || t.latency.total_ms));
  if (lastTimed) {
    const isStream = (lastTimed.engine || state.engine) === "stream";
    renderPie(lastTimed.latency, isStream);
  }
  const sVals = turns.filter((t) => t.engine === "stream" && t.latency?.ttfa_ms).map((t) => t.latency.ttfa_ms);
  const cVals = turns.filter((t) => t.engine !== "stream" && t.latency?.ttfa_ms).map((t) => t.latency.ttfa_ms);
  if (sVals.length) state.streamTtfa = sVals;
  if (cVals.length) state.cascadedTtfa = cVals;
  if (state.streamTtfa.length) $("ttfaStreamMode").textContent = `${percentile(state.streamTtfa, 0.5)}ms`;
  if (state.cascadedTtfa.length) $("ttfaCascadedMode").textContent = `${percentile(state.cascadedTtfa, 0.5)}ms`;

  renderEconomics(d.summary, turns, d.config);
  renderCartAndOps(d);
  if (d.ended) {
    setStatusPill("ended", false);
    if (state.pollTimer) stopPoll("Call ended cleanly.");
  }
}

// ---- Polling & API calls ----
function stopPoll(reason = "") {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
  $("stopPollBtn").hidden = true;
  if (reason) $("callStatus").textContent = reason;
}

async function fetchCallLogOnce() {
  if (!state.activeCallSid) return;
  try {
    const r = await fetch(BASE + "/telephony/call_log?call_sid=" + encodeURIComponent(state.activeCallSid));
    const d = await r.json();
    renderCallLog(d);
  } catch {}
}

function startPoll(callSid) {
  stopPoll();
  state.activeCallSid = callSid;
  $("stopPollBtn").hidden = false;
  let polls = 0;
  fetchCallLogOnce();
  state.pollTimer = setInterval(() => {
    polls += 1;
    fetchCallLogOnce();
    if (polls >= 400) stopPoll("Live polling auto-paused after ~12m — click Refresh log to continue.");
  }, 1800);
}

async function triggerCallNow() {
  const payload = currentPayload(true);
  if (!payload.to_number) {
    $("callStatus").textContent = "Enter target phone number in E.164 format (e.g. +919876543210).";
    return;
  }
  localStorage.setItem(LS_PHONE, payload.to_number);
  $("callNowBtn").disabled = true;
  setStatusPill("dialing...", true);
  $("callStatus").textContent = `Dialing ${payload.to_number} via Vobiz (${payload.engine})...`;
  try {
    const r = await fetch(BASE + "/telephony/call", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    });
    const d = await r.json();
    if (!r.ok || d.error) {
      $("callStatus").textContent = d.error || `Call failed (${r.status})`;
      setStatusPill("error", false);
      return;
    }
    setStatusPill(`live · ${d.mode}`, true);
    $("callStatus").textContent = `Call ${d.status} (${d.call_sid}) -> ${d.to} [${d.mode} · dial ${Math.round(d.dial_ms || 0)}ms]`;
    if (d.call_sid) startPoll(d.call_sid);
  } catch (e) {
    $("callStatus").textContent = "Call request failed: " + e.message;
    setStatusPill("error", false);
  } finally {
    $("callNowBtn").disabled = false;
  }
}

async function applyInboundProfile() {
  const payload = currentPayload(false);
  try {
    const r = await fetch(BASE + "/telephony/inbound_config", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    });
    const d = await r.json().catch(() => ({}));
    if (r.ok && d.active) {
      $("callStatus").textContent = `Direct inbound calls to ${$("telNumber").textContent} now use ${payload.engine} · ${payload.preset}.`;
      refreshTelephonyStatus();
    } else {
      $("callStatus").textContent = d.error || `Inbound config update rejected (HTTP ${r.status}).`;
      setStatusPill("error", false);
    }
  } catch (e) {
    $("callStatus").textContent = "Failed to set inbound config: " + e.message;
  }
}

async function resetInboundProfile() {
  try {
    const r = await fetch(BASE + "/telephony/inbound_config", {
      method: "DELETE",
      headers: authHeaders(),
    });
    const d = await r.json().catch(() => ({}));
    if (r.ok) {
      $("callStatus").textContent = "Inbound calls reset to server default.";
      refreshTelephonyStatus();
    } else {
      $("callStatus").textContent = d.error || `Inbound config reset rejected (HTTP ${r.status}).`;
      setStatusPill("error", false);
    }
  } catch (e) {
    $("callStatus").textContent = "Failed to reset inbound config: " + e.message;
  }
}

function downloadTrace() {
  if (!state.lastTrace) return;
  const sanitized = redactTracePii(state.lastTrace);
  const blob = new Blob([JSON.stringify(sanitized, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `vobiz-call-${state.lastTrace.call_sid || "trace"}.json`;
  a.click();
  URL.revokeObjectURL(url);
}

// ---- Bootstrap loaders ----
function updateKeyBanner(keysEnv) {
  if (keysEnv !== undefined) state.keysEnv = keysEnv;
  const hasServer = !!(state.keysEnv.gemini || state.keysEnv.openai);
  const hasClient = !!(state.keys.gemini || state.keys.openai);
  $("keyBanner").hidden = hasServer || hasClient;
}

async function refreshHealth() {
  try {
    const d = await (await fetch(BASE + "/health")).json();
    updateKeyBanner(d.keys_env || {});
  } catch {}
}

async function refreshTelephonyStatus() {
  try {
    const d = await (await fetch(BASE + "/telephony/status", { headers: authHeaders() })).json();
    $("telBadge").textContent = d.configured ? `Ready (Vobiz · ${d.mode})` : "Not configured";
    $("telBadge").className = "pill " + (d.configured ? "pill-ok" : "pill-muted");
    if (d.phone_number || d.phone_number_masked) $("telNumber").textContent = d.phone_number || d.phone_number_masked;
    if (d.demo_pin) $("telPin").textContent = d.demo_pin;
    if (d.inbound_profile) {
      $("inboundBadge").textContent = `inbound: ${d.inbound_profile.engine} · ${d.inbound_profile.preset}`;
      $("inboundBadge").className = "pill pill-ok";
      $("resetInboundBtn").hidden = false;
    } else {
      $("inboundBadge").textContent = `inbound: ${d.default_mode || d.mode} default`;
      $("inboundBadge").className = "pill pill-muted";
      $("resetInboundBtn").hidden = true;
    }
  } catch {
    $("telBadge").textContent = "Unavailable";
    $("telBadge").className = "pill pill-muted";
  }
}

async function loadModels() {
  try {
    const d = await (await fetch(BASE + "/models", { headers: authHeaders() })).json();
    $("model").innerHTML = (d.models || []).map((m) => `<option value="${m.key}">${m.label}${m.available ? "" : " (no key)"}</option>`).join("");
    const want = loadSavedCfg().model_key || "gemini-flash";
    if ([...$("model").options].some((o) => o.value === want)) $("model").value = want;
  } catch {}
}

async function loadVoices() {
  try {
    const d = await (await fetch(BASE + "/voices", { headers: authHeaders() })).json();
    const asrList = (d.asr || []).filter((a) => a !== "browser");
    $("asr").innerHTML = asrList.map((a) => `<option value="${escHtml(a)}">${escHtml(a)}</option>`).join("");
    state.voices = d.tts || {};
    $("tts").innerHTML = Object.keys(state.voices).map((p) => `<option value="${escHtml(p)}">${escHtml(p)}</option>`).join("");
    const saved = loadSavedCfg();
    const wantAsr = saved.asr && asrList.includes(saved.asr) ? saved.asr : (asrList.includes("elevenlabs") ? "elevenlabs" : asrList[0]);
    if (wantAsr) $("asr").value = wantAsr;
    const wantTts = saved.tts && state.voices[saved.tts] ? saved.tts : "elevenlabs";
    if (state.voices[wantTts]) $("tts").value = wantTts;
    syncVoices(state.engine === "stream" ? (saved.live_voice || "Aoede") : saved.voice);
    updateTtsHint();
  } catch {}
}

async function loadTools() {
  try {
    const d = await (await fetch(BASE + "/tools")).json();
    $("toolList").innerHTML = "";
    for (const t of d.tools || []) {
      const lab = document.createElement("label");
      lab.innerHTML = `<input type="checkbox" value="${escHtml(t.name)}" checked /><span><span class="tname">${escHtml(t.name)}</span> - ${escHtml(t.description)}</span>`;
      $("toolList").append(lab);
    }
    setToolCheckboxes(PRESETS[state.preset].enabled_tools);
  } catch {}
}

function initSettings() {
  const dlg = $("settings");
  $("settingsBtn").addEventListener("click", () => {
    $("k_openai").value = state.keys.openai || "";
    $("k_gemini").value = state.keys.gemini || "";
    $("k_elevenlabs").value = state.keys.elevenlabs || "";
    $("k_deepgram").value = state.keys.deepgram || "";
    $("k_cartesia").value = state.keys.cartesia || "";
    $("k_vobiz_auth_id").value = state.keys.vobiz_auth_id || "";
    $("k_vobiz_auth_token").value = state.keys.vobiz_auth_token || "";
    $("k_vobiz_from").value = state.keys.vobiz_from || "";
    if ($("k_inbound_admin")) $("k_inbound_admin").value = state.keys.inbound_admin || "";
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
      vobiz_auth_id: $("k_vobiz_auth_id").value.trim(),
      vobiz_auth_token: $("k_vobiz_auth_token").value.trim(),
      vobiz_from: $("k_vobiz_from").value.trim(),
      inbound_admin: $("k_inbound_admin") ? $("k_inbound_admin").value.trim() : (state.keys.inbound_admin || ""),
    };
    localStorage.setItem(LS_KEYS, JSON.stringify(state.keys));
    if ($("apiBase").value.trim()) {
      BASE = $("apiBase").value.trim().replace(/\/+$/, "");
      localStorage.setItem(LS_BASE, BASE);
    }
    refreshHealth(); refreshTelephonyStatus(); loadModels(); loadVoices();
  });
}

function init() {
  const lastTo = localStorage.getItem(LS_PHONE);
  if (lastTo) $("callTo").value = lastTo;

  document.querySelectorAll("#engine button").forEach((b) =>
    b.addEventListener("click", () => setEngine(b.dataset.v))
  );
  document.querySelectorAll("#presetsBar .preset-btn").forEach((b) =>
    b.addEventListener("click", () => applyPreset(b.dataset.preset, true))
  );
  document.querySelectorAll("#langStyle button").forEach((b) =>
    b.addEventListener("click", () => setLangStyle(b.dataset.v, true))
  );
  document.querySelectorAll("#knowledge button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("#knowledge button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.knowledge = b.dataset.v;
    })
  );
  document.querySelectorAll("#respLen button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("#respLen button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.respLen = b.dataset.v;
    })
  );
  $("topk").addEventListener("input", (e) => { $("topkVal").textContent = e.target.value; });
  $("endpoint").addEventListener("input", (e) => { $("epVal").textContent = e.target.value; });
  $("temp").addEventListener("input", (e) => { $("tempVal").textContent = (Number(e.target.value) / 10).toFixed(1); });
  $("tts").addEventListener("change", () => { syncVoices(); updateTtsHint(); });
  $("asrLang").addEventListener("change", () => updateTtsHint());
  $("toolsAll").addEventListener("click", () => setToolCheckboxes(null));
  $("toolsNone").addEventListener("click", () => setToolCheckboxes([]));

  $("callNowBtn").addEventListener("click", triggerCallNow);
  $("refreshLogBtn").addEventListener("click", () => {
    if (state.activeCallSid && !state.pollTimer) startPoll(state.activeCallSid);
    else fetchCallLogOnce();
  });
  $("stopPollBtn").addEventListener("click", () => stopPoll("Live polling paused — click Refresh log to resume."));
  $("applyInboundBtn").addEventListener("click", applyInboundProfile);
  $("resetInboundBtn").addEventListener("click", resetInboundProfile);
  $("downloadTraceBtn").addEventListener("click", downloadTrace);
  $("bannerKeysBtn").addEventListener("click", () => $("settingsBtn").click());

  initSettings();
  setEngine("stream");
  renderPie({}, true);

  const initSaved = loadSavedCfg();
  const initHi = initSaved.lang_style === "hinglish" || initSaved.preset_id === "hinglish" || initSaved.asr_language === "auto";
  state.langStyle = initHi ? "hinglish" : "english";
  const initRawKey = initSaved.preset_id === "hinglish" ? "genie" : initSaved.preset_id;
  applyPreset(initRawKey && PRESETS[initRawKey] ? initRawKey : "msme", false);

  Promise.all([refreshHealth(), refreshTelephonyStatus(), loadModels(), loadVoices(), loadTools()]).then(() => {
    const saved = loadSavedCfg();
    const isHi = saved.lang_style === "hinglish" || saved.preset_id === "hinglish" || saved.asr_language === "auto";
    state.langStyle = isHi ? "hinglish" : "english";
    const legacyKey = saved.preset_id === "hinglish" ? "genie" : saved.preset_id;
    const pKey = legacyKey && PRESETS[legacyKey] ? legacyKey : "msme";
    applyPreset(pKey, false);
  });
}

init();
