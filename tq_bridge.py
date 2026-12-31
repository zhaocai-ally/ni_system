# -*- coding: utf-8 -*-
"""
TQSDK（天勤量化）接入桥接模块
============================

职责：
  1. 信易账号凭据的安全读取（绝不硬编码、绝不进打包）
  2. 合约代码转换（NI2612 -> SHFE.ni2612 / KQ.m@SHFE.ni）
  3. 日线 / 分钟线抓取，并转换成本项目既有 CSV 格式后合并入库
  4. 回测与实盘下单的会话封装

安全设计（重要）：
  凭据来源优先级：环境变量 > data/tq_account.json
  该文件必须在打包时排除（见 pack_final / rebuild_ni_system.py 的 EXCLUDE）
  任何情况下不得把账号密码写进 .py / .md / .json 以外的文件

数据格式（与 history.py 保持一致）：
  日线   data/history/{SYMBOL}.csv        date,open,high,low,close,settle,volume,oi
  分钟线 data/history/{SYMBOL}_m{P}.csv   datetime,open,high,low,close,volume,oi
"""

import io
import os
import csv
import json
import sys
import datetime as dt

# ---------------------------------------------------------------- 凭据

_ENV_USER = "TQ_USER"
_ENV_PASS = "TQ_PASS"

# 单次序列等待上限（秒）。
# ⚠ 天勤 wait_update() 不传 deadline = 无限等待；远月/未上市合约无行情推送时会
#    永久阻塞。统一改为带截止时间的等待，超时即放弃并给出诊断提示。
DEFAULT_FETCH_TIMEOUT = 20.0


def _data_dir():
    """尽量复用 engine.DATA_DIR，取不到时按相对路径兜底。"""
    try:
        from engine import DATA_DIR
        return DATA_DIR
    except Exception:
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def account_path():
    return os.path.join(_data_dir(), "tq_account.json")


def load_credentials():
    """
    返回 (user, password, source)。取不到时 (None, None, reason)。
    优先级：环境变量 > 本地文件。
    """
    u = os.environ.get(_ENV_USER)
    p = os.environ.get(_ENV_PASS)
    if u and p:
        return u, p, "环境变量 %s/%s" % (_ENV_USER, _ENV_PASS)

    path = account_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            u = d.get("user") or d.get("username") or d.get("account")
            p = d.get("password") or d.get("pwd")
            if u and p:
                return u, p, "本地文件 %s" % path
            return None, None, "文件 %s 内容不完整（需 user/password）" % path
        except Exception as e:
            return None, None, "读取 %s 失败：%s" % (path, e)

    return None, None, "未找到凭据（设环境变量 %s/%s 或创建 %s）" % (
        _ENV_USER, _ENV_PASS, path)


def save_credentials(user, password):
    """写入本地凭据文件，权限收紧为 600（Windows 上 chmod 无效但无害）。"""
    path = account_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"user": user, "password": password,
                   "_note": "本地凭据，不要外传；打包时自动排除"},
                  f, ensure_ascii=False, indent=1)
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass
    return path


def credential_hint():
    """返回脱敏的账号信息，用于日志展示（绝不打印密码）。"""
    u, p, src = load_credentials()
    if not u:
        return "未配置（%s）" % src
    masked = u[:3] + "*" * max(0, len(u) - 7) + u[-4:] if len(u) > 7 else u[:2] + "***"
    return "%s  来源：%s" % (masked, src)


# ---------------------------------------------------------------- 合约代码

