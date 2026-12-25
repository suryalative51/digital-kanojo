/* ==========================================================================
   Project Digital Kanojo — Add-on Features:
     1. Time-of-Day Frutiger Aero Ambient Glow
     2. Core Memory Notebook (backed by memory.json via /api/memories)
     3. Distraction-Free Call Mode + Canvas Audio Visualizer
   Isolated in an IIFE so it never collides with variables in app.js.
   ========================================================================== */
(() => {
  "use strict";

  // ======================================================================
  // 1. TIME-OF-DAY AERO GLOW
  // ======================================================================
  const TIME_LABELS = {
    morning: "Morning",
    day: "Afternoon",
    evening: "Evening",
    night: "Night",
    late_night: "Late Night",
  };

  const timeGlowBtn = document.getElementById("time-glow-toggle-btn");
  const timeGlowLabel = document.getElementById("time-glow-toggle-label");
  const TIME_GLOW_STORAGE_KEY = "aero_time_glow";

  function loadTimeGlowPref() {
    try {
      return localStorage.getItem(TIME_GLOW_STORAGE_KEY) !== "off";
    } catch {
      return true;
    }
  }

  function saveTimeGlowPref(enabled) {
    try {
      localStorage.setItem(TIME_GLOW_STORAGE_KEY, enabled ? "on" : "off");
    } catch {
      // Ignore private-browsing storage errors
    }
  }

  let timeGlowEnabled = loadTimeGlowPref();

  function getLocalTimePeriod() {
    const hour = new Date().getHours();
    if (hour >= 5 && hour < 11) return "morning";
    if (hour >= 11 && hour < 16) return "day";
    if (hour >= 16 && hour < 19) return "evening";
    if (hour >= 19 && hour < 23) return "night";
    return "late_night";
  }

  function applyTimeTheme() {
    const period = getLocalTimePeriod();
    document.body.dataset.time = period;
    document.body.dataset.timeGlow = timeGlowEnabled ? "on" : "off";
    if (timeGlowLabel) {
      timeGlowLabel.textContent = timeGlowEnabled
        ? `Time Glow: On (${TIME_LABELS[period]})`
        : "Time Glow: Off";
    }
  }

  if (timeGlowBtn) {
    timeGlowBtn.addEventListener("click", () => {
      timeGlowEnabled = !timeGlowEnabled;
      saveTimeGlowPref(timeGlowEnabled);
      applyTimeTheme();
    });
  }

  applyTimeTheme();
  setInterval(applyTimeTheme, 60000);

  // ======================================================================
  // 2. CORE MEMORY NOTEBOOK
  // ======================================================================
  const memoryInput = document.getElementById("memory-input");
  const memoryAddBtn = document.getElementById("memory-add-btn");
  const memoryList = document.getElementById("memory-list");
  const memoryCount = document.getElementById("memory-count");
  const memoryStatus = document.getElementById("memory-status");

  let memoryMaxItems = 30;
  let memoryMaxPrompt = 20;
  let memoryBusy = false;
  let memoryStatusTimer = null;

  function setMemoryStatus(msg, clearMs = 3500) {
    if (!memoryStatus) return;
    memoryStatus.textContent = msg || "";
    if (memoryStatusTimer) {
      clearTimeout(memoryStatusTimer);
      memoryStatusTimer = null;
    }
    if (msg && clearMs > 0) {
      memoryStatusTimer = setTimeout(() => {
        memoryStatus.textContent = "";
      }, clearMs);
    }
  }

  function renderMemories(items) {
    if (!memoryList || !memoryCount) return;
    const list = Array.isArray(items) ? items : [];
    memoryCount.textContent =
      list.length > memoryMaxPrompt
        ? `${list.length}/${memoryMaxItems} (top ${memoryMaxPrompt})`
        : `${list.length}/${memoryMaxItems}`;

    memoryList.innerHTML = "";
    if (list.length === 0) {
      const empty = document.createElement("li");
      empty.className = "memory-empty";
      empty.textContent = "No saved facts yet.";
      memoryList.appendChild(empty);
      return;
    }

    for (const item of list) {
      const li = document.createElement("li");
      li.className = item.pinned ? "memory-item pinned" : "memory-item";

      const span = document.createElement("span");
      span.className = "memory-text";
      span.textContent = item.text; // Safe against HTML/XSS injection

      const actions = document.createElement("div");
      actions.className = "memory-actions";

      const pinBtn = document.createElement("button");
      pinBtn.type = "button";
      pinBtn.className = item.pinned
        ? "memory-icon-btn is-pinned"
        : "memory-icon-btn";
      pinBtn.title = item.pinned ? "Unpin memory" : "Pin memory";
      pinBtn.setAttribute("aria-label", pinBtn.title);
      pinBtn.textContent = item.pinned ? "★" : "☆";
      pinBtn.addEventListener("click", () =>
        togglePinMemory(item.id, !item.pinned)
      );

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "memory-icon-btn is-delete";
      delBtn.title = "Delete memory";
      delBtn.setAttribute("aria-label", "Delete memory");
      delBtn.textContent = "×";
      delBtn.addEventListener("click", () => removeMemory(item.id));

      actions.appendChild(pinBtn);
      actions.appendChild(delBtn);
      li.appendChild(span);
      li.appendChild(actions);
      memoryList.appendChild(li);
    }
  }

  async function loadMemories() {
    if (!memoryList) return;
    try {
      const res = await fetch("/api/memories");
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to load memories.");
      memoryMaxItems = data.max_items || 30;
      memoryMaxPrompt = data.max_prompt_items || 20;
      renderMemories(data.memories);
    } catch (err) {
      setMemoryStatus(err.message, 4500);
    }
  }

  async function addMemory() {
    if (memoryBusy || !memoryInput) return;
    const text = memoryInput.value.trim();
    if (!text) {
      setMemoryStatus("Type a short fact first.", 2200);
      return;
    }

    memoryBusy = true;
    if (memoryAddBtn) memoryAddBtn.disabled = true;
    try {
      const res = await fetch("/api/memories", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, pinned: false }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not save memory.");
      memoryInput.value = "";
      renderMemories(data.memories);
      setMemoryStatus("Saved!", 1800);
    } catch (err) {
      setMemoryStatus(err.message, 4000);
    } finally {
      memoryBusy = false;
      if (memoryAddBtn) memoryAddBtn.disabled = false;
    }
  }

  async function togglePinMemory(id, nextPinned) {
    if (memoryBusy) return;
    memoryBusy = true;
    try {
      const res = await fetch(`/api/memories/${encodeURIComponent(id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pinned: nextPinned }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not update memory.");
      renderMemories(data.memories);
    } catch (err) {
      setMemoryStatus(err.message, 4000);
    } finally {
      memoryBusy = false;
    }
  }

  async function removeMemory(id) {
    if (memoryBusy) return;
    memoryBusy = true;
    try {
      const res = await fetch(`/api/memories/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not delete memory.");
      renderMemories(data.memories);
      setMemoryStatus("Deleted.", 1500);
    } catch (err) {
      setMemoryStatus(err.message, 4000);
    } finally {
      memoryBusy = false;
    }
  }

  if (memoryAddBtn) memoryAddBtn.addEventListener("click", addMemory);
  if (memoryInput) {
    memoryInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addMemory();
      }
    });
  }

  loadMemories();

  // ======================================================================
  // 2B. MULTI-SLOT DIARY / SESSION RECAP (backed by journal.json)
  // ======================================================================
  const journalCount = document.getElementById("journal-count");
  const journalRecapBtn = document.getElementById("journal-recap-btn");
  const journalWriteBtn = document.getElementById("journal-write-btn");
  const journalEditor = document.getElementById("journal-editor");
  const journalTitleInput = document.getElementById("journal-title-input");
  const journalSummaryInput = document.getElementById("journal-summary-input");
  const journalSaveBtn = document.getElementById("journal-save-btn");
  const journalCancelBtn = document.getElementById("journal-cancel-btn");
  const journalStatus = document.getElementById("journal-status");
  const journalList = document.getElementById("journal-list");

  let journalMaxItems = 20;
  let journalMaxPrompt = 3;
  let journalBusy = false;
  let editingJournalId = null;
  let journalStatusTimer = null;

  function setJournalStatus(msg, clearMs = 3500) {
    if (!journalStatus) return;
    journalStatus.textContent = msg || "";
    if (journalStatusTimer) {
      clearTimeout(journalStatusTimer);
      journalStatusTimer = null;
    }
    if (msg && clearMs > 0) {
      journalStatusTimer = setTimeout(() => {
        journalStatus.textContent = "";
      }, clearMs);
    }
  }

  function setJournalBusy(busy) {
    journalBusy = busy;
    if (journalRecapBtn) journalRecapBtn.disabled = busy;
    if (journalSaveBtn) journalSaveBtn.disabled = busy;
  }

  function openJournalEditor(entry = null) {
    if (!journalEditor) return;
    editingJournalId = entry ? entry.id : null;
    if (journalTitleInput) journalTitleInput.value = entry ? entry.title : "";
    if (journalSummaryInput)
      journalSummaryInput.value = entry ? entry.summary : "";
    if (journalSaveBtn) journalSaveBtn.textContent = entry ? "Update" : "Save";
    journalEditor.classList.remove("hidden");
    if (journalWriteBtn) journalWriteBtn.setAttribute("aria-expanded", "true");
    if (journalSummaryInput) journalSummaryInput.focus();
  }

  function closeJournalEditor() {
    editingJournalId = null;
    if (journalEditor) journalEditor.classList.add("hidden");
    if (journalWriteBtn) journalWriteBtn.setAttribute("aria-expanded", "false");
    if (journalTitleInput) journalTitleInput.value = "";
    if (journalSummaryInput) journalSummaryInput.value = "";
  }

  function renderJournal(entries) {
    if (!journalList || !journalCount) return;
    const list = Array.isArray(entries) ? entries : [];
    journalCount.textContent =
      list.length > journalMaxPrompt
        ? `${list.length}/${journalMaxItems} (top ${journalMaxPrompt})`
        : `${list.length}/${journalMaxItems}`;

    journalList.innerHTML = "";
    if (list.length === 0) {
      const empty = document.createElement("li");
      empty.className = "memory-empty";
      empty.textContent = "No saved recaps yet.";
      journalList.appendChild(empty);
      return;
    }

    for (const entry of list) {
      const li = document.createElement("li");
      li.className = entry.pinned
        ? "memory-item journal-item pinned"
        : "memory-item journal-item";

      const body = document.createElement("div");
      body.className = "journal-body";

      const meta = document.createElement("div");
      meta.className = "journal-meta";
      const dateStr = String(entry.created_at || "").slice(0, 10);
      meta.textContent = dateStr ? `${dateStr} · ${entry.title}` : entry.title;

      const summary = document.createElement("div");
      summary.className = "journal-summary";
      summary.textContent = entry.summary; // XSS-safe text rendering

      body.appendChild(meta);
      body.appendChild(summary);

      const actions = document.createElement("div");
      actions.className = "memory-actions journal-actions";

      const pinBtn = document.createElement("button");
      pinBtn.type = "button";
      pinBtn.className = entry.pinned
        ? "memory-icon-btn is-pinned"
        : "memory-icon-btn";
      pinBtn.title = entry.pinned ? "Unpin recap" : "Pin recap";
      pinBtn.setAttribute("aria-label", pinBtn.title);
      pinBtn.textContent = entry.pinned ? "★" : "☆";
      pinBtn.addEventListener("click", () =>
        togglePinJournal(entry.id, !entry.pinned)
      );

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "memory-icon-btn";
      editBtn.title = "Edit recap";
      editBtn.setAttribute("aria-label", "Edit recap");
      editBtn.textContent = "✎";
      editBtn.addEventListener("click", () => openJournalEditor(entry));

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "memory-icon-btn is-delete";
      delBtn.title = "Delete recap";
      delBtn.setAttribute("aria-label", "Delete recap");
      delBtn.textContent = "×";
      delBtn.addEventListener("click", () => removeJournal(entry.id));

      actions.appendChild(pinBtn);
      actions.appendChild(editBtn);
      actions.appendChild(delBtn);
      li.appendChild(body);
      li.appendChild(actions);
      journalList.appendChild(li);
    }
  }

  async function loadJournal() {
    if (!journalList) return;
    try {
      const res = await fetch("/api/journal");
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to load diary.");
      journalMaxItems = data.max_items || 20;
      journalMaxPrompt = data.max_prompt_items || 3;
      renderJournal(data.entries);
    } catch (err) {
      setJournalStatus(err.message, 4500);
    }
  }

  // ======================================================================
  // 2C. LIVE VOICE & BRAIN TUNER (backed by user_settings.json)
  // ======================================================================
  const tunerToggleBtn = document.getElementById("tuner-toggle-btn");
  const tunerChevron = document.getElementById("tuner-chevron");
  const tunerPanel = document.getElementById("tuner-panel");
  const tunerBaseNote = document.getElementById("tuner-base-note");
  const tunerRate = document.getElementById("tuner-rate");
  const tunerRateVal = document.getElementById("tuner-rate-val");
  const tunerPitch = document.getElementById("tuner-pitch");
  const tunerPitchVal = document.getElementById("tuner-pitch-val");
  const tunerVad = document.getElementById("tuner-vad");
  const tunerVadVal = document.getElementById("tuner-vad-val");
  const tunerTemp = document.getElementById("tuner-temp");
  const tunerTempVal = document.getElementById("tuner-temp-val");
  const tunerHist = document.getElementById("tuner-hist");
  const tunerHistVal = document.getElementById("tuner-hist-val");
  const tunerDebug = document.getElementById("tuner-debug");
  const tunerSaveBtn = document.getElementById("tuner-save-btn");
  const tunerResetBtn = document.getElementById("tuner-reset-btn");
  const tunerStatus = document.getElementById("tuner-status");

  let tunerLoaded = false;
  let tunerBusy = false;
  let tunerStatusTimer = null;

  function setTunerStatus(msg, clearMs = 3000) {
    if (!tunerStatus) return;
    tunerStatus.textContent = msg || "";
    if (tunerStatusTimer) {
      clearTimeout(tunerStatusTimer);
      tunerStatusTimer = null;
    }
    if (msg && clearMs > 0) {
      tunerStatusTimer = setTimeout(() => {
        tunerStatus.textContent = "";
      }, clearMs);
    }
  }

  function formatSigned(val, unit) {
    const n = Number(val) || 0;
    return `${n >= 0 ? "+" : ""}${n}${unit}`;
  }

  function refreshTunerReadouts() {
    if (tunerRate && tunerRateVal)
      tunerRateVal.textContent = formatSigned(tunerRate.value, "%");
    if (tunerPitch && tunerPitchVal)
      tunerPitchVal.textContent = formatSigned(tunerPitch.value, "Hz");
    if (tunerVad && tunerVadVal)
      tunerVadVal.textContent = `${Number(tunerVad.value).toFixed(2)}s`;
    if (tunerTemp && tunerTempVal)
      tunerTempVal.textContent = Number(tunerTemp.value).toFixed(2);
    if (tunerHist && tunerHistVal)
      tunerHistVal.textContent = `${Number(tunerHist.value)} msgs`;
  }

  function applyTunerValues(values) {
    if (!values) return;
    if (tunerRate) tunerRate.value = values.rate_offset;
    if (tunerPitch) tunerPitch.value = values.pitch_offset;
    if (tunerVad) tunerVad.value = values.vad_min_silence;
    if (tunerTemp) tunerTemp.value = values.temperature;
    if (tunerHist) tunerHist.value = values.max_history_messages;
    if (tunerDebug) tunerDebug.checked = Boolean(values.debug_llm_logs);
    refreshTunerReadouts();
  }

  async function loadTunerSettings() {
    if (!tunerPanel) return;
    try {
      const res = await fetch("/api/settings");
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to load settings.");
      applyTunerValues(data.values);
      if (tunerBaseNote) {
        tunerBaseNote.textContent = `${data.active_language.toUpperCase()} base: ${
          data.base_rate
        } / ${data.base_pitch} · ${data.provider}`;
      }
      tunerLoaded = true;
    } catch (err) {
      setTunerStatus(err.message, 4500);
    }
  }

  async function saveTunerSettings() {
    if (tunerBusy || !tunerRate) return;
    tunerBusy = true;
    if (tunerSaveBtn) tunerSaveBtn.disabled = true;
    if (tunerResetBtn) tunerResetBtn.disabled = true;

    const payload = {
      rate_offset: Number(tunerRate.value),
      pitch_offset: Number(tunerPitch.value),
      vad_min_silence: Number(tunerVad.value),
      temperature: Number(tunerTemp.value),
      max_history_messages: Number(tunerHist.value),
      debug_llm_logs: Boolean(tunerDebug?.checked),
    };
    try {
      const res = await fetch("/api/settings", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Save failed.");
      applyTunerValues(data.values);
      setTunerStatus("Saved! VAD updates next mic tap.", 2800);
    } catch (err) {
      setTunerStatus(err.message, 4500);
    } finally {
      tunerBusy = false;
      if (tunerSaveBtn) tunerSaveBtn.disabled = false;
      if (tunerResetBtn) tunerResetBtn.disabled = false;
    }
  }

  async function resetTunerSettings() {
    if (tunerBusy) return;
    tunerBusy = true;
    if (tunerSaveBtn) tunerSaveBtn.disabled = true;
    if (tunerResetBtn) tunerResetBtn.disabled = true;
    try {
      const res = await fetch("/api/settings/reset", { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Reset failed.");
      applyTunerValues(data.values);
      setTunerStatus("Restored defaults.", 2200);
    } catch (err) {
      setTunerStatus(err.message, 4500);
    } finally {
      tunerBusy = false;
      if (tunerSaveBtn) tunerSaveBtn.disabled = false;
      if (tunerResetBtn) tunerResetBtn.disabled = false;
    }
  }

  if (tunerToggleBtn && tunerPanel) {
    tunerToggleBtn.addEventListener("click", () => {
      const willOpen = tunerPanel.classList.contains("hidden");
      tunerPanel.classList.toggle("hidden", !willOpen);
      tunerToggleBtn.setAttribute("aria-expanded", String(willOpen));
      if (tunerChevron) tunerChevron.textContent = willOpen ? "▴" : "▾";
      if (willOpen) loadTunerSettings(); // Lazy-refresh when opened (keeps base lang note current)
    });
  }

  // Update labels locally during slider drag (zero network spam)
  for (const el of [tunerRate, tunerPitch, tunerVad, tunerTemp, tunerHist]) {
    if (el) el.addEventListener("input", refreshTunerReadouts);
  }
  if (tunerSaveBtn) tunerSaveBtn.addEventListener("click", saveTunerSettings);
  if (tunerResetBtn)
    tunerResetBtn.addEventListener("click", resetTunerSettings);

  async function recapCurrentSession() {
    if (journalBusy) return;
    setJournalBusy(true);
    setJournalStatus("Summarizing chat, might take some time...", 0);
    try {
      const res = await fetch("/api/journal/recap", { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not summarize chat.");
      renderJournal(data.entries);
      setJournalStatus("Recap saved!", 2200);
    } catch (err) {
      setJournalStatus(err.message, 4500);
    } finally {
      setJournalBusy(false);
    }
  }

  async function saveManualJournal() {
    if (journalBusy || !journalSummaryInput) return;
    const title = (journalTitleInput?.value || "").trim();
    const summary = journalSummaryInput.value.trim();
    if (!summary) {
      setJournalStatus("Write a short summary first.", 2500);
      return;
    }

    const isEdit = Boolean(editingJournalId);
    const url = isEdit
      ? `/api/journal/${encodeURIComponent(editingJournalId)}`
      : "/api/journal";
    const payload = isEdit
      ? { title: title || "Saved Session", summary }
      : { title, summary, pinned: false };

    setJournalBusy(true);
    try {
      const res = await fetch(url, {
        method: isEdit ? "PATCH" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok)
        throw new Error(data.detail || "Could not save diary entry.");
      renderJournal(data.entries);
      closeJournalEditor();
      setJournalStatus(isEdit ? "Updated!" : "Saved!", 1800);
    } catch (err) {
      setJournalStatus(err.message, 4500);
    } finally {
      setJournalBusy(false);
    }
  }

  async function togglePinJournal(id, nextPinned) {
    if (journalBusy) return;
    setJournalBusy(true);
    try {
      const res = await fetch(`/api/journal/${encodeURIComponent(id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pinned: nextPinned }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not update recap.");
      renderJournal(data.entries);
    } catch (err) {
      setJournalStatus(err.message, 4000);
    } finally {
      setJournalBusy(false);
    }
  }

  async function removeJournal(id) {
    if (journalBusy) return;
    if (!confirm("Delete this diary entry?")) return;
    setJournalBusy(true);
    try {
      const res = await fetch(`/api/journal/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not delete recap.");
      if (editingJournalId === id) closeJournalEditor();
      renderJournal(data.entries);
      setJournalStatus("Deleted.", 1500);
    } catch (err) {
      setJournalStatus(err.message, 4000);
    } finally {
      setJournalBusy(false);
    }
  }

  if (journalRecapBtn)
    journalRecapBtn.addEventListener("click", recapCurrentSession);
  if (journalWriteBtn) {
    journalWriteBtn.addEventListener("click", () => {
      if (
        journalEditor &&
        !journalEditor.classList.contains("hidden") &&
        !editingJournalId
      ) {
        closeJournalEditor();
      } else {
        openJournalEditor(null);
      }
    });
  }
  if (journalSaveBtn)
    journalSaveBtn.addEventListener("click", saveManualJournal);
  if (journalCancelBtn)
    journalCancelBtn.addEventListener("click", closeJournalEditor);

  loadJournal();

  // ======================================================================
  // 3. DISTRACTION-FREE CALL MODE + VISUALIZER
  // ======================================================================
  const callModeBtn = document.getElementById("call-mode-btn");
  const callOverlay = document.getElementById("call-mode-overlay");
  const callCharName = document.getElementById("call-char-name");
  const callStatusDot = document.getElementById("call-status-dot");
  const callStatusText = document.getElementById("call-status-text");
  const callTimer = document.getElementById("call-timer");
  const callSubtitle = document.getElementById("call-subtitle");
  const callVisualizer = document.getElementById("call-visualizer");
  const callSubBtn = document.getElementById("call-sub-btn");
  const callMicBtn = document.getElementById("call-mic-btn");
  const callEndBtn = document.getElementById("call-end-btn");
  const callExitTopBtn = document.getElementById("call-exit-top-btn");
  const leftSidebar = document.getElementById("left-sidebar");
  const sidebarBackdrop = document.getElementById("sidebar-backdrop");
  const sidebarToggleBtn = document.getElementById("sidebar-toggle-btn");

  const voiceStatusEl =
    typeof voiceStatus !== "undefined" && voiceStatus
      ? voiceStatus
      : document.getElementById("voice-status");
  const statusEl =
    typeof statusText !== "undefined" && statusText
      ? statusText
      : document.getElementById("status");

  let callActive = false;
  let subtitlesVisible = true;
  let callStartedAt = 0;
  let callTimerInterval = null;
  let vizRafId = null;
  let wakeLockSentinel = null;

  // Pre-allocated visualizer arrays (zero per-frame GC allocation)
  const BAR_COUNT = 24;
  const barValues = new Float32Array(BAR_COUNT);
  let freqData = null;
  let vizWidth = 260;
  let vizHeight = 44;
  const vizCtx = callVisualizer ? callVisualizer.getContext("2d") : null;

  function updateCallSubtitle(text, role = "assistant") {
    if (!callSubtitle) return;
    const clean = String(text || "").trim();
    if (!clean) return;
    callSubtitle.textContent = role === "user" ? `You: ${clean}` : clean;
    callSubtitle.classList.toggle("is-user", role === "user");
    callSubtitle.scrollTop = callSubtitle.scrollHeight;
  }

  // Global hook called by 2 one-line additions in app.js
  window.updateCallSubtitle = updateCallSubtitle;

  function getCurrentVoiceState() {
    const voiceLabel = (voiceStatusEl?.textContent || "").trim();
    const appLabel = (statusEl?.textContent || "").trim();
    const voiceLower = voiceLabel.toLowerCase();
    const appLower = appLabel.toLowerCase();

    const speaking =
      (typeof isSpeaking !== "undefined" && isSpeaking) ||
      voiceLower.includes("speaking");
    const listening =
      (typeof isRecording !== "undefined" && isRecording) ||
      appLower.includes("listen") ||
      voiceLower.includes("listen") ||
      voiceLower.includes("record");
    const thinking =
      (typeof isProcessing !== "undefined" && isProcessing) ||
      appLower.includes("think") ||
      voiceLower.includes("think") ||
      voiceLower.includes("process");

    let label = voiceLabel || appLabel || "Ready";
    if (speaking) {
      label = voiceLower.includes("speaking") ? voiceLabel : "Speaking...";
    } else if (listening) {
      label = appLower.includes("listen") ? appLabel : "Listening...";
    } else if (thinking) {
      label = appLower.includes("think") ? appLabel : "Thinking...";
    } else if (voiceLower.includes("error") || voiceLower.includes("blocked")) {
      label = voiceLabel;
    }

    return { label, speaking, listening, thinking };
  }

  function syncCallStatusUI() {
    const { label, speaking, listening, thinking } = getCurrentVoiceState();
    if (callStatusText) callStatusText.textContent = label || "Ready";
    if (callStatusDot) {
      callStatusDot.classList.toggle("is-speaking", speaking);
      callStatusDot.classList.toggle("is-listening", !speaking && listening);
      callStatusDot.classList.toggle(
        "is-thinking",
        !speaking && !listening && thinking
      );
    }
    if (callMicBtn) {
      callMicBtn.classList.toggle("is-active", listening);
    }
  }

  function resizeVisualizer() {
    if (!callVisualizer || !vizCtx) return;
    const rect = callVisualizer.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    vizWidth = rect.width;
    vizHeight = rect.height;
    callVisualizer.width = Math.round(vizWidth * dpr);
    callVisualizer.height = Math.round(vizHeight * dpr);
    vizCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function drawRoundedBar(x, y, w, h, r) {
    if (typeof vizCtx.roundRect === "function") {
      vizCtx.beginPath();
      vizCtx.roundRect(x, y, w, h, r);
      vizCtx.fill();
    } else {
      vizCtx.fillRect(x, y, w, h);
    }
  }

  function renderVisualizer(ts) {
    if (!callActive || document.hidden || !vizCtx) {
      vizRafId = null;
      return;
    }

    const { speaking, listening, thinking } = getCurrentVoiceState();
    const analyser =
      typeof playbackAnalyser !== "undefined" ? playbackAnalyser : null;
    let hasAudioBins = false;

    if (speaking && analyser && analyser.frequencyBinCount > 0) {
      if (!freqData || freqData.length !== analyser.frequencyBinCount) {
        freqData = new Uint8Array(analyser.frequencyBinCount);
      }
      analyser.getByteFrequencyData(freqData);
      hasAudioBins = true;
    }

    vizCtx.clearRect(0, 0, vizWidth, vizHeight);
    const gap = 4;
    const barW = Math.max(3, (vizWidth - gap * (BAR_COUNT - 1)) / BAR_COUNT);
    const midY = vizHeight * 0.5;
    const t = ts * 0.004;
    const half = BAR_COUNT * 0.5;

    const fillColor = listening
      ? "rgba(98, 227, 255, 0.92)"
      : speaking
      ? "rgba(128, 255, 180, 0.94)"
      : thinking
      ? "rgba(255, 228, 118, 0.9)"
      : "rgba(220, 244, 255, 0.58)";
    vizCtx.fillStyle = fillColor;

    for (let i = 0; i < BAR_COUNT; i++) {
      const distFromCenter = Math.abs(i - (half - 0.5)) / half; // 0 center -> 1 edges
      let target = 0.08 + 0.05 * Math.sin(t * 0.9 + i * 0.45);

      if (hasAudioBins) {
        const maxBin = Math.min(
          freqData.length - 1,
          Math.floor(freqData.length * 0.52)
        );
        const binIdx = Math.max(
          1,
          Math.min(maxBin, 2 + Math.floor(distFromCenter * (maxBin - 2)))
        );
        target = Math.max(
          0.1,
          (freqData[binIdx] / 255) * (1.05 - distFromCenter * 0.32)
        );
      } else if (speaking) {
        target =
          0.22 +
          0.52 *
            (1 - distFromCenter * 0.6) *
            Math.abs(Math.sin(t * 2.2 + i * 0.55));
      } else if (listening) {
        target =
          0.16 +
          0.42 *
            (1 - distFromCenter * 0.55) *
            (0.5 + 0.5 * Math.sin(t * 1.9 - distFromCenter * 4.0));
      } else if (thinking) {
        target = 0.14 + 0.36 * (0.5 + 0.5 * Math.sin(t * 1.6 - i * 0.48));
      }

      barValues[i] += (target - barValues[i]) * 0.3;
      const h = Math.max(4, barValues[i] * (vizHeight - 6));
      const x = i * (barW + gap);
      drawRoundedBar(x, midY - h * 0.5, barW, h, barW * 0.5);
    }

    vizRafId = requestAnimationFrame(renderVisualizer);
  }

  function startVisualizer() {
    if (!callActive || document.hidden || vizRafId !== null || !vizCtx) return;
    resizeVisualizer();
    vizRafId = requestAnimationFrame(renderVisualizer);
  }

  function stopVisualizer() {
    if (vizRafId !== null) {
      cancelAnimationFrame(vizRafId);
      vizRafId = null;
    }
    if (vizCtx) {
      vizCtx.clearRect(0, 0, vizWidth, vizHeight);
    }
  }

  function updateCallTimer() {
    if (!callTimer || !callActive) return;
    const sec = Math.max(0, Math.floor((Date.now() - callStartedAt) / 1000));
    const mm = String(Math.floor(sec / 60)).padStart(2, "0");
    const ss = String(sec % 60).padStart(2, "0");
    callTimer.textContent = `${mm}:${ss}`;
  }

  async function requestWakeLock() {
    if (!("wakeLock" in navigator) || !callActive) return;
    try {
      wakeLockSentinel = await navigator.wakeLock.request("screen");
    } catch {
      // Unsupported or blocked by battery saver — safe to ignore
    }
  }

  function releaseWakeLock() {
    if (wakeLockSentinel) {
      wakeLockSentinel.release().catch(() => {});
      wakeLockSentinel = null;
    }
  }

  function seedSubtitleFromDom() {
    if (
      !callSubtitle ||
      callSubtitle.textContent !== "Tap the mic to start talking."
    )
      return;
    const bubbles = document.querySelectorAll("#chat-pane .message");
    if (bubbles.length > 0) {
      const last = bubbles[bubbles.length - 1];
      const textEl = last.querySelector(".message-text");
      const lastText = (textEl ? textEl.textContent : last.textContent)?.trim();
      const role = last.classList.contains("user-msg") ? "user" : "assistant";
      if (lastText) updateCallSubtitle(lastText, role);
    }
  }

  // Keeps Android screen awake during Call Mode over HTTPS (Firefox Android 126+)
  let callWakeLock = null;

  async function requestCallWakeLock() {
    if (!("wakeLock" in navigator) || document.hidden) return;
    if (callWakeLock) return;
    try {
      const sentinel = await navigator.wakeLock.request("screen");
      // Guard against rapid Exit / tab hide while the request promise was resolving
      if (!document.body.classList.contains("call-mode") || document.hidden) {
        sentinel.release().catch(() => {});
        return;
      }
      callWakeLock = sentinel;
      sentinel.addEventListener("release", () => {
        if (callWakeLock === sentinel) callWakeLock = null;
      });
    } catch (_) {
      // System battery saver or low battery can decline Wake Lock; fail silently
    }
  }

  function releaseCallWakeLock() {
    if (!callWakeLock) return;
    const sentinel = callWakeLock;
    callWakeLock = null;
    sentinel.release().catch(() => {});
  }

  document.addEventListener("visibilitychange", () => {
    if (
      document.visibilityState === "visible" &&
      document.body.classList.contains("call-mode")
    ) {
      requestCallWakeLock();
    }
  });

  function enterCallMode() {
    if (callActive) return;
    callActive = true;

    // Close sidebar & backdrop cleanly so Call Mode stays interactive and exit is uncluttered
    if (leftSidebar) {
      leftSidebar.classList.remove("open", "active");
    }
    if (sidebarBackdrop) {
      sidebarBackdrop.classList.add("hidden");
    }
    if (sidebarToggleBtn) {
      sidebarToggleBtn.setAttribute("aria-expanded", "false");
    }
    // Close any open Expressions or Stage Settings popovers before hiding them
    if (typeof closeStagePopovers === "function") {
      closeStagePopovers();
    }

    if (callCharName) {
      callCharName.textContent =
        typeof activeCharacterName !== "undefined" && activeCharacterName
          ? activeCharacterName
          : "Hana";
    }

    seedSubtitleFromDom();
    document.body.classList.add("call-mode");
    requestCallWakeLock();

    if (callOverlay) callOverlay.setAttribute("aria-hidden", "false");

    callStartedAt = Date.now();
    updateCallTimer();
    callTimerInterval = setInterval(updateCallTimer, 1000);

    syncCallStatusUI();
    requestAnimationFrame(() => {
      window.dispatchEvent(new Event("resize"));
      startVisualizer();
    });
    requestWakeLock();
  }

  function exitCallMode() {
    if (!callActive) return;
    callActive = false;

    document.body.classList.remove("call-mode");
    releaseCallWakeLock();

    if (callOverlay) callOverlay.setAttribute("aria-hidden", "true");

    if (callTimerInterval) {
      clearInterval(callTimerInterval);
      callTimerInterval = null;
    }
    stopVisualizer();
    releaseWakeLock();

    requestAnimationFrame(() => {
      window.dispatchEvent(new Event("resize"));
    });
  }

  if (callModeBtn) callModeBtn.addEventListener("click", enterCallMode);
  if (callEndBtn) callEndBtn.addEventListener("click", exitCallMode);
  if (callExitTopBtn) callExitTopBtn.addEventListener("click", exitCallMode);

  if (callSubBtn && callSubtitle) {
    callSubBtn.addEventListener("click", () => {
      subtitlesVisible = !subtitlesVisible;
      callSubtitle.classList.toggle("is-hidden", !subtitlesVisible);
      callSubBtn.classList.toggle("is-off", !subtitlesVisible);
    });
  }

  if (callMicBtn) {
    callMicBtn.addEventListener("click", () => {
      // Reuses the existing WebSocket STT button directly (zero duplicate mic logic)
      const targetMicBtn =
        document.getElementById("mobile-mic-btn") ||
        document.querySelector("[data-mic-btn]");
      if (targetMicBtn) {
        targetMicBtn.click();
        setTimeout(syncCallStatusUI, 60);
      }
    });
  }

  if ("MutationObserver" in window && (voiceStatusEl || statusEl)) {
    const statusObserver = new MutationObserver(syncCallStatusUI);
    const observerOpts = {
      childList: true,
      characterData: true,
      subtree: true,
    };
    if (voiceStatusEl) statusObserver.observe(voiceStatusEl, observerOpts);
    if (statusEl) statusObserver.observe(statusEl, observerOpts);
  }

  window.addEventListener("resize", () => {
    if (callActive) resizeVisualizer();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && callActive) exitCallMode();
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      applyTimeTheme();
      if (callActive) {
        startVisualizer();
        requestWakeLock();
      }
    } else {
      stopVisualizer();
    }
  });
})();
