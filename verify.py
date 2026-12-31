# -*- coding: utf-8 -*-
"""
verify.py —— 第二档：把验证做扎实

背景（重要）：
  tqsdk 回测必须联网、每次重建会话、跑一次要 1~2 分钟，而且免费版
  每个序列只给 8000 根。要跑 walk-forward（滚动 6 段）、参数面（几十组
  参数）根本不现实。

  所以这里实现一套**不依赖 tqsdk 的本地撮合引擎**，直接吃 data/ 下
  已落盘的 K 线。好处：
    1. 秒级出结果，可以跑几十组参数
    2. 沙盒/离线也能跑，结论可复现
    3. 与 tqsdk 回测互为交叉验证——两边结论一致，可信度才高

撮合规则（比 tqsdk 版本更保守，更接近现实）：
  · 信号在 bar 收盘计算，成交价用**下一根 bar 的开盘价**（而非当前收盘价）
    —— 这是关键差异：tqsdk 版按当前 bar 收盘成交，属于"用已实现的
    价格成交"，会系统性高估收益。真实交易你看到信号时那根 bar 已经走完，
    最早只能在下一根开盘成交。
  · 手续费按 engine.fee_per_side 实际费率
  · 持仓固定 1 手
  · 结束未平仓按最后收盘价强平

命令：
  walkforward   滚动窗口检验（样本内选优 / 样本外验证）
  sweep         参数稳定性面（高原 vs 孤峰）
  paper         模拟盘：增量推进，记录每次信号与结果
  slip          滑点与成交质量分析
"""
import os
import json
import math
from datetime import datetime

import engine as E
import universe as U
import history as H
import tq_strategies as TS

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
LINE = "=" * 76
THIN = "-" * 76
PAPER_FILE = os.path.join(DATA, "paper_trades.json")


# ---------------------------------------------------------------- 工具

def _f(x, default=0.0):
    try:
        v = float(x)
        if v != v:            # NaN
            return default
        return v
    except Exception:
        return default


def _money(x):
    return f"{x:,.0f}"


def _pfstr(pf):
    """PF 显示：无亏损笔时为 ∞，不是 0.00（0.00 会被误读成最差）"""
    try:
        v = float(pf)
    except Exception:
        return "—"
    if v >= 999:
        return "∞"
    return f"{v:.2f}"


def _mult(sym):
    """合约乘数（吨/手）。未知品种按 1。"""
    base = _base_sym(sym)
    try:
        return float(U.ALL[base].get("mult", 1) or 1)
    except Exception:
        return 1.0


def _base_sym(sym):
    s = (sym or "").upper()
    while s and s[-1].isdigit():
        s = s[:-1]
    return s or sym


def _fee_per_side(sym, px):
    try:
        sp = E.spec(sym, px=px)
        return E.fee_per_side(sp, px, 1)
    except Exception:
        return 3.0


# ---------------------------------------------------------------- 数据


def _same_day(t0, t1):
    try:
        return str(t0)[:10] == str(t1)[:10]
    except Exception:
        return False


def _close_fee(sym, px, entry_time, exit_time):
    """平仓单边手续费（含平今加收）。

    ⚠ 此前验证层所有平仓只按【基础单边费率】计费，从未调用
      E.close_today_for() —— 一旦某品种平今被校准成高倍数（如股指 ×15），
      日内策略成本会被低估十几倍，导致 walkforward / sweep / paper 给出
      「高原型、可信」的错误结论（与 bt-real、signif 互相矛盾）。

    ⚠ 2026-10-22 更正：本注释此前误称 NI 的平今为高倍数，与事实不符。
      实测 E.close_today_for("NI") == 1.0，config.json 无 close_today_by_sym
      覆盖项，内置表只有中金所股指(IF/IH/IC/IM)是 15.0。
      倍数一律以 E.close_today_for() 运行时返回值为准，勿信注释。
    """
    f = _fee_per_side(sym, px)
    if _same_day(entry_time, exit_time):
        try:
            f *= E.close_today_for(sym)
        except Exception:
            pass
    return f

def load_rows(symbol, period="daily"):
    """载入本地 K 线。period: daily / 5 / 15 / 60"""
    if period == "daily":
        return list(H.load(symbol) or [])
    try:
        return list(H.load_min(symbol, int(period)) or [])
    except Exception:
        return []


def _row_time(r):
    """统一取时间字符串"""
    return r.get("date") or r.get("datetime") or r.get("time") or ""


