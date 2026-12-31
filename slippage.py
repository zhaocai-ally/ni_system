# -*- coding: utf-8 -*-
"""
滑点模块：用真实成交记录校准滑点模型

核心思想
--------
1. 滑点不是常数，它依赖订单类型、波动状态、手数
2. 绝对金额会随价格漂移，但「滑点 ÷ ATR」这个比值相对稳定 —— 模型用 ATR 归一化
3. 最关键的洞察：滑点与波动率正相关。行情剧烈时你才需要止损，而那时滑点最大
4. 校准后，把「计划风险」修正为「实际风险」：实际风险 = (止损宽度 + 滑点) × 乘数 × 手数

数据文件：data/fills.csv
"""
import csv, json, os, statistics
from collections import defaultdict

import engine as E
import market
import universe as U

FILLS_FILE = os.path.join(E.DATA_DIR, "fills.csv")
MODEL_FILE = os.path.join(E.DATA_DIR, "slip_model.json")

FIELDS = ["date", "time", "symbol", "side", "qty", "order_type",
          "plan_price", "fill_price", "atr", "session", "note"]

# 订单类型
ORDER_TYPES = {
    "limit":  "限价单（挂单等待，滑点通常 0，可能为负=价格改善）",
    "market": "市价单（主动成交，滑点小但确定）",
    "stop":   "止损单（触发后转市价，滑点最大且随波动放大）",
    "exit":   "主动平仓（市价离场）",
}

# 未校准时的经验默认值（tick 数）
DEFAULT_TICKS = {"limit": 0.0, "market": 1.0, "stop": 2.0, "exit": 1.0}
# 与 ATR 的默认比值（无数据时回退）
DEFAULT_ATR_RATIO = {"limit": 0.0, "market": 0.02, "stop": 0.05, "exit": 0.02}


# ---------------------------------------------------------------- 读取
def load_fills():
    if not os.path.exists(FILLS_FILE):
        return []
    with open(FILLS_FILE, "r", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def save_fills(rows):
    os.makedirs(E.DATA_DIR, exist_ok=True)
    with open(FILLS_FILE, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})


IMPORT_ALIASES = {
    "date": ["date", "日期", "交易日", "成交日期"],
    "time": ["time", "时间", "成交时间"],
    "symbol": ["symbol", "品种", "代码", "合约"],
    "side": ["side", "方向", "买卖", "开平"],
    "qty": ["qty", "手数", "数量", "成交手数"],
    "order_type": ["order_type", "订单类型", "类型", "方式", "指令"],
    "plan_price": ["plan_price", "计划价", "信号价", "触发价", "委托价", "预期价"],
    "fill_price": ["fill_price", "成交价", "实际成交价", "成交价格"],
    "atr": ["atr", "波幅", "真实波幅"],
    "session": ["session", "时段", "节次"],
    "note": ["note", "备注", "说明"],
}


def _norm(x):
    return str(x or "").strip().lower().replace(" ", "")


