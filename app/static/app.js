/* Twiggy Genie SPA — Continuous Live Voice (Hinglish), Auto-Location + Smooth Scroll Map,
   G3 Live Order Tracking pushed into Chat, Group Orders, Persistent History, Memory & Ratings */
const LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
const REVIEW_TAGS = [
  "Great taste",
  "Fast delivery",
  "Hot & fresh",
  "Value for money",
  "Too spicy",
  "Too oily",
  "Cold food",
  "Late delivery",
  "Packaging issue",
];

const state = {
  token: localStorage.getItem("twiggy_token") || "",
  user: null,
  sessionId: localStorage.getItem("twiggy_session") || "",
  activeOrderId: null,
  lastOrderStatus: null,
  orderStreamAbort: null,
  sending: false,
  // Voice state
  ttsEnabled: false,
  liveVoiceActive: false,
  speaking: false,
  recognizing: false,
  recognition: null,
  availableVoices: [],
  // Memory / favorites
  favoriteIds: new Set(),
  promptedReviewFor: new Set(),
  announcedStatuses: new Set(),
  savedGroupsCache: [],
  restaurantsCache: [],
  menuBrowser: { restaurants: [], currentRest: null, dishes: [], dietFilter: "" },
  theme: localStorage.getItem("twiggy_theme") || "light",
  accent: localStorage.getItem("twiggy_accent") || "saffron",
  orderSound: localStorage.getItem("twiggy_order_sound") !== "off",
  devTrace: localStorage.getItem("twiggy_dev_trace") === "on",
  // Maps
  trackerMap: null,
  trackerMarkers: {},
  trackerLine: null,
  pickerMap: null,
  pickerMarker: null,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function formatSimpleMarkdown(text) {
  let safe = escapeHtml(text);
  safe = safe.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  safe = safe.replace(/`([^`]+)`/g, "<code>$1</code>");
  return safe;
}

/* ---------- Voice Engine (SpeechSynthesis fix + Continuous Live Voice) ---------- */
function loadVoices() {
  if (!("speechSynthesis" in window)) return;
  state.availableVoices = window.speechSynthesis.getVoices() || [];
}
if ("speechSynthesis" in window) {
  loadVoices();
  window.speechSynthesis.onvoiceschanged = loadVoices;
}

function unlockSpeechAudio() {
  if (!("speechSynthesis" in window)) return false;
  try {
    window.speechSynthesis.resume();
    const silent = new SpeechSynthesisUtterance(" ");
    silent.volume = 0;
    window.speechSynthesis.speak(silent);
    loadVoices();
    return true;
  } catch (_) {
    return false;
  }
}

function scoreVoice(voice, targetLang) {
  const name = (voice.name || "").toLowerCase();
  const lang = (voice.lang || "").toLowerCase();
  const want = (targetLang || "en-IN").toLowerCase();
  const wantBase = want.slice(0, 2);

  let score = 0;
  // Strongly prefer modern Neural / Natural / Online / Google voices over robotic legacy SAPI voices.
  if (/(natural|neural|online|wavenet|studio|premium|enhanced)/.test(name)) score += 60;
  if (/google/.test(name)) score += 45;
  if (/(neerja|swara|prabhat|madhur|rishi|veena|lekha|heera|ravi|samantha|karen|moira|aria|jenny|ava|andrew|emma|brian|sonia|libby)/.test(name)) score += 25;
  if (/(microsoft\s+(david|zira|mark)|espeak|festival|robot)/.test(name)) score -= 35;

  // Prefer natural Indian English or matching Hindi/English locale.
  if (lang === want) score += 35;
  else if (lang.startsWith(wantBase)) score += 20;
  else if (lang === "en-in") score += 22;
  else if (lang.startsWith("en-")) score += 10;
  else score -= 40;

  if (voice.default) score += 2;
  return score;
}

function pickBestVoice(lang) {
  const voices = state.availableVoices.length
    ? state.availableVoices
    : ("speechSynthesis" in window ? window.speechSynthesis.getVoices() : []);
  if (!voices.length) return null;
  return [...voices].sort((a, b) => scoreVoice(b, lang) - scoreVoice(a, lang))[0] || null;
}

function cleanTextForSpeech(text) {
  let out = String(text || "")
    // Drop fenced code blocks, markdown tables, URLs, and HTML tags.
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/\|[-:| ]+\|/g, " ")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/https?:\/\/\S+/g, " ")
    .replace(/<[^>]+>/g, " ")
    // Drop internal IDs & UUID fragments a normal listener doesn't want read aloud.
    .replace(/\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, "")
    .replace(/\(\s*(?:[RD]\d{3,4}|demo(?:\s+contact|\s+payment)?)\s*\)/gi, "")
    .replace(/\b[RD]\d{3,4}\b/g, "")
    .replace(/\border_id\b/gi, "order")
    // Convert currency & common shorthand to natural spoken words.
    .replace(/₹\s*(\d{1,3}(?:,\d{2,3})*)(?:\.00)?/g, (_, num) => `${num.replace(/,/g, "")} rupees`)
    .replace(/₹\s*(\d+)\.(\d+)/g, (_, r, p) => (p === "0" || p === "00" ? `${r} rupees` : `${r} rupees and ${p.padEnd(2, "0").slice(0, 2)} paise`))
    .replace(/\bRs\.?\s*(\d+(?:,\d+)*)(?:\.00)?/gi, (_, num) => `${num.replace(/,/g, "")} rupees`)
    .replace(/\b(\d+(?:\.\d+)?)\s*km\b/gi, "$1 kilometers")
    .replace(/\b(\d+)\s*mins?\b/gi, "$1 minutes")
    .replace(/\bETA\b/g, "estimated delivery time")
    .replace(/\bqty\b/gi, "quantity")
    .replace(/\s*&\s*/g, " and ")
    // Strip markdown formatting, pipes, bullets, arrows, stars, ticks, and ALL emojis/pictographs.
    .replace(/[#*`_~|•·▪▸▸◆◇►✓✔☑✅✗✘✕✖★☆⭐→←↑↓↔—–]/g, " ");

  try {
    out = out
      .replace(/\p{Extended_Pictographic}/gu, " ")
      .replace(/\p{Emoji_Presentation}/gu, " ")
      .replace(/[\u200d\ufe0f\u20e3]/g, "");
  } catch (_) {
    // Older browsers without Unicode property escapes.
    out = out.replace(/[\u2600-\u27BF\uE000-\uF8FF]/g, " ");
  }

  out = out
    .replace(/\s+([,.;:!?])/g, "$1")
    .replace(/([,.;:!?]){2,}/g, "$1")
    .replace(/\(\s*\)/g, " ")
    .replace(/\s+/g, " ")
    .trim();

  // Keep spoken summaries concise and conversational (first 3 sentences, max ~340 chars).
  // Decimal-aware match keeps numbers like "3.2 kilometers" intact instead of splitting at ".".
  const sentences = out.match(/(?:\d\.\d|[^.!?])+[.!?]*/g) || [];
  const chosen = [];
  let totalLen = 0;
  for (const raw of sentences) {
    const s = raw.trim();
    if (!s || s.length < 2) continue;
    if (chosen.length > 0 && (chosen.length >= 3 || totalLen + s.length > 340)) break;
    chosen.push(s);
    totalLen += s.length + 1;
  }
  const summary = chosen.join(" ").trim();
  return summary.length > 360 ? summary.slice(0, 357).replace(/\s+\S*$/, "") + "." : summary;
}

function splitSpeechSentences(text) {
  const parts = String(text || "").match(/(?:\d\.\d|[^.!?])+[.!?]*/g) || [text];
  return parts.map((p) => p.trim()).filter((p) => p.length > 0);
}

function speakText(text, onFinished = null) {
  if ((!state.ttsEnabled && !state.liveVoiceActive) || !("speechSynthesis" in window)) {
    if (onFinished) onFinished();
    return;
  }
  const cleaned = cleanTextForSpeech(text);
  if (!cleaned) {
    if (onFinished) onFinished();
    return;
  }
  const chunks = splitSpeechSentences(cleaned);
  let idx = 0;
  let aborted = false;

  const done = () => {
    if (aborted) return;
    aborted = true;
    state.speaking = false;
    const statusEl = $("voice-status");
    if (!state.liveVoiceActive) statusEl.classList.add("hidden");
    if (onFinished) onFinished();
  };

  const speakNext = () => {
    if (aborted || idx >= chunks.length) {
      done();
      return;
    }
    const sentence = chunks[idx++];
    const utter = new SpeechSynthesisUtterance(sentence);
    const lang = $("voice-lang").value || "en-IN";
    const voice = pickBestVoice(lang);
    if (voice) {
      utter.voice = voice;
      utter.lang = voice.lang;
      $("btn-tts-toggle").title = `Speaking with: ${voice.name}`;
    } else {
      utter.lang = lang;
    }
    // Slightly calmer rate & natural pitch sounds warmer and less robotic.
    utter.rate = 0.96;
    utter.pitch = 1.0;

    state.speaking = true;
    const statusEl = $("voice-status");
    statusEl.textContent = "Genie is speaking...";
    statusEl.classList.remove("hidden");

    let chunkDone = false;
    const next = () => {
      if (chunkDone) return;
      chunkDone = true;
      if (!state.ttsEnabled && !state.liveVoiceActive) {
        done();
        return;
      }
      if (idx < chunks.length) setTimeout(speakNext, 160);
      else done();
    };
    utter.onend = next;
    utter.onerror = done;
    window.speechSynthesis.speak(utter);
  };

  try {
    // Avoid Chromium's silent-drop bug when cancel() and speak() fire on the same tick.
    if (window.speechSynthesis.speaking || window.speechSynthesis.pending) {
      window.speechSynthesis.cancel();
      setTimeout(() => {
        window.speechSynthesis.resume();
        speakNext();
      }, 60);
    } else {
      window.speechSynthesis.resume();
      speakNext();
    }
  } catch (_) {
    done();
  }
}

function startListening({ continuousLive = false } = {}) {
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  const statusEl = $("voice-status");
  if (!SpeechRec) {
    statusEl.textContent = "Voice input requires Chrome or Edge. You can type your message below.";
    statusEl.classList.remove("hidden");
    state.liveVoiceActive = false;
    updateVoiceButtons();
    return;
  }
  if (state.recognizing && state.recognition) {
    state.recognition.stop();
    return;
  }
  if (state.speaking && "speechSynthesis" in window) {
    window.speechSynthesis.cancel();
    state.speaking = false;
  }

  const rec = new SpeechRec();
  rec.lang = $("voice-lang").value || "en-IN";
  rec.interimResults = true;
  rec.maxAlternatives = 1;
  state.recognition = rec;
  let finalTranscript = "";

  rec.onstart = () => {
    state.recognizing = true;
    $("btn-mic").classList.add("recording");
    const label = rec.lang === "hi-IN" ? "Hinglish / Hindi" : "English - India";
    statusEl.textContent = continuousLive
      ? `Live Voice listening (${label})... speak naturally!`
      : `Listening (${label})... tap mic to stop.`;
    statusEl.classList.remove("hidden");
  };
  rec.onresult = (event) => {
    let interim = "";
    for (let i = event.resultIndex; i < event.results.length; i++) {
      const piece = event.results[i][0].transcript;
      if (event.results[i].isFinal) finalTranscript += piece + " ";
      else interim += piece;
    }
    $("chat-input").value = (finalTranscript + interim).trim();
  };
  rec.onerror = (event) => {
    if (event.error === "no-speech" && state.liveVoiceActive) return;
    if (event.error === "aborted") return;
    statusEl.textContent = `Voice error: ${event.error}. Check mic permission in browser.`;
    statusEl.classList.remove("hidden");
    if (event.error === "not-allowed" || event.error === "service-not-allowed") {
      state.liveVoiceActive = false;
      updateVoiceButtons();
    }
  };
  rec.onend = () => {
    state.recognizing = false;
    $("btn-mic").classList.remove("recording");
    const spoken = $("chat-input").value.trim();
    if (spoken) {
      $("chat-input").value = "";
      statusEl.textContent = `Heard: "${spoken}"`;
      sendChatMessage(spoken, {
        afterSpeak: () => {
          if (state.liveVoiceActive && !state.sending) {
            setTimeout(() => {
              if (state.liveVoiceActive && !state.recognizing && !state.speaking) {
                startListening({ continuousLive: true });
              }
            }, 350);
          }
        },
      });
    } else if (state.liveVoiceActive && !state.sending && !state.speaking) {
      // Keep listening continuously if the user paused briefly!
      setTimeout(() => {
        if (state.liveVoiceActive && !state.recognizing && !state.speaking) {
          startListening({ continuousLive: true });
        }
      }, 400);
    } else {
      statusEl.classList.add("hidden");
    }
  };
  try {
    rec.start();
  } catch (_) {
    state.recognizing = false;
    $("btn-mic").classList.remove("recording");
  }
}

function updateVoiceButtons() {
  const ttsBtn = $("btn-tts-toggle");
  ttsBtn.classList.toggle("active", state.ttsEnabled);
  ttsBtn.textContent = state.ttsEnabled ? "Voice On" : "Voice Off";

  const liveBtn = $("btn-live-voice");
  liveBtn.classList.toggle("active", state.liveVoiceActive);
  liveBtn.textContent = state.liveVoiceActive ? "End Live" : "Live Voice";
}

function stopLiveVoice() {
  state.liveVoiceActive = false;
  if (state.recognition && state.recognizing) {
    try { state.recognition.stop(); } catch (_) {}
  }
  if ("speechSynthesis" in window) window.speechSynthesis.cancel();
  state.speaking = false;
  $("btn-mic").classList.remove("recording");
  $("voice-status").classList.add("hidden");
  updateVoiceButtons();
}

/* ---------- Core Helpers ---------- */
async function apiFetch(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  let resp;
  try {
    resp = await fetch(path, { ...options, headers });
  } catch (_) {
    throw new Error("Cannot reach Twiggy Genie right now. Check that the server is running and click Retry.");
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Request failed (${resp.status})`);
  return data;
}

function renderRetryCard(container, message, onRetry) {
  container.innerHTML = `<div class="retry-card"><span>${escapeHtml(message)}</span><button type="button" class="btn btn-outline btn-sm">Retry</button></div>`;
  const btn = container.querySelector("button");
  if (btn) btn.addEventListener("click", onRetry);
}

function setAllergenChecks(containerId, values) {
  const set = new Set(values || []);
  document.querySelectorAll(`#${containerId} input[type="checkbox"]`).forEach((cb) => {
    cb.checked = set.has(cb.value);
  });
}

function getAllergenChecks(containerId) {
  return Array.from(document.querySelectorAll(`#${containerId} input[type="checkbox"]:checked`)).map((cb) => cb.value);
}

function showStatus(elId, type, msg) {
  const el = $(elId);
  if (!el) return;
  if (!msg) {
    el.classList.add("hidden");
    return;
  }
  el.className = `alert alert-${type}`;
  el.textContent = msg;
  el.classList.remove("hidden");
}

function showAuth(msg = "") {
  closeAccountDropdown();
  $("app-view").classList.add("hidden");
  $("auth-view").classList.remove("hidden");
  showStatus("auth-error", "error", msg);
}

