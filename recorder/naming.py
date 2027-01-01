"""文件命名模板：把 $nickname / $date / $time / $title 渲染成安全文件名。

默认留空，仍用场次时间戳命名；填了模板就按模板出成品名，
这样录完的视频能直接拖进剪辑软件，不用再一层层点文件夹。
"""
from __future__ import annotations

import re
from datetime import datetime

_BAD = re.compile(r'[\\/:*?"<>|\r\n\t]')
_MULTI = re.compile(r"_{2,}")
_TOKEN = re.compile(r"\$(nickname|date|time|title)", re.I)


def safe(text: str, limit: int = 60) -> str:
    s = _BAD.sub("_", str(text or "")).strip()
    s = _MULTI.sub("_", s).strip(" ._")
    return s[:limit]


def render(rule: str, nickname: str, title: str, when: datetime, ext: str,
           fallback: str) -> str:
    """按模板出文件名（含扩展名）；模板为空或渲染不出内容时回退 fallback。"""
    rule = (rule or "").strip()
    if not rule:
        return fallback

    values = {
        "nickname": safe(nickname, 40) or "直播间",
        "date": when.strftime("%Y-%m-%d"),
        "time": when.strftime("%H%M%S"),
        "title": safe(title, 45),
    }

    def sub(m):
        return values[m.group(1).lower()]

    name = safe(_TOKEN.sub(sub, rule), 110)
    name = re.sub(r"_+$", "", name).strip(" .")
    if not name:
        return fallback
    if ext and not name.lower().endswith(ext.lower()):
        name += ext
    return name
