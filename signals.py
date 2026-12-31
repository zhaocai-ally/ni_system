import re
import os
# -*- coding: utf-8 -*-
"""
可选信号模块（实验性 · 默认关闭）

⚠ 设计约束（不可绕过）：
  1. 默认关闭。必须显式 --enable 才运行，且输出始终带实验性警告
  2. 强制样本外验证：任何参数组合必须先通过 walk-forward 检验，
     未通过的策略不允许用于实盘建议，只输出"样本不足/不稳定"
  3. 规则明确可证伪：每条信号有唯一判定式，不含主观描述
  4. 不承诺收益：只报告胜率/盈亏比/期望值及其置信区间

信号家族：
  donchian   唐奇安通道突破（趋势跟随）
  ma_cross   双均线交叉 + ATR 波动率过滤
  atr_chan   ATR 通道突破（波动率自适应）

风控口径与 engine 完全一致：固定 1R 风险、同一根K线触及止损与目标时按止损处理
"""
import math
import history as H
import universe as U
import engine as E

WARN = ("⚠ 实验性功能：信号由历史统计规律生成，不预测未来。"
        "样本外表现是唯一可信依据，未通过 walk-forward 的策略请勿使用。")


# ---------------------------------------------------------------- 信号生成
def donchian(rows, n=20):
    """唐奇安突破：突破 n 日高做多，跌破 n 日低做空"""
    sigs = []
    for i in range(n, len(rows)):
        win = rows[i - n:i]
        hi = max(float(r["high"]) for r in win)
        lo = min(float(r["low"]) for r in win)
        c = float(rows[i]["close"])
        if c > hi:
            sigs.append(dict(i=i, date=_bar_date(rows[i]), side="long", px=c, ref=hi))
        elif c < lo:
            sigs.append(dict(i=i, date=_bar_date(rows[i]), side="short", px=c, ref=lo))
    return sigs


def ma_cross(rows, fast=5, slow=20, atr_filt=0.0):
    """双均线交叉；atr_filt>0 时要求 ATR/价格 高于该阈值才发出信号（过滤低波动）"""
    closes = [float(r["close"]) for r in rows]
    sigs = []
    for i in range(slow, len(rows)):
        f = sum(closes[i - fast:i]) / fast
        s = sum(closes[i - slow:i]) / slow
        fp = sum(closes[i - fast - 1:i - 1]) / fast
        sp = sum(closes[i - slow - 1:i - 1]) / slow
        if atr_filt > 0:
            a, _, _ = H.atr(rows[max(0, i - 14):i], 14)
            if closes[i] > 0 and a / closes[i] < atr_filt:
                continue
        if fp <= sp and f > s:
            sigs.append(dict(i=i, date=_bar_date(rows[i]), side="long", px=closes[i], ref=s))
        elif fp >= sp and f < s:
            sigs.append(dict(i=i, date=_bar_date(rows[i]), side="short", px=closes[i], ref=s))
    return sigs


def atr_chan(rows, n=20, k=2.0):
    """ATR 通道突破：价格突破 均线 ± k×ATR"""
    closes = [float(r["close"]) for r in rows]
    sigs = []
    for i in range(n + 14, len(rows)):
        ma = sum(closes[i - n:i]) / n
        a, _, _ = H.atr(rows[max(0, i - 14):i], 14)
        c = closes[i]
        if c > ma + k * a:
            sigs.append(dict(i=i, date=_bar_date(rows[i]), side="long", px=c, ref=ma + k * a))
        elif c < ma - k * a:
            sigs.append(dict(i=i, date=_bar_date(rows[i]), side="short", px=c, ref=ma - k * a))
    return sigs


FAMILIES = dict(donchian=donchian, ma_cross=ma_cross, atr_chan=atr_chan)


