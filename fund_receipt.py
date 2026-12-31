"""上期所仓单日报因子 · 采集 / 回填 / 验证（独立序列，不改评级）。

═══════════════════════════════════════════════════════════════
实测口径（2026-12-12 直连 + 用户本机 --save --days 20 复核）
═══════════════════════════════════════════════════════════════
新门户  https://www.shfe.com.cn/data/tradedata/future/stockdata/dailystock_{YMD}/ZH/all.html
        ≥ 2025-11-14；34 个品种表，31 个 total_row + 3 个 detail_sum。
        单位因品种而异（吨/千克/桶）；同品种「仓库」「厂库」两表合并。
旧汇总  https://www.shfe.com.cn/data/tradedata/future/dailydata/{YMD}dailystock.dat
        ≤ 2025-11-17，可回溯到 2014；JSON o_cursor。
        ★ 必须跳过「合计$$Subtotal」「总计$$Total」「保税/完税商品总计」等
          聚合行：旧版探测脚本把它们一起累加，镍被算成 107,478（真实 35,826）。
日期表  .../dailydata/stock_data_list.dat → 近期交易日列表（滚动 59 天）

★ 拼接点已验证：2025-11-17 两源逐值一致
    镍 35,826 / +799；不锈钢仓库 69,289 / -1,076；不锈钢厂库 0
  所以两源可以按「新门户优先、404 回退旧 .dat」拼成一条序列，
  但每份快照仍标 source，且 verify 会做「V_t - V_{t-1} ≈ change_t」逐日校验。

★ 业务边界：NI 沪镍 / SS 不锈钢都在上期所，与系统关注品种一致。
★ 先验后接：不显著只展示、不进评级；technicals.py / ni.py 评级层不动。
"""

import os
import io
import json
import math
import re
import datetime as dt
from html.parser import HTMLParser

import fundamentals as F

HERE = os.path.dirname(os.path.abspath(__file__))
DIR_DAILY = os.path.join(F.FUND_DIR, "receipt")        # 现有 KINDS receipt 目录
DIR_HIST = os.path.join(F.FUND_DIR, "receipt_hist")    # 回填独立序列
MANIFEST = os.path.join(DIR_HIST, "_manifest.json")

BASE = "https://www.shfe.com.cn/data/tradedata/future/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"

SRC_NEW = "shfe_all_html"
SRC_OLD = "shfe_legacy_dat"
# ★ v2.27.19：由 ni.py 的 --force-ipv4 设置；只影响本模块对 shfe 的请求
FORCE_IPV4 = False

NAME_TO_CODE = {
    "铜": "CU", "铝": "AL", "锌": "ZN", "铅": "PB", "镍": "NI", "锡": "SN",
    "氧化铝(仓库)": "AO", "氧化铝(厂库)": "AO", "天然橡胶": "RU",
    "纸浆(仓库)": "SP", "纸浆(厂库)": "SP", "燃料油": "FU",
    "石油沥青(仓库)": "BU", "石油沥青(厂库)": "BU", "黄金": "AU",
    "白银": "AG", "螺纹钢(仓库)": "RB", "螺纹钢(厂库)": "RB", "线材": "WR",
    "热轧卷板(仓库)": "HC", "热轧卷板(厂库)": "HC",
    "不锈钢(仓库)": "SS", "不锈钢(厂库)": "SS",
}
# 旧 .dat VARNAME 前缀 → (系统代码, 页面品种名)
OLD_NAME_TO_CODE = {
    "铜(BC)": "", "铜": "CU", "铝": "AL", "锌": "ZN", "铅": "PB",
    "镍": "NI", "锡": "SN", "氧化铝仓库": "AO", "氧化铝厂库": "AO",
    "天然橡胶": "RU", "纸浆仓库": "SP", "纸浆厂库": "SP", "燃料油": "FU",
    "石油沥青仓库": "BU", "石油沥青厂库": "BU", "黄金": "AU", "白银": "AG",
    "螺纹钢仓库": "RB", "螺纹钢厂库": "RB", "线材": "WR",
    "热轧卷板仓库": "HC", "热轧卷板厂库": "HC",
    "不锈钢仓库": "SS", "不锈钢厂库": "SS",
}
# 旧 .dat 的 WHABBRNAME 里这些是聚合行，绝不能当明细累加
OLD_AGG_MARKS = ("合计", "Subtotal", "总计", "Total")


