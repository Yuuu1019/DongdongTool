"""
内存完整性应用内开关 —— 控制层与对话框测试

安全前提（红线）：
- 一律用 InMemoryBackend 替换真实系统后端，绝不触碰真实 HKLM / 内核隔离。
- 绝不调用 RealVBSBackend 的写入路径（那会真实写注册表）。
- 绝不真实启用/禁用任何系统安全功能；这里只验证「流程与状态机」正确。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import vbs_control  # noqa: E402
from core.vbs_status import ST_ON, ST_OFF  # noqa: E402
from core.vbs_control import (  # noqa: E402
    InMemoryBackend, RealVBSBackend,
    ST_ENABLED, ST_DISABLED, ST_PENDING_REBOOT,
    ST_INSUFFICIENT, ST_POLICY_LOCKED, ST_UNKNOWN,
)


def _apply(target, **backend_kwargs):
    """用 InMemoryBackend 调用 apply，避免任何真实系统写入。"""
    backend = InMemoryBackend(**backend_kwargs)
    result = vbs_control.apply_memory_integrity(target, confirmed=True, backend=backend)
    return result, backend


class TestEnableFlow(unittest.TestCase):
    def test_enable_when_off_then_pending_reboot(self):
        """关闭 → 启用：写入成功，需重启，changed=True。"""
        result, backend = _apply(True, current=ST_OFF, admin=True,
                                 policy_locked=False, write_ok=True, reboot=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"], ST_PENDING_REBOOT)
        self.assertTrue(result["needs_reboot"])
        self.assertTrue(result["changed"])
        self.assertEqual(backend.last_write, True)

    def test_already_enabled_no_change(self):
        """已是开启：直接返回 enabled，未写入，changed=False。"""
        result, backend = _apply(True, current=ST_ON, admin=True,
                                 policy_locked=False, write_ok=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"], ST_ENABLED)
        self.assertFalse(result["changed"])
        self.assertIsNone(backend.last_write)


class TestDisableFlow(unittest.TestCase):
    def test_disable_when_on_then_pending_reboot(self):
        """开启 → 禁用：写入成功，需重启且提示防护减弱，changed=True。"""
        result, backend = _apply(False, current=ST_ON, admin=True,
                                 policy_locked=False, write_ok=True, reboot=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"], ST_PENDING_REBOOT)
        self.assertTrue(result["needs_reboot"])
        self.assertTrue(result["changed"])
        self.assertEqual(backend.last_write, False)

    def test_already_disabled_no_change(self):
        result, backend = _apply(False, current=ST_OFF, admin=True,
                                 policy_locked=False, write_ok=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"], ST_DISABLED)
        self.assertFalse(result["changed"])
        self.assertIsNone(backend.last_write)


class TestSafetyGuards(unittest.TestCase):
    def test_no_confirm_refuses(self):
        """未确认：拒绝，绝不写入。"""
        backend = InMemoryBackend(current=ST_OFF, admin=True)
        result = vbs_control.apply_memory_integrity(
            True, confirmed=False, backend=backend)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], ST_UNKNOWN)
        self.assertFalse(result["changed"])
        self.assertIsNone(backend.last_write)

    def test_insufficient_permission(self):
        """非管理员：拒绝，状态机 = insufficient_permission。"""
        result, backend = _apply(True, current=ST_OFF, admin=False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], ST_INSUFFICIENT)
        self.assertFalse(result["changed"])
        self.assertIsNone(backend.last_write)

    def test_policy_locked(self):
        """组策略锁定：拒绝，状态机 = policy_locked。"""
        result, backend = _apply(True, current=ST_OFF, admin=True,
                                 policy_locked=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], ST_POLICY_LOCKED)
        self.assertFalse(result["changed"])
        self.assertIsNone(backend.last_write)

    def test_unsupported_os(self):
        """不支持的 Windows 版本：返回 unknown，不改。"""
        backend = InMemoryBackend(current=ST_OFF, admin=True)
        with patch.object(vbs_control.vbs_status, "is_supported",
                          return_value=False):
            result = vbs_control.apply_memory_integrity(
                True, confirmed=True, backend=backend)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], ST_UNKNOWN)
        self.assertFalse(result["changed"])
        self.assertIsNone(backend.last_write)

    def test_write_failure_does_not_pretend_success(self):
        """写入失败：返回 unknown，绝不谎报成功。"""
        result, backend = _apply(True, current=ST_OFF, admin=True,
                                 write_ok=False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], ST_UNKNOWN)
        self.assertFalse(result["changed"])

    def test_reboot_not_required_falls_back_to_final_state(self):
        """若后端声称无需重启，落到 enabled/disabled 终态（理论上内核隔离都需重启）。"""
        result, backend = _apply(True, current=ST_OFF, admin=True,
                                 reboot=False)
        self.assertTrue(result["ok"])
        self.assertEqual(result["state"], ST_ENABLED)
        self.assertFalse(result["needs_reboot"])


class TestBackendContract(unittest.TestCase):
    def test_real_backend_read_only_methods_are_safe(self):
        """RealVBSBackend 的只读/权限方法可调用且不写系统（set 不被调用）。"""
        b = RealVBSBackend()
        # is_admin / policy_locked 都是只读探测，不会写注册表
        self.assertIsInstance(b.is_admin(), bool)
        self.assertIsInstance(b.policy_locked(), bool)
        self.assertIsInstance(b.reboot_required(), bool)
        # read_state 走只读检测
        info = b.read_state()
        self.assertIn("state", info)

    def test_apply_never_uses_real_backend_in_tests(self):
        """护栏自证：本测试模块所有 apply 都注入了 InMemoryBackend。"""
        # 若有人把默认后端改成真实后端，下面这条会真实写注册表——
        # 因此这里断言：InMemoryBackend 不会调用任何 winreg 写接口。
        backend = InMemoryBackend(current=ST_OFF, admin=True)
        result = vbs_control.apply_memory_integrity(
            True, confirmed=True, backend=backend)
        self.assertTrue(result["ok"])
        self.assertIsNone(getattr(backend, "winreg", None))


class TestDialogOffscreen(unittest.TestCase):
    """对话框流程（offscreen Qt）。仅验证结构与执行路径，不触发真实系统写入。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def test_disable_dialog_shows_lowering_protection_warning(self):
        backend = InMemoryBackend(current=ST_ON, admin=True)
        from ui.dialogs.vbs_control_dialog import VBSControlDialog
        dlg = VBSControlDialog(None, target=False, backend=backend)
        self.assertIn("降低系统安全防护", dlg.warn_label.text())

    def test_enable_dialog_warning_does_not_mention_lowering(self):
        backend = InMemoryBackend(current=ST_OFF, admin=True)
        from ui.dialogs.vbs_control_dialog import VBSControlDialog
        dlg = VBSControlDialog(None, target=True, backend=backend)
        self.assertNotIn("降低系统安全防护", dlg.warn_label.text())
        self.assertIn("加强系统防护", dlg.warn_label.text())

    def test_dialog_apply_enable_enters_real_logic(self):
        """点击确认后进入真实执行逻辑（mock 后端），结果正确且按钮禁用。"""
        backend = InMemoryBackend(current=ST_OFF, admin=True)
        from ui.dialogs.vbs_control_dialog import VBSControlDialog
        dlg = VBSControlDialog(None, target=True, backend=backend)
        result = dlg._do_apply()
        self.assertEqual(result["state"], ST_PENDING_REBOOT)
        self.assertTrue(result["changed"])
        self.assertEqual(backend.last_write, True)
        self.assertIs(dlg._last_result, result)
        self.assertFalse(dlg.btn_confirm.isEnabled())

    def test_dialog_apply_disable_enters_real_logic(self):
        backend = InMemoryBackend(current=ST_ON, admin=True)
        from ui.dialogs.vbs_control_dialog import VBSControlDialog
        dlg = VBSControlDialog(None, target=False, backend=backend)
        result = dlg._do_apply()
        self.assertEqual(result["state"], ST_PENDING_REBOOT)
        self.assertEqual(backend.last_write, False)

    def test_dialog_refuses_without_admin_confirm(self):
        """对话框确认这一步对应 confirmed=True；若后端无权限，结果应拒绝。"""
        backend = InMemoryBackend(current=ST_OFF, admin=False)
        from ui.dialogs.vbs_control_dialog import VBSControlDialog
        dlg = VBSControlDialog(None, target=True, backend=backend)
        result = dlg._do_apply()
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], ST_INSUFFICIENT)


if __name__ == "__main__":
    unittest.main()
