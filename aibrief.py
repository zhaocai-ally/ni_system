# -*- coding: utf-8 -*-
"""
aibrief —— 只读辅助：生成给 AI 分析的上下文包。

设计原则（务必遵守，改动前先读）：
  1. 单向：本模块只"读本地数据 → 生成 Markdown"，不联网、不调用任何模型、
     不请求任何外部服务。AI 分析发生在用户侧对话里，结论不回写本系统。
  2. 只读：禁止写入 trades.json / positions.json / config.json。
     允许触发缓存懒重建（correlation 的 auto_cache），因为那只刷新派生缓存，
     但必须在输出中标注，让用户知道"这次读了盘"。
  3. 脱敏：绝不读取 tq_account.json，绝不输出账号、密码、手机号。
     输出前做一遍正则扫描，命中疑似凭据即替换为 ***。
  4. 口径自曝：凡是系统内部已知的多口径问题，主动写进"风险与口径提示"，
     避免 AI 拿错数、也避免用户被同一份数据里的矛盾值误导。

用法：
  python ni.py aibrief                 # 写入 data/ai_context_YYYYMMDD.md
  python ni.py aibrief --stdout        # 打印到终端
  python ni.py aibrief --full          # 含品种适配、时段结论等重模块
  python ni.py aibrief --days 60       # 只统计最近 N 天
"""

import os
import re
import io
import json
import math
from datetime import datetime, timedelta

import engine as E
import discipline as D

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")

# 疑似凭据的正则（输出前扫描，命中即打码）
_SECRET_PAT = [
    re.compile(r"1[3-9]\d{9}"),                      # 手机号
    re.compile(r"(?i)(password|passwd|pwd)\s*[:=]\s*\S+"),
    re.compile(r"(?i)(api[_-]?key|token|secret)\s*[:=]\s*\S+"),
]


def _mask(text):
    """输出前脱敏：命中疑似凭据即替换。"""
    for pat in _SECRET_PAT:
        text = pat.sub("***", text)
    return text


def _f(x, nd=2):
    try:
        if x is None:
            return "—"
        return f"{float(x):,.{nd}f}"
    except Exception:
        return str(x)


def _pct(x, nd=1):
    try:
        if x is None:
            return "—"
        return f"{float(x) * 100:.{nd}f}%"
    except Exception:
        return str(x)


# ---------------------------------------------------------------- 数据新鲜度

def _median(v):
    """中位数。持仓时长一类右偏分布必须用它，均值会被极端值拉飞。"""
    if not v:
        return None
    s = sorted(v)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2.0


def _cache_age():
    """各缓存距今天数。只读：只看文件 mtime / 内部 updated 字段。"""
    rows = []

    def _add(name, path, key=None):
        try:
            if not os.path.exists(path):
                rows.append((name, None, "缺失"))
                return
            mt = datetime.fromtimestamp(os.path.getmtime(path))
            days = (datetime.now() - mt).days
            tag = "✓ 新鲜" if days <= 7 else ("⚠ 偏旧" if days <= 30 else "✕ 陈旧")
            rows.append((name, days, tag))
        except Exception:
            rows.append((name, None, "读取失败"))

    _add("日线库", os.path.join(DATA, "history"))
    _add("ATR 库", os.path.join(DATA, "atr_by_tf.json"))
    _add("相关性库", os.path.join(DATA, "corr_real.json"))
    _add("滑点模型", os.path.join(DATA, "slip_model.json"))
    _add("休市日历", os.path.join(DATA, "calendar.json"))
    _add("合约表", os.path.join(DATA, "contracts.json"))
    return rows


# ---------------------------------------------------------------- 交易统计

