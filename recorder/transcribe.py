"""语音转写：faster-whisper，输出 srt + 带时间戳逐字稿（5 分钟一段）。"""
from __future__ import annotations

import sys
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
PROMPT_WORD_BUDGET = 170   # 热词部分最多占多少字，whisper 的 initial_prompt 约 224 token


def load_hotwords() -> list[str]:
    """config/hotwords.json 里的常见词（品牌、品名、卖点、合规短语）。

    每次现读文件：运营改完热词库不用重启软件，下一段转写就生效。
    """
    import json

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
    """拼 initial_prompt：风格句按开关 + 一串短热词。

    只放 2–14 字的词，长句会挤占提示窗口，也更容易在静音段被整句回吐。
    词按传入顺序截取，调用方把优先级高的放前面（话术卖点 > 热词库）。
    """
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

_CC = None


def load_fixes() -> dict[str, str]:
    """config/asr_fix.json 的固定错词纠正表：{"错": "对"}。

    模型对自家品牌词/成分词有几种稳定错法（比如"专利益申军"），
    换大模型也救不回来，用后处理定向替换最稳。每次现读，改完即生效。
    只放带上下文的短语，别放单字/常用词，避免误伤正常表达。
    """
    import json

    try:
        raw = json.loads(FIXES_PATH.read_text(encoding="utf-8"))
        pairs = raw.get("fixes") if isinstance(raw, dict) else raw
        if isinstance(pairs, dict):
            return {str(k).strip(): str(v).strip() for k, v in pairs.items()
                    if str(k).strip() and str(v).strip() and str(k) != str(v)}
        if isinstance(pairs, list):   # 也支持 [{"wrong":..,"right":..,"note":..}]
            out = {}
            for it in pairs:
                if isinstance(it, dict):
                    w, r = str(it.get("wrong") or "").strip(), str(it.get("right") or "").strip()
                    if w and r and w != r:
                        out[w] = r
            return out
    except Exception:
        pass
    return {}


def apply_fixes(text: str, fixes: dict[str, str] | None = None) -> str:
    """按错词表替换，长的错词先替换，避免短词把长词切碎。"""
    if not text:
        return text
    pairs = fixes if fixes is not None else load_fixes()
    for wrong in sorted(pairs, key=len, reverse=True):
        if wrong in text:
            text = text.replace(wrong, pairs[wrong])
    return text


def to_simplified(text: str) -> str:
    """whisper 中文经常吐繁体，统一转成简体再落盘（话术稿要能直接念）。"""
    global _CC
    if not text:
        return text
    try:
        if _CC is None:
            import opencc

            _CC = opencc.OpenCC("t2s")
        return _CC.convert(text)
    except Exception:
        return text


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


MODEL_FILES = ("config.json", "tokenizer.json", "vocabulary.txt", "model.bin")


def _remote_size(url: str, timeout: int = 20) -> int:
    import urllib.request

    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return int(r.headers.get("Content-Length") or 0)


