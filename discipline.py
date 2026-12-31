# -*- coding: utf-8 -*-
"""
discipline.py —— 交易纪律与行为层分析

工具已经够多（67 个命令），真正缺的是"管住手"的规则层。
本模块把 26 笔真实交易里挖出的结构性漏洞量化出来，并给出可执行闸门：

  1. 处置效应      disposition()     —— 赚小钱亏大钱
  2. 风格归因      style_breakdown() —— trend 是否该禁用
  3. 成本燃烧      cost_burn()       —— 频率是否过高
  4. 方向偏好      side_bias()       —— 做多是否白干
  5. 反事实        counterfactual()  —— 执行到位值多少钱
  6. 资金曲线      equity_curve()    —— 失血形状
  7. 频率预算      freq_budget()
  8. trend 门禁    trend_gate()
  9. 品种适配      fit_report()
  10. 能力路径     roadmap()
  11. 策略退化     decay_check()
  12. 分批计划     scale_plan()

全部只读，不改任何既有数据文件。
"""
import os
import json
import math
from datetime import datetime

import engine as E
import universe as U

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "data", "config.json")

LINE = "=" * 76
THIN = "-" * 76


# ---------------------------------------------------------------- 工具
def _parse(s):
    """时间解析：支持多种格式，失败返回 None"""
    if not s:
        return None
    s = str(s).strip()
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
              "%Y/%m/%d %H:%M", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, f)
        except Exception:
            continue
    return None


def hold_hours(tr):
    """
    持有小时数。

    ⚠ 修正：旧代码在缺 opened_at 时返回 0，导致实盘 5.2 小时的单子
      被误分进"<1h"分组，污染了所有按持有时间的统计。
    现在：缺任一时间戳返回 None（未知），调用方必须区分 0 和 None。
    """
    o = _parse(tr.get("opened_at") or tr.get("opened"))
    c = _parse(tr.get("time") or tr.get("closed_at"))
    if not o or not c:
        return None
    h = (c - o).total_seconds() / 3600.0
    if h < 0:
        return None
    return h


def _std(xs):
    xs = [x for x in xs if x is not None]
    if len(xs) < 2:
        return 0.0
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def _fee_of(tr, fee_rate=None):
    """双边手续费（元）= 开仓段 + 平仓段。

    ⚠ 重大修正（2026-10-17）：原实现是纯比例制
      「（开仓价+平仓价）× 乘数 × 手数 × fee_rate」，
      对**固定制品种**会严重高估。

      沪镍实测（国泰君安 2026-09-29 结算单，见 engine.FEE_PER_LOT_BY_SYM）：
        开仓 3.3 元/手、平仓 3.3 元/手 → 双边 6.6 元，与 trades.json 记录吻合。
      原比例制按 129,390 × 0.0001 × 2 ≈ 25.9 元 → **高估约 3.9 倍**。

      因此改为调用 E.fee_per_side（固定制优先，未实测品种回退比例制）。
    """
    sym = tr.get("symbol", "")
    sp = U.ALL.get(sym, {})
    mult = sp.get("mult", 1)
    qty = abs(tr.get("qty", 1) or 1)
    try:
        pe = float(tr.get("entry", 0) or 0)
        px = float(tr.get("exit", 0) or 0)
    except (TypeError, ValueError):
        pe = px = 0.0
    try:
        f_open = E.fee_per_side(sp, pe, qty)
        f_close = E.fee_per_side(sp, px, qty)
    except Exception:
        f_open = f_close = None
    if f_open or f_close:
        return float(f_open or 0.0) + float(f_close or 0.0)
    # 回退：合计名义 × 费率（旧行为，仅在两价格都取不到时发生）
    fr = fee_rate if fee_rate is not None else E.FEE_RATE
    return (pe + px) * mult * qty * fr


def fee_breakdown(trades, fee_rate=None):
    """
    手续费双口径：记录值 vs 理论重算值。

    ⚠ 2026-10-17 修正：此前「重算得 669 元、与记录 158 元差 4.2 倍」的
      冲突警报是**本系统的 bug 制造的假警报** —— 重算走的是纯比例制，
      而沪镍是 3.3 元/手的固定制品种。修正后两口径应当吻合，
      差异过大才说明账本真的有问题。

      口径：有记录用记录、缺失按固定制补估。两个口径都返回，
      差异超 2 倍时由调用方显式警告（此时才是真该去核对账单）。
    """
    rec = est = 0.0
    n_rec = n_miss = 0
    for t in trades or []:
        f = 0.0
        try:
            f = float(t.get("fee") or 0)
        except (TypeError, ValueError):
            f = 0.0
        if f > 0:
            rec += f
            n_rec += 1
        else:
            est += _fee_of(t, fee_rate)
            n_miss += 1
    full_est = sum(_fee_of(t, fee_rate) for t in (trades or []))
    return {
        "recorded": rec, "estimated": est,
        "total": rec + est,
        "n_recorded": n_rec, "n_missing": n_miss,
        # 对照口径：全部按理论值重算
        "full_estimated": full_est,
        "ratio": (full_est / (rec + est)) if (rec + est) > 0 else None,
    }