# 交易所映射：品种拼音 -> 天勤交易所代码
EXCHANGE_MAP = {
    # 上期所
    "NI": "SHFE", "SS": "SHFE", "CU": "SHFE", "AL": "SHFE", "ZN": "SHFE",
    "PB": "SHFE", "SN": "SHFE", "AU": "SHFE", "AG": "SHFE", "RB": "SHFE",
    "HC": "SHFE", "BU": "SHFE", "RU": "SHFE", "FU": "SHFE", "WR": "SHFE",
    "SP": "SHFE",
    # 能源中心
    "SC": "INE", "NR": "INE", "LU": "INE", "BC": "INE",
    # 大商所
    "I": "DCE", "J": "DCE", "JM": "DCE", "M": "DCE", "Y": "DCE", "P": "DCE",
    "C": "DCE", "CS": "DCE", "A": "DCE", "B": "DCE", "EG": "DCE", "PP": "DCE",
    "L": "DCE", "V": "DCE", "FB": "DCE", "BB": "DCE", "JD": "DCE", "RR": "DCE",
    "LH": "DCE", "PG": "DCE",
    # 郑商所
    "SR": "CZCE", "CF": "CZCE", "TA": "CZCE", "MA": "CZCE", "FG": "CZCE",
    "OI": "CZCE", "RM": "CZCE", "SF": "CZCE", "SM": "CZCE", "ZC": "CZCE",
    "CY": "CZCE", "AP": "CZCE", "CJ": "CZCE", "UR": "CZCE", "SA": "CZCE",
    "PK": "CZCE", "RS": "CZCE", "RI": "CZCE", "JR": "CZCE", "LR": "CZCE",
    "PM": "CZCE", "WH": "CZCE", "SR": "CZCE",
    # 中金所
    "IF": "CFFEX", "IH": "CFFEX", "IC": "CFFEX", "IM": "CFFEX",
    "TF": "CFFEX", "T": "CFFEX", "TS": "CFFEX",
    # 广期所
    "SI": "GFEX", "LC": "GFEX",
}


# ---------------------------------------------------------------- 全品种清单

# 已下市 / 长期无成交 / 流动性极低：--all 默认跳过
DEAD_SYMBOLS = {
    "FB",   # 纤维板
    "BB",   # 胶合板
    "WR",   # 线材
    "RS",   # 油菜籽
    "RI",   # 早籼稻
    "JR",   # 粳稻
    "LR",   # 晚籼稻
    "PM",   # 普麦
    "WH",   # 强麦
    "BC",   # 国际铜（流动性极低）
}

# 中金所金融期货：保证金/手续费规则与商品不同，--all 默认跳过
FINANCIAL_SYMBOLS = {"IF", "IH", "IC", "IM", "T", "TF", "TS"}

EXCHANGE_ORDER = ["SHFE", "INE", "DCE", "CZCE", "CFFEX", "GFEX"]
EXCHANGE_CN = {
    "SHFE": "上期所", "INE": "能源中心", "DCE": "大商所",
    "CZCE": "郑商所", "CFFEX": "中金所", "GFEX": "广期所",
}


def all_symbols(include_financial=False, include_dead=False):
    """
    全品种主连代码列表（XX0 形式），按交易所分组排序。

    只保留 EXCHANGE_MAP 中已登记、且未被排除集剔除的品种。
    """
    buckets = {}
    for sym, ex in EXCHANGE_MAP.items():
        if not include_dead and sym in DEAD_SYMBOLS:
            continue
        if not include_financial and sym in FINANCIAL_SYMBOLS:
            continue
        buckets.setdefault(ex, set()).add(sym)
    out = []
    for ex in EXCHANGE_ORDER:
        for sym in sorted(buckets.pop(ex, ())):
            out.append(sym + "0")
    for ex in sorted(buckets):          # 兜底：未登记在 ORDER 里的交易所
        for sym in sorted(buckets[ex]):
            out.append(sym + "0")
    return out


def _fmt_base(base, ex, upper=None):
    """
    品种字母的写法。

    快期对郑商所使用大写品种代码（CZCE.AP610 / KQ.m@CZCE.AP），
    上期所、大商所、能源中心使用小写（SHFE.ni2612 / KQ.m@SHFE.ni）。
    写错会报 non-existent instrument，所以这里必须按交易所区分。
    """
    if upper is None:
        upper = (ex == "CZCE")
    return base if upper else base.lower()


def symbol_to_tq(symbol, main=False, upper=None):
    """
    本项目合约代码 -> 天勤代码。

      NI2612        -> SHFE.ni2612
      NI2612 main   -> KQ.m@SHFE.ni      （快期主连，含换月拼接）
      NI0  / NI     -> KQ.m@SHFE.ni
      AP0           -> KQ.m@CZCE.AP      （郑商所大写）
    """
    s = (symbol or "").strip().upper()
    if not s:
        return None
    # 已带交易所前缀或已是 KQ.m 形式，原样返回
    if s.startswith("KQ.") or "." in s:
        return s.lower() if not s.startswith("KQ.") else s

    # 剥出品种字母部分
    base = ""
    for ch in s:
        if ch.isalpha():
            base += ch
        else:
            break
    digits = s[len(base):]
    ex = EXCHANGE_MAP.get(base)
    if not ex:
        # 未知品种，猜上期所并让 doctor 报错
        ex = "SHFE"
    b = _fmt_base(base, ex, upper)
    # 无数字 或 数字为 0（主连） -> 主连
    if main or not digits or digits == "0":
        return "KQ.m@%s.%s" % (ex, b)
    return "%s.%s%s" % (ex, b, digits)


