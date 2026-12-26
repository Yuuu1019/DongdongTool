"""已安装程序库 + 选择器合并逻辑的用例。

覆盖：
- .lnk 目标解析（Unicode LinkInfo / 坏文件 / 不存在的文件）
- 安装目录里猜主程序
- 三个数据源合并、去重、排序、失败降级
- 选择对话框里「运行中」压过「已安装」的显示名，且不重复出现
"""

import os
import struct
import tempfile
import unittest
from unittest import mock

from core import program_library as lib


def _make_lnk(base, suffix=""):
    """按 MS-SHLLINK 造一个只有 LinkInfo（Unicode 路径）的最小 .lnk。"""
    header = bytearray(0x4C)
    struct.pack_into("<I", header, 0, 0x4C)      # HeaderSize
    struct.pack_into("<I", header, 0x14, 0x2)    # HasLinkInfo

    base_u = base.encode("utf-16-le") + b"\x00\x00"
    suffix_u = suffix.encode("utf-16-le") + b"\x00\x00" if suffix else b""

    hdr_size = 0x24
    base_off = hdr_size
    suffix_off = base_off + len(base_u)

    info = bytearray(hdr_size)
    struct.pack_into("<I", info, 0, hdr_size + len(base_u) + len(suffix_u))
    struct.pack_into("<I", info, 4, hdr_size)     # LinkInfoHeaderSize
    struct.pack_into("<I", info, 8, 0x1)          # VolumeIDAndLocalBasePath
    struct.pack_into("<I", info, 12, 0)           # VolumeIDOffset
    struct.pack_into("<I", info, 16, 0)           # LocalBasePathOffset（ANSI 不用）
    struct.pack_into("<I", info, 20, 0)           # CommonNetworkRelativeLinkOffset
    struct.pack_into("<I", info, 24, 0)           # CommonPathSuffixOffset（ANSI 不用）
    struct.pack_into("<I", info, 28, base_off)    # Unicode base
    struct.pack_into("<I", info, 32, suffix_off if suffix_u else 0)
    return bytes(header) + bytes(info) + base_u + suffix_u


