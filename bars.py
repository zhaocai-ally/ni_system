# -*- coding: utf-8 -*-
"""
长周期 K 线：周 / 月 / 年，从【本地日线】聚合落盘。

⚠ 为什么不是新拉数据源
  · tqsdk 的 K 线周期是「秒数」，月 / 年不是标准周期，免费版拿不到；
  · 新浪期货分钟线有 1023 根硬上限，日线接口也没有月/年档；
  · 本地已有 NI0 等 54 个品种的完整日线（2015 起，2810 根），
    足够聚合出 140 根月线 / 12 根年线，且**不联网、不耗 trial 额度**。

⚠ 为什么文件名用 _1W / _1M / _1Y，而不用 _mon / _month
  ni.py 的 minute_scan() 用 `\"_m\" not in fn` 过滤分钟线文件。
  \"NI0_mon.csv\" 含小写 \"_m\"，会被算进「分钟线库」新鲜度，
  末条又是月末交易日 → 直接制造 v2.14.5 刚修掉的那类假警报。
  \"NI0_1M.csv\" 不含 \"_m\"，且 archive.history_files() 收全部 *.csv，
  自动进 full 备份档，不需要改备份清单。

⚠ 为什么 date 用「该周期最后一个实际交易日」，不用自然月末 / 年末
  写 2026-11-30 而今天是 11-29 会被 cache --do status 判为「未来数据」，
  那是比陈旧更严重的告警。用日线里真实存在的最后一根，天然不会越界。

存储：data/history/{SYMBOL}_1W.csv / _1M.csv / _1Y.csv
字段：date,open,high,low,close,settle,volume,oi（与日线逐字一致，
      这样 calc / 图表 / ATR 可以直接读，不必为长周期另写一套解析器）
"""
import csv
import json
import os
from datetime import datetime

try:
    from engine import DATA_DIR
except Exception:
    DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

HIST_DIR = os.path.join(DATA_DIR, "history")
COLS = ["date", "open", "high", "low", "close", "settle", "volume", "oi"]

# 长周期（macro）：不是分钟线，也不是日线
MACRO_TFS = ("weekly", "monthly", "yearly")
ALL_TFS = ("daily",) + MACRO_TFS

TF_ALIAS = {
    "w": "weekly", "wk": "weekly", "week": "weekly", "weekly": "weekly", "周": "weekly",
    "m": "monthly", "mo": "monthly", "mon": "monthly", "month": "monthly",
    "monthly": "monthly", "月": "monthly",
    "y": "yearly", "yr": "yearly", "year": "yearly", "yearly": "yearly", "年": "yearly",
}
TF_SUFFIX = {"weekly": "_1W", "monthly": "_1M", "yearly": "_1Y"}
TF_LABEL = {"daily": "日线", "weekly": "周线", "monthly": "月线", "yearly": "年线"}
TF_KEY = {  # 分桶键：给一个 date 字符串，返回可哈希的周期键
    "weekly": lambda dt: dt.isocalendar()[:2],
    "monthly": lambda dt: (dt.year, dt.month),
    "yearly": lambda dt: dt.year,
}
LINE = "=" * 68
THIN = "-" * 68


def norm_tf(tf):
    """'M' / '月' / 'monthly' → 'monthly'；周期非法抛 ValueError。"""
    s = str(tf or "monthly").strip().lower()
    if s in ALL_TFS:
        return s
    if s in TF_ALIAS:
        return TF_ALIAS[s]
    raise ValueError("周期只支持 daily / weekly(W) / monthly(M) / yearly(Y)，收到 %s" % tf)


def norm_tfs(tfs):
    """'monthly,yearly' / 列表 / 单值 → 去重后的长周期元组（不含 daily）。"""
    if tfs is None:
        return ("monthly", "yearly")
    if isinstance(tfs, str):
        parts = [x.strip() for x in tfs.split(",") if x.strip()]
    else:
        parts = list(tfs)
    out = []
    for x in parts:
        t = norm_tf(x)
        if t == "daily":
            continue                      # 日线是源，不需要「重建」
        if t not in out:
            out.append(t)
    return tuple(out) or ("monthly", "yearly")


def path(symbol, tf):
    """长周期文件路径。daily 返回日线原路径（只读）。"""
    t = norm_tf(tf)
    code = str(symbol or "").strip().upper()
    if t == "daily":
        return os.path.join(HIST_DIR, "%s.csv" % code)
    return os.path.join(HIST_DIR, "%s%s.csv" % (code, TF_SUFFIX[t]))


def daily_path(symbol):
    return os.path.join(HIST_DIR, "%s.csv" % str(symbol or "").strip().upper())


def _f(v):
    try:
        x = float(v)
        return x if x == x and x not in (float("inf"), float("-inf")) else None
    except (TypeError, ValueError):
        return None


