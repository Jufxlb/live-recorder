"""事件推送：飞书群机器人 / 通用 webhook。

设计原则：
- 推送是旁路，任何时候都不能影响录制主流程（失败只写日志）；
- 走后台线程，不阻塞事件循环；
- 飞书格式与"小绿点"一致（msg_type=text，可选 @所有人），群里直接能看。
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request

EVENT_LABEL = {
    "live": "开播",
    "rec": "开录",
    "end": "收工",
    "error": "异常",
}


def render(cfg, event: str, default: str, ctx: dict) -> str:
    """按设置里的文案模板渲染；没配模板就用内置文案。

    占位符：{room} 直播间、{title} 直播标题、{time} 当前时间、{url} 直播间地址、
    {minutes} 本场时长、{mb} 本场大小、{stop} 收工原因。
    """
    tpl = ""
    if event == "live":
        tpl = getattr(cfg, "notify_start_tpl", "") or ""
    elif event == "end":
        tpl = getattr(cfg, "notify_end_tpl", "") or ""
    if not tpl.strip():
        return default
    out = tpl
    for k, v in (ctx or {}).items():
        out = out.replace("{" + str(k) + "}", "" if v is None else str(v))
    return out


def _post(url: str, payload: dict, log=print) -> bool:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json; charset=utf-8"}
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            body = r.read(300).decode("utf-8", "ignore")
            if r.status >= 300:
                log(f"[notify] HTTP {r.status} {body[:120]}")
            return r.status < 300
    except Exception as e:
        log(f"[notify] 推送失败: {e!r}")
        return False


def payload_for(cfg, event: str, text: str) -> dict:
    if cfg.notify_type == "feishu":
        body = f"【{EVENT_LABEL.get(event, event)}】{text}"
        if cfg.notify_at_all:
            body += '\n<at user_id="all">所有人</at>'
        return {"msg_type": "text", "content": {"text": body}}
    if cfg.notify_type == "wecom":
        # 企业微信群机器人：text 消息，@所有人靠 mentioned_list
        body = f"【{EVENT_LABEL.get(event, event)}】{text}"
        t = {"content": body}
        if cfg.notify_at_all:
            t["mentioned_list"] = ["@all"]
        return {"msgtype": "text", "text": t}
    return {
        "event": event,
        "text": text,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def split_urls(raw: str) -> list[str]:
    """一个输入框里可以填多个 webhook，用英文或中文逗号隔开。"""
    return [u for u in re.split(r"[,，\s]+", (raw or "").strip()) if u]


def fire(cfg, event: str, text: str, log=print) -> None:
    """按配置异步推送一条事件；多个 webhook 逐个发，互不影响。"""
    if not getattr(cfg, "notify_enabled", False) or not getattr(cfg, "notify_webhook", ""):
        return
    events = getattr(cfg, "notify_events", None) or ["all"]
    if "all" not in events and event not in events:
        return
    payload = payload_for(cfg, event, text)
    for url in split_urls(cfg.notify_webhook):
        threading.Thread(target=_post, args=(url, payload, log), daemon=True).start()


# ---------- 违禁词告警推送 ----------

LEVEL_LABEL = {"red": "红级", "yellow": "黄级", "gray": "灰级"}


def alert_levels(cfg) -> set[str]:
    raw = str(getattr(cfg, "alert_push_levels", "red") or "red").replace("，", ",")
    return {x.strip() for x in raw.split(",") if x.strip()} or {"red"}


def alert_conf(cfg) -> tuple[str, list[str]]:
    """告警推送用哪个通道、发到哪些地址：单独填了就用单独的，留空沿用事件推送那套。"""
    typ = (str(getattr(cfg, "alert_push_type", "") or "").strip()
           or str(getattr(cfg, "notify_type", "feishu") or "feishu").strip() or "feishu")
    raw = str(getattr(cfg, "alert_push_webhook", "") or "").strip() or str(getattr(cfg, "notify_webhook", "") or "")
    return typ, split_urls(raw)


def alert_text(rec: dict, name: str = "") -> str:
    """手机推送正文：一眼能看懂谁、说了什么、什么时候。"""
    lv = LEVEL_LABEL.get(str(rec.get("level", "")), str(rec.get("level", "")))
    word = str(rec.get("word", "")).strip()
    sent = str(rec.get("sentence") or rec.get("context") or "").strip()
    if len(sent) > 140:
        sent = sent[:140] + "…"
    lines = [f"【违禁词·{lv}】{word}"]
    if name:
        lines.append(f"主播：{name}")
    if sent:
        lines.append(f"原文：{sent}")
    tail = str(rec.get("wall") or time.strftime("%Y-%m-%d %H:%M:%S"))
    if rec.get("delay_sec"):
        tail += f" · 延迟 {rec['delay_sec']}s"
    if rec.get("note"):
        tail += f"\n{rec['note']}"
    lines.append(tail)
    return "\n".join(lines)


def alert_payload(cfg, rec: dict, name: str, text: str) -> dict:
    typ, _ = alert_conf(cfg)
    if typ == "feishu":
        return {"msg_type": "text", "content": {"text": text}}
    if typ == "wecom":
        return {"msgtype": "text", "text": {"content": text}}
    if typ == "bark":
        # Bark（iPhone）：标题短、正文全；红级用 critical 打破静音/勿扰
        lv = str(rec.get("level", ""))
        title = f"违禁词·{LEVEL_LABEL.get(lv, lv)}：{rec.get('word', '')}"
        body = alert_text(rec, name)
        return {
            "title": title, "body": body, "group": "直播违禁词",
            "level": "critical" if lv == "red" else "active",
            "sound": "alarm" if lv == "red" else "minuet",
            "isArchive": 1,
        }
    return {
        "event": "alert", "text": text, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "level": rec.get("level", ""), "word": rec.get("word", ""),
        "sentence": rec.get("sentence", ""), "anchor": name,
    }


def _bark_url(url: str) -> str:
    """Bark 的地址可以是完整设备地址（https://api.day.app/xxxx），也可以只填那串 key。"""
    u = (url or "").strip().rstrip("/")
    if not re.match(r"^https?://", u, re.I):
        u = "https://api.day.app/" + u.lstrip("/")
    return u


