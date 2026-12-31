# -*- coding: utf-8 -*-
"""
TQ 策略库
=========

把常见期货量化策略集中在这里，供 `tq.py backtest` / `tq.py trade` 调用。

新增来源：ringoshinnytech/tqsdk-strategies（双均线、布林带、RSI、
Dual Thrust、海龟）。其中双均线/布林带/唐奇安通道本项目原本已有等价
实现，这里做的是「去重 + 补缺 + 统一接口」，不是无脑照搬。

⚠ 两条必须遵守的设计约束
  1. 只用已收盘数据：所有指标都基于 klines.iloc[:-1] 或已完成 bar，
     绝不取 iloc[-1] 之外的未来信息。
  2. 不碰凭据：本模块不读账号、不联网，纯函数，方便单测与打包。

返回值约定
  signal() 返回 1 / -1 / 0 / None
    1 / -1  = 明确开多 / 开空
    0       = 明确平仓（离场）
    None    = 维持当前仓位（不动作）
"""

import datetime as dt

# ------------------------------------------------------------------ 注册表

# name -> (中文名, 一句话说明, 默认参数)
REGISTRY = {
    "donchian":    ("唐奇安通道", "突破 N 日高点做多 / 跌破 N 日低点做空，反向突破 N/2 日离场"),
    "ma_cross":    ("双均线",     "5 日上穿 20 日做多，下穿做空（始终持仓，无空仓）"),
    "atr_chan":    ("ATR 通道",   "以 N 日高低中轴 ±0.5 倍振幅为上下轨突破"),
    "turtle":      ("海龟",       "唐奇安 20 日突破入场 + ATR 止损（配合 --stop-atr 2）"),
    "dual_thrust": ("Dual Thrust", "昨日振幅定今日突破区间，日内区间突破经典"),
    "rsi":         ("RSI 反转",   "RSI<30 做多、>70 做空，回到 50 离场"),
    "boll":        ("布林带回归", "触及下轨做多、上轨做空，回到中轨离场"),
    "always_long": ("始终持多",   "基准对照组：不做任何判断，一直持多"),
}

#: 需要按「交易日」分组、带夜盘的日内策略
INTRADAY_ONLY = ("dual_thrust",)


def names():
    return [k for k in REGISTRY if k != "always_long"]


# ------------------------------------------------------------------ 工具

def _f(x, default=0.0):
    try:
        v = float(x)
        if v != v:          # NaN
            return default
        return v
    except Exception:
        return default


def atr(klines, n=14):
    """ATR(n)。返回 0.0 表示数据不足。"""
    try:
        if len(klines) < n + 1:
            return 0.0
        h = klines["high"].astype(float)
        l = klines["low"].astype(float)
        c = klines["close"].astype(float)
        pc = c.shift(1)
        tr = (h - l).combine(h - pc, max).combine((l - pc).abs(), max)
        return float(tr.rolling(n).mean().iloc[-1])
    except Exception:
        return 0.0


def rsi(klines, n=14):
    """Wilder RSI。返回 50.0 表示数据不足或无法计算。"""
    try:
        if len(klines) < n + 2:
            return 50.0
        c = klines["close"].astype(float)
        d = c.diff()
        gain = d.clip(lower=0.0)
        loss = (-d).clip(lower=0.0)
        ag = gain.ewm(alpha=1.0 / n, adjust=False).mean().iloc[-1]
        al = loss.ewm(alpha=1.0 / n, adjust=False).mean().iloc[-1]
        if al <= 0:
            return 100.0 if ag > 0 else 50.0
        return float(100.0 - 100.0 / (1.0 + ag / al))
    except Exception:
        return 50.0


def _trade_day(t):
    """把一根 bar 的时间归到「交易日」。

    期货夜盘 21:00 开盘，归属于下一个自然日 —— 不这样的话
    21:00~02:30 的夜盘会被拆到两个自然日，Dual Thrust 的
    「昨日振幅」就算错了。
    """
    try:
        d = t.date()
        if t.hour >= 20:
            d = d + dt.timedelta(days=1)
        return d
    except Exception:
        return None


def _day_bars(klines):
    """返回 [(day, high, low, close, open_first)]，按交易日聚合。

    datetime 列可能是纳秒整数（TQSDK 实时）也可能是字符串
    （本地 CSV），这里统一转 Timestamp 再取日期。
    """
    out = []
    try:
        import pandas as pd
        ts = pd.to_datetime(klines["datetime"])
        hs = list(klines["high"].astype(float))
        ls = list(klines["low"].astype(float))
        cs = list(klines["close"].astype(float))
        os_ = list(klines["open"].astype(float))
    except Exception:
        return out

    cur = None
    h = l = c = o = None
    for i, t in enumerate(ts):
        d = _trade_day(t)
        if d is None:
            continue
        if d != cur:
            if cur is not None:
                out.append((cur, h, l, c, o))
            cur, h, l, c, o = d, hs[i], ls[i], cs[i], os_[i]
        else:
            h = max(h, hs[i])
            l = min(l, ls[i])
            c = cs[i]
    if cur is not None:
        out.append((cur, h, l, c, o))
    return out


