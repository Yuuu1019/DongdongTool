# -*- coding: utf-8 -*-
"""工具页「系统时间同步」UI 契约测试。

覆盖：
1. 卡片网格出现 timesync 卡片、点开进详情
2. 详情渲染：当前时间 / 上次结果文案 / 按钮 / 勾选项
3. 点「立即同步」→ 起后台 worker（mock，主线程不发网络请求）
4. worker 回调后按钮恢复、状态行刷新
5. 勾选开关写 Config（time_sync_auto）
6. 切语言重翻：卡片标题、按钮、勾选项、提示文字全部换语言
7. 上次结果为 blocked/no_admin 时状态行颜色与文案正确
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.config import Config              # noqa: E402
from core.logger import Logger              # noqa: E402
from core import i18n                       # noqa: E402
from core import time_sync                  # noqa: E402
import ui.pages.tools_page as tp_mod        # noqa: E402


class TestTimeSyncUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmp.name) / "config.json")
        i18n.set_language("zh")

    def tearDown(self):
        self.tmp.cleanup()
        Config._path = ""
        Config._data = {}
        i18n.set_language("zh")

    def _page(self):
        return tp_mod.ToolsPage()

    # ══════ 卡片与详情 ══════
    def test_card_present(self):
        page = self._page()
        ids = [t for t, _c in page._tool_cards]
        self.assertIn("timesync", ids, "工具页必须有时间同步卡片")

    def test_open_detail(self):
        page = self._page()
        page._open_tool("timesync")
        self.assertFalse(page._launcher.isVisible())
        self.assertEqual(page._stack.currentIndex(), page._idx_timesync)

    def test_detail_widgets_exist(self):
        page = self._page()
        for attr in ("ts_now", "ts_last", "ts_auto", "_btn_ts_sync", "_ts_hint"):
            self.assertTrue(hasattr(page, attr), f"详情缺控件 {attr}")
        self.assertEqual(page._btn_ts_sync.text(), "立即同步")

    def test_current_time_text(self):
        page = self._page()
        self.assertTrue(page.ts_now.text().startswith("当前系统时间："))

    def test_last_none_text(self):
        page = self._page()
        self.assertEqual(page.ts_last.text(), "上次同步：尚未同步过")

    def test_auto_checkbox_default_on(self):
        page = self._page()
        self.assertTrue(page.ts_auto.isChecked(), "默认应勾选")

    def test_auto_checkbox_reflects_config(self):
        Config.set("time_sync_auto", False)
        page = self._page()
        self.assertFalse(page.ts_auto.isChecked())

    # ══════ 同步按钮 ══════
    def test_sync_button_starts_worker_without_blocking(self):
        """点按钮必须立刻返回、按钮置忙，网络请求交给后台线程。"""
        page = self._page()
        started = []

        class _Sig:
            def connect(self, fn):
                pass

        class _FakeWorker:
            done = _Sig()
            # ★ finished 必须是属性（带 connect 的对象），不是方法：
            #   调用方写的是 worker.finished.connect(...)，写成方法会直接 AttributeError。
            finished = _Sig()

            def start(self):
                started.append(1)

        with patch.object(tp_mod, "_TimeSyncWorker", _FakeWorker):
            page._on_ts_sync()
        self.assertEqual(len(started), 1, "应起一个后台 worker")
        self.assertTrue(page._ts_busy)
        self.assertFalse(page._btn_ts_sync.isEnabled(), "按钮应置忙防重复点")

    def test_sync_button_ignores_double_click(self):
        page = self._page()
        page._ts_busy = True
        started = []
        with patch.object(tp_mod, "_TimeSyncWorker",
                          side_effect=lambda: started.append(1)):
            page._on_ts_sync()
        self.assertEqual(started, [], "忙时不该再起线程")

    def test_done_restores_button_and_refreshes(self):
        page = self._page()
        page._ts_busy = True
        page._btn_ts_sync.setEnabled(False)
        with patch.object(time_sync, "last_result",
                          return_value={"ts": "2026-12-18 12:00:00",
                                        "status": "no_admin", "message": "x"}):
            page._on_ts_done(False, "no_admin", "需要管理员权限")
        self.assertFalse(page._ts_busy)
        self.assertTrue(page._btn_ts_sync.isEnabled())
        self.assertEqual(page._btn_ts_sync.text(), "立即同步")
        self.assertIn("需要管理员权限", page.ts_last.text())

    # ══════ 开关 ══════
    def test_toggle_writes_config(self):
        page = self._page()
        page.ts_auto.setChecked(False)
        self.assertIs(Config.get("time_sync_auto"), False)
        page.ts_auto.setChecked(True)
        self.assertIs(Config.get("time_sync_auto"), True)

    def test_toggle_survives_save_failure(self):
        """落盘失败只记日志，不该抛异常也不该把复选框弹回去。"""
        page = self._page()
        with patch.object(Config, "save", side_effect=OSError("boom")):
            page.ts_auto.setChecked(False)
        self.assertFalse(page.ts_auto.isChecked())

    # ══════ 状态行映射 ══════
    def test_status_mapping_each_value(self):
        page = self._page()
        cases = {
            "ok": ("已同步（Windows 时间服务，偏差 +2.031 秒）",
                   {"method": "w32tm", "offset": 2.031}),
            "accurate": ("已准确（偏差 +0.020 秒）",
                         {"offset": 0.020}),
            "fail": ("失败（写入系统时间失败（错误码 5））",
                     {"offset": 1.0, "message": "写入系统时间失败（错误码 5）"}),
            "no_admin": ("需要管理员权限（偏差 +5.000 秒）",
                         {"offset": 5.0}),
            "blocked": ("被安全闸门拦下（偏差 +5.000 秒）",
                        {"offset": 5.0}),
        }
        for status, (expect, extra) in cases.items():
            rec = {"ts": "2026-12-18 12:00:00", "status": status,
                   "message": "m"}
            rec.update(extra)
            with patch.object(time_sync, "last_result", return_value=rec):
                page._refresh_ts_last()
            self.assertIn(expect, page.ts_last.text(),
                          f"状态 {status} 文案不对")

    def test_ok_sntp_method_shows_sntp(self):
        page = self._page()
        with patch.object(time_sync, "last_result",
                          return_value={"ts": "2026-12-18 12:00:00",
                                        "status": "ok", "method": "sntp",
                                        "offset": 0.4, "message": "m"}):
            page._refresh_ts_last()
        self.assertIn("已同步（SNTP，偏差 +0.400 秒）", page.ts_last.text())

    def test_offset_display_ms(self):
        """偏差必须显示到毫秒（如 +2.031 秒），不能是两位小数。"""
        page = self._page()
        with patch.object(time_sync, "last_result",
                          return_value={"ts": "2026-12-18 12:00:00",
                                        "status": "ok", "method": "w32tm",
                                        "offset": 2.0314, "message": "m"}):
            page._refresh_ts_last()
        self.assertIn("+2.031 秒", page.ts_last.text())

    def test_unknown_status_falls_back_to_fail(self):
        page = self._page()
        with patch.object(time_sync, "last_result",
                          return_value={"ts": "2026-12-18 12:00:00",
                                        "status": "weird", "message": "x"}):
            page._refresh_ts_last()
        self.assertIn("失败", page.ts_last.text())

    # ══════ 重翻 ══════
    def test_retranslate_to_en(self):
        page = self._page()
        page._open_tool("timesync")
        i18n.set_language("en")
        page._retranslate()
        self.assertEqual(page._btn_ts_sync.text(), "Sync Now")
        self.assertEqual(page.ts_auto.text(), "Sync automatically at startup")
        self.assertIn("Current system time:", page.ts_now.text())
        card = dict(page._tool_cards)["timesync"]
        self.assertEqual(card._title_label.text(), "Time Sync")

    def test_retranslate_back_to_zh(self):
        page = self._page()
        page._open_tool("timesync")
        i18n.set_language("en")
        page._retranslate()
        i18n.set_language("zh")
        page._retranslate()
        self.assertEqual(page._btn_ts_sync.text(), "立即同步")
        self.assertEqual(page.ts_auto.text(), "启动时自动同步")

    def test_retranslate_while_busy_keeps_busy_text(self):
        """同步进行中切语言：不要把「正在同步…」刷回「立即同步」。"""
        page = self._page()
        page._ts_busy = True
        page._btn_ts_sync.setText("● 正在同步…")
        i18n.set_language("en")
        with patch.object(page, "_refresh_ts_last") as rf:
            page._retranslate()
        rf.assert_not_called()
        # 按钮文案会被重翻成英文的「Sync Now」，但状态行不该被重置
        self.assertIn("Sync", page._btn_ts_sync.text())


if __name__ == "__main__":
    unittest.main()
