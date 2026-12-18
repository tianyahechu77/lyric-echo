"""LyricEcho 识别引擎（lyric_id）：听一段声音，按「歌词 + 旋律 + 指纹」三路融合反查歌名。

链路：系统声音 → 离线 ASR（FireRedASR2 CTC）→ 歌词文本 → 本地 FTS5 索引 + 在线歌词搜索
      + 旋律轮廓（F0 + DTW）+ Shazam 指纹 → 加权投票 → 候选歌曲。
也可以单独当命令行用：python -m lyric_id --help
"""
__version__ = "1.0.0"
