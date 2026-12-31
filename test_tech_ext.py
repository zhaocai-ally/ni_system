#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2.25.0 专项断言：扩展分析层 + 分维度 IC 归因。

用法：python3 test_tech_ext.py
纯本地、不联网、不写用户数据。核心守门：**technicals.py 一个字没改**，
默认评级分数与算法指纹均不变（每日总分缓存不失效）。
"""
import hashlib
import io
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PREV = "/data/workspace/ni_system/_v2240/technicals.py"  # v2.24.0 基线（可选）
PASS = [0]
FAIL = []


def ck(cond, msg, extra=""):
    if cond:
        PASS[0] += 1
    else:
        FAIL.append(msg)
        print("  FAIL: %s %s" % (msg, extra))


def sha(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def sha_tree(root):
    out = {}
    for dp, _, fs in os.walk(root):
        for f in sorted(fs):
            if f.endswith((".pyc", ".tmp")):
                continue
            p = os.path.join(dp, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(
                    fh.read()).hexdigest()
    return out


def synth(n, mode="up"):
    """合成日线，字段与 history.load 一致。"""
    rows = []
    for i in range(n):
        if mode == "flat":
            c = 100000.0 + (i % 3) * 5
        elif mode == "squeeze":
            c = 100000.0 + (i % 3) * (2 if i < n - 40 else 400)
        else:
            c = 100000.0 + i * 40 + (i % 7) * 30
        rows.append({"date": "2026-%02d-%02d" % (1 + i // 28, 1 + i % 28),
                     "open": c - 25, "high": c + 35, "low": c - 35,
                     "close": c, "settle": c,
                     "volume": 1000 + (i % 50) * 10,
                     "oi": 500 + i * 2})
    return rows


def main():
    sys.path.insert(0, HERE)
    import technicals as T
    import tech_ext as X

    # ══════════ 0. 最核心的承诺：technicals.py 未改
    # 基线 sha 对比是可选增强（用户工程里没有 _v2240 目录时跳过）
    if os.path.isfile(PREV):
        ck(sha(os.path.join(HERE, "technicals.py")) == sha(PREV),
           "technicals.py 与 v2.24.0 逐字一致（默认口径/缓存指纹不变）")
    ck(hasattr(T, "MA_PERIODS_DAILY") and
       T.MA_PERIODS_DAILY == (5, 10, 20, 40, 60, 90, 120, 180),
       "上一版 90/120/180 均线仍在")
    ck(T.WEIGHTS["trend"] == 0.24 and T.WEIGHTS["rsi"] == 0.10,
       "原权重未被回写")

    # 只读：本模块所有函数不改 data/
    before = sha_tree(os.path.join(HERE, "data"))

    # ══════════ 1. 展示层
    for adx, state in ((None, "未知"), (12, "震荡"), (30, "趋势中"),
                       (55, "强趋势")):
        ck(X.market_regime(adx)["state"] == state,
           "ADX %s → %s" % (adx, state))
    ck("摆荡类升权" in X.market_regime(12)["note"]
       and "趋势类升权" in X.market_regime(55)["note"]
       and "kdj/rsi" in X.market_regime(55)["effect"],
       "调权说明写清哪类升/降")

    r = T.analyze(synth(300))
    ck(r is not None, "经典 analyze 可用")
    cf = X.confidence(r)
    ck(cf["ok"] and cf["n_dims"] == 8, "置信度覆盖 8 个维度")
    ck(0 <= cf["consistency"] <= 1 and 0 <= cf["divergence"] <= 1,
       "一致性/分歧度在 [0,1]")
    ck("置信度" in cf["note"] and "分歧度" in cf["note"], "置信度说明文案")
    cf2 = X.confidence(r, {"tag": "极致收敛"})
    ck(cf2["score"] < cf["score"], "极致收敛会下调置信度")
    ck(X.confidence(r, data_age_days=50)["score"] < cf["score"],
       "数据滞后会下调置信度")
    ck(X.confidence({"scores": {}, "total": 0, "bars": 0})["ok"] is False,
       "维度不足不硬给置信度")
    # 人工构造分歧：一半 +80 一半 -80
    fake = {"total": 0.0, "bars": 200,
            "scores": {"a": (80, 0.125, ""), "b": (-80, 0.125, ""),
                       "c": (80, 0.125, ""), "d": (-80, 0.125, ""),
                       "e": (80, 0.125, ""), "f": (-80, 0.125, ""),
                       "g": (80, 0.125, ""), "h": (-80, 0.125, "")}}
    fcf = X.confidence(fake)
    ck(fcf["divergence"] > 0.55 and "≤半仓" in fcf["hint"],
       "多维打架时提示降仓", fcf["hint"])

    # ══════════ 2. 波动率维度
    vs, vd, reg = X.score_volatility(synth(300), 100000, 800)
    ck(vs is not None and abs(vs) <= 40, "波动率方向分幅度受限 ≤40")
    ck(all(k in reg for k in ("tag", "q", "squeeze", "cone")),
       "波动率 regime 字段完整")
    ck("ATR%分位" in vd and "波动率锥" in vd, "波动率明细可读")
    ck(X.score_volatility(synth(20))[0] is None, "样本不足降级")
    _, _, sq = X.score_volatility(synth(300, "squeeze"), 100000, 800)
    ck(sq["tag"] in ("极致收敛", "波动收窄", "波动极端", "常态", "低波动"),
       "波动收窄场景能识别", sq.get("tag"))

    # ══════════ 3. 跨品种相对强弱
    cr = X.cross_rs("NI")
    ck(cr.get("ok") is True, "cross_rs 真实横截面可用", cr.get("error"))
    if cr.get("ok"):
        ck(cr["n"] >= 40, "可用品种数充足", cr["n"])
        ck(0 <= cr["q20"] <= 100 and 0 <= cr["q60"] <= 100,
           "RS 分位在 [0,100]")
        ck(cr["sector"] and cr["q20_sec"] is not None,
           "板块内分位已算", cr.get("sector"))
        ck(cr["date"] and len(cr["date"]) == 10,
           "横截面有基准日期", cr["date"])
        ck(cr["dropped_stale"] >= 0, "停更剔除计数存在")
        ck(all(x not in ("IF", "IH", "IC", "IM", "T", "TF", "TS", "TL")
               for x in cr["by_lookback"][20]["all"]),
           "金融期货已排除")
        cs, cd = X.score_cross_rs(cr)
        ck(cs is not None and -70 <= cs <= 70, "RS 方向分在 ±70 内")
        ck("板块" in cd and "横截面" in cd, "RS 明细含板块与横截面")
    ck(X.cross_rs("NI", hist_dir="/nonexistent/xyz")["ok"] is False,
       "目录不存在时降级不抛异常")
    ck(X.score_cross_rs({"ok": False})[0] is None, "RS 不可用时维度跳过")

    # ══════════ 4. 分组去相关
    w = {k: v for k, v in T.WEIGHTS.items()}
    dw = X.decorrelate(w)
    ck(abs(sum(dw.values()) - 1.0) < 1e-9, "去相关后权重归一")
    ck(dw["trend"] < w["trend"] / sum(w.values()) + 0.01,
       "趋势组（3 个维度）被折扣")
    ck(dw["sr"] > w["sr"] / sum(w.values()) - 0.01,
       "单维度组相对升权")
    ck(len(X.DIM_GROUPS) == 4 and "osc" in X.DIM_GROUPS["趋势"],
       "osc 归入趋势组（内含 DMI）")
    ck(X.decorrelate({"x": 1.0})["x"] == 1.0, "单维度不打折")

    # ══════════ 5. IC 归因（小样本快速验证）
    rows = synth(320)
    a = X.attribute(rows, forward=5, max_bars=200, step=3)
    ck(a.get("ok") is True, "attribute 可用", a.get("error"))
    if a.get("ok"):
        ck(a["n"] >= 30, "有效样本 ≥30", a["n"])
        ck(set(a["dims"].keys()) == set(X.CLASSIC_DIMS), "覆盖 8 个维度")
        ck(a["total_ic"] is not None, "总分 IC 已算")
        for k, d in a["dims"].items():
            if d.get("ok"):
                ck(d.get("ic_se") is not None
                   and d.get("ic_threshold") is not None
                   and isinstance(d.get("significant"), bool),
                   "%s 含显著性检验" % k)
        # 无未来函数：最后一个切片不能含最后一根之后的数据（结构检查）
        ck(a["end"] <= len(rows) - a["forward"],
           "回测终点留出 forward 根（无未来函数）")
    ck(X.attribute(synth(60), forward=5)["ok"] is False,
       "样本不足返回 ok=False")

    # 显著性守门：造一个「不显著」的 attr，权重必须原封不动
    fake_attr = {"ok": True, "n": 100, "forward": 5,
                 "dims": {k: {"ok": True, "n": 100, "ic": 0.01,
                              "rank_ic": 0.01, "significant": False,
                              "ir": None} for k in X.CLASSIC_DIMS}}
    sw0 = X.suggest_weights(fake_attr)
    ck(all(abs(sw0["weights"][k] - T.WEIGHTS[k]) < 1e-9
           for k in X.CLASSIC_DIMS),
       "不显著维度一律保持原权重（不拿噪声调参）")
    ck(any("未达显著" in n for n in sw0["notes"]), "给出不显著理由")
    fake_sig = {"ok": True, "n": 400, "forward": 5,
                "dims": {k: {"ok": True, "n": 400,
                             "ic": (0.20 if k == "rsi" else 0.0),
                             "rank_ic": (0.20 if k == "rsi" else 0.0),
                             "significant": (k == "rsi"), "ir": None}
                         for k in X.CLASSIC_DIMS}}
    sw1 = X.suggest_weights(fake_sig)
    ck(sw1["weights"]["rsi"] > T.WEIGHTS["rsi"] / sum(T.WEIGHTS.values()),
       "显著维度才倾斜权重")
    ck(abs(sum(sw1["weights"].values()) - 1.0) < 1e-9, "建议权重归一")
    ck(X.suggest_weights({"ok": False})["ok"] is False,
       "归因不可用时保持原权重")

    # ══════════ 6. 扩展分析
    X.set_rs_symbol("NI")
    ex = X.analyze_extended(rows, use_ic=False, include_rs=True)
    ck(ex is not None, "analyze_extended 返回")
    classic = T.analyze(rows)
    ck(abs(ex["classic_total"] - classic["total"]) < 1e-9,
       "classic_total 与经典 analyze 逐字一致")
    ck(set(ex["classic_scores"].keys()) == set(X.CLASSIC_DIMS),
       "classic_scores 仍是 8 维")
    ck(len(ex["scores"]) == 10 and "vol_regime" in ex["scores"]
       and "cross_rs" in ex["scores"], "扩展模式共 10 个维度",
       list(ex["scores"].keys()))
    ck(-100 <= ex["total"] <= 100, "扩展总分在 [-100,100]")
    ck(ex["verdict"] in ("强烈看多", "看多", "中性/观望", "看空",
                         "强烈看空"), "结论分档完整")
    ck(ex["extra"]["confidence"]["ok"], "扩展结果带置信度")
    ck(len(ex["extra"]["notes"]) >= 1, "扩展口径变更有说明")
    ck(abs(sum(ex["extra"]["weights"].values()) - 1.0) < 1e-9,
       "扩展权重归一")
    ex_no_rs = X.analyze_extended(rows, include_rs=False)
    ck("cross_rs" not in ex_no_rs["scores"], "--no-rs 跳过跨品种维度")
    ex_sr = X.analyze_extended(rows, include_rs=False, score_sr_multi=True)
    ck("前3条" in (ex_sr["scores"]["sr"][2] or ""),
       "--sr-multi 用前 3 条距离衰减")
    ex_ic = X.analyze_extended(rows, include_rs=False, use_ic=True,
                               ic_weights=dict(T.WEIGHTS))
    ck(any("口径未改" in n for n in ex_ic["extra"]["notes"]),
       "IC 权重未变时如实说明")
    ck(X.get_rs_symbol() == "NI", "RS 品种注入可用")

    after = sha_tree(os.path.join(HERE, "data"))
    ck(before == after, "全模块只读（data/ sha 不变）")

    # ══════════ 7. 源码级：命令与界面同步
    nisrc = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
    uisrc = io.open(os.path.join(HERE, "ui", "ui_server.py"),
                    encoding="utf-8").read()
    ck("def cmd_tech_attr(a):" in nisrc, "tech-attr 命令实现")
    ck('sub.add_parser("tech-attr"' in nisrc, "tech-attr 已注册 argparse")
    ck('--save' in nisrc and 'TECH_ATTR_FILE' in nisrc, "--save 原子写")
    ck('tc.add_argument("--extended"' in nisrc, "tech --extended 参数")
    ck('"--weights", default="", choices=["", "ic"]' in nisrc,
       "--weights ic 参数")
    ck("for k in list(r[\"scores\"].keys())" in nisrc,
       "维度表遍历 scores（自动支持 10 维）")
    ck("每日总分柱状图仍按经典口径" in nisrc,
       "图表口径与截面口径区分已提示")
    ck("X.confidence(r, _vr, _age)" in nisrc, "置信度默认展示")
    ck('_data_age_days(rows)' in nisrc, "数据新鲜度参与置信度")
    ck('"tech-attr"' in uisrc and '"tech-attr": "维度归因"' in uisrc,
       "界面命令表与中文名同步")
    ck('"tech-attr"' in uisrc.split("SLOW_CMDS =")[1][:200],
       "tech-attr 归入慢命令（超时放宽）")
    ck("import tech_ext as X" in nisrc, "ni.py 走独立扩展模块")
    ck("_wrap_words(desc, 62, IND)" in nisrc,
       "新维度明细按词折行")
    _xsrc = io.open(os.path.join(HERE, "tech_ext.py"),
                    encoding="utf-8").read()
    ck("T.WEIGHTS =" not in _xsrc and "WEIGHTS[" not in _xsrc
       and "T.WEIGHTS.update" not in _xsrc,
       "扩展层只读权重，不回写 T.WEIGHTS")

    print("\n%d/%d 通过" % (PASS[0], PASS[0] + len(FAIL)))
    if FAIL:
        for x in FAIL:
            print(" - " + x)
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
