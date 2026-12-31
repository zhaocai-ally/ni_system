# -*- coding: utf-8 -*-
"""
技术评级 · 扩展分析层（v2.25.0）
================================

本模块刻意**不修改 technicals.py**。原因有三：

  1. 默认 8 维评级已用于 plan / card / tech-verify / forecast / strategy，
     擅改权重会让历史分数与风控建议断档；
  2. data/tech_daily_cache.json 的算法指纹取 technicals.py 内容 sha1，
     改它就要全量重算约 2800 根（v2.24.0 已发生过一次）；
  3. 「哪个维度真的有预测力」应该先拿证据，再决定要不要改口径。

所以本层提供四类能力，全部是**叠加**而非替换：

  A. 展示层（默认就有，不改分数）
     market_regime()   ADX 市场状态与当前调权说明
     confidence()      分歧度 / 一致性 / 置信度 / 仓位提示
  B. 新维度（--extended 才启用）
     score_volatility() 波动率状态（ATR 分位 / 收窄 / 波动率锥）
     cross_rs()         跨品种相对强弱（全市场 + 板块内排名）
  C. 方法论（--extended 才启用）
     DIM_GROUPS / decorrelate()   组内去相关，避免同一信号重复计票
  D. 归因（独立命令 tech-attr）
     attribute()        逐日切片算 8 维 IC / IR / 符号胜率 / 建议权重

口径约束
--------
- 纯标准库（Termux 可跑），不依赖 numpy / pandas
- 逐日切片 rows[:i+1]，**无未来函数**；ATR 预算后按日期传入
- 波动率不是方向指标：它的分数幅度受限，主要用于调制置信度
- 跨品种 RS 排除僵尸品种与金融期货，与 tech-scan 口径一致
- 所有写盘只发生在 ni.py 的 --save 分支，本模块默认只读
"""

import math
import os

# ---------------------------------------------------------------- 常量
# 维度分组：同一组的指标高度相关，强趋势里一起升权等于同一信号投多票。
DIM_GROUPS = {
    "趋势": ("trend", "macd", "osc"),   # osc 内含 DMI 的 ±DI，本质是趋势类
    "摆荡": ("kdj", "rsi", "boll"),
    "位置": ("sr",),
    "量能": ("vol",),
}
GROUP_RHO = 0.50        # 假定组内平均相关系数（保守，不是拟合值）
CLASSIC_DIMS = ("trend", "macd", "sr", "kdj", "rsi", "boll", "vol", "osc")
EXTRA_NAME = {"vol_regime": "波动率", "cross_rs": "相对强弱"}
IC_BLEND = 0.50         # 建议权重与原权重的混合比例，防止小样本过拟合


def _clip(x, lo=-100.0, hi=100.0):
    return max(lo, min(hi, x))


def _num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _last(seq):
    for x in reversed(seq or []):
        if x is not None:
            return x
    return None


def _sma(vals, n):
    out, s = [], 0.0
    for i, v in enumerate(vals):
        s += (v or 0.0)
        if i >= n:
            s -= (vals[i - n] or 0.0)
        out.append(s / n if i >= n - 1 else None)
    return out


def _mean(a):
    a = [x for x in a if x is not None]
    return sum(a) / len(a) if a else None


def _std(a):
    m = _mean(a)
    if m is None or len(a) < 2:
        return None
    v = sum((x - m) ** 2 for x in a if x is not None) / (len(a) - 1)
    return math.sqrt(v)


def _pearson(xs, ys):
    """逐对两序列的 Pearson 相关；样本不足返回 None。"""
    pairs = [(a, b) for a, b in zip(xs, ys)
             if a is not None and b is not None]
    if len(pairs) < 20:
        return None
    mx = _mean([p[0] for p in pairs]); my = _mean([p[1] for p in pairs])
    sx = _std([p[0] for p in pairs]); sy = _std([p[1] for p in pairs])
    if not sx or not sy or mx is None or my is None:
        return None
    cov = sum((a - mx) * (b - my) for a, b in pairs) / (len(pairs) - 1)
    return _clip(cov / (sx * sy), -1.0, 1.0)


