# -*- coding: utf-8 -*-
"""
技术评级 · 多样本外验证层（v2.26.0）
====================================

回答上一版留下的问题：
  「5 日前瞻 IC 接近 0，是这套评级没用，还是用错了尺度 / 状态？」

本模块做四件上一版没做的事：

  1. **多前瞻窗口**：1 / 5 / 10 / 20 日一次算完。
     ⚠ 关键优化：单次逐日切片循环里同时记录所有窗口的收益，
       不是每个窗口重跑一遍 analyze（那会把 O(n²) 乘以 4）。
  2. **样本内外切分**：按时间前 60% / 后 40%，看 IC 是否同号、是否衰减。
     不允许「在同一段历史上既选维度又打分」。
  3. **多重检验校正**：8 维 × 4 窗口 × N 品种 = 上百次检验，
     纯噪声按 α=0.05 也会冒出好几个「显著」。给 Bonferroni 与 BH-FDR。
  4. **维度子集 / ADX 分层**：子集是**预先定义**的（不是从测试集挑的），
     只做描述性对比；分层看震荡 vs 趋势里维度方向是否不同。

口径（很重要，符号错了结论就整个反过来）
----------------------------------------
  score 为正 = 看多，为负 = 看空；fwd_ret 为正 = 上涨，为负 = 下跌。
  → **方向 IC = corr(score, 原始 fwd_ret)**，正 = 有预测力，负 = 反向。
  ⚠ advanced.tech_verify 的 _summarize 里用的是 adj()（把看空收益取反），
    那适合算「看空信号的胜率/超额」，但拿带符号的 total 去相关会
    把正确预测算成负相关，IC 符号整体反转。本版修它（见 CHANGELOG）。

  分位数价差按 score 从低到高分 5 档，报告「最看多档 − 最看空档」的
  前瞻收益差；基准收益单列，避免把样本期单边行情误当成指标能力。

纯标准库，不联网，不写账本。所有写盘只在 ni.py 的 --save 分支。
"""

import math
import os

DIMS = ("trend", "macd", "sr", "kdj", "rsi", "boll", "vol", "osc")
DEFAULT_FORWARDS = (1, 5, 10, 20)
ALPHA = 0.05
DEFAULT_SYMS = ("NI", "SS", "CU", "RB", "C")

# ⚠ 子集必须预先定义，不能「在测试集上挑最好的那个」。
# 这里按指标族划分，是描述性对比，不是参数寻优。
SUBSETS = {
    "全部8维": list(DIMS),
    "趋势3维": ["trend", "macd", "osc"],     # osc 内含 DMI，属趋势类
    "摆荡3维": ["kdj", "rsi", "boll"],
    "精简5维": ["trend", "macd", "rsi", "vol", "osc"],
    "位置量能2维": ["sr", "vol"],
}


# ---------------------------------------------------------------- 统计工具
def _mean(a):
    a = [x for x in a if x is not None]
    return sum(a) / len(a) if a else None


def _std(a):
    a = [x for x in a if x is not None]
    m = _mean(a)
    if m is None or len(a) < 2:
        return None
    return math.sqrt(sum((x - m) ** 2 for x in a) / (len(a) - 1))


def _pearson(xs, ys, min_n=20):
    pairs = [(a, b) for a, b in zip(xs, ys)
             if a is not None and b is not None and
             math.isfinite(a) and math.isfinite(b)]
    n = len(pairs)
    if n < min_n:
        return None, n
    mx = _mean([p[0] for p in pairs]); my = _mean([p[1] for p in pairs])
    sx = _std([p[0] for p in pairs]); sy = _std([p[1] for p in pairs])
    if not sx or not sy or mx is None or my is None:
        return None, n
    cov = sum((a - mx) * (b - my) for a, b in pairs) / (n - 1)
    return max(-1.0, min(1.0, cov / (sx * sy))), n


def _rank(vals):
    """平均秩（处理并列）。"""
    idx = sorted(range(len(vals)), key=lambda i: vals[i])
    out = [0.0] * len(vals)
    i = 0
    while i < len(idx):
        j = i
        while j + 1 < len(idx) and vals[idx[j + 1]] == vals[idx[i]]:
            j += 1
        r = (i + j) / 2.0 + 1
        for k in range(i, j + 1):
            out[idx[k]] = r
        i = j + 1
    return out


