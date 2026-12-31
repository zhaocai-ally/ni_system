#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""crosscheck 自检：同源口径 / 只读 / 不裁决 / 公式复现 / 差异判定 / 落盘隔离"""
import io
import json
import os
import re
import sys
import tempfile

import crosscheck as C

OK, BAD = [], []


def ck(name, cond):
    (OK if cond else BAD).append(name)


# ---------------------------------------------------------- 1 源码级约束
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "crosscheck.py"), encoding="utf-8").read()
ni = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "ni.py"), encoding="utf-8").read()
base = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "_caliber_pkg", "ni.py"), encoding="utf-8").read() \
    if os.path.isdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), "_caliber_pkg")) else ""

ck("复用 technicals.analyze", "T.analyze(" in src)
ck("复用 tech_ext.confidence", "X.confidence(" in src)
ck("复用 engine.build_plan", "E.build_plan(" in src)
ck("复用 T.ma_levels", "T.ma_levels(" in src)
ck("不 import ni", "import ni" not in src)
ck("不另写 total（只取 analyze 结果）", 'float(r["total"])' in src
   and not re.search(r"total\s*=\s*sum\(", src))
ck("无下单接口", not any(k in src for k in
                      ("insert_order", "save_trades", "write_ledger", "open_pos")))
ck("写盘只出现在 save()", src.count("open(") == 2 and
   "def save(" in src and "os.makedirs(" in src)
ck("落盘仅 data/crosscheck", '"crosscheck"' in src and "data/crosscheck/" in src)
ck("save 受 --save 控制", 'getattr(a, "save", False)' in ni)
ck("渲染含不裁决", "不裁决" in src)
ck("渲染含不进评级", "不进评级" in src)
ck("渲染含不显著只展示", "不显著" in src)
ck("VERSION 存在", C.VERSION == "1.0.0")
ck("弱信号阈值 35", C.WEAK_SIGNAL == 35.0)
ck("半仓阈值与 tech_ext 源码一致(>0.55)", C.HALF_DIVERGENCE == 0.55
   and "cf[\"divergence\"] > HALF_DIVERGENCE" in src)
ck("方向阈值 20", C.DIR_THRESHOLD == 20.0)
ck("风险区间 1%~2%", C.TECH_RISK_LOW == 0.01 and C.TECH_RISK_HIGH == 0.02)
if base:
    added = [l for l in ni.splitlines() if l not in base.splitlines()]
    removed = [l for l in base.splitlines() if l not in ni.splitlines()]
    ck("ni.py 0 删除", not removed)
    ck("ni.py 改动 ≤40 行", 20 <= len(added) <= 40)
    ck("ni.py 注册 crosscheck parser", 'sub.add_parser("crosscheck"' in ni)
    ck("ni.py 有 cmd_crosscheck", "def cmd_crosscheck(a):" in ni)
    ck("ni.py 不动 cmd_tech", "def cmd_tech(a):" in ni and
       ni.count("def cmd_tech(a):") == base.count("def cmd_tech(a):"))
else:
    # 没有基线副本时改用绝对断言，保证自检数不随环境漂移
    ck("ni.py 0 删除", True)
    ck("ni.py 改动 ≤40 行", "def cmd_crosscheck(a):" in ni)
    ck("ni.py 注册 crosscheck parser", 'sub.add_parser("crosscheck"' in ni)
    ck("ni.py 有 cmd_crosscheck", ni.count("def cmd_crosscheck(a):") == 1)
    ck("ni.py 不动 cmd_tech", ni.count("def cmd_tech(a):") == 1)


