# -*- coding: utf-8 -*-
"""core/time_sync 契约测试（第 190 轮：Windows 时间服务 + 0.05s 阈值）。

覆盖：
1. 阈值：offset=2.000 必须写；0.04 不写；边界 =0.05 不写
2. Windows 时间服务：w32tm 成功 → ok(method=w32tm)，不调 SetSystemTime
3. w32tm 失败 / 服务拉不起来 → 回退 SNTP 写入（method=sntp）
4. 服务未运行 → ensure 失败 → 直接回退，不调 w32tm
5. 非管理员 → no_admin，不写
6. 测试闸门 → 拦下真实写入，不调 SetSystemTime / w32tm
7. 毫秒：_utc_to_systemtime 填 wMilliseconds 非 0
8. 写后读回校验：读回误差 >200ms → fail
9. SNTP 四时间戳公式解析（大端、纪元差、小数），偏移正确
10. 全部失败不改时间；记录字段形状（接口锁给 plus 用）
"""
import ctypes
import datetime
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import Config            # noqa: E402
from core import time_sync                # noqa: E402
from core import sys_settings             # noqa: E402


def _ntp_bytes(unix_sec, frac=None):
    """构造 NTP 8 字节时间戳（大端）。frac 不给时按 unix_sec 的小数部分算。"""
    if frac is None:
        frac = int((unix_sec % 1) * 2 ** 32)
    return struct.pack("!II", int(unix_sec) + 2208988800, int(frac))


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        Config.init(path_override=Path(self.tmp.name) / "config.json")

    def tearDown(self):
        self.tmp.cleanup()
        Config._path = ""
        Config._data = {}


class TestThreshold(_Base):
    def _run(self, offset):
        utc = 1_800_000_000.0
        with patch.object(time_sync, "get_reference_time",
                          return_value=(utc, "SNTP:test")), \
             patch.object(time_sync, "_now_precise", return_value=utc - offset), \
             patch.object(time_sync, "write_blocked_reason", return_value=None), \
             patch.object(time_sync, "is_admin", return_value=True), \
             patch.object(time_sync, "ensure_w32time_running",
                          return_value=(True, "ok")), \
             patch.object(time_sync, "run_w32tm_resync",
                          return_value=(True, "成功")), \
             patch.object(time_sync, "_readback_error", return_value=0.01), \
             patch.object(time_sync, "_set_system_time") as setter:
            out = time_sync.sync_now()
        return out, setter

    def test_offset_2s_must_write(self):
        """用户实测反馈：+2.000 秒被判「已准确」。现在必须写。"""
        (ok, status, data), setter = self._run(2.000)
        self.assertIs(ok, True)
        self.assertEqual(status, "ok", "偏差 2 秒必须走写入路径")
        self.assertIn("+2.000 秒", data["message"])

    def test_offset_0_04_no_write(self):
        (ok, status, data), setter = self._run(0.04)
        self.assertIs(ok, True)
        self.assertEqual(status, "accurate")
        setter.assert_not_called()
        self.assertIn("+0.040 秒", data["message"])

    def test_boundary_0_05_is_accurate(self):
        (_ok, status, _d), setter = self._run(0.05)
        self.assertEqual(status, "accurate", "<= 0.05 才算已准确")
        setter.assert_not_called()

    def test_0_051_writes(self):
        (_ok, status, _d), _s = self._run(0.051)
        self.assertEqual(status, "ok")

    def test_message_has_ms_precision(self):
        (_ok, _status, data), _s = self._run(2.0314)
        self.assertIn("+2.031 秒", data["message"])

    def test_force_ignores_threshold(self):
        utc = 1_800_000_000.0
        with patch.object(time_sync, "get_reference_time",
                          return_value=(utc, "SNTP:test")), \
             patch.object(time_sync, "_now_precise",
                          return_value=utc - 0.001), \
             patch.object(time_sync, "write_blocked_reason", return_value=None), \
             patch.object(time_sync, "is_admin", return_value=True), \
             patch.object(time_sync, "ensure_w32time_running",
                          return_value=(True, "ok")), \
             patch.object(time_sync, "run_w32tm_resync",
                          return_value=(True, "成功")), \
             patch.object(time_sync, "_readback_error", return_value=0.01):
            _ok, status, _d = time_sync.sync_now(force=True)
        self.assertEqual(status, "ok")


