"""打包（PyInstaller）后的落地目录回归测试。

背景：onefile 模式下 `__file__` 指向临时解包目录 `_MEIPASS`，退出即删。
配置与日志若按 `__file__` 推算目录，用户改的档案、当天的日志全部丢失。
两处都必须认 `sys.frozen`，改走 `sys.executable` 所在目录。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import Config  # noqa: E402
from core.logger import Logger  # noqa: E402


class TestFrozenConfigDir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(self._restore)

    def _restore(self):
        # Config 是类级单例，别把临时路径留给后续用例
        Config.init(path_override=self.tmp / "restore.json")

    def test_frozen_portable_uses_exe_dir(self):
        """exe 旁边已经有 config.json = 便携用法，继续就地读写。"""
        fake_exe = self.tmp / "咚咚游戏助手.exe"
        (self.tmp / "config.json").write_text("{}", encoding="utf-8")
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "executable", str(fake_exe)):
            Config.init()
        self.assertEqual(Path(Config.config_path()).parent, self.tmp)

    def test_frozen_fresh_install_uses_appdata(self):
        """★ 第 67 轮：全新机器上双击 exe，不该往 exe 旁边扔 config.json。"""
        fake_exe = self.tmp / "咚咚游戏助手.exe"
        appdata = self.tmp / "appdata"
        appdata.mkdir()
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "executable", str(fake_exe)), \
                patch.dict(os.environ, {"APPDATA": str(appdata)}):
            Config.init()
        self.assertEqual(Path(Config.config_path()).parent,
                         appdata / "DongyuTool")
        self.assertFalse((self.tmp / "config.json").exists())

    def test_source_run_uses_appdata(self):
        """源码运行也遵循当前数据目录规则：默认写入 %APPDATA%\\DongyuTool。"""
        appdata = self.tmp / "appdata"
        appdata.mkdir()
        with patch.object(sys, "frozen", False, create=True), \
                patch.dict(os.environ, {"APPDATA": str(appdata)}):
            Config.init()
        self.assertEqual(Path(Config.config_path()).parent, appdata / "DongyuTool")


class TestFrozenLogDir(unittest.TestCase):
    """Logger 是模块级单例实例，不是类：直接调它的 init()。"""

    def setUp(self):
        self._orig = (Logger._log_dir, Logger._current_file, Logger._current_date)
        self.addCleanup(self._restore)

    def _restore(self):
        Logger._log_dir, Logger._current_file, Logger._current_date = self._orig

    def test_frozen_portable_logs_beside_exe(self):
        tmp = Path(tempfile.mkdtemp())
        fake_exe = tmp / "咚咚游戏助手.exe"
        (tmp / "config.json").write_text("{}", encoding="utf-8")
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "executable", str(fake_exe)):
            Logger.init()
        self.assertEqual(Path(Logger.log_dir), tmp / "logs")
        self.assertTrue((tmp / "logs").is_dir())

    def test_frozen_fresh_install_logs_to_appdata(self):
        """全新机器上不该在 exe 旁边建 logs\。"""
        tmp = Path(tempfile.mkdtemp())
        appdata = tmp / "appdata"
        appdata.mkdir()
        fake_exe = tmp / "咚咚游戏助手.exe"
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "executable", str(fake_exe)), \
                patch.dict(os.environ, {"APPDATA": str(appdata)}):
            Logger.init()
        self.assertEqual(Path(Logger.log_dir), appdata / "DongyuTool" / "logs")
        self.assertFalse((tmp / "logs").exists())

    def test_source_run_uses_appdata_logs(self):
        """源码运行的日志也默认落在 %APPDATA%\\DongyuTool\\logs。"""
        tmp = Path(tempfile.mkdtemp())
        appdata = tmp / "appdata"
        appdata.mkdir()
        with patch.object(sys, "frozen", False, create=True), \
                patch.dict(os.environ, {"APPDATA": str(appdata)}):
            Logger.init()
        self.assertEqual(Path(Logger.log_dir), appdata / "DongyuTool" / "logs")


class TestNoFrozenAttribute(unittest.TestCase):
    """源码运行根本没有 sys.frozen 这个属性，不能因此崩。"""

    def test_missing_attribute_is_safe(self):
        self.assertFalse(getattr(sys, "frozen", False))
        with patch.dict(os.environ, {}, clear=False):
            Config.init()
        self.assertTrue(Config.config_path())


if __name__ == "__main__":
    unittest.main()
