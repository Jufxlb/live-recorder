"""把用户粘进来的一坨分享文案/短链，解析成直播间 rid + 主播昵称。

为什么单独做：抖音 App「分享-复制链接」给的是
  【某某】正在直播，来和我一起支持Ta吧。复制下方链接… https://v.douyin.com/xxxx/
这里没有 rid，只有一条会 302 的短链。用浏览器跟着跳一次，最终会落到
  https://live.douyin.com/<rid>?room_id=...
rid 就在路径里；再顺手问一次房间接口把昵称、标题、是否在播带回来。
"""
from __future__ import annotations

import json
import re
import time

from .browser import ROOM_API, UA, find_chromium

URL_RE = re.compile(r"https?://[^\s，。！？、；：）)\]】”\"']+")
LIVE_RID_RE = re.compile(r"live\.douyin\.com/(\d{5,})")
SHORT_HOST_RE = re.compile(r"(v\.douyin\.com|iesdouyin\.com|douyin\.com/share)")
NAME_IN_BRACKET = re.compile(r"【([^】]{1,40})】")
NAME_BEFORE_LIVE = re.compile(r"([^\s，。！？、]{2,30})(?:正在直播|的直播间)")
RID_ONLY = re.compile(r"^\d{5,}$")

_FETCH_ROOM_JS = """
async (url) => {
  try {
    const r = await fetch(url, {credentials: 'include', headers: {'referer': 'https://live.douyin.com/'}});
    return await r.text();
  } catch (e) { return ''; }
}
"""


def extract(text: str) -> dict:
    """纯文本解析：不联网，先看看能直接拿到什么。"""
    text = (text or "").strip()
    rid = ""
    m = LIVE_RID_RE.search(text)
    if m:
        rid = m.group(1)
    elif RID_ONLY.match(text.replace(" ", "")):
        rid = text.replace(" ", "")

    url = ""
    m = URL_RE.search(text)
    if m:
        url = m.group(0).rstrip("/）)】")

    name = ""
    m = NAME_IN_BRACKET.search(text)
    if m:
        name = m.group(1).strip()
    if not name:
        m = NAME_BEFORE_LIVE.search(text.split("http")[0])
        if m:
            name = m.group(1).strip(" 【】#")

    return {"rid": rid, "url": url, "name": name}


def _room_info(page, rid: str) -> dict:
    """在直播间页面上下文里问一次房间接口，拿昵称/标题/是否在播。"""
    try:
        raw = page.evaluate(_FETCH_ROOM_JS, ROOM_API.format(rid=rid))
        data = json.loads(raw or "{}")
        room = (data.get("data") or {}).get("data") or []
        if not room:
            return {}
        r0 = room[0]
        return {
            "name": ((r0.get("owner") or {}).get("nickname") or "").strip(),
            "title": (r0.get("title") or "").strip(),
            "live": int(r0.get("status") or 0) == 2,
            "user_count": (r0.get("user_count_str") or "").strip(),
        }
    except Exception:
        return {}


def resolve(text: str, timeout: int = 20) -> dict:
    """返回 {ok, rid, name, live, title, msg}。纯 rid 也能用（会补一次昵称）。"""
    info = extract(text)
    rid, name = info["rid"], info["name"]

    if not rid and not info["url"]:
        return {"ok": False, "rid": "", "name": "",
                "msg": "没找到直播间链接或 rid，把抖音分享出来的整段文字直接粘进来就行"}

    need_browse = bool(info["url"]) and (
        not rid or SHORT_HOST_RE.search(info["url"]) or not name)

    if need_browse:
        from playwright.sync_api import sync_playwright

        kwargs = {"headless": True}
        exe = find_chromium()
        if exe:
            kwargs["executable_path"] = exe
        with sync_playwright() as p:
            browser = p.chromium.launch(**kwargs)
            ctx = browser.new_context(user_agent=UA, locale="zh-CN",
                                      viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            try:
                page.goto(info["url"], wait_until="domcontentloaded", timeout=30000)
                deadline = time.time() + timeout
                while time.time() < deadline:
                    m = LIVE_RID_RE.search(page.url)
                    if m:
                        rid = m.group(1)
                        break
                    try:
                        html = page.content()
                        m = re.search(r"live\.douyin\.com/(\d{5,})", html)
                        if m:
                            rid = m.group(1)
                            break
                    except Exception:
                        pass
                    page.wait_for_timeout(600)
            except Exception:
                pass

            room = {}
            if rid:
                if not LIVE_RID_RE.search(page.url):
                    try:
                        page.goto(f"https://live.douyin.com/{rid}",
                                  wait_until="domcontentloaded", timeout=25000)
                    except Exception:
                        pass
                room = _room_info(page, rid)
            browser.close()

            if room.get("name"):
                name = room["name"]
            if rid:
                return {"ok": True, "rid": rid, "name": name,
                        "live": bool(room.get("live")),
                        "title": room.get("title", ""),
                        "msg": ""}
            return {"ok": False, "rid": "", "name": name,
                    "msg": "链接跟进去没落到直播间（可能已下播或链接失效），"
                           "可以等他开播再试，或直接填 live.douyin.com/ 后面那串数字"}

    # 纯 rid（或已是直播间链接）：补一次昵称，失败不影响添加
    if rid and not name:
        try:
            from playwright.sync_api import sync_playwright

            kwargs = {"headless": True}
            exe = find_chromium()
            if exe:
                kwargs["executable_path"] = exe
            with sync_playwright() as p:
                browser = p.chromium.launch(**kwargs)
                ctx = browser.new_context(user_agent=UA, locale="zh-CN")
                page = ctx.new_page()
                page.goto(f"https://live.douyin.com/{rid}",
                          wait_until="domcontentloaded", timeout=25000)
                room = _room_info(page, rid)
                browser.close()
                name = room.get("name", "")
                if name:
                    return {"ok": True, "rid": rid, "name": name,
                            "live": bool(room.get("live")),
                            "title": room.get("title", ""), "msg": ""}
        except Exception:
            pass

    return {"ok": True, "rid": rid, "name": name, "live": False, "title": "", "msg": ""}
