# -*- coding: utf-8 -*-
"""
期货公司结算单解析（自动建仓 / 自动记成交）

为什么需要它：
  手工录入持仓有两个问题 —— ① 遗漏（持仓没登记就不会预警）
  ② 录错（方向/手数写反，风控参数全错）。
  而期货公司每天都会发结算单，把它直接解析进来是最可靠的来源。

支持的格式
  - 文本结算单（.txt）：国内期货公司最常见的「客户交易结算日报」纯文本格式
  - CSV：导出表格
  - Excel：.xls/.xlsx（需 openpyxl / xlrd）

自动识别的表
  1. 持仓汇总 / 持仓明细  → 建仓
  2. 成交明细             → 记交易（含手续费，用于滑点/成本校准）
  3. 资金状况             → 校验权益

⚠ 各家期货公司的表头措辞差异很大，本模块用「关键词模糊匹配」定位，
   匹配不上时会明确报错并列出它实际看到的表头，方便你手工指定。
"""
import os
import re


# ================================================================ 列名词库
# 每个字段给一组候选关键词，命中任一即认为匹配
FIELD_KEYWORDS = {
    "symbol":   ["品种", "合约", "商品", "代码", "symbol", "instrument", "instrumentid"],
    "side":     ["方向", "买卖", "多空", "买/卖", "side", "direction", "bs"],
    "qty":      ["手数", "持仓量", "数量", "持仓", "qty", "quantity", "position", "volume"],
    "entry":    ["开仓价", "成交价", "成本价", "均价", "开仓均价", "entry", "price", "avgprice"],
    "pnl":      ["浮动盈亏", "持仓盈亏", "盯市盈亏", "盈亏", "pnl", "profit"],
    "margin":   ["保证金", "占用保证金", "margin"],
    "time":     ["成交时间", "时间", "日期", "time", "date"],
    "fee":      ["手续费", "费用", "fee", "commission"],
    "contract": ["合约月份", "月份", "contract", "deliverymonth"],
}


def _norm(s):
    """归一化：去空格/冒号/星号，转小写"""
    if s is None:
        return ""
    return re.sub(r"[\s:*\-_/（）()\[\]]", "", str(s)).lower()


def match_field(header):
    """把表头映射到标准字段名；返回 (字段名, 原始表头) 或 (None, 原始表头)"""
    h = _norm(header)
    if not h:
        return None, header
    for field, kws in FIELD_KEYWORDS.items():
        for kw in kws:
            if _norm(kw) == h:
                return field, header
    # 次优：包含匹配（避免 "手数" 被 "持仓量" 抢走，按最长关键词优先）
    best, bestlen = None, 0
    for field, kws in FIELD_KEYWORDS.items():
        for kw in kws:
            nk = _norm(kw)
            if nk and nk in h and len(nk) > bestlen:
                best, bestlen = field, len(nk)
    return best, header


def parse_side(v):
    """方向归一化：买/多 → long；卖/空 → short"""
    s = _norm(v)
    if s in ("", ):
        return None
    if any(k in s for k in ("买", "多", "buy", "b", "long")):
        return "long"
    if any(k in s for k in ("卖", "空", "sell", "s", "short")):
        return "short"
    return None


# 中文名 → 代码（结算单常写中文名，如「沪镍」「不锈钢」）
CN_NAME_MAP = None


def _cn_map():
    global CN_NAME_MAP
    if CN_NAME_MAP is None:
        CN_NAME_MAP = {}
        try:
            import universe as U
            for code, d in U.ALL.items():
                nm = d.get("name") or ""
                CN_NAME_MAP[_norm(nm)] = code
                # 去掉「沪/郑/大」等前缀的简称也注册一份，便于模糊匹配
                if len(nm) > 2:
                    CN_NAME_MAP[_norm(nm[1:])] = code
        except Exception:
            pass
    return CN_NAME_MAP


