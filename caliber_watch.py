# -*- coding: utf-8 -*-
"""caliber_watch.py — 口径对齐命令（只读 / 不裁决 / 不改判定 / 不进评级）

用途（v2.27.21 新增命令 `ni.py caliber`）：
  把「技术指标评级」与「bottom_watch 探底企稳观察」两侧的数据源、字段、
  计算公式、回看窗口摊开列在同一屏，解释为什么同一天两份产出会给出
  不同的量仓方向与数值。**只做口径对齐，不裁决谁准、不改任何判定。**

铁律：
  · 两份只读展示、互不背书；不可用一方解释或证伪另一方
  · 不产买卖信号、不调权重、不碰 technicals.py / 评级层
  · 不写 data/fund/term/、hist/、receipt/、receipt_hist/
  · 零依赖（只用标准库 + 可选 import bottom_watch）、不联网、不下单

用法：
  python ni.py caliber --do show
  python ni.py caliber --do compare --bars .\\data\\history\\NI0.csv --save
  # 也可独立运行（不依赖 ni.py）：
  python caliber_watch.py --do show
  python caliber_watch.py --do compare --bars .\\data\\history\\NI0.csv --days 10
"""
from __future__ import annotations
import argparse, json, os, sys

VERSION = "1.0.0"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "data", "caliber")
W = 76
LINE = "=" * W
THIN = "-" * W

# ---------------------------------------------------------------- 静态口径表
# 每行：(字段, 评级侧, bottom_watch 侧, 差异性质)
# 评级侧公式取自 technicals.py::score_vol / prep / atr；
# bottom_watch 侧取自 calc_ind / judge / oi_quadrant。
# 本表只做「摊开对齐」，不修改两侧任何一行代码。
CALIBER = [
    ("数据来源",
     "bars.load → technicals.prep(rows)；连续合约 NI0 日线",
     "--bars 指定；load_bars() 按列名别名识别",
     "同源但入口不同"),
    ("日线文件",
     "data/history/NI0.csv（默认）",
     "--bars 传入的路径（默认同上）",
     "可指向同一份"),
    ("列格式",
     "date,open,high,low,close,settle,volume,oi",
     "date,open,high,low,close,volume,oi（别名识别含 settle 容错）",
     "评级侧多一列结算价"),
    ("持仓量字段",
     'prep(): _f(r.get("oi")) or 0.0',
     "OI_ALIASES 命中的列；6/7 列无表头按 POSITIONAL_6 映射",
     "字段名口径不同"),
    ("仓变公式",
     "(oi_now − oi[−5]) / oi[−5] × 100",
     "(oi_t / oi_{t−1} − 1) × 100",
     "★回看窗口 5 日 vs 1 日"),
    ("价格方向",
     "p_chg = (px − c[−5]) / c[−5] × 100，取正负",
     "close_t ≥ close_{t−1} 判 up / down",
     "★回看窗口 5 日 vs 1 日"),
    ("量比公式",
     "vr = vnow / sma(v, 5)（含当日的 5 日均量）",
     "vol[i] / mean(vol[i−5:i])（不含当日的前 5 日均量）",
     "是否含当日"),
    ("象限阈值",
     "score_vol 按 oi_chg / p_chg 的正负号判，无噪声带",
     "单日 ±2% 噪声带（TH.oi_up / oi_down）",
     "★评级侧无噪声带"),
    ("ATR",
     "Wilder14（atr_real.json / ATR 库）",
     "14 日 TR 简单算术均值（calc_ind）",
     "平滑算法不同"),
    ("判定输出",
     "8 维加权总分 −100~+100 → 看空/看多 + 置信度",
     "L1 预警 / L2 结构 / L3 确认 三条计数线 + 量仓象限",
     "描述体系不同"),
    ("量仓否决",
     "无（量能持仓只是 0.090 权重的一维，评分在 −60 封顶）",
     "价跌仓增 + 真实持仓 + 三日累计增仓 → VETO 压级到 L1",
     "机制不同"),
]

NOT_BACKING = (
    "两份只读展示、互不背书：结论层可并列参考，细节层不可互相解释或证伪；"
    "要合并解释必须先统一口径，且仍需过样本外 + Bonferroni。"
)


