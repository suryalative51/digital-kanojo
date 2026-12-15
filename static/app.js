// ---------------------------------------------------------------------------
// 1. DOM ELEMENT REFERENCES
// ---------------------------------------------------------------------------
const chatBox = document.getElementById("chat-box");
const chatForm = document.getElementById("chat-form");
const userInput = document.getElementById("user-input");
const sendBtn = document.getElementById("send-btn");
const micBtn = document.getElementById("mic-btn");
const statusText = document.getElementById("status");
const statusOrb = document.getElementById("status-orb");
const voiceStatus = document.getElementById("voice-status");
const micMeterContainer = document.getElementById("mic-meter-container");
const micMeterFill = document.getElementById("mic-meter-fill");

// ---------------------------------------------------------------------------
// 2. APPLICATION STATE
// ---------------------------------------------------------------------------
let isProcessing = false;
let isRecording = false;
let isSpeaking = false;

let currentAudio = null;
let currentAudioUrl = null;
let currentMediaSource = null;

// Shared Web Audio API nodes for Lip-Sync (reused across turns to prevent RAM leaks)
let playbackAudioCtx = null;
let playbackAnalyser = null;
let playbackTimeData = null;

// ---------------------------------------------------------------------------
// 3. UI HELPER FUNCTIONS
// ---------------------------------------------------------------------------
function appendMessage(text, sender) {
  const msgDiv = document.createElement("div");
  msgDiv.classList.add("message", sender === "user" ? "user-msg" : "ai-msg");
  msgDiv.textContent = text;
  chatBox.appendChild(msgDiv);
  chatBox.scrollTop = chatBox.scrollHeight;
  return msgDiv;
}

function setUIState(locked, statusLabel) {
  isProcessing = locked;
  userInput.disabled = locked;
  sendBtn.disabled = locked;
  micBtn.disabled = locked;
  statusText.textContent = statusLabel;

  if (locked) {
    statusOrb.classList.add("busy");
  } else {
    statusOrb.classList.remove("busy");
  }
}

// ---------------------------------------------------------------------------
// 4. WEB AUDIO ANALYSER & ZERO-LEAK PLAYBACK ENGINE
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
  // Returns a normalized 0.0 - 1.0 loudness value from active TTS playback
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
  isSpeaking = false;

  if (currentMediaSource) {
    try {
      currentMediaSource.disconnect();
    } catch (_) {}
    currentMediaSource = null;
  }
  if (currentAudio) {
    currentAudio.pause();
    currentAudio.currentTime = 0;
    currentAudio = null;
  }
  if (currentAudioUrl) {
    URL.revokeObjectURL(currentAudioUrl);
    currentAudioUrl = null;
  }
  voiceStatus.textContent = "Voice Ready";
}

function playBase64Audio(base64String) {
  if (!base64String) return;
  stopCurrentAudio();

  try {
    ensurePlaybackAnalyser();

    const binaryString = atob(base64String);
    const bytes = new Uint8Array(binaryString.length);
    for (let i = 0; i < binaryString.length; i++) {
      bytes[i] = binaryString.charCodeAt(i);
    }

    const audioBlob = new Blob([bytes], { type: "audio/mp3" });
    currentAudioUrl = URL.createObjectURL(audioBlob);
    currentAudio = new Audio(currentAudioUrl);

    currentMediaSource =
      playbackAudioCtx.createMediaElementSource(currentAudio);
    currentMediaSource.connect(playbackAnalyser);

    currentAudio.onplay = () => {
      isSpeaking = true;
      voiceStatus.textContent = "Speaking...";
    };

    currentAudio.onended = () => {
      stopCurrentAudio();
    };

    currentAudio.onerror = (err) => {
      console.error("[Audio Playback Error]", err);
      stopCurrentAudio();
    };

    currentAudio.play().catch((err) => {
      console.warn("[Autoplay Blocked]", err);
      isSpeaking = false;
      voiceStatus.textContent = "Audio Blocked";
    });
  } catch (error) {
    console.error("[Audio Decode Error]", error);
    isSpeaking = false;
  }
}

