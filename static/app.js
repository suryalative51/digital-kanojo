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

// Shared Web Audio API nodes for Live2D Lip-Sync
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
// 6. CHAT API HANDLER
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

chatForm.addEventListener("submit", (e) => {
  e.preventDefault();
  if (isRecording) stopMicStream(false);
  sendMessageToBackend(userInput.value);
});

// ---------------------------------------------------------------------------
// 7. UNIVERSAL 16kHz WEBSOCKET MICROPHONE (SenseVoiceSmall + Silero VAD)
// ---------------------------------------------------------------------------
let sttSocket = null;
let micAudioCtx = null;
let micMediaStream = null;
let micSourceNode = null;
let micProcessorNode = null;

function downsampleTo16kHz(float32Buffer, inputSampleRate) {
  // """Downsamples hardware mic audio (e.g. 48kHz/44.1kHz) to 16kHz Float32 PCM."""
  if (inputSampleRate === 16000) {
    return float32Buffer;
  }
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
  micMeterFill.style.width = "8%";
  micMeterContainer.classList.add("hidden");
  userInput.placeholder = "Type or click the mic to talk...";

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

  if (sttSocket) {
    if (flushRemaining && sttSocket.readyState === WebSocket.OPEN) {
      sttSocket.send("flush");
      // Give server 400ms to return final flushed transcript before closing
      const socketToClose = sttSocket;
      sttSocket = null;
      setTimeout(() => socketToClose.close(), 400);
    } else {
      sttSocket.close();
      sttSocket = null;
    }
  }

  if (!isProcessing) {
    statusText.textContent = "Online";
  }
}

async function startMicStream() {
  if (isProcessing || isRecording) return;

  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    alert("Microphone access requires localhost or HTTPS in your browser.");
    return;
  }

  stopCurrentAudio();

  try {
    // 1. Open WebSocket to FastAPI SenseVoice endpoint
    const wsProtocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    sttSocket = new WebSocket(`${wsProtocol}//${window.location.host}/ws/stt`);
    sttSocket.binaryType = "arraybuffer";

    sttSocket.onmessage = (event) => {
      try {
        const payload = JSON.parse(event.data);
        if (payload.type === "final" && payload.text) {
          const spokenText = payload.text.trim();
          if (spokenText) {
            userInput.value = spokenText;
            stopMicStream(false);
            sendMessageToBackend(spokenText);
          }
        }
      } catch (err) {
        console.error("[STT Message Parse Error]", err);
      }
    };

    sttSocket.onerror = (err) => {
      console.error("[STT WebSocket Error]", err);
      stopMicStream(false);
    };

    // Wait until WebSocket finishes connecting
    await new Promise((resolve, reject) => {
      sttSocket.onopen = resolve;
      sttSocket.onerror = reject;
    });

    // 2. Capture microphone audio with browser echo & noise suppression
    micMediaStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });

    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    micAudioCtx = new AudioCtx();
    micSourceNode = micAudioCtx.createMediaStreamSource(micMediaStream);

    // 4096 samples (~85ms at 48kHz) balances low latency with minimal CPU overhead
    micProcessorNode = micAudioCtx.createScriptProcessor(4096, 1, 1);

    micProcessorNode.onaudioprocess = (audioEvent) => {
      if (
        !isRecording ||
        !sttSocket ||
        sttSocket.readyState !== WebSocket.OPEN
      ) {
        return;
      }

      const rawInput = audioEvent.inputBuffer.getChannelData(0);

      // Update Frutiger Aero volume bar using RMS energy
      let sumSq = 0;
      for (let i = 0; i < rawInput.length; i++) {
        sumSq += rawInput[i] * rawInput[i];
      }
      const rms = Math.sqrt(sumSq / rawInput.length);
      const meterPct = Math.min(100, Math.max(8, Math.round(rms * 420)));
      micMeterFill.style.width = `${meterPct}%`;

      // Downsample to 16kHz Float32Array and stream binary PCM to Python
      const pcm16k = downsampleTo16kHz(rawInput, micAudioCtx.sampleRate);
      sttSocket.send(pcm16k.buffer);
    };

    micSourceNode.connect(micProcessorNode);
    micProcessorNode.connect(micAudioCtx.destination);

    // 3. Update UI into Listening Mode
    isRecording = true;
    micBtn.classList.add("recording");
    statusText.textContent = "Listening...";
    userInput.placeholder = "Speak now... pauses auto-send";
    micMeterContainer.classList.remove("hidden");
  } catch (err) {
    console.error("[Mic Stream Init Error]", err);
    stopMicStream(false);
    alert(
      "Could not start microphone stream. Check browser mic permissions and server console."
    );
  }
}

micBtn.title = "Click to speak (auto-sends when you pause)";
micBtn.addEventListener("click", () => {
  if (isProcessing) return;
  if (isRecording) {
    stopMicStream(true);
  } else {
    startMicStream();
  }
});
