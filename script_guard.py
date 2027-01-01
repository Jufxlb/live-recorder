#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""话术执行判断：按人工标记的一轮，截取这一轮的转写，做卖点覆盖和节奏复盘。

设计原则：
- 轮次边界由页面「开始本轮 / 结束本轮」决定，不猜；
- 只读 Guard 的整段转写，不改违禁词链路；
- 卖点用「关键词 + 同义说法 + 字面相似度」判断，结果写“未检出”，
  并在报告里附转写证据，允许运营人工纠正。
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path

if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent

PUNCT = re.compile(r"[\s，。！？、；：,.!?;:（）()【】\[\]“”\"'‘’…—\-]+")
SENT_SPLIT = re.compile(r"(?<=[。！？!?；;])")


def norm(s: str) -> str:
    return PUNCT.sub("", (s or "").lower())


def _lcs_len(a: str, b: str) -> int:
    """最长公共子串长度；话术卖点短，直接 DP 足够。"""
    if not a or not b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = [0] * (len(b) + 1)
    best = 0
    for ca in a:
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            if ca == cb:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def _score_point(point: str, aliases: list[str], sentence: str) -> float:
    """返回 0–1；以字二元组重合为主，避免只对上一半就误判。"""
    b = norm(sentence)
    if not b:
        return 0.0
    best = 0.0
    for cand in [point] + list(aliases or []):
        a = norm(cand)
        if len(a) < 2:
            continue
        if a in b:
            return 1.0
        if len(a) <= 3:
            continue
        ga = {a[i:i + 2] for i in range(len(a) - 1)}
        gb = {b[i:i + 2] for i in range(len(b) - 1)}
        jac = len(ga & gb) / max(1, len(ga))
        l = _lcs_len(a, b)
        ratio = SequenceMatcher(None, a, b).ratio()
        # 只说到“乳糖不耐”不能算讲完“乳糖不耐受也能喝”；
        # 要求二元组重合度过半，再看连续片段和整体相似度。
        score = max(jac, ratio * 0.8)
        if l < min(5, max(2, len(a) // 2)):
            score = min(score, 0.3)
        if jac < 0.55:
            score = min(score, 0.5)
        if score > best:
            best = score
    return best


def _fmt_clock(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(ts)) if ts else ""


class ScriptGuard:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else ROOT / "logs" / "script"
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.doc: dict | None = None
        self.active: dict | None = None
        self.reports: list[dict] = []
        self.next_idx = 0
        self._load()

    # ---------- 持久化 ----------
    def _doc_path(self) -> Path:
        return self.root / "current.json"

    def _reports_path(self) -> Path:
        return self.root / "reports.jsonl"

    def _load(self) -> None:
        try:
            d = json.loads(self._doc_path().read_text(encoding="utf-8"))
            self.doc = self._clean_doc(d)
        except Exception:
            self.doc = None
        try:
            lines = self._reports_path().read_text(encoding="utf-8").splitlines()
            self.reports = [json.loads(x) for x in lines[-30:] if x.strip()]
            self.reports.reverse()
        except Exception:
            self.reports = []

    def _save_doc(self) -> None:
        self._doc_path().write_text(json.dumps(self.doc, ensure_ascii=False, indent=2),
                                    encoding="utf-8")

    # ---------- 话术解析 ----------
    @staticmethod
    def _clean_doc(raw: dict | None) -> dict | None:
        if not isinstance(raw, dict):
            return None
        rounds = []
        for i, r in enumerate(raw.get("rounds") or []):
            points = []
            for p in r.get("points") or []:
                if isinstance(p, str):
                    p = {"text": p, "aliases": []}
                text = str(p.get("text", "")).strip()
                if not text:
                    continue
                aliases = p.get("aliases") or []
                if isinstance(aliases, str):
                    aliases = re.split(r"[|｜]", aliases)
                aliases = [str(x).strip() for x in aliases if str(x).strip()]
                points.append({"text": text, "aliases": aliases})
            if not points:
                continue
            mn = int(r.get("target_min") or 0)
            mx = int(r.get("target_max") or 0)
            if mn and mx and mx < mn:
                mn, mx = mx, mn
            rounds.append({
                "title": str(r.get("title") or f"第{i + 1}轮").strip(),
                "target_min": max(0, mn),
                "target_max": max(0, mx),
                "points": points,
            })
        if not rounds:
            return None
        return {"rounds": rounds, "saved": time.strftime("%Y-%m-%d %H:%M:%S")}

    @staticmethod
    def parse(text: str) -> dict:
        """把框架/原文拆成轮次和候选卖点，返回给页面勾选确认。"""
        text = (text or "").replace("\r\n", "\n").strip()
        if not text:
            return {"ok": False, "msg": "话术是空的"}
        warnings: list[str] = []
        rounds: list[dict] = []
        cur: dict | None = None

        def new_round(title: str = "") -> dict:
            nonlocal cur
            cur = {"title": (title or f"第{len(rounds) + 1}轮").strip(),
                   "target_min": 0, "target_max": 0, "points": []}
            rounds.append(cur)
            return cur

        def add_point(raw: str) -> None:
            nonlocal cur
            raw = re.sub(r"^(?:[-*•·]|\d+[.、)])\s*", "", (raw or "").strip())
            raw = re.sub(r"^(?:必讲)?卖点[:：]\s*", "", raw).strip()
            raw = re.sub(r"^(?:话术|讲品|原文|内容)[:：]\s*", "", raw).strip()
            if len(norm(raw)) < 2:
                return
            # 整段原文先按句拆；列表项一般是一句，不会误拆
            chunks = re.split(r"[。！？!?；;]+", raw) if len(raw) > 30 else [raw]
            for chunk in chunks:
                chunk = chunk.strip()
                if len(norm(chunk)) < 2:
                    continue
                if cur is None:
                    new_round("默认轮次")
                parts = [x.strip() for x in re.split(r"[|｜]", chunk) if x.strip()]
                if not parts:
                    continue
                exists = {norm(p["text"]) for p in cur["points"]}
                if norm(parts[0]) in exists:
                    continue
                cur["points"].append({"text": parts[0], "aliases": parts[1:]})

        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                continue

            # 【第1轮｜蛋白粉】 / ## 第1轮 蛋白粉
            m = re.match(r"^[【\[](.+?)[】\]]$", line)
            head = m.group(1).strip() if m else ""
            if not head:
                m2 = re.match(r"^#{1,4}\s*(.+)$", line)
                head = m2.group(1).strip() if m2 else ""
            if not head:
                m3 = re.match(r"^(第\s*\d+\s*轮)(?:\s*[｜|:：\-]\s*(.*))?$", line)
                if m3:
                    head = m3.group(1) + (("｜" + m3.group(2)) if m3.group(2) else "")
            if head and ("轮" in head or head.startswith("第")):
                title = re.sub(r"^第\s*\d+\s*轮\s*[｜|:：\-]?\s*", "", head).strip()
                new_round(title or f"第{len(rounds) + 1}轮")
                continue

            # 时长：4-6 分钟 / 建议 4 分钟
            mt = re.search(
                r"(?:建议|目标|时长|控时|时长控制)[:：]?\s*"
                r"(\d+(?:\.\d+)?)\s*(?:[-~—到至]\s*(\d+(?:\.\d+)?))?\s*分", line)
            if mt and cur is not None:
                a = int(float(mt.group(1)) * 60)
                b = int(float(mt.group(2)) * 60) if mt.group(2) else a
                cur["target_min"], cur["target_max"] = min(a, b), max(a, b)
                continue

            # 行内“卖点：A、B、C”
            m = re.match(r"^(?:必讲)?卖点[:：]\s*(.+)$", line)
            if m:
                for part in re.split(r"[、；;]", m.group(1)):
                    add_point(part)
                continue

            # 列表项
            if re.match(r"^(?:[-*•·]|\d+[.、)])\s*", line):
                add_point(line)
                continue

            # 其余当原文句/段落；没有轮次标题时自动建一轮
            if cur is None:
                new_round("默认轮次")
            add_point(line)

        if not rounds:
            new_round("默认轮次")
            for part in re.split(r"[。！？!?\n]+", text):
                add_point(part)
        if rounds and not any(r["points"] for r in rounds):
            for part in re.split(r"[。！？!?\n]+", text):
                add_point(part)

        # 去掉空轮次；没有任何卖点的轮次不保留
        rounds = [r for r in rounds if r["points"]]
        if not rounds:
            return {"ok": False, "msg": "没识别出卖点，换一种写法再试"}
        if len(rounds) == 1 and rounds[0]["title"] == "默认轮次":
            warnings.append("没识别到轮次标题，已合并为 1 轮")
        total = sum(len(r["points"]) for r in rounds)
        if total > 15:
            warnings.append(f"共识别 {total} 条，原文拆分可能偏多，请取消不需要的句子")
        return {"ok": True, "rounds": rounds, "warnings": warnings}

    # ---------- 当前话术 ----------
    def set_doc(self, rounds: list[dict]) -> dict:
        with self.lock:
            if self.active:
                return {"ok": False, "msg": "这一轮还没结束，先结束再换话术"}
            doc = self._clean_doc({"rounds": rounds})
            if not doc:
                return {"ok": False, "msg": "至少要有一条带卖点的话术"}
            self.doc = doc
            self.next_idx = 0
            self._save_doc()
            return {"ok": True, "doc": doc}

    # ---------- 轮次 ----------
    def start_round(self, index: int | None = None, meta: dict | None = None) -> dict:
        with self.lock:
            if not self.doc:
                return {"ok": False, "msg": "先保存一份话术"}
            if self.active:
                return {"ok": False, "msg": "已经有一轮在跑，先结束"}
            rounds = self.doc["rounds"]
            if index is None:
                index = self.next_idx if self.next_idx < len(rounds) else len(rounds) - 1
            try:
                index = int(index)
            except Exception:
                index = 0
            if index < 0 or index >= len(rounds):
                return {"ok": False, "msg": "轮次不存在"}
            now = time.time()
            self.active = {
                "round_idx": index,
                "round_no": index + 1,
                "title": rounds[index]["title"],
                "target_min": rounds[index].get("target_min", 0),
                "target_max": rounds[index].get("target_max", 0),
                "start_ts": now,
                "start_wall": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                "end_ts": 0.0,
                "ending": False,
                "interrupted": False,
                "rows": {},
                "seg_end": now,
                "meta": meta or {},
            }
            self.next_idx = index + 1
            return {"ok": True, "state": self._active_view()}

    def feed(self, payload: dict) -> None:
        """Guard 每段转写回调；只保留当前轮，重叠段按时间和文本去重。"""
        if not payload:
            return
        with self.lock:
            if not self.active:
                return
            a = self.active
            for r in payload.get("rows") or []:
                try:
                    st = float(r.get("start") or 0)
                    en = float(r.get("end") or st)
                    tx = str(r.get("text") or "").strip()
                except Exception:
                    continue
                if not tx or en < a["start_ts"] - 1.0:
                    continue
                key = (round(st, 1), norm(tx))
                if key not in a["rows"]:
                    a["rows"][key] = {"start": st, "end": en, "text": tx}
            try:
                a["seg_end"] = max(a["seg_end"], float(payload.get("end") or 0))
            except Exception:
                pass

    def request_end(self) -> dict:
        with self.lock:
            if not self.active:
                return {"ok": False, "msg": "这一轮还没开始"}
            if self.active["ending"]:
                return {"ok": True, "msg": "正在收尾", "state": self._active_view()}
            self.active["ending"] = True
            self.active["end_ts"] = time.time()
            return {"ok": True, "msg": "正在等最后一段转写", "state": self._active_view()}

    def ready_to_finalize(self) -> bool:
        with self.lock:
            if not self.active:
                return True
            a = self.active
            return bool(a.get("ending")) and a.get("seg_end", 0) >= a.get("end_ts", 0) - 0.2

    def finalize(self, reason: str = "正常结束") -> dict:
        """结算当前轮；重复调用安全。"""
        with self.lock:
            a = self.active
            if not a:
                return {}
            if not a.get("end_ts"):
                a["end_ts"] = time.time()
            self.active = None
            start_ts, end_ts = a["start_ts"], a["end_ts"]
            rows = sorted(a["rows"].values(), key=lambda x: x["start"])
            rows = [r for r in rows if r["end"] > start_ts and r["start"] < end_ts]
            duration = max(0.0, end_ts - start_ts)
            chars = sum(len(norm(r["text"])) for r in rows)
            # 合并区间算有效说话时长，避免重叠段重复计时
            intervals = []
            for r in rows:
                s = max(start_ts, min(end_ts, r["start"]))
                e = max(s, min(end_ts, r["end"]))
                if e > s:
                    intervals.append((s, e))
            intervals.sort()
            merged = []
            for s, e in intervals:
                if merged and s <= merged[-1][1] + 0.3:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], e))
                else:
                    merged.append((s, e))
            speech = sum(e - s for s, e in merged)
            pause = max(0.0, duration - speech)
            max_gap = 0.0
            for (s1, e1), (s2, e2) in zip(merged, merged[1:]):
                max_gap = max(max_gap, s2 - e1)
            cpm = round(chars / (speech / 60), 1) if speech > 0 else 0.0

            sents = []
            for r in rows:
                for part in SENT_SPLIT.split(r["text"]):
                    part = part.strip()
                    if len(norm(part)) >= 2:
                        sents.append({"start": r["start"], "text": part})

            rd = (self.doc or {}).get("rounds", [])[a["round_idx"]] if self.doc else {}
            points = []
            for p in rd.get("points", []):
                best_score, best_sent = 0.0, None
                for s in sents:
                    sc = _score_point(p["text"], p.get("aliases", []), s["text"])
                    if sc > best_score:
                        best_score, best_sent = sc, s
                covered = best_score >= 0.55
                points.append({
                    "text": p["text"],
                    "covered": covered,
                    "score": round(best_score, 2),
                    "evidence": (best_sent or {}).get("text", ""),
                    "evidence_time": _fmt_clock((best_sent or {}).get("start", 0)),
                })
            covered_n = sum(1 for p in points if p["covered"])
            target_min = int(a.get("target_min") or 0)
            target_max = int(a.get("target_max") or 0)
            if target_max and duration > target_max * 1.15:
                pace, pace_note = "偏长", f"超出目标上限 {round((duration - target_max) / 60, 1)} 分钟"
            elif target_min and duration < target_min * 0.8:
                pace, pace_note = "偏短", f"比目标下限少 {round((target_min - duration) / 60, 1)} 分钟"
            elif target_max or target_min:
                pace, pace_note = "正常", "在目标时长范围内"
            else:
                pace, pace_note = "未设目标", "话术里没写建议时长，只报实际数据"

            report = {
                "id": str(int(time.time() * 1000)),
                "doc_saved": (self.doc or {}).get("saved", ""),
                "round_idx": a["round_idx"],
                "round_no": a["round_no"],
                "title": a["title"],
                "start": a["start_wall"],
                "end": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(end_ts)),
                "start_ts": round(start_ts, 2),
                "end_ts": round(end_ts, 2),
                "duration_sec": round(duration, 1),
                "target_min": target_min,
                "target_max": target_max,
                "pace": pace,
                "pace_note": pace_note,
                "speech_sec": round(speech, 1),
                "pause_sec": round(pause, 1),
                "pause_ratio": round(pause / duration, 3) if duration else 0,
                "max_gap_sec": round(max_gap, 1),
                "chars": chars,
                "cpm": cpm,
                "rows": len(rows),
                "points": points,
                "covered": covered_n,
                "total": len(points),
                "missed": [p["text"] for p in points if not p["covered"]],
                "interrupted": bool(a.get("interrupted")),
                "reason": reason,
                "meta": a.get("meta", {}),
                "transcript": "\n".join(r["text"] for r in rows),
            }
            self.reports.insert(0, report)
            self.reports = self.reports[:30]
            try:
                with self._reports_path().open("a", encoding="utf-8") as f:
                    f.write(json.dumps(report, ensure_ascii=False) + "\n")
            except Exception:
                pass
            return report

    def on_guard_stop(self) -> None:
        """盯播断了：当前轮按已转写部分结算，标记中断。"""
        with self.lock:
            if not self.active:
                return
            if not self.active.get("ending"):
                self.active["ending"] = True
                self.active["end_ts"] = time.time()
            self.active["interrupted"] = True
        self.finalize("盯播中断")

    # ---------- 页面快照 ----------
    def _active_view(self) -> dict | None:
        a = self.active
        if not a:
            return None
        now = a.get("end_ts") or time.time()
        return {
            "round_idx": a["round_idx"],
            "round_no": a["round_no"],
            "title": a["title"],
            "start_ts": a["start_ts"],
            "start": a["start_wall"],
            "elapsed": round(max(0.0, now - a["start_ts"]), 1),
            "target_min": a.get("target_min", 0),
            "target_max": a.get("target_max", 0),
            "ending": bool(a.get("ending")),
            "interrupted": bool(a.get("interrupted")),
            "rows": len(a.get("rows") or {}),
        }

    def snapshot(self, guard_running: bool = False) -> dict:
        with self.lock:
            reports = []
            for i, r in enumerate(self.reports[:10]):
                x = dict(r)
                # 列表只给摘要：points 每轮十几 KB、missed 五六 KB、转写整段几十 KB，
                # 全带上每秒要白传几十 KB。要看细节点「查看」，走 /api/script/report 现取。
                x["points_n"] = len(x.get("points") or [])
                x["missed_n"] = len(x.get("missed") or [])
                x.pop("points", None)
                x.pop("missed", None)
                x.pop("transcript", None)
                reports.append(x)
            return {
                "ok": True,
                "guard_running": bool(guard_running),
                "doc": self.doc,
                "active": self._active_view(),
                "reports": reports,
            }

    def report(self, rid: str) -> dict:
        """单轮完整报告（含整轮转写），页面点「查看」时按需取。"""
        with self.lock:
            for r in self.reports:
                if r.get("id") == rid:
                    x = dict(r)
                    x["transcript"] = (x.get("transcript") or "")[:20000]
                    return {"ok": True, "report": x}
        return {"ok": False, "msg": "这一轮报告已经不在了"}
