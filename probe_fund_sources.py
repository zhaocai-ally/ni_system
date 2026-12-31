#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
probe_fund_sources.py — 仓单 / 会员持仓 / 基差 三档信息源能力探测

承接期限结构验证（fund verify 零项存活）之后的「换信息源」路线。
仍按既定铁律：**先验后接、不显著只展示、不进评级**。

本脚本只回答「门开没开、口径对不对」，不采集、不落样本、不改系统：
  A 交易所公开仓单页（4 源）      复用 fundamentals.probe_receipt 真实解析器
  B 会员持仓排名多所可达性        复用 fundamentals.fetch
  C 天勤 SSWE 仓单/现货 quote     TqSdk 只读订阅，列真实字段
  D 基差 / 现货                   盘点本地 + 列口径三问（MANUAL_INPUT）
  E available_date 守门自检        纯函数，确认无未来函数规则
  F 解析器离线样例自检            验证 Python 3.15 能跑、分类逻辑正确

只读：TqSim 模拟账户、不下单、不写账本、不写 data/fund/term/ 与 hist/。
仅 --save 时落两个新文件：data/fund/probe_sources.json / probe_sources_report.md
所有网络调用有限时；Ctrl+C 时还没写盘。

用法：
  python probe_fund_sources.py --offline           # 1 秒自检，不联网不写盘
  python probe_fund_sources.py --save              # 联网实测（约 60~90s）
  python probe_fund_sources.py --save --timeout 8  # 单源超时调短
