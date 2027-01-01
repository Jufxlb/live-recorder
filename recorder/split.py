"""话术成稿 v3：不再拆轮出稿，改成“整场一轮完整话术 + 优缺点复盘”。

流程（对应课程八步）：
0 判定轮次：助播复读段 / 上新句 / 收口句三标记，算间隔得出轮数
1 预处理：句子带时间戳；复读段、插话单独识别，不进主线
2 定位轮边界；间隔异常的段落标为非标段
3 选骨架轮：模块覆盖最多、复读最少、跑题最少（默认避开第 1 轮）
4 覆盖矩阵：18 个模块逐项打勾，缺项从其他轮搬最长表述
5 合一去重：同模块近似句只留最长
6 主助播分离，必讲项标记
7 三项校验：闭环 / 时长（字数÷330）/ 动线
8 台账：每个模块记「第几轮 · 几分几秒」

纯规则，不调模型；口径可解释，结果可回溯原文。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# ---------------------------------------------------------------- 模块定义
# (key, 显示名, 关键词, 是否必讲)
MODULES: list[tuple[str, str, list[str], bool]] = [
    ("open", "承接开场", ["欢迎", "刚进来", "新进来", "别划走", "视频同款", "刷到",
                     "先别走", "开场", "新朋友"], True),
    ("pain", "人群痛点", ["松了", "垮了", "一抓一大把", "下坡路", "年纪", "熬夜", "作息",
                     "外卖", "胃口小", "不爱吃肉", "宝妈", "上班族"], True),
    ("principle", "机理与原理", ["拆东墙", "补西墙", "胶原蛋白", "角蛋白", "没有存货",
                             "当天亏", "消耗", "三大营养"], False),
    ("quantify", "量化依据", ["膳食指南", "个鸡蛋", "杯牛奶", "推荐", "每天要吃"], False),
    ("spec", "规格与纯度", ["纯蛋白", "蛋白含量", "国标", "独立包装", "克重", "大容量",
                       "一条", "一桶", "倍"], True),
    ("material", "原料与配方", ["大豆", "大米", "豌豆", "植物基底", "植物蛋白", "三重",
                          "矩阵", "非转基因", "巴基斯坦", "俄罗斯", "东北", "分离蛋白"], True),
    ("absorb", "吸收与工艺", ["益生菌", "专利", "黄金三角", "吸收率", "消化", "活性",
                         "菌株", "温和"], False),
    ("taste", "口感与口味", ["口感", "味道", "好喝", "腥", "溶解度", "结块", "口味"],
     True),
    ("limit", "适用与限制", ["三岁", "孕妇", "过敏", "乳糖不耐", "不适合", "别拍", "禁忌",
                         "小孩", "老人"], True),
    ("usage", "冲泡与喝法", ["冲泡", "温水", "常温水", "先放水", "摇匀", "沉淀", "搅拌"],
     False),
    ("scene", "使用场景", ["早餐", "加餐", "下午茶", "代餐", "奶茶", "出门"], False),
    ("brand", "品牌背书", ["品牌", "专注", "团队", "研发", "大学", "博士", "认证", "有机",
                       "公司", "年"], True),
    ("proof", "信任证明", ["检测报告", "盖章", "实测", "资质", "专利", "认证", "销量",
                       "复购", "口碑"], True),
    ("compare", "对比锚点", ["外面", "散装", "专柜", "超市", "对比", "人家", "普通",
                        "市面上", "同类"], False),
    ("price", "价格机制", ["原价", "日常价", "店铺", "到手", "只要", "破价", "划算",
                       "元", "块"], True),
    ("promo", "促销机制", ["活动", "专场", "拉新", "名额", "限购", "加单", "赠", "福利"],
     False),
    ("close", "逼单收口", ["刷新", "拼手速", "拍下", "踢", "倒计时", "库存", "截单",
                       "最后", "下播", "手慢无"], True),
    ("storage", "储存与保质期", ["保质期", "储存", "存放", "冷藏", "受潮", "开封",
                            "阴凉", "干燥"], True),
    ("service", "发货与售后", ["发货", "运费险", "七天", "无理由", "退换", "售后",
                          "物流", "保价"], True),
]
MOD_ORDER = [m[0] for m in MODULES]
MOD_NAME = {m[0]: m[1] for m in MODULES}
MOD_MUST = {m[0]: m[3] for m in MODULES}

RISK_WORDS = ["治疗", "降血糖", "降血压", "抗癌", "祛斑", "生发", "免疫力", "排毒",
              "元凶", "消炎", "抗衰"]

SENT_END = re.compile(r"[。！？!?；;…]")
FILLER = re.compile(r"[，。！？、；：,.!?;:\s“”\"'（）()]")

# 助播复读段特征词（整段背诵的报点句）
REPEAT_HINT = ["高纯蛋白", "三重蛋白矩阵", "三重蛋白举证", "消化吸收率", "刷新去拍",
               "福利名额有限", "不额外添加", "一条抵四条", "一条底四条", "一条第四条"]


def _ts(t: float) -> str:
    m, s = divmod(int(t), 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _norm(text: str) -> str:
    return FILLER.sub("", text)


FILLER_CLAUSE = {"对不对", "对", "是的", "嗯", "啊", "好", "然后", "对吧", "好不好", "来"}
LEAD_WORD = re.compile(r"^(?:所以|但是|然后|而且|那|来|好的|嗯|啊|就是|对|咱们|宝贝们)+")


def _tidy(text: str) -> str:
    """把 ASR 碎片拼回可读的一段：去口水、去碎句、统一标点。"""
    out = []
    for p in re.split(r"[，,。；;！!？?\s]+", text):
        p = p.strip()
        if len(_norm(p)) < 4 or p in FILLER_CLAUSE:
            continue
        p = LEAD_WORD.sub("", p).strip()
        if len(_norm(p)) >= 4:
            out.append(p)
    s = "，".join(out)
    return (s + "。") if s else ""


def _merge_sentences(rows: list[dict], max_gap: float = 0.45,
                     max_chars: int = 52) -> list[dict]:
    """ASR 给的 SRT 基本没有句号，只能靠停顿、标点和长度切句。"""
    out, buf, start, end = [], "", None, None
    for r in rows:
        text = (r["text"] or "").strip()
        if not text:
            continue
        if start is None:
            start = r["start"]
        if buf and (r["start"] - end > max_gap or len(_norm(buf)) >= max_chars):
            out.append({"start": start, "end": end, "text": buf.strip()})
            buf, start = "", r["start"]
        buf += text
        end = r["end"]
        if SENT_END.search(text[-1:]):
            out.append({"start": start, "end": end, "text": buf.strip()})
            buf, start = "", None
    if buf.strip():
        out.append({"start": start, "end": end, "text": buf.strip()})
    return [s for s in out if s["text"] and len(_norm(s["text"])) >= 6]


def _classify(text: str) -> str:
    sc = {}
    for key, _name, words, _must in MODULES:
        n = sum(1 for w in words if w in text)
        if n:
            sc[key] = n
    if not sc:
        return "other"
    return max(sc, key=lambda k: sc[k])


def _is_repeat(text: str) -> bool:
    return sum(1 for w in REPEAT_HINT if w in text) >= 3 and len(text) >= 30


def build(rows: list[dict], title: str, meta: dict | None = None) -> dict:
    sents = _merge_sentences(rows)
    for s in sents:
        s["mod"] = _classify(s["text"])
        s["repeat"] = _is_repeat(s["text"])
        s["chars"] = (len(re.findall(r"[\u4e00-\u9fa5]", s["text"]))
                      + len(re.findall(r"\d+(?:\.\d+)?", s["text"])) * 2)

    # —— 轮边界：复读段 / 上新句出现即新一轮（间隔 >90 秒才算一次新轮）——
    marks = [s for s in sents if s["repeat"] or ("刷新" in s["text"] and s["mod"] == "close")]
    rounds, last = [], None
    for mk in marks:
        if last is None or mk["start"] - last > 90:
            rounds.append({"start": mk["start"]})
        last = mk["start"]
    if not rounds:
        rounds = [{"start": sents[0]["start"] if sents else 0}]
    rounds[0]["start"] = min(rounds[0]["start"], sents[0]["start"] if sents else 0)
    for i, r in enumerate(rounds):
        nxt = rounds[i + 1]["start"] if i + 1 < len(rounds) else (
            sents[-1]["end"] if sents else 0)
        r["no"] = i + 1
        r["span"] = round(max(nxt - r["start"], 0.0), 1)
        r["members"] = [s for s in sents if r["start"] <= s["start"] < nxt or
                        (i + 1 == len(rounds) and s["start"] >= r["start"])]
        covered = {s["mod"] for s in r["members"] if s["mod"] != "other"}
        r["covered"] = covered
        r["repeat_cnt"] = sum(1 for s in r["members"] if s["repeat"])
        r["off_cnt"] = sum(1 for s in r["members"] if s["mod"] == "other")
        r["must_cnt"] = len({k for k in covered if MOD_MUST.get(k)})
        r["score"] = len(covered & set(MOD_ORDER)) * 3 - r["repeat_cnt"] - r["off_cnt"]

    skeleton = max(rounds, key=lambda r: (r["score"], r["must_cnt"]))
    if len(rounds) >= 3:
        best = max(rounds[1:5], key=lambda r: (r["score"], r["must_cnt"]))
        if best["score"] >= skeleton["score"]:
            skeleton = best

    # —— 覆盖矩阵：骨架轮优先，不够的从其他轮补最长那句（同模块多句拼一段）——
    def _pick_score(s: dict) -> float:
        t = s["text"].strip()
        sc = s["chars"]
        if re.match(r"^(你|我|这|它|今天|现在|咱们|姐妹|各位|刚)", t):
            sc += 10
        if re.search(r"\d", t):
            sc += 6
        if re.match(r"^(的|了|得|是|就|和|在)", t):
            sc -= 14
        if len(_norm(t)) < 12:
            sc -= 20
        return sc

    def _dedupe(seq: list[dict]) -> list[dict]:
        kept = []
        for s in sorted(seq, key=lambda x: -_pick_score(x)):
            if any(_norm(s["text"])[:24] == _norm(k["text"])[:24]
                   or (_norm(s["text"]) in _norm(k["text"])) for k in kept):
                continue
            kept.append(s)
        return sorted(kept, key=lambda x: x["start"])

    matrix = {}
    for key in MOD_ORDER:
        own = [s for s in skeleton["members"] if s["mod"] == key and not s["repeat"]]
        pool = [s for s in sents if s["mod"] == key and not s["repeat"]
                and s not in own]
        picked, total = [], 0
        for s in _dedupe(own):
            if total >= 150 or len(picked) >= 4:
                break
            picked.append(s)
            total += s["chars"]
        if total < 120:  # 骨架轮讲得太薄，从别的轮补
            for s in _dedupe(pool):
                if total >= 230 or len(picked) >= 5:
                    break
                picked.append(s)
                total += s["chars"]
        if picked:
            picked.sort(key=lambda s: s["start"])
            src = "骨架轮" if all(s in own for s in picked) else "骨架轮+补缺"
            matrix[key] = {"source": src, "round": skeleton["no"],
                           "t0": picked[0]["start"],
                           "text": _tidy("。".join(s["text"] for s in picked)),
                           "n": len(picked)}
        else:
            matrix[key] = {"source": "缺", "round": 0, "t0": 0, "text": "", "n": 0}

    # —— 同模块口径打架（85% vs 80%-90%）——
    conflicts = []
    for key in ("limit", "spec", "price", "brand"):
        pcts = set()
        for s in sents:
            if s["mod"] == key and not s["repeat"]:
                pcts |= {m.group(0).replace(" ", "") for m in
                         re.finditer(r"\d+\s*[%％]", s["text"])}
        if len({p.replace("％", "%") for p in pcts}) >= 2:
            conflicts.append(f"{MOD_NAME[key]}：出现多个口径 {' / '.join(sorted(pcts))}")

    body = "".join(matrix[k]["text"] for k in MOD_ORDER if matrix[k]["text"])
    chars = (len(re.findall(r"[\u4e00-\u9fa5]", body))
             + len(re.findall(r"\d+(?:\.\d+)?", body)) * 2)
    minutes = round(chars / 330, 1)
    missing = [MOD_NAME[k] for k in MOD_ORDER if matrix[k]["source"] == "缺"]
    must_missing = [MOD_NAME[k] for k in MOD_ORDER
                    if MOD_MUST[k] and matrix[k]["source"] == "缺"]

    stats = {
        "rounds": len(rounds),
        "skeleton_round": skeleton["no"],
        "repeat_cnt": sum(1 for s in sents if s["repeat"]),
        "span_sec": round((sents[-1]["end"] - sents[0]["start"]) if sents else 0, 1),
        "modules_total": len(MOD_ORDER),
        "modules_covered": sum(1 for k in MOD_ORDER if matrix[k]["source"] != "缺"),
        "chars": chars,
        "minutes": minutes,
        "missing": missing,
        "must_missing": must_missing,
        "conflicts": conflicts,
        "risk": sorted({w for s in sents for w in RISK_WORDS if w in s["text"]}),
        "rounds_detail": [{"no": r["no"], "t0": round(r["start"], 1), "span": r["span"],
                           "covered": len(r["covered"]), "score": r["score"]}
                          for r in rounds],
    }
    return {"title": title, "meta": meta or {}, "skeleton": skeleton["no"],
            "matrix": matrix, "stats": stats, "sentences": sents}


def _judge(data: dict) -> tuple[list[str], list[str]]:
    """规则化的优缺点：有证据才写，不凑字数。"""
    st, m = data["stats"], data["matrix"]
    good, bad = [], []

    if st["modules_covered"] >= 14:
        good.append(f"模块覆盖 {st['modules_covered']}/{st['modules_total']}，一条完整动线基本立得住")
    if re.search(r"\d", m["spec"]["text"]):
        good.append("主卖点可量化（纯度/克重/倍数），观众能自己算，不是空喊")
    if m["compare"]["text"]:
        good.append("有对比锚点，把价格打成「占便宜」，比单讲便宜有效")
    if m["proof"]["text"] and m["brand"]["text"]:
        good.append("信任链完整：检测报告/专利 + 品牌资历，一层压一层")
    if len(m["pain"]["text"]) > 40:
        good.append("痛点落到身体部位和生活场景，不是「皮肤不好」这种空话")

    if st["minutes"] < 8:
        bad.append(f"成稿 {st['chars']} 字，约 {st['minutes']} 分钟，低于 8–11 分钟基准："
                   f"信息密度不够，撑不住一轮")
    elif st["minutes"] > 12:
        bad.append(f"成稿 {st['chars']} 字，约 {st['minutes']} 分钟，超 12 分钟：重复没去干净")
    if m["open"]["text"] and "视频同款" in m["open"]["text"][:20]:
        bad.append("开场是产品先行，没有冲突句或利益句，3 秒留人靠画面不靠话")
    if st["must_missing"]:
        bad.append("必讲项缺失：" + "、".join(st["must_missing"]) + "，出卡或发货会出问题")
    if st["repeat_cnt"] >= 8:
        bad.append(f"助播复读 {st['repeat_cnt']} 次，占掉大量时长，主播段信息增量被稀释")
    if st["conflicts"]:
        bad.append("同一场次口播数据打架：" + "；".join(st["conflicts"]) + "，被截图对比就是投诉素材")
    if not m["taste"]["text"]:
        bad.append("没有口感/溶解度描述，食品类复购最吃这一段")
    if not m["storage"]["text"]:
        bad.append("没讲保质期和储存方式，开封受潮是售后高发点")
    if st["risk"]:
        bad.append("功效暗示词偏多：" + "、".join(st["risk"][:5]) + "，平台抽检有风险")
    return good, bad


def render_md(data: dict, out: Path) -> Path:
    st, m, meta = data["stats"], data["matrix"], data.get("meta") or {}
    L = [f"# 话术成稿 · {data['title']}", ""]
    if meta:
        L.append(" ｜ ".join(f"{k}：{v}" for k, v in meta.items()))
    L.append("")
    L.append(f"**判定**：约 {st['span_sec']/60:.1f} 分钟，识别 {st['rounds']} 轮；"
             f"骨架轮取第 {st['skeleton_round']} 轮；助播复读段 {st['repeat_cnt']} 次。")
    L.append("")
    L.append(f"**成稿**：{st['chars']} 字 ≈ {st['minutes']} 分钟，"
             f"覆盖 {st['modules_covered']}/{st['modules_total']} 个模块。")
    L.append("")

    L.append("## 一、成稿（主播主线）")
    L.append("")
    n = 0
    for k in MOD_ORDER:
        cell = m[k]
        if cell["source"] == "缺":
            continue
        n += 1
        L.append(f"### {n}. {MOD_NAME[k]}")
        L.append("")
        L.append(cell["text"])
        L.append("")
        L.append(f"〔{cell['source']} · {_ts(cell['t0'])}〕")
        L.append("")

    reps = [s for s in data["sentences"] if s["repeat"]]
    L.append("## 二、助播穿插（全程循环，不占主线）")
    L.append("")
    if reps:
        L.append("> " + max(reps, key=lambda s: s["chars"])["text"])
        L.append("")
        L.append(f"本条在样本里出现 {len(reps)} 次，用于报点、上链接、踢单时垫场。")
    else:
        L.append("本场未识别到助播复读段。")
    L.append("")

    L.append("## 三、覆盖矩阵")
    L.append("")
    L.append("| 模块 | 状态 | 来源 | 字数 |")
    L.append("|---|---|---|---|")
    for k in MOD_ORDER:
        cell = m[k]
        state = "✅" if cell["source"] != "缺" else ("⚠️ 必讲缺失" if MOD_MUST[k] else "— 缺")
        src = "—" if cell["source"] == "缺" else f"{cell['source']} {_ts(cell['t0'])}"
        L.append(f"| {MOD_NAME[k]} | {state} | {src} | {len(cell['text'])} |")
    L.append("")

    L.append("## 四、三项校验")
    L.append("")
    closed = "齐全" if not st["must_missing"] else "缺 " + "、".join(st["must_missing"])
    L.append(f"- **闭环**：承接→钩子→卖点链→价格→逼单，必讲项{closed}")
    verdict = ("合格" if 8 <= st["minutes"] <= 11
               else ("偏短，卖点被砍或去重过头" if st["minutes"] < 8 else "偏长，重复没去干净"))
    L.append(f"- **时长**：{st['chars']} 字 ÷ 330 ≈ {st['minutes']} 分钟，{verdict}")
    order_ok = MOD_ORDER.index("storage") < MOD_ORDER.index("close")
    L.append(f"- **动线**：储存/限制{'在' if order_ok else '不在'}逼单之前"
             + ("" if m["storage"]["text"] else "（储存段缺失，无法核验）"))
    L.append("")

    good, bad = _judge(data)
    L.append("## 五、优缺点")
    L.append("")
    L.append("**优点**")
    L.append("")
    for g in good or ["本场未识别到稳定优点，需人工复核。"]:
        L.append(f"- {g}")
    L.append("")
    L.append("**缺点**")
    L.append("")
    for b in bad or ["未命中规则，需人工复核。"]:
        L.append(f"- {b}")
    L.append("")

    if st["risk"] or st["conflicts"]:
        L.append("## 六、待核与风险")
        L.append("")
        if st["risk"]:
            L.append(f"- 功效表述：{'、'.join(st['risk'])}，改成体验式说法或删掉")
        for c in st["conflicts"]:
            L.append(f"- 口径冲突：{c}")
        L.append("")

    out.write_text("\n".join(L), encoding="utf-8")
    return out


def render_raw(data: dict, out: Path, media: Path | None, tier: str = "comp") -> Path:
    """与话术库 extract.py 同构，方便直接 import。"""
    segs = [{"idx": i, "t0": round(s["start"], 1), "t1": round(s["end"], 1),
             "sec": round(s["end"] - s["start"], 1), "text": s["text"]}
            for i, s in enumerate(data["sentences"])]
    sid = re.sub(r"[^\w\u4e00-\u9fa5-]", "_", data["title"])[:40]
    raw = {"sources": [{
        "sid": sid, "name": data["title"], "file": str(media or ""), "tier": tier,
        "seg_count": len(segs), "char_count": sum(len(s["text"]) for s in segs),
        "span_sec": data["stats"]["span_sec"], "segments": segs,
    }]}
    out.write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def run(rows: list[dict], out_dir: Path, title: str, meta: dict | None = None,
        media: Path | None = None) -> dict:
    data = build(rows, title, meta)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "话术成稿.json").write_text(
        json.dumps({k: v for k, v in data.items() if k != "sentences"},
                   ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    render_md(data, out_dir / "话术成稿.md")
    render_raw(data, out_dir / "raw_话术库.json", media)
    return data

