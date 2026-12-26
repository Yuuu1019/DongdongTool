"""Qt 标准对话框中文化（第 96 轮）。

用户截图里改名称弹框是「OK / Cancel」，因为没加载 qtbase_zh_CN.qm。
"""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402


class TestQtChineseTranslation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])
        import main
        cls._loaded = main._install_qt_translations(cls._app)

    def test_standard_buttons_are_chinese(self):
        if not self._loaded:
            self.skipTest("本机缺少 qtbase_zh_CN.qm")
        box = QMessageBox()
        box.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
        texts = {b.text().replace("&", "") for b in box.buttons()}
        self.assertIn("确定", texts)
        self.assertIn("取消", texts)
        box.deleteLater()


if __name__ == "__main__":
    unittest.main()
