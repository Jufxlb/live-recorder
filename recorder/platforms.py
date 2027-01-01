"""多平台直播：平台识别、链接解析、取房间信息（抖音 / 快手 / 小红书 / 视频号流地址）。

- 抖音：沿用 browser.DyBrowser（接口 + 浏览器指纹）；
- 快手：浏览器打开 live.kuaishou.com/u/<eid>，读页面 __INITIAL_STATE__ 里的 playList；
- 小红书：浏览器打开 /livestream/<room_id>，截 current_room_info 接口拿 deeplink 里的 flvUrl；
          主页链接 /user/profile/<uid> 尽量尝试，受登录风控限制时由页面提示改填直播间链接；
- 视频号：没有公开网页直播间，只能粘贴抓包/投屏拿到的 flv 或 m3u8 直播流地址，录完即止。
"""
from __future__ import annotations

import asyncio
import gzip
import json
import os
import re
import time
import urllib.parse
import urllib.request
from typing import Any

from .browser import DyBrowser, RoomInfo, UA, find_chromium

PLATFORMS: dict[str, dict[str, str]] = {
    "douyin": {"label": "抖音", "color": "#fe2c55", "home": "https://live.douyin.com/"},
    "kuaishou": {"label": "快手", "color": "#ff6a00", "home": "https://live.kuaishou.com/"},
    "xiaohongshu": {"label": "小红书", "color": "#ff2442", "home": "https://www.xiaohongshu.com/"},
    "shipinhao": {"label": "视频号", "color": "#07c160", "home": "https://channels.weixin.qq.com/"},
}
PL_ORDER = list(PLATFORMS.keys())

_XHS_LIVE_RE = re.compile(r"/livestream/(\d+)")
_XHS_PROFILE_RE = re.compile(r"/user/profile/([0-9a-fA-F]{16,32})")
_KS_U_RE = re.compile(r"/u/([A-Za-z0-9_-]{3,64})")
_URL_RE = re.compile(r"https?://[^\s，,。]+", re.I)


def label(platform: str) -> str:
    return (PLATFORMS.get((platform or "douyin").lower()) or {}).get("label", platform or "抖音")


def color(platform: str) -> str:
    return (PLATFORMS.get((platform or "douyin").lower()) or {}).get("color", "#8b98a8")


def norm_platform(platform: str) -> str:
    p = (platform or "").strip().lower()
    alias = {"ks": "kuaishou", "kuaishou": "kuaishou", "快手": "kuaishou",
             "xhs": "xiaohongshu", "xiaohongshu": "xiaohongshu", "小红书": "xiaohongshu",
             "shipinhao": "shipinhao", "weixin": "shipinhao", "视频号": "shipinhao",
             "douyin": "douyin", "dy": "douyin", "抖音": "douyin"}
    return alias.get(p, p if p in PLATFORMS else "")


def is_stream_url(url: str) -> bool:
    u = (url or "").lower().split("?")[0]
    return u.endswith((".flv", ".m3u8", ".mpd", ".ts"))


def detect(text: str) -> str:
    """从链接/分享文案/裸 rid 判断平台；判断不了返回空串。"""
    raw = (text or "").strip()
    low = raw.lower()
    if not raw:
        return ""
    if "xhslink.com" in low or "xiaohongshu.com" in low or "小红书" in raw:
        return "xiaohongshu"
    if "kuaishou.com" in low or "chenzhongtech.com" in low or "快手" in raw:
        return "kuaishou"
    if "channels.weixin.qq.com" in low or "weixin.qq.com" in low or "finder.video.qq.com" in low or "视频号" in raw:
        return "shipinhao"
    if "douyin.com" in low or "iesdouyin.com" in low or "抖音" in raw:
        return "douyin"
    m = _URL_RE.search(raw)
    if m and is_stream_url(m.group(0)):
        return "shipinhao" if "xhscdn" not in low and "kuaishou" not in low else ("xiaohongshu" if "xhscdn" in low else "kuaishou")
    if re.fullmatch(r"\d{17,19}", raw):
        return "xiaohongshu"
    if re.fullmatch(r"\d{5,}", raw):
        return "douyin"
    if re.fullmatch(r"[0-9a-fA-F]{24}", raw):
        return "xiaohongshu"
    if re.fullmatch(r"[A-Za-z0-9_-]{3,40}", raw) and re.search(r"[A-Za-z]", raw):
        return "kuaishou"
    return ""


