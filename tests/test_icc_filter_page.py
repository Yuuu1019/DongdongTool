"""
ICC 滤镜页回归（本轮）：原生 WM_DROPFILES 拖入 + 真实操作记日志

背景（用户 2026-10-21 ~ 10-30 连续多轮反馈）：
1. ICC 不支持把文件直接拖进窗口添加。旧实现依赖 Qt 的 setAcceptDrops
   拖放链路，在无边框窗体 + QStackedWidget + QScrollArea + 自定义控件的
   组合下，拖放事件被多层 viewport 吞掉，连续多轮修都无效。
   现改为：文件拖入由 MainWindow 拦截原生 WM_DROPFILES 处理（Explorer
   自身用的机制），取出路径后按扩展名过滤 .icc/.icm，再路由到本页
   `_on_icc_files_dropped`。本页及列表都不再注册 Qt 拖放。
2. ICC 的添加 / 应用 / 取消 / 删除以前不记日志（只有保存配置记）。

本文件覆盖：
- 纯函数 filter_icc_paths 的扩展名过滤语义（大小写不敏感、只留 .icc/.icm）；
- 原生拖放落地的处理器 _on_icc_files_dropped：加入文件库 + 应用第一个、
  空列表无操作、部分失败列名反馈；
- 文件库列表保持为普通 QListWidget（不再挂载任何 Qt 拖放处理器）；
- 按钮添加与拖拽共用 _add_icc_files，逐条 info/warn 日志；
- 应用 / 取消 / 删除的 info/error 日志。

全程 mock：icc_library / Config / Logger / QMessageBox；
不读真实色彩配置文件、不真实应用任何 ICC、不写 HKLM。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication, QListWidget

_app = QApplication.instance() or QApplication(sys.argv)


class _FakeConfig:
    data = {}

    @classmethod
    def get(cls, key, default=""):
        return cls.data.get(key, default)

    @classmethod
    def set(cls, key, value):
        cls.data[key] = value

    @classmethod
    def save(cls):
        pass


class _FakeNotify:
    """替代原 QMessageBox mock：捕获 ui.notify 的 toast 反馈（结果提示不再弹
    模态框，而是 notify_info/notify_warn 走 toast 渐隐）。"""
    popups = []

    @staticmethod
    def info(title, message, duration=None):
        _FakeNotify.popups.append(("information", title, message))

    @staticmethod
    def warn(title, message, duration=None):
        _FakeNotify.popups.append(("warning", title, message))


def _log_texts(logger_mock):
    out = []
    for attr in ("info", "warn", "error"):
        for call in getattr(logger_mock, attr).call_args_list:
            out.append(" ".join(str(a) for a in call.args))
    return out


class _PageTestBase(unittest.TestCase):
    def setUp(self):
        from ui.pages import icc_filter_page as mod
        self.mod = mod
        self.logger = mock.MagicMock()
        self.lib = mock.MagicMock()
        self.lib.list_icc.return_value = []
        self.lib.get_active_icc.return_value = None
        self.lib.add_icc.return_value = (True, "已加入文件库", None)
        # _on_apply / cancel / delete / open_dir 都会解包 (ok, msg[, extra])，
        # 不配置会拿 MagicMock 解包报错
        self.lib.apply_icc.return_value = (True, "已应用 ICC")
        self.lib.cancel_icc.return_value = (True, "已取消 ICC")
        self.lib.remove_icc.return_value = (True, "已删除", None)
        self.lib.open_icc_dir.return_value = (True, "已打开目录")
        _FakeConfig.data.clear()      # 类级字典，必须每例清空，否则记录串例
        patches = [
            mock.patch.object(mod, "Logger", self.logger),
            mock.patch.object(mod, "icc_library", self.lib),
            mock.patch.object(mod, "Config", _FakeConfig),
            mock.patch.object(mod, "notify_info", _FakeNotify.info),
            mock.patch.object(mod, "notify_warn", _FakeNotify.warn),
        ]
        for p in patches:
            p.start()
        self.addCleanup(mock.patch.stopall)
        _FakeNotify.popups = []
        self.page = mod.IccFilterPage()
        self.addCleanup(self.page.deleteLater)

    def _popup_texts(self):
        return [f"{title}：{text}" for _kind, title, text
                in _FakeNotify.popups]


class TestFilterIccPaths(unittest.TestCase):
    """纯函数 filter_icc_paths：按扩展名过滤 .icc/.icm，大小写不敏感。"""

    def setUp(self):
        from ui.pages import icc_filter_page as mod
        self.mod = mod

    def test_keeps_only_icc_extensions(self):
        got = self.mod.filter_icc_paths([
            "C:/color/a.icc", "C:/color/b.icm",
            "C:/notes.txt", "C:/run.exe", "C:/img.png",
        ])
        self.assertEqual(got, ["C:/color/a.icc", "C:/color/b.icm"])

    def test_case_insensitive(self):
        got = self.mod.filter_icc_paths(["A.ICC", "B.ICM", "c.IcC"])
        self.assertEqual(got, ["A.ICC", "B.ICM", "c.IcC"])

    def test_empty_and_none(self):
        self.assertEqual(self.mod.filter_icc_paths([]), [])
        self.assertEqual(self.mod.filter_icc_paths(None), [])

    def test_only_keeps_after_dot(self):
        # 扩展名必须在最后一个点之后才算数
        self.assertEqual(self.mod.filter_icc_paths(["x.icc.txt"]), [])
        self.assertEqual(self.mod.filter_icc_paths(["x.txt.icc"]),
                         ["x.txt.icc"])


class TestIccNativeDropHandler(_PageTestBase):
    """原生 WM_DROPFILES 落地后调用的处理器（main_window._on_native_drop
    已按扩展名过滤，这里收到的是纯 .icc/.icm 路径列表）。"""

    def test_adds_all_and_applies_first(self):
        self.page._on_icc_files_dropped(["C:/color/a.icc", "C:/color/b.icm"])
        self.assertEqual(
            [c.args[0] for c in self.lib.add_icc.call_args_list],
            ["C:/color/a.icc", "C:/color/b.icm"])
        # 拖入即应用第一个文件
        self.lib.apply_icc.assert_called_once_with("C:/color/a.icc")
        logs = _log_texts(self.logger)
        self.assertTrue(
            any("a.icc" in t and "已加入" in t and "拖拽添加" in t
                for t in logs), f"拖入成功应逐条记 info：{logs}")
        # 应用反馈弹窗出现（silent=True 的「已加入 N 个」汇总不弹，避免重复）
        self.assertTrue(
            any("已应用 ICC" in t for t in self._popup_texts()),
            self._popup_texts())

    def test_empty_is_noop(self):
        self.page._on_icc_files_dropped([])
        self.lib.add_icc.assert_not_called()
        self.lib.apply_icc.assert_not_called()

    def test_partial_failure_lists_names_and_reasons(self):
        self.lib.add_icc.side_effect = [
            (True, "已加入文件库", None),
            (False, "文件已在文件库中", None),
        ]
        self.page._on_icc_files_dropped(["C:/a.icc", "C:/b.icc"])
        texts = self._popup_texts()
        self.assertTrue(
            any("部分文件加入失败" in t and "b.icc" in t
                and "文件已在文件库中" in t for t in texts),
            f"部分失败必须列名+列原因：{texts}")
        logs = _log_texts(self.logger)
        self.assertTrue(any("加入失败" in t and "b.icc" in t
                            for t in logs), logs)

    def test_all_fail_warning_only(self):
        self.lib.add_icc.side_effect = [
            (False, "文件不存在", None),
            (False, "扩展名不支持", None),
        ]
        self.page._on_icc_files_dropped(["C:/a.icc", "C:/b.icc"])
        texts = self._popup_texts()
        self.assertTrue(
            any("加入失败" in t and "文件不存在" in t for t in texts), texts)
        self.assertFalse(any("已加入" in t for t in texts),
                         "全部失败时不应再报「已加入」")


class TestIccListIsPlainWidget(_PageTestBase):
    """文件库列表保持为普通 QListWidget：不再挂载任何 Qt 拖放处理器
    （拖入由 MainWindow 的 WM_DROPFILES 在窗口级统一接管）。"""

    def test_list_is_plain_qlistwidget(self):
        self.assertIsInstance(self.page.list_lib, QListWidget)

    def test_list_has_no_drag_event_overrides(self):
        # 设计锁定：不能再出现实例级覆盖不了 C++ 虚函数派发的问题
        self.assertTrue(self.page.list_lib.acceptDrops() is False
                        or not hasattr(self.page.list_lib, "dragEnterEvent")
                        or "dragEnterEvent" not in type(
                            self.page.list_lib).__dict__)


class TestIccButtonAdd(_PageTestBase):
    def test_button_add_shares_logic_and_logs(self):
        with mock.patch.object(self.mod.QFileDialog, "getOpenFileNames",
                               return_value=(["C:/x/a.icc"], "")):
            self.page._on_add_file()
        self.lib.add_icc.assert_called_once_with("C:/x/a.icc")
        logs = _log_texts(self.logger)
        self.assertTrue(
            any("a.icc" in t and "按钮添加" in t for t in logs), logs)


class TestIccActionLogging(_PageTestBase):
    """ICC 应用 / 取消 / 删除的真实操作必须记日志。"""

    def test_apply_logged(self):
        self.lib.apply_icc.return_value = (True, "已应用 a.icc")
        self.page._on_apply("C:/color/a.icc")
        logs = _log_texts(self.logger)
        self.assertTrue(
            any("ICC 应用" in t and "a.icc" in t for t in logs), logs)

    def test_apply_failure_logged_as_error(self):
        self.lib.apply_icc.return_value = (False, "dispwin 不存在")
        self.page._on_apply("C:/color/a.icc")
        logs = _log_texts(self.logger)
        self.assertTrue(
            any("ICC 应用" in t and "dispwin 不存在" in t for t in logs), logs)

    def test_cancel_logged_both_ways(self):
        self.lib.cancel_icc.return_value = (True, "已取消 ICC")
        self.page._on_cancel()
        self.lib.cancel_icc.return_value = (False, "当前没有应用中的 ICC")
        self.page._on_cancel()
        logs = _log_texts(self.logger)
        self.assertTrue(any("ICC 取消应用" in t for t in logs), logs)
        self.assertTrue(any("当前没有应用中的 ICC" in t for t in logs), logs)

    def test_delete_logged_both_ways(self):
        self.lib.remove_icc.return_value = (True, "已删除", None)
        self.page._on_delete("C:/color/a.icc")
        self.lib.remove_icc.return_value = (False, "文件不存在", None)
        self.page._on_delete("C:/color/a.icc")
        logs = _log_texts(self.logger)
        self.assertTrue(any("ICC 删除" in t and "a.icc" in t for t in logs), logs)
        self.assertTrue(any("文件不存在" in t for t in logs), logs)

    def test_basic_card_is_readonly_record(self):
        """第 139 轮：基础配置改成只读的「系统默认 ICC」，不再有输入框和保存按钮。"""
        self.assertFalse(hasattr(self.page, "edit_icc"), "不该再有可编辑的 ICC 输入框")
        self.assertFalse(hasattr(self.page, "_btn_save"), "不该再有「保存配置」")
        self.assertTrue(self.page._cfg_card.title_label.text().startswith("系统默认 ICC"))


if __name__ == "__main__":
    unittest.main()


class TestIccRestoreOriginal(_PageTestBase):
    """第 71 轮：ICC 页新增「还原原来的 ICC」「撤销上一次应用」。

    用户要求能在程序里一键回到自己原来的色彩配置，而不是只能去系统
    「颜色管理」手动切。
    """

    def test_buttons_exist(self):
        self.assertTrue(hasattr(self.page, "_btn_restore"))
        self.assertFalse(hasattr(self.page, "_btn_undo"), "撤销已并入文件库的「取消」")
        self.assertEqual(self.page._btn_restore.text(), "恢复为默认")

    def test_restore_without_baseline_warns_and_skips(self):
        """既没有基线、也没有记录到任何默认 ICC —— 才提示「没有记录」。"""
        self.lib.has_baseline.return_value = False
        self.lib.baseline_names.return_value = []
        self.lib.baseline_paths.return_value = []
        self.lib.get_active_icc.return_value = ""
        with mock.patch.object(self.mod.ConfirmDialog, "ask") as ask:
            self.page._on_restore_original()
        ask.assert_not_called()
        self.lib.restore_original.assert_not_called()
        self.assertTrue(any("还原失败" in t for t in self._popup_texts()))

    def test_restore_confirmed_calls_library(self):
        self.lib.baseline_names.return_value = ["orig.icc"]
        self.lib.baseline_paths.return_value = [r"C:/color/orig.icc"]
        self.lib.restore_original.return_value = (True, "已还原成你原来的配置：orig.icc")
        with mock.patch.object(self.mod.ConfirmDialog, "ask", return_value=True):
            self.page._on_restore_original()
        self.lib.restore_original.assert_called_once()
        self.assertTrue(any("已还原" in t for t in self._popup_texts()))

    def test_restore_cancelled_does_nothing(self):
        self.lib.baseline_names.return_value = ["orig.icc"]
        with mock.patch.object(self.mod.ConfirmDialog, "ask", return_value=False):
            self.page._on_restore_original()
        self.lib.restore_original.assert_not_called()

    def test_restore_failure_warns(self):
        self.lib.baseline_names.return_value = ["orig.icc"]
        self.lib.restore_original.return_value = (False, "写回后读到的内容与预期不一致")
        with mock.patch.object(self.mod.ConfirmDialog, "ask", return_value=True):
            self.page._on_restore_original()
        self.assertTrue(any("还原失败" in t for t in self._popup_texts()))

    def test_restore_without_baseline_uses_recorded_default(self):
        """没有关联表基线时，用记录下来的默认 ICC 兜底还原。"""
        self.lib.has_baseline.return_value = False
        self.lib.get_active_icc.return_value = r"C:/color/default.icc"
        self.lib.apply_icc.return_value = (True, "已应用")
        with mock.patch.object(self.mod.ConfirmDialog, "ask", return_value=True):
            self.page._on_restore_original()
        self.lib.apply_icc.assert_called_once()


class TestDefaultIccEditable(_PageTestBase):
    """默认 ICC 允许改：首次启动时挂的可能是别的配置。"""

    def test_use_current_updates_record(self):
        self.lib.get_active_icc.return_value = r"C:/color/cur.icc"
        self.page._on_use_current_as_default()
        self.assertEqual(_FakeConfig.data.get("icc_default_paths"),
                         [r"C:/color/cur.icc"])
        self.assertIn("cur.icc", self.page.lbl_default.text())

    def test_pick_file_updates_record(self):
        with mock.patch.object(self.mod.QFileDialog, "getOpenFileName",
                               return_value=(r"C:/color/pick.icc", "")):
            self.page._on_pick_default_file()
        self.assertEqual(_FakeConfig.data.get("icc_default_paths"),
                         [r"C:/color/pick.icc"])

    def test_pick_cancelled_keeps_record(self):
        _FakeConfig.data["icc_default_paths"] = [r"C:/color/orig.icc"]
        with mock.patch.object(self.mod.QFileDialog, "getOpenFileName",
                               return_value=("", "")):
            self.page._on_pick_default_file()
        self.assertEqual(_FakeConfig.data["icc_default_paths"], [r"C:/color/orig.icc"])

    def test_no_current_profile_warns(self):
        self.lib.get_active_icc.return_value = ""
        _FakeNotify.popups = []
        self.page._on_use_current_as_default()
        self.assertTrue(any("读不到" in text for _k, _t, text in _FakeNotify.popups))


class TestIccCurveInfo(_PageTestBase):
    """第 72 轮：列表里显示「这个 ICC 带不带校准曲线、改动多少」。

    用户最常问「为什么应用了没反应」，答案基本都在这一行小字里。
    """

    def setUp(self):
        super().setUp()
        self.lib.list_icc.return_value = [r"C:/color/a.icc", r"C:/color/b.icm"]

    def test_shows_deviation_for_curved_profile(self):
        from PySide6.QtWidgets import QLabel
        self.lib.curve_info.side_effect = [(True, 24.5), (False, 0.0)]
        self.page._refresh_library()
        texts = [w.text() for w in self.page.list_lib.findChildren(QLabel) if w.text()]
        self.assertTrue(any("24.5" in t for t in texts), texts)
        self.assertTrue(any("无校准曲线" in t for t in texts), texts)

    def test_small_shift_uses_neutral_color(self):
        from PySide6.QtWidgets import QLabel
        self.lib.curve_info.return_value = (True, 4.2)
        self.page._refresh_library()
        subs = [w for w in self.page.list_lib.findChildren(QLabel)
                if "4.2" in w.text()]
        self.assertTrue(subs)
        # 改动小 = 弱化色（主题 TEXT_DIM），不能用高亮绿色 OK 误导
        from ui import theme
        self.assertIn(theme.TEXT_DIM, subs[0].styleSheet(),
                      "改动小的不该用高亮绿色")
        self.assertNotIn(theme.OK, subs[0].styleSheet())


class TestIccExportDiagnostics(_PageTestBase):
    """第 75 轮：「导出诊断包」按钮。

    用户报「屏幕有噪点」这类说不清的问题，靠对话没法定位，一键把
    环境 / 关联表 / LUT / profile 曲线 / 日志 / 截图 打包发回来。
    """

    def test_button_exists(self):
        self.assertTrue(hasattr(self.page, "_btn_diag"))
        self.assertEqual(self.page._btn_diag.text(), "导出诊断包")

    def test_export_success_notifies(self):
        from core import diagnose
        with mock.patch.object(diagnose, "export",
                               return_value=(True, r"C:/Users/x/Desktop/diag.zip")), \
                mock.patch.object(diagnose, "gray_test_png_bytes",
                                  return_value=b"\x89PNG"), \
                mock.patch("os.startfile", create=True):
            self.page._on_export_diag()
        self.assertTrue(any("诊断包已保存" in t for t in self._popup_texts()))

    def test_export_failure_warns(self):
        from core import diagnose
        with mock.patch.object(diagnose, "export",
                               return_value=(False, "磁盘空间不足")), \
                mock.patch.object(diagnose, "gray_test_png_bytes",
                                  return_value=b"\x89PNG"), \
                mock.patch("os.startfile", create=True):
            self.page._on_export_diag()
        self.assertTrue(any("导出失败" in t for t in self._popup_texts()))

    def test_screenshot_failure_does_not_block_export(self):
        from core import diagnose
        seen = {}

        def fake_export(**kwargs):
            seen.update(kwargs)
            return True, r"C:/x/diag.zip"

        with mock.patch.object(diagnose, "export", side_effect=fake_export), \
                mock.patch.object(diagnose, "gray_test_png_bytes",
                                  return_value=b"\x89PNG"), \
                mock.patch.object(self.page, "_grab_screen_png",
                                  return_value=None), \
                mock.patch("os.startfile", create=True):
            self.page._on_export_diag()
        self.assertIsNone(seen.get("screenshot_png"))
        self.assertTrue(any("诊断包已保存" in t for t in self._popup_texts()))


class TestRestoreEmptyBaseline(_PageTestBase):
    """第 77 轮：基线存在但为空 = 这台机器原本没设过 ICC，必须允许还原。

    用户真机就是这样：诊断包里 assoc_baseline 是
    {"ICMProfile": [], "ICMProfileAC": []}，一进页面就记下了空基线，
    但老代码看名字列表为空就报「还没有记录」，永远还原不了。
    """

    def test_empty_baseline_allows_restore(self):
        self.lib.has_baseline.return_value = True
        self.lib.baseline_names.return_value = []
        self.lib.baseline_paths.return_value = []      # 空基线没有可回填的路径
        self.lib.restore_original.return_value = (True, "已还原成：系统默认（无）")
        with mock.patch.object(self.mod.ConfirmDialog, "ask",
                               return_value=True) as ask:
            self.page._on_restore_original()
        ask.assert_called_once()
        body = ask.call_args.args[2]
        self.assertIn("不加载任何 ICC", body, "空基线要用专门的确认文案")
        self.lib.restore_original.assert_called_once()

    def test_empty_baseline_cancel_does_nothing(self):
        self.lib.has_baseline.return_value = True
        self.lib.baseline_names.return_value = []
        self.lib.baseline_paths.return_value = []
        with mock.patch.object(self.mod.ConfirmDialog, "ask", return_value=False):
            self.page._on_restore_original()
        self.lib.restore_original.assert_not_called()


class TestApplyCurveWarning(_PageTestBase):
    """第 77 轮：曲线会把暗部压死时，应用前必须问一句。"""

    def test_warn_prompts_before_apply(self):
        self.lib.curve_quality.return_value = {
            "ok": True, "severity": "warn",
            "reasons": ["暗部被压死：输入 0~17 级全部输出纯黑"],
        }
        self.lib.apply_icc.return_value = (True, "已应用")
        with mock.patch.object(self.mod.ConfirmDialog, "ask",
                               return_value=False) as ask:
            self.page._on_apply("C:/color/frty.icc")
        ask.assert_called_once()
        self.assertIn("暗部被压死", ask.call_args.args[2])
        self.lib.apply_icc.assert_not_called()

    def test_warn_confirmed_still_applies(self):
        self.lib.curve_quality.return_value = {
            "ok": True, "severity": "warn", "reasons": ["暗部被压死"],
        }
        self.lib.apply_icc.return_value = (True, "已应用")
        with mock.patch.object(self.mod.ConfirmDialog, "ask", return_value=True):
            self.page._on_apply("C:/color/frty.icc")
        self.lib.apply_icc.assert_called_once()

    def test_clean_curve_applies_without_prompt(self):
        self.lib.curve_quality.return_value = {"ok": True, "severity": "ok",
                                               "reasons": []}
        self.lib.apply_icc.return_value = (True, "已应用")
        with mock.patch.object(self.mod.ConfirmDialog, "ask") as ask:
            self.page._on_apply("C:/color/good.icc")
        ask.assert_not_called()
        self.lib.apply_icc.assert_called_once()
