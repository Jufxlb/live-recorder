"""简易版专用的抖音房间信息获取：纯 HTTP，不依赖 playwright / 内置 node。

标准版仍走 recorder.browser.DyBrowser（浏览器上下文里带 cookie 和指纹）。
简易版为了把安装包体积压下来，改为：
1. 用 ttwid 注册接口 + live.douyin.com 首页拿 ttwid / UIFID cookie，缓存在 profile 目录；
2. 直接用同一套 RoomInfo 解析逻辑请求房间接口，拿到直播状态与 flv/hls 签名流地址；
3. 接口失败（风控/过期）时自动重新注册 ttwid 并重试，保持和标准版一致的失败返回形状。
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import threading
import time
import urllib.request
from html import unescape
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError

from .browser import ROOM_API, UA, RoomInfo, parse_room

LIVE_RID_RE = re.compile(r"live\.douyin\.com/(\d{5,})")
WEB_RID_RE = re.compile(r'web_?[Rr]id["\']?\s*[:=]\s*["\']?(\d{5,})')
SHARE_TITLE_RE = re.compile(r'name=["\']shareTitle["\']\s+value=["\']([^"\']+)')

TTWID_URL = "https://ttwid.bytedance.com/ttwid/union/register/"
TTWID_BODY = {
    "region": "cn", "aid": 1768, "needFid": False, "service": "www.ixigua.com",
    "migrate_info": {"ticket": "", "source": "node"},
    "cbUrlProtocol": "https", "union": True,
}
HOME = "https://live.douyin.com/"


class LiteDouyinBrowser:
    """和 MultiBrowser 同样的对外形状：start / fetch_room / warm / close。"""

    def __init__(self, profile_dir: str, log=print):
        self.profile_dir = Path(profile_dir)
        self.log = log
        self._lock = threading.Lock()
        self._cookies: dict[str, str] = {}
        self._cookie_file = self.profile_dir / "lite_cookies.json"
        self._loaded = False

    async def start(self):
        await asyncio.to_thread(self._ensure_cookies)

    async def warm(self, platform: str = "douyin"):
        return

    async def close(self):
        return

    # ---------- cookie ----------
    def _load_cookie_file(self):
        if self._loaded:
            return
        self._loaded = True
        try:
            if self._cookie_file.exists():
                data = json.loads(self._cookie_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._cookies = {str(k): str(v) for k, v in data.items() if k and v}
        except Exception:
            self._cookies = {}

    def _save_cookie_file(self):
        try:
            self._cookie_file.parent.mkdir(parents=True, exist_ok=True)
            self._cookie_file.write_text(json.dumps(self._cookies, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def _headers(self, referer: str = HOME) -> dict:
        h = {
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": referer,
            "Origin": "https://live.douyin.com",
        }
        if self._cookies:
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self._cookies.items())
        return h

    def _absorb_cookies(self, jar: CookieJar):
        for c in jar:
            if c.name and c.value:
                self._cookies[c.name] = c.value

    def _refresh_cookies(self):
        """注册 ttwid + 访问首页补齐 cookie；返回是否拿到了 ttwid。"""
        jar = CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        try:
            body = json.dumps(TTWID_BODY).encode("utf-8")
            req = urllib.request.Request(
                TTWID_URL, data=body,
                headers={"User-Agent": UA, "Content-Type": "application/json",
                         "Referer": HOME, "Accept": "application/json, text/plain, */*"},
            )
            with op.open(req, timeout=15) as r:
                r.read(2048)
        except Exception as e:
            self.log(f"[warn] 获取 ttwid 失败: {e!r}")
        try:
            req = urllib.request.Request(HOME, headers={
                "User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9",
                "Referer": HOME,
            })
            with op.open(req, timeout=15) as r:
                r.read(65536)
        except Exception as e:
            self.log(f"[warn] 预热抖音首页失败: {e}")
        self._absorb_cookies(jar)
        self._save_cookie_file()
        return bool(self._cookies.get("ttwid"))

    def _ensure_cookies(self):
        self._load_cookie_file()
        if not self._cookies.get("ttwid"):
            self._refresh_cookies()

    # ---------- 房间信息 ----------
    def _request_room(self, rid: str) -> dict:
        url = ROOM_API.format(rid=rid)
        req = urllib.request.Request(url, headers=self._headers())
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
        return json.loads(raw.decode("utf-8", "ignore"))

    def _fetch_sync(self, rid: str, retries: int = 2) -> RoomInfo:
        last_err = ""
        for attempt in range(retries + 1):
            try:
                with self._lock:
                    self._ensure_cookies()
                    data = self._request_room(rid)
                info = parse_room(data, rid)
                if info.raw_ok:
                    return info
                last_err = (f"接口返回异常 status_code={data.get('status_code')} "
                            f"msg={(data.get('data') or {}).get('prompt')}")
            except Exception as e:
                last_err = repr(e)
            if attempt < retries:
                time.sleep(1.5 + random.random() * 1.5 + attempt * 1.5)
                with self._lock:
                    # 命中风控/ttwid 过期：重新注册再试
                    self._cookies.pop("ttwid", None)
                    self._refresh_cookies()
        self.log(f"[warn] 取 {rid} 房间信息失败: {last_err}")
        return RoomInfo(live=False, status=-1, rid=rid, raw_ok=False)

    async def fetch_room(self, rid: str, platform: str = "douyin", retries: int = 2) -> RoomInfo:
        return await asyncio.to_thread(self._fetch_sync, str(rid), int(retries))


def parse_share_page(final_url: str, page: str) -> tuple[str, str]:
    """从短链落地页提取 web_rid 和昵称；兼容转义 JSON / reflow 中转页。"""
    raw = page or ""
    norm = (raw.replace("\\/", "/")
               .replace('\\"', '"')
               .replace("\\u002F", "/")
               .replace("\\u002f", "/"))
    rid = ""
    m = (LIVE_RID_RE.search(final_url or "")
         or LIVE_RID_RE.search(norm)
         or WEB_RID_RE.search(norm))
    if m:
        rid = m.group(1)

    name = ""
    m = SHARE_TITLE_RE.search(norm)
    if m:
        name = unescape(m.group(1)).strip()
        if name.endswith("的直播"):
            name = name[:-3].strip()
    return rid, name


def follow_share_url(url: str, timeout: int = 20) -> tuple[str, str]:
    """跟随抖音短链，返回最终 URL 和页面前 512KB；HTTP 错误页也保留用于提取。"""
    jar = CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.geturl(), r.read(512 * 1024).decode("utf-8", "ignore")
    except HTTPError as e:
        body = e.read(512 * 1024).decode("utf-8", "ignore") if hasattr(e, "read") else ""
        return e.geturl(), body


def resolve_douyin_lite(text: str, profile_dir: str = "", timeout: int = 20) -> dict:
    """简易版链接解析：纯 HTTP 跟短链 + 房间接口补昵称，不依赖 playwright。

    返回形状与 platforms.resolve_any(platform='douyin') 一致：
    {ok, platform, rid, name, live, title, msg}。
    """
    from . import linkparse

    info = linkparse.extract(text)
    rid, name, url = info.get("rid", ""), info.get("name", ""), info.get("url", "")
    if not rid and url:
        try:
            final, page = follow_share_url(url, timeout=timeout)
            page_rid, page_name = parse_share_page(final, page)
            rid = page_rid
            if not name and page_name:
                name = page_name
        except Exception as e:
            return {"ok": False, "platform": "douyin", "rid": "", "name": name,
                    "msg": f"短链打开失败：{e}"}
    if not rid:
        if url:
            return {"ok": False, "platform": "douyin", "rid": "", "name": name,
                    "msg": "短链已打开，但没提取到直播间房间号；"
                           "可在浏览器打开后复制 live.douyin.com/ 后面的数字，或重新复制分享链接"}
        return {"ok": False, "platform": "douyin", "rid": "", "name": name,
                "msg": "没找到直播间链接或 rid，把抖音分享出来的整段文字直接粘进来就行"}
    room = RoomInfo(live=False, status=-1, rid=rid, raw_ok=False)
    try:
        br = LiteDouyinBrowser(profile_dir or str(Path(__file__).resolve().parent.parent / "data" / "browser_profile"))
        room = br._fetch_sync(rid, retries=1)
    except Exception:
        pass
    if room.raw_ok and room.host_name:
        name = room.host_name
    return {"ok": True, "platform": "douyin", "rid": rid, "name": name or rid,
            "live": bool(room.live), "title": getattr(room, "title", "") or "", "msg": ""}
