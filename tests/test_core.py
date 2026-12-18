"""离线自检：不联网、不加载 ASR 模型，只测规整/索引/检索链路。"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lyric_id import index  # noqa: E402
from lyric_id.identify import identify  # noqa: E402
from lyric_id.norm import normalize, pinyin_str, similar  # noqa: E402

LRC_A = """[00:12.30] 那片笑声让我想起我的那些花儿
[00:18.10] 在我生命每个角落静静为我开着
[00:24.00] 我曾以为我会永远守在他身旁
"""
LRC_B = """[00:05.00] 我们不一样
[00:10.00] 每个人都有不同的境遇
"""

fails = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS  " if cond else "FAIL  ") + name + (f"  → {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


def main() -> int:
    check("normalize 去标点繁转简", normalize("我們，不一樣！") == "我们不一样", normalize("我們，不一樣！"))
    check("pinyin_str 去声调", pinyin_str("我的心") == "wodexin", pinyin_str("我的心"))
    check("similar 包含即 1.0", similar("那些花儿", "那片笑声让我想起我的那些花儿") == 1.0)

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        (tdp / "那些花儿-朴树-1001.lrc").write_text(LRC_A, encoding="utf-8")
        (tdp / "我们不一样-大壮-2002.lrc").write_text(LRC_B, encoding="utf-8")

        added = index.build(sorted(tdp.glob("*.lrc")), db=tdp / "t.db")
        check("索引构建 2 首", added == 2, str(added))
        st = index.stats(db=tdp / "t.db")
        check("库内行数 >= 5", st["lines"] >= 5, str(st))

        r = index.search("每个人都有不同的境遇", db=tdp / "t.db")
        check("本地检索命中", bool(r) and r[0]["title"] == "我们不一样", str(r[:1]))

        r = index.search("那片笑声让我想起", db=tdp / "t.db")
        check("长句检索命中", bool(r) and r[0]["title"] == "那些花儿", str(r[:1]))

        r = index.search("完全不存在的一句歌词", db=tdp / "t.db")
        check("噪音不误命中", not r, str(r))

        cands = identify("在我生命每个角落静静为我开着", use_online=False, db=str(tdp / "t.db"))
        check("端到端离线识别", cands and cands[0]["title"] == "那些花儿", str(cands[:1]))

    print("\nALL TESTS PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
