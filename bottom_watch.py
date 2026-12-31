# -*- coding: utf-8 -*-
"""bottom_watch.py — L1/L2/L3 探底企稳分级观察器（只读 / 独立 / 不进评级）

定位（铁律）：
  · 只做「状态描述」，把探底企稳拆成 L1 预警 / L2 结构 / L3 确认 三条计数线
  · 不产买卖信号、不调权重、不碰 technicals.py / 评级层 / term/ / hist/
  · 不显著 → 只展示，不进评级

零依赖：只用标准库。不 import fundamentals / technicals / ni，
       放在项目根目录即可，覆盖更新不会与本模块冲突。

数据源：优先 data/fund/receipt_hist/（仓单，若存在）；日线由 --bars 指定。
        本模块自己不联网。

用法：
  python bottom_watch.py --demo                 # 合成数据自检
  python bottom_watch.py --symbol NI --bars <日线CSV或json>
  python bottom_watch.py --symbol NI --bars ... --save
"""
from __future__ import annotations
import argparse, json, os, sys, math
from datetime import date, timedelta

VERSION = "1.1.0"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "data", "bottom_watch")

# ---- 阈值（全部集中在此，便于审计；不改系统任何参数）----
TH = {
    "rsi6_oversold": 30.0,      # L1 RSI6 跌破
    "kdj_k_oversold": 20.0,     # L1 KDJ K 跌破（系统「超卖·衰减」同口径）
    "wr_oversold": -80.0,       # L1 W%R
    "cci_oversold": -100.0,     # L1 CCI
    "pctb_near_lower": 0.20,    # L1 布林 %B 接近下轨
    "vol_ratio_quiet": 0.85,    # 缩量（量比）
    "vol_ratio_surge": 1.50,    # 放量阳线确认（前5日均量倍数）
    "oi_up": 2.0,   # 单日±2% 为噪声带；三日累计±6% 判趋势（两套阈值，勿混用）,               # 仓变 > +2% 视为增仓
    "oi_down": -2.0,            # 仓变 < -3% 视为减仓
    "macd_shrink_days": 2,      # MACD 柱连续缩短天数
    "low_hold_days": 2,         # 连续不创新低天数
    "above_ma5_days": 1,        # 站上 MA5 天数
    "adx_cross": 0.0,           # +DI - -DI 转正
    "oi_trend_win": 3,          # 量仓趋势回看天数
    "oi_trend_pct": 6.0,        # 三日累计仓变超过此值才算趋势（否则视为震荡）
    "l3_min": 2,                # v1.0.9：L3 至少命中此条数才认「确认企稳」
    # v1.0.2 换月跳变：单合约连续序列（如 NI0）在换月日 oi 会台阶式跳变，
    # 与多空行为无关。实测 2853 根中有 70 次 |Δoi|>40%，最大 +319.6%，
    # 不剔除会把「换月」误判成「空头大幅新增」从而假触发 VETO。
    "oi_roll_pct": 40.0,        # 单日 |仓变| 超过此值判为换月跳变（剔除）
    "oi_roll_scan": 400,        # 换月扫描回看根数（够覆盖趋势窗口+余量）
}

# ---- 持仓量列名别名（v1.0.1：修复 "open interest" 等带空格列名被漏识别）----
# 命中即视为「持仓量」；顺序无关，全部小写比对
OI_ALIASES = (
    "oi", "openinterest", "open_interest", "open-interest",
    "持仓", "持仓量", "持仓手数", "hold", "holding", "holdings",
    "position", "openint", "interest", "合约持仓", "总持仓",
)
# 成交量列名（用于排除误判：volume≠oi）
VOL_ALIASES = ("volume", "vol", "turnover", "成交量", "volumn")
# 6 列无表头时的语义顺序（上期所/天勤常见 OHLCVI）
POSITIONAL_6 = ("open", "high", "low", "close", "volume", "oi")
# 量仓来源标记
OI_SRC_REAL = "真实持仓"
OI_SRC_EST = "成交量估算（非持仓量）"
OI_SRC_NONE = "无持仓数据"

# ---- 量价四象限（期货特有，企稳判读的核心）----
QUAD = {
    ("down", "up"):   ("价跌仓增", "空头新增进场 / 低位分歧剧烈 —— 最不宜抄底"),
    ("down", "down"): ("价跌仓减", "多头平仓离场 —— 跌势温和，接近衰竭"),
    ("up", "up"):     ("价涨仓增", "新多进场 —— 趋势延续性较强"),
    ("up", "down"):   ("价涨仓减", "空头止损被动上行 —— 反弹缺乏接力"),
}


# ============ 基础指标 ============
def _sma(xs, n):
    if len(xs) < n or n <= 0:
        return None
    return sum(xs[-n:]) / n


def _ema_series(xs, n):
    if not xs:
        return []
    k = 2.0 / (n + 1)
    out = [xs[0]]
    for v in xs[1:]:
        out.append(out[-1] + k * (v - out[-1]))
    return out


