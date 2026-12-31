# -*- coding: utf-8 -*-
"""郑商所品种代码大小写 + 备用写法自动重试（防退化）"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tq_bridge as B
import tq as T

fails = []
def ck(cond, name):
    print(("  \u2713 " if cond else "  \u2715 ") + name)
    if not cond:
        fails.append(name)

print("郑商所品种代码大小写")
# 快期对郑商所要求大写品种代码，其余交易所小写
ck(B.symbol_to_tq("AP0", main=True) == "KQ.m@CZCE.AP", "AP0 主连为大写 KQ.m@CZCE.AP")
ck(B.symbol_to_tq("SR0", main=True) == "KQ.m@CZCE.SR", "SR0 主连为大写")
ck(B.symbol_to_tq("MA0", main=True) == "KQ.m@CZCE.MA", "MA0 主连为大写")
ck(B.symbol_to_tq("AP610", main=False) == "CZCE.AP610", "AP610 具体合约为大写")
# 上期所/大商所/能源中心保持小写，未被改动破坏
ck(B.symbol_to_tq("NI0", main=True) == "KQ.m@SHFE.ni", "NI0 主连仍小写")
ck(B.symbol_to_tq("M0", main=True) == "KQ.m@DCE.m", "M0 主连仍小写")
ck(B.symbol_to_tq("SC0", main=True) == "KQ.m@INE.sc", "SC0 主连仍小写")
ck(B.symbol_to_tq("NI2612") == "SHFE.ni2612", "NI2612 具体合约不变")

print("\n备用写法（与主写法相反）")
ck(B.symbol_to_tq_alt("AP0", main=True) == "KQ.m@CZCE.ap", "AP0 备用为小写")
ck(B.symbol_to_tq_alt("NI0", main=True) == "KQ.m@SHFE.NI", "NI0 备用为大写")
ck(B.symbol_to_tq_alt("NI2612") != B.symbol_to_tq("NI2612"), "备用与主写法不同")

print("\n备用代码自动重试")
class FakeSess(object):
    def __init__(self):
        self.calls = []
    def placeholder(self):
        pass
sess = FakeSess()
calls = []
def fake_update(sess, sym, periods=None, maxlen=8000, main=False,
                verbose=True, tq_override=None):
    calls.append(tq_override)
    ok = (tq_override == "KQ.m@CZCE.ap")
    return [{"period": "daily", "ok": ok, "before": 0, "after": 1 if ok else 0,
             "added": 1 if ok else 0, "changed": 0, "mode": "失败" if not ok else "建库"}]
orig = B.update_symbol
B.update_symbol = fake_update
try:
    res = T._update_with_fallback(sess, "AP0", ["daily"], 8000, True, verbose=False)
finally:
    B.update_symbol = orig
ck(len(calls) == 2, "失败后确实重试了一次（调用 %d 次）" % len(calls))
ck(calls[0] is None, "首次用默认代码")
ck(calls[1] == "KQ.m@CZCE.ap", "重试用备用代码（小写）")
ck(res[0]["ok"] and "备用代码" in (res[0].get("mode") or ""), "重试结果被采用并标注")

# 首次就成功 -> 不应重试
calls[:] = []
def fake_ok(sess, sym, periods=None, maxlen=8000, main=False,
            verbose=True, tq_override=None):
    calls.append(tq_override)
    return [{"period": "daily", "ok": True, "before": 0, "after": 1,
             "added": 1, "changed": 0, "mode": "建库"}]
B.update_symbol = fake_ok
try:
    T._update_with_fallback(sess, "AP0", ["daily"], 8000, True, verbose=False)
finally:
    B.update_symbol = orig
ck(len(calls) == 1, "首次成功则不重试（调用 %d 次）" % len(calls))

print("\n通过 %d / %d" % (14 - len(fails), 14))
sys.exit(1 if fails else 0)
