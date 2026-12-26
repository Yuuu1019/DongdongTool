"""
core/runner_export 回归测试（导出「独立运行脚本」功能）。

覆盖纯逻辑：sanitize_base_name / validate_settings / build_rule /
render_bat / _valid_recorded_python / bundle_summary，
以及 build_bundle 的文件生成与失败分支（仅在临时目录写文件，绝不触碰真实系统设置）。

这些函数无 GUI 依赖、无系统设置写入，测试全程在测试进程内 + 临时目录完成。
"""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from core import actions as action_impl
from core import runner_export as re


class TestSanitizeBaseName(unittest.TestCase):
    def test_strips_illegal_chars_to_underscore(self):
        out = re.sanitize_base_name('a/b:c*?')
        # 非法字符全部被替换为下划线，且结果里不再含任何非法字符
        self.assertNotRegex(out, r'[<>:"/\\|?*\x00-\x1f]')
        self.assertEqual(out.count("_"), 4)  # / : * ? → 4 个下划线

    def test_empty_returns_default(self):
        self.assertEqual(re.sanitize_base_name(""), "dongyu-monitor")
        self.assertEqual(re.sanitize_base_name(None), "dongyu-monitor")
        self.assertEqual(re.sanitize_base_name("   "), "dongyu-monitor")

    def test_strips_leading_trailing_dots(self):
        self.assertEqual(re.sanitize_base_name("..name.."), "name")

    def test_caps_length_to_60(self):
        self.assertEqual(len(re.sanitize_base_name("x" * 200)), 60)

    def test_keeps_valid_name(self):
        self.assertEqual(re.sanitize_base_name("我的监控"), "我的监控")


class TestValidateSettings(unittest.TestCase):
    VALID = dict(
        targets=["notepad"],
        actions=[{"type": "run", "param": "x"}],
        interval=30,
        mode="once",
        log_level="error",
    )

    def _check(self, **kw):
        base = dict(self.VALID)
        base.update(kw)
        return re.validate_settings(**base)

    def test_valid_returns_no_errors(self):
        self.assertEqual(self._check(), [])

    def test_empty_targets(self):
        self.assertTrue(any("监控目标" in e for e in self._check(targets=[])))

    def test_blank_target_item(self):
        self.assertTrue(any("空项" in e for e in self._check(targets=["notepad", "  "])))

    def test_no_actions(self):
        self.assertTrue(any("没有可执行的动作" in e for e in self._check(actions=[])))

    def test_blocked_action_resolution_reported(self):
        errs = self._check(actions=[{"type": "resolution", "param": ""}])
        self.assertTrue(any("独立运行器无法执行" in e and "显示器模式" in e for e in errs))

    def test_blocked_action_cleanmem_reported(self):
        errs = self._check(actions=[{"type": "cleanmem"}])
        self.assertTrue(any("独立运行器无法执行" in e and "内存清理" in e for e in errs))

    def test_icc_action_allowed_with_path_param(self):
        """第 31 轮：icc 放行——路径参数可导出（运行器有自包含实现）"""
        errs = self._check(actions=[{"type": "icc", "param": r"C:\p.icc"}])
        self.assertEqual(errs, [])

    def test_icc_restore_param_allowed(self):
        errs = self._check(actions=[{"type": "icc", "param": "restore"}])
        self.assertEqual(errs, [])

    def test_icc_legacy_on_off_blocked_with_guidance(self):
        """旧「开启/关闭」参数运行器解析不了，导出时就拦下并给指引"""
        for legacy in ("on", "off"):
            errs = self._check(actions=[{"type": "icc", "param": legacy}])
            self.assertTrue(any("ICC 滤镜" in e and "开启/关闭" in e for e in errs),
                            f"{legacy} 应被拦截")

    def test_all_supported_actions_ok(self):
        errs = self._check(actions=[
            {"type": "run", "param": "x"},
            {"type": "kill", "param": "y"},
            {"type": "openurl", "param": "z"},
            {"type": "sleep", "param": "1"},
            {"type": "exit"},
            {"type": "icc", "param": r"C:\p.icc"},
            {"type": "icc", "param": "restore"},
        ])
        self.assertEqual(errs, [])

    def test_invalid_interval_none(self):
        self.assertTrue(any("扫描间隔" in e for e in self._check(interval=None)))

    def test_invalid_interval_string(self):
        self.assertTrue(any("扫描间隔" in e for e in self._check(interval="abc")))

    def test_interval_below_min(self):
        self.assertTrue(any("扫描间隔" in e for e in self._check(interval=0)))

    def test_interval_above_max(self):
        self.assertTrue(any("扫描间隔" in e for e in self._check(interval=4000)))

    def test_invalid_mode(self):
        self.assertTrue(any("运行方式" in e for e in self._check(mode="bogus")))

    def test_invalid_log_level(self):
        self.assertTrue(any("日志选项" in e for e in self._check(log_level="verbose")))

    def test_base_name_all_illegal_falls_back_no_error(self):
        # 全非法文件名会被 sanitize 回落到默认名，不应报「空」
        self.assertEqual(self._check(base_name="???"), [])

    def test_base_name_none_skips_check(self):
        self.assertEqual(self._check(base_name=None), [])


