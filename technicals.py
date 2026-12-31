# -*- coding: utf-8 -*-
"""
技术指标与多空权重评级
======================

设计目标
--------
单一指标容易被骗：KDJ 在强趋势里会长期超买却继续涨，MACD 在震荡市里反复金叉死叉。
所以这里不用「某个指标金叉了就做多」，而是：

    把价格从【多个独立维度】分别打分（每个维度 -100 ~ +100），
    再按权重合成一个总分，给出做多/做空权重。

八个维度（权重见 WEIGHTS，会随 ADX 动态调整）：

  1. trend  均线趋势    —— 5/10/20/40/60/90/120/180 排列 + 价格位置 + 斜率（趋势为王）
  2. macd   MACD        —— 金叉死叉 + 零轴位置 + 柱状体动能
  3. sr     支撑压力    —— 把均线当动态支撑压力：回调到向上均线做多，反弹到向下均线做空
  4. kdj    KDJ         —— K/D 交叉方向为主，超买超卖作为「反转警告」衰减主信号
  5. rsi    RSI         —— 多周期超买超卖 + 背离
  6. boll   布林带      —— %B 位置 + 带宽收敛/扩张
  7. vol    量能持仓    —— 量比 + 增仓/减仓方向（判断是谁在推动价格）
  8. osc    其他摆荡    —— CCI / 威廉 / OBV / DMI-ADX 合成

⚠ 关键设计：超买超卖的正确用法
--------------------------------
新手最容易犯的错：看到 KDJ>80 就做空。但在强趋势里超买可以持续数月。
所以这里把超买超卖定义成【对主信号的衰减】，而不是【独立的方向信号】：

    KDJ 金叉（看多）+ K>80（超买）→ 做多分打折，但不翻空
    KDJ 死叉（看空）+ K<20（超卖）→ 做空分打折，但不翻多

⚠ 关键设计：ADX 动态调权
------------------------
ADX < 20    震荡市 → 趋势类（MA/MACD）降权，摆荡类（KDJ/RSI/布林）升权
ADX 20~40   趋势市 → 标准权重
ADX > 40    强趋势 → 趋势类升权，摆荡类降权（避免在强趋势里被超买反复打脸）

口径
----
- 默认日线。--tf weekly 由日线聚合（OHLC 聚合，量/仓取该周最后值）
- v2.21.0：周/月/年聚合统一走 bars.aggregate()；月/年数据在 ni.py bar 查看
- v2.24.0：均线周期统一由 MA_PERIODS_* 定义；日线新增 90/120/180 日，
           周线保持原 5 条「周」均线（长周期是交易日语义，不折算）
- 所有指标用纯标准库实现，不依赖 pandas/numpy（保持 Termux 可跑）
- 数据不足的维度 score=None，权重自动重新归一化，不硬凑
"""

import math

LINE = "=" * 76
THIN = "-" * 76

# ---------------------------------------------------------------- 基础权重
WEIGHTS = {
    "trend": 0.24,
    "macd":  0.18,
    "sr":    0.14,
    "kdj":   0.10,
    "rsi":   0.10,
    "boll":  0.08,
    "vol":   0.09,
    "osc":   0.07,
}


# ---------------------------------------------------------------- 均线周期（v2.24.0）
# 技术评级里所有均线（趋势维度 / 支撑压力维度 / 关键位）都从这里取。
# 之前三处各写一份 (5,10,20,40,60)，扩周期时只要漏改一处，
# 同一屏就会出现两套均线口径 —— v2.20.8 / v2.20.4 已经吃过这个亏。
MA_PERIODS_DAILY = (5, 10, 20, 40, 60, 90, 120, 180)
MA_PERIODS_WEEKLY = (5, 10, 20, 40, 60)   # 周线：1 根 = 1 周，保持原口径
MA_SHORT = (5, 10, 20, 40, 60)             # 粘合衰减沿用原来的 5 条口径
MA_LONG = (90, 120, 180)                   # 本次新增的长周期（交易日）


