# -*- coding: utf-8 -*-
"""
高级风控功能（第一梯队）

  1. tech_verify    —— 技术指标评级的历史验证（这套权重到底准不准）
  2. volcone        —— 波动率锥（波动率环境的分位判断）
  3. risk_budget    —— 多持仓风险预算分配
  4. stop_trail     —— 移动止损状态机（可持久化）

设计原则：
  ⚠ 所有回测/验证类计算必须杜绝未来函数 —— 第 i 天的信号只能用
    第 i 天及之前的数据算，收益取第 i 天之后。这里的切片写法是
    rows[:i+1] 算信号、rows[i+k]['close'] 算收益，两者不重叠。
"""
import os
import math

import history as H
import technicals as T
import engine as E


# ============================================================ 1. 评级历史验证
# 评级分档阈值，与 technicals.analyze 的 verdict 保持一致
def _bucket(total):
    if total >= 50:
        return "强烈看多"
    if total >= 20:
        return "看多"
    if total > -20:
        return "中性"
    if total > -50:
        return "看空"
    return "强烈看空"


def tech_verify(rows, forward=5, step=1, max_bars=400, min_bars=120,
                verbose=False):
    """
    滚动回测 tech 评级：历史上每一天算一次评级，看之后 N 日收益。

    ⚠ 为什么必须用 rows[:i+1] 切片而不是整段算：
       technicals.analyze 会用最新的 MA/MACD/ATR，若直接传全量 rows，
       第 i 天的"评级"其实包含了第 i 天之后的K线 —— 这是典型的未来函数，
       回测胜率会虚高到离谱（实测能到 80%+，全部是假的）。
       这里逐日切片，虽然慢 O(n²)，但结果可信。

    ⚠ ATR 逐日预算：analyze 内部会调 H.atr(rows,14) 重算整条序列，
       在 O(n²) 循环里会被放大成 O(n³)。这里用 atr_series 一次算好，
       通过 atr_override 传入，避免重复计算。

    forward  前瞻天数
    step     采样步长（1=每天，2=隔天… 越大越快）
    max_bars 最多回测最近多少天（控制耗时）
    """
    if not rows or len(rows) < min_bars:
        return None

    n = len(rows)
    # 起点：保证有足够的历史给指标预热
    start = max(min_bars, n - max_bars)
    # 终点：保证有 forward 天前瞻收益
    end = n - forward

    # 预算整条 ATR 序列，逐日取用
    atr_pairs = H.atr_series(rows, 14)
    atr_map = {d: v for d, v in atr_pairs}

    recs = []
    for i in range(start, end, max(1, step)):
        try:
            r = T.analyze(rows[:i + 1],
                          atr_override=atr_map.get(rows[i]["date"]))
        except Exception:
            continue
        if not r or r.get("total") is None:
            continue
        px0 = float(rows[i]["close"])
        px1 = float(rows[i + forward]["close"])
        if px0 <= 0:
            continue
        ret = (px1 - px0) / px0
        recs.append(dict(date=rows[i]["date"], total=r["total"],
                         bucket=_bucket(r["total"]),
                         adx=r.get("adx"), px=px0, fwd_ret=ret))

    if len(recs) < 30:
        return None

    return _summarize(recs, forward)


