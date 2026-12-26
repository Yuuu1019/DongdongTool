"""
动作执行核心（core/actions.py）的纯逻辑测试

重点：
- 与主程序共用同一份动作实现，行为要与旧实现一致（错误文案、返回值）
- 能力矩阵要如实反映「独立运行器能做什么」，不能谎报
- 整个模块不得依赖 PySide6（导出运行器要原样复制它）
"""

import ctypes
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import actions  # noqa: E402


class _Ctx(actions.ActionContext):
    def __init__(self):
        self.logs = []
        self.exited = False
        self.cancelled_now = False

    def cancelled(self):
        return self.cancelled_now

    def log(self, level, msg):
        self.logs.append((level, msg))

    def request_exit(self):
        self.exited = True


class TestCapabilities(unittest.TestCase):
    def test_safe_actions_supported_by_runner(self):
        for action_type in ("run", "openurl", "kill", "sleep", "exit"):
            self.assertTrue(actions.ACTION_CAPABILITIES[action_type]["runner"])
        self.assertEqual(
            set(actions.RUNNER_ACTIONS),
            {"run", "openurl", "kill", "sleep", "exit"},
        )

    def test_system_actions_not_supported(self):
        for action_type in ("resolution", "monitor", "cleanmem"):
            cap = actions.ACTION_CAPABILITIES[action_type]
            self.assertFalse(cap["runner"], f"{action_type} 不应声称支持独立运行")
            self.assertTrue(cap["reason"], f"{action_type} 必须给出不支持的原因")

    def test_icc_supported_by_runner_with_self_contained_impl(self):
        """第 31 轮：icc 放行。实现必须自包含（运行器包里没有 sys_settings/icc_library）。"""
        cap = actions.ACTION_CAPABILITIES["icc"]
        self.assertTrue(cap["runner"])
        # icc 不在 RUNNER_ACTIONS：主程序 executor 对 icc 有自己的快照链实现
        self.assertNotIn("icc", actions.RUNNER_ACTIONS)
        # 放行后导出校验不再拦截 icc
        self.assertEqual(
            actions.runner_unsupported([{"type": "icc", "param": "C:/x.icc"}]), []
        )

    def test_runner_unsupported_lists_reason(self):
        blocked = actions.runner_unsupported([
            {"type": "run", "param": "a.exe"},
            {"type": "resolution", "param": "1920x1080"},
            {"type": "unknown_type", "param": ""},
        ])
        self.assertEqual(len(blocked), 2)
        self.assertEqual(blocked[0]["type"], "resolution")
        self.assertIn("快照", blocked[0]["reason"])
        self.assertEqual(blocked[1]["type"], "unknown_type")

    def test_dispatch_reports_unsupported_instead_of_pretending(self):
        ok, msg = actions.dispatch(_Ctx(), "resolution", "1920x1080")
        # ★ 关键：不支持就明确失败，绝不能返回“成功”让导出脚本静默少做事
        self.assertFalse(ok)
        self.assertIn("不支持", msg)


