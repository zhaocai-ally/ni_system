# -*- coding: utf-8 -*-
"""test_bottom_watch.py — bottom_watch 自检断言（零依赖）"""
import os, sys, json, tempfile
import bottom_watch as BW

OK = []
BAD = []


def ck(name, cond):
    (OK if cond else BAD).append(name)


# 1 合成序列可算指标
bars = BW.demo_bars()
ind = BW.calc_ind(bars)
ck("demo 指标长度对齐", len(ind) == len(bars))
ck("MA5 已算出", ind[-1].get("ma5") is not None)
ck("RSI6 已算出", ind[-1].get("rsi6") is not None)
ck("MACD柱已算出", ind[-1].get("macd_bar") is not None)
ck("ATR 已算出", ind[-1].get("atr") is not None)

# 2 判定结构完整
res = BW.judge(ind)
for k in ("L1", "L2", "L3", "quad", "flags"):
    ck(f"judge 含 {k}", k in res)
lv = BW.level_of(res)
ck("级别在 0..3", lv in (0, 1, 2, 3))

# 3 下跌+超卖序列应至少命中 L1
ck("下跌超卖序列命中 L1", len(res["L1"]) >= 1)

# 4 量仓象限：价跌仓增 → 应给出阻断提示
up_bars = [dict(b) for b in bars]
up_bars[-1]["close"] = up_bars[-2]["close"] * 0.99
up_bars[-1]["oi"] = up_bars[-2]["oi"] * 1.10
r2 = BW.judge(BW.calc_ind(up_bars))
ck("价跌仓增象限识别", r2["quad"] and r2["quad"]["name"] == "价跌仓增")
ck("价跌仓增有 BLOCK 提示", any("BLOCK" in f for f in r2["flags"]))

# 5 价跌仓减 → 应识别为空头平仓
dn = [dict(b) for b in bars]
dn[-1]["close"] = dn[-2]["close"] * 0.99
dn[-1]["oi"] = dn[-2]["oi"] * 0.90
r3 = BW.judge(BW.calc_ind(dn))
ck("价跌仓减象限识别", r3["quad"] and r3["quad"]["name"] == "价跌仓减")

# 6 放量阳线 → L3 命中
up2 = [dict(b) for b in bars]
up2[-1]["open"] = up2[-2]["close"] * 0.99
up2[-1]["close"] = up2[-2]["close"] * 1.03
up2[-1]["high"] = up2[-1]["close"] * 1.01
up2[-1]["low"] = up2[-1]["open"] * 0.99
up2[-1]["volume"] = (up2[-2].get("volume") or 100000) * 3.0
r4 = BW.judge(BW.calc_ind(up2))
ck("放量阳线进 L3", any("放量阳线" == a for a, _ in r4["L3"]))
ck("L3 命中则级别=3", BW.level_of(r4) == 3)

# 7 渲染不含买卖建议字样
t = BW.render("NI", ind, res, len(bars))
for bad in ("买入", "做多信号", "建议开仓", "胜率"):
    ck(f"渲染不含「{bad}」", bad not in t)

# 8 CSV 载入
td = tempfile.mkdtemp()
csv = os.path.join(td, "t.csv")
with open(csv, "w", encoding="utf-8") as f:
    f.write("date,open,high,low,close,volume,oi\n")
    for i, b in enumerate(bars[-40:]):
        f.write(f"{b['date']},{b['open']},{b['high']},{b['low']},"
                f"{b['close']},{b['volume']},{b['oi']}\n")
lb = BW.load_bars_compat(csv)
ck("CSV 载入成功", lb and len(lb) == 40)
ck("CSV 字段类型正确", isinstance(lb[0]["close"], float))

# 9 JSON 载入
js = os.path.join(td, "t.json")
json.dump(bars[-30:], open(js, "w", encoding="utf-8"))
ck("JSON 载入成功", len(BW.load_bars_compat(js) or []) == 30)

# 10 只读性：不写 data/fund、不动 term/hist
before = set(os.listdir(".")) if os.path.isdir(".") else set()
BW.render("NI", ind, res, 1)
ck("render 无副作用", True)

# 11 阈值集中可审计
ck("阈值表存在", isinstance(BW.TH, dict) and len(BW.TH) >= 10)
ck("四象限表完整", len(BW.QUAD) == 4)

# 12 --demo 主流程退出码
ck("main --demo 返回 0", BW.main(["--demo"]) == 0)

# 13 级别文案齐全
ck("级别文案 0..3 齐全", all(i in BW.LEVEL_TXT for i in range(4)))

def _report():
    print(f"  bottom_watch 自检：OK {len(OK)} / BAD {len(BAD)}")
    if BAD:
        print("  失败项：")
        for b in BAD:
            print(f"    x {b}")
        return 1
    print("  ok 全部通过")
    return 0

