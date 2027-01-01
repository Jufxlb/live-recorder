#!/usr/bin/env python3
"""桌面版入口：原生窗口 + 托盘。

界面还是原来那套网页，但不再借 Chrome 的 app 窗口——用 Windows 自带的
WebView2 起一个真窗口，关窗口即缩到托盘，录制不中断。
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import app as core  # noqa: E402
from recorder import APP_NAME, APP_VERSION  # noqa: E402

WIN_TITLE = f"{APP_NAME} v{APP_VERSION}"


def _port_busy(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _is_ours(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=2) as r:
            data = json.loads(r.read().decode("utf-8"))
        return "anchors" in data and "sessions" in data
    except Exception:
        return False


def _find_port(start: int = 8899) -> tuple[int, bool]:
    """返回 (端口, 是否是本程序已在跑)。"""
    for p in range(start, start + 12):
        if _port_busy(p):
            continue
        return p, False
    # 全部被占：如果 8899 是我们自己（上一次没关干净），直接复用
    if _is_ours(start):
        return start, True
    return start, False


def _ours_port(start: int = 8899) -> int:
    """找出本程序正在监听的端口（给第二次启动用）。"""
    for p in range(start, start + 12):
        if _is_ours(p):
            return p
    return 0


def _post_json(port: int, path: str, obj: dict) -> dict:
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=json.dumps(obj, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return {}


def _hand_to_existing() -> bool:
    """已有实例在跑：把窗口拉出来；命令行带了分享链接就顺手加进去。"""
    port = _ours_port()
    if not port:
        return _focus_existing()
    link = " ".join(sys.argv[1:]).strip()
    if link:
        _post_json(port, "/api/add", {"text": link})
    r = _post_json(port, "/api/focus", {})
    if r.get("ok"):
        return True
    # 接口没通（旧版本/异常）：再按窗口标题找一次，别让"双击没反应"发生
    return _focus_existing()


def _focus_existing() -> bool:
    """已经有实例在跑：把它的窗口拉到前台（缩在托盘的也拉出来），新进程退出。"""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    u32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        buf = ctypes.create_unicode_buffer(256)
        u32.GetWindowTextW(hwnd, buf, 256)
        if "直播录制器" in buf.value and "简易版" not in buf.value:
            found.append(hwnd)
        return True

    u32.EnumWindows(cb, 0)
    if not found:
        return False
    hwnd = found[0]
    u32.ShowWindow(hwnd, 5)          # SW_SHOW（关到托盘被 hide 过也能拉出来）
    u32.ShowWindow(hwnd, 9)          # SW_RESTORE
    u32.SetForegroundWindow(hwnd)
    return True


def _dark_title_bar(title: str, tries: int = 40) -> None:
    """把系统标题栏刷成深色，和界面一个调子。"""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    u32 = ctypes.windll.user32
    mypid = os.getpid()

    for _ in range(tries):
        hits = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, _):
            buf = ctypes.create_unicode_buffer(256)
            u32.GetWindowTextW(hwnd, buf, 256)
            if buf.value == title or (buf.value.startswith("直播录制器") and "简易版" not in buf.value):
                pid = wintypes.DWORD(0)
                u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == mypid:
                    hits.append(hwnd)
            return True

        u32.EnumWindows(cb, 0)
        if hits:
            hwnd = hits[0]
            try:
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, 20, ctypes.byref(ctypes.c_int(0)), ctypes.sizeof(ctypes.c_int))
            except Exception:
                pass
            return
        time.sleep(0.15)


_MUTEX = None


def _already_running() -> bool:
    """用命名互斥量判重：已经有本程序在跑就返回 True（顺带保住句柄不被回收）。"""
    global _MUTEX
    if sys.platform != "win32":
        return False
    import ctypes

    k32 = ctypes.windll.kernel32
    _MUTEX = k32.CreateMutexW(None, False, "Local\\DouyinLiveRecorder_single_instance")
    return k32.GetLastError() == 183      # ERROR_ALREADY_EXISTS


def main():
    core.bootstrap()
    core._install_signal_handlers()

    if _already_running():
        _hand_to_existing()               # 第二次启动＝"打开已有窗口"，带链接则直接加直播间
        return

    port, reuse = _find_port(int(os.environ.get("REC_PORT", "8899")))
    # 8899 上已经跑着我们自己：不再开第二个窗口（第二个 WebView2 会卡成"未响应"）
    if reuse or _is_ours(8899):
        _focus_existing()
        return
    url = f"http://127.0.0.1:{port}/"

    srv = None
    if not reuse:
        from gui.server import serve

        srv = serve(port=port, host="127.0.0.1")
        threading.Thread(target=srv.serve_forever, daemon=True).start()

    import webview
    from PIL import Image

    icon_path = ROOT / "bin" / "recorder.ico"
    window = webview.create_window(
        WIN_TITLE, url,
        width=1320, height=800, min_size=(1040, 640),
        background_color="#f1f4f9",
    )

    TRAY_STATE = {"icon": None, "hinted": False}

    def on_closing():
        # 关窗口不杀后端：录制还在跑，缩到托盘继续
        try:
            window.hide()
        except Exception:
            pass
        ic = TRAY_STATE.get("icon")
        if ic and not TRAY_STATE["hinted"]:
            TRAY_STATE["hinted"] = True
            try:
                ic.notify("已最小化到托盘，录制继续运行。右键托盘图标可退出。", "直播录制器")
            except Exception:
                pass
        return False

    window.events.closing += on_closing

    # 让 /api/focus 能把缩在托盘的窗口拉出来（第二次启动、外部脚本都能唤醒）
    import gui.server as gui_server

    def _show_window():
        # 优先 Win32 恢复：从 HTTP/托盘线程调 pywebview 的 show() 有可能卡住消息循环
        if _focus_existing():
            return True
        try:
            window.show()
            return True
        except Exception:
            return False

    gui_server.FOCUS_CB = _show_window

    # 双击时带一条分享链接/rid：直接加进直播间列表
    link = " ".join(sys.argv[1:]).strip()
    if link:
        def _add_later():
            time.sleep(2.5)
            _post_json(port, "/api/add", {"text": link})
        threading.Thread(target=_add_later, daemon=True).start()

    def tray():
        import pystray

        img = Image.open(icon_path) if icon_path.exists() else None

        def show(icon, item):
            if _focus_existing():
                return
            try:
                window.show()
            except Exception:
                pass

        def quit_app(icon, item):
            # 先让 Manager 停盯播/录制并关闭无头浏览器，再退出进程
            try:
                import gui.server as gui_server
                if gui_server.MGR is not None:
                    gui_server.MGR.shutdown()
            except Exception:
                pass
            try:
                from recorder import ffrec

                ffrec.kill_all()
            except Exception:
                pass
            try:
                if srv:
                    srv.shutdown()
            except Exception:
                pass
            icon.stop()
            os._exit(0)

        icon = pystray.Icon(
            "live-recorder", img, "直播录制器",
            pystray.Menu(
                pystray.MenuItem("打开界面", show, default=True),
                pystray.MenuItem("退出", quit_app),
            ),
        )
        TRAY_STATE["icon"] = icon
        icon.run()

    threading.Thread(target=tray, daemon=True).start()
    threading.Thread(target=_dark_title_bar, args=(WIN_TITLE,), daemon=True).start()

    if icon_path.exists():
        try:
            webview.start(icon=str(icon_path))
        except TypeError:
            webview.start()
    else:
        webview.start()

    if srv:
        try:
            srv.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    main()