def _http_get(url: str, headers: dict | None = None, timeout: int = 15) -> tuple[str, str]:
    h = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", "ignore"), r.geturl()


def _title_name(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.S | re.I)
    if not m:
        return ""
    t = re.sub(r"\s+", " ", m.group(1)).strip()
    t = re.sub(r"[-_|].*(快手直播|小红书|抖音).*$", "", t).strip()
    t = re.sub(r"^@", "", t).strip()
    t = re.sub(r"的小红书直播间$", "", t).strip()
    if t in ("快手直播", "小红书", "抖音", "抖音直播") or t.startswith("快手直播_") or t.startswith("小红书 -"):
        return ""
    return t[:40]


def _share_name(text: str) -> str:
    m = re.search(r"【([^】]{1,40})】", text or "")
    return m.group(1).strip() if m else ""


def _extract_url(text: str) -> str:
    m = _URL_RE.search(text or "")
    return m.group(0).rstrip(")") if m else ""


# ---------------- 平台链接解析（同步） ----------------

def resolve_douyin(text: str, timeout: int = 20) -> dict:
    from . import linkparse

    r = linkparse.resolve(text, timeout=timeout)
    r["platform"] = "douyin"
    return r


def resolve_kuaishou(text: str, timeout: int = 20) -> dict:
    raw = (text or "").strip()
    eid = ""
    name = _share_name(raw)
    url = _extract_url(raw)
    if url:
        try:
            final = url
            if "v.kuaishou.com" in url or "/fw/live" in url or "chenzhongtech.com" in url:
                _, final = _http_get(url, {"User-Agent": UA}, timeout=timeout)
            m = _KS_U_RE.search(final)
            if m:
                eid = m.group(1)
            else:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(final).query)
                eid = (q.get("eid") or [""])[0]
            if not eid:
                m2 = re.search(r"/(?:profile|short-video)/([A-Za-z0-9_-]{3,64})", final)
                if m2 and "live.kuaishou.com" in final:
                    eid = m2.group(1)
        except Exception as e:
            return {"ok": False, "platform": "kuaishou", "msg": f"快手链接打不开：{e}"}
    elif re.fullmatch(r"[A-Za-z0-9_-]{3,64}", raw) and re.search(r"[A-Za-z]", raw):
        eid = raw
    if not eid:
        return {"ok": False, "platform": "kuaishou",
                "msg": "没认出快手直播间；请粘 live.kuaishou.com/u/… 链接或整段分享文案"}
    # 昵称尽量取一次页面标题，失败不影响添加
    if not name:
        try:
            html, _ = _http_get(f"https://live.kuaishou.com/u/{eid}", {"User-Agent": UA}, timeout=min(timeout, 12))
            name = _title_name(html)
        except Exception:
            pass
    return {"ok": True, "platform": "kuaishou", "rid": eid, "name": name or "",
            "msg": "已识别快手直播间"}


def resolve_xiaohongshu(text: str, timeout: int = 20) -> dict:
    raw = (text or "").strip()
    name = _share_name(raw)
    rid, kind = "", ""
    url = _extract_url(raw)
    mobile_headers = {
        "User-Agent": "ios/7.830 (ios 17.0; ; iPhone 15 (A2846/A3089/A3090/A3092))",
        "xy-common-params": "platform=iOS&sid=session.1722166379345546829388",
        "referer": "https://app.xhs.cn/",
    }
    if url:
        final = url
        if "xhslink.com" in url:
            try:
                _, final = _http_get(url, mobile_headers, timeout=timeout)
            except Exception as e:
                return {"ok": False, "platform": "xiaohongshu", "msg": f"小红书短链跟不过去：{e}"}
        m = _XHS_LIVE_RE.search(final)
        if m:
            rid, kind = m.group(1), "room"
        else:
            m = _XHS_PROFILE_RE.search(final)
            if m:
                rid, kind = m.group(1).lower(), "profile"
            else:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(final).query)
                if q.get("room_id"):
                    rid, kind = q["room_id"][0], "room"
                elif q.get("host_id"):
                    rid, kind = q["host_id"][0].lower(), "profile"
    else:
        s = raw.strip()
        if re.fullmatch(r"[0-9a-fA-F]{24}", s):
            rid, kind = s.lower(), "profile"
        elif re.fullmatch(r"\d{17,19}", s):
            rid, kind = s, "room"
        elif "room_id=" in s:
            m = re.search(r"room_id=(\d{10,})", s)
            if m:
                rid, kind = m.group(1), "room"
    if not rid:
        return {"ok": False, "platform": "xiaohongshu",
                "msg": "没认出小红书直播间；请粘 www.xiaohongshu.com/livestream/房间号 这样的直播间链接，或整段分享文案"}
    if not name:
        try:
            if kind == "room":
                html, _ = _http_get(f"https://www.xiaohongshu.com/livestream/{rid}",
                                    {"User-Agent": UA}, timeout=min(timeout, 10))
                name = _title_name(html)
            else:
                html, final = _http_get(f"https://www.xiaohongshu.com/user/profile/{rid}", mobile_headers,
                                        timeout=min(timeout, 12))
                if "login" not in final.lower():
                    name = _title_name(html)
        except Exception:
            pass
    return {"ok": True, "platform": "xiaohongshu", "rid": rid, "kind": kind,
            "name": name or "", "msg": "已识别小红书" + ("直播间" if kind == "room" else "主页")}


