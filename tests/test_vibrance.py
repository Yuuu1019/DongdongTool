"""数字震动：全 mock 单测，不真调 NVAPI、不真改显示。

契约（第 165 轮）：
- Get 用 0x0E45002D（新）→ 0x0E1C2183（旧）回退，必须「非空且 rc=0」才采用
- Set 用 0x4A82C2B1（新）→ 0x4A82C58E（旧）
- 结构 5 × NvU32，version 固定 0x00010014
- 写后必须复读，不一致报错
- 夹紧到 [min, max]
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 本文件全部用例都 patch 了 _load_nvapi，不会加载真 DLL；
# 放行只是为了让「守卫」不误伤这些纯 mock 用例。
os.environ.setdefault("DONGYU_ALLOW_REAL_VIBRANCE", "1")


def tearDownModule():
    """★ 必须清掉：否则后面的工具页用例会带着这个开关去加载真 NVAPI。"""
    os.environ.pop("DONGYU_ALLOW_REAL_VIBRANCE", None)

from core import vibrance                            # noqa: E402
from core.vibrance import Vibrance, VibranceError     # noqa: E402

H1 = 0xDE000001
H2 = 0xDE000002

GET_NEW, GET_OLD = 0x0E45002D, 0x0E1C2183
SET_NEW, SET_OLD = 0x4A82C2B1, 0x4A82C58E


def build(handles=(H1,), level=57, get_new_rc=0, get_old_rc=0,
          with_new_get=True, with_old_get=True,
          with_new_set=True, with_old_set=False,
          set_rc=0, init_rc=0):
    calls = []
    state = {"level": level}

    class FakeDll:
        pass

    def enum_fn(idx, out):
        calls.append(("enum", idx))
        if idx < len(handles):
            out._obj.value = handles[idx]
            return 0
        return vibrance.NVAPI_END_ENUMERATION

    def make_get(tag, rc):
        def fn(handle, output_id, ptr):
            calls.append((tag, handle, output_id, ptr._obj.version))
            if rc != 0:
                return rc
            ptr._obj.currentLevel = state["level"]
            ptr._obj.minLevel = 0
            ptr._obj.maxLevel = 100
            ptr._obj.defaultLevel = 50
            return 0
        return fn

    def set_fn(handle, output_id, ptr):
        calls.append(("set", handle, output_id, ptr._obj.version, ptr._obj.currentLevel))
        if set_rc != 0:
            return set_rc
        state["level"] = ptr._obj.currentLevel
        return 0

    fns = {
        vibrance.INIT_ID: (lambda: init_rc),
        GET_NEW: make_get("get_new", get_new_rc) if with_new_get else None,
        GET_OLD: make_get("get_old", get_old_rc) if with_old_get else None,
        SET_NEW: set_fn if with_new_set else None,
        SET_OLD: set_fn if with_old_set else None,
    }

    def fake_query(fid):
        if fid == vibrance.INIT_ID:
            return fns[vibrance.INIT_ID]        # 可调用对象，_detect 会直接用
        return 1 if fns.get(fid) is not None else None

    def fake_fn(query, fid, *argtypes):
        if fid == vibrance.ENUM_DISPLAY_ID:
            return enum_fn
        return fns.get(fid)

    with patch.dict("os.environ", {"DONGYU_ALLOW_REAL_VIBRANCE": "1"}), \
            patch.object(vibrance, "_load_nvapi",
                         return_value=(FakeDll(), fake_query, "nvapi64.dll")), \
            patch.object(vibrance.Vibrance, "_fn", staticmethod(fake_fn)), \
            patch.object(vibrance, "_loaded_path",
                         return_value=r"C:\Windows\System32\nvapi64.dll"):
        # init 指针：_detect 会 query(INIT_ID) 然后 cast，给个可调用对象
        with patch.object(vibrance, "INIT_ID", vibrance.INIT_ID):
            v = Vibrance()
    return v, calls, state


class TestDetection(unittest.TestCase):
    def test_no_dll(self):
        with patch.object(vibrance, "_load_nvapi", return_value=(None, None, "")):
            v = Vibrance()
        self.assertFalse(v.supported)
        self.assertIn("nvapi64.dll", v.last_error)

    def test_no_handles(self):
        v, _, _ = build(handles=())
        self.assertFalse(v.supported)
        self.assertIn("未枚举到显示句柄", v.last_error)

    def test_uses_new_get_id(self):
        v, calls, _ = build(level=57)
        self.assertTrue(v.supported)
        self.assertEqual(v.get_id, GET_NEW)
        self.assertEqual(v.get_level(), 57)
        self.assertFalse([c for c in calls if c[0] == "get_old"],
                         "新 ID 能用就不该回退旧 ID")

    def test_falls_back_when_new_missing(self):
        v, calls, _ = build(with_new_get=False)
        self.assertTrue(v.supported)
        self.assertEqual(v.get_id, GET_OLD)

    def test_falls_back_when_new_returns_error(self):
        v, calls, _ = build(get_new_rc=-9)
        self.assertTrue(v.supported)
        self.assertEqual(v.get_id, GET_OLD)

    def test_both_get_fail(self):
        v, _, _ = build(get_new_rc=-9, get_old_rc=-9)
        self.assertFalse(v.supported)
        self.assertIn("GetDVCInfoEx 全部失败", v.last_error)

    def test_set_prefers_new_id(self):
        v, _, _ = build()
        self.assertTrue(v.write_supported)
        self.assertEqual(v.set_id, SET_NEW)

    def test_set_falls_back_to_old(self):
        v, _, _ = build(with_new_set=False, with_old_set=True)
        self.assertTrue(v.write_supported)
        self.assertEqual(v.set_id, SET_OLD)

    def test_no_set_pointer(self):
        v, _, _ = build(with_new_set=False, with_old_set=False)
        self.assertTrue(v.supported)
        self.assertFalse(v.write_supported)


class TestContract(unittest.TestCase):
    def test_version_is_0x10014(self):
        v, calls, _ = build(level=57)
        v.get_level()
        versions = [c[3] for c in calls if c[0].startswith("get")]
        self.assertTrue(versions)
        self.assertTrue(all(x == 0x00010014 for x in versions), versions)

    def test_set_call_shape(self):
        v, calls, _ = build(level=57)
        v.set_level(51)
        setcalls = [c for c in calls if c[0] == "set"]
        self.assertEqual(len(setcalls), 1)
        _tag, handle, output_id, version, level = setcalls[0]
        self.assertEqual(handle, H1)
        self.assertEqual(output_id, 0)
        self.assertEqual(version, 0x00010014)
        self.assertEqual(level, 51)

    def test_range_and_default_from_driver(self):
        v, _, _ = build()
        self.assertEqual(v.scale_range, (0, 100))
        self.assertEqual(v.default_level, 50)


class TestWrite(unittest.TestCase):
    def test_write_then_readback(self):
        v, _, state = build(level=57)
        out = v.set_level(51)
        self.assertTrue(out["ok"])
        self.assertEqual(state["level"], 51)
        self.assertEqual(v.get_level(), 51)

    def test_readback_mismatch_raises(self):
        v, _, _ = build(level=57)

        class Stuck:
            version = 0
            currentLevel = 999
            minLevel = 0
            maxLevel = 100
            defaultLevel = 50

        v._read = lambda h: Stuck()
        with self.assertRaises(VibranceError) as ctx:
            v.set_level(51)
        self.assertIn("写后复读不一致", str(ctx.exception))

    def test_set_rc_error(self):
        v, _, _ = build(set_rc=-5)
        with self.assertRaises(VibranceError) as ctx:
            v.set_level(51)
        self.assertIn("SetDVCLevelEx 失败", str(ctx.exception))

    def test_clamp_bounds(self):
        v, calls, _ = build(level=57)
        v.set_level(500)
        self.assertEqual([c for c in calls if c[0] == "set"][-1][4], 100)
        v.set_level(-20)
        self.assertEqual([c for c in calls if c[0] == "set"][-1][4], 0)

    def test_multi_handle_writes_all(self):
        v, calls, _ = build(handles=(H1, H2), level=57)
        v.set_level(51)
        handles = [c[1] for c in calls if c[0] == "set"]
        self.assertEqual(set(handles), {H1, H2})

    def test_no_write_raises(self):
        v, _, _ = build(with_new_set=False, with_old_set=False)
        with self.assertRaises(VibranceError):
            v.set_level(51)


class TestSnapshot(unittest.TestCase):
    def test_snapshot_restore(self):
        v, _, state = build(level=57)
        snap = v.snapshot()
        self.assertEqual(snap["levels"], {H1: 57})
        v.set_level(51)
        self.assertEqual(state["level"], 51)
        self.assertTrue(v.restore())
        self.assertEqual(state["level"], 57)

    def test_restore_without_snapshot(self):
        v, _, _ = build()
        self.assertFalse(v.restore())


class TestProbeShape(unittest.TestCase):
    def test_probe_fields(self):
        v, _, _ = build(level=57)
        keys = {"supported", "write_supported", "level", "min", "max",
                "default", "handles", "nvapi_path", "get_id", "set_id", "error"}
        with patch.object(vibrance, "Vibrance", lambda: v):
            out = vibrance.probe()
        self.assertTrue(keys.issubset(set(out)), set(out))
        self.assertEqual(v.get_id, GET_NEW)
        self.assertEqual(v.set_id, SET_NEW)
        self.assertEqual(v.get_level(), 57)

    def test_env_switch(self):
        with patch.dict("os.environ", {"DONGYU_DISABLE_VIBRANCE": "1"}):
            v = Vibrance()
        self.assertFalse(v.supported)


if __name__ == "__main__":
    unittest.main()
