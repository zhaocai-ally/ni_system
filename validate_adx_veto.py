#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
validate_adx_veto.py — ADX 状态判定加「均线排列一致性」否决项的事前验证

问题：ADX 11.5 判震荡，把 trend×0.55 / macd×0.60 降权；但八条均线
      完全空头排列。ADX 是平滑值，滞后于价格结构，可能把可靠的趋势票砍掉。

候选改动（B）：仅当 adx < 20 且均线同向排列时，
      **不对 trend/macd 降权**（恢复基础权重），其余完全照旧。

验证设计（配对、口径冻结、无未来函数）：
  - 逐日切片 rows[:i+1] 调 technicals.analyze，取 raw 维度分与 adx；
    A/B 共用同一批 raw 分，只差权重映射 → 配对比较，没有混杂因素。
  - 均线排列从同一切片算，绝不用 i 之后的 K 线。
  - 前瞻收益用 close[i+f]/close[i]-1。
  - 复用 tech_validate 的 _pearson / p_from_ic / bonferroni / cross_symbol_p。
  - 样本外 60/40 时序切分；对 Δ = total_B - total_A 做直接预测力检验。
  - 敏感性扫描：strict / loose / short5 三档对齐口径，排除「条件太苛刻」。
  - 结论驱动：只有 B 在样本外显著优于 A 才建议改，否则维持现状。

用法：
  python3 validate_adx_veto.py --save
  python3 validate_adx_veto.py --symbols NI,SS --bars 400 --step 3
