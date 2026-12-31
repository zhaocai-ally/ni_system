# -*- coding: utf-8 -*-
"""
沪镍交易风控系统 —— 核心引擎
品种参数 / 仓位计算 / 交易计划 / 熔断判定 / 交易日志
"""
import json, os
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
TRADES_FILE = os.path.join(DATA_DIR, "trades.json")

# ---------------------------------------------------------------- 品种参数
# px: 参考价(2026-09-18)  mult: 吨/手  limit: 涨跌停  exch: 交易所一般持仓保证金
# firm_add: 期货公司加收  tick: 最小变动  atr: ATR估算  max_qty: 按当前账户动态计算的手数硬上限
# 全品种规格来自 universe.py（46 商品 + 7 金融）
# px: 参考价  mult: 合约乘数  limit: 涨跌停  exch: 交易所保证金  tick: 最小变动
# margin_rate: 公司实收（交易所 + 加收）  atr: ATR  max_qty: 手数硬上限（动态）
import universe as U

DEFAULT_EQUITY = 100000.0
MAX_NOTIONAL_X = 2.0   # 单品种名义敞口上限（倍）
FEE_RATE = 0.0001        # 单边手续费率（成交金额），按期货公司实际标准调整
FIRM_ADD = 0.03          # 期货公司在交易所基础上加收的保证金（默认 +3%）
# 个别品种公司加收高于默认，按实测覆盖（未列出的品种仍用 FIRM_ADD）
# ⚠ NI：实测 NI2612 每手保证金 24,406 元 / 名义 122,030 = 20% = 交易所 12% + 8%
#   原按默认 +3% 只算 15%，会低估占用、高估可开手数、低估追保风险。
FIRM_ADD_BY_SYM = {
    "NI": 0.08,
}

# ---------------------------------------------------------------- 手续费
# ⚠ 国内期货手续费有两种收取方式：按成交金额比例、按手固定金额（元/手）。
#   本系统原模型只有比例制（FEE_RATE），对固定制品种会严重高估成本。
#
#   实测依据（国泰君安 2026-09-29 结算单，权威凭证）：
#     NI2612 卖开 @123,610 手续费 3.3 元
#     NI2612 买平 @123,300 手续费 3.3 元
#   两笔成交价不同却收同样的 3.3 元 → 确认为【元/手固定制】，非比例制。
#   上期所官网收费标准（2025-05-07 更新）"镍 3元/手"与实测吻合
#   （交易所 3 元 + 公司加收 0.3 元 = 3.3 元）。
#
#   原按 FEE_RATE=0.0001 计算：123,610 × 0.0001 = 12.36 元/手 → 高估 3.74 倍。
#   未实测的品种仍回退比例制（不准，但比拍脑袋强），拿到结算单后补进本表。
FEE_PER_LOT_BY_SYM = {
    "NI": 3.3,      # 结算单实测（2026-09-29）：开/平各 3.3 元/手
}

# 结算单原始依据（用于反推平今倍数，避免凭示例值瞎填）
# 每条记录一次"开+平"的完整往返，含成交价与是否当日开平。
# 若 close_fee == open_fee 且 same_day=True，则该品种平今倍数 = 1
# （平今没有加收），任何大于 1 的校准值都与结算单矛盾。
FEE_LOT_EVIDENCE = {
    "NI": {
        "src": "国泰君安结算单 2026-09-29",
        "contract": "NI2612",
        "entry": 123610.0, "exit": 123300.0,
        "open_fee": 3.3, "close_fee": 3.3,
        "same_day": True,
        "note": "卖开 @123,610 收 3.3；买平 @123,300 收 3.3（同日）",
    },
}


def implied_close_today_mult(sym):
    """由结算单证据反推的平今倍数；无证据返回 None。

    依据：平仓段手续费 ÷ 开仓段手续费（仅当该笔为当日开平时有效）。
    """
    ev = FEE_LOT_EVIDENCE.get(str(sym or "").upper())
    if not ev:
        return None
    if not ev.get("same_day"):
        return None
    try:
        o = float(ev.get("open_fee") or 0)
        c = float(ev.get("close_fee") or 0)
    except (TypeError, ValueError):
        return None
    if o <= 0:
        return None
    return c / o


# 中金所（金融期货）品种代码。fit / scan 等"能不能做"的判断必须把这类剔除：
# 国债 TS 1 手保证金占账户 70%，止损却很小，只看止损会误判成"可做"。
CFFEX_SYMBOLS = {"IF", "IH", "IC", "IM", "T", "TF", "TS", "TL"}


def is_futures_symbol(sym):
    """
    是否属于中金所金融期货（股指/国债）。

    统一放这里，供 fit / scan / 纪律闸门共用——之前 fit 没剔除而 scan 剔除了，
    两个命令对同一品种给出相反结论。
    """
    s = str(sym or "").upper()
    if s in CFFEX_SYMBOLS:
        return True
    b = _contract_base(s)
    return bool(b and b in CFFEX_SYMBOLS)


def fee_per_lot_for(sym):
    """元/手固定费率；未实测的品种返回 None（回退比例制）"""
    s = str(sym or "").upper()
    if s in FEE_PER_LOT_BY_SYM:
        return FEE_PER_LOT_BY_SYM[s]
    # 具体合约 NI2612 → 品种 NI
    b = _contract_base(s)
    if b and b in FEE_PER_LOT_BY_SYM:
        return FEE_PER_LOT_BY_SYM[b]
    return None


def fee_per_side(sp, px, qty=1):
    """单边手续费（元）。固定制优先，否则按成交金额比例。"""
    q = abs(qty) or 1
    # spec() 用 "code" 存品种代码（不是 "symbol"），两者都认
    _s = sp if not isinstance(sp, dict) else (sp.get("symbol") or sp.get("code") or "")
    per_lot = fee_per_lot_for(_s)
    if per_lot is not None:
        return per_lot * q
    return float(px or 0) * sp["mult"] * q * FEE_RATE


def fee_mode(sym):
    """返回 'lot'（固定元/手）或 'rate'（比例制）"""
    return "lot" if fee_per_lot_for(sym) is not None else "rate"


def firm_add_for(sym, firm_add=None):
    """公司加收：显式指定 > 品种覆盖表 > 全局默认"""
    if firm_add is not None:
        return firm_add
    return FIRM_ADD_BY_SYM.get(str(sym).upper(), FIRM_ADD)


# 价格新鲜度阈值（按【分钟】判，不再按自然日）
# ⚠ 曾按"同一自然日"判新鲜：缓存价停在 12:26，到 21:39 夜盘已开盘，
#   仍自称"实时缓存价"——标签在骗人。价格新旧必须按分钟算，
#   跨了几个小时就不能再叫实时。
PX_RT_MAX_MIN = 5        # ≤5 分钟才算实时价
PX_CACHE_MAX_H = 24      # 缓存价最多认 24 小时，再旧就降级到日线收盘


