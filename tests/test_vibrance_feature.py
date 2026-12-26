"""数字振动：API / 动作 / 快照 / i18n 测试（全 mock，不真改显示）。"""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import api                       # noqa: E402
from core import i18n                      # noqa: E402
from core import snapshot as snapshot_mod  # noqa: E402


class FakeVib:
    def __init__(self, supported=True, write=True, level=57, set_rc=None):
        self.supported = supported
        self.write_supported = write
        self._level = level
        self.last_error = "" if supported else "未检测到 NVIDIA 显卡"
        self.scale_range = (0, 100)
        self.default_level = 50
        self.set_calls = []
        self._set_rc = set_rc

    def get_level(self):
        return self._level

    def set_level(self, level):
        if self._set_rc:
            from core.vibrance import VibranceError
            raise VibranceError(self._set_rc)
        self._level = max(0, min(100, int(level)))
        self.set_calls.append(self._level)
        return {"ok": True, "level": self._level, "results": {1: 0}}

    def snapshot(self):
        return {"levels": {1: self._level}}

    def restore(self):
        return True


class TestGuard(unittest.TestCase):
    def _without_allow(self):
        import os
        old = os.environ.pop("DONGYU_ALLOW_REAL_VIBRANCE", None)
        self.addCleanup(lambda: os.environ.__setitem__(
            "DONGYU_ALLOW_REAL_VIBRANCE", old) if old else None)
        return old

    def test_real_nvapi_blocked_in_tests(self):
        from core.vibrance import Vibrance, TEST_BLOCK_MSG
        self._without_allow()
        v = Vibrance()
        self.assertFalse(v.supported)
        self.assertEqual(v.last_error, TEST_BLOCK_MSG)

    def test_write_blocked_when_real_dll_loaded(self):
        from core.vibrance import Vibrance, TEST_BLOCK_MSG
        self._without_allow()
        v = object.__new__(Vibrance)
        v.nvapi_path = r"C://Windows//System32//nvapi64.dll"
        v._set_fn = lambda *a: 0
        with self.assertRaises(RuntimeError) as ctx:
            v._write_one(1, 50)
        self.assertEqual(str(ctx.exception), TEST_BLOCK_MSG)


class TestApi(unittest.TestCase):
    def test_probe_shape(self):
        with patch("core.vibrance.probe", return_value={
                "supported": True, "write_supported": True, "level": 57,
                "min": 0, "max": 100, "default": 50, "handles": [1],
                "nvapi_path": "x", "get_id": 1, "set_id": 2, "error": ""}):
            out = api.vibrance_probe()
        self.assertTrue(out["supported"])
        self.assertEqual(out["level"], 57)

    def test_get(self):
        with patch("core.vibrance.Vibrance", lambda: FakeVib(level=57)):
            out = api.vibrance_get()
        self.assertEqual(out["level"], 57)
        self.assertEqual(out["max"], 100)

    def test_get_unsupported(self):
        with patch("core.vibrance.Vibrance", lambda: FakeVib(supported=False)):
            out = api.vibrance_get()
        self.assertIn("error", out)

    def test_set_ok(self):
        vib = FakeVib(level=57)
        with patch("core.vibrance.Vibrance", lambda: vib):
            out = api.vibrance_set(70)
        self.assertEqual(out["level"], 70)
        self.assertEqual(out["requested"], 70)

    def test_set_readonly(self):
        with patch("core.vibrance.Vibrance", lambda: FakeVib(write=False)):
            out = api.vibrance_set(70)
        self.assertIn("write_supported", out["error"])

    def test_set_error_path(self):
        with patch("core.vibrance.Vibrance", lambda: FakeVib(set_rc="写入失败")):
            out = api.vibrance_set(70)
        self.assertEqual(out["error"], "写入失败")

    def test_snapshot_and_restore(self):
        with patch("core.vibrance.Vibrance", lambda: FakeVib(level=57)):
            snap = api.vibrance_snapshot()
        self.assertEqual(snap["snapshot"]["levels"], {1: 57})
        with patch("core.vibrance.Vibrance", lambda: FakeVib(level=57)):
            out = api.vibrance_restore()
        self.assertTrue(out["restored"])