"""
import argparse
import io
import json
import os
import sys

import technicals as T
import tech_validate as V
import history as H

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SYMS = ("NI", "SS", "CU", "RB", "C")
DEFAULT_FORWARDS = (1, 5, 10, 20)
MODES = ("strict", "loose", "short5")
LINE = "=" * 76
THIN = "-" * 76


def _num(x):
    try:
        v = float(x)
        return v if v == v and abs(v) != float("inf") else None
    except Exception:
        return None


def ma_alignment(closes, periods, mode="strict"):
    """均线同向程度。返回 +1(多头) / -1(空头) / 0(不整齐) / None(数据不足)。

    strict : 全部相邻对严格同向（8 线完全排列）
    loose  : 允许 1 处不整齐（≥ len-2 对同向）
    short5 : 只用最短的 5 条 MA 严格同向（MA_SHORT 口径）
    ⚠ 只用 closes 里已有的值（切片内 K 线），不看未来。
    """
    if mode == "short5":
        periods = T.MA_SHORT
    if len(closes) < max(periods):
        return None
    vals = []
    for p in periods:
        seg = closes[-p:]
        if len(seg) < p or any(_num(x) is None for x in seg):
            return None
        vals.append(sum(float(x) for x in seg) / p)
    pairs = len(vals) - 1
    ups = sum(1 for j in range(1, len(vals)) if vals[j - 1] > vals[j])
    dns = sum(1 for j in range(1, len(vals)) if vals[j - 1] < vals[j])
    need = pairs if mode in ("strict", "short5") else pairs - 1
    if ups >= need and ups >= dns:
        return +1
    if dns >= need and dns >= ups:
        return -1
    return 0


def veto_weights(adx, align):
    """B 方案权重：仅在 adx<20 且同向排列时取消 trend/macd 降权。"""
    w = T.adjust_weights(adx)
    if adx is not None and adx < 20 and align in (+1, -1):
        w["trend"] = T.WEIGHTS["trend"]
        w["macd"] = T.WEIGHTS["macd"]
        return w, True
    return w, False


def total_of(scores, w):
    num = den = 0.0
    for k, v in scores.items():
        if not v or v[0] is None:
            continue
        num += v[0] * w[k]
        den += w[k]
    return num / den if den > 0 else 0.0


def collect_symbol(sym, forwards, step, max_bars, mode):
    code = sym if sym.endswith("0") else sym + "0"
    path = os.path.join(HERE, "data", "history", code + ".csv")
    if not os.path.isfile(path):
        return None, "缺文件 " + path
    rows = H.load(code)
    if len(rows) < 220:
        return None, "样本不足 %d 根" % len(rows)

    n = len(rows)
    start = max(190, n - max_bars)
    end = n - max(forwards)
    atr_map = {d: v for d, v in H.atr_series(rows, 14)}
    periods = T.ma_periods("daily")
    closes_all = [_num(r.get("close")) for r in rows]

    fwd = {f: [((closes_all[i + f] - closes_all[i]) / closes_all[i])
               if (i + f < n and closes_all[i] and closes_all[i + f]) else None
               for i in range(n)] for f in forwards}

    recs = []
    for i in range(start, end, max(1, step)):
        try:
            r = T.analyze(rows[:i + 1],
                          atr_override=atr_map.get(rows[i]["date"]))
        except Exception:
            continue
        if not r or r.get("total") is None:
            continue
        adx = r.get("adx")
        align = ma_alignment(closes_all[:i + 1], periods, mode)
        wa = T.adjust_weights(adx)
        wb, hit = veto_weights(adx, align)
        recs.append({"date": rows[i]["date"],
                     "total_a": total_of(r["scores"], wa),
                     "total_b": total_of(r["scores"], wb),
                     "delta": total_of(r["scores"], wb) - total_of(r["scores"], wa),
                     "adx": adx, "align": align, "veto": hit,
                     "rets": {f: fwd[f][i] for f in forwards}})
    if len(recs) < 60:
        return None, "有效记录仅 %d 条" % len(recs)
    return {"symbol": sym, "rows": n, "recs": recs,
            "first": recs[0]["date"], "last": recs[-1]["date"],
            "veto_rate": sum(1 for x in recs if x["veto"]) / len(recs)}, None


def ic_pairs(recs, key, f):
    return V._pearson([x[key] for x in recs],
                      [x["rets"].get(f) for x in recs], min_n=20)


def eval_window(recs, f, train_ratio=0.6):
    cut = int(len(recs) * train_ratio)

    def one(sub):
        out = {}
        for k in ("total_a", "total_b", "delta"):
            ic, nn = ic_pairs(sub, k, f)
            neff = min(nn, max(20, int(len(sub) / f))) if nn else 20
            out[k] = {"ic": ic, "n": nn, "n_eff": neff,
                      "p": V.p_from_ic(ic, neff)}
        return out

    return {"full": one(recs), "train": one(recs[:cut]),
            "test": one(recs[cut:]), "cut": cut}


def run_mode(mode, syms, fwds, step, bars, train, verbose):
    data, errs = [], []
    for s in syms:
        d, e = collect_symbol(s, fwds, step, bars, mode)
        if d:
            data.append(d)
        else:
            errs.append((s, e))
    if not data:
        return {"mode": mode, "error": "无可用数据", "errors": errs}

    allres = {d["symbol"]: {f: eval_window(d["recs"], f, train)
                            for f in fwds} for d in data}
    if verbose:
        print(THIN)
        print("  【%s】各品种 ΔIC 明细" % mode)
        print("  品种 窗口  IC_A     IC_B     ΔIC    p(Δ)   训练Δ   测试Δ")
        for s in allres:
            for f in fwds:
                fu, tr, te = (allres[s][f]["full"],
                              allres[s][f]["train"]["delta"]["ic"],
                              allres[s][f]["test"]["delta"]["ic"])
                print("  %-4s %3d日 %+.4f  %+.4f  %+.4f  %.5f  %+.4f  %+.4f"
                      % (s, f, fu["total_a"]["ic"] or 0,
                         fu["total_b"]["ic"] or 0, fu["delta"]["ic"] or 0,
                         fu["delta"]["p"] or 1.0, tr or 0, te or 0))

    cross, surv = [], []
    m = len(fwds)
    for f in fwds:
        ics = [allres[s][f]["full"]["delta"]["ic"] for s in allres
               if allres[s][f]["full"]["delta"]["ic"] is not None]
        cp = V.cross_symbol_p(ics)
        t_p = cp[3] if isinstance(cp, tuple) else cp  # (mean, sd, t, p)
        padj, ok = V.bonferroni(t_p, m) if t_p is not None else (None, False)
        if ok:
            surv.append(f)
        cross.append({"f": f, "ics": ics, "mean": cp[0] if cp else None,
                      "p": t_p, "p_bonf": padj, "significant": ok})

    signs = []
    for s in allres:
        for f in fwds:
            ev = allres[s][f]
            tr, te = ev["train"]["delta"]["ic"], ev["test"]["delta"]["ic"]
            if tr is not None and te is not None:
                signs.append((tr >= 0) == (te >= 0))
    oos = sum(signs) / len(signs) if signs else 0.0
    vrates = {d["symbol"]: d["veto_rate"] for d in data}
    power = min(vrates.values()) > 0.05
    verdict = "建议改动" if (surv and oos >= 0.75 and power) else "维持现状（不改）"
    return {"mode": mode, "cross": cross, "survived": surv,
            "oos_rate": oos, "veto_rates": vrates, "power_ok": power,
            "verdict": verdict, "detail": allres, "errors": errs,
            "first": data[0]["first"], "last": data[0]["last"],
            "n_recs": len(data[0]["recs"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default=",".join(DEFAULT_SYMS))
    ap.add_argument("--forwards", default=",".join(str(x) for x in DEFAULT_FORWARDS))
    ap.add_argument("--bars", type=int, default=600)
    ap.add_argument("--step", type=int, default=3)
    ap.add_argument("--train", type=float, default=0.6)
    ap.add_argument("--mode", default="strict", choices=MODES)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--save", action="store_true")
    a = ap.parse_args()

    syms = [x.strip().upper() for x in a.symbols.split(",") if x.strip()]
    fwds = tuple(int(x) for x in a.forwards.split(",") if x.strip())
    m = len(fwds)
    bonf = V.ALPHA / m

    print(LINE)
    print("  ADX 均线排列否决项 · 事前验证（配对设计，不改 technicals.py）")
    print(THIN)
    print("  A = 现有调权（ADX<20 时 trend×0.55 / macd×0.60）")
    print("  B = ADX<20 且均线同向排列时，取消 trend/macd 降权")
    print("  Δ = total_B − total_A（被否决掉的那部分信号）")
    print("  Bonferroni p<%.5f（%d 窗口）  p 按 max(20, n/f) 折算" % (bonf, m))
    print(THIN)

    results = {}
    for mode in MODES:
        r = run_mode(mode, syms, fwds, a.step, a.bars, a.train, a.verbose)
        results[mode] = r
        if "error" in r:
            print("  %-8s 失败：%s" % (mode, r["error"]))
            continue
        print("  %-8s 触发率 %s  最小 %.1f%%  "
              "校正存活 %s  样本外同号 %.1f%%  → %s"
              % (mode,
                 "/".join("%.1f%%" % (v * 100) for v in r["veto_rates"].values()),
                 min(r["veto_rates"].values()) * 100,
                 r["survived"] or "无", r["oos_rate"] * 100,
                 r["verdict"]))

    main_r = results[a.mode]
    if "error" in main_r:
        return 2
    print(THIN)
    print("  主口径【%s】跨品种 ΔIC 的 t 检验（N=品种数，非重叠样本数）" % a.mode)
    for d in main_r["cross"]:
        print("  %3d日 ΔIC均值=%s  p(t)=%s  p(校正)=%s  %s"
              % (d["f"], "%+.4f" % d["mean"] if d["mean"] is not None else "—",
                 "%.5f" % d["p"] if d["p"] is not None else "—",
                 "%.5f" % d["p_bonf"] if d["p_bonf"] is not None else "—",
                 "✓存活" if d["significant"] else "×"))
    print(THIN)
    print("  样本外 Δ 同号率  %.1f%%（随机 50%%，门槛 75%%）"
          % (main_r["oos_rate"] * 100))
    print("  最小否决触发率  %.1f%%（<5%% 则检验无功效）"
          % (min(main_r["veto_rates"].values()) * 100))
    print("  校正后存活窗口  %s" % (main_r["survived"] or "无"))
    print("  【结论】%s" % main_r["verdict"])
    if main_r["verdict"] == "维持现状（不改）":
        print("  → ADX 降权虽有滞后之嫌，但「取消降权」在样本外未证明有增量；")
        print("    按既定铁律，不显著就不改权重，technicals.py 保持原样。")
    print(LINE)

    if a.save:
        out = {"ok": True, "symbols": syms, "forwards": list(fwds),
               "bonf_threshold": bonf, "main_mode": a.mode,
               "modes": {k: {kk: vv for kk, vv in v.items()
                             if kk != "detail"} for k, v in results.items()},
               "errors": main_r["errors"],
               "limitation": ("沙盒工程副本数据截止约 2026-10；用户本机日线"
                              "已到 2026-12-11。方法学结论不依赖最近两个月，"
                              "精确数值以本机复跑为准。")}
        rp = os.path.join(HERE, "data", "fund", "adx_veto_validate.json")
        os.makedirs(os.path.dirname(rp), exist_ok=True)
        io.open(rp, "w", encoding="utf-8").write(
            json.dumps(out, ensure_ascii=False, indent=2))
        mp = os.path.join(HERE, "data", "fund", "adx_veto_validate.md")
        io.open(mp, "w", encoding="utf-8").write(render_md(out, main_r))
        print("  报告 → %s" % os.path.relpath(mp, HERE))
    return 0


def render_md(out, main_r):
    fwds = out["forwards"]
    L = ["# ADX 均线排列否决项 · 事前验证", "", "## 设计", "",
         "- **配对**：A/B 共用同一批 `analyze()` 的 raw 维度分，"
         "只差权重映射，无混杂因素。",
         "- **无未来函数**：逐日 `rows[:i+1]` 切片；均线排列与前瞻收益"
         "均只用真实 K 线。",
         "- **口径冻结**：`technicals.py` 未改；否决逻辑在验证脚本内实现。",
         "- **多重检验**：%d 窗口 Bonferroni p<%.5f；p 按 "
         "`max(20, n/f)` 折算有效独立样本。" % (len(fwds),
                                            out["bonf_threshold"]),
         "- **样本外**：60/40 时序切分，ΔIC 训练/测试同号率。",
         "- **敏感性扫描**：strict(8线严格) / loose(允许1处不整齐) / "
         "short5(仅5条短均线) 三档，排除「条件太苛刻」的解释。", "",
         "## 三档对照", "",
         "| 口径 | 最小触发率 | 校正存活 | 样本外同号率 | 检验功效 | 结论 |",
         "|---|---:|---|---:|:---:|---|"]
    for k in MODES:
        r = out["modes"].get(k, {})
        if "error" in r:
            continue
        L.append("| %s | %.1f%% | %s | %.1f%% | %s | **%s** |"
                 % (k, min(r["veto_rates"].values()) * 100,
                    ",".join(str(x) + "日" for x in r["survived"]) or "无",
                    r["oos_rate"] * 100,
                    "有" if r["power_ok"] else "不足", r["verdict"]))
    L += ["", "## 主口径跨品种 ΔIC 的 t 检验", "",
          "> 某品种若从未触发否决，Δ 恒为 0（方差为 0），Pearson 无定义，"
          "不参与该窗口的 t 检验；因此每行品种数可能少于 5。",
          "",
          "| 窗口 | 各品种 ΔIC | p(t) | p(校正) | 显著 |",
          "|---|---|---:|---:|:---:|"]
    for d in main_r["cross"]:
        L.append("| %d日 | %s | %s | %s | %s |"
                 % (d["f"], ", ".join("%+.4f" % x for x in d["ics"]),
                    ("%.5f" % d["p"]) if d["p"] is not None else "—",
                    ("%.5f" % d["p_bonf"]) if d["p_bonf"] is not None else "—",
                    "✓" if d["significant"] else "×"))
    L += ["", "## 结论", "",
          "- 校正后存活窗口：**%s**"
          % (",".join(str(x) + "日" for x in main_r["survived"]) or "无"),
          "- 样本外 ΔIC 同号率：**%.1f%%**（随机 50%%）"
          % (main_r["oos_rate"] * 100),
          "- **%s**" % main_r["verdict"], "",
          "> %s" % out["limitation"], ""]
    return "\n".join(L)


if __name__ == "__main__":
    sys.exit(main())