def _load_bw():
    """可选加载 bottom_watch（同目录）。缺模块时 show 仍可用，compare 才需要。"""
    try:
        import bottom_watch as BW
        return BW
    except Exception as e:
        return e


def runtime_probe():
    """只读探测：文件/目录是否存在，模块能否 import。不联网、不写盘。"""
    daily = os.path.join(HERE, "data", "history", "NI0.csv")
    if not os.path.isfile(daily):
        alt = os.path.join(HERE, "NI0.csv")
        if os.path.isfile(alt):
            daily = alt  # 沙盒/备用布局，用户本机仍走正式路径
    items = [
        ("评级日线", daily),
        ("评级缓存", os.path.join(HERE, "data", "atr_real.json")),
        ("仓单逐日序列", os.path.join(HERE, "data", "fund", "receipt")),
        ("仓单回填序列", os.path.join(HERE, "data", "fund", "receipt_hist")),
        ("期限结构逐日", os.path.join(HERE, "data", "fund", "term")),
        ("bottom_watch 产物", os.path.join(HERE, "data", "bottom_watch")),
    ]
    out = []
    for name, p in items:
        if os.path.isdir(p):
            out.append((name, p, "目录存在 %d 项" % len(os.listdir(p))))
        elif os.path.isfile(p):
            out.append((name, p, "文件存在 %d 字节" % os.path.getsize(p)))
        else:
            out.append((name, p, "不存在"))
    return out


def render_show(sym):
    L = []
    ap = L.append
    ap(LINE)
    ap("  口径对齐 · 评级侧 vs bottom_watch 侧（只读，不改判定）")
    ap(THIN)
    ap(f"  品种 {sym}   version {VERSION}   命令 ni.py caliber --do show")
    ap(THIN)
    ap("  【口径清单】")
    for field, rating, bw, kind in CALIBER:
        ap(f"  ▸ {field}   差异：{kind}")
        ap(f"      评级侧    {rating}")
        ap(f"      bottom_w  {bw}")
    ap(THIN)
    ap("  ★ 关键结论（可读源码核对，非推测）")
    ap("    两侧并非「两套持仓序列」：用的是同一份 oi 列，")
    ap("    差别在 score_vol 的回看窗口 = 5 日，bottom_watch = 1 日。")
    ap("    因此同一天可以同时出现「评级 5 日增仓 + bottom 单日减仓」，")
    ap("    也会出现「评级价跌(5日) + bottom 价涨(单日)」——不是谁算错。")
    ap(THIN)
    ap("  【运行时只读探测】")
    for name, p, st in runtime_probe():
        ap(f"    {name:<14} {st}")
    bw = _load_bw()
    ap(f"    bottom_watch 模块  " +
       (f"可 import（version {bw.VERSION}）" if not isinstance(bw, Exception)
        else f"不可用（{type(bw).__name__}）"))
    ap(THIN)
    ap("  【铁律】")
    for s in _wrap(NOT_BACKING, 70):
        ap("    " + s)
    ap("    · 本命令只摊开口径，不裁决谁准、不改阈值、不改判定、不进评级")
    ap("    · 不显著 → 只展示，不进评级；先验后接")
    ap(LINE)
    return "\n".join(L)


def _wrap(s, n):
    out = []
    while len(s) > n:
        cut = s.rfind("；", 0, n + 1)
        cut = cut + 1 if cut > 0 else n
        out.append(s[:cut])
        s = s[cut:]
    if s:
        out.append(s)
    return out


# ---------------------------------------------------------------- 5日口径复刻
# 只按 technicals.score_vol 的公式「算数展示」，不调用 technicals、
# 不产生评分、不参与任何判定。用于说明差异来源，不是第二套实现。
def rating_5d(bars, i):
    """返回 (oi_chg5, p_chg5, vr_rating)；数据不足返回 None 占位。"""
    if i < 5:
        return None, None, None
    try:
        oi_now = float(bars[i].get("oi") or 0)
        oi_prev = float(bars[i - 5].get("oi") or 0)
        c_now = float(bars[i]["close"])
        c_prev = float(bars[i - 5]["close"])
        v = [float(b.get("volume") or 0) for b in bars[i - 4:i + 1]]
        vma5 = sum(v) / 5.0
        vr = (float(bars[i].get("volume") or 0) / vma5) if vma5 > 0 else None
        oi5 = (oi_now - oi_prev) / oi_prev * 100 if oi_prev > 0 else None
        p5 = (c_now - c_prev) / c_prev * 100 if c_prev > 0 else None
        return oi5, p5, vr
    except (TypeError, ValueError, KeyError, ZeroDivisionError):
        return None, None, None