def _rank(vals):
    """平均秩（处理并列），None 保持 None。"""
    idx = sorted([i for i, v in enumerate(vals) if v is not None],
                 key=lambda i: vals[i])
    out = [None] * len(vals)
    i = 0
    while i < len(idx):
        j = i
        while j + 1 < len(idx) and vals[idx[j + 1]] == vals[idx[i]]:
            j += 1
        r = (i + j) / 2.0 + 1
        for k in range(i, j + 1):
            out[idx[k]] = r
        i = j + 1
    return out


def _spearman(xs, ys):
    pairs = [(a, b) for a, b in zip(xs, ys)
             if a is not None and b is not None]
    if len(pairs) < 20:
        return None
    return _pearson(_rank([p[0] for p in pairs]),
                    _rank([p[1] for p in pairs]))


# ══════════════════════════════════════════════ A. 展示层（不改分数）
def market_regime(adx):
    """ADX → 市场状态 + 当前调权说明。

    原来界面只显示「ADX 38.9·趋势中」，用户看不出这套状态到底
    改了什么。这里把 adjust_weights 的三档规则翻译成人话。
    """
    if adx is None:
        return {"state": "未知", "adx": None,
                "note": "ADX 不可用，使用标准权重",
                "effect": "无调权"}
    if adx < 20:
        return {"state": "震荡", "adx": adx,
                "note": "ADX<20 震荡市：趋势类降权，摆荡类升权",
                "effect": "trend×0.55 macd×0.60 | kdj/rsi×1.55 boll×1.70"}
    if adx > 40:
        return {"state": "强趋势", "adx": adx,
                "note": "ADX>40 强趋势：趋势类升权，摆荡类降权",
                "effect": "trend×1.45 macd×1.40 | kdj/rsi/boll×0.5"}
    return {"state": "趋势中", "adx": adx,
            "note": "ADX 20~40：标准权重",
            "effect": "无调权"}


def confidence(r, vol_regime=None, data_age_days=0):
    """分歧度 / 一致性 / 置信度（纯读 analyze 结果，绝不改 total）。

    八维可能 +80/-80 打架，平均成「中性」——但「分歧」本身是信息。
      consistency = |Σw·s| / Σw·|s|        方向一致性 0~1
      divergence  = 加权标准差 / 100       离散度 0~1
      strength    = |total| / 100          信号强度
    置信度 = 一致性 0.40 + 强度 0.25 + 样本 0.15 + 新鲜度 0.20，
    再乘波动率状态调制（极致收敛 / 极高波动都降可信度）。
    """
    scores = r.get("scores") or {}
    num = den = absden = 0.0
    vals, ws = [], []
    n_ok = 0
    for k, v in scores.items():
        if not v or len(v) < 2:
            continue
        s, w = v[0], v[1]
        if s is None or w is None:
            continue
        num += s * w
        den += w
        absden += abs(s) * w
        vals.append(s); ws.append(w); n_ok += 1

    if not den or n_ok < 3:
        return {"ok": False, "n_dims": n_ok,
                "note": "有效维度不足 3 个，不给置信度"}

    consistency = abs(num) / absden if absden > 0 else 0.0
    mu = num / den
    var = sum(w * (s - mu) ** 2 for s, w in zip(vals, ws)) / den
    divergence = min(1.0, math.sqrt(max(0.0, var)) / 100.0)
    strength = min(1.0, abs(r.get("total") or 0.0) / 100.0)
    sample = min(1.0, (r.get("bars") or 0) / 120.0)
    freshness = max(0.3, 1.0 - 0.12 * max(0, data_age_days))

    score = (0.40 * consistency + 0.25 * strength
             + 0.15 * sample + 0.20 * freshness)

    # 波动率调制：收敛待变盘 / 波动极端，都让方向判断更不可信
    mod, mod_note = 1.0, ""
    if isinstance(vol_regime, dict):
        tag = vol_regime.get("tag")
        if tag in ("极致收敛", "波动极端"):
            mod = 0.80
            mod_note = "· %s，置信度×0.80" % tag
    score = max(0.0, min(1.0, score * mod))

    if score >= 0.70:
        level, hint = "高", "可按常规风险预算执行"
    elif score >= 0.52:
        level, hint = "中", "正常执行，建议与 plan/card 交叉验证"
    elif score >= 0.38:
        level, hint = "偏低", "建议半仓以内，或等信号收敛"
    else:
        level, hint = "低", "建议观望，不据此开仓"
    if divergence > 0.55:
        hint = "维度分歧大，建议 ≤半仓；等一致性回升再动手"

    return {
        "ok": True, "n_dims": n_ok,
        "consistency": consistency, "divergence": divergence,
        "strength": strength, "sample": sample,
        "freshness": freshness, "score": score,
        "level": level, "hint": hint,
        "mod_note": mod_note,
        "note": ("一致性 %.0f%% · 分歧度 %.0f%% · 置信度 %s（%.0f）%s"
                 % (consistency * 100, divergence * 100,
                    level, score * 100, mod_note)),
    }