def _trade_stats(trades):
    """与 discipline 口径一致的统计。纯计算，无副作用。"""
    if not trades:
        return None
    pnls = [float(t.get("pnl") or 0) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    n = len(pnls)
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))

    avg_win = gross_win / len(wins) if wins else 0.0
    avg_loss = gross_loss / len(losses) if losses else 0.0
    winrate = len(wins) / n
    # 盈亏比 = 平均盈利 / 平均亏损（与 kelly / cost 命令同口径）
    rr = (avg_win / avg_loss) if avg_loss > 0 else None

    total = sum(pnls)
    # 剔除最大单笔后的净利 —— 检验是否靠单笔撑着
    mx = max(pnls) if pnls else 0
    ex_max = total - mx

    # 手续费
    # ⚠ 原为 sum(t['fee'])，与 discipline / freq 的「名义×费率」口径差 4.2 倍
    #   （158.40 vs 669）。统一走 discipline.fee_breakdown：有记录用记录、
    #   缺失按费率补估，并保留两个口径供比对。
    fees = sum(float(t.get("fee") or 0) for t in trades)
    try:
        import discipline as _D
        _cfg = E.load_config() if hasattr(E, "load_config") else {}
        _fr = float(_cfg.get("fee_rate", 0.0001)) if isinstance(_cfg, dict) else 0.0001
        fee_bd = _D.fee_breakdown(trades, _fr)
    except Exception:
        fee_bd = None

    # 时间跨度 → 月频
    ts = []
    for t in trades:
        s = t.get("time") or t.get("opened_at") or ""
        try:
            ts.append(datetime.strptime(s[:10], "%Y-%m-%d"))
        except Exception:
            pass
    months = 1.0
    if len(ts) >= 2:
        days = (max(ts) - min(ts)).days
        months = max(days / 30.0, 0.5)

    # 方向 / 风格 / 品种分解
    by_side = {}
    by_style = {}
    by_symbol = {}
    for t in trades:
        sd = t.get("side") or "—"
        st = t.get("style") or "—"
        sym = t.get("symbol") or "—"
        p = float(t.get("pnl") or 0)
        a = by_side.setdefault(sd, [0, 0.0, 0, 0, 0.0, 0.0])
        a[0] += 1          # 笔数
        a[1] += p          # 净盈亏
        if p > 0:
            a[2] += 1      # 盈利笔数
            a[4] += p      # 盈利总额
        elif p < 0:
            a[3] += 1      # 亏损笔数
            a[5] += p      # 亏损总额（负）
        b = by_style.setdefault(st, [0, 0.0])
        b[0] += 1
        b[1] += p
        c = by_symbol.setdefault(sym, [0, 0.0, 0.0])
        c[0] += 1
        c[1] += p
        c[2] += float(t.get("fee") or 0)

    # 持有时长：均值会被极端值拉飞，必须同时给中位数
    hs = [float(t.get("hold_hours") or 0) for t in trades if t.get("hold_hours")]
    avg_hold = sum(hs) / len(hs) if hs else None
    med_hold = _median(hs) if hs else None

    # 按风格的持仓时长（均值 vs 中位）—— 用于识别"均值被少数长仓污染"
    hold_by_style = {}
    for t in trades:
        st = t.get("style") or "—"
        h = t.get("hold_hours")
        if h is None:
            continue
        hold_by_style.setdefault(st, []).append(float(h))
    hold_by_style = {
        k: {"n": len(v), "avg": sum(v) / len(v), "med": _median(v),
            "max": max(v)}
        for k, v in hold_by_style.items()
    }

    # 当日平仓笔数（平今加收只针对这些）
    same_day = 0
    for t in trades:
        o = (t.get("opened_at") or t.get("time") or "")[:10]
        c = (t.get("time") or "")[:10]
        if o and c and o == c:
            same_day += 1

    # 数据质量：缺费用 / 开仓时间不确定（会让上面的口径失真）
    no_fee = sum(1 for t in trades if not float(t.get("fee") or 0))
    uncertain = sum(1 for t in trades if t.get("opened_at_uncertain"))
    zero_hold = sum(1 for t in trades
                    if float(t.get("hold_hours") or 0) == 0)

    return {
        "n": n, "total": total, "winrate": winrate, "rr": rr,
        "avg_win": avg_win, "avg_loss": avg_loss,
        "gross_win": gross_win, "gross_loss": gross_loss,
        "ex_max": ex_max, "max_single": mx, "fees": fees,
        "per_month": n / months, "months": months,
        "by_side": by_side, "by_style": by_style,
        "by_symbol": by_symbol,
        "avg_hold": avg_hold, "med_hold": med_hold,
        "hold_by_style": hold_by_style, "same_day": same_day,
        "no_fee": no_fee, "uncertain": uncertain, "zero_hold": zero_hold,
        "fee_bd": fee_bd,
        "violations": sum(1 for t in trades if t.get("violation")),
    }


def _drawdown(trades, initial):
    """资金曲线最大回撤（÷峰值口径，与 curve 命令同源）。

    equity_curve 返回 dict：{points, final, mdd, peak, initial}
    其中 mdd 为负值（÷ 峰值），此处取绝对值展示。
    """
    try:
        res = D.equity_curve(trades, initial)
    except Exception:
        return None
    if not isinstance(res, dict):
        return None
    pts = res.get("points") or []
    if not pts:
        return None
    mdd = abs(float(res.get("mdd") or 0.0))
    return mdd, float(res.get("peak") or 0.0), float(res.get("final") or 0.0)


# ---------------------------------------------------------------- 平今敏感度