def fee_audit(trades):
    """逐笔手续费核对清单（拿去跟券商结算单对账用）。

    每笔给出：记录值 / 理论值（固定制优先）/ 差额 / 是否当日开平
    / 该笔收费模式（lot 固定 或 rate 比例）。

    返回 (rows, summary)。rows 每项为 dict。
    """
    rows = []
    tot_rec = tot_theo = 0.0
    n_diff = 0
    for i, t in enumerate(trades or [], 1):
        sym = (t.get("symbol") or "").upper()
        sp = U.ALL.get(sym, {})
        qty = abs(t.get("qty", 1) or 1)
        try:
            pe = float(t.get("entry", 0) or 0)
            px = float(t.get("exit", 0) or 0)
        except (TypeError, ValueError):
            pe = px = 0.0
        try:
            f_open = float(E.fee_per_side(sp, pe, qty))
            f_close = float(E.fee_per_side(sp, px, qty))
        except Exception:
            f_open = f_close = 0.0
        theo = f_open + f_close
        try:
            rec = float(t.get("fee") or 0)
        except (TypeError, ValueError):
            rec = 0.0
        o = (t.get("opened_at") or t.get("time") or "")[:10]
        c = (t.get("time") or "")[:10]
        same = bool(o and c and o == c)
        diff = rec - theo
        if theo > 0 and abs(diff) > max(0.5, abs(theo) * 0.15):
            n_diff += 1
        tot_rec += rec
        tot_theo += theo
        rows.append({
            "n": i, "date": c or "?", "sym": sym,
            "contract": t.get("contract") or "",
            "qty": qty, "entry": pe, "exit": px,
            "fee_open": f_open, "fee_close": f_close,
            "theo": theo, "rec": rec, "diff": diff,
            "same_day": same, "mode": E.fee_mode(sym),
            "no_rec": rec <= 0,
        })
    summary = {
        "n": len(rows), "recorded": tot_rec, "theoretical": tot_theo,
        "gap": tot_rec - tot_theo, "n_diff": n_diff,
        "n_no_rec": sum(1 for r in rows if r["no_rec"]),
        "n_same_day": sum(1 for r in rows if r["same_day"]),
        "modes": sorted({r["mode"] for r in rows}),
    }
    return rows, summary


def load_ctx():
    """一次性取齐交易、配置、权益"""
    tr = E.load_trades()
    cfg = E.load_config()
    eq = cfg.get("equity") or E.DEFAULT_EQUITY
    init = cfg.get("initial_capital") or cfg.get("equity_base") or eq
    fr = cfg.get("fee_rate", 0.0001)
    return tr, cfg, float(eq), float(init), float(fr)


def _flows(cfg):
    """出入金流水（cash 模块存的）

    ⚠ v2.20.7：旧实现用 importlib 再导入一次 ni 去找 _load_cash_flows，
      但 ni.py 里根本没有这个函数；且从 ni.py 作为 __main__ 调用时，
      会把整个主模块再执行一遍。改为直接读
      engine.load_cash_flows()，与 net_cash_flow() 完全同源。
    """
    try:
        v = E.load_cash_flows()
        if isinstance(v, list) and v:
            return v
    except Exception:
        pass
    v = (cfg or {}).get("cash_flows") or []
    return v if isinstance(v, list) else []


# ------------------------------------------------- 1. 处置效应
def disposition(trades):
    """
    处置效应：急于兑现利润、拒绝兑现亏损。

    判据：亏损端的离散度显著高于盈利端 → 盈利被机械截断、亏损自由放任。
    """
    wins = [t["pnl"] for t in trades if t.get("pnl", 0) > 0]
    loss = [t["pnl"] for t in trades if t.get("pnl", 0) < 0]
    r = {"n_win": len(wins), "n_loss": len(loss)}
    if not wins or not loss:
        r["ok"] = False
        return r

    sw, sl = _std(wins), _std(loss)
    mw, ml = sum(wins) / len(wins), sum(loss) / len(loss)
    rng_w, rng_l = max(wins) - min(wins), max(loss) - min(loss)

    # 盈利集中度：落在 [min, min+20%极差] 区间的比例
    band = min(wins) + rng_w * 0.25
    clustered = sum(1 for x in wins if x <= band)

    # 持有时间差异（用修正后的 hold_hours，且只用已知样本）
    hw = [hold_hours(t) for t in trades if t.get("pnl", 0) > 0]
    hl = [hold_hours(t) for t in trades if t.get("pnl", 0) < 0]
    hw = [x for x in hw if x is not None]
    hl = [x for x in hl if x is not None]

    ratio = (sl / sw) if sw > 0 else float("inf")
    r.update({
        "ok": True,
        "win_mean": mw, "loss_mean": ml,
        "win_std": sw, "loss_std": sl,
        "win_range": rng_w, "loss_range": rng_l,
        "dispersion_ratio": ratio,
        "win_clustered": clustered,
        "win_cluster_pct": clustered / len(wins),
        "hold_win": (sum(hw) / len(hw)) if hw else None,
        "hold_loss": (sum(hl) / len(hl)) if hl else None,
        "n_hold_unknown": sum(1 for t in trades if hold_hours(t) is None),
    })
    # 判定：离散比 >2 即显著；>3 为严重
    r["level"] = "严重" if ratio >= 3 else ("显著" if ratio >= 2 else "轻微")
    r["verdict"] = (
        "亏损端波动是盈利端的 %.1f 倍 —— 盈利被机械止盈截断（%.0f%% 挤在 %.0f 元以内），"
        "亏损自由放任（最大 %.0f 元）"
        % (ratio, r["win_cluster_pct"] * 100, band, min(loss))
    )
    return r


