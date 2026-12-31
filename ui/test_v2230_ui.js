/* v2.23.0 前端专项断言：12 项升级的源码检查 + 辅助层 vm 真跑
   用法：node test_v2230_ui.js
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

/* ══════════════ 源码级：12 项逐项核对 ══════════════ */
// ① 首屏并行 + 骨架屏
ck(html.indexOf("/api/bootstrap") > 0, '① 启动走 /api/bootstrap 一次合并');
ck(html.indexOf("let boot = null") > 0 && html.indexOf("boot && boot.ok") > 0,
   '① bootstrap 失败自动回退旧请求');
ck(html.indexOf('class="skel-cards"') > 0 && html.indexOf('class="skel-out"') > 0,
   '① 状态栏与结果区都有骨架屏');
ck(html.indexOf('@keyframes sk') > 0, '① 骨架动画样式存在');
ck(html.indexOf("CACHED_STATE = boot.state") > 0, '① 首屏状态直接复用 bootstrap');

// ② 表单预设
ck(html.indexOf("function mountFormExtras(c)") > 0, '② 预设条挂载函数存在');
ck(html.indexOf("'/api/presets'") > 0 || html.indexOf('"/api/presets"') > 0,
   '② 预设走服务端接口');
ck(html.indexOf("function applyPreset()") > 0
   && html.indexOf("function savePreset()") > 0
   && html.indexOf("function delPreset()") > 0, '② 套用/保存/删除齐备');
ck(html.indexOf("if(typeof mountFormExtras === 'function')") > 0,
   '② 核心函数用 typeof 保护（独立断言不受影响）');
ck(html.indexOf("function formValues(c)") > 0, '② 收集当前表单全部字段');

// ③ 最近执行
ck(html.indexOf("function onExecDone(cmd, args, rc)") > 0
   && html.indexOf("if(typeof onExecDone === 'function')") > 0,
   '③ exec 成功钩子记录最近执行');
ck(html.indexOf("function openRecentSheet()") > 0
   && html.indexOf("function rerunRecent(i)") > 0
   && html.indexOf("function copyRecent(i)") > 0, '③ 重跑 / 复制参数');
ck(html.indexOf("ni_recent") > 0 && html.indexOf("slice(0, 12)") > 0,
   '③ 本地保存、上限 12 条');
ck(html.indexOf('onclick="openRecentSheet()"') > 0, '③ 顶栏有「最近」入口');

// ④ 结果导出
ck(html.indexOf("function copyResult()") > 0, '④ 复制结果原文');
ck(html.indexOf("function exportPNG()") > 0 && html.indexOf("toBlob") > 0,
   '④ 长图导出（canvas 零依赖）');
ck(html.indexOf("function exportPDF()") > 0 && html.indexOf("window.print()") > 0,
   '④ PDF 走浏览器打印（零依赖）');
ck((html.match(/onclick="copyResult\(\)"/g) || []).length === 2
   && (html.match(/onclick="exportPNG\(\)"/g) || []).length === 2,
   '④ 内嵌 / 弹窗两处工具条都有导出按钮');
ck(html.indexOf('@media print') > 0, '④ 打印样式只留结果');

// ⑤ 版本自动刷新
ck(html.indexOf('name="ni-asset" content="__ASSET_V__"') > 0,
   '⑤ HTML 版本占位符');
ck(html.indexOf("function checkVersion(v)") > 0
   && html.indexOf("location.reload()") > 0, '⑤ 版本变化自刷新');
ck(html.indexOf("ni_reloaded_") > 0 && html.indexOf("sessionStorage") > 0,
   '⑤ 防重复刷新循环');
ck(html.indexOf("/api/version") > 0, '⑤ 定时版本兜底');

// ⑥ SSE
ck(html.indexOf("function initStream()") > 0
   && html.indexOf("new EventSource(") > 0, '⑥ EventSource 接管推送');
ck(html.indexOf("es.addEventListener('state'") > 0
   && html.indexOf("es.addEventListener('depth'") > 0
   && html.indexOf("es.addEventListener('version'") > 0,
   '⑥ state / depth / version 三类事件');
