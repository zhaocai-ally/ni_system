# -*- coding: utf-8 -*-
"""
预测参考与自我优化（forecast）

设计要点（为什么这样写，而不是简单给个涨跌判断）：

1) 预测的是「概率」不是「方向」
   说"会涨"无法被评价——涨了算对、跌了算错，模型永远无法知道自己是否
   过度自信。输出 P(up) 才能用 Brier score 评价，也才能算期望值。

2) 自我优化 = 两层闭环
   内层（模型）：每个因子单独记录历史 (预测概率, 实际结果)，用 Brier
      score 评价，权重 ∝ exp(λ·skill)。表现差的因子自动降权。
   外层（校准）：把所有预测按概率分档，看每档实际发生频率。若 70-80 档
     实际只有 50% 发生，说明模型过度自信，对该档整体收缩。

3) 冷启动必须诚实
   样本不足时把概率向 0.5 收缩：p' = 0.5 + (p-0.5)·n/(n+K)。
   这是标准 shrinkage。不这样做，前几笔预测会给出虚假的高置信度。

4) 「采用/不采用」分开统计——本模块最重要的设计
   预测准不准（模型质量）和你有没有执行（决策质量）是两件事：
     - 预测对但你没做  → 执行问题，模型没问题
     - 预测错但你做了  → 模型问题
   混在一起统计，永远分不清该改模型还是改纪律。

5) 建议必须是「算出来的」，不是「看多的同义词」
   用 EV = p·(目标收益) − (1−p)·(止损损失) − 成本 判断该不该做。
   概率接近 0.5 时 EV 自动转负 → 建议观望。这自动实现了"没把握别做"。
"""
import json, os, math, datetime as dt

import engine as E
import history as H
import universe as U
import technicals as T

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
PRED_FILE = os.path.join(DATA_DIR, "predictions.json")

# 概率→分档，用于校准表
BANDS = [(0.50, 0.60), (0.60, 0.70), (0.70, 0.80), (0.80, 1.01)]

# 冷启动收缩：k = (n + N0) / (n + N0 + K)
#   N0 是先验样本数 —— 因子权重不是拍脑袋定的，而是来自 33 品种×两前瞻期的
#   tech-verify 实测，本身携带信息量，所以不该从「零证据」起步；
#   但也不能给太高，否则前几笔的偶然结果会被过度信任。
#   n=0 → k=0.29（第一笔就有方向，但明显打折）
#   n=9 → k=0.54   n=30 → k=0.74   n=100 → k=0.90
SHRINK_K = 12.0
SHRINK_N0 = 5.0
# 因子权重对 skill 的敏感度
LAMBDA = 4.0
# 近期衰减：第 t 笔之前的样本权重（按笔数计）
DECAY = 0.97
# 因子参与权重自适应所需的最小样本
MIN_N_FOR_TUNE = 8

# 冷启动先验权重（有依据，不是拍脑袋）：
#   vol(量能) 特意降到 0.7 —— BYQR 公式验证实测：
#   「VOL>MA5*1.2 且 收盘>MA5」的量价过滤把好信号筛掉了
#   （留下的 44 次 5 日 −1.33%，被筛掉的 116 次 +0.74%）,
#   所以量能类因子一开始就不该给高权重。
PRIOR_W = {
    "trend": 1.00,
    "macd":  1.00,
    "sr":    1.00,
    "osc":   0.90,
    "kdj":   0.80,
    "rsi":   0.80,
    "boll":  0.80,
    "vol":   0.70,
}
FACTOR_CN = {
    "trend": "趋势/均线", "macd": "MACD", "sr": "支撑阻力",
    "kdj": "KDJ", "rsi": "RSI", "boll": "布林带",
    "vol": "量能", "osc": "摆动/CCI",
}


# ---------------------------------------------------------------- 存储
def _blank():
    return {"version": 1, "items": [], "factor_stats": {}}


