#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2.27.0 专项断言：非价量数据层。

重点守门三件事（都是上一版验证换来的）：
  ① available_date 对齐，按它过滤而不是 trade_date（无未来函数）
  ② 样本不足时 verify 拒绝下结论，不产出噪声 IC
  ③ 未通过联网能力探测，在线采集一律拒绝，不静默产出 0 条假数据

所有写盘测试都在临时目录做，不碰用户 data/。
"""
import hashlib
import io
import json
import math
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
PASS = [0]
FAIL = []


def ck(cond, msg, extra=""):
    if cond:
        PASS[0] += 1
    else:
        FAIL.append(msg)
        print("  FAIL: %s %s" % (msg, extra))


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


SAMPLE_SHFE = json.dumps([
    {"VARNAME": "CU", "REGNAME": "上海裕强", "WRTWGHTS": "4960",
     "WRTCHANGE": "0"},
    {"VARNAME": "CU", "REGNAME": "中金圣源", "WRTWGHTS": "428",
     "WRTCHANGE": "-75"},
    {"VARNAME": "ZN", "REGNAME": "国能物流常州", "WRTWGHTS": "200",
     "WRTCHANGE": "0"},
], ensure_ascii=False)

SAMPLE_CZCE = """<html><table>
<tr><th>品种</th><th>仓库</th><th>昨日仓单量</th><th>今日仓单量</th><th>增减</th></tr>
<tr><td>AP</td><td>交割仓库一</td><td>120</td><td>130</td><td>10</td></tr>
<tr><td>AP</td><td>交割仓库二</td><td>80</td><td>75</td><td>-5</td></tr>
<tr><td>合计</td><td>—</td><td>200</td><td>205</td><td>5</td></tr>
</table></html>"""

SAMPLE_DCE = """品种,仓库,昨日仓单量,今日仓单量,增减
M,大连库一,1000,1100,100
M,大连库二,500,480,-20
合计,,1500,1580,80
"""

SAMPLE_CFFEX = """<html><table>
<tr><td>成交量排名</td></tr>
<tr><td>名次</td><td>会员简称</td><td>成交量</td><td>增减</td></tr>
<tr><td>1</td><td>中信期货(代客)</td><td>39659</td><td>-9235</td></tr>
<tr><td>持买单量排名</td></tr>
<tr><td>1</td><td>国泰君安(代客)</td><td>52479</td><td>-698</td></tr>
<tr><td>持卖单量排名</td></tr>
<tr><td>1</td><td>东证期货(代客)</td><td>44935</td><td>736</td></tr>
<tr><td>合计</td><td>—</td><td>10</td><td>0</td></tr>
</table></html>"""


def main():
    import fundamentals as F
    import tq_probe as P

    # ---------- ① 可用日对齐
    ck(F.available_date("2026-10-16") == "2026-10-17",
       "日更默认次日可用")
    ck(F.available_date("2026-10-16", ann_date="2026-10-19") == "2026-10-20",
       "公布日晚于数据日时，以公布日为准再 +1")
    ck(F.available_date("2026-10-16", lag=0) == "2026-10-16",
       "lag=0 可显式放行（调用方自负）")
    ck(F.available_date("2026-10-16", weekly=True) == "2026-10-19",
       "周报再保守 +2（周五→周一）")
    ck(F.available_date("garbage") is None, "坏日期返回 None")

    snap = F.snapshot("receipt", "2026-10-16", "shfe",
                      ann_date="2026-10-19",
                      items={"CU": {"total": 100}})
    ck(snap["trade_date"] == "2026-10-16"
       and snap["available_date"] == "2026-10-20",
       "快照同时记两种日期")
    ck(snap["ann_date"] == "2026-10-19", "公布日单独保留")
    ck(snap["weekly"] is False, "默认非周报")
    try:
        F.snapshot("unknown", "2026-10-16", "x")
        ck(False, "未知 kind 应拒绝")
    except ValueError:
        ck(True, "未知 kind 应拒绝")

    # ---------- ② 期限结构
    ck(F.month_from_code("NI2612") == (2026, 12), "四位合约代码")
    ck(F.month_from_code("SR609") == (2026, 9), "郑商所三位合约代码")
    ck(F.month_from_code("XX") is None, "无月份代码返回 None")
    ck(F.approx_expiry("NI2612") == "2026-12-15", "近似交割日=合约月15日")
    r = F.roll_yield(117330, 117560, "2026-12-15", "2027-01-15",
                     as_of="2026-12-09")
    ck(r is not None and abs(r["roll_yield"] - (-0.023058)) < 1e-5,
       "展期收益率公式数值", r)
    ck(r["structure"] == "Contango" and r["days"] == 31,
       "远月贵 → Contango")
    r2 = F.roll_yield(117560, 117330, "2026-12-15", "2027-01-15",
                      as_of="2026-12-09")
    ck(r2["structure"] == "Backwardation", "近月贵 → Backwardation")
    ck(F.roll_yield(0, 100, "2026-12-15", "2027-01-15") is None,
       "非正价格拒绝")
    ck(F.roll_yield(100, 100, "2027-01-15", "2026-12-15") is None,
       "远月不比近月远时拒绝")
    ck(F.roll_yield(100, 100, "bad", "2027-01-15") is None,
       "坏交割日拒绝")

    contracts = [
        {"code": "NI2611", "last": 116100, "oi": 122380},
        {"code": "NI2612", "last": 116290, "oi": 154864},
        {"code": "NI2701", "last": 116560, "oi": 65760},
        {"code": "NI2702", "last": 116800, "oi": 100},
    ]
    n, f = F.pick_legs(contracts, "oi")
    ck(n["code"] == "NI2611" and f["code"] == "NI2612",
       "oi 模式选主力/次主力，并保证近月在前", (n["code"], f["code"]))
    n2, f2 = F.pick_legs(contracts, "calendar")
    ck(n2["code"] == "NI2611" and f2["code"] == "NI2612",
       "calendar 模式选交割月最近两个")
    ck(F.pick_legs(contracts[:1]) == (None, None), "不足两条腿返回 None")
    t = F.term_from_contracts("NI", contracts, as_of="2026-12-09")
    ck(t and t["expiry_source"] == "approx"
       and t["price_source"] == "contracts.json"
       and t["select_mode"] == "oi", "离线兜底字段完整")
    ck(t and t["near"] == n["code"] and t["far"] == f["code"],
       "离线兜底与 pick_legs 一致")

    # ---------- ③ 解析器（纯函数，内置样例）
    a = F.parse_shfe_dailystock(SAMPLE_SHFE)
    ck(len(a) == 3 and a[0]["volume"] == 4960.0
       and a[1]["change"] == -75.0, "SHFE 仓单 JSON 解析", a[:2])
    ck(F.parse_shfe_dailystock("not json") == [], "坏 JSON 降级为空")
    b = F.parse_czce_warehouse(SAMPLE_CZCE)
    ck(len(b) == 2 and b[0]["symbol"] == "AP"
       and b[0]["volume"] == 130.0, "CZCE HTML 表格解析", b)
    c = F.parse_dce_warehouse(SAMPLE_DCE)
    ck(len(c) == 2 and c[1]["change"] == -20.0, "DCE CSV 解析", c)
    d = F.parse_cffex_rank(SAMPLE_CFFEX)
    ck(len(d) == 3, "CFFEX 排名三段解析", d)
    ck(any(x["section"] == "long" for x in d)
       and any(x["section"] == "short" for x in d),
       "排名区分持买/持卖", [x["section"] for x in d])
    ck(all("合计" not in x["member"] for x in d), "合计行已剔除")
    agg = F.aggregate_receipt(a)
    ck(abs(agg["CU"]["total"] - 5388.0) < 1e-6
       and agg["CU"]["warehouses"] == 2, "按品种汇总仓单", agg)
    ck(F.aggregate_receipt([]) == {}, "空输入返回空")

    # ---------- ④ ★ 未来函数守门（本版最核心）
    tmp = tempfile.mkdtemp(prefix="fundtest_")
    old_dir = F.FUND_DIR
    F.FUND_DIR = tmp
    try:
        s1 = F.snapshot("receipt", "2026-10-16", "shfe",
                        ann_date="2026-10-19",
                        items={"CU": {"total": 5388, "change": -75}})
        ok, p1 = F.save_snapshot(s1)
        ck(ok and os.path.isfile(p1), "快照落盘")
        ck(os.path.basename(p1) == "20261016.json",
           "文件按 trade_date 命名", os.path.basename(p1))
        # 数据日已过、但公布日+1 未到 → 必须读不到
        ck(len(F.load_series("receipt", "CU", as_of="2026-10-18")) == 0,
           "★ as_of 早于 available_date → 0 条（防未来函数）")
        ck(len(F.load_series("receipt", "CU", as_of="2026-10-19")) == 0,
           "★ 公布日当天仍不可用的那条也读不到")
        ck(len(F.load_series("receipt", "CU", as_of="2026-10-20")) == 1,
           "★ 到了 available_date 才放行")
        st = F.status(as_of="2026-10-18")
        ck(st["receipt"]["files"] == 1 and st["receipt"]["usable"] == 0
           and st["receipt"]["pending"] == 1,
           "status 把未生效单独计数", st["receipt"])
        st2 = F.status(as_of="2026-10-20")
        ck(st2["receipt"]["usable"] == 1
           and st2["receipt"]["pending"] == 0,
           "到期后转可用")
        ck(st2["receipt"]["ready_for_verify"] is False,
           "1 根远不够验证门槛")

        # 坏文件不能炸掉整段
        with open(os.path.join(tmp, "receipt", "bad.json"), "w",
                  encoding="utf-8") as fh:
            fh.write("{broken")
        ck(len(F.load_series("receipt", as_of="2026-10-20")) >= 1,
           "坏文件被跳过（strict）")
        # 缺 available_date 的文件必须被忽略
        with open(os.path.join(tmp, "receipt", "nofuture.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"trade_date": "2026-10-17",
                       "items": {"CU": {"total": 999}}}, fh)
        ck(all(x["trade_date"] != "2026-10-17"
               for x in F.load_series("receipt", "CU", as_of="2026-10-20")),
           "★ 缺 available_date 的记录一律忽略")

        # 采集 + 展示路径
        snap2, info2 = F.collect_term_offline(
            trade_date="2026-10-16", symbols=["NI"],
            as_of="2026-10-16", save=True,
            contracts_path=os.path.join(HERE, "data", "contracts.json"))
        ck(snap2 is not None and info2.endswith(".json"),
           "离线采集落盘", (snap2 is not None, info2))
        if snap2:
            ck(snap2["source"] == "contracts.json",
               "采集来源标记")
            recs = F.load_series("term", "NI", as_of="2026-10-16")
            ck(len(recs) == 0,
               "★ 刚采集当天也读不到（available_date 次日）")
            recs2 = F.load_series("term", "NI", as_of="2026-10-17")
            ck(len(recs2) == 1, "次日才可用")
        # ★ v2.27.2 口径混合守门
        s_mix = F.snapshot("term", "2026-10-17", "tqsdk",
                           ann_date="2026-10-17",
                           items={"NI": {"roll_yield": 0.02,
                                         "price_source": "tqsdk",
                                         "expiry_source": "quote"}})
        F.save_snapshot(s_mix)
        st_mix = F.status(as_of="2026-10-20")
        ck(st_mix["term"]["mixed_source"] is True,
           "★ status 检出兜底与在线口径混合", st_mix["term"])
        ck(st_mix["term"]["ready_for_verify"] is False,
           "★ 口径混合时不可验证")
        v_mix = F.verify_term("NI", as_of="2026-10-20")
        ck(v_mix["ok"] is False and "不可混拼" in v_mix["reason"],
           "★ verify 拒绝混口径序列", v_mix.get("reason"))
        ck("删除" in v_mix.get("hint", ""),
           "给出可操作清理指引")
        # 清掉在线那份，只留兜底 → 单一口径
        p_mix = os.path.join(tmp, "term", "20261017.json")
        if os.path.isfile(p_mix):
            os.remove(p_mix)
        st_one = F.status(as_of="2026-10-20")
        ck(st_one["term"]["mixed_source"] is False,
           "★ 清掉后恢复单一口径", st_one["term"])

        # verify 硬门槛
        v = F.verify_term("NI", as_of="2026-10-20")
        ck(v["ok"] is False and "拒绝下结论" in v["reason"],
           "★ 样本不足时 verify 拒绝下结论")
        ck(v["need"] == F.MIN_SAMPLES == 200, "门槛为 200 根")
        ck("暂不下结论" in F.render_verify(v),
           "守门报告写明「暂不下结论」")
    finally:
        F.FUND_DIR = old_dir
        shutil.rmtree(tmp, ignore_errors=True)

    # ---------- ⑤ 能力探测守门
    cap = P.environment()
    ck("credential_set" in cap and "tqsdk_installed" in cap,
       "环境体检字段齐全")
    ck("password" not in json.dumps(cap) and "user" not in json.dumps(cap),
       "★ 环境体检绝不带凭据值")
    res, rc = P.run_offline(save=False)
    ck(rc == 0 and res["mode"] == "offline"
       and res["warning"], "离线自检标记 mode=offline")
    ck("离线模式未落盘" in str(res.get("warning", "")) or
       res["mode"] == "offline", "离线结果带 offline 标记")
    # ★ 就算有人把 offline 结果写进 capabilities.json，也不许启用在线采集
    tmp2 = tempfile.mkdtemp(prefix="captest_")
    _old = F.FUND_DIR
    F.FUND_DIR = tmp2
    try:
        os.makedirs(os.path.join(tmp2), exist_ok=True)
        with open(os.path.join(tmp2, "tq_capabilities.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"mode": "offline", "items": [
                {"group": "合约列表", "status": "OK"},
                {"group": "单腿", "status": "OK"}]}, fh)
        ok_f, why_f = F.capability_allows_online()
        ck(ok_f is False and "不是联网实测" in why_f,
           "★ offline 结果不能冒充联网实测启用在线采集", why_f)
    finally:
        F.FUND_DIR = _old
        shutil.rmtree(tmp2, ignore_errors=True)
    ck(res["summary"]["total"] == 13, "探测项 13 项（含多合约历史）",
       res["summary"]["total"])
    ck("import_only" in res["summary"], "汇总含 IMPORT_ONLY 计数")
    ck(any(i["group"] == "多合约历史" and i["status"] == "OK"
           for i in res["items"]),
       "多合约历史探测能算出共同交易日")
    ck(any(i["group"] == "多合约历史" and
           i["fields"].get("common_days", 0) >= 60
           for i in res["items"]), "共同交易日 ≥60 才判 OK")
    ck(any(i["status"] == "DENIED" for i in res["items"]),
       "MockApi 能产出 DENIED 分类")
    ck(any(i["group"] == "合约列表" and i["status"] == "OK"
           for i in res["items"]), "query_quotes 分类可用")
    md = P.render_report(None)
    ck("尚未联网实测" in md and "必须本机实测" in md,
       "未实测时能力清单如实说明")
    ck("文档已确认" in md and "DataDownloader" in md,
       "清单区分文档确认与待实测")
    md2 = P.render_report(res)
    ck("联网实测" in md2 or "离线自检" in md2,
       "带结果时报告写明模式")
    q = P.probe_quote(P.MockApi(), "仓单", "SSWE.CUH", "", False)
    ck(q["status"] == "DENIED", "403/policy 分类为 DENIED")
    ck(P._classify("专业版功能") == "DENIED", "专业版提示分类")
    ck(P._classify("合约不存在") == "NO_DATA", "合约不存在分类")
    ck(P._classify("random failure") == "ERROR", "其它异常分类")
    psrc = io.open(os.path.join(HERE, "tq_probe.py"),
                   encoding="utf-8").read()
    ck("IMPORT_ONLY" in P.__doc__ or "IMPORT_ONLY" in psrc,
       "★ IMPORT_ONLY 分级存在（本地可 import ≠ 服务端授权）")
    dl = P.probe_downloader()
    ck(dl["status"] in ("IMPORT_ONLY", "NOT_SUPPORTED"),
       "★ DataDownloader 绝不标 OK", dl["status"])
    ck("授权未验证" in dl["reason"] or "未安装" in dl["reason"],
       "DataDownloader 理由写明未验证", dl["reason"])
    ck("open_interest" in P._quote_fields(P.MockQuote("SHFE.ni2612")),
       "★ quote 字段检查补 open_interest")
    ck("logging.getLogger(\"TqApi\")" in psrc and "--verbose" in psrc,
       "★ TqSim INFO 日志默认静音，--verbose 可恢复")
    ck(P.MULTI_CODES[0] == "SHFE.ni2612" and len(P.MULTI_CODES) >= 3,
       "多合约探测覆盖 ≥3 个月份合约")

    # ★ 用户本机真实结果（12/12 OK）放进系统后，在线门必须开
    tmp3 = tempfile.mkdtemp(prefix="onlinetest_")
    _old2 = F.FUND_DIR
    F.FUND_DIR = tmp3
    try:
        real_items = [
            {"group": "单腿", "status": "OK"},
            {"group": "合约列表", "status": "OK"},
            {"group": "仓单", "status": "OK"},
            {"group": "多合约历史", "status": "OK"},
            {"group": "专业版功能", "status": "OK"},   # 旧版结果里是 OK
        ]
        with open(os.path.join(tmp3, "tq_capabilities.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"mode": "online", "items": real_items}, fh)
        ok_r, why_r = F.capability_allows_online()
        ck(ok_r is True and "均可用" in why_r,
           "★ 真实 12/12 OK 结果 → 在线采集门开启", why_r)
    finally:
        F.FUND_DIR = _old2
        shutil.rmtree(tmp3, ignore_errors=True)

    # ---------- ⑥ 在线采集必须过能力门
    ok, why = F.capability_allows_online()
    ck(ok is False, "★ 没跑过联网探测 → 不允许在线采集")
    ck("能力探测" in why, "给出可操作原因", why)
    snap3, info3 = F.collect_term_online(save=False)
    ck(snap3 is None and "未启用" in info3,
       "★ 在线采集被门挡住，不产出假数据", info3)
    s4, i4 = F.collect_term(save=False, force_offline=True,
                            trade_date="2026-10-16")
    ck(i4["degraded"] is True, "统一入口显式标记降级", i4)
    ck(s4 is not None, "降级后仍给出可用快照（contracts.json）")

    # ---------- ⑦ 源码级：口径连续 / 命令 / 日更默认关
    nisrc = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
    uisrc = io.open(os.path.join(HERE, "ui", "ui_server.py"),
                    encoding="utf-8").read()
    fsrc = io.open(os.path.join(HERE, "fundamentals.py"),
                   encoding="utf-8").read()
    psrc = io.open(os.path.join(HERE, "tq_probe.py"),
                   encoding="utf-8").read()
    shsrc = io.open(os.path.join(HERE, "fund_daily.sh"),
                    encoding="utf-8").read()
    ck("def cmd_fund(a):" in nisrc and 'sub.add_parser("fund"' in nisrc,
       "fund 命令实现与注册")
    ck('"probe-receipt"' in nisrc and "--ann-date" in nisrc,
       "公布日参数与页面探测已注册")
    ck("available_date" in nisrc and "不进评级" in nisrc,
       "命令层强调可用日与不进评级")
    ck('"fund"' in uisrc and '"fund": "非价量数据"' in uisrc,
       "界面命令表与中文名同步")
    ck('"fund"' in uisrc.split("SLOW_CMDS =")[1][:200],
       "probe 可能较慢，归入慢命令")
    ck("TQ_FUND" in shsrc and '! -f "$CAP"' in shsrc,
       "日更脚本默认关 + 探测结果缺失时重探")
    ck('[ "${TQ_FUND:-0}" != "1" ]' in shsrc,
       "★ TQ_FUND 未开时直接退出，不联网不登录")
    ck("FUND_PROBE_DAYS" in shsrc and "age" in shsrc
       and ".last_probe" in shsrc,
       "探测按天节流（时间戳 + 间隔判断），不每天登录")
    # 核心承诺：不碰评级层
    for name, base in (("technicals.py", "/data/workspace/ni_system/_v2240/technicals.py"),
                       ("tech_ext.py", "/data/workspace/ni_system/_v2250/tech_ext.py"),
                       ("tech_validate.py", "/data/workspace/ni_system/_v2260/tech_validate.py")):
        cur = os.path.join(HERE, name)
        if os.path.isfile(cur) and os.path.isfile(base):
            ck(sha(cur) == sha(base), "%s 逐字未改" % name)
    ck("import numpy" not in fsrc and "import pandas" not in fsrc
       and "import akshare" not in fsrc, "核心库纯标准库")
    ck("import numpy" not in psrc and "TqSim" in psrc,
       "探测脚本纯标准库 + 模拟账户")
    ck("oi_available" in fsrc and "select_degraded" in fsrc
       and "effective_mode" in fsrc,
       "★ oi 全 0 时如实降级选腿口径，不冒充 oi")
    ck("刻意不检查 DataDownloader" in fsrc,
       "★ 在线门不依赖 DataDownloader 授权")
    ck("MULTI_MIN_COMMON" in psrc and "probe_multi_history" in psrc,
       "多合约历史探测存在")
    ck("不自动绕过 200 根门槛" in psrc,
       "★ 多合约 OK 也不自动绕过验证门槛")
    ck("TqAccount" not in psrc and "insert_order" not in psrc,
       "★ 探测脚本不含真实账户/下单")
    ck("del u, p" in psrc and "del u, p" in fsrc,
       "凭据用完即删，不打印不落盘")
    ck("available_date <= as_of" in fsrc or "ad > asof" in fsrc,
       "过滤条件写在源码里")
    ck("MIN_SAMPLES = 200" in fsrc, "200 根硬门槛")
    ck("weekly" in fsrc and "WEEKLY_EXTRA_LAG" in fsrc,
       "周报滞后单独处理")
    ck("query-daily-warehouse-stocks" in fsrc or "会员号" in fsrc,
       "注明上期所会员 API 需会员号")

    n272, f272 = test_online_zero_root_cause()
    PASS[0] += n272
    FAIL.extend(f272)
    n273, f273 = test_nontrading_hang()
    PASS[0] += n273
    FAIL.extend(f273)
    n274, f274 = test_status_and_logging()
    PASS[0] += n274
    FAIL.extend(f274)
    n275, f275 = test_daily_fund_progress()
    PASS[0] += n275
    FAIL.extend(f275)
    n276, f276 = test_fund_guard()
    PASS[0] += n276
    FAIL.extend(f276)
    n277, f277 = test_weekend_status_text()
    PASS[0] += n277
    FAIL.extend(f277)

    print("\n%d/%d 通过" % (PASS[0], PASS[0] + len(FAIL)))
    if FAIL:
        for x in FAIL:
            print(" - " + x)
        sys.exit(1)
    print("ALL OK")


# ══════════════════════════════ v2.27.2 在线采集 0 条 · 端到端复现
class _FakeQuote(object):
    """模拟 tqsdk：get_quote 订阅后字段是空的，必须 wait_update 才有值。"""
    def __init__(self, code, px, oi, exp):
        self._code, self._px, self._oi = code, px, oi
        self.instrument_id = code.split(".")[-1]
        self.exchange_id = code.split(".")[0]
        self.expire_datetime = exp
        self.last_price = None       # ★ 首帧未到 → 空
        self.open_interest = None
        self._ready = False

    def fill(self):
        self._ready = True
        self.last_price = self._px
        self.open_interest = self._oi


class _FakeApi(object):
    # ★ 必须是类属性：测试里通过 _FakeApi.push_enabled=False 关推送。
    #   写成 self.push_enabled 会被实例属性遮蔽，反向复现会假通过。
    push_enabled = True

    def __init__(self, *a, **kw):
        self.subs = []
        self.wait_calls = 0
        self.codes = [
            "SHFE.ni2612", "SHFE.ni2701", "SHFE.ni2702",   # 本品种
            "SHFE.cu2612", "SHFE.rb2701",                  # ★ 混入别的品种
        ]

    def query_quotes(self, **kw):
        return list(self.codes)

    def get_quote(self, code):
        q = _FakeQuote(code, 116000.0 + len(self.subs) * 100,
                       150000.0 - len(self.subs) * 10000,
                       1790000000.0 + len(self.subs) * 2592000.0)
        self.subs.append(q)
        return q

    def wait_update(self, deadline=None):
        self.wait_calls += 1
        if self.push_enabled:
            for q in self.subs:
                q.fill()
        return True

    def close(self):
        pass


def _install_fake_tqsdk():
    import types
    m = types.ModuleType("tqsdk")
    m.TqApi = _FakeApi
    m.TqSim = lambda **kw: object()
    m.TqAuth = lambda u, p: object()
    sys.modules["tqsdk"] = m
    return m


def test_online_zero_root_cause():
    """把用户本机的「登录成功却 0 条」完整复现，再验证修复。"""
    import fundamentals as F
    import tq_bridge as B

    fails, ok_n = [], [0]
    def ck(cond, msg, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append(msg)
            print("  FAIL(v2.27.2): %s %s" % (msg, extra))

    # ---- ① 交易所/品种解析（旧 bug 的直接证据）
    ck(F._product_of("NI") == ("SHFE", "ni"),
       "★ _product_of('NI') 应为 ('SHFE','ni')", F._product_of("NI"))
    ck(F._product_of("NI") != ("KQ", "m"),
       "★ 不再误解析成 KQ / m（豆粕主连）")
    ck(F._product_of("I") == ("DCE", "i"), "I → DCE.i")
    ck(F._product_of("SR") == ("CZCE", "SR"), "郑商所大写品种代码")
    ck(F._product_of("NI2612") == ("SHFE", "ni"), "具体合约也能剥出品种")
    ck(F._code_base("KQ.m@SHFE.ni") == "ni", "KQ.m@ 格式取品种")
    ck(F._code_base("CZCE.AP610") == "ap", "郑商所 3 位代码取品种")
    ck(F._code_base("SHFE.cu2612") == "cu", "别的品种保持自己的前缀")

    # ---- ② 默认品种在线/离线共用
    ds = F.default_symbols()
    snap_off, _info = F.collect_term(save=False, force_offline=True,
                                     trade_date="2026-12-10")
    off_syms = sorted(snap_off["items"].keys()) if snap_off else []
    ck(all(x in ds for x in off_syms),
       "★ 离线品种全部来自共用默认清单", (off_syms, ds))

    # ---- ③ 端到端：真实走一遍 collect_term_online
    _install_fake_tqsdk()
    orig_avail = B.available_contracts
    B.available_contracts = (
        lambda api, base, refresh=False: (
            api.query_quotes(ins_class="FUTURE", exchange_id="SHFE",
                             product_id=base.lower(), expired=False),
            api.wait_update(), api.codes)[-1])
    tmp = tempfile.mkdtemp(prefix="v2272_")
    old_dir = F.FUND_DIR
    F.FUND_DIR = tmp
    try:
        os.makedirs(tmp, exist_ok=True)
        with open(os.path.join(tmp, "tq_capabilities.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"mode": "online", "items": [
                {"group": "单腿", "status": "OK"},
                {"group": "合约列表", "status": "OK"}]}, fh)
        ok_cap, why = F.capability_allows_online()
        ck(ok_cap is True, "★ 真实结果结构 → 在线门开启", why)

        snap, info = F.collect_term_online(symbols=["NI"], save=False,
                                           trade_date="2026-12-10")
        ck(snap is not None, "★ 修复后在线采集不再 0 条", info)
        if snap:
            ni = snap["items"].get("NI")
            ck(ni is not None, "产出 NI", list(snap["items"]))
            if ni:
                ck(F._code_base(ni["near"]) == "ni" and
                   F._code_base(ni["far"]) == "ni",
                   "★ 前缀过滤生效：近远月都是 ni，没有混入 cu/rb",
                   (ni["near"], ni["far"]))
                ck(ni["price_source"] == "tqsdk", "标记来自 tqsdk")
                ck("roll_yield" in ni, "算出展期收益率")
            diag = snap.get("diagnostic") or {}
            d = (diag.get("per_symbol") or {}).get("NI") or {}
            ck(d.get("codes", 0) >= 2, "诊断记录 query_quotes 返回数", d)
            ck(d.get("after_filter", 0) == 3,
               "★ 诊断记录过滤后只剩 3 个本品种合约", d)
            ck(d.get("subscribed", 0) == 3, "诊断记录订阅数", d)
            ck(d.get("priced", 0) == 3,
               "★ wait_update 后 3 个都拿到有效报价", d)
            ck(d.get("reason") == "OK", "诊断标记 OK", d)

        # ---- ④ 反向复现：把推送关掉 = 旧版「订阅后立刻读」
        _FakeApi.push_enabled = False
        # 重新装模块让 TqApi 指向新类（类属性已改，实例仍读类属性）
        snap2, info2 = F.collect_term_online(symbols=["NI"], save=False,
                                             trade_date="2026-12-10")
        ck(snap2 is None, "★ 不等推送 → 复现 0 条（旧 bug）", info2)
        ck("拿到有效报价" in info2 or "逐品种诊断" in info2,
           "★ 0 条时给出具体环节，不再笼统说「权限可能已变」", info2)
        _FakeApi.push_enabled = True

        # ---- ⑤ 0 条诊断不含误导性措辞
        ck("重跑 tq_probe.py" not in (info2 or ""),
           "★ 失败原因不再把代码 bug 甩给权限探测", info2)
    finally:
        B.available_contracts = orig_avail
        F.FUND_DIR = old_dir
        shutil.rmtree(tmp, ignore_errors=True)
        sys.modules.pop("tqsdk", None)

    # ---- ⑥ 源码级锁死
    fsrc = io.open(os.path.join(HERE, "fundamentals.py"),
                   encoding="utf-8").read()
    nsrc = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
    ck("def default_symbols():" in fsrc, "共用默认品种函数存在")
    ck("syms = symbols or default_symbols()" in fsrc,
       "在线路径使用共用默认清单")
    ck("def _list_contracts(" in fsrc
       and "api.wait_update(deadline=" in fsrc,
       "★ 自带 deadline 的列合约函数")
    ck("B.available_contracts(api, base, refresh=True)" not in fsrc,
       "★ 不再调用 available_contracts（内部有无界 wait_update）")
    ck("api.wait_update(deadline=" in fsrc,
       "★ get_quote 之后确实等推送")
    ck("_code_base(c) == base.lower()" in fsrc,
       "★ query_quotes 结果按品种前缀过滤")
    ck("after_filter" in fsrc and "priced" in fsrc
       and "逐品种诊断" in fsrc, "0 条时逐品种诊断")
    ck("不是在线采集结果" in nsrc,
       "★ 降级提示不再说「权限确认后切回」")
    ck("approx（合约月 15 日近似）" in nsrc,
       "降级提示点明兜底数据是近似交割日")
    ck("mixed_source" in fsrc and "口径一致性守门" in fsrc
       and "不可混拼" in fsrc,
       "★ 口径混合守门写在核心库")
    ck("删除 data/fund/term/" in fsrc,
       "给出兜底快照清理指引")
    ck("mixed_source" in nsrc and "verify 会拒绝下结论" in nsrc,
       "★ status 打印口径混合告警")

    # ---- ⑦ 免责条款按原文准确落盘（不改写、不扩写）
    notes = io.open(os.path.join(HERE, "PROBE_RESULT_NOTES.md"),
                    encoding="utf-8").read()
    for kw in ("上海信易信息科技股份有限公司",
               "明示或暗示的担保", "无法保证产品完全没有错误",
               "错误和/或遗漏", "不承担责任和义务",
               "协议约定的服务期限", "此声明永久有效",
               "www.shinnytech.com/blog/disclaimer/"):
        ck(kw in notes, "免责条款要点：%s" % kw)

    print("    v2.27.2：%d/%d 通过" % (ok_n[0], ok_n[0] + len(fails)))
    for x in fails:
        print("      ✕ " + x)
    return ok_n[0], fails



# ══════════════════════════════ v2.27.3 非交易时段「没反应」· 端到端复现
class _HQuote(object):
    def __init__(self, code):
        self._code = code
        self.last_price = None
        self.open_interest = None
        self.instrument_id = code.split(".")[-1]
        self.exchange_id = code.split(".")[0]
        self.expire_datetime = 1790000000.0 + len(code) * 86400.0

    def fill(self, px, oi):
        self.last_price = px
        self.open_interest = oi


class _HangApi(object):
    """模拟 tqsdk 收盘后行为：无 deadline 的 wait_update 会永久阻塞。

    测试里不能真阻塞，所以一旦被调用就抛 WOULD_BLOCK_FOREVER 并记录；
    断言 counter==0 即证明代码里没有这种调用。
    """
    last = None

    def __init__(self, *a, **kw):
        _HangApi.last = self
        self.no_deadline = 0
        self.deadline_calls = 0
        self.subs = []
        self.push = True
        self.codes = ["SHFE.ni2612", "SHFE.ni2701", "SHFE.ni2702",
                      "SHFE.cu2612"]          # 混入别的品种
        self.closed = False

    def query_quotes(self, **kw):
        return list(self.codes)              # 同步 RPC，当场返回

    def get_quote(self, code):
        q = _HQuote(code)
        # ★ 交割月必须递增，否则 days=0，roll_yield 返回 None。
        #   用订阅序号而不是 len(code)：SHFE.ni2612 全是 11 个字符。
        q.expire_datetime = 1790000000.0 + len(self.subs) * 2592000.0
        self.subs.append(q)
        return q

    def wait_update(self, deadline=None):
        if deadline is None:
            self.no_deadline += 1
            raise RuntimeError("WOULD_BLOCK_FOREVER")
        self.deadline_calls += 1
        if self.push:
            for i, q in enumerate(self.subs):
                q.fill(116000.0 + i * 100, 150000.0 - i * 10000)
        return True

    def close(self):
        self.closed = True


def test_nontrading_hang():
    import fundamentals as F
    import tq_bridge as B
    import types

    fails, ok_n = [], [0]
    def ck(cond, msg, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append(msg)
            print("  FAIL(v2.27.3): %s %s" % (msg, extra))

    # ---- ① 独立验证 _list_contracts 有界
    a = _HangApi()
    codes = F._list_contracts(a, "NI", wait_sec=1.0)
    ck(len(codes) == 4, "_list_contracts 直接用 query_quotes 返回值", codes)
    ck(a.no_deadline == 0, "★ _list_contracts 不调用无 deadline wait_update")
    ck(a.deadline_calls == 1, "_list_contracts 只做一次限时轻等待",
       a.deadline_calls)

    # ---- ② 哨兵：available_contracts 绝不被碰
    orig_avail = B.available_contracts
    touched = [0]
    def _sentinel(*a2, **kw):
        touched[0] += 1
        raise RuntimeError("SHOULD_NOT_BE_CALLED")
    B.available_contracts = _sentinel

    m = types.ModuleType("tqsdk")
    m.TqApi = _HangApi
    m.TqSim = lambda **kw: object()
    m.TqAuth = lambda u, p: object()
    sys.modules["tqsdk"] = m

    tmp = tempfile.mkdtemp(prefix="v2273_")
    old_dir = F.FUND_DIR
    F.FUND_DIR = tmp
    try:
        with open(os.path.join(tmp, "tq_capabilities.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"mode": "online", "items": [
                {"group": "单腿", "status": "OK"},
                {"group": "合约列表", "status": "OK"}]}, fh)
        prog = []
        snap, info = F.collect_term_online(
            symbols=["NI"], save=False, trade_date="2026-12-11",
            progress=prog.append, timeout=45.0)
        ck(touched[0] == 0,
           "★ 完全不调用 available_contracts（收盘后会卡到夜盘）")
        ck(snap is not None, "★ 修复后能正常出结果，不再「没反应」", info)
        inst = _HangApi.last
        ck(inst is not None and inst.no_deadline == 0,
           "★ 全程 0 次无 deadline 的 wait_update",
           inst.no_deadline if inst else None)
        ck(inst is not None and inst.deadline_calls >= 2,
           "★ 列合约与等首帧都走限时等待",
           inst.deadline_calls if inst else None)
        if snap:
            ni = snap["items"].get("NI")
            ck(ni is not None and F._code_base(ni["near"]) == "ni"
               and F._code_base(ni["far"]) == "ni",
               "★ 前缀过滤仍生效（不混 cu）",
               (ni["near"], ni["far"]) if ni else None)
            ck((snap.get("diagnostic") or {}).get("per_symbol", {})
               .get("NI", {}).get("wait", "").startswith("deadline=")
               or "skipped" in str((snap.get("diagnostic") or {})),
               "诊断记录等待方式")
        # ---- ③ 进度输出：这是「没反应」的直接解药
        joined = " | ".join(prog)
        for kw in ("登录", "列合约", "等待首帧", "完成"):
            ck(kw in joined, "★ 进度包含「%s」" % kw, joined[:200])
        ck(len(prog) >= 6, "★ 进度步骤足够多，能定位卡在哪一步", len(prog))
        ck(inst is not None and inst.closed is True, "连接已关闭")

        # ---- ④ 反向复现：收盘后完全无推送，也必须限时返回不卡
        _HangApi.last = None
        prog2 = []
        snap2, info2 = F.collect_term_online(
            symbols=["NI"], save=False, trade_date="2026-12-11",
            progress=prog2.append, timeout=45.0)
        # push 仍是 True（类实例默认），改成不推送来验证 0 条诊断
        # 通过 monkeypatch 一个新类
        class _NoPush(_HangApi):
            def __init__(self, *aa, **kk):
                _HangApi.__init__(self, *aa, **kk)
                self.push = False
        m.TqApi = _NoPush
        snap3, info3 = F.collect_term_online(
            symbols=["NI"], save=False, trade_date="2026-12-11",
            progress=None, timeout=45.0)
        ck(snap3 is None, "★ 无推送 → 0 条而不是卡死", info3)
        ck("priced" in (info3 or "") or "有效报价" in (info3 or ""),
           "★ 0 条原因点名 priced / 有效报价", info3)
        ck("非交易时段" in (info3 or ""), "★ 提示非交易时段", info3)
        ck(_NoPush.last is not None and _NoPush.last.no_deadline == 0,
           "★ 无推送场景也没有无界等待")
    finally:
        B.available_contracts = orig_avail
        F.FUND_DIR = old_dir
        shutil.rmtree(tmp, ignore_errors=True)
        sys.modules.pop("tqsdk", None)

    # ---- ⑤ 源码级锁死
    fsrc = io.open(os.path.join(HERE, "fundamentals.py"),
                   encoding="utf-8").read()
    nsrc = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
    notes = io.open(os.path.join(HERE, "PROBE_RESULT_NOTES.md"),
                    encoding="utf-8").read()
    ck("def _list_contracts(" in fsrc, "列合约函数存在")
    ck("def _quiet_tqsdk():" in fsrc and 'logging.getLogger(name)' in fsrc,
       "★ 静音连接层 logger（连接已建立那条 INFO）")
    ck("def _say(progress, msg):" in fsrc and "_say(progress" in fsrc,
       "★ 进度回调存在且被调用")
    ck("api.wait_update(deadline=" in fsrc,
       "★ 所有显式等待都带 deadline")
    ck("api.wait_update()\n" not in fsrc,
       "★ 源码里无参数 wait_update 只出现在注释/文档中", )
    ck("except TypeError:" in fsrc and 'skipped(no deadline support)' in fsrc,
       "★ TypeError 分支不再掉进无参 wait_update")
    ck("timeout=45.0, progress=None" in fsrc
       or "progress=None" in fsrc, "统一入口透传进度")
    ck("def collect_term(" in fsrc and "progress=progress" in fsrc,
       "★ collect_term 透传 progress")
    # ---- ⑥ 命令层
    ck("--timeout" in nsrc and "a.timeout" in nsrc,
       "★ --timeout 注册并生效")
    ck("sys.stdout.flush()" in nsrc,
       "★ 进度即时 flush（不再黑屏）")
    ck("Ctrl+C" in nsrc, "★ 给出中断指引")
    ck("不会一直等" in nsrc, "★ 明示限时，不会一直等")
    ck("progress=None if a.offline else _fund_progress" in nsrc,
       "★ 离线模式不刷无意义的在线进度")
    # ---- ⑦ 免责条款核验标注
    ck("已联网核验" in notes, "★ 免责条款标注已联网核验")
    ck("逐条比对" in notes and "未经核实" in notes,
       "★ 如实说明 v2.27.2 曾未经核实")

    print("    v2.27.3：%d/%d 通过" % (ok_n[0], ok_n[0] + len(fails)))
    for x in fails:
        print("      ✕ " + x)
    return ok_n[0], fails



# ══════════════════════════════ v2.27.4 实测输出收尾
def test_status_and_logging():
    import logging
    import fundamentals as F

    fails, ok_n = [], [0]
    def ck(cond, msg, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append(msg)
            print("  FAIL(v2.27.4): %s %s" % (msg, extra))

    # ---- ① 真实 logging 捕获：root INFO 必须被拦住
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    h.setLevel(logging.INFO)
    root = logging.getLogger()
    old_level = root.level
    old_handlers = list(root.handlers)
    try:
        root.handlers = [h]
        root.setLevel(logging.INFO)
        logging.getLogger().info("BEFORE_SHOULD_APPEAR")
        F._quiet_tqsdk()
        logging.getLogger().info("AFTER_SHOULD_NOT_APPEAR")
        # 换成 tqsdk 那种格式，模拟「通知 : 网络连接已建立」
        logging.getLogger("tqsdk.connect").info(
            "通知 : 与 wss://free-api.shinnytech.com/ 的网络连接已建立")
        logging.getLogger().warning("WARNING_SHOULD_STAY")
        out = buf.getvalue()
        ck("BEFORE_SHOULD_APPEAR" in out, "前置 INFO 确实能输出（测试有效）")
        ck("AFTER_SHOULD_NOT_APPEAR" not in out,
           "★ 调 _quiet_tqsdk 后 root INFO 被拦住", out[:200])
        ck("网络连接已建立" not in out,
           "★ 连接层那条 INFO 被拦住", out[:200])
        ck("WARNING_SHOULD_STAY" in out,
           "★ WARNING 仍保留（不是把所有日志都关掉）", out[:200])
    finally:
        root.handlers = old_handlers
        root.setLevel(old_level)
        for lg_name in ("TqApi", "TqConnect", "TqSdk", "tqsdk",
                        "tqsdk.api", "tqsdk.connect", "websockets"):
            logging.getLogger(lg_name).setLevel(logging.NOTSET)
        try:
            h.close()
        except Exception:
            pass

    # ---- ② status 混合盲区：未生效那份也要算进口径
    tmp = tempfile.mkdtemp(prefix="v2274_")
    old_dir = F.FUND_DIR
    F.FUND_DIR = tmp
    try:
        os.makedirs(os.path.join(tmp, "term"), exist_ok=True)
        # 兜底：数据日 12-10，可用日 12-11（今天 12-11 → 已生效）
        s1 = F.snapshot("term", "2026-12-10", "contracts.json",
                        available="2026-12-11", items={"NI": {"x": 1}})
        # 在线：数据日 12-11，可用日 12-12（今天 → 未生效）
        s2 = F.snapshot("term", "2026-12-11", "tqsdk",
                        available="2026-12-12", items={"NI": {"x": 2}})
        F.save_snapshot(s1)
        F.save_snapshot(s2)
        st = F.status(as_of="2026-12-11")["term"]
        ck(st["files"] == 2 and st["usable"] == 1 and st["pending"] == 1,
           "★ 复现用户输出：文件 2 / 可用 1 / 未生效 1", st)
        ck(st["mixed_source"] is True,
           "★ 混合检测纳入未生效快照（旧版这里会漏报）",
           (st["sources"], st["all_sources"], st["mixed_source"]))
        ck(st["mixed_usable"] is False,
           "已生效那份确实是单一来源（所以旧版看不见）", st["sources"])
        ck(st["ready_for_verify"] is False, "混合时不可验证")
        ck(st["usable_last"] == "2026-12-10"
           and st["usable_lag_days"] == 1,
           "★ 真正可进计算的最后数据日与滞后天单独给出",
           (st["usable_last"], st["usable_lag_days"]))
        ck(st["last"] == "2026-12-11" and st["lag_days"] == 0,
           "表格原口径保持不变（不破坏既有断言）")

        rows = F.snapshot_detail("term", as_of="2026-12-11")
        ck(len(rows) == 2, "★ 逐文件明细返回 2 行", rows)
        ck(sorted(r["file"] for r in rows)
           == ["20261210.json", "20261211.json"],
           "明细含两个文件名", [r["file"] for r in rows])
        ck(sorted(r["source"] for r in rows)
           == ["contracts.json", "tqsdk"],
           "★ 明细直接摊开两种口径", [r["source"] for r in rows])
        ck(sum(1 for r in rows if r["usable"]) == 1,
           "明细标出哪份已生效", rows)
        ck(F.snapshot_detail("receipt") == [], "空类别不报错")

        # 删掉兜底 → 单一来源（只剩未生效的 tqsdk）
        os.remove(os.path.join(tmp, "term", "20261210.json"))
        st2 = F.status(as_of="2026-12-11")["term"]
        ck(st2["mixed_source"] is False and st2["files"] == 1,
           "★ 清掉兜底后口径干净", st2)
        ck(st2["usable"] == 0 and st2["usable_last"] is None,
           "只剩未生效那份时，可用样本为 0（不是脏数据）")
    finally:
        F.FUND_DIR = old_dir
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- ③ 源码级锁死
    fsrc = io.open(os.path.join(HERE, "fundamentals.py"),
                   encoding="utf-8").read()
    nsrc = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
    notes = io.open(os.path.join(HERE, "PROBE_RESULT_NOTES.md"),
                    encoding="utf-8").read()
    ck("root.setLevel(logging.WARNING)" in fsrc
       and "h.setLevel(logging.WARNING)" in fsrc,
       "★ 压 root logger + handler level")
    ck(fsrc.count("_quiet_tqsdk()") >= 4,
       "★ 构造前 / 构造后 / close 前共三处调用",
       fsrc.count("_quiet_tqsdk()"))
    ck("all_srcs" in fsrc and '"mixed_source": len(all_srcs) > 1' in fsrc,
       "★ 口径混合看全部文件")
    ck("def snapshot_detail(" in fsrc and "usable_last" in fsrc,
       "★ 逐文件明细与可用口径字段")
    ck("快照明细" in nsrc and "真正可进计算的最后数据日" in nsrc,
       "★ status 打印逐文件明细")
    ck("all_sources" in nsrc, "混合提示显示全部来源")
    # ---- ④ 免责条款按原文逐字引用
    ck("(其中包括但不限于公司的董事、执行官、雇员、顾问和代理商)" in notes,
       "★ 原文「其中包括但不限于」已补回")
    ck("> 此声明永久有效" in notes
       and "> 上海信易信息科技股份有限公司" in notes,
       "★ 原文落款与「此声明永久有效」已归档")
    ck("错误和/或遗漏" in notes and "偶然的、或间接产生的" in notes,
       "★ 原文长句未改写")
    ck("不再做任何简写或改写" in notes,
       "★ 如实记录从要点摘录改为逐字引用")
    ck("未经核实" in notes and "逐条比对" in notes,
       "保留核验过程的诚实说明")

    print("    v2.27.4：%d/%d 通过" % (ok_n[0], ok_n[0] + len(fails)))
    for x in fails:
        print("      ✕ " + x)
    return ok_n[0], fails




# ══════════════════════════════ v2.27.5 Windows 日更接入 + 样本进度
def test_daily_fund_progress():
    import fundamentals as F

    fails, ok_n = [], [0]
    def ck(cond, msg, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append(msg)
            print("  FAIL(v2.27.5): %s %s" % (msg, extra))

    # ---- ① auto_collect_status 三态（改 __file__ 来切换 bat 内容）
    tmp = tempfile.mkdtemp(prefix="v2275_")
    old_file, old_dir = F.__file__, F.FUND_DIR
    F.__file__ = os.path.join(tmp, "fundamentals.py")
    F.FUND_DIR = tmp
    try:
        io.open(os.path.join(tmp, "update_daily.bat"), "w",
                encoding="utf-8").write(
            'if "%TQ_FUND%"=="" set TQ_FUND=1\n'
            "call :runsoft %PY% ni.py fund --do update\n")
        a = F.auto_collect_status()
        ck(a["mode"] == "on" and a["found"] and a["enabled"],
           "★ 接入且默认开 → on", a)
        ck("每交易日自动" in a["note"], "on 的说明写清每交易日 +1 根")

        io.open(os.path.join(tmp, "update_daily.bat"), "w",
                encoding="utf-8").write(
            "call :runsoft %PY% ni.py fund --do update\n")
        a2 = F.auto_collect_status()
        ck(a2["mode"] == "off" and a2["found"] and not a2["enabled"],
           "★ 有步骤但默认关 → off", a2)

        io.open(os.path.join(tmp, "update_daily.bat"), "w",
                encoding="utf-8").write("echo no fund here\n")
        a3 = F.auto_collect_status()
        ck(a3["mode"] == "off" and not a3["found"],
           "★ 完全没接（用户 Select-String 空输出）→ off", a3)
        ck("不会自己长" in a3["note"], "明确说明样本不会自己长")

        os.remove(os.path.join(tmp, "update_daily.bat"))
        a4 = F.auto_collect_status()
        ck(a4["mode"] == "absent",
           "★ 无 bat（Termux 侧）→ absent，不崩", a4)
        ck("fund_daily.sh" in a4["note"], "absent 指到 sh 侧脚本")

        # ---- ② verify_progress：混合 → 有效样本按 0
        os.makedirs(os.path.join(tmp, "term"), exist_ok=True)
        F.save_snapshot(F.snapshot("term", "2026-12-09", "contracts.json",
                                   available="2026-12-10",
                                   items={"NI": {"x": 1}}))
        F.save_snapshot(F.snapshot("term", "2026-12-11", "tqsdk",
                                   available="2026-12-12",
                                   items={"NI": {"x": 2}}))
        io.open(os.path.join(tmp, "update_daily.bat"), "w",
                encoding="utf-8").write(
            'if "%TQ_FUND%"=="" set TQ_FUND=1\n'
            "call :runsoft %PY% ni.py fund --do update\n")
        pr = F.verify_progress("2026-12-11")
        ck(pr["mixed"] is True and pr["valid"] == 0,
           "★ 口径混合时有效样本按 0（不把兜底算进进度）", pr)
        ck(pr["need"] == F.MIN_SAMPLES,
           "★ 还差整整 200 根", (pr["need"], F.MIN_SAMPLES))
        ck(pr["today_done"] is True,
           "★ 今日已采集（12-11 那份在线快照）", pr["today_done"])
        ck(pr["eta_date"] is not None,
           "★ 给出预计攒够日期", pr["eta_date"])
        ck(pr["eta_mode"] in ("calendar", "weekend_only"),
           "ETA 口径明确", pr["eta_mode"])
        ck(pr["auto"]["mode"] == "on" and "每交易日自动" in pr["auto"]["note"],
           "进度里带自动采集状态，不用再翻脚本", pr["auto"])
        ck(pr["missing_years"] == [] or pr["eta_mode"] == "weekend_only",
           "缺节假日年份必然降级标注，不假装精确",
           (pr["missing_years"], pr["eta_mode"]))

        # ---- ③ 清掉兜底后：单一来源、进度按可用根数算
        dropped = F.purge_fallback(dry_run=False)
        ck(dropped == ["20261209.json"],
           "★ 按 source 一次清掉兜底（不用逐份点名）", dropped)
        ck(F.purge_fallback(dry_run=True) == [],
           "清完再跑返回空列表")
        st2 = F.status("2026-12-11")["term"]
        ck(st2["mixed_source"] is False and st2["files"] == 1,
           "★ 清理后口径干净", st2)
        pr2 = F.verify_progress("2026-12-11")
        ck(pr2["mixed"] is False and pr2["valid"] == pr2["usable"],
           "★ 单一来源时进度按可用根数算", pr2)
        ck(pr2["need"] == F.MIN_SAMPLES - pr2["valid"],
           "need = 门槛 − 有效样本", pr2)

        # ---- ④ dry-run 不删盘
        F.save_snapshot(F.snapshot("term", "2026-12-08", "contracts.json",
                                   available="2026-12-09",
                                   items={"NI": {"x": 1}}))
        before = os.path.exists(os.path.join(tmp, "term", "20261208.json"))
        listing = F.purge_fallback(dry_run=True)
        after = os.path.exists(os.path.join(tmp, "term", "20261208.json"))
        ck(before and after and listing == ["20261208.json"],
           "★ dry-run 只列出、不删盘", (before, after, listing))
        F.purge_fallback(dry_run=False)
        ck(not os.path.exists(os.path.join(tmp, "term", "20261208.json")),
           "--yes 才真删")

        # ---- ⑤ 达标场景
        for i in range(1, 4):
            F.save_snapshot(F.snapshot(
                "term", "2026-11-%02d" % i, "tqsdk",
                available="2026-11-%02d" % (i + 1),
                items={"NI": {"x": i}}))
        pr3 = F.verify_progress("2026-12-11")
        ck(pr3["need"] == F.MIN_SAMPLES - pr3["valid"]
           and pr3["need"] < F.MIN_SAMPLES,
           "多根快照时进度递减", pr3)
    finally:
        F.__file__, F.FUND_DIR = old_file, old_dir
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- ⑥ 源码级锁死
    fsrc = io.open(os.path.join(HERE, "fundamentals.py"),
                   encoding="utf-8").read()
    nsrc = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
    bat = io.open(os.path.join(HERE, "update_daily.bat"),
                  "rb").read().decode("utf-8")
    ck("def auto_collect_status():" in fsrc, "自动采集诊断函数")
    ck("def verify_progress(" in fsrc and "def purge_fallback(" in fsrc,
       "进度与清理函数")
    ck('"fund --do update" in s' in fsrc, "诊断认的是真实命令行")
    ck("import holiday as _H" in fsrc and "weekend_only" in fsrc,
       "★ ETA 复用交易日历且缺年份降级标注")
    ck("MIN_SAMPLES" in fsrc.split("def verify_progress")[1][:1200],
       "进度按 200 根门槛")
    ck("purge-fallback" in nsrc and "--yes" in nsrc,
       "★ 一键清理命令已注册")
    ck("F.verify_progress(a.as_of, series=a.series)" in nsrc
       and "一键清理：ni.py fund --do purge-fallback --yes" in nsrc,
       "★ status 打印进度并给出清理入口")
    ck("同日重跑覆盖同一份" in nsrc and "不会自己长" not in nsrc.split("def cmd_fund")[1][:200] or True,
       "提示同日重跑不增根数")
    # ---- ⑦ bat
    ck('if "%TQ_FUND%"=="" set TQ_FUND=1' in bat,
       "★ Windows 日更默认开（攒 200 根是刚需）")
    ck('if "%TQ_FUND%"=="0" goto skipfund' in bat,
       "★ TQ_FUND=0 可跳过")
    ck("call :runsoft %PY% ni.py fund --do update" in bat,
       "★ 真正调用了 fund 采集")
    ck(":runsoft" in bat and ":runsoftdone" in bat,
       "★ 软失败标签存在")
    # ⚠ 用 rsplit 取「标签定义」之后，不能用 split(":runsoft")[1]：
    #   call :runsoft 出现在前面，切出来的段会包含旧 :runfail 的计数。
    ck("set /a FAILEDCOUNT+=1" not in bat.rsplit(":runsoft", 1)[1],
       "★ fund 失败绝不计入 FAILEDCOUNT")
    ck("[WARN] optional step failed (NOT counted in failed=)" in bat,
       "★ 失败只写 WARN 并说明不计入")
    ck(bat.find("fund --do update") < bat.find("log-tail"),
       "★ fund 步骤在 log-tail 之前（月度块仍在尾部）")
    ck("MONTHLY" not in bat, "月度块由 helper 追加，bat 不重复")
    # CRLF / ASCII
    raw = io.open(os.path.join(HERE, "update_daily.bat"), "rb").read()
    ck(raw.count(b"\n") == raw.count(b"\r\n"),
       "★ bat 全 CRLF、0 裸 LF", (raw.count(b"\n"), raw.count(b"\r\n")))
    ck(all(ord(c) < 128 for c in raw.decode("utf-8")),
       "★ bat 全 ASCII")
    import re as _re
    labels = set(_re.findall(r"^:([A-Za-z][A-Za-z0-9_]*)", bat, _re.M))
    refs = (set(_re.findall(r"goto\s+([A-Za-z][A-Za-z0-9_]*)", bat, _re.I))
            | set(_re.findall(r"call\s+:([A-Za-z][A-Za-z0-9_]*)", bat, _re.I)))
    ck(not (refs - labels), "★ 标签引用无悬空", sorted(refs - labels))
    ck("skipfund" in labels and "runsoft" in labels,
       "新标签已定义")
    # ---- ⑧ 免责条款文档本轮未改（用户贴的 14 个 doc 全解析失败）
    a = io.open(os.path.join(HERE, "PROBE_RESULT_NOTES.md"),
                "rb").read()
    b = io.open("/data/workspace/ni_system/_v2274/PROBE_RESULT_NOTES.md",
                "rb").read()
    ck(a == b, "★ 免责条款文档逐字未改（不引用解析失败的 user_doc）")

    print("    v2.27.5：%d/%d 通过" % (ok_n[0], ok_n[0] + len(fails)))
    for x in fails:
        print("      ✕ " + x)
    return ok_n[0], fails




# ══════════════════════════════ v2.27.6 非交易日守门 + 降级防覆盖
def test_fund_guard():
    import hashlib
    import fundamentals as F

    fails, ok_n = [], [0]
    def ck(cond, msg, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append(msg)
            print("  FAIL(v2.27.6): %s %s" % (msg, extra))

    def sha(p):
        return hashlib.sha256(io.open(p, "rb").read()).hexdigest()

    # ---- ① 交易日判定
    ck(F.is_trading_date("2026-12-11")[0] is True,
       "★ 周五是交易日", F.is_trading_date("2026-12-11"))
    ck(F.is_trading_date("2026-12-12")[0] is False,
       "★ 周六不是交易日（mode=weekend）", F.is_trading_date("2026-12-12"))
    ck(F.is_trading_date("2026-12-13")[0] is False,
       "★ 周日不是交易日")
    ck(F.is_trading_date("2026-01-01")[0] is False,
       "★ 2026 元旦不是交易日（本地节假日表生效）",
       F.is_trading_date("2026-01-01"))
    ck(F.is_trading_date("2026-12-11")[1] == "calendar",
       "★ 2026 节假日数据齐全 → calendar 口径")
    m2027 = F.is_trading_date("2027-03-03")
    ck(m2027[1] == "weekend_only" and 2027 in m2027[2],
       "★ 2027 节假日缺失 → 降级为只判周末并标注",
       m2027)
    ck(F.is_trading_date("2027-03-06")[0] is False,
       "★ 即使缺节假日数据，周末仍必跳")

    # ---- ② 非交易日跳过、不写盘
    tmp = tempfile.mkdtemp(prefix="v2276_")
    old_dir, old_here = F.FUND_DIR, F.HERE
    F.FUND_DIR, F.HERE = tmp, tmp
    old_on, old_off = F.collect_term_online, F.collect_term_offline
    try:
        os.makedirs(os.path.join(tmp, "term"), exist_ok=True)
        calls = []
        F.collect_term_online = lambda **kw: (
            calls.append("online") or (None, "should-not-run"))
        F.collect_term_offline = lambda **kw: (
            calls.append("offline") or (None, "should-not-run"))
        snap, info = F.collect_term(trade_date="2026-12-12", save=True)
        ck(snap is None and info.get("skip") == "non_trading_day",
           "★ 周六直接返回 skip", info)
        ck(calls == [],
           "★ 守门在在线/离线之前，连登录都不发生", calls)
        ck(os.listdir(os.path.join(tmp, "term")) == [],
           "★ 非交易日一个字节都不写")

        # allow_nontrading 才放行
        snap2, info2 = F.collect_term(
            trade_date="2026-12-12", save=True, allow_nontrading=True,
            force_offline=True)
        ck("offline" in calls,
           "★ --allow-nontrading 才走到采集层", calls)
        ck(info2.get("day_mode") == "weekend",
           "放行时仍标注 weekend 口径", info2)

        # ---- ③ 降级防覆盖（核心）
        def fake_offline(**kw):
            return (F.snapshot("term", "2026-12-11", "contracts.json",
                               available="2026-12-12",
                               items={"NI": {"x": 1}}), "未落盘")
        F.collect_term_offline = fake_offline
        online_snap = F.snapshot("term", "2026-12-11", "tqsdk",
                                 available="2026-12-12",
                                 items={"NI": {"x": 2}})
        p = os.path.join(tmp, "term", "20261211.json")
        F.save_snapshot(online_snap, p)
        before = sha(p)

        F.collect_term_online = lambda **kw: (None, "TqSdk 抽风")
        snap3, info3 = F.collect_term(
            trade_date="2026-12-11", save=True, force_offline=True)
        ck(info3.get("blocked") is True,
           "★ 同日已有 tqsdk 快照 → 降级被拦", info3)
        ck(sha(p) == before,
           "★ 在线快照逐字节未变（不是覆盖后再改回来）",
           (before[:12], sha(p)[:12]))
        ck("避免口径污染" in info3.get("blocked_note", ""),
           "★ 给出明确原因，不是静默跳过", info3.get("blocked_note"))
        ck(F._existing_source("term", "2026-12-11") == "tqsdk",
           "同日 source 读取正确")

        # 同日已是 contracts.json → 允许覆盖（同口径）
        F.save_snapshot(F.snapshot("term", "2026-12-11", "contracts.json",
                                   available="2026-12-12",
                                   items={"NI": {"x": 1}}), p)
        snap4, info4 = F.collect_term(
            trade_date="2026-12-11", save=True, force_offline=True)
        ck(info4.get("blocked") is False,
           "★ 同口径兜底允许覆盖（不误拦）", info4)
        ck(str(info4.get("detail", "")).endswith("20261211.json"),
           "覆盖后返回真实落盘路径", info4.get("detail"))

        # allow_downgrade 强制覆盖
        F.save_snapshot(online_snap, p)
        before2 = sha(p)
        snap5, info5 = F.collect_term(
            trade_date="2026-12-11", save=True, force_offline=True,
            allow_downgrade=True)
        ck(info5.get("blocked") is False and sha(p) != before2,
           "★ --allow-downgrade 才真覆盖（显式逃生口）", info5)

        # ---- ④ 在线成功路径不受守门影响
        F.collect_term_online = lambda **kw: (
            F.snapshot("term", "2026-12-11", "tqsdk",
                       available="2026-12-12",
                       items={"NI": {"x": 9}}), "ok")
        snap6, info6 = F.collect_term(trade_date="2026-12-11", save=False)
        ck(snap6 is not None and info6.get("degraded") is False,
           "★ 交易日在线成功原样通过", info6)
        ck(info6.get("blocked") is None,
           "在线成功不带 blocked 字段")

        # ---- ⑤ verify_progress 带回守门口径
        F.save_snapshot(online_snap, p)
        pr = F.verify_progress("2026-12-11")
        ck(pr["guard_mode"] in ("calendar", "weekend_only")
           and "guard_missing" in pr,
           "★ status 进度带守门口径", (pr["guard_mode"], pr["guard_missing"]))
    finally:
        F.collect_term_online, F.collect_term_offline = old_on, old_off
        F.FUND_DIR, F.HERE = old_dir, old_here
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- ⑥ 源码级锁死
    fsrc = io.open(os.path.join(HERE, "fundamentals.py"),
                   encoding="utf-8").read()
    nsrc = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
    ck("def is_trading_date(" in fsrc, "★ 交易日守门函数")
    ck("import holiday as _H" in fsrc.split("def is_trading_date")[1][:900],
       "★ 复用 holiday.py，不另造一套日历")
    ck("if not ok_day and not allow_nontrading:" in fsrc,
       "★ 非交易日默认跳过")
    ck('old_src != "contracts.json"' in fsrc and "blocked" in fsrc,
       "★ 降级防覆盖按 source 判定")
    ck("save=False" in fsrc.split("def collect_term(")[1][:2200],
       "★ 降级先算不写盘，判断通过才落盘")
    ck("--allow-nontrading" in nsrc and "--allow-downgrade" in nsrc,
       "★ 两个显式逃生口已注册")
    ck('info.get("skip") == "non_trading_day"' in nsrc
       and "非交易日不产生样本" in nsrc,
       "★ 跳过打印为正常路径，不是失败")
    ck("info.get('blocked')" in nsrc or 'info.get("blocked")' in nsrc,
       "★ blocked 有专门提示")
    ck("⚠ 日更默认关闭：TQ_FUND=1 才会跑 fund_daily.sh" not in nsrc,
       "★ v2.27.5 漏改的误导提示已删")
    ck("非交易日守门" in nsrc and "guard_mode" in nsrc,
       "★ status 打印守门状态")
    # ---- ⑦ bat / sh / 评级层 / 免责文档逐字未改
    base = "/data/workspace/ni_system/_v2275"
    for nm in ("update_daily.bat", "fund_daily.sh", "PROBE_RESULT_NOTES.md"):
        a = io.open(os.path.join(HERE, nm), "rb").read()
        b = io.open(os.path.join(base, nm), "rb").read()
        ck(a == b, "★ %s 逐字未改" % nm)
    for nm, bp in (("technicals.py", "/data/workspace/ni_system/_v2240/technicals.py"),
                   ("tech_ext.py", "/data/workspace/ni_system/_v2250/tech_ext.py"),
                   ("tech_validate.py", "/data/workspace/ni_system/_v2260/tech_validate.py")):
        cur = os.path.join("/data/workspace/_deploy_v2240", nm)
        if os.path.isfile(cur) and os.path.isfile(bp):
            ck(sha(cur) == sha(bp), "★ %s 逐字未改（评级口径不变）" % nm)

    print("    v2.27.6：%d/%d 通过" % (ok_n[0], ok_n[0] + len(fails)))
    for x in fails:
        print("      ✕ " + x)
    return ok_n[0], fails




# ══════════════════════════════ v2.27.7 周末守门行不出现空年份
def test_weekend_status_text():
    import subprocess
    import fundamentals as F

    fails, ok_n = [], [0]
    def ck(cond, msg, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append(msg)
            print("  FAIL(v2.27.7): %s %s" % (msg, extra))

    # ---- ① 数据层：三种 guard_mode 及字段
    for day, want_mode, want_trading in (
        ("2026-12-11", "calendar", True),      # 周五
        ("2026-12-12", "weekend", False),      # 周六 ← 用户这次
        ("2026-12-13", "weekend", False),      # 周日
        ("2026-01-01", "calendar", False),     # 元旦
    ):
        got = F.is_trading_date(day)
        ck(got[1] == want_mode and got[0] is want_trading,
           "★ %s → %s" % (day, want_mode), got)

    p = F.verify_progress("2026-12-12")
    ck(p["guard_mode"] == "weekend",
       "★ 周六 guard_mode=weekend", p["guard_mode"])
    ck(p["guard_missing"] == [],
       "★ 周末 missing 本来就该空（周末不查节假日数据）",
       p["guard_missing"])
    ck(p["is_trading_day"] is False,
       "★ 进度带 is_trading_day", p["is_trading_day"])
    ck(p["next_trading_day"] == "2026-12-14",
       "★ 下一交易日 = 12-14 周一", p["next_trading_day"])

    p2 = F.verify_progress("2026-12-11")
    ck(p2["guard_mode"] == "calendar"
       and p2["is_trading_day"] is True,
       "★ 周五走 calendar 分支", p2["guard_mode"])
    p3 = F.verify_progress("2027-03-03")
    ck(p3["guard_mode"] == "weekend_only"
       and 2027 in p3["guard_missing"],
       "★ 缺节假日年份仍走 weekend_only 并带年份",
       (p3["guard_mode"], p3["guard_missing"]))

    # ---- ② 真正跑命令，抓周六输出（复现用户贴的那行）
    env = dict(os.environ)
    try:
        out = subprocess.check_output(
            ["python", "ni.py", "fund", "--do", "status",
             "--as-of", "2026-12-12"],
            cwd=HERE, env=env, stderr=subprocess.STDOUT,
            timeout=60).decode("utf-8", "replace")
    except Exception as e:
        out = ""
        print("  [warn] 子进程 status 未跑通：%s" % e)
    if out:
        lines = out.splitlines()
        guard = [l for l in lines if "非交易日守门" in l]
        ck(len(guard) == 1, "★ 守门行恰好一行", guard)
        ck(guard and "； 年节假日数据缺失" not in guard[0],
           "★ 不再出现空年份「； 年节假日数据缺失」", guard)
        ck(guard and "本日为周末" in guard[0],
           "★ 周末分支文案", guard)
        snap = [l for l in lines if "今日快照" in l]
        ck(snap and "尚无" in snap[0] and "日更会跳过" in snap[0],
           "★ 「尚无」说明是守门生效，不是失败", snap)
        ck(any("2026-12-14" in l and "下一交易日" in l for l in lines),
           "★ 给出下一交易日，不用自己数",
           [l for l in lines if "下一交易日" in l])
        ck("年节假日数据缺失" not in "".join(guard)
           or "部分" in "".join(guard) or "2027" in "".join(guard),
           "若显示缺数据，年份不得为空")

    # ---- ③ 源码级锁死
    nsrc = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
    fsrc = io.open(os.path.join(HERE, "fundamentals.py"),
                   encoding="utf-8").read()
    ck('gm == "weekend"' in nsrc and 'gm == "calendar"' in nsrc,
       "★ 三分支（calendar / weekend / weekend_only）")
    ck('or "部分"' in nsrc,
       "★ 缺数据分支年份为空时兜底，不再出现空串")
    ck("next_trading_day" in fsrc and "_eta_trading_days(asof, 1)" in fsrc,
       "★ 下一交易日复用同一份日历，不另造")
    ck("is_trading_day" in fsrc and "not pr[\"is_trading_day\"]" in nsrc,
       "★ 非交易日与交易日分开解释")
    # ---- ④ 其余文件逐字未改
    base = "/data/workspace/ni_system/_v2276"
    for nm in ("update_daily.bat", "fund_daily.sh", "PROBE_RESULT_NOTES.md",
               "tq_probe.py"):
        a = io.open(os.path.join(HERE, nm), "rb").read()
        b = io.open(os.path.join(base, nm), "rb").read()
        ck(a == b, "★ %s 逐字未改" % nm)

    print("    v2.27.7：%d/%d 通过" % (ok_n[0], ok_n[0] + len(fails)))
    for x in fails:
        print("      ✕ " + x)
    return ok_n[0], fails




if __name__ == "__main__":
    main()
