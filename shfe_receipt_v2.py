"""上期所仓单日报 · 当期格式解析器（未接入系统主链）。

实测来源（2026-12-12 直连）：
  新门户 https://www.shfe.com.cn/data/tradedata/future/stockdata/dailystock_{YYYYMMDD}/ZH/all.html
    - 34 个 <table class="el-table_table">，每品种一个
    - <tr class="el-table__row special_row_type"> 给「品种名 + 单位：吨/千克/桶」
    - <tr class="el-table__row isTotal tdBorder"> 且第一格「总计」= 该品种仓单总量与增减
    - 注意有「保税商品总计」「完税商品总计」+「总计」三层，只取严格「总计」
  旧汇总 https://www.shfe.com.cn/data/tradedata/future/dailydata/{YYYYMMDD}dailystock.dat
    - JSON，o_cursor 内含 VARNAME/WRTWGHTS/WRTCHANGE 等
  可用日期列表 https://www.shfe.com.cn/data/tradedata/future/dailydata/stock_data_list.dat

⚠ 业务口径：页面注明「期货为已制成仓单的货物数量」；单位因品种而异
   （铜铝镍等=吨、黄金=千克、白银=千克、原油=桶），**不同单位不可横向相加**。
⚠ 公布日：日报对应交易日收盘后发布，available_date 取 trade_date+1，
   与系统 fundamentals.build_receipt_snapshot 同口径。
"""

import re
from html.parser import HTMLParser

# 页面品种名 → 系统 instruments.json 代码（仅列本系统 SHFE 品种）
NAME_TO_CODE = {
    "铜": "CU", "铝": "AL", "锌": "ZN", "铅": "PB", "镍": "NI", "锡": "SN",
    "氧化铝(仓库)": "AO", "氧化铝(厂库)": "AO", "天然橡胶": "RU",
    "纸浆(仓库)": "SP", "纸浆(厂库)": "SP", "燃料油": "FU",
    "石油沥青(仓库)": "BU", "石油沥青(厂库)": "BU", "黄金": "AU",
    "白银": "AG", "螺纹钢(仓库)": "RB", "螺纹钢(厂库)": "RB", "线材": "WR",
    "热轧卷板(仓库)": "HC", "热轧卷板(厂库)": "HC",
    "不锈钢(仓库)": "SS", "不锈钢(厂库)": "SS",
}

class _Tables(HTMLParser):
    """按 <table> 分块，保留每行文本与 class。"""
    def __init__(self):
        super().__init__()
        self.tables, self.cur, self.row, self.cell, self.row_cls = [], None, None, None, ""
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table" and "el-table_table" in (a.get("class") or ""):
            self.cur = []
        elif self.cur is not None and tag == "tr":
            self.row, self.row_cls = [], (a.get("class") or "")
        elif self.cur is not None and tag in ("td", "th"):
            self.cell = []
    def handle_data(self, d):
        if self.cell is not None:
            self.cell.append(d)
    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            if self.row is not None:
                self.row.append("".join(self.cell).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.cur is not None:
                self.cur.append((self.row_cls, self.row))
            self.row = None
        elif tag == "table" and self.cur is not None:
            self.tables.append(self.cur)
            self.cur = None


def _num(x):
    try:
        return float(str(x).replace(",", "").strip())
    except Exception:
        return None


def parse_all_html(html, trade_date=None):
    """返回 [{name, code, unit, volume, change, trade_date}]，每品种一行（总计）。"""
    p = _Tables()
    try:
        p.feed(html or "")
    except Exception:
        return []
    out = []
    for rows in p.tables:
        name, unit = "", ""
        totals = []          # (优先级, volume, change)
        details = []         # (volume, change)
        for cls, cells in rows:
            joined = " ".join(cells)
            if "special_row_type" in cls:
                name = cells[0] if cells else ""
                m = re.search(r"单位[：:]\s*(\S+)", joined)
                if m:
                    unit = m.group(1)
                continue
            if any(k in joined for k in ("地区", "仓库", "厂库", "期货", "增减")) \
                    and not any(_num(c) is not None for c in cells):
                continue     # 表头
            nums = [_num(c) for c in cells if _num(c) is not None]
            if len(nums) < 2:
                continue
            v, c = nums[-2], nums[-1]
            if "isTotal" in cls:
                # 严格「总计」优先，其次「保税/完税商品总计」，最后「合计」
                pri = 3 if any(x == "总计" for x in cells) else (
                    2 if "总计" in joined else 1)
                totals.append((pri, v, c, joined))
            else:
                details.append((v, c))
        vol = ch = None
        method = ""
        if totals:
            # 同优先级取最后一条（保税/完税商品总计往往是最后一层）
            best = max(t[0] for t in totals)
            cand = [t for t in totals if t[0] == best]
            _, vol, ch, _ = cand[-1]
            method = "total_row"
        elif details:
            vol = sum(x[0] for x in details)
            ch = sum(x[1] for x in details)
            method = "detail_sum"
        if name and vol is not None:
            out.append({"name": name, "code": NAME_TO_CODE.get(name, ""),
                        "unit": unit, "volume": vol, "change": ch,
                        "method": method, "trade_date": trade_date or ""})
    return out


def aggregate_by_code(rows):
    """同品种多表（仓库/厂库）合并；⚠ 仅当 unit 相同时合并。"""
    agg = {}
    for r in rows or []:
        c = r.get("code")
        if not c:
            continue
        a = agg.setdefault(c, {"code": c, "unit": r.get("unit", ""),
                               "volume": 0.0, "change": 0.0,
                               "tables": [], "unit_mixed": False})
        if a["unit"] != r.get("unit", ""):
            a["unit_mixed"] = True
        a["volume"] += r["volume"]
        a["change"] += r["change"]
        a["tables"].append(r["name"])
    return agg
