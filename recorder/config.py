"""配置加载：anchors.yaml -> 结构化对象"""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

if getattr(sys, "frozen", False):      # PyInstaller 打包后，配置/输出要落在 exe 旁边
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent.parent


def _non_c_drive(min_free_gb: float = 3.0) -> str:
    """跟安装包同一套规则：D 起第一个「可写、剩余 ≥3GB」的非 C 盘，找不到返回空。"""
    for ch in "DEFGHIJKLMNOPQRSTUVWXYZ":
        root = Path(f"{ch}:\\")
        if not root.exists():
            continue
        try:
            if shutil.disk_usage(str(root)).free < min_free_gb * (1024 ** 3):
                continue
            probe = root / ".recorder_probe"
            probe.write_bytes(b"1")
            probe.unlink()
        except Exception:
            continue
        return f"{ch}:\\"
    return ""


_DEFAULT_ROOT: Path | None = None


def default_output_root() -> Path:
    """安装版：录制/转写默认落非 C 盘（<盘>:\抖音直播录制器），没有可用非 C 盘才回文档。"""
    global _DEFAULT_ROOT
    if _DEFAULT_ROOT is not None and (not getattr(sys, "frozen", False) or _DEFAULT_ROOT.parent.exists()):
        return _DEFAULT_ROOT
    lite = os.environ.get("RECORDER_EDITION", "").strip().lower() == "lite"
    if getattr(sys, "frozen", False):
        drive = _non_c_drive()
        if drive:
            _DEFAULT_ROOT = Path(drive) / ("抖音直播录制器_简易版" if lite else "抖音直播录制器")
        else:
            home = Path(os.environ.get("USERPROFILE") or str(Path.home()))
            _DEFAULT_ROOT = home / "Documents" / ("抖音直播录制器_简易版" if lite else "抖音直播录制器")
    else:
        _DEFAULT_ROOT = ROOT / "output"
    return _DEFAULT_ROOT


@dataclass
class Anchor:
    name: str          # 备注名，用于目录命名
    rid: str           # 直播间 web_rid，live.douyin.com/<rid>
    quality: str = ""  # 指定档位，留空走全局优先级
    mode: str = ""     # video / audio / notify，留空走全局 record_mode
    window: str = ""   # 这个间单独的盯盘时段，留空跟随全局 watch_window
    note: str = ""
    platform: str = "douyin"   # douyin / kuaishou / xiaohongshu / shipinhao
    sec_uid: str = ""
    unique_id: str = ""        # 抖音号
    avatar: str = ""
    disabled: bool = False     # 停用但保留，不删卡片

    @property
    def safe_name(self) -> str:
        bad = '/\\:*?"<>| '
        s = "".join("_" if c in bad else c for c in self.name).strip("_")
        return s or self.rid

    def to_dict(self) -> dict:
        d = {"name": self.name, "rid": self.rid}
        for k in ("quality", "mode", "note", "platform", "sec_uid", "unique_id", "avatar",
                  "window"):
            v = getattr(self, k)
            if v:
                d[k] = v
        if self.disabled:
            d["disabled"] = True
        return d