def ma_periods(tf="daily"):
    """按周期返回均线组，升序（score_trend 依赖「短→长」做排列判断）。

    ⚠ 90/120/180 是**交易日**语义。`--tf weekly` 时 1 根 = 1 周，
      直接写 180 会变成约 3.5 年，与用户说的「180 日」完全不是一回事。
      所以周线模式保持原 5 条周均线；要等效长期可折算 18/24/36 周。
    """
    return MA_PERIODS_WEEKLY if tf == "weekly" else MA_PERIODS_DAILY


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _clip(x, lo=-100.0, hi=100.0):
    if x is None:
        return None
    return max(lo, min(hi, x))


def _last(v):
    """取序列最后一个非 None 值"""
    for x in reversed(v or []):
        if x is not None:
            return x
    return None


def _prev(v, k=1):
    """取倒数第 k+1 个非 None 值"""
    got = [x for x in (v or []) if x is not None]
    return got[-1 - k] if len(got) > k else None


# ---------------------------------------------------------------- 指标计算
def sma(vals, n):
    """简单移动平均，前 n-1 个为 None"""
    out, s = [], 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        out.append(s / n if i >= n - 1 else None)
    return out


def ema(vals, n):
    """指数移动平均，用 SMA 初始化，前 n-1 个为 None"""
    if len(vals) < n:
        return [None] * len(vals)
    k = 2.0 / (n + 1)
    out = [None] * (n - 1)
    e = sum(vals[:n]) / n
    out.append(e)
    for v in vals[n:]:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def macd(closes, fast=12, slow=26, sig=9):
    """返回 (dif, dea, hist)，hist = 2*(dif-dea)（国内习惯）"""
    e12, e26 = ema(closes, fast), ema(closes, slow)
    dif = [(a - b) if (a is not None and b is not None) else None
           for a, b in zip(e12, e26)]
    valid = [x for x in dif if x is not None]
    if len(valid) < sig:
        return [None] * len(closes), [None] * len(closes), [None] * len(closes)
    dea_v = ema(valid, sig)
    dea = [None] * (len(dif) - len(valid)) + dea_v
    hist = [2 * (d - s) if (d is not None and s is not None) else None
            for d, s in zip(dif, dea)]
    return dif, dea, hist


def kdj(highs, lows, closes, n=9, m1=3, m2=3):
    """返回 (K, D, J)，初值 50"""
    K, D, J = [], [], []
    k, d = 50.0, 50.0
    for i in range(len(closes)):
        if i < n - 1:
            K.append(None); D.append(None); J.append(None); continue
        hh = max(highs[i - n + 1:i + 1])
        ll = min(lows[i - n + 1:i + 1])
        rsv = 50.0 if hh <= ll else (closes[i] - ll) / (hh - ll) * 100
        k = (m1 - 1) / m1 * k + 1.0 / m1 * rsv
        d = (m2 - 1) / m2 * d + 1.0 / m2 * k
        K.append(k); D.append(d); J.append(3 * k - 2 * d)
    return K, D, J


def rsi(closes, n=14):
    """Wilder 平滑 RSI，前 n 个为 None"""
    if len(closes) < n + 1:
        return [None] * len(closes)
    g, l = [], []
    for i in range(1, len(closes)):
        ch = closes[i] - closes[i - 1]
        g.append(max(ch, 0.0)); l.append(max(-ch, 0.0))
    ag = sum(g[:n]) / n
    al = sum(l[:n]) / n
    out = [None] * n
    for i in range(n, len(g)):
        ag = (ag * (n - 1) + g[i]) / n
        al = (al * (n - 1) + l[i]) / n
        out.append(0.0 if (ag + al) <= 0 else 100 * ag / (ag + al))
    return out


def boll(closes, n=20, k=2.0):
    """返回 (mid, up, low, width, pctb)"""
    m = sma(closes, n)
    up, lo, wd, pb = [], [], [], []
    for i in range(len(closes)):
        if m[i] is None or i < n - 1:
            up.append(None); lo.append(None); wd.append(None); pb.append(None)
            continue
        seg = closes[i - n + 1:i + 1]
        var = sum((x - m[i]) ** 2 for x in seg) / n
        sd = math.sqrt(var)
        u, l2 = m[i] + k * sd, m[i] - k * sd
        up.append(u); lo.append(l2)
        wd.append((u - l2) / m[i] * 100 if m[i] else None)
        pb.append((closes[i] - l2) / (u - l2) if u > l2 else 0.5)
    return m, up, lo, wd, pb


