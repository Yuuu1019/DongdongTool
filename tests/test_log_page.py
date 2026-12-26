"""
LogPage（日志查看页）回归测试。

背景：ui/pages/log_page.py 是用户查看「今天发生了什么」的唯一入口
（今日日志 / 自动刷新 / 复制全部 / 打开文件夹 / 清空今日），
此前零直接单测覆盖。第 37 轮补齐，并顺手修掉一个诚实性缺口：
清空今日失败（文件被占用 / 已被手动删除）时旧代码 `except: pass`
静默吞掉，用户点了「确定」却得不到任何反馈——等于假清空。

本组测试全程 mock：
- Logger 整个替换为 MagicMock（不写真实日志文件）；
- QMessageBox.question 不打真实弹窗；
- os.remove 不删真实文件；
- clipboard 不碰真实剪贴板。
offscreen 下实例化真实页面，验证的是用户可感知的行为。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QLabel, QMessageBox, QPushButton


def _button(page, text):
    for btn in page.findChildren(QPushButton):
        if btn.text() == text:
            return btn
    raise AssertionError(f"找不到按钮 {text!r}")


class _FakeScrollBar:
    """假的滚动条：value/maximum 可配置，setValue 记录调用。"""

    def __init__(self, value=0, maximum=0):
        self._value = value
        self._maximum = maximum
        self.set_value_calls = []

    def value(self):
        return self._value

    def maximum(self):
        return self._maximum

    def setValue(self, v):
        self.set_value_calls.append(v)


def _confirm(result):
    """mock 确认弹窗返回指定结果，不打真实消息框。

    确认框已换成自绘 ConfirmDialog（原生 QMessageBox 在深色主题下永远带一条
    白色标题栏），所以 mock 目标从 QMessageBox.question 改为 ConfirmDialog.ask。
    """
    yes = (result == QMessageBox.Yes)
    return mock.patch("ui.pages.log_page.ConfirmDialog.ask", return_value=yes)


class LogPageTestCase(unittest.TestCase):
    """公共基建：QApplication + 全 mock Logger 的页面工厂。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def _page(self, content="", current_file="/tmp/dongyu-test/2026-10-20.log"):
        """构造 LogPage，构造期的 _refresh 也在 mock 之下。"""
        patcher = mock.patch("ui.pages.log_page.Logger")
        self.addCleanup(patcher.stop)
        logger = patcher.start()
        logger.read_today.return_value = content
        logger.current_file = current_file
        from ui.pages.log_page import LogPage
        page = LogPage()
        self.addCleanup(page.deleteLater)
        return page, logger


class TestLogPageStructure(LogPageTestCase):
    """页面结构：用户第一眼看到的东西必须都在。"""

    def test_instantiates_offscreen(self):
        page, _ = self._page("")
        self.assertIsNotNone(page)

    def test_header_title_and_subtitle(self):
        page, _ = self._page("")
        labels = [lb.text() for lb in page.findChildren(QLabel)]
        self.assertIn("日志", labels)
        self.assertTrue(
            any("每天一个文件" in t for t in labels),
            f"副标题应说明「每天一个文件」，实际标签：{labels}",
        )

    def test_text_edit_is_readonly(self):
        page, _ = self._page("")
        self.assertTrue(page.text_edit.isReadOnly(),
                        "日志正文必须只读，防止误改")

    def test_auto_refresh_checked_by_default(self):
        page, _ = self._page("")
        self.assertTrue(page.cb_auto.isChecked(),
                        "「自动刷新」应默认勾选（用户期望日志自己更新）")

    def test_all_toolbar_buttons_present(self):
        page, _ = self._page("")
        texts = {b.text() for b in page.findChildren(QPushButton)}
        for expected in ("刷新", "打开文件夹", "复制全部", "清空今日"):
            self.assertIn(expected, texts, f"工具条缺少按钮 {expected!r}")

    def test_auto_refresh_timer_running(self):
        page, _ = self._page("")
        self.assertTrue(page._timer.isActive(), "自动刷新定时器必须启动")
        self.assertEqual(page._timer.interval(), 2000)