def parse_symbol(v, fallback_cn=True):
    """
    品种代码归一化。
    结算单里常见写法：
      'ni2611'、'NI2611'      → 字母代码
      '沪镍'、'不锈钢'         → 中文名（需查表）
      '沪镍2611'              → 中文名+月份
    统一返回大写代码（如 'NI'）
    """
    s = str(v).strip()
    if not s:
        return None
    # ① 优先：含字母代码（合约列通常形如 ni2611）
    m = re.search(r"([A-Za-z]{1,2})\s*\d{0,4}", s)
    if m and re.match(r"^[A-Za-z]", s.strip()):
        return m.group(1).upper()
    # ② 中文名精确/前缀匹配
    cm = _cn_map()
    n = _norm(s)
    if n in cm:
        return cm[n]
    # 去掉尾部数字再匹配（沪镍2611 → 沪镍）
    n2 = _norm(re.sub(r"\d+$", "", s))
    if n2 in cm:
        return cm[n2]
    # 中文名包含匹配（取最长，避免「玉米」命中「玉米淀粉」）
    best, bl = None, 0
    for k, code in cm.items():
        if len(k) >= 2 and k in n and len(k) > bl:
            best, bl = code, len(k)
    if best:
        return best
    # ③ 兜底：任意字母
    m2 = re.match(r"^([A-Za-z]{1,2})", s)
    return m2.group(1).upper() if m2 else None


def parse_contract(v):
    """提取合约月份：'ni2611' → '2611'"""
    s = str(v).strip()
    m = re.search(r"(\d{3,4})", s)
    return m.group(1) if m else None