def _num(x):
    try:
        return float(str(x).replace(",", "").strip())
    except Exception:
        return None


def _ymd(d):
    return (F._d(d) or dt.date.today()).strftime("%Y%m%d")


def _ds(d):
    return (F._d(d) or dt.date.today()).strftime("%Y-%m-%d")


def url_new(d):
    return "%sstockdata/dailystock_%s/ZH/all.html" % (BASE, _ymd(d))


def url_old(d):
    return "%sdailydata/%sdailystock.dat" % (BASE, _ymd(d))


def url_list():
    return BASE + "dailydata/stock_data_list.dat"


def last_trading_day(d=None):
    d = F._d(d) or dt.date.today()
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def get(url, timeout=12.0):
    """复用系统网络层（UA 已浏览器化），返回 (ok, text, bytes)。"""
    if FORCE_IPV4:
        with _ipv4_only():
            ok, payload = F.fetch(url, timeout=timeout,
                                  headers={"User-Agent": UA})
    else:
        ok, payload = F.fetch(url, timeout=timeout,
                              headers={"User-Agent": UA})
    return ok, payload, len(payload.encode("utf-8", "replace")) if ok else 0


# ══════════════════════════════════ v2.27.19 连通性预检
def classify_error(msg):
    """把网络异常分到「哪一层断了」，不同层不同处理。

    实测三种：
      socket.create_connection → sock.connect(sa) → TimeoutError: timed out
          = TCP 连接层（用户 12-13 19:00 本机），最底层
      _ssl.c:1126 The handshake operation timed out
          = TLS 握手层（用户 12-13 18:44 本机）
      HTTP Error 404 / 412 / 502
          = HTTP 层已通，是页面/路径问题，不是网络断
    """
    m = str(msg or "")
    if "_ssl.c" in m or "handshake" in m.lower():
        return "TLS_TIMEOUT"
    if "timed out" in m.lower() or "TimeoutError" in m or "timeout" in m.lower():
        return "CONNECT_TIMEOUT"
    if "HTTP Error" in m or "HTTPError" in m:
        return "HTTP_ERROR"
    if "URLError" in m or "urlopen error" in m:
        return "CONNECT_TIMEOUT"
    return "OTHER"


@__import__("contextlib").contextmanager
def _ipv4_only(host="www.shfe.com.cn"):
    """可选：只对该域名过滤掉 AF_INET6 结果。

    ⚠ 不是默认行为。沙盒实测 getaddrinfo 同时返回 A 与 AAAA，
      而 IPv6 出口不通（curl -6 立即拒、IPv4 -4 秒通）。
      若本机 IPv6 是「超时」而非「立即拒绝」，Python 的
      socket.create_connection 会按序先挂 15s 才轮到 IPv4，
      表现正是用户贴的 sock.connect(sa) → TimeoutError: timed out。
      这个上下文只在 --force-ipv4 时临时 patch，用完立刻还原。
    """
    import socket
    orig = socket.getaddrinfo
    def patched(h, *a, **kw):
        r = orig(h, *a, **kw)
        if h == host:
            v4 = [x for x in r if x[0] == socket.AF_INET]
            return v4 or r
        return r
    socket.getaddrinfo = patched
    try:
        yield
    finally:
        socket.getaddrinfo = orig


def preflight(timeout=6.0, tries=2, force_ipv4=False):
    """回填开始前探 1~2 次，确认到上期所的**域名**是通的。

    ★ v2.27.19：v2.27.18 的降级只跳过了「日期清单」这一步，
      但后面 300 次 collect_day 仍是同域名同端口。若 TCP 层不通，
      降级后会 300×8s 空跑（≈40 分钟）且看起来像死机。
      这里在开跑前快速失败，并给出可操作诊断提示。
    """
    import time as _t
    last, kinds = "", []
    for i in range(tries):
        t0 = _t.time()
        if force_ipv4:
            with _ipv4_only():
                ok, txt, n = get(url_list(), timeout)
        else:
            ok, txt, n = get(url_list(), timeout)
        el = _t.time() - t0
        if ok:
            return {"ok": True, "kind": "OK", "tries": i + 1,
                    "elapsed": round(el, 2), "bytes": n, "detail": ""}
        last = txt
        kinds.append(classify_error(txt))
        _t.sleep(0.2)
    kind = kinds[-1] if kinds else "OTHER"
    return {"ok": False, "kind": kind, "tries": tries, "kinds": kinds,
            "detail": last[:160],
            "hint": ("当前到 www.shfe.com.cn 的 %s 不通；"
                     "已中止回填，未发 300 次请求、未写任何文件。"
                     "可试 --force-ipv4，或先按文档跑本机诊断命令。"
                     % ("TCP 连接" if kind == "CONNECT_TIMEOUT"
                        else "TLS 握手" if kind == "TLS_TIMEOUT"
                        else "网络"))}


