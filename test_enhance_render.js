#!/usr/bin/env node
/* 结果增强层自测（node 环境，最小 DOM 桩）
 *
 * 覆盖（对所有命令输出通用）：
 *   1. 卡片图标/语义色：按标题关键字自动匹配
 *   2. 判定徽章：结论行自动识别（可做 / 拦截 / 注意）
 *   3. KPI 网格：概览类标题下「标签 数值」→ KPI 卡片，且不再重复渲染成网格
 *   4. 桌面端多卡片双列；有图/表时不双列（防表格被挤窄）
 *   5. 手机端不触发双列
 *   6. 原文视图（RICH=false）不受增强影响
 *   7. 容错：空输入 / 无标题 / 纯表格 / 坏输入
 *
 * 运行：node ui/test_enhance_render.js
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
  if (k === 'classList') return { add() {}, remove() {}, toggle() {}, contains() { return false; } };
  if (k === 'innerHTML' || k === 'textContent' || k === 'value') return '';
  return () => {};
} });
global.document = {
  getElementById: () => fake, querySelector: () => fake, querySelectorAll: () => [],
  createElement: () => ({ style: {}, textContent: '' }),
  head: { appendChild: () => {} }, body: fake, addEventListener: () => {},
  documentElement: { style: { setProperty: () => {} } }
};
let W = 1440;
global.window = { get innerWidth(){ return W; }, addEventListener: () => {},
  localStorage: global.localStorage, matchMedia: () => ({ matches: false }),
  performance: { now: () => Date.now() }, requestAnimationFrame: () => {} };
global.requestAnimationFrame = () => {};

const ctx = {};
const vm = require('vm');
vm.createContext(ctx);
ctx.document = global.document; ctx.window = global.window;
ctx.localStorage = global.localStorage; ctx.requestAnimationFrame = () => {};
ctx.performance = { now: () => Date.now() };
ctx.console = console; ctx.Math = Math; ctx.JSON = JSON; ctx.URL = { createObjectURL: () => 'blob:x', revokeObjectURL(){} };
try { vm.runInContext(src, ctx); } catch (e) { console.error('脚本执行失败：', e.message); process.exit(1); }

let pass = 0, fail = 0;
function ok(name, cond, extra) {
  if (cond) { pass++; console.log('  ✓ ' + name); }
  else { fail++; console.log('  ✗ ' + name + (extra ? '  → ' + extra : '')); }
}
const H = s => ctx.renderRich(s);
/* const 声明不挂到 context 上，需用表达式取值/赋值 */
const ev = expr => vm.runInContext(expr, ctx);

console.log('\n[1] 卡片图标与语义色');
ok('风控类 → 🛡/stop', ctx.cardMeta('风控拦截').ic === '🛡' && ctx.cardMeta('风控拦截').tone === 'stop',
   JSON.stringify(ctx.cardMeta('风控拦截')));
ok('账户类 → 💰/acc', ctx.cardMeta('账户状态').ic === '💰' && ctx.cardMeta('账户状态').tone === 'acc');
ok('警告类 → ⚠/warn', ctx.cardMeta('注意事项').ic === '⚠' && ctx.cardMeta('注意事项').tone === 'warn',
   JSON.stringify(ctx.cardMeta('注意事项')));
ok('缓存/数据类 → 🗄/acc', ctx.cardMeta('数据新鲜度').ic === '🗄', JSON.stringify(ctx.cardMeta('数据新鲜度')));
ok('未知标题兜底 ▸/acc', ctx.cardMeta('随便什么').ic === '▸' && ctx.cardMeta('随便什么').tone === 'acc');
ok('回测类 → 📊', ctx.cardMeta('回测绩效').ic === '📊');

console.log('\n[2] 判定徽章');
const v1 = ctx.scanVerdict(['⛔ 不可做：1 手沪镍需保证金 23,048 元，超过账户 40% 上限']);
ok('拦截 → no 类', v1 && v1.cls === 'no' && v1.ic === '⛔', JSON.stringify(v1));
const v2 = ctx.scanVerdict(['✓ 可做：风险 860 元，占权益 2.9%']);
ok('可做 → ok 类', v2 && v2.cls === 'ok', JSON.stringify(v2));
const v3 = ctx.scanVerdict(['⚠ 注意：ATR 库已陈旧 22 天']);
ok('注意 → warn 类', v3 && v3.cls === 'warn', JSON.stringify(v3));
ok('超长说明行不算结论', ctx.scanVerdict(['这是一段非常长的解释文字'.repeat(6)]) === null);
/* 回归：否定式曾被误判。"未触发熔断" 是好事，不能因含"熔断"就判红 */
ok('未触发熔断 → ok（不是 no）', (function(){ const v = ctx.scanVerdict(['✓ 未触发熔断，可正常交易']); return v && v.cls === 'ok'; })(),
   JSON.stringify(ctx.scanVerdict(['✓ 未触发熔断，可正常交易'])));