def calc_ind(bars, oi_src=None):
    """bars: [{date,open,high,low,close,volume?,oi?}, ...] 按时间升序
    返回逐日指标字典列表（长度与 bars 一致，前期不足处为 None）"""
    cl = [b["close"] for b in bars]
    hi = [b["high"] for b in bars]
    lo = [b["low"] for b in bars]
    vol = [b.get("volume") for b in bars]
    n = len(bars)
    out = []
    difs = []
    # 预计算 DIF
    if n >= 26:
        e12 = _ema_series(cl, 12)
        e26 = _ema_series(cl, 26)
        difs = [a - b for a, b in zip(e12, e26)]
    dea = _ema_series(difs, 9) if len(difs) >= 9 else []
    for i in range(n):
        d = {}
        d["date"] = bars[i].get("date")
        d["oi_src"] = oi_src
        for _k in ("volume", "oi"):
            d[_k] = bars[i].get(_k)
        d["close"] = cl[i]
        # 均线
        for m in (5, 10, 20, 60):
            d[f"ma{m}"] = _sma(cl[:i + 1], m)
        # ATR14
        if i >= 14:
            trs = []
            for j in range(i - 13, i + 1):
                if j <= 0:
                    trs.append(hi[j] - lo[j])
                else:
                    trs.append(max(hi[j] - lo[j], abs(hi[j] - cl[j - 1]),
                                  abs(lo[j] - cl[j - 1])))
            d["atr"] = sum(trs) / len(trs)
        else:
            d["atr"] = None
        # RSI
        if i >= 6:
            g = l = 0.0
            for j in range(i - 5, i + 1):
                ch = cl[j] - cl[j - 1] if j > 0 else 0.0
                g += max(ch, 0.0); l += max(-ch, 0.0)
            d["rsi6"] = 100.0 if l == 0 else 100 - 100 / (1 + g / l)
        if i >= 14:
            g = l = 0.0
            for j in range(i - 13, i + 1):
                ch = cl[j] - cl[j - 1] if j > 0 else 0.0
                g += max(ch, 0.0); l += max(-ch, 0.0)
            d["rsi14"] = 100.0 if l == 0 else 100 - 100 / (1 + g / l)
        # KDJ(9,3,3)
        if i >= 8:
            hh = max(hi[i - 8:i + 1]); ll = min(lo[i - 8:i + 1])
            rsv = 50.0 if hh == ll else (cl[i] - ll) / (hh - ll) * 100
            pk = d.get("_k", 50.0); pd = d.get("_d", 50.0)
            d["k"] = (2 * pk + rsv) / 3
            d["d"] = (2 * pd + d["k"]) / 3
            d["j"] = 3 * d["k"] - 2 * d["d"]
            d["_k"] = d["k"]; d["_d"] = d["d"]
        # 布林(20,2)
        if i >= 19:
            w = cl[i - 19:i + 1]
            m = sum(w) / 20
            sd = math.sqrt(sum((v - m) ** 2 for v in w) / 20)
            d["boll_mid"] = m; d["boll_sd"] = sd
            d["boll_up"] = m + 2 * sd; d["boll_lo"] = m - 2 * sd
            d["pctb"] = 0.5 if sd == 0 else (cl[i] - (m - 2 * sd)) / (4 * sd)
            d["bw"] = (4 * sd / m * 100) if m else None
        # MACD
        if i < len(difs):
            d["dif"] = difs[i]
            d["dea"] = dea[i] if i < len(dea) else None
            d["macd_bar"] = (difs[i] - dea[i]) * 2 if i < len(dea) else None
        # 量
        if vol[i] is not None and i >= 5:
            pv = [v for v in vol[i - 5:i] if v is not None]
            d["vol"] = vol[i]
            d["vol_ma5"] = sum(pv) / len(pv) if pv else None
            d["vol_ratio"] = (vol[i] / d["vol_ma5"]) if d["vol_ma5"] else None
        # 仓变
        if bars[i].get("oi") is not None and i >= 1 and bars[i - 1].get("oi"):
            if oi_src == OI_SRC_REAL or bars[i].get("oi_src") == OI_SRC_REAL:
                d["oi_chg"] = (bars[i]["oi"] / bars[i - 1]["oi"] - 1) * 100
        out.append(d)
    for _i in range(1, len(out)):
        try:
            if out[_i].get("oi") and out[_i-1].get("oi") and float(out[_i-1]["oi"])>0:
                out[_i]["oi_chg"]=(float(out[_i]["oi"])/float(out[_i-1]["oi"])-1.0)*100.0
        except (TypeError,ValueError,ZeroDivisionError):
            pass

    return out


