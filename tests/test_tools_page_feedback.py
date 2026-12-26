"""
实用工具页回归（第 39 轮）：卡片几何 + 真实操作记日志

背景（用户 2026-10-21 反馈）：
1. 「实用工具」小卡片底部留白太多——文字放下即可，要更紧凑；
2. 软件内很多真实操作不记入日志——日志就该是什么操作都记入。

本文件覆盖：
- ToolCard 几何锁：最小高度从 124 收缩到 96、上下边距 16→13、间距 8→6，
  文字块上下各一条弹性间隔（副标题换行撑高时整体居中，不再底部空一片）；
- 操作日志锁：定时关机安排/取消/清除记录、内存回收、监视器开关尝试、
  电源计划全部真实操作（切换/恢复/锁定/解锁/克隆/改名/预设，统一走
  _show_power_result）都写 Logger，成功 info、失败 error/warn。

全程 mock：Logger / QMessageBox / clear_expired_record /
pending_shutdown；不执行任何真实关机命令，不切换真实电源计划、不触碰真实监视器。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication

from core.tools import ScheduleResult, AbortResult

_app = QApplication.instance() or QApplication(sys.argv)


class _FakeMessageBox:
    """替代自绘 ConfirmDialog：不真弹窗，记录静态弹窗与确认框点按。"""

    Information = "information"
    Warning = "warning"
    Critical = "critical"
    AcceptRole = "accept"
    RejectRole = "reject"
    popups = []

    def __init__(self, parent=None, title="", text="", ok_text="",
                 cancel_text="", danger=False, informative="", kind=None,
                 default_ok=False):
        self._buttons = []
        if ok_text:
            self._buttons.append((ok_text, self.AcceptRole))
        if cancel_text:
            self._buttons.append((cancel_text, self.RejectRole))

    @classmethod
    def ask(cls, parent=None, title="", text="", ok_text="", cancel_text="",
            danger=False, informative="", kind=None, default_ok=False):
        # 默认替用户点「确认」：测的是操作链与日志，不是点选逻辑
        return True

    def setWindowTitle(self, text):
        pass

    def setIcon(self, icon):
        pass

    def setText(self, text):
        pass

    def setInformativeText(self, text):
        pass

    def addButton(self, label, role):
        button = (label, role)
        self._buttons.append(button)
        return button

    def setDefaultButton(self, button):
        pass

    def clickedButton(self):
        # 默认替用户点「确认」：测的是操作链与日志，不是点选逻辑
        for button in self._buttons:
            if button[1] == self.AcceptRole:
                return button
        return self._buttons[-1] if self._buttons else None

    def exec(self):
        pass

    @staticmethod
    def information(parent, title, text):
        _FakeMessageBox.popups.append(("information", title, text))

    @staticmethod
    def warning(parent, title, text):
        _FakeMessageBox.popups.append(("warning", title, text))

    @staticmethod
    def critical(parent, title, text):
        _FakeMessageBox.popups.append(("critical", title, text))


def _log_texts(logger_mock):
    """把 mock Logger 的所有调用参数摊平成字符串列表，便于子串断言。"""
    out = []
    for attr in ("info", "warn", "error"):
        for call in getattr(logger_mock, attr).call_args_list:
            out.append(" ".join(str(a) for a in call.args))
    return out


class TestToolCardGeometry(unittest.TestCase):
    """ToolCard 必须贴合内容：底部不再留大片空白（用户反馈 1）。"""

    def setUp(self):
        from ui.pages.tools_page import ToolCard
        self.card = ToolCard("定时关机", "到点自动关机 / 取消关机", lambda: None)

    def test_min_height_shrunk_from_124_to_96(self):
        # 旧值 124：文字 74px + 底部约 50px 空白；新值 96 刚好放下文字
        self.assertEqual(self.card.minimumHeight(), 96)
        # 第 202 轮：悬浮侧栏后放宽两列最小宽 220->190（760 宽窗口不横向溢出）
        self.assertEqual(self.card.minimumWidth(), 190)

    def test_margins_and_spacing_tightened(self):
        layout = self.card.layout()
        m = layout.contentsMargins()
        self.assertEqual((m.top(), m.bottom()), (14, 14))
        self.assertEqual(layout.spacing(), 11)

    def test_text_block_centered_by_two_stretches(self):
        # 流光结构：图标徽章 / 文字列（弹性间隔 + 标题 + 副标题 + 弹性间隔）/ 箭头
        layout = self.card.layout()
        self.assertEqual(layout.count(), 3)
        self.assertIsNotNone(layout.itemAt(0).widget(), "左侧图标徽章")
        self.assertIsNotNone(layout.itemAt(1).layout(), "中间文字列")
        self.assertIsNotNone(layout.itemAt(2).widget(), "右侧进入箭头")
        col = layout.itemAt(1).layout()
        self.assertIsNotNone(col.itemAt(0).spacerItem(),
                             "标题上方应有弹性间隔，保证文字块垂直居中")
        self.assertIsNotNone(col.itemAt(3).spacerItem(),
                             "副标题下方应有弹性间隔")
        title = col.itemAt(1).widget()
        subtitle = col.itemAt(2).widget()
        self.assertEqual(title.objectName(), "ToolCardTitle")
        self.assertEqual(subtitle.objectName(), "ToolCardSubtitle")
        self.assertTrue(subtitle.wordWrap())

    def test_vertical_size_policy_fixed(self):
        from PySide6.QtWidgets import QSizePolicy
        from ui import theme  # noqa: F401  （确认主题模块可导入）
        self.assertEqual(
            self.card.sizePolicy().verticalPolicy(), QSizePolicy.Fixed)


class TestToolsActionLogging(unittest.TestCase):
    """真实操作必须记入日志（用户反馈 3）：成功 info、失败 error/warn。"""

    def setUp(self):
        from ui.pages.tools_page import ToolsPage
        self.logger = mock.MagicMock()
        self.msgbox = mock.patch(
            "ui.pages.tools_page.ConfirmDialog", _FakeMessageBox).start()
        self.addCleanup(mock.patch.stopall)
        self.log_patch = mock.patch(
            "ui.pages.tools_page.Logger", self.logger).start()
        self.addCleanup(mock.patch.stopall)
        # 构造期只读本地记录：隔离掉真实配置读取
        self.pending = mock.patch(
            "ui.pages.tools_page.pending_shutdown",
            return_value=None).start()
        self.addCleanup(mock.patch.stopall)
        self.page = ToolsPage()
        self.addCleanup(self.page.shutdown)

    # ── 定时关机 ──
    def test_schedule_success_logged(self):
        self.page._on_schedule_done(
            ScheduleResult(True, "已安排关机计划：30 分钟后执行", minutes=30))
        logs = _log_texts(self.logger)
        self.assertTrue(any("定时关机" in t and "安排成功" in t for t in logs),
                        f"安排成功应记 info：{logs}")

    def test_schedule_failure_logged_as_error(self):
        self.page._on_schedule_done(ScheduleResult(False, "拒绝访问(5)"))
        logs = _log_texts(self.logger)
        self.assertTrue(any("定时关机" in t and "安排失败" in t
                            and "拒绝访问" in t for t in logs),
                        f"安排失败应记 error 且带原因：{logs}")

    def test_cancel_success_and_failure_logged(self):
        self.page._on_cancel_done(AbortResult(True, "已取消关机计划"))
        self.page._on_cancel_done(AbortResult(False, "系统没有待执行的关机"))
        logs = _log_texts(self.logger)
        self.assertTrue(any("取消成功" in t for t in logs), logs)
        self.assertTrue(any("取消失败" in t for t in logs), logs)

    def test_clear_record_logged_both_ways(self):
        with mock.patch("ui.pages.tools_page.clear_expired_record",
                        return_value=(True, "已清除过期记录")):
            self.page._on_clear_record()
        with mock.patch("ui.pages.tools_page.clear_expired_record",
                        return_value=(False, "配置文件写入失败")):
            self.page._on_clear_record()
        logs = _log_texts(self.logger)
        self.assertTrue(any("本地记录已清除" in t for t in logs), logs)
        self.assertTrue(any("清除本地记录失败" in t for t in logs), logs)

    # ── 内存回收 / 监视器开关 ──
    def test_memory_reclaim_logged(self):
        self.page._on_memory_done(True, "已回收 512 MB")
        self.page._on_memory_done(False, "回收失败：拒绝访问")
        logs = _log_texts(self.logger)
        self.assertTrue(any("内存回收" in t and "成功" in t for t in logs), logs)
        self.assertTrue(any("内存回收" in t and "失败" in t for t in logs), logs)

    def test_monitor_toggle_logged(self):
        # 一键全开 / 全关：真实操作都要留痕（成功 / 失败都记）
        self.page._on_monitor_done(True, "监视器已启用", True)
        self.page._on_monitor_done(False, "切换屏幕状态超时，请稍后重试。", False)
        logs = _log_texts(self.logger)
        self.assertTrue(
            any("监视器开关" in t and "监视器已启用" in t for t in logs), logs)
        self.assertTrue(
            any("监视器开关" in t and "超时" in t for t in logs), logs)

    def test_monitor_toggle_wires_enable_flag(self):
        # 一键全开应把 enable=True 传给后台 worker；执行中按钮禁用，完成后恢复
        with mock.patch("ui.pages.tools_page._MonitorWorker") as W:
            inst = mock.MagicMock()
            W.return_value = inst
            self.page._on_monitor_toggle(True)
            W.assert_called_once_with(True)
            inst.start.assert_called_once()
        self.assertFalse(self.page.btn_monitor_on.isEnabled())
        self.assertFalse(self.page.btn_monitor_off.isEnabled())
        self.page._on_monitor_done(True, "监视器已启用", True)
        self.assertTrue(self.page.btn_monitor_on.isEnabled())
        self.assertTrue(self.page.btn_monitor_off.isEnabled())

    # ── 电源计划（所有真实操作的统一出口） ──
    def test_power_result_logged_success_and_failure(self):
        self.page._show_power_result("切换电源计划", True, "已切换到高性能")
        self.page._show_power_result("锁定电源计划", False, "锁定写入失败")
        logs = _log_texts(self.logger)
        self.assertTrue(
            any("切换电源计划" in t and "成功" in t for t in logs), logs)
        self.assertTrue(
            any("锁定电源计划" in t and "失败" in t for t in logs), logs)

    def test_power_apply_flow_logs_through_shared_exit(self):
        # 走真实 _on_apply_power：确认走 FakeMessageBox（默认 accept），
        # 底层 power_plan / SnapshotStore mock，验证日志确实落出来
        with mock.patch("ui.pages.tools_page.power_plan") as pp, \
                mock.patch("ui.pages.tools_page.SnapshotStore"):
            pp.apply_power_plan.return_value = (True, "已切换")
            pp.list_power_schemes.return_value = []
            pp.get_active_power_scheme.return_value = (None, None)
            pp.is_power_plan_locked.return_value = False
            pp.list_presets.return_value = []
            pp.get_preset.return_value = None
            self.page._refresh_power_plans()
            self.page.power_combo.addItem("高性能", "guid-target")
            self.page.power_combo.setCurrentIndex(1)
            self.page._on_apply_power()
        logs = _log_texts(self.logger)
        self.assertTrue(
            any("切换电源计划" in t and "成功" in t for t in logs),
            f"电源切换真实操作应记日志：{logs}")


if __name__ == "__main__":
    unittest.main()
