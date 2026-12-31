# -*- coding: utf-8 -*-
"""
EDB / 新浪 历史数据接入（tqsdk 免费额度之外的补充源）
======================================================

为什么要这个模块
----------------
tqsdk trial 有两个硬限制：
  1. 每序列最多 8000 根（5 分钟线只够 2.7 个月）
  2. trial 到期后分钟线、盘口、合约表全部失效

本模块走两条路，绕开 tqsdk：

  EDB   https://edb.shinnytech.com/md/kline
        免登录、HTTPS 直接返回 CSV。日线可取任意历史区间，
        分钟线为 1 分钟粒度（更长周期需本地合成）。
        这是 trial 到期后的主力日线来源。

  新浪  项目已在用的源（history.fetch_min / fetch_daily）
        直接给 5/15/30/60 分钟，无需合成。
        实测：与 tqsdk 落盘网格完全同相，可安全合并进现有库。

命令
----
    python edb.py probe                      探测 EDB 可用性与返回格式
    python edb.py update --symbol NI2612 --periods daily
    python edb.py update --symbol NI0 --periods 5,15,60
    python edb.py update --symbol NI0 --periods daily --start 2023-01-01
    python edb.py update --only NI,SS --periods daily        批量
    python edb.py update --symbol NI0 --periods 60 --dry-run 只看不写

设计原则（与 tq.py 一致）
------------------------
  1. 只读优先：只写 data/history 下的行情 CSV，不碰任何交易状态
  2. 失败可诊断：任何一步出错都打印明确原因
  3. 不污染：分钟线合并前校验网格相位，与现有文件冲突则拒绝写入
"""

import os
import io
import sys
import csv
import json
import argparse
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import safeio
    safeio.install()
except Exception:
    pass

# 输出编码保护：Windows 重定向时 stdout 降级为 gbk 会抛 UnicodeEncodeError
try:
    import requests
except Exception:
    requests = None


EDB_BASE = "https://edb.shinnytech.com/md/kline"

# EDB 的 period 单位是「秒」
EDB_PERIOD_DAILY = 86400
EDB_PERIOD_MIN1 = 60

# EDB 免费用户分钟线窗口（天）。实测 403 提示「近一年」，留 5 天余量。
EDB_MIN_DAYS = 360

# 新浪支持的分钟周期（history.MIN_PERIODS）
SINA_PERIODS = (5, 15, 30, 60)

# EDB 分钟线标签是「区间内最后一根 1 分钟线的起点」，而项目既有库
# （tqsdk / 新浪）用「区间右端点」，两者恒定相差 1 分钟。实测相位：
#   5min   EDB 04,09,...,59      现有 00,05,...,55
#   15min  EDB 14,29,44,59       现有 00,15,30,45
#   30min  EDB 29,59             现有 00,15,30,45
# 统一 +1 分钟后即可对齐。60min 按整点半点切分，+1 后仍会多出
# 11:30 / 14:30 这类相位，所以 60 分钟仍可能被护栏拒绝。
EDB_PHASE_FIX = 1

LINE = "=" * 76
SUB = "-" * 76


def _line(ch="="):
    return ch * 76


def _head(title):
    print("\n" + _line())
    print("  %s" % title)
    print(_line())


# ---------------------------------------------------------------- 代码转换

def to_tq_symbol(symbol, main=False):
    """
    项目代码 -> 天勤代码（EDB 与 tqsdk 通用）

    NI2612 -> SHFE.ni2612
    NI0    -> KQ.m@SHFE.ni   （主连）
    """
    try:
        import tq_bridge as B
        return B.symbol_to_tq(symbol, main=main)
    except Exception:
        # tq_bridge 不可用时退化为简单推断
        s = (symbol or "").strip().upper()
        ex = _guess_exchange(s)
        if s.endswith("0"):
            return "KQ.m@%s.%s" % (ex, s[:-1].lower())
        return "%s.%s" % (ex, s.lower())