def load():
    if not os.path.exists(PRED_FILE):
        return _blank()
    try:
        with open(PRED_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return _blank()
    d.setdefault("items", [])
    d.setdefault("factor_stats", {})
    return d


def save(d):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = PRED_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PRED_FILE)


def _now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------- 技术分 → 概率
def _score_to_p(sc):
    """
    technicals 的维度分是 −100..100。转成 P(up)。
    用 logistic 映射，斜率 0.045 保证：
        sc=0   → 0.50
        sc=±50 → 0.75 / 0.25
        sc=±100→ 0.90 / 0.10
    不映射到 0/1 —— 技术上不存在确定性，映射到极端值是自欺。
    """
    if sc is None:
        return None
    try:
        return 1.0 / (1.0 + math.exp(-0.045 * float(sc)))
    except Exception:
        return None


def platt_apply_local(cfg, p):
    """本地应用 Platt 参数（避免强依赖 forecastlab 的导入顺序）"""
    if not cfg or p is None:
        return p
    try:
        a = float(cfg.get("a", 0.0))
        b = float(cfg.get("b", 0.0))
        p = min(max(p, 1e-6), 1 - 1e-6)
        z = math.log(p / (1 - p))
        zz = a * z + b
        if zz < -700:
            return 0.0
        if zz > 700:
            return 1.0
        return 1.0 / (1.0 + math.exp(-zz))
    except Exception:
        return p


def row_close(rows, i):
    try:
        return float(rows[i].get("close") or rows[i].get("c"))
    except Exception:
        return None


def _fmt_rows(rows):
    """把历史行规整成 close 列表"""
    cs = []
    for r in rows or []:
        v = r.get("close", r.get("c"))
        if v:
            cs.append(float(v))
    return cs


# ------------------------------------------------- 因子权重（自我优化核心）
def factor_weights(d):
    """
    权重 = 先验 × exp(λ·skill)
    skill = 0.25 − Brier  （0.25 是"永远猜 0.5"的基准，高于它才算有信息量）
    样本不足(MIN_N_FOR_TUNE)的因子不调权，保持先验——避免 3 笔数据就把
    权重打飞。
    """
    fs = d.get("factor_stats", {})
    out, detail = {}, {}
    for k, prior in PRIOR_W.items():
        st = fs.get(k) or {}
        hist = st.get("hist") or []
        n = len(hist)
        if n >= MIN_N_FOR_TUNE:
            num = den = 0.0
            for idx, (p, o) in enumerate(hist):
                w = DECAY ** (n - 1 - idx)      # 越近期权重越高
                num += w * (float(p) - float(o)) ** 2
                den += w
            brier = num / den if den else 0.25
            skill = 0.25 - brier
            w = prior * math.exp(LAMBDA * skill)
            tuned = True
        else:
            brier, skill, w = None, None, prior
            tuned = False
        out[k] = w
        detail[k] = dict(n=n, brier=brier, skill=skill, prior=prior,
                         weight=w, tuned=tuned)
    s = sum(out.values()) or 1.0
    for k in out:
        out[k] = out[k] / s
    for k in detail:
        detail[k]["weight"] = out[k]
    return out, detail


def total_n(d):
    """已结算笔数——决定冷启动收缩幅度"""
    return sum(1 for it in d.get("items", []) if it.get("settled"))


def shrink(p, n):
    """样本少时把极端概率拉回 0.5（含先验样本数，见 SHRINK_N0）"""
    ne = float(n) + SHRINK_N0
    k = ne / (ne + SHRINK_K)
    return 0.5 + (p - 0.5) * k