def _close_today_sens(trades, sym_mult):
    """按不同平今倍数重算已实现净利。

    ⚠ 这是事后敏感性测算，不是预测：假定每笔 fee 由「开仓段 + 平仓段」
      等额构成（导入流水按 3.30+3.30 记，即基线 ×1），当日平仓笔的
      平仓段乘以平今倍数。券商实际收多少**仍需人工确认**。
    """
    base = []
    for t in trades:
        f = float(t.get("fee") or 0)
        o = (t.get("opened_at") or t.get("time") or "")[:10]
        c = (t.get("time") or "")[:10]
        same = bool(o and c and o == c)
        sym = (t.get("symbol") or "").upper()
        # ⚠ fee=0 的笔（缺记录）若直接按 0 参与测算，其平今成本会被完全
        #   漏掉（#26 是亏损单，影响尤其大）。改用理论值补估。
        if f <= 0:
            try:
                import discipline as _D
                f = float(_D._fee_of(t))
            except Exception:
                f = 0.0
        base.append((f, same, sym, float(t.get("pnl") or 0)))
    if not base:
        return None

    def _net(mult_of):
        tot = 0.0
        extra = 0.0
        for f, same, sym, pnl in base:
            half = f / 2.0
            m = mult_of(sym)
            close_fee = half * m if same else half
            tot += pnl - (half + close_fee - f)   # 在原净利上扣差额
            extra += (half + close_fee - f)
        return tot, extra

    rows = []
    for label, fn_m in (
        ("×1（基线）", lambda s_: 1.0),
        ("×5", lambda s_: 5.0),
        ("×15", lambda s_: 15.0),
        ("×20", lambda s_: 20.0),
    ):
        net, extra = _net(fn_m)
        rows.append((label, net, extra))
    # 当前已校准值
    cur_net, cur_extra = _net(lambda s_: float(sym_mult.get(s_, 1.0)))
    return {"rows": rows, "current": (cur_net, cur_extra),
            "mult": dict(sym_mult)}


# ---------------------------------------------------------------- 生成