def symbol_to_tq_alt(symbol, main=False):
    """返回另一种大小写写法的天勤代码，用于首次订阅失败时自动重试。"""
    s = (symbol or "").strip().upper()
    if not s:
        return None
    if s.startswith("KQ.") or "." in s:
        return None
    base = ""
    for ch in s:
        if ch.isalpha():
            base += ch
        else:
            break
    digits = s[len(base):]
    ex = EXCHANGE_MAP.get(base)
    if not ex:
        return None
    # 与默认写法相反
    default_upper = (ex == "CZCE")
    return symbol_to_tq(symbol, main=main, upper=not default_upper)


# ---------------------------------------------------------------- 环境检测

def tqsdk_status():
    """返回 (installed:bool, version:str, err:str)

    err 带上异常类型名（ModuleNotFoundError / ImportError / AttributeError…），
    便于区分「真没装」和「装了但依赖冲突」——前者要 pip install，后者重装无效。
    """
    try:
        import tqsdk
        return True, getattr(tqsdk, "__version__", "unknown"), ""
    except Exception as e:
        return False, "", "%s: %s" % (type(e).__name__, e)


def pandas_status():
    try:
        import pandas
        return True, pandas.__version__, ""
    except Exception as e:
        return False, "", str(e)


# ---------------------------------------------------------------- 会话

class TqSession(object):
    """
    天勤会话封装。

    mode:
      "sim"      快期模拟（TqKq）—— 不需要期货账户，信易账号本身即可
      "real"     实盘（TqAccount）—— 需要期货公司 + 资金账号
      "backtest" 回测（TqSim + TqBacktest）
    """

    def __init__(self, mode="sim", broker=None, account=None, password=None,
                 start_dt=None, end_dt=None, init_balance=1000000.0):
        self.mode = mode
        self.broker = broker
        self.account = account
        self.password = password
        self.start_dt = start_dt
        self.end_dt = end_dt
        self.init_balance = init_balance
        self.api = None
        self.err = ""

    def _auth(self):
        from tqsdk import TqAuth
        u, p, src = load_credentials()
        if not u or not p:
            raise RuntimeError("信易账号未配置：%s" % src)
        return TqAuth(u, p)

    def open(self):
        from tqsdk import TqApi, TqSim, TqKq, TqAccount, TqBacktest

        auth = self._auth()

        if self.mode == "backtest":
            if not self.start_dt or not self.end_dt:
                raise RuntimeError("回测需要 start_dt / end_dt")
            acc = TqSim(init_balance=self.init_balance)
            bt = TqBacktest(start_dt=self.start_dt, end_dt=self.end_dt)
            self.api = TqApi(acc, auth=auth, backtest=bt, web_gui=False)

        elif self.mode == "real":
            if not (self.broker and self.account and self.password):
                raise RuntimeError(
                    "实盘需要期货公司代码、资金账号、交易密码（免费版限绑 1 个实盘账户）")
            acc = TqAccount(self.broker, self.account, self.password)
            self.api = TqApi(acc, auth=auth, web_gui=False)

        else:  # sim
            self.api = TqApi(TqKq(), auth=auth, web_gui=False)

        return self.api

    def close(self):
        try:
            if self.api is not None:
                self.api.close()
        except Exception:
            pass
        self.api = None

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *a):
        self.close()


# ---------------------------------------------------------------- 抓取

def kline_seconds(period):
    """period: 'daily' 或分钟数(int) -> 秒"""
    if period == "daily":
        return 86400
    return int(period) * 60


def clean_serial(df):
    """
    去掉天勤返回的填充行。

    天勤 get_kline_serial 返回的 DataFrame 长度恒为 data_length（如 8000），
    合约上市之前的行全部填 NaN，datetime 为 0 -> 1970-01-01。
    这些行若直接入库会污染本地 CSV（出现 1970 年的假 K 线）。
    返回 (清洗后的 DataFrame, 原始行数)。
    """
    if df is None:
        return None, 0
    raw = len(df)
    if not raw:
        return df, 0
    try:
        import math
        m = df["datetime"].apply(
            lambda v: isinstance(v, (int, float)) and float(v) > 0
        )
        for c in ("open", "high", "low", "close"):
            if c in df.columns:
                m &= df[c].apply(
                    lambda v: not (isinstance(v, float) and math.isnan(v))
                )
        out = df[m].copy()
        return out, raw
    except Exception:
        return df, raw