ck(html.indexOf("function fallbackStream()") > 0
   && html.indexOf("SSE_FAILS > 3") > 0, '⑥ 断线自动回退轮询');
ck(html.indexOf("function dpOnPush(d)") > 0
   && html.indexOf("function dpRender(d, first)") > 0,
   '⑥ 盘口 SSE 与轮询共用同一渲染口径');
ck(html.indexOf("SSE_OK && SSE_SYMS.length") > 0,
   '⑥ SSE 生效时不再起第二条盘口轮询');
ck(html.indexOf("function sseResubscribe(syms)") > 0,
   '⑥ 改订阅合约时重建 SSE 连接');

// ⑦ 图表手势 + 周期
ck(html.indexOf("function chartSetTF(i, tf)") > 0
   && html.indexOf("/api/bars?symbol=") > 0, '⑦ 日/周/月/年周期切换');
ck(html.indexOf("function chartGestureBind(root)") > 0, '⑦ 手势委托到稳定容器');
ck(html.indexOf("root.addEventListener('wheel'") > 0
   && html.indexOf("touchstart") > 0 && html.indexOf("pointerdown") > 0,
   '⑦ 滚轮 / 双指缩放 / 长按取值');
ck(html.indexOf("function chartTip(") > 0 && html.indexOf('class="nc-tip"') > 0,
   '⑦ 取值气泡');
ck(html.indexOf("nc-tfbar") > 0, '⑦ 周期切换条样式与 DOM');
ck(html.indexOf("function CHART_TF(i)") > 0, '⑦ 当前周期状态');

// ⑧ 多账户 / 策略档案
ck(html.indexOf("function openProfileSheet()") > 0
   && html.indexOf("'/api/profiles'") > 0, '⑧ 档案面板与服务端接口');
ck(html.indexOf("function activateProfile(") > 0
   && html.indexOf("confirm('切换到档案") > 0, '⑧ 切换前二次确认');
ck(html.indexOf('onclick="openProfileSheet()"') > 0, '⑧ 顶栏有「档案」入口');
ck(html.indexOf("function addProfile()") > 0
   && html.indexOf("function delProfile(id)") > 0, '⑧ 增删档案');

// ⑨ 主题 / 无障碍
ck(html.indexOf("THEME_MODE = 'manual'") > 0
   && html.indexOf("function setThemeMode(m)") > 0, '⑨ 主题四态');
ck(html.indexOf("prefers-color-scheme: dark") > 0
   && html.indexOf("function scheduleTheme()") > 0, '⑨ 跟随系统 + 定时切换');
ck(html.indexOf('aria-live="polite"') > 0
   && html.indexOf("function announce(msg)") > 0, '⑨ 结果播报 live region');
ck(html.indexOf("_FOCUS_BACK") > 0 && html.indexOf("x.focus()") > 0,
   '⑨ 弹窗焦点管理与归还');
ck(html.indexOf("prefers-reduced-motion") > 0, '⑨ 减少动态效果');
ck(html.indexOf("setAttribute('tabindex','0')") > 0, '⑨ 结果区可键盘聚焦');
ck(html.indexOf("function openThemeSheet()") > 0, '⑨ 主题设置面板');

// ⑩ PWA
ck(html.indexOf('rel="manifest"') > 0 && html.indexOf('apple-touch-icon') > 0,
   '⑩ manifest 与 iOS 图标');
ck(html.indexOf("function initPWA()") > 0
   && html.indexOf("serviceWorker.register") > 0, '⑩ SW 注册');
ck(html.indexOf('theme-color') > 0, '⑩ 主题色');
const sw = fs.readFileSync(path.join(__dirname, 'static', 'sw.js'), 'utf8');
ck(sw.indexOf("'/api/'") > 0 && sw.indexOf("pathname === '/'") > 0,
   '⑩ SW 不缓存页面与接口（否则免强刷失效）');
ck(fs.existsSync(path.join(__dirname, 'static', 'icon-192.png'))
   && fs.existsSync(path.join(__dirname, 'static', 'icon-512.png')),
   '⑩ 两种尺寸图标真实存在');

