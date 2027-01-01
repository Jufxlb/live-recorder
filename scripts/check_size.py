"""体积守门：按 size_report 口径检查三条硬门槛，超限 exit 1。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import size_report as sr  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app-dir", default=str(sr.DEFAULT_APP_DIR))
    ap.add_argument("--installer", default="")
    args = ap.parse_args(argv)
    rep = sr.collect(Path(args.app_dir), Path(args.installer) if args.installer else None)
    bad = []
    for k, c in rep["checks"].items():
        label = {"main_mb": "主程序(exe+_internal)", "ffmpeg_mb": "bin/ffmpeg.exe",
                 "installer_mb": "安装包"}.get(k, k)
        state = "PASS" if c["pass"] else f"FAIL 超出 {c['over_mb']} MB"
        print(f"[size] {label}: {c['value']} MB / {c['limit']} MB  {state}")
        if not c["pass"]:
            bad.append(k)
    if bad:
        print(f"[size] 未达标：{', '.join(bad)}")
        return 1
    print("[size] 三条口径全部达标")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
