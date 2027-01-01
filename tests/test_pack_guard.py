"""体积守门静态测试：spec 白名单、excludes、打包脚本串联与三条口径常量。"""
from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 批准的 collect_all 包白名单：包名 -> 原因关键字（改这里要先过评审）
APPROVED_COLLECT = {
    "yaml": "配置",
    "opencc": "简体",
    "webview": "窗口",
}
BANNED_COLLECT = {"playwright", "pypinyin", "hf_xet", "PIL", "PyQt5", "PySide6",
                  "torch", "tensorflow", "pandas", "matplotlib",
                  "faster_whisper", "ctranslate2", "onnxruntime", "tokenizers", "numpy"}
REQUIRED_EXCLUDES = {"tkinter", "playwright", "pypinyin", "hf_xet",
                     "PIL.AvifImagePlugin", "PIL.WebPImagePlugin",
                     "faster_whisper", "ctranslate2", "onnxruntime", "tokenizers", "numpy"}
LIMITS = {"main_mb": 90.0, "ffmpeg_mb": 25.0, "installer_mb": 70.0}


def _spec_doc():
    p = ROOT / "build" / "recorder_lite.spec"
    return p, ast.parse(p.read_text(encoding="utf-8"))


class TestPackGuard(unittest.TestCase):
    def test_collect_whitelist_has_reasons(self):
        _, tree = _spec_doc()
        found = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "COLLECT_PACKAGES" for t in node.targets):
                found = ast.literal_eval(node.value)
        self.assertIsInstance(found, dict, "spec 里必须有 COLLECT_PACKAGES 逐包白名单")
        self.assertTrue(found, "COLLECT_PACKAGES 不能为空")
        for pkg, reason in found.items():
            self.assertNotIn(pkg, BANNED_COLLECT, f"禁用包被收进 spec: {pkg}")
            self.assertIn(pkg, APPROVED_COLLECT, f"未批准的包名: {pkg}（先评审再加入白名单）")
            self.assertIsInstance(reason, str)
            self.assertGreaterEqual(len(reason.strip()), 4, f"{pkg} 必须写清为什么带")
            self.assertIn(APPROVED_COLLECT[pkg], reason, f"{pkg} 的原因说明不对")

    def test_required_excludes(self):
        _, tree = _spec_doc()
        excludes = None
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "excludes":
                excludes = set(ast.literal_eval(node.value))
        self.assertIsNotNone(excludes, "spec 里必须有 excludes")
        missing = REQUIRED_EXCLUDES - excludes
        self.assertFalse(missing, f"excludes 缺少：{sorted(missing)}")
        text = (ROOT / "build" / "recorder_lite.spec").read_text(encoding="utf-8")
        self.assertIn("_avif", text)
        self.assertIn("_webp", text)

    def test_pack_bat_runs_size_gate(self):
        bat = (ROOT / "打包成exe.bat").read_text(encoding="utf-8", errors="ignore")
        self.assertIn("scripts\\check_size.py", bat)
        self.assertIn("recorder_lite.spec", bat)
        self.assertIn("setup_lite.iss", bat)

    def test_lite_inno_excludes_are_root_anchored(self):
        iss = (ROOT / "build" / "setup_lite.iss").read_text(encoding="utf-8")
        files_line = next(line for line in iss.splitlines()
                          if line.startswith('Source: "{#SrcDir}\\*"'))
        for pattern in (r"\data\models\*", r"\output\*", r"\logs\*",
                        r"\config\*", r"\bin\icon_src_*.png"):
            self.assertIn(pattern, files_line, f"安装排除规则必须锚定根目录：{pattern}")
        self.assertIn(r'Source: "{#SrcDir}\config\*"', iss)

    def test_thresholds_unchanged(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import size_report as sr
        self.assertEqual(sr.LIMITS, LIMITS)

    def test_check_size_exit_code(self):
        import subprocess
        p = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_size.py"),
                            "--app-dir", str(ROOT / "dist" / "__not_exist__")],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1, "产物缺失/超标时必须 exit 1")


if __name__ == "__main__":
    unittest.main()
