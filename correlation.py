# -*- coding: utf-8 -*-
"""
真实相关性模块（替代 universe 的经验值表）

三档取值，按用途选择：
  corr(a, b)                 全样本真实相关性（默认，日常用）
  corr(a, b, regime="stress") 动荡期相关性（风控/压力测试用）★
  corr_pct(a, b, q)          滚动窗口分位（观察相关性漂移）

为什么必须区分：
  实测 2346 对，46% 的配对「动荡期相关性 > 经验值」，
  即平静期看着很分散的组合，危机时会一起跌 —— 而这正是最需要准确的时刻。

数据源：data/corr_real.json（由真实日线收益率计算，已剔除连续合约换月跳变）
回退：无实测数据时用 universe 经验值，并标注来源
"""
import json, os
from engine import DATA_DIR

_FILE = os.path.join(DATA_DIR, "corr_real.json")
_cache = None


def _stamp_age_days(stamp):
    import datetime as _dt
    if not stamp:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return (_dt.datetime.now()
                    - _dt.datetime.strptime(str(stamp)[:19], fmt)).days
        except Exception:
            continue
    return None


def _auto_rebuild(stale_days=7):
    """
    调用相关性时自动保鲜：若库已陈旧且本地日线齐全，就地重建。
    用节流文件保证同一天最多自动重建一次，避免每个命令都耗 1 秒。
    失败不影响主流程 —— 静默回退到旧库。
    """
    import os as _os
    try:
        import engine as E
        cfg = E.load_config()
        if not cfg.get("auto_cache", True):
            return
    except Exception:
        return
    flag = os.path.join(os.path.dirname(_FILE), ".corr_autocheck")
    import datetime as _dt
    today = _dt.datetime.now().strftime("%Y-%m-%d")
    try:
        if os.path.exists(flag):
            if open(flag, encoding="utf-8").read().strip() == today:
                return
    except Exception:
        pass
    try:
        with open(flag, "w", encoding="utf-8") as f:
            f.write(today)
    except Exception:
        pass
    try:
        import numpy  # noqa: F401  无 numpy 则跳过自动重建
        rebuild(verbose=False)
    except Exception:
        pass


def _db():
    global _cache
    if _cache is None:
        raw = {}
        if os.path.exists(_FILE):
            try:
                raw = json.load(open(_FILE, encoding="utf-8"))
            except Exception:
                raw = {}
        _cache = raw
        age = _stamp_age_days(raw.get("updated"))
        if age is None or age > 7:
            _auto_rebuild()
    return _cache


def _key(a, b):
    a, b = a.upper(), b.upper()
    return f"{a}|{b}" if a <= b else f"{b}|{a}"


def real(a, b):
    """取实测记录；无则 None"""
    if a.upper() == b.upper():
        return dict(full=1.0, p50=1.0, p10=1.0, p90=1.0, mx=1.0, turb=1.0, n=0)
    return _db().get("pairs", {}).get(_key(a, b))


def corr(a, b, regime="normal"):
    """
    两品种相关性。
    regime:
      normal  全样本真实值（无实测则回退经验值）
      stress  动荡期真实值（市场整体最动荡 10% 的日子）
              ⚠ 风控/压力测试必须用这个 —— 平静期的分散效果在危机时会消失
      p90     滚动窗口 90 分位（偏保守的日常值）
    """
    import universe as U
    a, b = a.upper(), b.upper()
    if a == b:
        return 1.0
    r = real(a, b)
    if not r:
        return U.corr(a, b)          # 回退经验值
    if regime == "stress":
        v = r.get("turb")
        if v is not None:
            return v
        return r.get("p90", r["full"])
    if regime == "p90":
        return r.get("p90", r["full"])
    return r["full"]


def corr_source(a, b):
    """返回 (值, 来源说明)，用于展示"""
    import universe as U
    a, b = a.upper(), b.upper()
    if a == b:
        return 1.0, "同一品种"
    r = real(a, b)
    if r:
        return r["full"], f"实测（{r['n']} 个交易日）"
    return U.corr(a, b), "经验估算（无实测数据）"


def regime_gap(a, b):
    """
    平静期 → 动荡期 的相关性跳升幅度。
    这是组合风控最该看的数字：跳升越大，平时看到的分散效果越不可信。
    """
    r = real(a, b)
    if not r or r.get("turb") is None:
        return None
    return dict(calm=r.get("p50", r["full"]), stress=r["turb"],
                gap=r["turb"] - r.get("p50", r["full"]), full=r["full"])


