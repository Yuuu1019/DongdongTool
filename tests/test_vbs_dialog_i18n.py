"""
内存完整性启用/禁用确认对话框 · 中英文切换回归测试（第 47 轮）

覆盖：
1. 默认中文：窗口标题 / 标题 / 当前状态前缀 / 取消 / 确认启用 / 确认禁用
2. 切英文后静态文案即时重翻；切回中文复原；英文态下新建直接英文
3. 执行结果前缀（「结果：」/「Result:」）随语言重翻，且按钮禁用状态不受影响
4. 边界如实记录：状态标签 / 警告正文 / 结果说明来自 core（中文数据），
   按既有约定不翻译——用断言把「仍为中文」这件事锁住，避免以后误以为漏翻

全部 offscreen + InMemoryBackend 注入：绝不触碰真实注册表 / 内核隔离。
"""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

from core import i18n  # noqa: E402
from core.vbs_control import InMemoryBackend  # noqa: E402
from core.vbs_status import ST_OFF, ST_ON  # noqa: E402
from ui.dialogs.vbs_control_dialog import VBSControlDialog  # noqa: E402


class TestVBSControlDialogI18n(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        i18n.reset_for_test()
        self.addCleanup(i18n.reset_for_test)

    def _dlg(self, target=True, current=ST_OFF, admin=True):
        backend = InMemoryBackend(current=current, admin=admin)
        return VBSControlDialog(None, target=target, backend=backend), backend

    # ── 默认中文 ──
    def test_zh_enable(self):
        dlg, _backend = self._dlg(target=True, current=ST_OFF)
        self.assertEqual(dlg.windowTitle(), "启用内存完整性")
        self.assertEqual(dlg.title_label.text(), "启用内存完整性")
        self.assertEqual(dlg.btn_confirm.text(), "确认启用")
        self.assertEqual(dlg.btn_cancel.text(), "取消")
        self.assertTrue(dlg.current_label.text().startswith("当前状态："))
        self.assertIn("加强系统防护", dlg.warn_label.text())

    def test_zh_disable_keeps_danger_warning(self):
        dlg, _backend = self._dlg(target=False, current=ST_ON)
        self.assertEqual(dlg.windowTitle(), "禁用内存完整性")
        self.assertEqual(dlg.btn_confirm.text(), "确认禁用")
        self.assertIn("降低系统安全防护", dlg.warn_label.text())

    # ── 切英文 ──
    def test_switch_to_en(self):
        dlg, _backend = self._dlg(target=True, current=ST_OFF)
        self.assertTrue(i18n.set_language("en"))
        self.assertEqual(dlg.windowTitle(), "Enable Memory Integrity")
        self.assertEqual(dlg.title_label.text(), "Enable Memory Integrity")
        self.assertEqual(dlg.btn_confirm.text(), "Enable")
        self.assertEqual(dlg.btn_cancel.text(), "Cancel")
        self.assertTrue(dlg.current_label.text().startswith("Current state: "))

    def test_switch_to_en_disable(self):
        dlg, _backend = self._dlg(target=False, current=ST_ON)
        i18n.set_language("en")
        self.assertEqual(dlg.windowTitle(), "Disable Memory Integrity")
        self.assertEqual(dlg.btn_confirm.text(), "Disable")

    def test_switch_back_to_zh(self):
        dlg, _backend = self._dlg(target=True, current=ST_OFF)
        i18n.set_language("en")
        i18n.set_language("zh")
        self.assertEqual(dlg.windowTitle(), "启用内存完整性")
        self.assertEqual(dlg.btn_confirm.text(), "确认启用")
        self.assertTrue(dlg.current_label.text().startswith("当前状态："))

    def test_built_in_en_is_english(self):
        i18n.set_language("en")
        dlg, _backend = self._dlg(target=True, current=ST_OFF)
        self.assertEqual(dlg.windowTitle(), "Enable Memory Integrity")
        self.assertEqual(dlg.btn_confirm.text(), "Enable")

    # ── 结果说明随语言重翻，按钮禁用状态不受影响 ──
    def test_result_prefix_localized_after_apply(self):
        dlg, backend = self._dlg(target=True, current=ST_OFF)
        result = dlg._do_apply()
        self.assertTrue(result["ok"])
        self.assertIn("结果：", dlg.result_label.text())
        self.assertFalse(dlg.btn_confirm.isEnabled())
        self.assertIs(backend.last_write, True)

        i18n.set_language("en")
        self.assertTrue(dlg.result_label.text().startswith("Result: "))
        self.assertFalse(dlg.btn_confirm.isEnabled(), "重翻不应把按钮重新启用")

        i18n.set_language("zh")
        self.assertTrue(dlg.result_label.text().startswith("结果："))

    def test_no_result_keeps_label_empty(self):
        dlg, _backend = self._dlg(target=True, current=ST_OFF)
        self.assertEqual(dlg.result_label.text(), "")
        i18n.set_language("en")
        self.assertEqual(dlg.result_label.text(), "")

    # ── 边界：core 中文数据不翻译（如实锁定，不是漏翻） ──
    def test_core_data_stays_chinese_by_design(self):
        dlg, _backend = self._dlg(target=False, current=ST_ON)
        i18n.set_language("en")
        # 状态标签 + 警告正文来自 core.vbs_status / core.vbs_control
        self.assertIn("已开启", dlg.current_label.text())
        self.assertIn("降低系统安全防护", dlg.warn_label.text())

    # ── 安全：切语言绝不触发任何写入 ──
    def test_language_switch_never_writes(self):
        dlg, backend = self._dlg(target=True, current=ST_OFF)
        i18n.set_language("en")
        dlg._retranslate()
        i18n.set_language("zh")
        self.assertIsNone(backend.last_write)


if __name__ == "__main__":
    unittest.main()