# ══════════════════════════════════ 新门户解析
class _Tables(HTMLParser):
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


def parse_all_html(html, trade_date=None):
    """34 个品种表 → [{name, code, unit, volume, change, method}]。"""
    p = _Tables()
    try:
        p.feed(html or "")
    except Exception:
        return []
    out = []
    for rows in p.tables:
        name, unit = "", ""
        totals, details = [], []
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
                continue
            nums = [_num(c) for c in cells if _num(c) is not None]
            if len(nums) < 2:
                continue
            v, c = nums[-2], nums[-1]
            if "isTotal" in cls:
                pri = 3 if any(x == "总计" for x in cells) else (
                    2 if "总计" in joined else 1)
                totals.append((pri, v, c, joined))
            else:
                details.append((v, c))
        vol = ch = None
        method = ""
        if totals:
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


# ══════════════════════════════════ 旧 .dat 解析
def parse_legacy_dat(text, trade_date=None):
    """只取「总计$$Total」行；跳过小计/保税/完税等聚合行。

    ⚠ 旧探测脚本曾把 o_cursor 全部行累加（含「合计$$Subtotal」和
      「总计$$Total」），镍 35,826 被算成 107,478。这里按品种只收
      严格 `总计$$Total` 行，并与跳过聚合行后的明细求和双重校验。
    """
    try:
        obj = json.loads(text)
    except Exception:
        return [], {}
    cur = obj.get("o_cursor") or []
    if not isinstance(cur, list):
        return [], {}
    totals, details, warnings = {}, {}, []
    for r in cur:
        if not isinstance(r, dict):
            continue
        nm = (r.get("VARNAME") or "").split("$$")[0].strip()
        wh = (r.get("WHABBRNAME") or "").split("$$")[0].strip()
        code = OLD_NAME_TO_CODE.get(nm, "")
        if not code:
            continue
        v = _num(r.get("WRTWGHTS")) or 0.0
        c = _num(r.get("WRTCHANGE")) or 0.0
        is_total = wh == "总计" or "Total" in (r.get("WHABBRNAME") or "")
        is_agg = any(k in (r.get("WHABBRNAME") or "") for k in OLD_AGG_MARKS)
        if is_total and "Bonded" not in (r.get("WHABBRNAME") or "") \
                and "Tax included" not in (r.get("WHABBRNAME") or ""):
            a = totals.setdefault(nm, {"name": nm, "code": code,
                                       "volume": 0.0, "change": 0.0})
            a["volume"] += v
            a["change"] += c
        elif not is_agg:
            a = details.setdefault(nm, {"name": nm, "code": code,
                                        "volume": 0.0, "change": 0.0})
            a["volume"] += v
            a["change"] += c
    out = []
    for nm, a in totals.items():
        d = details.get(nm)
        if d and abs(d["volume"] - a["volume"]) > 1:
            warnings.append("%s 明细合计 %g ≠ 总计 %g"
                            % (nm, d["volume"], a["volume"]))
        out.append({"name": nm, "code": a["code"], "unit": "",
                    "volume": a["volume"], "change": a["change"],
                    "method": "legacy_total_row",
                    "trade_date": trade_date or ""})
    return out, {"n_rows": len(cur), "warnings": warnings,
                 "tradingday": obj.get("o_tradingday")}


