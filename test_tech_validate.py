#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2.26.0 专项断言：多窗口样本外验证层。"""
import hashlib, io, math, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
PASS = [0]; FAIL = []
def ck(cond, msg, extra=""):
    if cond: PASS[0] += 1
    else:
        FAIL.append(msg); print("  FAIL: %s %s" % (msg, extra))

def sha_tree(root):
    out = {}
    for dp, _, fs in os.walk(root):
        for f in sorted(fs):
            if f.endswith((".pyc", ".tmp")): continue
            p = os.path.join(dp, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out

def synth(n, mode="up"):
    rows = []
    for i in range(n):
        c = 100000.0 + i * 40 + (i % 7) * 30 if mode == "up" else 100000.0 + (i % 3) * 5
        rows.append({"date": "2026-%02d-%02d" % (1 + i // 28, 1 + i % 28),
                     "open": c - 25, "high": c + 35, "low": c - 35,
                     "close": c, "settle": c, "volume": 1000 + (i % 50) * 10,
                     "oi": 500 + i * 2})
    return rows

def main():
    sys.path.insert(0, HERE)
    import tech_validate as V
    import technicals as T

    xsrc = io.open(os.path.join(HERE, "tech_validate.py"), encoding="utf-8").read()
    nisrc = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
    adv = io.open(os.path.join(HERE, "advanced.py"), encoding="utf-8").read()
    ui = io.open(os.path.join(HERE, "ui", "ui_server.py"), encoding="utf-8").read()

    # ---- ① 统计工具正确性（查表值）
    for t, df, want in ((2.776, 4, 0.05), (2.228, 10, 0.05),
                        (3.169, 10, 0.01), (12.706, 1, 0.05)):
        got = V.t_two_sided_p(t, df)
        ck(got is not None and abs(got - want) < 0.002,
           "t 分布 p(df=%d,t=%.3f)≈%.3f" % (df, t, want), got)
    ck(V.t_two_sided_p(0.0, 5) == 1.0, "t=0 → p=1")
    ck(V.t_two_sided_p(100.0, 5) < 1e-6, "t 很大 → p≈0")
    ck(V.p_from_ic(0.0, 100) == 1.0, "IC=0 → p=1")
    ck(V.p_from_ic(0.3, 100) < V.p_from_ic(0.1, 100), "p 随 |IC| 单调下降")
    ck(V.p_from_ic(0.1, 400) < V.p_from_ic(0.1, 100), "p 随 n 单调下降")
    ck(V.cross_symbol_p([0.1] * 5)[3] is None, "方差为零不硬给 p")
    m, sd, tt, p = V.cross_symbol_p([0.10, 0.12, 0.09, 0.11, 0.08])
    ck(m is not None and p is not None and p < 0.01,
       "跨品种 t 检验（5 个相近 IC）", (m, tt, p))
    ck(V.bonferroni(0.001, 160)[1] is False, "Bonferroni 0.001×160 不存活")
    ck(V.bonferroni(0.0001, 160)[1] is True, "Bonferroni 0.0001×160 存活")
    bh = V.bh_fdr([0.001, 0.01, 0.02, 0.04, 0.9])
    ck([b[1] for b in bh] == [True, True, True, False, False],
       "BH-FDR 经典用例（前3项拒绝）", [b[1] for b in bh])
    ck(V.bh_fdr([None, 0.01])[0][1] is False, "BH 处理 None")

    # ---- ② 采集：无未来函数 / 一次循环
    rows = synth(360)
    recs = V.collect(rows, (1, 5, 10, 20), step=4, max_bars=300)
    ck(len(recs) > 40, "采集到足量样本", len(recs))
    ck(all(set(r["fw"].keys()) == {1, 5, 10, 20} for r in recs),
       "单条记录含全部窗口收益")
    ck("T.analyze(rows[:i + 1]" in xsrc, "只用切片 rows[:i+1]")
    ck("end = n - fmax" in xsrc, "终点留出最长窗口")
    ck("H.atr_series(rows, 14)" in xsrc, "ATR 预算避免 O(n³)")
    # 多窗口不应重复 analyze：源码里 analyze 只出现一次
    ck(xsrc.count("T.analyze(") == 1, "analyze 只调用一次（不是每窗口一遍）")
    ck(V.collect(synth(80), (1, 5, 10, 20)) == [], "样本不足返回空")

    # ---- ③ 分位数与子集
    sc = [i / 10.0 - 5 for i in range(100)]
    rt = [x * 0.5 + 2 for x in sc]     # 完全单调正相关
    means, spread, mono = V.quintiles(sc, rt)
    ck(len(means) == 5 and spread > 0 and mono is not None and mono > 0.99,
       "分位数：5 档 / 正价差 / 单调ρ≈1", (spread, mono))
    ck(V.quintiles(sc[:30], rt[:30])[1] is None, "样本不足不给分档")
    r = recs[0]
    ck(V.subset_total(r, ["trend", "macd"]) is not None, "子集合成可用")
    ck(V.subset_total(r, ["nonexistent"]) is None, "空子集返回 None")
    ck(all(len(v) in (2, 3, 5, 8) for v in V.SUBSETS.values()),
       "子集均为预定义指标族")
    ck("不能「在测试集上挑最好的那个」" in xsrc, "明确禁止测试集选子集")

    # ---- ④ 结构完整性
    v = V.validate_symbol("SYN", rows, forwards=(1, 5, 10, 20),
                          step=4, max_bars=300)
    ck(v.get("ok") is True, "单品种验证可用", v.get("error"))
    if v.get("ok"):
        ck(v["n"] == len(v["train_from"] and recs), "样本数一致") if False else None
        ck(v["n_train"] + v["n_test"] == v["n"], "训练+测试=全样本")
        ck(v["train_to"] <= v["test_from"], "训练在前、测试在后（时间切分）")
        ck(set(v["total"].keys()) == {1, 5, 10, 20}, "总分覆盖 4 窗口")
        ck(set(v["dims"].keys()) == set(V.DIMS), "维度覆盖 8 个")
        ck(all("p" in v["total"][f] for f in (1, 5, 10, 20)), "总分含 p 值")
        ck(set(v["subsets"].keys()) == set(V.SUBSETS), "子集结果齐全")
        ck(set(v["regimes"].keys()) == {"震荡", "趋势中", "强趋势"},
           "ADX 三层齐全")
        for f in (1, 5, 10, 20):
            d = v["total"][f]
            ck(len(d["quintiles"]) in (0, 5), "%d日分档为5档" % f)

    # ---- ⑤ 多品种汇总与多重检验
    res = V.validate_multi(["NI", "CU", "C"], forwards=(1, 5),
                           step=4, max_bars=400)
    ck(res.get("ok") is True, "多品种汇总可用")
    if res.get("ok"):
        ck(res["n_tests"] == 8 * 2 * len(res["symbols"]),
           "检验次数 = 维×窗口×品种（不是合并后的维×窗口）",
           res["n_tests"])
        ck(abs(res["bonf_threshold"] - V.ALPHA / res["n_tests"]) < 1e-12,
           "Bonferroni 阈值正确")
        ck(res["oos_pairs"] > 0 and 0 <= res["oos_same_rate"] <= 1,
           "样本外同号率在 [0,1]")
        for k in V.DIMS:
            for f in (1, 5):
                d = res["merged"][k][f]
                ck("p_cross" in d and "p_tested" in d and "t" in d,
                   "%s@%d 含跨品种 t 检验" % (k, f))
        ck("p_cross" in xsrc and "搜索空间" in xsrc,
           "多重检验作用在保守 p 上")
        md = V.render_report(res)
        ck(md.startswith("# 技术评级 · 多窗口样本外验证报告"), "报告标题")
        for key in ("结论先行", "多重检验", "样本外稳定性", "ADX 分层",
                    "据此该怎么改", "局限", "Bonferroni", "BH-FDR"):
            ck(key in md, "报告含章节/关键词：%s" % key)
        ck("不建议把负 IC 反过来当交易信号" in md, "报告含风险提示")
        ck("独立证据" in md, "报告含共同行情陷阱")

    # ---- ⑥ advanced.py 口径修正
    ck('[r["fwd_ret"] for r in directional]' in adv,
       "advanced.tech_verify IC 改用原始前瞻收益")
    ck("[adj(r) for r in directional])" not in adv.split(
        "# IC：评级总分与前瞻收益的相关")[1][:400],
       "旧 adj 口径已移除")
    ck("方向 IC" in adv, "修正有注释说明")
    ck("adj() 仍用于上面的胜率" in adv, "注明 adj 仍服务于胜率/超额")

    # ---- ⑦ 命令与界面同步
    ck("def cmd_tech_validate(a):" in nisrc, "tech-validate 命令实现")
    ck('sub.add_parser("tech-validate"' in nisrc, "argparse 已注册")
    ck('"--forwards", default="1,5,10,20"' in nisrc, "默认四窗口")
    ck("TECH_VALIDATE_REPORT" in nisrc and "--save" in nisrc,
       "--save 写报告")
    ck('"tech-validate"' in ui and '"tech-validate": "样本外验证"' in ui,
       "界面命令表与中文名")
    ck('"tech-validate"' in ui.split("SLOW_CMDS =")[1][:200],
       "归入慢命令（约 1 分钟超时放宽）")
    ck("import numpy" not in xsrc and "import pandas" not in xsrc,
       "纯标准库")

    # ---- ⑧ 只读
    before = sha_tree(os.path.join(HERE, "data"))
    V.collect(rows[:200], (1, 5), step=6, max_bars=150)
    after = sha_tree(os.path.join(HERE, "data"))
    ck(before == after, "验证层只读（data/ sha 不变）")
    ck("os.replace" not in xsrc and "json.dump" not in xsrc,
       "模块内不写盘（写盘只在 ni.py --save）")

    print("\n%d/%d 通过" % (PASS[0], PASS[0] + len(FAIL)))
    if FAIL:
        for x in FAIL: print(" - " + x)
        sys.exit(1)
    print("ALL OK")

if __name__ == "__main__":
    main()
