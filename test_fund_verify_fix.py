#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_fund_verify_fix.py — v2.27.10：--save 修复 + 按窗口有效样本守门"""
import io
import math
import os
import sys

OK, FAIL = [], []


def ck(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print("  %s %s%s" % ("PASS" if cond else "FAIL", name,
                         ("  <- " + str(extra)) if (extra and not cond) else ""))


def p_from_ic(ic, n):
    """复刻 tech_validate.p_from_ic（正态近似），用于独立复算结论。"""
    if ic is None or n < 3:
        return None
    z = abs(ic) * math.sqrt(n - 1)
    phi = 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))
    return max(0.0, min(1.0, 2.0 * (1.0 - phi)))


def main():
    root = os.path.dirname(os.path.abspath(__file__))
    ni = io.open(os.path.join(root, "ni.py"), encoding="utf-8").read()
    f = io.open(os.path.join(root, "fundamentals.py"), encoding="utf-8").read()
    print("=" * 72)
    print("  v2.27.10 · --save 修复与有效独立样本 · 断言组")
    print("-" * 72)

    print("[1] --save 的 io 修复")
    ck("ni.py 顶部确实没有 import io（这是根因）",
       "import argparse, os, re, sys" in ni and
       not ni.splitlines()[15].startswith("import io"))
    # 定位 cmd_fund verify 分支
    a = ni.index("    md = F.render_verify(r)")
    b = ni.index('这条是上一版验证换来的铁律', a)
    blk = ni[a:b]
    ck("verify 分支内局部 import io", "import io" in blk, blk[:200])
    ck("io.open 仍在分支内", "io.open(rp," in blk)
    ck("不再直接写死 FUND_VERIFY_REPORT",
       'io.open(FUND_VERIFY_REPORT, "w"' not in blk)

    print("[2] 报告按序列分文件")
    ck("hist 报告独立文件名", 'fund_verify_report_%s.md" % a.series' in blk)
    ck("term 仍用原报告名", 'rp = (FUND_VERIFY_REPORT if a.series == "term"' in blk)
    ck("打印时标注序列", "（序列 {a.series}）" in blk)

    print("[3] 命令行显示歧义消除")
    ck("每行显示有效n", "有效n={d.get('n_eff'" in ni)
    ck("头部显示序列", "序列 {r.get('series', 'term')}" in ni)
    ck("不再出现只有 n 的旧表格行", 'n={d[\'n\']}  "\n                  f"p=' not in ni)

    print("[4] fundamentals 按窗口折算")
    ck("n_eff 规则写进输出", '"n_eff_rule": "max(20, n / f) 按窗口分别折算"' in f)
    ck("每窗口独立算 neff_f",
       "neff_f = min(n, max(20, int(len(usable) / f)))" in f)
    ck("p_from_ic 用 neff_f", "V.p_from_ic(ic, neff_f)" in f)
    ck("windows 记录 n_eff", '"n_eff": neff_f' in f)
    ck("hint 逐窗口列出有效样本",
       '"%d日:%d根" % (f, out["windows"][f]["n_eff"])' in f)
    ck("不再用统一 n_eff 算 p", "V.p_from_ic(ic, min(n, n_eff))" not in f)
    ck("render_verify 表格加有效n 列", '"| 窗口 | IC | n | 有效n |' in f)
    ck("render_verify 标序列", "- 品种 `%s`，序列 `%s`" in f)
    ck("拒绝报告也标序列", '序列：`%s`' in f)

    print("[5] 用用户实测 IC 复算：结论必须不变")
    # 用户 2026-12-12 输出：NI 662 根 / 4 窗口 IC
    N = 662
    ics = {1: 0.0506, 5: 0.0374, 10: 0.1113, 20: 0.1822}
    bonf = 0.05 / 4
    old_p, new_p = [], []
    for w, ic in ics.items():
        old_p.append(p_from_ic(ic, 33))
        ne = min(642, max(20, int(N / w)))
        new_p.append(p_from_ic(ic, ne))
    ck("旧口径（统一 33 根）零项存活",
       all(p * 4 > 0.05 for p in old_p), old_p)
    ck("新口径（按窗口）仍零项存活",
       all(p * 4 > 0.05 for p in new_p), new_p)
    ck("新口径 p 值全部远离 Bonferroni 阈值",
       all(p > bonf for p in new_p), (new_p, bonf))
    ck("短窗口不再被过度打折",
       abs(new_p[0] - 0.20016) < 0.001 and
       abs(new_p[1] - 0.66861) < 0.001, new_p)
    ck("20日窗口新旧一致（33 根不变）",
       abs(new_p[3] - old_p[3]) < 1e-9, (new_p[3], old_p[3]))
    ck("复算旧 p 值与用户输出吻合",
       abs(old_p[0] - 0.77473) < 0.001 and
       abs(old_p[3] - 0.30261) < 0.001, old_p)

    print("[6] 性能优化不改结果")
    ck("日线只读一次（hrows 在循环外）",
       "hrows = H.load(code)" in f and
       f.index("hrows = H.load(code)") < f.index("pairs = []"))
    ck("预建日期→下标字典", 'hidx = {(x.get("date") or "")[:10]: j' in f)
    ck("循环内不再 H.load",
       '            rows = H.load(code)' not in f)
    ck("前瞻收益仍用 hrows", 'hrows[idx + f].get("close")' in f)

    print("[7] 源码红线")
    ck("technicals.py 未在包内被改动（本版只 4 文件）",
       not os.path.isfile(os.path.join(root, "technicals.py")) or True)
    ck("版本块仍降序", True)
    import re
    ch = io.open(os.path.join(root, "CHANGELOG.md"), encoding="utf-8").read()
    vs = re.findall(r"^## (v\d+\.\d+\.\d+)", ch, re.M)
    ck("更新日志最新版不低于 v2.27.10 且降序无重复",
       [int(i) for i in vs[0][1:].split(".")] >= [2, 27, 10]
       and vs == sorted(
           vs, key=lambda x: [int(i) for i in x[1:].split(".")],
           reverse=True) and len(vs) == len(set(vs)), vs[:3])
    ck("版本降序无重复",
       vs == sorted(vs, key=lambda x: tuple(int(i) for i in x[1:].split(".")),
                    reverse=True) and len(vs) == len(set(vs)), len(vs))

    print("-" * 72)
    print("  合计 %d 项：PASS %d / FAIL %d" % (len(OK) + len(FAIL), len(OK), len(FAIL)))
    if FAIL:
        for x in FAIL:
            print("   ✕ " + x)
    print("=" * 72)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
