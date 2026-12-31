# -*- coding: utf-8 -*-
"""
收盘复盘（Post-mortem Analysis）
把当日交易放进「当日 K 线 + 持仓期分钟路径」里，做执行质量分析。

为什么必须有这个模块
--------------------
`review` 只看盈亏统计（胜率、盈亏比、回撤），回答的是「赚没赚」。
但同一笔盈利，可能是：
  A 低位买入、高位平掉 —— 择时优秀，可复制
  B 高位追进去、刚好赶上末班车 —— 运气，不可复制
两者在 `review` 里完全一样，但对交易能力的判断相反。

本模块回答「怎么赚的」：
  1. 执行滑点   —— 成交价 vs 当时市场价，成本是否可控
  2. 日内位置   —— 成交价落在当日 [low, high] 的哪里，择时好不好
  3. MAE / MFE  —— 持仓期最大不利/有利偏移，头寸管理的核心指标
  4. 捕获效率   —— 实际吃到的是最大浮盈的百分之多少，是否拿不住盈利
  5. 顺势/逆势  —— 方向与当日趋势是否一致

口径与局限（务必阅读）
--------------------
⚠ 分钟线是【连续合约】口径（NI0），而成交是【具体合约】（NI2612）。
  两者存在基差，所以这里算出的「滑点」= 真实滑点 + 基差，
  只能看【相对变化】与【量级】，不能当作精确执行成本记账。
  若要精确，需录入具体合约分钟线（efinance 评估见使用说明附录十二）。

⚠ 分钟线硬上限 1023 根（新浪接口限制，实测加 num/datalen/page 参数均无效）。
  5 分钟线 ≈ 1 个月，60 分钟线 ≈ 6 个月。超出部分取不到，
  老交易会标注「分钟线未覆盖」。

⚠ MAE/MFE 依赖【开仓时间】。历史交易缺 opened_at 字段时，
  降级为「当日开盘 → 平仓时刻」，并明确标注，不伪装成精确值。
"""

import os
import re
from datetime import datetime

import engine as E
import history as H
import universe as U

# 分钟线周期优先级：细粒度优先（MAE/MFE 精度更高）
PERIOD_PREF = (5, 15, 60)

LINE = "=" * 76
THIN = "-" * 76


# ---------------------------------------------------------------- 工具
def _norm_sym(sym):
    """NI / NI2612 / ni2612 → NI（基准代码）"""
    up = str(sym or "").upper()
    base = E._contract_base(up) or up
    m = re.match(r"^([A-Za-z]+)", base)
    return (m.group(1).upper() if m else base)


def _parse_dt(s):
    """'2026-09-19 13:42' / '2026-09-19 13:42:00' → datetime；失败 None"""
    if not s:
        return None
    s = str(s).strip()
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:19], f)
        except ValueError:
            continue
    return None


def _bar_dt(r):
    return _parse_dt(r.get("datetime") or r.get("date"))


def load_bars(sym, periods=PERIOD_PREF):
    """按优先级加载分钟线，返回 (rows, period, code)；都失败返回 ([], None, None)"""
    base = _norm_sym(sym)
    code = f"{base}0"
    for p in periods:
        try:
            rows = H.load_min(code, p)
        except Exception:
            rows = None
        if rows and len(rows) > 0:
            return rows, p, code
    return [], None, code


def _bars_of_day(rows, date):
    return [r for r in rows if (r.get("datetime") or "")[:10] == date]