# ------------------------------------------------- 个人适配层
def profile():
    """
    从真实交易统计「什么样的建议适合你」。
    这是区别于通用技术指标的关键：同样的看多信号，对你值不值得做，
    取决于你的历史执行特征。
    """
    try:
        trades = E.load_trades()
    except Exception:
        trades = []
    buckets = [("<1h", 0, 1), ("1-4h", 1, 4), ("4-8h", 4, 8),
               ("8-24h", 8, 24), (">24h", 24, 1e9)]
    res = {}
    for name, lo, hi in buckets:
        ts = [t for t in trades
              if t.get("hold_hours") is not None and lo <= t["hold_hours"] < hi]
        if not ts:
            res[name] = dict(n=0, win=0.0, pnl=0.0)
            continue
        win = sum(1 for t in ts if (t.get("pnl") or 0) > 0) / len(ts)
        res[name] = dict(n=len(ts), win=win, pnl=sum(t.get("pnl") or 0 for t in ts))
    by_style = {}
    for t in trades:
        s = t.get("style") or "?"
        by_style.setdefault(s, []).append(t.get("pnl") or 0)
    style = {k: dict(n=len(v), pnl=sum(v)) for k, v in by_style.items()}
    return dict(buckets=res, style=style, total=len(trades))


def profile_note(pf, horizon):
    """
    把预测周期映射到你历史的强势/弱势区间，给出个性化折扣。
    horizon=1 → 日内（<1h~1-4h 档）
    horizon=5 → 数日（4-8h~8-24h 档）
    horizon=10 → 跨周（>24h 档）
    """
    b = pf.get("buckets", {})
    if horizon <= 1:
        keys, label = ["<1h", "1-4h"], "日内（<4h）"
    elif horizon <= 5:
        keys, label = ["4-8h", "8-24h"], "数日（4-24h）"
    else:
        keys, label = [">24h"], "跨周（>24h）"
    ns = sum((b.get(k) or {}).get("n", 0) for k in keys)
    pnl = sum((b.get(k) or {}).get("pnl", 0.0) for k in keys)
    if ns == 0:
        return dict(label=label, n=0, pnl=0.0, factor=1.0,
                    text=f"{label}：无历史样本，不做个人折扣")
    wins = sum((b.get(k) or {}).get("win", 0) * (b.get(k) or {}).get("n", 0)
               for k in keys)
    wr = wins / ns
    # 亏损区间 → 建议强度打折（最低 0.55，不至于一刀切禁掉）
    if pnl < 0 and ns >= 3:
        factor = max(0.55, 0.75 if wr < 0.5 else 0.85)
        text = (f"{label}：历史 {ns} 笔，净额 {pnl:+.0f} 元、胜率 {wr*100:.0f}% "
                f"→ 你的弱势区间，建议强度 ×{factor:.2f}")
    elif pnl > 0 and ns >= 3:
        factor = 1.15 if wr >= 0.5 else 1.0
        text = (f"{label}：历史 {ns} 笔，净额 {pnl:+.0f} 元、胜率 {wr*100:.0f}% "
                f"→ 你的强势区间，建议强度 ×{factor:.2f}")
    else:
        factor = 1.0
        text = f"{label}：历史 {ns} 笔，样本偏少，暂不折扣"
    return dict(label=label, n=ns, pnl=pnl, factor=factor, text=text)


# ------------------------------------------------- 幅度区间
def band_estimate(rows, px, horizon, lo_q=0.20, hi_q=0.80):
    """
    用历史同周期的实际收益分布估区间，而不是 ATR×√n（那假设正态且
    独立，期货明显不满足）。取 20%/80% 分位 → 60% 置信区间。
    """
    cs = _fmt_rows(rows)
    if len(cs) < horizon + 30:
        return None
    rets = []
    for i in range(len(cs) - horizon):
        a, b = cs[i], cs[i + horizon]
        if a and b:
            rets.append((b - a) / a)
    if len(rets) < 30:
        return None
    rets.sort()
    def q(p):
        idx = min(len(rets) - 1, max(0, int(p * len(rets))))
        return rets[idx]
    lo, hi = q(lo_q), q(hi_q)
    return dict(lo=px * (1 + lo), hi=px * (1 + hi),
                lo_pct=lo * 100, hi_pct=hi * 100, n=len(rets))