# ============ L1 / L2 / L3 判定 ============
def judge(ind):
    """对给定指标序列（已算好）做分级判定，返回结构化结果"""
    cur = ind[-1] if ind else {}
    # v1.0.8：调用方没显式给 oi_src 时，默认按「真实持仓」处理。
    # 旧版默认 None → 直接 SKIP，导致直接调 judge(calc_ind(bars)) 时
    # 象限/BLOCK 整块消失（只有 CLI 走 _unwrap 那条路才有来源）。
    if cur.get("oi_src") in (None, ""):
        for _b in reversed(ind or []):
            if _b.get("oi_src"):
                cur["oi_src"] = _b["oi_src"]
                break
        else:
            cur["oi_src"] = OI_SRC_REAL
    res = {"L1": [], "L2": [], "L3": [], "L3_miss": [], "quad": None, "flags": []}

    # ---- L1 预警：超卖（只说明跌得急，不是买点）----
    if cur.get("rsi6") is not None and cur["rsi6"] < TH["rsi6_oversold"]:
        res["L1"].append(("RSI6 超卖", f"RSI6={cur['rsi6']:.1f} < {TH['rsi6_oversold']}"))
    if cur.get("k") is not None and cur["k"] < TH["kdj_k_oversold"]:
        res["L1"].append(("KDJ 超卖衰减", f"K={cur['k']:.1f} < {TH['kdj_k_oversold']}"))
    if cur.get("wr") is not None and cur["wr"] <= TH["wr_oversold"]:
        res["L1"].append(("W%R 超卖", f"W%R={cur['wr']:.0f}"))
    if cur.get("cci") is not None and cur["cci"] <= TH["cci_oversold"]:
        res["L1"].append(("CCI 超卖", f"CCI={cur['cci']:.0f}"))
    if cur.get("pctb") is not None and cur["pctb"] <= TH["pctb_near_lower"]:
        res["L1"].append(("布林近下轨", f"%B={cur['pctb']:.2f}"))

    # ---- 量价四象限（期货核心）----
    if len(ind) >= 2:
        pdir = "up" if ind[-1]["close"] >= ind[-2]["close"] else "down"
        oi = cur.get("oi_chg")
        # v1.0.8：调用方只给了 bars[].oi（没预算 oi_chg）时，这里按末两根补算。
        # 旧版缺这步 → 直接调 judge(calc_ind(bars)) 时 oi_chg 恒为 None，象限整块消失。
        if oi is None:
            _p, _c = ind[-2], ind[-1]
            try:
                if _p.get("oi") and _c.get("oi") and float(_p["oi"]) > 0:
                    oi = (float(_c["oi"]) / float(_p["oi"]) - 1.0) * 100.0
            except (TypeError, ValueError, ZeroDivisionError):
                oi = None
        if oi is not None:
            odir = "up" if oi > TH["oi_up"] else ("down" if oi < TH["oi_down"] else "flat")
            if odir != "flat":
                nm, mean = QUAD[(pdir, odir)]
                res["quad"] = {"name": nm, "mean": mean,
                               "price": pdir, "oi": odir, "oi_chg": oi}
                if (pdir, odir) == ("down", "up"):
                    res["flags"].append("BLOCK:价跌仓增=空头新增，禁止把超卖当买点")
                if (pdir, odir) == ("down", "down"):
                    res["L2"].append(("空头平仓离场", f"仓变{oi:+.2f}%"))

    # ---- L2 结构：初步止跌 ----
    # MACD 柱连续缩短（动能衰减）
    bars_ = [x.get("macd_bar") for x in ind[-4:]]
    if all(v is not None for v in bars_) and len(bars_) >= 3:
        if abs(bars_[-1]) < abs(bars_[-2]) < abs(bars_[-3]):
            res["L2"].append(("MACD柱连续缩短",
                              f"{bars_[-3]:.0f}→{bars_[-2]:.0f}→{bars_[-1]:.0f}"))
    elif bars_ and bars_[-1] is not None and bars_[-2] is not None:
        # 反向标记：动能仍在放大
        if abs(bars_[-1]) > abs(bars_[-2]):
            res["flags"].append(f"BLOCK:MACD柱仍在放大({bars_[-2]:.0f}→{bars_[-1]:.0f})，下跌动能未衰减")
    # 连续不创新低
    k = TH["low_hold_days"]
    if len(ind) > k + 1:
        lows = [x["close"] for x in ind[-(k + 1):]]
        if cur.get("close") is not None and min(lows) >= min(x["close"] for x in ind[-(k + 6):-1]):
            # v1.1.0：旧文案「近3日收盘 112790」把参考低点写成了最新收盘，
            # 取错代表值。这里明确标注「低点」并同时给出最新收盘。
            res["L2"].append((f"连续{k}日不创新低",
                              f"近{k+1}日收盘低点 {min(lows):.0f}"
                              f"（最新 {cur['close']:.0f}）"))
    # 站上 MA5 且 MA5 走平/上行
    if cur.get("ma5") and cur.get("close"):
        if cur["close"] > cur["ma5"]:
            prev = ind[-2].get("ma5") if len(ind) > 1 else None
            tr = "MA5上行" if (prev and cur["ma5"] >= prev) else "MA5仍下行"
            res["L2"].append(("站上MA5", f"收{cur['close']:.0f}>MA5{cur['ma5']:.0f}，{tr}"))
    # 缩量（地量候选）
    if cur.get("vol_ratio") is not None and cur["vol_ratio"] <= TH["vol_ratio_quiet"]:
        res["L2"].append(("缩量", f"量比{cur['vol_ratio']:.2f}"))
    # 底背离：价新低，MACD柱不新低
    if len(ind) >= 20:
        c0 = cur.get("close"); b0 = cur.get("macd_bar")
        if c0 and b0 is not None:
            prev = [(x["close"], x.get("macd_bar")) for x in ind[-20:-1]
                    if x.get("macd_bar") is not None]
            if prev:
                mc = min(p[0] for p in prev); mb = min(p[1] for p in prev)
                if c0 <= mc and b0 > mb:
                    res["L2"].append(("底背离", f"价新低{c0:.0f}≤{mc:.0f}，MACD柱{b0:.0f}>{mb:.0f}"))

    # ---- L3 确认：真企稳 ----
    # v1.0.9：逐项记录「未满足」条件，供渲染显式列出，避免只看命中数产生错觉
    miss = res["L3_miss"]
    def _l3(name, ok, hit_txt, miss_txt):
        (res["L3"] if ok else miss).append((name, hit_txt if ok else miss_txt))

    if len(ind) >= 2:
        up = ind[-1]["close"] > ind[-2]["close"]
        vr = cur.get("vol_ratio")
        body = ind[-1]["close"] - ind[-1].get("open", ind[-1]["close"])
        prevbody = ind[-2]["close"] - ind[-2].get("open", ind[-2]["close"])
        _l3("放量阳线", bool(up and vr and vr >= TH["vol_ratio_surge"]),
            f"量比{vr:.2f}≥{TH['vol_ratio_surge']}" if vr else "量比缺失",
            (f"未放量阳线（量比{vr:.2f}<{TH['vol_ratio_surge']}）" if vr else "未放量阳线（量比缺失）"))
        _l3("看涨吞没/阳包阴", bool(up and prevbody < 0 and body > -prevbody / 2),
            f"实体{body:.0f} 过前阴一半", "无阳包阴形态")
    # 站上 MA20
    if cur.get("ma20") and cur.get("close"):
        _l3("站上MA20", cur["close"] > cur["ma20"],
            f"收{cur['close']:.0f}>MA20{cur['ma20']:.0f}",
            f"未站上MA20（收{cur['close']:.0f}≤{cur['ma20']:.0f}）")
    # 均线转纠缠（MA5 与 MA20 距离收窄）
    if cur.get("ma5") and cur.get("ma20"):
        gap = abs(cur["ma5"] / cur["ma20"] - 1) * 100
        _l3("均线纠缠", gap <= 1.5, f"MA5/MA20 差{gap:.2f}%",
            f"MA5/MA20 差{gap:.2f}%（未纠缠）")
    # DI 交叉
    if cur.get("dip") is not None and cur.get("dim") is not None:
        _l3("+DI上穿-DI", cur["dip"] - cur["dim"] > TH["adx_cross"],
            f"+DI{cur['dip']:.0f}>-DI{cur['dim']:.0f}",
            f"+DI{cur['dip']:.0f}≤-DI{cur['dim']:.0f}（未上穿）")
    # 量仓共振：价跌仓增结构后，持仓开始回落 + 放量阳
    if res["quad"] and res["quad"]["name"] == "价跌仓增":
        res["flags"].append("WAIT:等待持仓由增转减（空头止盈）+ 放量阳线，才是变盘确认")
    return res