def worst_case_corr(a, b):
    """
    风控建议值 = max(经验值, 动荡期真实值)
    经验值在历史上有参考价值（人为设定偏保守），动荡期实测反映极端情形，
    取较大者避免任一方向的低估。
    """
    import universe as U
    v1 = U.corr(a.upper(), b.upper())
    r = real(a, b)
    if not r:
        return v1, "经验值（无实测）"
    v2 = r.get("turb") or r.get("p90") or r["full"]
    if v2 >= v1:
        return v2, f"动荡期实测 {v2:.3f}（高于经验 {v1:.2f}）"
    return v1, f"经验值 {v1:.2f}（高于动荡期实测 {v2:.3f}）"


def matrix(symbols, regime="normal"):
    return [[corr(a, b, regime) for b in symbols] for a in symbols]


def diversification(holdings, regime="normal"):
    """
    组合分散度。holdings: [(symbol, weight)]，weight 为带符号名义敞口
    等效敞口 = sqrt(ΣΣ ρ_ij w_i w_j) / Σ|w_i|
    比值越接近 1 = 越像单一品种（无分散）；越小 = 分散越好
    """
    tot = sum(abs(w) for _, w in holdings) or 1.0
    eff = 0.0
    for s1, w1 in holdings:
        for s2, w2 in holdings:
            eff += corr(s1, s2, regime) * w1 * w2
    eff = max(eff, 0.0) ** 0.5
    return dict(effective=eff, nominal=tot, ratio=eff / tot)


def opposite_sign_pairs(symbols=None, limit=8):
    """
    找出真实负相关的配对 —— 经验值表完全没有这一类，
    但它们是真正的对冲工具（如股指 vs 国债）。
    """
    import universe as U
    syms = symbols or sorted(U.ALL.keys())
    out = []
    for k, v in _db().get("pairs", {}).items():
        a, b = k.split("|")
        if a not in syms or b not in syms:
            continue
        if v["full"] < -0.10:
            out.append((a, b, v["full"], U.corr(a, b), v.get("turb")))
    out.sort(key=lambda x: x[2])
    return out[:limit]


def stress_risk_pairs(limit=10):
    """经验值 < 动荡期实测 最严重的配对（危机时低估风险最多的）"""
    import universe as U
    out = []
    for k, v in _db().get("pairs", {}).items():
        a, b = k.split("|")
        t = v.get("turb")
        if t is None:
            continue
        gap = t - U.corr(a, b)
        if gap > 0.02:
            out.append((a, b, U.corr(a, b), t, gap))
    out.sort(key=lambda x: -x[4])
    return out[:limit]


# ------------------------------------------------------------------ 重建
def _load_returns(symbols, jump=0.20):
    """
    从本地日线读收益率。返回 (dates, {sym: np.array}) ，缺失为 nan。
    剔除 |日收益| > jump 的换月跳变（主连拼接处的假收益）。
    """
    import csv as _csv
    import numpy as np
    import os as _os
    hist = _os.path.join(_os.path.dirname(_FILE), "history")

    series = {}
    for s in symbols:
        path = _os.path.join(hist, f"{s}.csv")
        if not _os.path.exists(path):
            continue
        rows = []
        with open(path, "r", encoding="utf-8") as f:
            for r in _csv.DictReader(f):
                try:
                    c = float(r["close"])
                except Exception:
                    continue
                if c > 0:
                    rows.append((r["date"], c))
        if len(rows) < 60:
            continue
        rows.sort()
        d = [x[0] for x in rows]
        c = np.array([x[1] for x in rows], dtype=float)
        ret = np.empty(len(c))
        ret[0] = np.nan
        ret[1:] = c[1:] / c[:-1] - 1.0
        ret[np.abs(ret) > jump] = np.nan        # 换月跳变
        series[s] = (d, ret)

    # 全局日期索引
    alld = sorted({x for d, _ in series.values() for x in d})
    idx = {x: i for i, x in enumerate(alld)}
    mat = {}
    for s, (d, ret) in series.items():
        a = np.full(len(alld), np.nan)
        for i, dd in enumerate(d):
            a[idx[dd]] = ret[i]
        mat[s] = a
    return alld, mat


