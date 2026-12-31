#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2.24.0 专项断言：技术评级均线趋势 90/120/180 日。

用法：python3 test_ma_periods.py
纯本地、不联网、不写用户数据；合成序列 + 真实 NI0 日线端到端。
"""
import hashlib
import importlib.util
import io
import os
import sys
import re

HERE = os.path.dirname(os.path.abspath(__file__))
OLD = os.path.join(HERE, "technicals.prev.py")  # 可选：放一份改前文件即自动对比
PASS = [0]
FAIL = []


def ck(cond, msg, extra=""):
    if cond:
        PASS[0] += 1
    else:
        FAIL.append(msg)
        print("  FAIL: %s %s" % (msg, extra))


def sha_tree(root):
    out = {}
    for dp, _, fs in os.walk(root):
        for f in sorted(fs):
            if f.endswith((".pyc", ".tmp")):
                continue
            p = os.path.join(dp, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def rows(n, mode="up"):
    """合成日线：字段与 history.load 一致。"""
    out = []
    for i in range(n):
        if mode == "up":
            c = 100000.0 + i * 60 + (i % 5) * 8
        elif mode == "step":
            # 前段高位横盘 → 后段低位横盘：短均线粘合、长均线分散
            c = 200000.0 if i < n - 90 else 100000.0
        else:
            c = 100000.0
        out.append({"date": "2026-%02d-%02d" % (1 + i // 28, 1 + i % 28),
                    "open": c - 30, "high": c + 40, "low": c - 40,
                    "close": c, "settle": c, "volume": 1000 + i % 50,
                    "oi": 500 + i})
    return out


def main():
    sys.path.insert(0, HERE)
    import technicals as T

    src = io.open(os.path.join(HERE, "technicals.py"),
                  encoding="utf-8").read()
    nisrc = io.open(os.path.join(HERE, "ni.py"),
                    encoding="utf-8").read()

    # ---- ① 单一口径：常量与源码
    ck(T.MA_PERIODS_DAILY == (5, 10, 20, 40, 60, 90, 120, 180),
       "日线周期含 90/120/180", T.MA_PERIODS_DAILY)
    ck(T.MA_LONG == (90, 120, 180), "长周期常量")
    ck(T.MA_SHORT == (5, 10, 20, 40, 60), "粘合衰减沿用原 5 条")
    ck(T.ma_periods() == T.MA_PERIODS_DAILY, "默认日线")
    ck(T.ma_periods("daily") == T.MA_PERIODS_DAILY, "显式日线")
    ck(T.ma_periods("weekly") == (5, 10, 20, 40, 60),
       "周线保持原 5 条周均线（交易日语义不折算）")
    ck(T.ma_periods("unknown") == T.MA_PERIODS_DAILY, "未知周期回退日线")
    ck(src.count("for n in ma_periods(tf)") >= 2,
       "趋势 / 支撑压力 / 关键位共用 ma_periods")
    ck('"trend": score_trend(d, px, tf)' in src
       and '"sr":    score_sr(d, px, atrv, tf)' in src,
       "analyze 把 tf 传给两个均线维度")
    ck("MA_PERIODS_WEEKLY if tf" in src, "周线分支存在")
    ck("(5, 10, 20, 40, 60)" in src and "MA_SHORT" in src,
       "短组常量保留（粘合衰减口径）")
    ck("periods = (5, 10, 20, 40, 60)" not in src,
       "旧版硬编码 periods 已移除")
    # ni.py 显示层
    ck("长周期均线（90 / 120 / 180 日）" in nisrc, "关键位单列长周期")
    ck("LONG_SET = set(getattr(T, \"MA_LONG\", ()))" in nisrc,
       "长周期从 technicals 常量取，不另写一份")
    ck("short_sup = [x for x in sup" in nisrc
       and "[:4]" in nisrc, "短中期仍显示最近 4 条")
    ck("sup[0]" not in nisrc.split("def _lv_line")[1][:900],
       "本段未改写操作参考所用的 sup[0]")

    # ---- ② 趋势维度：240 根日线出现三条长均线
    r240 = rows(240)
    d = T.prep(r240)
    px = r240[-1]["close"]
    sc, desc = T.score_trend(d, px)
    ck(sc is not None, "240 根可出趋势分")
    for n in (90, 120, 180):
        ck(("MA%d=" % n) in desc, "趋势明细含 MA%d" % n, desc[:150])
    ck("MA5=" in desc and "MA60=" in desc, "原 5 条仍在明细里")
    ck(len(re.findall(r"MA\d+=", desc)) == 8,
       "明细共 8 条均线", re.findall(r"MA\d+=", desc))
    ck("周线沿用" not in desc, "日线不显示周线注记")

    # ---- ③ 数据不足：60 根行为与改前逐字等价
    r60 = rows(60)
    d60 = T.prep(r60)
    px60 = r60[-1]["close"]
    sc60, desc60 = T.score_trend(d60, px60)
    ck("MA90=" not in desc60 and "MA180=" not in desc60,
       "60 根时自动跳过长周期")
    ck(len(re.findall(r"MA\d+=", desc60)) == 5,
       "60 根仍为 5 条", re.findall(r"MA\d+=", desc60))
    saved = T.MA_PERIODS_DAILY
    T.MA_PERIODS_DAILY = T.MA_SHORT          # 模拟改前口径
    sc_old, desc_old = T.score_trend(d60, px60)
    T.MA_PERIODS_DAILY = saved
    ck(sc60 == sc_old and desc60 == desc_old,
       "数据不足时分数与明细逐字等价（不是近似）", (sc60, sc_old))

    # ---- ④ 粘合衰减仍按短组（长组拉不开就不衰减的坑）
    rstep = rows(240, "step")
    dstep = T.prep(rstep)
    pxstep = rstep[-1]["close"]
    _, descstep = T.score_trend(dstep, pxstep)
    ck("均线粘合" in descstep,
       "短组粘合、长组分散时仍触发衰减", descstep[:160])
    ck("MA180=" in descstep, "该场景长周期仍列出")

    # ---- ⑤ 支撑压力 / 关键位同源
    atr = 1200.0
    sr_sc, sr_desc = T.score_sr(d, px, atr)
    ck(sr_sc is not None and isinstance(sr_desc, str), "支撑压力维度可算")
    sup, res = T.ma_levels(r240, px, atr)
    got = sorted([x[0] for x in (sup + res)])
    ck(got == [5, 10, 20, 40, 60, 90, 120, 180],
       "关键位返回 8 条均线（与趋势同源）", got)
    sup_w, res_w = T.ma_levels(r240, px, atr, tf="weekly")
    ck(len(sup_w + res_w) <= 5,
       "周线关键位仍是 5 条周均线", len(sup_w + res_w))
    ck(all(len(x) == 5 for x in (sup + res)),
       "关键位仍是 5 元组，下游无需改")

    # ---- ⑥ analyze 端到端
    before = sha_tree(os.path.join(HERE, "data"))
    r = T.analyze(r240)
    after = sha_tree(os.path.join(HERE, "data"))
    ck(before == after, "analyze 只读（data/ sha 不变）")
    ck(r is not None, "analyze 返回结果")
    ck("MA90=" in r["scores"]["trend"][2]
       and "MA180=" in r["scores"]["trend"][2],
       "综合评级里趋势明细带长周期")
    ck(isinstance(r["total"], float), "总分仍是 float")
    ck(-100 <= r["total"] <= 100, "总分仍在 [-100,100]")
    ck(set(r["scores"].keys()) == {"trend", "macd", "sr", "kdj",
                                  "rsi", "boll", "vol", "osc"},
       "八个维度未增减")
    ck(T.WEIGHTS["trend"] == 0.24, "权重未改动")
    rw = T.analyze(r240, tf="weekly")
    ck(rw is None or "MA90=" not in (rw["scores"]["trend"][2] or ""),
       "周线模式不出现 MA90（交易日语义）")
    _compat = T.score_trend(d, px)
    ck(_compat[0] == sc and _compat[1] == desc,
       "score_trend 不传 tf 向后兼容", (_compat, sc, desc))

    # ---- ⑦ 真实 NI0 日线端到端
    csvp = os.path.join(HERE, "data", "history", "NI0.csv")
    real = []
    if os.path.isfile(csvp):
        import csv
        with io.open(csvp, encoding="utf-8-sig", newline="") as f:
            for x in csv.DictReader(f):
                real.append({"date": x["date"], "open": x["open"],
                             "high": x["high"], "low": x["low"],
                             "close": x["close"], "settle": x.get("settle"),
                             "volume": x.get("volume"), "oi": x.get("oi")})
    ck(len(real) >= 200, "真实 NI0 日线样本足够", len(real))
    if len(real) >= 200:
        rr = T.analyze(real)
        ck(rr is not None, "真实数据 analyze 成功")
        td = rr["scores"]["trend"][2] or ""
        ck(all(("MA%d=" % n) in td for n in (90, 120, 180)),
           "真实 NI0 趋势明细含三条长均线", td[:170])
        su, re_ = T.ma_levels(real, rr["price"], rr["atr"])
        ck(len(su + re_) == 8, "真实 NI0 关键位 8 条", len(su + re_))
        print("\n  [真实 NI0] 样本 %d 根，总分 %+.1f（%s）"
              % (rr["bars"], rr["total"], rr["verdict"]))
        print("  [真实 NI0] 趋势明细：%s" % td)

    # ---- ⑧ 改前 / 改后对比（只报告，不作为通过条件）
    if os.path.isfile(OLD):
        try:
            spec = importlib.util.spec_from_file_location("tech_old_v2240", OLD)
            TO = importlib.util.module_from_spec(spec)
            sys.modules["tech_old_v2240"] = TO
            spec.loader.exec_module(TO)
            ro = TO.analyze(real if len(real) >= 200 else r240)
            rn = T.analyze(real if len(real) >= 200 else r240)
            print("\n  [改前] trend %+.1f  总分 %+.1f  %s"
                  % (ro["scores"]["trend"][0], ro["total"], ro["verdict"]))
            print("  [改后] trend %+.1f  总分 %+.1f  %s"
                  % (rn["scores"]["trend"][0], rn["total"], rn["verdict"]))
            print("  [改前明细] %s" % (ro["scores"]["trend"][2] or "")[:150])
            print("  [改后明细] %s" % (rn["scores"]["trend"][2] or "")[:190])
        except Exception as e:
            print("  [对比跳过] %r" % e)

    print("\n%d/%d 通过" % (PASS[0], PASS[0] + len(FAIL)))
    if FAIL:
        for x in FAIL:
            print(" - " + x)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
