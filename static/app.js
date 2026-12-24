// ---------------------------------------------------------------------------
// 1. DOM ELEMENT REFERENCES
// ---------------------------------------------------------------------------
const chatPane = document.getElementById("chat-pane");
const chatBox = document.getElementById("chat-box");
const chatForm = document.getElementById("chat-form");
const userInput = document.getElementById("user-input");
const sendBtn = document.getElementById("send-btn");
const micBtn = document.getElementById("mic-btn");
const statusText = document.getElementById("status");
const statusOrb = document.getElementById("status-orb");
const voiceStatus = document.getElementById("voice-status");
const characterTitle = document.getElementById("character-title");

const micMeterContainer = document.getElementById("mic-meter-container");
const micMeterFill = document.getElementById("mic-meter-fill");

// Sidebar & Settings
const sidebarToggleBtn = document.getElementById("sidebar-toggle-btn");
const sidebarCloseBtn = document.getElementById("sidebar-close-btn");
const sidebarBackdrop = document.getElementById("sidebar-backdrop");
const leftSidebar = document.getElementById("left-sidebar");
const activeModelNameEl = document.getElementById("active-model-name");

const exportChatBtn = document.getElementById("export-chat-btn");
const importChatBtn = document.getElementById("import-chat-btn");
const importChatInput = document.getElementById("import-chat-input");
const resetChatBtn = document.getElementById("reset-chat-btn");
const themeToggleBtn = document.getElementById("theme-toggle-btn");
const themeToggleLabel = document.getElementById("theme-toggle-label");
const ttsLangToggleBtn = document.getElementById("tts-lang-toggle-btn");
const ttsLangToggleLabel = document.getElementById("tts-lang-toggle-label");

// Compact Stage Popovers
const expToggleBtn = document.getElementById("exp-toggle-btn");
const stageSettingsBtn = document.getElementById("stage-settings-btn");
const expPopover = document.getElementById("expression-popover");
const stageSettingsPopover = document.getElementById("stage-settings-popover");

// Mobile Portrait Floating Dock
const mobileVoiceDock = document.getElementById("mobile-voice-dock");
const mobileMicBtn = document.getElementById("mobile-mic-btn");
const mobileChatToggleBtn = document.getElementById("mobile-chat-toggle-btn");
const mobileChatCloseBtn = document.getElementById("mobile-chat-close-btn");
const floatingChatBubble = document.getElementById("floating-chat-bubble");
const floatingBubbleRole = document.getElementById("floating-bubble-role");
const floatingBubbleText = document.getElementById("floating-bubble-text");
const mobileListeningPill = document.getElementById("mobile-listening-pill");
const mobileStatusLabel = document.getElementById("mobile-status-label");
const mobileMicMeterFill = document.getElementById("mobile-mic-meter-fill");

// ---------------------------------------------------------------------------
// 2. APPLICATION STATE
// ---------------------------------------------------------------------------
let activeCharacterName = "Hana";
let activeTtsLang = "ja";
let ttsLanguageKeys = ["ja", "en"];
let ttsLanguageLabels = { ja: "Japanese", en: "English" };
let isProcessing = false;
let isChangingTtsLang = false;
let isSessionMutationPending = false;
let isRecording = false;
let isSpeaking = false;
let chatRequestVersion = 0;
let activeChatController = null;
const CHAT_TIMEOUT_MS = 65000; // Covers backend 45s LLM + 15s TTS + small network buffer

function abortPendingChat() {
  if (activeChatController) {
    activeChatController.abort();
    activeChatController = null;
  }
}

let currentAudioSource = null;
let audioPlayToken = 0; // Cancels in-flight decodeAudioData() after stop/reset/delete
const utf8Decoder = new TextDecoder(); // Reused across binary chat replies
let lastSpokenMsgEl = null; // Lets delete stop audio if the active reply is removed

let playbackAudioCtx = null;
let playbackAnalyser = null;
let playbackTimeData = null;

// ---------------------------------------------------------------------------
// 3. THEME TOGGLE (DARK BLUE FRUTIGER AERO)
// ---------------------------------------------------------------------------
const THEME_STORAGE_KEY = "aero_dark_mode";

function applyTheme(isDark) {
  document.body.classList.toggle("dark-mode", isDark);
  themeToggleLabel.textContent = isDark ? "Light Mode" : "Dark Mode";
  try {
    localStorage.setItem(THEME_STORAGE_KEY, isDark ? "1" : "0");
  } catch (_) {}
}