/* ---------- Toast, Confirm Dialog, Clipboard Fallback, Theme & Sound ---------- */
function toast(type, message, timeoutMs = 3400) {
  const stack = $("toast-stack");
  if (!stack || !message) return;
  const el = document.createElement("div");
  el.className = `toast ${type || "info"}`;
  el.innerHTML = `<span>${escapeHtml(message)}</span><button class="toast-close" type="button" aria-label="Dismiss">×</button>`;
  const close = () => el.remove();
  el.querySelector(".toast-close").addEventListener("click", close);
  stack.appendChild(el);
  if (timeoutMs > 0) setTimeout(close, timeoutMs);
}

function askConfirm({ title = "Are you sure?", message = "", confirmText = "Confirm", danger = false } = {}) {
  return new Promise((resolve) => {
    const modal = $("confirm-modal");
    $("confirm-title").textContent = title;
    $("confirm-message").textContent = message;
    const okBtn = $("confirm-ok");
    const cancelBtn = $("confirm-cancel");
    okBtn.textContent = confirmText;
    okBtn.className = `btn btn-sm ${danger ? "btn-danger" : "btn-primary"}`;
    modal.classList.remove("hidden");

    const cleanup = (result) => {
      modal.classList.add("hidden");
      okBtn.removeEventListener("click", onOk);
      cancelBtn.removeEventListener("click", onCancel);
      resolve(result);
    };
    const onOk = () => cleanup(true);
    const onCancel = () => cleanup(false);
    okBtn.addEventListener("click", onOk);
    cancelBtn.addEventListener("click", onCancel);
  });
}

async function copyTextSafe(text, label = "Copied to clipboard") {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      throw new Error("Clipboard API unavailable");
    }
    toast("ok", label, 2200);
    return true;
  } catch (_) {
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      if (ok) {
        toast("ok", label, 2200);
        return true;
      }
    } catch (__) {}
    toast("warn", "Could not copy automatically — please copy manually.");
    return false;
  }
}

function applyTheme(theme) {
  state.theme = theme === "dark" ? "dark" : "light";
  if (state.theme === "dark") document.documentElement.setAttribute("data-theme", "dark");
  else document.documentElement.removeAttribute("data-theme");
  try { localStorage.setItem("twiggy_theme", state.theme); } catch (_) {}
  const lbl = $("menu-theme-label");
  if (lbl) lbl.textContent = state.theme === "dark" ? "Dark" : "Light";
  const btn = $("acc-theme-btn");
  if (btn) btn.textContent = state.theme === "dark" ? "Switch to Light" : "Switch to Dark";
}

function applyAccent(name) {
  state.accent = name === "emerald" || name === "indigo" ? name : "saffron";
  if (state.accent === "saffron") document.documentElement.removeAttribute("data-accent");
  else document.documentElement.setAttribute("data-accent", state.accent);
  try { localStorage.setItem("twiggy_accent", state.accent); } catch (_) {}
  document.querySelectorAll("[data-accent-pick]").forEach((b) =>
    b.classList.toggle("active", b.dataset.accentPick === state.accent)
  );
}

function toggleTheme() {
  applyTheme(state.theme === "dark" ? "light" : "dark");
  toast("info", `Switched to ${state.theme === "dark" ? "Dark" : "Light"} theme`, 1800);
}

function syncSoundUi() {
  const lbl = $("menu-sound-label");
  if (lbl) lbl.textContent = state.orderSound ? "On" : "Off";
  const btn = $("acc-sound-btn");
  if (btn) btn.textContent = `Sound: ${state.orderSound ? "On" : "Off"}`;
  const devLbl = $("menu-devtrace-label");
  if (devLbl) devLbl.textContent = state.devTrace ? "On" : "Off";
}

function toggleDevTrace() {
  state.devTrace = !state.devTrace;
  try { localStorage.setItem("twiggy_dev_trace", state.devTrace ? "on" : "off"); } catch (_) {}
  syncSoundUi();
  toast("info", state.devTrace ? "Technical tool trace enabled for new/reloaded messages." : "Clean consumer chat view enabled.");
  if (state.sessionId) restoreChatSession(state.sessionId);
}

const FRIENDLY_TOOL_LABELS = {
  search_restaurants: "Searched restaurants",
  get_menu: "Checked menu",
  add_to_cart: "Updated cart",
  view_cart: "Reviewed cart",
  preview_order: "Prepared order preview",
  place_order: "Order placed",
  track_order: "Checked order status",
  cancel_order: "Order cancelled",
  search_app_help: "Checked Twiggy Genie help guide",
  get_my_orders: "Checked your order history",
  get_my_transactions: "Checked your transactions",
  get_my_account_info: "Checked your account details",
};

function sanitizeTraceObject(obj) {
  if (!obj || typeof obj !== "object") return obj;
  const clone = Array.isArray(obj) ? obj.map(sanitizeTraceObject) : { ...obj };
  if (!Array.isArray(clone) && typeof clone.confirmation_id === "string" && clone.confirmation_id.length > 14) {
    clone.confirmation_id = `${clone.confirmation_id.slice(0, 8)}…${clone.confirmation_id.slice(-4)}`;
  }
  return clone;
}

function renderToolStep(traceContainer, { name, summary, is_error, args, data }) {
  if (!state.devTrace) {
    // Clean, consumer-friendly status pill (no raw JSON, no UUIDs, no snake_case tool names).
    traceContainer.classList.remove("dev-mode");
    const pill = document.createElement("span");
    pill.className = `activity-pill ${is_error ? "error" : ""}`;
    const baseLabel = FRIENDLY_TOOL_LABELS[name] || "Updated";
    if (is_error) {
      pill.textContent = `${baseLabel} · blocked`;
    } else if (name === "place_order" || name === "preview_order" || name === "add_to_cart") {
      // Keep clean price/ETA summary without technical IDs.
      const cleanSummary = String(summary || "")
        .replace(/\bOrder PLACED\s*[—-]\s*/i, "Order placed · ")
        .replace(/\bPreview ready\s*/i, "Preview ready ");
      pill.textContent = cleanSummary || baseLabel;
    } else {
      pill.textContent = baseLabel;
    }
    traceContainer.appendChild(pill);
    return;
  }

  // Developer technical tool trace (explicitly toggled ON via Account menu).
  traceContainer.classList.add("dev-mode");
  const details = document.createElement("details");
  details.className = `tool-item ${is_error ? "error" : ""}`;
  const payload = data !== undefined ? { args: sanitizeTraceObject(args || {}), result: sanitizeTraceObject(data) } : sanitizeTraceObject(args || {});
  details.innerHTML = `
    <summary><span class="tool-badge">${escapeHtml(name)}</span><span>${escapeHtml(summary || "")}</span></summary>
    <pre class="tool-detail">${escapeHtml(JSON.stringify(payload, null, 2))}</pre>`;
  traceContainer.appendChild(details);
}

function toggleOrderSound() {
  state.orderSound = !state.orderSound;
  try { localStorage.setItem("twiggy_order_sound", state.orderSound ? "on" : "off"); } catch (_) {}
  syncSoundUi();
  toast("info", `Order alert sound ${state.orderSound ? "enabled" : "muted"}`, 1800);
}

function playOrderChime() {
  if (!state.orderSound) return;
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(587.33, ctx.currentTime);
    osc.frequency.exponentialRampToValueAtTime(880, ctx.currentTime + 0.14);
    gain.gain.setValueAtTime(0.06, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.36);
  } catch (_) {}
}

function skeletonCards(count = 4) {
  return Array.from({ length: count }, () => `<div class="skeleton skeleton-card"></div>`).join("");
}

function skeletonRows(count = 3) {
  return Array.from({ length: count }, () => `<div class="skeleton skeleton-row"></div>`).join("");
}

function closeAccountDropdown() {
  const dd = $("account-dropdown");
  const btn = $("btn-account-menu");
  if (dd) dd.classList.add("hidden");
  if (btn) btn.setAttribute("aria-expanded", "false");
}

function renderAvatarEl(el, email, avatarUrl) {
  if (!el) return;
  const initial = ((email || "U").trim()[0] || "U").toUpperCase();
  if (avatarUrl && avatarUrl.startsWith("data:image/")) {
    el.innerHTML = `<img src="${escapeHtml(avatarUrl)}" alt="Profile photo" />`;
  } else {
    el.textContent = initial;
  }
}

function syncAccountMenu() {
  if (!state.user) return;
  const email = state.user.email || "user@twiggy.local";
  const avatarUrl = state.user.profile?.avatar_url || "";
  renderAvatarEl($("nav-avatar"), email, avatarUrl);
  renderAvatarEl($("menu-avatar"), email, avatarUrl);
  renderAvatarEl($("dp-preview"), email, avatarUrl);
  renderAvatarEl($("prof-rail-avatar"), email, avatarUrl);
  if ($("menu-user-email")) $("menu-user-email").textContent = email;
  if ($("menu-user-sub")) $("menu-user-sub").textContent = `${state.user.profile.city} · ${state.user.profile.diet}`;
  if ($("prof-rail-email")) $("prof-rail-email").textContent = email;
  if ($("prof-rail-sub")) $("prof-rail-sub").textContent = `${state.user.profile.city} · ${state.user.profile.diet}`;
  applyTheme(state.theme);
  applyAccent(state.accent);
  syncSoundUi();
}

function compressAvatarToDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Could not read image file."));
    reader.onload = () => {
      const img = new Image();
      img.onerror = () => reject(new Error("Invalid image file."));
      img.onload = () => {
        const size = 160;
        const canvas = document.createElement("canvas");
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext("2d");
        const side = Math.min(img.width, img.height);
        const sx = (img.width - side) / 2;
        const sy = (img.height - side) / 2;
        ctx.drawImage(img, sx, sy, side, side, 0, 0, size, size);
        resolve(canvas.toDataURL("image/jpeg", 0.82));
      };
      img.src = reader.result;
    };
    reader.readAsDataURL(file);
  });
}

function openProfileModal(tab = "overview", subTab = null) {
  if (!state.user) return;
  closeAccountDropdown();
  const p = state.user.profile;
  $("prof-label").value = p.address_label || "Home";
  $("prof-city").value = p.city;
  $("prof-diet").value = p.diet;
  $("prof-house").value = p.house_flat || "";
  $("prof-street").value = p.street || "";
  $("prof-area").value = p.area || "";
  $("prof-landmark").value = p.landmark || "";
  $("prof-pincode").value = p.pincode || "";
  $("prof-address").value = p.address || "";
  $("prof-phone").value = p.phone || "";
  $("prof-lat").value = p.lat ?? "";
  $("prof-lng").value = p.lng ?? "";
  $("prof-budget").value = p.default_budget ?? "";
  setAllergenChecks("prof-allergens", p.allergens);
  $("mcp-endpoint-url").textContent = `${window.location.origin}/mcp`;
  $("mcp-token-display").value = state.token;
  $("mcp-token-display").type = "password";
  $("btn-toggle-token").textContent = "Show";
  showStatus("profile-status", "ok", "");
  showStatus("prof-loc-status", "ok", "");

  // Toggle eval account limitations honestly on Account tab
  const isEval = Boolean(state.user.is_eval);
  $("pw-eval-note").classList.toggle("hidden", !isEval);
  $("del-eval-note").classList.toggle("hidden", !isEval);
  $("btn-change-pw").disabled = isEval;
  $("btn-delete-account").disabled = isEval;
  showStatus("pw-status", "ok", "");
  showStatus("del-status", "ok", "");

  $("profile-modal").classList.remove("hidden");
  openProfileTab(tab, subTab);
}

function renderProfileChips() {
  if (!state.user) return;
  const p = state.user.profile;
  const dietClass = p.diet === "veg" || p.diet === "jain" ? "diet-veg" : "";
  const chips = [
    `<span class="chip">${escapeHtml(p.address_label || "Home")} · ${escapeHtml(p.city)}</span>`,
    `<span class="chip ${dietClass}">${escapeHtml(p.diet)}</span>`,
  ];
  if (p.default_budget != null) chips.push(`<span class="chip">Budget ₹${escapeHtml(p.default_budget)}</span>`);
  for (const a of p.allergens || []) chips.push(`<span class="chip allergen">No ${escapeHtml(a)}</span>`);
  $("profile-chips").innerHTML = chips.join("");
}

/* ---------- Proactive "Last time you ordered X — Reorder?" Banner ---------- */
async function loadReorderBanner() {
  const banner = $("reorder-banner");
  if (!banner) return;
  try {
    const { suggestion } = await apiFetch("/api/suggestions/reorder");
    if (!suggestion) {
      banner.classList.add("hidden");
      return;
    }
    const label = suggestion.source === "last_order" ? "Last time you ordered" : "From your saved likes";
    banner.innerHTML = `
      <span>Hey! ${label} <strong>${escapeHtml(suggestion.dish_name)}</strong> from <strong>${escapeHtml(suggestion.restaurant_name)}</strong> (₹${escapeHtml(suggestion.price)}). Want to reorder?</span>
      <div style="display:flex;gap:6px;">
        <button id="btn-do-reorder" class="btn btn-primary" type="button">Reorder</button>
        <button id="btn-dismiss-reorder" class="link-btn" type="button">Dismiss</button>
      </div>`;
    banner.classList.remove("hidden");
    $("btn-do-reorder").addEventListener("click", () => {
      banner.classList.add("hidden");
      sendChatMessage(`Reorder ${suggestion.dish_name} from ${suggestion.restaurant_name} and show me the preview`);
    });
    $("btn-dismiss-reorder").addEventListener("click", () => banner.classList.add("hidden"));
  } catch (_) {
    banner.classList.add("hidden");
  }
}

/* ---------- Favorites ---------- */
async function syncFavorites() {
  try {
    const data = await apiFetch("/api/favorites");
    state.favoriteIds = new Set((data.favorites || []).map((f) => f.dish_id));
  } catch (_) {}
}

async function toggleFavorite(dishId, btnEl) {
  const isFav = state.favoriteIds.has(dishId);
  try {
    if (isFav) {
      await apiFetch(`/api/favorites/${encodeURIComponent(dishId)}`, { method: "DELETE" });
      state.favoriteIds.delete(dishId);
    } else {
      await apiFetch("/api/favorites", { method: "POST", body: JSON.stringify({ dish_id: dishId }) });
      state.favoriteIds.add(dishId);
    }
    if (btnEl) btnEl.textContent = state.favoriteIds.has(dishId) ? "❤️" : "🤍";
  } catch (err) {
    toast("error", err.message || "Could not update favorite.");
  }
}