def cci(highs, lows, closes, n=14):
    tp = [(h + l + c) / 3 for h, l, c in zip(highs, lows, closes)]
    out = []
    for i in range(len(tp)):
        if i < n - 1:
            out.append(None); continue
        w = tp[i - n + 1:i + 1]
        ma = sum(w) / n
        md = sum(abs(x - ma) for x in w) / n
        out.append((tp[i] - ma) / (0.015 * md) if md > 0 else 0.0)
    return out


def willr(highs, lows, closes, n=14):
    """威廉指标，范围 -100 ~ 0"""
    out = []
    for i in range(len(closes)):
        if i < n - 1:
            out.append(None); continue
        hh = max(highs[i - n + 1:i + 1])
        ll = min(lows[i - n + 1:i + 1])
        out.append((hh - closes[i]) / (hh - ll) * -100 if hh > ll else -50.0)
    return out


def obv(closes, vols):
    o = [0.0]
    for i in range(1, len(closes)):
        if closes[i] > closes[i - 1]:
            o.append(o[-1] + vols[i])
        elif closes[i] < closes[i - 1]:
            o.append(o[-1] - vols[i])
        else:
            o.append(o[-1])
    return o


def _wilder(vals, n):
    """Wilder 平滑（返回真实平均值）

    ⚠ 踩过的坑：写成累加形式 s = s - s/n + v 时，返回的其实是 n 倍平均值。
      对 ATR/+DI/-DI 无所谓（它们都是取比值，n 会约掉），
      但 ADX = Wilder(DX) 必须拿到真实平均 —— 否则算出 303 这种超出
      指标定义域(0~100)的值，还会误触发「强趋势」权重分支。
      统一返回平均值，从根上避免。
    """
    if len(vals) < n:
        return [None] * len(vals)
    out = [None] * (n - 1)
    s = sum(vals[:n]) / n
    out.append(s)
    for v in vals[n:]:
        s = (s * (n - 1) + v) / n
        out.append(s)
    return out


def dmi(highs, lows, closes, n=14):
    """返回 (pdi, ndi, adx)"""
    if len(closes) < n + 2:
        return None, None, None
    tr, pdm, ndm = [], [], []
    for i in range(1, len(closes)):
        h, l, pc = highs[i], lows[i], closes[i - 1]
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
        up = h - highs[i - 1]
        dn = lows[i - 1] - l
        pdm.append(up if (up > dn and up > 0) else 0.0)
        ndm.append(dn if (dn > up and dn > 0) else 0.0)
    atrs = _wilder(tr, n)
    ps = _wilder(pdm, n)
    ns = _wilder(ndm, n)
    pdi = [100 * a / b if (a is not None and b) else None for a, b in zip(ps, atrs)]
    ndi = [100 * a / b if (a is not None and b) else None for a, b in zip(ns, atrs)]
    dx = []
    for a, b in zip(pdi, ndi):
        if a is None or b is None:
            dx.append(None)
        else:
            dx.append(100 * abs(a - b) / (a + b) if (a + b) > 0 else 0.0)
    dv = [d for d in dx if d is not None]
    adx_v = _wilder(dv, n) if len(dv) >= n else [None] * len(dv)
    adx = [None] * (len(dx) - len(adx_v)) + list(adx_v)
    return pdi, ndi, adx


# ---------------------------------------------------------------- 数据准备
def prep(rows):
    """rows → dict(o,h,l,c,v,oi,date)"""
    d = dict(date=[], o=[], h=[], l=[], c=[], v=[], oi=[])
    for r in rows:
        c = _f(r.get("close"))
        if c is None:
            continue
        d["date"].append(str(r.get("date") or r.get("datetime") or "")[:10])
        d["o"].append(_f(r.get("open")) or c)
        d["h"].append(_f(r.get("high")) or c)
        d["l"].append(_f(r.get("low")) or c)
        d["c"].append(c)
        d["v"].append(_f(r.get("volume")) or 0.0)
        d["oi"].append(_f(r.get("oi")) or 0.0)
    return d


def resample_weekly(rows):
    """日线聚合为周线（按自然周），量/仓取该周最后一个交易日。

    v2.21.0：聚合实现统一收进 bars.aggregate()，这里只保留旧口径参数
    （volume_mode='last'、settle_mode='close'），保证技术评级逐字不变。
    系统里不允许存在第二套 OHLC 聚合 —— 月/年线也走同一个函数。
    """
    import bars
    return bars.aggregate(rows, "weekly", volume_mode="last",
                          settle_mode="close")


