"""离线语音识别（sherpa-onnx）——把一段歌声转成歌词文本。

模型按目录自动识别：
  fire-red*   → FireRedASR2 CTC（中文歌声最强档，官方标注擅长演唱歌词）
  sense-voice*→ SenseVoice-small（轻、抗噪、中英日韩粤）
  paraformer* → Paraformer（中文语音，快）
  whisper*    → Whisper（多语种，中文歌词一般，但最通用）
其它模型只要目录里有 model.onnx/model.int8.onnx + tokens.txt 也能按 sense-voice 方式试。
"""
from __future__ import annotations

import wave
from pathlib import Path
from typing import Optional

import numpy as np

from .config import MODEL_DIR, SAMPLE_RATE


def _pick_file(d: Path, *names: str) -> Optional[Path]:
    for n in names:
        p = d / n
        if p.is_file():
            return p
    return None


def find_model(model_dir: Optional[str | Path] = None) -> Path:
    """挑一个可用模型目录：显式指定 > 优先 fire-red > funasr-nano > sense-voice > paraformer > whisper。"""
    if model_dir:
        d = Path(model_dir)
        if not d.is_absolute():
            d = MODEL_DIR / d
        return d
    cands = [p for p in sorted(MODEL_DIR.glob("*")) if p.is_dir()]
    cands = [p for p in cands if (_pick_file(p, "model.int8.onnx", "model.onnx")
                                 or _pick_file(p, "encoder.int8.onnx", "encoder.onnx"))]
    order = ("fire-red", "funasr-nano", "sense-voice", "paraformer", "whisper")
    for key in order:
        for p in cands:
            if key in p.name.lower():
                return p
    if cands:
        return cands[0]
    raise FileNotFoundError(f"{MODEL_DIR} 下没有可用模型（需要 model.int8.onnx + tokens.txt）")


def load_wav(path: str | Path) -> np.ndarray:
    """读 16bit PCM wav，转 16k 单声道 float32。"""
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        sw = w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if sw != 2:
        raise ValueError("只支持 16bit PCM wav")
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    if sr != SAMPLE_RATE:
        n = int(len(data) * SAMPLE_RATE / sr)
        data = np.interp(np.linspace(0, len(data) - 1, n), np.arange(len(data)), data).astype(np.float32)
    return data


def rms(samples: np.ndarray) -> float:
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(samples.astype(np.float64)))))


class Recognizer:
    """sherpa-onnx 离线识别器（首次调用才加载模型）。"""

    def __init__(self, model_dir: Optional[str | Path] = None, num_threads: int = 2) -> None:
        import sherpa_onnx as so

        self.dir = find_model(model_dir)
        self.kind = self._detect_kind(self.dir)
        tokens = _pick_file(self.dir, "tokens.txt")
        if tokens is None:
            raise FileNotFoundError(f"{self.dir} 缺 tokens.txt")
        num_threads = max(1, int(num_threads))

        if self.kind == "fire-red":
            model = _pick_file(self.dir, "model.int8.onnx", "model.onnx")
            self._rec = so.OfflineRecognizer.from_fire_red_asr_ctc(
                model=str(model), tokens=str(tokens), num_threads=num_threads)
        elif self.kind == "sense-voice":
            model = _pick_file(self.dir, "model.int8.onnx", "model.onnx")
            self._rec = so.OfflineRecognizer.from_sense_voice(
                model=str(model), tokens=str(tokens), num_threads=num_threads,
                language="zh", use_itn=True)
        elif self.kind == "paraformer":
            model = _pick_file(self.dir, "model.int8.onnx", "model.onnx")
            self._rec = so.OfflineRecognizer.from_paraformer(
                model=str(model), tokens=str(tokens), num_threads=num_threads)
        elif self.kind == "whisper":
            enc = _pick_file(self.dir, "encoder.int8.onnx", "encoder.onnx")
            dec = _pick_file(self.dir, "decoder.int8.onnx", "decoder.onnx")
            self._rec = so.OfflineRecognizer.from_whisper(
                encoder=str(enc), decoder=str(dec), tokens=str(tokens),
                language="zh", task="transcribe", num_threads=num_threads)
        else:
            model = _pick_file(self.dir, "model.int8.onnx", "model.onnx")
            self._rec = so.OfflineRecognizer.from_sense_voice(
                model=str(model), tokens=str(tokens), num_threads=num_threads, language="zh")

    @staticmethod
    def _detect_kind(d: Path) -> str:
        name = d.name.lower()
        for key in ("fire-red", "funasr-nano", "sense-voice", "paraformer", "whisper"):
            if key in name:
                return "whisper" if key == "whisper" else key
        if _pick_file(d, "encoder.onnx", "encoder.int8.onnx"):
            return "whisper"
        return "sense-voice"

    def transcribe(self, samples: np.ndarray) -> str:
        if samples is None or samples.size == 0:
            return ""
        stream = self._rec.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples.astype(np.float32))
        self._rec.decode_stream(stream)
        return (stream.result.text or "").strip()