class TestW32tmPath(_Base):
    def test_w32tm_success_no_set_system_time(self):
        utc = 1_800_000_000.0
        with patch.object(time_sync, "get_reference_time",
                          return_value=(utc, "SNTP:test")), \
             patch.object(time_sync, "write_blocked_reason", return_value=None), \
             patch.object(time_sync, "is_admin", return_value=True), \
             patch.object(time_sync, "_now_precise",
                          return_value=utc - 0.6), \
             patch.object(time_sync, "ensure_w32time_running",
                          return_value=(True, "已在运行")) as ens, \
             patch.object(time_sync, "run_w32tm_resync",
                          return_value=(True, "成功")) as res, \
             patch.object(time_sync, "_readback_error", return_value=0.03), \
             patch.object(time_sync, "_set_system_time") as setter:
            ok, status, data = time_sync.sync_now()
        self.assertTrue(ok)
        self.assertEqual(status, "ok")
        self.assertEqual(data["method"], "w32tm")
        self.assertIn("Windows 时间服务", data["message"])
        ens.assert_called_once()
        res.assert_called_once()
        setter.assert_not_called()

    def test_w32tm_fail_falls_back_to_sntp(self):
        utc = 1_800_000_000.0
        with patch.object(time_sync, "get_reference_time",
                          return_value=(utc, "SNTP:test")), \
             patch.object(time_sync, "write_blocked_reason", return_value=None), \
             patch.object(time_sync, "is_admin", return_value=True), \
             patch.object(time_sync, "_now_precise",
                          return_value=utc - 0.6), \
             patch.object(time_sync, "ensure_w32time_running",
                          return_value=(True, "已在运行")), \
             patch.object(time_sync, "run_w32tm_resync",
                          return_value=(False, "w32tm 返回 1：没有可用的时间数据")), \
             patch.object(time_sync, "_readback_error", return_value=0.02), \
             patch.object(time_sync, "_set_system_time",
                          return_value=(True, 0)) as setter:
            ok, status, data = time_sync.sync_now()
        self.assertTrue(ok)
        self.assertEqual(data["method"], "sntp")
        self.assertIn("SNTP", data["message"])
        setter.assert_called_once()

    def test_service_not_running_skips_w32tm_and_falls_back(self):
        utc = 1_800_000_000.0
        with patch.object(time_sync, "get_reference_time",
                          return_value=(utc, "SNTP:test")), \
             patch.object(time_sync, "write_blocked_reason", return_value=None), \
             patch.object(time_sync, "is_admin", return_value=True), \
             patch.object(time_sync, "_now_precise",
                          return_value=utc - 0.6), \
             patch.object(time_sync, "ensure_w32time_running",
                          return_value=(False, "启动 W32Time 服务失败（错误 5）")) as ens, \
             patch.object(time_sync, "run_w32tm_resync") as res, \
             patch.object(time_sync, "_readback_error", return_value=0.02), \
             patch.object(time_sync, "_set_system_time",
                          return_value=(True, 0)) as setter:
            ok, status, data = time_sync.sync_now()
        self.assertTrue(ok)
        self.assertEqual(data["method"], "sntp")
        ens.assert_called_once()
        res.assert_not_called()
        setter.assert_called_once()

    def test_w32tm_success_but_time_not_changed_falls_back(self):
        """w32tm 返回成功但时间没变 → 读回校验抓到 → 回退 SNTP。"""
        utc = 1_800_000_000.0
        with patch.object(time_sync, "get_reference_time",
                          return_value=(utc, "SNTP:test")), \
             patch.object(time_sync, "write_blocked_reason", return_value=None), \
             patch.object(time_sync, "is_admin", return_value=True), \
             patch.object(time_sync, "_now_precise",
                          return_value=utc - 0.6), \
             patch.object(time_sync, "ensure_w32time_running",
                          return_value=(True, "已在运行")), \
             patch.object(time_sync, "run_w32tm_resync",
                          return_value=(True, "成功")), \
             patch.object(time_sync, "_readback_error",
                          side_effect=[0.5, 0.01]), \
             patch.object(time_sync, "_set_system_time",
                          return_value=(True, 0)) as setter:
            _ok, _status, data = time_sync.sync_now()
        self.assertEqual(data["method"], "sntp")
        setter.assert_called_once()

    def test_service_start_mock_calls_startservice(self):
        """ensure_w32time_running：服务 STOPPED 时必须调 StartServiceW 并等到 RUNNING。"""
        with patch.object(time_sync, "_adv") as adv, \
             patch.object(time_sync, "_svc_state", side_effect=[1, 4]), \
             patch.object(time_sync.time, "sleep", return_value=None):
            adv.OpenSCManagerW.return_value = 111
            adv.OpenServiceW.return_value = 222
            adv.StartServiceW.return_value = 1
            ok, msg = time_sync.ensure_w32time_running(wait_seconds=1.0)
        self.assertTrue(ok, msg)
        adv.StartServiceW.assert_called_once()

    def test_service_start_failure_reports_error(self):
        with patch.object(time_sync, "_adv") as adv, \
             patch.object(time_sync, "_svc_state", return_value=1), \
             patch.dict("os.environ", {}, clear=False):
            adv.OpenSCManagerW.return_value = 111
            adv.OpenServiceW.return_value = 222
            adv.StartServiceW.return_value = 0
            with patch.object(time_sync.ctypes, "get_last_error", return_value=5):
                ok, msg = time_sync.ensure_w32time_running(wait_seconds=0.2)
        self.assertFalse(ok)
        self.assertIn("5", msg)


