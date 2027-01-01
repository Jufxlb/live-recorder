"""简易版管理器：只支持抖音直播间，只保留「录画面（标清/高清）/ 仅录音」和纯转写。

复用标准版的录制内核（session.watch / transcribe / 删除场次 / 浏览器取流），
去掉精转、话术成稿、违禁词、事件推送、多平台等全部高级功能，配置也单独一份。
"""
from __future__ import annotations

import asyncio
import errno
import json
import os
import re
import shutil
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import yaml

from recorder import APP_VERSION, asr_lite, ffrec, platforms
from recorder import session as sess
from recorder.config import ROOT, Anchor, Settings, load
from .manager import Manager

# 简易版只允许两档画质：SD1=标清 540p，SD2=高清 720p
LITE_QUALITY = {"SD1": "标清 540p", "SD2": "高清 720p"}
LITE_MODES = ("audio", "video")
LITE_ASR_MODELS = ("small", "medium")
LITE_CONFIG_PATH = ROOT / "config" / "anchors.yaml"

# 单路口径：接口明确下播后尽快收当前 ts；网络错误不能误判成下播。
LITE_END_POLL_SEC = 5
LITE_RETRY_SEC = 3
LITE_URL_RETRY_SEC = 5
LITE_MIN_CHUNK_BYTES = 100_000
LITE_ERROR_MESSAGES = {
    "invalid_link": "链接不合法，请粘贴抖音直播间链接、分享文案或房间号",
    "offline": "主播未开播或已下播",
    "stream_failed": "取流或录制失败，会自动重试",
    "disk_full": "磁盘空间不足，请清理空间后再录",
    "permission": "没有写入权限，或录制文件被其他程序占用",
    "network": "网络异常，正在自动重试",
}
LITE_ERROR_CODES = tuple(LITE_ERROR_MESSAGES)


def lite_error(code: str, detail: str = "") -> dict:
    """简易版只允许六类错误码；detail 只放排查细节，不替代用户文案。"""
    if code not in LITE_ERROR_MESSAGES:
        code = "stream_failed"
    msg = LITE_ERROR_MESSAGES[code]
    if detail:
        msg = f"{msg}（{str(detail)[:120]}）"
    return {"code": code, "msg": msg}


def classify_lite_exception(exc: BaseException | None = None, *, disk_free_gb: float | None = None,
                           disk_min_gb: float = 0.0) -> str:
    if disk_free_gb is not None and disk_min_gb and disk_free_gb < disk_min_gb:
        return "disk_full"
    if isinstance(exc, PermissionError):
        return "permission"
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == errno.ENOSPC:
        return "disk_full"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError, OSError)):
        return "network"
    return "stream_failed"


def chunk_state(path: Path, min_bytes: int = LITE_MIN_CHUNK_BYTES) -> str:
    """missing / empty / invalid / valid；0 字节和过小残片不能进合并列表。"""
    try:
        size = path.stat().st_size
    except OSError:
        return "missing"
    if size == 0:
        return "empty"
    if size < min_bytes:
        return "invalid"
    return "valid"


def discard_bad_chunk(path: Path, log=print, min_bytes: int = LITE_MIN_CHUNK_BYTES) -> str:
    state = chunk_state(path, min_bytes)
    if state == "valid":
        return state
    if state in ("empty", "invalid"):
        try:
            size = path.stat().st_size
            path.unlink(missing_ok=True)
            log(f"[clean] 删除{('0字节' if size == 0 else '过小')}残片：{path.name}（{size}B）")
        except OSError as ex:
            log(f"[warn] 残片删除失败：{path} {ex!r}")
    return state


DEFAULT_CONFIG: dict = {
    "defaults": {
        "poll_seconds": 30,
        "offline_confirm": 1,
        "chunk_minutes": 30,
        "quality_order": ["SD1", "SD2"],
        "record_mode": "video",
        "output_dir": "output",
        "profile_dir": "data/browser_profile",
        "transcribe_model": "small",
        "transcribe_device": "auto",
        "transcribe_compute": "int8",
        "language": "zh",
        "transcribe_prompt": False,
        "asr_hotwords": True,
        "asr_fast": True,
        "proofread_enabled": False,
        "ark_api_key": "",
        "keep_days": 14,
        "keep_ts": False,
        "resume_window": 30,
        "rename_rule": "",
        "max_tasks": 3,
        "max_split": 0,
        "disk_min_gb": 2.0,
        "sound_enabled": True,
        "watch_window": "",
        "min_valid_seconds": 25,
        "folder_layout": "author",
        "post_script": "",
    },
    "anchors": [],
}


def ensure_lite_config(path: Path | None = None) -> Path:
    p = Path(path) if path else LITE_CONFIG_PATH
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml.safe_dump(DEFAULT_CONFIG, allow_unicode=True, sort_keys=False),
                     encoding="utf-8")
    return p