def px_of(sym, override=None):
    """
    统一取价入口，返回 (px, src)。

    优先级：显式 override > 实时/缓存价 > 本地日线收盘 > 静态参考价。

    缓存价新鲜度按分钟分三档（标签直接写出滞后时长，不冒充实时）：
      ≤5 分钟          → 实时价 {时间}
      5 分钟 ~ 24 小时 → 缓存价（滞后 Xh Ym）{时间}
      >24 小时 / 无时间戳 / 未来时间戳 → 降级到日线收盘（日期明确）

    ⚠ 为什么要有统一入口：compare / spread / plan / card 各写各的取价，
      不联网时全部落到写死的静态价（沪镍 123,460），而本地日线真实收盘是
      117,330 —— 差 5.2%。结果同一件事给出三个保证金数字：
      24,692（compare）/ 23,498（card 用实时价）/ 23,466（真实收盘）。
      更糟的是 cmd_compare 的"日线收盘 X"标签单独从 last_bar_date 取日期，
      给静态价贴了个真实日期，比不标更误导。
      现在价格与日期必须同源返回，取不到就老实标"静态参考价"。
    """
    if override:
        try:
            v = float(override)
            if v > 0:
                return v, "指定价"
        except Exception:
            pass
    try:
        import market as _M
        import datetime as _dt
        c = _M.cached_price(sym)
        if c and c.get("px"):
            # ⚠ 缓存价带 time 字段但原先没人看，且按"自然日"判新鲜：
            #   ① 缓存停在上周五，周一开盘前取价仍自称实时；
            #   ② 12:26 的缓存价用到 21:39（夜盘已开）照样标"实时缓存价"。
            #   现在按分钟判，并把滞后时长直接写进标签，不许再冒充实时。
            _t = str(c.get("time") or "")[:16]
            _label = None
            if _t:
                try:
                    _d = _dt.datetime.strptime(_t, "%Y-%m-%d %H:%M")
                    _sec = (_dt.datetime.now() - _d).total_seconds()
                    if _sec < 0:
                        _label = None          # 未来时间戳（缓存写坏），不用
                    elif _sec <= PX_RT_MAX_MIN * 60:
                        _label = f"实时价 {_t}"
                    elif _sec <= PX_CACHE_MAX_H * 3600:
                        _m = int(_sec // 60)
                        _h, _mm = divmod(_m, 60)
                        _lag = (f"{_h}h{_mm}m" if _h else f"{_mm}m")
                        _label = f"缓存价（滞后 {_lag}）{_t}"
                except Exception:
                    _label = None
            if _label:
                try:
                    return float(c["px"]), _label
                except (TypeError, ValueError):
                    pass
    except Exception:
        pass
    try:
        import history as _H
        px, d = _H.last_close(sym)
        if px and px > 0:
            return px, (f"日线收盘 {d}" if d else "日线收盘")
    except Exception:
        pass
    try:
        sp = spec(sym)
        v = float(sp.get("px") or 0)
        if v > 0:
            return v, "静态参考价（未刷新）"
    except Exception:
        pass
    return 0.0, "无价格"
CLOSE_TODAY_MULT = 1.0   # 平今仓手续费倍数默认值，见 CLOSE_TODAY

# 平今仓手续费倍数（相对开仓/隔夜平仓费率）
# ⚠ 重要说明：国内交易所对平今仓的收费规则频繁调整，且各家期货公司还会加收，
#   本表只填【公认的定性事实】，未提供确切倍数的品种一律保守取 1.0（不加收）。
#   实盘前务必用 config --close-today SYM 倍数 按期货公司实际标准校准。
#
# 已填：中金所股指期货 —— 平今仓手续费显著高于开仓，这是长期存在的公开规则，
#       对日内策略影响巨大（一次日内往返的成本可达隔夜的十余倍）。
CLOSE_TODAY = {
    # 中金所股指：平今加收（公开规则，长期执行）
    "IF": 15.0, "IH": 15.0, "IC": 15.0, "IM": 15.0,
}
# 国债期货平今一般不额外加收，保持默认 1.0


def close_today_for(sym, close_today=None):
    """平今倍数优先级：显式指定 > 用户校准表(config.json) > 内置表 > 默认 1.0

    ⚠ 用户校准优先于内置表：各家期货公司加收标准不同且频繁调整，
      只有用户按自己期货公司实际标准填的数才作数。
    """
    if close_today is not None:
        return float(close_today)
    s = str(sym or "").upper()
    try:
        _ov = (load_config().get("close_today_by_sym") or {})
        for k, v in _ov.items():
            if str(k).upper() == s:
                return float(v)
    except Exception:
        pass
    return float(CLOSE_TODAY.get(str(sym).upper(), CLOSE_TODAY.get(sym, 1.0)))


def margin_rate(sym, firm_add=None):
    """公司实收保证金率 = 交易所 + 加收"""
    return U.ALL[sym]["exch_margin"] + firm_add_for(sym, firm_add)


def real_atr(sym, px, style=None):
    """
    ATR 取值优先级：手动设定 → 真实历史库(Wilder ATR14) → atr_pct 估算
    ⚠ 实测：真实 ATR 比 atr_pct 估算平均高 44%，个别品种高 3 倍以上。
      用估算值会导致止损偏窄、频繁被扫。
    """
    try:
        import market
        a, src, n = market.get_atr(sym, style=style, price=px)
        if a > 0:
            return a
    except Exception:
        pass
    v = U.ALL.get(sym, {})
    return px * v.get("atr_pct", 0.01)


def build_spec(sym, px=None, firm_add=None, fee_rate=None, style=None,
               close_today=None):
    """构造品种完整交易规格"""
    v = U.ALL[sym]
    px = float(px or 0.0)
    sp = dict(code=sym, name=v["name"], exch=v["exch"], mult=v["mult"],
              unit=v["unit"], tick=v["tick"], limit=v["limit"],
              firm_add=firm_add_for(sym, firm_add),
              margin_rate=margin_rate(sym, firm_add),
              atr_pct=v["atr_pct"], sector=v["sector"], px=px,
              fee_rate=(fee_rate if fee_rate is not None else FEE_RATE),
              close_today=close_today_for(sym, close_today),
              atr=real_atr(sym, px, style) if px else 0.0,
              note=f"{v['mult']}{v['unit']}/手 · 停板{v['limit']*100:.0f}% · {v['exch']}")
    sp["max_qty"] = dyn_max_qty(sp)
    return sp


def dyn_max_qty(sp, equity=None):
    """
    手数硬上限 = min(保证金约束, 名义敞口约束)
      1) 单品种保证金占用 ≤ 账户 30%
      2) 单品种名义敞口 ≤ 账户 2 倍（与 screener 口径一致）

    ⚠ equity 曾硬编码为 DEFAULT_EQUITY（10万）。账户调到 100 万后，
      card / wizard 等经 spec() 拿到的硬上限仍是按 10 万算的
      （NI 实测：100 万应为 15 手，卡片却显示 1 手），
      导致卡片给出的手数严重偏小。改为按实际权益计算，
      不传时回退默认值以保持旧调用兼容。
    """
    eq = equity if equity and equity > 0 else DEFAULT_EQUITY
    px = sp.get("px") or 0
    m = sp.get("mult") or 1
    mg = px * m * (sp.get("margin_rate") or 0.15)
    notional = px * m
    if px <= 0 or mg <= 0 or notional <= 0:
        return 1
    return max(1, min(int(eq * 0.30 / mg), int(eq * MAX_NOTIONAL_X / notional)))


# 默认交易品种：沪镍、不锈钢
DEFAULT_PRICES = {"NI": 124000.0, "SS": 13565.0}
SPECS = {}
for _s, _p in DEFAULT_PRICES.items():
    _sp = build_spec(_s, _p)
    _sp["atr"] = 1400.0 if _s == "NI" else 110.0
    # ⚠ 不要在这里硬编码 max_qty —— 曾用 2，账户放大后成为假瓶颈
    #   实测：权益 100 万时 NI 动态上限 16 手、SS 29 手，硬编码仍卡在 2 手。
    #   而且 style=None 的调用路径会直接读 SPECS 缓存，绕过 dyn_max_qty，
    #   导致"账户变大了但手数上限不变"。统一交给 dyn_max_qty 计算。
    _sp["max_qty"] = dyn_max_qty(_sp)
    _sp["note"] = ("停板10%、不可分割（1手最小单位）" if _s == "NI"
                   else "停板6%、5吨/手，可分2批，与镍高度联动")
    SPECS[_s] = _sp


def refresh_specs_price():
    """
    ⚠ DEFAULT_PRICES 是静态表（沪镍写死 124,000），实测与实时价差约 7%
      （实时约 115,600），据此算出的名义价值、保证金、停板损失全部失真。
      本地日线已增量更新时，用其最后一根收盘价覆盖，让 compare / option /
      contract-cmp / spread 等命令同源。U.REF_PRICE 已由 universe 用日线刷新。
    """
    n = 0
    for sym, sp in SPECS.items():
        try:
            p = U.REF_PRICE.get(sym)
            # ⚠ U.REF_PRICE 来自 instruments.json（停更在 09-19），若 universe
            #   的 _refresh_ref_price 没跑成（加载顺序、路径差异），这里会拿到
            #   静态旧价，等于比不刷新更糟。故自行再读一次本地日线兜底。
            if (not p or p <= 0) and U is not None:
                try:
                    p = U._last_close_from_history(sym)
                except Exception:
                    p = None
            if not p or p <= 0:
                continue
            if abs(float(p) - float(sp.get("px") or 0)) <= 1e-9:
                continue
            sp["px"] = float(p)
            try:
                a = real_atr(sym, float(p), None)
                if a and a > 0:
                    sp["atr"] = a
            except Exception:
                pass
            n += 1
        except Exception:
            continue
    return n


refresh_specs_price()


def _contract_base(sym):
    """
    从合约代码提取品种代码：NI2612 → NI，沪镍2612 → NI，ni-2612 → NI。
    供 spec() 归一化用；解析失败返回 None（调用方照常报错）。
    ⚠ 不能用 re 简单截字母 —— 中文名（沪镍）需要查表，交给 contract 模块。
    """
    if not sym:
        return None
    s = str(sym).strip().upper()
    if s in U.ALL:
        return s
    try:
        import contract as C
        p = C.parse_code(sym)
        if p and p.get("ok") and p.get("base"):
            return p["base"].upper()
    except Exception:
        pass
    # 兜底：形如 NI2612 / NI-2612，取前导字母
    import re as _re
    m = _re.match(r"^([A-Z]{1,2})", s)
    return m.group(1) if m else None


def spec(sym, px=None, style=None):
    """取规格；非默认品种按价格动态构造（优先实时价）"""
    if sym not in U.ALL:
        # ⚠ 跨模块不一致：plan / open / contract / pg 都支持具体合约
        #   （NI2612），但 levels / kelly / breakeven 走 spec() 直接
        #   KeyError: 未知品种。在 spec 这一层统一归一化，全局受益。
        _base = _contract_base(sym)
        if _base and _base in U.ALL:
            sym = _base
        else:
            raise KeyError(f"未知品种 {sym}")
    # 有 style 时必须按周期取 ATR，不能复用缓存
    if style is None and sym in SPECS and (px is None or px <= 0):
        return SPECS[sym]
    if style is None and sym in SPECS and px and abs(SPECS[sym]["px"] - px) < 1e-6:
        return SPECS[sym]
    return build_spec(sym, px, style=style)

# 交易风格：止损 = atr × stop_mult；目标 = 止损 × rr
STYLES = {
    "intraday": dict(name="日内",  stop_mult=1.0, rr=2.0, max_risk=0.02, hold_days=0),
    "swing":    dict(name="波段",  stop_mult=1.8, rr=2.0, max_risk=0.03, hold_days=10),
    # ⚠ trend 曾缺失 —— 但 history / contract / market 三个模块都为它做了
    #   「日线 ATR × √5 ≈ 周度尺度」的折算，文档与 Android 端也都有"趋势"选项，
    #   唯独引擎风格表漏了，导致 plan --style trend 直接 KeyError 崩溃。
    #   ATR 折算已在别处完成，这里只给止损倍数与风险预算。
    "trend":    dict(name="趋势",  stop_mult=3.0, rr=3.0, max_risk=0.04, hold_days=40),
}

# 账户默认
DEFAULT_EQUITY = 100000.0

# 熔断阈值
CIRCUIT = dict(consec_loss=2, day_loss=0.03, week_dd=0.05, month_dd=0.10, violations=2)


# ================================================================ 动态保证金
# ⚠ 保证金不是常数。以下三类情形会临时上调，且都是「在最需要钱的时候要钱」：
#   ① 节前提保：长假前期货公司普遍上调（应对应休市期间的外盘风险）
#   ② 临近交割提保：进入交割月前一个月/交割月，交易所逐档提高
#   ③ 连续单边市提保：出现连续停板时交易所大幅提高（如 2021 动力煤提至 30%）
# 本表为规则化估算，实盘必须以期货公司与交易所当日公告为准。
MARGIN_RULES = [
    # (判定函数占位名, 倍数, 说明)
    dict(kind="holiday", mult=1.5, desc="节前提保（长假前 3 个交易日内）"),
    dict(kind="delivery", mult=1.5, desc="临近交割提保（最后交易日前 15 日内）"),
    dict(kind="limit_up", mult=3.0, desc="连续单边市提保（交易所临时上调，可达 30%）"),
]

# 提保日（与 CALENDAR 关联：这些日期期货公司通常上调保证金）
MARGIN_HIKE_DATES = {
    "2026-09-28": "节前提保日（中秋/国庆前）",
    "2026-09-29": "节前提保日",
    "2026-09-30": "节前提保日",
}


def margin_regime(sym, on_date=None, contract=None):
    """
    返回该品种在指定日期的保证金情景。
    ⚠ 这是规则化估算，不是实时数据 —— 实盘前必须核对公告。
    """
    from datetime import date, timedelta
    today = on_date or date.today()
    base_exch = U.ALL[sym]["exch_margin"]
    base_firm = margin_rate(sym)
    items = []

    # ① 节前提保：仅【长假】前提保，周末不提保（否则几乎每天都会告警）
    #    判据：该休市日所属假期连续天数 ≥ 3
    def holiday_len(dd):
        n = 1
        k = dd
        while True:
            k2 = k + timedelta(days=1)
            if any(x[0] == k2.isoformat() for x in CALENDAR):
                n += 1
                k = k2
            else:
                break
        return n

    for d, desc in CALENDAR:
        try:
            dd = date.fromisoformat(d)
        except (ValueError, TypeError):
            continue
        delta = (dd - today).days
        if "休市" not in desc or not (0 <= delta <= 3):
            continue
        hl = holiday_len(dd)
        if hl >= 3:
            items.append(dict(kind="holiday", mult=1.5,
                              note=f"{d} 起连续休市 {hl} 天（还剩 {delta} 天）"
                                   f"→ 期货公司通常提前提保"))
            break
    ds = MARGIN_HIKE_DATES.get(today.isoformat())
    if ds:
        items.append(dict(kind="holiday", mult=1.5, note=f"今日：{ds}"))

    # ② 临近交割提保
    if contract:
        try:
            import history as H
            exp = H.expiry_date(sym, contract[len(sym):])
            if exp:
                ed = date.fromisoformat(exp)
                left = (ed - today).days
                if left <= 15:
                    items.append(dict(kind="delivery", mult=1.5,
                                      note=f"{contract} 最后交易日 {exp}（剩 {left} 天）"
                                           f"→ 交易所逐档提保"))
        except Exception:
            pass

    mult = max([i["mult"] for i in items], default=1.0)
    return dict(symbol=sym, base_exch=base_exch, base_firm=base_firm,
                mult=mult, effective=base_firm * mult,
                items=items,
                note=("当前为常规保证金；"
                      if mult == 1.0 else
                      f"⚠ 存在提保情形，保证金可能为基础值的 {mult:.1f} 倍 "
                      f"（{base_firm*100:.0f}% → {base_firm*mult*100:.0f}%）"))


def margin_cushion_check(sym, qty, px, equity=None, on_date=None, contract=None):
    """
    检查在提保情景下账户是否还有缓冲。
    这是「节前该不该持仓」的核心判断：
      提保后占用 = 名义 × 提保后费率
      若占用 + 已用 > 权益 × 50% → 缓冲不足
    """
    eq = equity or DEFAULT_EQUITY
    sp = spec(sym, px)
    reg = margin_regime(sym, on_date, contract)
    notional = px * sp["mult"] * qty
    normal_m = notional * reg["base_firm"]
    hiked_m = notional * reg["effective"]
    extra = hiked_m - normal_m
    return dict(symbol=sym, qty=qty, notional=notional,
                normal_margin=normal_m, hiked_margin=hiked_m,
                extra_cash=extra,
                equity_pct=hiked_m / eq,
                cushion_left=(eq - hiked_m) / eq,
                regime=reg,
                ok=(hiked_m / eq) <= 0.5,
                note=(f"提保后占用 {hiked_m:,.0f} 元 = 账户 {hiked_m/eq*100:.1f}%，"
                      f"需额外准备 {extra:,.0f} 元；剩余缓冲 {(eq-hiked_m)/eq*100:.1f}%"))
def adaptive_circuit(sym, style="swing", px=None, equity=None, budget_dd=0.06):
    """
    熔断阈值自适应。

    ⚠ 为什么需要：固定「连亏 2 笔就停」对不同品种含义完全不同 ——
      沪镍 1 手 = 本金 1.24 倍，单笔风险 2%~3%，连亏 2 笔 ≈ 亏 5%；
      玉米 1 手 = 本金 0.22 倍，单笔风险 0.5%，连亏 2 笔只亏 1%。
      同样停手，前者合理、后者过于苛刻（会打断正常交易）。

    原则：**连亏 N 笔的累计亏损 ≈ 目标回撤预算**
      N = clamp(round(budget_dd / 单笔风险), 2, 6)
    """
    eq = equity or DEFAULT_EQUITY
    sp = spec(sym, px) if px else spec(sym)
    pxv = sp.get("px") or U.REF_PRICE.get(sym) or 0   # ★ 兜底参考价
    st = STYLES.get(style, STYLES["swing"])
    import market
    atr_v, _, _ = market.get_atr(sym, style=style, price=pxv)
    stop_w = atr_v * st["stop_mult"]
    risk_amt = stop_w * sp["mult"]
    risk_pct = risk_amt / eq if eq else 0
    # ★ 若最小 1 手的风险已超过预算 → 该品种不可用，不算连亏阈值
    infeasible = risk_pct > budget_dd
    if risk_pct <= 0:
        n = CIRCUIT["consec_loss"]
    else:
        n = int(round(budget_dd / risk_pct))
        n = max(2, min(6, n))
    # 颗粒度：1 手名义 / 账户 —— 用于判定这个品种是否"太粗"
    notional_x = pxv * sp["mult"] / eq
    if infeasible:
        note = (f"⚠ 最小 1 手的单笔风险已达 {risk_pct*100:.1f}%，"
                f"超过回撤预算 {budget_dd*100:.0f}% —— 该品种不适合这个账户规模，"
                f"不是纪律问题而是颗粒度问题")
    else:
        note = (f"单笔风险 {risk_pct*100:.2f}%，连亏 {n} 笔累计约亏 "
                f"{n*risk_pct*100:.1f}%（预算 {budget_dd*100:.0f}%）；"
                f"1 手名义 = 账户 {notional_x:.2f} 倍")
    return dict(consec_loss=n, day_loss=CIRCUIT["day_loss"],
                week_dd=CIRCUIT["week_dd"], month_dd=CIRCUIT["month_dd"],
                violations=CIRCUIT["violations"],
                risk_pct=risk_pct, notional_x=notional_x,
                budget_dd=budget_dd, infeasible=infeasible, note=note)

# 2026 休市与风险日（中秋 / 国庆）
# ---------------------------------------------------------------- 风险日历
# ⚠ 以前 CALENDAR 是硬编码常量，末条一过就永远返回空（"日历风险：无"是假象）。
#   现改为动态：优先读 data/calendar.json（可由 holiday.py 联网/本地重建），
#   文件缺失或损坏时回退下面的静态表。CALENDAR 语义不变，仍是【休市日】列表。
_STATIC_CALENDAR = [
    ("2026-09-20", "周末休市"),
    ("2026-09-24", "无夜盘交易（当晚外盘波动无法在国内对冲）"),
    ("2026-09-25", "中秋休市"),
    ("2026-09-26", "中秋休市"),
    ("2026-09-27", "中秋休市"),
    ("2026-09-28", "开市；期货公司通常上调保证金、取消优惠 → 提保日"),
    ("2026-09-30", "无夜盘交易"),
    ("2026-10-01", "国庆休市"),
    ("2026-10-02", "国庆休市"),
    ("2026-10-03", "国庆休市"),
    ("2026-10-04", "国庆休市"),
    ("2026-10-05", "国庆休市"),
    ("2026-10-06", "国庆休市"),
    ("2026-10-07", "国庆休市"),
    ("2026-10-08", "开市（大概率跳空）；NI2610 自然人持仓须归零"),
    ("2026-10-10", "周末休市"),
    ("2026-10-15", "NI2610 最后交易日"),
]

# CAL_EXTRA：期货特有的【交易日】风险事件（提保/无夜盘/节后跳空）。
# 必须与 CALENDAR 分开——它们是开市日，混进休市列表会让 margin_regime
# 的"连续休市天数"算错，进而把普通周末误判成长假提保。
CAL_EXTRA = []


def _load_calendar():
    """读 data/calendar.json → (休市日列表, 额外事件列表)

    休市日：weekend / holiday / manual
    额外事件：margin / nonight / gap（开市日，不进休市语义）
    """
    import json as _j
    path = os.path.join(DATA_DIR, "calendar.json")
    closed, extra = [], []
    try:
        with open(path, encoding="utf-8") as f:
            d = _j.load(f)
        try:
            import holiday as _H
            hol = {}
            for y in ((d.get("years")) or []):
                hol.update((_H.holidays_for(y)[0]) or {})
        except Exception:
            hol = {}
        for it in (d.get("holidays") or []):
            ds = it.get("date")
            ds2 = it.get("desc")
            if not ds or not ds2:
                continue
            try:
                import holiday as _H
                kind, is_closed = _H.classify(
                    ds, ds2, hol, it.get("kind"))
            except Exception:
                kind, is_closed = "manual", True
            if is_closed:
                closed.append((ds, ds2))
            else:
                extra.append((ds, kind, ds2))
    except Exception:
        pass
    if not closed:
        return list(_STATIC_CALENDAR), []
    closed.sort(key=lambda x: x[0])
    extra.sort(key=lambda x: x[0])
    return closed, extra


def reload_calendar():
    """重新加载日历（外部重建 calendar.json 后调用）"""
    global CALENDAR, CAL_EXTRA
    CALENDAR[:] = []
    CAL_EXTRA[:] = []
    c, e = _load_calendar()
    CALENDAR.extend(c)
    CAL_EXTRA.extend(e)
    return len(CALENDAR), len(CAL_EXTRA)


CALENDAR, CAL_EXTRA = _load_calendar()

# 交易时段（分钟，自 0:00 起算）
SESSIONS = [
    (21 * 60,      24 * 60,      "夜盘"),
    (0,            60,           "夜盘(跨午夜)"),
    (9 * 60,       10 * 60 + 15, "日盘①"),
    (10 * 60 + 30, 11 * 60 + 30, "日盘②"),
    (13 * 60 + 30, 15 * 60,      "日盘③"),
]
WINDOW_HINT = {
    "09:00-09:30": "只看不动：开盘30分钟假突破最多，不追跳空",
    "09:30-10:15": "第一交易窗口",
    "10:15-10:30": "小节休息，不可下单",
    "10:30-11:30": "第二交易窗口",
    "11:30-13:30": "午休",
    "13:30-14:00": "第三窗口：尾盘方向常在此确立",
    "14:30-14:50": "时间止损：浮亏或横盘即平",
    "14:50-15:00": "强制清仓，日内不留仓",
    "21:00-01:00": "夜盘：对应LME活跃时段，跳空大，建议不持有隔夜敞口",
}


# ---------------------------------------------------------------- 工具
def now():
    return datetime.now(CST)


# 补记成交时间时允许的写法。用户从券商 App 复制出来的时间格式五花八门，
# 写死 "%Y-%m-%d %H:%M" 会让 2026/10/09 23:15:49 这类直接报 ValueError。
_DT_FMTS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H",
            "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
            "%Y/%m/%d", "%Y%m%d %H%M", "%Y%m%d%H%M")