# ---------------------------------------------------------------- 当日 K 线
def day_kline(sym, date, bars=None, period=None):
    """
    取当日四价。返回 dict(o,h,l,c,src,reliable,note)

    策略：日线库优先（准确）→ 缺失则用分钟线聚合。
    ⚠ 分钟线聚合必须校验根数：1023 根上限会让尾部日期只剩 1~2 根，
      此时四价严重失真（当日只走了几分钟）。根数不足则 reliable=False。
    """
    base = _norm_sym(sym)
    code = f"{base}0"
    out = dict(o=None, h=None, l=None, c=None, src="", reliable=False, note="")

    # ① 日线库
    try:
        daily = H.load(code)
        idx = {r["date"]: r for r in daily}
        if date in idx:
            r = idx[date]
            out.update(o=float(r["open"]), h=float(r["high"]),
                       l=float(r["low"]), c=float(r["close"]),
                       src="日线库", reliable=True)
            return out
    except Exception:
        pass

    # ② 分钟线聚合
    if bars is None:
        bars, period, _ = load_bars(sym)
    day_bars = _bars_of_day(bars, date) if bars else []
    if not day_bars:
        out.update(src="无数据", note="日线库与分钟线均无此日数据")
        return out

    n = len(day_bars)
    o = float(day_bars[0]["open"])
    c = float(day_bars[-1]["close"])
    h = max(float(x["high"]) for x in day_bars)
    l = min(float(x["low"]) for x in day_bars)
    out.update(o=o, h=h, l=l, c=c, src=f"分钟线聚合(m{period})")

    # 根数校验：5分钟线全天约 50+ 根（含夜盘），60分钟线约 8+ 根
    need = 40 if (period or 60) <= 5 else (12 if (period or 60) <= 15 else 6)
    if n >= need:
        out["reliable"] = True
    else:
        out["note"] = (f"仅 {n} 根分钟线（需 ≥{need}），疑为尾部截断，"
                       f"四价可能只覆盖部分时段")
    return out


# ---------------------------------------------------------------- 时间点定位
def locate_bar(rows, ts, fallback_day=None):
    """找 <= ts 的最后一根 bar；找不到返回 None"""
    if not rows or ts is None:
        return None
    best = None
    for r in rows:
        bt = _bar_dt(r)
        if bt is None:
            continue
        if bt <= ts:
            if best is None or _bar_dt(best) < bt:
                best = r
    return best


def session_of(dt):
    """按国内期货时段归类"""
    if dt is None:
        return "未知"
    hm = dt.hour * 60 + dt.minute
    if hm >= 21 * 60 or hm <= 2 * 60 + 30:
        return "夜盘"
    if hm < 10 * 60:
        return "开盘"
    if hm < 11 * 60 + 30:
        return "上午"
    if hm < 14 * 60 + 30:
        return "下午"
    return "尾盘"