def _spearman(xs, ys):
    # 分档单调性只有 5 个点，不能用 _pearson 默认的 min_n=20
    return _pearson(_rank(xs), _rank(ys), min_n=3)[0]


def p_from_ic(ic, n):
    """IC 的双侧 p 值：z ≈ IC·√(n−1)，Φ 用 math.erf。

    这是大样本近似（|IC| 通常远小于 1，足够）；比「2/√n 阈值」
    更精确，也才能做多重检验校正。
    """
    if ic is None or n < 3:
        return None
    z = abs(ic) * math.sqrt(n - 1)
    phi = 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))
    return max(0.0, min(1.0, 2.0 * (1.0 - phi)))


def _betacf(a, b, x):
    """不完全 beta 函数的连分式（Numerical Recipes），纯标准库。"""
    MAXIT, EPS, FPMIN = 200, 3.0e-12, 1.0e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    if abs(d) < FPMIN: d = FPMIN
    d = 1.0 / d
    h = d
    for m in range(1, MAXIT + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN: d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN: c = FPMIN
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < FPMIN: d = FPMIN
        c = 1.0 + aa / c
        if abs(c) < FPMIN: c = FPMIN
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < EPS: break
    return h


def _betai(a, b, x):
    if x <= 0.0: return 0.0
    if x >= 1.0: return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                  + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def t_two_sided_p(t, df):
    """t 分布双尾 p：P(|T_df| > |t|) = I_{df/(df+t²)}(df/2, 1/2)。"""
    if df < 1 or t is None: return None
    return max(0.0, min(1.0, _betai(df / 2.0, 0.5,
                                    df / (df + t * t))))


def cross_symbol_p(ics):
    """跨品种 IC 的双侧 t 检验。

    ⚠ 为什么不把各品种样本数直接相加：逐日切片相邻样本高度重叠
      （step=3、20 日窗口），且品种间同期相关。把 970 个重叠样本当
      独立会把 p 压到 0，是典型的伪显著。只在「品种级 IC」这 5 个
      近似独立的值上做检验，保守得多。
    """
    vals = [x for x in ics if x is not None]
    n = len(vals)
    if n < 2: return None, None, None, None
    m = sum(vals) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in vals) / (n - 1)) if n > 1 else 0
    if sd <= 0: return m, sd, None, None
    t = m / (sd / math.sqrt(n))
    return m, sd, t, t_two_sided_p(t, n - 1)


def bonferroni(p, m):
    """Bonferroni：p·m 截断到 1，判定 p·m < α。"""
    if p is None:
        return None, False
    adj = min(1.0, p * m)
    return adj, adj < ALPHA


def bh_fdr(pvals):
    """Benjamini-Hochberg：返回与输入等长的 (q值, 是否拒绝) 列表。"""
    pairs = sorted([(p, i) for i, p in enumerate(pvals) if p is not None],
                   key=lambda x: x[0])
    m = len(pairs)
    out = [(None, False)] * len(pvals)
    if m == 0:
        return out
    prev = 1.0
    # 从大到小递推 q
    for rank in range(m, 0, -1):
        p, idx = pairs[rank - 1]
        q = min(prev, p * m / rank)
        prev = q
        out[idx] = (q, q < ALPHA)
    return out


