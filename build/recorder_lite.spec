# -*- mode: python ; coding: utf-8 -*-
"""简易版打包配置：原生窗口版（desktop_lite.py）

只带抖音录制 + 纯转写需要的东西：
- 取流走 recorder.browser_lite（纯 HTTP），不再打包 playwright / node.exe
- 不带语音模型（首次转写自动下载 small 模型）
- 剔除 pypinyin / hf_xet / Pillow 的 avif、webp 插件等无用重包
- COLLECT_PACKAGES 逐包白名单（tests/test_pack_guard.py 会静态校验）
"""
from PyInstaller.utils.hooks import collect_all

# 逐包白名单：包名 -> 为什么必须带（新增包必须先过 tests/test_pack_guard.py）
# 转写已改用外部轻量 whisper.cpp（bin/whisper/whisper-cli.exe），不再打包 Python ASR 栈
COLLECT_PACKAGES = {
    "yaml": "读写 config/anchors.yaml 配置",
    "opencc": "逐字稿繁转简体（recorder.asr_lite）",
    "webview": "pywebview 桌面窗口，复用系统 WebView2 运行时",
}

datas, binaries, hidden = [], [], []
for pkg, reason in COLLECT_PACKAGES.items():
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hidden += h
    except Exception:
        pass

hidden += [
    "recorder", "recorder.session", "recorder.ffrec", "recorder.browser",
    "recorder.browser_lite", "recorder.config", "recorder.platforms",
    "recorder.asr_lite", "recorder.notify", "gui", "gui.manager",
    "gui.lite_manager", "gui.lite_server",
    "webview.platforms.edgechromium", "webview.platforms.winforms",
    "pystray._win32", "clr_loader", "pythonnet", "PIL.Image",
]

a = Analysis(
    [r"D:\Doubao\live-recorder\desktop_lite.py"],
    pathex=[r"D:\Doubao\live-recorder"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pandas", "scipy", "torch", "tensorflow",
              "av", "pypinyin", "hf_xet", "playwright", "PIL.AvifImagePlugin",
              "PIL.WebPImagePlugin",
              # 简易版转写走 bin/whisper/whisper-cli.exe，以下 Python ASR 栈不再打包
              "faster_whisper", "ctranslate2", "onnxruntime", "tokenizers",
              "numpy", "numpy.libs", "numba", "llvmlite", "sympy"],
    noarchive=False,
)

# Pillow 的 avif/webp 解码插件托盘图标用不到，从二进制里彻底剔掉（省 ~8MB）
_DROP_BIN = ("\\pil\\_avif", "\\pil\\_webp")
a.binaries = [b for b in a.binaries
              if not any(x in b[0].replace("/", "\\").lower() for x in _DROP_BIN)]

pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name="播记直播录制器简易版", debug=False, strip=False, upx=False,
    console=False, icon=r"D:\Doubao\live-recorder\bin\recorder.ico",
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="播记直播录制器简易版")