def resolve_shipinhao(text: str, timeout: int = 20) -> dict:
    raw = (text or "").strip()
    url = _extract_url(raw) or raw
    if not re.match(r"^https?://", url, re.I) or not is_stream_url(url):
        return {"ok": False, "platform": "shipinhao",
                "msg": "视频号没有公开的网页直播间：请在电脑微信里打开视频号直播，用投屏/抓包拿到 .flv 或 .m3u8 直播流地址后粘进来"}
    return {"ok": True, "platform": "shipinhao", "rid": url, "name": _share_name(raw) or "",
            "msg": "已识别视频号直播流（地址带时效，只对本次直播有效）"}


def resolve_any(text: str, platform: str = "", timeout: int = 20) -> dict:
    """统一解析入口：链接 / 分享文案 / rid / 视频号流地址都走这里。"""
    raw = (text or "").strip()
    if not raw:
        return {"ok": False, "msg": "粘一条直播间链接或分享文案"}
    p = norm_platform(platform)
    if not p:
        p = detect(raw)
        # 英文+数字混合的裸串按快手 eid 试
        if not p and re.fullmatch(r"[A-Za-z0-9_-]{3,40}", raw) and re.search(r"[A-Za-z]", raw):
            p = "kuaishou"
    if not p:
        return {"ok": False, "msg": "没识别出平台：支持抖音 / 快手 / 小红书链接，或视频号直播流地址"}
    fn = {"douyin": resolve_douyin, "kuaishou": resolve_kuaishou,
          "xiaohongshu": resolve_xiaohongshu, "shipinhao": resolve_shipinhao}[p]
    try:
        r = fn(raw, timeout=timeout)
    except Exception as e:
        r = {"ok": False, "platform": p, "msg": f"解析失败：{e!r}"}
    r.setdefault("platform", p)
    return r


def ffmpeg_headers(platform: str) -> str:
    """ffmpeg 拉不同平台的流时要带对应 Referer / UA。"""
    p = norm_platform(platform) or "douyin"
    ref = (PLATFORMS.get(p) or {}).get("home", "https://live.douyin.com/")
    if p == "douyin":
        from . import ffrec

        return ffrec.HEADERS
    return f"Referer: {ref}\r\nUser-Agent: {UA}\r\nOrigin: {ref.rstrip('/')}\r\n"


# ---------------- 房间信息解析 ----------------

def parse_ks_state(state: dict, rid: str) -> RoomInfo:
    lr = state.get("liveroom") or {}
    pl = lr.get("playList") or []
    if not pl:
        return RoomInfo(live=False, status=0, rid=rid, raw_ok=True)
    it = pl[0]
    author = it.get("author") or {}
    ls = it.get("liveStream") or {}
    living = bool(it.get("isLiving"))
    title = str(it.get("title") or ls.get("title") or author.get("description") or "")
    flv: dict[str, str] = {}
    hls: dict[str, str] = {}
    if living:
        pa = ls.get("playUrls") or {}
        reps = (((pa.get("h264") or {}).get("adaptationSet") or {}).get("representation") or [])
        if not reps and isinstance(pa, list):
            reps = ((pa[0].get("adaptationSet") or {}).get("representation") or []) if pa else []
        reps = [r for r in reps if isinstance(r, dict) and r.get("url")]
        reps.sort(key=lambda r: int(r.get("bitrate") or 0), reverse=True)
        keys = ["FULL_HD1", "HD1", "SD1"]
        for i, r in enumerate(reps[:3]):
            flv[keys[i]] = str(r.get("url"))
        if not flv and ls.get("url"):
            flv["SD1"] = str(ls.get("url"))
    return RoomInfo(live=living, status=2 if living else 0, rid=rid,
                    room_id=str(it.get("id") or it.get("liveStreamId") or ""),
                    title=title, user_count=str(it.get("userCount") or ""),
                    flv=flv, hls=hls, raw_ok=True,
                    host_name=str(author.get("name") or ""))