ok('熔断已触发 → no', (function(){ const v = ctx.scanVerdict(['⛔ 熔断已触发：连亏 2 笔']); return v && v.cls === 'no'; })());
ok('未达标 → no', (function(){ const v = ctx.scanVerdict(['未达标：收益率低于目标']); return v && v.cls === 'no'; })());
ok('无违规 → ok', (function(){ const v = ctx.scanVerdict(['无违规记录']); return v && v.cls === 'ok'; })());
ok('无结论返回 null', ctx.scanVerdict(['普通数据行  123']) === null);
const v4 = ctx.scanVerdict(['前面一段普通文字', '⛔ 不可做']);
ok('带符号的优先（即使靠后）', v4 && v4.cls === 'no', JSON.stringify(v4));

console.log('\n[3] KPI 提取');
const kpiLines = ['当前权益      29,518.00 元', '初始本金      28,000.00 元',
                  '累计盈亏      1,508.40 元', '收益率        5.39%', '交易笔数      26 笔'];
const k = ctx.tryKPI(kpiLines);
ok('抽出 5 个 KPI', k && k.items.length === 5, k ? String(k.items.length) : 'null');
ok('标签正确', k && k.items[0].k === '当前权益' && k.items[0].num === 29518, k ? JSON.stringify(k.items[0]) : '');
ok('单位正确', k && k.items[3].u === '%' && k.items[4].u === '笔');
ok('负数识别', ctx.tryKPI(['净盈亏  -3,892.00 元', '笔数  14 笔']).items[0].num === -3892);
ok('抽中的行不再保留（防重复渲染）', k && k.keep.length === 0, k ? String(k.keep.length) : '');
ok('少于 2 项不抽', ctx.tryKPI(['只有一个  100 元']) === null);
/* 回归：真实输出常带 "(+0.00%)" 尾缀，曾被 $ 锚死导致永不触发 */
const k2 = ctx.tryKPI(['当日盈亏  0 元  (+0.00%)', '近7日盈亏  0 元  (+0.00%)', '当月盈亏  -1,787 元  (-6.05%)']);
ok('带括注尾缀仍能抽出', k2 && k2.items.length === 3, k2 ? String(k2.items.length) : 'null');
ok('括注内数值不污染主值', k2 && k2.items[2].num === -1787, k2 ? JSON.stringify(k2.items[2]) : '');
ok('括注行单位仍识别', k2 && k2.items[0].u === '元');
ok('非概览标题不启用（由调用方控制）', !ev('KPI_TITLE').test('合约列表'));
ok('概览标题启用', ev('KPI_TITLE').test('账户状态') && ev('KPI_TITLE').test('统计汇总'));

console.log('\n[4] 完整渲染：账户 + 风控 两段');
const T1 = [
  '============================================================================',
  '  账户状态',
  '----------------------------------------------------------------------------',
  '当前权益      29,518.00 元',
  '初始本金      28,000.00 元',
  '累计盈亏      1,508.40 元',
  '收益率        5.39%',
  '交易笔数      26 笔',
  '============================================================================',
  '  风控拦截',
  '----------------------------------------------------------------------------',
  '⛔ 不可做：1 手沪镍需保证金 23,048 元，超过账户 29,518 的 40% 上限（11,807 元）',
  '============================================================================'
].join('\n');
const r1 = H(T1);
ok('渲染出卡片', (r1.match(/class="card /g) || []).length >= 2, String((r1.match(/class="card /g) || []).length));
ok('账户卡带 💰 图标', r1.indexOf('💰') >= 0);
ok('风控卡带 🛡 图标', r1.indexOf('🛡') >= 0);
ok('风控卡是 stop 色调', r1.indexOf('card t-stop') >= 0);
ok('渲染出 KPI 网格', r1.indexOf('class="kpis"') >= 0);
ok('KPI 数值在', r1.indexOf('29,518.00') >= 0 && r1.indexOf('data-to="29518"') >= 0);
ok('KPI 涨跌色：正数红', r1.indexOf('kpi k-up') >= 0);
ok('判定徽章在', r1.indexOf('class="vbadge v-no"') >= 0);
ok('徽章文字含"不可做"', r1.indexOf('不可做') >= 0);
ok('百分比 KPI 带进度条', r1.indexOf('class="kb"') >= 0);
ok('卡片可折叠（有 cf 箭头）', r1.indexOf('class="cf"') >= 0);
ok('原文不残留 = 分隔线', r1.indexOf('====') < 0);
ok('KPI 抽走后未重复渲染成网格', (r1.match(/当前权益/g) || []).length <= 2,
   String((r1.match(/当前权益/g) || []).length));