# ------------------------------------------------------------------ 主入口

def signal(klines, name, params=None, pos=0):
    """计算目标方向。pos 为当前持仓（正=多，负=空），用于判断离场。"""
    params = params or {}
    if name == "always_long":
        return 1
    if klines is None or len(klines) < 60:
        return 0

    n = int(params.get("n", 20))
    c = _f(klines.iloc[-1]["close"])
    if c <= 0:
        return None

    # 已收盘窗口（不含当前未走完的 bar）
    hist = klines.iloc[:-1]
    if len(hist) < n + 1:
        return None

    hi_n = _f(hist["high"].astype(float).iloc[-n:].max())
    lo_n = _f(hist["low"].astype(float).iloc[-n:].min())
    exit_n = max(2, n // 2)
    hi_x = _f(hist["high"].astype(float).iloc[-exit_n:].max())
    lo_x = _f(hist["low"].astype(float).iloc[-exit_n:].min())

    # ---------------------------------------------------------- 唐奇安 / 海龟
    if name in ("donchian", "turtle"):
        # 离场优先：持仓方向与反向通道突破冲突时先平
        if pos > 0 and c < lo_x:
            return 0
        if pos < 0 and c > hi_x:
            return 0
        if c > hi_n:
            return 1
        if c < lo_n:
            return -1
        return None

    # ---------------------------------------------------------- 双均线
    if name == "ma_cross":
        f = _f(hist["close"].astype(float).iloc[-5:].mean())
        s = _f(hist["close"].astype(float).iloc[-20:].mean())
        if f <= 0 or s <= 0:
            return None
        return 1 if f > s else -1

    # ---------------------------------------------------------- ATR 通道
    if name == "atr_chan":
        mid = (hi_n + lo_n) / 2.0
        rng = hi_n - lo_n
        if rng <= 0:
            return None
        if pos > 0 and c < mid:
            return 0
        if pos < 0 and c > mid:
            return 0
        if c > mid + 0.5 * rng:
            return 1
        if c < mid - 0.5 * rng:
            return -1
        return None

    # ---------------------------------------------------------- RSI 反转
    if name == "rsi":
        r = rsi(klines, int(params.get("rsi_n", 14)))
        lo_b = _f(params.get("rsi_low", 30.0))
        hi_b = _f(params.get("rsi_high", 70.0))
        mid_b = _f(params.get("rsi_mid", 50.0))
        if pos > 0 and r > mid_b:
            return 0
        if pos < 0 and r < mid_b:
            return 0
        if r < lo_b:
            return 1
        if r > hi_b:
            return -1
        return None

    # ---------------------------------------------------------- 布林带回归
    if name == "boll":
        m = int(params.get("boll_n", 20))
        k = _f(params.get("boll_k", 2.0), 2.0)
        if len(hist) < m + 1:
            return None
        cl = hist["close"].astype(float)
        ma = _f(cl.rolling(m).mean().iloc[-1])
        sd = _f(cl.rolling(m).std().iloc[-1])
        if ma <= 0 or sd <= 0:
            return None
        up = ma + k * sd
        dn = ma - k * sd
        if pos > 0 and c >= ma:
            return 0
        if pos < 0 and c <= ma:
            return 0
        if c < dn:
            return 1
        if c > up:
            return -1
        return None

    # ---------------------------------------------------------- Dual Thrust
    if name == "dual_thrust":
        dn_ = int(params.get("dt_n", 4))          # 回溯交易日数
        k1 = _f(params.get("k1", 0.5), 0.5)
        k2 = _f(params.get("k2", 0.5), 0.5)
        days = _day_bars(klines)
        if len(days) < dn_ + 1:
            return None
        # 最后一个是「今日」（未完成），前面 dn_ 个是已完成交易日
        today_o = days[-1][4]
        prev = days[-1 - dn_:-1]
        if not prev:
            return None
        hh = max(d[1] for d in prev)
        ll = min(d[2] for d in prev)
        hc = max(d[3] for d in prev)
        lc = min(d[3] for d in prev)
        rng = max(hh - lc, hc - ll)
        if rng <= 0 or today_o <= 0:
            return None
        up = today_o + k1 * rng
        dw = today_o - k2 * rng
        if pos > 0 and c < today_o:
            return 0
        if pos < 0 and c > today_o:
            return 0
        if c > up:
            return 1
        if c < dw:
            return -1
        return None

    return None


def atr_stop(klines, side, mult=2.0, n=14):
    """给定方向，返回 ATR 止损价。返回 0.0 表示算不出来。"""
    a = atr(klines, n)
    if a <= 0:
        return 0.0
    c = _f(klines.iloc[-1]["close"])
    if c <= 0:
        return 0.0
    return c - mult * a if side > 0 else c + mult * a