# ------------------------------------------------- 2. 风格归因
def style_breakdown(trades):
    """按风格归因：找出抽走利润的元凶风格"""
    g = {}
    for t in trades:
        k = t.get("style") or "unknown"
        d = g.setdefault(k, {"n": 0, "pnl": 0.0, "wins": 0, "hours": []})
        d["n"] += 1
        p = t.get("pnl", 0) or 0
        d["pnl"] += p
        if p > 0:
            d["wins"] += 1
        h = hold_hours(t)
        if h is not None:
            d["hours"].append(h)
    for k, d in g.items():
        d["avg"] = d["pnl"] / d["n"] if d["n"] else 0
        d["win_rate"] = d["wins"] / d["n"] if d["n"] else 0
        d["avg_hours"] = (sum(d["hours"]) / len(d["hours"])) if d["hours"] else None
        d.pop("hours", None)
    total = sum(d["pnl"] for d in g.values())
    # 反事实：剔除某风格后的表现
    for k, d in g.items():
        d["ex_pnl"] = total - d["pnl"]
    return {"groups": g, "total": total}


# ------------------------------------------------- 3. 成本燃烧
def cost_burn(trades, fee_rate, equity):
    """年化成本占本金比例 —— 频率是否过高"""
    if not trades:
        return {"ok": False}
    fees = [_fee_of(t, fee_rate) for t in trades]
    tot = sum(fees)
    ts = [_parse(t.get("time")) for t in trades]
    ts = [x for x in ts if x]
    if len(ts) < 2:
        return {"ok": False}
    span_days = max((max(ts) - min(ts)).days, 1)
    per_month = tot / span_days * 30.44
    per_year = tot / span_days * 365.0
    n_month = len(trades) / span_days * 30.44
    gross = sum(t.get("pnl", 0) or 0 for t in trades)
    r = {
        "ok": True, "n": len(trades), "span_days": span_days,
        "total_fee": tot, "per_month": per_month, "per_year": per_year,
        "n_per_month": n_month,
        "month_pct": per_month / equity if equity else 0,
        "year_pct": per_year / equity if equity else 0,
        "gross": gross,
        "fee_to_gross": (tot / gross) if gross > 0 else float("inf"),
    }
    # ⚠ 年化是外推值：样本期不足一年时不可靠，必须标注。
    #   真正硬的数字是 fee_to_gross（手续费吃掉毛利的比例），不依赖外推。
    r["span_reliable"] = span_days >= 180
    r["verdict"] = ("年成本 %.0f 元 = 本金的 %.1f%%%s"
                    % (per_year, r["year_pct"] * 100,
                       "" if r["span_reliable"] else "（样本仅 %d 天，年化为外推值）" % span_days))
    r["level"] = "警戒" if r["year_pct"] >= 0.30 else (
        "偏高" if r["year_pct"] >= 0.10 else "正常")
    # 不依赖外推的核心判据
    r["fee_bite"] = r["fee_to_gross"]
    r["bite_level"] = ("严重" if r["fee_to_gross"] >= 0.4 else
                       ("偏高" if r["fee_to_gross"] >= 0.2 else "正常"))
    # 每笔期望
    r["expect_per_trade"] = gross / len(trades)
    return r


# ------------------------------------------------- 4. 方向偏好
def side_bias(trades):
    g = {}
    for t in trades:
        k = t.get("side") or "unknown"
        d = g.setdefault(k, {"n": 0, "pnl": 0.0, "wins": 0})
        d["n"] += 1
        p = t.get("pnl", 0) or 0
        d["pnl"] += p
        if p > 0:
            d["wins"] += 1
    for k, d in g.items():
        d["avg"] = d["pnl"] / d["n"] if d["n"] else 0
        d["win_rate"] = d["wins"] / d["n"] if d["n"] else 0
    total = sum(d["n"] for d in g.values())
    for d in g.values():
        d["share"] = d["n"] / total if total else 0
    # 最近 N 笔的方向贡献（用于实时提醒）
    recent = trades[-8:]
    rg = {}
    for t in recent:
        k = t.get("side") or "unknown"
        rg[k] = rg.get(k, 0) + (t.get("pnl", 0) or 0)
    return {"groups": g, "recent8": rg, "total": total}


