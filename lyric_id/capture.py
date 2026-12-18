"""采集层：WASAPI 回环录系统声音（笔记本外放/扬声器场景）。

注意：这只在 Windows 上有效；安卓端要换成 MediaProjection（Android 10+）
或麦克风录音，见 README。
"""
from __future__ import annotations

import numpy as np

from .config import SAMPLE_RATE


def _pick_loopback(pa, pyaudio, device_name: str = "") -> dict:
    """挑回环设备：名字含 device_name 的优先，否则用默认扬声器对应的那个。"""
    loopbacks = list(pa.get_loopback_device_info_generator())
    if not loopbacks:
        raise RuntimeError("系统没有可用的 WASAPI 回环设备（放歌前先确认扬声器已启用）")
    if device_name:
        for d in loopbacks:
            if device_name.lower() in d["name"].lower():
                return d
    wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
    out = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
    for d in loopbacks:
        if out["name"] in d["name"]:
            return d
    return loopbacks[0]


def record_loopback(seconds: float = 10.0, device_name: str = "") -> np.ndarray:
    """录 N 秒系统声音，返回 16k 单声道 float32。"""
    import pyaudiowpatch as pyaudio

    pa = pyaudio.PyAudio()
    try:
        info = _pick_loopback(pa, pyaudio, device_name)
        rate = int(info["defaultSampleRate"])
        ch = max(1, int(info["maxInputChannels"]))
        stream = pa.open(format=pyaudio.paFloat32, channels=ch, rate=rate,
                         frames_per_buffer=1024, input=True,
                         input_device_index=info["index"])
        frames = int(rate * max(1.0, float(seconds)))
        chunks, got = [], 0
        while got < frames:
            n = min(8192, frames - got)
            chunks.append(np.frombuffer(stream.read(n, exception_on_overflow=False),
                                        dtype=np.float32))
            got += n
        stream.stop_stream()
        stream.close()

        data = np.concatenate(chunks) if chunks else np.zeros(1, dtype=np.float32)
        if ch > 1:
            data = data.reshape(-1, ch).mean(axis=1)
        if rate != SAMPLE_RATE:
            n = int(len(data) * SAMPLE_RATE / rate)
            data = np.interp(np.linspace(0, len(data) - 1, n),
                             np.arange(len(data)), data).astype(np.float32)
        return data
    finally:
        pa.terminate()
