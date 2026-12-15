// Justdial Voice LLM PM Workbench - Live Voice.
// Turn-based loop: mic -> VAD endpointing -> ASR -> /chat -> TTS -> buffered
// playback, with barge-in and a combined per-stage latency pie.

const LS_KEYS = "jd_pg_keys";
const LS_BASE = "jd_pg_base";
if (location.hostname !== "localhost" && location.hostname !== "127.0.0.1" && /localhost|127\.0\.0\.1/.test(localStorage.getItem(LS_BASE) || "") && window.JD_API_BASE) {
  localStorage.setItem(LS_BASE, window.JD_API_BASE);
}
const DEFAULT_BASE = (location.hostname === "localhost" || location.hostname === "127.0.0.1")
  ? "http://127.0.0.1:8100"
  : (window.JD_API_BASE || "https://justdial-voice-api-production.up.railway.app");
if (location.hostname !== "localhost" && location.hostname !== "127.0.0.1" && /localhost|127\.0\.0\.1/.test(localStorage.getItem(LS_BASE) || "") && window.JD_API_BASE) {
  localStorage.setItem(LS_BASE, window.JD_API_BASE);
}
const storedBase = localStorage.getItem(LS_BASE);
let BASE = (storedBase === "http://localhost:8100" && (location.hostname === "localhost" || location.hostname === "127.0.0.1"))
  ? DEFAULT_BASE
  : (storedBase || DEFAULT_BASE);
const $ = (id) => document.getElementById(id);

const PIE = {
  asr_ms: ["ASR", "#3fb0c9"], rag_ms: ["RAG", "#0A4DA2"], llm_total_ms: ["LLM", "#FF6B00"],
  tool_ms: ["Tools", "#2ea043"], tts_ms: ["TTS", "#d29922"], buffer_ms: ["Buffer", "#e06aa8"],
  other_ms: ["Other/net", "#8b93a7"],
};
const LIVE_PIE = {
  ws_ms: ["WS/Model", "#3fb0c9"], tool_ms: ["Tools", "#2ea043"], buffer_ms: ["Buffer", "#e06aa8"],
};
const LIVE_VOICES = ["Aoede", "Kore", "Puck", "Charon", "Fenrir"];
const LIVE_MODEL = "models/gemini-3.8-live";

const state = {
  session: "voice-" + Math.random().toString(36).slice(2),
  on: false, phase: "idle",     // idle|listening|recording|thinking|speaking
  engine: "cascaded",           // cascaded | live
  keys: loadKeys(),
  stream: null, ac: null, micSrc: null, analyser: null, buf: null,
  recorder: null, chunks: [], lastVoice: 0, speechStart: 0, noiseFloor: 0.01,
  rec: null,                    // SpeechRecognition (browser ASR)
  speechEndTs: 0,
  // Web Audio TTS playback + double-talk barge state
  ttsAnalyser: null, ttsBuf: null, queue: [], source: null, playing: false,
  cancelled: false, streamingTts: false, mode: "batch", turnGen: 0, pendingEnd: false,
  playStartTs: 0, echoGain: 0.4, bargeFrames: 0, turnStart: 0, firstAudioAt: 0,
  // Gemini Live (Speech-to-Speech) state
  liveWs: null, workletReady: false, liveWorklet: null, liveProc: null, liveGain: null,
  liveSources: [], liveNextTime: 0, lastLocalVoiceTs: 0, liveFirstAudioAt: 0,
  liveFirstPlayDelayMs: 0, liveTurnTools: [], liveTurnToolMs: 0,
  liveUserBubble: null, liveAgentBubble: null,
  activePreset: "msme",
  langStyle: "english",
};

// Barge-in: a double-talk detector. We play TTS through Web Audio so we can
// measure the output envelope, estimate how much of it echoes into the mic, and
// flag user speech only when the mic energy exceeds that predicted echo.
const BARGE_GRACE_MS = 140;       // learn echo coupling before judging
const START_FRAMES = 3;           // sustained voice frames before recording (rejects taps)
// Presets: higher threshold + more sustained frames = harder to trigger.
const BARGE_PRESETS = {
  off: { enabled: false, threshold: 1, frames: 999 },
  low: { enabled: true, threshold: 0.06, frames: 7 },      // least sensitive
  medium: { enabled: true, threshold: 0.045, frames: 5 },
  high: { enabled: true, threshold: 0.032, frames: 4 },    // most sensitive (default)
};
function bargeCfg() { return BARGE_PRESETS[$("barge").value] || BARGE_PRESETS.medium; }
// A transcript is real speech only if >=2 letters remain after removing
// bracketed audio-event tags like "(footsteps)" or "[laughter]".
function isSpeech(t) {
  const w = (t || "").replace(/[\(\[\{\*][^\)\]\}\*]*[\)\]\}\*]/g, "").replace(/[^A-Za-z0-9À-ɏऀ-෿]+/g, "");
  return w.length >= 2;
}

function loadKeys() { try { return JSON.parse(localStorage.getItem(LS_KEYS) || "{}"); } catch { return {}; } }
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
  return h;
}

// ---- UI helpers ----
function setPhase(p, text) {
  state.phase = p;
  $("status").textContent = p;
  $("status").className = "pill " + (p === "idle" ? "pill-muted" : "pill-ok");
  $("mic").className = "mic-btn" + (p === "recording" ? " recording" : p === "speaking" ? " speaking" : state.on ? " listening" : "");
  if (text) $("phase").textContent = text;
}
function addMsg(role, text) {
  const d = document.createElement("div");
  d.className = "t-msg t-" + role;
  d.textContent = text;
  $("transcript").append(d);
  $("transcript").scrollTop = $("transcript").scrollHeight;
  return d;
}
function addMetaLine(text) {
  const d = document.createElement("div");
  d.className = "t-meta"; d.textContent = text;
  $("transcript").append(d); $("transcript").scrollTop = $("transcript").scrollHeight;
}

// ---- latency pie ----
function renderPie(lat, isLive = false) {
  const spec = isLive ? LIVE_PIE : PIE;
  const ctx = $("pie").getContext("2d");
  const W = $("pie").width, cx = W / 2, cy = W / 2, r = W / 2 - 6;
  ctx.clearRect(0, 0, W, W);
  const entries = Object.keys(spec).map((k) => [k, lat[k] || 0]);
  const sum = entries.reduce((s, [, v]) => s + v, 0);
  const total = sum || 1;
  let a = -Math.PI / 2;
  for (const [k, v] of entries) {
    if (v <= 0) continue;
    const slice = (v / total) * Math.PI * 2;
    ctx.beginPath(); ctx.moveTo(cx, cy); ctx.arc(cx, cy, r, a, a + slice);
    ctx.closePath(); ctx.fillStyle = spec[k][1]; ctx.fill();
    a += slice;
  }
  ctx.beginPath(); ctx.arc(cx, cy, r * 0.55, 0, Math.PI * 2); ctx.fillStyle = "#161b22"; ctx.fill();
  $("latTotal").textContent = Math.round(sum);
  $("pieLegend").innerHTML = entries.map(([k, v]) =>
    `<div class="pl"><span class="dot" style="background:${spec[k][1]}"></span><span>${spec[k][0]}</span><span>${Math.round(v)}ms (${Math.round(v / total * 100)}%)</span></div>`
  ).join("");
}

