"""前端冒烟：页面脚本语法检查 + 真浏览器打开各页签无报错（没装 playwright/浏览器时自动跳过）。"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from .helpers import make_manager, start_server
except ImportError:  # 兼容 python -m unittest discover -s tests
    from helpers import make_manager, start_server

from gui import server as gs  # noqa: E402


def _extract_js() -> str:
    m = re.search(r"<script>(.*)</script>", gs.PAGE, re.S)
    if not m:
        raise AssertionError("页面里找不到 <script>")
    return m.group(1)


def _find_node() -> str | None:
    cand = ROOT / ".venv" / "Lib" / "site-packages" / "playwright" / "driver" / "node.exe"
    if cand.exists():
        return str(cand)
    return shutil.which("node")


class TestPageScript(unittest.TestCase):
    def test_js_syntax(self):
        node = _find_node()
        if not node:
            self.skipTest("没找到 node，跳过 JS 语法检查")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "page.js"
            p.write_text(_extract_js(), encoding="utf-8")
            r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, (r.stderr or r.stdout)[:800])

    def test_page_structure(self):
        html = gs.PAGE
        for tab in ('data-tab="ov"', 'data-tab="se"', 'data-tab="st"'):
            self.assertIn(tab, html)
        for gone in ('data-tab="gd"', 'data-tab="sc"', 'id="gd"', 'id="sc"'):
            self.assertNotIn(gone, html)
        for eid in ('id="ov-body"', 'id="an-body"', 'id="se-body"',
                    'id="st-tabs"', 'id="o-arkkey"'):
            self.assertIn(eid, html)
        # 轮询是空闲降频 + 后台不刷（用户反馈过点击被整块重绘吞掉）
        self.assertIn("pollLoop", html)
        self.assertIn("document.hidden", html)
        # 概览卡片 / 管理表里可直接切换录制模式（仅录音 / 录画面 / 仅提醒）
        self.assertIn("function modeSel", html)
        self.assertIn("async function setMode", html)


class TestBrowserSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as e:
            raise unittest.SkipTest(f"没装 playwright：{e}")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.mgr, cls.out = make_manager(Path(cls.tmp.name))
        cls.srv, cls.url = start_server(cls.mgr)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        gs.MGR = None
        cls.tmp.cleanup()

    def test_tabs_render_without_errors(self):
        from playwright.sync_api import sync_playwright

        errs: list[str] = []
        with sync_playwright() as p:
            try:
                br = p.chromium.launch()
            except Exception as e:
                self.skipTest(f"浏览器起不来：{e}")
            pg = br.new_page(viewport={"width": 1360, "height": 900})
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
            pg.goto(self.url + "/", wait_until="load")
            pg.wait_for_timeout(800)
            for tab in ("se", "st", "ov"):
                pg.click(f"nav button[data-tab='{tab}']")
                pg.wait_for_timeout(300)
            br.close()
        self.assertEqual(errs, [])

    def test_mode_switch_from_card(self):
        """概览卡片上的模式下拉：从录画面切到仅录音，配置里要立刻生效。"""
        from playwright.sync_api import sync_playwright
        import dataclasses
        import yaml
        import gui.manager as gm
        from recorder.config import Anchor

        old_cfg = gm.CONFIG_PATH
        old_anchors = list(self.mgr.cfg.anchors)
        gm.CONFIG_PATH = Path(self.tmp.name) / "anchors.yaml"
        gm.CONFIG_PATH.write_text(yaml.safe_dump({"defaults": {}, "anchors": []}), encoding="utf-8")
        try:
            self.mgr.cfg = dataclasses.replace(
                self.mgr.cfg,
                anchors=[Anchor(name="测试直播间", rid="123456", platform="douyin", mode="video")],
            )
            with sync_playwright() as p:
                try:
                    br = p.chromium.launch()
                except Exception as e:
                    self.skipTest(f"浏览器起不来：{e}")
                pg = br.new_page(viewport={"width": 1360, "height": 900})
                pg.goto(self.url + "/", wait_until="load")
                pg.wait_for_selector("#ov-body select.mode-sel")
                self.assertEqual(pg.input_value("#ov-body select.mode-sel"), "video")
                pg.select_option("#ov-body select.mode-sel", "audio")
                pg.wait_for_timeout(800)
                br.close()
            saved = yaml.safe_load(gm.CONFIG_PATH.read_text(encoding="utf-8")) or {}
            self.assertEqual(saved["anchors"][0]["mode"], "audio")
        finally:
            gm.CONFIG_PATH = old_cfg
            self.mgr.cfg = dataclasses.replace(self.mgr.cfg, anchors=old_anchors)

    def test_settings_input_survives_polling(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            try:
                br = p.chromium.launch()
            except Exception as e:
                self.skipTest(f"浏览器起不来：{e}")
            pg = br.new_page(viewport={"width": 1360, "height": 900})
            pg.goto(self.url + "/", wait_until="load")
            pg.wait_for_timeout(600)
            pg.click("nav button[data-tab='st']")
            pg.wait_for_timeout(200)
            pg.click("#st-tabs button[data-st='asr']")
            pg.wait_for_timeout(200)
            pg.fill("#o-arkkey", "TESTKEY123")
            pg.wait_for_timeout(4800)      # 跨过一个空闲轮询周期（4 秒），输入不能被服务端数据盖掉
            self.assertEqual(pg.input_value("#o-arkkey"), "TESTKEY123")
            br.close()


if __name__ == "__main__":
    unittest.main()