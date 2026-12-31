# -*- coding: utf-8 -*-
"""
自定义合约支持（指定具体月份，如 NI2612 / 沪镍2612）

为什么需要它：
  此前只能用连续合约（NI0）做计划，但实盘你交易的是 NI2612 这样的具体月份。
  两者不能简单划等号 —— 远月合约的【价格、波动、流动性】都不同：

    ① 价格不同      NI2612 报价与 NI2611 差几百元/吨（contango/backwardation）
    ② 波动不同      远月参与者少，ATR 常小于主力
    ③ 流动性不同    ★最关键：流动性差 → 滑点大 → 止损必须放宽
    ④ 到期不同      临近交割会提保，自然人须提前平仓

  用连续合约的参数去交易远月合约，最典型的结果就是**止损被滑点扫掉**。

数据来源（均已实测可用）：
  实时行情  nf_NI2612                     → 含 OHLC/持仓量/成交量/买卖盘
  日线历史  InnerFuturesNewService        → 可算该合约自己的真实 ATR
  到期日    按交易所规则推算（history.expiry_date）
"""
import os
import re
import json
import urllib.request

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
CONTRACT_DIR = os.path.join(DATA_DIR, "contracts")
HEADERS = {"Referer": "https://finance.sina.com.cn", "User-Agent": "Mozilla/5.0"}


def ensure_dir():
    os.makedirs(CONTRACT_DIR, exist_ok=True)
    return CONTRACT_DIR


# ================================================================ 代码解析
def parse_code(raw):
    """
    解析合约代码，容错多种写法：
      NI2612 / ni2612 / 沪镍2612 / 镍2612 / NI 2612 / ni-2612
    返回 dict(base, yymm, code, ok, msg)
    """
    if raw is None:
        return dict(ok=False, msg="合约代码为空")
    s = str(raw).strip().upper()
    s = re.sub(r"[\s\-_/]", "", s)

    # ① 标准写法：字母 + 3~4 位月份
    m = re.match(r"^([A-Z]{1,2})(\d{3,4})$", s)
    if m:
        return dict(ok=True, base=m.group(1), yymm=m.group(2),
                    code=m.group(1) + m.group(2))

    # ② 中文名 + 月份：沪镍2612 / 镍2612
    m2 = re.match(r"^([\u4e00-\u9fa5]{1,6})(\d{3,4})$", str(raw).strip())
    if m2:
        base = cn_to_code(m2.group(1))
        if base:
            return dict(ok=True, base=base, yymm=m2.group(2),
                        code=base + m2.group(2))
        return dict(ok=False, msg=f"无法识别品种名「{m2.group(1)}」")

    # ③ 纯字母：当作连续合约处理
    if re.match(r"^[A-Z]{1,2}$", s):
        return dict(ok=True, base=s, yymm=None, code=s,
                    continuous=True, msg="未指定月份，按连续合约处理")

    return dict(ok=False, msg=f"无法解析「{raw}」。格式示例：NI2612 / 沪镍2612")


_CN_MAP = None


def cn_to_code(name):
    """中文名 → 代码（沪镍→NI、镍→NI、不锈钢→SS）"""
    global _CN_MAP
    if _CN_MAP is None:
        _CN_MAP = {}
        try:
            import universe as U
            for code, d in U.ALL.items():
                nm = (d.get("name") or "").strip()
                if not nm:
                    continue
                _CN_MAP[nm] = code
                if len(nm) > 1:
                    _CN_MAP[nm[1:]] = code      # 去掉「沪/郑/大」前缀
                if len(nm) > 2:
                    _CN_MAP[nm[2:]] = code
        except Exception:
            pass
    s = str(name).strip()
    if s in _CN_MAP:
        return _CN_MAP[s]
    # 包含匹配，取最长（避免「玉米」命中「玉米淀粉」）
    best, bl = None, 0
    for k, v in _CN_MAP.items():
        if len(k) >= 2 and k in s and len(k) > bl:
            best, bl = v, len(k)
    return best


