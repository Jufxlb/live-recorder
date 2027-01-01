#!/usr/bin/env python3
"""长稳监控：定时给正在运行的直播录制器做体检，看响应、内存、CPU、磁盘有没有偷偷变坏。

用法（先让软件跑起来，最好正在录制或盯播）：
    .venv\\Scripts\\python.exe soak_test.py --minutes 120 --interval 30
    或双击 稳定性测试.bat，可带分钟数：稳定性测试.bat 480（跑 8 小时）
    --minutes 0 表示一直跑到 Ctrl+C；Ctrl+C 结束也会照常出总结。
报告写在 dev/soak/ 下：soak_<时间>.csv（每次采样明细）、soak_<时间>.txt（总结 + 判定）。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

FIELDS = [
    "ts", "elapsed_s", "state_ms",
    "state_kb", "ok", "err",
    "mem_mb", "cpu_pct", "procs_n", "ffmpeg_n", "browser_n", "node_n",
    "recording", "live", "anchors_n", "sessions", "out_mb", "logs_mb", "disk_free_gb",
]
HEADERS = [
    "时间", "已运行(秒)", "state耗时(ms)",
    "state大小(KB)", "成功", "错误",
    "内存(MB)", "CPU(%)", "进程数", "ffmpeg数", "浏览器数", "node数",
    "在录", "在播", "直播间数", "场次", "场次占用(MB)", "日志(MB)", "磁盘剩余(GB)",
]
NAME_GROUPS = {
    "ffmpeg": ("ffmpeg",),
    "browser": ("msedgewebview2", "chrome", "chromium", "msedge.exe"),
    "node": ("node",),
}


def _find_ps() -> str:
    return shutil.which("pwsh") or shutil.which("powershell") or "powershell"


def _procs_snapshot(port: int) -> tuple[int, list[dict]]:
    """一次 PowerShell 调用拿到：监听端口的进程号 + 全机进程表（pid/ppid/名称/内存/CPU 时间）。"""
    ps = (
        "$ErrorActionPreference='SilentlyContinue';"
        f"$c=Get-NetTCPConnection -LocalPort {int(port)} -State Listen | Select-Object -First 1;"
        "$listen=0; if($c){$listen=[int]$c.OwningProcess};"
        "$p=Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,WorkingSetSize,KernelModeTime,UserModeTime;"
        "@{listen=$listen;procs=@($p)} | ConvertTo-Json -Depth 3 -Compress"
    )
    try:
        r = subprocess.run(
            [_find_ps(), "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = r.stdout
        try:
            out = raw.decode("utf-8").strip()      # pwsh 7 默认 UTF-8
        except UnicodeDecodeError:
            enc = "mbcs" if os.name == "nt" else "gbk"   # Windows PowerShell 5.1 走系统代码页
            out = raw.decode(enc, "replace").strip()
        data = json.loads(out) if out else {}
    except Exception:
        return 0, []
    procs = data.get("procs") or []
    if isinstance(procs, dict):
        procs = [procs]
    return int(data.get("listen") or 0), procs


def _tree(procs: list[dict], root_pid: int) -> list[dict]:
    """根进程 + 它的所有子孙进程。"""
    if not root_pid:
        return []
    by_parent: dict[int, list[dict]] = {}
    for p in procs:
        by_parent.setdefault(int(p.get("ParentProcessId") or 0), []).append(p)
    out, stack, seen = [], [root_pid], set()
    for p in procs:
        if int(p.get("ProcessId") or 0) == root_pid:
            out.append(p)
            break
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        for c in by_parent.get(pid, []):
            out.append(c)
            stack.append(int(c.get("ProcessId") or 0))
    return out


def _cpu_sec(p: dict) -> float:
    try:
        return (float(p.get("KernelModeTime") or 0) + float(p.get("UserModeTime") or 0)) / 1e7
    except Exception:
        return 0.0


def _dir_mb(path: Path) -> float:
    try:
        if not path.exists():
            return 0.0
        total = 0
        for dirpath, _dirnames, filenames in os.walk(path):
            for fn in filenames:
                try:
                    total += os.path.getsize(os.path.join(dirpath, fn))
                except OSError:
                    pass
        return round(total / 1048576, 2)
    except Exception:
        return 0.0


def _probe(base: str, path: str, timeout: float = 10.0) -> tuple[float, int, dict | None, str]:
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(base + path, timeout=timeout) as r:
            body = r.read()
        ms = (time.perf_counter() - t0) * 1000
        return ms, len(body), json.loads(body.decode("utf-8")), ""
    except Exception as e:
        ms = (time.perf_counter() - t0) * 1000
        return ms, 0, None, f"{type(e).__name__}: {e}"


def _pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[idx]


def _slope_per_hour(rows: list[dict], key: str) -> float | None:
    """最小二乘斜率，换算成 每小时变化量。"""
    pts = [(r["elapsed_s"] / 3600.0, r[key]) for r in rows if r.get(key) is not None]
    if len(pts) < 4:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    if den <= 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


class Monitor:
    def __init__(self, base: str, port: int, pid: int = 0):
        self.base = base.rstrip("/")
        self.port = port
        self.pid = pid
        self.out_dir = ROOT / "dev" / "soak"
        self.prev_cpu: dict[int, float] | None = None
        self.prev_t: float | None = None
        self.root_pid = 0
        self.rows: list[dict] = []
        self.t0 = time.time()
        self.fail_streak = 0
        self.aborted = False

    # ---- 单次采样 ----
    def sample(self, interval: float) -> dict:
        now = time.time()
        elapsed = now - self.t0
        state_ms, state_n, state, err = _probe(self.base, "/api/state")
        ok = bool(state is not None)
        err_all = err

        listening_pid, procs = _procs_snapshot(self.port)
        root_pid = self.pid or listening_pid
        if not root_pid:
            for p in procs:
                name = str(p.get("Name") or "")
                if "直播录制器" in name:
                    root_pid = int(p.get("ProcessId") or 0)
                    break
        self.root_pid = root_pid
        tree = _tree(procs, root_pid)

        mem_mb = round(sum(float(p.get("WorkingSetSize") or 0) for p in tree) / 1048576, 1) if tree else 0.0
        cur_cpu = {int(p.get("ProcessId") or 0): _cpu_sec(p) for p in tree}
        cpu_pct = None
        if self.prev_cpu is not None and self.prev_t is not None:
            dt = now - self.prev_t
            if dt > 0.5:
                used = sum(max(0.0, v - self.prev_cpu.get(pid, v)) for pid, v in cur_cpu.items())
                cpu_pct = round(used / dt * 100, 1)
        self.prev_cpu = cur_cpu
        self.prev_t = now

        names = [str(p.get("Name") or "").lower() for p in tree]
        counts = {k: 0 for k in NAME_GROUPS}
        for nm in names:
            for k, keys in NAME_GROUPS.items():
                if any(key in nm for key in keys):
                    counts[k] += 1

        meta = (state or {}).get("meta") or {}
        stats = (state or {}).get("stats") or {}
        out_path = Path(meta.get("output") or ROOT / "output")
        root_path = Path(meta.get("root") or ROOT)
        if not out_path.exists():
            out_path = out_path.parent if out_path.parent.exists() else ROOT
        try:
            disk_free_gb = round(shutil.disk_usage(out_path).free / 1073741824, 2)
        except Exception:
            disk_free_gb = None
        logs_mb = _dir_mb(root_path / "logs")

        row = {
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "elapsed_s": round(elapsed, 1),
            "state_ms": round(state_ms, 1),
            "state_kb": round(state_n / 1024, 1),
            "ok": 1 if ok else 0, "err": err_all[:200],
            "mem_mb": mem_mb, "cpu_pct": cpu_pct,
            "procs_n": len(tree), "ffmpeg_n": counts["ffmpeg"], "browser_n": counts["browser"], "node_n": counts["node"],
            "recording": stats.get("recording", ""), "live": stats.get("live", ""),
            "anchors_n": len((state or {}).get("anchors") or []),
            "sessions": stats.get("sessions", ""), "out_mb": stats.get("total_mb", ""),
            "logs_mb": logs_mb, "disk_free_gb": disk_free_gb,
        }
        self.rows.append(row)
        if ok:
            self.fail_streak = 0
        else:
            self.fail_streak += 1
        return row

    # ---- 总结 ----
    def summarize(self, interval: float) -> tuple[str, str]:
        rows = self.rows
        ok_rows = [r for r in rows if r["ok"]]
        bad_rows = [r for r in rows if not r["ok"]]
        n = len(rows)
        span_min = (rows[-1]["elapsed_s"] / 60.0) if rows else 0.0
        problems: list[str] = []

        def lat_block(key: str) -> str:
            vals = [r[key] for r in ok_rows]
            if not vals:
                return "无数据"
            return f"中位 {_pct(vals, 0.5):.0f}ms / P95 {_pct(vals, 0.95):.0f}ms / 最大 {max(vals):.0f}ms"

        if bad_rows:
            problems.append(f"接口采样失败 {len(bad_rows)} 次（首次：{bad_rows[0]['err'] or '无详情'}）")
        for key, label in (("state_ms", "/api/state"),):
            vals = [r[key] for r in ok_rows]
            if vals and max(vals) > 2000:
                problems.append(f"{label} 最慢 {max(vals):.0f}ms，超过 2 秒")
            elif vals and _pct(vals, 0.95) > 800:
                problems.append(f"{label} P95 {_pct(vals, 0.95):.0f}ms，偏慢")

        mem_line = "无数据"
        if ok_rows:
            mems = [r["mem_mb"] for r in ok_rows if r["mem_mb"] > 0]
            if mems:
                q = max(1, len(mems) // 4)
                head_med = statistics.median(mems[:q])
                tail_med = statistics.median(mems[-q:])
                slope = _slope_per_hour([r for r in ok_rows if r["mem_mb"] > 0], "mem_mb")
                mem_line = (f"首 {mems[0]}MB → 末 {mems[-1]}MB；区间 {min(mems)}–{max(mems)}MB；"
                            f"首四分之一中位 {head_med:.1f}MB → 末四分之一中位 {tail_med:.1f}MB")
                if slope is not None:
                    mem_line += f"；线性趋势 {slope:+.1f} MB/小时"
                if len(mems) >= 8 and (tail_med - head_med) > 60 and tail_med > head_med * 1.12:
                    problems.append(f"内存持续上涨（首段中位 {head_med:.0f}MB → 末段中位 {tail_med:.0f}MB）")
                if max(mems) > 2500:
                    problems.append(f"内存峰值 {max(mems):.0f}MB，超过 2.5GB")

        cpu_vals = [r["cpu_pct"] for r in ok_rows if r.get("cpu_pct") is not None]
        cpu_line = (f"平均 {statistics.mean(cpu_vals):.1f}%（相对单核），峰值 {max(cpu_vals):.1f}%"
                    if cpu_vals else "无数据（首次采样不算）")
        procs_vals = [r["procs_n"] for r in ok_rows if r.get("procs_n") is not None]
        ffmax = max([r["ffmpeg_n"] for r in ok_rows], default=0)
        brmax = max([r["browser_n"] for r in ok_rows], default=0)
        nodemax = max([r["node_n"] for r in ok_rows], default=0)
        proc_line = (f"最多 {max(procs_vals) if procs_vals else 0} 个进程"
                     f"（ffmpeg 最多 {ffmax} / 浏览器类最多 {brmax} / node 最多 {nodemax}）")

        def span_of(key: str) -> str:
            vals = [r[key] for r in ok_rows if r.get(key) is not None]
            if not vals:
                return "无数据"
            return f"{vals[0]} → {vals[-1]}"

        disk_str = "无数据"
        dv = [r["disk_free_gb"] for r in ok_rows if r.get("disk_free_gb") is not None]
        if dv:
            disk_str = f"{dv[0]}GB → {dv[-1]}GB（变化 {(dv[-1] - dv[0]) * 1024:+.0f}MB）"
        rec = [r for r in ok_rows if r.get("recording") not in ("", None)]
        rec_str = "无数据"
        if rec:
            rec_max = max(int(r.get("recording") or 0) for r in rec)
            live_max = max(int(r.get("live") or 0) for r in rec)
            rec_str = f"最多 {rec_max} 个在录 / {live_max} 个在播"

        verdict = "WARN" if problems else "PASS"
        t_start = rows[0]["ts"] if rows else "—"
        t_end = rows[-1]["ts"] if rows else "—"
        lines = [
            "========== 长稳监控报告 ==========",
            f"时间：{t_start} → {t_end}（{span_min:.1f} 分钟，{n} 次采样，间隔 {interval:g} 秒）",
            f"对象：{self.base}（主进程 PID {self.root_pid or '未找到'}）",
            f"接口：/api/state  {lat_block('state_ms')}",
            f"失败：{len(bad_rows)} 次",
            f"内存：{mem_line}",
            f"CPU：{cpu_line}",
            f"进程：{proc_line}",
            f"录制：{rec_str}；场次占用 {span_of('out_mb')} MB",
            f"磁盘剩余：{disk_str}",
            f"日志目录：{span_of('logs_mb')} MB",
            f"判定：{verdict}" + (f"（{'；'.join(problems)}）" if problems else "（无异常）"),
        ]
        if self.aborted:
            lines.append("备注：提前结束（Ctrl+C 或连续失败达到上限），样本只覆盖了前面这一段。")
        return "\n".join(lines), verdict


def main() -> int:
    ap = argparse.ArgumentParser(description="直播录制器长稳监控")
    ap.add_argument("--minutes", type=float, default=120, help="采样总时长（分钟），0 表示一直跑到 Ctrl+C（默认 120）")
    ap.add_argument("--interval", type=float, default=30, help="采样间隔秒数（默认 30）")
    ap.add_argument("--port", type=int, default=8899, help="程序监听端口（默认 8899）")
    ap.add_argument("--url", default="", help="直接指定服务地址，默认 http://127.0.0.1:<port>")
    ap.add_argument("--pid", type=int, default=0, help="手动指定主进程号（默认按端口自动查找）")
    ap.add_argument("--out", default="", help="报告输出目录（默认 dev/soak）")
    ap.add_argument("--fail-limit", type=int, default=10, help="连续采样失败多少次后提前结束（默认 10）")
    args = ap.parse_args()
    if args.interval <= 0:
        ap.error("--interval 必须大于 0")
    base = args.url or f"http://127.0.0.1:{args.port}"

    # 开局先探一次，服务没开就别白等
    ms, _n, state, err = _probe(base, "/api/state", timeout=6)
    if state is None:
        print(f"[!] 连不上 {base}/api/state：{err}")
        print("    先把直播录制器打开（安装版或源码版都行），再跑这个脚本。")
        return 2
    ver = ((state.get("meta") or {}).get("version")) or "未知"
    print(f"开始长稳监控：{base}（版本 v{ver}），每 {args.interval:g} 秒采样一次，"
          + (f"共 {args.minutes:g} 分钟" if args.minutes > 0 else "一直跑到 Ctrl+C")
          + "。想提前结束按 Ctrl+C，会照常出总结。", flush=True)

    mon = Monitor(base, args.port, args.pid)
    if args.out:
        mon.out_dir = Path(args.out)
    mon.out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = mon.out_dir / f"soak_{stamp}.csv"
    txt_path = mon.out_dir / f"soak_{stamp}.txt"

    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADERS)
        f.flush()

        start = time.time()
        end_at = start + args.minutes * 60 if args.minutes > 0 else None
        idx = 0
        try:
            while True:
                target = start + idx * args.interval
                if end_at is not None and target > end_at + 0.01:
                    break
                wait = target - time.time()
                if wait > 0:
                    time.sleep(wait)
                r = mon.sample(args.interval)
                w.writerow([r.get(k, "") if r.get(k) is not None else "" for k in FIELDS])
                f.flush()
                cpu = "—" if r["cpu_pct"] is None else f"{r['cpu_pct']:.1f}%"
                tail = "" if r["ok"] else f"  [失败 {r['err'][:60]}]"
                print(f"[{datetime.now().strftime('%H:%M:%S')}] "
                      f"state {r['state_ms']:.0f}ms | "
                      f"内存 {r['mem_mb']:.1f}MB | CPU {cpu} | 进程 {r['procs_n']}"
                      f"（ffmpeg {r['ffmpeg_n']}）| 在录 {r['recording']} 在播 {r['live']} | "
                      f"盘剩 {r['disk_free_gb']}GB | 场次 {r['out_mb']}MB | 日志 {r['logs_mb']}MB{tail}", flush=True)
                idx += 1
                if mon.fail_streak >= args.fail_limit:
                    mon.aborted = True
                    print(f"[!] 连续 {mon.fail_streak} 次采样失败，提前结束。", flush=True)
                    break
        except KeyboardInterrupt:
            mon.aborted = True
            print("\n[中断] 收到 Ctrl+C，正在出总结…", flush=True)

    summary, verdict = mon.summarize(args.interval)
    txt_path.write_text(summary + "\n", encoding="utf-8")
    print()
    print(summary)
    print()
    print(f"明细：{csv_path}")
    print(f"总结：{txt_path}")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())