// Restore saved theme immediately on load
let savedDarkMode = false;
try {
  savedDarkMode = localStorage.getItem(THEME_STORAGE_KEY) === "1";
} catch (_) {}
applyTheme(savedDarkMode);

themeToggleBtn.addEventListener("click", () => {
  const nextIsDark = !document.body.classList.contains("dark-mode");
  applyTheme(nextIsDark);
});

function updateTtsLangButton(langKey) {
  activeTtsLang = langKey;
  const label = ttsLanguageLabels[langKey] || langKey.toUpperCase();
  ttsLangToggleLabel.textContent = `Voice: ${label}`;
}

ttsLangToggleBtn.addEventListener("click", async () => {
  // Block switching mid-dictation or mid-reply so spoken turns are never swallowed
  if (
    isProcessing ||
    isChangingTtsLang ||
    isSessionMutationPending ||
    isRecording ||
    isStartingMic ||
    !ttsLanguageKeys.length
  )
    return;
  const idx = ttsLanguageKeys.indexOf(activeTtsLang);
  const nextLang = ttsLanguageKeys[(idx + 1) % ttsLanguageKeys.length];

  isChangingTtsLang = true;
  ttsLangToggleBtn.disabled = true;
  micBtn.disabled = true;
  mobileMicBtn.disabled = true;
  closeFlushingSocket(); // Drop any stale flush from the previous language
  stopCurrentAudio();
  try {
    const res = await fetch("/api/tts-language", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ language: nextLang }),
    });
    const data = await res.json();
    if (!res.ok)
      throw new Error(data.detail || "Failed to switch voice language.");

    updateTtsLangButton(data.language);
    live2d.showReactionBadge(`Voice: ${data.label}`);
  } catch (err) {
    alert("Language switch failed: " + err.message);
  } finally {
    isChangingTtsLang = false;
    const lock = isProcessing || isSessionMutationPending;
    micBtn.disabled = lock;
    mobileMicBtn.disabled = lock;
    ttsLangToggleBtn.disabled = lock || isRecording || isStartingMic;
  }
});

// ---------------------------------------------------------------------------
// 4. COLLAPSIBLE SIDEBAR, STAGE POPOVERS & MOBILE CHAT SHEET
// ---------------------------------------------------------------------------
function setSidebarOpen(open) {
  leftSidebar.classList.toggle("open", open);
  sidebarBackdrop.classList.toggle("hidden", !open);
  sidebarToggleBtn.setAttribute("aria-expanded", String(open));
}

sidebarToggleBtn.addEventListener("click", () => {
  setSidebarOpen(!leftSidebar.classList.contains("open"));
});
sidebarCloseBtn.addEventListener("click", () => setSidebarOpen(false));
sidebarBackdrop.addEventListener("click", () => setSidebarOpen(false));

function closeStagePopovers() {
  expPopover.classList.add("hidden");
  stageSettingsPopover.classList.add("hidden");
  expToggleBtn.classList.remove("active");
  stageSettingsBtn.classList.remove("active");
  expToggleBtn.setAttribute("aria-expanded", "false");
  stageSettingsBtn.setAttribute("aria-expanded", "false");
}

expToggleBtn.addEventListener("click", () => {
  const willOpen = expPopover.classList.contains("hidden");
  closeStagePopovers();
  if (willOpen) {
    expPopover.classList.remove("hidden");
    expToggleBtn.classList.add("active");
    expToggleBtn.setAttribute("aria-expanded", "true");
  }
});

stageSettingsBtn.addEventListener("click", () => {
  const willOpen = stageSettingsPopover.classList.contains("hidden");
  closeStagePopovers();
  if (willOpen) {
    stageSettingsPopover.classList.remove("hidden");
    stageSettingsBtn.classList.add("active");
    stageSettingsBtn.setAttribute("aria-expanded", "true");
  }
});

// Mobile Chat Sheet (starts collapsed)
function setMobileChatOpen(open) {
  chatPane.classList.toggle("mobile-open", open);
  mobileVoiceDock.classList.toggle("chat-open", open);
}

mobileChatToggleBtn.addEventListener("click", () => setMobileChatOpen(true));
mobileChatCloseBtn.addEventListener("click", () => setMobileChatOpen(false));
floatingChatBubble.addEventListener("click", () => setMobileChatOpen(true));

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    setSidebarOpen(false);
    closeStagePopovers();
  }
});

