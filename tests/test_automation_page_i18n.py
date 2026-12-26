"""
自动化页（AutomationPage）中英文切换回归测试。

- 第 41 轮：静态文案框架（默认中文 / 切英文即时重翻 / 先切后建）。
- 第 50 轮：补齐 66 条渲染路径中文——QMessageBox 标题与正文、档案增删改名、
  导入导出全流程、动作上下移删除、「跳过此项 / 停止执行」失败分支、
  运行时状态标签（已启动 / 已关闭 / 进入 / 退出 / 动作执行中…）；
  另覆盖日志页「清空今天」确认框（2 条）。

全程 mock：Config 用临时文件、Logger.init() 不碰真实系统设置、
QMessageBox / QInputDialog / QFileDialog 全部替换为记录器，
offscreen 下实例化真实页面，验证的是用户可感知的界面文字。
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.logger import Logger  # noqa: E402
from core.config import Config  # noqa: E402
from core.profile import ProfileManager  # noqa: E402
from core.i18n import set_language, reset_for_test, _  # noqa: E402
import ui.pages.automation_page as ap_mod  # noqa: E402
import ui.pages.log_page as log_mod  # noqa: E402


def _has_cjk(text: str) -> bool:
    """是否含中日韩统一表意文字（用来判「英文态还留着中文」）。"""
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


# ══════════════════════ 替身控件（不弹真窗口） ══════════════════════

class _MsgBox:
    """替代自绘 ConfirmDialog（第 60 轮起原生 QMessageBox 全部退役）。

    同时支持两种用法：
    - 静态 `ConfirmDialog.ask(parent, title, text, ...)` → 记进 calls；
    - 实例 `ConfirmDialog(parent, title, text, ...)` → 记进 instances。
    title / text / informative / buttons 的属性名保持不变，下游断言不用动。
    """

    Yes = "yes"
    No = "no"
    Warning = "warning"
    AcceptRole = "accept"
    RejectRole = "reject"

    calls = []        # 静态调用：(kind, title, text)
    instances = []    # 实例用法记录（失败分支那个自定义按钮框）
    answer_yes = True

    def __init__(self, parent=None, title="", text="", ok_text="",
                 cancel_text="", danger=False, informative="", kind=None,
                 default_ok=False):
        self.title = title
        self.text = text
        self.informative = informative
        self.badges = (ok_text, cancel_text)
        self.buttons = []
        if ok_text or cancel_text:
            self.buttons = [
                {"text": ok_text, "role": "accept"},
                {"text": cancel_text, "role": "reject"},
            ]
        self._clicked = None
        _MsgBox.instances.append(self)

    # ── 实例方法（残留的旧调用形态，保留以免别处还在用） ──
    def setWindowTitle(self, title):
        self.title = title

    def setIcon(self, *args):
        pass

    def setText(self, text):
        self.text = text

    def setInformativeText(self, text):
        self.informative = text

    def setDefaultButton(self, *args):
        pass

    def addButton(self, text, role):
        btn = {"text": text, "role": role}
        self.buttons.append(btn)
        return btn

    def exec(self):
        # QDialog.Accepted == 1：默认走「跳过此项」那一侧
        self._clicked = self.buttons[0] if self.buttons else None
        return 1

    def clickedButton(self):
        return self._clicked

    def reject(self):
        pass

    # ── 静态方法 ──
    @classmethod
    def reset(cls):
        cls.calls = []
        cls.instances = []
        cls.answer_yes = True

    @classmethod
    def ask(cls, parent=None, title="", text="", ok_text="", cancel_text="",
            danger=False, informative="", kind=None, default_ok=False):
        cls.calls.append(("question", title, text))
        return cls.answer_yes

    @classmethod
    def question(cls, parent, title, text, *args, **kwargs):
        cls.calls.append(("question", title, text))
        return cls.Yes if cls.answer_yes else cls.No

    @classmethod
    def information(cls, parent, title, text, *args, **kwargs):
        cls.calls.append(("information", title, text))

    @classmethod
    def warning(cls, parent, title, text, *args, **kwargs):
        cls.calls.append(("warning", title, text))

    @classmethod
    def critical(cls, parent, title, text, *args, **kwargs):
        cls.calls.append(("critical", title, text))


def _record_notify(kind):
    """把 notify_info/warn/error 的纯反馈也记进 _MsgBox.calls，与 QMessageBox 调用统一。"""
    def _fn(title, message, duration=None):
        _MsgBox.calls.append((kind, title, message))
    return _fn


class _InputDialog:
    calls = []
    text_result = "新名字"
    ok = True
    choice_index = 0

    @classmethod
    def reset(cls):
        cls.calls = []
        cls.text_result = "新名字"
        cls.ok = True
        cls.choice_index = 0

    @classmethod
    def getText(cls, parent, title, label, text=""):
        cls.calls.append(("getText", title, label, text))
        return cls.text_result, cls.ok

    @classmethod
    def getItem(cls, parent, title, label, items, current=0, editable=False):
        cls.calls.append(("getItem", title, label, tuple(items)))
        return items[cls.choice_index], cls.ok

    # 第 55 轮：QInputDialog 换成无边框的 InputDialog / ChoiceDialog，
    # 记录格式保持原样，断言不用改
    @classmethod
    def get_text(cls, parent, title, label, text="", placeholder=""):
        return cls.getText(parent, title, label, text)

    @classmethod
    def get_item(cls, parent, title, label, items, current=0, _editable=False):
        return cls.getItem(parent, title, label, items, current)


class _FileDialog:
    save_path = ""
    open_path = ""
    calls = []

    @classmethod
    def reset(cls):
        cls.save_path = ""
        cls.open_path = ""
        cls.calls = []

    @classmethod
    def getSaveFileName(cls, parent, title, suggested, file_filter):
        cls.calls.append(("save", title, file_filter))
        return cls.save_path, file_filter

    @classmethod
    def getOpenFileName(cls, parent, title, start_dir, file_filter):
        cls.calls.append(("open", title, file_filter))
        return cls.open_path, file_filter


class _StubExecutor:
    """只提供页面用到的接口，绝不真的起线程改系统。"""

    def __init__(self, running=True):
        self._running = running
        self.decisions = []
        self.started = False

    def isRunning(self):
        return self._running

    def submit_decision(self, decision):
        self.decisions.append(decision)

    def start(self):
        self.started = True


class TestAutomationPageI18n(unittest.TestCase):
    """自动化页静态文案中英文切换。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        cfg = Path(self.tmpdir.name) / "config.json"
        Config.init(path_override=cfg)
        reset_for_test()
        set_language("zh")

    def tearDown(self):
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}
        reset_for_test()

    def _page(self):
        ProfileManager.create("测试档案")
        return ap_mod.AutomationPage()

    def test_default_chinese_text(self):
        page = self._page()
        self.assertIn("自动化", page._title_label.text())
        self.assertIn("启动监控", page.btn_start.text())
        self.assertIn("新建", page.btn_new.text())
        self.assertIn("添加动作", page.btn_add_a.text())
        self.assertIn("导出脚本", page.btn_export_script.text())
        self.assertIn("高精度", page.combo_interval.itemText(0))
        # 初始状态栏为中文
        self.assertIn("监控未启动", page.status_label.text())

    def test_switch_to_english_retranslates(self):
        page = self._page()
        ok = set_language("en")
        self.assertTrue(ok)
        self.assertIn("Automation", page._title_label.text())
        self.assertIn("Monitoring", page.btn_start.text())
        self.assertIn("New", page.btn_new.text())
        self.assertIn("Add Action", page.btn_add_a.text())
        self.assertIn("Export Script", page.btn_export_script.text())
        self.assertIn("high precision", page.combo_interval.itemText(0))
        self.assertIn("not started", page.status_label.text())
        # 中文应已全部消失
        self.assertNotIn("启动监控", page.btn_start.text())
        self.assertNotIn("监控未启动", page.status_label.text())

    def test_create_after_switch_is_english(self):
        set_language("en")
        page = self._page()
        self.assertIn("Automation", page._title_label.text())
        self.assertIn("Monitoring", page.btn_start.text())
        self.assertIn("high precision", page.combo_interval.itemText(0))

    def test_switch_back_to_chinese(self):
        page = self._page()
        set_language("en")
        self.assertIn("Automation", page._title_label.text())
        set_language("zh")
        self.assertIn("自动化", page._title_label.text())
        self.assertIn("启动监控", page.btn_start.text())

    def test_export_hint_uses_translation(self):
        page = self._page()
        # 中文：提示必含「独立运行」
        self.assertIn("独立运行", page.label_export_hint.text())
        zh_hint = page.label_export_hint.text()
        set_language("en")
        en_hint = page.label_export_hint.text()
        # 英文：提示必含英文「standalone」（两条分支都含）
        self.assertIn("standalone", en_hint)
        # 两种语言的文案不同
        self.assertNotEqual(zh_hint, en_hint)