# ------------------------------------------------- 5. 反事实
def counterfactual(trades, cap=1000.0):
    """如果每笔亏损都严控在 cap 以内，能多赚多少"""
    real = sum(t.get("pnl", 0) or 0 for t in trades)
    capped = sum(max(t.get("pnl", 0) or 0, -abs(cap)) for t in trades)
    # 情景2：盈利端让利润奔跑（均值提到 target）
    wins = [t["pnl"] for t in trades if t.get("pnl", 0) > 0]
    mw = (sum(wins) / len(wins)) if wins else 0
    scen = []
    # ⚠ 正确模拟"让利润奔跑"：把盈利端整体按比例放大到均值=tgt，
    #   而不是 min(pnl,tgt) —— 后者会把大盈利砍小，算出来反而更差。
    for tgt in (600, 800, 1000):
        sc = (tgt / mw) if mw > 0 else 1.0
        v = sum((t.get("pnl", 0) or 0) * sc if t.get("pnl", 0) > 0
                else max(t.get("pnl", 0) or 0, -abs(cap))
                for t in trades)
        scen.append({"target": tgt, "pnl": v, "scale": sc})
    return {
        "real": real, "capped": capped, "capped_gain": capped - real,
        "cap": cap, "win_mean": mw, "scenarios": scen,
    }


# ------------------------------------------------- 6. 资金曲线
def equity_curve(trades, initial, flows=None):
    """逐笔资金曲线（含出入金并入）

    ⚠ v2.20.7 修复三处（有出入金流水时才会暴露）：
      ① 旧代码用下标取 tag 在 points 里查「已并入的流水」，但 points 里
        从来没有 tag 键 → 交易 ≥2 笔时直接 KeyError: 'tag'（curve 命令崩溃）。
      ② 即使补上 tag，下标取的 date 是 "YYYY-MM-DD" 字符串、fd 是 datetime，
        两者恒不相等，去重永远失效 → 同一笔出入金被每笔交易重复累加。
      ③ 出金按正数累加（应减），且晚于最后一笔交易的流水完全不并入。

    现在用 applied 索引集合去重，符号口径与 engine.net_cash_flow() 一致：
    action=withdraw 记负，其余记正；金额一律先取绝对值再定方向。
    """
    flows = flows or []
    fl = []                         # (idx, datetime, signed_amount)
    skipped = 0
    for i, f in enumerate(flows):
        if not isinstance(f, dict):
            skipped += 1
            continue
        d = _parse(f.get("date"))
        if d is None:
            skipped += 1
            continue
        try:
            amt = float(f.get("amount", 0) or 0)
        except (TypeError, ValueError):
            skipped += 1
            continue
        act = str(f.get("action") or f.get("type") or "").lower()
        if act.startswith("w") or act in ("out", "withdrawal", "withdraw"):
            amt = -abs(amt)
        else:
            amt = abs(amt)
        fl.append((i, d, amt))
    fl.sort(key=lambda x: (x[1], x[0]))

    rows = []
    for t in trades or []:
        if not isinstance(t, dict):
            continue
        d = _parse(t.get("time"))
        if d is None:
            continue
        rows.append((d, t))
    rows.sort(key=lambda x: x[0])

    cur = float(initial)
    peak = cur
    mdd = 0.0
    out = []
    applied = set()

    def _apply(upto):
        """并入所有 <= upto 且尚未并入的流水，返回本次并入净额"""
        nonlocal cur, peak
        total = 0.0
        for i, fd, amt in fl:
            if i not in applied and fd <= upto:
                applied.add(i)
                cur += amt
                total += amt
        if total:
            peak = max(peak, cur)
        return total

    def _point(d, pnl, sym, style):
        nonlocal peak, mdd
        peak = max(peak, cur)
        dd = (cur - peak) / peak if peak else 0
        mdd = min(mdd, dd)
        out.append({
            "date": d.strftime("%Y-%m-%d"),
            "pnl": float(pnl),
            "equity": cur, "peak": peak, "dd": dd, "mdd": mdd,
            "sym": sym, "style": style,
        })

    for d, t in rows:
        _apply(d)
        try:
            pnl = float(t.get("pnl", 0) or 0)
        except (TypeError, ValueError):
            pnl = 0.0
        cur += pnl
        _point(d, pnl, t.get("symbol"), t.get("style"))

    # 晚于最后一笔交易的出入金也要并入；补一个 pnl=0 的点，
    # 保证「曲线末点权益 == final」，跟顶部汇总不打架。
    if fl:
        last_fd = max(fd for _, fd, _ in fl)
        if _apply(last_fd) and out:
            _point(last_fd, 0.0, None, "flow")

    net_flow = round(sum(amt for _, _, amt in fl), 2)
    return {"points": out, "final": cur, "mdd": mdd,
            "peak": peak, "initial": float(initial),
            "n_trades": len(rows), "n_flows": len(fl),
            "net_flow": net_flow, "n_flows_skipped": skipped}


