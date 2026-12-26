"""日志系统测试（offscreen，不写真实日志文件）。

只验证 core/logger._Logger 的纯逻辑：
- 未初始化时只发信号不写文件（信号格式 [级别] 消息，无时间戳）
- init：exe 目录可写 → 用 exe 同目录 logs；不可写 → APPDATA 回落；
  APPDATA 也没有 → home 回落（测试全部注入临时目录，绝不写真实位置）
- 写入格式 [时间戳] [级别] 消息，按天滚动（跨天自动新建当天文件）
- info / warn / error 三个级别按序落盘
- read_today：正常读取 / 文件不存在 / 读取异常均安全返回
- 写文件失败不向上传播（print 兜底），信号仍发出
- open_folder：仅在日志目录真实存在时调资源管理器（mock Popen）
- 模块单例 Logger 为 _Logger 实例、log_added 为 Signal

★ 真实日志文件落盘位置 / 资源管理器是否真实弹出无法自动验收，
  测试全程用临时目录 + mock，标 NEEDS_REVIEW（由人工真实运行确认）。
"""

import os
import sys
import unittest
import tempfile
import builtins
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Signal  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core import logger  # noqa: E402
from core.logger import _Logger  # noqa: E402


def _app():
    app = QApplication.instance()
    return app or QApplication(sys.argv)


class _FixedNow:
    """假 datetime.now() 返回值，只支持 strftime 两种格式。"""

    def __init__(self, date_str, time_str):
        self._d = date_str
        self._t = time_str

    def strftime(self, fmt):
        if fmt == "%Y-%m-%d":
            return self._d
        if fmt == "%Y-%m-%d %H:%M:%S":
            return self._t
        raise AssertionError(f"未预期的 strftime 格式: {fmt}")


class _FixedClock:
    """替换 core.logger.datetime，让 now() 返回固定时间。"""

    def __init__(self, date_str, time_str):
        self._date = date_str
        self._time = time_str

    def now(self):
        return _FixedNow(self._date, self._time)


class _LoggerTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmpdir = Path(self.tmp.name)
        # 每用例独立实例，避免全局单例状态串扰
        self.n = _Logger()
        self.received = []
        self.n.log_added.connect(self.received.append)


class TestUninitializedBehavior(_LoggerTestBase):
    """未初始化：只发信号，绝不写文件。"""

    def test_fresh_instance_has_no_dir_or_file(self):
        self.assertIsNone(self.n._log_dir)
        self.assertIsNone(self.n._current_file)
        self.assertIsNone(self.n._current_date)

    def test_info_emits_signal_without_timestamp(self):
        self.n.info("开机")
        self.assertEqual(self.received, ["[INFO] 开机"])
        self.assertIsNone(self.n._current_file)

    def test_warn_emits_signal_without_timestamp(self):
        self.n.warn("注意")
        self.assertEqual(self.received, ["[WARN] 注意"])

    def test_error_emits_signal_without_timestamp(self):
        self.n.error("炸了")
        self.assertEqual(self.received, ["[ERROR] 炸了"])

    def test_properties_empty_strings_when_uninitialized(self):
        self.assertEqual(self.n.log_dir, "")
        self.assertEqual(self.n.current_file, "")


class TestInit(_LoggerTestBase):
    """init 的目录选择：exe 目录 / APPDATA / home 三级回落。"""

    def _init_with_writable_exe_dir(self):
        """数据目录由 core.config.resolve_data_dir 决定（第 67 轮起统一入口）。"""
        p = mock.patch("core.config.resolve_data_dir", return_value=self.tmpdir)
        p.start()
        self.addCleanup(p.stop)
        access = mock.patch("os.access", return_value=True)
        access.start()
        self.addCleanup(access.stop)
        self.n.init()

    def _init_with_appdata(self):
        # resolve_data_dir 拿不到 → Logger 自己退到 %APPDATA%\DongyuTool\logs
        p = mock.patch("core.config.resolve_data_dir", side_effect=RuntimeError("boom"))
        p.start()
        self.addCleanup(p.stop)
        access = mock.patch("os.access", return_value=False)
        access.start()
        self.addCleanup(access.stop)
        env = mock.patch.dict(os.environ, {"APPDATA": str(self.tmpdir)})
        env.start()
        self.addCleanup(env.stop)
        self.n.init()

    def _init_with_home_fallback(self):
        p = mock.patch("core.config.resolve_data_dir", side_effect=RuntimeError("boom"))
        p.start()
        self.addCleanup(p.stop)
        access = mock.patch("os.access", return_value=False)
        access.start()
        self.addCleanup(access.stop)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("APPDATA", None)
        home = mock.patch.object(Path, "home", return_value=self.tmpdir)
        home.start()
        self.addCleanup(home.stop)
        self.n.init()

    def test_init_uses_exe_dir_logs_when_writable(self):
        self._init_with_writable_exe_dir()
        self.assertEqual(self.n._log_dir, self.tmpdir / "logs")
        self.assertTrue((self.tmpdir / "logs").is_dir())

    def test_init_falls_back_to_appdata_when_not_writable(self):
        self._init_with_appdata()
        self.assertEqual(
            self.n._log_dir, self.tmpdir / "DongyuTool" / "logs"
        )
        self.assertTrue((self.tmpdir / "DongyuTool" / "logs").is_dir())

    def test_init_falls_back_to_home_when_appdata_missing(self):
        self._init_with_home_fallback()
        self.assertEqual(self.n._log_dir, self.tmpdir / "DongyuTool" / "logs")

    def test_init_sets_current_file_to_today(self):
        self._init_with_appdata()
        today = __import__("datetime").datetime.now().strftime("%Y-%m-%d")
        self.assertEqual(self.n._current_date, today)
        self.assertEqual(
            self.n.current_file,
            str(self.tmpdir / "DongyuTool" / "logs" / f"{today}.log"),
        )


