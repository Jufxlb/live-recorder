"""图形界面用的任务管理器：常驻事件循环 + 单间启停 + 状态快照。"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import yaml

from recorder import APP_VERSION, ffrec, split, transcribe
from recorder import notify
from recorder import proofread as pf
from recorder import platforms
from recorder.platforms import MultiBrowser, resolve_any
from recorder.config import ROOT, Anchor, Settings, load
from recorder import session as sess

CONFIG_PATH = ROOT / "config" / "anchors.yaml"


class Manager:
    def __init__(self, cfg: Settings | None = None):
        self.cfg: Settings = cfg or load()
        self.state: dict[str, dict] = {}
        self._tasks: dict[str, tuple[asyncio.Task, asyncio.Event]] = {}
        self._asr_lock: asyncio.Lock | None = None
        self._browser_lock: asyncio.Lock | None = None
        # 转写进度：{dir, pct, name, phase}，前端按 dir 匹配到场次行显示百分比
        self.asr_prog: dict = {"dir": "", "pct": 0, "name": "", "phase": ""}
        self.br: MultiBrowser | None = None
        self.loop = asyncio.new_event_loop()
        self._sessions_cache: tuple[float, list[dict]] = (0.0, [])
        self._cfg_lock = threading.RLock()
        self._quitting = False
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.logs: deque[str] = deque(maxlen=400)
        # 打包成窗口程序后 print 没有控制台，出问题看不到现场；
        # 顺手落一份滚动日志（3MB 一封顶，最多两份），排查用。
        self._log_path = ROOT / "logs" / "app.log"
        self._log_fp = None
        self._log_lock = threading.Lock()
        self._ready = threading.Event()
        self._br = Manager._Adapter(self)
        self._check_cache: dict[str, tuple[float, dict]] = {}

    # ---------- 生命周期 ----------
    def start(self):
        self.thread.start()
        self._ready.wait(5)
        self.log("[gui] 直播录制器已启动，日志同时写入 logs/app.log")
        # 每 6 小时清一遍过期的派生缓存
        threading.Thread(target=self._cleanup_loop, daemon=True, name="cleanup").start()
        try:
            asyncio.run_coroutine_threadsafe(self._prewarm(), self.loop)
        except Exception:
            pass

    def _cleanup_loop(self) -> None:
        while not self._quitting:
            time.sleep(6 * 3600)
            if self._quitting:
                return
            try:
                if len(self._derived) > 1500:
                    self._derived.clear()
            except Exception:
                pass

    async def _prewarm(self):
        """应用启动后在后台把会用到的浏览器先预热好，点「查状态」时不用再等冷启动。"""
        await asyncio.sleep(1.0)
        try:
            plats = []
            for a in self.cfg.anchors:
                p = platforms.norm_platform(a.platform)
                if not a.disabled and p in ("kuaishou", "xiaohongshu") and p not in plats:
                    plats.append(p)
            br = await self._ensure_browser()
            if plats:
                await asyncio.gather(*[br.warm(p) for p in plats], return_exceptions=True)
        except Exception as e:
            self.log(f"[warm] 后台预热异常: {str(e)[:60]}")

    def _warm_plats_async(self, plats: list[str]):
        try:
            if not self.loop.is_running():
                return
            plats = [p for p in dict.fromkeys(plats) if p in ("kuaishou", "xiaohongshu")]
            if not plats:
                return

            async def _go():
                try:
                    br = await self._ensure_browser()
                    await asyncio.gather(*[br.warm(p) for p in plats], return_exceptions=True)
                except Exception:
                    pass

            asyncio.run_coroutine_threadsafe(_go(), self.loop)
        except Exception:
            pass

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self._asr_lock = asyncio.Lock()
        self._browser_lock = asyncio.Lock()
        self.loop.call_soon(self._ready.set)
        self.loop.run_forever()

    class _Adapter:
        """把 Manager 的串行取数包装成 session.watch 要的 br 形状。"""

        def __init__(self, m):
            self.m = m

        async def fetch_room(self, anchor):
            return await self.m._fetch(anchor)

    def log(self, msg: str):
        line = f"{datetime.now().strftime('%H:%M:%S')} {msg}"
        self.logs.append(line)
        print(line, flush=True)
        self._log_file(line)

    def _log_file(self, line: str) -> None:
        try:
            with self._log_lock:
                if self._log_fp is None or self._log_fp.closed:
                    self._log_path.parent.mkdir(parents=True, exist_ok=True)
                    self._log_fp = self._log_path.open("a", encoding="utf-8")
                self._log_fp.write(line + "\n")
                self._log_fp.flush()
                if self._log_fp.tell() > 3 * 1024 * 1024:
                    self._log_fp.close()
                    self._log_fp = None
                    old = self._log_path.with_suffix(".log.1")
                    try:
                        if old.exists():
                            old.unlink()
                        self._log_path.rename(old)
                    except Exception:
                        pass
        except Exception:
            pass

    # ---------- 浏览器（懒加载，全局一个，取数串行） ----------
    async def _ensure_browser(self) -> MultiBrowser:
        # 预热和用户点「查状态」可能同时进来，用锁保证只起一个浏览器实例
        if self._browser_lock is None:
            self._browser_lock = asyncio.Lock()
        async with self._browser_lock:
            if self.br is None:
                br = MultiBrowser(str(self.cfg.workspace_path(self.cfg.profile_dir)), self.log)
                await br.start()
                self.br = br
            return self.br

    async def _fetch(self, anchor, platform: str = "", retries: int = 2):
        """anchor 可以是 Anchor 或 rid 字符串；多平台按 platform 分发。"""
        if isinstance(anchor, str):
            rid, p = anchor, platforms.norm_platform(platform) or "douyin"
        else:
            rid = str(getattr(anchor, "rid", "") or "")
            p = platforms.norm_platform(getattr(anchor, "platform", "")) or platforms.norm_platform(platform) or "douyin"
        br = await self._ensure_browser()
        # MultiBrowser 内部按平台分锁，不同平台互不阻塞，同平台串行
        room = await br.fetch_room(rid, platform=p, retries=retries)
        self._backfill_name(rid, getattr(room, "host_name", ""))
        return room

    def _backfill_name(self, rid: str, host_name: str) -> None:
        """解析不到昵称时名称回退成了 rid；首次拿到真实昵称后回填，不覆盖手动改过的名字。"""
        name = str(host_name or "").strip()[:60]
        if not name:
            return
        try:
            with self._cfg_lock:
                idx = next((i for i, a in enumerate(self.cfg.anchors)
                            if a.rid == rid and (not a.name or a.name == a.rid)), None)
                if idx is None:
                    return
                self.cfg.anchors[idx] = replace(self.cfg.anchors[idx], name=name)
                self.log(f"[name] 回填直播间昵称：{name}")
                self.save_anchors([a.to_dict() for a in self.cfg.anchors])
        except Exception as e:
            self.log(f"[name] 回填昵称失败（不影响录制）: {e!r}")

    # ---------- 主播任务 ----------
    def start_anchor(self, rid: str, name: str = "", mode: str = "",
                     quality: str = "", max_minutes: float = 0):
        if rid in self._tasks:
            return {"ok": False, "msg": "该直播间已在录制/监控中"}

        # 并发闸门：多号一起录会抢 CPU、上行带宽和磁盘，超过上限直接挡住
        limit = self.cfg.max_tasks
        if limit and len(self._tasks) >= limit:
            return {"ok": False, "msg": f"正在录制 {len(self._tasks)} 个，已达上限 {limit} 个（设置页可调）"}

        # 磁盘闸门：开录前先看余量，避免录到一半把盘写满
        try:
            free_gb = shutil.disk_usage(self.cfg.path()).free / (1024 ** 3)
        except Exception:
            free_gb = 999.0
        if self.cfg.disk_min_gb and free_gb < self.cfg.disk_min_gb:
            return {"ok": False, "msg": f"磁盘只剩 {free_gb:.1f} GB，低于下限 {self.cfg.disk_min_gb:g} GB，先清点空间再录"}

        if not name:
            name = next((a.name for a in self.cfg.anchors if a.rid == rid), rid)

        def _go():
            found = next((x for x in self.cfg.anchors if x.rid == rid), None)
            if found is not None:
                anchor = replace(found, name=name or found.name, mode=mode or found.mode,
                                 quality=quality or found.quality)
            else:
                anchor = Anchor(name=name or rid, rid=rid, mode=mode, quality=quality)
            stop = asyncio.Event()
            task = asyncio.create_task(self._run_anchor(anchor, stop, max_minutes))
            self._tasks[rid] = (task, stop)

        self.loop.call_soon_threadsafe(_go)
        return {"ok": True, "msg": "已开始"}

    async def _run_anchor(self, anchor: Anchor, stop: asyncio.Event, max_minutes: float):
        mode = anchor.mode or self.cfg.record_mode
        recorded: dict = {}

        def on_state(s: dict):
            s["running"] = True
            s.pop("_stream", "")
            self.state[anchor.rid] = s
            if s.get("session_dir"):
                recorded.update(s)

        try:
            await sess.watch(self._br, self.cfg, anchor, mode, stop,
                             on_state, self.log, max_minutes)
        except Exception as e:
            self.log(f"[error] {anchor.name} 任务异常: {e!r}")
        finally:
            if anchor.rid in self.state:
                self.state[anchor.rid]["running"] = False
                self.state[anchor.rid].pop("stopping", None)
            self._tasks.pop(anchor.rid, None)
            sdir = recorded.get("session_dir")
            if sdir and recorded.get("chunks") and not self._quitting:
                await self._process_dir(Path(sdir), anchor.name)

    async def _process_dir(self, sdir: Path, name: str, force: bool = False):
        # 没收工的场次不自动转写：这时候媒体只是中途合并的预览片，
        # 转出来是"半截稿"，续录收工后还得重跑，反而让人误以为漏录。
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
                meta = json.loads((sdir / "meta.json").read_text(encoding="utf-8"))
            key = meta.get("rid") or name
            st = self.state.setdefault(key, {"name": name, "rid": key})
            self.asr_prog = {"dir": str(sdir), "pct": 0, "name": name, "phase": "解音频"}

            def _prog(pct: int, phase: str = "转写"):
                # 从 asyncio.to_thread 的转写线程回调，只动这个 dict，够轻
                self.asr_prog = {"dir": str(sdir), "pct": int(pct), "name": name, "phase": phase}
            try:
                st["asr"] = "转写中"
                rows = await asyncio.to_thread(transcribe.transcribe, media, sdir,
                                               self.cfg, log=self.log, progress=_prog)
                proof_note = ""
                if pf.enabled(self.cfg):
                    self.asr_prog = {"dir": str(sdir), "pct": 96, "name": name, "phase": "精转"}
                    try:
                        pr = await asyncio.to_thread(pf.run, rows, sdir, self.cfg, self.log)
                        if pr.get("ok"):
                            if pr.get("failed_chunks") and not pr.get("applied"):
                                proof_note = f" · 精转失败({pr['failed_chunks']} 批，见日志)"
                            else:
                                proof_note = f" · 精转 {len(pr.get('applied') or [])} 处"
                                if pr.get("failed_chunks"):
                                    proof_note += f"（{pr['failed_chunks']} 批失败）"
                    except Exception as pex:
                        self.log(f"[proof] 精转异常（不影响逐字稿）：{pex!r}")
                self.asr_prog = {"dir": str(sdir), "pct": 99, "name": name, "phase": "拼稿"}
                stats = split.run(
                    rows, sdir, f"{name} · {sdir.name}",
                    {"直播间": name, "开播": sdir.name, "时长": f"{ffrec.probe_duration(media)/60:.0f}分钟"},
                    media=media)["stats"]
                st["asr"] = f"完成（{stats['modules_covered']}/{stats['modules_total']} 模块 · {stats['minutes']} 分钟{proof_note}）"
                self.log(f"[done] {sdir} 转写+话术成稿完成{proof_note}")
            except Exception as e:
                st["asr"] = f"失败：{e}"
                self.log(f"[error] 后处理失败: {e!r}")
            finally:
                self.asr_prog = {"dir": "", "pct": 0, "name": "", "phase": ""}

    async def _process_wrapper(self, sdir: Path, name: str, force: bool = False):
        await self._process_dir(sdir, name, force)

    def process(self, sdir: str, name: str = ""):
        """界面上点"补跑转写"。"""
        p = Path(sdir)
        if not p.exists():
            return {"ok": False, "msg": "目录不存在"}
        self.loop.call_soon_threadsafe(
            lambda: asyncio.create_task(self._process_wrapper(p, name or p.parent.name, True))
        )
        return {"ok": True, "msg": "已加入转写队列"}

    def delete_session(self, sdir: str):
        """删除一个场次目录（录制文件、逐字稿、成稿整目录删掉，不可恢复）。"""
        raw = (sdir or "").strip()
        if not raw:
            return {"ok": False, "msg": "缺少场次目录"}
        out = self.cfg.path().resolve()
        target = Path(raw).resolve()
        if target == out or out not in target.parents:
            return {"ok": False, "msg": "路径越界，只能删输出目录下的场次"}
        if not target.exists():
            return {"ok": False, "msg": "这个场次目录已经不在了"}
        if not target.is_dir():
            return {"ok": False, "msg": "不是场次目录"}
        # 正在录这个间：场次目录还在写，先停再删
        for a in self.cfg.anchors:
            if a.rid not in self._tasks:
                continue
            cur = str(self.state.get(a.rid, {}).get("session_dir", "") or "")
            if cur:
                try:
                    cp = Path(cur).resolve()
                    if cp == target or target in cp.parents:
                        return {"ok": False, "msg": f"「{a.name}」正在录制这个场次，先停止再删"}
                except Exception:
                    pass
        if str(target) == str(self.asr_prog.get("dir") or ""):
            return {"ok": False, "msg": "这个场次正在转写或精转，等它跑完再删"}
        try:
            size_mb = sum(f.stat().st_size for f in target.rglob("*") if f.is_file()) / 1048576
        except Exception:
            size_mb = 0.0
        try:
            shutil.rmtree(target)
        except Exception as e:
            return {"ok": False, "msg": f"删除失败：{e}"}
        try:
            pre = str(target)
            for k in [k for k in list(self._derived.keys()) if k.startswith(pre)]:
                self._derived.pop(k, None)
        except Exception:
            pass
        self._sessions_cache = (0.0, [])
        self.log(f"[del] 已删除场次：{target}（释放 {size_mb:.1f} MB）")
        return {"ok": True, "msg": f"已删除场次，释放 {size_mb:.1f} MB"}

    def proofread_only(self, sdir: str):
        """界面上点「精转」：不重跑语音转写，只拿已有逐字稿去大模型审校。"""
        p = Path(sdir)
        if not (p / "逐字稿.srt").exists():
            return {"ok": False, "msg": "这个场次还没有逐字稿，先等普通转写跑完"}
        if not pf.enabled(self.cfg):
            return {"ok": False, "msg": "先到「设置 → 转写」填豆包 API Key 并打开精转开关"}
        if self.asr_prog.get("dir") == str(p):
            return {"ok": False, "msg": "这个场次正在跑转写或精转"}
        self.loop.call_soon_threadsafe(lambda: asyncio.create_task(self._proof_wrapper(p)))
        return {"ok": True, "msg": "已加入精转队列，好了会显示在校订记录里"}

    async def _proof_wrapper(self, sdir: Path):
        async with self._asr_lock:
            self.asr_prog = {"dir": str(sdir), "pct": 50, "name": sdir.parent.name, "phase": "精转"}

            def _prog(pct: int, phase: str = "精转"):
                self.asr_prog = {"dir": str(sdir), "pct": int(pct), "name": sdir.parent.name, "phase": phase}
            try:
                rows = pf.parse_srt(sdir / "逐字稿.srt")
                if not rows:
                    self.log(f"[proof] {sdir.name} 逐字稿为空，跳过")
                    return
                # 精转不改原始逐字稿：从普通稿的拷贝开始改
                res = await asyncio.to_thread(pf.run, rows, sdir, self.cfg, self.log, _prog)
                self.log(f"[proof] {sdir.name} {res.get('msg')}")
            except Exception as e:
                self.log(f"[proof] 精转失败：{e!r}")
            finally:
                self.asr_prog = {"dir": "", "pct": 0, "name": "", "phase": ""}

    def stop_anchor(self, rid: str):
        if rid not in self._tasks:
            return {"ok": False, "msg": "该直播间没在跑"}

        def _stop():
            if rid in self._tasks:
                task, stop_ev = self._tasks[rid]
                stop_ev.set()
            st = self.state.setdefault(rid, {})
            st["stopping"] = True

        self.loop.call_soon_threadsafe(_stop)
        return {"ok": True, "msg": "正在停止并收尾"}

    def shutdown(self, timeout: float = 12.0) -> None:
        """退出程序前收尾：停录制、等分块落盘、关闭所有浏览器，避免残留 ffmpeg/Chromium。"""
        self._quitting = True
        for rid in list(self._tasks.keys()):
            try:
                self.stop_anchor(rid)
            except Exception:
                pass

        async def _fin():
            tasks = [t for t, _ in list(self._tasks.values()) if not t.done()]
            if tasks:
                await asyncio.wait(tasks, timeout=max(1.0, timeout - 5.0))
            if self.br is not None:
                try:
                    await asyncio.wait_for(self.br.close(), timeout=5)
                except Exception:
                    pass

        try:
            fut = asyncio.run_coroutine_threadsafe(_fin(), self.loop)
            fut.result(timeout=timeout)
        except Exception:
            pass
        try:
            # 兜底：极端情况下还有没退干净的录制 ffmpeg
            ffrec.kill_all()
        except Exception:
            pass

    def start_all(self):
        """一键开始所有启用中的主播（受并发上限约束）。"""
        started, skipped = [], []
        for a in self.cfg.anchors:
            if a.disabled:
                skipped.append(a.name)
                continue
            if a.rid in self._tasks:
                continue
            r = self.start_anchor(a.rid, a.name, a.mode, a.quality)
            if r.get("ok"):
                started.append(a.name)
            else:
                skipped.append(f"{a.name}（{r.get('msg')}）")
        return {"ok": True, "msg": f"已启动 {len(started)} 个，跳过 {len(skipped)} 个",
                "started": started, "skipped": skipped}

    def stop_all(self):
        for rid in list(self._tasks.keys()):
            self.stop_anchor(rid)
        return {"ok": True, "msg": "已全部停止"}

    def check(self, rid: str):
        plat = next((a.platform for a in self.cfg.anchors if a.rid == rid), "douyin")
        hit = self._check_cache.get(rid)
        if hit and time.time() - hit[0] < 4.0:
            return dict(hit[1])

        async def _go():
            try:
                # 手动查状态只要一次结果，失败不慢慢重试，几秒内就给结论
                return await self._fetch(rid, plat, retries=0)
            finally:
                pass

        fut = asyncio.run_coroutine_threadsafe(_go(), self.loop)
        try:
            room = fut.result(timeout=40)
            res = {"live": room.live, "title": room.title, "user_count": room.user_count,
                   "qualities": sorted((room.flv or {}).keys()), "status": room.status,
                   "name": getattr(room, "host_name", "")}
            self._check_cache[rid] = (time.time(), res)
            return dict(res)
        except Exception as e:
            return {"error": str(e)}

    # ---------- 配置读写 ----------
    def list_dir(self, sdir: str = "") -> dict:
        """网页内浏览输出目录：文件夹可继续点进去，文件给下载链接。"""
        out = self.cfg.path().resolve()
        target = Path(sdir).resolve() if sdir else out
        if target != out and out not in target.parents:
            return {"ok": False, "msg": "路径越界"}
        if not target.exists():
            return {"ok": False, "msg": "目录还不存在"}
        entries = []
        try:
            items = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except Exception as e:
            return {"ok": False, "msg": f"读不了目录：{e}"}
        for f in items:
            try:
                st = f.stat()
            except Exception:
                continue
            entries.append({
                "name": f.name, "path": str(f), "dir": f.is_dir(),
                "size": round(st.st_size / 1048576, 2) if f.is_file() else 0,
                "kb": round(st.st_size / 1024) if f.is_file() else 0,
                "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%m-%d %H:%M"),
            })
        parent = str(target.parent) if target != out else ""
        if parent and out not in Path(parent).resolve().parents and Path(parent).resolve() != out:
            parent = ""
        return {"ok": True, "path": str(target), "root": str(out),
                "parent": parent, "entries": entries}

    # ---------- 打开文件夹 ----------
    def open_dir(self, sdir: str = ""):
        """在资源管理器里打开输出目录（或某一场次的目录）。"""
        out = self.cfg.path().resolve()
        target = Path(sdir).resolve() if sdir else out
        if target != out and out not in target.parents:
            return {"ok": False, "msg": "路径越界"}
        if not target.exists():
            return {"ok": False, "msg": f"目录还不存在：{target}"}
        try:
            if os.name == "nt":
                os.startfile(str(target))       # noqa: S606
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except Exception as e:
            return {"ok": False, "msg": f"打不开文件夹：{e}"}
        return {"ok": True, "msg": str(target)}

    def reload(self):
        self.cfg = load()

    def _free_gb(self) -> float:
        try:
            return round(shutil.disk_usage(self.cfg.path()).free / (1024 ** 3), 1)
        except Exception:
            return 0.0

    def add_from_text(self, text: str):
        """外部（命令行、已运行实例）丢进来一条分享链接：解析并加进列表。"""
        r = resolve_any(text)
        if not r.get("ok") or not r.get("rid"):
            return {"ok": False, "msg": r.get("msg") or "没解析出直播间"}
        rid = str(r["rid"])
        if any(a.rid == rid for a in self.cfg.anchors):
            return {"ok": True, "msg": f"已经在列表里：{r.get('name') or rid}",
                    "rid": rid, "exists": True}
        self.cfg.anchors.append(Anchor(name=str(r.get("name") or rid), rid=rid,
                                       platform=r.get("platform") or "douyin"))
        self.save_anchors([a.to_dict() for a in self.cfg.anchors])
        return {"ok": True, "msg": f"已加入：{r.get('name') or rid}", "rid": rid, "exists": False}

    def save_settings(self, data: dict):
        with self._cfg_lock:
            return self._save_settings_impl(data)

    def _save_settings_impl(self, data: dict):
        raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
        d = raw.setdefault("defaults", {})
        for k in ("record_mode", "chunk_minutes", "poll_seconds", "transcribe_model",
                  "keep_days", "transcribe_prompt", "asr_hotwords", "quality_order", "keep_ts",
                  "proofread_enabled", "ark_api_key", "ark_base_url", "ark_model",
                  "proofread_min_conf",
                  "resume_window", "rename_rule", "max_tasks", "max_split",
                  "disk_min_gb", "sound_enabled", "watch_window", "min_valid_seconds",
                  "folder_layout", "post_script"):
            if k in data:
                d[k] = data[k]
        n = d.setdefault("notify", {})
        for k in ("enabled", "webhook", "type", "at_all", "start_tpl", "end_tpl"):
            if f"notify_{k}" in data:
                n[k] = data[f"notify_{k}"]
        n.setdefault("events", ["all"])
        CONFIG_PATH.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
                               encoding="utf-8")
        self.reload()
        return {"ok": True}

    def save_anchors(self, anchors: list[dict]):
        with self._cfg_lock:
            return self._save_anchors_impl(anchors)

    def _save_anchors_impl(self, anchors: list[dict]):
        raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
        items = []
        for a in anchors:
            rid = str(a.get("rid", "")).strip()
            platform = platforms.norm_platform(str(a.get("platform") or "douyin")) or "douyin"
            # 各平台 rid 校验：抖音纯数字；快手字母数字；小红书 24 位主页 id 或直播间数字；
            # 视频号只收 http(s) 的 flv/m3u8 流地址
            if platform == "douyin":
                valid = rid.isdigit() and len(rid) >= 5
            elif platform == "kuaishou":
                valid = bool(re.fullmatch(r"[A-Za-z0-9_-]{3,64}", rid)) and bool(re.search(r"[A-Za-z]", rid) or rid.isdigit())
            elif platform == "xiaohongshu":
                valid = bool(re.fullmatch(r"[0-9a-fA-F]{24}", rid) or re.fullmatch(r"\d{10,20}", rid))
            elif platform == "shipinhao":
                valid = bool(re.match(r"^https?://", rid, re.I)) and platforms.is_stream_url(rid)
            else:
                valid = False
            if not valid:
                self.log(f"[skip] 非法 {platform} rid 已忽略: {rid[:40]!r}")
                continue
            anchor = Anchor(
                name=str(a.get("name") or ("视频号直播流" if platform == "shipinhao" else rid)), rid=rid,
                quality=str(a.get("quality") or ""), mode=str(a.get("mode") or ""),
                window=str(a.get("window") or ""),
                note=str(a.get("note") or ""), platform=platform,
                sec_uid=str(a.get("sec_uid") or ""), unique_id=str(a.get("unique_id") or ""),
                avatar=str(a.get("avatar") or ""), disabled=bool(a.get("disabled", False)),
            )
            items.append(anchor.to_dict())
        raw["anchors"] = items
        CONFIG_PATH.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
                               encoding="utf-8")
        self.reload()
        self._warm_plats_async([a["platform"] for a in items if not a.get("disabled")])
        return {"ok": True}

    # ---------- 快照 ----------
    # 场次列表每 2 秒刷一次，读 srt 全文 / 话术成稿 json 太浪费；
    # 按文件 (mtime, size) 缓存派生值，文件变了才重新读。
    _derived: dict[str, tuple[float, int, object]] = {}

    @classmethod
    def _cached_file(cls, path: Path, fn):
        try:
            st = path.stat()
        except Exception:
            return None
        key = str(path)
        hit = cls._derived.get(key)
        if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
            return hit[2]
        try:
            val = fn(path)
        except Exception:
            val = None
        if len(cls._derived) > 3000:      # 场次删了也不会回收，攒多了整体清一次
            cls._derived.clear()
        cls._derived[key] = (st.st_mtime, st.st_size, val)
        return val

    def sessions(self, limit: int = 200) -> list[dict]:
        # 2 秒轮询会频繁进来；短缓存避免每次都全盘 os.walk + stat
        now = time.time()
        cache_ts, cached = self._sessions_cache
        if limit == 200 and cached and now - cache_ts < 2.2:
            return cached
        out = []
        base = self.cfg.path()
        for sdir in sess.session_dirs(self.cfg)[:limit * 2]:
            meta = self._cached_file(sdir / "meta.json", lambda p: json.loads(
                p.read_text(encoding="utf-8"))) or {}
            media = sorted(list(sdir.glob("*.mp4")) + list(sdir.glob("*.m4a")))
            dur_min = float(meta.get("duration_min") or 0)
            srt_end = self._srt_end(sdir)
            out.append({
                "anchor": meta.get("anchor") or self._anchor_of(sdir, base),
                "platform": meta.get("platform") or "",
                "dir": str(sdir), "start": sdir.name,
                "mode": meta.get("mode", "video"),
                "mb": round(sum(f.stat().st_size for f in media) / 1048576, 1) if media else 0,
                "has_srt": (sdir / "逐字稿.srt").exists(),
                "has_md": (sdir / "话术成稿.md").exists(),
                "has_proof": (sdir / "校订记录.md").exists(),
                "modules": self._modules(sdir),
                "srt_end": round(srt_end),
                "short": bool((sdir / "逐字稿.srt").exists() and dur_min >= 1
                              and srt_end < dur_min * 60 * 0.9),
            })
        out.sort(key=lambda x: x["start"], reverse=True)
        out = out[:limit]
        if limit == 200:
            self._sessions_cache = (time.time(), out)
        return out

    @staticmethod
    def _anchor_of(sdir: Path, base: Path) -> str:
        """从路径里认出直播间名，兼容 平台/主播/日期/场次 的层级。"""
        try:
            parts = sdir.relative_to(base).parts
        except ValueError:
            parts = sdir.parts
        names = [p for p in parts[:-1]
                 if not sess.DATE_RE.match(p) and not sess.STAMP_RE.match(p)
                 and p not in ("douyin", "kuaishou", "shipinhao", "xiaohongshu")]
        return names[-1] if names else sdir.parent.name

    @staticmethod
    def _srt_end_uncached(p: Path) -> float:
        tail = p.read_text(encoding="utf-8").strip().split("\n\n")[-1].splitlines()
        line = next((x for x in tail if "-->" in x), "")
        end = line.split("-->")[-1].strip().replace(",", ".")
        h, m, s = end.split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)

    @classmethod
    def _srt_end(cls, sdir: Path) -> float:
        """逐字稿 srt 最后一条的时间戳，用来判断稿子覆盖到第几秒。"""
        v = cls._cached_file(sdir / "逐字稿.srt", cls._srt_end_uncached)
        return float(v or 0.0)

    @staticmethod
    def _modules_uncached(p: Path) -> str:
        st = json.loads(p.read_text(encoding="utf-8")).get("stats", {})
        return f"{st.get('modules_covered', 0)}/{st.get('modules_total', 0)}"

    @classmethod
    def _modules(cls, sdir: Path) -> str:
        """话术成稿的模块覆盖，形如 17/19，列表页直接显示。"""
        return cls._cached_file(sdir / "话术成稿.json", cls._modules_uncached) or ""

    def snapshot(self) -> dict:
        anchors = []
        for a in self.cfg.anchors:
            st = self.state.get(a.rid, {})
            running = a.rid in self._tasks
            anchors.append({
                "rid": a.rid, "name": a.name,
                "mode": (st.get("mode") if running and st.get("mode") else (a.mode or self.cfg.record_mode)),
                "window": a.window,
                "quality": a.quality, "note": a.note,
                "platform": a.platform, "platform_label": platforms.label(a.platform), "disabled": a.disabled,
                "sec_uid": a.sec_uid, "unique_id": a.unique_id, "avatar": a.avatar,
                "running": running,
                "stopping": bool(running and st.get("stopping")),
                "live": st.get("live", False), "title": st.get("title", ""),
                "user_count": st.get("user_count", ""), "asr": st.get("asr", "待机"),
                "chunks": st.get("chunks", 0), "mb": st.get("mb", 0),
                "session_dir": st.get("session_dir", ""), "last_check": st.get("last_check", ""),
                "live_since": st.get("live_since", ""),
                "rec_start": st.get("rec_start", 0),
                "rec_sec": round(time.time() - st["rec_start"]) if running and st.get("rec_start") else 0,
                "resumed": st.get("resumed", False),
            })
        sessions = self.sessions()
        total_mb = sum(s["mb"] for s in sessions)
        return {
            "updated_at": time.time(),
            "anchors": anchors,
            "sessions": sessions,
            "asr_prog": dict(self.asr_prog),
            "settings": {
                "output_dir": self.cfg.output_dir,
                "output_path": str(self.cfg.path()),
                "record_mode": self.cfg.record_mode,
                "chunk_minutes": self.cfg.chunk_minutes,
                "poll_seconds": self.cfg.poll_seconds,
                "transcribe_model": self.cfg.transcribe_model,
                "keep_days": self.cfg.keep_days,
                "transcribe_prompt": self.cfg.transcribe_prompt,
                "asr_hotwords": self.cfg.asr_hotwords,
                "proofread_enabled": self.cfg.proofread_enabled,
                "ark_api_key": self.cfg.ark_api_key,
                "ark_model": self.cfg.ark_model,
                "keep_ts": self.cfg.keep_ts,
                "quality_order": list(self.cfg.quality_order),
                "resume_window": self.cfg.resume_window,
                "rename_rule": self.cfg.rename_rule,
                "max_tasks": self.cfg.max_tasks,
                "max_split": self.cfg.max_split,
                "disk_min_gb": self.cfg.disk_min_gb,
                "sound_enabled": self.cfg.sound_enabled,
                "watch_window": self.cfg.watch_window,
                "min_valid_seconds": self.cfg.min_valid_seconds,
                "folder_layout": self.cfg.folder_layout,
                "post_script": self.cfg.post_script,
                "notify_start_tpl": self.cfg.notify_start_tpl,
                "notify_end_tpl": self.cfg.notify_end_tpl,
                "notify_enabled": self.cfg.notify_enabled,
                "notify_webhook": self.cfg.notify_webhook,
                "notify_type": self.cfg.notify_type,
                "notify_at_all": self.cfg.notify_at_all,
            },
            "stats": {
                "recording": sum(1 for a in anchors if a["running"]),
                "live": sum(1 for a in anchors if a["live"]),
                "sessions": len(sessions),
                "total_mb": round(total_mb, 1),
                "disabled": sum(1 for a in anchors if a["disabled"]),
                "free_gb": self._free_gb(),
                "max_tasks": self.cfg.max_tasks,
            },
            "logs": list(self.logs)[-80:],
            "meta": {"root": str(ROOT), "output": str(self.cfg.path()),
                     "ffmpeg": ffrec.ffmpeg_bin(), "version": APP_VERSION},
        }

    def session_detail(self, sdir: str) -> dict:
        p = Path(sdir).resolve()
        out = self.cfg.path().resolve()
        if out not in p.parents:
            return {"error": "路径越界"}
        files = []
        for f in sorted(p.iterdir()):
            if f.is_file() and f.suffix in (".mp4", ".m4a", ".ts", ".srt", ".txt", ".md", ".json"):
                files.append({"name": f.name, "size": round(f.stat().st_size / 1048576, 2),
                              "path": str(f)})
        def read(name):
            q = p / name
            return q.read_text(encoding="utf-8") if q.exists() else ""
        return {"dir": str(p), "files": files,
                "transcript": read("逐字稿.txt")[:200000],
                "script_md": read("话术成稿.md")[:200000]}