def curve_chart(points, width=64, height=14):
    """ASCII 资金曲线（手机端也能看）"""
    if len(points) < 2:
        return ["  样本不足，无法绘制曲线"]
    ys = [p["equity"] for p in points]
    lo, hi = min(ys), max(ys)
    if hi - lo < 1e-9:
        hi = lo + 1
    n = len(points)
    grid = [[" "] * width for _ in range(height)]
    for i in range(width):
        idx = int(i / (width - 1) * (n - 1))
        v = points[idx]["equity"]
        row = height - 1 - int((v - lo) / (hi - lo) * (height - 1))
        row = max(0, min(height - 1, row))
        grid[row][i] = "·" if grid[row][i] == " " else "#"
    # 起始基准线
    base = float(points[0].get("equity", 0))
    lines = []
    for r in range(height):
        v = hi - (hi - lo) * r / (height - 1)
        mark = " " if abs(v - base) > (hi - lo) / height else "-"
        lines.append("  %9.0f |%s" % (v, "".join(grid[r]) + mark))
    lines.append("  " + " " * 10 + "+" + "-" * width)
    lines.append("  %9s %s" % ("", points[0]["date"]))
    lines.append(("  %9s %s" % ("", points[-1]["date"])).rjust(width + 11))
    return lines


# ------------------------------------------------- 7. 频率预算
def freq_budget(trades, cfg, equity):
    """月度笔数上限 + 成本预算"""
    # ⚠ 不能用 `cfg.get(...) or 12`：cap=0（本月禁止开仓）会被 0 的假值
    #   静默回退成 12，等于闸门失效。必须显式判 None。
    _cap_raw = cfg.get("freq_cap_month")
    cap = 12 if _cap_raw is None else int(_cap_raw)
    fee_rate = cfg.get("fee_rate", 0.0001)
    now = datetime.now()
    mon = {}
    for t in trades:
        d = _parse(t.get("time"))
        if d is None:
            continue
        k = d.strftime("%Y-%m")
        m = mon.setdefault(k, {"n": 0, "fee": 0.0, "pnl": 0.0})
        m["n"] += 1
        m["fee"] += _fee_of(t, fee_rate)
        m["pnl"] += t.get("pnl", 0) or 0
    cur_k = now.strftime("%Y-%m")
    cur = mon.get(cur_k, {"n": 0, "fee": 0.0, "pnl": 0.0})
    avg_fee = (sum(m["fee"] for m in mon.values()) / len(mon)) if mon else 0
    r = {
        "months": mon, "cur_month": cur_k, "cur_n": cur["n"],
        "cap": cap, "left": max(0, cap - cur["n"]),
        "cur_fee": cur["fee"], "avg_month_fee": avg_fee,
        "over": cur["n"] >= cap,
    }
    # 建议上限：让年成本 < 本金 10%
    if avg_fee > 0:
        r["suggest_cap"] = max(1, int(equity * 0.10 / 12 / avg_fee
                                      * (cur["n"] or 1) / max(cur["n"], 1)
                                      * (cur["n"] or 1)))
        # 更直接：按每笔均费推
        per = avg_fee / max(1, (sum(m["n"] for m in mon.values()) / len(mon))) if mon else 0
        if per > 0:
            r["suggest_cap"] = max(1, int(equity * 0.10 / 12 / per))
    else:
        r["suggest_cap"] = cap
    return r


# ------------------------------------------------- 8. trend 门禁
def trend_gate(cfg, trades):
    """
    trend 风格是否该禁用。

    依据：trend 2 笔亏 5813，占净利润 3.85 倍；且造成整月零开仓。
    """
    sb = style_breakdown(trades)
    g = sb["groups"].get("trend")
    r = {"enabled": True, "has": bool(g)}
    if not g:
        r["reason"] = "没有 trend 交易记录"
        return r
    total = sb["total"]
    r.update({
        "n": g["n"], "pnl": g["pnl"], "avg": g["avg"],
        "win_rate": g["win_rate"], "total": total,
    })
    # 判决：trend 净亏 且 |亏损| > 净利润 30%
    if g["pnl"] < 0 and abs(g["pnl"]) > abs(total) * 0.3:
        r["enabled"] = False
        r["reason"] = ("trend %d 笔合计 %.0f 元，抽走净利润的 %.2f 倍"
                       % (g["n"], g["pnl"], abs(g["pnl"]) / total if total else 0))
        r["ex_without"] = total - g["pnl"]
    elif g["pnl"] < 0:
        r["reason"] = "trend 净亏但占比未达禁阈值，建议限额"
        r["enabled"] = "limited"
    else:
        r["reason"] = "trend 盈利，维持开放"
    # 用户手动覆盖
    ov = cfg.get("trend_override")
    if ov in ("on", "off", "limited"):
        r["override"] = ov
        r["enabled"] = True if ov == "on" else (
            False if ov == "off" else "limited")
    return r