def _serial_ready(df):
    """
    判断 K 线序列是否已收到【有效】数据。

    ⚠ get_kline_serial 返回的 DataFrame 长度恒为 data_length（如 8000），
      合约未上市 / 无成交时全部是 datetime=0 的填充行。
      所以不能只看 len(df)，必须看最后一根有没有真实时间戳。
    """
    try:
        import math
        if df is None or len(df) == 0:
            return False
        v = df.iloc[-1].get("datetime")
        if not (isinstance(v, (int, float)) and float(v) > 0):
            return False
        c = df.iloc[-1].get("close")
        if isinstance(c, float) and math.isnan(c):
            return False
        return True
    except Exception:
        return False


def fetch_serial(api, tq_symbol, period, maxlen=8000, timeout=DEFAULT_FETCH_TIMEOUT):
    """
    拉取 K 线，返回 (清洗后 DataFrame, 原始行数) 或 (None, 0)。
    免费版单序列上限约 8000 根，超出会被截断。
    注意：返回的是已剔除填充行的结果。

    ⚠ 为什么必须带 timeout：
      天勤 wait_update() 不传 deadline = 无限等待。若合约未上市 / 已下市 /
      远月零成交（无行情推送），会永远阻塞，表现为"拉取超时"或卡死。
      这里改为带截止时间的循环等待，并在超时后给出可操作的诊断提示。
    """
    try:
        df = api.get_kline_serial(tq_symbol, kline_seconds(period),
                                  data_length=maxlen)
    except Exception as e:
        sys.stderr.write("订阅失败 %s %s: %s\n" % (tq_symbol, period, e))
        return None, 0
    try:
        import time as _time
        end = _time.time() + max(1.0, float(timeout or 0))
        while True:
            api.wait_update(deadline=end)     # 到达 deadline 返回 False，不抛异常
            if _serial_ready(df):
                return clean_serial(df)
            if _time.time() >= end:
                sys.stderr.write(
                    "拉取超时 %s %s：%.0fs 内未收到有效 K 线\n"
                    "  → 该合约可能未上市 / 已下市 / 远月零成交（无行情推送）\n"
                    "  → 查可用月份：python tq.py contracts --symbol %s\n"
                    "  → 或改用主连：python tq.py update --symbol %s0\n"
                    % (tq_symbol, period, float(timeout),
                       _base_of(tq_symbol), _base_of(tq_symbol)))
                return None, 0
    except Exception as e:
        sys.stderr.write("拉取失败 %s %s: %s\n" % (tq_symbol, period, e))
        return None, 0


def _base_of(symbol):
    """从 NI2612 / SHFE.ni2612 剥出品种字母（大写）"""
    s = (symbol or "").strip()
    if "." in s:
        s = s.split(".")[-1]
    base = ""
    for ch in s:
        if ch.isalpha():
            base += ch
        else:
            break
    return base.upper()


def split_symbol(symbol):
    """本项目合约代码 -> (品种, 数字部分)。如 NI2612 -> ('NI','2612')"""
    s = (symbol or "").strip().upper()
    base = ""
    for ch in s:
        if ch.isalpha():
            base += ch
        else:
            break
    return base, s[len(base):]


# 品种 -> 可交易合约列表（一次查询后缓存，--all 时只查一次）
_CONTRACT_CACHE = {}


def available_contracts(api, base, refresh=False):
    """
    列出某品种所有【未下市】合约的天勤代码。

    ⚠ 用途：在订阅 K 线【之前】先校验合约是否存在，把"卡死 20 秒"
      变成"秒级明确报错 + 给出可用月份"。
    """
    key = (base or "").upper()
    if not key:
        return []
    if not refresh and key in _CONTRACT_CACHE:
        return _CONTRACT_CACHE[key]
    ex = EXCHANGE_MAP.get(key, "SHFE")
    out = []
    try:
        ls = api.query_quotes(ins_class="FUTURE", exchange_id=ex,
                              product_id=key.lower(), expired=False)
        api.wait_update()
        out = sorted(str(x) for x in (ls or []))
    except Exception:
        out = []
    _CONTRACT_CACHE[key] = out
    return out


