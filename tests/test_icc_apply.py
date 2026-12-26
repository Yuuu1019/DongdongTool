"""显示器 ICC 关联层（core/icc_apply.py）回归测试。

核心事实（第 63 轮实测）：
- SetICMProfileW 对显示器是假成功，改的是临时 DC，永远不生效；
- 真正生效的是 HKCU\\...\\ProfileAssociations\\Display 下的关联表；
- 开着「自动管理颜色」(ACM) 的机器读 ICMProfileAC，关着读 ICMProfile。
  只写 ICMProfile 的实现，在 ACM 机器上等于没写。

全程 mock：不写真实注册表、不碰开发机显示设置（模块自带测试闸）。
"""

import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import icc_apply  # noqa: E402


def _make_icc(version=0x04300000, vcgt=None):
    """造一个最小合法 ICC 字节流（足够被解析器读头 + tag 表）。"""
    header = bytearray(128)
    header[0:4] = struct.pack(">I", 0)              # size 占位
    header[8:12] = struct.pack(">I", version)
    header[12:16] = b"mntr"
    header[36:40] = b"acsp"
    tags = []
    body = bytearray()
    base = 128 + 4 + 12 * 1
    if vcgt is not None:
        blob = bytearray()
        blob += b"vcgt" + b"\x00\x00\x00\x00" + struct.pack(">I", 0)
        blob += struct.pack(">768H", *vcgt)
        tags.append((b"vcgt", base + len(body), len(blob)))
        body += blob
    out = bytearray(header)
    out += struct.pack(">I", len(tags))
    for sig, off, size in tags:
        out += sig + struct.pack(">II", off, size)
    out += body
    return bytes(out)