# ------------------------------------------------- 9. 品种适配
def _firm_rate(sym):
    """
    公司实收保证金费率（交易所底价 + 加收）。

    ⚠ 全项目统一入口：fit / scan / plan / card / alloc 都必须用这个，
      不能用 U.ALL[sym]['exch_margin']（交易所底价）。
      实测 NI：底价 12% → 13,799 元（占账户 46.7%）
               公司 20% → 23,126 元（占账户 78.3%）
      用底价会把"实际开不动"的品种判成"可做"。

    ⚠ 修 bug：此前传 U.ALL[sym]（无 margin_rate 键）给 E.firm_margin_rate，
      走到 `sp["exch"] + firm_add_for(...)` 分支 —— sp["exch"] 是字符串
      'DCE'，与 float 相加抛 TypeError，被 except 吞掉后返回 0.15 兜底。
      而 screener 传 E.spec()（有 margin_rate=0.10）走另一分支返回 0.10。
      同一玉米 fit=15% / screener=10%，差异全部来自这个被静默吞掉的异常。
      现统一走 E.margin_rate（exch_margin + firm_add_for）唯一权威入口。
    """
    try:
        sym = _base_sym(sym)
        if sym in U.ALL:
            return E.margin_rate(sym)
        sp = U.ALL.get(sym, {})
        return E.firm_margin_rate(sp) if sp else 0.15
    except Exception:
        return float(U.ALL.get(_base_sym(sym), {}).get("exch_margin", 0.09)) + 0.08


def fit_report(sym, equity, cfg, atr_pct=None):
    """
    品种对账户规模的适配度。

    核心：1 手保证金占比 + 1 手止损额占单笔预算比。
    """
    sp = U.ALL.get(_base_sym(sym))
    if not sp:
        return {"ok": False, "msg": f"未知品种 {sym}"}
    mult = sp.get("mult", 1)
    # ⚠ 取价顺序必须"真实数据 > 静态值"：U.REF_PRICE 是源码里烤死的
    #   数字，永远不随行情变动，排在前面会让适配度算错（levels 踩过同一个坑）。
    px, px_src = None, ""
    try:
        import history as HS
        rows = HS.load(_base_sym(sym) + "0")
        if rows:
            px = _num(rows[-1].get("close"))
            px_src = "历史收盘 " + str(rows[-1].get("date", ""))
    except Exception:
        rows = None
    if not px:
        px = _num(U.REF_PRICE.get(_base_sym(sym)))
        px_src = "内置参考价（静态）"
    if not px:
        px = _num(sp.get("px"))
        px_src = "品种表"
    if not px:
        return {"ok": False, "msg": f"{sym} 无可用价格"}
    # ⚠ 原先只取 sp["atr_pct"]（品种表里的静态经验值），与 market.get_atr 的
    #   真实 ATR 不一致。实测 JD：静态 1.871% → 1 手止损 309 元；真实 ATR
    #   2.592% → 428 元。差 39%，直接改变"可开几手"和"能不能分批"的结论，
    #   而两个命令都没说明用的哪个口径 —— 用户看到 309 和 437 打架却无从判断。
    #   改为优先真实 ATR，取不到才回退静态值，并把口径来源写进结果里。
    ap = atr_pct or 0
    _atr_src = "指定"
    if not ap:
        try:
            import market as _MK
            _a, _asrc, _ = _MK.get_atr(sym, price=px)
            if _a and px:
                ap = _a / px
                _atr_src = f"真实ATR({_asrc})"
        except Exception:
            ap = 0
    if not ap:
        ap = sp.get("atr_pct") or 0.012
        _atr_src = "品种表静态ATR%"
    # ⚠ 必须用【公司实收】费率，不能用交易所底价。
    #   实测 NI：交易所 12%（13,799 元 / 46.7%）vs 公司 20%（23,126 元 / 78.3%）。
    #   用底价会低估近一倍，导致 fit 判定"可做"、而 plan/card 按公司费率直接拦截，
    #   同一品种两个命令给出相反结论。
    margin = px * mult * _firm_rate(sym)
    stop_w = px * mult * ap
    # ⚠ 单笔预算必须与纪律层 pretrade_gate 同源：用 loss_cap（纪律线），
    #   而不是 equity × risk_pct。之前 fit 用 2%（590元）而 scan 用 1000元，
    #   同一品种给出相反结论（V/SF/SI/B 在 fit"不可做"、scan"可做"）。
    budget = float(cfg.get("loss_cap") or 1000.0)
    # 追加保证金上限约束：只看止损会算出 RR 7 手（保证金占 60%）这类结果，
    #   止损合规但账户被锁死，反向波动即追保。
    mg_cap_rate = float(cfg.get("fit_margin_cap") or 0.40)
    mg_budget = equity * mg_cap_rate
    lots_stop = budget / stop_w if stop_w > 0 else 0
    lots_margin = mg_budget / margin if margin > 0 else 0
    lots = min(lots_stop, lots_margin) if margin > 0 else lots_stop
    limit_by = "保证金" if lots_margin < lots_stop else "止损"
    r = {
        "ok": True, "sym": sym, "name": sp.get("name"), "px": px,
        "px_src": px_src,
        "mult": mult, "atr_pct": ap, "atr_src": _atr_src,
        "margin": margin, "margin_share": margin / equity if equity else 0,
        "stop_w": stop_w, "budget": budget,
        "max_lots": lots,
        "lots_stop": lots_stop, "lots_margin": lots_margin,
        "limit_by": limit_by, "mg_cap_rate": mg_cap_rate,
    }
    if lots >= 1:
        r["verdict"] = "可做（最多 %.2f 手，1 手占保证金 %.0f%%）" % (
            lots, r["margin_share"] * 100)
        r["fit"] = "适合" if r["margin_share"] < 0.5 else "勉强"
    else:
        need = stop_w / (budget / equity) if budget > 0 else 0
        # ⚠ 纪律线 budget 是【绝对额】，不随权益放大：权益真涨到 need 时，
        #   1 手止损仍是 stop_w，照样 > budget。所以"需权益"在这里是误导
        #   （与 strategy.py 已修的口径一致）。真正卡住的是保证金。
        _mg_need = (margin / mg_cap_rate) if (margin > 0 and mg_cap_rate > 0) else 0
        r["verdict"] = ("不可做：1 手止损 %.0f > 单笔预算 %.0f；"
                        "纪律线为绝对额，攒钱解决不了；实际卡在保证金，需权益 %.0f") % (
            stop_w, budget, _mg_need)
        r["fit"] = "不适合"
        r["need_equity"] = need
    return r


