"""启动卡片：失败必须留痕 + 最短显示时长。

两件事分别锁：
1. `show_early_splash` 抛错时，日志里必须有异常类型与 GetLastError；
2. 关闭由「最短显示时长」控制，不许窗口一好就 direct close。
"""

import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main as main_mod                      # noqa: E402
from core import pre_qt_splash               # noqa: E402


class TestSplashFailureLogging(unittest.TestCase):
    def test_failure_logs_type_and_last_error(self):
        class _Boom:
            def show(self):
                raise OSError("CreateWindowExW 失败")

        with mock.patch.object(pre_qt_splash, "EarlySplash", _Boom), \
                mock.patch.object(pre_qt_splash, "_ensure_dpi_aware"), \
                mock.patch("core.logger.Logger.error") as err:
            got = pre_qt_splash.show_early_splash()

        self.assertIsNone(got, "失败必须返回 None，不能阻断启动")
        text = " ".join(str(c.args[0]) for c in err.call_args_list if c.args)
        self.assertIn("OSError", text, "日志要写异常类型")
        self.assertIn("GetLastError", text, "日志要写 GetLastError")
        self.assertIn("启动卡片创建失败", text)


class TestSplashMinDisplay(unittest.TestCase):
    def setUp(self):
        self._old = main_mod._EARLY_SPLASH
        self._old_at = main_mod._SPLASH_SHOWN_AT
        self.addCleanup(self._restore)

    def _restore(self):
        main_mod._EARLY_SPLASH = self._old
        main_mod._SPLASH_SHOWN_AT = self._old_at

    def test_env_overrides(self):
        with mock.patch.dict("os.environ", {"DONGYU_SPLASH_MIN_MS": "2000"}):
            self.assertEqual(main_mod._splash_min_ms(), 2000)

    def test_env_invalid_falls_back(self):
        with mock.patch.dict("os.environ", {"DONGYU_SPLASH_MIN_MS": "abc"}):
            self.assertEqual(main_mod._splash_min_ms(), main_mod.SPLASH_MIN_MS)
        self.assertEqual(main_mod.SPLASH_MIN_MS, 900)

    def test_close_is_scheduled_with_remaining_time(self):
        fake = mock.MagicMock()
        main_mod._EARLY_SPLASH = fake
        main_mod._SPLASH_SHOWN_AT = time.perf_counter() - 0.2      # 已显示 200ms
        with mock.patch.object(main_mod, "QTimer") as qtimer, \
                mock.patch.dict("os.environ", {"DONGYU_SPLASH_MIN_MS": "900"}):
            main_mod._schedule_splash_close()

        qtimer.singleShot.assert_called_once()
        delay = qtimer.singleShot.call_args[0][0]
        self.assertTrue(650 <= delay <= 720, f"应剩约 700ms，实际 {delay}")
        fake.close.assert_not_called()          # 不许立刻关

    def test_already_visible_long_enough_closes_now(self):
        fake = mock.MagicMock()
        main_mod._EARLY_SPLASH = fake
        main_mod._SPLASH_SHOWN_AT = time.perf_counter() - 2.0
        with mock.patch.object(main_mod, "QTimer") as qtimer:
            main_mod._schedule_splash_close()
        qtimer.singleShot.assert_not_called()
        fake.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
