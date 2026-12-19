"""
Lightweight Voice EQ & Dynamics Post-Processor for Edge-TTS.
Optimized for clean, zero-artifact Japanese (NanamiNeural) and English (AvaNeural) presets.
Runs purely in RAM using FFmpeg (MP3 decode) + SciPy + stdlib wave.
"""

import asyncio
import io
import shutil
import subprocess
import time
import wave
import numpy as np

try:
    from scipy.signal import butter, lfilter, lfilter_zi, resample_poly, sosfilt
    HAS_SCIPY = True
except ImportError:
    HAS_SCIPY = False

OUTPUT_SAMPLE_RATE = 24000   # Matches Edge-TTS native mono output
PROCESS_SAMPLE_RATE = 48000  # 2x headroom so 8.5–11.5 kHz filters stay uncramped


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _rbj_peaking_sos(fs: int, f0: float, gain_db: float, q: float = 1.2) -> np.ndarray:
    f0 = _clamp(float(f0), 20.0, 0.45 * fs)
    q = _clamp(float(q), 0.25, 10.0)
    a = 10.0 ** (float(gain_db) / 40.0)
    w0 = 2.0 * np.pi * f0 / fs
    cos_w0 = np.cos(w0)
    alpha = np.sin(w0) / (2.0 * q)

    b0 = 1.0 + alpha * a
    b1 = -2.0 * cos_w0
    b2 = 1.0 - alpha * a
    a0 = 1.0 + alpha / a
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha / a

    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


def _rbj_high_shelf_sos(fs: int, f0: float, gain_db: float, slope: float = 0.85) -> np.ndarray:
    f0 = _clamp(float(f0), 500.0, 0.45 * fs)
    slope = _clamp(float(slope), 0.2, 1.0)
    a = 10.0 ** (float(gain_db) / 40.0)
    w0 = 2.0 * np.pi * f0 / fs
    cos_w0 = np.cos(w0)
    sin_w0 = np.sin(w0)

    inner = max(0.0, (a + 1.0 / a) * (1.0 / slope - 1.0) + 2.0)
    alpha = (sin_w0 / 2.0) * np.sqrt(inner)
    two_sqrt_a_alpha = 2.0 * np.sqrt(a) * alpha

    b0 = a * ((a + 1.0) + (a - 1.0) * cos_w0 + two_sqrt_a_alpha)
    b1 = -2.0 * a * ((a - 1.0) + (a + 1.0) * cos_w0)
    b2 = a * ((a + 1.0) + (a - 1.0) * cos_w0 - two_sqrt_a_alpha)
    a0 = (a + 1.0) - (a - 1.0) * cos_w0 + two_sqrt_a_alpha
    a1 = 2.0 * ((a - 1.0) - (a + 1.0) * cos_w0)
    a2 = (a + 1.0) - (a - 1.0) * cos_w0 - two_sqrt_a_alpha

    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


def _one_pole_smooth(signal: np.ndarray, sr: int, tau_ms: float, init_val: float = 0.0) -> np.ndarray:
    tau_s = max(tau_ms * 0.001, 1e-4)
    a = float(np.exp(-1.0 / (tau_s * sr)))
    b = np.array([1.0 - a], dtype=np.float64)
    denom = np.array([1.0, -a], dtype=np.float64)
    zi = lfilter_zi(b, denom) * float(init_val)
    out, _ = lfilter(b, denom, signal, zi=zi)
    return out