"""
import argparse
import datetime as dt
import io
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fundamentals as F

LINE = "=" * 76
THIN = "-" * 76
OUT_JSON = os.path.join(F.FUND_DIR, "probe_sources.json")
OUT_MD = os.path.join(F.FUND_DIR, "probe_sources_report.md")

# 会员持仓排名公开页（B 组只探可达性，不强求解析器 —— 系统目前只有 cffex 解析器）
RANK_PAGES = {
    "shfe_rank": "https://www.shfe.com.cn/data/dailydata/{ymd}dailyPos.dat",
    "dce_rank": "http://www.dce.com.cn/publicweb/quotesdata/memberDealPosiQuotes.html",
    "czce_rank": "https://www.czce.com.cn/cn/DFSStaticFiles/Future/{y}/{ymd}/"
                 "FutureDataHolding.htm",
}

# 基差/现货本地候选（D 组只盘点，不联网、不自动爬）
SPOT_CANDIDATES = (
    "data/fund/basis", "data/fund/spot", "data/basis.csv", "data/spot.csv",
    "data/futures_spot_price.csv", "data/instruments.json", "instruments.json",
)

STATUS_ORDER = ("OK", "QUOTE_ONLY", "NONTRADING_NO_DATA", "FORMAT_CHANGED",
                "DENIED", "TIMEOUT", "MANUAL_INPUT", "NOT_SUPPORTED", "ERROR")


def last_trading_day(d):
    """回退到最近交易日：只扣周末，节假日数据缺失时明确降级。"""
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def template_has_date(tpl):
    return "{ymd}" in tpl


def _install_log_filter():
    """给 root handlers 装 INFO 过滤器。

    ⚠ 为什么压 level 不够：tqsdk 在 TqApi 构造、连接建立、close 时都会
      重新配置 root logger（实测 18:22:27 / 18:22:35 两条 INFO 照样出现）。
      filter 挂在 handler 上，重配 level 不会移除它；只放行 WARNING 及以上，
      不误伤程序自己的 print。
    """
    import logging
    class _OnlyWarn(logging.Filter):
        def filter(self, rec):
            return rec.levelno >= logging.WARNING
    root = logging.getLogger()
    for h in list(root.handlers):
        try:
            if not any(isinstance(f, _OnlyWarn) for f in h.filters):
                h.addFilter(_OnlyWarn())
        except Exception:
            pass


def _say(msg):
    print("  " + msg, flush=True)


def _deadline(sec):
    return time.time() + sec


# 仓单量字段名启发式（仅用于判定，不据此造数据）
# ⚠ v2.27.14 修正：裸 "stock" 会误命中 stock_dividend_ratio（股息率），
#   实测 73 个字段里唯一命中的就是它 —— 一个股票/基金通用 quote 字段，
#   和仓单量毫无关系。仓单字段必须是「仓单语义」的词，不能只看含 stock。
WAREHOUSE_KEYS = ("warehouse_stocks", "warehouse_receipt", "wrtwghts",
                  "wrtchange", "warehouse", "receipt", "inventory",
                  "cangdan", "仓单", "instore", "regvol", "stock_volume")
WAREHOUSE_EXCLUDE = ("dividend", "ratio", "yield", "bonus", "split",
                     "pe_ratio", "pb_ratio", "holder", "share", "equity")
PRICE_KEYS = ("price", "close", "last", "settle", "open", "high", "low",
              "bid", "ask", "amount", "volume")


def warehouse_fields(keys):
    """仓单量字段判定：含仓单语义词、且不含股票/比率类排除词。"""
    out = []
    for k in keys or []:
        low = str(k).lower()
        if any(w in low for w in WAREHOUSE_EXCLUDE):
            continue
        if any(w in low for w in WAREHOUSE_KEYS):
            out.append(k)
    return out


def _jsonable(v):
    """quote 字段值 → 可 JSON 化。

    ⚠ tqsdk quote 里混有 TradingTime 等自定义对象（实测
      `TypeError: Object of type TradingTime is not JSON serializable`），
      在**收集时**就归一化，而不是等最后 dumps 崩掉。
      自定义对象转成带类型名的字符串，保留可追溯性、不丢信息。
    """
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (dt.date, dt.datetime, dt.time)):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    return "%s(%s)" % (type(v).__name__, str(v)[:120])


def _fallback(o):
    """json.dumps 最后一道兜底，双保险。"""
    return "%s(%s)" % (type(o).__name__, str(o)[:120])


def _wait_update(api, sec):
    """所有等待必须有界；TypeError 时读初始快照，绝不掉进无参数 wait_update。"""
    try:
        return api.wait_update(deadline=_deadline(sec))
    except TypeError:
        return None
    except Exception:
        return None


def _creds():
    """与系统同口径读凭据，不打印值。"""
    u = os.environ.get("TQ_USER") or ""
    p = os.environ.get("TQ_PASS") or ""
    src = "环境变量"
    if not (u and p):
        fp = os.path.join(HERE, "data", "tq_account.json")
        try:
            o = json.load(io.open(fp, encoding="utf-8"))
            u = o.get("user") or o.get("username") or ""
            p = o.get("password") or o.get("pass") or ""
            src = "本地文件 data/tq_account.json"
        except Exception:
            return None, None, "未配置"
    return u, p, src if (u and p) else "未配置"


# ---------------------------------------------------------------- A 组
def probe_official(timeout, as_of=None):
    out = []
    d = as_of or last_trading_day(dt.date.today())
    for s in F.RECEIPT_SOURCES:
        t0 = time.time()
        _say("A · %-6s %s" % (s, "探测中（限时 %ss）..." % timeout))
        tpl = F.RECEIPT_SOURCES[s][0]
        date_note = ("URL 嵌入 %s" % d.strftime("%Y%m%d")
                     if template_has_date(tpl) else
                     "URL 不含日期，查询日由页面表单决定（脚本无法指定）")
        try:
            r = F.probe_receipt(s, trade_date=d.strftime("%Y-%m-%d"),
                                timeout=timeout)
        except Exception as e:
            r = {"ok": False, "source": s,
                 "error": "%s: %s" % (type(e).__name__, str(e)[:120])}
        if r.get("ok"):
            st = "OK"
            _say("    ✓ %s  解析 %s 行" % (s, r.get("n_rows")))
        elif r.get("error") and any(k in r["error"] for k in
                                    ("timed out", "Timeout", "timeout")):
            st = "TIMEOUT"
            _say("    ⏱ %s  超时" % s)
        elif r.get("error"):
            st = "DENIED"
            _say("    ✕ %s  %s" % (s, r["error"][:90]))
        else:
            # ★ 实测 2026-12-12（周六）cffex 页面「没有您所查询的数据」；
            #   改查 12-11 就有完整三块并排表格。0 行不等于字段改版。
            st = "NONTRADING_NO_DATA"
            _say("    ⚠ %s  页面可达但 0 行（%s；先排除非交易日/无数据日）"
                 % (s, date_note))
        out.append({"group": "A", "name": "official_" + s, "status": st,
                    "url": r.get("url", ""), "n_rows": r.get("n_rows"),
                    "sample": r.get("sample"), "error": r.get("error"),
                    "as_of": d.strftime("%Y-%m-%d"),
                    "date_note": date_note,
                    "hint": r.get("hint"),
                    "elapsed": round(time.time() - t0, 1)})
    return out


# ---------------------------------------------------------------- B 组
def probe_rank(timeout, as_of=None):
    out = []
    d = as_of or last_trading_day(dt.date.today())
    for k, tpl in RANK_PAGES.items():
        url = tpl.format(ymd=d.strftime("%Y%m%d"), y=d.year,
                         ymd_dash=d.strftime("%Y-%m-%d"))
        t0 = time.time()
        _say("B · %-12s 可达性..." % k)
        ok, payload = F.fetch(url, timeout=timeout)
        if ok:
            n = len(payload) if isinstance(payload, str) else 0
            # 现有解析器只有 cffex；这里仅报「有内容」，真接还要写解析器
            st = "FORMAT_CHANGED" if n < 200 else "OK"
            _say("    %s %s  %s 字节" % ("✓" if st == "OK" else "⚠", k, n))
            err = None
        else:
            st = "TIMEOUT" if "timed out" in str(payload).lower() else "DENIED"
            _say("    ✕ %s  %s" % (k, str(payload)[:90]))
            n, err = 0, str(payload)[:150]
        out.append({"group": "B", "name": k, "status": st, "url": url,
                    "bytes": n, "error": err,
                    "hint": "仅探可达性；系统尚无该所排名解析器",
                    "elapsed": round(time.time() - t0, 1)})
    return out


# ---------------------------------------------------------------- C 组
def probe_tq(timeout):
    """天勤 SSWE 仓单/现货 quote。缺依赖或凭据时干净早退。"""
    _say("C · 天勤 SSWE 仓单/现货 quote ...")
    try:
        from tqsdk import TqApi, TqAuth, TqSim
    except Exception as e:
        _say("    ⊘ tqsdk 不可用（%s），跳过；不构造 TqApi" % type(e).__name__)
        return [{"group": "C", "name": "tq_sswe", "status": "NOT_SUPPORTED",
                 "error": "tqsdk 不可用：%s" % type(e).__name__,
                 "hint": "沙盒无 tqsdk；本项须本机实测"}]

    u, p, src = _creds()
    if not (u and p):
        _say("    ⊘ 凭据未配置，跳过（不构造 TqApi，避免 asyncio 警告）")
        return [{"group": "C", "name": "tq_sswe", "status": "NOT_SUPPORTED",
                 "error": "缺少 TQ_USER/TQ_PASS 或 data/tq_account.json",
                 "hint": "注册地址以官方页面为准"}]

    api = None
    try:
        # 复用系统同款静音：tqsdk 走 root logger，构造/close 会重配
        try:
            F._quiet_tqsdk()
        except Exception:
            pass
        try:
            _install_log_filter()
        except Exception:
            pass
        api = TqApi(TqSim(init_balance=1000000.0), auth=TqAuth(u, p),
                    web_gui=False)
        try:
            F._quiet_tqsdk()
            _install_log_filter()
        except Exception:
            pass
        _wait_update(api, min(8.0, timeout))
        syms = ("SSWE.CUH", "SSWE.NIH", "SSWE.ALH")
        quotes = {}
        for s in syms:
            try:
                quotes[s] = api.get_quote(s)
            except Exception as e:
                quotes[s] = {"_error": "%s: %s" % (type(e).__name__, str(e)[:80])}
        _wait_update(api, min(8.0, timeout))
        rows = {}
        for s, q in quotes.items():
            if isinstance(q, dict):
                rows[s] = q
                continue
            d = {}
            for k in dir(q):
                if k.startswith("_"):
                    continue
                try:
                    v = getattr(q, k)
                    if callable(v):
                        continue
                    d[k] = _jsonable(v)
                except Exception:
                    pass
            rows[s] = d
        ok = any(isinstance(v, dict) and "_error" not in v and v
                 for v in rows.values())
        keys = sorted({k for d in rows.values() if isinstance(d, dict)
                       for k in d})
        wh_like = warehouse_fields(keys)
        px_like = [k for k in keys
                   if any(w in k.lower() for w in PRICE_KEYS)]
        excluded = [k for k in keys
                    if "stock" in k.lower() and k not in wh_like]
        st = "OK" if (ok and wh_like) else ("QUOTE_ONLY" if ok else "FORMAT_CHANGED")
        _say("    %s 订阅 %d 个 SSWE 符号，共 %d 个字段"
             % ("✓" if ok else "⚠", len(rows), len(keys)))
        _say("    仓单量字段：%s" % (wh_like or "【无】"))
        _say("    行情/价格字段 %d 个：%s" % (len(px_like), px_like[:14] or "【无】"))
        if excluded:
            _say("    已排除的伪仓单字段：%s（含 stock 但属股票/比率类）"
                 % excluded)
        if not wh_like:
            _say("    ⚠ 无仓单量字段 → SSWE quote 是 73 字段通用行情快照，"
                 "P1 自动化不成立；不能拿价格或盘口量冒充仓单")
        return [{"group": "C", "name": "tq_sswe", "status": st,
                 "auth_source": src, "symbols": rows, "all_keys": keys,
                 "warehouse_like": wh_like, "price_like": px_like,
                 "excluded_pseudo": excluded,
                 "has_warehouse_field": bool(wh_like),
                 "c_verdict": ("发现仓单量字段，需逐个核对单位与公布口径"
                               if wh_like else
                               "无仓单量字段：SSWE 仅为通用行情 quote，"
                               "P1 自动采集在本账号上不成立"),
                 "hint": ("此组只读订阅，不下单；判定以 all_keys 为准，"
                          "不能因为符号名带 SSWE 就假定返回仓单数据")}]
    except Exception as e:
        return [{"group": "C", "name": "tq_sswe", "status": "ERROR",
                 "error": "%s: %s" % (type(e).__name__, str(e)[:150]),
                 "hint": "凭据只显示来源，不显示值"}]
    finally:
        if api is not None:
            try:
                F._quiet_tqsdk()
                _install_log_filter()
            except Exception:
                pass
            try:
                api.close()
            except Exception:
                pass


# ---------------------------------------------------------------- D 组
def probe_basis():
    _say("D · 基差 / 现货：本地盘点 + 口径三问")
    found = []
    for rel in SPOT_CANDIDATES:
        p = os.path.join(HERE, rel)
        if os.path.exists(p):
            found.append({"path": rel,
                          "is_dir": os.path.isdir(p),
                          "size": (os.path.getsize(p) if os.path.isfile(p)
                                   else None)})
    # contracts.json 里是否含现货/基差字段
    cf = os.path.join(HERE, "data", "contracts.json")
    cfields = []
    if os.path.isfile(cf):
        try:
            o = json.load(io.open(cf, encoding="utf-8"))
            if isinstance(o, dict):
                for v in list(o.values())[:3]:
                    if isinstance(v, dict):
                        cfields = list(v.keys())[:14]
                        break
        except Exception:
            pass
    _say("    本地现货/基差文件 %d 个；contracts.json 字段 %s"
         % (len(found), cfields[:8]))
    return [{
        "group": "D", "name": "basis_spot", "status": "MANUAL_INPUT",
        "local_candidates": found, "contracts_fields": cfields,
        "hint": "基差不是交易所发布的数字，需自己算；本项刻意不自动爬第三方站点",
        "three_questions": [
            "价格口径：现货价用哪家、期货腿用收盘价还是结算价？",
            "合约口径：用主力连续、还是指定交割月？换月跳变如何标注？",
            "符号口径：基差 = 现货−期货 还是 期货−现货？两套序列绝不能混拼",
        ],
        "rule": "口径冻结成一份 data/fund/basis.csv 后才允许谈验证；"
                "先手工/半自动快照，不引第三方库",
    }]


# ---------------------------------------------------------------- E 组
def probe_guard():
    """纯函数自检：available_date 是否挡住未公布数据。"""
    checks = []
    # 日更：数据日 12-11 → 可用日 12-12，as_of=12-11 必须挡住
    ad = F.available_date("2026-12-11")
    checks.append({"name": "daily_lag", "got": ad,
                   "pass": ad == "2026-12-12"})
    # 周报：再 +2 自然日
    aw = F.available_date("2026-12-11", weekly=True)
    checks.append({"name": "weekly_lag", "got": aw,
                   "pass": aw == "2026-12-14"})
    # 公布日显式覆盖
    aa = F.available_date("2026-12-10", ann_date="2026-12-12")
    checks.append({"name": "ann_date_override", "got": aa,
                   "pass": aa == "2026-12-13"})
    okg = all(c["pass"] for c in checks)
    _say("E · available_date 守门 %s（%s）"
         % ("✓" if okg else "✗", ", ".join(c["got"] or "—" for c in checks)))
    return [{"group": "E", "name": "future_guard",
             "status": "OK" if okg else "ERROR", "checks": checks,
             "hint": "读取一律按 available_date<=as_of 过滤，绝不按 trade_date join"}]


# ---------------------------------------------------------------- F 组（离线）
SAMPLES = {
    "shfe": '[{"VARNAME":"CU","REGNAME":"仓库A","WRTWGHTS":1234,'
            '"WRTCHANGE":-20},{"VARNAME":"NI","REGNAME":"仓库B",'
            '"WRTWGHTS":88,"WRTCHANGE":5}]',
    "czce": "<table><tr><td>品种</td><td>仓库</td><td>昨日仓单量</td>"
            "<td>今日仓单量</td><td>增减</td></tr>"
            "<tr><td>SR</td><td>某库</td><td>100</td><td>120</td><td>20</td></tr>"
            "</table>",
    "dce": "品种,仓库,昨日仓单,今日仓单,增减\nM,某库,50,60,10\n",
    "cffex": "<table><tr><td>名次</td><td>会员简称</td><td>持买单量</td>"
             "<td>比上交易日增减</td></tr>"
             "<tr><td>1</td><td>某期货</td><td>3000</td><td>120</td></tr></table>",
}


def probe_parsers():
    out = []
    for k, tpl in F.RECEIPT_SOURCES.items():
        parser = tpl[1]
        try:
            rows = parser(SAMPLES.get(k, ""))
            n = len(rows)
            st = "OK" if n > 0 else "FORMAT_CHANGED"
        except Exception as e:
            n, st = 0, "ERROR"
            rows = [{"_error": str(e)[:100]}]
        out.append({"group": "F", "name": "parser_" + k, "status": st,
                    "n_rows": n, "sample": rows[:2]})
    okg = all(x["status"] == "OK" for x in out)
    _say("F · 四个解析器离线样例 %s（%s）"
         % ("✓" if okg else "✗",
            "/".join("%s:%s" % (x["name"], x["n_rows"]) for x in out)))
    return out


# ---------------------------------------------------------------- 判定
def verdict(rows):
    a = [r for r in rows if r["group"] == "A"]
    b = [r for r in rows if r["group"] == "B"]
    c = [r for r in rows if r["group"] == "C"]
    usable = [r["name"] for r in a if r["status"] == "OK"]
    rank_ok = [r["name"] for r in b if r["status"] == "OK"]
    nond = [r["name"] for r in (a + b)
            if r["status"] == "NONTRADING_NO_DATA"]
    tq_ok = any(r["status"] in ("OK", "QUOTE_ONLY") for r in c)
    tq_warehouse = any(r.get("has_warehouse_field") for r in c)
    lines = []
    if not a and not b and not c:
        # 离线自检没跑 A/B/C，不能据此下能力结论
        return {"usable_receipt": [], "rank_reachable": [],
                "tq_sswe_usable": False,
                "tq_sswe_has_warehouse": False,
                "nond_count": 0,
                "lines": ["离线自检态：未做联网能力判定（A/B/C 组未运行）；"
                          "这只是验证守门与解析器能跑，不能当实测",
                          "本机跑 python probe_fund_sources.py --save 才出能力清单",
                          "所有新因子一律先过样本外 + Bonferroni 多重检验，"
                          "不显著只展示、不进评级；technicals.py 保持不动"]}
    if usable:
        lines.append("仓单/库存可走自动采集：%s（仍需确认公布日与 "
                     "available_date，接进日更默认关）" % "、".join(usable))
    else:
        lines.append("仓单/库存四源无解析行：需按当期页面格式新写解析器，"
                     "或改手工快照；不硬写一个跑出来 0 条的日更")
    if nond:
        lines.append("⚠ 其中 %d 项只是「页面可达 0 行」：%s 等非交易日/无数据日"
                     "也会这样，不等于字段改版。请用 --as-of 指定交易日复核"
                     % (len(nond), "、".join(nond)))
    if tq_ok and tq_warehouse:
        lines.append("天勤 SSWE 发现仓单量字段：可作为 P1 第二条路，"
                     "但必须先逐字段核对单位与公布口径，再谈采集")
    else:
        lines.append("天勤 SSWE 订阅成功但**无仓单量字段**（QUOTE_ONLY）："
                     "73 字段通用行情快照，不能拿 last_price / 盘口量 / "
                     "stock_dividend_ratio 冒充仓单；P1 自动采集不成立")
    if not usable and not tq_warehouse and not rank_ok and not nond:
        lines.append("【终局】官网四源 + 会员排名 + 天勤 SSWE 三条自动采集路径"
                     "全部封死；不写跑出 0 条的日更。剩下只有："
                     "(1) 手工/半自动快照 + 口径冻结；"
                     "(2) 你贴官网页面真实内容，按当期格式重写解析器；"
                     "(3) 先回答基差口径三问")
    if rank_ok:
        lines.append("会员持仓排名可达：%s；系统目前只有 cffex 解析器，"
                     "接新所要写解析器 + 明确「会员代理持仓≠主力意图」" % "、".join(rank_ok))
    lines.append("基差维持 MANUAL_INPUT：口径三问回答并冻结后再谈验证")
    lines.append("所有新因子一律先过样本外 + Bonferroni 多重检验，"
                 "不显著只展示、不进评级；technicals.py 保持不动")
    return {"usable_receipt": usable, "rank_reachable": rank_ok,
            "tq_sswe_usable": tq_ok,
            "tq_sswe_has_warehouse": tq_warehouse,
            "nond_count": len(nond), "lines": lines}


def render_md(res):
    L = ["# 仓单 / 会员持仓 / 基差 · 信息源能力探测", "",
         "生成：%s" % res["generated_at"],
         "模式：%s" % res["mode"], "",
         "> 只读探测，不落样本、不改系统代码；所有网络调用有限时。", "",
         "> 探测日：**%s**（含日期的 URL 按此拼接；"
         "不含日期的源由页面表单决定）" % res.get("as_of", "—"), "",
         "## 分级说明", "",
         "| 状态 | 含义 |", "|---|---|",
         "| OK | 页面可达且现有解析器解出数据行 / 订阅到真正的仓单量字段 |",
         "| QUOTE_ONLY | 订阅成功但仅通用行情字段，不是仓单量 |",
         "| NONTRADING_NO_DATA | 页面可达但 0 行；先排除周末/无数据日 |",
         "| FORMAT_CHANGED | 可达但格式/字段对不上，需新写解析器 |",
         "| DENIED / TIMEOUT | 站点要求特定 UA/Referer、拒绝或超时 |",
         "| MANUAL_INPUT | 刻意不自动化，需人工冻结口径 |",
         "| NOT_SUPPORTED | 本机缺依赖或凭据，不能当实测 |", "",
         "## 逐项结果", "",
         "| 组 | 项 | 状态 | 行数/字节 | 耗时 | 备注 |",
         "|---|---|---|---:|---:|---|"]
    for r in res["rows"]:
        n = r.get("n_rows") if r.get("n_rows") is not None else r.get("bytes", "")
        L.append("| %s | %s | %s | %s | %s | %s |"
                 % (r["group"], r["name"], r["status"], n,
                    r.get("elapsed", "—"), (r.get("error") or r.get("hint") or "")[:110]))
    c = next((r for r in res["rows"] if r["name"] == "tq_sswe"), None)
    if c:
        L += ["", "## 天勤 SSWE 字段判定", "",
              "- 订阅状态：%s" % c["status"],
              "- 仓单量字段：**%s**" % (c.get("warehouse_like") or "无"),
              "- 已排除的伪仓单字段：%s" % (c.get("excluded_pseudo") or []),
              "- 行情/价格字段 %d 个：%s"
              % (len(c.get("price_like") or []),
                 (c.get("price_like") or [])[:14]),
              "- 全部 %d 个字段（可复核）：`%s`"
              % (len(c.get("all_keys") or []),
                 ", ".join(c.get("all_keys") or [])),
              "- 判定：**%s**" % c.get("c_verdict", "—"), ""]
    L += ["", "## 基差口径三问", ""]
    d = next((r for r in res["rows"] if r["name"] == "basis_spot"), None)
    if d:
        for q in d["three_questions"]:
            L.append("- " + q)
        L += ["", "> " + d["rule"], ""]
    L += ["## 下一步判定", ""]
    for x in res["verdict"]["lines"]:
        L.append("- " + x)
    L += ["", "## 边界", "", "- " + res["limitation"], ""]
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true",
                    help="离线自检：只跑 E/F 组，不联网不写盘")
    ap.add_argument("--save", action="store_true",
                    help="落盘能力清单（仅两个新文件）")
    ap.add_argument("--timeout", type=float, default=12.0,
                    help="单源超时秒数，默认 12")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--as-of", default=None,
                    help="指定探测日 YYYY-MM-DD（默认回退到最近交易日，"
                         "只扣周末；用于复现某个交易日页面）")
    a = ap.parse_args()
    as_of = None
    if a.as_of:
        try:
            as_of = dt.date.fromisoformat(a.as_of)
        except ValueError:
            print("  ⚠ --as-of 格式应为 YYYY-MM-DD")
            return 2

    print(LINE)
    print("  仓单 / 会员持仓 / 基差 · 信息源能力探测（%s）"
          % ("离线自检" if a.offline else "联网实测"))
    print(THIN)
    print("  python %s.%s   fundamentals.py 同源解析器"
          % (sys.version_info[0], sys.version_info[1]))
    print("  ⚠ 只读：TqSim 模拟账户，不下单、不写账本、"
          "不写 data/fund/term/ 与 hist/")
    print("  ⚠ 每项有限时（单源 %ss）；长时间无输出按 Ctrl+C，此刻还没写盘"
          % a.timeout)
    if not a.offline:
        _d = as_of or last_trading_day(dt.date.today())
        print("  探测日 %s%s（URL 含日期的源按此拼接）"
              % (_d.isoformat(),
                 "" if as_of else " · 由今日回退到最近交易日，仅扣周末"))
    print(THIN)

    t0 = time.time()
    rows = []
    if a.offline:
        _say("离线自检：仅 E（守门）+ F（解析器样例），不联网")
        rows += probe_guard() + probe_parsers()
        if a.save:
            _say("[offline] 忽略 --save：自检结果刻意不落盘，"
                 "避免把 Mock 样例当实测")
    else:
        u, p, src = _creds()
        _say("凭据 %s" % src)
        rows += probe_official(a.timeout, as_of=as_of)
        rows += probe_rank(a.timeout, as_of=as_of)
        rows += probe_tq(a.timeout)
        rows += probe_basis()
        rows += probe_guard()
        rows += probe_parsers()

    counts = {s: sum(1 for r in rows if r["status"] == s)
              for s in STATUS_ORDER}
    v = verdict(rows)
    res = {"ok": True, "mode": "offline" if a.offline else "online",
           "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "python": "%s.%s" % (sys.version_info[0], sys.version_info[1]),
           "timeout": a.timeout,
           "as_of": (as_of or last_trading_day(dt.date.today())).isoformat(),
           "elapsed": round(time.time() - t0, 1),
           "counts": counts, "rows": rows, "verdict": v,
           "limitation": ("探测结论只覆盖当期页面格式与本机权限；"
                          "交易所改版、UA/Referer 策略变化都可能让结论失效。"
                          "涉及服务商能力边界以官方最新口径为准。")}

    print(THIN)
    print("  合计 %d 项：%s"
          % (len(rows), " / ".join("%s %d" % (k, n)
                                   for k, n in counts.items() if n)))
    print("  耗时 %.1fs" % res["elapsed"])
    print(THIN)
    print("  下一步判定")
    for x in v["lines"]:
        print("   · " + x)
    print(LINE)

    if a.save and not a.offline:
        os.makedirs(F.FUND_DIR, exist_ok=True)
        try:
            io.open(OUT_JSON, "w", encoding="utf-8").write(
                json.dumps(res, ensure_ascii=False, indent=2,
                           default=_fallback))
            io.open(OUT_MD, "w", encoding="utf-8").write(render_md(res))
            print("  已保存 → %s" % os.path.relpath(OUT_JSON, HERE))
            print("  能力清单 → %s" % os.path.relpath(OUT_MD, HERE))
        except Exception as e:
            print("  ⚠ 落盘失败：%s: %s" % (type(e).__name__, str(e)[:150]))
            print("    屏幕结论仍然有效；贴回本段输出即可，不必重跑")
            return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
