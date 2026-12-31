"""cffex_rank_v2 断言组：用 2026-12-11 截图真实表格结构复现与反向验证。"""
import io, os, sys, unittest
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cffex_rank_v2 as V

# 标准库 HTMLParser 版 table_rows，与系统 fundamentals._Table 同语义
from html.parser import HTMLParser
class _T(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell = [], None, None
    def handle_starttag(self, tag, attrs):
        if tag == "tr": self.row = []
        elif tag in ("td", "th"): self.cell = []
    def handle_data(self, d):
        if self.cell is not None: self.cell.append(d)
    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            if self.row is not None:
                self.row.append("".join(self.cell).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row); self.row = None
def table_rows(h):
    p = _T(); p.feed(h or ""); return p.rows
def num(x):
    try: return float(str(x).replace(",", ""))
    except Exception: return None

HDR = ('<tr><td colspan="4">成交量排名</td>'
       '<td colspan="4">持买单量排名</td>'
       '<td colspan="4">持卖单量排名</td></tr>')
COLS = '<tr>' + ''.join('<td>%s</td>' % c for c in
        ['名次', '会员简称', '成交量', '比上交易日增减'] * 3) + '</tr>'
DATA = [
 ('1','申银万国(代客)','6','1','1','平安期货(代客)','0','0','1','平安期货(代客)','0','-840'),
 ('2','招商期货(代客)','5','5','2','银河期货(代客)','0','0','2','银河期货(代客)','0','-270'),
 ('3','中信建投(代客)','1','1','3','中信建投(代客)','0','0','3','中信建投(代客)','0','0'),
 ('11','长安期货(代客)','0','-9','11','长安期货(代客)','0','-144','11','长安期货(代客)','0','0'),
]
BODY = ''.join('<tr>' + ''.join('<td>%s</td>' % c for c in r) + '</tr>' for r in DATA)
HTML = '<table>' + HDR + COLS + BODY + '</table>'

class T(unittest.TestCase):
    def test_12rows_three_sections(self):
        out = V.parse_cffex_rank_v2(HTML, table_rows, num)
        self.assertEqual(len(out), 12)
        self.assertEqual(Counter(x['section'] for x in out),
                         {'volume': 4, 'long': 4, 'short': 4})
    def test_first_and_last_values(self):
        out = V.parse_cffex_rank_v2(HTML, table_rows, num)
        self.assertEqual(out[0], {'member': '申银万国(代客)', 'section': 'volume',
                                  'symbol': '', 'volume': 6.0, 'change': 1.0})
        self.assertEqual(out[-1], {'member': '长安期货(代客)', 'section': 'short',
                                   'symbol': '', 'volume': 0.0, 'change': 0.0})
    def test_negative_change_kept(self):
        out = V.parse_cffex_rank_v2(HTML, table_rows, num)
        self.assertTrue(any(x['change'] == -840.0 for x in out))
        self.assertTrue(any(x['change'] == -144.0 for x in out))
    def test_no_header_rows(self):
        out = V.parse_cffex_rank_v2(HTML, table_rows, num)
        self.assertFalse(any('合计' in x['member'] or '简称' in x['member']
                             for x in out))
    def test_missing_header_returns_empty(self):
        self.assertEqual(V.parse_cffex_rank_v2('<table>' + COLS + BODY + '</table>',
                                               table_rows, num), [])
    def test_empty_html(self):
        self.assertEqual(V.parse_cffex_rank_v2('', table_rows, num), [])
    def test_old_parser_loses_two_thirds(self):
        """反向复现：旧口径把三组压成一组，还把名次当成 volume。"""
        # 模拟 fundamentals.parse_cffex_rank 的取数逻辑
        rows = table_rows(HTML)
        old = []
        section = ''
        for row in rows:
            joined = ' '.join(row)
            if '持买单量' in joined: section = 'long'
            elif '持卖单量' in joined: section = 'short'
            elif '成交量' in joined: section = 'volume'
            if len(row) < 3: continue
            nums = [num(c) for c in row if num(c) is not None]
            name = next((c for c in row if c and num(c) is None), '')
            if not name or len(nums) < 2: continue
            if any(k in name for k in ('会员','名次','合计','简称')): continue
            old.append({'member': name, 'section': section,
                        'volume': nums[0], 'change': nums[1]})
        self.assertEqual(len(old), 4)
        self.assertEqual(old[0]['volume'], 1.0)  # 名次 1，不是成交量 6
        self.assertEqual(len(V.parse_cffex_rank_v2(HTML, table_rows, num)), 12)
    def test_business_boundary_documented(self):
        src = io.open(os.path.join(HERE, 'cffex_rank_v2.py'), encoding='utf-8').read()
        self.assertIn('金融期货', src)
        self.assertIn('不产生业务增量', src)
        self.assertIn('未接入系统主链', src)

if __name__ == '__main__':
    unittest.main(verbosity=2)