/* ---------- Auto-detect location & non-scroll-trapping map ---------- */
async function fillAddressFromCoords(lat, lng, prefix, statusElId, withPickerMap = false) {
  showStatus(statusElId, "ok", `Detected GPS (${lat.toFixed(5)}, ${lng.toFixed(5)}) — resolving address & checking nearby restaurants...`);
  try {
    const [geo, nearby] = await Promise.all([
      apiFetch(`/api/location/reverse?lat=${encodeURIComponent(lat)}&lng=${encodeURIComponent(lng)}`),
      apiFetch(`/api/location/nearby-check?lat=${encodeURIComponent(lat)}&lng=${encodeURIComponent(lng)}`),
    ]);

    $(`${prefix}-lat`).value = geo.lat;
    $(`${prefix}-lng`).value = geo.lng;
    if (geo.house_flat) $(`${prefix}-house`).value = geo.house_flat;
    if (geo.street) $(`${prefix}-street`).value = geo.street;
    if (geo.area) $(`${prefix}-area`).value = geo.area;
    if (geo.pincode) $(`${prefix}-pincode`).value = geo.pincode;
    if ($(`${prefix}-address`)) $(`${prefix}-address`).value = geo.address;
    if (geo.city) $(`${prefix}-city`).value = geo.city;

    if (withPickerMap) renderPickerMap(geo.lat, geo.lng);

    if (nearby.is_deliverable_area) {
      showStatus(
        statusElId,
        "ok",
        `Exact location detected: ${geo.address}. ${nearby.deliverable_open_restaurants} open restaurant(s) within ${nearby.max_delivery_km} km — deliverable! Scroll down to edit any field.`
      );
    } else {
      const nearest = nearby.nearest_restaurant;
      const extra = nearest ? ` Nearest is ${nearest.name} (${nearest.city}, ${nearest.distance_km} km away).` : "";
      showStatus(
        statusElId,
        "warn",
        `Location detected (${geo.address}), but 0 open restaurants are within ${nearby.max_delivery_km} km.${extra} Edit city/pin to order.`
      );
    }
  } catch (err) {
    showStatus(statusElId, "error", `Could not resolve address: ${err.message}. You can enter it manually.`);
  }
}

function detectBrowserLocation(prefix, statusElId, withPickerMap = false) {
  if (!navigator.geolocation) {
    showStatus(statusElId, "warn", "Your browser does not support GPS auto-detect. Enter your address manually below.");
    return;
  }
  showStatus(statusElId, "ok", "Requesting GPS permission...");
  navigator.geolocation.getCurrentPosition(
    (pos) => fillAddressFromCoords(pos.coords.latitude, pos.coords.longitude, prefix, statusElId, withPickerMap),
    () => showStatus(statusElId, "warn", "Location permission denied or unavailable. Enter your address or pin manually below."),
    { enableHighAccuracy: true, timeout: 10000 }
  );
}

function renderPickerMap(lat, lng) {
  const box = $("picker-map");
  const hint = $("picker-map-hint");
  if (!window.L) return;
  box.classList.remove("hidden");
  hint.classList.remove("hidden");

  if (!state.pickerMap) {
    // scrollWheelZoom: false lets users scroll the modal up & down smoothly without getting trapped!
    state.pickerMap = L.map(box, { scrollWheelZoom: false }).setView([lat, lng], 14);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "© OpenStreetMap" }).addTo(state.pickerMap);
    state.pickerMarker = L.marker([lat, lng], { draggable: true }).addTo(state.pickerMap);
    const onMove = (ll) => fillAddressFromCoords(ll.lat, ll.lng, "prof", "prof-loc-status", false);
    state.pickerMarker.on("dragend", () => onMove(state.pickerMarker.getLatLng()));
    state.pickerMap.on("click", (e) => {
      state.pickerMarker.setLatLng(e.latlng);
      onMove(e.latlng);
    });
  } else {
    state.pickerMap.setView([lat, lng], 14);
    state.pickerMarker.setLatLng([lat, lng]);
  }
  setTimeout(() => state.pickerMap && state.pickerMap.invalidateSize(), 180);
}

/* ---------- Cart ---------- */
function renderCart(cart) {
  const body = $("cart-body");
  const clearBtn = $("btn-clear-cart");
  const badge = $("cart-count-badge");
  state.lastCart = cart;
  const count = cart && Array.isArray(cart.items) ? (cart.item_count || cart.items.reduce((s, i) => s + (i.quantity || 0), 0)) : 0;
  if (badge) {
    badge.textContent = String(count);
    badge.classList.toggle("hidden", count === 0);
  }
  if (!cart || !cart.items || cart.items.length === 0) {
    clearBtn.classList.add("hidden");
    body.innerHTML = `
      <div class="empty-state">
        <div class="empty-state-icon">
          <svg class="icon-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z"/><path d="M3 6h18"/><path d="M16 10a4 4 0 0 1-8 0"/></svg>
        </div>
        <p>Your cart is empty. Ask Genie to search menus and add a safe dish.</p>
      </div>`;
    return;
  }
  clearBtn.classList.remove("hidden");
  const warnings = [];
  if (cart.exceeds_default_budget && cart.budget_warning) {
    warnings.push(`<div class="alert alert-warn">${escapeHtml(cart.budget_warning)}</div>`);
  }
  if ((cart.total_paise || 0) > 200000) {
    warnings.push(`<div class="alert alert-warn">Over ₹2,000 — Genie will ask you to confirm twice before ordering.</div>`);
  }

  const rows = cart.items
    .map(
      (item) => `
      <div class="cart-item">
        <img class="dish-thumb sm" src="${escapeHtml(item.image_url || "/static/images/dishes/default_meal.jpg")}" alt="${escapeHtml(item.name)}" loading="lazy" />
        <div class="cart-item-info" style="flex:1;">
          <div class="cart-item-name">
            <button class="heart-btn" data-fav="${escapeHtml(item.dish_id)}" title="Save to likes" type="button">${state.favoriteIds.has(item.dish_id) ? "❤️" : "🤍"}</button>
            ${escapeHtml(item.name)}
          </div>
          <div class="cart-item-meta">₹${escapeHtml(item.unit_price)} × ${escapeHtml(item.quantity)} = ₹${escapeHtml(item.line_total)} · ${escapeHtml(item.serves_label || "Serves 1")}</div>
        </div>
        <div class="qty-ctrl">
          <button class="qty-btn" data-dish="${escapeHtml(item.dish_id)}" data-qty="${item.quantity - 1}" type="button">−</button>
          <span>${escapeHtml(item.quantity)}</span>
          <button class="qty-btn" data-dish="${escapeHtml(item.dish_id)}" data-qty="${item.quantity + 1}" type="button">+</button>
        </div>
      </div>`
    )
    .join("");

  body.innerHTML = `
    ${warnings.join("")}
    <div class="cart-rest">
      <span>${escapeHtml(cart.restaurant?.name || "")}</span>
      <span class="eta-badge">${escapeHtml(cart.eta_minutes)} min</span>
    </div>
    ${rows}
    <div class="cart-totals">
      <div class="row"><span>Subtotal</span><span>₹${escapeHtml(cart.subtotal)}</span></div>
      <div class="row"><span>Delivery (${escapeHtml(cart.distance_km)} km)</span><span>₹${escapeHtml(cart.delivery_fee)}</span></div>
      <div class="row grand"><span>Est. Total</span><span>₹${escapeHtml(cart.total)}</span></div>
    </div>
    <button id="btn-proceed-checkout" class="btn btn-primary btn-full" type="button" style="margin-top:12px;">
      Proceed to Checkout →
    </button>
    <p class="muted small" style="margin:6px 0 0;text-align:center;">GST (5%) &amp; payment options shown at checkout</p>
  `;

  $("btn-proceed-checkout")?.addEventListener("click", () => {
    if (window.TwiggyCheckout) window.TwiggyCheckout.openCheckout(1);
  });

  body.querySelectorAll(".heart-btn").forEach((btn) => {
    btn.addEventListener("click", () => toggleFavorite(btn.dataset.fav, btn));
  });
  body.querySelectorAll(".qty-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const updated = await apiFetch(`/api/cart/items/${encodeURIComponent(btn.dataset.dish)}`, {
          method: "PATCH",
          body: JSON.stringify({ quantity: Number(btn.dataset.qty) }),
        });
        renderCart(updated);
      } catch (err) {
        toast("error", err.message || "Could not update cart item.");
      }
    });
  });
}

/* ---------- Live Order Tracker + G3 Status Pushed into Chat ---------- */
function pushOrderStatusToChat(order) {
  const key = `${order.order_id}:${order.status}`;
  if (state.announcedStatuses.has(key)) return;
  state.announcedStatuses.add(key);

  const label = order.status.replaceAll("_", " ").toLowerCase();
  let msg = `Your order from ${order.restaurant_name} is now ${label}.`;
  if (order.delivery_partner) {
    if (order.status === "ACCEPTED") msg = `${order.restaurant_name} accepted your order. ${order.delivery_partner.name} is assigned for delivery.`;
    else if (order.status === "OUT_FOR_DELIVERY") msg = `${order.delivery_partner.name} picked up your order and is ${order.delivery_partner.remaining_km} kilometers away.`;
    else if (order.status === "DELIVERED") msg = `Your order from ${order.restaurant_name} has been delivered. Enjoy your meal!`;
  }
  const bubble = document.createElement("div");
  bubble.className = "order-update-bubble";
  bubble.textContent = msg;
  $("chat-messages").appendChild(bubble);
  $("chat-messages").scrollTop = $("chat-messages").scrollHeight;
}

function updateTrackerMap(order) {
  const el = $("order-live-map");
  if (!el || !window.L || order.restaurant_lat == null || order.restaurant_lng == null) return;
  const rPos = [order.restaurant_lat, order.restaurant_lng];
  const dPos = order.delivery_lat != null && order.delivery_lng != null ? [order.delivery_lat, order.delivery_lng] : rPos;
  const pPos = order.delivery_partner ? [order.delivery_partner.lat, order.delivery_partner.lng] : null;

  if (!state.trackerMap || state.trackerMap._container !== el) {
    if (state.trackerMap) state.trackerMap.remove();
    state.trackerMap = L.map(el, { zoomControl: true, scrollWheelZoom: false, attributionControl: false }).setView(rPos, 13);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18 }).addTo(state.trackerMap);
    state.trackerMarkers = {};
    state.trackerLine = null;
  }

  if (!state.trackerMarkers.rest) {
    state.trackerMarkers.rest = L.circleMarker(rPos, { radius: 8, color: "#ff5a1f", fillColor: "#ff5a1f", fillOpacity: 1 })
      .bindPopup(`<b>${escapeHtml(order.restaurant_name)}</b><br/>${escapeHtml(order.restaurant_address || "")}`)
      .addTo(state.trackerMap);
  } else state.trackerMarkers.rest.setLatLng(rPos);

  if (!state.trackerMarkers.dest) {
    state.trackerMarkers.dest = L.circleMarker(dPos, { radius: 8, color: "#171717", fillColor: "#171717", fillOpacity: 1 })
      .bindPopup(`<b>Delivery Address</b><br/>${escapeHtml(order.delivery_address || "")}`)
      .addTo(state.trackerMap);
  } else state.trackerMarkers.dest.setLatLng(dPos);

  if (state.trackerLine) state.trackerMap.removeLayer(state.trackerLine);
  state.trackerLine = L.polyline([rPos, dPos], { color: "#ff5a1f", weight: 3, dashArray: "6 6" }).addTo(state.trackerMap);

  if (pPos) {
    if (!state.trackerMarkers.rider) {
      state.trackerMarkers.rider = L.circleMarker(pPos, { radius: 9, color: "#ffffff", weight: 2, fillColor: "#0f9d58", fillOpacity: 1 })
        .bindPopup(`<b>${escapeHtml(order.delivery_partner.name)}</b><br/>${escapeHtml(order.delivery_partner.vehicle)}`)
        .addTo(state.trackerMap);
    } else state.trackerMarkers.rider.setLatLng(pPos);
  }

  state.trackerMap.fitBounds(pPos ? [rPos, dPos, pPos] : [rPos, dPos], { padding: [24, 24], maxZoom: 15 });
}

function buildReviewSectionHtml(order) {
  if (order.status !== "DELIVERED") return "";
  if (order.review) {
    const stars = "★".repeat(order.review.rating) + "☆".repeat(5 - order.review.rating);
    return `<div class="review-card">
      <strong>Your rating: ${escapeHtml(stars)} (${escapeHtml(order.review.rating)}/5)</strong>
      ${order.review.tags?.length ? `<div class="muted small">${escapeHtml(order.review.tags.join(" · "))}</div>` : ""}
      ${order.review.improvements ? `<div class="small">"${escapeHtml(order.review.improvements)}"</div>` : ""}
      <span class="muted small">Saved to Genie memory for your future orders!</span>
    </div>`;
  }
  const stars = [1, 2, 3, 4, 5].map((n) => `<button type="button" class="star-btn" data-star="${n}">★</button>`).join("");
  const tags = REVIEW_TAGS.map((t) => `<button type="button" class="tag-pill" data-tag="${escapeHtml(t)}">${escapeHtml(t)}</button>`).join("");
  const likeDishes = (order.items || [])
    .map((it) => `<label class="small"><input type="checkbox" class="rv-like" value="${escapeHtml(it.dish_id)}" /> ❤️ ${escapeHtml(it.name)}</label>`)
    .join("");

  return `<form id="review-form" class="review-card">
    <strong>Rate your order &amp; suggest improvements</strong>
    <div class="star-row" id="rv-stars">${stars}</div>
    <div class="tag-grid" id="rv-tags">${tags}</div>
    ${likeDishes ? `<div class="checkbox-grid">${likeDishes}</div>` : ""}
    <textarea id="rv-improvements" class="review-textarea" rows="2" placeholder="What should we improve next time?"></textarea>
    <div id="rv-status" class="alert hidden"></div>
    <button type="submit" class="btn btn-primary btn-full">Submit rating &amp; save likes</button>
  </form>`;
}

function bindReviewForm(order) {
  const form = $("review-form");
  if (!form) return;
  let chosenRating = 5;
  const starBtns = form.querySelectorAll(".star-btn");
  const paintStars = (val) => {
    chosenRating = val;
    starBtns.forEach((b) => b.classList.toggle("lit", Number(b.dataset.star) <= val));
  };
  paintStars(5);
  starBtns.forEach((b) => b.addEventListener("click", () => paintStars(Number(b.dataset.star))));

  const selectedTags = new Set();
  form.querySelectorAll(".tag-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      const t = pill.dataset.tag;
      if (selectedTags.has(t)) selectedTags.delete(t);
      else selectedTags.add(t);
      pill.classList.toggle("selected", selectedTags.has(t));
    });
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const liked = Array.from(form.querySelectorAll(".rv-like:checked")).map((cb) => cb.value);
    try {
      const saved = await apiFetch(`/api/orders/${encodeURIComponent(order.order_id)}/review`, {
        method: "POST",
        body: JSON.stringify({
          rating: chosenRating,
          tags: Array.from(selectedTags),
          liked_dish_ids: liked,
          improvements: $("rv-improvements").value.trim(),
        }),
      });
      await syncFavorites();
      order.review = saved;
      renderOrder(order);
      appendSystemAssistantNote(`Thanks for rating **${order.restaurant_name}** ${chosenRating}/5! I saved your feedback and liked dishes for next time.`);
    } catch (err) {
      showStatus("rv-status", "error", err.message);
    }
  });
}

function appendSystemAssistantNote(text) {
  const group = document.createElement("div");
  group.className = "msg-group assistant";
  group.innerHTML = `<div class="bubble assistant">${formatSimpleMarkdown(text)}</div>`;
  $("chat-messages").appendChild(group);
  $("chat-messages").scrollTop = $("chat-messages").scrollHeight;
  speakText(text);
}

