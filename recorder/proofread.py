"""转写后审校：先质检判断，再分级优化。

流程：ASR 逐字稿 → 按行编号交给豆包（火山方舟 Chat API）→
      模型先判断这一批文本通不通顺、有没有逻辑问题，再逐行给"只纠正语音识别错误"的修改 →
      本地按规则复核（置信度、改动幅度、相似度）→ 高置信直接写进校订版，低置信只作建议留给人看。

原则：宁可漏改，不可错改。模型说"不用改"就真的不动；所有改动都有记录，原始逐字稿保留不覆盖。
API Key / 模型名 / 开关都在 config/anchors.yaml 的 defaults 里（设置页可改）。
"""
from __future__ import annotations

import difflib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent.parent

DEFAULT_URL = "https://ark.cn-beijing.volces.com/api/v3/chat/completions"
DEFAULT_MODEL = "doubao-seed-2-1-lite-260915"
DEFAULT_MIN_CONF = 0.75
CHUNK_CHARS = 1200      # 每次请求大约送多少字，太长模型容易漏行、输出被截断
CHUNK_MAX_LINES = 60
TIMEOUT = 120

SYSTEM_PROMPT = """你是抖音直播带货逐字稿的校对员。输入是按行编号的语音识别（ASR）原始转写，口语化、有错别字、缺标点是正常的。

你的工作分两步：
1）先整体判断：这一批文本通不通顺、合不合逻辑。有读不通、前后矛盾、明显离谱的地方，记到 logic_notes（只记"改字解决不了"的内容层面问题，比如半句话被截断、语句跳转、意思自相矛盾）。
2）再做纠错：只纠正"语音识别造成的错误"，逐行给出改后的整行文本。允许的修改只有：
   - 同音/近音错别字（例如"专利益申军"→"专利益生菌"、"胆固纯"→"胆固醇"）
   - 明显的漏字、多字、重复口吃（"这个这个"→"这个"）
   - 断句和标点
   - 数字写法统一（在意思明确时，"百分之九十"→"90%"）
禁止：改写、润色、缩写、扩写、把口语改成书面语、补充原文没有的信息、调整语序、删掉语气词以外的任何词。
铁律：不确定就不要改；一句话读得通就当作是对的，不要出现在 edits 里；宁可漏改，不可错改。
edits 里的 id 必须是输入里的行号，fixed 是这一行改好后的完整文本（不带行号）。

只输出一个 JSON 对象，不要任何解释：
{"verdict":"pass 或 edited","logic_notes":["..."],"edits":[{"id":行号,"fixed":"改后整行","kind":"同音错字|漏字多字|标点断句|重复口误|数字规范","confidence":0.0到1.0,"reason":"一句话理由"}]}
整批都没问题时：{"verdict":"pass","logic_notes":[],"edits":[]}"""


# ---------- 配置 ----------

def enabled(cfg) -> bool:
    return bool(getattr(cfg, "proofread_enabled", True) and str(getattr(cfg, "ark_api_key", "") or "").strip())


def api_url(cfg) -> str:
    u = str(getattr(cfg, "ark_base_url", "") or "").strip()
    return u or DEFAULT_URL


def api_model(cfg) -> str:
    return str(getattr(cfg, "ark_model", "") or "").strip() or DEFAULT_MODEL


# ---------- 本地复核（"判断之后"的闸门） ----------

def judge_change(orig: str, fixed: str, conf: float, min_conf: float = DEFAULT_MIN_CONF) -> tuple[bool, str]:
    """模型给了一条改动，本地再判断一次值不值得采用。返回 (是否采用, 原因)。"""
    orig = (orig or "").strip()
    fixed = (fixed or "").strip()
    if not orig or not fixed:
        return False, "空文本"
    if orig == fixed:
        return False, "没有改动"
    try:
        conf = float(conf)
    except Exception:
        conf = 0.0
    if conf < min_conf:
        return False, f"置信度 {conf:.2f} 低于 {min_conf:.2f}"
    lo, hi = 0.72, 1.45
    ratio = len(fixed) / max(len(orig), 1)
    if not (lo <= ratio <= hi):
        return False, f"长度变化过大（{len(orig)}→{len(fixed)} 字）"
    sim = difflib.SequenceMatcher(None, orig, fixed).ratio()
    if sim < 0.55:
        return False, f"改动太大（相似度 {sim:.2f}），像重写不像纠错"
    # 去标点后再看真改了多少字：只加标点放行；真改字超过四成就不自动采信（那更像改写而非纠错）
    strip_p = lambda s: re.sub(r"[\s，。！？、；：,.!?;:\"“”‘’…—\-]", "", s)
    plain_o, plain_f = strip_p(orig), strip_p(fixed)
    if not plain_f:
        return False, "改完成空"
    if plain_o != plain_f:
        sm = difflib.SequenceMatcher(None, plain_o, plain_f)
        changed = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")
        frac = changed / max(len(plain_o), 1)
        if frac > 0.34:
            return False, f"改字比例 {frac:.0%} 过高，像重写，留人工确认"
        if frac > 0.2 and conf < 0.9:
            return False, f"改字 {frac:.0%} 且置信度只有 {conf:.2f}，留人工确认"
    return True, ""