def _num(v):
    """数字清洗：去逗号、括号、百分号"""
    if v is None:
        return None
    s = str(v).strip().replace(",", "").replace("(", "-").replace(")", "")
    s = s.replace("%", "").replace("￥", "").replace("$", "").replace("元", "")
    if s in ("", "-", "--"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


# ================================================================ 文本结算单
def _split_tables(text):
    """
    把纯文本结算单切成若干张表。
    常见格式：
        ┌── 或用 ==== / ---- 分隔线
        表标题独占一行，如「持仓汇总」「成交明细」
    """
    lines = text.split("\n")
    tables = []
    cur_title, cur_rows = None, []
    for ln in lines:
        s = ln.strip()
        # 分隔线
        if re.fullmatch(r"[=\-─═─_|+ ]{4,}", s):
            continue
        # 标题：短、无数字堆积、常带关键词
        if s and len(s) <= 20 and not re.search(r"\d[\d,]*\.\d", s) and not s.startswith("|"):
            low = _norm(s)
            if any(k in low for k in ("持仓", "成交", "资金", "委托", "平仓", "position",
                                      "trade", "fund", "account")):
                if cur_title and cur_rows:
                    tables.append((cur_title, cur_rows))
                cur_title, cur_rows = s, []
                continue
        if s:
            cur_rows.append(s)
        elif cur_title and cur_rows:
            tables.append((cur_title, cur_rows))
            cur_title, cur_rows = None, []
    if cur_title and cur_rows:
        tables.append((cur_title, cur_rows))
    return tables


def _rows_to_records(title, rows):
    """
    把一张表的文本行转成记录。
    策略：找到含关键词最多的那行当表头，其后的数据行按列切分。
    """
    if not rows:
        return [], None
    # 找表头：包含 ≥2 个已知字段关键词的行
    best_i, best_score = -1, 0
    for i, r in enumerate(rows):
        n = _norm(r)
        score = sum(1 for f, kws in FIELD_KEYWORDS.items()
                    for k in kws if _norm(k) in n)
        if score > best_score:
            best_i, best_score = i, score
    if best_i < 0 or best_score < 2:
        return [], None
    header_line = rows[best_i]
    # 表头切分：优先按 | 或制表符，其次按 2+ 空格
    if "|" in header_line:
        heads = [x.strip() for x in header_line.split("|") if x.strip()]
        splitter = lambda x: [y.strip() for y in x.split("|") if y.strip()]
    elif "\t" in header_line:
        heads = [x.strip() for x in header_line.split("\t") if x.strip()]
        splitter = lambda x: [y.strip() for y in x.split("\t") if y.strip()]
    else:
        heads = re.split(r"\s{2,}", header_line.strip())
        splitter = lambda x: re.split(r"\s{2,}", x.strip())
    mapping = {}
    for j, h in enumerate(heads):
        f, _ = match_field(h)
        if not f:
            continue
        # ★ symbol 优先取「合约/代码」列（含字母代码），而非「品种」列（常是中文名）
        if f == "symbol":
            hh = _norm(h)
            precise = any(k in hh for k in ("合约", "代码", "instrument", "symbol"))
            if "symbol" in mapping:
                oldh = _norm(heads[mapping["symbol"]])
                old_precise = any(k in oldh for k in ("合约", "代码", "instrument", "symbol"))
                if not (precise and not old_precise):
                    continue
        if f not in mapping:
            mapping[f] = j
        elif f == "symbol":
            mapping[f] = j
    if "symbol" not in mapping:
        return [], heads
    recs = []
    for r in rows[best_i + 1:]:
        # ⚠ 结算单每张表末尾都有「合计 / 总计 / 小计」行，手数常为 0 且无价格。
        #   不跳过会把「合计」当成品种名、把 0 手当成有效持仓（实测：空持仓表
        #   解析出 4 条假持仓，且 entry 为 None 导致打印时 TypeError 崩溃）。
        if re.search(r"^(合计|总计|小计|total|sum)", _norm(r)):
            continue
        cells = splitter(r)
        if len(cells) < 2:
            continue
        d = {}
        for f, j in mapping.items():
            if j < len(cells):
                d[f] = cells[j]
        d["_title"] = title
        if d.get("symbol"):
            recs.append(d)
    return recs, heads


def parse_text(text):
    """解析纯文本结算单，返回 dict(positions=[], trades=[], fund={}, tables=[])"""
    tables = _split_tables(text)
    positions, trades, fund = [], [], {}
    seen_meta = []
    for title, rows in tables:
        recs, heads = _rows_to_records(title, rows)
        seen_meta.append((title, heads))
        kind = None
        low = _norm(title)
        if "持仓" in low:
            kind = "position"
        elif "成交" in low or "平仓" in low:
            kind = "trade"
        elif "资金" in low or "account" in low or "fund" in low:
            kind = "fund"
        for r in recs:
            if kind == "position":
                positions.append(_to_position(r))
            elif kind == "trade":
                trades.append(_to_trade(r))
    # 资金状况：抓「可用资金 / 客户权益 / 保证金占用」这类 key: value 行
    for m in re.finditer(r"(客户权益|可用资金|保证金占用|持仓保证金|动态权益|上日结存|"
                         r"当日结存|风险度|当日手续费|当日盈亏)"
                         r"[^\d\-]{0,40}(-?[\d,]+\.?\d*)", text):
        fund[m.group(1)] = _num(m.group(2))
    return dict(positions=positions, trades=trades, fund=fund,
                tables=seen_meta, n_tables=len(tables))


def _to_position(r):
    sym = parse_symbol(r.get("symbol", ""))
    side = parse_side(r.get("side", "")) or "long"
    qty = _num(r.get("qty"))
    entry = _num(r.get("entry"))
    return dict(symbol=sym, raw_symbol=r.get("symbol"),
                contract=parse_contract(r.get("symbol", "")),
                side=side, qty=int(qty) if qty else None,
                entry=entry, pnl=_num(r.get("pnl")),
                margin=_num(r.get("margin")))


def _to_trade(r):
    sym = parse_symbol(r.get("symbol", ""))
    qty = _num(r.get("qty"))
    return dict(symbol=sym, raw_symbol=r.get("symbol"),
                contract=parse_contract(r.get("symbol", "")),
                side=parse_side(r.get("side", "")) or "long",
                qty=int(qty) if qty else None,
                price=_num(r.get("entry")),
                fee=_num(r.get("fee")),
                time=r.get("time", ""), pnl=_num(r.get("pnl")))


# ================================================================ CSV / Excel
def parse_csv(path):
    import csv as _csv
    import io
    for enc in ("utf-8-sig", "gbk", "utf-8", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as f:
                sample = f.read()
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("无法识别文件编码（已尝试 utf-8/gbk/latin-1）")
    delim = "\t" if "\t" in sample.split("\n")[0] else ","
    rd = _csv.reader(io.StringIO(sample), delimiter=delim)
    rows = [r for r in rd if any(c.strip() for c in r)]
    if not rows:
        return dict(positions=[], trades=[], fund={}, tables=[], n_tables=0)
    # 表头 = 关键词命中最多的一行
    best_i, best_score = 0, -1
    for i, r in enumerate(rows[:10]):
        score = sum(1 for c in r if match_field(c)[0])
        if score > best_score:
            best_i, best_score = i, score
    heads = rows[best_i]
    mapping = {}
    for j, h in enumerate(heads):
        f, _ = match_field(h)
        if f and f not in mapping:
            mapping[f] = j
    positions, trades = [], []
    kind = "position"
    title_row = " ".join(rows[max(0, best_i - 1)])
    if any(k in _norm(title_row) for k in ("成交", "trade", "平仓")):
        kind = "trade"
    for r in rows[best_i + 1:]:
        if not any(c.strip() for c in r):
            continue
        d = {}
        for f, j in mapping.items():
            if j < len(r):
                d[f] = r[j]
        if not d.get("symbol"):
            continue
        (trades if kind == "trade" else positions).append(
            _to_trade(d) if kind == "trade" else _to_position(d))
    return dict(positions=positions, trades=trades, fund={},
                tables=[("CSV", heads)], n_tables=1)


def parse_excel(path):
    try:
        import openpyxl
    except ImportError:
        raise RuntimeError("需要 openpyxl：pip install openpyxl")
    wb = openpyxl.load_workbook(path, data_only=True)
    all_pos, all_tr, tables = [], [], []
    for ws in wb.worksheets:
        rows = [[("" if c is None else str(c)) for c in r]
                for r in ws.iter_rows(values_only=True)]
        rows = [r for r in rows if any(c.strip() for c in r)]
        if not rows:
            continue
        best_i, best_score = 0, -1
        for i, r in enumerate(rows[:12]):
            score = sum(1 for c in r if match_field(c)[0])
            if score > best_score:
                best_i, best_score = i, score
        if best_score < 2:
            continue
        heads = rows[best_i]
        mapping = {}
        for j, h in enumerate(heads):
            f, _ = match_field(h)
            if f and f not in mapping:
                mapping[f] = j
        # ⚠ 原逻辑只看"表头上一行 + sheet名"里的关键词判 trade/position，
        #   实测会张冠李戴：第一个 sheet（客户交易结算日报）里含"期货成交汇总"，
        #   但上一行是"其它资金明细"，于是被判成 position → 空持仓表却解析出
        #   4 条假持仓、成交表被当成持仓、且 price 为 None 导致打印 TypeError。
        #   改为：sheet 名优先 → 表头字段兜底。
        kind = None
        t = _norm(str(ws.title))
        # 「品种汇总 / 期权品种汇总 / 证券买卖汇总」是统计表，手数是开+平的
        #   总成交量而非持仓 —— 实测把「品种汇总 NI 2手」当成持仓，而真实持仓为 0。
        if any(k in t for k in ("汇总", "统计")):
            tables.append((ws.title, heads))
            continue
        # 「平仓明细」是「成交明细」的子集，再取一次会重复记账
        if "平仓" in t and "成交" not in t:
            tables.append((ws.title, heads))
            continue
        if any(k in t for k in ("持仓", "position")):
            kind = "position"
        elif any(k in t for k in ("成交", "平仓", "trade")):
            kind = "trade"
        if kind is None:
            _hset = {f for f in mapping}
            if "side_pos" in _hset or "qty_long" in _hset:
                kind = "position"
            elif "time" in _hset or "open_close" in _hset:
                kind = "trade"
            else:
                kind = "position"
        for r in rows[best_i + 1:]:
            # 跳过合计/总计行（手数常为 0、无价格，会被当成有效记录）
            if re.search(r"^(合计|总计|小计|total|sum)", _norm("".join(r))):
                continue
            d = {}
            for f, j in mapping.items():
                if j < len(r):
                    d[f] = r[j]
            if not d.get("symbol"):
                continue
            rec = _to_trade(d) if kind == "trade" else _to_position(d)
            # 过滤无效记录：成交必须有价、持仓必须有手数
            if kind == "trade" and not (rec.get("price") or 0):
                continue
            if kind == "position" and not (rec.get("qty") or 0):
                continue
            (all_tr if kind == "trade" else all_pos).append(rec)
        tables.append((ws.title, heads))
    return dict(positions=all_pos, trades=all_tr, fund={},
                tables=tables, n_tables=len(tables))


# ================================================================ 统一入口
def parse(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xlsm", ".xls"):
        return parse_excel(path)
    if ext == ".csv":
        return parse_csv(path)
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        txt = f.read()
    try:
        with open(path, "r", encoding="gbk") as f:
            txt = f.read()
    except (UnicodeDecodeError, UnicodeError):
        pass
    return parse_text(txt)


def _norm_dt(v):
    """把结算单里各种日期写法归一到 'YYYY-MM-DD HH:MM'。
    支持：20260919 / 2026-09-19 / 2026/09/19 / 2026-09-19 09:30 等。
    解析不了返回空串（调用方自行回退）。
    """
    s_ = str(v or "").strip()
    if not s_:
        return ""
    m = re.match(r"^(\d{4})[-/]?(\d{1,2})[-/]?(\d{1,2})"
                 r"(?:[\sT](\d{1,2}):(\d{2}))?", s_)
    if not m:
        return ""
    y, mo, d = m.group(1), int(m.group(2)), int(m.group(3))
    hh = m.group(4)
    mm = m.group(5) or "00"
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return ""
    if hh is None:
        return f"{y}-{mo:02d}-{d:02d} 00:00"
    return f"{y}-{mo:02d}-{d:02d} {int(hh):02d}:{mm}"


def to_position_rows(parsed, equity=None):
    """
    转成系统内部持仓格式，并补齐止损/目标。
    缺止损时用 1.8×ATR，缺目标时 2×ATR。
    """
    import engine as E
    import market as M
    out, msgs = [], []
    for p in parsed["positions"]:
        sym = p.get("symbol")
        if not sym:
            msgs.append(f"跳过无法识别品种的行：{p.get('raw_symbol')}")
            continue
        try:
            sp = E.spec(sym, p.get("entry"))
        except Exception:
            msgs.append(f"跳过未知品种 {p.get('raw_symbol')}")
            continue
        qty = p.get("qty")
        if not qty:
            msgs.append(f"{sym} 手数缺失，跳过")
            continue
        entry = p.get("entry")
        if not entry:
            msgs.append(f"{sym} 开仓价缺失，跳过")
            continue
        atr, src, _ = M.get_atr(sym, style="swing", price=entry)
        stop_w = atr * 1.8
        side = p.get("side") or "long"
        sign = 1 if side == "long" else -1
        stop = entry - sign * stop_w
        target = entry + sign * stop_w * 2.0
        # ⚠ opened（开仓时间）此前【没有输出】：ni.py 的 --apply 用
        #   p.get("opened","") 取值，于是结算单导入的持仓开仓时间永远为空。
        #   后果与 trades.opened_at 缺失同类 —— 持仓在 `today`（按开仓
        #   时间口径）里永远归不了当日，watch 里"开仓"也显示空白。
        #   结算单通常只在成交明细给日期，持仓表常没有；此时回退到导入
        #   时刻（比留空有用：至少能归入"今天导入的仓"），并单独提示。
        opened = _norm_dt(p.get("time") or "")
        if not opened:
            import engine as _E
            opened = _E.now().strftime("%Y-%m-%d %H:%M")
            msgs.append(f"{sym} 结算单未给开仓日期，按导入时刻记为 {opened[:10]}")
        out.append(dict(symbol=sym, style="swing", side=side, entry=entry,
                        qty=qty, stop=round(stop, 2), target=round(target, 2),
                        atr=round(atr, 2), note="结算单导入", deadline="",
                        opened=opened, contract=p.get("contract") or ""))
        msgs.append(f"{sym} {side} {qty}手 @{entry:,.0f} → 止损 {stop:,.0f}"
                    f"（1.8×ATR，缺原始止损）")
    return out, msgs
