#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2.20.9 状态卡明细 · 后端只读断言（隔离工程真跑）

用法：python3 test_cards_api.py
不联网、不写用户数据；所有文件都在临时目录里构造。
"""
import hashlib
import importlib.util
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
# engine.py 与本项目根目录同级；离线验证环境才回退到沙盒副本
SRC_ENGINE = os.path.join(HERE, "engine.py")
if not os.path.exists(SRC_ENGINE):
    SRC_ENGINE = "/data/workspace/_t2/engine.py"
if not os.path.exists(SRC_ENGINE):
    raise SystemExit("找不到 engine.py（应与 test_cards_api.py 同在项目根目录）")
TMP = os.path.join(HERE, "_cards_tmp")

PASS = [0]
FAIL = []


def ck(cond, msg):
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


def setup():
    if os.path.isdir(TMP):
        shutil.rmtree(TMP)
    os.makedirs(os.path.join(TMP, "ui", "static"))
    os.makedirs(os.path.join(TMP, "data"))
    shutil.copy(SRC_ENGINE, os.path.join(TMP, "engine.py"))
    shutil.copy(os.path.join(HERE, "ui", "ui_server.py"),
                os.path.join(TMP, "ui", "ui_server.py"))
    write_data()


def write_data(cfg=None, trades=None, positions=None):
    d = os.path.join(TMP, "data")
    cfg = cfg if cfg is not None else {
        "equity": 44239.0, "initial_capital": 28000.0,
        "cash_flows": [{"date": "2026-11-10", "action": "deposit",
                        "amount": 5000.0, "note": "追加保证金"}],
        "max_trades_per_month": 9,
    }
    if trades is None:
        trades = []
        for i in range(38):
            win = i % 6 != 0
            trades.append({"symbol": "NI2612", "side": "long" if i % 4 else "short",
                           "pnl": 516.73 if win else -1309.93,
                           "fee": 3.3, "opened_at": "2026-11-%02d 09:30" % (i % 28 + 1),
                           "style": "intraday"})
        # 校准总额：38 笔按上面构造净额并不等于 11229，改成精确构造
        trades = []
        for i in range(32):
            trades.append({"side": "long", "pnl": 516.73, "fee": 3.3,
                           "opened_at": "2026-11-01 09:30", "style": "intraday"})
        for i in range(6):
            trades.append({"side": "short", "pnl": -1309.93, "fee": 3.3,
                           "opened_at": "2026-11-02 21:15", "style": "intraday"})
        # 32*516.73 - 6*1309.93 = 16535.36 - 7859.58 = 8675.78，仍不是 11229
        # 直接把差额补到最后一笔，保证 realized == 11229.00（可核对）
        cur = sum(t["pnl"] for t in trades)
        trades[-1]["pnl"] = round(trades[-1]["pnl"] + (11229.0 - cur), 2)
    positions = positions if positions is not None else []
    for name, obj in (("config.json", cfg), ("trades.json", trades),
                      ("positions.json", positions)):
        with open(os.path.join(d, name), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)


def load_ui():
    for k in list(sys.modules):
        if k in ("engine", "ui_server"):
            del sys.modules[k]
    if TMP not in sys.path:
        sys.path.insert(0, TMP)
    spec = importlib.util.spec_from_file_location(
        "ui_server", os.path.join(TMP, "ui", "ui_server.py"))
    m = importlib.util.module_from_spec(spec)
    sys.modules["ui_server"] = m
    spec.loader.exec_module(m)
    return m


def main():
    setup()
    m = load_ui()

    # ---- 源码级：口径唯一、只读路由、前端不重算
    _src = open(os.path.join(HERE, "ui", "ui_server.py"), encoding="utf-8").read()
    # v2.23.0：按「下一个顶层 def」切函数体，不再依赖某个 return 字面量。
    # 新增模块里若先出现同样的 return，旧切片会截出空串导致误报。
    _i0 = _src.find("def cards_payload():")
    _i1 = _src.find("\ndef ", _i0 + 10)
    _body = _src[_i0:(_i1 if _i1 > 0 else len(_src))]
    ck("st = get_state()" in _body,
       "cards_payload 复用 get_state()，不另立一套账户口径")
    ck("capital_summary" in _src and "_E.capital_summary()" in _body,
       "流水与本金仍取自 engine.capital_summary()")
    ck('p == "/api/cards"' in _src, "后端注册只读 /api/cards 路由")
    _idx = open(os.path.join(HERE, "ui", "static", "index.html"),
                  encoding="utf-8").read()
    _js = _idx[_idx.find("var CARD_DATA = null"):
               _idx.find("/* 侧栏大分类默认收起")]
    ck("initial_capital" not in _js and "net_flow" not in _js,
       "前端明细层不重算本金/流水（防止两套算法）")
    ck("/api/cards" in _js, "前端只读 /api/cards，不触发命令")

    # ---- 只读：调用前后 data/ 逐文件 sha 不变
    before = sha_tree(os.path.join(TMP, "data"))
    r = m.cards_payload()
    after = sha_tree(os.path.join(TMP, "data"))
    ck(before == after, "cards_payload 不应写盘（data/ 逐文件 sha 不变）")

    ck(r.get("ok") is True, "payload.ok")
    ck(tuple(r.get("keys") or ()) == m.CARD_KEYS, "keys 与 CARD_KEYS 一致")
    c = r["cards"]
    ck(len(c) == 8, "8 张状态卡都有明细（实得 %d）" % len(c))

    # ---- 口径同源
    st = m.get_state()
    ck(round(st["base"], 2) == 33000.00, "get_state.base == 33,000")
    ck(round(st["realized"], 2) == 11229.00, "get_state.realized == 11,229")
    ck(st["equity"] == 44239.0, "get_state.equity == 44,239")

    eq = c["equity"]
    ck(eq["value"] == "44,239", "权益卡值 44,239（实得 %s）" % eq["value"])
    gap = [x for x in eq["formula"] if x["k"] == "对账缺口"][0]
    ck(gap["v"] == "+10", "对账缺口 +10 元如实显示（实得 %s）" % gap["v"])
    tot = [x for x in eq["formula"] if x.get("total")][0]
    ck(tot["v"] == "44,239", "权益合计行 == 卡片值")
    ck("不要用改本金去凑" in eq["note"], "权益卡提醒不拿本金凑缺口")

    b = c["base"]
    ck(b["value"] == "33,000", "投入本金 33,000（实得 %s）" % b["value"])
    f0, f1, f2 = b["formula"]
    ck(f0["v"] == "28,000" and f1["v"] == "+5,000" and f2["v"] == "33,000",
       "本金构成 28,000 + 5,000 = 33,000")
    ck(b["sub"].startswith("动态"), "有流水时标注动态")

    fl = c["flow"]
    ck(fl["value"] == "+5,000", "净出入金 +5,000")
    ck(any("2026-11-10" in str(x.get("k", "")) for x in fl["rows"]),
       "流水逐笔列出日期")
    ck(any(x.get("total") and x["v"] == "+5,000" for x in fl["rows"]),
       "流水有净额合计行")

    ro = c["roi"]
    ck(ro["value"] == "+34.03%", "收益率 34.03%%（实得 %s）" % ro["value"])
    ck(any("40.10%" in str(x.get("v", "")) for x in ro["rows"]),
       "另一口径 ÷28,000 = 40.10% 如实列出")
    ck("分母 = 投入本金" in ro["sub"], "收益率标注分母口径")

    rz = c["realized"]
    ck(rz["value"] == "+11,229", "累计盈亏 +11,229")
    rt = [x for x in rz["formula"] if x.get("total")][0]
    ck(rt["v"] == "+11,229", "盈亏合计行 == 卡片值")
    ck(any(x.get("h") == "按方向" for x in rz["rows"]), "按方向拆分存在")
    ck(any("long" not in str(x.get("k", "")) and "多头" in str(x.get("k", ""))
           for x in rz["rows"]), "方向显示中文")

    sa = c["stats"]
    ck("38" in sa["value"], "交易笔数 38")
    ck(any("本月频率预算" in str(x.get("k", "")) for x in sa["rows"]),
       "本月频率预算行存在")
    ck(any("盈亏平衡胜率" in str(x.get("k", "")) for x in sa["rows"]),
       "盈亏平衡胜率行存在")

    po = c["positions"]
    ck(po["value"] == "0 笔", "无持仓显示 0 笔")
    ck(any("--stop" in str(x.get("note", "")) for x in po["rows"]),
       "无持仓提醒开仓带 --stop")
    ck("不取实时价" in po["sub"], "持仓卡声明不取实时价")

    up = c["updated"]
    ck("30 秒" in str(up["rows"]) and "12 秒" in str(up["rows"]),
       "更新卡列出两条刷新间隔")

    # 所有 cmd 都必须是真实存在的命令
    for k, card in c.items():
        ck(card.get("cmd") in m.ALL_CMDS,
           "%s.cmd=%r 在 ALL_CMDS 中" % (k, card.get("cmd")))

    # ---- 有持仓
    write_data(positions=[{"symbol": "NI2612", "side": "short", "qty": 1,
                           "entry": 122220, "stop": 123500, "target": 119500,
                           "opened_at": "2026-11-13 21:15"}])
    m2 = load_ui()
    p2 = m2.cards_payload()["cards"]["positions"]
    ck(p2["value"] == "1 笔", "有持仓显示 1 笔")
    s = json.dumps(p2, ensure_ascii=False)
    ck("123,500" in s and "119,500" in s, "止损/目标给绝对价位")
    ck(not any(str(x.get("k","")).startswith("距") for x in p2["rows"]),
       "不拿旧价算距离（交给 watch）")

    # 缺 stop/target 降级
    write_data(positions=[{"symbol": "NI2612", "side": "long", "qty": 1,
                           "entry": 120000}])
    m3 = load_ui()
    p3 = json.dumps(m3.cards_payload()["cards"]["positions"], ensure_ascii=False)
    ck("开仓时未设" in p3, "缺止损/目标时降级提示，不崩")

    # ---- 无流水
    cfg0 = {"equity": 28000.0, "initial_capital": 28000.0, "cash_flows": []}
    write_data(cfg=cfg0, trades=[], positions=[])
    m4 = load_ui()
    r4 = m4.cards_payload()["cards"]
    ck(r4["base"]["value"] == "28,000", "无流水时本金=初始入金")
    ck(r4["base"]["sub"] == "初始入金", "无流水时标注初始入金")
    ck(any("暂无出入金记录" in str(x.get("note", "")) for x in r4["flow"]["rows"]),
       "无流水时给出说明而非空表")
    ck(r4["roi"]["value"] == "0.00%", "零交易收益率 0.00%")
    ck(r4["stats"]["value"] == "0 · 0.0%", "零交易统计 0 笔")

    # ---- engine 不可用时降级（删掉 engine.py，capital_state 走 fallback）
    os.remove(os.path.join(TMP, "engine.py"))
    write_data()
    m5 = load_ui()
    r5 = m5.cards_payload()
    ck(r5["ok"] is True, "engine 缺失时接口不崩")
    ck(r5["cards"]["base"]["value"] == "33,000",
       "降级仍按同口径给 33,000，不回退成 28,000")
    ck(r5["cards"]["equity"]["value"] == "44,239", "降级权益卡正常")

    # 清理隔离工程，不在用户项目目录留垃圾
    shutil.rmtree(TMP, ignore_errors=True)
    print("\n%d/%d 通过" % (PASS[0], PASS[0] + len(FAIL)))
    if FAIL:
        for x in FAIL:
            print(" - " + x)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