# ------------------------------------------------- 生成预测
def _due_date(rows, horizon):
    """按日历推算到期日，跳过周末。返回 YYYY-MM-DD 或 None。"""
    try:
        last = str(rows[-1].get("date") or rows[-1].get("datetime") or "")[:10]
        d0 = dt.datetime.strptime(last, "%Y-%m-%d")
    except Exception:
        return None
    d, added, guard = d0, 0, 0
    while added < horizon and guard < 400:
        d += dt.timedelta(days=1)
        guard += 1
        if d.weekday() < 5:          # 0-4 = 周一至周五
            added += 1
    return d.strftime("%Y-%m-%d")


def make(symbol, horizon=5, price=None, style="swing", equity=None):
    symbol = symbol.upper()
    base = E._contract_base(symbol) or symbol
    rows = H.load(f"{base}0")
    if not rows or len(rows) < 60:
        return dict(ok=False, msg=f"{base} 历史数据不足（需 ≥60 条）")

    an = T.analyze(rows, price=price, tf="daily")
    if not an:
        return dict(ok=False, msg="技术指标计算失败（数据不足 30 条有效K线）")
    px = an["price"]
    atrv = an.get("atr") or 0.0

    # --- 各因子的 P(up)
    fac_p = {}
    for k, (sc, _w, _desc) in (an.get("scores") or {}).items():
        p = _score_to_p(sc)
        if p is not None:
            fac_p[k] = p
    if not fac_p:
        return dict(ok=False, msg="所有因子均无有效取值")

    d = load()
    W0, wdetail = factor_weights(d)
    n_done = total_n(d)

    # --- 实验室修正：去冗余 + 符号稳定性惩罚（失败则回退原权重）
    lab = None
    try:
        import forecastlab as FL
        lab = FL.lab_weights(base, horizon, base_w=W0)
        W = lab["weights"]
    except Exception:
        W = W0

    # --- 加权合成
    num = den = 0.0
    for k, p in fac_p.items():
        w = W.get(k, 0.0)
        num += p * w
        den += w
    p_raw = num / den if den else 0.5

    # --- 概率校准
    #   优先用 Platt（基于上千笔回填样本拟合，已含样本外门控）；
    #   没有回填数据时才退回冷启动收缩。
    #   ⚠ 有 Platt 参数时【不再叠加 shrink】—— shrink 会把已校准的
    #     概率拉回 0.5，等于把校准结果抹掉。
    cfg = None
    try:
        import forecastlab as FL
        cfg = FL.get_platt(base, horizon)
    except Exception:
        cfg = None
    if cfg:
        p_cal = platt_apply_local(cfg, p_raw)
        cal_src = ("Platt校准(采用)" if cfg.get("adopted")
                   else "Platt已弃用→恒定历史频率")
    else:
        p_cal = shrink(p_raw, n_done)
        cal_src = f"冷启动收缩(n={n_done})"

    # --- 幅度区间
    band = band_estimate(rows, px, horizon)

    # --- 个人适配
    pf = profile()
    pn = profile_note(pf, horizon)

    # --- 到期日
    #   ⚠ 不能取 rows[idx+horizon] —— 历史库里没有未来K线，那样 min() 会退回到
    #     最后一根，算出的到期日就是「过去」，结算逻辑会立刻误判为已到期。
    #     必须按日历推算（跳过周末）。
    due = _due_date(rows, horizon)

    # --- 分辨率检验：模型能否区分「这一次」
    #    没有区分度时，概率只是历史频率，不能用于本次交易的 EV 计算。
    res_info = None
    try:
        import forecastlab as FL
        res_info = FL.resolution(base, horizon)
    except Exception:
        res_info = None

    # --- 建议（算出来的，不是"看多"的同义词）
    advice = build_advice(symbol, base, p_cal, px, atrv, horizon,
                          style, equity, p_raw, pn, band,
                          res_info=res_info, cal_src=cal_src)

    item = dict(
        id=(max([x.get("id", 0) for x in d.get("items", [])] or [0]) + 1),
        created=_now(), symbol=symbol, base=base, horizon=horizon,
        style=style, base_px=px, atr=atrv,
        p_up=round(p_cal, 4), p_raw=round(p_raw, 4),
        shrink_k=round((n_done + SHRINK_N0) / (n_done + SHRINK_N0 + SHRINK_K), 4),
        factors={k: round(v, 4) for k, v in fac_p.items()},
        weights={k: round(v, 4) for k, v in W.items()},
        band=(dict(lo_pct=round(band["lo_pct"], 2), hi_pct=round(band["hi_pct"], 2),
                   lo=round(band["lo"], 0), hi=round(band["hi"], 0))
              if band else None),
        profile=dict(label=pn["label"], n=pn["n"], pnl=round(pn["pnl"], 0),
                     factor=pn["factor"], text=pn["text"]),
        advice=advice,
        cal=dict(src=cal_src,
                 a=(cfg.get("a") if cfg else None),
                 b=(cfg.get("b") if cfg else None),
                 adopted=(cfg.get("adopted") if cfg else None),
                 res=(res_info or {}).get("res"),
                 usable=(res_info or {}).get("usable")),
        due=due, settled=False, outcome=None, actual_ret=None,
        adopted=None, adopted_at=None, adopted_note="",
    )
    d["items"].append(item)
    save(d)
    return dict(ok=True, item=item, weights_detail=wdetail, profile=pf,
                analyze=an, n_done=n_done)