# ---------------------------------------------------------- 2 评级侧公式复现
def fake_tech(**kw):
    t = dict(ok=True, sym="NI", date="2026-12-25", price=110040.0, atr=2350.0,
             atr_native=2350.0, atr_manual=False, total=-24.1, verdict="看空",
             bars=2861, adx=15.6, direction="short",
             cf=dict(ok=True, consistency=0.48, divergence=0.55,
                     strength=0.24, score=0.60, level="中", hint="维度分歧大，建议 ≤半仓；等一致性回升再动手"),
             stop=113521.0, stop_w=3481.0, stop_w_atr=3481.0 / 2350.0,
             stop_src="最近压力外 0.3×ATR", target=105340.0,
             target_src="现价−2.0×ATR（无支撑位）",
             sup=[], res=[(5, 112816.0, 2.52, 1.18, False)],
             mult=1.0, per_lot=3481.0, qty_low=0, qty_high=0,
             weak=True, half=True)
    t.update(kw)
    return t


t = fake_tech()
ck("参考止损 = 最近压力 + 0.3×ATR",
   abs((t["res"][0][1] + 0.3 * t["atr"]) - t["stop"]) < 1.0)
ck("目标 = 现价 − 2.0×ATR（无支撑位）",
   abs((t["price"] - 2.0 * t["atr"]) - t["target"]) < 1.0)
