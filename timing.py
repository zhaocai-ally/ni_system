# -*- coding: utf-8 -*-
"""
timing.py —— 开仓/平仓时段分析

用本地日线 + 小时（60分钟）数据，回答两个问题：
    1. 一天里哪个时段开仓最合理？
    2. 开了仓之后，哪个时段平仓最合理？

设计要点
------------------------------------------------------------------
⚠ bar 时间戳是「结束时刻」：天勤/新浪的 60 分钟 K 线用区间右端点标记。
  实测沪镍一天 8 根，标记小时为 22,23,00,01,10,11:15,14:15,15，
  分别对应 21:00-22:00、22:00-23:00、23:00-00:00、00:00-01:00、
  09:00-10:15、10:30-11:30、13:30-14:30、14:30-15:00。

⚠ 夜盘归属：标记 22:00 / 23:00 的 bar 属于「前一日 21:00 开盘」的夜盘，
  必须归到下一自然日作交易日；00:00 / 01:00 归当日。
  不这样处理，夜盘会被劈成两天，时段顺序与收益全错。

⚠ 主连换月跳空只发生在日间，日内（同一交易日内开平）不受影响，
  所以小时线分析可以直接用主连；但「持仓 N 天」跨日，
  优先用具体合约日线（data/contracts/），回退主连时明确标注。

⚠ 不偷看未来：开仓用时段 i 的 open，平仓用时段 j 的 close（j>i），
  两者都是当时可成交价；指标不引用 j 之后的数据。
"""

import os
import csv
import json
import math
from collections import defaultdict
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
HIST_DIR = os.path.join(DATA_DIR, "history")
CONTRACT_DIR = os.path.join(DATA_DIR, "contracts")

# ---------------------------------------------------------------- 时段定义
# ⚠ 不能硬编码时段：各品种夜盘长度不同，实测
#   NI/SS：夜盘到 01:00，一天 8 段
#   RB/C ：夜盘到 23:00，一天 6 段
#   AG   ：夜盘到 02:30，一天 10 段
#   用沪镍的 8 段去套 RB/AG 会整体错位，所以改为从数据里动态提取。
#
# SESSION_DEFS 只作为「无数据时的默认」与文档说明，实际运行以
# set_sessions() 的检测结果为准（SESSION_NAMES 会被原地更新）。
SESSION_DEFS = [
    ((22, 0),  "夜盘① 21:00-22:00"),
    ((23, 0),  "夜盘② 22:00-23:00"),
    ((0, 0),   "夜盘③ 23:00-00:00"),
    ((1, 0),   "夜盘④ 00:00-01:00"),
    ((10, 0),  "日盘① 09:00-10:15"),
    ((11, 15), "日盘② 10:30-11:30"),
    ((14, 15), "日盘③ 13:30-14:30"),
    ((15, 0),  "日盘④ 14:30-15:00"),
]
# 当前激活时段：SESSION_NAMES 会被 set_sessions() 原地更新，
# 这样所有 SESSION_NAMES[i] 的引用点自动跟随，无需改动。
SESSION_NAMES = [n for _, n in SESSION_DEFS]
SESSION_INDEX = {k: i for i, (k, _) in enumerate(SESSION_DEFS)}


def _is_night(h):
    """夜盘判定：20:00 之后开盘的夜盘，其 bar 结束标记跨到 20~次日 03"""
    return h >= 20 or h <= 3


def _session_sort_key(km):
    """交易日内排序键：夜盘(前一日晚)→凌晨→日盘。

    bar 用结束时刻标记，所以夜盘 22:00/23:00 属于「前一日」，
    减去 24h 让它们排到当日 00:00 之前，得到正确的日内先后。
    """
    h, m = km
    mins = h * 60 + m
    if h >= 20:
        return mins - 24 * 60
    return mins


def _fmt_session(km, seq_night, seq_day):
    """时段名称：只标该 bar 的结束时刻。

    ⚠ 不写「21:00-22:00」这类区间——60 分钟 bar 的区间并不规整
      （如 11:15 这段实际是 10:30-11:30），推算出的区间会误导。
    """
    h, m = km
    if _is_night(h):
        seq_night[0] += 1
        return f"夜盘{_cn(seq_night[0])} {h:02d}:{m:02d}"
    seq_day[0] += 1
    return f"日盘{_cn(seq_day[0])} {h:02d}:{m:02d}"


def _cn(i):
    return "①②③④⑤⑥⑦⑧⑨⑩"[i - 1] if 1 <= i <= 10 else str(i)


def detect_sessions(bars, min_share=0.02):
    """从真实数据中提取该品种的交易时段，按交易日内先后排序。

    只保留出现频次不低于 2% 的时刻，自动过滤掉偶发的异常时间戳。
    """
    from collections import Counter
    if not bars:
        return []
    cnt = Counter((b["dt"].hour, b["dt"].minute) for b in bars)
    total = len(bars)
    keys = [k for k, v in cnt.items() if v >= total * min_share]
    keys.sort(key=_session_sort_key)
    return keys


def set_sessions(bars):
    """按品种数据更新时段表（原地改 SESSION_NAMES / SESSION_INDEX），
    并给每根 bar 赋 sess。未归入任何时段的 bar 保持 sess=None，后续被跳过。"""
    global SESSION_INDEX
    keys = detect_sessions(bars)
    if not keys:
        keys = [k for k, _ in SESSION_DEFS]
    SESSION_NAMES[:] = []
    idx = {}
    sn, sd = [0], [0]
    for i, k in enumerate(keys):
        SESSION_NAMES.append(_fmt_session(k, sn, sd))
        idx[k] = i
    SESSION_INDEX = idx
    for b in bars:
        b["sess"] = idx.get(b.get("hm"))
    return keys


def n_sess():
    """当前时段数（动态）"""
    return len(SESSION_NAMES)


# 参与分析的最少 bar 数：不足 8 根的交易日（数据边界/停牌）丢弃
MIN_BARS_PER_DAY = 6
# 样本量门槛：低于此值只显示不算结论
MIN_SAMPLE_WARN = 30


# ---------------------------------------------------------------- 数据加载
def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def min_path(symbol, period=60):
    return os.path.join(HIST_DIR, f"{symbol}_m{period}.csv")


def _resolve_min_path(symbol, period=60):
    """小时线文件定位：NI / NI0 / NI2612 都指向 NI0_m{period}.csv

    ⚠ 项目里小时线只有连续合约（如 NI0_m60.csv），没有具体合约的小时线。
      传 NI2612 时不能静默返回空 —— 那样用户会以为"该合约没有数据"，
      实际是有数据只是落在主连文件里。
    """
    s = str(symbol or "").upper()
    for cand in (s, f"{_contract_base(s)}0"):
        p = os.path.join(HIST_DIR, f"{cand}_m{period}.csv")
        if os.path.exists(p):
            return p
    return None


