"""简易版语音转写：whisper.cpp（轻量，替代 faster-whisper/ctranslate2）。

只做纯转写，输出文件名与格式和标准版保持一致：
- 逐字稿.srt
- 逐字稿.txt
- 逐字稿_分段.md
模型不进安装包，首次转写自动从 hf-mirror 下载量化 small 模型（ggml-small-q5_1.bin）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterable

if getattr(sys, "frozen", False):      # 打包后模型/ffmpeg 都在 exe 旁边
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent.parent

PROMPT = (
    "以下是一场抖音直播带货的口播，包含产品讲解、价格、库存、下单引导和互动话术，"
    "常用词：链接、上车、库存、拍下、运费险、优惠券。"
)
HOTWORDS_PATH = ROOT / "config" / "hotwords.json"
FIXES_PATH = ROOT / "config" / "asr_fix.json"
# 安装包升级不会覆盖用户 config，高频确定性错词同时内置一份。
BUILTIN_FIXES: dict[str, str] = {
    "号令姐": "号链接",
    "号令解": "号链接",
    "一号链酱": "一号链接",
    "一号链将": "一号链接",
    "一号链象": "一号链接",
}
PROMPT_WORD_BUDGET = 170
MODEL_TAG = "small"
MODEL_FILE = "ggml-small-q5_1.bin"
MODEL_SPECS: dict[str, dict[str, str | int]] = {
    "small": {"file": "ggml-small-q5_1.bin", "label": "标准", "download_mb": 181},
    "medium": {"file": "ggml-medium-q5_0.bin", "label": "高准确", "download_mb": 514},
}

NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


# ---------------- 热词 / 错词 / 繁转简（与标准版口径一致） ----------------
def load_hotwords() -> list[str]:
    try:
        data = json.loads(HOTWORDS_PATH.read_text(encoding="utf-8"))
        raw = data.get("words") if isinstance(data, dict) else data
        out: list[str] = []
        for w in raw or []:
            w = str(w).strip()
            if 2 <= len(w) <= 14 and w not in out:
                out.append(w)
        return out
    except Exception:
        return []


def build_prompt(words: Iterable[str] | None = None, style: bool = True,
                 budget: int = PROMPT_WORD_BUDGET) -> str | None:
    base = PROMPT if style else ""
    picked: list[str] = []
    used = 0
    for w in words or []:
        w = str(w).strip().strip("|｜")
        if not (2 <= len(w) <= 14) or w in picked:
            continue
        if used + len(w) + 1 > budget:
            continue
        picked.append(w)
        used += len(w) + 1
    if not picked:
        return base or None
    if not base:
        return "常见词：" + "、".join(picked)
    return base.rstrip() + " 常见词：" + "、".join(picked)


def load_fixes() -> dict[str, str]:
    fixes = dict(BUILTIN_FIXES)
    try:
        raw = json.loads(FIXES_PATH.read_text(encoding="utf-8"))
        pairs = raw.get("fixes") if isinstance(raw, dict) else raw
        if isinstance(pairs, dict):
            user = {str(k).strip(): str(v).strip() for k, v in pairs.items()
                    if str(k).strip() and str(v).strip() and str(k) != str(v)}
            fixes.update(user)
        elif isinstance(pairs, list):
            for it in pairs:
                if isinstance(it, dict):
                    w = str(it.get("wrong") or "").strip()
                    r = str(it.get("right") or "").strip()
                    if w and r and w != r:
                        fixes[w] = r
    except Exception:
        pass
    return fixes


def apply_fixes(text: str, fixes: dict[str, str] | None = None) -> str:
    if not text:
        return text
    pairs = fixes if fixes is not None else load_fixes()
    for wrong in sorted(pairs, key=len, reverse=True):
        if wrong in text:
            text = text.replace(wrong, pairs[wrong])
    return text


_CC = None
_CC_ERROR: str | None = None


def to_simplified(text: str) -> str:
    global _CC, _CC_ERROR
    if not text:
        return text
    try:
        if _CC is None:
            import opencc

            _CC = opencc.OpenCC("t2s")
        return _CC.convert(text)
    except Exception as e:
        if _CC_ERROR is None:
            _CC_ERROR = repr(e)
        return text


def conversion_error() -> str | None:
    return _CC_ERROR


# ---------------- 模型与 whisper-cli ----------------
def whisper_dir() -> Path:
    return ROOT / "bin" / "whisper"


def whisper_cli() -> str:
    name = "whisper-cli.exe" if os.name == "nt" else "whisper-cli"
    local = whisper_dir() / name
    if local.exists():
        return str(local)
    return shutil.which("whisper-cli") or name


def model_file(size: str = MODEL_TAG) -> str:
    spec = MODEL_SPECS.get(size) or MODEL_SPECS[MODEL_TAG]
    return str(spec["file"])


def model_path(size: str = MODEL_TAG) -> Path:
    return ROOT / "data" / "models" / model_file(size)


def decode_args(fast: bool) -> list[str]:
    """快速档用 greedy 且关闭温度回退；均衡档保留 beam search。"""
    if fast:
        return ["-bs", "1", "-bo", "1", "-nf"]
    return ["-bs", "5", "-bo", "5"]


def _remote_size(url: str, timeout: int = 20) -> int:
    """探测模型总大小：HEAD 偶尔被镜像 502，失败再用 Range GET。"""
    import urllib.request

    for attempt in range(3):
        for method, extra in (("HEAD", {}), ("GET", {"Range": "bytes=0-0"})):
            try:
                req = urllib.request.Request(url, method=method,
                                             headers={"User-Agent": "Mozilla/5.0", **extra})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    if method == "HEAD":
                        n = int(r.headers.get("Content-Length") or 0)
                    else:
                        cr = r.headers.get("Content-Range") or ""
                        n = int(cr.rsplit("/", 1)[-1]) if "/" in cr else 0
                    if n > 0:
                        return n
            except Exception:
                pass
        time.sleep(1.5 * (attempt + 1))
    return 0


def download_model(size: str = MODEL_TAG, log=print, progress=None) -> Path | None:
    """首次转写自动下载 whisper.cpp 量化模型到 data/models/（不进安装包）。

    镜像单连接速度不稳定，按 8MB 分片并行 8 路下载（支持 Range），
    每片独立重试且已下好的分片会复用；全部到齐后按序拼成完整模型。
    """
    import threading
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor, as_completed

    base = (os.environ.get("HF_ENDPOINT") or "https://hf-mirror.com").rstrip("/")
    fname = model_file(size)
    dest = ROOT / "data" / "models" / fname
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 10 * 1024 * 1024:
        return dest
    tmp = dest.with_suffix(dest.suffix + ".part")
    tmp.unlink(missing_ok=True)
    urls = [f"{base}/ggerganov/whisper.cpp/resolve/main/{fname}?download=true",
            f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{fname}?download=true"]
    total, url = 0, urls[0]
    for attempt in range(6):
        for cand in urls:
            total = _remote_size(cand)
            if total:
                url = cand
                break
        if total:
            break
        time.sleep(min(8, 1.5 * (attempt + 1)))
    if not total:
        log("[asr] 取模型大小失败，无法下载")
        return None

    CHUNK = 8 * 1024 * 1024
    chunks: list[tuple[int, int, int]] = []
    pos, idx = 0, 0
    while pos < total:
        end = min(total - 1, pos + CHUNK - 1)
        chunks.append((idx, pos, end))
        pos = end + 1
        idx += 1
    part_path = lambda i: dest.parent / f"{fname}.part{i:03d}"  # noqa: E731
    done_bytes = 0
    done_lock = threading.Lock()
    last_pct = [-1]

    def add_progress(n: int):
        nonlocal done_bytes
        with done_lock:
            done_bytes += n
            if progress and total:
                pct = int(min(99, done_bytes / total * 100))
                if pct != last_pct[0]:
                    last_pct[0] = pct
                    progress(pct, "下载模型")

    def fetch_one(item: tuple[int, int, int]) -> bool:
        i, start, end = item
        want = end - start + 1
        fp = part_path(i)
        if fp.exists() and fp.stat().st_size == want:
            add_progress(want)
            return True
        for attempt in range(6):
            done = 0
            try:
                headers = {"User-Agent": "Mozilla/5.0", "Range": f"bytes={start}-{end}"}
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=60) as r, open(fp, "wb") as w:
                    if r.status != 206:
                        raise IOError(f"expected 206 got {r.status}")
                    while True:
                        chunk = r.read(1024 * 1024)
                        if not chunk:
                            break
                        w.write(chunk)
                        done += len(chunk)
                        add_progress(len(chunk))
                if fp.stat().st_size == want:
                    return True
                raise IOError(f"分片 {i} 不完整 {fp.stat().st_size}/{want}")
            except Exception as e:
                log(f"[asr] 分片 {i} 第 {attempt + 1} 次失败：{e}")
                if fp.exists():
                    add_progress(-min(done, want)) if done else None
                    try:
                        fp.unlink(missing_ok=True)
                    except Exception:
                        pass
                done = 0
                time.sleep(min(6, 1.2 * (attempt + 1)))
        return False

    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(fetch_one, c) for c in chunks]
        ok = all(f.result() for f in as_completed(futs))
    if not ok:
        # 没下完的分片保留，下次自动断点续传
        return None
    try:
        with open(dest, "wb") as out:
            for i, _, _ in chunks:
                fp = part_path(i)
                with open(fp, "rb") as f:
                    shutil.copyfileobj(f, out, 1024 * 1024)
                fp.unlink(missing_ok=True)
        if dest.stat().st_size != total:
            dest.unlink(missing_ok=True)
            return None
    except Exception as e:
        log(f"[asr] 模型拼合失败：{e}")
        return None
    if progress:
        progress(99, "下载模型")
    log(f"[asr] 模型 {size} 已下好：{dest}")
    return dest


def _ffmpeg() -> str:
    local = ROOT / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    return str(local) if local.exists() else (shutil.which("ffmpeg") or "ffmpeg")


def _norm_wav(media: Path, log=print) -> Path:
    """先整轨解成 16k 单声道 wav，续录拼接的坏包也能扛过去。"""
    wav = Path(tempfile.gettempdir()) / f"asr_{media.stem}_{os.getpid()}.wav"
    cmd = [_ffmpeg(), "-y", "-v", "error", "-i", str(media),
           "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)]
    r = subprocess.run(cmd, capture_output=True, text=True, creationflags=NOWIN)
    if r.returncode != 0 or not wav.exists():
        log(f"[asr] 转 wav 失败，直接用原文件：{r.stderr.strip()[:120]}")
        return media
    return wav


# ---------------- 输出格式化（与标准版一致） ----------------
def _fmt(t: float, comma: bool = False) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    sep = "," if comma else "."
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def _fmt_short(t: float) -> str:
    m, s = divmod(int(t), 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _join(a: str, b: str) -> str:
    if not a:
        return b
    if not b:
        return a
    if a[-1] in "，。！？；：、,.!?;:…" or b[0] in "，。！？；：、,.!?;:…":
        return a + b
    return a + "，" + b


def build_paragraphs(rows: list[dict], gap: float = 2.2, max_len: int = 280) -> list[str]:
    paras: list[str] = []
    cur = ""
    prev_end: float | None = None
    for r in rows:
        text = str(r.get("text") or "").strip()
        if not text:
            continue
        start = float(r.get("start") or 0)
        if cur and prev_end is not None and (start - prev_end >= gap or len(cur) + len(text) > max_len):
            paras.append(cur)
            cur = text
        else:
            cur = _join(cur, text)
        prev_end = float(r.get("end") or start)
    if cur:
        paras.append(cur)
    return paras


def render_transcript(rows: list[dict], stem: str) -> str:
    total = (float(rows[-1]["end"]) / 60) if rows else 0.0
    paras = build_paragraphs(rows)
    head = f"逐字稿 · {stem}"
    if total:
        head += f"　|　约 {total:.0f} 分钟　|　{len(paras)} 段"
    return head + "\n\n" + "\n\n".join(paras) + "\n"


def render_section_md(rows: list[dict], stem: str, section_min: int = 5) -> str:
    lines = [f"# 逐字稿（每 {section_min} 分钟分段）· {stem}\n"]
    buckets: dict[int, list[dict]] = {}
    for r in rows:
        buckets.setdefault(int(float(r.get("start") or 0) // (section_min * 60)), []).append(r)
    for b, chunk in sorted(buckets.items()):
        a0 = b * section_min
        lines.append(f"\n## {a0//60:02d}:00 – {(a0//60)+section_min:02d}:00\n")
        for p in build_paragraphs(chunk):
            lines.append(p)
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _parse_json(jpath: Path, fixes: dict[str, str], log=print) -> list[dict]:
    try:
        raw = jpath.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            # 长音频里偶发模型吐出单个非 UTF-8 字节，直接 replace 保住其余段落
            text = raw.decode("utf-8", "replace")
            log("[asr] whisper 输出含非法字节，已容错解码")
        data = json.loads(text)
    except Exception as e:
        log(f"[asr] 读取 whisper 输出失败：{e}")
        return []
    rows: list[dict] = []
    for seg in data.get("transcription") or []:
        off = seg.get("offsets") or {}
        start = float(off.get("from", 0)) / 1000.0
        end = float(off.get("to", 0)) / 1000.0
        text = str(seg.get("text") or "").strip()
        if not text or re.fullmatch(r"\[.*\]|\(.*\)", text):
            continue
        text = apply_fixes(to_simplified(text), fixes)
        if text:
            rows.append({"start": start, "end": end, "text": text})
    return rows


def transcribe(media: Path, out_dir: Path, cfg, model=None, log=print, progress=None) -> list[dict]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    size = str(getattr(cfg, "transcribe_model", MODEL_TAG) or MODEL_TAG)
    if size not in MODEL_SPECS:
        size = MODEL_TAG
    mpath = Path(model) if model else model_path(size)
    if not mpath.exists():
        got = download_model(size, log=log, progress=progress)
        if not got:
            raise RuntimeError(f"whisper 模型下载失败（{size}），请检查网络后重试")
        mpath = got
    cli = whisper_cli()
    if not Path(cli).exists() and not shutil.which(cli):
        raise RuntimeError("找不到 whisper-cli.exe，请确认 bin/whisper 目录完整")

    wav = _norm_wav(media, log)
    tmpdir = Path(tempfile.mkdtemp(prefix="whisper_"))
    prefix = tmpdir / "out"
    threads = max(4, min(8, os.cpu_count() or 4))
    fast = bool(getattr(cfg, "asr_fast", True))
    hot = load_hotwords() if getattr(cfg, "asr_hotwords", True) else []
    anchor_name = out_dir.parent.name.strip() if out_dir.parent != ROOT else ""
    if anchor_name and anchor_name not in hot:
        hot.insert(0, anchor_name)
    prompt = build_prompt(hot, style=bool(getattr(cfg, "transcribe_prompt", False)))
    if prompt:
        log(f"[asr] 热词提示 {len(hot)} 个")
    cmd = [
        cli, "-m", str(mpath), "-f", str(wav),
        "-l", getattr(cfg, "language", "zh") or "zh",
        "-t", str(threads), "-mc", "0", *decode_args(fast),
        "-oj", "-of", str(prefix), "-pp",
    ]
    if prompt:
        cmd += ["--prompt", prompt]
    log(f"[asr] 开始转写（whisper.cpp {size}，{threads} 线程，{'快速' if fast else '均衡'}）…")
    if progress:
        progress(0, "转写")
    t0 = time.time()
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, creationflags=NOWIN)
    tail: list[str] = []
    last_pct = -1
    try:
        for raw in proc.stderr:  # type: ignore[union-attr]
            line = raw.decode("utf-8", "ignore").rstrip()
            if line:
                tail.append(line)
                tail = tail[-8:]
            m = re.search(r"progress\s*=\s*(\d+)\s*%", line)
            if m:
                pct = int(m.group(1))
                if progress and pct != last_pct:
                    last_pct = pct
                    progress(min(99, pct), "转写")
        rc = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
    try:
        if wav != media:
            wav.unlink(missing_ok=True)
    except Exception:
        pass
    if rc != 0:
        err = " | ".join(tail[-3:])[:300]
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise RuntimeError(f"whisper.cpp 转写失败 rc={rc}: {err}")
    fixes = load_fixes()
    rows = _parse_json(prefix.with_suffix(".json"), fixes, log)
    shutil.rmtree(tmpdir, ignore_errors=True)
    if conversion_error():
        log(f"[asr] 繁转简组件不可用，已保留模型原文：{conversion_error()}")

    if progress:
        progress(99, "生成文稿")
    srt = out_dir / "逐字稿.srt"
    with srt.open("w", encoding="utf-8") as f:
        for i, r in enumerate(rows, 1):
            f.write(f"{i}\n{_fmt(r['start'], True)} --> {_fmt(r['end'], True)}\n{r['text']}\n\n")
    (out_dir / "逐字稿.txt").write_text(render_transcript(rows, media.stem), encoding="utf-8")
    (out_dir / "逐字稿_分段.md").write_text(render_section_md(rows, media.stem), encoding="utf-8")
    log(f"[asr] 完成，{len(rows)} 条，用时 {time.time() - t0:.0f}s，见 {out_dir.name}/逐字稿.txt")
    return rows