def build(full=False, days=None):
    """生成 Markdown 上下文包。返回 (markdown_text, meta)。"""
    cfg = E.load_config()
    equity = float(cfg.get("equity") or 0)
    trades = E.load_trades() or []
    positions = []
    try:
        positions = E.load_positions() or []
    except Exception:
        positions = []

    # 按天数过滤（只影响统计展示，不动数据）
    shown = trades
    if days:
        cut = datetime.now() - timedelta(days=int(days))
        kept = []
        for t in trades:
            s = (t.get("time") or t.get("opened_at") or "")[:10]
            try:
                if datetime.strptime(s, "%Y-%m-%d") >= cut:
                    kept.append(t)
            except Exception:
                kept.append(t)
        shown = kept

    st = _trade_stats(shown)
    initial = cfg.get("initial_capital")
    if initial in (None, 0):
        initial = equity - sum(float(t.get("pnl") or 0) for t in trades)
    initial = float(initial or equity)

    dd_info = _drawdown(shown, initial)

    L = []
    A = L.append
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    A("# 期货风控系统 · 只读上下文包")
    A("")
    A(f"- 生成时间：{now}")
    A(f"- 统计区间：{'最近 ' + str(days) + ' 天' if days else '全部历史'}（{len(shown)} / {len(trades)} 笔）")
    A("- 生成方式：本地只读分析，**未联网、未调用任何模型、未写入任何交易数据**")
    A("- 用途：把下面内容整段复制给 AI 做分析。AI 的结论**不会**回写本系统。")
    A("")

    # ---- 1 账户
    A("## 1. 账户")
    A("")
    A("| 项 | 值 |")
    A("|---|---|")
    pnl_sum = sum(float(t.get("pnl") or 0) for t in trades)
    A(f"| 当前权益 | {_f(equity)} 元 |")
    A(f"| 初始本金 | {_f(initial)} 元 |")
    A(f"| 累计盈亏 | {_f(pnl_sum)} 元 |")
    if initial > 0:
        A(f"| 收益率 | {_pct(pnl_sum / initial)} |")
    A(f"| 单笔纪律线 | {_f(cfg.get('loss_cap') or 1000)} 元 |")
    A(f"| 月频上限 | {cfg.get('freq_cap_month') or '—'} 笔 |")
    # 熔断阈值是 dict，直接塞进表格会吐出花括号，逐项展开
    _cir = cfg.get('circuit')
    if isinstance(_cir, dict):
        _cir_s = "；".join(
            f"{k}={v}" for k, v in _cir.items()
            if not isinstance(v, (dict, list)))
        A(f"| 熔断阈值 | {_cir_s or '—'} |")
    else:
        A(f"| 熔断阈值 | {_cir or '—'} |")
    # 对账缺口：权益 - 本金 与 逐笔累计 之差，属于未记账项
    _gap = equity - initial - pnl_sum
    if abs(_gap) >= 0.01:
        A(f"| 对账缺口 | {_f(_gap)} 元 | "
          f"权益−本金={_f(equity - initial)}，逐笔累计={_f(pnl_sum)}，"
          f"差值为未记账项（手续费/流水缺失），**不要用改本金去凑** |")
    A("")

    # ---- 2 持仓
    A("## 2. 持仓")
    A("")
    if not positions:
        A("当前**无持仓**。")
    else:
        A("| 品种 | 方向 | 开仓价 | 手数 | 止损 |")
        A("|---|---|---|---|---|")
        for p in positions:
            A(f"| {p.get('symbol')} | {p.get('side')} | {_f(p.get('entry'))} "
              f"| {p.get('qty')} | {_f(p.get('stop'))} |")
    A("")

    # ---- 3 交易统计
    A("## 3. 交易统计")
    A("")
    if not st:
        A("无交易记录。")
    else:
        A("| 指标 | 值 | 说明 |")
        A("|---|---|---|")
        A(f"| 笔数 | {st['n']} | 跨度约 {st['months']:.1f} 个月 |")
        A(f"| 胜率 | {_pct(st['winrate'])} | 盈利笔数占比 |")
        rr_s = _f(st['rr']) if st['rr'] else "—"
        A(f"| 盈亏比 | {rr_s} | 平均盈利 ÷ 平均亏损 |")
        A(f"| 平均盈利 | {_f(st['avg_win'])} 元 | |")
        A(f"| 平均亏损 | {_f(st['avg_loss'])} 元 | |")
        A(f"| 净盈亏 | {_f(st['total'])} 元 | |")
        A(f"| 剔除最大单笔后 | {_f(st['ex_max'])} 元 | 检验是否靠单笔撑着 |")
        A(f"| 最大单笔 | {_f(st['max_single'])} 元 | |")
        _bd = st.get("fee_bd")
        if _bd:
            A(f"| 累计手续费 | {_f(_bd['total'])} 元 | "
              f"记录 {_bd['n_recorded']} 笔 + 补估 {_bd['n_missing']} 笔 |")
        else:
            A(f"| 累计手续费 | {_f(st['fees'])} 元 | |")
        A(f"| 交易频率 | {st['per_month']:.1f} 笔/月 | |")
        if st['avg_hold']:
            A(f"| 平均持仓 | {st['avg_hold']:.1f} 小时 | |")
        A(f"| 违规笔数 | {st['violations']} | |")
        A("")
        if dd_info:
            mdd, peak_v, last_v = dd_info
            A(f"- 最大回撤：**{_pct(mdd)}**（÷峰值口径，峰值 {_f(peak_v)} 元）")
            A(f"- 曲线末值：{_f(last_v)} 元")
            A("")

        # 风格 / 方向
        if st['by_side']:
            A("**按方向（含盈亏结构）**")
            A("")
            A("| 方向 | 笔数 | 胜/负 | 净盈亏 | 每笔 | 胜率 | 盈亏比 | "
              "盈亏平衡胜率 | 余量 |")
            A("|---|---|---|---|---|---|---|---|---|")
            for k, v in sorted(st['by_side'].items()):
                n, pnl, win, loss, gp, gl = v[0], v[1], v[2], v[3], v[4], v[5]
                avg_w = gp / win if win else 0
                avg_l = abs(gl) / loss if loss else 0
                rr = (avg_w / avg_l) if avg_l else 0
                wr = win / n if n else 0
                # 盈亏平衡胜率 = 1/(1+RR)；实际胜率高出它才真正有安全垫
                be = (1 / (1 + rr)) if rr else 0
                marg = wr - be
                # 三档标尺：薄的余量不能标 ✓。
                # 实测出现过「+0.0pp 却标 ✓」——恰好压在盈亏平衡线上，
                # 看上去像有安全垫，其实一点余量都没有。
                if marg < 0:
                    _mk = "✗"
                elif marg < 0.05:
                    _mk = "⚠"
                else:
                    _mk = "✓"
                A(f"| {k} | {n} | {win}/{loss} | {_f(pnl)} 元 | "
                  f"{_f(pnl/n) if n else 0} 元 | {wr*100:.1f}% | {rr:.2f} | "
                  f"{be*100:.1f}% | {_mk} {marg*100:+.1f}pp |")
            A("")
            A("> 「盈亏平衡胜率」= 1÷(1+盈亏比)，是**不亏所需的最低胜率**。")
            A("> 余量标尺：✓ = 高出 5pp 以上（有安全垫）；"
              "⚠ = 0~5pp（名义为正但极薄，等于没有余量）；"
              "✗ = 为负（当前胜率撑不住这个盈亏比，利润靠个别大单）。")
            A("")
            _sm = [(k, v) for k, v in st['by_side'].items() if v[0] < 10]
            if _sm:
                A("> ⚠ 样本很小（"
                  + "、".join(f"{k}仅{v[0]}笔" for k, v in _sm)
                  + "）：胜率与盈亏比的估计极不稳定，方向结论请勿当定论。")
                A("")
        if st['by_style']:
            A("**按风格**")
            A("")
            A("| 风格 | 笔数 | 净盈亏 |")
            A("|---|---|---|")
            for k, v in sorted(st['by_style'].items()):
                A(f"| {k} | {v[0]} | {_f(v[1])} 元 |")
            A("")

        # 按品种：判断"是不是品种问题"的唯一依据，之前完全没有
        if st['by_symbol']:
            A("**按品种**")
            A("")
            A("| 品种 | 笔数 | 净盈亏 | 手续费 | 占比 |")
            A("|---|---|---|---|---|")
            _tot = st['total']
            for k, v in sorted(st['by_symbol'].items(),
                               key=lambda x: x[1][1]):
                _sh = (f"{v[1] / _tot * 100:.0f}%" if _tot else "—")
                A(f"| {k} | {v[0]} | {_f(v[1])} 元 | {_f(v[2])} 元 | {_sh} |")
            A("")
            if len(st['by_symbol']) == 1:
                A("> ⚠ 全部交易集中在单一品种。"
                  "**无法判断是策略问题还是品种问题**——"
                  "要分离两者，需要在其他品种上有成交记录。")
                A("")

        # 持仓时长分布：均值会被少数长仓拉飞，必须给中位数
        if st.get('hold_by_style'):
            A("**持仓时长（按风格）**")
            A("")
            A("| 风格 | 笔数 | 中位数 | 均值 | 最长 |")
            A("|---|---|---|---|---|")
            _hs_n = sum(v['n'] for v in st['hold_by_style'].values())
            for k, v in sorted(st['hold_by_style'].items()):
                A(f"| {k} | {v['n']} | {_f(v['med'], 1)} h "
                  f"| {_f(v['avg'], 1)} h | {_f(v['max'], 1)} h |")
            if _hs_n < st['n']:
                A(f"| *（{st['n'] - _hs_n} 笔缺 hold_hours，未计入）* | | | | |")
            A("")
            if st.get('avg_hold') and st.get('med_hold') is not None:
                _r = st['avg_hold'] / st['med_hold'] if st['med_hold'] else 0
                if _r >= 3:
                    A(f"> ⚠ 全样本平均持仓 {st['avg_hold']:.1f} h，"
                      f"中位数仅 {st['med_hold']:.1f} h（相差 {_r:.0f} 倍）。"
                      "**均值被少数长仓严重拉高，不能代表典型交易**；"
                      "判断交易风格请一律用中位数。")
                    A("")
            A(f"- 当日开平（会触发平今加收）："
              f"{st.get('same_day', 0)} / {st['n']} 笔")
            if st.get('uncertain'):
                A(f"  - ⚠ 其中 {st['uncertain']} 笔**开仓时间不确定**"
                  f"（导入时缺 opened_at，hold_hours 记为 0）。"
                  "这会让持仓时长被低估、"
                  "**当日开平的判定也不可靠**，进而影响平今测算。")
            A("")
            if st.get('no_fee'):
                A(f"> ⚠ 有 {st['no_fee']} 笔**没有手续费记录**（fee=0），"
                  "已按**理论值补估**（固定制 3.3 元/边），"
                  "上面的累计手续费与平今测算均已含补估。"
                  "建议核对券商账单后补齐。")
                A("")
            _bd = st.get("fee_bd")
            if _bd and _bd.get("ratio") and _bd["ratio"] > 2.0:
                A(f"> ⚠ **手续费口径冲突**：按「名义×费率」重算为 "
                  f"{_f(_bd['full_estimated'])} 元，与记录口径 "
                  f"{_f(_bd['total'])} 元相差 {_bd['ratio']:.1f} 倍。"
                  "说明 trades.json 里的 fee 字段可能只记了单边或单位有误，"
                  "**以券商账单为准核对后再采信任何成本结论**。")
                A("")

    # ---- 3.5 平今敏感度
    try:
        _ct_cfg = cfg.get("close_today_by_sym") or {}
        _ct_cfg = {str(k).upper(): float(v) for k, v in _ct_cfg.items()}
        _sens = _close_today_sens(shown if shown else trades, _ct_cfg)
    except Exception:
        _sens = None
    if _sens:
        A("**平今手续费敏感度（事后测算）**")
        A("")
        A("| 平今倍数 | 重算后净利 | 额外成本 |")
        A("|---|---|---|")
        for lab, net, extra in _sens["rows"]:
            A(f"| {lab} | {_f(net)} 元 | {_f(extra)} 元 |")
        A("")
        _cn, _ce = _sens["current"]
        if _sens["mult"]:
            _ms = "；".join(f"{k}=×{v:g}" for k, v in _sens["mult"].items())
            A(f"- 你已校准的平今倍数：{_ms} → 重算净利 "
              f"{_f(_cn)} 元（额外成本 {_f(_ce)} 元）")
        else:
            _imp_all = []
            try:
                for _s in sorted({(t.get("symbol") or "").upper()
                                  for t in (shown if shown else trades)}):
                    _v = E.implied_close_today_mult(_s)
                    if _v is not None:
                        _imp_all.append(f"{_s}=×{_v:.0f}")
            except Exception:
                _imp_all = []
            if _imp_all:
                A(f"- 未校准平今倍数（默认 ×1）。结算单实证："
                  f"{'、'.join(_imp_all)} → 与默认值一致，无需改动。")
            else:
                A("- 你**尚未校准平今倍数**（默认按 ×1 计）。"
                  "沪镍平今各公司差异极大（免平今 ~ ×20），"
                  "**未确认前任何日内策略的净 EV 都不可信**。")
        A("- ⚠ 测算假设每笔费用由开仓段与平仓段等额构成，"
          "仅对**当日开平**的笔加收。实际金额以券商账单为准。")
        A("")

    # ---- 4 纪律层
    A("## 4. 纪律层状态")
    A("")
    try:
        # ⚠ trend_gate 返回 dict，不是 (bool, str)。曾按元组解包，
        #   抛 too many values to unpack，导致这一层门禁恒显示"读取失败"。
        g = D.trend_gate(cfg, trades)
        if not isinstance(g, dict):
            A(f"- 趋势门禁：返回类型异常（{type(g).__name__}）")
        elif not g.get("has"):
            A("- 趋势门禁：无 trend 交易记录，不适用")
        else:
            _st = g.get("enabled")
            _tag = ("开放" if _st is True
                    else ("禁用" if _st is False else "限额"))
            A(f"- 趋势门禁：**{_tag}**　{g.get('reason') or '—'}")
            A(f"  - trend {g.get('n')} 笔　合计 {_f(g.get('pnl'))} 元"
              f"　胜率 {_pct(g.get('win_rate'))}")
            if g.get("ex_without") is not None:
                A(f"  - 剔除 trend 后的净利：{_f(g['ex_without'])} 元")
            if g.get("override"):
                A(f"  - 人工覆盖：{g['override']}")
    except Exception as e:
        A(f"- 趋势门禁：读取失败（{e}）")
    try:
        fb = D.freq_budget(trades, cfg, equity)
        if isinstance(fb, dict):
            # ⚠ 键名是 cur_n 不是 used。曾按 used 取，这一行长期空着。
            _used = fb.get("cur_n")
            A(f"- 频率预算：本月已用 {_used if _used is not None else '—'}"
              f" / 上限 {fb.get('cap')}　剩 {fb.get('left')}"
              + ("　⚠ **已超上限**" if fb.get("over") else ""))
            if fb.get("suggest_cap"):
                A(f"  - 按成本反推的建议上限：{fb['suggest_cap']} 笔/月")
        else:
            A(f"- 频率预算：{fb}")
    except Exception as e:
        A(f"- 频率预算：读取失败（{e}）")
    A(f"- 开盘一小时规则：{cfg.get('open_hour_rule') or '—'}"
      f"（夜盘：{cfg.get('open_hour_night') or '—'}）")
    A("")

    # ---- 5 数据新鲜度
    A("## 5. 数据新鲜度（重要）")
    A("")
    A("> 结论的可信度上限由数据新鲜度决定。陈旧数据得出的结论请打折看待。")
    A("")
    A("| 缓存 | 距今天数 | 状态 |")
    A("|---|---|---|")
    _ages = _cache_age()
    for name, d, tag in _ages:
        A(f"| {name} | {'—' if d is None else str(d) + ' 天'} | {tag} |")
    A("")
    _stale = [n for n, d, t in _ages
              if d is not None and d > 7]
    if _stale:
        A(f"> ⚠ 陈旧缓存：{'、'.join(_stale)}。"
          "**止损宽度、相关性、滑点一类结论请打折看待。**")
        A(">")
        A("> 一键重建（本地，不联网）：`python ni.py cache --do refresh`")
        A(">")
        A("> 若 `auto_cache` 已开启，`corr` 会自动保鲜；"
          "ATR / 滑点 / 日历需手动刷新。")
        A("")

    # ---- 6 已知口径提示
    A("## 6. 风险与口径提示（系统自曝，请一并转告 AI）")
    A("")
    A("以下是本系统内部**已知**的多口径/陈旧问题，分析时请留意：")
    A("")
    A("1. **回测收益曾被系统性高估**：旧版 `fee_rate` / `close_today` 未生效，"
      "修正后需重新校准平今倍数才有意义。")
    _ev_syms = []
    try:
        for _s in sorted({(t.get("symbol") or "").upper() for t in trades}):
            if E.implied_close_today_mult(_s) is not None:
                _ev_syms.append(_s)
    except Exception:
        _ev_syms = []
    if _ev_syms:
        A("2. **平今倍数已有结算单实证**："
          + "、".join(_ev_syms) + " = ×1（平今无加收），"
          "见 `aibrief --do audit`。其他品种仍按 ×1 保守计。")
    else:
        A("2. **平今倍数需人工确认**：各期货公司差异极大（免平今 ~ ×20），"
          "未确认前任何日内策略的净 EV 都不可信。")
    A("3. **主连序列含换月跳空**：`NI0` 一类拼接序列用于趋势判断可以，"
      "直接算净利会失真。回测请用具体月份合约。")
    A("4. **时段效应样本仍有限**：跨品种一致度只有 2/5 ~ 3/5，"
      "不足以支撑「存在稳定日内时段效应」的结论。")
    A("5. **相关性库有两个口径**：全样本值与动荡期/p90 值不同，"
      "引用时须说明是哪个。")
    A("6. **参考价可能落后**：若缓存陈旧，compare / option / contract 等"
      "命令使用的静态价与实时价会有偏差。")
    if st and st.get('no_fee'):
        A(f"7. **{st['no_fee']} 笔交易缺手续费记录**（fee=0）："
          "已按理论值（固定制 3.3 元/边）补估，成本类测算不再系统性偏低，"
          "但仍建议核对账单补齐。")
    if st and st.get('uncertain'):
        A(f"8. **{st['uncertain']} 笔开仓时间不确定**：hold_hours 记为 0，"
          "持仓时长被低估，**当日开平的判定也不可靠**。")
    A("")

    # ---- 7 全量模块
    if full:
        A("## 7. 品种适配（--full）")
        A("")
        try:
            rows = D.fit_scan(equity, cfg)
            if rows:
                A("| 品种 | 现价 | 1手保证金 | 占比 | 1手止损 | 可开 | 限制 |")
                A("|---|---|---|---|---|---|---|")
                for r in rows[:15]:
                    if isinstance(r, dict):
                        A("| " + " | ".join(
                            str(r.get(k, "—")) for k in
                            ("sym", "px", "margin", "mpct", "stop", "qty", "limit")
                        ) + " |")
        except Exception as e:
            A(f"读取失败：{e}")
        A("")

    # ---- 提问模板
    A("## 附：提问模板（复制后可直接用）")
    A("")
    A("```")
    A("以下是我的期货交易系统导出的只读数据，请基于它分析。")
    A("注意：不要假设数据之外的信息；涉及概率的结论请给出样本量和不确定性；")
    A("如果数据不足以支撑某个结论，请直接说'数据不足'，不要猜测。")
    A("")
    A("我最想知道：")
    A("1. 我的盈亏结构有什么系统性问题？（胜率高但盈亏比低意味着什么）")
    A("2. 按当前账户规模，我最该改的是策略、频率还是品种？")
    A("3. 上面第 6 节的口径问题，哪些对我的结论影响最大？")
    A("```")
    A("")
    A("---")
    A("")
    A("*本文件由 `ni.py aibrief` 生成，只读，不含账号密码。*")

    text = "\n".join(L)
    return _mask(text), {"n": len(shown), "equity": equity}