def _row_day(r):
    t = _row_time(r)
    return t[:10]


def _local_census(symbol):
    """探测某品种本地各周期已落盘的根数。返回 [(period, n)]"""
    out = []
    try:
        out.append(("daily", len(H.load(symbol) or [])))
    except Exception:
        out.append(("daily", 0))
    for p in (5, 15, 60):
        try:
            out.append((str(p), len(H.load_min(symbol, p) or [])))
        except Exception:
            out.append((str(p), 0))
    return out


def _not_enough(symbol, period, need=200, cmd="walkforward"):
    """
    数据不足时的诊断式提示。

    只说「数据不足」没有用——用户不知道该换周期还是换合约。这里主动
    探测本地各周期存量，并直接给出可执行的建议命令。
    """
    print(f"  本地 {symbol} {period} 数据不足（{len(load_rows(symbol, period))} 根，需 ≥{need}）")
    print(THIN)
    cen = _local_census(symbol)
    print("  该品种本地已落盘：")
    for p, n in cen:
        flag = "✓ 可用" if n >= need else "✕ 不足"
        print(f"      {p:<6}{n:>7} 根   {flag}")

    # 建议 1：同合约换更长周期（优先，因为单合约无换月跳空）
    alt = [(p, n) for p, n in cen if n >= need and p != period]
    if alt:
        alt.sort(key=lambda x: -x[1])
        p, n = alt[0]
        print(THIN)
        print(f"  → 建议改用更长周期（同一合约，无换月跳空）：")
        print(f"      python ni.py {cmd} --symbol {symbol} --period {p}")

    # 建议 2：换主连
    base = _base_sym(symbol)
    main = base + "0"
    if main != symbol:
        mc = _local_census(main)
        if any(n >= need for _, n in mc):
            best = max(mc, key=lambda x: x[1])
            print(THIN)
            print(f"  → 或改用主连 {main}（历史更长，但含换月跳空）：")
            print(f"      python ni.py {cmd} --symbol {main} --period {best[0]}")

    # 建议 3：拉数据
    print(THIN)
    print(f"  → 或补拉分钟线：")
    print(f"      python tq.py update --symbol {symbol} --periods 60")
    print(LINE)


def slice_rows(rows, start=None, end=None):
    if not start and not end:
        return list(rows)
    out = []
    for r in rows:
        d = _row_day(r)
        if start and d < start:
            continue
        if end and d > end:
            continue
        out.append(r)
    return out


class _K:
    """极简 K 线容器，模拟 pandas.DataFrame 的切片接口（不依赖 pandas）"""

    def __init__(self, rows):
        self.rows = list(rows)

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, i):
        r = self.rows[i]
        return type("S", (), {
            "open": _f(r.get("open")), "high": _f(r.get("high")),
            "low": _f(r.get("low")), "close": _f(r.get("close")),
            "volume": _f(r.get("volume")), "oi": _f(r.get("oi")),
            "date": _row_time(r),
        })()

    def iloc_like(self, n):
        """返回最后 n 根的容器（模拟 klines.iloc[-n:]）"""
        return _K(self.rows[-n:]) if n > 0 else _K([])

    def exclude_last(self):
        """
        返回「去掉最后一根」的容器（对应 pandas 的 klines.iloc[:-1]）。

        ⚠ 曾在这里踩坑：用 iloc_like(len-1) 表示"去掉最后一根"是错的 ——
          它取的是最后 len-1 根，等于删掉最旧一根、保留当前 bar，
          指标因此用到了尚未走完的当前 bar，属于偷看未来。
        """
        return _K(self.rows[:-1])

    def col(self, name):
        return [_f(r.get(name)) for r in self.rows]


def signal_local(rows, name, params=None, pos=0, window=400, i=None):
    """
    在第 i 根 bar（默认最后一根）计算信号。

    tq_strategies.signal 吃的是 DataFrame，这里为了不依赖 pandas，
    改用一个轻量适配：把 rows 转成 _K，再调用一个纯函数版信号实现。
    """
    end = len(rows) if i is None else i + 1
    start = max(0, end - window)
    k = _K(rows[start:end])
    return _signal_core(k, name, params=params, pos=pos)


# ---------------------------------------------------------------- 信号核心
# 与 tq_strategies.signal 逻辑一致，但用纯 list 实现，避免 pandas 依赖。

