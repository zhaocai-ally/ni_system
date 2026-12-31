#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
非价量数据层（v2.27.0 · 阶段 1 + 2）
====================================

把「OHLCV 之外的信息」接进系统，但**严守上一版验证换来的三条铁律**：

  1. **先验后接**：任何新因子先过 `fund verify` 的样本外 + 多重检验，
     不显著就只展示、不进评级。`technicals.py` / `tech_ext.py` /
     `tech_validate.py` 一个字都不改。
  2. **无未来函数**：每条快照同时记 `trade_date`（数据所属日）和
     `available_date`（最早可被策略使用的日期）。读取时用
     `available_date <= as_of` 过滤，**绝不按 trade_date 直接 join**。
     仓单/库存常在收盘后才公布，周报更晚，混用会漏进未来信息。
  3. **攒够再说**：免费版没有多合约历史下载，期限结构序列只能从
     今天起逐日累积。`MIN_SAMPLES=200` 之前 `fund verify` 直接拒绝
     下结论，不给你一张看起来很像结论的噪声表。

目录
----
    data/fund/term/YYYYMMDD.json      期限结构快照
    data/fund/receipt/YYYYMMDD.json   仓单 / 库存
    data/fund/rank/YYYYMMDD.json      会员持仓排名
    data/fund/tq_capabilities.json    探测结果（由 tq_probe.py 写）

⚠ 文件按 **trade_date** 命名（一个数据日一份），记录内含 available_date。
  读取时才按 available_date 过滤——这样即使误把未来文件放进去也不会被读到。

数据源
------
  P0 期限结构：优先 TqSdk 的 query_quotes + get_quote（需探测确认）；
               离线兜底用系统已有的 data/contracts.json 快照。
  P1 仓单/库存：交易所官网公开页面解析（纯函数，网络层单独）。
               ⚠ 上期所会员 API 需会员号，普通账号拿不到，走公开页面。
  P2 席位排名：四所官网每日公布前 20 名会员，本层提供解析器。