def oi_trend_label(trend, price_dir="down", day_oi_dir=None):
    """v1.0.9：三日累计量仓趋势的**文案**按价格方向切换，判定值不变。

    v1.1.0：新增 day_oi_dir（当日仓变方向）。累计窗口与当日方向相反时
    （转折日），旧文案会说「新多持续进场」而屏上同时写「价涨仓减」，
    读成自相矛盾。这里改为明确区分「累计窗口」与「当日」。
    day_oi_dir 为 None 时保持 v1.0.9 逐字行为（向后兼容）。

    旧版把 trend=="up" 写死成「空头持续新增」，于是价涨仓增日出现
    「新多进场」与「空头持续新增」同屏自相矛盾。实际同一 oi 上升：
      价跌背景 → 空头新增进场（利空）
      价涨背景 → 新多持续进场 / 趋势延续（偏多）
    这里只改说法，不改 oi_trend() 返回的 ("up"/"down"/"flat"/"na") 与 VETO 条件。
    """
    # 转折日：累计方向已成立，但当日仓变反向 —— 不说「持续进场」
    if trend == "up" and day_oi_dir == "down":
        return "三日累计增仓趋势（累计窗口未翻向；当日已转减仓）"
    if trend == "down" and day_oi_dir == "up":
        return "三日累计减仓趋势（累计窗口未翻向；当日已转增仓）"
    if trend == "up":
        return ("三日累计增仓趋势（新多持续进场 / 趋势延续）"
                if price_dir == "up" else "三日累计增仓趋势（空头持续新增）")
    if trend == "down":
        return ("三日累计减仓趋势（空头止损被动上行 / 反弹缺乏接力）"
                if price_dir == "up" else "三日累计减仓趋势（空头止盈/多头撤退）")
    if trend == "flat":
        return "三日方向反复、无趋势（震荡期）"
    return "趋势样本不足"


def price_dir_of(res, ind=None):
    """取判定语境里的价格方向：优先用象限的 price 字段，其次末两根收盘。"""
    q = res.get("quad") or {}
    if q.get("price") in ("up", "down"):
        return q["price"]
    if ind and len(ind) >= 2:
        return "up" if ind[-1]["close"] >= ind[-2]["close"] else "down"
    return "down"


def day_oi_dir_of(res, ind=None):
    """v1.1.0：取当日仓变方向（up/down/flat/None），供趋势文案区分口径。

    优先用象限里已算好的 oi_chg，避免再按另一套公式复算。
    """
    q = res.get("quad") or {}
    chg = q.get("oi_chg")
    if chg is None and ind and len(ind) >= 2:
        chg = ind[-1].get("oi_chg")
    if chg is None:
        return None
    return "up" if chg > TH["oi_up"] else ("down" if chg < TH["oi_down"] else "flat")


def level_of(res):
    """v1.1.0：幂等包装。旧版重复调用会重复追加 WAIT/VETO 提示行。

    缓存绑定判定输入的指纹：同一份 res 多次调用不再重复追加 flags；
    内容被改动（例如测试里替换 L3 列表）则自动重算，不会误用旧值。
    """
    sig = repr((res.get("L1"), res.get("L2"), res.get("L3"),
                res.get("quad"), res.get("oi_src"), res.get("oi_trend")))
    if res.get("_level_sig") == sig and "_level_cache" in res:
        return res["_level_cache"]
    lv = _level_of_impl(res)
    res["_level_sig"] = sig
    res["_level_cache"] = lv
    return lv