# ---------------------------------------------------------------- 各维度评分
def score_trend(d, px, tf="daily"):
    """均线趋势：排列 + 价格位置 + 斜率。

    v2.24.0：日线新增 90/120/180 日长周期（与支撑压力、关键位共用 ma_periods）。
    数据不足的周期自动跳过 —— 只有 60 根时 got 仍是原来 5 条，逐字等价。
    """
    c = d["c"]
    periods = ma_periods(tf)
    mas = {}
    for n in periods:
        if len(c) >= n:
            mas[n] = _last(sma(c, n))
    got = {n: v for n, v in mas.items() if v is not None}
    if len(got) < 3:
        return None, None
    order = [got[n] for n in periods if n in got]

    # ① 排列：统计「短周期在长周期之上」的比例
    pairs = bull = 0
    for i in range(len(order)):
        for j in range(i + 1, len(order)):
            pairs += 1
            if order[i] > order[j]:
                bull += 1
    arr_score = (bull / pairs * 2 - 1) * 100 if pairs else 0.0

    # ② 价格相对均线：有多少条均线在价格下方（=支撑）
    below = sum(1 for v in order if v < px)
    pos_score = (below / len(order) * 2 - 1) * 100

    # ③ 斜率（MA20 的 5 日变化，口径不变）
    m20 = sma(c, 20)
    slope = None
    a, b = _last(m20), _prev(m20, 5)
    if a is not None and b:
        slope = (a - b) / b * 100
    slope_score = _clip(slope * 25) if slope is not None else 0.0  # ±4% → ±100

    total = 0.5 * arr_score + 0.3 * pos_score + 0.2 * slope_score

    # ④ 纠缠衰减：⚠ 仍按原 5 条短均线的带宽判定。
    #    新加的 180 日均线会把全组带宽拉得很大，若直接用 order 算，
    #    「粘合」几乎永远不会触发，等于悄悄改掉震荡市里的降权规则。
    short = [got[n] for n in MA_SHORT if n in got]
    spread = ((max(short) - min(short)) / px * 100
              if px and len(short) >= 2 else 0.0)
    detail = f"MA20斜率{slope:+.2f}%" if slope is not None else "斜率—"
    if spread < 1.0:
        total *= 0.4
        detail += f" | 均线粘合(带宽{spread:.2f}%)，趋势信号衰减"

    info = " ".join(f"MA{n}={got[n]:,.0f}" for n in periods if n in got)
    if tf == "weekly":
        detail += " | 周线沿用 5 条周均线（长周期为交易日语义，不折算）"
    return _clip(total), f"{info} | {detail}"


def score_macd(d, px):
    dif, dea, hist = macd(d["c"])
    a, b, hh = _last(dif), _last(dea), _last(hist)
    if a is None or b is None:
        return None, None
    hp = _prev(hist, 1)
    s = 0.0
    # ① 金叉死叉（主）
    s += 55.0 if a > b else -55.0
    # ② 零轴
    s += 25.0 if a > 0 else -25.0
    # ③ 柱状体动能
    if hh is not None:
        s += 12.0 if hh > 0 else -12.0
        if hp is not None:
            s += 8.0 if hh > hp else -8.0
    # ④ 刚交叉（离得越近越"新鲜"）
    gap = abs(a - b)
    ref = abs(hh) if hh else abs(a)
    if ref and gap < ref * 0.15:
        s *= 1.15
    kind = "金叉" if a > b else "死叉"
    pos = "零轴上" if a > 0 else "零轴下"
    return _clip(s), f"DIF={a:+,.1f} DEA={b:+,.1f} 柱={hh:+,.1f} | {kind}/{pos}"


