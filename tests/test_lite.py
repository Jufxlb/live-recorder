"""简易版：只支持抖音、只录视频(标清/高清)或音频、只做纯转写。"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gui.lite_manager import (  # noqa: E402
    LITE_ERROR_CODES,
    LiteManager,
    chunk_state,
    classify_lite_exception,
    discard_bad_chunk,
)
from recorder.config import Anchor  # noqa: E402


def make_lite(base: Path):
    cfgp = base / "config" / "anchors.yaml"
    mgr = LiteManager(config_path=cfgp)
    out = base / "out"
    out.mkdir(parents=True, exist_ok=True)
    mgr.cfg = dataclasses.replace(mgr.cfg, output_dir=str(out), anchors=[])
    mgr._log_path = base / "app.log"
    mgr.logs.clear()
    return mgr, out, cfgp


class TestLiteConfig(unittest.TestCase):
    def test_defaults_are_simplified(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            mgr, _, _ = make_lite(Path(td))
            c = mgr.cfg
            self.assertIn(c.record_mode, ("audio", "video"))
            self.assertEqual(c.quality_order, ["SD1", "SD2"])
            self.assertFalse(c.proofread_enabled)
            self.assertEqual(c.transcribe_model, "small")
            self.assertTrue(c.asr_fast)
            self.assertEqual(c.offline_confirm, 1)
            self.assertFalse(c.notify_enabled)

    def test_non_douyin_anchors_are_dropped_on_load(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            cfgp = base / "config" / "anchors.yaml"
            cfgp.parent.mkdir(parents=True)
            cfgp.write_text(
                "defaults:\n  quality_order: [FULL_HD1, SD1, HD1]\n  record_mode: notify\n"
                "anchors:\n"
                "- {name: 快手间, rid: ks123, platform: kuaishou}\n"
                "- {name: 视频号, rid: 'https://x.flv', platform: shipinhao}\n"
                "- {name: 抖音间, rid: '123456', platform: douyin, quality: FULL_HD1, mode: notify}\n",
                encoding="utf-8")
            mgr = LiteManager(config_path=cfgp)
            self.assertEqual(mgr.cfg.record_mode, "video")
            self.assertEqual(set(mgr.cfg.quality_order), {"SD1", "SD2"})
            self.assertEqual([a.rid for a in mgr.cfg.anchors], ["123456"])
            self.assertEqual(mgr.cfg.anchors[0].quality, "")
            self.assertEqual(mgr.cfg.anchors[0].mode, "")


class TestLiteAnchorsAndSettings(unittest.TestCase):
    def test_add_rejects_other_platforms_and_stream_urls(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            mgr, _, _ = make_lite(Path(td))
            for bad in ("https://live.kuaishou.com/u/abc123",
                        "https://www.xiaohongshu.com/user/profile/abc",
                        "https://channels.weixin.qq.com/123",
                        "https://x.example.com/live.flv",
                        "快手直播间 abc"):
                r = mgr.add_from_text(bad)
                self.assertFalse(r.get("ok"), bad)

    def test_add_accepts_douyin_only(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            mgr, _, _ = make_lite(Path(td))
            with mock.patch("recorder.browser_lite.resolve_douyin_lite",
                            return_value={"ok": True, "rid": "123456789", "name": "测试直播间",
                                          "platform": "douyin"}) as ra:
                r = mgr.add_from_text("https://live.douyin.com/123456789")
            self.assertTrue(r["ok"], r)
            self.assertEqual(ra.call_args.kwargs.get("profile_dir") is not None, True)
            self.assertEqual([(a.rid, a.platform) for a in mgr.cfg.anchors],
                             [("123456789", "douyin")])
            self.assertIn("123456789", mgr.config_path.read_text(encoding="utf-8"))

    def test_save_anchors_filters_invalid(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            mgr, _, _ = make_lite(Path(td))
            r = mgr.save_anchors([
                {"name": "A", "rid": "123456", "platform": "kuaishou"},
                {"name": "B", "rid": "234567", "platform": "douyin", "mode": "notify", "quality": "FULL_HD1"},
                {"name": "C", "rid": "345678", "platform": "douyin", "mode": "audio", "quality": "SD2"},
            ])
            self.assertTrue(r["ok"])
            items = [(a.rid, a.mode, a.quality) for a in mgr.cfg.anchors]
            self.assertEqual(items, [("234567", "", ""), ("345678", "audio", "SD2")])

    def test_update_anchor_limits_mode_and_quality(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            mgr, _, _ = make_lite(Path(td))
            mgr.save_anchors([{"name": "A", "rid": "123456", "platform": "douyin"}])
            self.assertFalse(mgr.update_anchor("123456", quality="FULL_HD1")["ok"])
            self.assertFalse(mgr.update_anchor("123456", mode="notify")["ok"])
            self.assertTrue(mgr.update_anchor("123456", mode="audio", quality="SD2")["ok"])
            a = mgr.cfg.anchors[0]
            self.assertEqual((a.mode, a.quality), ("audio", "SD2"))
            self.assertTrue(mgr.remove_anchor("123456")["ok"])
            self.assertEqual(mgr.cfg.anchors, [])

    def test_settings_clamped(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            mgr, _, _ = make_lite(Path(td))
            mgr.save_settings({"record_mode": "notify", "quality": "FULL_HD1", "poll_seconds": 99999})
            self.assertEqual(mgr.cfg.record_mode, "video")
            self.assertEqual(mgr.cfg.quality_order, ["SD1", "SD2"])
            self.assertNotEqual(mgr.cfg.poll_seconds, 99999)
            mgr.save_settings({"record_mode": "audio", "quality": "SD2", "poll_seconds": 45,
                               "asr_fast": False})
            self.assertEqual(mgr.cfg.record_mode, "audio")
            self.assertEqual(mgr.cfg.quality_order, ["SD2", "SD1"])
            self.assertEqual(mgr.cfg.poll_seconds, 45)
            self.assertFalse(mgr.cfg.asr_fast)
            self.assertFalse(mgr.snapshot()["settings"]["asr_fast"])
            mgr.save_settings({"asr_model": "medium"})
            self.assertEqual(mgr.cfg.transcribe_model, "medium")
            self.assertEqual(mgr.snapshot()["settings"]["asr_model"], "medium")
            mgr.save_settings({"asr_model": "large-v3"})
            self.assertEqual(mgr.cfg.transcribe_model, "medium")

    def test_snapshot_shape(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            mgr, out, _ = make_lite(Path(td))
            mgr.save_anchors([{"name": "A", "rid": "123456", "platform": "douyin", "mode": "audio"}])
            mgr.cfg = dataclasses.replace(mgr.cfg, output_dir=str(out))
            sdir = out / "A" / "20261230_120000"
            sdir.mkdir(parents=True)
            (sdir / "meta.json").write_text(json.dumps({"anchor": "A", "mode": "audio", "duration_min": 2}),
                                            encoding="utf-8")
            (sdir / "a.m4a").write_bytes(b"0" * 1024)
            snap = mgr.snapshot()
            self.assertEqual(snap["meta"]["edition"], "简易版")
            a = snap["anchors"][0]
            self.assertEqual((a["mode"], a["quality"]), ("audio", ""))
            self.assertEqual(snap["sessions"][0]["has_txt"], False)
            self.assertEqual(snap["settings"]["output_path"], str(out))
            self.assertNotIn("alert_push_enabled", snap["settings"])


class TestLiteTranscribeOnly(unittest.TestCase):
    def test_process_dir_only_transcribes(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            mgr, out, _ = make_lite(Path(td))
            sdir = out / "A" / "20261230_120000"
            sdir.mkdir(parents=True)
            (sdir / "meta.json").write_text(json.dumps({"anchor": "A", "rid": "123456", "mode": "audio"}),
                                            encoding="utf-8")
            (sdir / "a.m4a").write_bytes(b"0" * 2048)

            def fake_transcribe(media, out_dir, cfg, log=print, progress=None):
                rows = [{"start": 0.0, "end": 5.0, "text": "你好"}]
                (Path(out_dir) / "逐字稿.txt").write_text("逐字稿\n\n你好\n", encoding="utf-8")
                (Path(out_dir) / "逐字稿.srt").write_text("1\n00:00:00,000 --> 00:00:05,000\n你好\n",
                                                        encoding="utf-8")
                return rows

            mgr._asr_lock = asyncio.Lock()
            with mock.patch("gui.lite_manager.asr_lite.transcribe", side_effect=fake_transcribe) as tr, \
                    mock.patch("gui.manager.split.run", side_effect=AssertionError("简易版不应生成话术成稿")), \
                    mock.patch("gui.manager.pf.run", side_effect=AssertionError("简易版不应精转")):
                asyncio.run(mgr._process_dir(sdir, "A", force=True))
            self.assertEqual(tr.call_count, 1)
            self.assertFalse((sdir / "话术成稿.md").exists())
            self.assertFalse((sdir / "校订记录.md").exists())
            self.assertTrue((sdir / "逐字稿.txt").exists())
            self.assertIn("转写完成", mgr.state["123456"]["asr"])


class TestLiteRecordingGuard(unittest.TestCase):
    def _anchor(self):
        return Anchor(name="测试间", rid="123456789", platform="douyin",
                      mode="video", quality="SD1")

    def _live_room(self):
        from types import SimpleNamespace
        return SimpleNamespace(live=True, raw_ok=True, status=2, title="t",
                               user_count="1", best_url=lambda order: "http://example/live.flv")

    def _offline_room(self):
        from types import SimpleNamespace
        return SimpleNamespace(live=False, raw_ok=True, status=4, title="", user_count="")

    def _patch_media(self, tmp: Path):
        def fake_merge(chunks, out_media, log=print):
            out_media.write_bytes(b"fake-mp4")
            return out_media

        return [
            mock.patch("gui.lite_manager.sess.find_resume", return_value=None),
            mock.patch("gui.lite_manager.ffrec.kill_orphans"),
            mock.patch("gui.lite_manager.ffrec.stop_chunk"),
            mock.patch("gui.lite_manager.ffrec.merge_chunks", side_effect=fake_merge),
            mock.patch("gui.lite_manager.ffrec.probe_duration", return_value=60.0),
            mock.patch("gui.lite_manager.ffrec.cleanup_chunks"),
            mock.patch("gui.lite_manager.LITE_END_POLL_SEC", 0.01),
            mock.patch("gui.lite_manager.LITE_RETRY_SEC", 0.01),
            mock.patch("gui.lite_manager.LITE_URL_RETRY_SEC", 0.01),
        ]

    def test_error_codes_and_bad_chunk_cleanup(self):
        import errno
        from gui.lite_manager import lite_error

        self.assertEqual(set(LITE_ERROR_CODES),
                         {"invalid_link", "offline", "stream_failed",
                          "disk_full", "permission", "network"})
        self.assertEqual(classify_lite_exception(PermissionError()), "permission")
        self.assertEqual(classify_lite_exception(OSError(errno.ENOSPC, "full")), "disk_full")
        self.assertEqual(classify_lite_exception(ConnectionError()), "network")
        self.assertEqual(classify_lite_exception(ValueError()), "stream_failed")
        self.assertEqual(lite_error("unknown")["code"], "stream_failed")

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = Path(td) / "chunk_000.ts"
            self.assertEqual(chunk_state(p), "missing")
            p.write_bytes(b"")
            self.assertEqual(discard_bad_chunk(p), "empty")
            self.assertFalse(p.exists())
            p.write_bytes(b"x" * 10)
            self.assertEqual(discard_bad_chunk(p), "invalid")
            self.assertFalse(p.exists())
            p.write_bytes(b"x" * 200_000)
            self.assertEqual(discard_bad_chunk(p), "valid")
            self.assertTrue(p.exists())

    def test_outer_watch_waits_for_live_then_records_one_session(self):
        from recorder import session as sess

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            mgr, _, _ = make_lite(Path(td))
            anchor = self._anchor()
            stop = asyncio.Event()
            mgr._fetch = mock.AsyncMock(side_effect=[self._offline_room(), self._live_room()])

            async def fake_record(*args, **kwargs):
                stop.set()

            mgr._lite_record_once = mock.AsyncMock(side_effect=fake_record)
            with mock.patch.object(sess, "_sleep", new=mock.AsyncMock()):
                asyncio.run(mgr._lite_watch(anchor, stop, lambda s: None))

            self.assertEqual(mgr._lite_record_once.await_count, 1)

    def test_manual_check_returns_visible_result_and_state(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            mgr, _, _ = make_lite(Path(td))
            with mock.patch("gui.lite_manager.Manager.check",
                            return_value={"live": False, "title": "", "user_count": ""}):
                ok = mgr.check("123456")
            self.assertTrue(ok["ok"])
            self.assertEqual(mgr.state["123456"]["asr"], "未开播")
            self.assertEqual(mgr.state["123456"]["last_check"][2], ":")

            with mock.patch("gui.lite_manager.Manager.check",
                            return_value={"error": "Connection timed out"}):
                bad = mgr.check("123456")
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["code"], "network")
            self.assertEqual(mgr.state["123456"]["error_code"], "network")

    def test_explicit_offline_finalizes_session(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            mgr, out, _ = make_lite(base)
            mgr.cfg = dataclasses.replace(mgr.cfg, output_dir=str(out), keep_ts=True,
                                         poll_seconds=30, chunk_minutes=30, disk_min_gb=0)
            mgr._process_dir = mock.AsyncMock()
            anchor = self._anchor()
            stop = asyncio.Event()
            fetch = mock.AsyncMock(side_effect=[self._live_room(), self._offline_room()])
            mgr._fetch = fetch

            def fake_record(url, out_ts, limit, log=print, mode="video", headers=""):
                Path(out_ts).write_bytes(b"x" * 200_000)
                import time
                time.sleep(0.05)
                return 0

            patches = self._patch_media(base)
            [p.start() for p in patches]
            try:
                with mock.patch("gui.lite_manager.ffrec.record_chunk", side_effect=fake_record):
                    asyncio.run(mgr._lite_record_once(anchor, stop, lambda s: None))
            finally:
                for p in patches:
                    p.stop()

            sdirs = list(out.glob("测试间/*"))
            self.assertEqual(len(sdirs), 1)
            sdir = sdirs[0]
            meta = json.loads((sdir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["stop"], "直播结束")
            self.assertEqual(meta["chunks"], 1)
            self.assertTrue((sdir / f"{sdir.name}.mp4").exists())
            metrics = (sdir / "录制指标.jsonl").read_text(encoding="utf-8")
            self.assertIn("live_detected", metrics)
            self.assertIn("chunk_saved", metrics)
            self.assertIn("finalized", metrics)

    def test_ffmpeg_kill_and_network_retry_continues_same_session(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            mgr, out, _ = make_lite(base)
            mgr.cfg = dataclasses.replace(mgr.cfg, output_dir=str(out), keep_ts=True,
                                         poll_seconds=30, chunk_minutes=30, disk_min_gb=0)
            mgr._process_dir = mock.AsyncMock()
            anchor = self._anchor()
            stop = asyncio.Event()
            state = {"network_down": True, "record_calls": 0}

            async def fake_fetch(anchor_obj, retries=2):
                if state["network_down"] and state["record_calls"] == 1:
                    raise ConnectionError("network reset")
                if state["record_calls"] >= 2:
                    stop.set()
                return self._live_room()

            mgr._fetch = fake_fetch

            def fake_record(url, out_ts, limit, log=print, mode="video", headers=""):
                import time
                state["record_calls"] += 1
                Path(out_ts).write_bytes(b"x" * 200_000)
                if state["record_calls"] == 1:
                    state["network_down"] = False
                time.sleep(0.03)
                return 1 if state["record_calls"] == 1 else 0

            patches = self._patch_media(base)
            [p.start() for p in patches]
            try:
                with mock.patch("gui.lite_manager.ffrec.record_chunk", side_effect=fake_record) as rec:
                    asyncio.run(mgr._lite_record_once(anchor, stop, lambda s: None))
                    self.assertEqual(rec.call_count, 2)
            finally:
                for p in patches:
                    p.stop()

            sdir = next(out.glob("测试间/*"))
            meta = json.loads((sdir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["chunks"], 2)
            self.assertTrue((sdir / "chunk_000.ts").exists())
            self.assertTrue((sdir / "chunk_001.ts").exists())

    def test_zero_byte_chunk_is_deleted_and_no_meta(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            mgr, out, _ = make_lite(base)
            mgr.cfg = dataclasses.replace(mgr.cfg, output_dir=str(out), keep_ts=True,
                                         poll_seconds=30, chunk_minutes=30, disk_min_gb=0)
            mgr._process_dir = mock.AsyncMock()
            anchor = self._anchor()
            stop = asyncio.Event()
            mgr._fetch = mock.AsyncMock(return_value=self._live_room())

            def fake_record(url, out_ts, limit, log=print, mode="video", headers=""):
                Path(out_ts).write_bytes(b"")
                stop.set()
                return 1

            patches = self._patch_media(base)
            [p.start() for p in patches]
            try:
                with mock.patch("gui.lite_manager.ffrec.record_chunk", side_effect=fake_record):
                    asyncio.run(mgr._lite_record_once(anchor, stop, lambda s: None))
            finally:
                for p in patches:
                    p.stop()

            sdir = next(out.glob("测试间/*"))
            self.assertFalse((sdir / "chunk_000.ts").exists())
            self.assertFalse((sdir / "meta.json").exists())


class TestDouyinShareParse(unittest.TestCase):
    def test_reflow_page_extracts_escaped_web_rid_and_title(self):
        from recorder.browser_lite import parse_share_page

        final = "https://webcast.amemv.com/douyin/webcast/reflow/1111111111111111111"
        page = (
            '<input type="hidden" name="shareTitle" value="示例直播间的直播">'
            '<script>{"owner":{"nickname":"示例直播间"},'
            r'\"webRid\":\"111111111111\"}</script>'
        )
        rid, name = parse_share_page(final, page)
        self.assertEqual(rid, "111111111111")
        self.assertEqual(name, "示例直播间")

    def test_escaped_live_url_is_normalized(self):
        from recorder.browser_lite import parse_share_page

        rid, _ = parse_share_page("", r'{"url":"https:\/\/live.douyin.com\/222222222222?x=1"}')
        self.assertEqual(rid, "222222222222")


class TestLitePage(unittest.TestCase):
    def test_page_is_simplified(self):
        from gui import lite_server as ls
        html = ls.PAGE
        for tab in ('data-tab="ov"', 'data-tab="se"', 'data-tab="st"'):
            self.assertIn(tab, html)
        for gone in ("精转", "话术成稿", "违禁词", "FULL_HD1", "HD1", "仅提醒"):
            self.assertNotIn(gone, html, gone)
        for need in ("标清 540p", "高清 720p", "仅录音", "录画面", "转写", "首次切换时下载",
                     "快速（推荐）", "均衡（重要场次）", "181MB", "514MB", "高准确",
                     "预计剩余", "eta_deadline"):
            self.assertIn(need, html)


class TestPctEta(unittest.TestCase):
    def test_eta_from_linear_progress(self):
        from gui.lite_manager import PctEta

        eta = PctEta(target_pct=99)
        self.assertIsNone(eta.update(0, now=100.0))
        self.assertIsNone(eta.update(10, now=100.4))  # 样本时间太短，先不估算
        deadline = eta.update(50, now=110.0)
        self.assertIsNotNone(deadline)
        # 10 秒完成 50%，剩余 49% 约 9.8 秒
        self.assertAlmostEqual(deadline - 110.0, 9.8, delta=0.2)
        self.assertAlmostEqual(eta.remaining(now=115.0), 4.8, delta=0.2)

    def test_complete_and_reset(self):
        from gui.lite_manager import PctEta

        eta = PctEta(target_pct=99)
        eta.update(0, now=0.0)
        eta.update(50, now=10.0)
        self.assertEqual(eta.update(99, now=20.0), 20.0)
        self.assertEqual(eta.remaining(now=21.0), 0.0)
        eta.reset()
        self.assertIsNone(eta.deadline)


class TestSimplifiedChinese(unittest.TestCase):
    def test_traditional_text_is_converted(self):
        from recorder.asr_lite import conversion_error, to_simplified

        text = to_simplified("我們都是有經過認證的寶寶")
        self.assertEqual(text, "我们都是有经过认证的宝宝")
        self.assertIsNone(conversion_error())

    def test_builtin_link_homophone_fix(self):
        from recorder.asr_lite import apply_fixes

        self.assertIn("4号链接第4个选项", apply_fixes("4号令姐第4个选项"))


class TestLiteAsrArgs(unittest.TestCase):
    def test_fast_and_balanced_decode_args(self):
        from recorder.asr_lite import decode_args, model_file

        fast = decode_args(True)
        balanced = decode_args(False)
        self.assertEqual(fast[:4], ["-bs", "1", "-bo", "1"])
        self.assertIn("-nf", fast)
        self.assertEqual(balanced, ["-bs", "5", "-bo", "5"])
        self.assertEqual(model_file("small"), "ggml-small-q5_1.bin")
        self.assertEqual(model_file("medium"), "ggml-medium-q5_0.bin")


if __name__ == "__main__":
    unittest.main()
