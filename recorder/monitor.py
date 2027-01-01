"""CLI 批处理：盯配置里所有主播 → 录 → 收工自动转写 + 拆轮。"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

from . import ffrec, session, split, transcribe
from .platforms import MultiBrowser
from .config import Anchor, Settings

if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent.parent


class Monitor:
    def __init__(self, cfg: Settings, log=print, max_minutes: float = 0):
        self.cfg = cfg
        self.log = log
        self.max_minutes = max_minutes
        self.br = MultiBrowser(str(cfg.workspace_path(cfg.profile_dir)), log)
        self.state: dict = {"started_at": time.time(), "updated_at": time.time(),
                            "anchors": {}, "done": []}
        self.state_path = ROOT / "data" / "state.json"
        self._asr_lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._post_tasks: list[asyncio.Task] = []

    def flush(self):
        self.state["updated_at"] = time.time()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    async def run(self):
        await self.br.start()
        self.log(f"[init] 浏览器就绪，监控 {len(self.cfg.anchors)} 个直播间")
        try:
            await asyncio.gather(*[self._watch(a) for a in self.cfg.anchors])
        except asyncio.CancelledError:
            pass
        finally:
            if self._post_tasks:
                self.log(f"[post] 等待 {len(self._post_tasks)} 个转写任务收尾…")
                await asyncio.gather(*self._post_tasks, return_exceptions=True)
            await self.br.close()
            self.flush()

    async def _watch(self, anchor: Anchor):
        mode = anchor.mode or self.cfg.record_mode
        recorded: dict = {}

        def on_state(s: dict):
            self.state["anchors"][anchor.rid] = s
            if s.get("session_dir"):
                recorded.update(s)
            self.flush()

        await session.watch(self.br, self.cfg, anchor, mode, self._stop, on_state,
                            self.log, self.max_minutes)

        sdir = recorded.get("session_dir")
        if sdir and recorded.get("chunks"):
            ext = "m4a" if mode == "audio" else "mp4"
            found = sorted(Path(sdir).glob(f"*.{ext}"))
            media = found[0] if found else None
            meta = {}
            if (Path(sdir) / "meta.json").exists():
                meta = json.loads((Path(sdir) / "meta.json").read_text(encoding="utf-8"))
            if media:
                self._post_tasks.append(
                    asyncio.create_task(self._post(media, Path(sdir), meta))
                )

    async def _post(self, media: Path, sdir: Path, meta: dict):
        async with self._asr_lock:
            entry = self.state["anchors"].get(meta.get("rid", ""), {})
            try:
                entry["asr"] = "转写中"
                self.flush()
                rows = await asyncio.to_thread(transcribe.transcribe, media, sdir,
                                               self.cfg, log=self.log)
                st = split.run(
                    rows, sdir,
                    f"{meta.get('anchor', media.stem)} · {meta.get('start', '')}",
                    {"直播间": meta.get("anchor", ""), "开播": meta.get("start", ""),
                     "时长": f"{ffrec.probe_duration(media)/60:.0f}分钟"},
                    media=media,
                )["stats"]
                entry["asr"] = f"完成（{st['rounds']} 轮）"
                self.state["done"].append({
                    "anchor": meta.get("anchor", ""), "dir": str(sdir),
                    "rounds": st["rounds"],
                    "full_rate": round(st["full_structure_rounds"] / max(st["rounds"], 1) * 100, 1),
                    "finished": time.strftime("%Y-%m-%d %H:%M"),
                })
                self.log(f"[done] {sdir} 转写与拆轮完成")
            except Exception as ex:
                entry["asr"] = f"失败：{ex}"
                self.log(f"[error] 后处理失败: {ex!r}")
            finally:
                self.flush()


async def check_once(cfg: Settings) -> list[dict]:
    br = MultiBrowser(str(cfg.workspace_path(cfg.profile_dir)), print)
    await br.start()
    out = []
    try:
        for a in cfg.anchors:
            room = await br.fetch_room(a)
            out.append({"name": a.name, "rid": a.rid, "live": room.live,
                        "status": room.status, "title": room.title,
                        "user_count": room.user_count,
                        "qualities": sorted((room.flv or {}).keys())})
    finally:
        await br.close()
    return out
