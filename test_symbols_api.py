#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2.21.1 合约候选接口 · 后端只读断言（隔离工程真跑）

用法：python3 test_symbols_api.py
不联网、不写用户数据；所有文件都在临时目录里构造。
"""
import hashlib
import importlib.util
import io
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = os.path.join(HERE, "_sym_tmp")
PASS = [0]
FAIL = []


def ck(cond, msg, extra=""):
    if cond:
        PASS[0] += 1
    else:
        FAIL.append(msg)
        print("  FAIL: " + msg)


def sha_tree(root):
    out = {}
    for dp, _, fs in os.walk(root):
        for f in sorted(fs):
            p = os.path.join(dp, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def write(name, obj):
    p = os.path.join(TMP, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "w", encoding="utf-8") as f:
        if isinstance(obj, str):
            f.write(obj)
        else:
            json.dump(obj, f, ensure_ascii=False, indent=2)


def setup():
    if os.path.isdir(TMP):
        shutil.rmtree(TMP)
    os.makedirs(os.path.join(TMP, "ui"))
    os.makedirs(os.path.join(TMP, "data", "history"))
    shutil.copyfile(os.path.join(HERE, "ui", "ui_server.py"),
                    os.path.join(TMP, "ui", "ui_server.py"))
    # 简版品种库：验证「根代码从品种库动态取」，不写死在接口里
    write("universe.py", 'ALL = {"CU":"沪铜","AG":"沪银","RB":"螺纹","XX":"测试品种"}\n')
    base_data()


def base_data():
    write("data/trades.json", [
        {"time": "2026-11-20 09:30", "symbol": "CU", "contract": "CU2612", "pnl": 100},
        {"time": "2026-12-01 21:15", "symbol": "AG", "contract": "AG2612", "pnl": -50},
    ])
    write("data/positions.json", [
        {"opened_at": "2026-11-28 23:00", "symbol": "RB", "contract": "RB2701"},
    ])
    write("data/fills.json", {"fills": [
        {"date": "2026-12-02", "time": "09:30:12", "contract": "CU2612",
         "side": "buy", "qty": 1},
    ]})
    write("data/contracts.json", {
        "CU": {"updated": "2026-12-01", "contracts": [
            {"code": "CU2701", "oi": 99999}, {"code": "CU2612", "oi": 88888}]},
        "AG": {"updated": "2026-12-01", "contracts": [
            {"code": "AG2702", "oi": 77777}]},
    })
    write("data/instruments.json", {"instruments": [
        {"code": "CU", "name": "铜"}, {"code": "AG", "name": "银"},
        {"code": "RB", "name": "螺纹"}, {"code": "XX", "name": "测试"}]})
    write("data/ui_prefs.json", {"tech_symbol": "CU", "tech_chart_days": 30})
    for f in ("CU0.csv", "AG0.csv", "CU0_m60.csv", "CU0_1M.csv", "CU0_1Y.csv"):
        with io.open(os.path.join(TMP, "data", "history", f),
                     "w", encoding="utf-8") as fh:
            fh.write("date,open,high,low,close,settle,volume,oi\n")


def load_ui():
    for k in ("uis_sym", "universe"):
        sys.modules.pop(k, None)
    if TMP not in sys.path:
        sys.path.insert(0, TMP)
    spec = importlib.util.spec_from_file_location(
        "uis_sym", os.path.join(TMP, "ui", "ui_server.py"))
    m = importlib.util.module_from_spec(spec)
    sys.modules["uis_sym"] = m
    spec.loader.exec_module(m)
    return m


def main():
    setup()
    m = load_ui()

    # ---- 源码级：接口存在、源码不含写死的合约字面量
    src = io.open(os.path.join(HERE, "ui", "ui_server.py"),
                  encoding="utf-8").read()
    ck('p == "/api/symbols"' in src, "后端注册 /api/symbols 只读路由")
    ck("def symbols_payload():" in src, "symbols_payload 定义存在")
    ck("NI2612" not in src, "后端源码不含任何写死的具体合约")
    ck("trades.json" in src and "contracts.json" in src
       and "fills.json" in src, "候选来自账本 / 合约表 / 成交流水")
    ck('import universe as U' in src, "根代码从品种库动态取")
    ck('"_m\\d+$|_1[WMY]$"' in src, "行情库扫描排除分钟线与长周期派生文件")

    # ---- 只读：调用前后 data/ 逐文件 sha 不变
    before = sha_tree(os.path.join(TMP, "data"))
    r = m.symbols_payload()
    after = sha_tree(os.path.join(TMP, "data"))
    ck(before == after, "symbols_payload 不写盘（data/ 逐文件 sha 不变）")
    ck(r.get("ok") is True, "payload.ok")

    # ---- 动态默认值：跟着最近成交走
    ck(r["recent"][0] == "CU2612", "recent[0] 是最新时间那笔（成交流水 12-02）",
       r["recent"][:3])
    ck(r["default"] == "CU2612", "default 跟着最近成交，不写死", r["default"])
    ck(r["example"] == "CU2612", "example 用于 placeholder，来自数据")
    ck(r["default_root"] == "CU", "default_root 来自已存默认品种")

    # ---- 候选聚合
    cs = r["contracts"]
    for c in ("CU2612", "AG2612", "RB2701", "CU2701", "AG2702"):
        ck(c in cs, "contracts 含 %s（来自不同数据源）" % c)
    ck("NI2612" not in cs, "候选里不出现没出现过的写死合约")
    ck(len(cs) == len(set(cs)), "具体合约候选去重")
    ck(cs[0] == r["default"], "contracts 首项 == default（最近优先）")
    ck("CU0" in r["mains"] and "AG0" in r["mains"],
       "mains 来自 data/history 主连文件")
    ck(not [x for x in r["mains"] if "_m" in x or "_1" in x],
       "mains 不含分钟线 / 长周期派生文件")
    for x in ("CU", "AG", "RB", "XX"):
        ck(x in r["roots"], "roots 含 %s（账本 / 保证金表 / 品种库）" % x)
    ck(len(r["roots"]) == len(set(r["roots"])), "roots 去重")

    # ---- 数据变了默认值跟着变（不写死的核心）
    write("data/fills.json", {"fills": []})
    m2 = load_ui()
    r2 = m2.symbols_payload()
    ck(r2["default"] == "AG2612", "删掉最新流水后 default 自动变成次新的 AG2612",
       r2["default"])
    write("data/ui_prefs.json", {"tech_symbol": "AG"})
    m3 = load_ui()
    ck(m3.symbols_payload()["default_root"] == "AG",
       "改已存默认品种后 default_root 跟着变")
    # 只留一条旧成交 → default 变成那条
    write("data/trades.json", [
        {"time": "2026-10-01 09:30", "symbol": "RB", "contract": "RB2701"}])
    m4 = load_ui()
    ck(m4.symbols_payload()["default"] == "RB2701",
       "换一组账本后 default 完全由数据决定")

    # ---- 去重与上限
    base_data()
    big = [{"time": "2026-12-%02d 09:30" % (i % 28 + 1),
            "contract": "T%04d" % i} for i in range(80)]
    big = [dict(t, contract=t["contract"].replace("T", "AB")) for t in big]
    write("data/trades.json", big)
    m5 = load_ui()
    r5 = m5.symbols_payload()
    ck(len(r5["contracts"]) <= 60, "contracts 上限 60")
    ck(len(r5["contracts"]) == len(set(r5["contracts"])), "80 条输入仍去重")
    ck(len(r5["roots"]) <= 80, "roots 上限 80")

    # ---- 空数据 / 损坏 JSON 不崩
    for f in ("trades.json", "positions.json", "fills.json",
              "contracts.json", "instruments.json", "ui_prefs.json"):
        p = os.path.join(TMP, "data", f)
        if os.path.exists(p):
            os.remove(p)
    hd = os.path.join(TMP, "data", "history")
    for f in os.listdir(hd):
        os.remove(os.path.join(hd, f))
    m6 = load_ui()
    r6 = m6.symbols_payload()
    ck(r6["ok"] is True and r6["default"] == "", "全空数据不崩、默认留空")
    ck(r6["contracts"] == [] and r6["mains"] == [], "全空时候选为空数组")
    write("data/trades.json", "{ this is not json")
    m7 = load_ui()
    ck(m7.symbols_payload()["ok"] is True, "损坏 JSON 不崩（_read_json 降级）")
    # 目录不存在
    shutil.rmtree(os.path.join(TMP, "data", "history"))
    m8 = load_ui()
    ck(m8.symbols_payload()["ok"] is True, "history 目录缺失不崩")

    shutil.rmtree(TMP, ignore_errors=True)
    print("\n%d/%d 通过" % (PASS[0], PASS[0] + len(FAIL)))
    if FAIL:
        for x in FAIL:
            print(" - " + x)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