def _unit_for(code):
    """旧 .dat 无单位列；按系统 instruments.json 口径补全。

    ⚠ 只对已知 SHFE 品种补；未知返回空串，verify 会因单位不一致拒绝。
    """
    m = {"CU": "吨", "AL": "吨", "ZN": "吨", "PB": "吨", "NI": "吨",
         "SN": "吨", "AO": "吨", "RU": "吨", "SP": "吨", "FU": "吨",
         "BU": "吨", "AU": "千克", "AG": "千克", "RB": "吨", "WR": "吨",
         "HC": "吨", "SS": "吨"}
    return m.get(code, "")


def aggregate_by_code(rows, fill_unit=True):
    """同品种多表（仓库/厂库）合并；不同单位绝不合并。"""
    agg = {}
    for r in rows or []:
        c = r.get("code")
        if not c:
            continue
        u = r.get("unit") or (_unit_for(c) if fill_unit else "")
        a = agg.setdefault(c, {"code": c, "unit": u, "volume": 0.0,
                               "change": 0.0, "tables": [],
                               "unit_mixed": False})
        if a["unit"] != u:
            a["unit_mixed"] = True
        a["volume"] += r["volume"]
        a["change"] += r["change"]
        a["tables"].append(r["name"])
    return agg


# ══════════════════════════════════ 快照
def build_snapshot(rows, trade_date, source, ann_date=None):
    """统一快照（与 fundamentals.snapshot 同形，load_series 可直接读）。"""
    agg = aggregate_by_code(rows)
    items = {k: {"volume": v["volume"], "change": v["change"],
                 "unit": v["unit"], "tables": v["tables"],
                 "unit_mixed": v["unit_mixed"]}
             for k, v in agg.items()}
    snap = F.snapshot("receipt", trade_date, source, ann_date=ann_date,
                      weekly=False, items=items, n_warehouses=len(rows))
    return snap


def collect_day(trade_date, timeout=12.0, allow_legacy=True):
    """某交易日：新门户优先，404 才回退旧 .dat。返回 (snap, info)。"""
    d = _ymd(trade_date)
    ok, txt, n = get(url_new(d), timeout)
    if ok:
        rows = parse_all_html(txt, _ds(d))
        # ★ v2.27.17 实测：2025-11 ~ 2026-07 的历史页只有 33 个品种表
        #   （当期 34 个），2025-11-13 前后甚至 31 个。按 34 硬校验会把
        #   165 个真实交易日误判成「格式改版」。改为只要求「表数 ≥ 30
        #   且目标品种 NI/SS 都在」，并把实际表数写进 info 便于复核。
        codes = {r["code"] for r in rows}
        if len(rows) < 30 or not {"NI", "SS"}.issubset(codes):
            return None, {"error": "品种表 %d 个或 NI/SS 缺失，格式可能改版"
                                   % len(rows), "url": url_new(d)}
        return build_snapshot(rows, _ds(d), SRC_NEW), {
            "source": SRC_NEW, "url": url_new(d), "bytes": n,
            "n_rows": len(rows), "method": "total_row/detail_sum"}
    if not allow_legacy:
        return None, {"error": "新门户取不到：%s" % txt[:110],
                      "url": url_new(d)}
    ok2, txt2, n2 = get(url_old(d), timeout)
    if not ok2:
        return None, {"error": "新门户 %s；旧 .dat %s"
                               % (txt[:80], txt2[:80]), "url": url_new(d)}
    rows2, meta = parse_legacy_dat(txt2, _ds(d))
    if not rows2:
        return None, {"error": "旧 .dat 无总计行：%s" % meta,
                      "url": url_old(d)}
    return build_snapshot(rows2, _ds(d), SRC_OLD), {
        "source": SRC_OLD, "url": url_old(d), "bytes": n2,
        "n_rows": len(rows2), "method": "legacy_total_row",
        "warnings": meta["warnings"], "tradingday": meta["tradingday"]}


def available_days(timeout=12.0):
    ok, txt, n = get(url_list(), timeout)
    if not ok:
        return [], {"ok": False, "error": txt[:120]}
    m = re.search(r'"dataList"\s*:\s*"([^"]*)"', txt)
    days = re.findall(r"\d{8}", m.group(1)) if m else []
    return days, {"ok": True, "n": len(days), "bytes": n,
                  "start": (json.loads(txt).get("startDate")
                            if txt.strip().startswith("{") else ""),
                  "end": (json.loads(txt).get("endDate")
                          if txt.strip().startswith("{") else "")}


