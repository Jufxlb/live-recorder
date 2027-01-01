"""测试公共件：把 Manager 指到临时目录、起一个随机端口的本地服务（不预热浏览器、不起后台线程）。"""
from __future__ import annotations

import dataclasses
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def make_manager(base: Path):
    """造一个只连临时目录的 Manager：不碰项目自己的 config / output / logs。"""
    from gui import server as gs

    out = base / "out"
    out.mkdir(parents=True, exist_ok=True)
    mgr = gs.Manager()
    mgr.cfg = dataclasses.replace(mgr.cfg, output_dir=str(out), anchors=[])
    mgr._log_path = base / "app.log"
    mgr.logs.clear()
    return mgr, out


def start_server(mgr):
    from gui import server as gs

    gs.MGR = mgr
    srv = ThreadingHTTPServer(("127.0.0.1", 0), gs.Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}"