def check_contract(api, symbol, main=False):
    """
    校验合约是否可交易。返回 (ok:bool, msg:str, months:list)

      ok=True  可订阅（主连、或具体合约在可交易列表中、或查不到列表时放行）
      ok=False 明确不存在 —— 附带可用月份建议
    """
    if main:
        return True, "", []
    base, digits = split_symbol(symbol)
    if not digits or digits == "0":
        return True, "", []          # 主连写法，不校验
    tq_sym = symbol_to_tq(symbol, main=False)
    avail = available_contracts(api, base)
    if not avail:
        # 查不到列表（接口异常/品种未登记）：放行，交给 fetch 超时兜底
        return True, "", []
    if tq_sym in avail:
        return True, "", avail
    months = []
    for c in avail:
        b, d = split_symbol(c.split(".")[-1] if "." in c else c)
        if d:
            months.append(b + d)
    months.sort()
    return False, ("合约 %s 不在可交易列表中（未上市 / 已下市）" % tq_sym), months


def _fmt_dt(ns, minute=False):
    """纳秒时间戳 -> 日期/时间字符串（东八区）"""
    try:
        sec = float(ns) / 1e9
    except Exception:
        return ""
    tz = dt.timezone(dt.timedelta(hours=8))
    d = dt.datetime.fromtimestamp(sec, tz=tz)
    return d.strftime("%Y-%m-%d %H:%M:%S") if minute else d.strftime("%Y-%m-%d")


def _row_sane(r):
    """剔除填充行：日期早于 1990 年或价格为 NaN"""
    d = r.get("date") or r.get("datetime") or ""
    if d[:4].isdigit() and int(d[:4]) < 1990:
        return False
    import math
    for k in ("open", "high", "low", "close"):
        v = r.get(k)
        if isinstance(v, float) and math.isnan(v):
            return False
    return True


def to_daily_rows(df):
    """天勤日线 -> 本项目 daily CSV 行"""
    rows = []
    if df is None:
        return rows
    for _, r in df.iterrows():
        try:
            rows.append({
                "date": _fmt_dt(r["datetime"], False),
                "open": float(r["open"]), "high": float(r["high"]),
                "low": float(r["low"]), "close": float(r["close"]),
                "settle": float(r.get("close", 0) or 0),
                "volume": int(r["volume"]),
                "oi": int(r.get("close_oi", 0) or 0),
            })
        except Exception:
            continue
    return [r for r in rows if r["date"] and _row_sane(r)]


def to_min_rows(df):
    """天勤分钟线 -> 本项目 min CSV 行"""
    rows = []
    if df is None:
        return rows
    for _, r in df.iterrows():
        try:
            rows.append({
                "datetime": _fmt_dt(r["datetime"], True),
                "open": float(r["open"]), "high": float(r["high"]),
                "low": float(r["low"]), "close": float(r["close"]),
                "volume": int(r["volume"]),
                "oi": int(r.get("close_oi", 0) or 0),
            })
        except Exception:
            continue
    return [r for r in rows if r["datetime"] and _row_sane(r)]


# ---------------------------------------------------------------- 合并入库

def _hist_dir():
    try:
        from history import HIST_DIR
        return HIST_DIR
    except Exception:
        return os.path.join(_data_dir(), "history")


def _guard_update(o, r):
    """
    逐字段保护式覆盖：新值缺失（None/0/负数/不可解析）时保留旧值。

    ⚠ 根因：EDB 日线只返回 open/high/low/close，没有结算价。旧实现
      无条件 o.update(r)，且上游把缺失的 settle 兜底成 close，导致
      本地真实结算价被收盘价覆盖。同理，新浪分钟线偶发 volume=0 的
      假行会把真实成交量冲成 0。
    """
    for k, v in r.items():
        if k in ("date", "datetime"):
            continue
        try:
            fv = float(v)
        except Exception:
            continue
        if fv <= 0:
            continue          # 缺失/0/负：保留旧值
        o[k] = fv


def _merge_daily(symbol, new_rows):
    """按 date 合并，返回 (总条数, 新增条数, 修改条数)"""
    d = _hist_dir()
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "%s.csv" % symbol)
    cols = ["date", "open", "high", "low", "close", "settle", "volume", "oi"]

    old = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                old[r["date"]] = r

    added = changed = 0
    for r in new_rows:
        k = r["date"]
        if k not in old:
            old[k] = r
            added += 1
        else:
            o = old[k]
            if abs(float(o.get("close", 0)) - float(r["close"])) > 1e-9 or \
               abs(float(o.get("high", 0)) - float(r["high"])) > 1e-9 or \
               abs(float(o.get("low", 0)) - float(r["low"])) > 1e-9:
                changed += 1
            _guard_update(o, r)

    merged = sorted(old.values(), key=lambda x: x["date"])
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in merged:
            w.writerow(r)
    return len(merged), added, changed