function renderOrder(order, { announceInChat = false } = {}) {
  const body = $("order-body");
  const liveDot = $("order-live-dot");
  if (!order) {
    liveDot.classList.add("hidden");
    body.innerHTML = `
      <div class="empty-state">
        <div class="empty-state-icon">
          <svg class="icon-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
        </div>
        <p>No active order yet. Live status updates, demo rider details, and route map appear here once placed.</p>
      </div>`;
    return;
  }

  if (announceInChat && state.lastOrderStatus !== order.status) {
    pushOrderStatusToChat(order);
    if (state.lastOrderStatus && state.lastOrderStatus !== order.status) playOrderChime();
  }
  if (
    order.status === "DELIVERED" &&
    !order.review &&
    state.lastOrderStatus &&
    state.lastOrderStatus !== "DELIVERED" &&
    !state.promptedReviewFor.has(order.order_id)
  ) {
    state.promptedReviewFor.add(order.order_id);
    appendSystemAssistantNote(
      `Your order from **${order.restaurant_name}** is **delivered**! Please rate it in the Order Tracker, heart any dish you liked, and tell us what to improve.`
    );
  }
  state.lastOrderStatus = order.status;

  const isTerminal = order.status === "DELIVERED" || order.status === "CANCELLED";
  liveDot.classList.toggle("hidden", isTerminal);
  const currentIdx = LIFECYCLE.indexOf(order.status);

  const stepsHtml =
    order.status === "CANCELLED"
      ? `<div class="alert alert-error">Order cancelled</div>`
      : `<div class="stepper">${LIFECYCLE.map((step, i) => {
          const cls = i < currentIdx ? "done" : i === currentIdx ? "active" : "";
          return `<div class="step-row ${cls}"><span class="step-dot"></span><span>${escapeHtml(step.replaceAll("_", " "))}</span></div>`;
        }).join("")}</div>`;

  const partner = order.delivery_partner;
  const partnerHtml = partner
    ? `<div class="info-card">
         <span class="label">Delivery Partner <span class="demo-tag">(simulated)</span></span>
         <span class="title">${escapeHtml(partner.name)} · Rating ${escapeHtml(partner.rating)}</span>
         <span>${escapeHtml(partner.vehicle)} · ${escapeHtml(partner.phone)}</span>
         <span>${escapeHtml(partner.status_note)} (${escapeHtml(partner.remaining_km)} km left)</span>
         <span class="muted small">GPS: ${escapeHtml(partner.lat)}, ${escapeHtml(partner.lng)}</span>
       </div>`
    : order.status === "PLACED"
    ? `<div class="info-card"><span class="label">Delivery Partner</span><span class="muted">Assigning a nearby partner...</span></div>`
    : "";

  const actions = [];
  if (!isTerminal) actions.push(`<button id="btn-advance-order" class="btn btn-outline btn-sm" type="button">Simulate next step</button>`);
  if (order.can_cancel) actions.push(`<button id="btn-cancel-order" class="btn btn-outline btn-sm" type="button">Cancel order</button>`);

  const sameOrderMap = state.activeOrderId === order.order_id && $("order-live-map");
  if (!sameOrderMap) state.trackerMap = null;

  body.innerHTML = `
    <div class="cart-rest">
      <span>${escapeHtml(order.restaurant_name)}</span>
      <span class="eta-badge">₹${escapeHtml(order.total)}</span>
    </div>
    <div class="muted small">Order <code>${escapeHtml(order.order_id.slice(0, 8))}</code> · ETA ${escapeHtml(order.eta_minutes)} min</div>
    ${stepsHtml}
    ${buildReviewSectionHtml(order)}
    <div id="order-live-map" class="tracker-map"></div>
    <div class="info-card">
      <span class="label">Prepared at <span class="demo-tag">(demo contact)</span></span>
      <span class="title">${escapeHtml(order.restaurant_name)}</span>
      <span>${escapeHtml(order.restaurant_address || "")}</span>
      <span>${escapeHtml(order.restaurant_phone || "")}</span>
    </div>
    ${partnerHtml}
    <div class="info-card">
      <span class="label">Delivering to</span>
      <span class="title">${escapeHtml(order.delivery_address)}</span>
      ${(order.customer_phone || state.user?.profile?.phone) ? `<span class="small">Contact for rider: ${escapeHtml(order.customer_phone || state.user.profile.phone)}</span>` : ""}
    </div>
    <div class="order-actions">${actions.join("")}</div>
  `;

  updateTrackerMap(order);
  bindReviewForm(order);

  const advBtn = $("btn-advance-order");
  if (advBtn) {
    advBtn.addEventListener("click", async () => {
      try {
        advBtn.disabled = true;
        const next = await apiFetch(`/api/orders/${encodeURIComponent(order.order_id)}/advance`, { method: "POST" });
        renderOrder(next, { announceInChat: true });
      } catch (err) {
        toast("error", err.message);
      } finally {
        advBtn.disabled = false;
      }
    });
  }
  const cancBtn = $("btn-cancel-order");
  if (cancBtn) {
    cancBtn.addEventListener("click", async () => {
      const ok = await askConfirm({
        title: "Cancel this order?",
        message: `Cancel your order from ${order.restaurant_name}?`,
        confirmText: "Cancel Order",
        danger: true,
      });
      if (!ok) return;
      try {
        cancBtn.disabled = true;
        const next = await apiFetch(`/api/orders/${encodeURIComponent(order.order_id)}/cancel`, { method: "POST" });
        renderOrder(next, { announceInChat: true });
        toast("info", "Order cancelled.");
      } catch (err) {
        toast("error", err.message);
      } finally {
        cancBtn.disabled = false;
      }
    });
  }
}

async function startOrderStream(orderId) {
  if (state.orderStreamAbort) {
    state.orderStreamAbort.abort();
    state.orderStreamAbort = null;
  }
  state.activeOrderId = orderId;
  const controller = new AbortController();
  state.orderStreamAbort = controller;

  try {
    const resp = await fetch(`/api/orders/${encodeURIComponent(orderId)}/stream`, {
      headers: { Authorization: `Bearer ${state.token}` },
      signal: controller.signal,
    });
    if (!resp.ok || !resp.body) return;
    await readSseStream(resp, (event) => {
      if (event.type === "order") renderOrder(event.order, { announceInChat: true });
    });
  } catch (err) {
    if (err.name !== "AbortError") console.warn("Order stream stopped:", err);
  }
}

async function readSseStream(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const frames = buffer.split("\n\n");
    buffer = frames.pop() || "";
    for (const frame of frames) {
      for (const line of frame.split("\n")) {
        if (line.startsWith("data:")) {
          try { onEvent(JSON.parse(line.slice(5).trim())); } catch (_) {}
        }
      }
    }
  }
}

/* ---------- Group Orders (Host Modal + Saved Group Pre-Load + Search + Cancel) ---------- */
function renderGroupRestaurantOptions(query = "") {
  const sel = $("gc-restaurant");
  const btn = $("btn-create-group");
  const q = query.trim().toLowerCase();
  const filtered = state.restaurantsCache.filter((r) =>
    !q || r.name.toLowerCase().includes(q) || (r.cuisine || "").toLowerCase().includes(q)
  );
  if (!filtered.length) {
    sel.innerHTML = `<option value="">No matching deliverable restaurants</option>`;
    sel.disabled = true;
    if (btn) btn.disabled = true;
    return;
  }
  sel.innerHTML = filtered
    .map((r) => `<option value="${escapeHtml(r.id)}">${escapeHtml(r.name)} (${escapeHtml(r.cuisine)}, ${escapeHtml(r.distance_km)} km)</option>`)
    .join("");
  sel.disabled = false;
  if (btn) btn.disabled = false;
}

async function loadGroupModal(preselectSavedGroupId = "") {
  showStatus("gc-status", "ok", "");
  $("gc-restaurant").disabled = true;
  if ($("btn-create-group")) $("btn-create-group").disabled = true;
  $("gc-restaurant").innerHTML = `<option value="">Loading nearby restaurants...</option>`;
  $("group-list").innerHTML = skeletonRows(2);
  try {
    const [restData, grpData, savedData] = await Promise.all([
      apiFetch("/api/restaurants?open_only=true&limit=50"),
      apiFetch("/api/group-orders"),
      apiFetch("/api/saved-groups"),
    ]);
    state.restaurantsCache = (restData.restaurants || []).filter((r) => r.is_deliverable !== false);
    renderGroupRestaurantOptions($("gc-rest-search")?.value || "");
    state.savedGroupsCache = savedData.groups || [];
    const sgSel = $("gc-saved-group");
    if (sgSel) {
      sgSel.innerHTML =
        `<option value="">None — friends join via share link</option>` +
        state.savedGroupsCache
          .map((g) => `<option value="${escapeHtml(g.id)}">${escapeHtml(g.name)} (${g.members.length} member${g.members.length === 1 ? "" : "s"})</option>`)
          .join("");
      if (preselectSavedGroupId) {
        sgSel.value = preselectSavedGroupId;
        applySavedGroupPreset(preselectSavedGroupId);
      }
    }
    renderHostGroups(grpData.groups || []);
  } catch (err) {
    showStatus("gc-status", "error", err.message);
    $("group-list").innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
  }
}

function applySavedGroupPreset(groupId) {
  const grp = state.savedGroupsCache.find((g) => g.id === groupId);
  if (!grp) return;
  $("gc-title").value = grp.name;
  $("gc-pay-mode").value = grp.default_payment_mode || "INDIVIDUAL_PAYS";
  $("gc-member-budget").value = grp.default_member_budget ?? "";
  $("gc-party-budget").value = grp.default_party_budget ?? "";
  $("gc-max-items").value = grp.default_max_items ?? "";
}

/* ---------- Unified 6-Tab Profile Hub ---------- */
async function loadOrdersSubTab() {
  const el = $("prof-order-history");
  el.innerHTML = skeletonRows(3);
  try {
    const data = await apiFetch("/api/profile/order-history");
    if (!data.orders.length) {
      el.innerHTML = `<p class="muted">No orders yet. Ask Genie to place your first meal!</p>`;
      return;
    }
    el.innerHTML = data.orders
      .map((o) => {
        const itemLine = (o.items || []).map((i) => `${i.quantity}× ${escapeHtml(i.name)}`).join(", ");
        const grpBadge = o.is_group_order
          ? `<span class="group-badge-pill">Group: ${escapeHtml(o.group_title || o.group_share_code)}</span>`
          : "";
        const likedCls = o.restaurant_sentiment === "like" ? "liked" : "";
        const dislikedCls = o.restaurant_sentiment === "dislike" ? "disliked" : "";
        return `<div class="history-row" style="flex-direction:column;align-items:stretch;">
          <div class="row-between">
            <div class="history-title">${escapeHtml(o.restaurant_name)} · ₹${escapeHtml(o.total)} ${grpBadge}</div>
            <span class="status-pill ${o.status === "CANCELLED" ? "err" : ""}">${escapeHtml(o.status)}</span>
          </div>
          <div class="history-meta">${escapeHtml(o.cuisine)} · ${escapeHtml(o.item_count)} item(s) · ${escapeHtml(new Date(o.created_at).toLocaleString())}${o.review_rating ? ` · Rated ${o.review_rating}/5` : ""}</div>
          <div class="small">${itemLine}</div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px;">
            <button class="btn btn-outline btn-sm" data-reorder-ord="${escapeHtml(o.items?.[0]?.name || "")} from ${escapeHtml(o.restaurant_name)}" type="button">Reorder</button>
            <button class="pill-btn ${likedCls}" data-sent-rest="${escapeHtml(o.restaurant_id)}" data-sent="like" type="button">Like restaurant</button>
            <button class="pill-btn ${dislikedCls}" data-sent-rest="${escapeHtml(o.restaurant_id)}" data-sent="dislike" type="button">Dislike restaurant</button>
          </div>
        </div>`;
      })
      .join("");

    el.querySelectorAll("[data-reorder-ord]").forEach((btn) =>
      btn.addEventListener("click", () => {
        $("profile-modal").classList.add("hidden");
        sendChatMessage(`Reorder ${btn.dataset.reorderOrd} and show me the preview`);
      })
    );
    el.querySelectorAll("[data-sent-rest]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const rid = btn.dataset.sentRest;
        const sent = btn.dataset.sent;
        const alreadyActive = btn.classList.contains(sent === "like" ? "liked" : "disliked");
        try {
          if (alreadyActive) {
            await apiFetch(`/api/preferences/restaurants/${encodeURIComponent(rid)}`, { method: "DELETE" });
            toast("info", "Restaurant preference removed.", 2000);
          } else {
            await apiFetch("/api/preferences/restaurants", {
              method: "POST",
              body: JSON.stringify({ restaurant_id: rid, sentiment: sent }),
            });
            toast("ok", sent === "like" ? "Restaurant marked as liked." : "Genie will avoid this restaurant.", 2400);
          }
          loadOrdersSubTab();
        } catch (err) {
          toast("error", err.message);
        }
      })
    );
  } catch (err) {
    el.innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
  }
}

async function loadChatsSubTab() {
  const el = $("prof-chat-history");
  el.innerHTML = skeletonRows(3);
  try {
    const data = await apiFetch("/api/chat/sessions");
    if (!data.sessions.length) {
      el.innerHTML = `<p class="muted">No saved chats yet. Start chatting with Genie!</p>`;
      return;
    }
    el.innerHTML = data.sessions
      .map(
        (s) => `<div class="history-row">
          <div class="history-main" data-load-sid="${escapeHtml(s.session_id)}">
            <div class="history-title">${escapeHtml(s.title)}</div>
            <div class="history-meta">${escapeHtml(s.message_count)} messages · ${escapeHtml(new Date(s.updated_at).toLocaleString())}</div>
          </div>
          <button class="link-btn" data-del-sid="${escapeHtml(s.session_id)}" type="button">Delete</button>
        </div>`
      )
      .join("");
    el.querySelectorAll("[data-load-sid]").forEach((row) =>
      row.addEventListener("click", async () => {
        const ok = await restoreChatSession(row.dataset.loadSid);
        if (ok) {
          $("profile-modal").classList.add("hidden");
          toast("info", "Chat restored.", 1800);
        } else {
          toast("error", "Could not load chat session.");
        }
      })
    );
    el.querySelectorAll("[data-del-sid]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const ok = await askConfirm({ title: "Delete chat?", message: "Remove this conversation permanently?", confirmText: "Delete", danger: true });
        if (!ok) return;
        try {
          await apiFetch(`/api/chat/sessions/${encodeURIComponent(btn.dataset.delSid)}`, { method: "DELETE" });
          if (state.sessionId === btn.dataset.delSid) {
            state.sessionId = "";
            localStorage.removeItem("twiggy_session");
            renderSavedWelcomeCard();
          }
          toast("info", "Chat deleted.", 1800);
          loadChatsSubTab();
        } catch (err) {
          toast("error", err.message);
        }
      })
    );
  } catch (err) {
    el.innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
  }
}

function switchOrdersSubTab(which) {
  if (window.TwiggyCheckout?.switchOrdersSubTab) {
    window.TwiggyCheckout.switchOrdersSubTab(which);
    return;
  }
}

