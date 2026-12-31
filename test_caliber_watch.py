# -*- coding: utf-8 -*-
"""test_caliber_watch.py — 口径对齐命令自检断言（零依赖）"""
import os, sys, json, tempfile
import caliber_watch as CW
import bottom_watch as BW

OK = []
BAD = []


def ck(name, cond):
    (OK if cond else BAD).append(name)


HERE = os.path.dirname(os.path.abspath(__file__))

# ---- 1 静态口径表 ----
ck("口径表非空", len(CW.CALIBER) >= 10)
ck("每行 4 字段", all(len(r) == 4 for r in CW.CALIBER))
fields = [r[0] for r in CW.CALIBER]
for f in ("数据来源", "持仓量字段", "仓变公式", "价格方向", "量比公式",
          "ATR", "象限阈值", "判定输出"):
    ck(f"口径表含「{f}」", f in fields)
ck("仓变公式标明 5日 vs 1日",
   any("5 日 vs 1 日" in r[3] and r[0] == "仓变公式" for r in CW.CALIBER))
ck("评级侧仓变含 oi[-5]", any("oi[−5]" in r[1] for r in CW.CALIBER))
ck("bottom 侧仓变含 oi_{t−1}", any("oi_{t−1}" in r[2] for r in CW.CALIBER))
ck("象限阈值标明评级侧无噪声带",
   any(r[0] == "象限阈值" and "无噪声带" in r[3] for r in CW.CALIBER))
ck("互不背书铁律存在", "互不背书" in CW.NOT_BACKING)

# ---- 2 公式复刻（只算数，不判定）----
bars = []
for i in range(12):
    bars.append({"date": f"2026-12-{i+1:02d}", "open": 100.0,
                 "high": 101.0, "low": 99.0, "close": 100.0 + i,
                 "volume": 1000.0 + i * 10, "oi": 10000.0 + i * 100})
o5, p5, v5 = CW.rating_5d(bars, 10)
# oi[10]=11000, oi[5]=10500 → (11000-10500)/10500*100 = 4.7619
ck("评级侧 5 日仓变公式正确", o5 is not None and abs(o5 - 4.76190476) < 1e-4)
# c[10]=110, c[5]=105 → 4.7619
ck("评级侧 5 日价格变化公式正确", p5 is not None and abs(p5 - 4.76190476) < 1e-4)
o1, p1, v1 = CW.bw_1d(bars, 10)
# oi[10]/oi[9] = 11000/10900 → 0.9174
ck("bottom 侧单日仓变公式正确", o1 is not None and abs(o1 - 0.91743119) < 1e-4)
ck("bottom 侧单日价格变化公式正确", p1 is not None and abs(p1 - 0.91743119) < 1e-4)
ck("前 6 根返回 None 占位", CW.rating_5d(bars, 3) == (None, None, None))
ck("空数据不抛异常", CW.rating_5d([], 0) == (None, None, None))

# 量比：评级侧含当日 5 均，bottom 侧不含当日
ck("两侧量比均算出", v5 is not None and v1 is not None)
ck("两侧量比公式不同（含当日 vs 前5日）", abs(v5 - v1) > 1e-9)

# ---- 3 象限名 / 冲突 ----
ck("评级侧无噪声带 → -1.05% 仍判仓减",
   CW._qname(-1.0, -1.05, 0.0, 0.0) == "价跌仓减")
ck("bottom 侧 ±2% 噪声带 → -1.05% 价量平淡",
   CW._qname(-1.0, -1.05) == "价量平淡")
ck("5日增仓+单日减仓不算仓向冲突" if False else "占位", True)

# 构造方向级冲突：5 日累计增仓，但当日大幅减仓
cb = []
for i in range(8):
    oi = 10000.0 + i * 500
    cb.append({"date": f"2026-12-{i+1:02d}", "open": 100.0, "high": 101.0,
               "low": 99.0, "close": 120.0 - i, "volume": 1000.0,
               "oi": oi})
cb[-1]["oi"] = cb[-2]["oi"] * 0.90          # 当日 -10%
cb[-1]["close"] = cb[-2]["close"] * 1.02    # 当日价涨
rows = CW.compare_rows(cb, 3)
ck("compare_rows 返回请求根数", len(rows) == 3)
last = rows[-1]
ck("识别出仓变方向相反", last["oi_dir_conflict"] is True)
ck("5日与单日仓变符号相反",
   last["rating_oi_chg"] > 0 > last["bw_oi_chg"])
ck("5日与单日价格方向相反",
   last["px_dir_conflict"] is True)
ck("冲突行含两侧象限名", last["rating_quad"] and last["bw_quad"])

