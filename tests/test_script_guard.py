"""话术执行回归：话术解析、卖点匹配、轮次生命周期、报告摘要瘦身。"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import script_guard as sgmod  # noqa: E402

SAMPLE = """【第1轮｜开场】
建议 4-6 分钟
卖点：乳糖不耐受也能喝、低GI
- 浙江大学校友创立

第2轮｜逼单
卖点：限时特价|今天最便宜
"""


class TestParse(unittest.TestCase):
    def test_rounds_title_target_and_aliases(self):
        r = sgmod.ScriptGuard.parse(SAMPLE)
        self.assertTrue(r.get("ok"))
        rounds = r["rounds"]
        self.assertEqual([x["title"] for x in rounds], ["开场", "逼单"])
        self.assertEqual((rounds[0]["target_min"], rounds[0]["target_max"]), (240, 360))
        self.assertEqual([p["text"] for p in rounds[0]["points"]],
                         ["乳糖不耐受也能喝", "低GI", "浙江大学校友创立"])
        # 竖线后面是别名（同义说法）
        self.assertEqual(rounds[1]["points"][0]["text"], "限时特价")
        self.assertEqual(rounds[1]["points"][0]["aliases"], ["今天最便宜"])

    def test_empty_text(self):
        self.assertFalse(sgmod.ScriptGuard.parse("   ")["ok"])

    def test_plain_text_falls_back_to_single_round(self):
        r = sgmod.ScriptGuard.parse("这款蛋白粉低GI，适合控糖人群。今天下单买三送一。")
        self.assertTrue(r.get("ok"))
        self.assertEqual(len(r["rounds"]), 1)
        self.assertTrue(any("没识别到轮次标题" in w for w in r["warnings"]))

    def test_score_point(self):
        sp = sgmod._score_point
        self.assertGreaterEqual(sp("乳糖不耐受也能喝", [], "这款乳糖不耐受也能喝"), 0.99)
        self.assertGreaterEqual(sp("低GI", ["低升糖"], "它是低升糖的"), 0.99)
        self.assertLess(sp("乳糖不耐受也能喝", [], "我们家的面霜特别好用"), 0.55)

    def test_norm(self):
        self.assertEqual(sgmod.norm("好 的，Hello！"), "好的hello")


class TestLifecycle(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.sg = sgmod.ScriptGuard(Path(self.td.name))
        doc = self.sg.set_doc([{
            "title": "开场", "target_min": 1, "target_max": 2,
            "points": [
                {"text": "乳糖不耐受也能喝", "aliases": ["喝了不拉肚子"]},
                {"text": "低GI", "aliases": []},
                {"text": "浙江大学校友创立", "aliases": []},
                {"text": "买三送一", "aliases": []},
            ],
        }])
        self.assertTrue(doc["ok"])
        self.assertTrue(self.sg.start_round(0)["ok"])
        t0 = time.time()
        self.sg.feed({"rows": [
            {"start": t0, "end": t0 + 0.1, "text": "咱们这款乳糖不耐受也能喝，喝了不拉肚子。"},
            {"start": t0 + 0.1, "end": t0 + 0.2, "text": "低GI的，适合控糖人群。"},
            {"start": t0 + 0.2, "end": t0 + 0.3, "text": "我们品牌是浙江大学校友创立的。"},
        ], "end": t0 + 0.3})
        time.sleep(0.6)          # 让结束时间晚于所有段落，finalize 才会收进 rows
        self.sg.request_end()
        self.rep = self.sg.finalize("正常结束")

    def tearDown(self):
        self.td.cleanup()

    def test_report_counts(self):
        r = self.rep
        self.assertEqual(r["total"], 4)
        self.assertEqual(r["covered"], 3)
        self.assertEqual(r["missed"], ["买三送一"])
        self.assertIn("浙江大学校友创立", r["transcript"])
        self.assertEqual(r["pace"], "偏短")   # 目标 1-2 分钟，实际不到 1 秒

    def test_feed_dedupes_same_segment(self):
        # 重叠切片重复送同一句，不应重复计入
        t0 = time.time()
        self.sg.start_round(0)
        self.sg.feed({"rows": [{"start": t0, "end": t0 + 1, "text": "低GI的"}], "end": t0 + 1})
        self.sg.feed({"rows": [{"start": t0, "end": t0 + 1, "text": "低GI的。"}], "end": t0 + 1})
        self.assertEqual(len(self.sg.active["rows"]), 1)

    def test_snapshot_is_slim(self):
        snap = self.sg.snapshot()
        rep = snap["reports"][0]
        self.assertNotIn("points", rep)
        self.assertNotIn("missed", rep)
        self.assertNotIn("transcript", rep)
        self.assertEqual(rep["points_n"], 4)
        self.assertEqual(rep["missed_n"], 1)
        self.assertEqual(rep["id"], self.rep["id"])

    def test_report_detail_has_everything(self):
        d = self.sg.report(self.rep["id"])
        self.assertTrue(d["ok"])
        self.assertEqual(len(d["report"]["points"]), 4)
        self.assertIn("transcript", d["report"])
        self.assertFalse(self.sg.report("不存在")["ok"])


class TestGuards(unittest.TestCase):
    def test_conflicts_and_interrupt(self):
        with tempfile.TemporaryDirectory() as td:
            sg = sgmod.ScriptGuard(Path(td))
            self.assertFalse(sg.start_round(0)["ok"])          # 还没保存话术
            sg.set_doc([{"title": "开场", "points": [{"text": "低GI"}]}])
            self.assertTrue(sg.start_round(0)["ok"])
            self.assertFalse(sg.start_round(0)["ok"])          # 已经有一轮在跑
            self.assertFalse(sg.set_doc([{"title": "x", "points": [{"text": "y"}]}])["ok"])
            self.assertIsNone(sg.on_guard_stop())      # 结算后写进 reports[0]
            rep = sg.reports[0]
            self.assertTrue(rep["interrupted"])
            self.assertEqual(rep["reason"], "盯播中断")
            self.assertIsNone(sg.active)

    def test_ready_to_finalize(self):
        with tempfile.TemporaryDirectory() as td:
            sg = sgmod.ScriptGuard(Path(td))
            sg.set_doc([{"title": "开场", "points": [{"text": "低GI"}]}])
            sg.start_round(0)
            sg.feed({"rows": [], "end": time.time()})
            time.sleep(0.45)
            sg.request_end()
            self.assertFalse(sg.ready_to_finalize())           # 最后一段还没等到结束时间
            sg.feed({"rows": [], "end": time.time() + 1})
            self.assertTrue(sg.ready_to_finalize())

    def test_persist_and_reload(self):
        with tempfile.TemporaryDirectory() as td:
            sg = sgmod.ScriptGuard(Path(td))
            sg.set_doc([{"title": "开场", "points": [{"text": "低GI"}]}])
            sg.start_round(0)
            sg.request_end()
            sg.finalize("正常结束")
            sg2 = sgmod.ScriptGuard(Path(td))
            self.assertIsNotNone(sg2.doc)
            self.assertEqual(len(sg2.reports), 1)


if __name__ == "__main__":
    unittest.main()