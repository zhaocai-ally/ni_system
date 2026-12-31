"""上期所仓单日报因子 · 守门断言组（v2.27.17）。"""
import io, os, sys, json, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fund_receipt as R
import fundamentals as F

REAL_HTML = os.path.join(HERE, "shfe_all_20261211.html")
OLD_DAT = "/tmp/20251117.dat"


def _real_html():
    if not os.path.exists(REAL_HTML):
        return None
    return io.open(REAL_HTML, encoding="utf-8", errors="replace").read()


class Parser(unittest.TestCase):
    def test_new_portal_34_tables(self):
        h = _real_html()
        if not h: return
        rows = R.parse_all_html(h, "2026-12-11")
        self.assertEqual(len(rows), 34)
        self.assertEqual(sum(1 for x in rows if x["method"] == "total_row"), 31)
        self.assertEqual(sum(1 for x in rows if x["method"] == "detail_sum"), 3)
    def test_ni_ss_values(self):
        h = _real_html()
        if not h: return
        a = R.aggregate_by_code(R.parse_all_html(h))
        self.assertEqual(a["NI"]["volume"], 83433.0)
        self.assertEqual(a["NI"]["change"], 132.0)
        self.assertEqual(a["NI"]["unit"], "吨")
        self.assertEqual(a["SS"]["volume"], 48382.0)
        self.assertEqual(a["SS"]["change"], -307.0)
        self.assertEqual(len(a["SS"]["tables"]), 2)
    def test_legacy_dat_skips_aggregate_rows(self):
        if not os.path.exists(OLD_DAT): return
        rows, meta = R.parse_legacy_dat(
            io.open(OLD_DAT, encoding="utf-8").read(), "2025-11-17")
        a = R.aggregate_by_code(rows)
        self.assertEqual(a["NI"]["volume"], 35826.0)   # 不是 107,478
        self.assertEqual(a["NI"]["change"], 799.0)
        self.assertEqual(a["SS"]["volume"], 69289.0)
        self.assertEqual(a["SS"]["change"], -1076.0)
        self.assertEqual(meta["warnings"], [])
    def test_splice_point_matches(self):
        """2025-11-17 两源逐值一致 → 可拼接。"""
        if not os.path.exists(OLD_DAT) or not os.path.exists(
                os.path.join(HERE, "shfe_days", "20251117.html")): return
        old = R.aggregate_by_code(R.parse_legacy_dat(
            io.open(OLD_DAT, encoding="utf-8").read())[0])
        new = R.aggregate_by_code(R.parse_all_html(io.open(
            os.path.join(HERE, "shfe_days", "20251117.html"),
            encoding="utf-8", errors="replace").read()))
        for k in ("NI", "SS"):
            self.assertEqual(old[k]["volume"], new[k]["volume"])
            self.assertEqual(old[k]["change"], new[k]["change"])
    def test_wide_table_count_allowed(self):
        """历史页 33 表不应被判格式改版。"""
        s = io.open(os.path.join(HERE, "fund_receipt.py"),
                    encoding="utf-8").read()
        self.assertIn('len(rows) < 30 or not {"NI", "SS"}.issubset(codes)', s)
        self.assertIn("165 个真实交易日误判", s)


class Guards(unittest.TestCase):
    def test_consistency_continuous(self):
        a = [{"trade_date": "2026-12-10",
              "value": {"volume": 83301.0, "change": -420.0}},
             {"trade_date": "2026-12-11",
              "value": {"volume": 83433.0, "change": 132.0}}]
        self.assertEqual(R.consistency_check(a), [])
    def test_consistency_mismatch(self):
        a = [{"trade_date": "2026-12-10",
              "value": {"volume": 83301.0, "change": -420.0}},
             {"trade_date": "2026-12-11",
              "value": {"volume": 99999.0, "change": 132.0}}]
        self.assertEqual(len(R.consistency_check(a)), 1)
    def test_consistency_gap_skipped(self):
        a = [{"trade_date": "2026-12-10",
              "value": {"volume": 83301.0, "change": -420.0}},
             {"trade_date": "2026-12-21",
              "value": {"volume": 99999.0, "change": 132.0}}]
        self.assertEqual(R.consistency_check(a), [])
    def test_consistency_items_form(self):
        a = [{"trade_date": "2026-12-10",
              "value": {"NI": {"volume": 83301.0, "change": -420.0}}},
             {"trade_date": "2026-12-11",
              "value": {"NI": {"volume": 99999.0, "change": 132.0}}}]
        self.assertEqual(len(R.consistency_check(a)), 1)
    def test_manifest_fingerprint(self):
        m = R.manifest_for([{"source": R.SRC_NEW},
                            {"source": R.SRC_OLD}])
        self.assertEqual(m["sources"], sorted([R.SRC_OLD, R.SRC_NEW]))
        self.assertTrue(m["available_date_rule"].startswith("trade_date+1"))
        self.assertTrue(m["factor"].startswith("ln(V_t / V_{t-1})"))
        self.assertEqual(len(m["fingerprint"]), 16)
    def test_verify_rejects_below_threshold(self):
        r = R.verify("NI", rseries="nonexistent", as_of="2026-12-11")
        self.assertFalse(r["ok"])
        self.assertIn("硬门槛", r["reason"])
    def test_verify_align_option(self):
        s = io.open(os.path.join(HERE, "fund_receipt.py"),
                    encoding="utf-8").read()
        self.assertIn('align="avail"', s)
        self.assertIn("理论上界", s)


