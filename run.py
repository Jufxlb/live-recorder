#!/usr/bin/env python3
"""抖音直播录制 + 转写 + 话术拆轮。命令行入口。

常用：
  python3 run.py doctor                    自检环境
  python3 run.py check                     看一眼配置里谁在播
  python3 run.py record 885286526639 --minutes 3
  python3 run.py monitor                   常驻盯盘（建议 nohup / systemd）
  python3 run.py process output/xxx/20260101_120000
  python3 run.py panel --port 8899
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from recorder import config, ffrec, monitor, split, transcribe  # noqa: E402
from recorder.browser import find_chromium, UA  # noqa: E402

ROOT = Path(__file__).resolve().parent


def _cfg(path: str | None) -> config.Settings:
    return config.load(path)


def cmd_doctor(args):
    ok = True
    print("== 环境自检 ==")
    ff = ffrec.ffmpeg_bin() if Path(ffrec.ffmpeg_bin()).exists() else shutil.which("ffmpeg")
    print(f"ffmpeg   : {ff or '缺失'} {'✓' if ff else '✗'}")
    ok &= bool(ff)
    chrome = find_chromium()
    print(f"chromium : {chrome or '缺失'} {'✓' if chrome else '✗'}")
    ok &= bool(chrome)
    try:
        import playwright  # noqa

        print("playwright: ✓")
    except Exception:
        print("playwright: ✗")
        ok = False
    try:
        import faster_whisper

        print("faster-whisper: ✓")
    except Exception:
        print("faster-whisper: ✗（视频仍可录，转写不可用）")
    cfg = _cfg(args.config)
    print(f"配置     : {len(cfg.anchors)} 个直播间，输出到 {cfg.path()}")
    try:
        rows = asyncio.run(monitor.check_once(cfg))
        print("\n== 直播间连通性 ==")
        for r in rows:
            print(f"{r['name']:<12} {'直播中' if r['live'] else '未在播'}  status={r['status']} "
                  f"在线={r['user_count'] or '-'} 清晰度档位={r['qualities'] or '-'} {r['title'][:20]}")
    except Exception as e:
        print(f"\n[!] 连不上直播间: {e!r}")
        ok = False
    print("\n结果:", "可以开工" if ok else "有缺项，先按提示补")
    return 0 if ok else 1


def cmd_check(args):
    rows = asyncio.run(monitor.check_once(_cfg(args.config)))
    print(json.dumps(rows, ensure_ascii=False, indent=2))


def cmd_record(args):
    cfg = _cfg(args.config)
    rid = args.target.rstrip("/").split("/")[-1].split("?")[0]
    name = args.name or f"临时_{rid}"
    cfg.anchors = [config.Anchor(name=name, rid=rid, mode="audio" if args.audio else "")]
    if args.audio:
        cfg.record_mode = "audio"
    cfg.poll_seconds = args.poll
    m = monitor.Monitor(cfg)
    m.max_minutes = args.minutes
    try:
        asyncio.run(m.run())
    except KeyboardInterrupt:
        print("\n[stop] 手动中断，已合并现有分块")
    return 0


def cmd_monitor(args):
    cfg = _cfg(args.config)
    if getattr(args, "audio", False):
        cfg.record_mode = "audio"
    if args.poll:
        cfg.poll_seconds = args.poll
    m = monitor.Monitor(cfg)
    try:
        asyncio.run(m.run())
    except KeyboardInterrupt:
        print("\n[stop] 收到中断，退出")
    return 0


def cmd_process(args):
    cfg = _cfg(args.config)
    target = Path(args.target)
    if target.is_dir():
        sdir = target
        mp4s = sorted(list(sdir.glob("*.mp4")) + list(sdir.glob("*.m4a")))
        if not mp4s:
            print("目录里没有 mp4")
            return 1
        media = mp4s[0]
        meta = {}
        if (sdir / "meta.json").exists():
            meta = json.loads((sdir / "meta.json").read_text(encoding="utf-8"))
    else:
        media = target
        sdir = media.parent
        meta = {}
    title = f"{meta.get('anchor', media.stem)} · {meta.get('start', '')}".strip(" ·")
    rows = transcribe.transcribe(media, sdir, cfg)
    data = split.run(rows, sdir, title, {
        "直播间": meta.get("anchor", ""), "开播": meta.get("start", ""),
        "时长": f"{ffrec.probe_duration(media)/60:.0f}分钟",
    })
    st = data["stats"]
    print(f"完成：{sdir/'逐字稿.txt'}、{sdir/'话术拆轮.md'}、{sdir/'raw_话术库.json'}")
    print(f"共 {st['rounds']} 轮（{st['rounds_per_hour']}/小时），"
          f"讲品 {st['stage_share_pct']['讲品']}% · 逼单 {st['stage_share_pct']['逼单']}% · "
          f"答疑 {st['stage_share_pct']['答疑']}%")
    for c in st["checks"]:
        print(f"  ! {c}")
    return 0


def cmd_panel(args):
    from recorder import panel

    panel.serve(port=args.port, host=args.host)


def main():
    ap = argparse.ArgumentParser(description="抖音直播录制 + 逐字稿 + 话术拆轮")
    ap.add_argument("-c", "--config", help="配置文件，默认 config/anchors.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="自检 ffmpeg/浏览器/模型/连通性")

    sub.add_parser("check", help="一次性查在播状态")

    p = sub.add_parser("record", help="临时录一个直播间")
    p.add_argument("target", help="web_rid 或直播间链接")
    p.add_argument("--name", help="备注名")
    p.add_argument("--minutes", type=float, default=0, help="最多录多久，0 表示录到它下播")
    p.add_argument("--poll", type=int, default=30, help="轮询秒数")
    p.add_argument("--audio", action="store_true", help="只录音频（扒话术够用，体积小）")

    p2 = sub.add_parser("monitor", help="常驻监控配置里的所有直播间")
    p2.add_argument("--poll", type=int)
    p2.add_argument("--audio", action="store_true", help="全场只录音频")

    p3 = sub.add_parser("process", help="对已录文件补跑转写与拆轮")
    p3.add_argument("target", help="场次目录或 mp4 路径")

    p4 = sub.add_parser("panel", help="起监控面板")
    p4.add_argument("--port", type=int, default=8899)
    p4.add_argument("--host", default="0.0.0.0")

    args = ap.parse_args()
    fn = {
        "doctor": cmd_doctor, "check": cmd_check, "record": cmd_record,
        "monitor": cmd_monitor, "process": cmd_process, "panel": cmd_panel,
    }[args.cmd]
    sys.exit(fn(args) or 0)


if __name__ == "__main__":
    main()