# ══════════════════════════════════════════════ B. 新维度
def _tr_series(rows):
    """真实波幅序列；与 history.atr 同口径（不调外部，避免 O(n²) 里重算）。"""
    trs = []
    for i, r in enumerate(rows):
        h, l, c = _num(r.get("high")), _num(r.get("low")), _num(r.get("close"))
        if None in (h, l, c):
            trs.append(None); continue
        pc = _num(rows[i - 1].get("close")) if i else c
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return trs


def score_volatility(rows, px=None, atrv=None):
    """波动率状态维度。

    ⚠ 波动率**不是方向指标**。给一个 ±100 的方向分是错的。
    这里 score 只在「波动放大 + 单边行情」时给有限的反向/顺势修正
    （幅度 ≤40），真正的用途是输出 regime 供 confidence() 降置信度。
    """
    if not rows or len(rows) < 40:
        return None, None, {"tag": "数据不足"}
    trs = _tr_series(rows)
    a14 = _sma(trs, 14)
    if not any(x is not None for x in a14):
        return None, None, {"tag": "数据不足"}
    closes = [_num(r.get("close")) for r in rows]
    # 归一化 ATR%（不同品种价格量级差几个数量级，必须归一才能比分位）
    pct = []
    for i, v in enumerate(a14):
        c = closes[i]
        pct.append(v / c * 100 if (v is not None and c) else None)
    cur = _last(pct)
    if cur is None:
        return None, None, {"tag": "数据不足"}
    hist = [x for x in pct[-120:] if x is not None]
    if len(hist) < 30:
        return None, None, {"tag": "数据不足"}
    q = sum(1 for x in hist if x <= cur) / len(hist) * 100
    prev = pct[-21] if len(pct) >= 21 and pct[-21] is not None else cur
    squeeze = cur / prev if prev else 1.0
    hi, lo = max(hist), min(hist)
    cone = (cur - lo) / (hi - lo) * 100 if hi > lo else 50.0

    if squeeze < 0.70:
        tag = "极致收敛"
    elif q >= 85:
        tag = "波动极端"
    elif squeeze < 0.85:
        tag = "波动收窄"
    elif q <= 20:
        tag = "低波动"
    else:
        tag = "常态"

    # 方向修正：只在波动放大且价格单边时给有限分数
    c_now, c_5 = _last(closes), (closes[-6] if len(closes) >= 6 else None)
    chg = ((c_now - c_5) / c_5 * 100) if (c_5 and c_now) else 0.0
    s = 0.0
    if q >= 80 and abs(chg) > 1.5:
        # 高波动 + 急涨：追多风险；急跌：恐慌后易反弹（都只给小分）
        s = -28.0 if chg > 0 else 18.0
    elif q <= 20:
        s = 6.0 if chg > 0 else -6.0     # 低波动里顺势略占优
    s = _clip(s, -40.0, 40.0)

    desc = ("ATR%%分位%.0f%% 波动率锥%.0f%% 收窄比%.2f | %s"
            % (q, cone, squeeze, tag))
    regime = {"tag": tag, "q": q, "squeeze": squeeze, "cone": cone,
              "atr_pct": cur, "chg5": chg}
    return _clip(s), desc, regime


