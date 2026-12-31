# -*- coding: utf-8 -*-
"""
expand.py —— 第三档：扩展

命令：
  scan    全市场扫描：用指定策略扫所有品种，结合"能不能做"给出可操作清单
  alloc   多品种组合：相关性矩阵 + 资金分配建议（避免全押一个品种）

设计原则：
  全市场扫描不是为了"找更多机会"，而是为了回答一个问题：
  **在你这个账户规模下，哪些品种的颗粒度是合适的。**

  沪镍 1 手保证金占 48%、单笔止损必然破纪律线（1,010 > 1,000），
  这是结构性矛盾，不是水平问题。scan 把"能做的品种"直接列出来。
"""
import os
import json
import math

import engine as E
import universe as U
import history as H
import market as M
import verify as V
import discipline as D
import discipline_cmds as DC

HERE = os.path.dirname(os.path.abspath(__file__))
LINE = "=" * 76
THIN = "-" * 76


def _money(x):
    return f"{x:,.0f}"


def _base(sym):
    s = (sym or "").upper()
    while s and s[-1].isdigit():
        s = s[:-1]
    return s


def _mult(sym):
    try:
        return float(U.ALL[_base(sym)].get("mult", 1) or 1)
    except Exception:
        return 1.0


def _name(sym):
    try:
        return U.ALL[_base(sym)].get("name", sym)
    except Exception:
        return sym


def _load_rows(sym):
    """
    载入日线。项目里连续合约存的是 NI0 / SS0 / AG0（带 0 后缀），
    而用户命令行习惯写 NI / SS / AG —— 直接 H.load('NI') 会拿到空，
    导致后面相关性、ATR 全部算不出来。这里两种写法都试。
    """
    for k in (sym, sym + "0", _base(sym) + "0"):
        try:
            r = H.load(k) or []
        except Exception:
            r = []
        if len(r) >= 20:
            return r
    return []


def _px(sym, live=False):
    """
    取价。默认优先本地日线收盘（快、离线可用）——scan/alloc 要扫几十个
    品种，逐个联网在无网络环境下会等满超时，一次扫描能卡好几分钟。
    需要实时价时显式 live=True。
    """
    if live:
        q, src, stale, warn = M.quote_resilient(sym)
        if q and float(q.get("last") or 0) > 0:
            return float(q["last"]), src
    rows = _load_rows(sym)
    if rows:
        return float(rows[-1].get("close") or 0), "本地日线收盘"
    if not live:
        q, src, stale, warn = M.quote_resilient(sym)
        if q and float(q.get("last") or 0) > 0:
            return float(q["last"]), src
    return 0.0, "无数据"


def _atr_pct(sym, rows=None):
    """ATR 占价格百分比（用于估单笔止损）"""
    rows = rows or _load_rows(sym)
    if len(rows) < 20:
        return None
    try:
        # ⚠ history.atr 返回的是元组 (atr值, 样本数, 方法名)，不是标量。
        #   直接拿去做除法会抛 TypeError，被 except 吞掉后表现为"无止损数据"。
        a = H.atr(rows, 14)
        if isinstance(a, (tuple, list)):
            a = a[0]
        c = float(rows[-1].get("close") or 0)
        if a and c > 0:
            return float(a) / c
    except Exception:
        pass
    return None


# ============================================================ scan

