#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_fund_hist.py — 历史回填核心纯函数断言（独立运行，无第三方依赖）"""
import datetime as dt
import io
import json
import os
import sys
import tempfile

import fund_hist as F

OK, FAIL = [], []


def ck(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print("  %s %s%s" % ("PASS" if cond else "FAIL", name,
                         ("  <- " + str(extra)) if (extra and not cond) else ""))


def main():
    print("=" * 72)
    print("  历史回填核心 · 断言组")
    print("-" * 72)

    # ── ① 清洗：填充 / 未来 / NaN / 非正价
    print("[1] clean_kline 守门")
    as_of = dt.date(2026, 12, 12)
    d1, d2, d3 = dt.date(2026, 12, 9), dt.date(2026, 12, 10), dt.date(2026, 12, 11)
    df = F._FakeDF([
        {"datetime": 0.0, "close": 0.0, "close_oi": 0},                 # 填充
        {"datetime": 0.0, "close": 120000.0, "close_oi": 5000},         # 填充但带假价
        F._bar(d1, 120000.0, 50000.0),
        F._bar(d2, float("nan"), 50000.0),                               # NaN 价
        F._bar(d3, -1.0, 50000.0),                                       # 非正价
        F._bar(as_of + dt.timedelta(days=2), 119000.0, 1000.0),          # 未来占位
    ])
    rows, st = F.clean_kline(df, as_of)
    ck("填充行被剔除（37 根 datetime=0 也不算）", st["placeholder"] == 2, st)
    ck("未来占位行被剔除（防未来函数）", st["future"] == 1, st)
    ck("NaN/非正价被剔除", st["bad_px"] == 2, st)
    ck("只剩 1 根有效行", st["effective"] == 1 and rows[0][0] == d1, st)
    ck("有效行带 close_oi", rows[0][2] == 50000.0)
    ck("清洗统计不静默吞掉（rows=6）", st["rows"] == 6)

    # ── ② 每日横截面 + 按当日合约集合选腿（防口径 look-ahead）
    print("[2] daily_bars / pick_legs_on")
    codes = ["SHFE.ni2601", "SHFE.ni2602", "SHFE.ni2603"]
    km = {}
    for j, c in enumerate(codes):
        rs = [{"datetime": 0.0, "close": 0.0, "close_oi": 0} for _ in range(5)]
        for i, day in enumerate((d1, d2, d3)):
            rs.append(F._bar(day, 120000.0 + j * 100.0 - i * 3.0,
                             50000.0 - j * 8000.0))
        km[c] = F._FakeDF(rs)
    by_day, stats = F.daily_bars(km, as_of)
    ck("横截面按日期聚合出 3 天", len(by_day) == 3, sorted(by_day))
    ck("每天恰好 3 个在交易合约", all(len(v) == 3 for v in by_day.values()))
    ck("每合约只保留 3 根有效行", all(s["effective"] == 3 for s in stats.values()))
    near, far = F.pick_legs_on(by_day[d1], mode="oi")
    ck("oi 模式选出持仓量最大的近腿", near and near["code"] == codes[0], near)
    ck("次腿 oi 更小", far and far["code"] == codes[1], far)
    ck("近腿到期早于远腿", near["exp"] < far["exp"])
    near2, far2 = F.pick_legs_on({codes[0]: by_day[d1][codes[0]]}, mode="oi")
    ck("只有 1 个合约时拒绝选腿（不凑数）", near2 is None and far2 is None)
    ck("缺少 2026-12-14 的未来横截面",
       dt.date(2026, 12, 14) not in by_day)

    # ── ③ R 公式与 fundamentals 同式
    print("[3] roll_yield_on")
    r = F.roll_yield_on(near, far, as_of=d1)
    ck("R 非空且带结构标签", r is not None and r["structure"] in
       ("Backwardation", "Contango", "Flat"), r)
    days = (far["exp"] - near["exp"]).days
    import math
    expect = (math.log(near["px"]) - math.log(far["px"])) * 365.0 / days
    ck("R 与 [ln(P近)-ln(P远)]*365/(N远-N近) 逐值一致",
       abs(r["roll_yield"] - expect) < 1e-6, (r["roll_yield"], expect))
    ck("R 带近远腿代码与 oi", r["near"] == codes[0] and r["far"] == codes[1])
    ck("远月不更远时返回 None",
       F.roll_yield_on({"code": "a", "px": 1.0, "oi": 1, "exp": d3},
                       {"code": "b", "px": 2.0, "oi": 1, "exp": d1}) is None)

    # ── ④ available_date 与 manifest 指纹
    print("[4] available_date / manifest")
    ck("available_date = trade_date+1",
       F.available_date("2026-12-11") == "2026-12-12")
    ck("坏日期返回 None", F.available_date("garbage") is None)
    m1 = F.manifest()
    m2 = F.manifest()
    ck("指纹稳定（created_at 不参与）", m1["fingerprint"] == m2["fingerprint"])
    ck("指纹可由内容重算", F.manifest_fingerprint(m1) == m1["fingerprint"])
    m3 = F.manifest(select_mode="calendar")
    ck("换选腿口径 → 指纹必须不同", m3["fingerprint"] != m1["fingerprint"])
    ck("manifest 写明 available_rule", m1["available_rule"] == "trade_date+1")
    ck("manifest 写明历史合约来源", "expired=True" in m1["contract_source"])

    # ── ⑤ 只读计划 + 门槛
    print("[5] backfill_plan")
    plan, _st = F.selftest()
    ck("selftest 260 天全部可算 R", plan["usable_days"] == 260, plan["skipped"])
    ck("selftest 过 200 根门槛", plan["meets_gate"] is True)
    ck("计划区间首尾正确", plan["first"] == "2025-01-02" and
       plan["last"] == "2025-12-31", (plan["first"], plan["last"]))
    ck("每根都带 trade_date / available_date",
       all(x.get("trade_date") and x.get("available_date") for x in plan["rows"]))
    ck("首根可用日 = 次日",
       plan["rows"][0]["available_date"] == "2025-01-03")
    ck("阈值内不写盘时 verdict 如实说明",
       "不做 IC 结论" not in plan["verdict"] or not plan["meets_gate"])
    small = F.backfill_plan({k: v for k, v in
                             F.daily_bars({c: F._FakeDF(
                                 [F._bar(d1, 120000.0 + j * 100.0,
                                         50000.0 - j * 8000.0)])
                                 for j, c in enumerate(codes)}, as_of)[0].items()},
                            as_of=as_of)
    ck("仅 1 天时拒绝下结论", small["meets_gate"] is False and
       "不得据此下 IC 结论" in small["verdict"], small["verdict"])
    ck("need 如实算差额", small["need"] == 199, small["need"])

    # ── ⑥ 落盘守门：独立目录、指纹不一致拒绝、默认不写
    print("[6] write_series 守门")
    ok, msg = F.write_series(plan)
    ck("默认 overwrite=False 拒绝写盘", ok is False and "默认不写盘" in msg, msg)
    with tempfile.TemporaryDirectory() as td:
        ok2, msg2 = F.write_series(plan, path_dir=td, overwrite=True)
        ck("显式 overwrite 才落盘", ok2 is True, msg2)
        ck("manifest 落在独立目录", os.path.isfile(os.path.join(td, "_manifest.json")))
        ck("快照数 = 可用天数",
           len([f for f in os.listdir(td) if f.endswith(".json")
                and not f.startswith("_")]) == plan["usable_days"])
        snap = json.load(io.open(os.path.join(td, "20250102.json"), encoding="utf-8"))
        ck("快照带 series=hist", snap.get("series") == "hist")
        ck("快照带 available_date（沿用现有 term 结构）",
           snap.get("available_date") == "2025-01-03")
        ck("快照 items 键为 NI", "NI" in snap.get("items", {}))
        # 换口径指纹再写 → 必须拒绝
        F._atomic_json(os.path.join(td, "_manifest.json"),
                       F.manifest(select_mode="calendar"))
        ok3, msg3 = F.write_series(plan, path_dir=td, overwrite=True)
        ck("口径指纹不一致时拒绝写入", ok3 is False and "指纹不一致" in msg3, msg3)

    # ── ⑦ 源码级：不碰 term/、不 import 项目模块、不联网
    print("[7] 源码红线")
    src = io.open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "fund_hist.py"), encoding="utf-8").read()
    ck("不加载 fundamentals / ni / tq_bridge",
       not any(("import " + x) in src for x in
               ("fundamentals", "ni ", "tq_bridge", "tqsdk")))
    ck("不出现 term 目录写入", 'FUND_DIR, "term"' not in src)
    ck("唯一序列目录是 hist", 'HIST_DIR = os.path.join(FUND_DIR, "hist")' in src)
    ck("--write 默认不触发", "a.write" in src and "overwrite=True" in src)

    print("-" * 72)
    print("  合计 %d 项：PASS %d / FAIL %d" % (len(OK) + len(FAIL), len(OK), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("   ✕ " + f)
    print("=" * 72)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
