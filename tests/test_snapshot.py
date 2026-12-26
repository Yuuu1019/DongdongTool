"""
快照恢复引擎测试：LIFO 所有权、基准值传递、持久化、失败重试
（_apply 用 mock，不接触真实系统设置）
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.snapshot import SnapshotStore  # noqa: E402

BEFORE_A = {"w": 2560, "h": 1440, "hz": 165}
BEFORE_B = {"w": 1920, "h": 1080, "hz": 144}


class TestSnapshotStore(unittest.TestCase):
    def setUp(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

    def test_capture_and_restore_single(self):
        SnapshotStore.capture("P1", "三角洲", "resolution", BEFORE_A)
        self.assertTrue(SnapshotStore.profile_has_pending("P1"))

        with patch("core.snapshot._apply",
                   return_value=(True, "ok")) as apply_mock:
            results = SnapshotStore.restore_for_profile("P1")

        apply_mock.assert_called_once_with("resolution", BEFORE_A)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0][1])
        self.assertFalse(SnapshotStore.has_pending())

    def test_two_profiles_each_restore_own_baseline(self):
        """★ 第 168 轮改语义：每个 (kind, 档案) 只认自己的基线。

        旧实现按 LIFO 只恢复栈顶，A 先退出时什么都不做；现在 A 退出就恢复
        A 的基线（代价：两个档案同时在跑时会互相覆盖，这是「只回基线」的
        已知取舍，已在阶段报告里写明）。
        """
        SnapshotStore.capture("PA", "档案A", "resolution", BEFORE_A)
        SnapshotStore.capture("PB", "档案B", "resolution", BEFORE_B)

        with patch("core.snapshot._apply",
                   return_value=(True, "ok")) as apply_mock:
            SnapshotStore.restore_for_profile("PA")
        apply_mock.assert_called_once_with("resolution", BEFORE_A)
        self.assertTrue(SnapshotStore.profile_has_pending("PB"))

        with patch("core.snapshot._apply",
                   return_value=(True, "ok")) as apply_mock:
            SnapshotStore.restore_for_profile("PB")
        apply_mock.assert_called_once_with("resolution", BEFORE_B)

    def test_last_writer_exits_first_restores_own_before(self):
        """A 改 → B 改 → B 先退出：恢复到 B 改之前的值（A 的值）"""
        SnapshotStore.capture("PA", "档案A", "resolution", BEFORE_A)
        SnapshotStore.capture("PB", "档案B", "resolution", BEFORE_B)

        with patch("core.snapshot._apply",
                   return_value=(True, "ok")) as apply_mock:
            SnapshotStore.restore_for_profile("PB")
        apply_mock.assert_called_once_with("resolution", BEFORE_B)
        self.assertTrue(SnapshotStore.profile_has_pending("PA"))

        # A 再退出：恢复原始值
        with patch("core.snapshot._apply",
                   return_value=(True, "ok")) as apply_mock:
            SnapshotStore.restore_for_profile("PA")
        apply_mock.assert_called_once_with("resolution", BEFORE_A)
        self.assertFalse(SnapshotStore.has_pending())

    def test_restore_failure_keeps_entry(self):
        SnapshotStore.capture("P1", "三角洲", "resolution", BEFORE_A)
        with patch("core.snapshot._apply",
                   return_value=(False, "显示器已断开")):
            results = SnapshotStore.restore_for_profile("P1")
        self.assertFalse(results[0][1])
        self.assertTrue(SnapshotStore.profile_has_pending("P1"))   # 保留待重试

    def test_persist_and_reload(self):
        tmpdir = tempfile.TemporaryDirectory()
        path = Path(tmpdir.name) / "restore_state.json"
        try:
            SnapshotStore.init(path_override=path)
            SnapshotStore.capture("P1", "三角洲", "resolution", BEFORE_A)
            SnapshotStore.capture("P1", "三角洲", "icc", r"C:\color\x.icc")

            # 重新加载
            SnapshotStore.init(path_override=path)
            self.assertTrue(SnapshotStore.profile_has_pending("P1"))
            with patch("core.snapshot._apply",
                       return_value=(True, "ok")) as apply_mock:
                SnapshotStore.restore_for_profile("P1")
            self.assertEqual(apply_mock.call_count, 2)
        finally:
            tmpdir.cleanup()

    def test_corrupt_file_backed_up(self):
        tmpdir = tempfile.TemporaryDirectory()
        path = Path(tmpdir.name) / "restore_state.json"
        try:
            path.write_text("{ bad json !!!", encoding="utf-8")
            SnapshotStore.init(path_override=path)
            self.assertFalse(SnapshotStore.has_pending())
            backups = list(Path(tmpdir.name).glob(
                "restore_state.json.corrupt-*"
            ))
            self.assertEqual(len(backups), 1)
        finally:
            tmpdir.cleanup()

    def test_unknown_kind_ignored(self):
        SnapshotStore.capture("P1", "测试", "不存在的类型", "x")
        self.assertFalse(SnapshotStore.has_pending())

    def test_restore_all(self):
        SnapshotStore.capture("P1", "A", "resolution", BEFORE_A)
        SnapshotStore.capture("P2", "B", "resolution", BEFORE_B)
        with patch("core.snapshot._apply",
                   return_value=(True, "ok")) as apply_mock:
            results = SnapshotStore.restore_all()
        self.assertEqual(len(results), 2)
        self.assertFalse(SnapshotStore.has_pending())

    def test_pending_summary(self):
        SnapshotStore.capture("P1", "三角洲", "resolution", BEFORE_A)
        summary = SnapshotStore.pending_summary()
        self.assertIn("分辨率", summary)
        self.assertIn("三角洲", summary)

    def test_capture_without_init_stays_in_memory(self):
        # 未 init：capture 只进内存，不写文件（也不崩溃）
        SnapshotStore.capture("P1", "测试", "resolution", BEFORE_A)
        self.assertTrue(SnapshotStore.profile_has_pending("P1"))

    def test_capture_reports_success(self):
        self.assertTrue(
            SnapshotStore.capture("P1", "测试", "resolution", BEFORE_A)
        )

    def test_capture_returns_false_and_rolls_back_when_persist_fails(self):
        """快照写盘失败：必须返回 False 并回滚，不能留下只在内存里的假快照"""
        tmpdir = tempfile.TemporaryDirectory()
        path = Path(tmpdir.name) / "restore_state.json"
        try:
            SnapshotStore.init(path_override=path)
            with patch.object(SnapshotStore, "_persist", return_value=False):
                ok = SnapshotStore.capture("P1", "测试", "resolution", BEFORE_A)
            self.assertFalse(ok)
            self.assertFalse(SnapshotStore.has_pending())
            self.assertFalse(path.exists())
        finally:
            tmpdir.cleanup()
            SnapshotStore._path = ""
            SnapshotStore._stacks = {}


REG_A = {"path": r"HKCU\Software\Dongyu", "name": "AA", "exists": True,
         "value": "1", "type": "REG_SZ"}
REG_A2 = {"path": r"HKCU\Software\Dongyu", "name": "AA", "exists": True,
          "value": "0", "type": "REG_SZ"}
REG_B = {"path": r"HKCU\Software\Dongyu", "name": "BB", "exists": True,
         "value": "x", "type": "REG_SZ"}


class TestPersistFailureDuringRestore(unittest.TestCase):
    """恢复期间 _persist() 返回 False 的状态一致性回归测试"""

    def setUp(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

    def tearDown(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

    def test_middle_profile_persist_fail_keeps_own_before(self):
        """场景1：两档案同键，恢复其中一个时 _persist 失败。

        第 168 轮起恢复直接应用该档案自己的基线（不再做链式传递），
        写盘失败时内存必须回滚、两条快照都还在，且不得虚报成功。
        """
        tmpdir = tempfile.TemporaryDirectory()
        path = Path(tmpdir.name) / "restore_state.json"
        try:
            SnapshotStore.init(path_override=path)
            SnapshotStore.capture("PA", "档案A", "registry", REG_A)
            SnapshotStore.capture("PB", "档案B", "registry", REG_A2)

            with patch("core.snapshot._apply",
                       return_value=(True, "ok")) as apply_mock, \
                 patch.object(SnapshotStore, "_persist", return_value=False):
                results = SnapshotStore.restore_for_profile("PA")

            apply_mock.assert_called_once()  # 新语义：直接应用该档案基线
            # 不得虚报整体成功
            self.assertTrue(any(not r[1] for r in results))
            # 内存回滚：两条快照都在，PB 的 before 仍是自己的原值
            stack = SnapshotStore._stacks["registry"]
            self.assertEqual(len(stack), 2)
            self.assertEqual(stack[1]["before"], REG_A2)
            self.assertEqual(stack[0]["before"], REG_A)
        finally:
            tmpdir.cleanup()

    def test_after_middle_fail_reload_still_safe(self):
        """场景2：失败后重新初始化，磁盘快照仍可安全恢复，无错误 before 传递"""
        tmpdir = tempfile.TemporaryDirectory()
        path = Path(tmpdir.name) / "restore_state.json"
        try:
            SnapshotStore.init(path_override=path)
            SnapshotStore.capture("PA", "档案A", "registry", REG_A)
            SnapshotStore.capture("PB", "档案B", "registry", REG_A2)

            with patch("core.snapshot._apply",
                       return_value=(True, "ok")), \
                 patch.object(SnapshotStore, "_persist", return_value=False):
                SnapshotStore.restore_for_profile("PA")

            # 重新初始化：磁盘文件没被失败操作破坏
            SnapshotStore.init(path_override=path)
            stack = SnapshotStore._stacks["registry"]
            self.assertEqual(len(stack), 2)
            self.assertEqual(stack[0]["before"], REG_A)
            self.assertEqual(stack[1]["before"], REG_A2)

            # 正常退出顺序恢复：PB 恢复自己的 before，再 PA 恢复原始值
            with patch("core.snapshot._apply",
                       return_value=(True, "ok")) as apply_mock:
                SnapshotStore.restore_for_profile("PB")
                SnapshotStore.restore_for_profile("PA")
            applied = [c.args[1] for c in apply_mock.call_args_list]
            self.assertEqual(applied, [REG_A2, REG_A])
            self.assertFalse(SnapshotStore.has_pending())
        finally:
            tmpdir.cleanup()

    def test_top_level_persist_fail_keeps_retry_info(self):
        """场景3：顶层恢复后 _persist 失败：系统值已恢复，快照保留待重试"""
        tmpdir = tempfile.TemporaryDirectory()
        path = Path(tmpdir.name) / "restore_state.json"
        try:
            SnapshotStore.init(path_override=path)
            SnapshotStore.capture("P1", "档案", "registry", REG_A)

            with patch("core.snapshot._apply",
                       return_value=(True, "ok")) as apply_mock, \
                 patch.object(SnapshotStore, "_persist", return_value=False):
                results = SnapshotStore.restore_for_profile("P1")

            # 真实设置值已恢复（先 apply 后 persist 的执行顺序）
            apply_mock.assert_called_once_with("registry", REG_A)
            self.assertTrue(results[0][1])           # 恢复本身成功
            self.assertFalse(results[-1][1])         # 持久化失败被如实报告
            # 内存保留快照（与磁盘一致），重试信息不丢失
            self.assertTrue(SnapshotStore.profile_has_pending("P1"))

            # 重试：再次写入同一原值，幂等安全
            with patch("core.snapshot._apply",
                       return_value=(True, "ok")) as apply_mock:
                results = SnapshotStore.restore_for_profile("P1")
            apply_mock.assert_called_once_with("registry", REG_A)
            self.assertTrue(all(r[1] for r in results))
            self.assertFalse(SnapshotStore.has_pending())
        finally:
            tmpdir.cleanup()

    def test_restore_all_persist_fail_reported(self):
        """场景4：restore_all() 持久化失败不得被默默忽略或虚报成功"""
        tmpdir = tempfile.TemporaryDirectory()
        path = Path(tmpdir.name) / "restore_state.json"
        try:
            SnapshotStore.init(path_override=path)
            SnapshotStore.capture("P1", "A", "registry", REG_A)
            SnapshotStore.capture("P2", "B", "resolution", BEFORE_A)

            with patch("core.snapshot._apply",
                       return_value=(True, "ok")), \
                 patch.object(SnapshotStore, "_persist", return_value=False):
                results = SnapshotStore.restore_all()

            self.assertEqual(len(results), 3)
            self.assertTrue(results[0][1])
            self.assertTrue(results[1][1])
            self.assertFalse(results[2][1])   # 保存失败被报告
            # 内存回滚到磁盘状态：快照保留
            self.assertTrue(SnapshotStore.has_pending())
            self.assertTrue(SnapshotStore.profile_has_pending("P1"))
            self.assertTrue(SnapshotStore.profile_has_pending("P2"))
        finally:
            tmpdir.cleanup()

    def test_persist_fail_does_not_pollute_other_keys(self):
        """场景5：失败回滚后，其他设置项的快照与原值不受污染"""
        tmpdir = tempfile.TemporaryDirectory()
        path = Path(tmpdir.name) / "restore_state.json"
        try:
            SnapshotStore.init(path_override=path)
            SnapshotStore.capture("PA", "档案A", "registry", REG_A)
            SnapshotStore.capture("PB", "档案B", "registry", REG_A2)
            SnapshotStore.capture("PC", "档案C", "registry", REG_B)
            SnapshotStore.capture("PD", "档案D", "resolution", BEFORE_A)

            with patch("core.snapshot._apply",
                       return_value=(True, "ok")), \
                 patch.object(SnapshotStore, "_persist", return_value=False):
                results = SnapshotStore.restore_for_profile("PA")

            self.assertTrue(any(not r[1] for r in results))
            # BB 链与分辨率链原封不动
            stack = SnapshotStore._stacks["registry"]
            bb = [e for e in stack if e["before"].get("name") == "BB"]
            self.assertEqual(len(bb), 1)
            self.assertEqual(bb[0]["before"], REG_B)
            self.assertEqual(bb[0]["profile_id"], "PC")
            self.assertEqual(
                SnapshotStore._stacks["resolution"][0]["before"], BEFORE_A)
            # AA 链也完整回滚（两条、各自原值）
            aa = [e for e in stack if e["before"].get("name") == "AA"]
            self.assertEqual([e["profile_id"] for e in aa], ["PA", "PB"])
            self.assertEqual(aa[0]["before"], REG_A)
            self.assertEqual(aa[1]["before"], REG_A2)
        finally:
            tmpdir.cleanup()


if __name__ == "__main__":
    unittest.main()


class TestPendingItems(unittest.TestCase):
    """pending_items() 枚举待恢复项，供「只恢复某一项」界面勾选"""

    def setUp(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

    def tearDown(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

    def test_lists_all_pending_with_kind_name_and_uid(self):
        SnapshotStore.capture("P1", "三角洲", "resolution", BEFORE_A)
        SnapshotStore.capture("P1", "三角洲", "icc", r"C:\color\x.icc")
        items = SnapshotStore.pending_items()
        self.assertEqual(len(items), 2)
        self.assertEqual({it["kind"] for it in items},
                         {"resolution", "icc"})
        self.assertEqual(items[0]["kind_name"], "分辨率")
        self.assertEqual(items[1]["kind_name"], "ICC 色彩")
        # uid 唯一且稳定
        self.assertEqual([it["uid"] for it in items], [0, 1])
        # desc 为人类可读原值描述
        self.assertIn("2560x1440@165Hz", items[0]["desc"])

    def test_empty_when_nothing_pending(self):
        self.assertEqual(SnapshotStore.pending_items(), [])


class TestRestoreSelected(unittest.TestCase):
    """restore_selected()：只恢复勾选项，未勾选项保留"""

    def setUp(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

    def tearDown(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

    def test_only_checked_items_restored(self):
        SnapshotStore.capture("P1", "三角洲", "resolution", BEFORE_A)
        SnapshotStore.capture("P1", "三角洲", "icc", r"C:\color\x.icc")
        items = SnapshotStore.pending_items()
        chosen = [it for it in items if it["kind"] == "resolution"]
        with patch("core.snapshot._apply",
                   return_value=(True, "ok")) as apply_mock:
            results = SnapshotStore.restore_selected(chosen)
        # 仅 resolution 被恢复；icc 保持不动
        applied = [c.args[0] for c in apply_mock.call_args_list]
        self.assertEqual(applied, ["resolution"])
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0][1])
        # icc 仍待恢复，resolution 已移除
        self.assertTrue(SnapshotStore.profile_has_pending("P1"))
        self.assertIn("icc", SnapshotStore._stacks)
        self.assertNotIn("resolution", SnapshotStore._stacks)

    def test_unchecked_items_remain_for_later(self):
        SnapshotStore.capture("P1", "A", "resolution", BEFORE_A)
        SnapshotStore.capture("P2", "B", "icc", r"C:\color\y.icc")
        items = SnapshotStore.pending_items()
        # 勾选 resolution（uid 0）
        chosen = [items[0]]
        with patch("core.snapshot._apply", return_value=(True, "ok")):
            SnapshotStore.restore_selected(chosen)
        # 只剩 icc 还在
        remaining = SnapshotStore.pending_items()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["kind"], "icc")

    def test_empty_selection_does_nothing(self):
        SnapshotStore.capture("P1", "A", "resolution", BEFORE_A)
        with patch("core.snapshot._apply",
                   return_value=(True, "ok")) as apply_mock:
            results = SnapshotStore.restore_selected([])
        apply_mock.assert_not_called()
        self.assertEqual(results, [])
        self.assertTrue(SnapshotStore.profile_has_pending("P1"))

    def test_failed_item_kept_for_retry(self):
        SnapshotStore.capture("P1", "A", "resolution", BEFORE_A)
        items = SnapshotStore.pending_items()
        with patch("core.snapshot._apply",
                   return_value=(False, "显示器已断开")):
            results = SnapshotStore.restore_selected(items)
        self.assertFalse(results[0][1])
        # 失败项保留待重试
        self.assertTrue(SnapshotStore.profile_has_pending("P1"))


class TestSnapshotDedupe(unittest.TestCase):
    """重复原值不重复入栈 / 整类丢弃（旧版误记电源快照的清理）。"""

    def setUp(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

    def tearDown(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

    def test_same_before_captured_once(self):
        """同一档案、同一原值连续记两次 → 只留一条（恢复列表不该堆重复行）。"""
        self.assertTrue(SnapshotStore.capture("P1", "三角洲", "resolution", BEFORE_A))
        self.assertTrue(SnapshotStore.capture("P1", "三角洲", "resolution", BEFORE_A))
        self.assertEqual(len(SnapshotStore.pending_items()), 1)

    def test_second_capture_same_profile_is_ignored(self):
        """★ 第 168 轮：同 (kind, 档案) 只留最早一条基线。

        第二次的「原值」其实是软件自己改出来的中间值，记下来只会让恢复
        弹窗堆几十条、把用户往错的值上还原。
        """
        SnapshotStore.capture("P1", "三角洲", "resolution", BEFORE_A)
        SnapshotStore.capture("P1", "三角洲", "resolution", BEFORE_B)
        self.assertEqual(len(SnapshotStore.pending_items()), 1)

    def test_other_profile_same_before_still_stacks(self):
        """不同档案各自的所有权条目互不影响。"""
        SnapshotStore.capture("P1", "A", "resolution", BEFORE_A)
        SnapshotStore.capture("P2", "B", "resolution", BEFORE_A)
        self.assertEqual(len(SnapshotStore.pending_items()), 2)

    def test_load_compacts_legacy_duplicates(self):
        """旧版留下的重复条目在加载时折叠，不用等用户手动放弃。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "restore_state.json"
            entry = {
                "profile_id": "P1", "name": "A", "before": BEFORE_A,
                "at": "2026-11-01 10:00:00",
            }
            path.write_text(json.dumps(
                {"version": 1, "stacks": {"resolution": [entry, dict(entry)]}},
                ensure_ascii=False,
            ), encoding="utf-8")
            SnapshotStore.init(path_override=path)
            self.assertEqual(len(SnapshotStore.pending_items()), 1)
            SnapshotStore._path = ""
            SnapshotStore._stacks = {}

    def test_drop_kind_returns_count_and_clears(self):
        SnapshotStore.capture("P1", "A", "power", {"guid": "g1", "name": "平衡"})
        SnapshotStore.capture("P1", "A", "resolution", BEFORE_A)
        self.assertEqual(SnapshotStore.drop_kind("power"), 1)
        self.assertEqual(SnapshotStore.drop_kind("power"), 0,
                         "已经清掉的类别再丢一次应为 0 条")
        # 其它类别原样保留
        kinds = {it["kind"] for it in SnapshotStore.pending_items()}
        self.assertEqual(kinds, {"resolution"})


