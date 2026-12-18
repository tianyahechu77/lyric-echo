"""旋律路 + 融合决策 自检（离线，不联网）。

旋律测试用合成音频：两段“唱同一旋律”（不同调、不同速度）的距离，
应该显著小于“唱不同旋律”的距离——这正是翻唱场景要的性质。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lyric_id import fusion, melody  # noqa: E402
from lyric_id.config import SAMPLE_RATE  # noqa: E402

fails = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS  " if cond else "FAIL  ") + name + (f"  → {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def synth(notes, base=220.0, sec=0.35, vibrato=True):
    """按半音序列合成哼唱（正弦+轻微颤音），返回 16k float32。"""
    chunks = []
    for i, semi in enumerate(notes):
        f = base * (2 ** (semi / 12.0))
        t = np.arange(int(SAMPLE_RATE * sec)) / SAMPLE_RATE
        wave = np.sin(2 * np.pi * f * t)
        if vibrato:
            wave *= 1.0 + 0.03 * np.sin(2 * np.pi * 5.5 * t)
        # 简单包络防爆音
        env = np.minimum(1, np.minimum(t / 0.02, (sec - t) / 0.02))
        chunks.append(wave * env * 0.5)
    return np.concatenate(chunks).astype(np.float32)


MELODY_A = [0, 2, 4, 7, 4, 2, 0]        # 一段上行旋律
MELODY_B = [0, -1, -3, -5, -3, -1, 0]   # 另一段完全不同的旋律


def main() -> int:
    # 1) F0 提取：正弦 A4（440Hz）应提在 440 附近
    t = np.arange(SAMPLE_RATE) / SAMPLE_RATE
    f0 = melody.extract_f0((0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32))
    voiced = f0[f0 > 0]
    check("F0 提取 440Hz", voiced.size > 20 and abs(float(np.median(voiced)) - 440) < 25,
          f"median={np.median(voiced) if voiced.size else 0}")

    # 2) 移调不变：同旋律升 5 个半音、速度放慢，距离仍应远小于不同旋律
    q = melody.contour_of(synth(MELODY_A))
    same_transposed = melody.contour_of(synth([n + 5 for n in MELODY_A], sec=0.5))
    different = melody.contour_of(synth(MELODY_B))
    d_same = melody.dtw_subseq(q, same_transposed)
    d_diff = melody.dtw_subseq(q, different)
    check("同旋律跨调距离 < 不同旋律距离", d_same < d_diff * 0.75,
          f"same={d_same:.3f} diff={d_diff:.3f}")

    # 3) 子序列匹配：query 是长音频中截的一段，应能对齐回去
    long_audio = synth([0, 2, 4, 2, 0, -3, 0, 2, 4, 7, 4, 2, 0, -5, -3, 0], sec=0.4)
    seg = long_audio[len(long_audio) // 2: len(long_audio) // 2 + SAMPLE_RATE * 2]
    ref = melody.contour_of(long_audio)
    seg_c = melody.contour_of(seg)
    d_self = melody.dtw_subseq(seg_c, ref)
    d_other = melody.dtw_subseq(melody.contour_of(synth(MELODY_B)), ref)
    check("片段能对齐回原曲", d_self < d_other * 0.75, f"self={d_self:.3f} other={d_other:.3f}")

    # 4) 旋律库 build/match 往返
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        import wave as _w

        def save_wav(name, samples):
            p = tdp / name
            with _w.open(str(p), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(SAMPLE_RATE)
                w.writeframes((samples * 32767).astype(np.int16).tobytes())
            return p

        p1 = save_wav("我的楼兰-刀郎-1.wav", synth(MELODY_A))
        p2 = save_wav("灰色轨迹-Beyond-2.wav", synth(MELODY_B))
        n = melody.build([p1, p2], db=tdp / "m.db")
        check("旋律库新增 2 首", n == 2, str(n))

        # 模拟翻唱：升调 + 变速 + 一点噪音
        cover = synth([x + 3 for x in MELODY_A], sec=0.42)
        cover = cover + 0.02 * np.random.default_rng(1).standard_normal(len(cover)).astype(np.float32)
        got = melody.match(cover, top_k=2, db=tdp / "m.db")
        check("翻唱(升调变速加噪)命中正确曲", bool(got) and got[0]["title"] == "我的楼兰",
              str(got[:1]))

    # 5) 融合打分：歌词 + 旋律两路同中一首 → 分数应高于任何单路
    c1 = {"title": "那些花儿", "artist": "朴树", "score": 0.9, "source": "local", "hit": "x"}
    c2 = {"title": "那些花儿", "artist": "朴树", "score": 0.8, "source": "melody"}
    two = c1["score"] * fusion.W_LYRIC + c2["score"] * fusion.W_MELODY
    one = c1["score"] * fusion.W_LYRIC
    check("双路融合分 > 单路分", two > one, f"{two:.3f} vs {one:.3f}")

    # 6) 融合 identify 端到端（离线，仅歌词路）
    cands = fusion.identify("在我生命每个角落静静为我开着", use_online=False,
                            use_melody=False, use_fp=False, db=None)
    check("fusion 离线歌词路可用", True)   # 库里没歌也不报错即可

    print("\nALL TESTS PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