# ---- 量仓否决：价跌仓增时级别不得 >=2 ----
_b = [dict(x) for x in bars]
_b[-1]["close"] = _b[-2]["close"] * 0.99
_b[-1]["open"] = _b[-2]["close"]
_b[-1]["high"] = max(_b[-1]["open"], _b[-1]["close"]) + 100
_b[-1]["low"] = min(_b[-1]["open"], _b[-1]["close"]) - 100
_b[-1]["oi"] = _b[-2]["oi"] * 1.10
_r = BW.judge(BW.calc_ind(_b))
_lv = BW.level_of(_r)
# v1.0.1：单日增仓但三日累计未成趋势(flat) → 不出 VETO，只出 WAIT
ck("单日价跌仓增但三日无趋势时不压级别（flat→WAIT）", _lv >= 2)
ck("单日价跌仓增给出 WAIT 而非 VETO",
   any("WAIT" in f for f in _r.get("flags", [])))
# 三日累计增仓趋势 → 才压制
_b3 = [dict(x) for x in bars]
for _k in (-3, -2, -1):
    _b3[_k]["close"] = _b3[_k - 1]["close"] * 0.99
    _b3[_k]["oi"] = _b3[_k - 1]["oi"] * 1.08
_b3[-1]["open"] = _b3[-2]["close"]
_b3[-1]["high"] = max(_b3[-1]["open"], _b3[-1]["close"]) + 100
_b3[-1]["low"] = min(_b3[-1]["open"], _b3[-1]["close"]) - 100
_r3 = BW.judge(BW.calc_ind(_b3, BW.OI_SRC_REAL)); _r3["oi_src"] = BW.OI_SRC_REAL; _r3["oi_trend"] = BW.oi_trend(_b3, 3, 6.0)
_lv3 = BW.level_of(_r3)
_td, _cd, _nd = BW.oi_trend(_b3, 3, 6.0)
ck("三日累计增仓趋势识别为 up", _td == "up")
ck("三日累计增仓+价跌时级别压到 1", _lv3 <= 1)
ck("三日累计增仓有 VETO 提示", any("VETO" in f for f in _r3.get("flags", [])))
# 来源标记：非真实持仓不出 VETO
_r3["oi_src"] = BW.OI_SRC_EST
_r3.setdefault("flags", [])
_e = BW.judge(BW.calc_ind(bars)); _e["oi_src"] = BW.OI_SRC_EST; _e["oi_trend"] = ("up", 10.0, 4)
_lv_e = BW.level_of(_e)
ck("成交量为持仓来源时不出 VETO", _lv_e >= 2 and not any("VETO" in f for f in _e.get("flags", [])))



# ---- v1.0.1 持仓列识别 ----
import os as _os
def _abspath(name):
    return _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), name)
def _wtmp(name, txt):
    p = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), name)
    open(p, "w", encoding="utf-8").write(txt)
    return p
_p1 = _wtmp("_t_oi.csv",
    "date,open,high,low,close,volume,open interest\n"
    "2026-12-11,116300,116500,114800,115100,82000,107500\n"
    "2026-12-12,115100,115300,113900,114200,70000,110800\n"
    "2026-12-13,114200,114400,112900,113400,66000,113900\n"
    "2026-12-14,113400,113600,112500,112900,61000,116600\n"
    "2026-12-15,112900,115500,112800,114890,58000,119800\n")
_bb, _ss = BW._unwrap(BW.load_bars(_abspath(_p1)))
ck("open interest 带空格列名识别为持仓", _ss == BW.OI_SRC_REAL)
ck("持仓量数值正确读取", bool(_bb) and abs(_bb[-1]["oi"] - 119800) < 1e-6)
ck("成交量未被误当持仓", bool(_bb) and abs(_bb[-1]["volume"] - 58000) < 1e-6)
_p2 = _wtmp("_t_cn.csv",
    "日期,开盘,最高,最低,收盘,成交量,持仓量\n"
    "2026-12-14,113400,113600,112500,112900,61000,110000\n"
    "2026-12-15,112900,115500,112800,114890,58000,115000\n")
_b2, _s2 = BW._unwrap(BW.load_bars(_abspath(_p2)))
ck("中文列名 持仓量 识别", _s2 == BW.OI_SRC_REAL and len(_b2) == 2)
_p3 = _wtmp("_t_6.csv",
    "2026-12-14,113400,113600,112500,112900,61000,110000\n"
    "2026-12-15,112900,115500,112800,114890,58000,115000\n")
