"""
启动器路径 / 进程查询测试

安全前提：
- 全程用 fake psutil 模拟进程列表，**不读取、不启动、不结束任何真实进程**。
- 文件校验用临时文件，不触碰用户真实文件。
- GUI 部分用 offscreen 平台 + mock QFileDialog，不弹真实对话框。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import proc_query  # noqa: E402
from core.detector import ProcessDetector  # noqa: E402
from core.profile import Profile  # noqa: E402


# ────────────────────────── fake psutil ──────────────────────────
class _FakeProc:
    """同时提供 info 字典与 name()，覆盖 psutil 的两种取法。"""

    def __init__(self, name, raise_on_name=False):
        # 模拟「无权限」：info 里取不到名字，只能走 name()，而 name() 抛异常。
        # 这正好复现 psutil 对受限进程的行为（AccessDenied 在取名时才暴露）。
        self.info = {} if raise_on_name else {"name": name}
        self._name = name
        self._raise = raise_on_name

    def name(self):
        if self._raise:
            raise RuntimeError("模拟 AccessDenied")
        return self._name


class _FakePsutil:
    class AccessDenied(Exception):
        pass

    class NoSuchProcess(Exception):
        pass

    class ZombieProcess(Exception):
        pass

    def __init__(self, procs):
        self._procs = procs

    def process_iter(self, attrs=None):
        return list(self._procs)


def _psutil_with(*names):
    return _FakePsutil([_FakeProc(n) for n in names])


# ────────────────────────── 归一化 ──────────────────────────
class TestNormalize(unittest.TestCase):
    def test_path_to_basename(self):
        self.assertEqual(proc_query.normalize_proc_name(r"C:\Games\Delta Force\launcher.exe"),
                         "launcher.exe")
        self.assertEqual(proc_query.normalize_proc_name("C:/Games/foo.exe"), "foo.exe")

    def test_plain_name_unchanged(self):
        self.assertEqual(proc_query.normalize_proc_name("notepad.exe"), "notepad.exe")
        self.assertEqual(proc_query.normalize_proc_name("notepad"), "notepad")

    def test_strips_quotes_and_spaces(self):
        self.assertEqual(proc_query.normalize_proc_name('  "foo.exe" '), "foo.exe")

    def test_empty(self):
        self.assertEqual(proc_query.normalize_proc_name(""), "")
        self.assertEqual(proc_query.normalize_proc_name(None), "")

    def test_is_path_like(self):
        self.assertTrue(proc_query.is_path_like(r"C:\a\b.exe"))
        self.assertTrue(proc_query.is_path_like("a/b.exe"))
        self.assertFalse(proc_query.is_path_like("notepad.exe"))

    def test_split_proc_field(self):
        self.assertEqual(proc_query.split_proc_field("a.exe; b.exe ;a.exe"),
                         ["a.exe", "b.exe"])
        self.assertEqual(proc_query.split_proc_field(""), [])


# ────────────────────────── 校验 ──────────────────────────
class TestValidate(unittest.TestCase):
    def test_empty_is_ok(self):
        v = proc_query.validate_target("")
        self.assertTrue(v["ok"])
        self.assertEqual(v["kind"], "empty")
        self.assertEqual(v["status"], proc_query.ST_EMPTY)

    def test_plain_name_ok(self):
        v = proc_query.validate_target("notepad.exe")
        self.assertTrue(v["ok"])
        self.assertEqual(v["name"], "notepad.exe")

    def test_existing_file_ok(self):
        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as f:
            p = f.name
        try:
            v = proc_query.validate_target(p)
            self.assertTrue(v["ok"])
            self.assertEqual(v["kind"], "path")
            self.assertEqual(v["name"], os.path.basename(p))
        finally:
            os.unlink(p)

    def test_missing_file_reports_friendly_message(self):
        v = proc_query.validate_target(r"C:\no\such\dir\game.exe")
        self.assertFalse(v["ok"])
        self.assertEqual(v["status"], proc_query.ST_NOT_FOUND)
        self.assertIn("game.exe", v["message"])
        self.assertTrue(v["suggestion"])  # 必须给出处理建议

    def test_garbage_input(self):
        v = proc_query.validate_target("////")
        # 归一化后为空 → 视为无法识别，且必须给建议
        self.assertFalse(v["ok"])
        self.assertTrue(v["suggestion"])


# ────────────────────────── 状态查询 ──────────────────────────
class TestQueryStatus(unittest.TestCase):
    def test_running_and_stopped(self):
        with patch.object(proc_query, "psutil", _psutil_with("game.exe", "helper.exe")):
            res = proc_query.query_status(["game.exe", "absent.exe"])
        self.assertEqual(res[0]["status"], proc_query.ST_RUNNING)
        self.assertTrue(res[0]["running"])
        self.assertEqual(res[1]["status"], proc_query.ST_STOPPED)
        self.assertFalse(res[1]["running"])
        self.assertTrue(res[1]["suggestion"])

    def test_path_input_normalized_before_match(self):
        """★ 传完整路径也必须能匹配上——这正是新增本模块的关键原因。"""
        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as f:
            p = f.name
        try:
            with patch.object(proc_query, "psutil",
                              _psutil_with(os.path.basename(p))):
                res = proc_query.query_status([p])
            self.assertTrue(res[0]["running"])
        finally:
            os.unlink(p)

    def test_missing_path_is_reported_not_guessed(self):
        """文件已不存在时，明确报「找不到文件」，而不是假装去查进程。"""
        with patch.object(proc_query, "psutil", _psutil_with("launcher.exe")):
            res = proc_query.query_status([r"C:\no\such\launcher.exe"])
        self.assertEqual(res[0]["status"], proc_query.ST_NOT_FOUND)
        self.assertTrue(res[0]["suggestion"])

    def test_omit_exe_suffix(self):
        with patch.object(proc_query, "psutil", _psutil_with("notepad.exe")):
            res = proc_query.query_status(["notepad"])
        self.assertTrue(res[0]["running"])

    def test_permission_denied_process_is_skipped(self):
        """单个进程无权限时跳过，不能让整次查询失败。"""
        fake = _FakePsutil([_FakeProc("secret.exe", raise_on_name=True),
                            _FakeProc("game.exe")])
        with patch.object(proc_query, "psutil", fake):
            res = proc_query.query_status(["game.exe", "secret.exe"])
        self.assertTrue(res[0]["running"])
        self.assertFalse(res[1]["running"])

    def test_psutil_total_failure_reports_unknown(self):
        class _Boom:
            class AccessDenied(Exception):
                pass

            class NoSuchProcess(Exception):
                pass

            class ZombieProcess(Exception):
                pass

            def process_iter(self, attrs=None):
                raise RuntimeError("模拟 psutil 整体失败")

        with patch.object(proc_query, "psutil", _Boom()):
            res = proc_query.query_status(["game.exe"])
        self.assertEqual(res[0]["status"], proc_query.ST_UNKNOWN)
        self.assertTrue(res[0]["suggestion"])

    def test_empty_list(self):
        self.assertEqual(proc_query.query_status([]), [])

    def test_never_exposes_pid_or_full_path(self):
        """状态文案里不得出现技术细节（PID / 完整路径）。"""
        with patch.object(proc_query, "psutil", _psutil_with("game.exe")):
            res = proc_query.query_status([r"C:\Games\Delta Force\game.exe"])
        blob = " ".join([res[0]["status"], res[0]["message"], res[0]["suggestion"]])
        self.assertNotIn(":\\", blob)
        self.assertNotIn("pid", blob.lower())


# ────────────────────────── 摘要 ──────────────────────────
class TestSummary(unittest.TestCase):
    def test_no_targets(self):
        self.assertIn("还没配置", proc_query.friendly_summary([]))

    def test_summary_mentions_running(self):
        with patch.object(proc_query, "psutil", _psutil_with("game.exe")):
            res = proc_query.query_status(["game.exe", "absent.exe"])
        self.assertIn("正在运行", proc_query.friendly_summary(res))

    def test_build_targets_order(self):
        t = proc_query.build_targets("a.exe", "b.exe", "c.exe;d.exe")
        self.assertEqual(t, ["a.exe", "b.exe", "c.exe", "d.exe"])


# ────────────────────────── 与检测器 / 档案的兼容 ──────────────────────────
class TestCompatibility(unittest.TestCase):
    def test_raw_path_would_break_detector(self):
        """回归保护：直接把完整路径交给检测器是匹配不上的。"""
        with patch("core.detector.psutil.process_iter",
                   return_value=[_FakeProc("launcher.exe")]):
            self.assertFalse(ProcessDetector._is_running(
                [r"C:\Games\Delta Force\launcher.exe"]))

    def test_normalized_path_matches_detector(self):
        """归一化之后就能匹配上，说明必须只把进程名存进检测字段。"""
        name = proc_query.normalize_proc_name(r"C:\Games\Delta Force\launcher.exe")
        with patch("core.detector.psutil.process_iter",
                   return_value=[_FakeProc("launcher.exe")]):
            self.assertTrue(ProcessDetector._is_running([name]))

    def test_old_profile_without_path_fields(self):
        """老配置没有 launcher_path / game_path 时必须安全降级为空串。"""
        p = Profile({"id": "P1", "name": "旧档案", "launcher_process": "a.exe"})
        self.assertEqual(p.launcher_path, "")
        self.assertEqual(p.game_path, "")
        d = p.to_dict()
        self.assertIn("launcher_path", d)
        self.assertEqual(d["launcher_path"], "")

    def test_round_trip_keeps_path(self):
        p = Profile({"id": "P1", "launcher_process": "a.exe",
                     "launcher_path": r"C:\x\a.exe"})
        p2 = Profile(p.to_dict())
        self.assertEqual(p2.launcher_path, r"C:\x\a.exe")
        self.assertEqual(p2.launcher_process, "a.exe")


# ────────────────────────── 对话框 ──────────────────────────
class TestDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls._app = QApplication.instance() or QApplication([])

    def _make_dialog(self):
        from ui.dialogs.profile_settings_dialog import ProfileSettingsDialog
        return ProfileSettingsDialog(Profile({"id": "P1", "name": "t"}))

    def test_browse_stores_proc_name_not_path(self):
        """★ 选完文件后，检测字段必须是进程名，绝不能是完整路径。"""
        d = self._make_dialog()
        picked = r"C:\Games\Delta Force\DeltaForceLauncher.exe"
        with patch("ui.dialogs.profile_settings_dialog.QFileDialog.getOpenFileName",
                   return_value=(picked, "")):
            d._on_browse("launcher")

        self.assertEqual(d.edit_launcher.text(), "DeltaForceLauncher.exe")
        self.assertNotIn(":\\", d.edit_launcher.text())
        self.assertEqual(d.launcher_path, picked)

    def test_browse_cancel_keeps_old_value(self):
        d = self._make_dialog()
        d.edit_launcher.setText("keep.exe")
        with patch("ui.dialogs.profile_settings_dialog.QFileDialog.getOpenFileName",
                   return_value=("", "")):
            d._on_browse("launcher")
        self.assertEqual(d.edit_launcher.text(), "keep.exe")

    def test_ok_saves_normalized_name(self):
        d = self._make_dialog()
        d.edit_launcher.setText(r"C:\Games\x\launcher.exe")
        d.edit_game.setText("  game.exe  ")
        d._on_ok()
        self.assertEqual(d.profile.launcher_process, "launcher.exe")
        self.assertEqual(d.profile.game_process, "game.exe")

    def test_status_refresh_does_not_crash(self):
        d = self._make_dialog()
        with patch.object(proc_query, "psutil", _psutil_with("game.exe")):
            d.edit_game.setText("game.exe")
            d._refresh_status()
        self.assertIn("正在运行", d.label_status.text())

    def test_stale_path_is_reported(self):
        """用浏览配置的档案，原文件被删后要提示重新选择。"""
        d = self._make_dialog()
        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as f:
            p = f.name
        os.unlink(p)  # 选过之后文件没了
        d.launcher_path = p
        with patch.object(proc_query, "psutil", _psutil_with()):
            d._refresh_status()
        self.assertIn("已不在原位置", d.label_advice.text())

    def test_no_status_text_leaks_full_path(self):
        d = self._make_dialog()
        with patch.object(proc_query, "psutil", _psutil_with()):
            d.edit_game.setText(r"C:\Games\Delta Force\game.exe")
            d._refresh_status()
        self.assertNotIn(":\\", d.label_status.text())


# ────────────────────────── fake psutil（含 pid/exe） ──────────────────────────
class _FakeProcFull:
    """支持 psutil.process_iter(['pid','name','exe']) 的取法，并统计 kill/terminate。"""

    def __init__(self, pid, name, exe=None, raise_on_access=False):
        self._raise = raise_on_access
        self.info = ({"pid": pid, "name": name, "exe": exe}
                     if not raise_on_access else {})
        self.kill_called = 0
        self.terminate_called = 0

    def name(self):
        if self._raise:
            raise RuntimeError("模拟 AccessDenied")
        return self.info.get("name")

    def kill(self):
        self.kill_called += 1

    def terminate(self):
        self.terminate_called += 1


class _FakeProcNoExe:
    """名字可读、exe() 抛 AccessDenied —— 提权进程 / 杀软保护的进程就是这样。"""

    def __init__(self, pid, name):
        self.info = {"pid": pid, "name": name}

    def name(self):
        return self.info["name"]

    def exe(self):
        raise PermissionError("模拟 AccessDenied")


class _FakePsutilFull:
    class AccessDenied(Exception):
        pass

    class NoSuchProcess(Exception):
        pass

    class ZombieProcess(Exception):
        pass

    def __init__(self, procs):
        self._procs = procs

    def process_iter(self, attrs=None):
        return list(self._procs)


# ────────────────────────── 运行中进程扫描 ──────────────────────────
class TestScan(unittest.TestCase):
    def setUp(self):
        self._tmp = []
        # 隔离：真实桌面上有窗口的进程不应混进这些用假 psutil 的用例
        patcher = patch.object(proc_query, "windowed_processes", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        for p in self._tmp:
            try:
                os.unlink(p)
            except Exception:
                pass

    def _tmp_exe(self, prefix):
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".exe", prefix=prefix)
        os.close(fd)
        self._tmp.append(path)
        return path

    def test_scan_basic(self):
        p1 = self._tmp_exe("steam")
        p2 = self._tmp_exe("game")
        fake = _FakePsutilFull([
            _FakeProcFull(1, "steam.exe", p1),
            _FakeProcFull(2, "game.exe", p2),
        ])
        with patch.object(proc_query, "psutil", fake), \
                patch("core.proc_query._default_title_resolver", return_value=""):
            cands = proc_query.scan_running_processes()
        names = [c["name"] for c in cands]
        self.assertIn("steam.exe", names)
        self.assertIn("game.exe", names)
        steam = next(c for c in cands if c["name"] == "steam.exe")
        self.assertEqual(steam["exe"], p1)
        self.assertTrue(steam["accessible"])

    def test_scan_skips_inaccessible_path(self):
        """exe 指向不存在文件 → accessible False，且 exe 置空，绝不把坏路径塞进字段。"""
        fake = _FakePsutilFull([
            _FakeProcFull(1, "x.exe", r"C:\no\such\x.exe"),
        ])
        with patch.object(proc_query, "psutil", fake), \
                patch("core.proc_query._default_title_resolver", return_value=""):
            cands = proc_query.scan_running_processes()
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["exe"], "")
        self.assertFalse(cands[0]["accessible"])

    def test_scan_skips_permission_denied(self):
        """单个进程无权限（取不到名字）→ 跳过，不能让整次扫描失败。"""
        p = self._tmp_exe("game")
        fake = _FakePsutilFull([
            _FakeProcFull(1, "secret.exe", raise_on_access=True),
            _FakeProcFull(2, "game.exe", p),
        ])
        with patch.object(proc_query, "psutil", fake), \
                patch("core.proc_query._default_title_resolver", return_value=""):
            cands = proc_query.scan_running_processes()
        self.assertEqual([c["name"] for c in cands], ["game.exe"])

    def test_scan_dedup(self):
        p = self._tmp_exe("game")
        fake = _FakePsutilFull([
            _FakeProcFull(1, "game.exe", p),
            _FakeProcFull(2, "game.exe", p),
        ])
        with patch.object(proc_query, "psutil", fake), \
                patch("core.proc_query._default_title_resolver", return_value=""):
            cands = proc_query.scan_running_processes()
        self.assertEqual(len(cands), 1)

    def test_scan_multi_match_distinct_exe(self):
        """同名不同路径（多实例）→ 列出多条，让用户挑正确的那个。"""
        a = self._tmp_exe("chromeA")
        b = self._tmp_exe("chromeB")
        fake = _FakePsutilFull([
            _FakeProcFull(1, "chrome.exe", a),
            _FakeProcFull(2, "chrome.exe", b),
        ])
        with patch.object(proc_query, "psutil", fake), \
                patch("core.proc_query._default_title_resolver", return_value=""):
            cands = proc_query.scan_running_processes()
        self.assertEqual(len(cands), 2)

    def test_scan_uses_title_resolver(self):
        p = self._tmp_exe("app")
        fake = _FakePsutilFull([
            _FakeProcFull(42, "app.exe", p),
        ])
        with patch.object(proc_query, "psutil", fake), \
                patch("core.proc_query._default_title_resolver", return_value="App Window"):
            cands = proc_query.scan_running_processes()
        self.assertEqual(cands[0]["title"], "App Window")

    def test_scan_adds_windowed_process_psutil_cannot_read(self):
        """★ psutil 一条都读不到的进程，只要有窗口，也必须出现在列表里。"""
        fake = _FakePsutilFull([_FakeProcFull(1, "readable.exe", None)])
        with patch.object(proc_query, "psutil", fake), \
                patch("core.proc_query._default_title_resolver", return_value=""), \
                patch("core.proc_query.windowed_processes",
                      return_value=[(777, "永劫无间", 1, True)]), \
                patch("core.proc_query._toolhelp_names",
                      return_value={777: "narakabladepoint.exe"}), \
                patch("core.proc_query.query_image_path",
                      return_value=r"C:\Games\Naraka\narakabladepoint.exe"):
            cands = proc_query.scan_running_processes()
        hit = next((c for c in cands if c["name"].lower() == "narakabladepoint.exe"), None)
        self.assertIsNotNone(hit, "有窗口但 psutil 读不到的进程被漏掉了")
        self.assertEqual(hit["title"], "永劫无间")
        self.assertTrue(hit["foreground"])
        # 测试机上那个路径不存在，路径字段应为空（但条目必须在）
        self.assertEqual(hit["exe"], "")
        self.assertFalse(hit["accessible"])

    def test_scan_keeps_process_when_exe_is_denied(self):
        """★ 读不到 exe 的进程（提权 / 杀软保护）也必须出现在列表里。

        旧实现用 process_iter(["pid","name","exe"])，exe 一抛 AccessDenied
        整条记录就被 continue 掉——用户在别的电脑上会「看不到自己开着的游戏」。
        """
        fake = _FakePsutilFull([_FakeProcNoExe(7, "guard.exe")])
        with patch.object(proc_query, "psutil", fake), \
                patch("core.proc_query._default_title_resolver", return_value="护盾"):
            cands = proc_query.scan_running_processes()
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["name"], "guard.exe")
        self.assertEqual(cands[0]["exe"], "")
        self.assertFalse(cands[0]["accessible"])
        self.assertEqual(cands[0]["title"], "护盾")

    def test_scan_keeps_the_instance_that_owns_the_window(self):
        """★ 同名同路径的多实例（Electron 一堆子进程）：必须留有窗口的那个。

        留错的话标题和「前台」标记挂在没窗口的子进程上，用户在自己的列表里
        永远找不到 WorkBuddy / 永劫这种程序。
        """
        p = self._tmp_exe("multi")
        fake = _FakePsutilFull([
            _FakeProcFull(1, "multi.exe", p),       # 无窗口的子进程，先被枚举到
            _FakeProcFull(2, "multi.exe", p),       # 有窗口的主进程
        ])
        meta = {1: {}, 2: {"z": 1, "foreground": True}}
        with patch.object(proc_query, "psutil", fake), \
                patch("core.proc_query._default_title_resolver",
                      side_effect=lambda pid: "主窗口" if pid == 2 else ""), \
                patch("core.proc_query.window_meta", side_effect=lambda pid: meta[pid]):
            cands = proc_query.scan_running_processes()
        self.assertEqual(len(cands), 1, "同名同路径只应出现一条")
        self.assertEqual(cands[0]["title"], "主窗口")
        self.assertTrue(cands[0]["foreground"])
        self.assertEqual(cands[0]["exe"], p)

    def test_scan_keeps_path_when_windowed_instance_cannot_read_exe(self):
        """有窗口的那个读不到 exe 时，路径要沿用同 key 的另一条，不能丢。"""
        p = self._tmp_exe("multi2")
        fake = _FakePsutilFull([
            _FakeProcFull(1, "m2.exe", p),
            _FakeProcFull(2, "m2.exe", None),
        ])
        with patch.object(proc_query, "psutil", fake), \
                patch("core.proc_query._default_title_resolver",
                      side_effect=lambda pid: "窗口" if pid == 2 else ""), \
                patch("core.proc_query.window_meta",
                      side_effect=lambda pid: {"z": 1} if pid == 2 else {}):
            cands = proc_query.scan_running_processes()
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["title"], "窗口")
        self.assertEqual(cands[0]["exe"], p)

    def test_scan_read_only_never_kills(self):
        """★ 扫描只读进程列表，绝不启动 / 结束 / 终止任何进程。"""
        p = self._tmp_exe("game")
        p1 = _FakeProcFull(1, "game.exe", p)
        fake = _FakePsutilFull([p1])
        with patch.object(proc_query, "psutil", fake), \
                patch("core.proc_query._default_title_resolver", return_value=""):
            proc_query.scan_running_processes()
        self.assertEqual(p1.kill_called, 0)
        self.assertEqual(p1.terminate_called, 0)

    def test_scan_no_psutil_raises(self):
        with patch.object(proc_query, "psutil", None):
            with self.assertRaises(RuntimeError):
                proc_query.scan_running_processes()


# ────────────────────────── 候选 → 字段映射 ──────────────────────────
class TestCandidateToFields(unittest.TestCase):
    def test_maps_name_and_path(self):
        c = {"name": "steam.exe", "exe": r"C:\Steam\steam.exe", "accessible": True}
        name, exe = proc_query.candidate_to_fields(c, "launcher")
        self.assertEqual(name, "steam.exe")
        self.assertEqual(exe, r"C:\Steam\steam.exe")

    def test_inaccessible_drops_path(self):
        c = {"name": "secret.exe", "exe": r"C:\x\secret.exe", "accessible": False}
        name, exe = proc_query.candidate_to_fields(c, "game")
        self.assertEqual(name, "secret.exe")
        self.assertEqual(exe, "")

    def test_empty_path(self):
        c = {"name": "app.exe", "exe": "", "accessible": False}
        name, exe = proc_query.candidate_to_fields(c, "launcher")
        self.assertEqual(name, "app.exe")
        self.assertEqual(exe, "")

    def test_path_never_leaks_into_name(self):
        """即便候选 name 是个完整路径（异常输入），归一化也只取文件名。"""
        c = {"name": r"C:\Games\game.exe", "exe": r"C:\Games\game.exe", "accessible": True}
        name, exe = proc_query.candidate_to_fields(c, "launcher")
        self.assertEqual(name, "game.exe")
        self.assertNotIn(":\\", name)


# ────────────────────────── 扫描对话框 ──────────────────────────
class TestProcessScanDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls._app = QApplication.instance() or QApplication([])

    def _cands(self):
        return [
            {"name": "steam.exe", "exe": r"C:\Program Files\Steam\steam.exe",
             "accessible": True, "title": "Steam"},
            {"name": "game.exe", "exe": r"C:\Games\game.exe",
             "accessible": True, "title": "My Game"},
            {"name": "helper.exe", "exe": "", "accessible": False, "title": ""},
        ]

    def _open_and_pick(self, cands, pick_index=0):
        from ui.dialogs.process_scan_dialog import ProcessScanDialog
        with patch("ui.dialogs.process_scan_dialog.scan_running_processes",
                   return_value=cands):
            dlg = ProcessScanDialog()
            dlg.list.setCurrentRow(pick_index)
            dlg._on_accept()
            return dlg

    def test_lists_all_candidates(self):
        dlg = self._open_and_pick(self._cands())
        self.assertEqual(dlg.selected_candidate()["name"], "steam.exe")

    def test_filter_narrows(self):
        from ui.dialogs.process_scan_dialog import ProcessScanDialog
        with patch("ui.dialogs.process_scan_dialog.scan_running_processes",
                   return_value=self._cands()):
            dlg = ProcessScanDialog()
            dlg.search.setText("game")
            self.assertEqual([c["name"] for c in dlg._visible()], ["game.exe"])

    def test_scan_failure_is_recoverable(self):
        from ui.dialogs.process_scan_dialog import ProcessScanDialog
        with patch("ui.dialogs.process_scan_dialog.scan_running_processes",
                   side_effect=RuntimeError("boom")):
            dlg = ProcessScanDialog()
            self.assertEqual(dlg._candidates, [])
            self.assertIn("扫描失败", dlg.detail.text())


# ────────────────────────── 对话框内扫描 → 字段回填 ──────────────────────────
class TestDialogScan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls._app = QApplication.instance() or QApplication([])

    def _make_dialog(self):
        from ui.dialogs.profile_settings_dialog import ProfileSettingsDialog
        return ProfileSettingsDialog(Profile({"id": "P1", "name": "t"}))

    def test_scan_fills_correct_fields(self):
        """★ 选候选后：进程名进检测字段，完整路径进路径字段，路径绝不泄漏进检测字段。"""
        d = self._make_dialog()
        cands = [{"name": "steam.exe", "exe": r"C:\Program Files\Steam\steam.exe",
                  "accessible": True, "title": "Steam"}]
        with patch("ui.dialogs.process_scan_dialog.scan_running_processes",
                   return_value=cands), \
                patch("ui.dialogs.profile_settings_dialog.ProcessScanDialog") as MockDlg:
            inst = MockDlg.return_value
            inst.exec.return_value = True
            inst.selected_candidate.return_value = cands[0]
            d._on_scan("launcher")
        self.assertEqual(d.edit_launcher.text(), "steam.exe")
        self.assertEqual(d.launcher_path, r"C:\Program Files\Steam\steam.exe")
        # ★ 关键不变量：检测字段只能含进程名，绝不能混入完整路径
        self.assertNotIn(":\\", d.edit_launcher.text())
        # 路径字段应含目录（是完整路径，而非光秃秃的进程名）
        self.assertIn(":\\", d.launcher_path)

    def test_scan_inaccessible_path_only_fills_name(self):
        """路径读不到时只填程序名，路径字段留空（提示改用浏览）。"""
        d = self._make_dialog()
        cands = [{"name": "secret.exe", "exe": "", "accessible": False, "title": ""}]
        with patch("ui.dialogs.process_scan_dialog.scan_running_processes",
                   return_value=cands), \
                patch("ui.dialogs.profile_settings_dialog.ProcessScanDialog") as MockDlg:
            inst = MockDlg.return_value
            inst.exec.return_value = True
            inst.selected_candidate.return_value = cands[0]
            d._on_scan("game")
        self.assertEqual(d.edit_game.text(), "secret.exe")
        self.assertEqual(d.game_path, "")

    def test_scan_cancel_keeps_old_value(self):
        d = self._make_dialog()
        d.edit_launcher.setText("keep.exe")
        with patch("ui.dialogs.process_scan_dialog.scan_running_processes",
                   return_value=[]), \
                patch("ui.dialogs.profile_settings_dialog.ProcessScanDialog") as MockDlg:
            inst = MockDlg.return_value
            inst.exec.return_value = False
            inst.selected_candidate.return_value = None
            d._on_scan("launcher")
        self.assertEqual(d.edit_launcher.text(), "keep.exe")


if __name__ == "__main__":
    unittest.main()


class TestProcessScanLiveRefresh(unittest.TestCase):
    """对话框开着时每秒刷新，新启动的进程要能立刻出现，且不打乱当前选择。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls._app = QApplication.instance() or QApplication([])

    @staticmethod
    def _cands(extra=None):
        out = [
            {"name": "steam.exe", "exe": r"C:/Steam/steam.exe",
             "accessible": True, "title": "Steam"},
            {"name": "game.exe", "exe": r"C:/Games/game.exe",
             "accessible": True, "title": "My Game"},
        ]
        if extra:
            out.append(extra)
        return out

    def _make(self, cands):
        from ui.dialogs.process_scan_dialog import ProcessScanDialog
        with patch("ui.dialogs.process_scan_dialog.scan_running_processes",
                   return_value=cands):
            dlg = ProcessScanDialog()
        dlg._timer.stop()
        return dlg

    def test_new_process_is_counted_not_inserted(self):
        """★ 每秒刷新只统计变动，不插行 —— 顺序固定，由用户按「刷新」决定何时重排。"""
        dlg = self._make(self._cands())
        self.assertEqual(len(dlg._candidates), 2)
        newer = {"name": "newgame.exe", "exe": r"C:/Games/newgame.exe",
                 "accessible": True, "title": "New"}
        with patch("ui.dialogs.process_scan_dialog.scan_running_processes",
                   return_value=self._cands(newer)):
            dlg._refresh_live()
        names = [c["name"] for c in dlg._candidates]
        self.assertNotIn("newgame.exe", names, "自动刷新不该擅自插入新行")
        self.assertIn("1", dlg.btn_refresh.text(), "刷新按钮应提示有 1 个变动")
        with patch("ui.dialogs.process_scan_dialog.scan_running_processes",
                   return_value=self._cands(newer)):
            dlg.refresh_now()
        self.assertIn("newgame.exe", [c["name"] for c in dlg._candidates])

    def test_refresh_keeps_current_selection(self):
        dlg = self._make(self._cands())
        dlg.list.setCurrentRow(1)
        self.assertEqual(dlg._selected_sig()[0], "game.exe")
        newer = {"name": "aaa.exe", "exe": r"C:/aaa.exe",
                 "accessible": True, "title": ""}
        with patch("ui.dialogs.process_scan_dialog.scan_running_processes",
                   return_value=self._cands(newer)):
            dlg._refresh_live()
        # selected_candidate() 只在点「选这个」时赋值，这里看刷新后的当前行
        self.assertEqual(dlg._selected_sig()[0], "game.exe")

    def test_unchanged_list_does_not_rebuild(self):
        dlg = self._make(self._cands())
        with patch("ui.dialogs.process_scan_dialog.scan_running_processes",
                   return_value=self._cands()), \
                patch.object(dlg, "_apply_filter") as apply:
            dlg._refresh_live()
        apply.assert_not_called()

    def test_refresh_failure_keeps_old_list(self):
        dlg = self._make(self._cands())
        with patch("ui.dialogs.process_scan_dialog.scan_running_processes",
                   side_effect=RuntimeError("boom")):
            dlg._refresh_live()
        self.assertEqual(len(dlg._candidates), 2)
