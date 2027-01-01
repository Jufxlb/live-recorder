"""本地网页界面 + JSON API（标准库实现，不依赖框架）。"""
from __future__ import annotations

import json
import mimetypes
import re
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from recorder.config import ROOT
from .manager import Manager

MGR: Manager | None = None
FOCUS_CB = None      # 由 desktop.py 注入：把已隐藏/缩托盘的窗口拉到前台


def _json(handler, obj, code=200):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _body(handler) -> dict:
    try:
        n = int(handler.headers.get("Content-Length") or 0)
        return json.loads(handler.rfile.read(n) or b"{}")
    except Exception:
        return {}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = urlparse(self.path).path
        q = parse_qs(urlparse(self.path).query)
        if path in ("/", "/index.html"):
            html = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return
        if path == "/api/state":
            return _json(self, MGR.snapshot())
        if path == "/api/logs":
            return _json(self, {"logs": list(MGR.logs)[-80:]})
        if path == "/api/session":
            return _json(self, MGR.session_detail(q.get("dir", [""])[0]))
        if path == "/api/file":
            return self._serve_file(q.get("path", [""])[0])
        if path == "/api/ls":
            return _json(self, MGR.list_dir(q.get("dir", [""])[0]))
        if path == "/api/focus":
            ok = bool(FOCUS_CB and FOCUS_CB())
            return _json(self, {"ok": ok})
        return _json(self, {"error": "not found"}, 404)

    def _serve_file(self, raw: str):
        p = Path(raw).resolve()
        out = MGR.cfg.path().resolve()
        if out not in p.parents or not p.exists() or not p.is_file():
            return _json(self, {"error": "路径不接受"}, 403)
        ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(p.stat().st_size))
        if ctype == "application/octet-stream":
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{p.name}")
        self.end_headers()
        with p.open("rb") as f:
            shutil.copyfileobj(f, self.wfile, 1024 * 256)

    def _post_allowed(self) -> bool:
        """只接受本页面发出的 JSON 请求，挡住其它网页对本地端口的跨站盲写（CSRF）。"""
        ct = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        xrw = (self.headers.get("X-Requested-With") or "").strip().lower()
        return ct == "application/json" or xrw == "live-recorder"

    def do_POST(self):
        path = urlparse(self.path).path
        if not self._post_allowed():
            return _json(self, {"ok": False, "msg": "请求来源不接受"}, 415)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        if n > 2_000_000:
            return _json(self, {"ok": False, "msg": "请求太大"}, 413)
        data = _body(self)
        try:
            if path == "/api/focus":
                # 第二次双击 / 外部脚本唤醒：pywebview 的 window.show 走主线程
                return _json(self, {"ok": bool(FOCUS_CB and FOCUS_CB())})
            if path == "/api/anchors":
                return _json(self, MGR.save_anchors(data.get("anchors", [])))
            if path == "/api/start":
                return _json(self, MGR.start_anchor(
                    str(data.get("rid", "")), data.get("name", ""),
                    data.get("mode", ""), data.get("quality", ""),
                    float(data.get("minutes") or 0)))
            if path == "/api/stop":
                return _json(self, MGR.stop_anchor(str(data.get("rid", ""))))
            if path == "/api/start_all":
                return _json(self, MGR.start_all())
            if path == "/api/stop_all":
                return _json(self, MGR.stop_all())
            if path == "/api/check":
                return _json(self, MGR.check(str(data.get("rid", ""))))
            if path == "/api/settings":
                return _json(self, MGR.save_settings(data))
            if path == "/api/resolve":
                from recorder.platforms import resolve_any
                return _json(self, resolve_any(str(data.get("text", "")), str(data.get("platform") or "")))
            if path == "/api/process":
                return _json(self, MGR.process(data.get("dir", ""), data.get("name", "")))
            if path == "/api/proofread":
                return _json(self, MGR.proofread_only(data.get("dir", "")))
            if path == "/api/delete_session":
                return _json(self, MGR.delete_session(data.get("dir", "")))
            if path == "/api/open_dir":
                return _json(self, MGR.open_dir(data.get("dir", "")))
            if path == "/api/add":
                return _json(self, MGR.add_from_text(str(data.get("text", ""))))
        except Exception as e:
            return _json(self, {"ok": False, "msg": repr(e)}, 500)
        return _json(self, {"ok": False, "msg": "not found"}, 404)


PAGE = r"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>直播录制器 · 抖音/快手/小红书/视频号</title>
<style>
:root{
  --bg:#f1f4f9; --panel:#ffffff; --line:#dfe6ef; --line2:#e8edf4;
  --txt:#101828; --txt2:#344054; --dim:#667085; --muted:#98a2b3;
  --ok:#0f9d76; --ok-bg:#e7f7f0; --ok-txt:#0b7a5c;
  --warn:#b54708; --warn-bg:#fff4e5; --warn-txt:#b54708;
  --bad:#d92d20; --bad-bg:#fef0ef;
  --input:#ffffff; --well:#f7f9fc; --hover:#f2f5fa;
  --mask:rgba(16,24,40,.32); --link:#1570ef;
}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 600px at 50% -120px,#ffffff,#f1f4f9 62%);color:var(--txt);
 font:14px/1.65 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:18px 18px 60px}