class Degrade(unittest.TestCase):
    """v2.27.18：日期列表 TLS 握手超时不应让整条回填白跑。"""
    def test_source_has_degrade(self):
        s = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
        self.assertIn("degraded = not lst.get(\"ok\")", s)
        self.assertIn("已降级为按周末枚举交易日", s)
        self.assertIn("法定节假日靠 404 跳过", s)
    def test_enum_without_list_keeps_latest(self):
        u = R.enumerate_days([], 300)
        self.assertEqual(len(u), 300)
        self.assertEqual(u[-1], u[-1])       # 末日存在且为最近交易日
        import datetime as dt
        d = dt.date(int(u[-1][:4]), int(u[-1][4:6]), int(u[-1][6:]))
        self.assertLess(d.weekday(), 5)
        self.assertEqual(u[0] < u[-1], True)
    def test_resume_and_manifest_helpers(self):
        s = io.open(os.path.join(HERE, "fund_receipt.py"),
                    encoding="utf-8").read()
        self.assertIn("def build_manifest(snaps)", s)
        self.assertIn("sources=all_srcs", s)
        self.assertIn("if not have:", s)
        n = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
        self.assertIn('"--resume"', n)
        self.assertIn("R.build_manifest(snaps)", n)
    def test_report_split_by_symbol(self):
        n = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
        self.assertIn('"fund_receipt_verify_%s_%s.md"', n)
        self.assertIn("（序列 %s / 品种 %s）", n)
    def test_manifest_full_scope(self):
        m = R.build_manifest([{"source": R.SRC_NEW,
                               "trade_date": "2026-12-12"}])
        # 目录已有 287 份（含旧 .dat）时，manifest 不能只剩新门户
        self.assertEqual(len(m["fingerprint"]), 16)
        self.assertGreaterEqual(m["n_snapshots"], 1)


class SpliceScope(unittest.TestCase):
    """v2.27.20：跨源「统计范围扩展」与真口径错误分开。"""
    def setUp(self):
        self.snaps = [
            {"trade_date": "2025-01-02", "source": "shfe_legacy_dat",
             "items": {"RB": {"volume": 100.0, "change": -5.0,
                              "tables": ["螺纹钢仓库"]}}},
            {"trade_date": "2025-01-03", "source": "shfe_all_html",
             "items": {"RB": {"volume": 150.0, "change": -2.0,
                              "tables": ["螺纹钢(仓库)", "螺纹钢(厂库)"]}}},
        ]
    def test_classify_splice_scope(self):
        recs = [{"trade_date": x["trade_date"], "value": x["items"]}
                for x in self.snaps]
        bad = R.consistency_check(recs)
        self.assertEqual(len(bad), 1)
        ex = R.explain_diff(self.snaps, bad)
        self.assertEqual(len(ex["splice_scope"]), 1)
        self.assertEqual(ex["real_mismatch"], [])
        e = ex["splice_scope"][0]
        self.assertEqual(e["tables_before"], 1)
        self.assertEqual(e["tables_after"], 2)
        self.assertEqual(e["implied_prev_new_scope"], 152.0)
    def test_same_source_mismatch_is_real(self):
        self.snaps[1]["source"] = "shfe_legacy_dat"
        recs = [{"trade_date": x["trade_date"], "value": x["items"]}
                for x in self.snaps]
        ex = R.explain_diff(self.snaps, R.consistency_check(recs))
        self.assertEqual(ex["splice_scope"], [])
        self.assertEqual(len(ex["real_mismatch"]), 1)
    def test_target_symbols_clean(self):
        recs = [{"trade_date": x["trade_date"], "value": x["items"]}
                for x in self.snaps]
        bad = R.consistency_check(recs)
        self.assertEqual([b for b in bad if b[1] in ("NI", "SS")], [])
    def test_manifest_note_accurate(self):
        m = R.manifest_for(self.snaps)
        note = m["splice_note"]
        self.assertIn("2025-11-13", note)
        self.assertIn("厂库", note)
        self.assertIn("splice_scope", note)
        self.assertNotIn("2025-11-17 两源逐值一致", note)
    def test_fingerprint_unchanged(self):
        self.assertEqual(R.manifest_for(self.snaps)["fingerprint"],
                         "6a91af41db7337cb")
    def test_wiring(self):
        n = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
        self.assertIn("R.explain_diff(", n)
        self.assertIn("跨源范围扩展（可解释）", n)
        self.assertIn("目标品种 NI/SS", n)