// ---------------------------------------------------------------------------
// 5. UI HELPERS (CHAT BUBBLES, FLOATING MOBILE SUBTITLE, LOCK STATE)
// ---------------------------------------------------------------------------
function updateFloatingBubble(text, sender) {
  if (!text) {
    floatingChatBubble.classList.add("hidden");
    return;
  }
  floatingChatBubble.classList.toggle("user", sender === "user");
  floatingBubbleRole.textContent =
    sender === "user" ? "You" : activeCharacterName;
  floatingBubbleText.textContent = text;
  floatingChatBubble.classList.remove("hidden");
}

function appendMessage(text, sender, updateFloating = true, msgId = null) {
  const msgDiv = document.createElement("div");
  msgDiv.classList.add("message", sender === "user" ? "user-msg" : "ai-msg");
  if (msgId) msgDiv.dataset.msgId = msgId;

  const textSpan = document.createElement("span");
  textSpan.className = "message-text";
  textSpan.textContent = text;

  const delBtn = document.createElement("button");
  delBtn.type = "button";
  delBtn.className = "msg-delete-btn";
  delBtn.title = msgId ? "Delete message" : "Dismiss message";
  delBtn.setAttribute("aria-label", delBtn.title);
  delBtn.textContent = "×";

  msgDiv.appendChild(textSpan);
  msgDiv.appendChild(delBtn);
  chatBox.appendChild(msgDiv);
  chatBox.scrollTop = chatBox.scrollHeight;

  if (updateFloating) {
    updateFloatingBubble(text, sender);
  }
  return msgDiv;
}

function syncLatestSubtitleFromDom() {
  const bubbles = chatBox.querySelectorAll(".message");
  if (bubbles.length === 0) {
    updateFloatingBubble("", "ai");
    if (window.updateCallSubtitle) {
      window.updateCallSubtitle("Tap the mic to start talking.", "assistant");
    }
    return;
  }
  const lastEl = bubbles[bubbles.length - 1];
  const textEl = lastEl.querySelector(".message-text");
  const text = (textEl ? textEl.textContent : lastEl.textContent).trim();
  const isUser = lastEl.classList.contains("user-msg");
  updateFloatingBubble(text, isUser ? "user" : "ai");
  if (window.updateCallSubtitle) {
    window.updateCallSubtitle(text, isUser ? "user" : "assistant");
  }
}