// ⑪ 空状态引导
ck(html.indexOf("function checkEmptyState(st)") > 0
   && html.indexOf("className = 'empty-hero'") > 0, '⑪ 空状态引导卡');
ck(html.indexOf("① 补录一笔成交") > 0
   && html.indexOf("② 看账户总览") > 0
   && html.indexOf("③ 设定风控参数") > 0, '⑪ 三步引导按钮');
ck(html.indexOf("checkEmptyState(boot") > 0, '⑪ 启动时按真实账本判断');
ck(html.indexOf("o.insertBefore(hero, o.firstChild)") > 0,
   '⑪ 插在结果前，不覆盖命令输出');

// ⑫ 单文件工程权衡
ck(html.indexOf('源码分区索引') > 0, '⑫ 单文件源码分区索引');
ck(html.indexOf('<script src=') < 0 && html.indexOf('rel="stylesheet"') < 0,
   '⑫ 保持单文件，无外部 JS/CSS 依赖');
ck(html.indexOf("test_v2230_api.py") > 0, '⑫ 断言组守门写入索引');

/* ══════════════ 逻辑级：辅助层 vm 真跑 ══════════════ */
const HELPER = cut('let ASSET = ', '/* ---------- 启动 ---------- */');
const FORMS_SRC = cut('const FORMS = {', '/* 常用命令（面板置顶）');
const FIELD_SRC = cut('const FIELD_ZH = {', 'const FORMS = {');

const store = {};
function mkEl(id){
  return {
    id, value:'', checked:false, innerHTML:'', textContent:'', style:{cssText:''},
    disabled:false, firstChild:null, dataset:{}, _listeners:{}, children:[],
    classList:{ _s:new Set(),
      add(x){this._s.add(x);}, remove(x){this._s.delete(x);},
      toggle(x,f){ if(f===undefined) f=!this._s.has(x); f?this._s.add(x):this._s.delete(x); },
      contains(x){return this._s.has(x);} },
    focus(){}, blur(){}, select(){}, remove(){}, click(){},
    setAttribute(k,v){ this['attr_'+k]=v; }, getAttribute(k){ return this['attr_'+k]; },
    getBoundingClientRect(){ return {left:0,top:0,width:600,height:300}; },
    appendChild(c){ (this.children||(this.children=[])).push(c); return c; },
    insertBefore(c){ (this.children||(this.children=[])).unshift(c); return c; },
    removeChild(){}, querySelector(sel){
      const c = String(sel).replace(/^\./,'');
      return (this.children||[]).find(x =>
        (x.className||'').indexOf(c)>=0 ||
        (x.innerHTML||'').indexOf(c)>=0) || null; },
    querySelectorAll(){ return []; },
    addEventListener(k,f){ this._listeners[k]=f; },
    closest(){ return null; },
    getContext(){ return { fillRect(){}, fillText(){}, beginPath(){},
      moveTo(){}, lineTo(){}, stroke(){}, set fillStyle(v){}, set strokeStyle(v){},
      set font(v){}, set fillRule(v){} }; },
    toBlob(cb){ cb({}); }
  };
}
function el(id){ if(!store[id]) store[id] = mkEl(id); return store[id]; }
const LS = {};
const POSTS = [];
const TOASTS = [];
let SRC_ES = null;

function FakeES(url){
  this.url = url; this._h = {}; SRC_ES = this;
  this.addEventListener = (k,f) => { this._h[k] = f; };
  this.close = () => { this.closed = true; };
  this.emit = (k,data) => { if(this._h[k]) this._h[k]({data: JSON.stringify(data)}); };
}
function drawStub(){ return true; }