# ---------------------------------------------------------------- 单笔分析
def analyze_trade(tr, bars=None, period=None):
    """
    单笔交易的完整执行质量分析。返回 dict（含 ok / skip_reason）。
    """
    sym = _norm_sym(tr.get("symbol"))
    res = dict(symbol=sym, raw=tr, ok=False, skip_reason="", warnings=[])

    if sym not in U.ALL:
        res["skip_reason"] = f"未知品种 {sym}"
        return res

    try:
        sp = E.spec(sym, tr.get("entry"))
        mult = sp["mult"]
    except Exception as e:
        res["skip_reason"] = f"取规格失败：{e}"
        return res

    side = tr.get("side") or "long"
    entry = float(tr.get("entry") or 0)
    exitp = float(tr.get("exit") or 0)
    qty = int(tr.get("qty") or 0)
    if entry <= 0 or exitp <= 0 or qty <= 0:
        res["skip_reason"] = "价格/手数缺失"
        return res

    t_out = _parse_dt(tr.get("time"))
    t_in = _parse_dt(tr.get("opened_at"))
    if t_out is None:
        res["skip_reason"] = "平仓时间缺失"
        return res

    date = t_out.strftime("%Y-%m-%d")

    if bars is None:
        bars, period, _ = load_bars(sym)
    period = period or 60

    # ---- 当日 K 线 ----
    dk = day_kline(sym, date, bars=bars, period=period)
    res["day"] = dk
    res["date"] = date

    # ---- 持仓期路径 ----
    # 开仓时间缺失 → 降级：当日开盘起算（并标注）
    degraded_in = False
    if t_in is None:
        day_bars = _bars_of_day(bars, date)
        if day_bars:
            t_in = _bar_dt(day_bars[0])
            degraded_in = True
            res["warnings"].append(
                "缺开仓时间(opened_at)，持仓期按【当日首根K线】起算，MAE/MFE 偏大")
        else:
            res["skip_reason"] = "缺开仓时间且当日无分钟线"
            return res
    if t_in > t_out:      # 数据异常保护
        t_in, t_out = t_out, t_in

    path = []
    for r in bars:
        bt = _bar_dt(r)
        if bt is not None and t_in <= bt <= t_out:
            path.append(r)
    res["path_n"] = len(path)
    if not path:
        res["warnings"].append(
            f"持仓期({t_in:%m-%d %H:%M}~{t_out:%m-%d %H:%M})无分钟线，MAE/MFE 不可用")
    elif len(path) < 3:
        res["warnings"].append(
            f"持仓期仅 {len(path)} 根K线，MAE/MFE 严重失真（无法反映真实浮动区间）")
        res["path_thin"] = True

    # ---- 执行滑点（市场价 = 该时刻分钟线收盘价）----
    b_in = locate_bar(bars, t_in)
    b_out = locate_bar(bars, t_out)
    slip_in = slip_out = None
    mkt_in = mkt_out = None
    if b_in is not None:
        mkt_in = float(b_in["close"])
        slip_in = (entry - mkt_in) if side == "long" else (mkt_in - entry)
    if b_out is not None:
        mkt_out = float(b_out["close"])
        slip_out = (mkt_out - exitp) if side == "long" else (exitp - mkt_out)
    # 统一「不利为正」
    slip_tot = None
    if slip_in is not None and slip_out is not None:
        slip_tot = slip_in + slip_out

    res.update(mkt_in=mkt_in, mkt_out=mkt_out,
               slip_in=slip_in, slip_out=slip_out, slip_tot=slip_tot)

    # ---- 日内位置（择时）----
    loc_in = loc_out = None
    score_in = score_out = None
    captured = None
    # ⚠ 原先只在 reliable=True 时才算位置指标 —— 但分钟线尾部截断
    #   （1023 根上限）会让多数近期日期 reliable=False，指标大面积为空。
    #   改为：只要四价存在就算，reliable 仅作为精度标注附在 warnings 里。
    if dk["h"] is not None and dk["l"] is not None and dk["h"] > dk["l"]:
        if not dk["reliable"]:
            res["warnings"].append(
                f"当日K线不完整（{dk['src']}{dk['note']}），位置类指标仅供粗略参考")
        rng = dk["h"] - dk["l"]
        # ⚠ 真实成交价【必然】落在当日 [low, high] 内（low/high 就是当日成交极值）。
        #   若算出 <0 或 >1，只可能是：①当日K线被截断，range 不全；
        #   ②连续合约( NI0 )与具体合约( NI2612 )的基差。
        #   两种情况下位置指标都无意义 —— 实测出现过 2.478 / -3.017 这种荒谬值，
        #   直接置 None 并说明，绝不输出看起来正常的假数。
        _li = (entry - dk["l"]) / rng
        _lo = (exitp - dk["l"]) / rng
        if not (-0.001 <= _li <= 1.001) or not (-0.001 <= _lo <= 1.001):
            res["warnings"].append(
                f"成交价不在当日区间[{dk['l']:,.0f}, {dk['h']:,.0f}]内"
                f"（开{entry:,.0f}/平{exitp:,.0f}）——当日K线不完整或存在基差，"
                f"位置类指标已弃用")
        else:
            loc_in = min(max(_li, 0.0), 1.0)
            loc_out = min(max(_lo, 0.0), 1.0)
            # 开仓：多应在低位(→0)，空应在高位(→1)
            score_in = (1 - loc_in) * 100 if side == "long" else loc_in * 100
            # 平仓：多应在高位(→1)，空应在低位(→0)
            score_out = loc_out * 100 if side == "long" else (1 - loc_out) * 100
            captured = abs(exitp - entry) / rng
    res.update(loc_in=loc_in, loc_out=loc_out,
               score_in=score_in, score_out=score_out, captured=captured)

    # ---- MAE / MFE ----
    mae = mfe = None
    # ⚠ 实测撞到的自相矛盾：持仓期只有 1 根 K 线时，
    #   算出 MFE=774（曾浮盈）却最终亏损 1336、且 MAE=0 ——
    #   一根 K 线的 high/low 撑不起"持仓期浮动区间"，
    #   与平仓价相互矛盾。低于 3 根一律判不可用，宁可留空。
    MIN_PATH = 3
    if path and len(path) >= MIN_PATH:
        highs = [float(x["high"]) for x in path]
        lows = [float(x["low"]) for x in path]
        # ⚠ 把【平仓价】也纳入极值统计。
        #   实测撞到捕获率 174%：持仓期分钟线最高只到 entry+460，
        #   但平仓价高出 800 —— 因分钟线是连续合约 NI0、成交是具体合约，
        #   两者基差导致 MFE < 实际盈利，捕获率失真 >100%。
        #   平仓价本就发生在持仓期内，纳入它可保证 |实际盈亏| ≤ MFE/MAE，
        #   使捕获率自洽地落在 [0,100%]。
        if side == "long":
            mfe = max(max(highs), exitp) - entry
            mae = max(entry - min(min(lows), exitp), 0.0)
        else:
            mfe = max(entry - min(min(lows), exitp), 0.0)
            mae = max(max(max(highs), exitp) - entry, 0.0)
        mae = max(mae, 0.0)
        mfe = max(mfe, 0.0)
    res.update(mae=mae, mfe=mfe)

    # 实际单位盈亏
    pnl_unit = (exitp - entry) if side == "long" else (entry - exitp)
    edge = (mfe / mae) if (mae and mae > 1e-9) else None
    # 捕获率 = 实际吃到 / 最大浮盈，只对【盈利单】有意义。
    #   亏损单谈"捕获浮盈"会得到 -1833% 这种数，改在诊断里单列
    #   （曾浮盈却回吐成亏损 = 典型的拿不住/不止损）。
    capture_mfe = (pnl_unit / mfe) if (mfe and mfe > 1e-9 and pnl_unit > 0) else None
    res.update(pnl_unit=pnl_unit, edge=edge, capture_mfe=capture_mfe)

    # ---- 时段 / 顺势 ----
    res["sess_in"] = session_of(t_in)
    res["sess_out"] = session_of(t_out)
    res["degraded_in"] = degraded_in
    trend = None
    if dk["o"] is not None and dk["c"] is not None and dk["o"] > 0:
        trend = (dk["c"] - dk["o"]) / dk["o"]
        res["trend"] = trend
        with_trend = ((side == "long" and trend > 0) or
                      (side == "short" and trend < 0))
        res["with_trend"] = with_trend

    # 金额
    res.update(mult=mult, qty=qty, side=side, entry=entry, exit=exitp,
               pnl=float(tr.get("pnl") or 0),
               slip_amt=(slip_tot * mult * qty) if slip_tot is not None else None,
               mae_amt=(mae * mult * qty) if mae is not None else None,
               mfe_amt=(mfe * mult * qty) if mfe is not None else None)
    res["ok"] = True
    return res