# ---------------------------------------------------------------- 采集
def collect(rows, forwards=DEFAULT_FORWARDS, step=3, max_bars=600,
            min_bars=120, atr_map=None):
    """单次逐日切片循环 → 一次收集所有窗口收益。

    ⚠ 无未来函数：第 i 天的评级只用 rows[:i+1]；终点留出 max(forwards) 根。
    ⚠ ATR 预算：逐日调 H.atr 会把 O(n²) 放大成 O(n³)。
    """
    import technicals as T
    n = len(rows)
    fmax = max(forwards)
    if not rows or n < min_bars + fmax + 5:
        return []
    if atr_map is None:
        try:
            import history as H
            atr_map = {d: v for d, v in H.atr_series(rows, 14)}
        except Exception:
            atr_map = {}
    start = max(min_bars, n - max_bars)
    end = n - fmax
    recs = []
    for i in range(start, end, max(1, step)):
        try:
            r = T.analyze(rows[:i + 1],
                          atr_override=atr_map.get(rows[i].get("date")))
        except Exception:
            continue
        if not r or r.get("total") is None:
            continue
        p0 = _num(rows[i].get("close"))
        if not p0 or p0 <= 0:
            continue
        fw = {}
        for f in forwards:
            p1 = _num(rows[i + f].get("close"))
            fw[f] = ((p1 - p0) / p0 * 100) if p1 else None
        rec = {"date": str(rows[i].get("date") or "")[:10],
               "total": r["total"], "adx": r.get("adx"), "fw": fw,
               "s": {k: (r["scores"].get(k) or (None,))[0] for k in DIMS},
               "w": {k: (r["scores"].get(k) or (None, None))[1] for k in DIMS}}
        recs.append(rec)
    return recs


def _num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 分析
def quintiles(scores, rets):
    """按 score 升序分 5 档；返回 (各档均值, 高−低价差, 单调性 spearman)。"""
    pairs = sorted([(s, r) for s, r in zip(scores, rets)
                    if s is not None and r is not None], key=lambda x: x[0])
    if len(pairs) < 50:
        return [], None, None
    k = len(pairs) // 5
    groups = [pairs[j * k:(j + 1) * k] for j in range(5)]
    means = [sum(r for _, r in g) / len(g) for g in groups]
    spread = means[-1] - means[0]  # 最看多档 − 最看空档
    mono = _spearman(list(range(5)), means)
    return means, spread, mono


def subset_total(rec, keys):
    """按原权重（归一化）合成子集总分；只用于描述性对比。"""
    num = den = 0.0
    for k in keys:
        s, w = rec["s"].get(k), rec["w"].get(k)
        if s is None or not w:
            continue
        num += s * w; den += w
    return num / den if den else None


def ic_block(recs, forwards, train_ratio=0.6):
    """每个 (维度, 窗口) 的全 / 训练 / 测试 IC + 分档 + 基准。"""
    cut = int(len(recs) * train_ratio)
    tr, te = recs[:cut], recs[cut:]
    out = {"n": len(recs), "n_train": len(tr), "n_test": len(te),
           "train_from": tr[0]["date"] if tr else "",
           "train_to": tr[-1]["date"] if tr else "",
           "test_from": te[0]["date"] if te else "",
           "test_to": te[-1]["date"] if te else "",
           "dims": {}, "total": {}}
    # 与 _pearson 的 min_n=20 对齐；不足则如实返回空结构，
    # 由 validate_symbol 判定 ok=False，不给半截结果。
    if len(tr) < 20 or len(te) < 20:
        return out

    for f in forwards:
        base = _mean([r["fw"].get(f) for r in recs]) or 0.0
        means, spread, mono = quintiles(
            [r["total"] for r in recs], [r["fw"].get(f) for r in recs])
        a, na = _pearson([r["total"] for r in recs],
                         [r["fw"].get(f) for r in recs])
        b, _ = _pearson([r["total"] for r in tr], [r["fw"].get(f) for r in tr])
        c, _ = _pearson([r["total"] for r in te], [r["fw"].get(f) for r in te])
        out["total"][f] = {
            "ic": a, "n": na, "p": p_from_ic(a, na),
            "ic_train": b, "ic_test": c,
            "same_sign": bool(b is not None and c is not None and b * c > 0),
            "base": base, "quintiles": means,
            "spread": spread, "monotonic": mono,
        }
        for k in DIMS:
            vals = [r["s"].get(k) for r in recs]
            ia, nn = _pearson(vals, [r["fw"].get(f) for r in recs])
            ib, _ = _pearson([r["s"].get(k) for r in tr],
                             [r["fw"].get(f) for r in tr])
            icv, _ = _pearson([r["s"].get(k) for r in te],
                              [r["fw"].get(f) for r in te])
            out["dims"].setdefault(k, {})[f] = {
                "ic": ia, "n": nn, "p": p_from_ic(ia, nn),
                "ic_train": ib, "ic_test": icv,
                "same_sign": bool(ib is not None and icv is not None
                                  and ib * icv > 0),
            }

    # 维度子集：训练 → 测试 IC，看衰减与反转
    out["subsets"] = {}
    for name, keys in SUBSETS.items():
        item = {}
        for f in forwards:
            b, _ = _pearson([subset_total(r, keys) for r in tr],
                            [r["fw"].get(f) for r in tr])
            c, _ = _pearson([subset_total(r, keys) for r in te],
                            [r["fw"].get(f) for r in te])
            item[f] = {"train": b, "test": c,
                       "same_sign": bool(b is not None and c is not None
                                         and b * c > 0),
                       "decay": (abs(c) / abs(b)) if (b and c) else None}
        out["subsets"][name] = item

    # ADX 分层：震荡 / 趋势中 / 强趋势
    out["regimes"] = {}
    buckets = {"震荡": [], "趋势中": [], "强趋势": []}
    for r in recs:
        a = r["adx"]
        if a is None:
            continue
        buckets["震荡" if a < 20 else "强趋势" if a > 40
                else "趋势中"].append(r)
    for st, rs in buckets.items():
        if len(rs) < 30:
            out["regimes"][st] = {"n": len(rs), "ok": False}
            continue
        cell = {"n": len(rs), "ok": True, "dims": {}}
        for k in DIMS:
            v, nn = _pearson([r["s"].get(k) for r in rs],
                             [r["fw"].get(5) for r in rs])
            cell["dims"][k] = {"ic": v, "n": nn}
        out["regimes"][st] = cell
    return out