# ---------- 调模型 ----------

def _post(url: str, key: str, payload: dict, timeout: int = TIMEOUT) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}",
                 "User-Agent": "douyin-recorder/proofread"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            msg = e.read().decode("utf-8", "ignore")[:300]
        except Exception:
            msg = ""
        raise RuntimeError(f"HTTP {e.code}: {msg}") from None


def _parse_json(text: str) -> dict | None:
    text = (text or "").strip()
    if not text:
        return None
    text = re.sub(r"^```(?:json)?\s*|```\s*$", "", text.strip())
    try:
        return json.loads(text)
    except Exception:
        pass
    a, b = text.find("{"), text.rfind("}")
    if a >= 0 and b > a:
        try:
            return json.loads(text[a:b + 1])
        except Exception:
            pass
    return None


def _ask(cfg, lines: list[tuple[int, str]], hot: list[str], fixes: dict[str, str]) -> tuple[dict | None, str]:
    """一次请求：返回 (解析后的 JSON, 错误信息)。"""
    parts = []
    if hot:
        parts.append("【热词/术语（优先往这些词上靠）】" + "、".join(hot[:60]))
    if fixes:
        parts.append("【已知错词对照】" + "；".join(f"{k}→{v}" for k, v in list(fixes.items())[:40]))
    parts.append("【逐行文本】")
    parts.extend(f"[{i}] {t}" for i, t in lines)
    content = "\n".join(parts)

    payload = {
        "model": api_model(cfg),
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ],
        "temperature": 0.1,
        "max_tokens": 4096,
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
    }
    last_err = ""
    for attempt in range(2):
        try:
            resp = _post(api_url(cfg), str(cfg.ark_api_key).strip(), payload)
            choices = resp.get("choices") or []
            if not choices:
                last_err = "响应里没有 choices"
            else:
                msg = choices[0].get("message") or {}
                data = _parse_json(str(msg.get("content") or ""))
                if isinstance(data, dict):
                    return data, ""
                last_err = "模型输出不是合法 JSON"
        except Exception as e:
            last_err = str(e) or repr(e)
        if attempt == 0:
            time.sleep(2)
    return None, last_err


# ---------- 主流程 ----------

def _chunks(rows: list[dict]) -> list[list[int]]:
    out, cur, size = [], [], 0
    for i, r in enumerate(rows):
        t = str(r.get("text") or "")
        if cur and (size + len(t) > CHUNK_CHARS or len(cur) >= CHUNK_MAX_LINES):
            out.append(cur)
            cur, size = [], 0
        cur.append(i)
        size += len(t) + 8
    if cur:
        out.append(cur)
    return out