def _summarize(recs, forward):
    """按评级分档汇总胜率、平均收益、盈亏比

    ⚠ 必须做基准对比，否则会得出完全错误的结论：
      实测沪镍最近 500 个交易日处于下跌段，样本期内【任何】时刻
      买入并持有 N 日的平均收益就是负的（约 -0.6%/5日）。
      此时"看多信号平均 -0.57%"看起来是彻底失效，但它其实跑赢了
      同期基准约 +0.3 个百分点 —— 指标并非无效，只是无法逆转单边下跌。
      只看绝对收益会把"样本期方向"误判成"指标能力"，必须减基准看超额。
    """
    # 空头方向收益取反：看空评级下，价格下跌才是"对"
    def adj(r):
        return -r["fwd_ret"] if r["bucket"] in ("看空", "强烈看空") else r["fwd_ret"]

    # 基准：样本期内任意时刻"买入持有"的平均前瞻收益
    base_long = sum(r["fwd_ret"] for r in recs) / len(recs)
    # 看多的比较基准是做多；看空的比较基准是做空（即 -base_long）
    def base_of(r):
        return -base_long if r["bucket"] in ("看空", "强烈看空") else base_long

    buckets = ["强烈看多", "看多", "中性", "看空", "强烈看空"]
    out = {}
    for b in buckets:
        sub = [r for r in recs if r["bucket"] == b]
        if not sub:
            out[b] = None
            continue
        wins = [r for r in sub if adj(r) > 0]
        losses = [r for r in sub if adj(r) <= 0]
        avg_w = sum(adj(r) for r in wins) / len(wins) if wins else 0.0
        avg_l = sum(adj(r) for r in losses) / len(losses) if losses else 0.0
        avg = sum(adj(r) for r in sub) / len(sub)
        b0 = -base_long if b in ("看空", "强烈看空") else base_long
        out[b] = dict(
            n=len(sub),
            win_rate=len(wins) / len(sub),
            avg_ret=avg,
            avg_win=avg_w,
            avg_loss=avg_l,
            base=b0,
            excess=avg - b0,          # 超额收益：这才是指标的真实贡献
            pf=(avg_w * len(wins)) / (abs(avg_l) * len(losses))
               if losses and avg_l != 0 else None,
        )

    # 只统计有方向的信号（排除中性）
    directional = [r for r in recs if r["bucket"] != "中性"]
    d_wins = [r for r in directional if adj(r) > 0]
    d_avg = (sum(adj(r) for r in directional) / len(directional)
             if directional else 0.0)
    # 方向性基准：做多与做空信号各自对应不同基准，按占比加权
    if directional:
        nl = sum(1 for r in directional
                 if r["bucket"] not in ("看空", "强烈看空"))
        ns = len(directional) - nl
        d_base = (nl * base_long + ns * (-base_long)) / len(directional)
    else:
        d_base = 0.0

    # IC：评级总分与前瞻收益的相关
    # ⚠ v2.26.0 口径修正：total 是带方向的（看多为正、看空为负），
    #   必须配「原始前瞻收益」才是方向 IC。原来用 adj()（把看空收益取反）
    #   会把「看空信号 + 下跌」这个正确预测算成负相关，IC 符号整体反转。
    #   adj() 仍用于上面的胜率/超额统计（那里需要把下跌折算成盈利），
    #   两者用途不同，不能混用。实测 NI：方向 IC -0.065，旧口径 +0.035。
    ic = _pearson([r["total"] for r in directional],
                  [r["fwd_ret"] for r in directional])

    # 极端信号（|total|>=50）单独看
    extreme = [r for r in directional if abs(r["total"]) >= 50]
    e_wins = [r for r in extreme if adj(r) > 0]
    e_avg = (sum(adj(r) for r in extreme) / len(extreme)) if extreme else 0.0
    if extreme:
        enl = sum(1 for r in extreme
                  if r["bucket"] not in ("看空", "强烈看空"))
        e_base = (enl * base_long + (len(extreme) - enl) * (-base_long)) \
            / len(extreme)
    else:
        e_base = 0.0

    return dict(
        forward=forward, n=len(recs),
        base_long=base_long,
        buckets=out,
        directional=dict(
            n=len(directional),
            win_rate=len(d_wins) / len(directional) if directional else 0.0,
            avg_ret=d_avg, base=d_base, excess=d_avg - d_base,
        ),
        extreme=dict(
            n=len(extreme),
            win_rate=len(e_wins) / len(extreme) if extreme else 0.0,
            avg_ret=e_avg, base=e_base, excess=e_avg - e_base,
        ) if extreme else None,
        ic=ic,
        recs=recs,
    )


def _pearson(xs, ys):
    n = len(xs)
    if n < 10:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