chatBox.addEventListener("click", async (e) => {
  const delBtn = e.target.closest(".msg-delete-btn");
  if (!delBtn) return;
  const msgEl = delBtn.closest(".message");
  if (!msgEl) return;
  if (isProcessing || isChangingTtsLang || isSessionMutationPending) return;

  const msgId = msgEl.dataset.msgId;
  const promptText = msgId
    ? "Delete this message from the chat and AI context?"
    : "Dismiss this message?";
  if (!confirm(promptText)) return;

  // Local-only bubbles (welcome / errors) never touch the server
  if (!msgId) {
    msgEl.remove();
    syncLatestSubtitleFromDom();
    return;
  }

  isSessionMutationPending = true;
  setUIState(isProcessing, isProcessing ? statusText.textContent : "Online");
  try {
    const res = await fetch(`/api/chat/messages/${encodeURIComponent(msgId)}`, {
      method: "DELETE",
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Could not delete message.");

    if (msgEl === lastSpokenMsgEl) {
      stopCurrentAudio();
      lastSpokenMsgEl = null;
    }
    msgEl.remove();
    syncLatestSubtitleFromDom();
    live2d.showReactionBadge("Message deleted");
  } catch (err) {
    alert("Delete failed: " + err.message);
  } finally {
    isSessionMutationPending = false;
    setUIState(isProcessing, isProcessing ? statusText.textContent : "Online");
  }
});

function setUIState(locked, statusLabel) {
  isProcessing = locked;
  userInput.disabled = locked || isSessionMutationPending;
  sendBtn.disabled = locked || isSessionMutationPending;
  const micLocked = locked || isSessionMutationPending || isChangingTtsLang;
  micBtn.disabled = micLocked;
  mobileMicBtn.disabled = micLocked;
  ttsLangToggleBtn.disabled = micLocked || isRecording || isStartingMic;
  statusText.textContent = statusLabel;
  statusOrb.classList.toggle("busy", locked);

  // Keep mobile status pill visible while thinking
  if (locked) {
    mobileStatusLabel.textContent = statusLabel;
    mobileMicMeterFill.style.width = "35%";
    mobileListeningPill.classList.remove("hidden");
  } else if (!isRecording) {
    mobileListeningPill.classList.add("hidden");
  }
}

function setMicMeterPercent(pct) {
  const clamped = `${Math.min(100, Math.max(8, pct))}%`;
  micMeterFill.style.width = clamped;
  mobileMicMeterFill.style.width = clamped;
}

// ---------------------------------------------------------------------------
// 6. WEB AUDIO ANALYSER & ZERO-LEAK PLAYBACK ENGINE
// ---------------------------------------------------------------------------
function ensurePlaybackAnalyser() {
  if (!playbackAudioCtx) {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    playbackAudioCtx = new AudioCtx();
    playbackAnalyser = playbackAudioCtx.createAnalyser();
    playbackAnalyser.fftSize = 256;
    playbackAnalyser.smoothingTimeConstant = 0.4;
    playbackAnalyser.connect(playbackAudioCtx.destination);
    playbackTimeData = new Uint8Array(playbackAnalyser.fftSize);
  }
  if (playbackAudioCtx.state === "suspended") {
    playbackAudioCtx.resume().catch(() => {});
  }
}

function getLiveSpeechAmplitude() {
  if (!isSpeaking || !playbackAnalyser || !playbackTimeData) {
    return 0.0;
  }
  playbackAnalyser.getByteTimeDomainData(playbackTimeData);

  let sumSquares = 0;
  for (let i = 0; i < playbackTimeData.length; i++) {
    const normalized = (playbackTimeData[i] - 128) / 128;
    sumSquares += normalized * normalized;
  }
  const rms = Math.sqrt(sumSquares / playbackTimeData.length);
  return Math.min(1.0, Math.max(0.0, rms * 5.2));
}

function stopCurrentAudio() {
  audioPlayToken++; // Invalidate any pending async decodeAudioData()
  const interrupted = Boolean(isSpeaking || currentAudioSource);
  isSpeaking = false;
  lastSpokenMsgEl = null;

  if (currentAudioSource) {
    const src = currentAudioSource;
    currentAudioSource = null;
    src.onended = null;
    try {
      src.stop(0);
    } catch (_) {}
    try {
      src.disconnect();
    } catch (_) {}
  }

  voiceStatus.textContent = "Voice Ready";
  if (interrupted) {
    live2d.cancelExpressionReset();
    live2d.scheduleExpressionReset(3000);
  }
}

async function playBinaryAudio(arrayBuffer) {
  if (!arrayBuffer || arrayBuffer.byteLength === 0) return;
  stopCurrentAudio();
  live2d.cancelExpressionReset();
  const myToken = audioPlayToken;

  try {
    ensurePlaybackAnalyser();
    // Decodes WAV or MP3 directly off raw bytes (zero base64 / Blob URL allocation)
    const decodedBuffer = await playbackAudioCtx.decodeAudioData(arrayBuffer);
    if (myToken !== audioPlayToken) return;

    // Brief non-hanging resume check in case mobile Firefox kept the context suspended
    if (playbackAudioCtx.state === "suspended") {
      await Promise.race([
        playbackAudioCtx.resume().catch(() => {}),
        new Promise((resolve) => setTimeout(resolve, 250)),
      ]);
      if (myToken !== audioPlayToken) return;
    }
    if (playbackAudioCtx.state !== "running") {
      stopCurrentAudio();
      voiceStatus.textContent = "Audio Blocked";
      live2d.scheduleExpressionReset(3000);
      return;
    }

    const source = playbackAudioCtx.createBufferSource();
    source.buffer = decodedBuffer;
    source.connect(playbackAnalyser);
    source.onended = () => {
      // Only reset state if this node is still the active playback source
      if (currentAudioSource === source) {
        stopCurrentAudio();
        live2d.scheduleExpressionReset(3000);
      }
    };

    currentAudioSource = source;
    isSpeaking = true;
    voiceStatus.textContent = "Speaking...";
    live2d.cancelExpressionReset();
    source.start(0);
  } catch (error) {
    if (myToken !== audioPlayToken) return;
    console.error("[Audio Decode Error]", error);
    stopCurrentAudio();
    voiceStatus.textContent = "Audio Error";
    live2d.scheduleExpressionReset(3000);
  }
}

// ---------------------------------------------------------------------------
// 7. INITIALIZE MODULAR LIVE2D CONTROLLER
// ---------------------------------------------------------------------------
const live2d = new Live2DController({
  stageEl: document.getElementById("live2d-stage"),
  canvasEl: document.getElementById("live2d-canvas"),
  bgLayerEl: document.getElementById("stage-bg-layer"),
  overlayMsgEl: document.getElementById("stage-overlay-msg"),
  reactionBadgeEl: document.getElementById("reaction-badge"),
  expressionBarEl: document.getElementById("expression-bar"),
  scaleSliderEl: document.getElementById("scale-slider"),
  ySliderEl: document.getElementById("y-slider"),
  bgBtnEl: document.getElementById("bg-btn"),
  bgResetBtnEl: document.getElementById("bg-reset-btn"),
  bgFileInputEl: document.getElementById("bg-file-input"),
  getSpeechAmplitude: getLiveSpeechAmplitude,
  onModelInfoLoaded: (info) => {
    if (Array.isArray(info.tts_languages) && info.tts_languages.length > 0) {
      ttsLanguageKeys = info.tts_languages.map((item) => item.key);
      ttsLanguageLabels = Object.fromEntries(
        info.tts_languages.map((item) => [item.key, item.label])
      );
    }
    if (info.tts_language) {
      updateTtsLangButton(info.tts_language);
    }

    if (info.character_name) {
      activeCharacterName = info.character_name;
      characterTitle.textContent = info.character_name;
      document.title = `${info.character_name} — AI Companion`;
    }
    if (info.display_name) {
      activeModelNameEl.textContent = `${info.display_name} (${info.model_key})`;
    }
  },
});

live2d.init();

// ---------------------------------------------------------------------------
// 8. CHAT SEND, RESET, EXPORT & IMPORT
// ---------------------------------------------------------------------------
async function sendMessageToBackend(messageText) {
  const trimmed = messageText.trim();
  if (!trimmed || isProcessing || isChangingTtsLang || isSessionMutationPending)
    return;
  const requestVersion = ++chatRequestVersion;

  try {
    ensurePlaybackAnalyser(); // Warm up audio inside user flow (helps mobile Chrome/Safari)
  } catch (error) {
    console.warn("[Audio Context Unavailable]", error);
  }
  stopCurrentAudio();
  const userMsgEl = appendMessage(trimmed, "user");
  if (window.updateCallSubtitle) window.updateCallSubtitle(trimmed, "user");
  userInput.value = "";
  setUIState(true, "Thinking...");

  const controller = new AbortController();
  activeChatController = controller;
  let timedOut = false;
  const fetchTimer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, CHAT_TIMEOUT_MS);

  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: trimmed }),
      signal: controller.signal,
    });

    let data;
    let audioBytes = null;
    const contentType = (
      response.headers.get("content-type") || ""
    ).toLowerCase();

    if (!response.ok) {
      let detail = "Server error";
      if (contentType.includes("application/json")) {
        const errJson = await response.json().catch(() => null);
        if (errJson?.detail) detail = errJson.detail;
      } else {
        const errText = await response.text().catch(() => "");
        if (errText) detail = errText.slice(0, 200);
      }
      throw new Error(detail);
    }

    if (contentType.includes("application/octet-stream")) {
      const rawBuf = await response.arrayBuffer();
      if (rawBuf.byteLength < 4) {
        throw new Error("Incomplete binary chat response.");
      }
      const metaLen = new DataView(rawBuf).getUint32(0, false);
      if (4 + metaLen > rawBuf.byteLength) {
        throw new Error("Corrupted binary chat header.");
      }
      data = JSON.parse(utf8Decoder.decode(new Uint8Array(rawBuf, 4, metaLen)));
      if (rawBuf.byteLength > 4 + metaLen) {
        // slice() detaches cleanly from rawBuf so JSON bytes can be GC'd right after decode
        audioBytes = rawBuf.slice(4 + metaLen);
      }
    } else {
      data = await response.json();
    }

    if (data.stale) return; // Ignored because user reset or imported mid-reply

    if (userMsgEl && data.user_msg_id) {
      userMsgEl.dataset.msgId = data.user_msg_id;
    }
    const aiMsgEl = appendMessage(
      data.reply,
      "ai",
      true,
      data.reply_msg_id || null
    );

    if (window.updateCallSubtitle)
      window.updateCallSubtitle(data.reply, "assistant");

    const hasAudio = Boolean(audioBytes && audioBytes.byteLength > 0);
    if (data.expression) {
      const fallbackDelay = hasAudio ? 0 : 3000;
      live2d.setExpression(data.expression, fallbackDelay);
    }
    if (hasAudio) {
      playBinaryAudio(audioBytes);
      lastSpokenMsgEl = aiMsgEl; // Set after playBinaryAudio's internal stopCurrentAudio()
    }
  } catch (error) {
    // Ignore errors from requests superseded by Reset or Import
    if (requestVersion !== chatRequestVersion) return;
    const errMsg = timedOut
      ? "Error: Request timed out. Please try again."
      : "Error: " + error.message;
    appendMessage(errMsg, "ai");
    if (window.updateCallSubtitle)
      window.updateCallSubtitle(errMsg, "assistant");
  } finally {
    clearTimeout(fetchTimer);
    if (requestVersion === chatRequestVersion) {
      activeChatController = null;
      setUIState(false, "Online");
      if (window.innerWidth > 820) userInput.focus();
    }
  }
}

