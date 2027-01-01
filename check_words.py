#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抖音直播违禁词离线检测器（第一步：只跑已有 srt / 音视频，不接线实时）。

用法：
    python check_words.py "D:\\抖音直播录制器\\某场\\逐字稿.srt"
    python check_words.py "D:\\...\\20261202_201120.m4a" --dict config/words.json
    python check_words.py "D:\\...\\逐字稿.srt" --json out.json
    python check_words.py --selftest

设计：
    四层匹配  ①精确词 ②拼音（谐音）③正则（带变量）④上下文排除（allow/exclude/negate）
    三级分流  红=绝对化/医疗功效/虚假承诺  黄=价格/诱导库存  灰=谐音/模糊/疑似（只落日志）
    去重      同一句 60 秒内不重复报
    词库      外置 config/words.json，改完存盘即生效

实时版（第二步）直接 import 本文件的 Checker / scan_rows 即可，匹配逻辑不用重写。
"""
from __future__ import annotations

import argparse
import bisect
import json
import re
import sys
from dataclasses import dataclass, asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_DICT = ROOT / "config" / "words.json"

LEVEL_ORDER = {"red": 0, "yellow": 1, "gray": 2}
LEVEL_CN = {"red": "红", "yellow": "黄", "gray": "灰"}
LEVEL_DESC = {"red": "桌面通知 + 页面红条", "yellow": "页面黄条", "gray": "只写日志，不提醒"}
SRT_TIME = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")
CN_CHAR = re.compile(r"[\u4e00-\u9fff]")


# --------------------------------------------------------------------------- 数据


@dataclass
class Row:
    start: float
    end: float
    text: str


@dataclass
class Hit:
    time: float
    level: str
    word: str
    confidence: float
    row: int
    rule: str
    layer: str
    note: str
    before: str
    after: str
    cooldown: float = 60.0
    pos: int = 0

    @property
    def time_text(self) -> str:
        t = max(0.0, float(self.time))
        m, s = divmod(int(t), 60)
        h, m = divmod(m, 60)
        return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

    @property
    def context(self) -> str:
        return f"{self.before}【{self.word}】{self.after}"


# --------------------------------------------------------------------------- 读入


def parse_srt(path: Path) -> list[Row]:
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    rows: list[Row] = []
    for block in re.split(r"\r?\n\s*\r?\n", raw.strip()):
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        m = None
        idx = 0
        for i, ln in enumerate(lines):
            m = SRT_TIME.search(ln)
            if m:
                idx = i
                break
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
        end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
        text = " ".join(lines[idx + 1:]).strip()
        if text:
            rows.append(Row(start=start, end=end, text=text))
    return rows


def read_media(path: Path) -> list[Row]:
    """mp4/m4a/wav 走现有转写链路（模型、VAD、幻觉过滤都不改）。"""
    import tempfile

    from recorder import config as cfgmod
    from recorder import transcribe as tr

    cfg = cfgmod.load()
    with tempfile.TemporaryDirectory(prefix="check_words_") as td:
        rows = tr.transcribe(path, Path(td), cfg, log=lambda s: print(s, file=sys.stderr))
    return [Row(start=float(r["start"]), end=float(r["end"]), text=str(r["text"])) for r in rows]


def load_rows(path: Path) -> list[Row]:
    if path.is_dir():
        cand = path / "逐字稿.srt"
        if cand.exists():
            path = cand
        else:
            srts = sorted(path.glob("*.srt"))
            if not srts:
                raise FileNotFoundError(f"目录里没有 srt：{path}")
            path = srts[0]
    if path.suffix.lower() == ".srt":
        return parse_srt(path)
    if path.suffix.lower() in {".mp4", ".m4a", ".wav", ".mkv", ".flv", ".ts", ".aac", ".mp3"}:
        return read_media(path)
    raise SystemExit(f"不支持的文件：{path}（给 .srt 或音视频）")


# --------------------------------------------------------------------------- 拼音


_READ_CACHE: dict[str, frozenset[str]] = {}


def _readings(ch: str) -> frozenset[str]:
    """只取最常用读音。

    用 heteronym=True 会带来大量假阳性：堆(zui) + 的(di) 会拼成"最低"。
    谐音规避用的是口语最常用读音，取单一读音足够，误报少一个数量级。
    """
    got = _READ_CACHE.get(ch)
    if got is not None:
        return got
    try:
        from pypinyin import Style, pinyin

        vals = pinyin(ch, style=Style.NORMAL, heteronym=False, errors="ignore")[0] or []
        got = frozenset(v.lower() for v in vals if v)
    except Exception:
        got = frozenset()
    _READ_CACHE[ch] = got
    return got


def _pinyin_tokens(text: str) -> list[tuple[int, frozenset[str]]]:
    out: list[tuple[int, frozenset[str]]] = []
    for i, ch in enumerate(text):
        if CN_CHAR.match(ch):
            r = _readings(ch)
            if r:
                out.append((i, r))
    return out


# --------------------------------------------------------------------------- 匹配


def _norm_sentence(text: str) -> str:
    return re.sub(r"[\s，。！？；：、,.!?;:…—\-~()（）【】「」\"'“”‘’]+", "", text)


class Checker:
    def __init__(self, dict_path: Path | str = DEFAULT_DICT):
        self.dict_path = Path(dict_path)
        data = json.loads(self.dict_path.read_text(encoding="utf-8"))
        self.data = data
        self.allow = [re.compile(p) for p in data.get("allow") or []]
        self.entries: list[dict] = []
        for raw in data.get("entries") or []:
            e = dict(raw)
            e.setdefault("id", e.get("word") or e.get("pattern"))
            e.setdefault("level", "gray")
            e.setdefault("note", "")
            if e["level"] not in LEVEL_ORDER:
                raise ValueError(f"词条 {e['id']} 的 level 不合法：{e['level']}")
            if e.get("type") == "regex":
                e["_re"] = re.compile(e["pattern"])
            elif e.get("type") not in ("exact", "pinyin"):
                raise ValueError(f"词条 {e['id']} 的 type 不合法：{e.get('type')}")
            e["_ex"] = [re.compile(p) for p in e.get("exclude") or []]
            self.entries.append(e)
        self.consistency = data.get("consistency") or []

    # -- 工具 ---------------------------------------------------------------

    @staticmethod
    def _spans(patterns, text: str) -> list[tuple[int, int]]:
        out = []
        for p in patterns:
            for m in p.finditer(text):
                if m.end() > m.start():
                    out.append((m.start(), m.end()))
        return out

    @staticmethod
    def _covered(s: int, e: int, spans: list[tuple[int, int]]) -> bool:
        for cs, ce in spans:
            if cs <= s and e <= ce:
                return True
        return False

    @staticmethod
    def _negated(text: str, s: int) -> bool:
        return any(ch in "不非无没未别勿" for ch in text[max(0, s - 4):s])

    def _row_at(self, pos: int, starts: list[int]) -> int:
        return max(0, bisect.bisect_right(starts, pos) - 1)

    @staticmethod
    def _ctx(text: str, s: int, e: int, width: int = 10) -> tuple[str, str]:
        before = text[max(0, s - width):s].replace("\n", " ")
        after = text[e:e + width].replace("\n", " ")
        if s - width > 0:
            before = "…" + before
        if e + width < len(text):
            after = after + "…"
        return before, after

    # -- 主流程 -------------------------------------------------------------

    def scan(self, rows: list[Row]) -> list[Hit]:
        if not rows:
            return []
        parts: list[str] = []
        bounds: list[tuple[int, int]] = []
        pos = 0
        for i, r in enumerate(rows):
            if i:
                parts.append("\n")
                pos += 1
            parts.append(r.text)
            bounds.append((pos, pos + len(r.text)))
            pos += len(r.text)
        text = "".join(parts)
        starts = [b[0] for b in bounds]
        allow_spans = self._spans(self.allow, text)
        hits: list[Hit] = []

        for e in self.entries:
            ex_spans = self._spans(e["_ex"], text) + allow_spans
            layer = e["type"]
            level = e["level"]
            base_conf = float(e.get("confidence") or {"exact": 0.95, "regex": 0.9, "pinyin": 0.6}[layer])

            if layer == "exact":
                word = e["word"]
                start = 0
                while True:
                    s = text.find(word, start)
                    if s < 0:
                        break
                    end = s + len(word)
                    start = s + 1
                    if self._covered(s, end, ex_spans):
                        continue
                    if e.get("negate") and self._negated(text, s):
                        continue
                    hits.append(self._hit(text, s, end, level, base_conf, starts, rows, e, "exact"))

            elif layer == "regex":
                for m in e["_re"].finditer(text):
                    s, end = m.span()
                    if end <= s:
                        continue
                    if self._covered(s, end, ex_spans):
                        continue
                    if e.get("negate") and self._negated(text, s):
                        continue
                    hits.append(self._hit(text, s, end, level, base_conf, starts, rows, e, "regex"))

            else:  # pinyin
                word = e["word"]
                target = [_readings(ch) for ch in word]
                if any(not t for t in target):
                    continue
                toks = _pinyin_tokens(text)
                n = len(target)
                for i in range(len(toks) - n + 1):
                    if any(not (toks[i + j][1] & target[j]) for j in range(n)):
                        continue
                    s = toks[i][0]
                    end = toks[i + n - 1][0] + 1
                    surface = text[s:end]
                    if surface.replace(" ", "") == word:
                        continue  # 原字由精确/正则层负责，拼音层只抓谐音
                    if self._covered(s, end, ex_spans):
                        continue
                    hits.append(self._hit(text, s, end, level, base_conf, starts, rows, e, "pinyin"))

        hits.extend(self._consistency(text, starts, rows))
        return self._dedupe(hits, rows)

    def _hit(self, text, s, e, level, conf, starts, rows, entry, layer) -> Hit:
        ri = self._row_at(s, starts)
        before, after = self._ctx(text, s, e)
        return Hit(
            time=rows[ri].start,
            level=level,
            word=text[s:e].replace("\n", " "),
            confidence=conf,
            row=ri,
            rule=str(entry.get("id")),
            layer=layer,
            note=str(entry.get("note") or ""),
            before=before,
            after=after,
            cooldown=float(entry.get("cooldown") or 60.0),
            pos=s,
        )

    def _consistency(self, text: str, starts: list[int], rows: list[Row]) -> list[Hit]:
        out: list[Hit] = []
        for cfg in self.consistency:
            rx = re.compile(cfg["pattern"])
            window = int(cfg.get("window") or 80)
            topic = cfg.get("topic") or []
            occ: list[tuple[str, int, int]] = []
            for m in rx.finditer(text):
                if m.group(1) and m.group(2):
                    val = f"{m.group(1)}-{m.group(2)}"
                else:
                    val = m.group(3)
                if not val:
                    continue
                around = text[max(0, m.start() - window):m.end() + window]
                if topic and not any(t in around for t in topic):
                    continue
                occ.append((val, m.start(), m.end()))
            values = sorted({v for v, _, _ in occ})
            if len(values) < 2:
                continue
            note = f"{cfg.get('note') or ''}：{' / '.join(v + '%' for v in values)}"
            # 口径冲突只在每个数值第一次出现的位置报一次，避免同一条口播反复刷屏
            seen: set[str] = set()
            for val, s, e in occ:
                if val in seen:
                    continue
                seen.add(val)
                ri = self._row_at(s, starts)
                before, after = self._ctx(text, s, e)
                out.append(Hit(
                    time=rows[ri].start, level=str(cfg.get("level") or "gray"),
                    word=text[s:e].replace("\n", " "), confidence=0.8, row=ri,
                    rule=str(cfg.get("id") or cfg.get("name")), layer="consistency",
                    note=note, before=before, after=after, cooldown=10 ** 9, pos=s,
                ))
        return out

    @staticmethod
    def _dedupe(hits: list[Hit], rows: list[Row]) -> list[Hit]:
        """同一句同一规则 60 秒内只留一条；顺带把同位置同等级的重叠命中合并。"""
        hits.sort(key=lambda h: (h.time, LEVEL_ORDER.get(h.level, 9), h.pos))
        kept: list[Hit] = []
        last: dict[tuple[str, str], float] = {}
        for h in hits:
            sentence = _norm_sentence(rows[h.row].text)
            # 红/黄按"同一句"去重；灰级只写日志，按规则冷却，避免同一段口播刷几十行
            if h.layer == "consistency":
                key = (h.rule, h.word)      # 口径冲突每个数值各留一条
            elif h.level != "gray":
                key = (h.rule, sentence)
            else:
                key = (h.rule, "")
            prev = last.get(key)
            if prev is not None and 0 <= h.time - prev < h.cooldown:
                continue
            last[key] = h.time
            kept.append(h)
        return kept


def scan_rows(rows: list[Row], dict_path: Path | str = DEFAULT_DICT) -> list[Hit]:
    """实时版直接调用这个：传最新切片转出的 rows，拿回命中列表。"""
    return Checker(dict_path).scan(rows)


# --------------------------------------------------------------------------- 输出


def render(hits: list[Hit], rows: list[Row], src: Path, checker: Checker) -> str:
    mins = (rows[-1].end / 60) if rows else 0.0
    counts = {k: sum(1 for h in hits if h.level == k) for k in LEVEL_ORDER}
    lines = [
        f"检测文件：{src}",
        f"词库：{checker.dict_path}  规则 {len(checker.entries)} 条"
        f"（红 {sum(1 for e in checker.entries if e['level']=='red')}"
        f" / 黄 {sum(1 for e in checker.entries if e['level']=='yellow')}"
        f" / 灰 {sum(1 for e in checker.entries if e['level']=='gray')}）",
        f"语料：{len(rows)} 句 / {mins:.1f} 分钟",
        "",
        f"汇总：红 {counts['red']} · 黄 {counts['yellow']} · 灰 {counts['gray']}"
        f"（60 秒内重复已抑制）",
        "",
    ]
    for lv in ("red", "yellow", "gray"):
        group = [h for h in hits if h.level == lv]
        lines.append(f"【{LEVEL_CN[lv]}级｜{LEVEL_DESC[lv]}】{len(group)} 条")
        if not group:
            lines.append("  （无）")
        for h in group:
            tag = "口径" if h.layer == "consistency" else h.layer
            lines.append(f"  {h.time_text}  {LEVEL_CN[lv]}  {h.word}   conf {h.confidence:.2f}   [{tag}] {h.note}")
            lines.append(f"      {h.context}")
        lines.append("")
    if counts["red"] or counts["yellow"]:
        lines.append("—— 会真正弹提醒的（红/黄）——")
        for h in hits:
            if h.level in ("red", "yellow"):
                lines.append(f"  {h.time_text}  {LEVEL_CN[h.level]}  {h.word}  conf {h.confidence:.2f}")
    else:
        lines.append("—— 会真正弹提醒的（红/黄）：0 条 ——")
    return "\n".join(lines)


def to_json(hits: list[Hit], rows: list[Row], src: Path, checker: Checker) -> dict:
    return {
        "source": str(src),
        "dict": str(checker.dict_path),
        "rows": len(rows),
        "minutes": round((rows[-1].end / 60) if rows else 0.0, 2),
        "stats": {k: sum(1 for h in hits if h.level == k) for k in LEVEL_ORDER},
        "hits": [
            {
                **asdict(h),
                "time_text": h.time_text,
                "context": h.context,
                "level_cn": LEVEL_CN[h.level],
            }
            for h in hits
        ],
    }


# --------------------------------------------------------------------------- 自测


SELFTEST = [
    # 文本, 期望命中的等级（None = 一条都不许有）
    ("这个是我们全网最低的价格，别家做不到", "yellow"),
    ("醉好用的蛋白粉就是这一款", "gray"),
    ("这个坠好用了，闭眼入", "gray"),
    ("最后3单，拍完直接下架", "yellow"),
    ("这个能治疗糖尿病，还能降血糖", "red"),
    ("百分百有效，无效退款", "red"),
    ("最多能拍5单，别多拍", None),
    ("最近很多人来问", None),
    ("最后一天活动，明天恢复原价", None),
    ("最少要拍3包才划算", None),
    ("最好放冰箱冷藏，口感更好", None),
    ("第一次来直播间的姐妹们", None),
    ("我们家是唯一一家拿到认证的", "red"),
    ("仅剩2件，手慢无", "yellow"),
]


def selftest() -> int:
    checker = Checker(DEFAULT_DICT)
    rows = [Row(start=i * 5.0, end=i * 5.0 + 4.0, text=t) for i, (t, _) in enumerate(SELFTEST)]
    hits = checker.scan(rows)
    ok = True
    print(f"自测：{len(SELFTEST)} 句，命中 {len(hits)} 条")
    for i, (text, want) in enumerate(SELFTEST):
        got = [h for h in hits if h.row == i]
        levels = {h.level for h in got}
        if want is None:
            good = not got
        else:
            good = want in levels
        ok = ok and good
        mark = "PASS" if good else "FAIL"
        detail = "、".join(f"{LEVEL_CN[h.level]}:{h.word}({h.confidence:.2f})" for h in got) or "无命中"
        print(f"  [{mark}] {text}  ->  {detail}")
    print("结果：" + ("全部通过" if ok else "有用例未通过，先调词库/规则"))
    return 0 if ok else 1


# --------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="抖音直播违禁词离线检测器")
    ap.add_argument("input", nargs="?", help="srt / mp4 / m4a / wav，或整场目录（自动找逐字稿.srt）")
    ap.add_argument("--dict", dest="dict_path", default=str(DEFAULT_DICT), help="词库 json，默认 config/words.json")
    ap.add_argument("--json", dest="json_path", default="", help="把命中清单另存为 json")
    ap.add_argument("--level", choices=["red", "yellow", "gray"], default="", help="只看某一级")
    ap.add_argument("--selftest", action="store_true", help="跑内置用例，验证四层匹配与四个不误报词")
    args = ap.parse_args(argv)

    if args.selftest:
        return selftest()
    if not args.input:
        ap.print_help()
        return 2

    src = Path(args.input)
    if not src.exists():
        print(f"文件不存在：{src}", file=sys.stderr)
        return 2
    checker = Checker(args.dict_path)
    rows = load_rows(src)
    if not rows:
        print("没有读到任何字幕/转写内容", file=sys.stderr)
        return 2

    hits = checker.scan(rows)
    if args.level:
        hits = [h for h in hits if h.level == args.level]
        hits.sort(key=lambda h: h.time)

    print(render(hits, rows, src, checker))
    if args.json_path:
        out = Path(args.json_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(to_json(hits, rows, src, checker), ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