def _level_of_impl(res):
    """综合级别：0 无 / 1 仅超卖 / 2 初步止跌 / 3 确认企稳

    量仓否决：价跌仓增（空头新增进场）时，价格/摆荡类结构不成立，
    级别压制在 L1，不允许凭「站上均线」之类給出企稳结论。
    """
    need = TH.get("l3_min", 2)
    if len(res["L3"]) >= need:
        lv = 3
    elif res["L3"]:
        # 命中但不足：不认「确认企稳」，退到 L2/L1 并明说原因
        lv = 2 if res["L2"] else (1 if res["L1"] else 0)
        res.setdefault("flags", []).append(
            f"WAIT:L3 仅命中 {len(res['L3'])} 条（需≥{need}）—— "
            f"结构确认不足，按 L{('2' if res['L2'] else '1')} 处理")
    elif res["L2"]:
        lv = 2
    elif res["L1"]:
        lv = 1
    else:
        lv = 0
    q = res.get("quad") or {}
    if q.get("name") == "价跌仓增" and lv >= 2:
        src = res.get("oi_src") or OI_SRC_NONE
        trend, cum, _n = res.get("oi_trend") or ("na", 0.0, 0)
        if src == OI_SRC_REAL and trend == "up":
            # 只有「真实持仓 + 三日累计增仓趋势」才压制级别
            res.setdefault("flags", []).append(
                f"VETO:价跌仓增压制级别 {lv}→1（三日累计仓变{cum:+.2f}%，"
                f"{oi_trend_label('up', 'down').split('（')[-1].rstrip('）')}进场，"
                f"结构信号不作数）")
            return 1
        if src == OI_SRC_REAL and trend == "flat":
            res.setdefault("flags", []).append(
                f"WAIT:量仓方向反复（三日累计{cum:+.2f}%，未成趋势）—— "
                f"不出否决也不断言企稳，等方向明确")
        elif src != OI_SRC_REAL:
            res.setdefault("flags", []).append(
                f"SKIP:量仓维度来源为「{src}」，不出 VETO（避免拿成交量冒充持仓）")
    return lv


LEVEL_TXT = {
    0: ("无信号", "既无超卖也无结构迹象，不做任何左侧动作"),
    1: ("仅超卖(L1)", "跌得急了，但不构成买点 —— 只提高关注度"),
    2: ("初步止跌(L2)", "出现结构迹象，可列入观察，仍非右侧买点"),
    3: ("确认企稳(L3)", "结构确认，才进入右侧讨论（仍非本模块给信号）"),
}


# ============ 展示 ============
def render(sym, ind, res, bars_used):
    cur = ind[-1] if ind else {}
    lv = level_of(res)
    t, mean = LEVEL_TXT[lv]
    W = 76
    L = []
    ap = L.append
    ap("=" * W)
    ap(f"  探底企稳分级观察 · {sym}（L1/L2/L3 独立状态机 · 不进评级）")
    ap("-" * W)
    ap(f"  数据 {cur.get('date')}   收 {cur.get('close')}   "
       f"ATR {cur.get('atr'):.0f}" if cur.get("atr") else f"  数据 {cur.get('date')}")
    ap(f"  样本 {bars_used} 根   version {VERSION}")
    ap("-" * W)
    ap(f"  【级别】{t}")
    ap(f"  {mean}")
    # 量仓象限
    if res["quad"]:
        q = res["quad"]
        ap(f"  量仓象限：{q['name']}（仓变{q['oi_chg']:+.2f}%）")
        ap(f"            {q['mean']}")
        # v1.0.1：来源 + 三日趋势，明确区分真实持仓与成交量估算
        _src = res.get("oi_src") or OI_SRC_NONE
        _t, _c, _n = res.get("oi_trend") or ("na", 0.0, 0)
        _pdir = price_dir_of(res, ind)
        _ddir = day_oi_dir_of(res, ind)
        ap(f"            来源：{_src}｜{oi_trend_label(_t, _pdir, _ddir)} 累计{_c:+.2f}%（{_n}点）")
        if (_t == "up" and _ddir == "down") or (_t == "down" and _ddir == "up"):
            ap("            ⓘ 累计窗口与当日仓变方向不同：两条时间尺度并存，非矛盾")
        if _src != OI_SRC_REAL:
            ap(f"            ⚠ 非真实持仓量，量仓维度仅供参考，不做 VETO")
        # v1.0.2：窗口内换月跳变已剔除，明示避免把换月当增仓
        if res.get("rolls_in_win"):
            for _d, _p, _c, _pc in res["rolls_in_win"]:
                ap(f"            ⚠ 换月跳变已剔除 {_d}：oi {_p:,.0f}→{_c:,.0f}"
                   f"（{_pc:+.2f}%），不计入累计")
        if res.get("roll_today"):
            ap(f"            ⚠ 今日为换月跳变日，单日量仓象限不判（避免假信号）")
    else:
        _src = res.get("oi_src") or OI_SRC_NONE
        ap(f"  量仓象限：{_src}，以「三日累计」判趋势；单日方向噪声大")
        if _src == OI_SRC_EST:
            ap(f"            ⚠ 检测到的是成交量列，不是持仓量 —— 已关闭量仓判定")
        for _d, _p, _c, _pc in (res.get("rolls_in_win") or []):
            ap(f"            ⚠ 换月跳变已剔除 {_d}：oi {_p:,.0f}→{_c:,.0f}（{_pc:+.2f}%）")
    ap("-" * W)
    ap(f"  L1 预警 · 超卖（{len(res['L1'])}）  只说明跌得急，不是买点")
    if res["L1"]:
        for a, b in res["L1"]:
            ap(f"     · {a:<14} {b}")
    else:
        ap("     （无）")
    ap(f"  L2 结构 · 初步止跌（{len(res['L2'])}）")
    if res["L2"]:
        for a, b in res["L2"]:
            ap(f"     · {a:<14} {b}")
    else:
        ap("     （无）")
    ap(f"  L3 确认 · 真企稳（{len(res['L3'])}）")
    if res["L3"]:
        for a, b in res["L3"]:
            ap(f"     · {a:<14} {b}")
    else:
        ap("     （无）")
    if res.get("L3_miss"):
        ap(f"  未满足的 L3 条件（{len(res['L3_miss'])}）  级别需≥{TH.get('l3_min', 2)} 条命中")
        for a, b in res["L3_miss"]:
            ap(f"     × {a:<14} {b}")
    if res["flags"]:
        ap("-" * W)
        ap("  阻断/等待提示")
        for f in res["flags"]:
            ap(f"     ⚠ {f}")
    ap("-" * W)
    ap("  口径：L1/L2/L3 只做状态描述，不产买卖信号、不进评级、不调权重")
    ap("        本模块零依赖、只读、不联网；technicals.py / 评级层不动")
    ap("        两份只读展示、互不背书：仓变为单日口径，评级侧为 5 日口径")
    ap("        口径清单与并排复核：ni.py caliber --do show / --do compare")
    ap("        参考：ATR 止损常取 2×ATR 外；跌破前低为硬线")
    ap("=" * W)
    return "\n".join(L)