def bw_1d(bars, i):
    """单日口径（bottom_watch.oi_quadrant 同口径），只算数不判定。"""
    if i < 1:
        return None, None, None
    try:
        oi_t = float(bars[i].get("oi") or 0)
        oi_p = float(bars[i - 1].get("oi") or 0)
        c_t = float(bars[i]["close"])
        c_p = float(bars[i - 1]["close"])
        oi1 = (oi_t / oi_p - 1) * 100 if oi_p > 0 else None
        p1 = (c_t / c_p - 1) * 100 if c_p > 0 else None
        v = [float(b.get("volume") or 0) for b in bars[i - 5:i]]
        vma = sum(v) / len(v) if v else None
        vr = (float(bars[i].get("volume") or 0) / vma) if vma and vma > 0 else None
        return oi1, p1, vr
    except (TypeError, ValueError, KeyError, ZeroDivisionError):
        return None, None, None


def _qname(pdir, odir, th_up=2.0, th_dn=-2.0):
    """按 bottom_watch 的 2% 噪声带还原象限名，仅用于并排展示。"""
    if odir is None:
        return "—"
    od = "up" if odir > th_up else ("down" if odir < th_dn else "flat")
    if od == "flat":
        return "价量平淡"
    pd = "down" if (pdir is not None and pdir < 0) else "up"
    return ("价跌仓增" if pd == "down" and od == "up" else
            "价跌仓减" if pd == "down" else
            "价涨仓增" if od == "up" else "价涨仓减")


def compare_rows(bars, days=10):
    """最近 N 日两侧口径并排（纯算数，无判定）。"""
    out = []
    for i in range(max(5, len(bars) - days), len(bars)):
        o5, p5, v5 = rating_5d(bars, i)
        o1, p1, v1 = bw_1d(bars, i)
        out.append({
            "date": bars[i].get("date"),
            "close": bars[i].get("close"),
            # 评级侧：5 日
            "rating_oi_chg": o5, "rating_p_chg": p5, "rating_vr": v5,
            "rating_quad": _qname(p5, o5, 0.0, 0.0),
            # bottom_watch 侧：单日
            "bw_oi_chg": o1, "bw_p_chg": p1, "bw_vr": v1,
            "bw_quad": _qname(p1, o1),
            "oi_dir_conflict": bool(o5 is not None and o1 is not None and
                                   ((o5 > 2 and o1 < -2) or (o5 < -2 and o1 > 2))),
            "px_dir_conflict": bool(p5 is not None and p1 is not None and
                                   p5 * p1 < 0),
        })
    return out