def score_sr(d, px, atrv, tf="daily"):
    """支撑压力：均线当动态支撑压力（周期与趋势维度同源）"""
    c = d["c"]
    if not atrv or atrv <= 0:
        return None, None
    items = []
    for n in ma_periods(tf):
        if len(c) < n:
            continue
        m = _last(sma(c, n))
        if m is None:
            continue
        mp = _prev(sma(c, n), 5)
        slope_up = (mp is not None and m > mp)
        items.append((n, m, slope_up))
    if not items:
        return None, None

    sup = [(n, m, su) for n, m, su in items if m < px]
    res = [(n, m, su) for n, m, su in items if m > px]
    sup.sort(key=lambda x: px - x[1])
    res.sort(key=lambda x: x[1] - px)

    s = 0.0
    notes = []
    if sup:
        n, m, su = sup[0]
        dist = (px - m) / atrv
        if dist < 0.5:
            s += 70.0 if su else 25.0
            notes.append(f"回调到MA{n}({m:,.0f}) 距{dist:.2f}ATR "
                         f"{'向上·支撑有效' if su else '向下·支撑弱'}")
        else:
            s += max(0.0, 30.0 - dist * 10)
    if res:
        n, m, su = res[0]
        dist = (m - px) / atrv
        if dist < 0.5:
            s -= 70.0 if not su else 25.0
            notes.append(f"反弹到MA{n}({m:,.0f}) 距{dist:.2f}ATR "
                         f"{'向下·压力有效' if not su else '向上·压力弱'}")
        else:
            s -= max(0.0, 30.0 - dist * 10)
    return _clip(s), ("；".join(notes) if notes else "价格远离各均线，无明确支撑压力信号")


def score_kdj(d, px):
    K, D, J = kdj(d["h"], d["l"], d["c"])
    k, dd, j = _last(K), _last(D), _last(J)
    if k is None or dd is None:
        return None, None
    kp, dp = _prev(K, 1), _prev(D, 1)
    # 主信号：K/D 方向
    s = 60.0 if k > dd else -60.0
    # 新鲜度
    if kp is not None and dp is not None:
        if (kp <= dp and k > dd) or (kp >= dp and k < dd):
            s *= 1.2
    # 超买超卖：衰减主信号，不翻转
    if k > 80:
        s *= 0.45
        tag = "超买·衰减"
    elif k < 20:
        s *= 0.45
        tag = "超卖·衰减"
    else:
        amp = 0.45 + (abs(k - 50) / 30) * 0.55
        s *= amp
        tag = f"中性区K={k:.0f}"
    return _clip(s), f"K={k:.1f} D={dd:.1f} J={j:.1f} | {'金叉' if k > dd else '死叉'}/{tag}"


def score_rsi(d, px):
    r14 = rsi(d["c"], 14)
    r6 = rsi(d["c"], 6)
    a = _last(r14)
    if a is None:
        return None, None
    s = 0.0
    if a > 70:
        s = -55.0
    elif a > 60:
        s = 20.0
    elif a < 30:
        s = 55.0
    elif a < 40:
        s = -20.0
    else:
        s = (a - 50) * 1.2
    # 背离：价格创新高但 RSI 不创新高 → 顶背离
    c = d["c"]
    if len(c) > 20:
        hi_idx = max(range(len(c) - 20, len(c)), key=lambda i: c[i])
        if hi_idx == len(c) - 1:
            r_now = r14[-1]
            r_prev_hi = max([x for x in r14[len(c) - 20:hi_idx] if x is not None] or [0])
            if r_now is not None and r_now < r_prev_hi - 3:
                s -= 25.0
                s = _clip(s)
    b = _last(r6)
    extra = f" RSI6={b:.1f}" if b is not None else ""
    return _clip(s), f"RSI14={a:.1f}{extra}"


def score_boll(d, px):
    m, up, lo, wd, pb = boll(d["c"])
    p = _last(pb)
    u, l2, w = _last(up), _last(lo), _last(wd)
    if p is None:
        return None, None
    # %B：0=下轨 1=上轨
    s = (0.5 - p) * 160
    note = f"%B={p:.2f} "
    if p > 1:
        note += "突破上轨(超买/强势)"
    elif p > 0.8:
        note += "接近上轨(压力)"
    elif p < 0:
        note += "跌破下轨(超卖/弱势)"
    elif p < 0.2:
        note += "接近下轨(支撑)"
    else:
        note += "中轨附近"
    # 带宽收敛 → 变盘预警，衰减趋势类信号
    wprev = _prev(wd, 10)
    if w is not None and wprev:
        ratio = w / wprev
        note += f" | 带宽{w:.2f}% ({'收敛' if ratio < 0.8 else '扩张' if ratio > 1.2 else '平稳'})"
        if ratio < 0.6:
            s *= 0.5
            note += "·极致收敛待变盘"
    return _clip(s), note


