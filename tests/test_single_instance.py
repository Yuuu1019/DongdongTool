"""跨进程单实例锁测试（命名互斥体）。

用子进程持有互斥体，父进程再尝试获取，验证「第二个实例拿不到锁」。
"""

import subprocess
import sys
import textwrap
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import single_instance as si     # noqa: E402

CHILD = textwrap.dedent("""
    import sys, time
    sys.path.insert(0, r"{root}")
    from core import single_instance as si
    ok = si.acquire()
    print("CHILD_ACQUIRED" if ok else "CHILD_BLOCKED", flush=True)
    time.sleep(3.0)
""")


class TestSingleInstance(unittest.TestCase):
    def setUp(self):
        si.release()
        self.addCleanup(si.release)

    def test_second_process_cannot_acquire(self):
        root = str(Path(__file__).resolve().parent.parent)
        proc = subprocess.Popen([sys.executable, "-c", CHILD.format(root=root)],
                                stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.kill)
        line = proc.stdout.readline().strip()
        self.assertEqual(line, "CHILD_ACQUIRED", "子进程应拿到锁")

        self.assertFalse(si.acquire(), "子进程持锁时，父进程必须拿不到")

        proc.kill()
        proc.wait(timeout=5)
        deadline = time.time() + 3
        got = False
        while time.time() < deadline:
            if si.acquire():
                got = True
                break
            time.sleep(0.1)
        self.assertTrue(got, "持锁进程退出后，新实例应能拿到锁")

    def test_release_allows_reacquire(self):
        self.assertTrue(si.acquire())
        self.assertTrue(si.is_held())
        si.release()
        self.assertFalse(si.is_held())
        self.assertTrue(si.acquire())


if __name__ == "__main__":
    unittest.main()