class TestRefreshBehavior(LogPageTestCase):
    """刷新逻辑：内容进正文、状态行计数、相同内容不重设、滚动锚定。"""

    def test_refresh_shows_today_content(self):
        page, logger = self._page("[INFO] hello\n[WARN] world\n")
        self.assertEqual(page.text_edit.toPlainText(),
                         "[INFO] hello\n[WARN] world\n")
        logger.read_today.assert_called()

    def test_status_line_counts_lines(self):
        page, _ = self._page("a\nb\nc")
        self.assertEqual(page.lbl_status.text(),
                         "共 3 行 · /tmp/dongyu-test/2026-10-20.log")

    def test_status_line_counts_trailing_newline_as_line(self):
        # 行为锁：尾换行在 count("\n")+1 语义下计为一行
        page, _ = self._page("a\nb\n")
        self.assertEqual(page.lbl_status.text(),
                         "共 3 行 · /tmp/dongyu-test/2026-10-20.log")

    def test_status_line_empty_content_zero_lines(self):
        page, _ = self._page("")
        self.assertEqual(page.lbl_status.text(),
                         "共 0 行 · /tmp/dongyu-test/2026-10-20.log")

    def test_status_line_current_file_may_be_empty(self):
        # 日志未初始化时 current_file 为 ""，状态行不许炸
        page, _ = self._page("", current_file="")
        self.assertEqual(page.lbl_status.text(), "共 0 行 · ")

    def test_same_content_skips_set_plain_text(self):
        """内容没变时不重设正文：保住用户的文本选中与滚动位置。"""
        page, _ = self._page("same\n")
        with mock.patch.object(page.text_edit, "setPlainText",
                               wraps=page.text_edit.setPlainText) as spy:
            page._refresh()   # 内容与 _last_content 相同
        spy.assert_not_called()

    def test_changed_content_updates_plain_text(self):
        page, logger = self._page("first\n")
        logger.read_today.return_value = "second\n"
        with mock.patch.object(page.text_edit, "setPlainText",
                               wraps=page.text_edit.setPlainText) as spy:
            page._refresh()
        spy.assert_called_once_with("second\n")

    def test_refresh_scrolls_to_bottom_when_at_bottom(self):
        page, logger = self._page("line\n")
        logger.read_today.return_value = "line\nmore\n"   # 内容变化，走完整刷新路径
        sb = _FakeScrollBar(value=100, maximum=100)
        with mock.patch.object(page.text_edit, "verticalScrollBar",
                               return_value=sb):
            page._refresh()
        self.assertEqual(sb.set_value_calls, [100],
                         "用户停在底部时，新日志必须自动滚到底")

    def test_refresh_keeps_position_when_not_at_bottom(self):
        page, logger = self._page("line\n")
        logger.read_today.return_value = "line\nmore\n"
        sb = _FakeScrollBar(value=0, maximum=100)
        with mock.patch.object(page.text_edit, "verticalScrollBar",
                               return_value=sb):
            page._refresh()
        self.assertEqual(sb.set_value_calls, [],
                         "用户正在往上翻看旧日志时不得被强行拉回底部")

    def test_read_today_called_on_each_refresh(self):
        page, logger = self._page("x\n")
        before = logger.read_today.call_count
        page._refresh()
        self.assertEqual(logger.read_today.call_count, before + 1)


class TestToolbarButtons(LogPageTestCase):
    """工具条按钮：刷新 / 打开文件夹 / 复制全部。"""

    def test_refresh_button_triggers_read(self):
        page, logger = self._page("x\n")
        before = logger.read_today.call_count
        _button(page, "刷新").click()
        self.assertEqual(logger.read_today.call_count, before + 1)

    def test_open_folder_button_calls_logger(self):
        page, logger = self._page("")
        _button(page, "打开文件夹").click()
        logger.open_folder.assert_called_once_with()

    def test_copy_all_copies_visible_text(self):
        page, _ = self._page("copy me\n")
        fake_clip = mock.Mock()
        with mock.patch("ui.pages.log_page.QApplication.clipboard",
                        return_value=fake_clip):
            page._copy_all()
        fake_clip.setText.assert_called_once_with("copy me\n")
        self.assertEqual(page.lbl_status.text(), "✓ 已复制到剪贴板")

    def test_copy_all_uses_latest_content_after_refresh(self):
        page, logger = self._page("old\n")
        logger.read_today.return_value = "new content\n"
        page._refresh()
        fake_clip = mock.Mock()
        with mock.patch("ui.pages.log_page.QApplication.clipboard",
                        return_value=fake_clip):
            page._copy_all()
        fake_clip.setText.assert_called_once_with("new content\n")


class TestAutoRefresh(LogPageTestCase):
    """自动刷新开关与 2 秒定时器。"""

    def test_auto_refresh_off_does_not_read(self):
        page, logger = self._page("x\n")
        page.cb_auto.setChecked(False)
        before = logger.read_today.call_count
        page._auto_refresh()
        self.assertEqual(logger.read_today.call_count, before,
                         "取消勾选「自动刷新」后定时到来不得再读文件")

    def test_auto_refresh_on_reads(self):
        page, logger = self._page("x\n")
        page.cb_auto.setChecked(True)
        before = logger.read_today.call_count
        page._auto_refresh()
        self.assertEqual(logger.read_today.call_count, before + 1)