# ------------------------------------------------- 建议
def _settled_n():
    try:
        return sum(1 for x in load().get("items", []) if x.get("settled"))
    except Exception:
        return 0


def build_advice(symbol, base, p_up, px, atrv, horizon, style, equity,
                 p_raw, pn, band, res_info=None, cal_src=""):
    """
    实质性建议：给出「做/不做 + 具体手数止损目标 + 期望值 + 理由」。
    不做同样是建议，而且往往最有价值。

    res_info：实验室的分辨率检验结果。若为「无区分度」，则概率只是历史
    频率，EV 计算不成立 —— 此时必须阻断，而不是给出一个看似合理的建议。
    """
    eq = equity if equity else E.load_config().get("equity") or E.DEFAULT_EQUITY
    side = "long" if p_up >= 0.5 else "short"
    conf = abs(p_up - 0.5) * 2          # 0..1
    reasons, blocks = [], []

    # ---- 硬门槛：风控（熔断/日历）
    try:
        cb = E.circuit_status(eq) if hasattr(E, "circuit_status") else None
    except Exception:
        cb = None

    sp = E.spec(base, px, style=style)
    m = sp.get("mult") or 1
    st = E.STYLES.get(style, E.STYLES["swing"])
    stop_w = atrv * st["stop_mult"]
    rr = st["rr"]
    risk_pct = st["max_risk"]
    # ⚠ 与 build_plan 同源：硬阻断用纪律线 loss_cap，风格预算只作建议。
    #   之前这里用 2% 当硬上限，于是 forecast 对 NI 报
    #   "1962 > 上限 590（2.0%）"，而纪律线是 1000 —— 三套口径互相打架。
    try:
        _loss_cap = float((E.load_config() or {}).get("loss_cap") or 1000.0)
    except Exception:
        _loss_cap = 1000.0

    # 手数由风险预算倒推（与 plan 同口径）
    qty = int(eq * risk_pct // (stop_w * m)) if stop_w > 0 else 0
    if qty < 1 and stop_w * m <= _loss_cap:
        qty = 1           # 纪律线内：允许 1 手，不再硬阻断
    max_q = E.dyn_max_qty(sp, eq)
    qty = min(qty, max_q)

    r_amt = stop_w * m * max(qty, 1)
    fee = E.fee_per_side(sp, px, qty=max(qty, 1)) * 2

    # 期望值：用预测概率加权
    if side == "long":
        stop = px - stop_w
        target = px + stop_w * rr
        gain = (target - px) * m * max(qty, 1)
        loss = (px - stop) * m * max(qty, 1)
    else:
        stop = px + stop_w
        target = px - stop_w * rr
        gain = (px - target) * m * max(qty, 1)
        loss = (stop - px) * m * max(qty, 1)
    p_win = p_up if side == "long" else (1 - p_up)
    ev = p_win * gain - (1 - p_win) * loss - fee
    # ⚠ qty<1 时实际无法执行，EV 只是「假设能开 1 手」的理论值，必须标注，
    #   否则会出现「EV 为正但根本做不了」的误导。
    ev_theoretical = (qty < 1)

    # 个人适配折扣作用于 EV 与信心
    pfactor = pn.get("factor", 1.0)
    ev_adj = ev * pfactor

    # ---- 决策：区分「硬阻断」与「软阻断」
    #   硬阻断 = 风控/资金，客观做不了，提高把握也没用
    #   软阻断 = 置信度不足，是「暂时别做」，必须给出触发条件
    hard, soft = [], []
    if qty < 1:
        # ⚠ 原按 need_eq = 手风险 ÷ (loss_cap/权益) 反推，隐含"纪律线随权益
        #   等比放大"。但 loss_cap 是【绝对额】，权益涨到 58,285 时 1 手风险
        #   仍是 1,975 > 1,000 —— 攒钱根本解决不了。给出真正的卡点：
        #   止损超线（换品种/缩止损）或 保证金超限（按 40% 上限反推权益）。
        try:
            _mg1 = E.margin(sp, px, 1)
            _cap = float((E.load_config() or {}).get("fit_margin_cap") or 0.40)
        except Exception:
            _mg1, _cap = 0.0, 0.40
        if _mg1 > 0 and _mg1 > _cap * eq:
            _need = _mg1 / _cap
            _why = (f"实际卡在【保证金】：1 手 {_mg1:,.0f} 元，"
                    f"需权益 ≥ {_need:,.0f} 元才能压到 {_cap*100:.0f}% 以内")
        else:
            _need = 0
            _why = ("纪律线是绝对额，权益增长不会降低 1 手风险，"
                    "攒钱解决不了 —— 只能换更小颗粒度品种或改用更窄止损的风格")
        hard.append(dict(
            kind="budget",
            text=(f"风险预算不足：止损宽 {stop_w:.0f} 元/吨 ×{m} 吨 = "
                  f"{stop_w*m:.0f} 元/手 > 单笔亏损硬上限 {_loss_cap:.0f} 元"
                  f"（纪律线；风格建议预算 {eq*risk_pct:.0f} 元 / {risk_pct*100:.1f}%）"),
            fix=(f"要么权益增至 {_need:,.0f} 元（{_why}），"
                 f"要么换更小颗粒度品种，要么改用更窄止损的日内风格")
                 if _need else _why))
    if conf < 0.12:
        soft.append(f"方向置信度仅 {conf*100:.0f}%（P={p_up:.3f}），"
                    f"接近抛硬币，暂不具备统计优势")
    if ev_adj <= 0:
        soft.append(f"期望值 {ev_adj:+.0f} 元 ≤ 0（已含手续费 {fee:.0f} 元）")

    # ---- 无区分度阻断（最关键的一条）
    #   Brier 低 ≠ 可交易。一个恒定输出 0.69 的模型 Brier 可以很低，
    #   但分辨率为 0 —— 它无法区分「这一次」与历史上任何一次，
    #   用它交易等于无脑做多。必须阻断，否则高置信度会误导下单。
    if res_info and res_info.get("usable") is False:
        hard.append(dict(
            kind="resolution",
            text=(f"模型无区分度：分辨率 RES={res_info.get('res', 0):.4f}≈0"
                  f"（噪声底线 {res_info.get('noise_floor', 0):.4f}），"
                  f"概率实为历史频率，无法判断「本次」与历史何异"),
            fix=("该结论来自 "
                 f"{res_info.get('n', 0)} 笔回填样本的样本外检验。"
                 "要恢复可交易性，需引入本模型之外的信息"
                 "（如基本面、跨市场、订单流），而非调参")))

    blocks = [x["text"] if isinstance(x, dict) else x for x in hard] + soft
    do = not blocks

    if do:
        action = f"建议{'做多' if side=='long' else '做空'} {qty} 手"
        reasons.append(f"合成概率 P(up)={p_up:.3f}，方向偏{'多' if side=='long' else '空'}")
        reasons.append(f"期望值 {ev_adj:+.0f} 元（未折扣 {ev:+.0f}，个人系数 ×{pfactor:.2f}）")
    else:
        action = "建议观望（不做）"

    reasons.append(pn.get("text", ""))
    if cal_src:
        reasons.append(f"校准方式：{cal_src}")
    if res_info:
        reasons.append(
            f"自检：Brier {res_info.get('brier', 0):.4f} = "
            f"可靠性 {res_info.get('rel', 0):.4f} − 分辨率 "
            f"{res_info.get('res', 0):.4f} + 不确定性 "
            f"{res_info.get('unc', 0):.4f}"
            f"（{'有区分度' if res_info.get('usable') else '无区分度'}）")
    if band:
        reasons.append(f"{horizon}日区间参考：{band['lo']:.0f} ~ {band['hi']:.0f}"
                       f"（{band['lo_pct']:+.1f}% ~ {band['hi_pct']:+.1f}%）")

    # ---- 触发条件：不做也要说清「什么情况下会变成做」
    #    没有条件的"观望"等于没建议。
    trig = []
    if atrv and atrv > 0:
        go = 0.60 if side == "long" else 0.40
        trig.append(dict(
            kind="prob",
            text=(f"概率阈值：P(up) 需{'升' if side=='long' else '降'}至 "
                  f"{go:.2f} 才达可接受把握（当前 {p_up:.3f}）")))
        # 用 ATR 给出「走多远算确认」的量级
        trig.append(dict(
            kind="price",
            text=(f"价格确认：{'上破' if side=='long' else '下破'} "
                  f"{px + (atrv if side=='long' else -atrv):,.0f}"
                  f"（±1×ATR≈{atrv:,.0f} 元）后再评估")))
    if hard:
        for h in hard:
            if isinstance(h, dict) and h.get("fix"):
                trig.append(dict(kind="fix", text=h["fix"]))
    trig.append(dict(kind="sample",
                     text=f"样本条件：当前已结算 {_settled_n()} 笔，"
                          f"建议积累 ≥15 笔后权重自适应才充分生效"))

    return dict(
        action=action, do=do, side=side, qty=qty if do else 0,
        entry=px, stop=stop, target=target, rr=rr,
        r_amt=r_amt, risk_pct=(r_amt / eq if eq else 0),
        ev=ev, ev_adj=ev_adj, fee=fee, conf=conf,
        ev_theoretical=ev_theoretical,
        p_win=p_win, gain=gain, loss=loss,
        blocks=blocks, reasons=reasons, equity=eq,
        pfactor=pfactor, triggers=trig,
        hard_blocks=[x if isinstance(x, dict) else dict(kind="soft", text=x)
                     for x in hard],
        soft_blocks=soft,
    )


# ------------------------------------------------- 采用 / 不采用
def mark(id_, adopted, note=""):
    d = load()
    for it in d["items"]:
        if it.get("id") == id_:
            it["adopted"] = bool(adopted)
            it["adopted_at"] = _now()
            it["adopted_note"] = note or ""
            save(d)
            return dict(ok=True, item=it)
    return dict(ok=False, msg=f"未找到预测 #{id_}")


# ------------------------------------------------- 结算
def settle(verbose=True):
    """
    到期预测自动比对实际结果，并更新每个因子的 Brier 样本。
    这是自我优化的闭环：结算 → 因子权重变化 → 下次预测不同。
    """
    d = load()
    done, skipped = [], []
    cache = {}
    for it in d.get("items", []):
        if it.get("settled"):
            continue
        due = it.get("due")
        base = it.get("base") or it.get("symbol")
        if base not in cache:
            try:
                cache[base] = H.load(f"{E._contract_base(base) or base}0")
            except Exception:
                cache[base] = []
        rows = cache[base] or []
        if not rows:
            skipped.append((it.get("id"), "无行情数据"))
            continue
        last = rows[-1]
        ldate = str(last.get("date") or last.get("datetime") or "")[:10]
        if not due or ldate < due:
            skipped.append((it.get("id"), f"未到期（到期 {due}，最新 {ldate}）"))
            continue
        # 找到 due 那天及之后第一根的收盘
        actual = None
        for r in rows:
            rd = str(r.get("date") or r.get("datetime") or "")[:10]
            if rd >= due:
                actual = float(r.get("close") or r.get("c") or 0)
                break
        if not actual:
            skipped.append((it.get("id"), "未找到到期日收盘价"))
            continue
        base_px = float(it.get("base_px") or 0)
        if base_px <= 0:
            skipped.append((it.get("id"), "基准价无效"))
            continue
        ret = (actual - base_px) / base_px
        outcome = 1 if ret > 0 else 0
        it["settled"] = True
        it["actual_ret"] = round(ret, 6)
        it["outcome"] = outcome
        it["settled_at"] = _now()
        it["actual_px"] = round(actual, 2)
        # 更新因子级样本
        fs = d.setdefault("factor_stats", {})
        for k, p in (it.get("factors") or {}).items():
            st = fs.setdefault(k, {"hist": []})
            st.setdefault("hist", []).append([round(float(p), 4), outcome])
            if len(st["hist"]) > 300:
                st["hist"] = st["hist"][-300:]
        done.append(dict(id=it.get("id"), symbol=it.get("symbol"),
                         p=it.get("p_up"), ret=round(ret * 100, 2),
                         outcome=outcome,
                         hit=(1 if it.get("p_up", 0.5) >= 0.5 else 0) == outcome,
                         adopted=it.get("adopted")))
    if done:
        save(d)
    return dict(done=done, skipped=skipped)


# ------------------------------------------------- 统计与校准
def stats():
    d = load()
    items = [x for x in d.get("items", []) if x.get("settled")]
    if not items:
        return dict(n=0)
    bs, hits = [], 0
    for it in items:
        p = float(it.get("p_up", 0.5))
        o = it.get("outcome", 0)
        bs.append((p - o) ** 2)
        if ((1 if p >= 0.5 else 0) == o):
            hits += 1
    brier = sum(bs) / len(bs)

    # 校准表
    cal = []
    for lo, hi in BANDS:
        sel = [x for x in items if lo <= (x.get("p_up") or 0.5) < hi]
        # 对称处理下侧（P<0.5 时按 P(down) 归档）
        sel += [x for x in items
                if (1 - lo) >= (x.get("p_up") or 0.5) > (1 - hi)]
        if not sel:
            cal.append(dict(lo=lo, hi=hi, n=0))
            continue
        occ = sum(1 for x in sel
                  if ((1 if (x.get("p_up") or 0.5) >= 0.5 else 0))
                  == x.get("outcome"))
        cal.append(dict(lo=lo, hi=hi, n=len(sel), freq=occ / len(sel)))

    # 采用 / 不采用 分离统计
    ad = [x for x in items if x.get("adopted") is True]
    nad = [x for x in items if x.get("adopted") is False]
    def _grp(g):
        if not g:
            return dict(n=0)
        h = sum(1 for x in g
                if ((1 if (x.get("p_up") or 0.5) >= 0.5 else 0))
                == x.get("outcome"))
        b = sum((float(x.get("p_up", 0.5)) - x.get("outcome", 0)) ** 2 for x in g)
        return dict(n=len(g), hit=h / len(g), brier=b / len(g))
    return dict(n=len(items), hit=hits / len(items), brier=brier,
                cal=cal, adopted=_grp(ad), not_adopted=_grp(nad),
                pending=sum(1 for x in d.get("items", []) if not x.get("settled")))