class TestActionBehaviour(unittest.TestCase):
    def setUp(self):
        self.ctx = _Ctx()

    def test_unknown_action_type(self):
        ok, msg = actions.dispatch(self.ctx, "不存在的动作", "")
        self.assertFalse(ok)
        self.assertIn("无法识别", msg)

    def test_run_empty_and_missing_path(self):
        ok, msg = actions.do_run(self.ctx, "")
        self.assertFalse(ok)
        self.assertIn("未指定", msg)

        ok, msg = actions.do_run(self.ctx, r"Z:\不存在的程序.exe")
        self.assertFalse(ok)
        self.assertIn("找不到", msg)

    def test_run_launches_without_shell(self):
        """★ 注入防线：参数只作为文件路径传给 Popen，不经 shell 解析"""
        launched = {}

        class _FakePopen:
            def __init__(self, args, *a, **kw):
                launched["args"] = args
                launched["shell"] = kw.get("shell", False)
                if kw.get("shell"):
                    raise AssertionError("绝不允许 shell=True")

        original = actions.subprocess.Popen
        original_exists = os.path.exists
        actions.subprocess.Popen = _FakePopen
        os.path.exists = lambda p: True
        try:
            ok, msg = actions.do_run(self.ctx, r"C:\Games\a b (x) & del.exe")
        finally:
            actions.subprocess.Popen = original
            os.path.exists = original_exists

        self.assertTrue(ok)
        self.assertEqual(launched["args"], [r"C:\Games\a b (x) & del.exe"])
        self.assertFalse(launched["shell"])

    def test_sleep_invalid_and_ok(self):
        ok, msg = actions.do_sleep(self.ctx, "abc")
        self.assertFalse(ok)
        ok, msg = actions.do_sleep(self.ctx, "0")
        self.assertTrue(ok)

    def test_sleep_stops_when_cancelled(self):
        self.ctx.cancelled_now = True
        ok, _ = actions.do_sleep(self.ctx, "5000")
        self.assertTrue(ok)  # 立即返回，不会真的等 5 秒

    def test_exit_requests_shutdown(self):
        ok, msg = actions.do_exit(self.ctx)
        self.assertTrue(ok)
        self.assertTrue(self.ctx.exited)

    def test_openurl_empty(self):
        ok, msg = actions.do_openurl(self.ctx, "")
        self.assertFalse(ok)
        self.assertIn("未指定", msg)

    def test_kill_empty(self):
        ok, msg = actions.do_kill(self.ctx, "")
        self.assertFalse(ok)
        self.assertIn("未指定", msg)

    def test_display_names(self):
        self.assertEqual(actions.display_name("resolution"), "改分辨率")
        self.assertEqual(actions.display_name("xyz"), "xyz")


