# -*- coding: utf-8 -*-
"""
节假日 / 休市数据源（多源容错）

设计原则
--------
1) 期货休市 ≠ 法定工作日。
   - 调休上班日（周末被调为工作日）交易所仍不开市：交易时段只认周一~周五。
   - 所以：休市 = 周末 OR 法定节假日；交易日 = 非周末 AND 非法定节假日。

2) 不猜。国务院放假安排一般前一年 11 月才公布，拿不到就明确报"数据不足"，
   绝不用规则推算（春节日期靠农历，推算必错）。

3) 多源容错，任一源失败自动降级，永远不会因为取不到数据而让系统崩掉。

数据源优先级
------------
  ① chinesecalendar 库（本地，无网络依赖，最稳）— 覆盖到其发布年份
  ② 联网 API（--net 显式开启）— 多个源依次尝试
  ③ 内置静态表（BUILTIN，仅已确认年份）— 兜底
"""
import json
import os
import datetime as _dt

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
CACHE_FILE = os.path.join(DATA_DIR, "holidays.json")

# ---------------------------------------------------------------- 内置兜底
# 只放【已确认】的年份。与 chinesecalendar 2026 数据逐条核对一致。
BUILTIN = {
    2026: {
        "2026-01-01": "元旦", "2026-01-02": "元旦", "2026-01-03": "元旦",
        "2026-02-15": "春节", "2026-02-16": "春节", "2026-02-17": "春节",
        "2026-02-18": "春节", "2026-02-19": "春节", "2026-02-20": "春节",
        "2026-02-21": "春节", "2026-02-22": "春节", "2026-02-23": "春节",
        "2026-04-04": "清明", "2026-04-05": "清明", "2026-04-06": "清明",
        "2026-05-01": "劳动节", "2026-05-02": "劳动节", "2026-05-03": "劳动节",
        "2026-05-04": "劳动节", "2026-05-05": "劳动节",
        "2026-06-19": "端午", "2026-06-20": "端午", "2026-06-21": "端午",
        "2026-09-25": "中秋", "2026-09-26": "中秋", "2026-09-27": "中秋",
        "2026-10-01": "国庆", "2026-10-02": "国庆", "2026-10-03": "国庆",
        "2026-10-04": "国庆", "2026-10-05": "国庆", "2026-10-06": "国庆",
        "2026-10-07": "国庆",
    },
}

# 联网源（--net 时依次尝试）。返回 JSON，需各自解析。
NET_SOURCES = [
    ("timor.tech", "https://timor.tech/api/holiday/year/{year}"),
    ("apihubs", "https://api.apihubs.cn/holiday/get?field=date,holiday_recess"
                "&date={year}0101,1231&size=400"),
]


# chinesecalendar 返回英文节名，转中文显示
CN_NAME = {
    "New Year's Day": "元旦",
    "Spring Festival": "春节",
    "Tomb-sweeping Day": "清明",
    "Labour Day": "劳动节",
    "Dragon Boat Festival": "端午",
    "Mid-autumn Festival": "中秋",
    "National Day": "国庆",
    "Anti-Fascist 70th Anniversary": "抗战胜利纪念日",
    "National Day and Mid-autumn Festival": "国庆中秋",
}


def cn(name):
    """英文节名 → 中文；已是中文则原样返回"""
    if not name:
        return "节假日"
    s = str(name)
    if any("\u4e00" <= c <= "\u9fff" for c in s):
        return s
    return CN_NAME.get(s, s)


# 人工/历史条目没有 kind 字段时，按描述关键字归类。
# ⚠ "无夜盘""提保""跳空""最后交易日"都是【开市日】的风险事件，
#   绝不能当休市日——否则 margin_regime 会把它们算进"连续休市天数"，
#   把普通交易日误判成长假前提保。
EXTRA_KW = (
    ("无夜盘", "nonight"),
    ("跳空", "gap"),
    ("提保", "margin"),
    ("最后交易日", "manual"),
    ("到期", "manual"),
    ("交割", "manual"),
    ("持仓须归零", "manual"),
)
CLOSED_KW = ("休市", "停市", "闭市")


def classify(date_str, desc, hol_map=None, cur_kind=None):
    """返回 (kind, is_closed)。is_closed=False 表示是开市日的额外事件。"""
    k = (cur_kind or "").lower()
    if k in ("margin", "nonight", "gap"):
        return k, False
    if k in ("weekend", "holiday", "manual"):
        return k, True
    d = str(desc or "")
    for kw, kind in EXTRA_KW:
        if kw in d:
            return kind, False
    if any(kw in d for kw in CLOSED_KW):
        return ("holiday" if (hol_map and date_str in hol_map)
                else "weekend"), True
    return "manual", True