def _xhs_name_from_deeplink(deeplink: str) -> tuple[str, str]:
    q = urllib.parse.parse_qs(urllib.parse.urlparse(deeplink or "").query)
    name = (q.get("host_nickname") or [""])[0]
    flv = (q.get("flvUrl") or [""])[0]
    return name, flv


def parse_xhs_room(data: Any, rid: str) -> RoomInfo:
    """current_room_info 接口（data.room_info）或主页 liveStream 统一解析。"""
    d = (data or {}).get("data") if isinstance(data, dict) else None
    ri = (d or {}).get("room_info") or {}
    hi = (d or {}).get("host_info") or {}
    if not ri and isinstance(data, dict) and "roomInfo" in data:
        ri = data.get("roomInfo") or {}
        hi = {"nick_name": data.get("nickname") or ""}
    status = ri.get("status")
    live = (status == 2) if status is not None else False
    dl = str(ri.get("deeplink") or "")
    name, flv_url = _xhs_name_from_deeplink(dl)
    host_name = str(hi.get("nick_name") or hi.get("nickname") or "") or name
    title = str(ri.get("room_title") or ri.get("roomTitle") or "")
    if dl and ("回放" in title):
        live = False
    flv_url = flv_url or (f"http://live-source-play.xhscdn.com/live/{rid}.flv" if live else "")
    flv = {"SD1": flv_url} if flv_url and live else {}
    hls = {"SD1": flv_url.replace(".flv", ".m3u8")} if flv_url and live else {}
    return RoomInfo(live=live, status=2 if live else 0, rid=rid,
                    room_id=str(ri.get("room_id") or rid), title=title,
                    user_count=str(ri.get("display_viewer_count") or ri.get("displayViewerCount") or ""),
                    flv=flv, hls=hls, raw_ok=True, host_name=host_name)


