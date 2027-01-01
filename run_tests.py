#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键跑回归测试。

用法：
    python run_tests.py              # 跑 tests/ 下全部
    python run_tests.py words        # 只跑名字里带 words 的用例（按类名/方法名过滤）
    python run_tests.py -v           # 原样传给 unittest
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _flatten(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from _flatten(t)
        else:
            yield t


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    suite = loader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
    if argv and not argv[0].startswith("-"):
        key = argv[0].lower()
        suite = unittest.TestSuite(t for t in _flatten(suite) if key in t.id().lower())
    runner = unittest.TextTestRunner(verbosity=2)
    res = runner.run(suite)
    skipped = len(res.skipped)
    passed = res.testsRun - len(res.failures) - len(res.errors) - skipped
    print(f"\n合计 {res.testsRun} 项：通过 {passed}，失败 {len(res.failures)}，报错 {len(res.errors)}，跳过 {skipped}")
    return 0 if res.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())