def enumerate_days(days, need, backfill=True):
    """在已知交易日列表基础上按周末规则往前枚举（节假日数据缺失如实注明）。

    ⚠ 只用于**回填**，不用于逐日采集；枚举出的日期若非交易日会 404/无数据，
      collect_day 会自动跳过并计入 failed，不会写假样本。
    """
    have = list(days)
    if not backfill or len(have) >= need:
        return have[-need:]
    d = F._d(have[0]) if have else last_trading_day()
    if not have:
        # ★ v2.27.18：无清单时先纳入「最近交易日」本身，再往前枚举，
        #   否则降级版会少掉最新一根（12-11），与带清单版口径不同。
        have = [d.strftime("%Y%m%d")]
    while len(have) < need:
        d -= dt.timedelta(days=1)
        if d.weekday() >= 5:
            continue
        have.insert(0, d.strftime("%Y%m%d"))
        if len(have) > need * 3:      # 防死循环
            break
    return have[-need:]


# ══════════════════════════════════ 序列读写
def series_dir(rseries="daily"):
    return DIR_HIST if rseries == "hist" else DIR_DAILY


def _iter_snapshots(rseries="daily"):
    d = series_dir(rseries)
    if not os.path.isdir(d):
        return []
    return [os.path.join(d, fn) for fn in sorted(os.listdir(d))
            if fn.endswith(".json") and not fn.startswith((".", "_"))]


def load_series(rseries="daily", symbol=None, as_of=None):
    """按 available_date 过滤（防未来函数），与 F.load_series 同语义。"""
    asof = F._d(as_of) or dt.date.today()
    out = []
    for p in _iter_snapshots(rseries):
        try:
            o = json.load(io.open(p, "r", encoding="utf-8"))
        except Exception:
            continue
        ad, td = F._d(o.get("available_date")), F._d(o.get("trade_date"))
        if ad is None or td is None or ad > asof:
            continue
        items = o.get("items") or {}
        if symbol:
            v = items.get(symbol.upper())
            if v is None:
                continue
            out.append({"trade_date": F._ds(td),
                        "available_date": F._ds(ad), "value": v,
                        "raw": o, "path": p})
        else:
            out.append({"trade_date": F._ds(td),
                        "available_date": F._ds(ad), "value": items,
                        "raw": o, "path": p})
    out.sort(key=lambda x: (x["trade_date"], x["available_date"]))
    return out


def consistency_check(recs):
    """逐日差分校验：V_t - V_{t-1} ≈ change_t，跨源拼接点也适用。

    ⚠ v2.27.17：回填序列允许有缺口（节假日/404 的日子没落盘），
      此时 V_t - V_{t-1} 跨了多天，与单日 change_t 对不上是**正常的**。
      只在两个相邻数据日间隔 ≤3 个日历日（正常周末）时才校验；
      跨缺口跳过并计入 skipped_gaps，不误报成口径不一致。
    """
    bad = []
    prev, prev_date = {}, {}
    for r in recs:
        td = F._d(r.get("trade_date"))
        val = r["value"] if isinstance(r["value"], dict) else {}
        # load_series(symbol=...) 返回的是**单个品种**的 value；
        # 回填演练传的是 {code: value} 的 items。两种都要能校验。
        items = {"_single": val} if "volume" in val else val
        for k, v in items.items():
            if not isinstance(v, dict):
                continue
            vt, ch = F._num(v.get("volume")), F._num(v.get("change"))
            if vt is None:
                continue
            if k in prev and ch is not None:
                pd = prev_date.get(k)
                gap = (td - pd).days if (td and pd) else 999
                if gap <= 3:            # 连续交易日才校验
                    diff = vt - prev[k]
                    if abs(diff - ch) > 1.5:
                        bad.append((r["trade_date"], k, diff, ch))
            prev[k] = vt
            prev_date[k] = td
    return bad