class PctEta:
    """根据 whisper 已处理百分比估算完成时刻。"""

    def __init__(self, target_pct: int = 99):
        self.target_pct = target_pct
        self.first_pct: int | None = None
        self.first_at: float | None = None
        self.deadline: float | None = None

    def reset(self) -> None:
        self.first_pct = None
        self.first_at = None
        self.deadline = None

    def update(self, pct: int, now: float | None = None) -> float | None:
        now = time.time() if now is None else now
        pct = max(0, min(self.target_pct, int(pct or 0)))
        if pct <= 0:
            self.first_pct = 0
            self.first_at = now
            self.deadline = None
            return None
        if self.first_at is None or self.first_pct is None or pct < self.first_pct:
            self.first_pct = pct
            self.first_at = now
        elapsed = now - self.first_at
        done_pct = pct - self.first_pct
        if pct >= self.target_pct:
            self.deadline = now
        elif elapsed >= 0.5 and done_pct > 0:
            rate = done_pct / elapsed  # 百分比/秒
            self.deadline = now + (self.target_pct - pct) / rate if rate > 0 else None
        return self.deadline

    def remaining(self, now: float | None = None) -> float | None:
        if self.deadline is None:
            return None
        now = time.time() if now is None else now
        return max(0.0, self.deadline - now)