// ---- mic + analyser ----
async function ensureMic() {
  if (state.stream) return;
  state.stream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  state.ac = new (window.AudioContext || window.webkitAudioContext)();
  state.micSrc = state.ac.createMediaStreamSource(state.stream);
  state.analyser = state.ac.createAnalyser();
  state.analyser.fftSize = 1024;
  state.buf = new Float32Array(state.analyser.fftSize);
  state.micSrc.connect(state.analyser);
  // analyser on the TTS output path so we know what we're playing (echo reference)
  state.ttsAnalyser = state.ac.createAnalyser();
  state.ttsAnalyser.fftSize = 1024;
  state.ttsBuf = new Float32Array(state.ttsAnalyser.fftSize);
  state.ttsAnalyser.connect(state.ac.destination);
}
function rmsOf(analyser, buf) {
  analyser.getFloatTimeDomainData(buf);
  let s = 0;
  for (const x of buf) s += x * x;
  return Math.sqrt(s / buf.length);
}
function rms() { return rmsOf(state.analyser, state.buf); }
function ttsLevel() { return state.playing ? rmsOf(state.ttsAnalyser, state.ttsBuf) : 0; }
function speechThreshold() { return Math.max(0.02, state.noiseFloor * 2.5 + 0.012); }

async function calibrate() {
  const samples = [];
  const t0 = performance.now();
  while (performance.now() - t0 < 500) {
    samples.push(rms());
    await new Promise((r) => setTimeout(r, 30));
  }
  state.noiseFloor = samples.reduce((a, b) => a + b, 0) / samples.length;
}

// ---- VAD loop ----
function loop() {
  if (!state.on) return;
  const level = rms();
  $("levelBar").style.width = Math.min(100, level * 600) + "%";
  const th = speechThreshold();
  const now = performance.now();
  const serverMode = $("asr").value !== "browser";

  // barge-in while speaking: subtract predicted echo from the mic, flag the rest
  if (state.phase === "speaking") {
    const bc = bargeCfg();
    const out = ttsLevel();
    const residual = level - state.echoGain * out;        // mic energy not explained by our audio
    const since = now - state.playStartTs;
    const speaking = residual > bc.threshold;
    if (!speaking && out > 0.005) {
      // adapt echo coupling only when the user is NOT talking
      state.echoGain = Math.min(4, Math.max(0, state.echoGain * 0.97 + (level / out) * 0.03));
    }
    if (bc.enabled && since > BARGE_GRACE_MS) {
      // Require sustained speech-band energy; a single loud transient (tap,
      // footstep) is too brief to accumulate frames, and dips decay quickly.
      state.bargeFrames = speaking ? state.bargeFrames + 1 : Math.max(0, state.bargeFrames - 2);
      if (state.bargeFrames >= bc.frames) bargeIn();
    }
  } else if (serverMode && state.phase === "listening") {
    if (level > th) { state.listenFrames = (state.listenFrames || 0) + 1; if (state.listenFrames >= START_FRAMES) { state.listenFrames = 0; beginRecording(); } }
    else { state.listenFrames = Math.max(0, (state.listenFrames || 0) - 1); }
  } else if (serverMode && state.phase === "recording") {
    if (level > th) state.lastVoice = now;
    if (now - state.lastVoice > Number($("endpoint").value)) endRecording();
  }
  requestAnimationFrame(loop);
}

// ---- server-ASR capture (MediaRecorder) ----
function beginRecording() {
  state.chunks = [];
  state.recorder = new MediaRecorder(state.stream, { mimeType: pickMime() });
  state.recorder.ondataavailable = (e) => { if (e.data.size) state.chunks.push(e.data); };
  state.recorder.onstop = onRecordingStop;
  state.recorder.start();
  state.speechStart = performance.now();
  state.lastVoice = performance.now();
  setPhase("recording", "listening to you...");
}
function endRecording() {
  if (state.recorder && state.recorder.state !== "inactive") state.recorder.stop();
}
async function onRecordingStop() {
  const blob = new Blob(state.chunks, { type: state.recorder.mimeType });
  if (blob.size < 1200) { setPhase("listening", "(too short, ignored)"); return; }
  setPhase("thinking", "transcribing...");
  const fd = new FormData();
  fd.append("provider", $("asr").value);
  fd.append("language", ($("asrLang") && $("asrLang").value) || "en");
  fd.append("file", blob, "utt.webm");
  try {
    const r = await fetch(BASE + "/asr", { method: "POST", headers: authHeaders(), body: fd });
    const d = await r.json();
    if (d.error) { setPhase("listening", "ASR error: " + d.error); return; }
    if (!isSpeech(d.text)) { setPhase("listening", "(ignored background noise)"); return; }
    addMsg("user", d.text.trim());
    await runPipeline(d.text.trim(), d.asr_ms || 0);
  } catch (e) { setPhase("listening", "ASR failed: " + e.message); }
}
function pickMime() {
  for (const m of ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"])
    if (MediaRecorder.isTypeSupported(m)) return m;
  return "";
}

// ---- browser ASR (Web Speech API) ----
function startBrowserASR() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) { setPhase("listening", "Browser ASR not supported here; pick another ASR."); return; }
  const rec = new SR();
  const BCP47 = { en: "en-US", ta: "ta-IN", hi: "hi-IN", te: "te-IN", ml: "ml-IN", kn: "kn-IN",
                  es: "es-ES", fr: "fr-FR", de: "de-DE", ja: "ja-JP", zh: "zh-CN", ar: "ar-SA", pt: "pt-BR", ru: "ru-RU" };
  const langSel = ($("asrLang") && $("asrLang").value) || "en";
  rec.continuous = true; rec.interimResults = false; rec.lang = BCP47[langSel] || "en-US";
  rec.onspeechend = () => { state.speechEndTs = performance.now(); };
  rec.onresult = async (ev) => {
    const text = ev.results[ev.results.length - 1][0].transcript.trim();
    if (!isSpeech(text) || state.phase === "thinking" || state.phase === "speaking") return;
    addMsg("user", text);
    const asrMs = state.speechEndTs ? Math.round(performance.now() - state.speechEndTs) : 0;
    await runPipeline(text, asrMs);
  };
  rec.onerror = () => {};
  rec.onend = () => { if (state.on && $("asr").value === "browser") { try { rec.start(); } catch {} } };
  state.rec = rec;
  try { rec.start(); } catch {}
}
function stopBrowserASR() { if (state.rec) { state.rec.onend = null; try { state.rec.stop(); } catch {} state.rec = null; } }

// ---- pipeline: chat -> tts ----
function loadSavedCfg() {
  try { return JSON.parse(localStorage.getItem(CFG_KEY) || "{}"); } catch { return {}; }
}
function chatBody(message, mode) {
  const know = document.querySelector("#knowledge .active").dataset.v;
  const saved = loadSavedCfg();
  const toolsOn = $("toolsEnabled").checked;
  const enabled = toolsOn && Array.isArray(saved.enabled_tools) && saved.enabled_tools.length
    ? saved.enabled_tools
    : (toolsOn ? null : []);
  return JSON.stringify({
    session_id: state.session, message, mode,
    model_key: $("model").value, response_length: "low",
    use_context: know === "ragless", use_rag: know === "rag",
    top_k: saved.top_k || 4, rerank: !!saved.rerank,
    system_prompt: saved.system_prompt || null,
    tools_enabled: toolsOn,
    enabled_tools: enabled,
  });
}

async function runPipeline(userText, asrMs) {
  state.turnGen += 1;
  const myGen = state.turnGen;
  state.cancelled = false;
  state.turnStart = performance.now();
  state.firstAudioAt = 0;
  if ($("asr").value === "browser") stopBrowserASR();  // avoid hearing our own audio
  if (state.mode === "stream") await pipelineStream(userText, asrMs, myGen);
  else await pipelineBatch(userText, asrMs, myGen);
}