chatForm.addEventListener("submit", (e) => {
  e.preventDefault();
  if (isRecording) stopMicStream(false);
  sendMessageToBackend(userInput.value);
});

// --- RESET CHAT (uses standard confirm() dialog) ---
resetChatBtn.addEventListener("click", async () => {
  if (isSessionMutationPending) return;
  const approved = confirm(
    "Reset this chat session and start fresh? Unsaved messages will be lost."
  );
  if (!approved) return;

  isSessionMutationPending = true;
  if (isRecording) stopMicStream(false);
  stopCurrentAudio();

  try {
    const res = await fetch("/api/chat/reset", { method: "POST" });
    if (!res.ok) throw new Error("Failed to reset chat on server.");

    chatRequestVersion++;
    abortPendingChat();
    lastSpokenMsgEl = null;
    chatBox.innerHTML = "";
    appendMessage(
      "Chat cleared! Let's start fresh—what's on your mind?",
      "ai",
      false
    );
    updateFloatingBubble("", "ai");
    live2d.setExpression("Neutral");
    setUIState(false, "Online");
    setSidebarOpen(false);
  } catch (err) {
    alert("Could not reset chat: " + err.message);
  } finally {
    isSessionMutationPending = false;
    setUIState(isProcessing, isProcessing ? statusText.textContent : "Online");
  }
});