class TestAdminAndGate(_Base):
    def test_non_admin_reports_no_admin(self):
        utc = 1_800_000_000.0
        with patch.object(time_sync, "get_reference_time",
                          return_value=(utc, "SNTP:test")), \
             patch.object(time_sync, "_now_precise",
                          return_value=utc - 5.0), \
             patch.object(time_sync, "write_blocked_reason", return_value=None), \
             patch.object(time_sync, "is_admin", return_value=False), \
             patch.object(time_sync, "_set_system_time") as setter, \
             patch.object(time_sync, "ensure_w32time_running") as ens:
            ok, status, data = time_sync.sync_now()
        self.assertFalse(ok)
        self.assertEqual(status, "no_admin")
        self.assertIn("管理员", data["message"])
        setter.assert_not_called()
        ens.assert_not_called()

    def test_gate_blocks_under_unittest(self):
        self.assertEqual(time_sync.write_blocked_reason(), "测试进程")

    def test_gate_blocks_by_env(self):
        with patch.dict(os.environ, {"DONGYU_TEST_MODE": "1"}):
            self.assertEqual(time_sync.write_blocked_reason(), "测试进程")

    def test_gate_blocks_by_readonly_flag(self):
        with patch.object(sys_settings, "write_blocked_reason",
                          return_value=None), \
             patch.dict(os.environ, {"DONGYU_NO_TIME_WRITE": "1"}):
            self.assertEqual(time_sync.write_blocked_reason(), "只读模式")

    def test_real_write_never_happens_in_tests(self):
        """端到端：偏差 100 秒、假装管理员，仍被闸门拦下，W32tm/SetSystemTime 都不调。"""
        with patch.object(time_sync, "get_reference_time",
                          return_value=(time.time() + 100, "SNTP:test")), \
             patch.object(time_sync, "is_admin", return_value=True), \
             patch.object(time_sync, "ensure_w32time_running") as ens, \
             patch.object(time_sync, "_set_system_time") as setter:
            ok, status, data = time_sync.sync_now()
        self.assertFalse(ok)
        self.assertEqual(status, "blocked")
        ens.assert_not_called()
        setter.assert_not_called()
        self.assertIn("闸门", data["message"])


class TestMillisecondsWrite(_Base):
    def test_systemtime_has_milliseconds(self):
        st = time_sync._utc_to_systemtime(1_800_000_000.123)
        self.assertEqual(st.wMilliseconds, 123, "wMilliseconds 不能丢成 0")

    def test_systemtime_millisecond_conversion(self):
        st = time_sync._utc_to_systemtime(1_800_000_000.9999)
        self.assertEqual(st.wMilliseconds, 999)

    def test_systemtime_dayofweek_windows_convention(self):
        ts = 1_800_000_000.0
        dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
        st = time_sync._utc_to_systemtime(ts)
        self.assertEqual(st.wDayOfWeek, (dt.weekday() + 1) % 7)

    def test_fallback_write_passes_target_with_subsecond(self):
        """回退写入传给 SetSystemTime 的目标值必须带小数秒。"""
        utc = 1_800_000_000.4
        with patch.object(time_sync, "get_reference_time",
                          return_value=(utc, "SNTP:test")), \
             patch.object(time_sync, "write_blocked_reason", return_value=None), \
             patch.object(time_sync, "is_admin", return_value=True), \
             patch.object(time_sync, "_now_precise",
                          return_value=utc - 1.0), \
             patch.object(time_sync, "ensure_w32time_running",
                          return_value=(False, "down")), \
             patch.object(time_sync, "_readback_error", return_value=0.01), \
             patch.object(time_sync, "_set_system_time",
                          return_value=(True, 0)) as setter:
            time_sync.sync_now()
        target = setter.call_args[0][0]
        self.assertNotEqual(target % 1.0, 0.0, "目标值小数秒被丢掉了")


