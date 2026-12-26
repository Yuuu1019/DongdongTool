"""
Game DVR 组策略只读检测 —— 单元测试

全程 mock 注册表访问（依赖注入 reg 对象），绝不真实读取或写入本机 HKLM。
重点验证：
  1. 只读检测各分支（未配置 / 允许 / 受限 / 不确定）
  2. 受限时返回非空且可断言的提示文案「已被组策略限制」
  3. 模块绝不暴露任何写入能力（写 HKLM 护栏）
"""

import inspect
import unittest

from core import dvr_policy as dp


class _FakeKey:
    """模拟 winreg 键句柄：支持 `with` 上下文管理器与 QueryValueEx。"""

    def __init__(self, values):
        self._values = values or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeReg:
    """模拟 winreg 模块，仅实现本模块用到的接口。"""

    HKEY_LOCAL_MACHINE = "HKLM"
    KEY_READ = 0x20019

    def __init__(self, *, path_exists=True, value=None, missing_value=False,
                 open_error=None, query_error=None):
        self._path_exists = path_exists
        self._values = None if missing_value else {dp.POLICY_VALUE: value}
        self._open_error = open_error
        self._query_error = query_error

    def OpenKey(self, hive, path, reserved=0, access=0):
        if self._open_error is not None:
            raise self._open_error
        if not self._path_exists:
            raise FileNotFoundError("policy key not found")
        return _FakeKey(self._values)

    def QueryValueEx(self, key, name):
        if self._query_error is not None:
            raise self._query_error
        if name not in key._values:
            raise FileNotFoundError("policy value not found")
        return key._values[name], 4  # 4 == REG_DWORD


class TestReadPolicyStates(unittest.TestCase):
    def test_policy_key_absent_is_allowed(self):
        reg = _FakeReg(path_exists=False)
        res = dp.read_gamedvr_policy(reg)
        self.assertEqual(res["state"], dp.ST_ALLOWED)
        self.assertEqual(res["message"], "")
        self.assertFalse(dp.is_restricted(res))

    def test_policy_value_absent_is_allowed(self):
        reg = _FakeReg(path_exists=True, missing_value=True)
        res = dp.read_gamedvr_policy(reg)
        self.assertEqual(res["state"], dp.ST_ALLOWED)
        self.assertEqual(res["message"], "")
        self.assertFalse(dp.is_restricted(res))

    def test_policy_value_one_is_allowed(self):
        reg = _FakeReg(value=1)
        res = dp.read_gamedvr_policy(reg)
        self.assertEqual(res["state"], dp.ST_ALLOWED)
        self.assertEqual(res["message"], "")
        self.assertFalse(dp.is_restricted(res))

    def test_policy_value_zero_is_restricted(self):
        reg = _FakeReg(value=0)
        res = dp.read_gamedvr_policy(reg)
        self.assertEqual(res["state"], dp.ST_RESTRICTED)
        self.assertTrue(dp.is_restricted(res))
        self.assertIn("已被组策略限制", res["message"])
        # 提示文案必须给出官方解除路径，而非只说「不行」
        self.assertIn("gpedit.msc", res["message"])

    def test_policy_value_non_int_is_unknown(self):
        reg = _FakeReg(value="0")  # 字符串，非预期类型
        res = dp.read_gamedvr_policy(reg)
        self.assertEqual(res["state"], dp.ST_UNKNOWN)
        self.assertEqual(res["message"], "")
        self.assertFalse(dp.is_restricted(res))

    def test_permission_error_is_unknown_not_restricted(self):
        # 读不到策略时保守处理：不误判为限制
        reg = _FakeReg(open_error=PermissionError("access denied"))
        res = dp.read_gamedvr_policy(reg)
        self.assertEqual(res["state"], dp.ST_UNKNOWN)
        self.assertFalse(dp.is_restricted(res))

    def test_os_error_is_unknown(self):
        reg = _FakeReg(open_error=OSError("locked"))
        res = dp.read_gamedvr_policy(reg)
        self.assertEqual(res["state"], dp.ST_UNKNOWN)

    def test_query_permission_error_is_unknown(self):
        reg = _FakeReg(query_error=PermissionError("denied"))
        res = dp.read_gamedvr_policy(reg)
        self.assertEqual(res["state"], dp.ST_UNKNOWN)

    def test_query_generic_exception_is_unknown(self):
        reg = _FakeReg(query_error=RuntimeError("boom"))
        res = dp.read_gamedvr_policy(reg)
        self.assertEqual(res["state"], dp.ST_UNKNOWN)


class TestRestrictionMessage(unittest.TestCase):
    def test_message_constant_assertable(self):
        # 界面提示文案必须可断言（验收要求）
        self.assertIn("已被组策略限制", dp.RESTRICTION_MESSAGE)

    def test_restriction_message_function(self):
        self.assertEqual(dp.restriction_message(), dp.RESTRICTION_MESSAGE)

    def test_result_shape(self):
        res = dp.read_gamedvr_policy(_FakeReg(value=0))
        self.assertIn("state", res)
        self.assertIn("label", res)
        self.assertIn("message", res)
        self.assertEqual(res["label"], dp.STATE_LABELS[dp.ST_RESTRICTED])


class TestNoWriteCapability(unittest.TestCase):
    def test_has_write_capability_false(self):
        self.assertFalse(dp.has_write_capability())

    def test_source_has_no_winreg_writes(self):
        source = inspect.getsource(dp)
        banned = ("SetValue", "CreateKey", "DeleteKey", "SetValueEx",
                  "KEY_WRITE", "KEY_SET_VALUE", "KEY_CREATE_SUB_KEY")
        for token in banned:
            self.assertNotIn(token, source,
                             f"模块不应包含写入标记 {token}")


if __name__ == "__main__":
    unittest.main()
