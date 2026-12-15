// "Ask Justdial Voice AI" - the finalized voice agent embedded on the site.
// Text + voice (mic VAD endpointing -> ASR -> chat -> TTS) with barge-in.
// Reads/writes the shared agent config + keys the Playground also uses (same
// origin localStorage), and mirrors the server cart into the site's `jd_cart`.
(function () {
  "use strict";
  var CART_KEY = "jd_cart";
  var SID_KEY = "jd_widget_session";
  var CFG_KEY = "jd_agent_config"; // shared agent settings (Playground writes these too)
  var LS_KEYS = "jd_pg_keys";      // API keys, sent per-request as headers
  var LS_BASE = "jd_pg_base";      // backend URL override

  // Guard against stale localhost backend overrides when deployed on a public host.
  if (location.hostname !== "localhost" && location.hostname !== "127.0.0.1" && /localhost|127\.0\.0\.1/.test(localStorage.getItem(LS_BASE) || "") && window.JD_API_BASE) {
    localStorage.setItem(LS_BASE, window.JD_API_BASE);
  }
  // Backend URL: runtime override (settings) -> page default -> localhost.
  function getBase() {
    return (localStorage.getItem(LS_BASE) || window.JD_API_BASE || "http://localhost:8100").replace(/\/+$/, "");
  }
  // API keys entered in settings are sent as headers; the server falls back to
  // its own env keys when a header is absent.
  function loadKeys() { try { return JSON.parse(localStorage.getItem(LS_KEYS) || "{}"); } catch (e) { return {}; } }
  function authHeaders(withJson) {
    var h = withJson ? { "Content-Type": "application/json" } : {};
    var k = loadKeys();
    if (k.openai) h["X-OpenAI-Key"] = k.openai;
    if (k.gemini) h["X-Gemini-Key"] = k.gemini;
    if (k.elevenlabs) h["X-ElevenLabs-Key"] = k.elevenlabs;
    if (k.deepgram) h["X-Deepgram-Key"] = k.deepgram;
    if (k.cartesia) h["X-Cartesia-Key"] = k.cartesia;
    return h;
  }

  var session = localStorage.getItem(SID_KEY);
  if (!session) { session = "w-" + Math.random().toString(36).slice(2) + Date.now().toString(36); localStorage.setItem(SID_KEY, session); }

  // ---- shared config (written by the Playground / Voice page / this widget) ----
  function normLen(v) {
    if (v === "short") return "low";
    if (v === "long") return "high";
    return v || "medium";
  }
  function cfg() {
    var c = {};
    try { c = JSON.parse(localStorage.getItem(CFG_KEY) || "{}"); } catch (e) {}
    return {
      model_key: c.model_key || "gemini-flash",
      response_length: normLen(c.response_length),
      temperature: c.temperature != null ? c.temperature : 0.5,
      system_prompt: c.system_prompt || null,
      knowledge: c.knowledge || "rag",
      top_k: c.top_k || 4, rerank: !!c.rerank,
      verbatim_turns: c.verbatim_turns != null ? c.verbatim_turns : 6,
      tools_enabled: c.tools_enabled !== undefined ? c.tools_enabled : true,
      enabled_tools: c.enabled_tools && c.enabled_tools.length ? c.enabled_tools : null,
      asr: c.asr && c.asr !== "browser" ? c.asr : "elevenlabs",
      asr_language: c.asr_language || "en",
      tts: c.tts || "elevenlabs", voice: c.voice || "Monika (Indian)",
      endpoint: c.endpoint || 450, buffer: c.buffer != null ? c.buffer : 120,
      barge: c.barge || "medium",
    };
  }
  function chatBody(message, mode) {
    var c = cfg();
    return JSON.stringify({
      session_id: session, message: message, mode: mode || "batch",
      model_key: c.model_key, response_length: c.response_length,
      use_context: c.knowledge === "ragless", use_rag: c.knowledge === "rag",
      top_k: c.top_k, rerank: c.rerank, verbatim_turns: c.verbatim_turns,
      temperature: c.temperature, system_prompt: c.system_prompt,
      tools_enabled: c.tools_enabled, enabled_tools: c.enabled_tools,
    });
  }

  // ---- styles ----
  var css =
    "#nb-fab{position:fixed;right:20px;bottom:20px;z-index:9999;border:none;cursor:pointer;width:58px;height:58px;border-radius:50%;background:linear-gradient(135deg,#FF6B00,#E85D04 60%,#0A4DA2);color:#fff;box-shadow:0 8px 24px rgba(232,93,4,.35);font-size:24px;display:grid;place-items:center}" +
    "#nb-panel{position:fixed;right:20px;bottom:88px;z-index:9999;width:378px;max-width:calc(100vw - 32px);height:560px;max-height:calc(100vh - 120px);background:#fff;border:1px solid #eae4de;border-radius:16px;box-shadow:0 16px 48px rgba(10,77,162,.22);display:none;flex-direction:column;overflow:hidden;font-family:Inter,system-ui,sans-serif}" +
    "#nb-panel.open{display:flex}" +
    "#nb-head{padding:13px 15px;background:linear-gradient(135deg,#FF6B00,#E85D04 58%,#0A4DA2);color:#fff;font-weight:600;font-family:'Space Grotesk',Inter,sans-serif;display:flex;justify-content:space-between;align-items:center}" +
    "#nb-head small{display:block;font-weight:400;opacity:.9;font-size:11px}" +
    "#nb-head .hbtns{display:flex;align-items:center;gap:4px}" +
    "#nb-gear,#nb-x{background:transparent;border:none;color:#fff;font-size:18px;cursor:pointer;line-height:1;padding:2px 4px}" +
    "#nb-settings{position:absolute;inset:54px 0 0 0;background:#fff;z-index:2;padding:14px;overflow-y:auto;display:none;flex-direction:column;gap:10px}" +
    "#nb-settings.open{display:flex}" +
    "#nb-settings h4{margin:0;font-family:'Space Grotesk',Inter,sans-serif;font-size:14px}" +
    "#nb-settings .sec{border-top:1px solid #f3ede7;padding-top:9px;display:flex;flex-direction:column;gap:9px}" +
    "#nb-settings .sec>h5{margin:0;font-size:10px;letter-spacing:.05em;text-transform:uppercase;color:#94a3b8}" +
    "#nb-settings label{display:flex;flex-direction:column;gap:4px;font-size:12px;color:#475569}" +
    "#nb-settings select,#nb-settings input[type=text],#nb-settings input[type=number],#nb-settings input[type=password],#nb-settings textarea{border:1px solid #e2d9d0;border-radius:8px;padding:7px 9px;font:inherit;font-size:13px;color:#0f172a;background:#fff}" +
    "#nb-settings textarea{resize:vertical;min-height:52px;line-height:1.4}" +
    "#nb-settings input[type=range]{width:100%;accent-color:#E85D04}" +
    "#nb-settings .row{display:flex;gap:8px}#nb-settings .row label{flex:1}" +
    "#nb-settings .tg{flex-direction:row;align-items:center;justify-content:space-between}" +
    "#nb-settings .tg input{width:16px;height:16px;accent-color:#E85D04}" +
    "#nb-settings .hintv{font-size:11px;color:#64748b;margin-top:-3px}" +
    "#nb-savecfg{border:none;background:#E85D04;color:#fff;border-radius:9px;padding:10px;cursor:pointer;font-weight:600;margin-top:2px;position:sticky;bottom:0}" +
    "#nb-settings .pl{font-size:11px;color:#64748b}#nb-settings .pl a{color:#0A4DA2}" +
    "#nb-msgs{flex:1;overflow-y:auto;padding:14px;display:flex;flex-direction:column;gap:10px;background:#fffaf5}" +
    ".nb-m{padding:9px 12px;border-radius:13px;max-width:86%;font-size:14px;line-height:1.45;white-space:pre-wrap}" +
    ".nb-u{align-self:flex-end;background:#E85D04;color:#fff}" +
    ".nb-a{align-self:flex-start;background:#fff;border:1px solid #eae4de;color:#0f172a}" +
    ".nb-a.cancelled{opacity:.65}" +
    ".nb-sys{align-self:center;color:#64748b;font-size:12px;text-align:center}" +
    ".nb-prompts{display:flex;flex-wrap:wrap;gap:6px;justify-content:center}" +
    ".nb-chip{border:1px solid #fed7aa;background:#fff;color:#c94a00;border-radius:999px;padding:5px 10px;font-size:11.5px;cursor:pointer;text-align:left;line-height:1.3}" +
    ".nb-chip:hover{background:#fff3e8;border-color:#E85D04}" +
    ".nb-tools{align-self:flex-start;font-size:11px;color:#0A4DA2}" +
    "#nb-status{font-size:11px;color:#64748b;padding:3px 14px;background:#fffaf5;min-height:16px}" +
    "#nb-keybanner{display:none;align-items:center;justify-content:space-between;gap:8px;padding:9px 12px;background:#fff7ed;border-bottom:1px solid #fed7aa;color:#9a3412;font-size:12px;line-height:1.35}" +
    "#nb-keybanner.show{display:flex}" +
    "#nb-keybanner button{flex:0 0 auto;border:none;background:#E85D04;color:#fff;border-radius:7px;padding:5px 9px;font-size:11.5px;font-weight:600;cursor:pointer}" +
    "#nb-form{display:flex;gap:7px;padding:10px;border-top:1px solid #f3ede7;background:#fff;align-items:center}" +
    "#nb-mic{border:1px solid #e2d9d0;background:#fff;color:#E85D04;border-radius:10px;width:40px;height:38px;cursor:pointer;display:grid;place-items:center;flex:0 0 auto}" +
    "#nb-mic.on{background:#E85D04;color:#fff;border-color:#E85D04}" +
    "#nb-mic.spk{background:#0A4DA2;color:#fff;border-color:#0A4DA2}" +
    "#nb-in{flex:1;border:1px solid #e2d9d0;border-radius:10px;padding:9px 11px;font:inherit;font-size:14px;min-width:0}" +
    "#nb-send{border:none;background:#E85D04;color:#fff;border-radius:10px;padding:0 13px;cursor:pointer;font-weight:600}";
  var st = document.createElement("style"); st.textContent = css; document.head.appendChild(st);

  var fab = document.createElement("button");
  fab.id = "nb-fab"; fab.title = "Ask Justdial Voice AI"; fab.setAttribute("aria-label", "Ask Justdial Voice AI"); fab.innerHTML = "&#128172;";
  var panel = document.createElement("div");
  panel.id = "nb-panel";
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", "Ask Justdial Voice AI");
  panel.innerHTML =
    '<div id="nb-head"><div>Ask Justdial Voice AI<small>Text or voice · full MSME &amp; Genie tools</small></div>' +
    '<div class="hbtns"><button id="nb-gear" title="Agent settings" aria-label="Agent settings">&#9881;</button><button id="nb-x" aria-label="Close">&times;</button></div></div>' +
    '<div id="nb-settings"></div>' +
    '<div id="nb-keybanner"><span><strong>BYO-Key Mode:</strong> Add your Gemini (and optional ElevenLabs) key in Settings, or switch ASR/TTS to browser.</span><button id="nb-openkeys" type="button">API Keys &#9881;</button></div>' +
    '<div id="nb-msgs"><div class="nb-m nb-sys">Namaste! Ask Justdial Voice AI by typing or tapping the mic. Try one of these:</div>' +
    '<div class="nb-prompts">' +
      '<button type="button" class="nb-chip">What are the 6 features in JD Sixer Pack?</button>' +
      '<button type="button" class="nb-chip">Compare monthly vs annual savings on Smart Assist</button>' +
      '<button type="button" class="nb-chip">Add JD Sixer Pack to my cart and check total</button>' +
      '<button type="button" class="nb-chip">What documents are needed for Instant KYC?</button>' +
    '</div></div>' +
    '<div id="nb-status"></div>' +
    '<form id="nb-form"><button id="nb-mic" type="button" title="Voice" aria-label="Toggle voice input"><svg viewBox="0 0 24 24" width="18" height="18"><path fill="currentColor" d="M12 14a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v5a3 3 0 0 0 3 3Zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 11h-2Z"/></svg></button>' +
    '<input id="nb-in" autocomplete="off" placeholder="Ask Justdial Voice AI..." aria-label="Ask Justdial Voice AI" /><button id="nb-send" type="submit">Send</button></form>';
  document.body.appendChild(fab); document.body.appendChild(panel);

  var msgs = panel.querySelector("#nb-msgs"), input = panel.querySelector("#nb-in"),
      sendBtn = panel.querySelector("#nb-send"), micBtn = panel.querySelector("#nb-mic"),
      statusEl = panel.querySelector("#nb-status"), keyBanner = panel.querySelector("#nb-keybanner");

  function checkKeyBanner() {
    var k = loadKeys();
    if (k.gemini || k.openai) { keyBanner.classList.remove("show"); return; }
    fetch(getBase() + "/health").then(function (r) { return r.json(); }).then(function (d) {
      var ke = (d && d.keys_env) || {};
      var hasServer = !!(ke.gemini || ke.openai);
      keyBanner.classList.toggle("show", !hasServer);
    }).catch(function () {});
  }
  panel.querySelector("#nb-openkeys").addEventListener("click", function () {
    buildSettings(); settingsEl.classList.add("open");
    var el = settingsEl.querySelector("#s-kge"); if (el) el.focus();
  });

  function add(role, text) { var d = document.createElement("div"); d.className = "nb-m nb-" + role; d.textContent = text; msgs.appendChild(d); msgs.scrollTop = msgs.scrollHeight; return d; }
  function status(t) { statusEl.textContent = t || ""; }
  function toggle(open) { panel.classList.toggle("open", open); if (open) { checkKeyBanner(); setTimeout(function () { input.focus(); }, 50); } }
  fab.addEventListener("click", function () { toggle(!panel.classList.contains("open")); });
  panel.querySelector("#nb-x").addEventListener("click", function () { toggle(false); });

  // ---- exhaustive in-widget settings (mirrors the Playground config surface) ----
  var settingsEl = panel.querySelector("#nb-settings"), gearBtn = panel.querySelector("#nb-gear");
  var VOICEMAP = {};
  function buildSettings() {
    var c = cfg(), k = loadKeys();
    settingsEl.innerHTML =
      '<h4>Agent settings</h4>' +

      '<div class="sec"><h5>Model &amp; generation</h5>' +
        '<label>Model<select id="s-model"></select></label>' +
        '<label>Response length<select id="s-len">' +
          opt(["low", "medium", "high"], c.response_length, { low: "Short (Low)", medium: "Medium", high: "Long (High)" }) + '</select></label>' +
        '<label>Temperature <span id="s-tempv" class="hintv"></span>' +
          '<input type="range" id="s-temp" min="0" max="1" step="0.05" value="' + c.temperature + '"></label>' +
        '<label>System prompt (optional)<textarea id="s-sys" placeholder="Override the agent persona / instructions...">' + esc(c.system_prompt || "") + '</textarea></label>' +
      '</div>' +

      '<div class="sec"><h5>Knowledge</h5>' +
        '<label>Mode<select id="s-know">' +
          opt(["rag", "ragless", "none"], c.knowledge, { rag: "RAG (retrieve chunks)", ragless: "Full context (no retrieval)", none: "None (model only)" }) + '</select></label>' +
        '<div class="row"><label>Top-K chunks<input type="number" id="s-topk" min="1" max="20" value="' + c.top_k + '"></label>' +
        '<label class="tg" style="align-self:flex-end;flex:0 0 auto">Rerank<input type="checkbox" id="s-rerank"' + (c.rerank ? " checked" : "") + '></label></div>' +
        '<div class="hintv">Top-K &amp; rerank apply only in RAG mode.</div>' +
      '</div>' +

      '<div class="sec"><h5>Memory &amp; tools</h5>' +
        '<label>Verbatim turns kept<input type="number" id="s-verb" min="0" max="30" value="' + c.verbatim_turns + '"></label>' +
        '<label class="tg">Tools (cart, pricing, sorting...)<input type="checkbox" id="s-tools"' + (c.tools_enabled ? " checked" : "") + '></label>' +
      '</div>' +

      '<div class="sec"><h5>Speech in (ASR)</h5>' +
        '<label>Provider<select id="s-asr">' + opt(["openai", "gemini", "elevenlabs", "deepgram"], c.asr) + '</select></label>' +
        '<label>Recognition language<select id="s-asrlang">' +
          opt(["en", "auto", "ta", "hi", "te", "ml", "kn", "es", "fr", "de", "ja", "zh", "ar", "pt", "ru"], c.asr_language,
            { en: "English", auto: "Auto-detect", ta: "Tamil", hi: "Hindi", te: "Telugu", ml: "Malayalam", kn: "Kannada", es: "Spanish", fr: "French", de: "German", ja: "Japanese", zh: "Chinese", ar: "Arabic", pt: "Portuguese", ru: "Russian" }) + '</select></label>' +
        '<div class="hintv">Pin a language so short/accented speech is not misdetected. Auto-detect lets the provider guess.</div>' +
        '<label>End-of-speech silence (ms)<input type="number" id="s-endpoint" min="200" max="3000" step="50" value="' + c.endpoint + '"></label>' +
      '</div>' +

      '<div class="sec"><h5>Speech out (TTS)</h5>' +
        '<div class="row"><label>Provider<select id="s-tts">' + opt(["openai", "gemini", "elevenlabs", "deepgram", "cartesia"], c.tts) + '</select></label>' +
        '<label>Voice<select id="s-voice"></select></label></div>' +
        '<label>Playback buffer (ms)<input type="number" id="s-buffer" min="0" max="800" step="10" value="' + c.buffer + '"></label>' +
        '<label>Barge-in (interrupt)<select id="s-barge">' +
          opt(["off", "low", "medium", "high"], c.barge, { off: "Off", low: "Low sensitivity", medium: "Medium sensitivity", high: "High sensitivity" }) + '</select></label>' +
      '</div>' +

      '<div class="sec"><h5>Connection &amp; API keys</h5>' +
        '<label>Backend URL<input type="text" id="s-base" placeholder="http://localhost:8100" value="' + esc(localStorage.getItem(LS_BASE) || window.JD_API_BASE || "") + '"></label>' +
        '<label>OpenAI key<input type="password" id="s-koa" placeholder="sk-..." value="' + esc(k.openai || "") + '"></label>' +
        '<label>Gemini key<input type="password" id="s-kge" placeholder="AIza..." value="' + esc(k.gemini || "") + '"></label>' +
        '<label>ElevenLabs key<input type="password" id="s-kel" placeholder="sk_... (optional; or use Browser ASR/TTS)" value="' + esc(k.elevenlabs || "") + '"></label>' +
        '<label>Deepgram key (optional)<input type="password" id="s-kdg" placeholder="dg-... (nova-3 ASR / aura-2 TTS)" value="' + esc(k.deepgram || "") + '"></label>' +
        '<label>Cartesia key (optional)<input type="password" id="s-kct" placeholder="sk_car_... (sonic-3 TTS)" value="' + esc(k.cartesia || "") + '"></label>' +
        '<div class="hintv">Gemini is needed for RAG + Gemini LLM; Browser ASR/TTS works with zero ElevenLabs key. Stored only in this browser (blank = server keys).</div>' +
      '</div>' +

      '<button id="nb-savecfg">Save settings</button>' +
      '<div class="pl">Open the full <a href="playground/voice.html">Voice agent &#8599;</a></div>';

    // temperature live readout
    var tSlider = settingsEl.querySelector("#s-temp"), tOut = settingsEl.querySelector("#s-tempv");
    var showTemp = function () { tOut.textContent = Number(tSlider.value).toFixed(2); };
    tSlider.addEventListener("input", showTemp); showTemp();

    // models (keyed to current backend + keys)
    fetch(getBase() + "/models", { headers: authHeaders(false) }).then(function (r) { return r.json(); }).then(function (d) {
      settingsEl.querySelector("#s-model").innerHTML = (d.models || []).map(function (m) {
        return '<option value="' + m.key + '"' + (m.key === c.model_key ? " selected" : "") + '>' + m.label + (m.available ? "" : " (no key)") + '</option>';
      }).join("");
    }).catch(function () {});
    // voices depend on TTS provider
    fetch(getBase() + "/voices", { headers: authHeaders(false) }).then(function (r) { return r.json(); }).then(function (d) {
      VOICEMAP = d.tts || {}; syncVoiceSel(c.voice);
    }).catch(function () {});
    settingsEl.querySelector("#s-tts").addEventListener("change", function () { syncVoiceSel(); });
    settingsEl.querySelector("#nb-savecfg").addEventListener("click", saveSettings);
  }
  function opt(vals, sel, labels) {
    return vals.map(function (v) { return '<option value="' + v + '"' + (v === sel ? " selected" : "") + '>' + ((labels && labels[v]) || v) + '</option>'; }).join("");
  }
  function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
  function syncVoiceSel(want) {
    var prov = settingsEl.querySelector("#s-tts").value, list = VOICEMAP[prov] || [];
    var fallback = prov === "elevenlabs" && list.indexOf("Monika (Indian)") !== -1 ? "Monika (Indian)" : list[0];
    settingsEl.querySelector("#s-voice").innerHTML = opt(list, want || fallback);
  }
  function num(sel, dflt) { var n = parseFloat(val(sel)); return isNaN(n) ? dflt : n; }
  function saveSettings() {
    var prev = {}; try { prev = JSON.parse(localStorage.getItem(CFG_KEY) || "{}"); } catch (e) {}
    var sys = val("#s-sys").trim();
    var next = Object.assign({}, prev, {
      model_key: val("#s-model"), response_length: val("#s-len"),
      temperature: num("#s-temp", 0.5), system_prompt: sys || null,
      knowledge: val("#s-know"), top_k: num("#s-topk", 4), rerank: settingsEl.querySelector("#s-rerank").checked,
      verbatim_turns: num("#s-verb", 6), tools_enabled: settingsEl.querySelector("#s-tools").checked,
      asr: val("#s-asr"), asr_language: val("#s-asrlang"), endpoint: num("#s-endpoint", 450),
      tts: val("#s-tts"), voice: val("#s-voice"), buffer: num("#s-buffer", 120), barge: val("#s-barge"),
    });
    localStorage.setItem(CFG_KEY, JSON.stringify(next));

    // connection + keys
    var base = val("#s-base").trim();
    if (base) localStorage.setItem(LS_BASE, base.replace(/\/+$/, "")); else localStorage.removeItem(LS_BASE);
    var keys = Object.assign({}, loadKeys(), {
      openai: val("#s-koa").trim(),
      gemini: val("#s-kge").trim(),
      elevenlabs: val("#s-kel").trim(),
      deepgram: val("#s-kdg").trim(),
      cartesia: val("#s-kct").trim(),
    });
    localStorage.setItem(LS_KEYS, JSON.stringify(keys));

    settingsEl.classList.remove("open");
    checkKeyBanner();
    add("sys", "Settings saved.");
  }
  function val(sel) { return settingsEl.querySelector(sel).value; }
  gearBtn.addEventListener("click", function () {
    if (settingsEl.classList.contains("open")) { settingsEl.classList.remove("open"); return; }
    buildSettings(); settingsEl.classList.add("open");
  });

  // ---- cart bridge ----
  function syncCart() {
    fetch(getBase() + "/cart?session_id=" + encodeURIComponent(session), { headers: authHeaders(false) }).then(function (r) { return r.json(); })
      .then(function (d) {
        var items = (d.items || []).map(function (i) { return { product_id: i.product_id, product_name: i.product_name, tier: i.tier, seats: i.seats, price: i.price_monthly }; });
        localStorage.setItem(CART_KEY, JSON.stringify(items));
        window.dispatchEvent(new Event("jd:cart-refresh"));
      }).catch(function () {});
  }

  // ---- chat turn (shared by text + voice, SSE streaming) ----
  function chatTurn(message, onSentence) {
    var bubble = add("a", "...");
    var acc = "", pending = "", meta = null, hadError = false;
    var sentenceChain = Promise.resolve();
    function queueSentence(s) {
      if (!onSentence || hadError || V.cancelled) return;
      var t = s.trim();
      if (!t) return;
      sentenceChain = sentenceChain.then(function () { return onSentence(t); });
    }
    return fetch(getBase() + "/chat/stream", { method: "POST", headers: authHeaders(true), body: chatBody(message, "stream") })
      .then(async function (r) {
        if (!r.ok || !r.body) {
          bubble.textContent = "Stream failed (" + r.status + ")";
          return null;
        }
        var reader = r.body.getReader(), dec = new TextDecoder(), buf = "";
        for (;;) {
          if (onSentence && V.cancelled) { try { reader.cancel(); } catch (e) {} break; }
          var res = await reader.read();
          if (res.done) break;
          buf += dec.decode(res.value, { stream: true });
          var parts = buf.split("\n\n");
          buf = parts.pop();
          for (var i = 0; i < parts.length; i++) {
            var lines = parts[i].split("\n");
            var line = null;
            for (var j = 0; j < lines.length; j++) {
              if (lines[j].indexOf("data: ") === 0) { line = lines[j]; break; }
            }
            if (!line) continue;
            var ev = JSON.parse(line.slice(6));
            if (ev.type === "delta") {
              acc += ev.text;
              pending += ev.text;
              bubble.textContent = acc;
              msgs.scrollTop = msgs.scrollHeight;
              var m;
              while ((m = pending.match(/[^.!?।]*[.!?।]+\s/)) && m[0].trim().length > 2) {
                queueSentence(m[0]);
                pending = pending.slice(m[0].length);
              }
            } else if (ev.type === "error") {
              hadError = true;
              bubble.textContent = "Sorry, " + ev.error;
            } else if (ev.type === "done") {
              meta = ev.meta;
              var calls = (meta && meta.tool_calls) || [];
              if (calls.length) {
                var toolLine = add("tools", "ran: " + calls.map(function (c) { return c.name; }).join(", "));
                var checkedOut = calls.some(function (c) { return c.name === "checkout" || c.name === "checkout_item"; });
                if (checkedOut) {
                  var prevCart = [];
                  try { prevCart = JSON.parse(localStorage.getItem(CART_KEY) || "[]"); } catch (e) {}
                  var oidMatch = acc.match(/\bJD-[A-Z0-9]{4,}\b/);
                  var oid = oidMatch ? oidMatch[0] : "JD-CONFIRMED";
                  var prevTotal = prevCart.reduce(function (s, it) { return s + (Number(it.price) || 0) * (Number(it.seats) || 1); }, 0);
                  if (!prevTotal) {
                    var rsMatch = acc.match(/₹\s*([\d,]+)/);
                    if (rsMatch) prevTotal = Number(rsMatch[1].replace(/,/g, "")) || 0;
                  }
                  var prevCount = prevCart.length || 1;
                  localStorage.removeItem(CART_KEY);
                  window.dispatchEvent(new CustomEvent("jd:cart-checkout", {
                    detail: { order_id: oid, count: prevCount, monthly_total: prevTotal }
                  }));
                  toolLine.textContent += " · " + oid + " confirmed";
                  msgs.scrollTop = msgs.scrollHeight;
                }
                syncCart();
                var loggedLead = calls.some(function (c) { return c.name === "qualify_and_log_lead"; });
                var loggedTicket = calls.some(function (c) { return c.name === "create_support_ticket"; });
                if (calls.some(function (c) { return c.name === "end_call"; })) {
                  V.pendingEnd = true;
                  if (!onSentence) setTimeout(completeWidgetEnd, 1400);
                }
                if (loggedLead || loggedTicket) {
                  fetch(getBase() + "/ops?session_id=" + encodeURIComponent(session), { headers: authHeaders(false) })
                    .then(function (resp) { return resp.json(); })
                    .then(function (ops) {
                      var ids = [];
                      var leads = (ops && ops.leads) || [];
                      var tickets = (ops && ops.tickets) || [];
                      if (loggedLead && leads.length) ids.push(leads[leads.length - 1].lead_id);
                      if (loggedTicket && tickets.length) ids.push(tickets[tickets.length - 1].ticket_id);
                      if (ids.length) {
                        toolLine.textContent += " · " + ids.join(", ");
                        msgs.scrollTop = msgs.scrollHeight;
                      }
                    }).catch(function () {});
                }
              }
            }
          }
        }
        if (pending.trim()) queueSentence(pending);
        await sentenceChain;
        if (hadError) return null;
        return { text: acc, meta: meta };
      })
      .catch(function (e) { bubble.textContent = "Connection error: " + e.message; return null; });
  }

  // text send + starter prompt chips
  function submitText(text) {
    var v = (text || "").trim(); if (!v || sendBtn.disabled) return;
    add("u", v); sendBtn.disabled = true; input.disabled = true;
    chatTurn(v).finally(function () { sendBtn.disabled = false; input.disabled = false; input.focus(); });
  }
  panel.querySelector("#nb-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var v = input.value.trim(); if (!v) return; input.value = "";
    submitText(v);
  });
  panel.querySelectorAll(".nb-chip").forEach(function (btn) {
    btn.addEventListener("click", function () { submitText(btn.textContent); });
  });

  // ============ VOICE ============
  var V = { on: false, phase: "idle", stream: null, ac: null, an: null, buf: null,
            ttsAn: null, ttsBuf: null, rec: null, chunks: [], lastVoice: 0, noise: 0.01,
            queue: [], src: null, playing: false, cancelled: false, streamingTts: false,
            echoGain: 0.4, bargeFrames: 0, playTs: 0, turnGen: 0, pendingEnd: false };
  var BARGE_GRACE = 140; // let echo coupling converge before judging interruptions
  var START_FRAMES = 3;  // sustained frames of voice before we start recording (rejects taps)
  var BARGE_PRESETS = { off: { en: false, th: 1, fr: 999 }, low: { en: true, th: 0.06, fr: 7 }, medium: { en: true, th: 0.045, fr: 5 }, high: { en: true, th: 0.032, fr: 4 } };
  function bargeP() { return BARGE_PRESETS[cfg().barge] || BARGE_PRESETS.medium; }

  function rmsOf(an, b) { an.getFloatTimeDomainData(b); var s = 0; for (var i = 0; i < b.length; i++) s += b[i] * b[i]; return Math.sqrt(s / b.length); }
  function mic() { return rmsOf(V.an, V.buf); }
  function ttsLvl() { return V.playing ? rmsOf(V.ttsAn, V.ttsBuf) : 0; }
  function thr() { return Math.max(0.02, V.noise * 2.5 + 0.012); }
  // A transcript is real speech only if it has >=2 letters after removing
  // bracketed audio-event tags like "(footsteps)" or "[laughter]".
  function isSpeech(t) {
    var w = (t || "").replace(/[\(\[\{\*][^\)\]\}\*]*[\)\]\}\*]/g, "").replace(/[^A-Za-z0-9À-ɏऀ-෿]+/g, "");
    return w.length >= 2;
  }

  function setMic(cls, txt) { micBtn.className = cls; if (txt !== undefined) status(txt); }

  async function ensureMic() {
    if (V.stream) return;
    V.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    V.ac = new (window.AudioContext || window.webkitAudioContext)();
    var s = V.ac.createMediaStreamSource(V.stream);
    V.an = V.ac.createAnalyser(); V.an.fftSize = 1024; V.buf = new Float32Array(V.an.fftSize); s.connect(V.an);
    V.ttsAn = V.ac.createAnalyser(); V.ttsAn.fftSize = 1024; V.ttsBuf = new Float32Array(V.ttsAn.fftSize); V.ttsAn.connect(V.ac.destination);
  }
  async function calibrate() { var a = [], t = performance.now(); while (performance.now() - t < 450) { a.push(mic()); await new Promise(function (r) { setTimeout(r, 30); }); } V.noise = a.reduce(function (x, y) { return x + y; }, 0) / a.length; }

  function loop() {
    if (!V.on) return;
    var lvl = mic(), now = performance.now(), th = thr();
    if (V.phase === "speaking") {
      var bp = bargeP(), out = ttsLvl(), residual = lvl - V.echoGain * out;
      var speaking = residual > bp.th;
      if (!speaking && out > 0.005) V.echoGain = Math.min(4, Math.max(0, V.echoGain * 0.97 + (lvl / out) * 0.03));
      if (bp.en && now - V.playTs > BARGE_GRACE) {
        // Require sustained speech-band energy: a single loud transient (tap,
        // footstep) is too brief to accumulate frames, and dips decay quickly.
        V.bargeFrames = speaking ? V.bargeFrames + 1 : Math.max(0, V.bargeFrames - 2);
        if (V.bargeFrames >= bp.fr) bargeIn();
      }
    } else if (V.phase === "listening") {
      if (lvl > th) { V.listenFrames = (V.listenFrames || 0) + 1; if (V.listenFrames >= START_FRAMES) { V.listenFrames = 0; beginRec(); } }
      else { V.listenFrames = Math.max(0, (V.listenFrames || 0) - 1); }
    } else if (V.phase === "recording") { if (lvl > th) V.lastVoice = now; if (now - V.lastVoice > cfg().endpoint) endRec(); }
    requestAnimationFrame(loop);
  }

  function pickMime() { var ms = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"]; for (var i = 0; i < ms.length; i++) if (MediaRecorder.isTypeSupported(ms[i])) return ms[i]; return ""; }
  function beginRec() {
    V.chunks = []; V.rec = new MediaRecorder(V.stream, { mimeType: pickMime() });
    V.rec.ondataavailable = function (e) { if (e.data.size) V.chunks.push(e.data); };
    V.rec.onstop = onRec; V.rec.start(); V.lastVoice = performance.now();
    V.phase = "recording"; setMic("on", "listening...");
  }
  function endRec() { if (V.rec && V.rec.state !== "inactive") V.rec.stop(); }
  async function onRec() {
    var blob = new Blob(V.chunks, { type: V.rec.mimeType });
    if (blob.size < 1200) { V.phase = "listening"; status("listening..."); return; }
    V.phase = "thinking"; setMic("on", "transcribing...");
    var fd = new FormData(); fd.append("provider", cfg().asr); fd.append("language", cfg().asr_language); fd.append("file", blob, "u.webm");
    try {
      var d = await (await fetch(getBase() + "/asr", { method: "POST", headers: authHeaders(false), body: fd })).json();
      if (d.error) { V.phase = "listening"; status("ASR: " + d.error); return; }
      var said = (d.text || "").trim();
      if (!isSpeech(said)) { V.phase = "listening"; status("listening..."); return; } // ignored: background noise
      add("u", said);
      V.turnGen += 1;
      var myGen = V.turnGen;
      V.cancelled = false; V.streamingTts = true;
      setMic("on", "thinking...");
      var ttsState = { spoke: false };
      var chat = await chatTurn(said, function (sentence) {
        return speakSentence(sentence, ttsState, myGen);
      });
      V.streamingTts = false;
      if (V.pendingEnd && !V.cancelled && myGen === V.turnGen && (!chat || !ttsState.spoke || (!V.playing && !V.queue.length))) {
        completeWidgetEnd();
        return;
      }
      if (!V.cancelled && myGen === V.turnGen && (!chat || !ttsState.spoke || (!V.playing && !V.queue.length))) resume();
    } catch (e) { V.streamingTts = false; V.phase = "listening"; status("error: " + e.message); }
  }

  // Sentence-by-sentence streaming TTS via Web Audio + double-talk barge
  async function speakSentence(text, ttsState, myGen) {
    if (V.cancelled || (myGen !== undefined && myGen !== V.turnGen)) return;
    var c = cfg(), ab;
    try {
      var r = await fetch(getBase() + "/tts", { method: "POST", headers: authHeaders(true), body: JSON.stringify({ text: text, provider: c.tts, voice: c.voice, language: c.asr_language }) });
      if (!r.ok || V.cancelled || (myGen !== undefined && myGen !== V.turnGen)) return;
      ab = await r.arrayBuffer();
    } catch (e) { return; }
    if (V.cancelled || (myGen !== undefined && myGen !== V.turnGen)) return;
    if (!ttsState.spoke) {
      ttsState.spoke = true;
      await new Promise(function (res) { setTimeout(res, c.buffer); });
      if (V.cancelled || (myGen !== undefined && myGen !== V.turnGen)) return;
      V.phase = "speaking"; V.playTs = performance.now(); V.bargeFrames = 0;
      setMic("spk", "speaking...");
    }
    await enqueue(ab, myGen);
  }
  async function enqueue(ab, myGen) {
    if (V.cancelled || (myGen !== undefined && myGen !== V.turnGen)) return;
    var b; try { b = await V.ac.decodeAudioData(ab.slice(0)); } catch (e) { return; }
    if (V.cancelled || (myGen !== undefined && myGen !== V.turnGen)) return;
    V.queue.push(b); if (!V.playing) playNext();
  }
  function playNext() {
    if (V.cancelled) { V.queue = []; V.playing = false; return; }
    var b = V.queue.shift();
    if (!b) {
      V.playing = false;
      if (V.pendingEnd && !V.streamingTts) { completeWidgetEnd(); return; }
      if (V.phase === "speaking" && !V.streamingTts) resume();
      return;
    }
    V.playing = true; var s = V.ac.createBufferSource(); s.buffer = b; s.connect(V.ttsAn);
    s.onended = function () { V.src = null; playNext(); }; V.src = s;
    if (!V.playTs) V.playTs = performance.now(); s.start();
  }
  function stopAudio() { V.turnGen += 1; V.cancelled = true; V.streamingTts = false; V.queue = []; if (V.src) { try { V.src.onended = null; V.src.stop(); } catch (e) {} V.src = null; } V.playing = false; }
  function bargeIn() {
    V.pendingEnd = false;
    stopAudio();
    var last = msgs.querySelectorAll(".nb-a"); if (last.length) last[last.length - 1].classList.add("cancelled");
    fetch(getBase() + "/session/cancel_last", { method: "POST", headers: authHeaders(true), body: JSON.stringify({ session_id: session }) }).catch(function () {});
    resume();
  }
  function resume() { if (!V.on) { setMic("", ""); return; } V.playing = false; V.phase = "listening"; setMic("on", "listening..."); }
  function completeWidgetEnd() {
    V.pendingEnd = false;
    stopVoice();
    add("sys", "Session ended.");
    setTimeout(function () { toggle(false); }, 350);
  }

  async function startVoice() {
    try { await ensureMic(); } catch (e) { status("mic permission denied"); return; }
    if (V.ac.state === "suspended") await V.ac.resume();
    V.on = true; V.pendingEnd = false; V.phase = "listening"; setMic("on", "calibrating...");
    await calibrate(); status("listening..."); requestAnimationFrame(loop);
  }
  function stopVoice() { V.on = false; V.pendingEnd = false; stopAudio(); if (V.rec && V.rec.state !== "inactive") try { V.rec.stop(); } catch (e) {} V.phase = "idle"; setMic("", ""); }
  micBtn.addEventListener("click", function () { V.on ? stopVoice() : startVoice(); });
})();
