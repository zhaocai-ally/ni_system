# -*- coding: utf-8 -*-
"""
极端情景库（历史极端事件回放）

为什么需要它：
  参数化压力测试（stress 命令）只用「近年最大单日波动」这类连续分布，
  但真实危机不满足任何分布假设 —— 它们的共同特征是：
    ① 波动率与相关性同时失效（分散无效）
    ② 停板导致无法平仓（止损单不是保险）
    ③ 交易所介入（提保、扩板、暂停交易、甚至取消成交）
  这三点参数模型全都算不出来。

数据来源均为公开报道/交易所公告，见每条的 source 字段。
"""
import os
from engine import DATA_DIR

# ================================================================ 情景定义
SCENARIOS = [
    dict(
        id="wt2020",
        name="2020 负油价",
        date="2020-04-20",
        symbol_hint="SC / 原油系",
        sectors=("能化",),
        # 冲击：WTI 5月合约从开盘 $17.73 跌至结算 −$37.63
        shock_pct=-3.0597,          # 单日跌幅 305.97%（价格归零后再转负）
        shock_note="从 $17.73 跌至 −$37.63，单日 $55.90",
        limit_days=1,
        price_can_go_negative=True,
        negative_ok_symbols=("SC",),   # 仅原油系可能为负，其余品种一律停板封顶
        margin_mult=1.0,
        corr_to=1.0,                # 全板块同向
        unhedgeable=True,
        trigger="临近交割 + 库容耗尽 + 多头无法接货",
        note_domestic="发生在境外 CME 市场，无涨跌停保护；国内 SC 有停板，"
                      "但挂钩境外产品的账户（原油宝类）同样不受保护",
        lesson=[
            "价格可以为负 —— 止损单在归零过程中不会按计划价位成交",
            "发生在倒数第二个交易日：自然人必须更早离场",
            "中行原油宝当日暂停交易，持有人连平仓的机会都没有",
            "'跌到 0 就到底了'是错误假设，多头损失可以超过本金",
        ],
        source="CFTC 委员声明；CME 官方结算价 −37.63 美元/桶",
    ),
    dict(
        id="lme_ni2022",
        name="2022 LME 镍逼空",
        date="2022-03-07 ~ 03-08",
        symbol_hint="NI / 有色系",
        sectors=("有色",),
        shock_pct=2.48,             # 两日最多涨 248%（3/7 收涨 72.67%，盘中一度 89%）
        shock_note="3/7 收涨 72.67% 至 50300；3/8 盘中最高 101365，停盘前 80000 美元/吨",
        limit_days=2,
        price_can_go_negative=False,
        margin_mult=3.0,            # 交易所大幅提保
        corr_to=1.0,
        unhedgeable=True,
        trigger="地缘冲突 + 大额空头头寸被逼仓",
        lesson=[
            "LME 暂停交易，并【取消】3月8日 00:00 之后的所有镍成交",
            "取消成交意味着：即使你的止损被触发并成交，交易所也可能把它作废",
            "内盘沪镍跟随连续停板，空头无法平仓，两日累计可达 248%",
            "'止损单 = 最大损失' 在交易所干预下不成立",
        ],
        source="LME 公告；人民日报/21世纪经济报道（两日最多 247%~248%）",
    ),
    dict(
        id="flash2016",
        name="2016 双11夜盘闪崩",
        date="2016-11-11",
        symbol_hint="全品种（夜盘）",
        sectors=("能化", "农产品", "有色", "黑色"),
        shock_pct=-0.041,           # 文华商品指数 11 分钟 −4.1%
        shock_note="文华商品指数 21:40–21:51 从 159.64 跌至 153.02",
        limit_days=1,
        price_can_go_negative=False,
        margin_mult=1.0,
        corr_to=0.95,               # 11 个品种同时触及跌停
        unhedgeable=True,
        trigger="外盘突然跳水 + 国内夜盘流动性薄 + 程序化连锁",
        lesson=[
            "棉花主力 7 分钟从涨停直接打到跌停 —— 双向扫损",
            "PTA、橡胶、棕榈、豆油、菜粕、豆粕、棉花、沪锡、沪镍等 11 品种触及跌停",
            "当事人描述：'跌停也无法成交' —— 止损单在停板下形同虚设",
            "夜盘流动性远薄于日盘，抗风险能力有限时尤其不该持有夜盘敞口",
        ],
        source="中国证券网复盘报道（文华商品指数点位、11 个品种触及跌停）",
    ),
    dict(
        id="zcm2021",
        name="2021 动力煤连续跌停",
        date="2021-10-19 ~ 10-22",
        symbol_hint="ZC / 黑色系（政策敏感品种）",
        sectors=("黑色",),
        shock_pct=-0.30,            # 从 1982 高点跌逾 30%（3 个跌停）
        shock_note="1982 元/吨历史高点 → 1365，跌逾 30%，连续 3 个跌停板单边市",
        limit_days=3,
        price_can_go_negative=False,
        margin_mult=3.0,            # 2112/2201 合约保证金提至 30%
        corr_to=1.0,
        unhedgeable=True,
        trigger="政策强力干预 + 连续单边市",
        lesson=[
            "连续三个跌停板单边市 → 郑商所依风控办法第十七条扩板至 14%",
            "2112 及 2201 合约保证金标准提至【30%】（原约 10%）—— 占用瞬间翻三倍",
            "扩板不是保护：从 10% 扩到 14% 意味着单日可亏更多",
            "政策风险无法用技术分析预判，只能靠事前限仓",
        ],
        source="郑商所公告〔2021〕89号（10月22日）",
    ),
    dict(
        id="ic2015",
        name="2015 股灾 IC 连续跌停",
        date="2015-06 ~ 07",
        symbol_hint="IF / IC / IM / 股指",
        sectors=("金融",),
        shock_pct=-0.30,            # 上证 20 个交易日跌约 30%
        shock_note="上证 5000+ → 3500，20 个交易日跌 30%",
        limit_days=5,
        price_can_go_negative=False,
        margin_mult=2.0,
        corr_to=1.0,
        unhedgeable=True,
        trigger="杠杆去化 + 流动性枯竭 + 千股跌停",
        lesson=[
            "IC1507 主力合约在 6/26、6/29、7/1、7/7、7/8 连续跌停",
            "连续跌停期间完全无法止损，只能等开板",
            "现货千股跌停 → 卖出机制不畅 → 期指成为唯一出口，基差极端",
            "事后监管对股指投机交易实施严格限制（流动性长期受损）",
        ],
        source="中证网；中金所官网（IC 多次触及跌停板）",
    ),
]