// ---- batch: full LLM, then full TTS ----
async function pipelineBatch(userText, asrMs, myGen = state.turnGen) {
  setPhase("thinking", "thinking...");
  let chat;
  try {
    const r = await fetch(BASE + "/chat", { method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: chatBody(userText, "batch") });
    chat = await r.json();
  } catch (e) { setPhase("listening", "chat failed: " + e.message); return; }
  if (state.cancelled || myGen !== state.turnGen) return;
  if (chat.error) { setPhase("listening", "chat error: " + chat.error); return; }
  state.lastBubble = addMsg("assistant", chat.text);
  setPhase("thinking", "synthesizing voice...");
  const tts = await synth(chat.text, myGen);
  if (!tts || state.cancelled || myGen !== state.turnGen) {
    if (myGen === state.turnGen) resumeListening();
    return;
  }
  const lat = { ...chat.latency, asr_ms: asrMs, tts_ms: tts.ms, buffer_ms: Number($("buffer").value) };
  beginSpeaking();
  await new Promise((r) => setTimeout(r, lat.buffer_ms)); // pre-buffer
  if (state.cancelled || myGen !== state.turnGen) return;
  await enqueue(tts.audio, myGen);
  if (state.cancelled || myGen !== state.turnGen) return;
  finishTurn(lat, "batch", chat.meta);
  if (state.pendingEnd && !state.playing && !state.queue.length) {
    stop("Session ended — press the mic to start again.");
  }
}

// ---- streaming: speak sentence-by-sentence as the LLM writes ----
async function pipelineStream(userText, asrMs, myGen = state.turnGen) {
  setPhase("thinking", "thinking...");
  const bubble = addMsg("assistant", "");
  state.lastBubble = bubble;
  state.streamingTts = true;
  let acc = "", pending = "", spoke = false, meta = null, lat0 = null;
  // capture the pieces that gate time-to-first-audio (the FIRST sentence only)
  let firstSentenceTs = 0, firstSynthMs = 0;
  let ttsChain = Promise.resolve();
  const flush = async (text) => {
    const t = text.trim();
    if (!t || state.cancelled || myGen !== state.turnGen) return;
    const fs = performance.now();
    const tts = await synth(t, myGen);
    if (!tts || state.cancelled || myGen !== state.turnGen) return;
    if (!firstSentenceTs) { firstSentenceTs = fs; firstSynthMs = performance.now() - fs; }
    if (!spoke) {
      spoke = true;
      beginSpeaking();
      await new Promise((r) => setTimeout(r, Number($("buffer").value)));
      if (state.cancelled || myGen !== state.turnGen) return;
    }
    await enqueue(tts.audio, myGen);
  };
  const queueFlush = (text) => {
    const t = text.trim();
    if (!t || state.cancelled || myGen !== state.turnGen) return;
    ttsChain = ttsChain.then(() => flush(t));
  };
  try {
    const r = await fetch(BASE + "/chat/stream", { method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: chatBody(userText, "stream") });
    if (!r.ok || !r.body) { throw new Error("Stream HTTP " + r.status); }
    const reader = r.body.getReader(); const dec = new TextDecoder(); let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done || state.cancelled || myGen !== state.turnGen) break;
      buf += dec.decode(value, { stream: true });
      const parts = buf.split("\n\n"); buf = parts.pop();
      for (const p of parts) {
        const line = p.split("\n").find((l) => l.startsWith("data: "));
        if (!line) continue;
        const ev = JSON.parse(line.slice(6));
        if (ev.type === "delta") {
          acc += ev.text; pending += ev.text; bubble.textContent = acc;
          $("transcript").scrollTop = $("transcript").scrollHeight;
          let m;
          while ((m = pending.match(/[^.!?।]*[.!?।]+(\s|$)/)) && m[0].trim().length > 2) {
            queueFlush(m[0]); pending = pending.slice(m[0].length);
          }
        } else if (ev.type === "done") { meta = ev.meta; lat0 = ev.latency; }
        else if (ev.type === "error") { bubble.textContent = "error: " + ev.error; }
      }
    }
    if (pending.trim()) queueFlush(pending);
    await ttsChain;
  } catch (e) {
    state.streamingTts = false;
    bubble.textContent = "stream failed: " + e.message;
    if (myGen === state.turnGen) resumeListening();
    return;
  }
  state.streamingTts = false;
  if (state.cancelled || myGen !== state.turnGen) return;
  if (!spoke) { resumeListening(); return; }
  // TTFA breakdown: only the first sentence's LLM + TTS gate first audio
  const ragMs = (lat0 && lat0.rag_ms) || 0;
  const toolMs = (lat0 && lat0.tool_ms) || 0;
  const llmToFirst = firstSentenceTs ? firstSentenceTs - state.turnStart : 0;
  const lat = {
    asr_ms: asrMs, rag_ms: ragMs,
    llm_total_ms: Math.max(0, llmToFirst - ragMs - toolMs),
    tool_ms: toolMs, tts_ms: firstSynthMs, buffer_ms: Number($("buffer").value),
  };
  finishTurn(lat, "stream", meta);
  if (state.pendingEnd && !state.playing && !state.queue.length) {
    stop("Session ended — press the mic to start again.");
    return;
  }
  if (!state.cancelled && myGen === state.turnGen && !state.playing && !state.queue.length) resumeListening();
}

function escHtml(s) {
  return String(s ?? "").replace(/[<>&"']/g, (m) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;", "'": "&#39;" }[m]));
}

function renderCartData(d) {
  const cartBox = $("voiceCart");
  if (!cartBox || !d) return;
  const items = d.items || [];
  if (!items.length) {
    cartBox.innerHTML = "<em>empty</em>";
  } else {
    cartBox.innerHTML = items.map((i) =>
      `<div class="cline"><span>${escHtml(i.product_name)} · ${escHtml(i.tier)} ×${i.seats}</span><span>₹${(i.price_monthly * i.seats).toLocaleString("en-IN")}/mo</span></div>`
    ).join("") + `<div class="ctotal"><span>Monthly</span><span>₹${Number(d.monthly_total || 0).toLocaleString("en-IN")}/mo</span></div>`;
  }
}

function renderOpsData(d) {
  const opsBox = $("voiceOps");
  if (!opsBox || !d) return;
  const leads = d.leads || [];
  const tickets = d.tickets || [];
  if (!leads.length && !tickets.length) {
    opsBox.innerHTML = "<em>no leads/tickets</em>";
  } else {
    const lHtml = leads.map((l) => {
      const cls = l.intent_score === "High" ? "ops-tag ops-tag-high" : "ops-tag";
      const budget = l.budget_inr != null ? ` · ₹${Number(l.budget_inr).toLocaleString("en-IN")}` : "";
      return `<div class="ops-item"><div class="ops-head"><span class="ops-id">${escHtml(l.lead_id)}</span><span class="${cls}">${escHtml(l.intent_score)} intent</span></div>` +
        `<div class="ops-sub">${escHtml(l.caller_name)} · ${escHtml(l.category)} (${escHtml(l.city_pincode)})${budget}</div></div>`;
    });
    const tHtml = tickets.map((t) => {
      const kyc = t.kyc_doc_type ? ` · ${escHtml(t.kyc_doc_type)}` : "";
      return `<div class="ops-item"><div class="ops-head"><span class="ops-id">${escHtml(t.ticket_id)}</span><span class="ops-tag">${escHtml(t.issue_type)}</span></div>` +
        `<div class="ops-sub">${escHtml(t.business_name)}${kyc} — ${escHtml(t.summary)}</div></div>`;
    });
    opsBox.innerHTML = [...lHtml, ...tHtml].join("");
  }
}