def norm_dt(s):
    """把任意常见写法归一成 'YYYY-MM-DD HH:MM'。

    返回 (字符串, datetime) ；无法解析或为空时返回 ('', None)。
    ⚠ 只做格式归一，【不】做未来时间校验 —— 那是调用方的事：
      补录历史成交必须拒绝未来时间，但导入结算单时若系统时钟落后
      于券商时间戳，硬拒会误伤。交给调用方按场景决定。
    """
    if s is None:
        return "", None
    t = str(s).strip()
    if not t:
        return "", None
    t = t.replace("T", " ")
    for f in _DT_FMTS:
        try:
            d = datetime.strptime(t, f)
            return d.strftime("%Y-%m-%d %H:%M"), d
        except ValueError:
            continue
    return "", None


def is_future_dt(s, ref=None):
    """判断补记时间是否在未来。无法解析时返回 False（不替调用方做主）。"""
    _, d = norm_dt(s)
    if d is None:
        return False
    return d > (ref or now().replace(tzinfo=None))


def firm_margin_rate(sp):
    if sp.get("margin_rate") is not None:
        return sp["margin_rate"]
    return sp["exch"] + firm_add_for(sp.get("code"), sp.get("firm_add"))


def margin(sp, px, qty):
    """期货公司实收保证金"""
    return px * sp["mult"] * qty * firm_margin_rate(sp)


