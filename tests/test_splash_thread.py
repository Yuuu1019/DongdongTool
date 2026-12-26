"""启动卡片线程的生命周期：连续开合 10 次，线程必须回到基线，不留僵尸窗口。

plus 用线程版卡片（SplashThread）：窗口和消息泵都在专用线程里，
关闭靠 PostThreadMessage(WM_QUIT)。这条用例锁住「开合不漏线程、不漏窗口」。
"""

import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.pre_qt_splash import show_early_splash_threaded   # noqa: E402


def _window_alive():
    try:
        import win32gui
    except ImportError:
        return False
    return bool(win32gui.FindWindow("DongdongEarlySplash", None))


@unittest.skipUnless(sys.platform == "win32", "仅在 Windows 上有 Win32 窗口")
class TestSplashThreadLifecycle(unittest.TestCase):
    def test_open_close_ten_times_returns_to_baseline(self):
        baseline = threading.active_count()
        baseline_window = _window_alive()

        for _ in range(10):
            splash = show_early_splash_threaded()
            if splash is None:
                self.skipTest("当前环境无法创建启动卡片（可能无桌面会话）")
            time.sleep(0.03)
            splash.close()

        deadline = time.time() + 5.0
        while time.time() < deadline:
            if threading.active_count() <= baseline and not _window_alive():
                break
            time.sleep(0.05)

        self.assertLessEqual(threading.active_count(), baseline,
                             f"线程没回收：{threading.active_count()} > {baseline}")
        if not baseline_window:
            self.assertFalse(_window_alive(), "卡片窗口没销毁")

    def test_progress_after_close_is_safe(self):
        """关闭后再调 set_progress 不能抛异常（卡片已销毁的竞态）。"""
        splash = show_early_splash_threaded()
        if splash is None:
            self.skipTest("当前环境无法创建启动卡片")
        splash.close()
        time.sleep(0.05)
        splash.set_progress(60)          # 不应抛
        splash.close()                   # 重复关闭也不应抛


if __name__ == "__main__":
    unittest.main()
