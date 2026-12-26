"""
一键优化页回归（第 39 轮）：应用 / 恢复结果必须逐项记入日志

背景（用户 2026-10-21 反馈）：软件内很多真实操作不记入日志。
一键优化的「应用所选优化 / 恢复」是用户最核心的真实操作，旧代码只在
弹窗里给摘要，日志文件里什么都看不到——出了问题无法回溯「到底改了
哪几项、哪项失败、失败原因是什么」。

本文件覆盖 ui/pages/optimize_page.py::_on_work_finished：
- 应用模式：逐项成功 info / 失败 error / 未执行（跳过·不支持）info，
  结尾一行汇总计数；
- 恢复模式：同样口径，文案用「恢复」；
- 空结果不变（不写假汇总）。

全程 mock：Logger / QMessageBox / _start_worker（阻止结束后的自动重扫）；
使用真实 ItemResult 数据结构，不触碰任何系统设置。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication

from core.optimize import (
    ItemResult, OptimizeWorker,
    RESULT_OK, RESULT_FAIL, RESULT_SKIP, RESULT_UNSUPPORTED,
)

_app = QApplication.instance() or QApplication(sys.argv)


class _FakeMessageBox:
    Information = "information"
    Warning = "warning"
    Critical = "critical"
    popups = []

    def __init__(self, parent=None):
        pass

    def setWindowTitle(self, text):
        pass

    def setIcon(self, icon):
        pass

    def setText(self, text):
        pass

    def setInformativeText(self, text):
        pass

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
    out = []
    for attr in ("info", "warn", "error"):
        for call in getattr(logger_mock, attr).call_args_list:
            out.append(" ".join(str(a) for a in call.args))
    return out


class TestOptimizeWorkLogging(unittest.TestCase):
    def setUp(self):
        from ui.pages import optimize_page as mod
        self.mod = mod
        self.logger = mock.MagicMock()
        self.msgbox = mock.patch(
            "ui.pages.optimize_page.QMessageBox", _FakeMessageBox).start()
        # 第 60 轮：确认框换成自绘 ConfirmDialog，这里补一道拦截，
        # 否则 _confirm 会真的 exec() 把测试挂住
        mock.patch(
            "ui.pages.optimize_page.ConfirmDialog.ask",
            return_value=True).start()
        self.addCleanup(mock.patch.stopall)
        self.log_patch = mock.patch(
            "ui.pages.optimize_page.Logger", self.logger).start()
        self.addCleanup(mock.patch.stopall)
        self.page = mod.OptimizePage()
        self.addCleanup(self.page.deleteLater)
        # 结束后的自动重扫会起真线程：拦住，只验证日志行为
        self.page._start_worker = mock.MagicMock()

    def _results(self):
        return [
            ItemResult("game_mode", "游戏模式", RESULT_OK, "已开启游戏模式"),
            ItemResult("xbox_game_bar", "Xbox Game Bar", RESULT_FAIL,
                       "写入失败：拒绝访问"),
            ItemResult("mouse_accel", "鼠标加速度", RESULT_SKIP,
                       "已是目标状态，无需修改"),
            ItemResult("game_dvr", "游戏 DVR", RESULT_UNSUPPORTED,
                       "该项暂不支持自动优化"),
        ]

    def test_apply_logs_every_item_and_summary(self):
        self.page._on_work_finished(OptimizeWorker.MODE_APPLY, self._results())
        logs = _log_texts(self.logger)
        self.assertTrue(
            any("一键优化·优化成功：游戏模式" in t and "已开启游戏模式" in t
                for t in logs), logs)
        self.assertTrue(
            any("一键优化·优化失败：Xbox Game Bar" in t and "拒绝访问" in t
                for t in logs), logs)
        self.assertTrue(
            any("一键优化·优化未执行：鼠标加速度（跳过）" in t for t in logs),
            logs)
        self.assertTrue(
            any("一键优化·优化未执行：游戏 DVR（不支持）" in t for t in logs),
            logs)
        self.assertTrue(
            any("一键优化：优化完成，成功 1 项 / 失败 1 项 / 其他 2 项" in t
                for t in logs), logs)

    def test_restore_uses_restore_wording(self):
        results = [
            ItemResult("game_mode", "游戏模式", RESULT_OK, "已恢复原值"),
            ItemResult("xbox_game_bar", "Xbox Game Bar", RESULT_FAIL,
                       "原值已被其他档案占用"),
        ]
        self.page._on_work_finished(OptimizeWorker.MODE_RESTORE, results)
        logs = _log_texts(self.logger)
        self.assertTrue(
            any("一键优化·恢复成功：游戏模式" in t for t in logs), logs)
        self.assertTrue(
            any("一键优化·恢复失败：Xbox Game Bar" in t for t in logs), logs)
        self.assertTrue(
            any("一键优化：恢复完成，成功 1 项 / 失败 1 项 / 其他 0 项" in t
                for t in logs), logs)

    def test_failure_uses_error_level(self):
        results = [ItemResult("a", "项目A", RESULT_FAIL, "炸了")]
        self.page._on_work_finished(OptimizeWorker.MODE_APPLY, results)
        self.assertTrue(self.logger.error.called,
                        "失败项必须走 Logger.error，不能只弹窗")

    def test_empty_results_write_no_fake_summary(self):
        self.page._on_work_finished(OptimizeWorker.MODE_APPLY, [])
        self.assertFalse(
            self.logger.info.called or self.logger.error.called,
            "空结果不得写任何「完成」汇总")


if __name__ == "__main__":
    unittest.main()