class TestClearToday(LogPageTestCase):
    """清空今日：确认才删、取消不动、失败必须如实告知（第 37 轮修复点）。"""

    def test_confirmed_removes_today_file(self):
        page, logger = self._page(
            "secret\n", current_file="/tmp/dongyu-test/2026-10-20.log")
        with _confirm(QMessageBox.Yes), \
                mock.patch("ui.pages.log_page.os.remove") as rm:
            page._clear_today()
        rm.assert_called_once_with("/tmp/dongyu-test/2026-10-20.log")

    def test_confirmed_logs_clearance_marker(self):
        page, logger = self._page("x\n")
        with _confirm(QMessageBox.Yes), \
                mock.patch("ui.pages.log_page.os.remove"):
            page._clear_today()
        logger.info.assert_any_call("（日志已被用户清空）")

    def test_confirmed_refreshes_after_clear(self):
        page, logger = self._page("x\n")
        with _confirm(QMessageBox.Yes), \
                mock.patch("ui.pages.log_page.os.remove"):
            before = logger.read_today.call_count
            page._clear_today()
        self.assertEqual(logger.read_today.call_count, before + 1,
                         "清空后必须重新读取（旧内容从界面消失）")

    def test_cancelled_keeps_file(self):
        page, logger = self._page("x\n")
        with _confirm(QMessageBox.No), \
                mock.patch("ui.pages.log_page.os.remove") as rm:
            page._clear_today()
        rm.assert_not_called()
        logger.info.assert_not_called()

    def test_removal_failure_is_reported_not_swallowed(self):
        """修复点：删除失败必须让用户看到，绝不静默假清空。"""
        page, logger = self._page(
            "x\n", current_file="/tmp/dongyu-test/2026-10-20.log")
        with _confirm(QMessageBox.Yes), \
                mock.patch("ui.pages.log_page.os.remove",
                           side_effect=PermissionError("WinError 32")):
            page._clear_today()
        self.assertIn("清空失败", page.lbl_status.text())
        logger.error.assert_called()          # 细节进内部日志
        logger.info.assert_not_called()       # 不写「已清空」假记录

    def test_missing_file_is_reported_honestly(self):
        """文件已被手动删除：如实说，不报占用、不假装成功。"""
        page, logger = self._page(
            "x\n", current_file="/tmp/dongyu-test/2026-10-20.log")
        with _confirm(QMessageBox.Yes), \
                mock.patch("ui.pages.log_page.os.remove",
                           side_effect=FileNotFoundError()):
            page._clear_today()
        self.assertIn("不存在", page.lbl_status.text())
        logger.info.assert_not_called()

    def test_uninitialized_logger_says_nothing_to_clear(self):
        """日志未初始化（current_file 为空）不调 os.remove，如实提示。"""
        page, logger = self._page("", current_file="")
        with _confirm(QMessageBox.Yes), \
                mock.patch("ui.pages.log_page.os.remove") as rm:
            page._clear_today()
        rm.assert_not_called()
        self.assertIn("无需清空", page.lbl_status.text())


class TestEnterPageScrollsToBottom(LogPageTestCase):
    """进入日志页停在最底部（看最新日志），切走再回来同样重新到底。"""

    def _shown_stack(self, content):
        from PySide6.QtWidgets import QStackedWidget, QWidget
        from PySide6.QtCore import QCoreApplication
        stack = QStackedWidget()
        blank = QWidget()
        stack.addWidget(blank)
        page, logger = self._page(content)
        stack.addWidget(page)
        # 栈必须持有引用：栈一被回收，作为子控件的页面会被 C++ 端销毁
        self.addCleanup(stack.deleteLater)
        stack.resize(800, 500)
        stack.show()
        stack.setCurrentWidget(blank)
        QCoreApplication.processEvents()
        return stack, blank, page

    def _pump(self):
        from PySide6.QtCore import QCoreApplication
        QCoreApplication.processEvents()
        QCoreApplication.processEvents()

    def test_first_enter_scrolls_to_latest(self):
        stack, blank, page = self._shown_stack(
            "\n".join("line %d" % i for i in range(500)))
        stack.setCurrentWidget(page)
        self._pump()
        sb = page.text_edit.verticalScrollBar()
        self.assertGreater(sb.maximum(), 0, "内容应足够长以产生滚动条")
        self.assertEqual(sb.value(), sb.maximum(),
                         "进入日志页必须定位到最底部的最新日志")

    def test_reenter_after_scrolling_up_returns_to_bottom(self):
        stack, blank, page = self._shown_stack(
            "\n".join("line %d" % i for i in range(500)))
        stack.setCurrentWidget(page)
        self._pump()
        sb = page.text_edit.verticalScrollBar()
        sb.setValue(0)
        stack.setCurrentWidget(blank)
        self._pump()
        stack.setCurrentWidget(page)
        self._pump()
        self.assertEqual(sb.value(), sb.maximum(),
                         "离开后再次进入也应回到最新日志")

    def test_enter_refreshes_before_scrolling(self):
        stack, blank, page = self._shown_stack("old\n")
        page_calls = []

        def fake_read():
            page_calls.append(1)
            return "old\nnew\n"
        with mock.patch("ui.pages.log_page.Logger.read_today", side_effect=fake_read):
            stack.setCurrentWidget(page)
            self._pump()
        self.assertTrue(page_calls, "进入页面应先刷新一次，再定位到底部")
        sb = page.text_edit.verticalScrollBar()
        self.assertEqual(sb.value(), sb.maximum())


if __name__ == "__main__":
    unittest.main()