class TestWriteAndRead(_LoggerTestBase):
    """写入 / 读取 / 按天滚动 / 异常安全。"""

    def _init_appdata(self):
        access = mock.patch("os.access", return_value=False)
        access.start()
        self.addCleanup(access.stop)
        env = mock.patch.dict(os.environ, {"APPDATA": str(self.tmpdir)})
        env.start()
        self.addCleanup(env.stop)
        self.n.init()

    def test_write_appends_timestamped_line(self):
        self._init_appdata()
        self.n.info("开始扫描")
        content = self.n.read_today()
        lines = content.splitlines()
        self.assertEqual(len(lines), 1)
        # [YYYY-MM-DD HH:MM:SS] [INFO] 开始扫描
        self.assertRegex(lines[0], r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] \[INFO\] 开始扫描$")

    def test_signal_receives_full_line_without_newline(self):
        self._init_appdata()
        self.n.error("坏消息")
        self.assertEqual(len(self.received), 1)
        self.assertRegex(
            self.received[0],
            r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] \[ERROR\] 坏消息$",
        )
        self.assertFalse(self.received[0].endswith("\n"))

    def test_levels_written_in_order(self):
        self._init_appdata()
        self.n.info("一")
        self.n.warn("二")
        self.n.error("三")
        content = self.n.read_today()
        self.assertIn("[INFO] 一", content)
        self.assertIn("[WARN] 二", content)
        self.assertIn("[ERROR] 三", content)
        self.assertLess(content.index("[INFO] 一"), content.index("[WARN] 二"))
        self.assertLess(content.index("[WARN] 二"), content.index("[ERROR] 三"))

    def test_repeated_writes_same_day_append_same_file(self):
        self._init_appdata()
        self.n.info("第一次")
        first_file = self.n._current_file
        self.n.info("第二次")
        self.assertIs(self.n._current_file, first_file)
        self.assertEqual(len(self.n.read_today().splitlines()), 2)

    def test_date_rollover_creates_new_file(self):
        self._init_appdata()
        self.n.info("今天的事")
        clock = mock.patch.object(
            logger, "datetime", _FixedClock("2099-01-01", "2099-01-01 09:00:00")
        )
        clock.start()
        self.addCleanup(clock.stop)
        self.n.info("明天的事")
        new_file = self.tmpdir / "DongyuTool" / "logs" / "2099-01-01.log"
        self.assertTrue(new_file.is_file())
        self.assertIn("明天的事", new_file.read_text(encoding="utf-8"))
        # read_today 只返回新一天的内容
        self.assertNotIn("今天的事", self.n.read_today())
        self.assertIn("2099-01-01 09:00:00", self.n.read_today())

    def test_read_today_empty_when_file_missing(self):
        self._init_appdata()
        self.assertEqual(self.n.read_today(), "")

    def test_read_today_empty_on_read_failure(self):
        self._init_appdata()
        self.n.info("有内容")
        real_open = builtins.open

        def fake_open(file, mode="r", *a, **k):
            if "r" in mode and "2099" not in str(file):
                raise OSError("打不开")
            return real_open(file, mode, *a, **k)

        with mock.patch("builtins.open", side_effect=fake_open):
            self.assertEqual(self.n.read_today(), "")

    def test_write_failure_does_not_raise_and_still_emits(self):
        self._init_appdata()
        real_open = builtins.open

        def fake_open(file, mode="r", *a, **k):
            if "a" in mode:
                raise OSError("磁盘满了")
            return real_open(file, mode, *a, **k)

        with mock.patch("builtins.open", side_effect=fake_open):
            with mock.patch("builtins.print") as mock_print:
                self.n.error("写不进去")  # 不应抛异常
        mock_print.assert_called_once()
        self.assertIn("日志写入失败", mock_print.call_args[0][0])
        # 信号仍然发出
        self.assertEqual(len(self.received), 1)
        self.assertIn("[ERROR] 写不进去", self.received[0])


class TestOpenFolder(_LoggerTestBase):
    """open_folder：只在目录真实存在时调资源管理器。"""

    def _init_appdata(self):
        access = mock.patch("os.access", return_value=False)
        access.start()
        self.addCleanup(access.stop)
        env = mock.patch.dict(os.environ, {"APPDATA": str(self.tmpdir)})
        env.start()
        self.addCleanup(env.stop)
        self.n.init()

    def test_open_folder_launches_explorer_when_dir_exists(self):
        self._init_appdata()
        with mock.patch.object(logger.subprocess, "Popen") as mock_popen:
            self.n.open_folder()
        mock_popen.assert_called_once_with(["explorer", str(self.n._log_dir)])

    def test_open_folder_noop_when_uninitialized(self):
        with mock.patch.object(logger.subprocess, "Popen") as mock_popen:
            self.n.open_folder()
        mock_popen.assert_not_called()

    def test_open_folder_noop_when_dir_missing(self):
        self._init_appdata()
        # 目录随后被删掉（模拟异常环境）
        (self.tmpdir / "DongyuTool" / "logs").rmdir()
        with mock.patch.object(logger.subprocess, "Popen") as mock_popen:
            self.n.open_folder()
        mock_popen.assert_not_called()


class TestModuleSingleton(unittest.TestCase):
    """模块级单例与信号类型。"""

    def test_singleton_is_logger_instance(self):
        self.assertIsInstance(logger.Logger, _Logger)

    def test_log_added_is_signal(self):
        self.assertIsInstance(_Logger.log_added, Signal)


if __name__ == "__main__":
    unittest.main()