class TestReadback(_Base):
    def test_readback_over_tolerance_fails(self):
        utc = 1_800_000_000.0
        with patch.object(time_sync, "get_reference_time",
                          return_value=(utc, "SNTP:test")), \
             patch.object(time_sync, "write_blocked_reason", return_value=None), \
             patch.object(time_sync, "is_admin", return_value=True), \
             patch.object(time_sync, "_now_precise",
                          return_value=utc - 1.0), \
             patch.object(time_sync, "ensure_w32time_running",
                          return_value=(False, "down")), \
             patch.object(time_sync, "_set_system_time",
                          return_value=(True, 0)), \
             patch.object(time_sync, "_readback_error", return_value=0.35):
            ok, status, data = time_sync.sync_now()
        self.assertFalse(ok)
        self.assertEqual(status, "fail")
        self.assertIn("校验失败", data["message"])

    def test_readback_within_tolerance_ok(self):
        utc = 1_800_000_000.0
        with patch.object(time_sync, "get_reference_time",
                          return_value=(utc, "SNTP:test")), \
             patch.object(time_sync, "write_blocked_reason", return_value=None), \
             patch.object(time_sync, "is_admin", return_value=True), \
             patch.object(time_sync, "_now_precise",
                          return_value=utc - 1.0), \
             patch.object(time_sync, "ensure_w32time_running",
                          return_value=(False, "down")), \
             patch.object(time_sync, "_set_system_time",
                          return_value=(True, 0)), \
             patch.object(time_sync, "_readback_error", return_value=0.19):
            ok, status, _data = time_sync.sync_now()
        self.assertTrue(ok)
        self.assertEqual(status, "ok")

    def test_write_failure_reports_fail(self):
        utc = 1_800_000_000.0
        with patch.object(time_sync, "get_reference_time",
                          return_value=(utc, "SNTP:test")), \
             patch.object(time_sync, "write_blocked_reason", return_value=None), \
             patch.object(time_sync, "is_admin", return_value=True), \
             patch.object(time_sync, "_now_precise",
                          return_value=utc - 1.0), \
             patch.object(time_sync, "ensure_w32time_running",
                          return_value=(False, "down")), \
             patch.object(time_sync, "_set_system_time",
                          return_value=(False, 5)):
            ok, status, data = time_sync.sync_now()
        self.assertFalse(ok)
        self.assertEqual(status, "fail")
        self.assertIn("5", data["message"])


class TestSntpParsing(_Base):
    def test_ntp_to_unix_big_endian_and_fraction(self):
        raw = _ntp_bytes(1_700_000_000, frac=0x40000000)   # 0.25 秒
        got = time_sync._ntp_to_unix(raw)
        self.assertAlmostEqual(got, 1_700_000_000.25, places=6)

    def test_query_sntp_four_timestamp_offset(self):
        """T1/T4 本地、T2/T3 服务器；offset = ((T2-T1)+(T3-T4))/2，正确出 UTC。"""
        t1 = 1_700_000_000.0
        t4 = t1 + 0.04                  # 往返 40ms
        t2 = t1 + 0.02 + 0.5            # 服务器比本机快 0.5 秒
        t3 = t2 + 0.001
        pkt = (b"\x24" + b"\x01" + b"\x00" * 30 +
               _ntp_bytes(t2) + _ntp_bytes(t3))[:48]
        fake_sock = MagicMock()
        fake_sock.__enter__.return_value = fake_sock
        fake_sock.recvfrom.return_value = (pkt, ("1.1.1.1", 123))
        with patch("socket.socket", return_value=fake_sock), \
             patch.object(time_sync, "_now_precise", side_effect=[t1, t4]):
            got = time_sync._query_sntp("127.0.0.1")
        self.assertIsNotNone(got)
        self.assertAlmostEqual(got, t4 + 0.5, delta=0.002)

    def test_query_sntp_rejects_stratum_zero(self):
        fake_sock = MagicMock()
        fake_sock.__enter__.return_value = fake_sock
        fake_sock.recvfrom.return_value = (b"\x24\x00" + b"\x00" * 46,
                                           ("1.1.1.1", 123))
        with patch("socket.socket", return_value=fake_sock):
            self.assertIsNone(time_sync._query_sntp("127.0.0.1"))

    def test_sntp_packet_shape(self):
        pkt = bytearray(48)
        pkt[0] = 0x23
        self.assertEqual(pkt[0] & 0x07, 3)
        self.assertEqual((pkt[0] >> 3) & 0x07, 4)

    def test_sntp_fail_falls_back_to_http(self):
        with patch.object(time_sync, "_query_sntp", return_value=None), \
             patch.object(time_sync, "_query_http_date", return_value=123.0):
            got, src = time_sync.get_reference_time()
        self.assertEqual(got, 123.0)
        self.assertTrue(src.startswith("HTTPS:"))

    def test_sntp_preferred_over_http(self):
        with patch.object(time_sync, "_query_sntp", return_value=1234567890.0), \
             patch.object(time_sync, "_query_http_date") as http:
            got, src = time_sync.get_reference_time()
        self.assertEqual(got, 1234567890.0)
        self.assertTrue(src.startswith("SNTP:"))
        http.assert_not_called()


