# -*- coding: utf-8 -*-
"""
实用工具模块
  screener  品种筛选：按账户权益与风险预算挑出"颗粒度合适"的品种
  spread    价差/套利风控：跨期、跨品种
  breakeven 盈亏平衡：含手续费、滑点、平今加成
  kelly     期望值与凯利仓位
  depth     盘口流动性：买卖价差 → 动态止损与手数建议
"""
import engine as E
import universe as U


# ---------------------------------------------------------------- 品种筛选
def _last_close(code):
    """本地日线最后收盘（与 fit / scan 同源）。
    ⚠ U.REF_PRICE 是源码里烤死的静态价，永不随行情变动；
      screener 此前直接用它，导致鸡蛋显示 3,861 而实时是 3,332（差 16%）。
    """
    try:
        import history as HS
        _b = str(code).rstrip("0") or str(code)
        rows = HS.load(_b + "0")
        if rows:
            return float(rows[-1].get("close") or 0)
    except Exception:
        pass
    return 0.0


def screener(equity=E.DEFAULT_EQUITY, style="swing", risk=None,
             sectors=None, exchanges=None, max_limit_pct=0.05,
             min_qty=2, top=25):
    """
    筛选"适合当前账户"的品种：
      - 1 手名义价值 ≤ 账户的 1.0 倍（否则最小单位就太大）
      - 1 个停板损失占账户 ≤ max_limit_pct
      - 可按风险预算开到 min_qty 手以上（颗粒度足够细，能分批）
    返回按「停板损失占比」升序的列表
    """
    st = E.STYLES[style]
    risk = risk if risk is not None else st["max_risk"]
    rows = []
    # ⚠ 僵尸品种（日线长期停更，如 WR 线材停在 09-09）会用死数据算出停板损失
    #   和可开手数，混在候选里看着"能做"。tech-scan / scan 已剔除，此处补上。
    _zombie = set()
    try:
        import history as _H
        _zombie = {s for s, _, _ in _H.zombie_symbols(days=30)}
    except Exception:
        pass
    for code, v in U.ALL.items():
        if sectors and v["sector"] not in sectors:
            continue
        if exchanges and v["exch"] not in exchanges:
            continue
        if code in _zombie:
            continue
        px = _last_close(code) or U.REF_PRICE.get(code) or 0
        if px <= 0:
            continue
        sp = E.spec(code, px)
        m, mult = sp["mult"], sp["mult"]
        notional = px * mult
        limit_loss = notional * sp["limit"]
        # ⚠ 曾用 sp["margin_rate"]（交易所基准），而 fit / plan 用
        #   E.firm_margin_rate（公司实收）——玉米实测 10% vs 15%，
        #   1 手保证金 2,184 vs 3,278，可开手数差 50%。统一到公司实收。
        _mg_rate = E.firm_margin_rate(sp) if sp else sp["margin_rate"]
        margin = notional * _mg_rate
        atr = sp["atr"]
        stop_w = atr * st["stop_mult"]
        # 按风险预算能开几手
        # ⚠ 曾用 stop_w（= atr × 风格 stop_mult，波段 1.8×），而 fit / plan /
        #   pretrade_gate 用 1×ATR 作 1 手止损额 —— JD 因此 fit 给 2.77 手、
        #   screener 只给 1 手。统一按 1×ATR 折算，与纪律层同源。
        _stop1 = atr * mult
        qty = int(equity * risk // _stop1) if _stop1 > 0 else 0
        # 实际能开几手（受保证金上限约束）
        # ⚠ 曾用 sp["max_qty"]（engine.dyn_max_qty 固定 30%），而 fit / scan 用
        #   cfg["fit_margin_cap"]（默认 40%）—— JD 在 fit 里 3.20 手、在 screener
        #   里只有 1 手，差 3 倍。统一到同一口径。
        try:
            _mg_cap = float((E.load_config() or {}).get("fit_margin_cap") or 0.40)
        except Exception:
            _mg_cap = 0.40
        _mg1 = notional * _mg_rate
        _q_mg = int(equity * _mg_cap // _mg1) if _mg1 > 0 else 0
        real_qty = min(max(1, qty), max(1, _q_mg)) if qty >= 1 else 0
        ok_granular = qty >= min_qty           # 能否分批
        ok_limit = limit_loss / equity <= max_limit_pct
        ok_notional = notional / equity <= 1.0
        score = limit_loss / equity
        rows.append(dict(code=code, name=v["name"], exch=v["exch"],
                         sector=v["sector"], px=px, mult=mult,
                         notional=notional, notional_x=notional / equity,
                         margin=margin, margin_pct=margin / equity,
                         limit=sp["limit"], limit_loss=limit_loss,
                         limit_pct=limit_loss / equity,
                         atr=atr, stop_w=stop_w, qty=qty, real_qty=real_qty,
                         granular=ok_granular, ok_limit=ok_limit,
                         ok_notional=ok_notional,
                         fit=all([ok_granular, ok_limit, ok_notional]),
                         score=score,
                         reason=_why(ok_notional, ok_limit, ok_granular,
                                     notional / equity, limit_loss / equity, qty)))
    rows.sort(key=lambda r: r["score"])
    return rows[:top] if top else rows


def _why(ok_n, ok_l, ok_g, nx, lp, qty):
    if not ok_n:
        return f"1手名义 = 账户 {nx:.2f}×，超过本金"
    if not ok_l:
        return f"1个停板 = 账户 {lp*100:.1f}%，过粗"
    if not ok_g:
        return f"风险预算下仅 {qty} 手，无法分批"
    return "合适"


# ---------------------------------------------------------------- 价差/套利
def spread_plan(a, b, style="swing", equity=E.DEFAULT_EQUITY,
                ratio_a=1, ratio_b=1, pa=None, pb=None):
    """
    价差交易风控（做多价差 / 做空价差）
      ratio_a/ratio_b 为手数配比（按名义或按相关性中性化）
    """
    # ⚠ 原先 A/B 腿价格只取 pa/pb 或 U.REF_PRICE（静态），沪镍腿名义 123,460，
    #   与真实收盘 117,330 差 5.2%，导致双边保证金与停板损失虚高。
    #   改为走 E.px_of 统一取价（实时 > 日线收盘 > 静态），并记录来源。
    _pa, _sa = E.px_of(a, pa)
    _pb, _sb = E.px_of(b, pb)
    sa, sb = E.spec(a, _pa or U.REF_PRICE.get(a) or 0), E.spec(b, _pb or U.REF_PRICE.get(b) or 0)
    na = sa["px"] * sa["mult"] * ratio_a
    nb = sb["px"] * sb["mult"] * ratio_b
    # ★ 用真实实测相关性；同时算常态与压力两情景
    try:
        import correlation as CR
        rho = CR.corr(a, b) if CR.real(a, b) else U.corr(a, b)
        rho_stress = CR.corr(a, b, "stress") if CR.real(a, b) else rho
        rho_src = "实测" if CR.real(a, b) else "经验"
    except Exception:
        rho, rho_stress, rho_src = U.corr(a, b), U.corr(a, b), "经验"
    # 价差波动率：σ_spread = sqrt(σa² + σb² − 2ρσaσb)（按名义金额）
    vol_a = na * sa["atr_pct"]
    vol_b = nb * sb["atr_pct"]
    var = vol_a ** 2 + vol_b ** 2 - 2 * rho * vol_a * vol_b
    sig = var ** 0.5 if var > 0 else 0.0
    # 双边保证金（部分所有组合保证金优惠，此处保守按全额）
    margin = na * sa["margin_rate"] + nb * sb["margin_rate"]
    # 极端：停板同步反向
    worst = na * sa["limit"] + nb * sb["limit"]
    # 价差止损建议：2 × σ_spread
    stop_amt = 2 * sig
    return dict(a=a, b=b, name_a=sa["name"], name_b=sb["name"],
                ratio=(ratio_a, ratio_b), rho=rho, rho_stress=rho_stress,
                rho_src=rho_src, px_src_a=_sa, px_src_b=_sb,
                notional_a=na, notional_b=nb, sigma=sig,
                sigma_pct=sig / equity, stop_amt=stop_amt,
                stop_pct=stop_amt / equity, margin=margin,
                margin_pct=margin / equity, worst=worst,
                worst_pct=worst / equity,
                hedge_ratio=(vol_a / vol_b) if vol_b else 1.0,
                sigma_stress=(vol_a**2 + vol_b**2 - 2*rho_stress*vol_a*vol_b)**0.5
                             if (vol_a**2 + vol_b**2 - 2*rho_stress*vol_a*vol_b) > 0 else 0.0,
                note=_spread_note(rho, sig / equity, worst / equity, rho_src))


def _spread_note(rho, sig_pct, worst_pct, src="经验"):
    n = []
    if rho >= 0.8:
        n.append(f"相关性 {rho:.2f} 高，价差波动被大幅对冲，风险低于单边")
    elif rho >= 0.5:
        n.append(f"相关性 {rho:.2f} 中等，有一定对冲效果")
    else:
        n.append(f"相关性仅 {rho:.2f}，对冲效果有限，接近两个独立单边")
    n.append(f"相关性来源：{src}")
    n.append(f"价差日波动约账户 {sig_pct*100:.2f}%")
    if worst_pct > 0.20:
        n.append(f"⚠ 双边停板极端损失 {worst_pct*100:.0f}%，需降手数")
    return "；".join(n)


# ---------------------------------------------------------------- 盈亏平衡
def breakeven(symbol, side="long", entry=None, qty=1, equity=E.DEFAULT_EQUITY,
              order_type="market", fee_rate=None, close_today=1.0):
    """
    盈亏平衡价：覆盖双边手续费 + 进场滑点 + 出场滑点
    """
    import market as M
    import slippage as SL
    # ⚠ 传具体合约（NI2612）会 KeyError: 未知品种 ——
    #   plan / open / contract 都支持 NI2612，唯独这里只认品种代码，
    #   跨模块不一致。这里做一次合约 → 品种归一化。
    try:
        import contract as C
        _p = C.parse_code(symbol)
        if _p and _p.get("ok") and _p.get("base"):
            symbol = _p["base"]
    except Exception:
        pass
    px = entry or U.REF_PRICE.get(symbol) or 0
    sp = E.spec(symbol, px)
    mult = sp["mult"]
    fr = fee_rate if fee_rate is not None else E.FEE_RATE
    # 固定制（元/手）优先 —— 结算单实测校准，比例制对沪镍会高估 3.74 倍
    _per_lot = E.fee_per_lot_for(symbol)
    if _per_lot is not None:
        fee_in = _per_lot * qty
        fee_out = _per_lot * qty * close_today
    else:
        fee_in = px * mult * qty * fr
        fee_out = px * mult * qty * fr * close_today
    sl_in = SL.predict(symbol, order_type, qty=qty, level="med")["amount"]
    sl_out = SL.predict(symbol, "exit", qty=qty, level="med")["amount"]
    total = fee_in + fee_out + sl_in + sl_out
    per_unit = total / (mult * qty)
    be = px + per_unit if side == "long" else px - per_unit
    # 需要多少 tick 才回本
    ticks = per_unit / sp["tick"]
    # 相当于多少 ATR
    atr_ratio = per_unit / sp["atr"] if sp["atr"] else 0
    return dict(symbol=symbol, name=sp["name"], px=px, qty=qty, side=side,
                fee_in=fee_in, fee_out=fee_out, slip_in=sl_in, slip_out=sl_out,
                total_cost=total, cost_pct=total / equity,
                be_price=be, be_delta=per_unit,
                ticks=ticks, atr_ratio=atr_ratio, tick=sp["tick"],
                min_move_needed=f"{ticks:.1f} 个最小变动（{per_unit:,.1f} 元/{sp['unit']}）",
                note=_be_note(ticks, atr_ratio, total / equity, close_today))


def _be_note(ticks, atr_ratio, cost_pct, close_today):
    n = [f"需走出 {ticks:.1f} 个最小变动才回本"]
    if atr_ratio > 0.15:
        n.append(f"相当于 {atr_ratio*100:.0f}% 的 ATR —— 摩擦成本偏高，"
                 f"日内频繁交易会被吃掉")
    if close_today > 1:
        n.append(f"⚠ 该品种平今仓手续费 {close_today:.0f} 倍，日内成本显著上升")
    n.append(f"单笔摩擦成本占账户 {cost_pct*100:.3f}%")
    return "；".join(n)


# ---------------------------------------------------------------- 期望值与凯利
def kelly(winrate, rr, equity=E.DEFAULT_EQUITY, fraction=0.25,
          risk_pct=None, stop_w=1.0, mult=1.0, symbol="", qty_cap=None):
    """
    凯利公式：f* = (p·b − q) / b   （b = 盈亏比）
    返回完整凯利、分数凯利、建议手数
    """
    p, b = winrate, rr
    q = 1 - p
    full = (p * b - q) / b if b else 0
    # 期望值（以每单位风险计）
    ev = p * b - q
    # 建议：分数凯利 × 账户，转成手数
    k = max(0.0, full) * fraction
    qty, capped = 0, False
    risk_amt = equity * k
    if stop_w and mult and stop_w * mult > 0:
        qty = int(risk_amt // (stop_w * mult))
        cap = qty_cap
        if cap is None and symbol:
            try:
                cap = E.spec(symbol, U.REF_PRICE.get(symbol) or 0)["max_qty"]
            except Exception:
                cap = None
        if cap and qty > cap:
            qty, capped = cap, True
    qty = max(0, qty)
    # 破产临界：连亏多少笔本金减半（按每笔风险 k）
    import math
    if k > 0:
        n_half = math.log(0.5) / math.log(1 - k) if k < 1 else None
    else:
        n_half = None
    return dict(symbol=symbol, winrate=p, rr=b, ev=ev, full_kelly=full, fraction=fraction,
                suggested=k, suggested_pct=k * 100, qty=qty,
                ev_positive=ev > 0,
                n_lose_to_half=n_half, capped=capped,
                note=_kelly_note(ev, full, k, n_half, p, b, capped, qty))


def _kelly_note(ev, full, k, n_half, p, b, capped=False, qty=0):
    if ev <= 0:
        return (f"⚠ 期望值 {ev:+.3f}R ≤ 0 —— 胜率 {p*100:.0f}% × 盈亏比 {b:.1f} "
                f"的组合长期必亏，不应开仓（凯利给出 0 仓位，这就是答案）")
    fr_pct = f"{k/full*100:.0f}" if full else "0"
    n = [f"期望 {ev:+.3f}R/笔，完整凯利 {full*100:.1f}%，"
         f"建议（{fr_pct}% 分数）单笔风险 {k*100:.2f}%"]
    if n_half:
        n.append(f"按此仓位，连续亏损约 {n_half:.0f} 笔本金减半")
    if capped:
        n.append(f"⚠ 凯利算出 {qty} 手已达该品种硬上限，实际风险低于建议值——"
                 f"说明该品种颗粒度对账户偏粗")
    if full > 0.25:
        n.append("⚠ 完整凯利过高，实际必须用分数凯利（1/4 或更小），"
                 "因为胜率与盈亏比都是估计值，且分布非正态")
    return "；".join(n)


# ---------------------------------------------------------------- 盘口流动性
def depth_check(symbol, quote, style="intraday", equity=E.DEFAULT_EQUITY):
    """
    盘口流动性检查：用买卖价差估算即时成交成本
      市价单滑点 ≈ 价差/2 + 冲击成本（手数越大越高）
    返回动态止损与手数建议
    """
    sp = E.spec(symbol, quote.get("last") or U.REF_PRICE.get(symbol) or 0)
    bid, ask = quote.get("bid") or 0, quote.get("ask") or 0
    px = quote.get("last") or 0
    if not (bid and ask and px) or ask < bid:
        return dict(ok=False, msg="未获取到有效买卖价（该品种可能不支持或已收盘）")
    spread = ask - bid
    spread_ticks = spread / sp["tick"]
    mid = (ask + bid) / 2
    spread_bp = spread / mid * 10000
    atr = sp["atr"]
    st = E.STYLES[style]
    base_stop = atr * st["stop_mult"]
    # 价差 > 0.5 tick 视为流动性偏差，止损需放宽
    extra = max(0.0, spread - sp["tick"]) * 1.5
    dyn_stop = base_stop + extra
    # 单笔风险预算固定时，止损变宽 → 手数变小
    risk_amt = equity * st["max_risk"]
    qty_base = int(risk_amt // (base_stop * sp["mult"])) if base_stop else 0
    qty_dyn = int(risk_amt // (dyn_stop * sp["mult"])) if dyn_stop else 0
    # 冲击成本：按日成交量粗估（>1% 日成交即难以全身而退）
    vol = quote.get("volume") or 0
    impact = ""
    if vol:
        share = sp["mult"] / vol * 100 if vol else 0
        impact = f"1 手占当日成交量 {share:.3f}%"
        if share > 0.5:
            impact += " ⚠ 冲击成本高，宜用限价分批"
    level = "优" if spread_ticks <= 1 else ("中" if spread_ticks <= 3 else "差")
    return dict(ok=True, symbol=symbol, name=sp["name"], px=px, bid=bid, ask=ask,
                spread=spread, spread_ticks=spread_ticks, spread_bp=spread_bp,
                level=level, base_stop=base_stop, dyn_stop=dyn_stop,
                extra=extra, qty_base=qty_base, qty_dyn=qty_dyn,
                impact=impact,
                note=_depth_note(level, spread_ticks, spread_bp,
                                 base_stop, dyn_stop, qty_base, qty_dyn))


def _depth_note(level, st_ticks, bp, b0, b1, q0, q1):
    n = [f"盘口价差 {st_ticks:.1f} tick（{bp:.1f} 基点），流动性{level}"]
    if level == "差":
        n.append("⚠ 价差过大：市价单成交成本高，应改用限价单；"
                 "且止损单触发后滑点会更大")
    if q1 < q0:
        n.append(f"止损从 {b0:,.0f} 放宽到 {b1:,.0f}（含价差缓冲），"
                 f"手数相应从 {q0} 降到 {q1}")
    else:
        n.append(f"止损 {b1:,.0f}，手数 {q1} 手，价差影响可忽略")
    return "；".join(n)