class TestIccRunnerAction(unittest.TestCase):
    """第 31 轮：独立运行器的 ICC 动作（应用 / 恢复 / 旧参数拒绝）。

    全部 mock：_get_current_icc / _set_icc / 状态文件读写，绝不触碰真实
    显示器色彩管理；真实 ctypes 调用层用假 Win32 对象验证调用形态。
    """

    def setUp(self):
        self.ctx = _Ctx()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # 造一个真实存在的 .icc 文件（do_icc 会校验存在性与扩展名）
        self.icc_path = os.path.join(self.tmp.name, "new.icc")
        with open(self.icc_path, "w", encoding="utf-8") as f:
            f.write("fake-icc")
        # 状态文件重定向到临时目录（默认会写到 core/ 旁边）
        patcher = patch.object(actions, "_icc_state_path",
                               return_value=os.path.join(self.tmp.name, "st.json"))
        patcher.start()
        self.addCleanup(patcher.stop)

    # ── 应用 ──
    def test_apply_valid_file_records_previous(self):
        with patch.object(actions, "_get_current_icc", return_value=r"C:\old.icc"), \
             patch.object(actions, "_set_icc", return_value=(True, "ICC 已应用")) as set_mock:
            ok, msg = actions.do_icc(self.ctx, self.icc_path)
        self.assertTrue(ok)
        self.assertIn("已应用", msg)
        set_mock.assert_called_once_with(self.icc_path)
        self.assertEqual(actions._read_icc_state(), r"C:\old.icc")

    def test_apply_same_as_before_no_state_write(self):
        with patch.object(actions, "_get_current_icc", return_value=self.icc_path), \
             patch.object(actions, "_set_icc", return_value=(True, "ICC 已应用")):
            ok, _ = actions.do_icc(self.ctx, self.icc_path)
        self.assertTrue(ok)
        self.assertEqual(actions._read_icc_state(), "")

    def test_apply_dict_param(self):
        with patch.object(actions, "_get_current_icc", return_value=""), \
             patch.object(actions, "_set_icc", return_value=(True, "ok")) as set_mock:
            ok, _ = actions.do_icc(self.ctx, {"path": self.icc_path})
        self.assertTrue(ok)
        set_mock.assert_called_once_with(self.icc_path)

    def test_apply_missing_file(self):
        with patch.object(actions, "_set_icc") as set_mock:
            ok, msg = actions.do_icc(self.ctx, r"Z:\没有这个文件.icc")
        self.assertFalse(ok)
        self.assertIn("找不到", msg)
        set_mock.assert_not_called()

    def test_apply_wrong_extension(self):
        tmp = os.path.join(self.tmp.name, "note.txt")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("x")
        with patch.object(actions, "_set_icc") as set_mock:
            ok, msg = actions.do_icc(self.ctx, tmp)
        self.assertFalse(ok)
        self.assertIn("格式", msg)
        set_mock.assert_not_called()

    def test_apply_empty_param(self):
        ok, msg = actions.do_icc(self.ctx, "")
        self.assertFalse(ok)
        self.assertIn("未指定", msg)

    def test_apply_failure_reported(self):
        with patch.object(actions, "_get_current_icc", return_value=r"C:\old.icc"), \
             patch.object(actions, "_set_icc",
                          return_value=(False, "调色文件（ICC）加载失败。请确认文件有效且未被占用，然后重试。")):
            ok, msg = actions.do_icc(self.ctx, self.icc_path)
        self.assertFalse(ok)
        self.assertIn("加载失败", msg)
        # 失败不写状态（不留下「已应用」的假记录）
        self.assertEqual(actions._read_icc_state(), "")

    def test_state_write_failure_does_not_block_apply(self):
        with patch.object(actions, "_get_current_icc", return_value=r"C:\old.icc"), \
             patch.object(actions, "_set_icc", return_value=(True, "ok")), \
             patch.object(actions, "_write_icc_state", return_value=False):
            ok, msg = actions.do_icc(self.ctx, self.icc_path)
        self.assertTrue(ok)
        self.assertTrue(any(lvl == "warn" for lvl, _ in self.ctx.logs))

    # ── 恢复 ──
    def test_restore_records_previous(self):
        actions._write_icc_state(r"C:\old.icc")
        with patch.object(actions, "_set_icc", return_value=(True, "ok")) as set_mock:
            ok, msg = actions.do_icc(self.ctx, "restore")
        self.assertTrue(ok)
        self.assertIn("已恢复", msg)
        set_mock.assert_called_once_with(r"C:\old.icc")
        # 恢复后清掉记录，避免重复恢复
        self.assertEqual(actions._read_icc_state(), "")

    def test_restore_without_record_goes_system_default(self):
        with patch.object(actions, "_set_icc", return_value=(True, "ok")) as set_mock:
            ok, msg = actions.do_icc(self.ctx, "restore")
        self.assertTrue(ok)
        self.assertIn("系统默认", msg)
        set_mock.assert_called_once_with("")

    def test_restore_failure_reported(self):
        actions._write_icc_state(r"C:\old.icc")
        with patch.object(actions, "_set_icc",
                          return_value=(False, "恢复失败")):
            ok, msg = actions.do_icc(self.ctx, "restore")
        self.assertFalse(ok)
        self.assertIn("恢复原来的 ICC", msg)
        # 失败不清记录（下次还能再试）
        self.assertEqual(actions._read_icc_state(), r"C:\old.icc")

    # ── 旧参数 ──
    def test_legacy_on_off_rejected_honestly(self):
        for legacy in ("on", "off"):
            with patch.object(actions, "_set_icc") as set_mock:
                ok, msg = actions.do_icc(self.ctx, legacy)
            self.assertFalse(ok, legacy)
            self.assertIn("开启/关闭", msg)
            set_mock.assert_not_called()

    # ── 演练模式 ──
    def test_dry_run_skips_real_apply(self):
        ctx = _Ctx()
        ctx.dry_run = True
        with patch.object(actions, "_set_icc") as set_mock:
            ok, msg = actions.do_icc(ctx, r"C:\new.icc")
        self.assertTrue(ok)
        self.assertIn("演练模式", msg)
        set_mock.assert_not_called()

    # ── dispatch 路由 ──
    def test_dispatch_routes_icc(self):
        with patch.object(actions, "_get_current_icc", return_value=""), \
             patch.object(actions, "_set_icc", return_value=(True, "ok")):
            ok, msg = actions.dispatch(self.ctx, "icc", self.icc_path)
        self.assertTrue(ok)
        self.assertIn("已应用", msg)

    # ── 真实 ctypes 层（假 Win32，绝不碰真机） ──
    def test_ctypes_layer_apply_calls_set_icm_profile(self):
        """验证 _set_icc/_get_current_icc 的 Win32 调用形态与原型声明。"""
        fake_user32 = MagicMock()
        fake_gdi32 = MagicMock()
        fake_user32.GetDC.return_value = 0x1234
        fake_gdi32.SetICMProfileW.return_value = True
        with patch.object(actions.ctypes, "windll") as windll:
            windll.user32 = fake_user32
            windll.gdi32 = fake_gdi32
            ok, msg = actions._set_icc(r"C:\p.icc")
        self.assertTrue(ok, msg)
        fake_gdi32.SetICMProfileW.assert_called_once()
        args = fake_gdi32.SetICMProfileW.call_args[0]
        self.assertEqual(args[0], 0x1234)
        self.assertEqual(args[1], r"C:\p.icc")
        # 64 位原型必须声明（否则句柄被截成 32 位）
        self.assertEqual(fake_user32.GetDC.restype, ctypes.c_void_p)
        # 广播刷新消息
        fake_user32.PostMessageW.assert_called_once()

    def test_ctypes_layer_no_dc_returns_false(self):
        fake_user32 = MagicMock()
        fake_user32.GetDC.return_value = 0
        with patch.object(actions.ctypes, "windll") as windll:
            windll.user32 = fake_user32
            windll.gdi32 = MagicMock()
            ok, msg = actions._set_icc(r"C:\p.icc")
        self.assertFalse(ok)
        self.assertIn("无法连接显示器", msg)

    def test_ctypes_layer_get_current_reads_profile(self):
        fake_user32 = MagicMock()
        fake_gdi32 = MagicMock()
        fake_user32.GetDC.return_value = 0x1234
        fake_gdi32.GetICMProfileW.return_value = True
        with patch.object(actions.ctypes, "windll") as windll:
            windll.user32 = fake_user32
            windll.gdi32 = fake_gdi32
            with patch.object(actions.ctypes, "create_unicode_buffer",
                              return_value=SimpleNamespace(value=r"C:\cur.icc")):
                cur = actions._get_current_icc()
        self.assertEqual(cur, r"C:\cur.icc")
        fake_gdi32.GetICMProfileW.assert_called_once()
        fake_user32.ReleaseDC.assert_called_once()

    def test_ctypes_layer_get_current_failure_returns_empty(self):
        fake_user32 = MagicMock()
        fake_gdi32 = MagicMock()
        fake_user32.GetDC.return_value = 0x1234
        fake_gdi32.GetICMProfileW.return_value = False
        with patch.object(actions.ctypes, "windll") as windll:
            windll.user32 = fake_user32
            windll.gdi32 = fake_gdi32
            cur = actions._get_current_icc()
        self.assertEqual(cur, "")

    # ── 状态文件 ──
    def test_state_roundtrip_and_corrupt_file(self):
        self.assertTrue(actions._write_icc_state(r"C:\a.icc"))
        self.assertEqual(actions._read_icc_state(), r"C:\a.icc")
        self.assertTrue(actions._write_icc_state(""))
        self.assertEqual(actions._read_icc_state(), "")
        # 损坏文件安全回退（不抛异常）
        with open(actions._icc_state_path(), "w", encoding="utf-8") as f:
            f.write("{不是 json")
        self.assertEqual(actions._read_icc_state(), "")