console.log('\n[5] 桌面 / 手机 双列');
W = 1440;
const many = Array.from({length:5}, (_,i) =>
  ['============================================================================',
   '  段落 ' + (i+1), '----------------------------------------------------------------------------',
   '项目 A      100 元', '项目 B      200 元'].join('\n')).join('\n');
ok('桌面端多卡片 → 双列', H(many).indexOf('class="cards-2"') >= 0);
W = 390;
ok('手机端不双列', H(many).indexOf('class="cards-2"') < 0);
W = 1440;
const withTbl = '============================================================================\n  表格段\n----------------------------------------------------------------------------\n\x01T0\x01\n' +
  Array.from({length:4}, (_,i) => '============================================================================\n  段落'+(i+1)+'\n----------------------------------------------------------------------------\n项目  1 元').join('\n');
ok('含表格时不双列（防挤窄）', H(withTbl).indexOf('class="cards-2"') < 0);

console.log('\n[6] 原文视图不受影响');
W = 1440;
ev('RICH = false');
const raw = ctx.outHTML(T1);
ok('原文视图用 <pre>', raw.indexOf('<pre') >= 0);
ok('原文视图无 KPI 卡片', raw.indexOf('class="kpis"') < 0);
ok('原文视图保留分隔线', raw.indexOf('====') >= 0);
ev('RICH = true');

console.log('\n[7] 容错');
W = 1440;
ok('空输入', H('').indexOf('blank') >= 0 || H('') === '<div class="blank">（无输出）</div>');
ok('无分隔线的零散文本', H('随便一行').indexOf('card') >= 0);
ok('只有标题没有内容', H('============================================================================\n  空段\n----------------------------------------------------------------------------').indexOf('card') >= 0);
ok('含图表占位符不报错', H('============================================================================\n  图\n----------------------------------------------------------------------------\n\x01C0\x01').indexOf('card') >= 0);
ok('特殊字符被转义', H('============================================================================\n  <b>x</b>\n----------------------------------------------------------------------------\n项目  1 元').indexOf('<b>x</b>') < 0);

console.log('\n[8] 样式常量');
ok('NI_ENHANCE_CSS 已定义', typeof ev('NI_ENHANCE_CSS') === 'string' && ev('NI_ENHANCE_CSS').length > 500);
ok('含手机断点', ev('NI_ENHANCE_CSS').indexOf('@media(max-width:760px)') >= 0);
ok('含桌面断点', ev('NI_ENHANCE_CSS').indexOf('@media(min-width:1024px)') >= 0);
ok('含折叠规则', ev('NI_ENHANCE_CSS').indexOf('.card.folded') >= 0);
ok('含徽章三态', ev('NI_ENHANCE_CSS').indexOf('.vbadge.v-ok') >= 0 && ev('NI_ENHANCE_CSS').indexOf('.vbadge.v-no') >= 0 && ev('NI_ENHANCE_CSS').indexOf('.vbadge.v-warn') >= 0);
ok('含浅色主题适配', ev('NI_ENHANCE_CSS').indexOf('body.light .card.t-ok') >= 0);
ok('尊重减弱动效偏好', ev('NI_ENHANCE_CSS').indexOf('prefers-reduced-motion') >= 0);

console.log('\n' + '─'.repeat(56));
console.log(fail === 0 ? ('全部通过  ' + pass + '/' + pass) : ('通过 ' + pass + '，失败 ' + fail));
process.exit(fail ? 1 : 0);