def aggregate(rows, tf, volume_mode="sum", settle_mode="last"):
    """日线 → 周/月/年线。全系统唯一的聚合实现。

    volume_mode:
      "sum"  —— 周期内成交量累加（月/年线默认，符合「月成交量」语义）
      "last" —— 取最后一根的值（technicals.resample_weekly 的历史行为，
                保留它才能做到技术评级逐字不变，见 technicals.py）
    settle_mode:
      "last"  —— 取周期内最后一根的结算价（月/年线默认）
      "close" —— 用收盘价当结算价（旧周线实现如此，仅兼容用）

    ⚠ oi 一律取周期内最后一根：持仓量是「时点值」，累加没有意义。
      high/low 取极值，open 取第一根，close 取最后一根。
    """
    t = norm_tf(tf)
    if t == "daily":
        return list(rows or [])
    keyf = TF_KEY[t]
    buckets, order = {}, []
    for r in rows or []:
        ds = str(r.get("date") or "")[:10]
        try:
            dt = datetime.strptime(ds, "%Y-%m-%d")
        except ValueError:
            continue                       # 脏行跳过，不让整条命令挂掉
        k = keyf(dt)
        if k not in buckets:
            buckets[k] = []
            order.append(k)
        buckets[k].append(r)
    out = []
    for k in order:
        g = buckets[k]
        cs = [_f(x.get("close")) for x in g]
        cs = [x for x in cs if x is not None]
        if not cs:
            continue
        hs = [_f(x.get("high")) for x in g if _f(x.get("high")) is not None]
        ls = [_f(x.get("low")) for x in g if _f(x.get("low")) is not None]
        vs = [_f(x.get("volume")) or 0.0 for x in g]
        o = _f(g[0].get("open"))
        vol = sum(vs) if volume_mode == "sum" else vs[-1]
        out.append(dict(
            date=str(g[-1].get("date"))[:10],
            open=o if o is not None else cs[0],
            high=max(hs) if hs else cs[-1],
            low=min(ls) if ls else cs[-1],
            close=cs[-1],
            settle=(cs[-1] if settle_mode == "close"
                    else (_f(g[-1].get("settle")) or cs[-1])),
            volume=round(vol, 2),
            oi=_f(g[-1].get("oi")) or 0.0,
        ))
    return out


def load(symbol, tf):
    """读长周期 CSV；文件不存在 / 损坏返回 []，绝不抛异常。"""
    p = path(symbol, tf)
    if not os.path.exists(p):
        return []
    try:
        with open(p, "r", encoding="utf-8") as f:
            return [r for r in csv.DictReader(f) if str(r.get("date") or "").strip()]
    except Exception:
        return []


def _atomic_write(p, rows):
    """临时文件 + os.replace，写一半断电不会留下半截 CSV。"""
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in COLS})
    os.replace(tmp, p)


def is_partial(row, tf, today=None):
    """末根是否「还在走」：只看所属周期是否等于当前周期。

    ⚠ 这只能判断「历法上没走完」，判断不了「本地日线是否拉到了月末」。
      数据截止日由 status()/show() 单独给出，不拿它冒充完整性。
    """
    t = norm_tf(tf)
    if t == "daily":
        return False
    now = today or datetime.now()
    ds = str(row.get("date") or "")[:10]
    try:
        dt = datetime.strptime(ds, "%Y-%m-%d")
    except ValueError:
        return False
    if t == "yearly":
        return dt.year == now.year
    if t == "monthly":
        return (dt.year, dt.month) == (now.year, now.month)
    return dt.isocalendar()[:2] == now.isocalendar()[:2]


def rebuild(symbol, tfs=("monthly", "yearly"), verbose=False):
    """从本地日线重建一个品种的长周期 K 线。纯本地、不联网、幂等。

    返回 dict(ok, symbol, tfs, src_rows, out={tf:(rows,first,last,partial)}, err)
    """
    code = str(symbol or "").strip().upper()
    ts = norm_tfs(tfs)
    src = daily_path(code)
    res = dict(ok=False, symbol=code, tfs=ts, src_rows=0, out={}, err="")
    if not os.path.exists(src):
        res["err"] = "没有本地日线 %s" % os.path.basename(src)
        return res
    try:
        with open(src, "r", encoding="utf-8") as f:
            daily = [r for r in csv.DictReader(f)
                     if str(r.get("date") or "").strip()]
    except Exception as e:
        res["err"] = "%s: %s" % (type(e).__name__, str(e)[:80])
        return res
    if not daily:
        res["err"] = "日线文件为空"
        return res
    try:
        daily.sort(key=lambda r: str(r.get("date") or ""))
    except Exception:
        pass
    res["src_rows"] = len(daily)
    for t in ts:
        agg = aggregate(daily, t, volume_mode="sum")
        if not agg:
            res["out"][t] = (0, "—", "—", False)
            continue
        try:
            _atomic_write(path(code, t), agg)
        except Exception as e:
            res["err"] = "写 %s 失败：%s" % (t, str(e)[:80])
            return res
        res["out"][t] = (len(agg), agg[0]["date"], agg[-1]["date"],
                         is_partial(agg[-1], t))
        if verbose:
            print("  %-8s %s  %4d 根  %s → %s%s"
                  % (code + TF_SUFFIX[t], TF_LABEL[t], len(agg),
                     agg[0]["date"], agg[-1]["date"],
                     "  ⚠ 未走完" if is_partial(agg[-1], t) else ""))
    res["ok"] = not res["err"]
    return res