# ============ 数据加载 ============
def _norm_col(h):
    """列名归一化 → 精炼别名（v1.0.8 重写）。
    旧实现只去分隔符、返回原形，导致「持仓量」不在 OI_ALIASES 里 →
    _looks_like_header 判不出表头、无表头分支也不认 6 列，整条加载链断掉。
    现改为：去分隔符后查 OI/VOL/OHLC/日期 精炼表，命中返回规范名。"""
    s = (h or "").strip().lower()
    for ch in ("_", "-", " ", "　", ".", "（）", "()", "（", "）"):
        s = s.replace(ch, "")
    if s in OI_ALIASES:
        return "oi"
    if s in VOL_ALIASES:
        return "volume"
    if s in ("open", "high", "low", "close"):
        return s
    if s in ("date", "datetime", "time", "trade_date", "日期"):
        return "date"
    # v1.0.8：常见中文 OHLCV 列名
    _CN = {"开盘": "open", "开盘价": "open", "今开": "open",
           "最高": "high", "最高价": "high",
           "最低": "low", "最低价": "low",
           "收盘": "close", "收盘价": "close", "今收": "close",
           "量": "volume", "vol": "volume",
           "持仓": "oi", "持仓量": "oi", "总持仓": "oi", "合约持仓": "oi"}
    if s in _CN:
        return _CN[s]
    return s


def _is_oi_col(h):
    return _norm_col(h) == "oi"


def _is_vol_col(h):
    return _norm_col(h) == "volume"


def _looks_like_header(head):
    """判断首行是否表头：需有列名**精确**匹配已知字段（归一化后）。
    数字行（如 "2026-12-15","116300"…）不会被误判为表头。"""
    for h in head:
        if _norm_col(h) in ("open", "high", "low", "close", "volume", "oi", "date"):
            return True
    return False


def load_bars(path, legacy=False):
    """支持 csv 与 json 列表。

    v1.0.1 修复：
      · 列名归一化识别持仓量（"open interest" / "持仓量" / "OI" / "hold"...）
      · 无表头 6 列按 OHLCVI 语义映射（上期所/天勤常见导出格式）
      · 返回 None 或在 bars 上附 _oi_src 由调用方读取
    """
    if not path or not os.path.exists(path):
        return None
    ext = os.path.splitext(path)[1].lower()
    raw = open(path, "r", encoding="utf-8-sig").read()
    arr = None
    oi_src = OI_SRC_NONE
    if ext == ".json":
        try:
            arr = json.loads(raw)
        except ValueError:
            return None
        if isinstance(arr, dict):
            arr = arr.get("bars") or arr.get("rows") or []
        if isinstance(arr, list):
            for r in arr:
                if isinstance(r, dict) and (r.get("oi") is not None):
                    oi_src = OI_SRC_REAL
                    break
    else:
        lines = [l for l in raw.replace("\r", "").splitlines() if l.strip()]
        if not lines:
            return None
        head = [h.strip().strip('"\'') for h in lines[0].split(",")]
        body = lines[1:]
        use_positional = False
        if not _looks_like_header(head):
            # 首行就是数据（无表头）：按列数做语义映射
            use_positional = True
            body = lines[:]
        arr = []
        has_oi_col = False
        if not use_positional:
            oi_idx = [i for i, h in enumerate(head) if _is_oi_col(h)]
            vol_idx = [i for i, h in enumerate(head) if _is_vol_col(h)]
            has_oi_col = bool(oi_idx)
            # 防误判：若同一列既是 volume 又是 oi，以 volume 优先（保守，不假装有持仓）
            if has_oi_col and oi_idx and oi_idx[0] in vol_idx:
                # 仅当「持仓列」其实就是成交量列（无独立持仓列）才回退
                rest = [i for i in oi_idx if i not in vol_idx]
                if rest:
                    oi_idx = rest
                else:
                    has_oi_col = False
        for l in body:
            parts = [p.strip().strip('"\'') for p in l.split(",")]
            if len(parts) < 5:
                continue
            d = {}
            if use_positional:
                # 5 列→OHLCV（无持仓）；6 列→OHLCVI（第 6 列按持仓量）
                # 首列=日期，其后依次 OHLC(V(I)：5 列→OHLCV，6 列→OHLCVOI
                for i, key in enumerate(POSITIONAL_6):
                    if i + 1 < len(parts):
                        d[key] = parts[i + 1]
                if len(parts) >= 7:
                    has_oi_col = True
                d["date"] = parts[0]  # 首列按日期
                # 数值列归一（POSITIONAL_6 只登记了 6 个键，超出忽略）
            else:
                for i, h in enumerate(head):
                    v = parts[i] if i < len(parts) else ""
                    n = _norm_col(h)
                    if n in ("open", "high", "low", "close", "volume", "date"):
                        d[n] = v
                    elif n == "oi":
                        d["oi"] = v
            if d.get("close") not in (None, ""):
                arr.append(d)
        # 有效持仓列且至少有一行非空 → 真实持仓
        if has_oi_col:
            cnt = 0
            for d in arr:
                try:
                    if d.get("oi") not in (None, "") and float(d.get("oi")) > 0:
                        cnt += 1
                except (TypeError, ValueError):
                    continue
            oi_src = OI_SRC_REAL if cnt >= 2 else OI_SRC_NONE
        else:
            oi_src = OI_SRC_NONE
    out = []
    for r in arr or []:
        try:
            b = {"date": r.get("date"), "open": float(r.get("open") or r.get("close")),
                 "high": float(r.get("high") or r.get("close")),
                 "low": float(r.get("low") or r.get("close")),
                 "close": float(r.get("close"))}
            for k2 in ("volume", "oi"):
                v = r.get(k2)
                b[k2] = float(v) if v not in (None, "") else None
            if oi_src:
                b["oi_src"] = oi_src
            # v1.0.8：把 oi / oi_chg / oi_src 透传进指标序列。
            # 旧版 calc_ind 只输出技术指标，导致 judge 里 cur.get("oi_chg")
            # 恒为 None → 象限、BLOCK、WAIT 整块失效。
            if b.get("oi") is not None:
                b["oi_chg"] = None
            out.append(b)
        except (TypeError, ValueError):
            continue
    for _i in range(1, len(out)):
        if out[_i].get("oi") and out[_i - 1].get("oi"):
            try:
                out[_i]["oi_chg"] = (out[_i]["oi"] / out[_i - 1]["oi"] - 1.0) * 100.0
            except (TypeError, ValueError, ZeroDivisionError):
                pass
    if not out:
        return None
    if legacy:
        # 旧调用约定：只返回 list（来源用 oi_source_of 取不到，故挂模块 last）
        global _LAST_SRC
        _LAST_SRC = oi_src
        return out
    # v1.0.1：返回 (bars, oi_src) 元组。list 无法安全挂属性（切片即丢 id），
    #         故显式返回；旧调用处用 _unwrap 兼容。
    return out, oi_src