# ---------------------------------------------------------------- 汇总
def analyze_day(trades, date=None, symbol=None):
    """按交易日聚合分析。返回 (date, [res...], agg)；agg["skipped"] 为被跳过的"""
    by_day = {}
    for t in trades:
        dt = _parse_dt(t.get("time"))
        if dt is None:
            continue
        d = dt.strftime("%Y-%m-%d")
        if date and d != date:
            continue
        if symbol and _norm_sym(t.get("symbol")) != _norm_sym(symbol):
            continue
        by_day.setdefault(d, []).append(t)

    if not by_day:
        return None, [], None
    if date:
        target = date
    else:
        target = max(by_day.keys())

    # 同一品种只加载一次分钟线
    cache = {}
    out, skipped = [], []
    for _i, t in enumerate(by_day[target], 1):
        t = dict(t)
        t.setdefault("id", _i)   # trades.json 无 id 字段，诊断里会打出 "#?"
        sym = _norm_sym(t.get("symbol"))
        if sym not in cache:
            cache[sym] = load_bars(sym)
        bars, period, _ = cache[sym]
        r = analyze_trade(t, bars=bars, period=period)
        if r.get("ok"):
            out.append(r)
        else:
            skipped.append((t, r.get("skip_reason") or "未知原因"))

    # 汇总
    agg = dict(n=len(out), win=0, pnl=0.0, slip=0.0,
               avg_score_in=None, avg_score_out=None,
               avg_captured=None, avg_capture_mfe=None,
               with_trend=0, n_covered=0)
    if out:
        agg["win"] = sum(1 for r in out if r["pnl"] > 0)
        agg["pnl"] = sum(r["pnl"] for r in out)
        sl = [r["slip_amt"] for r in out if r.get("slip_amt") is not None]
        agg["slip"] = sum(sl) if sl else 0.0
        si = [r["score_in"] for r in out if r.get("score_in") is not None]
        so = [r["score_out"] for r in out if r.get("score_out") is not None]
        cp = [r["captured"] for r in out if r.get("captured") is not None]
        cm = [r["capture_mfe"] for r in out if r.get("capture_mfe") is not None]
        agg["avg_score_in"] = sum(si) / len(si) if si else None
        agg["avg_score_out"] = sum(so) / len(so) if so else None
        agg["avg_captured"] = sum(cp) / len(cp) if cp else None
        agg["avg_capture_mfe"] = sum(cm) / len(cm) if cm else None
        agg["with_trend"] = sum(1 for r in out if r.get("with_trend"))
        agg["n_covered"] = sum(1 for r in out if r.get("path_n", 0) > 0)
    agg["skipped"] = skipped
    return target, out, agg