class TestReadLnkTarget(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp()

    def _write(self, data, name="t.lnk"):
        path = os.path.join(self._tmp, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_reads_unicode_local_base_path(self):
        path = self._write(_make_lnk("D:\\Games\\CoolGame\\", "game.exe"))
        self.assertEqual(lib.read_lnk_target(path), r"D:\Games\CoolGame\game.exe")

    def test_reads_chinese_path(self):
        path = self._write(_make_lnk("D:\\游戏\\崩坏\\", "star.exe"))
        self.assertEqual(lib.read_lnk_target(path), r"D:\游戏\崩坏\star.exe")

    def test_garbage_returns_empty(self):
        path = self._write(b"not a link at all")
        self.assertEqual(lib.read_lnk_target(path), "")

    def test_missing_file_returns_empty(self):
        self.assertEqual(lib.read_lnk_target(os.path.join(self._tmp, "nope.lnk")), "")

    def test_truncated_header_returns_empty(self):
        path = self._write(_make_lnk(r"C:\a\\", "b.exe")[:0x20])
        self.assertEqual(lib.read_lnk_target(path), "")


class TestGuessMainExe(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp()

    def _touch(self, folder, name, size=1):
        full = os.path.join(self._tmp, folder, name)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(b"MZ" + b"\x00" * max(0, size - 2))
        return full

    def test_picks_exe_matching_folder_name(self):
        self._touch("CoolGame", "CoolGame.exe", 10)
        self._touch("CoolGame", "launcher.exe", 500)
        got = lib.guess_main_exe(os.path.join(self._tmp, "CoolGame"))
        self.assertEqual(os.path.basename(got), "CoolGame.exe")

    def test_skips_uninstaller_and_takes_largest(self):
        self._touch("SomeApp", "unins000.exe", 900)
        self._touch("SomeApp", "small.exe", 10)
        self._touch("SomeApp", "big.exe", 800)
        got = lib.guess_main_exe(os.path.join(self._tmp, "SomeApp"))
        self.assertEqual(os.path.basename(got), "big.exe")

    def test_returns_empty_when_no_exe(self):
        os.makedirs(os.path.join(self._tmp, "Empty"), exist_ok=True)
        with open(os.path.join(self._tmp, "Empty", "readme.txt"), "w") as f:
            f.write("x")
        self.assertEqual(lib.guess_main_exe(os.path.join(self._tmp, "Empty")), "")

    def test_missing_folder_returns_empty(self):
        self.assertEqual(lib.guess_main_exe(os.path.join(self._tmp, "nope")), "")


class TestNoiseFilters(unittest.TestCase):
    def test_uninstaller_is_noise(self):
        self.assertTrue(lib._is_noise_exe("unins000.exe"))
        self.assertTrue(lib._is_noise_exe("DXSETUP.exe"))
        self.assertFalse(lib._is_noise_exe("game.exe"))

    def test_component_display_is_noise(self):
        self.assertTrue(lib._is_noise_display("7-Zip 卸载"))
        self.assertTrue(lib._is_noise_display("Visual C++ Redistributable"))
        self.assertFalse(lib._is_noise_display("崩坏：星穹铁道"))

    def test_display_icon_parsing(self):
        self.assertEqual(lib._exe_from_display_icon(r'"C:\a\b.exe",0'), r"C:\a\b.exe")
        self.assertEqual(lib._exe_from_display_icon(r"C:\a\b.exe,-101"), r"C:\a\b.exe")
        self.assertEqual(lib._exe_from_display_icon(""), "")
        self.assertEqual(lib._exe_from_display_icon(r"C:\a\noext"), "")


class TestScanInstalledPrograms(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp()
        self._exe1 = os.path.join(self._tmp, "a.exe")
        self._exe2 = os.path.join(self._tmp, "b.exe")
        for p in (self._exe1, self._exe2):
            with open(p, "wb") as f:
                f.write(b"MZ")

    def _scan(self, menu=(), apppaths=(), uninstall=()):
        with mock.patch.object(lib, "_scan_start_menu", return_value=list(menu)), \
                mock.patch.object(lib, "_scan_app_paths", return_value=list(apppaths)), \
                mock.patch.object(lib, "_scan_uninstall_entries", return_value=list(uninstall)):
            return lib.scan_installed_programs()

    def test_shape_and_sorting(self):
        rows = self._scan(menu=[{"display": "Zeta 工具", "exe": self._exe2,
                                 "source": "startmenu"},
                                {"display": "Alpha 游戏", "exe": self._exe1,
                                 "source": "startmenu"}])
        self.assertEqual([r["display"] for r in rows], ["Alpha 游戏", "Zeta 工具"])
        first = rows[0]
        self.assertEqual(first["name"], "a.exe")          # 只给进程名
        self.assertEqual(first["exe"], self._exe1)        # 路径单独给
        self.assertTrue(first["accessible"])
        self.assertEqual(first["title"], "")
        self.assertEqual(first["source"], "startmenu")

    def test_dedupes_by_exe_and_keeps_first_source(self):
        rows = self._scan(
            menu=[{"display": "开始菜单名", "exe": self._exe1, "source": "startmenu"}],
            uninstall=[{"display": "注册表名", "exe": self._exe1, "source": "registry"}],
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["display"], "开始菜单名")

    def test_one_broken_source_does_not_kill_the_list(self):
        with mock.patch.object(lib, "_scan_start_menu",
                               side_effect=RuntimeError("boom")), \
                mock.patch.object(lib, "_scan_app_paths",
                                  return_value=[{"display": "B", "exe": self._exe2,
                                                 "source": "apppath"}]), \
                mock.patch.object(lib, "_scan_uninstall_entries", return_value=[]):
            rows = lib.scan_installed_programs()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["display"], "B")

    def test_display_falls_back_to_file_name(self):
        rows = self._scan(menu=[{"display": "", "exe": self._exe1, "source": "startmenu"}])
        self.assertEqual(rows[0]["display"], "a.exe")


class TestScanDialogMerge(unittest.TestCase):
    """选择器合并：运行中压过已安装、同一 exe 只出现一次、运行中排前面。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def _dialog(self, running, installed):
        import ui.dialogs.process_scan_dialog as mod
        with mock.patch.object(mod, "scan_running_processes", return_value=running), \
                mock.patch.object(mod, "scan_installed_programs", return_value=installed):
            dlg = mod.ProcessScanDialog()
            # singleShot 在无事件循环的测试里不会自己跑，这里在 patch 生效期内手动读
            dlg._ensure_installed()
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_running_first_then_installed(self):
        dlg = self._dialog(
            running=[{"name": "run.exe", "exe": r"C:\r\run.exe", "accessible": True,
                      "title": "跑着的"}],
            installed=[{"name": "ins.exe", "exe": r"C:\i\ins.exe", "accessible": True,
                        "title": "", "display": "装过的", "source": "startmenu"}],
        )
        names = [c["name"] for c in dlg._candidates]
        self.assertEqual(names, ["run.exe", "ins.exe"])
        self.assertTrue(dlg._candidates[0]["running"])
        self.assertFalse(dlg._candidates[1]["running"])

    def test_same_exe_appears_once_with_installed_display_name(self):
        exe = r"C:\Games\ReallyLongName\game.exe"
        dlg = self._dialog(
            running=[{"name": "game.exe", "exe": exe, "accessible": True,
                      "title": "崩坏：星穹铁道"}],
            installed=[{"name": "game.exe", "exe": exe, "accessible": True,
                        "title": "", "display": "崩坏：星穹铁道", "source": "registry"}],
        )
        self.assertEqual(len(dlg._candidates), 1)
        item = dlg._candidates[0]
        self.assertEqual(item["display"], "崩坏：星穹铁道")
        self.assertEqual(item["title"], "崩坏：星穹铁道")
        self.assertTrue(item["running"])

    def test_search_matches_display_name_and_title(self):
        dlg = self._dialog(
            running=[{"name": "starrail.exe", "exe": r"C:\g\starrail.exe",
                      "accessible": True, "title": "崩坏：星穹铁道"}],
            installed=[{"name": "shop.exe", "exe": r"C:\s\shop.exe", "accessible": True,
                        "title": "", "display": "游戏商城", "source": "startmenu"}],
        )
        dlg.search.setText("崩坏")
        self.assertEqual([c["name"] for c in dlg._visible()], ["starrail.exe"])
        dlg.search.setText("商城")
        self.assertEqual([c["name"] for c in dlg._visible()], ["shop.exe"])

    def test_running_row_wins_when_path_readable(self):
        dlg = self._dialog(
            running=[{"name": "game.exe", "exe": "", "accessible": False, "title": "窗口"}],
            installed=[{"name": "game.exe", "exe": r"C:\g\game.exe", "accessible": True,
                        "title": "", "display": "某游戏", "source": "registry"}],
        )
        # 运行中读不到路径时按进程名合并，不能出现两条同名
        self.assertEqual(len(dlg._candidates), 1)
        self.assertTrue(dlg._candidates[0]["running"])

    def test_orders_like_task_manager_foreground_first(self):
        dlg = self._dialog(
            running=[
                {"name": "back.exe", "exe": r"C:\a\back.exe", "accessible": True,
                 "title": "后台窗口", "z": 7, "foreground": False},
                {"name": "front.exe", "exe": r"C:\a\front.exe", "accessible": True,
                 "title": "当前窗口", "z": 3, "foreground": True},
                {"name": "mid.exe", "exe": r"C:\a\mid.exe", "accessible": True,
                 "title": "中间窗口", "z": 5, "foreground": False},
                {"name": "daemon.exe", "exe": r"C:\a\daemon.exe", "accessible": True,
                 "title": "", "z": 9999, "foreground": False},
            ],
            installed=[{"name": "idle.exe", "exe": r"C:\a\idle.exe", "accessible": True,
                        "title": "", "display": "装了没开", "source": "startmenu"}],
        )
        self.assertEqual([c["name"] for c in dlg._candidates],
                         ["front.exe", "mid.exe", "back.exe", "daemon.exe", "idle.exe"])

    def test_recent_foreground_wins_over_z_order(self):
        """刚用过的程序排在层序前面：用户刚才在玩，列表就该把它放前面。"""
        dlg = self._dialog(
            running=[
                {"name": "old.exe", "exe": r"C:\a\old.exe", "accessible": True,
                 "title": "五分钟前", "z": 1, "foreground": False, "recent": 5},
                {"name": "just.exe", "exe": r"C:\a\just.exe", "accessible": True,
                 "title": "刚用过", "z": 4, "foreground": False, "recent": 0},
            ],
            installed=[],
        )
        self.assertEqual([c["name"] for c in dlg._candidates], ["just.exe", "old.exe"])

    def test_visible_badge_for_unfocused_window(self):
        """窗口在屏幕上但没焦点 → 「可见」，不能标成「运行中」当后台。"""
        dlg = self._dialog(
            running=[{"name": "a.exe", "exe": r"C:\a\a.exe", "accessible": True,
                      "title": "永劫无间", "z": 2, "foreground": False},
                     {"name": "bg.exe", "exe": r"C:\a\bg.exe", "accessible": True,
                      "title": "", "z": 9999, "foreground": False}],
            installed=[],
        )
        rows = dlg._rows
        self.assertEqual(len(rows), 2)
        # 两个都有窗口/没窗口的区分在 candidate 上，徽标由 title 决定
        self.assertTrue(rows[0]["cand"].get("title"))
        self.assertFalse(rows[1]["cand"].get("title"))

    def test_refresh_button_rescans(self):
        import ui.dialogs.process_scan_dialog as mod
        with mock.patch.object(mod, "scan_running_processes",
                               return_value=[{"name": "x.exe", "exe": r"C:\x\x.exe",
                                              "accessible": True, "title": "",
                                              "z": 9999, "foreground": False}]) as scan, \
                mock.patch.object(mod, "scan_installed_programs", return_value=[]):
            dlg = mod.ProcessScanDialog()
            dlg._ensure_installed()
            before = scan.call_count
            dlg.refresh_now()
            self.assertGreater(scan.call_count, before, "刷新应重新扫描运行中的程序")
            self.assertEqual([c["name"] for c in dlg._candidates], ["x.exe"])

    def test_foreground_flag_survives_merge(self):
        exe = r"C:\g\game.exe"
        dlg = self._dialog(
            running=[{"name": "game.exe", "exe": exe, "accessible": True,
                      "title": "游戏窗口", "z": 1, "foreground": True}],
            installed=[{"name": "game.exe", "exe": exe, "accessible": True,
                        "title": "", "display": "某游戏", "source": "registry"}],
        )
        self.assertTrue(dlg._candidates[0]["foreground"])
        self.assertEqual(dlg._candidates[0]["z"], 1)


    def test_running_only_item_uses_window_title_as_name(self):
        dlg = self._dialog(
            running=[{"name": "NarakaBladepoint.exe", "exe": r"C:\g\naraka.exe",
                      "accessible": True, "title": "永劫无间", "z": 1, "foreground": True}],
            installed=[],
        )
        self.assertEqual(dlg._candidates[0]["display"], "永劫无间")

    def test_foreground_is_marked_when_scanner_reports_none(self):
        """前台窗口可能是本程序的对话框 —— 不能让列表一条「前台」都没有。"""
        dlg = self._dialog(
            running=[{"name": "a.exe", "exe": r"C:\a\a.exe", "accessible": True,
                      "title": "第一个窗口", "z": 1, "foreground": False},
                     {"name": "b.exe", "exe": r"C:\a\b.exe", "accessible": True,
                      "title": "第二个窗口", "z": 2, "foreground": False}],
            installed=[],
        )
        self.assertTrue(dlg._candidates[0]["foreground"])
        self.assertFalse(dlg._candidates[1]["foreground"])


class TestDegradedEnvironments(unittest.TestCase):
    """别的电脑没有开始菜单快捷方式 / 注册表读不了时，不能崩，只能少列几条。"""

    def test_no_winreg_returns_empty(self):
        with mock.patch.object(lib, "winreg", None), \
                mock.patch.object(lib, "_scan_start_menu", return_value=[]):
            self.assertEqual(lib._scan_app_paths(), [])
            self.assertEqual(lib._scan_uninstall_entries(), [])
            self.assertEqual(lib.scan_installed_programs(), [])

    def test_no_start_menu_dirs(self):
        with mock.patch.object(lib, "_start_menu_dirs", return_value=[]):
            self.assertEqual(lib._scan_start_menu(), [])

    def test_missing_folder_for_install_location_is_ignored(self):
        """InstallLocation 指向一个已经不存在的目录时跳过，不抛错。"""
        self.assertEqual(lib.guess_main_exe(r"Z:\definitely\not\here"), "")


class TestLiveRefreshDoesNotDisturb(unittest.TestCase):
    """每秒刷新只能改状态，不许重建、不许抢选中、不许让列表跳。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def _dialog(self, running):
        import ui.dialogs.process_scan_dialog as mod
        with mock.patch.object(mod, "scan_running_processes", return_value=running), \
                mock.patch.object(mod, "scan_installed_programs", return_value=[]):
            dlg = mod.ProcessScanDialog()
            dlg._ensure_installed()
        dlg._timer.stop()
        self.addCleanup(dlg.deleteLater)
        return dlg

    def _refresh_with(self, dlg, running):
        import ui.dialogs.process_scan_dialog as mod
        with mock.patch.object(mod, "scan_running_processes", return_value=running):
            dlg._refresh_live()

    def test_state_change_updates_badge_in_place(self):
        """★ 同一个程序从「可见」变「已最小化」，只改徽标，不重建列表。"""
        front = {"name": "f.exe", "exe": r"C:\f\f.exe", "accessible": True,
                 "title": "前台程序", "z": 1, "foreground": True, "minimized": False}
        cand = {"name": "a.exe", "exe": r"C:\a\a.exe", "accessible": True,
                "title": "浏览器", "z": 2, "foreground": False, "minimized": False}
        dlg = self._dialog([front, cand])
        with mock.patch.object(dlg, "_apply_filter") as apply:
            self._refresh_with(dlg, [front, dict(cand, minimized=True, z=9999)])
            apply.assert_not_called()
        self.assertEqual(len(dlg._rows), 2)
        badges = [r["refs"]["badge"].text() for r in dlg._rows]
        self.assertIn("已最小化", badges)

    def test_new_process_does_not_steal_selection_nor_reorder(self):
        """★ 新进程只记账，不插行：顺序固定，选中不变，刷新按钮标出变动数。"""
        a = {"name": "a.exe", "exe": r"C://a//a.exe", "accessible": True,
             "title": "甲", "z": 1, "foreground": True, "minimized": False}
        b = {"name": "b.exe", "exe": r"C://b//b.exe", "accessible": True,
             "title": "乙", "z": 2, "foreground": False, "minimized": False}
        dlg = self._dialog([a, b])
        dlg.list.setCurrentRow(1)
        self.assertEqual(dlg._selected_sig()[0], "b.exe")
        c = {"name": "c.exe", "exe": r"C://c//c.exe", "accessible": True,
             "title": "新开的丙", "z": 0, "foreground": False, "minimized": False}
        self._refresh_with(dlg, [a, b, c])
        self.assertEqual(dlg._selected_sig()[0], "b.exe", "刷新抢走了用户的选择")
        self.assertEqual([x["name"] for x in dlg._candidates], ["a.exe", "b.exe"],
                         "每秒刷新不该偷偷插入新行")
        self.assertIn("1", dlg.btn_refresh.text(), "刷新按钮没标出有 1 个变动")

    def test_pending_changes_apply_automatically(self):
        """★ 有变动不能一直挂着：等够时间就自动重排，且保留选中。"""
        a = {"name": "a.exe", "exe": r"C://a//a.exe", "accessible": True,
             "title": "甲", "z": 1, "foreground": True, "minimized": False}
        b = {"name": "b.exe", "exe": r"C://b//b.exe", "accessible": True,
             "title": "乙", "z": 2, "foreground": False, "minimized": False}
        dlg = self._dialog([a])
        dlg._PENDING_DELAY = 0                 # 测试里不等两秒
        dlg.list.setCurrentRow(0)
        self._refresh_with(dlg, [a, b])        # 第一拍：只记账
        self.assertNotIn("b.exe", [c["name"] for c in dlg._candidates])
        self._refresh_with(dlg, [a, b])        # 第二拍：到点应用
        self.assertIn("b.exe", [c["name"] for c in dlg._candidates])
        self.assertEqual(dlg._selected_sig()[0], "a.exe", "自动重排丢了选中")

    def test_pending_waits_while_user_is_dragging(self):
        a = {"name": "a.exe", "exe": r"C://a//a.exe", "accessible": True,
             "title": "甲", "z": 1, "foreground": True, "minimized": False}
        b = {"name": "b.exe", "exe": r"C://b//b.exe", "accessible": True,
             "title": "乙", "z": 2, "foreground": False, "minimized": False}
        dlg = self._dialog([a])
        dlg._PENDING_DELAY = 0
        dlg._list_pressed = True               # 用户正按着列表
        self._refresh_with(dlg, [a, b])
        self._refresh_with(dlg, [a, b])
        self.assertNotIn("b.exe", [c["name"] for c in dlg._candidates])
        dlg._list_pressed = False              # 松手
        self._refresh_with(dlg, [a, b])
        self.assertIn("b.exe", [c["name"] for c in dlg._candidates])

    def test_exited_process_is_marked_not_removed(self):
        """进程退出：行留着标「已退出」，顺序和选中都不动。"""
        a = {"name": "a.exe", "exe": r"C://a//a.exe", "accessible": True,
             "title": "甲", "z": 1, "foreground": True, "minimized": False}
        b = {"name": "b.exe", "exe": r"C://b//b.exe", "accessible": True,
             "title": "乙", "z": 2, "foreground": False, "minimized": False}
        dlg = self._dialog([a, b])
        dlg.list.setCurrentRow(1)
        self._refresh_with(dlg, [a])
        self.assertEqual([x["name"] for x in dlg._candidates], ["a.exe", "b.exe"])
        self.assertEqual(dlg._rows[1]["refs"]["badge"].text(), "已退出")
        self.assertEqual(dlg._selected_sig()[0], "b.exe")


class TestExtraFieldScan(unittest.TestCase):
    """附加程序是分号分隔的多值字段：选完要追加，不能覆盖，更不能写进游戏程序。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def _dialog(self):
        from core.profile import Profile
        from ui.dialogs.profile_settings_dialog import ProfileSettingsDialog
        d = ProfileSettingsDialog(Profile({"id": "P1", "name": "t"}))
        self.addCleanup(d.deleteLater)
        return d

    def test_append_keeps_existing_and_skips_duplicates(self):
        from ui.dialogs.profile_settings_dialog import ProfileSettingsDialog
        self.assertEqual(ProfileSettingsDialog._append_proc_name("", "a.exe"), "a.exe")
        self.assertEqual(ProfileSettingsDialog._append_proc_name("a.exe", "b.exe"),
                         "a.exe;b.exe")
        self.assertEqual(ProfileSettingsDialog._append_proc_name("a.exe;b.exe", "a.exe"),
                         "a.exe;b.exe")

    def test_scan_into_extra_appends_instead_of_overwriting_game(self):
        d = self._dialog()
        d.edit_extra.setText("old.exe")
        d.edit_game.setText("game.exe")
        cand = {"name": "anti.exe", "exe": "", "accessible": False, "title": ""}
        with mock.patch("ui.dialogs.profile_settings_dialog.ProcessScanDialog") as MockDlg:
            inst = MockDlg.return_value
            inst.exec.return_value = True
            inst.selected_candidate.return_value = cand
            d._on_scan("extra")
        self.assertEqual(d.edit_extra.text(), "old.exe;anti.exe")
        self.assertEqual(d.edit_game.text(), "game.exe", "附加程序的选择不能写进游戏程序")


if __name__ == "__main__":
    unittest.main()