def symbols_with_daily():
    """所有有日线的品种代码（排除长周期产物 / 分钟线 / 元数据）。"""
    if not os.path.isdir(HIST_DIR):
        return []
    out = []
    for fn in sorted(os.listdir(HIST_DIR)):
        if not fn.endswith(".csv") or "_m" in fn or "_1" in fn:
            continue
        out.append(fn[:-4])
    return out


def rebuild_all(tfs=("monthly", "yearly"), symbols=None, verbose=False):
    """全品种重建。返回 (成功数, 失败列表, 总根数)。"""
    ts = norm_tfs(tfs)
    syms = list(symbols) if symbols else symbols_with_daily()
    ok, bad, total = 0, [], 0
    for s in syms:
        r = rebuild(s, ts, verbose=verbose)
        if r["ok"]:
            ok += 1
            total += sum(v[0] for v in r["out"].values())
        else:
            bad.append((s, r["err"]))
    return ok, bad, total


def status(symbol=None):
    """给 show/status 用的紧凑摘要：[(symbol, tf, rows, first, last, partial)]"""
    syms = ([str(symbol).upper()] if symbol else symbols_with_daily())
    out = []
    for s in syms:
        for t in MACRO_TFS:
            rows = load(s, t)
            if not rows:
                continue
            out.append((s, t, len(rows), rows[0]["date"], rows[-1]["date"],
                        is_partial(rows[-1], t)))
    return out


def pct_change(rows):
    """每根相对上一根的涨跌幅%（第一根为 None）。"""
    out = []
    prev = None
    for r in rows:
        c = _f(r.get("close"))
        v = None if (prev is None or not prev or c is None) else (c / prev - 1) * 100
        out.append(None if v is None else round(v, 2))
        if c:
            prev = c
    return out


def cli(argv=None):
    """独立入口：python bars.py --do rebuild|show|status [--symbol NI0] [--tf M,Y]"""
    import argparse
    ap = argparse.ArgumentParser(description="周/月/年 K 线（从本地日线聚合）")
    ap.add_argument("--do", default="status", choices=["rebuild", "show", "status"])
    ap.add_argument("--symbol", default=None, help="如 NI0；不填=全部品种")
    ap.add_argument("--tf", default="monthly,yearly", help="weekly,monthly,yearly / W,M,Y")
    ap.add_argument("-n", type=int, default=18, help="show 显示最近 N 根")
    a = ap.parse_args(argv)
    if a.do == "rebuild":
        ts = norm_tfs(a.tf)
        print("从本地日线重建（不联网）：%s  品种 %s"
              % (",".join(TF_LABEL[t] for t in ts), a.symbol or "全部"))
        print(THIN)
        ok, bad, total = rebuild_all(ts, [a.symbol] if a.symbol else None,
                                     verbose=bool(a.symbol))
        print(THIN)
        print("成功 %d 个品种    共 %d 根    失败 %d" % (ok, total, len(bad)))
        for s, e in bad[:8]:
            print("  ✕ %s %s" % (s, e))
        return 0 if not bad else 1
    if a.do == "status":
        st = status(a.symbol)
        print("长周期 K 线（本地聚合，data/history/*_1W|_1M|_1Y.csv）")
        print(THIN)
        if not st:
            print("  暂无数据。先跑：python bars.py --do rebuild  或 ni.py bar --do rebuild")
        else:
            print("  %-8s %-6s %6s  %-12s %-12s" %
                  ("品种", "周期", "根数", "首根", "末根"))
            for s, t, n, f, l, p in st[:40]:
                print("  %-8s %-6s %6d  %-12s %-12s%s" %
                      (s, TF_LABEL[t], n, f, l, "  ⚠ 未走完" if p else ""))
            if len(st) > 40:
                print("  … 另有 %d 项" % (len(st) - 40))
        return 0
    # show
    t = norm_tf(a.tf.split(",")[0])
    sym = (a.symbol or "NI0").upper()
    rows = load(sym, t)
    print("%s %s  %d 根" % (sym, TF_LABEL[t], len(rows)))
    print(THIN)
    if not rows:
        print("  无数据，先跑：ni.py bar --do rebuild --symbol %s" % sym)
        return 1
    for r in rows[-max(1, a.n):]:
        print("  %-12s O %10.0f  H %10.0f  L %10.0f  C %10.0f  V %12.0f"
              % (r["date"], _f(r["open"]) or 0, _f(r["high"]) or 0,
                 _f(r["low"]) or 0, _f(r["close"]) or 0,
                 _f(r["volume"]) or 0))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