# ---------------------------------------------------------------- 回测（含滑点）
def backtest(rows, sigs, style="swing", equity=None, slip_model=None,
             fee_rate=None, close_today=1.0, max_hold=20, symbol=None):
    """
    按 engine 口径回测：
      - 止损 = ATR × stop_mult；目标 = 止损 × rr
      - 同一根K线同时触及止损与目标，按止损处理（保守）
      - 超过 max_hold 未触及则按收盘平仓（时间止损）
      - 手续费双边、滑点按 slip_model

    ⚠ 手续费扣减（此前 fee_rate/close_today 两个参数根本没被使用，
      导致所有回测收益被系统性高估，日内策略尤为严重）：
      净R = 毛R − 手续费R
      手续费R = (开仓费 + 平仓费) / 单笔风险金额
      平仓费 = 名义 × fee_rate × close_today（当日平仓时按平今倍数）
    """
    st = E.STYLES[style]
    eq = equity or E.DEFAULT_EQUITY
    fr = fee_rate if fee_rate is not None else E.FEE_RATE
    sym_rows = rows
    trades = []
    for sg in sigs:
        i = sg["i"]
        if i + 1 >= len(sym_rows):
            continue
        a, _, _ = H.atr(sym_rows[max(0, i - 14):i], 14)
        if a <= 0:
            continue
        entry = float(sym_rows[i + 1]["open"])  # 信号次日开盘成交
        stop_w = a * st["stop_mult"]
        sign = 1 if sg["side"] == "long" else -1
        stop = entry - sign * stop_w
        target = entry + sign * stop_w * st["rr"]
        # 手数按风险预算（此处固定 1 手以便统计 R 倍数，金额另行折算）
        exit_px, r_mult, reason = None, 0.0, "timeout"
        for j in range(i + 1, min(i + 1 + max_hold, len(sym_rows))):
            r = sym_rows[j]
            hi, lo = float(r["high"]), float(r["low"])
            hit_stop = (lo <= stop) if sg["side"] == "long" else (hi >= stop)
            hit_tgt = (hi >= target) if sg["side"] == "long" else (lo <= target)
            if hit_stop and hit_tgt:
                exit_px, r_mult, reason = stop, -1.0, "同根K线双触→按止损"
                break
            if hit_stop:
                exit_px, r_mult, reason = stop, -1.0, "止损"
                break
            if hit_tgt:
                exit_px = target
                r_mult = st["rr"]
                reason = "目标"
                break
        if exit_px is None:
            j = min(i + max_hold, len(sym_rows) - 1)
            exit_px = float(sym_rows[j]["close"])
            r_mult = (exit_px - entry) * sign / stop_w
            reason = "时间止损"
        # ---- 手续费扣减 ----
        d_in, d_out = _bar_date(sym_rows[i + 1]), _bar_date(sym_rows[j])
        is_today = (d_in == d_out)          # 当日平仓 → 适用平今费率
        mult_ = _mult_of(symbol, rows)
        notional_in = entry * mult_
        notional_out = exit_px * mult_
        ct = close_today if is_today else 1.0
        fee_in = notional_in * fr
        fee_out = notional_out * fr * ct
        fee_total = fee_in + fee_out
        risk_amt = stop_w * mult_           # 1 手的风险金额
        fee_r = fee_total / risk_amt if risk_amt > 0 else 0.0
        slip_cost = 0.0
        if slip_model:
            sl = slip_model.get("stop") if isinstance(slip_model, dict) else None
            if sl:
                slip_cost = exit_px * mult_ * sl / risk_amt if risk_amt else 0.0
        r_net = r_mult - fee_r - slip_cost
        trades.append(dict(date_in=d_in, date_out=d_out,
                           side=sg["side"], entry=entry, exit=exit_px, stop=stop,
                           target=target, stop_w=stop_w, r=r_net, r_gross=r_mult,
                           reason=reason, atr=a, is_today=is_today,
                           fee=fee_total, fee_r=fee_r, slip_r=slip_cost))
    return trades


def _bar_date(r):
    """K线日期：兼容日线(date)与分钟线(datetime)"""
    d = r.get("date") or r.get("datetime") or ""
    return d[:10]


def _mult_of(symbol, rows):
    """取合约乘数：优先品种表，否则按价格量级粗判（用于无 symbol 的调用）"""
    if symbol:
        try:
            import universe as U
            if symbol in U.ALL:
                return float(U.ALL[symbol]["mult"])
            # ⚠ 具体合约（SS2601）不在 U.ALL 里，原实现会静默返回 1.0，
            #   而不锈钢乘数是 5 —— 不崩溃但算错，比崩溃更危险。
            #   归一化到基础品种再取。
            import engine as E
            return float(E.spec(symbol)["mult"])
        except Exception:
            pass
    return 1.0


def equity_curve(rs, risk_pct=0.02, initial=1.0, ruin_pct=0.5):
    """
    复利权益曲线。
    ⚠ 关键修正：此前用「固定金额风险 + 权益不更新」算回撤，会严重失真 ——
      账户亏到 97% 时实盘早已爆仓，不可能等到后面翻盘。
      正确做法：每笔风险 = 当前权益 × risk_pct，权益逐笔复利更新。
      这样亏损后风险自动缩小，回撤才有意义，也更接近实盘。

    返回 dict(curve, max_dd_pct, final_pct, ruin, ruin_at)
      ruin: 权益是否曾跌破初始的 (1-ruin_pct) —— 视为事实爆仓
    """
    eq = initial
    peak = initial
    dd = 0.0
    curve = []
    ruin = False
    ruin_at = None
    for i, r in enumerate(rs):
        eq *= (1 + risk_pct * r)
        curve.append(eq)
        peak = max(peak, eq)
        dd = min(dd, (eq - peak) / peak)
        if not ruin and eq <= initial * (1 - ruin_pct):
            ruin = True
            ruin_at = i + 1
    return dict(curve=curve, max_dd_pct=dd, final_pct=eq / initial - 1,
                ruin=ruin, ruin_at=ruin_at, risk_pct=risk_pct)


