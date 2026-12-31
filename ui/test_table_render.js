#!/usr/bin/env node
/* 结构化表格渲染自测（node 环境，最小 DOM 桩）
 *
 * 覆盖：ni.py --table 输出的 <!--NITABLE:{json}--> → 界面真表格
 *   1. 抽取：正文不再残留 JSON / 占位符
 *   2. 渲染：表头列数、行数、状态 chip、今年高亮、达标率进度条、空值 —
 *   3. 手机适配：整行变卡片、两列网格、隐藏表头、不横向滚动
 *   4. 美化 / 原文两种视图都能渲染表格
 *   5. 容错：空输入、坏 JSON、普通文本
 *
 * 运行：node ui/test_table_render.js
 */
const fs = require('fs');
const path = require('path');

const HTML = path.join(__dirname, '..', 'ui', 'static', 'index.html');
const lines = fs.readFileSync(HTML, 'utf8').split('\n');
const a = lines.findIndex(l => l.trim() === '<script>');
const b = lines.findIndex(l => l.trim() === '</script>');
if (a < 0 || b < 0) { console.error('未找到 <script> 段'); process.exit(1); }
/* 去掉末尾的自执行初始化块（会起网络请求），只保留函数定义 */
let src = lines.slice(a + 1, b).join('\n');
const cut = src.search(/\(async function\(\)\{/);
if (cut > 0) src = src.slice(0, cut);

const store = {};
global.localStorage = { getItem: k => store[k] || null, setItem: (k, v) => { store[k] = v; } };
const fake = new Proxy({}, { get: (t, k) => {
  if (k === 'style') return {};
  if (k === 'classList') return { add() {}, remove() {}, contains() { return false; } };
  if (k === 'innerHTML' || k === 'textContent' || k === 'value') return '';
  return () => {};
} });
global.document = {
  getElementById: () => fake, querySelector: () => fake, querySelectorAll: () => [],
  createElement: () => ({ style: {}, textContent: '' }),
  head: { appendChild: () => {} }, body: fake, addEventListener: () => {},
  documentElement: { style: { setProperty: () => {} } }
};
global.window = { innerWidth: 400, addEventListener: () => {}, localStorage: global.localStorage,
  open: () => null, location: {} };
global.navigator = { userAgent: 'node' };

const M = new Function('window', 'document', 'localStorage', 'navigator',
  src + '\n; return {extractTables,renderTable,outHTML,NITBL_CSS,esc,' +
  'get TABLES(){return TABLES;}, set RICH(v){RICH=v;}, get RICH(){return RICH;}};'
)(global.window, global.document, global.localStorage, global.navigator);

let OK = 0, FAIL = 0;
const ck = (n, c) => { if (c) { OK++; console.log('  ✓ ' + n); }
                       else { FAIL++; console.log('  ✗ ' + n); } };

/* 与 ni.py compound --table 的真实结构一致的样例 */
const payload = {
  title: '长期复利目标', rate: 0.1, years: 3, start_year: 2026, cur_year: 2026,
  initial: 28000, columns: ['年份', '期初本金', '追加', '目标权益', '实际权益', '达标率', '状态'],
  rows: [
    { year: 2026, cap_start: 28000, net_add: 0, target_end: 30800, actual_end: 29518,
      attain: 0.542, status: '未达标' },
    { year: 2027, cap_start: 30800, net_add: 10000, target_end: 44880, actual_end: null,
      attain: null, status: '未开始' },
    { year: 2028, cap_start: 44880, net_add: 0, target_end: 49368, actual_end: 60000,
      attain: 1.6, status: '超预期' }
  ]
};
const txt = '标题行\n<!--NITABLE:' + JSON.stringify(payload) + '-->\n尾段';

console.log('== 1. 抽取 ==');
const stripped = M.extractTables(txt);
ck('占位符替换原文', /T0/.test(stripped));
ck('正文不含 JSON', !/NITABLE|\{"year"/.test(stripped));
ck('其余文本保留', /标题行/.test(stripped) && /尾段/.test(stripped));

console.log('== 2. 渲染 ==');
const html = M.renderTable(M.TABLES[0]);
ck('生成真表格', /<table class="nitbl">/.test(html));
ck('表头 7 列', (html.match(/<th>/g) || []).length === 7);
ck('数据 3 行', (html.match(/<tr class="/g) || []).length === 3);
ck('td 带 data-l（手机端用作标签）', (html.match(/data-l="/g) || []).length === 21);
ck('状态 chip：未达标/未开始/超预期',
  /tagy s-lo/.test(html) && /tagy s-no/.test(html) && /tagy s-hi/.test(html));
ck('今年行高亮', /class="is-cur"/.test(html) && /今年/.test(html));
ck('达标率进度条', /class="attn/.test(html) && /width:54%/.test(html));
ck('空值显示 —', /—/.test(html));
ck('追加为 0 标记 is0', /z-add is0/.test(html));
ck('追加非 0 正常显示', /\+10,000/.test(html));
ck('数字千分位', /29,518/.test(html));

console.log('== 3. 手机适配 ==');
ck('手机端不设高度限制（不横向滚）', /max-height:none/.test(M.NITBL_CSS));
ck('手机端隐藏表头', /\.nitbl thead\{display:none\}/.test(M.NITBL_CSS));
ck('手机端两列网格', /grid-template-columns:1fr 1fr/.test(M.NITBL_CSS));
ck('手机端标签取自 data-l', /content:attr\(data-l\)/.test(M.NITBL_CSS));
ck('手机端零追加隐藏', /\.nitbl td\.z-add\{display:none\}/.test(M.NITBL_CSS));

console.log('== 4. 两种视图 ==');
ck('美化视图含表格', /<table class="nitbl">/.test(M.outHTML(txt)));
ck('美化视图无占位符残留', !/T\d+/.test(M.outHTML(txt)));
M.RICH = false;
const plain = M.outHTML(txt);
ck('原文视图含表格', /<table class="nitbl">/.test(plain));
ck('原文视图无占位符残留', !/T\d+/.test(plain));
ck('原文视图保留正文', /标题行/.test(plain) && /尾段/.test(plain));
M.RICH = true;

console.log('== 5. 容错 ==');
ck('空输入不崩', M.outHTML('') === '<div class="blank">（无输出）</div>');
ck('坏 JSON 不崩', M.extractTables('<!--NITABLE:{bad}-->').indexOf('NITABLE') < 0);
ck('普通文本不受影响', M.extractTables('a\nb\n').trim() === 'a\nb');
ck('桌面宽度同样渲染', (global.window.innerWidth = 1200,
  /<table class="nitbl">/.test(M.outHTML(txt))));

console.log('\n表格渲染：通过 ' + OK + '，失败 ' + FAIL);
process.exit(FAIL ? 1 : 0);
