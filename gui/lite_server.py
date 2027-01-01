"""简易版本地网页界面 + JSON API（只支持抖音、录画质两档、纯转写）。"""
from __future__ import annotations

import json
import mimetypes
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .lite_manager import LiteManager

MGR: LiteManager | None = None
FOCUS_CB = None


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
        if path == "/api/session":
            return _json(self, MGR.session_detail(q.get("dir", [""])[0]))
        if path == "/api/file":
            return self._serve_file(q.get("path", [""])[0])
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
                return _json(self, {"ok": bool(FOCUS_CB and FOCUS_CB())})
            if path == "/api/add":
                return _json(self, MGR.add_from_text(str(data.get("text", ""))))
            if path == "/api/anchor":
                return _json(self, MGR.update_anchor(
                    str(data.get("rid", "")),
                    data.get("mode") if "mode" in data else None,
                    data.get("quality") if "quality" in data else None))
            if path == "/api/anchor_delete":
                return _json(self, MGR.remove_anchor(str(data.get("rid", ""))))
            if path == "/api/start":
                return _json(self, MGR.start_anchor(str(data.get("rid", "")), data.get("name", ""),
                                                   str(data.get("mode", "")), str(data.get("quality", ""))))
            if path == "/api/stop":
                return _json(self, MGR.stop_anchor(str(data.get("rid", ""))))
            if path == "/api/check":
                return _json(self, MGR.check(str(data.get("rid", ""))))
            if path == "/api/process":
                return _json(self, MGR.process(data.get("dir", ""), data.get("name", "")))
            if path == "/api/delete_session":
                return _json(self, MGR.delete_session(data.get("dir", "")))
            if path == "/api/open_dir":
                return _json(self, MGR.open_dir(data.get("dir", "")))
            if path == "/api/settings":
                return _json(self, MGR.save_settings(data))
        except Exception as e:
            return _json(self, {"ok": False, "msg": repr(e)}, 500)
        return _json(self, {"ok": False, "msg": "not found"}, 404)


PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>播记直播录制器（简易版）</title>
<style>
:root{--bg:#f1f4f9;--panel:#fff;--line:#dfe6ef;--line2:#e8edf4;--txt:#101828;--txt2:#344054;--dim:#667085;--muted:#98a2b3;--ok:#0f9d76;--ok-bg:#e7f7f0;--ok-txt:#0b7a5c;--warn:#b54708;--warn-bg:#fff4e5;--warn-txt:#b54708;--bad:#d92d20;--bad-bg:#fef0ef;--well:#f7f9fc;--link:#1570ef;--mask:rgba(16,24,40,.32)}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 600px at 50% -120px,#fff,#f1f4f9 62%);color:var(--txt);font:14px/1.65 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1120px;margin:0 auto;padding:18px 18px 60px}
header{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:14px}
.brand{display:flex;align-items:center;gap:10px}
.logo{width:34px;height:34px;border-radius:9px;background:linear-gradient(135deg,#2bd97a,#0b8f50);display:grid;place-items:center;font-weight:700;color:#fff}
.brand h1{font-size:17px;margin:0;letter-spacing:.5px}
.brand .sub{color:var(--dim);font-size:12px}
nav{display:flex;gap:6px;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:5px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
nav button{background:none;border:0;color:var(--dim);padding:7px 16px;border-radius:8px;cursor:pointer;font-size:13px}
nav button:hover{color:var(--txt2)}
nav button.on{background:#e9eff7;color:#101828;font-weight:600}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:16px 0}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:14px 16px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
.card .k{color:var(--dim);font-size:12px}
.card .v{font-size:22px;font-weight:600;margin-top:2px}
.card .v small{font-size:12px;color:var(--dim);font-weight:400}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:6px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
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
.badge.ok{background:var(--ok-bg);color:var(--ok-txt)}
.badge.warn{background:var(--warn-bg);color:var(--warn-txt)}
select.mini{background:#eef2f7;color:#475467;border:1px solid #d5dde8;border-radius:20px;font-size:12px;padding:2px 4px;cursor:pointer;outline:none}
select.mini:hover{border-color:#9fb0c4;color:#1d2939}
select.mini:disabled{opacity:.55;cursor:not-allowed}
.btn{background:#fff;border:1px solid #cfd8e3;color:var(--txt);padding:6px 12px;border-radius:9px;cursor:pointer;font-size:12px}
.btn:hover{border-color:#9fb0c4;background:#f8fafc}
.btn:disabled{opacity:.45;cursor:not-allowed}
.btn.primary{background:linear-gradient(135deg,#2bd97a,#0e9a56);border:0;color:#04220f;font-weight:600}
.btn.primary:hover{filter:brightness(1.03)}
.btn.primary:disabled{background:#d7ebe0;color:#6f8f80;filter:none}
.btn.danger{color:var(--bad);border-color:#f3c3be}
.btn.danger:hover{border-color:#e59a92;background:var(--bad-bg)}
.btn.ghost{background:none;color:var(--dim)}
.row{display:flex;gap:8px;align-items:center;white-space:nowrap}
.addbox{margin:0 0 12px;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.addbox input{flex:1;min-width:260px;background:#fff;border:1px solid #d5dde8;color:var(--txt);padding:9px 12px;border-radius:10px;font-size:13px;outline:none}
.addbox input:focus{border-color:var(--ok);box-shadow:0 0 0 3px rgba(15,157,118,.12)}
.hint{color:#7a8699;font-size:12px}
.empty{color:var(--dim);text-align:center;padding:30px}
.form{display:grid;grid-template-columns:repeat(2,1fr);gap:12px;padding:16px;max-width:720px}
.form label{display:block;color:var(--dim);font-size:12px;margin-bottom:4px}
.form input,.form select{width:100%;background:#fff;border:1px solid #d5dde8;color:var(--txt);padding:9px 10px;border-radius:9px;font-size:13px;outline:none}
.form input:focus,.form select:focus{border-color:var(--ok);box-shadow:0 0 0 3px rgba(15,157,118,.12)}
.form .full{grid-column:1/-1}
.box{background:var(--well);border:1px solid var(--line2);border-radius:10px;padding:10px 12px;font-size:12px;color:var(--txt2);word-break:break-all}
.log{white-space:pre-wrap;background:var(--well);border:1px solid var(--line2);border-radius:12px;padding:10px 12px;height:120px;overflow:auto;font:12px/1.6 ui-monospace,Menlo,Consolas,monospace;color:#475467;margin-top:12px}
.mask{position:fixed;inset:0;background:var(--mask);backdrop-filter:blur(3px);display:none;place-items:center;z-index:50}
.mask.on{display:grid}
.modal{width:min(900px,94vw);height:min(720px,90vh);background:#fff;border:1px solid var(--line);border-radius:16px;display:flex;flex-direction:column;overflow:hidden;box-shadow:0 20px 48px rgba(16,24,40,.18)}
.modal header{padding:14px 18px;border-bottom:1px solid var(--line2);margin:0}
.modal header h3{margin:0;font-size:15px}
.body{flex:1;overflow:auto;padding:16px 20px;font-size:13px}
.body pre{white-space:pre-wrap;word-break:break-word;margin:0;font:14px/2 inherit}
.files{display:flex;gap:14px;padding:10px 20px;border-top:1px solid var(--line2);flex-wrap:wrap}
.files a{color:var(--link);text-decoration:none;font-size:12px}
.foot{color:var(--muted);font-size:12px;margin-top:14px;line-height:1.8}
</style></head>
<body>
<div class="wrap">
<header>
  <div class="brand"><div class="logo">简</div>
    <div><h1>播记直播录制器（简易版）<span style="font-size:11px;color:var(--dim);font-weight:400;margin-left:6px">v<span id="ver"></span></span></h1>
      <div class="sub">仅支持抖音直播间 · 只录视频（标清/高清）或音频 · 自动转文字</div></div>
  </div>
  <nav><button data-tab="ov" class="on">直播间</button><button data-tab="se">录制记录</button><button data-tab="st">设置</button></nav>
</header>

<section id="ov" class="on">
  <div class="cards">
    <div class="card"><div class="k">监控录制中</div><div class="v" id="c-rec">0</div></div>
    <div class="card"><div class="k">正在直播</div><div class="v" id="c-live">0</div></div>
    <div class="card"><div class="k">录制记录</div><div class="v" id="c-ses">0</div></div>
    <div class="card"><div class="k">剩余磁盘</div><div class="v" id="c-free">-</div></div>
  </div>
  <div class="addbox">
    <input id="add-text" placeholder="粘贴抖音直播间链接或房间号，例如 123456789 或 https://live.douyin.com/123456789">
    <button class="btn primary" id="btn-add">添加直播间</button>
    <span class="hint">简易版只支持抖音直播间，不支持快手 / 小红书 / 视频号</span>
  </div>
  <div class="panel">
    <table><thead><tr><th style="width:30%">直播间</th><th>状态</th><th>录制内容</th><th>画质</th><th>进度</th><th style="width:220px">操作</th></tr></thead>
    <tbody id="ov-body"></tbody></table>
  </div>
  <div class="log" id="log"></div>
</section>

<section id="se">
  <div class="panel">
    <table><thead><tr><th>直播间</th><th>开始时间</th><th>录制内容</th><th>大小</th><th>文字稿</th><th style="width:260px">操作</th></tr></thead>
    <tbody id="se-body"></tbody></table>
  </div>
</section>

<section id="st">
  <div class="panel"><div class="form">
    <div><label>默认录制内容</label><select id="s-mode"><option value="video">录画面（视频）</option><option value="audio">仅录音（音频）</option></select></div>
    <div><label>默认画质</label><select id="s-quality"><option value="SD1">标清（540p）</option><option value="SD2">高清（720p）</option></select></div>
    <div><label>开播检测间隔（秒）</label><input id="s-poll" type="number" min="10" max="600" step="5"></div>
    <div><label>转写速度</label><select id="s-asr-fast"><option value="true">快速（推荐）</option><option value="false">均衡（重要场次）</option></select></div>
    <div><label>识别模型</label><select id="s-asr-model"><option value="small">标准（约181MB，较快）</option><option value="medium">高准确（约514MB，较慢）</option></select></div>
    <div class="full"><label>保存位置</label><div class="box" id="s-out"></div></div>
    <div class="full" style="display:flex;gap:8px;align-items:center">
      <button class="btn primary" id="btn-save">保存设置</button>
      <button class="btn" id="btn-open-out">打开保存位置</button>
      <span class="hint" id="save-tip"></span>
    </div>
    <div class="full hint">简易版：只支持抖音直播间，只录视频或音频，录完自动把声音转成文字。标准模型约 181MB；带货口播错字多时可切高准确模型（约 514MB，首次切换时下载）。快速档约比均衡档快 30%–40%，重要场次可切均衡。</div>
  </div></div>
</section>

<div class="foot">日志：<span id="log-tail">-</span></div>
</div>

<div class="mask" id="mask"><div class="modal">
  <header><h3 id="m-title">文字稿</h3><div class="row"><button class="btn ghost" id="m-close">关闭</button></div></header>
  <div class="body"><pre id="m-txt"></pre></div>
  <div class="files" id="m-files"></div>
</div></div>

<script>
const $=s=>document.querySelector(s), $$=s=>Array.from(document.querySelectorAll(s));
let S=null, CUR_TAB='ov', SDIRS=[], editing=false, MODAL=null;
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const api=async(p,d)=>{const r=await fetch(p,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(d||{})});return r.json()};
const fmtDur=sec=>{sec=Math.max(0,Math.floor(sec||0));const h=Math.floor(sec/3600),m=Math.floor(sec%3600/60),s=sec%60;return h?`${h}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`:`${m}:${String(s).padStart(2,'0')}`};
const fmtStart=s=>{const m=/^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})$/.exec(s||'');return m?`${m[2]}-${m[3]} ${m[4]}:${m[5]}`:(s||'')};
const modeName=m=>m==='audio'?'仅录音':'录画面';
const qualName=q=>q==='SD2'?'高清 720p':'标清 540p';
function tab(n){CUR_TAB=n;$$('nav button').forEach(b=>b.classList.toggle('on',b.dataset.tab===n));$$('section').forEach(s=>s.classList.toggle('on',s.id===n));if(n==='se')refreshSe();}

function renderOv(){
  const A=S.anchors||[];
  $('#c-rec').textContent=S.stats.recording||0;
  $('#c-live').textContent=S.stats.live||0;
  $('#c-ses').textContent=S.stats.sessions||0;
  $('#c-free').textContent=(S.stats.free_gb||0)+' GB';
  $('#ov-body').innerHTML=A.map(a=>`<tr>
    <td><b>${esc(a.name)}</b><div class="hint">${esc(a.rid)}</div></td>
    <td><span class="dot ${a.live?'on-dot':'off-dot'}"></span>${a.live?`<span class="badge live">直播中</span>`:`<span class="badge">未开播</span>`} ${a.running?`<span class="badge rec">${a.stopping?'停止中…':'录制中'}</span>`:''}</td>
    <td><select class="mini" data-role="mode" data-rid="${esc(a.rid)}" ${a.running?'disabled':''}>
      <option value="video" ${a.mode==='video'?'selected':''}>录画面</option>
      <option value="audio" ${a.mode==='audio'?'selected':''}>仅录音</option></select></td>
    <td><select class="mini" data-role="quality" data-rid="${esc(a.rid)}" ${a.running||a.mode==='audio'?'disabled':''}>
      <option value="SD1" ${a.quality==='SD1'?'selected':''}>标清 540p</option>
      <option value="SD2" ${a.quality==='SD2'?'selected':''}>高清 720p</option></select></td>
    <td>${esc(a.asr||'待机')}${a.running?` <span class="hint">${fmtDur(a.rec_sec)} · ${a.mb||0} MB</span>`:''}</td>
    <td><div class="row">
      ${a.running
        ? `<button class="btn" onclick="stopA('${esc(a.rid)}',this)" ${a.stopping?'disabled':''}>${a.stopping?'停止中…':'停止'}</button>`
        : `<button class="btn primary" onclick="startA('${esc(a.rid)}')">开始监控</button>`}
      <button class="btn" onclick="checkA('${esc(a.rid)}',this)">查状态</button>
      <button class="btn danger" onclick="delA('${esc(a.rid)}')">删除</button>
    </div></td></tr>`).join('')||'<tr><td colspan="6" class="empty">还没有直播间，在上面粘贴抖音直播间链接或房间号添加</td></tr>';
  $$('#ov-body select').forEach(sel=>sel.onchange=async()=>{
    editing=true; const rid=sel.dataset.rid, role=sel.dataset.role;
    const r=await api('/api/anchor', role==='mode'?{rid,mode:sel.value}:{rid,quality:sel.value});
    editing=false;
    if(!r.ok){alert(r.msg||'修改失败');refresh();return;}
    refresh();
  });
  $('#log').textContent=(S.logs||[]).slice(-30).join('\n');
  const last=(S.logs||[]).slice(-1)[0]||'-'; $('#log-tail').textContent=last;
}
function fmtEta(deadline){
  if(!deadline) return '正在估算剩余时间…';
  let sec=Math.max(0,Math.ceil(deadline-Date.now()/1000));
  if(sec<=1) return '即将完成';
  const h=Math.floor(sec/3600), m=Math.floor(sec%3600/60), r=sec%60;
  const mm=h?String(m).padStart(2,'0'):String(m);
  const ss=String(r).padStart(2,'0');
  return h?`预计剩余 ${h}:${mm}:${ss}`:`预计剩余 ${mm}:${ss}`;
}
function seStatus(s){
  if(!s.busy) return s.has_txt?['已转写','ok']:['未转写',''];
  if(s.phase==='下载模型') return [`模型下载 ${s.pct}%`,'rec'];
  if(s.phase==='转写') return [fmtEta(s.eta_deadline),'rec'];
  return [`${s.phase||'处理'}中…`,'rec'];
}
function refreshSe(){
  const ss=S.sessions||[]; SDIRS=ss.map(s=>s.dir);
  $('#se-body').innerHTML=ss.map((s,i)=>{
    const [st,cls]=seStatus(s);
    return `<tr>
    <td><b>${esc(s.anchor)}</b></td>
    <td>${esc(fmtStart(s.start))}</td>
    <td>${modeName(s.mode)}</td>
    <td>${s.mb} MB</td>
    <td><span class="badge ${cls}">${st}</span></td>
    <td><div class="row">
      <button class="btn" onclick="viewSe(${i})" ${s.has_txt?'':'disabled'}>查看文字</button>
      <button class="btn" onclick="asrSe(${i},this)" ${s.busy?'disabled':''}>${s.has_txt?'重新转写':'转写'}</button>
      <button class="btn" onclick="openDir('${esc(s.dir).replace(/\\/g,'\\\\')}')">文件夹</button>
      <button class="btn danger" onclick="delS(${i})">删除</button>
    </div></td></tr>`;
  }).join('')||'<tr><td colspan="6" class="empty">还没有录制记录</td></tr>';
}
async function startA(rid){
  editing=true;
  const r=await api('/api/start',{rid}); editing=false;
  if(!r.ok) alert(r.msg||'启动失败');
  refresh();
}
async function stopA(rid,btn){
  btn.disabled=true; btn.textContent='停止中…'; editing=true;
  try{
    const r=await api('/api/stop',{rid});
    if(!r.ok) alert(r.msg||'停止失败');
  }catch(e){ alert('停止请求失败：'+e); }
  editing=false; refresh();
}
async function checkA(rid,btn){
  btn.disabled=true; const old=btn.textContent; btn.textContent='查询中…';
  try{
    const r=await api('/api/check',{rid});
    if(!r.ok){ alert(r.msg||'查询失败'); }
    else if(r.live){ alert(`在播：${r.title||''}\n在线 ${r.user_count||0}`); }
    else { alert('未开播'); }
  }catch(e){ alert('查询请求失败：'+e); }
  finally{ btn.disabled=false; btn.textContent=old; refresh(); }
}
function delA(rid){
  const a=(S.anchors||[]).find(x=>x.rid===rid); if(!a) return;
  if(!confirm(`删除直播间「${a.name}」？只会从列表移除，已录的文件不会删。`)) return;
  api('/api/anchor_delete',{rid}).then(r=>{ if(!r.ok) alert(r.msg||'删除失败'); refresh(); });
}
async function asrSe(i,btn){
  const s=(S.sessions||[])[i]; if(!s) return;
  btn.disabled=true; btn.textContent='已加入…';
  const r=await api('/api/process',{dir:s.dir, name:s.anchor});
  if(!r.ok) alert(r.msg||'启动转写失败');
  refresh();
}
async function viewSe(i){
  const s=(S.sessions||[])[i]; if(!s) return;
  MODAL=s.dir;
  const d=await (await fetch('/api/session?dir='+encodeURIComponent(s.dir))).json();
  $('#m-title').textContent=`文字稿 · ${s.anchor} · ${fmtStart(s.start)}`;
  $('#m-txt').textContent=d.transcript||'（还没有逐字稿）';
  const files=(d.files||[]).filter(f=>/\.(txt|srt)$/i.test(f.name));
  $('#m-files').innerHTML=files.map(f=>`<a href="/api/file?path=${encodeURIComponent(f.path)}" target="_blank">${esc(f.name)}（${f.size} MB）</a>`).join('')||'<span class="hint">暂无稿件文件</span>';
  $('#mask').classList.add('on');
}
$('#m-close').onclick=()=>{ $('#mask').classList.remove('on'); MODAL=null; };
function openDir(dir){ api('/api/open_dir',{dir}).then(r=>{ if(!r.ok) alert(r.msg||'打不开'); }); }
function delS(i){
  const s=(S.sessions||[])[i]; if(!s) return;
  if(!confirm(`删除录制记录「${s.anchor} · ${fmtStart(s.start)}」？\n\n录制文件、文字稿会整个删掉（${s.mb} MB），不可恢复。`)) return;
  api('/api/delete_session',{dir:s.dir}).then(r=>{ if(!r.ok) alert(r.msg||'删除失败'); refresh(); });
}
$('#btn-add').onclick=async()=>{
  const t=$('#add-text').value.trim(); if(!t) return;
  const b=$('#btn-add'); b.disabled=true; b.textContent='解析中…';
  try{
    const r=await api('/api/add',{text:t});
    if(r.ok){ $('#add-text').value=''; refresh(); }
    else alert(r.msg||'添加失败');
  } finally { b.disabled=false; b.textContent='添加直播间'; }
};
$('#add-text').addEventListener('keydown',e=>{ if(e.key==='Enter') $('#btn-add').click(); });
function fillSettings(){
  if(!S) return; const st=S.settings;
  if(!editing){
    $('#s-mode').value=st.record_mode;
    $('#s-quality').value=st.quality;
    $('#s-poll').value=st.poll_seconds;
    $('#s-asr-fast').value=String(st.asr_fast!==false);
    $('#s-asr-model').value=(st.asr_model==='medium'?'medium':'small');
  }
  $('#s-out').textContent=st.output_path;
}
$('#btn-save').onclick=async()=>{
  const r=await api('/api/settings',{record_mode:$('#s-mode').value, quality:$('#s-quality').value, poll_seconds:+$('#s-poll').value, asr_fast:$('#s-asr-fast').value==='true', asr_model:$('#s-asr-model').value});
  $('#save-tip').textContent=r.ok?'已保存':'保存失败';
  if(r.ok) refresh();
};
$('#btn-open-out').onclick=()=>openDir('');
['s-mode','s-quality','s-poll','s-asr-fast','s-asr-model'].forEach(id=>{ const el=$('#'+id); el.addEventListener('focus',()=>{editing=true;}); el.addEventListener('blur',()=>{editing=false;}); el.addEventListener('change',()=>{editing=false;}); });

async function refresh(){
  if(editing) return;
  let j; try{ j=await (await fetch('/api/state')).json(); }catch(e){ return; }
  S=j; $('#ver').textContent=j.meta.version;
  if(!$('#s-mode').matches(':focus')&&!$('#s-quality').matches(':focus')&&!$('#s-poll').matches(':focus')&&!$('#s-asr-fast').matches(':focus')&&!$('#s-asr-model').matches(':focus')) fillSettings();
  renderOv(); if(CUR_TAB==='se') refreshSe();
}
$$('nav button').forEach(b=>b.onclick=()=>tab(b.dataset.tab));
refresh();
setInterval(refresh,2000);
setInterval(()=>{
  if(CUR_TAB==='se' && S && (S.sessions||[]).some(s=>s.busy)) refreshSe();
},1000);
</script></body></html>
"""


def serve(port: int = 8898, host: str = "127.0.0.1"):
    global MGR
    MGR = LiteManager()
    MGR.start()
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"[lite] 已启动：http://{host}:{port}")
    return srv
