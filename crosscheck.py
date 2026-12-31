#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""仓位建议交叉验证 · 技术评级侧 vs 交易计划侧（只读，不裁决）

设计约束（与 caliber / bottom_watch 同族）：
  1. 只读：不下单、不写账本、不改配置、不进评级、不动 technicals.py；
  2. 同源：评级侧直接复用 technicals.analyze / tech_ext.confidence，
     计划侧直接复用 engine.build_plan，绝不另写一套口径；
  3. 不裁决谁准：只摊开两侧数字与差异，给「按更保守者」的提示，不给买卖信号；
  4. 仅 --save 时写 data/crosscheck/，且不碰 term/ / hist/ / receipt*；
  5. 仅显示：不显著只展示、不进评级；先验后接。

评级侧「单笔风险按账户 1%~2% 倒推手数」原本只是一行文字，本模块把它
变成可核对的数字（按 cmd_tech 完全相同的参考止损公式），这是唯一新增计算。
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
VERSION = "1.0.0"
LINE = "=" * 76
THIN = "-" * 76

# 评级侧操作参考里的风险预算区间（cmd_tech 原文：1%~2%）
TECH_RISK_LOW = 0.01
TECH_RISK_HIGH = 0.02
WEAK_SIGNAL = 35.0        # |total| < 35 属弱信号
HALF_DIVERGENCE = 0.55    # 分歧度 ≥55% 触发「≤半仓」
DIR_THRESHOLD = 20.0      # total ≥20 / ≤−20 才给方向


