"""系统声音回环采集（WASAPI loopback，经 PyAudioWPatch）→ 16 kHz 单声道 float32 音频块。

采集实现要点（实测得出，勿随意改）：
- WASAPI 回环在“系统没有在渲染音频”时会**停流**：stream.read() 直接阻塞、不返回静音数据。
  因此读流放在独立 daemon 线程里，QThread 主循环只做非阻塞取队列；
  超过 _STALL_SEC 没有新数据就按“静音/暂停”处理（电平落到下限、歌词计时冻结）。
- 硬件流是设备原生采样率（本机 48000 Hz / 2 声道），块内均值降声道 + 低通后线性插值降到 16 kHz。
"""
from __future__ import annotations

import queue
import threading
import time
from collections import deque
from typing import List, Optional, Tuple

import numpy as np
import pyaudiowpatch as pyaudio
from PySide6.QtCore import QThread, Signal

SAMPLE_RATE = 16000
BLOCK = 320          # 20 ms @16k（对外语义，get_clip 按采样点计）
_HW_BLOCK_SEC = 0.05  # 从硬件流一次读 50 ms
_STALL_SEC = 0.6      # 超过该时长没有新数据 ⇒ 视为静音/暂停
_RESTART_SEC = 20.0   # 连续这么久一点数据都读不到 ⇒ 回环流已死，重建（实测：静音后恢复播放，read 会永久阻塞）
_GAP_SEC = 0.7        # 块间空隙超过这么久 ⇒ 音频中断过（多半切歌），清缓冲并通知重识别（0.4 会被正常的 WASAPI 抖动误触发）


def _clean_name(name: str) -> str:
    return (name or "").replace(" [Loopback]", "").strip()


def _default_output_name(p) -> str:
    wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    idx = int(wasapi["defaultOutputDevice"])
    if idx < 0:
        return ""
    return str(p.get_device_info_by_index(idx)["name"])


def _loopback_list(p) -> List[dict]:
    return [info for info in p.get_loopback_device_info_generator()]


def _find_loopback(p, name: str = "") -> dict:
    loopbacks = _loopback_list(p)
    if not loopbacks:
        raise RuntimeError("没有找到可用的系统回环设备")
    if name:
        for info in loopbacks:                       # 先精确匹配
            if _clean_name(info["name"]) == _clean_name(name):
                return info
        for info in loopbacks:                       # 再子串匹配（兼容旧配置里的 soundcard 名字）
            if _clean_name(name) in _clean_name(info["name"]) or _clean_name(info["name"]) in _clean_name(name):
                return info
    out_name = _default_output_name(p)
    for info in loopbacks:
        if out_name and out_name in info["name"]:
            return info
    return loopbacks[0]


def list_loopback_devices() -> List[str]:
    """枚举可录制的 WASAPI 回环设备（返回去掉 [Loopback] 后缀的友好名字）。"""
    p = None
    try:
        p = pyaudio.PyAudio()
        return [_clean_name(str(i["name"])) for i in _loopback_list(p)]
    except Exception:
        return []
    finally:
        if p is not None:
            try:
                p.terminate()
            except Exception:
                pass


def default_loopback_name() -> str:
    p = None
    try:
        p = pyaudio.PyAudio()
        return _clean_name(_find_loopback(p)["name"])
    except Exception:
        return ""
    finally:
        if p is not None:
            try:
                p.terminate()
            except Exception:
                pass


def to_wav_bytes(samples: np.ndarray, samplerate: int = SAMPLE_RATE) -> bytes:
    """float32 [-1,1] -> 16bit PCM WAV bytes。"""
    import io
    import wave

    x = np.asarray(samples, dtype=np.float32)
    x = np.clip(x, -1.0, 1.0)
    pcm = (x * 32767.0).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(samplerate)
        w.writeframes(pcm)
    return buf.getvalue()


def rms_db(samples: np.ndarray) -> float:
    if samples is None or len(samples) == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    return 20.0 * np.log10(rms + 1e-9)


