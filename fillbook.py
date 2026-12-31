# -*- coding: utf-8 -*-
"""成交流水补录（单笔 / 交互式）。

为什么要有这个模块
------------------
系统里已有三条记账入口，但都不适合"照着券商 App 把一笔成交敲进去"：

  open / close   —— 面向【当下】，时间一律取 now()，补不了历史
  log            —— 记【完整交易】，要同时知道开平两个价
  import-fills   —— 读【整张 CSV】，单笔补录也要先做张表

而券商 App 里看到的是【逐笔成交】，一行就是一次开或一次平：

    NI2612  2026/10/09 23:15:49  买开  119130  1

所以这里按【流水】记账：开仓一条、平仓一条，自动配对成完整交易。
配对不猜时间先后，按 合约 + 方向 + 手数 FIFO 精确匹配，结果可验算。

⚠ 时间戳精度：trades.json 全库是分钟精度（"%Y-%m-%d %H:%M"），
  秒级只存在本模块的 fills.json 里。持仓时长用秒级算（更准），
  入账时落到分钟，避免破坏 _dt() 等依赖分钟格式的下游解析。
"""

import os
import re
import json
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
FILLS_FILE = os.path.join(DATA, "fills.json")

# ---------------------------------------------------------------- 方向解析
# 买开/卖开 = 开仓；买平/卖平 = 平仓。
# ⚠ 平仓方向要【反着看】：买平是在平掉空单，卖平是在平掉多单。
#   直接把"买"当成多头会配对到错误的持仓上，盈亏符号也跟着反。
DIR_WORDS = {
    # 开仓
    "买开": ("buy", "open"), "多开": ("buy", "open"), "开多": ("buy", "open"),
    "买入开仓": ("buy", "open"), "买开仓": ("buy", "open"),
    "卖开": ("sell", "open"), "空开": ("sell", "open"), "开空": ("sell", "open"),
    "卖出开仓": ("sell", "open"), "卖开仓": ("sell", "open"),
    # 平仓
    "买平": ("buy", "close"), "平空": ("buy", "close"), "买入平仓": ("buy", "close"),
    "买平仓": ("buy", "close"), "空平": ("buy", "close"),
    "卖平": ("sell", "close"), "平多": ("sell", "close"), "卖出平仓": ("sell", "close"),
    "卖平仓": ("sell", "close"), "多平": ("sell", "close"),
    # 英文/缩写
    "BO": ("buy", "open"), "SO": ("sell", "open"),
    "BC": ("buy", "close"), "SC": ("sell", "close"),
    "BUYOPEN": ("buy", "open"), "SELLOPEN": ("sell", "open"),
    "BUYCLOSE": ("buy", "close"), "SELLCLOSE": ("sell", "close"),
    "OPENLONG": ("buy", "open"), "OPENSHORT": ("sell", "open"),
    "CLOSESHORT": ("buy", "close"), "CLOSELONG": ("sell", "close"),
    "B": ("buy", "open"), "S": ("sell", "open"),
}

OPEN_HINT = "买开/卖开（开仓）· 买平/卖平（平仓）"


def parse_dir(s):
    """方向串 → (bs, oc)；bs∈buy/sell，oc∈open/close。识别不了返回 None"""
    if s is None:
        return None
    t = re.sub(r"[\s\-_/,.]", "", str(s)).upper()
    if not t:
        return None
    if t in DIR_WORDS:
        return DIR_WORDS[t]
    # 中文原样再试一次（上面 upper 不影响中文，但去掉了空格）
    t2 = str(s).strip()
    if t2 in DIR_WORDS:
        return DIR_WORDS[t2]
    # "买 开" / "buy open" 这类分词写法
    m = re.findall(r"[\u4e00-\u9fa5]+|[A-Za-z]+", t2)
    if len(m) >= 2:
        bs = "buy" if m[0] in ("买", "BUY", "B", "LONG", "多") else \
             ("sell" if m[0] in ("卖", "SELL", "S", "SHORT", "空") else None)
        oc = "open" if m[1] in ("开", "OPEN", "O", "开仓") else \
             ("close" if m[1] in ("平", "CLOSE", "C", "平仓") else None)
        if bs and oc:
            return (bs, oc)
    return None


def side_of_open(bs):
    """开仓的买卖 → 持仓方向"""
    return "long" if bs == "buy" else "short"


def side_of_close(bs):
    """平仓的买卖 → 被平掉的那个持仓方向（买平平空、卖平平多）"""
    return "short" if bs == "buy" else "long"


