"""极简监控面板：读 data/state.json，手机浏览器也能看。"""
from __future__ import annotations

import json
import mimetypes
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "state.json"

PAGE = """<!doctype html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>直播录制监控</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#0d1117;color:#e6edf3;font:14px/1.6 -apple-system,"PingFang SC",sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:18px}
h1{font-size:18px;margin:0 0 4px}
.sub{color:#8b949e;font-size:12px;margin-bottom:16px}
.card{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:14px;margin-bottom:12px}
.row{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;align-items:center}
.name{font-weight:600}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;margin-right:6px}
.on{background:#3fb950}.off{background:#484f58}
.meta{color:#8b949e;font-size:12px}
.badge{font-size:12px;padding:2px 8px;border-radius:20px;background:#21262d;color:#9da7b3}
.g{background:#0f3d22;color:#56d364}
.files a{color:#58a6ff;font-size:12px;margin-right:12px}
h2{font-size:15px;margin:22px 0 8px}
</style>
<div class=wrap>
<h1>直播录制监控</h1>
<div class=sub id=sub>加载中…</div>
<div id=anchors></div>
<h2>已完成</h2>
<div id=done></div>
<script>
const fmt=t=>new Date(t*1000).toLocaleTimeString('zh-CN',{hour12:false});
async function tick(){
  try{
    const d=await (await fetch('/status.json')).json();
    document.getElementById('sub').textContent =
      `更新 ${new Date(d.updated_at*1000).toLocaleTimeString('zh-CN',{hour12:false})} · 监控 ${Object.keys(d.anchors||{}).length} 个`;
    const a=Object.entries(d.anchors||{}).map(([rid,e])=>`
      <div class=card><div class=row>
        <div class=name><span class="dot ${e.live?'on':'off'}"></span>${e.name}</div>
        <div><span class="badge ${e.live?'g':''}">${e.live?'直播中':'未在播'}</span></div>
      </div>
      <div class=meta>${e.title||''} ${e.user_count?('· 在线 '+e.user_count):''}</div>
      <div class=meta>块 ${e.chunks||0} · ${e.mb||0} MB · 转写 ${e.asr||'-'} · 检查 ${e.last_check||'-'}</div>
      </div>`).join('');
    document.getElementById('anchors').innerHTML=a||'<div class=meta>没有配置主播</div>';
    document.getElementById('done').innerHTML=(d.done||[]).slice().reverse().map(x=>`
      <div class=card><div class=row><div class=name>${x.anchor}</div>
      <span class=badge>${x.rounds} 轮 · 完整度 ${x.full_rate}%</span></div>
      <div class=meta>${x.finished} · ${x.dir}</div></div>`).join('')||'<div class=meta>还没有完成的场次</div>';
  }catch(e){document.getElementById('sub').textContent='读不到 state.json（还没开跑？）'}
}
tick();setInterval(tick,5000);
</script>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 静音
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        if path == "/status.json":
            if STATE.exists():
                return self._send(200, STATE.read_bytes(), "application/json")
            return self._send(200, b'{"anchors":{},"done":[]}', "application/json")
        if path.startswith("/files/"):
            rel = unquote(path[len("/files/"):])
            target = (ROOT / rel).resolve()
            out = (ROOT / "output").resolve()
            if out not in target.parents and target != out:
                return self._send(403, b"forbidden", "text/plain")
            if target.is_dir():
                items = []
                for p in sorted(target.iterdir()):
                    size = p.stat().st_size / 1048576 if p.is_file() else 0
                    items.append(f'<li><a href="/files/{p.relative_to(ROOT).as_posix()}">{p.name}</a>'
                                 f"{' %.1fMB' % size if size else ''}</li>")
                html = "<meta charset=utf-8><body style='background:#0d1117;color:#e6edf3;font-family:sans-serif'>" \
                       f"<h2>{target.name}</h2><ul>{''.join(items)}</ul></body>"
                return self._send(200, html.encode(), "text/html; charset=utf-8")
            if target.is_file():
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                return self._send(200, target.read_bytes(), ctype)
        return self._send(404, b"not found", "text/plain")


def serve(port: int = 8899, host: str = "0.0.0.0"):
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"[panel] http://{host}:{port}  （本地看用 http://127.0.0.1:{port}）")
    srv.serve_forever()
