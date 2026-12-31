/* v2.21.1 全站合约输入「可自定义、不写死」· 前端断言
   用法：node test_symbol_input.js
   把 index.html 里的表单定义 + 合约输入组件抽出来，配最小 DOM stub 在 vm 里真跑，
   不依赖浏览器 / 不联网 / 不写盘。 */
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const IDX = path.join(__dirname, 'static', 'index.html');
const html = fs.readFileSync(IDX, 'utf8');
let P = 0;
const F = [];
function ck(ok, msg){ if(ok) P++; else { F.push(msg); console.log('  FAIL: ' + msg); } }

function cut(a, b){
  const i = html.indexOf(a), j = html.indexOf(b, i + a.length);
  if(i < 0 || j < 0) throw new Error('抽取失败: ' + a + ' -> ' + b);
  return html.slice(i, j);
}

/* ---------- 源码级 ---------- */
ck(html.indexOf('NI2612') < 0, '整页不再出现写死的具体合约 NI2612');
ck(html.indexOf('value="NI0"') < 0, '不再把主连写死进输入框 value');
ck(html.indexOf('DP_SYMS = []') > 0, '实时盘口默认订阅不再写死');
ck((html.match(/"@sym"/g) || []).length === 19,
   '19 个主参数合约字段改用动态标记 @sym');
ck((html.match(/"@root"/g) || []).length === 3,
   '3 个品种根字段改用动态标记 @root');
ck(!/\["(symbol|contract|contracts|symbols)","[A-Z]{1,3}\d{3,4}"\]/.test(html),
   'FORMS 默认值里没有具体月份合约');
ck(html.indexOf("|| 'NI'") < 0, '技术评级兜底不再硬写根品种');
ck(html.indexOf("TECH_DEFAULT_SYMBOL = ''") > 0, '默认品种初始值留空，启动读偏好');
ck(html.indexOf('/api/symbols') > 0, '启动加载动态合约候选');
ck(html.indexOf("const sd = await api('/api/symbols')") > 0,
   '候选接口与 meta 一起在启动时拉取');
ck(html.indexOf('cl.placeholder') > 0, '命令行示例也动态生成');
ck(html.indexOf('placeholder="输入中文或英文命令"') > 0,
   'HTML 里的命令行示例不再带具体合约');
ck(html.indexOf('.sym-chip{') > 0, '常用合约快捷按钮样式存在');
ck(html.indexOf('list="niSymList"') > 0, '表单合约输入框关联候选 datalist');
ck(html.indexOf('list="niSymListDp"') > 0, '盘口输入框关联独立候选 datalist');
ck(html.indexOf("symDatalist('niSymListDp')") > 0,
   '盘口 datalist 用独立 id，不与表单重名');
ck(html.indexOf('function symFallback(k, c)') > 0, '清空合约后有动态兜底');
ck(html.indexOf('symRemember((el.value') > 0, '表单提交后记住用过的合约');
ck(html.indexOf('symRemember(v.sym)') > 0, '算式构建器也记住合约');
ck(html.indexOf('symRemember(s)') > 0, '盘口订阅也记住合约');
ck(html.indexOf('esc(symNote(f.note))') > 0, '表单说明里的示例动态替换');
ck(html.indexOf('readonly') < 0 || html.indexOf('class="sym-input"') > 0,
   '合约输入框是可编辑文本，不是只读下拉');
ck(html.indexOf('function symDefault(kind, key)') > 0
   && html.indexOf('function symPick(k, v)') > 0, '动态默认值与候选点选函数齐备');


/* ---------------- v2.22.0：交互 / 体验 / 专业 / 视觉 ---------------- */
ck(html.indexOf('class="execbar" id="execBar"') > 0
   && html.indexOf("h += '<div") > 0,
   '执行条由 renderForm 动态生成（不在静态 HTML 里写死）');
ck(html.indexOf('id="formExec"') > 0, '执行按钮有稳定 id');
ck(html.indexOf('class="exec-hint"') > 0, '执行条显示命令摘要');
ck(html.indexOf('class="rmeta" id="rmeta"') > 0
   && html.indexOf('class="rmeta" id="ometa"') > 0,
   '弹窗 / 内嵌两处都有结果元信息条');
ck(html.indexOf('function setBusy(b)') > 0
   && html.indexOf('function resultMeta(rc, ms, running)') > 0,
   '防重复与结果元信息函数齐备');