async function openProfileTab(tabName, subTab = null) {
  for (const k of ["overview", "orders", "txns", "activity", "prefs", "groups", "address", "account"]) {
    $(`ptab-${k}`)?.classList.toggle("active", k === tabName);
    $(`ppanel-${k}`)?.classList.toggle("hidden", k !== tabName);
  }
  if (window.TwiggyCheckout?.onProfileTabOpened) {
    if (window.TwiggyCheckout.onProfileTabOpened(tabName, subTab)) return;
  }

  if (tabName === "address") {
    const p = state.user?.profile;
    if (p?.lat != null && p?.lng != null) {
      renderPickerMap(p.lat, p.lng);
      setTimeout(() => state.pickerMap && state.pickerMap.invalidateSize(), 180);
    }
    return;
  }

  if (tabName === "account") {
    applyTheme(state.theme);
    syncSoundUi();
    return;
  }

  if (tabName === "overview") {
    const p = state.user?.profile || {};
    const hero = $("prof-hero-banner");
    if (hero) {
      hero.innerHTML = `
        <div class="profile-hero-left">
          <span id="prof-hero-avatar" class="avatar-circle lg">U</span>
          <div style="min-width:0;">
            <div class="profile-hero-email">${escapeHtml(state.user?.email || "user@twiggy.local")}</div>
            <div class="chip-row" style="margin-top:6px;">
              <span class="chip light-chip">${escapeHtml(p.city || "Bengaluru")}</span>
              <span class="chip diet-veg">${escapeHtml(p.diet || "veg")}</span>
              ${(p.allergens || []).map((a) => `<span class="chip allergen">No ${escapeHtml(a)}</span>`).join("")}
              ${p.default_budget != null ? `<span class="chip light-chip">Budget ₹${escapeHtml(p.default_budget)}</span>` : ""}
            </div>
          </div>
        </div>
        ${p.phone ? `<span class="chip light-chip">${escapeHtml(p.phone)}</span>` : `<button type="button" class="btn btn-outline btn-sm" id="hero-add-phone">Add phone</button>`}`;
      renderAvatarEl($("prof-hero-avatar"), state.user?.email, p.avatar_url);
      $("hero-add-phone")?.addEventListener("click", () => openProfileTab("address"));
    }
    $("prof-stats-grid").innerHTML = skeletonCards(4);
    $("prof-overview-extra").innerHTML = "";
    try {
      const [s, hist] = await Promise.all([
        apiFetch("/api/profile/overview"),
        apiFetch("/api/profile/order-history"),
      ]);
      const cards = [
        ["Total Orders", s.total_orders, `${s.delivered_orders} delivered · ${s.group_orders_placed} group`],
        ["Avg Order", `₹${s.avg_order_value}`, `₹${s.total_spent} total spent`],
        ["Avg Items", s.avg_items_per_order, "Per non-cancelled order"],
        ["Avg Rating", s.avg_rating_given != null ? `${s.avg_rating_given} / 5` : "—", `${s.reviews_count} review(s)`],
      ];
      $("prof-stats-grid").innerHTML = cards
        .map(
          ([label, val, sub]) => `<div class="stat-card">
            <span class="stat-label">${escapeHtml(label)}</span>
            <span class="stat-val">${escapeHtml(val)}</span>
            <span class="stat-sub">${escapeHtml(sub)}</span>
          </div>`
        )
        .join("");

      const latest = (hist.orders || [])[0] || null;
      const deliveredPct = s.total_orders > 0 ? Math.round((s.delivered_orders / s.total_orders) * 100) : 0;
      const latestCard = latest
        ? `<div class="bento-card">
             <h4><span>Recent Order</span><span class="status-pill ${latest.status === "CANCELLED" ? "err" : ""}">${escapeHtml(latest.status)}</span></h4>
             <div>
               <div class="title" style="font-weight:700;">${escapeHtml(latest.restaurant_name)} · ₹${escapeHtml(latest.total)}</div>
               <div class="muted small">${escapeHtml((latest.items || []).map((i) => `${i.quantity}× ${i.name}`).join(", "))}</div>
             </div>
             <button class="btn btn-primary btn-sm" style="align-self:flex-start;" id="ov-reorder-btn" type="button">Reorder in Chat</button>
           </div>`
        : `<div class="bento-card">
             <h4><span>Recent Order</span></h4>
             <div class="muted small">No orders placed yet. Explore photos and servings in Browse Menu!</div>
             <button class="btn btn-outline btn-sm" style="align-self:flex-start;" id="ov-browse-btn" type="button">Browse Menu</button>
           </div>`;

      $("prof-overview-extra").innerHTML = `
        <div class="bento-row-2">
          <div class="bento-card">
            <h4><span>Taste &amp; Safety Snapshot</span><span class="demo-pill">Always On</span></h4>
            <div class="row-between small"><span class="muted">Completed Orders</span><strong>${s.delivered_orders} of ${s.total_orders} (${deliveredPct}%)</strong></div>
            <div class="budget-bar-track"><div class="budget-bar-fill" style="width:${deliveredPct}%;background:var(--accent);"></div></div>
            <div class="row-between small"><span class="muted">Top Cuisine</span><strong>${escapeHtml(s.top_cuisine || "Not enough orders yet")}</strong></div>
            <div class="row-between small"><span class="muted">Favorite Spot</span><strong>${escapeHtml(s.top_restaurant || "—")}</strong></div>
            <div class="row-between small"><span class="muted">Blocked Allergens</span><strong style="color:var(--err);">${escapeHtml((p.allergens || []).join(", ") || "None")}</strong></div>
            <div class="row-between small"><span class="muted">Likes / Dislikes / Groups</span><strong>${s.liked_restaurants_count + s.liked_dishes_count} / ${s.disliked_restaurants_count + s.dislike_notes_count} / ${s.saved_groups_count}</strong></div>
          </div>
          ${latestCard}
        </div>
        <div class="quick-tiles">
          <button class="quick-tile" data-pjump="groups" type="button"><strong>Saved Groups</strong><span>Friends, College &amp; Office circles</span></button>
          <button class="quick-tile" data-pjump="account" type="button"><strong>Upload Profile DP</strong><span>Photo, theme, accent &amp; password</span></button>
          <button class="quick-tile" data-pjump="address" type="button"><strong>Update Phone &amp; Pin</strong><span>15 km range &amp; assistant access</span></button>
        </div>`;
      $("prof-overview-extra").querySelectorAll("[data-pjump]").forEach((btn) =>
        btn.addEventListener("click", () => openProfileTab(btn.dataset.pjump))
      );
      $("ov-reorder-btn")?.addEventListener("click", () => {
        $("profile-modal").classList.add("hidden");
        sendChatMessage(`Reorder ${latest.items?.[0]?.name || ""} from ${latest.restaurant_name} and show me the preview`);
      });
      $("ov-browse-btn")?.addEventListener("click", () => {
        $("profile-modal").classList.add("hidden");
        openMenuBrowser();
      });
    } catch (err) {
      renderRetryCard($("prof-stats-grid"), err.message, () => openProfileTab("overview"));
    }
    return;
  }

  if (tabName === "orders") {
    switchOrdersSubTab(subTab || "orders");
    return;
  }

  if (tabName === "prefs") {
    const el = $("prof-prefs-content");
    el.innerHTML = skeletonRows(4);
    try {
      const [restData, prefData, favData, memData] = await Promise.all([
        apiFetch("/api/restaurants?open_only=false&limit=50"),
        apiFetch("/api/preferences/restaurants"),
        apiFetch("/api/favorites"),
        apiFetch("/api/memories"),
      ]);
      state.favoriteIds = new Set((favData.favorites || []).map((f) => f.dish_id));
      $("rp-restaurant").innerHTML = (restData.restaurants || [])
        .map((r) => `<option value="${escapeHtml(r.id)}">${escapeHtml(r.name)} (${escapeHtml(r.cuisine)})</option>`)
        .join("");

      const renderRestList = (items, emptyText) =>
        items.length
          ? items
              .map(
                (r) => `<div class="history-row">
                  <div class="history-main" style="cursor:default;">
                    <div class="history-title">${escapeHtml(r.restaurant_name)} <span class="muted small">(${escapeHtml(r.cuisine)})</span></div>
                    <div class="history-meta">${escapeHtml(r.city)} · Rating ${escapeHtml(r.rating)}${r.note ? ` · ${escapeHtml(r.note)}` : ""}</div>
                  </div>
                  <button class="link-btn" data-del-rp="${escapeHtml(r.restaurant_id)}" type="button">Remove</button>
                </div>`
              )
              .join("")
          : `<p class="muted small">${emptyText}</p>`;

      const favHtml = favData.favorites.length
        ? favData.favorites
            .map(
              (f) => `<div class="history-row">
                <div class="history-main" style="cursor:default;">
                  <div class="history-title">${escapeHtml(f.dish_name)} · ₹${escapeHtml(f.price)}</div>
                  <div class="history-meta">${escapeHtml(f.restaurant_name)}${f.note ? ` · ${escapeHtml(f.note)}` : ""}</div>
                </div>
                <button class="btn btn-outline btn-sm" data-reorder-fav="${escapeHtml(f.dish_name)} from ${escapeHtml(f.restaurant_name)}" type="button">Order</button>
                <button class="link-btn" data-del-fav="${escapeHtml(f.dish_id)}" type="button">Remove</button>
              </div>`
            )
            .join("")
        : `<p class="muted small">No liked dishes saved yet. Tap the heart icon on any cart item or delivered dish.</p>`;

      const usualHtml = memData.usuals?.length
        ? memData.usuals
            .map(
              (u) => `<div class="history-row">
                <div class="history-main" style="cursor:default;">
                  <div class="history-title">${escapeHtml(u.dish_name)} (${escapeHtml(u.order_count)}×)</div>
                  <div class="history-meta">${escapeHtml(u.restaurant_name)}</div>
                </div>
                <button class="btn btn-outline btn-sm" data-reorder-fav="${escapeHtml(u.dish_name)} from ${escapeHtml(u.restaurant_name)}" type="button">Order</button>
              </div>`
            )
            .join("")
        : `<p class="muted small">Your frequently ordered dishes will appear here automatically.</p>`;

      const allMemories = memData.memories || [];
      const memHtml = allMemories.length
        ? allMemories
            .map(
              (m) => `<div class="history-row">
                <div class="history-main" style="cursor:default;">
                  <div class="history-title">${escapeHtml(m.memory_text)}</div>
                  <div class="history-meta">${escapeHtml(m.category)} · saved from ${escapeHtml(m.source)}</div>
                </div>
                <button class="link-btn" data-del-mem="${escapeHtml(m.id)}" type="button">Forget</button>
              </div>`
            )
            .join("")
        : `<p class="muted small">No memory notes yet. Add one above or tell Genie "no onions, less oil".</p>`;

      const revHtml = memData.reviews?.length
        ? memData.reviews
            .map(
              (rv) => `<div class="history-row">
                <div class="history-main" style="cursor:default;">
                  <div class="history-title">${"★".repeat(rv.rating)}${"☆".repeat(5 - rv.rating)} · ${escapeHtml(rv.restaurant_name)}</div>
                  <div class="history-meta">${escapeHtml((rv.tags || []).join(" · "))} ${rv.improvements ? "— " + escapeHtml(rv.improvements) : ""}</div>
                </div>
              </div>`
            )
            .join("")
        : `<p class="muted small">No order ratings yet.</p>`;

      el.innerHTML = `
        <div class="section-subhead">Liked Restaurants</div>
        <div style="display:flex;flex-direction:column;gap:8px;">${renderRestList(prefData.liked, "No liked restaurants yet.")}</div>
        <div class="section-subhead">Disliked Restaurants (Genie avoids these)</div>
        <div style="display:flex;flex-direction:column;gap:8px;">${renderRestList(prefData.disliked, "No disliked restaurants yet.")}</div>
        <div class="section-subhead">Liked Dishes</div>
        <div style="display:flex;flex-direction:column;gap:8px;">${favHtml}</div>
        <div class="section-subhead">Your Usuals</div>
        <div style="display:flex;flex-direction:column;gap:8px;">${usualHtml}</div>
        <div class="section-subhead">Remembered Preferences &amp; Dislikes</div>
        <div style="display:flex;flex-direction:column;gap:8px;">${memHtml}</div>
        <div class="section-subhead">Past Order Ratings &amp; Feedback</div>
        <div style="display:flex;flex-direction:column;gap:8px;">${revHtml}</div>
      `;

      el.querySelectorAll("[data-del-rp]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          try {
            await apiFetch(`/api/preferences/restaurants/${encodeURIComponent(btn.dataset.delRp)}`, { method: "DELETE" });
            toast("info", "Restaurant removed.", 1800);
            openProfileTab("prefs");
          } catch (err) {
            toast("error", err.message);
          }
        })
      );
      el.querySelectorAll("[data-reorder-fav]").forEach((btn) =>
        btn.addEventListener("click", () => {
          $("profile-modal").classList.add("hidden");
          sendChatMessage(`Add ${btn.dataset.reorderFav} to my cart and show me the preview`);
        })
      );
      el.querySelectorAll("[data-del-fav]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          try {
            await apiFetch(`/api/favorites/${encodeURIComponent(btn.dataset.delFav)}`, { method: "DELETE" });
            await syncFavorites();
            toast("info", "Dish removed from likes.", 1800);
            openProfileTab("prefs");
          } catch (err) {
            toast("error", err.message);
          }
        })
      );
      el.querySelectorAll("[data-del-mem]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          try {
            await apiFetch(`/api/memories/${encodeURIComponent(btn.dataset.delMem)}`, { method: "DELETE" });
            toast("info", "Memory removed.", 1800);
            openProfileTab("prefs");
          } catch (err) {
            toast("error", err.message);
          }
        })
      );
    } catch (err) {
      el.innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
    }
    return;
  }

  if (tabName === "groups") {
    const el = $("saved-groups-list");
    el.innerHTML = skeletonRows(2);
    try {
      const data = await apiFetch("/api/saved-groups");
      const groups = data.groups || [];
      if (!groups.length) {
        el.innerHTML = `<p class="muted small">No saved groups yet. Create "Friends Group", "College Group", or "Office Group" above and add members once!</p>`;
        return;
      }
      el.innerHTML = groups
        .map((g) => {
          const rules = [
            g.default_payment_mode === "INDIVIDUAL_PAYS" ? "Individual pays" : "Host pays",
            g.default_member_budget != null ? `₹${g.default_member_budget}/person` : "No member cap",
            g.default_party_budget != null ? `Party ₹${g.default_party_budget}` : "No party cap",
            g.default_max_items != null ? `Max ${g.default_max_items} item(s)` : "Any qty",
          ].join(" · ");
          const membersHtml = g.members.length
            ? g.members
                .map(
                  (m) => `<span class="member-chip">
                    <strong>${escapeHtml(m.member_name)}</strong> (${escapeHtml(m.diet)}${m.allergens.length ? `, no ${escapeHtml(m.allergens.join("/"))}` : ""})
                    <button type="button" title="Remove member" data-del-sgm="${escapeHtml(g.id)}|${escapeHtml(m.id)}">×</button>
                  </span>`
                )
                .join("")
            : `<span class="muted small">No members added yet.</span>`;
          return `<div class="info-card" style="gap:8px;">
            <div class="row-between">
              <div>
                <div class="title">${escapeHtml(g.name)}</div>
                <div class="muted small">${escapeHtml(rules)}</div>
              </div>
              <div style="display:flex;gap:6px;">
                <button class="btn btn-primary btn-sm" data-launch-sg="${escapeHtml(g.id)}" type="button">Start Group Order</button>
                <button class="link-btn" data-del-sg="${escapeHtml(g.id)}" type="button">Delete</button>
              </div>
            </div>
            <div class="member-chip-list">${membersHtml}</div>
            <form class="inline-form" data-add-sgm="${escapeHtml(g.id)}" style="margin-top:4px;margin-bottom:0;">
              <input type="text" name="member_name" placeholder="Member name (e.g. Priya)" required style="min-width:130px;" />
              <select name="diet" class="mini-select" style="padding:7px 8px;border-radius:9px;">
                <option value="veg">Veg</option>
                <option value="jain">Jain</option>
                <option value="eggetarian">Eggetarian</option>
                <option value="nonveg">Non-veg</option>
              </select>
              <input type="text" name="allergens" placeholder="Allergens (opt, e.g. peanut)" style="min-width:140px;" />
              <button class="btn btn-outline btn-sm" type="submit">Add Member</button>
            </form>
          </div>`;
        })
        .join("");

      el.querySelectorAll("[data-del-sg]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          const ok = await askConfirm({ title: "Delete saved group?", message: "This removes the saved group circle and its pre-saved members.", confirmText: "Delete", danger: true });
          if (!ok) return;
          try {
            await apiFetch(`/api/saved-groups/${encodeURIComponent(btn.dataset.delSg)}`, { method: "DELETE" });
            toast("info", "Saved group deleted.", 1800);
            openProfileTab("groups");
          } catch (err) {
            toast("error", err.message);
          }
        })
      );
      el.querySelectorAll("[data-del-sgm]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          const [gid, mid] = btn.dataset.delSgm.split("|");
          try {
            await apiFetch(`/api/saved-groups/${encodeURIComponent(gid)}/members/${encodeURIComponent(mid)}`, { method: "DELETE" });
            toast("info", "Member removed.", 1800);
            openProfileTab("groups");
          } catch (err) {
            toast("error", err.message);
          }
        })
      );
      el.querySelectorAll("[data-launch-sg]").forEach((btn) =>
        btn.addEventListener("click", () => {
          $("profile-modal").classList.add("hidden");
          $("group-modal").classList.remove("hidden");
          loadGroupModal(btn.dataset.launchSg);
        })
      );
      el.querySelectorAll("[data-add-sgm]").forEach((form) =>
        form.addEventListener("submit", async (e) => {
          e.preventDefault();
          const gid = form.dataset.addSgm;
          const allergens = form.allergens.value.split(",").map((s) => s.trim()).filter(Boolean);
          try {
            await apiFetch(`/api/saved-groups/${encodeURIComponent(gid)}/members`, {
              method: "POST",
              body: JSON.stringify({
                member_name: form.member_name.value.trim(),
                diet: form.diet.value,
                allergens,
              }),
            });
            toast("ok", "Member added.", 1800);
            openProfileTab("groups");
          } catch (err) {
            toast("error", err.message);
          }
        })
      );
    } catch (err) {
      el.innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
    }
  }
}

