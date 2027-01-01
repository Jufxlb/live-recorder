"""录制内核：单个主播的盯盘 + 分块录制 + 收工合并。

CLI（monitor.py）和图形界面（gui/manager.py）共用这一份逻辑，
避免两套代码各改各的、行为不一致。

相对第一版的三处加固：
1. 崩溃/重启后 30 分钟内自动续录同一场（不再另起一个空场次）；
2. 录制始终先落 ts，收工合并成 mp4/m4a，合并成功后默认删 ts；
3. 开播 / 开录 / 收工三个节点可按配置推到飞书群。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Awaitable, Callable

from . import ffrec, naming, notify, platforms
from .browser import DyBrowser, RoomInfo
from .config import Anchor, Settings
from .ffrec import NOWIN

StateCB = Callable[[dict], None]

STAMP_RE = re.compile(r"^\d{8}_\d{6}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def live_url(anchor: Anchor) -> str:
    """开播/收工通知里带的主页链接，按平台拼。"""
    p = (anchor.platform or "douyin").lower()
    rid = anchor.rid or ""
    if p == "douyin":
        return f"https://live.douyin.com/{rid}"
    if p == "kuaishou":
        return f"https://live.kuaishou.com/u/{rid}"
    if p == "xiaohongshu":
        if rid.isdigit() and len(rid) >= 10:
            return f"https://www.xiaohongshu.com/livestream/{rid}"
        return f"https://www.xiaohongshu.com/user/profile/{rid}"
    if p == "shipinhao":
        return "https://channels.weixin.qq.com/"
    return ""


def _idle(anchor: Anchor, mode: str) -> dict:
    return {
        "name": anchor.name, "rid": anchor.rid, "mode": mode,
        "platform": anchor.platform or "douyin",
        "live": False, "status": 0, "title": "", "user_count": "",
        "session_dir": "", "chunks": 0, "mb": 0.0,
        "rec_start": 0,
        "live_since": "", "last_check": "", "asr": "待机", "note": anchor.note,
        "resumed": False,
    }


async def _sleep(sec: float, stop: asyncio.Event):
    try:
        await asyncio.wait_for(stop.wait(), timeout=sec)
    except asyncio.TimeoutError:
        pass


def session_dirs(cfg: Settings) -> list[Path]:
    """列出所有场次目录，兼容 author / author/日期 / 平台/author/日期 三种层级。"""
    base = cfg.path()
    if not base.exists():
        return []
    out: list[Path] = []
    for root, dirs, files in os.walk(base):
        p = Path(root)
        try:
            depth = len(p.relative_to(base).parts)
        except ValueError:
            continue
        if depth > 4:
            dirs[:] = []
            continue
        if not STAMP_RE.match(p.name):
            continue
        if ("meta.json" in files or any(f.startswith("chunk_") for f in files)
                or any(f.endswith((".mp4", ".m4a")) for f in files)
                or any(f.startswith("逐字稿") for f in files)):
            out.append(p)
    out.sort(key=lambda d: d.name, reverse=True)
    return out


def session_dir_for(cfg: Settings, anchor: Anchor, stamp: str) -> Path:
    """按 folder_layout 决定场次落哪：author / author+日期 / 平台+author+日期。"""
    layout = (cfg.folder_layout or "author").lower()
    base = cfg.path()
    if layout == "platform_author_date":
        base = base / (anchor.platform or "douyin") / anchor.safe_name
    else:
        base = base / anchor.safe_name
    if layout in ("author_date", "platform_author_date"):
        base = base / f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
    return base / stamp


def _run_post_script(cfg: Settings, sdir: Path, final: Path | None, anchor: Anchor,
                     dur: float, mb: float, log=print) -> None:
    """收工钩子：跑用户配的命令（{dir}/{file}/{anchor}/{minutes}/{mb} 占位）。

    超时 120 秒、单独进程、失败只记日志——钩子再怎么写坏，也不能影响已经收好的场次。
    """
    tpl = (cfg.post_script or "").strip()
    if not tpl:
        return
    sub = {"dir": str(sdir), "file": str(final or ""), "anchor": anchor.name,
           "minutes": f"{dur / 60:.1f}", "mb": f"{mb:.1f}"}
    cmd = tpl
    for k, v in sub.items():
        cmd = cmd.replace("{" + k + "}", v)
    env = dict(os.environ)
    env.update({
        "SESSION_DIR": str(sdir),
        "SESSION_FILE": str(final or ""),
        "SESSION_ANCHOR": anchor.name,
        "SESSION_MINUTES": sub["minutes"],
        "SESSION_MB": sub["mb"],
    })
    log(f"[post] 执行收工脚本: {cmd[:160]}")
    try:
        r = subprocess.run(cmd, shell=True, cwd=str(sdir), env=env, capture_output=True,
                           timeout=120, creationflags=NOWIN)
    except Exception as ex:
        log(f"[post] 执行失败: {ex!r}")
        return
    tail = _dec(r.stdout).strip().splitlines()
    if tail:
        log(f"[post] {tail[-1][:160]}")
    err = _dec(r.stderr).strip().splitlines()
    if r.returncode != 0 and err:
        log(f"[post] 退出码 {r.returncode}: {err[-1][:160]}")


def _dec(b: bytes) -> str:
    """子进程输出可能是 UTF-8，也可能是 cmd 的 GBK，两种都试着解。"""
    for enc in ("utf-8", "gbk"):
        try:
            return (b or b"").decode(enc)
        except Exception:
            continue
    return (b or b"").decode("utf-8", "ignore")


def find_resume(cfg: Settings, anchor: Anchor) -> tuple[Path, str, list[Path]] | None:
    """找一场"没写 meta、分块还新鲜"的未完成场次，用于崩溃后续录。"""
    if cfg.resume_window <= 0:
        return None
    for d in session_dirs(cfg):
        if anchor.safe_name not in d.parts:
            continue
        if (d / "meta.json").exists():          # 已收工
            continue
        chunks = sorted(d.glob("chunk_*.ts"))
        if not chunks:
            continue
        newest = max(c.stat().st_mtime for c in chunks)
        if time.time() - newest > cfg.resume_window * 60:
            continue
        return d, d.name, chunks
    return None


def _in_window(window: str, now: datetime | None = None) -> bool:
    """判断当前是否在盯盘时段内；支持跨零点（如 08:00-02:00），空值=全天。"""
    s = (window or "").strip()
    if not s:
        return True
    try:
        a, b = s.replace("：", ":").split("-")
        sh, sm = [int(x) for x in a.strip().split(":")]
        eh, em = [int(x) for x in b.strip().split(":")]
    except Exception:
        return True
    cur = now or datetime.now()
    mins, start, end = cur.hour * 60 + cur.minute, sh * 60 + sm, eh * 60 + em
    if start == end:
        return True
    if start < end:
        return start <= mins < end
    return mins >= start or mins < end


async def _watch_notify(
    br: DyBrowser,
    cfg: Settings,
    anchor: Anchor,
    stop: asyncio.Event,
    on_state: StateCB,
    e: dict,
    log,
) -> None:
    """仅提醒模式：只盯"在不在播"，开播推一条就够，不取流不占磁盘。"""
    offline = 0
    while not stop.is_set():
        await _sleep(cfg.poll_seconds, stop)
        if stop.is_set():
            break
        room = await br.fetch_room(anchor)
        e.update(status=room.status, title=room.title, user_count=room.user_count,
                 last_check=datetime.now().strftime("%H:%M:%S"))
        if room.live:
            offline = 0
            e["asr"] = "直播中（仅提醒）"
        else:
            offline += 1
            e["asr"] = f"疑似下播 {offline}/{cfg.offline_confirm}"
            if offline >= cfg.offline_confirm:
                e["asr"] = "已下播"
                on_state(dict(e))
                notify.sound(cfg, "end")
                end_text = notify.render(cfg, "end", f"{anchor.name} 已下播（仅提醒，未录制）："
                                        f"{live_url(anchor)}", {
                                            "room": anchor.name, "title": e.get("title") or "",
                                            "time": datetime.now().strftime("%H:%M"),
                                            "minutes": "0", "mb": "0", "stop": "下播",
                                            "url": live_url(anchor),
                                        })
                notify.fire(cfg, "end", end_text, log)
                return
        on_state(dict(e))


async def watch(
    br: DyBrowser,
    cfg: Settings,
    anchor: Anchor,
    mode: str,
    stop: asyncio.Event,
    on_state: StateCB,
    log=print,
    max_minutes: float = 0,
) -> None:
    """一直盯这个间，直到 stop 被置位或录满 max_minutes。"""
    e = _idle(anchor, mode)
    on_state(dict(e))
    window = (anchor.window or cfg.watch_window or "").strip()
    log(f"[watch] 开始盯 {anchor.name}({anchor.rid}) mode={mode}"
        + (f" window={window}" if window else ""))
    t_start = time.time()

    while not stop.is_set():
        # 盯盘时段之外只睡不查：省接口请求，也免得半夜白发提醒
        if not _in_window(window):
            e["asr"] = "时段外"
            e["last_check"] = datetime.now().strftime("%H:%M:%S")
            on_state(dict(e))
            await _sleep(cfg.poll_seconds, stop)
            continue
        room: RoomInfo = await br.fetch_room(anchor)
        e.update(
            live=room.live, status=room.status, title=room.title,
            user_count=room.user_count, last_check=datetime.now().strftime("%H:%M:%S"),
        )
        if not room.live:
            e["asr"] = "待机"
            on_state(dict(e))
            await _sleep(cfg.poll_seconds, stop)
            continue

        if not e["live_since"]:
            e["live_since"] = datetime.now().strftime("%H:%M:%S")
            log(f"[live] {anchor.name} 开播：{room.title} 在线{room.user_count}")
            notify.sound(cfg, "live")
            live_text = notify.render(
                cfg, "live",
                f"{anchor.name} 开播了：{room.title or '（无标题）'}｜在线 {room.user_count or '-'}｜"
                f"{live_url(anchor)}",
                {"room": anchor.name, "title": room.title or "（无标题）",
                 "count": room.user_count or "-", "time": datetime.now().strftime("%H:%M"),
                 "url": live_url(anchor)},
            )
            notify.fire(cfg, "live", live_text, log)
        deadline = t_start + max_minutes * 60 if max_minutes else 0
        if mode == "notify":
            e["asr"] = "直播中（仅提醒）"
            on_state(dict(e))
            await _watch_notify(br, cfg, anchor, stop, on_state, e, log)
        else:
            await _record_session(br, cfg, anchor, mode, stop, on_state, e, log, t_start, deadline, max_minutes)
        e["live_since"] = ""
        e["resumed"] = False
        e["asr"] = "待机"
        on_state(dict(e))
        if max_minutes and (time.time() - t_start) / 60 >= max_minutes:
            break
        if stop.is_set():
            break
        await _sleep(cfg.poll_seconds, stop)


async def _record_session(
    br: DyBrowser,
    cfg: Settings,
    anchor: Anchor,
    mode: str,
    stop: asyncio.Event,
    on_state: StateCB,
    e: dict,
    log,
    t_start: float,
    deadline: float = 0,
    max_minutes: float = 0,
) -> Path | None:
    resume = await asyncio.to_thread(find_resume, cfg, anchor)
    if resume:
        sdir, stamp, chunks = resume
        e.update(resumed=True)
        log(f"[resume] {anchor.name} 续录上一场：{sdir}（已有 {len(chunks)} 块）")
        # 上一进程若是被强杀，ffmpeg 可能还在往旧分块里写，先收掉再续
        await asyncio.to_thread(ffrec.kill_orphans, sdir, log)
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        sdir = session_dir_for(cfg, anchor, stamp)
        chunks = []

    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "owner.pid").write_text(str(os.getpid()), encoding="utf-8")
    ext = "m4a" if mode == "audio" else "mp4"
    mb0 = sum(c.stat().st_size for c in chunks if c.exists()) / 1048576
    # 本场开始时间：续录时以原场次目录名（即上一进程的开录时刻）为准，
    # 界面上的"已录多久"才不会因为重启被清零
    try:
        rec_start = datetime.strptime(sdir.name, "%Y%m%d_%H%M%S").timestamp()
    except Exception:
        rec_start = time.time()
    e.update(session_dir=str(sdir), chunks=len(chunks), mb=round(mb0, 1), asr="录制中",
             rec_start=rec_start)
    on_state(dict(e))
    log(f"[mode] {anchor.name} 本场录制模式：{mode} -> {sdir}")
    notify.fire(
        cfg, "rec",
        f"{anchor.name} 开始录制（{'仅录音' if mode == 'audio' else '录画面'}"
        f"{'，续录' if resume else ''}）：{anchor.rid}",
        log,
    )

    offline = 0
    stop_reason = ""
    while not stop.is_set():
        if deadline and time.time() >= deadline:
            mins = max_minutes or max(0.0, (deadline - t_start) / 60)
            stop_reason = f"已录满 {mins:g} 分钟"
            log("[stop] 已到设定时长，收工")
            break
        if cfg.max_split and len(chunks) >= cfg.max_split:
            stop_reason = f"已录满 {cfg.max_split} 段"
            log(f"[stop] {anchor.name} {stop_reason}，收工")
            break
        if cfg.disk_min_gb:
            try:
                free_gb = shutil.disk_usage(sdir).free / (1024 ** 3)
            except Exception:
                free_gb = 999.0
            if free_gb < cfg.disk_min_gb:
                stop_reason = f"磁盘只剩 {free_gb:.1f} GB"
                log(f"[stop] {anchor.name} 磁盘只剩 {free_gb:.1f} GB，低于 {cfg.disk_min_gb:g} GB 下限，停止录制")
                break
        room = await br.fetch_room(anchor)
        if not room.live:
            offline += 1
            log(f"[poll] {anchor.name} 未在播（{offline}/{cfg.offline_confirm}）")
            if offline >= cfg.offline_confirm:
                break
            await _sleep(cfg.poll_seconds, stop)
            continue
        offline = 0

        url = room.best_url([anchor.quality] if anchor.quality else cfg.quality_order)
        if not url:
            log(f"[warn] {anchor.name} 在播但拿不到流地址，10s 后重试")
            await _sleep(10, stop)
            continue
        # 只给管理器的实时盯播用；Manager.on_state 会把它摘掉，不进页面快照
        e["_stream"] = url
        on_state(dict(e))

        out = sdir / f"chunk_{len(chunks):03d}.ts"
        limit = cfg.chunk_minutes * 60
        if deadline:
            limit = max(15, min(limit, int(deadline - time.time())))
        base_mb = sum(c.stat().st_size for c in chunks if c.exists()) / 1048576
        job = asyncio.create_task(
            asyncio.to_thread(ffrec.record_chunk, url, out, limit, log, mode,
                              platforms.ffmpeg_headers(anchor.platform))
        )
        # 录制期间每 5 秒报一次进度，界面上能看到体积在涨；
        # 用户点停止时立刻唤醒（不等 5 秒轮询），只收掉本任务的分块 ffmpeg，不影响其它直播间
        chunk_stop_sent = False
        stop_wait = asyncio.create_task(stop.wait())
        try:
            while True:
                waiters = {job} if chunk_stop_sent else {job, stop_wait}
                done, _ = await asyncio.wait(waiters, timeout=5, return_when=asyncio.FIRST_COMPLETED)
                if out.exists():
                    e.update(chunks=len(chunks) + 1,
                             mb=round(base_mb + out.stat().st_size / 1048576, 1))
                    on_state(dict(e))
                if stop_wait in done and not chunk_stop_sent:
                    chunk_stop_sent = True
                    await asyncio.to_thread(ffrec.stop_chunk, out)
                if job in done:
                    break
        finally:
            if not stop_wait.done():
                stop_wait.cancel()
            try:
                await stop_wait
            except BaseException:
                pass
        try:
            await job
        except Exception as ex:
            log(f"[warn] 录制任务异常: {ex!r}")

        if out.exists() and out.stat().st_size > 100_000:
            chunks.append(out)
            e.update(
                chunks=len(chunks),
                mb=round(sum(c.stat().st_size for c in chunks) / 1048576, 1),
            )
            on_state(dict(e))
            # 正常换块才提前合一次"预览片"；手动停止/到时长/到段数时直接走下面最终合并，避免合两遍
            will_finish = (stop.is_set()
                           or bool(deadline and time.time() >= deadline)
                           or bool(cfg.max_split and len(chunks) >= cfg.max_split))
            if not will_finish:
                await asyncio.to_thread(
                    ffrec.merge_chunks, chunks, sdir / f"{stamp}.{ext}", log
                )
        else:
            out.unlink(missing_ok=True)

    if stop.is_set() and not stop_reason:
        stop_reason = "手动停止"

    if not chunks:
        log(f"[warn] {anchor.name} 本场没有录到内容")
        e["asr"] = "本场无内容"
        on_state(dict(e))
        return None

    final = await asyncio.to_thread(
        ffrec.merge_chunks, chunks, sdir / f"{stamp}.{ext}", log
    )
    # 命名模板：成品名按 $nickname/$date/$time/$title 渲染，改成好认的名字；
    # 场次目录本身不动（续录、meta、逐字稿都按目录名找）
    if final and cfg.rename_rule:
        try:
            target_name = naming.render(
                cfg.rename_rule, anchor.name, e.get("title", ""),
                datetime.fromtimestamp(rec_start), f".{ext}", final.name,
            )
            if target_name and target_name != final.name:
                target = sdir / target_name
                os.replace(final, target)
                log(f"[rename] 成品改名：{target.name}")
                final = target
        except Exception as ex:
            log(f"[warn] 命名模板渲染失败，沿用时间戳名: {ex!r}")
    dur = await asyncio.to_thread(ffrec.probe_duration, final) if final else 0
    too_short = bool(cfg.min_valid_seconds and 0 < dur < cfg.min_valid_seconds)
    if too_short:
        log(f"[warn] {anchor.name} 本场只录到 {dur:.0f} 秒，低于 {cfg.min_valid_seconds}s，疑似误录")
    kept_ts = True
    if final and dur > 0 and not cfg.keep_ts:
        await asyncio.to_thread(ffrec.cleanup_chunks, chunks, log)
        kept_ts = False

    meta = {
        "anchor": anchor.name, "rid": anchor.rid, "platform": anchor.platform or "douyin", "start": stamp,
        "chunks": len(chunks), "mb": e["mb"], "title": e["title"], "mode": mode,
        "duration_min": round(dur / 60, 1), "finished": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "kept_ts": kept_ts, "resumed": bool(e.get("resumed")),
        "file": final.name if final else "", "stop": stop_reason,
        "too_short": too_short,
    }
    (sdir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    notify.sound(cfg, "end")
    if too_short:
        end_text = (f"{anchor.name} 本场只录到 {dur:.0f} 秒（不足 {cfg.min_valid_seconds} 秒），"
                    f"疑似误录，已保留场次待确认")
    else:
        end_text = f"{anchor.name} 录制结束：{dur/60:.0f} 分钟 / {e['mb']} MB，开始转写与拆轮"
    end_text = notify.render(cfg, "end", end_text, {
        "room": anchor.name, "title": e.get("title") or "（无标题）",
        "time": datetime.now().strftime("%H:%M"), "minutes": f"{dur/60:.0f}",
        "mb": e["mb"], "stop": stop_reason or "直播结束",
        "url": live_url(anchor),
    })
    notify.fire(cfg, "end", end_text, log)
    if cfg.post_script:
        await asyncio.to_thread(_run_post_script, cfg, sdir, final, anchor, dur, float(e["mb"]), log)
    return final