def explain_diff(snaps, bad):
    """把差分不一致分类：跨源「统计范围扩展」 vs 真口径错误。

    实测 2025-11-13（旧 .dat → 新门户 all.html 切换点）：
      RB  95,493(仓库) → 111,927(仓库+厂库)  diff=+16,434，
          新源 change=-5,166（隐含新口径昨值 117,093）
      HC  95,543(仓库) → 137,606(仓库+厂库)  diff=+42,063，
          新源 change=+12,063（隐含新口径昨值 125,543）
      NI  31,824 → 32,694  diff=+870 = change  ✓ 完全一致
    根因是**新门户把「厂库」仓单纳入同一品种**，两源都是真实数据，
    只是覆盖范围不同；不是解析错误、不是未来函数。
    """
    by_date = {x["trade_date"]: x for x in snaps}
    order = [x["trade_date"] for x in snaps]
    idx = {d: i for i, d in enumerate(order)}
    out = {"splice_scope": [], "real_mismatch": []}
    for td, code, diff, ch in bad:
        i = idx.get(td)
        cur = by_date.get(td)
        prev = by_date.get(order[i - 1]) if i and i > 0 else None
        cv = (cur or {}).get("items", {}).get(code, {}) or {}
        pv = (prev or {}).get("items", {}).get(code, {}) or {}
        src_cross = (cur and prev and
                     cur.get("source") != prev.get("source"))
        nt, pt = len(cv.get("tables") or []), len(pv.get("tables") or [])
        if src_cross and nt != pt:
            out["splice_scope"].append({
                "date": td, "code": code, "diff": diff, "change": ch,
                "from_source": prev.get("source"),
                "to_source": cur.get("source"),
                "tables_before": pt, "tables_after": nt,
                "tables": cv.get("tables"),
                "implied_prev_new_scope": round((cv.get("volume") or 0) - ch, 2)})
        else:
            out["real_mismatch"].append({
                "date": td, "code": code, "diff": diff, "change": ch,
                "from_source": (prev or {}).get("source"),
                "to_source": (cur or {}).get("source"),
                "tables_before": pt, "tables_after": nt})
    return out


def manifest_for(snaps, sources=None, n_snapshots=None):
    """sources / n_snapshots 可注入：--resume 增量写入时要用**目录全量**
       口径，不能用本次采到的那几份覆盖，否则 manifest 的 sources 与
       fingerprint 会随重跑次数漂移。
    """
    srcs = sorted(sources if sources is not None
                  else set(s["source"] for s in snaps))
    return {"kind": "receipt", "series": "hist",
            "created_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "sources": srcs,
            "source_rule": "新门户 all.html 优先，404 回退旧 dailystock.dat",
            "splice_note": ("切换点 2025-11-13（旧 dailystock.dat → 新门户 "
                            "all.html）。镍/不锈钢等单一仓库品种两源逐值一致"
                            "（如 11-17 镍 35,826/+799）；RB/HC 因新门户"
                            "纳入「厂库」表而出现跨源范围扩展，差分校验会"
                            "分类为 splice_scope，不可与真口径错误混同。"
                            "旧 .dat 已跳过合计$$Subtotal 等聚合行"),
            "unit_rule": "单位因品种而异（吨/千克/桶），不同单位不可横向相加",
            "available_date_rule": "trade_date+1（收盘后发布）",
            "factor": "ln(V_t / V_{t-1})，V_{t-1}=V_t-change_t",
            "n_snapshots": (n_snapshots if n_snapshots is not None
                            else len(snaps)),
            "fingerprint": F._sha({"sources": srcs,
                                   "unit_rule": "per_symbol",
                                   "factor": "ln_change",
                                   "available_date": "trade_date+1"})
            if hasattr(F, "_sha") else
            __import__("hashlib").sha256(
                json.dumps({"sources": srcs, "factor": "ln_change",
                            "available_date": "trade_date+1"},
                           sort_keys=True).encode()).hexdigest()[:16]}


def build_manifest(snaps):
    """按「目录已有 + 本次采到」的全量口径构造 manifest。

    ★ v2.27.18：--resume 增量写入时，目录里已有快照的 source 也要算进去，
      否则「本次只采了新门户」会把旧 .dat 源抹掉，fingerprint 随重跑漂移。
      命令行打印与 write_series 都调它，保证屏幕数字 == 落盘数字。
    """
    d = DIR_HIST
    all_srcs, all_dates = set(), set()
    if os.path.isdir(d):
        for fn in os.listdir(d):
            if not fn.endswith(".json") or fn.startswith((".", "_")):
                continue
            try:
                o = json.load(io.open(os.path.join(d, fn), "r",
                                      encoding="utf-8"))
                if o.get("source"):
                    all_srcs.add(o["source"])
                if o.get("trade_date"):
                    all_dates.add(o["trade_date"])
            except Exception:
                pass
    for x in snaps:
        all_srcs.add(x["source"])
        all_dates.add(x["trade_date"])
    return manifest_for(snaps, sources=all_srcs,
                        n_snapshots=len(all_dates))