def import_fills(path):
    """导入成交记录 CSV，自动识别列名。返回 (条数, 提示)"""
    with open(path, "r", encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        cols = rd.fieldnames or []
        fn = [_norm(c) for c in cols]
        mp = {}
        for key, als in IMPORT_ALIASES.items():
            for a in als:
                if a in fn:
                    mp[key] = cols[fn.index(a)]
                    break
        need = ["symbol", "side", "qty", "plan_price", "fill_price"]
        miss = [k for k in need if k not in mp]
        if miss:
            return 0, [f"缺少必要列：{miss}（对应别名 {IMPORT_ALIASES[k][:3]}）",
                       f"实际列名：{cols}"]
        rows = list(rd)

    out, msgs = [], 0
    for r in rows:
        sym = str(r[mp["symbol"]]).strip().upper()
        if sym not in U.ALL:
            continue
        side = _norm(r[mp.get("side", "")])
        side = "sell" if side in ("卖", "sell", "s", "空", "short") else "buy"
        ot = _norm(r.get(mp.get("order_type", ""), ""))
        if ot in ("止损", "stop", "止损单", "sl"):
            ot = "stop"
        elif ot in ("市价", "market", "市价单"):
            ot = "market"
        elif ot in ("限价", "limit", "挂单"):
            ot = "limit"
        elif ot in ("平仓", "exit", "主动平仓"):
            ot = "exit"
        else:
            ot = ot if ot in ORDER_TYPES else "market"
            msgs_msg = f"{sym} 未识别订单类型，按 market 处理"
            if msgs_msg not in ():
                pass
        try:
            qty = int(float(r[mp["qty"]]))
            plan = float(r[mp["plan_price"]])
            fill = float(r[mp["fill_price"]])
        except Exception:
            continue
        atr = 0.0
        if mp.get("atr") and r.get(mp["atr"]):
            try:
                atr = float(r[mp["atr"]])
            except Exception:
                atr = 0.0
        if not atr:
            atr, _, _ = market.get_atr(sym)
        out.append(dict(date=r.get(mp.get("date", ""), "") or E.now().strftime("%Y-%m-%d"),
                        time=r.get(mp.get("time", ""), "") or "",
                        symbol=sym, side=side, qty=qty, order_type=ot,
                        plan_price=plan, fill_price=fill, atr=atr,
                        session=r.get(mp.get("session", ""), "") or "",
                        note=r.get(mp.get("note", ""), "") or ""))
        msgs += 1
    if not out:
        return 0, ["未导入任何有效记录，检查品种代码是否为 NI / SS"]
    save_fills(out)
    return len(out), [f"已导入 {len(out)} 条成交记录"]


def add_fill(symbol, side, qty, order_type, plan_price, fill_price,
             atr=None, session="", note=""):
    """手工录入一条成交"""
    if atr is None:
        atr, _, _ = market.get_atr(symbol)
    row = dict(date=E.now().strftime("%Y-%m-%d"), time=E.now().strftime("%H:%M"),
               symbol=symbol, side=side, qty=qty, order_type=order_type,
               plan_price=plan_price, fill_price=fill_price, atr=float(atr),
               session=session, note=note)
    rows = load_fills()
    rows.append(row)
    save_fills(rows)
    return row


# ---------------------------------------------------------------- 计算
def slip_of(row):
    """单条成交的滑点。正值 = 不利（实际更差）"""
    sp = _spec(row["symbol"], row.get("fill_price"))
    plan, fill = float(row["plan_price"]), float(row["fill_price"])
    side = row["side"]
    price_slip = (fill - plan) if side == "buy" else (plan - fill)
    tick = sp["tick"]
    atr = float(row.get("atr") or 0) or sp["atr"]
    m = sp["mult"]
    qty = int(float(row.get("qty") or 1))
    return dict(price=price_slip,
                ticks=price_slip / tick,
                atr_ratio=price_slip / atr if atr else 0.0,
                amount=price_slip * m * qty,
                atr_used=atr, slip_qty=qty)


def enriched():
    rows = []
    for r in load_fills():
        s = slip_of(r)
        rows.append(dict(**r, **s))
    return rows


def _pct(vals, p):
    if not vals:
        return 0.0
    v = sorted(vals)
    i = min(len(v) - 1, max(0, int(len(v) * p)))
    return v[i]


def model(group_by=("symbol", "order_type")):
    """分组统计滑点分布"""
    rows = enriched()
    g = defaultdict(list)
    for r in rows:
        key = tuple(r.get(k, "") for k in group_by)
        g[key].append(r)
    out = []
    for key, items in g.items():
        ticks = [i["ticks"] for i in items]
        ratios = [i["atr_ratio"] for i in items]
        amts = [i["amount"] for i in items]
        out.append(dict(key=key, n=len(items),
                        mean_ticks=statistics.mean(ticks),
                        med_ticks=statistics.median(ticks),
                        sd_ticks=statistics.pstdev(ticks) if len(ticks) > 1 else 0.0,
                        p90_ticks=_pct(ticks, 0.90), worst_ticks=max(ticks),
                        best_ticks=min(ticks),
                        mean_atr=statistics.mean(ratios),
                        med_atr=statistics.median(ratios),
                        p90_atr=_pct(ratios, 0.90), worst_atr=max(ratios),
                        mean_amt=statistics.mean(amts), p90_amt=_pct(amts, 0.90),
                        worst_amt=max(amts)))
    out.sort(key=lambda x: (x["key"][0], -x["mean_ticks"]))
    return out


# ---------------------------------------------------------------- 相关性
def vol_correlation():
    """
    滑点与波动状态的相关性：把「成交时的真实波幅 ÷ ATR」与滑点做相关分析
    返回 (相关系数, 样本数, 分档统计)
    """
    rows = [r for r in enriched() if r.get("atr")]
    if len(rows) < 5:
        return None
    # 用 |滑点| 与 ATR 比值（价格档位）做相关：这里用 atr_ratio 与 atr 的关系近似
    # 更严谨需要当日真实波幅，退化为：按滑点/ATR 分位数分组看金额
    ratios = [r["atr_ratio"] for r in rows]
    ticks = [r["ticks"] for r in rows]
    try:
        mr, mt = statistics.mean(ratios), statistics.mean(ticks)
        num = sum((a - mr) * (b - mt) for a, b in zip(ratios, ticks))
        da = sum((a - mr) ** 2 for a in ratios) ** 0.5
        db = sum((b - mt) ** 2 for b in ticks) ** 0.5
        corr = num / (da * db) if da and db else 0.0
    except Exception:
        corr = 0.0
    # 分档：按滑点绝对值分三档，看成本集中度（用 |金额| 避免正负抵消）
    s = sorted(rows, key=lambda r: r["ticks"])
    n = len(s)
    bands = []
    for lab, seg in [("温和(后50%)", s[:n // 2]), ("中等(50-90%)", s[n // 2:int(n * 0.9)]),
                     ("剧烈(前10%)", s[int(n * 0.9):])]:
        if not seg:
            continue
        bands.append(dict(band=lab, n=len(seg),
                          mean_ticks=statistics.mean([x["ticks"] for x in seg]),
                          mean_amt=statistics.mean([x["amount"] for x in seg]),
                          share_amt=sum(abs(x["amount"]) for x in seg)))
    tot = sum(b["share_amt"] for b in bands) or 1
    for b in bands:
        b["share_pct"] = b["share_amt"] / tot * 100
    # 附加：不利滑点（正）与价格改善（负）占比
    adv = [r for r in rows if r["ticks"] > 0]
    imp = [r for r in rows if r["ticks"] < 0]
    stat = dict(total=len(rows), adverse=len(adv), improved=len(imp),
                adverse_pct=len(adv) / len(rows) * 100 if rows else 0,
                adverse_amt=sum(r["amount"] for r in adv),
                improved_amt=sum(r["amount"] for r in imp))
    return dict(corr=corr, n=len(rows), bands=bands, stat=stat)


# ---------------------------------------------------------------- 校准
def calibrate(symbol=None):
    """
    生成校准参数：按 (品种, 订单类型) 输出建议的 ATR 比值
    写入 data/slip_model.json
    """
    m = model()
    cfg = {}
    for r in m:
        sym, ot = r["key"]
        if symbol and sym != symbol:
            continue
        cfg.setdefault(sym, {})[ot] = dict(
            n=r["n"], med_atr=round(r["med_atr"], 4),
            p90_atr=round(r["p90_atr"], 4), worst_atr=round(r["worst_atr"], 4),
            med_ticks=round(r["med_ticks"], 2), p90_ticks=round(r["p90_ticks"], 2),
            calibrated=r["n"] >= 10)
    if os.path.exists(MODEL_FILE):
        with open(MODEL_FILE, "r", encoding="utf-8") as f:
            old = json.load(f)
        for k, v in old.items():
            cfg.setdefault(k, {}).update(v)
    os.makedirs(E.DATA_DIR, exist_ok=True)
    with open(MODEL_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return cfg


def load_model():
    if not os.path.exists(MODEL_FILE):
        return {}
    with open(MODEL_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def _spec(symbol, px=None):
    """
    兼容全品种 + 具体合约。

    ⚠ 原实现是「假防御」：
        try: ... return E.build_spec(symbol, px)
        except Exception: return E.build_spec(symbol, px)   ← 同一件危险事做两遍
      两次都会走 U.ALL['NI2612'] → KeyError，异常照样冒出去。
      E.spec() 内部已做合约归一化（NI2612 → NI），直接调用即可。
    """
    try:
        return E.spec(symbol, px)
    except TypeError:
        # px 类型异常等边缘情况：退化到无价格构造
        return E.spec(symbol)


def predict(symbol, order_type="stop", atr=None, qty=1, level="med", px=None):
    """
    预测滑点。level: med(中位) / p90(保守) / worst(最坏)
    优先用校准模型（ATR 归一化），否则回退经验 tick 值
    返回 dict(price, ticks, amount, source)
    """
    sp = _spec(symbol, px)
    if atr is None:
        atr, _, _ = market.get_atr(symbol)
    m = load_model().get(symbol, {}).get(order_type)
    if m and m.get("calibrated"):
        ratio = m.get(f"{level}_atr", m.get("p90_atr", DEFAULT_ATR_RATIO.get(order_type, 0.05)))
        price = ratio * atr
        src = f"校准模型（n={m['n']}，{level}档，{ratio*100:.2f}%×ATR）"
    else:
        ticks = DEFAULT_TICKS.get(order_type, 2)
        if level == "p90":
            ticks *= 2
        elif level == "worst":
            ticks *= 4
        price = ticks * sp["tick"]
        src = f"经验默认（未校准，{order_type} {ticks:.0f} tick）"
    return dict(price=price, ticks=price / sp["tick"],
                amount=price * sp["mult"] * qty, source=src, atr=atr)


def calibrated_ratio(symbol, order_type="stop"):
    """给 stress 用：返回跳空缺口的分布参数（用实测 p90/worst 校准 sd）"""
    m = load_model().get(symbol, {}).get(order_type)
    if m and m.get("calibrated") and m.get("p90_atr"):
        return m["p90_atr"], m.get("worst_atr", m["p90_atr"] * 1.5), True
    return None, None, False