def _merge_min(symbol, period, new_rows):
    """按 datetime 合并（分钟线会随时间累积变长）"""
    d = _hist_dir()
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "%s_m%s.csv" % (symbol, period))
    cols = ["datetime", "open", "high", "low", "close", "volume", "oi"]

    old = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                old[r["datetime"]] = r

    added = changed = 0
    for r in new_rows:
        k = r["datetime"]
        if k not in old:
            old[k] = r
            added += 1
        else:
            o = old[k]
            if abs(float(o.get("close", 0)) - float(r["close"])) > 1e-9:
                changed += 1
            _guard_update(o, r)

    merged = sorted(old.values(), key=lambda x: x["datetime"])
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in merged:
            w.writerow(r)
    return len(merged), added, changed


def _count_existing(symbol, period):
    d = _hist_dir()
    path = os.path.join(d, "%s.csv" % symbol) if period == "daily" \
        else os.path.join(d, "%s_m%s.csv" % (symbol, period))
    if not os.path.exists(path):
        return 0
    with open(path, "r", encoding="utf-8") as f:
        return sum(1 for _ in csv.DictReader(f))


def update_symbol(session, symbol, periods=("daily", 5, 15, 60), maxlen=8000,
                  main=False, verbose=True, tq_override=None):
    """
    拉取并合并一个品种的多周期数据。返回统计列表。
    首次为全量（本地无文件），之后为增量。
    tq_override: 直接指定天勤代码（用于大小写写错时自动重试）。
    """
    tq_sym = tq_override or symbol_to_tq(symbol, main=main)
    out = []

    # 前置校验：具体月份合约若不存在，秒级失败并给出可用月份，
    # 避免 wait_update 无限等待（远月/未上市合约无行情推送时会卡死）
    ok, msg, months = check_contract(session.api, symbol, main=main)
    if not ok:
        if verbose:
            print("  \u2715 %s" % msg)
            if months:
                print("    \u53ef\u7528\u6708\u4efd\uff1a%s" % ", ".join(months[-12:]))
                print("    \u5efa\u8bae\uff1a\u8fdc\u6708\u5408\u7ea6\u6d41\u52a8\u6027\u5dee\u3001\u5e38\u96f6\u6210\u4ea4\uff0c\u56de\u6d4b\u8bf7\u7528\u4e3b\u529b\u6708\u4efd\u6216\u4e3b\u8fde")
        return [{"period": p, "ok": False, "before": 0, "after": 0,
                 "added": 0, "changed": 0, "tq_symbol": tq_sym,
                 "mode": "合约不可用", "msg": msg, "months": months}
                for p in periods]

    for p in periods:
        if p == "tick":
            before = len(load_tick(symbol))
            df, _raw = fetch_tick(session.api, tq_sym, maxlen=maxlen)
            if df is None:
                out.append({"period": "tick", "ok": False, "before": before,
                            "after": before, "added": 0, "changed": 0,
                            "tq_symbol": tq_sym, "mode": "失败"})
                continue
            rows = to_tick_rows(df)
            if not rows:
                out.append({"period": "tick", "ok": False, "before": before,
                            "after": before, "added": 0, "changed": 0,
                            "tq_symbol": tq_sym, "mode": "空数据"})
                continue
            total, added, changed = _merge_tick(symbol, rows)
            mode = "建库(全量)" if before == 0 else ("增量" if added else "无变化")
            trunc = (len(rows) >= maxlen)
            out.append({"period": "tick", "ok": True, "before": before,
                        "after": total, "added": added, "changed": changed,
                        "tq_symbol": tq_sym, "mode": mode,
                        "fetched": len(rows), "truncated": trunc})
            if verbose:
                print("  %-6s %-14s 本地 %5d -> %5d  新增 %4d  [%s]%s"
                      % ("tick", tq_sym, before, total, added, mode,
                         "  ⚠ 触上限被截断" if trunc else ""))
            continue
        before = _count_existing(symbol, p)
        df, _raw = fetch_serial(session.api, tq_sym, p, maxlen=maxlen)
        if df is None:
            out.append({"period": p, "ok": False, "before": before,
                        "after": before, "added": 0, "changed": 0,
                        "tq_symbol": tq_sym, "mode": "失败"})
            continue
        rows = to_daily_rows(df) if p == "daily" else to_min_rows(df)
        if not rows:
            out.append({"period": p, "ok": False, "before": before,
                        "after": before, "added": 0, "changed": 0,
                        "tq_symbol": tq_sym, "mode": "空数据"})
            continue
        if p == "daily":
            total, added, changed = _merge_daily(symbol, rows)
        else:
            total, added, changed = _merge_min(symbol, p, rows)
        mode = "建库(全量)" if before == 0 else ("增量" if added or changed else "无变化")
        # 抓取条数触到上限 => 序列被截断，起点不是真实上市日
        trunc = (len(rows) >= maxlen)
        rec = {"period": p, "ok": True, "before": before, "after": total,
               "added": added, "changed": changed, "tq_symbol": tq_sym,
               "mode": mode, "fetched": len(rows), "truncated": trunc}
        # 主连拼接序列：检测换月跳空（回测会把跳空当成盈亏）
        if main:
            try:
                gaps = detect_rollover(rows)
            except Exception:
                gaps = []
            rec["rollovers"] = len(gaps)
            if gaps and verbose:
                print("         ⚠ 主连检测到 %d 处跳空(>=4%%)，换月拼接，回测会失真：" % len(gaps))
                for g in gaps[-3:]:
                    print("           %s  %s -> %s  (%+.2f%%)" % (g[0], g[1], g[2], g[3]))
                print("           建议：回测/策略优先用指定月份合约(不加 --main)")
        out.append(rec)
        if verbose:
            print("  %-6s %-14s 本地 %5d -> %5d  新增 %4d  修改 %4d  [%s]%s"
                  % (p, tq_sym, before, total, added, changed, mode,
                     "  ⚠ 触上限被截断" if trunc else ""))
    return out