def _unwrap(bars):
    """归一化成 (bars_list, oi_src)。兼容 (list,src) 元组 / 裸 list / dict"""
    if isinstance(bars, tuple) and len(bars) == 2 and isinstance(bars[0], list):
        return bars[0], (bars[1] or OI_SRC_NONE)
    if isinstance(bars, dict):
        return bars.get("out") or [], bars.get("oi_src") or OI_SRC_NONE
    return (bars or []), OI_SRC_NONE


def load_bars_compat(path):
    """测试/旧代码兼容：始终返回裸 list（来源见 _LAST_SRC）"""
    r = load_bars(path, legacy=True)
    return r


def oi_source_of(bars):
    """读取 load_bars 标记的持仓来源；无法判定时保守返回 无持仓数据"""
    _b, src = _unwrap(bars)
    return src or OI_SRC_NONE


def oi_trend(bars, win=3, pct=6.0, roll_pct=None):
    """三日累计仓变趋势：增仓 / 减仓 / 震荡无趋势

    单日仓变方向噪声极大（实测三天内翻两次向），故用累计口径：
     累计 > +pct  → up    （真·空头新增）
     累计 < -pct  → down  （空头止盈/多头撤退）
     其余         → flat  （震荡，只 WAIT 不 VETO）

    v1.0.2：窗口内若存在「换月跳变日」（单日 |Δoi| > roll_pct），该日不参与
    累计，累计基准取跳变前最后一个正常日的 oi。整段全被判为换月时返回 na。
    """
    if not bars:
        return "na", 0.0, 0
    ois = [(b.get("oi"), b.get("close")) for b in bars if b.get("oi")]
    if len(ois) < 2:
        return "na", 0.0, len(ois)
    win = max(1, int(win))
    seg = ois[-(win + 1):]
    if roll_pct is None:
        roll_pct = TH["oi_roll_pct"]
    # 剔除换月跳变日（首日无前值，无法判定，默认保留）
    clean = [seg[0]]
    for i in range(1, len(seg)):
        prev, cur = seg[i - 1][0], seg[i][0]
        if prev and cur and abs(cur / prev - 1) * 100.0 > roll_pct:
            continue
        clean.append(seg[i])
    if len(clean) < 2:
        return "na", 0.0, len(seg)
    first, last = clean[0][0], clean[-1][0]
    if not first or not last:
        return "na", 0.0, len(seg)
    cum = (last / first - 1) * 100.0
    if cum > pct:
        d = "up"
    elif cum < -pct:
        d = "down"
    else:
        d = "flat"
    return d, cum, len(clean)


def detect_rolls(bars, win=None, pct=None):
    """扫描换月跳变日，返回 [(date, prev_oi, cur_oi, pct)]，供展示与审计"""
    if win is None:
        win = TH["oi_roll_scan"]
    if pct is None:
        pct = TH["oi_roll_pct"]
    seq = [b for b in bars if b.get("oi")]
    out = []
    for i in range(max(1, len(seq) - win), len(seq)):
        prev, cur = seq[i - 1].get("oi"), seq[i].get("oi")
        if prev and cur and abs(cur / prev - 1) * 100.0 > pct:
            out.append((seq[i].get("date"), prev, cur,
                        round((cur / prev - 1) * 100.0, 2)))
    return out


def oi_quadrant(bars):
    """单日量仓四象限（换月跳变日不判，返回 None 以免假信号）"""
    seq = [b for b in bars if b.get("oi")]
    if len(seq) < 2:
        return None
    # load_bars 返回升序（旧→新）：末两根才是 昨日/今日
    if seq[-1].get("date", "") >= seq[0].get("date", ""):
        p, c = seq[-2], seq[-1]
    else:
        p, c = seq[1], seq[0]
    if not p.get("oi") or not c.get("oi"):
        return None
    chg = (c["oi"] / p["oi"] - 1) * 100.0
    if abs(chg) > TH["oi_roll_pct"]:
        return "换月跳变"
    px_dn = c["close"] < p["close"]
    if px_dn and chg > TH["oi_up"]:
        return "价跌仓增"
    if px_dn and chg < TH["oi_down"]:
        return "价跌仓减"
    if not px_dn and chg > TH["oi_up"]:
        return "价涨仓增"
    if not px_dn and chg < TH["oi_down"]:
        return "价涨仓减"
    return "价量平淡"