def score_vol(d, px):
    """量能 + 持仓：判断谁在推动价格"""
    c, v, oi = d["c"], d["v"], d["oi"]
    if len(c) < 6:
        return None, None
    vma5 = _last(sma(v, 5))
    vnow = _last(v)
    vr = (vnow / vma5) if (vma5 and vma5 > 0) else None
    # 持仓变化（近5日）
    oi_now = _last(oi)
    oi_prev = _prev(oi, 5)
    oi_chg = ((oi_now - oi_prev) / oi_prev * 100) if (oi_prev and oi_prev > 0) else None
    # 价格变化（近5日）
    p_prev = _prev(c, 5)
    p_chg = ((px - p_prev) / p_prev * 100) if (p_prev and p_prev > 0) else None

    s = 0.0
    notes = []
    if p_chg is not None:
        up = p_chg > 0
        if oi_chg is not None:
            if up and oi_chg > 0:
                s += 60.0; notes.append("价涨仓增·多头主动")
            elif up and oi_chg < 0:
                s += 15.0; notes.append("价涨仓减·空头平仓推动(存疑)")
            elif (not up) and oi_chg > 0:
                s -= 60.0; notes.append("价跌仓增·空头主动")
            else:
                s -= 15.0; notes.append("价跌仓减·多头平仓")
        else:
            s += 30.0 if up else -30.0
            notes.append(f"价{'涨' if up else '跌'}{abs(p_chg):.2f}%")
    if vr is not None:
        notes.append(f"量比{vr:.2f}")
        if vr > 1.5:
            s *= 1.2
        elif vr < 0.7:
            s *= 0.7
    if not notes:
        return None, None
    return _clip(s), "；".join(notes) + (f" | 仓变{oi_chg:+.2f}%" if oi_chg is not None else "")


def score_osc(d, px):
    """CCI / 威廉 / OBV / DMI 合成"""
    c, h, l, v = d["c"], d["h"], d["l"], d["v"]
    parts, notes = [], []
    cc = _last(cci(h, l, c))
    if cc is not None:
        if cc > 200:
            parts.append(-45.0)
        elif cc > 100:
            parts.append(45.0)
        elif cc < -200:
            parts.append(45.0)
        elif cc < -100:
            parts.append(-45.0)
        else:
            parts.append(cc / 100 * 30)
        notes.append(f"CCI={cc:.0f}")
    wr = _last(willr(h, l, c))
    if wr is not None:
        if wr > -20:
            parts.append(-45.0)
        elif wr < -80:
            parts.append(45.0)
        else:
            parts.append((wr + 50) * 0.6)
        notes.append(f"W%R={wr:.0f}")
    if len(c) > 20:
        o = obv(c, v)
        a, b = o[-1], o[-11]
        if b != 0:
            ch = (a - b) / abs(b) * 100
            parts.append(_clip(ch * 3))
            notes.append(f"OBV10日{ch:+.1f}%")
        else:
            parts.append(0.0)
    pdi, ndi, adx = dmi(h, l, c)
    ap, an, aa = _last(pdi), _last(ndi), _last(adx)
    if ap is not None and an is not None:
        dx = 60.0 if ap > an else -60.0
        if aa is not None:
            if aa < 20:
                dx *= 0.6
            elif aa > 40:
                dx *= 1.2
        parts.append(dx)
        notes.append(f"+DI={ap:.0f}/-DI={an:.0f}" + (f" ADX={aa:.0f}" if aa else ""))
    if not parts:
        return None, None
    return _clip(sum(parts) / len(parts)), " ".join(notes)


# ---------------------------------------------------------------- 动态权重
def adjust_weights(adx):
    """ADX 决定趋势/摆荡的权重分配"""
    w = dict(WEIGHTS)
    if adx is None:
        return w
    if adx < 20:          # 震荡市：趋势类降权，摆荡类升权
        w["trend"] *= 0.55
        w["macd"] *= 0.60
        w["kdj"] *= 1.55
        w["rsi"] *= 1.55
        w["boll"] *= 1.70
        w["sr"] *= 1.25
    elif adx > 40:        # 强趋势：趋势类升权，摆荡类降权
        w["trend"] *= 1.45
        w["macd"] *= 1.40
        w["kdj"] *= 0.50
        w["rsi"] *= 0.55
        w["boll"] *= 0.55
        w["sr"] *= 1.15
    return w


