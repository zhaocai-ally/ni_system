# -*- coding: utf-8 -*-
"""
行情模块：实时报价抓取、本地日线库、ATR 管理、板块联动分析
数据源：新浪期货行情接口（全品种连续合约）
历史数据接口不可用，因此日线库由每次 quote 累积或 CSV 导入，ATR 支持手动校准
"""
import csv, json, os, re, urllib.request
from datetime import datetime

import universe as _U
from engine import CST, DATA_DIR, now

CACHE = os.path.join(DATA_DIR, "daily.csv")
ATR_FILE = os.path.join(DATA_DIR, "atr.json")
PRICE_CACHE = os.path.join(DATA_DIR, "price_cache.json")

# 新浪期货代码映射：全品种由 universe 提供
SINA_CODES = {c: _U.sina_code(c) for c in _U.ALL}

# 默认监控池（避免一次抓 69 个；--all 可全量）
DEFAULT_WATCH = ["NI", "SS", "CU", "AL", "ZN", "SN", "AU", "AG",
                 "RB", "HC", "I", "J", "JM", "SC", "FU", "TA", "MA",
                 "M", "Y", "P", "C", "SR", "CF", "RM", "IF"]

# 板块分组：用 universe 的板块表
SECTORS = {k: v for k, v in _U.SECTORS.items()}

# 与沪镍关联度（用于背离判定）
NI_CORR = {"SS": 0.9, "CU": 0.7, "AL": 0.6, "ZN": 0.65, "SN": 0.6,
           "RB": 0.3, "HC": 0.3, "I": 0.25}

# 参考品种（只监控不交易）
WATCH_ONLY = [c for c in SINA_CODES if c not in ("NI", "SS")]

HEADERS = {"Referer": "https://finance.sina.com.cn", "User-Agent": "Mozilla/5.0"}


# ---------------------------------------------------------------- 抓取
def _sina_code_for(sym):
    """
    新浪行情代码：
      主连/连续  NI      -> nf_NI0
      具体合约  NI2612  -> nf_NI2612

    ⚠ 实测坑：原先只有 SINA_CODES（全是 nf_XX0 主连），
      传入具体合约 NI2612 时 .get() 返回 None → 静默取不到价。
      后果：alert / daemon / ticker 对具体合约**完全失效**，
      而用户持仓登记的正是 NI2612，守护进程形同虚设。
      这里补上具体合约直连，取不到时由调用方回退主连。
    """
    if sym in SINA_CODES:
        return SINA_CODES[sym]
    m = re.match(r"^([A-Za-z]+)(\d{3,4})$", str(sym).strip())
    if m and m.group(1).upper() in _U.ALL:
        return "nf_" + str(sym).strip().upper()
    return None


def _name_of(sym):
    """品种中文名；具体合约回退到基础品种名，避免 KeyError。"""
    try:
        return _U.ALL[sym]["name"]
    except Exception:
        pass
    m = re.match(r"^([A-Za-z]+)(\d{3,4})$", str(sym).strip())
    if m and m.group(1).upper() in _U.ALL:
        return _U.ALL[m.group(1).upper()]["name"] + str(sym)[len(m.group(1)):]
    return str(sym)