def send_alert(cfg, rec: dict, name: str = "", log=print) -> tuple[bool, str]:
    """同步发一条告警推送。返回 (是否至少成功一个, 失败说明)。"""
    typ, urls = alert_conf(cfg)
    if not urls:
        return False, "没填推送地址（告警推送地址和事件推送 webhook 都是空的）"
    text = alert_text(rec, name)
    payload = alert_payload(cfg, rec, name, text)
    ok_any, errs = False, []
    for url in urls:
        if typ == "bark":
            url = _bark_url(url)
        ok = _post(url, payload, log)
        ok_any = ok_any or ok
        if not ok:
            errs.append(url[:48])
    return ok_any, ("" if ok_any else "发送失败：" + "、".join(errs))


def fire_alert(cfg, rec: dict, name: str = "", log=print, on_result=None) -> bool:
    """异步推一条违禁词告警；开关关着、等级不在范围、没配地址都直接跳过。"""
    if not getattr(cfg, "alert_push_enabled", False):
        return False
    if str(rec.get("level", "")) not in alert_levels(cfg):
        return False
    _, urls = alert_conf(cfg)
    if not urls:
        return False

    def _go():
        ok = False
        err = ""
        try:
            ok, err = send_alert(cfg, rec, name, log)
            if ok:
                log(f"[alert-push] 已推送：{rec.get('level')} · {rec.get('word')}")
            elif err:
                log(f"[alert-push] {err}")
        except Exception as e:
            err = repr(e)
            log(f"[alert-push] 异常：{e!r}")
        if on_result:
            try:
                on_result(bool(ok), err)
            except Exception:
                pass

    threading.Thread(target=_go, daemon=True).start()
    return True


_SOUND = {"live": "SystemAsterisk", "end": "SystemNotification"}


def sound(cfg, kind: str) -> None:
    """本地提示音：开播一声、收工一声，不依赖任何推送通道。

    用 Windows 自带的事件声音别名，不必额外带音频文件；非 Windows 静默跳过。
    播放放到后台线程，避免个别声卡驱动卡住录制线程。
    """
    if not getattr(cfg, "sound_enabled", True):
        return
    alias = _SOUND.get(kind)
    if not alias:
        return

    def _play():
        try:
            import winsound

            winsound.PlaySound(alias, winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception:
            try:
                import winsound

                winsound.MessageBeep()
            except Exception:
                pass

    threading.Thread(target=_play, daemon=True).start()