// --- EXPORT CHAT (.txt download) ---
exportChatBtn.addEventListener("click", async () => {
  try {
    const res = await fetch("/api/chat/export");
    if (!res.ok) throw new Error("Failed to export chat.");

    const blob = await res.blob();
    const disposition = res.headers.get("Content-Disposition") || "";
    const match = disposition.match(/filename="?([^"]+)"?/);
    const filename = match ? match[1] : "chat_export.txt";

    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (err) {
    alert("Export failed: " + err.message);
  }
});

// --- IMPORT CHAT (.txt restore into Gemini memory + UI) ---
importChatBtn.addEventListener("click", () => {
  importChatInput.value = "";
  importChatInput.click();
});

importChatInput.addEventListener("change", async () => {
  const file = importChatInput.files?.[0];
  if (!file || isSessionMutationPending) return;

  isSessionMutationPending = true;
  if (isRecording) stopMicStream(false);
  stopCurrentAudio();

  try {
    const textContent = await file.text();
    const res = await fetch("/api/chat/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content: textContent }),
    });

    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Could not import chat.");

    chatRequestVersion++;
    lastSpokenMsgEl = null;
    chatBox.innerHTML = "";
    const restored = data.messages || [];
    restored.forEach((m) => {
      const sender = m.role === "user" ? "user" : "ai";
      appendMessage(m.text, sender, false, m.id || null);
    });

    if (restored.length > 0) {
      const last = restored[restored.length - 1];
      updateFloatingBubble(last.text, last.role === "user" ? "user" : "ai");
      if (last.role === "model" && last.expression) {
        live2d.setExpression(last.expression);
      }
    }

    setUIState(false, "Online");
    setSidebarOpen(false);
    live2d.showReactionBadge(`Loaded ${data.count} messages`);
  } catch (err) {
    alert("Import failed: " + err.message);
  } finally {
    isSessionMutationPending = false;
    setUIState(isProcessing, isProcessing ? statusText.textContent : "Online");
  }
});