class LiteManager(Manager):
    def __init__(self, config_path: Path | None = None):
        self.config_path = ensure_lite_config(config_path)
        super().__init__(cfg=load(self.config_path))
        self._asr_eta = PctEta()
        self._sanitize_cfg()

    # ---------- 配置约束 ----------
    def _sanitize_cfg(self) -> None:
        cfg = self.cfg
        if cfg.record_mode not in LITE_MODES:
            cfg.record_mode = "video"
        order = [q for q in (cfg.quality_order or []) if q in LITE_QUALITY]
        for q in ("SD1", "SD2"):
            if q not in order:
                order.append(q)
        cfg.quality_order = order[:2] if len(order) >= 2 else ["SD1", "SD2"]
        cfg.proofread_enabled = False
        model = str(getattr(cfg, "transcribe_model", "small") or "small")
        cfg.transcribe_model = model if model in LITE_ASR_MODELS else "small"
        cfg.asr_fast = bool(getattr(cfg, "asr_fast", True))
        # 简易版录制循环把“网络失败”和“明确下播”分开处理；这里只保留 1 次明确下播确认。
        cfg.offline_confirm = 1
        cfg.notify_enabled = False
        cfg.alert_push_enabled = False
        cfg.watch_window = ""
        cfg.post_script = ""
        cfg.folder_layout = "author"
        anchors = []
        for a in cfg.anchors:
            if (a.platform or "douyin").lower() != "douyin":
                continue
            mode = a.mode if a.mode in LITE_MODES else ""
            qual = a.quality if a.quality in LITE_QUALITY else ""
            anchors.append(replace(a, platform="douyin", mode=mode, quality=qual, window=""))
        cfg.anchors = anchors

    def reload(self):
        self.cfg = load(self.config_path)
        self._sanitize_cfg()

    # ---------- 浏览器 / 取流（简易版用纯 HTTP，不依赖 playwright） ----------
    async def _ensure_browser(self):
        if self._browser_lock is None:
            self._browser_lock = asyncio.Lock()
        async with self._browser_lock:
            if self.br is None:
                from recorder.browser_lite import LiteDouyinBrowser

                br = LiteDouyinBrowser(
                    str(self.cfg.workspace_path(self.cfg.profile_dir)), self.log)
                await br.start()
                self.br = br
            return self.br

    def _fetch(self, anchor, platform: str = "", retries: int = 2):
        """简易版只走抖音通道，不认其它平台。"""
        if isinstance(anchor, str):
            rid = anchor
        else:
            rid = str(getattr(anchor, "rid", "") or "")
        return super()._fetch(rid, "douyin", retries=retries)

    async def _fetch_room_safe(self, anchor):
        try:
            room = await self._fetch(anchor, retries=1)
            return room, None
        except Exception as ex:
            code = classify_lite_exception(ex)
            return None, lite_error(code, repr(ex))

    def _set_watch_error(self, e: dict, code: str, detail: str, asr: str = "") -> None:
        err = lite_error(code, detail)
        e["error_code"] = code
        e["error_msg"] = err["msg"]
        if asr:
            e["asr"] = asr
        self.log(f"[lite:{code}] {detail}")

    def check(self, rid: str):
        """手动查状态：除了返回给弹窗，也把结果写回列表，避免“点了没反应”。"""
        anchor = next((a for a in self.cfg.anchors if a.rid == rid), None)
        name = anchor.name if anchor else rid
        st = self.state.setdefault(rid, {"name": name, "rid": rid})
        raw = super().check(rid)

        detail = str(raw.get("error") or "")
        if detail or raw.get("status") == -1:
            low = detail.lower()
            code = "network" if any(k in low for k in (
                "timeout", "timed out", "connection", "network", "resolve", "ssl",
                "eof", "reset", "临时", "网络")) else "stream_failed"
            if raw.get("status") == -1 and not detail:
                detail = "房间接口未返回有效数据"
            err = lite_error(code, detail)
            st.update(last_check=datetime.now().strftime("%H:%M:%S"),
                      error_code=code, error_msg=err["msg"])
            if rid not in self._tasks:
                st["asr"] = "查询失败"
            self.log(f"[lite:{code}] 手动查询 {name} 失败：{detail}")
            return {"ok": False, "code": code, "msg": err["msg"], **raw}

        st.update(
            live=bool(raw.get("live")),
            title=raw.get("title") or "",
            user_count=raw.get("user_count") or "",
            last_check=datetime.now().strftime("%H:%M:%S"),
            error_code="", error_msg="",
        )
        if rid not in self._tasks:
            st["asr"] = "在播，未开始监控" if raw.get("live") else "未开播"
        return {"ok": True, "msg": "查询成功", **raw}

    @staticmethod
    def _write_metric(sdir: Path | None, event: str, **data) -> None:
        if not sdir:
            return
        try:
            sdir.mkdir(parents=True, exist_ok=True)
            row = {
                "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "mono": round(time.monotonic(), 3),
                "event": event,
            }
            row.update(data)
            with (sdir / "录制指标.jsonl").open("a", encoding="utf-8") as fp:
                fp.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            pass

    async def _sleep(self, seconds: float, stop: asyncio.Event) -> None:
        await sess._sleep(max(0.0, float(seconds)), stop)

    async def _wait_explicit_offline(self, anchor, stop: asyncio.Event) -> bool:
        """录制中快速探活：只有接口明确成功且下播才触发收尾；网络失败继续让 ffmpeg 自愈。"""
        while not stop.is_set():
            await self._sleep(LITE_END_POLL_SEC, stop)
            if stop.is_set():
                return False
            try:
                room = await self._fetch(anchor, retries=0)
                if getattr(room, "raw_ok", True) and not room.live:
                    return True
            except Exception:
                # 网络抖动不能误判下播；ffmpeg 自身还有重连和读超时。
                pass
        return False

    async def _run_lite_chunk(self, anchor, url: str, out: Path, limit: int,
                             stop: asyncio.Event, e: dict, base_mb: float,
                             on_state, first_of_session: bool = True) -> tuple[str, dict]:
        mode = e.get("mode") or self.cfg.record_mode
        started = time.time()
        first_file_at = None
        offline_at = None
        stop_sent = False
        reason = ""
        job = asyncio.create_task(asyncio.to_thread(
            ffrec.record_chunk, url, out, limit, self.log, mode,
            platforms.ffmpeg_headers("douyin")))
        stop_wait = asyncio.create_task(stop.wait())
        offline_wait = asyncio.create_task(self._wait_explicit_offline(anchor, stop))
        try:
            while not job.done():
                wait_tasks = {job}
                if not stop_sent:
                    wait_tasks.update({stop_wait, offline_wait})
                done, _ = await asyncio.wait(
                    wait_tasks, timeout=2,
                    return_when=asyncio.FIRST_COMPLETED)
                now = time.time()
                if out.exists():
                    size = out.stat().st_size
                    if first_of_session and first_file_at is None and size > 0:
                        first_file_at = now
                        delay = first_file_at - started
                        self.log(f"[metric] {anchor.name} 首个录制文件出现：{delay:.1f}s")
                        self._write_metric(
                            out.parent, "first_file", elapsed_s=round(delay, 2),
                            file=out.name, size=size)
                    e.update(chunks=e.get("chunks", 0),
                             mb=round(base_mb + size / 1048576, 1))
                    on_state(dict(e))
                free_gb = self._free_gb()
                if self.cfg.disk_min_gb and free_gb < self.cfg.disk_min_gb:
                    reason = "disk_full"
                    self._set_watch_error(e, "disk_full", f"剩余 {free_gb:.1f}GB")
                    ffrec.stop_chunk(out)
                    stop_sent = True
                    break
                if stop_wait in done and not stop_sent:
                    reason = "stopped"
                    stop_sent = True
                    ffrec.stop_chunk(out)
                if offline_wait in done and not stop_sent:
                    explicit_offline = False
                    try:
                        explicit_offline = bool(offline_wait.result())
                    except Exception:
                        explicit_offline = False
                    if explicit_offline:
                        reason = "offline"
                        offline_at = time.time()
                        self.log(f"[end] {anchor.name} 接口确认下播，通知 ffmpeg 收尾")
                        stop_sent = True
                        self._write_metric(out.parent, "offline_detected", file=out.name)
                        ffrec.stop_chunk(out)
                if job in done:
                    break
        finally:
            for task in (stop_wait, offline_wait):
                if not task.done():
                    task.cancel()
            await asyncio.gather(stop_wait, offline_wait, return_exceptions=True)
        try:
            await job
        except Exception as ex:
            self.log(f"[warn] 录制任务异常: {ex!r}")
        saved_at = time.time()
        metrics = {
            "started_at": started, "first_file_at": first_file_at,
            "offline_at": offline_at, "saved_at": saved_at,
            "end_to_chunk_s": round(saved_at - offline_at, 2) if offline_at else None,
            "duration_s": round(saved_at - started, 2),
        }
        if offline_at is not None:
            self.log(f"[metric] {anchor.name} 下播确认到分段落盘：{metrics['end_to_chunk_s']}s")
            self._write_metric(out.parent, "chunk_saved", file=out.name,
                               **{k: v for k, v in metrics.items() if k.endswith("_s")})
        return reason, metrics

    async def _finalize_lite_session(self, sdir: Path, stamp: str, ext: str,
                                    chunks: list[Path], anchor, mode: str, e: dict,
                                    stop_reason: str, rec_start: float, on_state):
        if not chunks:
            e.update(asr="本场无内容")
            on_state(dict(e))
            return None
        final = await asyncio.to_thread(
            ffrec.merge_chunks, chunks, sdir / f"{stamp}.{ext}", self.log)
        dur = await asyncio.to_thread(ffrec.probe_duration, final) if final else 0.0
        if final and dur <= 0:
            self.log(f"[warn] 合并成品无法读出时长：{final.name}")
        kept_ts = True
        if final and dur > 0 and not self.cfg.keep_ts:
            await asyncio.to_thread(ffrec.cleanup_chunks, chunks, self.log)
            kept_ts = False
        size_mb = round(sum(c.stat().st_size for c in chunks if c.exists()) / 1048576, 1)
        if final and final.exists():
            size_mb = round(final.stat().st_size / 1048576, 1)
        meta = {
            "anchor": anchor.name, "rid": anchor.rid, "platform": "douyin", "start": stamp,
            "chunks": len(chunks), "mb": size_mb, "title": e.get("title", ""), "mode": mode,
            "duration_min": round(dur / 60, 1),
            "finished": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "kept_ts": kept_ts, "resumed": bool(e.get("resumed")),
            "file": final.name if final else "", "stop": stop_reason or "直播结束",
            "too_short": bool(self.cfg.min_valid_seconds and 0 < dur < self.cfg.min_valid_seconds),
            "lite": True,
        }
        (sdir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        e.update(asr="已收工", mb=size_mb, finalized=True,
                 finalized_at=meta["finished"], final_file=meta["file"])
        on_state(dict(e))
        self._write_metric(sdir, "finalized", duration_s=round(dur, 2),
                           chunks=len(chunks), file=meta["file"], stop=meta["stop"])
        return final

    async def _lite_record_once(self, anchor, stop: asyncio.Event, on_state,
                               max_minutes: float = 0,
                               first_live_at: float | None = None) -> None:
        mode = anchor.mode if anchor.mode in LITE_MODES else self.cfg.record_mode
        e = sess._idle(anchor, mode)
        e.update(error_code="", error_msg="", finalized=False)
        on_state(dict(e))
        deadline = time.time() + max_minutes * 60 if max_minutes else 0.0

        resume = await asyncio.to_thread(sess.find_resume, self.cfg, anchor)
        if resume:
            sdir, stamp, old_chunks = resume
            valid_chunks = []
            for chunk in old_chunks:
                if discard_bad_chunk(chunk, self.log) == "valid":
                    valid_chunks.append(chunk)
            chunks = valid_chunks
            e.update(resumed=True)
            self.log(f"[resume] {anchor.name} 续录上一场：{sdir}（有效 {len(chunks)} 块）")
            await asyncio.to_thread(ffrec.kill_orphans, sdir, self.log)
        else:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            sdir = sess.session_dir_for(self.cfg, anchor, stamp)
            chunks = []
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "owner.pid").write_text(str(os.getpid()), encoding="utf-8")
        ext = "m4a" if mode == "audio" else "mp4"
        try:
            rec_start = datetime.strptime(sdir.name, "%Y%m%d_%H%M%S").timestamp()
        except Exception:
            rec_start = time.time()
        e.update(session_dir=str(sdir), chunks=len(chunks),
                 mb=round(sum(c.stat().st_size for c in chunks if c.exists()) / 1048576, 1),
                 rec_start=rec_start, asr="准备中")
        on_state(dict(e))
        self.log(f"[mode] {anchor.name} 简易版录制：{mode} -> {sdir}")

        stop_reason = ""
        engaged = False
        detected_wall = first_live_at
        while not stop.is_set():
            now = time.time()
            if deadline and now >= deadline:
                stop_reason = "已录满设定时长"
                break
            free_gb = self._free_gb()
            if self.cfg.disk_min_gb and free_gb < self.cfg.disk_min_gb:
                stop_reason = "disk_full"
                self._set_watch_error(e, "disk_full", f"剩余 {free_gb:.1f}GB")
                break

            room, fetch_err = await self._fetch_room_safe(anchor)
            if fetch_err:
                self._set_watch_error(e, fetch_err["code"], fetch_err["msg"], "网络异常，重试中")
                on_state(dict(e))
                await self._sleep(LITE_RETRY_SEC, stop)
                continue
            if not getattr(room, "raw_ok", True):
                err = lite_error("network", "房间接口未返回有效数据")
                self._set_watch_error(e, "network", err["msg"], "取房间信息失败，重试中")
                on_state(dict(e))
                await self._sleep(LITE_RETRY_SEC, stop)
                continue

            e.update(live=bool(room.live), title=getattr(room, "title", "") or "",
                     user_count=getattr(room, "user_count", "") or "",
                     last_check=datetime.now().strftime("%H:%M:%S"),
                     error_code="", error_msg="")
            if not room.live:
                # 单场循环只负责“这一场”；回到外层后继续等下一次开播。
                stop_reason = "直播结束"
                break

            if not e.get("live_since"):
                live_ts = detected_wall or time.time()
                detected_wall = None
                e["live_since"] = datetime.fromtimestamp(live_ts).strftime("%Y-%m-%d %H:%M:%S")
                self.log(f"[live] {anchor.name} 接口确认开播：{e['live_since']}")
                self._write_metric(sdir, "live_detected", live_since=e["live_since"],
                                   poll_seconds=self.cfg.poll_seconds,
                                   from_outer_detect=first_live_at is not None)

            url = room.best_url([anchor.quality] if anchor.quality else self.cfg.quality_order)
            if not url:
                err = lite_error("stream_failed", "在播但没有可用流地址")
                self._set_watch_error(e, "stream_failed", err["msg"], "取流失败，重试中")
                on_state(dict(e))
                await self._sleep(LITE_URL_RETRY_SEC, stop)
                continue

            engaged = True
            if deadline:
                limit = max(15, min(int(self.cfg.chunk_minutes * 60), int(deadline - time.time())))
            else:
                limit = int(self.cfg.chunk_minutes * 60)
            out = sdir / f"chunk_{len(chunks):03d}.ts"
            base_mb = sum(c.stat().st_size for c in chunks if c.exists()) / 1048576
            e.update(asr="录制中", session_dir=str(sdir), chunks=len(chunks),
                     mb=round(base_mb, 1))
            on_state(dict(e))
            chunk_reason, metrics = await self._run_lite_chunk(
                anchor, url, out, limit, stop, e, base_mb, on_state,
                first_of_session=not chunks)

            if discard_bad_chunk(out, self.log) == "valid":
                chunks.append(out)
                e.update(chunks=len(chunks),
                         mb=round(sum(c.stat().st_size for c in chunks) / 1048576, 1))
                on_state(dict(e))
                self._write_metric(sdir, "chunk_valid", file=out.name,
                                   chunks=len(chunks), **{k: v for k, v in metrics.items()
                                                         if k.endswith("_s")})
            else:
                self._write_metric(sdir, "chunk_discarded", file=out.name)

            if stop.is_set():
                stop_reason = "手动停止"
                break
            if chunk_reason == "offline":
                stop_reason = "直播结束"
                break
            if chunk_reason == "disk_full":
                stop_reason = "disk_full"
                break
            if deadline and time.time() >= deadline:
                stop_reason = "已录满设定时长"
                break
            # ffmpeg 被 kill / 断流退出：接口仍在播就立刻取新流；残片场景稍等避免空转。
            if out not in chunks:
                await self._sleep(LITE_RETRY_SEC, stop)

        if stop.is_set() and not stop_reason:
            stop_reason = "手动停止"
        final = await self._finalize_lite_session(
            sdir, stamp, ext, chunks, anchor, mode, e, stop_reason, rec_start, on_state)
        if final and (sdir / "meta.json").exists() and not self._quitting:
            try:
                await self._process_dir(sdir, anchor.name)
            except Exception as ex:
                self.log(f"[warn] {anchor.name} 收工后转写失败：{ex!r}")

    async def _lite_watch(self, anchor, stop: asyncio.Event, on_state,
                         max_minutes: float = 0) -> None:
        """整夜守护：等待开播 -> 单场录制收尾 -> 继续等下一场。"""
        mode = anchor.mode if anchor.mode in LITE_MODES else self.cfg.record_mode
        deadline = time.time() + max_minutes * 60 if max_minutes else 0.0
        announced_live = False

        while not stop.is_set():
            if deadline and time.time() >= deadline:
                return
            e = sess._idle(anchor, mode)
            e.update(error_code="", error_msg="", finalized=False)
            if announced_live:
                e["asr"] = "上一场已收工，等待下一次开播"
            on_state(dict(e))

            room, fetch_err = await self._fetch_room_safe(anchor)
            if fetch_err:
                self._set_watch_error(e, fetch_err["code"], fetch_err["msg"], "网络异常，重试中")
                on_state(dict(e))
                await self._sleep(LITE_RETRY_SEC, stop)
                continue
            if not getattr(room, "raw_ok", True):
                err = lite_error("network", "房间接口未返回有效数据")
                self._set_watch_error(e, "network", err["msg"], "取房间信息失败，重试中")
                on_state(dict(e))
                await self._sleep(LITE_RETRY_SEC, stop)
                continue

            e.update(live=bool(room.live), title=getattr(room, "title", "") or "",
                     user_count=getattr(room, "user_count", "") or "",
                     last_check=datetime.now().strftime("%H:%M:%S"),
                     error_code="", error_msg="")
            if not room.live:
                e["asr"] = "待机"
                on_state(dict(e))
                announced_live = False
                poll = max(5, int(self.cfg.poll_seconds))
                if deadline:
                    poll = min(poll, max(1, int(deadline - time.time())))
                await self._sleep(poll, stop)
                continue

            announced_live = True
            detected_at = time.time()
            remaining = (deadline - time.time()) / 60 if deadline else 0
            await self._lite_record_once(
                anchor, stop, on_state, max_minutes=max(0.0, remaining),
                first_live_at=detected_at)
            if stop.is_set():
                return
            # 给接口状态一点收敛时间，再进入下一轮开播探测。
            await self._sleep(LITE_RETRY_SEC, stop)

    async def _run_anchor(self, anchor: Anchor, stop: asyncio.Event, max_minutes: float):
        recorded: dict = {}

        def on_state(s: dict):
            s["running"] = True
            s.pop("_stream", "")
            self.state[anchor.rid] = s
            if s.get("session_dir"):
                recorded.update(s)

        try:
            await self._lite_watch(anchor, stop, on_state, max_minutes)
        except Exception as ex:
            code = classify_lite_exception(ex)
            err = lite_error(code, repr(ex))
            st = self.state.setdefault(anchor.rid, {"name": anchor.name, "rid": anchor.rid})
            st.update(error_code=code, error_msg=err["msg"], asr=err["msg"])
            self.log(f"[error] {anchor.name} 录制任务异常：{err['msg']}")
        finally:
            if anchor.rid in self.state:
                self.state[anchor.rid]["running"] = False
                self.state[anchor.rid].pop("stopping", None)
            self._tasks.pop(anchor.rid, None)
            sdir = recorded.get("session_dir") or self.state.get(anchor.rid, {}).get("session_dir")
            if sdir and (Path(sdir) / "meta.json").exists() and not self._quitting:
                await self._process_dir(Path(sdir), anchor.name)

    # ---------- 直播间管理 ----------
    def add_from_text(self, text: str):
        raw = (text or "").strip()
        if not raw:
            return {"ok": False, "code": "invalid_link", "msg": "粘贴抖音直播间链接或房间号"}
        if platforms.is_stream_url(raw):
            return {"ok": False, "code": "invalid_link",
                    "msg": "简易版只支持抖音直播间，不支持直接粘贴流地址"}
        p = platforms.detect(raw)
        if p and p != "douyin":
            return {"ok": False, "code": "invalid_link",
                    "msg": "简易版只支持抖音直播间，不支持快手 / 小红书 / 视频号"}
        # 兜底：明显是别的平台链接也拦掉
        low = raw.lower()
        if any(k in low for k in ("kuaishou", "chenzhongtech", "xiaohongshu", "xhslink",
                                   "weixin.qq.com", "channels.weixin")):
            return {"ok": False, "code": "invalid_link",
                    "msg": "简易版只支持抖音直播间，不支持快手 / 小红书 / 视频号"}
        from recorder.browser_lite import resolve_douyin_lite
        r = resolve_douyin_lite(raw, profile_dir=str(self.cfg.workspace_path(self.cfg.profile_dir)))
        if not r.get("ok") or not r.get("rid"):
            code = "network" if "打开失败" in str(r.get("msg") or "") else "invalid_link"
            err = lite_error(code, r.get("msg") or "没解析出抖音直播间")
            return {"ok": False, "code": code, "msg": err["msg"]}
        rid = str(r["rid"]).strip()
        if not (rid.isdigit() and len(rid) >= 5):
            err = lite_error("invalid_link", "房间号格式不正确")
            return {"ok": False, "code": "invalid_link", "msg": err["msg"]}
        if any(a.rid == rid for a in self.cfg.anchors):
            return {"ok": True, "msg": f"已经在列表里：{r.get('name') or rid}", "rid": rid, "exists": True}
        with self._cfg_lock:
            anchors = [a.to_dict() for a in self.cfg.anchors]
            anchors.append({"name": str(r.get("name") or rid), "rid": rid,
                            "platform": "douyin"})
            self._write_anchors(anchors)
        return {"ok": True, "msg": f"已加入：{r.get('name') or rid}", "rid": rid, "exists": False}

    def save_anchors(self, anchors: list[dict]):
        """只接受抖音直播间，平台字段一律写死 douyin；模式/画质只留合法值。"""
        with self._cfg_lock:
            clean = []
            for a in anchors or []:
                rid = str(a.get("rid", "")).strip()
                plat = platforms.norm_platform(str(a.get("platform") or "douyin")) or "douyin"
                if plat != "douyin" or not (rid.isdigit() and len(rid) >= 5):
                    continue
                mode = a.get("mode") if a.get("mode") in LITE_MODES else ""
                qual = a.get("quality") if a.get("quality") in LITE_QUALITY else ""
                clean.append({
                    "name": str(a.get("name") or rid), "rid": rid, "platform": "douyin",
                    **({"mode": mode} if mode else {}),
                    **({"quality": qual} if qual else {}),
                    **({"disabled": True} if a.get("disabled") else {}),
                })
            return self._write_anchors(clean)

    def _write_anchors(self, items: list[dict]):
        raw = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
        raw["anchors"] = items
        self.config_path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
                                    encoding="utf-8")
        self.reload()
        return {"ok": True}

    def update_anchor(self, rid: str, mode: str | None = None, quality: str | None = None):
        rid = str(rid or "").strip()
        with self._cfg_lock:
            idx = next((i for i, a in enumerate(self.cfg.anchors) if a.rid == rid), None)
            if idx is None:
                return {"ok": False, "msg": "直播间不存在"}
            if rid in self._tasks:
                return {"ok": False, "msg": "正在监控录制中，先停止再改模式/画质"}
            if mode is not None and mode not in LITE_MODES:
                return {"ok": False, "msg": "录制模式只能是仅录音或录画面"}
            if quality is not None and quality not in LITE_QUALITY:
                return {"ok": False, "msg": "画质只能选标清或高清"}
            items = [a.to_dict() for a in self.cfg.anchors]
            it = items[idx]
            if mode is not None:
                it["mode"] = mode
            if quality is not None:
                it["quality"] = quality
            return self._write_anchors(items)

    def remove_anchor(self, rid: str):
        rid = str(rid or "").strip()
        with self._cfg_lock:
            if rid in self._tasks:
                return {"ok": False, "msg": "正在监控录制中，先停止再删除"}
            idx = next((i for i, a in enumerate(self.cfg.anchors) if a.rid == rid), None)
            if idx is None:
                return {"ok": False, "msg": "直播间不存在"}
            items = [a.to_dict() for a in self.cfg.anchors if a.rid != rid]
            return self._write_anchors(items)

    def start_anchor(self, rid: str, name: str = "", mode: str = "",
                     quality: str = "", max_minutes: float = 0):
        rid = str(rid or "").strip()
        mode = mode if mode in LITE_MODES else ""
        quality = quality if quality in LITE_QUALITY else ""
        return super().start_anchor(rid, name, mode, quality, max_minutes)

    # ---------- 设置 ----------
    def save_settings(self, data: dict):
        with self._cfg_lock:
            raw = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
            d = raw.setdefault("defaults", {})
            if data.get("record_mode") in LITE_MODES:
                d["record_mode"] = data["record_mode"]
            if data.get("quality") in LITE_QUALITY:
                prefer = data["quality"]
                d["quality_order"] = [prefer, "SD2" if prefer == "SD1" else "SD1"]
            try:
                poll = int(data.get("poll_seconds") or 0)
                if 10 <= poll <= 600:
                    d["poll_seconds"] = poll
            except Exception:
                pass
            if "asr_fast" in data:
                d["asr_fast"] = bool(data.get("asr_fast"))
            model = data.get("asr_model") or data.get("transcribe_model")
            if model in LITE_ASR_MODELS:
                d["transcribe_model"] = str(model)
            # 固定项：简易版永远不做精转、不写话术成稿
            d["proofread_enabled"] = False
            self.config_path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
                                        encoding="utf-8")
            self.reload()
            return {"ok": True}

    # ---------- 后处理：只做转写 ----------
    async def _process_dir(self, sdir: Path, name: str, force: bool = False):
        if not force and not (sdir / "meta.json").exists():
            self.log(f"[skip] {sdir.name} 还没收工，先不转写（收工后会自动补）")
            return
        async with self._asr_lock:
            exts = sorted(list(sdir.glob("*.mp4")) + list(sdir.glob("*.m4a")))
            if not exts:
                return
            media = exts[0]
            meta = {}
            if (sdir / "meta.json").exists():
                try:
                    meta = json.loads((sdir / "meta.json").read_text(encoding="utf-8"))
                except Exception:
                    meta = {}
            key = meta.get("rid") or name
            st = self.state.setdefault(key, {"name": name, "rid": key})
            self._asr_eta.reset()
            self.asr_prog = {"dir": str(sdir), "pct": 0, "name": name,
                             "phase": "解音频", "eta_deadline": None}

            def _prog(pct: int, phase: str = "转写"):
                prev_phase = str(self.asr_prog.get("phase") or "")
                if phase != prev_phase:
                    self._asr_eta.reset()
                deadline = self._asr_eta.update(pct) if phase == "转写" else None
                self.asr_prog = {
                    "dir": str(sdir), "pct": int(pct), "name": name, "phase": phase,
                    "eta_deadline": deadline,
                }

            try:
                st["asr"] = "转写中"
                rows = await asyncio.to_thread(asr_lite.transcribe, media, sdir,
                                               self.cfg, log=self.log, progress=_prog)
                mins = (float(rows[-1]["end"]) / 60) if rows else 0.0
                st["asr"] = f"转写完成（约 {mins:.0f} 分钟）" if rows else "转写完成（无有效语音）"
                self.log(f"[done] {sdir} 转写完成：{len(rows)} 条")
            except Exception as e:
                st["asr"] = f"转写失败：{e}"
                self.log(f"[error] 转写失败: {e!r}")
            finally:
                self._asr_eta.reset()
                self.asr_prog = {"dir": "", "pct": 0, "name": "", "phase": "",
                                 "eta_deadline": None}

    # ---------- 快照 ----------
    def snapshot(self) -> dict:
        with self._cfg_lock:
            anchors = list(self.cfg.anchors)
            cfg_mode = self.cfg.record_mode
            cfg_quality = self.cfg.quality_order[0]
            poll = self.cfg.poll_seconds
            asr_fast = bool(getattr(self.cfg, "asr_fast", True))
            asr_model = self.cfg.transcribe_model if self.cfg.transcribe_model in LITE_ASR_MODELS else "small"
            out_path = str(self.cfg.path())
        prog = dict(self.asr_prog or {})
        a_list = []
        for a in anchors:
            st = self.state.get(a.rid, {}) or {}
            mode = a.mode or cfg_mode
            running = a.rid in self._tasks or bool(st.get("running"))
            a_list.append({
                "rid": a.rid, "name": a.name,
                "mode": mode, "quality": a.quality or (cfg_quality if mode == "video" else ""),
                "running": running,
                "stopping": bool(st.get("stopping")),
                "live": bool(st.get("live")),
                "title": st.get("title") or "",
                "user_count": st.get("user_count") or "",
                "asr": st.get("asr") or ("准备中" if running else "待机"),
                "mb": st.get("mb") or 0.0,
                "chunks": st.get("chunks") or 0,
                "session_dir": st.get("session_dir") or "",
                "rec_sec": int(max(0, time.time() - st["rec_start"])) if st.get("rec_start") and running else 0,
                "last_check": st.get("last_check") or "",
                "error_code": st.get("error_code") or "",
                "error_msg": st.get("error_msg") or "",
            })
        s_list = []
        for s in self.sessions():
            d = Path(s["dir"])
            has_txt = s.get("has_srt") or (d / "逐字稿.txt").exists()
            busy = bool(prog.get("dir")) and Path(prog["dir"]).resolve() == d.resolve()
            phase = (prog.get("phase") or "转写") if busy else ""
            eta_deadline = None
            eta_sec = None
            if busy and phase == "转写":
                eta_deadline = prog.get("eta_deadline")
                if eta_deadline:
                    eta_sec = max(0.0, float(eta_deadline) - time.time())
            s_list.append({
                "anchor": s.get("anchor") or "", "dir": s["dir"], "start": s["start"],
                "mode": s.get("mode", "video"), "mb": s.get("mb", 0),
                "has_txt": has_txt, "busy": busy,
                "pct": int(prog.get("pct") or 0) if busy else 0,
                "phase": phase,
                "eta_deadline": eta_deadline,
                "eta_sec": round(eta_sec, 1) if eta_sec is not None else None,
                "html_dir": d.name,
            })
        stats = {
            "recording": sum(1 for a in a_list if a["running"]),
            "live": sum(1 for a in a_list if a["live"]),
            "sessions": len(s_list),
            "total_mb": round(sum(s["mb"] for s in s_list), 1),
            "free_gb": self._free_gb(),
            "asr_pct": int(prog.get("pct") or 0),
            "asr_phase": prog.get("phase") or "",
        }
        return {
            "meta": {"version": APP_VERSION, "edition": "简易版", "title": "抖音直播录制器（简易版）"},
            "anchors": a_list, "sessions": s_list, "stats": stats,
            "settings": {
                "record_mode": cfg_mode,
                "quality": cfg_quality if cfg_quality in LITE_QUALITY else "SD1",
                "poll_seconds": poll,
                "asr_fast": asr_fast,
                "asr_model": asr_model,
                "output_path": out_path,
            },
            "logs": list(self.logs)[-80:],
        }