def cross_rs(sym, hist_dir=None, lookbacks=(20, 60)):
    """跨品种相对强弱：全市场 + 同板块排名。

    数据来自本地日线（零联网）。⚠ 三个坑：
      ① 僵尸品种（长期停更）算出来的收益是假的 → 排除；
      ② 中金所金融期货你不交易 → 与 tech-scan 一致排除；
      ③ 各品种末条日期不一致 → 末条落后全市场中位数 >10 天的不参与。
    """
    try:
        import history as H
        import universe as U
    except Exception as e:
        return {"ok": False, "error": "模块不可用：%s" % e}
    if hist_dir is None:
        # history.py 就在项目根目录：ROOT/data/history
        _root = os.path.dirname(os.path.abspath(H.__file__))
        hist_dir = os.path.join(_root, "data", "history")

    # ⚠ 僵尸品种判定不用「距今天 N 天」——本地日线整体滞后时
    #   （例如全库停在 10-16、今天是 12-08）会把 69 个品种全判成僵尸，
    #   横截面直接空掉。改为以「横截面里最新的末条日期」为基准，
    #   只剔除相对基准落后的品种，既排掉真僵尸，也不误杀整体滞后。
    fin = set(getattr(U, "FINANCIAL", {}).keys())
    fin.update({"IF", "IH", "IC", "IM", "T", "TF", "TS", "TL"})

    recs = []
    for code in sorted(U.ALL.keys()):
        if code in fin:
            continue
        fp = os.path.join(hist_dir, "%s0.csv" % code)
        if not os.path.isfile(fp):
            continue
        try:
            with open(fp, "r", encoding="utf-8-sig", newline="") as f:
                import csv
                rs = list(csv.DictReader(f))
        except Exception:
            continue
        cs = [_num(r.get("close")) for r in rs]
        cs = [x for x in cs if x and x > 0]
        if len(cs) < max(lookbacks) + 5:
            continue
        rets = {}
        for n in lookbacks:
            rets[n] = (cs[-1] / cs[-1 - n] - 1) * 100
        recs.append({"code": code,
                     "date": (rs[-1].get("date") or "")[:10],
                     "sector": (U.ALL.get(code) or {}).get("sector", ""),
                     "rets": rets})

    if len(recs) < 12:
        return {"ok": False, "error": "可用品种不足（%d 个）" % len(recs)}

    # 日期对齐：以横截面最新日期为基准（而非「今天」）
    dates = sorted([x["date"] for x in recs if x["date"]])
    dropped = 0
    if dates:
        from datetime import date as _date
        try:
            def _d(s):
                y, m, dd = s.split("-")
                return _date(int(y), int(m), int(dd))
            base = _d(dates[-1])
            keep = []
            for x in recs:
                try:
                    lag = (base - _d(x["date"])).days if x["date"] else 0
                except Exception:
                    lag = 0
                if 0 <= lag <= 10:
                    keep.append(x)
                else:
                    dropped += 1
            recs = keep
        except Exception:
            pass
    if len(recs) < 12:
        return {"ok": False, "error": "日期对齐后可用品种不足（%d 个）" % len(recs)}

    def pct_rank(arr, v):
        arr = sorted(arr)
        return sum(1 for x in arr if x <= v) / len(arr) * 100 if arr else 50.0

    out = {"ok": True, "date": dates[-1] if dates else "",
           "n": len(recs), "dropped_stale": dropped, "by_lookback": {}}
    for n in lookbacks:
        vals = [x["rets"][n] for x in recs]
        q_all = {}
        for x in recs:
            q_all[x["code"]] = pct_rank(vals, x["rets"][n])
        q_sec = {}
        for sec, codes in (getattr(U, "SECTORS", {}) or {}).items():
            sv = [x["rets"][n] for x in recs if x["code"] in codes]
            if len(sv) < 3:
                continue
            for x in recs:
                if x["code"] in codes:
                    q_sec[x["code"]] = pct_rank(sv, x["rets"][n])
        out["by_lookback"][n] = {"all": q_all, "sector": q_sec,
                                 "median": _mean(vals) or 0.0}

    me = sym.upper().rstrip("0")
    if me not in out["by_lookback"][lookbacks[0]]["all"]:
        return {"ok": False, "error": "品种 %s 不在横截面里" % sym}
    out["symbol"] = me
    out["sector"] = (U.ALL.get(me) or {}).get("sector", "")
    out["q20"] = out["by_lookback"][20]["all"].get(me, 50.0)
    out["q60"] = out["by_lookback"][60]["all"].get(me, 50.0)
    out["q20_sec"] = out["by_lookback"][20]["sector"].get(me)
    out["q60_sec"] = out["by_lookback"][60]["sector"].get(me)
    out["ret20"] = next((x["rets"][20] for x in recs if x["code"] == me), 0.0)
    out["ret60"] = next((x["rets"][60] for x in recs if x["code"] == me), 0.0)
    out["momentum"] = out["q20"] - out["q60"]
    return out