# ---------------------------------------------------------------- 诊断
def diagnose(res_list, agg):
    """基于指标给可执行建议"""
    tips = []
    if not res_list:
        return tips

    # ① 执行成本
    if agg.get("slip") is not None and abs(agg["slip"]) > 0:
        per = agg["slip"] / max(agg["n"], 1)
        if per > 200:
            tips.append(f"执行成本偏高：平均每笔 {per:,.0f} 元。"
                        f"注意滑点含连续合约基差；若排除基差后仍大，"
                        f"考虑用限价单替代市价单、避开开盘/收盘瞬时波动。")

    # ② 择时（开仓位置）
    si = agg.get("avg_score_in")
    if si is not None:
        if si < 35:
            tips.append(f"开仓择时偏差：平均得分 {si:.0f}/100（越低越差）。"
                        f"多头常在当日高位追进、空头在低位追空 —— 建议在计划价位挂单，"
                        f"而非看盘口追价。")
        elif si > 70:
            tips.append(f"开仓择时良好：平均得分 {si:.0f}/100，成交价接近日内有利位置。")

    # ③ 盈利兑现（MFE 捕获）
    cm = agg.get("avg_capture_mfe")
    if cm is not None:
        if cm < 0.35:
            tips.append(f"盈利兑现不足：仅吃到最大浮盈的 {cm*100:.0f}%。"
                        f"典型问题是赚一点就跑 —— 可考虑分批止盈，"
                        f"或把初始止损移到成本价后再让利润奔跑。")
        elif cm > 0.75:
            tips.append(f"盈利兑现优秀：吃到最大浮盈的 {cm*100:.0f}%。")

    # ④ MAE 过大（止损太宽 / 扛单）
    worst = [r for r in res_list if r.get("mae_amt") is not None]
    if worst:
        mx = max(worst, key=lambda r: r["mae_amt"])
        if mx["mae_amt"] > 0 and mx.get("pnl") is not None:
            if mx["pnl"] < 0 and mx["mae_amt"] > abs(mx["pnl"]) * 0.9:
                tips.append(f"#{mx['raw'].get('id','?')} {mx['symbol']} 最大浮亏 "
                            f"{mx['mae_amt']:,.0f} 元 ≈ 实际亏损，说明是扛到止损才出，"
                            f"而非主动风控。")

    # ⑤ 逆势
    if agg["n"] >= 2 and agg.get("with_trend") is not None:
        if agg["with_trend"] == 0:
            tips.append("当日全部逆势：方向与当日趋势相反。逆势单并非不可做，"
                        "但需缩小仓位并严格止损。")

    # ⑥ 数据覆盖
    if agg["n"] and agg["n_covered"] < agg["n"]:
        tips.append(f"数据覆盖：{agg['n']-agg['n_covered']}/{agg['n']} 笔"
                    f"持仓期无分钟线，MAE/MFE 缺失（分钟线上限 1023 根）。")
    return tips