ck(html.indexOf('let BUSY = false') > 0, '全局 BUSY 锁存在');
ck(html.indexOf("/api/check-confirm") > 0, '前端调用统一确认接口');
ck(html.indexOf('if(r.need_confirm && !confirmed)') > 0,
   '兜底确认带 !confirmed，绝不二次弹窗');
ck((function(){
     const i = html.indexOf('async function runForm(c){');
     const j = html.indexOf('async function run(cmd, args)');
     return i >= 0 && j > i && html.slice(i, j).indexOf('confirm(') < 0;
   })(), 'runForm 内不再有 confirm（单次确认）');
ck(html.indexOf('.hbtn.end') > 0 && html.indexOf('mask-image') > 0,
   '顶部命令条横滑渐隐提示');
ck(html.indexOf('hb.classList.toggle') > 0, '滚动到底自动收起提示');
ck(html.indexOf('max-height:min(58vh') > 0, '长表单内部滚动上限');
ck(html.indexOf('position:sticky;bottom:0') > 0, '手机端执行条吸底');
ck(html.indexOf('input.miss') > 0 && html.indexOf("classList.add('miss')") > 0,
   '必填缺失就地高亮');
ck(html.indexOf("<em class=\"req\">必填</em>") > 0, '必填字段有标记');
ck(html.indexOf('＋ 钉住当前') > 0 && html.indexOf('symUnpin(') > 0
   && html.indexOf('symFavReset()') > 0, '常用合约可钉住 / 取消 / 恢复推荐');
ck(html.indexOf('function symFavPost(') > 0
   && html.indexOf('/api/symfav') > 0, '常用合约走服务端接口');
ck(html.indexOf('id="symChips_') > 0, '常用合约容器可局部刷新（不丢输入）');
ck(html.indexOf('uv.textContent') > 0 && html.indexOf("'v' + m.version") > 0,
   '界面版本号由 /api/meta 动态写入');
ck(html.indexOf('.execbar button.dgr') > 0, '写操作按钮有视觉强调');
ck(html.indexOf('env(safe-area-inset-bottom)') > 0, '吸底执行条避开手机安全区');

/* ---------- 逻辑级：vm 里真跑 renderForm / argsOf ---------- */
const FIELD = cut('const FIELD_ZH = {', 'const FORMS = {');
const FORMS_SRC = cut('const FORMS = {', '/* 常用命令（面板置顶）');
const SYM_BLK = cut('let PREFS = {}, TECH_DEFAULT_SYMBOL', 'function toast(msg){');
const RF = cut('function renderForm(c){',
               '/* 成交流水补录：日期/时间可选，一键带入浏览器本地当天/此刻 */');
const AO = cut('function argsOf(c){',
               '/* 必填字段：为空时直接拦下');
const RQ = cut('const REQ = {', 'async function runForm(c){');

const store = {};
function el(id){
  if(!store[id]) store[id] = {
    id, value:'', checked:false, innerHTML:'', textContent:'', style:{},
    classList:{add(){},remove(){},toggle(){},contains(){return false;}},
    addEventListener(){}, focus(){}, closest(){return null;}
  };
  return store[id];
}
const LS = {};
const ctx = {
  console, Date, Promise, setTimeout, Math, JSON, RegExp, String, Number,
  Array, Object, Set,
  esc: s => String(s).replace(/[&<>]/g, c =>
        ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])),
  document:{ getElementById: el,
             querySelectorAll(){ return []; }, addEventListener(){} },
  localStorage:{
    getItem(k){ return (k in LS) ? LS[k] : null; },
    setItem(k, v){ LS[k] = String(v); }
  },
  ZH:{}, TECH_DEFAULT_SYMBOL:'', PREFS:{}, FAV:[], CUR:'status',
  __R:{pass:0, fail:[]},
  FORMS_SRC: FORMS_SRC
};
const CODE = FIELD + '\n' + FORMS_SRC + '\n' + SYM_BLK + '\n' + RF + '\n' + AO + '\n' + RQ;