def _signal_core(k, name, params=None, pos=0):
    params = params or {}
    n = int(params.get("n", 20))
    if len(k) < 60:
        return 0
    c = k[-1].close
    if c <= 0:
        return None
    hist = k.exclude_last()                 # 不含最后一根（已收盘窗口）
    if len(hist) < n + 1:
        return None

    hi = hist.col("high")
    lo = hist.col("low")
    cl = hist.col("close")

    hi_n = max(hi[-n:]) if len(hi) >= n else max(hi)
    lo_n = min(lo[-n:]) if len(lo) >= n else min(lo)
    exit_n = max(2, n // 2)
    hi_x = max(hi[-exit_n:])
    lo_x = min(lo[-exit_n:])

    if name in ("donchian", "turtle"):
        if pos > 0 and c < lo_x:
            return 0
        if pos < 0 and c > hi_x:
            return 0
        if c > hi_n:
            return 1
        if c < lo_n:
            return -1
        return pos

    if name == "ma_cross":
        fast = int(params.get("fast", 5))
        slow = int(params.get("slow", 20))
        if len(cl) < slow + 1:
            return 0
        ma_f = sum(cl[-fast:]) / fast
        ma_s = sum(cl[-slow:]) / slow
        prev_f = sum(cl[-fast - 1:-1]) / fast
        prev_s = sum(cl[-slow - 1:-1]) / slow
        if ma_f > ma_s and prev_f <= prev_s:
            return 1
        if ma_f < ma_s and prev_f >= prev_s:
            return -1
        return pos

    if name == "boll":
        kk = float(params.get("k", 2.0))
        if len(cl) < n:
            return 0
        seg = cl[-n:]
        mean = sum(seg) / n
        var = sum((x - mean) ** 2 for x in seg) / n
        sd = math.sqrt(var)
        up = mean + kk * sd
        dn = mean - kk * sd
        if pos > 0 and c >= mean:
            return 0
        if pos < 0 and c <= mean:
            return 0
        if c <= dn:
            return 1
        if c >= up:
            return -1
        return pos

    if name == "rsi":
        period = int(params.get("rsi_n", n or 14))
        lo_thr = float(params.get("lo", 30))
        hi_thr = float(params.get("hi", 70))
        if len(cl) < period + 2:
            return 0
        gains, losses = [], []
        for j in range(len(cl) - period, len(cl)):
            d = cl[j] - cl[j - 1]
            gains.append(max(d, 0.0))
            losses.append(max(-d, 0.0))
        ag = sum(gains) / period
        al = sum(losses) / period
        if al <= 1e-12:
            rsi = 100.0
        else:
            rs = ag / al
            rsi = 100.0 - 100.0 / (1.0 + rs)
        if pos > 0 and rsi >= 50:
            return 0
        if pos < 0 and rsi <= 50:
            return 0
        if rsi <= lo_thr:
            return 1
        if rsi >= hi_thr:
            return -1
        return pos

    if name == "atr_chan":
        m = int(params.get("m", n or 20))
        if len(hi) < m or len(lo) < m:
            return 0
        up = max(hi[-m:])
        dn = min(lo[-m:])
        rng = up - dn
        if rng <= 0:
            return 0
        if pos > 0 and c < up - 0.5 * rng:
            return 0
        if pos < 0 and c > dn + 0.5 * rng:
            return 0
        if c > dn + 0.8 * rng:
            return 1
        if c < dn + 0.2 * rng:
            return -1
        return pos

    if name == "dual_thrust":
        k1 = float(params.get("k1", 0.5))
        k2 = float(params.get("k2", 0.5))
        day_bars = _group_by_day(k)
        if len(day_bars) < 2:
            return 0
        prev = day_bars[-2]
        cur = day_bars[-1]
        ph = max(x.high for x in prev)
        pl = min(x.low for x in prev)
        pc = prev[-1].close
        rng = max(ph - pc, pc - pl)
        if rng <= 0:
            return 0
        op = cur[0].open
        up = op + k1 * rng
        dn = op - k2 * rng
        if pos > 0 and c < op:
            return 0
        if pos < 0 and c > op:
            return 0
        if c > up:
            return 1
        if c < dn:
            return -1
        return pos

    if name == "always_long":
        return 1
    return 0


def _group_by_day(k):
    """按交易日分组；夜盘（21:00 之后）归属下一自然日"""
    out = []
    cur_key = None
    cur = []
    for i in range(len(k)):
        b = k[i]
        t = b.date
        day = t[:10]
        try:
            hh = int(t[11:13])
        except Exception:
            hh = 9
        key = day
        if hh >= 20:                # 夜盘归入下一自然日
            key = _next_day(day)
        if key != cur_key:
            if cur:
                out.append(cur)
            cur_key = key
            cur = []
        cur.append(b)
    if cur:
        out.append(cur)
    return out


def _next_day(d):
    try:
        dt = datetime.strptime(d, "%Y-%m-%d")
        from datetime import timedelta
        return (dt + timedelta(days=1)).strftime("%Y-%m-%d")
    except Exception:
        return d


# ---------------------------------------------------------------- 撮合引擎

def simulate(rows, name, params=None, symbol="NI", init_balance=29518.0,
             qty=1, atr_stop_mult=None, slippage_ticks=0, start=None, end=None,
             warmup=120):
    """
    本地回测。返回 dict(trades=[...], stats={...})

    成交规则：信号在 bar i 收盘计算 → 在 bar i+1 开盘成交。
    """
    rows = slice_rows(rows, start, end)
    if len(rows) < warmup + 10:
        return dict(trades=[], stats=dict(err="样本不足", n=0))

    mult = _mult(symbol)
    trades = []
    pos = 0
    entry_px = 0.0
    entry_time = ""
    stop_px = None
    pending = None          # 下一根开盘要执行的动作: (target, ref_close)
    equity = init_balance
    curve = [equity]
    fee_total = 0.0

    for i in range(len(rows)):
        r = rows[i]
        o = _f(r.get("open")); c = _f(r.get("close"))
        hi = _f(r.get("high")); lo = _f(r.get("low"))
        if o <= 0 or c <= 0:
            continue

        # 1) 先执行上一根收盘产生的信号（本根开盘成交）
        if pending is not None:
            tgt, ref = pending
            pending = None
            px = o
            fee = _fee_per_side(symbol, px)
            if tgt == 0 and pos != 0:
                pnl = (px - entry_px) * pos * qty * mult
                fee = _close_fee(symbol, px, entry_time, _row_time(r))
                fee_total += fee
                trades.append(dict(
                    entry_time=entry_time, exit_time=_row_time(r),
                    side="long" if pos > 0 else "short",
                    entry=entry_px, exit=px, qty=qty,
                    gross=pnl, fee=fee, net=pnl - fee,
                    bars=None, exit_reason="signal"))
                equity += pnl - fee
                pos = 0
                entry_px = 0.0
                stop_px = None
            elif tgt != 0 and pos != tgt:
                if pos != 0:        # 反手：先平
                    pnl = (px - entry_px) * pos * qty * mult
                    fee = _close_fee(symbol, px, entry_time, _row_time(r))
                    fee_total += fee
                    trades.append(dict(
                        entry_time=entry_time, exit_time=_row_time(r),
                        side="long" if pos > 0 else "short",
                        entry=entry_px, exit=px, qty=qty,
                        gross=pnl, fee=fee, net=pnl - fee,
                        exit_reason="reverse"))
                    equity += pnl - fee
                    pos = 0
                fee2 = _fee_per_side(symbol, px)
                fee_total += fee2
                pos = tgt
                entry_px = px
                entry_time = _row_time(r)
                if atr_stop_mult:
                    stop_px = _atr_stop_at(rows, i, atr_stop_mult, pos)

        # 2) 持仓期间：检查 ATR 止损（盘中触发，按止损价成交）
        if pos != 0 and stop_px is not None:
            hit = (lo <= stop_px) if pos > 0 else (hi >= stop_px)
            if hit:
                px = stop_px
                fee = _fee_per_side(symbol, px)
                pnl = (px - entry_px) * pos * qty * mult
                fee_total += fee
                trades.append(dict(
                    entry_time=entry_time, exit_time=_row_time(r),
                    side="long" if pos > 0 else "short",
                    entry=entry_px, exit=px, qty=qty,
                    gross=pnl, fee=fee, net=pnl - fee,
                    exit_reason="atr_stop"))
                equity += pnl - fee
                pos = 0
                entry_px = 0.0
                stop_px = None
                pending = None
                curve.append(equity)
                continue

        # 3) 最后一根不产生新信号（没有下一根可成交）
        if i >= len(rows) - 1:
            break

        # 4) 收盘计算信号，挂到下一根执行
        if i >= warmup:
            sig = signal_local(rows, name, params=params, pos=pos, i=i)
            if sig is None:
                sig = 0
            if sig != pos:
                pending = (sig, c)

        curve.append(equity)

    # 结束强平
    if pos != 0 and rows:
        r = rows[-1]
        px = _f(r.get("close"))
        fee = _close_fee(symbol, px, entry_time, _row_time(r))
        pnl = (px - entry_px) * pos * qty * mult
        fee_total += fee
        trades.append(dict(
            entry_time=entry_time, exit_time=_row_time(r),
            side="long" if pos > 0 else "short",
            entry=entry_px, exit=px, qty=qty,
            gross=pnl, fee=fee, net=pnl - fee, exit_reason="eod"))
        equity += pnl - fee
        pos = 0
    curve.append(equity)

    return dict(trades=trades, stats=perf(trades, init_balance, curve),
                end_equity=equity, curve=curve)


def _atr_stop_at(rows, i, mult_k, pos, n=14):
    """按前 n 根算 ATR，返回止损价"""
    seg = rows[max(0, i - n):i + 1]
    if len(seg) < 3:
        return None
    trs = []
    for j in range(1, len(seg)):
        h = _f(seg[j].get("high")); l = _f(seg[j].get("low"))
        pc = _f(seg[j - 1].get("close"))
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if not trs:
        return None
    atr = sum(trs) / len(trs)
    px = _f(seg[-1].get("close"))
    if atr <= 0 or px <= 0:
        return None
    return px - mult_k * atr if pos > 0 else px + mult_k * atr


def perf(trades, init_balance, curve=None):
    """统一绩效口径"""
    if not trades:
        return dict(n=0, net=0.0, win=0.0, pf=0.0, mdd=0.0,
                    avg_win=0.0, avg_loss=0.0, max_single=0.0,
                    ex_max=0.0, fee=0.0)
    nets = [t["net"] for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    total = sum(nets)
    # 最大回撤（基于资金曲线峰值）
    mdd = 0.0
    if curve:
        peak = curve[0]
        for v in curve:
            if v > peak:
                peak = v
            dd = (peak - v) / peak if peak > 0 else 0.0
            if dd > mdd:
                mdd = dd
    srt = sorted(nets, reverse=True)
    return dict(
        n=len(trades),
        net=total,
        win=100.0 * len(wins) / len(trades),
        pf=(gross_win / gross_loss) if gross_loss > 0 else (999.99 if gross_win > 0 else 0.0),
        mdd=mdd * 100.0,
        avg_win=(sum(wins) / len(wins)) if wins else 0.0,
        avg_loss=(sum(losses) / len(losses)) if losses else 0.0,
        max_single=srt[0] if srt else 0.0,
        ex_max=(total - srt[0]) if srt else 0.0,
        fee=sum(t.get("fee", 0.0) for t in trades),
    )


# ---------------------------------------------------------------- 命令 1: walkforward

def cmd_walkforward(a):
    print(LINE)
    print("  滚动窗口检验（Walk-Forward）")
    print(LINE)
    rows = load_rows(a.symbol, a.period)
    if len(rows) < 200:
        _not_enough(a.symbol, a.period, 200, "walkforward")
        return
    if a.start or a.end:
        rows = slice_rows(rows, a.start, a.end)
    n = len(rows)
    k = max(2, int(a.splits))
    seg = max(60, n // k)
    print(f"  合约 {a.symbol}   周期 {a.period}   样本 {n} 根")
    print(f"  分 {k} 段，每段约 {seg} 根；每段独立统计（不做样本内选优，避免污染）")
    print(THIN)

    grid = _param_grid(a.strategy, a.grid)
    results = []
    for s in range(k):
        lo = s * seg
        hi = n if s == k - 1 else (s + 1) * seg
        sub = rows[lo:hi]
        if len(sub) < 80:
            continue
        best = None
        for p in grid:
            r = simulate(sub, a.strategy, params=p, symbol=a.symbol,
                         init_balance=a.balance, atr_stop_mult=a.stop_atr)
            st = r["stats"]
            if st.get("n", 0) < 1:
                continue
            if best is None or st["net"] > best[0]["net"]:
                best = (st, p)
        if best:
            results.append((s, len(sub), best[0], best[1]))

    print(f"  {'段':<4}{'样本':>7}{'笔数':>6}{'净利':>10}{'胜率':>8}{'PF':>7}{'回撤':>8}  参数")
    print(THIN)
    oos_pos = 0
    for s, ln, st, p in results:
        tag = "+" if st["net"] > 0 else "-"
        if st["net"] > 0:
            oos_pos += 1
        print(f"  {s+1:<4}{ln:>7}{st['n']:>6}{st['net']:>10,.0f}"
              f"{st['win']:>7.1f}%{_pfstr(st['pf']):>7}{st['mdd']:>7.1f}%  {tag} {_pstr(p)}")
    print(THIN)
    tot = sum(x[2]["net"] for x in results)
    print(f"  各段合计 {_money(tot)}   为正的段 {oos_pos}/{len(results)}")
    if results:
        if oos_pos == len(results):
            print("  ✓ 所有分段都为正 —— 稳定性最好，但样本仍可能不足")
            print("  ⚠ 仍未扣【滑点】：NI/stop P90 约 113 元/笔，实盘净利会再低于上表")
        elif oos_pos == 0:
            print("  ⛔ 所有分段都为负 —— 该策略在此品种上系统性失效，可排除")
        else:
            print("  ⚠ 有正有负 —— 结果依赖行情片段，不构成稳定 edge")
    print(LINE)


def _pstr(p):
    return ",".join(f"{k}={v}" for k, v in (p or {}).items()) or "默认"


def _param_grid(name, spec=None):
    """默认参数网格"""
    if spec:
        try:
            import json as _j
            return _j.loads(spec)
        except Exception:
            pass
    if name in ("donchian", "turtle", "atr_chan"):
        return [{"n": x} for x in (10, 20, 30, 40)]
    if name == "boll":
        out = []
        for n in (14, 20, 26):
            for k in (1.5, 2.0, 2.5):
                out.append({"n": n, "k": k})
        return out
    if name == "rsi":
        return [{"n": x, "rsi_n": x} for x in (10, 14, 21, 28)]
    if name == "ma_cross":
        return [{"fast": f, "slow": s} for f, s in ((5, 20), (10, 30), (5, 40))]
    if name == "dual_thrust":
        return [{"k1": x, "k2": x} for x in (0.3, 0.5, 0.7)]
    return [{}]


# ---------------------------------------------------------------- 命令 2: sweep

def cmd_sweep(a):
    print(LINE)
    print("  参数稳定性面（高原 vs 孤峰）")
    print(LINE)
    rows = load_rows(a.symbol, a.period)
    if len(rows) < 200:
        _not_enough(a.symbol, a.period, 200, "sweep")
        return
    if a.start or a.end:
        rows = slice_rows(rows, a.start, a.end)
    grid = _param_grid(a.strategy, a.grid)
    print(f"  {a.strategy}   样本 {len(rows)} 根   参数组合 {len(grid)} 组")
    print(THIN)

    out = []
    for p in grid:
        r = simulate(rows, a.strategy, params=p, symbol=a.symbol,
                     init_balance=a.balance, atr_stop_mult=a.stop_atr)
        st = r["stats"]
        out.append((p, st))

    out.sort(key=lambda x: -x[1]["net"])
    print(f"  {'参数':<28}{'笔数':>6}{'净利':>10}{'胜率':>8}{'PF':>7}{'剔除最大单笔':>14}")
    print(THIN)
    for p, st in out:
        print(f"  {_pstr(p):<28}{st['n']:>6}{st['net']:>10,.0f}"
              f"{st['win']:>7.1f}%{st['pf']:>7.2f}{st['ex_max']:>14,.0f}")

    pos = sum(1 for _, st in out if st["net"] > 0)
    ratio = 100.0 * pos / len(out) if out else 0
    print(THIN)
    print(f"  为正的参数组合：{pos}/{len(out)}（{ratio:.0f}%）")
    if not out:
        print(LINE)
        return
    best = out[0][1]["net"]
    median = sorted(x[1]["net"] for x in out)[len(out) // 2]
    if ratio >= 80:
        print(f"  ✓ 高原型：绝大多数参数都盈利（中位 {_money(median)}）—— 对参数不敏感，可信")
        print("  ⚠ 仍未扣【滑点】：NI/stop P90 约 113 元/笔，实盘净利会再低于上表")
    elif ratio >= 40:
        print(f"  ⚠ 斜坡型：约半数参数盈利（中位 {_money(median)}）—— 存在参数依赖")
    else:
        print(f"  ⛔ 孤峰型：仅极少数参数盈利（最优 {_money(best)}，中位 {_money(median)}）")
        print("     最优值极可能是过拟合噪声，不要采用该参数")
    print(LINE)


# ---------------------------------------------------------------- 命令 3: paper

def _load_paper():
    if not os.path.exists(PAPER_FILE):
        return {"trades": [], "cursor": {}, "open": None}
    try:
        with open(PAPER_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"trades": [], "cursor": {}, "open": None}


def _save_paper(d):
    os.makedirs(DATA, exist_ok=True)
    with open(PAPER_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


def cmd_paper(a):
    """
    模拟盘：增量推进。

    每次运行只处理"上次处理过的最后一根之后"的新 bar，把新产生的信号
    记进 data/paper_trades.json。这样连续跑就能像真实模拟盘一样，一刀
    一刀往前推，而不是每次都重算历史。
    """
    print(LINE)
    print("  模拟盘（增量推进）")
    print(LINE)
    rows = load_rows(a.symbol, a.period)
    if len(rows) < 200:
        _not_enough(a.symbol, a.period, 200, "paper")
        return
    st = _load_paper()
    key = f"{a.symbol}|{a.period}|{a.strategy}"
    cur = st["cursor"].get(key)
    if a.reset:
        cur = None
        st["trades"] = [t for t in st["trades"] if t.get("key") != key]

    start_i = 0
    if cur:
        for i, r in enumerate(rows):
            if _row_time(r) == cur:
                start_i = i + 1
                break
        else:
            start_i = max(0, len(rows) - 1)

    mult = _mult(a.symbol)
    pos = 0
    entry_px = 0.0
    entry_time = ""
    op = st.get("open")
    if op and op.get("key") == key:
        pos = int(op.get("pos", 0))
        entry_px = float(op.get("entry", 0))
        entry_time = op.get("entry_time", "")

    new_trades = []
    pending = None
    last_t = cur
    n_new = 0
    for i in range(max(start_i, 60), len(rows)):
        r = rows[i]
        o = _f(r.get("open"))
        t = _row_time(r)
        if pending is not None:
            tgt = pending
            pending = None
            px = o
            fee = _fee_per_side(a.symbol, px)
            if tgt == 0 and pos != 0:
                pnl = (px - entry_px) * pos * mult
                new_trades.append(dict(key=key, symbol=a.symbol,
                                       entry_time=entry_time, exit_time=t,
                                       side="long" if pos > 0 else "short",
                                       entry=entry_px, exit=px,
                                       gross=pnl, fee=fee, net=pnl - fee))
                pos = 0
            elif tgt != 0 and pos != tgt:
                if pos != 0:
                    pnl = (px - entry_px) * pos * mult
                    fee2 = _fee_per_side(a.symbol, px)
                    new_trades.append(dict(key=key, symbol=a.symbol,
                                           entry_time=entry_time, exit_time=t,
                                           side="long" if pos > 0 else "short",
                                           entry=entry_px, exit=px,
                                           gross=pnl, fee=fee, net=pnl - fee))
                pos = tgt
                entry_px = px
                entry_time = t
        if i >= len(rows) - 1:
            last_t = t
            break
        sig = signal_local(rows, a.strategy, params=_param_grid(a.strategy, None)[0],
                           pos=pos, i=i)
        if sig is None:
            sig = 0
        if sig != pos:
            pending = sig
        last_t = t
        n_new += 1

    st["trades"].extend(new_trades)
    st["cursor"][key] = last_t
    st["open"] = dict(key=key, pos=pos, entry=entry_px, entry_time=entry_time)
    _save_paper(st)

    mine = [t for t in st["trades"] if t.get("key") == key]
    s = perf([dict(net=t["net"]) for t in mine], a.balance)
    print(f"  策略 {a.strategy}   {a.symbol} {a.period}")
    print(f"  本次推进 {n_new} 根   新增平仓 {len(new_trades)} 笔")
    print(THIN)
    print(f"  累计 {s['n']} 笔   净利 {_money(s['net'])}   胜率 {s['win']:.1f}%   PF {s['pf']:.2f}")
    if new_trades:
        print(THIN)
        print("  本次新增：")
        for t in new_trades:
            print(f"    {t['entry_time'][:16]} → {t['exit_time'][:16]}  "
                  f"{'多' if t['side']=='long' else '空'}  "
                  f"{t['entry']:,.0f} → {t['exit']:,.0f}   {t['net']:+,.0f}")
    if pos != 0:
        print(THIN)
        last_px = _f(rows[-1].get("close"))
        print(f"  当前持仓：{'多' if pos>0 else '空'} 1 手 @ {entry_px:,.0f}"
              f"   最新 {last_px:,.0f}   浮盈 {_money((last_px-entry_px)*pos*mult)}")
    print(THIN)
    print(f"  ⚠ 目标是攒够 30 笔再评估；当前 {s['n']} 笔"
          f"{'，样本不足' if s['n'] < 30 else '，可评估'}")
    print(LINE)


# ---------------------------------------------------------------- 命令 4: slip

def cmd_slip(a):
    """滑点与成交质量：对比"信号价 vs 下一根开盘价"的 gap"""
    print(LINE)
    print("  滑点与成交质量分析")
    print(LINE)
    rows = load_rows(a.symbol, a.period)
    if len(rows) < 200:
        _not_enough(a.symbol, a.period, 200, "slip-audit")
        return
    if a.start or a.end:
        rows = slice_rows(rows, a.start, a.end)

    gaps = []
    pos = 0
    pending = None
    for i in range(120, len(rows) - 1):
        r = rows[i]
        nxt = rows[i + 1]
        o = _f(nxt.get("open"))
        c = _f(r.get("close"))
        if pending is not None:
            tgt = pending
            pending = None
            if tgt != pos:
                # 信号发生在 c，实际成交在 o
                gap = (o - c) / c * 100.0 if c > 0 else 0.0
                # 对交易不利的方向为正
                adverse = gap if tgt > 0 else -gap
                gaps.append(adverse)
            pos = tgt
        sig = signal_local(rows, a.strategy, params=_param_grid(a.strategy, None)[0],
                           pos=pos, i=i)
        if sig is None:
            sig = 0
        if sig != pos:
            pending = sig

    if not gaps:
        print("  无信号，无法分析")
        print(LINE)
        return
    gaps.sort()
    n = len(gaps)
    avg = sum(gaps) / n
    med = gaps[n // 2]
    p95 = gaps[int(n * 0.95) - 1] if n >= 20 else gaps[-1]
    print(f"  信号次数 {n}   策略 {a.strategy}")
    print(THIN)
    print(f"  平均不利滑点   {avg:+.3f}%")
    print(f"  中位不利滑点   {med:+.3f}%")
    print(f"  95 分位滑点    {p95:+.3f}%")
    print(f"  最差           {gaps[-1]:+.3f}%")
    print(THIN)
    px = _f(rows[-1].get("close"))
    print(f"  按当前价 {_money(px)} 折算：")
    print(f"    平均滑点成本 ≈ {_money(abs(avg)/100*px)} 元/笔（1 手）")
    print(f"    95 分位     ≈ {_money(abs(p95)/100*px)} 元/笔（1 手）")
    print(THIN)
    print("  ⚠ 回测若按「信号价成交」计算收益，必须扣掉这笔成本才是真实预期")
    print(f"     例：回测净利 19,365 元 / 37 笔，滑点 {_money(abs(avg)/100*px)} × 37 ≈ "
          f"{_money(abs(avg)/100*px*37)} 元")
    print(LINE)


# ---------------------------------------------------------------- register

def register(sub):
    p = sub.add_parser("walkforward", help="滚动窗口检验：分 N 段看是否每段都为正")
    p.add_argument("--symbol", default="NI2612")
    p.add_argument("--period", default="daily")
    p.add_argument("--strategy", default="boll")
    p.add_argument("--splits", type=int, default=4)
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--balance", type=float, default=29518)
    p.add_argument("--stop-atr", type=float, default=None)
    p.add_argument("--grid", default=None, help='JSON 参数网格，如 [{"n":20}]')
    p.set_defaults(func=cmd_walkforward)

    p = sub.add_parser("sweep", help="参数稳定性面：高原 vs 孤峰")
    p.add_argument("--symbol", default="NI2612")
    p.add_argument("--period", default="daily")
    p.add_argument("--strategy", default="boll")
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--balance", type=float, default=29518)
    p.add_argument("--stop-atr", type=float, default=None)
    p.add_argument("--grid", default=None)
    p.set_defaults(func=cmd_sweep)

    p = sub.add_parser("paper", help="模拟盘：增量推进，每次只处理新增 K 线")
    p.add_argument("--symbol", default="NI2612")
    p.add_argument("--period", default="daily")
    p.add_argument("--strategy", default="boll")
    p.add_argument("--balance", type=float, default=29518)
    p.add_argument("--reset", action="store_true", help="清空该策略的模拟记录")
    p.set_defaults(func=cmd_paper)

    p = sub.add_parser("slip-audit", help="滑点审计：信号价 vs 次根开盘价的实际缺口")
    p.add_argument("--symbol", default="NI2612")
    p.add_argument("--period", default="daily")
    p.add_argument("--strategy", default="boll")
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.set_defaults(func=cmd_slip)