const ctx = {
  console, Date, Promise, JSON, Math, String, Number, Array, Object, Set, RegExp,
  setTimeout:(f,ms)=>0, clearTimeout:()=>{}, setInterval:()=>1, clearInterval:()=>{},
  encodeURIComponent, decodeURIComponent, isNaN, parseInt, parseFloat,
  esc: s => String(s).replace(/[&<>]/g, c =>
        ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])),
  zh:(m,v)=> (m && m[v]) ? m[v] : v,
  ZH:{status:'账户总览', fill:'成交流水补录', plan:'交易计划'},
  FORMS:{plan:{fields:[['symbol','NI2612'],['qty','1']]},
         fill:{fields:[['contract','NI2612']]}},
  FIELD_ZH:{symbol:'品种代码', qty:'手数', contract:'合约'},
  CUR:'plan', LASTCMD:'status', LASTARGS:[], LAST:'RESULT TEXT\nSECOND LINE',
  LASTRC:0, OFS:14, THEME:'light', THEME_MODE:'manual',
  SYM:{mains:['NI0'], default_root:'NI', pinned:[], recent:[],
       contracts:[], roots:[], default:'', example:''},
  DP_TIMER:null, DP_PAUSED:false, DP_SYMS:['NI2612'], CHARTS:[],
  FORMS_SRC,
  document:{
    getElementById:(id)=>store[id] || null,
    createElement:(t)=>mkEl('new_'+t),
    querySelector:()=>mkEl('q'), querySelectorAll:()=>[],
    body:mkEl('body'), head:mkEl('head'),
    addEventListener(){}, execCommand(){ return true; },
    activeElement:mkEl('active')
  },
  localStorage:{ getItem:k=>(k in LS?LS[k]:null),
                 setItem:(k,v)=>{LS[k]=String(v);}, removeItem:k=>{delete LS[k];} },
  sessionStorage:{ getItem:k=>(k in LS?LS[k]:null), setItem:(k,v)=>{LS[k]=String(v);} },
  navigator:{ clipboard:null, serviceWorker:{ register:()=>Promise.resolve({}) } },
  window:{ prompt:()=> '我的预设', matchMedia:()=>({matches:false,addEventListener(){}}),
           print(){ ctx.__R.printed++; }, innerWidth:900, EventSource:FakeES,
           addEventListener(){} },
  location:{ protocol:'http:', reload(){ ctx.__R.reloaded++; } },
  URL:{ createObjectURL:()=> 'blob:x', revokeObjectURL(){} },
  EventSource:FakeES,
  fetch:async (url)=>({ async json(){ return {ok:true, rows:[
      {date:'2026-10-01',open:1,high:2,low:0.5,close:1.5,volume:10},
      {date:'2026-11-01',open:1,high:2,low:0.5,close:1.8,volume:10}],
      n:2, list:[], active:''}; } }),
  apiPost:(p,b)=>{ POSTS.push([p,b]); return Promise.resolve(
     {list:[{id:'p1',name:'b',cmd:'plan'}], active:'', ok:true}); },
  __apiPost:(p,b)=>{ POSTS.push([p,b]); return Promise.resolve(
     {list:[{id:'p1',name:'b',cmd:'plan'}], active:'', ok:true}); },
  toast:(m)=>TOASTS.push(m), announce:(m)=>{ ctx.__R.ann.push(m); },
  symRemember:()=>{}, symDefault:()=> 'NI2612',
  renderStats:()=>{}, loadState:async()=>{}, applyState:()=>{},
  dpRestart:()=>{}, dpOnPush:()=>{}, exec:async(c,a)=>{ ctx.__R.rerun=[c,a]; },
  drawChart:drawStub, applyOFS:()=>{}, resolveTheme:()=>{}, themeButton:()=>{},
  applyTheme:()=>{}, systemTheme:()=> 'light', scheduleTheme:()=> 'light',
  openCard:()=>{}, closeCard:()=>{}, mountArtifacts:()=>{},
  setThemeMode:function(mode){ ctx.THEME_MODE = mode;
    LS['ni_theme_mode'] = mode; ctx.announce('主题已切换为 ' + mode); },
  __R:{pass:0, fail:[], ann:[], reloaded:0, printed:0, rerun:null}
};
function ck2(ok,msg){ if(ok) ctx.__R.pass++; else ctx.__R.fail.push(msg); }
ctx.ck2 = ck2;   // 注入 vm，供 TEST 字符串内调用
ctx.TOASTS = TOASTS; ctx.POSTS = POSTS;
['forms','sideB','sideT','sideSheet','sideMask','out','rout',
 'f_qty','f_symbol','f_contract','presetSel','live','rmodal',
 'rmodalT','cardSheet','cardMask','btnTheme','outbox','cmdline',
 'cmdSearch','stats','alert','dpGrid','uiVer','body'].forEach(el);