@dataclass
class Settings:
    poll_seconds: int = 60            # 轮询间隔
    offline_confirm: int = 3          # 连续 N 次判定下播才算收工
    chunk_minutes: int = 30           # 单块录制时长，到点换新地址续录
    # 默认标清优先：录画面只为留个证据，540p 已经看得清，体积只有蓝光的三分之一
    quality_order: list[str] = field(default_factory=lambda: ["SD1", "SD2", "HD1", "FULL_HD1"])
    record_mode: str = "video"        # video=录画面，audio=只录声音（扒话术够用，体积小）
    output_dir: str = "output"
    profile_dir: str = "data/browser_profile"
    transcribe_model: str = "small"
    guard_model: str = "small"        # 盯播专用模型：延迟优先，别跟着离线大模型走
    transcribe_device: str = "auto"
    transcribe_compute: str = "int8"
    language: str = "zh"
    transcribe_prompt: bool = False   # 是否给模型喂带货词提示；纯音乐/静音间会背提示词，默认关
    asr_hotwords: bool = True         # 热词偏置：把热词库+话术卖点塞进 initial_prompt，提高专有名词识别率
    asr_fast: bool = True             # 简易版离线转写快速档：greedy 解码；False 用 beam search 均衡档
    proofread_enabled: bool = True    # 精转（大模型审校）：转写后先质检判断、再分级纠正 ASR 错字；没填 Key 自动跳过
    ark_api_key: str = ""             # 火山方舟 API Key（精转用）
    ark_base_url: str = ""            # 留空=默认 https://ark.cn-beijing.volces.com/api/v3/chat/completions
    ark_model: str = "doubao-seed-2-1-lite-260915"
    proofread_min_conf: float = 0.75  # 置信度低于此值的改动不自动采用，只列"待确认"
    keep_days: int = 14               # 原始分块保留天数，0 表示不清理
    keep_ts: bool = False             # 合并成功后是否保留 ts 分块；False 避免双份占盘
    resume_window: int = 30           # 崩溃后多少分钟内自动续录同一场
    rename_rule: str = ""             # 成品命名模板，空=沿用场次时间戳
    max_tasks: int = 3                # 同时录制上限，0=不限
    max_split: int = 0                # 单场最多切几块，0=不限
    disk_min_gb: float = 2.0          # 剩余磁盘低于该值不再开新块
    sound_enabled: bool = True        # 开播 / 收工播系统提示音
    watch_window: str = ""            # 只在此时段盯开播，如 08:00-02:00；空=全天
    min_valid_seconds: int = 25       # 短于这个时长的录制记为疑似误录
    notify_enabled: bool = False      # 事件推送开关
    notify_webhook: str = ""          # 飞书群机器人地址或自建 webhook
    notify_type: str = "feishu"       # feishu / json
    notify_at_all: bool = True        # 飞书推送时 @所有人
    notify_events: list[str] = field(default_factory=lambda: ["all"])
    notify_start_tpl: str = ""         # 开播文案模板，空=用内置文案
    notify_end_tpl: str = ""           # 收工文案模板，空=用内置文案
    # 违禁词告警手机推送（独立于开播/收工事件推送）
    alert_push_enabled: bool = False   # 开=命中（按下面等级）就推到手机
    alert_push_type: str = ""          # feishu / wecom / bark / json；留空=沿用 notify_type
    alert_push_webhook: str = ""       # 留空=沿用 notify_webhook；Bark 可只填 key
    alert_push_levels: str = "red"     # red 或 red,yellow
    alert_push_cooldown: int = 60      # 同一个词多少秒内不重复推
    folder_layout: str = "author"      # author / author_date / platform_author_date
    post_script: str = ""              # 收工后执行的命令，留空=不执行
    anchors: list[Anchor] = field(default_factory=list)

    def path(self, *parts: str) -> Path:
        p = Path(self.output_dir)
        if not p.is_absolute():
            # 留空/默认：安装版走「非 C 盘」根目录，开发态仍在工程下 output
            if str(self.output_dir).strip() in ("output", ""):
                p = default_output_root()
            else:
                p = ROOT / p
        return p.joinpath(*parts)

    def workspace_path(self, *parts: str) -> Path:
        p = Path(parts[0])
        if not p.is_absolute():
            p = ROOT / p
        return p.joinpath(*parts[1:])