# ---------------------------------------------------------------- 评级侧
def tech_side(sym, price=None, atr=None, tf="daily", equity=None):
    """复用 cmd_tech 同源口径，返回评级侧仓位相关字段。"""
    import history as H
    import universe as U
    import technicals as T

    if sym not in U.ALL:
        return {"ok": False, "msg": f"未知品种 {sym}"}
    # 与 ni.py::_main_code 相同的规则：纯字母根代码补 0，含数字原样
    code = sym.upper() if any(c.isdigit() for c in sym) else sym.upper() + "0"
    rows = H.load(code)
    if not rows or len(rows) < 30:
        return {"ok": False, "msg": f"{sym} 日线数据不足（{len(rows) if rows else 0} 根，需 ≥30）"}

    r = T.analyze(rows, price=price, tf=tf)
    if r is None:
        return {"ok": False, "msg": "分析失败：数据不足"}

    px = float(r["price"])
    atrv = float(r["atr"] or 0)
    total = float(r["total"])

    # ---- 置信度（纯读 analyze 结果）----
    # --atr 只覆盖「评级显示的 ATR 值」用于对照，scores/total/adx 仍是
    # analyze 原始结果；明确标出，避免把手动覆盖当成原生口径。
    atr_native = atrv
    atr_manual = False
    if atr is not None and atr > 0 and abs(float(atr) - atrv) > 1e-9:
        atr_manual = True
        atrv = float(atr)

    cf = {"ok": False, "consistency": None, "divergence": None,
          "strength": None, "hint": "", "score": None, "note": "",
          "level": ""}
    try:
        import tech_ext as X
        from datetime import datetime
        last = str(rows[-1].get("date") or "")[:10]
        age = 0
        if last:
            try:
                age = max(0, (datetime.now() - datetime.strptime(last, "%Y-%m-%d")).days)
            except Exception:
                age = 0
        _vr = ((r.get("extra") or {}).get("vol_regime")
               if isinstance(r.get("extra"), dict) else None)
        c = X.confidence(r, _vr, age)
        if c.get("ok"):
            cf = dict(ok=True, consistency=c.get("consistency"),
                      divergence=c.get("divergence"), strength=c.get("strength"),
                      score=c.get("score"), hint=c.get("hint", ""),
                      note=c.get("note", ""), level=c.get("level", ""), age=age)
    except Exception:
        pass

    # ---- 操作参考：与 cmd_tech 逐行同式 ----
    sup, res = T.ma_levels(rows, px, atrv, tf=tf)
    direction = "neutral"
    sl = tp = None
    sl_src = tp_src = ""
    if total >= DIR_THRESHOLD:
        direction = "long"
        if sup:
            sl = sup[0][1] - 0.3 * atrv; sl_src = "最近支撑外 0.3×ATR"
        else:
            sl = px - 1.5 * atrv; sl_src = "现价−1.5×ATR（无支撑位）"
        if res:
            tp = res[0][1] - 0.2 * atrv; tp_src = "最近压力内留缓冲"
        else:
            tp = px + 2.0 * atrv; tp_src = "现价+2.0×ATR（无压力位）"
    elif total <= -DIR_THRESHOLD:
        direction = "short"
        if res:
            sl = res[0][1] + 0.3 * atrv; sl_src = "最近压力外 0.3×ATR"
        else:
            sl = px + 1.5 * atrv; sl_src = "现价+1.5×ATR（无压力位）"
        if sup:
            tp = sup[0][1] + 0.2 * atrv; tp_src = "最近支撑内留缓冲"
        else:
            tp = px - 2.0 * atrv; tp_src = "现价−2.0×ATR（无支撑位）"

    stop_w = abs(sl - px) if sl is not None else None
    # 合约乘数：取自 engine.spec，与 build_plan 同源
    mult = None
    try:
        import engine as E
        mult = float(E.spec(sym, px)["mult"])
    except Exception:
        mult = float((U.ALL.get(sym) or {}).get("mult") or 0) or None

    # 把「1%~2% 倒推手数」变成数字（本模块唯一新增计算）
    qty_low = qty_high = None
    per_lot = None
    if stop_w and mult and equity:
        per_lot = stop_w * mult
        qty_low = int(equity * TECH_RISK_LOW // per_lot)
        qty_high = int(equity * TECH_RISK_HIGH // per_lot)

    return dict(
        ok=True, sym=sym, date=r["date"], price=px, atr=atrv,
        atr_native=atr_native, atr_manual=atr_manual,
        total=total, verdict=r.get("verdict"), bars=r.get("bars"),
        adx=r.get("adx"), cf=cf, direction=direction,
        stop=sl, stop_w=stop_w, stop_w_atr=(stop_w / atrv if atrv else None),
        stop_src=sl_src, target=tp, target_src=tp_src,
        sup=sup, res=res, mult=mult, per_lot=per_lot,
        qty_low=qty_low, qty_high=qty_high,
        weak=(abs(total) < WEAK_SIGNAL),
        half=(cf.get("divergence") is not None
              and cf["divergence"] > HALF_DIVERGENCE),
    )


# ---------------------------------------------------------------- 计划侧
def plan_side(sym, style, side, price, atr, equity):
    """直接复用 engine.build_plan，不另写口径。"""
    import engine as E
    p = E.build_plan(sym, style, side, entry=price, atr=atr, equity=equity)
    if not p.get("ok"):
        return dict(ok=False, style=style, side=side, msg=p.get("msg", "无法生成计划"))
    return dict(
        ok=True, style=style, side=side,
        qty=p["qty"], stop_w=p["stop_w"],
        stop_w_atr=(p["stop_w"] / atr if atr else None),
        stop=p["stop"], target=p["target"], rr=p["rr"],
        r_amt=p["r_amt"], risk_pct=p["risk_pct"],
        margin_pct=p["margin_pct"], notional_x=p["notional_x"],
        max_qty=p["spec"].get("max_qty"),
        soft=list(p.get("soft") or []),
        style_name=p["style_cfg"].get("name", style),
        stop_mult=p["style_cfg"].get("stop_mult"),
        equity=equity, entry=p["entry"],
    )


# ---------------------------------------------------------------- 交叉核对
def compare(tech, plans, equity):
    """生成结构化对照与差异条目。纯函数，不裁决谁准。"""
    diffs = []
    rows = []
    for p in plans:
        d = {"style": p["style"], "side": p["side"], "ok": p.get("ok", False)}
        if not p.get("ok"):
            d["msg"] = p.get("msg")
            rows.append(d)
            diffs.append(f"{p['style']}：计划不可生成（{str(p.get('msg'))[:120]}）")
            continue
        # 止损宽度
        tw = tech.get("stop_w")
        pw = p["stop_w"]
        if tw and pw:
            ratio = pw / tw
            d["stop_ratio"] = ratio
            d["tech_stop_w"] = tw
            d["plan_stop_w"] = pw
            if ratio < 0.9:
                diffs.append(f"{p['style']}：计划止损比评级窄 {(1-ratio)*100:.0f}%，"
                             f"更易被日内噪声扫掉")
            elif ratio > 1.1:
                diffs.append(f"{p['style']}：计划止损比评级宽 {(ratio-1)*100:.0f}%")
            else:
                diffs.append(f"{p['style']}：止损宽度与评级接近（±10% 内）")
        # 手数区间
        lo, hi = tech.get("qty_low"), tech.get("qty_high")
        if lo is not None and hi is not None:
            inside = lo <= p["qty"] <= hi
            d["tech_qty_range"] = [lo, hi]
            d["plan_qty"] = p["qty"]
            d["qty_inside"] = inside
            diffs.append(
                f"{p['style']}：计划 {p['qty']} 手" +
                (f"落在评级 1%~2% 倒推区间 {lo}~{hi} 手内" if inside
                 else f"在评级倒推区间 {lo}~{hi} 手之外"))
        # 半仓约束
        if tech.get("half"):
            d["half_cap_qty"] = max(0, int(p["qty"]) // 2)
            diffs.append(f"{p['style']}：分歧度触发 ≤半仓 → 计划 {p['qty']} 手折半为 {d['half_cap_qty']} 手")
        # 风控硬项
        warns = []
        if p["risk_pct"] > 0.03:
            warns.append(f"单笔风险 {p['risk_pct']*100:.2f}% > 3% 上限")
        if p["margin_pct"] > 0.30:
            warns.append(f"保证金占用 {p['margin_pct']*100:.1f}% > 30%")
        for s in p.get("soft") or []:
            warns.append(str(s)[:110])
        d["warns"] = warns
        rows.append(d)

    # 方向一致性
    dir_ok = None
    if tech.get("direction") in ("long", "short"):
        dir_ok = all(p.get("side") == tech["direction"] for p in plans if p.get("ok"))
        if not dir_ok:
            diffs.append("⚠ 计划方向与评级方向不一致")

    return dict(
        version=VERSION, equity=equity,
        tech=dict(total=tech.get("total"), verdict=tech.get("verdict"),
                  direction=tech.get("direction"), weak=tech.get("weak"),
                  half=tech.get("half"), stop=tech.get("stop"),
                  stop_w=tech.get("stop_w"), stop_w_atr=tech.get("stop_w_atr"),
                  target=tech.get("target"), qty_low=tech.get("qty_low"),
                  qty_high=tech.get("qty_high"),
                  cf=tech.get("cf")),
        rows=rows, diffs=diffs, dir_ok=dir_ok,
        notes=[
            "两侧 ATR / 量比 / 仓位口径本就不同，见 ni.py caliber --do show；"
            "细节层不可互相解释或证伪",
            "评级侧倒推手数按【参考止损】× 合约乘数 × 1%~2% 权益，"
            "不含滑点与保证金上限；计划侧含纪律线、保证金上限与风格预算",
            "本命令只摊开数字与差异，不裁决谁准、不改阈值、不改判定、不进评级",
            "不显著 → 只展示，不进评级；先验后接",
        ],
    )


# ---------------------------------------------------------------- 渲染
def render(tech, plans, res):
    o = [LINE, "  仓位建议交叉验证 · 技术评级 vs 交易计划（只读，不裁决）", THIN]
    cf = tech.get("cf") or {}
    o.append(f"  品种 {tech.get('sym')}   日期 {tech.get('date')}   "
             f"现价 {tech.get('price'):,.0f}   ATR {tech.get('atr'):,.0f}   "
             f"version {VERSION}")
    if tech.get("atr_manual"):
        o.append(f"    ⚠ ATR 手动覆盖（analyze 原生 {tech.get('atr_native'):,.0f} → "
                 f"{tech.get('atr'):,.0f}）：仅用于对齐当日评级显示值，"
                 f"scores/total/adx 仍为原生")
    o.append(THIN)
    o.append("  【评级侧】同源 technicals.analyze + tech_ext.confidence")
    o.append(f"    综合总分 {tech['total']:+.1f} → {tech.get('verdict')}   "
             f"{'⚠ 弱信号（|总分|<35）' if tech.get('weak') else '过 ±35'}"
             f"   方向 {'偏空' if tech['direction']=='short' else '偏多' if tech['direction']=='long' else '中性/观望'}")
    if cf.get("ok"):
        sc = cf.get("score")
        lv = cf.get("level") or "—"
        sc_txt = f"{lv}（{sc*100:.0f}）" if sc is not None else "—"
        o.append(f"    置信度 {sc_txt}   "
                 f"一致性 {cf['consistency']*100:.0f}%  分歧度 {cf['divergence']*100:.0f}%  "
                 f"强度 {cf['strength']*100:.0f}%")
        o.append(f"    建议 {cf.get('hint') or '—'}")
    else:
        o.append("    置信度 不可用（有效维度不足 3 个）")
    sl = tech.get("stop")
    if sl is not None:
        o.append(f"    参考止损 {sl:,.0f}  宽 {tech['stop_w']:,.0f} "
                 f"({tech['stop_w_atr']:.2f} ATR) · {tech.get('stop_src')}")
        o.append(f"    目标     {tech['target']:,.0f} · {tech.get('target_src')}")
        if tech.get("qty_low") is not None:
            o.append(f"    按 1%~2% 倒推手数 {tech['qty_low']}~{tech['qty_high']} 手"
                     f"（每手风险 {tech['per_lot']:,.0f} 元，含乘数 {tech.get('mult')}）")
    else:
        o.append("    方向：中性/观望 —— 评级侧不给仓位参考")
    if tech.get("half"):
        o.append("    ⚠ 分歧度 ≥55% → 建议 ≤半仓；等一致性回升再动手")

    o.append(THIN)
    o.append("  【计划侧】同源 engine.build_plan（不另写口径）")
    for p in plans:
        if not p.get("ok"):
            o.append(f"    {p['style']}/{p['side']}  ✕ {p.get('msg')}")
            continue
        o.append(f"    {p['style']} {p['style_name']} / {p['side']}   "
                 f"开仓 {p['qty']} 手  ← 风险预算倒推，硬上限 {p.get('max_qty')} 手")
        o.append(f"      止损宽 {p['stop_w']:,.0f} ({p['stop_w_atr']:.2f} ATR, "
                 f"{p['stop_mult']}×ATR)  止损价 {p['stop']:,.0f}  目标 {p['target']:,.0f}")
        o.append(f"      单笔风险 {p['r_amt']:,.0f} 元 = 账户 {p['risk_pct']*100:.2f}%   "
                 f"保证金占 {p['margin_pct']*100:.1f}%")
        for s in p.get("soft") or []:
            o.append(f"      · 软提示 {s}")
    o.append(THIN)
    o.append("  【交叉核对 · 差异清单】")
    for d in res["diffs"]:
        o.append(f"    · {d}")
    if not res["diffs"]:
        o.append("    （无）")
    if res.get("dir_ok") is False:
        o.append("    ⚠ 方向不一致：不互相背书，按各自口径分别看待")
    o.append(THIN)
    o.append("  【口径与铁律】")
    for n in res["notes"]:
        o.append(f"    · {n}")
    o.append(LINE)
    return "\n".join(o)


# ---------------------------------------------------------------- 落盘
def save(tech, plans, res, text, out_dir=None):
    out_dir = out_dir or os.path.join(HERE, "data", "crosscheck")
    os.makedirs(out_dir, exist_ok=True)
    sym = tech.get("sym", "NI")
    md = os.path.join(out_dir, f"crosscheck_{sym}.md")
    js = os.path.join(out_dir, f"crosscheck_{sym}.json")
    with open(md, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    payload = {"tech": {k: v for k, v in tech.items()
                        if k not in ("sup", "res")},
               "plans": plans, "compare": res}
    with open(js, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, default=str)
    return md, js


# ---------------------------------------------------------------- CLI
def build_parser():
    ap = argparse.ArgumentParser(description="仓位建议交叉验证（只读）")
    ap.add_argument("--symbol", default="NI")
    ap.add_argument("--price", type=float, default=None)
    ap.add_argument("--atr", type=float, default=None)
    ap.add_argument("--equity", type=float, default=None)
    ap.add_argument("--style", default="swing", help="单风格（默认 swing）")
    ap.add_argument("--styles", default=None,
                    help="多风格逗号分隔，如 swing,intraday（覆盖 --style）")
    ap.add_argument("--side", default=None, help="不指定则跟随评级方向")
    ap.add_argument("--save", action="store_true", help="仅此时写 data/crosscheck/")
    ap.add_argument("--quiet", action="store_true")
    return ap


def run(a):
    try:
        import engine as E
    except ImportError:
        return ("  ✕ 找不到 engine.py：crosscheck.py 需放在项目根目录"
                "（与 ni.py 同级），或由 ni.py crosscheck 调用",
                dict(ok=False), [], None)
    if a.equity is not None:
        equity = float(a.equity)
    else:
        try:
            equity = float((E.load_config() or {}).get("equity") or E.DEFAULT_EQUITY)
        except Exception:
            equity = float(E.DEFAULT_EQUITY)
    tech = tech_side(a.symbol.upper(), price=a.price, atr=a.atr, equity=equity)
    if not tech.get("ok"):
        return f"  ✕ {tech.get('msg')}\n  先跑：ni.py history --do update --symbol {a.symbol.upper()}", tech, [], None
    side = a.side or (tech["direction"] if tech["direction"] in ("long", "short") else "long")
    styles = [s.strip() for s in (a.styles or a.style).split(",") if s.strip()]
    plans = [plan_side(tech["sym"], st, side, tech["price"], tech["atr"], equity)
             for st in styles]
    res = compare(tech, plans, equity)
    return render(tech, plans, res), tech, plans, res


def main(argv=None):
    a = build_parser().parse_args(argv)
    text, tech, plans, res = run(a)
    if not a.quiet:
        print(text)
    if a.save and tech.get("ok"):
        md, js = save(tech, plans, res, text)
        print(f"  报告 → {md}")
        print(f"  数据 → {js}")
    print("  ⚠ 只摊开数字与差异，不裁决、不进评级、不改判定")
    return 0


if __name__ == "__main__":
    sys.exit(main())