def by_id(sid):
    for s in SCENARIOS:
        if s["id"] == sid:
            return s
    return None


def list_all():
    return SCENARIOS


# ================================================================ 情景应用
# 跨板块溢出系数：情景主发品种之外的品种受冲击的比例
# ⚠ 必须衰减 —— 否则把「原油跌 306%」直接套到沪镍上没有意义。
#   历史极端事件中，非主发品种也会跟跌，但幅度远小于主发品种。
SPILLOVER = 0.25


def _cap_by_limit(adverse, lim, limit_days, allow_overflow=False):
    """
    用涨跌停板封顶单品种损失。

    ⚠ 这是国内期货与境外市场的关键区别：
      国内品种有涨跌停板，单日/连续停板下的损失存在物理上限
      limit × limit_days。境外的负油价（无此保护）才可能出现穿仓。
      因此把 WTI −306% 直接套到沪镍上是不成立的，必须封顶。
    """
    cap = lim * max(1, limit_days)
    if allow_overflow:
        return adverse           # 允许穿仓（价格可为负 / 境外市场）
    if adverse > 0:
        return min(adverse, cap)
    return max(adverse, -cap)


def apply_to_portfolio(sc, holdings, equity=None, sector_of=None):
    # ⚠ 曾用字面量 100000.0 作默认 —— 账户规模改了它不变。
    #   改为 None 后从配置读，保持"配置改一处、全局生效"。
    if equity is None:
        try:
            import engine as _E
            equity = _E.load_config().get("equity", 100000.0)
        except Exception:
            equity = 100000.0
    """
    把情景应用到持仓，算最坏损失。

    holdings: [(symbol, signed_notional, name, mult, limit_pct)]
    sector_of: {symbol: sector} 用于判断品种是否在情景主发板块内

    计算逻辑（逐层加码，不是简单乘跌幅）：
      1. 主发板块品种 → 完整冲击；其他品种 → 冲击 × SPILLOVER（跨板块溢出）
      2. 停板 → 止损单失效，损失按【停板幅度 × 天数】累计（取其更坏者）
      3. 相关性趋同 → 分散失效，各腿损失直接相加（不再打折）
      4. 保证金突增 → 可能追保
    返回 gross_loss ≤ 0 为亏损；> 0 表示情景对该组合有利（不算风险）
    """
    if not holdings:
        return None
    corr_to = sc.get("corr_to", 1.0)
    shock = sc["shock_pct"]
    limit_days = sc.get("limit_days", 1)
    hit_sectors = set(sc.get("sectors", ()))
    sector_of = sector_of or {}

    rows = []
    gross_loss = 0.0
    for sym, signed, name, mult, lim in holdings:
        notional = abs(signed)
        side = 1 if signed > 0 else -1
        in_scope = sector_of.get(sym) in hit_sectors
        eff_shock = shock if in_scope else shock * SPILLOVER
        # 情景冲击方向：eff_shock<0 表示下跌，多头受损；>0 表示上涨，空头受损
        adverse = eff_shock if side > 0 else -eff_shock
        # ★ 停板封顶：国内品种单日/连续停板构成物理上限。
        #   只有「情景允许负价格」且「该品种确实可能负价格」才绕过封顶。
        #   否则把 WTI −306% 套到沪镍上是无意义的。
        neg_ok = sc.get("price_can_go_negative", False) and \
                 sym in sc.get("negative_ok_symbols", ())
        adverse = _cap_by_limit(adverse, lim, limit_days, allow_overflow=neg_ok)
        loss = notional * adverse
        gross_loss += loss          # 相关性趋同 → 直接相加，不打折
        rows.append(dict(symbol=sym, name=name, side="多" if side > 0 else "空",
                         notional=notional, adverse_pct=adverse, loss=loss,
                         in_scope=in_scope))
    # 保证金突增
    mm = sc.get("margin_mult", 1.0)
    total_notional = sum(abs(s) for _, s, _, _, _ in holdings)
    extra_margin = total_notional * 0.12 * (mm - 1.0)   # 粗估：原保证金率 12%

    return dict(scenario=sc, rows=rows, gross_loss=gross_loss,
                gross_loss_pct=gross_loss / equity,
                total_notional=total_notional,
                notional_x=total_notional / equity,
                extra_margin=extra_margin,
                margin_mult=mm,
                corr_to=corr_to,
                equity=equity,
                ruin=gross_loss <= -equity)


def affected_symbols(sc):
    """该情景影响的板块（用于匹配当前持仓）"""
    return sc.get("sectors", ())


def match_score(sc, sectors_in_portfolio):
    """情景与当前持仓板块的匹配度"""
    if not sectors_in_portfolio:
        return 0.0
    s = set(sc.get("sectors", ()))
    if not s:
        return 0.0
    hit = len(s & set(sectors_in_portfolio))
    return hit / len(s)