# ============================================================ 2. 波动率锥
def volcone(rows, windows=(5, 10, 20, 60)):
    """
    波动率锥：不同持有期的已实现波动率，各自的历史分位。

    ⚠ 为什么用"分位"而不是绝对值：
      ATR=2099 本身没有意义 —— 沪镍 2020 年 ATR 1500 就算极高，
      2022 年 ATR 3000 才算高。同一个数值在不同年份代表完全不同的
      波动率环境。止损宽度应随环境调整，而不是永远一个宽法。
    """
    if not rows or len(rows) < 120:
        return None

    closes = [float(r["close"]) for r in rows]
    n = len(closes)

    # 对数收益率
    rets = []
    for i in range(1, n):
        if closes[i - 1] > 0 and closes[i] > 0:
            rets.append(math.log(closes[i] / closes[i - 1]))
    if len(rets) < 120:
        return None

    def realized_std(k):
        """过去 k 日的已实现波动率（年化）"""
        if len(rets) < k:
            return None
        seg = rets[-k:]
        m = sum(seg) / k
        var = sum((x - m) ** 2 for x in seg) / max(1, k - 1)
        return math.sqrt(var) * math.sqrt(252)

    out = []
    for w in windows:
        # 该窗口的历史序列（滚动）
        hist = []
        for i in range(w, len(rets)):
            seg = rets[i - w:i]
            m = sum(seg) / w
            var = sum((x - m) ** 2 for x in seg) / max(1, w - 1)
            hist.append(math.sqrt(var) * math.sqrt(252))
        if len(hist) < 60:
            continue
        cur = realized_std(w)
        if cur is None:
            continue
        below = sum(1 for v in hist if v <= cur)
        srt = sorted(hist)
        out.append(dict(
            window=w,
            cur=cur,
            pct=below / len(hist),
            median=srt[len(hist) // 2],
            p25=srt[int(len(hist) * 0.25)],
            p75=srt[int(len(hist) * 0.75)],
            min=srt[0], max=srt[-1],
        ))

    if not out:
        return None

    # ATR 分位（与 history.atr_percentile 同口径）
    ap = H.atr_percentile(rows, 14)

    # 综合判断：取各窗口分位中位数
    pcts = [o["pct"] for o in out]
    pcts.sort()
    mid_pct = pcts[len(pcts) // 2]

    if mid_pct >= 0.80:
        regime, advice = "极高波动", "止损需放宽、仓位下调（同手数风险显著放大）"
    elif mid_pct >= 0.60:
        regime, advice = "偏高波动", "按常规或略放宽止损，勿加仓"
    elif mid_pct >= 0.40:
        regime, advice = "中性波动", "常规止损宽度即可"
    elif mid_pct >= 0.20:
        regime, advice = "偏低波动", "可适度收紧止损，突破易出趋势"
    else:
        regime, advice = "极低波动", "警惕波动率压缩后的爆发（宜用小仓试探）"

    return dict(windows=out, atr=ap, mid_pct=mid_pct,
                regime=regime, advice=advice, bars=n)


# ============================================================ 3. 风险预算分配
def risk_budget(equity=None, total_risk_pct=0.02, sector_cap_pct=0.03,
                price_map=None):
    """
    多持仓的风险预算分配。

    ⚠ 解决的实际问题：单笔按 1~2% 风险算手数，但 5 笔同向持仓叠加后
      实际风险可能是 10% —— 而且同板块品种高度相关，不能简单相加。
      这里按【相关性折算后的组合风险】给出每笔占比与调整建议。

    total_risk_pct  账户级总风险预算（默认 2%）
    sector_cap_pct  单一板块风险上限（默认 3%）
    """
    import market
    cfg = E.load_config()
    eq = equity or cfg.get("equity", E.DEFAULT_EQUITY)

    pos = E.load_positions()
    if not pos:
        return None

    pm = price_map or {}
    items = []
    for p in pos:
        try:
            pxl = pm.get(p["symbol"])
            if not pxl:
                c = market.cached_price(p["symbol"])
                pxl = (c or {}).get("px")
            if not pxl:
                pxl = p.get("entry")
            sp = E.spec(p["symbol"], pxl)
        except Exception:
            continue
        px = pxl or p.get("entry") or 0
        m = sp["mult"]
        # ⚠⚠ 口径修正：原用 |现价 - 当前止损|，多单浮盈越大这个值越大，
        #   于是"赚得越多 → 系统说风险越大 → 建议砍掉最赚钱的仓位"。
        #   实测：CU 入场 76,000 / 止损 74,000（计划风险 2,000/手），
        #   涨到 109,420 后被算成风险 531,300 元 = 账户 53%，建议"减到 1 手"。
        #   风险预算分配看的是【初始风险】= |入场 - 初始止损|，开仓即锁定，
        #   与之后价格走到哪无关。与 engine.position_state 的 R 口径保持一致。
        stop = p.get("stop") or 0
        stop0 = p.get("stop0") or stop
        entry = p.get("entry") or 0
        if stop0 and entry:
            per_unit = abs(entry - stop0)      # 初始风险（预算口径，固定值）
        elif stop:
            per_unit = abs(entry - stop)       # 无 stop0 时退回当前止损
        else:
            per_unit = 0.0
        risk_amt = per_unit * m * p["qty"]
        items.append(dict(
            id=p["id"], symbol=p["symbol"], name=sp["name"],
            side=p["side"], sector=sp.get("sector", ""),
            qty=p["qty"], px=px, stop=stop,
            risk_amt=risk_amt,
            risk_pct=risk_amt / eq if eq else 0.0,
            notional=px * m * p["qty"],
        ))

    if not items:
        return None

    total_risk = sum(i["risk_amt"] for i in items)
    budget_amt = eq * total_risk_pct

    # 相关性折算：同板块视为高相关（0.7），异板块用实际相关或 0.2
    sectors = {}
    for i in items:
        sectors.setdefault(i["sector"] or "其他", []).append(i)

    sector_risk = {}
    for s, arr in sectors.items():
        # 同板块内：rho=0.7 折算（sqrt 口径）
        ind = sum(a["risk_amt"] for a in arr)
        rho = 0.7
        # ⚠⚠ 公式修正：原写 ind·sqrt(1+(n−1)ρ)，漏除以 n。
        #    等权等波动下，组合风险 σ_p = σ·sqrt(n + n(n−1)ρ)，而 ind = n·σ，
        #    故 组合风险 = ind·sqrt((1+(n−1)ρ)/n)。
        #    原式的两个硬伤（实测 n=3,ρ=0.7 → 23,253 vs 应有 13,425，高估 73%）：
        #      · ρ=1 完全相关：原 5,196，应 3,000 —— 完全相关必须等于简单相加
        #      · ρ=0 完全无关：原 3,000，应 1,732（= σ·√n）
        #    后果：系统性高估组合风险 → 触发本不该有的"必须减仓"。
        n_ = len(arr)
        combined = (ind * math.sqrt((1 + (n_ - 1) * rho) / n_)
                    if n_ > 1 else ind)
        sector_risk[s] = dict(raw=ind, combined=combined, n=len(arr),
                              items=[a["id"] for a in arr])

    # 跨板块：rho=0.2
    cross = [v["combined"] for v in sector_risk.values()]
    port_risk = (sum(v ** 2 for v in cross)
                 + 2 * 0.2 * sum(cross[i] * cross[j]
                                 for i in range(len(cross))
                                 for j in range(i + 1, len(cross)))) ** 0.5 \
        if cross else 0.0
    port_risk = port_risk or total_risk

    # 建议
    advice = []
    if port_risk > budget_amt * 1.5:
        # ⚠ 原文案"超出预算 X 元的 1.5 倍"易被读成"超出部分=1.5倍预算"（即 2.5 倍），
        #   而判断条件是 port_risk > 1.5×budget。统一成"达到预算的 N 倍"。
        advice.append(
            f"组合风险 {port_risk:,.0f} 元（{port_risk/eq*100:.2f}%）"
            f" 达到预算 {budget_amt:,.0f} 元的 {port_risk/budget_amt:.2f} 倍"
            f"（阈值 1.5 倍）—— 必须减仓")
    elif port_risk > budget_amt:
        advice.append(
            f"组合风险 {port_risk:,.0f} 元（{port_risk/eq*100:.2f}%）"
            f" 略超预算 {budget_amt:,.0f} 元 —— 建议压缩至 {total_risk_pct*100:.0f}% 内")
    else:
        advice.append(
            f"组合风险 {port_risk:,.0f} 元（{port_risk/eq*100:.2f}%）"
            f" 在预算 {budget_amt:,.0f} 元（{total_risk_pct*100:.0f}%）内 ✅")

    for s, v in sector_risk.items():
        cap = eq * sector_cap_pct
        # ⚠ 单笔不构成"叠加"：1 笔时谈"同板块同向加杠杆"无意义，
        #   此前 n=1 也会报，属于误报。
        if v["combined"] > cap and v["n"] >= 2:
            advice.append(
                f"板块【{s}】{v['n']} 笔折算风险 {v['combined']:,.0f} 元"
                f" 超上限 {cap:,.0f} 元 —— 同板块同向等于加杠杆，建议减至 1 笔")

    # 若超预算，给出每笔的目标手数（等比压缩）
    scale = 1.0
    if port_risk > budget_amt:
        scale = budget_amt / port_risk
    for i in items:
        i["target_qty"] = max(1, int(i["qty"] * scale)) if scale < 1 else i["qty"]
        i["cut"] = i["qty"] - i["target_qty"]

    return dict(equity=eq, total_risk_pct=total_risk_pct,
                sector_cap_pct=sector_cap_pct,
                budget_amt=budget_amt,
                items=items,
                total_risk=total_risk,
                port_risk=port_risk,
                port_risk_pct=port_risk / eq if eq else 0.0,
                sectors=sector_risk,
                scale=scale, advice=advice)


# ============================================================ 4. 移动止损状态机
def trail_state(pos, px):
    """
    移动止损状态：给出"已移到哪、下一步该移到哪"。

    ⚠ 为什么必须持久化：
      原 watch 每次都建议"浮盈 1R → 止损移到成本价"，但移没移、
      移到哪系统不记得，下次打开还是同一句 —— 盯盘命令变成了复读机。
      这里把移动记录写进 position['trail']，状态机才有意义。

    阶梯规则（只上移，不下移）：
      1R → 移至成本价（保本）
      2R → 移至 +1R
      3R → 移至 +2R
      以此类推，锁定 1R 的间距
    """
    entry = pos.get("entry") or 0
    # ⚠ fallback 只能是 stop：opened_price 在 open_position 里存的是
    #   entry 而非止损，用它当初始止损会让 r_unit 归零。
    stop0 = pos.get("stop0") or pos.get("stop")
    cur_stop = pos.get("stop")
    # ⚠ 没设止损就谈不上"移动止损"。旧写法 or 0 兜底后
    #   r_unit = |entry - 0| = entry（一个巨大值），于是算出
    #   荒谬的"初始 0 / 保本"，把"根本没有止损"伪装成"止损设在 0"。
    #   缺 stop 一律返回 None，让上层不显示这行。
    if not isinstance(stop0, (int, float)) or not isinstance(cur_stop, (int, float)):
        return None
    qty = pos.get("qty") or 0
    # 初始风险 R（按价格单位）
    r_unit = abs(entry - stop0)
    if r_unit <= 0:
        return None

    side = pos.get("side", "long")
    if side == "long":
        profit_unit = px - entry
    else:
        profit_unit = entry - px
    r_mult = profit_unit / r_unit

    # 已锁定的 R 数（按当前止损反推）
    if side == "long":
        locked_r = (cur_stop - entry) / r_unit
    else:
        locked_r = (entry - cur_stop) / r_unit
    locked_r = max(0.0, locked_r)

    # 目标层级：floor(r_mult) 但若 <1 则不触发
    target_r = math.floor(r_mult) if r_mult >= 1.0 else 0
    # 只允许上移：目标不超过已锁定
    if target_r <= locked_r:
        next_stop = None
        action = (f"持有中 {r_mult:+.2f}R，止损 {cur_stop:,.0f} 不变"
                  f"（已锁定 {locked_r:.0f}R）")
    else:
        if side == "long":
            next_stop = entry + target_r * r_unit
        else:
            next_stop = entry - target_r * r_unit
        action = (f"🔒 浮盈 {r_mult:.2f}R → 止损应由 {cur_stop:,.0f} "
                  f"上移至 {next_stop:,.0f}（锁定 {target_r:.0f}R）")

    hist = pos.get("trail") or []
    # locked_r == 0 表示"止损在成本价"，即保本。显示成"锁定 0R"会让
    # 用户以为没锁住任何东西，实际这是移动止损的第一级目标。
    locked_txt = "保本" if locked_r <= 0.001 else f"锁定 {locked_r:.0f}R"
    return dict(
        id=pos.get("id"), entry=entry, stop0=stop0, cur_stop=cur_stop,
        r_unit=r_unit, r_mult=r_mult, locked_r=locked_r,
        locked_txt=locked_txt,
        target_r=target_r, next_stop=next_stop,
        action=action, hist=hist,
        need_move=next_stop is not None,
    )


def apply_trail(pid, new_stop, note=""):
    """
    记录一次止损移动。返回 (pos, err)

    ⚠ 只接受"有利方向"的移动 —— 多单止损只能上调、空单只能下调。
      反方向移动等于扩大风险，直接拒绝并说明。这是移动止损的
      核心纪律，系统不能在这一点上让步。
    """
    rows = E.load_positions()
    pos = None
    for r in rows:
        if r.get("id") == pid:
            pos = r
            break
    if pos is None:
        return None, f"未找到持仓 #{pid}"

    old = pos.get("stop") or 0
    side = pos.get("side", "long")
    if side == "long" and new_stop <= old:
        return None, (f"❌ 拒绝：多单止损只能上移。"
                      f"当前 {old:,.0f} → 拟改 {new_stop:,.0f} 是下移")
    if side == "short" and new_stop >= old:
        return None, (f"❌ 拒绝：空单止损只能下移。"
                      f"当前 {old:,.0f} → 拟改 {new_stop:,.0f} 是上移")

    # 首次移动时固化初始止损
    if not pos.get("stop0"):
        pos["stop0"] = old
    pos["stop"] = new_stop
    hist = pos.get("trail") or []
    hist.append(dict(
        at=E.now().strftime("%Y-%m-%d %H:%M"),
        frm=old, to=new_stop, note=note))
    pos["trail"] = hist
    E.save_positions(rows)
    return pos, None