async function refreshVoiceCartAndOps() {
  if ($("voiceCart")) {
    try { renderCartData(await (await fetch(BASE + "/cart?session_id=" + encodeURIComponent(state.session))).json()); } catch {}
  }
  if ($("voiceOps")) {
    try { renderOpsData(await (await fetch(BASE + "/ops?session_id=" + encodeURIComponent(state.session))).json()); } catch {}
  }
}

function finishTurn(lat, mode, meta = null) {
  // Round each additive stage first so displayed TTFA === exact sum of shown stages.
  const r = {
    asr_ms: Math.round(lat.asr_ms || 0),
    rag_ms: Math.round(lat.rag_ms || 0),
    llm_total_ms: Math.round(lat.llm_total_ms || 0),
    tool_ms: Math.round(lat.tool_ms || 0),
    tts_ms: Math.round(lat.tts_ms || 0),
    buffer_ms: Math.round(lat.buffer_ms || 0),
  };
  const stageSum = r.asr_ms + r.rag_ms + r.llm_total_ms + r.tool_ms + r.tts_ms + r.buffer_ms;
  // Measured TTFA = ASR (before turnStart) + wall-clock from turnStart to first Web Audio start.
  const measured = state.firstAudioAt ? Math.round((lat.asr_ms || 0) + (state.firstAudioAt - state.turnStart)) : stageSum;
  const ttfa = Math.max(stageSum, measured);
  const otherMs = Math.max(0, ttfa - stageSum);
  lat = { ...r, other_ms: otherMs };
  $(mode === "stream" ? "ttfaStream" : "ttfaBatch").textContent = ttfa + "ms";
  renderPie(lat);
  const toolsPart = r.tool_ms > 0 ? ` + Tools ${r.tool_ms}` : "";
  const calls = (meta && meta.tool_calls) || [];
  if (calls.some((c) => c.name === "end_call")) state.pendingEnd = true;
  const toolsTag = calls.length ? ` [tools: ${calls.map((c) => c.name).join(", ")}]` : "";
  addMetaLine(`[${mode}] TTFA ${ttfa}ms = ASR ${r.asr_ms} + RAG ${r.rag_ms} + LLM ${r.llm_total_ms}${toolsPart} + TTS ${r.tts_ms} + buffer ${r.buffer_ms} + other ${otherMs}${toolsTag}`);
  refreshVoiceCartAndOps();
}

// ---- TTS synth + Web Audio queue playback ----
async function synth(text, myGen = state.turnGen) {
  if (state.cancelled || myGen !== state.turnGen) return null;
  try {
    const lang = ($("asrLang") && $("asrLang").value) || loadSavedCfg().asr_language || "en";
    const r = await fetch(BASE + "/tts", {
      method: "POST", headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ text, provider: $("tts").value, voice: $("voice").value, language: lang }),
    });
    if (!r.ok || state.cancelled || myGen !== state.turnGen) return null;
    const ms = Number(r.headers.get("X-TTS-Ms") || 0);
    const ab = await r.arrayBuffer();
    if (state.cancelled || myGen !== state.turnGen) return null;
    return { audio: ab, ms };
  } catch { return null; }
}

function beginSpeaking() {
  state.playStartTs = performance.now();
  state.bargeFrames = 0;
  setPhase("speaking", "speaking (talk to interrupt)");
}

async function enqueue(arrayBuffer, myGen = state.turnGen) {
  if (state.cancelled || myGen !== state.turnGen) return;
  let audioBuf;
  try { audioBuf = await state.ac.decodeAudioData(arrayBuffer.slice(0)); }
  catch { return; }
  if (state.cancelled || myGen !== state.turnGen) return;
  state.queue.push(audioBuf);
  if (!state.playing) playNext();
}

function playNext() {
  if (state.cancelled) { state.queue = []; state.playing = false; return; }
  const buf = state.queue.shift();
  if (!buf) {
    state.playing = false;
    if (state.pendingEnd && !state.streamingTts) {
      stop("Session ended — press the mic to start again.");
      return;
    }
    if (state.phase === "speaking" && !state.streamingTts) resumeListening();
    return;
  }
  state.playing = true;
  const src = state.ac.createBufferSource();
  src.buffer = buf;
  src.connect(state.ttsAnalyser);
  src.onended = () => { state.source = null; playNext(); };
  state.source = src;
  if (!state.firstAudioAt) { state.firstAudioAt = performance.now(); state.playStartTs = performance.now(); }
  src.start();
}

function stopPlayback() {
  state.turnGen += 1;
  state.cancelled = true;
  state.streamingTts = false;
  state.queue = [];
  if (state.source) { try { state.source.onended = null; state.source.stop(); } catch {} state.source = null; }
  state.playing = false;
}

function bargeIn() {
  state.pendingEnd = false;
  stopPlayback();
  if (state.lastBubble) state.lastBubble.classList.add("cancelled");
  fetch(BASE + "/session/cancel_last", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: state.session }),
  }).catch(() => {});
  addMetaLine("- barge-in: response cancelled -");
  resumeListening();
}

function resumeListening() {
  if (!state.on) return;
  state.playing = false;
  setPhase("listening", "listening...");
  if ($("asr").value === "browser") startBrowserASR();
}

// ---- Speech-to-Speech (Gemini Live API over /ws/live) ----
const WORKLET_CODE = `
class Pcm16Worklet extends AudioWorkletProcessor {
  constructor() {
    super();
    this._acc = [];
    this._prev = 0;
    this._phase = 0;
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch || !ch.length) return true;
    const ratio = sampleRate / 16000;
    let sumSq = 0;
    for (let i = 0; i < ch.length; i++) sumSq += ch[i] * ch[i];
    const rms = Math.sqrt(sumSq / ch.length);
    let pos = this._phase;
    while (pos < ch.length) {
      const idx = Math.floor(pos);
      const frac = pos - idx;
      const s0 = idx < 0 ? this._prev : ch[idx];
      const s1 = idx + 1 < ch.length ? ch[idx + 1] : s0;
      const v = Math.max(-1, Math.min(1, s0 + (s1 - s0) * frac));
      this._acc.push(v < 0 ? v * 0x8000 : v * 0x7fff);
      pos += ratio;
    }
    this._phase = pos - ch.length;
    this._prev = ch[ch.length - 1];
    if (this._acc.length >= 960) {
      const pcm = new Int16Array(this._acc);
      this._acc = [];
      this.port.postMessage({ pcm: pcm.buffer, rms }, [pcm.buffer]);
    }
    return true;
  }
}
registerProcessor("pcm16-worklet", Pcm16Worklet);
`;