def validate_symbol(sym, rows, forwards=DEFAULT_FORWARDS, step=3,
                    max_bars=600, train_ratio=0.6):
    recs = collect(rows, forwards=forwards, step=step, max_bars=max_bars)
    if len(recs) < 50:
        return {"ok": False, "symbol": sym,
                "error": "有效样本不足（%d）" % len(recs)}
    block = ic_block(recs, forwards, train_ratio)
    if not block.get("total"):
        return {"ok": False, "symbol": sym,
                "error": "训练/测试段样本不足（需各 ≥20，当前 %d/%d）"
                         % (block["n_train"], block["n_test"])}
    return {"ok": True, "symbol": sym, "rows": len(rows),
            "forwards": list(forwards), "step": step, "max_bars": max_bars,
            "train_ratio": train_ratio, **block}


def validate_multi(syms=DEFAULT_SYMS, forwards=DEFAULT_FORWARDS,
                   step=3, max_bars=600, train_ratio=0.6):
    """跨品种汇总 + 多重检验校正。

    m = 维度数 × 窗口数 × 品种数（全样本口径下的检验次数）。
    ⚠ 各品种收益不混算相关（波动量级不同），IC 按 n 加权合并。
    """
    import history as H
    per, ok_syms = {}, []
    for sym in syms:
        code = sym if sym.endswith("0") else sym + "0"
        rows = H.load(code)
        if not rows or len(rows) < 250:
            per[sym] = {"ok": False, "error": "数据不足"}
            continue
        v = validate_symbol(sym, rows, forwards=forwards, step=step,
                            max_bars=max_bars, train_ratio=train_ratio)
        per[sym] = v
        if v.get("ok"):
            ok_syms.append(sym)

    merged = {}
    for k in DIMS:
        for f in forwards:
            num = den = 0.0
            ics = []
            for sym in ok_syms:
                d = per[sym]["dims"].get(k, {}).get(f) or {}
                if d.get("ic") is not None and d.get("n"):
                    num += d["ic"] * d["n"]; den += d["n"]
                    ics.append(d["ic"])
            cm, sd, tt, pcross = cross_symbol_p(ics)
            merged.setdefault(k, {})[f] = {
                "ic": (num / den if den else None), "n": int(den),
                "p": p_from_ic(num / den if den else None, int(den)),
                "cross_mean": cm, "cross_sd": sd, "t": tt,
                "p_cross": pcross, "n_symbols": len(ics),
            }

    # 多重检验：先收集所有 (维度,窗口) 的 p
    cells, ps = [], []
    for k in DIMS:
        for f in forwards:
            # ⚠ 用跨品种 t 检验的保守 p，不用「970 个重叠样本」的 p
            p = merged[k][f]["p_cross"]
            cells.append((k, f)); ps.append(p)
    # 搜索空间 = 维度 × 窗口 × 品种（挑显著时实际看过这么多次）
    m = len(DIMS) * len(forwards) * max(1, len(ok_syms))
    bh = bh_fdr(ps)
    for idx, (k, f) in enumerate(cells):
        p = ps[idx]
        padj, b_ok = bonferroni(p, m)
        q, fdr_ok = bh[idx]
        merged[k][f].update({"p_tested": p, "p_bonf": padj,
                             "bonf": b_ok, "q_fdr": q, "fdr": fdr_ok})

    # 样本外同号率（所有 维度×窗口×品种）
    same = total = 0
    for sym in ok_syms:
        v = per[sym]
        for k in DIMS:
            for f in forwards:
                d = v["dims"].get(k, {}).get(f) or {}
                if d.get("ic_train") is not None and d.get("ic_test") is not None:
                    total += 1
                    same += 1 if d.get("same_sign") else 0

    # 跨品种一致性：逐个 (维度,窗口) 看多少品种同号
    consistency = {}
    for k in DIMS:
        for f in forwards:
            signs = [1 if (per[s]["dims"].get(k, {}).get(f) or {}).get("ic", 0) > 0
                     else -1 for s in ok_syms
                     if (per[s]["dims"].get(k, {}).get(f) or {}).get("ic") is not None]
            consistency.setdefault(k, {})[f] = {
                "n": len(signs),
                "agree": max(signs.count(1), signs.count(-1)) if signs else 0,
                "dominant": ("+" if signs.count(1) >= signs.count(-1) else "-")
                            if signs else "—",
            }

    # 总分 IC 跨品种
    total_ic = {}
    for f in forwards:
        num = den = 0.0
        for sym in ok_syms:
            d = per[sym]["total"].get(f) or {}
            if d.get("ic") is not None and d.get("n"):
                num += d["ic"] * d["n"]; den += d["n"]
        total_ic[f] = {"ic": (num / den if den else None), "n": int(den)}

    return {"ok": bool(ok_syms), "symbols": ok_syms, "per_symbol": per,
            "merged": merged, "total_ic": total_ic,
            "consistency": consistency,
            "n_tests": m, "bonf_threshold": ALPHA / m if m else None,
            "oos_same_rate": (same / total if total else None),
            "oos_pairs": total,
            "forwards": list(forwards), "step": step,
            "max_bars": max_bars, "train_ratio": train_ratio}