header{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:14px}
.brand{display:flex;align-items:center;gap:10px}
.logo{width:34px;height:34px;border-radius:9px;background:linear-gradient(135deg,#2bd97a,#0b8f50);
 display:grid;place-items:center;font-weight:700;color:#fff}
.brand h1{font-size:17px;margin:0;letter-spacing:.5px}
.brand .sub{color:var(--dim);font-size:12px}
nav{display:flex;gap:6px;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:5px;
 box-shadow:0 1px 2px rgba(16,24,40,.04)}
nav button{background:none;border:0;color:var(--dim);padding:7px 16px;border-radius:8px;cursor:pointer;font-size:13px}
nav button:hover{color:var(--txt2)}
nav button.on{background:#e9eff7;color:#101828;font-weight:600}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:16px 0}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:14px 16px;
 box-shadow:0 1px 2px rgba(16,24,40,.04)}
.card .k{color:var(--dim);font-size:12px}
.card .v{font-size:22px;font-weight:600;margin-top:2px}
.card .v small{font-size:12px;color:var(--dim);font-weight:400}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:6px;
 box-shadow:0 1px 2px rgba(16,24,40,.04)}
section{display:none}
section.on{display:block}
table{width:100%;border-collapse:collapse}
td,th{padding:11px 12px;text-align:left;font-size:13px;border-bottom:1px solid var(--line2)}
th{color:var(--dim);font-weight:500;font-size:12px}
tr:last-child td{border-bottom:0}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;margin-right:6px}
.on-dot{background:var(--ok);box-shadow:0 0 0 3px rgba(15,157,118,.18)}
.off-dot{background:#cbd5e1}
.badge{display:inline-block;padding:2px 9px;border-radius:20px;font-size:12px;background:#eef2f7;color:#475467}
.badge.live{background:var(--ok-bg);color:var(--ok-txt)}
.badge.rec{background:var(--warn-bg);color:var(--warn-txt)}
.badge.warn{background:var(--warn-bg);color:var(--warn-txt)}
.badge.ok{background:var(--ok-bg);color:var(--ok-txt)}
select.mode-sel{background:#eef2f7;color:#475467;border:1px solid #d5dde8;border-radius:20px;font-size:12px;padding:2px 4px;cursor:pointer;outline:none}
select.mode-sel:hover{border-color:#9fb0c4;color:#1d2939}
select.mode-sel.mv{background:#e8f4fd;color:#1269a8;border-color:#bfdcf5}
.badge.rec b.dur{font-variant-numeric:tabular-nums;color:#b45309;font-weight:600;margin-left:2px}
.btn{background:#ffffff;border:1px solid #cfd8e3;color:var(--txt);padding:6px 12px;border-radius:9px;
 cursor:pointer;font-size:12px}
.btn:hover{border-color:#9fb0c4;background:#f8fafc}
.btn:disabled{opacity:.45;cursor:not-allowed}
.btn.primary{background:linear-gradient(135deg,#2bd97a,#0e9a56);border:0;color:#04220f;font-weight:600}
.btn.primary:hover{filter:brightness(1.03)}
.btn.primary:disabled{background:#d7ebe0;color:#6f8f80;filter:none}
.btn.ghost{background:none;color:var(--dim)}
.btn.danger{color:var(--bad);border-color:#f3c3be}
.btn.danger:hover{border-color:#e59a92;background:var(--bad-bg)}
.form{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;padding:14px}
.form label{display:block;color:var(--dim);font-size:12px;margin-bottom:4px}
.form input,.form select{width:100%;background:var(--input);border:1px solid #d5dde8;color:var(--txt);
 padding:9px 10px;border-radius:9px;font-size:13px;outline:none}
.form input:focus,.form select:focus{border-color:var(--ok);box-shadow:0 0 0 3px rgba(15,157,118,.12)}
.form .actions{display:flex;align-items:end}
.row{display:flex;gap:8px;align-items:center;white-space:nowrap}
h2{font-size:15px;margin:20px 0 8px;color:var(--txt2)}
.empty{color:var(--dim);text-align:center;padding:30px}
.ov-sec{margin:14px 2px 6px;font-size:12px;color:var(--dim);letter-spacing:.5px}
.mgmt{margin-top:12px;border:1px solid var(--line2);border-radius:12px;padding:0 12px;background:#fbfcfe}
.mgmt summary{cursor:pointer;padding:10px 0;color:var(--dim);font-size:12px;user-select:none}
.mgmt table{margin:0}
.addbox{margin-top:10px;background:#fbfcfe;border:1px solid var(--line2)}
.linkbtn{background:none;border:none;color:var(--link);cursor:pointer;padding:0 2px;font-size:12px}
.linkbtn:hover{text-decoration:underline}
.pbadge{display:inline-block;padding:1px 7px;border-radius:6px;font-size:11px;font-weight:600;margin-right:6px;vertical-align:1px}
.log{white-space:pre-wrap;background:var(--well);border:1px solid var(--line2);border-radius:12px;padding:10px 12px;height:150px;
 overflow:auto;font:12px/1.6 ui-monospace,Menlo,Consolas,monospace;color:#475467;margin-top:14px}
.mask{position:fixed;inset:0;background:var(--mask);backdrop-filter:blur(3px);display:none;place-items:center;z-index:50}
.mask.on{display:grid}
.modal{width:min(980px,94vw);height:min(760px,92vh);background:#ffffff;border:1px solid var(--line);
 border-radius:16px;display:flex;flex-direction:column;overflow:hidden;box-shadow:0 20px 48px rgba(16,24,40,.18)}
.modal header{padding:14px 18px;border-bottom:1px solid var(--line2);margin:0}
.modal header h3{margin:0;font-size:15px}
.modal .tools{display:flex;gap:8px}
.mtabs{display:flex;gap:4px;padding:8px 14px;border-bottom:1px solid var(--line2)}
.mtabs button{background:none;border:0;color:var(--dim);padding:6px 12px;border-radius:8px;cursor:pointer}
.mtabs button.on{background:#e9eff7;color:#101828;font-weight:600}
.body{flex:1;overflow:auto;padding:16px 20px;font-size:13px}
.body pre{white-space:pre-wrap;word-break:break-word;margin:0;font:13px/1.8 inherit}
#m-txt{line-height:2.1;font-size:14px;max-width:880px;letter-spacing:.2px}
.md h2{font-size:15px;margin:16px 0 6px;color:#1d2939}
.md h1{font-size:17px;margin:6px 0 10px}
.md li{margin:4px 0}
.md code{background:#eef2f7;padding:1px 5px;border-radius:5px;font-size:12px}
.files a{display:inline-block;margin:4px 12px 4px 0;color:var(--link);text-decoration:none}
.foot{color:var(--muted);font-size:12px;margin-top:16px;line-height:1.8}
.warnbox{background:var(--warn-bg);border:1px solid #f5d09a;color:var(--warn-txt);padding:10px 14px;border-radius:10px;
 font-size:12px;margin-top:12px;display:none}
.lsrow{display:flex;justify-content:space-between;align-items:center;padding:9px 10px;border-bottom:1px solid var(--line2);cursor:pointer}
.lsrow:hover{background:var(--hover)}
.lsrow .n{display:flex;gap:8px;align-items:center;min-width:0}
.lsrow .n span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lsrow .m{color:var(--muted);font-size:12px;white-space:nowrap}
.foldbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding:2px 12px 0;color:var(--dim);font-size:12px}
.subtabs{display:flex;gap:4px;padding:10px 12px 0;border-bottom:1px solid var(--line2);margin-bottom:4px}
.subtabs button{background:none;border:0;color:var(--dim);padding:6px 14px;border-radius:8px 8px 0 0;cursor:pointer;font-size:13px}
.subtabs button.on{background:#e9eff7;color:#101828;font-weight:600}
.stg{display:none}
.stg.on{display:grid}
.hint{grid-column:1/-1;color:#7a8699;font-size:12px;line-height:1.7;margin-top:-2px}
.hint .btn{margin-left:8px;padding:3px 10px;font-size:12px;vertical-align:middle}
details summary{cursor:pointer;color:var(--dim);font-size:12px;margin-top:6px}
</style></head>
<body><div class="wrap">
<header>
  <div class="brand"><div class="logo">录</div>
    <div><h1>直播录制器 <span id="ver" style="font-size:11px;color:var(--dim);font-weight:400;margin-left:6px;vertical-align:middle"></span></h1><div class="sub">抖音 · 快手 · 小红书 · 视频号 ｜ 抓流 · 逐字稿 · 话术成稿</div></div></div>
  <nav><button class="on" data-tab="ov">概览</button>
    <button data-tab="se">场次</button><button data-tab="st">设置</button></nav>
</header>

<div class="cards" id="cards">
  <div class="card"><div class="k">录制中</div><div class="v" id="s-rec">0 <small>个</small></div></div>
  <div class="card"><div class="k">在播</div><div class="v" id="s-live">0 <small>个</small></div></div>
  <div class="card"><div class="k">场次</div><div class="v" id="s-ses">0</div></div>
  <div class="card"><div class="k">占用磁盘</div><div class="v" id="s-mb">0 <small>MB</small></div></div>
</div>

<section id="ov" class="on"><div class="row" style="padding:10px 12px 2px;gap:8px">
  <button class="btn primary" onclick="startAll()">一键开始全部</button>
  <button class="btn" onclick="stopAll()">全部停止</button>
  <span style="color:var(--dim);font-size:12px" id="ov-hint"></span>
  <button class="btn" id="ov-add-toggle" onclick="toggleAdd()" style="margin-left:auto">＋ 添加直播间</button></div>
  <div class="foldbar" style="padding:4px 14px 0"><span>输出目录</span><span id="ov-path" style="color:var(--txt2)"></span>
    <button class="linkbtn" onclick="openDir('')">打开</button>
    <button class="linkbtn" onclick="browse('')">页面内浏览</button>
    <button class="linkbtn" onclick="copyPath('')">复制路径</button></div>
  <div class="panel addbox" id="ov-add" style="display:none">
    <div class="form" id="add-form">
      <div style="grid-column:span 2"><label>直播间链接 / 分享文案 / rid</label>
        <input id="f-rid" placeholder="抖音、快手、小红书：直接粘直播间链接或整段分享文案；视频号：粘 flv/m3u8 直播流地址"></div>
      <div><label>平台</label><select id="f-platform">
        <option value="">自动识别</option>
        <option value="douyin">抖音</option><option value="kuaishou">快手</option>
        <option value="xiaohongshu">小红书</option><option value="shipinhao">视频号（直播流）</option></select></div>
      <div><label>直播间名称（留空自动填）</label><input id="f-name" placeholder="自动读取直播间昵称"></div>
      <div><label>录制模式</label><select id="f-mode"><option value="audio">仅录音（推荐）</option>
        <option value="video">录画面</option><option value="notify">仅提醒（不录）</option></select></div>
      <div><label>清晰度（录画面用；抖音/快手）</label><select id="f-q"><option value="">默认（标清，省磁盘）</option>
        <option value="SD1">标清 540p</option><option value="SD2">高清 720p</option>
        <option value="HD1">超清 720p 高码</option><option value="FULL_HD1">蓝光 1080p</option></select></div>
      <div style="grid-column:span 2"><label>这个间的盯盘时段（留空跟随全局）</label><input id="f-window" placeholder="如 19:00-23:30"></div>
      <div class="actions" style="grid-column:span 2"><button class="btn primary" id="btn-add">新增直播间</button>
        <span style="color:var(--dim);font-size:12px;margin-left:10px">视频号没有公开网页直播间：用投屏/抓包拿到直播流地址再粘进来，只录当下这一场</span></div>
    </div>
    <div id="add-hint" style="color:var(--dim);font-size:12px;margin:-2px 14px 10px;min-height:16px"></div>
  </div>
  <div class="ov-sec" style="margin:16px 0 8px">直播间 <span id="ov-cnt" style="color:var(--dim)"></span></div>
  <div class="panel"><div id="ov-body" class="empty">加载中…</div></div>
  <details class="mgmt"><summary>管理直播间（时段 / 停用 / 删除）</summary>
    <table><thead><tr><th>直播间名称</th><th>rid</th><th>模式</th><th>时段</th><th style="width:230px">操作</th></tr></thead>
    <tbody id="an-body"></tbody></table>
  </details>
  <div class="ov-sec" id="log-title" style="display:none">运行日志</div>
  <div class="log" id="log" style="display:none"></div>
</section>

<section id="se"><div class="panel">
  <table><thead><tr><th>直播间</th><th>开播时间</th><th>模式</th><th>大小</th><th>模块覆盖</th><th style="width:320px">操作</th></tr></thead>
  <tbody id="se-body"></tbody></table>
</div></section>

<section id="st"><div class="panel">
  <div class="subtabs" id="st-tabs">
    <button class="on" data-st="basic">基本</button>
    <button data-st="rec">录制与文件</button>
    <button data-st="asr">转写</button>
    <button data-st="alert">提醒</button>
  </div>

  <div class="form stg on" id="stg-basic">
    <div><label>默认录制模式</label><select id="o-mode"><option value="audio">仅录音</option>
      <option value="video">录画面</option><option value="notify">仅提醒（不录）</option></select></div>
    <div><label>默认清晰度（录画面用）</label><select id="o-quality"><option value="SD1">标清 540p（最省磁盘）</option>
      <option value="SD2">高清 720p</option><option value="HD1">超清 720p 高码</option>
      <option value="FULL_HD1">蓝光 1080p</option></select></div>
    <div><label>开播轮询（秒）</label><input id="o-poll" type="number" min="20" max="300"></div>
    <div><label>崩溃续录窗口（分钟）</label><input id="o-resume" type="number" min="0" max="180"></div>
    <div><label>盯盘时段（留空=全天）</label><input id="o-window" placeholder="08:00-02:00"></div>
    <div class="hint">只在时段内查开播，之外只睡不请求；支持跨零点（08:00-02:00），正在录的场次不会被强制打断。</div>
  </div>

  <div class="form stg" id="stg-rec">
    <div><label>分块时长（分钟）</label><input id="o-chunk" type="number" min="10" max="120"></div>
    <div><label>单场最多分段</label><input id="o-maxsplit" type="number" min="0" max="99"></div>
    <div><label>同时录制上限（个）</label><input id="o-maxtasks" type="number" min="0" max="20"></div>
    <div><label>磁盘最低余量（GB）</label><input id="o-diskmin" type="number" min="0" max="100" step="0.5"></div>
    <div><label>疑似误录阈值（秒）</label><input id="o-minshort" type="number" min="0" max="300"></div>
    <div><label>原始分块保留（天）</label><input id="o-keep" type="number" min="0" max="90"></div>
    <div><label>收工后删 ts 分块</label><select id="o-keepts"><option value="false">删（省一半磁盘）</option>
      <option value="true">保留原片</option></select></div>
    <div style="grid-column:span 2"><label>成品文件名模板（留空=时间戳）</label>
      <input id="o-rename" placeholder="$nickname_$date_$time"></div>
    <div class="hint">可用：$nickname 直播间名 · $date 2026-12-02 · $time 201120 · $title 直播标题。只改成品视频名，场次目录保持不变；非法字符自动替换成下划线。</div>
    <div><label>目录结构</label><select id="o-layout">
      <option value="author">主播/场次（默认）</option>
      <option value="author_date">主播/日期/场次</option>
      <option value="platform_author_date">平台/主播/日期/场次</option></select></div>
    <div style="grid-column:span 2"><label>收工后执行命令（留空=不执行）</label>
      <input id="o-post" placeholder='如 python D:\tools\upload.py "{dir}"'></div>
    <div class="hint">钩子在成片合并、meta 写完之后跑，工作目录就是场次目录；可用 {dir} 场次目录、{file} 成片、{anchor} 主播名、{minutes} 时长、{mb} 大小。超过 120 秒自动结束，失败只记日志，不影响已收好的场次。</div>
  </div>

  <div class="form stg" id="stg-asr">
    <div><label>离线转写模型（复盘逐字稿）</label><select id="o-model"><option value="small">small（快，1 小时约 10 分钟）</option>
      <option value="medium">medium（推荐，更准，1 小时约 40 分钟）</option>
      <option value="large-v3">large-v3（要显卡，首次自动下载 3G）</option></select></div>
    <div><label>术语提示词（风格句）</label><select id="o-prompt"><option value="false">关（推荐）</option>
      <option value="true">开（静音间会吐假句）</option></select></div>
    <div><label>热词偏置（推荐开）</label><select id="o-hot"><option value="true">开（热词库 + 话术卖点提示转写）</option>
      <option value="false">关</option></select></div>
    <div class="hint">模型只影响收工后的离线逐字稿（<b>普通转写</b>，不花钱）。medium 首次使用自动下载约 1.5G。</div>
    <div class="hint">热词库在程序目录 <code>config\hotwords.json</code>，只放品牌名、品名、成分这类专有词，改完下一场转写生效。</div>
    <div class="hint">固定错词纠正表在 <code>config\asr_fix.json</code>：发现某个词老是写错（比如「专利益申军」），加一行「错: 对」即可，离线逐字稿会过一遍。</div>
    <div><label>精转（大模型审校，花钱）</label><select id="o-proof"><option value="true">开（转写完自动精转）</option>
      <option value="false">关（只做普通转写）</option></select></div>
    <div style="grid-column:span 3"><label>豆包 API Key（火山方舟控制台 → API Key）</label>
      <input id="o-arkkey" placeholder="留空=不精转；填了才会调大模型" autocomplete="off"></div>
    <div style="grid-column:span 2"><label>精转模型</label>
      <input id="o-arkmodel" placeholder="doubao-seed-2-1-lite-260915"></div>
    <div class="hint">精转＝先让大模型判断这一批文字通不通顺、有没有逻辑问题，再只纠正语音识别错字（不改意思不润色）；置信度不够的改动只列在《校订记录.md》里待人工确认。产出另存为 <code>逐字稿_校订.txt/.srt</code> + <code>校订记录.md</code>，原始逐字稿不动。单场也可以在「场次」页点「精转」按钮单独跑。</div>
  </div>

  <div class="form stg" id="stg-alert">
    <div><label>事件推送</label><select id="o-notify"><option value="false">关</option>
      <option value="true">开</option></select></div>
    <div><label>推送通道</label><select id="o-ntype"><option value="feishu">飞书群机器人</option>
      <option value="wecom">企业微信群机器人</option>
      <option value="json">通用 JSON webhook</option></select></div>
    <div><label>@所有人</label><select id="o-atall"><option value="true">是</option>
      <option value="false">否</option></select></div>
    <div><label>开播/收工提示音</label><select id="o-sound"><option value="true">开（响一声）</option>
      <option value="false">关</option></select></div>
    <div style="grid-column:span 2"><label>webhook 地址（多个用逗号隔开）</label>
      <input id="o-webhook" placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/…"></div>
    <div class="hint">飞书：msg_type=text，可 @所有人；企业微信：msgtype=text；通用 JSON 会带上 event/text/time。同一事件会并发发到每个地址，失败只记日志。</div>
    <div style="grid-column:span 2"><label>开播文案模板（留空=内置）</label>
      <input id="o-tplstart" placeholder="{room} 开播了：{title}｜{url}"></div>
    <div style="grid-column:span 2"><label>收工文案模板（留空=内置）</label>
      <input id="o-tplend" placeholder="{room} 播了 {minutes} 分钟 / {mb} MB（{stop}）"></div>
    <div class="hint">占位符：{room} 直播间、{title} 直播标题、{time} 时间、{url} 地址、{minutes} 时长、{mb} 大小、{stop} 收工原因。</div>
  </div>

  <div class="form" style="padding-top:4px">
    <div class="actions"><button class="btn primary" id="btn-save">保存设置</button></div>
  </div>
  <div class="foot" id="env"></div>
</div></section>

</div>

<div class="mask" id="mask"><div class="modal">
  <header><h3 id="m-title">场次详情</h3>
    <div class="tools"><button class="btn" id="m-browse">页面内浏览</button>
      <button class="btn" id="m-open">打开文件夹</button>
      <button class="btn ghost" id="m-close">关闭</button></div></header>
  <div class="mtabs"><button class="on" data-mt="md">话术成稿</button>
    <button data-mt="txt">逐字稿</button><button data-mt="fl">文件</button></div>
  <div class="body"><pre id="m-md" class="md"></pre><pre id="m-txt" style="display:none"></pre>
    <div id="m-fl" class="files" style="display:none"></div></div>
</div></div>

<div class="mask" id="mask2"><div class="modal">
  <header><h3>输出目录</h3>
    <div class="tools"><button class="btn" id="ls-open">在资源管理器打开</button>
      <button class="btn ghost" id="ls-close">关闭</button></div></header>
  <div class="body">
    <div id="ls-path" style="color:var(--dim);font-size:12px;margin-bottom:10px;word-break:break-all"></div>
    <div id="ls-list"></div>
  </div></div></div>

<script>
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
let S={anchors:[],sessions:[],settings:{},stats:{}};

function tab(name){CUR_TAB=name;
  $$('nav button').forEach(b=>b.classList.toggle('on',b.dataset.tab===name));
  $$('section').forEach(s=>s.classList.toggle('on',s.id===name));
  if(name==='st'&&!SET_DIRTY){refresh();}
}
$$('nav button').forEach(b=>b.onclick=()=>tab(b.dataset.tab));
$$('#st-tabs button').forEach(b=>b.onclick=()=>stTab(b.dataset.st));
// 设置里动过任何一项就记脏，轮询不再回填，避免把正在改的值覆盖掉
$$('#st input,#st select,#st textarea').forEach(el=>{
  el.addEventListener('input',()=>{SET_DIRTY=true});
  el.addEventListener('change',()=>{SET_DIRTY=true});
});
function stTab(k){
  $$('#st-tabs button').forEach(b=>b.classList.toggle('on',b.dataset.st===k));
  $$('.stg').forEach(g=>g.classList.toggle('on',g.id==='stg-'+k));
}

async function api(path,body){
  const r=await fetch(path,body?{method:'POST',headers:{'Content-Type':'application/json','X-Requested-With':'live-recorder'},
    body:JSON.stringify(body)}:{});
  return r.json();
}
function esc(s){return String(s??'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;')}
function fmtDur(sec){
  sec=Math.max(0,Math.floor(sec||0));
  const h=Math.floor(sec/3600), m=Math.floor(sec%3600/60), s=sec%60;
  const p=n=>String(n).padStart(2,'0');
  return h? h+':'+p(m)+':'+p(s) : p(m)+':'+p(s);
}
function modeText(m){return m==='notify'?'仅提醒':(m==='video'?'录画面':'仅录音')}
function plLabel(p){return ({douyin:'抖音',kuaishou:'快手',xiaohongshu:'小红书',shipinhao:'视频号'})[p]||'抖音'}
function plColor(p){return ({douyin:'#e0244b',kuaishou:'#d95a00',xiaohongshu:'#e0244b',shipinhao:'#0b9d55'})[p]||'#667085'}
function detectPl(t){t=(t||'').toLowerCase();if(t.includes('kuaishou')||t.includes('快手'))return 'kuaishou';if(t.includes('xhslink')||t.includes('xiaohongshu')||t.includes('小红书'))return 'xiaohongshu';if(/\.(flv|m3u8)(\?|$)/.test(t)||t.includes('channels.weixin')||t.includes('视频号'))return 'shipinhao';if(t.includes('douyin')||t.includes('抖音'))return 'douyin';return ''}
function plBadge(p){p=p||'douyin';return `<span class="pbadge" style="background:${plColor(p)}22;color:${plColor(p)}">${plLabel(p)}</span>`}
function shortRid(p,rid){rid=String(rid||'');return (p==='shipinhao'&&rid.length>34)?rid.slice(0,30)+'…':rid}
function recBadge(a){
  if(a.stopping) return '<span class="badge">停止中，正在收尾…</span>';
  if(!a.running) return '<span class="badge">待机</span>';
  return `<span class="badge rec">录制中 <b class="dur" data-recstart="${a.rec_start||0}">${fmtDur(a.rec_sec)}</b></span>`;
}
function modeSel(a,i){
  const m=a.mode||'audio';
  const opt=(v,t)=>`<option value="${v}" ${m===v?'selected':''}>${t}</option>`;
  return `<select class="mode-sel ${m==='video'?'mv':''}" title="切换这个直播间的录制模式：仅录音 / 录画面 / 仅提醒" onchange="setMode(${i},this.value)">${opt('audio','仅录音')}${opt('video','录画面')}${opt('notify','仅提醒')}</select>`;
}
async function setMode(i,v){
  const a=S.anchors[i]; if(!a||a.mode===v)return;
  if(a.running){alert('这个直播间正在录制/盯播，先点「停止」再切换模式');refresh();return;}
  const payload=S.anchors.map((x,j)=>({rid:x.rid,name:x.name,platform:x.platform,quality:x.quality||'',
    mode:j===i?v:(x.mode||''),window:x.window||'',note:x.note||'',disabled:!!x.disabled,
    sec_uid:x.sec_uid||'',unique_id:x.unique_id||'',avatar:x.avatar||''}));
  const r=await api('/api/anchors',{anchors:payload});
  if(r&&r.ok===false)alert(r.msg||'切换模式失败');
  refresh();
}
function tickDur(){
  const now=Date.now()/1000;
  $$('[data-recstart]').forEach(el=>{
    const t=+el.dataset.recstart;
    if(t) el.textContent=fmtDur(now-t);
  });
}
setInterval(tickDur,1000);
function mdRender(t){
  return esc(t).replace(/^### (.+)$/gm,'<h3>$1</h3>').replace(/^## (.+)$/gm,'<h2>$1</h2>')
   .replace(/^# (.+)$/gm,'<h1>$1</h1>').replace(/\*\*(.+?)\*\*/g,'<b>$1</b>')
   .replace(/`(.+?)`/g,'<code>$1</code>').replace(/^- (.+)$/gm,'<li>$1</li>')
   .replace(/(<li>.*<\/li>)/s,x=>'<ul>'+x+'</ul>');
}

let OV_KEY='',AN_KEY='',SE_KEY='',LOG_KEY='',CUR_TAB='ov',PRESSING=false,PRESS_T=0,SET_DIRTY=false;
function pressing(){return PRESSING&&Date.now()-PRESS_T<3000;}
document.addEventListener('pointerdown',e=>{if(e.target.closest&&e.target.closest('button')){PRESSING=true;PRESS_T=Date.now();}});
document.addEventListener('pointerup',()=>{PRESSING=false});
document.addEventListener('pointercancel',()=>{PRESSING=false});
document.addEventListener('blur',()=>{PRESSING=false});
async function refresh(){
  S=await api('/api/state');
  $('#s-rec').innerHTML=S.stats.recording+' <small>个</small>';
  $('#s-live').innerHTML=S.stats.live+' <small>个</small>';
  $('#s-ses').textContent=S.stats.sessions;
  $('#s-mb').innerHTML=S.stats.total_mb+' <small>MB</small>'+
    (S.stats.free_gb?`<div style="font-size:12px;color:var(--dim);font-weight:400;margin-top:2px">盘剩 ${S.stats.free_gb} GB</div>`:'');
  const _logs=(S.logs||[]);
  const _logHtml=_logs.slice(-60).map(esc).join('\n');
  if(_logHtml!==LOG_KEY){LOG_KEY=_logHtml;$('#log').innerHTML=_logHtml;}
  $('#log').style.display=_logs.length?'block':'none';
  $('#log-title').style.display=_logs.length?'block':'none';

  $('#ov-hint').textContent=`${S.stats.recording||0} 个在录 · ${S.stats.live||0} 个在播`+
    (S.stats.disabled?` · ${S.stats.disabled} 个停用`:'');
  $('#ov-path').textContent=(S.meta&&S.meta.output)||'';
  const _vt=(S.meta&&S.meta.version)?('v'+S.meta.version):'';
  if($('#ver').textContent!==_vt)$('#ver').textContent=_vt;
  $('#ov-body').className=S.anchors.length?'':'empty';
  $('#ov-cnt').textContent=S.anchors.length?('· '+S.anchors.length+' 个'):'';
  // 整块重绘会让鼠标正按着的按钮被换掉（点了没反应）、也会清掉选中的文字，
  // 所以按内容指纹比对，没变化不重绘；正按着按钮时也先不动。
  const ovKey=JSON.stringify(S.anchors.map(a=>[a.rid,a.name,a.platform,a.live,a.running,a.stopping,
    a.title,a.user_count,a.chunks,a.mb,a.asr,a.disabled,a.resumed,a.mode,a.window,a.rec_start]));
  if(ovKey!==OV_KEY&&!pressing()){
  OV_KEY=ovKey;
  $('#ov-body').innerHTML=S.anchors.length?S.anchors.map((a,i)=>`
    <div class="row" style="justify-content:space-between;padding:12px 10px;border-bottom:1px solid var(--line2)">
      <div style="min-width:0">
        <div><span class="dot ${a.live?'on-dot':'off-dot'}"></span>${plBadge(a.platform)}<b>${esc(a.name)}</b>
          <span class="badge ${a.live?'live':''}">${a.live?'直播中':'未在播'}</span>
          ${recBadge(a)}
          ${modeSel(a,i)}
          ${a.window?`<span class="badge">时段 ${esc(a.window)}</span>`:''}
          ${a.disabled?'<span class="badge">已停用</span>':''}
          ${a.resumed?'<span class="badge rec">续录中</span>':''}</div>
        <div style="color:var(--dim);font-size:12px;margin-top:3px">${esc(a.title||'—')} ${a.user_count?'· 在线 '+esc(a.user_count):''}
          ${a.chunks?'· '+a.chunks+' 段 / '+a.mb+' MB':''} ${a.asr?'· '+esc(a.asr):''}</div>
      </div>
      <div class="row">
        <button class="btn" onclick="chkAt(${i},this)">查状态</button>
        ${a.running?`<button class="btn danger" onclick="stopA('${a.rid}',this)" ${a.stopping?'disabled':''}>${a.stopping?'收尾中…':'停止'}</button>`:
          `<button class="btn primary" onclick="startA('${a.rid}')">开始</button>`}
        <button class="btn danger" onclick="delA(${i})">删除</button>
      </div></div>`).join(''):'还没有直播间，点右上角「＋ 添加直播间」';
  }

  const anKey=JSON.stringify(S.anchors.map(a=>[a.rid,a.name,a.platform,a.disabled,a.mode,a.window]));
  if(anKey!==AN_KEY&&!pressing()){
  AN_KEY=anKey;
  $('#an-body').innerHTML=S.anchors.map((a,i)=>`<tr>
    <td>${plBadge(a.platform)}${esc(a.name)}${a.disabled?' <span class="badge">已停用</span>':''}</td><td style="color:var(--dim)" title="${esc(a.rid)}">${esc(shortRid(a.platform,a.rid))}</td>
    <td>${modeSel(a,i)}</td>
    <td style="color:var(--dim)">${esc(a.window||'跟随全局')}</td>
    <td class="row"><button class="btn" onclick="editWindow(${i})">时段</button>
      <button class="btn" onclick="toggleA(${i})">${a.disabled?'启用':'停用'}</button>
      <button class="btn danger" onclick="delA(${i})">删除</button></td></tr>`).join('')
    ||'<tr><td colspan="5" class="empty">暂无</td></tr>';
  }

  const fmtStart=t=>String(t||'').replace(/^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2}).*$/,'$1-$2-$3 $4:$5');
  const AP=S.asr_prog||{};
  const seKey=JSON.stringify([S.sessions,S.asr_prog]);
  if(seKey!==SE_KEY&&!pressing()){
  SE_KEY=seKey;
  $('#se-body').innerHTML=(S.sessions||[]).map((s,i)=>{
    const busy=!!(AP.dir&&AP.dir===s.dir), pct=busy?Math.min(99,AP.pct||0):0;
    return `<tr>
    <td>${s.platform?plBadge(s.platform):''}${esc(s.anchor)}</td><td style="color:var(--dim)">${esc(fmtStart(s.start))}</td>
    <td>${modeText(s.mode)}</td>
    <td>${s.mb} MB</td>
    <td>${s.modules? s.modules+' 模块':'—'}${s.short?` <span class="badge warn">稿只到 ${fmtDur(s.srt_end)}</span>`:''}${busy?` <span class="badge ok">${AP.phase||'转写'} ${pct}%</span>`:''}</td>
    <td class="row"><button class="btn" onclick="openS(${i})">查看</button>
      <button class="btn" onclick="openDir('${s.dir.replace(/\\/g,'\\\\')}')">打开文件夹</button>
      ${busy?`<button class="btn" disabled>${pct}%</button>`
        :((s.has_md&&!s.short)?'':`<button class="btn" onclick="proc('${s.dir.replace(/\\/g,'\\\\')}','${esc(s.anchor)}')">${s.short?'重跑转写':'补跑转写'}</button>`)}
      ${(s.has_srt&&!busy)?`<button class="btn" onclick="proofOnly('${s.dir.replace(/\\/g,'\\\\')}','${esc(s.anchor)}')" title="只拿已有逐字稿去大模型审校纠错，不重跑语音转写">${s.has_proof?'重精转':'精转'}</button>`:''}
      <button class="btn danger" onclick="delS(${i})" title="删除这个场次的录制文件和逐字稿，不可恢复">删除</button>
    </td></tr>`}).join('')||'<tr><td colspan="6" class="empty">还没有录制</td></tr>';
  }

  // 设置页以前每 2 秒被整份覆盖，正在输入的 API Key / 话术会被冲掉。
  // 现在只在「设置」页可见、没在输入、也没改过时才回填。
  const st=S.settings||{};
  const ae=document.activeElement;
  const typing=!!(ae&&(ae.tagName==='INPUT'||ae.tagName==='TEXTAREA'||ae.tagName==='SELECT'));
  if(CUR_TAB==='st'&&!SET_DIRTY&&!typing){
  $('#o-mode').value=st.record_mode||'audio'; $('#o-model').value=st.transcribe_model||'small';
  $('#o-chunk').value=st.chunk_minutes||30; $('#o-poll').value=st.poll_seconds||45;
  $('#o-keep').value=st.keep_days??14; $('#o-prompt').value=String(!!st.transcribe_prompt);
  $('#o-hot').value=String(st.asr_hotwords!==false);
  $('#o-proof').value=String(st.proofread_enabled!==false);
  $('#o-arkkey').value=st.ark_api_key||'';
  $('#o-arkmodel').value=st.ark_model||'doubao-seed-2-1-lite-260915';
  $('#o-keepts').value=String(!!st.keep_ts);
  $('#o-resume').value=st.resume_window??30;
  $('#o-rename').value=st.rename_rule||'';
  $('#o-maxtasks').value=st.max_tasks??3; $('#o-maxsplit').value=st.max_split??0;
  $('#o-diskmin').value=st.disk_min_gb??2;
  $('#o-minshort').value=st.min_valid_seconds??25;
  $('#o-window').value=st.watch_window||'';
  $('#o-layout').value=st.folder_layout||'author';
  $('#o-post').value=st.post_script||'';
  $('#o-tplstart').value=st.notify_start_tpl||'';
  $('#o-tplend').value=st.notify_end_tpl||'';
  $('#o-sound').value=String(st.sound_enabled!==false);
  $('#o-notify').value=String(!!st.notify_enabled);
  $('#o-ntype').value=st.notify_type||'feishu';
  $('#o-atall').value=String(st.notify_at_all!==false);
  $('#o-webhook').value=st.notify_webhook||'';
  $('#o-quality').value=(st.quality_order||['SD1'])[0];
  $('#env').innerHTML=`版本：v${esc(S.meta.version||'—')}<br>输出目录：${esc(S.meta.output)} <button class="btn" onclick="openDir('')">打开文件夹</button>`
    +`<br>ffmpeg：${esc(S.meta.ffmpeg)}<br>程序目录：${esc(S.meta.root)}`;
  }
}

async function stopA(rid,btn){
  if(btn){btn.disabled=true;btn.textContent='停止中…';}
  try{
    const r=await api('/api/stop',{rid});
    if(!r.ok)alert(r.msg||'停止失败');
  }catch(e){
    alert('停止请求失败：'+e);
    if(btn){btn.disabled=false;btn.textContent='停止';}
  }
  refresh();
}
async function startA(rid){const r=await api('/api/start',{rid});if(!r.ok)alert(r.msg);refresh()}
async function chkAt(i,btn){await chk(S.anchors[i].rid,btn)}
async function chk(rid,btn){
  const old=btn?btn.textContent:'';
  if(btn){btn.disabled=true;btn.textContent='查询中…';}
  try{
    const r=await api('/api/check',{rid});
    alert(r.error?('查询失败：'+r.error):(r.live?'在播：'+r.title+'\n在线 '+r.user_count+'\n清晰度档位 '+r.qualities.join('/'):'未在播'));
    refresh();
  }catch(e){alert('查询失败：'+e);}
  finally{if(btn){btn.disabled=false;btn.textContent=old;}}
}
async function delA(i){
  const a=S.anchors[i]; if(!a)return;
  const msg=`删除直播间「${a.name||a.rid}」？`+(a.running?'\n当前正在录制或盯开播，删除前会先停止。':'');
  if(!confirm(msg))return;
  if(a.running){try{await api('/api/stop',{rid:a.rid})}catch(e){}}
  const r=await api('/api/anchors',{anchors:S.anchors.filter((_,j)=>j!==i)});
  if(r&&r.ok===false){alert(r.msg||'删除失败');}
  refresh();
}
async function editWindow(i){
  const a=S.anchors[i];
  const v=prompt('这个间单独的盯盘时段（如 19:00-23:30，留空跟随全局）：', a.window||'');
  if(v===null)return;
  a.window=v.trim(); await api('/api/anchors',{anchors:S.anchors}); refresh();
}
let FP_MANUAL=false;
$('#f-platform').addEventListener('change',()=>{FP_MANUAL=!!$('#f-platform').value;});
$('#btn-add').onclick=async()=>{
  const raw=$('#f-rid').value.trim(); let name=$('#f-name').value.trim();
  const forced=$('#f-platform').value;
  if(!raw)return alert('粘一条直播间链接、分享文案、直播流地址，或填 rid');
  let rid=raw.replace(/\s+/g,''); let plat=forced;
  const bareDouyin=!forced&&/^\d{5,16}$/.test(rid);
  const bareKs=forced==='kuaishou'&&/^[A-Za-z0-9_-]{3,64}$/.test(rid);
  const bareXhs=forced==='xiaohongshu'&&(/^[0-9a-fA-F]{24}$/.test(rid)||/^\d{10,20}$/.test(rid));
  if(!bareDouyin&&!bareKs&&!bareXhs){
    $('#add-hint').textContent='正在识别平台、跟链接、读昵称…';
    const r=await api('/api/resolve',{text:raw,platform:forced});
    if(!r||!r.ok||!r.rid){ $('#add-hint').textContent=''; return alert((r&&r.msg)||'没解析出直播间'); }
    rid=r.rid; plat=r.platform||plat||'douyin'; if(!name)name=r.name||'';
    $('#add-hint').textContent=`已识别：${plLabel(plat)} · ${r.name||'未取到昵称'}${plat==='shipinhao'?'（仅本次有效）':' · 添加后点「查状态」看在不在播'}`;
    if(!name)name=r.name||(plat==='shipinhao'?'视频号直播流':rid);
  } else if(!plat){plat='douyin';}
  if(S.anchors.some(a=>a.rid===rid))return alert('这个直播间已经在列表里了');
  S.anchors.push({name:name||rid,rid,platform:plat,mode:$('#f-mode').value,quality:$('#f-q').value,
    window:$('#f-window').value.trim()});
  await api('/api/anchors',{anchors:S.anchors});
  $('#f-name').value='';$('#f-rid').value='';$('#f-window').value='';$('#f-platform').value='';FP_MANUAL=false;refresh();
  toggleAdd(false);
  alert(`已添加：${name||rid}\n点它右边的「开始」就开始盯开播`);
};
function toggleAdd(on){const box=$('#ov-add');const show=on===undefined?box.style.display==='none':!!on;box.style.display=show?'block':'none';if(show)$('#f-rid').focus();}
$('#f-rid').addEventListener('input',()=>{
  const t=$('#f-rid').value;
  const m=t.match(/【([^】]{1,40})】/);
  if(m && !$('#f-name').value.trim())$('#f-name').value=m[1];
  const _f=$('#f-platform').value;
  $('#add-hint').textContent=/^\d{5,16}$/.test(t.trim())&&(!_f||_f==='douyin')?'':'整段分享文案或链接都可以直接粘，点「新增直播间」会自动识别平台、跟链接、填昵称';
  // 用户没手动动过平台下拉时，输入内容变了就跟着重新识别（避免先粘小红书、再改成抖音时平台还停在旧值）
  if(!FP_MANUAL){const _p=t.trim()?detectPl(t):'';if($('#f-platform').value!==(_p||''))$('#f-platform').value=_p||'';}
});
$('#btn-save').onclick=async()=>{
  const q=$('#o-quality').value||'SD1';
  const order=[q,['SD1','SD2','HD1','FULL_HD1'].filter(x=>x!==q)].flat();
  await api('/api/settings',{record_mode:$('#o-mode').value,transcribe_model:$('#o-model').value,
    chunk_minutes:+$('#o-chunk').value,poll_seconds:+$('#o-poll').value,keep_days:+$('#o-keep').value,
    keep_ts:$('#o-keepts').value==='true',
    transcribe_prompt:$('#o-prompt').value==='true',
    asr_hotwords:$('#o-hot').value==='true',
    proofread_enabled:$('#o-proof').value==='true',
    ark_api_key:$('#o-arkkey').value.trim(),
    ark_model:$('#o-arkmodel').value.trim(),
    quality_order:order,
    resume_window:+$('#o-resume').value,
    rename_rule:$('#o-rename').value.trim(),
    max_tasks:+$('#o-maxtasks').value,
    max_split:+$('#o-maxsplit').value,
    disk_min_gb:+$('#o-diskmin').value,
    min_valid_seconds:+$('#o-minshort').value,
    watch_window:$('#o-window').value.trim(),
    folder_layout:$('#o-layout').value,
    post_script:$('#o-post').value.trim(),
    notify_start_tpl:$('#o-tplstart').value.trim(),
    notify_end_tpl:$('#o-tplend').value.trim(),
    sound_enabled:$('#o-sound').value==='true',
    notify_enabled:$('#o-notify').value==='true',
    notify_type:$('#o-ntype').value,
    notify_at_all:$('#o-atall').value==='true',
    notify_webhook:$('#o-webhook').value.trim()});
  SET_DIRTY=false; alert('已保存'); refresh();
};
async function proc(dir,name){const r=await api('/api/process',{dir,name});alert(r.msg);}
async function proofOnly(dir,name){const r=await api('/api/proofread',{dir,name});alert(r.msg);if(r.ok)refresh();}
async function delS(i){
  const s=(S.sessions||[])[i]; if(!s)return;
  const msg=`删除场次「${s.anchor} · ${s.start}」？\n\n录制文件、逐字稿、话术成稿会整个删掉（${s.mb} MB），不可恢复。`;
  if(!confirm(msg))return;
  const r=await api('/api/delete_session',{dir:s.dir});
  if(!r.ok){alert(r.msg||'删除失败');return;}
  alert(r.msg||'已删除');
  refresh();
}
async function openDir(d){const r=await api('/api/open_dir',{dir:d||''});if(!r.ok)alert(r.msg);}
async function copyPath(d){
  const p=d||S.meta.output;
  try{await navigator.clipboard.writeText(p);alert('已复制路径：\n'+p)}
  catch(e){prompt('手动复制这个路径：',p)}
}
let LS={dir:''};
async function browse(dir){$('#mask2').classList.add('on');await lsLoad(dir||'')}
async function lsLoad(dir){
  const r=await api('/api/ls?dir='+encodeURIComponent(dir||''));
  if(!r||!r.ok){$('#ls-list').innerHTML='<div class="empty">'+esc((r&&r.msg)||'打不开')+'</div>';return}
  LS.dir=r.path;
  $('#ls-path').textContent=r.path;
  $('#ls-list').innerHTML=(r.entries||[]).map(e=>`<div class="lsrow" data-dir="${e.dir?1:0}" data-path="${esc(e.path)}">
    <div class="n"><span>${e.dir?'📁':'📄'} ${esc(e.name)}</span></div>
    <div class="m">${e.dir?'文件夹':(e.size>=1?e.size+' MB':e.kb+' KB')} · ${e.mtime}${e.dir?'':' · 点下载'}</div></div>`).join('')
    ||'<div class="empty">这个文件夹还是空的</div>';
  $$('#ls-list .lsrow').forEach(row=>{
    const p=row.dataset.path, isDir=row.dataset.dir==='1';
    row.onclick=()=>{isDir?lsLoad(p):window.open('/api/file?path='+encodeURIComponent(p),'_blank')};
  });
}
$('#ls-close').onclick=()=>$('#mask2').classList.remove('on');
$('#mask2').onclick=e=>{if(e.target.id==='mask2')$('#mask2').classList.remove('on')};
$('#ls-open').onclick=()=>{if(LS.dir)openDir(LS.dir)};
$('#m-browse').onclick=()=>{if(CUR&&CUR.dir)browse(CUR.dir)};
async function startAll(){const r=await api('/api/start_all',{});alert(r.msg);refresh()}
async function stopAll(){if(!confirm('全部停止？'))return;
  const r=await api('/api/stop_all',{});alert(r.msg);refresh()}
async function toggleA(i){S.anchors[i].disabled=!S.anchors[i].disabled;
  await api('/api/anchors',{anchors:S.anchors});refresh()}

let CUR=null;
async function openS(i){
  CUR=S.sessions[i]; $('#m-title').textContent=`${CUR.anchor} · ${CUR.start}`;
  $('#mask').classList.add('on'); mtab('md');
  const d=await api('/api/session?dir='+encodeURIComponent(CUR.dir));
  $('#m-md').innerHTML=mdRender(d.script_md||'还没有话术成稿，可点「补跑转写」');
  $('#m-txt').textContent=d.transcript||'还没有逐字稿';
  $('#m-fl').innerHTML=(d.files||[]).map(f=>`<a href="/api/file?path=${encodeURIComponent(f.path)}"
    target="_blank">${f.name} · ${f.size}MB</a>`).join('');
}
$('#m-close').onclick=()=>$('#mask').classList.remove('on');
$('#m-open').onclick=()=>{if(CUR&&CUR.dir)openDir(CUR.dir)};
$('#mask').onclick=e=>{if(e.target.id==='mask')$('#mask').classList.remove('on')};
function mtab(k){$$('.mtabs button').forEach(b=>b.classList.toggle('on',b.dataset.mt===k));
  $('#m-md').style.display=k==='md'?'':'none';$('#m-txt').style.display=k==='txt'?'':'none';
  $('#m-fl').style.display=k==='fl'?'':'none';}
$$('.mtabs button').forEach(b=>b.onclick=()=>mtab(b.dataset.mt));

// 有录制或在播时 2 秒一刷，全空闲降到 4 秒；窗口在后台时不发请求
async function pollLoop(){
  if(!document.hidden){try{await refresh()}catch(e){}}
  const busy=(S.stats&&((S.stats.recording||0)+(S.stats.live||0)));
  setTimeout(pollLoop, document.hidden?5000:(busy?2000:4000));
}
pollLoop();
// 窗口从最小化/后台回来时立刻补一次，不用等下一个 2 秒
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh()});
</script></body></html>
"""


def serve(port: int = 8899, host: str = "127.0.0.1"):
    global MGR
    MGR = Manager()
    MGR.start()
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"[gui] 已启动：http://{host}:{port}")
    return srv