class TestRecoveryDialogNoPrompt(unittest.TestCase):
    """恢复弹窗里的「以后不再弹出」勾选：立即写配置，与全局设置共用同一个键。"""

    def setUp(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}
        SnapshotStore.capture("P1", "三角洲", "resolution", BEFORE_A)
        self.tmp = tempfile.TemporaryDirectory()
        from core.config import Config
        Config.init(path_override=Path(self.tmp.name) / "config.json")

    def tearDown(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}
        from core.config import Config
        Config._path = ""
        Config._data = {}
        self.tmp.cleanup()

    def _dialog(self):
        from PySide6.QtWidgets import QApplication
        from ui.dialogs.recovery_dialog import RecoveryDialog
        QApplication.instance() or QApplication([])
        dlg = RecoveryDialog()
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_default_unchecked_when_prompt_enabled(self):
        dlg = self._dialog()
        self.assertFalse(dlg.cb_no_prompt.isChecked())

    def test_check_writes_config_immediately(self):
        from core.config import Config
        dlg = self._dialog()
        dlg.cb_no_prompt.setChecked(True)
        self.assertFalse(Config.get("restore_prompt", True))
        dlg.cb_no_prompt.setChecked(False)
        self.assertTrue(Config.get("restore_prompt", True))

    def test_checked_state_follows_config(self):
        from core.config import Config
        Config.set("restore_prompt", False)
        dlg = self._dialog()
        self.assertTrue(dlg.cb_no_prompt.isChecked())