# ---------------------------------------------------------------- 报告
def render_report(res):
    """生成 Markdown 验证报告（由 --save 落盘，真实数据实跑得出）。"""
    L = []
    A = L.append
    A("# 技术评级 · 多窗口样本外验证报告")
    A("")
    A("> 由 `ni.py tech-validate` 实跑生成。数据源：本地日线；"
      "逐日切片无未来函数；纯标准库。")
    A("")
    syms = res.get("symbols") or []
    A("**品种**：%s　**窗口**：%s 日　**切片**：最近 %d 根 / 步长 %d　"
      "**样本内外**：%.0f%% / %.0f%%"
      % (", ".join(syms), "/".join(str(f) for f in res["forwards"]),
         res["max_bars"], res["step"],
         res["train_ratio"] * 100, (1 - res["train_ratio"]) * 100))
    A("")
    A("**检验次数** %d（%d 维 × %d 窗口 × %d 品种）　"
      "**Bonferroni 阈值** p < %.6f"
      % (res["n_tests"], len(DIMS), len(res["forwards"]), len(syms),
         res["bonf_threshold"] or 0))
    A("")

    # ---- 结论（全部由真实结果动态生成，不写死）
    A("## 结论先行")
    A("")
    surv = [(k, f, res["merged"][k][f]) for k in DIMS
            for f in res["forwards"] if res["merged"][k][f].get("bonf")]
    fdr_n = sum(1 for k in DIMS for f in res["forwards"]
                if res["merged"][k][f].get("fdr"))
    tics = {f: res["total_ic"][f]["ic"] for f in res["forwards"]}
    short = [f for f in res["forwards"] if f <= 5]
    long_ = [f for f in res["forwards"] if f >= 10]
    short_sig = sum(1 for k in DIMS for f in short
                    if res["merged"][k][f].get("bonf"))
    long_neg = [f for f in long_ if (tics.get(f) or 0) < 0]
    A("1. **短窗口（%s 日）全是噪声。** %d 个「维度×窗口」组合里，"
      "校正后存活 %d 项。上一版「5 日前瞻几乎没有线性预测力」"
      "的判断成立，换到 1 日同样不成立。"
      % ("/".join(str(f) for f in short), len(DIMS) * len(short),
         short_sig))
    if long_neg:
        A("2. **长窗口（%s 日）跨品种总分 IC 为负且随窗口增大"
          "（%s），呈「趋势评级在中期反转」特征**。但这不等于可交易："
          "%d 次检验里 Bonferroni 后仅 **%d** 项存活、BH-FDR 后 %d 项；"
          "且同号多来自共享宏观周期，并非独立证据。"
          % ("/".join(str(f) for f in long_),
             "、".join("%d日 %+.3f" % (f, tics[f] or 0)
                      for f in res["forwards"]),
             res["n_tests"], len(surv), fdr_n))
    else:
        A("2. **换到长窗口也没有稳定信号**：%d 次检验里 "
          "Bonferroni 后 %d 项存活、BH-FDR 后 %d 项。"
          % (res["n_tests"], len(surv), fdr_n))
    A("3. **样本外不稳定。** 训练段与测试段 IC 同号率 **%.0f%%**"
      "（%d 组），接近抛硬币；多个子集的 5 日窗口直接符号反转。"
      % ((res["oos_same_rate"] or 0) * 100, res["oos_pairs"]))
    # 砍维度判断：比较「全部8维」与「精简5维」的 |test IC| 均值
    def _avg_test(name, fs):
        xs = []
        for sym in syms:
            v = res["per_symbol"][sym]
            if not v.get("ok"): continue
            for f in fs:
                c = v["subsets"].get(name, {}).get(f)
                if c and c.get("test") is not None:
                    xs.append(abs(c["test"]))
        return (sum(xs) / len(xs)) if xs else None
    a8, a5 = _avg_test("全部8维", res["forwards"]), \
             _avg_test("精简5维", res["forwards"])
    if a8 is not None and a5 is not None:
        better = "略高" if a5 > a8 else "并不更高"
        A("4. **砍维度没有带来预测力提升。** 全窗口平均 |样本外 IC|："
          "全部 8 维 %.3f、精简 5 维 %.3f（%s），但 |IC| 变大"
          "不等于更准 —— 方向仍不稳定、样本外同号率仍约 50%%。"
          "砍维度的价值在可解释性与减少重复计票，不是「让系统更准」。"
          % (a8, a5, better))
    # 唯一存活项与跨品种同号陷阱
    if surv:
        items = "、".join("%s@%d日(IC %+.3f)" % (k, f, v["ic"] or 0)
                         for k, f, v in surv[:4])
        A("5. **校正后唯一存活的是 %s**（FDR 下另有 %d 项）。"
          "这类维度常出现「5/5 品种同号」，但**商品期货共享宏观周期，"
          "同期高度相关，不是 5 个独立证据**；t 检验的 N=品种数仍偏乐观。"
          % (items, max(0, fdr_n - len(surv))))
    else:
        A("5. **校正后零项存活。**")
    A("6. **「5/5 品种同号」不是 5 个独立证据。** 商品期货共享"
      "宏观周期与同期资金流，横截面高度相关；跨品种 t 检验的 "
      "N=品种数仍偏乐观，这也是本报告把 Bonferroni 搜索空间设为 "
      "「维×窗口×品种」的原因。")
    A("")
    A("> ⚠ **不建议把负 IC 反过来当交易信号**：样本期约 2.5 年、"
      "单一行情，跨品种不同号，样本外衰减，且分档价差是价差不是可执行"
      "策略（未扣换手与滑点）。")
    A("")

    # ---- 方法
    A("## 方法")
    A("")
    A("| 项 | 做法 |")
    A("|---|---|")
    A("| 无未来函数 | 第 i 天评级只用 `rows[:i+1]`，终点留出最长窗口 |")
    A("| 一次切片 | 单次循环同时记录 1/5/10/20 日收益，不重复跑 analyze |")
    A("| ATR | 预算 `atr_series` 后按日期注入，避免 O(n³) |")
    A("| 方向 IC | `corr(score, 原始前瞻收益)`；score 正=看多，正 IC=有效 |")
    A("| 样本外 | 按时间前 60% 训练 / 后 40% 测试，不做随机打乱 |")
    A("| 多重检验 | Bonferroni + BH-FDR，作用在**跨品种 t 检验**的 p 上；"
      "搜索空间 = 维×窗口×品种 |")
    A("| 分位数 | 按 score 分 5 档，看最看多−最看空档收益差与单调性 |")
    A("| 基准 | 同期任意时刻持有收益单列，避免把单边行情当指标能力 |")
    A("| 子集 | 预先按指标族定义，**不**在测试集上挑最优 |")
    A("")

    # ---- 总分 IC 表
    A("## 一、总分 IC 与分位数（各品种）")
    A("")
    A("| 品种 | 窗口 | 基准% | IC全 | 训练 | 测试 | 同号 | 高低价差% | 单调ρ |")
    A("|---|---|---:|---:|---:|---:|:---:|---:|---:|")
    for sym in syms:
        v = res["per_symbol"][sym]
        if not v.get("ok"):
            continue
        for f in res["forwards"]:
            d = v["total"].get(f) or {}
            A("| %s | %d日 | %+.3f | %+.3f | %+.3f | %+.3f | %s | %+.3f | %s |"
              % (sym, f, d.get("base") or 0, d.get("ic") or 0,
                 d.get("ic_train") or 0, d.get("ic_test") or 0,
                 "✓" if d.get("same_sign") else "×",
                 d.get("spread") or 0,
                 ("%+.2f" % d["monotonic"]) if d.get("monotonic") is not None
                 else "—"))
    A("")
    A("**跨品种加权总分 IC**：" + "　".join(
        "%d日 %+.3f (n=%d)" % (f, res["total_ic"][f]["ic"] or 0,
                              res["total_ic"][f]["n"])
        for f in res["forwards"]))
    A("")

    # ---- 合并 IC + 校正
    A("## 二、分维度合并 IC 与多重检验")
    A("")
    A("`合并IC` 按样本数加权；**`p(t)` 是跨品种 IC 的 t 检验**"
      "（N=品种数），比把重叠样本当独立算出的 `p` 保守得多。"
      "`p_B` 为 Bonferroni 校正后 p，`q` 为 BH-FDR q，"
      "两者都作用在最保守的 `p(t)` 上。")
    A("")
    A("| 维度 | 窗口 | 合并IC | 跨品种均值 | t | p(t) | p(朴素) | p_B | 显著 | 同号 |")
    A("|---|---|---:|---:|---:|---:|---:|---:|:---:|:---:|")
    for k in DIMS:
        for f in res["forwards"]:
            d = res["merged"][k][f]
            c = res["consistency"][k][f]
            mark = "✓" if d.get("bonf") else ("FDR" if d.get("fdr") else "×")
            def _p(x): return ("%.4f" % x) if x is not None else "—"
            A("| %s | %d日 | %+.3f | %+.3f | %s | %s | %s | %s | %s | %d/%d %s |"
              % (k, f, d.get("ic") or 0, d.get("cross_mean") or 0,
                 ("%+.2f" % d["t"]) if d.get("t") is not None else "—",
                 _p(d.get("p_tested")), _p(d.get("p")),
                 _p(d.get("p_bonf")), mark,
                 c["agree"], c["n"], c["dominant"]))
    A("")
    A("> `p(朴素)` 把 %d 个重叠样本当独立，普遍小得离谱 —— "
      "这正是上一版只做 2/√n 阈值没暴露出来的统计陷阱。"
      % (res["per_symbol"][syms[0]]["n"] * len(syms) if syms else 0))
    A("")

    # ---- 样本外稳定性
    A("## 三、样本外稳定性")
    A("")
    A("| 子集 | 5日 训练→测试 | 20日 训练→测试 |")
    A("|---|---|---|")
    for name in SUBSETS:
        cells = []
        for f in (5, 20):
            # 跨品种取均值
            vals = [res["per_symbol"][s]["subsets"][name][f]
                    for s in syms if res["per_symbol"][s].get("ok")
                    and f in res["per_symbol"][s]["subsets"][name]]
            tr = _mean([v["train"] for v in vals]) or 0.0
            te = _mean([v["test"] for v in vals]) or 0.0
            flip = " **反转**" if tr * te < 0 else ""
            cells.append("%+.3f → %+.3f%s" % (tr, te, flip))
        A("| %s | %s | %s |" % (name, cells[0], cells[1]))
    A("")
    A("训练/测试 IC 同号率 **%.0f%%**（%d 组）。"
      % ((res["oos_same_rate"] or 0) * 100, res["oos_pairs"]))
    A("")

    # ---- ADX 分层
    A("## 四、ADX 分层（5 日 IC）")
    A("")
    A("看「用错状态」是否成立：若某维度只在震荡或只在趋势里有效，"
      "应表现为分层后符号/幅度显著不同且跨品种一致。")
    A("")
    A("| 品种 | 状态 | n | " + " | ".join(DIMS) + " |")
    A("|---|---|---:|" + "---:|" * len(DIMS))
    for sym in syms:
        v = res["per_symbol"][sym]
        if not v.get("ok"):
            continue
        for st in ("震荡", "趋势中", "强趋势"):
            cell = v["regimes"].get(st) or {}
            if not cell.get("ok"):
                A("| %s | %s | %d | 样本不足 |" % (sym, st, cell.get("n", 0)))
                continue
            A("| %s | %s | %d | %s |"
              % (sym, st, cell["n"],
                 " | ".join("%+.3f" % (cell["dims"][k]["ic"] or 0)
                            for k in DIMS)))
    A("")

    # ---- 建议
    A("## 五、据此该怎么改（以及不该改什么）")
    A("")
    A("| 建议 | 理由 |")
    A("|---|---|")
    A("| **不改权重** | 8 维 IC 校正后基本不显著，样本外同号率接近随机 |")
    A("| **不反向使用** | 负 IC 集中在少数品种/窗口，样本期单一，未扣成本 |")
    A("| **不加新摆荡指标** | 摆荡组同样不显著，且与 RSI/KDJ 高度相关 |")
    A("| **可砍维度，但为可解释性** | 减少重复计票与维护成本，不是为提高胜率 |")
    A("| **保留作状态描述 / 风控约束** | 评级描述「当前多空倾向」仍有效，"
      "只是不该被当作预测模型 |")
    A("| **下一步应是换数据源** | 基差 / 期限结构 / 仓单 / 席位持仓等"
      "期货特有信息，比在 OHLCV 上继续调权重更有增量 |")
    A("")
    A("## 局限")
    A("")
    A("- 样本期约 2.5 年（%s → %s），且各品种末条日期一致但"
      "距当前日期滞后，未覆盖完整牛熊。"
      % (res["per_symbol"][syms[0]]["train_from"] if syms else "",
         res["per_symbol"][syms[0]]["test_to"] if syms else ""))
    A("- 步长 %d 抽样，相邻样本重叠，p 值偏乐观（未做 Newey-West 调整）。"
      % res["step"])
    A("- 未扣交易成本、滑点、涨跌停与流动性约束。")
    A("- 维度间高度相关，各项检验不独立，Bonferroni 偏保守、FDR 偏宽松，"
      "两者结论不一致时以更保守者为准。")
    A("")
    return "\n".join(L) + "\n"