def write_series(snaps, rseries="hist", overwrite=True):
    """原子写独立序列；hist 额外写 manifest。默认拒绝覆盖既有不同指纹。"""
    d = series_dir(rseries)
    os.makedirs(d, exist_ok=True)
    if rseries == "hist":
        m = build_manifest(snaps)
        mp = MANIFEST
        if os.path.isfile(mp) and not overwrite:
            try:
                old = json.load(io.open(mp, "r", encoding="utf-8"))
                if old.get("fingerprint") != m["fingerprint"]:
                    return False, "口径指纹不一致，拒绝写入（旧 %s / 新 %s）" \
                        % (old.get("fingerprint"), m["fingerprint"])
            except Exception:
                return False, "既有 manifest 不可读，拒绝写入"
        ok = F._atomic_json(mp, m)
        if not ok:
            return False, "manifest 写入失败"
    n = 0
    for s in snaps:
        p = os.path.join(d, _ymd(s["trade_date"]) + ".json")
        ok = F._atomic_json(p, s)
        n += bool(ok)
    return True, ("已写 %d/%d 份 → %s%s"
                  % (n, len(snaps), os.path.relpath(d, HERE),
                     "（含 manifest）" if rseries == "hist" else ""))


# ══════════════════════════════════ 状态与展示
def status(rseries="daily", as_of=None, symbol="NI"):
    asof = F._d(as_of) or dt.date.today()
    allrec = []
    for p in _iter_snapshots(rseries):
        try:
            allrec.append(json.load(io.open(p, "r", encoding="utf-8")))
        except Exception:
            continue
    usable = [o for o in allrec
              if (F._d(o.get("available_date")) or dt.date.max) <= asof]
    dates = sorted(o["trade_date"] for o in allrec if o.get("trade_date"))
    srcs = sorted(set(str(o.get("source") or "?") for o in allrec))
    recs = load_series(rseries, as_of=as_of)
    # ★ 全局差分不一致可能只出现在非目标品种（实测 RB/HC 2 处），
    #   不能因此说「NI 不可验证」。ready 按目标品种判定，全局只作信息展示。
    sym = (symbol or "NI").split(",")[0].strip().upper()
    bad_sym = consistency_check(load_series(rseries, symbol=sym,
                                            as_of=as_of))
    bad_all = consistency_check(recs)
    return {"series": rseries, "symbol": sym,
            "files": len(allrec), "usable": len(usable),
            "pending": len(allrec) - len(usable),
            "first": dates[0] if dates else None,
            "last": dates[-1] if dates else None,
            "sources": srcs, "n_codes": len(
                set(k for o in allrec for k in (o.get("items") or {}))),
            "consistency_bad": bad_sym, "consistency_bad_all": bad_all,
            "ready": (len(usable) >= F.MIN_SAMPLES and not bad_sym)}