class TestIccVersion(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def _write(self, data, name="t.icc"):
        p = self.tmp / name
        p.write_bytes(data)
        return str(p)

    def test_v4(self):
        p = self._write(_make_icc(0x04300000))
        self.assertEqual(icc_apply.read_version(p), (4, 3))
        self.assertIn("v4", icc_apply.describe_version(p))

    def test_v2(self):
        p = self._write(_make_icc(0x02100000))
        self.assertEqual(icc_apply.read_version(p), (2, 1))
        self.assertIn("v2", icc_apply.describe_version(p))

    def test_v4_4(self):
        p = self._write(_make_icc(0x04400000))
        self.assertEqual(icc_apply.read_version(p), (4, 4))

    def test_zero_version_is_flagged(self):
        """二手转换工具写坏的 0.0 文件头要明说，不能当成正常 v2。"""
        p = self._write(_make_icc(0x00000002))
        self.assertEqual(icc_apply.read_version(p)[0], 0)
        self.assertIn("0.0", icc_apply.describe_version(p))

    def test_missing_file(self):
        self.assertEqual(icc_apply.read_version(str(self.tmp / "nope.icc")), (0, 0))


class TestVcgt(unittest.TestCase):
    def test_read_curve_v4(self):
        # 合法 LUT：三通道各自从 0 递增到 65535（旧用例用 (i*257)&0xFFFF 会回绕，
        # 那种曲线本来就不该被接受）
        ramp = [int(i * 65535 / 255) for i in range(256)] * 3
        tmp = Path(tempfile.mkdtemp()) / "a.icc"
        tmp.write_bytes(_make_icc(0x04300000, vcgt=ramp))
        got = icc_apply.read_vcgt(str(tmp))
        self.assertIsNotNone(got)
        self.assertEqual(len(got), 768)
        self.assertEqual(got[0], 0)

    def test_read_curve_v2(self):
        """v2 的 vcgt 结构与 v4 一致，必须同样能读。"""
        ramp = [int(i * 65535 / 255) for i in range(256)] * 3
        tmp = Path(tempfile.mkdtemp()) / "b.icc"
        tmp.write_bytes(_make_icc(0x02100000, vcgt=ramp))
        self.assertIsNotNone(icc_apply.read_vcgt(str(tmp)))

    def test_no_vcgt_returns_none(self):
        tmp = Path(tempfile.mkdtemp()) / "c.icc"
        tmp.write_bytes(_make_icc(0x04300000, vcgt=None))
        self.assertIsNone(icc_apply.read_vcgt(str(tmp)))


def _real_icc(name="new.icc"):
    """造一个真实存在的 ICC 文件，避免 apply_icc 的 os.path.exists 断言拦下。"""
    d = Path(tempfile.mkdtemp())
    p = d / name
    p.write_bytes(_make_icc(0x04300000))
    return str(p)


class TestListMerge(unittest.TestCase):
    """应用时把目标提到第一位、其余保留且不重复。"""

    def test_target_goes_first_and_dedup(self):
        before = {"ICMProfile": ["old.icc", "new.icc", "x.icc"], "ICMProfileAC": []}
        with patch.object(icc_apply, "_writes_blocked", return_value=False), \
                patch.object(icc_apply, "_read_lists", return_value=before), \
                patch.object(icc_apply, "_install_profile",
                             return_value=(True, "new.icc", "")), \
                patch.object(icc_apply, "advanced_color_enabled", return_value=True), \
                patch.object(icc_apply, "_write_lists",
                             return_value=(True, "ok")) as w, \
                patch.object(icc_apply, "_notify"), \
                patch.object(icc_apply, "load_backup", return_value={"x": 1}), \
                patch.object(icc_apply, "save_backup"), \
                patch.object(icc_apply, "describe_version", return_value="ICC v4.3"):
            icc_apply.apply_icc(_real_icc())
        payload = w.call_args[0][0]
        self.assertEqual(payload["ICMProfile"][0], "new.icc")
        self.assertEqual(payload["ICMProfile"].count("new.icc"), 1)
        self.assertIn("old.icc", payload["ICMProfile"])

    def test_ac_list_also_written(self):
        """ACM 机器读 ICMProfileAC，必须一起写，否则等于没做。"""
        before = {"ICMProfile": ["a.icc"], "ICMProfileAC": ["hdr.icm"]}
        with patch.object(icc_apply, "_writes_blocked", return_value=False), \
                patch.object(icc_apply, "_read_lists", return_value=before), \
                patch.object(icc_apply, "_install_profile",
                             return_value=(True, "a.icc", "")), \
                patch.object(icc_apply, "advanced_color_enabled", return_value=True), \
                patch.object(icc_apply, "_write_lists",
                             return_value=(True, "ok")) as w, \
                patch.object(icc_apply, "_notify"), \
                patch.object(icc_apply, "load_backup", return_value={"x": 1}), \
                patch.object(icc_apply, "save_backup"), \
                patch.object(icc_apply, "describe_version", return_value="ICC v4.3"):
            icc_apply.apply_icc(_real_icc("a.icc"))
        payload = w.call_args[0][0]
        self.assertEqual(payload["ICMProfileAC"][0], "a.icc")
        self.assertIn("hdr.icm", payload["ICMProfileAC"])


class TestVerification(unittest.TestCase):
    def _apply(self, after_lists, broken=False):
        before = {"ICMProfile": ["old.icc"], "ICMProfileAC": []}
        calls = {"n": 0}

        def fake_read():
            calls["n"] += 1
            return before if calls["n"] == 1 else after_lists

        with patch.object(icc_apply, "_writes_blocked", return_value=False), \
                patch.object(icc_apply, "_read_lists", side_effect=fake_read), \
                patch.object(icc_apply, "_install_profile",
                             return_value=(True, "new.icc", "")), \
                patch.object(icc_apply, "advanced_color_enabled", return_value=False), \
                patch.object(icc_apply, "_write_lists",
                             return_value=(False, "写不进去") if broken
                             else (True, "ok")), \
                patch.object(icc_apply, "_notify"), \
                patch.object(icc_apply, "load_backup", return_value={"x": 1}), \
                patch.object(icc_apply, "save_backup"), \
                patch.object(icc_apply, "describe_version", return_value="ICC v4.3"):
            return icc_apply.apply_icc(_real_icc())

    def test_readback_missing_reports_failure(self):
        """写完读回没有目标 = 没写进去，必须报失败。"""
        ok, msg = self._apply({"ICMProfile": ["old.icc"], "ICMProfileAC": []})
        self.assertFalse(ok)
        self.assertIn("没有写进", msg)

    def test_readback_present_reports_success(self):
        ok, msg = self._apply({"ICMProfile": ["new.icc"], "ICMProfileAC": []})
        self.assertTrue(ok, msg)

    def test_write_error_reports_failure(self):
        ok, msg = self._apply({"ICMProfile": ["new.icc"]}, broken=True)
        self.assertFalse(ok)


class TestGuards(unittest.TestCase):
    def test_writes_blocked_in_tests(self):
        """测试进程里必须拦住真实写入（会改开发机显示设置）。"""
        self.assertTrue(icc_apply._writes_blocked())

    def test_apply_refuses_in_test_process(self):
        ok, msg = icc_apply.apply_icc(r"C:\x.icc")
        self.assertFalse(ok)
        self.assertIn("测试进程", msg)

    def test_restore_refuses_in_test_process(self):
        ok, msg = icc_apply.restore_icc()
        self.assertFalse(ok)
        self.assertIn("测试进程", msg)

    def test_bad_extension(self):
        with patch.object(icc_apply, "_writes_blocked", return_value=False):
            ok, msg = icc_apply.apply_icc(r"C:\x.txt")
        self.assertFalse(ok)

    def test_missing_file(self):
        with patch.object(icc_apply, "_writes_blocked", return_value=False):
            ok, msg = icc_apply.apply_icc(r"C:\definitely\not\here.icc")
        self.assertFalse(ok)
        self.assertIn("不存在", msg)


class TestBackup(unittest.TestCase):
    def test_save_and_load_roundtrip(self):
        tmp = Path(tempfile.mkdtemp())
        p = str(tmp / "backup.json")
        vals = {"ICMProfile": ["a.icc"], "ICMProfileAC": ["b.icm"]}
        with patch.object(icc_apply, "backup_path", return_value=p):
            self.assertTrue(icc_apply.save_backup(vals))
            self.assertEqual(icc_apply.load_backup(), vals)

    def test_load_missing_returns_none(self):
        with patch.object(icc_apply, "backup_path", return_value=""):
            self.assertIsNone(icc_apply.load_backup())

    def test_corrupt_returns_none(self):
        tmp = Path(tempfile.mkdtemp())
        p = tmp / "b.json"
        p.write_text("{not json", encoding="utf-8")
        with patch.object(icc_apply, "backup_path", return_value=str(p)):
            self.assertIsNone(icc_apply.load_backup())


if __name__ == "__main__":
    unittest.main()


class TestDeviceClassGuard(unittest.TestCase):
    """第 68 轮：只有显示器类（mntr）profile 才允许挂到显示器上。

    把打印机 profile 塞进 ICMProfileAC 会让 Windows 色彩管线算出荒谬的转换
    矩阵，实机表现就是花屏 / 绿屏。
    """

    def _icc_with_class(self, cls=b"mntr"):
        header = bytearray(128)
        header[8:12] = struct.pack(">I", 0x04300000)
        header[12:16] = cls
        header[36:40] = b"acsp"
        return bytes(header) + struct.pack(">I", 0)

    def _write(self, cls):
        p = Path(tempfile.mkdtemp()) / "x.icc"
        p.write_bytes(self._icc_with_class(cls))
        return str(p)

    def test_monitor_class_passes(self):
        self.assertEqual(icc_apply.read_device_class(self._write(b"mntr")), "mntr")

    def test_printer_class_rejected(self):
        with patch.object(icc_apply, "_writes_blocked", return_value=False):
            ok, msg = icc_apply.apply_icc(self._write(b"prtr"))
        self.assertFalse(ok)
        self.assertIn("mntr", msg)

    def test_scanner_class_rejected(self):
        with patch.object(icc_apply, "_writes_blocked", return_value=False):
            ok, msg = icc_apply.apply_icc(self._write(b"scnr"))
        self.assertFalse(ok)
        self.assertIn("mntr", msg)

    def test_missing_class_is_readable(self):
        self.assertEqual(icc_apply.read_device_class("/nonexistent.icc"), "")


class TestLutSafety(unittest.TestCase):
    """第 72 轮：LUT 通路必须带三道闸。

    第 68 轮删掉 LUT 是因为**偏移算错**把垃圾写进了寄存器（绿屏+频闪），
    不是 LUT 本身不能用。现在恢复这条通路，但加上：
      1) 只允许 write_lut 调 SetDeviceGammaRamp（别的函数不许直接碰）；
      2) 非单调曲线一律拒绝；
      3) 写入后读回不一致自动回滚。
    """

    def test_gamma_ramp_only_in_write_helper(self):
        import ast
        src = (Path(__file__).resolve().parent.parent
               / "core" / "icc_apply.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        owners = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            for sub in ast.walk(node):
                if (isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "SetDeviceGammaRamp"):
                    owners.add(node.name)
        self.assertEqual(owners, {"_write_lut_raw"},
                         "SetDeviceGammaRamp 只允许出现在 _write_lut_raw 里，"
                         "其它地方必须走 write_lut（带校验和回滚）")

    def test_non_monotonic_rejected(self):
        bad = [0] * 768
        bad[10] = 60000
        bad[11] = 100          # 掉头 → 典型错位数据特征
        with patch.object(icc_apply, "_writes_blocked", return_value=False):
            ok, msg = icc_apply.write_lut(bad)
        self.assertFalse(ok)
        self.assertIn("单调", msg)

    def test_wrong_length_rejected(self):
        with patch.object(icc_apply, "_writes_blocked", return_value=False):
            ok, _msg = icc_apply.write_lut([0] * 100)
        self.assertFalse(ok)

    def test_ramp_call_present_but_guarded(self):
        src = (Path(__file__).resolve().parent.parent
               / "core" / "icc_apply.py").read_text(encoding="utf-8")
        body = src[src.index("def write_lut("):src.index("def restore_lut(")]
        self.assertIn("read_lut()", body, "写入后必须读回比对")
        self.assertIn("_write_lut_raw(old)", body, "读回不一致必须回滚")

    @staticmethod
    def _read_side_effect(name="new.icc"):
        """第一次读 = 应用前；之后读 = 已含目标（供读回校验）。"""
        before = {"ICMProfile": [], "ICMProfileAC": []}
        after = {"ICMProfile": [name], "ICMProfileAC": [name]}
        state = {"n": 0}

        def _f():
            state["n"] += 1
            return before if state["n"] == 1 else after
        return _f

    def test_apply_does_not_write_lut_without_vcgt(self):
        """没有 vcgt 的 profile 不该去动显卡 LUT（那可能是别人的校准）。"""
        target = _real_icc()
        with patch.object(icc_apply, "_writes_blocked", return_value=False), \
                patch.object(icc_apply, "_read_lists",
                             side_effect=self._read_side_effect()), \
                patch.object(icc_apply, "_install_profile",
                             return_value=(True, "new.icc", "")), \
                patch.object(icc_apply, "_write_lists", return_value=(True, "ok")), \
                patch.object(icc_apply, "advanced_color_enabled", return_value=True), \
                patch.object(icc_apply, "describe_version", return_value="ICC v4.3"), \
                patch.object(icc_apply, "read_vcgt", return_value=None), \
                patch.object(icc_apply, "write_lut") as wl:
            ok, msg = icc_apply.apply_icc(target)
        self.assertTrue(ok)
        wl.assert_not_called()
        self.assertIn("不含校准曲线", msg)

    def test_apply_writes_lut_when_vcgt_present(self):
        target = _real_icc()
        curve = [int(i * 65535 / 255) for i in range(256)] * 3
        with patch.object(icc_apply, "_writes_blocked", return_value=False), \
                patch.object(icc_apply, "_read_lists",
                             side_effect=self._read_side_effect()), \
                patch.object(icc_apply, "_install_profile",
                             return_value=(True, "new.icc", "")), \
                patch.object(icc_apply, "_write_lists", return_value=(True, "ok")), \
                patch.object(icc_apply, "advanced_color_enabled", return_value=True), \
                patch.object(icc_apply, "describe_version", return_value="ICC v4.3"), \
                patch.object(icc_apply, "read_vcgt", return_value=curve), \
                patch.object(icc_apply, "write_lut",
                             return_value=(True, "已写入显卡 LUT")) as wl:
            ok, msg = icc_apply.apply_icc(target)
        self.assertTrue(ok)
        wl.assert_called_once()
        self.assertIn("显卡 LUT", msg)

    def test_apply_reports_lut_failure_honestly(self):
        target = _real_icc()
        curve = [int(i * 65535 / 255) for i in range(256)] * 3
        with patch.object(icc_apply, "_writes_blocked", return_value=False), \
                patch.object(icc_apply, "_read_lists",
                             side_effect=self._read_side_effect()), \
                patch.object(icc_apply, "_install_profile",
                             return_value=(True, "new.icc", "")), \
                patch.object(icc_apply, "_write_lists", return_value=(True, "ok")), \
                patch.object(icc_apply, "advanced_color_enabled", return_value=True), \
                patch.object(icc_apply, "describe_version", return_value="ICC v4.3"), \
                patch.object(icc_apply, "read_vcgt", return_value=curve), \
                patch.object(icc_apply, "write_lut",
                             return_value=(False, "驱动拒绝")):
            ok, msg = icc_apply.apply_icc(target)
        self.assertTrue(ok, "关联表写成功仍算成功")
        self.assertIn("驱动拒绝", msg, "但必须如实说明画面可能没变")


class TestBaselineAndRestore(unittest.TestCase):
    """第 71 轮：还原「自己原来的 ICC」+ 撤销上一次应用。

    基线（icc_assoc_backup.json）= 程序第一次改动机器之前的样子，只在不存在时写；
    上一次（icc_assoc_last.json）= 每次 apply 前覆盖，供画面异常时一步回滚。
    """

    ORIG = {"ICMProfile": ["orig-a.icc", "orig-b.icc"], "ICMProfileAC": []}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bp = self.tmp / "icc_assoc_backup.json"
        self.lp = self.tmp / "icc_assoc_last.json"
        self.patches = [
            patch.object(icc_apply, "_writes_blocked", return_value=False),
            patch.object(icc_apply, "backup_path", return_value=str(self.bp)),
            patch.object(icc_apply, "last_path", return_value=str(self.lp)),
            patch.object(icc_apply, "_notify"),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    # ── 基线 ──
    def test_ensure_baseline_writes_once(self):
        with patch.object(icc_apply, "_read_lists", return_value=self.ORIG):
            ok, msg = icc_apply.ensure_baseline()
        self.assertTrue(ok, msg)
        self.assertEqual(icc_apply.load_backup(), self.ORIG)

    def test_ensure_baseline_never_overwrites(self):
        icc_apply.save_backup(self.ORIG)
        changed = {"ICMProfile": ["hacked.icc"], "ICMProfileAC": []}
        with patch.object(icc_apply, "_read_lists", return_value=changed) as m:
            ok, msg = icc_apply.ensure_baseline()
        self.assertTrue(ok)
        self.assertIn("不覆盖", msg)
        self.assertEqual(icc_apply.load_backup(), self.ORIG, "已有基线绝不能被覆盖")

    def test_ensure_baseline_skips_empty(self):
        with patch.object(icc_apply, "_read_lists",
                          return_value={"ICMProfile": [], "ICMProfileAC": []}):
            ok, _msg = icc_apply.ensure_baseline()
        self.assertFalse(ok)
        self.assertFalse(self.bp.exists(), "空关联不该写成基线")

    def test_ensure_baseline_skips_when_unreadable(self):
        with patch.object(icc_apply, "_read_lists", return_value=None):
            ok, _msg = icc_apply.ensure_baseline()
        self.assertFalse(ok)

    # ── 还原 ──
    def test_restore_without_baseline_is_actionable(self):
        ok, msg = icc_apply.restore_icc()
        self.assertFalse(ok)
        self.assertIn("颜色管理", msg)

    def test_restore_writes_baseline_back(self):
        icc_apply.save_backup(self.ORIG)
        written = {}

        def fake_write(values):
            written.update(values)
            return True, "已写入"

        # 第一次读 = 当前状态（与基线不同，才会真的写）；第二次读 = 写后校验
        state = {"ICMProfile": ["now.icc"], "ICMProfileAC": []}
        with patch.object(icc_apply, "_write_lists", side_effect=fake_write), \
                patch.object(icc_apply, "_read_lists",
                             side_effect=[state, self.ORIG]):
            ok, msg = icc_apply.restore_icc()
        self.assertTrue(ok, msg)
        self.assertEqual(written["ICMProfile"], self.ORIG["ICMProfile"])
        self.assertIn("orig-a.icc", msg)

    def test_restore_reports_when_system_rejects(self):
        """写回后读到的和预期不一致 → 如实报失败，不能假装还原成功。"""
        icc_apply.save_backup(self.ORIG)
        with patch.object(icc_apply, "_write_lists", return_value=(True, "已写入")), \
                patch.object(icc_apply, "_read_lists",
                             return_value={"ICMProfile": ["other.icc"],
                                           "ICMProfileAC": []}):
            ok, msg = icc_apply.restore_icc()
        self.assertFalse(ok)
        self.assertIn("不一致", msg)

    def test_restore_clears_last(self):
        icc_apply.save_backup(self.ORIG)
        icc_apply._save_last(self.ORIG)
        with patch.object(icc_apply, "_write_lists", return_value=(True, "ok")), \
                patch.object(icc_apply, "_read_lists", return_value=self.ORIG):
            icc_apply.restore_icc()
        self.assertFalse(self.lp.exists(), "还原到基线后「撤销上一次」应失效")

    # ── 撤销上一次 ──
    def test_undo_restores_last_state(self):
        last = {"ICMProfile": ["before-apply.icc"], "ICMProfileAC": []}
        icc_apply._save_last(last)
        # 撤销时「当前状态」应是应用后的样子，不能等于 last，否则是真·无需撤销
        current = {"ICMProfile": ["after-apply.icc"], "ICMProfileAC": []}
        with patch.object(icc_apply, "_write_lists", return_value=(True, "ok")), \
                patch.object(icc_apply, "_read_lists",
                             side_effect=[current, current, last]):
            ok, msg = icc_apply.undo_last_apply()
        self.assertTrue(ok, msg)
        self.assertIn("before-apply.icc", msg)

    def test_undo_without_record(self):
        ok, msg = icc_apply.undo_last_apply()
        self.assertFalse(ok)
        self.assertIn("没有", msg)

    def test_apply_saves_last_each_time(self):
        target = _real_icc()
        with patch.object(icc_apply, "_read_lists", return_value=self.ORIG), \
                patch.object(icc_apply, "_install_profile",
                             return_value=(True, os.path.basename(target), "")), \
                patch.object(icc_apply, "_write_lists", return_value=(True, "ok")), \
                patch.object(icc_apply, "advanced_color_enabled", return_value=True), \
                patch.object(icc_apply, "describe_version", return_value="ICC v4.3"):
            icc_apply.apply_icc(target)
        self.assertIsNotNone(icc_apply.load_last(), "应用前必须存一份可撤销状态")
        self.assertEqual(icc_apply.load_last()["ICMProfile"], self.ORIG["ICMProfile"])

    def test_apply_keeps_original_baseline(self):
        """连续应用两次，基线仍是最初那份。"""
        icc_apply.save_backup(self.ORIG)
        for name in ("a.icc", "b.icc"):
            target = _real_icc(name)
            with patch.object(icc_apply, "_read_lists", return_value=self.ORIG), \
                    patch.object(icc_apply, "_install_profile",
                                 return_value=(True, name, "")), \
                    patch.object(icc_apply, "_write_lists", return_value=(True, "ok")), \
                    patch.object(icc_apply, "advanced_color_enabled", return_value=True), \
                    patch.object(icc_apply, "describe_version", return_value="ICC v4.3"):
                icc_apply.apply_icc(target)
        self.assertEqual(icc_apply.load_backup(), self.ORIG)


class TestNamesOf(unittest.TestCase):
    def test_dedup_and_skip_empty(self):
        got = icc_apply._names_of({
            "ICMProfile": ["a.icc", "A.ICC", "", "b.icc"],
            "ICMProfileAC": ["a.icc", "c.icc"],
        })
        self.assertEqual(got, ["a.icc", "b.icc", "c.icc"])

    def test_only_existing_filters_missing(self):
        got = icc_apply._names_of(
            {"ICMProfile": ["definitely-not-here-xyz.icc"], "ICMProfileAC": []},
            only_existing=True,
        )
        self.assertEqual(got, [])

    def test_none_values(self):
        self.assertEqual(icc_apply._names_of(None), [])


class TestCurrentProfileNamesOrder(unittest.TestCase):
    """第 71 轮：注册表里的死引用不能排在第一位。

    用户机器上常有「文件已删、关联还在」的残留，界面取第一个当「应用中」，
    取到死引用就会显示一个根本不存在的文件名。
    """

    def test_existing_names_come_first(self):
        real = "sRGB Color Space Profile.icm"
        with patch.object(icc_apply, "_read_lists", return_value={
            "ICMProfile": ["gone-xyz.icc", real],
            "ICMProfileAC": [],
        }):
            names = icc_apply.current_profile_names()
        self.assertEqual(names[0], real, "真实存在的 profile 必须排第一")
        self.assertIn("gone-xyz.icc", names, "死引用保留但排后面")

    def test_empty_lists(self):
        with patch.object(icc_apply, "_read_lists",
                          return_value={"ICMProfile": [], "ICMProfileAC": []}):
            self.assertEqual(icc_apply.current_profile_names(), [])


class TestLutWriteRollback(unittest.TestCase):
    """第 72 轮：LUT 写入的读回校验与自动回滚。

    真机 LUT 一条都不能碰（会改开发机显示），这里全部 mock GDI。
    """

    LINEAR = [int(i * 65535 / 255) for i in range(256)] * 3

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.base = self.tmp / "icc_lut_backup.json"
        self.last = self.tmp / "icc_lut_last.json"
        for p in (
            patch.object(icc_apply, "_writes_blocked", return_value=False),
            patch.object(icc_apply, "_stability_delay", lambda: None),
            patch.object(icc_apply, "lut_backup_path",
                         side_effect=lambda name=icc_apply.LUT_BACKUP_NAME:
                         str(self.base if name == icc_apply.LUT_BACKUP_NAME
                             else self.last)),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_write_persists_backup_once(self):
        states = {"lut": list(self.LINEAR)}
        written = []

        def fake_raw(values):
            written.append(list(values))
            states["lut"] = list(values)
            return True

        new = [min(65535, int(v * 1.2)) for v in self.LINEAR]
        with patch.object(icc_apply, "_write_lut_raw", side_effect=fake_raw), \
                patch.object(icc_apply, "read_lut", side_effect=lambda: list(states["lut"])):
            ok, msg = icc_apply.write_lut(new)
            self.assertTrue(ok, msg)
            # 第二次写：基线不该被覆盖成新值
            ok2, _ = icc_apply.write_lut(new)
        self.assertTrue(ok2)
        self.assertEqual(icc_apply.load_lut_backup(), self.LINEAR,
                         "基线必须是最早那份，不能被第二次 apply 覆盖")

    def test_readback_mismatch_rolls_back(self):
        old = list(self.LINEAR)
        new = [min(65535, int(v * 1.5)) for v in old]
        calls = []

        def fake_raw(values):
            calls.append(list(values))
            return True

        # 读回永远是旧值 → 模拟驱动忽略写入
        with patch.object(icc_apply, "_write_lut_raw", side_effect=fake_raw), \
                patch.object(icc_apply, "read_lut", return_value=old):
            ok, msg = icc_apply.write_lut(new)
        self.assertFalse(ok)
        self.assertIn("回滚", msg)
        self.assertEqual(len(calls), 2, "写入 + 回滚各一次")
        self.assertEqual(calls[1], old, "回滚必须写回原值")

    def test_restore_lut_without_baseline(self):
        ok, msg = icc_apply.restore_lut()
        self.assertFalse(ok)
        self.assertIn("没有 LUT 基线", msg)

    def test_restore_lut_writes_baseline(self):
        icc_apply._save_lut_file(str(self.base), self.LINEAR)
        target = [min(65535, int(v * 1.3)) for v in self.LINEAR]
        state = {"lut": list(target)}
        with patch.object(icc_apply, "_write_lut_raw",
                          side_effect=lambda v: state.update(lut=list(v)) or True), \
                patch.object(icc_apply, "read_lut", side_effect=lambda: list(state["lut"])):
            ok, msg = icc_apply.restore_lut()
        self.assertTrue(ok, msg)
        self.assertEqual(state["lut"], self.LINEAR)

    def test_undo_last_lut(self):
        target = [min(65535, int(v * 1.4)) for v in self.LINEAR]
        icc_apply._save_lut_file(str(self.last), self.LINEAR)
        state = {"lut": list(target)}
        with patch.object(icc_apply, "_write_lut_raw",
                          side_effect=lambda v: state.update(lut=list(v)) or True), \
                patch.object(icc_apply, "read_lut", side_effect=lambda: list(state["lut"])):
            ok, msg = icc_apply.undo_last_lut()
        self.assertTrue(ok, msg)
        self.assertEqual(state["lut"], self.LINEAR)

    def test_undo_without_record(self):
        ok, msg = icc_apply.undo_last_lut()
        self.assertFalse(ok)
        self.assertIn("没有", msg)


class TestVcgtOffset(unittest.TestCase):
    """第 72 轮：vcgt 数据偏移必须自动探测。

    真实文件（1.icc）的数据从 offset 18 开始，按规范算出来的 12 读出来是
    错位的垃圾 —— 那就是第 68 轮绿屏事故的根因。
    """

    def _icc_with_blob(self, blob):
        header = bytearray(128)
        header[8:12] = struct.pack(">I", 0x04300000)
        header[12:16] = b"mntr"
        header[36:40] = b"acsp"
        base = 128 + 4 + 12
        out = bytearray(header)
        out += struct.pack(">I", 1)
        out += b"vcgt" + struct.pack(">II", base, len(blob))
        out += blob
        p = Path(tempfile.mkdtemp()) / "t.icc"
        p.write_bytes(bytes(out))
        return str(p)

    def test_offset_18_is_detected(self):
        curve = [int(i * 65535 / 255) for i in range(256)] * 3
        # 18 字节头：'vcgt' + 4 + type(4) + 6 字节额外头（真实文件的布局）
        blob = b"vcgt" + b"\x00" * 4 + struct.pack(">I", 0) + b"\x00" * 6
        blob += struct.pack(">768H", *curve)
        got = icc_apply.read_vcgt(self._icc_with_blob(blob))
        self.assertIsNotNone(got, "18 字节头的真实布局必须能读")
        self.assertEqual(got[128], curve[128])

    def test_offset_12_still_works(self):
        curve = [int(i * 65535 / 255) for i in range(256)] * 3
        blob = b"vcgt" + b"\x00" * 4 + struct.pack(">I", 0)
        blob += struct.pack(">768H", *curve)
        got = icc_apply.read_vcgt(self._icc_with_blob(blob))
        self.assertIsNotNone(got)

    def test_garbage_blob_rejected(self):
        blob = b"vcgt" + b"\x00" * 4 + struct.pack(">I", 0) + b"\xff" * 1548
        self.assertIsNone(icc_apply.read_vcgt(self._icc_with_blob(blob)),
                          "垃圾数据不许当成曲线返回")


class TestLutDeviation(unittest.TestCase):
    def test_linear_curve_zero(self):
        lin = [int(i * 65535 / 255) for i in range(256)] * 3
        dev, per = icc_apply.lut_deviation(lin)
        self.assertLess(dev, 0.5)
        self.assertEqual(per, (0.0, 0.0, 0.0))

    def test_bad_input(self):
        self.assertEqual(icc_apply.lut_deviation(None)[0], 0.0)
        self.assertEqual(icc_apply.lut_deviation([1, 2, 3])[0], 0.0)


class TestCancelAlignment(unittest.TestCase):
    """第 73 轮：「取消」必须让关联表和 LUT 同时退回同一个时刻。

    坑：先应用 A（有曲线）再应用 B（无曲线）。B 不动 LUT，如果当时没记
    LUT 快照，「取消 B」就会退到写 A 之前保存的旧 LUT —— 关联表回到 A，
    画面却回到 A 之前，两边错位。
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.base = self.tmp / "icc_lut_backup.json"
        self.last = self.tmp / "icc_lut_last.json"
        self.assoc = self.tmp / "icc_assoc_backup.json"
        self.assoc_last = self.tmp / "icc_assoc_last.json"
        for p in (
            patch.object(icc_apply, "_writes_blocked", return_value=False),
            patch.object(icc_apply, "lut_backup_path",
                         side_effect=lambda name=icc_apply.LUT_BACKUP_NAME:
                         str(self.base if name == icc_apply.LUT_BACKUP_NAME
                             else self.last)),
            patch.object(icc_apply, "backup_path", return_value=str(self.assoc)),
            patch.object(icc_apply, "last_path", return_value=str(self.assoc_last)),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_profile_without_vcgt_snapshots_lut(self):
        target = _real_icc()
        current = [int(i * 65535 / 255) for i in range(256)] * 3
        before = {"ICMProfile": [], "ICMProfileAC": []}
        after = {"ICMProfile": ["new.icc"], "ICMProfileAC": ["new.icc"]}
        seq = {"n": 0}

        def read_lists():
            seq["n"] += 1
            return before if seq["n"] == 1 else after

        with patch.object(icc_apply, "_read_lists", side_effect=read_lists), \
                patch.object(icc_apply, "_install_profile",
                             return_value=(True, "new.icc", "")), \
                patch.object(icc_apply, "_write_lists", return_value=(True, "ok")), \
                patch.object(icc_apply, "advanced_color_enabled", return_value=True), \
                patch.object(icc_apply, "describe_version", return_value="ICC v4.3"), \
                patch.object(icc_apply, "read_vcgt", return_value=None), \
                patch.object(icc_apply, "read_lut", return_value=current):
            ok, _msg = icc_apply.apply_icc(target)
        self.assertTrue(ok)
        self.assertEqual(icc_apply.load_lut_last(), current,
                         "无曲线的应用也要记一份 LUT 快照，否则取消会错位")

    def test_cancel_after_mixed_applies_lands_on_previous(self):
        """A(有曲线) → B(无曲线) → 取消，应回到 A 的状态而不是 A 之前。"""
        lut_a = [min(65535, int(v * 1.2)) for v in
                 ([int(i * 65535 / 255) for i in range(256)] * 3)]
        # 模拟 B 应用时记录的快照 = A 的状态
        icc_apply._save_lut_file(str(self.last), lut_a)
        icc_apply._save_last({"ICMProfile": ["a.icc"], "ICMProfileAC": []})
        icc_apply.save_backup({"ICMProfile": ["a.icc"], "ICMProfileAC": []})

        state = {"lut": list(lut_a)}
        with patch.object(icc_apply, "_write_lut_raw",
                          side_effect=lambda v: state.update(lut=list(v)) or True), \
                patch.object(icc_apply, "read_lut", side_effect=lambda: list(state["lut"])), \
                patch.object(icc_apply, "_write_lists", return_value=(True, "ok")), \
                patch.object(icc_apply, "_read_lists",
                             side_effect=[
                                 {"ICMProfile": ["b.icc"], "ICMProfileAC": []},
                                 {"ICMProfile": ["b.icc"], "ICMProfileAC": []},
                                 {"ICMProfile": ["a.icc"], "ICMProfileAC": []},
                             ]), \
                patch.object(icc_apply, "_notify"):
            ok, msg = icc_apply.undo_last_apply()
        self.assertTrue(ok, msg)
        self.assertEqual(state["lut"], lut_a, "取消后 LUT 应停在 A 的状态")


class TestCurveQuality(unittest.TestCase):
    """第 77 轮：从用户诊断包里抓到的坏曲线长什么样。

    真实样本 frty.icc：输入 0~17 级全输出 0，18 级跳到 549，
    256 级里 38 处平台。屏幕表现＝暗部死黑 + 渐变区色带/颗粒（用户说"噪点"）。
    """

    def test_linear_is_ok(self):
        lin = [int(i * 65535 / 255) for i in range(256)] * 3
        q = icc_apply.curve_quality(lin)
        self.assertTrue(q["ok"])
        self.assertEqual(q["severity"], "ok")
        self.assertEqual(q["reasons"], [])
        self.assertEqual(q["first_nonzero"], 1)

    def test_black_crush_detected(self):
        ramp = []
        for _ch in range(3):
            for i in range(256):
                v = 0 if i < 18 else int((i - 12) * 260)
                ramp.append(min(65535, v))
        q = icc_apply.curve_quality(ramp)
        self.assertEqual(q["severity"], "warn")
        self.assertGreaterEqual(q["first_nonzero"], 6)
        self.assertTrue(any("暗部被压死" in r for r in q["reasons"]))

    def test_flat_curve_detected(self):
        ramp = []
        for _ch in range(3):
            for i in range(256):
                ramp.append(0 if i < 40 else int((i - 40) * 304))
        q = icc_apply.curve_quality(ramp)
        self.assertGreaterEqual(q["flat_count"], 24)
        self.assertTrue(any("不平滑" in r for r in q["reasons"]))

    def test_big_jump_detected(self):
        ramp = []
        for _ch in range(3):
            for i in range(256):
                ramp.append(0 if i < 128 else 65535)
        q = icc_apply.curve_quality(ramp)
        self.assertGreaterEqual(q["peak_step"], 600)
        self.assertTrue(any("跳变" in r for r in q["reasons"]))

    def test_bad_input(self):
        self.assertFalse(icc_apply.curve_quality(None)["ok"])
        self.assertFalse(icc_apply.curve_quality([])["ok"])
        self.assertFalse(icc_apply.curve_quality([1, 2, 3])["ok"])


class TestRestoreEmptyBaseline(unittest.TestCase):
    """基线为空也要能还原 —— 关掉所有 ICC，回到系统默认。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(patch.stopall)
        patch.object(icc_apply, "_writes_blocked", return_value=False).start()
        patch.object(icc_apply, "backup_path",
                     return_value=str(self.tmp / "b.json")).start()
        patch.object(icc_apply, "last_path",
                     return_value=str(self.tmp / "l.json")).start()
        patch.object(icc_apply, "lut_backup_path",
                     return_value=str(self.tmp / "lutb.json")).start()
        patch.object(icc_apply, "_notify").start()

    def test_empty_baseline_counts_as_present(self):
        icc_apply.save_backup({"ICMProfile": [], "ICMProfileAC": []})
        self.assertTrue(icc_apply.has_baseline(),
                        "空基线也是合法记录，不能当成「没有」")

    def test_restore_empty_baseline_clears_lists(self):
        icc_apply.save_backup({"ICMProfile": [], "ICMProfileAC": []})
        written = {}

        def fake_write(values):
            written.update(values)
            return True, "已写入"

        current = {"ICMProfile": ["frty.icc"], "ICMProfileAC": ["frty.icc"]}
        empty = {"ICMProfile": [], "ICMProfileAC": []}
        with patch.object(icc_apply, "_write_lists", side_effect=fake_write), \
                patch.object(icc_apply, "_read_lists",
                             side_effect=[current, empty]):
            ok, msg = icc_apply.restore_icc()
        self.assertTrue(ok, msg)
        self.assertEqual(written["ICMProfile"], [])
        self.assertEqual(written["ICMProfileAC"], [])
        self.assertIn("系统默认", msg)


class TestRestoreIdempotent(unittest.TestCase):
    """第 78 轮：已经等于基线就别再写一次。

    自动化重复触发还原时，反复写注册表会带动 Explorer 重绘，
    用户看到的就是桌面图标和鼠标光标一直闪。
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(patch.stopall)
        patch.object(icc_apply, "_writes_blocked", return_value=False).start()
        patch.object(icc_apply, "backup_path",
                     return_value=str(self.tmp / "b.json")).start()
        patch.object(icc_apply, "last_path",
                     return_value=str(self.tmp / "l.json")).start()
        patch.object(icc_apply, "lut_backup_path",
                     return_value=str(self.tmp / "lutb.json")).start()
        patch.object(icc_apply, "_notify").start()

    def test_no_write_when_already_equal(self):
        base = {"ICMProfile": ["a.icc", "b.icc"], "ICMProfileAC": []}
        icc_apply.save_backup(base)
        with patch.object(icc_apply, "_read_lists", return_value=dict(base)), \
                patch.object(icc_apply, "_write_lists") as write:
            ok, msg = icc_apply.restore_icc()
        self.assertTrue(ok, msg)
        write.assert_not_called()

    def test_writes_when_different(self):
        base = {"ICMProfile": ["a.icc"], "ICMProfileAC": []}
        icc_apply.save_backup(base)
        cur = {"ICMProfile": ["other.icc"], "ICMProfileAC": []}
        with patch.object(icc_apply, "_read_lists",
                          side_effect=[cur, base]), \
                patch.object(icc_apply, "_write_lists",
                             return_value=(True, "已写入")) as write:
            ok, _msg = icc_apply.restore_icc()
        self.assertTrue(ok)
        write.assert_called_once()


class TestNotifyThrottled(unittest.TestCase):
    """第 78 轮：默认不广播 WM_SETTINGCHANGE("ICM")。

    广播会让资源管理器重载色彩设置、重绘桌面图标与光标。用户反馈
    「应用 ICC 后回桌面图标和指针一直闪」，就是反复应用时反复广播造成的。
    而广播对功能没有收益（画面变化由我们自己写 LUT 完成）。
    """

    def test_no_broadcast_by_default(self):
        import ctypes
        with patch.dict("os.environ", {}, clear=False), \
                patch.object(ctypes.windll.user32, "SendMessageTimeoutW") as send:
            os.environ.pop(icc_apply.NOTIFY_ENV, None)
            icc_apply._notify()
        send.assert_not_called()

    def test_broadcast_when_env_enabled(self):
        import ctypes
        with patch.dict("os.environ", {icc_apply.NOTIFY_ENV: "1"}), \
                patch.object(ctypes.windll.user32, "SendMessageTimeoutW") as send:
            icc_apply._notify()
        send.assert_called_once()


class TestApplyIdempotent(unittest.TestCase):
    """第 78 轮：已经一模一样就别再动系统。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(patch.stopall)
        patch.object(icc_apply, "_writes_blocked", return_value=False).start()
        patch.object(icc_apply, "backup_path",
                     return_value=str(self.tmp / "b.json")).start()
        patch.object(icc_apply, "last_path",
                     return_value=str(self.tmp / "l.json")).start()
        patch.object(icc_apply, "lut_backup_path",
                     return_value=str(self.tmp / "lutb.json")).start()
        patch.object(icc_apply, "advanced_color_enabled",
                     return_value=False).start()
        patch.object(icc_apply, "describe_version",
                     return_value="ICC v4.3").start()
        patch.object(icc_apply, "_notify").start()

    def test_second_apply_is_noop(self):
        curve = [int(i * 65535 / 255) for i in range(256)] * 3
        target = _real_icc("again.icc")
        name = os.path.basename(target)
        state = {"ICMProfile": [name, "sRGB.icm"], "ICMProfileAC": [name]}

        with patch.object(icc_apply, "_read_lists", return_value=state), \
                patch.object(icc_apply, "read_vcgt", return_value=curve), \
                patch.object(icc_apply, "read_lut", return_value=list(curve)), \
                patch.object(icc_apply, "_install_profile") as install, \
                patch.object(icc_apply, "_write_lists") as write, \
                patch.object(icc_apply, "write_lut") as wl:
            ok, msg = icc_apply.apply_icc(target)
        self.assertTrue(ok, msg)
        self.assertIn("已经是当前配置", msg)
        install.assert_not_called()
        write.assert_not_called()
        wl.assert_not_called()

    def test_lut_differs_means_real_apply(self):
        curve = [min(65535, int(i * 65535 / 255 * 1.2)) for i in range(256)] * 3
        linear = [int(i * 65535 / 255) for i in range(256)] * 3
        target = _real_icc("diff.icc")
        name = os.path.basename(target)
        state = {"ICMProfile": [name], "ICMProfileAC": [name]}

        with patch.object(icc_apply, "_read_lists",
                          side_effect=lambda: dict(state)), \
                patch.object(icc_apply, "read_vcgt", return_value=curve), \
                patch.object(icc_apply, "read_lut", return_value=list(linear)), \
                patch.object(icc_apply, "_install_profile",
                             return_value=(True, name, "")), \
                patch.object(icc_apply, "_write_lists",
                             return_value=(True, "已写入")), \
                patch.object(icc_apply, "write_lut",
                             return_value=(True, "已写入显卡 LUT")) as wl:
            ok, msg = icc_apply.apply_icc(target)
        self.assertTrue(ok, msg)
        wl.assert_called_once()


class TestLutStabilityCheck(unittest.TestCase):
    """第 79 轮：写入后 1.2 秒复检——驱动「收下又改回去」的拉锯就是闪烁。

    高刷 + HDR/10bit 组合的驱动会周期性重载 LUT，立即读回证明不了它留着不改。
    """

    LINEAR = [int(i * 65535 / 255) for i in range(256)] * 3

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.base = self.tmp / "icc_lut_backup.json"
        self.last = self.tmp / "icc_lut_last.json"
        self.calls = []

        def fake_write(values):
            self.calls.append(list(values))
            return True

        for p in (
            patch.object(icc_apply, "_writes_blocked", return_value=False),
            patch.object(icc_apply, "lut_backup_path",
                         side_effect=lambda name=icc_apply.LUT_BACKUP_NAME:
                         str(self.base if name == icc_apply.LUT_BACKUP_NAME
                             else self.last)),
            patch.object(icc_apply, "_write_lut_raw", side_effect=fake_write),
            patch.object(icc_apply, "_stability_delay", lambda: None),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_system_reverting_triggers_rollback(self):
        """写入成功 → 复检时被改回 → 自动回滚并明确说明这是闪烁机制。"""
        new = [min(65535, int(v * 1.3)) for v in self.LINEAR]
        states = [list(self.LINEAR), list(new), list(self.LINEAR)]  # 写后=新值，复检=被改回
        with patch.object(icc_apply, "read_lut", side_effect=lambda: states.pop(0)):
            ok, msg = icc_apply.write_lut(new)
        self.assertFalse(ok)
        self.assertIn("不接受这条曲线", msg)
        self.assertIn("一直闪", msg)
        self.assertEqual(self.calls[-1], self.LINEAR, "必须回滚到原值")

    def test_stable_curve_passes(self):
        new = [min(65535, int(v * 1.2)) for v in self.LINEAR]
        state = {"lut": list(self.LINEAR)}

        def fake_write(values):
            state["lut"] = list(values)
            return True

        with patch.object(icc_apply, "_write_lut_raw", side_effect=fake_write), \
                patch.object(icc_apply, "read_lut",
                             side_effect=lambda: list(state["lut"])):
            ok, msg = icc_apply.write_lut(new)
        self.assertTrue(ok, msg)

    def test_check_can_be_disabled(self):
        new = [min(65535, int(v * 1.2)) for v in self.LINEAR]
        state = {"lut": list(self.LINEAR)}

        def fake_write(values):
            state["lut"] = list(values)
            return True

        reads = {"n": 0}

        def fake_read():
            reads["n"] += 1
            return list(state["lut"])

        with patch.object(icc_apply, "_write_lut_raw", side_effect=fake_write), \
                patch.object(icc_apply, "read_lut", side_effect=fake_read):
            ok, _msg = icc_apply.write_lut(new, stability_check=False)
        self.assertTrue(ok)
        self.assertEqual(reads["n"], 2, "关闭复检时只读两次（原值 + 立即读回）")


class TestRefreshRateHint(unittest.TestCase):
    """高刷 + HDR 组合在成功消息里要给出退路。"""

    def test_high_refresh_hint_appended(self):
        target = _real_icc()
        curve = [int(i * 65535 / 255) for i in range(256)] * 3
        before = {"ICMProfile": [], "ICMProfileAC": []}
        after = {"ICMProfile": ["again2.icc"], "ICMProfileAC": ["again2.icc"]}
        seq = {"n": 0}

        def read_lists():
            seq["n"] += 1
            return before if seq["n"] == 1 else after

        with patch.object(icc_apply, "_writes_blocked", return_value=False),                 patch.object(icc_apply, "_read_lists", side_effect=read_lists),                 patch.object(icc_apply, "_install_profile",
                             return_value=(True, "again2.icc", "")),                 patch.object(icc_apply, "_write_lists", return_value=(True, "ok")),                 patch.object(icc_apply, "advanced_color_enabled", return_value=True),                 patch.object(icc_apply, "describe_version", return_value="ICC v4.3"),                 patch.object(icc_apply, "read_vcgt", return_value=curve),                 patch.object(icc_apply, "write_lut", return_value=(True, "已写入")),                 patch.object(icc_apply, "display_refresh_rate", return_value=260):
            ok, msg = icc_apply.apply_icc(target)
        self.assertTrue(ok)
        self.assertIn("260Hz", msg)
        self.assertIn("还原原来的 ICC", msg)

    def test_normal_refresh_no_hint(self):
        target = _real_icc("plain.icc")
        curve = [int(i * 65535 / 255) for i in range(256)] * 3
        before = {"ICMProfile": [], "ICMProfileAC": []}
        after = {"ICMProfile": ["plain.icc"], "ICMProfileAC": ["plain.icc"]}
        seq = {"n": 0}

        def read_lists():
            seq["n"] += 1
            return before if seq["n"] == 1 else after

        with patch.object(icc_apply, "_writes_blocked", return_value=False),                 patch.object(icc_apply, "_read_lists", side_effect=read_lists),                 patch.object(icc_apply, "_install_profile",
                             return_value=(True, "plain.icc", "")),                 patch.object(icc_apply, "_write_lists", return_value=(True, "ok")),                 patch.object(icc_apply, "advanced_color_enabled", return_value=False),                 patch.object(icc_apply, "describe_version", return_value="ICC v4.3"),                 patch.object(icc_apply, "read_vcgt", return_value=curve),                 patch.object(icc_apply, "write_lut", return_value=(True, "已写入")),                 patch.object(icc_apply, "display_refresh_rate", return_value=144):
            ok, msg = icc_apply.apply_icc(target)
        self.assertTrue(ok)
        self.assertNotIn("Hz", msg)


class TestMissingAssocKey(unittest.TestCase):
    """显示器实例换了之后关联键会不存在 —— 必须自动新建，而不是报错。

    真实场景：换线 / 显示器重连 / 驱动更新后，Windows 给显示器分配新的实例号
    （0004 → 0005），旧键里的 profile 不会跟过去，新键一开始根本不存在。
    老实现直接失败，用户看到的就是「之前能用，用着用着就不能用了」。
    """

    def test_assoc_root_uses_single_existing_key_when_enum_fails(self):
        with patch.object(icc_apply, "display_instance_key", return_value=""), \
                patch.object(icc_apply, "_display_class_subkeys",
                             return_value=["0004"]):
            root = icc_apply._assoc_root()
        self.assertTrue(root.endswith("0004"), root)

    def test_assoc_root_empty_when_ambiguous(self):
        with patch.object(icc_apply, "display_instance_key", return_value=""), \
                patch.object(icc_apply, "_display_class_subkeys",
                             return_value=["0001", "0002"]):
            self.assertEqual(icc_apply._assoc_root(), "")

    def test_apply_creates_missing_key_and_proceeds(self):
        calls = {"ensure": 0}

        def ensure():
            calls["ensure"] += 1
            return True, r"{4d36e96e-e325-11ce-bfc1-08002be10318}\0009"

        after = {"ICMProfile": ["new.icc"], "ICMProfileAC": ["new.icc"]}
        with patch.object(icc_apply, "_writes_blocked", return_value=False), \
                patch.object(icc_apply, "_read_lists",
                             side_effect=[None, after]), \
                patch.object(icc_apply, "_ensure_assoc_key", side_effect=ensure), \
                patch.object(icc_apply, "_install_profile",
                             return_value=(True, "new.icc", "")), \
                patch.object(icc_apply, "advanced_color_enabled",
                             return_value=False), \
                patch.object(icc_apply, "_write_lists",
                             return_value=(True, "ok")), \
                patch.object(icc_apply, "_notify"), \
                patch.object(icc_apply, "load_backup", return_value={"x": 1}), \
                patch.object(icc_apply, "save_backup"), \
                patch.object(icc_apply, "_save_last"), \
                patch.object(icc_apply, "read_vcgt", return_value=None), \
                patch.object(icc_apply, "read_lut", return_value=None):
            ok, msg = icc_apply.apply_icc(_real_icc("new.icc"))
        self.assertTrue(ok, msg)
        self.assertEqual(calls["ensure"], 1,
                         "关联键不存在时必须尝试新建，不能直接失败")

    def test_apply_reports_when_key_cannot_be_created(self):
        with patch.object(icc_apply, "_writes_blocked", return_value=False), \
                patch.object(icc_apply, "_read_lists", return_value=None), \
                patch.object(icc_apply, "_ensure_assoc_key",
                             return_value=(False, "无法确定当前显示器的关联项位置")):
            ok, msg = icc_apply.apply_icc(_real_icc("x.icc"))
        self.assertFalse(ok)
        self.assertIn("无法确定", msg)


class TestSourceFileGoneButInstalled(unittest.TestCase):
    """源 ICC 被删/移走：只要系统色彩目录里有同名副本，就继续用它。"""

    def test_uses_color_dir_copy_when_source_missing(self):
        import tempfile as _tf
        color_dir = _tf.mkdtemp()
        installed = os.path.join(color_dir, "gone.icc")
        Path(installed).write_bytes(_make_icc(0x04300000))
        before = {"ICMProfile": [], "ICMProfileAC": []}
        after = {"ICMProfile": ["gone.icc"], "ICMProfileAC": ["gone.icc"]}
        with patch.object(icc_apply, "_writes_blocked", return_value=False), \
                patch.object(icc_apply, "COLOR_DIR", color_dir), \
                patch.object(icc_apply, "_read_lists",
                             side_effect=[before, after]), \
                patch.object(icc_apply, "_install_profile",
                             return_value=(True, "gone.icc", "")), \
                patch.object(icc_apply, "advanced_color_enabled",
                             return_value=False), \
                patch.object(icc_apply, "_write_lists",
                             return_value=(True, "ok")), \
                patch.object(icc_apply, "_notify"), \
                patch.object(icc_apply, "load_backup", return_value={"x": 1}), \
                patch.object(icc_apply, "save_backup"), \
                patch.object(icc_apply, "_save_last"), \
                patch.object(icc_apply, "read_vcgt", return_value=None), \
                patch.object(icc_apply, "read_lut", return_value=None):
            ok, msg = icc_apply.apply_icc(r"C:/Users/someone/Desktop/gone.icc")
        self.assertTrue(ok, msg)


class TestDisplayInstanceChoice(unittest.TestCase):
    """双屏：关联键必须优先主屏，否则配置写到副屏、主屏看着没效果。"""

    def test_primary_preferred_even_if_listed_later(self):
        self.assertEqual(
            icc_apply._pick_instance_key([(False, "A"), (True, "B")]), "B")

    def test_fallback_first_when_no_primary(self):
        self.assertEqual(
            icc_apply._pick_instance_key([(False, "A"), (False, "B")]), "A")

    def test_empty(self):
        self.assertEqual(icc_apply._pick_instance_key([]), "")
        self.assertEqual(icc_apply._pick_instance_key([(True, "")]), "")


class TestResolveInstalled(unittest.TestCase):
    """路径解析：原文件在就用原文件，不在就用色彩目录副本。"""

    def test_existing_path_wins(self):
        p = _real_icc("keep.icc")
        self.assertEqual(icc_apply.resolve_installed(p), p)

    def test_missing_uses_color_dir_copy(self):
        d = tempfile.mkdtemp()
        copy = os.path.join(d, "moved.icc")
        Path(copy).write_bytes(_make_icc(0x04300000))
        with patch.object(icc_apply, "COLOR_DIR", d):
            got = icc_apply.resolve_installed(r"C:/Users/x/Desktop/moved.icc")
        self.assertEqual(got, copy)

    def test_missing_both_returns_empty(self):
        with patch.object(icc_apply, "COLOR_DIR", tempfile.mkdtemp()):
            self.assertEqual(
                icc_apply.resolve_installed(r"C:/nope/x.icc"), "")
        self.assertEqual(icc_apply.resolve_installed(""), "")


class TestAssocKeyFallbacks(unittest.TestCase):
    """EDD / DisplayConfig 都拿不到实例时的兜底选择（虚拟显示、串流环境）。"""

    def test_recent_write_picks_newest_key(self):
        import winreg

        class Ctx:
            def __init__(self, ts):
                self.ts = ts

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        ts_map = {"0001": 100, "0002": 300, "0003": 200}

        def open_key(hive, path, *a, **k):
            return Ctx(ts_map.get(path.split("\\")[-1], 0))

        with patch.object(icc_apply, "_display_class_subkeys",
                          return_value=list(ts_map)), \
                patch.object(winreg, "OpenKey", side_effect=open_key), \
                patch.object(winreg, "QueryInfoKey",
                             side_effect=lambda k: (0, 0, k.ts)):
            key = icc_apply._instance_key_from_recent_write()
        self.assertTrue(key.endswith("0002"), key)

    def test_prefers_key_containing_active_profile(self):
        import winreg

        values = {"0001": ["a.icm"], "0002": ["b.icm", "target.icc"]}

        class Ctx:
            def __init__(self, name):
                self.name = name

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def open_key(hive, path, *a, **k):
            return Ctx(path.split("\\")[-1])

        def query_value(k, name):
            if name != "ICMProfile":
                raise FileNotFoundError
            return (values.get(k.name, []), 7)

        with patch.object(icc_apply, "_display_class_subkeys",
                          return_value=list(values)), \
                patch.object(winreg, "OpenKey", side_effect=open_key), \
                patch.object(winreg, "QueryValueEx", side_effect=query_value):
            key = icc_apply._instance_key_containing_active_profile("target.icc")
        self.assertTrue(key.endswith("0002"), key)

    def test_no_fallback_returns_empty(self):
        import winreg
        with patch.object(icc_apply, "_display_class_subkeys", return_value=[]), \
                patch.object(winreg, "OpenKey", side_effect=FileNotFoundError):
            self.assertEqual(icc_apply._instance_key_from_recent_write(), "")


class TestUndoNoOp(unittest.TestCase):
    """「上一次应用前的状态」和现在一样时，撤销必须返回失败。

    否则调用方（自动化「恢复 ICC」）会以为撤销成功，不再回退到基线 ——
    用户看到的就是「点了恢复，配置一点没变」。
    """

    SAME = {"ICMProfile": ["a.icc"], "ICMProfileAC": ["a.icc"]}

    def test_same_state_reports_not_needed(self):
        with patch.object(icc_apply, "_writes_blocked", return_value=False), \
                patch.object(icc_apply, "load_last", return_value=self.SAME), \
                patch.object(icc_apply, "_read_lists", return_value=self.SAME):
            ok, msg = icc_apply.undo_last_apply()
        self.assertFalse(ok)
        self.assertIn("无需撤销", msg)


class TestCancelFallsBackToBaseline(unittest.TestCase):
    """撤销无效时要退到「最初基线」，而不是报一句成功就完事。"""

    def test_cancel_uses_restore_when_undo_noop(self):
        from core import icc_library
        with patch.object(icc_apply, "undo_last_apply",
                          return_value=(False, "无需撤销")), \
                patch.object(icc_apply, "restore_icc",
                             return_value=(True, "已还原为系统默认")) as restore:
            ok, msg = icc_library.cancel_icc()
        self.assertTrue(ok, msg)
        self.assertIn("还原", msg)
        restore.assert_called_once()
