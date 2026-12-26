"""快照「只回基线」语义（第 168 轮）：去重 / 基线恢复 / 迁移 / 分组 / 调用次数。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.snapshot import SnapshotStore          # noqa: E402

RES = {"w": 1920, "h": 1080, "hz": 60, "bpp": 32}
RES2 = {"w": 2560, "h": 1440, "hz": 144, "bpp": 32}


def fresh(tmpdir):
    SnapshotStore.init(path_override=Path(tmpdir) / "restore_state.json")


class TestCaptureDedupe(unittest.TestCase):
    def test_same_profile_twice_keeps_one(self):
        with tempfile.TemporaryDirectory() as d:
            fresh(d)
            SnapshotStore.capture("P1", "档案", "resolution", RES)
            SnapshotStore.capture("P1", "档案", "resolution", RES2)
            self.assertEqual(len(SnapshotStore._stacks["resolution"]), 1)
            self.assertEqual(SnapshotStore._stacks["resolution"][0]["before"], RES)

    def test_different_profiles_not_merged(self):
        with tempfile.TemporaryDirectory() as d:
            fresh(d)
            SnapshotStore.capture("P1", "A", "resolution", RES)
            SnapshotStore.capture("P2", "B", "resolution", RES2)
            self.assertEqual(len(SnapshotStore._stacks["resolution"]), 2)


class TestRestoreBaseline(unittest.TestCase):
    def test_restore_applies_baseline_once_and_clears(self):
        with tempfile.TemporaryDirectory() as d:
            fresh(d)
            SnapshotStore.capture("P1", "档案", "resolution", RES)
            SnapshotStore._stacks["resolution"].append({          # 模拟历史遗留
                "profile_id": "P1", "name": "档案", "before": RES2, "at": ""})
            with patch("core.snapshot._apply", return_value=(True, "ok")) as ap:
                SnapshotStore.restore_for_profile("P1")
            ap.assert_called_once_with("resolution", RES)
            self.assertFalse(SnapshotStore.has_pending())

    def test_restore_for_kind_clears_group(self):
        with tempfile.TemporaryDirectory() as d:
            fresh(d)
            SnapshotStore.capture("P1", "档案", "vibrance", {"level": 57})
            SnapshotStore._stacks["vibrance"].append(
                {"profile_id": "P1", "name": "档案", "before": {"level": 70}, "at": ""})
            with patch("core.snapshot._apply", return_value=(True, "ok")) as ap:
                ok, _ = SnapshotStore.restore_for_kind("P1", "vibrance")
            self.assertTrue(ok)
            ap.assert_called_once_with("vibrance", {"level": 57})
            self.assertEqual(SnapshotStore._stacks.get("vibrance", []), [])

    def test_restore_all_no_repeat_writes(self):
        with tempfile.TemporaryDirectory() as d:
            fresh(d)
            SnapshotStore.capture("P1", "A", "resolution", RES)
            SnapshotStore._stacks["resolution"] += [
                {"profile_id": "P1", "name": "A", "before": RES2, "at": ""},
                {"profile_id": "P2", "name": "B", "before": RES2, "at": ""},
            ]
            with patch("core.snapshot._apply", return_value=(True, "ok")) as ap:
                SnapshotStore.restore_all()
            self.assertEqual(ap.call_count, 2, "每组一次，不能逐条写")
            self.assertFalse(SnapshotStore.has_pending())


class TestMigration(unittest.TestCase):
    def test_load_collapses_39_to_one_and_writes_back(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "restore_state.json"
            entries = [{"profile_id": "P1", "name": "三角洲",
                        "before": {"w": 1000 + i, "h": 700, "hz": 60, "bpp": 32},
                        "at": "2026-12-01 10:00:00"} for i in range(39)]
            path.write_text(json.dumps(
                {"version": 1, "stacks": {"resolution": entries}},
                ensure_ascii=False), encoding="utf-8")

            SnapshotStore.init(path_override=path)
            self.assertEqual(len(SnapshotStore._stacks["resolution"]), 1)
            self.assertEqual(SnapshotStore._stacks["resolution"][0]["before"]["w"], 1000)

            on_disk = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(len(on_disk["stacks"]["resolution"]), 1,
                             "迁移后必须立即写回文件")


class TestPendingGrouping(unittest.TestCase):
    def test_one_item_per_group_with_folded_count(self):
        with tempfile.TemporaryDirectory() as d:
            fresh(d)
            SnapshotStore.capture("P1", "档案", "resolution", RES)
            SnapshotStore._stacks["resolution"] += [
                {"profile_id": "P1", "name": "档案", "before": RES2, "at": ""} for _ in range(3)]
            items = SnapshotStore.pending_items()
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["folded"], 3)
            self.assertIn("另有 3 条历史已折叠", items[0]["desc"])
            self.assertEqual(items[0]["before"] if "before" in items[0] else None, None)


if __name__ == "__main__":
    unittest.main()