def rebuild(min_n=250, window=120, turb_q=0.90, verbose=True, symbols=None):
    """
    从本地日线重算相关性库，写入 corr_real.json / corr_compact.json。

    口径与原库一致：
      full  全样本 Pearson
      p10/p50/p90/mx  滚动 window 日窗口相关性的分位数
      turb  市场整体最动荡 10% 日子里的相关性（风控用）★
      n     有效样本天数
    已剔除 |日收益| > 20% 的换月跳变。
    """
    import numpy as np
    import time as _t
    t0 = _t.time()

    if symbols is None:
        import os as _os
        hist = _os.path.join(_os.path.dirname(_FILE), "history")
        symbols = sorted(f[:-4] for f in _os.listdir(hist)
                         if f.endswith(".csv") and "_m" not in f)
    symbols = [s.upper() for s in symbols]

    dates, mat = _load_returns(symbols)
    # 文件名带主连后缀 0（NI0.csv），库内统一用基础代码（NI）
    mat = {(k[:-1] if k.endswith("0") and len(k) > 1 else k): v
           for k, v in mat.items()}
    if len(mat) < 2:
        return dict(ok=False, msg="可用日线品种不足 2 个")

    syms = sorted(mat.keys())
    n_d = len(dates)
    M = np.vstack([mat[s] for s in syms])          # (n_sym, n_day)

    # 市场动荡度：横截面收益离散度
    with np.errstate(invalid="ignore"):
        cross = np.nanstd(M, axis=0)
    valid = ~np.isnan(cross)
    thr = np.nanpercentile(cross[valid], turb_q * 100) if valid.any() else np.inf
    turb_mask = valid & (cross >= thr)

    # 滚动窗口累计量（用于快速滚动相关）
    X = np.where(np.isnan(M), 0.0, M)
    ok = (~np.isnan(M)).astype(float)
    cX = np.cumsum(X, axis=1)
    cY = np.cumsum(ok, axis=1)   # 占位，实际用下面

    pairs = {}
    compact = {}
    npairs = 0
    n_sym = len(syms)
    for i in range(n_sym):
        xi = M[i]
        for j in range(i + 1, n_sym):
            xj = M[j]
            m = ~np.isnan(xi) & ~np.isnan(xj)
            n = int(m.sum())
            if n < min_n:
                continue
            a = xi[m]
            b = xj[m]
            with np.errstate(invalid="ignore", divide="ignore"):
                full = float(np.corrcoef(a, b)[0, 1])
            if not np.isfinite(full):
                continue

            # 滚动窗口相关（对齐到全局日期，仅用两者都有效的日子）
            gi = np.where(m)[0]
            aa = xi[gi]
            bb = xj[gi]
            w = min(window, len(aa))
            if len(aa) > w:
                ca = np.cumsum(np.concatenate([[0.0], aa]))
                cb = np.cumsum(np.concatenate([[0.0], bb]))
                cab = np.cumsum(np.concatenate([[0.0], aa * bb]))
                caa = np.cumsum(np.concatenate([[0.0], aa * aa]))
                cbb = np.cumsum(np.concatenate([[0.0], bb * bb]))
                s_a = ca[w:] - ca[:-w]
                s_b = cb[w:] - cb[:-w]
                s_ab = cab[w:] - cab[:-w]
                s_aa = caa[w:] - caa[:-w]
                s_bb = cbb[w:] - cbb[:-w]
                va = s_aa - s_a * s_a / w
                vb = s_bb - s_b * s_b / w
                cov = s_ab - s_a * s_b / w
                with np.errstate(invalid="ignore", divide="ignore"):
                    rc = cov / np.sqrt(np.maximum(va * vb, 1e-18))
                rc = rc[np.isfinite(rc)]
                rc = np.clip(rc, -1.0, 1.0)
            else:
                rc = np.array([full])
            if rc.size == 0:
                rc = np.array([full])
            p10, p50, p90 = (float(x) for x in np.percentile(rc, [10, 50, 90]))
            mx = float(rc.max())

            # 动荡期
            tm = m & turb_mask
            if int(tm.sum()) >= 60:
                with np.errstate(invalid="ignore", divide="ignore"):
                    tv = float(np.corrcoef(xi[tm], xj[tm])[0, 1])
                if not np.isfinite(tv):
                    tv = p90
            else:
                tv = p90
            tv = float(np.clip(tv, -1.0, 1.0))

            k = _key(syms[i], syms[j])
            pairs[k] = dict(full=round(full, 4), p50=round(p50, 4),
                            p10=round(p10, 4), p90=round(p90, 4),
                            mx=round(mx, 4), turb=round(tv, 4), n=n)
            compact[k] = [round(full, 3), round(tv, 3)]
            npairs += 1

    import datetime as _dt
    stamp = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    note = ("已剔除连续合约换月跳变（|日收益|>20%）；"
            "turb=市场整体最动荡10%日子的相关性")
    out = dict(updated=stamp,
               source="本地日线真实收益率（Pearson，日收益）",
               note=note, n_pairs=npairs, pairs=pairs)
    cpath = _FILE.replace("corr_real.json", "corr_compact.json")
    with open(_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    with open(cpath, "w", encoding="utf-8") as f:
        json.dump(dict(updated=stamp, source=out["source"], note=note,
                       n=npairs, corr=compact), f, ensure_ascii=False)

    global _cache
    _cache = out
    return dict(ok=True, pairs=npairs, symbols=len(syms), days=n_d,
                window=window, min_n=min_n,
                newest=dates[-1] if dates else "",
                seconds=round(_t.time() - t0, 1))
