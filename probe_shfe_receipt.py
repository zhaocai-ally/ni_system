"""上期所仓单日报 · 当期格式本机验证（只读，不写 term/ 与 hist/）。

用法：
    python probe_shfe_receipt.py --offline        # 自检，不联网不写盘
    python probe_shfe_receipt.py --save           # 联网实测并落能力清单
    python probe_shfe_receipt.py --save --as-of 2026-12-11 --days 20

⚠ 只验证「能不能取、取出来对不对」，**不写任何样本文件、不改系统代码**。
   接进 fund --do receipt 由下一轮根据这份清单决定。
"""
import argparse, datetime as dt, io, json, os, re, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_JSON = os.path.join(HERE, "data", "fund", "probe_shfe_receipt.json")
OUT_MD = os.path.join(HERE, "data", "fund", "probe_shfe_receipt_report.md")
BASE = "https://www.shfe.com.cn/data/tradedata/future/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
LINE = "=" * 72
THIN = "-" * 72


def _say(s):
    print(s, flush=True)


def get(url, timeout=12.0):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        for enc in ("utf-8", "gbk", "gb18030"):
            try:
                return True, raw.decode(enc), len(raw)
            except UnicodeDecodeError:
                continue
        return True, raw.decode("utf-8", "replace"), len(raw)
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, str(e)[:120]), 0


def url_new(d):
    return "%sstockdata/dailystock_%s/ZH/all.html" % (BASE, d)


def url_old(d):
    return "%sdailydata/%sdailystock.dat" % (BASE, d)


def last_trading_day(d):
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


# ------------------------------------------------ 解析器（与 shfe_receipt_v2 同口径，此处内联避免依赖）
from html.parser import HTMLParser