class TestRecoveryDialogSelection(unittest.TestCase):
    """恢复弹窗的勾选逻辑（不触发真实恢复，不弹确认框）"""

    def setUp(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}
        SnapshotStore.capture("P1", "三角洲", "resolution", BEFORE_A)
        SnapshotStore.capture("P1", "三角洲", "icc", r"C:\color\x.icc")

    def tearDown(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

    def test_checked_items_reflects_selection(self):
        from PySide6.QtWidgets import QApplication
        from ui.dialogs.recovery_dialog import RecoveryDialog
        app = QApplication.instance() or QApplication([])

        dlg = RecoveryDialog()
        # 默认全选
        self.assertEqual(len(dlg._checked_items()), 2)

        # 取消勾选第一项（resolution），只保留 icc
        first_cb = dlg.list.itemWidget(dlg.list.item(0))
        first_cb.setChecked(False)
        checked = dlg._checked_items()
        self.assertEqual(len(checked), 1)
        self.assertEqual(checked[0]["kind"], "icc")

    def test_set_all_and_none(self):
        from PySide6.QtWidgets import QApplication
        from ui.dialogs.recovery_dialog import RecoveryDialog
        app = QApplication.instance() or QApplication([])

        dlg = RecoveryDialog()
        dlg._set_all(False)
        self.assertEqual(len(dlg._checked_items()), 0)
        dlg._set_all(True)
        self.assertEqual(len(dlg._checked_items()), 2)