# ---------------------------------------------------------------- 时间解析
DATE_RE = re.compile(
    r"^(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})")
DATE_SHORT_RE = re.compile(r"^(\d{1,2})[-/月.](\d{1,2})$")
TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")


def looks_like_date(s):
    return bool(s) and (DATE_RE.match(str(s).strip())
                        or DATE_SHORT_RE.match(str(s).strip()))


def looks_like_time(s):
    return bool(s) and bool(TIME_RE.match(str(s).strip()))


def parse_date(s, now=None):
    """日期串 → date。支持 2026/10/09、2026-10-9、10/09（补当前年）"""
    now = now or datetime.now()
    t = str(s).strip()
    m = DATE_RE.match(t)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = DATE_SHORT_RE.match(t)
    if m:
        return datetime(now.year, int(m.group(1)), int(m.group(2)))
    return None


def parse_time(s):
    """时间串 → (h, m, sec)；识别不了返回 None"""
    m = TIME_RE.match(str(s).strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def build_dt(date_s, time_s, now=None):
    """日期+时间 → datetime。时间可省略（默认 15:00 收盘）"""
    d = parse_date(date_s, now)
    if d is None:
        return None
    if time_s:
        t = parse_time(time_s)
        if t is None:
            return None
        h, mi, sec = t
    else:
        h, mi, sec = 15, 0, 0
    return d.replace(hour=h, minute=mi, second=sec, microsecond=0)


# ---------------------------------------------------------------- 参数切分
def split_args(tokens):
    """把自由参数切成 (contract, date, time, dir, price, qty)。

    容错目标：下面几种写法都要认
      NI2612 2026/10/09 23:15:49 买开 119130 1
      NI2612 "2026/10/09 23:15:49" 买开 119130 1     ← 日期时间连在一起
      NI2612 买开 119130 1                            ← 不填时间（默认 15:00）
      NI2612 2026-10-09 23:15 买开 119130             ← 不填手数（默认 1）
    """
    out = dict(contract=None, date=None, time=None, dir=None, price=None, qty=None)
    if not tokens:
        return out
    # 引号里带空格的整串先摊平
    flat = []
    for t in tokens:
        flat.extend([x for x in re.split(r"\s+|T", str(t)) if x])
    if not flat:
        return out
    out["contract"] = flat[0]
    nums = []
    for t in flat[1:]:
        tl = str(t).strip()
        if out["date"] is None and looks_like_date(tl):
            out["date"] = tl
        elif out["time"] is None and looks_like_time(tl):
            out["time"] = tl
        elif out["dir"] is None and parse_dir(tl):
            out["dir"] = tl
        else:
            try:
                nums.append(float(tl.replace(",", "")))
            except Exception:
                pass
    # 数字按出现顺序：先价格后手数（与填写顺序一致）
    if len(nums) >= 1:
        out["price"] = nums[0]
    if len(nums) >= 2:
        out["qty"] = int(nums[1])
    elif len(nums) == 1 and nums[0] == int(nums[0]) and nums[0] <= 200 \
            and out["price"] is not None:
        # 只给了一个数字且已被当作价格，不重复当手数
        pass
    return out


# ---------------------------------------------------------------- 流水账
def _empty():
    return {"version": 1, "fills": []}


def load_fills():
    if not os.path.exists(FILLS_FILE):
        return _empty()
    try:
        with open(FILLS_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return _empty()
    if not isinstance(d, dict):
        return _empty()
    d.setdefault("fills", [])
    return d


def save_fills(d):
    os.makedirs(DATA, exist_ok=True)
    tmp = FILLS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FILLS_FILE)
    return True


def next_id(fills):
    return (max([f.get("id", 0) for f in fills] or [0]) + 1)


def last_contract(d):
    fs = d.get("fills") or []
    for f in reversed(fs):
        if f.get("contract"):
            return f["contract"]
    return None


# ---------------------------------------------------------------- 合约解析
def norm_contract(raw):
    """合约 → (base, code, continuous)。不联网，纯字符串解析。"""
    try:
        import contract as CT
        p = CT.parse_code(raw)
    except Exception:
        p = None
    if not p or not p.get("ok"):
        return (None, None, False)
    return (p.get("base"), p.get("code"), bool(p.get("continuous")))


def fmt_money(v):
    try:
        return "{:,.2f}".format(float(v))
    except Exception:
        return str(v)