def stats(trades, risk_pct=0.02):
    """汇总：胜率、盈亏比、期望值、置信区间"""
    if not trades:
        return dict(n=0, winrate=0.0, avg_win=0.0, avg_loss=0.0, pf=0.0, ev=0.0,
                    sd=0.0, ci=(0.0, 0.0), max_lose_streak=0, total_r=0.0,
                    max_dd_r=0.0, reliable=False)
    rs = [t["r"] for t in trades]
    n = len(rs)
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    wr = len(wins) / n
    aw = sum(wins) / len(wins) if wins else 0.0
    al = -sum(losses) / len(losses) if losses else 0.0
    ev = sum(rs) / n
    var = sum((r - ev) ** 2 for r in rs) / (n - 1) if n > 1 else 0.0
    sd = math.sqrt(var)
    se = sd / math.sqrt(n) if n > 0 else 0.0
    # 95% 置信区间（正态近似；n 小时不可靠）
    ci = (ev - 1.96 * se, ev + 1.96 * se) if n > 1 else (ev, ev)
    # 盈亏比
    pf = (sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else float("inf")
    # 最大连续亏损
    streak = mx = 0
    for r in rs:
        streak = streak + 1 if r <= 0 else 0
        mx = max(mx, streak)
    # 累计权益曲线（复利：每笔风险 = 当前权益 × risk_pct）
    eq_curve = equity_curve(rs, risk_pct)
    dd = eq_curve["max_dd_pct"]
    cum = eq_curve["final_pct"]
    return dict(n=n, winrate=wr, avg_win=aw, avg_loss=al, pf=pf, ev=ev,
                sd=sd, ci=ci, max_lose_streak=mx,
                total_r=sum(rs), max_dd_r=dd,
                reliable=n >= 30 and ci[0] > 0)


# ---------------------------------------------------------------- 样本外验证
def cost_sensitivity(symbol, family="donchian", params=None, style="swing",
                     multipliers=(1, 3, 5, 10, 15, 20)):
    """
    平今手续费敏感度分析。
    ⚠ 为什么需要：平今费率各交易所/期货公司差异大且频繁调整，
      与其猜一个数字，不如看策略在不同成本下的表现 —— 若成本一涨就转负，
      说明这个策略的边际优势本来就薄，不值得做。
    """
    rows = H.load(f"{symbol}0")
    if not rows:
        return None
    params = params or dict(n=55)
    fn = FAMILIES[family]
    sigs = fn(rows, **params)
    out = []
    for m in multipliers:
        t = backtest(rows, sigs, style, symbol=symbol, close_today=float(m))
        if not t:
            continue
        g = sum(x["r_gross"] for x in t) / len(t)
        n_ = sum(x["r"] for x in t) / len(t)
        today = sum(1 for x in t if x["is_today"])
        out.append(dict(mult=m, ev_gross=g, ev_net=n_, cost=g - n_,
                        n=len(t), today=today,
                        today_pct=today / len(t) if t else 0))
    return out


def breakeven_cost(symbol, family="donchian", params=None, style="swing"):
    """策略能承受多高的平今费率（净 EV 降至 0 时的倍数）"""
    rows = H.load(f"{symbol}0")
    if not rows:
        return None
    params = params or dict(n=55)
    fn = FAMILIES[family]
    sigs = fn(rows, **params)
    for m in range(1, 201):
        t = backtest(rows, sigs, style, symbol=symbol, close_today=float(m))
        if not t:
            return None
        ev = sum(x["r"] for x in t) / len(t)
        if ev <= 0:
            return dict(mult=m, ev=ev)
    return dict(mult=None, ev=None)


def walk_forward(rows, family="donchian", param_grid=None, style="swing",
                 train=500, test=120, step=120):
    """
    滚动向前验证：用前 train 根K线选参数，在接下来 test 根上测试，滚动推进
    返回 每个窗口的 (最优参数, 样本内期望, 样本外期望) 及汇总

    判据：
      - 样本外期望 > 0 的窗口占比（一致性）
      - 样本外平均期望 vs 样本内平均期望（衰减率）
      - 衰减率 > 50% 或 一致性 < 50% → 判定不稳定
    """
    n = len(rows)
    if n < train + test:
        return dict(ok=False, msg=f"数据不足：需要 {train+test} 根，实际 {n} 根")
    if param_grid is None:
        param_grid = default_grid(family)
    windows = []
    start = 0
    while start + train + test <= n:
        tr = rows[start:start + train]
        te = rows[start + train:start + train + test]
        best = None
        for params in param_grid:
            fn = FAMILIES[family]
            try:
                sigs = fn(tr, **params)
            except TypeError:
                continue
            t = backtest(tr, sigs, style)
            s = stats(t)
            if s.get("n", 0) < 5:
                continue
            if best is None or s["ev"] > best[1]["ev"]:
                best = (params, s)
        if best is None:
            start += step
            continue
        fn = FAMILIES[family]
        sigs_te = fn(te, **best[0])
        t_te = backtest(te, sigs_te, style)
        s_te = stats(t_te)
        # 拼接 te 段时指标需要前 train 根作预热，这里直接用 te 段计算，
        # 已在 backtest 内部用 max(0,i-14) 处理 ATR 预热（样本不超 14 根时略保守）
        windows.append(dict(start=start, train_date=tr[0]["date"],
                            test_from=te[0]["date"], test_to=te[-1]["date"],
                            params=best[0], in_ev=best[1]["ev"], in_n=best[1]["n"],
                            out_ev=s_te["ev"], out_n=s_te.get("n", 0),
                            out_wr=s_te.get("winrate", 0)))
        start += step
    if not windows:
        return dict(ok=False, msg="所有窗口均无有效信号，样本不足")
    in_ev = sum(w["in_ev"] for w in windows) / len(windows)
    out_ev = sum(w["out_ev"] for w in windows) / len(windows)
    consistent = sum(1 for w in windows if w["out_ev"] > 0) / len(windows)
    decay = (1 - out_ev / in_ev) if in_ev > 0 else 1.0
    verdict = "不稳定，不可用于实盘"
    if out_ev > 0 and consistent >= 0.6 and decay <= 0.6:
        verdict = "样本外基本稳定（仍需小仓验证）"
    elif out_ev > 0 and consistent >= 0.5:
        verdict = "边际可用，建议半仓试运行"
    return dict(ok=True, windows=windows, in_ev=in_ev, out_ev=out_ev,
                consistency=consistent, decay=decay, verdict=verdict,
                n_windows=len(windows))


def default_grid(family):
    if family == "donchian":
        return [dict(n=n) for n in (10, 20, 30, 40, 55)]
    if family == "ma_cross":
        out = []
        for f, s in ((5, 20), (5, 30), (10, 30), (10, 50), (20, 60)):
            out.append(dict(fast=f, slow=s, atr_filt=0.0))
            out.append(dict(fast=f, slow=s, atr_filt=0.010))
        return out
    if family == "atr_chan":
        return [dict(n=n, k=k) for n in (10, 20) for k in (1.5, 2.0, 2.5)]
    return [dict()]


# ---------------------------------------------------------------- 当前信号
def current_signal(symbol, family="donchian", params=None, style="swing"):
    """
    检测当前是否存在信号（不给出"该不该做"的建议，只报告规则是否被触发）
    """
    rows = H.load(f"{symbol}0")
    if len(rows) < 80:
        return dict(ok=False, msg=f"历史数据不足（{len(rows)} 根），先跑 history update")
    params = params or {}
    fn = FAMILIES.get(family)
    if not fn:
        return dict(ok=False, msg=f"未知信号家族 {family}")
    # 只看最后一根K线是否触发
    sigs = fn(rows, **params)
    if not sigs:
        return dict(ok=True, fired=False, msg="当前无信号")
    last_i = len(rows) - 1
    recent = [s for s in sigs if s["i"] >= last_i]
    if not recent:
        prev = sigs[-1]
        return dict(ok=True, fired=False,
                    msg=f"最近一次信号 {prev['date']} {prev['side']} @ {prev['px']:,.0f}，"
                        f"距今 {last_i - prev['i']} 个交易日（已过期）")
    s = recent[-1]
    # 生成配套计划
    # ⚠ 修复：原写法 `a, src, _ = H.atr(rows, 14), None, None`
    #   右侧实际是 (三元组, None, None)，于是 a 拿到的是整个三元组，
    #   下一行 a * stop_mult 抛 TypeError: can't multiply sequence by non-int。
    #   H.atr 返回 (atr值, 样本数, 方法说明)，必须直接三元组解包。
    a, _n, _m = H.atr(rows, 14)
    st = E.STYLES[style]
    px = s["px"]
    stop_w = a * st["stop_mult"]
    sign = 1 if s["side"] == "long" else -1
    return dict(ok=True, fired=True, date=s["date"], side=s["side"], px=px,
                atr=a, atr_src=_m, stop=px - sign * stop_w,
                target=px + sign * stop_w * st["rr"],
                stop_w=stop_w, family=family, params=params)


# ================================================================ A. 关键价位
def nearest_levels(symbol, price=None):
    """
    计算关键价位：枢轴点、唐奇安通道、均线、ATR通道、整数关口
    返回上方阻力与下方支撑（按距离排序）及信号检测
    """
    rows = H.load(f"{symbol}0")
    sp = E.spec(symbol, price)
    # ⚠ 兜底顺序：显式价 > 历史最后收盘（真实） > spec 缓存 > 内置静态价
    #   原顺序把 U.REF_PRICE（universe.py 里写死的静态值，永不随行情变动）
    #   排在历史收盘之前 → 实测 NI 显示 124,000，而真实收盘 122,040，
    #   差 1,960 元，导致所有"距支撑/阻力百分之几"全部失真。
    _last_close = float(rows[-1]["close"]) if rows else 0
    _last_date = rows[-1].get("date", "") if rows else ""
    px = price or _last_close or sp.get("px") or U.REF_PRICE.get(symbol) or 0
    if price:
        px_src = "命令行指定"
    elif _last_close:
        px_src = f"历史最后收盘 {_last_date}"
    elif sp.get("px"):
        px_src = "spec 缓存价"
    else:
        px_src = "内置参考价（源码写死的静态值，不随行情变动）"
    if not rows:
        return dict(px=px, atr=0, atr_src="无数据", sample=0, px_src=px_src,
                    px_date=_last_date, above=[], below=[], signals=[])
    a, _m, _n = H.atr(rows, 14)
    src, n = f"真实 ATR14（{_m}）", len(rows)
    closes = [float(r["close"]) for r in rows]
    highs = [float(r["high"]) for r in rows]
    lows = [float(r["low"]) for r in rows]
    last = rows[-1]
    ph, pl, pc = float(last["high"]), float(last["low"]), float(last["close"])
    # 枢轴点
    pivot = (ph + pl + pc) / 3
    levels = [
        ("枢轴P", pivot), ("R1", 2 * pivot - pl), ("R2", pivot + (ph - pl)),
        ("R3", ph + 2 * (pivot - pl)), ("S1", 2 * pivot - ph),
        ("S2", pivot - (ph - pl)), ("S3", pl - 2 * (ph - pivot)),
    ]
    # 唐奇安通道
    for n_, tag in ((5, "5日"), (10, "10日"), (20, "20日")):
        if len(rows) >= n_:
            levels.append((f"唐奇安{n_}高", max(highs[-n_:])))
            levels.append((f"唐奇安{n_}低", min(lows[-n_:])))
    # 均线
    for n_, tag in ((5, "MA5"), (10, "MA10"), (20, "MA20"), (60, "MA60")):
        if len(closes) >= n_:
            levels.append((tag, sum(closes[-n_:]) / n_))
    # ATR 通道
    if a > 0 and len(closes) >= 20:
        ma20 = sum(closes[-20:]) / 20
        levels.append(("ATR上轨", ma20 + 2 * a))
        levels.append(("ATR下轨", ma20 - 2 * a))
    # 整数关口
    step = 10 ** (len(str(int(px))) - 2) if px >= 10 else 1
    for k in range(-2, 3):
        lvl = round(px / step + k) * step
        if lvl > 0:
            levels.append((f"整数关口", lvl))

    above, below = [], []
    seen = set()
    for name, lp in levels:
        if lp <= 0:
            continue
        key = round(lp, 4)
        if key in seen:
            continue
        seen.add(key)
        d = (lp - px) / px * 100 if px else 0
        item = dict(name=name, px=lp, dist_pct=d, src="计算")
        if lp > px:
            above.append(item)
        elif lp < px:
            below.append(item)
    above.sort(key=lambda x: x["dist_pct"])
    below.sort(key=lambda x: -x["dist_pct"])

    # 信号检测
    sigs = []
    if len(highs) >= 20:
        if px >= max(highs[-20:]):
            sigs.append(("突破20日高", "多", f"现价 {px:,.0f} ≥ {max(highs[-20:]):,.0f}"))
        if px <= min(lows[-20:]):
            sigs.append(("跌破20日低", "空", f"现价 {px:,.0f} ≤ {min(lows[-20:]):,.0f}"))
    if len(highs) >= 5:
        if px >= max(highs[-5:]):
            sigs.append(("突破5日高", "多", f"现价 {px:,.0f} ≥ {max(highs[-5:]):,.0f}"))
    if len(closes) >= 20:
        ma5 = sum(closes[-5:]) / 5
        ma20 = sum(closes[-20:]) / 20
        if ma5 > ma20:
            sigs.append(("均线多头排列", "多", f"MA5 {ma5:,.0f} > MA20 {ma20:,.0f}"))
        elif ma5 < ma20:
            sigs.append(("均线空头排列", "空", f"MA5 {ma5:,.0f} < MA20 {ma20:,.0f}"))
    return dict(px=px, atr=a, atr_src=src, sample=n, px_src=px_src,
                px_date=_last_date, above=above[:8], below=below[:8], signals=sigs)


# ================================================================ B. 真实历史回测
def backtest_real(symbol, strategy="donchian", n=20, equity=None, style="swing",
                  rr=None, close_today=None, fee_rate=None):
    """
    用真实历史日线回测（此前用合成数据，现改为真实数据）
    口径与 engine 一致：固定 1R 风险、同根K线双触按止损、时间止损
    """
    rows = H.load(f"{symbol}0")
    if not rows or len(rows) < n + 30:
        return dict(ok=False, msg=f"历史数据不足（{len(rows)} 根），先跑 history update")
    eq = equity or E.DEFAULT_EQUITY
    fn = FAMILIES.get(strategy, donchian)
    params = dict(n=n) if strategy in ("donchian", "atr_chan") else dict(fast=5, slow=n)
    if strategy == "atr_chan":
        params = dict(n=n, k=2.0)
    try:
        sigs = fn(rows, **params)
    except TypeError:
        sigs = fn(rows)
    ct = close_today if close_today is not None else E.close_today_for(symbol)
    trades = backtest(rows, sigs, style, symbol=symbol, close_today=ct,
                      fee_rate=fee_rate)
    if not trades:
        return dict(ok=False, msg="该参数区间内无交易")

    st_res = stats(trades)
    sp = E.spec(symbol, float(rows[-1]["close"]))
    # 折算为金额：每笔风险固定为权益的 style max_risk
    st = E.STYLES[style]
    risk_pct = st["max_risk"]
    risk_amt = eq * risk_pct
    pnls = []
    detail = []
    import slippage as SL
    slip_model = None
    try:
        import json, os
        from engine import DATA_DIR
        # ⚠ 必须是 slip_model.json（滑点模型）。
        #   之前写成 fills.json（成交补录台账），两者同在 data/ 下，
        #   一旦用户补录过就撞上，slip_model 变成台账结构 → 后面算错。
        fp = os.path.join(DATA_DIR, "slip_model.json")
        if os.path.exists(fp):
            with open(fp, encoding="utf-8") as f:
                slip_model = json.load(f)
    except Exception:
        pass
    for t in trades:
        slip = 0.0
        if slip_model:
            try:
                s = SL.predict(symbol, "stop", t["atr"], 1, "med")
                # predict 返回 dict(price,ticks,amount,source)，这里要的是金额
                if isinstance(s, dict):
                    slip = float(s.get("amount") or 0.0)
                else:
                    slip = float(s or 0.0)
            except Exception:
                slip = 0.0
        pnl = t["r"] * risk_amt - slip
        pnls.append(pnl)
        detail.append(dict(entry_date=t["date_in"], exit_date=t["date_out"],
                           side=t["side"], entry=t["entry"], exit=t["exit"],
                           pnl=pnl, reason=t["reason"]))
    ec = equity_curve([t["r"] for t in trades], risk_pct)
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    return dict(ok=True, bars=len(rows), count=len(trades),
                winrate=len(wins) / len(pnls), wins=len(wins), losses=len(losses),
                net=sum(pnls), pf=(sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else float("inf"),
                avg_win=(sum(wins) / len(wins)) if wins else 0.0,
                avg_loss=(sum(losses) / len(losses)) if losses else 0.0,
                best=max(pnls), worst=min(pnls),
                max_dd=ec["max_dd_pct"] * eq, max_dd_pct=ec["max_dd_pct"],
                ruin=ec["ruin"], ruin_at=ec["ruin_at"],
                final_pct=ec["final_pct"], trades=detail,
                slip_src="真实历史数据 + 滑点模型" if slip_model else "真实历史数据",
                ev=st_res["ev"], ci=st_res["ci"])


def optimize(symbol, equity=None, style="swing", families=None, verbose=False):
    """
    参数寻优（强制附过拟合警告 + 样本外校验）
    ⚠ 网格搜索选出的最优参数在样本外通常显著退化，
      必须用 signal --do wf 验证后才可考虑使用
    """
    rows = H.load(f"{symbol}0")
    if not rows:
        return []
    eq = equity or E.DEFAULT_EQUITY
    families = families or ["donchian", "ma_cross", "atr_chan"]
    out = []
    for fam in families:
        for params in default_grid(fam):
            fn = FAMILIES[fam]
            try:
                sigs = fn(rows, **params)
            except TypeError:
                continue
            # ⚠ 此前未传 symbol / close_today / fee_rate：
            #   backtest 默认 close_today=1.0（不按平今倍数）、且乘数靠价格量级粗判，
            #   与 bt-real（backtest_real）口径不一致 ——
            #   同为 donchian n=20、318 笔，optimize 报 5,319 而 bt-real 报 4,704。
            #   统一传参，让寻优结果扣掉真实手续费与平今加成。
            t = backtest(rows, sigs, style, symbol=symbol,
                         close_today=E.close_today_for(symbol),
                         fee_rate=None)
            s = stats(t)
            if s.get("n", 0) < 5:
                continue
            # 折算金额：每笔风险 = 权益 × style max_risk
            st = E.STYLES[style]
            risk_amt = eq * st["max_risk"]
            net = s["total_r"] * risk_amt
            ec = equity_curve([x["r"] for x in t], st["max_risk"])
            out.append(dict(family=fam, params=params,
                            max_dd_pct=ec["max_dd_pct"], ruin=ec["ruin"],
                            final_pct=ec["final_pct"],
                            # 兼容旧字段（ni.py cmd_optimize 使用）
                            strategy=fam, n=params.get("n") or params.get("slow", 0),
                            count=s["n"], winrate=s["winrate"],
                            net=net, pf=s["pf"],
                            # 新字段
                            ev=s["ev"], total_r=s["total_r"], ci=s["ci"]))
    out.sort(key=lambda r: -(r["pf"] if r["pf"] != float("inf") else 999))
    return out


# ================================================================ C. 统计显著性检验
def random_entry_baseline(rows, n_trades, style="swing", n_sim=200, seed=7):
    """
    随机入场基线：随机时点 + 随机方向，用同样的止损/目标/持仓规则。
    ⚠ 为什么不是打乱交易顺序：
      盈利因子 PF = 总盈/总亏，对顺序完全不敏感，打乱后 PF 一字不变，
      那样的置换检验毫无意义。真正的对照是「随机入场」。
    返回 dict(median, p5, p95, sims)
    """
    import random as _rnd
    import engine as E
    st = E.STYLES[style]
    idxs = list(range(60, len(rows) - 21))
    if not idxs or n_trades <= 0:
        return None

    def one(sd):
        rnd = _rnd.Random(sd)
        out = []
        for _ in range(n_trades):
            i = rnd.choice(idxs)
            a, _, _ = H.atr(rows[max(0, i - 14):i], 14)
            if a <= 0:
                continue
            entry = float(rows[i + 1]["open"])
            side = "long" if rnd.random() < 0.5 else "short"
            sign = 1 if side == "long" else -1
            sw = a * st["stop_mult"]
            stop = entry - sign * sw
            tgt = entry + sign * sw * st["rr"]
            r = None
            for j in range(i + 1, min(i + 21, len(rows))):
                hi, lo = float(rows[j]["high"]), float(rows[j]["low"])
                hs = (lo <= stop) if side == "long" else (hi >= stop)
                ht = (hi >= tgt) if side == "long" else (lo <= tgt)
                if hs:
                    r = -1.0
                    break
                if ht:
                    r = st["rr"]
                    break
            if r is None:
                j = min(i + 20, len(rows) - 1)
                r = (float(rows[j]["close"]) - entry) * sign / sw
            out.append(r)
        return sum(out) / len(out) if out else None

    sims = [v for v in (one(seed * 1000 + k) for k in range(n_sim)) if v is not None]
    if len(sims) < 20:
        return None
    sims.sort()
    return dict(median=sims[len(sims) // 2], p5=sims[int(len(sims) * .05)],
                p95=sims[int(len(sims) * .95)], n=len(sims))


def significance(symbol, family="donchian", params=None, style="swing",
                 n_sim=200, seed=7):
    """
    检验策略是否显著优于随机入场。
    ⚠ 这是本系统最重要的检验 —— 它区分两件事：
        ① 入场信号有没有信息（策略 vs 随机入场）
        ② 出场规则本身带来的收益（随机入场也有，属规则属性不是信号功劳）
    """
    rows = H.load(f"{symbol}0")
    if not rows:
        return dict(ok=False, msg="无历史数据")
    params = params or dict(n=55)
    fn = FAMILIES[family]
    trades = backtest(rows, fn(rows, **params), style, symbol=symbol,
                      close_today=E.close_today_for(symbol))
    if len(trades) < 30:
        return dict(ok=False, msg=f"交易样本不足（{len(trades)} 笔），至少 30 笔")
    rs = [t["r"] for t in trades]
    ev = sum(rs) / len(rs)
    base = random_entry_baseline(rows, len(rs), style, n_sim, seed)
    if not base:
        return dict(ok=False, msg="随机基线生成失败")
    # 用分布重算 p 值（E 用模块级导入，勿在函数内 import 以免遮蔽）
    import random as _rnd
    st = E.STYLES[style]
    idxs = list(range(60, len(rows) - 21))
    sims = []

    def one(sd):
        rnd = _rnd.Random(sd)
        out = []
        for _ in range(len(rs)):
            i = rnd.choice(idxs)
            a, _, _ = H.atr(rows[max(0, i - 14):i], 14)
            if a <= 0:
                continue
            entry = float(rows[i + 1]["open"])
            side = "long" if rnd.random() < 0.5 else "short"
            sign = 1 if side == "long" else -1
            sw = a * st["stop_mult"]
            stop = entry - sign * sw
            tgt = entry + sign * sw * st["rr"]
            r = None
            for j in range(i + 1, min(i + 21, len(rows))):
                hi, lo = float(rows[j]["high"]), float(rows[j]["low"])
                hs = (lo <= stop) if side == "long" else (hi >= stop)
                ht = (hi >= tgt) if side == "long" else (lo <= tgt)
                if hs:
                    r = -1.0
                    break
                if ht:
                    r = st["rr"]
                    break
            if r is None:
                j = min(i + 20, len(rows) - 1)
                r = (float(rows[j]["close"]) - entry) * sign / sw
            out.append(r)
        return sum(out) / len(out) if out else None

    sims = [v for v in (one(seed * 1000 + k) for k in range(n_sim)) if v is not None]
    p = sum(1 for x in sims if x >= ev) / len(sims) if sims else 1.0
    return dict(ok=True, symbol=symbol, family=family, params=params,
                n=len(rs), ev=ev, base_median=base["median"],
                base_p5=base["p5"], base_p95=base["p95"],
                excess=ev - base["median"], p=p, n_sim=len(sims),
                significant=p < 0.05, marginal=p < 0.15)


# ---------------------------------------------------------------- 持仓 CSV 导入
# 列名关键词：statement.FIELD_KEYWORDS 没有 stop/target/style/opened/note，
# 这里单独补一份（只用于持仓导入，不动结算单的匹配表，避免互相干扰）。
_POS_FIELD_KEYWORDS = {
    "symbol":  ["品种", "合约", "商品", "代码", "symbol", "instrument"],
    "side":    ["方向", "买卖", "多空", "side", "direction"],
    "qty":     ["手数", "数量", "持仓", "qty", "quantity", "volume"],
    "entry":   ["开仓价", "成本价", "成交价", "均价", "入场价", "entry", "price"],
    "stop":    ["止损价", "止损", "stop", "stoploss"],
    "target":  ["目标价", "目标", "止盈", "target", "takeprofit"],
    "style":   ["风格", "周期", "style"],
    "opened":  ["开仓时间", "建仓时间", "日期", "opened", "time", "date"],
    "note":    ["备注", "说明", "note", "remark"],
    "contract":["合约月份", "月份", "contract"],
}


def _pos_match_field(header):
    """持仓 CSV 表头 → 标准字段（精确优先，其次最长包含匹配）"""
    def _n(x):
        return re.sub(r"[\s:*\-_/（）()\[\]]", "", str(x or "")).lower()
    h = _n(header)
    if not h:
        return None
    for f, kws in _POS_FIELD_KEYWORDS.items():
        for kw in kws:
            if _n(kw) == h:
                return f
    best, bl = None, 0
    for f, kws in _POS_FIELD_KEYWORDS.items():
        for kw in kws:
            nk = _n(kw)
            if nk and nk in h and len(nk) > bl:
                best, bl = f, len(nk)
    return best


def import_positions(path, equity=None):
    """批量导入持仓 CSV → 写入 positions.json。返回 (成功笔数, 提示列表)。

    ⚠ 这个函数此前【从未实现】：ni.py 的 cmd_import_pos 一直调用
      signals.import_positions，但 signals.py 里根本没有它 ——
      所以 `ni.py import-pos --path x.csv` 必然 AttributeError 崩溃，
      属于"写了 CLI 命令、漏写后端函数"。实测复现：
        File "ni.py", line 3002, in cmd_import_pos
        AttributeError: module 'signals' has no attribute 'import_positions'

    设计要点：
      - 列名模糊匹配，中英文均可（必填 symbol/qty/entry）
      - 缺止损/目标时按 1.8×ATR / 2×ATR 自动补齐（与结算单导入同一口径）
      - 方向缺省 long；手数非正整数、品种无法识别 → 跳过并给出提示，
        不静默丢弃、也不写入脏数据
    """
    import csv as _csv
    import io
    import engine as E

    msgs = []
    if not os.path.exists(path):
        return 0, [f"文件不存在：{path}"]

    # 编码容错：持仓 CSV 常是 Excel 另存的 gbk
    sample = None
    for enc in ("utf-8-sig", "gbk", "utf-8", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as f:
                sample = f.read()
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if sample is None:
        return 0, ["无法识别文件编码（已试 utf-8/gbk/latin-1）"]

    delim = "\t" if "\t" in sample.split("\n")[0] else ","
    rows = [r for r in _csv.reader(io.StringIO(sample), delimiter=delim)
            if any(str(c).strip() for c in r)]
    if len(rows) < 2:
        return 0, ["文件为空或只有表头"]

    # 表头 = 关键词命中最多的一行（兼容文件前面有标题行）
    best_i, best_score = 0, -1
    for i, r in enumerate(rows[:10]):
        sc = sum(1 for c in r if _pos_match_field(c))
        if sc > best_score:
            best_i, best_score = i, sc
    heads = rows[best_i]
    col = {}
    for j, h in enumerate(heads):
        f = _pos_match_field(h)
        if f and f not in col:
            col[f] = j
    for must in ("symbol", "qty", "entry"):
        if must not in col:
            return 0, [f"缺少必填列：{must}（识别到的表头：{heads}）"]

    def cell(r, f):
        j = col.get(f)
        if j is None or j >= len(r):
            return ""
        return str(r[j]).strip()

    n = 0
    for i, r in enumerate(rows[best_i + 1:], start=best_i + 2):
        raw_sym = cell(r, "symbol")
        if not raw_sym:
            continue
        # 品种归一化：支持 NI / 沪镍 / ni2612
        sym = ""
        try:
            import statement as ST
            sym = ST.parse_symbol(raw_sym) or ""
        except Exception:
            sym = ""
        if not sym:
            sym = raw_sym.upper()
        # 取基准代码（NI2612 → NI）
        base = sym
        contract = ""
        m = re.match(r"^([A-Za-z]+)(\d{3,4})$", sym)
        if m:
            base, contract = m.group(1).upper(), sym.upper()
        base = base.upper()

        qty_s = cell(r, "qty")
        try:
            qty = int(float(qty_s))
        except (TypeError, ValueError):
            msgs.append(f"第{i}行 手数无法解析（{qty_s or '空'}），已跳过")
            continue
        if qty <= 0:
            msgs.append(f"第{i}行 手数非正数（{qty}），已跳过")
            continue

        try:
            entry = float(cell(r, "entry"))
        except (TypeError, ValueError):
            msgs.append(f"第{i}行 开仓价无法解析（{cell(r,'entry') or '空'}），已跳过")
            continue
        if entry <= 0:
            msgs.append(f"第{i}行 开仓价非正数，已跳过")
            continue

        side_s = cell(r, "side")
        side = "long"
        if side_s:
            try:
                import statement as ST
                side = ST.parse_side(side_s) or "long"
            except Exception:
                s_low = side_s.lower()
                side = "short" if any(k in s_low for k in ("空", "卖", "short", "sell")) else "long"

        style = cell(r, "style") or "swing"
        if style not in ("intraday", "swing", "trend"):
            style = "swing"

        # 止损/目标：缺则用 ATR 补齐（1.8×ATR / 2×ATR）
        atr = None
        try:
            atr = float(E.real_atr(base, entry, style=style))
        except Exception:
            atr = None
        if not atr or atr <= 0:
            atr = entry * 0.01

        def _f(v):
            try:
                x = float(v)
                return x if x > 0 else None
            except (TypeError, ValueError):
                return None

        stop = _f(cell(r, "stop"))
        target = _f(cell(r, "target"))
        filled = []
        if stop is None:
            stop = entry - 1.8 * atr if side == "long" else entry + 1.8 * atr
            filled.append(f"止损按 1.8×ATR 补 {stop:,.0f}")
        if target is None:
            target = entry + 2.0 * atr if side == "long" else entry - 2.0 * atr
            filled.append(f"目标按 2×ATR 补 {target:,.0f}")

        note = cell(r, "note") or "CSV导入"
        opened = cell(r, "opened") or ""

        try:
            row = E.open_position(base, style, side, entry, qty, round(stop, 2),
                                  round(target, 2), atr=round(atr, 2), note=note,
                                  contract=contract or cell(r, "contract") or "")
        except Exception as e:
            msgs.append(f"第{i}行 写入失败：{type(e).__name__}: {e}")
            continue

        # opened 是 open_position 内部按 now() 生成的，CSV 里若给了就覆盖
        if opened:
            try:
                E.update_position(row["id"], opened=opened)
            except Exception:
                pass

        n += 1
        if filled:
            msgs.append(f"第{i}行 {base} {qty}手：{'，'.join(filled)}")

    return n, msgs
