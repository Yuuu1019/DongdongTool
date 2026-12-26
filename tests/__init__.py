# 测试包
#
# ★ 进程级硬隔离标记（2026-11-06 第 60 轮补强）
#
# core/sys_settings.write_blocked_reason() 原本只认 sys.argv / __main__.__file__。
# 但 tests/test_sys_settings.py 里的 _enter_production_like() 会对**全局**
# sys.argv 打补丁伪装成 main.py —— 只要有一个用例没恢复干净，后续所有
# 真实写入闸就全部失效。今天（10:26）全量回归就是这样把开发机分辨率从
# 2560x1440 改成了 2560x1600@240，10 次恢复失败。
#
# 这里在 test 包被 import 时立刻打上环境变量标记。它是进程级的，泄漏的
# argv 补丁绕不过去；确需测「生产形态」的用例必须自己显式摘掉（见
# _enter_production_like），摘不掉就跑不成那个分支，属于预期。
import os

os.environ.setdefault("DONGYU_TEST_MODE", "1")