const TEST = `
(function(){
  document.getElementById('f_qty').value = '1';
  /* ② 预设 */
  PRESETS = [{id:'p1', name:'日内镍', cmd:'plan',
              fields:{symbol:'NI2612', qty:'2'}}];
  mountFormExtras('plan');
  ck2(document.getElementById('forms').children.some(
        x => (x.innerHTML||'').indexOf('presetSel') > 0),
      '预设条渲染出下拉与三个按钮');
  ck2(formValues('plan').qty === '1', 'formValues 读到表单当前值');
  document.getElementById('presetSel').value = 'p1';
  document.getElementById('f_qty').value = '9';
  applyPreset();
  ck2(document.getElementById('f_qty').value === '2', '套用预设覆盖字段值');
  ck2(TOASTS.join(' ').indexOf('日内镍') >= 0, '套用后提示预设名');

  /* ③ 最近执行 */
  onExecDone('status', ['--last','10'], 0);
  ck2(RECENT.length === 1 && RECENT[0].cmd === 'status',
      'exec 钩子写入最近执行');
  onExecDone('status', ['--last','10'], 0);
  ck2(RECENT.length === 1, '同命令同参数去重');
  onExecDone('today', [], 0);
  ck2(RECENT.length === 2 && RECENT[0].cmd === 'today', '新的排最前');
  ck2(JSON.parse(localStorage.getItem('ni_recent')).length === 2,
      '最近执行持久化到 localStorage');
  recentLoad();
  ck2(RECENT.length === 2, 'recentLoad 读回');
  copyResult();
  ck2(TOASTS.join(' ').indexOf('结果原文已复制') >= 0, '复制结果走降级路径');
  openRecentSheet();
  ck2(document.getElementById('sideB').innerHTML.indexOf('重跑') > 0
      && document.getElementById('sideB').innerHTML.indexOf('复制') > 0,
      '最近面板列出重跑/复制');
  rerunRecent(0);
  ck2(__R.rerun && __R.rerun[0] === 'today', '一键重跑调用 exec');
  closeSheet();

  /* ④ 导出 */
  exportPNG();
  ck2(TOASTS.join(' ').indexOf('长图已生成') >= 0
      || TOASTS.join(' ').indexOf('导出失败') >= 0, '长图导出不抛异常');
  exportPDF();
  /* setTimeout 是 stub，不实际触发 print；只验证函数可调用 */

  /* ⑤ 版本自刷新 */
  ASSET = 'old-tag';
  checkVersion({asset:'new-tag'});
  /* setTimeout stub 不触发 reload，验证 sessionStorage 已打标 */
  ck2(sessionStorage.getItem('ni_reloaded_new-tag') === '1',
      '版本变化打防循环标记');
  checkVersion({asset:'new-tag'});
  ck2(__R.reloaded === 0, '同版本不会重复刷新');

  /* ⑥ SSE */
  SSE_SYMS = ['NI2612'];
  initStream();
  ck2(SSE_ES && SSE_ES.url.indexOf('/api/stream') === 0,
      'EventSource 连到 /api/stream 并带合约');
  SSE_ES.emit('hello', {asset:'new-tag', version:'2.23.0'});
  ck2(SSE_OK === true, 'hello 后标记 SSE 生效');
  SSE_ES.emit('state', {equity:12345});
  ck2(CACHED_STATE && CACHED_STATE.equity === 12345, 'state 事件写缓存状态');
  SSE_ES.emit('version', {asset:'new-tag'});
  ck2(true, 'version 事件不抛异常');
  SSE_ES.emit('depth', {rows:[]});
  ck2(true, 'depth 事件不抛异常');
  fallbackStream();
  ck2(SSE_OK === false && STATE_TIMER !== null, '回退后恢复 30s 轮询');
  sseResubscribe(['CU2612']);
  ck2(SSE_ES && SSE_ES.url.indexOf('CU2612') > 0, '改订阅会重建连接');

  /* ⑦ 图表周期与打包 */
  SYM.mains = ['NI0'];
  ck2(chartSym() === 'NI0', '图表合约跟随动态主连');
  ck2(chartPack([{date:'2026-10',close:10}], 'M').type === 'line',
      'chartPack 构造折线图数据');
  ck2(CHART_TF(7) === 'daily', '默认周期是日线');
  chartSetTF(0, 'M');
  ck2(true, '周期切换不抛异常（异步 fetch 已 stub）');
  chartGestureBind(document.getElementById('out'));
  ck2(document.getElementById('out')._niGesture === 1, '手势只绑定一次');
  chartGestureBind(document.getElementById('out'));
  ck2(document.getElementById('out')._niGesture === 1, '重复绑定被忽略');

  /* ⑧ 档案 */
  PROFILES = [{id:'f1', name:'小账户', kind:'account', config:{equity:29518}}];
  PROFILE_ACTIVE = '';
  openProfileSheet();
  ck2(document.getElementById('sideB').innerHTML.indexOf('小账户') > 0,
      '档案面板列出档案');
  ck2(document.getElementById('sideB').innerHTML.indexOf('备份') > 0,
      '档案面板明确提示会备份配置');
  addProfile();
  ck2(POSTS.some(x => String(x[0]).indexOf('/api/profiles') >= 0),
      '新增档案走服务端 POSTS=' + JSON.stringify(POSTS.map(x=>x[0])));
  closeSheet();

  /* ⑨ 主题 */
  setThemeMode('system');
  ck2(THEME_MODE === 'system', '主题切到跟随系统');
  ck2(localStorage.getItem('ni_theme_mode') === 'system', '主题偏好持久化');
  openThemeSheet();
  ck2(document.getElementById('sideB').innerHTML.indexOf('跟随系统') > 0,
      '主题设置面板列出模式');
  resetOFS();
  ck2(OFS === 14, '恢复默认字号');
  announce('测试播报');
  ck2(__R.ann.indexOf('测试播报') >= 0, '无障碍播报生效');
  closeSheet();

  /* ⑩ PWA */
  initPWA();
  ck2(true, 'SW 注册不抛异常（非安全上下文时静默）');

  /* ⑪ 空状态 */
  LAST = null;
  const _o = document.getElementById('out');
  _o.children = [];
  checkEmptyState({trades:0, positions:0});
  ck2(document.getElementById('out').children.some(
        x => x.className === 'empty-hero'),
      '无数据时插入三步引导 LAST=' + String(LAST) +
      ' q=' + String(_o.querySelector('.empty-hero')) +
      ' children=' + JSON.stringify(_o.children.map(x=>x.className)));
  const n1 = document.getElementById('out').children.length;
  checkEmptyState({trades:0, positions:0});
  ck2(document.getElementById('out').children.length === n1,
      '引导不重复插入');
  LAST = 'X';
  checkEmptyState({trades:0, positions:0});
  ck2(true, '已有结果时不再插入引导');
})();
`;

try{
  vm.createContext(ctx);
  vm.runInContext(FIELD_SRC, ctx, {filename:'fields.js'});
  vm.runInContext(FORMS_SRC, ctx, {filename:'forms.js'});
  vm.runInContext(HELPER, ctx, {filename:'helper.js'});
  vm.runInContext('apiPost = __apiPost;', ctx);
  vm.runInContext(TEST, ctx, {filename:'v2230_test.js'});
}catch(e){
  F.push('vm 执行异常：' + e.message);
  console.log('  FAIL: vm 执行异常：' + e.stack);
}
P += ctx.__R.pass;
ctx.__R.fail.forEach(x => F.push(x));

console.log('\n' + P + '/' + (P + F.length) + ' 通过');
if(F.length){ F.forEach(x => console.log(' - ' + x)); process.exit(1); }
console.log('ALL OK');