def fetch_symbol(sym):
    """抓取单个品种实时行情；商品与金融期货字段位置不同，分别解析"""
    code = _sina_code_for(sym)
    if not code:
        return None
    _nm = _name_of(sym)
    url = f"https://hq.sinajs.cn/list={code}"
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        raw = urllib.request.urlopen(req, timeout=15).read().decode("gbk", "ignore")
        if '="' not in raw:
            return None
        body = raw.split('="')[1].rstrip('";\n')
        f = body.split(",")

        def num(x):
            try:
                return float(x)
            except Exception:
                return 0.0

        # 判据：商品期货首位是中文名，金融期货首位是数字
        _is_fin = f[0].replace(".", "").replace("-", "").isdigit() and len(f) >= 40
        if _is_fin:
            return dict(symbol=sym, name=_nm, time=(f[37] if len(f) > 37 else ""),
                        open=num(f[0]), high=num(f[1]), low=num(f[2]), last=num(f[3]),
                        prev_settle=num(f[13]), bid=num(f[16]), ask=num(f[26]),
                        volume=num(f[4]), oi=num(f[6]),
                        date=(f[36] if len(f) > 36 else ""), ok=True, fmt="financial")
        # 商品期货：含中文名与时间字段，字段数 ≥ 18
        if len(f) >= 18:
            return dict(symbol=sym, name=f[0], time=f[1], open=num(f[2]),
                        high=num(f[3]), low=num(f[4]), bid=num(f[6]), ask=num(f[7]),
                        last=num(f[8]), prev_settle=num(f[10]), oi=num(f[13]),
                        volume=num(f[14]), date=f[17], ok=True, fmt="commodity")
        # 金融期货：无名称，字段较少（映射为推断值）
        if len(f) >= 8:
            return dict(symbol=sym, name=_nm, time="",
                        open=num(f[0]), high=num(f[1]), low=num(f[2]),
                        last=num(f[3]), prev_settle=num(f[7]), bid=num(f[3]),
                        ask=num(f[3]), volume=num(f[4]), oi=num(f[6]),
                        date="", ok=True, fmt="financial")
        return None
    except Exception as e:
        return dict(symbol=sym, ok=False, err=f"{type(e).__name__}: {str(e)[:80]}")


def fetch_lme():
    """LME 镍（外盘参考），经 westock；失败返回 None"""
    import subprocess
    try:
        out = subprocess.run(["westock", "quote", "hf_NID", "--raw"],
                             capture_output=True, text=True, timeout=45)
        if out.returncode != 0:
            return None
        d = json.loads(out.stdout.strip())
        if isinstance(d, dict) and "sections" in d:
            rows = d["sections"][0].get("rows") or d["sections"][0].get("data")
            d = rows[0] if rows else {}
        elif isinstance(d, list):
            d = d[0] if d else {}
        return dict(name="LME镍", last=d.get("lastPrice"), pct=d.get("changePct"),
                    currency=d.get("currency", "USD"), time=d.get("updateTime"))
    except Exception:
        return None


# ---------------------------------------------------------------- 日线库
def load_daily():
    if not os.path.exists(CACHE):
        return []
    with open(CACHE, "r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def save_daily(rows):
    os.makedirs(DATA_DIR, exist_ok=True)
    cols = ["date", "symbol", "open", "high", "low", "close", "prev_settle", "oi", "volume"]
    with open(CACHE, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})


def record_today(sym, q):
    rows = load_daily()
    d = q.get("date") or now().strftime("%Y-%m-%d")
    row = dict(date=d, symbol=sym, open=q["open"], high=q["high"], low=q["low"],
               close=q["last"], prev_settle=q["prev_settle"], oi=q["oi"], volume=q["volume"])
    for i, r in enumerate(rows):
        if r["date"] == d and r["symbol"] == sym:
            rows[i] = row
            break
    else:
        rows.append(row)
    rows.sort(key=lambda r: (r["date"], r["symbol"]))
    save_daily(rows)
    return len(rows)


def true_ranges(sym):
    rows = [r for r in load_daily() if r["symbol"] == sym]
    trs = []
    prev_close = None
    for r in rows:
        try:
            h, l, c, ps = float(r["high"]), float(r["low"]), float(r["close"]), float(r["prev_settle"] or 0)
        except Exception:
            continue
        if h <= 0 or l <= 0:
            continue
        base = prev_close if prev_close else (ps if ps else c)
        trs.append((r["date"], max(h - l, abs(h - base), abs(l - base))))
        prev_close = c
    return trs


