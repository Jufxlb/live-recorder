"""Manager 快照 / 缓存 + 本地 HTTP API 回归（不联网、不碰真实数据）。"""
from __future__ import annotations

import dataclasses
import json
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from .helpers import make_manager, start_server
except ImportError:  # 兼容 python -m unittest discover -s tests
    from helpers import make_manager, start_server

from gui import server as gs  # noqa: E402


class TestApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        mgr, out = make_manager(base)
        cls.mgr = mgr

        # 造一个场次目录，验证场次列表与派生缓存
        sdir = out / "主播甲" / "20261219_201120"
        sdir.mkdir(parents=True)
        (sdir / "meta.json").write_text(json.dumps(
            {"anchor": "主播甲", "mode": "audio", "duration_min": 30, "platform": "douyin"},
            ensure_ascii=False), encoding="utf-8")
        (sdir / "逐字稿.srt").write_text("1\n00:00:00,000 --> 00:29:50,000\n最后一句\n", encoding="utf-8")
        (sdir / "话术成稿.json").write_text(json.dumps(
            {"stats": {"modules_covered": 17, "modules_total": 19}}), encoding="utf-8")
        (sdir / "audio.m4a").write_bytes(b"0" * 4096)

        cls.srv, cls.url = start_server(mgr)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        gs.MGR = None
        cls.tmp.cleanup()

    def api(self, path):
        """返回 (状态码, 解析后的 JSON 或文本)。"""
        try:
            with urllib.request.urlopen(self.url + path, timeout=15) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def api_json(self, path):
        code, body = self.api(path)
        return code, json.loads(body)

    def post(self, path, payload, headers=None):
        data = json.dumps(payload).encode("utf-8")
        h = {"Content-Type": "application/json", "X-Requested-With": "live-recorder"}
        h.update(headers or {})
        req = urllib.request.Request(self.url + path, data=data, headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    # ---------- 页面 ----------
    def test_index_page(self):
        code, html = self.api("/")
        self.assertEqual(code, 200)
        self.assertIn("直播录制器", html)
        for tab in ("概览", "场次", "设置"):
            self.assertIn(tab, html)
        self.assertNotIn('data-tab="gd"', html)
        self.assertNotIn('data-tab="sc"', html)

    def test_js_endpoints_all_routed(self):
        """页面里调用的每个 /api 路径，后端都得有路由，防止改前端忘了加接口。"""
        import re

        src = (ROOT / "gui" / "server.py").read_text(encoding="utf-8")
        eps = set(re.findall(r"""['"]((?:/api/[A-Za-z0-9_/]+))""", gs.PAGE))
        routes = set(re.findall(r'path == "(/api/[A-Za-z0-9_/]+)"', src))
        self.assertEqual(eps - routes, set())

    # ---------- 状态 / 场次 ----------
    def test_state(self):
        code, s = self.api_json("/api/state")
        self.assertEqual(code, 200)
        self.assertEqual(s["stats"]["sessions"], 1)
        ses = s["sessions"][0]
        self.assertEqual(ses["anchor"], "主播甲")
        self.assertEqual(ses["modules"], "17/19")
        self.assertEqual(ses["srt_end"], 1790)
        self.assertFalse(ses["short"])
        self.assertEqual(s["anchors"], [])
        self.assertNotIn("alert_push_enabled", s["settings"])

    def test_sessions_cached(self):
        a = self.mgr.sessions()
        t0 = time.time()
        b = self.mgr.sessions()
        self.assertEqual(a, b)
        self.assertLess(time.time() - t0, 0.5)

    # ---------- 安全闸门 ----------
    def test_post_requires_json_marker(self):
        data = b'{"rid": "__nope__"}'
        req = urllib.request.Request(self.url + "/api/stop", data=data,
                                     headers={"Content-Type": "text/plain"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=15)
        self.assertEqual(cm.exception.code, 415)
        code, j = self.post("/api/stop", {"rid": "__nope__"})
        self.assertEqual(code, 200)
        self.assertIn("ok", j)

    def test_live_guard_removed(self):
        """盯播已拆到声音监控应用：相关接口在本应用里应全部 404。"""
        for path in ("/api/guard", "/api/script", "/api/guard/alert?id=x"):
            self.assertEqual(self.api(path)[0], 404)
        for path, payload in (("/api/guard/start", {}), ("/api/script/parse", {"text": "x"})):
            self.assertEqual(self.post(path, payload)[0], 404)

    def test_file_endpoint_blocks_outside_output(self):
        from urllib.parse import quote

        code, d = self.api_json("/api/file?path=" + quote(str(ROOT / "README.md")))
        self.assertIn("error", d)
        self.assertIn(code, (403, 404))

    def test_delete_session_rejects_outside_output(self):
        code, j = self.post("/api/delete_session", {"dir": str(ROOT)})
        self.assertEqual(code, 200)
        self.assertFalse(j["ok"])

    def test_unknown_api_404(self):
        code, body = self.api("/api/nope")
        self.assertEqual(code, 404)
        self.assertIn("error", json.loads(body))


class TestManager(unittest.TestCase):
    def test_cached_file_hits_and_invalidates(self):
        from gui.manager import Manager

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.txt"
            p.write_text("abc", encoding="utf-8")
            calls = []

            def fn(path):
                calls.append(1)
                return path.read_text(encoding="utf-8")

            self.assertEqual(Manager._cached_file(p, fn), "abc")
            self.assertEqual(Manager._cached_file(p, fn), "abc")
            self.assertEqual(len(calls), 1)
            p.write_text("abcd", encoding="utf-8")
            self.assertEqual(Manager._cached_file(p, fn), "abcd")
            self.assertEqual(len(calls), 2)
            self.assertIsNone(Manager._cached_file(Path(td) / "missing.txt", fn))

class TestDeleteSession(unittest.TestCase):
    @staticmethod
    def _close_log(mgr):
        fp = getattr(mgr, "_log_fp", None)
        if fp and not fp.closed:
            fp.close()
            mgr._log_fp = None

    def test_delete_session_removes_dir_and_guards(self):
        with tempfile.TemporaryDirectory() as td:
            mgr, out = make_manager(Path(td))
            try:
                self._close_log(mgr)
            except Exception:
                pass
            sdir = out / "主播甲" / "20261230_120000"
            sdir.mkdir(parents=True)
            (sdir / "a.mp4").write_bytes(b"0" * 2048)
            (sdir / "逐字稿.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nx\n", encoding="utf-8")
            # 越界与不存在都拒绝
            self.assertFalse(mgr.delete_session(str(out))["ok"])
            self.assertFalse(mgr.delete_session(str(Path(td)))["ok"])
            self.assertFalse(mgr.delete_session(str(out / "缺这个"))["ok"])
            # 正在转写/精转时拒绝
            mgr.asr_prog = {"dir": str(sdir.resolve()), "pct": 10, "name": "", "phase": "转写"}
            self.assertFalse(mgr.delete_session(str(sdir))["ok"])
            mgr.asr_prog = {"dir": "", "pct": 0, "name": "", "phase": ""}
            # 正常删除：目录消失，场次缓存清空
            r = mgr.delete_session(str(sdir))
            self.assertTrue(r["ok"], r)
            self.assertFalse(sdir.exists())
            self.assertEqual(mgr.sessions(), [])
            self._close_log(mgr)

    def test_delete_session_refuses_recording_dir(self):
        import asyncio
        from recorder.config import Anchor

        with tempfile.TemporaryDirectory() as td:
            mgr, out = make_manager(Path(td))
            sdir = out / "主播乙" / "20261230_130000"
            sdir.mkdir(parents=True)
            mgr.cfg = dataclasses.replace(mgr.cfg, anchors=[Anchor(name="主播乙", rid="999999")])
            mgr.state["999999"] = {"session_dir": str(sdir)}
            # 没有任务在跑时不受影响；把占位任务挂上模拟录制中
            mgr._tasks["999999"] = (None, None)  # type: ignore[assignment]
            try:
                r = mgr.delete_session(str(sdir))
                self.assertFalse(r["ok"])
                self.assertTrue(sdir.exists())
            finally:
                mgr._tasks.pop("999999", None)
                self._close_log(mgr)


if __name__ == "__main__":
    unittest.main()