def _guess_exchange(sym):
    """交易所推断（仅在 tq_bridge 不可用时的兜底）"""
    base = "".join(ch for ch in (sym or "") if ch.isalpha()).upper()
    table = {
        "NI": "SHFE", "SS": "SHFE", "CU": "SHFE", "AL": "SHFE", "ZN": "SHFE",
        "AU": "SHFE", "AG": "SHFE", "RB": "SHFE", "HC": "SHFE", "BU": "SHFE",
        "RU": "SHFE", "FU": "SHFE", "WR": "SHFE", "SN": "SHFE", "SP": "SHFE",
        "M": "DCE", "Y": "DCE", "P": "DCE", "C": "DCE", "CS": "DCE",
        "JD": "DCE", "A": "DCE", "B": "DCE", "L": "DCE", "V": "DCE",
        "PP": "DCE", "J": "DCE", "JM": "DCE", "I": "DCE", "EG": "DCE",
        "CF": "CZCE", "SR": "CZCE", "TA": "CZCE", "MA": "CZCE", "FG": "CZCE",
        "OI": "CZCE", "RM": "CZCE", "ZC": "CZCE", "SF": "CZCE", "SM": "CZCE",
        "AP": "CZCE", "CJ": "CZCE", "UR": "CZCE", "SA": "CZCE", "PK": "CZCE",
        "SC": "INE", "NR": "INE", "LU": "INE", "BC": "INE",
    }
    return table.get(base, "SHFE")


# ---------------------------------------------------------------- EDB 抓取

def _edb_min_start():
    """
    EDB 免费用户分钟线仅开放「近一年」（实测 403 报文原话：
    「免费用户仅可以访问日线数据和近一年的分钟线数据」）。
    留 5 天余量，取 360 天前作为起点。
    """
    d = dt.datetime.now() - dt.timedelta(days=EDB_MIN_DAYS)
    return d.strftime("%Y-%m-%d %H:%M:%S")


def edb_fetch(tq_symbol, period=EDB_PERIOD_DAILY, start=None, end=None,
              timeout=40):
    """
    从 EDB 拉取 K 线。返回 (ok, df_or_errormsg, raw_head)

    period: 秒。86400=日线，60=1分钟
    start/end: 'YYYY-MM-DD HH:MM:SS' 或 'YYYY-MM-DD'

    ⚠ EDB 的返回列名在沙盒环境未能实测（网关策略拦截），
      因此这里做了列名自适应（见 _norm_df），并用 probe 命令供本机确认。
    """
    if requests is None:
        return False, "requests 未安装：pip install requests", ""

    params = {"symbol": tq_symbol, "period": int(period)}
    if start:
        params["start_time"] = _norm_dt(start)
    if end:
        params["end_time"] = _norm_dt(end)

    # 免费用户分钟线只给近一年：未指定起点时主动收窄，否则整单 403
    if int(period) != EDB_PERIOD_DAILY and not start:
        params["start_time"] = _edb_min_start()

    try:
        r = requests.get(EDB_BASE, params=params, timeout=timeout,
                         headers={"User-Agent": "ni-system/1.0"})
    except Exception as e:
        return False, "网络请求失败：%s" % e, ""

    if r.status_code != 200:
        txt = r.text or ""
        # 起点早于近一年会被整体拒绝；带上了就再收窄重试一次
        if (r.status_code == 403 and int(period) != EDB_PERIOD_DAILY
                and ("近一年" in txt or "分钟线" in txt)):
            p2 = dict(params)
            p2["start_time"] = _edb_min_start()
            try:
                r = requests.get(EDB_BASE, params=p2, timeout=timeout,
                                 headers={"User-Agent": "ni-system/1.0"})
            except Exception:
                pass
        if r.status_code != 200:
            return (False,
                    "HTTP %s：%s" % (r.status_code, (r.text or "")[:200]),
                    (r.text or "")[:200])

    text = r.text or ""
    if not text.strip():
        return False, "返回空内容", ""

    head = text[:300]
    # 非 CSV（例如网关 JSON 错误）直接暴露
    first = text.strip()[:1]
    if first in ("{", "<"):
        return False, "返回非 CSV（可能被网关拦截）：%s" % head, head

    try:
        import pandas as pd
        import io
        df = pd.read_csv(io.StringIO(text))
    except Exception as e:
        return False, "CSV 解析失败：%s；原始头部：%s" % (e, head), head

    df = _norm_df(df)
    if df is None:
        return False, "无法识别返回列名：%s" % head, head
    return True, df, head


def _norm_dt(s):
    """'2026-01-01' -> '2026-01-01 00:00:00'"""
    s = (s or "").strip()
    if len(s) == 10:
        return s + " 00:00:00"
    return s


# 列名别名（兼容中英文与大小写多种写法）
# ⚠ datetime_nano 是实测确认的 EDB 实际列名（纳秒时间戳），勿删
_ALIAS = {
    "datetime": ("datetime_nano", "datetime_ns", "dt_nano", "datetime",
                 "time", "date", "日期", "时间"),
    "open": ("open", "o", "开盘", "开盘价"),
    "high": ("high", "h", "最高", "最高价"),
    "low": ("low", "l", "最低", "最低价"),
    "close": ("close", "c", "收盘", "收盘价"),
    "volume": ("volume", "vol", "v", "成交量"),
    "oi": ("oi", "open_interest", "close_oi", "持仓量", "持仓"),
    "settle": ("settle", "settlement", "结算", "结算价"),
}


