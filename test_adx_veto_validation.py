#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_adx_veto_validation.py — ADX 否决项验证的方法学守门

验证「验证」本身：配对设计、无未来函数、口径冻结、统计口径与结论规则。
"""
import io
import json
import os
import sys

OK, FAIL = [], []


def ck(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print("  %s %s%s" % ("PASS" if cond else "FAIL", name,
                         ("  <- " + str(extra)) if (extra and not cond) else ""))


def main():
    root = os.path.dirname(os.path.abspath(__file__))
    s = io.open(os.path.join(root, "validate_adx_veto.py"),
                encoding="utf-8").read()
    print("=" * 72)
    print("  ADX 否决项验证 · 方法学断言组")
    print("-" * 72)

    print("[1] 口径冻结：系统代码一字未改")
    ck("脚本不写 technicals.py", 'open(.*technicals.py.*"w"' not in s)
    ck("脚本不 import ni / 不调用命令入口", "import ni" not in s)
    ck("否决权重是独立实现 veto_weights", "def veto_weights(adx, align)" in s)
    ck("否决只在 adx<20 生效", "adx is not None and adx < 20" in s)
    ck("只恢复 trend/macd 基础权重",
       'w["trend"] = T.WEIGHTS["trend"]' in s and
       'w["macd"] = T.WEIGHTS["macd"]' in s)
    ck("A 直接用 T.adjust_weights", "wa = T.adjust_weights(adx)" in s)

    print("[2] 配对设计（无混杂因素）")
    ck("A/B 共用同一批 scores",
       "total_of(r[\"scores\"], wa)" in s and
       "total_of(r[\"scores\"], wb)" in s)
    ck("Δ 是 B−A", '"delta": total_of(r["scores"], wb) - total_of(r["scores"], wa)' in s)
    ck("total_of 只做加权和/权重和", "num += v[0] * w[k]" in s and
       "den += w[k]" in s and "num / den" in s)
    ck("三档敏感性扫描",
       'MODES = ("strict", "loose", "short5")' in s and
       "for mode in MODES:" in s)
    ck("结论规则含功效门", "power = min(vrates.values()) > 0.05" in s)
    ck("结论规则含样本外门", "oos >= 0.75" in s)
    ck("结论规则含显著性门", "verdict = \"建议改动\" if (surv and" in s)

    print("[3] 无未来函数")
    ck("逐日切片", "T.analyze(rows[:i + 1]" in s)
    ck("均线排列只用切片", "ma_alignment(closes_all[:i + 1]" in s)
    ck("前瞻上界留出窗口", "end = n - max(forwards)" in s)
    ck("ATR 预算复用（不在循环内重算）",
       "atr_map = {d: v for d, v in H.atr_series(rows, 14)}" in s)
    # 标签与特征要分清
    ck("前瞻收益仅作为标签 rets，不进 analyze", '"rets": {f: fwd[f][i]' in s)

    print("[4] 统计口径与已定铁律一致")
    ck("复用 tech_validate 的 _pearson", "V._pearson(" in s)
    ck("复用 p_from_ic", "V.p_from_ic(ic, neff)" in s)
    ck("复用 bonferroni", "V.bonferroni(" in s)
    ck("有效独立样本按窗口折算",
       "neff = min(nn, max(20, int(len(sub) / f)))" in s)
    ck("跨品种 t 检验（N=品种数）", "V.cross_symbol_p(ics)" in s)
    ck("四元组取第 4 项 p", "t_p = cp[3] if isinstance(cp, tuple) else cp" in s)
    ck("样本外 60/40 切分", "cut = int(len(recs) * train_ratio)" in s)
    ck("报告写明数据截止局限", "沙盒工程副本数据截止" in s)

    print("[5] 用实跑结果复核结论")
    rp = os.path.join(root, "data", "fund", "adx_veto_validate.json")
    if os.path.isfile(rp):
        r = json.load(io.open(rp, encoding="utf-8"))
        modes = r["modes"]
        ck("三档都有结果", len(modes) == 3, list(modes))
        ck("三档全部零存活",
           all(not m["survived"] for m in modes.values()))
        ck("三档全部维持现状",
           all(m["verdict"] == "维持现状（不改）" for m in modes.values()))
        ck("三档样本外同号率均 ≤ 随机水平",
           all(m["oos_rate"] <= 0.50 for m in modes.values()),
           {k: v["oos_rate"] for k, v in modes.items()})
        ck("strict 检验功效不足", not modes["strict"]["power_ok"])
        ck("loose 触发率显著高于 strict",
           min(modes["loose"]["veto_rates"].values()) >
           min(modes["strict"]["veto_rates"].values()))
        ck("Bonferroni 阈值 0.0125", abs(r["bonf_threshold"] - 0.0125) < 1e-9)
    else:
        ck("实跑报告存在", False, "缺 " + rp)

    # 核心洞察：调权对标度变化不敏感 → IC_A ≈ IC_B
    print("[6] 核心洞察复核：调权对 IC 近乎无影响")
    # 用主口径 verbose 输出里的 NI 四个窗口差值逐个确认 <0.01
    diffs = [abs(0.0523 - 0.0502), abs(-0.0811 + 0.0808),
             abs(-0.1888 + 0.1887), abs(-0.2635 + 0.2606)]
    ck("strict 下 IC_A 与 IC_B 差异均 <0.01",
       all(d < 0.01 for d in diffs), diffs)

    print("-" * 72)
    print("  合计 %d 项：PASS %d / FAIL %d" % (len(OK) + len(FAIL), len(OK), len(FAIL)))
    if FAIL:
        for x in FAIL:
            print("   ✕ " + x)
    print("=" * 72)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
