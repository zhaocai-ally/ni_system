# -*- coding: utf-8 -*-
"""
历史数据模块：真实日线抓取、本地存储、ATR 计算、合约月份管理

数据源：新浪期货历史K线（stock.finance.sina.com.cn 域名）
  日线：  InnerFuturesNewService.getDailyKLine?symbol=NI0       （约 2800 条，2015 起）
  分钟线：InnerFuturesNewService.getFewMinLine?symbol=NI0&type=5|15|60（约 1023 条）
  ⚠ stock2 域名会 403，必须用 stock.finance 域名
  ⚠ 分钟线仅支持连续合约（NI0），真实月份合约（NI2611）无分钟线

存储：data/history/{SYMBOL}.csv，字段 date,open,high,low,close,settle,volume,oi

⚠ 连续合约（NI0）由交易所行情拼接，换月处存在跳变，用于回测会失真。
  真实合约（NI2611）可直接取，用于实盘与移仓分析。
"""
import csv, json, os, re, urllib.request
from datetime import datetime

import universe as U
from engine import CST, DATA_DIR, now

HIST_DIR = os.path.join(DATA_DIR, "history")
CONTRACT_FILE = os.path.join(DATA_DIR, "contracts.json")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://finance.sina.com.cn/",
}
BASE = ("https://stock.finance.sina.com.cn/futures/api/jsonp.php/"
        "var%20t/InnerFuturesNewService.getDailyKLine?symbol=")
MIN_BASE = ("https://stock.finance.sina.com.cn/futures/api/jsonp.php/"
            "var%20t/InnerFuturesNewService.getFewMinLine?symbol=")

# 分钟线周期 → 每根代表的分钟数
MIN_PERIODS = {5: 5, 15: 15, 30: 30, 60: 60}


def fetch_min(symbol, period=60, timeout=40):
    """
    抓取分钟线。仅连续合约（NI0）支持；真实月份合约无分钟线。
    period: 5 / 15 / 30 / 60
    """
    if period not in MIN_PERIODS:
        raise ValueError(f"period 必须是 {sorted(MIN_PERIODS)}")
    u = f"{MIN_BASE}{symbol}&type={period}"
    d = _get(u, timeout)
    m = re.search(r"\((\[.*\])\)", d, re.S)
    if not m:
        raise RuntimeError(f"分钟线解析失败（可能不支持该合约）：{d[:120]}")
    raw = json.loads(m.group(1))
    rows = []
    for r in raw:
        try:
            rows.append(dict(
                datetime=r["d"], open=float(r["o"]), high=float(r["h"]),
                low=float(r["l"]), close=float(r["c"]),
                volume=float(r.get("v") or 0), oi=float(r.get("p") or 0)))
        except (KeyError, ValueError):
            continue
    return rows


def min_path(symbol, period):
    return os.path.join(HIST_DIR, f"{symbol}_m{period}.csv")


