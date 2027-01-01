#!/usr/bin/env python3
"""桌面软件入口：起本地界面 → 自动开浏览器。

双击 exe / 运行 python app.py 都走这里。
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

DEFAULT_CONFIG = """# 直播间列表（界面里也能改）
defaults:
  poll_seconds: 45
  offline_confirm: 3
  chunk_minutes: 30
  quality_order: [FULL_HD1, HD1, SD1, SD2]
  output_dir: output
  record_mode: audio
  transcribe_model: small
  language: zh
  keep_days: 14
  keep_ts: false        # 合并成功后删掉 ts 分块，避免双份占盘
  resume_window: 30     # 崩溃后 30 分钟内自动续录同一场
  notify:               # 开播/开录/收工推送到群
    enabled: false
    type: feishu
    webhook: ""
    at_all: true
    events: [all]

anchors: []
"""


def bootstrap():
    import os
    from recorder.config import ROOT

    # 打包版：让 playwright 用程序目录里自带的浏览器，不依赖用户本机是否装过
    bundled = ROOT / "ms-playwright"
    if bundled.exists():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(bundled))

    # 国内直连 huggingface 常超时，默认走镜像；xet 传输在此网络下易断，关掉
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    (ROOT / "config").mkdir(exist_ok=True)
    (ROOT / "output").mkdir(exist_ok=True)
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "logs").mkdir(exist_ok=True)
    cfg = ROOT / "config" / "anchors.yaml"
    if not cfg.exists():
        cfg.write_text(DEFAULT_CONFIG, encoding="utf-8")


def _lan_ip() -> str:
    """取本机对外网卡 IP，用于手机访问提示（取不到就回退 127.0.0.1）。"""
    import socket

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(1)
        s.connect(("223.5.5.5", 53))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _install_signal_handlers():
    """被 kill / 关窗口时，先把 ffmpeg 子进程收掉，别留孤儿继续写盘。"""
    import os
    import signal

    def _bye(signum, frame):
        try:
            from recorder import ffrec
            ffrec.kill_all()
        finally:
            os._exit(0)

    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _bye)
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser(description="直播录制器")
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--lan", action="store_true", help="监听 0.0.0.0，手机同网段可访问")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    host = "0.0.0.0" if args.lan else args.host
    _install_signal_handlers()

    bootstrap()
    from gui.server import serve

    srv = serve(port=args.port, host=host)
    url = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{args.port}/"

    if not args.no_browser:
        def open_later():
            time.sleep(1.2)
            try:
                webbrowser.open(url)
            except Exception:
                pass

        threading.Thread(target=open_later, daemon=True).start()

    print(f"界面地址：{url}    （关掉这个窗口即退出程序）")
    if host == "0.0.0.0":
        print(f"手机访问：http://{_lan_ip()}:{args.port}/    （同一局域网）")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[exit] 正在退出…")
        srv.shutdown()


if __name__ == "__main__":
    main()
