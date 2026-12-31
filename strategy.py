# -*- coding: utf-8 -*-
"""
交易策略引擎 —— 多维联动分析 + 完整策略生成 + 历史验证

设计原则（承接本系统一贯的诚实原则）：
  1. 不重写指标：全部复用 technicals / history / engine，保证与命令行口径一致
  2. 不假装能预测：预测力由 forecastlab 的分辨率(RES)决定，无预测力时
     策略退化为「条件-行动规则」，而不是方向押注
  3. 规则必须回测：候选规则一律做样本内/样本外切分，禁止用全样本最优充数
  4. 样本不足要明说：不因数据少而给高置信度
"""

import os
import json
import math
from datetime import datetime

DEFAULT_RISK = 0.02   # 与 ni.py --risk 默认值保持一致

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
HIST = os.path.join(DATA, "history")
CTDIR = os.path.join(DATA, "contracts")

import history as H
import technicals as T
import engine as E
import universe as U


# ══════════════════════════════════════════════════════════════
#  基础工具
# ══════════════════════════════════════════════════════════════

def _f(x, d=0.0):
    try:
        if x is None:
            return d
        return float(x)
    except Exception:
        return d


def _fmt(x, n=0):
    return f"{x:,.{n}f}"


def _cols(rows, key):
    return [_f(r.get(key)) for r in rows]


def _closes(rows):
    return _cols(rows, "close")


def _pct(a, b):
    """a 相对 b 的百分比"""
    if not b:
        return 0.0
    return (a - b) / b * 100.0


def _sign(x, eps=1e-9):
    if x > eps:
        return 1
    if x < -eps:
        return -1
    return 0


# ══════════════════════════════════════════════════════════════
#  数据层：自动补全日线 / 分钟线 / 合约数据
# ══════════════════════════════════════════════════════════════

def _base_of(symbol):
    """NI2612 -> NI ; NI -> NI"""
    s = (symbol or "").upper().strip()
    if s.endswith("0") and len(s) <= 4:
        return s[:-1]
    out = ""
    for ch in s:
        if ch.isdigit():
            break
        out += ch
    return out or s


def _is_contract(symbol):
    """NI2612 -> True ; NI / NI0 -> False"""
    s = (symbol or "").upper().strip()
    digits = "".join(c for c in s if c.isdigit())
    return len(digits) >= 3


