"""违禁词检测回归：四层匹配、白名单不误报、冷却去重、srt 解析与输出格式。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import check_words as cw  # noqa: E402

DICT = ROOT / "config" / "words.json"


def rows_of(*texts, step=5.0):
    return [cw.Row(start=i * step, end=i * step + step - 1, text=t) for i, t in enumerate(texts)]


class TestChecker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = cw.Checker(DICT)

    def test_red_hit(self):
        levels = {h.level for h in self.c.scan(rows_of("这个能治疗糖尿病，还能降血糖"))}
        self.assertIn("red", levels)

    def test_yellow_hit(self):
        levels = {h.level for h in self.c.scan(rows_of("仅剩2件，手慢无"))}
        self.assertIn("yellow", levels)

    def test_selftest_cases_all_pass(self):
        """词库自带用例全部通过（等价于命令行 --selftest，但失败会让测试挂掉）。"""
        rows = rows_of(*[t for t, _ in cw.SELFTEST])
        hits = self.c.scan(rows)
        for i, (text, want) in enumerate(cw.SELFTEST):
            got = {h.level for h in hits if h.row == i}
            with self.subTest(text=text):
                if want is None:
                    self.assertEqual(got, set(), f"不该报：{text} -> {got}")
                else:
                    self.assertIn(want, got, f"该报 {want}：{text} -> {got}")

    def test_cooldown_dedupe(self):
        hits = self.c.scan(rows_of("百分百有效，无效退款", "百分百有效，无效退款"))
        same = [h for h in hits if h.level == "red" and h.rule == "abs_percent"]
        self.assertEqual(len(same), 1)

    def test_hit_context_and_time(self):
        hits = [h for h in self.c.scan(rows_of("百分百有效，无效退款")) if h.level == "red"]
        self.assertTrue(hits)
        self.assertIn("【", hits[0].context)
        self.assertEqual(hits[0].time_text, "00:00")

    def test_scan_rows_entry(self):
        hits = cw.scan_rows(rows_of("全国第一的蛋白粉"), DICT)
        self.assertTrue(any(h.level == "red" for h in hits))

    def test_bad_level_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.json"
            p.write_text(json.dumps({"entries": [{"level": "purple", "type": "exact", "word": "x"}]}),
                         encoding="utf-8")
            with self.assertRaises(ValueError):
                cw.Checker(p)


class TestFiles(unittest.TestCase):
    def test_parse_srt(self):
        srt = ("1\n00:00:01,000 --> 00:00:03,500\n第一句\n\n"
               "2\n00:00:04,000 --> 00:01:06,000\n第二句\n")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "逐字稿.srt"
            p.write_text(srt, encoding="utf-8")
            rows = cw.parse_srt(p)
        self.assertEqual(len(rows), 2)
        self.assertAlmostEqual(rows[0].start, 1.0)
        self.assertAlmostEqual(rows[0].end, 3.5)
        self.assertEqual(rows[1].text, "第二句")
        self.assertAlmostEqual(rows[1].end, 66.0)

    def test_render_and_json(self):
        rows = rows_of("全国第一的蛋白粉", "普通的一句话")
        checker = cw.Checker(DICT)
        hits = checker.scan(rows)
        txt = cw.render(hits, rows, Path("x.srt"), checker)
        self.assertIn("会真正弹提醒", txt)
        data = cw.to_json(hits, rows, Path("x.srt"), checker)
        self.assertEqual(data["rows"], 2)
        self.assertIn("hits", data)
        json.dumps(data, ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()