# ---------------------------------------------------------------- ATR
def atr_state():
    if not os.path.exists(ATR_FILE):
        return {}
    with open(ATR_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def set_atr(sym, value, source):
    st = atr_state()
    st[sym] = dict(value=float(value), source=source, updated=now().strftime("%Y-%m-%d %H:%M"))
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(ATR_FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    return st[sym]


ATR_REAL_FILE = os.path.join(DATA_DIR, "atr_real.json")


def atr_real(sym):
    """读取真实 ATR 库（由 history.update 生成）"""
    if not os.path.exists(ATR_REAL_FILE):
        return None
    with open(ATR_REAL_FILE, "r", encoding="utf-8") as f:
        db = json.load(f)
    return db.get("data", {}).get(sym)


def atr_real_meta():
    if not os.path.exists(ATR_REAL_FILE):
        return {}
    with open(ATR_REAL_FILE, "r", encoding="utf-8") as f:
        return {k: v for k, v in json.load(f).items() if k != "data"}


def get_atr(sym, period=14, style=None, price=None):
    """
    ATR 优先级：
      1. 手动设定（atr set，来自交易软件）
      2. 真实历史库（Wilder ATR，来自新浪日线）★ 推荐
      3. 本地日线库实测（quote 累积）
      4. 内置 atr_pct 估算（回退，偏差可达 3 倍）
    style 非 None 时按周期折算（intraday 用日线/√4，trend ×√5）

    ⚠ 具体合约（NI2612 / SS2601 / C2701）在入口统一归一化到连续合约。
      原因：具体合约没有历史缓存，会一路回退到「内置估算」并算出 0，
      后果分两种——
        · backtest：risk_per // (0 × m) → ZeroDivisionError 崩溃
        · stress：  止损宽度 0 → 所有情景亏损 0 元，输出「零风险」的假安全结论
      后者不崩溃但会误导，比崩溃更危险。归一化后拿连续合约的真实 ATR。
    """
    if sym and sym not in _U.ALL:
        try:
            from engine import _contract_base as _cb
            _b = _cb(sym)
            if _b and _b in _U.ALL:
                sym = _b
        except Exception:
            pass  # 归一化失败就用原值，不改变原有报错路径
    st = atr_state().get(sym)
    if st:
        base, src, n = st["value"], f"手动设定（{st['source']}，{st['updated']}）", None
    elif style:
        # ★ 优先：分周期真实 ATR（intraday→60分钟线实测，swing/trend→日线实测）
        import history as _H
        a = _H.atr_by_style(sym, style)
        if a["source"] == "实测":
            return a["value"], a["note"], None
        base, src, n = a["value"], a["note"] + "（回退估算）", None
    else:
        try:
            import history as _H
            _a = _H.atr_by_style(sym, "swing")
            if _a["source"] == "实测":
                return _a["value"], _a["note"], None
        except Exception:
            pass
        r = atr_real(sym)
        if r and r.get("atr14"):
            base = r["atr14"]
            pctile = r.get("pctile")
            src = f"真实 ATR14 Wilder（{r['n']}根 {r['start']}→{r['end']}）"
            if pctile is not None:
                lvl = "低" if pctile < 0.3 else ("高" if pctile > 0.7 else "中")
                src += f"·波动率{lvl}位({pctile*100:.0f}%)"
            n = r["n"]
        else:
            trs = true_ranges(sym)
            if len(trs) >= max(3, period // 3):
                vals = [t[1] for t in trs][-period:]
                base = sum(vals) / len(vals)
                src = f"本地日线库 ATR({len(vals)}) 实测"
                n = len(vals)
            else:
                v = _U.ALL.get(sym, {})
                px = price or _U.REF_PRICE.get(sym) or 0
                base = px * v.get("atr_pct", 0.01)
                src = "⚠ 内置估算（偏差可达 3 倍，建议跑 history update）"
                n = len(trs)
    if style and base > 0:
        import math
        if style == "intraday":
            base = base / (4 ** 0.5)
            src += " ÷√4→日内"
        elif style == "trend":
            base = base * (5 ** 0.5)
            src += " ×√5→周度"
    return base, src, n


def import_csv(path, sym):
    need = {"date", "high", "low", "close"}
    with open(path, "r", encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        if not need.issubset(set(rd.fieldnames or [])):
            raise ValueError(f"CSV 必须包含列：{', '.join(sorted(need))}，实际：{rd.fieldnames}")
        incoming = list(rd)
    rows = [r for r in load_daily() if r["symbol"] != sym]
    for r in incoming:
        r = dict(r)
        r["symbol"] = sym
        for k in ("open", "prev_settle", "oi", "volume"):
            r.setdefault(k, "")
        rows.append(r)
    rows.sort(key=lambda r: r["date"])
    save_daily(rows)
    return len(incoming)


# ---------------------------------------------------------------- 缓存
def cache_price(sym, px):
    c = {}
    if os.path.exists(PRICE_CACHE):
        # ⚠ 曾直接 json.load —— 文件被写坏（断电/并发写/落盘中断）时会抛
        #   JSONDecodeError，一路冒到顶层，让 daily / quote 整个命令崩掉。
        #   缓存只是降级用的副本，坏了就该重置，不该拖垮主流程。
        try:
            with open(PRICE_CACHE, "r", encoding="utf-8") as f:
                _raw = f.read().strip()
            c = json.loads(_raw) if _raw else {}
            if not isinstance(c, dict):
                c = {}
        except Exception:
            try:
                _bak = PRICE_CACHE + ".broken"
                if os.path.exists(PRICE_CACHE):
                    os.replace(PRICE_CACHE, _bak)
            except Exception:
                pass
            c = {}
    c[sym] = dict(px=px, time=now().strftime("%Y-%m-%d %H:%M"))
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(PRICE_CACHE, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=2)


def _from_history_last(sym):
    """
    备用源：用历史日线最后一根收盘价。
    ⚠ 与主源 hq.sinajs.cn 不同域名/接口（stock.finance.sina.com.cn），
      因此具备一定的独立容灾价值；但仍是新浪体系，非真正多源。
    """
    try:
        import history as H
        rows = H.load(f"{sym}0")
        if not rows:
            return None
        last = rows[-1]
        return dict(symbol=sym, name=_U.ALL[sym]["name"], time="",
                    open=float(last["open"]), high=float(last["high"]),
                    low=float(last["low"]), last=float(last["close"]),
                    prev_settle=float(last.get("settle") or 0),
                    bid=0.0, ask=0.0, volume=float(last.get("volume") or 0),
                    oi=float(last.get("oi") or 0), date=last["date"],
                    ok=True, fmt="history")
    except Exception:
        return None


def quote_resilient(sym):
    """
    带降级的行情获取。返回 (quote, source, stale_days, warning)

    ⚠ 为什么需要：全系统原先只依赖 hq.sinajs.cn 一个域名，
      该域名不可用时所有功能静默降级到缓存价，用户不知道价格是陈旧的 ——
      用昨天的价格算今天的仓位，是危险的。

    三级降级：
      1. 实时主源 hq.sinajs.cn
      2. 备用源：历史日线最后收盘（不同接口）
      3. 本地缓存价（明确标注陈旧天数并告警）
    """
    q = fetch_symbol(sym)
    if q and q.get("last", 0) > 0:
        return q, "实时（hq.sinajs.cn）", 0, None

    q2 = _from_history_last(sym)
    if q2 and q2.get("last", 0) > 0:
        try:
            from datetime import date
            d0 = date.fromisoformat(q2["date"])
            # ⚠ 用 E.now().date() 而非 date.today()：后者跟随系统时区。
            #   Arch/服务器默认 UTC，会让"今天"比北京时间晚 8 小时，
            #   在 00:00–08:00 区间把缓存陈旧天数多算一天。
            import engine as _E
            stale = (_E.now().date() - d0).days
        except Exception:
            stale = 1
        w = None
        if stale >= 1:
            w = (f"实时源不可用，已降级到历史收盘（{q2['date']}，"
                 f"滞后 {stale} 天）→ 价格可能已大幅偏离，不要据此开仓")
        return q2, f"历史收盘（{q2['date']}）", stale, w

    c = cached_price(sym)
    if c:
        px = c.get("px") or c.get("last") or 0
        if px > 0:
            stale = c.get("stale_days", 99)
            return (dict(symbol=sym, name=_name_of(sym), last=px,
                         open=px, high=px, low=px, prev_settle=px,
                         bid=0.0, ask=0.0, volume=0.0, oi=0.0,
                         date=c.get("date", ""), time="", ok=True,
                         fmt="cache"),
                    f"本地缓存（{c.get('date', '未知日期')}）", stale,
                    f"⚠ 实时与备用源均不可用，用的是本地缓存价 {px:,.0f}"
                    f"（{c.get('date','未知')}）→ 仅可用于粗估，禁止据此下单")
    return None, "全部源不可用", 99, "⚠ 实时源、备用源、本地缓存均不可用"


def cached_price(sym):
    if not os.path.exists(PRICE_CACHE):
        return None
    try:
        with open(PRICE_CACHE, "r", encoding="utf-8") as f:
            return json.load(f).get(sym)
    except (json.JSONDecodeError, ValueError, OSError):
        # ⚠ 缓存可能被写成空文件（网络失败时中断写入），
        #   不拦截会让 portfolio/watch 整条命令崩掉。
        #   实测复现：price_cache.json 为 0 字节时 json.load 直接抛异常。
        return None


# ---------------------------------------------------------------- 多品种
def fetch_all(symbols=None, batch=12):
    """批量抓取，返回 {sym: quote}"""
    symbols = list(symbols or DEFAULT_WATCH)
    out = {}
    for i in range(0, len(symbols), batch):
        grp = symbols[i:i + batch]
        url = "https://hq.sinajs.cn/list=" + ",".join(SINA_CODES[s] for s in grp)
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            raw = urllib.request.urlopen(req, timeout=25).read().decode("gbk", "ignore")
            for line in raw.strip().split("\n"):
                if '="' not in line:
                    continue
                tag = line.split('="')[0].replace("var hq_str_", "").strip()
                rev = {v: k for k, v in SINA_CODES.items()}
                sym = rev.get(tag)
                if not sym:
                    continue
                body = line.split('="')[1].rstrip('";\n')
                f = body.split(",")

                def num(x):
                    try:
                        return float(x)
                    except Exception:
                        return 0.0
                _is_fin = (f[0].replace(".", "").replace("-", "").isdigit()
                           and len(f) >= 40)
                if _is_fin:
                    q = dict(symbol=sym, name=_U.ALL[sym]["name"],
                             time=(f[37] if len(f) > 37 else ""),
                             open=num(f[0]), high=num(f[1]), low=num(f[2]),
                             last=num(f[3]), prev_settle=num(f[13]),
                             bid=num(f[16]), ask=num(f[26]),
                             volume=num(f[4]), oi=num(f[6]),
                             date=(f[36] if len(f) > 36 else ""),
                             ok=True, fmt="financial")
                elif len(f) >= 18:
                    q = dict(symbol=sym, name=f[0], time=f[1], open=num(f[2]), high=num(f[3]),
                             low=num(f[4]), bid=num(f[6]), ask=num(f[7]), last=num(f[8]),
                             prev_settle=num(f[10]), oi=num(f[13]), volume=num(f[14]),
                             date=f[17], ok=True, fmt="commodity")
                elif len(f) >= 8:
                    q = dict(symbol=sym, name=_U.ALL[sym]["name"], time="", open=num(f[0]),
                             high=num(f[1]), low=num(f[2]), last=num(f[3]),
                             prev_settle=num(f[7]), bid=num(f[3]), ask=num(f[3]),
                             volume=num(f[4]), oi=num(f[6]), date="", ok=True, fmt="financial")
                else:
                    continue
                if q["last"] > 0:
                    out[sym] = q
        except Exception:
            continue
    return out


def gap_watch():
    lme, ni = fetch_lme(), fetch_symbol("NI")
    if not lme or not lme.get("last") or not ni or not ni.get("ok"):
        return None
    try:
        pct = float(lme.get("pct"))
    except Exception:
        pct = None
    return dict(lme_last=lme["last"], lme_pct=pct, ni_last=ni["last"],
                ni_prev_settle=ni["prev_settle"], time=lme.get("time"))


def analyze_sectors(quotes):
    res = dict(sectors=[], divergences=[], breadth=None, alerts=[])
    chg = {}
    for sym, q in quotes.items():
        chg[sym] = ((q["last"] - q["prev_settle"]) / q["prev_settle"] * 100
                    if q.get("prev_settle") else 0.0)
    res["chg"] = chg

    for name, syms in SECTORS.items():
        vals = [(s, chg[s]) for s in syms if s in chg]
        if not vals:
            continue
        up = sum(1 for _, v in vals if v > 0.05)
        dn = sum(1 for _, v in vals if v < -0.05)
        n = len(vals)
        avg = sum(v for _, v in vals) / n
        ratio = max(up, dn) / n
        strength = "强共振" if ratio >= 0.8 else ("偏共振" if ratio >= 0.6 else "分化")
        res["sectors"].append(dict(name=name, avg=avg, up=up, dn=dn, n=n,
                                   ratio=ratio, strength=strength,
                                   detail=sorted(vals, key=lambda x: -x[1])))

    if chg:
        res["breadth"] = dict(up=sum(1 for v in chg.values() if v > 0.05),
                              down=sum(1 for v in chg.values() if v < -0.05),
                              flat=sum(1 for v in chg.values() if abs(v) <= 0.05),
                              total=len(chg))

    if "NI" in chg:
        ni = chg["NI"]
        for sym, w in sorted(NI_CORR.items(), key=lambda x: -x[1]):
            if sym not in chg or w < 0.5:
                continue
            d = ni - chg[sym]
            if abs(d) >= 1.0 and ni * chg[sym] < 0:
                res["divergences"].append(dict(symbol=sym, corr=w, ni=ni, other=chg[sym],
                                               diff=d, level="强背离" if abs(d) >= 2 else "背离"))
    for s in res["sectors"]:
        if s["name"] in ("有色",) and s["strength"] == "强共振" and abs(s["avg"]) >= 1.0:
            res["alerts"].append(f"有色板块强共振（同向 {s['ratio']*100:.0f}%，均幅 {s['avg']:+.2f}%）"
                                 f" → 趋势性行情，顺势概率高，但反向时杀伤也大")
    for d in res["divergences"]:
        res["alerts"].append(f"沪镍与{d['symbol']}（关联度{d['corr']:.2f}）{d['level']}："
                             f"沪镍 {d['ni']:+.2f}% vs {d['symbol']} {d['other']:+.2f}% → 价差可能回归")
    if res["breadth"]:
        b = res["breadth"]
        if b["total"] and max(b["up"], b["down"]) / b["total"] >= 0.8:
            res["alerts"].append(f"全市场普{'涨' if b['up'] > b['down'] else '跌'}"
                                 f"（{b['up']}涨/{b['down']}跌）→ 宏观情绪主导")
    return res


def last_bar_date(symbol):
    """本地日线最后一根的日期（YYYY-MM-DD），供输出标注价格基准日"""
    try:
        import history as _H
        return _H.last_bar_date(symbol)
    except Exception:
        return None