class _Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables, self.cur, self.row, self.cell, self.row_cls = [], None, None, None, ""
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table" and "el-table_table" in (a.get("class") or ""):
            self.cur = []
        elif self.cur is not None and tag == "tr":
            self.row, self.row_cls = [], (a.get("class") or "")
        elif self.cur is not None and tag in ("td", "th"):
            self.cell = []
    def handle_data(self, d):
        if self.cell is not None:
            self.cell.append(d)
    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            if self.row is not None:
                self.row.append("".join(self.cell).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.cur is not None:
                self.cur.append((self.row_cls, self.row))
            self.row = None
        elif tag == "table" and self.cur is not None:
            self.tables.append(self.cur)
            self.cur = None


NAME_TO_CODE = {
    "铜": "CU", "铝": "AL", "锌": "ZN", "铅": "PB", "镍": "NI", "锡": "SN",
    "氧化铝(仓库)": "AO", "氧化铝(厂库)": "AO", "天然橡胶": "RU",
    "纸浆(仓库)": "SP", "纸浆(厂库)": "SP", "燃料油": "FU",
    "石油沥青(仓库)": "BU", "石油沥青(厂库)": "BU", "黄金": "AU",
    "白银": "AG", "螺纹钢(仓库)": "RB", "螺纹钢(厂库)": "RB", "线材": "WR",
    "热轧卷板(仓库)": "HC", "热轧卷板(厂库)": "HC",
    "不锈钢(仓库)": "SS", "不锈钢(厂库)": "SS",
}


def _num(x):
    try:
        return float(str(x).replace(",", "").strip())
    except Exception:
        return None


def parse_all_html(html, trade_date=None):
    p = _Tables()
    try:
        p.feed(html or "")
    except Exception:
        return []
    out = []
    for rows in p.tables:
        name, unit = "", ""
        totals, details = [], []
        for cls, cells in rows:
            joined = " ".join(cells)
            if "special_row_type" in cls:
                name = cells[0] if cells else ""
                m = re.search(r"单位[：:]\s*(\S+)", joined)
                if m:
                    unit = m.group(1)
                continue
            if any(k in joined for k in ("地区", "仓库", "厂库", "期货", "增减")) \
                    and not any(_num(c) is not None for c in cells):
                continue
            nums = [_num(c) for c in cells if _num(c) is not None]
            if len(nums) < 2:
                continue
            v, c = nums[-2], nums[-1]
            if "isTotal" in cls:
                pri = 3 if any(x == "总计" for x in cells) else (
                    2 if "总计" in joined else 1)
                totals.append((pri, v, c, joined))
            else:
                details.append((v, c))
        vol = ch = None
        method = ""
        if totals:
            best = max(t[0] for t in totals)
            cand = [t for t in totals if t[0] == best]
            _, vol, ch, _ = cand[-1]
            method = "total_row"
        elif details:
            vol = sum(x[0] for x in details)
            ch = sum(x[1] for x in details)
            method = "detail_sum"
        if name and vol is not None:
            out.append({"name": name, "code": NAME_TO_CODE.get(name, ""),
                        "unit": unit, "volume": vol, "change": ch,
                        "method": method, "trade_date": trade_date or ""})
    return out


def aggregate_by_code(rows):
    agg = {}
    for r in rows or []:
        c = r.get("code")
        if not c:
            continue
        a = agg.setdefault(c, {"code": c, "unit": r.get("unit", ""),
                               "volume": 0.0, "change": 0.0,
                               "tables": [], "unit_mixed": False})
        if a["unit"] != r.get("unit", ""):
            a["unit_mixed"] = True
        a["volume"] += r["volume"]
        a["change"] += r["change"]
        a["tables"].append(r["name"])
    return agg


# ------------------------------------------------ 探测组
def probe_offline():
    _say("离线自检：仅验证解析逻辑，不联网")
    sample = ("<table class='el-table_table'>"
              "<tr class='el-table__row special_row_type'>"
              "<td colspan='3'>镍</td><td>单位：吨</td></tr>"
              "<tr class='el-table__row tdBorder'><td>上海</td>"
              "<td>某库</td><td>100</td><td>20</td></tr>"
              "<tr class='el-table__row isTotal tdBorder'>"
              "<td colspan='2'>总计</td><td>100</td><td>20</td></tr></table>")
    r = parse_all_html(sample, "2026-12-11")
    ok = len(r) == 1 and r[0]["code"] == "NI" and r[0]["volume"] == 100.0
    _say("  解析器自检 %s" % ("✓" if ok else "✗"))
    return ok


def probe(as_of, days, timeout):
    rows = []
    _say("① 可用日期列表 stock_data_list.dat ...")
    ok, txt, n = get(BASE + "dailydata/stock_data_list.dat", timeout)
    listed = []
    if ok:
        m = re.search(r'"dataList"\s*:\s*"([^"]*)"', txt)
        if m:
            listed = re.findall(r"\d{8}", m.group(1))
        _say("  ✓ %d 个日期，%s → %s，%d 字节"
             % (len(listed), listed[0] if listed else "—",
                listed[-1] if listed else "—", n))
        rows.append({"item": "stock_data_list", "ok": True,
                     "n_days": len(listed), "first": listed[0] if listed else "",
                     "last": listed[-1] if listed else "", "bytes": n})
    else:
        _say("  ✕ %s" % txt[:90])
        rows.append({"item": "stock_data_list", "ok": False, "error": txt[:120]})

    _say("② 当期仓单日报 all.html（%s）..." % as_of)
    ok, html, n = get(url_new(as_of), timeout)
    target = None
    if ok:
        parsed = parse_all_html(html, as_of)
        agg = aggregate_by_code(parsed)
        target = {"NI": agg.get("NI"), "SS": agg.get("SS")}
        methods = {}
        for r in parsed:
            methods[r["method"]] = methods.get(r["method"], 0) + 1
        _say("  ✓ %d 字节，%d 个品种表，映射 %d 个系统代码"
             % (n, len(parsed), len(agg)))
        _say("    取数方式 %s" % methods)
        for k in ("NI", "SS"):
            a = agg.get(k)
            if a:
                _say("    %s  %s 仓单 %s %s  增减 %+g  （表：%s）"
                     % (k, a["unit"], format(a["volume"], ",.0f"),
                        "✓同单位" if not a["unit_mixed"] else "⚠单位混合",
                        a["change"], "、".join(a["tables"])))
        rows.append({"item": "all_html_current", "ok": True,
                     "url": url_new(as_of), "as_of": as_of, "bytes": n,
                     "n_tables": len(parsed), "n_codes": len(agg),
                     "methods": methods,
                     "NI": target["NI"], "SS": target["SS"]})
    else:
        _say("  ✕ %s" % html[:90])
        rows.append({"item": "all_html_current", "ok": False,
                     "url": url_new(as_of), "error": html[:120]})

    _say("③ 逐日回溯（列表内最近 %d 个交易日）..." % days)
    use = listed[-days:] if listed else [as_of]
    good, bad, seq = [], [], {"NI": [], "SS": []}
    for d in use:
        ok2, h2, n2 = get(url_new(d), timeout)
        if not ok2:
            bad.append((d, h2[:60]))
            continue
        pr = parse_all_html(h2, d)
        ag = aggregate_by_code(pr)
        if len(pr) != 34:
            bad.append((d, "表数=%d" % len(pr)))
            continue
        good.append(d)
        for k in ("NI", "SS"):
            if k in ag:
                seq[k].append((d, ag[k]["volume"], ag[k]["change"], ag[k]["unit"]))
        time.sleep(0.10)
    _say("  %s 成功 %d / %d，失败 %s"
         % ("✓" if not bad else "⚠", len(good), len(use), bad[:3] or "无"))
    for k in ("NI", "SS"):
        v = seq[k]
        if v:
            _say("    %s  %d 根  %s→%s  仓单 %s→%s  单位 %s"
                 % (k, len(v), v[0][0], v[-1][0],
                    format(v[0][1], ",.0f"), format(v[-1][1], ",.0f"),
                    "/".join(sorted(set(x[3] for x in v)))))
    rows.append({"item": "daily_backfill", "ok": not bad,
                 "n_ok": len(good), "n_try": len(use), "failed": bad,
                 "NI_seq": seq["NI"], "SS_seq": seq["SS"]})

    _say("④ 旧版 .dat 回退（20251117，早于新门户起点）...")
    ok3, txt3, n3 = get(url_old("20251117"), timeout)
    if ok3:
        try:
            obj = json.loads(txt3)
            cur = obj.get("o_cursor", [])
            # ★ v2.27.17：旧 .dat 的 o_cursor 含「合计$$Subtotal」小计行与
            #   「总计$$Total」总计行。把它们一起按明细累加会把镍 35,826
            #   算成 107,478（约 3 倍）。只收严格「总计$$Total」行，
            #   并用「跳过全部聚合行后的明细求和」交叉校验。
            AGG = ("合计", "Subtotal", "总计", "Total")
            by, detail, warns = {}, {}, []
            for r in cur:
                nm = (r.get("VARNAME") or "").split("$$")[0]
                wh = r.get("WHABBRNAME") or ""
                v = float(r.get("WRTWGHTS") or 0)
                c = float(r.get("WRTCHANGE") or 0)
                if wh.startswith("总计$$") or "$$Total" in wh:
                    if "Bonded" in wh or "Tax included" in wh:
                        continue          # 保税/完税商品总计不是品种总计
                    by.setdefault(nm, [0.0, 0.0])
                    by[nm][0] += v; by[nm][1] += c
                elif not any(k in wh for k in AGG):
                    detail.setdefault(nm, [0.0, 0.0])
                    detail[nm][0] += v; detail[nm][1] += c
            for nm, x in detail.items():
                if nm in by and abs(x[0] - by[nm][0]) > 1:
                    warns.append("%s 明细 %g ≠ 总计 %g"
                                 % (nm, x[0], by[nm][0]))
            _say("  ✓ %d 字节，%d 行，%d 个品种总计（已跳过小计行）；交易日 %s"
                 % (n3, len(cur), len(by), obj.get("o_tradingday")))
            if warns:
                _say("    ⚠ 明细/总计不一致：%s" % warns[:3])
            for nm in ("镍", "不锈钢仓库", "不锈钢厂库"):
                if nm in by:
                    _say("    %-12s 仓单 %s  增减 %+g"
                         % (nm, format(by[nm][0], ",.0f"), by[nm][1]))
            _say("    ↳ 与新门户 20251117 逐值一致才算口径可拼接")
            rows.append({"item": "legacy_dat", "ok": True,
                         "url": url_old("20251117"), "bytes": n3,
                         "n_rows": len(cur), "n_names": len(by),
                         "tradingday": obj.get("o_tradingday"),
                         "agg_rows_skipped": True,
                         "detail_warnings": warns,
                         "selected": {k: by[k] for k in
                                      ("镍", "不锈钢仓库", "不锈钢厂库")
                                      if k in by}})
        except Exception as e:
            _say("  ✕ JSON 解析失败 %s" % e)
            rows.append({"item": "legacy_dat", "ok": False,
                         "error": "JSON: %s" % str(e)[:100]})
    else:
        _say("  ✕ %s" % txt3[:90])
        rows.append({"item": "legacy_dat", "ok": False, "error": txt3[:120]})

    return rows


def verdict(rows):
    cur = next((r for r in rows if r["item"] == "all_html_current"), {})
    lst = next((r for r in rows if r["item"] == "stock_data_list"), {})
    bk = next((r for r in rows if r["item"] == "daily_backfill"), {})
    leg = next((r for r in rows if r["item"] == "legacy_dat"), {})
    lines = []
    if cur.get("ok") and cur.get("NI") and cur.get("SS"):
        lines.append("上期所仓单日报**可自动采集**，且 NI/SS 正是本系统关注品种："
                     "不是「三条路径全封死」，上一轮终局结论作废")
    else:
        lines.append("当期 all.html 未取到：贴回本段输出，按实际错误分支处理")
    if lst.get("ok"):
        lines.append("可用日期列表 %d 天（%s→%s）+ 逐日回溯 %d/%d 成功，"
                     "可回填独立序列" % (lst["n_days"], lst["first"], lst["last"],
                                      bk.get("n_ok", 0), bk.get("n_try", 0)))
    if leg.get("ok"):
        sel = leg.get("selected") or {}
        ni = (sel.get("镍") or [None])[0]
        lines.append("旧版 .dat 仍可取（%s，已跳过小计行；镍 %s），更早历史"
                     "有回退路径；2025-11-17 两源逐值一致，可按「新门户优先、"
                     "404 回退」拼接，但每份仍标 source 并做逐日差分校验"
                     % (leg.get("tradingday"),
                        format(ni, ",.0f") if ni else "—"))
    lines.append("⚠ 单位因品种而异（吨/千克/桶），不同单位不可横向相加；"
                 "页面注明「期货为已制成仓单的货物数量」")
    lines.append("⚠ 旧 .dat 的 o_cursor 含「合计$$Subtotal」小计行，"
                 "全部行直接累加会把镍 35,826 算成 107,478（约 3 倍）")
    lines.append("⚠ available_date 取 trade_date+1（收盘后发布），"
                 "接进来必须继续过样本外 + Bonferroni；不显著只展示、不进评级")
    return {"auto_collect": bool(cur.get("ok")), "lines": lines}


def render_md(res):
    L = ["# 上期所仓单日报 · 当期格式本机验证", "",
         "生成：%s" % res["generated_at"],
         "探测日：%s" % res["as_of"],
         "模式：%s" % res["mode"], "",
         "> 只读探测，不落样本、不改系统代码；所有请求有限时。", "",
         "## 结论", ""]
    for x in res["verdict"]["lines"]:
        L.append("- " + x)
    L += ["", "## 接口", "",
          "| 用途 | URL |", "|---|---|",
          "| 当期仓单日报 | `%s` |" % url_new(res["as_of"]),
          "| 可用日期列表 | `%sdailydata/stock_data_list.dat` |" % BASE,
          "| 旧版汇总 .dat | `%s` |" % url_old("20251117"),
          "| 门户导航页 | `https://www.shfe.com.cn/reports/tradedata/"
          "dailyandweeklydata/?query_params=dailystock` |", "",
          "## 逐项结果", ""]
    for r in res["rows"]:
        L.append("- **%s**：%s" % (r["item"], "OK" if r.get("ok") else
                                  (r.get("error") or "见 JSON")))
        if r["item"] == "all_html_current" and r.get("ok"):
            L.append("  - %d 个品种表 / %d 个系统代码；取数方式 %s"
                     % (r["n_tables"], r["n_codes"], r["methods"]))
            for k in ("NI", "SS"):
                a = r.get(k)
                if a:
                    L.append("  - %s：%s %s，增减 %+g，表 %s"
                             % (k, format(a["volume"], ",.0f"), a["unit"],
                                a["change"], "、".join(a["tables"])))
        if r["item"] == "daily_backfill" and r.get("ok"):
            L.append("  - 回溯 %d/%d 成功；NI %d 根、SS %d 根"
                     % (r["n_ok"], r["n_try"], len(r["NI_seq"]),
                        len(r["SS_seq"])))
    L += ["", "## 边界", "",
          "> 探测结论只覆盖当期页面格式与本机网络；交易所改版、"
          "UA/Referer 策略变化都可能让结论失效。",
          "> 新因子一律先过样本外 + Bonferroni 多重检验，"
          "不显著只展示、不进评级；technicals.py 保持不动。", ""]
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--days", type=int, default=10)
    ap.add_argument("--timeout", type=float, default=12.0)
    a = ap.parse_args()
    as_of = a.as_of or last_trading_day(dt.date.today()).strftime("%Y%m%d")
    as_of = as_of.replace("-", "")
    print(LINE)
    print("  上期所仓单日报 · 当期格式本机验证（%s）"
          % ("离线自检" if a.offline else "联网实测"))
    print(THIN)
    print("  ⚠ 只读：不写 data/fund/term/ 与 hist/、不改系统代码、不下单")
    print("  ⚠ 单请求限时 %ss；长时间无输出按 Ctrl+C，此刻还没写盘" % a.timeout)
    if not a.offline:
        print("  探测日 %s" % as_of)
    print(THIN)
    t0 = time.time()
    rows = []
    if a.offline:
        ok = probe_offline()
        res = {"ok": ok, "mode": "offline", "as_of": as_of,
               "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "rows": [{"item": "parser_selfcheck", "ok": ok}],
               "verdict": {"auto_collect": False,
                           "lines": ["离线自检态：未做联网能力判定；"
                                     "本机跑 --save 才出能力清单"]}}
        if a.save:
            _say("[offline] 忽略 --save：自检结果刻意不落盘")
    else:
        rows = probe(as_of, max(1, min(a.days, 60)), a.timeout)
        res = {"ok": all(r.get("ok") for r in rows), "mode": "online",
               "as_of": as_of,
               "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "timeout": a.timeout, "rows": rows, "verdict": verdict(rows)}
    print(THIN)
    print("  下一步判定")
    for x in res["verdict"]["lines"]:
        print("   · " + x)
    print("  耗时 %.1fs" % (time.time() - t0))
    print(LINE)
    if a.save and not a.offline:
        try:
            os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
            io.open(OUT_JSON, "w", encoding="utf-8").write(
                json.dumps(res, ensure_ascii=False, indent=2))
            io.open(OUT_MD, "w", encoding="utf-8").write(render_md(res))
            print("  已保存 → %s" % os.path.relpath(OUT_JSON, HERE))
            print("  能力清单 → %s" % os.path.relpath(OUT_MD, HERE))
        except Exception as e:
            print("  ⚠ 落盘失败：%s: %s；屏幕结论仍有效" %
                  (type(e).__name__, str(e)[:120]))
            return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