function renderHostGroups(groups) {
  const el = $("group-list");
  if (!groups.length) {
    el.innerHTML = `<p class="muted">No group orders yet. Create one above to get a WhatsApp-shareable link!</p>`;
    return;
  }
  el.innerHTML = groups
    .map((g) => {
      const url = `${window.location.origin}${g.share_path}`;
      const payLabel = g.payment_mode === "INDIVIDUAL_PAYS" ? "Individual pays" : "Host pays";
      const rules = [
        payLabel,
        g.rules.member_budget != null ? `₹${g.rules.member_budget}/person` : "No person cap",
        g.rules.party_budget != null ? `Party ₹${g.rules.party_budget}` : "No party cap",
        g.rules.max_items_per_member != null ? `Max ${g.rules.max_items_per_member} item(s)` : "Any qty",
      ].join(" · ");
      const waText = encodeURIComponent(
        `Join my Twiggy group order "${g.title}" from ${g.restaurant.name}! (${rules})\nAdd your dish here: ${url}`
      );
      const membersList = g.members.length
        ? g.members
            .map(
              (m) => `<div class="small">• <strong>${escapeHtml(m.name)}</strong>: ${m.items.map((i) => `${i.quantity}× ${escapeHtml(i.name)}`).join(", ") || "choosing..."}${g.payment_mode === "INDIVIDUAL_PAYS" && m.items.length ? ` — due ₹${escapeHtml(m.amount_due)} ${m.is_paid ? "(PAID)" : "(Pending)"}` : ""}</div>`
            )
            .join("")
        : `<div class="muted small">Waiting for friends to join...</div>`;
      return `<div class="info-card">
        <div class="row-between">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <span class="title">${escapeHtml(g.title)} · ${escapeHtml(g.restaurant.name)}</span>
            <span class="group-code-pill">${escapeHtml(g.share_code)}</span>
          </div>
          <span class="status-pill ${g.status === "CANCELLED" ? "err" : ""}">${escapeHtml(g.status)}</span>
        </div>
        <div class="muted small">${escapeHtml(rules)} · Grand total ₹${escapeHtml(g.totals.grand_total)}</div>
        ${membersList}
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px;">
          <button class="btn btn-outline btn-sm" data-copy-link="${escapeHtml(url)}" type="button">Copy Link</button>
          <button class="btn btn-outline btn-sm" data-copy-code="${escapeHtml(g.share_code)}" type="button">Copy Code</button>
          <a class="btn wa-btn btn-sm" href="https://wa.me/?text=${waText}" target="_blank" rel="noopener">Share on WhatsApp</a>
          <a class="btn btn-outline btn-sm" href="${escapeHtml(g.share_path)}" target="_blank" rel="noopener">Open Page</a>
          ${g.status === "OPEN" && g.totals.item_count > 0 ? `<button class="btn btn-primary btn-sm" data-place-grp="${escapeHtml(g.share_code)}" type="button">Lock &amp; Place Order</button>` : ""}
          ${g.status === "OPEN" ? `<button class="link-btn" data-cancel-grp="${escapeHtml(g.share_code)}" type="button">Cancel</button>` : ""}
        </div>
      </div>`;
    })
    .join("");

  el.querySelectorAll("[data-copy-link]").forEach((btn) =>
    btn.addEventListener("click", () => copyTextSafe(btn.dataset.copyLink, "Group link copied!"))
  );
  el.querySelectorAll("[data-copy-code]").forEach((btn) =>
    btn.addEventListener("click", () => copyTextSafe(btn.dataset.copyCode, `Copied code ${btn.dataset.copyCode}`))
  );
  el.querySelectorAll("[data-cancel-grp]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      const code = btn.dataset.cancelGrp;
      const ok = await askConfirm({
        title: "Cancel group order?",
        message: `Cancel open group order ${code}? Friends will no longer be able to add dishes.`,
        confirmText: "Cancel Group",
        danger: true,
      });
      if (!ok) return;
      try {
        await apiFetch(`/api/group-orders/${encodeURIComponent(code)}`, { method: "DELETE" });
        toast("info", `Group order ${code} cancelled.`);
        loadGroupModal();
      } catch (err) {
        toast("error", err.message);
      }
    })
  );
  el.querySelectorAll("[data-place-grp]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      const ok = await askConfirm({
        title: "Lock & place group order?",
        message: "This locks member edits and converts all chosen dishes into one live tracked order.",
        confirmText: "Place Combined Order",
      });
      if (!ok) return;
      try {
        const res = await apiFetch(`/api/group-orders/${encodeURIComponent(btn.dataset.placeGrp)}/place`, { method: "POST" });
        $("group-modal").classList.add("hidden");
        renderOrder(res.order, { announceInChat: true });
        pushOrderStatusToChat(res.order);
        startOrderStream(res.order.order_id);
        toast("ok", "Group order placed!");
      } catch (err) {
        showStatus("gc-status", "error", err.message);
        toast("error", err.message);
      }
    })
  );
}

/* ---------- Full Menu Browser (First-screen discovery, photos, servings & one-click add) ---------- */
function dietDotHtml(vegType) {
  const cls = vegType === "nonveg" ? "nonveg" : vegType === "egg" ? "egg" : "";
  return `<span class="diet-mark ${cls}" title="${escapeHtml(vegType)}"></span>`;
}

async function loadWelcomeRestaurants() {
  const strip = $("welcome-rest-strip");
  if (!strip) return;
  try {
    const data = await apiFetch("/api/restaurants?open_only=true&limit=12");
    const rests = (data.restaurants || []).filter((r) => r.is_deliverable !== false);
    state.menuBrowser.restaurants = rests;
    if (!rests.length) {
      strip.innerHTML = `<span class="muted small">No open deliverable restaurants near your pin. Update address in Profile.</span>`;
      return;
    }
    strip.innerHTML = rests
      .slice(0, 6)
      .map(
        (r) => `<button type="button" class="browse-rest-card" data-open-rest="${escapeHtml(r.id)}">
          <strong>${escapeHtml(r.name)}</strong>
          <span>${escapeHtml(r.cuisine)} · ★${escapeHtml(r.rating)} · ${escapeHtml(r.min_eta_minutes)} min</span>
          <span class="small" style="color:var(--accent);font-weight:600;">From ₹${escapeHtml(r.min_dish_price)} · View menu</span>
        </button>`
      )
      .join("");
    strip.querySelectorAll("[data-open-rest]").forEach((btn) =>
      btn.addEventListener("click", () => openMenuBrowser(btn.dataset.openRest))
    );
  } catch (_) {
    strip.innerHTML = `<span class="muted small">Click "Browse Menu" above to explore restaurants.</span>`;
  }
}

async function openMenuBrowser(restaurantId = "") {
  $("menu-modal").classList.remove("hidden");
  $("mb-dish-grid").innerHTML = skeletonCards(6);
  try {
    if (!state.menuBrowser.restaurants.length) {
      const data = await apiFetch("/api/restaurants?open_only=true&limit=50");
      state.menuBrowser.restaurants = (data.restaurants || []).filter((r) => r.is_deliverable !== false);
    }
    const sel = $("mb-restaurant");
    sel.innerHTML = state.menuBrowser.restaurants
      .map((r) => `<option value="${escapeHtml(r.id)}">${escapeHtml(r.name)} (${escapeHtml(r.cuisine)} · ${escapeHtml(r.distance_km)} km)</option>`)
      .join("");
    const targetId = restaurantId || state.menuBrowser.restaurants[0]?.id;
    if (targetId) {
      sel.value = targetId;
      await loadMenuBrowserDishes(targetId);
    } else {
      $("mb-dish-grid").innerHTML = `<p class="muted">No open restaurants found within 15 km.</p>`;
    }
  } catch (err) {
    toast("error", err.message);
    $("mb-dish-grid").innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
  }
}

async function loadMenuBrowserDishes(restaurantId) {
  $("mb-dish-grid").innerHTML = skeletonCards(6);
  try {
    const data = await apiFetch(`/api/restaurants/${encodeURIComponent(restaurantId)}/menu`);
    state.menuBrowser.currentRest = data.restaurant;
    state.menuBrowser.dishes = data.dishes || [];
    const r = data.restaurant;
    $("mb-rest-meta").innerHTML = `
      <div class="row-between">
        <div>
          <span class="title">${escapeHtml(r.name)}</span>
          <span class="muted small"> · ${escapeHtml(r.cuisine)} · ★${escapeHtml(r.rating)} · ${escapeHtml(r.distance_km)} km · Delivery ₹${escapeHtml(r.delivery_fee)}</span>
        </div>
        <span class="status-pill">${r.is_open ? "OPEN" : "CLOSED"}</span>
      </div>
      <div class="muted small">${escapeHtml(r.description || "")}</div>`;
    renderMenuBrowserDishes();
  } catch (err) {
    toast("error", err.message);
    $("mb-dish-grid").innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
  }
}

function renderMenuBrowserDishes() {
  const grid = $("mb-dish-grid");
  const q = ($("mb-search")?.value || "").trim().toLowerCase();
  const f = state.menuBrowser.dietFilter;
  const list = state.menuBrowser.dishes.filter((d) => {
    if (q && !d.name.toLowerCase().includes(q)) return false;
    if (f === "veg" && d.veg_type !== "veg") return false;
    if (f === "jain" && !(d.veg_type === "veg" && d.jain_friendly)) return false;
    if (f === "egg" && d.veg_type !== "egg") return false;
    if (f === "nonveg" && d.veg_type !== "nonveg") return false;
    return true;
  });
  if (!list.length) {
    grid.innerHTML = `<p class="muted">No dishes match your filter.</p>`;
    return;
  }
  grid.innerHTML = list
    .map((d) => {
      const blocked = !d.is_safe_for_user;
      return `<div class="menu-dish-card ${blocked ? "blocked" : ""}">
        <img class="dish-thumb" src="${escapeHtml(d.image_url || "/static/images/dishes/default_meal.jpg")}" alt="${escapeHtml(d.name)}" loading="lazy" />
        <div class="menu-dish-body">
          <div class="history-title" style="font-size:0.84rem;">${dietDotHtml(d.veg_type)} ${escapeHtml(d.name)}</div>
          <div class="muted small" style="display:flex;gap:5px;flex-wrap:wrap;align-items:center;">
            <span class="serves-pill">${escapeHtml(d.serves_label || "Serves 1")}</span>
            <span>Spice ${escapeHtml(d.spice_level)}/5 · ${escapeHtml(d.eta_minutes)} min · <code>${escapeHtml(d.id)}</code></span>
          </div>
          ${d.allergens.length ? `<div class="muted small">Allergens: ${escapeHtml(d.allergens.join(", "))}</div>` : ""}
          ${blocked ? `<div class="small" style="color:var(--err);font-weight:500;">${escapeHtml(d.safety_warnings.join(" "))}</div>` : ""}
          <div class="menu-dish-foot">
            <strong>₹${escapeHtml(d.price)}</strong>
            ${blocked ? `<span class="chip allergen">Blocked</span>` : `<button class="btn btn-primary btn-sm" data-mb-add="${escapeHtml(d.id)}" type="button">Add</button>`}
          </div>
        </div>
      </div>`;
    })
    .join("");

  grid.querySelectorAll("[data-mb-add]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const updatedCart = await apiFetch("/api/cart/items", {
          method: "POST",
          body: JSON.stringify({ dish_id: btn.dataset.mbAdd, quantity: 1 }),
        });
        renderCart(updatedCart);
        toast("ok", "Added to cart!", 1800);
      } catch (err) {
        toast("error", err.message);
      } finally {
        btn.disabled = false;
      }
    })
  );
}

