"""下载并解压离线语音识别模型（FireRedASR2-CTC int8，压缩包约 496MB / 解压后约 740MB）。

模型放到项目根目录 models/ 下，识别引擎启动时会自动找到它。
下载源：
  1. ModelScope  csukuangfj/asr-models（国内访问快，默认）
  2. GitHub Releases  k2-fsa/sherpa-onnx（备用，国内网络可能连不上）

用法：
  python tools/download_model.py            # 下载 + 解压（已装好会跳过）
  python tools/download_model.py --force    # 已存在也重新下载
  python tools/download_model.py --check    # 只检查/打印下载地址，不下载
"""
from __future__ import annotations

import argparse
import os
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "models"
MODEL_NAME = "sherpa-onnx-fire-red-asr2-ctc-zh_en-int8-2026-02-25"
ARCHIVE_NAME = f"{MODEL_NAME}.tar.bz2"

URLS = [
    ("ModelScope", "https://modelscope.cn/api/v1/models/csukuangfj/asr-models/repo"
                   f"?Revision=master&FilePath={ARCHIVE_NAME}"),
    ("GitHub", f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{ARCHIVE_NAME}"),
]

MIN_ARCHIVE_BYTES = 400 * 1024 * 1024      # 正常约 520MB；明显偏小说明下载不完整


def _already_installed() -> bool:
    d = MODELS_DIR / MODEL_NAME
    return (d / "model.int8.onnx").is_file() and (d / "tokens.txt").is_file()


def _download(url: str, dest: Path) -> None:
    import requests

    part = dest.with_suffix(dest.suffix + ".part")
    t0 = time.time()
    with requests.get(url, stream=True, timeout=(15, 120)) as r:
        r.raise_for_status()
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        last_pct = -10
        with open(part, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                f.write(chunk)
                got += len(chunk)
                if total:
                    pct = int(got * 100 / total)
                    if pct >= last_pct + 5:
                        last_pct = pct
                        mb = got / 1048576
                        spd = mb / max(0.1, time.time() - t0)
                        print(f"\r  下载中 {pct:3d}%  {mb:6.1f} / {total / 1048576:.0f} MB  {spd:5.1f} MB/s",
                              end="", flush=True)
        print()
    if got < MIN_ARCHIVE_BYTES:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"下载不完整：只拿到 {got / 1048576:.1f} MB")
    os.replace(part, dest)


def _extract(archive: Path) -> None:
    print(f"  解压 {archive.name} …（约需 1 分钟）", flush=True)
    t0 = time.time()
    with tarfile.open(archive, "r:bz2") as tf:
        try:
            tf.extractall(MODELS_DIR, filter="data")      # Python 3.12+
        except TypeError:
            tf.extractall(MODELS_DIR)
    print(f"  解压完成（{time.time() - t0:.0f}s）", flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="下载并解压 FireRedASR2-CTC 识别模型")
    ap.add_argument("--force", action="store_true", help="已存在也重新下载")
    ap.add_argument("--check", action="store_true", help="只检查状态 / 打印下载地址")
    args = ap.parse_args(argv)

    target = MODELS_DIR / MODEL_NAME
    if args.check:
        print(f"模型目录：{target}")
        print("状态：" + ("已安装" if _already_installed() else "未安装"))
        for label, url in URLS:
            print(f"  {label}: {url}")
        return 0

    if _already_installed() and not args.force:
        print(f"模型已存在，跳过下载：{target}")
        return 0

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    archive = MODELS_DIR / ARCHIVE_NAME
    if args.force and archive.exists():
        archive.unlink()

    if not archive.exists():
        last_err: Exception | None = None
        for label, url in URLS:
            try:
                print(f"[{label}] 开始下载 {ARCHIVE_NAME}")
                _download(url, archive)
                last_err = None
                break
            except Exception as e:      # 换下一个源
                last_err = e
                print(f"[{label}] 下载失败：{type(e).__name__}: {e}")
        if last_err is not None:
            print("所有下载源都失败了。可手动下载后放到：", archive)
            for label, url in URLS:
                print(f"  {label}: {url}")
            return 1

    try:
        _extract(archive)
    except Exception as e:
        print(f"解压失败：{type(e).__name__}: {e}")
        return 1
    try:
        archive.unlink()                # 装完删掉压缩包，省 496MB
    except OSError:
        pass

    if _already_installed():
        print(f"模型就绪：{target}")
        return 0
    print(f"解压后没找到 model.int8.onnx，请检查 {MODELS_DIR}")
    return 1


if __name__ == "__main__":
    sys.exit(main())