// ---------------------------------------------------------------------------
// 5. INITIALIZE MODULAR LIVE2D CONTROLLER
// ---------------------------------------------------------------------------
const live2d = new Live2DController({
  stageEl: document.getElementById("live2d-stage"),
  canvasEl: document.getElementById("live2d-canvas"),
  bgLayerEl: document.getElementById("stage-bg-layer"),
  overlayMsgEl: document.getElementById("stage-overlay-msg"),
  reactionBadgeEl: document.getElementById("reaction-badge"),
  expressionBarEl: document.getElementById("expression-bar"),
  modelSelectEl: document.getElementById("model-select"),
  scaleSliderEl: document.getElementById("scale-slider"),
  ySliderEl: document.getElementById("y-slider"),
  bgBtnEl: document.getElementById("bg-btn"),
  bgResetBtnEl: document.getElementById("bg-reset-btn"),
  bgFileInputEl: document.getElementById("bg-file-input"),
  getSpeechAmplitude: getLiveSpeechAmplitude,
});

live2d.init();

// ---------------------------------------------------------------------------
// 6. TEXT & AUDIO CHAT API HANDLERS
// ---------------------------------------------------------------------------
async function sendMessageToBackend(messageText) {
  const trimmed = messageText.trim();
  if (!trimmed || isProcessing) return;

  stopCurrentAudio();
  appendMessage(trimmed, "user");
  userInput.value = "";
  setUIState(true, "Thinking...");

  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: trimmed }),
    });

    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Server error");

    appendMessage(data.reply, "ai");
    if (data.expression) live2d.setExpression(data.expression);
    if (data.audio_base64) playBase64Audio(data.audio_base64);
  } catch (error) {
    appendMessage("Error: " + error.message, "ai");
  } finally {
    setUIState(false, "Online");
    userInput.focus();
  }
}

async function sendAudioBlobToBackend(audioBlob) {
  if (!audioBlob || audioBlob.size < 500 || isProcessing) return;

  stopCurrentAudio();
  const userBubble = appendMessage("🎤 Transcribing voice...", "user");
  setUIState(true, "Thinking...");

  try {
    const formData = new FormData();
    const ext = audioBlob.type.includes("ogg") ? "ogg" : "webm";
    formData.append("audio", audioBlob, `voice_input.${ext}`);

    const response = await fetch("/api/voice-chat", {
      method: "POST",
      body: formData,
    });

    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Voice server error");

    userBubble.textContent = data.transcript || "(Voice Message)";
    appendMessage(data.reply, "ai");

    if (data.expression) live2d.setExpression(data.expression);
    if (data.audio_base64) playBase64Audio(data.audio_base64);
  } catch (error) {
    userBubble.textContent = "🎤 (Voice failed)";
    appendMessage("Error: " + error.message, "ai");
  } finally {
    setUIState(false, "Online");
    userInput.focus();
  }
}

chatForm.addEventListener("submit", (e) => {
  e.preventDefault();
  if (isRecording) stopActiveRecording();
  sendMessageToBackend(userInput.value);
});

// ---------------------------------------------------------------------------
// 7. LIVE MICROPHONE VOLUME METER
// ---------------------------------------------------------------------------
let micAudioCtx = null;
let micAnimFrameId = null;

function startMicMeter(stream) {
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    micAudioCtx = new AudioCtx();
    const source = micAudioCtx.createMediaStreamSource(stream);
    const analyser = micAudioCtx.createAnalyser();
    analyser.fftSize = 256;
    source.connect(analyser);

    const dataArray = new Uint8Array(analyser.frequencyBinCount);
    micMeterContainer.classList.remove("hidden");

    function updateMeter() {
      if (!isRecording) return;
      analyser.getByteFrequencyData(dataArray);

      let sum = 0;
      for (let i = 0; i < dataArray.length; i++) {
        sum += dataArray[i];
      }
      const avg = sum / dataArray.length;
      const pct = Math.min(100, Math.max(8, Math.round((avg / 90) * 100)));
      micMeterFill.style.width = `${pct}%`;

      micAnimFrameId = requestAnimationFrame(updateMeter);
    }

    updateMeter();
  } catch (err) {
    console.warn("[Mic Meter Skipped]", err);
  }
}

function stopMicMeter() {
  if (micAnimFrameId) {
    cancelAnimationFrame(micAnimFrameId);
    micAnimFrameId = null;
  }
  if (micAudioCtx) {
    micAudioCtx.close().catch(() => {});
    micAudioCtx = null;
  }
  micMeterFill.style.width = "8%";
  micMeterContainer.classList.add("hidden");
}