def _fmt_ts(t: float) -> str:
    m, s = divmod(int(t), 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _write_srt(rows: list[dict], path: Path):
    def f(t: float) -> str:
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    with path.open("w", encoding="utf-8") as fp:
        for i, r in enumerate(rows, 1):
            fp.write(f"{i}\n{f(float(r.get('start') or 0))} --> {f(float(r.get('end') or 0))}\n{r.get('text', '')}\n\n")


def run(rows: list[dict], out_dir: Path, cfg, log=print, progress=None, min_conf: float | None = None) -> dict:
    """对 rows（就地改 text）跑一遍审校，结果文件写到 out_dir。"""
    if not enabled(cfg):
        return {"ok": False, "msg": "未开启转写审校或没填豆包 API Key"}
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    mc = float(getattr(cfg, "proofread_min_conf", DEFAULT_MIN_CONF) or DEFAULT_MIN_CONF) if min_conf is None else min_conf

    from recorder import transcribe as tr
    hot = tr.load_hotwords() if getattr(cfg, "asr_hotwords", True) else []
    fixes = tr.load_fixes()

    chunks = _chunks(rows)
    applied: list[dict] = []
    suggested: list[dict] = []
    logic_notes: list[str] = []
    failed = 0
    errors: list[str] = []
    verdicts = {"pass": 0, "edited": 0}

    for ci, idxs in enumerate(chunks):
        if progress:
            try:
                progress(int(ci / max(len(chunks), 1) * 100), "审校")
            except Exception:
                pass
        lines = [(i, str(rows[i].get("text") or "")) for i in idxs]
        data, err = _ask(cfg, lines, hot, fixes)
        if data is None:
            failed += 1
            errors.append(f"第 {ci + 1} 批：{err}")
            log(f"[proof] 第 {ci + 1}/{len(chunks)} 批失败：{err}")
            continue
        v = str(data.get("verdict") or "").lower()
        verdicts["edited" if v == "edited" else "pass"] += 1
        for note in data.get("logic_notes") or []:
            note = str(note).strip()
            if note and note not in logic_notes:
                logic_notes.append(note)
        id_set = set(idxs)
        for ed in data.get("edits") or []:
            if not isinstance(ed, dict):
                continue
            try:
                i = int(ed.get("id"))
            except Exception:
                continue
            if i not in id_set:
                continue
            orig = str(rows[i].get("text") or "").strip()
            fixed = str(ed.get("fixed") or "").strip()
            try:
                conf = float(ed.get("confidence") or 0)
            except Exception:
                conf = 0.0
            rec = {
                "id": i, "start": float(rows[i].get("start") or 0),
                "orig": orig, "fixed": fixed,
                "kind": str(ed.get("kind") or "").strip() or "其他",
                "confidence": round(conf, 2),
                "reason": str(ed.get("reason") or "").strip(),
            }
            ok, why = judge_change(orig, fixed, conf, mc)
            if ok:
                rows[i]["text"] = fixed
                rec["status"] = "applied"
                applied.append(rec)
            else:
                rec["status"] = "suggested"
                rec["rejected_reason"] = why
                suggested.append(rec)

    # 结果文件
    stem = out_dir.name
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    (out_dir / "逐字稿_校订.srt").parent.mkdir(parents=True, exist_ok=True)
    _write_srt(rows, out_dir / "逐字稿_校订.srt")
    paras = tr.build_paragraphs(rows)
    total_min = (float(rows[-1].get("end") or 0) / 60) if rows else 0.0
    head = f"逐字稿（校订版）· {stem}　|　约 {total_min:.0f} 分钟　|　{len(paras)} 段　|　校订 {len(applied)} 处"
    (out_dir / "逐字稿_校订.txt").write_text(head + "\n\n" + "\n\n".join(paras) + "\n", encoding="utf-8")

    result = {
        "ok": True, "time": stamp, "model": api_model(cfg),
        "chunks": len(chunks), "failed_chunks": failed, "errors": errors,
        "verdicts": verdicts, "applied": applied, "suggested": suggested,
        "logic_notes": logic_notes, "min_conf": mc,
    }
    (out_dir / "校订结果.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "校订记录.md").write_text(_render_report(result, stem), encoding="utf-8")

    msg = f"校订 {len(applied)} 处" + (f"，待确认建议 {len(suggested)} 条" if suggested else "") + \
          (f"，{failed} 批失败" if failed else "")
    log(f"[proof] {msg}")
    return {**result, "msg": msg}


def _render_report(res: dict, stem: str) -> str:
    L = [f"# 转写校订记录 · {stem}", ""]
    L.append(f"- 时间：{res['time']}　模型：{res['model']}")
    L.append(f"- 分批：{res['chunks']} 批（失败 {res['failed_chunks']} 批）　通过不改 {res['verdicts']['pass']} 批 / 有改动 {res['verdicts']['edited']} 批")
    L.append(f"- 结果：自动采用 **{len(res['applied'])}** 处，待人工确认 {len(res['suggested'])} 条（置信度门槛 {res['min_conf']}）")
    L.append("")
    L.append("> 原则：只纠语音识别错误，不改意思不润色；原始逐字稿保留不动，校订版另存为 `逐字稿_校订.txt` / `逐字稿_校订.srt`。")
    if res["applied"]:
        L += ["", "## 已采用", "", "| 时间 | 类型 | 原文 | 改为 | 置信度 | 理由 |", "|---|---|---|---|---|---|"]
        for c in res["applied"]:
            L.append(f"| {_fmt_ts(c['start'])} | {c['kind']} | {c['orig']} | {c['fixed']} | {c['confidence']:.2f} | {c['reason']} |")
    if res["suggested"]:
        L += ["", "## 待人工确认（没自动改，原文保留）", "", "| 时间 | 类型 | 原文 | 建议改为 | 置信度 | 没自动采用的原因 |", "|---|---|---|---|---|---|"]
        for c in res["suggested"]:
            L.append(f"| {_fmt_ts(c['start'])} | {c['kind']} | {c['orig']} | {c['fixed']} | {c['confidence']:.2f} | {c.get('rejected_reason', '')} |")
    if res["logic_notes"]:
        L += ["", "## 内容层面的问题（改字解决不了，需人工看）", ""]
        for n in res["logic_notes"]:
            L.append(f"- {n}")
    if res["errors"]:
        L += ["", "## 失败的批次", ""]
        for e in res["errors"]:
            L.append(f"- {e}")
    return "\n".join(L).rstrip() + "\n"


# ---------- 从已有 srt 读回（给"只跑审校"按钮用） ----------

_TS = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")


def parse_srt(path: Path) -> list[dict]:
    text = Path(path).read_text(encoding="utf-8", errors="ignore").replace("\r\n", "\n")
    rows: list[dict] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.strip().split("\n")
        if len(lines) < 3:
            continue
        m = _TS.match(lines[1].strip())
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
        end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
        body = "\n".join(lines[2:]).strip()
        if body:
            rows.append({"start": start, "end": end, "text": body})
    return rows