def cmd_scan(a):
    print(LINE)
    print("  全市场扫描")
    print(LINE)
    cfg = E.load_config()
    equity = float(cfg.get("equity", 0) or 0)
    if equity <= 0:
        equity = E.recalc_equity(save=False) or 0
    loss_cap = float(cfg.get("loss_cap", 1000) or 1000)
    print(f"  账户权益 {_money(equity)}   单笔亏损上限 {_money(loss_cap)}")
    print(f"  策略 {a.strategy}   周期 {a.period}   信号阈值 {a.signal}")
    print(THIN)

    syms = [s for s in U.ALL.keys()]
    if a.symbols:
        want = [x.strip().upper() for x in a.symbols.split(",")]
        syms = [s for s in syms if s in want]
    else:
        # ⚠ 与 fit 同源：默认剔除中金所金融期货。
        #   之前 scan 只在文档里说剔除了，实际没剔，于是 TF/TS 这种
        #   1 手保证金 180%/278%（超过账户全部权益）的品种仍显示「✓ 可做」。
        syms = [s for s in syms if not E.is_futures_symbol(s)]
    if a.exclude_dead:
        dead = {"FB", "BB", "WR", "RS", "RI", "JR", "LR", "PM", "WH"}
        syms = [s for s in syms if s not in dead]

    out = []
    for sym in syms:
        rows = _load_rows(sym)
        if len(rows) < 120:
            continue
        if a.period != "daily":
            mr = H.load_min(sym, int(a.period)) or []
            if len(mr) >= 120:
                rows = mr
        sig = V.signal_local(rows, a.strategy, params=None, pos=0)
        if sig is None:
            sig = 0
        if a.signal != "all" and (
                (a.signal == "long" and sig <= 0) or
                (a.signal == "short" and sig >= 0)):
            continue
        px, src = _px(sym, live=a.live)
        if px <= 0:
            continue
        ap = _atr_pct(sym, rows)
        # 1 手止损额（按 intraday 1×ATR）
        stop_amt = ap * px * _mult(sym) if ap else None
        # 保证金占比
        try:
            sp = E.spec(sym, px=px)
            mg = E.margin(sp, px, 1)
            mg_pct = mg / equity * 100 if equity > 0 else 0
        except Exception:
            mg, mg_pct = 0, 0
        out.append(dict(sym=sym, name=_name(sym), sig=sig, px=px,
                        atr_pct=ap, stop_amt=stop_amt, margin=mg,
                        margin_pct=mg_pct, src=src))

    if not out:
        print("  无符合条件的品种")
        print(LINE)
        return

    # 可开手数：止损预算与保证金上限取小者
    # ⚠ 之前只按止损算，RR 粳米给到 7 手（保证金占 85%），
    #   实际反向波动会直接追保。与 fit 统一为 40% 上限。
    MARGIN_CAP = 0.40
    for x in out:
        sa = x["stop_amt"] or 0
        mg = x["margin"] or 0
        q_stop = int(loss_cap // sa) if sa > 0 else 0
        q_mg = int(equity * MARGIN_CAP // mg) if mg > 0 else 0
        x["qty"] = max(0, min(q_stop, q_mg))
        x["qty_by"] = ("保证金" if (q_mg and q_mg < q_stop)
                       else ("止损" if q_stop else "—"))
        # 1 手保证金超过账户全部权益 → 根本开不了，不能算"可做"
        x["can"] = bool(sa and sa <= loss_cap and x["margin_pct"] <= 100)

    # 排序：先按"能做"，再按保证金占比升序
    out.sort(key=lambda x: (0 if x["can"] else 1, x["margin_pct"]))
    ok_cnt = sum(1 for x in out if x["can"])

    print(f"  {'合约':<7}{'名称':<10}{'信号':<6}{'最新':>10}"
          f"{'1手止损':>10}{'保证金占':>9}{'可开':>7}{'受限':>6}  结论")
    print(THIN)
    for x in out[:a.top]:
        sig_t = "做多" if x["sig"] > 0 else ("做空" if x["sig"] < 0 else "观望")
        sa = x["stop_amt"]
        sa_s = _money(sa) if sa else "—"
        if x["margin_pct"] > 100:
            verdict = "⛔ 1手保证金超账户"
        elif not x["can"]:
            verdict = "⛔ 止损破纪律线"
        else:
            verdict = "✓ 可做"
            if x["margin_pct"] > MARGIN_CAP * 100:
                verdict += " ⚠保证金偏重"
        print(f"  {x['sym']:<7}{x['name']:<10}{sig_t:<6}{x['px']:>10,.0f}"
              f"{sa_s:>10}{x['margin_pct']:>8.1f}%{x['qty']:>7}"
              f"{x['qty_by']:>6}  {verdict}")
    print(THIN)
    print(f"  共 {len(out)} 个品种有信号；其中 {ok_cnt} 个单笔止损在纪律线以内"
          f"（可开手数另受保证金 {MARGIN_CAP*100:.0f}% 约束）")
    print(THIN)
    print("  ⚠ 扫描只回答「能不能做」，不回答「该不该做」")
    print("     信号本身是否具备 edge，要用 walkforward / sweep 单独验证")
    print(LINE)


# ============================================================ alloc

def cmd_alloc(a):
    print(LINE)
    print("  多品种组合：相关性 + 资金分配")
    print(LINE)
    cfg = E.load_config()
    equity = float(cfg.get("equity", 0) or 0)
    if equity <= 0:
        equity = E.recalc_equity(save=False) or 0
    syms = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    if len(syms) < 2:
        print("  至少给 2 个品种，如 --symbols NI,SS,AG")
        print(LINE)
        return
    print(f"  账户权益 {_money(equity)}")
    print(f"  品种：{' / '.join(syms)}")
    print(THIN)

    # 1) 日收益率序列
    series = {}
    for s in syms:
        rows = _load_rows(s)
        cl = [float(r.get("close") or 0) for r in rows][-a.lookback:]
        rets = []
        for i in range(1, len(cl)):
            if cl[i - 1] > 0 and cl[i] > 0:
                rets.append(cl[i] / cl[i - 1] - 1)
        series[s] = rets

    # 2) 相关性矩阵
    # ⚠ 口径冲突：本表用「最近 N 日日收益率」自算，而 spread / portfolio 用
    #   corr_real.json 的全样本实测值。实测 NI-SS 前者的 250 日窗口给出 0.79，
    #   后者全样本只有 0.60 —— 同一对品种两个数，不说明口径会让人无所适从。
    print(f"  相关性矩阵（日收益率，最近 {a.lookback} 个交易日自算）：")
    print(THIN)
    hdr = "        " + "".join(f"{s:>9}" for s in syms)
    print(hdr)
    corr = {}
    for i, s1 in enumerate(syms):
        row = f"  {s1:<6}"
        for s2 in syms:
            if s1 == s2:
                c = 1.0
            else:
                c = _corr(series[s1], series[s2])
            corr[(s1, s2)] = c
            row += f"{c:>9.2f}"
        print(row)
    print(THIN)

    # 3) 分散度判定
    off = [corr[(a_, b_)] for i, a_ in enumerate(syms)
           for b_ in syms[i + 1:]]
    avg_c = sum(off) / len(off) if off else 0
    print(f"  平均两两相关性 {avg_c:+.2f}")
    # 与实测库对照，避免"两个命令两个数"却无从判断该信谁
    try:
        import correlation as CR
        _pairs = [(x, y) for i, x in enumerate(syms) for y in syms[i + 1:]]
        _cmp = []
        for x, y in _pairs:
            if CR.real(x, y):
                _full = CR.corr(x, y)
                try:
                    _st = CR.corr(x, y, "stress")
                except Exception:
                    _st = None
                _cmp.append((x, y, corr[(x, y)], _full, _st))
        if _cmp:
            print(THIN)
            print("  口径对照（同一配对在不同窗口下的差异）：")
            print(f"    {'配对':<10}{'近N日自算':>10}{'全样本实测':>12}"
                  f"{'动荡期':>10}{'偏差':>9}")
            for x, y, _w, _f, _s in _cmp:
                _d = _w - _f
                _flag = "  ⚠" if abs(_d) >= 0.15 else ""
                print(f"    {x+'/'+y:<10}{_w:>10.2f}{_f:>12.2f}"
                      f"{(_s if _s is not None else 0):>10.2f}{_d:>+9.2f}{_flag}")
            _big = [c for c in _cmp if abs(c[2] - c[3]) >= 0.15]
            if _big:
                print(THIN)
                print("  ⚠ 近期相关性与全样本差异 ≥0.15 —— 说明关系在漂移，")
                print("     做组合分散请以【全样本/动荡期】为准，近窗口值只反映当下。")
    except Exception:
        pass
    high = [(a_, b_, corr[(a_, b_)]) for i, a_ in enumerate(syms)
            for b_ in syms[i + 1:] if corr[(a_, b_)] >= 0.7]
    if high:
        print(THIN)
        for a_, b_, c in high:
            print(f"  ⛔ {a_} 与 {b_} 相关性 {c:+.2f} —— 同时持有等于加杠杆，不是分散")
        print("     建议：高相关的品种只留一个，避免名义分散、实际集中")
    elif avg_c >= 0.4:
        print("  ⚠ 中度相关 —— 分散有限，需控制总仓位")
    else:
        print("  ✓ 相关性较低 —— 组合有价值")
    print(THIN)

    # 4) 资金分配：按「1 手止损额」反比分配，且保证保证金总和可控
    loss_cap = float(cfg.get("loss_cap", 1000) or 1000)
    print("  资金分配建议（约束：单笔止损 ≤ 纪律线，总保证金 ≤ 权益 40%）：")
    print(THIN)
    info = []
    for s in syms:
        px, src = _px(s, live=a.live)
        ap = _atr_pct(s)
        sa = ap * px * _mult(s) if (ap and px > 0) else None
        try:
            sp = E.spec(s, px=px)
            mg = E.margin(sp, px, 1)
        except Exception:
            mg = 0
        info.append(dict(sym=s, px=px, stop=sa, margin=mg))

    budget_m = equity * a.max_margin
    print(f"  {'合约':<7}{'1手止损':>10}{'1手保证金':>11}"
          f"{'建议手数':>9}{'占用保证金':>12}{'占总权益':>9}")
    # 贪心分配：优先给「保证金占用低、单笔止损不破纪律线」的品种，
    # 直到总保证金预算用完。不做平均分摊——平均分摊在每个品种都差一点
    # 开不起 1 手时会给出全 0 的无用建议。
    order = sorted([x for x in info if x["stop"] and x["stop"] > 0],
                   key=lambda x: (x["margin"] or 0))
    alloc = {x["sym"]: 0 for x in info}
    tot_m = 0.0
    for x in order:
        sa = x["stop"]
        q_cap = max(0, int(loss_cap // sa))          # 纪律线约束
        room = budget_m - tot_m
        q_room = int(room // x["margin"]) if x["margin"] > 0 else 0
        q = min(q_cap, q_room)
        alloc[x["sym"]] = q
        tot_m += x["margin"] * q
    for x in info:
        sa = x["stop"]
        q = alloc[x["sym"]]
        used = x["margin"] * q
        if not sa or sa <= 0:
            print(f"  {x['sym']:<7}{'—':>10}{_money(x['margin']):>11}{'—':>9}")
            continue
        tag = "" if q > 0 else "  ← 预算/纪律线内开不起"
        print(f"  {x['sym']:<7}{_money(sa):>10}{_money(x['margin']):>11}"
              f"{q:>9}{_money(used):>12}"
              f"{(used/equity*100 if equity>0 else 0):>8.1f}%{tag}")
    print(THIN)
    print(f"  合计占用保证金 {_money(tot_m)}（占总权益 "
          f"{tot_m/equity*100 if equity>0 else 0:.1f}%）")
    zero = [x['sym'] for x in info if not x['stop'] or x['stop'] <= 0]
    if zero:
        print(f"  ⚠ 无止损数据：{', '.join(zero)}")
    q0 = [x['sym'] for x in info
          if x['stop'] and x['stop'] > 0 and int(loss_cap // x['stop']) < 1]
    if q0:
        print(THIN)
        print(f"  ⛔ 这些品种 1 手就破纪律线（{_money(loss_cap)}）：{', '.join(q0)}")
        print("     在你的账户规模下无法合规交易，需换品种或增加权益")
    print(LINE)


def _corr(xs, ys):
    n = min(len(xs), len(ys))
    if n < 10:
        return 0.0
    xs = xs[-n:]; ys = ys[-n:]
    mx = sum(xs) / n; my = sum(ys) / n
    num = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx <= 0 or dy <= 0:
        return 0.0
    return num / (dx * dy)


# ============================================================ register

def register(sub):
    p = sub.add_parser("scan", help="全市场扫描：有信号的品种 + 能不能做")
    p.add_argument("--strategy", default="boll")
    p.add_argument("--period", default="daily")
    p.add_argument("--signal", default="all", choices=["all", "long", "short"])
    p.add_argument("--symbols", default=None, help="限定品种，逗号分隔")
    p.add_argument("--top", type=int, default=20)
    p.add_argument("--exclude-dead", action="store_true", default=True)
    p.add_argument("--live", action="store_true",
                   help="联网取实时价（默认用本地日线收盘，扫全市场快得多）")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("alloc", help="多品种组合：相关性矩阵 + 资金分配")
    p.add_argument("--symbols", default="NI,SS,AG")
    p.add_argument("--lookback", type=int, default=250)
    p.add_argument("--live", action="store_true", help="联网取实时价")
    p.add_argument("--max-margin", type=float, default=0.40,
                   help="总保证金占权益上限（默认0.40）")
    p.set_defaults(func=cmd_alloc)
