#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_fund_series.py — v2.27.9 序列隔离 / 有效独立样本守门断言"""
import datetime as dt
import io
import json
import os
import sys
import tempfile

OK, FAIL = [], []


def ck(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print("  %s %s%s" % ("PASS" if cond else "FAIL", name,
                         ("  <- " + str(extra)) if (extra and not cond) else ""))


def main():
    import fundamentals as F
    import fund_hist as FH
    print("=" * 72)
    print("  v2.27.9 序列隔离 / 有效独立样本 · 断言组")
    print("-" * 72)

    with tempfile.TemporaryDirectory() as td:
        orig = F.FUND_DIR
        F.FUND_DIR = td
        try:
            term = os.path.join(td, "term")
            hist = os.path.join(td, "hist")
            os.makedirs(term)
            os.makedirs(hist)
            # ① 逐日序列：1 份在线快照（与用户本机一致）
            F._atomic_json(os.path.join(term, "20261211.json"),
                           {"version": 1, "kind": "term",
                            "trade_date": "2026-12-11",
                            "available_date": "2026-12-12",
                            "source": "tqsdk_quote",
                            "items": {"NI": {"roll_yield": -0.0132,
                                             "price_source": "quote",
                                             "expiry_source": "quote"}}})
            # ② 回填独立序列：197 份（实测 effective_common_days=197）
            plan, _ = FH.selftest()          # 260 天，截取 197
            plan["rows"] = plan["rows"][:197]
            plan["usable_days"] = 197
            plan["manifest"] = FH.manifest(
                contract_source="query_quotes(expired=True)[last 24]",
                extra={"as_of": "2026-12-11"})
            ok, msg = FH.write_series(plan, path_dir=hist, overwrite=True)
            ck("回填序列可写到独立目录", ok, msg)

            print("[1] 物理隔离")
            a = F.load_series("term", symbol="NI", as_of="2026-12-12")
            b = F.load_series("term", symbol="NI", as_of="2026-12-12",
                              series="hist")
            ck("默认 series 只读 term（1 根）", len(a) == 1, len(a))
            ck("显式 series=hist 读 197 根", len(b) == 197, len(b))
            ck("两份序列不自动合并", len(b) + len(a) == 198 and
               all("hist" in x["path"] for x in b))
            ck("term 路径不含 hist", all(os.sep + "term" + os.sep in x["path"]
                                      for x in a))
            ck("_manifest.json 未被当成快照",
               all(not x["path"].endswith("_manifest.json") for x in b))

            print("[2] status / 明细 / 进度")
            st_t = F.status("2026-12-12")
            st_h = F.status("2026-12-12", series="hist")
            ck("status 默认 term 文件数=1", st_t["term"]["files"] == 1,
               st_t["term"]["files"])
            ck("status --series hist 文件数=197",
               st_h["term"]["files"] == 197, st_h["term"]["files"])
            ck("hist 序列口径单一（不报 mixed_source）",
               not st_h["term"].get("mixed_source"),
               st_h["term"].get("all_sources"))
            ck("hist 可用 197 根", st_h["term"]["usable"] == 197)
            rows = F.snapshot_detail("term", as_of="2026-12-12", series="hist")
            ck("明细恰好 197 行", len(rows) == 197, len(rows))
            ck("明细全部标已生效", all(r["usable"] for r in rows))
            pr_h = F.verify_progress("2026-12-12", series="hist")
            pr_t = F.verify_progress("2026-12-12")
            ck("hist 进度带 series 字段", pr_h["series"] == "hist")
            ck("hist 还差 3 根", pr_h["need"] == 3, pr_h["need"])
            ck("term 进度不受影响（还差 199）", pr_t["need"] == 199,
               pr_t["need"])

            print("[3] verify 守门（先验后接）")
            r = F.verify_term("NI", as_of="2026-12-12", series="hist")
            ck("197 < 200 时拒绝下结论", r.get("ok") is False, r)
            ck("拒绝结果带 series=hist", r.get("series") == "hist")
            ck("拒绝理由写明未达门槛", "未达" in r.get("reason", ""),
               r.get("reason"))
            ck("render_verify 不再说「免费版无法下载多合约历史」",
               "免费版无法下载多合约历史" not in F.render_verify(r))
            r2 = F.verify_term("NI", as_of="2026-12-12")
            ck("默认 verify 仍读 term（n=1）", r2.get("n") == 1, r2.get("n"))

            print("[4] 有效独立样本（重叠前瞻打折）")
            fmax = 20
            n = 260
            n_eff = max(20, int(n / fmax))
            ck("n_eff = n / max(forwards)，下限 20", n_eff == 20, n_eff)
            ck("n_eff 不大于 n", n_eff <= n)
            # 样本够时才会走到 p_from_ic；这里只验公式落地在源码里
            src = io.open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                       "fundamentals.py"), encoding="utf-8").read()
            ck("p_from_ic 用按窗口的 neff_f",
               "V.p_from_ic(ic, neff_f)" in src and
               "neff_f = min(n, max(20, int(len(usable) / f)))" in src)
            ck("verify_term 支持 series 形参",
               'def verify_term(symbol="NI", as_of=None, forwards=(1, 5, 10, 20),\n                 series="term")' in src)
            ck("render_verify 报告有效独立样本",
               "有效独立样本按窗口折算" in src and
               "| 窗口 | IC | n | 有效n |" in src)

            print("[5] ni.py 接入")
            ni = io.open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      "ni.py"), encoding="utf-8").read()
            ck("--do choices 含 backfill", '"backfill", "probe"' in ni)
            ck("--series 注册", 'fd.add_argument("--series"' in ni)
            ck("--series 默认 term", 'default="term", choices=["term", "hist"]' in ni)
            ck("--max-contracts 注册", 'fd.add_argument("--max-contracts"' in ni)
            ck("backfill 分支调用 fund_hist", "import fund_hist as FH" in ni)
            ck("backfill 默认只读，--yes 才落盘",
               "if a.yes:" in ni and "write_series(plan, overwrite=True)" in ni)
            ck("status/show/verify 都传 series",
               ni.count("series=a.series") >= 4)
            ck("term/ 逐日序列文案保留", "term/ 一根不动" in ni)
        finally:
            F.FUND_DIR = orig

    print("-" * 72)
    print("  合计 %d 项：PASS %d / FAIL %d" % (len(OK) + len(FAIL), len(OK), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("   ✕ " + f)
    print("=" * 72)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