def load_hourly(symbol, period=60):
    """小时线 -> [{dt, day, sess, open, high, low, close, volume}]，按时间排序"""
    p = _resolve_min_path(symbol, period)
    if not p:
        return []
    out = []
    with open(p, "r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            ts = (r.get("datetime") or "").strip()
            if not ts:
                continue
            try:
                dt = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                try:
                    dt = datetime.strptime(ts, "%Y-%m-%d %H:%M")
                except ValueError:
                    continue
            o, h, l, c = _f(r.get("open")), _f(r.get("high")), _f(r.get("low")), _f(r.get("close"))
            if None in (o, h, l, c):
                continue
            # ⚠ 此处不做时段归类：时段表要按品种动态确定（NI 8 段 / RB 6 段 / AG 9 段），
            #   加载阶段用固定表归类会把不属于该表的时间戳直接丢掉
            #   （实测 AG 的 02:00 段 100 根就是这样被静默丢弃的）。
            out.append(dict(dt=dt, ts=ts, day=trade_day(dt), hm=(dt.hour, dt.minute),
                            sess=None, open=o, high=h, low=l, close=c,
                            volume=_f(r.get("volume")) or 0.0))
    out.sort(key=lambda x: x["dt"])
    # ⚠ 必须在这里就定好时段并赋 sess：否则调用方忘记 set_sessions 时
    #   所有 bar 的 sess 都是 None，group_by_day 会静默返回空，
    #   后续统计全部为 0 且无任何报错（实测踩过）。
    set_sessions(out)
    return out


def trade_day(dt):
    """交易日归属：夜盘 21:00 起归下一自然日。

    ⚠ bar 用结束时刻标记，所以 22:00/23:00（前一日 21:00 开盘的夜盘）
      必须 +1 天；00:00/01:00 已是当日凌晨，不加。
    """
    if dt.hour >= 20:
        return (dt + timedelta(days=1)).date()
    return dt.date()


def load_daily(symbol, min_vol_ratio=0.10):
    """日线加载。返回 (rows, src_tag, src_name, dropped)

    ⚠ 两个必须处理的坑：

    1) 僵尸行情：具体合约刚上市时长期无人交易，成交量只有 1~35 手、持仓量为 0，
       那些"价格"只是挂单或结算参考价，不是真实成交。混进统计会彻底扭曲结果
       —— 实测 NI2610 未过滤时「做空持 10 日中位数 +1103 而均值 -10」，
       就是这批僵尸数据造成的。故默认剔除成交量低于中位数 10% 的交易日。

    2) 合约选择 = 区间选择：NI2610 覆盖 2025-10~2026-09，NI0 主连覆盖 2015~2026，
       两者算出的持仓期望方向相反。所以默认用主连（样本覆盖多个周期更稳健），
       只有用户明确给出具体合约（如 NI2612）时才用该合约。
    """
    import re
    s = str(symbol or "").upper()
    m = re.match(r"^([A-Z]+)(\d+)$", s)
    is_contract = bool(m) and m.group(2) != "0"

    src, srcname = "main", ""
    cp = None
    if is_contract:
        cand = os.path.join(CONTRACT_DIR, f"{s}_daily.csv")
        if os.path.exists(cand):
            cp, src, srcname = cand, "contract", f"{s}_daily.csv"
    if cp is None:
        base = _contract_base(s)
        cand = os.path.join(HIST_DIR, f"{base}0.csv")
        if os.path.exists(cand):
            cp, src, srcname = cand, "main", f"{base}0.csv"
        else:
            cand2 = os.path.join(HIST_DIR, f"{s}.csv")
            if not os.path.exists(cand2):
                return [], "none", "", 0
            cp, src, srcname = cand2, "main", f"{s}.csv"

    rows = []
    with open(cp, "r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            d = (r.get("date") or "").strip()
            o, h, l, c = _f(r.get("open")), _f(r.get("high")), _f(r.get("low")), _f(r.get("close"))
            if not d or None in (o, h, l, c):
                continue
            rows.append(dict(date=d, open=o, high=h, low=l, close=c,
                             volume=_f(r.get("volume")) or 0.0,
                             oi=_f(r.get("oi")) or 0.0))
    rows.sort(key=lambda x: x["date"])

    # 流动性过滤
    n0 = len(rows)
    vols = sorted(r["volume"] for r in rows if r["volume"] > 0)
    dropped = 0
    if vols:
        med = vols[len(vols) // 2]
        thr = max(med * min_vol_ratio, 1.0)
        rows = [r for r in rows if r["volume"] >= thr]
        dropped = n0 - len(rows)
    return rows, src, srcname, dropped


def _count_lines(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return max(sum(1 for _ in f) - 1, 0)
    except OSError:
        return 0


def _contract_base(sym):
    s = str(sym or "").upper()
    out = ""
    for ch in s:
        if ch.isalpha():
            out += ch
        else:
            break
    return out


def mult_for(symbol):
    """合约乘数（元/价格单位/手）。失败返回 1。"""
    try:
        import engine as E
        sp = E.spec(str(symbol).upper())
        return float(sp.get("mult", 1) or 1)
    except Exception:
        return 1.0


def fee_round_trip(symbol, px=None):
    """一次往返（开+平）手续费，元/手

    ⚠ fee_per_side 需要 spec 字典（内部要取 sp["mult"]），直接传字符串会
      抛 TypeError 被 except 吞掉，导致非 NI 品种成本静默显示 0。
    """
    try:
        import engine as E
        sp = E.spec(str(symbol).upper())      # 必须构造 spec，不能传字符串
        per = E.fee_per_side(sp, px or 0, 1)
        ct = 1.0
        try:
            ct = float(E.CLOSE_TODAY.get(_contract_base(sp), 1.0) or 1.0)
        except Exception:
            ct = 1.0
        return per * (1.0 + ct)
    except Exception:
        return 0.0


# ---------------------------------------------------------------- 统计工具
def _stats(vals):
    """返回 (n, 均值, 标准差, 胜率, 中位数, 最大, 最小)"""
    n = len(vals)
    if n == 0:
        return dict(n=0, mean=0.0, sd=0.0, win=0.0, med=0.0, mx=0.0, mn=0.0)
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / max(n - 1, 1)
    sd = math.sqrt(var)
    sv = sorted(vals)
    med = sv[n // 2] if n % 2 else (sv[n // 2 - 1] + sv[n // 2]) / 2
    win = sum(1 for v in vals if v > 0) / n
    return dict(n=n, mean=mean, sd=sd, win=win, med=med, mx=sv[-1], mn=sv[0])


def _tstat(vals):
    """单样本 t 值（均值是否显著≠0），样本<3 返回 None"""
    n = len(vals)
    if n < 3:
        return None
    s = _stats(vals)
    if s["sd"] <= 0:
        return None
    return s["mean"] / (s["sd"] / math.sqrt(n))


# ---------------------------------------------------------------- 分组
def group_by_day(bars):
    """按交易日分组 -> {day: [bar,...]}，只保留 bar 数足够的交易日"""
    g = defaultdict(list)
    for b in bars:
        if b.get("sess") is None:
            continue          # 未归入任何时段（异常时间戳），不参与统计
        g[b["day"]].append(b)
    return {d: sorted(v, key=lambda x: (x["sess"], x["dt"]))
            for d, v in g.items() if len(v) >= MIN_BARS_PER_DAY}


# ---------------------------------------------------------------- 1. 时段画像
def session_profile(bars, mult=1.0):
    """每个时段的独立表现：bar 内涨跌、振幅、量占比"""
    by_sess = defaultdict(list)
    vol_by_sess = defaultdict(float)
    total_vol = 0.0
    for b in bars:
        if b.get("sess") is None:
            continue
        by_sess[b["sess"]].append((b["close"] - b["open"]) * mult)
        vol_by_sess[b["sess"]] += b["volume"]
        total_vol += b["volume"]
    out = []
    for i in range(n_sess()):
        vals = by_sess.get(i, [])
        s = _stats(vals)
        out.append(dict(idx=i, name=SESSION_NAMES[i], n=s["n"],
                        mean=s["mean"], sd=s["sd"], win=s["win"], med=s["med"],
                        vol_share=(vol_by_sess.get(i, 0.0) / total_vol if total_vol else 0.0)))
    return out


def cumulative_path(bars, mult=1.0):
    """日内累积收益路径：从夜盘开盘到收盘，各时段末的平均累积涨跌"""
    days = group_by_day(bars)
    acc = defaultdict(list)
    for d, bs in days.items():
        base = bs[0]["open"]
        seen = []
        for b in bs:
            if b["sess"] in seen:
                continue
            seen.append(b["sess"])
            acc[b["sess"]].append((b["close"] - base) * mult)
    out = []
    for i in range(n_sess()):
        vals = acc.get(i, [])
        s = _stats(vals)
        out.append(dict(idx=i, name=SESSION_NAMES[i], n=s["n"],
                        mean=s["mean"], med=s["med"], win=s["win"]))
    return out


# ---------------------------------------------------------------- 2. 开仓×平仓矩阵
def entry_exit_matrix(bars, mult=1.0, cost=0.0):
    """(开仓时段 i, 平仓时段 j>i) × 方向 的净收益分布。

    成交假设：时段 i 的 open 建仓，时段 j 的 close 平仓（j 严格晚于 i）。
    同一交易日内完成，不受主连换月跳空影响。
    """
    days = group_by_day(bars)
    # (i, j) -> {'long': [...], 'short': [...]}
    m = defaultdict(lambda: {"long": [], "short": []})
    for d, bs in days.items():
        by = {}
        for b in bs:
            by.setdefault(b["sess"], b)
        idxs = sorted(by)
        for pi, i in enumerate(idxs):
            for j in idxs[pi + 1:]:
                eo = by[i]["open"]
                xc = by[j]["close"]
                m[(i, j)]["long"].append((xc - eo) * mult - cost)
                m[(i, j)]["short"].append((eo - xc) * mult - cost)
    out = {}
    for (i, j), d in m.items():
        out[(i, j)] = {
            "long": _stats(d["long"]),
            "short": _stats(d["short"]),
            "tl": _tstat(d["long"]),
            "ts": _tstat(d["short"]),
            "span": j - i,
        }
    return out


def best_entry(matrix, exit_session=None):
    """固定平仓时段（默认尾盘），比较各开仓时段"""
    j = n_sess() - 1 if exit_session is None else exit_session
    rows = []
    for i in range(n_sess()):
        if i >= j:
            continue
        r = matrix.get((i, j))
        if not r:
            continue
        rows.append(dict(entry=i, entry_name=SESSION_NAMES[i],
                         exit=j, exit_name=SESSION_NAMES[j],
                         long=r["long"], short=r["short"],
                         tl=r["tl"], ts=r["ts"]))
    return rows


def best_exit(matrix, entry_session):
    """固定开仓时段，比较各平仓时段"""
    rows = []
    for j in range(entry_session + 1, n_sess()):
        r = matrix.get((entry_session, j))
        if not r:
            continue
        rows.append(dict(entry=entry_session, entry_name=SESSION_NAMES[entry_session],
                         exit=j, exit_name=SESSION_NAMES[j],
                         long=r["long"], short=r["short"],
                         tl=r["tl"], ts=r["ts"]))
    return rows


# ---------------------------------------------------------------- 3. 日线层面
def hold_days(daily, mult=1.0, cost=0.0, max_hold=10):
    """持仓 N 个交易日的期望：以第 t 日开盘建仓，第 t+N-1 日收盘平仓"""
    n = len(daily)
    out = []
    for hold in range(1, max_hold + 1):
        longs, shorts = [], []
        for t in range(0, n - hold):
            eo = daily[t]["open"]
            xc = daily[t + hold - 1]["close"]
            longs.append((xc - eo) * mult - cost)
            shorts.append((eo - xc) * mult - cost)
        out.append(dict(hold=hold,
                        long=_stats(longs), short=_stats(shorts),
                        tl=_tstat(longs), ts=_tstat(shorts)))
    return out


def weekday_effect(daily, mult=1.0, cost=0.0, hold=1):
    """周几开仓、持 hold 日的收益"""
    WD = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    bucket = defaultdict(lambda: {"long": [], "short": []})
    n = len(daily)
    for t in range(0, n - hold):
        try:
            wd = datetime.strptime(daily[t]["date"], "%Y-%m-%d").weekday()
        except ValueError:
            continue
        eo = daily[t]["open"]
        xc = daily[t + hold - 1]["close"]
        bucket[wd]["long"].append((xc - eo) * mult - cost)
        bucket[wd]["short"].append((eo - xc) * mult - cost)
    out = []
    for w in range(5):
        d = bucket.get(w, {"long": [], "short": []})
        out.append(dict(wd=w, name=WD[w],
                        long=_stats(d["long"]), short=_stats(d["short"]),
                        tl=_tstat(d["long"]), ts=_tstat(d["short"])))
    return out


def month_effect(daily, mult=1.0, cost=0.0, hold=1):
    """月内上/中/下旬开仓、持 hold 日的收益"""
    def band(day):
        if day <= 10:
            return "上旬 1-10"
        if day <= 20:
            return "中旬 11-20"
        return "下旬 21-末"
    order = ["上旬 1-10", "中旬 11-20", "下旬 21-末"]
    bucket = defaultdict(lambda: {"long": [], "short": []})
    n = len(daily)
    for t in range(0, n - hold):
        try:
            dt = datetime.strptime(daily[t]["date"], "%Y-%m-%d")
        except ValueError:
            continue
        eo = daily[t]["open"]
        xc = daily[t + hold - 1]["close"]
        b = band(dt.day)
        bucket[b]["long"].append((xc - eo) * mult - cost)
        bucket[b]["short"].append((eo - xc) * mult - cost)
    out = []
    for b in order:
        d = bucket.get(b, {"long": [], "short": []})
        out.append(dict(band=b, long=_stats(d["long"]), short=_stats(d["short"]),
                        tl=_tstat(d["long"]), ts=_tstat(d["short"])))
    return out


# ---------------------------------------------------------------- 2b. 去趋势与固定跨度
def detrended_profile(bars, mult=1.0):
    """去趋势的时段相对强度。

    ⚠ 关键修正：原始时段均值会被「样本区间的方向性」严重污染。
      若样本区间整体下跌（如 NI 2026-03~10 从 13.6 万跌到 11.8 万），
      每个时段的平均涨跌都是负的，看起来"夜盘做空最好"——
      但那只是"早进场 = 持仓久 = 吃到更多趋势"，不是时段的固有属性。

    去趋势：每根 bar 的收益减去「当日平均 bar 收益」，
      正值 = 该时段跑赢当日平均水平，这才反映时段的相对强弱。
    """
    days = group_by_day(bars)
    acc = defaultdict(list)
    for d, bs in days.items():
        first_open = bs[0]["open"]
        last_close = bs[-1]["close"]
        day_ret = (last_close - first_open) * mult
        per = day_ret / max(len(bs), 1)
        for b in bs:
            if b.get("sess") is None:
                continue
            acc[b["sess"]].append((b["close"] - b["open"]) * mult - per)
    out = []
    for i in range(n_sess()):
        s = _stats(acc.get(i, []))
        out.append(dict(idx=i, name=SESSION_NAMES[i], n=s["n"],
                        mean=s["mean"], med=s["med"], win=s["win"], sd=s["sd"]))
    return out


def fixed_span_matrix(bars, mult=1.0, cost=0.0):
    """固定持仓跨度（bar 数）的开仓时段对比。

    这才是公平比较：同样持有 span 根 bar，从不同时段起跳，谁的期望最高？
    隔离掉「持仓越久吃趋势越多」的干扰。
    """
    days = group_by_day(bars)
    bucket = defaultdict(lambda: {"long": [], "short": []})
    for d, bs in days.items():
        by = {}
        for b in bs:
            by.setdefault(b["sess"], b)
        idxs = sorted(by)
        for pi, i in enumerate(idxs):
            for span in range(1, len(idxs) - pi):
                j = idxs[pi + span]
                eo = by[i]["open"]
                xc = by[j]["close"]
                bucket[(span, i)]["long"].append((xc - eo) * mult - cost)
                bucket[(span, i)]["short"].append((eo - xc) * mult - cost)
    out = {}
    for (span, i), d in bucket.items():
        out[(span, i)] = dict(span=span, entry=i, entry_name=SESSION_NAMES[i],
                              long=_stats(d["long"]), short=_stats(d["short"]),
                              tl=_tstat(d["long"]), ts=_tstat(d["short"]))
    return out


def span_rows(fsm, span):
    """某一跨度下，各起跳时段的对比（只保留样本足够且能容纳该跨度的）"""
    rows = [v for (s, i), v in fsm.items() if s == span]
    return sorted(rows, key=lambda r: r["entry"])


# ---------------------------------------------------------------- 3b. 跨品种交叉验证
def cross_validate(symbols, period=60, cost=None):
    """多品种同时做去趋势时段分析，检验时段模式是否跨品种一致。

    ⚠ 单品种的时段排序极易被该品种自身的样本区间方向带偏；
      只有多个品种独立得到同一结论，才说明这个时段效应真实存在。

    ⚠ 各品种的时段结构不同（NI 8 段 / RB 6 段 / AG 10 段，且起止时刻也不同，
      如 AG 日盘① 是 09:30 而 NI 是 10:00），所以**逐段对齐没有意义**：
      早期版本把 AG 的 10 段按 NI 的 8 段标签渲染，数值与时段完全错位。
      这里改为每个品种各自取「最强/最弱时段」再做一致度统计。
    """
    items = []
    for sym in symbols:
        bars = load_hourly(sym, period)      # 内部会 set_sessions 并赋 sess
        if not bars:
            continue
        m = mult_for(sym)
        c = cost if cost is not None else fee_round_trip(sym, bars[-1]["close"])
        d = detrended_profile(bars, m)
        # 快照该品种自己的时段名
        names = list(SESSION_NAMES)
        valid = [(names[i], x) for i, x in enumerate(d) if x["n"]]
        worst = min(valid, key=lambda t: t[1]["mean"]) if valid else None
        best = max(valid, key=lambda t: t[1]["mean"]) if valid else None
        items.append(dict(symbol=str(sym).upper(), days=len(group_by_day(bars)),
                          n=len(bars), nsess=len(names), names=names, profile=d,
                          worst=worst, best=best))
    if not items:
        return dict(items=[], agree=None, summary=[], rows=[])

    from collections import Counter
    wc = Counter(it["worst"][0] for it in items if it["worst"]).most_common()
    bc = Counter(it["best"][0] for it in items if it["best"]).most_common()
    n = len(items)

    rows = []
    for it in items:
        rows.append(dict(symbol=it["symbol"], days=it["days"], nsess=it["nsess"],
                         worst=it["worst"][0] if it["worst"] else "—",
                         worst_v=it["worst"][1]["mean"] if it["worst"] else 0.0,
                         best=it["best"][0] if it["best"] else "—",
                         best_v=it["best"][1]["mean"] if it["best"] else 0.0))

    summary = []
    summary.append(f"参与品种 {n} 个：{', '.join(it['symbol'] for it in items)}")
    summary.append(f"时段结构："
                   + "，".join(f"{it['symbol']} {it['nsess']}段" for it in items)
                   + "（结构不同，不做逐段对齐）")
    if n >= 2:
        w0 = wc[0] if wc else ("—", 0)
        b0 = bc[0] if bc else ("—", 0)
        # ⚠ 原判据 `cnt >= max(2, n-1)` 在 n=3 时退化为「2/3 就判可信度高」——
        #   67% 的一致度在 3 个品种上出现并不难，却被包装成「可信度高、可落地」。
        #   改为同时要求【绝对数 ≥3】与【比例 ≥75%】，并对小样本显式打折。
        def _solid(cnt):
            return cnt >= 3 and cnt / max(1, n) >= 0.75
        summary.append(f"最弱时段一致度：{w0[1]}/{n} 个品种指向 {w0[0]}"
                       + ("  ✓ 跨品种一致（≥3 个且 ≥75%）" if _solid(w0[1])
                          else "  ⚠ 不足以支撑跨品种结论，可能只是单品种区间的噪音"))
        summary.append(f"最强时段一致度：{b0[1]}/{n} 个品种指向 {b0[0]}"
                       + ("  ✓ 跨品种一致（≥3 个且 ≥75%）" if _solid(b0[1])
                          else "  ⚠ 不足以支撑跨品种结论"))
        if n < 5:
            summary.append(f"⚠ 参与品种仅 {n} 个（<5）：即使一致度达标，"
                           f"也只当作弱证据，不足以据此调整开盘纪律")
        if _solid(w0[1]):
            summary.append(f"[落地] 做多避开 {w0[0]}；做空可把它作为优先窗口")
        if _solid(b0[1]):
            summary.append(f"[落地] 做多优先考虑 {b0[0]} 前后入场")
        if not _solid(w0[1]) and not _solid(b0[1]):
            summary.append("⚠ 两品种以上不一致时，说明不存在稳定的日内时段效应，"
                           "不要把单品种结果当规律用")
    return dict(items=items, agree=dict(worst=wc, best=bc), summary=summary, rows=rows)


def render_cross(cr):
    L = []
    A = L.append
    A("")
    if not cr["items"]:
        A("  没有可用于交叉验证的小时数据")
        A("")
        return "\n".join(L)
    A("  【跨品种交叉验证】各品种各自的最弱 / 最强时段（去趋势，元/手）")
    A(f"      {'品种':<8}{'天数':>6}{'段数':>6}  {'最弱时段':<16}{'值':>9}  {'最强时段':<16}{'值':>9}")
    for r in cr["rows"]:
        A(f"      {r['symbol']:<8}{r['days']:>6}{r['nsess']:>6}  {r['worst']:<16}"
          f"{r['worst_v']:>+9.0f}  {r['best']:<16}{r['best_v']:>+9.0f}")
    A("")
    for x in cr["summary"]:
        A(f"    · {x}" if str(x).strip() else "")
    A("")
    A("      说明：各品种时段结构不同（如 AG 夜盘到 02:00 共 10 段，"
      "RB 夜盘到 23:00 共 6 段），")
    A("            逐段对齐会把不同时刻的数据放在同一行，故只比较各自的最弱/最强时段。")
    A("")
    return "\n".join(L)


def cross_table(cr):
    if not cr["rows"]:
        return []
    return [dict(title="跨品种时段交叉验证（去趋势，元/手）",
                 columns=["品种", "样本天数", "时段数", "最弱时段", "最弱值",
                          "最强时段", "最强值"],
                 rows=[[r["symbol"], str(r["days"]), str(r["nsess"]),
                        r["worst"], f"{r['worst_v']:+.0f}",
                        r["best"], f"{r['best_v']:+.0f}"]
                       for r in cr["rows"]])]


# ---------------------------------------------------------------- 4. 汇总建议
def analyze(symbol="NI", period=60, cost=None, max_hold=10):
    bars = load_hourly(symbol, period)
    set_sessions(bars)          # 时段表随品种动态确定（NI 8 段 / RB 6 段 / AG 10 段）
    mult = mult_for(symbol)
    if cost is None:
        px = bars[-1]["close"] if bars else 0.0
        cost = fee_round_trip(symbol, px)
    daily, dsrc, dname, ddrop = load_daily(symbol)

    # ⚠ 时段名必须快照：SESSION_NAMES 是全局的，跨品种调用会把它改成别的品种的
    #   （NI 8 段 / AG 10 段 / RB 6 段）。不快照的话，渲染时标签与数值会错位。
    res = dict(symbol=str(symbol).upper(), period=period, mult=mult, cost=cost,
               bars=len(bars), daily_src=dsrc, daily_n=len(daily), daily_name=dname,
               daily_dropped=ddrop, sessions=list(SESSION_NAMES))

    if bars:
        days = group_by_day(bars)
        res["days"] = len(days)
        res["span"] = (bars[0]["ts"], bars[-1]["ts"])
        res["profile"] = session_profile(bars, mult)
        res["path"] = cumulative_path(bars, mult)
        res["detrend"] = detrended_profile(bars, mult)
        fsm = fixed_span_matrix(bars, mult, cost)
        res["_fsm"] = fsm
        res["spans"] = {sp: span_rows(fsm, sp) for sp in (1, 2, 3, 4)}
        mx = entry_exit_matrix(bars, mult, cost)
        res["matrix"] = mx
        res["best_entry"] = best_entry(mx)
        res["best_exit_night"] = best_exit(mx, 0)      # 夜盘开盘建仓
        res["best_exit_day"] = best_exit(mx, 4)        # 日盘开盘建仓
        res["_matrix_raw"] = mx
    else:
        res["days"] = 0
        res["span"] = ("—", "—")
        res["profile"] = []
        res["path"] = []
        res["detrend"] = []
        res["_fsm"] = {}
        res["spans"] = {}
        res["matrix"] = {}
        res["best_entry"] = []
        res["best_exit_night"] = []
        res["best_exit_day"] = []
        res["_matrix_raw"] = {}

    if daily:
        res["hold"] = hold_days(daily, mult, cost, max_hold)
        res["weekday"] = weekday_effect(daily, mult, cost, 1)
        res["month"] = month_effect(daily, mult, cost, 1)
    else:
        res["hold"] = []
        res["weekday"] = []
        res["month"] = []

    res["advice"] = build_advice(res)
    return res


def _pick(rows, key, top=1):
    """按某方向的均值选最优几行"""
    if not rows:
        return []
    return sorted(rows, key=lambda r: r[key]["mean"], reverse=True)[:top]


def build_advice(res):
    """综合结论：最佳开仓/平仓时段、持仓时长、需避开时段"""
    out = []
    mx = res.get("_matrix_raw", {})
    if not mx:
        out.append("小时数据不足，无法做时段分析；先跑 python ni.py history --update 累积数据")
        return out

    ndays = res.get("days", 0)
    if ndays < MIN_SAMPLE_WARN:
        out.append(f"⚠ 样本仅 {ndays} 个交易日（<{MIN_SAMPLE_WARN}），以下排序只作参考，"
                   f"不足以支撑实盘决策")

    # ① 趋势污染警告（放在最前，因为它决定后面所有数字怎么读）
    if res.get("path"):
        last = res["path"][-1]["mean"]
        if abs(last) > 0:
            direction = "下跌" if last < 0 else "上涨"
            out.append(
                f"⚠ 样本区间整体{direction}（开盘到收盘平均累积 {last:+.0f} 元/手）。"
                f"原始时段均值会被这个方向性带偏，请优先看下面的「去趋势」结果")

    # ② 去趋势后的时段强弱（主结论）
    dt = res.get("detrend", [])
    if dt:
        valid = [d for d in dt if d["n"]]
        if valid:
            best = max(valid, key=lambda d: d["mean"])
            worst = min(valid, key=lambda d: d["mean"])
            out.append(
                f"去趋势后最强时段：{best['name']}（跑赢当日平均 {best['mean']:+.0f} 元/手，"
                f"为正比例 {best['win']*100:.0f}%）—— 做多优先考虑")
            out.append(
                f"去趋势后最弱时段：{worst['name']}（跑输当日平均 {worst['mean']:+.0f} 元/手，"
                f"为正比例 {worst['win']*100:.0f}%）—— 做空优先考虑，或干脆避开")

    # ③ 固定跨度对比（隔离持仓时长干扰）
    spans = res.get("spans", {})
    for sp in (1, 2, 3):
        rows = spans.get(sp) or []
        rows = [r for r in rows if r["long"]["n"] >= 20]
        if not rows:
            continue
        bl = max(rows, key=lambda r: r["long"]["mean"])
        bs = max(rows, key=lambda r: r["short"]["mean"])
        for side, lbl, r0, v0 in (("多", "做多", bl["entry_name"], bl["long"]["mean"]),
                                  ("空", "做空", bs["entry_name"], bs["short"]["mean"])):
            if v0 > 0:
                out.append(f"同样持 {sp} 个时段：{lbl}从 {r0} 起跳最优（{v0:+.0f} 元/手）")
            else:
                out.append(f"同样持 {sp} 个时段：{lbl}无正期望起跳点（最不差是 {r0}，"
                           f"{v0:+.0f}）—— 该跨度下{side}头不值得做")

    # ④ 原始开仓时段（固定尾盘平仓）—— 标注受趋势影响
    be = res.get("best_entry", [])
    if be:
        bl = _pick(be, "long")[0]
        bs = _pick(be, "short")[0]
        out.append(
            f"[含趋势] 建仓持有至收盘：做多最优 {bl['entry_name']}"
            f"（{bl['long']['mean']:+.0f}），做空最优 {bs['entry_name']}"
            f"（{bs['short']['mean']:+.0f}）—— 该排序混合了「时段质量」与"
            f"「持仓时长」，仅供参考")

    # ⑤ 日线：持仓时长
    hd = res.get("hold", [])
    if hd:
        bl = max(hd, key=lambda r: r["long"]["mean"])
        bs = max(hd, key=lambda r: r["short"]["mean"])
        for lbl, r0, st in (("做多", bl, bl["long"]), ("做空", bs, bs["short"])):
            if st["mean"] > 0:
                out.append(f"日线{lbl}：持 {r0['hold']} 日期望最高（{st['mean']:+.0f} 元/手，"
                           f"中位 {st['med']:+.0f}，n={st['n']}）")
            else:
                out.append(f"日线{lbl}：所有持仓时长期望均为负（最不差 {r0['hold']} 日 "
                           f"{st['mean']:+.0f}）—— 该区间上{lbl}没有统计优势")
        # 均值与中位数背离 = 靠极端值撑住
        for r in hd[:5]:
            if r["long"]["mean"] > 0 and r["long"]["med"] < 0:
                out.append(f"⚠ 持 {r['hold']} 日的做多：均值 {r['long']['mean']:+.0f} 但中位数 "
                           f"{r['long']['med']:+.0f} —— 正期望靠少数极端盈利撑住，多数笔是亏的")
                break
        neg = [r["hold"] for r in hd if r["long"]["mean"] < 0 and r["short"]["mean"] < 0]
        if neg:
            out.append(f"多空双负的持仓时长：{neg} 天 —— 该周期上没有任何方向占优，避开")

    # ⑥ 星期
    wd = res.get("weekday", [])
    if wd:
        bl = max(wd, key=lambda r: r["long"]["mean"])
        wl = min(wd, key=lambda r: r["long"]["mean"])
        out.append(f"周内做多最强：{bl['name']}（{bl['long']['mean']:+.0f}）；"
                   f"最弱：{wl['name']}（{wl['long']['mean']:+.0f}）")

    # ⑦ 操作建议（把统计翻译成动作）
    dt = res.get("detrend", [])
    if dt:
        valid = [d for d in dt if d["n"]]
        if valid:
            best = max(valid, key=lambda d: d["mean"])
            worst = min(valid, key=lambda d: d["mean"])
            out.append("")
            out.append(f"[落地] 做多：避开 {worst['name']}，"
                       f"优先考虑 {best['name']} 前后入场")
            out.append(f"[落地] 做空：{worst['name']} 是相对较好的做空窗口"
                       f"（该时段跑输当日平均最多）")
            # 与系统既有经验规则交叉验证
            if "日盘①" in worst["name"]:
                out.append("[校验] 与系统既有经验一致：09:00–09:30 假突破最多，"
                           "原规则建议「只看不动」，本次统计独立得到同一结论")

    # ⑧ 数据口径
    if res.get("daily_src") == "main":
        out.append("⚠ 日线用的是连续主连（含换月跳空），跨日持仓结论会失真，"
                   "如需精确请用具体合约（如 NI2612）")
    return out


# ---------------------------------------------------------------- 输出：表格/图表
def table_payload(res):
    NAMES = res.get("sessions") or SESSION_NAMES

    """供界面渲染成真表格的结构化数据"""
    tables = []

    # 0. 去趋势时段强弱（主表，放最前）
    if res.get("detrend"):
        tables.append(dict(
            title="时段相对强弱（去趋势：已剔除当日整体方向的影响，元/手）",
            columns=["时段", "样本", "相对均值", "中位数", "跑赢比例", "标准差"],
            rows=[[p["name"], str(p["n"]), f"{p['mean']:+.0f}", f"{p['med']:+.0f}",
                   f"{p['win']*100:.0f}%", f"{p['sd']:.0f}"] for p in res["detrend"]]))

    # 1. 时段画像
    if res.get("profile"):
        tables.append(dict(
            title="时段画像（该时段 bar 内涨跌，含区间趋势，元/手）",
            columns=["时段", "样本", "均值", "中位数", "胜率", "标准差", "量占比"],
            rows=[[p["name"], str(p["n"]), f"{p['mean']:+.0f}", f"{p['med']:+.0f}",
                   f"{p['win']*100:.0f}%", f"{p['sd']:.0f}", f"{p['vol_share']*100:.1f}%"]
                  for p in res["profile"]]))

    # 2. 固定跨度
    spans = res.get("spans", {})
    for sp in (1, 2, 3, 4):
        rows = spans.get(sp) or []
        if not rows:
            continue
        tables.append(dict(
            title=f"固定持仓 {sp} 个时段：从不同时段起跳的净期望（元/手，已扣成本）",
            columns=["起跳时段", "做多期望", "多中位数", "多胜率", "做空期望", "空中位数",
                     "空胜率", "样本"],
            rows=[[r["entry_name"], f"{r['long']['mean']:+.0f}", f"{r['long']['med']:+.0f}",
                   f"{r['long']['win']*100:.0f}%", f"{r['short']['mean']:+.0f}",
                   f"{r['short']['med']:+.0f}", f"{r['short']['win']*100:.0f}%",
                   str(r["long"]["n"])] for r in rows]))

    # 3. 日内累积路径
    if res.get("path"):
        tables.append(dict(
            title="日内累积路径（自夜盘开盘起，各时段末的平均累积涨跌）",
            columns=["时段", "样本", "累积均值", "中位数", "为正比例"],
            rows=[[p["name"], str(p["n"]), f"{p['mean']:+.0f}", f"{p['med']:+.0f}",
                   f"{p['win']*100:.0f}%"] for p in res["path"]]))

    # 4. 开仓时段（固定尾盘平仓）
    if res.get("best_entry"):
        tables.append(dict(
            title="开仓时段对比（建仓后持有至当日收盘平仓，含趋势，已扣成本）",
            columns=["开仓时段", "做多期望", "多胜率", "做空期望", "空胜率", "样本"],
            rows=[[r["entry_name"], f"{r['long']['mean']:+.0f}", f"{r['long']['win']*100:.0f}%",
                   f"{r['short']['mean']:+.0f}", f"{r['short']['win']*100:.0f}%",
                   str(r["long"]["n"])] for r in res["best_entry"]]))

    # 5. 平仓时段（日盘①开盘建仓）
    if res.get("best_exit_day"):
        tables.append(dict(
            title="平仓时段对比（日盘① 09:00 开盘建仓，在各时段收盘平仓）",
            columns=["平仓时段", "做多期望", "多胜率", "做空期望", "空胜率", "样本"],
            rows=[[r["exit_name"], f"{r['long']['mean']:+.0f}", f"{r['long']['win']*100:.0f}%",
                   f"{r['short']['mean']:+.0f}", f"{r['short']['win']*100:.0f}%",
                   str(r["long"]["n"])] for r in res["best_exit_day"]]))

    # 6. 夜盘开盘建仓的平仓对比
    if res.get("best_exit_night"):
        tables.append(dict(
            title="平仓时段对比（夜盘① 21:00 开盘建仓，在各时段收盘平仓）",
            columns=["平仓时段", "做多期望", "多胜率", "做空期望", "空胜率", "样本"],
            rows=[[r["exit_name"], f"{r['long']['mean']:+.0f}", f"{r['long']['win']*100:.0f}%",
                   f"{r['short']['mean']:+.0f}", f"{r['short']['win']*100:.0f}%",
                   str(r["long"]["n"])] for r in res["best_exit_night"]]))

    # 7. 持仓天数
    if res.get("hold"):
        tables.append(dict(
            title="持仓时长（日线：开盘建仓，持 N 日后收盘平仓）",
            columns=["持有天数", "做多期望", "多中位数", "多胜率", "做空期望", "空中位数",
                     "空胜率", "样本"],
            rows=[[f"{r['hold']} 日", f"{r['long']['mean']:+.0f}", f"{r['long']['med']:+.0f}",
                   f"{r['long']['win']*100:.0f}%", f"{r['short']['mean']:+.0f}",
                   f"{r['short']['med']:+.0f}", f"{r['short']['win']*100:.0f}%",
                   str(r["long"]["n"])] for r in res["hold"]]))

    # 8. 星期效应
    if res.get("weekday"):
        tables.append(dict(
            title="星期效应（周几开盘建仓，持 1 日收盘平仓）",
            columns=["星期", "做多期望", "多中位数", "多胜率", "做空期望", "空胜率", "样本"],
            rows=[[r["name"], f"{r['long']['mean']:+.0f}", f"{r['long']['med']:+.0f}",
                   f"{r['long']['win']*100:.0f}%", f"{r['short']['mean']:+.0f}",
                   f"{r['short']['win']*100:.0f}%", str(r["long"]["n"])]
                  for r in res["weekday"]]))

    # 9. 月内效应
    if res.get("month"):
        tables.append(dict(
            title="月内效应（上/中/下旬建仓，持 1 日）",
            columns=["区间", "做多期望", "多中位数", "多胜率", "做空期望", "空胜率", "样本"],
            rows=[[r["band"], f"{r['long']['mean']:+.0f}", f"{r['long']['med']:+.0f}",
                   f"{r['long']['win']*100:.0f}%", f"{r['short']['mean']:+.0f}",
                   f"{r['short']['win']*100:.0f}%", str(r["long"]["n"])]
                  for r in res["month"]]))

    return tables


def chart_payload(res):
    NAMES = res.get("sessions") or SESSION_NAMES

    """供界面渲染成真图表"""
    charts = []
    if res.get("profile"):
        charts.append(dict(
            title="时段平均涨跌（元/手）",
            type="bar",
            x=[p["name"].split(" ")[0] for p in res["profile"]],
            series=[dict(name="该时段 bar 内平均涨跌",
                         data=[round(p["mean"], 1) for p in res["profile"]])]))
    if res.get("path"):
        charts.append(dict(
            title="日内累积路径（自夜盘开盘）",
            type="line",
            x=[p["name"].split(" ")[0] for p in res["path"]],
            series=[dict(name="平均累积涨跌（元/手）",
                         data=[round(p["mean"], 1) for p in res["path"]])]))
    if res.get("best_entry"):
        be = res["best_entry"]
        charts.append(dict(
            title="开仓时段期望（持有至收盘）",
            type="bar",
            x=[r["entry_name"].split(" ")[0] for r in be],
            series=[dict(name="做多", data=[round(r["long"]["mean"], 1) for r in be]),
                    dict(name="做空", data=[round(r["short"]["mean"], 1) for r in be])]))
    if res.get("hold"):
        hd = res["hold"]
        charts.append(dict(
            title="持仓时长期望（日线）",
            type="bar",
            x=[f"{r['hold']}日" for r in hd],
            series=[dict(name="做多", data=[round(r["long"]["mean"], 1) for r in hd]),
                    dict(name="做空", data=[round(r["short"]["mean"], 1) for r in hd])]))
    return charts


def matrix_table(res):
    NAMES = res.get("sessions") or SESSION_NAMES

    """完整 (开仓,平仓) 矩阵，做多/做空各一张表"""
    mx = res.get("_matrix_raw", {})
    if not mx:
        return []
    out = []
    for side, label in (("long", "做多"), ("short", "做空")):
        rows = []
        for i in range(len(NAMES)):
            row = [NAMES[i].split(" ")[0]]
            for j in range(len(NAMES)):
                if j <= i:
                    row.append("—")
                    continue
                r = mx.get((i, j))
                row.append(f"{r[side]['mean']:+.0f}" if r else "—")
            rows.append(row)
        out.append(dict(
            title=f"开仓×平仓 净期望矩阵（{label}，元/手，已扣成本）",
            columns=["开\\平"] + [NAMES[j].split(" ")[0] for j in range(len(NAMES))],
            rows=rows))
    return out


# ---------------------------------------------------------------- 命令行渲染
def render_text(res, show_matrix=False):
    NAMES = res.get("sessions") or SESSION_NAMES

    L = []
    A = L.append
    A("")
    A(f"  品种 {res['symbol']}    周期 {res['period']} 分钟    乘数 {res['mult']:g}"
      f"    往返成本 {res['cost']:.2f} 元/手")
    A(f"  小时数据 {res['bars']} 根 / {res['days']} 个交易日    "
      f"区间 {res['span'][0]} ~ {res['span'][1]}")
    src = {"contract": "具体合约（无换月跳空）", "main": "连续主连（含换月跳空）",
           "none": "无数据"}[res["daily_src"]]
    A(f"  日线 {res['daily_n']} 根    口径：{src}"
      + (f"  [{res.get('daily_name','')}]" if res.get("daily_name") else "")
      + (f"    已剔除低流动性 {res.get('daily_dropped',0)} 根"
         if res.get("daily_dropped") else ""))
    A("")

    # 一、去趋势（主结论，放最前）
    if res.get("detrend"):
        A("  【一】时段相对强弱（去趋势：每根 bar 收益减去当日平均，剔除区间方向的影响）★主看这个")
        A(f"      {'时段':<14}{'样本':>6}{'相对均值':>10}{'中位':>10}{'跑赢比例':>10}{'标准差':>10}")
        for p in res["detrend"]:
            A(f"      {p['name']:<14}{p['n']:>6}{p['mean']:>+10.0f}{p['med']:>+10.0f}"
              f"{p['win']*100:>9.0f}%{p['sd']:>10.0f}")
        A("")

    # 二、固定跨度
    spans = res.get("spans", {})
    if any(spans.get(sp) for sp in (1, 2, 3, 4)):
        A("  【二】固定持仓跨度对比（同样持 N 个时段，从不同时段起跳，已扣成本）")
        for sp in (1, 2, 3, 4):
            rows = spans.get(sp) or []
            if not rows:
                continue
            A(f"      —— 持 {sp} 个时段 ——")
            A(f"      {'起跳时段':<14}{'做多':>9}{'多中位':>9}{'多胜率':>8}"
              f"{'做空':>9}{'空中位':>9}{'空胜率':>8}{'样本':>7}")
            for r in rows:
                A(f"      {r['entry_name']:<14}{r['long']['mean']:>+9.0f}{r['long']['med']:>+9.0f}"
                  f"{r['long']['win']*100:>7.0f}%{r['short']['mean']:>+9.0f}"
                  f"{r['short']['med']:>+9.0f}{r['short']['win']*100:>7.0f}%{r['long']['n']:>7}")
            A("")

    # 三、原始时段画像
    if res.get("profile"):
        A("  【三】时段画像（该时段 bar 内涨跌，含区间趋势，元/手）")
        A(f"      {'时段':<14}{'样本':>6}{'均值':>10}{'中位':>10}{'胜率':>8}{'标准差':>10}{'量占比':>8}")
        for p in res["profile"]:
            A(f"      {p['name']:<14}{p['n']:>6}{p['mean']:>+10.0f}{p['med']:>+10.0f}"
              f"{p['win']*100:>7.0f}%{p['sd']:>10.0f}{p['vol_share']*100:>7.1f}%")
        A("")

    # 四、日内累积路径
    if res.get("path"):
        A("  【四】日内累积路径（自夜盘开盘，各时段末的平均累积涨跌）")
        A(f"      {'时段':<14}{'样本':>6}{'累积均值':>12}{'中位':>10}{'为正比例':>10}")
        for p in res["path"]:
            A(f"      {p['name']:<14}{p['n']:>6}{p['mean']:>+12.0f}{p['med']:>+10.0f}"
              f"{p['win']*100:>9.0f}%")
        A("")

    # 五、开仓时段（含趋势）
    if res.get("best_entry"):
        A("  【五】开仓时段对比（建仓后持有至当日收盘平仓，含趋势，已扣成本）")
        A(f"      {'开仓时段':<14}{'做多期望':>10}{'多胜率':>8}{'做空期望':>10}{'空胜率':>8}{'样本':>7}")
        for r in res["best_entry"]:
            A(f"      {r['entry_name']:<14}{r['long']['mean']:>+10.0f}{r['long']['win']*100:>7.0f}%"
              f"{r['short']['mean']:>+10.0f}{r['short']['win']*100:>7.0f}%{r['long']['n']:>7}")
        A("")

    # 六、平仓时段
    if res.get("best_exit_day"):
        A("  【六】平仓时段对比（日盘① 09:00 开盘建仓，在各时段收盘平仓）")
        A(f"      {'平仓时段':<14}{'做多期望':>10}{'多胜率':>8}{'做空期望':>10}{'空胜率':>8}{'样本':>7}")
        for r in res["best_exit_day"]:
            A(f"      {r['exit_name']:<14}{r['long']['mean']:>+10.0f}{r['long']['win']*100:>7.0f}%"
              f"{r['short']['mean']:>+10.0f}{r['short']['win']*100:>7.0f}%{r['long']['n']:>7}")
        A("")

    if res.get("best_exit_night"):
        A("  【七】平仓时段对比（夜盘① 21:00 开盘建仓，在各时段收盘平仓）")
        A(f"      {'平仓时段':<14}{'做多期望':>10}{'多胜率':>8}{'做空期望':>10}{'空胜率':>8}{'样本':>7}")
        for r in res["best_exit_night"]:
            A(f"      {r['exit_name']:<14}{r['long']['mean']:>+10.0f}{r['long']['win']*100:>7.0f}%"
              f"{r['short']['mean']:>+10.0f}{r['short']['win']*100:>7.0f}%{r['long']['n']:>7}")
        A("")

    # 完整矩阵
    if show_matrix and res.get("_matrix_raw"):
        pass
    else:
        # ⚠ 【八】曾因未加 --matrix 而整节不输出，编号从【七】直接跳到【九】，
        #   读者会以为漏了一段。这里补一行占位，保持编号连续。
        A("  【八】开仓×平仓 净期望矩阵")
        A("      （加 --matrix 查看完整矩阵）")
        A("")

    if show_matrix and res.get("_matrix_raw"):
        A("  【八】开仓×平仓 净期望矩阵（元/手，行=开仓，列=平仓）")
        head = "      " + "开\平".ljust(8) + "".join(
            NAMES[j].split(" ")[0].rjust(9) for j in range(len(NAMES)))
        for side, label in (("long", "做多"), ("short", "做空")):
            A(f"      —— {label} ——")
            A(head)
            for i in range(len(NAMES)):
                row = "      " + NAMES[i].split(" ")[0].ljust(8)
                for j in range(len(NAMES)):
                    if j <= i:
                        row += "—".rjust(9)
                        continue
                    r = res["_matrix_raw"].get((i, j))
                    row += (f"{r[side]['mean']:+.0f}".rjust(9) if r else "—".rjust(9))
                A(row)
            A("")

    # 九、持仓天数
    if res.get("hold"):
        A("  【九】持仓时长（日线：开盘建仓，持 N 日后收盘平仓）")
        A(f"      {'持有':<8}{'做多':>9}{'多中位':>9}{'多胜率':>8}"
          f"{'做空':>9}{'空中位':>9}{'空胜率':>8}{'样本':>7}")
        for r in res["hold"]:
            A(f"      {str(r['hold'])+' 日':<8}{r['long']['mean']:>+9.0f}{r['long']['med']:>+9.0f}"
              f"{r['long']['win']*100:>7.0f}%{r['short']['mean']:>+9.0f}"
              f"{r['short']['med']:>+9.0f}{r['short']['win']*100:>7.0f}%{r['long']['n']:>7}")
        A("")

    # 十、星期
    if res.get("weekday"):
        A("  【十】星期效应（周几开盘建仓，持 1 日收盘平仓）")
        A(f"      {'星期':<8}{'做多':>9}{'多中位':>9}{'多胜率':>8}{'做空':>9}{'空胜率':>8}{'样本':>7}")
        for r in res["weekday"]:
            A(f"      {r['name']:<8}{r['long']['mean']:>+9.0f}{r['long']['med']:>+9.0f}"
              f"{r['long']['win']*100:>7.0f}%{r['short']['mean']:>+9.0f}"
              f"{r['short']['win']*100:>7.0f}%{r['long']['n']:>7}")
        A("")

    # 十一、月内
    if res.get("month"):
        A("  【十一】月内效应（上/中/下旬建仓，持 1 日）")
        A(f"      {'区间':<12}{'做多':>9}{'多中位':>9}{'多胜率':>8}{'做空':>9}{'空胜率':>8}{'样本':>7}")
        for r in res["month"]:
            A(f"      {r['band']:<12}{r['long']['mean']:>+9.0f}{r['long']['med']:>+9.0f}"
              f"{r['long']['win']*100:>7.0f}%{r['short']['mean']:>+9.0f}"
              f"{r['short']['win']*100:>7.0f}%{r['long']['n']:>7}")
        A("")

    A("  【结论】")
    for a in res["advice"]:
        # ⚠ advice 里会插入空串做分组，之前直接拼前缀就输出了「· 」这种空白条目
        A(f"    · {a}" if str(a).strip() else "")
    A("")
    A("  读法提醒：")
    A("    1. ★去趋势表是主结论 —— 原始时段均值会被样本区间的涨跌方向带偏；")
    A("    2. 均值与中位数背离（如均值正、中位负）= 靠少数极端盈利撑住，多数笔是亏的；")
    A("    3. 时段排序对样本区间敏感，换一段区间可能重排，请跨品种交叉验证。")
    A("")
    return "\n".join(L)


def register(sub):
    """在 ni.py 的 subparsers 上注册"""
    p = sub.add_parser("timing", help="开仓/平仓时段分析：日内时段画像+开平仓矩阵+持仓时长")
    p.add_argument("--symbol", default="NI", help="品种或合约（默认 NI）")
    p.add_argument("--period", type=int, default=60, help="小时线周期（默认 60）")
    p.add_argument("--cost", type=float, default=None, help="往返手续费（元/手），默认按品种费率")
    p.add_argument("--max-hold", type=int, default=10, help="日线最长持仓天数（默认 10）")
    p.add_argument("--matrix", action="store_true", help="额外输出完整开仓×平仓矩阵")
    p.add_argument("--cross", default=None,
                   help="跨品种交叉验证，逗号分隔（如 NI,SS,AG）；"
                        "只有多品种独立得到同一结论，时段效应才可信")
    p.add_argument("--table", action="store_true",
                   help="附带结构化表格数据（供界面渲染为真表格，命令行可忽略）")
    p.add_argument("--chart", action="store_true",
                   help="附带结构化图表数据（供界面渲染为真图表，命令行可忽略）")
    p.set_defaults(func=cmd_timing)


def cmd_timing(a):
    import safeio  # noqa: F401  确保重定向到文件时 stdout 为 UTF-8
    cross = getattr(a, "cross", None)
    if cross:
        syms = [x.strip().upper() for x in cross.split(",") if x.strip()]
        cr = cross_validate(syms, getattr(a, "period", 60), getattr(a, "cost", None))
        print("=" * 78)
        print(f"  开仓/平仓时段分析 · 跨品种交叉验证：{', '.join(syms)}")
        print("=" * 78)
        print(render_cross(cr))
        if getattr(a, "table", False):
            print("<!--NITABLE:" + json.dumps(cross_table(cr), ensure_ascii=False) + "-->")
        if getattr(a, "chart", False) and cr["items"]:
            print("<!--NICHART:" + json.dumps([dict(
                title="跨品种去趋势时段强弱（元/手）", type="bar",
                x=[SESSION_NAMES[i].split(" ")[0] for i in range(n_sess())],
                series=[dict(name=it["symbol"],
                             data=[round(it["profile"][i]["mean"], 1)
                                   for i in range(n_sess())])
                        for it in cr["items"]])], ensure_ascii=False) + "-->")
        return 0
    res = analyze(getattr(a, "symbol", "NI"), getattr(a, "period", 60),
                  getattr(a, "cost", None), getattr(a, "max_hold", 10))
    print("=" * 78)
    print(f"  开仓/平仓时段分析：{res['symbol']}")
    print("=" * 78)
    print(render_text(res, show_matrix=getattr(a, "matrix", False)))
    if getattr(a, "table", False):
        tabs = table_payload(res)
        if getattr(a, "matrix", False):
            tabs += matrix_table(res)
        print("<!--NITABLE:" + json.dumps(tabs, ensure_ascii=False) + "-->")
    if getattr(a, "chart", False):
        print("<!--NICHART:" + json.dumps(chart_payload(res), ensure_ascii=False) + "-->")
    return 0


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    register(ap.add_subparsers(dest="cmd", required=True))
    a = ap.parse_args(["timing"])
    cmd_timing(a)