def write_out(text, path=None):
    if path is None:
        path = os.path.join(DATA, "ai_context_%s.md" % datetime.now().strftime("%Y%m%d"))
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with io.open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def fee_audit_report(top=15):
    """
    逐笔手续费核对清单 —— 拿去跟券商结算单逐条对账。

    核心用途：判断 trades.json 里的 fee 字段是否可信。
    理论值优先用固定制（元/手），因为沪镍是固定制品种；
    若记录值与理论值吻合，说明账本可信，此前「成本被低估」的怀疑不成立。
    """
    print("  手续费逐笔核对（对账用）")
    print("-" * 72)
    tr = E.load_trades() or []
    if not tr:
        print("  无交易记录")
        return
    try:
        import discipline as _D
        rows, sm = _D.fee_audit(tr)
    except Exception as e:
        print(f"  ✕ 计算失败：{type(e).__name__} {e}")
        return

    modes = sm.get("modes") or []
    _mode_txt = "、".join(
        ("固定制（元/手）" if m == "lot" else "比例制（成交金额）")
        for m in modes)
    print(f"  笔数 {sm['n']}   收费模式：{_mode_txt}")
    print(f"  当日开平 {sm['n_same_day']} 笔（这部分才可能触发平今加收）")
    print("-" * 72)
    print(f"  {'笔':<4}{'日期':<12}{'手':<3}{'记录':>8}{'理论':>8}{'差额':>8}  当日")
    for r in rows[:top]:
        flag = " ⚠" if (r["no_rec"] or abs(r["diff"]) > 0.5) else ""
        print(f"  #{r['n']:<3}{r['date']:<12}{r['qty']:<3}"
              f"{r['rec']:>8.2f}{r['theo']:>8.2f}{r['diff']:>8.2f}"
              f"  {'是' if r['same_day'] else '否'}{flag}")
    if len(rows) > top:
        print(f"  …另有 {len(rows)-top} 笔未显示（--top N 调整）")
    print("-" * 72)
    print(f"  记录合计 {sm['recorded']:.2f} 元   理论合计 {sm['theoretical']:.2f} 元"
          f"   差 {sm['gap']:+.2f} 元")
    if sm["n_no_rec"]:
        print(f"  ⚠ {sm['n_no_rec']} 笔无手续费记录（理论值已用于补估）")

    # 结论
    _theo = sm["theoretical"]
    _rec = sm["recorded"]
    if _theo > 0 and _rec > 0:
        ratio = _rec / _theo
        if 0.85 <= ratio <= 1.15:
            print("  ✓ 记录值与理论值吻合（±15% 内）→ 账本 fee 字段可信。")
            print("    此前「成本被低估 3~4 倍」的怀疑不成立，"
                  "那是重算口径用了比例制造成的假警报。")
        elif ratio < 0.85:
            print(f"  ⚠ 记录值只有理论值的 {ratio:.0%}"
                  " → 可能只记了单边，或单位有误。以结算单为准。")
        else:
            print(f"  ⚠ 记录值是理论值的 {ratio:.0%}"
                  " → 可能含交易所规费/加收。以结算单为准。")
    print("-" * 72)
    # 平今倍数的现实校验（用结算单证据反推，而不是凭示例值）
    try:
        _cfg = E.load_config()
        _ct = {str(k).upper(): float(v)
               for k, v in (_cfg.get("close_today_by_sym") or {}).items()}
    except Exception:
        _ct = {}
    _syms = sorted({r["sym"] for r in rows})
    _found_ev = False
    for s in _syms:
        _m = _ct.get(s)
        _imp = None
        try:
            _imp = E.implied_close_today_mult(s)
        except Exception:
            _imp = None
        if _imp is None:
            continue
        _ev = E.FEE_LOT_EVIDENCE.get(s, {})
        _found_ev = True
        print(f"  【{s} 平今实证】{_ev.get('src','结算单')}："
              f"{_ev.get('note','')}")
        print(f"     → 反推平今倍数 = {_imp:.0f}（平仓段 {_ev.get('close_fee')}"
              f" ÷ 开仓段 {_ev.get('open_fee')}）")
        if _m and abs(_m - _imp) > 0.01:
            print(f"     ⚠ 你已校准 ×{_m:g}，与结算单证据（×{_imp:.0f}）"
                  f"矛盾 → 成本被夸大约 {_m/_imp:.0f} 倍。")
            print(f"     建议：python ni.py config --close-today {s} {_imp:.0f}")
        elif _m:
            print(f"     ✓ 已校准 ×{_m:g}，与结算单证据一致。")
        else:
            print(f"     未校准（默认 ×1），与证据一致，无需改动。")
    if not _found_ev:
        for s in _syms:
            _m = _ct.get(s)
            if _m and _m > 1.0:
                print(f"  ⚠ {s} 已校准平今 ×{_m:g}。"
                      "若结算单显示当日开平的平仓段与开仓段**金额相同**，"
                      "则实际倍数为 1，此校准值偏高，会夸大成本。")
    print("  核对方式：结算单上每笔成交都列出手续费，"
          "取最近 3~5 笔与上面表格逐条比。")
    print("  收费模式写死在 engine.FEE_PER_LOT_BY_SYM（有结算单依据），"
          "未实测品种回退比例制。")


