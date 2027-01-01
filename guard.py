#!/usr/bin/env python3
"""守护进程：主程序退出 / 崩溃后自动拉起，退避重启。

用法：
    python guard.py -- app.py --no-browser          # 守护桌面界面
    python guard.py -- run.py monitor               # 守护 CLI 监控

后台运行时日志写在 logs/watchdog.log，主程序自身的日志照旧。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG = ROOT / "logs" / "watchdog.log"


def log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def build_cmd(rest: list[str]) -> list[str]:
    if not rest:
        return [sys.executable, str(ROOT / "app.py"), "--no-browser"]
    if rest[0].endswith(".py"):
        return [sys.executable, str(ROOT / rest[0])] + rest[1:]
    return rest


def main() -> int:
    ap = argparse.ArgumentParser(description="录制器守护进程")
    ap.add_argument("--delay", type=int, default=5, help="首次重启等待秒数")
    ap.add_argument("--max-delay", type=int, default=60, help="最长重启等待秒数")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    cmd = build_cmd([c for c in args.cmd if c != "--"])

    delay = max(1, args.delay)
    child: subprocess.Popen | None = None
    (ROOT / "data").mkdir(exist_ok=True)
    try:
        (ROOT / "data" / "guard.pid").write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass

    log(f"守护启动，子进程：{' '.join(cmd)}")
    try:
        while True:
            t0 = time.time()
            child = subprocess.Popen(cmd, cwd=str(ROOT))
            rc = child.wait()
            alive = time.time() - t0
            log(f"子进程退出 rc={rc}，存活 {alive:.0f}s")
            if alive > 600:          # 稳定跑过十分钟，重置退避
                delay = max(1, args.delay)
            log(f"{delay}s 后重启")
            time.sleep(delay)
            delay = min(max(1, args.max_delay), delay * 2)
    except KeyboardInterrupt:
        log("收到退出信号，守护进程结束")
        if child and child.poll() is None:
            try:
                child.terminate()
            except Exception:
                pass
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