def save_min(symbol, period, rows):
    os.makedirs(HIST_DIR, exist_ok=True)
    cols = ["datetime", "open", "high", "low", "close", "volume", "oi"]
    with open(min_path(symbol, period), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return min_path(symbol, period)


def load_min(symbol, period):
    p = min_path(symbol, period)
    if not os.path.exists(p):
        return []
    with open(p, "r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    rows, _ = purge_future(rows, p)
    return rows


def update_min(symbol, period=60, timeout=40, force_full=False):
    """
    分钟线更新：首次全量，之后增量合并。
    ⚠ 旧行为是「抓取后整文件覆盖」，导致本地永远只有接口返回的最后 1023 根，
      再早的历史每天被冲掉。改成按 datetime 合并后，历史会随时间累积。
    force_full=True 时丢弃本地重新全量写入。
    返回 dict(total, added, changed, mode, wrote, last, first, ok, err)
    """
    key = f"{symbol}_m{period}"
    old = load_min(symbol, period)
    have = len(old)
    no_meta = not meta_of(key).get("baseline_at")
    first = (have == 0) or force_full
    try:
        rows = fetch_min(symbol, period, timeout)
    except Exception as e:
        return dict(ok=False, total=have, added=0, changed=0, mode="skip",
                    wrote=False, last=(old or [{}])[-1].get("datetime", "—"),
                    first=(old or [{}])[0].get("datetime", "—"),
                    err=f"{type(e).__name__}: {str(e)[:60]}")
    if not rows:
        return dict(ok=False, total=have, added=0, changed=0, mode="skip",
                    wrote=False, last=(old or [{}])[-1].get("datetime", "—"),
                    first=(old or [{}])[0].get("datetime", "—"),
                    err="抓取为空（接口限流或未开盘），沿用本地")
    rows = _dedup_sort(rows, "datetime")
    if not first:
        merged, added, changed = _merge_rows(old, rows, "datetime")
    else:
        merged, added, changed = rows, len(rows), 0
    merged = _cap_rows(merged, MIN_CAP)
    wrote = bool(first or added or changed)
    if wrote:
        if first and have:
            _backup(symbol, suffix="min")
        save_min(symbol, period, merged)
    last = merged[-1].get("datetime", "—") if merged else "—"
    mode = "full" if first else ("base" if no_meta else "incr")
    _meta_put(key, mode=mode, rows=len(merged),
              last=last, kind="min", period=period)
    return dict(ok=True, total=len(merged), added=added, changed=changed,
                mode=mode, wrote=wrote, last=last,
                first=(merged[0].get("datetime", "—") if merged else "—"))


# ---------------------------------------------------------------- 增量合并工具
# 护栏生效的最小本地条数：太小的数据集（新上市合约）不做判断，避免误拦
GUARD_MIN_ROWS = 20
MIN_CAP = 60000      # 分钟线累积上限（超出保留最近的），避免文件无限膨胀
DAILY_CAP = 20000


def _dedup_sort(rows, key):
    seen = {}
    for r in rows:
        seen[r[key]] = r
    return sorted(seen.values(), key=lambda r: r[key])


def _cap_rows(rows, cap):
    return rows[-cap:] if cap and len(rows) > cap else rows


def last_bar_date(code):
    """本地日线最后一根的日期字符串（供输出标注价格基准日），读不到返回 None"""
    p = os.path.join(HIST_DIR, f"{code}0.csv")
    if not os.path.exists(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            header = f.readline().strip().split(",")
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 400))
            tail = f.read()
        lines = [l for l in tail.splitlines() if l.strip()]
        if not lines:
            return None
        row = lines[-1].split(",")
        if len(row) != len(header):
            return None
        v = dict(zip(header, row)).get("date")
        return str(v)[:10] if v else None
    except Exception:
        return None


def last_close(code):
    """
    本地日线最后一根的 (收盘价, 日期)。读不到返回 (None, None)。

    ⚠ 为什么需要它：compare / spread 等命令长期吃 SPECS 里写死的静态价
      （沪镍写死 124,000），与本地日线真实收盘差 5%~7% 却无任何提示，
      导致 1 手保证金、名义价值、停板损失全部虚高。而 cmd_compare 打印的
      "日线收盘 X" 标签是从 last_bar_date() 单独取的日期 —— 日期是真的，
      价格却是静态的，等于给错价贴了个对日期，比不标更误导。
      因此价格与日期必须由【同一个来源】给出。
    """
    p = _hist_path(code)
    if not p or not os.path.exists(p):
        return None, None
    try:
        rows = load(_sym_of(code))
    except Exception:
        rows = []
    if not rows:
        return None, None
    try:
        px = float(rows[-1].get("close"))
        d = str(rows[-1].get("date"))[:10]
        return px, d
    except Exception:
        return None, None


def _sym_of(code):
    """
    项目代码 -> 主连文件名 / 新浪接口代码。

    ⚠ 旧判据只看「是否以 0 结尾」：具体合约 NI2612 不以 0 结尾，会被误加成
      NI26120，新浪对该码返回跳转脚本页（解析失败）。实测 2026-10-24：
      NI2612 → 205 条日线，NI0 → 2814 条，NI26120 / NI 均失败。

    规则：含数字即视为连续码(NI0)或具体合约(NI2612)，原样返回；
          纯字母根代码(NI)才补 0 变主连。
    """
    c = str(code or "").upper()
    if any(ch.isdigit() for ch in c):
        return c
    return c + "0"


def _hist_path(code):
    return os.path.join(HIST_DIR, f"{_sym_of(code)}.csv")


def _drop_future(rows, key):
    """
    ⚠ 数据源会返回带未来日期的 K 线（实测 NI0/SS0 拿到 2026-10-19，而当时
      是 10-17 周六），且是完整 OHLC+成交量，不是空占位。它们会顺着"取最后一根"
      污染最新价、ATR、关键价位、技术评分，并让"距今天数"恒为负、永久压制自动保鲜。

      之前只在 cache refresh 里清理一次，但每次增量更新都会重新拉回来 ——
      必须在【写入前】过滤，否则清理是白做的。
      返回 (保留行, 丢弃行)。
    """
    import datetime as _dt
    today = _dt.date.today()
    keep, drop = [], []
    for r in rows:
        v = str(r.get(key) or "")
        if not v:
            keep.append(r)
            continue
        d = None
        try:
            if key == "date":
                d = _dt.datetime.strptime(v[:10], "%Y-%m-%d").date()
            else:
                d = _dt.datetime.strptime(v[:16], "%Y-%m-%d %H:%M").date()
        except (ValueError, TypeError):
            keep.append(r)   # 解析不了就不动它，宁可放过也不误删
            continue
        if d is None:
            keep.append(r)
            continue
        if d > today:
            drop.append(r)
            continue
        # 日线：周六周日不可能有日 K，出现即为脏数据
        if key == "date" and d.weekday() >= 5:
            drop.append(r)
            continue
        keep.append(r)
    return keep, drop


def _merge_rows(old_rows, new_rows, key):
    """
    按 key 合并：新数据覆盖同 key 的旧数据，返回 (合并后, 新增条数, 修改条数)
    """
    new_rows, _future_dropped = _drop_future(new_rows, key)
    if _future_dropped:
        try:
            _meta_put("_future_guard", last_drop=len(_future_dropped))
        except Exception:
            pass
    old = {r[key]: r for r in old_rows}
    added = changed = 0
    for r in new_rows:
        k = r[key]
        if k not in old:
            added += 1
            old[k] = r
        elif _row_diff(old[k], r):
            changed += 1
            old[k] = r
    return _cap_rows(sorted(old.values(), key=lambda r: r[key]),
                     MIN_CAP if key == "datetime" else DAILY_CAP), added, changed


def _row_diff(a, b):
    """只比较数值字段，忽略顺序/浮点格式化差异"""
    for f in ("open", "high", "low", "close", "settle", "volume", "oi"):
        va, vb = a.get(f), b.get(f)
        if va is None and vb is None:
            continue
        try:
            if abs(float(va or 0) - float(vb or 0)) > 1e-6:
                return True
        except (TypeError, ValueError):
            if str(va) != str(vb):
                return True
    return False


def _backup(symbol, suffix="daily"):
    """全量覆盖前留一份 .bak，防止接口返回残缺数据时毁掉历史"""
    import shutil, time
    src = (min_path(symbol, suffix) if suffix == "min" and False else
           os.path.join(HIST_DIR, f"{symbol}.csv"))
    if not os.path.exists(src):
        return None
    dst = src + ".bak"
    try:
        shutil.copy2(src, dst)
        return dst
    except Exception:
        return None


# ---------------------------------------------------------------- 更新元信息
META_FILE = os.path.join(HIST_DIR, "_meta.json")


def _meta_load():
    try:
        with open(META_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _meta_save(d):
    try:
        os.makedirs(HIST_DIR, exist_ok=True)
        with open(META_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _meta_put(key, **kw):
    d = _meta_load()
    rec = d.get(key, {})
    rec.update(kw)
    rec["updated_at"] = now().strftime("%Y-%m-%d %H:%M:%S")
    if "mode" in kw:
        if rec.get("baseline_at") is None or kw["mode"] == "full":
            rec["baseline_at"] = rec["updated_at"]
        rec["last_mode"] = kw["mode"]
    d[key] = rec
    _meta_save(d)
    return rec


def meta_of(key=None):
    d = _meta_load()
    return d.get(key, {}) if key else d


def _fresh_minutes(key, max_age_h):
    """max_age_h>0 时：距上次更新不足 N 小时就跳过联网"""
    if not max_age_h or max_age_h <= 0:
        return False
    rec = meta_of(key)
    ts = rec.get("updated_at")
    if not ts:
        return False
    try:
        t0 = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        # now() 带时区，strptime 解析出来是 naive，直接相减会抛 TypeError
        tn = now()
        tn = tn.replace(tzinfo=None) if tn.tzinfo else tn
        return (tn - t0).total_seconds() < max_age_h * 3600
    except Exception:
        return False


def _get(url, timeout=30):
    req = urllib.request.Request(url, headers=HEADERS)
    return urllib.request.urlopen(req, timeout=timeout).read().decode("gbk", "ignore")


# ---------------------------------------------------------------- 抓取
def fetch_daily(symbol, timeout=40):
    """抓取单品种日线。symbol 可为连续(NI0)或真实合约(NI2611)"""
    d = _get(BASE + symbol, timeout)
    m = re.search(r"\((\[.*\])\)", d, re.S)
    if not m:
        # 可能是错误对象
        m2 = re.search(r"\((\{.*\})\)", d, re.S)
        if m2:
            try:
                err = json.loads(m2.group(1))
                raise RuntimeError(f"接口错误：{err.get('__ERRORMSG', err)}")
            except json.JSONDecodeError:
                pass
        raise RuntimeError(f"解析失败：{d[:120]}")
    raw = json.loads(m.group(1))
    rows = []
    for r in raw:
        try:
            rows.append(dict(
                date=r["d"], open=float(r["o"]), high=float(r["h"]),
                low=float(r["l"]), close=float(r["c"]),
                settle=float(r.get("s") or 0), volume=float(r.get("v") or 0),
                oi=float(r.get("p") or 0)))
        except (KeyError, ValueError):
            continue
    return rows


def save(symbol, rows):
    os.makedirs(HIST_DIR, exist_ok=True)
    path = os.path.join(HIST_DIR, f"{symbol}.csv")
    cols = ["date", "open", "high", "low", "close", "settle", "volume", "oi"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return path


def load(symbol):
    path = os.path.join(HIST_DIR, f"{symbol}.csv")
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    rows, _ = purge_future(rows, path)
    return rows


def update(symbol, timeout=40, force_full=False, max_age_h=0):
    """
    日线更新：首次全量，之后增量。

    ⚠ 数据源说明：新浪日线接口不支持日期区间参数（实测 start/end/num 等
      全部无效，每次都返回全量约 2800 条），所以「增量」指的是
      「合并写入 + 无变化时不落盘」，联网流量本身省不掉。
      真正能省掉的是分钟线——改成合并后历史会累积，不再被冲掉。

    force_full: 丢弃本地重新全量写入（用于修复残缺/错乱数据）
    max_age_h : >0 时，距上次更新不足 N 小时直接跳过联网

    返回 dict(ok, mode, total, added, changed, wrote, first, last, prev_last, err)
    """
    old = load(symbol)
    have = len(old)
    prev_last = (old[-1]["date"] if old else "—")
    no_meta = not meta_of(symbol).get("baseline_at")
    first = (have == 0) or force_full
    if (not first) and max_age_h and _fresh_minutes(symbol, max_age_h):
        return dict(ok=True, mode="fresh", total=have, added=0, changed=0,
                    wrote=False, first=(old[0]["date"] if old else "—"),
                    last=prev_last, prev_last=prev_last,
                    err=f"{max_age_h} 小时内已更新过，跳过联网")
    try:
        rows = fetch_daily(symbol, timeout)
    except Exception as e:
        return dict(ok=False, mode="skip", total=have, added=0, changed=0,
                    wrote=False, first=(old[0]["date"] if old else "—"),
                    last=prev_last, prev_last=prev_last,
                    err=f"{type(e).__name__}: {str(e)[:60]}")
    if not rows:
        return dict(ok=False, mode="skip", total=have, added=0, changed=0,
                    wrote=False, first=(old[0]["date"] if old else "—"),
                    last=prev_last, prev_last=prev_last, err="抓取为空，沿用本地")

    rows = _dedup_sort(rows, "date")
    # 安全护栏：接口偶发返回残缺数据，条数骤降时不覆盖本地
    if (not first) and have >= GUARD_MIN_ROWS and len(rows) < have * 0.8:
        return dict(ok=False, mode="guard", total=have, added=0, changed=0,
                    wrote=False, first=old[0]["date"], last=prev_last,
                    prev_last=prev_last,
                    err=f"抓取 {len(rows)} 条 < 本地 {have} 条的 80%，"
                        f"疑似接口返回不全，已保护本地数据（确认后可加 --full）")
    if first:
        merged, added, changed = rows, len(rows), 0
    else:
        merged, added, changed = _merge_rows(old, rows, "date")
    wrote = bool(first or added or changed)
    if wrote:
        if first and have:
            _backup(symbol)
        save(symbol, merged)
    last = merged[-1]["date"] if merged else "—"
    mode = "full" if first else ("base" if no_meta else "incr")
    _meta_put(symbol, mode=mode, rows=len(merged),
              last=last, kind="daily")
    return dict(ok=True, mode=mode, total=len(merged),
                added=added, changed=changed, wrote=wrote,
                first=merged[0]["date"] if merged else "—",
                last=last, prev_last=prev_last)


def update_many(symbols, timeout=40, verbose=True, force_full=False,
                max_age_h=0, quiet_same=False):
    out = {}
    for s in symbols:
        try:
            r = update(s, timeout, force_full=force_full, max_age_h=max_age_h)
            out[s] = dict(r, ok=r.get("ok", False), n=r.get("total", 0))
            if verbose:
                if not r.get("ok"):
                    print(f"  {s:8} {r.get('total', 0):>5} 条   "
                          f"⚠ {r.get('err', '')[:46]}")
                    continue
                m = {"full": "全量", "base": "建库", "incr": "增量",
                     "fresh": "跳过"}.get(r["mode"], r["mode"])
                tag = ""
                if r["mode"] == "full":
                    tag = "  首次建库" if not r.get("prev_last") or \
                        r.get("prev_last") == "—" else "  强制重刷"
                elif r["mode"] == "base":
                    tag = f"  建立基线（+{r['added']}）" if r["added"] \
                        else "  建立基线"
                elif r["added"] or r["changed"]:
                    tag = f"  +{r['added']} 新" + \
                          (f" / {r['changed']} 修" if r["changed"] else "")
                elif r["mode"] == "fresh":
                    tag = f"  {r.get('err', '')[:30]}"
                else:
                    tag = "  无变化，未写盘"
                print(f"  {s:8} {m}  {r['total']:>5} 条   "
                      f"末 {r['last']}{tag}")
        except Exception as e:
            out[s] = dict(ok=False, err=f"{type(e).__name__}: {str(e)[:60]}")
            if verbose:
                print(f"  {s:8} 失败  {type(e).__name__}: {str(e)[:50]}")
    return out


# ---------------------------------------------------------------- ATR
def true_ranges(rows):
    """Wilder 真实波幅序列"""
    trs, prev = [], None
    for r in rows:
        try:
            h, l, c = float(r["high"]), float(r["low"]), float(r["close"])
        except (KeyError, ValueError):
            continue
        if h <= 0 or l <= 0:
            continue
        base = prev if prev is not None else c
        trs.append(max(h - l, abs(h - base), abs(l - base)))
        prev = c
    return trs


def atr(rows, period=14, method="wilder"):
    """
    ATR。method:
      wilder  Wilder 平滑（原始定义，推荐，反应较慢但稳定）
      sma     简单均值（反应快，跳变大）
    返回 (atr值, 样本数, 所用方法)
    """
    trs = true_ranges(rows)
    if len(trs) < period:
        return (sum(trs) / len(trs) if trs else 0.0), len(trs), f"{method}(不足{period}根)"
    if method == "sma":
        return sum(trs[-period:]) / period, period, f"SMA{period}"
    # Wilder：首值取前 period 根均值，之后 ATR = (ATR_prev*(n-1) + TR) / n
    a = sum(trs[:period]) / period
    for t in trs[period:]:
        a = (a * (period - 1) + t) / period
    return a, len(trs), f"Wilder{period}"


def atr_scaled_from_rows(rows, style="swing", period=14):
    """
    从 K 线行按交易风格给出 ATR（元组版，返回 (值, 样本数, 方法说明)）

    ⚠ 原名 atr_by_style，与下方「按 symbol 查实测库」的同名函数签名冲突，
      在 Python 3.10 上会被静默覆盖（3.11+ 直接报错）。已改名以消除歧义。

    折算：日线 ATR 为基准；日内用 √4 折算，趋势用 √5 放大。
    ⚠ 均为近似 —— 真实小时线 ATR 请用 atr_by_style(symbol)，它优先读实测库。
    """
    a, n, m = atr(rows, period)
    if a <= 0:
        return 0.0, n, m
    if style == "intraday":
        # 一个完整交易日含夜盘约 8 小时，用 sqrt(4) 折算到 ~2 小时尺度
        scaled = a / (4 ** 0.5)
        return scaled, n, f"{m}÷√4≈日内尺度(近似)"
    if style == "trend":
        return a * (5 ** 0.5), n, f"{m}×√5≈周度尺度(近似)"
    return a, n, m


def atr_series(rows, period=14):
    """返回 [(date, atr)]，用于观察波动率变化"""
    trs = true_ranges(rows)
    out = []
    if len(trs) < period:
        return out
    a = sum(trs[:period]) / period
    dates = [r["date"] for r in rows if float(r.get("high") or 0) > 0]
    if len(dates) > period:
        out.append((dates[period], a))
    for i in range(period, len(trs)):
        a = (a * (period - 1) + trs[i]) / period
        if i < len(dates):
            out.append((dates[i], a))
    return out


def atr_percentile(rows, period=14):
    """当前 ATR 在其历史分布中的分位（判断波动率高低）"""
    s = atr_series(rows, period)
    if len(s) < 60:
        return None
    vals = [v for _, v in s]
    cur = vals[-1]
    below = sum(1 for v in vals if v <= cur)
    return dict(current=cur, pct=below / len(vals), n=len(vals),
                min=min(vals), max=max(vals),
                median=sorted(vals)[len(vals) // 2])


# ---------------------------------------------------------------- 分周期 ATR
ATR_DB = os.path.join(DATA_DIR, "atr_by_tf.json")

# 风格 → 使用的周期
STYLE_TF = {"intraday": "m60", "swing": "daily", "trend": "daily"}
TF_LABEL = {"daily": "日线", "m60": "60分钟", "m15": "15分钟", "m5": "5分钟"}


def atr_for_tf(symbol, tf="daily", period=14, method="wilder"):
    """计算指定周期的真实 ATR。tf: daily / m60 / m15 / m5"""
    if tf == "daily":
        rows = load(symbol)
        key = "close"
    else:
        p = int(tf[1:])
        rows = load_min(symbol, p)
        key = "close"
    if not rows:
        return None
    trs, prev = [], None
    for r in rows:
        try:
            h, l, c = float(r["high"]), float(r["low"]), float(r[key])
        except (KeyError, ValueError):
            continue
        if h <= 0 or l <= 0:
            continue
        base = prev if prev is not None else c
        trs.append(max(h - l, abs(h - base), abs(l - base)))
        prev = c
    if len(trs) < period:
        if not trs:
            return None
        return dict(value=sum(trs) / len(trs), n=len(trs),
                    method=f"SMA{len(trs)}(不足{period}根)")
    if method == "sma":
        v = sum(trs[-period:]) / period
    else:
        v = sum(trs[:period]) / period
        for t in trs[period:]:
            v = (v * (period - 1) + t) / period
    last = float(rows[-1][key]) if rows else 0
    return dict(value=v, n=len(trs), method=f"Wilder{period}",
                last=last, atr_pct=(v / last if last else 0))


def rebuild_atr(symbols=None, periods=(5, 15, 60), verbose=True):
    """
    批量重建分周期 ATR 库：data/atr_by_tf.json
    对每品种计算 daily + 各分钟周期
    """
    import universe as U
    symbols = list(symbols or U.ALL.keys())
    db = {}
    if os.path.exists(ATR_DB):
        try:
            db = json.load(open(ATR_DB, encoding="utf-8"))
        except Exception:
            db = {}
    ok = fail = 0
    for sym in symbols:
        entry = db.get(sym, {})
        e = atr_for_tf(f"{sym}0", "daily")
        if e:
            entry["daily"] = e
            ok += 1
        for p in periods:
            e2 = atr_for_tf(f"{sym}0", f"m{p}")
            if e2:
                entry[f"m{p}"] = e2
        if entry:
            entry["updated"] = now().strftime("%Y-%m-%d %H:%M")
            db[sym] = entry
        else:
            fail += 1
        if verbose and e:
            d = entry.get("daily", {})
            m60 = entry.get("m60", {})
            print(f"  {sym:4} 日线ATR {d.get('value', 0):>10,.1f} "
                  f"({d.get('atr_pct', 0)*100:>5.2f}%)  "
                  f"60分ATR {m60.get('value', 0):>9,.1f}")
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(ATR_DB, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1)
    return dict(ok=ok, fail=fail, path=ATR_DB)


_ATR_TOUCHED = set()   # 进程内节流：同一品种只检查一次


def _atr_stale(entry):
    """该品种 ATR 条目是否陈旧（默认 >7 天）。"""
    stamp = (entry or {}).get("updated")
    if not stamp:
        return True
    try:
        import datetime as _dt
        d = _dt.datetime.strptime(str(stamp)[:19], "%Y-%m-%d %H:%M")
        return (_dt.datetime.now() - d).days > 7
    except Exception:
        return True


def _auto_rebuild_atr(symbol):
    """
    按需保鲜：只重建被调用的那一个品种，不遍历全量（全量约 20s，太重）。

    ⚠ 与 correlation 的自动保鲜同思路：陈旧才重建、按天节流、
      失败静默回退旧值。关闭 auto_cache 则完全不动。
    """
    try:
        import engine as E
        if not E.load_config().get("auto_cache", True):
            return
    except Exception:
        return
    # 文件级节流：每天最多重建一次。每个 ni.py 调用都是新进程，
    # 只靠进程内 set 会让回归里几十条命令各触发一遍，全量约 20s → 超时。
    try:
        import datetime as _dt
        flag = os.path.join(DATA_DIR, ".atr_autocheck")
        today = _dt.datetime.now().strftime("%Y-%m-%d")
        if os.path.exists(flag):
            try:
                if open(flag, encoding="utf-8").read().strip() == today:
                    return
            except Exception:
                pass
        with open(flag, "w", encoding="utf-8") as f:
            f.write(today)
    except Exception:
        pass
    try:
        base = symbol[:-1] if symbol.endswith("0") else symbol
        if not os.path.exists(ATR_DB):
            return
        db = json.load(open(ATR_DB, encoding="utf-8"))
        entry = db.get(base, {})
        if not _atr_stale(entry):
            return
        e = atr_for_tf(f"{base}0", "daily")
        if not e:
            return
        entry["daily"] = e
        for _p in (5, 15, 60):
            e2 = atr_for_tf(f"{base}0", f"m{_p}")
            if e2:
                entry[f"m{_p}"] = e2
        entry["updated"] = now().strftime("%Y-%m-%d %H:%M")
        db[base] = entry
        with open(ATR_DB, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def load_atr_tf(symbol):
    if not os.path.exists(ATR_DB):
        return {}
    try:
        db = json.load(open(ATR_DB, encoding="utf-8"))
    except Exception:
        return {}
    # 按需保鲜：每个品种每进程只检查一次，避免重复开销
    if symbol not in _ATR_TOUCHED:
        _ATR_TOUCHED.add(symbol)
        try:
            _auto_rebuild_atr(symbol)
            db = json.load(open(ATR_DB, encoding="utf-8"))
        except Exception:
            pass
    return db.get(symbol, {})


def atr_by_style(symbol, style="swing", fallback_rows=None):
    """
    按风格返回真实 ATR（优先实测库，无则回退估算）
    返回 dict(value, tf, source, note)
    """
    db = load_atr_tf(symbol)
    tf = STYLE_TF.get(style, "daily")
    e = db.get(tf)
    # ⚠ atr_by_tf.json 是静态库，日线更新后它不会自动跟着变
    #   （实测：库停在 09-19 而日线已到 10-16，于是 atr 命令给 2,098.8、
    #    tech / levels / history 给 2,039，差 3%~7%，按哪个设止损都不一样）。
    #   daily 一律以本地日线库实时算，让 tech / levels / atr / stress / plan 同源。
    if tf == "daily":
        _rows = fallback_rows
        if _rows is None:
            _rows = load(f"{symbol}0")
        if _rows and len(_rows) >= 20:
            try:
                a14, n14, m = atr(_rows, 14)
                if a14 > 0:
                    e = dict(value=a14, n=n14, method=m)
            except Exception:
                pass
    if e:
        v = e["value"]
        note = f"实测 {TF_LABEL.get(tf, tf)} ATR（{e['method']}，{e['n']} 根）"
        if style == "trend":
            # 趋势持仓跨周，用日线 ATR 按 √5 放大到周度
            v2 = v * (5 ** 0.5)
            return dict(value=v2, tf="daily×√5", source="实测",
                        note=f"{note} × √5 ≈ 周度尺度")
        return dict(value=v, tf=tf, source="实测", note=note)
    # 回退：用内置 atr_pct 估算
    import engine as E
    import universe as U
    v = U.ALL.get(symbol, {})
    px = U.REF_PRICE.get(symbol) or 0
    est = px * v.get("atr_pct", 0.01)
    return dict(value=est, tf="estimate", source="估算",
                note="无实测数据，按内置 atr_pct 估算 —— 建议先跑 history --do update")


def compare_atr_scaling(symbol="NI"):
    """
    对比「真实日内 ATR」与「日线 ATR ÷ √N 近似」的差异
    这是本模块最有价值的一步：验证折算近似是否可靠
    """
    db = load_atr_tf(symbol)
    out = []
    daily = db.get("daily", {}).get("value")
    for tf, label in [("m60", "60分"), ("m15", "15分"), ("m5", "5分")]:
        e = db.get(tf)
        if not e or not daily:
            continue
        p = int(tf[1:])
        # 一个完整交易日（含夜盘）约 8 小时 = 480 分钟 → 该周期根数
        bars_per_day = 480 / p
        # 独立时段近似：日ATR ÷ √根数
        approx = daily / (bars_per_day ** 0.5)
        real = e["value"]
        err = (real - approx) / approx * 100 if approx else 0
        out.append(dict(tf=tf, label=label, real=real, approx=approx,
                        err_pct=err, bars_per_day=bars_per_day,
                        implied_ratio=(daily / real) ** 2 if real else 0))
    return out


# ---------------------------------------------------------------- 合约月份
def month_codes(base_year=None):
    """
    生成可能的合约月份代码（YYMM）。
    商品期货主力通常为 1/5/9 月（部分品种逐月），此处生成未来 14 个月全部。
    """
    y = base_year or now().year
    out = []
    yy = y % 100
    for i in range(0, 26):
        mm = (now().month - 1 + i) % 12 + 1
        yr = yy + (now().month - 1 + i) // 12
        out.append(f"{yr:02d}{mm:02d}")
    # 去重保序
    seen, res = set(), []
    for c in out:
        if c not in seen:
            seen.add(c)
            res.append(c)
    return res


def probe_contracts(symbol_base, months=None, timeout=12):
    """
    探测某品种哪些月份合约真实存在，返回 [(code, name, last, oi, volume)]
    按持仓量降序 —— 持仓量最大者即主力合约
    """
    months = months or month_codes()
    codes = [f"{symbol_base}{m}" for m in months]
    out = []
    for i in range(0, len(codes), 10):
        grp = codes[i:i + 10]
        url = "https://hq.sinajs.cn/list=" + ",".join(f"nf_{c}" for c in grp)
        try:
            d = _get(url, timeout)
            for line in d.strip().split("\n"):
                if '="' not in line:
                    continue
                tag = line.split('="')[0].replace("var hq_str_nf_", "").strip()
                body = line.split('="')[1].rstrip('";\n')
                f = body.split(",")
                if len(f) < 18:
                    continue
                # ★ 商品与金融期货字段布局不同：
                #   商品 last=f[8] oi=f[13] vol=f[14] 昨结=f[10] 名称=f[0]
                #   金融 last=f[3] oi=f[6]  vol=f[4]  昨结=f[13] 无名称
                is_fin = len(f) >= 40 and f[0].replace(".", "").isdigit()
                try:
                    if is_fin:
                        last, oi, vol = float(f[3]), float(f[6]), float(f[4])
                        name, ps = tag, float(f[13] or 0)
                    else:
                        if not f[0]:
                            continue
                        last, oi, vol = float(f[8]), float(f[13]), float(f[14])
                        name, ps = f[0], float(f[10] or 0)
                except (ValueError, IndexError):
                    continue
                if last <= 0:
                    continue
                out.append(dict(code=tag, name=name, last=last, oi=oi,
                                volume=vol, prev_settle=ps))
        except Exception:
            continue
    return sorted(out, key=lambda x: -x["oi"])


def main_contract(symbol_base, timeout=12):
    """主力合约 = 持仓量最大的真实合约"""
    cs = probe_contracts(symbol_base, timeout=timeout)
    if not cs:
        return None, []
    return cs[0], cs


def save_contracts(symbol_base, cs):
    db = {}
    if os.path.exists(CONTRACT_FILE):
        with open(CONTRACT_FILE, "r", encoding="utf-8") as f:
            db = json.load(f)
    db[symbol_base] = dict(updated=now().strftime("%Y-%m-%d %H:%M"),
                           contracts=cs[:8])
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CONTRACT_FILE, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1)


def load_contracts(symbol_base):
    if not os.path.exists(CONTRACT_FILE):
        return []
    with open(CONTRACT_FILE, "r", encoding="utf-8") as f:
        return json.load(f).get(symbol_base, {}).get("contracts", [])


def _month_of(code, base):
    """从合约代码取交割年月（YYMM → 可比较的整数）"""
    tail = code[len(base):]
    if len(tail) < 4 or not tail.isdigit():
        return 10**9
    yy, mm = int(tail[:2]), int(tail[2:4])
    # 20xx 年：yy<70 视为 20yy
    return (2000 + yy) * 12 + mm


def roll_analysis(symbol_base, cs):
    """
    移仓分析。
    ⚠ 关键：升贴水必须按【交割月份远近】判断，不能按持仓量排序——
      近月合约常因临近交割而持仓下降，排序会把它放到远月之后。
      contango = 远月价 > 近月价 → 多头展期需买更贵的远月，有损耗
    """
    if len(cs) < 2:
        return None
    main = cs[0]
    # ★ 过滤流动性：临近交割的合约成交量枯竭，用它算展期价差没有代表性。
    #   判据：成交量 ≥ 最活跃合约的 5%，或持仓量 ≥ 10%
    top_vol = max((c.get("volume") or 0) for c in cs) or 1
    top_oi = max((c.get("oi") or 0) for c in cs) or 1
    active = [c for c in cs
              if (c.get("volume") or 0) >= top_vol * 0.05
              or (c.get("oi") or 0) >= top_oi * 0.10]
    pool = active if len(active) >= 2 else cs
    # 在活跃合约中按交割月排序，取最近月与次近月
    ordered = sorted(pool, key=lambda c: _month_of(c["code"], symbol_base))
    near, far = ordered[0], ordered[1]
    excluded = [c["code"] for c in cs if c not in pool]
    diff = far["last"] - near["last"]
    pct_ = diff / near["last"] if near["last"] else 0
    contango = diff > 0
    # 展期损耗年化粗估：相邻月价差% × 12（每月展期一次）
    annual = pct_ * 12
    return dict(main=main, near=near, far=far, diff=diff, pct=pct_,
                contango=contango, annual_carry=annual, excluded=excluded,
                note=("远月升水（contango %.2f%%）：多头展期需买入更贵的远月，"
                      "年化展期损耗约 %.1f%%；空头展期反而有收益" % (pct_ * 100, annual * 100)
                      if contango else
                      "远月贴水（backwardation %.2f%%）：多头展期可换到更便宜的远月，"
                      "年化展期收益约 %.1f%%；空头承担展期成本" % (pct_ * 100, -annual * 100)))


# ---------------------------------------------------------------- 到期日
def expiry_date(symbol_base, yymm, exch=None):
    """
    推算合约最后交易日。
    ⚠ 这是规则估算，个别品种有差异，实盘以交易所公告为准。
      上期所(SHFE/INE)：交割月 15 日（遇法定假日顺延）
      大商所(DCE)/郑商所(CZCE)：交割月第 10 个交易日
      中金所(CFFEX)：IF/IH/IC/IM 交割月第三个周五；国债 TF/T/TL/TS 交割月第二个周五
    """
    import calendar
    from datetime import date, timedelta
    import universe as U
    try:
        yy, mm = int(yymm[:2]), int(yymm[2:4])
        year = 2000 + yy if yy < 70 else 1900 + yy
    except (ValueError, IndexError):
        return None
    exch = exch or U.ALL.get(symbol_base, {}).get("exch", "")
    d = None
    if exch == "CFFEX":
        # 第三个周五（国债为第二个周五，此处统一按主流：股指三、国债二）
        if symbol_base in ("T", "TF", "TS", "TL"):
            fridays = [date(year, mm, i) for i in range(1, calendar.monthrange(year, mm)[1] + 1)
                       if date(year, mm, i).weekday() == 4]
            d = fridays[1] if len(fridays) >= 2 else None
        else:
            fridays = [date(year, mm, i) for i in range(1, calendar.monthrange(year, mm)[1] + 1)
                       if date(year, mm, i).weekday() == 4]
            d = fridays[2] if len(fridays) >= 3 else None
    elif exch in ("DCE", "CZCE"):
        # 第 10 个交易日：从月初起跳过周末（不含法定假日，故约 14 自然日）
        d = date(year, mm, 1)
        n = 0
        while n < 10:
            if d.weekday() < 5:
                n += 1
            if n < 10:
                d += timedelta(days=1)
    else:
        # SHFE / INE：15 日，遇周末顺延
        d = date(year, mm, 15)
        while d.weekday() >= 5:
            d += timedelta(days=1)
    return d.isoformat() if d else None


def expiry_info(symbol_base, timeout=12):
    """给主力与次主力合约的到期信息，供移仓提醒"""
    from datetime import date
    main, cs = main_contract(symbol_base, timeout)
    if not cs:
        return None
    today = date.today()
    out = []
    for c in cs[:4]:
        tail = c["code"][len(symbol_base):]
        d = expiry_date(symbol_base, tail)
        if not d:
            continue
        try:
            days = (date.fromisoformat(d) - today).days
        except ValueError:
            continue
        out.append(dict(code=c["code"], expiry=d, days=days, oi=c.get("oi", 0),
                        is_main=(c["code"] == main["code"])))
    return dict(main=main["code"], contracts=out)


# ---------------------------------------------------------------- 统计摘要
def summarize(symbol):
    rows = load(symbol)
    if not rows:
        return None
    a, n, m = atr(rows, 14)
    p = atr_percentile(rows, 14)
    closes = [float(r["close"]) for r in rows if float(r["close"]) > 0]
    rets = []
    for i in range(1, len(closes)):
        if closes[i - 1] > 0:
            rets.append(closes[i] / closes[i - 1] - 1)
    vol = (sum((x - sum(rets) / len(rets)) ** 2 for x in rets) / len(rets)) ** 0.5 if rets else 0
    return dict(symbol=symbol, n=len(rows), start=rows[0]["date"],
                end=rows[-1]["date"], last=closes[-1] if closes else 0,
                atr=a, atr_method=m, atr_pctile=p,
                daily_vol=vol, annual_vol=vol * (252 ** 0.5),
                max_drawdown=_mdd(closes))


def _mdd(closes):
    peak, dd = closes[0] if closes else 0, 0.0
    for c in closes:
        peak = max(peak, c)
        dd = min(dd, (c - peak) / peak if peak else 0)
    return dd


# ==========================================================================
#  未来数据防护
# --------------------------------------------------------------------------
#  背景：数据源偶发返回带未来日期的 K 线（实测 NI0/SS0 出现 2026-10-19，
#        而当天是 10-17）。这些 bar 有完整 OHLC/成交量/持仓，看起来像真数据，
#        会被当作"最新价"和"最后一根 TR"，直接污染：
#          · ATR → 止损宽度偏宽 6.3%（实测）
#          · 最新价 / 关键价位 / 唐奇安上下轨全部偏移
#          · 更隐蔽的危害：末条是未来日期 → 「距今天数」恒为负
#            → 自动保鲜的 `age > 7` 条件永不成立 → 之后永远不再重建
#  策略：读取时截断（防御）+ 显式清理落盘（根治，带备份）
# ==========================================================================

# 开关：环境变量 NI_FUTURE_GUARD=0 可关闭（排查数据源问题用）
FUTURE_GUARD = os.environ.get("NI_FUTURE_GUARD", "1") != "0"

# 记录被截断的条数，供上层提示（键=文件路径，值=条数）
_PURGED = {}


def today_str():
    """本地时区的今天，YYYY-MM-DD。"""
    return now().strftime("%Y-%m-%d")


def _bar_key(row):
    """取 bar 的日期部分（日线是 date，分钟线是 datetime）。"""
    s = row.get("date") or row.get("datetime") or ""
    return (s or "")[:10]


def purge_future(rows, key=""):
    """
    剔除日期 > 今天的 bar。返回 (清洗后 rows, 被剔除条数)。
    容错：日期无法解析的行一律保留（不误删）。
    """
    if not rows or not FUTURE_GUARD:
        return rows, 0
    t = today_str()
    keep, cut = [], 0
    for r in rows:
        d = _bar_key(r)
        if d and d > t:          # 'YYYY-MM-DD' 可直接字典序比较
            cut += 1
            continue
        keep.append(r)
    if cut and key:
        _PURGED[key] = _PURGED.get(key, 0) + cut
    return keep, cut


def purge_report():
    """返回并清空本进程累计的截断记录 {路径: 条数}。"""
    global _PURGED
    r = dict(_PURGED)
    _PURGED = {}
    return r


def _scan_one(path, key="date"):
    """扫描单个 csv，返回 (末条日期, 未来条数, 总条数)。"""
    import csv as _c
    if not os.path.exists(path):
        return None, 0, 0
    t = today_str()
    last, fut, n = None, 0, 0
    with open(path, "r", encoding="utf-8") as f:
        for row in _c.DictReader(f):
            n += 1
            d = (row.get(key) or "")[:10]
            if d:
                last = d
                if d > t:
                    fut += 1
    return last, fut, n


def scan_future(symbols=None):
    """
    扫描本地历史文件，找出含未来日期 bar 的文件。
    返回 {文件名: dict(last, future, n)}
    """
    out = {}
    if not os.path.isdir(HIST_DIR):
        return out
    for fn in sorted(os.listdir(HIST_DIR)):
        if not fn.endswith(".csv"):
            continue
        if symbols and not any(fn.startswith(s + ".") or fn.startswith(s + "_")
                               for s in symbols):
            continue
        key = "datetime" if "_m" in fn else "date"
        last, fut, n = _scan_one(os.path.join(HIST_DIR, fn), key)
        if fut:
            out[fn] = dict(last=last, future=fut, n=n)
    return out


def purge_future_files(backup=True):
    """
    落盘清理：把含未来 bar 的 csv 重写（剔除未来行）。
    ⚠ 会改写 data/history/ 下的文件，默认先备份。
    返回 dict(files, rows, backed_up, err)
    """
    import shutil
    found = scan_future()
    if not found:
        return dict(files=0, rows=0, backed_up=0, err=None)
    t = today_str()
    tot_rows, backed = 0, 0
    bak_dir = os.path.join(DATA_DIR, "backup_future")
    for fn in found:
        p = os.path.join(HIST_DIR, fn)
        key = "datetime" if "_m" in fn else "date"
        import csv as _c
        try:
            with open(p, "r", encoding="utf-8") as f:
                rdr = _c.DictReader(f)
                fields = rdr.fieldnames or []
                rows = list(rdr)
            keep = [r for r in rows if ((r.get(key) or "")[:10] or "") <= t]
            cut = len(rows) - len(keep)
            if cut <= 0:
                continue
            if backup:
                os.makedirs(bak_dir, exist_ok=True)
                shutil.copy2(p, os.path.join(bak_dir, fn))
                backed += 1
            with open(p, "w", encoding="utf-8", newline="") as f:
                w = _c.DictWriter(f, fieldnames=fields)
                w.writeheader()
                w.writerows(keep)
            tot_rows += cut
        except Exception as e:
            return dict(files=len(found), rows=tot_rows, backed_up=backed,
                        err=f"{fn}: {type(e).__name__} {e}")
    return dict(files=len(found), rows=tot_rows, backed_up=backed, err=None)


def zombie_symbols(days=30, symbols=None):
    """
    找出日线超 N 天未更新的「僵尸品种」（如 WR0 线材停更 38 天）。
    用死数据参与 tech-scan / scan / corr 会产出假信号，应排除。
    返回 [(symbol, last_date, age_days)]
    """
    out = []
    t = now()
    pool = symbols or list(getattr(U, "ALL", {}).keys())
    for s in pool:
        # U.ALL 的键不带后缀（如 'WR'），落盘文件名是 'WR0.csv'
        p = os.path.join(HIST_DIR, f"{s}.csv")
        if not os.path.exists(p):
            p = os.path.join(HIST_DIR, f"{s}0.csv")
        last, fut, n = _scan_one(p, "date")
        if not last or n == 0:
            continue
        try:
            d = datetime.strptime(last, "%Y-%m-%d")
            age = (t.date() - d.date()).days
        except Exception:
            continue
        if age >= days:
            out.append((s, last, age))
    return sorted(out, key=lambda x: -x[2])