/* ---------- Persistent Chat Rendering & History Drawer ---------- */
function renderSavedWelcomeCard() {
  $("chat-messages").innerHTML = `
    <div id="reorder-banner" class="reorder-banner hidden"></div>
    <div class="welcome-card">
      <div class="welcome-eyebrow">Smart Ordering · Safety Checks On</div>
      <h3>What are you craving today?</h3>
      <p>Type or speak in English or Hinglish. I automatically check your diet, allergens, and 15 km delivery range, answer questions about how Twiggy Genie works, show a preview, and wait for your <strong>yes</strong> before placing any order.</p>
      <div class="starter-grid">
        <button class="starter-pill" data-prompt="Order something spicy under 300 that arrives in 35 minutes" type="button">
          <strong>Spicy under ₹300</strong>
          <span>Fast delivery within budget</span>
        </button>
        <button class="starter-pill" data-prompt="mujhe 300 ke andar spicy veg chahiye, peanut nahi" type="button">
          <strong>Hinglish ordering</strong>
          <span>"300 ke andar spicy veg, peanut nahi"</span>
        </button>
        <button class="starter-pill" data-prompt="Suggest something based on what I liked before" type="button">
          <strong>My usual &amp; saved likes</strong>
          <span>Uses past orders and ratings</span>
        </button>
        <button class="starter-pill" data-prompt="What can Twiggy Genie do and how do I pay?" type="button">
          <strong>How Twiggy Genie works</strong>
          <span>Features, checkout, payments &amp; tips</span>
        </button>
      </div>
      <div class="browse-strip">
        <div class="row-between">
          <strong class="small">Explore full menu (photos &amp; servings)</strong>
          <button id="btn-welcome-browse-dyn" class="link-btn" type="button">View all restaurants</button>
        </div>
        <div id="welcome-rest-strip" class="browse-rest-row"><span class="muted small">Loading nearby restaurants...</span></div>
      </div>
    </div>`;
  document.querySelectorAll(".starter-pill").forEach((pill) => {
    pill.addEventListener("click", () => sendChatMessage(pill.dataset.prompt));
  });
  const wb = $("btn-welcome-browse-dyn");
  if (wb) wb.addEventListener("click", () => openMenuBrowser());
  loadReorderBanner();
  loadWelcomeRestaurants();
}

function renderSavedMessages(messages) {
  const container = $("chat-messages");
  if (!messages || messages.length === 0) {
    renderSavedWelcomeCard();
    return;
  }
  container.innerHTML = `<div id="reorder-banner" class="reorder-banner hidden"></div>`;
  for (const m of messages) {
    if (m.role === "user") {
      appendUserMessage(m.content);
    } else {
      const { trace, bubble, metrics } = createAssistantContainer();
      for (const tr of m.tool_trace || []) {
        renderToolStep(trace, {
          name: tr.name,
          summary: tr.summary,
          is_error: tr.is_error,
          args: tr.args,
        });
      }
      bubble.innerHTML = formatSimpleMarkdown(m.content);
      if (state.devTrace && m.metrics) {
        metrics.textContent = `${m.metrics.tool_calls ?? 0} tool call(s) · ${((m.metrics.latency_ms ?? 0) / 1000).toFixed(1)}s · $${(m.metrics.estimated_cost_usd ?? 0).toFixed(5)}`;
      }
    }
  }
  container.scrollTop = container.scrollHeight;
  loadReorderBanner();
}

async function restoreChatSession(sessionId) {
  if (!sessionId) return false;
  try {
    const detail = await apiFetch(`/api/chat/sessions/${encodeURIComponent(sessionId)}`);
    state.sessionId = detail.session_id;
    localStorage.setItem("twiggy_session", state.sessionId);
    renderSavedMessages(detail.messages);
    return true;
  } catch (_) {
    state.sessionId = "";
    localStorage.removeItem("twiggy_session");
    return false;
  }
}

async function openHistoryTab(tabName) {
  for (const k of ["chats", "likes", "memory"]) {
    $(`htab-${k}`).classList.toggle("active", k === tabName);
    $(`hpanel-${k}`).classList.toggle("hidden", k !== tabName);
  }
  if (tabName === "chats") {
    const el = $("hpanel-chats");
    el.innerHTML = `<p class="muted">Loading chats...</p>`;
    const data = await apiFetch("/api/chat/sessions");
    if (!data.sessions.length) {
      el.innerHTML = `<p class="muted">No saved chats yet. Start chatting with Genie!</p>`;
      return;
    }
    el.innerHTML = data.sessions
      .map(
        (s) => `<div class="history-row">
          <div class="history-main" data-load-sid="${escapeHtml(s.session_id)}">
            <div class="history-title">${escapeHtml(s.title)}</div>
            <div class="history-meta">${escapeHtml(s.message_count)} messages · ${escapeHtml(new Date(s.updated_at).toLocaleString())}</div>
          </div>
          <button class="link-btn" data-del-sid="${escapeHtml(s.session_id)}" type="button">Delete</button>
        </div>`
      )
      .join("");
    el.querySelectorAll("[data-load-sid]").forEach((row) =>
      row.addEventListener("click", async () => {
        await restoreChatSession(row.dataset.loadSid);
        $("history-modal").classList.add("hidden");
      })
    );
    el.querySelectorAll("[data-del-sid]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        await apiFetch(`/api/chat/sessions/${encodeURIComponent(btn.dataset.delSid)}`, { method: "DELETE" });
        if (state.sessionId === btn.dataset.delSid) {
          state.sessionId = "";
          localStorage.removeItem("twiggy_session");
          renderSavedWelcomeCard();
        }
        openHistoryTab("chats");
      })
    );
  } else if (tabName === "likes") {
    const el = $("hpanel-likes");
    el.innerHTML = `<p class="muted">Loading saved items...</p>`;
    const [favData, memData] = await Promise.all([apiFetch("/api/favorites"), apiFetch("/api/memories")]);
    state.favoriteIds = new Set((favData.favorites || []).map((f) => f.dish_id));
    const favHtml = favData.favorites.length
      ? favData.favorites
          .map(
            (f) => `<div class="history-row">
              <div class="history-main">
                <div class="history-title">❤️ ${escapeHtml(f.dish_name)} · ₹${escapeHtml(f.price)}</div>
                <div class="history-meta">${escapeHtml(f.restaurant_name)} (${escapeHtml(f.city)}) ${f.note ? "· " + escapeHtml(f.note) : ""}</div>
              </div>
              <button class="btn btn-outline" data-reorder="${escapeHtml(f.dish_name)} from ${escapeHtml(f.restaurant_name)}" type="button">Order</button>
              <button class="link-btn" data-unfav="${escapeHtml(f.dish_id)}" type="button">Remove</button>
            </div>`
          )
          .join("")
      : `<p class="muted">Tap the heart icon on any cart or delivered dish to save it here.</p>`;
    const usualHtml = memData.usuals?.length
      ? `<h4>Your usuals</h4>` +
        memData.usuals
          .map(
            (u) => `<div class="history-row">
              <div class="history-main">
                <div class="history-title">${escapeHtml(u.dish_name)} (${escapeHtml(u.order_count)}×)</div>
                <div class="history-meta">${escapeHtml(u.restaurant_name)}</div>
              </div>
              <button class="btn btn-outline" data-reorder="${escapeHtml(u.dish_name)} from ${escapeHtml(u.restaurant_name)}" type="button">Order</button>
            </div>`
          )
          .join("")
      : "";
    el.innerHTML = `<h4>Saved &amp; Liked Dishes</h4>${favHtml}${usualHtml}`;
    el.querySelectorAll("[data-reorder]").forEach((btn) =>
      btn.addEventListener("click", () => {
        $("history-modal").classList.add("hidden");
        sendChatMessage(`Add ${btn.dataset.reorder} to my cart and show me the preview`);
      })
    );
    el.querySelectorAll("[data-unfav]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        await apiFetch(`/api/favorites/${encodeURIComponent(btn.dataset.unfav)}`, { method: "DELETE" });
        openHistoryTab("likes");
      })
    );
  } else {
    const data = await apiFetch("/api/memories");
    const listEl = $("memory-list");
    const memHtml = data.memories.length
      ? data.memories
          .map(
            (m) => `<div class="history-row">
              <div class="history-main">
                <div class="history-title">${escapeHtml(m.memory_text)}</div>
                <div class="history-meta">${escapeHtml(m.category)} · saved from ${escapeHtml(m.source)}</div>
              </div>
              <button class="link-btn" data-del-mem="${escapeHtml(m.id)}" type="button">Forget</button>
            </div>`
          )
          .join("")
      : `<p class="muted">No saved notes yet. Tell Genie "remember less spicy, no onions" or add a note above!</p>`;
    const revHtml = data.reviews?.length
      ? `<h4>Past Order Ratings &amp; Feedback</h4>` +
        data.reviews
          .map(
            (rv) => `<div class="history-row">
              <div class="history-main">
                <div class="history-title">${"★".repeat(rv.rating)}${"☆".repeat(5 - rv.rating)} · ${escapeHtml(rv.restaurant_name)}</div>
                <div class="history-meta">${escapeHtml((rv.tags || []).join(" · "))} ${rv.improvements ? "— " + escapeHtml(rv.improvements) : ""}</div>
              </div>
            </div>`
          )
          .join("")
      : "";
    listEl.innerHTML = `<div style="display:flex;flex-direction:column;gap:8px;margin-top:10px;">${memHtml}${revHtml}</div>`;
    listEl.querySelectorAll("[data-del-mem]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        await apiFetch(`/api/memories/${encodeURIComponent(btn.dataset.delMem)}`, { method: "DELETE" });
        openHistoryTab("memory");
      })
    );
  }
}

async function loadAppData() {
  state.user = await apiFetch("/api/auth/me");
  $("auth-view").classList.add("hidden");
  $("app-view").classList.remove("hidden");
  renderProfileChips();
  syncAccountMenu();
  await syncFavorites();

  const [cart, orders] = await Promise.all([apiFetch("/api/cart"), apiFetch("/api/orders")]);
  renderCart(cart);
  if (orders.orders && orders.orders.length > 0) {
    const latest = orders.orders[0];
    state.lastOrderStatus = latest.status;
    renderOrder(latest, { announceInChat: false });
    if (latest.status !== "DELIVERED" && latest.status !== "CANCELLED") {
      startOrderStream(latest.order_id);
    }
  } else {
    renderOrder(null);
  }

  if (state.sessionId) {
    const ok = await restoreChatSession(state.sessionId);
    if (!ok) {
      loadReorderBanner();
      loadWelcomeRestaurants();
    }
  } else {
    loadReorderBanner();
    loadWelcomeRestaurants();
  }
}

/* ---------- Chat Send ---------- */
function appendUserMessage(text) {
  const group = document.createElement("div");
  group.className = "msg-group user";
  group.innerHTML = `<div class="bubble user">${escapeHtml(text)}</div>`;
  $("chat-messages").appendChild(group);
  $("chat-messages").scrollTop = $("chat-messages").scrollHeight;
}

function createAssistantContainer() {
  const group = document.createElement("div");
  group.className = "msg-group assistant";
  const trace = document.createElement("div");
  trace.className = "tool-trace";
  const bubble = document.createElement("div");
  bubble.className = "bubble assistant";
  bubble.textContent = "Thinking...";
  const metrics = document.createElement("div");
  metrics.className = "metrics-line";
  group.append(trace, bubble, metrics);
  $("chat-messages").appendChild(group);
  $("chat-messages").scrollTop = $("chat-messages").scrollHeight;
  return { group, trace, bubble, metrics };
}

