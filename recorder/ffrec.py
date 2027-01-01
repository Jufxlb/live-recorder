"""录制与合并：ffmpeg 直拷流，不转码，保原画质。

录制阶段一律先落 ts（流式、断流不废片），收工再 remux 成 mp4/m4a。
合并写临时文件再原子替换，避免"合到一半被中断，正片也坏了"。
"""
from __future__ import annotations

import json
import os
import signal
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .browser import UA

HEADERS = f"Referer: https://live.douyin.com/\r\nUser-Agent: {UA}\r\nOrigin: https://live.douyin.com\r\n"


def ffmpeg_bin() -> str:
    """优先用程序目录 bin/ 里自带的 ffmpeg，其次环境变量，最后系统 PATH。"""
    from .config import ROOT

    name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    local = ROOT / "bin" / name
    if local.exists():
        return str(local)
    return os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg") or "ffmpeg"


_RUNNING: dict[str, "subprocess.Popen"] = {}
# 已被用户要求停止的录制键（os 路径）；每个任务只停自己的 ffmpeg，不互相影响
_STOPPED: set[str] = set()

# 本程序是 pythonw 无控制台的，子进程（ffmpeg / powershell / taskkill）如果不加这个标志，
# Windows 会为每个子进程弹一个终端窗口——就是"每次点录制都蹦出来一个黑框"。
NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _grace_stop(proc: subprocess.Popen, grace: float = 8.0) -> None:
    """先请 ffmpeg 自己收尾（stdin 写 q），超过宽限再强杀。

    直接 terminate 会丢掉缓冲里的最后几秒，ts 尾部还容易碎；写 q 是 ffmpeg 的
    正常退出路径，索引、尾包都能写完。
    """
    t0 = time.time()
    while time.time() - t0 < grace:
        if proc.poll() is not None:
            return
        time.sleep(0.5)
    try:
        proc.terminate()
    except Exception:
        pass


def stop_chunk(out_ts: Path | str) -> bool:
    """只让指定分块的 ffmpeg 优雅收尾；其它正在录的直播间不受影响。"""
    key = str(out_ts)
    proc = _RUNNING.get(key)
    if not proc or proc.poll() is not None:
        return False
    _STOPPED.add(key)
    try:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.write(b"q")
            proc.stdin.flush()
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    threading.Thread(target=_grace_stop, args=(proc,), daemon=True).start()
    return True


def kill_all() -> None:
    """退出/兜底清理：让所有正在跑的 ffmpeg 优雅收尾。"""
    for key in list(_RUNNING.keys()):
        stop_chunk(key)


def record_chunk(url: str, out_ts: Path, limit_seconds: int, log=print,
                 mode: str = "video", headers: str = "") -> int:
    """录一段；到 limit_seconds 或断流即结束。

    mode=video 走流拷贝保原画；mode=audio 只取音轨（-vn），体积约为视频的 1/40，
    扒话术完全够用，也不占磁盘。
    """
    out_ts.parent.mkdir(parents=True, exist_ok=True)
    # 除了取流，剩下的参数都是为了"别卡死、别把尾部写坏"：
    # rw_timeout 管网络读超时，max_muxing_queue 防缓冲撑爆，avoid_negative_ts/flush_packets
    # 保证断流时时间戳和落盘都干净；这里不能加 -nostdin，否则没法用 q 优雅收尾。
    cmd = [
        ffmpeg_bin(), "-hide_banner", "-loglevel", "warning", "-y",
        "-headers", headers or HEADERS,
        "-rw_timeout", "15000000",
        "-thread_queue_size", "1024",
        "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_at_eof", "1",
        "-reconnect_delay_max", "10",
        "-probesize", "10M", "-analyzeduration", "10M",
        "-fflags", "+genpts+discardcorrupt",
        "-i", url,
        "-max_muxing_queue_size", "1024", "-avoid_negative_ts", "1", "-flush_packets", "1",
        "-t", str(int(limit_seconds)),
    ]
    if mode == "audio":
        cmd += ["-vn", "-c:a", "copy", "-f", "mpegts", str(out_ts)]
    else:
        cmd += ["-c", "copy", "-f", "mpegts", "-mpegts_flags", "+resend_headers", str(out_ts)]
    t0 = time.time()
    key = str(out_ts)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, creationflags=NOWIN)
    _RUNNING[key] = proc
    # 不能用 communicate()：它会立刻关掉 stdin，之后 stop_chunk 写 q 就失败，只能等 8 秒强杀
    err_buf: list[bytes] = []

    def _drain_err():
        try:
            for line in proc.stderr:
                err_buf.append(line)
        except Exception:
            pass

    _t = threading.Thread(target=_drain_err, daemon=True)
    _t.start()
    try:
        proc.wait(timeout=limit_seconds + 120)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        log(f"[warn] 录制超时强制结束: {out_ts.name}")
    try:
        _t.join(timeout=1.5)
        proc.stderr.close()
    except Exception:
        pass
    err = b"".join(err_buf)
    rc = proc.returncode
    _RUNNING.pop(key, None)
    stopped = key in _STOPPED
    _STOPPED.discard(key)
    dur = time.time() - t0
    size = out_ts.stat().st_size if out_ts.exists() else 0
    tail = (err or b"").decode("utf-8", "ignore").strip().splitlines()
    if rc not in (0, None) and tail:
        if stopped:
            log(f"[rec:{mode}] 按停止收尾（rc={rc}，文件已完整落盘）")
        else:
            log(f"[warn] ffmpeg: {tail[-1][:160]}")
    log(f"[rec:{mode}] {out_ts.name} rc={rc} 用时{dur:.0f}s 大小{size/1048576:.1f}MB")
    return rc if rc is not None else 0