def _encode_wav_pcm16(samples: np.ndarray, sample_rate: int) -> bytes:
    pcm16 = (np.clip(samples, -0.99, 0.99) * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


class VoiceFXProcessor:
    def __init__(self):
        self.ffmpeg_path = shutil.which("ffmpeg")
        if not self.ffmpeg_path:
            print("[VoiceFX Warning] 'ffmpeg' not found on PATH; bypassing audio FX.")
        elif not HAS_SCIPY:
            print("[VoiceFX Warning] 'scipy' missing (run: uv add scipy); bypassing audio FX.")
        else:
            print("[VoiceFX] Ready (clean 48 kHz EQ + soft dynamics)")

    def _decode_mp3_to_float32(self, mp3_bytes: bytes) -> np.ndarray | None:
        cmd = [
            self.ffmpeg_path,
            "-hide_banner",
            "-loglevel", "error",
            "-i", "pipe:0",
            "-vn",
            "-ac", "1",
            "-ar", str(PROCESS_SAMPLE_RATE),
            "-f", "f32le",
            "pipe:1",
        ]
        res = subprocess.run(
            cmd,
            input=mp3_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
        )
        if res.returncode != 0 or not res.stdout:
            err_msg = res.stderr.decode("utf-8", errors="replace").strip()[:200]
            print(f"[VoiceFX Warning] FFmpeg decode failed ({res.returncode}): {err_msg}")
            return None

        usable_len = (len(res.stdout) // 4) * 4
        if usable_len == 0:
            return None

        audio = np.frombuffer(res.stdout[:usable_len], dtype=np.float32).copy()
        if not np.all(np.isfinite(audio)):
            audio = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)
        return audio

    def _apply_eq(self, x: np.ndarray, sr: int, cfg: dict) -> np.ndarray:
        sections: list[np.ndarray] = []

        hp_hz = int(cfg.get("highpass_hz", 0))
        if hp_hz > 0:
            sections.append(butter(2, _clamp(hp_hz, 20.0, 0.45 * sr), btype="highpass", fs=sr, output="sos"))

        mud_cut_db = float(cfg.get("mud_cut_db", 0.0))
        if abs(mud_cut_db) > 0.05:
            sections.append(_rbj_peaking_sos(sr, 320.0, mud_cut_db, q=1.1))

        presence_db = float(cfg.get("presence_db", 0.0))
        if abs(presence_db) > 0.05:
            sections.append(_rbj_peaking_sos(sr, float(cfg.get("presence_hz", 2600.0)), presence_db, q=1.3))

        air_db = float(cfg.get("air_db", 0.0))
        if abs(air_db) > 0.05:
            sections.append(_rbj_high_shelf_sos(sr, float(cfg.get("air_hz", 8500.0)), air_db, slope=0.85))

        lp_hz = int(cfg.get("lowpass_hz", 0))
        if 1000 < lp_hz < 12000:
            sections.append(butter(2, _clamp(lp_hz, 1000.0, 0.45 * sr), btype="lowpass", fs=sr, output="sos"))

        if not sections:
            return x
        return sosfilt(np.vstack(sections), x).astype(np.float32, copy=False)

    def _apply_dynamics_and_limiter(self, x: np.ndarray, sr: int, cfg: dict) -> np.ndarray:
        y = x.astype(np.float64, copy=False)

        if cfg.get("compress", True):
            thresh_db = float(cfg.get("comp_threshold_db", -17.0))
            ratio = _clamp(float(cfg.get("comp_ratio", 2.0)), 1.0, 6.0)
            knee_db = _clamp(float(cfg.get("comp_knee_db", 6.0)), 1.0, 12.0)

            env_rms = np.sqrt(np.maximum(_one_pole_smooth(y * y, sr, tau_ms=10.0), 1e-12))
            level_db = 20.0 * np.log10(np.maximum(env_rms, 1e-6))

            over = level_db - thresh_db
            half_knee = knee_db * 0.5
            slope = 1.0 - (1.0 / ratio)

            gain_db = np.zeros_like(over)
            in_knee = (over > -half_knee) & (over < half_knee)
            above = over >= half_knee
            gain_db[in_knee] = -slope * ((over[in_knee] + half_knee) ** 2) / (2.0 * knee_db)
            gain_db[above] = -slope * over[above]

            smooth_gain = _one_pole_smooth(10.0 ** (gain_db / 20.0), sr, tau_ms=14.0, init_val=1.0)
            y = y * smooth_gain

        # Level active speech consistently across JP & EN presets
        target_rms_db = cfg.get("target_rms_db", -17.0)
        if target_rms_db is not None:
            active = y[np.abs(y) > 0.01]
            if active.size > int(sr * 0.05):
                cur_rms = float(np.sqrt(np.mean(active * active) + 1e-12))
                target_rms = 10.0 ** (float(target_rms_db) / 20.0)
                gain = _clamp(target_rms / cur_rms, 10.0 ** (-9.0 / 20.0), 10.0 ** (9.0 / 20.0))
                y = y * gain

        # Smooth C1 soft-clipper limiter
        ceiling = _clamp(float(cfg.get("limiter_ceiling", 0.92)), 0.70, 0.98)
        knee = min(0.84, ceiling - 0.03)
        headroom = ceiling - knee
        abs_y = np.abs(y)
        over_lim = abs_y > knee
        if np.any(over_lim):
            y = y.copy()
            y[over_lim] = np.sign(y[over_lim]) * (
                knee + headroom * np.tanh((abs_y[over_lim] - knee) / headroom)
            )

        return y.astype(np.float32, copy=False)

    def process_sync(self, mp3_bytes: bytes, cfg: dict | None) -> tuple[bytes, str]:
        """Returns (audio_bytes, mime_type). Falls back to raw MP3 on any error or bypass."""
        if not mp3_bytes or not cfg or not cfg.get("enabled", True):
            return mp3_bytes, "audio/mp3"
        if not self.ffmpeg_path or not HAS_SCIPY:
            return mp3_bytes, "audio/mp3"

        try:
            x = self._decode_mp3_to_float32(mp3_bytes)
            if x is None or x.size == 0:
                return mp3_bytes, "audio/mp3"

            x -= float(np.mean(x))
            x = self._apply_eq(x, PROCESS_SAMPLE_RATE, cfg)
            x = self._apply_dynamics_and_limiter(x, PROCESS_SAMPLE_RATE, cfg)

            y_out = resample_poly(x, 1, 2).astype(np.float32, copy=False)
            return _encode_wav_pcm16(y_out, OUTPUT_SAMPLE_RATE), "audio/wav"

        except Exception as exc:
            print(f"[VoiceFX Warning] Processing error: {exc}")
            return mp3_bytes, "audio/mp3"

    async def process(self, mp3_bytes: bytes, cfg: dict | None) -> tuple[bytes, str]:
        return await asyncio.to_thread(self.process_sync, mp3_bytes, cfg)


# ---------------------------------------------------------------------------
# Quick Audition Tool (reads your live TTS_PRESETS from character_config.py)
# Run: uv run python voice_fx.py
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import edge_tts
    from character_config import TTS_PRESETS

    SAMPLE_LINES = {
        "ja": "やっほー！今日も会えてうれしいな。ねえねえ、今日はどんな一日だった？",
        "en": "Hey there! I'm really glad you're back. Tell me, how was your day today?",
    }

    async def _audition():
        fx = VoiceFXProcessor()
        for lang_key, preset in TTS_PRESETS.items():
            text = SAMPLE_LINES.get(lang_key, "Hello!")
            comm = edge_tts.Communicate(
                text=text,
                voice=preset["tts_voice"],
                rate=preset["tts_rate"],
                pitch=preset["tts_pitch"],
            )
            raw = bytearray()
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    raw.extend(chunk["data"])

            raw_path = f"fx_test_{lang_key}_raw.mp3"
            with open(raw_path, "wb") as f:
                f.write(raw)

            t0 = time.perf_counter()
            out_bytes, mime = fx.process_sync(bytes(raw), preset["fx"])
            ms = (time.perf_counter() - t0) * 1000.0

            ext = "wav" if mime == "audio/wav" else "mp3"
            out_path = f"fx_test_{lang_key}.{ext}"
            with open(out_path, "wb") as f:
                f.write(out_bytes)

            print(f"[{lang_key}] {preset['tts_voice']} ({preset['tts_pitch']}, {preset['tts_rate']}) -> {out_path} in {ms:.1f} ms")

    asyncio.run(_audition())