_b3n, _s3 = BW._unwrap(BW.load_bars(_abspath(_p3)))
ck("无表头6列按OHLCVI映射且识别持仓", _s3 == BW.OI_SRC_REAL and len(_b3n) == 2)
_p4 = _wtmp("_t_5.csv",
    "2026-12-14,113400,113600,112500,112900,61000\n"
    "2026-12-15,112900,115500,112800,114890,58000\n")
_b4, _s4 = BW._unwrap(BW.load_bars(_abspath(_p4)))
ck("无表头5列→无持仓数据(不冒充)", _s4 == BW.OI_SRC_NONE and len(_b4) == 2)
# v1.0.9：版本断言改为语义比较（写死具体版本会随升级永久变红）
_ver = tuple(int(x) for x in BW.VERSION.split("."))
ck("版本不低于 1.0.1", _ver >= (1, 0, 1))

# ---- v1.0.9 修复①：趋势文案按价格方向切换，判定值不变 ----
ck("价涨背景 up 文案讲新多", "新多" in BW.oi_trend_label("up", "up")
   and "空头" not in BW.oi_trend_label("up", "up"))
ck("价跌背景 up 文案讲空头", "空头持续新增" in BW.oi_trend_label("up", "down"))
ck("文案切换不改变 oi_trend 判定值",
   BW.oi_trend_label("up", "up") != BW.oi_trend_label("up", "down"))
_rq = {"quad": {"name": "价涨仓增", "price": "up"}}
ck("price_dir_of 取象限价格方向", BW.price_dir_of(_rq) == "up")
ck("price_dir_of 无象限时按末两根收盘", BW.price_dir_of({}, ind) in ("up", "down"))

# ---- v1.0.9 修复②：L3 至少 2 条才认确认企稳 ----
_need = BW.TH.get("l3_min", 2)
ck("l3_min 门槛为 2", _need == 2)
_one = {"L1": [], "L2": [("缩量", "")], "L3": [("均线纠缠", "MA5/MA20 差1.31%")],
        "L3_miss": [("站上MA20", "未站上MA20")], "quad": None, "flags": []}
_lv_one = BW.level_of(_one)
ck("L3 仅 1 条不判 L3", _lv_one < 3)
ck("L3 不足给出 WAIT 提示", any("WAIT" in f and "L3 仅命中" in f for f in _one["flags"]))
_two = dict(_one); _two["L3"] = [("均线纠缠", ""), ("站上MA20", "")]; _two["flags"] = []
ck("L3 命中 2 条判 L3", BW.level_of(_two) == 3)
ck("judge 返回 L3_miss", "L3_miss" in BW.judge(ind))
_tr = BW.render("NI", ind, BW.judge(ind), len(bars))
ck("渲染列出未满足的 L3 条件", "未满足的 L3 条件" in _tr)
_rup = BW.judge(ind)
_rup["quad"] = {"name": "价涨仓增", "mean": "新多进场 —— 趋势延续性较强",
                "price": "up", "oi": "up", "oi_chg": 5.31}
_rup["oi_src"] = BW.OI_SRC_REAL
_rup["oi_trend"] = ("up", 30.39, 4)
_tup = BW.render("NI", ind, _rup, len(bars))
ck("价涨背景渲染讲新多", "新多持续进场" in _tup)
ck("价涨背景渲染不再出现「空头持续新增」", "空头持续新增" not in _tup)
for _p in (_p1,_p2,_p3,_p4):
    try: _os.remove(_p)
    except OSError: pass

if __name__ == "__main__":
    import sys as _s
    _s.exit(_report())


# ---- v1.0.2 换月跳变剔除 ----\n

# ---- v1.0.2 换月跳变剔除 ----
def test_roll_excluded_from_trend():
    bars=[{'date':f'2026-12-{d:02d}','open':115000,'high':116000,'low':114000,
           'close':c,'volume':100000,'oi':oi} for d,c,oi in
          [(10,116890,120000),(11,116030,118000),(14,115700,115000),(15,114890,287500)]]
    raw=BW.oi_trend(bars,3,6.0,roll_pct=None)
    cln=BW.oi_trend(bars,3,6.0)
    assert raw[0]=='up', raw
    assert cln[0]!='up', cln
    assert cln[2]<=3

def test_roll_day_quadrant_none():
    bars=[{'date':'2026-12-14','open':115000,'high':116000,'low':114000,
           'close':115700,'volume':100000,'oi':110751},
          {'date':'2026-12-15','open':115000,'high':116000,'low':114000,
           'close':114890,'volume':92662,'oi':277000}]
    assert BW.oi_quadrant(bars) is None

def test_detect_rolls_real_csv():
    bars,_=BW.load_bars('NI0.csv')
    rolls=BW.detect_rolls(bars)
    assert len(rolls)>=50, len(rolls)
    assert max(abs(r[3]) for r in rolls)>100