class AudioCapture(QThread):
    levelChanged = Signal(float)      # 当前电平 dBFS
    activeChanged = Signal(bool)      # 是否“有歌可识别”（有人声/乐器）
    playingChanged = Signal(bool)     # 是否“在出声音”（用于歌词计时，阈值更严）
    discontinuity = Signal()          # 音频中间断过（切歌 / 暂停后恢复 / 跳曲）
    failed = Signal(str)

    def __init__(self, device: str = "", silence_db: float = -52.0, silence_hold: float = 2.0,
                 pause_db: float = -74.0):
        super().__init__()
        self.device = device or ""
        self.silence_db = silence_db
        self.silence_hold = silence_hold
        self.pause_db = pause_db
        self._stop = threading.Event()
        self._reader_thread = None
        self._lock = threading.Lock()
        self._blocks: deque = deque(maxlen=4000)
        self._total = 0
        self._last_end = 0.0
        self._last_block_t = 0.0
        self._last_rx = 0.0
        self._last_reopen = 0.0
        self._last_db = -120.0
        self._active = False
        self._clock_active = False
        self._level = -120.0
        self._quiet_since = 0.0
        self._pause_since = 0.0
        self._seen_sound = False     # 是否真的响过（避免启动瞬间被算成“刚静音”的余韵）
        self._seen_clock = False
        self._running = False
        # 硬件侧
        self._q: "queue.Queue" = queue.Queue()
        self._pa = None
        self._stream = None
        self._rate = 48000
        self._ch = 2
        self._frames = 2400
        self._ratio = 3.0

    # ---------------------------------------------------------------- 采集
    def _open(self) -> None:
        self._pa = pyaudio.PyAudio()
        dev = _find_loopback(self._pa, self.device)
        self._rate = int(dev["defaultSampleRate"])
        self._ch = max(1, int(dev["maxInputChannels"]))
        self._frames = max(1, int(self._rate * _HW_BLOCK_SEC))
        self._ratio = float(self._rate) / SAMPLE_RATE
        self._stream = self._pa.open(
            format=pyaudio.paInt16,
            channels=self._ch,
            rate=self._rate,
            input=True,
            input_device_index=int(dev["index"]),
            frames_per_buffer=self._frames,
        )

    def _reader(self) -> None:
        """阻塞读流（WASAPI 无音频渲染时会卡在这里，属正常）。"""
        stream = self._stream
        frames = self._frames
        while not self._stop.is_set():
            try:
                data = stream.read(frames, exception_on_overflow=False)
            except Exception as e:  # 设备被拔/被独占/流被关闭
                if not self._stop.is_set():
                    self._q.put(("error", str(e)))
                return
            self._q.put(("data", data))

    def _resample(self, raw: np.ndarray) -> np.ndarray:
        if self._ratio == 1.0:
            return raw
        win = max(1, int(round(self._ratio)))
        if win > 1 and raw.size >= win:
            k = np.ones(win, dtype=np.float32) / float(win)
            raw = np.convolve(raw, k, mode="same")
        n = int(raw.size / self._ratio)
        if n <= 0:
            return np.empty(0, dtype=np.float32)
        idx = np.arange(n, dtype=np.float64) * self._ratio + (self._ratio - 1.0) / 2.0
        return np.interp(idx, np.arange(raw.size, dtype=np.float64), raw).astype(np.float32)

    def _handle_block(self, data, now: float) -> None:
        arr = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
        if self._ch > 1 and arr.size >= self._ch:
            arr = arr.reshape(-1, self._ch).mean(axis=1)
        arr = self._resample(arr)
        if arr.size == 0:
            return
        if self._last_block_t and now - self._last_block_t > _GAP_SEC:
            with self._lock:      # 中间有停顿：旧缓冲已经对不上时间轴，丢弃
                self._blocks.clear()
                self._total = 0
            if self._seen_sound:
                self.discontinuity.emit()   # 通知识别层：可能切歌了，尽快重新确认
        with self._lock:
            self._blocks.append((now, arr.copy()))
            self._last_end = now
            self._total += len(arr)
            while self._total > SAMPLE_RATE * 25 and len(self._blocks) > 2:
                self._total -= len(self._blocks.popleft()[1])
        self._last_block_t = now
        db = float(rms_db(arr))
        # 数字静音时 db 是很小的负数（如 -180），直接落到下限；乘系数衰减会从 -120 “升”到 0
        self._last_db = db if db > -100 else -120.0

    def run(self) -> None:
        try:
            self._open()
            self._running = True
            self._reader_thread = threading.Thread(target=self._reader, daemon=True)
            self._reader_thread.start()
        except Exception as e:
            self._running = False
            self.failed.emit(f"音频采集失败：{e}")
            self._close()
            return

        last_emit = 0.0
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                while True:  # 把队列里的块全部取完，避免积压
                    try:
                        item = self._q.get_nowait()
                    except queue.Empty:
                        break
                    if item[0] == "error":
                        self.failed.emit(f"音频采集失败：{item[1]}")
                        self._stop.set()
                        break
                    self._last_rx = now
                    self._handle_block(item[1], now)

                stalled = True if not self._last_rx else (now - self._last_rx) > _STALL_SEC

                # 看门狗：长时间一个字节都读不到 ⇒ 重建回环流。
                # 实测故障：歌曲间隙静音后 WASAPI 停流，恢复播放时 read 仍永久阻塞，
                # 表现为“放着歌但歌词一直卡在上一句”，这里自动重连。
                if self._last_rx and (now - self._last_rx) > _RESTART_SEC \
                        and (now - self._last_reopen) > _RESTART_SEC:
                    self._last_reopen = now
                    self._reopen()

                db = -120.0 if stalled else self._last_db

                # 识别用阈值（较松，允许 2s 余韵）
                active = bool(db > self.silence_db)
                if active:
                    self._quiet_since = 0.0
                    self._seen_sound = True
                elif not self._seen_sound:
                    self._quiet_since = 0.0        # 还没响过，不进入余韵
                elif self._quiet_since == 0.0:
                    self._quiet_since = now
                is_active = bool(active or (
                    self._quiet_since > 0 and (now - self._quiet_since) < self.silence_hold
                ))
                if is_active != self._active:
                    self._active = is_active
                    self.activeChanged.emit(is_active)

                # 计时用更严的阈值：数字静音（暂停/播放结束）才冻结歌词
                clock_on = bool(db > self.pause_db)
                if clock_on:
                    self._pause_since = 0.0
                    self._seen_clock = True
                elif not self._seen_clock:
                    self._pause_since = 0.0
                elif self._pause_since == 0.0:
                    self._pause_since = now
                clock_playing = bool(clock_on or (
                    self._pause_since > 0 and (now - self._pause_since) < 1.5
                ))
                if clock_playing != self._clock_active:
                    self._clock_active = clock_playing
                    self.playingChanged.emit(clock_playing)

                self._level = db
                if now - last_emit > 0.1:
                    last_emit = now
                    self.levelChanged.emit(float(db))
                time.sleep(0.03)
        finally:
            self._running = False
            self._close()

    def _reopen(self) -> None:
        """重建回环流（WASAPI 静音后可能永久阻塞，只能弃流重开）。"""
        self._close()          # 旧流在独立线程里关，不会卡住本线程
        time.sleep(0.5)        # 给旧 PyAudio 实例一点释放时间
        try:
            self._open()
            self._last_rx = time.monotonic()
            self._reader_thread = threading.Thread(target=self._reader, daemon=True)
            self._reader_thread.start()
        except Exception as e:  # 设备被独占/拔掉时重试即可，不致命（20 秒后自动再试）
            self.failed.emit(f"音频流重建失败（将自动重试）：{e}")

    def _close(self, wait: float = 8.0) -> None:
        """停流 → 等读线程退出 → 再释放 PyAudio。

        以前是“边读边关”：读线程还卡在 WASAPI 的 read 里，另一个线程就
        stop_stream/close/terminate，实测会踩到已释放的 COM 对象，直接把整个
        进程打崩（事件日志：pythonw.exe + AUDIOSES.DLL，0xc0000005）。
        现在按顺序来，并且必须等旧的关干净了才允许开新的流。
        """
        pa, stream = self._pa, self._stream
        reader = self._reader_thread
        self._pa = None
        self._stream = None
        self._reader_thread = None
        done = threading.Event()

        def work():
            try:
                if stream is not None:
                    try:
                        stream.stop_stream()
                    except Exception:
                        pass
                    if reader is not None and reader.is_alive() and reader is not threading.current_thread():
                        reader.join(3.0)      # 等卡住的 read 返回/抛错退出
                    try:
                        stream.close()
                    except Exception:
                        pass
            finally:
                try:
                    if pa is not None:
                        pa.terminate()
                except Exception:
                    pass
                done.set()

        threading.Thread(target=work, daemon=True).start()
        try:
            done.wait(max(0.0, float(wait)))
        except Exception:
            pass

    def stop(self) -> None:
        self._stop.set()
        self.wait(2000)
        self._close()

    # ---------------------------------------------------------------- 取音频
    def get_clip(self, seconds: float = 12.0, since: float = 0.0) -> Tuple[Optional[np.ndarray], float, float]:
        """返回 (音频, 这段音频起始的 monotonic 时间, 实际时长)。

        since > 0 时只取“该时间点之后”的音频（用于识别失败后只用新音频重试，
        避免一段片头里混着上一首歌的尾巴，Shazam 总会匹配到旧歌）。
        """
        need = int(seconds * SAMPLE_RATE)
        with self._lock:
            blocks = list(self._blocks)
            last_end = self._last_end
        if not blocks or not last_end:
            return None, 0.0, 0.0
        chunks = []
        got = 0
        for _t, arr in reversed(blocks):
            if since and _t < since:
                break
            chunks.append(arr)
            got += len(arr)
            if got >= need:
                break
        if not chunks:
            return None, 0.0, 0.0
        clip = np.concatenate(list(reversed(chunks)))
        if len(clip) > need:
            clip = clip[-need:]
        start = last_end - len(clip) / SAMPLE_RATE
        return clip, start, len(clip) / SAMPLE_RATE

    @property
    def active(self) -> bool:
        return self._active

    @property
    def clock_active(self) -> bool:
        return self._clock_active

    @property
    def level(self) -> float:
        return self._level

    @property
    def running(self) -> bool:
        return self._running