def month_label(yymm):
    """2612 → 2026年12月"""
    try:
        yy, mm = int(yymm[:2]), int(yymm[2:4])
        return f"20{yy:02d}年{mm:02d}月"
    except Exception:
        return yymm or ""


# ================================================================ 行情
def fetch_contract(code):
    """抓具体合约实时行情（nf_NI2612）"""
    url = f"https://hq.sinajs.cn/list=nf_{code}"
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        raw = urllib.request.urlopen(req, timeout=15).read().decode("gbk", "ignore")
    except Exception as e:
        return dict(ok=False, err=f"{type(e).__name__}: {str(e)[:80]}")
    if '="' not in raw:
        return dict(ok=False, err="接口无数据（合约可能已退市）")
    body = raw.split('="')[1].rstrip('";\n')
    f = body.split(",")
    if not f or not f[0]:
        return dict(ok=False, err="空数据（合约可能不存在）")

    def num(x):
        try:
            return float(x)
        except Exception:
            return 0.0

    # 商品期货：首位是中文名
    if len(f) >= 18 and not f[0].replace(".", "").replace("-", "").isdigit():
        return dict(ok=True, code=code, name=f[0], time=f[1],
                    open=num(f[2]), high=num(f[3]), low=num(f[4]),
                    bid=num(f[6]), ask=num(f[7]), last=num(f[8]),
                    prev_settle=num(f[10]), oi=num(f[13]), volume=num(f[14]),
                    date=f[17] if len(f) > 17 else "")
    # 金融期货
    if len(f) >= 14:
        return dict(ok=True, code=code, name=code, time="",
                    open=num(f[0]), high=num(f[1]), low=num(f[2]),
                    last=num(f[3]), prev_settle=num(f[7] if len(f) > 7 else f[3]),
                    bid=num(f[3]), ask=num(f[3]),
                    volume=num(f[4]), oi=num(f[6]),
                    date=(f[36] if len(f) > 36 else ""))
    return dict(ok=False, err=f"字段不足（{len(f)}）")


# ================================================================ 该合约自己的 ATR
def _hist_path(code):
    ensure_dir()
    return os.path.join(CONTRACT_DIR, f"{code}_daily.csv")


def fetch_history(code, timeout=30):
    """抓具体合约日线（上市日至今）"""
    url = (f"https://stock.finance.sina.com.cn/futures/api/jsonp.php/"
           f"var%20_{code}=/InnerFuturesNewService.getDailyKLine?symbol={code}")
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        raw = urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:60]}"
    m = re.search(r"\((\[.*\])\)", raw, re.S)
    if not m:
        return None, "未匹配到数据"
    try:
        arr = json.loads(m.group(1))
    except Exception as e:
        return None, f"解析失败 {e}"
    rows = []
    for r in arr:
        try:
            rows.append(dict(date=r.get("d", ""), open=float(r.get("o", 0)),
                             high=float(r.get("h", 0)), low=float(r.get("l", 0)),
                             close=float(r.get("c", 0)),
                             volume=float(r.get("v", 0) or 0),
                             oi=float(r.get("i", 0) or 0)))
        except Exception:
            continue
    if not rows:
        return None, "无有效行"
    return rows, None


def save_history(code, rows):
    import csv as _csv
    p = _hist_path(code)
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=["date", "open", "high", "low",
                                           "close", "volume", "oi"])
        w.writeheader()
        w.writerows(rows)
    return p


def load_history(code):
    import csv as _csv
    p = _hist_path(code)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return list(_csv.DictReader(f))