// ---------------------------------------------------------------------------
// 9. UNIVERSAL 16kHz WEBSOCKET MICROPHONE (SenseVoiceSmall + Silero VAD)
// ---------------------------------------------------------------------------
let sttSocket = null;
let flushingSocket = null;
let flushCloseTimer = null;
const STT_FLUSH_TIMEOUT_MS = 4000; // Fallback cap if backend never sends "flushed"

function closeFlushingSocket(targetSocket = flushingSocket) {
  if (!targetSocket) return;
  if (targetSocket === flushingSocket) {
    flushingSocket = null;
    if (flushCloseTimer !== null) {
      clearTimeout(flushCloseTimer);
      flushCloseTimer = null;
    }
  }
  if (targetSocket.readyState < WebSocket.CLOSING) {
    targetSocket.close();
  }
}

let isStartingMic = false;
let micAudioCtx = null;
let micMediaStream = null;
let micSourceNode = null;
let micProcessorNode = null;

function downsampleTo16kHz(float32Buffer, inputSampleRate) {
  if (inputSampleRate === 16000) return float32Buffer;

  const ratio = inputSampleRate / 16000;
  const outputLength = Math.round(float32Buffer.length / ratio);
  const result = new Float32Array(outputLength);

  let offsetResult = 0;
  let offsetBuffer = 0;
  while (offsetResult < result.length) {
    const nextOffsetBuffer = Math.round((offsetResult + 1) * ratio);
    let sum = 0;
    let count = 0;
    for (
      let i = offsetBuffer;
      i < nextOffsetBuffer && i < float32Buffer.length;
      i++
    ) {
      sum += float32Buffer[i];
      count++;
    }
    result[offsetResult] = count > 0 ? sum / count : 0;
    offsetResult++;
    offsetBuffer = nextOffsetBuffer;
  }
  return result;
}

function stopMicStream(flushRemaining = false) {
  isRecording = false;
  micBtn.classList.remove("recording");
  mobileMicBtn.classList.remove("recording");
  setMicMeterPercent(8);
  micMeterContainer.classList.add("hidden");
  if (!isProcessing) mobileListeningPill.classList.add("hidden");
  userInput.placeholder = "Type or click the mic to talk...";
  ttsLangToggleBtn.disabled =
    isProcessing || isChangingTtsLang || isSessionMutationPending;

  if (micProcessorNode) {
    micProcessorNode.disconnect();
    micProcessorNode.onaudioprocess = null;
    micProcessorNode = null;
  }
  if (micSourceNode) {
    micSourceNode.disconnect();
    micSourceNode = null;
  }
  if (micAudioCtx) {
    micAudioCtx.close().catch(() => {});
    micAudioCtx = null;
  }
  if (micMediaStream) {
    micMediaStream.getTracks().forEach((track) => track.stop());
    micMediaStream = null;
  }

  if (flushRemaining && sttSocket && sttSocket.readyState === WebSocket.OPEN) {
    closeFlushingSocket(); // Ensure only one flushing socket ever lives at a time
    const socketToFlush = sttSocket;
    sttSocket = null;
    flushingSocket = socketToFlush;
    try {
      socketToFlush.send("flush");
      // Waits for server {"type": "flushed"}; timer prevents leaked sockets on drop
      flushCloseTimer = setTimeout(() => {
        closeFlushingSocket(socketToFlush);
      }, STT_FLUSH_TIMEOUT_MS);
    } catch (error) {
      console.warn("[STT Flush Error]", error);
      closeFlushingSocket(socketToFlush);
    }
  } else {
    if (sttSocket) {
      const socketToClose = sttSocket;
      sttSocket = null; // Null before closing so onclose treats it as superseded
      if (socketToClose.readyState < WebSocket.CLOSING) {
        socketToClose.close();
      }
    }
    closeFlushingSocket();
  }

  if (!isProcessing) statusText.textContent = "Online";
}

