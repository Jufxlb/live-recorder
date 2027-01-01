# -*- mode: python ; coding: utf-8 -*-
"""打包配置：原生窗口版（desktop.py）"""
from PyInstaller.utils.hooks import collect_all

datas, binaries, hidden = [], [], []
for pkg in ["faster_whisper", "ctranslate2", "yaml", "playwright",
            "onnxruntime", "tokenizers", "opencc", "webview", "pypinyin"]:
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hidden += h
    except Exception:
        pass

hidden += [
    "recorder", "recorder.session", "recorder.monitor", "recorder.split",
    "recorder.transcribe", "recorder.proofread", "recorder.ffrec", "recorder.panel", "recorder.linkparse",
    "recorder.browser", "recorder.config", "recorder.platforms",
    "gui", "gui.manager", "gui.server",
    "webview.platforms.edgechromium", "webview.platforms.winforms",
    "pystray._win32", "clr_loader", "pythonnet", "PIL.Image",
]

a = Analysis(
    [r"D:\Doubao\live-recorder\desktop.py"],
    pathex=[r"D:\Doubao\live-recorder"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pandas", "scipy", "torch", "tensorflow", "av"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name="抖音直播录制器", debug=False, strip=False, upx=False,
    console=False, icon=r"D:\Doubao\live-recorder\bin\recorder.ico",
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="抖音直播录制器")
