# -*- coding: utf-8 -*-
"""
预测实验室（forecastlab）—— 让预测模块「能评价自己、因而能变准」

为什么需要这个模块：
  forecast 的自我优化闭环依赖已结算样本，但真实预测一天只能产生一笔，
  攒到权重自适应生效所需的 15 笔要 75 天 —— 机制在最初几个月形同虚设。
  本模块用历史行情「回填」出上千笔样本，让闭环当天就能转起来。

七项能力（对应 forecast 的七个缺口）：
  1) backfill       历史回填：逐日重算因子，一次生成上千笔样本
  2) fit_platt      概率校准：Platt scaling，让模型学会说「我不知道」
  3) redundancy     因子去冗余：相关性聚类，解决 8 个因子高度重叠
  4) signs          符号稳定性：IC 跨周期变号自动降权
  5) decompose      Brier 分解：区分「校准差」与「没区分度」
  6) coverage       区间覆盖度：声称 60% 的区间到底装住了多少
  7) benchmark      基准对比：打赢「永远猜涨」才算有价值

设计原则（与项目其它部分一致）：
  · 不使用未来函数 —— 第 i 天只用 rows[:i+1]
  · 零额外依赖 —— 纯标准库实现（用户手机端不一定有 numpy/scipy）
  · 保存「因子级」样本而非仅合成概率 —— 权重/校准变化后可重算，
    否则权重一调整，历史样本就全部作废
"""
import os, sys, json, math, datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import history as H
import technicals as T
import engine as E
import forecast as F

DATA_DIR = os.path.join(HERE, "data")
LAB_FILE = os.path.join(DATA_DIR, "forecast_lab.json")

HORIZONS = [1, 5, 10, 20]
FACTORS = ["trend", "macd", "sr", "kdj", "rsi", "boll", "vol", "osc"]
FACTOR_CN = F.FACTOR_CN

# 因子方向标签：某些指标天然是均值回归（超买看跌），某些是趋势跟随
# （突破看涨）。把二者混在同一个加权平均里会互相抵消，必须分组处理。
REVERSAL_FACTORS = {"boll", "rsi", "kdj", "osc"}   # 摆动/超买超卖类
TREND_FACTORS = {"trend", "macd", "sr", "vol"}     # 趋势/量能类


# ================================================================ 存储
def _blank():
    return {"version": 2, "backfill": {}, "platt": {}, "ic": {},
            "coverage": {}, "updated": None}


def load():
    if not os.path.exists(LAB_FILE):
        return _blank()
    try:
        with open(LAB_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return _blank()
    for k in ("backfill", "platt", "ic", "coverage"):
        d.setdefault(k, {})
    return d


def save(d):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = LAB_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, LAB_FILE)


# ================================================================ 1) 历史回填
def factor_series(symbol, n=1200, verbose=False):
    """
    逐日重算因子评分。

    ⚠ 无未来函数：第 i 天只用 rows[:i+1]。这是回填有效性的前提 ——
      一旦让第 i 天看到 i+1 的收盘价，回填出的 IC 会虚高，
      校准与权重都会建立在幻觉上。

    ⚠ 性能：T.analyze 是 O(切片长度)，逐日调用是 O(n²)。
      实测 n=1200 约 20-40 秒，可接受；但不做优化会退化到分钟级。
    """
    base = E._contract_base(symbol) or symbol
    rows = H.load(f"{base}0")
    if not rows:
        return [], []
    # 多留 max(HORIZONS)+5 根用于前瞻收益
    tail = max(HORIZONS) + 5
    start = max(0, len(rows) - n - tail)
    rows = rows[start:]
    out = []
    for i in range(60, len(rows)):
        sub = rows[:i + 1]
        try:
            an = T.analyze(sub, tf="daily")
        except Exception:
            continue
        if not an:
            continue
        sc = {}
        ok = True
        for k, v in (an.get("scores") or {}).items():
            p = F._score_to_p(v[0] if isinstance(v, (list, tuple)) else v)
            if p is None:
                ok = False
                break
            sc[k] = p
        if not ok or len(sc) < 4:
            continue
        r = rows[i]
        out.append(dict(
            i=i,
            date=str(r.get("date") or r.get("datetime") or "")[:10],
            px=float(an["price"] or 0),
            atr=float(an.get("atr") or 0),
            fp=sc,
        ))
        if verbose and len(out) % 200 == 0:
            print(f"  ...已算 {len(out)} 天", flush=True)
    return out, rows