def fit_scan(equity, cfg, syms=None):
    syms = syms or list(U.ALL.keys())
    # 剔除中金所金融期货：国债 TS 1 手保证金占 70%，与"适配"的语义冲突
    syms = [s for s in syms if not E.is_futures_symbol(s)]
    out = []
    for s in syms:
        try:
            r = fit_report(s, equity, cfg)
        except Exception:
            continue
        if r.get("ok"):
            out.append(r)
    out.sort(key=lambda x: (-x["max_lots"], x["margin_share"]))
    return out


# ------------------------------------------------- 10. 能力路径
def roadmap(trades, cfg, equity, initial):
    """
    从当前水平到目标，需要改善哪个变量。
    期望值 = 胜率×均盈 - (1-胜率)×均亏 - 每笔成本
    """
    if not trades:
        return {"ok": False}
    wins = [t["pnl"] for t in trades if t.get("pnl", 0) > 0]
    loss = [t["pnl"] for t in trades if t.get("pnl", 0) < 0]
    wr = len(wins) / len(trades)
    aw = (sum(wins) / len(wins)) if wins else 0
    al = abs(sum(loss) / len(loss)) if loss else 0
    fr = cfg.get("fee_rate", 0.0001)
    fee = sum(_fee_of(t, fr) for t in trades) / len(trades)
    ev = wr * aw - (1 - wr) * al
    # R 单位：以 al 为 1R
    R = al if al > 0 else 1
    ev_r = ev / R
    rr = aw / al if al else 0
    # 目标：年化 20% 于本金
    target_year = initial * 0.20
    n_month = 12
    need_per_month = target_year / 12
    cur_per_month = sum(t.get("pnl", 0) or 0 for t in trades) / max(
        1, len({(_parse(t.get("time")).strftime("%Y-%m")
                 if _parse(t.get("time")) else "") for t in trades}))
    steps = []
    # 路径A：控亏损
    for cap in (1500, 1000, 800, 600):
        v = sum(max(t.get("pnl", 0) or 0, -cap) for t in trades)
        steps.append({"label": f"亏损严控在 -{cap}", "pnl": v,
                      "gain": v - sum(t.get("pnl", 0) or 0 for t in trades)})
    # 路径B：提盈利
    for tgt in (600, 800, 1000):
        sc = (tgt / aw) if aw > 0 else 1.0
        v = sum((t.get("pnl", 0) or 0) * sc if t.get("pnl", 0) > 0
                else t.get("pnl", 0) or 0 for t in trades)
        steps.append({"label": f"盈利均值提到 {tgt}", "pnl": v,
                      "gain": v - sum(t.get("pnl", 0) or 0 for t in trades)})
    # 路径C：双赢（当前最优组合）
    best = None
    for cap in (1500, 1000, 800, 600):
        for tgt in (600, 800, 1000):
            sc = (tgt / aw) if aw > 0 else 1.0
            v = sum((t.get("pnl", 0) or 0) * sc if t.get("pnl", 0) > 0
                    else max(t.get("pnl", 0) or 0, -cap) for t in trades)
            if best is None or v > best["pnl"]:
                best = {"label": f"亏损≤{cap} + 盈利让到{tgt}", "pnl": v,
                        "gain": v - sum(t.get("pnl", 0) or 0 for t in trades)}
    return {
        "ok": True, "n": len(trades), "win_rate": wr,
        "avg_win": aw, "avg_loss": al, "rr": rr,
        "fee_per_trade": fee, "ev": ev, "ev_r": ev_r, "R": R,
        "cur_per_month": cur_per_month, "need_per_month": need_per_month,
        "target_year": target_year,
        "steps": steps, "best": best,
        "breakeven_wr": (al / (aw + al)) if (aw + al) else 0,
    }


