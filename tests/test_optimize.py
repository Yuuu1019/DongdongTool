"""
一键优化引擎测试

安全前提：所有可能修改真实系统的接口（分辨率 / ICC / 进程工作集 / 快照落盘）
一律 mock。测试不接触真实显示器、注册表、系统服务或显卡设置。

T24 减法回归：windowed_opt / power_plan / gpu_pref / resolution 项，以及优化方案卡、
「选择建议优化项」「清空选择」按钮、系统安全（只读）卡、GPU 偏好辅助函数、预设定义
均已删除。对应断言改为「这些项 / 控件 / 函数已不存在」，不再测试它们的旧行为。

T29：内存完整性（内核隔离）以「安全开关项」回归「游戏优化」列表（ITEMS 5→6）。
行内提供「开关」入口（开启 / 关闭二选一，均经 VBSControlDialog 确认），
批量「应用所选优化」对其明确跳过；全部测试经 InMemoryBackend / mock，
绝不触碰真实 HKLM / 内核隔离。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QScrollArea  # noqa: E402

from core import sys_settings  # noqa: E402
from core import win_settings  # noqa: E402
from core import optimize  # noqa: E402
from core import vbs_control  # noqa: E402
from core import vbs_status  # noqa: E402
from core.config import Config  # noqa: E402
from core.snapshot import SnapshotStore  # noqa: E402
from core.optimize import (  # noqa: E402
    OptimizeWorker, apply_items, restore_items, scan_all, summarize,
    clean_memory, preview_item,
    STATE_OPTIMIZED, STATE_RECOMMEND, STATE_UNSUPPORTED, STATE_NEED_ACTION, STATE_ERROR,
    STATE_ENABLED, STATE_DISABLED,
    RESULT_OK, RESULT_FAIL, RESULT_SKIP, RESULT_UNSUPPORTED,
    CATEGORY_GAME, CATEGORY_DISPLAY, CATEGORY_UTILITY,
)
from core.power_plan import (  # noqa: E402
    apply_power_plan, restore_power_plan, POWER_PROFILE_ID,
)

CUR = {"w": 2560, "h": 1440, "hz": 60, "bpp": 32}
MODES = [
    {"w": 2560, "h": 1440, "hz": 60, "bpp": 32},
    {"w": 2560, "h": 1440, "hz": 180, "bpp": 32},
]


class OptimizeTestBase(unittest.TestCase):
    """把所有会写系统的接口换成 mock，并给出稳定的默认读数"""

    def setUp(self):
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

        self.tmpdir = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmpdir.name) / "config.json")
        self.icc_path = Path(self.tmpdir.name) / "test.icc"
        self.icc_path.write_text("fake icc", encoding="utf-8")
        Config.set("icc_profile", str(self.icc_path))

        self.get_res = self._mock(sys_settings, "get_current_resolution",
                                  MagicMock(return_value=dict(CUR)))
        self.list_modes = self._mock(sys_settings, "list_modes",
                                     MagicMock(return_value=[dict(m) for m in MODES]))
        self.set_res = self._mock(sys_settings, "set_resolution",
                                  MagicMock(return_value=(True, "已切换")))
        self.get_icc = self._mock(sys_settings, "get_current_icc",
                                  MagicMock(return_value="C:/color/old.icc"))
        self.set_icc = self._mock(sys_settings, "set_icc",
                                  MagicMock(return_value=(True, "ICC 已应用")))
        self.clean = self._mock(optimize, "clean_memory",
                                MagicMock(return_value=(True, "已清理 3 个进程")))

        # ★ 注册表 / 电源计划：全部走内存假实现，绝不触碰真实系统
        self.registry = {}   # (path, name) -> value；不在里面 = 值不存在
        self.win_read = self._mock(win_settings, "read_value",
                                   MagicMock(side_effect=self._fake_read))
        self.win_write = self._mock(win_settings, "write_value",
                                    MagicMock(side_effect=self._fake_write))
        self.win_restore = self._mock(
            win_settings, "restore_value",
            MagicMock(side_effect=self._fake_restore))
        self.gpu_prefs = self._mock(win_settings, "list_gpu_preferences",
                                    MagicMock(return_value={}))
        self.active_scheme = self._mock(
            win_settings, "get_active_power_scheme",
            MagicMock(return_value=("381b4222-f694-41f0-9685-ff5bb260df2e", "平衡")))
        self.schemes = self._mock(
            win_settings, "list_power_schemes",
            MagicMock(return_value=[("381b4222-f694-41f0-9685-ff5bb260df2e", "平衡"),
                                    ("9589a38f-7c11-40a5-8c3f-1138b7ba9baf", "卓越性能")]))

        # ★ 鼠标加速度：同样走内存假实现，绝不调用真实 SystemParametersInfoW
        self.mouse_params = [6, 10, 1]   # 阈值1/阈值2/速度；速度非 0 = 加速度开启
        self.mouse_read = self._mock(
            win_settings, "read_mouse_params",
            MagicMock(side_effect=lambda: list(self.mouse_params)))
        self.mouse_write = self._mock(
            win_settings, "write_mouse_params",
            MagicMock(side_effect=self._fake_mouse_write))

        # ★ 内存完整性开关（T29）：一律注入 InMemoryBackend，
        #   绝不触碰真实 HKLM / 内核隔离 / 权限探测
        mi_item = optimize.get_item("memory_integrity")
        self._mi_original_backend = mi_item.backend
        mi_item.backend = vbs_control.InMemoryBackend()
        self.addCleanup(self._restore_mi_backend)

    def _restore_mi_backend(self):
        optimize.get_item("memory_integrity").backend = self._mi_original_backend

    def use_mi_backend(self, **kwargs):
        """给内存完整性项换一个内存后端（本测试内生效，tearDown 统一还原）。

        可用参数见 core.vbs_control.InMemoryBackend：
        current / admin / policy_locked / write_ok / reboot。
        """
        backend = vbs_control.InMemoryBackend(**kwargs)
        optimize.get_item("memory_integrity").backend = backend
        return backend

    def _fake_read(self, path, name):
        value = self.registry.get((path, name))
        if value is None:
            return {"path": path, "name": name, "value": None, "exists": False}
        return {"path": path, "name": name, "value": value, "exists": True}

    def _fake_write(self, path, name, value):
        self.registry[(path, name)] = value
        return True, "已写入"

    def _fake_restore(self, spec):
        if spec.get("exists"):
            self.registry[(spec["path"], spec["name"])] = spec["value"]
        else:
            self.registry.pop((spec["path"], spec["name"]), None)
        return True, "已恢复"

    def _fake_mouse_write(self, params):
        self.mouse_params = [int(v) for v in params]
        return True, "已写入"

    def tearDown(self):
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}
        SnapshotStore._path = ""
        SnapshotStore._stacks = {}

    def _mock(self, target, name, mock):
        p = patch.object(target, name, mock)
        self.addCleanup(p.stop)
        return p.start()

    def scan_by_id(self):
        return {r.item_id: r for r in scan_all()}

    def seed_snapshot(self, kind, before, item_id):
        return SnapshotStore.capture(f"optimize:{item_id}", "一键优化", kind, before)


# ══════ 扫描 ══════
class TestScan(OptimizeTestBase):
    def test_scan_never_writes(self):
        """扫描只读：不调用任何写入接口，也不写快照"""
        scan_all()
        self.set_res.assert_not_called()
        self.set_icc.assert_not_called()
        self.clean.assert_not_called()
        self.win_write.assert_not_called()
        self.win_restore.assert_not_called()
        self.mouse_write.assert_not_called()
        self.assertEqual(self.registry, {})
        self.assertEqual(self.mouse_params, [6, 10, 1])
        self.assertFalse(SnapshotStore.has_pending())

    def test_resolution_item_removed(self):
        """T24 减法：显示器刷新率项已从一键优化移除"""
        by_id = self.scan_by_id()
        self.assertNotIn("resolution", by_id)
        self.assertNotIn("resolution", [i.id for i in optimize.ITEMS])

    def test_icc_item_removed_from_optimize(self):
        """T27：ICC 项已不再是「一键优化」项，也不在 ITEMS 里（迁入独立 ICC滤镜页）"""
        by_id = self.scan_by_id()
        self.assertNotIn("icc", by_id)
        self.assertNotIn("icc", [i.id for i in optimize.ITEMS])
        # 没有任何项的分类仍是显示设置（该分类已整体迁出一键优化）
        self.assertFalse(
            any(r.category == CATEGORY_DISPLAY for r in scan_all()),
            "一键优化不应再出现显示设置分类的项",
        )

    def test_memory_reports_usage(self):
        with patch("psutil.virtual_memory") as vm:
            vm.return_value.percent = 42
            res = self.scan_by_id()["memory"]
        self.assertEqual(res.state, STATE_RECOMMEND)
        self.assertIn("42", res.detail)

    def test_memory_read_failure_is_error(self):
        with patch("psutil.virtual_memory", side_effect=RuntimeError("boom")):
            res = self.scan_by_id()["memory"]
        self.assertEqual(res.state, STATE_ERROR)
        self.assertFalse(res.can_apply)

    def test_monitor_unsupported(self):
        res = self.scan_by_id()["monitor"]
        self.assertEqual(res.state, STATE_UNSUPPORTED)
        self.assertFalse(res.can_apply)
        self.assertFalse(res.restore_supported)

    def test_restore_flags(self):
        """恢复标记逻辑：有 snapshot_kind 的项支持恢复；memory 不支持"""
        res = self.scan_by_id()["game_mode"]
        self.assertTrue(res.restore_supported)
        self.assertFalse(res.restore_ready)

        self.seed_snapshot("registry",
                          {"path": win_settings.GAME_MODE_PATH,
                           "name": win_settings.GAME_MODE_VALUE,
                           "value": 0, "exists": True}, "game_mode")
        res = self.scan_by_id()["game_mode"]
        self.assertTrue(res.restore_ready)

        self.assertEqual(self.scan_by_id()["memory"].restore_supported, False)


# ══════ 应用 ══════
class TestApply(OptimizeTestBase):
    def test_resolution_item_is_now_unknown(self):
        """T24 减法：resolution 已不再是优化项，应用它应诚实返回「未知项目」"""
        result = apply_items(["resolution"])[0]
        self.assertEqual(result.status, RESULT_UNSUPPORTED)
        self.set_res.assert_not_called()
        self.assertFalse(SnapshotStore.has_pending())

    def test_unsupported_item_not_reported_as_success(self):
        result = apply_items(["monitor"])[0]
        self.assertEqual(result.status, RESULT_UNSUPPORTED)
        self.assertNotEqual(result.status, RESULT_OK)
        self.set_res.assert_not_called()
        self.set_icc.assert_not_called()

    def test_unknown_item_not_reported_as_success(self):
        result = apply_items(["no_such_item"])[0]
        self.assertEqual(result.status, RESULT_UNSUPPORTED)

    def test_apply_memory_uses_shared_clean_memory(self):
        with patch("psutil.virtual_memory") as vm:
            vm.return_value.percent = 55
            result = apply_items(["memory"])[0]
        self.assertEqual(result.status, RESULT_OK)
        self.clean.assert_called_once()

    def test_apply_continues_after_one_item_fails(self):
        """某一项失败时不影响其他项：game_mode 写入失败 → 该项 FAIL，memory 仍 OK"""
        self.win_write.side_effect = lambda p, n, v: (False, "拒绝访问")
        results = apply_items(["game_mode", "memory"])
        self.assertEqual([r.status for r in results], [RESULT_FAIL, RESULT_OK])

    def test_apply_icc_no_longer_an_optimize_item(self):
        """T27：ICC 已不是优化项，应用它应诚实返回「未知项目」，不碰系统、不记快照"""
        result = apply_items(["icc"])[0]
        self.assertEqual(result.status, RESULT_UNSUPPORTED)
        self.assertIn("未知项目", result.msg)
        self.set_icc.assert_not_called()
        self.assertFalse(SnapshotStore.has_pending())


# ══════ 恢复 ══════
class TestRestore(OptimizeTestBase):
    def test_restore_single_item_applies_recorded_value(self):
        self.seed_snapshot("registry",
                          {"path": win_settings.GAME_MODE_PATH,
                           "name": win_settings.GAME_MODE_VALUE,
                           "value": 0, "exists": True}, "game_mode")

        with patch("core.snapshot._apply",
                   return_value=(True, "已恢复")) as ap:
            result = restore_items(["game_mode"])[0]

        self.assertEqual(result.status, RESULT_OK)
        ap.assert_called_once_with("registry",
                                   {"path": win_settings.GAME_MODE_PATH,
                                    "name": win_settings.GAME_MODE_VALUE,
                                    "value": 0, "exists": True})
        self.assertFalse(SnapshotStore.has_pending())
        # 恢复只走快照引擎，不直接调用底层写入接口
        self.win_write.assert_not_called()

    def test_restore_multiple_records_each_result(self):
        self.seed_snapshot("registry",
                          {"path": win_settings.GAME_MODE_PATH,
                           "name": win_settings.GAME_MODE_VALUE,
                           "value": 0, "exists": True}, "game_mode")

        with patch("core.snapshot._apply", return_value=(True, "ok")):
            results = restore_items(["monitor", "game_mode"])

        status = {r.item_id: r.status for r in results}
        # monitor 不支持恢复
        self.assertEqual(status["monitor"], RESULT_UNSUPPORTED)
        self.assertEqual(status["game_mode"], RESULT_OK)

    def test_restore_without_snapshot_is_unsupported_and_writes_nothing(self):
        result = restore_items(["icc"])[0]
        self.assertEqual(result.status, RESULT_UNSUPPORTED)
        self.set_res.assert_not_called()
        self.set_icc.assert_not_called()

    def test_restore_applies_own_baseline_even_if_other_profile_has_one(self):
        """★ 第 168 轮语义变更：每个档案只回自己的基线，不再因别人占用而跳过。

        代价：两个档案同时占用同一注册表项时，后退出的一方会覆盖前者。
        这是「只回基线」的已知取舍，阶段报告里已写明。
        """
        spec = {"path": win_settings.GAME_MODE_PATH,
                "name": win_settings.GAME_MODE_VALUE,
                "value": 0, "exists": True}
        self.seed_snapshot("registry", spec, "game_mode")
        SnapshotStore.capture("P1", "档案A", "registry", spec)

        with patch("core.snapshot._apply", return_value=(True, "ok")) as ap:
            result = restore_items(["game_mode"])[0]

        self.assertEqual(result.status, RESULT_OK)
        ap.assert_called_once()
        # 只清「优化」自己那组；别的档案（P1）的基线仍然保留
        left = [it for it in SnapshotStore.pending_items()
                if it.get("profile_id") == "optimize:game_mode"]
        self.assertEqual(left, [])
        self.assertTrue(any(it.get("profile_id") == "P1"
                            for it in SnapshotStore.pending_items()))

    def test_restore_memory_item_unsupported(self):
        result = restore_items(["memory"])[0]
        self.assertEqual(result.status, RESULT_UNSUPPORTED)
        self.assertNotEqual(result.status, RESULT_OK)

    def test_restore_unknown_item_not_reported_as_success(self):
        result = restore_items(["no_such_item"])[0]
        self.assertEqual(result.status, RESULT_UNSUPPORTED)


# ══════ 游戏性能项目（注册表全部走内存假实现） ══════
GM = (win_settings.GAME_MODE_PATH, win_settings.GAME_MODE_VALUE)
DV = [
    (win_settings.GAMEDVR_STORE_PATH, win_settings.GAMEDVR_STORE_VALUE),
    (win_settings.GAMEDVR_PATH, win_settings.GAMEDVR_CAPTURE_VALUE),
    (win_settings.GAMEDVR_PATH, win_settings.GAMEDVR_HISTORY_VALUE),
]


class TestGameCategories(OptimizeTestBase):
    def test_game_items_come_first_and_are_marked_as_game(self):
        results = scan_all()
        ids = [r.item_id for r in results]
        # T29 后游戏性能类共 4 项（新增 memory_integrity）
        self.assertEqual(
            ids[:4],
            ["mouse_accel", "game_mode", "game_dvr", "memory_integrity"],
        )

        game_idx = [i for i, r in enumerate(results) if r.category == CATEGORY_GAME]
        other_idx = [i for i, r in enumerate(results) if r.category != CATEGORY_GAME]
        self.assertTrue(game_idx and other_idx)
        self.assertLess(max(game_idx), min(other_idx), "游戏性能项目必须排在最前")

        by_id = {r.item_id: r for r in results}
        self.assertEqual(by_id["mouse_accel"].category, CATEGORY_GAME)
        self.assertEqual(by_id["memory"].category, CATEGORY_UTILITY)
        self.assertEqual(by_id["memory_integrity"].category, CATEGORY_GAME)

    def test_items_id_set_exact(self):
        """T27 删 icc、T29 加 memory_integrity 后 ITEMS 恰好 6 项"""
        ids = {i.id for i in optimize.ITEMS}
        self.assertEqual(
            ids,
            {"mouse_accel", "game_mode", "game_dvr",
             "memory", "monitor", "memory_integrity"},
        )

    def test_every_item_has_applies_and_risk(self):
        for res in scan_all():
            self.assertTrue(res.applies, f"{res.item_id} 缺少适用条件")
            self.assertTrue(res.risk, f"{res.item_id} 缺少风险说明")


class TestGameMode(OptimizeTestBase):
    def test_off_is_recommend(self):
        self.registry[GM] = 0
        res = self.scan_by_id()["game_mode"]
        self.assertEqual(res.state, STATE_RECOMMEND)
        self.assertIn("已关闭", res.detail)

    def test_missing_value_is_recommend_not_optimized(self):
        """值不存在 = 系统默认关闭，不能显示成已优化"""
        res = self.scan_by_id()["game_mode"]
        self.assertEqual(res.state, STATE_RECOMMEND)

    def test_on_is_optimized(self):
        self.registry[GM] = 1
        res = self.scan_by_id()["game_mode"]
        self.assertEqual(res.state, STATE_OPTIMIZED)
        self.assertFalse(res.can_apply)

    def test_read_failure_is_error(self):
        self.win_read.side_effect = lambda path, name: None
        res = self.scan_by_id()["game_mode"]
        self.assertEqual(res.state, STATE_ERROR)
        self.assertFalse(res.can_apply)

    def test_apply_writes_and_records_snapshot(self):
        self.registry[GM] = 0
        result = apply_items(["game_mode"])[0]
        self.assertEqual(result.status, RESULT_OK)
        self.assertEqual(self.registry[GM], 1)
        self.assertTrue(SnapshotStore.profile_has_pending("optimize:game_mode"))

    def test_apply_aborts_when_read_fails(self):
        self.win_read.side_effect = lambda path, name: None
        result = apply_items(["game_mode"])[0]
        self.assertEqual(result.status, RESULT_SKIP)
        self.assertEqual(self.registry, {}, "读取失败时不得写入注册表")

    def test_apply_aborts_when_snapshot_fails(self):
        self.registry[GM] = 0
        with patch.object(SnapshotStore, "capture", return_value=False):
            result = apply_items(["game_mode"])[0]
        self.assertEqual(result.status, RESULT_FAIL)
        self.assertEqual(self.registry[GM], 0, "快照失败时不得写入注册表")

    def test_apply_failure_is_reported(self):
        self.registry[GM] = 0
        self.win_write.side_effect = lambda path, name, value: (False, "拒绝访问")
        result = apply_items(["game_mode"])[0]
        self.assertEqual(result.status, RESULT_FAIL)
        self.assertIn("拒绝访问", result.msg)

    def test_apply_fails_when_readback_mismatches(self):
        """写入后读回不是目标值 → 报告失败，不能算成功"""
        self.registry[GM] = 0

        def write_but_ignore(path, name, value):
            return True, "假装成功"

        self.win_write.side_effect = write_but_ignore
        result = apply_items(["game_mode"])[0]
        self.assertEqual(result.status, RESULT_FAIL)
        self.assertIn("校验", result.msg)

    def test_restore_writes_original_value(self):
        self.registry[GM] = 0
        apply_items(["game_mode"])
        result = restore_items(["game_mode"])[0]
        self.assertEqual(result.status, RESULT_OK)
        self.assertEqual(self.registry[GM], 0)
        self.assertFalse(SnapshotStore.profile_has_pending("optimize:game_mode"))

    def test_restore_deletes_value_that_did_not_exist(self):
        """原本没这个值时，恢复应删掉我们写入的值"""
        apply_items(["game_mode"])
        self.assertEqual(self.registry[GM], 1)
        restore_items(["game_mode"])
        self.assertNotIn(GM, self.registry)


class TestGameDvr(OptimizeTestBase):
    def test_all_on_is_recommend(self):
        for key in DV:
            self.registry[key] = 1
        res = self.scan_by_id()["game_dvr"]
        self.assertEqual(res.state, STATE_RECOMMEND)

    def test_all_off_is_optimized(self):
        for key in DV:
            self.registry[key] = 0
        res = self.scan_by_id()["game_dvr"]
        self.assertEqual(res.state, STATE_OPTIMIZED)

    def test_partial_state_names_what_is_still_on(self):
        self.registry[DV[0]] = 0
        self.registry[DV[1]] = 0
        self.registry[DV[2]] = 1
        res = self.scan_by_id()["game_dvr"]
        self.assertEqual(res.state, STATE_RECOMMEND)
        self.assertIn("后台录制", res.detail)

    def test_apply_closes_all_three_values(self):
        for key in DV:
            self.registry[key] = 1
        result = apply_items(["game_dvr"])[0]
        self.assertEqual(result.status, RESULT_OK)
        self.assertEqual([self.registry[key] for key in DV], [0, 0, 0])

    def test_restore_puts_all_three_back(self):
        for key in DV:
            self.registry[key] = 1
        apply_items(["game_dvr"])
        result = restore_items(["game_dvr"])[0]
        self.assertEqual(result.status, RESULT_OK)
        self.assertEqual([self.registry[key] for key in DV], [1, 1, 1])

    def test_apply_aborts_when_snapshot_fails(self):
        for key in DV:
            self.registry[key] = 1
        with patch.object(SnapshotStore, "capture", return_value=False):
            result = apply_items(["game_dvr"])[0]
        self.assertEqual(result.status, RESULT_FAIL)
        self.assertEqual([self.registry[key] for key in DV], [1, 1, 1])


# ══════ T24 减法回归：被删项 / 函数 / 控件已不存在 ══════
class TestRemovedItems(OptimizeTestBase):
    def test_windowed_opt_item_removed(self):
        by_id = self.scan_by_id()
        self.assertNotIn("windowed_opt", by_id)
        self.assertNotIn("windowed_opt", [i.id for i in optimize.ITEMS])

    def test_gpu_preference_item_and_helpers_removed(self):
        by_id = self.scan_by_id()
        self.assertNotIn("gpu_pref", by_id)
        # GPU 偏好辅助函数已随 GPU 卡片整体删除
        self.assertFalse(hasattr(optimize, "get_gpu_preference"))
        self.assertFalse(hasattr(optimize, "apply_gpu_high_performance"))
        self.assertFalse(hasattr(optimize, "restore_gpu_preference"))

    def test_power_plan_and_gpu_pref_items_removed(self):
        by_id = self.scan_by_id()
        self.assertNotIn("power_plan", by_id)
        self.assertNotIn("gpu_pref", by_id)
        self.assertNotIn("power_plan", [i.id for i in optimize.ITEMS])
        # 仍是「未知项目」→ 应用 / 恢复都不得写入系统
        self.assertEqual(apply_items(["power_plan"])[0].status,
                         RESULT_UNSUPPORTED)
        self.assertEqual(restore_items(["gpu_pref"])[0].status,
                         RESULT_UNSUPPORTED)
        self.win_write.assert_not_called()
        self.assertEqual(self.registry, {})


class TestDetectionOnlyItems(OptimizeTestBase):
    def test_need_action_items_are_not_applied(self):
        """需先设置的项（现已不存在）在「应用所选优化」里不执行、不写系统"""
        results = apply_items(["power_plan", "gpu_pref"])
        self.assertEqual([r.status for r in results],
                         [RESULT_UNSUPPORTED, RESULT_UNSUPPORTED])
        for r in results:
            self.assertIn("未知项目", r.msg)
        self.win_write.assert_not_called()
        self.assertEqual(self.registry, {})

    def test_need_action_preview_target(self):
        """预览逻辑：NEED_ACTION 状态的项明确说明本次不修改（ICC 已迁出，但逻辑仍在）"""
        from core.optimize import ScanResult
        res = ScanResult("x", "名", "作", "险", STATE_NEED_ACTION, "d", "",
                        True, False, category=CATEGORY_GAME, desc_short="d")
        pv = preview_item(res)
        self.assertEqual(pv["target"], "需先完成前置设置，本次不修改")

    def test_need_action_state_text_and_label(self):
        """状态枚举 → 文案映射，以及界面配色都覆盖需先设置"""
        from core.optimize import STATE_TEXT
        from ui.pages.optimize_page import STATE_COLORS
        self.assertEqual(STATE_TEXT[STATE_NEED_ACTION], "需先设置")
        self.assertIn(STATE_NEED_ACTION, STATE_COLORS)
        # 暂不支持与需先设置视觉上都用灰色，不误导为「已优化」
        self.assertEqual(STATE_COLORS[STATE_NEED_ACTION],
                         STATE_COLORS[STATE_UNSUPPORTED])


# ══════ 鼠标加速度（关闭 Windows 提高指针精确度） ══════
class TestMouseAccel(OptimizeTestBase):
    """鼠标加速度项目：所有读取与写入都走 mock，不调用真实 SystemParametersInfoW。"""

    ITEM_ID = "mouse_accel"
    PROFILE = "optimize:mouse_accel"

    def test_accel_on_is_recommend_and_describes_state(self):
        self.mouse_params = [6, 10, 1]
        res = self.scan_by_id()[self.ITEM_ID]
        self.assertEqual(res.state, STATE_RECOMMEND)
        self.assertTrue(res.can_apply)
        self.assertIn("已开启", res.detail)
        self.assertIn("提高指针精确度", res.detail)

    def test_accel_off_is_optimized(self):
        self.mouse_params = [6, 10, 0]
        res = self.scan_by_id()[self.ITEM_ID]
        self.assertEqual(res.state, STATE_OPTIMIZED)
        self.assertFalse(res.can_apply)

    def test_read_failure_is_error_not_recommend(self):
        """无法可靠检测 → 检测失败，绝对不能被当成可优化项。"""
        self.mouse_read.side_effect = lambda: None
        res = self.scan_by_id()[self.ITEM_ID]
        self.assertEqual(res.state, STATE_ERROR)
        self.assertFalse(res.can_apply)
        # 扫描仍然只是读，没有写入
        self.mouse_write.assert_not_called()

    def test_apply_disables_accel_and_keeps_thresholds(self):
        self.mouse_params = [6, 10, 1]
        result = apply_items([self.ITEM_ID])[0]
        self.assertEqual(result.status, RESULT_OK)
        # 阈值 1/2 完全保留，只把速度置 0
        self.mouse_write.assert_called_once_with([6, 10, 0])
        self.assertEqual(self.mouse_params, [6, 10, 0])
        # 完整原值被记录
        self.assertTrue(SnapshotStore.profile_has_pending(self.PROFILE))

    def test_apply_saves_full_original_params(self):
        """快照必须记录全部三个原参数，不能只存速度开关。"""
        self.mouse_params = [3, 7, 1]
        apply_items([self.ITEM_ID])
        stacks = SnapshotStore._stacks.get("mouse", [])
        self.assertEqual(len(stacks), 1)
        self.assertEqual(stacks[0]["before"], {"params": [3, 7, 1]})

    def test_apply_already_off_is_skipped(self):
        self.mouse_params = [6, 10, 0]
        result = apply_items([self.ITEM_ID])[0]
        self.assertEqual(result.status, RESULT_SKIP)
        self.mouse_write.assert_not_called()
        self.assertFalse(SnapshotStore.has_pending())

    def test_apply_aborts_when_read_fails(self):
        self.mouse_read.side_effect = lambda: None
        result = apply_items([self.ITEM_ID])[0]
        self.assertEqual(result.status, RESULT_SKIP)
        self.mouse_write.assert_not_called()
        self.assertEqual(self.mouse_params, [6, 10, 1],
                         "读取失败时不能修改系统参数")

    def test_apply_aborts_when_snapshot_save_fails(self):
        self.mouse_params = [6, 10, 1]
        with patch.object(SnapshotStore, "capture", return_value=False):
            result = apply_items([self.ITEM_ID])[0]
        self.assertEqual(result.status, RESULT_FAIL)
        self.mouse_write.assert_not_called()
        self.assertEqual(self.mouse_params, [6, 10, 1],
                         "快照保存失败时不能修改系统参数")

    def test_apply_write_failure_reported(self):
        self.mouse_params = [6, 10, 1]
        self.mouse_write.side_effect = lambda p: (False, "拒绝访问")
        result = apply_items([self.ITEM_ID])[0]
        self.assertEqual(result.status, RESULT_FAIL)
        self.assertIn("拒绝访问", result.msg)
        # 原值快照仍在，可继续恢复
        self.assertTrue(SnapshotStore.profile_has_pending(self.PROFILE))

    def test_apply_readback_mismatch_reports_fail(self):
        """写入后读回速度仍非 0 → 报告失败，不能谎报成功。"""
        self.mouse_params = [6, 10, 1]

        def write_but_ignore(params):
            # 假装写入成功但实际不修改系统状态
            return True, "假装成功"

        self.mouse_write.side_effect = write_but_ignore
        result = apply_items([self.ITEM_ID])[0]
        self.assertEqual(result.status, RESULT_FAIL)
        self.assertIn("校验", result.msg)

    def test_restore_puts_back_exact_original_params(self):
        self.mouse_params = [3, 7, 1]
        apply_items([self.ITEM_ID])
        result = restore_items([self.ITEM_ID])[0]
        self.assertEqual(result.status, RESULT_OK)
        # 完整三参数都被还原
        self.assertEqual(self.mouse_params, [3, 7, 1])
        self.assertFalse(SnapshotStore.profile_has_pending(self.PROFILE))

    def test_restore_failure_keeps_snapshot_for_retry(self):
        """恢复失败时快照必须保留，下次启动可重试。"""
        self.mouse_params = [3, 7, 1]
        apply_items([self.ITEM_ID])
        self.mouse_write.side_effect = lambda p: (False, "拒绝访问")
        result = restore_items([self.ITEM_ID])[0]
        self.assertEqual(result.status, RESULT_FAIL)
        self.assertTrue(SnapshotStore.profile_has_pending(self.PROFILE),
                        "恢复失败时不能丢弃快照")

    def test_mouse_does_not_pollute_registry_snapshots(self):
        """鼠标快照与注册表快照各自独立，恢复鼠标不应影响注册表项目。"""
        self.mouse_params = [3, 7, 1]
        # 另一个注册表项目也记录原值
        self.registry[GM] = 0
        apply_items([self.ITEM_ID])
        apply_items(["game_mode"])

        self.assertTrue(SnapshotStore.profile_has_pending(self.PROFILE))
        self.assertTrue(SnapshotStore.profile_has_pending("optimize:game_mode"))
        # 只恢复鼠标
        result = restore_items([self.ITEM_ID])[0]
        self.assertEqual(result.status, RESULT_OK)
        # game_mode 的原值与快照都必须保留
        self.assertEqual(self.registry[GM], 1, "恢复鼠标不得影响 game_mode 写入")
        self.assertTrue(SnapshotStore.profile_has_pending("optimize:game_mode"),
                        "恢复鼠标不得清掉 game_mode 的快照")

    def test_mouse_stack_is_separate_from_registry(self):
        """鼠标栈与注册表栈互不污染。"""
        self.mouse_params = [3, 7, 1]
        self.registry[GM] = 0
        apply_items([self.ITEM_ID])
        apply_items(["game_mode"])
        self.assertIn("mouse", SnapshotStore._stacks)
        self.assertIn("registry", SnapshotStore._stacks)
        # 两个 kind 的栈互不包含对方
        self.assertEqual(SnapshotStore._stacks["mouse"][0]["before"],
                         {"params": [3, 7, 1]})
        for entry in SnapshotStore._stacks["registry"]:
            self.assertNotIn("params", entry["before"],
                             "鼠标快照不能进入 registry 栈")


# ══════ 内存回收实现 ══════
class TestCleanMemory(OptimizeTestBase):
    def test_clean_memory_skips_pid_zero(self):
        procs = [MagicMock(info={"pid": pid}) for pid in (0, 100, 200)]
        with patch("psutil.process_iter", return_value=procs), \
                patch("core.optimize.ctypes") as fake_ctypes:
            ok, msg = clean_memory()
        self.assertTrue(ok)
        self.assertIn("2", msg)
        # ctypes 整体被替换成 mock：真实 Win32 调用不可能发生
        fake_ctypes.windll.kernel32.OpenProcess.assert_called()

    def test_clean_memory_stops_when_asked(self):
        procs = [MagicMock(info={"pid": pid}) for pid in (100, 200)]
        with patch("psutil.process_iter", return_value=procs), \
                patch("core.optimize.ctypes") as fake_ctypes:
            ok, msg = clean_memory(should_stop=lambda: True)
        self.assertTrue(ok)
        self.assertIn("0", msg)
        fake_ctypes.windll.kernel32.OpenProcess.assert_not_called()


# ══════ 汇总 ══════
class TestSummarize(OptimizeTestBase):
    def test_summarize_groups_by_status(self):
        results = apply_items(["monitor", "game_mode"])
        title, body = summarize(results)
        self.assertIn("完成 1 项", title)
        self.assertIn("不支持 1 项", title)
        self.assertIn("Windows 游戏模式", body)
        self.assertIn("监视器设备开关", body)

    def test_summarize_empty(self):
        title, body = summarize([])
        self.assertIn("没有可执行", title)


# ══════ 后台线程接线 ══════
class TestWorkerSignals(OptimizeTestBase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def _run_worker(self, worker):
        """启动后台线程，并确保其工作信号已交付给测试。

        旧实现用 `worker.finished → app.quit` 收尾：finished 与
        work_finished / scan_finished 是两个跨线程排队信号，事件循环
        完全可能在派发工作信号之前就因 finished 退出——全量跑时机
        器负载一高就偶发「got 为空」（实测断言 0 != 1，本机约
        10% 概率复现，与业务代码无关，是测试基建的竞态）。

        新实现：先 wait 线程真正结束（此时信号必然已发出并排队），
        再主动派发事件队列把信号交付掉——时序完全确定，不靠运气，
        也不依赖事件循环是否被别人留过 quit 状态。
        """
        worker.start()
        self.assertTrue(worker.wait(8000), "后台线程应在超时前结束")
        for _ in range(100):
            self._app.processEvents()

    def test_scan_worker_emits_results(self):
        got = []
        worker = OptimizeWorker(OptimizeWorker.MODE_SCAN)
        worker.scan_finished.connect(got.append)
        self._run_worker(worker)
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0], "扫描结果不应为空")

    def test_apply_worker_emits_results(self):
        got = []
        worker = OptimizeWorker(OptimizeWorker.MODE_APPLY, ["game_mode"])
        worker.work_finished.connect(lambda mode, res: got.append((mode, res)))
        self._run_worker(worker)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], OptimizeWorker.MODE_APPLY)
        self.assertEqual(got[0][1][0].status, RESULT_OK)
        self.win_write.assert_called()

    def test_restore_worker_emits_results(self):
        self.seed_snapshot("registry",
                          {"path": win_settings.GAME_MODE_PATH,
                           "name": win_settings.GAME_MODE_VALUE,
                           "value": 0, "exists": True}, "game_mode")
        got = []
        worker = OptimizeWorker(OptimizeWorker.MODE_RESTORE, ["game_mode"])
        worker.work_finished.connect(lambda mode, res: got.append((mode, res)))
        with patch("core.snapshot._apply", return_value=(True, "ok")):
            self._run_worker(worker)
        self.assertEqual(got[0][0], OptimizeWorker.MODE_RESTORE)
        self.assertEqual(got[0][1][0].status, RESULT_OK)


# ══════ 页面层：扫描只读 + 一键优化只执行所选项目 ══════
class TestOptimizePage(OptimizeTestBase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def _wait_until_idle(self, page, max_ticks=400):
        """让事件循环跑起来直到页面不再忙碌或超时（每 tick 20ms）"""
        for _ in range(max_ticks):
            self._app.processEvents()
            if not page._busy:
                return
            self._app.processEvents()
            import time
            time.sleep(0.02)

    def test_page_scan_writes_nothing(self):
        """页面触发扫描：必须纯只读，不动任何系统接口或快照。"""
        from ui.pages.optimize_page import OptimizePage
        page = OptimizePage()
        page._on_scan()
        self._wait_until_idle(page)
        self.assertFalse(page._busy, "扫描应在合理时间内结束")
        self.set_res.assert_not_called()
        self.set_icc.assert_not_called()
        self.clean.assert_not_called()
        self.win_write.assert_not_called()
        self.mouse_write.assert_not_called()
        self.assertEqual(self.registry, {})
        self.assertEqual(self.mouse_params, [6, 10, 1])
        self.assertFalse(SnapshotStore.has_pending())

    def test_checkbox_only_appears_for_game_items(self):
        """游戏优化分区才有复选框；显示设置 / 实用工具分区无复选框。"""
        from ui.pages.optimize_page import OptimizePage
        page = OptimizePage()
        page._scan = scan_all()
        page._render()

        game_ids = {r.item_id for r in page._scan if r.category == CATEGORY_GAME}
        checked_ids = {res.item_id for res, _ in page._row_checks}
        self.assertEqual(checked_ids, game_ids,
                         "复选框应只出现在游戏优化分区的行上")
        # 勾选 id 集合必须落在游戏类项目里
        for iid in page._checked_ids():
            self.assertIn(iid, game_ids)

    def test_one_click_only_executes_selected_supported_items(self):
        """「应用所选优化」只跑用户勾选且当前可优化的项目。"""
        from ui.pages.optimize_page import OptimizePage
        page = OptimizePage()
        page._scan = scan_all()
        page._render()
        # 全部清空，只勾选 game_mode
        for _, cb in page._row_checks:
            cb.setChecked(False)
        for res, cb in page._row_checks:
            if res.item_id == "game_mode":
                cb.setChecked(True)

        captured = {}
        page._confirm = lambda *a, **k: True
        page._start_worker = (
            lambda mode, item_ids=None:
            captured.update(mode=mode, ids=list(item_ids or []))
        )
        page._on_optimize_selected()
        self.assertEqual(captured.get("mode"), OptimizeWorker.MODE_APPLY)
        self.assertEqual(captured.get("ids"), ["game_mode"],
                         "一键优化只应执行被勾选且可优化的项目")

    def test_display_section_removed(self):
        """T27：显示设置分区已删除，一键优化页不再有 display_list 属性与侧栏列表。"""
        from ui.pages.optimize_page import OptimizePage
        page = OptimizePage()
        page._scan = scan_all()
        page._render()
        self.assertFalse(hasattr(page, "display_list"),
                        "显示设置分区已删除，不应再有 display_list")
        self.assertEqual(len(page._side_lists()), 0,
                        "一键优化页不再有侧栏列表")
        # 没有任何显示设置分类的项
        self.assertFalse(any(r.category == CATEGORY_DISPLAY for r in page._scan))

    def test_page_uses_scroll_area_and_stays_compact(self):
        """布局回归：完整内容必须放在一个 QScrollArea 里，页面自身 sizeHint
        高度不得再把约 1344px 的内容高度直接暴露给主窗口。"""
        from ui.pages.optimize_page import OptimizePage
        page = OptimizePage()
        areas = page.findChildren(QScrollArea)
        self.assertEqual(
            len(areas), 1,
            "页面内部应有且仅有一个滚动区域承载完整内容",
        )
        self.assertLess(
            page.sizeHint().height(), 800,
            "页面自身 sizeHint 高度不得把约 1344px 内容高度直接暴露给主窗口",
        )

    def test_utility_items_not_rendered(self):
        """一键优化页不再展示实用工具分类（已迁移到 tools_page），且无显示设置分区。"""
        from PySide6.QtWidgets import QLabel
        from ui.pages.optimize_page import OptimizePage
        page = OptimizePage()
        page._scan = scan_all()
        page._render()
        # 没有 utility_list 属性；显示设置分区也已迁入 ICC滤镜页
        self.assertFalse(hasattr(page, "utility_list"))
        self.assertFalse(hasattr(page, "display_list"))
        self.assertEqual(len(page._side_lists()), 0)
        # 游戏分区仍有内容
        self.assertGreater(page.game_list.count(), 0)
        # 用标题文本反查：不应出现实用工具项
        texts = []
        for i in range(page.game_list.count()):
            w = page.game_list.itemWidget(page.game_list.item(i))
            if w is not None:
                for lbl in w.findChildren(QLabel):
                    if lbl.text():
                        texts.append(lbl.text())
        joined = " ".join(texts)
        self.assertNotIn("内存工作集回收", joined)
        self.assertNotIn("监视器设备开关", joined)

    def test_plan_card_and_buttons_removed(self):
        """T24 减法：优化方案卡与两个方案按钮已删除"""
        from PySide6.QtWidgets import QLabel
        from ui.pages.optimize_page import OptimizePage
        page = OptimizePage()
        self.assertFalse(hasattr(page, "btn_plan_competitive"))
        self.assertFalse(hasattr(page, "btn_plan_custom"))
        texts = [w.text() for w in page.findChildren(QLabel)]
        self.assertNotIn("优化方案", texts)

    def test_select_clear_buttons_removed(self):
        """T24 减法：游戏优化区的「选择建议优化项」「清空选择」按钮已删除"""
        from PySide6.QtWidgets import QLabel
        from ui.pages.optimize_page import OptimizePage
        page = OptimizePage()
        self.assertFalse(hasattr(page, "btn_select_recommend"))
        self.assertFalse(hasattr(page, "btn_clear"))
        texts = [w.text() for w in page.findChildren(QLabel)]
        self.assertNotIn("选择建议优化项", texts)
        self.assertNotIn("清空选择", texts)

    def test_security_section_removed(self):
        """T24 减法：系统安全（只读）卡已删除，内存完整性到 T29 才回归"""
        from PySide6.QtWidgets import QLabel
        from ui.pages.optimize_page import OptimizePage
        page = OptimizePage()
        self.assertFalse(hasattr(page, "security_status_label"))
        self.assertFalse(hasattr(page, "btn_enable_mi"))
        self.assertFalse(hasattr(page, "btn_disable_mi"))
        texts = [w.text() for w in page.findChildren(QLabel)]
        self.assertNotIn("系统安全（只读）", texts)


# ══════ 电源计划（用户指定目标 → 切换 / 恢复） ══════
class TestPowerPlan(OptimizeTestBase):
    """电源计划：所有 powercfg 写入均 mock，绝不切换真实电源计划。"""
    CURRENT = "381b4222-f694-41f0-9685-ff5bb260df2e"   # 平衡（当前活动）
    TARGET = "9589a38f-7c11-40a5-8c3f-1138b7ba9baf"    # 卓越性能（目标）

    def setUp(self):
        super().setUp()
        self.set_active = self._mock(
            win_settings, "set_active_power_scheme",
            MagicMock(return_value=(True, "已切换")))
        self.active_scheme.return_value = (self.CURRENT, "平衡")

    def test_no_target_does_not_write(self):
        """未选择目标（None / 空）时不执行任何写入。"""
        ok, msg = apply_power_plan(None)
        self.assertFalse(ok)
        self.assertIn("无效", msg)
        self.set_active.assert_not_called()

        ok, msg = apply_power_plan("")
        self.assertFalse(ok)
        self.set_active.assert_not_called()

    def test_snapshot_persist_failure_does_not_change(self):
        """快照持久化失败时不修改活动计划。"""
        with patch.object(SnapshotStore, "capture", return_value=False):
            ok, msg = apply_power_plan(self.TARGET)
        self.assertFalse(ok)
        self.assertIn("取消", msg)
        self.set_active.assert_not_called()
        self.assertFalse(SnapshotStore.has_pending())

    def test_apply_target_after_user_selection(self):
        """用户确认后应用目标计划，并记录原计划快照。"""
        self.active_scheme.side_effect = [
            (self.CURRENT, "平衡"),
            (self.TARGET, "卓越性能"),
        ]
        ok, msg = apply_power_plan(self.TARGET)
        self.assertTrue(ok, msg)
        self.set_active.assert_called_once_with(self.TARGET, elevate=False)
        self.assertTrue(SnapshotStore.profile_has_pending(POWER_PROFILE_ID))

    def test_command_failure_does_not_fake_success(self):
        """命令失败必须如实报告，不虚报成功。"""
        self.set_active.return_value = (
            False, "切换电源计划失败（powercfg 返回 1）：拒绝访问")
        ok, msg = apply_power_plan(self.TARGET)
        self.assertFalse(ok)
        self.assertIn("失败", msg)

    def test_readback_mismatch_reports_failure(self):
        """写回后读回 GUID 不一致必须报告失败。"""
        self.active_scheme.side_effect = [
            (self.CURRENT, "平衡"),
            (self.CURRENT, "平衡"),   # 读回没变
        ]
        ok, msg = apply_power_plan(self.TARGET)
        self.assertFalse(ok)
        self.assertIn("校验未通过", msg)

    def test_restore_original_plan(self):
        """恢复为应用前记录的活动计划 GUID。"""
        SnapshotStore.capture(POWER_PROFILE_ID, "电源计划", "power",
                             {"guid": self.CURRENT, "name": "平衡"})
        self.active_scheme.return_value = (self.CURRENT, "平衡")
        ok, msg = restore_power_plan()
        self.assertTrue(ok, msg)
        self.set_active.assert_called_once_with(self.CURRENT)
        self.assertFalse(SnapshotStore.profile_has_pending(POWER_PROFILE_ID))

    def test_restore_without_snapshot_reports(self):
        ok, msg = restore_power_plan()
        self.assertFalse(ok)
        self.assertIn("没有", msg)

    def test_restore_failure_keeps_snapshot(self):
        """原计划不存在 / 写入失败：如实报告且不删除快照。"""
        SnapshotStore.capture(POWER_PROFILE_ID, "电源计划", "power",
                             {"guid": self.CURRENT, "name": "平衡"})
        self.set_active.return_value = (False, "计划不存在或已删除")
        ok, msg = restore_power_plan()
        self.assertFalse(ok)
        self.assertTrue(SnapshotStore.profile_has_pending(POWER_PROFILE_ID))

    def test_scan_is_read_only(self):
        """scan_all 不得触发电源计划写入。"""
        scan_all()
        self.set_active.assert_not_called()


# ══════ W3：requires_restart 字段 + 统一「需重启生效」提示 ══════
class TestRequiresRestart(OptimizeTestBase):
    """ITEMS 增加 requires_restart 字段并统一展示「需重启生效」。

    数据模型默认 False（不谎报任何项需要系统重启）；scan_all 把该字段
    透传到 ScanResult；restart_note 作为单一事实来源对 OptimizeItem /
    ScanResult 都返回正确的「需重启生效」文案或空串。
    """

    def test_optimize_item_class_default_false(self):
        from core.optimize import OptimizeItem
        self.assertFalse(
            OptimizeItem.requires_restart,
            "OptimizeItem 基类必须默认 requires_restart=False",
        )

    def test_every_item_defaults_requires_restart_false(self):
        """除内存完整性（内核隔离变更固有需重启）外，每个优化项默认
        requires_restart=False；内存完整性必须如实标注需重启。"""
        for item in optimize.ITEMS:
            if item.id == "memory_integrity":
                self.assertTrue(
                    item.requires_restart,
                    "内存完整性变更需重启才生效，必须如实标注",
                )
            else:
                self.assertFalse(
                    item.requires_restart,
                    f"{item.id} 不应默认标记需要系统重启",
                )

    def test_scanresult_default_false_and_can_carry_true(self):
        from core.optimize import ScanResult
        off = ScanResult("x", "名", "作", "险", STATE_RECOMMEND, "d", "",
                         True, False, category=CATEGORY_GAME, desc_short="d")
        self.assertFalse(off.requires_restart, "ScanResult 必须默认 False")

        on = ScanResult("y", "名", "作", "险", STATE_RECOMMEND, "d", "",
                       True, False, category=CATEGORY_GAME, desc_short="d",
                       requires_restart=True)
        self.assertTrue(on.requires_restart, "显式 True 必须被保留")

    def test_scan_all_propagates_requires_restart(self):
        """scan_all 必须把 item.requires_restart 透传到 ScanResult"""
        target = optimize.get_item("mouse_accel")
        saved = target.requires_restart
        try:
            target.requires_restart = True
            res = self.scan_by_id()["mouse_accel"]
            self.assertTrue(res.requires_restart)

            target.requires_restart = False
            res = self.scan_by_id()["mouse_accel"]
            self.assertFalse(res.requires_restart)
        finally:
            target.requires_restart = saved

    def test_restart_note_helper_on_item_and_result(self):
        """restart_note 对 OptimizeItem / ScanResult 都返回统一文案，否则空串"""
        target = optimize.get_item("game_mode")
        saved = target.requires_restart
        try:
            target.requires_restart = True
            self.assertEqual(optimize.restart_note(target), optimize.RESTART_NOTE)
            res = self.scan_by_id()["game_mode"]
            self.assertEqual(optimize.restart_note(res), optimize.RESTART_NOTE)
        finally:
            target.requires_restart = saved
        # 默认 False → 空串
        self.assertEqual(optimize.restart_note(target), "")
        # 没有该属性的对象也安全返回空串
        self.assertEqual(optimize.restart_note(object()), "")

    def test_restart_note_constant_text(self):
        self.assertEqual(optimize.RESTART_NOTE, "需重启生效")

    def test_inline_row_shows_restart_note_when_required(self):
        """行内状态（逻辑层）：requires_restart=True 的项在行内出现「需重启生效」标签。

        像素级渲染属 UI 行为，无法在 offscreen 自动验证，单独标 NEEDS_REVIEW；
        本测试验证标签对象确实被创建并带上正确文案。
        """
        from PySide6.QtWidgets import QApplication, QLabel
        from ui.pages.optimize_page import OptimizePage

        target = optimize.get_item("mouse_accel")
        saved = target.requires_restart
        try:
            target.requires_restart = True
            app = QApplication.instance() or QApplication([])
            page = OptimizePage()
            page._scan = scan_all()
            page._render()
            found = False
            for i in range(page.game_list.count()):
                widget = page.game_list.itemWidget(page.game_list.item(i))
                labels = widget.findChildren(QLabel)
                if any(lbl.text() == optimize.RESTART_NOTE for lbl in labels):
                    found = True
                    break
            self.assertTrue(
                found, "requires_restart=True 的项应在行内显示「需重启生效」标签"
            )
        finally:
            target.requires_restart = saved

    def test_confirm_dialog_lists_restart_note_when_required(self):
        """确认弹窗（逻辑层）：所选里若有需重启项，弹窗文本含「需重启生效」。

        真实弹窗观感属 UI 行为，无法在 offscreen 自动验证，单独标 NEEDS_REVIEW；
        本测试验证文案被正确拼进确认文本。
        """
        from PySide6.QtWidgets import QApplication
        from ui.pages.optimize_page import OptimizePage

        target = optimize.get_item("game_mode")
        saved = target.requires_restart
        try:
            target.requires_restart = True
            app = QApplication.instance() or QApplication([])
            page = OptimizePage()
            page._scan = scan_all()
            page._render()
            captured = {}
            page._confirm = lambda title, text, ok_text: captured.update(text=text)
            for res, cb in page._row_checks:
                cb.setChecked(res.item_id == "game_mode")
            page._on_optimize_selected()
            self.assertIn(
                optimize.RESTART_NOTE, captured.get("text", ""),
                "确认弹窗文本应列出需重启生效的项目",
            )
        finally:
            target.requires_restart = saved


# ══════ 预设方案（已删除，仅保留 preview_item 预览断言） ══════
class TestPresets(OptimizeTestBase):
    def test_presets_removed(self):
        """T24 减法：方案预设相关定义已随方案卡一起删除"""
        self.assertFalse(hasattr(optimize, "PRESETS"))
        self.assertFalse(hasattr(optimize, "PRESET_COMPETITIVE"))
        self.assertFalse(hasattr(optimize, "preset_item_ids"))

    def test_preview_item_target_for_recommend(self):
        from core.optimize import ScanResult
        res = ScanResult("mouse_accel", "名", "作", "险", STATE_RECOMMEND,
                         "当前：开", "", True, False,
                         category=CATEGORY_GAME, applies="", desc_short="关闭加速度")
        pv = preview_item(res)
        self.assertEqual(pv["target"], "优化为建议状态")
        self.assertTrue(pv["restore_supported"])
        self.assertEqual(pv["current"], "建议优化")

    def test_preview_item_target_for_optimized_and_unsupported(self):
        from core.optimize import ScanResult
        opt = ScanResult("x", "名", "作", "险", STATE_OPTIMIZED, "d", "",
                         True, False, category=CATEGORY_GAME)
        uns = ScanResult("y", "名", "作", "险", STATE_UNSUPPORTED, "d", "",
                         False, False, category=CATEGORY_GAME)
        self.assertEqual(preview_item(opt)["target"], "已是最佳状态，本次不修改")
        self.assertEqual(preview_item(uns)["target"], "暂不支持，本次不修改")


class TestPlanUIRemoved(OptimizeTestBase):
    """T24 减法：方案卡片 UI 已删除，相关按钮 / 回调不再存在"""
    def _page(self):
        from ui.pages.optimize_page import OptimizePage
        return OptimizePage()

    def test_plan_card_ui_removed(self):
        page = self._page()
        self.assertFalse(hasattr(page, "btn_plan_competitive"))
        self.assertFalse(hasattr(page, "btn_plan_custom"))
        self.assertFalse(hasattr(page, "_on_plan_competitive"))
        self.assertFalse(hasattr(page, "_on_plan_custom"))
        self.assertFalse(hasattr(page, "plan_status_label"))


class TestOptimizePageCopy(OptimizeTestBase):
    """UI 文案简化断言（3.1 / 3.3 / 3.4）：页面 offscreen 可实例化，关键文案已改白话"""

    def _page(self):
        from PySide6.QtWidgets import QApplication
        from ui.pages.optimize_page import OptimizePage
        app = QApplication.instance() or QApplication([])
        return app, OptimizePage()

    def test_page_instantiates_offscreen(self):
        """页面在 offscreen 下能正常实例化，证明本轮接线无悬空引用"""
        _, page = self._page()
        self.assertIsNotNone(page)
        page.deleteLater()

    def test_header_and_copy_are_simplified(self):
        from PySide6.QtWidgets import QLabel
        _, page = self._page()
        texts = [w.text() for w in page.findChildren(QLabel)]
        joined = "\n".join(texts)
        # 新白话副标题已落地
        self.assertIn(
            "只读取设置、不改系统 · 改之前会先记下原样 · 随时能一键还原",
            texts,
        )
        # 旧术语化文案不应再出现
        self.assertNotIn("Windows 游戏体验与性能设置", joined)
        self.assertNotIn("按游戏 EXE 设置高性能 GPU 偏好", joined)
        self.assertNotIn("OEM 电源管理软件", joined)
        page.deleteLater()


# ══════ T29：内存完整性进一键优化（开关项：扫描 / 状态语义 / 批量拒绝） ══════
class TestMemoryIntegrityItem(OptimizeTestBase):
    """内存完整性（内核隔离）开关项。

    安全前提：一律使用 InMemoryBackend / MagicMock 后端，绝不触碰真实
    HKLM、内核隔离或权限探测；批量应用与直接 apply 都不得写入。
    """

    ITEM_ID = "memory_integrity"

    def test_item_registered_as_game_toggle(self):
        item = optimize.get_item(self.ITEM_ID)
        self.assertIsNotNone(item, "memory_integrity 必须已在 ITEMS 中")
        self.assertEqual(item.category, CATEGORY_GAME,
                         "应用户图五要求：放进「游戏优化」列表")
        self.assertTrue(item.toggle, "行内应提供「开关」入口")
        self.assertTrue(item.requires_restart, "内核隔离变更需重启才生效")
        self.assertIsNone(item.snapshot_kind, "安全开关不走快照恢复")
        self.assertTrue(item.applies, "缺少适用条件")
        self.assertTrue(item.risk, "缺少风险说明")

    def test_toggle_flag_defaults_false_elsewhere(self):
        from core.optimize import OptimizeItem
        self.assertFalse(OptimizeItem.toggle, "基类必须默认 toggle=False")
        for item in optimize.ITEMS:
            if item.id != self.ITEM_ID:
                self.assertFalse(item.toggle, f"{item.id} 不应标记为开关项")

    def test_scanresult_toggle_default_false_and_carries_true(self):
        from core.optimize import ScanResult
        off = ScanResult("x", "名", "作", "险", STATE_RECOMMEND, "d", "",
                         True, False, category=CATEGORY_GAME, desc_short="d")
        self.assertFalse(off.toggle, "ScanResult 必须默认 toggle=False")
        on = ScanResult("y", "名", "作", "险", STATE_RECOMMEND, "d", "",
                        True, False, category=CATEGORY_GAME, desc_short="d",
                        toggle=True)
        self.assertTrue(on.toggle, "显式 True 必须被保留")

    def test_scan_all_carries_toggle_and_restart_flags(self):
        res = self.scan_by_id()[self.ITEM_ID]
        self.assertTrue(res.toggle)
        self.assertTrue(res.requires_restart)

    def test_scan_on_is_enabled_not_recommend(self):
        """已开启 = 受保护状态，绝不是「建议优化」：不诱导关闭安全功能。"""
        self.use_mi_backend(current=vbs_status.ST_ON)
        res = self.scan_by_id()[self.ITEM_ID]
        self.assertEqual(res.state, STATE_ENABLED)
        self.assertEqual(res.state_text, "已开启")
        self.assertFalse(res.can_apply)
        self.assertIn("已开启", res.detail)

    def test_scan_off_is_disabled_not_recommend(self):
        """已关闭 = 用户选择状态：不冒充「建议优化」，也不冒充错误。"""
        self.use_mi_backend(current=vbs_status.ST_OFF)
        res = self.scan_by_id()[self.ITEM_ID]
        self.assertEqual(res.state, STATE_DISABLED)
        self.assertEqual(res.state_text, "已关闭")
        self.assertFalse(res.can_apply)
        self.assertIn("已关闭", res.detail)

    def test_scan_not_admin_is_need_action_with_hint(self):
        """非管理员：诚实提示「需先设置 + 需管理员」，不假装可执行。"""
        self.use_mi_backend(current=vbs_status.ST_OFF, admin=False)
        res = self.scan_by_id()[self.ITEM_ID]
        self.assertEqual(res.state, STATE_NEED_ACTION)
        self.assertIn("管理员", res.hint)
        self.assertFalse(res.can_apply)

    def test_scan_policy_locked_is_need_action_with_hint(self):
        """组策略锁定：诚实提示无法通过本软件修改。"""
        self.use_mi_backend(current=vbs_status.ST_OFF, policy_locked=True)
        res = self.scan_by_id()[self.ITEM_ID]
        self.assertEqual(res.state, STATE_NEED_ACTION)
        self.assertIn("组策略", res.hint)
        self.assertFalse(res.can_apply)

    def test_scan_unknown_state_is_error(self):
        backend = MagicMock()
        backend.read_state.return_value = {
            "state": vbs_status.ST_UNKNOWN, "label": "未能确定", "detail": "读不到"}
        backend.is_admin.return_value = True
        backend.policy_locked.return_value = False
        optimize.get_item(self.ITEM_ID).backend = backend
        res = self.scan_by_id()[self.ITEM_ID]
        self.assertEqual(res.state, STATE_ERROR)
        self.assertFalse(res.can_apply)

    def test_scan_unsupported_system_is_unsupported(self):
        backend = MagicMock()
        backend.read_state.return_value = {
            "state": vbs_status.ST_UNSUPPORTED, "label": "当前系统不支持",
            "detail": "需要 Windows 10 1703（内部版本 15063）及以上。"}
        backend.is_admin.return_value = True
        backend.policy_locked.return_value = False
        optimize.get_item(self.ITEM_ID).backend = backend
        res = self.scan_by_id()[self.ITEM_ID]
        self.assertEqual(res.state, STATE_UNSUPPORTED)
        self.assertIn("1703", res.detail)

    def test_scan_is_read_only_no_write(self):
        backend = self.use_mi_backend(current=vbs_status.ST_OFF)
        self.scan_by_id()
        self.assertIsNone(backend.last_write, "扫描不得调用任何写入路径")

    def test_scan_exception_is_error_not_crash(self):
        backend = MagicMock()
        backend.read_state.side_effect = RuntimeError("boom")
        optimize.get_item(self.ITEM_ID).backend = backend
        res = self.scan_by_id()[self.ITEM_ID]
        self.assertEqual(res.state, STATE_ERROR)
        self.assertIn("boom", res.detail)

    def test_batch_apply_skips_and_never_writes(self):
        """「应用所选优化」不代管安全开关：如实跳过且零写入。"""
        backend = self.use_mi_backend(current=vbs_status.ST_OFF)
        result = apply_items([self.ITEM_ID])[0]
        self.assertEqual(result.status, RESULT_SKIP)
        self.assertIn("开关", result.msg)
        self.assertIsNone(backend.last_write)
        self.assertFalse(SnapshotStore.has_pending())

    def test_batch_apply_skips_when_enabled_too(self):
        """已开启时批量应用同样跳过：不把「关闭安全功能」当成一键优化。"""
        backend = self.use_mi_backend(current=vbs_status.ST_ON)
        result = apply_items([self.ITEM_ID])[0]
        self.assertEqual(result.status, RESULT_SKIP)
        self.assertIsNone(backend.last_write)

    def test_direct_apply_refuses_and_points_to_toggle(self):
        """item.apply() 直接调用也绝不默认关闭安全功能，明确指路「开关」。"""
        backend = self.use_mi_backend(current=vbs_status.ST_ON)
        ok, msg = optimize.get_item(self.ITEM_ID).apply()
        self.assertFalse(ok)
        self.assertIn("开关", msg)
        self.assertIsNone(backend.last_write)

    def test_restore_reports_no_snapshot_semantics(self):
        result = restore_items([self.ITEM_ID])[0]
        self.assertEqual(result.status, RESULT_UNSUPPORTED)
        self.assertIn("无需恢复", result.msg)

    def test_preview_for_enabled_and_disabled(self):
        from core.optimize import ScanResult
        on = ScanResult(self.ITEM_ID, "名", "作", "险", STATE_ENABLED, "d", "",
                        False, False, category=CATEGORY_GAME)
        off = ScanResult(self.ITEM_ID, "名", "作", "险", STATE_DISABLED, "d", "",
                         False, False, category=CATEGORY_GAME)
        self.assertEqual(preview_item(on)["target"], "当前已开启，本次不修改")
        self.assertIn("本次不修改", preview_item(off)["target"])

    def test_state_text_and_colors_cover_new_states(self):
        from core.optimize import STATE_TEXT
        from ui.pages.optimize_page import STATE_COLORS
        self.assertEqual(STATE_TEXT[STATE_ENABLED], "已开启")
        self.assertEqual(STATE_TEXT[STATE_DISABLED], "已关闭")
        self.assertIn(STATE_ENABLED, STATE_COLORS)
        self.assertIn(STATE_DISABLED, STATE_COLORS)
        # 关闭不是错误、也不是「已优化」：用中性灰，不误导
        self.assertEqual(STATE_COLORS[STATE_DISABLED],
                         STATE_COLORS[STATE_UNSUPPORTED])
        self.assertEqual(STATE_COLORS[STATE_ENABLED],
                         STATE_COLORS[STATE_OPTIMIZED])


# ══════ T29：内存完整性行内「开关」入口（offscreen UI 接线） ══════
class TestMemoryIntegrityUI(OptimizeTestBase):
    """行内「开关」入口：入口存在 + 正确打开 VBSControlDialog + 选择器路由。

    对话框本身的行为（警告文案 / 执行逻辑）由 tests/test_vbs_control.py 覆盖；
    这里只验证 optimize_page 的接线：不弹出真实模态框（patch 掉），
    不触碰真实系统。
    """

    ITEM_ID = "memory_integrity"

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def _page(self):
        from ui.pages.optimize_page import OptimizePage
        return OptimizePage()

    def _game_ids_in_render_order(self):
        return [it.id for it in optimize.ITEMS if it.category == CATEGORY_GAME]

    def _row_widget(self, page, item_id):
        from PySide6.QtWidgets import QPushButton  # noqa: F401
        ids = [res.item_id for res, _ in page._row_checks]
        idx = ids.index(item_id)
        return page.game_list.itemWidget(page.game_list.item(idx))

    def _row_button_texts(self, row):
        from PySide6.QtWidgets import QPushButton
        return [b.text() for b in row.findChildren(QPushButton)]

    def test_toggle_row_has_switch_entry_and_no_batch_buttons(self):
        """内存完整性行提供「开关」入口，且不提供批量「应用 / 恢复」。"""
        page = self._page()
        page._scan = scan_all()
        page._render()
        row = self._row_widget(page, self.ITEM_ID)
        texts = self._row_button_texts(row)
        self.assertIn("开关", texts, "内存完整性行应提供「开关」入口")
        self.assertIn("说明", texts)
        self.assertNotIn("应用", texts, "安全开关不提供批量「应用」")
        self.assertNotIn("恢复", texts, "安全开关不提供「恢复」")
        # 其他行仍保留 应用 / 恢复
        other = self._row_widget(page, "game_mode")
        other_texts = self._row_button_texts(other)
        self.assertIn("应用", other_texts)
        self.assertIn("恢复", other_texts)

    def test_placeholder_row_also_has_switch_entry(self):
        """未扫描时（占位）也能直接开关：对话框自己会读实时状态。"""
        page = self._page()
        ids = self._game_ids_in_render_order()
        idx = ids.index(self.ITEM_ID)
        row = page.game_list.itemWidget(page.game_list.item(idx))
        texts = self._row_button_texts(row)
        self.assertIn("开关", texts)

    def test_memory_integrity_checkbox_disabled(self):
        """安全开关不参与批量优化：复选框不可勾选。"""
        page = self._page()
        page._scan = scan_all()
        page._render()
        for res, cb in page._row_checks:
            if res.item_id == self.ITEM_ID:
                self.assertFalse(cb.isEnabled(),
                                 "内存完整性不应可被勾选进批量优化")

    def test_open_toggle_constructs_dialog_with_target_and_rescans(self):
        page = self._page()
        with patch("ui.pages.optimize_page.VBSControlDialog") as dlg_cls, \
                patch.object(page, "_on_scan") as scan:
            page._open_memory_integrity_toggle(True)
            dlg_cls.assert_called_once_with(page, target=True)
            dlg_cls.return_value.exec.assert_called_once()
            scan.assert_called_once()

    def test_open_toggle_disable_target(self):
        page = self._page()
        with patch("ui.pages.optimize_page.VBSControlDialog") as dlg_cls, \
                patch.object(page, "_on_scan"):
            page._open_memory_integrity_toggle(False)
            dlg_cls.assert_called_once_with(page, target=False)

    def test_toggle_chooser_routes_to_enable(self):
        page = self._page()
        with patch.object(page, "_open_memory_integrity_toggle") as opener, \
                patch("ui.pages.optimize_page.VBSChoiceDialog") as dlg_cls:
            dlg_cls.return_value.choice.return_value = "on"
            page._on_toggle(self.ITEM_ID)
            opener.assert_called_once_with(True)

    def test_toggle_chooser_routes_to_disable(self):
        page = self._page()
        with patch.object(page, "_open_memory_integrity_toggle") as opener, \
                patch("ui.pages.optimize_page.VBSChoiceDialog") as dlg_cls:
            dlg_cls.return_value.choice.return_value = "off"
            page._on_toggle(self.ITEM_ID)
            opener.assert_called_once_with(False)

    def test_toggle_chooser_cancel_does_nothing(self):
        """取消 = 什么都不做（安全默认）。"""
        page = self._page()
        with patch.object(page, "_open_memory_integrity_toggle") as opener, \
                patch("ui.pages.optimize_page.VBSChoiceDialog") as dlg_cls:
            dlg_cls.return_value.choice.return_value = None
            page._on_toggle(self.ITEM_ID)
            opener.assert_not_called()

    def test_toggle_chooser_is_frameless_not_native_messagebox(self):
        """选择器改用自绘外壳，页面里不再为这个入口构造原生 QMessageBox。"""
        import ast
        from pathlib import Path
        src = (Path(__file__).resolve().parent.parent
               / "ui" / "pages" / "optimize_page.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "_on_toggle")
        calls = [n.func.id for n in ast.walk(fn)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
        self.assertIn("VBSChoiceDialog", calls)
        self.assertNotIn("QMessageBox", calls)


if __name__ == "__main__":
    unittest.main()