# ---------------------------------------------------------------- Tick 级数据

def _tick_dir():
    d = os.path.join(_data_dir(), "tick")
    os.makedirs(d, exist_ok=True)
    return d


def _tick_path(symbol):
    return os.path.join(_tick_dir(), "%s.csv" % norm_key(symbol))


def fetch_tick(api, tq_symbol, maxlen=8000, timeout=DEFAULT_FETCH_TIMEOUT):
    """
    拉取 Tick 序列。返回 (清洗后 DataFrame, 原始行数) 或 (None, 0)。

    ⚠ 免费版同样受 8000 根上限约束：Tick 数据极密（沪镍一天数千笔），
      8000 个 tick 往往只覆盖 1~3 个交易日。Tick 适合做日内微观结构
      分析，不适合做长周期回测。
    """
    try:
        import time as _time
        df = api.get_tick_serial(tq_symbol, data_length=maxlen)
        end = _time.time() + max(1.0, float(timeout or 0))
        while True:
            api.wait_update(deadline=end)
            if _serial_ready(df):
                return clean_serial(df)
            if _time.time() >= end:
                sys.stderr.write(
                    "tick 拉取超时 %s：%.0fs 内未收到有效数据（未上市 / 远月零成交）\n"
                    % (tq_symbol, float(timeout)))
                return None, 0
    except Exception as e:
        sys.stderr.write("tick 拉取失败 %s: %s\n" % (tq_symbol, e))
        return None, 0


def to_tick_rows(df):
    """Tick DataFrame -> 行字典列表"""
    if df is None or len(df) == 0:
        return []
    out = []
    for _, r in df.iterrows():
        try:
            dt = _fmt_dt(r.get("datetime"), minute=True)
            lp = float(r.get("last_price") or 0)
        except Exception:
            continue
        if not _row_sane({"date": dt, "close": lp}):
            continue
        out.append({
            "datetime": dt,
            "last": lp,
            "bid": float(r.get("bid_price1") or 0),
            "ask": float(r.get("ask_price1") or 0),
            "bid_vol": float(r.get("bid_volume1") or 0),
            "ask_vol": float(r.get("ask_volume1") or 0),
            "volume": float(r.get("volume") or 0),
            "oi": float(r.get("open_interest") or 0),
        })
    return out


