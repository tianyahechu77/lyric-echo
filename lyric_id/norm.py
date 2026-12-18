"""文本规整：去标点、繁转简、拼音（去声调）。

ASR 出来的歌词最大问题是同音错字（“的心/的星”），所以除了字符匹配，
还要给一份拼音串，让检索层能做“同音也算命中”。
"""
from __future__ import annotations

import re

from pypinyin import Style, lazy_pinyin
from zhconv import convert

# 保留中英文数字，其余（标点、空白、符号）全部去掉
_KEEP = re.compile(r"[^\u4e00-\u9fffa-zA-Z0-9]+")

_PUNCT = re.compile(r"[，。！？、；：,.!?;:'\"“”‘’（）()《》…—\-·~`]+")

# ASR 静音/事件标记（FireRedASR 的 <sil> 等），规整前先拔掉，否则 "silsil" 会拿去搜歌
_TAGS = re.compile(r"<[^>]+>")


def normalize(text: str) -> str:
    """去掉所有标点与空白，繁体转简体，英文小写。"""
    if not text:
        return ""
    text = _TAGS.sub("", text)
    text = convert(text, "zh-cn")
    text = _PUNCT.sub("", text)
    text = _KEEP.sub("", text)
    return text.strip().lower()


def pinyin_str(text: str) -> str:
    """不带声调的拼音串（“的心”与“的星”都变成 de xin / de xing 的前缀）。"""
    if not text:
        return ""
    parts = lazy_pinyin(text, style=Style.NORMAL, errors="ignore")
    return "".join(p for p in parts if p.isalnum())


def similar(a: str, b: str) -> float:
    """两段文本的粗相似度：字符集合重合 + 序列相似。0～1。"""
    a, b = normalize(a), normalize(b)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 1.0
    from difflib import SequenceMatcher

    return SequenceMatcher(None, a, b).ratio()


# 版本修饰词：同一首歌在搜歌结果里会以各种版本出现，判同歌前先剥掉
_VER_KEYS = ("live", "dj", "remix", "cover", "翻唱", "翻弹", "伴奏", "纯音乐",
             "纯音", "钢琴", "吉他", "弹唱", "加速", "减速", "铃声", "remaster",
             "demo", "原版", "完整", "正式", "咚鼓", "电音", "片段", "剪辑",
             "合唱", "对唱", "版")


def base_title(title: str) -> str:
    """剥掉版本修饰后的基础歌名。

    版本关键词是分隔符：关键词**之后**的内容是标注（歌手/版本类型），
    一并切掉——“爱错live黄丽玲”→“爱错”，“我们的歌跑步版”→“我们的歌跑步”。
    """
    t = normalize(title)
    cut = len(t)
    for k in _VER_KEYS:
        i = t.find(k)
        if 0 <= i < cut:
            cut = i
    t = t[:cut]
    t = re.sub(r"[\d.]+x?$", "", t)       # 结尾的倍速标记 0.8x / 125
    return t.strip()


def same_song(a: str, b: str) -> bool:
    """两首“歌”是不是同一首（Live/DJ版/翻唱等不同版本算同歌）。

    子串规则要求较短的名字至少 2 个字，防止“爱”和“爱情”被判同歌的极端误并。
    本函数用于“要不要重复播报/要不要拆台打分”，轻微过合并比漏合并危害小。
    """
    ba, bb = base_title(a), base_title(b)
    if not ba or not bb:
        return normalize(a) == normalize(b)
    if ba == bb:
        return True
    short, long_ = (ba, bb) if len(ba) <= len(bb) else (bb, ba)
    # 短标题（≤2 字）只认精确相等：“爱”vs“爱情”被 difflib 打 0.67，纯属虚高
    if len(short) <= 2:
        return False
    if short in long_:
        return True
    return similar(ba, bb) >= 0.6