class TestBuildRule(unittest.TestCase):
    def _rule(self, condition="start", **kw):
        base = dict(
            name="监控A",
            targets=["notepad", "calc"],
            condition=condition,
            actions=[{"type": "run", "param": "x"}, {"type": "kill"}],
            interval=30,
            mode="loop",
            log_level="full",
        )
        base.update(kw)
        return re.build_rule(**base)

    def test_structure(self):
        r = self._rule()
        self.assertEqual(r["kind"], re.BUNDLE_FORMAT)
        self.assertEqual(r["format_version"], re.BUNDLE_VERSION)
        self.assertEqual(r["name"], "监控A")
        self.assertEqual(r["targets"], ["notepad", "calc"])
        self.assertEqual(r["interval"], 30)
        self.assertEqual(r["mode"], "loop")
        self.assertEqual(r["log_level"], "full")
        self.assertEqual(r["debounce_samples"], 2)
        self.assertEqual(r["min_trigger_gap"], 30)

    def test_condition_close_maps(self):
        self.assertEqual(self._rule(condition="close")["condition"], "close")

    def test_condition_default_is_start(self):
        self.assertEqual(self._rule(condition="start")["condition"], "start")
        self.assertEqual(self._rule(condition="garbage")["condition"], "start")

    def test_targets_stripped_and_blank_dropped(self):
        r = re.build_rule(
            name="x", targets=["  notepad  ", ""], condition="start",
            actions=[{"type": "run"}], interval=10, mode="once", log_level="off",
        )
        self.assertEqual(r["targets"], ["notepad"])

    def test_actions_typed_and_extra_dropped(self):
        r = self._rule(actions=[{"type": "run", "param": "p", "extra": "z"}])
        self.assertEqual(r["actions"], [{"type": "run", "param": "p"}])


class TestValidRecordedPython(unittest.TestCase):
    def test_rejects_quote(self):
        self.assertEqual(re._valid_recorded_python('C:\\"py\\python.exe'), "")

    def test_rejects_percent(self):
        self.assertEqual(re._valid_recorded_python("C:\\py%python.exe"), "")

    def test_rejects_ampersand(self):
        self.assertEqual(re._valid_recorded_python("C:\\py&python.exe"), "")

    def test_rejects_pipe(self):
        self.assertEqual(re._valid_recorded_python("C:\\py|python.exe"), "")

    def test_accepts_clean(self):
        self.assertEqual(
            re._valid_recorded_python("C:\\py\\python.exe"),
            "C:\\py\\python.exe",
        )

    def test_empty(self):
        self.assertEqual(re._valid_recorded_python(""), "")


class TestRenderBat(unittest.TestCase):
    def test_once_uses_python_exe(self):
        bat = re.render_bat("once", python_exe=None)
        self.assertIn("python.exe", bat)
        self.assertNotIn("pythonw.exe", bat)

    def test_tray_uses_pythonw_exe(self):
        bat = re.render_bat("tray", python_exe=None)
        self.assertIn("pythonw.exe", bat)

    def test_crlf_line_endings(self):
        bat = re.render_bat("once", python_exe=None)
        self.assertIn("\r\n", bat)

    def test_recorded_py_honored(self):
        # 仅当该路径在磁盘上真实存在时才会写进 BAT（render_bat 的护栏）
        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as tmp:
            clean = tmp.name
        try:
            bat = re.render_bat("once", python_exe=clean)
            self.assertIn(clean, bat)
        finally:
            os.unlink(clean)

    def test_invalid_recorded_py_dropped(self):
        bad = "C:\\me%python.exe"
        bat = re.render_bat("once", python_exe=bad)
        self.assertNotIn(bad, bat)

    def test_template_only_no_unexpected_tokens(self):
        bat = re.render_bat("once", python_exe="C:\\py\\python.exe")
        self.assertIn("Python was not found", bat)
        self.assertIn("dongyu_runner.py", bat)