def load_receipt(symbol, base=None):
    """若存在 data/fund/receipt_hist/ 仓单序列，返回 {date: (vol, chg)}"""
    base = base or os.path.join(HERE, "data", "fund", "receipt_hist")
    if not os.path.isdir(base):
        return {}
    out = {}
    try:
        for fn in sorted(os.listdir(base)):
            if not fn.endswith(".json") or fn.startswith("manifest"):
                continue
            p = os.path.join(base, fn)
            try:
                d = json.load(open(p, "r", encoding="utf-8"))
            except Exception:
                continue
            rows = d.get("rows") or d.get("symbols") or {}
            if isinstance(rows, dict):
                rows = rows.get(symbol) or {}
            td = d.get("trade_date") or fn[:8]
            if isinstance(rows, dict) and rows:
                v = rows.get("total") or rows.get("volume")
                if v is not None:
                    out[td] = float(v)
    except Exception:
        return {}
    return out


# ============ demo ============
def demo_bars(n=80, seed=7):
    """合成一段下跌 + 超卖 + 初步止跌的序列，用于自检渲染"""
    import random
    random.seed(seed)
    bars = []
    p = 125000.0
    d0 = date(2026, 8, 1)
    for i in range(n):
        # 前 50 天单边下跌，后段放缓
        drift = -900 if i < 50 else -120
        o = p
        c = o + drift + random.uniform(-400, 400)
        h = max(o, c) + random.uniform(100, 500)
        l = min(o, c) - random.uniform(100, 600)
        vol = random.uniform(80000, 140000) * (1.3 if i < 45 else 0.75)
        oi = 100000 + (i * 900 if i < 50 else 45000 - (i - 50) * 700)
        bars.append({"date": (d0 + timedelta(days=i)).isoformat(),
                     "open": o, "high": h, "low": l, "close": c,
                     "volume": vol, "oi": oi})
        p = c
    return bars


def main(argv=None):
    ap = argparse.ArgumentParser(prog="bottom_watch",
                                 description="L1/L2/L3 探底企稳分级观察器（只读/不进评级）")
    ap.add_argument("--symbol", default="NI")
    ap.add_argument("--bars", help="日线 csv/json（date,open,high,low,close,volume,oi）")
    ap.add_argument("--demo", action="store_true", help="用合成数据自检")
    ap.add_argument("--save", action="store_true", help="写 data/bottom_watch/")
    ap.add_argument("--days", type=int, default=100, help="展示用最近 N 根")
    a = ap.parse_args(argv)

    if a.demo:
        bars = demo_bars()
        src = "合成数据（--demo 自检）"
    else:
        if not a.bars:
            print("需要 --bars <日线csv/json>；或先跑 --demo 自检")
            return 2
        raw_bars = load_bars(a.bars)
        if not raw_bars:
            print(f"日线读不到或字段不足：{a.bars}")
            return 2
        raw_bars, oi_src = _unwrap(raw_bars)
        bars = raw_bars
        src = a.bars
    bars = bars[-max(a.days, 30):]
    ind = calc_ind(bars)
    res = judge(ind)
    # v1.0.1：把持仓来源与三日趋势挂进 res，供 level_of / render 使用
    if not a.demo:
        res["oi_src"] = oi_src
        ind = calc_ind(raw_bars, oi_src)
    else:
        res["oi_src"] = OI_SRC_REAL
    _t, _c, _n = oi_trend(bars, TH["oi_trend_win"], TH["oi_trend_pct"])
    res["oi_trend"] = (_t, _c, _n)
    # v1.0.2：换月审计信息（窗口内剔除项 + 今日是否跳变日）
    try:
        _rolls = detect_rolls(bars, TH["oi_roll_scan"], TH["oi_roll_pct"])
        _win_dates = {b.get("date") for b in (bars if isinstance(bars, list) else (bars[0] if isinstance(bars, tuple) else bars))[-4:]}
        res["rolls_in_win"] = [r for r in _rolls if r[0] in _win_dates]
        res["roll_today"] = bool(_rolls and _rolls[-1][0] in _win_dates and abs(_rolls[-1][3]) > TH["oi_roll_pct"])
    except Exception:
        res["rolls_in_win"] = []; res["roll_today"] = False
    txt = render(a.symbol, ind, res, len(bars))
    print(txt)
    print(f"  数据源 {src}")
    if a.save:
        os.makedirs(OUT_DIR, exist_ok=True)
        fn = os.path.join(OUT_DIR, f"bottom_watch_{a.symbol}.md")
        with open(fn, "w", encoding="utf-8") as f:
            f.write(txt + f"\n  数据源 {src}\n")
        jf = os.path.join(OUT_DIR, f"bottom_watch_{a.symbol}.json")
        with open(jf, "w", encoding="utf-8") as f:
            json.dump({"symbol": a.symbol, "version": VERSION,
                       "level": level_of(res), "result": res,
                       "current": {k: v for k, v in ind[-1].items()
                                   if not k.startswith("_")},
                       "bars_used": len(bars), "source": src},
                      f, ensure_ascii=False, indent=2, default=str)
        print(f"  已保存 → {fn}")
        print(f"  已保存 → {jf}")
    print("  ⚠ 不产买卖信号、不进评级；只展示、不调权重")
    return 0


if __name__ == "__main__":
    sys.exit(main())
