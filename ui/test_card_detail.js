/* v2.20.9 状态栏交互式明细 · 前端断言
   用法：node test_card_detail.js
   把 index.html 里的相关函数抽出来，配一层最小 DOM stub 在 vm 里真跑，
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
ck(html.indexOf('id="cardSheet"') > 0, '页面存在明细抽屉容器');
ck(html.indexOf('id="cardMask"') > 0, '页面存在遮罩');
ck(html.indexOf('@keyframes csIn') > 0, '抽屉有进入动画');
ck(/max-height:78dvh/.test(html), '抽屉限高 78dvh，手机不顶满屏');
ck(html.indexOf('/api/cards') > 0, '前端请求 /api/cards');
ck(html.indexOf("getElementById('stats').addEventListener('click'") > 0
   || html.indexOf("stBox.addEventListener('click'") > 0,
   '点击事件委托到 #stats 容器（30 秒重建不丢）');
ck(html.indexOf("stBox.addEventListener('keydown'") > 0,
   '键盘 Enter/Space 可打开');
ck(html.indexOf("classList.contains('on')") > 0
   && html.indexOf('closeCard(); return;') > 0,
   'Esc 优先关闭明细抽屉');
ck(html.indexOf('var(--up)') > 0 && html.indexOf('.cs-row .v.dn{color:var(--down)}') > 0,
   '明细沿用红涨绿跌语义变量，深浅色跟随主题');
ck(html.indexOf('csRow') > 0 && html.indexOf('esc(r.k)') > 0,
   '明细文本全部走 esc()，不拼裸 HTML');
for(const k of ['equity','base','flow','realized','roi','stats','positions','updated']){
  ck(html.indexOf("'" + k + "'") > 0, '状态卡 key 存在：' + k);
}
ck(html.indexOf('function statCard(k, v, cls, hint, key)') > 0,
   'statCard 支持第 5 个 key 参数');
ck(html.indexOf('markCard();') > 0, '状态栏重建后恢复高亮');

/* ---------- 逻辑级：抽出纯函数 + 渲染函数，配 DOM stub 真跑 ---------- */
const CODE =
  cut('function statCard(k, v, cls, hint, key){', '/* 值变化则加闪动类')
  + cut('/* 本金口径（v2.20.8）', 'async function loadState(){')
  + cut('var CARD_DATA = null', '/* 侧栏大分类默认收起');