def _norm_df(df):
    """把任意写法的列名映射到标准名；失败返回 None"""
    if df is None or len(df.columns) == 0:
        return None
    lower = {str(c).strip().lower(): c for c in df.columns}
    rename = {}
    for std, names in _ALIAS.items():
        for n in names:
            if n.lower() in lower:
                rename[lower[n.lower()]] = std
                break
    if "datetime" not in rename.values() or "close" not in rename.values():
        return None
    df = df.rename(columns=rename)
    keep = [c for c in ("datetime", "open", "high", "low", "close",
                        "volume", "oi", "settle") if c in df.columns]
    return df[keep]


# ---------------------------------------------------------------- 落盘

def _merge_daily(symbol, rows):
    """复用 tq_bridge 的日线合并，保证与 ni.py 读取格式完全一致"""
    import tq_bridge as B
    return B._merge_daily(symbol, rows)


def _merge_min(symbol, period, rows):
    import tq_bridge as B
    return B._merge_min(symbol, period, rows)


def _dry_merge(symbol, period, rows, minute=True):
    """
    演练用：在内存中试算合并结果，不写盘。

    ⚠ 之前 dry-run 直接把 len(rows)（源返回行数）当作「合并后总数」
      返回，导致打印出「本地 8527 -> 1023」，看上去像会丢掉 7000 根
      历史，实则真实合并走 _merge_min —— 按 datetime 做增量 union，
      历史一根不丢。这里复刻同样的合并逻辑用于试算，让演练数字可信。
    """
    p = (os.path.join(_hist_dir(), "%s.csv" % symbol) if not minute
         else os.path.join(_hist_dir(), "%s_m%s.csv" % (symbol, period)))
    old = {}
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    k = r.get("datetime")
                    if k:
                        old[k] = r
        except Exception:
            pass

    added = changed = 0
    for r in rows:
        k = r.get("datetime")
        if not k:
            continue
        if k not in old:
            old[k] = r
            added += 1
        else:
            o = old[k]
            try:
                if abs(float(o.get("close", 0)) - float(r.get("close", 0))) > 1e-9:
                    changed += 1
            except Exception:
                pass
    return len(old), added, changed


def _hist_dir():
    try:
        from history import HIST_DIR
        return HIST_DIR
    except Exception:
        return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "data", "history")