# ══════════════════════════════════ 验证（先验后接）
def verify(symbol="NI", rseries="hist", as_of=None,
           forwards=(1, 5, 10, 20), align="close"):
    """仓单变动率因子对前瞻收益的 IC，复用 tech_validate 统计工具。

    ⚠ 硬门槛 MIN_SAMPLES=200；口径一致性（单位/差分）先于显著性。
    ⚠ 返回 ok=False 是**正确行为**，不是命令失败。
    """
    recs = load_series(rseries, symbol=symbol, as_of=as_of)
    pairs_raw = []
    units, srcs = set(), set()
    for r in recs:
        v = r["value"] or {}
        units.add(str(v.get("unit") or "?"))
        srcs.add(str(r["raw"].get("source") or "?"))
        vt, ch = F._num(v.get("volume")), F._num(v.get("change"))
        if vt is None or ch is None:
            continue
        vprev = vt - ch
        if vprev <= 0 or vt <= 0:
            continue
        # align="avail" 时改用 available_date（= trade_date+1）那根收盘
        # 作为收益起点，避免「收盘后公布的数据配当日收盘→次日收盘收益」
        start = (r["available_date"] if align == "avail"
                 else r["trade_date"])
        pairs_raw.append((start, math.log(vt / vprev)))
    bad = consistency_check(recs)
    if len(units) > 1:
        return {"ok": False, "symbol": symbol, "series": rseries,
                "n": len(pairs_raw), "need": F.MIN_SAMPLES,
                "reason": "单位集合 %s 不一致，不同单位不可混拼" % sorted(units),
                "hint": "检查快照 items 里的 unit 字段"}
    if bad:
        return {"ok": False, "symbol": symbol, "series": rseries,
                "n": len(pairs_raw), "need": F.MIN_SAMPLES,
                "reason": "逐日差分校验失败 %d 处（V_t−V_{t-1} ≠ change_t），"
                          "含跨源拼接点：%s" % (len(bad), bad[:3]),
                "hint": "两源口径未对齐，先修解析再谈 IC；不要拼接"}
    if len(pairs_raw) < F.MIN_SAMPLES:
        return {"ok": False, "symbol": symbol, "series": rseries,
                "n": len(pairs_raw), "need": F.MIN_SAMPLES,
                "reason": "可用样本 %d 根，未达 %d 根硬门槛；拒绝下结论"
                          % (len(pairs_raw), F.MIN_SAMPLES),
                "hint": "继续采集或扩大回填天数。攒够之前不做 IC、"
                        "不调权重、不进评级。"}
    try:
        import tech_validate as V
    except Exception as e:
        return {"ok": False, "reason": "tech_validate 不可用：%s" % e,
                "n": len(pairs_raw)}
    try:
        import history as H
        code = symbol if symbol.endswith("0") else symbol + "0"
        hrows = H.load(code)
    except Exception:
        hrows = []
    hidx = {(x.get("date") or "")[:10]: j for j, x in enumerate(hrows)}
    fmax = max(forwards)
    pairs = []
    for i in range(len(pairs_raw) - fmax):
        d, r0 = pairs_raw[i]
        if not hrows:
            break
        idx = hidx.get(d)
        if idx is None:
            continue
        p0 = F._num(hrows[idx].get("close"))
        if not p0:
            continue
        fw = {}
        for f in forwards:
            if idx + f < len(hrows):
                p1 = F._num(hrows[idx + f].get("close"))
                fw[f] = (p1 - p0) / p0 * 100 if p1 else None
        pairs.append((r0, fw))
    out = {"ok": True, "symbol": symbol, "series": rseries,
           "align": align,
           "n": len(pairs_raw), "n_pairs": len(pairs),
           "fmax": fmax, "n_tests": len(forwards),
           "bonf_threshold": V.ALPHA / len(forwards),
           "factor": "ln(V_t / V_{t-1})", "units": sorted(units),
           "sources": sorted(srcs),
           "n_eff_rule": "max(20, n / f) 按窗口分别折算",
           "windows": {}}
    for f in forwards:
        ic, n = V._pearson([p[0] for p in pairs],
                           [p[1].get(f) for p in pairs], min_n=20)
        neff_f = min(n, max(20, int(len(pairs_raw) / f)))
        p = V.p_from_ic(ic, neff_f)
        padj, ok = V.bonferroni(p, len(forwards))
        out["windows"][f] = {"ic": ic, "n": n, "n_eff": neff_f, "p": p,
                             "p_bonf": padj, "significant": ok}
    out["survived"] = [f for f in forwards
                       if out["windows"][f]["significant"]]
    eff_desc = "、".join("%d日:%d根" % (f, out["windows"][f]["n_eff"])
                        for f in forwards)
    out["hint"] = ("校正后存活窗口：%s（有效独立样本按窗口折算：%s）"
                   % (out["survived"], eff_desc)) \
        if out["survived"] else \
        ("校正后零项存活：只展示，不进评级"
         "（有效独立样本按窗口折算：%s）" % eff_desc)
    if align == "close" and 1 in forwards:
        out["hint"] += ("；⚠ align=close 的 1 日窗口用 trade_date 收盘→次日"
                        "收盘收益，而仓单日报收盘后才发布，属于理论上界，"
                        "用 --align avail 复核可交易口径")
    return out