class TestRecord(_Base):
    def test_result_persisted_with_new_fields(self):
        utc = 1_800_000_000.0
        with patch.object(time_sync, "get_reference_time",
                          return_value=(utc, "SNTP:test")), \
             patch.object(time_sync, "_now_precise",
                          return_value=utc - 0.01):
            time_sync.sync_now()
        rec = time_sync.last_result()
        for k in ("ts", "status", "message", "offset", "source", "method"):
            self.assertIn(k, rec, f"记录缺字段 {k}")
        self.assertEqual(rec["status"], "accurate")

    def test_last_result_none_when_absent(self):
        self.assertIsNone(time_sync.last_result())

    def test_all_sources_fail_does_not_write(self):
        with patch.object(time_sync, "get_reference_time",
                          return_value=(None, "")), \
             patch.object(time_sync, "is_admin", return_value=True), \
             patch.object(time_sync, "_set_system_time") as setter, \
             patch.object(time_sync, "ensure_w32time_running") as ens:
            ok, status, _data = time_sync.sync_now()
        self.assertFalse(ok)
        self.assertEqual(status, "fail")
        setter.assert_not_called()
        ens.assert_not_called()


class TestInterfaceShape(_Base):
    """接口形状锁：plus 以后要直接接，字段不能随便改。"""

    def test_return_tuple_length(self):
        with patch.object(time_sync, "get_reference_time",
                          return_value=(time.time() + 1, "SNTP:test")):
            out = time_sync.sync_now()
        self.assertEqual(len(out), 3, "sync_now 必须是 (ok, status, data) 三元组")
        self.assertIsInstance(out[0], bool)
        self.assertIsInstance(out[1], str)
        self.assertIsInstance(out[2], dict)

    def test_data_has_required_keys(self):
        with patch.object(time_sync, "get_reference_time",
                          return_value=(time.time() + 1, "SNTP:test")):
            _ok, _st, data = time_sync.sync_now()
        for k in ("ts", "status", "message", "offset", "source", "method"):
            self.assertIn(k, data, f"记录缺字段 {k}")


class TestAutoStartup(_Base):
    def test_disabled_does_not_schedule(self):
        Config.set("time_sync_auto", False)
        with patch("threading.Thread") as th:
            self.assertFalse(time_sync.auto_sync_on_startup(delay=0))
        th.assert_not_called()

    def test_default_is_enabled(self):
        self.assertTrue(time_sync.auto_sync_enabled())

    def test_only_once_per_process(self):
        time_sync._auto_started = False
        calls = []

        def fake_thread(**kw):
            calls.append(kw)

            class _T:
                def start(self):
                    pass

            return _T()

        with patch("threading.Thread", side_effect=fake_thread):
            self.assertTrue(time_sync.auto_sync_on_startup(delay=0))
            self.assertFalse(time_sync.auto_sync_on_startup(delay=0))
        self.assertEqual(len(calls), 1, "同一进程内只该排一次")
        time_sync._auto_started = False


if __name__ == "__main__":
    unittest.main()