def margin_call_drop(equity, sp, px, qty):
    """触发追保所需的价格反向跌幅；返回 None 表示保证金不足无法开仓"""
    m = sp["mult"]
    if px <= 0 or qty <= 0 or m <= 0:
        return None
    if margin(sp, px, qty) > equity:
        return None
    p_trig = (qty * m * px - equity) / (qty * m * (1 - firm_margin_rate(sp)))
    return max(0.0, (px - p_trig) / px)


def pnl(sp, side, entry, exit_px, qty, fee=True):
    m = sp["mult"]
    gross = (exit_px - entry) * m * qty if side == "long" else (entry - exit_px) * m * qty
    cost = 0.0
    if fee:
        # 固定制（元/手）优先；未实测品种回退比例制
        cost = fee_per_side(sp, entry, qty) + fee_per_side(sp, exit_px, qty)
    return gross - cost


# ---------------------------------------------------------------- 交易计划
def build_plan(symbol, style, side, entry=None, atr=None, equity=DEFAULT_EQUITY,
               risk=None, qty=None, rr=None, firm_add=None):
    symbol = symbol.upper()
    if symbol not in U.ALL:
        # ⚠ 与 spec() 同样的跨模块不一致：plan / open / contract 都支持
        #   具体合约（NI2612），但 card / wizard 走 build_plan 直接失败。
        #   这里归一化到品种；ATR 的流动性放宽由命令行层传入（见 cmd_card）。
        _b = _contract_base(symbol)
        if not _b or _b not in U.ALL:
            return dict(ok=False, msg=f"未知品种 {symbol}")
        symbol = _b
    # 入场价无效时回退到参考价，避免后续除零
    if not entry or entry <= 0:
        entry = U.REF_PRICE.get(symbol) or 0
    sp = spec(symbol, entry, style=style)
    if firm_add is not None:
        sp = build_spec(symbol, sp["px"] or entry, firm_add=firm_add, style=style)
    if entry:
        sp = dict(sp, px=entry)
    # ⚠ spec() 内部只能用 DEFAULT_EQUITY 算硬上限。账户调到 100 万后，
    #   这里不按实际权益重算，卡片/向导就会给出按 10 万算的假瓶颈
    #   （NI 实测 1 手 vs 真实 15 手），手数被平白砍掉一个数量级。
    sp = dict(sp, max_qty=dyn_max_qty(sp, equity))
    st = STYLES[style]
    entry = float(entry if entry else (sp["px"] or 0))
    atr = float(atr if atr is not None else sp["atr"])
    risk = float(risk if risk is not None else st["max_risk"])
    rr = float(rr if rr is not None else st["rr"])
    m = sp["mult"]

    stop_w = atr * st["stop_mult"]
    # ⚠ 手数由【风格建议预算】倒推，但硬阻断必须用【纪律线 loss_cap】判定。
    #   之前两者混为一谈：card 报"601 > 上限 590（2%）"判死刑，
    #   而 590 只是风格建议值，纪律线（你 26 笔实盘反推）是 1000，601 其实合规。
    #   结果同一账户出现 590 / 886 / 1000 三套口径，fit 与 scan 结论互相打架。
    try:
        _cfg = load_config() or {}
    except Exception:
        _cfg = {}
    loss_cap = float(_cfg.get("loss_cap") or 1000.0)
    style_budget = equity * risk
    soft = []
    # 手数：由风险预算倒推；若用户指定 qty 则以 qty 为准
    if qty is None:
        qty = int(equity * risk // (stop_w * m))
        qty = min(qty, sp["max_qty"])
        # 风格预算不够、但纪律线够 → 允许 1 手，只给软提示
        if qty < 1 and stop_w * m <= loss_cap:
            qty = 1
            soft.append(
                f"单笔风险 {stop_w*m:.0f} 元 超过风格建议预算 {style_budget:.0f} 元"
                f"（{risk*100:.1f}%），但在纪律线 {loss_cap:.0f} 元内，"
                f"可开 1 手；建议缩小止损宽度以回到建议预算")
    qty = int(qty)
    # ⚠ 保证金占用约束：与 fit / alloc / scan 统一（单品种 ≤ 权益 40%）。
    #   此前手数只由止损预算倒推，daily/plan 会给出 NI 1 手「占用 78.3%」的方案，
    #   而 fit 已判定该品种 1 手止损 1,942 > 纪律线 1,000 = 不可做 ——
    #   同一账户两套结论，且 78% 占用意味着反向波动时无补救余地。
    try:
        _mg_cap = float((load_config() or {}).get("fit_margin_cap") or 0.40)
    except Exception:
        _mg_cap = 0.40
    _mg_per = margin(sp, entry, 1) if entry else 0.0
    if qty >= 1 and _mg_per > 0:
        _qty_cap = int(equity * _mg_cap // _mg_per)
        if _qty_cap < 1:
            return dict(
                ok=False,
                msg=f"保证金占用超限：1 手需 {_mg_per:.0f} 元，"
                    f"超过账户 {equity:.0f} 元的 {_mg_cap*100:.0f}% 上限"
                    f"（{equity*_mg_cap:.0f} 元）—— 该品种在当前账户规模下开不动，"
                    f"请换更小颗粒度品种（ni.py fit 查看可做清单）")
        if qty > _qty_cap:
            qty = _qty_cap
            soft.append(
                f"手数由保证金上限压到 {qty} 手（1 手保证金 {_mg_per:.0f} 元，"
                f"上限 {equity*_mg_cap:.0f} 元 = 权益 {_mg_cap*100:.0f}%）；"
                f"与 fit / scan 口径一致")
    if qty < 1:
        return dict(ok=False,
                    msg=f"风险预算不足：止损宽度 {stop_w:.0f} 元/吨 × {m} 吨 = {stop_w*m:.0f} 元/手，"
                        f"已超过单笔亏损硬上限 {loss_cap:.0f} 元（纪律线；"
                        f"风格建议预算 {style_budget:.0f} 元 / {risk*100:.1f}%）。"
                        f"请缩小止损或放弃本笔。")

    sg = -1 if side == "long" else 1
    stop = entry + sg * stop_w
    target = entry - sg * stop_w * rr
    r_amt = stop_w * m * qty                      # 单笔风险金额
    notional = entry * m * qty
    mg = margin(sp, entry, qty)
    risk_pct = r_amt / equity
    limit_loss = entry * m * qty * sp["limit"]
    mc = margin_call_drop(equity, sp, entry, qty)

    plan = dict(
        ok=True, symbol=symbol, style=style, side=side, entry=entry, atr=atr,
        qty=qty, stop_w=stop_w, stop=stop, target=target, rr=rr,
        r_amt=r_amt, risk_pct=risk_pct, notional=notional,
        notional_x=notional / equity, margin=mg, margin_pct=mg / equity,
        limit_pct=sp["limit"], limit_loss=limit_loss, limit_loss_pct=limit_loss / equity,
        mc_drop=mc, fee=(entry + target) * m * qty * FEE_RATE,
        spec=sp, style_cfg=st, equity=equity,
        loss_cap=loss_cap, style_budget=style_budget, soft=soft,
    )

    sg2 = 1 if side == "long" else -1
    add_ok = qty < sp["max_qty"]

    # 浮盈加仓方案
    plan["addon"] = dict(
        enabled=add_ok,
        trigger=entry + sg2 * stop_w,
        new_qty=qty + 1,
        note=(f"浮盈达 1R 后加 1 手（至 {qty+1} 手），两手止损一起移到成本价；"
              "无跳空时最大亏损≈0，跳空时按缺口计（见 gap 表）") if add_ok
             else f"已开 {qty} 手，达 {symbol} 上限 {sp['max_qty']} 手，禁止再加仓",
    )

    # 移动止损阶梯（只上移不下移）
    ladder = []
    acts = [
        (0.0, "初始止损，风险 {}%".format(round(risk_pct * 100, 2))),
        (1.0, "止损移至保本价（无跳空后最大亏损≈0）" if add_ok else "止损移至保本价，锁定零风险"),
        (2.0, "了结一半 / 第1手止盈，剩余改用跟踪" if qty > 1 else "到达目标，全平离场"),
        (3.0, "跟踪：每上涨 0.5×止损宽度，止损上移 0.5×止损宽度"),
    ]
    if add_ok:
        acts[1] = (1.0, "止损移至保本价；此处可加第 2 手（两手止损同设成本价）")
    for mult, act in acts:
        ladder.append(dict(level=f"{mult:.1f}R",
                           px=entry + sg2 * stop_w * mult,
                           stop=stop + sg2 * stop_w * mult,
                           action=act))
    plan["ladder"] = ladder

    # 跳空情景（隔夜/跨节），上限取品种停板
    plan["gap"] = []
    caps = [g for g in (0.02, 0.03, 0.05, 0.08, 0.10) if g <= sp["limit"] + 1e-9]
    if not caps or caps[-1] < sp["limit"]:
        caps.append(round(sp["limit"], 3))
    for g in caps:
        for qq in (qty, min(qty + 1, sp["max_qty"])):
            if qq == qty or add_ok:
                plan["gap"].append(dict(gap=g, qty=qq, loss=entry * m * qq * g,
                                        pct=entry * m * qq * g / equity))
    return plan


# ---------------------------------------------------------------- 交易日志
def load_trades():
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(TRADES_FILE):
        return []
    with open(TRADES_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def _auto_snapshot():
    """
    写库前自动快照关键小文件。
    ⚠ 备份解决"换机搬走"，快照解决"写坏前的后路" ——
      误删持仓、记错一笔，都能从最近快照找回。失败不影响主流程。
    """
    try:
        import archive
        archive.snapshot()
    except Exception:
        pass


def save_trades(rows):
    _auto_snapshot()
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(TRADES_FILE, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)


def add_trade(symbol, style, side, entry, exit_px, qty, note="", violation=False,
              opened_at="", time=None, fee=None, gross=None, contract=None,
              hold_hours=None):
    """记录一笔已平仓交易。

    ⚠ opened_at（开仓时间）是后补的字段，别删：
      旧版只有 time（=平仓/记账时间），没有开仓时间。而日内交易是
      【当天开、当天平】，收盘后 positions 已清空，trades 里只剩平仓时间
      —— 于是"今天开了几笔仓"根本查不出来（实测：开了3笔全平掉，查当日开仓=0）。
      补上 opened_at 后，才能按开仓日统计、做日内复盘。
      老数据没有此字段，读取时用 .get("opened_at", "") 兼容。

    ⚠ time / fee / gross / contract / hold_hours 是【补录】场景后加的可选参数：
      之前 time 恒等于 now()，补历史成交时时间全是错的；fee/gross 干脆不写，
      于是 aibrief 里那 2 笔 fee=0 不是"券商没收"，是 add_trade 压根没这个字段
      —— 所有成本类测算因此偏低。传了就用传入值，不传行为与旧版完全一致。
    """
    # ⚠ 不能用 SPECS[symbol]：那只是 NI/SS 的缓存字典，
    #   结算单导入或开仓了缓存外的品种（如玉米 C）会直接 KeyError ——
    #   实测复现：open 玉米 → close 时崩溃在 sp = SPECS[symbol]。
    #   用 spec() 动态构造，入场价作基准（pnl 只用到 mult/fee 等，够用）。
    sp = spec(symbol, entry)
    if gross is None:
        gross = pnl(sp, side, entry, exit_px, qty, fee=False)
    if fee is None:
        fee = pnl(sp, side, entry, exit_px, qty, fee=False) \
            - pnl(sp, side, entry, exit_px, qty, fee=True)
    p = round(float(gross) - float(fee), 2)
    row = dict(time=(time or now().strftime("%Y-%m-%d %H:%M")),
               symbol=symbol, style=style,
               side=side, entry=entry, exit=exit_px, qty=qty, pnl=p,
               note=note, violation=bool(violation), opened_at=opened_at or "")
    # 手续费/毛利/合约月份写成独立字段：aibrief 的"累计手续费"就靠 fee，
    # 缺失会让成本测算系统性偏低（已实测：26 笔里 2 笔 fee=0）。
    row["gross"] = round(float(gross), 2)
    row["fee"] = round(float(fee), 2)
    if contract:
        row["contract"] = contract
    if hold_hours is not None:
        row["hold_hours"] = round(float(hold_hours), 2)
    rows = load_trades()
    rows.append(row)
    save_trades(rows)
    # ⚠ 平仓后必须让权益真的变动：亏的钱从账户里扣掉，赚的钱加进去。
    #   否则熔断阈值、风险预算、可开手数全按旧基数算，风控随亏损变松。
    try:
        _new, _old = recalc_equity()
        row["_equity"] = _new
        row["_equity_delta"] = round(_new - _old, 2)
    except Exception:
        pass
    return row


def _dt(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=CST)


def stats(equity=None):
    # ⚠ 不能写成 def stats(equity=DEFAULT_EQUITY)：默认参数在【函数定义时】
    #   就已绑定，之后 apply_config() 把 DEFAULT_EQUITY 改了它也纹丝不动。
    #   表现为：刚校准完权益，status/review/wizard 仍按旧账户规模算百分比，
    #   熔断阈值跟着错。这里改成每次现读配置。
    if equity is None or float(equity or 0) <= 0:
        equity = load_config().get("equity", DEFAULT_EQUITY)
    equity = float(equity)
    rows = load_trades()
    t = now()
    st = dict(equity=equity, n=len(rows), trades=rows,
              day=0.0, week=0.0, month=0.0, consec_loss=0,
              violations=0, breaches=[])
    for r in rows:
        d = _dt(r["time"])
        if d.date() == t.date():
            st["day"] += r["pnl"]
        if (t - d).days < 7:
            st["week"] += r["pnl"]
        if d.year == t.year and d.month == t.month:
            st["month"] += r["pnl"]
        if r["violation"]:
            st["violations"] += 1
    for r in reversed(rows):
        if r["pnl"] < 0:
            st["consec_loss"] += 1
        else:
            break

    if st["consec_loss"] >= CIRCUIT["consec_loss"]:
        st["breaches"].append(f"连续 {st['consec_loss']} 笔亏损 → 当日停止开新仓")
    if st["day"] <= -equity * CIRCUIT["day_loss"]:
        st["breaches"].append(f"当日亏损 {st['day']:.0f} 元（{st['day']/equity*100:.1f}%）→ 立即平仓，当日停手")
    if st["week"] <= -equity * CIRCUIT["week_dd"]:
        st["breaches"].append(f"周回撤 {st['week']:.0f} 元（{st['week']/equity*100:.1f}%）→ 停到下周，只复盘")
    if st["month"] <= -equity * CIRCUIT["month_dd"]:
        st["breaches"].append(f"月回撤 {st['month']:.0f} 元（{st['month']/equity*100:.1f}%）→ 仓位归零，休一周")
    if st["violations"] >= CIRCUIT["violations"]:
        st["breaches"].append(f"本月违规 {st['violations']} 次 → 强制停机一周")
    st["halted"] = len(st["breaches"]) > 0
    return st


# ---------------------------------------------------------------- 时段检查
def session_check():
    t = now()
    mins = t.hour * 60 + t.minute
    cur = None
    for a, b, name in SESSIONS:
        if a <= mins < b:
            cur = name
            break
    hint = ""
    if cur is None and t.weekday() < 5:
        nxt = "日盘① 09:00" if mins < 9 * 60 else ("夜盘 21:00" if 15 * 60 <= mins < 21 * 60 else "次日")
        hint = f"非交易时段，下一交易时段：{nxt}"
    if t.weekday() >= 5:
        hint = "周末休市"
    intraday_ok = (cur in ("日盘①", "日盘②", "日盘③")) and t.weekday() < 5
    return dict(time=t.strftime("%Y-%m-%d %H:%M %Z"), session=cur, hint=hint,
                intraday_ok=intraday_ok, weekday=t.weekday())


def calendar_alerts(days=14):
    t = now().date()
    out = []
    for ds, txt in CALENDAR:
        d = datetime.strptime(ds, "%Y-%m-%d").date()
        delta = (d - t).days
        if 0 <= delta <= days:
            out.append((ds, delta, txt))
    return out


def calendar_extra_alerts(days=14):
    """开市日的期货特有风险事件：节前提保 / 节前无夜盘 / 节后跳空。

    与 calendar_alerts（休市日）分开——这些日子【照常开市】，
    但风险更高，下单前必须看到（提保压缩可开手数，跳空放大实际亏损）。
    返回 (date, delta, kind, desc)
    """
    t = now().date()
    out = []
    for ds, kind, txt in CAL_EXTRA:
        try:
            d = datetime.strptime(ds, "%Y-%m-%d").date()
        except Exception:
            continue
        delta = (d - t).days
        if 0 <= delta <= days:
            out.append((ds, delta, kind, txt))
    return out

# ---------------------------------------------------------------- 持仓管理
POS_FILE = os.path.join(DATA_DIR, "positions.json")
CFG_FILE = os.path.join(DATA_DIR, "config.json")


def load_positions():
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(POS_FILE):
        return []
    with open(POS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_positions(rows):
    _auto_snapshot()
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(POS_FILE, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)


def open_position(symbol, style, side, entry, qty, stop, target,
                  atr=None, note="", deadline="", contract="",
                  opened_at=None):
    """开仓登记。contract 记录具体合约月份（如 NI2612），便于按到期日提醒移仓

    ⚠ opened_at：补记开仓时刻。此前 opened 恒等于 now()，于是
      「10-09 夜盘开的仓、10-22 才平」在账本里开仓时间变成平仓当天，
      持仓时长恒为 0，按开仓日统计（日内复盘、频率预算）全部失真。
      不传时行为与旧版完全一致。
    """
    rows = load_positions()
    _oa, _ = norm_dt(opened_at)
    row = dict(id=len(rows) + 1, contract=contract or "",
               opened=_oa or now().strftime("%Y-%m-%d %H:%M"),
               symbol=symbol, style=style, side=side, entry=entry, qty=qty,
               stop=stop, target=target, atr=atr, note=note, deadline=deadline,
               opened_price=entry,
               # stop0 = 初始止损，移动止损后不再改变。R 倍数一律以它
               # 为基准，否则止损上移后 |entry-stop|=0 会让 R 计算崩掉。
               stop0=stop)
    rows.append(row)
    save_positions(rows)
    return row


def close_position(pid, exit_px, reason="", violation=False, closed_at=None):
    """平仓：自动写入交易日志

    ⚠ closed_at：补记平仓时刻。此前 time 恒等于 now()，隔天平仓补记后
      会落到今天，导致当日盈亏、周/月熔断、连亏计数全部错位
      （实测：10-22 22:37 平的仓，10-23 补记 → 盈亏算进 10-23）。
    """
    rows = load_positions()
    row = None
    for r in rows:
        if r["id"] == pid:
            row = r
            break
    if row is None:
        return None, f"未找到持仓 #{pid}"
    # ⚠ 顺序必须是「先记账、后删仓」，不能反过来。
    #   旧代码先 save_positions 再 add_trade，中间无事务：
    #   一旦 add_trade 抛异常（如新品种 KeyError），持仓已删、交易未记，
    #   这笔平仓就凭空消失 —— 实测复现过，且用户无从察觉。
    #   先记账：写失败时持仓仍在，可重试；写成功再删，不会双花。
    _ca, _ = norm_dt(closed_at)
    # ⚠ 补记时间后必须重算持仓时长：此前 hold_hours 只在 fill 补录里算，
    #   open/close 路径恒为缺失，而 open --at 补记了开仓时刻时，
    #   时长若仍为空，timing / discipline 的持仓时长统计会漏掉这批。
    _hh = None
    _od, _odt = norm_dt(row.get("opened", ""))
    if _odt is not None:
        _, _cdt = norm_dt(_ca) if _ca else ("", now().replace(tzinfo=None))
        if _cdt is not None:
            _hh = round((_cdt - _odt).total_seconds() / 3600.0, 2)
    t = add_trade(row["symbol"], row["style"], row["side"],
                  row["entry"], exit_px, row["qty"],
                  note=(reason or row.get("note", "")), violation=violation,
                  opened_at=row.get("opened", ""),
                  time=_ca or None, contract=row.get("contract") or None,
                  hold_hours=_hh)
    rows.remove(row)
    save_positions(rows)
    return t, None


def update_position(pid, **kw):
    rows = load_positions()
    for r in rows:
        if r["id"] == pid:
            for k, v in kw.items():
                if v is not None:
                    r[k] = v
            save_positions(rows)
            return r
    return None


def position_pnl(pos, px):
    # ⚠ 不能用 SPECS[symbol]：那只是缓存，未用过的品种会 KeyError
    #   （结算单导入任意品种时就会崩）。spec() 会动态构造。
    sp = spec(pos["symbol"], px)
    return pnl(sp, pos["side"], pos["entry"], px, pos["qty"], fee=False)


def position_state(pos, px, equity=DEFAULT_EQUITY):
    """计算持仓状态：浮盈、距止损、距目标、R倍数、建议动作"""
    sp = spec(pos["symbol"], px)
    m = sp["mult"]
    p = position_pnl(pos, px)
    # ⚠ R 必须始终用【初始止损】算，不能用当前止损。
    #   移动止损把 stop 抬到成本价后 |entry - stop| = 0，
    #   旧写法 r_amt 退化成 `0 or 1.0` = 1.0，于是 r_mult = 盈亏金额/1，
    #   实测浮盈 3 万就显示成荒谬的 +30000.00R。
    #   R 的定义就是"初始风险单位"，止损上移不该改变它 —— 否则所有
    #   基于 R 的判断（1R 移止损、1.5R 违规、阶梯了结）全部失效。
    # ⚠ fallback 只能是 stop，不能用 opened_price —— 后者在
    #   open_position 里被赋成 entry（不是止损），用了会让 r_amt 归零。
    stop0 = pos.get("stop0") or pos.get("stop")
    r_amt = abs(pos["entry"] - stop0) * m * pos["qty"] or 1.0
    r_mult = p / r_amt
    sd = "long" if pos["side"] == "long" else "short"
    # ⚠ stop/target 在旧记录或手工编辑的 positions.json 里可能缺失，
    #   直接索引会让 watch / portfolio / sync 全线崩溃。缺则退化为"无距离"。
    _stop = pos.get("stop")
    _tgt = pos.get("target")
    dist_stop = ((px - _stop) if sd == "long" else (_stop - px)) \
        if isinstance(_stop, (int, float)) else None
    dist_tgt = ((_tgt - px) if sd == "long" else (px - _tgt)) \
        if isinstance(_tgt, (int, float)) else None
    # dist_stop/tgt 可能为 None（缺 stop/target），None<=0 会 TypeError
    hit_stop = dist_stop is not None and dist_stop <= 0
    hit_tgt = dist_tgt is not None and dist_tgt <= 0
    mg = margin(sp, pos["entry"], pos["qty"])
    limit_loss = pos["entry"] * m * pos["qty"] * sp["limit"]

    # 建议动作
    if hit_stop:
        act = "⛔ 已触发止损：立即平仓，不得下移止损"
    elif hit_tgt:
        act = "✅ 已到目标：按阶梯了结一半（2手时）或全平（1手时）"
    elif r_mult >= 1.0:
        act = f"🔒 浮盈 {r_mult:.1f}R：止损应已移至成本价 {pos['entry']:,.0f}（加仓仅在此前完成）"
    elif r_mult <= -0.6:
        act = f"⚠ 浮亏 {r_mult:.1f}R：接近止损，检查是否需提前离场"
    else:
        act = f"持有中 {r_mult:+.1f}R，止损不动"
    return dict(pos=pos, px=px, pnl=p, r_mult=r_mult, r_amt=r_amt,
                dist_stop=dist_stop, dist_tgt=dist_tgt, hit_stop=hit_stop,
                hit_tgt=hit_tgt, margin=mg, limit_loss=limit_loss,
                pct=p / equity, action=act)


# ---------------------------------------------------------------- 配置
def load_config():
    cfg = dict(equity=DEFAULT_EQUITY, fee_rate=FEE_RATE, circuit=dict(CIRCUIT))
    if os.path.exists(CFG_FILE):
        with open(CFG_FILE, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


def _sum_pnl():
    """trades.json 里所有已实现盈亏之和。

    ⚠ 只算【已平仓】的，持仓浮盈不算 —— 期货浮盈会回吐，
      计入权益会让可用资金算虚高，进而放过大的手数。
    """
    try:
        rows = load_trades()
    except Exception:
        return 0.0
    return round(sum(float(r.get("pnl", 0) or 0) for r in rows), 2)


def _write_config(cfg):
    """直接落盘，不经过 save_config（避免权益反推时的递归）"""
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CFG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return cfg


# ---------------------------------------------------------------- 出入金
def load_cash_flows():
    """出入金流水。结构：[{date, action, amount, note}]"""
    cfg = load_config()
    flows = cfg.get("cash_flows", [])
    return flows if isinstance(flows, list) else []


def net_cash_flow():
    """净出入金 = 入金 - 出金（不含初始入金）"""
    net = 0.0
    for f in load_cash_flows():
        amt = float(f.get("amount", 0) or 0)
        if f.get("action") == "withdraw":
            net -= amt
        else:
            net += amt
    return round(net, 2)


def initial_capital(default=None):
    """初始入金：第一笔交易之前的本金。

    ⚠ 这是收益率的分母。之前系统没有这个字段，只能用
      「当前权益 - 累计盈亏」反推，而反推值一旦流水不完整就会错，
      且入金会被误当成利润 —— 方向是【低估收益率】。
    """
    cfg = load_config()
    ic = cfg.get("initial_capital", None)
    if ic is None:
        return default if default is not None else net_equity_base()
    return round(float(ic), 2)


def net_equity_base():
    """本金基准 = 初始入金 + 净出入金。

    权益 = 本金基准 + 累计已实现盈亏。
    """
    return round(initial_capital_fallback() + net_cash_flow(), 2)


def initial_capital_fallback():
    """没设过 initial_capital 时，退回旧的 equity_base 反推值。"""
    cfg = load_config()
    if cfg.get("initial_capital", None) is not None:
        return round(float(cfg["initial_capital"]), 2)
    base = cfg.get("equity_base", None)
    if base is None:
        base = float(cfg.get("equity", DEFAULT_EQUITY)) - _sum_pnl()
    return round(float(base), 2)


def add_cash(action, amount, date=None, note=""):
    """记录一笔出入金，并重算权益。

    ⚠ 入金不能当成利润：它会抬高权益，但【不是交易赚来的】。
      若混入累计盈亏，收益率会被严重低估。
    """
    action = "withdraw" if str(action).lower().startswith("w") else "deposit"
    amount = float(amount)
    if amount <= 0:
        raise ValueError("金额必须大于 0")
    cfg = load_config()
    flows = cfg.get("cash_flows", [])
    if not isinstance(flows, list):
        flows = []
    flows.append({
        "date": date or now().strftime("%Y-%m-%d %H:%M:%S"),
        "action": action,
        "amount": round(amount, 2),
        "note": note or "",
    })
    flows.sort(key=lambda x: str(x.get("date", "")))
    cfg["cash_flows"] = flows
    # 本金变了，权益跟着变（盈亏不变）
    # ⚠ 券商权益也要同步：入金 1 万，真实账户同样 +1 万，
    #   不动它的话对账缺口会凭空多出 1 万。
    if cfg.get("broker_equity", None) is not None:
        cfg["broker_equity"] = round(float(cfg["broker_equity"])
                                     + (amount if action != "withdraw" else -amount), 2)
    cfg["equity_base"] = net_equity_base()
    cfg["equity"] = round(cfg["equity_base"] + _sum_pnl(), 2)
    _write_config(cfg)
    apply_config()
    return cfg


def set_initial_capital(amount, date=None):
    """设定初始入金（第一笔交易前的本金）。"""
    amount = round(float(amount), 2)
    if amount <= 0:
        raise ValueError("初始入金必须大于 0")
    cfg = load_config()
    cfg["initial_capital"] = amount
    if date:
        cfg["initial_capital_date"] = date
    cfg["equity_base"] = net_equity_base()
    cfg["equity"] = round(cfg["equity_base"] + _sum_pnl(), 2)
    _write_config(cfg)
    apply_config()
    return cfg


def clear_cash_flows():
    """清空出入金流水（本金回到纯初始入金）。"""
    cfg = load_config()
    # 撤销流水对券商权益的影响
    if cfg.get("broker_equity", None) is not None:
        cfg["broker_equity"] = round(float(cfg["broker_equity"]) - net_cash_flow(), 2)
    cfg["cash_flows"] = []
    cfg["equity_base"] = net_equity_base()
    cfg["equity"] = round(cfg["equity_base"] + _sum_pnl(), 2)
    _write_config(cfg)
    apply_config()
    return cfg


def capital_summary():
    """本金构成与收益率。收益率分母用【初始入金 + 净出入金】。"""
    cfg = load_config()
    ic = initial_capital_fallback()
    net_flow = net_cash_flow()
    base = round(ic + net_flow, 2)
    pnl = _sum_pnl()
    eq = round(base + pnl, 2)          # 理论权益 = 本金 + 已记账盈亏
    broker = cfg.get("broker_equity", None)
    if broker is None:
        # 没校准过券商值，理论权益即账户权益
        broker = float(cfg.get("equity", eq))
        live = eq
    else:
        # 校准过：账户权益走券商口径，把未记账缺口带下去
        anchor = float(cfg.get("pnl_at_calibration", pnl))
        live = round(float(broker) + (pnl - anchor), 2)
    gap = round(float(broker) - eq, 2)
    ret = (pnl / base * 100.0) if base else 0.0
    return dict(initial_capital=ic, net_flow=net_flow, base=base,
                realized_pnl=pnl, theoretical=eq,
                equity=live, broker_equity=round(float(broker), 2),
                reconcile_gap=gap, return_pct=round(ret, 2),
                flows=load_cash_flows(),
                has_initial=cfg.get("initial_capital", None) is not None)


def recalc_equity(save=True):
    """权益 = 本金基准 + 累计已实现盈亏。

    ⚠ 这是修"平仓后权益纹丝不动"的关键：
      旧版 equity 是纯静态配置，平完仓亏了 214 元，权益还写着 31,548，
      于是熔断阈值（当日 3%）、风险预算、可开手数全部按错的基数算 ——
      亏得越多，风控越松，方向是【反向的】。

    本金基准 = 初始入金 + 净出入金（见 net_equity_base）。
    ⚠ 这里【不再】用「当前权益 - 累计盈亏」反推：反推会把入金当成利润、
      也会在流水缺失时把本金算错。本金是【记录】出来的，不是反推出来的。
    """
    cfg = load_config()
    base = net_equity_base()
    old = float(cfg.get("equity", base + _sum_pnl()))
    new = round(base + _sum_pnl(), 2)
    # 已用券商值校准过 → 权益走"券商口径"，把未记账缺口带下去
    bk = cfg.get("broker_equity", None)
    if bk is not None and cfg.get("pnl_at_calibration", None) is not None:
        new = round(float(bk) + (_sum_pnl() - float(cfg["pnl_at_calibration"])), 2)
    if save:
        cfg["equity_base"] = round(float(base), 2)
        if abs(new - old) > 1e-6:
            cfg["equity"] = new
            _write_config(cfg)
            apply_config()
        else:
            _write_config(cfg)
    return new, old


def set_equity(x, keep_capital=True):
    """用户校准【当前】权益为 x（绝对值，照抄券商 App 的"权益"）。

    ⚠ 已设过 initial_capital 时【不动本金】，差额记入对账缺口。
      旧行为是 base = x - 累计盈亏 —— 那会把"流水缺失导致的记账误差"
      和"未记录的盈亏"统统算进本金，本金就再也不准了。

    例：本金 28,000、已记盈亏 +1,508.40 → 应得 29,508.40，
        券商显示 29,518 → 缺口 +9.60（属于未记账项，不是本金变动）。
    """
    x = float(x)
    cfg = load_config()
    old = float(cfg.get("equity", x))
    if abs(x - old) > 1e-6:
        cfg["equity_since"] = now().strftime("%Y-%m-%d %H:%M:%S")
        cfg["equity_prev"] = old
    if keep_capital and cfg.get("initial_capital", None) is not None:
        # 本金保持不动，仅记录券商实际值；缺口由 capital_summary 展示
        cfg["broker_equity"] = round(x, 2)
        cfg["broker_equity_at"] = now().strftime("%Y-%m-%d %H:%M:%S")
        # ⚠ 记下校准时的累计盈亏，之后权益 = 券商值 + 校准后新增盈亏。
        #   否则下次平仓 recalc 会把权益拉回"本金+累计盈亏"，
        #   券商那部分未记账的金额就被悄悄抹掉了。
        cfg["pnl_at_calibration"] = _sum_pnl()
    else:
        cfg["equity_base"] = round(x - _sum_pnl(), 2)
    cfg["equity"] = round(x, 2)
    _write_config(cfg)
    apply_config()
    return cfg


def save_config(equity=None, fee_rate=None, circuit=None):
    cfg = load_config()
    if equity is not None:
        new_eq = float(equity)
        # ⚠ 账户规模一改，历史业绩的"占账户%"口径就断了：
        #   分母变大，同样的回撤显示得更小，方向是【低估风险】。
        #   记录变更时刻，让复盘能识别"哪些交易发生在旧账户时期"。
        if abs(new_eq - float(cfg.get("equity", 0))) > 1e-6:
            cfg["equity_since"] = now().strftime("%Y-%m-%d %H:%M:%S")
            cfg["equity_prev"] = float(cfg.get("equity", new_eq))
        cfg["equity"] = new_eq
    if fee_rate is not None:
        cfg["fee_rate"] = float(fee_rate)
    if circuit:
        cfg["circuit"].update(circuit)
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CFG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return cfg


def apply_config():
    """把配置应用到运行期全局变量"""
    global DEFAULT_EQUITY, FEE_RATE
    cfg = load_config()
    DEFAULT_EQUITY = cfg.get("equity", DEFAULT_EQUITY)
    FEE_RATE = cfg.get("fee_rate", FEE_RATE)
    CIRCUIT.update(cfg.get("circuit", {}))
    # ⚠ SPECS 在 import 时按当时的 DEFAULT_EQUITY 构建完毕，
    #   权益改了不重建缓存的话，max_qty 仍停留在旧账户规模 ——
    #   表现为"账户变大了，可开手数上限却不变"。
    for _s, _sp in SPECS.items():
        _sp["max_qty"] = dyn_max_qty(_sp)
    return cfg


def backup(tag=""):
    """备份数据目录"""
    import shutil
    ts = now().strftime("%Y%m%d_%H%M%S")
    dst = os.path.join(os.path.dirname(DATA_DIR), f"backup_{ts}{'_' + tag if tag else ''}")
    if os.path.exists(DATA_DIR):
        shutil.copytree(DATA_DIR, dst)
    return dst


def reset_all(keep_config=True):
    """清空交易日志与持仓"""
    cfg = load_config() if keep_config else None
    for f in (TRADES_FILE, POS_FILE):
        if os.path.exists(f):
            os.remove(f)
    if keep_config and cfg:
        with open(CFG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)

# ---------------------------------------------------------------- 组合层风控
# 相关性矩阵（经验值，用于估算组合等效敞口）
# 相关性统一由 universe.corr 提供（覆盖 53 个品种，含板块与配对表）


def corr(a, b, regime=None):
    """
    相关性：优先真实实测值（correlation 模块），无则回退经验值。
    regime=None/"normal" → 全样本真实值
    regime="stress"      → 动荡期实测（风控/压力测试必须用这个）
    """
    try:
        import correlation as CR
        if CR.real(a, b):
            return CR.corr(a, b, regime or "normal")
    except Exception:
        pass
    return U.corr(a, b)


def portfolio_risk(equity=DEFAULT_EQUITY, price_map=None, regime=None):
    """
    组合层风险：把当前所有持仓折算成"等效单向敞口"
      - 名义敞口合计
      - 按相关性折算的等效净敞口（相关性高时不能简单相加）
      - 最大板块集中度
      - 总保证金占用
    返回 dict
    """
    import market
    pos = load_positions()
    pm = price_map or {}
    rows = []
    total_notional = 0.0
    total_margin = 0.0
    for p in pos:
        try:
            pxl = pm.get(p["symbol"])
            if not pxl:
                c = __import__("market").cached_price(p["symbol"])
                pxl = (c or {}).get("px")
            if not pxl:
                pxl = p.get("entry")
            sp = spec(p["symbol"], pxl)
        except KeyError:
            continue
        px = pxl if pxl else sp["px"]
        m = sp["mult"]
        notional = px * m * p["qty"]
        sign = 1 if p["side"] == "long" else -1
        mg = margin(sp, px, p["qty"])
        rows.append(dict(symbol=p["symbol"], name=sp["name"], side=p["side"],
                         sign=sign, qty=p["qty"], px=px, notional=notional,
                         signed=notional * sign, margin=mg,
                         limit_loss=px * m * p["qty"] * sp["limit"]))
        total_notional += notional
        total_margin += mg
    # 等效净敞口：sqrt(ΣΣ corr * signed_i * signed_j)
    # ★ 同时算常态与压力两种情景：危机时相关性跳升，分散效果会消失
    def _eff(_regime):
        v = 0.0
        for i, a in enumerate(rows):
            for j, b in enumerate(rows):
                v += corr(a["symbol"], b["symbol"], _regime) * a["signed"] * b["signed"]
        return v ** 0.5 if v > 0 else 0.0
    eff = _eff(regime)
    eff_normal = _eff("normal")
    eff_stress = _eff("stress")
    net = sum(r["signed"] for r in rows)
    gross = sum(abs(r["signed"]) for r in rows)
    # 板块集中度
    sector_exp = {}
    for name, syms in U.SECTORS.items():
        v = sum(r["signed"] for r in rows if r["symbol"] in syms)
        if abs(v) > 0:
            sector_exp[name] = v
    worst = max(sector_exp.items(), key=lambda kv: abs(kv[1])) if sector_exp else None
    return dict(rows=rows, n=len(rows), total_notional=total_notional,
                total_margin=total_margin, gross=gross, net=net, eff=eff,
                notional_x=total_notional / equity, eff_x=eff / equity,
                gross_x=gross / equity, margin_pct=total_margin / equity,
                sector=sector_exp, worst_sector=worst, equity=equity,
                eff_normal=eff_normal, eff_stress=eff_stress,
                eff_normal_x=eff_normal / equity, eff_stress_x=eff_stress / equity,
                stress_gain=(eff_stress - eff_normal) / eff_normal if eff_normal else 0.0,
                worst_sector_pct=abs(worst[1]) / equity if worst else 0.0)


def portfolio_advice(equity=DEFAULT_EQUITY):
    """基于组合风险给出建议与告警"""
    pr = portfolio_risk(equity)
    adv = []
    if pr["n"] == 0:
        return pr, ["当前无持仓"]
    if pr["margin_pct"] > 0.30:
        adv.append(f"总保证金占用 {pr['margin_pct']*100:.1f}% 超过 30% → 先平掉最弱的一笔")
    if pr["eff_x"] > 4:
        adv.append(f"等效净敞口 {pr['eff_x']:.2f}× 账户（已按相关性折算）超过 4× → 降到 2–4× 区间")
    elif pr["eff_x"] > 2:
        adv.append(f"等效净敞口 {pr['eff_x']:.2f}× 账户，在 2–4× 建议区间内，但需关注同向叠加")
    if pr["worst_sector"] and pr["worst_sector_pct"] > 3:
        adv.append(f"板块集中度过高：{pr['worst_sector'][0]} 净敞口 {pr['worst_sector_pct']:.2f}× 账户 → 有色系同向持仓等于加杠杆")
    # ★ 压力情景：相关性跳升使等效敞口放大
    if pr.get("eff_normal_x") and pr.get("eff_stress_x"):
        gn, gs = pr["eff_normal_x"], pr["eff_stress_x"]
        if gs > gn * 1.15:
            adv.append(f"⚠ 压力情景下等效敞口从 {gn:.2f}× 升到 {gs:.2f}× "
                       f"（+{pr['stress_gain']*100:.0f}%）→ 危机时相关性跳升，"
                       f"平时的分散效果会消失，按 {gs:.2f}× 设防")
        if gs > 4:
            adv.append(f"⚠ 压力情景等效敞口 {gs:.2f}× 账户超过 4× → 需减仓或用负相关品种对冲")
    # 强相关同向
    seen = set()
    for i, a in enumerate(pr["rows"]):
        for b in pr["rows"][i + 1:]:
            key = tuple(sorted([a["symbol"], b["symbol"]]))
            if key in seen:
                continue
            seen.add(key)
            c = corr(a["symbol"], b["symbol"])
            cs = corr(a["symbol"], b["symbol"], "stress")
            if cs >= 0.7 and a["sign"] == b["sign"]:
                extra = f"（压力下升至 {cs:.2f}）" if cs > c + 0.05 else ""
                adv.append(f"{a['name']} 与 {b['name']} 同向且相关性 {c:.2f}{extra} → "
                           f"实际是叠加下注，不应视为分散")
            elif c <= -0.1 and a["sign"] != b["sign"]:
                adv.append(f"{a['name']} 与 {b['name']} 反向且真实负相关 {c:.2f} → "
                           f"注意：这是同向下注（反向持仓 × 负相关 = 风险叠加）")
    if not adv:
        adv.append("组合风险在可控范围内")
    return pr, adv


def equity_label(eq):
    """
    把账户权益格式化成短标签，用于文案中描述"多大的账户"。

    例：31501 → "3.2万"   100000 → "10万"   1000000 → "100万"   5000 → "5,000元"

    ⚠ 存在理由：多处文案曾把"10 万账户"写死，而账户改成 3 万 / 100 万后
      文案仍在说"10 万"，与实际风控数字对不上，容易误导。
    """
    try:
        eq = float(eq)
    except (TypeError, ValueError):
        return "当前"
    if eq >= 10000:
        w = eq / 10000.0
        return f"{w:.0f}万" if w >= 10 else f"{w:.1f}万"
    return f"{eq:,.0f}元"