// ---------------------------------------------------------------------------
// 8. UNIVERSAL MICROPHONE CONTROLLER (Web Speech + MediaRecorder Fallback)
// ---------------------------------------------------------------------------
const SpeechRecognition =
  window.SpeechRecognition || window.webkitSpeechRecognition;
let recognition = null;
let finalTranscript = "";

let mediaRecorder = null;
let audioChunks = [];
let activeMediaStream = null;

function stopActiveRecording() {
  if (recognition && isRecording) recognition.stop();
  if (mediaRecorder && mediaRecorder.state === "recording")
    mediaRecorder.stop();
}

if (SpeechRecognition) {
  recognition = new SpeechRecognition();
  recognition.lang = "en-US";
  recognition.interimResults = true;
  recognition.continuous = false;

  recognition.onstart = () => {
    isRecording = true;
    finalTranscript = "";
    micBtn.classList.add("recording");
    statusText.textContent = "Listening...";
    userInput.placeholder = "Listening... speak now";
  };

  recognition.onresult = (event) => {
    let interimTranscript = "";
    for (let i = event.resultIndex; i < event.results.length; i++) {
      const transcript = event.results[i][0].transcript;
      if (event.results[i].isFinal) {
        finalTranscript += transcript;
      } else {
        interimTranscript += transcript;
      }
    }
    userInput.value = finalTranscript || interimTranscript;
  };

  recognition.onerror = (event) => {
    console.warn("[Speech Recognition Warning]", event.error);
    if (event.error === "not-allowed") {
      alert("Microphone permission was denied in your browser.");
    }
  };

  recognition.onend = () => {
    isRecording = false;
    micBtn.classList.remove("recording");
    userInput.placeholder = "Type or click the mic to talk...";

    const spokenText = (finalTranscript || userInput.value).trim();
    if (spokenText && !isProcessing) {
      sendMessageToBackend(spokenText);
    } else if (!isProcessing) {
      statusText.textContent = "Online";
    }
  };

  micBtn.addEventListener("click", () => {
    if (isProcessing) return;
    if (isRecording) {
      recognition.stop();
    } else {
      stopCurrentAudio();
      userInput.value = "";
      recognition.start();
    }
  });
} else if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
  micBtn.title = "Click once to start speaking, click again to send";

  micBtn.addEventListener("click", async () => {
    if (isProcessing) return;

    if (isRecording && mediaRecorder) {
      mediaRecorder.stop();
      return;
    }

    stopCurrentAudio();
    try {
      activeMediaStream = await navigator.mediaDevices.getUserMedia({
        audio: true,
      });

      const preferredTypes = [
        "audio/ogg;codecs=opus",
        "audio/webm;codecs=opus",
        "audio/webm",
      ];
      const supportedType =
        preferredTypes.find((t) => MediaRecorder.isTypeSupported(t)) || "";

      mediaRecorder = supportedType
        ? new MediaRecorder(activeMediaStream, { mimeType: supportedType })
        : new MediaRecorder(activeMediaStream);

      audioChunks = [];

      mediaRecorder.onstart = () => {
        isRecording = true;
        micBtn.classList.add("recording");
        statusText.textContent = "Recording...";
        userInput.placeholder = "Speak now... click mic again to send";
        startMicMeter(activeMediaStream);
      };

      mediaRecorder.ondataavailable = (event) => {
        if (event.data && event.data.size > 0) {
          audioChunks.push(event.data);
        }
      };

      mediaRecorder.onstop = () => {
        isRecording = false;
        micBtn.classList.remove("recording");
        userInput.placeholder = "Type or click the mic to talk...";
        stopMicMeter();

        if (activeMediaStream) {
          activeMediaStream.getTracks().forEach((track) => track.stop());
          activeMediaStream = null;
        }

        const finalMime = mediaRecorder.mimeType || "audio/ogg";
        const audioBlob = new Blob(audioChunks, { type: finalMime });
        sendAudioBlobToBackend(audioBlob);
      };

      mediaRecorder.start();
    } catch (err) {
      console.error("[Microphone Access Error]", err);
      alert(
        "Could not access microphone. Please check Firefox and Windows 11 mic permissions."
      );
      isRecording = false;
      micBtn.classList.remove("recording");
      stopMicMeter();
    }
  });
} else {
  micBtn.disabled = true;
  voiceStatus.textContent = "Mic Unsupported";
}