def _pids_with(marker: str) -> list[int]:
    """找出命令行里带 marker 的 ffmpeg 进程（用于清理上次崩溃留下的孤儿）。"""
    pids: list[int] = []
    if os.name != "nt":
        for d in Path("/proc").iterdir():
            if not d.name.isdigit():
                continue
            try:
                cmd = (d / "cmdline").read_bytes().decode("utf-8", "ignore")
            except Exception:
                continue
            if marker in cmd and "ffmpeg" in cmd:
                pids.append(int(d.name))
        return pids
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='ffmpeg.exe'\" | "
          "Where-Object { $_.CommandLine -like '*" + marker + "*' } | "
          "ForEach-Object { $_.ProcessId }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, timeout=25, creationflags=NOWIN)
        pids = [int(x) for x in r.stdout.decode("utf-8", "ignore").split() if x.strip().isdigit()]
    except Exception:
        pass
    return pids


def kill_orphans(session_dir: Path, log=print) -> int:
    """上次进程被强杀时，ffmpeg 会继续往旧文件里写。续录前先把它收掉。"""
    pids = _pids_with(str(session_dir))
    if not pids:
        return 0
    for pid in pids:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True,
                               creationflags=NOWIN)
            else:
                os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
    if os.name != "nt":
        time.sleep(2)
        for pid in pids:
            try:
                os.kill(pid, 0)
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass
    log(f"[clean] 清理上次残留的 ffmpeg 进程 {len(pids)} 个")
    return len(pids)


def probe_duration(path: Path) -> float:
    # 只让 ffmpeg 读文件头打印 Duration 就退出；不要输出到 null，否则会把整段音视频解码一遍
    cmd = [ffmpeg_bin(), "-hide_banner", "-i", str(path)]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=15, creationflags=NOWIN)
        for line in r.stderr.decode("utf-8", "ignore").splitlines():
            if "Duration:" in line:
                t = line.split("Duration:")[1].split(",")[0].strip()
                h, m, s = t.split(":")
                return int(h) * 3600 + int(m) * 60 + float(s)
    except Exception:
        pass
    return 0.0


def merge_chunks(chunks: list[Path], out_media: Path, log=print) -> Path | None:
    """把分块 ts 拼成 mp4/m4a（流拷贝，几十秒内完成）。

    先写 .part 再原子替换：中途被 kill 也不会毁掉上一次的成品。
    """
    chunks = [c for c in chunks if c.exists() and c.stat().st_size > 100_000]
    if not chunks:
        return None
    part = out_media.with_name(out_media.stem + ".part" + out_media.suffix)
    lst = out_media.parent / "_concat.txt"
    lst.write_text(
        "\n".join(f"file '{c.resolve().as_posix()}'" for c in chunks) + "\n",
        encoding="utf-8",
    )
    audio_out = out_media.suffix.lower() in (".m4a", ".aac", ".mp3")
    cmd = [
        ffmpeg_bin(), "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", str(lst),
        "-c", "copy", "-bsf:a", "aac_adtstoasc",
    ]
    cmd += (["-vn"] if audio_out else ["-movflags", "+faststart"])
    cmd.append(str(part))
    r = None
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=1800, creationflags=NOWIN)
    finally:
        lst.unlink(missing_ok=True)
    if r is None or r.returncode != 0 or not part.exists() or part.stat().st_size < 100_000:
        if part.exists():
            part.unlink(missing_ok=True)
        if r is not None:
            log(f"[warn] 合并失败: {r.stderr.decode('utf-8','ignore')[:200]}")
        return None
    os.replace(part, out_media)
    log(f"[merge] {out_media.name} 时长 {probe_duration(out_media)/60:.1f} 分钟")
    return out_media


def cleanup_chunks(chunks: list[Path], log=print) -> float:
    """合并成功后删掉原始 ts，返回释放的 MB。"""
    freed = 0
    for c in chunks:
        try:
            if c.exists():
                freed += c.stat().st_size
                c.unlink()
        except Exception:
            pass
    if freed:
        log(f"[clean] 已删除 ts 分块，释放 {freed/1048576:.1f} MB")
    return freed / 1048576


def session_meta(path: Path) -> dict:
    try:
        return json.loads((path / "meta.json").read_text(encoding="utf-8"))
    except Exception:
        return {}