function downsampleTo16k(float32, inRate) {
  const ratio = inRate / 16000;
  const outLen = Math.max(1, Math.floor(float32.length / ratio));
  const out = new Int16Array(outLen);
  let sumSq = 0;
  for (let i = 0; i < float32.length; i++) sumSq += float32[i] * float32[i];
  for (let i = 0; i < outLen; i++) {
    const pos = i * ratio;
    const idx = Math.floor(pos);
    const frac = pos - idx;
    const s0 = float32[idx] || 0;
    const s1 = float32[Math.min(idx + 1, float32.length - 1)] || s0;
    const v = Math.max(-1, Math.min(1, s0 + (s1 - s0) * frac));
    out[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
  }
  return { pcm: out, rms: Math.sqrt(sumSq / float32.length) };
}

function stopLiveAudio() {
  for (const s of state.liveSources) {
    try { s.onended = null; s.stop(); } catch {}
  }
  state.liveSources = [];
  state.liveNextTime = 0;
  state.playing = false;
}

function playLivePcm24k(b64) {
  const bin = atob(b64);
  const len = bin.length - (bin.length % 2);
  if (len <= 0) return;
  const bytes = new Uint8Array(len);
  for (let i = 0; i < len; i++) bytes[i] = bin.charCodeAt(i);
  const i16 = new Int16Array(bytes.buffer);
  const f32 = new Float32Array(i16.length);
  for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 32768;

  const buf = state.ac.createBuffer(1, f32.length, 24000);
  buf.getChannelData(0).set(f32);
  const src = state.ac.createBufferSource();
  src.buffer = buf;
  src.connect(state.ttsAnalyser);

  const leadSec = Math.max(0.02, Number($("buffer").value || 0) / 1000);
  const now = state.ac.currentTime;
  const startAt = state.liveNextTime > now ? state.liveNextTime : now + leadSec;
  if (!state.liveFirstAudioAt) {
    state.liveFirstAudioAt = performance.now();
    state.liveFirstPlayDelayMs = Math.max(0, Math.round((startAt - now) * 1000));
  }
  state.liveNextTime = startAt + buf.duration;
  state.liveSources.push(src);
  state.playing = true;
  setPhase("speaking", "speaking (live — interrupt anytime)");
  src.onended = () => {
    state.liveSources = state.liveSources.filter((x) => x !== src);
    if (!state.liveSources.length && state.on && state.phase === "speaking") {
      state.playing = false;
      if (state.pendingEnd) {
        stopLive("Session ended — press the mic to start again.");
        return;
      }
      setPhase("listening", "listening (live)...");
    }
  };
  src.start(startAt);
}

async function attachLiveMicCapture(ws) {
  const onFrame = (pcmBuf, lvl) => {
    if (!state.on || !ws || ws.readyState !== WebSocket.OPEN) return;
    $("levelBar").style.width = Math.min(100, lvl * 600) + "%";
    if (lvl > speechThreshold() && !state.liveFirstAudioAt) state.lastLocalVoiceTs = performance.now();
    ws.send(pcmBuf);
  };

  if (state.ac.audioWorklet) {
    try {
      if (!state.workletReady) {
        const blob = new Blob([WORKLET_CODE], { type: "application/javascript" });
        const url = URL.createObjectURL(blob);
        try { await state.ac.audioWorklet.addModule(url); }
        finally { URL.revokeObjectURL(url); }
        state.workletReady = true;
      }
      const node = new AudioWorkletNode(state.ac, "pcm16-worklet");
      node.port.onmessage = (e) => onFrame(e.data.pcm, e.data.rms);
      state.liveGain = state.ac.createGain();
      state.liveGain.gain.value = 0;
      state.micSrc.connect(node);
      node.connect(state.liveGain);
      state.liveGain.connect(state.ac.destination);
      state.liveWorklet = node;
      return;
    } catch {}
  }

  // Fallback for browsers without AudioWorklet
  const proc = state.ac.createScriptProcessor(2048, 1, 1);
  proc.onaudioprocess = (ev) => {
    const ch = ev.inputBuffer.getChannelData(0);
    const { pcm, rms: lvl } = downsampleTo16k(ch, state.ac.sampleRate);
    onFrame(pcm.buffer, lvl);
  };
  state.liveGain = state.ac.createGain();
  state.liveGain.gain.value = 0;
  state.micSrc.connect(proc);
  proc.connect(state.liveGain);
  state.liveGain.connect(state.ac.destination);
  state.liveProc = proc;
}

function detachLiveMicCapture() {
  for (const node of [state.liveWorklet, state.liveProc, state.liveGain]) {
    if (node) { try { node.disconnect(); } catch {} }
  }
  state.liveWorklet = null;
  state.liveProc = null;
  state.liveGain = null;
}

function releaseMic() {
  if (state.stream) {
    try { state.stream.getTracks().forEach((t) => t.stop()); } catch {}
    state.stream = null;
  }
  state.micSrc = null;
  state.analyser = null;
  state.buf = null;
  state.ttsAnalyser = null;
  state.ttsBuf = null;
  state.workletReady = false;
  if (state.ac) {
    try { state.ac.close(); } catch {}
    state.ac = null;
  }
}

async function startLive() {
  try { await ensureMic(); } catch { setPhase("idle", "mic permission denied"); return; }
  if (state.ac.state === "suspended") await state.ac.resume();

  state.on = true;
  state.pendingEnd = false;
  state.liveFirstAudioAt = 0;
  state.liveFirstPlayDelayMs = 0;
  state.lastLocalVoiceTs = 0;
  state.liveTurnTools = [];
  state.liveTurnToolMs = 0;
  state.liveUserBubble = null;
  state.liveAgentBubble = null;
  setPhase("listening", "connecting Gemini Live...");

  const saved = loadSavedCfg();
  const know = document.querySelector("#knowledge .active")?.dataset.v || "rag";
  const toolsOn = $("toolsEnabled").checked;
  const enabled = toolsOn && Array.isArray(saved.enabled_tools) && saved.enabled_tools.length
    ? saved.enabled_tools
    : (toolsOn ? null : []);

  const wsUrl = BASE.replace(/^http/i, "ws") + "/ws/live";
  const ws = new WebSocket(wsUrl);
  state.liveWs = ws;

  ws.onopen = () => {
    ws.send(JSON.stringify({
      type: "start",
      session_id: state.session,
      gemini_key: state.keys.gemini || "",
      openai_key: state.keys.openai || "",
      model: LIVE_MODEL,
      system_prompt: saved.system_prompt || null,
      knowledge: know,
      top_k: saved.top_k || 4,
      rerank: !!saved.rerank,
      tools_enabled: toolsOn,
      enabled_tools: enabled,
      voice: $("voice").value || "Aoede",
    }));
  };

  ws.onmessage = async (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch { return; }
    if (msg.type === "ready") {
      await attachLiveMicCapture(ws);
      setPhase("listening", "listening (live)...");
    } else if (msg.type === "input_transcript") {
      if (!state.lastLocalVoiceTs) state.lastLocalVoiceTs = performance.now();
      if (!state.liveUserBubble) state.liveUserBubble = addMsg("user", "");
      state.liveUserBubble.textContent += msg.text;
      $("transcript").scrollTop = $("transcript").scrollHeight;
      if (msg.finished) {
        if (!state.lastLocalVoiceTs) state.lastLocalVoiceTs = performance.now();
        state.liveUserBubble = null;
      }
    } else if (msg.type === "output_transcript") {
      state.liveUserBubble = null;
      if (!state.liveAgentBubble) state.liveAgentBubble = addMsg("assistant", "");
      state.liveAgentBubble.textContent += msg.text;
      $("transcript").scrollTop = $("transcript").scrollHeight;
    } else if (msg.type === "audio") {
      state.liveUserBubble = null;
      playLivePcm24k(msg.data);
    } else if (msg.type === "interrupted") {
      stopLiveAudio();
      if (state.liveAgentBubble) state.liveAgentBubble.classList.add("cancelled");
      state.liveAgentBubble = null;
      state.liveUserBubble = null;
      state.liveFirstAudioAt = 0;
      state.liveFirstPlayDelayMs = 0;
      state.lastLocalVoiceTs = 0;
      state.liveTurnTools = [];
      state.liveTurnToolMs = 0;
      addMetaLine("- barge-in (live): interrupted -");
      if (state.on) setPhase("listening", "listening (live)...");
    } else if (msg.type === "tool_calls") {
      const calls = msg.calls || [];
      if (calls.some((c) => c.name === "end_call")) state.pendingEnd = true;
      state.liveTurnTools.push(...calls);
      state.liveTurnToolMs += calls.reduce((s, c) => s + (c.ms || 0), 0);
      refreshVoiceCartAndOps();
    } else if (msg.type === "turn_complete") {
      const bufMs = state.liveFirstPlayDelayMs || Number($("buffer").value || 0);
      const toolMs = Math.round(state.liveTurnToolMs || 0);
      const rawSpan = state.liveFirstAudioAt && state.lastLocalVoiceTs
        ? Math.max(0, Math.round(state.liveFirstAudioAt - state.lastLocalVoiceTs))
        : 0;
      const wsMs = Math.max(0, rawSpan - toolMs);
      const ttfa = wsMs + toolMs + bufMs;
      $("ttfaLive").textContent = ttfa + "ms";
      renderPie({ ws_ms: wsMs, tool_ms: toolMs, buffer_ms: bufMs }, true);
      const toolsPart = toolMs > 0 ? ` + Tools ${toolMs}` : "";
      const toolsTag = state.liveTurnTools.length
        ? ` [tools: ${state.liveTurnTools.map((c) => c.name).join(", ")}]`
        : "";
      addMetaLine(`[live] TTFA ${ttfa}ms = WS/Model ${wsMs}${toolsPart} + buffer ${bufMs}${toolsTag}`);
      refreshVoiceCartAndOps();
      state.liveFirstAudioAt = 0;
      state.liveFirstPlayDelayMs = 0;
      state.lastLocalVoiceTs = 0;
      state.liveTurnTools = [];
      state.liveTurnToolMs = 0;
      state.liveAgentBubble = null;
      state.liveUserBubble = null;
      if (state.pendingEnd && !state.liveSources.length) {
        stopLive("Session ended — press the mic to start again.");
      }
    } else if (msg.type === "error") {
      addMetaLine("[live error] " + msg.error);
      stopLive("live error: " + msg.error);
    }
  };

  ws.onerror = () => {
    if (state.on) stopLive("live websocket error");
  };
  ws.onclose = (ev) => {
    if (state.on && state.liveWs === ws) {
      const detail = ev && ev.reason ? `: ${ev.reason}` : (ev && ev.code && ev.code !== 1000 ? ` (code ${ev.code})` : "");
      stopLive("live disconnected" + detail);
    }
  };
}

function stopLive(reason = "stopped") {
  state.on = false;
  state.pendingEnd = false;
  detachLiveMicCapture();
  stopLiveAudio();
  releaseMic();
  $("levelBar").style.width = "0%";
  if (state.liveWs) {
    const ws = state.liveWs;
    state.liveWs = null;
    try {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "stop" }));
      ws.close();
    } catch {}
  }
  setPhase("idle", reason);
}