async function sendChatMessage(message, { afterSpeak = null } = {}) {
  if (state.sending || !message.trim()) return;
  state.sending = true;
  $("btn-send").disabled = true;
  appendUserMessage(message);
  const { group, trace, bubble, metrics } = createAssistantContainer();
  let replyText = "";
  let currentToolArgs = {};
  let spokenAlready = false;

  try {
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${state.token}` },
      body: JSON.stringify({ message, session_id: state.sessionId || null }),
    });
    if (!resp.ok || !resp.body) {
      const errData = await resp.json().catch(() => ({}));
      throw new Error(errData.detail || `Chat error (${resp.status})`);
    }

    await readSseStream(resp, (ev) => {
      if (ev.type === "session") {
        state.sessionId = ev.session_id;
        localStorage.setItem("twiggy_session", ev.session_id);
      } else if (ev.type === "memory_saved" && ev.items?.length) {
        const pill = document.createElement("div");
        pill.className = "mem-toast";
        pill.textContent = `Remembered: ${ev.items.map((x) => x.memory_text).join(", ")}`;
        group.insertBefore(pill, trace);
      } else if (ev.type === "tool_call") {
        currentToolArgs = ev.args || {};
      } else if (ev.type === "tool_result") {
        renderToolStep(trace, {
          name: ev.name,
          summary: ev.summary,
          is_error: ev.is_error,
          args: currentToolArgs,
          data: ev.data,
        });
      } else if (ev.type === "token") {
        replyText += ev.text;
        bubble.innerHTML = formatSimpleMarkdown(replyText);
      } else if (ev.type === "cart") {
        renderCart(ev.cart);
      } else if (ev.type === "order") {
        renderOrder(ev.order, { announceInChat: true });
        if (ev.order?.order_id && ev.order.status !== "DELIVERED" && ev.order.status !== "CANCELLED") {
          startOrderStream(ev.order.order_id);
        }
      } else if (ev.type === "error") {
        bubble.classList.add("error");
        bubble.textContent = ev.message;
        spokenAlready = true;
        speakText(ev.message, afterSpeak);
      } else if (ev.type === "done" && ev.metrics) {
        const finalText = replyText || ev.reply || "";
        if (!replyText && ev.reply) bubble.innerHTML = formatSimpleMarkdown(ev.reply);
        if (finalText && !spokenAlready) {
          spokenAlready = true;
          speakText(finalText, afterSpeak);
        }
        if (state.devTrace) {
          const m = ev.metrics;
          metrics.textContent = `${m.tool_calls} tool call(s) · ${(m.latency_ms / 1000).toFixed(1)}s · $${m.estimated_cost_usd.toFixed(5)}`;
        }
      }
      $("chat-messages").scrollTop = $("chat-messages").scrollHeight;
    });
  } catch (err) {
    const msg = err.message || "Genie Assistant is temporarily unavailable. Please try again shortly, or contact Twiggy Support.";
    bubble.classList.add("error");
    bubble.textContent = msg;
    if (!spokenAlready) speakText(msg, afterSpeak);
  } finally {
    state.sending = false;
    $("btn-send").disabled = false;
    if (!spokenAlready && afterSpeak) afterSpeak();
    if (!state.liveVoiceActive) $("chat-input").focus();
  }
}

/* ---------- Event bindings ---------- */
$("tab-login").addEventListener("click", () => {
  $("tab-login").classList.add("active");
  $("tab-register").classList.remove("active");
  $("login-form").classList.remove("hidden");
  $("register-form").classList.add("hidden");
  showStatus("auth-error", "error", "");
});

$("tab-register").addEventListener("click", () => {
  $("tab-register").classList.add("active");
  $("tab-login").classList.remove("active");
  $("register-form").classList.remove("hidden");
  $("login-form").classList.add("hidden");
  showStatus("auth-error", "error", "");
});

$("btn-reg-detect").addEventListener("click", () => detectBrowserLocation("reg", "reg-loc-status", false));
$("btn-prof-detect").addEventListener("click", () => detectBrowserLocation("prof", "prof-loc-status", true));

$("btn-mic").addEventListener("click", () => {
  unlockSpeechAudio();
  if (state.liveVoiceActive) stopLiveVoice();
  else startListening({ continuousLive: false });
});

$("btn-tts-toggle").addEventListener("click", () => {
  state.ttsEnabled = !state.ttsEnabled;
  if (state.ttsEnabled) {
    loadVoices();
    speakText("Voice replies enabled");
  } else if ("speechSynthesis" in window) {
    window.speechSynthesis.cancel();
  }
  updateVoiceButtons();
});

$("btn-live-voice").addEventListener("click", () => {
  if (state.liveVoiceActive) {
    stopLiveVoice();
    return;
  }
  unlockSpeechAudio();
  state.liveVoiceActive = true;
  state.ttsEnabled = true;
  updateVoiceButtons();
  startListening({ continuousLive: true });
});

$("btn-open-menu").addEventListener("click", () => openMenuBrowser());
$("btn-welcome-browse")?.addEventListener("click", () => openMenuBrowser());
$("btn-close-menu").addEventListener("click", () => $("menu-modal").classList.add("hidden"));
$("mb-restaurant").addEventListener("change", (e) => loadMenuBrowserDishes(e.target.value));
$("mb-search").addEventListener("input", () => renderMenuBrowserDishes());
$("mb-diet-filters").querySelectorAll("[data-mb-filter]").forEach((btn) =>
  btn.addEventListener("click", () => {
    $("mb-diet-filters").querySelectorAll("[data-mb-filter]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.menuBrowser.dietFilter = btn.dataset.mbFilter;
    renderMenuBrowserDishes();
  })
);

$("dp-file-input").addEventListener("change", async (e) => {
  const file = e.target.files?.[0];
  if (!file) return;
  try {
    const dataUrl = await compressAvatarToDataUrl(file);
    const updated = await apiFetch("/api/auth/profile", {
      method: "PUT",
      body: JSON.stringify({ avatar_url: dataUrl }),
    });
    state.user = updated;
    syncAccountMenu();
    toast("ok", "Profile photo updated!");
  } catch (err) {
    toast("error", err.message);
  } finally {
    e.target.value = "";
  }
});

$("btn-remove-dp").addEventListener("click", async () => {
  try {
    const updated = await apiFetch("/api/auth/profile", {
      method: "PUT",
      body: JSON.stringify({ avatar_url: "" }),
    });
    state.user = updated;
    syncAccountMenu();
    toast("info", "Profile photo removed.");
  } catch (err) {
    toast("error", err.message);
  }
});

$("btn-open-group").addEventListener("click", () => {
  $("group-modal").classList.remove("hidden");
  loadGroupModal();
});
$("btn-close-group").addEventListener("click", () => $("group-modal").classList.add("hidden"));
$("gc-saved-group").addEventListener("change", (e) => applySavedGroupPreset(e.target.value));
$("gc-rest-search").addEventListener("input", (e) => renderGroupRestaurantOptions(e.target.value));

$("group-create-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const mb = $("gc-member-budget").value.trim();
  const pb = $("gc-party-budget").value.trim();
  const mi = $("gc-max-items").value.trim();
  const sg = $("gc-saved-group").value.trim();
  try {
    const grp = await apiFetch("/api/group-orders", {
      method: "POST",
      body: JSON.stringify({
        title: $("gc-title").value.trim() || "Group Order",
        restaurant_id: $("gc-restaurant").value,
        payment_mode: $("gc-pay-mode").value,
        member_budget: mb ? Number(mb) : null,
        party_budget: pb ? Number(pb) : null,
        max_items_per_member: mi ? Number(mi) : null,
        saved_group_id: sg || null,
      }),
    });
    const fullUrl = `${window.location.origin}${grp.share_path}`;
    const extra = grp.members?.length ? ` (${grp.members.length} saved member(s) pre-loaded!)` : "";
    showStatus("gc-status", "ok", `Group ${grp.share_code} created${extra} Share link: ${fullUrl}`);
    toast("ok", `Group ${grp.share_code} created!`);
    loadGroupModal();
  } catch (err) {
    showStatus("gc-status", "error", err.message);
  }
});

// Account Avatar Dropdown bindings
$("btn-account-menu").addEventListener("click", (e) => {
  e.stopPropagation();
  const dd = $("account-dropdown");
  const open = dd.classList.contains("hidden");
  dd.classList.toggle("hidden", !open);
  $("btn-account-menu").setAttribute("aria-expanded", String(open));
});
$("menu-profile-overview").addEventListener("click", () => openProfileModal("overview"));
$("menu-orders-chats").addEventListener("click", () => openProfileModal("orders", "orders"));
$("menu-prefs").addEventListener("click", () => openProfileModal("prefs"));
$("menu-saved-groups").addEventListener("click", () => openProfileModal("groups"));
$("menu-address-mcp").addEventListener("click", () => openProfileModal("address"));
$("menu-account-sec").addEventListener("click", () => openProfileModal("account"));
$("menu-theme-toggle").addEventListener("click", () => toggleTheme());
$("menu-sound-toggle").addEventListener("click", () => toggleOrderSound());
$("menu-devtrace-toggle").addEventListener("click", () => toggleDevTrace());
$("acc-theme-btn").addEventListener("click", () => toggleTheme());
$("acc-sound-btn").addEventListener("click", () => toggleOrderSound());
$("rail-logout-btn").addEventListener("click", () => $("btn-logout").click());
document.querySelectorAll("[data-accent-pick]").forEach((btn) =>
  btn.addEventListener("click", () => {
    applyAccent(btn.dataset.accentPick);
    toast("info", `Accent updated to ${btn.textContent.trim()}.`, 1800);
  })
);

document.addEventListener("click", (e) => {
  if (!e.target.closest(".account-menu")) closeAccountDropdown();
});

$("memory-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const txt = $("memory-input").value.trim();
  if (!txt) return;
  try {
    await apiFetch("/api/memories", {
      method: "POST",
      body: JSON.stringify({ memory_text: txt, category: $("memory-cat").value }),
    });
    $("memory-input").value = "";
    toast("ok", "Saved to Genie memory.", 2000);
    openProfileTab("prefs");
  } catch (err) {
    toast("error", err.message);
  }
});

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const data = await apiFetch("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email: $("login-email").value.trim(), password: $("login-password").value }),
    });
    state.token = data.token;
    localStorage.setItem("twiggy_token", state.token);
    await loadAppData();
  } catch (err) {
    showAuth(err.message);
  }
});

$("register-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const budgetVal = $("reg-budget").value.trim();
  const latVal = $("reg-lat").value.trim();
  const lngVal = $("reg-lng").value.trim();
  try {
    const data = await apiFetch("/api/auth/register", {
      method: "POST",
      body: JSON.stringify({
        email: $("reg-email").value.trim(),
        password: $("reg-password").value,
        city: $("reg-city").value,
        diet: $("reg-diet").value,
        address_label: $("reg-label").value,
        house_flat: $("reg-house").value.trim(),
        street: $("reg-street").value.trim(),
        area: $("reg-area").value.trim(),
        landmark: $("reg-landmark").value.trim(),
        pincode: $("reg-pincode").value.trim(),
        lat: latVal ? Number(latVal) : null,
        lng: lngVal ? Number(lngVal) : null,
        allergens: getAllergenChecks("reg-allergens"),
        default_budget: budgetVal ? Number(budgetVal) : null,
        phone: $("reg-phone").value.trim(),
      }),
    });
    state.token = data.token;
    localStorage.setItem("twiggy_token", state.token);
    await loadAppData();
  } catch (err) {
    showAuth(err.message);
  }
});

$("chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = $("chat-input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  sendChatMessage(text);
});

$("chat-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("chat-form").requestSubmit();
  }
});

document.querySelectorAll(".starter-pill").forEach((pill) => {
  pill.addEventListener("click", () => sendChatMessage(pill.dataset.prompt));
});

$("btn-clear-cart").addEventListener("click", async () => {
  const ok = await askConfirm({ title: "Clear your cart?", message: "Remove all items from your active cart?", confirmText: "Clear Cart", danger: true });
  if (!ok) return;
  try {
    const empty = await apiFetch("/api/cart", { method: "DELETE" });
    renderCart(empty);
    toast("info", "Cart cleared.", 1800);
  } catch (err) {
    toast("error", err.message);
  }
});

$("btn-new-chat").addEventListener("click", () => {
  state.sessionId = "";
  localStorage.removeItem("twiggy_session");
  renderSavedWelcomeCard();
  toast("info", "Started a fresh chat.", 1800);
});

$("btn-logout").addEventListener("click", () => {
  stopLiveVoice();
  closeAccountDropdown();
  if (state.orderStreamAbort) state.orderStreamAbort.abort();
  state.token = "";
  state.user = null;
  state.sessionId = "";
  state.activeOrderId = null;
  state.lastOrderStatus = null;
  state.favoriteIds.clear();
  state.promptedReviewFor.clear();
  state.announcedStatuses.clear();
  localStorage.removeItem("twiggy_token");
  localStorage.removeItem("twiggy_session");
  localStorage.removeItem("twiggy_active_checkout_id");
  localStorage.removeItem("twiggy_checkout_step");
  showAuth();
});

for (const k of ["overview", "orders", "txns", "activity", "prefs", "groups", "address", "account"]) {
  $(`ptab-${k}`)?.addEventListener("click", () => openProfileTab(k));
}
$("menu-transactions")?.addEventListener("click", () => openProfileModal("txns"));
$("subtab-orders")?.addEventListener("click", () => switchOrdersSubTab("orders"));
$("subtab-chats")?.addEventListener("click", () => switchOrdersSubTab("chats"));
$("subtab-groups")?.addEventListener("click", () => switchOrdersSubTab("groups"));
$("subtab-reviews")?.addEventListener("click", () => switchOrdersSubTab("reviews"));

$("rest-pref-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await apiFetch("/api/preferences/restaurants", {
      method: "POST",
      body: JSON.stringify({
        restaurant_id: $("rp-restaurant").value,
        sentiment: $("rp-sentiment").value,
        note: $("rp-note").value.trim(),
      }),
    });
    $("rp-note").value = "";
    toast("ok", "Restaurant preference saved.", 2000);
    openProfileTab("prefs");
  } catch (err) {
    toast("error", err.message);
  }
});

$("saved-group-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const mb = $("sg-member-budget").value.trim();
  const pb = $("sg-party-budget").value.trim();
  const mi = $("sg-max-items").value.trim();
  try {
    await apiFetch("/api/saved-groups", {
      method: "POST",
      body: JSON.stringify({
        name: $("sg-name").value.trim(),
        default_payment_mode: $("sg-pay-mode").value,
        default_member_budget: mb ? Number(mb) : null,
        default_party_budget: pb ? Number(pb) : null,
        default_max_items: mi ? Number(mi) : null,
      }),
    });
    $("sg-name").value = "";
    $("sg-member-budget").value = "";
    $("sg-party-budget").value = "";
    $("sg-max-items").value = "";
    showStatus("sg-status", "ok", "Saved group created! Add members below.");
    toast("ok", "Saved group created!", 2000);
    openProfileTab("groups");
  } catch (err) {
    showStatus("sg-status", "error", err.message);
  }
});

$("btn-close-profile").addEventListener("click", () => $("profile-modal").classList.add("hidden"));

$("profile-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const budgetVal = $("prof-budget").value.trim();
  const latVal = $("prof-lat").value.trim();
  const lngVal = $("prof-lng").value.trim();
  try {
    const updated = await apiFetch("/api/auth/profile", {
      method: "PUT",
      body: JSON.stringify({
        address_label: $("prof-label").value,
        city: $("prof-city").value,
        diet: $("prof-diet").value,
        house_flat: $("prof-house").value.trim(),
        street: $("prof-street").value.trim(),
        area: $("prof-area").value.trim(),
        landmark: $("prof-landmark").value.trim(),
        pincode: $("prof-pincode").value.trim(),
        address: $("prof-address").value.trim(),
        lat: latVal ? Number(latVal) : null,
        lng: lngVal ? Number(lngVal) : null,
        allergens: getAllergenChecks("prof-allergens"),
        default_budget: budgetVal ? Number(budgetVal) : null,
        phone: $("prof-phone").value.trim(),
      }),
    });
    state.user = updated;
    renderProfileChips();
    syncAccountMenu();
    toast("ok", "Profile updated.", 2000);
    try {
      const [nearby, cart] = await Promise.all([
        apiFetch(`/api/location/nearby-check?lat=${encodeURIComponent(updated.profile.lat)}&lng=${encodeURIComponent(updated.profile.lng)}`),
        apiFetch("/api/cart"),
      ]);
      renderCart(cart);
      if (nearby.is_deliverable_area) {
        showStatus("profile-status", "ok", `Saved! ${nearby.deliverable_open_restaurants} open restaurant(s) within ${nearby.max_delivery_km} km of your address.`);
      } else {
        showStatus("profile-status", "warn", `Saved, but 0 open restaurants are within ${nearby.max_delivery_km} km — out-of-range orders will be blocked.`);
      }
    } catch (_) {
      showStatus("profile-status", "ok", "Profile saved.");
    }
  } catch (err) {
    showStatus("profile-status", "error", err.message);
  }
});

$("btn-toggle-token").addEventListener("click", () => {
  const input = $("mcp-token-display");
  const show = input.type === "password";
  input.type = show ? "text" : "password";
  $("btn-toggle-token").textContent = show ? "Hide" : "Show";
});

$("btn-copy-token").addEventListener("click", () => copyTextSafe(state.token, "Access token copied!"));

$("change-password-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const cur = $("pw-current").value;
  const nw = $("pw-new").value;
  const cf = $("pw-confirm").value;
  if (nw !== cf) {
    showStatus("pw-status", "error", "New passwords do not match.");
    return;
  }
  try {
    await apiFetch("/api/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password: cur, new_password: nw }),
    });
    $("change-password-form").reset();
    showStatus("pw-status", "ok", "Password updated successfully.");
    toast("ok", "Password updated!");
  } catch (err) {
    showStatus("pw-status", "error", err.message);
  }
});

$("delete-account-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const pw = $("del-password").value;
  const txt = $("del-confirm").value.trim();
  const ok = await askConfirm({
    title: "Delete account permanently?",
    message: "All your orders, chats, saved groups, likes, and profile data will be permanently erased.",
    confirmText: "Yes, Delete My Account",
    danger: true,
  });
  if (!ok) return;
  try {
    await apiFetch("/api/auth/account", {
      method: "DELETE",
      body: JSON.stringify({ password: pw, confirm_text: txt }),
    });
    $("delete-account-form").reset();
    $("profile-modal").classList.add("hidden");
    $("btn-logout").click();
    toast("info", "Account deleted.");
  } catch (err) {
    showStatus("del-status", "error", err.message);
  }
});

// Dismiss any modal/dropdown cleanly on backdrop click or Escape key.
document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop && backdrop.id !== "confirm-modal") backdrop.classList.add("hidden");
  });
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    closeAccountDropdown();
    document.querySelectorAll(".modal-backdrop").forEach((b) => {
      if (b.id !== "confirm-modal") b.classList.add("hidden");
    });
  }
});

(async function init() {
  applyTheme(state.theme);
  syncSoundUi();
  updateVoiceButtons();
  if (!state.token) {
    showAuth();
    return;
  }
  try {
    await loadAppData();
    if (window.TwiggyCheckout?.onAppReady) await window.TwiggyCheckout.onAppReady();
  } catch (_) {
    localStorage.removeItem("twiggy_token");
    state.token = "";
    showAuth("Session expired. Please log in again.");
  }
})();
