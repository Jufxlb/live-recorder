#!/usr/bin/env python3
"""简易版桌面入口：单窗口 + 托盘，只做抖音直播监控录制与转写。

和标准版共用录制/转写内核，但界面、配置、输出目录、端口、单实例互斥量都是独立的，
两个版本可以同时装、同时开。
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

os.environ.setdefault("RECORDER_EDITION", "lite")

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from recorder import APP_VERSION  # noqa: E402

WIN_TITLE = f"播记直播录制器（简易版） v{APP_VERSION}"
DEFAULT_PORT = 8898
MUTEX_NAME = "Local\\DouyinLiveRecorderLite_single_instance"


def bootstrap():
    bundled = ROOT / "ms-playwright"
    if bundled.exists():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(bundled))
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    for name in ("config", "output", "data", "logs"):
        (ROOT / name).mkdir(exist_ok=True)
    from gui.lite_manager import ensure_lite_config

    ensure_lite_config(ROOT / "config" / "anchors.yaml")


def _port_busy(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _is_ours(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=2) as r:
            data = json.loads(r.read().decode("utf-8"))
        ed = (data.get("meta") or {}).get("edition")
        return ed == "简易版" and "anchors" in data and "sessions" in data
    except Exception:
        return False


def _find_port(start: int = DEFAULT_PORT) -> tuple[int, bool]:
    for p in range(start, start + 12):
        if _port_busy(p):
            continue
        return p, False
    if _is_ours(start):
        return start, True
    return start, False


def _ours_port(start: int = DEFAULT_PORT) -> int:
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


def _focus_existing() -> bool:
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
        if buf.value.startswith("播记直播录制器（简易版）"):
            found.append(hwnd)
        return True

    u32.EnumWindows(cb, 0)
    if not found:
        return False
    hwnd = found[0]
    u32.ShowWindow(hwnd, 5)
    u32.ShowWindow(hwnd, 9)
    u32.SetForegroundWindow(hwnd)
    return True


def _hand_to_existing() -> bool:
    port = _ours_port()
    if not port:
        return _focus_existing()
    link = " ".join(sys.argv[1:]).strip()
    if link:
        _post_json(port, "/api/add", {"text": link})
    r = _post_json(port, "/api/focus", {})
    if r.get("ok"):
        return True
    return _focus_existing()


def _light_title_bar(title: str, tries: int = 40) -> None:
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
            if buf.value == title:
                pid = wintypes.DWORD(0)
                u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == mypid:
                    hits.append(hwnd)
            return True

        u32.EnumWindows(cb, 0)
        if hits:
            try:
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hits[0], 20, ctypes.byref(ctypes.c_int(0)), ctypes.sizeof(ctypes.c_int))
            except Exception:
                pass
            return
        time.sleep(0.15)


_MUTEX = None


def _already_running() -> bool:
    global _MUTEX
    if sys.platform != "win32":
        return False
    import ctypes

    k32 = ctypes.windll.kernel32
    _MUTEX = k32.CreateMutexW(None, False, MUTEX_NAME)
    return k32.GetLastError() == 183


def _install_signal_handlers():
    import signal

    def _bye(signum, frame):
        try:
            from recorder import ffrec

            ffrec.kill_all()
        finally:
            os._exit(0)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _bye)
        except Exception:
            pass


def main():
    bootstrap()
    _install_signal_handlers()
    if _already_running():
        _hand_to_existing()
        return

    port, reuse = _find_port(int(os.environ.get("REC_PORT", str(DEFAULT_PORT))))
    if reuse or _is_ours(DEFAULT_PORT):
        _focus_existing()
        return
    url = f"http://127.0.0.1:{port}/"

    srv = None
    if not reuse:
        from gui.lite_server import serve

        srv = serve(port=port, host="127.0.0.1")
        threading.Thread(target=srv.serve_forever, daemon=True).start()

    import webview
    from PIL import Image

    icon_path = ROOT / "bin" / "recorder.ico"
    window = webview.create_window(
        WIN_TITLE, url,
        width=1120, height=720, min_size=(920, 600),
        background_color="#f1f4f9",
    )

    TRAY_STATE = {"icon": None, "hinted": False}

    def on_closing():
        try:
            window.hide()
        except Exception:
            pass
        ic = TRAY_STATE.get("icon")
        if ic and not TRAY_STATE["hinted"]:
            TRAY_STATE["hinted"] = True
            try:
                ic.notify("已最小化到托盘，录制继续运行。右键托盘图标可退出。", "直播录制器（简易版）")
            except Exception:
                pass
        return False

    window.events.closing += on_closing

    import gui.lite_server as lite_server

    def _show_window():
        if _focus_existing():
            return True
        try:
            window.show()
            return True
        except Exception:
            return False

    lite_server.FOCUS_CB = _show_window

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
            try:
                if lite_server.MGR is not None:
                    lite_server.MGR.shutdown()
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
            "live-recorder-lite", img, "直播录制器（简易版）",
            pystray.Menu(
                pystray.MenuItem("打开界面", show, default=True),
                pystray.MenuItem("退出", quit_app),
            ),
        )
        TRAY_STATE["icon"] = icon
        icon.run()

    threading.Thread(target=tray, daemon=True).start()
    threading.Thread(target=_light_title_bar, args=(WIN_TITLE,), daemon=True).start()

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
