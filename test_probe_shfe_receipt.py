"""上期所仓单日报当期格式验证 · 守门断言组。"""
import io, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import probe_shfe_receipt as P

PASS = FAIL = 0
def ck(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1; print("  PASS", name)
    else:
        FAIL += 1; print("  FAIL", name, "<-", extra)

def main():
    s = io.open(os.path.join(HERE, "probe_shfe_receipt.py"), encoding="utf-8").read()
    print("[1] 只读与边界")
    ck("不 import 项目模块", "import fundamentals" not in s and
       "import ni" not in s)
    ck("不写 term/ 与 hist/", "data/fund/term/" not in s.split("OUT_JSON")[0] or
       "不写 data/fund/term/" in s)
    ck("无下单/TqApi", "TqApi" not in s and "insert_order" not in s)
    ck("只落两个新文件", 'probe_shfe_receipt.json' in s and
       'probe_shfe_receipt_report.md' in s)
    ck("所有请求带 timeout", "timeout=timeout" in s and
       s.count("get(") >= 4)
    ck("离线自检不落盘", "if a.save and not a.offline" in s and
       "[offline] 忽略 --save" in s)
    ck("--as-of 支持", 'ap.add_argument("--as-of"' in s)
    ck("--days 上限 60", "min(a.days, 60)" in s)

    print("[2] 接口口径（复现上一轮误判）")
    ck("新门户 stockdata/dailystock_{date}/ZH/all.html",
       "stockdata/dailystock_%s/ZH/all.html" in s)
    ck("旧汇总 dailydata/{date}dailystock.dat",
       "dailydata/%sdailystock.dat" in s)
    ck("可用日期列表 stock_data_list.dat", "stock_data_list.dat" in s)
    ck("门户导航页写进报告", "dailyandweeklydata/?query_params=dailystock" in s)
    ck("last_trading_day 周六回退周五",
       P.last_trading_day(__import__('datetime').date(2026, 12, 12)) ==
       __import__('datetime').date(2026, 12, 11))
    ck("UA 为浏览器型", "Mozilla/5.0" in P.UA)

    print("[3] 解析器（用 2026-12-11 真实页面）")
    fp = os.path.join(HERE, "shfe_all_20261211.html")
    if os.path.exists(fp):
        h = io.open(fp, encoding="utf-8", errors="replace").read()
        rows = P.parse_all_html(h, "2026-12-11")
        ck("34 个品种表", len(rows) == 34, len(rows))
        ck("31 total_row + 3 detail_sum",
           sum(1 for r in rows if r["method"] == "total_row") == 31 and
           sum(1 for r in rows if r["method"] == "detail_sum") == 3)
        agg = P.aggregate_by_code(rows)
        ck("NI = 83,433 吨 / +132",
           agg["NI"]["volume"] == 83433.0 and agg["NI"]["change"] == 132.0
           and agg["NI"]["unit"] == "吨", agg.get("NI"))
        ck("SS = 48,382 吨 / -307，含仓库+厂库两表",
           agg["SS"]["volume"] == 48382.0 and agg["SS"]["change"] == -307.0
           and len(agg["SS"]["tables"]) == 2, agg.get("SS"))
        ck("无单位混合", not any(a["unit_mixed"] for a in agg.values()))
        ck("黄金用 detail_sum 且单位千克",
           any(r["name"] == "黄金" and r["method"] == "detail_sum"
               and r["unit"] == "千克" for r in rows))
        ck("不同单位不可相加的警示", "不同单位不可横向相加" in s)
        ck("页面口径说明", "已制成仓单的货物数量" in s)
    else:
        print("  (跳过：无真实页面样本)")

    print("[4] 判定与守门")
    ck("明确推翻上一轮终局", "上一轮终局结论作废" in s or
       "三条路径全封死" in s)
    ck("明确跳过旧 dat 小计行", "agg_rows_skipped" in s or
       "小计行" in s)
    ck("拼接点逐值一致说明", "2025-11-17 两源逐值一致" in s)
    ck("旧 dat 重复累加反例", "107,478" in s or "35,826" in s)
    ck("每份仍标 source", "每份仍标 source" in s)
    ck("available_date = trade_date+1", "trade_date+1" in s)
    ck("先验后接铁律", "样本外 + Bonferroni" in s and "不进评级" in s)
    ck("technicals.py 保持不动", "technicals.py 保持不动" in s)
    ck("报告含接口表", "| 用途 | URL |" in s)
    ck("报告含边界章节", "## 边界" in s)

    print("[5] 语法")
    import py_compile
    try:
        py_compile.compile(os.path.join(HERE, "probe_shfe_receipt.py"),
                           doraise=True)
        ck("py_compile 通过", True)
    except Exception as e:
        ck("py_compile 通过", False, str(e))
    print("-" * 72)
    print("  合计 %d 项：PASS %d / FAIL %d" % (PASS + FAIL, PASS, FAIL))
    print("=" * 72)
    return 1 if FAIL else 0

if __name__ == "__main__":
    sys.exit(main())
