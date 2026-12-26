"""
电源计划原生读取（core/power_native.py）的离线测试。

全程替换 `power_native._api()` 的返回值，**不会真的加载 PowrProf，
不会读取或修改任何电源计划**。
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import power_native  # noqa: E402


GUID_TEXT = "381b4222-f694-41f0-9685-ff5bb260df2e"


class FakeApi:
    """假的 PowrProf 适配层"""

    def __init__(self, guid=GUID_TEXT, name="平衡", guid_exc=None, name_exc=None):
        self.guid = guid
        self.name = name
        self.guid_exc = guid_exc
        self.name_exc = name_exc
        self.name_calls = []

    def get_active_guid(self):
        if self.guid_exc is not None:
            raise self.guid_exc
        return self.guid

    def read_friendly_name(self, guid_text):
        self.name_calls.append(guid_text)
        if self.name_exc is not None:
            raise self.name_exc
        return self.name


class TestGuidConversion(unittest.TestCase):
    def test_text_roundtrip(self):
        g = power_native.guid_from_text(GUID_TEXT)
        self.assertIsNotNone(g)
        self.assertEqual(g.to_text(), GUID_TEXT)

    def test_malformed_guid_rejected(self):
        for bad in ("", "not-a-guid", "381b4222-f694-41f0-9685", None):
            with self.subTest(bad=bad):
                self.assertIsNone(power_native.guid_from_text(bad))


class TestActiveScheme(unittest.TestCase):
    def test_returns_guid(self):
        with patch.object(power_native, "_api", return_value=FakeApi()):
            self.assertEqual(power_native.get_active_scheme_guid(), GUID_TEXT)

    def test_failure_returns_none_not_default(self):
        """读取不到必须返回 None，不能伪装成「平衡」这类默认值。"""
        with patch.object(power_native, "_api", return_value=FakeApi(guid=None)):
            self.assertIsNone(power_native.get_active_scheme_guid())

    def test_api_unavailable_returns_none(self):
        with patch.object(power_native, "_api", return_value=None):
            self.assertIsNone(power_native.get_active_scheme_guid())
            self.assertFalse(power_native.available())

    def test_exception_in_api_returns_none(self):
        api = FakeApi(guid_exc=OSError("PowrProf 不可用"))
        with patch.object(power_native, "_api", return_value=api):
            self.assertIsNone(power_native.get_active_scheme_guid())


class TestFriendlyName(unittest.TestCase):
    def test_reads_localized_name(self):
        api = FakeApi(name="平衡")
        with patch.object(power_native, "_api", return_value=api):
            self.assertEqual(power_native.get_friendly_name(GUID_TEXT), "平衡")
        self.assertEqual(api.name_calls, [GUID_TEXT])

    def test_error_returns_none(self):
        with patch.object(power_native, "_api", return_value=FakeApi(name_exc=OSError())):
            self.assertIsNone(power_native.get_friendly_name(GUID_TEXT))

    def test_empty_name_returns_none(self):
        with patch.object(power_native, "_api", return_value=FakeApi(name="")):
            self.assertIsNone(power_native.get_friendly_name(GUID_TEXT))


class TestNoRealSystemCalls(unittest.TestCase):
    def test_import_does_not_touch_powrprof(self):
        """导入模块本身不得加载 DLL（懒加载，避免无谓开销与启动失败）。

        用独立模块实例断言，避免受其它用例是否已触发过加载的影响。
        """
        import importlib.util

        path = Path(power_native.__file__)
        spec = importlib.util.spec_from_file_location("power_native_fresh", path)
        fresh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fresh)
        self.assertIsNone(fresh._API)
        self.assertIsNone(fresh._API_LOAD_ERROR)


class TestWinSettingsIntegration(unittest.TestCase):
    """win_settings.get_active_power_scheme：文本解析优先，原生接口兜底。"""

    def setUp(self):
        from core import win_settings
        self.ws = win_settings

    def test_text_parse_is_preferred(self):
        with patch.object(self.ws, "_parse_schemes",
                          return_value=[(GUID_TEXT, "平衡")]), \
             patch.object(self.ws, "list_power_schemes",
                          return_value=[(GUID_TEXT, "平衡")]), \
             patch.object(self.ws.power_native, "get_active_scheme_guid") as native:
            guid, name = self.ws.get_active_power_scheme()
        self.assertEqual((guid, name), (GUID_TEXT, "平衡"))
        native.assert_not_called()

    def test_native_used_when_text_unparsable(self):
        """★ 文本解析看不懂输出时，必须靠原生接口兜底，而不是返回 (None, None)。"""
        with patch.object(self.ws, "_parse_schemes", return_value=[]), \
             patch.object(self.ws.power_native, "get_active_scheme_guid",
                          return_value=GUID_TEXT.upper()), \
             patch.object(self.ws, "list_power_schemes",
                          return_value=[(GUID_TEXT, "平衡")]):
            guid, name = self.ws.get_active_power_scheme()
        self.assertEqual(name, "平衡", "GUID 匹配必须大小写无关")

    def test_native_name_used_when_guid_not_listed(self):
        with patch.object(self.ws, "_parse_schemes", return_value=[]), \
             patch.object(self.ws.power_native, "get_active_scheme_guid",
                          return_value=GUID_TEXT), \
             patch.object(self.ws, "list_power_schemes", return_value=[]), \
             patch.object(self.ws.power_native, "get_friendly_name",
                          return_value="PowerX v2"):
            self.assertEqual(self.ws.get_active_power_scheme(),
                             (GUID_TEXT, "PowerX v2"))

    def test_returns_none_pair_when_everything_fails(self):
        with patch.object(self.ws, "_parse_schemes", return_value=[]), \
             patch.object(self.ws.power_native, "get_active_scheme_guid",
                          return_value=None):
            self.assertEqual(self.ws.get_active_power_scheme(), (None, None))


if __name__ == "__main__":
    unittest.main()