def validate_report():
    """
    逐笔数据质量校验：列出需要核对券商账单补齐的记录。
    已知三类问题：fee=0（成本测算偏低）、缺 opened_at（持仓时长/当日开平
    判定不可靠）、缺 pnl（统计分母不一致）。
    """
    print("  逐笔数据质量校验")
    print("-" * 72)
    tr = E.load_trades() or []
    if not tr:
        print("  无交易记录")
        return
    no_fee, no_open, no_pnl, no_side = [], [], [], []
    for i, t in enumerate(tr, 1):
        rid = t.get("id") or f"#{i}"
        sym = t.get("symbol") or "—"
        if not float(t.get("fee") or 0):
            no_fee.append((rid, sym, t.get("pnl")))
        # 「开仓时间不确定」的真实标志是 hold_hours 记为 0 ——
        # 这既让持仓时长被低估，也让「当日开平」判定不可靠
        _hh = t.get("hold_hours")
        if not (t.get("opened_at") or t.get("open_time")) or (
                _hh is not None and float(_hh or 0) == 0):
            no_open.append((rid, sym, t.get("opened_at") or "缺 opened_at"))
        if t.get("pnl") in (None, ""):
            no_pnl.append((rid, sym))
        if not (t.get("side") or t.get("direction")):
            no_side.append((rid, sym))
    n = len(tr)
    print(f"  共 {n} 笔")
    print("-" * 72)
    for title, items, why in (
        ("手续费为 0", no_fee, "成本类测算（含平今敏感度）偏低"),
        ("缺开仓时间", no_open, "hold_hours 记 0，持仓时长被低估、"
                                "当日开平判定不可靠"),
        ("缺盈亏字段", no_pnl, "统计分母不一致"),
        ("缺方向字段", no_side, "无法归入 long/short 分组"),
    ):
        if items:
            print(f"  ⚠ {title}  {len(items)} 笔 —— {why}")
            for rid, sym, extra in items[:10]:
                _x = f"  {extra}" if extra is not None else ""
                print(f"     {rid}  {sym}{_x}")
            if len(items) > 10:
                print(f"     …另有 {len(items)-10} 笔")
        else:
            print(f"  ✓ {title}  0 笔")
    print("-" * 72)
    bad = len(no_fee) + len(no_open) + len(no_pnl) + len(no_side)
    if bad:
        print(f"  合计 {bad} 处待核对。建议导出券商账单比对后补齐。")
        print("  不补齐的影响：平今成本永远测不准，持仓时长结论不可信。")
    else:
        print("  ✓ 未发现数据质量问题")