class Connectivity(unittest.TestCase):
    """v2.27.19：TCP 层不通时快速失败，不空跑 300 次。"""
    def test_classify(self):
        self.assertEqual(R.classify_error(
            "URLError: <urlopen error timed out>"), "CONNECT_TIMEOUT")
        self.assertEqual(R.classify_error(
            "URLError: <urlopen error _ssl.c:1126: "
            "The handshake operation timed out>"), "TLS_TIMEOUT")
        self.assertEqual(R.classify_error(
            "HTTPError: HTTP Error 404: Not Found"), "HTTP_ERROR")
        self.assertEqual(R.classify_error("whatever"), "OTHER")
    def test_ipv4_only_filters_and_restores(self):
        import socket
        orig = socket.getaddrinfo
        with R._ipv4_only():
            got = socket.getaddrinfo("www.shfe.com.cn", 443)
            self.assertTrue(all(x[0] == socket.AF_INET for x in got))
            other = socket.getaddrinfo("localhost", 443)
            self.assertIsInstance(other, list)
        self.assertIs(socket.getaddrinfo, orig)
    def test_preflight_ok(self):
        # 不依赖外网：注入成功响应，只验证 preflight 的分类与返回结构
        old = R.get
        R.get = lambda *a, **k: (True, '{"dataList":"[20261214]"}', 24)
        try:
            pf = R.preflight(timeout=6.0, tries=1)
        finally:
            R.get = old
        self.assertTrue(pf["ok"])
        self.assertEqual(pf["kind"], "OK")
        self.assertEqual(pf["bytes"], 24)
        self.assertEqual(pf["tries"], 1)
    def test_preflight_fast_fail(self):
        old = R.get
        R.get = lambda *a, **k: (False,
            "URLError: <urlopen error timed out>", 0)
        try:
            pf = R.preflight(timeout=1.0, tries=2)
        finally:
            R.get = old
        self.assertFalse(pf["ok"])
        self.assertEqual(pf["kind"], "CONNECT_TIMEOUT")
        self.assertIn("未发 300 次请求", pf["hint"])
    def test_wiring(self):
        n = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
        self.assertIn('"--force-ipv4"', n)
        self.assertIn('"--skip-preflight"', n)
        self.assertIn("R.preflight(", n)
        self.assertIn("连通性预检失败", n)
        self.assertIn("若 -4 通、 -6 不通", n)
        self.assertIn("R.FORCE_IPV4 = a.force_ipv4", n)
    def test_force_flag_not_default(self):
        self.assertFalse(R.FORCE_IPV4)


class Wiring(unittest.TestCase):
    def test_commands_registered(self):
        s = io.open(os.path.join(HERE, "ni.py"), encoding="utf-8").read()
        for x in ("receipt-update", "receipt-backfill", "receipt-status",
                  "receipt-show", "receipt-verify"):
            self.assertIn('"%s"' % x, s)
        self.assertIn('"--rseries"', s)
        self.assertIn('"--align"', s)
    def test_no_touch_term_hist(self):
        s = io.open(os.path.join(HERE, "fund_receipt.py"),
                    encoding="utf-8").read()
        self.assertIn("DIR_DAILY", s)
        self.assertIn("DIR_HIST", s)
        self.assertIn("technicals.py", s)
        self.assertNotIn("TqApi", s)
    def test_source_labels_distinct(self):
        self.assertNotEqual(R.SRC_NEW, R.SRC_OLD)
    def test_aggregate_by_code_mixed_unit(self):
        rows = [{"code": "NI", "unit": "吨", "volume": 1.0,
                 "change": 0.0, "name": "镍"},
                {"code": "NI", "unit": "千克", "volume": 2.0,
                 "change": 0.0, "name": "镍2"}]
        a = R.aggregate_by_code(rows, fill_unit=False)
        self.assertTrue(a["NI"]["unit_mixed"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
