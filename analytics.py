# -*- coding: utf-8 -*-
"""
分析模块：全品种筛选、成本核算与盈亏平衡胜率、复盘统计、回测、压力测试、期权
"""
import math, random, statistics
from collections import Counter, defaultdict

import engine as E
import market
import universe as U


# ---------------------------------------------------------------- 全品种筛选
def screen(equity=E.DEFAULT_EQUITY, style="intraday", price_map=None,
           sectors=None, top=None, max_notional_x=2.0):
    """
    全品种适配性筛选：对给定账户权益，每个品种能做几手、风险多大、是否适合
    评判维度（按重要性）：
      1) 最小可行手数的单笔风险是否在预算内 —— 不能合规建仓 = 不适合
      2) 1个停板损失 / 账户                —— 极端情景下的杀伤
      3) 1手名义 / 账户                    —— 颗粒度，越小越易精细调节
      4) 保证金占用                        —— 资金效率
    """
    st = E.STYLES[style]
    rows = []
    for sym, v in U.UNIVERSE.items():
        if sectors and v["sector"] not in sectors:
            continue
        px = (price_map or {}).get(sym)
        if not px:
            c = market.cached_price(sym)
            px = c["px"] if c else None
        if not px:
            continue
        sp = E.spec(sym, px)
        atr, src, n = market.get_atr(sym, price=px)
        if not atr:
            continue
        m = sp["mult"]
        stop_w = atr * st["stop_mult"]
        risk_amt = stop_w * m          # 1手风险金额
        notional = px * m
        mg = E.margin(sp, px, 1)
        limit_loss = px * m * sp["limit"]
        max_risk = equity * st["max_risk"]
        # 1手是否已超预算
        feasible = risk_amt <= max_risk
        # 在三重约束内最多几手：风险预算 / 名义敞口 / 保证金占用
        q_by_risk = int(max_risk // risk_amt) if risk_amt > 0 else 0
        q_by_notional = int(equity * max_notional_x // notional) if notional > 0 else 0
        q_by_margin = int(equity * 0.30 // mg) if mg > 0 else 0
        qty = min(q_by_risk, q_by_notional, q_by_margin, sp["max_qty"])
        bind = min([("风险预算", q_by_risk), ("名义敞口", q_by_notional),
                    ("保证金", q_by_margin), ("品种上限", sp["max_qty"])],
                   key=lambda x: x[1])[0]
        qty_show = max(1, qty)
        # 建议手数下的真实敞口与停板损失
        pos_limit_loss = limit_loss * qty_show
        pos_notional = notional * qty_show
        pos_margin = mg * qty_show
        pos_risk = risk_amt * qty_show
        # 评级（按建议手数下的真实风险）
        if not feasible:
            grade = "不适合"
            why = f"1手风险 {risk_amt/equity*100:.1f}% 已超 {st['max_risk']*100:.0f}% 预算"
        elif pos_limit_loss / equity <= 0.06 and qty >= 3:
            grade, why = "友好", f"{qty}手持仓停板损失 {pos_limit_loss/equity*100:.1f}%，颗粒度好"
        elif pos_limit_loss / equity <= 0.10 and qty >= 2:
            grade, why = "可接受", f"{qty}手持仓停板损失 {pos_limit_loss/equity*100:.1f}%"
        elif qty >= 1:
            grade, why = "勉强", f"仅能做 {qty} 手，颗粒度粗"
        else:
            grade, why = "不适合", "无法在预算内建仓"
        rows.append(dict(symbol=sym, name=v["name"], sector=v["sector"], px=px,
                         mult=m, unit=v["unit"], atr=atr, atr_src=src,
                         stop_w=stop_w, risk_amt=risk_amt,
                         risk_pct=risk_amt / equity, qty=qty_show, max_qty=sp["max_qty"],
                         notional=notional, notional_x=notional / equity,
                         margin=mg, margin_pct=mg / equity,
                         limit=sp["limit"], limit_loss=limit_loss,
                         limit_pct=limit_loss / equity,
                         pos_notional=pos_notional, pos_notional_x=pos_notional / equity,
                         pos_margin=pos_margin, pos_margin_pct=pos_margin / equity,
                         pos_limit_loss=pos_limit_loss,
                         pos_limit_pct=pos_limit_loss / equity,
                         pos_risk=pos_risk, pos_risk_pct=pos_risk / equity,
                         grade=grade, why=why, feasible=feasible,
                         bind=bind, atr_pct=atr / px,
                         q_by_risk=q_by_risk, q_by_notional=q_by_notional,
                         q_by_margin=q_by_margin))
    order = {"友好": 0, "可接受": 1, "勉强": 2, "不适合": 3}
    rows.sort(key=lambda r: (order.get(r["grade"], 9), r["pos_limit_pct"]))
    if top:
        rows = rows[:top]
    return rows


def screen_summary(rows):
    c = Counter(r["grade"] for r in rows)
    return dict(total=len(rows), friendly=c.get("友好", 0), ok=c.get("可接受", 0),
                marginal=c.get("勉强", 0), bad=c.get("不适合", 0),
                by_sector=Counter(r["sector"] for r in rows))


# ---------------------------------------------------------------- 成本核算
def roundtrip_cost(symbol, qty=1, price=None, style="intraday", equity=None,
                   close_today=False, slip_level="med"):
    """
    完整往返成本 = 手续费（开+平）+ 滑点（开+平）
    返回 dict，含各分项与占 1R 的比例
    """
    import slippage as SL
    sp = E.spec(symbol, price)
    px = price if price else (sp.get("px") or 0.0)
    if not px:
        # ⚠ cached_price 只认连续合约，NI2612 返回 None —— 直接 ["px"] 会 TypeError
        _c = market.cached_price(sp["code"])
        px = (_c or {}).get("px") or 0.0
    sp = E.spec(symbol, px)
    m = sp["mult"]
    atr, _, _ = market.get_atr(symbol, price=px)
    st = E.STYLES[style]
    stop_w = atr * st["stop_mult"]
    r_amt = stop_w * m * qty

    notional = px * m * qty
    fee_rate = sp.get("fee_rate", E.FEE_RATE)
    ct = sp.get("close_today", 1.0) if close_today else 1.0
    # ⚠ 原先无条件按成交金额比例算手续费：沪镍得出 23 元/往返，而结算单实证
    #   是 3.3 元/边 = 6.6 元/往返 —— 高估 3.5 倍。年成本因此虚报到 24.5%
    #   （真实约 18.1%），"必须降低频率"的结论不变，但数字不能用。
    #   改为走 E.fee_per_side（固定制优先，未实测品种才回退比例制）。
    _per_side = E.fee_per_side(sp, px, qty)
    _mode = E.fee_mode(symbol)
    if _mode == "lot":
        fee_open = _per_side
        fee_close = _per_side * ct
        fee_rate = (_per_side / (notional or 1)) if notional else fee_rate
    else:
        fee_open = notional * fee_rate
        fee_close = notional * fee_rate * ct
    fee = fee_open + fee_close

    s_in = SL.predict(symbol, "market", atr=atr, qty=qty, level=slip_level)
    s_out = SL.predict(symbol, "stop", atr=atr, qty=qty, level=slip_level)
    slip = s_in["amount"] + s_out["amount"]

    total = fee + slip
    return dict(symbol=symbol, name=sp["name"], px=px, qty=qty, mult=m,
                atr=atr, stop_w=stop_w, r_amt=r_amt,
                fee_open=fee_open, fee_close=fee_close, fee=fee,
                fee_rate=fee_rate * 10000, close_today_mult=ct,
                slip_in=s_in["amount"], slip_out=s_out["amount"], slip=slip,
                slip_src=s_in["source"], total=total,
                total_pct_r=total / r_amt if r_amt else 0,
                total_pct_equity=total / equity if equity else 0,
                notional=notional)


def breakeven(stop_amt, target_amt, cost):
    """
    盈亏平衡胜率：扣除成本后，需要多少胜率才能不亏
      w × (target − cost) = (1−w) × (stop + cost)
      w = (stop + cost) / (stop + target)
    """
    if stop_amt + target_amt <= 0:
        return None
    return (stop_amt + cost) / (stop_amt + target_amt)


def cost_analysis(symbol, qty=1, style="intraday", equity=E.DEFAULT_EQUITY,
                  price=None, rr=2.0, close_today=False, trades_per_month=20):
    """完整成本分析：往返成本 + 盈亏平衡胜率 + 频率侵蚀"""
    c = roundtrip_cost(symbol, qty, price, style, equity, close_today)
    stop_amt = c["r_amt"]
    target_amt = stop_amt * rr
    be = breakeven(stop_amt, target_amt, c["total"])
    be0 = breakeven(stop_amt, target_amt, 0.0)
    monthly = c["total"] * trades_per_month
    yearly = monthly * 12
    return dict(**c, rr=rr, target_amt=target_amt,
                be=be, be_no_cost=be0, be_delta=(be - be0) if (be and be0) else 0,
                trades_per_month=trades_per_month,
                monthly_cost=monthly, yearly_cost=yearly,
                yearly_pct=yearly / equity if equity else 0,
                monthly_pct=monthly / equity if equity else 0,
                equity=equity)


def cost_table(equity=E.DEFAULT_EQUITY, style="intraday", price_map=None,
               symbols=None, rr=2.0, top=20):
    """多品种成本对比：按往返成本占 1R 的比例升序"""
    rows = []
    for sym in (symbols or list(U.UNIVERSE)):
        px = (price_map or {}).get(sym)
        if not px:
            c = market.cached_price(sym)
            px = c["px"] if c else None
        if not px:
            continue
        sp = E.spec(sym, px)
        atr, _, _ = market.get_atr(sym, price=px)
        if not atr:
            continue
        st = E.STYLES[style]
        stop_w = atr * st["stop_mult"]
        r_amt = stop_w * sp["mult"]
        if r_amt <= 0:
            continue
        qty = max(1, int(equity * st["max_risk"] // r_amt))
        qty = min(qty, sp["max_qty"])
        if qty < 1:
            continue
        a = cost_analysis(sym, qty, style, equity, px, rr)
        rows.append(dict(symbol=sym, name=sp["name"], sector=sp["sector"],
                         px=px, qty=qty, total=a["total"],
                         pct_r=a["total_pct_r"], be=a["be"],
                         be_no=a["be_no_cost"], fee=a["fee"], slip=a["slip"],
                         r_amt=r_amt))
    rows.sort(key=lambda r: r["pct_r"])
    return rows[:top]


# ---------------------------------------------------------------- 相关性
def corr_matrix(symbols=None):
    """全品种相关性矩阵"""
    syms = symbols or sorted(U.UNIVERSE)
    return dict(syms=syms,
                m=[[U.corr(a, b) for b in syms] for a in syms])


def diversification(hold_syms):
    """给定一组持仓，算分散度：等效敞口 / 名义敞口的比值，越小分散越好"""
    n = len(hold_syms)
    if n <= 1:
        return 1.0
    s = 0.0
    for a in hold_syms:
        for b in hold_syms:
            s += U.corr(a, b)
    eff = s ** 0.5
    return eff / n


# ---------------------------------------------------------------- 复盘统计
def review(equity=E.DEFAULT_EQUITY):
    rows = E.load_trades()
    r = dict(n=0, wins=0, losses=0, gross_win=0.0, gross_loss=0.0, net=0.0,
             best=0.0, worst=0.0, avg_win=0.0, avg_loss=0.0, pf=None,
             winrate=None, avg_r=None, expectancy=None, max_dd=0.0,
             max_dd_pct=0.0, by_symbol=defaultdict(list), by_style=defaultdict(list),
             by_hour=Counter(), violations=0, streaks=[], equity_curve=[])
    # ⚠ 账户规模调整后，历史交易的"占账户%"会失真 —— 分母变大，
    #   同样的回撤显示得更小，方向是【低估风险】。
    #   实测：25 笔旧交易在 10 万账户下回撤 5.74%，
    #   账户改 100 万后同一批数据显示 0.57%，看着"很稳"实则已破周熔断线。
    #   这里检测并回填，供上层提示。
    r["stale_equity"] = None
    try:
        cfg = E.load_config()
        since = cfg.get("equity_since")
        if since:
            old = [t for t in rows if (t.get("time") or "") < since]
            if old:
                r["stale_equity"] = dict(
                    n=len(old),
                    prev=cfg.get("equity_prev"),
                    since=since,
                    # 按旧账户重算关键占比，让用户看到"真实"口径
                    prev_max_dd_pct=None,
                )
                if cfg.get("equity_prev"):
                    _pe = float(cfg["equity_prev"])
                    # 仅用旧交易重算回撤占比
                    _cum, _peak, _mdd = 0.0, _pe, 0.0
                    for t in sorted(old, key=lambda x: x.get("time") or ""):
                        _cum += t.get("pnl") or 0.0
                        _peak = max(_peak, _pe + _cum)
                        _mdd = min(_mdd, (_pe + _cum) - _peak)
                    # ⚠ 此处 _mdd 为负（回撤向下），而 r["max_dd_pct"] 用 abs() 取正。
                    #   两者符号约定不同 → 同一数值一个显示 -13.19%、一个显示 13.19%，
                    #   输出里写成「按当时算是 -13.19% —— 不是上面显示的 13.19%」，
                    #   两个数字完全一样，句子自相矛盾。统一取绝对值。
                    r["stale_equity"]["prev_max_dd_pct"] = (
                        abs(_mdd) / _pe if _pe > 0 else None)
    except Exception:
        pass
    if not rows:
        return r
    r["n"] = len(rows)
    curve, cum = [], 0.0
    peak = equity
    for t in rows:
        p = t["pnl"]
        r["net"] += p
        cum += p
        curve.append(cum)
        peak = max(peak, equity + cum)
        r["max_dd"] = min(r["max_dd"], (equity + cum) - peak)
        if p >= 0:
            r["wins"] += 1
            r["gross_win"] += p
            r["best"] = max(r["best"], p)
        else:
            r["losses"] += 1
            r["gross_loss"] += -p
            r["worst"] = min(r["worst"], p)
        if t["violation"]:
            r["violations"] += 1
        r["by_symbol"][t["symbol"]].append(p)
        r["by_style"][t["style"]].append(p)
        try:
            r["by_hour"][t["time"][11:13]] += 1
        except Exception:
            pass
    r["equity_curve"] = curve
    r["max_dd_pct"] = abs(r["max_dd"]) / equity
    r["winrate"] = r["wins"] / r["n"]
    r["avg_win"] = r["gross_win"] / r["wins"] if r["wins"] else 0
    r["avg_loss"] = r["gross_loss"] / r["losses"] if r["losses"] else 0
    r["pf"] = (r["gross_win"] / r["gross_loss"]) if r["gross_loss"] else float("inf")
    r["avg_r"] = (r["avg_win"] / r["avg_loss"]) if r["avg_loss"] else float("inf")
    r["expectancy"] = r["net"] / r["n"]
    seq = 0
    for t in rows:
        if t["pnl"] < 0:
            seq = seq - 1 if seq < 0 else -1
        else:
            seq = seq + 1 if seq > 0 else 1
        r["streaks"].append(seq)
    r["max_lose_streak"] = abs(min(r["streaks"])) if r["streaks"] else 0
    r["max_win_streak"] = max(0, max(r["streaks"])) if r["streaks"] else 0
    return r


# ---------------------------------------------------------------- 规则回测
def backtest(symbol, style, equity=E.DEFAULT_EQUITY, n=200, seed=42,
             winrate=None, rr=None, slippage_ticks=2, fee_rate=None):
    random.seed(seed)
    # ⚠ 曾写作 `E.spec(symbol, None) if symbol in E.SPECS else E.build_spec(symbol)`
    #   SPECS 只是 NI/SS 的小缓存，NI2612 不在其中 → 落到 build_spec('NI2612')
    #   → U.ALL['NI2612'] KeyError 崩溃。E.spec() 内部已做合约归一化，直接调用即可。
    sp = E.spec(symbol)
    st = E.STYLES[style]
    # ⚠ 曾硬编码 winrate=0.45、rr 取风格默认（通常 2:1），
    #   与用户真实统计（胜率 84.6%、盈亏比 0.22）相差极大。
    #   实测：按 45%/2:1 跑 200 笔得 +144,253 元（+488.7%）；
    #        按真实 84.6%/0.22 只有 +13,434 元 —— 差 10.7 倍。
    #   底部还谎称"假设胜率/盈亏比来自你的历史统计"。现在默认读真实值。
    _src = {"winrate": "假设", "rr": "假设"}
    if rr is None or winrate is None:
        try:
            _rv = review(equity)
            if _rv.get("n", 0) >= 10:
                if winrate is None and _rv.get("winrate") is not None:
                    winrate = _rv["winrate"]
                    _src["winrate"] = f"实测 {_rv['n']} 笔"
                if rr is None and _rv.get("avg_r"):
                    _ar = _rv["avg_r"]
                    if _ar not in (None, float("inf")) and 0 < _ar < 100:
                        rr = _ar
                        _src["rr"] = f"实测 {_rv['n']} 笔"
        except Exception:
            pass
    rr = rr if rr is not None else st["rr"]
    winrate = winrate if winrate is not None else 0.45
    fee_rate = fee_rate if fee_rate is not None else E.FEE_RATE
    atr, _, _ = market.get_atr(symbol)
    stop_w = atr * st["stop_mult"]
    risk_per = equity * st["max_risk"]
    m = sp["mult"]
    qty = max(1, int(risk_per // (stop_w * m)))
    qty = min(qty, sp["max_qty"])
    r_amt = stop_w * m * qty
    px = sp["px"]
    slip = sp["tick"] * slippage_ticks * m * qty
    # ⚠ 同 cost_table：比例制把沪镍手续费算成 23 元/往返（真实 6.6 元），
    #   蒙特卡洛的年成本与爆仓概率会被系统性高估。改走固定制优先。
    _ps = E.fee_per_side(sp, px, qty)
    fee = (_ps * 2) if E.fee_mode(symbol) == 'lot' else (px * 2) * m * qty * fee_rate
    win_amt = r_amt * rr
    loss_amt = r_amt

    curves, finals, ruins, maxdds, streaks = [], [], 0, [], []
    for _ in range(60):
        cum, peak = 0.0, equity
        ddm = 0.0
        seq = 0
        worst_seq = 0
        curve = []
        ruined = False
        for _ in range(n):
            p = win_amt - fee - slip if random.random() < winrate else -loss_amt - fee - slip
            cum += p
            curve.append(cum)
            peak = max(peak, equity + cum)
            ddm = min(ddm, (equity + cum) - peak)
            if equity + cum <= equity * 0.5:
                ruined = True
            if p > 0:
                seq = seq + 1 if seq > 0 else 1
            else:
                seq = seq - 1 if seq < 0 else -1
            worst_seq = min(worst_seq, seq)
        curves.append(curve)
        finals.append(cum)
        maxdds.append(ddm)
        streaks.append(worst_seq)
        if ruined:
            ruins += 1
    finals.sort()
    return dict(symbol=symbol, style=style, qty=qty, r_amt=r_amt, win_amt=win_amt,
                rr=rr, winrate=winrate, n=n,
                median=statistics.median(finals), p10=finals[int(len(finals) * 0.1)],
                p90=finals[int(len(finals) * 0.9)],
                median_pct=statistics.median(finals) / equity,
                p10_pct=finals[int(len(finals) * 0.1)] / equity,
                p90_pct=finals[int(len(finals) * 0.9)] / equity,
                ruin_prob=ruins / 60, max_dd_median=statistics.median(maxdds),
                max_dd_worst=min(maxdds), worst_streak_median=statistics.median(streaks),
                curves=curves[::6], equity=equity, fee=fee, slip=slip,
                winrate_src=_src["winrate"], rr_src=_src["rr"])


# ---------------------------------------------------------------- 压力测试
def stress(symbol, style, equity=E.DEFAULT_EQUITY, qty=None, trials=20000, seed=7):
    random.seed(seed)
    # ⚠ 曾写作 `E.spec(symbol, None) if symbol in E.SPECS else E.build_spec(symbol)`
    #   SPECS 只是 NI/SS 的小缓存，NI2612 不在其中 → 落到 build_spec('NI2612')
    #   → U.ALL['NI2612'] KeyError 崩溃。E.spec() 内部已做合约归一化，直接调用即可。
    sp = E.spec(symbol)
    st = E.STYLES[style]
    qty = qty or 1
    m = sp["mult"]
    px = sp["px"]
    atr, _, _ = market.get_atr(symbol)
    stop_w = atr * st["stop_mult"]
    losses = []
    for _ in range(trials):
        gap = abs(random.gauss(0, stop_w * 0.6))
        gap = min(gap, px * sp["limit"])
        losses.append((stop_w + gap) * m * qty)
    losses.sort()

    def q(p):
        return losses[int(len(losses) * p)]
    return dict(symbol=symbol, style=style, qty=qty, stop_w=stop_w,
                planned=stop_w * m * qty,
                p50=q(0.50), p95=q(0.95), p99=q(0.99), worst=losses[-1],
                p50_pct=q(0.50) / equity, p95_pct=q(0.95) / equity,
                p99_pct=q(0.99) / equity, worst_pct=losses[-1] / equity,
                equity=equity)


# ---------------------------------------------------------------- 期权方案
def option_plan(symbol, direction="long", equity=E.DEFAULT_EQUITY,
                opt_price=None, contracts=2):
    # ⚠ 曾写作 `E.spec(symbol, None) if symbol in E.SPECS else E.build_spec(symbol)`
    #   SPECS 只是 NI/SS 的小缓存，NI2612 不在其中 → 落到 build_spec('NI2612')
    #   → U.ALL['NI2612'] KeyError 崩溃。E.spec() 内部已做合约归一化，直接调用即可。
    sp = E.spec(symbol)
    tiers = {"NI": dict(otm=(600, 1200), atm=(2000, 3500), itm=(3500, 5000)),
             "SS": dict(otm=(80, 180), atm=(250, 450), itm=(450, 750))}
    t = tiers.get(sp["code"], tiers["NI"])
    m = sp["mult"]
    out = []
    for key, (lo, hi) in t.items():
        cost = opt_price if opt_price else (lo + hi) / 2
        tot = cost * m * contracts
        out.append(dict(tier=key, unit=cost, contracts=contracts,
                        total=tot, pct=tot / equity,
                        breakeven=sp["px"] + cost if direction == "long" else sp["px"] - cost,
                        max_loss=tot))
    fut_margin = E.margin(sp, sp["px"], 1)
    return dict(symbol=symbol, tiers=out, fut_margin=fut_margin,
                fut_limit_loss=sp["px"] * m * sp["limit"], equity=equity,
                contracts=contracts)


# ---------------------------------------------------------------- 品种对比
def _resolve_px(sym, sp, price_map):
    """
    取价优先级：实时报价 > 本地日线收盘 > 静态参考价。

    ⚠ 原来直接 `(price_map or {}).get(sym, sp["px"])` —— 不联网时永远落到
      SPECS 写死的静态价（沪镍 124,000 / 123,460），与本地日线真实收盘
      117,330 差 5% 以上，却照样打印"日线收盘 2026-10-19"（那个日期是从
      last_bar_date 单独取的，与价格不是一个来源）。
      结果：1 手保证金 24,692（虚高）、名义 4.18x（虚高）、停板损失 41.8%。
      现在价格与日期【同源返回】，标不出日期就老实标"静态参考价"。
    """
    if price_map and price_map.get(sym):
        return float(price_map[sym]), "实时报价"
    try:
        import engine as _E
        px, src = _E.px_of(sym)
        if px and px > 0:
            return px, src
    except Exception:
        pass
    return float(sp["px"]), "静态参考价（未刷新）"


def compare(equity=E.DEFAULT_EQUITY, price_map=None):
    rows = []
    for sym, sp in E.SPECS.items():
        px, px_src = _resolve_px(sym, sp, price_map)
        atr, src, _ = market.get_atr(sym)
        m = sp["mult"]
        rows.append(dict(symbol=sym, name=sp["name"], px=px, px_src=px_src, mult=m,
                         notional=px * m, notional_x=px * m / equity,
                         margin=E.margin(sp, px, 1), margin_pct=E.margin(sp, px, 1) / equity,
                         limit=sp["limit"], limit_loss=px * m * sp["limit"],
                         limit_pct=px * m * sp["limit"] / equity,
                         atr=atr, atr_pct=atr / px, max_qty=sp["max_qty"],
                         divisible="可分批(≥2手)" if sp["max_qty"] >= 2 and m >= 5 else "不可分割",
                         note=sp["note"]))
    rows.sort(key=lambda r: r["limit_pct"])
    return rows