def score_cross_rs(rs):
    """相对强弱 → 方向分。排名分位 + 排名动量，板块内另加一票。"""
    if not rs or not rs.get("ok"):
        return None, None
    q20, q60, mom = rs["q20"], rs["q60"], rs["momentum"]
    s = (q20 - 50) * 0.75 + (q60 - 50) * 0.25 + mom * 0.5
    if rs.get("q20_sec") is not None:
        s = s * 0.8 + (rs["q20_sec"] - 50) * 0.75 * 0.2
    s = _clip(s, -70.0, 70.0)
    sec = rs.get("sector") or "—"
    qs = ("%.0f%%" % rs["q20_sec"]) if rs.get("q20_sec") is not None else "—"
    desc = ("全市场20日RS %.0f%% / 60日 %.0f%%，排名动量 %+.0f | "
            "板块[%s]内分位 %s | 横截面 %d 品种（基准 %s，剔除停更 %d）"
            % (q20, q60, mom, sec, qs, rs["n"],
               rs.get("date", ""), rs.get("dropped_stale", 0)))
    return s, desc


# ══════════════════════════════════════════════ C. 分组去相关
def decorrelate(weights, dims=None, rho=GROUP_RHO):
    """组内相关性折扣：w *= 1/sqrt(1+(k-1)·rho)。

    ⚠ 不是拟合出来的最优权重，是**保守的相关性惩罚**：
      趋势组 3 个维度（trend/macd/osc，osc 含 DMI）在强趋势里
      会被 ADX 一起升权，等于同一个信号投 3 票。折扣后重新归一。
    只作用于 --extended，默认口径完全不受影响。
    """
    dims = dims or list(weights.keys())
    size = {}
    for g, members in DIM_GROUPS.items():
        k = sum(1 for m in members if m in dims)
        for m in members:
            if m in dims:
                size[m] = k
    out = {}
    for k, w in weights.items():
        n = size.get(k, 1)
        out[k] = w / math.sqrt(1.0 + (n - 1) * rho)
    tot = sum(out.values())
    if tot > 0:
        out = {k: v / tot for k, v in out.items()}
    return out