# ---------------------------------------------------------------- 主入口
def analyze(rows, price=None, tf="daily", atr_override=None):
    """
    返回 dict：
      price, tf, bars, atr, scores{维度: (score, weight, desc)},
      total, verdict, long_w, short_w, adx

    atr_override：直接给定 ATR，跳过内部计算。
      ⚠ 回测(advanced.tech_verify)要逐日切片调用本函数 O(n²) 次，
        每次都让内部 H.atr(rows,14) 重算整条序列会退化成 O(n³)。
        调用方可预算 atr_series 后按日期传入，实测提速一个数量级。
        默认 None 时行为与原来完全一致。
    """
    if tf == "weekly":
        rows = resample_weekly(rows)
    d = prep(rows)
    if len(d["c"]) < 30:
        return None
    px = price if price else d["c"][-1]

    # ATR（用现有 history，保持一致口径）
    # ⚠ H.atr() 返回的是 (值, 样本数, 方法说明) 三元组，不是标量 —— 直接拿来
    #   比大小会抛 TypeError。必须取 [0]。
    atrv = atr_override
    if not atrv or atrv <= 0:
        try:
            import history as H
            _a = H.atr(rows, 14)
            atrv = _a[0] if isinstance(_a, (tuple, list)) else _a
        except Exception:
            atrv = None
    if not atrv or atrv <= 0:
        trs = [max(d["h"][i] - d["l"][i],
                   abs(d["h"][i] - d["c"][i - 1]),
                   abs(d["l"][i] - d["c"][i - 1]))
               for i in range(1, len(d["c"]))]
        atrv = sum(trs[-14:]) / min(14, len(trs)) if trs else None

    _, _, adx_s = dmi(d["h"], d["l"], d["c"])
    adx = _last(adx_s)

    raw = {
        "trend": score_trend(d, px, tf),
        "macd":  score_macd(d, px),
        "sr":    score_sr(d, px, atrv, tf),
        "kdj":   score_kdj(d, px),
        "rsi":   score_rsi(d, px),
        "boll":  score_boll(d, px),
        "vol":   score_vol(d, px),
        "osc":   score_osc(d, px),
    }
    w = adjust_weights(adx)

    scores, num, den = {}, 0.0, 0.0
    for k, val in raw.items():
        if val is None or val[0] is None:
            scores[k] = (None, w[k], "数据不足")
            continue
        sc, desc = val
        scores[k] = (sc, w[k], desc)
        num += sc * w[k]
        den += w[k]

    total = (num / den) if den > 0 else 0.0
    if total >= 50:
        verdict = "强烈看多"
    elif total >= 20:
        verdict = "看多"
    elif total > -20:
        verdict = "中性/观望"
    elif total > -50:
        verdict = "看空"
    else:
        verdict = "强烈看空"

    return dict(price=px, tf=tf, bars=len(d["c"]), atr=atrv, adx=adx,
                scores=scores, total=total, verdict=verdict,
                long_w=(total + 100) / 2, short_w=100 - (total + 100) / 2,
                date=d["date"][-1] if d["date"] else "")


def ma_levels(rows, px, atrv, tf="daily"):
    """
    把 ma_periods(tf) 的均线当作动态支撑压力位（v2.24.0 含 90/120/180 日）。
    返回 (supports, resistances)，每项 (周期, 价位, 距现价%, 距现价ATR, 均线是否向上)
    supports 按距离近→远；resistances 同理。
    """
    if tf == "weekly":
        rows = resample_weekly(rows)
    d = prep(rows)
    sup, res = [], []
    for n in ma_periods(tf):
        if len(d["c"]) < n:
            continue
        m = _last(sma(d["c"], n))
        if m is None:
            continue
        mp = _prev(sma(d["c"], n), 5)
        up = bool(mp is not None and m > mp)
        dist_pct = (m - px) / px * 100 if px else 0.0
        dist_atr = abs(m - px) / atrv if (atrv and atrv > 0) else None
        item = (n, m, dist_pct, dist_atr, up)
        (sup if m < px else res).append(item)
    sup.sort(key=lambda x: px - x[1])
    res.sort(key=lambda x: x[1] - px)
    return sup, res
