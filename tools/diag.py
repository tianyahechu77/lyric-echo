r"""临时自动检测调试工具：一次性全链路体检，定位"放歌了但没识别"卡在哪一环。

体检项：
  1. 内存提交余量（bad allocation 根因）
  2. 回环设备逐个测能量（声音到底从哪个设备出）
  3. ASR 模型加载耗时
  4. 录 8 秒 → ASR 转文字（识别层）
  5. 歌词检索/网易云/Shazam 三路连通性（检索层）
用法： python tools\diag.py
"""
from __future__ import annotations

import ctypes
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402


def sec(title: str) -> None:
    print(f"\n===== {title} =====", flush=True)


def mem() -> None:
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(m)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    print(f"物理可用 {m.ullAvailPhys / 2**30:.2f}GB  提交可用 {m.ullAvailPageFile / 2**30:.2f}GB"
          f"（上限 {m.ullTotalPageFile / 2**30:.2f}GB）")
    ok = m.ullAvailPageFile / 2**30 > 2.0
    print("→ " + ("OK，够加载模型" if ok else "不足！模型加载会 bad allocation"))


def devices() -> str:
    import pyaudiowpatch as pyaudio

    best_name, best_rms = "", -1.0
    pa = pyaudio.PyAudio()
    wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
    out = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
    print(f"默认输出：{out['name']}")
    for d in pa.get_loopback_device_info_generator():
        res: list = []

        def probe(dev=d, r=res):
            p2 = pyaudio.PyAudio()
            try:
                st = p2.open(format=pyaudio.paFloat32, channels=2,
                             rate=int(dev["defaultSampleRate"]), frames_per_buffer=1024,
                             input=True, input_device_index=dev["index"])
                data = np.frombuffer(st.read(int(dev["defaultSampleRate"] * 3),
                                             exception_on_overflow=False), dtype=np.float32)
                st.stop_stream()
                st.close()
                r.append(float(np.sqrt(np.mean(data ** 2))))
            except Exception as e:
                r.append(f"ERR {e}")
            finally:
                p2.terminate()

        t = threading.Thread(target=probe, daemon=True)
        t.start()
        t.join(timeout=10)
        if t.is_alive():
            print(f"  {d['name'][:55]:57s} → 无活跃音频流")
        elif res and isinstance(res[0], float):
            print(f"  {d['name'][:55]:57s} → RMS={res[0]:.4f}")
            if res[0] > best_rms:
                best_name, best_rms = d["name"], res[0]
        else:
            print(f"  {d['name'][:55]:57s} → {res}")
    pa.terminate()
    if best_rms < 0.004:
        print("→ 所有设备都太安静：歌没在放 / 输出被切到别的设备 / 被独占")
    else:
        print(f"→ 声音在：{best_name}")
    return best_name if best_rms >= 0.004 else ""


def model() -> None:
    from lyric_id.asr import Recognizer

    t0 = time.time()
    rec = Recognizer()
    print(f"→ 模型加载 OK（{time.time() - t0:.1f}s）")
    global _REC
    _REC = rec


_REC = None


def listen() -> str:
    from lyric_id.asr import rms
    from lyric_id.capture import record_loopback

    print("录 8 秒系统声音…")
    audio = record_loopback(8.0)
    r = rms(audio)
    print(f"能量 {r:.4f}  长度 {len(audio) / 16000:.1f}s")
    if r < 0.004:
        print("→ 采不到声音（能量门限 0.004）")
        return ""
    text = _REC.transcribe(audio)
    print(f"ASR 文本：{text[:60]}{'…' if len(text) > 60 else ''}")
    return text or ""


def net(text: str) -> None:
    from lyric_id.fusion import identify

    t0 = time.time()
    cands = identify(text, top_k=3) if text else []
    print(f"融合识别耗时 {time.time() - t0:.1f}s")
    if not cands:
        print("→ 无候选（检查网络/歌词库）")
        return
    for c in cands:
        print(f"  {c.get('title','')} — {c.get('artist','')}"
              f"  [分 {c.get('score', 0):.2f} 路线 {c.get('routes','')}]")
    print(f"→ top1 置信度 {cands[0].get('confidence', 0):.2f}")


def main() -> None:
    sec("1/5 内存")
    mem()
    sec("2/5 声音去向（逐回环设备 3 秒 RMS）")
    devices()
    sec("3/5 ASR 模型")
    model()
    sec("4/5 实采 8 秒 + ASR")
    text = listen()
    sec("5/5 融合检索（歌词+旋律+Shazam）")
    net(text)
    print("\n体检完成。哪一环标着'不足/无/太安静'，问题就在哪。", flush=True)


if __name__ == "__main__":
    main()