def _d(s):
    return _dt.datetime.strptime(s, "%Y-%m-%d").date()


def _s(d):
    return d.strftime("%Y-%m-%d")


# ---------------------------------------------------------------- 源 ①
def _from_chinesecalendar(year):
    """本地库，无网络依赖。返回 (dict, None) 或 (None, 失败原因)"""
    try:
        import chinese_calendar as cc
    except Exception as e:
        return None, f"chinesecalendar 未安装（{type(e).__name__}）"
    try:
        h = getattr(cc.constants, "holidays", {}) or {}
        out = {}
        for d, name in h.items():
            if getattr(d, "year", None) == year:
                out[_s(d)] = cn(str(name))
        if not out:
            return None, f"chinesecalendar 无 {year} 年数据"
        return out, None
    except Exception as e:
        return None, f"chinesecalendar 读取失败：{type(e).__name__} {e}"


# ---------------------------------------------------------------- 源 ②
def _from_net(year, timeout=8):
    """联网源。沙盒/策略受限时全部失败，属正常降级路径。"""
    errs = []
    try:
        import urllib.request as _u
    except Exception:
        return None, "urllib 不可用"
    for name, tpl in NET_SOURCES:
        url = tpl.format(year=year)
        try:
            req = _u.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (ni-system holiday)"})
            with _u.urlopen(req, timeout=timeout) as r:
                raw = json.loads(r.read().decode("utf-8", "ignore"))
        except Exception as e:
            errs.append(f"{name}: {type(e).__name__}")
            continue
        got = _parse_net(name, raw, year)
        if got:
            return got, None
        errs.append(f"{name}: 返回无法解析")
    return None, "；".join(errs) or "无可用源"


def _parse_net(name, raw, year):
    """把不同源的返回统一成 {date_str: 名称}"""
    out = {}
    if name == "timor.tech":
        # {"holiday":{"01-01":true,"name":"元旦","date":"2026-01-01", ...}}
        hol = (raw or {}).get("holiday") or {}
        for k, v in hol.items():
            if not isinstance(v, dict):
                continue
            ds = v.get("date")
            if ds and str(ds).startswith(str(year)):
                out[str(ds)[:10]] = v.get("name") or "节假日"
    elif name == "apihubs":
        rows = ((raw or {}).get("data") or {}).get("list") or []
        for it in rows:
            ds = str(it.get("date") or "")[:10]
            if not ds.startswith(str(year)):
                continue
            # holiday_recess: 0 工作日 / 1 休息日(周末) / 2 节假日 / 3 调休上班
            if it.get("holiday_recess") in (2,):
                out[ds] = it.get("holiday_recess_name") or "节假日"
    return out or None


# ---------------------------------------------------------------- 源 ③
def _from_builtin(year):
    return dict(BUILTIN.get(year) or {}), None


# ---------------------------------------------------------------- 缓存
def _load_cache():
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_cache(d):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def holidays_for(year, net=False, force=False):
    """取某年法定节假日。返回 (dict, source, note)

    dict 为空表示数据不足（拿不到，不是"没有节假日"）。
    """
    cache = _load_cache() or {}
    key = str(year)
    got = (cache.get("years") or {}).get(key)
    if got and not force:
        return got.get("days", {}), got.get("src", "cache"), "缓存"

    tried = []
    for fn, tag in ((_from_chinesecalendar, "chinesecalendar"),
                    (_from_builtin, "内置表")):
        days, err = fn(year)
        if days:
            _persist(year, days, tag)
            return days, tag, ""
        if err:
            tried.append(f"{tag}：{err}")

    if net:
        days, err = _from_net(year)
        if days:
            _persist(year, days, "联网")
            return days, "联网", ""
        if err:
            tried.append(f"联网：{err}")

    return {}, "无", "；".join(tried) or "无可用源"


def _persist(year, days, src):
    cache = _load_cache()
    cache.setdefault("years", {})[str(year)] = dict(
        src=src, days=days,
        updated=_dt.datetime.now().strftime("%Y-%m-%d %H:%M"))
    cache["updated"] = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    _save_cache(cache)


# ---------------------------------------------------------------- 交易日
def is_trading_day(day, hol_map):
    """交易日 = 非周末 AND 非法定节假日"""
    if isinstance(day, str):
        day = _d(day)
    if day.weekday() >= 5:
        return False
    return _s(day) not in hol_map


def is_closed(day, hol_map):
    return not is_trading_day(day, hol_map)