def render_compare(sym, src, rows, as_of=None):
    L = []
    ap = L.append
    ap(LINE)
    ap("  口径对齐 · 同日并排复核（只读，不裁决）")
    ap(THIN)
    ap(f"  品种 {sym}   数据源 {src}")
    ap(f"  区间 {rows[0]['date'] if rows else '—'} → "
       f"{rows[-1]['date'] if rows else '—'}   {len(rows)} 根   "
       f"截止 {as_of or '最新'}")
    ap(THIN)
    ap("  【两侧公式】")
    ap("    评级侧(5日)  oi_chg=(oi−oi[-5])/oi[-5]；p_chg=(c−c[-5])/c[-5]")
    ap("    bottom(单日) oi_chg=oi/oi[-1]−1；p_chg=c/c[-1]−1")
    ap("    象限名仅作方向示意：评级侧按正负号（无噪声带），")
    ap("    bottom 侧按 ±2% 单日噪声带（TH.oi_up / oi_down）")
    ap(THIN)
    ap("  【最近 N 日并排】")
    ap(f"    {'日期':<12}{'收盘':>9}  {'评级仓变5d':>11}{'评级方向':>9}"
       f"{'bottom仓变1d':>13}{'bottom方向':>11}  冲突")
    for r in rows:
        f = lambda x, suf="%": ("—" if x is None else f"{x:+.2f}{suf}")
        flag = ("仓向+价向" if r["oi_dir_conflict"] and r["px_dir_conflict"] else
                "仓向" if r["oi_dir_conflict"] else
                "价向" if r["px_dir_conflict"] else "—")
        ap(f"    {str(r['date']):<12}{r['close']:>9.0f}  "
           f"{f(r['rating_oi_chg']):>11}{r['rating_quad']:>9}"
           f"{f(r['bw_oi_chg']):>13}{r['bw_quad']:>11}  {flag}")
    ap(THIN)
    n_oi = sum(1 for r in rows if r["oi_dir_conflict"])
    n_px = sum(1 for r in rows if r["px_dir_conflict"])
    ap(f"  冲突统计  仓变方向相反 {n_oi}/{len(rows)} 根；"
       f"价格方向相反 {n_px}/{len(rows)} 根")
    ap("  ★ 差异来源：回看窗口 5 日 vs 1 日（同一份 oi 列），不是数据错误")
    ap("    量比 / ATR 另有算法差异，见 --do show 的口径清单")
    ap(THIN)
    ap("  【铁律】")
    for s in _wrap(NOT_BACKING, 70):
        ap("    " + s)
    ap("    · 本命令不裁决谁准、不改阈值、不改判定、不进评级")
    ap(LINE)
    return "\n".join(L)


def run(a):
    """系统命令入口：ni.py caliber 调用。"""
    do = getattr(a, "do", "show") or "show"
    sym = getattr(a, "symbol", "NI") or "NI"
    if do == "show":
        txt = render_show(sym)
        print(txt)
        if getattr(a, "save", False):
            return _save(sym, "show", txt, {"symbol": sym, "caliber": CALIBER,
                                            "probe": runtime_probe()})
        return 0
    if do != "compare":
        print(f"  未知 --do {do}（可用 show / compare）")
        return 2
    bw = _load_bw()
    if isinstance(bw, Exception):
        print(f"  compare 需要同目录的 bottom_watch.py：{type(bw).__name__}: {bw}")
        return 2
    path = getattr(a, "bars", None) or os.path.join(
        HERE, "data", "history", "NI0.csv")
    raw = bw.load_bars(path)
    bars, oi_src = bw._unwrap(raw)
    if not bars:
        print(f"  日线读不到或字段不足：{path}")
        return 2
    as_of = getattr(a, "as_of", None)
    if as_of:
        bars = [b for b in bars if str(b.get("date") or "")[:10] <= as_of]
    rows = compare_rows(bars, max(1, getattr(a, "days", 10) or 10))
    if not rows:
        print("  可比较样本不足（需至少 6 根）")
        return 2
    txt = render_compare(sym, path, rows, as_of)
    print(txt)
    print(f"  持仓来源 {oi_src}  |  只读，不写 term/ / hist/ / receipt*")
    if getattr(a, "save", False):
        return _save(sym, "compare", txt,
                     {"symbol": sym, "source": path, "oi_src": oi_src,
                      "rows": rows, "as_of": as_of})
    return 0


def _save(sym, do, txt, payload):
    os.makedirs(OUT_DIR, exist_ok=True)
    fn = os.path.join(OUT_DIR, f"caliber_{sym}_{do}.md")
    jf = os.path.join(OUT_DIR, f"caliber_{sym}_{do}.json")
    with open(fn, "w", encoding="utf-8") as f:
        f.write(txt + "\n")
    with open(jf, "w", encoding="utf-8") as f:
        json.dump({"version": VERSION, "do": do, **payload},
                  f, ensure_ascii=False, indent=2, default=str)
    print(f"  报告 → {fn}")
    print(f"  数据 → {jf}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="caliber_watch",
        description="口径对齐：评级侧与 bottom_watch 侧数据源/字段/公式摊开对比（只读）")
    ap.add_argument("--do", default="show", choices=["show", "compare"])
    ap.add_argument("--symbol", default="NI")
    ap.add_argument("--bars", default=None)
    ap.add_argument("--as-of", dest="as_of", default=None)
    ap.add_argument("--days", type=int, default=10)
    ap.add_argument("--save", action="store_true")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