async function startMicStream() {
  if (
    isProcessing ||
    isChangingTtsLang ||
    isSessionMutationPending ||
    isRecording ||
    isStartingMic
  )
    return;

  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    alert("Microphone access requires localhost or HTTPS in your browser.");
    return;
  }

  isStartingMic = true;
  ttsLangToggleBtn.disabled = true;
  closeFlushingSocket(); // Abandon any lingering flush before opening a new mic session

  try {
    ensurePlaybackAnalyser(); // Unlocks mobile audio playback on mic tap gesture
    stopCurrentAudio();

    const wsProtocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const socket = new WebSocket(
      `${wsProtocol}//${window.location.host}/ws/stt`
    );
    sttSocket = socket;
    socket.binaryType = "arraybuffer";

    socket.onmessage = (event) => {
      // Ignore late events from superseded sockets
      if (socket !== sttSocket && socket !== flushingSocket) return;
      try {
        const payload = JSON.parse(event.data);
        if (payload.type === "flushed") {
          closeFlushingSocket(socket);
          return;
        }
        if (payload.type === "final" && payload.text) {
          const spokenText = payload.text.trim();
          if (!spokenText) return;
          if (isProcessing || isChangingTtsLang || isSessionMutationPending) {
            closeFlushingSocket(socket);
            return;
          }
          userInput.value = spokenText;
          stopMicStream(false);
          sendMessageToBackend(spokenText);
        }
      } catch (err) {
        console.error("[STT Message Parse Error]", err);
      }
    };

    let socketOpened = false;
    await new Promise((resolve, reject) => {
      socket.onopen = () => {
        socketOpened = true;
        resolve();
      };
      socket.onerror = () => {
        if (!socketOpened) {
          reject(new Error("Speech recognition WebSocket failed to connect."));
        } else if (sttSocket === socket) {
          stopMicStream(false);
        } else if (flushingSocket === socket) {
          closeFlushingSocket(socket);
        }
      };
      socket.onclose = () => {
        if (!socketOpened) {
          reject(
            new Error("Speech recognition WebSocket closed before connecting.")
          );
        } else if (sttSocket === socket) {
          stopMicStream(false);
        } else if (flushingSocket === socket) {
          closeFlushingSocket(socket);
        }
      };
    });

    micMediaStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    if (sttSocket !== socket || socket.readyState !== WebSocket.OPEN) {
      throw new Error(
        "Speech recognition connection closed during microphone setup."
      );
    }

    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    micAudioCtx = new AudioCtx();
    if (micAudioCtx.state === "suspended") {
      await micAudioCtx.resume().catch(() => {});
    }
    micSourceNode = micAudioCtx.createMediaStreamSource(micMediaStream);
    micProcessorNode = micAudioCtx.createScriptProcessor(4096, 1, 1);

    micProcessorNode.onaudioprocess = (audioEvent) => {
      if (!isRecording || !sttSocket || sttSocket.readyState !== WebSocket.OPEN)
        return;

      const rawInput = audioEvent.inputBuffer.getChannelData(0);
      let sumSq = 0;
      for (let i = 0; i < rawInput.length; i++)
        sumSq += rawInput[i] * rawInput[i];
      const rms = Math.sqrt(sumSq / rawInput.length);
      setMicMeterPercent(Math.round(rms * 420));

      const pcm16k = downsampleTo16kHz(rawInput, micAudioCtx.sampleRate);
      try {
        sttSocket.send(pcm16k.buffer);
      } catch (error) {
        console.error("[STT Send Error]", error);
        stopMicStream(false);
      }
    };

    micSourceNode.connect(micProcessorNode);
    micProcessorNode.connect(micAudioCtx.destination);

    isRecording = true;
    micBtn.classList.add("recording");
    mobileMicBtn.classList.add("recording");
    statusText.textContent = "Listening...";
    mobileStatusLabel.textContent = "Listening...";
    userInput.placeholder = "Speak now... pauses auto-send";
    micMeterContainer.classList.remove("hidden");
    mobileListeningPill.classList.remove("hidden");
  } catch (err) {
    console.error("[Mic Stream Init Error]", err);
    stopMicStream(false);
    alert(
      "Could not start microphone stream. Check browser mic permissions and server console."
    );
  } finally {
    isStartingMic = false;
    ttsLangToggleBtn.disabled =
      isProcessing ||
      isChangingTtsLang ||
      isSessionMutationPending ||
      isRecording;
  }
}

function toggleMicrophone() {
  if (
    isProcessing ||
    isChangingTtsLang ||
    isSessionMutationPending ||
    isStartingMic
  )
    return;
  if (isRecording) {
    stopMicStream(true);
  } else {
    startMicStream();
  }
}

micBtn.addEventListener("click", toggleMicrophone);
mobileMicBtn.addEventListener("click", toggleMicrophone);
