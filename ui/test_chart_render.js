#!/usr/bin/env node
/* 结构化图表渲染自测（node 环境，最小 DOM 桩）
 *
 * 覆盖：--chart 输出的 <!--NICHART:{json}--> → 界面真图表（SVG）
 *   1. 抽取：正文不再残留 JSON / 占位符
 *   2. 折线图：路径、末点、基准线、图例、meta
 *   3. 柱状图：正负分色、零轴、柱体
 *   4. 手机适配：窄屏缩小尺寸/减少刻度、宽度 100% 不横滑
 *   5. 美化 / 原文两种视图都渲染
 *   6. 容错：空数据、全 null、坏 JSON、单点、非法类型
 *
 * 运行：node ui/test_chart_render.js
 */
const fs = require('fs');
const path = require('path');

const HTML = path.join(__dirname, '..', 'ui', 'static', 'index.html');
const lines = fs.readFileSync(HTML, 'utf8').split('\n');
const a = lines.findIndex(l => l.trim() === '<script>');
const b = lines.findIndex(l => l.trim() === '</script>');
if (a < 0 || b < 0) { console.error('未找到 <script> 段'); process.exit(1); }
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
  createElement: () => ({ style: {}, textContent: '', innerHTML: '', remove() {} }),
  head: { appendChild: () => {} }, body: fake, addEventListener: () => {},
  documentElement: { style: { setProperty: () => {} } }
};
global.window = { innerWidth: 400, addEventListener: () => {}, localStorage: global.localStorage,
  open: () => null, location: {} };
global.navigator = { userAgent: 'node' };

const M = new Function('window', 'document', 'localStorage', 'navigator',
  src + '\n; return {extractCharts,renderChart,drawChart,chartFallback,' +
  'chartStaticHTML,outHTML,NICHRT_CSS,esc,fmtY,' +
  'get CHARTS(){return CHARTS;}, set RICH(v){RICH=v;}, get RICH(){return RICH;}};'
)(global.window, global.document, global.localStorage, global.navigator);

let OK = 0, FAIL = 0;
const ck = (n, c) => { if (c) { OK++; console.log('  ✓ ' + n); }
                       else { FAIL++; console.log('  ✗ ' + n); } };
/* 最小图表容器桩：给 drawChart 一个可写 innerHTML 和可测宽度 */
function box(w) {
  const o = { _h: '', clientWidth: w, style: {}, className: '',
    getAttribute: () => '', removeAttribute: () => {} };
  Object.defineProperty(o, 'innerHTML', { get() { return o._h; }, set(v) { o._h = v; } });
  return o;
}

/* 与 ni.py curve --chart 真实结构一致 */
const lineP = {
  type: 'line', title: '资金曲线', unit: '元',
  labels: ['2026-07-14', '2026-07-20', '2026-08-02', '2026-09-01', '2026-10-08'],
  series: [{ name: '权益', values: [28353.4, 30897.0, 29584.2, 31007.8, 29508.4] }],
  baseline: { value: 28000, label: '本金' },
  meta: [['样本', '26 笔'], ['最大回撤', '-11.65%']]
};
const barP = {
  type: 'bar', title: '月度净利', unit: '元',
  labels: ['2026-07', '2026-08', '2026-09', '2026-10'],
  values: [5400.8, -3816.6, 1710.8, -1786.6], zero: true,
  meta: [['亏损月份', '2 / 4']]
};
const twoP = {
  type: 'line', title: '复利目标 vs 实际', unit: '元',
  labels: ['2026', '2027', '2028'],
  series: [{ name: '目标权益', values: [30800, 33880, 37268] },
           { name: '实际权益', values: [29518, null, null] }],
  baseline: { value: 28000, label: '起始本金' }, meta: [['年化', '10.0%']]
};

