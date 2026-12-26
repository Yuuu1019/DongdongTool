"""toast 显示时长：按文字量自适应（第 90 轮）。

用户反馈「提示一闪就没，没读完」。固定 4~6 秒对多行动作结果明显不够。
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ui.notify import read_time, _MAX_MS  # noqa: E402


class TestReadTime(unittest.TestCase):
    def test_short_message_uses_base(self):
        self.assertEqual(read_time("已保存", base=6000), 6000)

    def test_longer_message_gets_more_time(self):
        short = read_time("ok", base=6000)
        long = read_time("很长的结果" * 40, base=6000)
        self.assertGreater(long, short)

    def test_capped(self):
        self.assertEqual(read_time("字" * 5000, base=6000), _MAX_MS)

    def test_empty_uses_base(self):
        self.assertEqual(read_time("", base=7000), 7000)
        self.assertEqual(read_time(None, base=7000), 7000)

    def test_multiline_counts(self):
        body = "\n".join(f"✓  动作{i}  ·  成功" for i in range(10))
        self.assertGreater(read_time(body, base=6000), 6000)


if __name__ == "__main__":
    unittest.main()
