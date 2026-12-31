# -*- coding: utf-8 -*-
"""成交流水（逐笔成交）→ 完整交易的配对导入。

券商导出的「历史成交」是【逐笔流水】：开仓一行、平仓一行。
本系统记录的是【完整交易】：一笔含 开仓时间/开仓价/平仓价/手数/净盈亏。
所以导入的核心难点是【配对】。

配对依据不是猜的，而是用【平仓盈亏】反解开仓价：
    多头（平仓为卖）：开仓价 = 平仓价 - 平仓盈亏 / (手数 × 合约乘数)
    空头（平仓为买）：开仓价 = 平仓价 + 平仓盈亏 / (手数 × 合约乘数)
再按 合约 + 方向 + 价格 精确匹配尚未使用的开仓记录。

这样配对结果【可验算】——不是按时间先后猜的，因此也能反过来暴露
源数据本身的问题（例如开仓记录缺失、时间戳错乱）。
"""

import os
import re
import csv
import json
from datetime import datetime

# 表头模糊匹配：不同券商列名不一样
HDR = {
    "date":     ("交易日期", "成交日期", "日期"),
    "contract": ("合约", "合约代码", "品种", "合约名称"),
    "time":     ("成交时间", "时间"),
    "bs":       ("买/卖", "买卖", "买卖标志", "方向"),
    "price":    ("成交价", "成交价格", "价格"),
    "qty":      ("手数", "成交手数", "数量"),
    "amount":   ("成交额", "成交金额", "金额"),
    "oc":       ("开/平", "开平", "开平标志"),
    "fee":      ("手续费", "费用", "手续费用"),
    "pnl":      ("平仓盈亏", "盈亏", "平仓盈亏/手续费"),
}


def _s(v):
    return str(v).strip() if v is not None else ""


def _f(v, default=0.0):
    t = _s(v).replace(",", "")
    if t in ("", "--", "-", "None"):
        return default
    try:
        return float(t)
    except Exception:
        return default


def _i(v, default=0):
    try:
        return int(_f(v, default))
    except Exception:
        return default


def _datestr(v):
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    t = _s(v)
    return t[:10] if t else ""


def _timestr(v):
    if isinstance(v, datetime):
        return v.strftime("%H:%M:%S")
    t = _s(v)
    if not t:
        return "00:00:00"
    if len(t) == 5:
        return t + ":00"
    return t[:8]


def _mkdt(d, t):
    ds, ts = _datestr(d), _timestr(t)
    if not ds:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(ds + " " + ts[:8], fmt)
        except Exception:
            pass
    try:
        return datetime.strptime(ds, "%Y-%m-%d")
    except Exception:
        return None


def _map_header(heads):
    """把实际列名映射到标准字段名"""
    m = {}
    for i, h in enumerate(heads):
        hs = _s(h)
        for key, names in HDR.items():
            if key in m:
                continue
            for n in names:
                if n and (hs == n or n in hs):
                    m[key] = i
                    break
    return m


def read_table(path):
    """读 xlsx / csv / txt，返回 [{标准字段: 原值}]"""
    ext = os.path.splitext(path)[1].lower()
    raw = []
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(path, data_only=True)
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                if any(c is not None and _s(c) for c in row):
                    raw.append(list(row))
    else:
        for enc in ("utf-8-sig", "gbk", "utf-8"):
            try:
                with open(path, "r", encoding=enc) as f:
                    raw = [r for r in csv.reader(f) if any(_s(c) for c in r)]
                break
            except Exception:
                continue
    if not raw:
        return []
    m = _map_header(raw[0])
    if "contract" not in m or "price" not in m:
        return []
    out = []
    for row in raw[1:]:
        def g(k):
            i = m.get(k)
            return row[i] if (i is not None and i < len(row)) else None
        out.append({
            "date": g("date"), "contract": g("contract"), "time": g("time"),
            "bs": g("bs"), "price": g("price"), "qty": g("qty"),
            "amount": g("amount"), "oc": g("oc"), "fee": g("fee"),
            "pnl": g("pnl"),
        })
    return out