// ---- master toggle ----
async function start() {
  if (state.engine === "live") { await startLive(); return; }
  try { await ensureMic(); } catch (e) { setPhase("idle", "mic permission denied"); return; }
  if (state.ac.state === "suspended") await state.ac.resume();
  state.on = true;
  state.pendingEnd = false;
  setPhase("listening", "calibrating mic...");
  await calibrate();
  setPhase("listening", "listening...");
  if ($("asr").value === "browser") startBrowserASR();
  requestAnimationFrame(loop);
}
function stop(reason = "stopped") {
  if (state.engine === "live" || state.liveWs) { stopLive(reason); return; }
  state.on = false;
  state.pendingEnd = false;
  stopBrowserASR();
  stopPlayback();
  if (state.recorder && state.recorder.state !== "inactive") try { state.recorder.stop(); } catch {}
  setPhase("idle", reason);
}

// ---- load options ----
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
    const d = await (await fetch(BASE + "/health")).json();
    updateKeyBanner(d.keys_env || {});
  } catch {}
}
async function loadModels() {
  try {
    const d = await (await fetch(BASE + "/models", { headers: authHeaders() })).json();
    $("model").innerHTML = d.models.map((m) => `<option value="${m.key}">${m.label}${m.available ? "" : " (no key)"}</option>`).join("");
    const saved = loadSavedCfg();
    const want = saved.model_key || "gemini-flash";
    if ([...$("model").options].some((o) => o.value === want)) $("model").value = want;
  } catch {}
}
let VOICES = {};
async function loadVoices() {
  try {
    const d = await (await fetch(BASE + "/voices")).json();
    $("asr").innerHTML = d.asr.map((a) => `<option value="${a}">${a}</option>`).join("");
    VOICES = d.tts;
    $("tts").innerHTML = Object.keys(d.tts).map((p) => `<option value="${p}">${p}</option>`).join("");
    const saved = loadSavedCfg();
    const wantAsr = saved.asr && d.asr.includes(saved.asr) ? saved.asr : "elevenlabs";
    const wantTts = saved.tts && d.tts[saved.tts] ? saved.tts : "elevenlabs";
    if (d.asr.includes(wantAsr)) $("asr").value = wantAsr;
    if (d.tts[wantTts]) $("tts").value = wantTts;
    syncVoices(saved.voice);
  } catch {}
}
function syncVoices(preferredVoice) {
  if (state.engine === "live") {
    $("voice").innerHTML = LIVE_VOICES.map((v) => `<option value="${v}">${v}</option>`).join("");
    const want = preferredVoice && LIVE_VOICES.includes(preferredVoice) ? preferredVoice : "Aoede";
    $("voice").value = want;
    return;
  }
  const list = VOICES[$("tts").value] || [];
  $("voice").innerHTML = list.map((v) => `<option value="${v}">${v}</option>`).join("");
  const want = preferredVoice || ($("tts").value === "elevenlabs" ? "Monika (Indian)" : list[0]);
  if (want && list.includes(want)) $("voice").value = want;
  updateTtsHint();
}
function setEngine(eng, save = true) {
  const nextEng = eng === "live" ? "live" : "cascaded";
  if (state.on && state.engine !== nextEng) stop();
  state.engine = nextEng;
  const isLive = nextEng === "live";
  document.querySelectorAll("#engine button").forEach((b) =>
    b.classList.toggle("active", b.dataset.v === nextEng)
  );
  document.querySelectorAll(".cascaded-only").forEach((el) => {
    el.classList.toggle("is-disabled", isLive);
    el.querySelectorAll("select, input, button").forEach((ctrl) => { ctrl.disabled = isLive; });
  });
  if ($("engineHint")) {
    $("engineHint").textContent = isLive
      ? "Live: Gemini 3.8 Live native audio-in/out with server VAD & tool calling."
      : "Cascaded: ASR \u2192 RAG \u2192 LLM \u2192 TTS.";
  }
  const saved = loadSavedCfg();
  syncVoices(isLive ? (saved.live_voice || "Aoede") : saved.voice);
  if (save) persistConfig();
}
// Shared agent config consumed by the website widget (merges with playground's).
const CFG_KEY = "jd_agent_config";
const MSME_TOOLS = [
  "add_to_cart", "cart_total", "annual_pricing", "savings_annual_vs_monthly",
  "sort_products", "top_k_expensive", "remove_item", "checkout_item",
  "clear_cart", "prepare_checkout", "checkout", "product_info", "qualify_and_log_lead",
  "end_call",
];
const HINGLISH_LAYER =
  " Language & Reply Style: Understand Hindi, Hinglish, and English queries naturally and ALWAYS reply warmly in natural conversational Hinglish using Devanagari script for Hindi words while keeping English words and product/brand names in English—for example: \"नमस्ते! JD Sixer Pack की कीमत ₹6,000/mo है, और सालाना प्लान पर 20% की बचत होती है।\"";