const TEST = `
(function(){
  function ck2(ok, msg){ if(ok) __R.pass++; else __R.fail.push(msg); }
  const box = document.getElementById('forms');

  /* ① 成交流水补录：合约可自定义 */
  renderForm('fill');
  let h = box.innerHTML;
  ck2(h.indexOf('id="f_contract"') > 0, 'fill 表单有合约输入框');
  ck2(h.indexOf('list="niSymList"') > 0, '合约框关联候选 datalist');
  ck2(h.indexOf('value="XX2612"') > 0, '默认值来自动态数据而非写死');
  ck2(h.indexOf('readonly') < 0 && h.indexOf('disabled') < 0,
      '合约框可自由编辑（无 readonly / disabled）');
  ck2(h.indexOf('sym-chip') > 0 && h.indexOf('✕ 清空') > 0,
      '有常用候选按钮与清空按钮');
  ck2(h.indexOf('datalist id="niSymList"') > 0, 'datalist 已注入表单');
  ck2(h.indexOf('option value="XX2612"') > 0, '候选项来自 /api/symbols');
  ck2(h.indexOf('NI2612') < 0, '渲染结果不含写死合约');

  /* ② 任意自定义合约原样带进命令参数 */
  const ec = document.getElementById('f_contract');
  ec.value = 'USER9999';
  let a = argsOf('fill');
  ck2(a.indexOf('--yes') >= 0, '别名条目固定 --yes 未丢');
  const ic = a.indexOf('--contract');
  ck2(ic >= 0 && a[ic + 1] === 'USER9999',
      '用户输入的任意合约原样传给后端');
  ck2(a.indexOf('@sym') < 0, '动态标记不会泄漏进参数');

  /* ③ 清空后用动态默认兜底，不是写死值 */
  ec.value = '';
  a = argsOf('fill');
  const ic2 = a.indexOf('--contract');
  ck2(ic2 >= 0 && a[ic2 + 1] === 'XX2612',
      '清空合约后由 symFallback 给动态默认');
  ck2(symFallback('contract','fill') === 'XX2612', 'symFallback 主参数生效');

  /* ④ 可选字段保持「留空」语义，不自动填默认值 */
  renderForm('tech');
  h = box.innerHTML;
  ck2(h.indexOf('id="f_symbol"') > 0, 'tech 表单有品种框（带候选）');
  ck2(/id="f_symbol"[^>]*value=""/.test(h) || h.indexOf('value=""') > 0,
      'tech 品种框留空 = 走已存默认品种');
  ck2(symFallback('symbol','tech') === '', '可选字段清空后不补参数');
  ck2(h.indexOf('list="niSymList"') > 0, '可选字段同样有候选');

  /* ⑤ 其它表单：主参数 / 多合约 / 品种根都动态 */
  renderForm('levels');
  ck2(box.innerHTML.indexOf('value="XX2612"') > 0, 'levels 默认合约动态');
  renderForm('pg export');
  ck2(box.innerHTML.indexOf('value="XX2612,YY2701"') > 0,
      'pg export 多合约默认值动态拼接');
  renderForm('history');
  ck2(box.innerHTML.indexOf('value="XX"') > 0, 'history 品种根默认值动态');
  renderForm('tq-update');
  ck2(box.innerHTML.indexOf('{SYM}') < 0, '说明文字里的 {SYM} 已动态替换');
  ck2(box.innerHTML.indexOf('XX2612') > 0, '替换后的示例来自数据');

  /* ⑥ live 表单（无 fields）不抛异常 */
  try{
    renderForm('quote');
    ck2(box.innerHTML.indexOf('可自定义') >= 0
        || box.innerHTML.indexOf('实时盘口') >= 0, 'live 表单渲染正常');
  }catch(e){
    ck2(false, 'live 表单渲染抛异常：' + e.message);
  }

  /* ⑦ 点候选 → 记住 → 下次默认跟着用户走 */
  symPick('contract', 'ZZ2703');
  ck2(document.getElementById('f_contract').value === 'ZZ2703',
      '点候选即填入输入框');
  ck2(JSON.parse(localStorage.getItem('ni_sym_recent'))[0] === 'ZZ2703',
      'localStorage 记住用户选的合约');
  ck2(symDefault('@sym') === 'ZZ2703', '本地最近使用优先于接口默认');
  renderForm('fill');
  ck2(box.innerHTML.indexOf('value="ZZ2703"') > 0,
      '重新打开表单默认值已跟随用户');

  /* ⑧ 说明文字动态替换 */
  ck2(symNote('如 {SYM}') === '如 XX2612', 'symNote 把占位符换成动态示例');

  /* ⑨ datalist 去重、支持独立 id */
  SYM.contracts = ['XX2612','XX2612','YY2701'];
  const dl = symDatalist();
  const vals = (dl.match(/value="([^"]+)"/g) || [])
                 .map(function(x){ return x.slice(7, -1); });
  ck2(vals.length === new Set(vals).size, '候选项去重');
  ck2(symDatalist('niSymListDp').indexOf('id="niSymListDp"') > 0,
      'datalist 支持独立 id');

  /* ⑩ FORMS 定义里所有合约字段默认值合法 */
  const defs = FORMS_SRC.match(/\\["(symbol|contract|contracts|symbols)","([^"]*)"\\]/g) || [];
  const bad = defs.filter(function(d){
    const v = d.match(/,"([^"]*)"\\]/)[1];
    return ['','@sym','@root'].indexOf(v) < 0;
  });
  ck2(defs.length >= 20, '覆盖到全部合约字段（实得 ' + defs.length + '）');
  ck2(bad.length === 0, 'FORMS 中没有残留写死的合约默认值：' + bad.join(','));

  /* ---------------- v2.22.0 新交互（vm 真跑） ---------------- */
  renderForm('fill');
  h = box.innerHTML;
  ck2(h.indexOf('id="symChips_contract"') > 0, '常用合约容器带字段 id');
  ck2(h.indexOf('已钉住') > 0 && h.indexOf('推荐') > 0,
      '常用合约分区显示（已钉住 / 推荐）');
  ck2(h.indexOf('＋ 钉住当前') > 0 && h.indexOf('✕ 清空') > 0,
      '钉住与清空按钮都在');
  ck2(h.indexOf('id="execBar"') > 0 && h.indexOf('id="formExec"') > 0,
      '表单带吸底执行条与执行按钮');
  ck2(h.indexOf('data-exec="1"') > 0, '执行按钮可被 BUSY 统一禁用');
  ck2(h.indexOf('必填') > 0, 'REQ 里的字段渲染出「必填」标记');
  ck2(h.indexOf('onkeydown') > 0 && h.indexOf("runForm('fill')") > 0,
      '合约框回车即执行');
  ck2(h.indexOf('disabled') < 0, '静态渲染时不带 disabled');
  ck2(h.indexOf('exec-hint') > 0 && h.indexOf('ni.py fill') > 0,
      '执行条显示实际命令摘要');

  /* 钉住优先：服务端列表 > 本地最近使用 > 接口默认 */
  SYM.pinned = ['PP2612'];
  renderForm('fill');
  h = box.innerHTML;
  ck2(h.indexOf('value="PP2612"') > 0, '服务端钉住的合约成为默认值');
  ck2(h.indexOf('sym-chip pinned') > 0 && h.indexOf('sym-x') > 0,
      '已钉住 chip 带取消按钮');
  ck2(h.indexOf('恢复推荐') > 0, '有钉住项时出现「恢复推荐」');
  ck2(symDefault('@sym') === 'PP2612', 'symDefault 优先读服务端 pinned');
  ck2(symChips('contract').indexOf('PP2612') >= 0, '分区内容含钉住项');
  ck2(symCandidates()[0] === 'PP2612', '候选列表首项是钉住项');
  SYM.pinned = [];
  ck2(symDefault('@sym') === 'ZZ2703', '清空钉住后回落到本地最近使用');
})();
`;

try{
  vm.createContext(ctx);
  vm.runInContext(CODE, ctx, {filename:'symbol_input.js'});
  vm.runInContext(
    "SYM.contracts=['XX2612','YY2701']; SYM.mains=['XX0']; " +
    "SYM.roots=['XX','YY','CU']; SYM.recent=['XX2612','YY2701']; " +
    "SYM.default='XX2612'; SYM.default_root='XX'; SYM.example='XX2612';",
    ctx);
  vm.runInContext(TEST, ctx, {filename:'symbol_input_test.js'});
}catch(e){
  F.push('vm 执行异常：' + e.message);
  console.log('  FAIL: vm 执行异常：' + e.stack);
}
P += ctx.__R.pass;
ctx.__R.fail.forEach(x => F.push(x));

console.log('\n' + P + '/' + (P + F.length) + ' 通过');
if(F.length){ F.forEach(x => console.log(' - ' + x)); process.exit(1); }
console.log('ALL OK');