class TestBundleSummary(unittest.TestCase):
    def test_once(self):
        self.assertEqual(re.bundle_summary("once", "off"), "一次性执行器")

    def test_loop(self):
        self.assertEqual(re.bundle_summary("loop", "off"), "后台监控运行器")

    def test_tray(self):
        self.assertEqual(re.bundle_summary("tray", "error"), "后台监控运行器 + 托盘控制")


class TestBuildBundle(unittest.TestCase):
    def _rule(self, **kw):
        base = dict(
            name="测试监控",
            targets=["notepad"],
            condition="start",
            actions=[{"type": "run", "param": "x"}],
            interval=30,
            mode="once",
            log_level="error",
        )
        base.update(kw)
        return base

    def _as_relative(self, files, tail):
        return any(f.replace("\\", "/").endswith(tail) for f in files)

    def test_success_creates_files(self):
        with tempfile.TemporaryDirectory() as d:
            res = re.build_bundle(d, self._rule(), base_name="mytest")
            self.assertTrue(res["ok"], res.get("errors"))
            names = [os.path.basename(f) for f in res["files"]]
            self.assertIn("mytest.bat", names)
            self.assertIn("使用说明.txt", names)
            self.assertTrue(self._as_relative(res["files"], "runner/rule.json"))
            self.assertTrue(self._as_relative(res["files"], "runner/dongyu_runner.py"))
            self.assertTrue(os.path.isfile(res["bat"]))

    def test_validation_error_returns_not_ok(self):
        with tempfile.TemporaryDirectory() as d:
            res = re.build_bundle(d, self._rule(targets=[]))
            self.assertFalse(res["ok"])
            self.assertTrue(res["errors"])

    def test_missing_runner_template_returns_error(self):
        orig = re.RUNNER_ENTRY
        re.RUNNER_ENTRY = os.path.join(tempfile.gettempdir(), "no_such_runner_xyz.py")
        try:
            with tempfile.TemporaryDirectory() as d:
                res = re.build_bundle(d, self._rule())
                self.assertFalse(res["ok"])
                self.assertTrue(any("运行器模板缺失" in e for e in res["errors"]))
        finally:
            re.RUNNER_ENTRY = orig

    def test_icc_rule_bundle_success_and_rule_preserved(self):
        """第 31 轮：含 icc 动作的规则可完整导出，rule.json 原样保留 icc 参数。"""
        import json as _json
        with tempfile.TemporaryDirectory() as d:
            rule = self._rule(actions=[
                {"type": "icc", "param": r"C:\p.icc"},
                {"type": "icc", "param": "restore"},
            ])
            res = re.build_bundle(d, rule, base_name="iccmon")
            self.assertTrue(res["ok"], res.get("errors"))
            rule_path = [f for f in res["files"]
                         if f.replace("\\", "/").endswith("runner/rule.json")][0]
            with open(rule_path, "r", encoding="utf-8") as f:
                saved = _json.load(f)
            self.assertEqual(
                saved["actions"],
                [{"type": "icc", "param": r"C:\p.icc"},
                 {"type": "icc", "param": "restore"}],
            )
            # 运行器侧（dongyu_runner.load_rule）不会再拦截 icc
            self.assertEqual(
                action_impl.runner_unsupported(saved["actions"]), []
            )

    def test_icc_legacy_param_bundle_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            res = re.build_bundle(d, self._rule(
                actions=[{"type": "icc", "param": "on"}]))
            self.assertFalse(res["ok"])
            self.assertTrue(any("ICC 滤镜" in e for e in res["errors"]))


class _IccCtx:
    """do_icc 需要的最小 ActionContext（测试专用，绝不触碰真实 ICC）"""

    dry_run = False

    def cancelled(self):
        return False

    def log(self, level, msg):
        pass

    def request_exit(self):
        pass