# ══════════════════════════════════════════════ D. 分维度 IC 归因
def attribute(rows, forward=5, max_bars=400, step=2, min_bars=120,
              dims=CLASSIC_DIMS, atr_map=None):
    """逐日切片 → 每个维度 score 对前瞻收益的 IC / IR / 符号胜率。

    ⚠ 与 advanced.tech_verify 同口径：必须 rows[:i+1]，不能拿整段算，
      否则第 i 天的「评级」含第 i 天之后的 K 线 = 未来函数。
    ⚠ ATR 预算：逐日调 H.atr 会把 O(n²) 放大成 O(n³)，预算后按日期传。
    """
    import technicals as T
    if not rows or len(rows) < min_bars + forward + 5:
        return {"ok": False, "error": "样本不足（需 ≥%d 根）" % (min_bars + forward + 5)}

    if atr_map is None:
        try:
            import history as H
            atr_map = {d: v for d, v in H.atr_series(rows, 14)}
        except Exception:
            atr_map = {}

    n = len(rows)
    start = max(min_bars, n - max_bars)
    end = n - forward
    recs = []
    for i in range(start, end, max(1, step)):
        try:
            r = T.analyze(rows[:i + 1],
                          atr_override=atr_map.get(rows[i].get("date")))
        except Exception:
            continue
        if not r or r.get("total") is None:
            continue
        p0 = _num(rows[i].get("close"))
        p1 = _num(rows[i + forward].get("close"))
        if not p0 or not p1 or p0 <= 0:
            continue
        recs.append({"date": rows[i].get("date"),
                     "total": r["total"],
                     "fwd": (p1 - p0) / p0 * 100,
                     "s": {k: (r["scores"].get(k) or (None,))[0]
                           for k in dims}})
    if len(recs) < 30:
        return {"ok": False, "error": "有效样本不足（%d）" % len(recs)}

    fwd = [x["fwd"] for x in recs]
    out_dims = {}
    for k in dims:
        ss = [x["s"].get(k) for x in recs]
        pairs = [(s, f) for s, f in zip(ss, fwd) if s is not None]
        if len(pairs) < 30:
            out_dims[k] = {"ok": False, "n": len(pairs)}; continue
        sv = [p[0] for p in pairs]; fv = [p[1] for p in pairs]
        ic = _pearson(sv, fv)
        ric = _spearman(sv, fv)
        # 符号胜率：score>0 时前瞻为正 / score<0 时前瞻为负
        hits = tot_sig = 0
        up, dn = [], []
        for s, f in pairs:
            if s > 5:
                tot_sig += 1; hits += (1 if f > 0 else 0); up.append(f)
            elif s < -5:
                tot_sig += 1; hits += (1 if f < 0 else 0); dn.append(f)
        # 时序稳定性：把样本切 3 段，分别算 IC，取均值/标准差 → IR
        seg = max(20, len(pairs) // 3)
        ics = []
        for j in range(0, len(pairs), seg):
            chunk = pairs[j:j + seg]
            v = _pearson([p[0] for p in chunk], [p[1] for p in chunk])
            if v is not None:
                ics.append(v)
        ir = None
        if len(ics) >= 2:
            m, sd = _mean(ics), _std(ics)
            ir = (m / sd) if (m is not None and sd and sd > 0) else None
        # ⚠ 显著性：|IC| 需 > 2/sqrt(n) 才算偏离 0。
        #   n=198 时阈值约 0.142，本版实测多数维度都在阈值内 ——
        #   这时「调权重」等于拿噪声调参，必须显式标注并拒绝倾斜。
        se = 1.0 / math.sqrt(len(pairs)) if len(pairs) else None
        sig = bool(ic is not None and se and abs(ic) > 2 * se)
        out_dims[k] = {
            "ok": True, "n": len(pairs), "ic": ic, "rank_ic": ric,
            "ir": ir, "ic_segments": ics,
            "ic_se": se, "ic_threshold": (2 * se if se else None),
            "significant": sig,
            "hit": (hits / tot_sig if tot_sig else None),
            "n_sig": tot_sig,
            "avg_up": _mean(up), "avg_dn": _mean(dn),
            "spread": ((_mean(up) or 0) - (_mean(dn) or 0)),
        }
    return {"ok": True, "n": len(recs), "forward": forward,
            "start": start, "end": end, "step": step,
            "base_ret": _mean(fwd), "dims": out_dims,
            "total_ic": _pearson([x["total"] for x in recs], fwd)}


def suggest_weights(attr, base=None, blend=IC_BLEND):
    """IC 归因 → 建议权重。

    ⚠ 刻意**不**做「按 IC 排序重新分配」那种过拟合操作：
      - 只用 rank IC 的绝对值做温和倾斜
      - 与原权重 blend（默认各 50%）
      - 负 IC 维度最多降到原权重的 40%，不直接删
      - 小样本（n<80）整档跳过，保持原权重
    返回的权重已归一，并附每条理由，方便人工复核。
    """
    import technicals as T
    base = dict(base or T.WEIGHTS)
    if not attr or not attr.get("ok"):
        return {"ok": False, "weights": base, "notes": ["归因不可用，保持原权重"]}
    raw, notes = {}, []
    for k, w in base.items():
        d = (attr["dims"].get(k) or {})
        ric = d.get("rank_ic") if d.get("ok") else None
        n = d.get("n") or 0
        sig = d.get("significant")
        if ric is None or n < 80 or not sig:
            raw[k] = w
            why = "样本不足" if n < 80 else "IC 未达显著（|IC|<2/√n）"
            notes.append("%s %s，保持 %.3f" % (k, why, w))
            continue
        # rank IC 通常只有 ±0.1 量级，×2 放大到 ±0.2 的倾斜
        tilt = max(0.40, min(1.60, 1.0 + ric * 2.0))
        raw[k] = w * tilt
        notes.append("%s rankIC %+.3f → ×%.2f" % (k, ric, tilt))
    out = {}
    for k, w in base.items():
        out[k] = blend * raw.get(k, w) + (1 - blend) * w
    tot = sum(out.values())
    out = {k: v / tot for k, v in out.items()} if tot else dict(base)
    return {"ok": True, "weights": out, "base": dict(base),
            "blend": blend, "notes": notes,
            "n": attr.get("n"), "forward": attr.get("forward")}


def attribute_multi(syms, forward=5, max_bars=300, step=3):
    """多品种汇总：对每个品种跑 attribute，再按维度合并 IC。

    合并方式用「样本数加权平均」，不把不同品种的收益混在一起算相关
    （各品种波动量级不同，混算会被高波动品种主导）。
    """
    import history as H
    per, merged = {}, {}
    for sym in syms:
        code = sym if sym.endswith("0") else sym + "0"
        rows = H.load(code)
        if not rows or len(rows) < 200:
            per[sym] = {"ok": False, "error": "数据不足"}; continue
        a = attribute(rows, forward=forward, max_bars=max_bars, step=step)
        per[sym] = a
        if not a.get("ok"):
            continue
        for k, d in a["dims"].items():
            if not d.get("ok") or d.get("ic") is None:
                continue
            m = merged.setdefault(k, {"sum": 0.0, "n": 0, "rics": []})
            m["sum"] += d["ic"] * d["n"]; m["n"] += d["n"]
            if d.get("rank_ic") is not None:
                m["rics"].append(d["rank_ic"])
    agg = {}
    for k, m in merged.items():
        agg[k] = {"ic": m["sum"] / m["n"] if m["n"] else None,
                  "rank_ic": _mean(m["rics"]), "n": m["n"]}
    return {"ok": bool(agg), "per_symbol": per, "merged": agg,
            "forward": forward, "symbols": list(syms)}


# ══════════════════════════════════════════════ E. 扩展分析（叠加，不改默认）
def analyze_extended(rows, price=None, tf="daily", use_ic=False,
                     ic_weights=None, include_rs=True, score_sr_multi=False):
    """在经典 8 维上叠加波动率 / 相对强弱，并做分组去相关。

    返回的 dict 与 T.analyze 完全兼容，另加：
      classic_total    原口径总分（对照）
      classic_scores   原 8 维明细
      extra            {regime, confidence, weights, notes}
    总分按新权重重新归一；**绝不回写** T.WEIGHTS。
    """
    import technicals as T
    r = T.analyze(rows, price=price, tf=tf)
    if not r:
        return None
    out = dict(r)
    classic_total = r["total"]
    classic_scores = dict(r["scores"])
    scores = dict(r["scores"])
    notes = []

    # 新维度 ①：波动率
    vs, vd, regime = score_volatility(rows, r["price"], r.get("atr"))
    if vs is not None:
        scores["vol_regime"] = (vs, 0.06, vd)
    # 新维度 ②：跨品种相对强弱
    rs = None
    if include_rs:
        try:
            sym = (rows[-1].get("symbol") or "").upper()
        except Exception:
            sym = ""
        # rows 通常不带 symbol；由调用方通过 price 无法反推，故用模块级注入
        sym = sym or _RS_SYMBOL.get("sym") or ""
        if sym:
            rs = cross_rs(sym)
            cs, cd = score_cross_rs(rs)
            if cs is not None:
                scores["cross_rs"] = (cs, 0.09, cd)

    # score_sr 多条加权（可选）：把「最近 3 条支撑/压力」按距离衰减合并
    if score_sr_multi:
        try:
            sup, res = T.ma_levels(rows, r["price"], r.get("atr"), tf=tf)
            extra_s = 0.0
            for j, it in enumerate(sup[:3]):
                extra_s += max(0.0, 25.0 - abs(it[3] or 0) * 8) / (j + 1)
            for j, it in enumerate(res[:3]):
                extra_s -= max(0.0, 25.0 - abs(it[3] or 0) * 8) / (j + 1)
            old = scores.get("sr")
            if old and old[0] is not None:
                scores["sr"] = (_clip(old[0] + extra_s * 0.35), old[1],
                                (old[2] or "") + " | 前3条支撑/压力按距离衰减加权")
                notes.append("sr 由「仅最近1条」改为前3条距离衰减加权")
        except Exception:
            pass

    # 权重：优先 IC 建议，否则原权重（含 ADX 调权）
    base = {}
    for k, v in scores.items():
        base[k] = v[1]
    if use_ic and isinstance(ic_weights, dict):
        # ⚠ base 是 T.analyze 里「ADX 调权后」的权重，而 ic_weights 是
        #   tech-attr 相对「原始 WEIGHTS」的建议值。直接覆盖会把 ADX
        #   调权一起抹掉（震荡/强趋势市里尤其错）。改用「建议/原始」
        #   的比值缩放当前权重：无显著维度时比值=1，口径完全不变。
        import technicals as _T
        _before = dict(base)
        for k in list(base.keys()):
            orig = _T.WEIGHTS.get(k)
            sug = ic_weights.get(k)
            if orig and sug and orig > 0:
                base[k] = base[k] * (sug / orig)
        _changed = any(abs(base[k] - _before[k]) > 1e-6 for k in base)
        if _changed:
            notes.append("权重采用 tech-attr 的 IC 建议（与原权重各半混合）")
        else:
            # 无显著维度时建议权重就等于原权重，别假装「用了 IC 权重」
            notes.append("IC 建议权重与原权重相同（无显著维度），口径未改")
    w = decorrelate(base, dims=list(scores.keys()))
    notes.append("趋势/摆荡组内做相关性折扣 ρ=%.2f" % GROUP_RHO)

    # 重算总分（跳过 score=None，权重重新归一）
    num = den = 0.0
    new_scores = {}
    for k, v in scores.items():
        s = v[0]
        weight = w.get(k, v[1])
        new_scores[k] = (s, weight, v[2])
        if s is None:
            continue
        num += s * weight; den += weight
    total = (num / den) if den > 0 else classic_total
    total = _clip(total)

    if total >= 50:
        verdict = "强烈看多"
    elif total >= 20:
        verdict = "看多"
    elif total > -20:
        verdict = "中性/观望"
    elif total > -50:
        verdict = "看空"
    else:
        verdict = "强烈看空"

    out.update(scores=new_scores, total=total, verdict=verdict,
               long_w=(total + 100) / 2, short_w=100 - (total + 100) / 2,
               classic_total=classic_total, classic_scores=classic_scores)
    out["extra"] = {
        "regime": market_regime(r.get("adx")),
        "vol_regime": regime,
        "cross_rs": rs,
        "confidence": confidence(out, regime),
        "weights": w, "base_weights": base, "notes": notes,
    }
    return out


# 跨品种 RS 需要品种代码，但 analyze_extended 的 rows 里没有。
# 由 ni.py 在调用前 set_rs_symbol() 注入，避免改 T.analyze 的签名。
_RS_SYMBOL = {"sym": ""}


def set_rs_symbol(sym):
    _RS_SYMBOL["sym"] = (sym or "").upper().rstrip("0")


def get_rs_symbol():
    return _RS_SYMBOL.get("sym", "")


def name_of(k):
    return EXTRA_NAME.get(k, k)
