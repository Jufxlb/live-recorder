"""用真实浏览器页面去"问"抖音要房间信息。

为什么不用 requests 直接拼接口：
直播间接口依赖浏览器指纹与 cookie（ttwid 等），纯 HTTP 拼参数两三天就会失效。
这里把所有请求放在页面里发（credentials: include），由浏览器自己带全套上下文，
拿到的 flv 地址带 wsSecret/wsTime 签名，可直接喂给 ffmpeg。
"""
from __future__ import annotations

import asyncio
import glob
import json
from pathlib import Path
import os
import random
from dataclasses import dataclass
from typing import Any

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

HOME = "https://live.douyin.com/"

ROOM_API = (
    "https://live.douyin.com/webcast/room/web/enter/"
    "?aid=6383&app_name=douyin_web&live_id=1&device_platform=web&language=zh-CN"
    "&enter_from=web_live&cookie_enabled=true&screen_width=1440&screen_height=900"
    "&browser_language=zh-CN&browser_platform=Win32&browser_name=Chrome"
    "&browser_version=131.0.0.0&web_rid={rid}&room_id_str=&enter_source="
    "&is_need_double_stream=false"
)

_FETCH_JS = """
async (url) => {
  const r = await fetch(url, {credentials: 'include', headers: {'referer': 'https://live.douyin.com/'}});
  const t = await r.text();
  return t;
}
"""


@dataclass
class RoomInfo:
    live: bool
    status: int
    rid: str
    room_id: str = ""
    title: str = ""
    user_count: str = ""
    flv: dict[str, str] | None = None
    hls: dict[str, str] | None = None
    raw_ok: bool = True
    host_name: str = ""

    def best_url(self, order: list[str]) -> str | None:
        flv = self.flv or {}
        for q in order:
            u = flv.get(q)
            if u:
                return u.replace("http://", "https://")
        # 兜底：任何一档
        for u in flv.values():
            if u:
                return u.replace("http://", "https://")
        hls = self.hls or {}
        for q in order + ["FULL_HD1", "HD1", "SD1"]:
            if hls.get(q):
                return hls[q].replace("http://", "https://")
        return None


def find_chromium() -> str | None:
    """在常见位置找 playwright 自带的 chromium，避免版本号写死。"""
    import sys
    here = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) \
        else Path(__file__).resolve().parent.parent
    pats = [
        str(here / "ms-playwright" / "chromium-*" / "chrome-win" / "chrome.exe"),
        str(here / "ms-playwright" / "chromium-*" / "chrome-win64" / "chrome.exe"),
        os.path.expanduser("~/AppData/Local/ms-playwright/chromium-*/chrome-win64/chrome.exe"),
        os.path.expanduser("~/AppData/Local/ms-playwright/chromium-*/chrome-win/chrome.exe"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        str(here / "ms-playwright" / "chromium-*" / "chrome-linux64" / "chrome"),
        str(here / "ms-playwright" / "chromium-*" / "chrome-linux" / "chrome"),
        os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux64/chrome"),
        os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux/chrome"),
        "/opt/vm/preinstall/ms-playwright/chromium-*/chrome-linux/chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
    ]
    for p in pats:
        hits = sorted(glob.glob(p))
        if hits:
            return hits[-1]
    return None


class DyBrowser:
    """单实例、长驻、带持久化 profile（cookie 与指纹都留在磁盘上）。"""

    def __init__(self, profile_dir: str, log=print, headless: bool = True):
        self.profile_dir = profile_dir
        self.log = log
        self.headless = headless
        self._pw = None
        self.ctx = None
        self.page = None

    async def start(self):
        from playwright.async_api import async_playwright

        os.makedirs(self.profile_dir, exist_ok=True)
        self._pw = await async_playwright().start()
        exe = find_chromium()
        kwargs: dict[str, Any] = dict(
            headless=self.headless,
            user_agent=UA,
            viewport={"width": 1440, "height": 900},
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            ignore_https_errors=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--mute-audio",
                "--disable-notifications",
                "--no-first-run",
                "--disable-features=IsolateOrigins,site-per-process",
            ],
        )
        if exe:
            kwargs["executable_path"] = exe
        self.ctx = await self._pw.chromium.launch_persistent_context(self.profile_dir, **kwargs)

        async def _block_heavy(route):
            try:
                if route.request.resource_type in ("image", "media", "font", "stylesheet"):
                    await route.abort()
                else:
                    await route.continue_()
            except Exception:
                try:
                    await route.continue_()
                except Exception:
                    pass

        await self.ctx.route("**/*", _block_heavy)
        self.page = self.ctx.pages[0] if self.ctx.pages else await self.ctx.new_page()
        self.page.set_default_timeout(30000)
        try:
            await self.page.goto(HOME, wait_until="domcontentloaded", timeout=15000)
            await self.page.wait_for_timeout(800)
        except Exception as e:  # 首页打不开不影响后面按 rid 直接进
            self.log(f"[warn] 预热首页失败: {e}")

    async def close(self):
        try:
            if self.ctx:
                await self.ctx.close()
        finally:
            if self._pw:
                await self._pw.stop()

    async def fetch_room(self, rid: str, retries: int = 2) -> RoomInfo:
        url = ROOM_API.format(rid=rid)
        last_err = ""
        for attempt in range(retries + 1):
            try:
                if self.page.is_closed():
                    self.page = await self.ctx.new_page()
                text = await self.page.evaluate(_FETCH_JS, url)
                data = json.loads(text)
                info = parse_room(data, rid)
                if info.raw_ok:
                    return info
                last_err = f"接口返回异常 status_code={data.get('status_code')} msg={data.get('data', {}).get('prompt')}"
            except Exception as e:
                last_err = repr(e)
            # 命中风控/验证码时，回首页喘一口再试；最后一次失败直接返回，不再白等
            if attempt < retries:
                await asyncio.sleep(1.5 + random.random() * 1.5 + attempt * 1.5)
                try:
                    await self.page.goto(HOME, wait_until="domcontentloaded", timeout=12000)
                    await self.page.wait_for_timeout(800)
                except Exception:
                    pass
        self.log(f"[warn] 取 {rid} 房间信息失败: {last_err}")
        return RoomInfo(live=False, status=-1, rid=rid, raw_ok=False)


def parse_room(resp: dict[str, Any], rid: str) -> RoomInfo:
    if resp.get("status_code") not in (0, None):
        return RoomInfo(live=False, status=-1, rid=rid, raw_ok=False)
    data = resp.get("data") or {}
    rooms = data.get("data") or []
    if not rooms:
        return RoomInfo(live=False, status=4, rid=rid)
    r = rooms[0]
    try:
        status = int(r.get("status", 0))
    except (TypeError, ValueError):
        status = 0
    su = r.get("stream_url") or {}
    owner = r.get("owner") or {}
    return RoomInfo(
        live=(status == 2),
        status=status,
        rid=rid,
        room_id=str(r.get("id_str") or ""),
        title=str(r.get("title") or ""),
        user_count=str(r.get("user_count_str") or ""),
        flv=su.get("flv_pull_url") or {},
        hls=su.get("hls_pull_url_map") or {},
        host_name=str(owner.get("nickname") or ""),
    )
