"""版本号一致性：代码、安装脚本、说明文档、状态接口必须是同一个版本。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from .helpers import make_manager
except ImportError:  # 兼容 python -m unittest discover -s tests
    from helpers import make_manager

from recorder import APP_VERSION  # noqa: E402


class TestVersion(unittest.TestCase):
    def test_version_format(self):
        self.assertRegex(APP_VERSION, r"^\d+\.\d+\.\d+$")

    def test_installer_scripts_match(self):
        for name in ("setup.iss", "setup_lite.iss"):
            text = (ROOT / "build" / name).read_text(encoding="utf-8-sig")
            self.assertIn(f'#define AppVersion "{APP_VERSION}"', text, f"{name} 的 AppVersion 和代码不一致")

    def test_docs_match(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"当前版本 **v{APP_VERSION}**", readme)
        manual = (ROOT / "使用说明.txt").read_text(encoding="utf-8")
        self.assertIn(f"播记直播录制器_标准版_{APP_VERSION}.exe", manual)
        self.assertIn(f"播记直播录制器_简易版_{APP_VERSION}.exe", manual)
        changelog = (ROOT / "更新记录.md").read_text(encoding="utf-8")
        self.assertIn(f"## v{APP_VERSION}", changelog)

    def test_snapshot_meta_carries_version(self):
        with tempfile.TemporaryDirectory() as td:
            mgr, _ = make_manager(Path(td))
            self.assertEqual(mgr.snapshot()["meta"]["version"], APP_VERSION)

    def test_page_shows_version(self):
        from gui import server as gs

        self.assertIn('id="ver"', gs.PAGE)
        self.assertIn("S.meta.version", gs.PAGE)


if __name__ == "__main__":
    unittest.main()