def _probe_stream(url: str, timeout: int = 8) -> bool:
    """视频号流地址探活：能拿到 2xx 且不是纯空响应就算在线。"""
    try:
        h = {"User-Agent": UA, "Referer": "https://channels.weixin.qq.com/"}
        req = urllib.request.Request(url, headers=h, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if r.status >= 400:
                return False
            ct = (r.headers.get("Content-Type") or "").lower()
            if any(k in ct for k in ("video", "octet-stream", "mpegurl", "flv", "x-flv")):
                return True
            chunk = r.read(512)
            return bool(chunk)
    except Exception:
        return False


# ---------------- 浏览器取数 ----------------

async def _launch(profile_dir: str, log, ua: str = UA):
    from playwright.async_api import async_playwright

    os.makedirs(profile_dir, exist_ok=True)
    pw = await async_playwright().start()
    kwargs: dict[str, Any] = dict(
        headless=True, user_agent=ua, viewport={"width": 1440, "height": 900},
        locale="zh-CN", timezone_id="Asia/Shanghai", ignore_https_errors=True,
        args=["--disable-blink-features=AutomationControlled", "--no-sandbox",
              "--disable-dev-shm-usage", "--mute-audio", "--disable-notifications",
              "--no-first-run", "--disable-features=IsolateOrigins,site-per-process",
              "--disable-background-networking", "--disable-component-update",
              "--disable-sync", "--metrics-recording-only", "--no-default-browser-check",
              "--disable-extensions", "--disable-translate"],
    )
    exe = find_chromium()
    if exe:
        kwargs["executable_path"] = exe
    ctx = await pw.chromium.launch_persistent_context(profile_dir, **kwargs)

    async def _block_heavy(route):
        # 取直播间状态只需要 HTML + JS + 接口；图片/视频/字体/样式表全拦，页面快很多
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

    await ctx.route("**/*", _block_heavy)
    page = ctx.pages[0] if ctx.pages else await ctx.new_page()
    page.set_default_timeout(30000)
    return pw, ctx, page


class KsBrowser:
    """快手：打开主播直播间页，读 window.__INITIAL_STATE__.liveroom.playList。"""

    def __init__(self, profile_dir: str, log=print):
        self.profile_dir = profile_dir
        self.log = log
        self._pw = self.ctx = self.page = None

    async def start(self):
        self._pw, self.ctx, self.page = await _launch(self.profile_dir, self.log)
        try:
            await self.page.goto("https://live.kuaishou.com/", wait_until="domcontentloaded", timeout=15000)
            await self.page.wait_for_timeout(600)
        except Exception as e:
            self.log(f"[warn] 快手首页预热失败: {e}")

    async def close(self):
        try:
            if self.ctx:
                await self.ctx.close()
        finally:
            if self._pw:
                await self._pw.stop()

    async def fetch_room(self, rid: str, retries: int = 1) -> RoomInfo:
        last = ""
        for attempt in range(retries + 1):
            try:
                if self.page.is_closed():
                    self.page = await self.ctx.new_page()
                await self.page.goto(f"https://live.kuaishou.com/u/{rid}", wait_until="domcontentloaded",
                                     timeout=15000)
                # 等前端把主播信息灌进 __INITIAL_STATE__（通常 0.5-2 秒）
                state = None
                t0 = time.time()
                while time.time() - t0 < 5:
                    txt = await self.page.evaluate(
                        "() => { try { return JSON.stringify(window.__INITIAL_STATE__ || null); } catch(e) { return ''; } }")
                    if txt and txt not in ("null", ""):
                        try:
                            j = json.loads(txt)
                        except Exception:
                            j = None
                        pl = ((j or {}).get("liveroom") or {}).get("playList") or []
                        if pl and ((pl[0].get("author") or {}).get("name") is not None):
                            state = j
                            break
                    await self.page.wait_for_timeout(180)
                if state is not None:
                    info = parse_ks_state(state, rid)
                    if info.raw_ok:
                        return info
                last = "页面里没读到直播状态"
            except Exception as e:
                last = repr(e)
            if attempt < retries:
                await asyncio.sleep(1.5 + attempt * 1.5)
        self.log(f"[warn] 快手取 {rid} 房间信息失败: {last}")
        return RoomInfo(live=False, status=-1, rid=rid, raw_ok=False)


class XhsBrowser:
    """小红书：直播间页截 current_room_info 接口；主页链接退化为读 __INITIAL_STATE__.liveStream。"""

    def __init__(self, profile_dir: str, log=print):
        self.profile_dir = profile_dir
        self.log = log
        self._pw = self.ctx = self.page = None
        self._login_warn_ts = 0.0

    async def start(self):
        self._pw, self.ctx, self.page = await _launch(self.profile_dir, self.log)
        try:
            await self.page.goto("https://www.xiaohongshu.com/", wait_until="commit", timeout=10000)
            await self.page.wait_for_timeout(400)
        except Exception as e:
            self.log(f"[warn] 小红书首页预热失败（不影响后续取数）: {str(e)[:80]}")

    async def close(self):
        try:
            if self.ctx:
                await self.ctx.close()
        finally:
            if self._pw:
                await self._pw.stop()

    async def fetch_room(self, rid: str, retries: int = 1) -> RoomInfo:
        if not re.fullmatch(r"\d{10,}", rid or ""):
            return await self._fetch_profile(rid)
        last = ""
        for attempt in range(retries + 1):
            cap: list[Any] = []

            def on_resp(r, _cap=cap):
                if "current_room_info" in r.url:
                    _cap.append(r)

            try:
                if self.page.is_closed():
                    self.page = await self.ctx.new_page()
                self.page.on("response", on_resp)
                try:
                    await self.page.goto(f"https://www.xiaohongshu.com/livestream/{rid}",
                                         wait_until="commit", timeout=12000)
                    t0 = time.time()
                    while time.time() - t0 < 7 and not cap:
                        await self.page.wait_for_timeout(150)
                    if not cap:
                        try:
                            await self.page.wait_for_load_state("domcontentloaded", timeout=3000)
                        except Exception:
                            pass
                        await self.page.wait_for_timeout(800)
                finally:
                    self.page.remove_listener("response", on_resp)
                if cap:
                    try:
                        data = await cap[-1].json()
                    except Exception:
                        data = json.loads(await cap[-1].text())
                    info = parse_xhs_room(data, rid)
                    # 接口返回了但 status 不是 2 → 下播/回放
                    return info
                last = "没截到房间信息接口"
            except Exception as e:
                last = repr(e)
            if attempt < retries:
                await asyncio.sleep(1.5 + attempt * 1.5)
        self.log(f"[warn] 小红书取 {rid} 房间信息失败: {last}")
        return RoomInfo(live=False, status=-1, rid=rid, raw_ok=False)

    async def _fetch_profile(self, uid: str) -> RoomInfo:
        try:
            await self.page.goto(f"https://www.xiaohongshu.com/user/profile/{uid}",
                                 wait_until="commit", timeout=12000)
            await self.page.wait_for_timeout(1800)
            html = await self.page.content()
            m = re.search(r"<script>window\.__INITIAL_STATE__=(.*?)</script>", html)
            if m:
                try:
                    j = json.loads(m.group(1).replace("undefined", "null"))
                except Exception:
                    j = {}
                ls = j.get("liveStream") or {}
                if ls.get("liveStatus") == "success":
                    rd = ls.get("roomData") or {}
                    ri = rd.get("roomInfo") or {}
                    if ri.get("deeplink"):
                        info = parse_xhs_room({"data": {"room_info": {
                            "status": 2, "room_title": ri.get("roomTitle"),
                            "deeplink": ri.get("deeplink"),
                        }, "host_info": {"nick_name": ""}}}, uid)
                        info.rid = uid
                        return info
            if "/login" in self.page.url and time.time() - self._login_warn_ts > 600:
                self._login_warn_ts = time.time()
                self.log("[warn] 小红书主页监测需要登录态，建议改填直播间链接（/livestream/房间号）")
            return RoomInfo(live=False, status=0, rid=uid, raw_ok=True)
        except Exception as e:
            self.log(f"[warn] 小红书主页取数失败: {e!r}")
            return RoomInfo(live=False, status=-1, rid=uid, raw_ok=False)


class MultiBrowser:
    """对上层（session / manager / monitor）暴露统一的 fetch_room 接口。

    - 每个平台一把锁：快手页面卡住不会拖住抖音/小红书取数；
    - 快手/小红书浏览器连续空闲超过 idle_secs 秒自动关闭，下次用到再起；
    - 浏览器取数失败（崩溃/断开）时丢弃旧实例，下次自动重建。
    """

    def __init__(self, profile_dir: str, log=print, idle_secs: float = 600):
        self.profile_dir = profile_dir
        self.log = log
        self.idle_secs = max(30.0, float(idle_secs or 600))
        self.dy = DyBrowser(profile_dir, log)
        self._ks: KsBrowser | None = None
        self._xhs: XhsBrowser | None = None
        self._locks: dict[str, asyncio.Lock] = {p: asyncio.Lock() for p in PL_ORDER}
        self._last_used: dict[str, float] = {p: 0.0 for p in PL_ORDER}
        self._reaper: asyncio.Task | None = None

    async def start(self):
        await self.dy.start()
        if self._reaper is None:
            self._reaper = asyncio.create_task(self._reap_loop())

    async def _reap_loop(self):
        """后台每 60 秒清一次：没有直播任务时也能把空闲浏览器关掉。"""
        while True:
            await asyncio.sleep(60)
            now = time.monotonic()
            for p in ("kuaishou", "xiaohongshu"):
                last = self._last_used.get(p, 0.0)
                if not last or now - last < self.idle_secs:
                    continue
                lock = self._locks[p]
                if lock.locked():
                    continue
                try:
                    async with lock:
                        last = self._last_used.get(p, 0.0)
                        if last and time.monotonic() - last >= self.idle_secs:
                            self.log(f"[clean] {p} 浏览器空闲超过 {int(self.idle_secs)}s，已关闭释放内存")
                            await self._drop_platform(p)
                            self._last_used[p] = 0.0
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass

    async def _drop_platform(self, platform: str):
        br = None
        if platform == "kuaishou" and self._ks is not None:
            br, self._ks = self._ks, None
        elif platform == "xiaohongshu" and self._xhs is not None:
            br, self._xhs = self._xhs, None
        if br is not None:
            try:
                await asyncio.wait_for(br.close(), timeout=10)
            except Exception as e:
                self.log(f"[warn] 关闭 {platform} 浏览器失败: {str(e)[:80]}")

    async def _close_idle(self, keep: str = ""):
        if self.idle_secs <= 0:
            return
        now = time.monotonic()
        for p in ("kuaishou", "xiaohongshu"):
            if p == keep:
                continue
            last = self._last_used.get(p, 0.0)
            if last and now - last >= self.idle_secs:
                self.log(f"[clean] {p} 浏览器空闲超过 {int(self.idle_secs)}s，已关闭释放内存")
                await self._drop_platform(p)
                self._last_used[p] = 0.0

    async def close(self):
        rp, self._reaper = self._reaper, None
        if rp is not None:
            rp.cancel()
            try:
                await rp
            except BaseException:
                pass
        await self._drop_platform("kuaishou")
        await self._drop_platform("xiaohongshu")
        try:
            await self.dy.close()
        except Exception as e:
            self.log(f"[warn] 关闭抖音浏览器失败: {str(e)[:80]}")

    async def _platform_br(self, platform: str):
        base = os.path.dirname(self.profile_dir) or self.profile_dir
        if platform == "kuaishou":
            if self._ks is None:
                self.log("[init] 启动快手浏览器…")
                self._ks = KsBrowser(os.path.join(base, "browser_profile_kuaishou"), self.log)
                await self._ks.start()
            return self._ks
        if platform == "xiaohongshu":
            if self._xhs is None:
                self.log("[init] 启动小红书浏览器…")
                self._xhs = XhsBrowser(os.path.join(base, "browser_profile_xiaohongshu"), self.log)
                await self._xhs.start()
            return self._xhs
        return None

    async def warm(self, platform: str) -> None:
        """提前把某个平台的浏览器启动好（后台预热），用户点「查状态」就不用等冷启动。"""
        p = norm_platform(platform)
        if p in ("kuaishou", "xiaohongshu"):
            lock = self._locks.setdefault(p, asyncio.Lock())
            async with lock:
                if p == "kuaishou" and self._ks is None:
                    self.log(f"[warm] 预热{p}浏览器…")
                if p == "xiaohongshu" and self._xhs is None:
                    self.log(f"[warm] 预热{p}浏览器…")
                await self._close_idle(keep=p)
                await self._platform_br(p)
                self._last_used[p] = time.monotonic()

    async def fetch_room(self, anchor: Any, platform: str = "", retries: int = 2) -> RoomInfo:
        if isinstance(anchor, str):
            rid, p = anchor, norm_platform(platform) or "douyin"
        else:
            rid = str(getattr(anchor, "rid", "") or "")
            p = norm_platform(getattr(anchor, "platform", "")) or norm_platform(platform) or "douyin"
        if p not in PL_ORDER:
            return RoomInfo(live=False, status=-1, rid=rid, raw_ok=False)
        lock = self._locks.setdefault(p, asyncio.Lock())
        async with lock:
            await self._close_idle(keep=p)
            self._last_used[p] = time.monotonic()
            if p == "douyin":
                return await self.dy.fetch_room(rid, retries=retries)
            if p in ("kuaishou", "xiaohongshu"):
                br = await self._platform_br(p)
                try:
                    info = await br.fetch_room(rid, retries=min(retries, 1))
                except Exception as e:
                    self.log(f"[warn] {p} 取数异常，下次重建浏览器: {str(e)[:80]}")
                    await self._drop_platform(p)
                    return RoomInfo(live=False, status=-1, rid=rid, raw_ok=False)
                if not info.raw_ok:
                    # 只有页面真的没了（崩溃/断开）才丢弃重建；普通超时保留浏览器，下次不用重新冷启动
                    alive = False
                    try:
                        alive = br.page is not None and not br.page.is_closed()
                    except Exception:
                        alive = False
                    if not alive:
                        await self._drop_platform(p)
                return info
            if p == "shipinhao":
                ok = await asyncio.to_thread(_probe_stream, rid)
                return RoomInfo(live=ok, status=2 if ok else 0, rid=rid, title="视频号直播流",
                                flv={"SD1": rid} if ok else {}, hls={}, raw_ok=True)
        return RoomInfo(live=False, status=-1, rid=rid, raw_ok=False)