console.log('== 1. 抽取 ==');
const t1 = '头部\n<!--NICHART:' + JSON.stringify(lineP) + '-->\n尾部';
const st1 = M.extractCharts(t1);
ck('占位符替换原文', /C0/.test(st1));
ck('正文不含 JSON', !/NICHART|"series"/.test(st1));
ck('其余文本保留', /头部/.test(st1) && /尾部/.test(st1));
ck('与表格机制互不干扰', M.extractCharts('<!--NITABLE:{"a":1}-->').indexOf('NITABLE') >= 0);

console.log('== 2. 折线图 ==');
const b1 = box(640); M.drawChart(b1, lineP); const h1 = b1.innerHTML;
ck('生成 svg', /<svg class="nc-svg"/.test(h1));
ck('折线路径', /<path d="M[\d.]+ [\d.]+ L/.test(h1));
ck('面积填充（首系列）', /opacity="0\.10"/.test(h1));
ck('末点标记', /<circle/.test(h1));
ck('基准线（本金，虚线）', /stroke-dasharray="5 3"/.test(h1) && /本金/.test(h1));
ck('y 轴刻度', (h1.match(/text-anchor="end"/g) || []).length >= 4);
ck('x 轴标签', /2026-10-08|10-08/.test(h1));
ck('meta 渲染', /最大回撤/.test(h1) && /-11\.65%/.test(h1));
ck('标题与单位', /资金曲线/.test(h1) && /单位：元/.test(h1));
ck('单系列不显示图例', !/nc-lg/.test(h1));

console.log('== 3. 双系列（目标 vs 实际） ==');
const b3 = box(640); M.drawChart(b3, twoP); const h3 = b3.innerHTML;
ck('两条折线（不含面积）', (h3.match(/fill="none" stroke=/g) || []).length === 2);
ck('图例出现', /nc-lg/.test(h3) && /目标权益/.test(h3) && /实际权益/.test(h3));
ck('null 断点不崩且断线', !/NaN/.test(h3) && /stroke="var\(--ok\)"/.test(h3));
ck('null 值不产出 NaN', !/NaN/.test(h3));

console.log('== 4. 柱状图 ==');
const b4 = box(640); M.drawChart(b4, barP); const h4 = b4.innerHTML;
const rects = h4.match(/<rect/g) || [];
ck('4 根柱子', rects.length === 4);
/* 国内习惯：正/涨=红 var(--up)，负/跌=绿 var(--down)。
   v2.19.0 之前是 var(--ok)(绿) / #f85149(红)，与 CSS 注释相反。 */
ck('正值用红色 var(--up)', /fill="var\(--up\)"/.test(h4));
ck('负值用绿色 var(--down)', /fill="var\(--down\)"/.test(h4));
ck('不再使用旧的绿涨红跌分色',
   !/fill="var\(--ok\)"/.test(h4) && !/fill="#f85149"/.test(h4));
ck('正负柱色互不相同', (function(){
  const cs = (h4.match(/fill="var\(--(?:up|down)\)"/g) || []);
  return cs.indexOf('fill="var(--up)"') >= 0 &&
         cs.indexOf('fill="var(--down)"') >= 0; })());
ck('零轴', /stroke="var\(--dim\)" stroke-width="1\.2"/.test(h4));
/* 离屏/新窗口导出没有 body.light，必须自带涨跌色变量，否则柱子丢色 */
const popSrc = lines.slice(lines.findIndex(l => l.indexOf('function popoutResult') >= 0),
                           lines.findIndex(l => l.indexOf('function popoutResult') >= 0) + 40).join('\n');
ck('导出窗口 :root 定义 --up', /';--up:'/.test(popSrc));
ck('导出窗口 :root 定义 --down', /';--down:'/.test(popSrc));

console.log('== 4b. 参考线（技术评级每日综合总分） ==');
const dailyP = {
  type: 'bar', title: '每日综合总分 · NI', unit: '分',
  labels: ['2026-10-13', '2026-10-14', '2026-10-15', '2026-10-16', '2026-10-19'],
  values: [-51.9, -52.2, -35.7, -39.9, -35.7], zero: true,
  guides: [{ value: 20, label: '看多 +20', color: '#d29922' },
           { value: -20, label: '看空 -20', color: '#a371f7' },
           { value: null, label: '脏值' }],
  meta: [['口径', '按当日收盘重算']]
};
const b4b = box(640); M.drawChart(b4b, dailyP); const h4b = b4b.innerHTML;
ck('每日总分 5 根柱子', (h4b.match(/<rect/g) || []).length === 5);
ck('两条多空参考线', (h4b.match(/stroke-dasharray="4 4"/g) || []).length === 2);
ck('参考线标签可见', /看多 \+20/.test(h4b) && /看空 -20/.test(h4b));
ck('参考线用指定颜色', /stroke="#d29922"/.test(h4b) && /stroke="#a371f7"/.test(h4b));
const gl = (h4b.match(/<line[^>]*stroke="#d29922"[^>]*\/>/g) || [])[0] || '';
ck('脏值参考线跳过且不产出 NaN',
   (h4b.match(/stroke-dasharray="4 4"/g) || []).length === 2 &&
   !/NaN/.test(h4b) && /y1="\d+(\.\d+)?"/.test(gl));
ck('不传 guides 的旧图不受影响', !/stroke-dasharray="4 4"/.test(h4));
ck('参考线标签在柱体之后（不被遮挡）',
   h4b.lastIndexOf('看多 +20') > h4b.lastIndexOf('<rect'));
ck('标签带背景描边', /paint-order:stroke/.test(h4b));
ck('meta 口径渲染', /按当日收盘重算/.test(h4b));

console.log('== 5. 手机适配 ==');
const b5 = box(360); M.drawChart(b5, lineP); const h5 = b5.innerHTML;
const vb5 = (h5.match(/viewBox="0 0 (\d+) (\d+)"/) || [])[1];
const vb1 = (h1.match(/viewBox="0 0 (\d+) (\d+)"/) || [])[1];
ck('窄屏按容器宽度绘制', +vb5 === 360 && +vb1 === 640);
const hh5 = +(h5.match(/viewBox="0 0 \d+ (\d+)"/) || [])[1];
const hh1 = +(h1.match(/viewBox="0 0 \d+ (\d+)"/) || [])[1];
ck('窄屏降低高度', hh5 < hh1);
ck('窄屏减少刻度', ((h5.match(/stroke-dasharray="2 3"/g) || []).length) <
                   ((h1.match(/stroke-dasharray="2 3"/g) || []).length));
ck('窄屏减少 x 标签', ((h5.match(/text-anchor="middle"/g) || []).length) <=
                     ((h1.match(/text-anchor="middle"/g) || []).length));
ck('宽度 100%（不横向滚动）', /\.nc-svg\{display:block;width:100%/.test(M.NICHRT_CSS));
ck('容器 overflow 受限', /overflow:hidden/.test(M.NICHRT_CSS));
ck('日期标签省略年份（窄屏可读性）', /10-08/.test(h5));

console.log('== 6. 两种视图 ==');
const txt6 = '头\n<!--NICHART:' + JSON.stringify(barP) + '-->\n尾';
ck('美化视图含图表容器', /class="nichart"/.test(M.outHTML(txt6)));
ck('美化视图无占位符残留', !/C\d+/.test(M.outHTML(txt6)));
M.RICH = false;
const plain = M.outHTML(txt6);
ck('原文视图含图表', /class="nichart"/.test(plain));
ck('原文视图无占位符残留', !/C\d+/.test(plain));
ck('原文视图保留正文', /头/.test(plain) && /尾/.test(plain));
M.RICH = true;
ck('表格与图表可共存', /class="nichart"/.test(M.outHTML(
  '<!--NICHART:' + JSON.stringify(barP) + '-->\n<!--NITABLE:{"columns":["a"],"rows":[[1]]}-->')));

console.log('== 7. 容错 ==');
const be = box(640);
M.drawChart(be, { type: 'line', title: '空', labels: [], series: [] });
ck('空数据不崩', /无数据/.test(be.innerHTML));
const bn = box(640);
M.drawChart(bn, { type: 'line', title: '全空', labels: ['a', 'b'],
                  series: [{ name: 'x', values: [null, null] }] });
ck('全 null 不崩', /无数据/.test(bn.innerHTML) && !/NaN/.test(bn.innerHTML));
const bs = box(640);
M.drawChart(bs, { type: 'line', title: '单点', labels: ['a'],
                  series: [{ name: 'x', values: [5] }] });
ck('单点不崩且居中', /<circle/.test(bs.innerHTML) && !/NaN/.test(bs.innerHTML));
ck('坏 JSON 不崩', M.extractCharts('<!--NICHART:{bad}-->').indexOf('NICHART') < 0);
ck('非法类型被忽略', M.extractCharts('<!--NICHART:{"type":"pie"}-->').indexOf('NICHART') < 0);
ck('空输入不崩', M.outHTML('') === '<div class="blank">（无输出）</div>');
ck('缺失 series 字段不崩', (function() {
  const bb = box(640); M.drawChart(bb, { type: 'line', title: 'm', labels: ['a', 'b'] });
  return /无数据/.test(bb.innerHTML); })());
ck('离屏静态渲染可用（新窗口）', /<svg/.test(M.chartStaticHTML(barP, 640)) ||
   /无数据/.test(M.chartStaticHTML(barP, 640)));

console.log('== 8. 数值格式 ==');
ck('万位缩写', M.fmtY(29518).indexOf('万') > 0);
ck('千位原样', M.fmtY(1500) === '1,500');
ck('空值显示 —', M.fmtY(null) === '—');

console.log('== 9. 全历史横向滚动 ==');
const allP = {
  type: 'bar', title: '每日综合总分 · NI', unit: '分',
  labels: Array.from({length: 300}, (_, i) => '2025-' + String(i + 1).padStart(3, '0')),
  values: Array.from({length: 300}, (_, i) => Math.sin(i / 9) * 40),
  zero: true, scroll: {bar_px: 14},
  guides: [{value: 20, label: '看多 +20', color: '#d29922'}],
  meta: [['根数', '300'], ['缓存', '命中（重算 0 根 / 复用 300 根）']]
};
const b9 = box(360); M.drawChart(b9, allP); const h9 = b9.innerHTML;
ck('滚动容器存在', /class="nc-sw"/.test(h9));
ck('提示条说明可左右滑动', /左右滑动/.test(h9));
ck('两端跳转按钮', /ncScroll\(this,0\)/.test(h9) && /ncScroll\(this,1\)/.test(h9));
ck('画布按柱数铺开（远宽于容器）',
   (+(h9.match(/viewBox="0 0 (\d+)/) || [])[1] || 0) > 660);
ck('固定 y 轴范围不随滚动跑掉', /class="nc-yfix"/.test(h9));
ck('参考线仍贯穿全宽', /stroke-dasharray="4 4"/.test(h9));
ck('普通柱图不带滚动容器',
   !/nc-sw/.test((function(){ const b = box(360); M.drawChart(b, barP); return b.innerHTML; })()));
ck('x 标签按宽度抽稀不糊成一片',
   ((h9.match(/text-anchor="middle"/g) || []).length) <= 80);
ck('CSS 里滚动容器 overflow-x:auto', /\.nc-sw\{overflow-x:auto/.test(M.NICHRT_CSS));
ck('CSS 里滚动 svg 不被 width:100% 压回一屏',
   /\.nc-sw \.nc-svg\{width:auto/.test(M.NICHRT_CSS));

console.log('\n图表渲染：通过 ' + OK + '，失败 ' + FAIL);
process.exit(FAIL ? 1 : 0);