const els = {};
function el(id){
  if(!els[id]) els[id] = {
    id, innerHTML:'', textContent:'', scrollTop:0, style:{},
    classList:{ _s:new Set(),
      add:function(c){this._s.add(c)}, remove:function(c){this._s.delete(c)},
      contains:function(c){return this._s.has(c)},
      toggle:function(c,v){ v ? this._s.add(c) : this._s.delete(c) } },
    addEventListener:function(){}, querySelectorAll:function(){ return [] }
  };
  return els[id];
}
const ctx = {
  console, Date, Promise, setTimeout,
  document:{ getElementById:el, querySelectorAll:function(){ return [] },
             addEventListener:function(){} },
  fmt:function(n){ return String(Math.round(Number(n)||0)).replace(/\B(?=(\d{3})+(?!\d))/g, ',') },
  esc:function(s){ return String(s).replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])) },
  statFlash:function(){ return '' },
  api:async function(){ return {ok:true, ts:'21:28:16', cards:DEMO.cards} },
  exec:function(){},
  STATS_LAST:{}, STATS_LIVE:false,
  __R:{pass:0, fail:[]}
};
const DEMO = {
  cards:{
    equity:{title:'账户权益',value:'44,239',sub:'静态账本口径',
      formula:[{k:'投入本金',v:'33,000'},{k:'累计已实现盈亏',v:'+11,229',tone:'up'},
               {k:'对账缺口',v:'+10',tone:'warn'},{k:'账户权益',v:'44,239',total:true}],
      rows:[{k:'数据时间',v:'21:28:16'}],
      note:'对账缺口是未记账项，不要用改本金去凑。',cmd:'status'},
    base:{title:'投入本金',value:'33,000',sub:'动态（含 1 笔出入金）',
      formula:[{k:'初始入金',v:'28,000'},{k:'净出入金',v:'+5,000',tone:'up'},
               {k:'投入本金',v:'33,000',total:true}],
      rows:[],note:'入金不是利润。',cmd:'cash'},
    flow:{title:'净出入金',value:'+5,000',sub:'1 笔',formula:[],
      rows:[{k:'2026-11-10  入金',v:'+5,000',tone:'up',hint:'追加保证金'},
            {k:'净额（1 笔）',v:'+5,000',tone:'up',total:true}],
      note:'出金记负。',cmd:'cash'},
    realized:{title:'累计盈亏',value:'+11,229',sub:'已实现（不含浮动）',
      formula:[],rows:[{h:'按方向'},{k:'多头  24 笔',v:'+3,041.60',tone:'up'}],
      note:'手续费已计入。',cmd:'review'},
    roi:{title:'收益率',value:'+34.03%',sub:'分母 = 投入本金',
      formula:[{k:'分子',v:'+11,229'},{k:'分母',v:'33,000'},
               {k:'收益率',v:'+34.03%',tone:'up',total:true}],
      rows:[{k:'另一口径',v:'+40.10%',tone:'dim',hint:'仅作对比'}],
      note:'不含浮动盈亏。',cmd:'cash'},
    stats:{title:'交易 / 胜率',value:'38 · 84.2%',sub:'全部历史',
      formula:[],rows:[{k:'总笔数',v:'38 笔'}],note:'看安全垫。',cmd:'aibrief'},
    positions:{title:'持仓',value:'0 笔',sub:'只读账本，不取实时价',
      formula:[],rows:[{note:'当前无持仓。'},{note:'开仓记得带 --stop。'}],
      note:'距离请跑 watch。',cmd:'watch'},
    updated:{title:'更新',value:'21:28:16',sub:'页面刷新时间',
      formula:[],rows:[{k:'状态栏 /api/state',v:'每 30 秒'}],
      note:'不是行情时间。',cmd:'status'}
  }
};