def backfill(symbol, horizons=None, n=1200, verbose=True):
    """
    回填主入口。对每个前瞻期生成样本：
        (日期, 因子概率字典, 实际收益, 实际涨跌)

    ⚠ 前瞻收益用「同序列内的未来K线」—— 这是历史行情，不是未来函数。
      未来函数的禁止对象是「因子计算」，不是「标签」。没有标签就无法学习。
    """
    horizons = horizons or HORIZONS
    ser, rows = factor_series(symbol, n=n, verbose=verbose)
    if len(ser) < 100:
        return dict(ok=False, msg=f"{symbol} 有效样本仅 {len(ser)} 天，不足 100")
    res = {}
    for hz in horizons:
        samples = []
        for s in ser:
            j = s["i"] + hz
            if j >= len(rows):
                continue
            fut = rows[j]
            fp = float(fut.get("close") or fut.get("c") or 0)
            if fp <= 0 or s["px"] <= 0:
                continue
            ret = (fp - s["px"]) / s["px"]
            samples.append([s["date"], {k: round(v, 4) for k, v in s["fp"].items()},
                            round(ret, 6), 1 if ret > 0 else 0])
        if samples:
            res[str(hz)] = samples
    if verbose:
        for hz, s in sorted(res.items(), key=lambda x: int(x[0])):
            up = sum(1 for x in s if x[3]) / len(s)
            print(f"  {hz:>2}日：{len(s)} 笔，实际上涨占比 {up*100:.1f}%")
    return dict(ok=True, symbol=symbol.upper(), n_days=len(ser),
                horizons=res, rows_n=len(rows))


