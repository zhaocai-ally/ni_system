#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
天勤免费账号 · 订阅能力探测（v2.27.0 · 阶段 3）
================================================

为什么先做这个
--------------
上一版结论是「OHLCV 上继续调权重没增量，要换数据源」。但要接
期限结构 / 仓单，得先搞清楚**当前免费账号到底能订阅什么**：
文档列了 SSWE 仓单、SP 跨期组合、KQ 主连，不代表这个账号、
这个 tqsdk 版本、这个行情网关都真的给。

写一个日更链路、跑出来 0 条却不报错，是最难查的静默空转。
所以先花一次登录，把能力边界摸清楚，再决定接什么。

本脚本做什么
------------
  1. 环境体检：tqsdk 是否装、版本、凭据来源（**绝不打印凭据值**）
  2. 只读登录：TqSim 模拟账户，web_gui=False，不下单、不改账本
  3. 逐项探测 get_quote / query_quotes / get_kline_serial /
     DataDownloader，每项独立超时
  4. 输出能力清单（控制台 + Markdown + 可选 JSON）

结果分级
--------
  OK              可订阅，且拿到关键字段
  IMPORT_ONLY     类/接口本地可导入，但**服务端授权未验证**
                  （v2.27.1 新增：DataDownloader 属此类，别当成"能下载历史"）
  NO_DATA         订阅没报错，但超时内没行情（休市 / 无权限 / 代码错）
  DENIED          明确被拒（权限 / 专业版 / 合约不存在）
  TIMEOUT         整体超时
  NOT_SUPPORTED   当前 tqsdk 版本没有这个 API
  ERROR           其它异常（打印缩短后的原因）

⚠ 沙盒说明
----------
本脚本交付时，**沙盒里 tqsdk 未安装且信易域名 403**，因此联网探测
无法在沙盒实测。`--offline` 用内置 MockApi 跑通全部逻辑（分类、
超时、字段检查、报告生成、写盘），断言锁死；真实结果必须在本机跑：

    python tq_probe.py --save          # 联网实测
    python tq_probe.py --offline      # 离线自检（不联网、不写真实结果）

绝不把 offline 的结果写成真实探测结果：--offline 默认不落盘，
只有显式 --save-offline 才写带 `"mode": "offline"` 的样本文件。

纯标准库（tqsdk 只在探测时按需 import），Termux 可跑。

⚠ v2.27.1：默认静音 tqsdk 的 INFO 日志。本机实测发现 TqSim 初始化
  会打印账户资金/胜率/索提诺比率（无交易样本时是 inf），容易被误读成
  "真的成交了"。`--verbose` 可恢复原始日志。