def contract_atr(code, refresh=False, timeout=30, style=None):
    """
    算具体合约自己的真实 ATR。
    ⚠ 与连续合约 ATR 的差异本身就是有用信息 —— 远月波动常更小。

    style 非 None 时按周期折算，与 market.get_atr(style=) 口径一致：
      intraday 用日线 ÷√4 近似（具体合约无分钟线，只能折算）
      trend    用日线 ×√5
    ⚠ 这是必要条件：不折算的话，日内计划会误用日线 ATR，
      止损宽度被放大约 3 倍。
    """
    rows = None if refresh else load_history(code)
    src = "本地缓存"
    if rows is None:
        rows, err = fetch_history(code, timeout=timeout)
        if rows is None:
            return dict(ok=False, err=err)
        save_history(code, rows)
        src = "网络获取"
    if len(rows) < 15:
        return dict(ok=False, err=f"样本不足（{len(rows)} 根，至少 15）",
                    n=len(rows))
    try:
        import history as H
        rr = [dict(date=r["date"], open=float(r["open"]), high=float(r["high"]),
                   low=float(r["low"]), close=float(r["close"])) for r in rows]
        a, n, m = H.atr(rr, 14)
        daily_atr = a
        if style == "intraday":
            a = a / (4 ** 0.5)
            m = f"{m} ÷√4 ≈ 日内尺度（折算，具体合约无分钟线）"
        elif style == "trend":
            a = a * (5 ** 0.5)
            m = f"{m} ×√5 ≈ 周度尺度"
        px = float(rows[-1]["close"]) if float(rows[-1]["close"]) else 0
        pct = a / px * 100 if px else 0
        return dict(ok=True, atr=a, daily_atr=daily_atr, n=len(rr), method=m,
                    src=src, style=style, atr_pct=pct,
                    first=rows[0]["date"], last=rows[-1]["date"])
    except Exception as e:
        return dict(ok=False, err=f"{type(e).__name__}: {e}")


# ================================================================ 流动性 → 滑点修正
def liquidity(oi, volume, base_oi=None):
    """
    按持仓量/成交量评估流动性，给出【止损放宽倍数】。

    ★ 这是自定义合约最核心的风控修正：
      远月合约盘口薄，止损单实际成交价会明显偏离触发价。
      用主力的止损宽度去交易远月 = 被反复扫损。

    分档（以主力持仓量为参照）
      主力 ≥60%        充足    ×1.00
      30%~60%          一般    ×1.15
      10%~30%          偏薄    ×1.30
      <10% 或量<1000   枯竭    ×1.50（并建议不做）
    """
    if not oi and not volume:
        return dict(level="未知", mult=1.2, note="无持仓量数据，按 ×1.20 保守放宽")
    ratio = (oi / base_oi) if (base_oi and oi) else None
    if ratio is None:
        # 没有主力参照，用绝对量粗判
        if oi >= 50000 and volume >= 20000:
            return dict(level="充足", mult=1.0, ratio=None,
                        note="成交活跃，滑点接近主力")
        if oi >= 20000:
            return dict(level="一般", mult=1.15, ratio=None,
                        note="流动性中等，止损放宽 15%")
        if oi >= 5000:
            return dict(level="偏薄", mult=1.30, ratio=None,
                        note="盘口较薄，止损放宽 30%；建议用限价单")
        return dict(level="枯竭", mult=1.50, ratio=None,
                    note="流动性枯竭，止损放宽 50%；⚠ 不建议交易，"
                         "可能无法按预期价格平仓")
    if ratio >= 0.6:
        return dict(level="充足", mult=1.0, ratio=ratio,
                    note=f"持仓量为主力的 {ratio*100:.0f}%，滑点接近主力")
    if ratio >= 0.3:
        return dict(level="一般", mult=1.15, ratio=ratio,
                    note=f"持仓量为主力的 {ratio*100:.0f}%，止损放宽 15%")
    if ratio >= 0.1:
        return dict(level="偏薄", mult=1.30, ratio=ratio,
                    note=f"持仓量仅主力的 {ratio*100:.0f}%，止损放宽 30%")
    return dict(level="枯竭", mult=1.50, ratio=ratio,
                note=f"持仓量仅主力的 {ratio*100:.0f}% —— "
                     f"⚠ 不建议交易，止损单可能大幅滑点")


