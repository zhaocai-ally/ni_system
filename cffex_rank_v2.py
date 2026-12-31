"""中金所成交持仓排名 · 当期格式解析器（三块并排，每块 4 列）。

⚠ 这是**候选模块，未接入系统主链**。
   依据：2026-12-11 合约 T2612 页面截图（交易日 20261211）。
   表头 3 个 colspan 格；列标题 12 格；每个数据行 12 格，
   依次是 [名次, 会员简称, 量, 增减] × 3。

⚠ 业务边界：中金所只有**金融期货**（T=10年期国债），
   本系统关注的是商品期货 NI / SS。就算解析成功，
   采回来的也不是沪镍/不锈钢的会员持仓，不产生业务增量。
   因此本模块只作「解析器范型」留档，是否接入由用户决定。

⚠ 公开的是**会员代理持仓排名**，不是「主力意图」；
   大户报告台账属监管内部、不对外公开。只做结构化，不做方向解读。
"""

SECTION_OF = {"成交量排名": "volume", "持买单量排名": "long",
              "持卖单量排名": "short"}
SKIP_WORDS = ("名次", "会员简称", "成交量排名", "持买单量排名",
              "持卖单量排名", "合计", "会员", "简称")


def parse_cffex_rank_v2(html, table_rows=None, num=None):
    """返回 [{member, section, volume, change, symbol}, ...]。

    table_rows / num 可注入，便于在**不 import 项目模块**的干净环境里跑断言。
    """
    if table_rows is None:
        import fundamentals as F
        table_rows, num = F.table_rows, F._num
    rows = table_rows(html)
    sections = []
    for r in rows:
        if r and any(c in SECTION_OF for c in r):
            sections = [SECTION_OF.get(c, "") for c in r if c in SECTION_OF]
            if len(sections) == 3:
                break
    if len(sections) != 3:
        return []
    out = []
    for r in rows:
        if len(r) < 12:
            continue
        joined = " ".join(r)
        if any(k in joined for k in SKIP_WORDS):
            continue
        for i, sec in enumerate(sections):
            g = r[i * 4:(i + 1) * 4]
            if len(g) < 4:
                continue
            name = (g[1] or "").strip()
            v, ch = num(g[2]), num(g[3])
            if not name or v is None:
                continue
            if any(k in name for k in ("会员", "名次", "合计", "简称")):
                continue
            out.append({"member": name, "section": sec, "symbol": "",
                        "volume": v,
                        "change": ch if ch is not None else 0.0})
    return out