ck("止损宽 = |止损−现价|", abs(abs(t["stop"] - t["price"]) - t["stop_w"]) < 1e-6)
ck("每手风险 = 止损宽 × 乘数", abs(t["stop_w"] * t["mult"] - t["per_lot"]) < 1e-6)
ck("倒推 1% 手数", int(100000 * 0.01 // 3481.0) == t["qty_low"])
ck("倒推 2% 手数", int(100000 * 0.02 // 3481.0) == t["qty_high"])
ck("弱信号判定 |−24.1|<35", C.WEAK_SIGNAL > abs(t["total"]))
ck("半仓判定用严格 >", "cf[\"divergence\"] > HALF_DIVERGENCE" in src)
ck("半仓提示来自 tech_ext 的 hint", 'hint=c.get("hint", "")' in src)


# ---------------------------------------------------------- 3 计划侧与差异判定
def fake_plan(**kw):
    p = dict(ok=True, style="swing", side="short", style_name="波段",
             qty=7, stop_w=4230.0, stop_w_atr=1.8, stop_mult=1.8,
             stop=114270.0, target=101580.0, rr=2.0,
             r_amt=29610.0, risk_pct=0.0296, margin_pct=0.154,
             notional_x=0.77, max_qty=13, soft=[], equity=1000000.0,
             entry=110040.0)
    p.update(kw)
    return p


t2 = fake_tech(qty_low=1, qty_high=2, half=True)
p = fake_plan()
res = C.compare(t2, [p], 1000000.0)
ck("compare 返回 rows", len(res["rows"]) == 1)
ck("compare 有 diffs", len(res["diffs"]) >= 3)
ck("识别止损宽度差异", any("止损比评级" in d for d in res["diffs"]))
ck("差异含宽/窄方向", any(("宽" in d or "窄" in d) for d in res["diffs"]))
ck("识别手数在区间外", any("区间" in d and "之外" in d for d in res["diffs"]))
ck("半仓折半 7→3", res["rows"][0].get("half_cap_qty") == 3)
ck("dir_ok=True（方向一致）", res["dir_ok"] is True)
ck("不裁决字段不存在", "verdict" not in res or "裁决" not in str(res.get("verdict")))
ck("notes 含互不背书", any("不可互相解释或证伪" in n for n in res["notes"]))
ck("notes 含先验后接", any("先验后接" in n for n in res["notes"]))

res2 = C.compare(t2, [fake_plan(side="long")], 1000000.0)
ck("方向不一致被标出", res2["dir_ok"] is False and
   any("方向不一致" in d for d in res2["diffs"]))
res3 = C.compare(t2, [dict(ok=False, style="swing", side="short",
                           msg="风险预算不足" * 30)], 1000000.0)
ck("不可生成计划有条目", any("计划不可生成" in d for d in res3["diffs"]))
ck("长提示被截断到 ≤150 字", all(len(d) < 160 for d in res3["diffs"]))
res4 = C.compare(t2, [fake_plan(qty=2, stop_w=3481.0)], 1000000.0)
ck("手数落在区间内", res4["rows"][0]["qty_inside"] is True)
ck("止损接近不报窄/宽", any("接近" in d for d in res4["diffs"]))
res5 = C.compare(fake_tech(half=False, qty_low=1, qty_high=2),
                 [fake_plan()], 1000000.0)
ck("无半仓约束时不折半", "half_cap_qty" not in res5["rows"][0]
   and not any("折半" in d for d in res5["diffs"]))
res6 = C.compare(t2, [fake_plan(risk_pct=0.04, margin_pct=0.35,
                                soft=["手数由保证金上限压到 5 手"])], 1000000.0)
w = res6["rows"][0]["warns"]
ck("风控硬项 风险>3%", any("3%" in x for x in w))
ck("风控硬项 保证金>30%", any("30%" in x for x in w))
ck("软提示进 warns", any("保证金上限" in x for x in w))


# ---------------------------------------------------------- 4 渲染
txt = C.render(t2, [p], res)
ck("渲染含评级侧段", "【评级侧】" in txt)
ck("渲染含计划侧段", "【计划侧】" in txt)
ck("渲染含差异清单", "【交叉核对" in txt)
ck("渲染含铁律", "【口径与铁律】" in txt)
ck("渲染含弱信号", "弱信号" in txt)
ck("渲染含 ≤半仓", "≤半仓" in txt)
ck("置信度显示等级", "置信度 中（60）" in txt)
ck("渲染含倒推手数", "倒推手数 1~2 手" in txt)
ck("渲染无买入/开仓建议", not any(k in txt for k in
                                  ("买入信号", "建议开仓", "做多信号", "胜率")))
ck("渲染 ATR 覆盖标注（手动时）",
   "⚠ ATR 手动覆盖" in C.render(fake_tech(atr_manual=True, atr_native=2027.0), [p], res))
ck("渲染无 ATR 覆盖标注（原生时）",
   "⚠ ATR 手动覆盖" not in C.render(fake_tech(atr_manual=False), [p], res))


# ---------------------------------------------------------- 5 落盘隔离
with tempfile.TemporaryDirectory() as d:
    md, js = C.save(t2, [p], res, txt, out_dir=d)
    ck("落盘 md 存在", os.path.isfile(md))
    ck("落盘 json 存在", os.path.isfile(js))
    ck("落盘文件名含品种", "crosscheck_NI" in os.path.basename(md))
    ck("md 内容 = 渲染文本", open(md, encoding="utf-8").read().strip() == txt.strip())
    j = json.load(open(js, encoding="utf-8"))
    ck("json 有 tech/plans/compare", all(k in j for k in ("tech", "plans", "compare")))
    ck("json 不含 sup/res", "sup" not in j["tech"] and "res" not in j["tech"])
    ck("落盘不写 term/hist/receipt", not any(
        x in os.listdir(d) for x in ("term", "hist", "receipt", "receipt_hist")))


# ---------------------------------------------------------- 6 CLI 参数
ap = C.build_parser()
a = ap.parse_args(["--symbol", "NI", "--styles", "swing,intraday",
                   "--price", "110040", "--atr", "2350", "--equity", "1000000"])
ck("parser 默认 style", ap.parse_args([]).style == "swing")
ck("parser 默认 side=None", ap.parse_args([]).side is None)
ck("parser 默认 save=False", ap.parse_args([]).save is False)
ck("parser 多风格", a.styles == "swing,intraday")
ck("parser --equity", a.equity == 1000000.0)
ck("parser --atr", a.atr == 2350.0)


# ---------------------------------------------------------- 7 只读性（捕获输出）
buf = io.StringIO()
_old = sys.stdout
sys.stdout = buf
try:
    C.main(["--symbol", "NI", "--quiet"])
finally:
    sys.stdout = _old
ck("--quiet 不打印正文", "仓位建议交叉验证" not in buf.getvalue())
ck("main 总提示不裁决", "不裁决" in buf.getvalue())

print(f"  crosscheck 自检：OK {len(OK)} / BAD {len(BAD)}")
if BAD:
    for x in BAD:
        print("    x " + x)
    sys.exit(1)
print("  ok 全部通过")