# ================================================================ 综合查询
def describe(code_raw, refresh=False, timeout=30, style=None):
    """
    查询一个具体合约的完整信息，用于交易计划。
    返回 dict，含价格、ATR、到期日、流动性、止损建议。
    """
    p = parse_code(code_raw)
    if not p["ok"]:
        return dict(ok=False, msg=p["msg"])
    if p.get("continuous"):
        return dict(ok=False, continuous=True, base=p["base"],
                    msg=f"{p['base']} 未指定月份，请写成 {p['base']}2612 这样的形式")

    base, yymm, code = p["base"], p["yymm"], p["code"]
    import universe as U
    if base not in U.ALL:
        return dict(ok=False, msg=f"未知品种 {base}")

    q = fetch_contract(code)
    if not q.get("ok"):
        return dict(ok=False, msg=f"{code} 行情获取失败：{q.get('err')}")

    # 到期日
    try:
        import history as H
        exp = H.expiry_date(base, yymm)
    except Exception:
        exp = None

    # 该合约自己的 ATR
    atr_info = contract_atr(code, refresh=refresh, timeout=timeout, style=style)

    # 主力持仓量（做流动性参照）
    base_oi = None
    try:
        cf = os.path.join(DATA_DIR, "contracts.json")
        if os.path.exists(cf):
            j = json.load(open(cf, encoding="utf-8"))
            lst = j.get(base, {}).get("contracts", [])
            if lst:
                base_oi = max(float(x.get("oi") or 0) for x in lst)
    except Exception:
        pass
    # contracts.json 里没有就现抓主力
    if not base_oi:
        try:
            import market as M
            mq = M.fetch_symbol(base)
            if mq and mq.get("ok"):
                base_oi = mq.get("oi") or None
        except Exception:
            pass

    liq = liquidity(q.get("oi", 0), q.get("volume", 0), base_oi)

    # 距到期天数
    days_left = None
    if exp:
        from datetime import date
        try:
            d0 = date.fromisoformat(exp)
            import engine as E
            days_left = (d0 - E.now().date()).days
        except Exception:
            pass

    out = dict(ok=True, code=code, base=base, yymm=yymm,
               name=q.get("name") or code, month=month_label(yymm),
               last=q.get("last"), prev_settle=q.get("prev_settle"),
               bid=q.get("bid"), ask=q.get("ask"),
               oi=q.get("oi"), volume=q.get("volume"),
               spread=(q.get("ask", 0) - q.get("bid", 0)) if q.get("bid") else None,
               expiry=exp, days_left=days_left,
               liquidity=liq, atr=atr_info)
    out.update(_warnings(out))
    return out


def _warnings(d):
    """生成针对该合约的风控提示"""
    w = []
    liq = d.get("liquidity") or {}
    if liq.get("level") == "枯竭":
        w.append("⛔ 流动性枯竭：止损单可能大幅滑点，不建议交易")
    elif liq.get("level") == "偏薄":
        w.append("⚠ 流动性偏薄：优先用限价单，止损按建议倍数放宽")
    dl = d.get("days_left")
    if dl is not None:
        if dl <= 0:
            w.append("⛔ 已过最后交易日")
        elif dl <= 5:
            w.append(f"⚠ 距最后交易日仅 {dl} 天：自然人通常须提前平仓，且已提保")
        elif dl <= 15:
            w.append(f"⚠ 距最后交易日 {dl} 天：临近交割会提保，注意移仓")
    if not d.get("atr", {}).get("ok"):
        w.append("⚠ 该合约 ATR 不可用（样本不足），将回退到连续合约 ATR —— "
                 "远月波动可能不同，请自行核对")
    return dict(warnings=w)


def adjusted_atr(d, style="swing", fallback_atr=None):
    """
    给出【用于该合约交易】的 ATR：该合约自己的 ATR × 流动性放宽倍数
    ⚠ 这是自定义合约与连续合约最大的差别，别直接用连续合约的 ATR
    """
    mult = (d.get("liquidity") or {}).get("mult", 1.0)
    a = d.get("atr") or {}
    if a.get("ok"):
        base_v, src = a["atr"], f"本合约实测（{a['n']} 根，{a['method']}）"
    elif fallback_atr:
        base_v, src = fallback_atr, "连续合约（本合约样本不足，回退）"
    else:
        return None
    return dict(raw=base_v, adjusted=base_v * mult, mult=mult,
                source=src,
                note=f"{src} × {mult:.2f}（流动性 {(d.get('liquidity') or {}).get('level')}）")