def parse_fills(rows):
    """标准化为流水列表"""
    fills = []
    for r in rows:
        oc = _s(r.get("oc"))
        bs = _s(r.get("bs"))
        if oc not in ("开", "平") or bs not in ("买", "卖"):
            continue
        price = _f(r.get("price"))
        qty = _i(r.get("qty"), 1) or 1
        amt = _f(r.get("amount"))
        mult = round(amt / (price * qty), 6) if (amt and price and qty) else 1.0
        if mult <= 0:
            mult = 1.0
        dt = _mkdt(r.get("date"), r.get("time"))
        if dt is None:
            continue
        pnlraw = r.get("pnl")
        pnl = None if _s(pnlraw) in ("", "--", "-", "None") else _f(pnlraw)
        fills.append({
            "dt": dt, "contract": _s(r.get("contract")).upper(),
            "bs": bs, "oc": oc, "price": price, "qty": qty,
            "mult": mult, "fee": _f(r.get("fee")), "pnl": pnl,
        })
    fills.sort(key=lambda x: x["dt"])
    return fills


def _sym(contract):
    m = re.match(r"^([A-Za-z]+)", contract or "")
    return (m.group(1).upper() if m else (contract or "")).upper()


def _style(hold_days):
    if hold_days < 1:
        return "intraday"
    if hold_days < 10:
        return "swing"
    return "trend"


def pair_fills(fills):
    """配对：返回 (trades, unmatched_opens, orphan_closes)"""
    opens = [f for f in fills if f["oc"] == "开"]
    closes = [f for f in fills if f["oc"] == "平"]
    used = [False] * len(opens)
    trades, orphans = [], []

    for c in closes:
        long_side = (c["bs"] == "卖")          # 卖平 = 平掉多单
        side = "long" if long_side else "short"
        want_bs = "买" if long_side else "卖"
        qm = c["qty"] * c["mult"]
        if c["pnl"] is None or qm <= 0:
            orphans.append((c, "缺平仓盈亏，无法反推开仓价"))
            continue
        entry = c["price"] - c["pnl"] / qm if long_side else c["price"] + c["pnl"] / qm

        cand = []
        for i, o in enumerate(opens):
            if used[i] or o["contract"] != c["contract"] or o["bs"] != want_bs:
                continue
            if abs(o["price"] - entry) > 0.51:
                continue
            cand.append((abs((c["dt"] - o["dt"]).total_seconds()), i, o))
        if not cand:
            orphans.append((c, "找不到对应开仓记录（价格 %s）" % round(entry, 1)))
            continue
        # 优先取"平仓之前"且时间最接近的；都不在之前则取最接近的并标记异常
        before = [x for x in cand if x[2]["dt"] <= c["dt"]]
        pool = before or cand
        pool.sort(key=lambda x: x[0])
        _, idx, o = pool[0]
        used[idx] = True

        ts_warn = o["dt"] > c["dt"]
        hold = (c["dt"] - o["dt"]).total_seconds() / 86400.0
        net = round(c["pnl"] - (o["fee"] + c["fee"]), 2)
        trades.append({
            "time": c["dt"].strftime("%Y-%m-%d %H:%M"),
            "symbol": _sym(c["contract"]),
            "contract": c["contract"],
            "style": _style(max(hold, 0)),
            "side": side,
            "entry": round(o["price"], 1),
            "exit": round(c["price"], 1),
            "qty": c["qty"],
            "pnl": net,
            "gross": round(c["pnl"], 2),
            "fee": round(o["fee"] + c["fee"], 2),
            "note": "流水导入(成交明细配对)；手续费 %.2f+%.2f" % (o["fee"], c["fee"]),
            "violation": False,
            "opened_at": o["dt"].strftime("%Y-%m-%d %H:%M"),
            "hold_hours": round(max(hold, 0) * 24, 2),
            "_ts_warn": ts_warn,
        })

    unmatched = [o for i, o in enumerate(opens) if not used[i]]
    trades.sort(key=lambda t: t["time"])
    return trades, unmatched, orphans


def load(path):
    rows = read_table(path)
    fills = parse_fills(rows)
    return pair_fills(fills), fills, rows