const PERSONA_PRESETS = {
  msme: {
    knowledge: "rag",
    top_k: 4,
    tools_enabled: true,
    enabled_tools: MSME_TOOLS,
    asr_language: "en",
    prompt: "You are Justdial's Merchant Growth Voice Advisor. Mission: help Indian MSMEs be discovered and transact seamlessly. Keep replies concise (2–3 spoken sentences max), natural for voice—no markdown tables, bullet lists, or code blocks. Context rule: answer basic company facts from context and use retrieved RAG knowledge for product features or KYC/policies. Tool rule: NEVER calculate prices, annual savings, rankings, or cart totals in your head—always call the pricing, savings, sorting, cart, or lead-qualification tools. For cart checkout, always call prepare_checkout first, read the ₹ total to the user, and call checkout(draft_id) only after explicit confirmation. If a caller shares their business requirement, city, or budget, make sure you have their real name (ask briefly if not provided yet) before calling qualify_and_log_lead to log them in the CRM.",
  },
  support: {
    knowledge: "rag",
    top_k: 5,
    tools_enabled: true,
    enabled_tools: ["create_support_ticket", "end_call"],
    asr_language: "en",
    prompt: "You are Justdial's 24/7 Phase 3 Voice Support Agent handling merchant onboarding, Instant KYC (PAN, passport, driving licence, voter ID, and WhatsApp signboard/visiting-card GST OCR), JD Verified and JD Trust badges, review moderation, and prepaid billing/refund queries. Ground every answer in retrieved Justdial knowledge, speak empathetically in 2–3 concise sentences, and never guess policy terms. Before calling create_support_ticket, make sure you have the merchant's real business name (ask briefly if not provided yet)—never invent placeholder names like 'Caller Business'.",
  },
  genie: {
    knowledge: "rag",
    top_k: 4,
    tools_enabled: true,
    enabled_tools: ["lookup_verified_quotes", "qualify_and_log_lead", "end_call"],
    asr_language: "en",
    prompt: "You are JD Genie, Justdial's AI voice concierge helping consumers discover verified local businesses and compare quotes. Always call lookup_verified_quotes for verified local listings, ratings, badges, response times, and INR quote ranges, and before calling qualify_and_log_lead when the user wants a callback or shares a requirement with city/budget, make sure you have their real name (ask briefly if not provided yet). Keep answers to 2–3 natural spoken sentences. If asked to place a live outbound call to a new business outside the verified demo index, explain clearly that live PSTN outbound calling is enabled in Phase 2.",
  },
};
function effectivePrompt(presetKey) {
  const p = PERSONA_PRESETS[presetKey] || PERSONA_PRESETS.msme;
  return state.langStyle === "hinglish" ? `${p.prompt}${HINGLISH_LAYER}` : p.prompt;
}
function setActivePresetBtn(key) {
  document.querySelectorAll("#presetsBar .preset-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.preset === key)
  );
}
function setLangStyleUI(style) {
  state.langStyle = style === "hinglish" ? "hinglish" : "english";
  document.querySelectorAll("#langStyle button").forEach((b) =>
    b.classList.toggle("active", b.dataset.v === state.langStyle)
  );
}
function applyHinglishAudioDefaults() {
  if ([...$("asr").options].some((o) => o.value === "elevenlabs")) {
    $("asr").value = "elevenlabs";
    updateAsrHint();
    if (state.on && state.engine === "cascaded") { stopBrowserASR(); resumeListening(); }
  }
  if ([...$("asrLang").options].some((o) => o.value === "auto")) {
    $("asrLang").value = "auto";
  }
  if ([...$("tts").options].some((o) => o.value === "elevenlabs")) {
    $("tts").value = "elevenlabs";
  }
  if (state.engine === "cascaded") syncVoices("Monika (Indian)");
}
function setLangStyle(style, save = true) {
  setLangStyleUI(style);
  if (state.langStyle === "hinglish") {
    applyHinglishAudioDefaults();
  } else {
    const p = PERSONA_PRESETS[state.activePreset] || PERSONA_PRESETS.msme;
    if (p.asr_language && [...$("asrLang").options].some((o) => o.value === p.asr_language)) {
      $("asrLang").value = p.asr_language;
    }
  }
  if (save) persistConfig(state.activePreset);
  updateTtsHint();
  if (state.on && state.engine === "live") {
    stopLive("reconnecting with reply style...");
    startLive();
  }
}
function applyPreset(key, save = true) {
  if (key === "hinglish") {
    setLangStyleUI("hinglish");
    key = "genie";
  }
  const p = PERSONA_PRESETS[key];
  if (!p) return;
  state.activePreset = key;
  document.querySelectorAll("#knowledge button").forEach((b) =>
    b.classList.toggle("active", b.dataset.v === p.knowledge)
  );
  $("toolsEnabled").checked = p.tools_enabled;
  if (state.langStyle === "hinglish") {
    applyHinglishAudioDefaults();
  } else if (p.asr_language && [...$("asrLang").options].some((o) => o.value === p.asr_language)) {
    $("asrLang").value = p.asr_language;
  }
  setActivePresetBtn(key);
  if (save) persistConfig(key);
  updateTtsHint();
  if (state.on && state.engine === "live") {
    stopLive("reconnecting with preset...");
    startLive();
  }
}
function applySavedControls() {
  const saved = loadSavedCfg();
  if (saved.engine) setEngine(saved.engine, false);
  if (saved.knowledge) {
    document.querySelectorAll("#knowledge button").forEach((b) =>
      b.classList.toggle("active", b.dataset.v === saved.knowledge)
    );
  }
  if (typeof saved.tools_enabled === "boolean") $("toolsEnabled").checked = saved.tools_enabled;
  if (saved.asr_language && [...$("asrLang").options].some((o) => o.value === saved.asr_language)) {
    $("asrLang").value = saved.asr_language;
  }
  if (saved.barge) $("barge").value = saved.barge;
  if (saved.endpoint) { $("endpoint").value = saved.endpoint; $("epVal").textContent = saved.endpoint; }
  if (saved.buffer != null) { $("buffer").value = saved.buffer; $("bufVal").textContent = saved.buffer; }
  const legacyIsHi = saved.lang_style === "hinglish" || saved.preset_id === "hinglish" || saved.asr_language === "auto";
  setLangStyleUI(legacyIsHi ? "hinglish" : "english");
  const rawKey = saved.preset_id === "hinglish" ? "genie" : saved.preset_id;
  const matched = rawKey && PERSONA_PRESETS[rawKey]
    ? rawKey
    : Object.keys(PERSONA_PRESETS).find((k) => PERSONA_PRESETS[k].prompt === saved.system_prompt);
  state.activePreset = matched || "msme";
  setActivePresetBtn(state.activePreset);
}
function persistConfig(presetKey = null) {
  const know = document.querySelector("#knowledge .active")?.dataset.v || "rag";
  const toolsOn = $("toolsEnabled").checked;
  const prev = loadSavedCfg();
  const activeKey = (typeof presetKey === "string" && PERSONA_PRESETS[presetKey]) ? presetKey : state.activePreset;
  const preset = PERSONA_PRESETS[activeKey] || PERSONA_PRESETS.msme;
  const isHi = state.langStyle === "hinglish";
  let enabled = [];
  if (toolsOn) {
    if (preset) enabled = preset.enabled_tools;
    else if (Array.isArray(prev.enabled_tools) && prev.enabled_tools.length) enabled = prev.enabled_tools;
    else enabled = null;
  }
  const next = {
    ...prev,
    model_key: $("model").value || prev.model_key || "gemini-flash",
    knowledge: know,
    top_k: preset ? preset.top_k : (prev.top_k || 4),
    system_prompt: effectivePrompt(activeKey),
    tools_enabled: toolsOn,
    enabled_tools: enabled,
    preset_id: activeKey,
    lang_style: isHi ? "hinglish" : "english",
    asr: $("asr").value || (isHi ? "elevenlabs" : (prev.asr || "elevenlabs")),
    asr_language: $("asrLang").value || (isHi ? "auto" : (prev.asr_language || "en")),
    tts: $("tts").value || (isHi ? "elevenlabs" : (prev.tts || "elevenlabs")),
    voice: state.engine === "live"
      ? (prev.voice || "Monika (Indian)")
      : ($("voice").value || (isHi ? "Monika (Indian)" : (prev.voice && prev.voice !== "Sarah" ? prev.voice : "Monika (Indian)"))),
    engine: state.engine,
    live_voice: state.engine === "live" ? ($("voice").value || prev.live_voice || "Aoede") : (prev.live_voice || "Aoede"),
    endpoint: Number($("endpoint").value), buffer: Number($("buffer").value),
    barge: $("barge").value,
  };
  localStorage.setItem(CFG_KEY, JSON.stringify(next));
}