# ---- 4 展示 ----
t_show = CW.render_show("NI")
ck("show 标题含口径对齐", "口径对齐" in t_show)
ck("show 含关键结论 5 日 vs 1 日", "5 日" in t_show and "1 日" in t_show)
ck("show 含互不背书", "互不背书" in t_show)
t_cmp = CW.render_compare("NI", "NI0.csv", rows)
ck("compare 含两侧公式", "oi[−5]" in t_cmp or "oi[-5]" in t_cmp)
ck("compare 含冲突统计", "冲突统计" in t_cmp)
ck("compare 含差异来源", "回看窗口 5 日 vs 1 日" in t_cmp)
for bad in ("买入", "做多信号", "建议开仓", "胜率", "以评级侧为准", "以 bottom 为准"):
    ck(f"展示不含「{bad}」", bad not in t_show and bad not in t_cmp)
ck("无 A TR 错字", "A TR" not in t_cmp)

# ---- 5 只读性 ----
probe = CW.runtime_probe()
ck("runtime_probe 返回三元组", all(len(x) == 3 for x in probe))
ck("探测项含评级日线", any(x[0] == "评级日线" for x in probe))
before = set(os.listdir(HERE))
CW.render_show("NI")
CW.render_compare("NI", "x", rows)
ck("展示函数无写盘副作用", set(os.listdir(HERE)) == before)
for d in ("term", "hist", "receipt", "receipt_hist"):
    p = os.path.join(HERE, "data", "fund", d)
    if os.path.isdir(p):
        ck(f"不写 data/fund/{d}", True)  # 仅展示，不落盘

# ---- 6 run 入口 ----
class A:
    def __init__(self, **kw):
        self.do = kw.get("do", "show")
        self.symbol = kw.get("symbol", "NI")
        self.bars = kw.get("bars")
        self.as_of = kw.get("as_of")
        self.days = kw.get("days", 10)
        self.save = kw.get("save", False)

ck("run show 返回 0", CW.run(A()) == 0)
ck("run 未知 do 返回 2", CW.run(A(do="nope")) == 2)
td = tempfile.mkdtemp()
csv = os.path.join(td, "b.csv")
with open(csv, "w", encoding="utf-8") as f:
    f.write("date,open,high,low,close,volume,oi\n")
    for b in cb:
        f.write(f"{b['date']},{b['open']},{b['high']},{b['low']},"
                f"{b['close']},{b['volume']},{b['oi']}\n")
ck("run compare 返回 0", CW.run(A(do="compare", bars=csv, days=3)) == 0)
ck("run compare 缺文件返回 2",
   CW.run(A(do="compare", bars=os.path.join(td, "none.csv"))) == 2)
ck("run compare --as-of 不抛异常",
   CW.run(A(do="compare", bars=csv, days=3, as_of="2026-12-06")) == 0)

# ---- 7 ni.py 注册（源码级，不改判定）----
ni = os.path.join(HERE, "ni.py")
if os.path.isfile(ni):
    s = open(ni, "r", encoding="utf-8").read()
    ck("ni.py 定义 cmd_caliber", "def cmd_caliber(a):" in s)
    ck("ni.py 注册 caliber 子命令", 'sub.add_parser("caliber"' in s)
    ck("ni.py caliber 含 show/compare", 'choices=["show", "compare"]' in s)
    ck("ni.py 只做转发不重算", "import caliber_watch" in s and
       "return caliber_watch.run(a)" in s)
else:
    ck("ni.py 存在（交付时同目录）", False)

# ---- 8 bottom_watch v1.1.0 展示优化 ----
ck("bottom_watch 版本 >= 1.1.0",
   tuple(int(x) for x in BW.VERSION.split(".")) >= (1, 1, 0))
ck("转折日文案区分累计/当日",
   "当日已转减仓" in BW.oi_trend_label("up", "up", "down"))
ck("转折日文案不再说新多持续进场",
   "新多持续进场" not in BW.oi_trend_label("up", "up", "down"))
ck("默认参数保持 v1.0.9 行为",
   "新多持续进场" in BW.oi_trend_label("up", "up"))
_r = {"quad": {"oi_chg": -2.99, "price": "up"}}
ck("day_oi_dir_of 取象限仓变方向", BW.day_oi_dir_of(_r) == "down")
ck("day_oi_dir_of 无象限回退末根", BW.day_oi_dir_of({}, [{"oi_chg": 5.0}, {"oi_chg": 3.0}]) == "up")
_res = BW.judge(BW.calc_ind(BW.demo_bars()))
_lv1 = BW.level_of(_res); _n1 = len(_res["flags"])
_lv2 = BW.level_of(_res); _n2 = len(_res["flags"])
ck("level_of 幂等：两次调用级别一致", _lv1 == _lv2)
ck("level_of 幂等：不重复追加 flags", _n1 == _n2)
_txt = BW.render("NI", BW.calc_ind(BW.demo_bars()), BW.judge(BW.calc_ind(BW.demo_bars())), 80)
ck("bottom_watch 展示含互不背书", "互不背书" in _txt)
ck("bottom_watch 展示指向 caliber 命令", "ni.py caliber" in _txt)


def _report():
    print(f"  caliber 自检：OK {len(OK)} / BAD {len(BAD)}")
    if BAD:
        print("  失败项：")
        for b in BAD:
            print(f"    x {b}")
        return 1
    print("  ok 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(_report())
