import re
import urllib.request
from pathlib import Path
import numpy as np
import sherpa_onnx

# Direct individual file URLs (avoids downloading the 900 MB unused float32 model.onnx)
SENSEVOICE_INT8_URL = (
    "https://huggingface.co/csukuangfj/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/model.int8.onnx"
)
SENSEVOICE_TOKENS_URL = (
    "https://huggingface.co/csukuangfj/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/tokens.txt"
)
SILERO_VAD_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "silero_vad.onnx"
)

# Regex to strip SenseVoice metadata tokens like <|en|>, <|ja|>, <|NEUTRAL|>, <|withitn|>
SPECIAL_TOKEN_PATTERN = re.compile(r"<\|.*?\|>")


class SenseVoiceEngine:
    """
    Modular Speech-to-Text engine powered by sherpa-onnx + SenseVoiceSmall INT8
    paired with Silero VAD for automatic end-of-sentence detection.
    Total disk footprint: ~230 MB. Supports English, Japanese, Mandarin, Korean, and Cantonese.
    """

    def __init__(self, models_dir: str = "models/stt", num_threads: int = 2):
        self.models_dir = Path(models_dir)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.num_threads = num_threads
        self.sample_rate = 16000

        # Ensure only the lightweight INT8 model (~228 MB), tokens, and VAD exist locally
        self.sensevoice_model_path, self.tokens_path, self.vad_model_path = (
            self._ensure_models_downloaded()
        )

        print("[STT] Loading SenseVoiceSmall INT8 model onto CPU...")
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(self.sensevoice_model_path),
            tokens=str(self.tokens_path),
            num_threads=self.num_threads,
            sample_rate=self.sample_rate,
            use_itn=True,        # Enables automatic punctuation & capitalization
            language="",         # Auto-detects English, Japanese, etc.
            provider="cpu",
            debug=False,
        )
        print("[STT] SenseVoiceSmall INT8 ready.")

    def _download_with_progress(self, url: str, dest_path: Path) -> None:
        """Downloads a file safely via a .tmp file so interrupted downloads never corrupt disk."""
        temp_path = dest_path.with_suffix(dest_path.suffix + ".tmp")
        print(f"[STT Setup] Downloading {dest_path.name}...")

        def report_hook(block_num: int, block_size: int, total_size: int) -> None:
            if total_size > 0:
                downloaded = block_num * block_size
                percent = min(100, int((downloaded / total_size) * 100))
                print(f"\r[STT Setup] {dest_path.name}: {percent}%", end="", flush=True)

        try:
            urllib.request.urlretrieve(url, temp_path, reporthook=report_hook)
            print()
            temp_path.replace(dest_path)
        except Exception as exc:
            if temp_path.exists():
                temp_path.unlink()
            raise RuntimeError(f"Failed to download {url}: {exc}") from exc

    def _ensure_models_downloaded(self) -> tuple[Path, Path, Path]:
        """Checks for existing INT8 model files anywhere under models_dir; downloads if missing."""
        vad_path = self.models_dir / "silero_vad.onnx"
        if not vad_path.exists():
            self._download_with_progress(SILERO_VAD_URL, vad_path)

        # Reuse existing files whether placed directly in models/stt/ or a subfolder
        existing_models = list(self.models_dir.rglob("model.int8.onnx"))
        existing_tokens = list(self.models_dir.rglob("tokens.txt"))

        model_path = existing_models[0] if existing_models else (self.models_dir / "model.int8.onnx")
        tokens_path = existing_tokens[0] if existing_tokens else (self.models_dir / "tokens.txt")

        if not model_path.exists():
            self._download_with_progress(SENSEVOICE_INT8_URL, model_path)

        if not tokens_path.exists():
            self._download_with_progress(SENSEVOICE_TOKENS_URL, tokens_path)

        return model_path, tokens_path, vad_path

    def create_vad(self, min_silence_duration: float | None = None):
        """Creates an isolated Silero Voice Activity Detector per browser session."""
        vad_config = sherpa_onnx.VadModelConfig()
        vad_config.silero_vad.model = str(self.vad_model_path)
        vad_config.silero_vad.threshold = 0.50
        silence_sec = 0.65 if min_silence_duration is None else max(0.35, min(1.5, float(min_silence_duration)))
        vad_config.silero_vad.min_silence_duration = silence_sec
        vad_config.silero_vad.min_speech_duration = 0.25
        vad_config.silero_vad.max_speech_duration = 20.0   # Optional: bump from 20.0 to 30.0 for longer sentences
        vad_config.sample_rate = self.sample_rate

        return sherpa_onnx.VoiceActivityDetector(vad_config, buffer_size_in_seconds=30)

    def transcribe_samples(self, samples: list[float] | np.ndarray) -> str:
        """Decodes a 16 kHz float32 speech segment into clean, punctuated text."""
        audio_array = np.asarray(samples, dtype=np.float32)
        if audio_array.size < int(self.sample_rate * 0.2):
            return ""

        stream = self.recognizer.create_stream()
        stream.accept_waveform(self.sample_rate, audio_array)
        self.recognizer.decode_stream(stream)

        raw_text = stream.result.text or ""
        return SPECIAL_TOKEN_PATTERN.sub("", raw_text).strip()