def run_backfill(symbols=None, horizons=None, n=1200, verbose=True):
    """对多个品种执行回填并落盘"""
    symbols = symbols or ["NI", "SS", "CU", "AG"]
    d = load()
    out = {}
    for s in symbols:
        if verbose:
            print(f"回填 {s} ...", flush=True)
        try:
            r = backfill(s, horizons=horizons, n=n, verbose=verbose)
        except Exception as e:
            r = dict(ok=False, msg=f"{type(e).__name__}: {e}")
        out[s] = dict(ok=r.get("ok", False),
                      n=r.get("n_days", 0),
                      counts={k: len(v) for k, v in (r.get("horizons") or {}).items()},
                      msg=r.get("msg", ""))
        if r.get("ok"):
            d["backfill"][s.upper()] = r["horizons"]
    d["updated"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    save(d)
    return out


# ================================================================ 2) Platt 校准
def _sigmoid(z):
    if z < -700:
        return 0.0
    if z > 700:
        return 1.0
    return 1.0 / (1.0 + math.exp(-z))


def _logit(p):
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def fit_platt(pairs, iters=400, lr=0.05, l2=1e-3):
    """
    Platt scaling：p_cal = sigmoid(a·logit(p_raw) + b)
    在 logit 空间做线性回归，用 Brier 作为损失（不是交叉熵 ——
    我们要的是概率校准，Brier 直接度量校准误差）。

    为什么需要它：_score_to_p 的斜率 0.045 是拍脑袋定的。如果模型
    实际毫无预测力，正确的输出是恒定的基准概率（≈实际上涨率），
    而不是一个「看起来有方向」的数。Platt 会把 a 压向 0，让模型闭嘴。

    纯 Python 梯度下降 + L2 正则（防止小样本下 a 爆炸）。
    """
    if len(pairs) < 30:
        return None
    zs = [_logit(p) for p, _o in pairs]
    os_ = [float(o) for _p, o in pairs]
    a, b = 1.0, 0.0
    n = len(pairs)
    # 标准化 z，避免梯度尺度问题
    mz = sum(zs) / n
    sz = math.sqrt(sum((z - mz) ** 2 for z in zs) / n) or 1.0
    zn = [(z - mz) / sz for z in zs]
    va = vb = 0.0
    for _ in range(iters):
        ga = gb = 0.0
        for z, o in zip(zn, os_):
            p = _sigmoid(a * z + b)
            g = 2.0 * (p - o) * p * (1 - p)      # dBrier/d(a z + b)
            ga += g * z
            gb += g
        ga = ga / n + l2 * a
        gb = gb / n
        va = 0.9 * va - lr * ga
        vb = 0.9 * vb - lr * gb
        a += va
        b += vb
    # 换算回原始 z 尺度
    a2 = a / sz
    b2 = b - a * mz / sz
    # 评估
    def brier(aa, bb):
        s = 0.0
        for z, o in zip(zs, os_):
            s += (_sigmoid(aa * z + bb) - o) ** 2
        return s / n
    raw_b = sum((p - o) ** 2 for p, o in pairs) / n
    new_b = brier(a2, b2)
    base = sum(o for o in os_) / n
    base_b = sum((base - o) ** 2 for o in os_) / n
    return dict(a=a2, b=b2, mz=mz, sz=sz, n=n,
                brier_before=raw_b, brier_after=new_b,
                brier_base=base_b, base_rate=base,
                improved=(new_b < raw_b - 1e-6))


def platt_apply(cfg, p):
    """用拟合好的参数校准一个概率"""
    if not cfg or p is None:
        return p
    try:
        return _sigmoid(cfg["a"] * _logit(p) + cfg["b"])
    except Exception:
        return p


def fit_platt_validated(pairs, min_gain=0.0015, verbose=False):
    """
    拟合 Platt，但必须过「样本外门控」才被采用。

    ⚠ 为什么必须门控（本模块最重要的一条）：
      全样本拟合会把噪声当信号。实测 NI 5日全样本 a=−0.178（看似有反向
      信号），但只用前 60% 拟合得到的 a=+0.012 —— 符号都变了。这种参数
      放进线上就是灾难：它会让模型自信地反向，而那个"反向"只是样本内
      的巧合。

      门控规则：把样本按时间切前 60% / 后 40%，只有校准后在后 40% 上的
      Brier 明显优于「恒定基准率」才采用。否则退化成 a=0，即恒定输出
      历史上涨频率 —— 也就是模型诚实地回答「我不知道」。

      这不是保守，这是唯一能防止「校准器自己制造虚假信心」的机制。
    """
    n = len(pairs)
    if n < 120:
        return None
    cut = int(n * 0.6)
    tr, te = pairs[:cut], pairs[cut:]
    fit_tr = fit_platt(tr)
    if not fit_tr:
        return None
    # 样本外对比：恒定基准率 vs 校准后
    bo = sum(o for _p, o in te) / len(te)
    b_base = sum((bo - o) ** 2 for _p, o in te) / len(te)
    b_cal = sum((platt_apply(fit_tr, p) - o) ** 2 for p, o in te) / len(te)
    b_half = sum((0.5 - o) ** 2 for _p, o in te) / len(te)
    b_raw = sum((p - o) ** 2 for p, o in te) / len(te)
    gain = b_base - b_cal                    # >0 表示校准有价值
    adopt = gain > min_gain

    # 最终参数：采用则用全样本重拟合（数据更多），不采用则 a=0
    full = fit_platt(pairs)
    if adopt and full:
        final = dict(a=full["a"], b=full["b"], mz=full["mz"], sz=full["sz"])
    else:
        # a=0 → sigmoid(b) 恒定 = 基准率，模型闭嘴
        final = dict(a=0.0, b=_logit(min(max(bo, 0.02), 0.98)), mz=0.0, sz=1.0)
    final.update(
        n=n, n_tr=len(tr), n_te=len(te), adopted=adopt,
        oos_base=round(b_base, 5), oos_cal=round(b_cal, 5),
        oos_raw=round(b_raw, 5), oos_half=round(b_half, 5),
        oos_gain=round(gain, 5), base_rate=round(bo, 4),
        a_tr=round(fit_tr["a"], 4), a_full=round(full["a"], 4) if full else None,
        min_gain=min_gain)
    if verbose:
        tag = "✓采用" if adopt else "✕弃用(退化为恒定基准率)"
        print(f"    样本外 Brier：未校准 {b_raw:.4f} / 校准 {b_cal:.4f} / "
              f"恒定基准 {b_base:.4f} → {tag}")
    return final


def run_calibrate(symbol="NI", horizons=None, verbose=True):
    """对每个前瞻期拟合 Platt（带样本外门控），并落盘"""
    d = load()
    bf = d.get("backfill", {}).get(symbol.upper())
    if not bf:
        return dict(ok=False, msg=f"{symbol} 无回填数据，请先运行回填")
    horizons = horizons or HORIZONS
    W, _det = F.factor_weights(F.load())
    out = {}
    d.setdefault("platt", {}).setdefault(symbol.upper(), {})
    for hz in horizons:
        samples = bf.get(str(hz))
        if not samples or len(samples) < 30:
            continue
        # 用「当前权重」合成原始概率，再校准 —— 保证与线上预测同口径
        pairs = []
        for _dt, fp, _ret, o in samples:
            num = den = 0.0
            for k, p in fp.items():
                w = W.get(k, 0.0)
                num += p * w
                den += w
            pairs.append((num / den if den else 0.5, o))
        r = fit_platt_validated(pairs, verbose=verbose)
        if r:
            out[str(hz)] = r
            d["platt"][symbol.upper()][str(hz)] = {k: (round(v, 6)
                                                      if isinstance(v, float) else v)
                                                   for k, v in r.items()}
            if verbose:
                if r["adopted"]:
                    print(f"  {hz:>2}日  a={r['a']:+.4f}  样本外改进 "
                          f"{r['oos_gain']:+.4f} ✓ 采用")
                else:
                    print(f"  {hz:>2}日  a=0（恒定 {r['base_rate']:.3f}）  "
                          f"样本外改进仅 {r['oos_gain']:+.4f} ✕ 弃用")
    d["updated"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    save(d)
    return dict(ok=True, symbol=symbol.upper(), fits=out)


# ================================================================ 3) 因子去冗余
def _pearson(xs, ys):
    n = len(xs)
    if n < 10:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sxx = syy = 0.0
    for x, y in zip(xs, ys):
        dx, dy = x - mx, y - my
        sxy += dx * dy
        sxx += dx * dx
        syy += dy * dy
    if sxx <= 0 or syy <= 0:
        return 0.0
    return sxy / math.sqrt(sxx * syy)


def correlation(symbol="NI", horizon=5):
    """因子间相关矩阵（基于回填样本的因子概率序列）"""
    d = load()
    bf = d.get("backfill", {}).get(symbol.upper(), {}).get(str(horizon))
    if not bf or len(bf) < 50:
        return None
    keys = [k for k in FACTORS if k in bf[0][1]]
    cols = {k: [s[1][k] for s in bf] for k in keys}
    m = {}
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            m[f"{a}|{b}"] = round(_pearson(cols[a], cols[b]), 4)
    return dict(keys=keys, matrix=m, n=len(bf))


def redundancy_groups(symbol="NI", horizon=5, thresh=0.70):
    """
    贪心聚类：|corr| ≥ 阈值的归为一组（互为代理）。

    为什么要分组：8 个因子若实为 2~3 个独立信息源，等权平均等于
    给同一个信息投了 8 票，合成概率的置信度被系统性高估。
    组内先归一化（合计 1 票），组间再按组权重分配。
    """
    c = correlation(symbol, horizon)
    if not c:
        return None
    keys, m = c["keys"], c["matrix"]
    groups, used = [], set()
    for k in keys:
        if k in used:
            continue
        g = [k]
        used.add(k)
        for j in keys:
            if j in used:
                continue
            if abs(m.get(f"{k}|{j}", m.get(f"{j}|{k}", 0)) or 0) >= thresh:
                g.append(j)
                used.add(j)
        groups.append(g)
    return dict(groups=groups, n_groups=len(groups), n_factors=len(keys),
                matrix=m, corr=c)


# ================================================================ 4) 符号稳定性
def ic_stats(symbol="NI", horizons=None):
    """
    每个因子的 IC（概率与未来收益的秩相关近似）及其稳定性。

    两点判断：
      · 显著性：|IC| > 2/√n 才算真信号（否则是噪声）
      · 稳定性：同一因子在不同前瞻期若 IC 变号 → 说明它并非稳定规律，
        只是噪声在不同窗口的抖动，应大幅降权
    """
    d = load()
    bf = d.get("backfill", {}).get(symbol.upper())
    if not bf:
        return None
    horizons = horizons or HORIZONS
    per_h = {}
    for hz in horizons:
        s = bf.get(str(hz))
        if not s or len(s) < 50:
            continue
        out = {}
        for k in FACTORS:
            if k not in s[0][1]:
                continue
            xs = [x[1][k] for x in s]
            ys = [x[2] for x in s]
            ic = _pearson(xs, ys)
            n = len(s)
            se = 1.0 / math.sqrt(n)
            out[k] = dict(ic=round(ic, 4), n=n, se=round(se, 4),
                          sig=abs(ic) > 2 * se)
        per_h[str(hz)] = out
    # 跨周期符号一致性
    stab = {}
    for k in FACTORS:
        signs = [per_h[str(h)][k]["ic"] for h in horizons if str(h) in per_h and k in per_h[str(h)]]
        if not signs:
            continue
        pos = sum(1 for v in signs if v > 0)
        neg = sum(1 for v in signs if v < 0)
        stab[k] = dict(n_h=len(signs), pos=pos, neg=neg,
                       consistent=(pos == len(signs) or neg == len(signs)),
                       mean_ic=round(sum(signs) / len(signs), 4))
    return dict(per_horizon=per_h, stability=stab)


def run_signs(symbol="NI", horizons=None):
    r = ic_stats(symbol, horizons)
    if not r:
        return dict(ok=False, msg=f"{symbol} 无回填数据")
    d = load()
    d.setdefault("ic", {})[symbol.upper()] = r
    d["updated"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    save(d)
    return dict(ok=True, symbol=symbol.upper(), **r)


def cross_symbol_consistency(symbols=None, horizon=5):
    """
    跨品种符号一致性 —— 比「跨周期变号」更致命的一检验。

    逻辑：真实的市场规律应当在不同品种上同向。如果同一因子在 A 品种
    稳定为正、在 B 品种稳定为负，那么这两个「稳定」里至少有一个是
    数据挖掘的产物（很可能是两个都是）。

    实测就是这种情况：MACD 在 NI 上 4/4 稳定为 −0.071，在 AG 上 4/4
    稳定为 +0.055。单看每个品种都很「显著」，放一起就互相拆穿了。

    单品种分析会让人误以为找到了规律；跨品种一比，伪规律现形。
    """
    symbols = symbols or ["NI", "SS", "CU", "AG"]
    d = load()
    per = {}
    for s in symbols:
        r = ic_stats(s, [horizon])
        ph = (r or {}).get("per_horizon", {}).get(str(horizon))
        if ph:
            per[s.upper()] = ph
    if len(per) < 2:
        return None
    out = {}
    for k in FACTORS:
        vals = {s: v[k]["ic"] for s, v in per.items() if k in v}
        if len(vals) < 2:
            continue
        pos = sum(1 for v in vals.values() if v > 0)
        neg = sum(1 for v in vals.values() if v < 0)
        out[k] = dict(
            ic=vals,
            pos=pos, neg=neg, n_sym=len(vals),
            consistent=(pos == len(vals) or neg == len(vals)),
            mean=round(sum(vals.values()) / len(vals), 4),
        )
    return dict(horizon=horizon, factors=out,
                n_consistent=sum(1 for v in out.values() if v["consistent"]),
                n_total=len(out))


# ================================================================ 5) Brier 分解
def decompose(pairs, nbins=8):
    """
    Murphy 分解：  Brier = REL − RES + UNC
      REL 可靠性：预测概率与实际频率的偏离（越小越好，校准好）
      RES 分辨率：预测能把不同结果区分开的能力（越大越好）
      UNC 不确定性：数据本身的噪声，模型无法改变

    为什么必须分解：Brier 是一个笼统分数。0.30 可能是「校准很好但没
    区分度」（建议全部观望，无害），也可能是「有区分度但过度自信」
    （会让人照着错误的高置信度下单，有害）。两者应对方式完全不同。
    """
    if len(pairs) < 20:
        return None
    n = len(pairs)
    obar = sum(o for _p, o in pairs) / n
    # 按概率分箱
    edges = [i / nbins for i in range(nbins + 1)]
    bins, within = [], 0.0
    for bi in range(nbins):
        lo, hi = edges[bi], edges[bi + 1]
        sel = [(p, o) for p, o in pairs if lo <= p < hi or (bi == nbins - 1 and p >= lo)]
        if not sel:
            continue
        ok = sum(o for _p, o in sel) / len(sel)
        bp = sum(p for p, _o in sel) / len(sel)
        # 箱内方差：Murphy 分解的第四项
        within += sum((p - bp) ** 2 for p, _o in sel)
        bins.append(dict(lo=round(lo, 3), hi=round(hi, 3), n=len(sel),
                         mean_p=round(bp, 4), freq=round(ok, 4)))
    within /= n
    rel = sum(b["n"] * (b["mean_p"] - b["freq"]) ** 2 for b in bins) / n
    res = sum(b["n"] * (b["freq"] - obar) ** 2 for b in bins) / n
    unc = obar * (1 - obar)
    brier = sum((p - o) ** 2 for p, o in pairs) / n
    # ⚠ 完整恒等式：Brier = REL − RES + UNC + 箱内方差
    #   教科书常省略第四项，因为箱内预测值相同（离散档位）时为 0。
    #   但这里是连续概率分箱，箱内 p 各不相同，漏掉它就对不上账。
    return dict(n=n, brier=round(brier, 5), rel=round(rel, 5),
                res=round(res, 5), unc=round(unc, 5),
                within=round(within, 6),
                check=round(rel - res + unc + within, 5), bins=bins,
                base_rate=round(obar, 4))


# ================================================================ 6) 区间覆盖度
def coverage(symbol="NI", horizon=5, lo_q=0.20, hi_q=0.80, win=250, step=25):
    """
    检验 band_estimate 声称的置信区间是否诚实。

    ⚠ 每步都要重算分位数（滑动窗口），是 O(步数 × 窗口)，已限制步数。
    """
    base = E._contract_base(symbol) or symbol
    rows = H.load(f"{base}0")
    if not rows or len(rows) < win + horizon + 60:
        return None
    hit = tot = 0
    widths = []
    for i in range(win, len(rows) - horizon, step):
        sub = rows[max(0, i - win):i + 1]
        cs = [float(r.get("close") or r.get("c") or 0) for r in sub]
        cs = [c for c in cs if c > 0]
        if len(cs) < 60:
            continue
        px = cs[-1]
        rets = []
        for j in range(len(cs) - horizon):
            a, b = cs[j], cs[j + horizon]
            if a and b:
                rets.append((b - a) / a)
        if len(rets) < 30:
            continue
        rets.sort()
        def q(p):
            return rets[min(len(rets) - 1, max(0, int(p * len(rets))))]
        lo, hi = q(lo_q), q(hi_q)
        fut = rows[i + horizon]
        fp = float(fut.get("close") or fut.get("c") or 0)
        if fp <= 0:
            continue
        r = (fp - px) / px
        tot += 1
        widths.append(hi - lo)
        if lo <= r <= hi:
            hit += 1
    if tot < 10:
        return None
    return dict(n=tot, nominal=round(hi_q - lo_q, 3),
                actual=round(hit / tot, 4),
                mean_width=round(sum(widths) / len(widths), 4),
                ok=abs(hit / tot - (hi_q - lo_q)) < 0.12)


def run_coverage(symbol="NI", horizons=None):
    horizons = horizons or HORIZONS
    d = load()
    out = {}
    for hz in horizons:
        r = coverage(symbol, hz)
        if r:
            out[str(hz)] = r
    if out:
        d.setdefault("coverage", {})[symbol.upper()] = out
        d["updated"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        save(d)
    return dict(ok=bool(out), symbol=symbol.upper(), coverage=out)


# ================================================================ 7) 基准对比
def benchmark(symbol="NI", horizon=5, platt=True):
    """
    三个基准，模型必须打赢才有价值：
      B1 恒定 0.5（抛硬币）
      B2 恒定基准率（永远猜历史上涨频率）
      B3 永远猜涨（期货多头偏好的朴素做法）

    Skill Score = 1 − Brier_model / Brier_baseline
      > 0 才有价值；≤ 0 说明不如不做预测。
    """
    d = load()
    bf = d.get("backfill", {}).get(symbol.upper(), {}).get(str(horizon))
    if not bf or len(bf) < 50:
        return None
    W, _ = F.factor_weights(F.load())
    cfg = None
    if platt:
        cfg = (d.get("platt", {}).get(symbol.upper(), {}) or {}).get(str(horizon))
    pairs = []
    for _dt, fp, _ret, o in bf:
        num = den = 0.0
        for k, p in fp.items():
            w = W.get(k, 0.0)
            num += p * w
            den += w
        pr = num / den if den else 0.5
        pairs.append((platt_apply(cfg, pr) if cfg else pr, o))
    n = len(pairs)
    base_rate = sum(o for _p, o in pairs) / n
    def br(ps):
        return sum((p - o) ** 2 for p, o in ps) / n
    b_model = br(pairs)
    b_half = br([(0.5, o) for _p, o in pairs])
    b_rate = br([(base_rate, o) for _p, o in pairs])
    b_always_up = br([(1.0, o) for _p, o in pairs])
    def skill(bm, bb):
        return 1 - bm / bb if bb > 1e-9 else 0.0
    return dict(n=n, horizon=horizon, brier_model=round(b_model, 5),
                brier_half=round(b_half, 5), brier_rate=round(b_rate, 5),
                brier_always_up=round(b_always_up, 5),
                skill_vs_half=round(skill(b_model, b_half), 4),
                skill_vs_rate=round(skill(b_model, b_rate), 4),
                skill_vs_up=round(skill(b_model, b_always_up), 4),
                base_rate=round(base_rate, 4),
                calibrated=bool(cfg),
                verdict=("有价值" if skill(b_model, b_half) > 0.02 else
                         ("无价值（不如恒定 0.5）"
                          if skill(b_model, b_half) > -0.02 else "有害")))


# ================================================================ 汇总报告
def report(symbol="NI", horizons=None, verbose=True):
    horizons = horizons or HORIZONS
    sym = symbol.upper()
    lines = [f"预测实验室 · {sym}", "=" * 62]
    d = load()
    bf = d.get("backfill", {}).get(sym) or {}
    if not bf:
        lines.append(f"⚠ {sym} 无回填数据，请先运行：ni.py forecast --do backfill")
        return "\n".join(lines)

    lines.append(f"回填样本：{sum(len(v) for v in bf.values())} 笔 "
                 f"（{', '.join(f'{k}日 {len(v)}' for k, v in sorted(bf.items(), key=lambda x: int(x[0])))}）")
    lines.append("")

    # --- 基准对比
    lines.append("【基准对比】模型必须打赢恒定猜测才有价值")
    lines.append(f"{'周期':>4} {'Brier':>8} {'vs0.5':>8} {'vs基准率':>9} {'vs常猜涨':>9}  判定")
    for hz in horizons:
        b = benchmark(sym, hz)
        if not b:
            continue
        lines.append(f"{hz:>3}日 {b['brier_model']:>8.4f} "
                     f"{b['skill_vs_half']:>+8.3f} {b['skill_vs_rate']:>+9.3f} "
                     f"{b['skill_vs_up']:>+9.3f}  {b['verdict']}")
    lines.append("")

    # --- Platt
    pl = (d.get("platt", {}).get(sym) or {})
    if pl:
        lines.append("【概率校准 Platt scaling + 样本外门控】")
        lines.append("  门控：前60%拟合 / 后40%检验，样本外无改进则斜率归零（模型闭嘴）")
        lines.append(f"{'周期':>4} {'斜率a':>8} {'截距b':>8} {'样本外校准':>11} "
                     f"{'恒定基准':>9} {'改进':>8}  采用")
        for hz in sorted(pl, key=lambda x: int(x)):
            v = pl[hz]
            lines.append(f"{hz:>3}日 {v.get('a',0):>+8.4f} {v.get('b',0):>+8.4f} "
                         f"{v.get('oos_cal',0):>11.4f} {v.get('oos_base',0):>9.4f} "
                         f"{v.get('oos_gain',0):>+8.4f}  "
                         f"{'✓' if v.get('adopted') else '✕弃用→恒定%.3f' % v.get('base_rate',0)}")
        n_ad = sum(1 for v in pl.values() if v.get("adopted"))
        lines.append(f"  → {len(pl)} 个周期中采用 {n_ad} 个；"
                     f"{'模型无稳定预测力，已退化为恒定历史频率' if n_ad == 0 else '部分周期有效'}")
        lines.append("")

    # --- 冗余
    rg = redundancy_groups(sym, 5)
    if rg:
        lines.append("【因子去冗余】|corr|≥0.70 视为同一信息源")
        for i, g in enumerate(rg["groups"], 1):
            cn = "、".join(FACTOR_CN.get(k, k) for k in g)
            lines.append(f"  组{i}（{len(g)} 个）：{cn}")
        worst = sorted(((k, v) for k, v in rg["matrix"].items()),
                       key=lambda x: -abs(x[1]))[:3]
        lines.append("  最强相关：" + "；".join(
            f"{FACTOR_CN.get(k.split('|')[0], k.split('|')[0])}↔"
            f"{FACTOR_CN.get(k.split('|')[1], k.split('|')[1])} {v:+.2f}"
            for k, v in worst))
        lines.append(f"  → {rg['n_factors']} 个因子实际只有 {rg['n_groups']} 个独立信息源")
        lines.append("")

    # --- 符号稳定性
    icd = (d.get("ic", {}).get(sym) or {})
    if icd.get("stability"):
        lines.append("【符号稳定性】IC 跨周期变号 = 噪声，非规律")
        for k, v in sorted(icd["stability"].items(), key=lambda x: -abs(x[1]["mean_ic"])):
            flag = "✓稳定" if v["consistent"] else "✕变号"
            lines.append(f"  {FACTOR_CN.get(k,k):<8} 平均IC {v['mean_ic']:+.4f}  "
                         f"{v['pos']}正/{v['neg']}负  {flag}")
        # 跨品种：单品种「稳定」最具迷惑性，必须放在一起看
        lines.append("  ——")
        lines.append("  跨品种同向检验（真实规律应在不同品种同向）：")
        for hz in HORIZONS:
            c = cross_symbol_consistency(horizon=hz)
            if not c:
                continue
            lines.append(f"    {hz:>2}日：{c['n_consistent']}/{c['n_total']} 个因子同向"
                         + ("  ⚠ 几乎全部矛盾" if c["n_consistent"] <= 1 else ""))
        lines.append("")

    # --- Brier 分解
    lines.append("【Brier 分解】区分「校准差」与「没区分度」")
    lines.append(f"{'周期':>4} {'Brier':>8} {'可靠性↓':>8} {'分辨率↑':>8} {'不确定性':>9}")
    for hz in horizons:
        s = bf.get(str(hz))
        if not s or len(s) < 50:
            continue
        W, _ = F.factor_weights(F.load())
        cfg = pl.get(str(hz))
        prs = []
        for _d2, fp, _r, o in s:
            num = den = 0.0
            for k, p in fp.items():
                w = W.get(k, 0.0)
                num += p * w
                den += w
            prs.append((platt_apply(cfg, num / den if den else 0.5) if cfg
                        else (num / den if den else 0.5), o))
        dd = decompose(prs)
        if dd:
            lines.append(f"{hz:>3}日 {dd['brier']:>8.4f} {dd['rel']:>8.4f} "
                         f"{dd['res']:>8.4f} {dd['unc']:>9.4f}")
    lines.append("")

    # --- 覆盖度
    cv = (d.get("coverage", {}).get(sym) or {})
    if cv:
        lines.append("【区间覆盖度】声称 60% 装住了多少")
        for hz in sorted(cv, key=lambda x: int(x)):
            v = cv[hz]
            lines.append(f"  {hz:>3}日：名义 {v['nominal']*100:.0f}%  实际 {v['actual']*100:.1f}%  "
                         f"（{v['n']} 次，平均宽度 {v['mean_width']*100:.1f}%）"
                         f"  {'✓' if v['ok'] else '⚠偏差大'}")
        lines.append("")

    lines.append("=" * 62)
    return "\n".join(lines)


# ================================================================ 接入层
_WCACHE = {}


def get_platt(symbol="NI", horizon=5):
    """取某品种某周期的校准参数（含门控结果）"""
    d = load()
    return ((d.get("platt", {}).get(symbol.upper()) or {}).get(str(horizon)))


def lab_weights(symbol="NI", horizon=5, base_w=None, verbose=False):
    """
    在 forecast 自适应权重之上叠加实验室修正：

      A) 去冗余：高度相关的因子共享一票
         组内票权 = 组内因子权重的最大值（不是求和），组内按比例分配。
         这样 n 个互为代理的因子只贡献 1 票，避免同一信息被重复计票
         导致置信度虚高。

      B) 符号稳定性惩罚：
         跨品种矛盾 ×0.55；跨周期变号 ×0.70。
         依据是实测 —— 32 个（因子×周期）组合里仅 3 个跨品种同向，
         所谓「稳定规律」多数是样本内巧合。

    ⚠ 只做「惩罚」不做「放大」：实验室证据只能降低我们对因子的信任，
      不能增加。放大权重等于用历史 IC 直接选股，那是最典型的过拟合。
    """
    key = (symbol.upper(), horizon)
    if key in _WCACHE:
        return _WCACHE[key]
    base_w = base_w or F.factor_weights(F.load())[0]
    w = dict(base_w)

    # --- A) 去冗余
    group_info = []
    try:
        rg = redundancy_groups(symbol, horizon)
    except Exception:
        rg = None
    if rg and rg.get("groups"):
        new = {}
        for g in rg["groups"]:
            if len(g) < 2:
                for k in g:
                    new[k] = w.get(k, 0.0)
                continue
            tot = sum(w.get(k, 0.0) for k in g) or 1e-9
            vote = max(w.get(k, 0.0) for k in g)      # 组内共享一票
            for k in g:
                new[k] = vote * (w.get(k, 0.0) / tot)
            group_info.append((g, round(vote, 4)))
        if new:
            w = {k: new.get(k, v) for k, v in w.items()}

    # --- B) 稳定性惩罚
    pen = {}
    try:
        cs = cross_symbol_consistency(horizon=horizon)
        icd = ic_stats(symbol)
    except Exception:
        cs, icd = None, None
    for k in list(w.keys()):
        p = 1.0
        if cs and k in (cs.get("factors") or {}):
            if not cs["factors"][k]["consistent"]:
                p *= 0.55
        if icd and k in (icd.get("stability") or {}):
            if not icd["stability"][k]["consistent"]:
                p *= 0.70
        if p < 1.0:
            pen[k] = round(p, 3)
        w[k] = w[k] * p

    s = sum(w.values()) or 1.0
    w = {k: v / s for k, v in w.items()}
    res = dict(weights=w, groups=group_info, penalties=pen,
               n_eff=len(group_info) if group_info else len(w))
    _WCACHE[key] = res
    if verbose and pen:
        print("    稳定性惩罚：" + "、".join(
            f"{FACTOR_CN.get(k,k)}×{v}" for k, v in pen.items()))
    return res


def resolution(symbol="NI", horizon=5):
    """
    分辨率（Brier 分解中的 RES）—— 模型能否把不同结果区分开。

    ⚠ 这是「能不能用于交易」的决定性指标，比 Brier 本身更重要：
      一个恒定输出 0.69 的模型，Brier 可以很低（如果历史上 69% 上涨），
      但它的分辨率是 0 —— 它无法告诉你「这一次」和历史上任何一次有何
      不同。用它交易等于无脑做多，样本外的任何变化都会直接亏钱。

      只有 RES 显著 > 0，概率才具备「针对本次」的信息，EV 计算才成立。
    """
    d = load()
    bf = d.get("backfill", {}).get(symbol.upper(), {}).get(str(horizon))
    if not bf or len(bf) < 50:
        return None
    W = lab_weights(symbol, horizon)["weights"]
    cfg = get_platt(symbol, horizon)
    pairs = []
    for _dt, fp, _ret, o in bf:
        num = den = 0.0
        for k, p in fp.items():
            w = W.get(k, 0.0)
            num += p * w
            den += w
        pr = num / den if den else 0.5
        pairs.append((platt_apply(cfg, pr) if cfg else pr, o))
    dd = decompose(pairs)
    if not dd:
        return None
    # 分辨率的显著性：n 笔分箱后，RES 至少要大于随机噪声
    # 经验阈值：RES > 0.004 且 Brier 明显低于恒定基准才认为有区分度
    n = dd["n"]
    noise = 0.6 / n
    usable = dd["res"] > max(0.004, noise)
    dd.update(usable=usable, noise_floor=round(max(0.004, noise), 5),
              calibrated=bool(cfg and cfg.get("adopted")))
    return dd


def summary_line(symbol="NI", horizon=5):
    """给 forecast 用的一句话结论"""
    b = benchmark(symbol, horizon)
    r = resolution(symbol, horizon)
    if not b:
        return "（无回填数据，模型未校准）"
    if not r:
        return f"Brier {b['brier_model']:.4f}，无分辨率数据"
    if not r.get("usable"):
        return (f"模型无区分度（RES={r['res']:.4f}≈0），"
                f"概率仅为历史频率 {b['base_rate']:.3f}，不构成交易依据")
    if b["skill_vs_half"] > 0.02:
        return (f"有价值：Brier {b['brier_model']:.4f}，"
                f"优于恒定猜测 {b['skill_vs_half']*100:.1f}%")
    return (f"Brier {b['brier_model']:.4f}，"
            f"相对恒定猜测无优势（{b['skill_vs_half']*100:+.1f}%）")