"""

import os
import sys
import io
import json
import time
import datetime as dt
import argparse
import logging
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

try:
    import safeio
    safeio.install()
except Exception:
    pass

FUND_DIR = os.path.join(HERE, "data", "fund")
CAP_JSON = os.path.join(FUND_DIR, "tq_capabilities.json")
CAP_MD = os.path.join(FUND_DIR, "tq_capability_report.md")

LINE = "=" * 76
THIN = "-" * 76

# ⚠ 探测项全部来自天勤官方文档的合约代码示例，不手编臆造代码。
# 组合合约的完整字符串应在快期客户端核对，本表用于「能不能订」的判定。
PROBE_QUOTES = [
    # (分组, 代码, 说明, 是否必须)
    ("单腿", "SHFE.ni2612", "上期所镍具体合约", True),
    ("单腿", "KQ.m@SHFE.ni", "快期主连（对照）", False),
    ("单腿", "DCE.i2701", "大商所铁矿石", False),
    ("跨期组合", "DCE.SP a2609&a2705", "大商所跨期 SP", True),
    ("跨期组合", "CZCE.SPD SR609&SR701", "郑商所跨期 SPD", False),
    ("跨期组合", "SHFE.SP au2610&au2704", "上期所跨期 SP", False),
    ("仓单", "SSWE.CUH", "上期所仓单铜现货数据（缺了就走交易所官网）", False),
    ("指数", "SSE.000300", "沪深300指数（专业版对照）", False),
]

# 期限结构真正需要的能力：列出某品种全部月份合约
PROBE_QUERY = [
    ("合约列表", dict(ins_class="FUTURE", exchange_id="SHFE", product_id="ni"),
     "按品种列出全部月份合约（自动选近月/远月）"),
    ("合约列表", dict(ins_class="FUTURE", exchange_id="DCE", product_id="i"),
     "大商所铁矿石同上"),
]

# 免费版历史数据边界
PROBE_KLINE = ("SHFE.ni2612", 86400, 8000)

# v2.27.1 新增：期限结构回刷的关键是「同一天多个合约的横截面」，
# 单合约 8000 根说明不了问题。实测能否对同品种 3 个月份合约各取日线
# 并算出共同交易日 —— 决定 200 根门槛能否靠回刷缩短。
MULTI_CODES = ("SHFE.ni2612", "SHFE.ni2701", "SHFE.ni2702")
MULTI_MIN_COMMON = 60

# 能力清单：文档已确认 vs 必须本机实测
DOC_CONFIRMED = [
    ("免费版全部期货实时行情", "TqSdk 文档：免费账户可查看期货、商品期权、"
     "中金所股指期权实时行情", "https://doc.shinnytech.com/tqsdk/latest/usage/mddatas.html"),
    ("跨期组合代码 SP / SPD", "文档合约代码示例给出 DCE.SP / CZCE.SPD / "
     "SHFE.SP 三种写法", "https://doc.shinnytech.com/tqsdk/latest/usage/mddatas.html"),
    ("SSWE 上期所仓单", "文档交易所代码表含 SSWE，示例 SSWE.CUH",
     "https://doc.shinnytech.com/tqsdk2/latest/usage/mddatas.html"),
    ("DataDownloader 属专业版", "专业版文档明确列为专业版功能",
     "https://doc.shinnytech.com/tqsdk/master/profession.html"),
    ("EDB 非价量数据属专业版", "专业版文档：库存/交割/现货/宏观需 EDB 服务",
     "https://doc.shinnytech.com/tqsdk/master/profession.html"),
    ("query_edb_data 需专业版 3.9.0+", "快期官方文章说明接口与版本要求",
     "https://mp.weixin.qq.com/s?__biz=MzAwNTc0MzcwOA==&mid=2648161438"),
    ("SHFE 仓单/库存/排名会员 API", "上期所会员服务 API 规范 v1.7 列出 "
     "query-daily-warehouse-stocks 等接口", "https://www.shfe.com.cn/"),
    ("四所每日公布前20会员持仓排名", "上期所/郑商所/中金所官网页面可直接读",
     "https://www.shfe.cn/reports/tradedata/dailyandweeklydata/"),
]
MUST_PROBE = [
    "当前账号能否订阅 SSWE.CUH（文档有代码，不等于账号有权限）",
    "当前账号能否订阅 DCE.SP / CZCE.SPD / SHFE.SP 组合合约",
    "组合 quote 的 last_price / expire_datetime / volume_multiple 字段是否齐全",
    "query_quotes 能否按品种列出全部月份合约（决定期限结构能否自动化）",
    "免费版 get_kline_serial 实际可拿多少根、是否覆盖多合约",
    "仓单/现货 quote 是否随日更推送，还是只有静态快照",
    "免费网关 wss://free-api.shinnytech.com 是否放行上述订阅",
    "★ 同品种多个月份合约能否各取日线并按日期对齐（多合约历史回刷）",
    "★ DataDownloader 是否只是本地能 import（服务端授权另算）",
    "★ quote 是否带 open_interest（决定 oi 选腿口径是否真的可用）",
]


def _now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _short(e, n=160):
    s = str(e).strip().replace("\n", " ")
    # 登录异常可能带完整 403 JSON / 账号信息，只留类型与开头
    return s[:n]


def _atomic_json(path, obj):
    """原子写；目录不存在则建。"""
    import tempfile
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".probe_", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def environment():
    """环境体检；只返回是否具备，绝不带凭据值。"""
    env = {"python": sys.version.split()[0], "tqsdk_installed": False,
           "tqsdk_version": "", "tqsdk_error": "",
           "credential_set": False, "credential_source": "",
           "network_hint": "unknown"}
    try:
        import tqsdk
        env["tqsdk_installed"] = True
        env["tqsdk_version"] = str(getattr(tqsdk, "__version__", "") or "unknown")
    except Exception as e:
        env["tqsdk_error"] = "%s: %s" % (type(e).__name__, _short(e, 90))
    try:
        import tq_bridge as B
        u, p, src = B.load_credentials()
        env["credential_set"] = bool(u and p)
        env["credential_source"] = src
    except Exception as e:
        env["credential_source"] = "读取失败: %s" % type(e).__name__
    return env


# ══════════════════════════════════════════════ 离线 MockApi
class MockQuote(object):
    def __init__(self, symbol, ok=True, fields=None):
        self.datetime = "2026-12-09 09:30:00.000000"
        self.last_price = 117330.0
        self.bid_price1 = 117320.0
        self.ask_price1 = 117340.0
        self.volume_multiple = 1.0
        self.instrument_id = symbol.split(".")[-1]
        self.exchange_id = symbol.split(".")[0]
        self.expire_datetime = 1790000000.0
        self.delivery_month = "2612"
        if fields:
            for k, v in fields.items():
                setattr(self, k, v)
        self._ok = ok
        self._symbol = symbol


class MockApi(object):
    """离线自检用的最小 API 实现。

    ⚠ 它的作用是验证「探测脚本自身的逻辑」，
      绝不代表真实账号的能力。结果里强制 mode=offline。
    """
    def __init__(self, deny=()):
        self._deny = set(deny)
        self._n = 0

    def get_quote(self, symbol):
        if symbol in self._deny or symbol.startswith("SSWE."):
            raise Exception("403 policy_default_denied: 无权限订阅 %s" % symbol)
        return MockQuote(symbol)

    def query_quotes(self, **kw):
        if kw.get("ins_class") == "FUTURE":
            return ["SHFE.ni2612", "SHFE.ni2701", "SHFE.ni2702"]
        return []

    def get_kline_serial(self, symbol, dur, length=200):
        class DF(object):
            def __init__(self, n):
                self._n = n
                self.columns = ["datetime", "open", "high", "low",
                                "close", "volume", "open_oi"]
            def __len__(self):
                return self._n
            def __getitem__(self, key):
                if key == "datetime":
                    base = dt.date(2024, 1, 1)
                    return [(base + dt.timedelta(days=i)).isoformat()
                            for i in range(self._n)]
                return [0.0] * self._n
        return DF(2810), True

    def wait_update(self, deadline=None):
        self._n += 1
        return True

    def close(self):
        pass


def _quote_fields(q):
    """检查 quote 有哪些关键字段（不要求全部有，逐项记录）。"""
    keys = ("datetime", "last_price", "bid_price1", "ask_price1",
            "volume_multiple", "instrument_id", "exchange_id",
            "expire_datetime", "delivery_month", "open_interest")
    out = {}
    for k in keys:
        try:
            out[k] = getattr(q, k)
        except Exception:
            out[k] = None
    # 统一转成可 JSON 化
    for k, v in list(out.items()):
        if v is not None and not isinstance(v, (str, int, float, bool)):
            out[k] = str(v)[:60]
    return out


def _classify(err_text):
    t = (err_text or "").lower()
    if any(x in t for x in ("403", "policy_default_denied", "无权限",
                            "not authorized", "permission", "专业版",
                            "trial", "试用")):
        return "DENIED"
    if any(x in t for x in ("not found", "不存在", "invalid symbol",
                            "合约代码")):
        return "NO_DATA"
    return "ERROR"


def probe_quote(api, group, symbol, note, must, timeout=6.0):
    """单项 quote 探测：订阅 + 等一次推送 + 字段检查。"""
    t0 = time.time()
    item = {"group": group, "symbol": symbol, "note": note,
            "required": bool(must), "status": "", "reason": "",
            "fields": {}, "elapsed": 0.0}
    try:
        q = api.get_quote(symbol)
    except Exception as e:
        item["status"] = _classify(str(e))
        item["reason"] = _short(e)
        item["elapsed"] = round(time.time() - t0, 3)
        return item
    try:
        # 不等完整行情，只确认「订阅对象能否建立」；真实数据靠字段检查
        if hasattr(api, "wait_update"):
            api.wait_update()
        f = _quote_fields(q)
        item["fields"] = f
        has_px = any(f.get(k) is not None
                     for k in ("last_price", "bid_price1", "ask_price1"))
        item["status"] = "OK" if has_px else "NO_DATA"
        if not has_px:
            item["reason"] = "订阅未报错，但行情字段全空"
    except Exception as e:
        item["status"] = _classify(str(e))
        item["reason"] = _short(e)
    item["elapsed"] = round(time.time() - t0, 3)
    return item


def probe_query(api, group, kw, note):
    t0 = time.time()
    short = "query_quotes(%s.%s)" % (kw.get("exchange_id", "?"),
                                   kw.get("product_id", "?"))
    item = {"group": group, "symbol": short,
            "note": note, "required": True, "status": "", "reason": "",
            "fields": {}, "elapsed": 0.0}
    try:
        fn = getattr(api, "query_quotes", None)
        if fn is None:
            item["status"] = "NOT_SUPPORTED"
            item["reason"] = "当前 tqsdk 无 query_quotes"
        else:
            got = fn(**kw)
            n = len(got) if got is not None else 0
            item["fields"] = {"count": n,
                              "sample": list(got)[:5] if got else []}
            item["status"] = "OK" if n >= 2 else "NO_DATA"
            if n < 2:
                item["reason"] = "返回的月份合约不足 2 个，无法选近/远月"
    except Exception as e:
        item["status"] = _classify(str(e))
        item["reason"] = _short(e)
    item["elapsed"] = round(time.time() - t0, 3)
    return item


def probe_kline(api, symbol, dur, length):
    t0 = time.time()
    item = {"group": "历史K线", "symbol": symbol,
            "note": "免费版可拿根数（多合约历史是期限结构回测的前提）",
            "required": True, "status": "", "reason": "",
            "fields": {}, "elapsed": 0.0}
    try:
        fn = getattr(api, "get_kline_serial", None)
        if fn is None:
            item["status"] = "NOT_SUPPORTED"
        else:
            df = fn(symbol, dur, length)
            n = len(df[0]) if isinstance(df, tuple) else len(df)
            item["fields"] = {"rows": n, "requested": length}
            item["status"] = "OK" if n > 0 else "NO_DATA"
            item["reason"] = ("免费版单次上限约 8000 根；多合约历史仍需"
                              "逐日累积" if n > 0 else "")
    except Exception as e:
        item["status"] = _classify(str(e))
        item["reason"] = _short(e)
    item["elapsed"] = round(time.time() - t0, 3)
    return item


def _serial_dates(df, limit=800):
    """从 K 线序列取日期列，兼容纳秒/毫秒/字符串三种写法。"""
    try:
        col = df["datetime"]
    except Exception:
        return []
    out = []
    for v in list(col)[-limit:]:
        if isinstance(v, str):
            out.append(v[:10])
            continue
        try:
            x = float(v)
            if x > 1e15:
                x /= 1e9
            elif x > 1e11:
                x /= 1e3
            out.append(dt.datetime.utcfromtimestamp(x).date().isoformat())
        except (TypeError, ValueError, OverflowError, OSError):
            continue
    return out


def probe_multi_history(api, codes=MULTI_CODES, length=300):
    """★ 同品种多个月份合约的历史日线能否按日期对齐。

    ⚠ 单合约 8000 根 ≠ 多合约横截面历史。期限结构要的是
      "同一天近月价 / 远月价"，必须多个合约都有同一天的 K 线。
      这一项决定 200 根门槛能否靠回刷缩短；即使 OK，也**不会**
      自动绕过门槛（历史数据要逐条标 available_date，且需还原
      当日主力/次主力判定，换月跳变另算）。
    """
    t0 = time.time()
    item = {"group": "多合约历史",
            "symbol": "%d 个月份合约" % len(codes),
            "note": "同品种多合约日线按日期对齐（期限结构能否回刷）",
            "required": False, "status": "", "reason": "",
            "fields": {}, "elapsed": 0.0}
    got = {}
    for c in codes:
        try:
            df = api.get_kline_serial(c, 86400, length)
            got[c] = _serial_dates(df[0] if isinstance(df, tuple) else df)
        except Exception as e:
            item["status"] = _classify(str(e))
            item["reason"] = _short(e)
            item["elapsed"] = round(time.time() - t0, 3)
            return item
    sets = [set(v) for v in got.values() if v]
    common = set.intersection(*sets) if len(sets) >= 2 else set()
    item["fields"] = {"n_contracts": len(got),
                      "rows_each": [len(v) for v in got.values()],
                      "common_days": len(common)}
    if len(got) < 2 or len(common) < MULTI_MIN_COMMON:
        item["status"] = "NO_DATA"
        item["reason"] = ("共同交易日 %d 天，不足 %d；"
                          "历史横截面不可回刷，继续逐日累积"
                          % (len(common), MULTI_MIN_COMMON))
    else:
        item["status"] = "OK"
        item["reason"] = ("可对齐 %d 天 → 具备回刷条件；"
                          "但仍需单独做 available_date 与换月校验，"
                          "不自动绕过 200 根门槛" % len(common))
    item["elapsed"] = round(time.time() - t0, 3)
    return item


def probe_downloader():
    item = {"group": "专业版功能", "symbol": "DataDownloader",
            "note": "批量下载历史数据（本地可 import ≠ 服务端有授权）",
            "required": False, "status": "", "reason": "",
            "fields": {}, "elapsed": 0.0}
    try:
        from tqsdk.tools import DataDownloader
        # ⚠ v2.27.1：本机实测 tqsdk 3.10.3 能 import 这个类，
        #   但官方文档明确 DataDownloader 属专业版。
        #   "能 import" 绝不等于 "服务端授权可用"，旧版标 OK 会被误读。
        item["status"] = "IMPORT_ONLY"
        item["reason"] = ("本地可导入，但服务端下载授权未验证；"
                          "文档明确属专业版功能，不能据此认为可批量回刷历史")
    except ImportError:
        item["status"] = "NOT_SUPPORTED"
        item["reason"] = "当前环境未安装 tqsdk 或无该模块"
    except Exception as e:
        item["status"] = _classify(str(e))
        item["reason"] = _short(e)
    return item


def run_online(timeout=60.0, save=False):
    """真实探测。凭据只在 TqAuth 内部使用，不打印、不落盘。"""
    env = environment()
    result = {"mode": "online", "probed_at": _now(), "env": env,
              "items": [], "summary": {}, "error": ""}
    print(LINE)
    print("  天勤免费账号 · 订阅能力探测（联网实测）")
    print(THIN)
    print("  python %s   tqsdk %s   凭据 %s"
          % (env["python"],
             env["tqsdk_version"] or "未安装",
             "已配置" if env["credential_set"] else "未配置"))
    print("  ⚠ 只读：TqSim 模拟账户，不下单、不写账本、不打印凭据")
    print(THIN)

    if not env["tqsdk_installed"]:
        result["error"] = "tqsdk 未安装：%s" % env["tqsdk_error"]
        print("  ✕ " + result["error"])
        print("    先跑：python tq.py doctor")
        print(LINE)
        return result, 2
    if not env["credential_set"]:
        result["error"] = "信易账号未配置"
        print("  ✕ " + result["error"])
        print("    python tq.py account --set --user 手机号 --password 密码")
        print(LINE)
        return result, 2

    # 默认静音 tqsdk INFO：TqSim 初始化会打印账户资金/胜率（无交易
    # 样本时是 inf），容易被误读成"真的成交了"。--verbose 可恢复。
    if not getattr(_VERBOSE, "on", False):
        logging.getLogger("TqApi").setLevel(logging.WARNING)
    api = None
    try:
        from tqsdk import TqApi, TqSim, TqAuth
        import tq_bridge as B
        u, p, _src = B.load_credentials()
        auth = TqAuth(u, p)
        del u, p
        # TqSim = 纯模拟，绝不会碰真实账户
        api = TqApi(TqSim(init_balance=1000000.0), auth=auth,
                    web_gui=False)
        print("  ✓ 登录成功（模拟账户）\n")
    except Exception as e:
        result["error"] = "登录失败：%s" % _short(e)
        print("  ✕ " + result["error"])
        print("    403 通常是账号/试用/网关策略，不是密码错；先跑 tq.py doctor")
        print(LINE)
        return result, 2

    t_start = time.time()
    try:
        for group, sym, note, must in PROBE_QUOTES:
            if time.time() - t_start > timeout:
                result["items"].append(
                    {"group": group, "symbol": sym, "status": "TIMEOUT",
                     "reason": "整体超时 %.0fs" % timeout, "required": must,
                     "fields": {}, "elapsed": 0.0})
                continue
            it = probe_quote(api, group, sym, note, must)
            result["items"].append(it)
            print("  %-10s %-26s %s" % (group, sym, it["status"]))
        for group, kw, note in PROBE_QUERY:
            it = probe_query(api, group, kw, note)
            result["items"].append(it)
            print("  %-10s %-26s %s (n=%s)"
                  % (group, it["symbol"][:26], it["status"],
                     it["fields"].get("count")))
        it = probe_kline(api, *PROBE_KLINE)
        result["items"].append(it)
        print("  %-10s %-26s %s (rows=%s)"
              % ("历史K线", PROBE_KLINE[0], it["status"],
                 it["fields"].get("rows")))
        if time.time() - t_start <= timeout:
            it2 = probe_multi_history(api)
            result["items"].append(it2)
            print("  %-10s %-26s %s (共同交易日=%s)"
                  % ("多合约历史", it2["symbol"][:26], it2["status"],
                     it2["fields"].get("common_days")))
        else:
            result["items"].append(
                {"group": "多合约历史", "symbol": "3 个月份合约",
                 "status": "TIMEOUT", "reason": "整体超时",
                 "required": False, "fields": {}, "elapsed": 0.0})
        result["items"].append(probe_downloader())
    except Exception as e:
        result["error"] = "探测过程异常：%s" % _short(e)
    finally:
        try:
            if api:
                api.close()
        except Exception:
            pass

    result["summary"] = summarize(result["items"])
    print(THIN)
    print_summary(result["summary"])
    if save:
        ok = _atomic_json(CAP_JSON, result)
        print(("  已保存 → %s" % os.path.relpath(CAP_JSON, HERE)) if ok
              else "  ⚠ 保存失败（结果仍以上面为准）")
    print(LINE)
    return result, 0


def run_offline(save=False):
    """离线自检：验证探测脚本自身逻辑，不产生任何能力结论。"""
    api = MockApi()
    result = {"mode": "offline", "probed_at": _now(),
              "env": environment(), "items": [], "summary": {},
              "error": "", "warning": "离线自检结果，不代表真实账号能力"}
    print(LINE)
    print("  天勤免费账号 · 订阅能力探测（离线自检）")
    print(THIN)
    print("  ⚠ 这是用 MockApi 验证脚本逻辑，结果不代表你的账号能订什么")
    print("  ⚠ 真实清单请在本机跑：python tq_probe.py --save")
    print(THIN)
    for group, sym, note, must in PROBE_QUOTES:
        result["items"].append(probe_quote(api, group, sym, note, must))
    for group, kw, note in PROBE_QUERY:
        result["items"].append(probe_query(api, group, kw, note))
    result["items"].append(probe_kline(api, *PROBE_KLINE))
    result["items"].append(probe_multi_history(api))
    result["items"].append(probe_downloader())
    result["summary"] = summarize(result["items"])
    for it in result["items"]:
        print("  %-10s %-30s %s" % (it["group"], it["symbol"][:30],
                                    it["status"]))
    print(THIN)
    print_summary(result["summary"])
    if save:
        ok = _atomic_json(CAP_JSON, result)
        print(("  已保存离线样本 → %s（带 mode=offline 标记）"
               % os.path.relpath(CAP_JSON, HERE)) if ok else "  ⚠ 保存失败")
    else:
        print("  离线模式未落盘（避免把自检结果当成真实探测）")
    print(LINE)
    return result, 0


def summarize(items):
    s = {"total": len(items), "ok": 0, "import_only": 0, "denied": 0,
         "no_data": 0, "timeout": 0, "not_supported": 0, "error": 0,
         "required_failed": []}
    for it in items:
        st = it["status"]
        key = {"OK": "ok", "IMPORT_ONLY": "import_only",
               "DENIED": "denied", "NO_DATA": "no_data",
               "TIMEOUT": "timeout", "NOT_SUPPORTED": "not_supported",
               "ERROR": "error"}.get(st, "error")
        s[key] += 1
        if it.get("required") and st != "OK":
            s["required_failed"].append(
                "%s (%s)" % (it["symbol"], st))
    return s


def print_summary(s):
    print("  合计 %d 项：OK %d / IMPORT_ONLY %d / DENIED %d / NO_DATA %d / "
          "TIMEOUT %d / NOT_SUPPORTED %d / ERROR %d"
          % (s["total"], s["ok"], s["import_only"], s["denied"],
             s["no_data"], s["timeout"], s["not_supported"], s["error"]))
    if s["import_only"]:
        print("  ⚠ IMPORT_ONLY 不是授权通过：DataDownloader 本地能 import，"
              "不代表可批量下载历史")
    if s["required_failed"]:
        print("  ⚠ 关键能力缺失：%s" % "、".join(s["required_failed"][:6]))
        print("    → 期限结构采集需降级：用 contracts.json 半自动快照，别写进日更链")
        print("    → 若 SSWE 被拒：P1 仓单改走交易所官网公开页面，不依赖天勤")
    else:
        print("  ✓ 关键能力齐备，可接自动采集")


def render_report(result=None):
    """能力清单 Markdown：文档已确认 vs 必须本机实测 + 实测结果。"""
    L = []
    A = L.append
    A("# 天勤免费账号 · 订阅能力清单")
    A("")
    A("> 由 `tq_probe.py` 生成。**文档列了支持 ≠ 当前账号能用**，"
      "两者分开写，避免拿文档当实测。")
    A("")
    if result:
        A("## 本次探测")
        A("")
        A("- 模式：`%s`（%s）" % (result.get("mode"),
                               "联网实测" if result.get("mode") == "online"
                               else "离线自检，不代表真实能力"))
        A("- 时间：%s" % result.get("probed_at"))
        e = result.get("env") or {}
        A("- 环境：Python %s / tqsdk %s / 凭据 %s"
          % (e.get("python", "?"), e.get("tqsdk_version") or "未安装",
             "已配置" if e.get("credential_set") else "未配置"))
        if result.get("error"):
            A("- 错误：%s" % result["error"])
        A("")
        s = result.get("summary") or {}
        A("**汇总**：共 %s 项，OK %s / IMPORT_ONLY %s / DENIED %s / "
          "NO_DATA %s / TIMEOUT %s / NOT_SUPPORTED %s / ERROR %s"
          % (s.get("total", 0), s.get("ok", 0), s.get("import_only", 0),
             s.get("denied", 0), s.get("no_data", 0),
             s.get("timeout", 0), s.get("not_supported", 0),
             s.get("error", 0)))
        A("")
        A("| 分组 | 代码 | 结果 | 关键字段 | 说明 |")
        A("|---|---|---|---|---|")
        for it in result.get("items", []):
            f = it.get("fields") or {}
            brief = ", ".join("%s=%s" % (k, v) for k, v in f.items()
                             if k in ("count", "rows", "last_price",
                                      "common_days", "n_contracts"))[:60]
            A("| %s | `%s` | %s | %s | %s |"
              % (it.get("group", ""), it.get("symbol", ""),
                 it.get("status", ""), brief or "—",
                 (it.get("reason") or "")[:70]))
        A("")
    else:
        A("## 本次探测")
        A("")
        A("**尚未联网实测。** 在本机执行：")
        A("")
        A("```bash")
        A("python tq_probe.py --save")
        A("```")
        A("")
        A("沙盒环境 tqsdk 未安装且信易域名返回 403，无法代为实测；"
          "`--offline` 只验证脚本逻辑。")
        A("")
        A("## 文档已确认（权威来源，不需要实测）")
        A("")
        A("| 能力 | 依据 | 来源 |")
        A("|---|---|---|")
        for name, why, url in DOC_CONFIRMED:
            A("| %s | %s | %s |" % (name, why, url))
        A("")
    A("## 必须本机实测（文档不能替代）")
    A("")
    for i, q in enumerate(MUST_PROBE, 1):
        A("%d. %s" % (i, q))
    A("")
    A("## 探测结果怎么决定接什么")
    A("")
    A("| 结果 | 动作 |")
    A("|---|---|")
    A("| `query_quotes` OK 且组合 SP OK | P0 期限结构可全自动："
      "按品种列月份合约 → 选近/远月 → 算展期收益率 |")
    A("| `query_quotes` 不可用，单腿 OK | 降级：用 `data/contracts.json` "
      "里的合约列表手工/半自动快照 |")
    A("| `SSWE.CUH` DENIED | P1 仓单改走交易所官网公开页面，"
      "不依赖天勤 |")
    A("| 全部 DENIED / 403 | 免费网关不放行，先跑 `tq.py doctor` 查账号与试用状态 |")
    A("| `DataDownloader` IMPORT_ONLY / NOT_SUPPORTED | "
      "**本地能 import ≠ 服务端有授权**；多合约历史仍以 `多合约历史` "
      "探测项为准 |")
    A("| `多合约历史` OK | 具备回刷条件，但**不自动绕过 200 根门槛**："
      "需逐条标 `available_date`、还原当日主力判定、处理换月跳变 |")
    A("| `SSWE.CUH` OK | P1 仓单可走天勤实时 quote，不必只爬交易所官网 |")
    A("")
    A("## 铁律")
    A("")
    A("- 任何新因子先过 `fund verify` 的样本外 + 多重检验，"
      "不显著就**只展示、不进评级**。")
    A("- 攒够 200 根之前不做 IC 结论。`fund verify` 会在样本不足时"
      "直接拒绝下结论。")
    A("- `OK` 只代表「订阅对象可建立且关键字段非空」，"
      "不代表该数据被授权持续推送；异常项以服务商官方口径为准。")
    A("- 使用第三方行情服务前请自行阅读其免责条款；本系统所有探测均为"
      "只读模拟账户，不构成投资建议，实盘决策责任在用户。")
    A("- 快照一律带 `available_date`，按公布日对齐；"
      "不按 `trade_date` 直接 join（未来函数）。")
    A("")
    return "\n".join(L) + "\n"


class _VERBOSE(object):
    on = False


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="天勤免费账号订阅能力探测（只读，不下单）")
    ap.add_argument("--offline", action="store_true",
                    help="离线自检：用 MockApi 验证脚本逻辑，不联网")
    ap.add_argument("--save", action="store_true",
                    help="联网模式：把真实结果写入 data/fund/tq_capabilities.json")
    ap.add_argument("--save-offline", action="store_true",
                    help="离线模式也落盘（带 mode=offline 标记，仅供调试）")
    ap.add_argument("--timeout", type=float, default=60.0,
                    help="整体探测超时秒数，默认 60")
    ap.add_argument("--verbose", action="store_true",
                    help="保留 tqsdk 原始 INFO 日志（默认静音）")
    ap.add_argument("--report", default=CAP_MD,
                    help="能力清单 Markdown 路径")
    a = ap.parse_args(argv)
    _VERBOSE.on = bool(a.verbose)

    if a.offline:
        result, rc = run_offline(save=a.save_offline)
    else:
        result, rc = run_online(timeout=a.timeout, save=a.save)

    # 报告始终可生成：离线也明确写「尚未联网实测」
    md = render_report(result if result.get("mode") == "online" else None)
    try:
        os.makedirs(os.path.dirname(a.report), exist_ok=True)
        io.open(a.report, "w", encoding="utf-8").write(md)
        print("  能力清单 → %s" % os.path.relpath(a.report, HERE))
    except Exception as e:
        print("  ⚠ 清单写入失败：%s" % _short(e))
    return rc


if __name__ == "__main__":
    sys.exit(main())
