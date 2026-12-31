#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_probe_fund_sources.py — 信息源探测脚本的只读/限时/分级守门"""
import io
import os
import sys

OK, FAIL = [], []


def ck(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print("  %s %s%s" % ("PASS" if cond else "FAIL", name,
                         ("  <- " + str(extra)) if (extra and not cond) else ""))


def main():
    root = os.path.dirname(os.path.abspath(__file__))
    s = io.open(os.path.join(root, "probe_fund_sources.py"),
                encoding="utf-8").read()
    print("=" * 72)
    print("  信息源探测 · 守门断言组")
    print("-" * 72)

    print("[1] 只读与不污染现有序列")
    ck("不写 term/hist 目录",
       'os.path.join(F.FUND_DIR, "term"' not in s and
       'os.path.join(F.FUND_DIR, "hist"' not in s)
    ck("仅两个新输出文件名",
       'probe_sources.json' in s and 'probe_sources_report.md' in s)
    ck("只写 data/fund 下探测文件", 'OUT_JSON' in s and 'OUT_MD' in s)
    ck("不下单", "insert_order" not in s and "TqAccount" not in s)
    ck("不打印凭据值", 'auth_source' in s and '"auth": p' not in s)
    ck("凭据缺失时早退、不构造 TqApi",
       "不构造 TqApi，避免 asyncio 警告" in s)
    ck("不 import ni / 不调命令入口", "import ni\n" not in s)

    print("[2] 所有等待与网络有限时")
    ck("官网探测传 timeout 与 trade_date",
       "F.probe_receipt(s, trade_date=d.strftime" in s and
       "timeout=timeout)" in s)
    ck("排名页 fetch 传 timeout", "F.fetch(url, timeout=timeout)" in s)
    ck("wait_update 必带 deadline", "api.wait_update(deadline=_deadline(sec))" in s)
    ck("TypeError 兜底不掉进无参等待", "except TypeError:\n        return None" in s)
    ck("无裸 api.wait_update()", "api.wait_update()" not in s)
    ck("整体命令有 --timeout", 'ap.add_argument("--timeout"' in s)
    ck("屏幕写明 Ctrl+C 时未写盘", "此刻还没写盘" in s)

    print("[3] 与系统同源（不另造解析器）")
    ck("复用 fundamentals.probe_receipt", "F.probe_receipt(" in s)
    ck("复用 fundamentals.fetch", "F.fetch(" in s)
    ck("复用 RECEIPT_SOURCES", "F.RECEIPT_SOURCES" in s)
    ck("复用 available_date 守门", "F.available_date(" in s)
    ck("解析器样例走真实 parser 函数", "parser(SAMPLES.get(k, \"\"))" in s)

    print("[4] 分级与离线自检不被当实测")
    ck("九级分类常量（含 QUOTE_ONLY / NONTRADING_NO_DATA）",
       'STATUS_ORDER = ("OK", "QUOTE_ONLY", "NONTRADING_NO_DATA",' in s and
       '"MANUAL_INPUT", "NOT_SUPPORTED", "ERROR")' in s)
    ck("MANUAL_INPUT 用于基差", '"status": "MANUAL_INPUT"' in s)
    ck("基差刻意不自动爬第三方站点", "本项刻意不自动爬第三方站点" in s)
    ck("离线自检 --save 被忽略", "忽略 --save：自检结果刻意不落盘" in s)
    ck("离线态不做能力判定", "离线自检态：未做联网能力判定" in s)
    ck("tqsdk 缺失标 NOT_SUPPORTED 而非 OK",
       '"status": "NOT_SUPPORTED"' in s and "沙盒无 tqsdk" in s)
    ck("报告写明结论可能失效",
       "交易所改版" in s and "以官方最新口径为准" in s)

    print("[5] 先验后接铁律写进判定")
    ck("不显著只展示", "不显著只展示、不进评级" in s)
    ck("technicals.py 保持不动", "technicals.py 保持不动" in s)
    ck("样本外 + 多重检验", "样本外 + Bonferroni 多重检验" in s)
    ck("不硬写跑出 0 条的日更", "不硬写一个跑出来 0 条的日更" in s)

    print("[6] TradingTime 序列化守门（复现本轮报错）")
    import json
    import types
    sys.path.insert(0, root)
    # 断言组自包含：本组只用常量与纯函数，不需要真实的 fundamentals 实现。
    # 注入空壳模块，避免在干净目录/无项目文件的环境里 ImportError。
    if "fundamentals" not in sys.modules:
        try:
            import fundamentals  # noqa: F401
        except ImportError:
            _m = types.ModuleType("fundamentals")
            _m.FUND_DIR = os.path.join(root, "data", "fund")
            _m.RECEIPT_SOURCES = {k: ("", lambda text, _k=k: [])
                                  for k in ("shfe", "czce", "dce", "cffex")}
            sys.modules["fundamentals"] = _m
    import probe_fund_sources as P

    class TradingTime:
        def __str__(self):
            return "day 09:00-10:15, night 21:00-01:00"

    fake = {"SSWE.CUH": {"trading_time": TradingTime(),
                         "last_price": 115470.0,
                         "ask_price1": 115480.0,
                         "instrument_id": "SSWE.CUH",
                         "nested": {"x": TradingTime()}},
            "SSWE.NIH": {"warehouse_stocks": 1234.0,
                         "trading_time": TradingTime()}}
    norm = {k: {kk: P._jsonable(vv) for kk, vv in d.items()}
            for k, d in fake.items()}
    try:
        txt = json.dumps(norm, ensure_ascii=False, default=P._fallback)
        ck("自定义对象不再炸 json.dumps", True)
    except Exception as e:
        ck("自定义对象不再炸 json.dumps", False, e)
    ck("TradingTime 转成带类型名的可读字符串",
       "TradingTime(day 09:00" in norm["SSWE.CUH"]["trading_time"],
       norm["SSWE.CUH"]["trading_time"])
    ck("标量值逐字保留", norm["SSWE.CUH"]["last_price"] == 115470.0)
    ck("嵌套字典也归一化",
       "TradingTime(" in norm["SSWE.CUH"]["nested"]["x"])
    # 未归一化时也会崩（反向确认这是真修复，不是碰巧）
    try:
        json.dumps(fake)
        ck("反向复现：原始对象确实不可序列化", False, "竟然没崩")
    except TypeError:
        ck("反向复现：原始对象确实不可序列化", True)
    ck("dumps 兜底 default=_fallback 存在", "default=_fallback" in s)

    print("[7] 仓单量字段判定（不拿价格冒充仓单）")
    ck("仓单关键词表含 warehouse_stocks/receipt/inventory/仓单",
       all(k in P.WAREHOUSE_KEYS for k in
           ("warehouse_stocks", "receipt", "inventory", "仓单")))
    ck("价格关键词表含 price/amount/volume",
       all(k in P.PRICE_KEYS for k in ("price", "amount", "volume")))
    ck("脚本输出仓单量字段", "仓单量字段：" in s)
    ck("脚本给出 c_verdict 判定", '"c_verdict":' in s)
    ck("无仓单字段时明确 P1 不成立",
       "P1 自动采集不成立" in s and
       "stock_dividend_ratio 冒充仓单" in s)
    ck("verdict 区分订阅成功与仓单字段存在",
       '"tq_sswe_has_warehouse": tq_warehouse' in s)
    ck("报告含 SSWE 字段判定章节", "## 天勤 SSWE 字段判定" in s)

    print("[8] 日志静音与落盘诊断")
    ck("复用系统 F._quiet_tqsdk", s.count("F._quiet_tqsdk()") >= 3)
    ck("构造前/后/close 前各压一次", s.count("F._quiet_tqsdk()") == 3)
    ck("落盘失败给明确诊断而非静默", "⚠ 落盘失败" in s)
    ck("落盘失败时说明屏幕结论仍有效", "屏幕结论仍然有效" in s)

    print("[9] stock_dividend_ratio 假阳性（复现本轮实测）")
    # 用户实测：73 字段里唯一命中「仓单关键词」的是 stock_dividend_ratio
    real73 = ["amount", "ask_price1", "ask_price2", "ask_price3",
              "ask_price4", "ask_price5", "ask_volume1", "ask_volume2",
              "ask_volume3", "ask_volume4", "ask_volume5", "bid_price1",
              "bid_price2", "bid_price3", "stock_dividend_ratio",
              "last_price", "open", "high", "low", "close", "volume",
              "open_interest", "trading_time", "instrument_id"]
    # 反向复现：旧关键词表确实会把它当仓单量
    old_keys = ("stock", "warehouse", "receipt", "wrt", "inventory",
                "cangdan", "仓单", "instore", "regvol")
    old_hit = [k for k in real73 if any(w in k.lower() for w in old_keys)]
    ck("反向复现：旧表误命中 stock_dividend_ratio",
       old_hit == ["stock_dividend_ratio"], old_hit)
    # 新表必须为空
    ck("新判定把 73 字段判为无仓单量",
       P.warehouse_fields(real73) == [], P.warehouse_fields(real73))
    ck("排除词含 dividend/ratio",
       all(k in P.WAREHOUSE_EXCLUDE for k in ("dividend", "ratio")))
    ck("新关键词表不含裸 stock", "stock" not in P.WAREHOUSE_KEYS)
    ck("股息率字段即使叫 stock_... 也被排除",
       "stock_dividend_ratio" not in P.warehouse_fields(real73))
    # 真仓单字段仍能识别
    true_keys = ["warehouse_stocks", "WRTWGHTS", "WRTCHANGE",
                 "仓单量", "receipt_volume"]
    got = P.warehouse_fields(true_keys)
    ck("真仓单字段仍被识别", len(got) >= 4, got)
    ck("含 ratio 的仓单词也被排除",
       "warehouse_ratio" not in P.warehouse_fields(["warehouse_ratio"]))

    print("[10] QUOTE_ONLY 分级与终局判定")
    ck("状态表含 QUOTE_ONLY", "QUOTE_ONLY" in P.STATUS_ORDER)
    ck("C 组用 QUOTE_ONLY 状态", '"status": st' in s and
       '"QUOTE_ONLY" if ok else "FORMAT_CHANGED"' in s)
    ck("终局判定列出三条剩余路", "【终局】" in s and
       "(3) 先回答基差口径三问" in s)
    ck("明确不能因符号名假定仓单数据",
       "不能因为符号名带 SSWE 就假定返回仓单数据" in s)
    ck("报告列出全部字段供复核", "全部 %d 个字段（可复核）" in s)
    ck("报告列出已排除的伪仓单字段", "已排除的伪仓单字段" in s)

    print("[11] 日志 filter（压 level 挡不住 tqsdk 重配）")
    ck("_install_log_filter 存在", "def _install_log_filter():" in s)
    ck("filter 只放行 WARNING+", "rec.levelno >= logging.WARNING" in s)
    ck("filter 挂在 handler 上", "h.addFilter(_OnlyWarn())" in s)
    ck("构造前/后/close 前各装一次", s.count("_install_log_filter()") >= 4)
    ck("保留 F._quiet_tqsdk 兼容", s.count("F._quiet_tqsdk()") >= 3)
    # 实跑：INFO 被吞、WARNING 保留
    import logging as _lg
    _lgroot = _lg.getLogger()
    orig = list(_lgroot.handlers)
    try:
        for h in orig:
            _lgroot.removeHandler(h)
        buf = io.StringIO()
        h = _lg.StreamHandler(buf)
        h.setLevel(_lg.DEBUG)
        _lgroot.addHandler(h)
        P._install_log_filter()
        _lgroot.info("通知 : 与 wss://... 网络连接已建立")
        _lgroot.info("模拟交易账户资金, 账户: TQSIM")
        _lgroot.warning("真实告警")
        h.flush()
        txt = buf.getvalue()
        ck("INFO 两条被吞", "通知" not in txt and "TQSIM" not in txt, txt)
        ck("WARNING 保留", "真实告警" in txt)
    finally:
        for h in list(_lgroot.handlers):
            _lgroot.removeHandler(h)
        for h in orig:
            _lgroot.addHandler(h)

    print("[12] 探测日口径（复现周末误判）")
    import datetime as _d
    ck("last_trading_day 周六回退到周五",
       P.last_trading_day(_d.date(2026, 12, 12)) == _d.date(2026, 12, 11))
    ck("last_trading_day 周日回退到周五",
       P.last_trading_day(_d.date(2026, 12, 13)) == _d.date(2026, 12, 11))
    ck("last_trading_day 周五不动",
       P.last_trading_day(_d.date(2026, 12, 11)) == _d.date(2026, 12, 11))
    ck("template_has_date 识别 {ymd}",
       P.template_has_date("http://x/{ymd}stock.dat") and
       not P.template_has_date("http://x/ccpm/?productid=T"))
    ck("A 组支持 --as-of 并传入 probe_receipt",
       'def probe_official(timeout, as_of=None)' in s and
       'trade_date=d.strftime("%Y-%m-%d")' in s)
    ck("B 组也用 as_of", 'def probe_rank(timeout, as_of=None)' in s)
    ck("--as-of 参数存在", 'ap.add_argument("--as-of"' in s)
    ck("屏幕回显探测日", '探测日 %s%s' in s)
    ck("JSON 记录 as_of", '"as_of": (as_of or' in s)
    ck("报告写探测日", '探测日：**%s**' in s)
    ck("0 行改判 NONTRADING_NO_DATA", 'st = "NONTRADING_NO_DATA"' in s)
    ck("明确 0 行不等于字段改版", '不等于字段改版' in s)
    ck("A 组记录 date_note", '"date_note": date_note' in s)
    ck("cffex 无日期参数时如实说明",
       'URL 不含日期，查询日由页面表单决定' in s)
    ck("终局判定纳入 nond", 'and not nond:' in s)
    ck("分级表新增 NONTRADING_NO_DATA",
       '| NONTRADING_NO_DATA |' in s)

    print("[13] 语法与离线实跑")
    import py_compile
    try:
        py_compile.compile(os.path.join(root, "probe_fund_sources.py"),
                           doraise=True)
        ck("py_compile 通过", True)
    except Exception as e:
        ck("py_compile 通过", False, e)
    st = os.stat(os.path.join(root, "probe_fund_sources.py"))
    ck("脚本非空", st.st_size > 5000, st.st_size)

    print("-" * 72)
    print("  合计 %d 项：PASS %d / FAIL %d" % (len(OK) + len(FAIL), len(OK), len(FAIL)))
    if FAIL:
        for x in FAIL:
            print("   ✕ " + x)
    print("=" * 72)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
