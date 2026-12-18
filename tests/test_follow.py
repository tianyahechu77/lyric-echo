"""歌词跟随 LyricFollower 的离线单测（纯文本，不碰 ASR/网络）。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lyric_id.lyric_follow import LyricFollower   # noqa: E402
from lyric_id.online import fetch_lrc_ts          # noqa: E402

LRC = [
    (0.0, "海浪无声将夜幕深深淹没"),
    (5.0, "漫过天空尽头的角落"),
    (10.0, "大鱼在梦境的缝隙里游过"),
    (15.0, "凝望你沉睡的轮廓"),
    (22.0, "看海天一色 听风起雨落"),
    (28.0, "执子手吹散苍茫茫烟波"),
    (35.0, "大鱼的翅膀 已经太辽阔"),
    (41.0, "我松开时间的绳索"),
]

FAIL = 0


def check(name: str, cond: bool) -> None:
    global FAIL
    print(("PASS " if cond else "FAIL "), name)
    if not cond:
        FAIL += 1


f = LyricFollower(LRC)

# 1) 从头按顺序跟随
check("初始在第0行", f.pos == 0)
f.update("海浪无声将夜幕深深淹没", now=1.0)
check("第0句定位", f.pos == 0)
changed = f.update("漫过天空尽头的角落", now=6.0)
check("前进到第1行且报告变化", changed and f.pos == 1)

# 2) ASR 错字（同音）仍能定位
f.update("大鱼在梦境的逢隙里游过", now=11.0)
check("ASR错字仍定位到第2行", f.pos == 2)

# 3) 一个窗口横跨两行 → 落在起始行
f.update("凝望你沉睡的轮廓看海天一色", now=16.0)
check("跨行窗口定位到第3行", f.pos == 3)

# 4) 快进（漏听）能大跳
f.update("我松开时间的绳索", now=43.0)
check("漏听大跳到最后一行", f.pos == 7)

# 5) 间奏/ASR 空窗：按时间内推
f2 = LyricFollower(LRC)
f2.update("海浪无声将夜幕深深淹没", now=100.0)
moved = f2.update("", now=112.0)          # 12 秒后应推到第2行(10.0s)
check("空窗按时间内推进行", moved and f2.pos == 2)
f2.update("", now=130.0)                  # 30 秒 → 推到第5行(28.0s)
check("长时间空窗推到第5行", f2.pos == 5)

# 6) 垃圾文本不应乱跳
f3 = LyricFollower(LRC)
f3.update("大鱼在梦境的缝隙里游过", now=10.0)
f3.update("嗯啊哦这个这个", now=12.0)
check("垃圾文本不打乱行号", f3.pos == 2)

# 7) view 结构
rows = f3.view(back=1, fwd=1)
check("view 含前一行与后一行",
      rows[0][0] == 1 and rows[-1][0] == 3 and rows[1][2] is True)

# 8) mmss 格式
check("mmss 格式正确", f3.mmss() == "00:10")

# 9) fetch_lrc_ts 真接口（联网，失败只提示不算 FAIL）
rows = fetch_lrc_ts(186016)      # 大鱼
if rows:
    ok = all(isinstance(t, float) and isinstance(x, str) for t, x in rows)
    check("fetch_lrc_ts 返回(秒,文本)升序", ok and rows == sorted(rows, key=lambda r: r[0]))
else:
    print("SKIP fetch_lrc_ts（网络不可用）")

print("ALL OK" if FAIL == 0 else f"{FAIL} FAILED")
sys.exit(1 if FAIL else 0)