def _contract_rows(symbol):
    """读 data/contracts/{SYM}_daily.csv"""
    p = os.path.join(CTDIR, f"{symbol.upper()}_daily.csv")
    if not os.path.exists(p):
        return []
    rows = []
    try:
        import csv
        with open(p, "r", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if not r.get("date"):
                    continue
                rows.append({
                    "date": r["date"][:10],
                    "open": _f(r.get("open")),
                    "high": _f(r.get("high")),
                    "low": _f(r.get("low")),
                    "close": _f(r.get("close")),
                    "settle": _f(r.get("close")),
                    "volume": _f(r.get("volume")),
                    "oi": _f(r.get("oi")),
                })
    except Exception:
        return []
    return rows


def ensure_data(symbol, do_update=False, verbose=False, timeout=25):
    """
    自动补全：品种连续日线 + 具体合约日线 + 分钟线(5/15/60)
    返回 ctx dict，任何一块缺失都记入 notes，不抛异常。
    """
    sym = (symbol or "").upper().strip()
    base = _base_of(sym)
    cont = sym if _is_contract(sym) else None
    cont_sym = f"{base}0"

    ctx = {
        "symbol": sym, "base": base, "contract": cont,
        "cont_symbol": cont_sym,
        "base_rows": [], "contract_rows": [],
        "min_rows": {}, "notes": [], "updated": [],
    }

    # ---- 品种连续日线 ----
    rows = H.load(cont_sym) or []
    if do_update:
        try:
            n0 = len(rows)
            H.update(cont_sym, timeout=timeout)
            rows = H.load(cont_sym) or []
            if len(rows) > n0:
                ctx["updated"].append(f"{cont_sym} 日线 +{len(rows)-n0} 条")
        except Exception as e:
            ctx["notes"].append(f"日线联网更新失败（{type(e).__name__}），沿用本地缓存")
    if not rows:
        if do_update:
            ctx["notes"].append(f"无 {cont_sym} 本地日线，且本次未能抓取")
    ctx["base_rows"] = rows

    # ---- 具体合约日线 ----
    if cont:
        crows = _contract_rows(cont)
        if not crows and do_update:
            try:
                H.probe_contracts(base, timeout=min(timeout, 12))
                crows = _contract_rows(cont)
                if crows:
                    ctx["updated"].append(f"{cont} 合约日线已补全 {len(crows)} 条")
            except Exception as e:
                ctx["notes"].append(f"合约 {cont} 数据补全失败（{type(e).__name__}）")
        if not crows:
            ctx["notes"].append(
                f"合约 {cont} 无独立日线，趋势/回测改用品种连续 {cont_sym}"
                f"（二者价位有基差，绝对值仅作参考）")
        ctx["contract_rows"] = crows

    # ---- 分钟线 ----
    for per in (5, 15, 60):
        try:
            m = H.load_min(cont_sym, per) or []
        except Exception:
            m = []
        # ⚠ 旧写法 `if do_update and m:` 导致本地没有分钟线时永远不抓取
        if do_update:
            try:
                n0 = len(m)
                H.update_min(cont_sym, per, timeout=timeout)
                m = H.load_min(cont_sym, per) or m
                if len(m) > n0:
                    ctx["updated"].append(f"{cont_sym} {per}分钟线 +{len(m)-n0} 条")
            except Exception as e:
                ctx["notes"].append(f"{per}分钟线更新失败（{type(e).__name__}），沿用缓存")
        ctx["min_rows"][per] = m
    if not any(ctx["min_rows"].values()):
        ctx["notes"].append("无分钟线数据，日内维度将缺失")

    # ---- 主用数据：合约够新才用它，否则用连续（远月合约常停更）----
    def _last_dt(rs):
        return (rs[-1].get("date") or "")[:10] if rs else ""

    use_c = False
    crows = ctx["contract_rows"]
    if len(crows) >= 60:
        try:
            from datetime import date as _date
            def _d(x):
                try:
                    return datetime.strptime(x, "%Y-%m-%d").date()
                except Exception:
                    return None
            dc, db = _d(_last_dt(crows)), _d(_last_dt(ctx["base_rows"]))
            if dc and db:
                lag = (db - dc).days
                if lag <= 4:
                    use_c = True
                else:
                    ctx["notes"].append(
                        f"合约 {cont} 日线停在 {_last_dt(crows)}，落后连续合约 "
                        f"{lag} 天 → 趋势/回测改用品种连续 {cont_sym}"
                        f"（价位有基差，绝对值仅作参考）")
            elif dc:
                use_c = True
        except Exception:
            use_c = len(crows) >= 60
    ctx["rows"] = crows if use_c else ctx["base_rows"]
    ctx["rows_src"] = (f"合约 {cont}" if use_c else f"品种连续 {cont_sym}")
    ctx["bt_rows"] = ctx["base_rows"] if len(ctx["base_rows"]) >= 200 else ctx["rows"]
    return ctx


def current_price(ctx, live=None):
    """实时价 > 主用数据收盘 > 合约收盘 > 连续收盘 > 内置（带告警）
    注意：必须与 ctx['rows']（主分析数据）同源，否则止损/结构位会错配。"""
    if live:
        return _f(live), "实时价"
    rows = ctx.get("rows") or []
    if rows:
        d = (rows[-1].get("date") or "")[:10]
        return _f(rows[-1].get("close")), f"{ctx['rows_src']} {d} 收盘"
    if ctx["contract_rows"]:
        return _f(ctx["contract_rows"][-1]["close"]), f"合约 {ctx['contract']} 日线收盘"
    if ctx["base_rows"]:
        return _f(ctx["base_rows"][-1]["close"]), f"连续 {ctx['cont_symbol']} 日线收盘"
    v = U.REF_PRICE.get(ctx["base"], 0.0)
    return _f(v), "内置参考价（写死值·不随行情）"


# ══════════════════════════════════════════════════════════════
#  维度分析：每个返回 {key,name,dir,score,detail,weight,ok}
#  dir: +1 多 / -1 空 / 0 中性 ; score: 0~100 强度
# ══════════════════════════════════════════════════════════════

def _dim_blank(key, name, detail="数据不足"):
    return {"key": key, "name": name, "dir": 0, "score": 0.0,
            "detail": detail, "weight": 0.0, "ok": False}


def dim_trend(ctx, px):
    """多周期趋势共振：日线 + 60分钟 + 15分钟"""
    name = "趋势(多周期)"
    parts, wsum, ssum = [], 0.0, 0.0
    try:
        rows = ctx["rows"]
        if len(rows) < 60:
            return _dim_blank("trend", name)
        d = T.prep(rows)
        ma = {n: T.sma(d["c"], n) for n in (5, 10, 20, 40, 60)}
        last = {n: (v[-1] if v and v[-1] is not None else None) for n, v in ma.items()}
        # 日线方向：价格在 MA20/MA60 上下 + MA20 斜率
        s = 0.0
        w = 0.0
        if last.get(20):
            s += 1.0 if px > last[20] else -1.0
            w += 1.0
        if last.get(60):
            s += 1.0 if px > last[60] else -1.0
            w += 1.0
        slope = 0.0
        v20 = ma.get(20) or []
        if len(v20) > 6 and v20[-6]:
            slope = _pct(v20[-1], v20[-6])
            s += 1.0 if slope > 0.3 else (-1.0 if slope < -0.3 else 0.0)
            w += 0.7
        adx = 0.0
        try:
            _pdi, _ndi, _adx_s = T.dmi(d["h"], d["l"], d["c"], 14)
            adx = _f(_adx_s[-1]) if _adx_s and _adx_s[-1] is not None else 0.0
        except Exception:
            pass
        d_dir = _sign(s)
        d_score = min(100.0, abs(s) / max(w, 1e-9) * 100.0)
        parts.append(f"日线 {'多' if d_dir>0 else ('空' if d_dir<0 else '平')}"
                     f" MA20斜率{slope:+.2f}% ADX={adx:.0f}")
        ssum += d_score * d_dir * 1.0
        wsum += 1.0
    except Exception as e:
        parts.append(f"日线异常 {type(e).__name__}")

    # 分钟线（用连续合约）
    for per, wgt in ((60, 0.6), (15, 0.35)):
        mrows = ctx["min_rows"].get(per) or []
        if len(mrows) < 40:
            continue
        try:
            md = T.prep(mrows)
            v20 = T.sma(md["c"], 20)
            v5 = T.sma(md["c"], 5)
            if not v20 or not v20[-1]:
                continue
            dirn = 0
            if v5 and v5[-1]:
                dirn = _sign(v5[-1] - v20[-1])
            c = md["c"][-1]
            if px and abs(c - px) / max(px, 1) > 0.30:
                continue  # 连续与合约基差过大，跳过
            sc = min(100.0, abs(_pct(c, v20[-1])) * 25.0)
            parts.append(f"{per}分 {'多' if dirn>0 else ('空' if dirn<0 else '平')}"
                         f" 距MA20 {_pct(c, v20[-1]):+.2f}%")
            ssum += sc * dirn * wgt
            wsum += wgt
        except Exception:
            continue

    if wsum <= 0:
        return _dim_blank("trend", name)
    net = ssum / wsum          # -100 ~ +100
    return {"key": "trend", "name": name, "dir": _sign(net),
            "score": min(100.0, abs(net)), "detail": " | ".join(parts),
            "weight": 1.5, "ok": True}


def dim_momentum(ctx, px):
    """动量：复用 technicals.analyze 的分项评分"""
    name = "动量(MACD/KDJ/RSI)"
    rows = ctx["rows"]
    if len(rows) < 40:
        return _dim_blank("momentum", name)
    try:
        r = T.analyze(rows, price=px)
    except Exception as e:
        return _dim_blank("momentum", name, f"计算失败 {type(e).__name__}")
    sc = r.get("scores", {})
    keys = ("macd", "kdj", "rsi", "osc")
    ssum, wsum, parts = 0.0, 0.0, []
    for k in keys:
        if k not in sc:
            continue
        val, wt, desc = sc[k][0], sc[k][1], sc[k][2]
        ssum += _f(val) * _f(wt)
        wsum += _f(wt)
        parts.append(f"{k.upper()} {_f(val):+.0f}")
    if wsum <= 0:
        return _dim_blank("momentum", name)
    net = ssum / wsum
    return {"key": "momentum", "name": name, "dir": _sign(net),
            "score": min(100.0, abs(net)), "detail": " | ".join(parts),
            "weight": 1.0, "ok": True}


def dim_volatility(ctx, px):
    """波动：ATR 分位 + 布林带宽"""
    name = "波动(ATR/带宽)"
    rows = ctx["rows"]
    if len(rows) < 40:
        return _dim_blank("volatility", name)
    try:
        atrv, n, _m = H.atr(rows, 14)
        atrp = atrv / px * 100.0 if px else 0.0
        pctile = 50.0
        try:
            pc = H.atr_percentile(rows, 14)
            if isinstance(pc, dict):
                v = pc.get("pct", pc.get("percentile"))
                pctile = _f(v, 0.5) * 100.0 if _f(v, -1) <= 1.0 else _f(v, 50.0)
        except Exception:
            pctile = 50.0
        bw = 0.0
        try:
            d = T.prep(rows)
            _m, _u, _l, _w, _pb = T.boll(d["c"], 20, 2.0)
            bw = _f(_w[-1]) if _w and _w[-1] is not None else 0.0
        except Exception:
            bw = 0.0
        detail = f"ATR14={_fmt(atrv)} ({atrp:.2f}%) 分位{pctile:.0f}% 带宽{bw:.2f}%"
        # 波动本身不指示方向：只给「环境」评级
        # ⚠ 原为 `pctile >= 75 OR bw >= 6`，带宽阈值 6 太容易触发：实测 NI
        #   ATR 分位仅 22%（volcone 判"极低波动"），但带宽 10.86% ≥ 6 就被判
        #   "高波动"，与 volcone 直接打架。带宽大 ≠ 波动大 —— 下跌趋势中价格
        #   远离均线也会撑开带宽。改为两者一致才下定论，不一致时说明是趋势还是震荡。
        _hi_p, _hi_b = pctile >= 75, bw >= 6
        _lo_p, _lo_b = pctile <= 25, bw <= 2
        if _hi_p and _hi_b:
            env = "高波动（止损需放宽 / 手数下调）"
        elif _hi_b and _lo_p:
            env = ("ATR 分位低但带宽大 —— 是趋势展开而非波动放大，"
                   "止损按常规，但别用突破策略追")
        elif _hi_p and not _hi_b:
            env = ("ATR 分位高但价格贴近均线 —— 震荡中波动放大，"
                   "突破易假信号，宜缩小手数")
        elif _lo_p and _lo_b:
            env = "低波动（易假突破 / 突破策略占优）"
        elif _lo_p or _lo_b:
            env = "偏低波动（两项指标不完全一致，按常规偏紧处理）"
        else:
            env = "常态波动"
        return {"key": "volatility", "name": name, "dir": 0,
                "score": float(pctile), "detail": detail + " · " + env,
                "weight": 0.6, "ok": True, "env": env,
                "atr": atrv, "atr_pct": atrp, "bw": bw}
    except Exception as e:
        return _dim_blank("volatility", name, f"计算失败 {type(e).__name__}")


def dim_structure(ctx, px):
    """结构：Donchian 通道位置 + 近 N 日高低点"""
    name = "结构(支撑阻力)"
    rows = ctx["rows"]
    if len(rows) < 30:
        return _dim_blank("structure", name)
    try:
        hi = _cols(rows, "high")[-60:]
        lo = _cols(rows, "low")[-60:]
        hh, ll = max(hi), min(lo)
        pos = (px - ll) / (hh - ll) * 100.0 if hh > ll else 50.0
        dirn = 0
        if pos >= 85:
            dirn = 1     # 逼近上轨：突破/强势
        elif pos <= 15:
            dirn = -1
        detail = f"60日区间 {_fmt(ll)}~{_fmt(hh)}，现价处 {pos:.0f}% 分位"
        # 关键位
        near = []
        h20 = max(hi[-20:]); l20 = min(lo[-20:])
        near.append(f"20日高 {_fmt(h20)}({_pct(h20,px):+.2f}%)")
        near.append(f"20日低 {_fmt(l20)}({_pct(l20,px):+.2f}%)")
        return {"key": "structure", "name": name, "dir": dirn,
                "score": abs(pos - 50) * 2.0, "detail": detail + " | " + " ".join(near),
                "weight": 0.9, "ok": True,
                "levels": {"hi60": hh, "lo60": ll, "hi20": h20, "lo20": l20}}
    except Exception as e:
        return _dim_blank("structure", name, f"计算失败 {type(e).__name__}")


def dim_flow(ctx, px):
    """量仓：价量仓配合（价涨仓增=多头主动 等）"""
    name = "量仓(持仓变化)"
    rows = ctx["rows"]
    if len(rows) < 30:
        return _dim_blank("flow", name)
    try:
        c = _cols(rows, "close")
        v = _cols(rows, "volume")
        oi = _cols(rows, "oi")
        # 过滤 oi 全 0 的合约文件
        if max(oi[-30:]) <= 0:
            return _dim_blank("flow", name, "该数据源无持仓量字段")
        dc = _pct(c[-1], c[-6]) if c[-6] else 0.0
        doi = _pct(oi[-1], oi[-6]) if oi[-6] else 0.0
        vma = sum(v[-6:-1]) / 5.0 if len(v) >= 6 else 0.0
        vr = v[-1] / vma if vma else 1.0
        dirn = 0
        desc = ""
        if dc > 0.3 and doi > 1:
            dirn, desc = 1, "价涨仓增·多头主动"
        elif dc < -0.3 and doi > 1:
            dirn, desc = -1, "价跌仓增·空头主动"
        elif dc > 0.3 and doi < -1:
            dirn, desc = -1, "价涨仓减·空头平仓推动（上涨乏力）"
        elif dc < -0.3 and doi < -1:
            dirn, desc = 1, "价跌仓减·多头平仓推动（下跌乏力）"
        else:
            desc = "价仓背离不明显"
        detail = f"5日价{dc:+.2f}% 仓{doi:+.2f}% 量比{vr:.2f} · {desc}"
        return {"key": "flow", "name": name, "dir": dirn,
                "score": min(100.0, abs(doi) * 10.0), "detail": detail,
                "weight": 1.1, "ok": True}
    except Exception as e:
        return _dim_blank("flow", name, f"计算失败 {type(e).__name__}")


def dim_contract(ctx, px):
    """合约维度：多空分布（各月持仓/成交）+ 主力 + 升贴水结构"""
    name = "合约(多空分布)"
    base = ctx["base"]
    try:
        import contract as C
        cs = C.load_contracts(base)
    except Exception:
        cs = None
    if not cs:
        try:
            j = json.load(open(os.path.join(DATA, "contracts.json"), encoding="utf-8"))
            cs = (j.get(base) or {}).get("contracts") if isinstance(j, dict) else None
        except Exception:
            cs = None
    if not cs:
        return _dim_blank("contract", name, "无合约月份数据")

    try:
        items = []
        for c in cs:
            code = c.get("code") or c.get("symbol")
            last = _f(c.get("last") or c.get("close"))
            oi = _f(c.get("oi"))
            vol = _f(c.get("volume"))
            items.append({"code": code, "last": last, "oi": oi, "vol": vol})
        items = [x for x in items if x["code"]]
        if not items:
            return _dim_blank("contract", name, "合约字段解析为空")
        totoi = sum(x["oi"] for x in items)
        totvol = sum(x["vol"] for x in items)
        for x in items:
            x["oi_pct"] = x["oi"] / totoi * 100.0 if totoi else 0.0
            x["vol_pct"] = x["vol"] / totvol * 100.0 if totvol else 0.0
        items.sort(key=lambda z: -z["oi"])
        main = items[0]
        # 价格排序 → 升贴水结构
        bym = sorted([x for x in items if x["last"] > 0], key=lambda z: z["code"])
        struct = ""
        if len(bym) >= 2:
            near = bym[0]["last"]; far = bym[-1]["last"]
            if far > near * 1.002:
                struct = "远月升水(Contango)：远期供给宽松/持有成本为正，多头移仓吃亏"
            elif far < near * 0.998:
                struct = "远月贴水(Backwardation)：近月偏紧，空头移仓吃亏"
            else:
                struct = "近平水：月间无明显矛盾"
        share = "  ".join(f"{x['code']} 仓{x['oi_pct']:.0f}%" for x in items[:4])
        cur = ctx.get("contract")
        detail = f"主力 {main['code']}(仓{main['oi_pct']:.0f}%) | {share} | {struct or '结构未知'}"
        # 方向含义：远月升水略偏空（现货充裕），贴水略偏多；弱信号
        dirn = 0
        if "Contango" in struct:
            dirn = -1
        elif "Backwardation" in struct:
            dirn = 1
        return {"key": "contract", "name": name, "dir": dirn, "score": 40.0,
                "detail": detail, "weight": 0.7, "ok": True,
                "table": items[:6], "main": main["code"]}
    except Exception as e:
        return _dim_blank("contract", name, f"解析失败 {type(e).__name__}")


def dim_history(ctx, px):
    """你的历史交易：该品种 / 风格 / 方向 的真实表现"""
    name = "历史交易(你的)"
    try:
        trades = E.load_trades() or []
    except Exception:
        trades = []
    base = ctx["base"]
    rel = [t for t in trades if (t.get("symbol") or "").upper() == base]
    if not rel:
        return _dim_blank("history", name, f"该品种 {base} 无历史交易记录")

    n = len(rel)
    wins = [t for t in rel if _f(t.get("pnl")) > 0]
    wr = len(wins) / n * 100.0
    net = sum(_f(t.get("pnl")) for t in rel)
    gp = sum(_f(t.get("pnl")) for t in wins)
    gl = -sum(_f(t.get("pnl")) for t in rel if _f(t.get("pnl")) <= 0)
    avg_w = gp / len(wins) if wins else 0.0
    nloss = n - len(wins)
    avg_l = gl / nloss if nloss else 0.0
    pf = gp / gl if gl > 0 else float("inf")

    # 持有时间分组（本系统已验证的核心规律）
    short = [t for t in rel if _f(t.get("hold_hours")) < 4 and _f(t.get("hold_hours")) > 0]
    long_ = [t for t in rel if _f(t.get("hold_hours")) >= 4]
    s_pnl = sum(_f(t.get("pnl")) for t in short)
    l_pnl = sum(_f(t.get("pnl")) for t in long_)
    s_n, l_n = len(short), len(long_)
    s_avg = s_pnl / s_n if s_n else 0.0
    l_avg = l_pnl / l_n if l_n else 0.0

    detail = (f"{n}笔 胜率{wr:.0f}% 净{net:+.0f} 盈亏比"
              f"{(avg_w/avg_l if avg_l else 0):.2f} | "
              f"<4h {s_n}笔均{s_avg:+.0f} / ≥4h {l_n}笔均{l_avg:+.0f}")

    # 方向含义：只作为「适配性」提示，不产生方向票
    best = "<4h" if s_n >= 2 and s_avg > l_avg else ("≥4h" if l_n >= 2 else "未知")
    return {"key": "history", "name": name, "dir": 0, "score": 50.0,
            "detail": detail, "weight": 0.8, "ok": True,
            "stats": {"n": n, "winrate": wr, "net": net, "pf": pf,
                      "avg_win": avg_w, "avg_loss": avg_l,
                      "short_n": s_n, "short_avg": s_avg,
                      "long_n": l_n, "long_avg": l_avg, "best_window": best}}


def dim_session(ctx, px):
    """时段：日内各时段平均涨跌（分钟线统计）"""
    name = "时段(日内效应)"
    m = ctx["min_rows"].get(60) or ctx["min_rows"].get(15) or []
    if len(m) < 100:
        return _dim_blank("session", name, "分钟线样本不足(<100)")
    try:
        buckets = {}
        for r in m:
            ts = (r.get("datetime") or r.get("date") or "")
            hh = ts[11:13] if len(ts) >= 13 else ""
            if not hh.isdigit():
                continue
            c = _f(r.get("close")); o = _f(r.get("open"))
            if not c or not o:
                continue
            buckets.setdefault(int(hh), []).append(_pct(c, o))
        if len(buckets) < 3:
            return _dim_blank("session", name, "时段分桶不足")
        ranked = sorted(buckets.items(), key=lambda kv: sum(kv[1]) / len(kv[1]))
        worst = ranked[0]; best = ranked[-1]
        detail = (f"最弱 {worst[0]:02d}时均{sum(worst[1])/len(worst[1]):+.3f}%"
                  f"(n={len(worst[1])}) | 最强 {best[0]:02d}时均"
                  f"{sum(best[1])/len(best[1]):+.3f}%(n={len(best[1])})")
        if min(len(worst[1]), len(best[1])) < 10:
            detail += " ⚠样本小，仅供参考"
            return {"key": "session", "name": name, "dir": 0, "score": 20.0,
                    "detail": detail, "weight": 0.2, "ok": True}
        return {"key": "session", "name": name, "dir": 0, "score": 40.0,
                "detail": detail, "weight": 0.4, "ok": True}
    except Exception as e:
        return _dim_blank("session", name, f"计算失败 {type(e).__name__}")


def dim_account(ctx, px, style="intraday", atr=None):
    """账户：风险预算 / 可开手数 / 熔断状态"""
    name = "账户(风险预算)"
    try:
        cfg = E.load_config() or {}
    except Exception:
        cfg = {}
    eq = 0.0
    try:
        _r = E.recalc_equity(save=False)
        # recalc_equity 可能返回 (新权益, 旧权益) 或标量
        eq = _f(_r[0] if isinstance(_r, (list, tuple)) else _r)
    except Exception:
        eq = 0.0
    if not eq:
        eq = _f(cfg.get("equity"))
    budget = _f(cfg.get("risk_pct"), DEFAULT_RISK)
    # ⚠ 与 build_plan / fit / scan 同源：硬判据用纪律线 loss_cap，
    #   风格百分比只是建议预算。之前 NI 显示"预算 590、需权益 98,120"，
    #   而纪律线是 1000，与 fit/scan 给的结论对不上。
    try:
        _lc = _f(cfg.get("loss_cap"), 1000.0)
    except Exception:
        _lc = 1000.0
    try:
        sp = E.spec(ctx["base"], px=px, style=style)
    except Exception:
        sp = {"mult": 1, "margin_rate": 0.2, "max_qty": 1}
    mult = _f(sp.get("mult"), 1.0)
    stop_w = _f(atr) if atr else 0.0
    risk_1 = stop_w * mult if stop_w else 0.0
    max_risk = eq * budget                      # 风格建议预算（软）
    hard_cap = _lc                              # 纪律线（硬）
    qty = int(hard_cap // risk_1) if risk_1 > 0 else 0
    try:
        mq = int(sp.get("max_qty") or 0)
        if mq > 0:
            qty = min(qty, mq)
    except Exception:
        pass
    ok_qty = risk_1 > 0 and risk_1 <= hard_cap
    _over_style = risk_1 > max_risk
    detail = (f"权益{_fmt(eq)} 纪律线{_fmt(hard_cap)}"
              f"（风格建议{_fmt(max_risk)}）| "
              f"1手止损宽{_fmt(risk_1)} → "
              f"{('✅可开'+str(qty)+'手') if ok_qty else '⛔超出纪律线(可开0手)'}"
              + (" ⚠超风格建议预算" if (ok_qty and _over_style) else ""))
    return {"key": "account", "name": name, "dir": 0, "score": 100.0 if ok_qty else 0.0,
            "detail": detail, "weight": 0.0, "ok": True,
            "equity": eq, "budget": budget, "qty": qty,
            "risk_1lot": risk_1, "ok_qty": ok_qty, "max_risk": max_risk,
            "hard_cap": hard_cap}


ALL_DIMS = (dim_trend, dim_momentum, dim_volatility, dim_structure,
            dim_flow, dim_contract, dim_history, dim_session)


# ══════════════════════════════════════════════════════════════
#  合成：多维联动 → 方向与置信度
# ══════════════════════════════════════════════════════════════

# 去冗余：各维度并非独立。同一个日线序列算出的趋势/动量/结构天然高相关
# （预测实验室实测：boll↔macd 相关 -0.82、boll↔trend -0.77）。
# indep = 该维度相当于多少个「独立信息源」，用于折算有效票数。
INDEP = {
    "trend": 1.0, "momentum": 0.55, "volatility": 0.0, "structure": 0.55,
    "flow": 0.85, "contract": 0.8, "history": 0.0, "session": 0.0,
    "account": 0.0,
}
CONF_CAP = 85.0    # 置信度上限：全票同向也不代表必胜


def synthesize(dims):
    """加权投票 + 去冗余；一致性 = 同向权重 / 有效权重"""
    up = dn = tot = 0.0
    indep = 0.0
    for d in dims:
        if not d.get("ok") or d.get("weight", 0) <= 0 or d.get("dir", 0) == 0:
            continue
        w = d["weight"] * (0.5 + 0.5 * min(100.0, d["score"]) / 100.0)
        tot += w
        indep += INDEP.get(d["key"], 0.7)
        if d["dir"] > 0:
            up += w
        else:
            dn += w
    if tot <= 0:
        return {"dir": 0, "conf": 0.0, "consistency": 0.0, "votes": "0/0",
                "indep": 0.0}
    net = (up - dn) / tot
    cons = max(up, dn) / tot
    dirn = _sign(net, 0.12)          # 净票需超过 12% 才定性
    nv = len([d for d in dims if d.get("ok") and d.get("dir", 0) != 0])
    nok = len([d for d in dims if d.get("ok")])
    # 有效独立信息源越多越可信；冗余票不重复计分
    penalty = min(1.0, indep / 3.0)
    conf = min(CONF_CAP, abs(net) * cons * 100.0) * penalty
    extra = ""
    if indep < 2.0:
        extra = "；独立信息源<2，方向仅供参考"
    return {"dir": dirn, "conf": conf, "consistency": cons, "net": net,
            "indep": indep,
            "votes": f"{nv}/{nok} 个维度投票，折合独立信息源 {indep:.1f} 个{extra}"}


def conf_label(c):
    if c >= 70:
        return "高"
    if c >= 45:
        return "中"
    if c >= 25:
        return "低"
    return "极低（接近抛硬币）"


# ══════════════════════════════════════════════════════════════
#  策略生成：入场 / 止损 / 目标 / 手数 / 时效 / 作废
# ══════════════════════════════════════════════════════════════

def build_levels(ctx, px, atr, dims, side, style="intraday"):
    """入场/止损/目标"""
    st = next((d for d in dims if d["key"] == "structure"), None)
    lv = (st or {}).get("levels") or {}
    hi20, lo20 = _f(lv.get("hi20"), px * 1.01), _f(lv.get("lo20"), px * 0.99)
    hi60, lo60 = _f(lv.get("hi60"), px * 1.03), _f(lv.get("lo60"), px * 0.97)

    if side > 0:
        stop_struct = min(lo20, px - atr * 0.8)
        stop = max(px - atr * 1.0, stop_struct * 0.5 + (px - atr) * 0.5)
        stop = min(stop, px - atr * 0.8)
        tgt1 = px + atr * 1.5
        tgt2 = px + atr * 3.0
        brk = hi20
    else:
        stop_struct = max(hi20, px + atr * 0.8)
        stop = min(px + atr * 1.0, stop_struct * 0.5 + (px + atr) * 0.5)
        stop = max(stop, px + atr * 0.8)
        tgt1 = px - atr * 1.5
        tgt2 = px - atr * 3.0
        brk = lo20
    return {"stop": stop, "tgt1": tgt1, "tgt2": tgt2, "break": brk,
            "hi20": hi20, "lo20": lo20, "hi60": hi60, "lo60": lo60}


def time_budget(dims, style):
    """最大持有时长：优先用你自己的历史规律"""
    h = next((d for d in dims if d["key"] == "history"), None)
    s = (h or {}).get("stats") or {}
    if s.get("short_n", 0) >= 3 and s.get("long_n", 0) >= 2:
        if s["short_avg"] > s["long_avg"]:
            return {"hours": 4.0,
                    "why": f"你自己数据：<4h {s['short_n']}笔均{s['short_avg']:+.0f}元 vs "
                            f"≥4h {s['long_n']}笔均{s['long_avg']:+.0f}元 → 短线才是你的优势区",
                    "src": "个人历史"}
    return {"hours": {"intraday": 6.0, "swing": 72.0, "trend": 336.0}.get(style, 6.0),
            "why": "默认风格时长（个人样本不足）", "src": "默认"}


# ══════════════════════════════════════════════════════════════
#  规则回测：候选规则 → 样本内选 / 样本外验
# ══════════════════════════════════════════════════════════════

def _signals_ma(rows):
    """MA20/60 交叉 + ADX 过滤"""
    d = T.prep(rows)
    c = d["c"]
    ma20, ma60 = T.sma(c, 20), T.sma(c, 60)
    adx = []
    try:
        _p, _n, _a = T.dmi(d["h"], d["l"], c, 14)
        adx = _a or []
    except Exception:
        pass
    out = []
    for i in range(len(c)):
        if i < 61 or not ma20[i] or not ma60[i]:
            out.append(0); continue
        a = _f(adx[i]) if i < len(adx) else 0.0
        if a and a < 18:
            out.append(0); continue
        out.append(1 if ma20[i] > ma60[i] else -1)
    return out


def _signals_break(rows, n=20):
    """Donchian 突破"""
    hi, lo, cl = _cols(rows, "high"), _cols(rows, "low"), _closes(rows)
    out = [0] * len(cl)
    for i in range(n, len(cl)):
        h = max(hi[i - n:i]); l = min(lo[i - n:i])
        if cl[i] > h:
            out[i] = 1
        elif cl[i] < l:
            out[i] = -1
        else:
            out[i] = out[i - 1] if i else 0
    return out


def _signals_meanrev(rows):
    """布林反向：跌破下轨买，突破上轨卖"""
    d = T.prep(rows)
    c = d["c"]
    _mid, up, lo, _wd, _pb = T.boll(c, 20, 2.0)
    out = [0] * len(c)
    for i in range(len(c)):
        if i >= len(lo) or not lo[i] or not up[i]:
            continue
        if c[i] < lo[i]:
            out[i] = 1
        elif c[i] > up[i]:
            out[i] = -1
        else:
            out[i] = out[i - 1] if i else 0
    return out


def _signals_flow(rows):
    """量仓跟随：价涨仓增多 / 价跌仓增空"""
    c, oi = _closes(rows), _cols(rows, "oi")
    out = [0] * len(c)
    if max(oi) <= 0:
        return out
    for i in range(len(c)):
        if i < 6:
            continue
        dc = _pct(c[i], c[i - 5]) if c[i - 5] else 0
        do = _pct(oi[i], oi[i - 5]) if oi[i - 5] else 0
        if dc > 0.3 and do > 1:
            out[i] = 1
        elif dc < -0.3 and do > 1:
            out[i] = -1
        else:
            out[i] = out[i - 1] if i else 0
    return out


RULES = {
    "ma_cross":   ("均线交叉(MA20/60+ADX)", _signals_ma),
    "donchian":   ("唐奇安突破(20日)", _signals_break),
    "mean_revert": ("布林反向(均值回归)", _signals_meanrev),
    "flow":       ("量仓跟随", _signals_flow),
}


def backtest(rows, signals, mult=1.0, fee_lot=3.3, atr_mult=2.0,
             hold_max=20, start=0, end=None):
    """
    逐日回测：信号次日开盘入场，止损 2×ATR / 目标 3×ATR / 超时 hold_max 出场
    只用历史数据算 ATR（滚动窗口），无未来函数。
    """
    n = len(rows)
    end = end or n
    o, h, l, c = (_cols(rows, "open"), _cols(rows, "high"),
                  _cols(rows, "low"), _closes(rows))
    trs = []
    pos = 0          # 0 空仓，1 多，-1 空
    entry = 0.0
    stop = tgt = 0.0
    entry_i = 0
    bars = 0
    for i in range(max(start, 30), end):
        if pos != 0:
            bars += 1
            # 先判止损（同日双触按更差处理）
            hit_s = (l[i] <= stop) if pos > 0 else (h[i] >= stop)
            hit_t = (h[i] >= tgt) if pos > 0 else (l[i] <= tgt)
            exit_px = None
            reason = ""
            if hit_s:
                exit_px = stop; reason = "止损"
            elif hit_t:
                exit_px = tgt; reason = "目标"
            elif bars >= hold_max:
                exit_px = c[i]; reason = "超时"
            if exit_px is not None:
                gross = (exit_px - entry) * pos * mult
                pnl = gross - fee_lot * 2
                trs.append({"i": i, "i0": entry_i, "side": pos, "entry": entry, "exit": exit_px,
                            "pnl": pnl, "reason": reason, "bars": bars})
                pos = 0; bars = 0
                continue
        else:
            if i + 1 >= end:
                continue
            sg = signals[i] if i < len(signals) else 0
            if sg == 0:
                continue
            # ATR 用截至 i 的历史（滚动 14）
            seg = rows[max(0, i - 40):i + 1]
            try:
                av, _, _ = H.atr(seg, 14)
            except Exception:
                av = 0.0
            if av <= 0:
                continue
            pos = sg
            entry_i = i + 1
            entry = o[i + 1] if i + 1 < len(o) else c[i]
            if not entry:
                pos = 0; continue
            stop = entry - atr_mult * av if pos > 0 else entry + atr_mult * av
            tgt = entry + atr_mult * 1.5 * av if pos > 0 else entry - atr_mult * 1.5 * av
            bars = 0
    return trs


def _stat(trs):
    if not trs:
        return {"n": 0}
    pnls = [t["pnl"] for t in trs]
    n = len(pnls)
    w = [p for p in pnls if p > 0]
    l = [-p for p in pnls if p <= 0]
    net = sum(pnls)
    eq, peak, mdd = 0.0, 0.0, 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
    return {"n": n, "winrate": len(w) / n * 100.0, "net": net,
            "avg_win": (sum(w) / len(w)) if w else 0.0,
            "avg_loss": (sum(l) / len(l)) if l else 0.0,
            "pf": (sum(w) / sum(l)) if l and sum(l) > 0 else float("inf"),
            "avg": net / n, "mdd": mdd}


def bench_buyhold(rows, mult=1.0, fee_lot=3.3, start=0, end=None):
    """基准：区间内始终持 1 手多单（最朴素的对照）"""
    n = len(rows)
    end = end or n
    if end - start < 5:
        return 0.0
    o, c = _cols(rows, "open"), _closes(rows)
    e0 = o[start] if o[start] else c[start]
    e1 = c[end - 1]
    if not e0 or not e1:
        return 0.0
    return (e1 - e0) * mult - fee_lot * 2


def evaluate_rules(rows, mult=1.0, fee_lot=3.3, split=0.6):
    """全部候选规则：全样本 + 样本内 + 样本外（均附基准对照）"""
    n = len(rows)
    cut = int(n * split)
    res = {}
    res["__bench__"] = {
        "label": "基准·始终持多1手",
        "full": bench_buyhold(rows, mult, fee_lot, 0, n),
        "in": bench_buyhold(rows, mult, fee_lot, 0, cut),
        "out": bench_buyhold(rows, mult, fee_lot, cut, n),
        "is_bench": True,
    }
    for key, (label, fn) in RULES.items():
        try:
            sig = fn(rows)
        except Exception as e:
            res[key] = {"label": label, "error": type(e).__name__}
            continue
        try:
            _all = backtest(rows, sig, mult, fee_lot, start=0, end=n)
            full = _stat(_all)
            ins = _stat([t for t in _all if t.get("i0", 0) < cut])
            outs = _stat([t for t in _all if t.get("i0", 0) >= cut])
        except Exception as e:
            res[key] = {"label": label, "error": type(e).__name__}
            continue
        res[key] = {"label": label, "full": full, "in": ins, "out": outs}
    return res


def pick_rule(res):
    """选样规则：样本内选优，样本外必须同号且为正才认可"""
    cands = [(k, v) for k, v in res.items()
             if not k.startswith("__") and not v.get("error")
             and v.get("in", {}).get("n", 0) >= 3]
    if not cands:
        return None, "无规则达到最小样本(样本内<3笔)"
    cands.sort(key=lambda kv: -kv[1]["in"].get("net", -1e18))
    best_k, best_v = cands[0]
    o = best_v.get("out", {})
    bench = res.get("__bench__") or {}
    b_out = _f(bench.get("out"))
    b_full = _f(bench.get("full"))
    best_v = dict(best_v)
    best_v["bench_out"] = b_out
    best_v["bench_full"] = b_full
    verdict = ""
    if o.get("n", 0) < 3:
        verdict = "⚠ 样本外交易<3笔，无法验证，结论不可用于实盘"
    elif o.get("net", 0) <= 0:
        verdict = ("⚠ 样本内最优规则在样本外为负 → 典型过拟合，"
                   "该规则不可采信")
    else:
        verdict = "✓ 样本内选优、样本外仍为正（弱证据，仍需更多样本）"
    if o.get("net", 0) > 0 and b_out > 0 and o.get("net", 0) < b_out:
        verdict += f"；⚠ 但样本外跑输基准（持多 {b_out:+.0f}），无超额"
    elif o.get("net", 0) > 0:
        verdict += f"；样本外跑赢基准（持多 {b_out:+.0f}）"
    return {"key": best_k, **best_v, "verdict": verdict}, None


# ══════════════════════════════════════════════════════════════
#  未来趋势：情景推演（非概率预测）
# ══════════════════════════════════════════════════════════════

def scenarios(ctx, px, atr, dims, side):
    st = next((d for d in dims if d["key"] == "structure"), None)
    lv = (st or {}).get("levels") or {}
    hi20, lo20 = _f(lv.get("hi20"), px * 1.01), _f(lv.get("lo20"), px * 0.99)
    hi60, lo60 = _f(lv.get("hi60"), px * 1.03), _f(lv.get("lo60"), px * 0.97)
    out = []
    if side >= 0:
        out.append({
            "name": "上行突破", "trigger": f"站上 {_fmt(hi20)}（20日高，{_pct(hi20,px):+.2f}%）",
            "path": f"→ 目标 {_fmt(hi20 + atr)} / 扩展 {_fmt(max(hi60, hi20 + 2*atr))}",
            "note": "需成交量同步放大，否则易假突破"})
    if side <= 0:
        out.append({
            "name": "下行破位", "trigger": f"跌破 {_fmt(lo20)}（20日低，{_pct(lo20,px):+.2f}%）",
            "path": f"→ 目标 {_fmt(lo20 - atr)} / 扩展 {_fmt(min(lo60, lo20 - 2*atr))}",
            "note": "破位后若快速收回，为空头陷阱"})
    out.append({
        "name": "区间震荡", "trigger": f"维持 {_fmt(lo20)} ~ {_fmt(hi20)}",
        "path": f"波动带宽约 {_fmt(hi20 - lo20)}（占现价 {(hi20-lo20)/px*100 if px else 0:.2f}%）",
        "note": "震荡市中趋势策略磨损最大，宜减手数或停手"})
    return out


def forecast_note(symbol="NI", horizon=5):
    """读取预测实验室的结论：有无方向预测力"""
    # 首选：直接调用实验室的分辨率函数（权威口径）
    try:
        import forecastlab as FL
        dd = FL.resolution(symbol, horizon)
        if isinstance(dd, dict) and dd.get("res") is not None:
            res = _f(dd["res"])
            noise = _f(dd.get("noise"), 0.004)
            if res < max(0.004, noise):
                return {"res": res,
                        "text": (f"⛔ 预测实验室结论（{symbol} {horizon}日）："
                                 f"模型分辨率 RES={res:.4f} ≤ 噪声底线 {noise:.4f}，\n"
                                 "   即技术因子无法区分「本次」与历史平均。"
                                 "故本策略的方向判断不构成预测优势，\n"
                                 "   它的价值在于规则化执行（何时做/做多少/何时放弃），而非押方向。")}
            return {"res": res,
                    "text": (f"预测实验室（{symbol} {horizon}日）：RES={res:.4f} > 噪声底线，"
                             "方向判断具备一定区分度。")}
    except Exception:
        pass
    try:
        p = os.path.join(DATA, "forecast_lab.json")
        if not os.path.exists(p):
            return None
        j = json.load(open(p, encoding="utf-8"))
    except Exception:
        return None
    # 宽松地找分辨率字段
    def walk(o, depth=0):
        if depth > 4:
            return None
        if isinstance(o, dict):
            for k, v in o.items():
                if k.upper() in ("RES", "RESOLUTION", "分辨率") and isinstance(v, (int, float)):
                    return float(v)
            for v in o.values():
                r = walk(v, depth + 1)
                if r is not None:
                    return r
        elif isinstance(o, list):
            for v in o[:20]:
                r = walk(v, depth + 1)
                if r is not None:
                    return r
        return None
    res = walk(j)
    if res is None:
        return None
    if res < 0.005:
        return {"res": res,
                "text": (f"⛔ 预测实验室结论：模型分辨率 RES={res:.4f}（≈0），"
                         "即技术因子无法区分「本次」与历史平均。\n"
                         "   故本策略的方向判断不构成预测优势，"
                         "价值在于规则化执行（何时做/做多少/何时放弃），而非押方向。")}
    return {"res": res,
            "text": f"预测实验室：模型分辨率 RES={res:.4f}，具备一定区分度，方向判断可参考。"}


# ══════════════════════════════════════════════════════════════
#  主入口
# ══════════════════════════════════════════════════════════════

def analyze(symbol, style="intraday", price=None, do_update=False,
            with_backtest=True, equity=None):
    ctx = ensure_data(symbol, do_update=do_update)
    px, pxsrc = current_price(ctx, price)
    if equity:
        try:
            E.save_config(equity=float(equity))
        except Exception:
            pass

    rows = ctx["rows"]
    # 无数据：拒绝生成策略（否则会输出全 0 的假价位，比不输出更危险）
    if not rows or not ctx["base_rows"]:
        return {"no_data": True, "ctx": ctx, "dims": [], "syn": {"dir": 0},
                "account": {}, "levels": {}, "time": {}, "scenarios": [],
                "backtest": None}

    atr = 0.0
    if len(rows) >= 20:
        try:
            atr, _, _ = H.atr(rows, 14)
        except Exception:
            atr = 0.0
    if atr <= 0:
        atr = px * 0.017

    dims = []
    for fn in ALL_DIMS:
        try:
            dims.append(fn(ctx, px))
        except Exception as e:
            dims.append(_dim_blank(fn.__name__, fn.__name__, f"异常 {type(e).__name__}"))
    acc = dim_account(ctx, px, style=style, atr=atr)
    dims.append(acc)

    syn = synthesize(dims)
    side = syn["dir"]
    lv = build_levels(ctx, px, atr, dims, side if side else 1, style)
    tb = time_budget(dims, style)
    sc = scenarios(ctx, px, atr, dims, side)

    bt = None
    btrows = ctx.get("bt_rows") or rows
    if with_backtest and len(btrows) >= 200:
        try:
            sp = E.spec(ctx["base"], px=px, style=style)
            mult = _f(sp.get("mult"), 1.0)
            fee = E.fee_per_lot_for(ctx["base"]) or 3.3
            res = evaluate_rules(btrows, mult=mult, fee_lot=fee)
            pick, err = pick_rule(res)
            bt = {"rules": res, "pick": pick, "err": err}
        except Exception as e:
            bt = {"error": type(e).__name__}

    return {
        "ctx": ctx, "px": px, "pxsrc": pxsrc, "atr": atr, "style": style,
        "dims": dims, "syn": syn, "levels": lv, "time": tb,
        "scenarios": sc, "backtest": bt, "account": acc,
        "forecast_note": forecast_note(ctx["base"], 5),
    }


def render(r, verbose=True):
    L = []
    A = L.append
    if r.get("no_data"):
        ctx = r["ctx"]
        A("=" * 78)
        A(f"  交易策略 · {ctx['symbol']}")
        A("-" * 78)
        A("")
        A(f"  ⛔ 无可用数据，拒绝生成策略。")
        A(f"     品种 {ctx['base']} / 合约 {ctx['contract'] or '未指定'} 本地均无日线。")
        A("")
        A("  可以尝试：")
        A(f"     1. 联网补全：ni.py strategy --symbol {ctx['symbol']} --update")
        A(f"     2. 先更新品种日线：ni.py history --do update --symbol {ctx['base']}")
        A(f"     3. 确认代码是否正确（连续合约为 {ctx['cont_symbol']}）")
        A("")
        A("  ⚠ 数据不足时输出任何价位都是编造，故此处不给出策略。")
        A("")
        A("=" * 78)
        return "\n".join(L)
    ctx, px, atr = r["ctx"], r["px"], r["atr"]
    syn, dims = r["syn"], r["dims"]
    side = syn["dir"]

    A("=" * 78)
    A(f"  交易策略 · {ctx['symbol']}   风格 {r['style']}")
    A("-" * 78)

    # 数据
    A("")
    A("【数据概况】")
    if ctx["base_rows"]:
        b = ctx["base_rows"][-1]
        A(f"  品种连续 {ctx['cont_symbol']}   日线 {len(ctx['base_rows'])} 条"
          f"   最新 {b['date']} 收 {_fmt(_f(b['close']))}")
    if ctx["contract_rows"]:
        c = ctx["contract_rows"][-1]
        A(f"  合约 {ctx['contract']}      日线 {len(ctx['contract_rows'])} 条"
          f"   最新 {c['date']} 收 {_fmt(_f(c['close']))}")
    mins = " / ".join(f"{k}m {len(v)}" for k, v in ctx["min_rows"].items() if v)
    A(f"  分钟线  {mins or '无'}")
    A(f"  分析主用：{ctx['rows_src']}   现价基准：{r['pxsrc']} = {_fmt(px)}")
    for u in ctx["updated"]:
        A(f"  ✓ 已更新 {u}")
    for n in ctx["notes"]:
        A(f"  ⚠ {n}")

    # 维度
    A("")
    A("【多维扫描】")
    for d in dims:
        if d["key"] == "account":
            continue
        mark = "✓" if d.get("ok") else "○"
        arrow = {1: "↑多", -1: "↓空", 0: "—中"}.get(d.get("dir", 0), "—")
        A(f"  {mark} {d['name']:<18} {arrow}  强度{d['score']:.0f}  {d['detail']}")
    ok_n = len([d for d in dims if d.get("ok") and d["key"] != "account"])
    A(f"  （{ok_n}/{len(dims)-1} 个维度有效）")

    # 合成
    A("")
    A("【合成结论】")
    dir_txt = {1: "偏多", -1: "偏空", 0: "无方向/观望"}.get(side, "观望")
    A(f"  方向    {dir_txt}    一致性 {syn['consistency']*100:.0f}%"
      f"   置信度 {syn['conf']:.0f}（{conf_label(syn['conf'])}）")
    A(f"  {syn['votes']}，净票 {syn.get('net',0):+.2f}")
    A(f"  ⚠ 一致性≠胜率：多维度同向常因同源相关，"
      f"置信度已按独立信息源折算（上限 {CONF_CAP:.0f}）")
    fn = r.get("forecast_note")
    if fn:
        A("")
        A("  " + fn["text"].replace("\n", "\n  "))

    # 策略
    A("")
    A("【策略】")
    acc = r["account"]
    if side == 0:
        A("  ⛔ 建议观望：各维度未形成方向性共识")
        A(f"     触发再看的条件：见下方【未来情景】中的突破位")
    else:
        sname = "做多" if side > 0 else "做空"
        lv = r["levels"]
        A(f"  行动    逢{'回踩' if side>0 else '反弹'}{sname}"
          f" / 或{'上破' if side>0 else '下破'} {_fmt(lv['break'])} 追{sname}")
        A(f"  止损    {_fmt(lv['stop'])}  （{_pct(lv['stop'],px):+.2f}%，"
          f"{abs(lv['stop']-px)/atr:.2f}×ATR）")
        A(f"  目标    第一 {_fmt(lv['tgt1'])}（{_pct(lv['tgt1'],px):+.2f}%）"
          f"   第二 {_fmt(lv['tgt2'])}（{_pct(lv['tgt2'],px):+.2f}%）")
        rr = abs(lv["tgt1"] - px) / max(abs(lv["stop"] - px), 1e-9)
        A(f"  盈亏比  {rr:.2f} : 1")
    A(f"  手数    {acc['qty']} 手"
      f"    （1手风险 {_fmt(acc['risk_1lot'])} / 纪律线 {_fmt(acc['hard_cap'])}；"
      f"风格建议预算 {_fmt(acc['max_risk'])}"
      f" = 权益{_fmt(acc['equity'])}×{acc['budget']*100:.1f}%）")
    if not acc["ok_qty"]:
        # ⚠ 纪律线是【绝对额】，与权益无关：权益翻倍也不会让 1 手风险变小。
        #   此前只按风格百分比反推「需权益 ≥ 98,120」，等于暗示"攒够钱就能做"，
        #   但权益真到 98,120 时 1 手风险仍是 1,962 > 纪律线 1,000，照样开不了。
        #   且与 forecast 的「需权益 57,926」互相打架 —— 两个口径都在误导。
        _need = acc["risk_1lot"] / max(acc["budget"], 1e-9)
        A(f"  ⛔ 风险预算不足：1 手风险 {_fmt(acc['risk_1lot'])} 已超纪律线 "
          f"{_fmt(acc['hard_cap'])}")
        A(f"     ⚠ 纪律线是绝对额：权益增长不会降低 1 手风险，攒钱解决不了")
        A(f"       （按风格预算 {acc['budget']*100:.1f}% 反推需权益 ≥ {_fmt(_need)}，"
          f"但届时 1 手风险仍 {_fmt(acc['risk_1lot'])} > {_fmt(acc['hard_cap'])}）")
        A(f"     出路：① 换更小颗粒度品种（ni.py fit）"
          f" ② 改用更窄止损的日内风格 ③ 用期权把亏损封顶（ni.py option）")
    tb = r["time"]
    A(f"  时效    最长持有 {tb['hours']:.0f} 小时（{tb['src']}）")
    A(f"          {tb['why']}")
    h = next((d for d in dims if d["key"] == "history" and d.get("ok")), None)
    if h:
        s = h["stats"]
        A(f"  ⚠ 作废条件：超过 {tb['hours']:.0f} 小时未达目标 → 无条件离场；"
          f"触及止损 → 立即离场，不等待")

    # 未来情景
    A("")
    A("【未来情景】")
    for i, s in enumerate(r["scenarios"], 1):
        A(f"  {i}. {s['name']}")
        A(f"     触发 {s['trigger']}")
        A(f"     路径 {s['path']}")
        A(f"     注意 {s['note']}")

    # 回测
    A("")
    A("【规则历史验证】")
    bt = r.get("backtest")
    if not bt:
        A("  跳过（数据不足 200 条或未启用）")
    elif bt.get("error"):
        A(f"  回测失败 {bt['error']}")
    else:
        for k, v in bt["rules"].items():
            if k.startswith("__"):
                A(f"  {v['label']:<22} 全样本 {_f(v.get('full')):>+9.0f} | "
                  f"样本内 {_f(v.get('in')):>+9.0f} | 样本外 {_f(v.get('out')):>+9.0f}")
                continue
            if v.get("error"):
                A(f"  {v['label']:<22} 失败 {v['error']}")
                continue
            f_, i_, o_ = v["full"], v["in"], v["out"]
            A(f"  {v['label']:<22} 全样本 n={f_.get('n',0):<3} "
              f"净{f_.get('net',0):>+9.0f} 胜率{f_.get('winrate',0):>5.1f}%")
            A(f"  {'':<22} 样本内 n={i_.get('n',0):<3} "
              f"净{i_.get('net',0):>+9.0f} | 样本外 n={o_.get('n',0):<3} "
              f"净{o_.get('net',0):>+9.0f}")
        pk = bt.get("pick")
        A("")
        if pk:
            A(f"  样本内最优：{pk['label']}   {pk['verdict']}")
        else:
            A(f"  {bt.get('err')}")
        A("  ⚠ 回测未含滑点/停板/跳空，实盘结果通常更差；"
          "样本外<10笔时结论仅供参考")

    A("")
    A("=" * 78)
    return "\n".join(L)


def to_dict(r):
    """给 UI / JSON 输出用"""
    return {
        "symbol": r["ctx"]["symbol"], "px": r["px"], "pxsrc": r["pxsrc"],
        "atr": r["atr"], "style": r["style"],
        "dir": r["syn"]["dir"], "conf": r["syn"]["conf"],
        "consistency": r["syn"]["consistency"],
        "dims": [{k: v for k, v in d.items() if k != "table"} for d in r["dims"]],
        "levels": r["levels"], "time": r["time"],
        "scenarios": r["scenarios"], "account": r["account"],
        "forecast_note": (r.get("forecast_note") or {}).get("text"),
        "backtest": {k: (v if not isinstance(v, dict) else
                         {kk: vv for kk, vv in v.items()})
                     for k, v in (r.get("backtest") or {}).items()} if r.get("backtest") else None,
    }