def download_model(size: str, log=print, progress=None) -> Path | None:
    """从 hf-mirror 把指定模型拉成本地目录，边下边报百分比。

    国内直连 huggingface 基本不通，hf-mirror 实测可用；下完落成
    data/models/<size>-local，下次直接读本地，不再联网。
    """
    import os
    import shutil
    import urllib.request

    base = (os.environ.get("HF_ENDPOINT") or "https://hf-mirror.com").rstrip("/")
    repo = f"{base}/Systran/faster-whisper-{size}/resolve/main"
    dest = ROOT / "data" / "models" / f"{size}-local"
    dest.mkdir(parents=True, exist_ok=True)

    sizes: dict[str, int] = {}
    for f in MODEL_FILES:
        try:
            sizes[f] = _remote_size(f"{repo}/{f}?download=true")
        except Exception as e:
            log(f"[asr] 取 {f} 大小失败：{e}")
            return None
    total = sum(v for v in sizes.values() if v) or 1
    done = 0

    for f in MODEL_FILES:
        target = dest / f
        want = sizes.get(f) or 0
        if target.exists() and (want == 0 or target.stat().st_size == want):
            done += target.stat().st_size
            continue
        tmp = target.with_suffix(target.suffix + ".part")
        ok = False
        for attempt in range(3):
            try:
                req = urllib.request.Request(f"{repo}/{f}?download=true",
                                             headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as w:
                    while True:
                        chunk = r.read(1024 * 1024)
                        if not chunk:
                            break
                        w.write(chunk)
                        done += len(chunk)
                        if progress:
                            progress(int(min(99, done / total * 100)), "下载模型")
                ok = True
                break
            except Exception as e:
                log(f"[asr] 下载 {f} 失败（第 {attempt+1} 次）：{e}")
                if tmp.exists():
                    done -= tmp.stat().st_size
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
        if not ok:
            shutil.rmtree(dest, ignore_errors=True)
            return None
        tmp.replace(target)

    if progress:
        progress(99, "下载模型")
    log(f"[asr] 模型 {size} 已下好：{dest}")
    return dest


def load_model(cfg, log=print, progress=None):
    # 不再打包 PyAV（≈70MB）。faster_whisper.audio 顶层只 import av，解码函数在转写里已改用 ffmpeg，
    # 所以这里放一个空壳占位，满足它 import 即可。
    import types
    if "av" not in sys.modules:
        try:
            import av  # noqa: F401
        except Exception:
            sys.modules["av"] = types.ModuleType("av")
    from faster_whisper import WhisperModel

    device = cfg.transcribe_device
    if device == "auto":
        try:
            import ctranslate2

            device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:
            device = "cpu"
    compute = cfg.transcribe_compute if device == "cuda" else "int8"
    # int8 量化版优先（体积约为 fp16 一半）；没有再用老的本地 fp16 模型，最后才下载
    local = None
    for tag in (f"{cfg.transcribe_model}-int8", f"{cfg.transcribe_model}-local"):
        cand = ROOT / "data" / "models" / tag
        if (cand / "model.bin").exists():
            local = cand
            break
    if local is None:
        got = download_model(cfg.transcribe_model, log=log, progress=progress)
        if got:
            local = got
    src = str(local) if (local is not None and (local / "model.bin").exists()) else cfg.transcribe_model
    log(f"[asr] 模型={src} device={device} compute={compute}")
    import os as _os
    threads = max(4, min(8, _os.cpu_count() or 4))
    return WhisperModel(
        src,
        device=device,
        compute_type=compute,
        download_root=str(ROOT / "data" / "models"),
        cpu_threads=threads,
    )


def _ffmpeg() -> str:
    import shutil

    local = ROOT / "bin" / ("ffmpeg.exe" if __import__("os").name == "nt" else "ffmpeg")
    return str(local) if local.exists() else (shutil.which("ffmpeg") or "ffmpeg")


def _norm_wav(media: Path, out_dir: Path, log=print) -> Path:
    """先把媒体整轨解成 16k 单声道 wav 再喂模型。

    续录拼接出来的 m4a 在接缝处常有坏包，PyAV 直接读会在断点处停住，
    导致"15 分钟的音频只转出 8 分钟"。走 ffmpeg 命令行解码能扛过坏包，
    顺带把采样率统一，时间戳也更稳。
    """
    import subprocess
    import tempfile

    wav = Path(tempfile.gettempdir()) / f"asr_{media.stem}.wav"
    flags = subprocess.CREATE_NO_WINDOW if __import__("os").name == "nt" else 0
    cmd = [_ffmpeg(), "-y", "-v", "error", "-i", str(media),
           "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)]
    r = subprocess.run(cmd, capture_output=True, text=True, creationflags=flags)
    if r.returncode != 0 or not wav.exists():
        log(f"[asr] 转 wav 失败，直接用原文件：{r.stderr.strip()[:120]}")
        return media
    return wav


def _wav_to_array(wav: Path, media: Path, log=print):
    """用标准库读 16k 单声道 wav 成 float32 数组；失败就直接让 ffmpeg 输出 f32le。"""
    try:
        import wave
        import numpy as np

        with wave.open(str(wav), "rb") as w:
            if (w.getnchannels() == 1 and w.getsampwidth() == 2
                    and w.getframerate() == 16000):
                raw = w.readframes(w.getnframes())
                return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    except Exception:
        pass
    import subprocess
    import numpy as np
    flags = subprocess.CREATE_NO_WINDOW if __import__("os").name == "nt" else 0
    r = subprocess.run(
        [_ffmpeg(), "-v", "error", "-i", str(media), "-vn", "-ac", "1",
         "-ar", "16000", "-f", "f32le", "-"],
        capture_output=True, creationflags=flags,
    )
    if r.returncode == 0 and r.stdout:
        return np.frombuffer(r.stdout, dtype="<f4").copy()
    log("[asr] 音频解码失败，返回空结果")
    return np.zeros(16000, dtype=np.float32)


def decode_wav(wav: Path, log=print):
    """给盯播等直接持有 wav 的调用方：返回 16k 单声道 float32 数组，不走 PyAV。"""
    return _wav_to_array(wav, wav, log)


def transcribe(media: Path, out_dir: Path, cfg, model=None, log=print, progress=None) -> list[dict]:
    model = model or load_model(cfg, log, progress)
    out_dir.mkdir(parents=True, exist_ok=True)
    wav = _norm_wav(media, out_dir, log)
    audio = _wav_to_array(wav, media, log)
    if progress:
        progress(1, "转写")
    hot = load_hotwords() if getattr(cfg, "asr_hotwords", True) else []
    fixes = load_fixes()
    prompt = build_prompt(hot, style=bool(cfg.transcribe_prompt))
    if prompt:
        log(f"[asr] 热词提示 {len(hot)} 个")
    segments, info = model.transcribe(
        audio,
        language=cfg.language,
        vad_filter=True,
        # 句首多留 100ms：带货语速快，pad 太短会把每句第一个字吃掉
        vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 300},
        beam_size=5,
        condition_on_previous_text=False,
        initial_prompt=prompt,
    )
    log(f"[asr] 音频时长 {info.duration/60:.1f} 分钟，开始转写…")
    rows: list[dict] = []
    last_pct = -1
    total = max(float(getattr(info, "duration", 0) or 0), 1.0)
    for seg in segments:
        pct = int(min(99.0, float(seg.end) / total * 100))
        if progress and pct != last_pct:
            last_pct = pct
            progress(pct, "转写")
        text = apply_fixes(to_simplified(seg.text.strip()), fixes)
        if not text:
            continue
        # 过滤静音段幻觉：音量大但"没人说话"的回吐，通常是模型背提示词
        if getattr(seg, "no_speech_prob", 0) > 0.6 and getattr(seg, "avg_logprob", 0) < -0.8:
            log(f"[asr] 丢弃疑似幻觉段 {_fmt_short(seg.start)}: {text[:20]}")
            continue
        if getattr(seg, "avg_logprob", 0) < -1.2:
            log(f"[asr] 丢弃低置信度段 {_fmt_short(seg.start)}: {text[:20]}")
            continue
        rows.append({"start": float(seg.start), "end": float(seg.end), "text": text})
        if len(rows) % 50 == 0:
            log(f"[asr] 已转 {_fmt_short(seg.start)}（{len(rows)} 条）")

    srt = out_dir / "逐字稿.srt"
    with srt.open("w", encoding="utf-8") as f:
        for i, r in enumerate(rows, 1):
            f.write(f"{i}\n{_fmt(r['start'], True)} --> {_fmt(r['end'], True)}\n{r['text']}\n\n")

    txt = out_dir / "逐字稿.txt"
    txt.write_text(render_transcript(rows, media.stem), encoding="utf-8")

    seg_md = out_dir / "逐字稿_分段.md"
    seg_md.write_text(render_section_md(rows, media.stem), encoding="utf-8")

    if wav != media:
        try:
            wav.unlink()
        except Exception:
            pass
    log(f"[asr] 完成，{len(rows)} 条，见 {out_dir.name}/逐字稿.txt")
    return rows


def _join(a: str, b: str) -> str:
    """把两段话并成一句：中文之间补个逗号，已经有标点就直接接。"""
    if not a:
        return b
    if not b:
        return a
    tail = a[-1]
    head = b[0]
    if tail in "，。！？；：、,.!?;:…" or head in "，。！？；：、,.!?;:…":
        return a + b
    return a + "，" + b


def build_paragraphs(rows: list[dict], gap: float = 2.2, max_len: int = 280) -> list[str]:
    """按"停顿超过 2 秒 / 一段超过 280 字"合并成整段文字，方便直接读和念。"""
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
    """逐字稿.txt：整段文字，段与段之间空一行，不带时间戳。"""
    total = (float(rows[-1]["end"]) / 60) if rows else 0.0
    paras = build_paragraphs(rows)
    head = f"逐字稿 · {stem}"
    if total:
        head += f"　|　约 {total:.0f} 分钟　|　{len(paras)} 段"
    return head + "\n\n" + "\n\n".join(paras) + "\n"


def render_section_md(rows: list[dict], stem: str, section_min: int = 5) -> str:
    """逐字稿_分段.md：每 5 分钟一段，段落式文字，只在段头标区间。"""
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