class TestAutomationDialogsI18n(unittest.TestCase):
    """第 50 轮：66 条 QMessageBox / 文件对话框渲染路径的中英文。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmpdir.name) / "config.json")
        reset_for_test()
        set_language("zh")
        _MsgBox.reset()
        _InputDialog.reset()
        _FileDialog.reset()
        self._patches = [
            patch.object(ap_mod, "ConfirmDialog", _MsgBox),
            patch.object(ap_mod, "InputDialog", _InputDialog),
            patch.object(ap_mod, "ChoiceDialog", _InputDialog),
            patch.object(ap_mod, "QFileDialog", _FileDialog),
            patch.object(ap_mod, "notify_info", _record_notify("information")),
            patch.object(ap_mod, "notify_warn", _record_notify("warning")),
            patch.object(ap_mod, "notify_error", _record_notify("critical")),
        ]
        for p in self._patches:
            p.start()
        ProfileManager.create("测试档案")
        self.page = ap_mod.AutomationPage()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}
        reset_for_test()

    # ── 中文逐字锁 ──

    def test_zh_keys_are_verbatim_copies(self):
        """zh 必须与改造前的中文字面量逐字一致（测试断言这些子串）。"""
        from core.i18n import _STRINGS

        expected = {
            "automation.title_hint": "提示",
            "automation.title_confirm_delete": "确认删除",
            "automation.new_profile_title": "新建档案",
            "automation.new_profile_label": "请输入档案名称：",
            "automation.rename_title": "重命名",
            "automation.rename_label": "输入新名称：",
            "automation.confirm_delete_profile": "确定删除档案「{name}」吗？",
            "automation.keep_one_profile": "至少要保留一个档案。",
            "automation.select_row_first": "请先选中一行",
            "automation.select_up_first": "请先选中要上移的动作",
            "automation.select_down_first": "请先选中要下移的动作",
            "automation.select_delete_first": "请先选中要删除的动作",
            "automation.confirm_delete_action":
                "确定删除选中的动作吗？此操作可以撤回：先重新添加即可。",
            "automation.no_actions": "当前列表没有动作",
            "automation.busy_running": "已有动作在执行中",
            "automation.fail_title": "动作执行失败",
            "automation.fail_text": "「{name}」执行失败",
            "automation.fail_body":
                "{msg}\n\n跳过此项：继续执行后面的动作。\n"
                "停止执行：中止剩余动作（已记录的系统设置仍会自动恢复）。",
            "automation.fail_skip": "跳过此项",
            "automation.fail_stop": "停止执行",
            "automation.reason_started": "已启动",
            "automation.reason_closed": "已关闭",
            "automation.kind_entry": "进入",
            "automation.kind_exit": "退出",
            "automation.status_action_running":
                "● 「{name}」{reason}，{kind}动作执行中…",
            "automation.no_export_rules_title": "没有可导出的规则",
            "automation.no_export_rules_body": "先新建一个自动化档案，再来导出。",
            "automation.export_scope_all": "全部规则（{n} 条）",
            "automation.export_scope_one": "仅当前档案「{name}」",
            "automation.export_scope_one_plain": "仅当前档案",
            "automation.export_range_title": "导出范围",
            "automation.export_range_label": "要导出哪些规则？",
            "automation.no_export_content_title": "没有可导出的内容",
            "automation.no_export_content_body": "选中的范围里没有规则。",
            "automation.export_config_title": "导出自动化配置",
            "automation.file_filter_json": "配置文件 (*.json)",
            "automation.export_failed_title": "导出失败",
            "automation.export_write_failed": "写入文件失败：{err}",
            "automation.scope_all": "全部规则",
            "automation.scope_current": "当前档案",
            "automation.stripped_fields": "\n已排除敏感字段：{fields}",
            "automation.export_done_title": "导出完成",
            "automation.export_done_body":
                "已导出 {n} 条规则（{scope}）。\n\n{path}"
                "\n\n文件里不含密码、令牌等敏感信息。{extra}",
            "automation.import_config_title": "导入自动化配置",
            "automation.import_invalid_title": "无法导入",
            "automation.import_invalid_body": "这个文件不能导入：\n\n· {errors}",
            "automation.import_backup": "\n\n原配置已备份：{name}",
            "automation.import_done_title": "导入完成",
            "automation.import_done_body":
                "{msg}。\n\n导入的规则不会自动启用，请先检查「监控目标」和动作是否正确，"
                "再点「启动监控」。{backup}",
            "automation.import_failed_title": "导入失败",
            "automation.no_export_profile_title": "没有可导出的档案",
            "automation.no_export_profile_body": "先新建一个自动化档案。",
            "log.confirm_clear_title": "确认",
            "log.confirm_clear_body": "确定清空今天的日志吗？",
        }
        for key, zh in expected.items():
            self.assertIn(key, _STRINGS, f"缺 key：{key}")
            self.assertEqual(_STRINGS[key]["zh"], zh, f"{key} 的 zh 与原中文不一致")

    def test_en_has_no_cjk(self):
        from core.i18n import _STRINGS

        for key, langs in _STRINGS.items():
            if not (key.startswith("automation.") or key.startswith("log.")):
                continue
            self.assertFalse(
                _has_cjk(langs.get("en", "")), f"{key} 的英文里混了中文"
            )

    # ── 档案：新建 / 重命名 / 删除 ──

    def test_new_profile_dialog_zh(self):
        self.page._on_new_profile()
        kind, title, label, default = _InputDialog.calls[0]
        self.assertEqual(kind, "getText")
        self.assertEqual(title, "新建档案")
        self.assertEqual(label, "请输入档案名称：")
        # 默认名是写进配置的用户数据，不随语言变
        self.assertEqual(default, "新档案")

    def test_new_profile_dialog_en(self):
        set_language("en")
        self.page._on_new_profile()
        _kind, title, label, _default = _InputDialog.calls[0]
        self.assertFalse(_has_cjk(title), title)
        self.assertFalse(_has_cjk(label), label)

    def test_rename_dialog_zh(self):
        self.page._on_rename_profile()
        _kind, title, label, default = _InputDialog.calls[0]
        self.assertEqual(title, "重命名")
        self.assertEqual(label, "输入新名称：")
        self.assertEqual(default, "测试档案")

    def test_rename_dialog_en(self):
        set_language("en")
        self.page._on_rename_profile()
        _kind, title, label, _default = _InputDialog.calls[0]
        self.assertFalse(_has_cjk(title), title)
        self.assertFalse(_has_cjk(label), label)

    def test_delete_profile_confirm_zh(self):
        self.page._on_delete_profile()
        kind, title, text = _MsgBox.calls[0]
        self.assertEqual(kind, "question")
        self.assertEqual(title, "确认删除")
        self.assertEqual(text, "确定删除档案「测试档案」吗？")

    def test_delete_profile_confirm_en(self):
        set_language("en")
        self.page._on_delete_profile()
        _kind, title, text = _MsgBox.calls[0]
        self.assertFalse(_has_cjk(title), title)
        # 档案名是用户数据（这里故意用中文名），扣掉后再判有没有漏翻的中文
        self.assertFalse(_has_cjk(text.replace("测试档案", "")), text)
        self.assertIn("测试档案", text)

    def test_keep_one_profile_warning(self):
        # 只有一个档案时删除被拒 → 如实提示
        self.page._on_delete_profile()
        kind, title, text = _MsgBox.calls[-1]
        self.assertEqual(kind, "warning")
        self.assertEqual(title, "提示")
        self.assertEqual(text, "至少要保留一个档案。")

    def test_keep_one_profile_warning_en(self):
        set_language("en")
        self.page._on_delete_profile()
        _kind, title, text = _MsgBox.calls[-1]
        self.assertFalse(_has_cjk(title), title)
        self.assertFalse(_has_cjk(text), text)

    # ── 动作：未选中 / 空列表 / 忙 ──

    def test_select_hints_zh(self):
        page = self.page
        page.action_list.clearSelection()
        page.action_list.setCurrentRow(-1)
        page._on_edit_action()
        page._on_move_up()
        page._on_move_down()
        page._on_delete_selected()
        texts = [c[2] for c in _MsgBox.calls]
        self.assertEqual(texts, [
            "请先选中一行",
            "请先选中要上移的动作",
            "请先选中要下移的动作",
            "请先选中要删除的动作",
        ])
        self.assertEqual({c[1] for c in _MsgBox.calls}, {"提示"})

    def test_select_hints_en(self):
        page = self.page
        set_language("en")
        page.action_list.clearSelection()
        page.action_list.setCurrentRow(-1)
        page._on_edit_action()
        page._on_move_up()
        page._on_move_down()
        page._on_delete_selected()
        for _kind, title, text in _MsgBox.calls:
            self.assertFalse(_has_cjk(title), title)
            self.assertFalse(_has_cjk(text), text)

    def test_delete_selected_confirm_zh(self):
        profile = ProfileManager.get_current()
        profile.actions = [{"type": "sleep", "param": "100"}]
        ProfileManager.update(profile)
        self.page.refresh_actions()
        self.page.action_list.setCurrentRow(0)
        self.page._on_delete_selected()
        _kind, title, text = _MsgBox.calls[0]
        self.assertEqual(title, "确认删除")
        self.assertEqual(text, "确定删除选中的动作吗？此操作可以撤回：先重新添加即可。")

    def test_delete_selected_confirm_en(self):
        profile = ProfileManager.get_current()
        profile.actions = [{"type": "sleep", "param": "100"}]
        ProfileManager.update(profile)
        set_language("en")
        self.page.refresh_actions()
        self.page.action_list.setCurrentRow(0)
        self.page._on_delete_selected()
        _kind, title, text = _MsgBox.calls[0]
        self.assertFalse(_has_cjk(title), title)
        self.assertFalse(_has_cjk(text), text)

    def test_test_run_no_actions_zh(self):
        self.page._on_test_run()
        _kind, title, text = _MsgBox.calls[0]
        self.assertEqual(title, "提示")
        self.assertEqual(text, "当前列表没有动作")

    def test_test_run_no_actions_en(self):
        set_language("en")
        self.page._on_test_run()
        _kind, title, text = _MsgBox.calls[0]
        self.assertFalse(_has_cjk(title), title)
        self.assertFalse(_has_cjk(text), text)

    def test_test_run_busy_zh(self):
        profile = ProfileManager.get_current()
        profile.actions = [{"type": "sleep", "param": "100"}]
        ProfileManager.update(profile)
        self.page.refresh_actions()
        self.page._executor = _StubExecutor(running=True)
        self.page._on_test_run()
        _kind, title, text = _MsgBox.calls[0]
        self.assertEqual(title, "提示")
        self.assertEqual(text, "已有动作在执行中")

    def test_test_run_busy_en(self):
        profile = ProfileManager.get_current()
        profile.actions = [{"type": "sleep", "param": "100"}]
        ProfileManager.update(profile)
        set_language("en")
        self.page.refresh_actions()
        self.page._executor = _StubExecutor(running=True)
        self.page._on_test_run()
        _kind, title, text = _MsgBox.calls[0]
        self.assertFalse(_has_cjk(title), title)
        self.assertFalse(_has_cjk(text), text)

    # ── 执行失败分支：跳过此项 / 停止执行 ──

    def test_fail_dialog_zh(self):
        ex = _StubExecutor(running=True)
        self.page._on_decision_required(ex, "改分辨率", "显示器不支持这个分辨率")
        box = _MsgBox.instances[-1]
        self.assertEqual(box.title, "动作执行失败")
        self.assertEqual(box.text, "「改分辨率」执行失败")
        self.assertIn("跳过此项：继续执行后面的动作。", box.informative)
        self.assertIn("停止执行：中止剩余动作", box.informative)
        self.assertIn("显示器不支持这个分辨率", box.informative)
        self.assertEqual([b["text"] for b in box.buttons], ["跳过此项", "停止执行"])
        self.assertEqual(ex.decisions, ["skip"])

    def test_fail_dialog_en(self):
        set_language("en")
        ex = _StubExecutor(running=True)
        self.page._on_decision_required(ex, "Change Resolution", "unsupported mode")
        box = _MsgBox.instances[-1]
        for text in (box.title, box.text, box.informative):
            self.assertFalse(_has_cjk(text), text)
        for btn in box.buttons:
            self.assertFalse(_has_cjk(btn["text"]), btn["text"])
        self.assertIn("Skip This", [b["text"] for b in box.buttons])
        self.assertEqual(ex.decisions, ["skip"])

    def test_fail_dialog_not_running_auto_stop(self):
        ex = _StubExecutor(running=False)
        self.page._on_decision_required(ex, "x", "y")
        # 执行器已停：不弹框，直接按 stop 交回
        self.assertEqual(ex.decisions, ["stop"])
        self.assertEqual(_MsgBox.instances, [])

    # ── 导出配置全流程 ──

    def test_export_config_success_zh(self):
        out = Path(self.tmpdir.name) / "rules.json"
        _FileDialog.save_path = str(out)
        self.page._on_export_config()
        _kind, title, label, items = _InputDialog.calls[0]
        self.assertEqual(title, "导出范围")
        self.assertEqual(label, "要导出哪些规则？")
        self.assertEqual(items[0], "全部规则（1 条）")
        self.assertEqual(items[1], "仅当前档案「测试档案」")
        _side, save_title, save_filter = _FileDialog.calls[0]
        self.assertEqual(save_title, "导出自动化配置")
        self.assertEqual(save_filter, "配置文件 (*.json)")
        kind, done_title, body = _MsgBox.calls[-1]
        self.assertEqual(kind, "information")
        self.assertEqual(done_title, "导出完成")
        self.assertIn("已导出 1 条规则（全部规则）。", body)
        self.assertIn("文件里不含密码、令牌等敏感信息。", body)
        self.assertIn(str(out), body)
        # 真的写出了文件（不假成功）
        payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(len(payload["rules"]), 1)

    def test_export_config_success_en(self):
        out = Path(self.tmpdir.name) / "rules_en.json"
        _FileDialog.save_path = str(out)
        set_language("en")
        self.page._on_export_config()
        _kind, title, label, items = _InputDialog.calls[0]
        self.assertFalse(_has_cjk(title), title)
        self.assertFalse(_has_cjk(label), label)
        # 档案名是用户数据，原样保留；其余文字不该再有中文
        for item in items:
            self.assertFalse(_has_cjk(item.replace("测试档案", "")), item)
        _side, save_title, save_filter = _FileDialog.calls[0]
        self.assertFalse(_has_cjk(save_title), save_title)
        self.assertFalse(_has_cjk(save_filter), save_filter)
        _kind2, done_title, body = _MsgBox.calls[-1]
        self.assertFalse(_has_cjk(done_title), done_title)
        self.assertFalse(_has_cjk(body), body)
        self.assertTrue(out.exists())

    def test_export_config_write_failure_reports_zh(self):
        # 目标目录不存在 → 写入失败必须如实报，不静默
        _FileDialog.save_path = str(Path(self.tmpdir.name) / "no_such_dir" / "x.json")
        self.page._on_export_config()
        kind, title, body = _MsgBox.calls[-1]
        self.assertEqual(kind, "critical")
        self.assertEqual(title, "导出失败")
        self.assertTrue(body.startswith("写入文件失败："))

    def test_export_config_no_profiles_zh(self):
        Config.init(path_override=Path(self.tmpdir.name) / "empty.json")
        page = ap_mod.AutomationPage()
        page._on_export_config()
        _kind, title, text = _MsgBox.calls[-1]
        self.assertEqual(title, "没有可导出的规则")
        self.assertEqual(text, "先新建一个自动化档案，再来导出。")

    def test_export_script_no_profile_zh(self):
        Config.init(path_override=Path(self.tmpdir.name) / "empty2.json")
        page = ap_mod.AutomationPage()
        page._on_export_script()
        _kind, title, text = _MsgBox.calls[-1]
        self.assertEqual(title, "没有可导出的档案")
        self.assertEqual(text, "先新建一个自动化档案。")

    # ── 导入配置 ──

    def test_import_invalid_file_zh(self):
        bad = Path(self.tmpdir.name) / "bad.json"
        bad.write_text("这不是 JSON", encoding="utf-8")
        _FileDialog.open_path = str(bad)
        self.page._on_import_config()
        _side, open_title, open_filter = _FileDialog.calls[0]
        self.assertEqual(open_title, "导入自动化配置")
        self.assertEqual(open_filter, "配置文件 (*.json)")
        kind, title, body = _MsgBox.calls[-1]
        self.assertEqual(kind, "warning")
        self.assertEqual(title, "无法导入")
        self.assertTrue(body.startswith("这个文件不能导入："))

    def test_import_invalid_file_en(self):
        bad = Path(self.tmpdir.name) / "bad_en.json"
        bad.write_text("这不是 JSON", encoding="utf-8")
        _FileDialog.open_path = str(bad)
        set_language("en")
        self.page._on_import_config()
        _side, open_title, open_filter = _FileDialog.calls[0]
        self.assertFalse(_has_cjk(open_title), open_title)
        self.assertFalse(_has_cjk(open_filter), open_filter)
        _kind, title, body = _MsgBox.calls[-1]
        self.assertFalse(_has_cjk(title), title)
        # 文件内容错误来自 core 数据（中文），只断言模板前缀已英文化
        self.assertTrue(body.startswith("This file cannot be imported:"))

    # ── 运行时状态标签 ──

    def test_action_running_status_follows_language(self):
        profile = ProfileManager.get_current()
        page = self.page
        spawned = []

        def _fake_spawn(*args, **kwargs):
            ex = _StubExecutor(running=True)
            spawned.append(ex)
            return ex

        page._spawn_executor = _fake_spawn
        page._run_monitor_actions(
            profile, [{"type": "sleep", "param": "100"}], "已启动", True, False
        )
        self.assertIn("已启动，进入动作执行中…", page.status_label.text())
        self.assertTrue(spawned[0].started)

        set_language("en")
        text = page.status_label.text()
        # 档案名是用户数据（中文名），扣掉后不该再有中文
        self.assertFalse(_has_cjk(text.replace("测试档案", "")), text)
        self.assertIn("started", text)
        self.assertIn("entry", text)

        set_language("zh")
        self.assertIn("已启动，进入动作执行中…", page.status_label.text())

    def test_action_running_status_exit_kind(self):
        profile = ProfileManager.get_current()
        page = self.page
        page._spawn_executor = lambda *a, **k: _StubExecutor(running=True)
        page._run_monitor_actions(
            profile, [{"type": "sleep", "param": "100"}], "已关闭", False, False
        )
        self.assertIn("已关闭，退出动作执行中…", page.status_label.text())
        set_language("en")
        text = page.status_label.text()
        self.assertFalse(_has_cjk(text.replace("测试档案", "")), text)
        self.assertIn("closed", text)
        self.assertIn("exit", text)

    def test_unknown_reason_passthrough(self):
        # 未知原因（理论上不该出现）原样显示，不吐 key
        profile = ProfileManager.get_current()
        page = self.page
        page._spawn_executor = lambda *a, **k: _StubExecutor(running=True)
        page._run_monitor_actions(
            profile, [{"type": "sleep", "param": "100"}], "unknown-reason", True, False
        )
        self.assertIn("unknown-reason", page.status_label.text())
        self.assertNotIn("automation.status_action_running", page.status_label.text())


class TestLogPageClearConfirmI18n(unittest.TestCase):
    """日志页「清空今日」确认框（第 50 轮 2 条）。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication(sys.argv)
        Logger.init()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmpdir.name) / "config.json")
        reset_for_test()
        set_language("zh")
        _MsgBox.reset()
        _MsgBox.answer_yes = False  # 只验确认框文案，取消后不删文件
        self._patch = patch.object(log_mod, "ConfirmDialog", _MsgBox)
        self._patch.start()
        self.page = log_mod.LogPage()

    def tearDown(self):
        self._patch.stop()
        self.tmpdir.cleanup()
        Config._path = ""
        Config._data = {}
        reset_for_test()

    def test_confirm_clear_zh(self):
        self.page._clear_today()
        kind, title, text = _MsgBox.calls[0]
        self.assertEqual(kind, "question")
        self.assertEqual(title, "确认")
        self.assertEqual(text, "确定清空今天的日志吗？")

    def test_confirm_clear_en(self):
        set_language("en")
        self.page._clear_today()
        _kind, title, text = _MsgBox.calls[0]
        self.assertFalse(_has_cjk(title), title)
        self.assertFalse(_has_cjk(text), text)

    def test_keys_are_used_not_hardcoded(self):
        # 硬编码回归锁：源码里不该再出现这两条中文字面量
        src = Path(log_mod.__file__).read_text(encoding="utf-8")
        self.assertNotIn('"确定清空今天的日志吗？"', src)
        self.assertNotIn('"确认", "确定', src)


if __name__ == "__main__":
    unittest.main()