class TestActionTypeListed(unittest.TestCase):
    def test_listed_when_supported(self):
        with patch.object(api, "vibrance_probe", return_value={"supported": True}):
            types = [t["type"] for t in api.list_action_types()]
        self.assertIn("vibrance", types)

    def test_hidden_when_unsupported(self):
        with patch.object(api, "vibrance_probe", return_value={"supported": False}):
            types = [t["type"] for t in api.list_action_types()]
        self.assertNotIn("vibrance", types)


class TestExecutorAction(unittest.TestCase):
    def _exec(self, profile_id="P1"):
        from core.executor import ActionExecutor
        ex = ActionExecutor([], silent=True, profile_name="t")
        ex.profile_id = profile_id
        return ex

    def test_enter_sets_and_captures(self):
        vib = FakeVib(level=57)
        ex = self._exec()
        with patch("core.vibrance.Vibrance", lambda: vib), \
                patch.object(snapshot_mod.SnapshotStore, "capture",
                             return_value=True) as cap:
            ok, msg = ex._do_vibrance({"level": 70})
        self.assertTrue(ok)
        self.assertEqual(vib.set_calls, [70])
        cap.assert_called_once()
        self.assertEqual(cap.call_args[0][2], "vibrance")

    def test_restore_mode(self):
        ex = self._exec()
        with patch("core.vibrance.Vibrance", lambda: FakeVib()), \
                patch.object(snapshot_mod.SnapshotStore, "restore_for_kind",
                             return_value=(True, "ok")) as rst:
            ok, _ = ex._do_vibrance("restore")
        self.assertTrue(ok)
        rst.assert_called_once()

    def test_unsupported(self):
        ex = self._exec()
        with patch("core.vibrance.Vibrance", lambda: FakeVib(supported=False)):
            ok, msg = ex._do_vibrance({"level": 70})
        self.assertFalse(ok)
        self.assertIn("不可用", msg)

    def test_readonly(self):
        ex = self._exec()
        with patch("core.vibrance.Vibrance", lambda: FakeVib(write=False)):
            ok, msg = ex._do_vibrance(70)
        self.assertFalse(ok)
        self.assertIn("写接口", msg)

    def test_bad_param(self):
        ex = self._exec()
        with patch("core.vibrance.Vibrance", lambda: FakeVib()):
            ok, msg = ex._do_vibrance("abc")
        self.assertFalse(ok)
        self.assertIn("参数", msg)


class TestSnapshotKind(unittest.TestCase):
    def test_kind_registered(self):
        self.assertIn("vibrance", snapshot_mod.KIND_NAMES)

    def test_capture_and_restore_for_kind(self):
        snapshot_mod.SnapshotStore.init(path_override=None)
        snapshot_mod.SnapshotStore.capture("P1", "档案", "vibrance", {"level": 57})
        applied = []
        with patch.object(snapshot_mod, "_apply",
                          side_effect=lambda k, b: (applied.append((k, b)) or (True, "ok"))), \
                patch.object(snapshot_mod.SnapshotStore, "_persist", return_value=True):
            ok, _ = snapshot_mod.SnapshotStore.restore_for_kind("P1", "vibrance")
        self.assertTrue(ok)
        self.assertEqual(applied[0], ("vibrance", {"level": 57}))
        self.assertFalse(snapshot_mod.SnapshotStore.profile_has_pending("P1"))


class TestI18n(unittest.TestCase):
    KEYS = ("act.type.vibrance.name", "act.type.vibrance.hint",
            "tools.vibrance.title", "tools.vibrance.apply",
            "tools.vibrance.reset", "tools.vibrance.readonly",
            "tools.card.vibrance", "tools.detail.vibrance",
            "vibrance.pending")

    def test_zh_matches_action_types(self):
        i18n.set_language("zh")
        from core.profile import ACTION_TYPES
        name = [t["name"] for t in ACTION_TYPES if t["type"] == "vibrance"][0]
        self.assertEqual(i18n._("act.type.vibrance.name"), name)

    def test_en_has_no_chinese(self):
        i18n.set_language("en")
        try:
            for key in self.KEYS:
                text = i18n._(key)
                self.assertFalse(
                    any("\u4e00" <= ch <= "\u9fff" for ch in text),
                    f"{key} 英文里还有中文：{text}")
        finally:
            i18n.set_language("zh")


if __name__ == "__main__":
    unittest.main()
