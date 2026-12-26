"""第 60 轮：一键优化「内核隔离 / 游戏模式按配置自行决定」回归测试。

用户要求：
1. 扫描后只报状态、不自动选中这两项（视电脑配置而定，由用户决定）；
2. 详细写清什么电脑 / 什么配置建议开、什么建议关；
3. 内核隔离要给出「游戏机建议关闭」的明确倾向。

这里锁住三件事：auto_select 与 can_apply 解耦、advice 内容不空壳、
长建议用可停留的详情对话框完整展示（不再塞 4 秒 Toast）。

全程 offscreen + mock，不读真实注册表、不碰显示器、不改内核隔离。
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from core import optimize  # noqa: E402
from core.i18n import reset_for_test, set_language  # noqa: E402
from ui.dialogs.optimize_info_dialog import OptimizeInfoDialog  # noqa: E402
import ui.pages.optimize_page as op_mod  # noqa: E402

DECIDE_IDS = ("game_mode", "memory_integrity")


def _res(item_id, state, user_decide=True, advice=None, toggle=False):
    """构造一个只用于界面渲染的 ScanResult，不触发任何真实扫描。"""
    return optimize.ScanResult(
        item_id, "测试项", "作用说明", "风险说明", state,
        "当前：已关闭 · 开 / 关请点「说明」对照配置",
        hint="提示文本", applies="Win10/11",
        category=optimize.CATEGORY_GAME,
        restore_supported=(item_id == "game_mode"),
        user_decide=user_decide, advice=advice, toggle=toggle,
    )


class TestAutoSelectDecoupled(unittest.TestCase):
    """扫描后不自动勾，但用户手动勾了仍可应用 / 恢复。"""

    def test_only_two_items_are_user_decide(self):
        for item in optimize.ITEMS:
            expected = item.id in DECIDE_IDS
            self.assertEqual(item.user_decide, expected, item.id)
            self.assertEqual(bool(item.advice), expected, item.id)

    def test_auto_select_false_while_can_apply_stays_true(self):
        normal = optimize.ScanResult(
            "x", "n", "d", "r", optimize.STATE_RECOMMEND, "det")
        decide = optimize.ScanResult(
            "x", "n", "d", "r", optimize.STATE_RECOMMEND, "det",
            user_decide=True)
        self.assertTrue(normal.can_apply)
        self.assertTrue(normal.auto_select)
        self.assertTrue(decide.can_apply, "手动勾选后仍必须能应用")
        self.assertFalse(decide.auto_select, "扫描后绝不自动勾上")

    def test_non_recommend_states_never_auto_select(self):
        for st in (optimize.STATE_OPTIMIZED, optimize.STATE_ENABLED,
                   optimize.STATE_DISABLED, optimize.STATE_NEED_ACTION,
                   optimize.STATE_ERROR, optimize.STATE_UNSUPPORTED):
            r = optimize.ScanResult(
                "x", "n", "d", "r", st, "det", user_decide=True)
            self.assertFalse(r.auto_select, st)

    def test_scan_all_carries_user_decide_and_advice(self):
        """scan_all 必须把标志和建议一起带到 ScanResult，界面才读得到。"""
        item = optimize.GameModeItem()
        with patch.object(optimize, "ITEMS", [item]), \
             patch("core.optimize.win_settings.read_value",
                   return_value={"exists": False, "value": None}), \
             patch("core.optimize.SnapshotStore.profile_has_pending",
                   return_value=False):
            res = optimize.scan_all()[0]
        self.assertEqual(res.item_id, "game_mode")
        self.assertTrue(res.user_decide)
        self.assertTrue(res.can_apply)
        self.assertFalse(res.auto_select)
        self.assertIs(res.advice, optimize.GAME_MODE_ADVICE)


class TestAdviceContent(unittest.TestCase):
    """建议必须落到具体配置上，不许交「应当视情况而定」这类空壳。"""

    def test_advice_schema_complete(self):
        for name in ("GAME_MODE_ADVICE", "MEMORY_INTEGRITY_ADVICE"):
            adv = getattr(optimize, name)
            for key in ("principle", "on", "off", "default", "requirement"):
                self.assertIn(key, adv, f"{name}.{key}")
                self.assertTrue(adv[key], f"{name}.{key} 不能为空")
            self.assertGreaterEqual(len(adv["on"]), 4, name)
            self.assertGreaterEqual(len(adv["off"]), 4, name)
            for side in ("on", "off"):
                for line in adv[side]:
                    self.assertGreaterEqual(len(line), 14,
                                           f"{name}.{side} 条目过于笼统：{line}")

    def test_memory_integrity_has_explicit_disable_bias(self):
        """用户明确要求：以游戏为主的机器默认建议关闭。"""
        adv = optimize.MEMORY_INTEGRITY_ADVICE
        self.assertIn("建议关闭", adv["default"])
        self.assertIn("游戏", adv["default"])
        self.assertIn("不会自动勾选", adv["default"])
        off = "\n".join(adv["off"])
        for keyword in ("8GB", "VirtualBox", "驱动", "帧率"):
            self.assertIn(keyword, off, f"建议关闭缺少具体配置：{keyword}")

    def test_memory_integrity_enable_cases_are_specific(self):
        on = "\n".join(optimize.MEMORY_INTEGRITY_ADVICE["on"])
        for keyword in ("16GB", "网银", "Wi-Fi", "Credential Guard"):
            self.assertIn(keyword, on, f"建议开启缺少具体配置：{keyword}")

    def test_game_mode_covers_both_directions(self):
        adv = optimize.GAME_MODE_ADVICE
        off = "\n".join(adv["off"])
        for keyword in ("竞技", "OBS", "覆盖层", "8C"):
            self.assertIn(keyword, off, f"建议关闭缺少具体配置：{keyword}")
        on = "\n".join(adv["on"])
        for keyword in ("4C", "3A", "Game Bar"):
            self.assertIn(keyword, on, f"建议开启缺少具体配置：{keyword}")
        self.assertIn("不会自动勾选", adv["default"])

    def test_scan_detail_no_longer_says_fixed_recommendation(self):
        """游戏模式扫描详情只报状态，不再写死「→ 建议开启」。"""
        item = optimize.GameModeItem()
        cases = (
            ({"exists": False, "value": None}, "未设置"),
            ({"exists": True, "value": 0}, "已关闭"),
            ({"exists": True, "value": 1}, "已开启"),
        )
        for spec, must_contain in cases:
            with patch("core.optimize.win_settings.read_value",
                       return_value=spec):
                state, detail, _hint = item.scan()
            self.assertIn(state, (optimize.STATE_RECOMMEND,
                                  optimize.STATE_OPTIMIZED))
            self.assertIn(must_contain, detail, str(spec))
            self.assertNotIn("建议开启", detail)
            self.assertIn("对照配置", detail)


class TestOptimizePageRendering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        reset_for_test()
        set_language("zh")

    def tearDown(self):
        reset_for_test()

    def _page(self, results):
        page = op_mod.OptimizePage()
        page._scan = results
        page._render()
        return page

    def test_scan_does_not_auto_check_the_two_items(self):
        page = self._page([
            _res("mouse_accel", optimize.STATE_RECOMMEND,
                 user_decide=False),
            _res("game_mode", optimize.STATE_RECOMMEND,
                 advice=optimize.GAME_MODE_ADVICE),
            _res("memory_integrity", optimize.STATE_ENABLED,
                 advice=optimize.MEMORY_INTEGRITY_ADVICE, toggle=True),
        ])
        checked = page._checked_ids()
        self.assertIn("mouse_accel", checked, "普通建议项仍应默认勾选")
        for iid in DECIDE_IDS:
            self.assertNotIn(iid, checked, f"{iid} 扫描后不得自动勾选")

    def test_decide_checkbox_still_usable_for_manual_choice(self):
        """游戏模式复选框可用（只是不默认勾），由用户自己决定。"""
        page = self._page([
            _res("game_mode", optimize.STATE_RECOMMEND,
                 advice=optimize.GAME_MODE_ADVICE),
        ])
        cb = dict((r.item_id, c) for r, c in page._row_checks)["game_mode"]
        self.assertTrue(cb.isEnabled())
        self.assertFalse(cb.isChecked())
        cb.setChecked(True)
        self.assertEqual(page._checked_ids(), ["game_mode"])

    def test_state_column_says_your_call_not_recommend(self):
        page = self._page([
            _res("mouse_accel", optimize.STATE_RECOMMEND,
                 user_decide=False),
            _res("game_mode", optimize.STATE_RECOMMEND,
                 advice=optimize.GAME_MODE_ADVICE),
            _res("memory_integrity", optimize.STATE_ENABLED,
                 advice=optimize.MEMORY_INTEGRITY_ADVICE, toggle=True),
        ])
        texts = []
        for i in range(page.game_list.count()):
            w = page.game_list.itemWidget(page.game_list.item(i))
            if w is not None:
                texts.extend(l.text() for l in w.findChildren(QLabel))
        self.assertIn("自行决定", texts)
        self.assertIn("建议优化", texts)
        # 内核隔离仍显示当前实际状态，不把「已开启」吞掉
        self.assertIn("已开启", texts)

    def test_recommend_count_ignores_decide_items(self):
        """状态栏「N 项建议优化」必须与实际默认勾选数一致。"""
        page = self._page([
            _res("mouse_accel", optimize.STATE_RECOMMEND,
                 user_decide=False),
            _res("game_mode", optimize.STATE_RECOMMEND,
                 advice=optimize.GAME_MODE_ADVICE),
        ])
        page._on_scan_finished(page._scan)
        self.assertIn("1 项建议优化", page.status_label.text())

    def test_info_button_opens_stayable_dialog_not_toast(self):
        page = self._page([
            _res("game_mode", optimize.STATE_RECOMMEND,
                 advice=optimize.GAME_MODE_ADVICE),
        ])
        res = page._scan[0]
        with patch.object(op_mod, "OptimizeInfoDialog") as dlg, \
             patch.object(op_mod, "notify_info") as toast:
            page._show_item_info(res)
        dlg.assert_called_once()
        dlg.return_value.exec.assert_called_once()
        toast.assert_not_called()


class TestOptimizeInfoDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        reset_for_test()
        set_language("zh")

    def tearDown(self):
        reset_for_test()

    def _dialog(self, item_id, advice):
        res = _res(item_id, optimize.STATE_RECOMMEND, advice=advice)
        dlg = OptimizeInfoDialog(None, res, "可恢复")
        dlg.show()
        self._app.processEvents()
        return dlg

    def _all_texts(self, dlg):
        return "\n".join(l.text() for l in dlg.findChildren(QLabel))

    def test_all_advice_lines_rendered_without_truncation(self):
        for item_id, adv in (("game_mode", optimize.GAME_MODE_ADVICE),
                             ("memory_integrity",
                              optimize.MEMORY_INTEGRITY_ADVICE)):
            dlg = self._dialog(item_id, adv)
            text = self._all_texts(dlg)
            for line in adv["on"] + adv["off"]:
                self.assertIn(line, text, f"{item_id} 建议被裁切：{line[:20]}")
            for key in ("principle", "default", "requirement"):
                self.assertIn(adv[key], text, f"{item_id}.{key} 未显示")
            self.assertIn("建议开启", text)
            self.assertIn("建议关闭", text)
            self.assertIn("默认倾向", text)
            dlg.close()

    def test_basic_info_rows_present(self):
        dlg = self._dialog("game_mode", optimize.GAME_MODE_ADVICE)
        text = self._all_texts(dlg)
        for prefix in ("作用：", "适用：", "当前状态：", "提示：",
                       "风险：", "恢复："):
            self.assertIn(prefix, text, prefix)
        self.assertIn("可恢复", text)
        dlg.close()

    def test_item_without_advice_uses_fallback(self):
        dlg = self._dialog("mouse_accel", None)
        text = self._all_texts(dlg)
        self.assertIn("该项有统一的推荐做法", text)
        self.assertNotIn("建议开启", text)
        dlg.close()

    def test_language_switch_retranslates_labels_only(self):
        """core 中文建议不翻译（既有边界），界面标签必须跟着切。"""
        dlg = self._dialog("memory_integrity",
                           optimize.MEMORY_INTEGRITY_ADVICE)
        self.assertIn("建议关闭", self._all_texts(dlg))
        set_language("en")
        text = self._all_texts(dlg)
        self.assertIn("Disable when", text)
        self.assertIn("Default", text)
        self.assertIn("What it does", text)
        # core 数据保持中文，不出现「半翻译」的英文建议正文
        self.assertIn("纯游戏机", text)
        dlg.close()


if __name__ == "__main__":
    unittest.main()