class TestBundleIccState(unittest.TestCase):
    """第 34 轮：导出时随 bundle 重置 icc_previous.json（运行器包内 ICC 原值记录）。

    运行器把「应用前的原值」写在 actions.py 旁边的 icc_previous.json
    （core/actions.py::_icc_state_path 按模块位置解析）。导出向导允许选择
    任意已存在目录（默认桌面），复用目录时旧 bundle/旧规则运行后留下的记录
    不会自动清掉——残留 previous 会让「恢复 ICC 滤镜」恢复出错误的色彩配置。
    导出即新部署，build_bundle 必须把该文件重置为明确的「无记录」初始态。

    全程临时目录 + mock Win32 层（_set_icc/_get_current_icc），绝不真实应用 ICC。
    """

    def _rule(self, **kw):
        base = dict(
            name="测试监控",
            targets=["notepad"],
            condition="start",
            actions=[{"type": "run", "param": "x"}],
            interval=30,
            mode="once",
            log_level="error",
        )
        base.update(kw)
        return base

    def _state_path(self, out_dir):
        return os.path.join(out_dir, "runner", "core",
                            action_impl.ICC_STATE_FILENAME)

    def _read_state(self, out_dir):
        with open(self._state_path(out_dir), "r", encoding="utf-8") as f:
            return json.load(f)

    def test_fresh_bundle_writes_no_record_state(self):
        """新导出必须带上明确的「无记录」初始态（bundle 内容确定性）"""
        with tempfile.TemporaryDirectory() as d:
            res = re.build_bundle(d, self._rule(), base_name="m")
            self.assertTrue(res["ok"], res.get("errors"))
            state_path = self._state_path(d)
            self.assertTrue(os.path.isfile(state_path))
            self.assertIn(
                state_path.replace("\\", "/"),
                [f.replace("\\", "/") for f in res["files"]],
            )
            self.assertEqual(self._read_state(d), {"previous": ""})

    def test_state_written_even_without_icc_actions(self):
        """没有 icc 动作也写：顺手清掉同目录旧规则可能留下的记录"""
        with tempfile.TemporaryDirectory() as d:
            res = re.build_bundle(d, self._rule(), base_name="m")
            self.assertTrue(res["ok"], res.get("errors"))
            self.assertEqual(self._read_state(d), {"previous": ""})

    def test_reexport_resets_stale_record(self):
        """复用导出目录：旧 bundle 运行后留下的 previous 必须被重置"""
        with tempfile.TemporaryDirectory() as d:
            # 第一次导出（含 icc 动作），随后模拟运行器 apply 后写下的记录
            first = re.build_bundle(
                d, self._rule(actions=[{"type": "icc", "param": r"C:\p.icc"}]),
                base_name="m")
            self.assertTrue(first["ok"], first.get("errors"))
            with open(self._state_path(d), "w", encoding="utf-8") as f:
                json.dump({"previous": r"C:\旧配置.icc"}, f, ensure_ascii=False)
            # 第二次导出到同一目录（用户改完规则重新导出）。
            # 第 36 轮起复用目录必须显式 replace_existing=True（默认拒绝
            # 静默覆写），重置语义不变。
            second = re.build_bundle(
                d, self._rule(actions=[
                    {"type": "icc", "param": r"C:\q.icc"},
                    {"type": "icc", "param": "restore"},
                ]),
                base_name="m", replace_existing=True)
            self.assertTrue(second["ok"], second.get("errors"))
            self.assertEqual(self._read_state(d), {"previous": ""})

    def test_corrupt_stale_state_also_reset(self):
        """损坏的旧状态文件（非 JSON 垃圾）同样被重置，不继承垃圾内容"""
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "runner", "core"), exist_ok=True)
            with open(self._state_path(d), "w", encoding="utf-8") as f:
                f.write("这不是 JSON")
            res = re.build_bundle(d, self._rule(), base_name="m")
            self.assertTrue(res["ok"], res.get("errors"))
            self.assertEqual(self._read_state(d), {"previous": ""})

    def test_state_path_colocated_with_actions_module(self):
        """状态文件必须落在运行器包里 actions.py 旁边（_icc_state_path 同位置）"""
        with tempfile.TemporaryDirectory() as d:
            res = re.build_bundle(d, self._rule(), base_name="m")
            self.assertTrue(res["ok"], res.get("errors"))
            copies = [f for f in res["files"]
                      if f.replace("\\", "/").endswith("runner/core/actions.py")]
            self.assertEqual(len(copies), 1)
            self.assertEqual(
                os.path.dirname(copies[0]),
                os.path.dirname(self._state_path(d)),
            )

    def test_runner_reads_initial_state_as_no_record(self):
        """运行器视角：导出的初始态被 _read_icc_state 读作「无记录」"""
        with tempfile.TemporaryDirectory() as d:
            res = re.build_bundle(d, self._rule(), base_name="m")
            self.assertTrue(res["ok"], res.get("errors"))
            with patch.object(action_impl, "_icc_state_path",
                              return_value=self._state_path(d)):
                self.assertEqual(action_impl._read_icc_state(), "")

    def test_restore_with_bundle_initial_state_falls_back_to_default(self):
        """「恢复 ICC 滤镜」读到导出初始态 → 恢复系统默认，不炸也不乱恢复"""
        with tempfile.TemporaryDirectory() as d:
            res = re.build_bundle(d, self._rule(), base_name="m")
            self.assertTrue(res["ok"], res.get("errors"))
            with patch.object(action_impl, "_icc_state_path",
                              return_value=self._state_path(d)), \
                    patch.object(action_impl, "_set_icc",
                                 return_value=(True, "ok")) as set_mock, \
                    patch.object(action_impl, "_write_icc_state",
                                 return_value=True):
                ok, msg = action_impl.do_icc(_IccCtx(), "restore")
            self.assertTrue(ok)
            self.assertIn("系统默认", msg)
            set_mock.assert_called_once_with("")

    def test_stale_record_would_have_restored_wrong_profile(self):
        """对照证据：若导出不重置，残留记录会让 restore 恢复出错误配置文件。

        这正是第 34 轮重置策略要防住的场景（见 test_reexport_resets_stale_record）。
        """
        with tempfile.TemporaryDirectory() as d:
            res = re.build_bundle(d, self._rule(), base_name="m")
            self.assertTrue(res["ok"], res.get("errors"))
            with open(self._state_path(d), "w", encoding="utf-8") as f:
                json.dump({"previous": r"C:\旧配置.icc"}, f, ensure_ascii=False)
            with patch.object(action_impl, "_icc_state_path",
                              return_value=self._state_path(d)), \
                    patch.object(action_impl, "_set_icc",
                                 return_value=(True, "ok")) as set_mock, \
                    patch.object(action_impl, "_write_icc_state",
                                 return_value=True):
                ok, _ = action_impl.do_icc(_IccCtx(), "restore")
            self.assertTrue(ok)
            set_mock.assert_called_once_with(r"C:\旧配置.icc")

    def test_readme_lists_state_file(self):
        """使用说明的文件清单必须诚实列出该状态文件（它在每个 bundle 里）"""
        with tempfile.TemporaryDirectory() as d:
            res = re.build_bundle(d, self._rule(), base_name="m")
            self.assertTrue(res["ok"], res.get("errors"))
            readme = [f for f in res["files"]
                      if f.replace("\\", "/").endswith("使用说明.txt")][0]
            with open(readme, "r", encoding="utf-8") as f:
                text = f.read()
            self.assertIn(action_impl.ICC_STATE_FILENAME, text)