纯标准库（无 numpy/pandas/akshare），Termux 可跑。
本模块只读 + 原子写快照，不碰账本、不碰行情 CSV、不回写任何权重。
"""

import os
import io
import json
import math
import re
import csv
import datetime as dt
import tempfile
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
FUND_DIR = os.path.join(HERE, "data", "fund")
KINDS = ("term", "receipt", "rank")
MIN_SAMPLES = 200          # 攒够才允许做 IC 结论（硬门槛）
DEFAULT_LAG = 1            # 收盘后公布，默认次日才可用
WEEKLY_EXTRA_LAG = 2       # 周报：周五数据 → 周一才可用（再 +2 天）

# ⚠ 展期收益率公式里的年化天数用 365（自然日），与主流 CTA 定义一致。
#   若改用交易日 252，跨品种比较会整体缩放，历史序列不可混用。
YEAR_DAYS = 365.0


# ══════════════════════════════════════════════ 基础工具
def _num(x):
    try:
        if x is None:
            return None
        if isinstance(x, str):
            x = x.strip().replace(",", "").replace("%", "")
            if x in ("", "-", "—", "None"):
                return None
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _d(s):
    """YYYY-MM-DD / YYYYMMDD → date；坏值返回 None。"""
    if not s:
        return None
    s = str(s).strip()[:10]
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def _ds(d):
    return d.strftime("%Y-%m-%d") if isinstance(d, dt.date) else str(d)


def _atomic_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".fund_",
                               dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def available_date(trade_date, ann_date=None, weekly=False, lag=None):
    """数据最早可用日。

    ⚠ 这是整个模块最要紧的一行：
      公布日常晚于数据日（日更收盘后、周报更晚），按 trade_date
      直接 join 会把「当天收盘后才知道的仓单」用在当天盘中 = 未来函数。

    ann_date 给了就用它（+lag）；没给就 trade_date + DEFAULT_LAG。
    lag 用自然日：周五 +1 = 周六，比"下一交易日"更保守，不会提前放行。
    """
    base = _d(ann_date) or _d(trade_date)
    if base is None:
        return None
    k = DEFAULT_LAG if lag is None else int(lag)
    if weekly:
        k += WEEKLY_EXTRA_LAG
    return _ds(base + dt.timedelta(days=k))


def snapshot(kind, trade_date, source, available=None, items=None,
             ann_date=None, weekly=False, **extra):
    """构造统一快照。缺 available_date 一律拒绝（防止绕过守门）。"""
    if kind not in KINDS:
        raise ValueError("未知 kind：%s" % kind)
    td = _ds(_d(trade_date) or dt.date.today())
    ad = available or available_date(td, ann_date, weekly)
    if not ad:
        raise ValueError("无法确定 available_date")
    out = {"version": 1, "kind": kind, "trade_date": td,
           "available_date": ad, "ann_date": _ds(_d(ann_date)) if ann_date else None,
           "weekly": bool(weekly), "source": source,
           "captured_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "items": items or {}}
    out.update(extra)
    return out


def kind_dir(kind):
    return os.path.join(FUND_DIR, kind)


def path_for(kind, trade_date):
    d = _d(trade_date)
    if not d:
        raise ValueError("非法日期：%s" % trade_date)
    return os.path.join(kind_dir(kind), d.strftime("%Y%m%d") + ".json")


def save_snapshot(snap, path=None):
    """原子写；同一 trade_date 重复采集默认覆盖（同一份数据，不是累加）。"""
    kind = snap["kind"]
    p = path or path_for(kind, snap["trade_date"])
    return _atomic_json(p, snap), p


def series_dir(series="term"):
    """序列目录：term=现有逐日序列（默认），hist=回填独立序列。

    ⚠ v2.27.9：两份序列**物理隔离**。term/ 是唯一零回填偏差的纯前瞻
      样本外验证集；hist/ 由历史 K 线重建。任何函数默认 series="term"，
      不显式指定就绝不读 hist/，也绝不自动合并两份。
    """
    return os.path.join(FUND_DIR, "term") if series in ("", None, "term") \
        else os.path.join(FUND_DIR, "hist")


def _iter_files(kind, series="term"):
    d = kind_dir(kind) if series in ("", None, "term") else series_dir(series)
    if not os.path.isdir(d):
        return []
    out = []
    for fn in sorted(os.listdir(d)):
        # hist/ 里的 _manifest.json 不是快照，必须跳过
        if not fn.endswith(".json") or fn.startswith((".", "_")):
            continue
        out.append(os.path.join(d, fn))
    return out


def load_series(kind, symbol=None, as_of=None, strict=True, series="term"):
    """按时序读快照，**未来函数守门在这里**。

    ⚠ series 默认 term；显式 series="hist" 才读回填序列，绝不合并。

    ⚠ 过滤条件是 `available_date <= as_of`，不是 trade_date。
      as_of 默认今天；回测时由调用方传历史日期。
    返回 [{trade_date, available_date, value, raw}, ...]（按数据日升序）。
    strict=True 时跳过缺字段/坏日期的坏文件，不让一条脏数据炸掉整段。
    """
    if kind not in KINDS:
        return []
    asof = _d(as_of) or dt.date.today()
    out = []
    for p in _iter_files(kind, series=series):
        try:
            o = json.load(io.open(p, "r", encoding="utf-8"))
        except Exception:
            if strict:
                continue
            raise
        ad = _d(o.get("available_date"))
        td = _d(o.get("trade_date"))
        if ad is None or td is None:
            continue                      # 没有可用日 = 不许用
        if ad > asof:
            continue                      # ★ 未来函数守门
        items = o.get("items") or {}
        if symbol:
            v = items.get(symbol.upper())
            if v is None:
                continue
            out.append({"trade_date": _ds(td), "available_date": _ds(ad),
                        "value": v, "raw": o, "path": p})
        else:
            out.append({"trade_date": _ds(td), "available_date": _ds(ad),
                        "value": items, "raw": o, "path": p})
    out.sort(key=lambda x: (x["trade_date"], x["available_date"]))
    return out


def status(as_of=None, series="term"):
    """各类快照的条数、覆盖区间、滞后天数（默认现有 term 序列）。"""
    asof = _d(as_of) or dt.date.today()
    out = {}
    for k in KINDS:
        allrec = []
        for p in _iter_files(k, series=series):
            try:
                allrec.append(json.load(io.open(p, "r", encoding="utf-8")))
            except Exception:
                continue
        usable = [o for o in allrec if (_d(o.get("available_date")) or
                                        dt.date.max) <= asof]
        pending = [o for o in allrec if o not in usable]
        dates = sorted([o["trade_date"] for o in allrec
                        if o.get("trade_date")])
        last = dates[-1] if dates else None
        lag = (asof - _d(last)).days if last else None
        srcs = sorted(set(str(o.get("source") or "unknown")
                          for o in usable))
        # ★ v2.27.4：旧版只看「已生效」快照的 source，未生效那份被
        #   available_date 挡住时混合就检测不到 —— 等它明天转生效才报，
        #   属于盲区。现在看全部文件，提前预警。
        all_srcs = sorted(set(str(o.get("source") or "unknown")
                              for o in allrec))
        u_dates = sorted([o["trade_date"] for o in usable
                          if o.get("trade_date")])
        out[k] = {"files": len(allrec), "usable": len(usable),
                  "pending": len(pending), "first": dates[0] if dates else None,
                  "last": last, "lag_days": lag,
                  "usable_last": u_dates[-1] if u_dates else None,
                  "usable_lag_days": ((asof - _d(u_dates[-1])).days
                                      if u_dates else None),
                  "sources": srcs, "all_sources": all_srcs,
                  "mixed_source": len(all_srcs) > 1,
                  "mixed_usable": len(srcs) > 1,
                  "ready_for_verify": (len(usable) >= MIN_SAMPLES
                                       and len(all_srcs) <= 1)}
    return out


def snapshot_detail(kind, as_of=None, series="term"):
    """逐文件明细：让「文件 2 / 可用 1 / 未生效 1」自己说清楚。

    ⚠ v2.27.4：status 只给汇总数字，用户看到两份文件却不知道各有
      什么口径、哪份被挡住。这里把每份的文件名 / 数据日 / 可用日 /
      source / 是否生效全摊开，纯只读。
    """
    asof = _d(as_of) or dt.date.today()
    rows = []
    for p in _iter_files(kind, series=series):
        try:
            o = json.load(io.open(p, "r", encoding="utf-8"))
        except Exception:
            continue
        ad = _d(o.get("available_date"))
        rows.append({"file": os.path.basename(p),
                     "trade_date": o.get("trade_date"),
                     "available_date": o.get("available_date"),
                     "source": str(o.get("source") or "unknown"),
                     "n_items": len(o.get("items") or {}),
                     "usable": bool(ad and ad <= asof)})
    return rows


# ══════════════════════════════════════════════ v2.27.5 进度与清理
def auto_collect_status():
    """Windows 日更是否已接入 fund 步骤（纯只读诊断）。

    ⚠ 之前几轮我一直写「日更默认关：TQ_FUND=1 才会跑 fund_daily.sh」——
      那说的是 Termux/cron 侧的 fund_daily.sh。**Windows 的
      update_daily.bat 从来没接过 fund**，`NiDailyUpdate` 每天 18:00
      跑完也不会采一张快照。用户 `Select-String` 查 bat 输出为空，
      坐实了这个口径漏洞。现在让 status 自己说清楚，不用再翻脚本。
    """
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "update_daily.bat")
    if not os.path.isfile(p):
        return {"mode": "absent", "found": False, "enabled": False,
                "note": "未检测到 update_daily.bat（Termux/sh 侧请用 fund_daily.sh）"}
    try:
        s = io.open(p, "r", encoding="utf-8", errors="replace").read()
    except Exception:
        return {"mode": "unknown", "found": False, "enabled": False,
                "note": "update_daily.bat 读取失败"}
    found = "fund --do update" in s
    if not found:
        return {"mode": "off", "found": False, "enabled": False,
                "note": "Windows 日更未接入 fund 步骤 → 样本不会自己长，"
                        "需每交易日手动跑 fund --do update"}
    enabled = 'if "%TQ_FUND%"=="" set TQ_FUND=1' in s
    if not enabled:
        return {"mode": "off", "found": True, "enabled": False,
                "note": "Windows 日更已有 fund 步骤，但 TQ_FUND 默认关；"
                        "设 TQ_FUND=1 才会每天采集"}
    return {"mode": "on", "found": True, "enabled": True,
            "note": "Windows 日更已接入（TQ_FUND 默认开）→ 每交易日自动 +1 根"}


def _eta_trading_days(start, n):
    """从 start 次日起数 n 个交易日，返回 (最后一日, 口径, 缺失年份)。

    ⚠ 复用 holiday.py 的「不猜」原则：法定节假日数据缺失的年份不推算，
      只按周末算，并明确标注实际会更晚。绝不假装给了精确日期。
    """
    import datetime as _dt
    hol, missing, mode = {}, [], "weekend_only"
    try:
        import holiday as _H
        for y in range(start.year, start.year + 3):
            try:
                d, _src, _note = _H.holidays_for(y, net=False)
            except Exception:
                d = {}
            if d:
                hol.update(d)
            else:
                missing.append(y)
        mode = "calendar" if not missing else "weekend_only"
        days = _H.next_trading_days(
            start + _dt.timedelta(days=1), n, hol)
    except Exception:
        days = []
        cur = start + _dt.timedelta(days=1)
        while len(days) < n and len(days) < 400:
            if cur.weekday() < 5:
                days.append(cur)
            cur += _dt.timedelta(days=1)
    return (days[-1] if days else None), mode, missing


def verify_progress(as_of=None, kind="term", series="term"):
    """距 200 根还差多少 / 预计攒够 / 今日是否已采集。

    ⚠ 口径混合时有效样本按 0 计 —— 因为 `fund verify` 会直接拒绝，
      把兜底那 1 根算进进度会给人「已经在攒了」的错觉。
    """
    asof = _d(as_of) or dt.date.today()
    st = status(asof, series=series)[kind]
    mixed = bool(st.get("mixed_source"))
    valid = 0 if mixed else int(st["usable"])
    need = max(0, int(MIN_SAMPLES) - valid)
    rows = snapshot_detail(kind, as_of=asof, series=series)
    today_str = _ds(asof)
    today_done = any(r.get("trade_date") == today_str for r in rows)
    eta_date, eta_mode, missing = _eta_trading_days(asof, need) if need else (None, "calendar", [])
    is_day, guard_mode, guard_missing = is_trading_date(asof)
    # 下一交易日：复用 _eta_trading_days 的同一份日历，不另造一套
    nd, nd_mode, _nd_missing = _eta_trading_days(asof, 1)
    return {"as_of": today_str, "series": series, "mixed": mixed,
            "is_trading_day": bool(is_day),
            "guard_mode": guard_mode, "guard_missing": guard_missing,
            "next_trading_day": _ds(nd) if nd else None,
            "next_day_mode": nd_mode,
            "all_sources": st.get("all_sources", []),
            "usable": int(st["usable"]), "valid": valid,
            "min_samples": int(MIN_SAMPLES), "need": need,
            "today_done": today_done,
            "eta_date": _ds(eta_date) if eta_date else None,
            "eta_mode": eta_mode, "missing_years": missing,
            "auto": auto_collect_status()}


def purge_fallback(dry_run=True, kind="term"):
    """删除所有 source=contracts.json 的兜底快照（同日重跑不累加）。

    ⚠ 用户已经踩过两次「删了 20261210.json，结果还有 20261209.json」。
      逐份点名永远清不干净；这里按 source 一次全清。默认 dry-run。
    """
    hits = []
    for p in _iter_files(kind):
        try:
            o = json.load(io.open(p, "r", encoding="utf-8"))
        except Exception:
            continue
        if str(o.get("source") or "").lower() == "contracts.json":
            hits.append(p)
    if not dry_run:
        for p in hits:
            try:
                os.remove(p)
            except Exception:
                pass
    return [os.path.basename(p) for p in hits]


# ══════════════════════════════════════════════ P0 期限结构
def month_from_code(code):
    """NI2612 / ni2612 / SR609 → (year, month)；取不出返回 None。

    ⚠ 郑商所是 3 位数字（SR609 = 2026 年 9 月），四位是上期所/大商所。
      这里只做「能排序」的近似，不负责生成真实交割日。
    """
    m = re.search(r"(\d{3,4})$", str(code or "").strip())
    if not m:
        return None
    s = m.group(1)
    if len(s) == 4:
        yy, mm = int(s[:2]), int(s[2:])
        year = 2000 + yy
    else:
        # 郑商所 3 位：首位是年份个位（SR609 = 2026 年 9 月）。
        # 用当前十年推断，避免写死 2020 导致 2030 年误判。
        yy, mm = int(s[0]), int(s[1:])
        today = dt.date.today()
        year = today.year // 10 * 10 + yy
        if year < today.year - 2:
            year += 10
        elif year > today.year + 8:
            year -= 10
    if not (1 <= mm <= 12):
        return None
    return year, mm


def approx_expiry(code):
    """合约月 15 日作为**近似交割日**。

    ⚠ 真实交割日以交易所公告 / quote.expire_datetime 为准。
      快照里带 expiry_source 字段，用近似值算的展期收益率必须与
      精确值序列分开对比，不能混拼。
    """
    ym = month_from_code(code)
    if not ym:
        return None
    return _ds(dt.date(ym[0], ym[1], 15))


def roll_yield(near_px, far_px, near_exp, far_exp, as_of=None):
    """展期收益率 R = [ln(P近) − ln(P远)] × 365 / (N远 − N近)。

    R > 0 → 近月贵（Backwardation / 反向市场），多头移仓拿补贴
    R < 0 → 远月贵（Contango / 正向市场），多头承担展期成本

    ⚠ 这是「近月 vs 远月合约」的横截面关系，不是单条价格序列的
      函数变换，所以不会与均线/RSI 等技术维度重复计票。
    ⚠ 年化展期收益率是移仓成本的**参考基准**，不是精确盈亏预测。
    """
    a, b = _num(near_px), _num(far_px)
    if a is None or b is None or a <= 0 or b <= 0:
        return None
    d0 = _d(as_of) or dt.date.today()
    dn, df = _d(near_exp), _d(far_exp)
    if not dn or not df:
        return None
    days = (df - dn).days
    if days <= 0:
        return None                      # 远月必须真的更远
    r = (math.log(a) - math.log(b)) * YEAR_DAYS / days
    structure = "Backwardation" if r > 0.005 else (
        "Contango" if r < -0.005 else "Flat")
    return {
        "near_px": a, "far_px": b, "spread": a - b,
        "spread_pct": (a - b) / a * 100,
        "days": days, "roll_yield": round(r, 6),
        "roll_yield_pct": round(r * 100, 4),
        "structure": structure,
        "as_of": _ds(d0), "near_exp": _ds(dn), "far_exp": _ds(df),
    }


def pick_legs(contracts, mode="oi"):
    """从合约列表选近/远两条腿。

    mode="oi"       主力 / 次主力（按持仓量，AKShare get_roll_yield 同口径）
    mode="calendar" 交割月最近的两个有流动性合约
    ⚠ 两种口径算出的 R 不能混进同一条历史序列。
    """
    rows = []
    for c in contracts or []:
        code = c.get("code") if isinstance(c, dict) else str(c)
        px = _num(c.get("last")) if isinstance(c, dict) else None
        oi = _num(c.get("oi")) if isinstance(c, dict) else 0.0
        ym = month_from_code(code)
        if not code or not ym or not px or px <= 0:
            continue
        rows.append({"code": code, "px": px, "oi": oi or 0.0,
                     "ym": ym, "exp": approx_expiry(code)})
    if len(rows) < 2:
        return None, None
    if mode == "oi":
        rows.sort(key=lambda x: (-x["oi"], x["ym"]))
    else:
        rows = [r for r in rows if r["oi"] > 0]
        rows.sort(key=lambda x: x["ym"])
    near, far = rows[0], rows[1]
    if near["exp"] == far["exp"]:
        return None, None
    # 保证 near 在时间上真的更近
    if _d(near["exp"]) > _d(far["exp"]):
        near, far = far, near
    return near, far


def term_from_contracts(sym, contracts, as_of=None, mode="oi"):
    """用系统已有的 data/contracts.json 算一份期限结构（离线兜底）。"""
    near, far = pick_legs(contracts, mode=mode)
    if not near:
        return None
    r = roll_yield(near["px"], far["px"], near["exp"], far["exp"],
                   as_of=as_of)
    if not r:
        return None
    r.update({"near": near["code"], "far": far["code"],
              "near_oi": near["oi"], "far_oi": far["oi"],
              "select_mode": mode, "expiry_source": "approx",
              "price_source": "contracts.json"})
    return r


def collect_term_offline(trade_date=None, ann_date=None, symbols=None,
                         contracts_path=None, as_of=None, mode="oi",
                         save=True):
    """从本地 contracts.json 采集期限结构快照。

    这是**兜底路径**：探测确认 query_quotes 可用后，在线路径会覆盖它。
    即使完全不联网，也能从已有合约表攒序列 —— 这正是"先攒再说"的起点。
    """
    p = contracts_path or os.path.join(HERE, "data", "contracts.json")
    try:
        allc = json.load(io.open(p, "r", encoding="utf-8"))
    except Exception as e:
        return None, "读取 contracts.json 失败：%s" % e
    syms = symbols or default_symbols()
    items = {}
    for s in syms:
        rec = allc.get(s) or {}
        cs = rec.get("contracts") or []
        v = term_from_contracts(s, cs, as_of=as_of, mode=mode)
        if v:
            items[s.upper()] = v
    if not items:
        return None, "没有可用合约对（需每品种至少 2 个有价的月份合约）"
    td = trade_date or (allc.get(syms[0]) or {}).get("updated", "")[:10] \
        or _ds(dt.date.today())
    snap = snapshot("term", td, "contracts.json", ann_date=ann_date,
                    items=items, expiry_source="approx",
                    select_mode=mode, n_symbols=len(items))
    if save:
        ok, path = save_snapshot(snap)
        if not ok:
            return snap, "落盘失败"
        return snap, path
    return snap, "未落盘"


# ══════════════════════════════════════════════ P0 在线采集（探测确认后）
def capabilities():
    """读 tq_probe.py 的探测结果；没跑过返回 None。"""
    p = os.path.join(FUND_DIR, "tq_capabilities.json")
    try:
        return json.load(io.open(p, "r", encoding="utf-8"))
    except Exception:
        return None


def capability_allows_online():
    """只有**联网实测**确认能力，才允许在线采集。

    ⚠ 三重防静默空转：
      ① 结果必须是 mode=online（--offline 的自检不算）
      ② query_quotes 至少一项 OK（否则没法自动选近/远月）
      ③ 至少一条单腿 quote OK（否则拿不到价）
    ⚠ **刻意不检查 DataDownloader**：本机实测该类能 import，但文档
      明确属专业版；"本地可导入" 不等于服务端授权可用。在线采集
      只用 query_quotes + get_quote，不依赖批量下载。
    任一条不满足就返回 (False, 原因)，由调用方降级到 contracts.json。
    """
    c = capabilities()
    if not c:
        return False, "未跑过能力探测（python tq_probe.py --save）"
    if c.get("mode") != "online":
        return False, "探测结果是 %s，不是联网实测" % c.get("mode")
    items = c.get("items") or []
    has_query = any(i.get("group") == "合约列表" and i.get("status") == "OK"
                    for i in items)
    has_quote = any(i.get("group") == "单腿" and i.get("status") == "OK"
                    for i in items)
    if not has_query:
        return False, "query_quotes 不可用，无法自动列出月份合约"
    if not has_quote:
        return False, "单腿行情不可用，拿不到合约价格"
    return True, "探测确认：query_quotes + 单腿行情均可用"


def _quote_expiry(v):
    """quote.expire_datetime → YYYY-MM-DD。

    tqsdk 不同版本给秒/毫秒/纳秒/字符串，统一兼容；取不出返回 None。
    """
    if v is None:
        return None
    if isinstance(v, str):
        return _ds(_d(v)) if _d(v) else None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x > 1e15:        # 纳秒
        x /= 1e9
    elif x > 1e11:      # 毫秒
        x /= 1e3
    try:
        return dt.datetime.utcfromtimestamp(x).date().strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return None


def _product_of(sym):
    """NI → ('SHFE', 'ni')；正确解析两种天勤写法。

    ⚠ v2.27.2 修真 bug：旧实现把 `KQ.m@SHFE.ni` 按第一个点拆成
      ('KQ', 'm@SHFE.ni')，正则 ^([A-Za-z]+) 再取到 'm'，
      于是 query_quotes(exchange_id='KQ', product_id='m') 查的是
      **豆粕主连**，跟镍毫无关系 → 所有品种被跳过 → 在线 0 条。
      项目里 symbol_to_tq('NI') 实际返回 KQ.m@SHFE.ni（主连格式），
      不是注释里以为的 SHFE.ni2612，这个假设从一开始就错了。

    现在直接用 tq_bridge 的 EXCHANGE_MAP / split_symbol，不解析字符串。
    """
    try:
        import tq_bridge as B
        base, _digits = B.split_symbol(sym)
        if not base:
            return None, None
        ex = B.EXCHANGE_MAP.get(base.upper())
        if not ex:
            return None, None
        # 郑商所要大写，其余小写（与 _fmt_base 同口径）
        prod = base.upper() if ex == "CZCE" else base.lower()
        return ex, prod
    except Exception:
        return None, None


def _code_base(code):
    """SHFE.ni2612 / KQ.m@SHFE.ni / CZCE.AP610 → 'ni' / 'ni' / 'ap'。"""
    tail = str(code or "").split(".")[-1]
    m = re.match(r"^([A-Za-z]+)", tail)
    return m.group(1).lower() if m else ""


def default_symbols():
    """在线/离线**共用**同一份默认品种清单。

    ⚠ v2.27.2：旧版在线用硬编码 5 个 ["NI","CU","RB","I","M"]，
      离线用 contracts.json 的键（本机只有 NI/SS）。降级一次，
      序列里就凭空多出 3 个品种、少 1 个 —— 历史口径漂移，
      fund verify 会把这种断层当成数据变化。
    """
    try:
        p = os.path.join(HERE, "data", "contracts.json")
        allc = json.load(io.open(p, "r", encoding="utf-8"))
        keys = sorted(k.upper() for k in allc.keys() if k)
        if keys:
            return keys
    except Exception:
        pass
    return ["NI", "CU", "RB", "I", "M"]


def _quiet_tqsdk():
    """静音 tqsdk 的连接/账户 INFO 日志。

    ⚠ v2.27.4 实测修正：v2.27.3 按 logger **名字** 压了一串
      （TqApi / TqConnect / ...），但用户 16:26 的输出里
      「通知 : 与 wss://... 网络连接已建立」「模拟交易账户资金 / 胜率 inf」
      两条 INFO 照样打印。原因是 tqsdk 走的是 **root logger**
      （格式 `2026-12-11 16:26:01 -     INFO - 通知 : ...`），
      按名字压不到；而且它在 TqApi 构造、close 时还会再次配置日志。

      现在：压 root level + 所有 handler level，并在
      构造后 / close 前各再压一次（见 collect_term_online）。
      只影响本 CLI 子进程的 logging，不影响 ni.py 的 print 输出。
    """
    import logging
    root = logging.getLogger()
    try:
        root.setLevel(logging.WARNING)
    except Exception:
        pass
    for h in list(root.handlers):
        try:
            h.setLevel(logging.WARNING)
        except Exception:
            pass
    for name in ("TqApi", "TqConnect", "TqSdk", "tqsdk",
                 "tqsdk.api", "tqsdk.connect", "websockets"):
        try:
            lg = logging.getLogger(name)
            lg.setLevel(logging.WARNING)
            for h in list(lg.handlers):
                h.setLevel(logging.WARNING)
        except Exception:
            pass


def _say(progress, msg):
    """进度回调：绝不让回调异常打断采集。"""
    if progress:
        try:
            progress(msg)
        except Exception:
            pass


def _list_contracts(api, base, wait_sec=3.0):
    """列出某品种全部可交易合约，**全程有界**。

    ⚠ v2.27.3 关键修复：绝不调用 tq_bridge.available_contracts()。
      它内部是 `query_quotes(...)` 紧跟一句 **无 deadline 的
      api.wait_update()**。query_quotes 是同步 RPC，返回值当场就能用，
      且此刻尚未订阅任何行情 —— 收盘后这句会一直等「下一次数据更新」，
      用户 16:10 跑就卡到 21:00 夜盘。表现是「打印连接已建立后没反应」。

    这里：query_quotes 直接取返回值；即使要等也只带 deadline 等极短一次，
    且异常一律吞掉 —— 合约列表本来就不依赖行情推送。
    """
    import time
    try:
        import tq_bridge as B
        ex = B.EXCHANGE_MAP.get(base.upper(), "SHFE")
        prod = base.upper() if ex == "CZCE" else base.lower()
        codes = api.query_quotes(ins_class="FUTURE", exchange_id=ex,
                                 product_id=prod, expired=False)
        out = [str(c) for c in (codes or [])]
    except Exception:
        return []
    # 只做一次「有界」的轻等待，给 RPC 回调留余地；不依赖它返回结果。
    try:
        api.wait_update(deadline=time.time() + max(0.5, wait_sec))
    except Exception:
        pass
    return out


def collect_term_online(symbols=None, trade_date=None, ann_date=None,
                        as_of=None, mode="oi", save=True, timeout=45.0,
                        progress=None):
    """TqSdk 在线采集期限结构（需先通过能力探测）。

    ⚠ v2.27.2 修两处导致「登录成功却 0 条」的真 bug：
      ① 交易所/品种解析错（见 _product_of 注释）
      ② get_quote 订阅后必须 wait_update 等首帧推送，才能读 last_price。
         探测脚本等了推送所以 12/12 OK，旧采集没等所以字段全空。
      另外 query_quotes 可能返回整个交易所的合约（实测 n=87/86），
      必须按品种前缀过滤，否则会算出跨品种的假价差。

    ⚠ 失败一律返回 (None, **具体环节**) —— 不再用一句笼统的
      「权限可能已变，重跑探测」把真 bug 藏起来。
    ⚠ v2.27.3：**所有等待都带 deadline**，且全程进度输出。收盘后
      没有行情推送也不会卡住；真卡住时能从进度看出停在哪一步。
    """
    import time
    _say(progress, "检查能力探测结果...")
    ok_cap, why = capability_allows_online()
    if not ok_cap:
        return None, "在线采集未启用：%s" % why
    try:
        from tqsdk import TqApi, TqSim, TqAuth
        import tq_bridge as B
        _quiet_tqsdk()
    except Exception as e:
        return None, "tqsdk 不可用：%s: %s" % (type(e).__name__, str(e)[:100])
    u, p, _src = B.load_credentials()
    if not (u and p):
        return None, "信易账号未配置"
    auth = TqAuth(u, p)
    del u, p

    syms = symbols or default_symbols()
    api = None
    items = {}
    diag = {"symbols": list(syms), "per_symbol": {}, "elapsed": 0.0}
    t0 = time.time()
    _say(progress, "登录 TqSdk（TqSim 只读模拟账户）...")
    try:
        api = TqApi(TqSim(init_balance=1000000.0), auth=auth, web_gui=False)
        _quiet_tqsdk()      # ★ tqsdk 构造时会重新配置日志，再压一次
        _say(progress, "登录成功，开始列合约")
        for sym in syms:
            base, _ = B.split_symbol(sym)
            ex, prod = _product_of(sym)
            d = {"exchange": ex, "product": prod, "codes": 0,
                 "after_filter": 0, "subscribed": 0, "priced": 0,
                 "with_oi": 0, "reason": ""}
            diag["per_symbol"][sym.upper()] = d
            if not ex or not prod:
                d["reason"] = "品种未登记在 EXCHANGE_MAP"
                continue
            # ★ v2.27.3：绝不复用 B.available_contracts()（内部有
            #   无 deadline 的 wait_update，收盘后会一直等到夜盘）。
            #   query_quotes 是同步 RPC，返回值当场可用。
            _say(progress, "%s：列合约 %s.%s ..." % (sym.upper(), ex, prod))
            try:
                codes = _list_contracts(api, base, wait_sec=3.0)
            except Exception as e:
                d["reason"] = "query_quotes 异常：%s" % type(e).__name__
                continue
            d["codes"] = len(codes or [])
            if not codes or len(codes) < 2:
                d["reason"] = "可交易合约不足 2 个（n=%d）" % d["codes"]
                continue
            # ★ 前缀过滤：n=87 很可能是全交易所合约，不能拿来算价差
            keep = [c for c in codes
                    if _code_base(c) == base.lower()]
            d["after_filter"] = len(keep)
            if len(keep) < 2:
                d["reason"] = ("query_quotes 返回 %d 个，但属于 %s 的只有 %d 个"
                               "（疑似 product_id 筛选未生效）"
                               % (d["codes"], base.upper(), len(keep)))
                continue
            # ★ 先批量订阅，再等一次推送，最后统一读字段。
            #   get_quote 是异步订阅，不 wait_update 就读 last_price 全是空。
            subs = []
            for code in keep[:24]:
                try:
                    subs.append((code, api.get_quote(code)))
                except Exception:
                    continue
            d["subscribed"] = len(subs)
            # ★ v2.27.3：等待必须全部有界。
            #   旧代码在 deadline 参数不被支持（TypeError）时会掉进
            #   `api.wait_update()` 无参数兜底 —— 又一个无限等待点。
            #   现在：不支持就跳过等待，直接读字段（订阅时通常已有初始快照）。
            wait_s = max(2.0, min(float(timeout or 45.0), 8.0))
            _say(progress, "%s：订阅 %d 个，等待首帧推送（最多 %.0fs）..."
                 % (sym.upper(), len(subs), wait_s))
            try:
                api.wait_update(deadline=time.time() + wait_s)
                d["wait"] = "deadline=%.0fs" % wait_s
            except TypeError:
                d["wait"] = "skipped(no deadline support)"
            except Exception:
                d["wait"] = "interrupted"
            cs = []
            for code, q in subs:
                px = _num(getattr(q, "last_price", None))
                oi = _num(getattr(q, "open_interest", None)) or 0.0
                exp = _quote_expiry(getattr(q, "expire_datetime", None))
                if not px or px <= 0:
                    continue
                cs.append({"code": code, "last": px, "oi": oi,
                           "exp": exp or approx_expiry(code)})
            d["priced"] = len(cs)
            d["with_oi"] = sum(1 for c in cs if c["oi"] > 0)
            _say(progress, "%s：%d/%d 个拿到有效报价"
                 % (sym.upper(), d["priced"], d["subscribed"]))
            if len(cs) < 2:
                d["reason"] = ("订阅 %d 个，但只有 %d 个拿到有效报价"
                               "（wait_update 已限时返回 / 非交易时段）"
                               % (d["subscribed"], d["priced"]))
                continue
            # ⚠ v2.27.1：quote 未必带 open_interest。
            #   oi 全 0 时若仍标 select_mode="oi"，会把 calendar 结果
            #   冒充 oi 口径 —— 两种口径的历史序列不许混拼。
            oi_available = any(c["oi"] > 0 for c in cs)
            effective_mode = mode if (mode != "oi" or oi_available) \
                else "calendar"
            if effective_mode == "oi":
                cs.sort(key=lambda c: (-c["oi"], c["exp"] or ""))
            else:
                cs.sort(key=lambda c: c["exp"] or "9999")
            near, far = cs[0], cs[1]
            if _d(near["exp"]) and _d(far["exp"]) and \
                    _d(near["exp"]) > _d(far["exp"]):
                near, far = far, near
            r = roll_yield(near["last"], far["last"],
                           near["exp"], far["exp"], as_of=as_of)
            if not r:
                d["reason"] = "近/远月交割日或价格无法算展期收益率"
                continue
            r.update({"near": near["code"], "far": far["code"],
                      "near_oi": near["oi"], "far_oi": far["oi"],
                      "select_mode": effective_mode,
                      "oi_available": oi_available,
                      "select_degraded": (effective_mode != mode),
                      "expiry_source": "quote" if near.get("exp") else "approx",
                      "price_source": "tqsdk"})
            items[sym.upper()] = r
            d["reason"] = "OK"
            _say(progress, "%s：%s -> %s  %+.2f%%/年  %s"
                 % (sym.upper(), r["near"], r["far"],
                    r["roll_yield_pct"], r["structure"]))
    except Exception as e:
        return None, ("在线采集异常：%s: %s" %
                      (type(e).__name__, str(e)[:140]))
    finally:
        _say(progress, "关闭 TqSdk 连接...")
        _quiet_tqsdk()      # ★ close() 会打印 TqSim 账户统计，再压一次
        try:
            if api:
                api.close()
        except Exception:
            pass
    diag["elapsed"] = round(time.time() - t0, 2)
    _say(progress, "完成：%d 个品种，耗时 %.1fs" % (len(items), diag["elapsed"]))
    if not items:
        bits = ["%s: %s" % (k, v["reason"] or "无有效合约对")
                for k, v in diag["per_symbol"].items()]
        return None, ("在线采集 0 条 · 逐品种诊断：" + "；".join(bits[:5])
                      + "。若 priced 全 0，多为非交易时段无推送；"
                        "可用 --offline 先取兜底快照，或等开盘再跑")
    td = trade_date or _ds(dt.date.today())
    snap = snapshot("term", td, "tqsdk", ann_date=ann_date, items=items,
                    expiry_source="quote", select_mode=mode,
                    n_symbols=len(items), diagnostic=diag)
    if save:
        ok, path = save_snapshot(snap)
        if not ok:
            return snap, "落盘失败"
        return snap, path
    return snap, "未落盘"


def is_trading_date(day=None):
    """数据日是否交易日。返回 (is_trading, mode, missing_years)。

    ⚠ v2.27.6：update_daily.bat **每天** 18:00 跑（计划任务没有休市判断），
      而期限结构快照按 trade_date 落盘。周末/节假日也采一份昨收的话，
      200 根里会混进约 2/7 的假样本，`fund verify` 全废。

      复用 holiday.py 的「不猜」原则：缺法定节假日数据的年份不推算，
      降级为只判周末，并明确标注（与 _eta_trading_days 同口径）。
    """
    d = _d(day) or dt.date.today()
    if d.weekday() >= 5:
        return False, "weekend", []
    hol, missing = {}, []
    try:
        import holiday as _H
        hol_y, _src, _note = _H.holidays_for(d.year, net=False)
        if hol_y:
            hol.update(hol_y)
        else:
            missing.append(d.year)
    except Exception:
        missing.append(d.year)
    if missing:
        return True, "weekend_only", missing
    try:
        return bool(_H.is_trading_day(d, hol)), "calendar", []
    except Exception:
        return True, "weekend_only", [d.year]


def _existing_source(kind, trade_date):
    """同日快照的 source；不存在/损坏返回 ''。"""
    p = path_for(kind, trade_date)
    if not os.path.isfile(p):
        return ""
    try:
        o = json.load(io.open(p, "r", encoding="utf-8"))
        return str(o.get("source") or "").lower()
    except Exception:
        return ""


def collect_term(trade_date=None, ann_date=None, symbols=None, as_of=None,
                 mode="oi", save=True, force_offline=False,
                 timeout=45.0, progress=None,
                 allow_nontrading=False, allow_downgrade=False):
    """统一入口：非交易日守门 → 在线优先 → 失败显式降级（但防覆盖）。

    ⚠ v2.27.6 两处保护：
      A 非交易日直接跳过，不写盘（除非 --allow-nontrading）。
      B 降级快照**绝不覆盖同日已有的在线快照**。否则一次 TqSdk 抽风
        就会把 tqsdk 口径悄悄换成 contracts.json，而且只剩一份文件，
        mixed_source 检测不到 —— 比口径混合更隐蔽。
    """
    td = _d(trade_date) or dt.date.today()
    ok_day, day_mode, missing = is_trading_date(td)
    if not ok_day and not allow_nontrading:
        return None, {"skip": "non_trading_day",
                      "detail": "%s 非交易日（%s），不落盘"
                                % (_ds(td), day_mode),
                      "day_mode": day_mode, "missing_years": missing}

    if not force_offline:
        snap, info = collect_term_online(
            symbols=symbols, trade_date=trade_date, ann_date=ann_date,
            as_of=as_of, mode=mode, save=save,
            timeout=timeout, progress=progress)
        if snap is not None:
            return snap, {"degraded": False, "detail": info,
                          "day_mode": day_mode}
        reason = info
    else:
        reason = "用户指定 --offline"

    # ★ 先算、不写盘，判断同日是否已有更高口径的快照
    snap2, info2 = collect_term_offline(
        trade_date=trade_date, ann_date=ann_date, symbols=symbols,
        as_of=as_of, mode=mode, save=False)
    if snap2 is None:
        return None, {"degraded": True, "reason": reason,
                      "detail": info2, "error": True,
                      "day_mode": day_mode}

    old_src = _existing_source("term", snap2["trade_date"])
    blocked = bool(save and old_src and old_src != "contracts.json"
                   and not allow_downgrade)
    detail = info2
    if save and not blocked:
        ok, path = save_snapshot(snap2)
        detail = path if ok else "落盘失败"
    return snap2, {"degraded": True, "reason": reason,
                   "detail": detail, "blocked": blocked,
                   "day_mode": day_mode,
                   "blocked_note": (
                       "同日已有在线快照（source=%s），降级快照未写盘，"
                       "避免口径污染" % old_src) if blocked else ""}

    """统一入口：在线优先，未通过能力探测则**显式降级**到 contracts.json。

    返回值多带一个 degraded 标记，方便 ni.py 打印「为什么走了兜底」。
    """
    if not force_offline:
        snap, info = collect_term_online(
            symbols=symbols, trade_date=trade_date, ann_date=ann_date,
            as_of=as_of, mode=mode, save=save,
            timeout=timeout, progress=progress)
        if snap is not None:
            return snap, {"degraded": False, "detail": info}
        reason = info
    else:
        reason = "用户指定 --offline"
    snap2, info2 = collect_term_offline(
        trade_date=trade_date, ann_date=ann_date, symbols=symbols,
        as_of=as_of, mode=mode, save=save)
    return snap2, {"degraded": True, "reason": reason,
                   "detail": info2}


# ══════════════════════════════════════════════ P1 仓单 / 库存：纯函数解析器
class _Table(HTMLParser):
    """极简表格提取：只取 <tr> 里的 <td>/<th> 文本。"""

    def __init__(self):
        HTMLParser.__init__(self)
        self.rows, self._row, self._cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            txt = "".join(self._cell).strip()
            txt = re.sub(r"\s+", " ", txt)
            if self._row is not None:
                self._row.append(txt)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


def table_rows(html):
    p = _Table()
    try:
        p.feed(html or "")
    except Exception:
        pass
    return p.rows


def parse_shfe_dailystock(text):
    """上期所仓单日报 .dat（JSON）。

    官网/会员接口返回字段在不同版本里叫法不一，这里按「能识别就收」
    处理：VARNAME(品种) / REGNAME(仓库) / WRTWGHTS(仓单量) /
    WRTCHANGE(增减)，并兼容 o_cursor 包装与中文键。
    ⚠ 未拿到真实样本前，本解析器用内置样例断言；本机跑
      `fund probe-receipt --source shfe` 可核对字段是否对得上。
    """
    try:
        obj = json.loads(text)
    except Exception:
        return []
    if isinstance(obj, dict):
        for k in ("o_cursor", "data", "rows", "cursor", "result"):
            if isinstance(obj.get(k), list):
                obj = obj[k]
                break
    if not isinstance(obj, list):
        return []
    out = []
    for r in obj:
        if not isinstance(r, dict):
            continue
        sym = (r.get("VARNAME") or r.get("PRODUCTID") or
               r.get("varname") or r.get("品种") or "").strip()
        wh = (r.get("REGNAME") or r.get("WHNAME") or
              r.get("仓库") or "").strip()
        vol = _num(r.get("WRTWGHTS") or r.get("VOL") or
                   r.get("仓单数量") or r.get("today"))
        chg = _num(r.get("WRTCHANGE") or r.get("CHG") or
                   r.get("增减") or 0)
        if vol is None:
            continue
        out.append({"symbol": sym, "warehouse": wh,
                    "volume": vol, "change": chg or 0.0})
    return out


def parse_czce_warehouse(html):
    """郑商所仓单日报 HTML 表格。

    典型列：品种 / 仓库 / 昨日仓单量 / 今日仓单量 / 增减。
    只收「能解析出 ≥2 个数字」的行，跳过表头与合计行。
    """
    out = []
    for row in table_rows(html):
        if len(row) < 3:
            continue
        nums = [_num(c) for c in row]
        vals = [v for v in nums if v is not None]
        if len(vals) < 2:
            continue
        joined = " ".join(row)
        if any(k in joined for k in ("合计", "总计", "品种", "仓单量")):
            continue
        sym = ""
        for c in row[:2]:
            m = re.search(r"\b([A-Z]{1,3})\b", c)
            if m:
                sym = m.group(1)
                break
        out.append({"symbol": sym, "warehouse": row[1] if len(row) > 1 else "",
                    "volume": vals[-2] if len(vals) >= 2 else vals[-1],
                    "change": vals[-1]})
    return out


def parse_dce_warehouse(text):
    """大商所仓单日报（CSV / 制表符文本）。"""
    out = []
    try:
        dialect = csv.Sniffer().sniff(text[:1024], delimiters=",\t;")
    except Exception:
        dialect = csv.excel
    for row in csv.reader(io.StringIO(text), dialect):
        if len(row) < 3:
            continue
        vals = [_num(c) for c in row]
        nums = [v for v in vals if v is not None]
        if len(nums) < 2:
            continue
        joined = " ".join(row)
        if any(k in joined for k in ("合计", "品种", "仓单量", "昨日")):
            continue
        out.append({"symbol": row[0].strip(),
                    "warehouse": row[1].strip() if len(row) > 1 else "",
                    "volume": nums[-2] if len(nums) >= 2 else nums[-1],
                    "change": nums[-1]})
    return out


def parse_cffex_rank(html):
    """中金所成交持仓排名 HTML。

    ⚠ 公开的是**会员代理持仓排名**，不是「主力意图」；大户报告台账
      属监管内部、不对外公开。本函数只做结构化，不做方向解读。
    """
    rows = table_rows(html)
    out, section = [], ""
    for row in rows:
        joined = " ".join(row)
        if "持买单量" in joined:
            section = "long"
        elif "持卖单量" in joined:
            section = "short"
        elif "成交量" in joined:
            section = "volume"
        if len(row) < 3:
            continue
        name = next((c for c in row if c and not re.fullmatch(
            r"[\d,\.\-\+% ]+", c)), "")
        nums = [_num(c) for c in row if _num(c) is not None]
        if not name or len(nums) < 2:
            continue
        if any(k in name for k in ("会员", "名次", "合计", "简称")):
            continue
        out.append({"member": name, "section": section,
                    "volume": nums[0], "change": nums[1] if len(nums) > 1 else 0.0})
    return out


def aggregate_receipt(rows):
    """按品种汇总仓单量与增减，返回 {SYM: {total, change, warehouses}}。"""
    agg = {}
    for r in rows or []:
        s = (r.get("symbol") or "").upper().strip()
        if not s:
            continue
        a = agg.setdefault(s, {"total": 0.0, "change": 0.0,
                               "warehouses": 0})
        a["total"] += _num(r.get("volume")) or 0.0
        a["change"] += _num(r.get("change")) or 0.0
        a["warehouses"] += 1
    return agg


def build_receipt_snapshot(parsed, trade_date, source, ann_date=None,
                           weekly=False, save=True):
    """解析器输出 → 统一快照（自动算 available_date）。"""
    agg = aggregate_receipt(parsed)
    if not agg:
        return None, "解析结果为空（字段是否对得上？先跑 fund probe-receipt）"
    snap = snapshot("receipt", trade_date, source, ann_date=ann_date,
                    weekly=weekly, items=agg,
                    n_warehouses=len(parsed))
    if save:
        ok, path = save_snapshot(snap)
        return snap, path if ok else "落盘失败"
    return snap, "未落盘"


# ══════════════════════════════════════════════ 网络层（与解析器分离）
def fetch(url, timeout=15.0, headers=None):
    """标准库 GET；网络层单独，便于离线断言解析器。

    ⚠ 交易所站点对 UA / Referer 敏感（实测 CZCE 返回 412、SHFE 403），
      失败时返回 (False, 原因)，不抛异常，不重试轰炸。
    """
    import urllib.request
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    if headers:
        h.update(headers)
    try:
        req = urllib.request.Request(url, headers=h)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        for enc in ("utf-8", "gbk", "gb18030"):
            try:
                return True, raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return True, raw.decode("utf-8", "replace")
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, str(e)[:150])


RECEIPT_SOURCES = {
    # ⚠ 这些地址是「公开页面模板」，需本机 probe 确认当期格式。
    #   上期所会员 API（query-daily-warehouse-stocks）要会员号，
    #   普通账号用不了，故不写进这里。
    "shfe": ("https://www.shfe.com.cn/data/dailydata/{ymd}dailystock.dat",
             parse_shfe_dailystock),
    "czce": ("https://www.czce.com.cn/cn/DFSStaticFiles/Future/{y}/{ymd}/"
             "FutureDataWH.htm", parse_czce_warehouse),
    "dce": ("http://www.dce.com.cn/publicweb/quotesdata/warehouseReceipt.html",
            parse_dce_warehouse),
    "cffex": ("http://www.cffex.com.cn/ccpm/?productid=T", parse_cffex_rank),
}


def probe_receipt(source="cffex", trade_date=None, timeout=15.0):
    """一次性探测某个公开页面是否可达、字段是否对得上（不落盘）。

    这是给 P1 用的「能力探测」：解析出来的行数 > 0 才算通过。
    """
    if source not in RECEIPT_SOURCES:
        return {"ok": False, "error": "未知数据源 %s" % source}
    tpl, parser = RECEIPT_SOURCES[source]
    d = _d(trade_date) or dt.date.today()
    url = tpl.format(ymd=d.strftime("%Y%m%d"), y=d.year,
                     ymd_dash=d.strftime("%Y-%m-%d"))
    ok, payload = fetch(url, timeout=timeout)
    if not ok:
        return {"ok": False, "source": source, "url": url,
                "error": payload,
                "hint": "站点可能要求特定 UA/Referer 或已改版；"
                        "以交易所官网当期公告为准"}
    rows = parser(payload)
    return {"ok": bool(rows), "source": source, "url": url,
            "n_rows": len(rows), "sample": rows[:3],
            "hint": "" if rows else "页面可达但没解析出数据行，字段可能已改版"}


# ══════════════════════════════════════════════ 验证守门（先验后接）
def verify_term(symbol="NI", as_of=None, forwards=(1, 5, 10, 20),
                 series="term"):
    """对展期收益率序列做样本外 + 多重检验。

    ⚠ 硬门槛：可用样本 < MIN_SAMPLES 直接拒绝下结论。
      v2.27.8 实测已推翻「免费版拿不到多合约历史」：query_quotes(expired=True)
      能列 75 个历史合约、日线自带 close_oi，所以可回填到独立序列 hist/。
      但**回填也不能绕过门槛**，且 p 值按有效独立样本折算（重叠前瞻打折）。
    ⚠ 返回 ok=False 不是失败，是**正确行为**。
    """
    recs = load_series("term", symbol=symbol, as_of=as_of, series=series)
    usable = [(r["trade_date"], _num((r["value"] or {}).get("roll_yield")))
              for r in recs]
    usable = [(d, v) for d, v in usable if v is not None]
    # ★ v2.27.2 口径一致性守门：兜底(approx) 与在线(quote) 不许混拼。
    #   用户本机已有一份 contracts.json 兜底快照，在线修好后跑一次
    #   就会新增 tqsdk 快照 —— 不拦住，IC 算的就是两种口径的混合物。
    sigs = set()
    for r in recs:
        v = r["value"] or {}
        sigs.add((str(r["raw"].get("source") or "?"),
                  str(v.get("price_source") or "?"),
                  str(v.get("expiry_source") or "?")))
    if len(sigs) > 1:
        return {"ok": False, "symbol": symbol, "series": series,
                "n": len(recs), "need": MIN_SAMPLES,
                "reason": ("序列混了 %d 种口径 %s；不同 price_source / "
                           "expiry_source 的展期收益率不可混拼"
                           % (len(sigs), sorted(sigs))),
                "hint": ("删除 data/fund/term/ 下的兜底快照"
                         "（source=contracts.json），只保留同一来源再逐日累积。"
                         "兜底数据可再生，删除不影响账本与行情。")}
    if len(usable) < MIN_SAMPLES:
        return {"ok": False, "symbol": symbol, "series": series,
                "n": len(usable), "need": MIN_SAMPLES,
                "reason": "可用样本 %d 根，未达 %d 根硬门槛；拒绝下结论"
                          % (len(usable), MIN_SAMPLES),
                "hint": "继续逐日采集。攒够之前不做 IC，不调权重，不进评级。"}
    # 样本足够时才复用 tech_validate 的统计工具
    try:
        import tech_validate as V
    except Exception as e:
        return {"ok": False, "reason": "tech_validate 不可用：%s" % e,
                "n": len(usable)}
    # ★ v2.27.10：重叠前瞻窗口让样本不独立，**每个窗口重叠程度不同**。
    #   v2.27.9 用 n_eff = n / max(forwards) 套在所有窗口上，对 1 日窗口
    #   过度惩罚（用户实测 662 根、fmax=20 → 全部窗口只用 33 根算 p）。
    #   正确口径是按窗口长度分别折算：n_eff(f) = max(20, n / f)。
    #   这仍是保守方向（不会伪造显著），但不再把短窗口一起打没。
    fmax = max(forwards)
    n_eff = max(20, int(len(usable) / fmax))   # 最保守值，仅用于汇总说明
    out = {"ok": True, "symbol": symbol, "series": series,
           "n": len(usable), "n_eff": n_eff, "fmax": fmax,
           "windows": {}, "n_tests": len(forwards),
           "bonf_threshold": V.ALPHA / len(forwards),
           "n_eff_rule": "max(20, n / f) 按窗口分别折算"}
    # ★ v2.27.10 性能：日线只读一次（旧版在循环里 H.load 662 次，
    #   每次都要重读 2851 行 CSV 并跑 purge_future），并预建日期→下标字典。
    #   结果逐值不变，只是把 O(n×m) + 662 次文件 IO 降到 O(m + n)。
    try:
        import history as H
        code = symbol if symbol.endswith("0") else symbol + "0"
        hrows = H.load(code)
    except Exception:
        hrows = []
    hidx = {(x.get("date") or "")[:10]: j for j, x in enumerate(hrows)}
    pairs = []
    for i in range(len(usable) - fmax):
        d, r0 = usable[i]
        # 用本地日线取前瞻收益（无未来函数：只用 as_of 之前的 close）
        if not hrows:
            break
        idx = hidx.get(d)
        if idx is None:
            continue
        p0 = _num(hrows[idx].get("close"))
        if not p0:
            continue
        fw = {}
        for f in forwards:
            if idx + f < len(hrows):
                p1 = _num(hrows[idx + f].get("close"))
                fw[f] = (p1 - p0) / p0 * 100 if p1 else None
        pairs.append((r0, fw))
    for f in forwards:
        ic, n = V._pearson([p[0] for p in pairs],
                           [p[1].get(f) for p in pairs], min_n=20)
        neff_f = min(n, max(20, int(len(usable) / f)))
        p = V.p_from_ic(ic, neff_f)
        padj, ok = V.bonferroni(p, len(forwards))
        out["windows"][f] = {"ic": ic, "n": n, "n_eff": neff_f, "p": p,
                             "p_bonf": padj, "significant": ok}
    out["survived"] = [f for f in forwards
                       if out["windows"][f]["significant"]]
    eff_desc = "、".join("%d日:%d根" % (f, out["windows"][f]["n_eff"])
                        for f in forwards)
    out["hint"] = ("校正后存活窗口：%s（有效独立样本按窗口折算：%s）"
                   % (out["survived"], eff_desc)) \
        if out["survived"] else \
        ("校正后零项存活：只展示，不进评级"
         "（有效独立样本按窗口折算：%s）" % eff_desc)
    return out


def render_verify(res):
    """把守门结果打成人话。"""
    L = ["# 非价量因子 · 样本外验证", ""]
    if not res.get("ok"):
        L += ["## 结论：暂不下结论", "",
              "- 品种：`%s`，序列：`%s`"
              % (res.get("symbol", "?"), res.get("series", "term")),
              "- 可用样本：**%s 根** / 门槛 %s 根" % (res.get("n", 0),
                                                res.get("need", MIN_SAMPLES)),
              "- 原因：%s" % res.get("reason", ""),
              "- 口径：%s" % ("单一来源" if "混了" not in
                            res.get("reason", "") else "多种来源混合"),
              "", "> %s" % res.get("hint", ""), "",
              "这是**正确行为**，不是失败。序列：%s。攒够之前任何 IC 都是噪声。"
              % res.get("series", "term"),
              ""]
        return "\n".join(L)
    L += ["## 结论", "",
          "- 品种 `%s`，序列 `%s`，样本 %d 根"
          % (res["symbol"], res.get("series", "term"), res["n"]),
          "- 有效独立样本按窗口折算 `max(20, n/f)`（前瞻窗口重叠已打折）",
          "- Bonferroni 阈值 p<%.5f" % res["bonf_threshold"],
          "- 校正后存活窗口：%s" % (res["survived"] or "无"), "",
          "| 窗口 | IC | n | 有效n | p | p(校正) | 显著 |",
          "|---|---:|---:|---:|---:|---:|:---:|"]
    for f, d in res["windows"].items():
        L.append("| %s日 | %+.4f | %s | %s | %s | %s | %s |"
                 % (f, d["ic"] or 0, d["n"], d.get("n_eff", d["n"]),
                    ("%.5f" % d["p"]) if d["p"] is not None else "—",
                    ("%.5f" % d["p_bonf"]) if d["p_bonf"] is not None else "—",
                    "✓" if d["significant"] else "×"))
    L += ["", "> %s" % res["hint"], ""]
    return "\n".join(L)