def load(config_path: str | os.PathLike | None = None) -> Settings:
    path = Path(config_path) if config_path else ROOT / "config" / "anchors.yaml"
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在: {path}")
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    defaults = raw.get("defaults") or {}
    notify = defaults.get("notify") or {}
    st = Settings(
        poll_seconds=int(defaults.get("poll_seconds", 60)),
        offline_confirm=int(defaults.get("offline_confirm", 3)),
        chunk_minutes=int(defaults.get("chunk_minutes", 30)),
        quality_order=list(defaults.get("quality_order") or ["SD1", "SD2", "HD1", "FULL_HD1"]),
        record_mode=str(defaults.get("record_mode", "video")),
        output_dir=defaults.get("output_dir", "output"),
        profile_dir=defaults.get("profile_dir", "data/browser_profile"),
        transcribe_model=defaults.get("transcribe_model", "small"),
        guard_model=str(defaults.get("guard_model", "small") or "small"),
        transcribe_device=defaults.get("transcribe_device", "auto"),
        transcribe_compute=defaults.get("transcribe_compute", "int8"),
        language=defaults.get("language", "zh"),
        transcribe_prompt=bool(defaults.get("transcribe_prompt", False)),
        asr_hotwords=bool(defaults.get("asr_hotwords", True)),
        asr_fast=bool(defaults.get("asr_fast", True)),
        proofread_enabled=bool(defaults.get("proofread_enabled", True)),
        ark_api_key=str(defaults.get("ark_api_key") or ""),
        ark_base_url=str(defaults.get("ark_base_url") or ""),
        ark_model=str(defaults.get("ark_model") or "doubao-seed-2-1-lite-260915"),
        proofread_min_conf=float(defaults.get("proofread_min_conf", 0.75) or 0.75),
        keep_days=int(defaults.get("keep_days", 14)),
        keep_ts=bool(defaults.get("keep_ts", False)),
        resume_window=int(defaults.get("resume_window", 30)),
        rename_rule=str(defaults.get("rename_rule") or ""),
        max_tasks=int(defaults.get("max_tasks", 3) or 0),
        max_split=int(defaults.get("max_split", 0) or 0),
        disk_min_gb=float(defaults.get("disk_min_gb", 2) or 0),
        sound_enabled=bool(defaults.get("sound_enabled", True)),
        watch_window=str(defaults.get("watch_window") or ""),
        min_valid_seconds=int(defaults.get("min_valid_seconds", 25) or 0),
        notify_enabled=bool(notify.get("enabled", False)),
        notify_webhook=str(notify.get("webhook") or ""),
        notify_type=str(notify.get("type") or "feishu"),
        notify_at_all=bool(notify.get("at_all", True)),
        notify_events=list(notify.get("events") or ["all"]),
        notify_start_tpl=str(notify.get("start_tpl") or ""),
        notify_end_tpl=str(notify.get("end_tpl") or ""),
        alert_push_enabled=bool(defaults.get("alert_push_enabled", False)),
        alert_push_type=str(defaults.get("alert_push_type") or ""),
        alert_push_webhook=str(defaults.get("alert_push_webhook") or ""),
        alert_push_levels=str(defaults.get("alert_push_levels") or "red"),
        alert_push_cooldown=int(defaults.get("alert_push_cooldown", 60) or 0),
        folder_layout=str(defaults.get("folder_layout") or "author"),
        post_script=str(defaults.get("post_script") or ""),
    )

    for item in raw.get("anchors") or []:
        rid = str(item.get("rid") or "").strip()
        if not rid:
            # 允许直接贴链接，自动从 live.douyin.com/<rid> 提取
            url = str(item.get("url") or "")
            rid = url.rstrip("/").split("/")[-1].split("?")[0]
        if not rid:
            continue
        st.anchors.append(
            Anchor(
                name=str(item.get("name") or rid),
                rid=rid,
                quality=str(item.get("quality") or ""),
                mode=str(item.get("mode") or ""),
                window=str(item.get("window") or ""),
                note=str(item.get("note") or ""),
                platform=str(item.get("platform") or "douyin"),
                sec_uid=str(item.get("sec_uid") or ""),
                unique_id=str(item.get("unique_id") or ""),
                avatar=str(item.get("avatar") or ""),
                disabled=bool(item.get("disabled", False)),
            )
        )
    return st