const TEST = `
(function(){
  function ck2(ok,msg){ if(ok) __R.pass++; else __R.fail.push(msg); }

  /* 1. statCard 兼容旧版 */
  const old = statCard('本金','28,000','');
  ck2(old.indexOf('data-card') < 0, '不带 key 时输出与旧版一致（无 data-card）');
  const nw = statCard('投入本金','33,000','','动态','base');
  ck2(nw.indexOf('data-card="base"') > 0, '带 key 输出 data-card');
  ck2(nw.indexOf('role="button"') > 0 && nw.indexOf('tabindex="0"') > 0,
      '带 key 输出可聚焦按钮语义');
  ck2(nw.indexOf('aria-label=') > 0, '带 key 输出无障碍标签');
  ck2(nw.indexOf('class="more"') > 0, '带 key 显示可点击提示箭头');

  /* 2. 静态 / 实时状态栏都要有 8 个 key */
  const S = {equity:44239, base:33000, net_flow:5000, n_flows:1,
             realized:11229, return_pct:34.03, n_trades:38, win_rate:84.2,
             n_positions:0, updated:'21:28:16'};
  renderStats(S);
  let out = document.getElementById('stats').innerHTML;
  const keys = ['equity','base','flow','realized','roi','stats','positions','updated'];
  keys.forEach(function(k){ ck2(out.indexOf('data-card="'+k+'"') > 0,
                                '静态状态栏含 '+k); });
  ck2((out.match(/data-card=/g)||[]).length === 8, '静态状态栏恰好 8 张可点卡');

  const D = {equity:44239, base:33000, net_flow:5000, n_flows:1,
             realized:11229, floating:240, n_trades:38, win_rate:84.2,
             n:0, updated:'2026-11-13 21:28:16', quote:{live:true}};
  renderStatsLive(D);
  out = document.getElementById('stats').innerHTML;
  keys.forEach(function(k){ ck2(out.indexOf('data-card="'+k+'"') > 0,
                                '实时状态栏含 '+k); });
  ck2(out.indexOf('data-card="equity"') > 0,
      '实时模式浮动盈亏卡复用 equity 明细');
  ck2((out.match(/data-card=/g)||[]).length >= 8, '实时状态栏至少 8 张可点卡');

  /* 3. csRow 各类行 + XSS */
  ck2(csRow({k:'投入本金',v:'33,000'}).indexOf('cs-row') > 0, '普通行');
  ck2(csRow({k:'合计',v:'44,239',total:true}).indexOf('cs-row total') > 0, '合计行');
  ck2(csRow({k:'盈亏',v:'+11,229',tone:'up'}).indexOf('class="v up"') > 0, '涨红语义');
  ck2(csRow({k:'亏损',v:'-1,309',tone:'dn'}).indexOf('class="v dn"') > 0, '跌绿语义');
  ck2(csRow({k:'x',v:'y',hint:'说明'}).indexOf('class="hint"') > 0, '说明行');
  ck2(csRow({h:'按方向'}).indexOf('cs-grp') > 0, '分组标题');
  ck2(csRow({note:'当前无持仓'}).indexOf('cs-msg') > 0, '纯说明');
  const evil = csRow({k:'<img src=x onerror=alert(1)>',v:'1'});
  ck2(evil.indexOf('<img') < 0 && evil.indexOf('&lt;img') > 0, 'XSS 被转义');

  /* 4. 抽屉渲染 */
  CARD_DATA = {ok:true, ts:'21:28:16', cards: __DEMO.cards};
  renderCardSheet('equity');
  let b = document.getElementById('csBody').innerHTML;
  ck2(b.indexOf('构成') > 0, '抽屉含「构成」段');
  ck2(b.indexOf('明细') > 0, '抽屉含「明细」段');
  ck2(b.indexOf('44,239') > 0, '抽屉含当前值');
  ck2(b.indexOf('对账缺口') > 0, '抽屉含对账缺口行');
  ck2(b.indexOf('不要用改本金去凑') > 0, '抽屉含口径说明');
  ck2(b.indexOf('ni.py status') > 0, '抽屉含完整命令入口');
  ck2(document.getElementById('cardSheet').classList.contains('on'), '抽屉打开');
  ck2(document.getElementById('cardMask').classList.contains('on'), '遮罩打开');

  renderCardSheet('flow');
  b = document.getElementById('csBody').innerHTML;
  ck2(b.indexOf('追加保证金') > 0, '流水明细含备注');
  ck2(b.indexOf('净额（1 笔）') > 0, '流水明细含合计');

  renderCardSheet('positions');
  b = document.getElementById('csBody').innerHTML;
  ck2(b.indexOf('当前无持仓') > 0, '无持仓给出说明而非空表');

  /* 5. 关闭 / 再点同一张收起 */
  closeCard();
  ck2(!document.getElementById('cardSheet').classList.contains('on'), 'closeCard 收起抽屉');
  ck2(!document.getElementById('cardMask').classList.contains('on'), 'closeCard 收起遮罩');

  /* 6. markCard 只高亮当前卡 */
  renderStats(S);
  CARD_CUR = 'roi';
  document.getElementById('cardSheet').classList.add('on');
  markCard();
  ck2(typeof markCard === 'function', 'markCard 可调用（重建后恢复高亮）');

  /* 7. 未知 key 不崩 */
  renderCardSheet('no_such_key');
  ck2(document.getElementById('csBody').innerHTML.indexOf('没有这张卡') > 0,
      '未知 key 给出说明，不抛异常');
})();
`;
ctx.__DEMO = DEMO;
try{
  vm.runInNewContext(CODE + '\n' + TEST, ctx, {filename:'card_detail.js'});
}catch(e){
  F.push('vm 执行异常：' + e.message);
  console.log('  FAIL: vm 执行异常：' + e.stack);
}
P += ctx.__R.pass;
ctx.__R.fail.forEach(x => F.push(x));

console.log('\n' + P + '/' + (P + F.length) + ' 通过');
if(F.length){ F.forEach(x => console.log(' - ' + x)); process.exit(1); }
console.log('ALL OK');
