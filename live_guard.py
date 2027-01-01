#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""实时违禁词盯播（第二步）。

链路：ffmpeg 25 秒切片（带 2 秒 overlap）→ 复用 transcribe.py 的模型/VAD 转写
     → 调 check_words.Checker 匹配 → 红/黄弹 Windows 静音 toast，灰只落日志。

用法：
    python live_guard.py --source "https://pull-flv-....flv"
    python live_guard.py --source "D:\\...\\20261202_201120.m4a" --replay --seek 680 --limit 70
    python live_guard.py --source <url> --slice 25 --overlap 2 --dict config/words.json

不碰录制、切分、话术成稿：只读同一条流/文件，另起一个 ffmpeg 进程。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from xml.sax.saxutils import escape

if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent
DEFAULT_DICT = ROOT / "config" / "words.json"

from check_words import Checker, Hit, Row  # noqa: E402
from recorder import config as cfgmod  # noqa: E402
from recorder import ffrec, transcribe as tr  # noqa: E402

NOWIN = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
LEVEL_CN = {"red": "红", "yellow": "黄", "gray": "灰"}

TOAST_PS = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$doc = New-Object Windows.Data.Xml.Dom.XmlDocument
$doc.LoadXml([System.IO.File]::ReadAllText($args[0], [System.Text.Encoding]::UTF8))
$toast = [Windows.UI.Notifications.ToastNotification]::new($doc)
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Douyin Live Recorder')
$notifier.Show($toast)
"""


def _toast_xml(title: str, body: str) -> str:
    return (
        "<toast><visual><binding template=\"ToastGeneric\">"
        f"<text>{escape(title)}</text><text>{escape(body)}</text>"
        "</binding></visual><audio silent=\"true\"/></toast>"
    )


class Toaster:
    """Windows toast，强制静音（直播收音不能收进去）；失败只记日志，不影响主流程。"""

    def __init__(self, log=print):
        self.log = log
        self.enabled = sys.platform == "win32"
        self._ps = None
        if not self.enabled:
            return
        try:
            self._dir = Path(tempfile.mkdtemp(prefix="guard_toast_"))
            self._ps = self._dir / "toast.ps1"
            self._ps.write_text(TOAST_PS, encoding="utf-8-sig")
            self._xml = self._dir / "toast.xml"
        except Exception as e:
            self.log(f"[toast] 初始化失败，降级为只打印：{e!r}")
            self.enabled = False

    def show(self, title: str, body: str) -> None:
        if not self.enabled:
            return
        try:
            self._xml.write_text(_toast_xml(title, body), encoding="utf-8")
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(self._ps), str(self._xml)],
                capture_output=True, timeout=15, creationflags=NOWIN,
            )
        except Exception as e:
            self.log(f"[toast] 发送失败：{e!r}")


class Guard:
    """一段流一个实例；start() 阻塞跑，stop() 可从别的线程调。"""

    def __init__(self, source: str, dict_path: str | Path = DEFAULT_DICT,
                 slice_sec: int = 25, overlap: float = 2.0, replay: bool = False,
                 seek: float = 0.0, limit: float = 0.0, log_dir: Path | None = None,
                 toast: bool = True, log=print, cfg=None, keep_segments: bool = False,
                 beam_size: int = 3, on_alert=None, on_segment=None, hotwords=None,
                 headers: str = ""):
        self.source = source
        self.headers = headers or ffrec.HEADERS
        self.dict_path = Path(dict_path)
        self.keep_segments = keep_segments
        self.beam_size = max(1, int(beam_size))
        self.on_alert = on_alert
        self.on_segment = on_segment
        # 热词：可传列表或 callable（每次转写现取，话术页改了卖点下一段就生效）
        self.hotwords = hotwords
        self.slice_sec = max(10, int(slice_sec))
        self.overlap = max(0.0, min(float(overlap), self.slice_sec - 5))
        self.replay = replay
        self.seek = max(0.0, float(seek))
        self.limit = max(0.0, float(limit))
        self.log = log
        self.cfg = cfg or cfgmod.load()
        self.stop_req = False
        stamp = time.strftime("%Y%m%d_%H%M%S")
        self.log_dir = Path(log_dir) if log_dir else ROOT / "logs" / "guard" / stamp
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.jsonl = self.log_dir / "alerts.jsonl"
        self.toaster = Toaster(log) if toast else None
        self.checker = Checker(self.dict_path)
        self._seen: dict[tuple, float] = {}
        self._proc: subprocess.Popen | None = None
        self.stats = {"segments": 0, "asr_sec": 0.0, "hits": 0, "alerts": 0, "latencies": []}

    # -- 外部控制 -----------------------------------------------------------

    def stop(self) -> None:
        self.stop_req = True
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:
                pass
            # 兜底：个别情况下 terminate 不顶用，1 秒后强杀
            import threading

            def _kill(p=self._proc):
                time.sleep(1.0)
                try:
                    if p.poll() is None:
                        p.kill()
                except Exception:
                    pass

            threading.Thread(target=_kill, daemon=True).start()

    # -- ffmpeg 切片 --------------------------------------------------------

    def _ffmpeg_cmd(self, seg_dir: Path) -> list[str]:
        net = self.source.lower().startswith(("http://", "https://"))
        cmd = [ffrec.ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y"]
        if net:
            cmd += [
                "-headers", self.headers,
                "-rw_timeout", "15000000",
                "-thread_queue_size", "1024",
                "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_at_eof", "1",
                "-reconnect_delay_max", "10",
            ]
        cmd += ["-probesize", "10M", "-analyzeduration", "10M"]
        if self.replay:
            cmd += ["-re"]
        if self.seek:
            cmd += ["-ss", f"{self.seek:.3f}"]
        cmd += ["-i", self.source]
        if self.limit:
            cmd += ["-t", f"{self.limit:.3f}"]
        cmd += [
            "-map", "0:a:0?", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            "-f", "segment", "-segment_time", str(self.slice_sec),
            "-segment_format", "wav", "-reset_timestamps", "1",
            str(seg_dir / "seg_%05d.wav"),
        ]
        return cmd

    # -- 转写 ---------------------------------------------------------------

    def _warmup(self, model) -> None:
        """先拿 1 秒静音跑一遍，把首段转写的冷启动时间挪到开播前。"""
        tmp = Path(tempfile.mkdtemp(prefix="guard_warm_", dir=str(self.log_dir)))
        try:
            wav = tmp / "silence.wav"
            with wave.open(str(wav), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(b"\x00\x00" * 16000)
            segs, _ = model.transcribe(
                tr.decode_wav(wav, self.log), language=self.cfg.language, vad_filter=True, beam_size=self.beam_size,
                condition_on_previous_text=False,
            )
            for _ in segs:
                pass
        except Exception as e:
            self.log(f"[guard] 预热失败（不影响使用）：{e!r}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _transcribe(self, model, wav: Path) -> list[Row]:
        t0 = time.time()
        segments, _info = model.transcribe(
            tr.decode_wav(wav, self.log),
            language=self.cfg.language,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 300},
            beam_size=self.beam_size,
            condition_on_previous_text=False,
            initial_prompt=self._prompt(),
        )
        fixes = tr.load_fixes()
        rows: list[Row] = []
        for seg in segments:
            if self.stop_req:
                break
            text = tr.apply_fixes(tr.to_simplified(seg.text.strip()), fixes)
            if not text:
                continue
            if getattr(seg, "no_speech_prob", 0) > 0.6 and getattr(seg, "avg_logprob", 0) < -0.8:
                continue
            if getattr(seg, "avg_logprob", 0) < -1.2:
                continue
            rows.append(Row(start=float(seg.start), end=float(seg.end), text=text))
        self.stats["asr_sec"] += time.time() - t0
        return rows

    # -- 热词偏置 -----------------------------------------------------------

    def hotwords_now(self) -> list[str]:
        """本轮转写用到的热词，优先级：外部 callable（话术卖点）> 违禁词固定词 > 热词库。"""
        out: list[str] = []
        hw = self.hotwords
        if callable(hw):
            try:
                out.extend(str(x) for x in (hw() or []))
            except Exception:
                pass
        elif hw:
            out.extend(str(x) for x in hw)
        out.extend(str(e.get("word")) for e in self.checker.entries if e.get("word"))
        out.extend(tr.load_hotwords())
        return out

    def _prompt(self) -> str | None:
        style = bool(getattr(self.cfg, "transcribe_prompt", False))
        if not (getattr(self.cfg, "asr_hotwords", True) or style):
            return None
        try:
            return tr.build_prompt(self.hotwords_now(), style=style)
        except Exception as e:
            self.log(f"[guard] 热词提示组装失败，退回默认：{e!r}")
            return tr.PROMPT if style else None

    # -- 去重（跨切片） -----------------------------------------------------

    def _keep(self, h: Hit) -> bool:
        key = (h.rule, h.word, h.level)
        prev = self._seen.get(key)
        if prev is not None and 0 <= h.time - prev < h.cooldown:
            return False
        self._seen[key] = h.time
        return True

    # -- 合并 overlap -------------------------------------------------------

    @staticmethod
    def _merge(prev: Path | None, cur: Path, out: Path, overlap: float) -> bool:
        """把上一段末尾 overlap 秒拼到本段前面；返回是否真的拼了。"""
        if not prev or overlap <= 0 or not prev.exists():
            return False
        try:
            with wave.open(str(prev), "rb") as p:
                fr, ch, sw = p.getframerate(), p.getnchannels(), p.getsampwidth()
                n = p.getnframes()
                take = min(n, int(overlap * fr))
                p.setpos(n - take)
                tail = p.readframes(take)
            with wave.open(str(cur), "rb") as c:
                params = c.getparams()
                body = c.readframes(c.getnframes())
            with wave.open(str(out), "wb") as w:
                w.setnchannels(ch)
                w.setsampwidth(sw)
                w.setframerate(fr)
                w.writeframes(tail + body)
            return True
        except Exception as e:
            print(f"[guard] overlap 合并失败，按原段转写：{e!r}", file=sys.stderr)
            return False

    @staticmethod
    def _wav_duration(path: Path) -> float:
        """段时长：按 PCM 字节数算，别信 WAV 头。

        ffmpeg 的 segment 封装写 wav 时头部长度是占位值，关文件也不回填，
        wave.getnframes() 会读出 13 万秒这种鬼数，时间轴直接错一天。
        """
        try:
            with wave.open(str(path), "rb") as w:
                fr = w.getframerate() or 16000
                ch = w.getnchannels() or 1
                sw = w.getsampwidth() or 2
                frames = w.getnframes()
            by_header = frames / float(fr)
            by_size = max(0, path.stat().st_size - 64) / float(fr * ch * sw)
            if by_size > 0 and (by_header > by_size * 1.5 or by_header < by_size * 0.5):
                return by_size
            return by_header or by_size
        except Exception:
            return 0.0

    def _trim(self, files: list[Path], idx: int) -> None:
        """只留当前段和上一段（overlap 要用），其余删掉省磁盘。"""
        if self.keep_segments:
            return
        for old in files[:max(0, idx - 1)]:
            try:
                old.unlink()
            except Exception:
                pass

    # -- 单段处理 -----------------------------------------------------------

    def _handle(self, model, seg: Path, prev: Path | None, seg_start: float, merged: bool,
                seg_end: float | None = None) -> None:
        if self.stop_req:
            return
        work = Path(tempfile.mkdtemp(prefix="guard_seg_", dir=str(self.log_dir)))
        try:
            src = seg
            if merged:
                src = work / "merged.wav"
                if not self._merge(prev, seg, src, self.overlap):
                    src = seg
                    merged = False
            if self.stop_req:
                return
            rows = self._transcribe(model, src)
            if self.stop_req:
                return
            self.stats["segments"] += 1
            self._emit_segment(rows, seg_start, -self.overlap if merged else 0.0, src.name, seg_end)
            if not rows:
                return
            hits = self.checker.scan(rows)
            offset = -self.overlap if merged else 0.0
            now = time.time()
            for h in hits:
                hit_t = h.time                       # 命中在 src（合并后切片）里的秒数
                wall = seg_start + offset + hit_t
                h.time = wall
                if not self._keep(h):
                    continue
                delay = max(0.0, now - wall)
                self.stats["hits"] += 1
                lats = self.stats["latencies"]
                lats.append(delay)
                if len(lats) > 500:      # 长场次别让它一直涨，只留最近 500 次用于统计
                    del lats[:-500]
                line = (f"{time.strftime('%H:%M:%S', time.localtime(wall))}  "
                        f"{LEVEL_CN.get(h.level, h.level)}  {h.word}  conf {h.confidence:.2f}  "
                        f"延迟 {delay:.1f}s  {h.context}")
                self.log(line)
                clip_name, clip_hit = self._save_clip(src, hit_t) or ("", 0.0)
                rec = self._write(h, wall, delay, src.name, rows,
                                  clip_name=clip_name, clip_hit=clip_hit)
                if self.on_alert:
                    try:
                        self.on_alert(rec)
                    except Exception:
                        pass
                if h.level in ("red", "yellow"):
                    self.stats["alerts"] += 1
                    if self.toaster:
                        self.toaster.show(
                            f"直播违禁词 · {LEVEL_CN[h.level]}级",
                            f"{h.word}｜{h.context[:80]}",
                        )
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _emit_segment(self, rows: list[Row], seg_start: float, offset: float, seg: str,
                      seg_end: float | None = None) -> None:
        """把整段转写交给话术监控：带绝对时间，供按轮次截取、判卖点和节奏。"""
        base = seg_start + offset
        end = seg_end if seg_end is not None else base + max((r.end for r in rows), default=0.0)
        payload = {
            "wall": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(base)),
            "ts": time.time(),
            "start": round(base, 2),
            "end": round(end, 2),
            "segment": seg,
            "rows": [
                {"start": round(base + r.start, 2), "end": round(base + r.end, 2),
                 "text": r.text}
                for r in rows
            ],
        }
        try:
            with (self.log_dir / "transcript.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception:
            pass
        if self.on_segment:
            try:
                self.on_segment(payload)
            except Exception as e:
                self.log(f"[guard] 话术回调异常：{e!r}")

    def _save_clip(self, src: Path, t: float, before: float = 3.0,
                   after: float = 8.0) -> tuple[str, float] | None:
        """截命中前后一小段 wav，存到 logs/guard/<场次>/clips/，供页面点原文回听。

        返回 (相对 logs/guard 的路径, 命中点在片段里的秒数)；切片是 16k 单声道 PCM，
        直接用标准库 wave 剪，不用再起 ffmpeg。
        """
        try:
            dur = self._wav_duration(src)
            if dur <= 0.2:
                return None
            a = max(0.0, float(t) - before)
            b = min(dur, float(t) + after)
            if b - a < 1.0:
                a = max(0.0, min(a, dur - 1.0))
                b = min(dur, a + 1.0)
            with wave.open(str(src), "rb") as r:
                fr = r.getframerate() or 16000
                ch = r.getnchannels() or 1
                sw = r.getsampwidth() or 2
                f0 = int(a * fr)
                n = max(1, int((b - a) * fr))
                r.setpos(f0)
                frames = r.readframes(n)
            if not frames:
                return None
            clip_dir = self.log_dir / "clips"
            clip_dir.mkdir(parents=True, exist_ok=True)
            fname = f"{time.strftime('%H%M%S')}_{int(time.time() * 1000) % 1000:03d}.wav"
            out = clip_dir / fname
            with wave.open(str(out), "wb") as w:
                w.setnchannels(ch)
                w.setsampwidth(sw)
                w.setframerate(fr)
                w.writeframes(frames)
            # 单场只留最近 400 段，避免长场次把盘吃满
            olds = sorted(clip_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime)
            for old in olds[:-400]:
                try:
                    old.unlink()
                except Exception:
                    pass
            rel = f"{self.log_dir.name}/clips/{fname}"
            return rel, round(max(0.0, float(t) - a), 2)
        except Exception as e:
            self.log(f"[guard] 回听片段保存失败（不影响告警）：{e!r}")
            return None

    def _write(self, h: Hit, wall: float, delay: float, seg: str,
               rows: list[Row] | None = None, clip_name: str = "",
               clip_hit: float = 0.0) -> dict:
        sentence = ""
        if rows and 0 <= h.row < len(rows):
            sentence = rows[h.row].text
        rec = {
            "wall": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(wall)),
            "ts": time.time(),
            "level": h.level,
            "word": h.word,
            "confidence": h.confidence,
            "note": h.note,
            "context": h.context,
            # 页面点“原文”时展开用：本句完整转写 + 本段 25 秒全部转写
            "sentence": sentence or h.context,
            "segment_text": "\n".join(r.text for r in rows) if rows else (sentence or h.context),
            # 回听用：命中前后的音频片段 + 命中点在片段里的秒数
            "clip": clip_name,
            "clip_hit": clip_hit,
            "delay_sec": round(delay, 1),
            "segment": seg,
        }
        with self.jsonl.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    # -- 主循环 -------------------------------------------------------------

    def run(self) -> dict:
        if self.stop_req:
            return self.stats
        seg_dir = self.log_dir / "segments"
        seg_dir.mkdir(parents=True, exist_ok=True)
        self.log(f"[guard] 源={self.source} 切片={self.slice_sec}s overlap={self.overlap}s "
                 f"词库={self.dict_path}")
        self.log(f"[guard] 日志目录={self.log_dir}")
        ff_log = self.log_dir / "ffmpeg.log"
        self._ff_log = ff_log.open("wb")
        self._proc = subprocess.Popen(
            self._ffmpeg_cmd(seg_dir), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=self._ff_log, creationflags=NOWIN,
        )
        # 盯播模型独立：本机纯 CPU，medium 转 25 秒切片要 20 秒以上，延迟会越滚越大，
        # 所以盯播始终用 guard_model（默认 small），离线复盘才用 transcribe_model 的大模型。
        import copy
        gcfg = copy.copy(self.cfg)
        gcfg.transcribe_model = getattr(self.cfg, "guard_model", "") or "small"
        model = tr.load_model(gcfg, log=self.log)
        self._warmup(model)
        self.log("[guard] 模型已加载，开始盯播")
        if self.stop_req:
            self.stop()
            return self.stats

        done: set[str] = set()
        prev: Path | None = None
        t_end = time.time() + self.limit if self.limit else 0
        try:
            while not self.stop_req:
                files = sorted(seg_dir.glob("seg_*.wav"))
                progressed = False
                for i, f in enumerate(files):
                    if self.stop_req:
                        break
                    if f.name in done or f.stat().st_size <= 44:
                        continue
                    # 只有"下一段已出现"才说明本段真的关文件了。
                    # 用 mtime 静止判断会在 ffmpeg 缓冲时误判成半段，漏掉后半句。
                    if i + 1 >= len(files):
                        continue
                    # 关文件的那一刻≈本段结束；mtime 减时长就是本段起点
                    dur = self._wav_duration(f)
                    if dur <= 0:
                        continue
                    # 断流/重连时 ffmpeg 会吐出几毫秒的空气段，转它们只会白占 CPU、拖慢停止
                    if dur < 0.8:
                        done.add(f.name)
                        continue
                    end_wall = f.stat().st_mtime
                    seg_start = end_wall - dur
                    merged = bool(prev) and i > 0
                    if getattr(self, "debug", False):
                        self.log(f"[dbg] {f.name} mtime={end_wall:.0f} dur={dur:.1f} "
                                 f"start={seg_start:.0f} now={time.time():.0f}")
                    self._handle(model, f, prev, seg_start, merged, end_wall)
                    done.add(f.name)
                    prev = f
                    progressed = True
                    self._trim(files, i)

                # ffmpeg 已退出：最后一段等它稳定 1.2s 再处理，然后收工
                if self._proc.poll() is not None:
                    pending = [f for f in files
                               if f.name not in done and f.stat().st_size > 44]
                    if not pending:
                        break
                    elif time.time() - pending[-1].stat().st_mtime > 1.2:
                        for f in pending:
                            if self.stop_req:
                                break
                            dur = self._wav_duration(f)
                            if dur < 0.8:
                                done.add(f.name)
                                continue
                            i = files.index(f)
                            self._handle(model, f, prev, f.stat().st_mtime - dur,
                                         bool(prev) and i > 0, f.stat().st_mtime)
                            done.add(f.name)
                            prev = f
                            self._trim(files, i)
                        continue
                if self.limit and time.time() >= t_end + 3 and self._proc.poll() is not None:
                    break
                if not progressed:
                    time.sleep(0.4)
        except KeyboardInterrupt:
            self.log("[guard] 收到中断，收尾")
        finally:
            self.stop()
            try:
                self._proc.wait(timeout=5)
            except Exception:
                pass
            self._ff_log.close()
            try:
                tail = ff_log.read_text(encoding="utf-8", errors="ignore").strip().splitlines()
                if tail:
                    self.log(f"[guard] ffmpeg: {tail[-1][:160]}")
            except Exception:
                pass
        lat = self.stats["latencies"]
        self.log(f"[guard] 结束：切片 {self.stats['segments']} 段，命中 {self.stats['hits']}，"
                 f"提醒 {self.stats['alerts']}，转写耗时 {self.stats['asr_sec']:.0f}s，"
                 f"平均延迟 {sum(lat)/len(lat):.1f}s，最大 {max(lat):.1f}s" if lat else
                 f"[guard] 结束：切片 {self.stats['segments']} 段，无命中")
        return self.stats


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="实时违禁词盯播（25s 切片 + 静音 toast）")
    ap.add_argument("--source", required=True, help="直播流地址（flv/hls）或本地媒体文件")
    ap.add_argument("--dict", dest="dict_path", default=str(DEFAULT_DICT))
    ap.add_argument("--slice", type=int, default=25, help="切片秒数，默认 25")
    ap.add_argument("--overlap", type=float, default=2.0, help="重叠秒数，默认 2")
    ap.add_argument("--replay", action="store_true", help="本地文件按实时速度播放（测试用）")
    ap.add_argument("--seek", type=float, default=0.0, help="从第几秒开始（测试用）")
    ap.add_argument("--limit", type=float, default=0.0, help="只盯多少秒，0=一直盯")
    ap.add_argument("--log-dir", default="", help="日志目录，默认 logs/guard/<时间>")
    ap.add_argument("--no-toast", action="store_true", help="不弹 toast，只打印")
    ap.add_argument("--keep-segments", action="store_true", help="保留切片 wav，默认只留当前和上一段")
    ap.add_argument("--beam", type=int, default=3, help="转写 beam，默认 3（5 更准更慢，1 最快）")
    args = ap.parse_args(argv)

    cfg = cfgmod.load()
    guard = Guard(
        source=args.source, dict_path=args.dict_path, slice_sec=args.slice,
        overlap=args.overlap, replay=args.replay, seek=args.seek, limit=args.limit,
        log_dir=Path(args.log_dir) if args.log_dir else None, toast=not args.no_toast,
        cfg=cfg, keep_segments=args.keep_segments, beam_size=args.beam,
    )
    guard.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
