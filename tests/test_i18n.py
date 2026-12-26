"""core/i18n.py 单元测试：纯逻辑、不依赖 Qt、不触碰任何系统设置。

覆盖：语言枚举 / 默认语言 / 翻译回退链 / 切换通知 / 订阅管理 /
增量登记翻译 / 格式化 / 测试隔离重置。
"""

import unittest

from core import i18n
from core.i18n import (
    _, tr, available_languages, current_language, is_valid_language,
    register_listener, register_strings, reset_for_test, set_language,
    unregister_listener, DEFAULT_LANGUAGE,
)


class TestLanguageBasics(unittest.TestCase):
    def setUp(self):
        reset_for_test()

    def tearDown(self):
        reset_for_test()

    def test_default_language_is_zh(self):
        self.assertEqual(current_language(), DEFAULT_LANGUAGE)
        self.assertEqual(current_language(), "zh")

    def test_available_languages(self):
        langs = available_languages()
        self.assertEqual(langs, {"zh": "中文", "en": "English"})
        # 返回拷贝，外部改不影响内部
        langs["fr"] = "Français"
        self.assertNotIn("fr", available_languages())

    def test_is_valid_language(self):
        self.assertTrue(is_valid_language("zh"))
        self.assertTrue(is_valid_language("en"))
        self.assertFalse(is_valid_language("fr"))
        self.assertFalse(is_valid_language(""))


class TestTranslation(unittest.TestCase):
    def setUp(self):
        reset_for_test()

    def tearDown(self):
        reset_for_test()

    def test_zh_by_default(self):
        self.assertEqual(_("settings.title"), "全局设置")

    def test_en_after_switch(self):
        self.assertTrue(set_language("en"))
        self.assertEqual(_("settings.title"), "Global Settings")

    def test_fallback_to_zh_when_en_missing(self):
        # 注册一个只有 zh 的 key，切英文后应回退中文
        register_strings({"demo.only_zh": {"zh": "仅中文"}})
        set_language("en")
        self.assertEqual(_("demo.only_zh"), "仅中文")

    def test_fallback_to_key_when_unknown(self):
        self.assertEqual(_("no.such.key"), "no.such.key")

    def test_switch_back_to_zh(self):
        set_language("en")
        self.assertEqual(_("settings.title"), "Global Settings")
        set_language("zh")
        self.assertEqual(_("settings.title"), "全局设置")

    def test_tr_formatting(self):
        register_strings({"demo.fmt": {"zh": "已选 {n} 项", "en": "{n} selected"}})
        self.assertEqual(tr("demo.fmt", n=3), "已选 3 项")
        set_language("en")
        self.assertEqual(tr("demo.fmt", n=3), "3 selected")

    def test_tr_format_failure_returns_template(self):
        register_strings({"demo.fmt2": {"zh": "值 {x}", "en": "v {x}"}})
        # 缺参数 -> 原样返回模板串，不抛异常
        self.assertEqual(tr("demo.fmt2"), "值 {x}")


class TestSetLanguage(unittest.TestCase):
    def setUp(self):
        reset_for_test()

    def tearDown(self):
        reset_for_test()

    def test_invalid_language_no_change(self):
        self.assertFalse(set_language("fr"))
        self.assertEqual(current_language(), "zh")

    def test_same_language_returns_true_no_notify(self):
        calls = []
        register_listener(lambda code: calls.append(code))
        self.assertTrue(set_language("zh"))
        self.assertEqual(calls, [])

    def test_listener_notified_on_change(self):
        calls = []
        register_listener(lambda code: calls.append(code))
        set_language("en")
        self.assertEqual(calls, ["en"])

    def test_listener_exception_swallowed(self):
        def bad(code):
            raise RuntimeError("boom")
        calls = []
        register_listener(bad)
        register_listener(lambda code: calls.append(code))
        # 一个订阅者炸了，不应影响其它订阅者与返回值
        self.assertTrue(set_language("en"))
        self.assertEqual(calls, ["en"])
        self.assertEqual(current_language(), "en")

    def test_register_unregister_listener(self):
        calls = []
        fn = lambda code: calls.append(code)  # noqa: E731
        register_listener(fn)
        register_listener(fn)  # 重复订阅只记一次
        set_language("en")
        self.assertEqual(calls, ["en"])
        unregister_listener(fn)
        set_language("zh")
        self.assertEqual(calls, ["en"])  # 取消后不再收到


class TestRegisterStrings(unittest.TestCase):
    def setUp(self):
        reset_for_test()

    def tearDown(self):
        reset_for_test()

    def test_register_new_and_extend(self):
        register_strings({"page.x.a": {"zh": "甲", "en": "A"}})
        self.assertEqual(_("page.x.a"), "甲")
        # 扩展已有 key（只补 en）
        register_strings({"page.x.a": {"en": "A(updated)"}})
        set_language("en")
        self.assertEqual(_("page.x.a"), "A(updated)")

    def test_register_ignores_non_dict(self):
        register_strings({"bad": "notadict"})
        self.assertEqual(_("bad"), "bad")


class TestReset(unittest.TestCase):
    def test_reset_isolated(self):
        set_language("en")
        register_listener(lambda code: None)
        reset_for_test()
        self.assertEqual(current_language(), "zh")
        # 订阅者被清空：切语言不再通知（用新订阅者验证）
        calls = []
        register_listener(lambda code: calls.append(code))
        set_language("en")
        self.assertEqual(calls, ["en"])


if __name__ == "__main__":
    unittest.main()