class TestNoGuiDependency(unittest.TestCase):
    def test_import_does_not_pull_pyside6(self):
        """导出运行器会原样复制 core/actions.py，所以它必须与 Qt 彻底解耦"""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        code = (
            "import sys; sys.path.insert(0, r'%s');"
            "import core.actions;"
            "print('PYSIDE' if 'PySide6' in sys.modules else 'CLEAN')"
        ) % root
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, timeout=120
        )
        self.assertEqual(result.stdout.strip(), "CLEAN", result.stderr[-500:])

    def test_source_has_no_main_program_or_registry_dependencies(self):
        """第 31 轮护栏：actions.py 被复制进运行器包，用 AST 检查（绕过注释/
        docstring 里的说明文字）——导入必须只有标准库 + core.proc_text，
        且不许出现任何注册表写入 API。"""
        import ast
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "core", "actions.py"), "r",
                  encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)

        # 1) 导入白名单：标准库 + core.proc_text，无 PySide6 / winreg / 主程序模块
        # sys：打包后判定 sys.frozen，决定 ICC 原值记录落盘位置（exe 旁边
        # 而不是临时解包目录）。纯标准库，不引入新依赖。
        allowed_stdlib = {"ctypes", "json", "os", "subprocess", "sys",
                          "time", "webbrowser"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.assertIn(top, allowed_stdlib | {"core"},
                                  f"actions.py 不许导入 {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module == "core":
                    names = {a.name for a in node.names}
                    self.assertEqual(names, {"proc_text"},
                                     "actions.py 只许从 core 导入 proc_text")
                else:
                    top = module.split(".")[0]
                    self.assertIn(top, allowed_stdlib,
                                  f"actions.py 不许导入 {module}")

        # 2) 不许出现注册表写入/读取 API 调用
        called = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        for bad in ("SetValue", "CreateKey", "DeleteKey", "RegOpenKey",
                    "RegSetValue", "RegQueryValue", "RegDeleteValue"):
            self.assertNotIn(bad, called, f"actions.py 不许调用 {bad}")
        # 3) 不许调用 dispwin（ICC 已改为纯 API 自包含实现）
        self.assertFalse(any("dispwin" in c.lower() for c in called))


if __name__ == "__main__":
    unittest.main()


class TestKillProtection(unittest.TestCase):
    """第 69 轮：不允许结束系统关键进程（蓝屏级误操作）。"""

    def _run(self, name):
        import core.actions as actions
        ctx = MagicMock()
        with patch("core.proc_text.run_text") as run:
            ok, msg = actions.do_kill(ctx, name)
        return ok, msg, run

    def test_blocks_csrss(self):
        ok, msg, run = self._run("csrss.exe")
        self.assertFalse(ok)
        self.assertIn("关键进程", msg)
        run.assert_not_called()

    def test_blocks_lsass_case_insensitive(self):
        ok, _msg, run = self._run("LSASS.EXE")
        self.assertFalse(ok)
        run.assert_not_called()

    def test_blocks_winlogon(self):
        self.assertFalse(self._run("winlogon.exe")[0])

    def test_allows_normal_program(self):
        import core.actions as actions
        ctx = MagicMock()
        with patch("core.proc_text.run_text", return_value=(0, "", "")):
            ok, msg = actions.do_kill(ctx, "HwMonitor64.exe")
        self.assertTrue(ok, msg)

    def test_explorer_still_allowed(self):
        """重启资源管理器是合理需求，不能连坐禁掉。"""
        import core.actions as actions
        ctx = MagicMock()
        with patch("core.proc_text.run_text", return_value=(0, "", "")):
            ok, _msg = actions.do_kill(ctx, "explorer.exe")
        self.assertTrue(ok)