def next_trading_days(start, n, hol_map):
    d = start if isinstance(start, _dt.date) else _d(str(start)[:10])
    out = []
    while len(out) < n and len(out) < 400:
        if is_trading_day(d, hol_map):
            out.append(d)
        d += _dt.timedelta(days=1)
    return out


# ---------------------------------------------------------------- 派生事件
def derive_events(closed_days, hol_map, today=None):
    """从休市日派生期货特有风险事件。

    closed_days: [(date_str, desc)] 已排序
    返回 [(date_str, kind, desc)]
      kind: margin=节前提保 / nonight=节前无夜盘 / gap=节后跳空
    """
    today = today or _dt.datetime.now().date()
    ev = []
    if not closed_days:
        return ev

    # 把连续休市日聚成"假期块"
    blocks = []
    cur = [_d(closed_days[0][0])]
    for ds, _ in closed_days[1:]:
        d = _d(ds)
        if (d - cur[-1]).days == 1:
            cur.append(d)
        else:
            blocks.append(cur)
            cur = [d]
    blocks.append(cur)

    for blk in blocks:
        n = len(blk)
        # 只有连续 ≥3 天（跨长假）才派生；单/双休日是常态，不告警
        if n < 3:
            continue
        start, end = blk[0], blk[-1]
        name = cn(hol_map.get(_s(start)) or hol_map.get(_s(end)) or "假期")
        # 节前最后 / 前 3 个交易日
        pre = next_trading_days(end + _dt.timedelta(days=1), 1, hol_map)
        pre3 = _prev_trading_days(start, 3, hol_map)
        for i, d in enumerate(pre3):
            left = len(pre3) - i
            ev.append((_s(d), "margin",
                       f"{name}前提保日（T-{left}，期货公司通常上调保证金）"))
        # 节前最后一个交易日：当晚无夜盘
        last = _prev_trading_days(start, 1, hol_map)
        for d in last:
            ev.append((_s(d), "nonight",
                       f"{name}前最后交易日，当晚无夜盘（外盘波动无法对冲）"))
        # 节后第一个交易日：跳空风险
        for d in pre:
            ev.append((_s(d), "gap",
                       f"{name}后首个交易日，跳空风险高（外盘已交易多日）"))
    return ev


def _prev_trading_days(start, n, hol_map):
    d = start - _dt.timedelta(days=1)
    out = []
    while len(out) < n and len(out) < 400:
        if is_trading_day(d, hol_map):
            out.append(d)
        d -= _dt.timedelta(days=1)
    return sorted(out)


# ---------------------------------------------------------------- 组装
def build(days=120, net=False, years=None, today=None):
    """生成未来 days 天的完整休市日历。

    返回 dict:
      ok / msg / holidays=[{date,desc,kind,src}] / sources / missing_years
    """
    today = today or _dt.datetime.now().date()
    end = today + _dt.timedelta(days=days)
    if years is None:
        years = sorted({today.year, end.year})

    hol, sources, missing = {}, [], []
    for y in years:
        d, src, note = holidays_for(y, net=net)
        if d:
            hol.update(d)
            sources.append(f"{y}:{src}({len(d)}天)")
        else:
            missing.append(y)

    items = []
    # ① 法定节假日
    for ds in sorted(hol):
        try:
            dd = _d(ds)
        except Exception:
            continue
        if today <= dd <= end:
            items.append(dict(date=ds, desc=f"{cn(hol[ds])}休市",
                              kind="holiday", src="auto"))
    # ② 周末
    for i in range(days + 1):
        d = today + _dt.timedelta(days=i)
        if d.weekday() >= 5 and _s(d) not in hol:
            items.append(dict(date=_s(d), desc="周末休市",
                              kind="weekend", src="auto"))
    # ③ 派生期货事件（提保/无夜盘/跳空）
    closed = sorted([(it["date"], it["desc"]) for it in items])
    for ds, kind, desc in derive_events(closed, hol, today):
        if _d(ds) < today or _d(ds) > end:
            continue
        items.append(dict(date=ds, desc=desc, kind=kind, src="derived"))

    # 去重：同日多条保留，但同 desc 只留一条
    out, seen = [], set()
    for it in sorted(items, key=lambda x: (x["date"], x["kind"])):
        k = (it["date"], it["desc"])
        if k in seen:
            continue
        seen.add(k)
        out.append(it)

    msg = f"{len(out)} 条（节假日 {sum(1 for i in out if i['kind']=='holiday')}"
    msg += f" / 周末 {sum(1 for i in out if i['kind']=='weekend')}"
    msg += f" / 派生 {sum(1 for i in out if i['kind'] in ('margin','nonight','gap'))}）"
    return dict(ok=True, holidays=out, sources=sources,
                missing_years=missing, msg=msg)