def _merge_tick(symbol, new_rows):
    """按 datetime 合并 tick；返回 (总数, 新增, 修改)"""
    path = _tick_path(symbol)
    old = []
    if os.path.exists(path):
        try:
            import csv as _csv
            with io.open(path, encoding="utf-8") as f:
                old = list(_csv.DictReader(f))
        except Exception:
            old = []
    idx = {r.get("datetime"): i for i, r in enumerate(old)}
    added = changed = 0
    for r in new_rows:
        k = r.get("datetime")
        if k in idx:
            if _row_diff(old[idx[k]], r):
                old[idx[k]] = r
                changed += 1
        else:
            old.append(r)
            added += 1
    old = _dedup_sort_tick(old)
    if len(old) > 200000:          # 磁盘保护
        old = old[-200000:]
    with io.open(path, "w", encoding="utf-8", newline="") as f:
        import csv as _csv
        w = _csv.DictWriter(f, fieldnames=["datetime", "last", "bid", "ask",
                                           "bid_vol", "ask_vol", "volume", "oi"])
        w.writeheader()
        for r in old:
            w.writerow(r)
    return len(old), added, changed


def _dedup_sort_tick(rows):
    seen = {}
    for r in rows:
        seen[r.get("datetime")] = r
    return [seen[k] for k in sorted(seen.keys())]


def load_tick(symbol):
    """读取本地 tick 数据"""
    import csv as _csv
    path = _tick_path(symbol)
    if not os.path.exists(path):
        return []
    try:
        with io.open(path, encoding="utf-8") as f:
            return list(_csv.DictReader(f))
    except Exception:
        return []


# ---------------------------------------------------------------- 回测指标

def perf_stats(trades, init_balance):
    """trades: [{pnl, ...}] -> 绩效字典"""
    if not trades:
        return {"n": 0, "net": 0.0, "win_rate": 0.0, "profit_factor": 0.0,
                "max_dd": 0.0, "max_dd_pct": 0.0, "avg_win": 0.0,
                "avg_loss": 0.0, "final": init_balance}

    pnls = [t["pnl"] for t in trades]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x <= 0]
    net = sum(pnls)

    eq, peak, mdd = init_balance, init_balance, 0.0
    for x in pnls:
        eq += x
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)

    gp = sum(wins) if wins else 0.0
    gl = abs(sum(losses)) if losses else 0.0
    pf = (gp / gl) if gl > 0 else (float("inf") if gp > 0 else 0.0)

    return {
        "n": len(pnls),
        "net": net,
        "win_rate": (len(wins) / len(pnls)) * 100.0,
        "profit_factor": pf,
        "max_dd": mdd,
        "max_dd_pct": (mdd / init_balance * 100.0) if init_balance else 0.0,
        "avg_win": (sum(wins) / len(wins)) if wins else 0.0,
        "avg_loss": (sum(losses) / len(losses)) if losses else 0.0,
        "final": init_balance + net,
    }


# ================================================================ 追加：数据口径修正

def norm_key(symbol, main=False):
    """
    把落盘用的品种键统一到本项目约定。

    本项目主连一律读作 'NI0'（history.atr_for_tf 用 f"{sym}0"、
    新浪源也写 NI0.csv）。若用 --symbol NI --main 拉数据，
    会写成 NI.csv —— 无人读取。这里强制归一化为 NI0。
    """
    s = (symbol or "").strip().upper()
    if not s:
        return s
    if s.startswith("KQ.") or "." in s:
        return s
    base = ""
    for ch in s:
        if ch.isalpha():
            base += ch
        else:
            break
    digits = s[len(base):]
    if main or not digits:
        return base + "0"
    return base + digits


def detect_rollover(rows, thr=0.04, date_key=None):
    """
    检主力连续序列的换月跳空。

    快期主连 KQ.m@ 由不同月份合约拼接，换月处价格会出现非真实跳变，
    直接回测会把跳空当成盈亏。这里用相邻收盘的跳幅粗筛。

    rows: [{date|datetime, close, ...}]
    thr : 跳幅阈值，默认 4%
    返回 [(时间点, 前收, 现收, 跳幅%), ...]
    """
    out = []
    if not rows:
        return out
    k = date_key
    if k is None:
        k = "date" if "date" in (rows[0] or {}) else "datetime"
    prev = None
    for r in rows:
        try:
            c = float(r.get("close"))
        except Exception:
            continue
        if c <= 0:
            continue
        if prev is not None:
            pc = prev[1]
            if pc > 0:
                chg = c / pc - 1.0
                if abs(chg) >= thr:
                    out.append((r.get(k), pc, c, round(chg * 100, 2)))
        prev = (r.get(k), c)
    return out
