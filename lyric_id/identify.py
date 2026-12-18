"""检索管道（旧入口）：已升级为三路融合，见 fusion.py。

保留本模块是为了兼容旧调用；新代码请直接用 lyric_id.fusion.identify。
歌词路的窗口搜索逻辑已搬进 fusion._lyric_candidates。
"""
from __future__ import annotations

from typing import List

from .fusion import identify as _fusion_identify


def identify(text: str, top_k: int = 5, use_online: bool = True,
             db: str | None = None) -> List[dict]:
    return _fusion_identify(text, top_k=top_k, use_online=use_online,
                            samples=None, use_melody=False, use_fp=False, db=db)