def _existing_min_phase(symbol, period):
    """
    读现有分钟线文件的「分钟相位」集合，用于校验新数据是否同相。
    返回 set()，文件不存在时返回 None。
    """
    p = os.path.join(_hist_dir(), "%s_m%s.csv" % (symbol, period))
    if not os.path.exists(p):
        return None
    ph = set()
    try:
        with open(p, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                d = r.get("datetime") or ""
                if len(d) >= 16:
                    ph.add(d[14:16])
    except Exception:
        return None
    return ph


def _check_phase(symbol, period, rows):
    """
    校验新数据网格与现有文件是否一致。

    不同来源的分钟线网格可能不同相（例如 tqsdk 按交易时段切分，
    会出现 11:15 / 14:15 这类相位）。若盲目合并，会产生大量
    时间戳不同但时段重合的行，污染历史库。所以冲突时拒绝写入。
    """
    old = _existing_min_phase(symbol, period)
    if old is None or not rows:
        return True, ""
    new = set()
    for r in rows:
        d = r.get("datetime") or ""
        if len(d) >= 16:
            new.add(d[14:16])
    if not new:
        return True, ""
    if new <= old:
        return True, ""
    extra = sorted(new - old)
    return False, ("新数据出现现有文件没有的时间相位 %s（现有：%s）"
                   % (",".join(extra), ",".join(sorted(old))))


def _fmt_dt(v, minute):
    """
    把任意写法的时间戳统一成 'YYYY-MM-DD HH:MM:SS'（分钟）或 'YYYY-MM-DD'（日线）。

    EDB 实测返回 datetime_nano：纳秒整数，且为北京时间当日的 00:00:00
    （例 1765814400000000000 -> 2025-12-16）。这里按位数自动判定单位，
    并统一加 8 小时换算到北京时间，避免整日偏移。
    """
    s = str(v).strip() if v is not None else ""
    if not s or s.lower() in ("nan", "none"):
        return ""
    try:
        num = float(s)
    except Exception:
        num = None
    if num is not None and num > 1e11:
        n = int(num)
        if n > 1e17:        # 纳秒
            n //= 1000000000
        elif n > 1e14:      # 微秒
            n //= 1000000
        elif n > 1e11:      # 毫秒
            n //= 1000
        try:
            d = (dt.datetime.fromtimestamp(n, dt.timezone.utc)
                 + dt.timedelta(hours=8)).replace(tzinfo=None)
        except Exception:
            return ""
        return d.strftime("%Y-%m-%d %H:%M:%S") if minute else d.strftime("%Y-%m-%d")
    s = s.replace("/", "-").strip()
    if len(s) > 19:
        s = s[:19]
    return s


def _rows_from_df(df, minute):
    """DataFrame -> 落盘行（与 tq_bridge.to_daily_rows / to_min_rows 同构）"""
    rows = []
    if df is None:
        return rows
    import math
    for _, r in df.iterrows():
        try:
            t = _fmt_dt(r.get("datetime"), minute)
            if not t:
                continue
            if len(t) == 10 and minute:
                t = t + " 00:00:00"
            if minute:
                row = {
                    "datetime": t,
                    "open": float(r.get("open")), "high": float(r.get("high")),
                    "low": float(r.get("low")), "close": float(r.get("close")),
                    "volume": float(r.get("volume") or 0),
                    "oi": float(r.get("oi") or 0),
                }
            else:
                row = {
                    "date": t[:10],
                    "open": float(r.get("open")), "high": float(r.get("high")),
                    "low": float(r.get("low")), "close": float(r.get("close")),
                    # ⚠ 不要再用 close 兜底 settle：EDB 日线不返回结算价，
                    #    一旦兜底成 close，合并时会把本地真实结算价覆盖成
                    #    收盘价（数据污染）。缺失就给 0，由 _merge_daily 的
                    #    字段防护保留旧值。
                    "settle": float(r.get("settle") or 0),
                    "volume": float(r.get("volume") or 0),
                    "oi": float(r.get("oi") or 0),
                }
            bad = False
            for k in ("open", "high", "low", "close"):
                v = row[k]
                if isinstance(v, float) and (math.isnan(v) or v <= 0):
                    bad = True
            if bad:
                continue
            rows.append(row)
        except Exception:
            continue
    return rows


def _shift_rows(rows, minutes):
    """
    把每行时间戳整体平移 N 分钟（校正不同来源的标签约定差异）。

    ⚠ 只平移标签，不动 OHLC/成交量——相位差异纯粹是「这一根叫什么名字」
    的问题，K 线内容本身是对的。
    """
    if not minutes or not rows:
        return rows
    out = []
    for r in rows:
        d = str(r.get("datetime") or "")
        if len(d) < 16:
            out.append(r)
            continue
        try:
            nd = (dt.datetime.strptime(d[:19], "%Y-%m-%d %H:%M:%S")
                  + dt.timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            out.append(r)
            continue
        nr = dict(r)
        nr["datetime"] = nd
        out.append(nr)
    return out


def _align_phase(symbol, period, rows):
    """
    EDB 分钟线相位对齐。返回 (rows, note, err)。

    先按原相位校验；冲突则按 EDB_PHASE_FIX 平移后重试。成功返回对齐后的
    行与说明，失败返回 err（含已尝试的偏移量，便于诊断）。
    """
    ok, why = _check_phase(symbol, period, rows)
    if ok:
        return rows, "", ""
    for k in (EDB_PHASE_FIX, -EDB_PHASE_FIX):
        cand = _shift_rows(rows, k)
        ok2, _ = _check_phase(symbol, period, cand)
        if ok2:
            return cand, "相位已对齐（%+d 分钟）" % k, ""
    return None, "", ("网格冲突，已拒绝写入：%s（已尝试 %+d 分钟对齐）"
                      % (why, EDB_PHASE_FIX))


def _tmin(t):
    """'YYYY-MM-DD HH:MM:SS' -> 自 epoch 起的分钟数；失败返回 None"""
    try:
        d = dt.datetime.strptime(str(t)[:19], "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None
    return int(d.replace(tzinfo=dt.timezone.utc).timestamp()) // 60


def _resample(rows, per):
    """
    1 分钟行 -> per 分钟行。

    ⚠ 关键：按「连续交易分钟」切段，遇到时间断点（夜盘/日盘交界、休市）
    立刻重开一段，绝不跨段合并——否则会把夜盘尾与日盘头并成一根假 K 线。
    段内不足 per 根的尾巴丢弃，避免生成不完整的、还在形成中的 K 线。
    时间戳取段内最后一根，与项目既有的「结束时间」约定保持一致。
    """
    if per <= 1:
        return rows
    out = []
    buf = []
    prev = None
    for r in rows:
        m = _tmin(r.get("datetime"))
        if m is None:
            buf, prev = [], None
            continue
        if prev is not None and m - prev != 1:
            buf, prev = [], None          # 断点：丢弃不满一段的尾巴
        buf.append(r)
        prev = m
        if len(buf) == per:
            try:
                out.append({
                    "datetime": buf[-1]["datetime"],
                    "open": float(buf[0]["open"]),
                    "high": max(float(x["high"]) for x in buf),
                    "low": min(float(x["low"]) for x in buf),
                    "close": float(buf[-1]["close"]),
                    "volume": sum(float(x.get("volume") or 0) for x in buf),
                    "oi": float(buf[-1].get("oi") or 0),
                })
            except Exception:
                pass
            buf, prev = [], None
    return out


# ---------------------------------------------------------------- 新浪源

def _sina_code(symbol):
    """
    项目代码 -> 新浪接口代码。

    新浪只认连续代码（NI0）；根代码 NI 直接拼进 URL 会返回跳转脚本页
    （实测报 "解析失败：location.href='//sina.com'"）。已带数字的
    NI0/NI2612 原样返回，避免误加成 NI26120。
    """
    s = (symbol or "").strip().upper()
    if "".join(ch for ch in s if ch.isdigit()):
        return s
    return s + "0"


def sina_update(symbol, period, dry_run=False):
    """
    用项目自带的新浪源更新。返回 (total, added, changed, err)

    period: 'daily' 或 5/15/30/60
    """
    try:
        import history as H
    except Exception as e:
        return 0, 0, 0, "history 模块不可用：%s" % e

    try:
        code = _sina_code(symbol)
        if period == "daily":
            before = _count(symbol, "daily")
            rows = H.fetch_daily(code, timeout=40)
            if not rows:
                return 0, 0, 0, "新浪日线返回空"
            if dry_run:
                out = _rows_from_df(_as_df(rows), minute=False)
                return _dry_merge(symbol, "daily", out, minute=False) + ("",)
            out = _rows_from_df(_as_df(rows), minute=False)
            total, added, changed = _merge_daily(symbol, out)
            return total, added, changed, ""
        else:
            if period not in SINA_PERIODS:
                return 0, 0, 0, "新浪不支持 %s 分钟，可选 %s" % (
                    period, list(SINA_PERIODS))
            rows = H.fetch_min(code, period=period, timeout=40)
            if not rows:
                return 0, 0, 0, "新浪分钟线返回空（可能不支持该合约）"
            ok, why = _check_phase(symbol, period, rows)
            if not ok:
                return 0, 0, 0, "网格冲突，已拒绝写入：%s" % why
            if dry_run:
                return _dry_merge(symbol, period, rows, minute=True) + ("",)
            total, added, changed = _merge_min(symbol, period, rows)
            return total, added, changed, ""
    except Exception as e:
        return 0, 0, 0, "新浪抓取失败：%s" % e


def _as_df(rows):
    import pandas as pd
    return pd.DataFrame(rows)


def _count(symbol, period):
    p = os.path.join(_hist_dir(), "%s.csv" % symbol) if period == "daily" \
        else os.path.join(_hist_dir(), "%s_m%s.csv" % (symbol, period))
    if not os.path.exists(p):
        return 0
    try:
        with open(p, "r", encoding="utf-8") as f:
            return sum(1 for _ in csv.DictReader(f))
    except Exception:
        return 0


# ---------------------------------------------------------------- 命令

def cmd_probe(a):
    """
    探测 EDB 是否可用、返回什么格式。

    ⚠ 这是本机验证 EDB 的唯一可靠方式：沙盒环境无法访问
      shinnytech 域名（网关策略 403），所以 EDB 路径未经自动化实测。
    """
    _head("EDB 接口探测")
    print("地址     %s" % EDB_BASE)
    print("代码     %s" % to_tq_symbol(a.symbol, main=a.main))
    print("周期     %s\n" % ("日线(86400)" if a.period == "daily"
                             else "%s 秒" % a.period))

    tq_sym = to_tq_symbol(a.symbol, main=a.main)
    per = EDB_PERIOD_DAILY if a.period == "daily" else int(a.period)
    ok, payload, head = edb_fetch(tq_sym, period=per,
                                  start=a.start, end=a.end)
    if not ok:
        print("✕ %s" % payload)
        print("\n可能原因：")
        print("  1. 本机网络无法访问 edb.shinnytech.com（公司/校园网策略）")
        print("  2. EDB 需要 token 或已调整地址")
        print("  3. 合约代码写法不对（可用 python tq.py contracts 核对）")
        print("\n日线/分钟线仍可走新浪源：python edb.py update --src sina ...")
        return 1

    df = payload
    print("✓ 取到 %d 行，列名：%s" % (len(df), list(df.columns)))
    print("  首行：%s" % (df.iloc[0].to_dict() if len(df) else "-"))
    print("  末行：%s" % (df.iloc[-1].to_dict() if len(df) else "-"))
    print("\n原始头部：")
    print("  %s" % head.replace("\n", "\n  ")[:400])
    return 0


def _parse_periods(s, default="daily"):
    if not s:
        s = default
    out, seen = [], set()
    for x in str(s).split(","):
        x = x.strip().lower()
        if not x or x in seen:
            continue
        seen.add(x)
        if x == "daily":
            out.append("daily")
        elif x.isdigit():
            out.append(int(x))
    return out


def cmd_update(a):
    """拉取并合并历史数据（不依赖 tqsdk）"""
    syms = [a.symbol] if a.symbol else []
    if a.only:
        syms = [x.strip().upper() for x in a.only.split(",") if x.strip()]
        # 根代码 NI -> 连续代码 NI0：日线/分钟线文件都按 NI0.csv 落盘与读取，
        # 写进 NI.csv 会导致 ni.py 读不到，看上去像"更新了但没生效"
        syms = [_sina_code(x) for x in syms]
    if not syms:
        print("需要 --symbol 或 --only")
        return 1

    periods = _parse_periods(a.periods)
    _src_desc = {"auto": "自动（日线 EDB / 分钟线 新浪）",
                 "edb": "EDB", "sina": "新浪"}[a.src]
    _head("数据接入（源：%s）" % _src_desc)
    print("品种     %s" % ", ".join(syms))
    print("周期     %s" % ", ".join(str(p) for p in periods))
    if a.start:
        print("起始     %s" % a.start)
    if a.dry_run:
        print("模式     演练（不写盘）")
    print()

    if getattr(a, "fill_settle", False):
        _head("结算价回填（源：新浪，仅写 settle 字段）")
        ok_n = fail_n = 0
        for sym in syms:
            total, fixed, err = fill_settle(
                sym, dry_run=a.dry_run, timeout=a.timeout)
            if err:
                fail_n += 1
                print("  %-6s ✕ %s" % (sym, err))
            else:
                ok_n += 1
                print("  %-6s ✓ 共 %d 行，回填 %d 行%s"
                      % (sym, total, fixed,
                         "（演练，未写盘）" if a.dry_run else ""))
        print("\n" + _line("-"))
        print("完成 %d 项，失败 %d 项" % (ok_n, fail_n))
        return 0 if fail_n == 0 else 1

    ok_n = fail_n = 0
    for sym in syms:
        for per in periods:
            before = _count(sym, per)
            total, added, changed, err = _do_one(sym, per, a)
            if err:
                fail_n += 1
                print("  %-6s %-6s ✕ %s" % (sym, per, err))
            else:
                ok_n += 1
                print("  %-6s %-6s ✓ 本地 %d -> %d  新增 %d  修改 %d"
                      % (sym, per, before, total, added, changed))

    print("\n" + _line("-"))
    print("完成 %d 项，失败 %d 项" % (ok_n, fail_n))
    return 0 if fail_n == 0 else 1


def _daily_path(symbol):
    return os.path.join(_hist_dir(), "%s.csv" % symbol)


def cmd_audit_settle(a):
    """
    体检日线结算价。

    ⚠ 判据说明（2026-10-22 实测修正）：
      「结算价 == 收盘价」不能作为污染判据——新浪权威源自身在部分
      交易日（长假、极端行情、全天一字）也返回 settle == close，实测
      NI0 有 19 天、SS0 有 43 天，回填后依然是这个数，说明它们本来
      就相等，不是被 close 覆盖。

      真正的污染判据只有两条：
        1. 缺失（settle <= 0）
        2. 越界（settle 落在当日 [low, high] 区间之外）
      结算价是当日成交的加权均价，必然落在当日高低点之间。
    """
    import csv as _csv
    syms = [a.symbol] if a.symbol else []
    if a.only:
        syms = [_sina_code(x.strip().upper())
                for x in a.only.split(",") if x.strip()]
    if not syms:
        syms = ["NI0", "SS0"]
    _head("日线结算价体检")
    print("%-8s %8s %8s %8s %10s %8s  %s" % (
        "品种", "行数", "缺失", "越界", "结算==收盘", "问题占比", "判定"))
    print(_line("-"))
    bad = 0
    for sym in syms:
        p = _daily_path(sym)
        if not os.path.exists(p):
            print("%-8s %8s %8s %8s %10s %8s  %s" % (
                sym, "-", "-", "-", "-", "-", "✕ 无日线文件"))
            continue
        rs = list(_csv.DictReader(open(p, encoding="utf-8")))
        miss = oor = same = 0
        for r in rs:
            try:
                sv = float(r.get("settle") or 0)
            except Exception:
                sv = 0.0
            try:
                cv = float(r.get("close") or 0)
                hi = float(r.get("high") or 0)
                lo = float(r.get("low") or 0)
            except Exception:
                cv = hi = lo = 0.0
            if sv <= 0:
                miss += 1
                continue
            if hi > 0 and lo > 0 and not (lo - 1 <= sv <= hi + 1):
                oor += 1
            if cv > 0 and abs(sv - cv) < 1e-9:
                same += 1
        n = max(1, len(rs))
        prob = miss + oor
        ratio = 100.0 * prob / n
        flag = "✓ 正常" if ratio < 1 else ("⚠ 有缺口" if ratio < 5
                                           else "✕ 问题较多")
        if ratio >= 1:
            bad += 1
        print("%-8s %8d %8d %8d %10d %7.1f%%  %s" % (
            sym, len(rs), miss, oor, same, ratio, flag))
    print(_line("-"))
    if bad:
        print("⚠ %d 个品种存在结算价缺口（缺失或越界）" % bad)
        print("  回填：python edb.py update --only %s --periods daily "
              "--fill-settle" % ",".join(syms))
        print("  注：新浪也无结算价的日期无法回填，属数据本身缺失。")
    else:
        print("✓ 结算价无缺失、无越界")
    print("  「结算==收盘」仅为提示项：新浪权威源同样存在这类日期，"
          "不作为污染判据。")
    return 0


def fill_settle(sym, dry_run=False, timeout=40):
    """
    用新浪日线回填结算价（新浪返回 settle，EDB 不返回）。

    只写 settle 字段，不动 OHLC / 成交量 / 持仓量。
    """
    import csv as _csv
    try:
        import history as H
    except Exception as e:
        return 0, 0, "history 模块不可用：%s" % e
    p = _daily_path(sym)
    if not os.path.exists(p):
        return 0, 0, "无日线文件：%s" % p
    try:
        raw = H.fetch_daily(_sina_code(sym), timeout=timeout)
    except Exception as e:
        return 0, 0, "新浪抓取失败：%s" % e
    if not raw:
        return 0, 0, "新浪日线返回空"
    src = {}
    for r in raw:
        try:
            sv = float(r.get("settle") or 0)
        except Exception:
            continue
        if sv > 0:
            src[str(r["date"])[:10]] = sv
    if not src:
        return 0, 0, "新浪未返回任何结算价"

    rs = list(_csv.DictReader(open(p, encoding="utf-8")))
    fixed = 0
    for r in rs:
        d = str(r.get("date"))[:10]
        if d not in src:
            continue
        try:
            cur = float(r.get("settle") or 0)
            cv = float(r.get("close") or 0)
        except Exception:
            cur, cv = 0.0, 0.0
        # 只修「缺失」或「等于收盘价」两种污染态
        if cur > 0 and not (cv > 0 and abs(cur - cv) < 1e-9):
            continue
        # 合理性校验：结算价应落在当日高低点区间内
        try:
            hi = float(r.get("high") or 0)
            lo = float(r.get("low") or 0)
        except Exception:
            hi = lo = 0.0
        sv = src[d]
        if hi > 0 and lo > 0 and not (lo - 1 <= sv <= hi + 1):
            continue
        r["settle"] = sv
        fixed += 1
    if fixed and not dry_run:
        cols = list(rs[0].keys())
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            w = _csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for r in rs:
                w.writerow(r)
        os.replace(tmp, p)
    return len(rs), fixed, ""


def _eff_src(a, per):
    """
    解析实际使用的数据源。

    auto（默认）：日线走 EDB（无限制、可拉全历史），分钟线走新浪。
    理由（2026-10-22 实测）：EDB 分钟线不仅相位与既有库差 1 分钟，
    且免费用户只有近一年，而本地 60 分钟已有 8622 根约 3 年——用它
    覆盖反而更短。分钟线要强制 EDB 请显式 --src edb。
    """
    if a.src == "sina":
        return "sina"
    if a.src == "edb":
        return "edb"
    return "edb" if per == "daily" else "sina"


def _do_one(sym, per, a):
    """单个（品种,周期）。返回 (total, added, changed, err)"""
    if _eff_src(a, per) == "sina":
        return sina_update(sym, per, dry_run=a.dry_run)

    # EDB 优先
    tq_sym = to_tq_symbol(sym, main=a.main)
    edb_per = EDB_PERIOD_DAILY if per == "daily" else EDB_PERIOD_MIN1
    ok, payload, _ = edb_fetch(tq_sym, period=edb_per, start=a.start,
                               end=a.end, timeout=a.timeout)

    if ok:
        df = payload
        if per == "daily":
            rows = _rows_from_df(df, minute=False)
            if not rows:
                return 0, 0, 0, "EDB 返回无有效日线行"
            if a.dry_run:
                return _dry_merge(sym, "daily", rows, minute=False) + ("",)
            return _merge_daily(sym, rows) + ("",)
        rows = _rows_from_df(df, minute=True)
        if not rows:
            return 0, 0, 0, "EDB 返回无有效分钟行"
        if per not in (1,):
            # EDB 只给 1 分钟线，更长周期本地合成
            rows = _resample(rows, per)
            if not rows:
                return 0, 0, 0, ("EDB 1 分钟线合成 %s 分钟失败"
                                 "（数据过短或不连续）" % per)
        rows, note, perr = _align_phase(sym, per, rows)
        if perr:
            return 0, 0, 0, perr
        if note:
            print("    %s" % note)
        if a.dry_run:
            return _dry_merge(sym, per, rows, minute=True) + ("",)
        return _merge_min(sym, per, rows) + ("",)

    # EDB 失败 -> 降级新浪
    if a.strict:
        return 0, 0, 0, "EDB 失败（--strict 不降级）：%s" % payload
    print("    EDB 不可用（%s），降级新浪" % str(payload)[:60])
    return sina_update(sym, per, dry_run=a.dry_run)


def main():
    ap = argparse.ArgumentParser(
        prog="edb.py",
        description="EDB / 新浪 历史数据接入（绕开 tqsdk 额度限制）")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("probe", help="探测 EDB 可用性与返回格式")
    p.add_argument("--symbol", default="NI2612")
    p.add_argument("--main", action="store_true")
    p.add_argument("--period", default="daily")
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.set_defaults(func=cmd_probe)

    u = sub.add_parser("update", help="拉取并合并历史数据")
    u.add_argument("--symbol", default=None)
    u.add_argument("--only", default=None, help="逗号分隔，如 NI,SS")
    u.add_argument("--periods", default="daily",
                   help="daily 或 5,15,30,60")
    u.add_argument("--src", default="auto", choices=("auto", "edb", "sina"),
                   help="auto（默认）：日线 EDB、分钟线新浪；"
                        "edb：全走 EDB（分钟线只有近一年）；sina：全走新浪")
    u.add_argument("--main", action="store_true")
    u.add_argument("--start", default=None)
    u.add_argument("--end", default=None)
    u.add_argument("--timeout", type=int, default=40)
    u.add_argument("--dry-run", action="store_true",
                   help="只演练、不写盘")
    u.add_argument("--yes", action="store_true",
                   help="确认写盘（update 默认即写盘，"
                        "加此参数同样写盘，仅为兼容习惯写法）")
    u.add_argument("--strict", action="store_true",
                   help="EDB 失败时不降级新浪")
    u.add_argument("--fill-settle", action="store_true",
                   help="用新浪日线回填结算价（EDB 不返回结算价），"
                        "只写 settle 字段，不动 OHLC/成交量")
    u.set_defaults(func=cmd_update)

    z = sub.add_parser("audit-settle", help="体检日线结算价是否被收盘价污染")
    z.add_argument("--symbol", default=None)
    z.add_argument("--only", default=None)
    z.set_defaults(func=cmd_audit_settle)

    a = ap.parse_args()
    if not getattr(a, "func", None):
        ap.print_help()
        return 1
    return a.func(a)


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except KeyboardInterrupt:
        print("\n已中断")
        sys.exit(130)
