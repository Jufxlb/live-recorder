"""录制内核的纯逻辑回归：命名模板、链接解析、平台识别、时段、精转把关、推送、话术成稿。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from recorder import naming, linkparse, platforms, proofread as pf, split, notify  # noqa: E402
from recorder import session as sess  # noqa: E402
from recorder import config as cfgmod  # noqa: E402


# --------------------------------------------------------------------- 命名模板
class TestNaming(unittest.TestCase):
    WHEN = datetime(2026, 12, 19, 20, 11, 20)

    def test_empty_rule_falls_back(self):
        self.assertEqual(naming.render("", "谷本", "标题", self.WHEN, ".mp4", "fallback.mp4"), "fallback.mp4")

    def test_tokens_and_sanitize(self):
        name = naming.render("$nickname_$date_$time", "谷本/日记", "双十二 直播:专场",
                             self.WHEN, ".mp4", "fb.mp4")
        self.assertEqual(name, "谷本_日记_2026-12-19_201120.mp4")
        name2 = naming.render("$title", "x", "直播:专场*?", self.WHEN, ".mp4", "fb.mp4")
        self.assertEqual(name2, "直播_专场.mp4")

    def test_ext_not_duplicated(self):
        self.assertEqual(naming.render("$nickname.mp4", "x", "", self.WHEN, ".mp4", "fb.mp4"), "x.mp4")

    def test_safe_limit(self):
        self.assertEqual(len(naming.safe("a" * 100)), 60)
        self.assertEqual(naming.safe('a/b:c*d?"e<f>g|h'), "a_b_c_d_e_f_g_h")


# --------------------------------------------------------------------- 链接 / 平台
class TestLinkAndPlatform(unittest.TestCase):
    def test_extract_share_text(self):
        r = linkparse.extract("【示例主播】正在直播，来和我一起支持Ta吧。https://v.douyin.com/abcDEF/")
        self.assertEqual(r["name"], "示例主播")
        self.assertEqual(r["url"], "https://v.douyin.com/abcDEF")
        self.assertEqual(r["rid"], "")

    def test_extract_live_url_and_bare_rid(self):
        r = linkparse.extract("https://live.douyin.com/123456789?room_id=1")
        self.assertEqual(r["rid"], "123456789")
        self.assertEqual(linkparse.extract("12345678")["rid"], "12345678")
        r3 = linkparse.extract("示例主播正在直播 https://live.douyin.com/987654")
        self.assertEqual((r3["rid"], r3["name"]), ("987654", "示例主播"))

    def test_detect_platform(self):
        cases = {
            "https://www.xiaohongshu.com/livestream/123": "xiaohongshu",
            "https://live.kuaishou.com/u/abc123": "kuaishou",
            "https://channels.weixin.qq.com/xxx": "shipinhao",
            "https://live.douyin.com/123456": "douyin",
            "1234567890123456789": "xiaohongshu",
            "12345678": "douyin",
            "0123456789abcdef01234567": "xiaohongshu",
            "abc123": "kuaishou",
            "https://foo.bar/live/1.flv": "shipinhao",
            "https://foo.xhscdn.com/live/x.flv": "xiaohongshu",
            "https://x.kuaishou.com/live/x.flv": "kuaishou",
            "": "",
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(platforms.detect(text), want)

    def test_norm_and_label(self):
        self.assertEqual(platforms.norm_platform("ks"), "kuaishou")
        self.assertEqual(platforms.norm_platform("小红书"), "xiaohongshu")
        self.assertEqual(platforms.norm_platform("weixin"), "shipinhao")
        self.assertEqual(platforms.norm_platform("dy"), "douyin")
        self.assertEqual(platforms.norm_platform("unknown"), "")
        self.assertEqual(platforms.label("kuaishou"), "快手")
        self.assertEqual(platforms.label(""), "抖音")

    def test_is_stream_url(self):
        self.assertTrue(platforms.is_stream_url("http://a/b.flv?sign=1"))
        self.assertTrue(platforms.is_stream_url("http://a/b.m3u8"))
        self.assertFalse(platforms.is_stream_url("http://a/b.mp4"))

    def test_parse_ks_state(self):
        state = {"liveroom": {"playList": [{
            "id": "room1", "isLiving": True, "title": "直播标题", "userCount": "123",
            "author": {"name": "主播甲"},
            "liveStream": {"playUrls": {"h264": {"adaptationSet": {"representation": [
                {"url": "http://a/low.flv", "bitrate": "800"},
                {"url": "http://a/high.flv", "bitrate": "2500"},
            ]}}}},
        }]}}
        info = platforms.parse_ks_state(state, "ksrid")
        self.assertTrue(info.live)
        self.assertEqual(info.host_name, "主播甲")
        self.assertEqual(info.user_count, "123")
        self.assertEqual(info.flv.get("FULL_HD1"), "http://a/high.flv")
        self.assertEqual(info.flv.get("HD1"), "http://a/low.flv")
        off = platforms.parse_ks_state({"liveroom": {"playList": [{"id": "r", "isLiving": False}]}}, "ksrid")
        self.assertFalse(off.live)
        self.assertEqual(off.flv, {})
        empty = platforms.parse_ks_state({}, "ksrid")
        self.assertFalse(empty.live)
        self.assertTrue(empty.raw_ok)

    def test_parse_xhs_room(self):
        dl = ("xhsdiscover://live?room_id=123&flvUrl=http%3A%2F%2Flive.flv"
              "&host_nickname=%E4%B8%BB%E6%92%AD%E4%B9%99")
        data = {"data": {"room_info": {"status": 2, "room_id": "123", "room_title": "标题",
                                       "deeplink": dl},
                         "host_info": {"nick_name": "主播乙"}}}
        info = platforms.parse_xhs_room(data, "123")
        self.assertTrue(info.live)
        self.assertEqual(info.host_name, "主播乙")
        self.assertEqual(info.flv.get("SD1"), "http://live.flv")
        self.assertTrue(info.hls.get("SD1", "").endswith(".m3u8"))
        off = platforms.parse_xhs_room({"data": {"room_info": {"status": 0}}}, "123")
        self.assertFalse(off.live)
        self.assertEqual(off.flv, {})
        # 带 deeplink 的回放房（标题含“回放”）即使 status=2 也不算在播
        dl2 = "xhsdiscover://live?room_id=123&flvUrl=http%3A%2F%2Fold.flv"
        rep = platforms.parse_xhs_room(
            {"data": {"room_info": {"status": 2, "room_title": "直播回放", "deeplink": dl2}}}, "123")
        self.assertFalse(rep.live)
        self.assertEqual(rep.flv, {})


# --------------------------------------------------------------------- 时段
class TestWatchWindow(unittest.TestCase):
    def test_windows(self):
        W, D = sess._in_window, datetime
        self.assertTrue(W("", D(2026, 1, 1, 3, 0)))
        self.assertTrue(W("08:00-02:00", D(2026, 1, 1, 1, 0)))       # 跨零点凌晨
        self.assertFalse(W("08:00-02:00", D(2026, 1, 1, 3, 0)))
        self.assertTrue(W("08:00-02:00", D(2026, 1, 1, 10, 0)))
        self.assertTrue(W("09:00-18:00", D(2026, 1, 1, 12, 0)))
        self.assertFalse(W("09:00-18:00", D(2026, 1, 1, 20, 0)))
        self.assertTrue(W("08：00-02：00", D(2026, 1, 1, 1, 0)))     # 全角冒号
        self.assertTrue(W("09:00-09:00", D(2026, 1, 1, 20, 0)))      # 起止相同=全天
        self.assertTrue(W("坏格式", D(2026, 1, 1, 20, 0)))            # 解析失败不拦


# --------------------------------------------------------------------- 精转把关
class TestProofread(unittest.TestCase):
    def test_judge_change_accepts_small_fix(self):
        ok, why = pf.judge_change("我们今天给大家介绍一款很好用的面霜",
                                  "我们今天给大家介绍一款非常好用的面霜", 0.9)
        self.assertTrue(ok, why)

    def test_judge_change_accepts_punctuation_only(self):
        self.assertTrue(pf.judge_change("这个面霜很好用", "这个面霜很好用。", 0.9)[0])

    def test_judge_change_rejects(self):
        J = pf.judge_change
        self.assertFalse(J("今天天气很好", "今天天气很好", 0.9)[0])                    # 没有改动
        self.assertFalse(J("", "x", 0.9)[0])                                        # 空文本
        self.assertFalse(J("这", "这这", 0.5)[0])                                    # 置信度低
        self.assertIn("置信度", J("这", "这这", 0.5)[1])
        self.assertFalse(J("今天天气很好", "今天天气很好我们出去玩吧", 0.95)[0])        # 长度变化过大
        self.assertIn("长度变化", J("今天天气很好", "今天天气很好我们出去玩吧", 0.95)[1])
        self.assertIn("改动太大", J("这个面霜很好用", "这个洗面奶很不错", 0.95)[1])
        # 改字比例过高（36%）→ 拒绝
        ok, why = J("我们今天来给大家介绍一下这款面霜产品今天特价",
                    "我们今天来给大家介绍一下这个品牌今天特别便宜", 0.95)
        self.assertFalse(ok)
        self.assertIn("改字比例", why)
        # 改字 29% 且置信度不够 0.9 → 留人工确认
        ok, why = J("一二三四五六七八九十十一十二", "一二三四五六七八九十甲乙丙丁", 0.85)
        self.assertFalse(ok)
        self.assertIn("置信度只有 0.85", why)

    def test_enabled_flag(self):
        self.assertTrue(pf.enabled(SimpleNamespace(proofread_enabled=True, ark_api_key="k")))
        self.assertFalse(pf.enabled(SimpleNamespace(proofread_enabled=True, ark_api_key="")))
        self.assertFalse(pf.enabled(SimpleNamespace(proofread_enabled=False, ark_api_key="k")))

    def test_parse_json(self):
        self.assertEqual(pf._parse_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(pf._parse_json('前提说明 {"a": [1, 2]} 后记'), {"a": [1, 2]})
        self.assertIsNone(pf._parse_json("不是 json"))
        self.assertIsNone(pf._parse_json(""))


# --------------------------------------------------------------------- 推送
def _cfg(**kw):
    base = dict(
        notify_enabled=False, notify_webhook="", notify_type="feishu", notify_at_all=True,
        notify_events=["all"], notify_start_tpl="", notify_end_tpl="",
        alert_push_enabled=False, alert_push_type="", alert_push_webhook="",
        alert_push_levels="red", alert_push_cooldown=60,
    )
    base.update(kw)
    return SimpleNamespace(**base)


class TestNotify(unittest.TestCase):
    def test_render_template(self):
        c = _cfg(notify_start_tpl="开播了：{room} · {title}")
        self.assertEqual(notify.render(c, "live", "默认", {"room": "谷本", "title": "专场"}),
                         "开播了：谷本 · 专场")
        self.assertEqual(notify.render(_cfg(), "live", "默认", {}), "默认")
        c3 = _cfg(notify_end_tpl="收工 {minutes} 分钟 {mb}MB")
        self.assertEqual(notify.render(c3, "end", "默认", {"minutes": 30, "mb": 12.5}),
                         "收工 30 分钟 12.5MB")

    def test_split_urls(self):
        self.assertEqual(notify.split_urls("a,b，c d"), ["a", "b", "c", "d"])
        self.assertEqual(notify.split_urls("  "), [])

    def test_payload_for_types(self):
        fe = notify.payload_for(_cfg(notify_type="feishu", notify_at_all=True), "live", "hi")
        self.assertEqual(fe["msg_type"], "text")
        self.assertEqual(fe["content"]["text"], "【开播】hi\n<at user_id=\"all\">所有人</at>")
        fe2 = notify.payload_for(_cfg(notify_type="feishu", notify_at_all=False), "end", "hi")
        self.assertNotIn("<at", fe2["content"]["text"])
        wc = notify.payload_for(_cfg(notify_type="wecom", notify_at_all=True), "end", "hi")
        self.assertEqual(wc, {"msgtype": "text", "text": {"content": "【收工】hi", "mentioned_list": ["@all"]}})
        js = notify.payload_for(_cfg(notify_type="json"), "live", "hi")
        self.assertEqual((js["event"], js["text"]), ("live", "hi"))

    def test_alert_levels_and_conf(self):
        self.assertEqual(notify.alert_levels(_cfg()), {"red"})
        self.assertEqual(notify.alert_levels(_cfg(alert_push_levels="red,yellow")), {"red", "yellow"})
        self.assertEqual(notify.alert_levels(_cfg(alert_push_levels="red，yellow")), {"red", "yellow"})
        self.assertEqual(notify.alert_conf(_cfg(notify_type="wecom", notify_webhook="u1")), ("wecom", ["u1"]))
        self.assertEqual(
            notify.alert_conf(_cfg(notify_type="wecom", notify_webhook="u1", alert_push_type="bark",
                                   alert_push_webhook="key1,key2")),
            ("bark", ["key1", "key2"]))

    def test_alert_text_and_payload(self):
        rec = {"level": "red", "word": "最好", "sentence": "这个最好", "wall": "2026-12-19 20:00:00",
               "delay_sec": 8.5}
        txt = notify.alert_text(rec, "谷本")
        self.assertTrue(txt.startswith("【违禁词·红级】最好"))
        self.assertIn("主播：谷本", txt)
        self.assertIn("原文：这个最好", txt)
        self.assertIn("延迟 8.5s", txt)
        fe = notify.alert_payload(_cfg(alert_push_type="feishu"), rec, "谷本", txt)
        self.assertEqual(fe["msg_type"], "text")
        bark = notify.alert_payload(_cfg(alert_push_type="bark"), rec, "谷本", txt)
        self.assertEqual(bark["title"], "违禁词·红级：最好")
        self.assertEqual((bark["level"], bark["sound"]), ("critical", "alarm"))
        bark2 = notify.alert_payload(_cfg(alert_push_type="bark"), dict(rec, level="yellow"), "谷本", txt)
        self.assertEqual((bark2["level"], bark2["sound"]), ("active", "minuet"))
        js = notify.alert_payload(_cfg(alert_push_type="json"), rec, "谷本", txt)
        self.assertEqual((js["event"], js["word"], js["anchor"]), ("alert", "最好", "谷本"))

    def test_bark_url(self):
        self.assertEqual(notify._bark_url("abc"), "https://api.day.app/abc")
        self.assertEqual(notify._bark_url("https://api.day.app/abc/"), "https://api.day.app/abc")

    def test_fire_alert_skips(self):
        rec = {"level": "red", "word": "x"}
        self.assertFalse(notify.fire_alert(_cfg(alert_push_enabled=False), rec))
        self.assertFalse(notify.fire_alert(_cfg(alert_push_enabled=True, alert_push_levels="red",
                                                    alert_push_webhook="http://127.0.0.1:1/x"),
                                           {"level": "yellow", "word": "x"}))
        self.assertFalse(notify.fire_alert(_cfg(alert_push_enabled=True, alert_push_webhook=""), rec))


# --------------------------------------------------------------------- 配置 / 话术成稿
class TestConfigAndSplit(unittest.TestCase):
    def test_anchor_safe_name_and_dict(self):
        a = cfgmod.Anchor(name="谷本/日记 官方", rid="123456", platform="kuaishou")
        self.assertEqual(a.safe_name, "谷本_日记_官方")
        self.assertEqual(a.to_dict(), {"name": "谷本/日记 官方", "rid": "123456", "platform": "kuaishou"})
        self.assertEqual(cfgmod.Anchor(name="", rid="123456").safe_name, "123456")
        b = cfgmod.Anchor(name="x", rid="1", disabled=True, window="08:00-02:00")
        self.assertEqual(b.to_dict(), {"name": "x", "rid": "1", "window": "08:00-02:00",
                                      "platform": "douyin", "disabled": True})

    def test_load_project_config(self):
        st = cfgmod.load()
        self.assertTrue(st.anchors)
        for a in st.anchors:
            self.assertIn(a.platform, ("douyin", "kuaishou", "xiaohongshu", "shipinhao"))

    def test_settings_output_path(self):
        with tempfile.TemporaryDirectory() as td:
            st = cfgmod.Settings(output_dir=td)
            self.assertEqual(st.path("主播", "场次"), Path(td) / "主播" / "场次")

    def test_split_build_and_run(self):
        rows = [{"start": i * 6.0, "end": i * 6.0 + 5.5, "text": t} for i, t in enumerate([
            "欢迎来到直播间，今天我们给大家介绍这款蛋白粉。",
            "这款蛋白粉是低GI的，适合控糖人群。",
            "我们品牌是浙江大学校友创立的。",
            "现在下单还有优惠，买三送一。",
            "最后提醒一下，拍完就下架了。",
        ])]
        data = split.build(rows, "测试场")
        self.assertEqual(data["stats"]["modules_total"], 19)
        self.assertGreaterEqual(data["stats"]["modules_covered"], 1)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            split.run(rows, out, "测试场")
            for fn in ("话术成稿.json", "话术成稿.md", "raw_话术库.json"):
                self.assertTrue((out / fn).exists(), fn)
            saved = json.loads((out / "话术成稿.json").read_text(encoding="utf-8"))
            self.assertIn("stats", saved)
            self.assertNotIn("sentences", saved)


if __name__ == "__main__":
    unittest.main()