function updateAsrHint() {
  $("asrHint").textContent = $("asr").value === "browser"
    ? "On-device Web Speech API. Endpointing handled by the browser."
    : "Server ASR. Your turn ends after the endpoint silence below.";
}
function updateTtsHint() {
  const el = $("ttsHint");
  if (!el) return;
  const tts = $("tts")?.value || "";
  const lang = $("asrLang")?.value || "en";
  const show = state.engine === "cascaded" && tts === "deepgram" && (lang === "hi" || lang === "auto" || state.langStyle === "hinglish");
  el.textContent = show
    ? "Tip: Deepgram Aura-2 is English-focused (~4.6s on Hindi). For Hindi/Hinglish, use ElevenLabs Flash (~380ms) or Cartesia Sonic-3 (~780ms)."
    : "";
  el.hidden = !show;
}

// ---- settings ----
function initSettings() {
  const dlg = $("settings");
  $("settingsBtn").addEventListener("click", () => {
    $("k_openai").value = state.keys.openai || ""; $("k_gemini").value = state.keys.gemini || "";
    $("k_elevenlabs").value = state.keys.elevenlabs || "";
    if ($("k_deepgram")) $("k_deepgram").value = state.keys.deepgram || "";
    if ($("k_cartesia")) $("k_cartesia").value = state.keys.cartesia || "";
    if ($("k_vobiz_auth_id")) $("k_vobiz_auth_id").value = state.keys.vobiz_auth_id || "";
    if ($("k_vobiz_auth_token")) $("k_vobiz_auth_token").value = state.keys.vobiz_auth_token || "";
    if ($("k_vobiz_from")) $("k_vobiz_from").value = state.keys.vobiz_from || "";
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
      deepgram: $("k_deepgram") ? $("k_deepgram").value.trim() : (state.keys.deepgram || ""),
      cartesia: $("k_cartesia") ? $("k_cartesia").value.trim() : (state.keys.cartesia || ""),
      vobiz_auth_id: $("k_vobiz_auth_id") ? $("k_vobiz_auth_id").value.trim() : (state.keys.vobiz_auth_id || ""),
      vobiz_auth_token: $("k_vobiz_auth_token") ? $("k_vobiz_auth_token").value.trim() : (state.keys.vobiz_auth_token || ""),
      vobiz_from: $("k_vobiz_from") ? $("k_vobiz_from").value.trim() : (state.keys.vobiz_from || ""),
    };
    localStorage.setItem(LS_KEYS, JSON.stringify(state.keys));
    if ($("apiBase").value.trim()) {
      BASE = $("apiBase").value.trim().replace(/\/+$/, "");
      localStorage.setItem(LS_BASE, BASE);
    }
    refreshHealth(); loadModels(); loadVoices();
  });
}

const CFG_V2_FLAG = "jd_cfg_v2_migrated";
function migrateSavedCfg() {
  try {
    if (localStorage.getItem(CFG_V2_FLAG) === "4") return;
    const raw = localStorage.getItem(CFG_KEY);
    if (raw) {
      const cfg = JSON.parse(raw);
      if (cfg && typeof cfg === "object") {
        let changed = false;
        if (Number(cfg.endpoint) === 600 || Number(cfg.endpoint) === 700) { cfg.endpoint = 450; changed = true; }
        const isHinglish = cfg.lang_style === "hinglish" || cfg.preset_id === "hinglish" || cfg.voice === "Monika (Indian)" || (typeof cfg.system_prompt === "string" && cfg.system_prompt.includes("Hinglish"));
        if (isHinglish && cfg.asr === "gemini") { cfg.asr = "elevenlabs"; changed = true; }
        if ((cfg.tts || "elevenlabs") === "elevenlabs" && cfg.voice === "Sarah") { cfg.voice = "Monika (Indian)"; changed = true; }
        if (cfg.preset_id === "hinglish") { cfg.preset_id = "genie"; cfg.lang_style = "hinglish"; changed = true; }
        if (!cfg.lang_style) { cfg.lang_style = isHinglish && (cfg.asr_language === "auto" || (typeof cfg.system_prompt === "string" && cfg.system_prompt.includes("Hinglish"))) ? "hinglish" : "english"; changed = true; }
        if (changed) localStorage.setItem(CFG_KEY, JSON.stringify(cfg));
      }
    }
    localStorage.setItem(CFG_V2_FLAG, "4");
  } catch {}
}

function init() {
  migrateSavedCfg();
  $("mic").addEventListener("click", () => (state.on ? stop() : start()));
  $("endpoint").addEventListener("input", (e) => $("epVal").textContent = e.target.value);
  $("buffer").addEventListener("input", (e) => $("bufVal").textContent = e.target.value);
  document.querySelectorAll("#mode button").forEach((b) =>
    b.addEventListener("click", () => { document.querySelectorAll("#mode button").forEach((x) => x.classList.remove("active")); b.classList.add("active"); state.mode = b.dataset.v; }));
  $("tts").addEventListener("change", () => { syncVoices(); updateTtsHint(); });
  $("asrLang").addEventListener("change", () => updateTtsHint());
  $("asr").addEventListener("change", () => { updateAsrHint(); if (state.on) { stopBrowserASR(); resumeListening(); } });
  document.querySelectorAll("#knowledge button").forEach((b) =>
    b.addEventListener("click", () => { document.querySelectorAll("#knowledge button").forEach((x) => x.classList.remove("active")); b.classList.add("active"); }));
  document.querySelectorAll("#engine button").forEach((b) =>
    b.addEventListener("click", () => setEngine(b.dataset.v, true))
  );
  document.querySelectorAll("#presetsBar .preset-btn").forEach((b) =>
    b.addEventListener("click", () => applyPreset(b.dataset.preset, true))
  );
  document.querySelectorAll("#langStyle button").forEach((b) =>
    b.addEventListener("click", () => setLangStyle(b.dataset.v, true))
  );
  applySavedControls();
  initSettings();
  if ($("bannerKeysBtn")) $("bannerKeysBtn").addEventListener("click", () => $("settingsBtn").click());
  Promise.all([refreshHealth(), loadModels(), loadVoices()]).then(() => {
    const saved = loadSavedCfg();
    if (!saved.system_prompt) {
      applyPreset("msme", true);
    } else {
      applySavedControls();
      if (saved.asr && [...$("asr").options].some((o) => o.value === saved.asr)) $("asr").value = saved.asr;
      if (saved.tts && [...$("tts").options].some((o) => o.value === saved.tts)) $("tts").value = saved.tts;
      syncVoices(state.engine === "live" ? (saved.live_voice || "Aoede") : saved.voice);
    }
    updateAsrHint();
    persistConfig();
  });
  const cp = document.querySelector(".controls");
  cp.addEventListener("change", () => persistConfig());
  cp.addEventListener("input", () => persistConfig());
  document.querySelectorAll("#knowledge button, #mode button").forEach((b) => b.addEventListener("click", () => persistConfig()));
  renderPie({});
  refreshVoiceCartAndOps();
}

init();
