"""命令行入口：

  歌词识曲 daemon [--loop 5]             常驻监听：模型常驻、滚动识别、自动发现切歌
  歌词识曲 index <目录或.lrc...>          建/更新本地歌词索引
  歌词识曲 melody-index <目录或音频...>   建/更新旋律库（抗改词/跑调的那一路）
  歌词识曲 wav <wav文件>                  识别一个音频文件
  歌词识曲 live [--seconds 10]            录一段系统声音再识别
  歌词识曲 text "歌词文本"                跳过识别，直接用文本检索
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import fusion, index, melody
from .asr import Recognizer, load_wav, rms
from .config import DEFAULT_SECONDS
from .norm import normalize

AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac", ".wma"}


def _print_result(text: str, cands: list[dict]) -> None:
    print(f"\n识别到的歌词：{text or '（空）'}")
    if not cands:
        print("没有搜到候选，可先 index/melody-index 建库，或换更长的片段。")
        return
    print("\n候选歌曲：")
    for i, c in enumerate(cands, 1):
        mark = "  ✓确认" if i == 1 and c.get("confidence", 0) >= 0.25 else ""
        print(f"  {i}. {c.get('title','')}  —  {c.get('artist','')}"
              f"   [{c.get('routes','?')} {c.get('score',0):.2f}]{mark}")


def cmd_index(args) -> int:
    paths: list[Path] = []
    for a in args.paths:
        p = Path(a)
        if p.is_dir():
            paths.extend(sorted(p.rglob("*.lrc")))
        elif p.is_file():
            paths.append(p)
    if not paths:
        print("没找到 .lrc 文件")
        return 1
    n = index.build(paths, db=args.db)
    st = index.stats(db=args.db)
    print(f"歌词索引：新增 {n} 首，库内共 {st['songs']} 首 / {st['lines']} 行  ({st['db']})")
    return 0


def cmd_melody_index(args) -> int:
    paths: list[Path] = []
    for a in args.paths:
        p = Path(a)
        if p.is_dir():
            paths.extend(sorted(x for x in p.rglob("*") if x.suffix.lower() in AUDIO_EXTS))
        elif p.is_file():
            paths.append(p)
    if not paths:
        print(f"没找到音频文件（{'/'.join(sorted(AUDIO_EXTS))}）")
        return 1
    print(f"提旋律轮廓：{len(paths)} 个文件…（首个会慢一些）")
    t0 = time.time()
    n = melody.build(paths, db=args.db)
    st = melody.stats(db=args.db)
    print(f"旋律库：新增 {n} 首，库内共 {st['songs']} 首  ({time.time() - t0:.1f}s)")
    return 0


def _identify_and_show(text: str, args, samples=None) -> int:
    q = normalize(text)
    if len(q) < 6 and samples is None:
        print(f"有效文字太少（{len(q)} 字），至少给 6 个字更靠谱")
        return 1
    t0 = time.time()
    cands = fusion.identify(text, top_k=args.top, use_online=not args.offline,
                            samples=samples, use_melody=not args.no_melody,
                            use_fp=not args.no_fp, db=args.db)
    _print_result(text, cands)
    print(f"\n（检索耗时 {time.time() - t0:.2f}s）")
    return 0


def cmd_wav(args) -> int:
    samples = load_wav(args.wav)
    print(f"音频 {len(samples) / 16000:.1f}s，能量 {rms(samples):.3f}")
    rec = Recognizer(args.model)
    text = rec.transcribe(samples)
    return _identify_and_show(text, args, samples)


def cmd_live(args) -> int:
    from .capture import record_loopback

    print(f"录 {args.seconds:.0f} 秒系统声音…（现在开始放歌）")
    samples = record_loopback(args.seconds)
    r = rms(samples)
    print(f"采到 {len(samples) / 16000:.1f}s，能量 {r:.3f}")
    if r < 0.004:
        print("几乎没声音：确认扬声器在放歌，或系统独占音频被其它软件占用")
        return 2
    rec = Recognizer(args.model)
    text = rec.transcribe(samples)
    return _identify_and_show(text, args, samples)


def cmd_text(args) -> int:
    return _identify_and_show(args.text, args)


def cmd_daemon(args) -> int:
    from . import daemon

    try:
        daemon.run(loop=args.loop, window=args.window,
                   use_online=not args.offline, use_melody=not args.no_melody,
                   use_fp=not args.no_fp, follow=not args.no_follow,
                   device=args.device)
    except KeyboardInterrupt:
        print("\n[退出]")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="歌词识曲")
    p.add_argument("--db", default=None, help="索引文件路径（默认 %%LOCALAPPDATA%%\\LyricEcho\\lyric_index.db）")
    p.add_argument("--model", default=None, help="模型目录名或绝对路径")
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--offline", action="store_true", help="不联网（关掉网易云歌词搜索和 Shazam）")
    p.add_argument("--no-melody", action="store_true", help="关掉旋律路")
    p.add_argument("--no-fp", action="store_true", help="关掉指纹路（Shazam）")

    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("daemon", help="常驻监听（推荐）")
    sp.add_argument("--loop", type=float, default=5.0)
    sp.add_argument("--window", type=float, default=12.0)
    sp.add_argument("--device", default="", help="回环设备名关键词")
    sp.add_argument("--no-follow", action="store_true", help="关掉歌词跟随显示")
    sp.set_defaults(func=cmd_daemon)

    sp = sub.add_parser("index", help="建/更新本地歌词索引")
    sp.add_argument("paths", nargs="+")
    sp.set_defaults(func=cmd_index)

    sp = sub.add_parser("melody-index", help="建/更新旋律库")
    sp.add_argument("paths", nargs="+")
    sp.set_defaults(func=cmd_melody_index)

    sp = sub.add_parser("wav", help="识别音频文件")
    sp.add_argument("wav")
    sp.set_defaults(func=cmd_wav)

    sp = sub.add_parser("live", help="录系统声音再识别")
    sp.add_argument("--seconds", type=float, default=DEFAULT_SECONDS)
    sp.set_defaults(func=cmd_live)

    sp = sub.add_parser("text", help="直接用歌词文本检索")
    sp.add_argument("text")
    sp.set_defaults(func=cmd_text)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