# ------------------------------------------------- 11. 策略退化
def decay_check(sym="NI", lookback=60):
    """
    策略退化监控：把历史回测的样本外表现与样本内对比。
    简化版：读取 strategy 缓存的回测结果，若不存在则给出提示。
    """
    path = os.path.join(HERE, "data", "strategy_state.json")
    if not os.path.exists(path):
        return {"ok": False,
                "msg": "尚无策略基线。先跑 ni.py strategy --symbol %s --save-baseline" % sym}
    try:
        with open(path, "r", encoding="utf-8") as f:
            st = json.load(f)
    except Exception as e:
        return {"ok": False, "msg": f"读取失败：{e}"}
    out = {"ok": True, "items": []}
    for k, v in st.items():
        b = v.get("baseline") or {}
        now = v.get("last") or {}
        if not b:
            continue
        bwr = b.get("win_rate", 0)
        nwr = now.get("win_rate", bwr)
        bpnl = b.get("pnl", 0)
        npnl = now.get("pnl", 0)
        drop = (bpnl - npnl) / abs(bpnl) if bpnl else 0
        lvl = "正常"
        if drop > 0.5:
            lvl = "⛔ 失效"
        elif drop > 0.25:
            lvl = "⚠ 退化"
        out["items"].append({
            "key": k, "base_wr": bwr, "now_wr": nwr,
            "base_pnl": bpnl, "now_pnl": npnl,
            "drop": drop, "level": lvl,
        })
    if not out["items"]:
        out["ok"] = False
        out["msg"] = "基线为空"
    return out


# ------------------------------------------------- 12. 分批建仓/减仓
def _num(x):
    """历史库里的 close/open 多是字符串，统一转 float"""
    try:
        return float(x)
    except Exception:
        return 0.0


def _base_sym(sym):
    """合约代码 -> 品种代码：NI2612 -> NI，NI0 -> NI"""
    s = str(sym or "")
    m = "".join(ch for ch in s if not ch.isdigit())
    return m or s


def _last_px(sym):
    """优先历史收盘，其次内置参考价"""
    try:
        import history as HS
        rows = HS.load(_base_sym(sym) + "0")
        if rows:
            return _num(rows[-1].get("close")) or None
    except Exception:
        pass
    return _num(U.REF_PRICE.get(_base_sym(sym))) or None


def scale_plan(sym, side, total_qty, equity, cfg, px=None, atr_pct=None,
               n_tranche=3):
    """
    分批建仓/减仓计划。

    沪镍 1 手就占 77% 保证金，全进全出没有调节余地 —— 但账户小的时候
    1 手已经是最小单位。所以这里的价值主要是：
      · 减仓阶梯（先平一部分锁定利润，剩余移动止损）
      · 加仓阶梯（只在浮盈达到阈值后加，且单笔风险不叠加超预算）
    """
    sp = U.ALL.get(_base_sym(sym), {})
    mult = sp.get("mult", 1)
    if px is None:
        px = _last_px(sym) or _num(sp.get("px"))
    px = _num(px)
    if not px:
        return {"ok": False, "msg": f"{sym} 无可用价格，用 --price 指定"}
    ap = atr_pct or sp.get("atr_pct") or 0.012
    stop_w = px * mult * ap
    risk_pct = cfg.get("risk_pct", 0.02)
    budget = equity * risk_pct
    margin1 = px * mult * _firm_rate(sym)

    if total_qty < n_tranche:
        n_tranche = max(1, int(total_qty))
    per = total_qty / n_tranche

    # 减仓阶梯：按 ATR 的倍数设三档
    exits = []
    for i, (frac, mult_atr, label) in enumerate([
        (0.4, 1.0, "第一档"), (0.3, 2.0, "第二档"), (0.3, 3.0, "第三档")]):
        if side == "long":
            tp = px + stop_w * mult_atr
        else:
            tp = px - stop_w * mult_atr
        exits.append({
            "label": label, "frac": frac,
            "qty": round(total_qty * frac, 2),
            "at": tp, "atr": mult_atr,
        })
    # 加仓阶梯：浮盈达 1×ATR 后加，且累计风险不超预算
    adds = []
    cum = 0
    for i in range(n_tranche - 1):
        lvl = stop_w * (i + 1)
        if side == "long":
            trig = px + lvl
        else:
            trig = px - lvl
        q = per
        cum += q
        adds.append({"trig": trig, "qty": round(q, 2),
                     "cum_qty": round(total_qty / n_tranche * (i + 2), 2),
                     "cum_risk": cum * stop_w})
    return {
        "ok": True, "sym": sym, "side": side, "px": px,
        "name": sp.get("name"),
        "atr_pct": ap, "stop_w": stop_w, "budget": budget,
        "margin1": margin1, "margin_share": margin1 / equity if equity else 0,
        "total_qty": total_qty, "n_tranche": n_tranche,
        "exits": exits, "adds": adds,
        "max_lots_by_risk": budget / stop_w if stop_w else 0,
        "max_lots_by_margin": equity * 0.8 / margin1 if margin1 else 0,
    }
