"""扫描简易版产物目录，按三条体积口径生成 size_report.json。

口径（与《瘦身开发提示词》一致，不许改）：
1. 主程序：抖音直播录制器简易版.exe + _internal 目录合计 <= 90 MB
2. 外置 bin/ffmpeg.exe <= 25 MB
3. Inno 安装包 抖音直播录制器_简易版_*.exe <= 70 MB
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIMITS = {"main_mb": 90.0, "ffmpeg_mb": 25.0, "installer_mb": 70.0}
DEFAULT_APP_DIR = ROOT / "dist" / "瘦身验证" / "抖音直播录制器简易版"
DEFAULT_INSTALLER = ROOT / "dist" / "瘦身验证" / "安装包" / "抖音直播录制器_简易版_1.1.0.exe"
DEFAULT_REPORT = ROOT / "dist" / "瘦身验证" / "size_report.json"
APP_NAME = "抖音直播录制器简易版"


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def _mb(n: int) -> float:
    return round(n / 1048576, 1)


def _find_installer(app_dir: Path, installer: Path | None) -> Path | None:
    if installer and installer.exists():
        return installer
    cands = []
    for d in (app_dir.parent / "安装包",):
        if d.exists():
            cands += sorted(d.glob("抖音直播录制器_简易版_*.exe"), key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0] if cands else None


def collect(app_dir: Path, installer: Path | None = None) -> dict:
    app_dir = Path(app_dir)
    exe = app_dir / f"{APP_NAME}.exe"
    if not exe.exists():
        exe_cands = sorted(app_dir.glob("*.exe")) if app_dir.exists() else []
        exe = exe_cands[0] if exe_cands else exe
    exe_bytes = exe.stat().st_size if exe.exists() else 0
    internal = app_dir / "_internal"
    main_bytes = exe_bytes + _dir_size(internal)
    ffmpeg = app_dir / "bin" / "ffmpeg.exe"
    ff_bytes = ffmpeg.stat().st_size if ffmpeg.exists() else 0
    inst = _find_installer(app_dir, Path(installer) if installer else None)
    inst_bytes = inst.stat().st_size if inst and inst.exists() else 0

    main_mb, ff_mb, inst_mb = _mb(main_bytes), _mb(ff_bytes), _mb(inst_bytes)
    checks = {
        "main_mb": {"value": main_mb, "limit": LIMITS["main_mb"],
                    "pass": bool(exe_bytes and internal.exists() and main_mb <= LIMITS["main_mb"]),
                    "over_mb": round(max(0.0, main_mb - LIMITS["main_mb"]), 1)},
        "ffmpeg_mb": {"value": ff_mb, "limit": LIMITS["ffmpeg_mb"],
                      "pass": bool(ff_bytes and ff_mb <= LIMITS["ffmpeg_mb"]),
                      "over_mb": round(max(0.0, ff_mb - LIMITS["ffmpeg_mb"]), 1)},
        "installer_mb": {"value": inst_mb, "limit": LIMITS["installer_mb"],
                         "pass": bool(inst_bytes and inst_mb <= LIMITS["installer_mb"]),
                         "over_mb": round(max(0.0, inst_mb - LIMITS["installer_mb"]), 1)},
    }

    entries = []
    total_app = 0
    file_count = 0
    if app_dir.exists():
        for f in app_dir.rglob("*"):
            if f.is_file():
                sz = f.stat().st_size
                total_app += sz
                file_count += 1
                entries.append({"path": str(f.relative_to(app_dir)).replace("\\", "/"),
                                "bytes": sz, "mb": round(sz / 1048576, 3)})
    if inst and inst.exists():
        entries.append({"path": f"安装包/{inst.name}", "bytes": inst_bytes,
                        "mb": round(inst_bytes / 1048576, 3)})
        file_count += 1
    entries.sort(key=lambda x: x["bytes"], reverse=True)
    top20 = [{"path": e["path"], "mb": round(e["mb"], 2)} for e in entries[:20]]

    # 按目录/包归并前 20（便于看构成）
    groups: dict[str, int] = {}
    if app_dir.exists():
        for f in app_dir.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(app_dir)
            parts = rel.parts
            if parts and parts[0] == "_internal" and len(parts) >= 3:
                key = f"_internal/{parts[1]}"
            elif parts and parts[0] == "_internal":
                key = "_internal/(root)"
            else:
                key = parts[0] if parts else str(rel)
            groups[key] = groups.get(key, 0) + f.stat().st_size
    if inst and inst.exists():
        groups["安装包"] = groups.get("安装包", 0) + inst_bytes
    by_package = [{"name": k, "mb": round(v / 1048576, 1)}
                  for k, v in sorted(groups.items(), key=lambda kv: kv[1], reverse=True)[:20]]

    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "app_dir": str(app_dir),
        "installer": str(inst) if inst else "",
        "limits_mb": LIMITS,
        "checks": checks,
        "all_pass": all(c["pass"] for c in checks.values()),
        "total_app_mb": _mb(total_app),
        "overall_mb": _mb(total_app + inst_bytes),
        "file_count": file_count,
        "top20_files": top20,
        "top20_packages": by_package,
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--app-dir", default=str(DEFAULT_APP_DIR))
    ap.add_argument("--installer", default="")
    ap.add_argument("--out", default=str(DEFAULT_REPORT))
    args = ap.parse_args(argv)
    rep = collect(Path(args.app_dir), Path(args.installer) if args.installer else None)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    for k, c in rep["checks"].items():
        print(f"{k}: {c['value']} MB / limit {c['limit']} MB -> {'PASS' if c['pass'] else 'FAIL'}")
    print(f"report: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