class TestBundleReuse(unittest.TestCase):
    """第 36 轮：复用导出目录的检测、干净重建与拒绝策略。

    背景：导出向导默认目标目录是桌面且允许任选已存在目录，旧行为只覆盖
    自身文件清单，会留下旧 bundle 残留（旧名启动器 / 跨版本模块 /
    运行时 STOP 与锁文件），用户可能双击到旧启动器；向正在运行的部署
    覆写还会重置其待恢复的 ICC 原值记录。治本：服务层可识别已有 bundle、
    默认拒绝静默覆写、显式替换才干净重建（只删能肯定是自家生成的文件）、
    运行中的部署直接拒绝。

    全程临时目录，绝不触碰真实导出目录或系统设置。
    """

    def _rule(self, **kw):
        base = dict(
            name="测试监控",
            targets=["notepad"],
            condition="start",
            actions=[{"type": "run", "param": "x"}],
            interval=30,
            mode="once",
            log_level="error",
        )
        base.update(kw)
        return base

    def _bat_with_marker(self):
        return "@echo off\r\n\"%PY%\" \"%HERE%runner\\dongyu_runner.py\" %*\r\n"

    # ── has_existing_bundle ──
    def test_has_existing_bundle_false_for_fresh_or_missing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(re.has_existing_bundle(d))
            self.assertFalse(re.has_existing_bundle(""))
            self.assertFalse(re.has_existing_bundle(None))
            missing = os.path.join(d, "no_such_dir")
            self.assertFalse(re.has_existing_bundle(missing))

    def test_has_existing_bundle_false_for_unrelated_files(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "我的文档.txt"), "w") as f:
                f.write("x")
            with open(os.path.join(d, "user.bat"), "w") as f:
                f.write("@echo off\r\necho hi\r\n")
            os.makedirs(os.path.join(d, "runner", "logs"))
            self.assertFalse(re.has_existing_bundle(d))

    def test_has_existing_bundle_true_by_runner_entry(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "runner"))
            with open(os.path.join(d, "runner", "dongyu_runner.py"), "w") as f:
                f.write("# runner")
            self.assertTrue(re.has_existing_bundle(d))

    def test_has_existing_bundle_true_by_rule_kind(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "runner"))
            with open(os.path.join(d, "runner", "rule.json"), "w") as f:
                json.dump({"kind": re.BUNDLE_FORMAT}, f)
            self.assertTrue(re.has_existing_bundle(d))

    def test_has_existing_bundle_corrupt_rule_is_conservative(self):
        """损坏的 rule.json 也按已有 bundle 处理——宁可多问一次不静默覆写"""
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "runner"))
            with open(os.path.join(d, "runner", "rule.json"), "w") as f:
                f.write("这不是 JSON")
            self.assertTrue(re.has_existing_bundle(d))

    # ── bundle_running ──
    def test_bundle_running_false_without_lock(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(re.bundle_running(d))
            self.assertFalse(re.bundle_running(os.path.join(d, "nope")))

    def test_bundle_running_false_for_dead_pid(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "runner"))
            lock = os.path.join(d, "runner", re.BUNDLE_LOCK_NAME)
            with open(lock, "w") as f:
                f.write("424242")
            with patch.object(re, "_pid_alive", return_value=False):
                self.assertFalse(re.bundle_running(d))

    def test_bundle_running_true_for_live_other_pid(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "runner"))
            lock = os.path.join(d, "runner", re.BUNDLE_LOCK_NAME)
            with open(lock, "w") as f:
                f.write("4242")
            with patch.object(re, "_pid_alive", return_value=True):
                self.assertTrue(re.bundle_running(d))

    def test_bundle_running_false_for_own_pid(self):
        """锁里是当前进程（导出进程自己）不算「监控正在运行」"""
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "runner"))
            lock = os.path.join(d, "runner", re.BUNDLE_LOCK_NAME)
            with open(lock, "w") as f:
                f.write(str(os.getpid()))
            self.assertFalse(re.bundle_running(d))

    def test_bundle_running_corrupt_lock_is_false(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "runner"))
            with open(os.path.join(d, "runner", re.BUNDLE_LOCK_NAME), "w") as f:
                f.write("not-a-pid")
            self.assertFalse(re.bundle_running(d))

    # ── stale_bundle_files ──
    def test_stale_empty_for_fresh_dir(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(re.stale_bundle_files(d), [])
            self.assertEqual(re.stale_bundle_files(os.path.join(d, "nope")), [])

    def test_stale_lists_old_bat_by_content_marker(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.path.join(d, "old-monitor.bat")
            with open(old, "w") as f:
                f.write(self._bat_with_marker())
            stale = re.stale_bundle_files(d)
            self.assertIn(old, stale)

    def test_stale_never_touches_user_own_bat(self):
        """用户自己的 .bat（不含运行器路径标记）绝不会被列进去"""
        with tempfile.TemporaryDirectory() as d:
            user_bat = os.path.join(d, "我的脚本.bat")
            with open(user_bat, "w") as f:
                f.write("@echo off\r\necho 你好\r\n")
            other = os.path.join(d, "notes.txt")
            with open(other, "w") as f:
                f.write("x")
            self.assertEqual(re.stale_bundle_files(d), [])

    def test_stale_lists_runtime_files(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "runner"))
            stop = os.path.join(d, "runner", "STOP")
            lock = os.path.join(d, "runner", ".runner.lock")
            for p in (stop, lock):
                with open(p, "w") as f:
                    f.write("x")
            stale = re.stale_bundle_files(d)
            self.assertIn(stop, stale)
            self.assertIn(lock, stale)

    def test_stale_lists_non_manifest_core_files_only(self):
        """runner/core 里只列不在本次清单内的文件；清单文件一律保留"""
        with tempfile.TemporaryDirectory() as d:
            core = os.path.join(d, "runner", "core")
            os.makedirs(core)
            keep = {
                "__init__.py", "actions.py", "proc_text.py",
                action_impl.ICC_STATE_FILENAME,
            }
            for name in keep:
                with open(os.path.join(core, name), "w") as f:
                    f.write("x")
            stale_mod = os.path.join(core, "legacy_module.py")
            with open(stale_mod, "w") as f:
                f.write("# 上一个版本残留")
            stale = re.stale_bundle_files(d)
            self.assertIn(stale_mod, stale)
            for name in keep:
                self.assertNotIn(os.path.join(core, name), stale)

    def test_stale_keeps_logs(self):
        """logs 目录里的日志一律保留（历史证据）"""
        with tempfile.TemporaryDirectory() as d:
            logs = os.path.join(d, "runner", "logs")
            os.makedirs(logs)
            log = os.path.join(logs, "m.log")
            with open(log, "w") as f:
                f.write("old log")
            self.assertEqual(re.stale_bundle_files(d), [])

    def test_clean_removes_and_keeps_rest(self):
        with tempfile.TemporaryDirectory() as d:
            old_bat = os.path.join(d, "old.bat")
            with open(old_bat, "w") as f:
                f.write(self._bat_with_marker())
            user_bat = os.path.join(d, "mine.bat")
            with open(user_bat, "w") as f:
                f.write("@echo off\r\necho mine\r\n")
            os.makedirs(os.path.join(d, "runner", "logs"))
            log = os.path.join(d, "runner", "logs", "m.log")
            with open(log, "w") as f:
                f.write("keep me")
            os.makedirs(os.path.join(d, "runner", "core"))
            stale_mod = os.path.join(d, "runner", "core", "old_mod.py")
            with open(stale_mod, "w") as f:
                f.write("# stale")

            removed = re.clean_stale_bundle(d)
            self.assertIn(old_bat, removed)
            self.assertIn(stale_mod, removed)
            self.assertFalse(os.path.exists(old_bat))
            self.assertFalse(os.path.exists(stale_mod))
            # 用户文件与日志原样保留
            self.assertTrue(os.path.exists(user_bat))
            self.assertTrue(os.path.exists(log))

    def test_clean_missing_dir_returns_empty(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(
                re.clean_stale_bundle(os.path.join(d, "nope")), [])

    # ── build_bundle 复用策略 ──
    def test_reexport_refused_without_replace_flag(self):
        """默认拒绝静默覆写：已有 bundle + replace_existing=False → 拒绝"""
        with tempfile.TemporaryDirectory() as d:
            first = re.build_bundle(d, self._rule(), base_name="m")
            self.assertTrue(first["ok"], first.get("errors"))
            old_bat = os.path.join(d, "m.bat")
            with open(old_bat, "r", encoding="utf-8", errors="ignore") as f:
                before = f.read()
            # 放一个旧名启动器和残留模块，验证拒绝时它们原样不动
            legacy_bat = os.path.join(d, "legacy.bat")
            with open(legacy_bat, "w") as f:
                f.write(self._bat_with_marker())
            core = os.path.join(d, "runner", "core")
            stale_mod = os.path.join(core, "old_mod.py")
            with open(stale_mod, "w") as f:
                f.write("# stale")

            second = re.build_bundle(d, self._rule(), base_name="m2")
            self.assertFalse(second["ok"])
            self.assertTrue(any(re.EXISTING_BUNDLE_ERROR in e
                                for e in second["errors"]))
            # 旧文件一个都没动
            with open(old_bat, "r", encoding="utf-8", errors="ignore") as f:
                self.assertEqual(f.read(), before)
            self.assertTrue(os.path.exists(legacy_bat))
            self.assertTrue(os.path.exists(stale_mod))
            self.assertFalse(os.path.exists(os.path.join(d, "m2.bat")))

    def test_reexport_with_replace_cleans_stale(self):
        """显式替换：干净重建——旧名启动器/残留模块被清，日志保留"""
        with tempfile.TemporaryDirectory() as d:
            first = re.build_bundle(d, self._rule(), base_name="old")
            self.assertTrue(first["ok"], first.get("errors"))
            legacy_bat = os.path.join(d, "old.bat")
            self.assertTrue(os.path.exists(legacy_bat))
            core = os.path.join(d, "runner", "core")
            stale_mod = os.path.join(core, "old_mod.py")
            with open(stale_mod, "w") as f:
                f.write("# stale")
            stop = os.path.join(d, "runner", "STOP")
            with open(stop, "w") as f:
                f.write("stop")
            log = os.path.join(d, "runner", "logs", "keep.log")
            with open(log, "w") as f:
                f.write("keep me")

            second = re.build_bundle(d, self._rule(), base_name="new",
                                     replace_existing=True)
            self.assertTrue(second["ok"], second.get("errors"))
            # 新 bundle 完整
            self.assertTrue(os.path.exists(os.path.join(d, "new.bat")))
            self.assertTrue(os.path.exists(
                os.path.join(d, "runner", "dongyu_runner.py")))
            # 旧残留被清
            self.assertFalse(os.path.exists(legacy_bat))
            self.assertFalse(os.path.exists(stale_mod))
            self.assertFalse(os.path.exists(stop))
            # cleaned 清单如实报告
            cleaned = [p.replace("\\", "/") for p in second["cleaned"]]
            self.assertIn(legacy_bat.replace("\\", "/"), cleaned)
            self.assertIn(stale_mod.replace("\\", "/"), cleaned)
            # 日志保留
            self.assertTrue(os.path.exists(log))

    def test_reexport_running_bundle_refused(self):
        """监控正在运行（锁里是活 PID）：拒绝替换并指路 /stop"""
        with tempfile.TemporaryDirectory() as d:
            first = re.build_bundle(d, self._rule(), base_name="m")
            self.assertTrue(first["ok"], first.get("errors"))
            lock = os.path.join(d, "runner", re.BUNDLE_LOCK_NAME)
            with open(lock, "w") as f:
                f.write("4242")
            with patch.object(re, "_pid_alive", return_value=True):
                second = re.build_bundle(d, self._rule(), base_name="m2",
                                         replace_existing=True)
                self.assertFalse(second["ok"])
                self.assertTrue(any(re.RUNNING_BUNDLE_ERROR in e
                                    for e in second["errors"]))
            self.assertFalse(os.path.exists(os.path.join(d, "m2.bat")))

    def test_replace_flag_on_fresh_dir_is_fine(self):
        """新目录带 replace_existing=True 也应正常（干净重建是空操作）"""
        with tempfile.TemporaryDirectory() as d:
            res = re.build_bundle(d, self._rule(), base_name="m",
                                  replace_existing=True)
            self.assertTrue(res["ok"], res.get("errors"))
            self.assertEqual(res["cleaned"], [])

    def test_reexport_same_name_replaces_launcher(self):
        """同名重导出：旧启动器被替换为新内容（双保险：先清后写）"""
        with tempfile.TemporaryDirectory() as d:
            first = re.build_bundle(d, self._rule(), base_name="m")
            self.assertTrue(first["ok"], first.get("errors"))
            bat = os.path.join(d, "m.bat")
            with open(bat, "a", encoding="utf-8") as f:
                f.write("\r\nrem 旧导出留下的尾巴\r\n")
            second = re.build_bundle(d, self._rule(), base_name="m",
                                     replace_existing=True)
            self.assertTrue(second["ok"], second.get("errors"))
            with open(bat, "r", encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("旧导出留下的尾巴", text)

    # ── 暂不支持清单单一事实来源 ──
    def test_export_unsupported_names_matches_capabilities(self):
        names = re.export_unsupported_names()
        expected = [action_impl.display_name(t)
                    for t, cap in action_impl.ACTION_CAPABILITIES.items()
                    if not cap.get("runner")]
        self.assertEqual(names, expected)
        # icc 第 31 轮已放行，绝不允许再出现在「不支持」清单里
        self.assertNotIn("ICC 滤镜", names)
        for name in ("改分辨率", "监视器", "清理内存"):
            self.assertIn(name, names)


if __name__ == "__main__":
    unittest.main()
