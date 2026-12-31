# -*- coding: utf-8 -*-
"""
沪镍交易风控系统 —— 命令行入口

常用流程：
  python3 ni.py daily                 # 盘前简报（行情+日历+计划）
  python3 ni.py plan --live           # 用实时价生成交易计划
  python3 ni.py open  --price 123250  # 开仓登记
  python3 ni.py watch                 # 持仓监控与建议动作
  python3 ni.py close --id 1 --price 122600
  python3 ni.py fill NI2612 2026/10/09 23:15:49 买开 119130 1  # 成交流水补录
  python3 ni.py close --all          # 按实时价平全部（需确认）
  python3 ni.py review                # 复盘统计
  python3 ni.py dashboard             # HTML 仪表盘
"""
import argparse, os, re, sys
from datetime import datetime

# 输出编码保护：Windows 重定向/管道时 stdout 降级为 gbk，
# 中文与 ✓✕⚠ 会抛 UnicodeEncodeError。必须在导入业务模块前调用。
try:
    import safeio
    safeio.install()
except Exception:
    pass

import engine as E
import market
import analytics
import fillbook as FB
import tradepatch as TP
import universe as U
import reports
import discipline_cmds as DC
import timing as TC
import live as LIVE
import verify as VERIFY
import expand as EXPAND

LINE = "=" * 76
THIN = "-" * 76
HERE = os.path.dirname(os.path.abspath(__file__))


# ---------------------------------------------------------------- 时间归一
# ⚠ 这两个包装存在的唯一理由：engine.py 与 ni.py 分开发布时可能版本不同步
#   （例如只覆盖了 ni.py、engine.py 还是旧的），直接引用 engine 的时间函数
#   会 AttributeError 崩溃，且崩在命令入口、看不出真正原因。
#   这里优先用 engine 的实现，缺失时退回本地等价实现 —— 行为一致，但不会崩。
_DT_FMTS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H",
            "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
            "%Y/%m/%d", "%Y%m%d %H%M", "%Y%m%d%H%M")


def _norm_dt(s):
    """归一成 'YYYY-MM-DD HH:MM'，返回 (字符串, datetime)；失败 ('', None)。"""
    f = getattr(E, "norm_dt", None)
    if f is not None:
        return f(s)
    if s is None:
        return "", None
    t = str(s).strip().replace("T", " ")
    if not t:
        return "", None
    for fm in _DT_FMTS:
        try:
            d = datetime.strptime(t, fm)
            return d.strftime("%Y-%m-%d %H:%M"), d
        except ValueError:
            continue
    return "", None


def _is_future_dt(s):
    """判断补记时间是否在未来。无法解析时返回 False（不替调用方做主）。"""
    f = getattr(E, "is_future_dt", None)
    if f is not None:
        return f(s)
    _, d = _norm_dt(s)
    if d is None:
        return False
    return d > datetime.now()


def _dw(s):
    """显示宽度：中文/全角算 2"""
    return sum(2 if ord(ch) > 127 else 1 for ch in str(s))


def _pad(s, n):
    """按显示宽度右填充"""
    return str(s) + " " * max(0, n - _dw(s))


def _wrap_words(s, width, indent):
    """按空格折行，保证 MA90=128,287 这类 token 完整（v2.24.0）。

    原 _wrap 是逐字符硬切，均线从 5 条扩到 8 条后会把数字劈成两半。
    只用于趋势明细，其它维度仍走 _wrap，排版影响范围最小。
    """
    s = str(s)
    out, cur, w = [], "", 0
    def cw(x):
        return sum(2 if ord(ch) > 127 else 1 for ch in x)
    for tok in s.split(" "):
        need = cw(tok) + (1 if cur else 0)
        if cur and w + need > width:
            out.append(cur); cur, w = tok, cw(tok)
        else:
            cur = (cur + " " + tok) if cur else tok
            w += need
    if cur:
        out.append(cur)
    if not out:
        return "", []
    return out[0], [indent + x for x in out[1:]]

def _wrap(s, width, indent):
    """按显示宽度折行，返回首行与剩余行列表"""
    s = str(s)
    lines, cur, w = [], "", 0
    for ch in s:
        cw = 2 if ord(ch) > 127 else 1
        if w + cw > width:
            lines.append(cur); cur, w = ch, cw
        else:
            cur += ch; w += cw
    if cur:
        lines.append(cur)
    if not lines:
        return "", []
    return lines[0], [indent + x for x in lines[1:]]

def pct2(x):
    return f"{x*100:.2f}%"


def money(x):
    return f"{x:,.0f}"

def _main_code(sym):
    """
    项目代码 -> 连续代码 / 新浪接口代码。

    ⚠ 旧写法 f"{sym}0" 无条件补 0：用户传具体合约 NI2612 会被拼成 NI26120，
      新浪对该码返回跳转脚本页，报「解析失败：location.href='//sina.com'」。
      实测（2026-10-24）：NI2612 日线 205 条、NI0 2814 条；NI26120 与 NI 均失败。

    规则：已含数字（连续码 NI0 或具体合约 NI2612）原样返回；纯字母根代码才补 0。
    """
    s = str(sym or "").strip().upper()
    if any(ch.isdigit() for ch in s):
        return s
    return s + "0"




def default_equity():
    return E.load_config().get("equity", E.DEFAULT_EQUITY)


# ------------------------------------------------------------------ quote
def cmd_quote(a):
    print(LINE)
    print("  实时行情")
    print(THIN)
    syms = None
    if getattr(a, "symbols", None):
        # 兼容两种写法：--symbols NI SS CU（空格）与 --symbols NI,SS,CU（逗号）
        raw = a.symbols
        if isinstance(raw, str):
            raw = [raw]
        # ⚠ 实测坑：--symbols 是 nargs="*"，写 `--symbols NI,SS` 时
        #   argparse 给的是 ["NI,SS"]（单元素，逗号没被拆），
        #   只有 --symbols NI SS 才是 ["NI","SS"]。
        #   所以【每个元素都要再按逗号/空格切一次】，否则 NI,SS 会被
        #   当成一个整体品种名，最后只查出 NI。
        syms = []
        for x in raw:
            for t in re.split(r"[,\s]+", str(x)):
                t = t.strip().upper()
                if t:
                    syms.append(t)
    elif getattr(a, "sectors", None):
        want = [x.strip() for x in a.sectors.split(",")]
        syms = [k for k, v in U.ALL.items() if v["sector"] in want]
    # ① 具体合约归一化：NI2612 / 沪镍2612 → NI
    #    ⚠ 实测坑：quote 只有 --symbols（复数），而 argparse 前缀匹配会把
    #      --symbol 静默当成 --symbols。于是 `quote --symbol NI2612`
    #      解析成 symbols=["NI2612"] → 不在 U.ALL → 被过滤成空
    #      → `syms or list(U.UNIVERSE)` 回退成【全部46品种】。
    #      用户想查 1 个，结果拉了 46 个，还只有一行小字提示被忽略。
    _norm_note = []
    if syms:
        fixed = []
        for x in syms:
            if x in U.ALL:
                fixed.append(x); continue
            # ⚠ 具体合约优先直连：NI2612 -> nf_NI2612（真实盘口/持仓量）。
            #   旧实现无条件降级成主连 NI0，用户查 NI2612 却看到主连价，
            #   而远月合约与主连常有升贴水，价格并不相同。
            #   只有直连失败时才回退主连，并明确标注。
            if market._sina_code_for(x) and market._sina_code_for(x) != market._sina_code_for(_contract_base(x) or x):
                fixed.append(x); continue
            base = _contract_base(x)
            if base and base in U.ALL:
                fixed.append(base)
                _norm_note.append(f"{x}→{base}（直连失败，回退主连）")
            else:
                fixed.append(x)
        syms = fixed
        if _norm_note:
            print(f"  ℹ 已归一化到连续合约行情：{', '.join(_norm_note)}")
            print(f"    合约自身的盘口/持仓量请用：contract --symbol {syms[0]}")
    # 过滤无效代码，避免静默跳过
    if syms:
        bad = [x for x in syms if x not in U.ALL and not market._sina_code_for(x)]
        if bad:
            print(f"  ⚠ 忽略未知品种：{', '.join(bad)}")
        syms = [x for x in syms if x in U.ALL or market._sina_code_for(x)]
        # ② 用户明确指定却全部无效 —— 不要静默回退全部品种
        if not syms:
            print("  没有可查询的有效品种。用 compare 查看全部品种代码")
            print(LINE)
            return
    out = {}
    degraded = []
    for sym in (syms or list(U.UNIVERSE)):
        q, src, stale, warn = market.quote_resilient(sym)
        if not q or not q.get("ok"):
            continue
        out[sym] = q
        if stale > 0:
            degraded.append((sym, src, warn))
        v = U.ALL.get(sym) or {}
        vname = v.get("name") or market._name_of(sym)
        chg = (q["last"] - q["prev_settle"]) / q["prev_settle"] * 100 if q["prev_settle"] else 0
        tag = "" if stale == 0 else f"  【{src}】"
        print(f"  {vname}({sym})  最新 {q['last']:,.2f}  昨结 {q['prev_settle']:,.2f}  "
              f"{chg:+.2f}%{tag}")
        if getattr(a, "verbose", False):
            print(f"      开 {q['open']:,.2f}  高 {q['high']:,.2f}  低 {q['low']:,.2f}  "
                  f"持仓 {money(q['oi'])}  量 {money(q['volume'])}")
        n = market.record_today(sym, q)
        market.cache_price(sym, q["last"])
        if getattr(a, "verbose", False):
            print(f"      已写入日线库（共 {n} 条）")
    if degraded:
        print(THIN)
        print(f"  ⚠ {len(degraded)} 个品种的行情非实时（数据源降级）")
        for sym, src, warn in degraded[:5]:
            print(f"    {sym}: {warn}")
    lme = market.fetch_lme()
    if lme and lme.get("last"):
        print(THIN)
        print(f"  LME镍  最新 {lme['last']} {lme.get('currency','USD')}  "
              f"{lme.get('pct','-')}%   {lme.get('time','')}")
        print("      （外盘参考：国内休市时 LME 仍在交易，是跳空主要来源）")
    print(LINE)
    return out


# ------------------------------------------------------------------ atr
def cmd_atr(a):
    print(LINE)
    if a.set is not None:
        s = market.set_atr(a.symbol.upper(), a.set, a.source or "手动设定")
        print(f"  已设置 {a.symbol.upper()} ATR = {s['value']:,.1f} 元/吨")
    if a.import_csv:
        try:
            n = market.import_csv(a.import_csv, a.symbol.upper())
            print(f"  已导入 {n} 条历史数据 → {a.symbol.upper()}")
        except Exception as e:
            print(f"  导入失败：{e}")
    print("  ATR 状态")
    print(THIN)
    for sym in E.SPECS:
        v, src, n = market.get_atr(sym)
        extra = f"（日线库样本 {n} 天）" if (n and "日线库" in src) else ""
        _nm = U.ALL.get(sym, {}).get("name") or sym
        _px = E.SPECS.get(sym, {}).get("px") or 1.0
        print(f"  {_nm}({sym})  ATR = {v:,.1f} 元/吨   "
              f"占价格 {v/_px*100:.2f}%")
        print(f"      来源：{src}{extra}")
    trs = market.true_ranges(a.symbol.upper())
    if trs:
        print(THIN)
        print(f"  最近 {min(len(trs),10)} 个交易日真实波幅（{a.symbol.upper()}）")
        for d, t in trs[-10:]:
            print(f"    {d}   TR {t:,.0f} 元/吨")
    print(THIN)
    print("  用法：atr --set 1500 --source '文华ATR14'   |   atr --import-csv hist.csv")
    print("  CSV 需含列：date,high,low,close（可选 open,prev_settle）")
    print(LINE)


# ------------------------------------------------------------------ plan
def _resolve_symbol_inputs(sym, style, price=None, atr=None, refresh=False,
                           live=False, quiet=False):
    """
    统一「品种/合约 → 交易计划输入」的口径：入场价 与 ATR。
    plan / wizard / card 共用，避免各走各的。

    ⚠ 修复记录：wizard 与 plan 曾走两条不同的 ATR 路径 ——
        plan   : contract.adjusted_atr（本合约日线 ATR ÷√4 × 流动性放宽）= 1010
        wizard : build_plan 内部 market.get_atr（连续合约 60 分钟线实测）= 601
      同一笔 NI2612 日内交易，止损宽度差 1.68 倍，且方向是「wizard 更窄」：
        · 风险额被算小 →「单笔风险 ≤ 3%」这项检查形同虚设（不是真的评估
          了风险，而是靠缩窄止损把数字做小）
        · 实盘按这个窄止损挂单，会被日内噪声扫掉
      入场价同样不一致：wizard 对具体合约回退到 E.SPECS['NI']['px']
      （硬编码 124000），而 plan 用合约自己的最新价。

    返回 dict(ok, base, price, atr, cd, lines)；lines 为待打印的展示行。
    """
    base = (sym or "").upper()
    cd = None
    lines = []
    if base and base not in U.ALL:
        import contract as CT
        cd = CT.describe(base, refresh=refresh, style=style)
        if not cd.get("ok"):
            return dict(ok=False, continuous=bool(cd.get("continuous")),
                        msg=cd.get("msg") or "", base=cd.get("base"))
        base = cd["base"]                       # 后续按品种规格计算
        if price is None:
            price = cd["last"]                  # 用该合约自己的价格
        if atr is None:
            _adj = CT.adjusted_atr(cd, style)
            if _adj:
                atr = _adj["adjusted"]
                cd["_atr_note"] = _adj
        liq = cd["liquidity"]
        lines += [LINE,
                  f"  自定义合约  {cd['code']}  {cd.get('name')}  {cd.get('month')}",
                  THIN,
                  f"  现价 {money(cd['last'])}   昨结 {money(cd['prev_settle'])}",
                  f"  持仓量 {cd['oi']:,.0f}   成交量 {cd['volume']:,.0f}   "
                  f"价差 {(cd.get('spread') or 0):,.0f}",
                  f"  到期 {cd['expiry']}（距 {cd['days_left']} 天）",
                  f"  流动性 {liq['level']}  止损放宽 ×{liq['mult']:.2f}   {liq['note']}"]
        if cd.get("_atr_note"):
            an = cd["_atr_note"]
            lines.append(f"  ATR {an['raw']:,.0f} → {an['adjusted']:,.0f}（{an['note']}）")
        for w in cd.get("warnings", []):
            lines.append(f"  {w}")
        lines.append(THIN)
    # 入场价：连续合约补本地缓存价，避免回退到 U.REF_PRICE（源码写死的静态值）
    _px_src = "本合约最新价" if cd else ""
    if price is None:
        _c = market.cached_price(base)
        if _c and _c.get("px"):
            price = _c["px"]
            _px_src = "本地缓存价"
    if live:
        q = market.fetch_symbol(base)
        if q and q.get("ok"):
            price = q["last"]
            _px_src = "实时抓取"
            market.record_today(base, q)
            market.cache_price(base, q["last"])
            lines.append(f"  （实时价 {money(q['last'])}，已写入日线库）")
        else:
            lines.append("  ⚠ 实时抓取失败，使用参考价")
    if atr is None:
        atr, _src, _ = market.get_atr(base, style=style)
        if not quiet:
            lines.append(f"  （ATR {atr:,.0f} 元/吨，来源：{_src}）")
    if not quiet:
        if price:
            if _px_src:
                lines.append(f"  （入场价 {money(price)}，来源：{_px_src}）")
        else:
            lines.append("  ⚠ 未取到实时价，入场价将回退【内置参考价】—— "
                         "这是源码里写死的静态值，不随行情变动；"
                         "请用 --price 传入真实成交价")
    return dict(ok=True, base=base, price=price, atr=atr, cd=cd, lines=lines,
                price_source=_px_src)


def cmd_plan(a):
    _r = _resolve_symbol_inputs(a.symbol, a.style, price=getattr(a, "price", None),
                                atr=getattr(a, "atr", None),
                                refresh=getattr(a, "refresh", False),
                                live=getattr(a, "live", False),
                                quiet=getattr(a, "quiet", False))
    if not _r["ok"]:
        if _r.get("continuous"):
            sys.exit(f"{_r['msg']}（例：{_r['base']}2612）")
        sys.exit(f"{_r['msg']}。可选 {len(U.ALL)} 个品种，如 NI SS CU RB M C AU")
    sym, atr, a.price = _r["base"], _r["atr"], _r["price"]
    for _ln in _r["lines"]:
        print(_ln)

    # trend 风格门禁：trend 2 笔抽走净利润的 3.85 倍，默认禁用
    try:
        _tr = E.load_trades()
        _cfg = E.load_config()
        _blk, _why = DC.trend_block(a.style, _cfg, _tr)
        if _blk is True:
            print(LINE)
            print(f"  ⛔ 已拦截：风格 trend 被禁用")
            print(THIN)
            print(f"  {_why}")
            print(THIN)
            print("  改用 intraday 或 swing。手动开放：ni.py config --trend on")
            print(LINE)
            return
        elif _blk == "limited":
            print(LINE)
            print(f"  ⚠ 风格 trend 已被限额")
            print(f"  {_why}")
            print(LINE)
    except Exception:
        pass

    p = E.build_plan(sym, a.style, a.side, entry=a.price, atr=atr,
                     equity=a.equity, risk=a.risk, qty=a.qty, rr=a.rr)
    print(LINE)
    if not p["ok"]:
        print("  无法生成计划")
        print(THIN)
        print("  " + p["msg"])
        # 不只说"不行"，要说"怎样才行"
        try:
            _cfg2 = E.load_config()
            _pw = DC.plan_pathways(sym, a.equity, _cfg2,
                                   stop_w=(atr * U.ALL.get(sym, {}).get("mult", 1)
                                           * E.STYLES[a.style].get("stop_mult", 1))
                                   if atr else None)
            print(THIN)
            print("  【可达路径】")
            print(f"    A 提高权益：需 {money(_pw['need_equity'])} 元"
                  f"（还差 {money(_pw['equity_gap'])}）"
                  f"  ← 卡在【{_pw.get('need_reason','止损')}】")
            if _pw.get("need_detail"):
                print(f"        {_pw['need_detail']}")
            print(f"    B 提高单笔风险到 {_pw['need_risk_pct']*100:.2f}%"
                  f"（当前 {_pw['risk_pct']*100:.1f}%）—— 代价是单笔波动更大，不建议")
            if _pw["alts"]:
                print(f"    C 换品种（当前账户可做的）：")
                for x in _pw["alts"][:5]:
                    print(f"        {x['sym']:<5} {x['name']:<6} "
                          f"1手止损 {money(x['stop_w']):>7}  "
                          f"可开 {x['max_lots']:.2f} 手  "
                          f"保证金占 {x['margin_share']*100:.0f}%")
            ok_st = [x for x in _pw["styles"] if x["ok"]]
            if ok_st:
                print(f"    D 换风格（止损更窄）：")
                for x in ok_st:
                    print(f"        {x['style']:<9} {x['name']:<8} "
                          f"止损 {money(x['stop_w'])} 元")
        except Exception as _e:
            print(f"  （可达路径暂不可用：{type(_e).__name__}）")
        print(LINE)
        return
    sp, st = p["spec"], p["style_cfg"]
    print(f"  交易计划  {sp['name']}({sym})  {st['name']}  {'做多' if p['side']=='long' else '做空'}")
    print(f"  账户权益 {money(p['equity'])} 元   入场 {money(p['entry'])} 元/吨")
    print(THIN)
    print(f"  开仓手数        {p['qty']} 手   ← 由风险预算倒推，硬上限 {sp['max_qty']} 手")
    print(f"  止损宽度        {money(p['stop_w'])} 元/吨  ({p['stop_w']/p['entry']*100:.2f}%，{st['stop_mult']}×ATR)")
    print(f"  止损价          {money(p['stop'])}")
    print(f"  目标价          {money(p['target'])}   盈亏比 {p['rr']:.0f}:1")
    print(THIN)
    print(f"  单笔风险        {money(p['r_amt'])} 元  = 账户 {p['risk_pct']*100:.2f}%")
    print(f"  名义敞口        {money(p['notional'])} 元  = 账户 {p['notional_x']:.2f} 倍")
    print(f"  保证金占用      {money(p['margin'])} 元  = 账户 {p['margin_pct']*100:.1f}%")
    print(f"  1个停板损失     {money(p['limit_loss'])} 元  = 账户 {p['limit_loss_pct']*100:.1f}%  (停板 {sp['limit']*100:.0f}%)")
    if p["mc_drop"] is not None:
        print(f"  触发追保需跌    {p['mc_drop']*100:.1f}%")
    try:
        import slippage as SL
        sl = SL.predict(sym, "stop", atr=p["atr"], qty=p["qty"], level="med")
        sl9 = SL.predict(sym, "stop", atr=p["atr"], qty=p["qty"], level="p90")
        slip_r = p["r_amt"] + sl["amount"]
        slip_r9 = p["r_amt"] + sl9["amount"]
        print(THIN)
        print("  滑点修正（止损单不会按触发价成交）")
        print(f"    计划风险      {money(p['r_amt']):>8} 元  = 账户 {p['risk_pct']*100:.2f}%")
        print(f"    +常态滑点     {money(sl['amount']):>8} 元  （{sl['ticks']:.1f} tick，{sl['source']}）")
        print(f"    实际风险(中位) {money(slip_r):>8} 元  = 账户 {slip_r/p['equity']*100:.2f}%")
        print(f"    实际风险(P90)  {money(slip_r9):>8} 元  = 账户 {slip_r9/p['equity']*100:.2f}%  ← 据此设防")
        if slip_r9 / p["equity"] > 0.03:
            print(f"    ⚠ P90 实际风险超出 3% 单笔预算 → 减手数、缩止损或换品种")
    except Exception as e:
        print(f"  （滑点模型暂不可用：{type(e).__name__}）")

    print(THIN)
    print("  移动止损阶梯（只上移，不下移）")
    for l in p["ladder"]:
        print(f"    {l['level']:>5}  触发价 {money(l['px']):>9}   止损上移至 {money(l['stop']):>9}   {l['action']}")

    print(THIN)
    ad = p["addon"]
    if ad["enabled"]:
        print(f"  浮盈加仓        触发 {money(ad['trigger'])} → 加至 {ad['new_qty']} 手，两手止损移到成本价")
        print(f"                  {ad['note']}")
    else:
        print(f"  浮盈加仓        {ad['note']}")

    print(THIN)
    print("  跳空情景（隔夜/跨节，按最坏成交价估）")
    seen = set()
    for g in p["gap"]:
        if (g["gap"], g["qty"]) in seen:
            continue
        seen.add((g["gap"], g["qty"]))
        tag = "当前手数" if g["qty"] == p["qty"] else "加仓后"
        print(f"    跳空 {g['gap']*100:>4.0f}%  {tag}({g['qty']}手)  亏损 {money(g['loss']):>8} 元  ({g['pct']*100:>4.1f}%)")

    # 自适应熔断阈值
    try:
        ac = E.adaptive_circuit(sym, a.style, equity=a.equity)
        print(THIN)
        print("  熔断阈值（按本品种颗粒度自适应）")
        print(f"    连亏 {ac['consec_loss']} 笔  日亏 {ac['day_loss']*100:.0f}%  "
              f"周回撤 {ac['week_dd']*100:.0f}%  月回撤 {ac['month_dd']*100:.0f}%")
        print(f"    {ac['note']}")
        if ac["infeasible"]:
            print("    → 固定『连亏2笔』对本品种无效：1 手的损失就已超预算，"
                  "问题在品种颗粒度，不在纪律")
    except Exception:
        pass

    print(THIN)
    warn = []
    if p["risk_pct"] > 0.03:
        warn.append(f"单笔风险 {p['risk_pct']*100:.2f}% 超过 3% 上限 → 建议放弃本笔")
    if p["margin_pct"] > 0.30:
        warn.append(f"保证金占用 {p['margin_pct']*100:.1f}% 超过 30% → 先平弱势仓位")
    if p["qty"] >= 2:
        warn.append(f"{p['qty']} 手：1个停板亏账户 {p['limit_loss_pct']*100:.1f}%；"
                    + ("日内须在 14:50 前全部清仓" if a.style == "intraday"
                       else "波段跨隔夜，建议降至 1 手或用买入期权封顶"))
    s = E.stats(a.equity)
    if s["halted"]:
        warn.append("账户处于熔断状态，禁止开新仓：" + "；".join(s["breaches"]))
    c = E.session_check()
    if a.style == "intraday" and not c["intraday_ok"]:
        warn.append(f"当前非日盘交易时段（{c['session'] or c['hint']}），日内单不宜建立")
    for d, delta, txt in E.calendar_alerts(3):
        warn.append(f"{delta}天后 {d} {txt}")
    _KI = {"margin": "提保", "nonight": "无夜盘", "gap": "跳空", "manual": "人工"}
    for d, delta, k, txt in E.calendar_extra_alerts(3):
        warn.append(f"{delta}天后 {d} [{_KI.get(k, k)}] {txt}")
    if warn:
        print("  ⚠ 警告")
        for w in warn:
            print("    - " + w)
    else:
        print("  ✓ 通过风控校验（单笔风险 ≤3%、占用 ≤30%、时段正确、无近期风险事件、未熔断）")
    print(LINE)
    return p


# ------------------------------------------------------------------ 开/平仓
def _check_at(a, what):
    """校验 --at 补记时间。

    返回归一化后的 'YYYY-MM-DD HH:MM'，未指定返回 None。
    ⚠ 两处必须硬拒而不是静默回落 now()：
      1) 格式解析不出来 —— 用户以为写了 10-09，实际落到今天，账本静默错位；
      2) 未来时间 —— 补记的是已发生的成交，未来的必然是笔误。
    """
    raw = getattr(a, "at", None)
    if raw is None or not str(raw).strip():
        return None
    s, d = _norm_dt(raw)
    if d is None:
        print(LINE)
        print(f"  ⛔ --at 时间无法解析：{raw!r}")
        print(THIN)
        print("  可写：2026-10-09 23:15 / 2026/10/09 23:15:49 / 2026-10-09")
        print(f"  不指定 --at 则按当前时刻记{what}。")
        print(LINE)
        sys.exit(2)
    if _is_future_dt(raw):
        print(LINE)
        print(f"  ⛔ --at 是未来时间：{s}")
        print(THIN)
        print(f"  {what}补记的应是已发生的成交，未来时间多半是笔误（年份写错？）。")
        print(f"  当前 {E.now().strftime('%Y-%m-%d %H:%M')}。"
              f"确认要这么记请去掉 --at 手动改档，或先核对系统时间。")
        print(LINE)
        sys.exit(2)
    return s


def cmd_open(a):
    # ⚠ 时间校验放在最前面：格式错了就该立刻说，别让用户填完一堆参数、
    #   甚至做完风控计算才被告知 --at 写错了（实测原位置在 build_plan 之后，
    #   账户小的时候还会先被保证金拦一道，错误信息完全对不上）。
    _at = _check_at(a, "开仓")
    raw = a.symbol.upper()
    sym = raw
    _contract = ""
    # 支持具体合约：open --symbol NI2612
    if raw not in U.ALL:
        import contract as CT
        d = CT.describe(raw, style=a.style)
        if not d.get("ok"):
            sys.exit(d.get("msg"))
        sym, _contract = d["base"], d["code"]
        if a.price is None:
            a.price = d["last"]
        if a.atr is None:
            adj = CT.adjusted_atr(d, a.style)
            if adj:
                a.atr = adj["adjusted"]
        print(f"  （自定义合约 {d['code']} {d['month']}，"
              f"流动性 {d['liquidity']['level']}，"
              f"ATR 已按 ×{d['liquidity']['mult']:.2f} 放宽）")
    p = E.build_plan(sym, a.style, a.side, entry=a.price,
                     equity=a.equity, qty=a.qty, atr=a.atr)
    if not p["ok"]:
        sys.exit(p["msg"])
    s = E.stats(a.equity)
    if s["halted"]:
        print(LINE)
        print("  ⛔ 账户熔断中，禁止开仓")
        for b in s["breaches"]:
            print("    - " + b)
        print(LINE)
        return

    # ── 纪律闸门（唯一执法点）
    # ⚠ 此前 open 命令没有任何纪律校验：trend 门禁只挂在 plan 上，
    #   频率预算和亏损硬上限只挂在 watch/freq 上。实测 open --style trend
    #   能直接开仓成功。此处强制调用 pretrade_gate 补齐。
    _gate = {"blocked": False, "blocks": [], "warns": []}
    try:
        _gate = DC.pretrade_gate(sym, a.style, a.side, a.equity, plan=p)
    except Exception:
        pass
    if _gate["blocks"] or _gate["warns"]:
        print(LINE)
        print("  纪律闸门")
        print(THIN)
        for _ic, _tx in _gate["blocks"]:
            print(f"  {_ic} {_tx}")
        for _ic, _tx in _gate["warns"]:
            print(f"  {_ic} {_tx}")
        if _gate["blocked"]:
            if not getattr(a, "force", False):
                print(THIN)
                print("  ⛔ 已拦截，未开仓。"
                      "确认后果可用 --force 强行开仓（记为违规）")
                print(LINE)
                return
            print(THIN)
            print("  ⚠ --force 已生效：强行开仓，本笔记为违规")
        print(LINE)
    _forced = bool(_gate["blocked"]) and getattr(a, "force", False)
    if _forced:
        a.note = (a.note + " ｜违规：绕过纪律闸门").strip(" ｜")
    row = E.open_position(sym, a.style, a.side, p["entry"], p["qty"],
                          p["stop"], p["target"], atr=p["atr"], note=a.note,
                          deadline=a.deadline, contract=_contract,
                          opened_at=_at)
    print(LINE)
    _cn = row.get('contract') or ''
    print(f"  已开仓 #{row['id']}  {U.ALL.get(row['symbol'],{}).get('name') or row['symbol']}"
          + (f" {_cn}" if _cn else "") +
          f" {'多' if row['side']=='long' else '空'} {row['qty']}手 @ {money(row['entry'])}")
    print(THIN)
    print(f"  止损 {money(row['stop'])}   目标 {money(row['target'])}")
    print(f"  单笔风险 {money(p['r_amt'])} 元（{p['risk_pct']*100:.2f}%）  保证金占用 {p['margin_pct']*100:.1f}%")
    if a.deadline:
        print(f"  最迟平仓日 {a.deadline}")
    print(THIN)
    print("  下一步：watch 查看持仓状态，close 平仓并自动记账")
    print(LINE)


def _resolve_exit_price(sym, pos=None):
    """
    取实时价；取不到返回 None（调用方必须显式处理，不可静默回退）

    ⚠ pos 不为 None 时，优先用持仓【自身合约】取价（NI2612 → nf_NI2612），
      而不是品种主力（NI → nf_NI0）。
      实测两者差 240 元：空单 @122,060 真实浮盈 -10 元，用主力价会显示 +230，
      方向都能反。批量平仓要按真实价估盈亏并记账，不能拿主力价糊弄。
    """
    if pos is not None:
        try:
            px, _src = _position_price(pos)
            if px:
                return float(px)
        except Exception:
            pass
    try:
        q = market.fetch_symbol(sym)
        if q and q.get("ok") and q.get("last"):
            return float(q["last"])
    except Exception:
        pass
    return None


def cmd_close(a):
    _at = _check_at(a, "平仓")
    # ------------------------------------------------------ 批量平仓
    if getattr(a, "all", False):
        pos = E.load_positions()
        print(LINE)
        print("  批量平仓（--all）")
        if not pos:
            print(THIN)
            print("  当前无持仓，无需平仓。")
            print(LINE)
            return
        # 先把价取齐：任何一笔取不到就整体中止，
        # 避免"平了一半才发现另一半没价"这种不可逆的半截状态。
        plan = []
        missing = []
        for p in pos:
            # ⚠ 必须传 pos：按持仓自身合约（NI2612）取价，不能用主力 NI0
            px = _resolve_exit_price(p["symbol"], pos=p)
            if px is None:
                missing.append(f"#{p['id']} {p['symbol']}")
            else:
                plan.append((p, px))
        print(THIN)
        for p, px in plan:
            sp = E.spec(p["symbol"], px)
            sd = "多" if p["side"] == "long" else "空"
            _c = (p.get("contract") or "").strip()
            _src = f"  [{_c}]" if _c else ""
            print(f"  #{p['id']}  {sp['name']}{_src} {sd} {p['qty']}手 "
                  f"@ {money(p['entry'])}  →  现价 {money(px)}")
        if missing:
            print(THIN)
            print(f"  ⚠ 以下持仓取不到实时价，已【整体中止】未平任何仓：")
            for m in missing:
                print(f"     {m}")
            print()
            print("  实时价缺失时不回退参考价 —— 用错误价格平仓等于记假账。")
            print("  可等行情恢复后重试，或对单笔用 close --id N --price 手填价。")
            print(LINE)
            return
        # ⚠ 预估必须与实平同口径，否则用户会看到两个对不上的数：
        #   原用 position_pnl（fee=False，盯盘口径，不含出场费）
        #   实平走 add_trade → pnl(fee=True，双边手续费）。
        #   实测同 3 笔：预估 -770 vs 实平 -822，差 52 元，纯属口径不一致。
        #   这里改用 fee=True 的含费口径，预估 ≈ 实平。
        total = 0.0
        for p, px in plan:
            total += E.pnl(E.spec(p["symbol"], px), p["side"],
                           p["entry"], px, p["qty"], fee=True)
        print(THIN)
        print(f"  共 {len(plan)} 笔，按现价平仓合计盈亏约 {money(total)} 元"
              f"（含双边手续费；实际值随行情微动）")
        print(LINE)
        if not getattr(a, "yes", False):
            try:
                ans = input("  ⚠ 确认全部平仓？请输入 y 继续，其它任意键取消：")
            except EOFError:
                ans = ""
            if str(ans).strip().lower() not in ("y", "yes"):
                print("  已取消，未做任何改动。")
                print(LINE)
                return
        ok_n = 0
        sum_pnl = 0.0
        fails = []
        for p, px in plan:
            t, err = E.close_position(p["id"], px, a.reason, a.violation,
                                    closed_at=_at)
            if err:
                fails.append(f"#{p['id']}：{err}")
                continue
            ok_n += 1
            sum_pnl += t["pnl"]
            print(f"  ✓ 已平 #{p['id']}  {money(p['entry'])} → {money(px)}   "
                  f"{money(t['pnl'])} 元")
        print(LINE)
        print(f"  完成：成功 {ok_n} 笔 / 共 {len(plan)} 笔，合计盈亏 {money(sum_pnl)} 元")
        if ok_n:
            _eq = E.load_config().get("equity")
            print(f"  账户权益已同步为 {money(_eq)} 元（基准 + 累计已实现盈亏）")
        if fails:
            print()
            print("  ⚠ 以下未平成功（持仓仍在，可重试）：")
            for f in fails:
                print(f"     {f}")
        print(LINE)
        cmd_status(argparse.Namespace(equity=None))
        return

    # ------------------------------------------------------ 单笔平仓
    if a.id is None or a.price is None:
        print(LINE)
        print("  请指定 --id 与 --price，或用 --all 按实时价平掉全部持仓")
        print(LINE)
        return
    t, err = E.close_position(a.id, a.price, a.reason, a.violation,
                              closed_at=_at)
    print(LINE)
    if err:
        print(f"  {err}")
    else:
        print(f"  已平仓 #{a.id}   出场价 {money(a.price)}")
        print(THIN)
        print(f"  盈亏 {money(t['pnl'])} 元" + ("   【违规】" if t["violation"] else ""))
        _d = t.get("_equity_delta")
        if _d is not None and abs(_d) > 1e-6:
            print(f"  账户权益 {money(t['_equity'] - _d)} → {money(t['_equity'])} 元"
                  f"（已同步本笔盈亏）")
        if t["note"]:
            print(f"  备注 {t['note']}")
    print(LINE)
    if not err:
        cmd_status(argparse.Namespace(equity=None))


def _position_price(p):
    """
    取持仓的【真实】现价。

    ⚠ 原代码直接 market.fetch_symbol(p["symbol"]) —— 而 positions 里
      symbol 存的是抽象品种 NI，抓的是 nf_NI0（主力/连续合约），
      并不是你实际持有的 NI2612。持仓里明明存了 contract 字段却没用。

      实测：NI0 121,870 vs NI2612 122,110，差 240 元。
      空单 @122,060 的真实浮盈是 -10 元，却被显示成 +230 元 ——
      金额差 240 元，而且【方向从亏变成赚】。

      后果不止显示：距止损/距目标/止损触发判断全部基于错误价格，
      240 元的偏差占止损宽度(1,010)的 24%，足以造成该止损时没提醒。

    返回 (价格, 来源标签)；都失败返回 (None, None)
    """
    import market
    code = (p.get("contract") or "").strip().upper()
    sym = (p.get("symbol") or "").strip().upper()
    # v2.20.4：先走共享行情桥（界面常驻 TqSDK 快照）。否则 watch --live
    # 仍拿新浪 nf_NI2612 的日盘收盘价复核夜盘浮盈，与盘口/顶栏继续打架。
    try:
        import live as _LIVE
        for _k in (code, sym):
            if not _k:
                continue
            _qpx, _qsrc, _qwarn, _qmeta = _LIVE._quote(_k)
            if _qmeta.get("hub") and _qpx > 0:
                return _qpx, "TqSDK·" + _k
    except Exception:
        pass
    if code:
        try:
            import contract as CT
            q = CT.fetch_contract(code)
            if q.get("ok") and q.get("last"):
                return q["last"], code
        except Exception:
            pass
    if sym:
        try:
            q = market.fetch_symbol(sym)
            if q and q.get("ok") and q.get("last"):
                tag = sym + "（未取到具体合约价，回退连续合约）" if code else sym
                return q["last"], tag
        except Exception:
            pass
    return None, None


def cmd_watch(a):
    pos = E.load_positions()
    print(LINE)
    print("  持仓监控")
    # ⚠ watch 是盘中盯盘最常用的命令，但原本【没有】日内强平时间提醒 ——
    #   只有 check 有。用户盯盘时看 watch，反而看不到"该平仓了"，
    #   而"日内不留仓"是本系统最硬的纪律。补上：按当前时段给动作指令。
    try:
        _c = E.session_check()
        _sess = _c.get("session")
        _t = _c.get("time", "")
        if _sess == "日盘③":
            print(THIN)
            print(f"  ⏰ {_t} 已进入尾盘：14:30 起执行时间止损，14:50 前【必须】清仓")
            print("     未触发止损/目标也要平 —— 日内单不留隔夜敞口")
        elif _sess == "日盘①":
            print(THIN)
            print(f"  ⏰ {_t} 开盘 30 分钟内：只看不动，不追跳空")
        elif _sess and _sess.startswith("夜盘"):
            print(THIN)
            print(f"  ⏰ {_t} 夜盘时段：对应 LME 活跃期，跳空大，建议不持有隔夜敞口")
    except Exception:
        pass
    if not pos:
        print(THIN)
        print("  当前无持仓。用 open 命令登记开仓。")
        print(LINE)
        return
    for p in pos:
        px = a.price
        _src = ""
        if px is None or a.live:
            # ⚠ 必须用持仓自身的合约取价（NI2612），不能用品种主力（NI0）
            px, _src = _position_price(p)
            if px is None:
                px = a.price
        if px is None:
            px = p["entry"]
            tag = "（用入场价估算，建议 --price 指定或 --live）"
        else:
            tag = ""
        # 显示价格来源，让用户知道算的是哪个合约
        if _src and _src.startswith("TqSDK"):
            tag += f"  来源 {_src}"
        elif _src and _src != (p.get("contract") or ""):
            tag += f"  ⚠ 价格来源 {_src}"
        stt = E.position_state(p, px, a.equity)
        print(THIN)
        nm = U.ALL.get(p["symbol"], {}).get("name") or p["symbol"]
        _c = p.get("contract") or ""
        # ⚠ positions 用 opened、trades 用 opened_at；旧记录可能都没有，
        #   直接索引会让 watch 整条崩溃。缺则显示"—"。
        _op = p.get("opened") or p.get("opened_at") or "—"
        print(f"  #{p['id']}  {nm}" + (f" {_c}" if _c else "") + " "
              f"{'多' if p['side']=='long' else '空'} {p['qty']}手 @ {money(p['entry'])}"
              f"  开仓 {_op}")
        print(f"      现价 {money(px)} {tag}")
        _r_ok = stt.get("r_valid", True)
        _r_txt = f"{stt['r_mult']:+.2f}R" if _r_ok else "R —（未设止损，算不了）"
        print(f"      浮动盈亏 {money(stt['pnl'])} 元 ({stt['pct']*100:+.2f}%)   {_r_txt}")
        # ⚠ 原来只给「距止损/距目标」的距离，绝对价位要用户拿现价反推
        #   （现价 119,770 距止损 2,770 → 止损其实是 117,000）。
        #   盯盘时心算减法很不划算，夜盘跳空时更危险；而 stop/target
        #   本来就是开仓时写进持仓的确定值，直接显示即可。
        #   距离仍保留（判断"还有多远"更直观），触发状态一并标出。
        _ds, _dt = stt.get("dist_stop"), stt.get("dist_tgt")
        _sp, _tg = p.get("stop"), p.get("target")

        def _lvl(v, d, hit, label, hit_txt):
            if not isinstance(v, (int, float)):
                return f"{label} —（开仓时未设）"
            s = f"{label} {money(v)}"
            if isinstance(d, (int, float)):
                s += f"（距 {money(abs(d))} 元/吨）"
            if hit:
                s += hit_txt
            return s

        print("      " + _lvl(_sp, _ds, stt.get("hit_stop"), "止损", "  ⛔ 已击穿")
              + "    " + _lvl(_tg, _dt, stt.get("hit_tgt"), "目标", "  🎯 已到达"))
        print(f"      保证金占用 {money(stt['margin'])}   1个停板损失 {money(stt['limit_loss'])} 元")
        print(f"      → {stt['action']}")
        # 行为层提醒：处置效应 / 亏损硬上限 / 方向偏好
        try:
            _tr = E.load_trades()
            _cfg = E.load_config()
            for _ic, _tx in DC.behavior_alerts(p, px, a.equity, _tr, _cfg, stt):
                print(f"      {_ic} {_tx}")
        except Exception:
            pass
        # 追踪止盈（已保存的）
        try:
            _stt = DC._load_state().get(str(p["id"]))
            if _stt:
                _tp = _stt.get("trail")
                _hit = (px <= _tp) if p["side"] == "long" else (px >= _tp)
                print(f"      🎯 追踪止盈 {money(_tp)}"
                      f"（峰值 {money(_stt.get('peak',0))}，"
                      f"{_stt.get('atr_mult',1.5)}×ATR）"
                      + ("  ⛔ 已触发 —— 执行止盈" if _hit else ""))
        except Exception:
            pass
        # 移动止损状态（持久化）—— 原 watch 每次都重复"该移到成本价"，
        # 不记得用户移没移。这里读 position['trail'] 给出真实状态。
        try:
            import advanced as AD
            ts = AD.trail_state(p, px)
            if ts:
                if ts["hist"]:
                    last = ts["hist"][-1]
                    print(f"      📌 止损已移 {len(ts['hist'])} 次："
                          f"{money(last['frm'])} → {money(last['to'])}"
                          f"（{ts['locked_txt']}）")
                else:
                    print(f"      📌 止损未移动（初始 {money(ts['stop0'])}）")
                if ts["need_move"]:
                    print(f"      ⬆ {ts['action']}")
                    print(f"         执行：ni.py move-stop --id {p['id']} "
                          f"--price {ts['next_stop']:.0f}")
        except Exception:
            pass
    print(THIN)
    s = E.stats(a.equity)
    if s["halted"]:
        print("  ⛔ 熔断：" + "；".join(s["breaches"]))
    for d, delta, txt in E.calendar_alerts(5):
        print(f"  ⚠ {delta}天后 {d} {txt}")
    print(LINE)


# ---------------------------------------------------------- tech-verify
def cmd_techverify(a):
    """技术指标评级的历史验证"""
    import advanced as AD
    import history as HS
    print(LINE)
    print("  技术指标评级 · 历史验证")
    print("  （逐日滚动计算评级 → 统计之后 N 日的前瞻收益）")
    print(THIN)

    syms = [a.symbol] if a.symbol else ["NI", "SS", "CU", "RB", "C"]
    allres = {}
    for sym in syms:
        code = _main_code(sym)
        rows = HS.load(code)
        if not rows or len(rows) < 200:
            print(f"  {sym}: 历史数据不足（需 ≥200 根日线）")
            continue
        r = AD.tech_verify(rows, forward=a.forward, step=a.step,
                           max_bars=a.bars)
        if not r:
            print(f"  {sym}: 有效样本不足")
            continue
        allres[sym] = r

    if not allres:
        print("  无有效结果。先跑 ni.py history --do update --symbol XX")
        print(LINE)
        return

    for sym, r in allres.items():
        d = r["directional"]
        print(f"  【{sym}】前瞻 {r['forward']} 日   样本 {r['n']} 天")
        print(f"      基准（同期任意时刻持有） {r['base_long']*100:+.2f}%")
        print(THIN)
        print(f"      {'评级':<10}{'样本':>6}{'胜率':>8}{'均值':>10}{'超额':>10}")
        for b in ["强烈看多", "看多", "中性", "看空", "强烈看空"]:
            v = r["buckets"].get(b)
            if not v:
                continue
            print(f"      {b:<10}{v['n']:>6}{v['win_rate']*100:>7.1f}%"
                  f"{v['avg_ret']*100:>+9.2f}%{v['excess']*100:>+9.2f}%")
        print(THIN)
        print(f"      方向性信号  n={d['n']}  胜率 {d['win_rate']*100:.1f}%  "
              f"均值 {d['avg_ret']*100:+.2f}%  超额 {d['excess']*100:+.2f}%")
        ex = r.get("extreme")
        if ex:
            print(f"      极端信号(|分|≥50)  n={ex['n']}  胜率 "
                  f"{ex['win_rate']*100:.1f}%  超额 {ex['excess']*100:+.2f}%")
        ic = r.get("ic")
        print(f"      信息系数 IC {ic:+.3f}" if ic is not None
              else "      信息系数 IC 样本不足")
        print()

    print(THIN)
    print("  怎么读这几列：")
    print("   · 超额 = 信号收益 − 同期基准。只看绝对收益会把样本期的涨跌")
    print("     误判成指标能力，超额才是指标的真实贡献。")
    print("   · IC = 评级分与前瞻收益的相关性。>0.05 算弱有效，>0.10 可用。")
    print("   · 胜率 <50% 但超额 >0 也可能有效（对时赚得多、错时亏得少）。")
    print("  ⚠ 样本 <100 时结论不显著，仅作参考。")
    print(LINE)


# ---------------------------------------------------------- volcone
def cmd_volcone(a):
    """波动率锥：当前波动率在历史中的分位"""
    import advanced as AD
    import history as HS
    print(LINE)
    print("  波动率锥 · 波动率环境分位")
    print(THIN)
    syms = [a.symbol] if a.symbol else ["NI", "SS", "CU"]
    for sym in syms:
        code = _main_code(sym)
        rows = HS.load(code)
        if not rows or len(rows) < 120:
            print(f"  {sym}: 历史数据不足")
            continue
        r = AD.volcone(rows)
        if not r:
            print(f"  {sym}: 样本不足")
            continue
        print(f"  【{sym}】{r['regime']}   综合分位 {r['mid_pct']*100:.0f}%"
              f"   （{r['bars']} 根日线）")
        print(f"      {'窗口':<8}{'已实现波动':>10}{'分位':>8}"
              f"{'中位':>9}{'P25':>9}{'P75':>9}")
        for w in r["windows"]:
            print(f"      {w['window']:>3}日   {w['cur']*100:>8.1f}%"
                  f"{w['pct']*100:>7.0f}%{w['median']*100:>8.1f}%"
                  f"{w['p25']*100:>8.1f}%{w['p75']*100:>8.1f}%")
        if r["atr"]:
            ap = r["atr"]
            print(f"      ATR14 当前 {ap['current']:,.0f}  "
                  f"分位 {ap['pct']*100:.0f}%  中位 {ap['median']:,.0f}")
        print(f"      → {r['advice']}")
        print()
    print(THIN)
    print("  用法：分位高 → 止损放宽、仓位下调；分位低 → 可收紧止损，")
    print("        但警惕波动率压缩后的爆发（低分位常伴随后续放大）。")
    print(LINE)


# ---------------------------------------------------------- budget
def cmd_pullback(a):
    """收盘回落率 (high-close)/close*100：逐日数值 + 统计汇总"""
    import pullback as PB

    import json as _json

    # 自选列表维护
    if a.list:
        cur = PB.watchlist()
        if a.json:
            print(_json.dumps({"watchlist": cur}, ensure_ascii=False))
            return
        print(LINE)
        print("  收盘回落率 · 自选合约")
        print(THIN)
        if not cur:
            print("  （空）用 --add NI2612,SS2612 添加")
        else:
            for i, c in enumerate(cur, 1):
                print(f"  {i:>2}. {c}")
            print(THIN)
            print("  不带 --symbol 直接跑：python ni.py pullback")
        print(LINE)
        return
    if a.add:
        cur, added = PB.wl_add([x for x in a.add.split(",") if x.strip()])
        print(f"  ✓ 已添加 {len(added)} 个：{', '.join(added) if added else '（无新增）'}")
        print(f"  当前自选：{', '.join(cur) if cur else '（空）'}")
        return
    if a.rm:
        kept = PB.wl_remove([x for x in a.rm.split(",") if x.strip()])
        print(f"  ✓ 已移除。当前自选：{', '.join(kept) if kept else '（空）'}")
        return

    # 取数
    if a.symbol:
        syms = [s.strip().upper() for s in a.symbol.split(",") if s.strip()]
    else:
        syms = PB.watchlist()
        if not syms:
            print(LINE)
            print("  未指定合约，且自选列表为空")
            print(THIN)
            print("  用法：")
            print("    python ni.py pullback --symbol NI2612          单个合约")
            print("    python ni.py pullback --add NI2612,SS2612      存进自选")
            print("    python ni.py pullback                          跑全部自选")
            print(LINE)
            return

    if a.json:
        results = [PB.analyze(s, last=a.last, show_all=a.all) for s in syms]
        print(_json.dumps({"results": results}, ensure_ascii=False))
        return

    if len(syms) == 1:
        PB.report(PB.analyze(syms[0], last=a.last, show_all=a.all),
                  last=a.last, show_all=a.all)
    else:
        results = [PB.analyze(s, last=a.last, show_all=a.all) for s in syms]
        PB.report_multi(results, last=a.last)
        # 多合约时也允许看单个明细
        if a.detail:
            for r in results:
                if r["ok"]:
                    PB.report(r, last=a.last, show_all=a.all)


def cmd_budget(a):
    """多持仓风险预算分配"""
    import advanced as AD
    print(LINE)
    print("  风险预算分配")
    print(THIN)
    r = AD.risk_budget(equity=a.equity, total_risk_pct=a.risk,
                       sector_cap_pct=a.sector)
    if not r:
        print("  当前无持仓。")
        print(LINE)
        return
    eq = r["equity"]
    print(f"  账户 {money(eq)}   总风险预算 {a.risk*100:.1f}% "
          f"= {money(r['budget_amt'])} 元   板块上限 {a.sector*100:.1f}%")
    print(THIN)
    print(f"  {'#':<4}{'品种':<10}{'方向':<5}{'手数':>5}{'现价':>11}"
          f"{'止损':>11}{'风险额':>12}{'占账户':>8}")
    # ⚠ 风险额按【初始风险】= |入场 − 初始止损| 计，与"现价 − 当前止损"不是一回事。
    #   不写明会被当成算错：浮盈仓位这两个数差得很远。
    print("    风险额口径：初始风险 |入场 − 初始止损|（开仓即锁定，不随行情变化）")
    for i in r["items"]:
        nm = i["name"][:8]
        print(f"  #{i['id']:<3}{_pad(nm, 9)} "
              f"{'多' if i['side']=='long' else '空':<4}{i['qty']:>4}"
              f"{i['px']:>11,.0f}{i['stop']:>11,.0f}"
              f"{i['risk_amt']:>12,.0f}{i['risk_pct']*100:>7.2f}%")
    print(THIN)
    print(f"  单笔风险合计   {money(r['total_risk'])} 元 "
          f"（{r['total_risk']/eq*100:.2f}%）")
    print(f"  相关性折算后   {money(r['port_risk'])} 元 "
          f"（{r['port_risk_pct']*100:.2f}%）  ← 以此为准，不是简单相加")
    print(THIN)
    if r["sectors"]:
        print("  板块集中度：")
        for s, v in r["sectors"].items():
            flag = " ⚠" if v["combined"] > eq * a.sector else ""
            print(f"     {_pad(s or '其他', 10)} {v['n']} 笔  "
                  f"原始 {money(v['raw'])} → 折算 {money(v['combined'])}"
                  f"（{v['combined']/eq*100:.2f}%）{flag}")
        print(THIN)
    if r["scale"] < 1.0:
        print(f"  ⚠ 超出预算 {1/r['scale']:.2f} 倍，等比压缩至 "
              f"{r['scale']*100:.0f}% 的目标手数：")
        for i in r["items"]:
            if i["cut"] > 0:
                print(f"     #{i['id']} {i['name']}: "
                      f"{i['qty']} 手 → {i['target_qty']} 手（减 {i['cut']}）")
        print(THIN)
    print("  建议：")
    for t in r["advice"]:
        print(f"    • {t}")
    print(LINE)


# ---------------------------------------------------------- move-stop
def cmd_movestop(a):
    """移动止损：记录一次止损上移（只接受有利方向）"""
    import advanced as AD
    print(LINE)
    print("  移动止损")
    print(THIN)
    pos, err = AD.apply_trail(a.id, a.price, a.reason or "")
    if err:
        print(f"  {err}")
        print(LINE)
        return
    hist = pos.get("trail") or []
    print(f"  ✓ #{pos['id']} {pos['symbol']} 止损已更新")
    print(f"     {'多' if pos['side']=='long' else '空'} {pos['qty']}手 "
          f"@ {money(pos['entry'])}")
    print(f"     初始止损 {money(pos.get('stop0', 0))} "
          f"→ 当前 {money(pos['stop'])}")
    print(THIN)
    print(f"  移动记录（共 {len(hist)} 次）：")
    for h in hist:
        print(f"     {h['at']}  {money(h['frm'])} → {money(h['to'])}"
              + (f"   {h['note']}" if h.get("note") else ""))
    print(THIN)
    print("  ⚠ 只接受有利方向：多单止损只能上调、空单只能下调。")
    print("     反方向=扩大风险，系统拒绝执行。")
    print(LINE)


# ------------------------------------------------------------------ today
def _today_cal(a):
    """交易日历：按月看「哪天动了手、当天赚了还是亏了」。

    ⚠ 为什么要有这个视图：
      today 一次只能看一天，想知道「这个月哪几天交易过、盈亏怎么分布」
      只能一天天 --date 去试。日历一眼给出分布，再点某天看明细。

    ⚠ 口径同 today：按【开仓时间】归日，不是平仓时间。
      实测：10-13 开、10-14 平的仓，按平仓时间会算进 10-14，
      而它实际是 10-13 的决策 —— 归错日会让「当天胜率」失真。

    ⚠ 未平仓没有已实现盈亏，只记笔数，日期后标 *，不与已实现盈亏混算。
    """
    import datetime as _dt
    import calendar as _calm

    ym = (a.cal or "").strip()
    if ym:
        try:
            _dt.datetime.strptime(ym, "%Y-%m")
        except ValueError:
            sys.exit("月份格式应为 YYYY-MM，例如 ni.py today --cal 2026-10")
    else:
        ym = E.now().strftime("%Y-%m")
    year, mon = int(ym[:4]), int(ym[5:7])

    def day_of(s):
        if not s:
            return None
        s = str(s)
        return s[:10] if len(s) >= 10 else None

    pos = E.load_positions()
    trd = E.load_trades()
    agg = {}      # day -> {n, pnl, open, win}
    miss = 0      # 缺 opened_at、无法归日的笔数

    def bump(d, pnl=None, is_open=False):
        g = agg.setdefault(d, {"n": 0, "pnl": 0.0, "open": 0, "win": 0})
        g["n"] += 1
        if is_open:
            g["open"] += 1
        else:
            g["pnl"] += float(pnl or 0)
            if float(pnl or 0) > 0:
                g["win"] += 1

    for p in pos:
        d = day_of(p.get("opened"))
        if d:
            bump(d, is_open=True)
    for t in trd:
        d = day_of(t.get("opened_at"))
        if d:
            bump(d, t.get("pnl", 0))
        else:
            miss += 1

    days = {k: v for k, v in agg.items() if k.startswith(ym)}

    # ---------- JSON（界面渲染用，不打印表头） ----------
    if getattr(a, "json", False):
        import json as _cj
        print(_cj.dumps({
            "ym": ym,
            "year": year, "mon": mon,
            "days": days,
            "miss": miss,
            "summary": {
                "n": sum(g["n"] for g in days.values()),
                "closed": sum(g["n"] - g["open"] for g in days.values()),
                "open": sum(g["open"] for g in days.values()),
                "pnl": round(sum(g["pnl"] for g in days.values()), 2),
                "active": len(days),
            },
        }, ensure_ascii=False))
        return

    # ---------- 文本日历 ----------
    W = 10        # 每格宽 10 列（7 格 = 70，加缩进 2 = 72 < 76 不折行）
    print(LINE)
    print(f"  交易日历  {ym}   （按【开仓时间】口径）")
    print(THIN)
    print("  " + "".join(_wpad(x, W, "right")
                         for x in ["一", "二", "三", "四", "五", "六", "日"]))

    first_wd, ndays = _calm.monthrange(year, mon)      # first_wd: 0=周一
    r1, r2 = [], []
    for _ in range(first_wd):
        r1.append(_wpad("", W))
        r2.append(_wpad("", W))
    for d in range(1, ndays + 1):
        key = "%s-%02d" % (ym, d)
        g = days.get(key)
        mark = "*" if (g and g["open"]) else ""        # * = 当天开仓、仍未平
        r1.append(_wpad(str(d) + mark, W, "right"))
        if g:
            lbl = "%d笔%+.0f" % (g["n"], g["pnl"])
        else:
            lbl = "."
        r2.append(_wpad(lbl, W, "right"))
        if len(r1) == 7:
            print("  " + "".join(r1))
            print("  " + "".join(r2))
            r1, r2 = [], []
    if r1:
        while len(r1) < 7:
            r1.append(_wpad("", W))
            r2.append(_wpad("", W))
        print("  " + "".join(r1))
        print("  " + "".join(r2))

    # ---------- 月度汇总 ----------
    tn = sum(g["n"] for g in days.values())
    tpnl = sum(g["pnl"] for g in days.values())
    topen = sum(g["open"] for g in days.values())
    print(THIN)
    print(f"  本月开仓 {tn} 笔   已平 {tn - topen} 笔   未平 {topen} 笔"
          f"   有交易日 {len(days)} 天")
    print(f"  已实现盈亏 {money(tpnl)} 元")
    if days:
        best = max(days.items(), key=lambda kv: kv[1]["pnl"])
        worst = min(days.items(), key=lambda kv: kv[1]["pnl"])
        print(f"  最好 {best[0]}  {money(best[1]['pnl'])} 元"
              f"   最差 {worst[0]}  {money(worst[1]['pnl'])} 元")
    if miss:
        print(f"  ⚠ {miss} 笔缺开仓时间（旧数据），未归入日历"
              f" → ni.py patch 补齐后会自动出现")

    # ---------- 导航 ----------
    # ⚠ 月份是 1-based，用 (n-1)//12 / (n-1)%12+1 换算。
    #    直接 n//12、n%12 会把 10 月的下月算成 12 月（实测踩过）。
    def _ym(off):
        k = year * 12 + mon - 1 + off
        return "%04d-%02d" % (k // 12, k % 12 + 1)

    print(THIN)
    print(f"  看某天  ni.py today --date {ym}-01")
    print(f"  上/下月 ni.py today --cal {_ym(-1)}   /   ni.py today --cal {_ym(1)}")
    print(LINE)


def cmd_today(a):
    """当日开仓记录：当天【开】的仓，无论现在平没平。

    ⚠ 存在的理由（本系统最容易踩的统计盲点）：
      日内交易 = 当天开、当天平。收盘后 positions 已清空，
      而 trades 里的 time 是【平仓时间】—— 于是"今天开了几笔"查不出来，
      实测：开了 3 笔全平掉，再查当日开仓 = 0 笔，实际记录一条没丢、
      只是识别不了。持仓监控(watch)只在盘中有用，收盘后必然为空。
      本命令按【开仓时间】口径统计，并把未平/已平合并呈现。
      老数据缺 opened_at 字段，会单独列出并提示，不静默丢弃。
    """
    if getattr(a, "cal", None) is not None:
        return _today_cal(a)
    import datetime as _dt
    # 兼容裸日期位置参数（界面误传 / 手工输入）
    target = a.date or getattr(a, "date_pos", None)
    if target:
        try:
            _dt.datetime.strptime(target, "%Y-%m-%d")
        except ValueError:
            sys.exit("日期格式应为 YYYY-MM-DD")
    else:
        target = E.now().strftime("%Y-%m-%d")

    def day_of(s):
        """取日期部分；空串/异常返回 None"""
        if not s:
            return None
        try:
            return str(s)[:10]
        except Exception:
            return None

    pos = E.load_positions()
    trd = E.load_trades()

    open_pos = [r for r in pos if a.all or day_of(r.get("opened")) == target]
    # 已平：按【开仓时间】筛，不是平仓时间
    closed = [r for r in trd if a.all or day_of(r.get("opened_at")) == target]
    # 老数据：没有 opened_at，无法判断是否当日开仓
    unknown = [r for r in trd
               if not r.get("opened_at") and (a.all or day_of(r.get("time")) == target)]

    print(LINE)
    print(f"  开仓记录  {'全部' if a.all else target}  （按【开仓时间】口径）")

    # ---------- 未平 ----------
    print(THIN)
    print(f"  【未平】当日开仓、仍持有  {len(open_pos)} 笔")
    if not open_pos:
        print("      —（无）")
    for p in open_pos:
        px = None
        _src = ""
        if a.live:
            # ⚠ 同 watch：必须用持仓自身合约取价
            px, _src = _position_price(p)
        if px is None:
            px = p.get("entry", 0)
            tag = "（未取实时价，显示入场价）"
        else:
            tag = ""
        if _src and _src != (p.get("contract") or ""):
            tag += f"  ⚠ 价格来源 {_src}"
        stt = E.position_state(p, px, a.equity)
        nm = U.ALL.get(p["symbol"], {}).get("name") or p["symbol"]
        _c = p.get("contract") or ""
        print(f"    #{p['id']}  {nm}" + (f" {_c}" if _c else "") + " "
              f"{'多' if p['side']=='long' else '空'} {p['qty']}手 "
              f"@ {money(p['entry'])}   开仓 {p.get('opened','')}")
        print(f"        现价 {money(px)} {tag}")
        print(f"        浮动 {money(stt['pnl'])} 元 ({stt['pct']*100:+.2f}%)  "
              f"{stt['r_mult']:+.2f}R")
        print(f"        → {stt['action']}")

    # ---------- 已平 ----------
    print(THIN)
    print(f"  【已平】当日开仓、已平仓  {len(closed)} 笔")
    if not closed:
        print("      —（无）")
    for t in closed:
        nm = U.ALL.get(t["symbol"], {}).get("name") or t["symbol"]
        oa = t.get("opened_at") or "?"
        held = ""
        try:
            t0 = _dt.datetime.strptime(oa, "%Y-%m-%d %H:%M")
            t1 = _dt.datetime.strptime(t["time"], "%Y-%m-%d %H:%M")
            mins = (t1 - t0).total_seconds() / 60
            if mins >= 0:
                held = f"  持有 {int(mins//60)}小时{int(mins%60)}分"
        except Exception:
            pass
        print(f"    {nm} {'多' if t['side']=='long' else '空'} {t['qty']}手  "
              f"开 {oa[11:] if len(oa)>11 else oa} @ {money(t['entry'])} → "
              f"平 {t['time'][11:]} @ {money(t['exit'])}{held}")
        print(f"        盈亏 {money(t['pnl'])} 元"
              + ("   【违规】" if t.get("violation") else "")
              + (f"   {t['note']}" if t.get("note") else ""))

    # ---------- 老数据缺失 ----------
    if unknown:
        print(THIN)
        print(f"  【待补充】{len(unknown)} 笔缺少开仓时间（旧数据），无法归入当日")
        print("      可用 ni.py log --opened-at 补记，或忽略（不影响盈亏）")

    # ---------- 汇总 ----------
    print(THIN)
    realized = sum(t.get("pnl", 0) for t in closed)
    floating = 0.0
    for p in open_pos:
        try:
            floating += E.position_state(p, p.get("entry", 0), a.equity)["pnl"]
        except Exception:
            pass
    n_open, n_cls = len(open_pos), len(closed)
    print(f"  当日开仓 {n_open + n_cls} 笔   已平 {n_cls} 笔   未平 {n_open} 笔")
    print(f"  已实现盈亏 {money(realized)} 元   未平浮动 {money(floating)} 元")
    if n_cls:
        win = sum(1 for t in closed if t.get("pnl", 0) > 0)
        print(f"  当日胜率   {win}/{n_cls}  ({win/n_cls*100:.0f}%)")
    print(LINE)


# ------------------------------------------------------------------ 技术指标评级
def _fc_dir_word(p):
    if p >= 0.70:
        return "偏多（较强）"
    if p >= 0.58:
        return "偏多"
    if p > 0.42:
        return "中性/无方向"
    if p > 0.30:
        return "偏空"
    return "偏空（较强）"


def _cmd_forecast_lab(a, do):
    """预测实验室：回填 / 校准 / 自检报告"""
    import forecastlab as FL

    sym = (a.symbol or "NI").upper()

    if do == "backfill":
        syms = [s.strip().upper() for s in (a.symbol or "NI").split(",")]
        print(LINE)
        print("  历史回填 —— 用历史行情生成上千笔样本，让自我优化当天生效")
        print(THIN)
        print("  ⚠ 因子只用当日及之前的数据（无未来函数），标签才用未来收益")
        print(f"  品种：{', '.join(syms)}")
        r = FL.run_backfill(symbols=syms, n=1200, verbose=True)
        print(THIN)
        for s, v in r.items():
            if v.get("ok"):
                tot = sum(v["counts"].values())
                print(f"  ✓ {s:<5}{v['n']} 天，共 {tot} 笔样本")
            else:
                print(f"  ✕ {s:<5}{v.get('msg', '失败')}")
        print(THIN)
        print("  下一步：ni.py forecast --do calibrate --symbol NI")
        print(LINE)
        return

    if do == "calibrate":
        print(LINE)
        print(f"  概率校准 —— Platt scaling + 样本外门控（{sym}）")
        print(THIN)
        print("  门控规则：前 60% 拟合、后 40% 检验；只有样本外真有改进才采用，")
        print("  否则斜率归零 → 恒定输出历史频率（模型诚实地说「我不知道」）")
        print(THIN)
        r = FL.run_calibrate(sym, verbose=True)
        if not r.get("ok"):
            print("  " + r.get("msg", "失败"))
            print(LINE)
            return
        print(THIN)
        n_adopt = sum(1 for v in r["fits"].values() if v.get("adopted"))
        print(f"  共 {len(r['fits'])} 个周期，采用 {n_adopt} 个")
        if n_adopt == 0:
            print("  ⚠ 全部弃用 —— 说明技术因子合成在这些样本上没有稳定的预测力。")
            print("    这不是故障，而是模型学会了闭嘴：它会恒定输出历史频率，")
            print("    从而不再给出虚假的方向建议。")
        print(LINE)
        return

    if do == "signs":
        print(LINE)
        print(f"  符号稳定性检验（{sym}）")
        print(THIN)
        print("  真实规律应当跨周期、跨品种同向。若只在单个品种/周期上「稳定」，")
        print("  那多半是数据挖掘的产物。")
        print(THIN)
        r = FL.run_signs(sym)
        if not r.get("ok"):
            print("  " + r.get("msg", "无数据"))
            print(LINE)
            return
        st = r.get("stability") or {}
        print(f"  {'因子':<10}{'平均IC':>9}  {'跨周期':>10}  判定")
        for k, v in sorted(st.items(), key=lambda x: -abs(x[1]["mean_ic"])):
            flag = "✓稳定" if v["consistent"] else "✕变号"
            cnt = "%d正/%d负" % (v["pos"], v["neg"])
            print(f"  {_pad(FL.FACTOR_CN.get(k, k), 10)}{v['mean_ic']:>+9.4f}  "
                  f"{_pad(cnt, 10)}{flag}")

        print(THIN)
        print("  跨品种一致性（同一因子在不同品种上是否同向）：")
        for hz in (1, 5, 10, 20):
            c = FL.cross_symbol_consistency(horizon=hz)
            if not c:
                continue
            print(f"    {hz:>2}日：{c['n_consistent']}/{c['n_total']} 个因子跨品种同向")
            if c["n_consistent"] <= 1:
                print(f"        ⚠ 几乎全部矛盾 → 所谓「规律」互不兼容，多为噪声")
        print(LINE)
        return

    if do == "coverage":
        print(LINE)
        print(f"  区间覆盖度检验（{sym}）—— 声称 60% 的区间装住了多少")
        print(THIN)
        r = FL.run_coverage(sym)
        if not r.get("ok"):
            print("  样本不足")
            print(LINE)
            return
        for hz in sorted(r["coverage"], key=lambda x: int(x)):
            v = r["coverage"][hz]
            print(f"  {_pad(hz + '日', 6)}名义 {v['nominal']*100:>4.0f}%   "
                  f"实际 {v['actual']*100:>5.1f}%   "
                  f"（{v['n']} 次，平均宽度 {v['mean_width']*100:.1f}%）  "
                  f"{'✓' if v['ok'] else '⚠偏差大'}")
        print(LINE)
        return

    if do == "bench":
        print(LINE)
        print(f"  基准对比（{sym}）—— 模型必须打赢恒定猜测才有价值")
        print(THIN)
        print(f"  {'周期':>4} {'Brier':>8} {'vs 0.5':>8} {'vs基准率':>9} {'vs常猜涨':>9}  判定")
        for hz in (1, 5, 10, 20):
            b = FL.benchmark(sym, hz)
            if not b:
                continue
            print(f"  {hz:>3}日 {b['brier_model']:>8.4f} {b['skill_vs_half']:>+8.3f} "
                  f"{b['skill_vs_rate']:>+9.3f} {b['skill_vs_up']:>+9.3f}  {b['verdict']}")
        print(THIN)
        print("  分辨率检验（能否区分「这一次」，决定能不能用于交易）：")
        for hz in (1, 5, 10, 20):
            rr = FL.resolution(sym, hz)
            if not rr:
                continue
            print(f"    {hz:>2}日  RES={rr['res']:.4f}  "
                  f"噪声底线 {rr['noise_floor']:.4f}  "
                  f"{'✓有区分度' if rr['usable'] else '✕无区分度'}")
        print(LINE)
        return

    # do == "lab"：完整报告
    print(FL.report(sym))


def cmd_forecast(a):
    """走势预测 → 实质性建议，并通过采用/不采用反馈自我优化"""
    import forecast as F

    do = (a.do or "").lower()

    # ---------------- 实验室：回填 / 校准 / 自检
    if do in ("backfill", "calibrate", "lab", "signs", "coverage", "bench"):
        _cmd_forecast_lab(a, do)
        return

    # ---------------- 标记采用 / 不采用
    if do in ("adopt", "reject"):
        r = F.mark(a.id, adopted=(do == "adopt"), note=a.note or "")
        print(LINE)
        if not r.get("ok"):
            print("  " + r.get("msg", "失败"))
            print(LINE)
            return
        it = r["item"]
        tag = "已采用" if do == "adopt" else "未采用"
        print(f"  预测 #{it['id']}  标记为「{tag}」")
        print(THIN)
        print(f"  {_pad('品种', 10)}{it.get('symbol')}   周期 {it.get('horizon')} 日")
        print(f"  {_pad('基准价', 10)}{it.get('base_px'):,.0f}")
        print(f"  {_pad('P(上涨)', 10)}{it.get('p_up'):.3f}  （{_fc_dir_word(it.get('p_up', 0.5))}）")
        if it.get("settled"):
            ret = (it.get("actual_ret") or 0) * 100
            print(f"  {_pad('实际', 10)}{ret:+.2f}%  → "
                  f"{'上涨' if it.get('outcome') else '下跌'}")
        else:
            print(f"  {_pad('状态', 10)}未结算（到期 {it.get('due') or '—'}）")
        print(THIN)
        print("  为什么要记这个：")
        print("    · 预测准不准 = 模型质量")
        print("    · 你有没有执行 = 决策质量")
        print("    两者分开统计，才能分清该改模型还是改纪律")
        print(LINE)
        return

    # ---------------- 结算
    if do == "settle":
        r = F.settle()
        print(LINE)
        print("  预测结算（到期自动比对实际涨跌，并更新因子权重）")
        print(THIN)
        if not r["done"]:
            print("  没有到期可结算的预测")
        for x in r["done"]:
            flag = "✓" if x["hit"] else "✕"
            ad = {True: "已采用", False: "未采用", None: "未标记"}[x["adopted"]]
            print(f"  {flag} #{x['id']:<3}{_pad(x['symbol'], 8)}"
                  f"P={x['p']:.3f}  实际 {x['ret']:+.2f}%  [{ad}]")
        if r["skipped"]:
            print(THIN)
            for i, why in r["skipped"][:8]:
                print(f"  · #{i} 跳过：{why}")
        if r["done"]:
            st = F.stats()
            print(THIN)
            print(f"  已结算 {st['n']} 笔   命中率 {st['hit']*100:.1f}%   "
                  f"Brier {st['brier']:.4f}（越小越好，0.25=瞎猜）")
            print("  因子权重已按新结果自动调整")
        print(LINE)
        return

    # ---------------- 统计 / 校准
    if do == "stats":
        st = F.stats()
        print(LINE)
        print("  预测质量统计与自我校准")
        print(THIN)
        if not st.get("n"):
            print("  还没有已结算的预测。先用 forecast 生成，到期后 --do settle")
            print(LINE)
            return
        print(f"  已结算 {st['n']} 笔    待结算 {st.get('pending', 0)} 笔")
        print(f"  命中率 {st['hit']*100:.1f}%    Brier {st['brier']:.4f}")
        print("    （Brier 是概率评分：0=完美，0.25=永远猜50%，>0.25=不如瞎猜）")
        print(THIN)
        print("  校准表 —— 说 70% 的时候，真的发生了 70% 吗？")
        print(f"  {_pad('概率档', 12)}{_pad('笔数', 8)}实际发生频率")
        for c in st["cal"]:
            lo, hi = c["lo"], min(c["hi"], 1.0)
            if not c["n"]:
                print(f"  {_pad(f'{lo:.2f}-{hi:.2f}', 12)}{_pad('—', 8)}样本不足")
                continue
            print(f"  {_pad(f'{lo:.2f}-{hi:.2f}', 12)}{_pad(c['n'], 8)}{c['freq']*100:.1f}%")
        print("    若低档频率明显低于档位中值 → 模型过度自信，应下调权重")
        print(THIN)
        print("  采用 / 不采用 分离统计（本模块核心）")
        for lab, g in (("已采用", st["adopted"]), ("未采用", st["not_adopted"])):
            if not g.get("n"):
                print(f"  {_pad(lab, 10)}—")
                continue
            print(f"  {_pad(lab, 10)}{g['n']} 笔   命中 {g['hit']*100:.1f}%   "
                  f"Brier {g['brier']:.4f}")
        if st["adopted"].get("n") and st["not_adopted"].get("n"):
            da = st["adopted"]["hit"] - st["not_adopted"]["hit"]
            print(THIN)
            # ⚠ 2 笔里 1 对 1 错就敢说「建议有价值」是误导，必须标样本量
            if min(st["adopted"]["n"], st["not_adopted"]["n"]) < 8:
                print(f"  ⚠ 两组样本均 <8 笔（{st['adopted']['n']} vs "
                      f"{st['not_adopted']['n']}），差异极可能只是噪声，"
                      f"不要据此调整策略")
            elif da > 0.05:
                print(f"  采用组命中率高 {da*100:.1f} 个百分点 → 建议有价值，"
                      f"问题可能在执行")
            elif da < -0.05:
                print(f"  采用组命中率低 {abs(da)*100:.1f} 个百分点 → "
                      f"建议本身有害，应下调该场景权重")
            else:
                print("  两组命中率接近 → 暂看不出执行的正负贡献")
        print(LINE)
        return

    # ---------------- 因子权重
    if do == "weights":
        d = F.load()
        W, det = F.factor_weights(d)
        print(LINE)
        print(f"  因子权重（当前）   已结算 {F.total_n(d)} 笔")
        print(THIN)
        print(f"  {_pad('因子', 12)}{_pad('先验', 8)}{_pad('样本', 8)}"
              f"{_pad('Brier', 9)}{_pad('权重', 8)}状态")
        for k in sorted(W, key=lambda x: -W[x]):
            x = det[k]
            br = f"{x['brier']:.4f}" if x["brier"] is not None else "—"
            stt = "已自调" if x["tuned"] else f"先验(需≥{F.MIN_N_FOR_TUNE}笔)"
            print(f"  {_pad(F.FACTOR_CN.get(k, k), 12)}{_pad(x['prior'], 8)}"
                  f"{_pad(x['n'], 8)}{_pad(br, 9)}{_pad(round(W[k], 4), 8)}{stt}")
        print(THIN)
        print("  权重 = 先验 × exp(λ·skill)，skill = 0.25 − Brier")
        print("  表现差的因子自动降权 —— 这就是自我优化的内层闭环")
        print(LINE)
        return

    # ---------------- 列表 / 重置
    if do == "list":
        d = F.load()
        print(LINE)
        print("  预测记录")
        print(THIN)
        if not d["items"]:
            print("  暂无记录")
            print(LINE)
            return
        print(f"  {_pad('ID', 6)}{_pad('品种', 9)}{_pad('周期', 7)}"
              f"{_pad('P(up)', 9)}{_pad('到期', 12)}{_pad('状态', 10)}"
              f"{_pad('实际', 9)}采用")
        for it in d["items"][-25:]:
            stt = "已结算" if it.get("settled") else "待结算"
            ret = (f"{(it.get('actual_ret') or 0)*100:+.1f}%"
                   if it.get("settled") else "—")
            ad = {True: "已采用", False: "未采用", None: "—"}[it.get("adopted")]
            hz = "%s日" % it.get('horizon')
            print(f"  {_pad(it.get('id'), 6)}{_pad(it.get('symbol'), 9)}"
                  f"{_pad(hz, 7)}"
                  f"{_pad(round(it.get('p_up', 0), 3), 9)}"
                  f"{_pad(it.get('due') or '—', 12)}{_pad(stt, 10)}"
                  f"{_pad(ret, 9)}{ad}")
        print(LINE)
        return

    if do == "reset":
        if not a.yes:
            print(LINE)
            print("  这会清空所有预测与因子学习记录（不可恢复）")
            print("  确认请加 --yes")
            print(LINE)
            return
        F.save(F._blank())
        print(LINE)
        print("  已重置预测库与因子权重（回到先验）")
        print(LINE)
        return

    # ---------------- 生成预测
    sym = (a.symbol or "NI").upper()
    r = F.make(sym, horizon=a.horizon, price=a.price, style=a.style,
               equity=a.equity)
    print(LINE)
    print(f"  走势预测 → 建议     {sym}     周期 {a.horizon} 日")
    print(THIN)
    if not r.get("ok"):
        print("  " + r.get("msg", "生成失败"))
        print(LINE)
        return

    it = r["item"]
    adv = it["advice"]
    p = it["p_up"]

    print(f"  {_pad('基准价', 10)}{it['base_px']:,.0f}      "
          f"{_pad('生成', 6)}{it['created']}")
    print(f"  {_pad('P(上涨)', 10)}{p:.3f}  →  {_fc_dir_word(p)}")
    print(f"  {_pad('原始概率', 10)}{it['p_raw']:.3f}      "
          f"{_pad('样本系数', 10)}{it['shrink_k']:.2f}（样本少时向 0.5 收缩）")
    if it.get("band"):
        b = it["band"]
        print(f"  {_pad(f'{a.horizon}日区间', 10)}{b['lo']:,.0f} ~ {b['hi']:,.0f}"
              f"   ({b['lo_pct']:+.2f}% ~ {b['hi_pct']:+.2f}%)")
    print(f"  {_pad('到期日', 10)}{it.get('due') or '—'}")

    print(THIN)
    print("  建议")
    mark = "✓" if adv["do"] else "⛔"
    print(f"    {mark} {adv['action']}")
    if adv["do"]:
        print(f"    {_pad('方向', 8)}{'做多' if adv['side']=='long' else '做空'}"
              f"  {adv['qty']} 手 @ {adv['entry']:,.0f}")
        print(f"    {_pad('止损', 8)}{adv['stop']:,.0f}      "
              f"{_pad('目标', 6)}{adv['target']:,.0f}（{adv['rr']:.0f}:1）")
        print(f"    {_pad('风险额', 8)}{adv['r_amt']:,.0f} 元"
              f"（占权益 {adv['risk_pct']*100:.2f}%）")
    for x in adv["hard_blocks"]:
        print(f"    ⛔ 硬阻断：{x['text']}")
        if x.get("fix"):
            print(f"       解法：{x['fix']}")
    for x in adv["soft_blocks"]:
        print(f"    ⚠ 软阻断：{x}")
    print(f"    {_pad('期望值', 8)}{adv['ev_adj']:+.0f} 元"
          + ("（理论上，当前手数不可执行）" if adv["ev_theoretical"] else ""))
    print(f"    {_pad('盈亏比', 8)}赚 {adv['gain']:,.0f} / 亏 {adv['loss']:,.0f}"
          f"   手续费 {adv['fee']:.0f} 元")

    print(THIN)
    print("  理由")
    for x in adv["reasons"]:
        if x:
            print(f"    · {x}")

    if not adv["do"]:
        print(THIN)
        print("  触发条件（什么情况下会从「不做」变成「做」）")
        for i, t in enumerate(adv["triggers"], 1):
            print(f"    {i}. {t['text']}")

    print(THIN)
    print("  因子明细（各自的 P(up) 与当前权重）")
    print(f"    {_pad('因子', 12)}{_pad('P(up)', 9)}{_pad('权重', 9)}倾向")
    wd = r.get("weights_detail") or {}
    for k in sorted(it["factors"], key=lambda x: -it["weights"].get(x, 0)):
        v = it["factors"][k]
        w = it["weights"].get(k, 0)
        tilt = "多" if v > 0.55 else ("空" if v < 0.45 else "中性")
        ex = ""
        x = wd.get(k) or {}
        if x.get("tuned"):
            ex = f"   Brier {x['brier']:.3f}"
        print(f"    {_pad(F.FACTOR_CN.get(k, k), 12)}{_pad(round(v, 3), 9)}"
              f"{_pad(round(w, 3), 9)}{tilt}{ex}")

    print(THIN)
    print("  反馈闭环 —— 做完这单回来标记一下，系统会越用越准：")
    print(f"    ni.py forecast --do adopt  --id {it['id']}     # 我按建议做了")
    print(f"    ni.py forecast --do reject --id {it['id']}     # 我没做")
    print(f"    ni.py forecast --do settle                     # 到期后结算")
    print(f"    ni.py forecast --do stats                      # 看命中率与校准")
    print(LINE)


# ---------------------------------------------------------------- 图表偏好
# 「每日综合总分」柱状图默认根数单独放 data/ui_prefs.json，不写进 config.json：
# 那份是账户/风控配置，被对账与只读断言读取，混入显示偏好会让断言误报
# （此前 broker_equity 残留就踩过这个坑）。
TECH_DAYS_MIN, TECH_DAYS_MAX, TECH_DAYS_DEFAULT = 5, 120, 30
TECH_DAYS_ALL = "all"
PREFS_FILE = os.path.join(HERE, "data", "ui_prefs.json")
# 逐日综合总分的全历史缓存：算一次全历史，之后 30/60/120/全历史都直接读，
# 数据只增不减时按尾部增量补算（不用重跑 2781 根）。
TECH_CACHE_FILE = os.path.join(HERE, "data", "tech_daily_cache.json")
TECH_CACHE_VERSION = 2
_TECH_BASE = 29          # analyze 至少需要 30 根才能出分


def _clamp_tech_days(n):
    """把任意输入收敛到 [5,120]；非数字/布尔值返回 None（由调用方回退 30）。"""
    try:
        if isinstance(n, bool):
            return None
        v = int(n)
    except (TypeError, ValueError):
        return None
    return max(TECH_DAYS_MIN, min(v, TECH_DAYS_MAX))


def _norm_tech_days(n):
    """根数口径：int（clamp 到 5~120）、或 'all' 全历史、或 None（非法）。"""
    if isinstance(n, str) and n.strip().lower() in ("all", "全历史", "全部"):
        return TECH_DAYS_ALL
    return _clamp_tech_days(n)


def _load_tech_days():
    """读默认根数；文件缺失/损坏/值越界一律回退 30，绝不抛异常。

    这里刻意不做 clamp：偏好文件可能被手工改坏，把 999 悄悄显示成 120
    会让人以为默认被改成了 120，不如老实回退到 30。
    'all' 是合法偏好值（由 --set-all 写入）。
    """
    try:
        import json
        with open(PREFS_FILE, "r", encoding="utf-8") as f:
            raw = (json.load(f) or {}).get("tech_chart_days")
        if isinstance(raw, bool):
            return TECH_DAYS_DEFAULT
        if isinstance(raw, str) and raw.strip().lower() in ("all", "全历史", "全部"):
            return TECH_DAYS_ALL
        v = int(raw)
        if v < TECH_DAYS_MIN or v > TECH_DAYS_MAX:
            return TECH_DAYS_DEFAULT
        return v
    except Exception:
        return TECH_DAYS_DEFAULT


def _save_tech_days(n):
    """原子写默认根数，保留文件里其它偏好键；越界直接拒绝，不静默改意图。"""
    import json, tempfile
    if isinstance(n, bool):
        raise ValueError("根数须为 %d~%d 的整数或 'all'" % (TECH_DAYS_MIN, TECH_DAYS_MAX))
    if isinstance(n, str) and n.strip().lower() in ("all", "全历史", "全部"):
        v = TECH_DAYS_ALL
    else:
        try:
            v = int(n)
        except (TypeError, ValueError):
            raise ValueError("根数须为 %d~%d 的整数或 'all'" % (TECH_DAYS_MIN, TECH_DAYS_MAX))
        if v < TECH_DAYS_MIN or v > TECH_DAYS_MAX:
            raise ValueError("根数须为 %d~%d 的整数，收到 %s"
                             % (TECH_DAYS_MIN, TECH_DAYS_MAX, n))
    data = {}
    try:
        with open(PREFS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
    except Exception:
        pass
    data["tech_chart_days"] = v
    _dir = os.path.dirname(PREFS_FILE)
    os.makedirs(_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ui_prefs_", dir=_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, PREFS_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise
    return v


def _load_tech_symbol():
    """读技术评级默认品种；文件缺失/损坏/非法一律回退 NI，绝不抛异常。"""
    try:
        import json
        import universe as U
        with open(PREFS_FILE, "r", encoding="utf-8") as f:
            raw = (json.load(f) or {}).get("tech_symbol")
        s = str(raw or "").strip().upper()
        if not s:
            return "NI"
        base = E._contract_base(s) or s
        return base if base in U.ALL else "NI"
    except Exception:
        return "NI"


def _save_tech_symbol(sym):
    """原子写默认品种，保留 ui_prefs.json 里其它偏好键。

    具体合约（NI2612）统一归一为主连品种（NI）——技术评级本来就按主连
    日线算，存具体合约只会造成「以为换了品种其实没换」的误解。
    """
    import json, tempfile
    import universe as U
    s = str(sym or "").strip().upper()
    if not s:
        raise ValueError("品种代码不能为空")
    base = E._contract_base(s) or s
    if base not in U.ALL:
        raise ValueError("未知品种：%s" % s)
    data = {}
    try:
        with open(PREFS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
    except Exception:
        pass
    data["tech_symbol"] = base
    _dir = os.path.dirname(PREFS_FILE)
    os.makedirs(_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ui_prefs_", dir=_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, PREFS_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise
    return base


# ------------------------------------------------- 全历史逐日总分缓存
def _rows_sig(rows, upto):
    """对 rows[:upto] 逐行取指纹。历史被回填/改写 / 被截断都会变，
    只有尾部追加才保持前缀不变 —— 这是增量补算的判据。"""
    import hashlib
    h = hashlib.sha1()
    for r in rows[:upto]:
        if isinstance(r, dict):
            h.update(repr(sorted(r.items())).encode("utf-8", "replace"))
        else:
            h.update(repr(r).encode("utf-8", "replace"))
        h.update(b"\n")
    return h.hexdigest()[:20]


def _tech_algo_sig():
    """算法指纹：technicals.py 一改，旧分数自动失效，不会拿旧口径冒充新结果。"""
    import hashlib
    try:
        p = os.path.join(HERE, "technicals.py")
        with open(p, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()[:12]
    except Exception:
        return "na"


def _tech_cache_load():
    try:
        import json
        with open(TECH_CACHE_FILE, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        if d.get("version") != TECH_CACHE_VERSION:
            return None
        return d
    except Exception:
        return None


def _tech_cache_save(data):
    """原子写；缓存失败一律静默降级（绝不因缓存问题让 tech 命令崩）。"""
    import json, tempfile
    try:
        _dir = os.path.dirname(TECH_CACHE_FILE)
        os.makedirs(_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tech_cache_", dir=_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, TECH_CACHE_FILE)
        except Exception:
            try:
                os.unlink(tmp)
            except Exception:
                pass
            return False
        return True
    except Exception:
        return False


def _tech_calc_range(rows, start, stop, tf):
    """算 rows[start:stop] 每个切片的综合总分。

    第 i 根只用 rows[:i+1]，现价一律取当日收盘（price=None 让 analyze
    自己取 d["c"][-1]）——不带未来函数，不把今天的实时价灌进历史。
    """
    import technicals as T
    labels, values = [], []
    for i in range(start, stop):
        try:
            rr = T.analyze(rows[:i + 1], tf=tf)
        except Exception:
            rr = None
        date = (rr or {}).get("date") or ""
        if not date and i < len(rows):
            row = rows[i]
            date = str(row.get("date", "")) if isinstance(row, dict) else ""
        labels.append(str(date))
        values.append(None if rr is None else round(float(rr["total"]), 1))
    return labels, values


def _tech_daily_series(rows, n, tf="daily", sym=None, force=False, want_info=False):
    """逐日综合总分（默认走全历史缓存）。

    - n = int（5~120）取尾部 N 根；n = 'all' 取全部可用根数
    - 缓存按 (品种, 周期) 存**全历史**序列，所以算过一次全历史后，
      30 / 60 / 120 / 全历史四种查询都直接命中，不必各自重算
    - 数据只在尾部追加 → 只补算新增的几根；历史被改写 → 指纹失效，全量重算
    - force=True：忽略缓存重算，并把新结果写回缓存（--no-cache）
    - want_info=True 时多返回一个 dict，供 meta 显示「命中 / 增量 / 全量重算」
    """
    norm = _norm_tech_days(n)
    if norm is None:
        norm = TECH_DAYS_DEFAULT
    total = max(0, len(rows) - _TECH_BASE)
    need = total if norm == TECH_DAYS_ALL else min(total, norm)
    _empty = {"mode": "无数据", "recalc": 0, "cached": 0, "total": 0}
    if not rows or need <= 0:
        return ([], [], _empty) if want_info else ([], [])

    # 无品种键（旧调用/单测）时不碰用户缓存文件，按请求根数直接算
    if not sym:
        s = max(_TECH_BASE, len(rows) - need)
        lb, vl = _tech_calc_range(rows, s, len(rows), tf)
        info = {"mode": "未缓存", "recalc": len(lb), "cached": 0, "total": len(lb)}
        return ((lb[-need:], vl[-need:], info) if want_info
                else (lb[-need:], vl[-need:]))

    algo = _tech_algo_sig()
    key = "%s|%s" % (sym, tf or "daily")
    build_full = (norm == TECH_DAYS_ALL)
    cache = None if force else _tech_cache_load()
    ent = ((cache or {}).get("entries") or {}).get(key)
    have_full = bool(ent and ent.get("full") and ent.get("base") == _TECH_BASE
                     and ent.get("algo") == algo)

    # ⚠ 只查 30 根时绝不顺手建全历史缓存：否则首次 tech 要白跑 2781 根。
    #   没有全历史缓存就只算尾部 need 根，行为与 v2.19.2 完全一致。
    if not build_full and (not have_full or force):
        s = max(_TECH_BASE, len(rows) - need)
        lb, vl = _tech_calc_range(rows, s, len(rows), tf)
        info = {"mode": "强制重算" if force else "未缓存",
                "recalc": len(lb), "cached": 0, "total": len(lb)}
        return ((lb[-need:], vl[-need:], info) if want_info
                else (lb[-need:], vl[-need:]))

    labels, values = [], []
    prefix_ok = False
    if have_full:
        L, V = ent.get("labels") or [], ent.get("values") or []
        if L and len(L) == len(V) and _TECH_BASE + len(L) <= len(rows):
            if _rows_sig(rows, _TECH_BASE + len(L)) == ent.get("prefix_sig"):
                labels, values, prefix_ok = list(L), list(V), True

    start = _TECH_BASE + len(labels) if prefix_ok else _TECH_BASE
    mode = "命中" if (prefix_ok and start == len(rows)) else \
           ("增量" if prefix_ok else "全量重算")
    new_l, new_v = _tech_calc_range(rows, start, len(rows), tf)
    labels.extend(new_l)
    values.extend(new_v)
    recalc = len(new_l)
    if recalc == 0:
        mode = "命中"
    info = {"mode": mode, "recalc": recalc,
            "cached": len(labels) - recalc, "total": len(labels)}

    # 有新增 / 首次 / 强制重算 → 写回（全历史，供后续任意根数查询复用）
    if recalc > 0 or cache is None or key not in ((cache or {}).get("entries") or {}):
        cache = cache or {"version": TECH_CACHE_VERSION, "entries": {}}
        cache["version"] = TECH_CACHE_VERSION
        cache.setdefault("entries", {})[key] = {
            "full": True,
            "base": _TECH_BASE,
            "algo": algo,
            "labels": labels,
            "values": values,
            "prefix_sig": _rows_sig(rows, _TECH_BASE + len(labels)),
            "n_rows": len(rows),
        }
        _tech_cache_save(cache)

    return ((labels[-need:], values[-need:], info) if want_info
            else (labels[-need:], values[-need:]))



# ---------------------------------------------------------- v2.25.0 辅助
TECH_ATTR_FILE = os.path.join(HERE, "data", "tech_attr.json")


def _data_age_days(rows):
    """数据末条距今天数（只用于置信度里的新鲜度，不参与打分）。"""
    try:
        from datetime import date as _date
        d = str((rows or [{}])[-1].get("date") or "")[:10]
        y, m, dd = d.split("-")
        return max(0, (_date.today() - _date(int(y), int(m), int(dd))).days)
    except Exception:
        return 0


def _load_tech_attr_weights():
    """读 tech-attr --save 落盘的建议权重；坏文件/无文件一律返回 None。"""
    import json
    try:
        with open(TECH_ATTR_FILE, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        w = d.get("suggested_weights")
        if isinstance(w, dict) and w:
            return {str(k): float(v) for k, v in w.items()
                    if isinstance(v, (int, float)) and v > 0}
    except Exception:
        pass
    return None


def _save_tech_attr(payload):
    """原子写 IC 归因结果；失败只提示，绝不让命令崩。"""
    import json, tempfile
    try:
        os.makedirs(os.path.dirname(TECH_ATTR_FILE), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tech_attr_",
                                   dir=os.path.dirname(TECH_ATTR_FILE))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, TECH_ATTR_FILE)
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False



# ---------------------------------------------------------- v2.26.0 验证命令
TECH_VALIDATE_REPORT = os.path.join(HERE, "tech_validation_report.md")



# ---------------------------------------------------------- v2.27.0 非价量数据
FUND_VERIFY_REPORT = os.path.join(HERE, "data", "fund",
                                  "fund_verify_report.md")
FUND_RECEIPT_REPORT = os.path.join(HERE, "data", "fund",
                                   "fund_receipt_verify.md")


def _fund_syms(a):
    return ([x.strip().upper() for x in (a.symbol or "").split(",")
             if x.strip()] or None)


def cmd_fund(a):
    """非价量数据：能力探测 / 期限结构 / 仓单库存 / 验证守门。"""
    import fundamentals as F
    print(LINE)
    print("  非价量数据 · OHLCV 之外的信息")
    print(THIN)

    # ---- ① 能力探测（阶段 3）
    if a.do == "probe":
        import tq_probe
        argv = ["--offline"] if a.offline else ["--save"]
        if a.save and a.offline:
            argv.append("--save-offline")
        rc = tq_probe.main(argv)
        print(LINE)
        return

    # ---- ② 交易所公开页面字段探测（P1）
    if a.do == "probe-receipt":
        if a.source == "shfe":
            print("  ⚠ shfe 旧模板针对 2025-11 前的 dailystock.dat；"
                  "当期网页版请用 receipt-update / receipt-status")
            print("    （fundamentals.RECEIPT_SOURCES 未改，避免与"
                  " fund_receipt 形成两套口径）")
        r = F.probe_receipt(a.source, a.date)
        print(f"  数据源 {r['source']}   {r.get('url', '')}")
        if not r.get("ok"):
            print(f"  ✕ {r.get('error') or r.get('hint')}")
            print("  ⚠ 站点可能要求特定 UA/Referer 或已改版；"
                  "以交易所官网当期公告为准")
            print("    解析器本身已用内置样例断言验证（test_fundamentals.py）")
        else:
            print(f"  ✓ 解析出 {r['n_rows']} 行，样例：")
            for x in r.get("sample", [])[:3]:
                print(f"    {x}")
            print("  ⚠ 字段对得上不等于可以自动入库："
                  "还需确认公布日与 available_date")
        print(LINE)
        return

    # ---- ②b 一键清理兜底快照（默认演练）
    if a.do == "purge-fallback":
        files = F.purge_fallback(dry_run=not a.yes)
        if not files:
            print("  没有 source=contracts.json 的兜底快照，无需清理")
        else:
            print("  %s %d 份兜底快照："
                  % ("将删除" if not a.yes else "已删除", len(files)))
            for fn in files:
                print("    " + fn)
            if not a.yes:
                print("  演练：加 --yes 真正删除")
            else:
                print("  兜底数据可再生，不影响账本与行情")
            print("  之后跑 ni.py fund --do status 确认口径干净")
        print(LINE)
        return

    # ---- ③ 状态（v2.27.9 支持 --series）
    if a.do == "status":
        st = F.status(a.as_of, series=a.series)
        print(f"  截止 {a.as_of or '今天'}   验证门槛 {F.MIN_SAMPLES} 根"
              f"   序列 {a.series}")
        if a.series == "hist":
            print("  ⚠ hist 为历史 K 线重建的独立序列；与 term 不合并、"
                  "不互相背书（口径指纹见 data/fund/hist/_manifest.json）")
        print(THIN)
        print("  " + _pad("类别", 12) + _pad("文件", 7) + _pad("可用", 7)
              + _pad("未生效", 9) + _pad("最后数据日", 14)
              + _pad("滞后天", 9) + "可验证")
        for k in F.KINDS:
            v = st[k]
            print("  " + _pad(k, 12) + _pad(str(v["files"]), 7)
                  + _pad(str(v["usable"]), 7) + _pad(str(v["pending"]), 9)
                  + _pad(v["last"] or "—", 14)
                  + _pad(str(v["lag_days"]) if v["lag_days"] is not None
                         else "—", 9)
                  + ("✓" if v["ready_for_verify"] else "×"))
        print(THIN)
        print("  「未生效」= 数据已落盘但 available_date 还没到，"
              "刻意不让它进任何计算（防未来函数）")
        # ★ v2.27.4 逐文件明细
        for k in F.KINDS:
            rows = F.snapshot_detail(k, as_of=a.as_of, series=a.series)
            if not rows:
                continue
            print("  [%s] 快照明细（%d 份）" % (k, len(rows)))
            for r in rows:
                print("    %-16s 数据日 %-12s 可用日 %-12s %-18s %s"
                      % (r["file"], r["trade_date"] or "—",
                         r["available_date"] or "—", r["source"],
                         "已生效" if r["usable"] else "未生效"))
            v = st[k]
            if v["usable_last"]:
                print("    ↳ 真正可进计算的最后数据日 %s（滞后 %s 天）"
                      % (v["usable_last"], v["usable_lag_days"]))
            elif v["files"]:
                print("    ↳ 目前 0 份生效，全部仍在 available_date 等待期")
        mixed = [k for k in F.KINDS if st[k].get("mixed_source")]
        if mixed:
            print("  ⚠ 口径混合：%s 的快照来自 %s（含尚未生效的）"
                  % ("、".join(mixed),
                     "/".join(st[mixed[0]]["all_sources"])))
            print("    → verify 会拒绝下结论。删除兜底快照"
                  "（source=contracts.json）后只保留同一来源再逐日累积")
            print("    → 兜底数据可再生，删除不影响账本与行情")
        cap_ok, cap_why = F.capability_allows_online()
        print(f"  在线采集：{'✓ ' if cap_ok else '✕ '}{cap_why}")
        if not cap_ok:
            print("    → 现在跑 ni.py fund --do probe 做本机实测；"
                  "在此之前 update 自动降级 contracts.json")
        # ---- v2.27.5 样本进度：不用再 Select-String 翻脚本
        pr = F.verify_progress(a.as_of, series=a.series)
        print(THIN)
        print("  验证进度  %d / %d 根   还差 %d 根"
              % (pr["valid"], F.MIN_SAMPLES, pr["need"]))
        if pr["mixed"]:
            print("    ⚠ 口径混合，有效样本按 0 计（verify 会拒绝下结论）")
            print("    → 一键清理：ni.py fund --do purge-fallback --yes")
        # ★ v2.27.7：「尚无」在周末/节假日是守门生效，不是没跑或失败
        if pr["today_done"]:
            print("  今日快照  已有 — 同日重跑覆盖同一份，不增加根数")
        elif not pr["is_trading_day"]:
            nxt = pr.get("next_trading_day")
            print("  今日快照  尚无（本日非交易日，日更会跳过；不产生假样本）")
            if nxt:
                print("    下一交易日  %s（届时自动 +1 根）" % nxt)
        else:
            print("  今日快照  尚无（交易日；日更 18:00 后会自动采集）")
        print("  自动采集  %s" % pr["auto"]["note"])
        # ★ 三分支：weekend 是「周末必跳」，周末本来就不查节假日数据，
        #   guard_missing 为空是正确值，不能硬套「%s 年节假日数据缺失」。
        gm = pr["guard_mode"]
        if gm == "calendar":
            print("  非交易日守门  已启用（周末/法定节假日跳过，不落盘）")
        elif gm == "weekend":
            print("  非交易日守门  已启用（本日为周末，跳过；"
                  "法定节假日按本地日历判定）")
        else:
            yrs = "/".join(str(y) for y in pr["guard_missing"]) or "部分"
            print("  非交易日守门  已启用（周末必跳）；%s 年节假日数据缺失，"
                  "仅按周末判定" % yrs)
        if pr["need"]:
            months = pr["need"] / 21.0
            tail = ("粗估 %s" % pr["eta_date"]) if pr["eta_date"] else "无法估算"
            print("  预计攒够  约 %d 个交易日（≈ %.0f 个月），%s"
                  % (pr["need"], months, tail))
            if pr["eta_mode"] != "calendar":
                print("    ⚠ 估算只扣周末；%s 年节假日数据缺失，实际会更晚"
                      % "/".join(str(y) for y in pr["missing_years"]))
        else:
            print("  验证进度  已达标，可跑 fund --do verify")
        print(LINE)
        return

    # ---- ④ 展示（严格按 available_date 过滤）
    if a.do == "show":
        sym = (a.symbol or "NI").split(",")[0].strip().upper()
        recs = F.load_series("term", symbol=sym, as_of=a.as_of,
                            series=a.series)
        if not recs:
            print(f"  {sym}：截至 {a.as_of or '今天'} 无可用期限结构快照")
            print("    先跑：ni.py fund --do update")
            print(LINE)
            return
        last = recs[-1]
        v = last["value"] or {}
        print(f"  {sym}   数据日 {last['trade_date']}   "
              f"可用日 {last['available_date']}   "
              f"来源 {last['raw'].get('source')}")
        print(THIN)
        print(f"  近月 {v.get('near')}  {v.get('near_px'):,.0f}   "
              f"远月 {v.get('far')}  {v.get('far_px'):,.0f}")
        print(f"  价差 {v.get('spread'):+,.0f} ({v.get('spread_pct'):+.2f}%)   "
              f"间隔 {v.get('days')} 天")
        print(f"  展期收益率 {v.get('roll_yield_pct'):+.2f}%/年   "
              f"→ {v.get('structure')}")
        print(f"  交割日口径 {v.get('expiry_source')}   "
              f"选腿 {v.get('select_mode')}")
        print(THIN)
        if v.get("expiry_source") == "approx":
            print("  ⚠ 交割日按合约月 15 日近似，不是交易所公告值；"
                  "别和 quote 精确序列混拼")
        print("  ⚠ 展期收益率是移仓成本的参考基准，不是精确盈亏预测；"
              "当前只展示，不进评级")
        print(f"  历史可用 {len(recs)} / {F.MIN_SAMPLES} 根")
        print(LINE)
        return

    # ---- ⑤ 采集
    if a.do == "update":
        def _fund_progress(msg):
            # ⚠ 必须 flush：v2.27.2 全程零输出，用户只看到「连接已建立」
            #   就以为死机。每一步都即时刷出来，卡在哪一步一眼可见。
            print("  · %s" % msg)
            try:
                sys.stdout.flush()
            except Exception:
                pass

        if not a.offline:
            print("  在线采集：每步均有限时（最长 %.0fs），"
                  "收盘后无行情推送也会按时返回，不会一直等"
                  % a.timeout)
            print("  若某一步长时间无输出，按 Ctrl+C 中断即可；"
                  "此刻还没写盘，不会破坏数据")
            print(THIN)
        snap, info = F.collect_term(
            trade_date=a.date, ann_date=a.ann_date,
            symbols=_fund_syms(a), as_of=a.as_of,
            mode=a.select, save=not a.dry_run,
            force_offline=a.offline, timeout=a.timeout,
            progress=None if a.offline else _fund_progress,
            allow_nontrading=a.allow_nontrading,
            allow_downgrade=a.allow_downgrade)
        if snap is None:
            # ★ v2.27.6：非交易日跳过是正常路径，不是失败
            if info.get("skip") == "non_trading_day":
                print(f"  ⏭ {info.get('detail')}")
                print("    非交易日不产生样本（周末/节假日不计入 200 根）")
                print("    日更每天跑也不会攒出假样本；如需强制："
                      "--allow-nontrading")
                if info.get("day_mode") == "weekend_only":
                    print("    ⚠ 该年节假日数据缺失，守门降级为只判周末")
                print(LINE)
                return
            print(f"  ✕ 采集失败：{info.get('detail')}")
            print("    先跑 ni.py fund --do probe / 检查 contracts.json")
            print(LINE)
            return
        head = ("  仅计算（未落盘，同日在线快照原样保留）"
                if info.get("blocked") else "  采集完成")
        print(f"{head}  数据日 {snap['trade_date']}   "
              f"可用日 {snap['available_date']}   "
              f"品种 {len(snap['items'])} 个")
        if info.get("degraded"):
            print(f"  ⚠ 已降级到 contracts.json：{info.get('reason')}")
            if info.get("blocked"):
                print(f"  ⛔ {info.get('blocked_note')}")
                print("    → 这是保护生效，不是采集失败；同日在线快照原样保留")
            else:
                print("    → 兜底数据可用，但**不是在线采集结果**；"
                      "上面一行是具体失败环节，修好后会自动切回")
        else:
            print("  ✓ 在线采集（TqSdk query_quotes + 单腿行情）")
        print(THIN)
        for k, v in sorted(snap["items"].items()):
            print(f"  {k:<5} {v['near']}→{v['far']}  "
                  f"{v['roll_yield_pct']:+.2f}%/年  {v['structure']}")
        print(THIN)
        print(f"  {info.get('detail')}")
        if info.get("degraded") and not info.get("blocked"):
            print("  ⚠ 兜底快照的 expiry_source=approx（合约月 15 日近似），"
                  "别与 quote 精确序列混拼")
        if a.dry_run:
            print("  （演练：未落盘）")
        print("  自动采集状态见 ni.py fund --do status"
              "（Windows 日更默认开；Termux 走 fund_daily.sh）")
        print(LINE)
        return

    # ---- ⑤b 历史回填（v2.27.9：独立序列，默认只读）
    if a.do == "backfill":
        import fund_hist as FH
        print("  历史回填 · 独立序列 data/fund/hist/（term/ 一根不动）")
        print(THIN)
        if not a.offline:
            print("  每步有限时（最长 %.0fs）；长时间无输出按 Ctrl+C，此刻还没写盘"
                  % a.timeout)
        def _bf_progress(msg):
            print("  · %s" % msg)
            try:
                sys.stdout.flush()
            except Exception:
                pass
        plan, info = FH.collect_hist_online(
            as_of=a.as_of, max_contracts=a.max_contracts,
            select_mode=a.select, timeout=a.timeout,
            progress=_bf_progress)
        if plan is None:
            print("  ✕ 回填采集失败：%s" % info.get("error"))
            if info.get("hint"):
                print("    → %s" % info["hint"])
            print(LINE)
            return
        print(THIN)
        print("  候选交易日 %d → 可算 R 的 %d 根 | 跳过 %s"
              % (plan["candidate_days"], plan["usable_days"],
                 plan["skipped"]))
        if plan["rows"]:
            print("  区间 %s → %s" % (plan["first"], plan["last"]))
            print("  首根 %s 可用日 %s（trade_date+1，收盘后即当时可见）"
                  % (plan["rows"][0]["trade_date"],
                    plan["rows"][0]["available_date"]))
        print("  expired 合约 %d 个 / 实订阅 %d 个 / 耗时 %ss"
              % (info["n_expired"], info["n_subscribed"], info["elapsed"]))
        print("  ⚠ %s" % info["coverage_note"])
        for c, s in sorted(plan.get("kline_stats", {}).items()):
            print("    %-16s 有效 %3d 根（剔除填充 %d / 未来 %d）"
                  % (c, s["effective"], s["placeholder"], s["future"]))
        print(THIN)
        print("  %s" % plan["verdict"])
        print("  manifest 口径指纹 %s" % plan["manifest"]["fingerprint"])
        if a.yes:
            ok, msg = FH.write_series(plan, overwrite=True)
            print("  %s" % ("✓ " + msg if ok else "⛔ " + msg))
            if ok:
                print("  下一步：ni.py fund --do status --series hist")
                print("          ni.py fund --do verify --series hist --save")
        else:
            print("  [演练] 未写盘；确认后加 --yes 落独立序列")
        print("  ⚠ 不显著 → 只展示，不进评级；term/ 逐日序列保留作"
              "纯前瞻样本外验证集")
        print(LINE)
        return

    # ---- ⑦ 上期所仓单日报因子（v2.27.17：独立序列，不动评级）
    if a.do in ("receipt-update", "receipt-backfill", "receipt-status",
                "receipt-show", "receipt-verify"):
        import fund_receipt as R
        rs = a.rseries

        def _rprog(msg):
            print("  · %s" % msg)
            try:
                sys.stdout.flush()
            except Exception:
                pass

        # ---- 逐日采集（只用新门户，保证 daily 序列单一 source）
        if a.do == "receipt-update":
            d = a.date or R.last_trading_day().strftime("%Y-%m-%d")
            istd, mode, miss = F.is_trading_date(d)
            print("  仓单日报 · 逐日采集  %s  序列 daily" % d)
            print(THIN)
            if not istd and not a.allow_nontrading:
                print("  ⏭ 非交易日（%s），不落盘；周末/节假日不产生假样本"
                      % mode)
                print(LINE); return
            if mode == "weekend_only":
                print("  ⚠ %s 年节假日数据缺失，守门降级为只判周末"
                      % "/".join(str(y) for y in miss))
            snap, info = R.collect_day(d, timeout=a.timeout,
                                       allow_legacy=False)
            if snap is None:
                print("  ✕ %s" % info.get("error"))
                print("    URL %s" % info.get("url", ""))
                print("    新门户失败不回退旧 .dat（避免 daily 序列混 source）；"
                      "历史数据请用 receipt-backfill")
                print(LINE); return
            print("  数据日 %s   可用日 %s   来源 %s"
                  % (snap["trade_date"], snap["available_date"],
                     snap["source"]))
            print("  解析 %s 个品种表 / %s 系统代码  %s 字节"
                  % (info["n_rows"], len(snap["items"]), info["bytes"]))
            print(THIN)
            for k in ("NI", "SS"):
                v = snap["items"].get(k)
                if v:
                    print("  %-3s %s %s  仓单 %s  增减 %+g  （%s）"
                          % (k, v["unit"],
                             "✓同单位" if not v["unit_mixed"] else "⚠单位混合",
                             format(v["volume"], ",.0f"), v["change"],
                             "、".join(v["tables"])))
            print(THIN)
            if a.yes:
                ok, msg = R.write_series([snap], rseries="daily")
                print("  %s %s" % ("✓" if ok else "⛔", msg))
            else:
                print("  [演练] 未写盘；确认后加 --yes 落 data/fund/receipt/")
            print("  自动采集：日更链不接此命令（默认关），"
                  "历史数据用 receipt-backfill 一次回填")
            print(LINE); return

        # ---- 历史回填（新门户优先 / 404 回退旧 .dat，写独立序列）
        if a.do == "receipt-backfill":
            R.FORCE_IPV4 = a.force_ipv4
            need = max(1, min(a.days, 600))
            print("  仓单日报 · 历史回填  独立序列 data/fund/receipt_hist/")
            print(THIN)
            print("  单请求限时 %.0fs；长时间无输出按 Ctrl+C，此刻还没写盘"
                  % a.timeout)
            # ★ v2.27.19 连通性预检：TCP/TLS 层不通时快速失败，
            #   避免降级后 300 次请求各自超时（≈40 分钟空跑）。
            if not a.skip_preflight:
                pf = R.preflight(timeout=min(a.timeout, 6.0), tries=2,
                                 force_ipv4=False)
                if not pf["ok"]:
                    print("  ✕ 连通性预检失败：%s" % pf["kind"])
                    print("    %s" % pf["detail"])
                    print(THIN)
                    print("  %s" % pf["hint"])
                    print("  本机诊断（pwsh）：")
                    print("    Test-NetConnection www.shfe.com.cn -Port 443")
                    print("    curl.exe -4 -I https://www.shfe.com.cn/"
                          "data/tradedata/future/dailydata/stock_data_list.dat")
                    print("    curl.exe -6 -I https://www.shfe.com.cn/"
                          "data/tradedata/future/dailydata/stock_data_list.dat")
                    print("    python -c \"import socket;print("
                          "socket.getaddrinfo('www.shfe.com.cn',443))\"")
                    print("  若 -4 通、 -6 不通 → 加 --force-ipv4 重跑")
                    print("  已落盘数据未动；网络恢复后加 --resume --yes 继续")
                    print(LINE); return
                print("  · 连通性预检 ✓（%s，%.2fs）"
                      % (pf["kind"], pf["elapsed"]))
            if a.force_ipv4:
                print("  · --force-ipv4 已启用：仅对 www.shfe.com.cn "
                      "过滤 AAAA 解析")
            days, lst = R.available_days(a.timeout)
            degraded = not lst.get("ok")
            if degraded:
                # ★ v2.27.18：stock_data_list.dat 只是「近期交易日清单」，
                #   不是数据源本身。本机 2026-12-13 实测 TLS 握手超时
                #   （_ssl.c:1126），旧版直接 return 让整条回填白跑。
                #   降级为「由今日按周末规则往前枚举」，节假日靠 404 跳过，
                #   与有清单时同一套 enumerate_days 逻辑，不产生假样本。
                print("  ⚠ 日期列表取不到：%s" % lst.get("error"))
                print("    → 已降级为按周末枚举交易日（只扣周末）；"
                      "法定节假日靠 404 跳过，不落假样本")
            use = R.enumerate_days(days, need)
            if degraded:
                print("  · 按周末枚举，回填目标 %d 个交易日（%s→%s）"
                      % (len(use), use[0] if use else "—",
                         use[-1] if use else "—"))
            else:
                print("  · 日期列表 %d 天（%s→%s），回填目标 %d 个交易日"
                      % (lst["n"], days[0] if days else "—",
                         days[-1] if days else "—", len(use)))
            print("  · 新门户优先；404 才回退旧 .dat（已跳过合计$$Subtotal 行）")
            snaps, failed, srcs = [], [], {}
            import time as _t
            t0 = _t.time()
            if a.resume:
                done = set()
                hd = R.series_dir("hist")
                if os.path.isdir(hd):
                    done = {fn[:8] for fn in os.listdir(hd)
                            if fn.endswith(".json")
                            and not fn.startswith((".", "_"))}
                before = len(use)
                use = [d for d in use if d not in done]
                print("  · --resume 跳过已落盘 %d 天，剩余 %d 个请求"
                      % (before - len(use), len(use)))
            for i, d in enumerate(use):
                sn, inf = R.collect_day(d, timeout=a.timeout,
                                        allow_legacy=True)
                if sn is None:
                    failed.append((d, inf.get("error", "")[:70]))
                else:
                    snaps.append(sn)
                    srcs[sn["source"]] = srcs.get(sn["source"], 0) + 1
                if (i + 1) % 40 == 0 or i + 1 == len(use):
                    _rprog("进度 %d/%d，落 %d 份，失败 %d"
                           % (i + 1, len(use), len(snaps), len(failed)))
                _t.sleep(0.05)
            print(THIN)
            print("  可采 %d / %d 份 | 失败 %d | 耗时 %.1fs"
                  % (len(snaps), len(use), len(failed), _t.time() - t0))
            print("  来源分布 %s" % srcs)
            if snaps:
                print("  区间 %s → %s" % (snaps[0]["trade_date"],
                                          snaps[-1]["trade_date"]))
                # 拼接点差分校验（跨源也适用）
                recs = [{"trade_date": x["trade_date"], "value": x["items"]}
                        for x in snaps]
                bad = R.consistency_check(recs)
                print("  逐日差分校验（V_t−V_{t-1} ≈ change_t）：%s"
                      % ("✓ 全部通过" if not bad else
                         "⚠ %d 处不一致" % len(bad)))
                if bad:
                    ex = R.explain_diff(snaps, bad)
                    for e in ex["splice_scope"]:
                        print("    ↳ 跨源范围扩展（可解释）%s %s："
                              "%s→%s，表 %d→%d %s"
                              % (e["date"], e["code"],
                                 e["from_source"], e["to_source"],
                                 e["tables_before"], e["tables_after"],
                                 "/".join(e["tables"] or [])))
                        print("      差 %+g 但新口径内 change=%+g"
                              "（隐含新口径昨值 %s）；两源都真实，仅覆盖范围不同"
                              % (e["diff"], e["change"],
                                 format(e["implied_prev_new_scope"], ",.0f")))
                    for e in ex["real_mismatch"]:
                        print("    ↳ 真口径不一致 %s %s：差 %+g / change %+g"
                              "，需修解析器" % (e["date"], e["code"],
                                             e["diff"], e["change"]))
                    tgt = [b for b in bad if b[1] in ("NI", "SS")]
                    print("    目标品种 NI/SS：%s"
                          % ("✓ 无不一致，差分守门通过" if not tgt
                             else "⚠ %s" % tgt))
                    if ex["real_mismatch"] and not ex["splice_scope"]:
                        print("    ⚠ 无可解释分类，verify 会拒绝下结论")
                for k in ("NI", "SS"):
                    v = snaps[-1]["items"].get(k)
                    if v:
                        print("    %-3s %s 仓单 %s  增减 %+g"
                              % (k, v["unit"], format(v["volume"], ",.0f"),
                                 v["change"]))
            if failed:
                print("  失败样例 %s" % failed[:4])
            print(THIN)
            ready = len(snaps) >= F.MIN_SAMPLES
            if degraded:
                print("  ⚠ 本次为「日期列表不可用」降级口径；"
                      "结果仍逐日来自官网页面，不是 Mock 或缓存")
            print("  %s 样本 %d / %d 根"
                  % ("✓ 已过门槛，可做验证" if ready else "⚠ 未达门槛",
                     len(snaps), F.MIN_SAMPLES))
            print("  manifest 口径指纹 %s"
                  % R.build_manifest(snaps)["fingerprint"])
            if a.yes:
                ok, msg = R.write_series(snaps, rseries="hist")
                print("  %s %s" % ("✓" if ok else "⛔", msg))
                if ok and ready:
                    print("  下一步：ni.py fund --do receipt-verify "
                          "--rseries hist --save")
            else:
                print("  [演练] 未写盘；确认后加 --yes 落独立序列")
            print("  ⚠ 不显著 → 只展示，不进评级；"
                  "data/fund/receipt/ 逐日序列与 term/ 均不改动")
            print(LINE); return

        # ---- 状态
        if a.do == "receipt-status":
            st = R.status(rs, a.as_of, a.symbol or "NI")
            print("  仓单序列 %s   截止 %s   门槛 %d 根"
                  % (rs, a.as_of or "今天", F.MIN_SAMPLES))
            print(THIN)
            print("  文件 %d   可用 %d   未生效 %d   品种代码 %d"
                  % (st["files"], st["usable"], st["pending"],
                     st["n_codes"]))
            print("  区间 %s → %s" % (st["first"] or "—", st["last"] or "—"))
            print("  来源 %s" % ("/".join(st["sources"]) or "—"))
            print("  逐日差分校验（%s）%s"
                  % (st["symbol"],
                     "✓ 通过" if not st["consistency_bad"] else
                     "⚠ %d 处不一致" % len(st["consistency_bad"])))
            if st["consistency_bad_all"]:
                print("  全局另有 %d 处不一致（其他品种，不影响 %s 验证）"
                      % (len(st["consistency_bad_all"]), st["symbol"]))
            print("  可验证 %s（样本 %d / %d）"
                  % ("✓" if st["ready"] else "×",
                     st["usable"], F.MIN_SAMPLES))
            print(THIN)
            print("  daily=data/fund/receipt/ 逐日（单一来源）；"
                  "hist=data/fund/receipt_hist/ 回填（含 manifest）")
            print("  两份不自动合并；technicals.py / 评级层不动")
            print(LINE); return

        # ---- 展示
        if a.do == "receipt-show":
            sym = (a.symbol or "NI").split(",")[0].strip().upper()
            recs = R.load_series(rs, symbol=sym, as_of=a.as_of)
            if not recs:
                print("  %s：截至 %s 无可用仓单快照（序列 %s）"
                      % (sym, a.as_of or "今天", rs))
                print("    先跑 receipt-update --yes 或 receipt-backfill --yes")
                print(LINE); return
            last = recs[-1]
            v = last["value"] or {}
            print("  %s   数据日 %s   可用日 %s   来源 %s"
                  % (sym, last["trade_date"], last["available_date"],
                     last["raw"].get("source")))
            print(THIN)
            print("  仓单 %s %s   增减 %+g   表 %s"
                  % (format(F._num(v.get("volume")) or 0, ",.0f"),
                     v.get("unit") or "—", v.get("change") or 0,
                     "、".join(v.get("tables") or [])))
            print("  历史可用 %d / %d 根（序列 %s）"
                  % (len(recs), F.MIN_SAMPLES, rs))
            print(THIN)
            for r in recs[-8:]:
                vv = r["value"] or {}
                print("    %s  %s %s  %+g"
                      % (r["trade_date"],
                         format(F._num(vv.get("volume")) or 0, ",.0f"),
                         vv.get("unit") or "", vv.get("change") or 0))
            print("  ⚠ 仓单量只展示，不进评级")
            print(LINE); return

        # ---- 验证守门
        if a.do == "receipt-verify":
            sym = (a.symbol or "NI").split(",")[0].strip().upper()
            try:
                fw = tuple(int(x) for x in a.forwards.split(",") if x.strip())
            except ValueError:
                print("  ⚠ --forwards 应为逗号分隔整数，如 1,5,10,20")
                print(LINE); return
            r = R.verify(sym, rseries=rs, as_of=a.as_of, forwards=fw,
                         align=a.align)
            print("  %s  序列 %s   因子 %s   收益起点 %s"
                  % (sym, rs, "ln(V_t/V_{t-1}) 仓单变动率", a.align))
            if not r.get("ok"):
                print(THIN)
                print("  %s" % (r.get("reason") or r.get("hint")))
                print(THIN)
                print("  %s" % r.get("hint"))
                print("  ✅ 这是守门生效，不是命令失败")
            else:
                print(THIN)
                print("  样本 %d 根   Bonferroni p<%.5f   口径 %s"
                      % (r["n"], r["bonf_threshold"],
                         "/".join(r["sources"])))
                for f, d in r["windows"].items():
                    print("  %2d日  IC %+.4f  n=%d  有效n=%d  p=%.5f  %s"
                          % (f, d["ic"] or 0, d["n"], d["n_eff"],
                             d["p"] if d["p"] is not None else 1.0,
                             "✓ 存活" if d["significant"] else "×"))
                print(THIN)
                print("  %s" % r["hint"])
            md = F.render_verify(r)
            if a.save:
                import io as _io
                try:
                    # ★ v2.27.18：hist 报告原先固定一个文件名，
                    #   NI 与 SS 两次 --save 会互相覆盖。按品种分文件。
                    rp = (FUND_RECEIPT_REPORT if rs == "daily" else
                          os.path.join(HERE, "data", "fund",
                                       "fund_receipt_verify_%s_%s.md"
                                       % (rs, sym)))
                    os.makedirs(os.path.dirname(rp), exist_ok=True)
                    _io.open(rp, "w", encoding="utf-8").write(md)
                    print("  报告 → %s  （序列 %s / 品种 %s）"
                          % (os.path.relpath(rp, HERE), rs, sym))
                except Exception as e:
                    print("  ⚠ 报告写入失败：%s" % str(e)[:100])
            else:
                print("  （加 --save 生成 Markdown 报告）")
            print("  ⚠ 不显著 → 只展示，不进评级；先验后接铁律不变")
            print(LINE); return

    # ---- ⑥ 验证守门
    if a.do == "verify":
        sym = (a.symbol or "NI").split(",")[0].strip().upper()
        try:
            fw = tuple(int(x) for x in a.forwards.split(",") if x.strip())
        except ValueError:
            print("  ⚠ --forwards 应为逗号分隔整数，如 1,5,10,20")
            print(LINE); return
        r = F.verify_term(sym, as_of=a.as_of, forwards=fw,
                          series=a.series)
        if not r.get("ok"):
            print(f"  {sym}：{r.get('reason') or r.get('hint')}")
            print(THIN)
            print(f"  {r.get('hint')}")
            print("  ✅ 这是守门生效，不是命令失败。"
                  "样本不足时给 IC 才是错的。")
            print("    继续逐日采集，攒够 200 根再来。")
        else:
            print(f"  {sym}  序列 {r.get('series', 'term')}   "
                  f"样本 {r['n']} 根   "
                  f"Bonferroni p<{r['bonf_threshold']:.5f}")
            print(THIN)
            for f, d in r["windows"].items():
                print(f"  {f:>2}日  IC {d['ic']:+.4f}  n={d['n']}  "
                      f"有效n={d.get('n_eff', d['n'])}  "
                      f"p={d['p']:.5f}  "
                      f"{'✓ 存活' if d['significant'] else '×'}")
            print(THIN)
            print(f"  {r['hint']}")
        md = F.render_verify(r)
        if a.save:
            # ★ v2.27.10：ni.py 顶部没有 import io（只在两个函数内部局部
            #   import）。cmd_fund 的 --save 分支一用 io.open 就 NameError，
            #   表现为「⚠ 报告写入失败：name 'io' is not defined」。
            import io
            try:
                os.makedirs(os.path.dirname(FUND_VERIFY_REPORT),
                            exist_ok=True)
                # ★ 按序列分文件：hist 报告不得覆盖 term 报告（反之亦然）
                rp = (FUND_VERIFY_REPORT if a.series == "term" else
                      os.path.join(HERE, "data", "fund",
                                   "fund_verify_report_%s.md" % a.series))
                io.open(rp, "w", encoding="utf-8").write(md)
                print(f"  报告 → {os.path.relpath(rp, HERE)}  （序列 {a.series}）")
            except Exception as e:
                print(f"  ⚠ 报告写入失败：{str(e)[:100]}")
        else:
            print("  （加 --save 生成 Markdown 报告）")
        print("  ⚠ 不显著 → 只展示，不进评级；这条是上一版验证换来的铁律")
        print(LINE)
        return

    print(f"  未知 --do {a.do}")
    print(LINE)


def cmd_tech_validate(a):
    """多窗口 / 样本外 / 多重检验校正：这套评级到底有没有预测力。"""
    import tech_validate as V
    try:
        forwards = tuple(int(x) for x in a.forwards.split(",") if x.strip())
    except ValueError:
        print("  ⚠ --forwards 格式应为逗号分隔的整数，如 1,5,10,20")
        return
    if not forwards or min(forwards) < 1 or max(forwards) > 60:
        print("  ⚠ 前瞻窗口需在 1~60 日之间")
        return
    syms = list(V.DEFAULT_SYMS) if a.all else [
        x.strip().upper() for x in (a.symbol or "NI").split(",") if x.strip()]

    print(LINE)
    print("  技术评级 · 多窗口样本外验证")
    print("  逐日切片无未来函数 / 单次循环算全部窗口 / 跨品种 t 检验 + 多重检验校正")
    print(THIN)
    print(f"  品种 {', '.join(syms)}   窗口 {'/'.join(map(str, forwards))} 日   "
          f"最近 {a.bars} 根   步长 {a.step}   "
          f"样本内外 {a.train:.0%}/{(1-a.train):.0%}")
    if a.all:
        print("  ⚠ 五品种约需 1 分钟，请别 Ctrl+C（不影响数据，只是白等）")

    if len(syms) == 1:
        import history as HS
        code = syms[0] if syms[0].endswith("0") else syms[0] + "0"
        rows = HS.load(code)
        if not rows or len(rows) < 250:
            print(f"  {syms[0]}: 历史数据不足（需 ≥250 根日线）")
            print(LINE); return
        v = V.validate_symbol(syms[0], rows, forwards=forwards,
                              step=a.step, max_bars=a.bars,
                              train_ratio=a.train)
        if not v.get("ok"):
            print("  " + str(v.get("error")))
            print(LINE); return
        _print_single(v, forwards)
        if a.json:
            import json
            print(json.dumps({k: x for k, x in v.items()
                             if k != "per_symbol"}, ensure_ascii=False,
                            default=str))
        print(THIN)
        if a.save:
            print("  ⚠ 完整 Markdown 报告需 --all（多品种才能做多重检验校正）")
        print("  单品种易过拟合，建议 --all 五品种复核")
        print(LINE)
        return

    res = V.validate_multi(syms, forwards=forwards, step=a.step,
                           max_bars=a.bars, train_ratio=a.train)
    if not res.get("ok"):
        print("  无有效结果。先跑 ni.py history --do update --symbol XX")
        print(LINE); return
    _print_multi(res, forwards)

    if a.save:
        md = V.render_report(res)
        try:
            open(TECH_VALIDATE_REPORT, "w", encoding="utf-8").write(md)
            print(THIN)
            print(f"  完整报告 → {TECH_VALIDATE_REPORT}")
        except Exception as _e:
            print(f"  ⚠ 报告写入失败：{str(_e)[:100]}")
    else:
        print("  （加 --save 生成完整 Markdown 报告）")
    print(LINE)


def _fmt(v, digits=3):
    return ("%+." + str(digits) + "f") % v if v is not None else "  —  "


def _print_single(v, forwards):
    print(THIN)
    print(f"  样本 {v['n']}（训练 {v['n_train']} / 测试 {v['n_test']}）  "
          f"{v['train_from']}→{v['train_to']} | {v['test_from']}→{v['test_to']}")
    print(THIN)
    print("  " + _pad("窗口", 7) + _pad("基准%", 9) + _pad("IC全", 9)
          + _pad("训练", 9) + _pad("测试", 9) + _pad("高低差%", 10) + "同号")
    for f in forwards:
        d = v["total"].get(f) or {}
        print("  " + _pad(f"{f}日", 7) + _pad(f"{d.get('base') or 0:+.3f}", 9)
              + _pad(_fmt(d.get("ic")).strip(), 9)
              + _pad(_fmt(d.get("ic_train")).strip(), 9)
              + _pad(_fmt(d.get("ic_test")).strip(), 9)
              + _pad(f"{d.get('spread') or 0:+.2f}", 10)
              + ("✓" if d.get("same_sign") else "×"))
    print(THIN)
    print("  训练→测试 IC（看符号是否守住）")
    print("  " + _pad("子集", 16) + "".join(_pad(f"{f}日", 20) for f in forwards))
    for name, cells in v["subsets"].items():
        line = "  " + _pad(name, 16)
        for f in forwards:
            c = cells.get(f) or {}
            a, b = c.get("train"), c.get("test")
            flip = "!" if (a is not None and b is not None and a * b < 0) else " "
            line += _pad(f"{_fmt(a).strip()}→{_fmt(b).strip()}{flip}", 20)
        print(line)


def _print_multi(res, forwards):
    import tech_validate as V
    print(THIN)
    print(f"  检验 {res['n_tests']} 次（{len(V.DIMS)} 维 × {len(forwards)} 窗口 × "
          f"{len(res['symbols'])} 品种）  Bonferroni p<{res['bonf_threshold']:.6f}")
    print(f"  样本外训练/测试 IC 同号率 {res['oos_same_rate']*100:.0f}%"
          f"（{res['oos_pairs']} 组，随机≈50%）")
    print(THIN)
    print("  跨品种加权总分 IC：" + "  ".join(
        f"{f}日 {_fmt(res['total_ic'][f]['ic'])}" for f in forwards))
    print(THIN)
    print("  （每格：合并IC + 跨品种同号数；* 校正后显著，~ 仅 FDR）")
    print("  " + _pad("维度", 8) + "".join(_pad(f"{f}日", 13) for f in forwards))
    for k in V.DIMS:
        line = "  " + _pad(k, 8)
        for f in forwards:
            d = res["merged"][k][f]
            c = res["consistency"][k][f]
            mark = "*" if d.get("bonf") else ("~" if d.get("fdr") else " ")
            line += _pad(f"{_fmt(d.get('ic')).strip()}{mark} {c['agree']}/{c['n']}", 13)
        print(line)
    print(THIN)
    surv = [(k, f) for k in V.DIMS for f in forwards
            if res["merged"][k][f].get("bonf")]
    fdr = [(k, f) for k in V.DIMS for f in forwards
           if res["merged"][k][f].get("fdr")]
    print(f"  Bonferroni 存活 {len(surv)} 项"
          + ("：" + "、".join(f"{k}@{f}日" for k, f in surv) if surv else "")
          + f"   BH-FDR 存活 {len(fdr)} 项   （* 校正后显著，~ 仅 FDR）")
    print(THIN)
    print("  ⚠ p 值用「跨品种 IC 的 t 检验」，不把重叠样本当独立；")
    print("    商品期货共享宏观周期，5 品种同号 ≠ 5 个独立证据。")
    print("  ⚠ 负 IC 不建议反向使用：样本期单一、样本外衰减、未扣交易成本。")


def cmd_tech_attr(a):
    """分维度 IC 归因：哪个维度真有预测力，哪个在凑数。"""
    import tech_ext as X
    import history as HS
    print(LINE)
    print("  技术评级 · 分维度 IC 归因")
    print("  逐日切片（无未来函数）→ 各维度评分对之后 N 日收益的相关性")
    print(THIN)

    syms = []
    if getattr(a, "all", False):
        syms = ["NI", "SS", "CU", "RB", "C"]
    elif a.symbol:
        syms = [x.strip().upper() for x in a.symbol.split(",") if x.strip()]
    else:
        syms = ["NI"]
    print(f"  品种 {', '.join(syms)}   前瞻 {a.forward} 日   "
          f"最近 {a.bars} 根   步长 {a.step}")

    if len(syms) > 1:
        res = X.attribute_multi(syms, forward=a.forward,
                                max_bars=a.bars, step=a.step)
        if not res.get("ok"):
            print("  无有效结果。先跑 ni.py history --do update --symbol XX")
            print(LINE); return
        print(THIN)
        print(f"  {'维度':<8}{'样本':>7}{'合并IC':>10}{'合并rankIC':>12}")
        for k in X.CLASSIC_DIMS:
            v = res["merged"].get(k)
            if not v:
                continue
            print(f"  {k:<8}{v['n']:>7}{v['ic']:>+10.4f}"
                  f"{(v['rank_ic'] or 0):>+12.4f}")
        print(THIN)
        print("  ⚠ 多品种汇总按样本数加权，不混算各品种收益（波动量级不同）")
        agg = {"ok": True, "n": sum(v["n"] for v in res["merged"].values()),
               "forward": a.forward,
               "dims": {k: {"ok": True,
                            "n": v["n"], "ic": v["ic"],
                            "rank_ic": v["rank_ic"],
                            "significant": bool(
                                v["ic"] is not None and v["n"] > 0 and
                                abs(v["ic"]) > 2 / (v["n"] ** 0.5)),
                            "ir": None}
                        for k, v in res["merged"].items()}}
        attr_for_weights = agg
    else:
        code = syms[0] if syms[0].endswith("0") else syms[0] + "0"
        rows = HS.load(code)
        if not rows or len(rows) < 200:
            print(f"  {syms[0]}: 历史数据不足（需 ≥200 根日线）")
            print(LINE); return
        attr_for_weights = X.attribute(rows, forward=a.forward,
                                       max_bars=a.bars, step=a.step)
        if not attr_for_weights.get("ok"):
            print("  " + str(attr_for_weights.get("error")))
            print(LINE); return
        d = attr_for_weights
        print(THIN)
        print(f"  样本 {d['n']} 天   基准持有收益 {d['base_ret']:+.3f}%   "
              f"总分 IC {d['total_ic']:+.4f}"
              if d.get("total_ic") is not None else f"  样本 {d['n']} 天")
        print(THIN)
        print(f"  {'维度':<8}{'IC':>9}{'rankIC':>9}{'IR':>8}"
              f"{'符号胜率':>10}{'多空差':>9}  显著")
        for k in X.CLASSIC_DIMS:
            v = d["dims"].get(k) or {}
            if not v.get("ok"):
                print(f"  {k:<8}{'—':>9}  样本不足")
                continue
            hit = ("%.0f%%" % (v["hit"] * 100)) if v.get("hit") is not None else "—"
            ir = ("%+.2f" % v["ir"]) if v.get("ir") is not None else "—"
            print(f"  {k:<8}{(v['ic'] or 0):>+9.3f}{(v['rank_ic'] or 0):>+9.3f}"
                  f"{ir:>8}{hit:>10}{v['spread']:>+9.2f}"
                  f"  {'✓' if v.get('significant') else '×'}")
        nsig = sum(1 for v in d["dims"].values() if v.get("significant"))
        print(THIN)
        thr = ((d["dims"].get("trend") or {}).get("ic_threshold") or 0)
        print(f"  显著阈值 |IC| > 2/√n ≈ {thr:.3f}；"
              f"{nsig}/{len(X.CLASSIC_DIMS)} 个维度达到")
        print("  ⚠ IC 在阈值内 = 与噪声无法区分，此时调权重等于拿噪声调参")

    sw = X.suggest_weights(attr_for_weights)
    print(THIN)
    print("  建议权重（与原权重各半混合；不显著维度保持原值）")
    for k in X.CLASSIC_DIMS:
        b = sw["base"].get(k, 0); w = sw["weights"].get(k, 0)
        print(f"    {k:<8}{b:.3f} → {w:.3f}  {(w-b):+.3f}")
    for n in sw.get("notes", []):
        print(f"    · {n}")

    if getattr(a, "save", False):
        payload = {"version": 1, "created": __import__("time").strftime(
                       "%Y-%m-%d %H:%M:%S"),
                   "symbols": syms, "forward": a.forward,
                   "bars": a.bars, "step": a.step,
                   "attribution": attr_for_weights,
                   "suggested_weights": sw["weights"],
                   "notes": sw.get("notes", [])}
        ok = _save_tech_attr(payload)
        print(THIN)
        print(("  已保存 → data/tech_attr.json（tech --extended --weights ic 可调）"
               if ok else "  ⚠ 保存失败，结果仍以上面打印为准"))
    else:
        print("  （加 --save 落盘，之后 tech --extended --weights ic 使用）")
    print("  风险提示：单品种/短样本 IC 极易过拟合，"
          "建议 --all 多品种复核后再决定是否改口径")
    print(LINE)


def cmd_tech(a):
    """技术指标多维评级：KDJ/MACD/MA/RSI/布林/量能/CCI/DMI 加权给出多空权重"""
    import technicals as T
    import history as H
    import universe as U

    # --set-symbol 与 --set-days 一样可独立执行、可共存；具体合约统一归一为主连。
    _set_sym_val = None
    _sym_in = getattr(a, "set_symbol", None)
    if _sym_in:
        try:
            _set_sym_val = _save_tech_symbol(_sym_in)
        except ValueError as _e:
            print(f"  ⚠ 默认品种未保存：{_e}")
            return
        print(LINE)
        print(f"  技术评级默认品种 → {_set_sym_val}（data/ui_prefs.json）")
        print(f"  以后界面点「技术评级」或 tech 不填 --symbol 即按 {_set_sym_val} 出图")
        print(LINE)

    # --set-days 可独立执行，不必带行情数据或 --chart；放在所有校验之前，
    # 这样「数据不足」时也能改默认根数。不带 --chart 时设完即返回，
    # 界面（自动附加 --chart）则会接着按新值出图。
    _set = getattr(a, "set_days", None)
    if getattr(a, "set_all", False):
        _set = TECH_DAYS_ALL
    if _set is not None:
        try:
            _v = _save_tech_days(_set)
        except ValueError as _e:
            print(f"  ⚠ 默认根数未保存：{_e}")
            return
        _txt = "全部可用历史（自动缓存）" if _v == TECH_DAYS_ALL else "%d 根" % _v
        _txt2 = "全部可用历史" if _v == TECH_DAYS_ALL else _txt
        print(LINE)
        print(f"  技术评级图表默认根数 → {_txt}（data/ui_prefs.json）")
        print(f"  以后界面点「技术评级」或 tech --chart 不填根数即按 {_txt2} 出图")
        print(LINE)
    # 两个「设默认」都不带 --chart 时设完即返回；界面自动带 --chart 则接着出图。
    if (_set is not None or _set_sym_val) and not getattr(a, "chart", False):
        return

    # 品种优先级：--symbol > 本次 --set-symbol > 偏好文件 > NI。
    # argparse 的 --symbol 默认改成 None，才能区分「没传」与「显式传 NI」。
    raw_sym = (a.symbol or _set_sym_val or _load_tech_symbol() or "NI").upper()
    sym = E._contract_base(raw_sym) or raw_sym
    if sym not in U.ALL:
        print(LINE)
        print(f"  未知品种：{raw_sym}")
        print("  用 compare 查看全部品种")
        print(LINE)
        return

    nm = U.ALL[sym]["name"]
    rows = H.load(_main_code(sym))
    if not rows or len(rows) < 30:
        print(LINE)
        print(f"  {nm} {sym} 日线数据不足（{len(rows) if rows else 0} 根，需 ≥30）")
        print(f"  先跑：ni.py history --do update --symbol {sym}")
        print(LINE)
        return

    # 价格：--price > --live > 最新收盘
    px = None
    px_src = ""
    if a.price:
        px = a.price
        px_src = "手动指定"
    elif a.live:
        try:
            import market
            q = market.cached_price(sym)
            if q and q > 0:
                px = float(q); px_src = "实时行情"
        except Exception:
            pass
        if px is None:
            px_src = "实时取价失败，用收盘"

    # v2.25.0：默认走经典 8 维（technicals.py 未改，分数逐字不变、
    # 每日总分缓存指纹不变）。--extended 才叠加波动率 / 相对强弱 /
    # 分组去相关，由独立模块 tech_ext 负责，绝不回写 T.WEIGHTS。
    _ext = bool(getattr(a, "extended", False))
    _icw = None
    if getattr(a, "weights", "") == "ic":
        _icw = _load_tech_attr_weights()
        if _icw is None:
            print("  ⚠ 没有 IC 建议权重，请先跑：ni.py tech-attr --all --save")
    r = None
    if _ext:
        try:
            import tech_ext as X
            X.set_rs_symbol(sym)
            r = X.analyze_extended(rows, price=px, tf=a.tf,
                                   use_ic=bool(_icw), ic_weights=_icw,
                                   include_rs=not getattr(a, "no_rs", False),
                                   score_sr_multi=getattr(a, "sr_multi", False))
        except Exception as _e:
            print("  ⚠ 扩展分析失败，已回退经典口径：%s" % str(_e)[:120])
            r = None
    if r is None:
        _ext = False
        r = T.analyze(rows, price=px, tf=a.tf)
    if r is None:
        print(LINE); print("  分析失败：数据不足"); print(LINE); return

    tfname = "日线" if a.tf == "daily" else "周线"
    print(LINE)
    print(f"  技术指标多空评级 · {nm} {sym}（{tfname}）")
    print(THIN)
    adx = r.get("adx")
    adx_txt = "—"
    if adx is not None:
        adx_txt = f"{adx:.1f}·{'弱趋势' if adx < 20 else '趋势中' if adx <= 40 else '强趋势'}"
    src_note = f"   [{px_src}]" if px_src else ""
    print(f"  日期 {r['date']}   现价 {r['price']:,.0f}{src_note}   "
          f"ATR {r['atr']:,.0f}   ADX {adx_txt}   样本 {r['bars']}")

    # ---- 各维度 ----
    print(THIN)
    print("  " + _pad("维度", 10) + _pad("评分", 8) + _pad("权重", 7)
          + _pad("加权贡献", 10) + "强度")
    print(THIN)
    NAME = {"trend": "均线趋势", "macd": "MACD", "sr": "支撑压力", "kdj": "KDJ",
            "rsi": "RSI", "boll": "布林带", "vol": "量能持仓", "osc": "其他摆荡",
            "vol_regime": "波动率", "cross_rs": "相对强弱"}
    IND = " " * 10
    # 遍历 scores 而不是硬编码 8 个 key：--extended 自动多出 2 行
    for k in list(r["scores"].keys()):
        sc, w, desc = r["scores"][k]
        if sc is None:
            print("  " + _pad(NAME[k], 10) + _pad("—", 8) + _pad(f"{w:.3f}", 7)
                  + _pad("—", 10) + "  数据不足")
            continue
        contrib = sc * w
        bar = ("+" if sc > 0 else "-") * min(int(abs(sc) / 5), 20)
        print("  " + _pad(NAME[k], 10) + _pad(f"{sc:+.1f}", 8) + _pad(f"{w:.3f}", 7)
              + _pad(f"{contrib:+.1f}", 10) + "  " + bar)
        if (k in ("trend", "vol_regime", "cross_rs")) and " | " in desc:
            _info, _tail = desc.rsplit(" | ", 1)
            l0, rest = _wrap_words(_info, 62, IND)
            _d0, _drest = _wrap_words("| " + _tail, 62, IND)
            rest.append(IND + _d0)
            rest.extend(_drest)
        elif k in ("vol_regime", "cross_rs"):
            l0, rest = _wrap_words(desc, 62, IND)
        else:
            l0, rest = _wrap(desc, 62, IND)
        print(IND + l0)
        for ln in rest:
            print(ln)

    if getattr(a, "chart", False):
        # 结构化图表 ①：各维度加权贡献（界面渲染为真柱状图，正负分色）
        import charts
        _ck, _cv = [], []
        for k in list(r["scores"].keys()):
            sc, w, _d = r["scores"][k]
            _ck.append(NAME.get(k, k))
            _cv.append(None if sc is None else sc * w)
        charts.emit(charts.bar(
            "各维度加权贡献", _ck, _cv, unit="分", zero=True,
            meta=[["综合总分", "%+.1f" % r["total"]],
                  ["结论", str(r["verdict"])],
                  ["样本", "%d 根 / %s" % (r["bars"], tfname)]],
        ))
        # 结构化图表 ②：每日综合总分（逐日回溯，无未来函数）
        # 根数优先级：--days > --all > --set-days/--set-all 刚存的值 > 偏好 > 30
        _days_raw = getattr(a, "days", None)
        _all = getattr(a, "all_days", False)
        if _days_raw is not None:
            _days_src = "--days %s" % _days_raw
        elif _all:
            _days_raw = TECH_DAYS_ALL
            _days_src = "--all 全历史"
        elif _set is not None:
            _days_raw = _v
            _days_src = "本次设为默认 %s" % (
                "全历史" if _v == TECH_DAYS_ALL else "%d 根" % _v)
        else:
            _days_raw = _load_tech_days()
            _days_src = "偏好 %s" % (
                "全历史" if _days_raw == TECH_DAYS_ALL
                else "%d 根（--set-days 可改）" % _days_raw)
        _labels, _vals, _cinfo = _tech_daily_series(rows, _days_raw, tf=a.tf, sym=_main_code(sym), force=getattr(a, "no_cache", False), want_info=True)
        _good = [v for v in _vals if v is not None]
        if _good:
            _word = "每日" if a.tf == "daily" else "每周"
            _pos = sum(1 for v in _good if v >= 0)
            # 柱多时不挤在一屏：界面改成横向滚动（普通根数仍是自适应一屏）
            _scroll = {"bar_px": 14} if len(_labels) > 60 else None
            _cache_txt = "%s（重算 %d 根 / 复用 %d 根）" % (
                _cinfo["mode"], _cinfo["recalc"], _cinfo["cached"])
            charts.emit(charts.bar(
                "%s综合总分 · %s" % (_word, sym), _labels, _vals,
                unit="分", zero=True,
                guides=[{"value": 20, "label": "看多 +20", "color": "#d29922"},
                        {"value": -20, "label": "看空 -20", "color": "#a371f7"}],
                meta=[["区间", "%s ~ %s" % (_labels[0], _labels[-1])],
                      ["根数", "%d" % len(_good)],
                      ["最新", "%+.1f" % _good[-1]],
                      ["均值", "%+.1f" % (sum(_good) / len(_good))],
                      ["偏多", "%d / %d" % (_pos, len(_good))],
                      ["根数来源", _days_src],
                      ["缓存", _cache_txt],
                      ["口径", "按当日收盘重算，与顶部实时价可能不同"]],
                scroll=_scroll,
            ))
    # ---- 市场状态 / 置信度（v2.25.0：纯展示，不改分数） ----
    try:
        import tech_ext as X
        _reg = X.market_regime(r.get("adx"))
        _vr = ((r.get("extra") or {}).get("vol_regime")
               if isinstance(r.get("extra"), dict) else None)
        _age = _data_age_days(rows)
        _cf = X.confidence(r, _vr, _age)
        print(THIN)
        print(f"  市场状态  {_reg['state']}"
              + (f"（ADX {_reg['adx']:.1f}）" if _reg["adx"] is not None else "")
              + f"  {_reg['note']}")
        print(f"    调权    {_reg['effect']}")
        if _cf.get("ok"):
            print(f"  置信度    {_cf['note']}")
            print(f"    一致性 {_cf['consistency']*100:.0f}%  "
                  f"分歧度 {_cf['divergence']*100:.0f}%  "
                  f"信号强度 {_cf['strength']*100:.0f}%  "
                  f"样本 {r['bars']} 根")
            print(f"    数据    {r['date']} · 距今 {_age} 天"
                  f"（新鲜度 {_cf['freshness']*100:.0f}%）"
                  + ("  ⚠ 数据滞后，置信度已下调" if _age > 3 else ""))
            print(f"    建议    {_cf['hint']}")
        if _ext:
            _ex = r.get("extra") or {}
            print(f"  扩展口径  classic {r['classic_total']:+.1f} → "
                  f"extended {r['total']:+.1f}"
                  f"（差 {r['total']-r['classic_total']:+.1f}）")
            for _n in (_ex.get("notes") or []):
                print(f"    · {_n}")
            print("    ⚠ 每日总分柱状图仍按经典口径，"
                  "扩展维度只影响当前截面")
    except Exception:
        pass

    # ---- 综合 ----
    print(THIN)
    total = r["total"]
    print(f"  【综合总分】{total:+.1f}   →   {r['verdict']}")
    lw, sw = r["long_w"], r["short_w"]
    b1 = int(round(lw / 5))
    b2 = int(round(sw / 5))
    print(f"  做多 {lw:5.1f}%  {'█' * b1}{'░' * (20 - b1)}")
    print(f"  做空 {sw:5.1f}%  {'█' * b2}{'░' * (20 - b2)}")

    # ---- 关键位 ----
    # v2.24.0：短中期仍显示最近的 4 条（保持原有阅读习惯），
    #   新增的 90/120/180 日单独成段，保证一定能看到、又不和上面重复。
    sup, res = T.ma_levels(rows, r["price"], r["atr"], tf=a.tf)
    LONG_SET = set(getattr(T, "MA_LONG", ()))

    def _lv_line(item, side):
        n, m, pct, datr, up = item
        d = f"{datr:.2f}ATR" if datr is not None else "—"
        word = ("向上↑·支撑有效" if up else "向下↓·支撑弱") if side == "sup" \
            else ("向下↓·压力有效" if not up else "向上↑·压力弱")
        return (f"      MA{n:<3} {m:>10,.0f}  {pct:+6.2f}%  {d:>8}  {word}")

    print(THIN)
    print("  关键位（均线作动态支撑压力，距离以 ATR 归一化）")
    short_sup = [x for x in sup if x[0] not in LONG_SET][:4]
    short_res = [x for x in res if x[0] not in LONG_SET][:4]
    if short_sup:
        print("    下方支撑：")
        for it in short_sup:
            print(_lv_line(it, "sup"))
    if short_res:
        print("    上方压力：")
        for it in short_res:
            print(_lv_line(it, "res"))
    longs = sorted([x for x in (sup + res) if x[0] in LONG_SET],
                   key=lambda x: x[0])
    if longs:
        print("    长周期均线（90 / 120 / 180 日）：")
        for it in longs:
            side = "sup" if it[1] < r["price"] else "res"
            print(_lv_line(it, side))

    # ---- 操作参考 ----
    print(THIN)
    print("  操作参考（风控口径，非投资建议）")
    atrv = r["atr"] or 0
    if total >= 20:
        sl = (sup[0][1] - 0.3 * atrv) if sup else r["price"] - 1.5 * atrv
        tp = (res[0][1] - 0.2 * atrv) if res else r["price"] + 2.0 * atrv
        print(f"    方向：偏多   参考止损 {sl:,.0f}（最近支撑外 0.3×ATR）")
        print(f"    目标 {tp:,.0f}（最近压力内留缓冲）   "
              f"单笔风险按账户 1%~2% 倒推手数")
    elif total <= -20:
        sl = (res[0][1] + 0.3 * atrv) if res else r["price"] + 1.5 * atrv
        tp = (sup[0][1] + 0.2 * atrv) if sup else r["price"] - 2.0 * atrv
        print(f"    方向：偏空   参考止损 {sl:,.0f}（最近压力外 0.3×ATR）")
        print(f"    目标 {tp:,.0f}（最近支撑内留缓冲）   "
              f"单笔风险按账户 1%~2% 倒推手数")
    else:
        print("    方向：中性/观望 —— 多空权重接近，信号不明确。")
        print("    建议等总分突破 ±20 再动手，或用 smaller 仓位试单。")
    if abs(total) < 35:
        print("    ⚠ 总分未过 ±35，属弱信号；与 plan/card 的仓位建议交叉验证后再执行。")

    print(THIN)
    print("  口径：指标基于【连续合约】" + f"{sym}0 日线；"
          + ("具体合约存在基差，价位仅作参考。" if raw_sym != sym else ""))
    print("        超买超卖已按「对主信号衰减」处理，不会因 KDJ>80 直接翻空。")
    print(LINE)


# ------------------------------------------------------------------ 全市场扫描
def cmd_tech_scan(a):
    """对所有品种跑技术指标评级，输出最强多头/空头信号"""
    import technicals as T
    import history as H
    import universe as U

    tf = a.tf
    out = []
    # 僵尸品种：日线长期停更（如 WR0 线材停更 38 天），
    # 用死数据算出的技术评级是假信号，排除出榜单
    try:
        _zombie = {s for s, _, _ in H.zombie_symbols(days=30)}
    except Exception:
        _zombie = set()
    for sym in sorted(U.ALL.keys()):
        # ⚠ 与 fit / scan 统一：中金所金融期货（IF/IH/IC/IM/T/TF/TS/TL）
        #   不在此扫描结果中 —— 你不做这些品种，混进来只会污染 TOP 榜单
        #   （此前 TL 三十债、IH 上证50 长期占据最强多/空头前几名）
        try:
            if E.is_futures_symbol(sym):
                continue
        except Exception:
            pass
        if sym in _zombie:
            continue
        try:
            rows = H.load(_main_code(sym))
            if not rows or len(rows) < 60:
                continue
            r = T.analyze(rows, tf=tf)
        except Exception:
            continue
        if r is None:
            continue
        out.append((sym, U.ALL[sym]["name"], r["total"], r["verdict"], r))

    if not out:
        print(LINE); print("  无可用品种（日线数据不足）"); print(LINE); return
    out.sort(key=lambda x: -x[2])

    print(LINE)
    print(f"  全市场技术指标扫描（{tf}）  共 {len(out)} 个品种")
    print(THIN)
    print("  " + _pad("品种", 8) + _pad("名称", 10) + _pad("总分", 9) + "评级")
    print(THIN)
    print("  —— 最强多头 TOP ——")
    for sym, nm, tot, vd, _ in out[:a.top]:
        print("  " + _pad(sym, 8) + _pad(nm, 10) + _pad(f"{tot:+.1f}", 9) + vd)
    print(THIN)
    print("  —— 最强空头 TOP ——")
    for sym, nm, tot, vd, _ in out[-a.top:][::-1]:
        print("  " + _pad(sym, 8) + _pad(nm, 10) + _pad(f"{tot:+.1f}", 9) + vd)
    print(THIN)
    print("  用法：ni.py tech --symbol XX 查看该品种完整维度明细")
    print(LINE)


# ------------------------------------------------------------------ 收盘复盘
def cmd_postmortem(a):
    """收盘复盘：把当日交易放进当日K线 + 持仓期分钟路径里做执行质量分析"""
    import postmortem as PM

    trades = E.load_trades()
    if not trades:
        print(LINE)
        print("  收盘复盘（执行质量分析）")
        print(THIN)
        print("  暂无交易记录。")
        print(LINE)
        return

    # --recent / --all / --date 决定分析范围
    if a.all or a.recent:
        from collections import defaultdict
        by = defaultdict(list)
        for t in trades:
            d = str(t.get("time") or "")[:10]
            if d:
                by[d].append(t)
        days = sorted(by.keys(), reverse=True)
        if a.recent:
            days = days[:a.recent]
        targets = sorted(days)
        if not targets:
            print(LINE); print("  无可分析交易日"); print(LINE); return
    else:
        targets = [a.date] if a.date else [None]

    for tgt in targets:
        _pm_one_day(PM, trades, tgt, a)


def _pm_one_day(PM, trades, date, a):
    date, res, agg = PM.analyze_day(trades, date=date, symbol=a.symbol)
    if date is None:
        print(LINE)
        print("  收盘复盘（执行质量分析）")
        print(THIN)
        print(f"  无匹配交易日" + (f"（--date {a.date}）" if a.date else ""))
        print(LINE)
        return

    print(LINE)
    print(f"  收盘复盘 · {date}（执行质量分析）")
    print(THIN)

    # 当日 K 线（取第一笔的品种作代表；多品种则逐个打印）
    seen = set()
    for r in res:
        dk = r["day"]
        if r["symbol"] in seen or dk["o"] is None:
            continue
        seen.add(r["symbol"])
        nm = U.ALL.get(r["symbol"], {}).get("name", r["symbol"])
        flag = "" if dk["reliable"] else "  ⚠不完整"
        print(f"  {nm} {r['symbol']}0  开 {dk['o']:,.0f}  高 {dk['h']:,.0f}  "
              f"低 {dk['l']:,.0f}  收 {dk['c']:,.0f}   [{dk['src']}]{flag}")
        if dk["note"]:
            print(f"      {dk['note']}")

    skipped = agg.get("skipped") or []
    if not res:
        print(THIN)
        print(f"  当日 {len(skipped)} 笔交易全部无法分析（缺K线数据）")
        for t, why in skipped[:6]:
            print(f"    {t.get('symbol')} @{t.get('entry')} → {t.get('exit')}   {why}")
        print(THIN)
        print("  提示：分钟线硬上限 1023 根（新浪接口），老数据可能取不到。")
        print("       先用 history --do update --symbol NI 更新，或分析近期交易日。")
        print(LINE)
        return

    print(THIN)
    print("  #   品种  方向 手数   开仓价→平仓价      盈亏     择时  捕获MFE  MAE/MFE")
    print(THIN)

    for i, r in enumerate(res, 1):
        nm = U.ALL.get(r["symbol"], {}).get("name", r["symbol"])
        sd = "多" if r["side"] == "long" else "空"
        sc = f"{r['score_in']:.0f}" if r.get("score_in") is not None else "—"
        cm = f"{r['capture_mfe']*100:.0f}%" if r.get("capture_mfe") is not None else "—"
        if r.get("mae") is not None and r.get("mfe") is not None:
            mm = f"{r['mae']:,.0f}/{r['mfe']:,.0f}"
        else:
            mm = "—"
        print(f"  {i:<3} {nm[:6]:<6}{sd}  {r['qty']:>3}手 "
              f"{r['entry']:>9,.0f}→{r['exit']:<9,.0f} {r['pnl']:>+9,.0f} "
              f"{sc:>5}  {cm:>7}  {mm}")

    # 明细
    print(THIN)
    print("  明细")
    for i, r in enumerate(res, 1):
        nm = U.ALL.get(r["symbol"], {}).get("name", r["symbol"])
        sd = "多" if r["side"] == "long" else "空"
        print(THIN)
        print(f"  #{i} {nm} {sd} {r['qty']}手  "
              f"{r['entry']:,.0f} → {r['exit']:,.0f}   盈亏 {r['pnl']:+,.0f}")
        # 滑点
        if r.get("slip_tot") is not None:
            print(f"      执行滑点  开 {r['slip_in']:+,.0f}  平 {r['slip_out']:+,.0f}  "
                  f"合计 {r['slip_tot']:+,.0f} 元/单位 ≈ {r['slip_amt']:+,.0f} 元")
        else:
            print(f"      执行滑点  —（无分钟线参照）")
        # 位置
        if r.get("loc_in") is not None:
            print(f"      日内位置  开仓 {r['loc_in']*100:.0f}%  "
                  f"平仓 {r['loc_out']*100:.0f}%   "
                  f"捕获日内区间 {r['captured']*100:.0f}%")
        else:
            print(f"      日内位置  —")
        # MAE/MFE
        if r.get("mae") is not None:
            extra = ""
            if r.get("capture_mfe") is not None:
                extra = f"  捕获 {r['capture_mfe']*100:.0f}%"
            if r.get("edge") is not None and r.get("mfe") and r["mfe"] > 1e-9:
                extra += f"  盈亏比(MFE/MAE) {r['edge']:.2f}"
            elif r.get("mfe") is not None and r["mfe"] <= 1e-9:
                extra += "  全程无浮盈（买入即不利）"
            print(f"      MAE/MFE   {r['mae']:,.0f} / {r['mfe']:,.0f} 元/单位"
                  f"  （{r['mae_amt']:,.0f} / {r['mfe_amt']:,.0f} 元）{extra}")
        else:
            print(f"      MAE/MFE   —")
        print(f"      时段      {r['sess_in']} → {r['sess_out']}"
              + (f"   持仓 {r['path_n']} 根K线" if r.get('path_n') else ""))
        if r.get("with_trend") is not None:
            print(f"      顺势      {'是' if r['with_trend'] else '否（逆势）'}"
                  + (f"   当日涨跌 {r['trend']*100:+.2f}%" if r.get('trend') is not None else ""))
        for w in r["warnings"]:
            print(f"      ⚠ {w}")

    # 汇总
    print(THIN)
    print("  当日汇总")
    print(THIN)
    wr = f"{agg['win']}/{agg['n']}" if agg["n"] else "—"
    print(f"    笔数 {agg['n']}   胜 {wr}   合计盈亏 {agg['pnl']:+,.0f} 元")
    if agg["n"] and agg.get("slip") is not None:
        print(f"    执行成本合计 {agg['slip']:+,.0f} 元"
              f"（平均每笔 {agg['slip']/agg['n']:+,.0f} 元）")
    if agg.get("avg_score_in") is not None:
        print(f"    开仓择时均分 {agg['avg_score_in']:.0f}/100   "
              f"平仓择时均分 {agg['avg_score_out']:.0f}/100")
    if agg.get("avg_captured") is not None:
        print(f"    日内区间捕获 {agg['avg_captured']*100:.0f}%")
    if agg.get("avg_capture_mfe") is not None:
        print(f"    最大浮盈捕获 {agg['avg_capture_mfe']*100:.0f}%")
    if agg["n"]:
        print(f"    顺势笔数     {agg['with_trend']}/{agg['n']}")
    if skipped:
        print(f"    未分析       {len(skipped)} 笔（缺K线数据）")

    # 诊断
    tips = PM.diagnose(res, agg)
    if tips:
        print(THIN)
        print("  诊断与建议")
        for t_ in tips:
            print(f"    • {t_}")

    print(THIN)
    print("  口径：分钟线为【连续合约】NI0，成交为【具体合约】，")
    print("        滑点含基差，仅看量级与相对变化，不作精确成本记账。")
    print("        滑点【不利为正】：负值表示成交价优于当时市场价。")
    print(LINE)


# ------------------------------------------------------------------ check

def _rollover_alerts():
    """
    移仓压力提示 —— 只对【当前持仓】的合约生效。

    空仓时不产生任何输出：自然人不得进入交割月，这条约束只对持仓者成立。
    返回字符串列表，每项一行。
    """
    out = []
    try:
        pos = E.load_positions() or []
    except Exception:
        return out
    if not pos:
        return out
    try:
        import contract as CT
    except Exception:
        CT = None
    from datetime import date
    today = date.today()
    for p in pos:
        code = str(p.get("symbol") or p.get("code") or "").upper()
        if not code:
            continue
        exp = None
        try:
            if CT is not None:
                exp = CT.last_trade_day(code)
        except Exception:
            exp = None
        if exp is None:
            try:
                exp = U.ALL.get(code, {}).get("expiry")
            except Exception:
                exp = None
        if not exp:
            continue
        try:
            if isinstance(exp, str):
                y, m, d = [int(x) for x in exp.split("-")[:3]]
                ed = date(y, m, d)
            else:
                continue
        except Exception:
            continue
        left = (ed - today).days
        if left < 0:
            out.append(f"⛔ {code} 已过最后交易日（{exp}）—— 立即处理")
        elif left <= 5:
            out.append(f"⛔ {code} 距最后交易日仅 {left} 天（{exp}）—— 自然人须尽快归零")
        elif left <= 15:
            out.append(f"⚠ {code} 距最后交易日 {left} 天（{exp}）—— 临近交割会提保，注意移仓")
    return out


def cmd_check(a):
    c = E.session_check()
    print(LINE)
    print(f"  当前时间 {c['time']}")
    print(THIN)
    if c["session"]:
        print(f"  当前时段 {c['session']}")
        if c["session"].startswith("夜盘"):
            print("    ⚠ 夜盘对应 LME 活跃时段，跳空大；资金量有限时建议只做日盘")
        if c["session"] == "日盘③":
            print("    ⚠ 已过 14:30 请执行时间止损；14:50 前强制清仓")
        if c["session"] == "日盘①":
            print("    提示 09:00–09:30 只看不动，不追开盘跳空")
    else:
        print(f"  {c['hint']}")
    print(f"  可开日内仓 {'是' if c['intraday_ok'] else '否'}")
    print(THIN)
    print("  日历风险（未来 14 天）")
    al = E.calendar_alerts(14)
    print("    无" if not al else "")
    for ds, d, txt in al:
        print(f"    {ds}  {'★今天' if d==0 else str(d)+'天后':>7}  {txt}")
    ex = E.calendar_extra_alerts(14)
    if ex:
        print(THIN)
        print("  交易日风险（提保/无夜盘/节后跳空）")
        _KI = {"margin": "提保", "nonight": "无夜盘",
               "gap": "跳空", "manual": "人工"}
        for ds, d, k, txt in ex:
            print(f"    {ds}  {'★今天' if d==0 else str(d)+'天后':>7}"
                  f"  [{_KI.get(k, k):<4}] {txt}")
    print(THIN)
    # ⚠ 曾是硬编码的两行 NI2610 建议（最后交易日 10/15、建议 09/28 前移仓）。
    #   ① 与上面"日历风险（未来 14 天）无"自相矛盾 —— 上面说无，下面又列一条；
    #   ② 日期写死，10-16 之后再跑就是过期 18 天的失效信息；
    #   ③ 用户空仓时这条毫无意义（自然人不得交割只对持仓者构成约束）。
    #   改为动态：只在【确实持有临近/已过最后交易日的合约】时才提示。
    _roll = _rollover_alerts()
    if _roll:
        for _ln in _roll:
            print("  " + _ln)
    else:
        print("  移仓压力：无（当前无持仓，自然人交割限制不适用）")
    # 动态保证金情景
    try:
        from datetime import date
        # ⚠ 曾用 a.symbol —— 但 daily 从未定义 --symbol 参数，必然 AttributeError。
        #   后果：节前提保（实测 ×1.5，15%→22%）这种直接影响可开手数的关键
        #   信息被 except 静默吞掉，盘前简报里完全看不到。
        #   改为对简报实际监控的每个品种分别计算。
        _syms = getattr(a, "symbols", None) or ["NI", "SS"]
        print(THIN)
        print("  保证金情景（节假日常有临时提保，直接压缩可开手数）")
        for _s in _syms:
            try:
                r = E.margin_regime(_s.upper(), date.today())
            except Exception:
                continue
            print(f"    {_s.upper()}：交易所 {r['base_exch']*100:.0f}%  →  "
                  f"公司常规 {r['base_firm']*100:.0f}%  →  "
                  f"当前 {r['effective']*100:.0f}%  (×{r['mult']})")
            for i in r["items"]:
                print(f"      ⚠ {i['note']}")
            if r["mult"] == 1.0:
                print("      常规期间，无临时提保")
        print("    ⚠ 规则化估算：实盘以期货公司/交易所当日公告为准")
    except Exception as e:
        print(f"  （保证金情景不可用：{type(e).__name__}）")
    print(LINE)


# ------------------------------------------------------------------ log/status
def cmd_log(a):
    # 品种先校验：add_trade 内部 spec() 对未知代码直接抛 KeyError，
    # 异常会冒到顶层变满屏 Traceback（实测 log --symbol ZZZZ 即崩）。
    if _spec_or_none(a.symbol) is None:
        _die_unknown_symbol(a.symbol); return
    row = E.add_trade(a.symbol.upper(), a.style, a.side, a.price_in, a.price_out,
                      a.qty, a.note, a.violation,
                      opened_at=getattr(a, "opened_at", None) or "")
    print(LINE)
    print("  已记录")
    print(THIN)
    print(f"  {row['time']}  {row['symbol']} {row['style']} "
          f"{'多' if row['side']=='long' else '空'} "
          f"{money(row['entry'])} → {money(row['exit'])} × {row['qty']}手")
    print(f"  盈亏 {money(row['pnl'])} 元" + ("   【违规】" if row["violation"] else ""))
    _d = row.get("_equity_delta")
    if _d is not None and abs(_d) > 1e-6:
        print(f"  账户权益 {money(row['_equity'] - _d)} → {money(row['_equity'])} 元"
              f"（已同步本笔盈亏）")
    if row["note"]:
        print(f"  备注 {row['note']}")
    print(LINE)
    cmd_status(argparse.Namespace(equity=None))


# ------------------------------------------------------------------ 补录
def _fill_ask(prompt, default=""):
    """交互式取值。管道/无终端时 input 会抛 EOFError，直接吞掉回落默认值。"""
    try:
        s = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        s = ""
    return s or default


def _fill_pick_open(fills, pos, base, code, want_side, qty):
    """为平仓流水找可配对的开仓：先看真实持仓，再看未配对的开仓流水。

    返回 dict(kind='pos'|'fill', entry, opened, qty, obj)
    ⚠ 优先用【真实持仓】：用户可能已经在系统里开过仓（open 命令），
      这时补平仓流水就该平掉它，而不是在流水账里另开一笔 phantom 配对。
    """
    cands = []
    for p in (pos or []):
        if p.get("symbol") != base or p.get("side") != want_side:
            continue
        pc = (p.get("contract") or "").strip()
        # 合约月份一致优先；持仓没写月份（老数据）也算候选
        cands.append((0 if (code and pc == code) else 1,
                      p.get("opened") or "", p))
    if cands:
        cands.sort(key=lambda x: (x[0], x[1], x[2].get("id", 0)))
        p = cands[0][2]
        # 这个持仓若是【本模块补录开仓时建的】，记住对应流水：
        # 平仓时要连它一起消账，否则台账里会永远挂着一条"待平仓"。
        src = None
        for f in (fills or []):
            if f.get("oc") == "open" and not f.get("used") \
                    and f.get("pos_id") == p.get("id"):
                src = f
                break
        return dict(kind="pos", entry=float(p["entry"]),
                    opened=p.get("opened") or "", qty=int(p.get("qty") or 0),
                    obj=p, src_fill=src)
    oc = []
    for f in (fills or []):
        if f.get("oc") != "open" or f.get("used"):
            continue
        if f.get("base") != base or f.get("side") != want_side:
            continue
        if code and (f.get("contract") or "").strip() and \
                f.get("contract") != code:
            continue
        oc.append(f)
    if oc:
        oc.sort(key=lambda f: (f.get("dt") or "", f.get("id", 0)))
        f = oc[0]
        return dict(kind="fill", entry=float(f["price"]),
                    opened=f.get("dt") or "", qty=int(f.get("qty") or 0), obj=f)
    return None


def _fill_list(data):
    fills = data.get("fills") or []
    print(LINE)
    print("  成交流水补录台账")
    print(THIN)
    if not fills:
        print("  暂无补录记录。")
        print(f"  用法：python ni.py fill NI2612 2026/10/09 23:15:49 买开 119130 1")
        print(LINE)
        return
    print(f"  {'#':>3} {'时间':<17} {'合约':<8} {'方向':<6} {'价格':>10} {'手':>3} {'配对':<6}")
    for f in fills[-30:]:
        oc = "开" if f.get("oc") == "open" else "平"
        bs = "买" if f.get("bs") == "buy" else "卖"
        st = "已配对" if f.get("used") else ("待平仓" if f.get("oc") == "open" else "—")
        print(f"  {f.get('id',0):>3} {f.get('dt',''):<17} {f.get('contract',''):<8} "
              f"{bs+oc:<6} {f.get('price',0):>10,.0f} {f.get('qty',0):>3} {st:<6}")
    pend = [f for f in fills if f.get("oc") == "open" and not f.get("used")]
    if pend:
        print(THIN)
        print(f"  ⚠ {len(pend)} 条开仓流水尚未配对平仓（会一直挂着）：")
        for f in pend[:8]:
            print(f"     #{f.get('id')} {f.get('contract')} {f.get('dt')} "
                  f"@ {f.get('price'):,.0f} × {f.get('qty')}")
    print(LINE)


def _fill_undo(data):
    fills = data.get("fills") or []
    if not fills:
        print(LINE)
        print("  没有可撤销的补录记录。")
        print(LINE)
        return
    f = fills[-1]
    print(LINE)
    print("  撤销最后一笔补录")
    print(THIN)
    print(f"  #{f.get('id')} {f.get('contract')} {f.get('dt')} "
          f"{'买' if f.get('bs')=='buy' else '卖'}{'开' if f.get('oc')=='open' else '平'} "
          f"@ {f.get('price'):,.0f} × {f.get('qty')}")
    if not getattr(_fill_undo, "_yes", False):
        s = _fill_ask("  确认撤销？会连带删除它生成的持仓/交易记录 (y/N)：", "n")
        if str(s).strip().lower() not in ("y", "yes", "是"):
            print("  已取消。")
            print(LINE)
            return
    # ⚠ 撤销顺序：先删【派生物】（持仓/交易），再删流水本身。
    #   反过来会让流水没了、持仓还在，变成一笔无来源的幽灵持仓。
    if f.get("oc") == "open":
        pid = f.get("pos_id")
        if pid:
            rows = E.load_positions()
            E.save_positions([r for r in rows if r.get("id") != pid])
            print(f"  已删除它创建的持仓 #{pid}")
    else:
        key = f.get("trade_key")
        rows = E.load_trades()
        keep = []
        drop = None
        for r in rows:
            if drop is None and key and (
                (r.get("contract") or r.get("symbol", "")) == key[0]
                and float(r.get("entry") or 0) == key[1]
                and float(r.get("exit") or 0) == key[2]
                and int(r.get("qty") or 0) == key[3]
                and round(float(r.get("pnl") or 0), 2) == key[4]):
                drop = r
                continue
            keep.append(r)
        if drop is not None:
            E.save_trades(keep)
            print(f"  已删除它生成的交易记录 净盈亏 {drop.get('pnl'):+,.2f}")
        # 还原被它配对的开仓流水/持仓（按撤销快照，不是靠猜）
        rev = f.get("revert") or {}
        if rev.get("pos"):
            rows = E.load_positions()
            rows = [r for r in rows if r.get("id") != rev["pos"].get("id")]
            rows.append(rev["pos"])
            rows.sort(key=lambda r: r.get("id", 0))
            E.save_positions(rows)
            print(f"  已还原持仓 #{rev['pos'].get('id')}")
        for rf in (rev.get("fills") or []):
            for x in fills:
                if x.get("id") == rf.get("id"):
                    x["used"] = rf.get("used", False)
                    x["qty"] = rf.get("qty", x.get("qty"))
                    x.pop("trade_key", None)
                    print(f"  已还原开仓流水 #{rf.get('id')}")
        if f.get("pair_kind") == "fill" and f.get("pair_id"):
            for x in fills:
                if x.get("id") == f.get("pair_id"):
                    x["used"] = False
                    x.pop("trade_key", None)
    fills.pop()
    data["fills"] = fills
    FB.save_fills(data)
    try:
        new, old = E.recalc_equity()
        print(f"  账户权益 {money(old)} → {money(new)} 元（已重算）")
    except Exception:
        pass
    print(THIN)
    print("  下一步：python ni.py fill --list 查看剩余流水")
    print(LINE)


def cmd_patch(a):
    """逐笔数据缺口补齐（手续费 / 开仓时间）。

    aibrief --do validate 长期「只报不修」，这两类缺口就一直挂着。
    本命令补齐字段，但【绝不动 pnl】——fee=0 的那些笔 pnl 里其实
    早就扣过手续费了，再减一次账本就凭空少钱。

    用法：
      python ni.py patch                       列出待补项
      python ni.py patch --id 23 --fee 6.6     补单笔手续费
      python ni.py patch --id 3 --opened "2026-07-15 09:00"
      python ni.py patch --fix-fee             批量补全部（建议值=同品种中位数）
    """
    rows = TP.load()
    if not rows:
        print(LINE)
        print("  无交易记录")
        print(LINE)
        return

    idx = getattr(a, "id", None)
    fee = getattr(a, "fee", None)
    opened = getattr(a, "opened", None)
    do_fix = bool(getattr(a, "fix_fee", False))
    dry = bool(getattr(a, "dry_run", False))
    yes = bool(getattr(a, "yes", False))

    issues = TP.scan(rows)
    n_fee = sum(1 for _, k, _ in issues if k == "fee")
    n_op = sum(1 for _, k, _ in issues if k == "opened")

    # 无动作参数 → 只列出（或进入交互式）
    if idx is None and fee is None and opened is None and not do_fix:
        print(LINE)
        print("  逐笔数据缺口")
        print(THIN)
        print(f"  共 {len(rows)} 笔，待补 {len(issues)} 处")
        if not issues:
            print("  ✓ 无缺口")
            print(LINE)
            return
        if n_fee:
            print(f"\n  ⚠ 手续费为 0  {n_fee} 笔 —— 成本类测算偏低")
            for i, k, d in issues:
                if k == "fee":
                    sug = TP.suggest_fee(rows, rows[i - 1].get("symbol", ""))
                    print(f"     #{i:<3} {d}   建议 {sug:g}")
        if n_op:
            print(f"\n  ⚠ 缺开仓时间  {n_op} 笔 —— 持仓时长被低估")
            for i, k, d in issues:
                if k == "opened":
                    print(f"     #{i:<3} {d}")
        print(THIN)
        print("  补齐：patch --id 23 --fee 6.6")
        print("        patch --id 3 --opened \"2026-07-15 09:00\"")
        print(f"        patch --fix-fee    （批量补 {n_fee} 笔，按建议值）")
        print(LINE)
        return

    # 批量补手续费
    if do_fix:
        done = TP.fix_all_fee(rows, dry=dry)
        if not done:
            print("  无待补项")
            return
        print(LINE)
        print(f"  批量补手续费{'（演练）' if dry else ''}")
        print(THIN)
        for i, f in done:
            print(f"    #{i:<3} fee 0 -> {f:g}   "
                  f"pnl 保持 {float(rows[i-1].get('pnl') or 0):+.2f}")
        print(THIN)
        if dry:
            print(f"  演练：{len(done)} 笔，未写盘")
            print(LINE)
            return
        if not yes:
            try:
                if not sys.stdin.isatty():
                    print("  非交互环境，请加 --yes 确认")
                    print(LINE)
                    return
                ans = input(f"  确认写入 {len(done)} 笔？(y/N) ").strip().lower()
            except Exception:
                ans = "n"
            if ans not in ("y", "yes"):
                print("  已取消")
                print(LINE)
                return
        try:
            E.backup("patch_fee")
        except Exception:
            pass
        TP.save(rows)
        _pnl = sum(float(t.get("pnl") or 0) for t in rows)
        print(f"  已写入 {len(done)} 笔。累计盈亏仍为 {_pnl:+.2f}（未改动）")
        print(LINE)
        return

    # 单笔补
    if idx is None:
        print("  请指定 --id")
        return
    if idx < 1 or idx > len(rows):
        print(f"  笔号越界（共 {len(rows)} 笔）")
        return

    msgs = []
    if fee is not None:
        ok, m = TP.apply_fee(rows, idx, fee)
        msgs.append(("✓ " if ok else "✕ ") + m)
    if opened is not None:
        ok, m = TP.apply_opened(rows, idx, opened)
        msgs.append(("✓ " if ok else "✕ ") + m)
    if not msgs:
        print("  请指定 --fee 或 --opened")
        return

    print(LINE)
    print(f"  补齐 #{idx}")
    print(THIN)
    for m in msgs:
        print("    " + m)
    if dry:
        print(THIN)
        print("  演练，未写盘")
        print(LINE)
        return
    try:
        E.backup("patch_fee")
    except Exception:
        pass
    TP.save(rows)
    left = TP.scan(rows)
    print(THIN)
    print(f"  已写入。剩余缺口 {len(left)} 处")
    print(LINE)


def cmd_fill(a):
    """成交流水补录：一条流水 = 一次开或一次平，自动配对成完整交易。

    用法（参数顺序：合约 日期 时间 方向 价格 手数）：
      python ni.py fill NI2612 2026/10/09 23:15:49 买开 119130 1
    参数不全则逐项询问（交互式）。
    """
    from datetime import datetime
    data = FB.load_fills()
    if getattr(a, "list", False):
        return _fill_list(data)
    if getattr(a, "undo", False):
        _fill_undo._yes = bool(getattr(a, "yes", False))
        return _fill_undo(data)

    got = FB.split_args(list(getattr(a, "args", None) or []))
    contract = (a.contract or got["contract"] or "").strip()
    date_s = (a.date or got["date"] or "").strip()
    time_s = (a.time or got["time"] or "").strip()
    dir_s = (a.dir or got["dir"] or "").strip()
    price = a.price if a.price is not None else got["price"]
    qty = a.qty if a.qty is not None else got["qty"]

    # 日期/时间是【可选项】：留空自动取当天 / 当前时刻。
    # 时间不能固定填 15:00 —— 上午补录时「今天 15:00」属于未来时间，
    # 会被下方校验拒绝。补历史成交（非今天）才默认 15:00 收盘。
    _auto_date, _auto_time, _auto_time_desc = False, False, ""
    if not date_s:
        date_s = datetime.now().strftime("%Y-%m-%d")
        _auto_date = True
    if not time_s:
        try:
            _d = FB.parse_date(date_s)
        except Exception:
            _d = None
        _is_today = (_d is not None and _d.date() == datetime.now().date())
        time_s = datetime.now().strftime("%H:%M:%S") if _is_today else "15:00:00"
        _auto_time = True
        _auto_time_desc = "此刻" if _is_today else "15:00 收盘"

    # ---- 缺什么问什么（日期/时间已自动补，不再进交互式询问）
    need_ask = (not contract) or (not dir_s) or (price is None)
    # ⚠ 非交互终端（Web 界面、定时任务、管道）绝不能进 input()：
    #   那会一直等到超时，表现为"命令卡死"。缺参数就直接报错给用法。
    if need_ask and not sys.stdin.isatty():
        print(LINE)
        print("  参数不全，且当前不是交互终端，无法逐项询问。")
        print("  用法：python ni.py fill 合约 日期 时间 方向 价格 手数")
        print("  示例：python ni.py fill NI2612 2026/10/09 23:15:49 买开 119130 1")
        print("  也可补全：--contract --date --time --dir --price --qty")
        print(LINE)
        return
    if need_ask:
        print(LINE)
        print("  成交流水补录（交互式）")
        print(THIN)
        _def_c = contract or FB.last_contract(data) or "NI2612"
        contract = _fill_ask(f"  合约 [{_def_c}]：", _def_c)
        if not date_s:
            date_s = _fill_ask(
                f"  日期 [{datetime.now().strftime('%Y/%m/%d')}]：",
                datetime.now().strftime("%Y/%m/%d"))
        if not time_s:
            time_s = _fill_ask("  时间 [15:00]（可写 23:15:49）：", "15:00")
        if not dir_s:
            dir_s = _fill_ask(f"  方向（{FB.OPEN_HINT}）：", "")
        if price is None:
            ps = _fill_ask("  成交价：", "")
            try:
                price = float(str(ps).replace(",", ""))
            except Exception:
                print("  价格无效。")
                print(LINE)
                return
        if qty is None:
            qs = _fill_ask("  手数 [1]：", "1")
            try:
                qty = int(float(qs))
            except Exception:
                qty = 1

    # ---- 校验
    contract = str(contract).strip().upper()
    base, code, cont = FB.norm_contract(contract)
    if not base or base not in U.ALL:
        print(LINE)
        print(f"  无法识别合约「{contract}」")
        print("  写法示例：NI2612 / ni2612 / 沪镍2612 / NI（连续合约）")
        print(LINE)
        return
    pr = FB.parse_dir(dir_s)
    if not pr:
        print(LINE)
        print(f"  无法识别方向「{dir_s}」")
        print(f"  可写：{FB.OPEN_HINT}")
        print(LINE)
        return
    bs, oc = pr
    dt = FB.build_dt(date_s, time_s)
    if dt is None:
        print(LINE)
        print(f"  日期/时间无法解析：「{date_s} {time_s}」")
        print("  示例：2026/10/09 23:15:49")
        print(LINE)
        return
    try:
        price = float(price)
        qty = int(qty or 1)
    except Exception:
        print(LINE)
        print("  价格或手数不是数字。")
        print(LINE)
        return
    if price <= 0 or qty <= 0:
        print(LINE)
        print("  价格与手数必须为正。")
        print(LINE)
        return
    if dt > datetime.now():
        print(LINE)
        print(f"  ⚠ 成交时间 {dt.strftime('%Y-%m-%d %H:%M:%S')} 在未来，已拒绝。")
        print("  补录的是已发生的成交，未来时间会污染当日开平与持仓时长统计。")
        print("  时间留空会自动取当前时刻；补录今天早些时候的成交请填当时的 HH:MM:SS。")
        print(LINE)
        return

    style = (a.style or "intraday")
    sp = E.spec(base, price)
    leg = E.fee_per_side(sp, price, qty)

    print(LINE)
    print("  成交流水补录")
    print(THIN)
    print(f"  合约 {code}{'（连续）' if cont else ''}   "
          f"{U.ALL[base]['name']}  {U.ALL[base]['mult']}{U.ALL[base]['unit']}/手")
    _auto_parts = []
    if _auto_date:
        _auto_parts.append("日期=当天")
    if _auto_time:
        _auto_parts.append("时间=" + _auto_time_desc)
    _auto_note = "（留空自动：" + "，".join(_auto_parts) + "）" if _auto_parts else ""
    print(f"  时间 {dt.strftime('%Y-%m-%d %H:%M:%S')}{_auto_note}")
    print(f"  方向 {'买' if bs=='buy' else '卖'}{'开' if oc=='open' else '平'}"
          f"   价格 {money(price)}   手数 {qty}")

    # ---------------------------------------------------------- 开仓
    if oc == "open":
        side = FB.side_of_open(bs)
        try:
            atr = E.real_atr(base, price, style) or 0
        except Exception:
            atr = 0
        if not atr or atr <= 0:
            atr = price * float(U.ALL[base].get("atr_pct", 0.01))
        stop = price - atr if side == "long" else price + atr
        tgt = price + 2 * atr if side == "long" else price - 2 * atr
        print(THIN)
        print(f"  单边手续费 {leg:,.2f} 元（{E.fee_mode(base)} 制）")
        print(f"  参考止损 {money(stop)}   参考目标 {money(tgt)}（1×/2× ATR {atr:,.0f}）")
        print(f"  将创建持仓：{'多' if side=='long' else '空'} {qty} 手 @ {money(price)}")
        ok = "y" if getattr(a, "yes", False) else \
            _fill_ask("  确认写入？(y/N)：", "n")
        if str(ok).strip().lower() not in ("y", "yes", "是"):
            print("  已取消，未写入。")
            print(LINE)
            return
        rows = E.load_positions()
        pid = (max([r.get("id", 0) for r in rows] or [0]) + 1)
        rows.append(dict(id=pid, contract=code,
                         opened=dt.strftime("%Y-%m-%d %H:%M"),
                         symbol=base, style=style, side=side,
                         entry=price, qty=qty,
                         stop=round(stop, 2), target=round(tgt, 2),
                         atr=round(atr, 2),
                         note=(a.note or "流水补录"), deadline="",
                         opened_price=price, stop0=round(stop, 2)))
        E.save_positions(rows)
        fills = data.get("fills") or []
        fid = FB.next_id(fills)
        fills.append(dict(id=fid, contract=code, base=base,
                          dt=dt.strftime("%Y-%m-%d %H:%M:%S"),
                          bs=bs, oc="open", side=side, price=price, qty=qty,
                          fee=round(leg, 2), used=False, pos_id=pid,
                          style=style, note=a.note or ""))
        data["fills"] = fills
        FB.save_fills(data)
        print(THIN)
        print(f"  ✓ 已补录开仓 #{fid}，持仓 #{pid} 已建立")
        print("  下一步：平仓时再补一条「卖平/买平」，系统自动配对记账")
        print(LINE)
        return

    # ---------------------------------------------------------- 平仓
    pos_side = FB.side_of_close(bs)
    m = _fill_pick_open(data.get("fills") or [], E.load_positions(),
                        base, code, pos_side, qty)
    if m is None:
        print(THIN)
        print(f"  ⚠ 找不到可配对的开仓（{'多' if pos_side=='long' else '空'}单 "
              f"{code}）")
        print("     先用 fill 补一条开仓流水，或用 log 直接记完整交易：")
        print(f"     python ni.py fill {code} {date_s} {time_s} "
              f"{'买开' if pos_side=='long' else '卖开'} <价> {qty}")
        print(LINE)
        return
    if m["qty"] != qty:
        if m["qty"] < qty:
            print(THIN)
            print(f"  ⚠ 对应开仓只有 {m['qty']} 手，而你补录 {qty} 手，已拒绝。")
            print("     请核对手数；部分平仓时手数应小于等于持仓。")
            print(LINE)
            return
        print(THIN)
        print(f"  ⚠ 开仓 {m['qty']} 手 > 本次平仓 {qty} 手 → 记为【部分平仓】，"
              f"持仓剩 {m['qty']-qty} 手")
    entry = m["entry"]
    open_dt = None
    for _f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            open_dt = datetime.strptime(m["opened"], _f)
            break
        except Exception:
            continue
    hold_h = round((dt - open_dt).total_seconds() / 3600.0, 2) if open_dt else None
    gross = E.pnl(sp, pos_side, entry, price, qty, fee=False)
    close_leg = E.fee_per_side(sp, price, qty)
    ct_mult = 1.0
    same_day = bool(open_dt and open_dt.date() == dt.date())
    if same_day:
        ct_mult = E.close_today_for(base)
    close_leg = close_leg * ct_mult
    open_leg = (m["obj"].get("fee") if m["kind"] == "fill"
                and m["obj"].get("fee") is not None
                else E.fee_per_side(sp, entry, qty))
    fee = float(open_leg) + float(close_leg)
    net = round(gross - fee, 2)
    print(THIN)
    print(f"  配对开仓 {m['opened']} @ {money(entry)}"
          f"（来源：{'真实持仓 #%s' % m['obj'].get('id') if m['kind']=='pos' else '流水 #%s' % m['obj'].get('id')}）")
    print(f"  持仓时长 {hold_h if hold_h is not None else '—'} 小时"
          + ("（当日开平，平仓段 ×%.2f）" % ct_mult if same_day and ct_mult != 1 else ""))
    print(f"  毛利 {gross:+,.2f}   手续费 {fee:,.2f}"
          f"（开 {float(open_leg):.2f} + 平 {float(close_leg):.2f}）   "
          f"净盈亏 {net:+,.2f}")
    ok = "y" if getattr(a, "yes", False) else _fill_ask("  确认写入？(y/N)：", "n")
    if str(ok).strip().lower() not in ("y", "yes", "是"):
        print("  已取消，未写入。")
        print(LINE)
        return

    t = E.add_trade(base, style, pos_side, entry, price, qty,
                    note=(a.note or "流水补录"),
                    opened_at=(open_dt.strftime("%Y-%m-%d %H:%M") if open_dt
                               else (m["opened"] or "")),
                    time=dt.strftime("%Y-%m-%d %H:%M"),
                    fee=fee, gross=gross, contract=code,
                    hold_hours=hold_h)
    # ------------------------------------------------- 配对来源消账 + 撤销快照
    # ⚠ 撤销快照必须在【改动前】拍：撤销要能把持仓和开仓流水一并还原，
    #   只删交易记录会留下"平了仓但开仓流水还挂着"的错账。
    fills = data.get("fills") or []
    left = int(m["qty"] or 0) - qty
    revert = dict(pos=None, fills=[])
    _tkey = [code, entry, price, qty, net]
    if m["kind"] == "pos":
        revert["pos"] = dict(m["obj"])
        rows = E.load_positions()
        out = []
        for r in rows:
            if r.get("id") == m["obj"].get("id"):
                if left > 0:
                    r = dict(r)
                    r["qty"] = left
                    out.append(r)
                # left<=0 → 整笔平完，直接不写回（等于删除）
            else:
                out.append(r)
        E.save_positions([r for r in out if int(r.get("qty") or 0) > 0])
    # 开仓流水若与本次配对同源（补录开仓时建的仓），一并置为已用/减仓
    src = m.get("src_fill")
    if src is not None:
        revert["fills"].append(dict(id=src.get("id"),
                                    used=src.get("used"), qty=src.get("qty")))
        if left <= 0:
            src["used"] = True
            src["trade_key"] = _tkey
        else:
            src["qty"] = left
    if m["kind"] == "fill":
        m["obj"]["used"] = True
        m["obj"]["trade_key"] = _tkey
    fid = FB.next_id(fills)
    fills.append(dict(id=fid, contract=code, base=base,
                      dt=dt.strftime("%Y-%m-%d %H:%M:%S"),
                      bs=bs, oc="close", side=pos_side, price=price, qty=qty,
                      fee=round(float(close_leg), 2), used=True,
                      pair_kind=m["kind"], pair_id=m["obj"].get("id"),
                      trade_key=_tkey, revert=revert,
                      style=style, note=a.note or ""))
    data["fills"] = fills
    FB.save_fills(data)
    print(THIN)
    print(f"  ✓ 已记账：{m['opened']} @ {money(entry)} → "
          f"{dt.strftime('%Y-%m-%d %H:%M')} @ {money(price)}  "
          f"{'多' if pos_side=='long' else '空'} {qty}手")
    print(f"  净盈亏 {net:+,.2f} 元（毛利 {gross:+,.2f} − 手续费 {fee:,.2f}）")
    _d = t.get("_equity_delta")
    if _d is not None and abs(_d) > 1e-6:
        print(f"  账户权益 {money(t['_equity'] - _d)} → {money(t['_equity'])} 元")
    print(THIN)
    print("  撤销：python ni.py fill --undo")
    print(LINE)


SESSION_EQ = None   # main() 启动时读到的权益，用于判断用户是否显式传了 --equity


def cmd_status(a):
    # 权益 = 基准 + 累计已实现盈亏。交易有增删（手工改 json、删错账）时
    # 校正一次，保证这里显示的就是当前真实权益，而不是上次记账时的残留值。
    _eq, _ = E.recalc_equity()
    # ⚠ --equity 的默认值是【进程启动时】读的，记账后就已经过期了。
    #   只有当用户显式传了（≠ 启动默认值）才尊重它，否则一律用校正后的
    #   真实权益 —— 否则会出现"刚亏了 214 元，熔断百分比还按旧权益算"。
    _ae = getattr(a, "equity", None)
    try:
        _explicit = _ae is not None and abs(float(_ae) - float(SESSION_EQ or 0)) > 1e-6
    except Exception:
        _explicit = False
    s = E.stats(_ae if _explicit else _eq)
    print(LINE)
    print(f"  账户状态   权益 {money(s['equity'])} 元   已记录 {s['n']} 笔")
    print(THIN)
    print(f"  当日盈亏   {money(s['day']):>10} 元  ({s['day']/s['equity']*100:+.2f}%)")
    print(f"  近7日盈亏  {money(s['week']):>10} 元  ({s['week']/s['equity']*100:+.2f}%)")
    print(f"  当月盈亏   {money(s['month']):>10} 元  ({s['month']/s['equity']*100:+.2f}%)")
    print(f"  连续亏损   {s['consec_loss']} 笔      违规 {s['violations']} 次")
    print(THIN)
    print("  熔断阈值")
    print(f"    连亏 ≥ {E.CIRCUIT['consec_loss']} 笔 | 当日 ≥ {E.CIRCUIT['day_loss']*100:.0f}% | "
          f"周 ≥ {E.CIRCUIT['week_dd']*100:.0f}% | 月 ≥ {E.CIRCUIT['month_dd']*100:.0f}% | "
          f"违规 ≥ {E.CIRCUIT['violations']} 次")
    print(THIN)
    if s["halted"]:
        print("  ⛔ 熔断触发，禁止开新仓")
        for b in s["breaches"]:
            print("    - " + b)
    else:
        print("  ✓ 未触发熔断，可正常交易")
    pos = E.load_positions()
    if pos:
        print(THIN)
        print(f"  当前持仓 {len(pos)} 笔（watch 查看详情）")
        for p in pos:
            print(f"    #{p['id']} {p['symbol']} {'多' if p['side']=='long' else '空'} "
                  f"{p['qty']}手 @ {money(p['entry'])}  止损 {money(p['stop'])}")
    if s["n"]:
        print(THIN)
        print("  最近 5 笔")
        for r in s["trades"][-5:]:
            v = " 违规" if r["violation"] else ""
            print(f"    {r['time']}  {r['symbol']:>2} {r['style']:<8} "
                  f"{money(r['entry'])}→{money(r['exit'])} ×{r['qty']}  "
                  f"{money(r['pnl']):>8} 元{v}")
    print(LINE)


# ------------------------------------------------------------------ review
def _wpad(s, n, align="left"):
    """按【显示宽度】填充 —— 中文在终端占 2 列，用 str.ljust 会错位。

    ⚠ 实测：`f"{'开仓时间':<16}"` 按字符数补空格，终端里中文实际占 2 列，
      于是表头比数据行短 4 列，整张表歪掉。这里按 east-asian width 计算。
    """
    import unicodedata
    t = str(s)
    w = sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
            for c in t)
    pad = " " * max(0, n - w)
    return (t + pad) if align == "left" else (pad + t)


def cmd_trades(a):
    """历史交易记录：逐笔明细 + 筛选 + 汇总。

    ⚠ 为什么要有这个命令：review 只给统计（胜率/回撤/盈亏比），
      拿不到「某一笔到底几点开、几点平、持仓多久、手续费多少」。
      而补录/补记场景最需要核对的就是单笔明细 —— 之前只能
      `python -c "import json;..."` 手翻 trades.json，还容易看漏字段缺失。
    """
    rows = E.load_trades()
    print(LINE)
    print("  历史交易记录")
    if not rows:
        print(THIN)
        print("  暂无交易记录。用 open/close、log 或 fill 记录后这里会有明细。")
        print(LINE)
        return
    total = len(rows)

    # ---------------- 筛选
    sel = list(rows)
    if a.symbol:
        _s = str(a.symbol).strip().upper()
        # ⚠ 支持 NI2612 这类具体合约：symbol 字段存的是品种 NI、
        #   contract 字段才是 NI2612。只比 symbol 会让合约过滤永远筛不出东西。
        sel = [r for r in sel
               if str(r.get("symbol", "")).upper() == _s
               or str(r.get("contract", "")).upper() == _s]
    if a.style:
        sel = [r for r in sel if r.get("style") == a.style]
    if a.side:
        sel = [r for r in sel if r.get("side") == a.side]
    if a.win and not a.loss:
        sel = [r for r in sel if float(r.get("pnl") or 0) > 0]
    if a.loss and not a.win:
        sel = [r for r in sel if float(r.get("pnl") or 0) < 0]
    if a.violation:
        sel = [r for r in sel if r.get("violation")]
    _f, _ = _norm_dt(a.from_)
    _t, _ = _norm_dt(a.to)
    # ⚠ 日期比较用字符串即可（'%Y-%m-%d HH:MM' 字典序 == 时间序），
    #   但必须处理 --to 只给日期的情况：'2026-10-22' < '2026-10-22 22:37'，
    #   直接比较会把当天全部排除。补一个 ' 23:59' 上界。
    # ⚠ 判据必须看【原始输入】含不含时间，不能看归一化结果的长度：
    #   归一化后的纯日期是 '2026-10-22 00:00'（16 字符），
    #   若按长度判「是不是只有日期」永远不成立，防护形同虚设 ——
    #   结果是 --to 2026-10-22 把当天整日全部漏掉。
    _raw_to = str(getattr(a, "to", None) or "").strip()
    _to_date_only = bool(_raw_to) and (":" not in _raw_to)
    if _f:
        sel = [r for r in sel if str(r.get("time", "")) >= _f]
    if _t:
        _tu = (_t[:10] + " 23:59") if _to_date_only else _t
        sel = [r for r in sel if str(r.get("time", "")) <= _tu]

    # ---------------- 排序
    def _key(r, k):
        if k == "pnl":
            return float(r.get("pnl") or 0)
        if k == "gross":
            return float(r.get("gross") or 0)
        if k == "hold":
            return float(r.get("hold_hours") or 0)
        return str(r.get("time", ""))
    sel.sort(key=lambda r: _key(r, a.sort), reverse=bool(a.desc))

    shown = sel
    _cut = 0
    _how = ""
    if a.top and a.top > 0:
        # --top：按当前排序方向取前 N（最赚/最亏/最久，取决于 --sort/--desc）
        shown = list(sel)[:a.top]
        _cut = max(0, len(sel) - len(shown))
        _how = "top"
    elif a.last and a.last > 0:
        # ⚠ --last 是「筛选后的时间最近 N 笔」：先按时间倒序取 N，
        #   再按当前排序重排，否则用户要"最近 5 笔"看到的会是最老的 5 笔。
        _tmp = sorted(sel, key=lambda r: str(r.get("time", "")), reverse=True)
        shown = sorted(_tmp[:a.last], key=lambda r: _key(r, a.sort),
                       reverse=bool(a.desc))
        _cut = max(0, len(sel) - len(shown))
        _how = "last"
        if a.sort != "time" or a.desc:
            # 用户同时给了排序和 --last，容易误解，主动说清楚取的是哪批
            print()
            print(f"  ⓘ --last 按【时间】取最近 {a.last} 笔后再排序；"
                  f"若要「全部里按本排序的前 {a.last} 笔」请改用 --top {a.last}")

    # ---------------- 筛选条件回显
    cond = []
    if a.symbol:
        cond.append(f"品种 {a.symbol.upper()}")
    if a.style:
        cond.append(f"风格 {a.style}")
    if a.side:
        cond.append("多" if a.side == "long" else "空")
    if a.win and not a.loss:
        cond.append("仅盈利")
    if a.loss and not a.win:
        cond.append("仅亏损")
    if a.violation:
        cond.append("仅违规")
    if _f:
        cond.append(f"自 {_f[:10]}")
    if _t:
        cond.append(f"至 {_t[:10]}")
    if a.last:
        cond.append(f"最近 {a.last} 笔")
    if a.top:
        cond.append(f"按{ {'pnl': '盈亏', 'gross': '毛利', 'hold': '时长'}.get(a.sort, '时间') }取前 {a.top} 笔"
                    + ("（倒序）" if a.desc else ""))
    print(THIN)
    print(f"  筛选：{' ｜ '.join(cond) if cond else '全部'}"
          f"        命中 {len(sel)} / 共 {total} 笔")

    if not sel:
        print()
        print("  无符合条件的记录。放宽筛选条件再试。")
        print(LINE)
        return
    if _cut:
        print(f"  （已折叠更早的 {_cut} 笔，去 --last 0 看全部）")

    # ---------------- 明细表
    print(THIN)
    _hd = ("  " + _wpad("#", 3, "right") + " " + _wpad("开仓时间", 16) + " "
           + _wpad("平仓时间", 16) + " " + _wpad("品种", 4) + " "
           + _wpad("合约", 7) + " " + _wpad("向", 2) + " "
           + _wpad("手", 2, "right") + " " + _wpad("进场", 9, "right") + " "
           + _wpad("出场", 9, "right") + " " + _wpad("毛利", 9, "right") + " "
           + _wpad("费", 6, "right") + " " + _wpad("净盈亏", 9, "right") + " "
           + _wpad("时长h", 7, "right") + "  备注")
    print(_hd)
    print("  " + "-" * 100)
    for i, r in enumerate(shown, 1):
        _op = r.get("opened_at") or ""
        _sd = "多" if r.get("side") == "long" else "空"
        _hh = r.get("hold_hours")
        _hhx = f"{float(_hh):.1f}" if isinstance(_hh, (int, float)) else "—"
        _gr = r.get("gross")
        _grx = money(_gr) if isinstance(_gr, (int, float)) else "—"
        _fe = r.get("fee")
        _fex = f"{float(_fe):,.1f}" if isinstance(_fe, (int, float)) else "—"
        _nt = str(r.get("note") or "")
        if r.get("violation"):
            _nt = ("【违规】" + _nt).strip()
        if len(_nt) > 22:
            _nt = _nt[:21] + "…"
        print("  " + _wpad(str(i), 3, "right") + " " + _wpad(_op, 16) + " "
              + _wpad(str(r.get('time', '')), 16) + " "
              + _wpad(str(r.get('symbol', '')), 4) + " "
              + _wpad(str(r.get('contract') or '—'), 7) + " "
              + _wpad(_sd, 2) + " "
              + _wpad(str(int(r.get('qty') or 0)), 2, "right") + " "
              + _wpad(money(r.get('entry') or 0), 9, "right") + " "
              + _wpad(money(r.get('exit') or 0), 9, "right") + " "
              + _wpad(_grx, 9, "right") + " "
              + _wpad(_fex, 6, "right") + " "
              + _wpad(money(r.get('pnl') or 0), 9, "right") + " "
              + _wpad(_hhx, 7, "right") + "  " + _nt)

    # ---------------- 小计
    _n = len(shown)
    _pnl = sum(float(r.get("pnl") or 0) for r in shown)
    _gross = sum(float(r.get("gross")) for r in shown
                 if isinstance(r.get("gross"), (int, float)))
    _fee = sum(float(r.get("fee")) for r in shown
               if isinstance(r.get("fee"), (int, float)))
    _w = sum(1 for r in shown if float(r.get("pnl") or 0) > 0)
    _l = sum(1 for r in shown if float(r.get("pnl") or 0) < 0)
    print(THIN)
    _ng = sum(1 for r in shown if isinstance(r.get("gross"), (int, float)))
    # ⚠ 毛利/手续费缺字段时小计只含部分笔，不标注会被当成"全部笔的合计"
    _gap = f"（仅含 {_ng}/{_n} 笔，其余缺字段）" if _ng != _n else ""
    print(f"  小计 {_n} 笔    胜 {_w} / 亏 {_l}"
          f"    毛利 {money(_gross)}  手续费 {_fee:,.1f}  净盈亏 {money(_pnl)} 元"
          + (f"\n  　{_gap}" if _gap else ""))
    if _n and _w:
        print(f"  胜率 {_w/_n*100:.1f}%    平均每笔 {money(_pnl/_n)} 元")

    # ---------------- 数据完整性提示（补录后最该看）
    _miss_h = [r for r in shown if not r.get("hold_hours")]
    _miss_f = [r for r in shown if not isinstance(r.get("fee"), (int, float))]
    _miss_g = [r for r in shown if not isinstance(r.get("gross"), (int, float))]
    _miss_o = [r for r in shown
               if not r.get("opened_at")
               or r.get("opened_at") == r.get("time")]
    if _miss_h or _miss_f or _miss_o or _miss_g:
        print(THIN)
        print("  ⚠ 明细缺口（会影响成本与持仓时长类统计）：")
        if _miss_o:
            print(f"     {len(_miss_o)} 笔缺开仓时间（或被填成平仓时间）→ "
                  f"持仓时长失真，用 patch --id N --opened 补")
        if _miss_f:
            print(f"     {len(_miss_f)} 笔缺手续费 → 成本测算偏低，"
                  f"用 patch --fix-fee 补")
        if _miss_g:
            print(f"     {len(_miss_g)} 笔缺毛利字段 → 上面毛利小计不含这些笔")
        if _miss_h:
            print(f"     {len(_miss_h)} 笔缺持仓时长 → 补上开仓时间后自动重算")

    # ---------------- CSV 导出
    if a.csv:
        try:
            import csv
            _cols = ["time", "opened_at", "symbol", "contract", "style", "side",
                     "qty", "entry", "exit", "gross", "fee", "pnl",
                     "hold_hours", "note", "violation"]
            with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=_cols, extrasaction="ignore")
                w.writeheader()
                for r in shown:
                    w.writerow({c: r.get(c, "") for c in _cols})
            print(THIN)
            print(f"  ✓ 已导出 {len(shown)} 笔 → {a.csv}")
        except Exception as e:
            print(THIN)
            print(f"  ⚠ CSV 导出失败：{e}")

    print(THIN)
    print("  提示：trades --last 10 看最近十笔；--win/--loss 分看盈亏；"
          "--csv 导出核对")
    print(LINE)


def cmd_review(a):
    r = analytics.review(a.equity)
    print(LINE)
    print("  交易复盘")
    if not r["n"]:
        print(THIN)
        print("  暂无交易记录。用 log 或 close 记录后这里会有统计。")
        print(LINE)
        return
    print(THIN)
    print(f"  交易笔数  {r['n']}   胜 {r['wins']} / 亏 {r['losses']}   胜率 {r['winrate']*100:.1f}%")
    print(f"  净利润    {money(r['net'])} 元  ({r['net']/a.equity*100:+.2f}%)   平均每笔 {money(r['expectancy'])} 元")
    print(f"  平均盈利  {money(r['avg_win'])} 元      平均亏损 {money(r['avg_loss'])} 元")
    pf = f"{r['pf']:.2f}" if r["pf"] != float("inf") else "∞"
    ar = f"{r['avg_r']:.2f}" if r["avg_r"] != float("inf") else "∞"
    print(f"  盈利因子  {pf}              实际盈亏比 {ar}")
    print(f"  最大单笔  盈 {money(r['best'])} / 亏 {money(r['worst'])} 元")
    print(f"  最大回撤  {money(r['max_dd'])} 元  ({r['max_dd_pct']*100:.2f}%)")
    # ⚠ 账户规模调过之后，历史交易的占比分母变了，回撤会【显示得更小】。
    #   不提示的话，用户会把"旧账户的真实回撤"误读成"新账户下很稳"。
    se = r.get("stale_equity")
    if se and se.get("n"):
        print(THIN)
        print(f"  ⚠ 口径提醒：其中 {se['n']} 笔交易发生在账户调整前"
              f"（{se['since']} 之前，当时权益 {money(se['prev'] or 0)} 元）")
        if se.get("prev_max_dd_pct") is not None:
            _p, _c = se["prev_max_dd_pct"], r["max_dd_pct"]
            if abs(_p - _c) < 5e-4:
                # ⚠ 旧账户权益与当前相同时，两个口径数值必然一样。
                #   此前无条件打印「按当时算是 -13.19% —— 不是上面显示的 13.19%」，
                #   两个数字完全相同，句子自相矛盾。
                print(f"    按当时账户重算仍是 {_p*100:.2f}%：当时权益与当前一致，"
                      f"口径无差异（本条仅作确认）")
            else:
                print(f"    按当时账户算，这批交易的最大回撤是 "
                      f"{_p*100:.2f}% —— 不是上面显示的 "
                      f"{_c*100:.2f}%")
                print("    账户变大不会让历史风险变小，只是分母变了；"
                      "纵向比较请用同一账户口径。")
    print(f"  最长连亏  {r['max_lose_streak']} 笔      最长连盈 {r['max_win_streak']} 笔")
    print(f"  违规次数  {r['violations']} 次")
    print(THIN)
    print("  按品种")
    for k, v in r["by_symbol"].items():
        w = sum(1 for x in v if x >= 0)
        print(f"    {k:<4} {len(v):>3} 笔  胜率 {w/len(v)*100:>5.1f}%   合计 {money(sum(v)):>9} 元")
    print("  按风格")
    for k, v in r["by_style"].items():
        w = sum(1 for x in v if x >= 0)
        print(f"    {k:<9} {len(v):>3} 笔  胜率 {w/len(v)*100:>5.1f}%   合计 {money(sum(v)):>9} 元")
    print(THIN)
    print("  诊断")
    tips = []
    if r["worst"] < -a.equity * 0.03:
        tips.append(f"最大单笔亏损 {money(r['worst'])} 元超过账户 3% → 存在未执行止损或跳空成交")
    if r["winrate"] and r["winrate"] < 0.4 and r["avg_r"] != float("inf") and r["avg_r"] < 2:
        tips.append("胜率 <40% 且盈亏比 <2 → 期望为负，需提高信号质量或盈亏比")
    if r["violations"]:
        tips.append(f"有 {r['violations']} 次违规记录（下移止损/摊平/锁仓）→ 这是最需修掉的亏损源")
    if r["max_lose_streak"] >= 4:
        tips.append(f"最长连亏 {r['max_lose_streak']} 笔 → 检查是否在连亏后放大了手数")
    if r["max_dd_pct"] > 0.10:
        tips.append(f"最大回撤 {r['max_dd_pct']*100:.1f}% 已超过月熔断线 → 手数应下调一档")
    if not tips:
        tips.append("未发现明显风控问题，保持执行")
    for t in tips:
        print("    - " + t)
    print(LINE)


# ------------------------------------------------------------------ backtest/stress
def cmd_backtest(a):
    # ⚠ 未知品种此前直接崩：analytics.backtest 走 E.spec() 抛 KeyError("未知品种")
    #   一路冒到顶层 → Traceback。与 levels / kelly / breakeven 同一类，统一校验。
    _sym = _resolve_symbol(a.symbol, "backtest")
    if _sym is None:
        _bad_symbol_hint(a.symbol, "backtest")
        return
    b = analytics.backtest(_sym, a.style, a.equity, n=a.n,
                           winrate=a.winrate, rr=a.rr)
    print(LINE)
    print(f"  蒙特卡洛回测  {U.ALL.get(b['symbol'],{}).get('name') or b['symbol']} {b['style']}  "
          f"{b['n']}笔 × 60条路径")
    print(THIN)
    print(f"  手数 {b['qty']}   单笔风险 {money(b['r_amt'])} 元   单笔盈利 {money(b['win_amt'])} 元")
    # ⚠ 蒙特卡洛可能按「1 手 / 风险 2,099 元」跑，而纪律线是 1,000 元 ——
    #   这个仓位在实盘里根本开不出来，下面的中位/悲观却像是可以拿到的收益。
    try:
        _lc = float((E.load_config() or {}).get("loss_cap") or 1000.0)
    except Exception:
        _lc = 1000.0
    if b["qty"] >= 1 and b["r_amt"] > _lc:
        print(f"  ⛔ 该仓位的单笔风险 {money(b['r_amt'])} 元已超纪律线 "
              f"{money(_lc)} 元 —— 实盘开不出这个仓位，"
              f"下列路径仅作『若无视纪律』的推演，不可当作可实现的收益")
    print(f"  假设胜率 {b['winrate']*100:.0f}%   盈亏比 {b['rr']:.2f}:1"
          f"   [{b.get('winrate_src','假设')} / {b.get('rr_src','假设')}]")
    print(THIN)
    print(f"  悲观(10分位)  {money(b['p10']):>10} 元  ({b['p10_pct']*100:+.1f}%)")
    print(f"  中位          {money(b['median']):>10} 元  ({b['median_pct']*100:+.1f}%)")
    print(f"  乐观(90分位)  {money(b['p90']):>10} 元  ({b['p90_pct']*100:+.1f}%)")
    print(THIN)
    print(f"  最大回撤(中位) {money(b['max_dd_median'])} 元   最差路径 {money(b['max_dd_worst'])} 元")
    print(f"  最长连亏(中位) {abs(b['worst_streak_median']):.0f} 笔")
    print(f"  账户失效概率   {b['ruin_prob']*100:.0f}%  （定义为权益跌破初始的 50%）")
    print(THIN)
    if b.get("winrate_src", "假设") == "假设":
        print("  ⚠ 胜率/盈亏比为【假设值】，非你的实测统计 —— 结果不可当收益预测。")
        print("    用 --winrate / --rr 传入真实值，或先积累 ≥10 笔交易记录。")
    else:
        print(f"  胜率/盈亏比取自 {b.get('winrate_src')}（你的真实交易统计）。")
    print("  用途：检验手数与连亏承受度，非收益预测。")
    print(LINE)


def cmd_stress(a):
    import slippage as SL
    sym = a.symbol.upper()
    _sp = _spec_or_none(sym)
    if _sp is None:
        _die_unknown_symbol(sym); return
    sp = _sp
    # 若有校准模型，用实测的滑点分布参数；否则用理论缺口模型
    p90r, worstr, cal = SL.calibrated_ratio(sym, "stop")
    atr, _, _ = market.get_atr(sym, style=a.style)   # ★ 按风格取真实周期 ATR
    if cal:
        st = E.STYLES[a.style]
        stop_w = atr * st["stop_mult"]
        m = sp["mult"]
        qty = a.qty or 1
        import random as _rnd
        _rnd.seed(7)
        losses = []
        for _ in range(20000):
            # 常态滑点 + 尾部跳空：尾部概率按校准的 worst/p90 比值放大
            base = abs(_rnd.gauss(0, stop_w * 0.25))
            if _rnd.random() < 0.10:          # 10% 的剧烈情形
                base += atr * worstr * _rnd.random()
            losses.append((stop_w + base) * m * qty)
        losses.sort()
        def q(p):
            return losses[int(len(losses) * p)]
        s = dict(symbol=sym, style=a.style, qty=qty, stop_w=stop_w,
                 planned=stop_w * m * qty, p50=q(0.50), p95=q(0.95), p99=q(0.99),
                 worst=losses[-1], equity=a.equity)
        s["p50_pct"] = s["p50"] / a.equity
        s["p95_pct"] = s["p95"] / a.equity
        s["p99_pct"] = s["p99"] / a.equity
        s["worst_pct"] = s["worst"] / a.equity
        src_note = f"已用校准模型（P90 {p90r*100:.2f}%×ATR，最坏 {worstr*100:.2f}%×ATR）"
    else:
        s = analytics.stress(sym, a.style, a.equity, qty=a.qty)
        src_note = "未校准，使用理论缺口模型"
    print(LINE)
    print(f"  单笔压力测试  {U.ALL.get(s['symbol'],{}).get('name') or s['symbol']} {s['style']} {s['qty']}手")
    print(f"  （把止损跳空成交的缺口随机化，检验手数是否过大）")
    print(THIN)
    print(f"  数据来源      {src_note}")
    print(THIN)
    print(f"  计划止损损失      {money(s['planned']):>9} 元  ({s['planned']/a.equity*100:.2f}%)")
    print(f"  实际中位数        {money(s['p50']):>9} 元  ({s['p50_pct']*100:.2f}%)")
    print(f"  95% 分位          {money(s['p95']):>9} 元  ({s['p95_pct']*100:.2f}%)   ← 风控应以此为准")
    print(f"  99% 分位          {money(s['p99']):>9} 元  ({s['p99_pct']*100:.2f}%)")
    print(f"  最坏（封板）      {money(s['worst']):>9} 元  ({s['worst_pct']*100:.2f}%)")
    print(THIN)
    if s["p95_pct"] > 0.03:
        if s["qty"] <= 1:
            print(f"  ⚠ 95% 分位 {s['p95_pct']*100:.2f}% 超过单笔风险 3% —— 但已是最少 1 手，无法再减")
            print("    → 三条出路：① 缩小止损宽度（会更容易被扫）② 换不锈钢/小名义品种 "
                  "③ 改用买入期权把亏损封顶（option 命令）")
        else:
            print(f"  ⚠ 95% 分位 {s['p95_pct']*100:.2f}% 超过单笔风险 3% → 手数过大，应减至 "
                  f"{max(1, int(s['qty'] * 0.03 / s['p95_pct']))} 手")
    else:
        print(f"  ✓ 95% 分位 {s['p95_pct']*100:.2f}% 在单笔风险 3% 以内，手数可接受")
    print(LINE)
    return


def _stress_legacy(a):
    s = analytics.stress(a.symbol.upper(), a.style, a.equity, qty=a.qty)
    print(LINE)
    print(f"  单笔压力测试  {U.ALL.get(s['symbol'],{}).get('name') or s['symbol']} {s['style']} {s['qty']}手")
    print(f"  （把止损跳空成交的缺口随机化，检验手数是否过大）")
    print(THIN)
    print(f"  计划止损损失      {money(s['planned']):>9} 元  ({s['planned']/a.equity*100:.2f}%)")
    print(f"  实际中位数        {money(s['p50']):>9} 元  ({s['p50_pct']*100:.2f}%)")
    print(f"  95% 分位          {money(s['p95']):>9} 元  ({s['p95_pct']*100:.2f}%)   ← 风控应以此为准")
    print(f"  99% 分位          {money(s['p99']):>9} 元  ({s['p99_pct']*100:.2f}%)")
    print(f"  最坏（封板）      {money(s['worst']):>9} 元  ({s['worst_pct']*100:.2f}%)")
    print(THIN)
    if s["p95_pct"] > 0.03:
        minq = 1
        if s["qty"] <= minq:
            print(f"  ⚠ 95% 分位 {s['p95_pct']*100:.2f}% 超过单笔风险 3% —— 但已是最少 1 手，"
                  f"无法再减")
            print("    → 三条出路：① 缩小止损宽度（会更容易被扫）② 换不锈钢/小名义品种 "
                  "③ 改用买入期权把亏损封顶（option 命令）")
        else:
            print(f"  ⚠ 95% 分位 {s['p95_pct']*100:.2f}% 超过单笔风险 3% → 手数过大，应减至 "
                  f"{max(1, int(s['qty'] * 0.03 / s['p95_pct']))} 手")
    else:
        print(f"  ✓ 95% 分位 {s['p95_pct']*100:.2f}% 在单笔风险 3% 以内，手数可接受")
    print(LINE)


# ------------------------------------------------------------------ option/compare
def cmd_option(a):
    _sym = _resolve_symbol(a.symbol, "option")
    if _sym is None:
        _bad_symbol_hint(a.symbol, "option")
        return
    o = analytics.option_plan(_sym, a.direction, a.equity,
                              opt_price=a.price, contracts=a.contracts)
    print(LINE)
    print(f"  买入期权替代方案  {U.ALL.get(o['symbol'],{}).get('name') or o['symbol']}  {a.contracts}手")
    print(THIN)
    print("  档位    单价(元/吨)  总权利金   占账户   最大亏损")
    for t in o["tiers"]:
        print(f"  {t['tier']:<6}  {t['unit']:>9,.0f}  {money(t['total']):>9}  "
              f"{t['pct']*100:>6.2f}%  {money(t['max_loss']):>9}")
    print(THIN)
    print(f"  对比：1手期货保证金 {money(o['fut_margin'])}，1个停板损失 {money(o['fut_limit_loss'])} 元")
    print(THIN)
    print("  期权买方：亏损封顶为权利金，不会被追保、不会穿仓")
    print("  代价：时间价值衰减、可能全额归零；流动性弱于期货")
    print(LINE)


def cmd_compare(a):
    pm = {}
    if a.live:
        for sym in E.SPECS:
            q = market.fetch_symbol(sym)
            if q and q.get("ok"):
                pm[sym] = q["last"]
    rows = analytics.compare(a.equity, pm)
    print(LINE)
    print(f"  品种对比（账户 {money(a.equity)} 元）  按 1个停板损失升序")
    print(THIN)
    # ⚠ 本命令曾长期吃 DEFAULT_PRICES 静态价（沪镍写死 124,000），与实时价
    #   差 7% 却无任何提示，保证金/名义/停板损失全部失真。这里显式标出价格
    #   来源与基准日，让"价格对不对"一眼可见，不再需要靠交叉比对发现。
    _src = [f"{r['symbol']} {r['px']:,.0f}（{r.get('px_src','未知')}）" for r in rows]
    if _src:
        print("  价格来源：" + "；".join(_src))
        print(THIN)
        # ⚠ 价格与日期曾来自两个不同的源：价格取 SPECS 静态价（沪镍 123,460），
        #   日期却取 last_bar_date（真实 2026-10-19）—— 等于给错价贴了对日期。
        #   现在 px_src 由 _resolve_px 同源返回，取不到就老实标"静态参考价"。
        _static = [r["symbol"] for r in rows
                   if str(r.get("px_src", "")).startswith("静态")]
        if _static:
            print(f"  ⚠ {len(_static)} 个品种用的是静态参考价（无本地日线），"
                  f"保证金/名义/停板损失会失真：{', '.join(_static[:8])}")
            print(THIN)
        # ⚠ 缓存价按分钟判新鲜后仍可能"滞后很久"（实测 12:26 的价用到 21:39）。
        #   滞后超过 4 小时，停板/保证金已被旧价带偏，必须提示可加 --live。
        import re as _re
        _stale = []
        for _r in rows:
            _mm = _re.search(r"滞后\s*(\d+)h", str(_r.get("px_src", "")))
            if _mm and int(_mm.group(1)) >= 4:
                _stale.append(_r["symbol"])
        if _stale:
            print(f"  ⚠ {len(_stale)} 个品种用的是【滞后 4 小时以上】的缓存价，"
                  f"保证金/停板损失会失真：{', '.join(_stale[:8])}"
                  f"（加 --live 可取联网实时价）")
            print(THIN)
    print("  品种          最新价    1手名义   名义/账户  1手保证金  占用   停板  停板损失  可分批")
    for r in rows:
        print(f"  {r['name']}({r['symbol']})  {r['px']:>9,.0f} {money(r['notional']):>9} "
              f"{r['notional_x']:>7.2f}x {money(r['margin']):>9} {r['margin_pct']*100:>5.1f}% "
              f"{r['limit']*100:>4.0f}% {r['limit_pct']*100:>7.1f}%  {r['divisible']}")
    print(THIN)
    # ⚠ 曾写死"沪镍 1 手已占账户 1.24 倍名义" —— 那是按 10 万账户算的
    #   （compare 命令里）。账户调到 100 万后实际只有 0.12 倍，
    #   硬编码会让用户误以为沪镍做不了。改为按当前权益实时计算。
    _ni = next((r for r in rows if r["symbol"] == "NI"), None)
    _eq = a.equity
    _ni_txt = (f"沪镍 1 手占账户 {_ni['notional_x']:.2f} 倍名义"
               if _ni and _ni["notional_x"] >= 1.0
               else (f"沪镍 1 手占账户 {_ni['notional_x']:.2f} 倍名义（可交易）"
                     if _ni else ""))
    print(f"  判读：停板损失 ≤5% 的品种对 {money(_eq)} 账户更友好"
          + (f"；{_ni_txt}" if _ni_txt else ""))
    print(LINE)


# ------------------------------------------------------------------ 多品种监控
def cmd_monitor(a):
    print(LINE)
    print("  全品种联动监控")
    print(THIN)
    syms = None
    if a.sectors:
        want = [x.strip() for x in a.sectors.split(",")]
        syms = [s for s, v in U.ALL.items() if v["sector"] in want]
    elif a.symbols:
        syms = [x.strip().upper() for x in a.symbols.split(",")]
    quotes = market.fetch_all(syms)
    if not quotes:
        print("  行情抓取失败，稍后重试")
        print(LINE)
        return
    for k, v in quotes.items():
        if v.get("ok"):
            market.cache_price(k, v["last"])
    an = market.analyze_sectors(quotes)
    print(f"  已抓取 {len(quotes)} 个品种")
    print(THIN)
    print("  板块")
    for sc in an["sectors"]:
        top = sc["detail"][0]
        # ⚠ 之前一律写"领涨"：金融板块 0涨1跌时显示"领涨 沪深300 -1.63%"，
        #   正数说成领涨、负数也说成领涨，读反了。
        _lead = "领涨" if top[1] > 0 else ("领跌" if top[1] < 0 else "最平")
        print(f"    {sc['name']:<7} 均 {sc['avg']:+.2f}%   {sc['up']}涨/{sc['dn']}跌   "
              f"{sc['strength']:<4}  {_lead} {U.ALL[top[0]]['name']} {top[1]:+.2f}%")
    if an["breadth"]:
        b = an["breadth"]
        # ⚠ 涨跌各按 ±0.05% 阈值判定，落在中间的算平盘；
        #   之前只显示"9涨/15跌"却说共25个，少掉的就是平盘，看着像统计错了。
        _flat = int(b.get("flat", 0))
        _flat_s = f" / {_flat} 平" if _flat else ""
        print(f"    全市场   {b['up']} 涨 / {b['down']} 跌{_flat_s}"
              f"   共 {b['total']} 个品种")
    print(THIN)
    if an["alerts"]:
        print("  ⚠ 联动预警")
        for al in an["alerts"]:
            print("    - " + al)
    else:
        print("  ✓ 未发现板块共振或普涨普跌")
    if a.detail:
        print(THIN)
        print("  品种明细")
        print(f"    {'品种':<8}{'板块':<7}{'最新价':>12}{'涨跌':>9}")
        for sym in sorted(quotes, key=lambda k: -an["chg"].get(k, 0)):
            v = U.ALL[sym]
            c = an["chg"].get(sym, 0)
            mark = "★" if sym == a.focus else " "
            print(f"    {mark}{v['name']:<7}{v['sector']:<7}{quotes[sym]['last']:>12,.2f}{c:>+8.2f}%")
    print(THIN)
    pr, adv = E.portfolio_advice(a.equity)
    print(f"  当前持仓 {pr['n']} 笔   总占用 {pr['margin_pct']*100:.1f}%   "
          f"等效净敞口 {pr['eff_x']:.2f}× 账户")
    for x in adv:
        print("    - " + x)
    print(LINE)


def cmd_portfolio(a):
    print(LINE)
    print("  组合层风险（已按相关性折算）")
    pr, adv = E.portfolio_advice(a.equity)
    if pr["n"] == 0:
        print(THIN)
        print("  当前无持仓")
        print(LINE)
        return
    print(THIN)
    print("  品种    方向  手数    名义价值    保证金占用   1个停板损失")
    for r in pr["rows"]:
        print(f"  {r['name']:<6} {'多' if r['side']=='long' else '空'}   {r['qty']:>2}  "
              f"{money(r['notional']):>11}  {money(r['margin']):>11}  {money(r['limit_loss']):>11}")
    print(THIN)
    print(f"  名义敞口合计   {money(pr['total_notional'])} 元  = 账户 {pr['notional_x']:.2f} 倍")
    print(f"  毛敞口         {money(pr['gross'])} 元  = 账户 {pr['gross_x']:.2f} 倍")
    print(f"  净敞口         {money(pr['net'])} 元")
    print(f"  等效净敞口     {money(pr['eff'])} 元  = 账户 {pr['eff_x']:.2f} 倍   "
          f"← 相关性折算后的真实风险")
    print(f"  总保证金占用   {money(pr['total_margin'])} 元  = 账户 {pr['margin_pct']*100:.1f}%")
    if pr["sector"]:
        print(THIN)
        print("  板块净敞口")
        for k, v in pr["sector"].items():
            print(f"    {k}  {money(v)} 元  = 账户 {abs(v)/a.equity:.2f} 倍")
    if pr.get("eff_normal_x") and pr.get("eff_stress_x"):
        print(THIN)
        print("  ★ 双情景等效敞口（相关性会不会在危机时跳升）")
        print(f"    常态情景      {pr['eff_normal_x']:.2f}× 账户")
        g = pr["stress_gain"] * 100
        arrow = f"+{g:.0f}%" if g >= 0 else f"{g:.0f}%"
        print(f"    压力情景      {pr['eff_stress_x']:.2f}× 账户   "
              f"（{arrow}）← 风控应按此设防")
        if pr["eff_stress_x"] > pr["eff_normal_x"] * 1.15:
            print("    ⚠ 跳升显著：平静期看到的分散效果，在动荡期会消失")
        elif g < -5:
            print("    ℹ 压力情景反而更低：组合内含负相关对冲（如股债），"
                  "历史动荡期对冲有效")
            print("      ⚠ 但这是历史统计，通胀冲击类危机中股债可能同跌，"
                  "不要把负相关当作保险")
    print(THIN)
    print("  相关性矩阵（当前持仓）")
    syms = [r["symbol"] for r in pr["rows"]]
    uniq = list(dict.fromkeys(syms))
    print("        " + "".join(f"{s:>8}" for s in uniq))
    for x in uniq:
        print(f"    {x:<4}" + "".join(f"{E.corr(x, y):>8.2f}" for y in uniq))
    if len(uniq) > 1:
        print("  （上=常态真实值）")
        print("        " + "".join(f"{s:>8}" for s in uniq))
        for x in uniq:
            print(f"    {x:<4}" + "".join(f"{E.corr(x, y, 'stress'):>8.2f}" for y in uniq))
        print("  （上=压力情景，市场整体最动荡 10% 的日子）")
    print(THIN)
    for x in adv:
        print("  - " + x)
    print(LINE)


def cmd_gap(a):
    import market
    print(LINE)
    print("  开盘跳空预警（LME 镍 vs 内盘昨结）")
    print(THIN)
    g = market.gap_watch()
    if not g:
        print("  未能获取 LME 或内盘数据")
        print(LINE)
        return
    print(f"  LME镍      {g['lme_last']:,.0f} 美元   "
          f"{('%.2f%%' % g['lme_pct']) if g['lme_pct'] is not None else '—'}")
    print(f"  沪镍昨结   {g['ni_prev_settle']:,.0f} 元/吨")
    print(f"  沪镍最新   {g['ni_last']:,.0f} 元/吨")
    print(f"  外盘时间   {g['time']}")
    print(THIN)
    if g["lme_pct"] is not None:
        est = g["lme_pct"]
        print("  情景：若内盘按外盘幅度开盘")
        for f in (0.5, 0.8, 1.0):
            for qty in (1, 2):
                loss = g["ni_prev_settle"] * est * f / 100 * qty
                print(f"    传导 {f*100:>3.0f}% → 开盘约 {est*f:+.2f}%  "
                      f"{qty}手盈亏 {money(abs(loss)):>8} 元 ({abs(loss)/a.equity*100:.1f}%)")
        print(THIN)
        if abs(est) >= 2:
            print(f"  ⚠ 外盘变动 {est:+.2f}% 较大 → 开盘跳空风险高，"
                  f"建议空仓或减至最低手数等开盘后确认方向")
        else:
            print(f"  ✓ 外盘变动 {est:+.2f}% 尚属温和")
    print(THIN)
    print("  说明：外盘与内盘并非 1:1 传导，仅供开盘前预估量级")
    print(LINE)


# ------------------------------------------------------------------ 输出类
def cmd_card(a):
    fmt = getattr(a, "format", "png")
    if fmt == "html":
        out = a.out or os.path.join(HERE, "操作卡片.html")
    else:
        out = a.out or os.path.join(HERE, "操作卡片.png")
    sym = a.symbol.upper()

    # ---- 支持具体合约：NI2612 / 沪镍2612 ----
    # ⚠ 原本 card 只认品种代码，传 NI2612 直接 sys.exit("未知品种")，
    #   而 plan/open/close 都支持。更隐蔽的问题：即使后来 build_plan
    #   做了归一化，也只会用【连续合约】的 ATR —— 丢掉流动性放宽
    #   （NI2612 实测 ×1.15，止损从 1,010 变 1,162），卡片上的止损价
    #   会偏窄 15%，照着下单会被滑点扫掉。
    #   这里复用与 plan 完全相同的合约 ATR 逻辑，保证两处口径一致。
    #   ⚠ 注意：具体合约与连续合约的日内 ATR 口径本就不同 ——
    #     连续合约有分钟线，精算得 601；具体合约只有日线，按 ÷√4 折算
    #     得 1010，再 ×1.15 流动性放宽 = 1162（实测相差约 93%）。
    #     卡片取后者：宁可用折算但属于本合约的波动，也不用主力精算值。
    if sym not in U.ALL:
        import contract as CT
        cd = CT.describe(sym, refresh=getattr(a, "refresh", False), style=a.style)
        if not cd.get("ok"):
            sys.exit(cd.get("msg") or f"无法识别 {sym}")
        if a.price is None:
            a.price = cd["last"]
        if a.atr is None:
            adj = CT.adjusted_atr(cd, a.style)
            if adj:
                a.atr = adj["adjusted"]
        liq = cd.get("liquidity") or {}
        print(LINE)
        print(f"  自定义合约  {cd['code']}  {cd.get('name')}  {cd.get('month')}")
        print(THIN)
        print(f"  现价 {money(cd['last'])}   到期 {cd.get('expiry')}"
              f"（距 {cd.get('days_left')} 天）")
        print(f"  流动性 {liq.get('level','未知')}  "
              f"止损放宽 ×{liq.get('mult',1.0):.2f}   {liq.get('note','')}")
        if a.atr:
            print(f"  ATR 已按流动性调整 → {a.atr:,.0f}")
        print(LINE)

    p = E.build_plan(sym, a.style, a.side, entry=a.price, atr=a.atr, equity=a.equity)
    if not p["ok"]:
        sys.exit(p["msg"])
    if fmt == "html":
        reports.render_card_html(p, out)
        print(f"  已生成操作卡片（HTML）：{out}")
        print("  用浏览器打开即可查看/打印 —— 不依赖 matplotlib 字体")
    else:
        reports.render_card(p, out)
        print(f"  已生成操作卡片：{out}")


def cmd_export(a):
    out = a.out or os.path.join(HERE, "交易日志.xlsx")
    reports.export_excel(out, a.equity)
    print(f"  已导出：{out}")


def cmd_dashboard(a):
    out = a.out or os.path.join(HERE, "仪表盘.html")
    reports.render_dashboard(out, a.equity)
    print(f"  已生成仪表盘：{out}")
    print("  用浏览器打开查看（含权益曲线、回测路径、实时行情、风险日历）")


# ------------------------------------------------------------------ wizard
def cmd_wizard(a):
    print(LINE)
    print("  下单向导（逐条确认，任意一项不通过则不得下单）")
    print(THIN)
    ans = []
    def ask(q, default=""):
        try:
            v = input(f"  {q}" + (f" [{default}]" if default else "") + "：").strip()
        except EOFError:
            v = ""
        return v or default

    sym = ask("品种 NI/SS", a.symbol).upper()
    style = ask("风格 intraday/swing", a.style)
    side = ask("方向 long/short", a.side)
    # ⚠ 与 plan 共用同一条 ATR / 入场价路径（见 _resolve_symbol_inputs 注释）
    _r = _resolve_symbol_inputs(sym, style, price=getattr(a, "price", None),
                                atr=getattr(a, "atr", None),
                                refresh=getattr(a, "refresh", False))
    if not _r["ok"]:
        print("  ⛔ " + _r["msg"])
        if _r.get("continuous"):
            print(f"     例：{_r['base']}2612")
        print(LINE)
        return
    for _ln in _r["lines"]:
        print(_ln)
    sym = _r["base"]
    cached = market.cached_price(sym)
    def_px = (_r["price"] or a.price
              or (cached["px"] if cached else E.SPECS.get(sym, E.SPECS["NI"])["px"]))
    px_s = ask("入场价", f"{def_px:,.0f}")
    try:
        px = float(px_s)
    except Exception:
        px = def_px

    p = E.build_plan(sym, style, side, entry=px, atr=_r["atr"], equity=a.equity)
    print(THIN)
    if not p["ok"]:
        print("  ⛔ " + p["msg"])
        print(LINE)
        return
    print(f"  系统算出的计划：{p['qty']} 手  止损 {money(p['stop'])}  目标 {money(p['target'])}")
    print(f"  单笔风险 {p['risk_pct']*100:.2f}%   占用 {p['margin_pct']*100:.1f}%")
    print(THIN)

    # ---- 自定义手数 ----------------------------------------------------
    # 默认给风险预算倒推值，可直接回车接受；也可手填。
    # ⚠ 超限不静默截断 —— 照实算，交给下面 10 项检查去拦
    #   （保证金>30% / 单笔风险>3% 会判 ✕ 并禁止下单）。
    cap_q = p["spec"].get("max_qty") or p["qty"]

    def _ask_qty(default_q):
        for _ in range(3):
            v = ask(f"手数（回车=风险预算倒推 {p['qty']} 手，硬上限 {cap_q} 手）", str(default_q))
            try:
                q = int(float(v))
            except Exception:
                print("  ⚠ 请输入整数手数（如 5）")
                continue
            if q < 1:
                print("  ⚠ 手数必须 ≥ 1")
                continue
            if q > cap_q:
                print(f"  ⚠ {q} 手超过硬上限 {cap_q} 手（保证金 ≤ 30% 且 名义 ≤ 2 倍账户）")
                if not ask("    仍按此手数继续？(y/n)", "n").lower().startswith("y"):
                    continue
            return q
        print(f"  ⚠ 输入无效次数过多，回退到风险预算倒推的 {p['qty']} 手")
        return p["qty"]

    qty_in = getattr(a, "qty", None)
    q = _ask_qty(int(qty_in) if qty_in else p["qty"])
    if q != p["qty"]:
        p2 = E.build_plan(sym, style, side, entry=px, atr=_r["atr"],
                          equity=a.equity, qty=q)
        if p2["ok"]:
            p = p2
        print(THIN)
        print(f"  已按自定义手数重算：{p['qty']} 手  单笔风险 {p['risk_pct']*100:.2f}%   "
              f"占用 {p['margin_pct']*100:.1f}%")
        if p["risk_pct"] > 0.03:
            print("  ⚠ 单笔风险已超 3% 预算")
        if p["margin_pct"] > 0.30:
            print("  ⚠ 保证金占用已超 30%")
        print(THIN)
    checks = [
        ("止损宽度 ≥ 1×ATR，且不是拍脑袋定的", True),
        ("止损位已写进订单（不是记在心里）", None),
        ("盈亏比 ≥ 2:1", p["rr"] >= 2),
        ("单笔风险 ≤ 3%", p["risk_pct"] <= 0.03),
        ("保证金占用 ≤ 30%", p["margin_pct"] <= 0.30),
        ("当前处于正确的交易时段", E.session_check()["intraday_ok"] or style != "intraday"),
        ("未来 3 天无休市/提保/到期", not E.calendar_alerts(3)),
        ("账户未熔断", not E.stats(a.equity)["halted"]),
        ("已知晓止损单跳空时可能不按触发价成交", None),
        ("已写下今日最大亏损上限并会执行", None),
    ]
    blocked = []
    print()
    for i, (txt, auto) in enumerate(checks, 1):
        if auto is True:
            r = "y"
            hint = ""
        elif auto is False:
            r = "n"
            hint = ""
        else:
            r = ask(f"{i}. {txt} (y/n)", "y").lower()
            hint = ""
        ok = r.startswith("y")
        print(f"  {'✓' if ok else '✕'} {txt}")
        if not ok:
            blocked.append(txt)
    print(THIN)
    if blocked:
        print("  ⛔ 以下项目未通过，禁止下单：")
        for b in blocked:
            print("    - " + b)
    else:
        print(f"  ✓ 全部通过，可按计划下单：{sym} {style} {side} {p['qty']}手 "
              f"@ {money(px)}，止损 {money(p['stop'])}")
        # 纪律闸门：向导的自检清单不含风格/频率/亏损上限判据，需补
        _gw = {"blocked": False, "blocks": [], "warns": []}
        try:
            import engine as _E2
            _gw = DC.pretrade_gate(sym, style, side, _E2.load_config().get("equity", 0)
                                   or a.equity, plan=p)
        except Exception:
            pass
        if _gw["blocks"] or _gw["warns"]:
            print(THIN)
            print("  纪律闸门")
            for _ic, _tx in _gw["blocks"]:
                print(f"    {_ic} {_tx}")
            for _ic, _tx in _gw["warns"]:
                print(f"    {_ic} {_tx}")
        if _gw["blocked"]:
            print(THIN)
            print("  ⛔ 纪律闸门拦截，未开仓。"
                  "确需执行请改用 open --force（记为违规）")
        elif ask("是否登记为持仓？(y/n)", "n").lower().startswith("y"):
            row = E.open_position(sym, style, side, px, p["qty"], p["stop"], p["target"],
                                  atr=p["atr"], note="向导登记")
            print(f"  已开仓 #{row['id']}，用 watch 监控")
    print(LINE)


# ------------------------------------------------------------------ calendar/config/data
def cmd_calendar(a):
    """风险日历：休市 / 提保 / 无夜盘 / 节后跳空"""
    import json as _j, os as _o, datetime as _dt
    days = getattr(a, "days", 60) or 60
    act = getattr(a, "do", None) or "show"
    net = bool(getattr(a, "net", False))

    if act == "refresh":
        print(LINE)
        print("  重建休市日历" + ("（含联网）" if net else "（本地）"))
        print(THIN)
        ok, msg = _refresh_calendar(days=days, net=net)
        print(f"  {'✓' if ok else '✕'} {msg}")
        if ok:
            _p = _o.path.join(E.DATA_DIR, "calendar.json")
            try:
                with open(_p, encoding="utf-8") as f:
                    d = _j.load(f)
                print(f"  来源      {' / '.join(d.get('source') or []) or '-'}")
                print(f"  覆盖      未来 {d.get('range_days', days)} 天")
            except Exception:
                pass
        print(LINE)
        return

    E.reload_calendar()
    t = E.now().date()
    print(LINE)
    print(f"  风险日历 · 未来 {days} 天")
    print(THIN)

    # 新鲜度 / 来源
    _p = _o.path.join(E.DATA_DIR, "calendar.json")
    src_txt, age_txt = "-", "-"
    try:
        with open(_p, encoding="utf-8") as f:
            d = _j.load(f)
        src_txt = " / ".join(d.get("source") or []) or "内置"
        up = (d.get("updated") or "")[:10]
        if up:
            age = (t - _dt.datetime.strptime(up, "%Y-%m-%d").date()).days
            age_txt = f"{up}（{age} 天前）"
    except Exception:
        src_txt = "内置静态表（未重建）"
    print(f"  数据来源  {src_txt}")
    print(f"  更新于    {age_txt}")
    # 数据源健康度：chinesecalendar 是主力源，缺了就只能靠内置表
    try:
        import chinese_calendar as _cc
        _mx = max(_cc.constants.holidays.keys()).year
        print(f"  本地库    chinesecalendar 已装，覆盖至 {_mx} 年")
    except Exception:
        print("  本地库    ⚠ chinesecalendar 未装，仅用内置表"
              "（pip install chinesecalendar 可覆盖更多年份）")
    _miss = []
    try:
        with open(_p, encoding="utf-8") as f:
            _miss = _j.load(f).get("missing_years") or []
    except Exception:
        pass
    if _miss:
        _ys = "/".join(str(y) for y in _miss)
        print(f"  ⚠ 数据不足 {_ys} 年节假日未取到（国务院安排通常前一年 11 月公布）")
        print(f"             先用 cache --do add-cal 手工补，或装/升级 chinesecalendar")
    print(THIN)

    def _dd(x):
        return _dt.datetime.strptime(x, "%Y-%m-%d").date()

    # ① 休市日
    closed = [(d, txt) for d, txt in E.CALENDAR
              if 0 <= (_dd(d) - t).days <= days]
    print(f"  【休市日】{len(closed)} 天")
    if closed:
        for d, txt in closed:
            delta = (_dd(d) - t).days
            flag = "★今天" if delta == 0 else f"{delta}天后"
            # 归并连休
            print(f"    {d}  {flag:>6}  {txt}")
    else:
        print("    未来 %d 天内无休市日" % days)

    # ② 期货特有事件（开市日的风险）
    KIND_ICON = {"margin": "提保", "nonight": "无夜盘",
                 "gap": "跳空", "manual": "人工"}
    extra = [(d, k, txt) for d, k, txt in E.CAL_EXTRA
             if 0 <= (_dd(d) - t).days <= days]
    print(THIN)
    print(f"  【交易日风险事件】{len(extra)} 条")
    if extra:
        for d, k, txt in extra:
            delta = (_dd(d) - t).days
            flag = "★今天" if delta == 0 else f"{delta}天后"
            print(f"    {d}  {flag:>6}  [{KIND_ICON.get(k, k):<4}] {txt}")
    else:
        print("    无（当前不含长假/到期日）")

    print(THIN)
    print("  重建：calendar --do refresh        （本地，chinesecalendar）")
    print("        calendar --do refresh --net  （联网补最新节假日）")
    print("  人工：cache --do add-cal --date 2027-01-01 --desc 元旦休市")
    print(THIN)
    print("  另需自行跟踪：美联储议息、非农、LME 库存周报、印尼镍矿政策")
    print(LINE)


def cmd_config(a):
    if (a.equity is None and a.fee is None and not a.circuit
            and a.trend is None and a.loss_cap is None
            and getattr(a, "open_hour", None) is None
            and getattr(a, "open_hour_night", None) is None
            and getattr(a, "close_today", None) is None
            and getattr(a, "auto_cache", None) is None):
        cfg = E.load_config()
        print(LINE)
        print("  当前配置")
        print(THIN)
        print(f"  账户权益   {money(cfg['equity'])} 元")
        print(f"  手续费率   {cfg['fee_rate']*10000:.1f}‱ (万分之)")
        print("  熔断阈值")
        for k, v in cfg["circuit"].items():
            print(f"    {k:<12} {v}")
        print(THIN)
        _ov = cfg.get("trend_override") or "auto"
        print(f"  trend 门禁  {_ov}"
              + ("（按数据自动判定）" if _ov == "auto" else ""))
        print(f"  单笔亏损硬上限 {money(cfg.get('loss_cap') or 1000)} 元")
        print(f"  月度笔数上限 {cfg.get('freq_cap_month') or 12} 笔")
        _oh = (cfg.get("open_hour_rule") or "block_all").lower()
        _oh = {"block_all": "all", "block_long": "long"}.get(_oh, _oh)
        print(f"  开盘一小时   {_oh}"
              + ("  （多空都拦）" if _oh == "all"
                 else ("  （只禁做多）" if _oh == "long" else "  （已关闭）")))
        print(f"    夜盘开盘是否同拦："
              f"{'是' if cfg.get('open_hour_night') else '否'}")
        _ct = cfg.get("close_today_by_sym") or {}
        print(f"  平今倍数校准 "
              + ("（未设置，全部按内置表/1.0 计）" if not _ct
                 else ""))
        for k, v in sorted(_ct.items()):
            print(f"    {k:<12} ×{v:g}")
        _ac = "on" if cfg.get("auto_cache", True) else "off"
        print(f"  缓存自动保鲜 {_ac}"
              + ("（陈旧时自动按本地日线重建）" if _ac == "on"
                 else "（关闭，仅手动 cache --do refresh）"))
        print(THIN)
        print("  用法：config --equity 120000   |   config --circuit day_loss=0.02")
        print("       config --trend off       |   config --loss-cap 800")
        print("       config --close-today NI 15   （按期货公司实际标准校准）")
        print(LINE)
        return
    if getattr(a, "auto_cache", None) is not None:
        _p = os.path.join(HERE, "data", "config.json")
        import json as _acj
        try:
            with open(_p, "r", encoding="utf-8") as _f:
                cfg = _acj.load(_f)
        except Exception:
            cfg = {}
        cfg["auto_cache"] = (a.auto_cache == "on")
        with open(_p, "w", encoding="utf-8") as _f:
            _acj.dump(cfg, _f, ensure_ascii=False, indent=2)
        print(LINE)
        print(f"  缓存自动保鲜  {'已开启' if cfg['auto_cache'] else '已关闭'}")
        print("  " + ("陈旧缓存会在被调用时自动重建（相关性约 1 秒）"
                      if cfg["auto_cache"] else
                      "仅手动刷新：python ni.py cache --do refresh"))
        print(LINE)
        return
    # 平今费率校准：写 config.json 的 close_today_by_sym
    if getattr(a, "close_today", None) is not None:
        _sym, _mult = a.close_today
        try:
            _mult = float(_mult)
        except Exception:
            print(LINE)
            print(f"  ✕ 倍数必须是数字，收到：{_mult}")
            print(LINE)
            return
        import json as _ctj
        _p = os.path.join(HERE, "data", "config.json")
        try:
            with open(_p, "r", encoding="utf-8") as _f:
                _c = _ctj.load(_f)
        except Exception:
            _c = {}
        _c.setdefault("close_today_by_sym", {})[str(_sym).upper()] = _mult
        with open(_p, "w", encoding="utf-8") as _f:
            _ctj.dump(_c, _f, ensure_ascii=False, indent=2)
        print(LINE)
        print("  平今手续费倍数已保存")
        print(THIN)
        print(f"  {str(_sym).upper()} 平今 ×{_mult:g}"
              + ("（不加收）" if _mult == 1 else ""))
        try:
            _sp = E.build_spec(str(_sym).upper(), px=100.0)
            print(f"  生效校验：该品种 build_spec 读到的平今倍数 = "
                  f"×{_sp['close_today']:g}")
        except Exception:
            pass
        print(f"  → 重看影响：python ni.py cost-sens --symbol {str(_sym).upper()}")
        print(LINE)
        return
    # 纪律层开关：直接写 config.json（E.save_config 不带这些字段）
    if (a.trend is not None or a.loss_cap is not None
            or getattr(a, "open_hour", None) is not None
            or getattr(a, "open_hour_night", None) is not None):
        import json as _cj
        _p = os.path.join(HERE, "data", "config.json")
        try:
            with open(_p, "r", encoding="utf-8") as _f:
                _c = _cj.load(_f)
        except Exception:
            _c = {}
        if a.trend is not None:
            _c["trend_override"] = a.trend
        if a.loss_cap is not None:
            _c["loss_cap"] = float(a.loss_cap)
        if getattr(a, "open_hour", None) is not None:
            _c["open_hour_rule"] = {
                "all": "block_all", "long": "block_long",
                "off": "off"}.get(a.open_hour, "block_all")
        if getattr(a, "open_hour_night", None) is not None:
            _c["open_hour_night"] = (a.open_hour_night == "on")
        with open(_p, "w", encoding="utf-8") as _f:
            _cj.dump(_c, _f, ensure_ascii=False, indent=2)
        print(LINE)
        print("  纪律层配置已保存")
        print(THIN)
        if a.trend is not None:
            try:
                _g = DC.trend_gate(E.load_config(), E.load_trades())
                print(f"  trend 门禁 → {a.trend}   当前实际状态："
                      f"{'开放' if _g['enabled'] is True else ('禁用' if _g['enabled'] is False else '限额')}")
                print(f"  {_g.get('reason')}")
            except Exception:
                print(f"  trend 门禁 → {a.trend}")
        if a.loss_cap is not None:
            print(f"  单笔亏损硬上限 → {money(a.loss_cap)} 元（watch 会强制提示）")
        if getattr(a, "open_hour", None) is not None:
            _d = {"all": "多空都拦", "long": "只禁做多", "off": "关闭"}
            print(f"  开盘一小时 → {a.open_hour}（{_d[a.open_hour]}）"
                  f"  生效窗口 09:00-10:00，周一至周五")
        if getattr(a, "open_hour_night", None) is not None:
            print(f"  夜盘开盘同拦 → {a.open_hour_night}"
                  f"（21:00-22:00）")
        print(LINE)
        return
    circuit = {}
    for kv in a.circuit or []:
        if "=" in kv:
            k, v = kv.split("=", 1)
            circuit[k.strip()] = float(v)
    # ⚠ 走 set_equity 而不是 save_config：前者会把 equity 反推成
    #   "基准 + 累计盈亏"，这样以后每笔平仓权益能自动滚动；
    #   后者只写死一个静态值，平完仓权益纹丝不动（就是那个对不上的 bug）。
    if a.equity is not None:
        E.set_equity(a.equity)
    cfg = E.save_config(equity=None, fee_rate=a.fee, circuit=circuit)
    print(LINE)
    print("  配置已保存到 data/config.json")
    print(THIN)
    print(f"  账户权益 {money(cfg['equity'])} 元   手续费率 {cfg['fee_rate']*10000:.1f}‱")
    if a.equity is not None:
        print(f"  已按累计盈亏反推基准，后续平仓会自动滚动权益")
    print(LINE)


def _compound_rows(ic, flows, trades, rate, years, start_year, cur_year,
                   cur_actual=None, flow_end=False):
    """逐年复利轨迹。

    ⚠ 口径（与用户约定一致，不是拍脑袋）：
      默认【追加并入期初本金、参与当年计息】
        第 N 年目标 = (该年年初本金 + 当年追加 − 当年出金) ×(1+rate)
      即 2026 本金 28000 → 2026 年末 28000×1.1 = 30800；
      2027 追加 10000 → 2027 期初本金 30800+10000 = 40800，
      2027 年末目标 40800×1.1 = 44880。
      追加的钱既然进了本金，就该产生收益 —— 故参与当年计息。

      --flow-end 切回保守口径【追加年末并入、当年不计息】
        第 N 年目标 = 年初本金 ×(1+rate) + 当年追加
      适用于追加发生在年末、当年确实没有时间产生收益的情况。

    ⚠ 实际值怎么来的：不假设、不预测，只用已记账数据反推
        实际年末 = 初始入金 + 截至该年的净出入金 + 截至该年的累计已实现盈亏
      没有交易记录的年份 actual 为 None（显示"—"），绝不用目标值冒充实际。
    """
    pnl_y, flow_y = {}, {}
    for r in trades:
        t = str(r.get("time", "") or "")
        if len(t) >= 4 and t[:4].isdigit():
            pnl_y[int(t[:4])] = pnl_y.get(int(t[:4]), 0.0) + float(r.get("pnl", 0) or 0)
    for f in flows:
        d = str(f.get("date", "") or "")
        if len(d) >= 4 and d[:4].isdigit():
            y = int(d[:4])
            amt = float(f.get("amount", 0) or 0)
            if f.get("action") == "withdraw":
                amt = -amt
            flow_y[y] = flow_y.get(y, 0.0) + amt

    first_year = min(pnl_y) if pnl_y else None
    rows, tgt_prev, act_prev = [], float(ic), float(ic)
    cum_pnl, cum_flow = 0.0, 0.0
    for i in range(years):
        y = start_year + i
        net_add = round(flow_y.get(y, 0.0), 2)
        if flow_end:
            # 保守：追加年末并入、当年不计息
            base = round(tgt_prev, 2)
            target_profit = round(base * rate, 2)
            target_end = round(base * (1.0 + rate) + net_add, 2)
        else:
            # 默认：追加并入期初本金、参与当年计息
            base = round(tgt_prev + net_add, 2)
            target_end = round(base * (1.0 + rate), 2)
            target_profit = round(target_end - tgt_prev - net_add, 2)
        cum_pnl += pnl_y.get(y, 0.0)
        cum_flow += net_add
        actual_end, actual_profit, attain, status = None, None, None, "未开始"
        if first_year is not None and y >= first_year and y <= cur_year:
            actual_end = round(float(ic) + cum_flow + cum_pnl, 2)
            # 当年用券商口径权益（含对账缺口），历史年份只能用记账值
            if y == cur_year and cur_actual is not None:
                actual_end = round(float(cur_actual), 2)
            actual_profit = round(actual_end - act_prev - net_add, 2)
            if target_profit > 0:
                attain = actual_profit / target_profit
                status = ("超预期" if attain >= 1.5 else
                          ("达标" if attain >= 1.0 else "未达标"))
        rows.append(dict(year=y, cap_start=base, net_add=net_add,
                         target_profit=target_profit, target_end=target_end,
                         actual_end=actual_end, actual_profit=actual_profit,
                         attain=attain, status=status))
        tgt_prev = target_end
        if actual_end is not None:
            act_prev = actual_end
    return rows


def cmd_compound(a):
    """长期复利目标：未来 N 年年化 r，逐年目标 / 实际 / 达标 / 未达标 / 超预期。"""
    import datetime as _dt
    s = E.capital_summary()
    ic = float(s["initial_capital"])
    flows = s["flows"] or []
    trades = E.load_trades()
    cfg = E.load_config()
    rate = float(a.rate if a.rate is not None else cfg.get("compound_rate", 0.10))
    years = int(a.years if a.years is not None else cfg.get("compound_years", 40))
    if rate <= 0 or rate > 1:
        print("  ⚠ 年化需在 0~100% 之间")
        return
    years = max(1, min(years, 60))

    if a.save:
        cfg["compound_rate"] = rate
        cfg["compound_years"] = years
        E._write_config(cfg)
        print(f"  已保存默认：年化 {rate*100:.1f}% / {years} 年")

    # 起始年：初始入金日期 > 最早一笔交易 > 今年
    sy = None
    for src in (cfg.get("initial_capital_date"),):
        if src and str(src)[:4].isdigit():
            sy = int(str(src)[:4])
    if sy is None and trades:
        ts = [str(r.get("time", ""))[:4] for r in trades if str(r.get("time", ""))[:4].isdigit()]
        if ts:
            sy = int(min(ts))
    if sy is None:
        sy = _dt.date.today().year
    cur_year = _dt.date.today().year

    rows = _compound_rows(ic, flows, trades, rate, years, sy, cur_year,
                          cur_actual=float(s['equity']),
                          flow_end=bool(getattr(a, "flow_end", False)))
    cur = next((r for r in rows if r["year"] == cur_year), None)

    print(LINE)
    print(f"  长期复利目标   年化 {rate*100:.1f}%   {years} 年（{sy} → {sy+years-1}）")
    print(THIN)
    print(f"  起始本金       {ic:>14,.2f} 元   初始入金")
    print(f"  当前账户       {float(s['equity']):>14,.2f} 元   券商口径")
    if flows:
        print(f"  出入金         {len(flows)} 笔，净 {float(s['net_flow']):+,.2f} 元")
    else:
        print("  出入金         无（如需追加本金：cash --do deposit --amount 10000 --date 2027-06-01）")
    if getattr(a, "flow_end", False):
        print("  口径           年末目标 = 年初本金 ×(1+年化) + 当年追加 − 当年出金")
        print("  ⚠ 追加本金【年末并入、当年不计息】：追加那年不背收益目标")
    else:
        print("  口径           年末目标 = (年初本金 + 当年追加 − 当年出金) ×(1+年化)")
        print("  ⚠ 追加本金【并入期初、参与当年计息】：钱进了本金就该产生收益")
        print("    想让追加那年不背收益目标，加 --flow-end")
    if getattr(a, "chart", False):
        # 结构化图表：目标线 vs 实际线（界面美化视图渲染为真折线图）
        import charts
        charts.emit(charts.line(
            "复利目标 vs 实际",
            [str(r["year"]) for r in rows],
            [{"name": "目标权益",
              "values": [r["target_end"] for r in rows]},
             {"name": "实际权益",
              "values": [r["actual_end"] for r in rows]}],
            unit="元",
            baseline={"value": ic, "label": "起始本金"},
            meta=[["年化", "%.1f%%" % (rate * 100)],
                  ["起始本金", "%s 元" % format(ic, ",.0f")],
                  ["当前账户", "%s 元" % format(float(s["equity"]), ",.0f")],
                  ["达标", "%d / %d 年" % (
                      len([r for r in rows
                           if (r["attain"] or 0) >= 1]), len(rows))]],
        ))
    if getattr(a, "table", False):
        # 结构化输出：供界面渲染为真表格（命令行不带此参数时走下面的纯文本）
        import json as _json
        payload = dict(
            title="长期复利目标",
            rate=rate, years=years, start_year=sy, cur_year=cur_year,
            initial=ic, equity=float(s["equity"]),
            net_flow=float(s["net_flow"]), n_flow=len(flows),
            flow_end=bool(getattr(a, "flow_end", False)),
            columns=["年份", "期初本金", "追加", "目标权益", "实际权益",
                     "达标率", "状态"],
            rows=[dict(year=r["year"], cap_start=r["cap_start"],
                       net_add=r["net_add"], target_end=r["target_end"],
                       actual_end=r["actual_end"], attain=r["attain"],
                       status=r["status"]) for r in rows],
        )
        print("<!--NITABLE:" + _json.dumps(payload, ensure_ascii=False) + "-->")
    else:
        print(THIN)
        print(f"  {'年份':<6}{'期初本金':>12}{'追加':>10}{'目标权益':>13}"
              f"{'实际权益':>13}{'达标率':>8}  状态")
        for r in rows:
            act = f"{r['actual_end']:,.0f}" if r["actual_end"] is not None else "—"
            att = f"{r['attain']*100:.0f}%" if r["attain"] is not None else "—"
            mk = {"达标": "✓", "超预期": "✓", "未达标": "⚠"}.get(r["status"], "·")
            add = f"{r['net_add']:+,.0f}" if abs(r["net_add"]) >= 1 else "—"
            print(f"  {r['year']:<6}{r['cap_start']:>12,.0f}{add:>10}"
                  f"{r['target_end']:>13,.0f}{act:>13}{att:>8}  {mk} {r['status']}")
        print(THIN)

    if cur and cur["actual_end"] is not None:
        gap = round(cur["actual_end"] - cur["target_end"], 2)
        print(f"  {cur_year} 年度进度")
        print(f"    目标 {cur['target_end']:,.2f}   实际 {cur['actual_end']:,.2f}"
              f"   差额 {gap:+,.2f}")
        if gap < 0 and cur["actual_end"] > 0:
            need = -gap / cur["actual_end"] * 100
            print(f"  ⚠ 年内还需 +{need:.2f}% 才能达标（按当前 {cur['actual_end']:,.0f} 计）")
        elif gap >= 0:
            print(f"  ✓ 已达标，超出 {gap:,.2f} 元")
    print(THIN)

    done = [r for r in rows if r["attain"] is not None]
    if done:
        n_ok = sum(1 for r in done if r["status"] in ("达标", "超预期"))
        print(f"  已评估 {len(done)} 年   达标 {n_ok}   未达标 {len(done)-n_ok}"
              f"   超预期 {sum(1 for r in done if r['status']=='超预期')}")
    else:
        print("  已评估 0 年   （尚无已平仓交易，实际栏为空是正常的）")

    final = rows[-1]["target_end"]
    print(f"  {sy+years-1} 年目标    {final:,.0f} 元"
          f"   （{ic:,.0f} × {1+rate:.2f}^{years}，不含追加本金）")
    print(THIN)
    print("  里程碑（按复利，不含追加本金）")
    import math
    for m in (2, 3, 5, 10, 20):
        ny = math.log(m) / math.log(1 + rate)
        print(f"    本金 ×{m:<3} 约 {ny:>5.1f} 年 → {int(sy + ny)} 年   {ic*m:,.0f} 元")
    print(THIN)
    print("  ⚠ 复利的现实")
    r10 = (1 + rate) ** 10 / ((1 + rate) ** years)
    print(f"    前 10 年只走完全部收益的 {r10*100:.1f}% —— 后半段才是指数爆发区")
    print(f"    若某年亏 50%，次年需 +100% 才回本；亏 30% 需 +43%")
    print(f"    年化 {rate*100:.0f}% 连续 {years} 年，历史上极少人做到：")
    print("    → 这张表的价值不在「预测」，而在每年给你一个可对照的刻度")
    print(THIN)
    print("  用法")
    print("    compound --rate 0.12 --years 30     换参数试算")
    print("    compound --save                     把当前年化/年数设为默认")
    print("    cash --do deposit --amount 10000 --date 2027-06-01   追加本金后自动并入")
    print(LINE)


def cmd_cash(a):
    """出入金与本金。

    ⚠ 为什么需要这个命令：收益率的分母是【本金】，而本金只能【记录】，
      不能反推。之前系统用「当前权益 - 累计盈亏」倒推，一旦入过金，
      本金增加会被当成利润，收益率被严重低估。
    """
    do = a.do
    if do is None:
        s = E.capital_summary()
        print(LINE)
        print("  本金与出入金")
        print(THIN)
        ic_tag = "" if s["has_initial"] else "   ← 未设置，为反推值"
        print(f"  初始入金        {s['initial_capital']:>12,.2f} 元{ic_tag}")
        print(f"  净出入金        {s['net_flow']:>12,.2f} 元")
        print(f"  {'-'*40}")
        print(f"  本金基准        {s['base']:>12,.2f} 元")
        print(f"  累计已实现盈亏  {s['realized_pnl']:>12,.2f} 元")
        print(f"  {'-'*40}")
        print(f"  理论权益        {s['theoretical']:>12,.2f} 元   （本金+盈亏）")
        print(f"  账户权益        {s['equity']:>12,.2f} 元   （风控用，券商口径）")
        print(f"  券商权益        {s['broker_equity']:>12,.2f} 元")
        gap = s["reconcile_gap"]
        if abs(gap) > 1:
            print(f"  对账缺口        {gap:>12,.2f} 元")
            print("     ⚠ 券商与系统不一致，属于【未记账项】")
            print("       常见原因：流水导出缺失、手续费细微差异")
            print("       → 不是本金问题，勿用 set-initial 去凑")
        else:
            print(f"  对账缺口        {gap:>12,.2f} 元   ✓ 一致")
        print(THIN)
        sign = "+" if s["return_pct"] >= 0 else ""
        print(f"  收益率          {sign}{s['return_pct']:.2f}%"
              f"   （{s['realized_pnl']:+,.2f} / {s['base']:,.2f}）")
        print(THIN)
        flows = s["flows"]
        print(f"  出入金流水  {len(flows)} 条")
        if not flows:
            print("     （无）")
        else:
            for f in flows[-10:]:
                act = "入金" if f.get("action") != "withdraw" else "出金"
                sg = "+" if f.get("action") != "withdraw" else "-"
                print(f"    {f.get('date','')}  {act}  {sg}{float(f.get('amount',0)):,.2f}"
                      f"   {f.get('note','')}")
        print(THIN)
        print("  用法")
        print("    cash --do set-initial --amount 28000")
        print("    cash --do deposit  --amount 10000 --date 2026-08-15")
        print("    cash --do withdraw --amount 5000")
        print(LINE)
        return

    try:
        if do == "set-initial":
            if a.amount is None:
                print("  ⚠ 需要 --amount")
                return
            cfg = E.set_initial_capital(a.amount, a.date)
            print(LINE)
            print(f"  初始入金已设为 {float(a.amount):,.2f} 元")
            print(THIN)
            s = E.capital_summary()
            print(f"  本金基准        {s['base']:>12,.2f} 元")
            print(f"  累计已实现盈亏  {s['realized_pnl']:>12,.2f} 元")
            print(f"  系统权益        {s['equity']:>12,.2f} 元")
            print(f"  收益率          {s['return_pct']:+.2f}%")
            print(LINE)
        elif do in ("deposit", "withdraw"):
            if a.amount is None:
                print("  ⚠ 需要 --amount")
                return
            cfg = E.add_cash(do, a.amount, a.date, a.note)
            act = "入金" if do == "deposit" else "出金"
            print(LINE)
            print(f"  已记录{act} {float(a.amount):,.2f} 元")
            print(THIN)
            print(f"  本金基准        {E.net_equity_base():>12,.2f} 元")
            print(f"  系统权益        {cfg['equity']:>12,.2f} 元")
            print("  ⚠ 出入金不进累计盈亏，不影响策略胜率统计")
            print(LINE)
        elif do == "reset":
            cfg = E.clear_cash_flows()
            print(LINE)
            print("  出入金流水已清空，本金回到纯初始入金")
            print(f"  本金基准        {E.net_equity_base():>12,.2f} 元")
            print(LINE)
    except ValueError as ex:
        print(f"  ⚠ {ex}")
    return


def _capture(fn, ns):
    """复用既有命令的输出（保证与命令行逐字一致，不重写逻辑）。"""
    import io
    import contextlib
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            fn(ns)
    except Exception as e:
        buf.write(f"  [该模块执行失败：{type(e).__name__}: {e}]")
    return buf.getvalue().rstrip()


def cmd_brief(a):
    """导出一份结构化快照（Markdown），供粘贴给 AI 做分析。

    刻意【不重写任何分析逻辑】——直接捕获 status/cash/watch/tech/levels/check
    的输出原样嵌进来，保证快照与命令行结果完全一致。
    """
    import io
    import contextlib
    import argparse as _ap
    sym = (a.symbol or "NI").upper()
    now = E.now()
    stamp = now.strftime("%Y-%m-%d %H:%M")
    parts = []
    parts.append(f"# 期货账户快照  {stamp}")
    parts.append("")
    parts.append(f"- 品种：{sym}　生成方式：`ni.py brief --symbol {sym}`")
    if a.live:
        parts.append("- 行情口径：**实时价（联网抓取）**")
    else:
        parts.append("- 行情口径：本地缓存 / 最近收盘（**未联网**，加 `--live` 切换）")
    parts.append("")

    blocks = [
        ("账户状态", cmd_status, _ap.Namespace(equity=None)),
        ("本金与收益率", cmd_cash, _ap.Namespace(do=None, amount=None,
                                                 date=None, note="")),
        ("持仓监控", cmd_watch, _ap.Namespace(price=None, live=a.live,
                                              equity=None)),
        ("技术评级", cmd_tech, _ap.Namespace(symbol=sym, price=None,
                                             tf="daily", live=a.live)),
        ("关键价位", cmd_levels, _ap.Namespace(symbol=sym, price=None)),
        ("时段与日历风险", cmd_check, _ap.Namespace(symbol=sym)),
    ]
    for title, fn, ns in blocks:
        out = _capture(fn, ns)
        parts.append(f"## {title}")
        parts.append("")
        parts.append("```")
        parts.append(out)
        parts.append("```")
        parts.append("")

    md = "\n".join(parts).rstrip() + "\n"

    path = a.out
    if not path:
        d = os.path.join(E.DATA_DIR, "snapshot")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"快照-{now.strftime('%Y%m%d-%H%M')}.md")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(md)
        wrote = path
    except Exception as e:
        wrote = None
        print(f"  ⚠ 写入文件失败：{e}")

    print(LINE)
    print("  账户快照（供 AI 分析）")
    print(THIN)
    print(f"  品种      {sym}")
    print(f"  生成时间  {stamp}")
    print(f"  字符数    {len(md):,}")
    if wrote:
        print(f"  已写入    {wrote}")
        print(THIN)
        print("  用法：把这个文件的内容整段粘贴给 AI，即可让它基于")
        print("        【真实账户 + 真实行情】给结论，而不是凭印象。")
    if not a.quiet:
        print(LINE)
        print(md)
        print(LINE)
    else:
        print(LINE)
    return


def cmd_data(a):
    import archive as AR
    if a.verify:
        print(LINE)
        print("  完整性校验（对比上次备份时记录的 sha256）")
        print(THIN)
        v = AR.verify_current()
        if not v["manifest"]:
            print(f"  {v['msg']}")
            print(LINE)
            return
        m = v["manifest"]
        print(f"  上次备份 {m['created']}   共 {v['total']} 个文件")
        print(f"  一致 {v['verified']} 个")
        if v["changed"]:
            print(THIN)
            print(f"  ⚠ 内容已变化 {len(v['changed'])} 个（可能正常，如新记了一笔交易）")
            for x in v["changed"][:8]:
                print(f"    - {x}")
        if v["missing"]:
            print(THIN)
            print(f"  ✕ 缺失 {len(v['missing'])} 个 —— 这些是真的丢了")
            for x in v["missing"][:8]:
                print(f"    - {x}")
            print("    可从最近的 backup 包还原：restore --path <zip>")
        if not v["changed"] and not v["missing"]:
            print(THIN)
            print("  ✓ 与上次备份完全一致")
        print(THIN)
        print("  ⚠ 变化 ≠ 损坏：交易/持仓更新本就会导致 sha 变化。")
        print("    真正要警惕的是『缺失』与『无法读取』。")
        print(LINE)
        return
    print(LINE)
    print("  数据资产清单（本地硬盘）")
    print(THIN)
    inv = AR.inventory()
    print(f"  {'文件':<24}{'大小':>10}{'更新':>13}  关键  说明")
    for r in inv["rows"]:
        if not r["exists"]:
            print(f"  {r['path']:<24}{'—':>10}{'':>13}  {'★' if r['critical'] else ' '}   "
                  f"{r['desc']}（无）")
            continue
        sz = f"{r['size']/1024:.1f}K" if r["size"] < 1024*1024 else f"{r['size']/1024/1024:.1f}M"
        print(f"  {r['path']:<24}{sz:>10}{r['mtime']:>13}  {'★' if r['critical'] else ' '}   "
              f"{r['desc']}")
    print(THIN)
    _age = AR.days_since_full()
    _fultip = ("从未做过全量备份" if _age is None else f"最近一次全量在 {_age} 天前")
    print(f"  历史行情 {inv['history_count']} 个文件，共 {inv['history_size']/1024/1024:.1f} MB")
    print(f"    ⚠ 日线可重新下载，分钟线不可再生（{_fultip}）")
    if inv.get("history_unbacked"):
        _ub = inv["history_unbacked"]
        print(f"    ⚠ 另有 {len(_ub)} 个文件备份不带走：{'、'.join(_ub[:5])}"
              + ("…" if len(_ub) > 5 else ""))
    print("    含增量元数据 _meta.json（丢失会导致重拉或漏拉）")
    print(f"  本地快照 {inv['snapshot_count']} 份（每次改动交易/持仓自动生成）")
    print(THIN)
    print("  ★ = 丢失不可恢复，务必随备份一起带走")
    print(THIN)
    print("  换机步骤")
    print("    ① 本机：backup --tier full （或 essential 仅带关键数据）")
    print("    ② 把 zip 拷到新机器")
    print("    ③ 新机：restore --path <zip> --verify-only  先校验")
    print("    ④ 确认无误后：restore --path <zip>")
    print(THIN)
    print("  其他：data --verify 校验完整性   |   data --reset 清空   |")
    print("        backup --dir /你的/硬盘/路径  设置外部备份目录")
    print(LINE)


# ------------------------------------------------------------------ 自动备份
def cmd_autobackup(a):
    """
    定时自动备份的入口。与 backup 的区别：
      - 输出精简（定时任务里刷屏没意义）
      - 失败会明确报错，成功只报一行
      - 默认开启轮转，不会无限累积
      - 默认 auto 档位：平时只备关键数据，每 FULL_EVERY_DAYS 天做一次
        含历史行情的全量备份

    ⚠ 为什么必须定期全量：历史行情里的分钟线不可再生。
      日线可以靠 EDB 无限补回，但分钟线依赖 tqsdk，trial 到期后拉不回来
      （EDB 只给近一年，且时间戳相位与既有库差 1 分钟，无法直接替换）。
      以前默认恒定 essential，12 次自动备份全是 0.1MB，分钟线从未进过包。
    """
    import archive as AR
    quiet = a.quiet
    every = max(1, int(getattr(a, "full_every", AR.FULL_EVERY_DAYS) or 7))
    tier = a.tier
    why = ""
    next_in = None
    if tier == "auto":
        age = AR.days_since_full(a.out)
        if age is None:
            tier, why = "full", "尚无全量备份，本次补做"
        elif age >= every:
            tier, why = "full", f"距上次全量 {age} 天 ≥ {every} 天"
        else:
            tier = "essential"
            next_in = every - age
            why = f"距上次全量 {age} 天，全量每 {every} 天一次"
    r = AR.create_backup(out_dir=a.out, tier=tier,
                         include_history=(tier == "full"))
    if not r["ok"]:
        print(f"  ✕ 自动备份失败：{r['msg']}")
        return
    m = r["manifest"]
    _hn = m.get("history_count")
    if _hn is None:  # 老 manifest 没有该字段，退回按 tier 统计，别显示 0
        _hn = sum(1 for i in m.get("files", []) if i.get("tier") == "full")
    tag = (f"  含历史 {_hn} 文件"
           f"（{m.get('history_size', 0)/1024/1024:.1f}MB）" if tier == "full"
           else f"  ⚠ 未含历史（{why}）")
    line = (f"  自动备份完成  {os.path.basename(r['path'])}  "
            f"{r['size']/1024/1024:.2f}MB  交易{m['critical_count']}项关键数据")
    print((line + tag) if not quiet else "")
    if not quiet and m.get("root_files"):
        print(f"    含根目录 {'、'.join(m['root_files'])}（不在 data/ 下，两档都带）")
    if tier == "essential" and next_in is not None:
        print(f"    下次全量备份：{next_in} 天后（分钟线只有全量档才会带走）")
    if a.report:
        print(LINE)
        print("  每日自动备份")
        print(THIN)
        print(line)
        print(f"  位置      {r['path']}")
        print(f"  档位      {tier}"
              + ("（含历史行情）" if tier == "full" else "（仅关键数据）")
              + f"   判定：{why}")
        print(f"  全量周期  每 {every} 天一次")
        print(f"  保留策略  最近 {r['keep']} 份"
              + (f"，本次清理 {r['rotated']} 份" if r.get("rotated") else ""))
        print(THIN)
        print("  ⚠ 自动备份只在本机。换机仍需把 zip 拷走 ——")
        print("    本地备份防的是误删与写坏，防不了硬盘损坏。")
        if tier != "full":
            print("  ⚠ 本次未含历史行情。分钟线 trial 到期后不可再生，")
            print("    别让连续多份备份都是 essential 档。")
        print(LINE)


# ------------------------------------------------------------------ 合约对比
def cmd_contract_cmp(a):
    """对比同一品种的不同月份：价格、流动性、调整后 ATR —— 用于选月与移仓"""
    import contract as CT
    import universe as U
    print(LINE)
    print("  合约月份对比（含流动性修正后的 ATR）")
    print(THIN)
    codes = [c.strip() for c in a.codes.split(",") if c.strip()]
    if len(codes) < 2:
        # 没指定就自动取该品种活跃月份
        base = (a.base or codes[0] if codes else "NI").upper()
        if base not in U.ALL:
            import contract as _c
            p = _c.parse_code(base)
            base = p.get("base") or "NI"
        try:
            cf = os.path.join(E.DATA_DIR, "contracts.json")
            j = json.load(open(cf, encoding="utf-8")) if os.path.exists(cf) else {}
            lst = j.get(base, {}).get("contracts", [])
            codes = [x["code"] for x in lst if (x.get("oi") or 0) > 1000][:6]
        except Exception:
            codes = []
        if not codes:
            print("  请指定要对比的合约，如 --codes NI2611,NI2612,NI2701")
            print(LINE)
            return
    rows = []
    for c in codes:
        d = CT.describe(c)
        if d.get("ok"):
            rows.append(d)
        else:
            print(f"  ⊘ {c}：{d.get('msg')}")
    if len(rows) < 2:
        print("  有效合约不足 2 个，无法对比")
        print(LINE)
        return
    print(f"  {'合约':<9}{'现价':>10}{'持仓量':>10}{'成交量':>9}"
          f"{'流动性':>7}{'放宽':>6}{'调整ATR':>9}{'距到期':>7}")
    for d in rows:
        liq = d["liquidity"]
        adj = CT.adjusted_atr(d, a.style)
        print(f"  {d['code']:<9}{money(d['last']):>10}{d['oi']:>10,.0f}"
              f"{d['volume']:>9,.0f}{liq['level']:>7}{liq['mult']:>6.2f}"
              f"{money(adj['adjusted']) if adj else '—':>9}"
              f"{(d['days_left'] if d['days_left'] is not None else '—'):>7}")
    print(THIN)
    # 找主力与流动性最差的
    best = max(rows, key=lambda x: x["oi"] or 0)
    worst = min(rows, key=lambda x: x["oi"] or 0)
    ab = CT.adjusted_atr(best, a.style)
    aw = CT.adjusted_atr(worst, a.style)
    print(f"  流动性最好  {best['code']}  调整后 ATR {money(ab['adjusted']) if ab else '—'}")
    print(f"  流动性最差  {worst['code']}  调整后 ATR {money(aw['adjusted']) if aw else '—'}")
    if ab and aw and ab["adjusted"] > 0:
        k = aw["adjusted"] / ab["adjusted"]
        print(THIN)
        print(f"  ★ 最差/最好 = {k:.2f} 倍")
        if k > 1.05:
            print(f"    → 若用 {best['code']} 的止损宽度去交易 {worst['code']}，")
            print(f"      止损会偏窄约 {(k-1)*100:.0f}%，实际滑点会把它扫掉")
        print()
        print("  ⚠ 远月原始 ATR 常【小于】主力（参与者少），")
        print("    但流动性修正后反而【大于】主力 —— 只看原始 ATR 会得出相反结论")
    print(LINE)


# ------------------------------------------------------------------ 手机↔电脑互通
def cmd_port(a):
    import archive as AR
    print(LINE)
    print("  手机 ↔ 电脑 数据互通")
    print(THIN)
    if a.export:
        r = AR.export_android(out=a.out)
        print(f"  已导出 Android 可导入格式：{r['path']}")
        print(f"    交易 {r['trades']} 笔   持仓 {r['positions']} 条   成交 {r['fills']} 条")
        print(THIN)
        print("  把这个 JSON 传到手机，在 App 里用「导入数据」恢复")
        print(LINE)
        return
    if a.import_android:
        r = AR.import_android(a.import_android, replace=a.replace)
        if not r["ok"]:
            print(f"  ✕ {r['msg']}")
            print(LINE)
            return
        print(f"  导入成功：交易 +{r['trades']}   持仓 +{r['positions']}   成交 +{r['fills']}")
        print(f"  当前交易总数 {r['total_trades']} 笔"
              + ("（覆盖模式）" if r["replace"] else "（追加模式，原有数据保留）"))
        print(THIN)
        print("  建议立刻跑 status 与 portfolio 核对")
        print(LINE)
        return
    print("  用法")
    print("    port --export                 本机 → Android 可导入 JSON")
    print("    port --import-android <文件>   Android 导出 → 本机（默认追加）")
    print("                                  加 --replace 为覆盖（换机还原用）")
    print(THIN)
    print("  ⚠ 两端默认都是追加：换机还原请显式加 --replace，")
    print("    否则旧机数据会和已存在的数据重复一遍")
    print(LINE)


# ------------------------------------------------------------------ 备份/还原
def cmd_backup(a):
    import archive as AR
    print(LINE)
    print("  数据备份")
    print(THIN)
    if a.dir:
        AR.set_backup_dir(a.dir)
        print(f"  已设置外部备份目录：{a.dir}")
        print(THIN)
    if a.list:
        bs = AR.list_backups()
        if not bs:
            print("  尚无备份")
        else:
            print(f"  {'备份文件':<46}{'大小':>10}{'时间':>18}")
            for b in bs[:15]:
                print(f"  {b['name']:<46}{b['size']/1024:>9.0f}K{b['mtime']:>18}")
        print(LINE)
        return
    tier = a.tier
    inc = (tier == "full")
    r = AR.create_backup(out_dir=a.out, tier=tier, include_history=inc,
                         label=a.label)
    if not r["ok"]:
        print("  " + r["msg"])
        print(LINE)
        return
    m = r["manifest"]
    print(f"  已生成 {os.path.basename(r['path'])}")
    print(f"  位置     {r['path']}")
    print(f"  压缩包   {r['size']/1024/1024:.2f} MB（原始 {m['total_size']/1024/1024:.2f} MB）")
    print(f"  文件数   {len(m['files'])}   其中关键 {m['critical_count']} 个")
    if m.get("root_files"):
        print(f"  根目录   {m['root_count']} 个：{'、'.join(m['root_files'])}"
              "（不在 data/ 下，两档都带）")
    if r.get("rotated"):
        print(f"  轮转     已清理 {r['rotated']} 份旧备份（保留最近 {r['keep']} 份）")
    print(THIN)
    if inc:
        print(f"  ✓ 含历史行情 {len(AR.history_files())} 个文件"
              f"（{AR.inventory().get('history_size', 0)/1024/1024:.1f} MB）")
        print("    日线丢了能补（EDB 无限量），分钟线丢了补不回来 —— 这份别嫌大")
    else:
        print("  ⚠ 未含历史行情。日线可重新下载，但分钟线在 trial 到期后")
        print("    不可再生 —— 换机或长期归档请用 --tier full")
    print(THIN)
    print("  每个文件都记录了 sha256，还原时会自动校验")
    print(LINE)


def cmd_restore(a):
    import archive as AR
    print(LINE)
    if a.verify_only:
        print("  备份包校验（不写入任何数据）")
        print(THIN)
        v = AR.verify_zip(a.path)
        if not v.get("manifest"):
            print(f"  ✕ {v.get('msg')}")
            print(LINE)
            return
        m = v["manifest"]
        print(f"  创建时间 {m['created']}")
        print(f"  文件 {v['total']} 个   校验通过 {v['verified']} 个")
        if v["corrupted"]:
            print(f"  ✕ 损坏 {len(v['corrupted'])} 个：{v['corrupted'][:5]}")
        if v["missing"]:
            print(f"  ✕ 缺失 {len(v['missing'])} 个：{v['missing'][:5]}")
        if v["ok"]:
            print("  ✓ 全部完好，可以还原")
        print(THIN)
        print("  内容预览")
        for it in m["files"][:12]:
            print(f"    {'★' if it['critical'] else ' '} {it['path']:<26}"
                  f"{it['size']/1024:>8.1f}K  {it['desc']}")
        if m["critical_count"]:
            print(THIN)
            print(f"  其中 {m['critical_count']} 个为丢失不可恢复的关键数据")
        print(LINE)
        return
    r = AR.restore(a.path, force=a.force, dry_run=a.dry_run)
    if not r["ok"]:
        print(f"  ✕ {r['msg']}")
        print(LINE)
        return
    m = r["manifest"]
    mode = "预演（不写入）" if a.dry_run else "已还原"
    print(f"  {mode} {len(r['actions'])} 个动作")
    print(THIN)
    for act, rel, extra in r["actions"][:20]:
        mark = {"write": "写入", "backup": "原文件另存",
                "would-write": "将写入"}.get(act, act)
        print(f"    {mark:<12}{rel:<28}{extra}")
    if len(r["actions"]) > 20:
        print(f"    ... 其余 {len(r['actions'])-20} 个")
    print(THIN)
    if not a.dry_run:
        print("  ✓ 还原完成。原文件已另存为 *.bak-时间戳，确认无误后可删除")
        print("    建议立刻跑 data --verify 与 status 核对")
    else:
        print("  预演未写入任何数据。去掉 --dry-run 执行还原")
    print(LINE)


def cmd_snapshot(a):
    import archive as AR
    print(LINE)
    print("  本地快照（误操作回滚用）")
    print(THIN)
    if a.restore:
        r = AR.restore_snapshot(a.restore, target=a.file)
        print(f"  {'已还原' if r['ok'] else '失败'}：{r.get('restored') or r.get('msg')}")
        print(LINE)
        return
    snaps = AR.list_snapshots()
    if not snaps:
        print("  尚无快照。执行 log/open/close/statement --apply 时会自动生成")
    else:
        print(f"  共 {len(snaps)} 份（自动保留最近 10 份）")
        for s in snaps[:10]:
            print(f"    {s['name']}   {', '.join(s['files'])}")
    print(THIN)
    print("  备份 = 定期搬走（换机用）    快照 = 写坏前的后路（误删回滚用）")
    print("  手动生成：snapshot   |   还原：snapshot --restore <名称>")
    print(LINE)


# ------------------------------------------------------------------ daily 盘前简报
def cmd_daily(a):
    def w(x):
        return sum(2 if ord(c) > 127 else 1 for c in x)
    title = f"  盘前简报   {E.now().strftime('%Y-%m-%d %H:%M')}"
    pad = 74 - w(title)
    print()
    print("╔" + "═" * 74 + "╗")
    print("║" + title + " " * max(pad, 0) + "║")
    print("╚" + "═" * 74 + "╝")
    cmd_check(argparse.Namespace())
    cmd_quote(argparse.Namespace(symbols=list(E.SPECS)))
    for sym in (a.symbols or ["NI", "SS"]):
        sym = sym.strip().upper()
        q = market.cached_price(sym)
        px = q["px"] if q else None
        # ⚠ 方向不再硬编码 long：此前盘前简报恒给做多计划，而同一次
        #   tech 输出「综合总分 -35.1 → 看空」，两个模块结论直接打架。
        side, side_src = "long", "默认做多（技术评分不可用）"
        try:
            import technicals as T
            import history as H
            # ⚠ 历史文件以连续合约命名（NI0.csv），直接 load("NI") 返回空，
            #   必须先回退到主连，否则技术评分恒不可用、方向退回默认做多
            an = T.analyze(H.load(sym) or H.load(_main_code(sym)) or [], price=px)
            if an:
                _tot = float(an.get("total") or 0)
                side = "long" if _tot >= 0 else "short"
                side_src = f"技术综合评分 {_tot:+.1f}"
        except Exception:
            pass
        p = E.build_plan(sym, a.style, side, entry=px, equity=a.equity)
        if p["ok"]:
            print(LINE)
            print(f"  【{U.ALL[sym]['name']} 建议计划】 "
                  f"{'做多' if side == 'long' else '做空'} {p['qty']}手  "
                  f"止损 {money(p['stop'])}  目标 {money(p['target'])}  "
                  f"风险 {p['risk_pct']*100:.2f}%  占用 {p['margin_pct']*100:.1f}%")
            print(f"     方向来源：{side_src}（tech --symbol {sym} 可核对）")
            for _s in (p.get("soft") or []):
                print(f"     ⚠ {_s}")
        else:
            print(LINE)
            print(f"  【{U.ALL[sym]['name']}】⛔ {p.get('msg', '无法生成计划')}")
    s = E.stats(a.equity)
    print(LINE)
    if s["halted"]:
        print("  ⛔ 账户熔断中，今日禁止开新仓")
        for b in s["breaches"]:
            print("    - " + b)
    else:
        print("  ✓ 账户状态正常，可交易")
    pos = E.load_positions()
    if pos:
        print(f"  ⚠ 当前有 {len(pos)} 笔持仓未平，用 watch 查看")
    print(LINE)


# ------------------------------------------------------------------ 实用工具
def cmd_screener(a):
    import tools
    import universe as U
    # 兼容旧命令写法：--sectors 是 --sector 的别名
    if not a.sector and getattr(a, "sectors", None):
        a.sector = a.sectors
    if getattr(a, "legacy", False):
        return _screener_legacy(a)
    if getattr(a, "live", False):
        import market
        qs = market.fetch_all()
        pm = {k: v["last"] for k, v in qs.items() if v.get("ok")}
        if pm:
            for k, v in pm.items():
                market.cache_price(k, v)
            print(LINE)
            print(f"  （已用实时价更新 {len(pm)} 个品种）")
    print(LINE)
    # ⚠ 此前 screener 用【风格百分比】（swing 3% = 886 元），而 fit / scan / plan /
    #   pretrade_gate 全用【纪律线 loss_cap】（1,000 元）——同一账户两套口径，
    #   导致 JD 在 fit 里可开 3.20 手、在 screener 里只有 1 手。统一到纪律线。
    _cfg = E.load_config() or {}
    _loss_cap = float(_cfg.get("loss_cap") or 1000.0)
    _risk_pct = _loss_cap / a.equity if a.equity else E.STYLES[a.style]["max_risk"]
    print(f"  品种筛选   账户 {money(a.equity)} 元 · {E.STYLES[a.style]['name']} · "
          f"单笔风险预算 {money(_loss_cap)} 元（纪律线）")
    print(THIN)
    secs = a.sector.split(",") if a.sector else None
    exchs = a.exch.split(",") if a.exch else None
    rows = tools.screener(a.equity, a.style, risk=_risk_pct,
                          sectors=secs, exchanges=exchs,
                          max_limit_pct=a.max_limit, min_qty=a.min_qty, top=a.top)
    if not rows:
        print("  没有符合条件的品种，放宽筛选条件试试")
        print(LINE)
        return
    print(f"  {'品种':<12}{'价格':>10}{'乘数':>5}{'1手名义':>10}{'名义/账户':>9}"
          f"{'停板':>6}{'停板损失%':>10}{'保证金%':>8}{'可开':>5}  结论")
    for r in rows:
        flag = "✓" if r["fit"] else "·"
        print(f"  {flag}{r['name']}({r['code']}) {r['px']:>8,.2f} {r['mult']:>5}"
              f"{money(r['notional']):>10} {r['notional_x']:>8.2f}x"
              f"{r['limit']*100:>5.0f}% {r['limit_pct']*100:>9.1f}%"
              f"{r['margin_pct']*100:>7.1f}% {r['real_qty']:>4}  {r['reason']}")
    print(THIN)
    fit = [r for r in rows if r["fit"]]
    print(f"  共 {len(rows)} 个候选，其中 {len(fit)} 个颗粒度合适（可按风险预算分批）")
    print(THIN)
    print("  判读")
    print("    - 名义/账户 > 1：1 手就超过本金，最小单位太粗，无法微调仓位")
    print("    - 停板损失%：1 手遇一个停板亏掉账户的比例，建议 ≤5%")
    print("    - 可开手数 ≥2 才能分批建/平仓，这是风控精度的关键")
    print(THIN)
    print("  用法：screener --sector 农产品 --min-qty 3 --max-limit 0.03")
    print(f"  板块可选：{', '.join(U.SECTORS)}   交易所：SHFE/DCE/CZCE/INE/CFFEX")
    print(LINE)




# ------------------------------------------------------------------ 成本与相关性
def cmd_cost(a):
    import analytics
    print(LINE)
    print("  交易成本与盈亏平衡胜率")
    print(THIN)
    if a.table:
        pm = {}
        if a.live:
            qs = market.fetch_all()
            pm = {k: v["last"] for k, v in qs.items() if v.get("ok")}
            if pm:
                for k, v in pm.items():
                    market.cache_price(k, v)
        rows = analytics.cost_table(a.equity, a.style, pm or None, top=a.top)
        print(f"  多品种往返成本对比（账户 {money(a.equity)}，按成本占 1R 比例升序）")
        print(THIN)
        print(f"  {'品种':<8}{'手数':>4}{'手续费':>8}{'滑点':>8}{'总成本':>8}{'占1R':>7}{'平衡胜率':>9}")
        for r in rows:
            print(f"  {r['name']:<8}{r['qty']:>4}{r['fee']:>8,.0f}{r['slip']:>8,.0f}"
                  f"{r['total']:>8,.0f}{r['pct_r']*100:>6.1f}%{r['be']*100:>8.1f}%")
        print(THIN)
        print("  平衡胜率 = 扣除成本后刚好不亏所需的胜率；无成本时理论值为 "
              f"{1/(1+a.rr)*100:.1f}%（盈亏比 {a.rr:.0f}:1）")
        print(LINE)
        return

    # ⚠ 未知品种此前直接崩，且与具体合约不兼容：
    #   fetch_symbol / cached_price / cost_analysis 三处都只认连续合约，
    #   传 NI2612 会 KeyError，传 ZZZZ 同样 Traceback。统一归一化 + 校验。
    _sym = _resolve_symbol(a.symbol, "cost")
    if _sym is None:
        _bad_symbol_hint(a.symbol, "cost")
        return

    # ⚠ 取价口径曾与 compare / plan / card / spread 不一致：
    #   cost 默认就联网 fetch_symbol（拿到 117,670），而 compare 走 E.px_of
    #   用缓存价（117,490）—— 同一分钟两个命令给出两个价，保证金/成本结论
    #   跟着打架。现在统一：--price > --live 联网 > E.px_of（实时/缓存/日线），
    #   并且价格与来源标签【同源返回】，cost 也像 compare 一样把来源标出来。
    px, px_src = 0.0, "无价格"
    if a.price is not None:
        try:
            _v = float(a.price)
            if _v > 0:
                px, px_src = _v, "指定价"
            else:
                print(f"  ⚠ 价格必须为正，当前 {a.price}")
                print("  请用 --price 指定有效价格")
                print(LINE)
                return
        except (TypeError, ValueError):
            print("  请用 --price 指定有效价格")
            print(LINE)
            return
    elif a.live:
        q = market.fetch_symbol(_sym)
        if q and q.get("ok"):
            px = q.get("last") or 0.0
            # 新浪商品期货 time 是 "220900" 这类裸串，直接切片会显示成 "22090"
            _qt = str(q.get("time") or "").strip()
            if _qt and ":" not in _qt and len(_qt) >= 4 \
                    and _qt[:2].isdigit() and _qt[2:4].isdigit():
                _qt = f"{_qt[:2]}:{_qt[2:4]}"
            else:
                _qt = _qt[:5]
            px_src = f"实时报价（联网 {_qt}）" if _qt else "实时报价（联网）"
        else:
            # 联网失败不能静默：明确告知，再走本地兜底
            print("  ⚠ 联网取价失败，改用本地缓存/日线收盘")
    if px is None or px <= 0:
        try:
            import engine as _E
            px, px_src = _E.px_of(_sym)
        except Exception:
            px, px_src = 0.0, "无价格"
    # ⚠ 负数价格/手数此前无任何校验：一路算下去先吐出"沪镍 -5手 现价 -1"、
    #   "1R = -10,494 元"这类垃圾数字，最后在 breakeven() 返回 None 处崩溃。
    #   非法输入必须在入口拦掉，不能让它参与计算。
    if not px or px <= 0:
        print("  无价格数据，请用 --price 指定或加 --live 联网取价")
        print(LINE)
        return
    if not a.qty or a.qty <= 0:
        print(f"  ⚠ 手数必须为正整数，当前 {a.qty}")
        print(LINE)
        return
    # ⚠ 此前 rr 固定 2:1、freq 固定 20 笔/月：
    #   你的实测是盈亏比 0.22、频率 9.2 笔/月 —— 按 2:1 算出的
    #   「盈亏平衡胜率 33.3%」与真实的 82.2% 差了近 50 个百分点，
    #   会让人误以为成本无关紧要。改为优先用实测统计。
    _rr, _rr_src = a.rr, "指定值"
    _freq, _freq_src = a.freq, "指定值"
    if _rr is None or _freq is None:
        try:
            import analytics as _an
            _rv = _an.review(a.equity) or {}
            _n = _rv.get("n", 0) or 0
            if _rr is None:
                _aw = _rv.get("avg_win") or 0
                _al = abs(_rv.get("avg_loss") or 0)
                _m = (_aw / _al) if _al > 0 else 0
                if _n >= 10 and _m > 0:
                    _rr, _rr_src = _m, f"实测 {_n} 笔"
                else:
                    _rr, _rr_src = 2.0, "默认值（样本不足 10 笔）"
            if _freq is None:
                _fr = 0.0
                try:
                    _tr = E.load_trades() or []
                    _ds = sorted(t.get("time", "")[:10] for t in _tr
                                 if (t.get("time") or "")[:10])
                    if _ds and _ds[0] and _ds[-1]:
                        import datetime as _dt
                        _d0 = _dt.date.fromisoformat(_ds[0])
                        _d1 = _dt.date.fromisoformat(_ds[-1])
                        _mos = max(1.0, (_d1 - _d0).days / 30.0)
                        _fr = len(_ds) / _mos
                except Exception:
                    _fr = 0.0
                if _fr > 0:
                    _freq, _freq_src = max(1, int(round(_fr))), f"实测 {_fr:.1f} 笔/月"
                else:
                    _freq, _freq_src = 20, "默认值（无记录）"
        except Exception:
            _rr = _rr if _rr is not None else 2.0
            _freq = _freq if _freq is not None else 20
            _rr_src = _rr_src if _rr is not None else "默认值"
            _freq_src = _freq_src if _freq is not None else "默认值"
    x = analytics.cost_analysis(_sym, a.qty, a.style, a.equity, px,
                                _rr, a.close_today, _freq)
    print(f"  {x['name']} {x['qty']}手  现价 {money(x['px'])}（{px_src}）  1R = {money(x['r_amt'])} 元")
    print(THIN)
    print("  往返成本构成")
    print(f"    手续费  开 {money(x['fee_open'])} + 平 {money(x['fee_close'])} = "
          f"{money(x['fee'])} 元   （费率 {x['fee_rate']:.1f}‱"
          f"{'，平今 ×%.0f' % x['close_today_mult'] if x['close_today_mult'] != 1 else ''}）")
    print(f"    滑点    进 {money(x['slip_in'])} + 出 {money(x['slip_out'])} = "
          f"{money(x['slip'])} 元   （{x['slip_src']}）")
    print(f"    合计    {money(x['total'])} 元 = 1R 的 {x['total_pct_r']*100:.1f}%")
    print(THIN)
    print(f"  盈亏平衡胜率（盈亏比 {_rr:.2f}:1  [{_rr_src}]）")
    # breakeven() 在 stop+target<=0 时返回 None（合法防御），此处必须兜住
    _be0 = x.get('be_no_cost')
    _be = x.get('be')
    if _be0 is None or _be is None:
        print("    ⚠ 无法计算：1R 与目标金额非正（检查 --price / --qty / --rr）")
    else:
        print(f"    不计成本   {_be0*100:.1f}%")
        print(f"    计入成本   {_be*100:.1f}%   ← 成本把它抬高了 "
              f"{x['be_delta']*100:.1f} 个百分点")
    print(THIN)
    print(f"  按每月 {_freq} 笔计算   [{_freq_src}]")
    print(f"    月成本 {money(x['monthly_cost'])} 元（{x['monthly_pct']*100:.2f}%）")
    print(f"    年成本 {money(x['yearly_cost'])} 元（账户的 {x['yearly_pct']*100:.1f}%）")
    print(THIN)
    tips = []
    if x["total_pct_r"] > 0.10:
        tips.append(f"往返成本占 1R 的 {x['total_pct_r']*100:.0f}%，偏高 → "
                    "缩短持仓、降低频率，或换成流动性更好的品种")
    if x["yearly_pct"] > 0.20:
        tips.append(f"年成本吃掉账户 {x['yearly_pct']*100:.0f}%，"
                    "在盈亏平衡前就已经被成本拖垮 → 必须降低交易频率")
    if x["be"] and x["be"] > 0.5:
        tips.append(f"需要 {x['be']*100:.0f}% 的胜率才能不亏，门槛过高 → "
                    "提高盈亏比（拉长持仓）或换低成本品种")
    if a.close_today and x["close_today_mult"] > 1:
        tips.append(f"平今仓手续费 ×{x['close_today_mult']:.0f}，日内交易成本显著上升")
    # ⚠ 缓存价按分钟判新鲜后仍可能"滞后很久"（实测 12:26 的价用到 21:39）。
    #   1R / 成本占 1R 都随价格变，用旧价算出来的占比会失真，必须提示。
    if "滞后" in str(px_src) or "静态" in str(px_src):
        tips.append(f"现价来自{px_src}，不是实时价 → 1R 与成本占比会失真，"
                    "加 --live 取联网实时价更准")
    if not tips:
        tips.append("成本在可接受范围（占 1R <10%，年侵蚀 <20%）")
    for t in tips:
        print("    - " + t)
    print(LINE)


def cmd_corr(a):
    import analytics
    import correlation as CR
    print(LINE)
    print("  品种相关性（真实实测值）")
    print(THIN)
    if a.scan:
        if a.scan == "hedge":
            print("  真实负相关配对（天然对冲工具）")
            print(THIN)
            print("  ⚠ 经验相关性表完全没有这一类 —— 它默认所有品种正相关")
            print(THIN)
            rows = CR.opposite_sign_pairs(limit=15)
            if not rows:
                print("  无显著负相关配对")
            else:
                print(f"  {'配对':<12}{'实测ρ':>8}{'经验值':>8}{'动荡期':>8}  说明")
                for a1, b1, rho, exp, turb in rows:
                    t = f"{turb:+.3f}" if turb is not None else "—"
                    print(f"  {a1}-{b1:<9}{rho:>+8.3f}{exp:>8.2f}{t:>8}")
                print(THIN)
                print("  用法：反向持仓（多 A 空 B）才是叠加；同向持仓才是真正对冲")
                print("  ⚠ 负相关不代表保险：动荡期符号可能反转，需看滚动分位是否跨 0")
            print(LINE)
            return
        if a.scan == "risk":
            print("  ⚠ 危机时低估风险最严重的配对")
            print(THIN)
            print("  经验值 < 动荡期实测 → 平静期看着分散，危机时一起跌")
            print(THIN)
            rows = CR.stress_risk_pairs(limit=15)
            print(f"  {'配对':<12}{'经验值':>8}{'动荡期':>8}{'低估幅度':>9}")
            for a1, b1, exp, turb, gap in rows:
                print(f"  {a1}-{b1:<9}{exp:>8.2f}{turb:>8.3f}{gap:>+9.3f}")
            print(THIN)
            print("  这些配对在组合风控里最容易被低估 —— 用 corr --pair 看滚动分位")
            print(LINE)
            return
    if a.pair:
        try:
            x, y = [t.strip().upper() for t in a.pair.split(",")]
            r = CR.real(x, y)
            c = CR.corr(x, y)
            print(f"  {U.ALL[x]['name']}({x}) × {U.ALL[y]['name']}({y})")
            print(THIN)
            if not r:
                print(f"  相关性  {c:.2f}  （经验估算，无实测数据）")
                print(LINE)
                return
            cs = CR.corr(x, y, "stress")
            print(f"  常态（全样本）   {c:+.3f}")
            print(f"  动荡期（最动荡10%） {cs:+.3f}")
            print(f"  跳升            {cs - c:+.3f}")
            # 相关性符号稳定性：滚动 P10/P90 若跨越 0，说明关系会反转
            if r["p10"] < 0 < r["p90"]:
                print(f"  ⚠ 滚动相关性跨越 0（{r['p10']:+.3f} ~ {r['p90']:+.3f}）"
                      f" → 符号不稳定，不能当作固定关系使用")
            print(f"  滚动60日 P10/P50/P90   {r['p10']:+.3f} / {r['p50']:+.3f} / {r['p90']:+.3f}")
            print(f"  实测样本        {r['n']} 个交易日")
            print(THIN)
            exp = U.corr(x, y)
            if abs(exp - r["full"]) > 0.10:
                d = r["full"] - exp
                direction = "低于" if d < 0 else "高于"
                print(f"  ⚠ 经验值 {exp:.2f} {direction}实测 {r['full']:.3f}（差 {d:+.3f}）")
                if d > 0:
                    print("    → 经验值低估了相关性，据此做的组合风控偏松")
                else:
                    print("    → 经验值高估了相关性，据此做的组合风控偏保守（安全但浪费机会）")
            if cs > exp:
                print(f"  ⚠ 动荡期 {cs:.3f} 高于经验值 {exp:.2f} → 危机时风险被低估 {cs-exp:+.3f}")
            print(THIN)
            if c >= 0.8:
                print(f"  相关性 {c:.2f} 极高 → 同向持有等于叠加下注，几乎没有分散效果")
            elif c >= 0.6:
                print(f"  相关性 {c:.2f} 较高 → 同向持仓分散效果有限")
            elif c <= 0.3:
                print(f"  ✓ 相关性 {c:.2f} 较低 → 组合有真实分散效果")
            if c < -0.1:
                print(f"  ✓ 真实负相关 {c:.2f} → 天然对冲；"
                      f"⚠ 注意：反向持仓 × 负相关 = 风险叠加（同向下注才是错的）")
                if cs < c:
                    print(f"    动荡期 {cs:+.3f} 负得更深 → 历史危机中对冲有效")
                else:
                    print(f"    ⚠ 动荡期 {cs:+.3f} 负值收窄 → 危机时对冲减弱")
            print(LINE)
            return
        except Exception as e:
            print(f"  参数错误：{e}。用法：corr --pair NI,SS")
            print(LINE)
            return
    if a.holdings:
        syms = [t.strip().upper() for t in a.holdings.split(",")]
        d = analytics.diversification(syms)
        print(f"  持仓组合：{' + '.join(syms)}")
        print(THIN)
        print("        " + "".join(f"{s:>8}" for s in syms))
        for x in syms:
            print(f"    {x:<4}" + "".join(f"{U.corr(x, y):>8.2f}" for y in syms))
        print(THIN)
        print(f"  分散度 {d:.2f}（等效敞口/名义敞口，越接近 1 越没有分散效果）")
        if d > 0.9:
            print(f"  ⚠ {d:.2f} 接近 1 → 这个组合几乎等于单一品种加仓")
        print(LINE)
        return
    print("  板块内平均相关性与跨板块相关性")
    print(THIN)
    for sec, syms in U.SECTORS.items():
        print(f"    {sec:<7} 内 {U.SECTOR_CORR.get(sec, 0.5):.2f}   （{len(syms)} 个品种）")
    print(THIN)
    print("  用法")
    print("    corr --pair NI,SS        查两个品种相关性")
    print("    corr --holdings NI,SS,CU 查组合相关系数矩阵与分散度")
    print(LINE)


# ------------------------------------------------------------------ 成本敏感度
def cmd_cost_sens(a):
    import signals as S
    import history as H
    print(LINE)
    print("  平今手续费敏感度（回测已扣除手续费）")
    print(THIN)
    print("  ⚠ 此前回测的 fee_rate / close_today 两个参数根本没被使用，")
    print("    所有回测收益被系统性高估。本命令展示修正后的真实成本。")
    print(THIN)
    print("  为什么日内更吃亏：止损宽度越小，同样的手续费占风险比例越大。")
    print("    日内止损 ≈ 1×ATR(60分)，波段止损 ≈ 1.8×ATR(日线)，相差数倍。")
    print(THIN)
    syms = [a.symbol.upper()] if a.symbol else ["NI", "CU", "RB", "IF", "M", "AU", "SC", "AG"]
    mrows_map = {}
    print(f"  {'品种':<6}{'日内成本/笔':>11}{'波段成本/笔':>11}{'倍数':>7}"
          f"{'平今×15日内':>11}{'当日平仓':>9}")
    agg_i, agg_s = [], []
    for sym in syms:
        fn = S.FAMILIES.get(a.family, S.FAMILIES["donchian"])
        try:
            mr = H.load_min(_main_code(sym), 60)
            dr = H.load(_main_code(sym))
            if len(mr) < 200 or not dr:
                continue
            ti = S.backtest(mr, fn(mr, n=a.n_min), "intraday", symbol=sym,
                            close_today=1.0, max_hold=8)
            ti15 = S.backtest(mr, fn(mr, n=a.n_min), "intraday", symbol=sym,
                              close_today=15.0, max_hold=8)
            ts = S.backtest(dr, fn(dr, n=a.n_day), "swing", symbol=sym, close_today=1.0)
            if not ti or not ti15 or not ts:
                continue
            ci = sum(x["r_gross"] - x["r"] for x in ti) / len(ti)
            ci15 = sum(x["r_gross"] - x["r"] for x in ti15) / len(ti15)
            cs = sum(x["r_gross"] - x["r"] for x in ts) / len(ts)
            td = sum(1 for x in ti if x["is_today"]) / len(ti)
            agg_i.append(ci); agg_s.append(cs)
            print(f"  {sym:<6}{ci:>11.4f}{cs:>11.4f}{ci/cs if cs else 0:>6.1f}×"
                  f"{ci15:>11.4f}{td*100:>8.0f}%")
        except Exception as e:
            print(f"  {sym:<6} 失败 {type(e).__name__}")
    if agg_i and agg_s:
        import statistics as st
        print(THIN)
        print(f"  日内成本均值 {st.mean(agg_i):.4f}R/笔   波段 {st.mean(agg_s):.4f}R/笔   "
              f"相差 {st.mean(agg_i)/st.mean(agg_s) if st.mean(agg_s) else 0:.1f} 倍")
    print(THIN)
    print("  单品种明细（平今倍数递增）")
    sym = a.symbol.upper() if a.symbol else "NI"
    try:
        fn = S.FAMILIES.get(a.family, S.FAMILIES["donchian"])
        mr = H.load_min(_main_code(sym), 60)
        if mr:
            print(f"  {sym} 日内（60分钟线）")
            print(f"    {'平今倍数':>8}{'毛EV':>10}{'净EV':>10}{'成本':>10}{'笔数':>7}")
            _ci_note = None
            for m in [1, 3, 5, 10, 15, 20]:
                t = S.backtest(mr, fn(mr, n=a.n_min), "intraday", symbol=sym,
                               close_today=float(m), max_hold=8)
                if not t:
                    continue
                g = sum(x["r_gross"] for x in t) / len(t)
                n_ = sum(x["r"] for x in t) / len(t)
                print(f"    {m:>8}{g:>+10.4f}{n_:>+10.4f}{g-n_:>10.4f}{len(t):>7}")
                if _ci_note is None:
                    try:
                        import statistics as _st
                        _rs = [x["r_gross"] for x in t]
                        _se = _st.pstdev(_rs) / (len(_rs) ** 0.5)
                        _lo, _hi = g - 1.96 * _se, g + 1.96 * _se
                        _ci_note = (len(t), _lo, _hi, _lo * _hi < 0)
                    except Exception:
                        _ci_note = None
            if _ci_note:
                _n, _lo, _hi, _cross = _ci_note
                print(f"    毛EV 95%置信区间 [{_lo:+.4f}, {_hi:+.4f}]（{_n} 笔）")
                if _cross:
                    print("    ⚠ 区间跨越 0：毛EV 与 0 无法区分，")
                    print("      此时讨论『平今几倍会转负』没有意义——先确认有没有 edge")
                if _n < 30:
                    print(f"    ⚠ 仅 {_n} 笔，样本不足 30，毛EV 不可靠")
    except Exception:
        pass
    print(THIN)
    print("  结论要点")
    print("    - 净EV = 毛EV − 手续费 − 滑点；平今费率直接决定日内策略生死")
    print("    - 若毛EV 本就接近 0，加上成本后必为负 → 不该交易")
    print("    - 平今费率各交易所/公司差异大，用 config --close-today 校准后再看")
    print(LINE)


# ------------------------------------------------------------------ 极端情景
def cmd_scenario(a):
    import scenarios as SC
    import universe as U
    if a.do == "list" or (not a.do and not a.id):
        print(LINE)
        print("  极端情景库（历史极端事件回放）")
        print(THIN)
        print("  为什么需要它：参数化压力测试只覆盖连续分布，而真实危机的共同特征是")
        print("    ① 波动率与相关性同时失效  ② 停板导致无法平仓  ③ 交易所介入")
        print("  这三点参数模型全都算不出来。")
        print(THIN)
        print(f"  {'ID':<12}{'事件':<20}{'日期':<18}{'冲击':>10}{'停板':>6}{'提保':>6}")
        for sc in SC.list_all():
            sh = sc["shock_pct"]
            shs = f"{sh*100:+.0f}%" if abs(sh) < 10 else f"{sh*100:+.0f}%"
            print(f"  {sc['id']:<12}{sc['name']:<20}{sc['date']:<18}{shs:>10}"
                  f"{sc['limit_days']:>5}日{sc.get('margin_mult',1.0):>5.0f}×")
        print(THIN)
        print("  用法：")
        print("    scenario --id lme_ni2022     看单个情景详情")
        print("    scenario --do apply          把全部情景套到当前持仓")
        print(LINE)
        return
    if a.id:
        sc = SC.by_id(a.id)
        if not sc:
            print(f"  未找到情景 {a.id}")
            return
        print(LINE)
        print(f"  {sc['name']}   {sc['date']}")
        print(THIN)
        print(f"  涉及品种     {sc['symbol_hint']}")
        print(f"  价格冲击     {sc['shock_pct']*100:+.0f}%   （{sc['shock_note']}）")
        print(f"  连续停板     {sc['limit_days']} 日")
        print(f"  保证金变化   ×{sc.get('margin_mult',1.0):.0f}")
        print(f"  相关性收敛至 {sc.get('corr_to',1.0):.2f}  （分散失效）")
        print(f"  触发条件     {sc['trigger']}")
        print(THIN)
        print("  教训（每一条都是参数模型算不出来的）")
        for x in sc["lesson"]:
            print(f"    - {x}")
        print(THIN)
        print(f"  来源：{sc['source']}")
        print(LINE)
        return
    if a.do == "apply":
        import engine as E
        pr = E.portfolio_risk(a.equity)
        if pr["n"] == 0:
            print(LINE)
            print("  当前无持仓 —— 情景回放需要有持仓")
            print(LINE)
            return
        # ⚠ 用 universe 而非 SPECS：SPECS 只是缓存，结算单导入的品种可能不在其中
        hold = [(r["symbol"], r["signed"], r["name"], 1.0,
                 U.ALL[r["symbol"]]["limit"]) for r in pr["rows"]]
        secs = set(U.ALL[r["symbol"]].get("sector") for r in pr["rows"])
        sector_of = {r["symbol"]: U.ALL[r["symbol"]].get("sector") for r in pr["rows"]}
        print(LINE)
        print("  极端情景回放（当前持仓代入历史事件）")
        print(THIN)
        print(f"  {'情景':<20}{'匹配':>6}{'损失':>12}{'占账户':>9}  判定")
        results = []
        for sc in SC.list_all():
            r = SC.apply_to_portfolio(sc, hold, a.equity, sector_of=sector_of)
            if not r:
                continue
            m = SC.match_score(sc, secs)
            results.append((sc, r, m))
        # 按损失绝对值排序
        results.sort(key=lambda x: x[1]["gross_loss"])
        for sc, r, m in results:
            loss = r["gross_loss"]
            pct_ = r["gross_loss_pct"]
            if pct_ >= 0:
                tag = "有利（该情景到你的方向是赚）"
            else:
                tag = "⚠穿仓" if r["ruin"] else ("⚠重创" if pct_ <= -0.20 else "可承受")
            star = "★" if m > 0 else " "
            print(f"  {star}{sc['name']:<19}{m*100:>5.0f}%{loss:>12,.0f}"
                  f"{pct_*100:>8.1f}%  {tag}")
        print(THIN)
        print(f"  ★ = 情景板块与当前持仓有重叠，用完整冲击；"
              f"无重叠者按跨板块溢出 ×{SC.SPILLOVER} 衰减")
        # 双向检验：方向判断错误时
        print(THIN)
        print("  若方向判断反了（同样的仓位、反向持仓）")
        print(f"    {'情景':<20}{'反向损失':>12}{'占账户':>9}  判定")
        rev_results = []
        for sc in SC.list_all():
            # hold 元素顺序：(symbol, signed, name, mult, limit)
            rev = [(x[0], -x[1], x[2], x[3], x[4]) for x in hold]
            r2 = SC.apply_to_portfolio(sc, rev, a.equity, sector_of=sector_of)
            if not r2:
                continue
            rev_results.append((sc, r2))
        rev_results.sort(key=lambda x: x[1]["gross_loss"])
        for sc, r2 in rev_results:
            p2 = r2["gross_loss_pct"]
            tag = "⚠穿仓" if r2["ruin"] else ("⚠重创" if p2 <= -0.20 else "可承受")
            print(f"    {sc['name']:<20}{r2['gross_loss']:>12,.0f}{p2*100:>8.1f}%  {tag}")
        if rev_results:
            sc, r2 = rev_results[0]
            print(f"    → 反向最坏：{sc['name']} {r2['gross_loss']:,.0f} 元 "
                  f"（{r2['gross_loss_pct']*100:.1f}%）")
        # 最坏 = 亏损最大者（盈利情景不算风险，排到最后）
        adverse = [x for x in results if x[1]["gross_loss"] < 0]
        worst = adverse[0] if adverse else None
        if worst:
            sc, r, m = worst
            print(THIN)
            print(f"  最坏情景：{sc['name']}  损失 {r['gross_loss']:,.0f} 元 "
                  f"（{r['gross_loss_pct']*100:.1f}%）")
            print(f"  当前总名义敞口 {r['total_notional']:,.0f} 元 = 账户 "
                  f"{r['notional_x']:.2f} 倍")
            if r["margin_mult"] > 1:
                print(f"  ⚠ 该情景下保证金 ×{r['margin_mult']:.0f}，"
                      f"追加保证金约 {r['extra_margin']:,.0f} 元")
                print(f"    若账户没有这笔备用金，会在最糟糕的时点被强平")
            print(THIN)
            print(f"  {sc['name']} 的关键教训")
            for x in sc["lesson"][:2]:
                print(f"    - {x}")
        print(THIN)
        print("  💡 核心洞察：国内期货的尾部风险不是分布尾部，而是【连续停板】。")
        print(f"     当前敞口 {worst[1]['notional_x']:.2f}× 账户，若遇连续停板，"
              f"损失上限 ≈ 敞口 × 停板幅度 × 停板天数")
        print("     止损单在停板下不会成交 —— 这是参数模型永远算不出来的部分")
        print(THIN)
        print("  ⚠ 情景是历史事件的直接套用，不代表未来重复；")
        print("    但它的价值在于检验『止损单=最大损失』这个假设是否成立 ——")
        print("    在停板与交易所干预下，这个假设不成立。")
        print(LINE)
        return


# ------------------------------------------------------------------ 显著性检验
def cmd_signif(a):
    import signals as S
    print(LINE)
    print("  统计显著性检验：策略 vs 随机入场")
    print(THIN)
    print("  本检验区分两件事：")
    print("    ① 入场信号有没有信息（策略期望 vs 随机入场期望）")
    print("    ② 出场规则本身的收益（随机入场也有，是规则属性不是信号功劳）")
    print(THIN)
    print("  ⚠ 为什么不用『打乱交易顺序』做置换检验：")
    print("     盈利因子 PF = 总盈/总亏，对顺序完全不敏感，打乱后 PF 一字不变，")
    print("     那样的检验毫无意义。真正的对照是随机时点 + 随机方向入场。")
    print(THIN)
    syms = [a.symbol.upper()] if a.symbol else None
    import universe as U
    syms = syms or ["NI", "CU", "AU", "RB", "M", "TA", "SS", "IF", "SC", "AG"]
    print(f"  {'品种':<7}{'笔数':>6}{'策略EV':>9}{'随机EV':>9}{'超额':>9}{'p值':>7}  判读")
    results = []
    for sym in syms:
        r = S.significance(sym, a.family, _parse_params(a.params) or dict(n=a.n),
                           a.style, n_sim=a.sim)
        if not r.get("ok"):
            print(f"  {sym:<7} {r.get('msg','')}")
            continue
        flag = "✅显著" if r["significant"] else ("⚠边际" if r["marginal"] else "❌不显著")
        results.append(r)
        print(f"  {sym:<7}{r['n']:>6}{r['ev']:>+9.4f}{r['base_median']:>+9.4f}"
              f"{r['excess']:>+9.4f}{r['p']:>7.2f}  {flag}")
    if results:
        import statistics as st
        sig = sum(1 for r in results if r["significant"])
        print(THIN)
        print(f"  {len(results)} 个品种中 {sig} 个显著优于随机入场")
        print(f"  策略期望均值 {st.mean([r['ev'] for r in results]):+.4f}R   "
              f"随机基线均值 {st.mean([r['base_median'] for r in results]):+.4f}R")
        print(THIN)
        print("  判读")
        print("    - 随机基线 > 0 说明『止损+目标+时间止损』这套出场规则本身")
        print("      在该品种上有正期望，这部分不是信号的功劳")
        print("    - 只有『超额 = 策略EV − 随机EV』才是入场信号贡献的部分")
        print("    - p 值 = 随机入场中有多大比例能跑出 ≥ 策略的期望，越小越好")
        print("    - 显著 ≠ 可用：还要过 walk-forward（signal --do wf）")
    print(LINE)


# ------------------------------------------------------------------ 信号（实验性）
def cmd_signal(a):
    import signals as S
    import history as H
    print(LINE)
    print("  信号模块（实验性）")
    print(THIN)
    print(f"  {S.WARN}")
    print(THIN)
    if not a.enable:
        print("  当前为关闭状态。信号模块默认不运行 —— 系统定位是风控工具，")
        print("  不主动给出买卖建议。确认要使用时加 --enable。")
        print(THIN)
        print("  可用的验证命令（不产生建议，只做统计检验）：")
        print("    ni.py signal --enable --do wf --symbol NI --family donchian")
        print("    ni.py signal --enable --do bt  --symbol NI --family donchian")
        print(LINE)
        return

    sym = a.symbol.upper()
    rows = H.load(_main_code(sym))
    if not rows:
        print(f"  无历史数据，先跑：ni.py history update --symbol {sym}")
        print(LINE)
        return
    print(f"  {sym}连续  {len(rows)} 根  {rows[0]['date']} → {rows[-1]['date']}")
    print(THIN)

    if a.do == "bt":
        fam = a.family
        params = _parse_params(a.params) or {}
        fn = S.FAMILIES[fam]
        sigs = fn(rows, **params)
        t = S.backtest(rows, sigs, a.style)
        st = S.stats(t)
        print(f"  策略 {fam} {params or '默认'}  风格 {a.style}")
        print(THIN)
        if st["n"] == 0:
            print("  无交易")
            print(LINE)
            return
        print(f"  信号数        {len(sigs)}")
        print(f"  交易数        {st['n']}")
        print(f"  胜率          {st['winrate']*100:.1f}%")
        print(f"  平均盈/亏     {st['avg_win']:.2f}R / {st['avg_loss']:.2f}R")
        print(f"  盈利因子      {st['pf']:.2f}")
        print(f"  每笔期望      {st['ev']:+.3f}R")
        print(f"  95% 置信区间  [{st['ci'][0]:+.3f}, {st['ci'][1]:+.3f}]")
        print(f"  累计          {st['total_r']:+.1f}R   最大回撤 {st['max_dd_r']:.2f}R")
        print(f"  最长连亏      {st['max_lose_streak']} 笔")
        print(THIN)
        if st["ci"][0] <= 0:
            print("  ⚠ 置信区间下限 ≤ 0：无法排除该策略长期不赚钱的可能。")
            print("    样本数越少区间越宽，n<30 时尤其不可信。")
        else:
            print("  置信区间下限 > 0，但样本内结果不能直接外推 —— 必须跑 --do wf")
        print(LINE)
        return

    if a.do == "wf":
        r = S.walk_forward(rows, family=a.family, style=a.style,
                           train=a.train, test=a.test, step=a.step)
        if not r.get("ok"):
            print(f"  {r['msg']}")
            print(LINE)
            return
        print(f"  策略 {a.family}   窗口 {r['n_windows']} 个   "
              f"训练 {a.train} / 测试 {a.test} / 步长 {a.step}")
        print(THIN)
        print(f"  样本内平均期望    {r['in_ev']:+.3f}R   （优化器挑出的参数）")
        print(f"  样本外平均期望    {r['out_ev']:+.3f}R   ← 这才是可信数字")
        print(f"  衰减率            {r['decay']*100:+.0f}%")
        print(f"  样本外为正的窗口  {r['consistency']*100:.0f}%")
        print(THIN)
        print(f"  判定：{r['verdict']}")
        print(THIN)
        print("  逐窗口明细（前 8 个）")
        for w in r["windows"][:8]:
            print(f"    {w['test_from']}→{w['test_to']}  {str(w['params'])[:34]:<34}"
                  f" 内{w['in_ev']:+.2f}(n={w['in_n']:>3})  外{w['out_ev']:+.2f}(n={w['out_n']:>3})")
        print(THIN)
        print("  判读")
        print("    - 衰减率为负 = 样本外反而更好，通常是样本内没搜到真最优或含运气")
        print("    - 单窗口样本外交易数 n 很小（常 <10），统计意义弱，勿据此重仓")
        print("    - 一致性 <50% 说明结果对时段敏感，等同于不稳定")
        print(LINE)
        return

    if a.do == "now":
        r = S.current_signal(sym, a.family, _parse_params(a.params), a.style)
        if not r.get("ok"):
            print(f"  {r.get('msg')}")
            print(LINE)
            return
        if not r.get("fired"):
            print(f"  {r['msg']}")
            print(LINE)
            return
        print(f"  规则触发：{a.family} {r['params']}")
        print(THIN)
        print(f"  日期          {r['date']}")
        print(f"  方向          {'做多' if r['side']=='long' else '做空'}")
        print(f"  触发价        {money(r['px'])}")
        print(f"  ATR14         {money(r['atr'])}")
        print(f"  建议止损      {money(r['stop'])}  （止损宽度 {money(r['stop_w'])}）")
        print(f"  建议目标      {money(r['target'])}")
        print(THIN)
        print("  ⚠ 这只是「规则被触发」的客观记录，不构成买卖建议。")
        print("    是否执行仍取决于你的判断；执行前请用 plan 校验手数与风险预算。")
        print(LINE)
        return


def _parse_params(p):
    if not p:
        return None
    out = {}
    for kv in p.split(","):
        if "=" not in kv:
            continue
        k, v = kv.split("=", 1)
        try:
            out[k.strip()] = int(v)
        except ValueError:
            try:
                out[k.strip()] = float(v)
            except ValueError:
                out[k.strip()] = v
    return out


# ------------------------------------------------------------------ 历史数据
def cmd_atr_compare(a):
    import history as H
    import universe as U
    syms = [a.symbol.upper()] if a.symbol else sorted(U.ALL.keys())
    print(LINE)
    print("  真实日内 ATR vs 日线 ATR ÷ √N 折算近似")
    print(THIN)
    print("  折算近似假设波动可加（随机游走），实测往往不成立 —— 下表是实测与近似的比值")
    print(THIN)
    print(f"  {'品种':<7}{'日线ATR':>11}{'60分ATR':>10}{'折算近似':>10}{'实测/近似':>10}  判读")
    import math
    rows = []
    for sym in syms:
        db = H.load_atr_tf(sym)
        d, m = db.get("daily", {}), db.get("m60", {})
        if not d or not m:
            continue
        dv, mv = d["value"], m["value"]
        approx = dv / (8 ** 0.5)   # 480 分钟 / 60 = 8 根
        ratio = mv / approx if approx else 0
        rows.append((sym, dv, mv, approx, ratio))
    rows.sort(key=lambda r: r[4])

    def _af(v):
        # ⚠ 国债等品种 ATR 是 0.04 量级，固定 .1f 会把 0.04 显示成 0.0，
        #   于是出现「0.0 / 0.0 / 0.0 → 82%」这种看似除零假值的行。
        #   小数值自动提高精度，让比值可核对。
        return f"{v:>11,.1f}" if abs(v) >= 1 else f"{v:>11.3f}"

    for sym, dv, mv, ap, rt in rows:
        if rt < 0.8:
            judge = "近似高估，止损会偏宽"
        elif rt > 1.2:
            judge = "近似低估，止损会偏窄"
        else:
            judge = "接近"
        print(f"  {sym:<7}{_af(dv)}{_af(mv)}{_af(ap)}{rt*100:>9.0f}%  {judge}")
    if rows:
        import statistics as st
        rs = [r[4] for r in rows]
        print(THIN)
        print(f"  比值：中位 {st.median(rs)*100:.0f}%  均值 {st.mean(rs)*100:.0f}%  "
              f"范围 {min(rs)*100:.0f}%–{max(rs)*100:.0f}%")
        print(THIN)
        print("  结论")
        print("    · 均值接近 100% 不代表个体可靠 —— 离散范围很大，")
        print("      用统一折算式会给某些品种设错 40% 以上的止损宽度")
        print("    · 因此系统改为每个品种用自己周期的真实 ATR")
        print("    · 近似高估 → 止损过宽 → 单笔风险超预算（更危险）")
        print("    · 近似低估 → 止损过窄 → 被正常波动扫损")
    print(LINE)


def _cli_default_symbol():
    """命令行缺省合约：最近成交的具体合约 > 已存默认品种 > 根代码兜底。

    v2.21.1：strategy 原先写死一个具体月份合约作为 argparse 默认值，
    换月后不传 --symbol 就会拿旧月份去分析。界面每次都会显式传 --symbol，
    这里只服务命令行，且不再写死任何具体合约。
    """
    import json as _j
    try:
        with open(os.path.join(E.DATA_DIR, "trades.json"),
                  "r", encoding="utf-8") as f:
            rows = _j.load(f) or []
        for r in reversed(rows if isinstance(rows, list) else []):
            if isinstance(r, dict):
                c = str(r.get("contract") or "").strip().upper()
                if c:
                    return c
    except Exception:
        pass
    try:
        with open(PREFS_FILE, "r", encoding="utf-8") as f:
            v = str(((_j.load(f) or {}).get("tech_symbol")) or "").strip().upper()
        if v:
            return v
    except Exception:
        pass
    return _load_tech_symbol()


def cmd_strategy(a):
    import strategy as ST
    if a.update:
        print("  正在补全数据（日线/分钟线），请稍候…")
    r = ST.analyze(a.symbol.upper(), style=a.style, price=(float(a.price) if a.price else None),
                   do_update=bool(a.update), with_backtest=not a.no_bt,
                   equity=(float(a.equity) if a.equity else None))
    if a.json:
        import json as _j
        print(_j.dumps(ST.to_dict(r), ensure_ascii=False, indent=2))
        return
    print(ST.render(r))


def _rebuild_all_atr(H):
    """两步重建：日线库 atr_real.json + 分周期库 atr_by_tf.json（含 m5/m15/m60）"""
    print(f"  {_rebuild_atr()}")
    try:
        # ⚠ 僵尸品种（如 WR0 线材停更 38 天）会被算进 ATR 库：tech-scan 已剔除，
        #   但 history --rebuild-atr 没剔，于是库存里躺着用死数据算出的 ATR，
        #   任何读 atr_by_tf 的命令都可能取到它。这里统一排除并显式告知。
        _z = []
        try:
            _z = [x[0] for x in H.zombie_symbols(days=30)]
        except Exception:
            _z = []
        _keep = None
        if _z:
            import universe as _U
            _keep = [k for k in _U.ALL.keys() if k not in set(_z)]
            print(f"  ⚠ 已排除 {len(_z)} 个僵尸品种（日线停更 >30 天）："
                  f"{', '.join(_z[:8])}{'…' if len(_z) > 8 else ''}")
        r2 = H.rebuild_atr(symbols=_keep, verbose=False)
        print(f"  分周期 ATR 库：成功 {r2.get('ok')} / 失败 {r2.get('fail')}"
              f"  → {r2.get('path')}")
        print("  ⚠ 分钟周期（m5/m15/m60）取自本地分钟线文件；"
              "若分钟线未更新，这部分仍是旧值")
        print("    更新分钟线：history --do update --symbol NI --min"
              "   或  tq.py update --symbol NI0 --periods 60")
    except Exception as e:
        print(f"  ⚠ 分周期 ATR 库重建失败：{type(e).__name__} {e}")



# ------------------------------------------------------------------ 缓存管理
def _cache_age_days(stamp):
    """把 updated 字段解析为距今天数；解析失败返回 None"""
    import datetime as _dt
    if not stamp:
        return None
    txt = str(stamp)[:19]
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            d = _dt.datetime.strptime(txt, fmt)
            return (_dt.datetime.now() - d).days
        except Exception:
            continue
    return None


def _json_updated(path, keys=("updated",)):
    import json as _j
    try:
        with open(path, encoding="utf-8") as f:
            d = _j.load(f)
        if not isinstance(d, dict):
            return None
        for k in keys:
            if d.get(k):
                return d[k]
    except Exception:
        return None
    return None


def _file_mtime_days(path):
    import os as _o, datetime as _dt
    try:
        return (_dt.datetime.now()
                - _dt.datetime.fromtimestamp(_o.path.getmtime(path))).days
    except Exception:
        return None


def _min_stat():
    """
    全量扫描分钟线文件，返回 dict(n, stale, worst, future)。
    worst = (文件名, 末条日期, 距今天数)；future = {文件名: 未来条数}
    """
    import os as _o, csv as _c
    from datetime import datetime as _dt
    d = _o.path.join(E.DATA_DIR, "history")
    if not _o.path.isdir(d):
        return dict(n=0, stale=0, worst=None, future={})
    t = E.now().date()
    items, future = [], {}
    for fn in sorted(_o.listdir(d)):
        if not fn.endswith(".csv") or "_m" not in fn:
            continue
        last, fut = None, 0
        try:
            with open(_o.path.join(d, fn), "r", encoding="utf-8") as f:
                for r in _c.DictReader(f):
                    s = (r.get("datetime") or r.get("date") or "")[:10]
                    if s:
                        last = s
                        if s > t.strftime("%Y-%m-%d"):
                            fut += 1
        except Exception:
            continue
        if not last:
            continue
        try:
            age = (t - _dt.strptime(last, "%Y-%m-%d").date()).days
        except Exception:
            continue
        items.append((fn, last, age))
        if fut:
            future[fn] = fut
    if not items:
        return dict(n=0, stale=0, worst=None, future=future, items=[])
    items.sort(key=lambda x: -x[2])
    stale = sum(1 for x in items if x[2] > 7)
    return dict(n=len(items), stale=stale, worst=items[0], future=future,
                items=items)


def cache_inventory(focus=None):
    """
    盘点所有分析用缓存及其新鲜度。
    返回 [(名称, 路径, 距今天数, 是否可本地重建, 重建键, 说明)]
    focus: 关注品种根代码（如 NI）。分钟线库的新鲜度以它为准，
           未交易品种的陈旧降级为提示，不占用「陈旧」告警位。
    """
    import os as _o, re as _re
    D = E.DATA_DIR
    inv = []

    def add(name, path, local, key, note, stamp=None):
        if stamp is None:
            stamp = _json_updated(path)
        age = _cache_age_days(stamp)
        if age is None:
            age = _file_mtime_days(path)
        inv.append(dict(name=name, path=path, age=age, local=local,
                        key=key, note=note,
                        exists=_o.path.exists(path)))

    add("日线库", _o.path.join(D, "history"), False, "daily", "所有分析的底座",
        stamp=None)
    # 日线库用 NI0.csv 的末条日期判断
    try:
        import history as _H
        rows = _H.load("NI0")
        if rows:
            inv[-1]["age"] = _cache_age_days(rows[-1].get("date"))
            inv[-1]["note"] = f"末条 {rows[-1].get('date')}（基准品种 NI0）"
    except Exception:
        pass

    # ⚠ 分钟线不能只看 NI0_m60.csv 一个文件——那是最干净的一个，
    #   用它代表全部会把「60+ 个品种停在 9 月中旬」伪装成「新鲜」。
    #   但反过来拿「全库最陈」当头条也不对：你只交易 NI，60+ 个未交易
    #   品种永远停在 9 月，于是每天都报「陈旧」，真信号被噪声淹没。
    #   正确做法：头条 = 关注品种（实际交易的）新鲜度，
    #             全库陈旧数降级到 note 如实披露，不再触发告警。
    try:
        _mstat = _min_stat()
        if _mstat["n"]:
            _worst = _mstat["worst"]
            _items = _mstat.get("items") or []
            _foc = (focus or "NI").upper()
            # ⚠ 不能用「按根代码前缀匹配」：那会把 NI2612_m15.csv 这类
            #   「具体合约快照」也算进关注品种。日更与全品种抓取只更新
            #   主连 NI0，具体合约是回测用的静态快照，停在旧日期不代表
            #   数据陈旧；按最陈取头条就会被它拖成永久假警报。
            #   只认主连/连续码：NI0_m60.csv、老命名 NI_m60.csv。
            _root = (_foc[:-1] if _foc.endswith("0") and len(_foc) > 1
                     else _foc)
            _rx = _re.compile(
                r"^" + _re.escape(_root) + r"(?:0)?_m\d+\.csv$",
                _re.IGNORECASE)
            _cx = _re.compile(
                r"^" + _re.escape(_root) + r"\d{4}_m\d+\.csv$",
                _re.IGNORECASE)
            _fi = [x for x in _items if _rx.match(x[0])]
            _ci = [x for x in _items if _cx.match(x[0])]
            _snap = ""
            if _ci:
                _snap = (f"；另有 {len(_ci)} 个具体合约快照"
                         f"（{_root}####_m*）不参与新鲜度判定")
            if _fi:
                # 天数并列时固定取 60 分钟线（信息量最大、输出可预测）
                _fw = max(_fi, key=lambda x: (x[2], x[0]))
                _age = _fw[2]
                _note = (f"关注 {_root}：{_fw[0]} 末条 {_fw[1]}（{_age} 天）；"
                         f"全库 {_mstat['n']} 个，{_mstat['stale']} 个 >7 天"
                         f"（多为未交易品种，不影响分析）" + _snap)
            else:
                _age = _worst[2] if _worst else None
                _note = (f"未找到关注品种 {_root} 的主连分钟线；"
                         f"全库 {_mstat['n']} 个，{_mstat['stale']} 个 >7 天；"
                         f"最陈 {_worst[0]}({_worst[2]}天)" + _snap
                         if _worst else "无")
            inv.append(dict(
                name="分钟线库",
                path=_o.path.join(D, "history"),
                age=_age,
                local=False, key="min",
                note=_note,
                always_note=True,
                exists=True))
        else:
            add("分钟线库", _o.path.join(D, "history"), False, "min",
                "未找到分钟线文件")
    except Exception:
        add("分钟线库", _o.path.join(D, "history"), False, "min",
            "扫描失败")
    add("ATR 库", _o.path.join(D, "atr_by_tf.json"), True, "atr",
        "止损宽度、1手止损")
    add("ATR 日线库", _o.path.join(D, "atr_real.json"), True, "atr",
        "与 atr_by_tf 同源")
    add("相关性库", _o.path.join(D, "corr_real.json"), True, "corr",
        "组合/分散度/alloc")
    add("相关性精简", _o.path.join(D, "corr_compact.json"), True, "corr",
        "Android 端用")
    add("滑点模型", _o.path.join(D, "slip_model.json"), True, "slip",
        "成本测算")
    add("合约表", _o.path.join(D, "contracts.json"), False, "contract",
        "保证金/乘数；联网刷新")
    add("休市日历", _o.path.join(D, "calendar.json"), True, "calendar",
        "到期/提保提醒")
    add("实时价缓存", _o.path.join(D, "price_cache.json"), False, "quote",
        "实时行情快照")
    return inv


def _rebuild_corr(verbose=True):
    try:
        import correlation as CR
        r = CR.rebuild(verbose=False)
        if r.get("ok"):
            return True, f"相关性 {r['pairs']} 对 / {r['symbols']} 品种（末 {r['newest']}）"
        return False, str(r.get("msg"))
    except Exception as e:
        return False, f"{type(e).__name__} {e}"


def _rebuild_slip():
    try:
        import slippage as SP
        if hasattr(SP, "calibrate"):
            SP.calibrate()
            return True, "滑点模型已按成交样本重校准"
        return False, "slippage 无 calibrate 入口"
    except Exception as e:
        return False, f"{type(e).__name__} {e}"


def _refresh_calendar(days=120, net=False, years=None):
    """重建休市日历（法定节假日 + 周末 + 期货派生事件）。

    节假日来源按优先级自动降级：
      ① chinesecalendar 库（本地，无网络）
      ② 联网 API（net=True 时）
      ③ 内置静态表（仅已确认年份）
    拿不到的年份会明确报告【数据不足】，绝不推算（春节靠农历，推算必错）。

    人工条目（提保/到期日等）一律保留，不会被覆盖。
    """
    import json as _j, datetime as _dt, os as _o
    try:
        import holiday as _H
    except Exception as e:
        return False, f"holiday 模块加载失败：{type(e).__name__} {e}"

    path = _o.path.join(E.DATA_DIR, "calendar.json")
    # ① 保留人工条目
    try:
        with open(path, encoding="utf-8") as f:
            old_d = _j.load(f)
    except Exception:
        old_d = {}
    keep = []
    for it in (old_d.get("holidays") or []):
        ds = it.get("date")
        if not ds:
            continue
        kind, _ = _H.classify(ds, it.get("desc") or "", None, it.get("kind"))
        if kind == "manual":
            keep.append(dict(date=ds, desc=it.get("desc") or "手工添加",
                             kind="manual", src="manual"))

    # ② 生成
    r = _H.build(days=days, net=net, years=years)
    items = list(r.get("holidays") or [])

    # ③ 合并去重（人工优先，同日人工+自动都保留）
    seen = {(it["date"], it["desc"]) for it in items}
    for it in keep:
        if (it["date"], it["desc"]) not in seen:
            items.append(it)
    items.sort(key=lambda x: (x["date"], x["kind"]))

    out = dict(updated=_dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
               source=(r.get("sources") or []),
               note=("休市日历；法定节假日来自 "
                     + "/".join(r.get("sources") or ["无"])
                     + "，周末自动生成，期货特有事件自动派生"
                     + "（提保/无夜盘/节后跳空）。"
                     + "法定节假日以交易所公告为准；人工条目：cache --do add-cal"),
               range_days=days,
               missing_years=r.get("missing_years") or [],
               holidays=items)
    try:
        with open(path, "w", encoding="utf-8") as f:
            _j.dump(out, f, ensure_ascii=False, indent=1)
    except Exception as e:
        return False, f"写入失败：{type(e).__name__} {e}"

    try:
        E.reload_calendar()
    except Exception:
        pass

    msg = r.get("msg") or f"{len(items)} 条"
    man = sum(1 for i in items if i.get("kind") == "manual")
    if man:
        msg += f"，人工 {man} 条保留"
    if r.get("missing_years"):
        msg += ("　⚠ " + "/".join(str(y) for y in r["missing_years"])
                + " 年节假日数据不足（国务院安排通常前一年 11 月公布）")
    return True, msg


def cmd_aibrief(a):
    """只读辅助：生成给 AI 分析的上下文包。

    严格只读 —— 不联网、不调模型、不写 trades/positions/config。
    """
    print(LINE)
    print("  只读上下文包（给 AI 分析用）")
    print(THIN)
    try:
        import aibrief as _AB
    except Exception as e:
        print(f"  ✕ 模块加载失败：{type(e).__name__} {e}")
        print(LINE)
        return 1
    # validate：列出数据质量有问题的具体笔（核对券商账单用）
    if getattr(a, "do", None) == "validate":
        try:
            _AB.validate_report()
        except Exception as e:
            print(f"  ✕ 校验失败：{type(e).__name__} {e}")
        print(LINE)
        return 0
    # audit：逐笔手续费核对清单（拿去跟结算单对账）
    if getattr(a, "do", None) == "audit":
        try:
            _AB.fee_audit_report(top=int(getattr(a, "top", 15) or 15))
        except Exception as e:
            print(f"  ✕ 核对失败：{type(e).__name__} {e}")
        print(LINE)
        return 0
    try:
        text, meta = _AB.build(full=getattr(a, "full", False),
                               days=getattr(a, "days", None))
    except Exception as e:
        print(f"  ✕ 生成失败：{type(e).__name__} {e}")
        print(LINE)
        return 1

    if getattr(a, "stdout", False):
        print(text)
        print(LINE)
        return 0

    path = _AB.write_out(text, getattr(a, "out", None))
    n = meta.get("n", 0)
    print(f"  已写入：{path}")
    print(f"  纳入统计：{n} 笔")
    print(THIN)
    print("  这是只读产物，未联网、未调用任何模型、未修改交易数据。")
    print("  用法：打开文件 → 整段复制 → 连同末尾的提问模板一起发给 AI。")
    print("")
    print("  安全约定：")
    print("    · AI 的结论不会自动回写本系统，需你手动执行")
    print("    · 输出已做脱敏扫描，不含账号/密码/手机号")
    print(f"  直接打印：python ni.py aibrief --stdout")
    print(LINE)
    return 0


def cmd_cache(a):
    print(LINE)
    print("  缓存管理")
    print(THIN)
    inv = cache_inventory(focus=getattr(a, "focus", None))
    if a.do == "status" or not a.do:
        print(f"  {'缓存':<10}{'距今天数':>8}  {'重建':<6} 路径")
        print(THIN)
        for it in inv:
            age = it["age"]
            # ⚠ age < 0 表示数据里有「未来日期」的 bar（末条 > 今天）。
            #   旧逻辑 age <= 1 判新鲜，负数必然命中，把污染伪装成健康。
            #   更隐蔽的危害：自动保鲜条件 `age > 7` 永不成立，之后不再重建。
            if age is not None and age < 0:
                atxt = f"+{-age} 天"
                flag, mark = "未来数据", "⚠"
            else:
                atxt = ("—" if age is None else
                        (f"{age} 天" if age < 900 else "很久"))
                if age is None:
                    flag = "?"
                elif not it["exists"]:
                    flag = "缺失"
                elif age <= 1:
                    flag = "新鲜"
                elif age <= (a.stale or 7):
                    flag = "可接受"
                else:
                    flag = "陈旧"
                mark = {"新鲜": "✓", "可接受": "·", "陈旧": "✕",
                        "缺失": "✕", "?": "?"}.get(flag, "?")
            print(f"  {it['name']:<10}{atxt:>8}  {mark} {flag:<5} {it['path']}")
            note = it.get("note") or ""
            if note and (flag in ("陈旧", "未来数据", "缺失")
                         or it.get("always_note")):
                print(f"  {'':<10}{'':>8}     ↳ {note}")
        print(THIN)
        stale = [x for x in inv if x["age"] is not None
                 and x["age"] > (a.stale or 7)]
        if stale:
            print(f"  ⚠ {len(stale)} 项陈旧：")
            for x in stale:
                how = ("可本地重建" if x["local"] else "需联网")
                print(f"     {x['name']}（{how}）")
        else:
            print("  ✓ 全部在阈值内")
        # 未来数据：危害性高于陈旧，单独醒目提示
        try:
            import history as _H
            fut = _H.scan_future()
        except Exception:
            fut = {}
        if fut:
            print(THIN)
            print(f"  ⚠ 发现未来数据 {len(fut)} 个文件"
                  f"（共 {sum(v['future'] for v in fut.values())} 条）：")
            for fn, v in list(fut.items())[:6]:
                print(f"     {fn}  末条 {v['last']}  未来 {v['future']} 条")
            print("     危害：最新价/ATR/关键价位被污染；且会让自动保鲜永不触发")
            print("     清理：python ni.py cache --do refresh --only future")
        # 僵尸品种：日线长期停更，参与全市场扫描会产出假信号
        # 阈值固定 30 天（不用 --stale，那是「陈旧」口径，7 天不算僵尸）
        _zd = getattr(a, "zombie_days", 30) or 30
        try:
            zb = _H.zombie_symbols(days=_zd)
        except Exception:
            zb = []
        if zb:
            print(THIN)
            print(f"  僵尸品种（日线超 {_zd} 天未更新）  {len(zb)} 个")
            for s, last, age in zb[:6]:
                print(f"     {s}  {last}  ({age} 天)  ⚠ 已排除出扫描")
            if len(zb) > 6:
                print(f"     …另有 {len(zb)-6} 个")
        print(THIN)
        print("  一键刷新：python ni.py cache --do refresh")
        print(LINE)
        return

    if a.do == "refresh":
        print("  本地重建（无需联网）")
        print(THIN)
        # 未来数据必须先清——否则后面重建的 ATR 又是用污染数据算的。
        # 实测：NI0_m60 的 ATR 用含 10-19 的数据算得 815.9，截断后 767.6，偏差 6.3%
        if a.only in (None, "all", "future"):
            try:
                import history as _H
                r = _H.purge_future_files(backup=not a.no_backup)
                if r["files"]:
                    print(f"  未来数据   ✓ 清理 {r['files']} 个文件 / "
                          f"{r['rows']} 条（备份 {r['backed_up']} 个）")
                else:
                    print("  未来数据   ✓ 无")
            except Exception as e:
                print(f"  未来数据   ✕ {type(e).__name__} {e}")
        if a.only in (None, "all", "atr") or (
                a.only is None or a.only == "all"):
            try:
                import history as _H
                _rebuild_all_atr(_H)
                print("  ATR 库     ✓ 已重建（已剔除未来数据后重算）")
            except Exception as e:
                print(f"  ATR 库     ✕ {type(e).__name__} {e}")
        if a.only in (None, "all", "corr"):
            ok, msg = _rebuild_corr()
            print(f"  相关性库   {'✓' if ok else '✕'} {msg}")
        if a.only in (None, "all", "slip"):
            ok, msg = _rebuild_slip()
            print(f"  滑点模型   {'✓' if ok else '✕'} {msg}")
        if a.only in (None, "all", "calendar"):
            ok, msg = _refresh_calendar(days=a.days,
                                       net=bool(getattr(a, "net", False)))
            print(f"  休市日历   {'✓' if ok else '✕'} {msg}")
        if a.only in (None, "all", "price"):
            try:
                m = E
                if hasattr(m, "refresh_specs_price"):
                    m.refresh_specs_price()
                    print("  参考价     ✓ 已用本地日线收盘覆盖静态表")
                else:
                    print("  参考价     · 无 refresh_specs_price 入口")
            except Exception as e:
                print(f"  参考价     ✕ {type(e).__name__} {e}")
        if a.net:
            print(THIN)
            print("  联网更新")
            import history as _H
            syms = sorted(__import__("universe").ALL.keys())
            res = _H.update_many([_main_code(s) for s in syms], verbose=False,
                                 max_age_h=a.max_age)
            ok = sum(1 for v in res.values() if v.get("ok"))
            added = sum(v.get("added", 0) for v in res.values() if v.get("ok"))
            print(f"  日线       ✓ 成功 {ok}/{len(syms)}  新增 {added} 条")
            print("  分钟线     请跑：tq.py update --symbol NI0 --periods 60")
        print(THIN)
        print("  ⚠ 分钟线/合约表/实时价需联网，本命令不自动拉取")
        print("    （天勤 trial 有额度，避免被无意消耗）")
        print(LINE)
        return

    if a.do == "add-cal":
        import json as _j, os as _o
        path = _o.path.join(E.DATA_DIR, "calendar.json")
        try:
            with open(path, encoding="utf-8") as f:
                d = _j.load(f)
        except Exception:
            d = {}
        d.setdefault("holidays", []).append(
            dict(date=a.date, desc=a.desc or "手工添加"))
        d["holidays"].sort(key=lambda x: x["date"])
        d["updated"] = __import__("datetime").datetime.now().strftime("%Y-%m-%d")
        with open(path, "w", encoding="utf-8") as f:
            _j.dump(d, f, ensure_ascii=False, indent=1)
        print(f"  已添加 {a.date}  {a.desc}")
        print(LINE)
        return


def cmd_bar(a):
    """周 / 月 / 年 K 线：从本地日线聚合，纯本地、不联网。

    数据源不是新拉的接口：tqsdk 周期是秒数，月/年不是标准周期；
    新浪期货也没有月/年档。本地日线（NI0 2810 根，2015 起）足够聚合出
    140 根月线 / 12 根年线，且不受 1023 根上限、不耗 trial 额度。
    """
    import bars as B
    do = (a.do or "status").lower()
    tf_raw = (a.tf or "M,Y")

    if do == "rebuild":
        ts = B.norm_tfs(tf_raw)
        syms = ([_main_code(a.symbol)] if a.symbol else None)
        print(LINE)
        print("  长周期 K 线 · 从本地日线重建（不联网）")
        print(THIN)
        print("  周期      %s" % " / ".join(B.TF_LABEL[t] for t in ts))
        print("  品种      %s" % (a.symbol.upper() if a.symbol else "全部有日线的品种"))
        print(THIN)
        ok, bad, total = B.rebuild_all(ts, symbols=syms, verbose=bool(a.symbol))
        print(THIN)
        print(f"  成功 {ok} 个品种    共 {total} 根    失败 {len(bad)}")
        for _s, _e in bad[:6]:
            print(f"    ✕ {_s}  {_e[:60]}")
        print("  ⚠ 当前月/年那根还在走；「末根日期」是本地日线最后一个实际交易日，"
              "不是自然月末/年末（避免被 cache --do status 判成未来数据）")
        print(LINE)
        return

    if do == "status":
        st = B.status(a.symbol)
        print(LINE)
        print("  长周期 K 线 · 本地聚合数据")
        print(THIN)
        if not st:
            print("  暂无数据。先跑：ni.py bar --do rebuild")
            print("  （日更链路的 history --do update 会自动重建，不必手工跑）")
        else:
            print(f"  {'品种':<8}{'周期':<7}{'根数':>6}  {'首根':<12}{'末根':<12}")
            for _sym, t, n, f, l, part in st[:40]:
                print(f"  {_sym:<8}{B.TF_LABEL[t]:<7}{n:>6}  {f:<12}{l:<12}"
                      + ("⚠ 未走完" if part else ""))
            if len(st) > 40:
                print(f"  … 另有 {len(st) - 40} 项（用 --symbol 单独看）")
        print(THIN)
        print("  字段与日线一致：date,open,high,low,close,settle,volume,oi")
        print("  文件 data/history/*_1W.csv / *_1M.csv / *_1Y.csv（自动进 full 备份档）")
        print(LINE)
        return

    # ---- show
    tf = B.norm_tf(tf_raw.split(",")[0])
    sym = _main_code((a.symbol or "NI").upper())
    rows = B.load(sym, tf)
    print(LINE)
    print(f"  {sym} · {B.TF_LABEL[tf]}    {len(rows)} 根（由本地日线聚合）")
    print(THIN)
    if not rows:
        print(f"  无数据，先跑：ni.py bar --do rebuild --symbol {sym}")
        print(LINE)
        return
    pcts = B.pct_change(rows)
    tail = rows[-max(1, a.n):]
    ptail = pcts[-max(1, a.n):]
    print(f"  {'日期':<12}{'开盘':>10}{'最高':>10}{'最低':>10}{'收盘':>10}"
          f"{'涨跌':>9}{'成交量':>13}")
    for r, pc in zip(tail, ptail):
        print(f"  {r['date']:<12}{float(r['open']):>10,.0f}{float(r['high']):>10,.0f}"
              f"{float(r['low']):>10,.0f}{float(r['close']):>10,.0f}"
              f"{(('%+.2f%%' % pc) if pc is not None else '—'):>9}"
              f"{float(r['volume']):>13,.0f}")
    last = rows[-1]
    print(THIN)
    print(f"  末根 {last['date']}"
          + ("  ⚠ 历法上未走完" if B.is_partial(last, tf) else ""))
    print(f"  ⚠ 完整性取决于本地日线拉到了哪天；本命令不联网，"
          f"先看 ni.py history --do show --symbol {sym} 的末条日期")
    if tf == "yearly":
        print("  ⚠ 年线仅 12 根左右，达不到技术评级 30 根硬门槛，"
              "只用于看年度涨跌与大方向，不做指标评分")
    print(LINE)

    # ---- 图表：每根涨跌幅（红涨绿跌，沿用 --up/--down 语义变量）
    if a.chart:
        import charts
        vals = [pcts[i] for i in range(1, len(rows))]
        labels = [("%s" % r["date"][:7] if tf in ("monthly", "weekly")
                   else r["date"][:4]) for r in rows[1:]]
        # 默认只画最近 60 根，避免 593 根周线挤成一团
        vals, labels = vals[-60:], labels[-60:]
        charts.emit(charts.bar(
            "%s %s · 每根涨跌幅" % (sym, B.TF_LABEL[tf]),
            labels, vals, unit="%", zero=True,
            meta=[["周期", B.TF_LABEL[tf]],
                  ["根数", "%d 根（显示最近 %d）" % (len(rows), len(vals))],
                  ["口径", "由本地日线聚合，volume 累加、oi 取周期末"],
                  ["末根", last["date"] + ("（未走完）" if B.is_partial(last, tf) else "")]]))

def cmd_history(a):
    import history as H
    print(LINE)
    print("  真实历史数据（新浪日线 · Wilder ATR）")
    print(THIN)
    # ⚠ --rebuild-atr 原先只在 --do update 分支里生效，单独使用被静默忽略
    #   （实测：跑 history --rebuild-atr 只显示表格，atr_real.json 时间不变）。
    #   且 history.rebuild_atr() 没有任何命令入口调用，atr_by_tf.json 成了死库。
    if a.rebuild_atr and a.do != "update":
        print("  重算真实 ATR 库（不联网，基于本地已落盘数据）…")
        print(THIN)
        _rebuild_all_atr(H)
        print(LINE)
        return
    if a.do == "update":
        syms = ([a.symbol.upper()] if a.symbol else
                sorted(__import__("universe").ALL.keys()))
        mode = "强制全量" if a.full else "增量（首次自动全量）"
        print(f"  {mode}  日线 {len(syms)} 个品种"
              + (f"  跳过 {a.max_age:g} 小时内已更新的" if a.max_age else ""))
        print(THIN)
        res = H.update_many([_main_code(s) for s in syms], verbose=True,
                            force_full=a.full, max_age_h=a.max_age)
        ok = sum(1 for v in res.values() if v.get("ok"))
        added = sum(v.get("added", 0) for v in res.values() if v.get("ok"))
        skipped = sum(1 for v in res.values()
                      if v.get("ok") and not v.get("wrote"))
        print(THIN)
        print(f"  成功 {ok} / {len(syms)}    新增 {added} 条    "
              f"无变化未写盘 {skipped} 个")
        if a.min:
            if len(syms) > 3:
                print("  ⚠ 品种数过多，跳过分钟线更新（请逐个品种执行）")
            else:
                import time as _time
                print(THIN)
                print("  分钟线（5/15/30/60，仅连续合约，接口限流需间隔）")
                for s in syms:
                    code = _main_code(s)
                    for p in (5, 15, 30, 60):
                        note = ""
                        for attempt in range(3):
                            try:
                                r = H.update_min(code, period=p, timeout=45,
                                                 force_full=a.full)
                                if not r.get("ok"):
                                    note = f"⚠ {r.get('err', '')[:36]}"
                                    break
                                tag = {"full": "全量", "base": "建库",
                                       "incr": "增量"}.get(r["mode"], r["mode"])
                                tail = ""
                                if r["mode"] == "incr":
                                    tail = (f" +{r['added']}"
                                            if (r["added"] or r["changed"])
                                            else " 无变化")
                                else:
                                    tail = f" +{r['added']}"
                                note = (f"{tag} {r['total']:>5} 条{tail}"
                                        f"  末 {r['last']}")
                                break
                            except Exception as e:
                                note = f"失败({type(e).__name__})"
                                if attempt < 2:
                                    _time.sleep(5)
                        print(f"  {code}_m{p:<3} {note}")
                        _time.sleep(4)
        if a.rebuild_atr:
            print("  重算真实 ATR 库…")
            _rebuild_all_atr(H)
        # v2.21.0：日线更新完顺带重建周/月/年线。
        # 纯本地、零联网、秒级；失败只提示，绝不影响日线主流程。
        # 日更脚本（update_daily.sh / .bat）本来就调 history --do update，
        # 所以计划任务不用重装、也不用改 bat/sh 的编码。
        if not getattr(a, "no_bars", False):
            try:
                import bars as _B
                _codes = [_main_code(_s) for _s in syms]
                _ok, _bad, _n = _B.rebuild_all(
                    ("weekly", "monthly", "yearly"), symbols=_codes)
                print(THIN)
                print(f"  长周期K线    周/月/年 重建 {_ok}/{len(_codes)} 个品种"
                      f"   共 {_n} 根"
                      + (f"   ⚠ 失败 {len(_bad)}" if _bad else ""))
                for _s2, _e2 in _bad[:3]:
                    print(f"     ✕ {_s2}  {_e2[:50]}")
            except Exception as _e:
                print(f"  ⚠ 长周期K线重建跳过（不影响日线）：{type(_e).__name__}")
        print(LINE)
        return
    if a.do == "meta":
        _print_history_meta()
        return
    if a.do == "atr":
        _print_atr_table(a)
        return
    if a.do == "show":
        sym = (a.symbol or "NI").upper()
        rows = H.load(_main_code(sym))
        if not rows:
            print(f"  无本地数据，先跑：history update --symbol {sym}")
            print(LINE)
            return
        sm = H.summarize(_main_code(sym))
        print(f"  {sym}    {sm['n']} 条   {sm['start']} → {sm['end']}")
        # ⚠ 具体合约只有上市以来的数据（实测 NI2612 205 条 vs NI0 2814 条），
        #   用户想看连续历史时得知道该换 NI0，否则会误判为"数据太少"。
        if any(ch.isdigit() for ch in sym) and not sym.endswith("0"):
            _base = "".join(ch for ch in sym if ch.isalpha())
            n0 = len(H.load(_base + "0") or [])
            if n0 > sm["n"]:
                print(f"  ⚠ {sym} 是具体合约，只有上市以来的 {sm['n']} 条；"
                      f"连续历史 {_base}0 有 {n0} 条"
                      f"  → ni.py history --do show --symbol {_base}")
        print(THIN)
        print(f"  最新收盘     {money(sm['last'])}")
        print(f"  ATR14        {money(sm['atr'])}  ({sm['atr_method']})")
        if sm["atr_pctile"]:
            p = sm["atr_pctile"]
            print(f"  波动率分位   {p['pct']*100:.0f}%  "
                  f"（历史 {money(p['min'])} ~ {money(p['max'])}，中位 {money(p['median'])}）")
        print(f"  日波动率     {pct2(sm['daily_vol'])}")
        print(f"  年化波动率   {pct2(sm['annual_vol'])}")
        print(f"  历史最大回撤 {pct2(sm['max_drawdown'])}")
        print(THIN)
        print("  最近 8 个交易日")
        print(f"  {'日期':<12}{'开':>10}{'高':>10}{'低':>10}{'收':>10}{'结算':>10}{'量':>10}")
        for r in rows[-8:]:
            print(f"  {r['date']:<12}{float(r['open']):>10,.0f}{float(r['high']):>10,.0f}"
                  f"{float(r['low']):>10,.0f}{float(r['close']):>10,.0f}"
                  f"{float(r['settle']):>10,.0f}{float(r['volume']):>10,.0f}")
        print(LINE)
        return


def _print_history_meta():
    """历史数据更新状态：哪些是全量建库、哪些是增量、上次更新时间"""
    import os
    import history as H
    import universe as U
    d = H.meta_of()
    if not d:
        print("  尚无更新记录。跑一次：ni.py history --do update")
        print("  （首次会自动全量建库，之后转为增量）")
        print(LINE)
        return
    print("  更新状态  全量=首次/强制重抓   建库=已建基线   增量=仅合并新数据")
    print(THIN)
    print(f"  {'数据':<10}{'模式':<5}{'条数':>7}  {'末条':<17}{'更新时间'}")
    print(THIN)
    keys = sorted(d.keys())
    for k in keys:
        r = d[k]
        mode = {"full": "全量", "base": "建库", "incr": "增量"}.get(
            r.get("last_mode", ""), r.get("last_mode", "—"))
        last = str(r.get('last', '—'))
        print(f"  {k:<10}{mode:<5}{r.get('rows', 0):>7}  "
              f"{last[:16]:<17}{r.get('updated_at', '—')}")
    print(THIN)
    # 本地有数据但没记录的（老文件，升级前抓的）
    have, miss = [], []
    for s in sorted(U.ALL.keys()):
        code = _main_code(s)
        n = len(H.load(code))
        if n:
            (have if code in d else miss).append((code, n))
    if miss:
        print(f"  ⚠ {len(miss)} 个品种有本地数据但无更新记录，"
              f"下次更新会为其建立基线：")
        print("    " + "、".join(f"{c}({n})" for c, n in miss[:8])
              + ("…" if len(miss) > 8 else ""))
    else:
        print(f"  ✓ {len(have)} 个品种均已建立基线")
    print(THIN)
    print("  首次：全量抓取并写入  之后：合并新数据，无变化则完全不写盘")
    print("  分钟线已改为合并累积（旧版每天覆盖，永远只有最后 1023 根）")
    print(LINE)


def _rebuild_atr():
    import json, os
    import history as H
    import universe as U
    from engine import DATA_DIR, now
    out = {}
    for sym in sorted(U.ALL.keys()):
        data = H.load(_main_code(sym))
        if not data:
            continue
        a14, n, m = H.atr(data, 14)
        a20, _, _ = H.atr(data, 20)
        a7, _, _ = H.atr(data, 7)
        px = float(data[-1]["close"])
        p = H.atr_percentile(data, 14)
        out[sym] = dict(atr14=a14, atr20=a20, atr7=a7, price=px,
                        atr_pct=a14 / px if px else 0, n=n, method=m,
                        start=data[0]["date"], end=data[-1]["date"],
                        pctile=p["pct"] if p else None, pctile_n=p["n"] if p else 0)
    db = dict(updated=now().strftime("%Y-%m-%d %H:%M"),
              source="新浪期货日线（连续合约）", method="Wilder ATR14",
              note="ATR 随时间变化，建议每月重算", data=out)
    path = os.path.join(DATA_DIR, "atr_real.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1)
    return f"已写入 {len(out)} 个品种的真实 ATR"


def _print_atr_table(a):
    import history as H
    import universe as U
    import market as M
    meta = M.atr_real_meta()
    print(f"  真实 ATR 库：{meta.get('updated','未生成')}  · {meta.get('method','')}")
    print(THIN)
    syms = [a.symbol.upper()] if a.symbol else sorted(U.ALL.keys())
    # ⚠ ATR 曾固定用 ,.1f —— 国债类 ATR 只有 0.026 量级，一律抹成 "0.0"，
    #   看着像数据缺失，实际是有效值（atr-compare 已改成自适应，此处未同步）。
    def _af(v):
        try:
            v = float(v)
        except Exception:
            return "—"
        if v == 0:
            return "0"
        a_ = abs(v)
        if a_ < 0.01:
            return f"{v:.4f}"
        if a_ < 1:
            return f"{v:.3f}"
        if a_ < 100:
            return f"{v:,.1f}"
        return f"{v:,.0f}"
    # ATR 库与日线库可能不同步（实测：库停在 09-19，日线已到 10-16，
    #   导致 atr 命令给 2,098.8 而 tech/levels 给 1,962，差 7%）
    _lag = ""
    try:
        import os as _os
        _p1 = _os.path.join("data", "atr_real.json")
        _p2 = _os.path.join("data", "history", "NI0.csv")
        if not _os.path.exists(_p2):
            _p2 = _os.path.join("data", "NI0.csv")
        if _os.path.exists(_p1) and _os.path.exists(_p2):
            import datetime as _dt
            _t1 = _dt.datetime.fromtimestamp(_os.path.getmtime(_p1))
            _t2 = _dt.datetime.fromtimestamp(_os.path.getmtime(_p2))
            _d = (_t2 - _t1).days
            if _d >= 3:
                _lag = (f"  ⚠ ATR 库落后日线库 {_d} 天 → 不同命令可能给出不同 ATR，"
                        f"跑 history --rebuild-atr 同步")
    except Exception:
        pass
    print(f"  {'品种':<14}{'现价':>11}{'ATR14':>11}{'占比':>8}{'分位':>7}{'样本':>7}  估算偏差")
    if _lag:
        print(_lag)
    bad = []
    # ⚠ 此前直接读 atr_real.json（落成静态库后就不再更新）：库停在 09-19 而日线
    #   已到 10-16，于是「atr 命令给 2,098.8、tech/levels 给 1,962」，差 7%，
    #   按哪个设止损都不一样。改为【优先用本地日线库实时算】，静态库只作兜底。
    _live_n = 0
    for s in syms:
        d = H.load(_main_code(s))
        r = None
        if d and len(d) >= 20:
            try:
                a14, n14, _m = H.atr(d, 14)
                px = float(d[-1]["close"])
                if a14 > 0 and px > 0:
                    _pp = H.atr_percentile(d, 14) or {}
                    r = dict(atr14=a14, price=px,
                             atr_pct=(a14 / px if px else 0), n=n14,
                             pctile=_pp.get("pct"))
                    _live_n += 1
            except Exception:
                r = None
        if r is None:
            r = M.atr_real(s)          # 无本地日线时兜底
        if not r:
            continue
        est = U.ALL[s]["atr_pct"]
        ratio = r["atr_pct"] / est if est else 0
        flag = ""
        if ratio >= 2.0:
            flag = "⚠ 严重偏窄"
            bad.append((s, ratio))
        elif ratio >= 1.4:
            flag = "偏窄"
        elif ratio <= 0.7:
            flag = "偏宽"
        pct_ = f"{r['pctile']*100:.0f}%" if r.get("pctile") is not None else "-"
        print(f"  {U.ALL[s]['name']}({s}) {r['price']:>9,.1f}{_af(r['atr14']):>11}"
              f"{r['atr_pct']*100:>7.2f}%{pct_:>7}{r['n']:>7}  {ratio:>5.2f} {flag}")
    if _live_n:
        print(f"  （{_live_n} 个品种的 ATR 与现价由本地日线库实时计算，"
              f"与 tech / levels / atr 命令同源）")
    print(THIN)
    if bad:
        print(f"  ⚠ {len(bad)} 个品种估算偏差 ≥2 倍，用估算值会严重低估风险")
    print("  分位：ATR 在自身历史分布中的位置，高=当前波动大，止损应放宽")
    print(LINE)


# ------------------------------------------------------------------ 合约月份
def cmd_contract(a):
    import history as H
    import universe as U
    import contract as CT
    sym = a.symbol.upper()

    # ---- 指定了具体月份（NI2612 / 沪镍2612）→ 单合约详情 ----
    if sym not in U.ALL:
        d = CT.describe(sym, refresh=a.refresh, style=a.style)
        if not d.get("ok"):
            print(LINE)
            print(f"  {d.get('msg')}")
            print(THIN)
            print("  用法：contract --symbol NI2612    或   --symbol 沪镍2612")
            print("       contract --symbol NI        查看该品种全部活跃月份")
            print(LINE)
            return
        print(LINE)
        print(f"  合约详情   {d['code']}  {d.get('name')}  {d['month']}")
        print(THIN)
        print(f"  最新价      {money(d['last'])}")
        print(f"  昨结算      {money(d['prev_settle'])}")
        if d.get("bid"):
            print(f"  买卖盘      {money(d['bid'])} / {money(d['ask'])}   "
                  f"价差 {money(d['spread'] or 0)}")
        print(f"  持仓量      {d['oi']:,.0f}")
        print(f"  成交量      {d['volume']:,.0f}")
        print(THIN)
        if d.get("expiry"):
            print(f"  最后交易日  {d['expiry']}   距 {d['days_left']} 天")
        at = d.get("atr") or {}
        if at.get("ok"):
            print(f"  本合约 ATR  {money(at['atr'])}  "
                  f"（{at['n']} 根，{at['src']}，{at['method']}）")
            if at.get("daily_atr"):
                print(f"  日线 ATR    {money(at['daily_atr'])}")
            if at.get("atr_pct"):
                print(f"  占价格      {at['atr_pct']:.2f}%")
        else:
            print(f"  ATR        不可用（{at.get('err')}）")
        liq = d["liquidity"]
        print(THIN)
        print(f"  流动性      {liq['level']}   止损放宽 ×{liq['mult']:.2f}")
        print(f"              {liq['note']}")
        adj = CT.adjusted_atr(d, a.style)
        if adj:
            print(THIN)
            print(f"  建议用 ATR  {money(adj['raw'])} × {adj['mult']:.2f} = "
                  f"{money(adj['adjusted'])}")
            print(f"              {adj['note']}")
        if d["warnings"]:
            print(THIN)
            for w in d["warnings"]:
                print(f"  {w}")
        print(THIN)
        print(f"  直接出计划：plan --symbol {d['code']} --style {a.style}")
        print(LINE)
        return

    # ---- 只给了品种 → 列出全部活跃月份（供挑选）----
    print(LINE)
    print(f"  全部活跃月份   {U.ALL[sym]['name']}({sym})")
    print(THIN)
    print(f"  真实合约月份   {U.ALL[sym]['name']}({sym})  · {U.ALL[sym]['exch']}")
    print(THIN)
    if a.refresh or not H.load_contracts(sym):
        print("  探测活跃合约（按持仓量排序）…")
        cs = H.probe_contracts(sym, timeout=a.timeout)
        if not cs:
            print("  未探测到活跃合约")
            print(LINE)
            return
        H.save_contracts(sym, cs)
    else:
        cs = H.load_contracts(sym)
        print(f"  （本地缓存，{len(cs)} 个；加 --refresh 重新探测）")
    print(THIN)
    print(f"  {'合约':<10}{'名称':<14}{'现价':>11}{'持仓量':>12}{'成交量':>12}  标记")
    for i, c in enumerate(cs[:8]):
        tag = "★主力" if i == 0 else ("次主力" if i == 1 else "")
        print(f"  {c['code']:<10}{c['name']:<14}{c['last']:>11,.1f}"
              f"{c['oi']:>12,.0f}{c['volume']:>12,.0f}  {tag}")
    # 到期日表
    ex = H.expiry_info(sym) if a.expiry else None
    if ex and ex.get("contracts"):
        print(THIN)
        print(f"  {'合约':<10}{'最后交易日':>12}{'剩余天数':>9}{'持仓量':>12}  状态")
        for c in ex["contracts"]:
            flag = "★主力" if c["is_main"] else ""
            warn = ""
            if c["days"] <= 0:
                warn = "⚠已到期"
            elif c["days"] <= 10:
                warn = "⚠临近交割"
            elif c["days"] <= 30:
                warn = "自然人需移仓"
            print(f"  {c['code']:<10}{c['expiry']:>12}{c['days']:>9}"
                  f"{c['oi']:>12,.0f}  {flag}{warn}")
        print("  （到期日为规则推算，个别品种有差异，以交易所公告为准）")
    print(THIN)
    r = H.roll_analysis(sym, cs)
    if r:
        if r.get("excluded"):
            print(f"  已排除流动性枯竭合约：{', '.join(r['excluded'][:6])}"
                  f"{'…' if len(r['excluded']) > 6 else ''}")
        print(f"  主力合约     {r['main']['code']}  持仓 {r['main']['oi']:,.0f}")
        print(f"  近月 {r['near']['code']} {r['near']['last']:,.1f}  →  "
              f"远月 {r['far']['code']} {r['far']['last']:,.1f}")
        print(f"  远近月价差   {r['diff']:+,.1f}  ({r['pct']*100:+.2f}%)")
        print(THIN)
        print(f"  {r['note']}")
        print(THIN)
        print("  移仓提示")
        print("    - 当次主力持仓量接近主力时（通常 >70%）即临近换月，应提前移仓")
        print("    - 自然人不能进入交割月，需在最后交易日前平仓")
        print("    - 展期成本是持有型策略的隐性损耗，回测若不含它会高估收益")
    print(THIN)
    print("  ⚠ 连续合约（如 NI0）是拼接数据，换月处有跳变，回测会失真；")
    print("    实盘与移仓分析请用真实月份合约。")
    print(LINE)

def _screener_legacy(a):
    """
    旧版筛选引擎（analytics.screen）：按风险预算反推手数，输出更细。
    默认引擎是 tools.screener（按颗粒度评级）。加 --legacy 切换到这里。
    """
    import analytics
    import market
    print(LINE)
    print(f"  全品种适配性筛选（旧引擎）  账户 {money(a.equity)} 元 · "
          f"{E.STYLES[a.style]['name']}")
    print(THIN)
    pm = {}
    if getattr(a, "live", False):
        qs = market.fetch_all()
        pm = {k: v["last"] for k, v in qs.items() if v.get("ok")}
        if pm:
            for k, v in pm.items():
                market.cache_price(k, v)
            print(f"  （已用实时价更新 {len(pm)} 个品种）")
    rows = analytics.screen(a.equity, a.style, pm or None,
                            sectors=a.sector.split(",") if a.sector else None,
                            max_notional_x=a.max_nx)
    if not rows:
        print("  无数据。先运行 quote 或加 --live 获取行情")
        print(LINE)
        return
    sm = analytics.screen_summary(rows)
    print(f"  共 {sm['total']} 个品种：友好 {sm['friendly']} · 可接受 {sm['ok']} · "
          f"勉强 {sm['marginal']} · 不适合 {sm['bad']}")
    print(THIN)
    print(f"  {'品种':<8}{'板块':<7}{'手数':>4}  {'约束':<8}{'持仓名义':>10}{'倍':>5}"
          f"{'占用':>7}{'风险':>7}{'停板':>7}  评级")
    for r in rows[:a.top]:
        mark = {"友好": "★", "可接受": "·", "勉强": "!", "不适合": "✕"}.get(r["grade"], " ")
        print(f"  {mark}{r['name']:<7}{r['sector']:<7}{r['qty']:>4}  {r['bind']:<8}"
              f"{money(r['pos_notional']):>10}{r['pos_notional_x']:>5.2f}"
              f"{r['pos_margin_pct']*100:>6.1f}%{r['pos_risk_pct']*100:>6.1f}%"
              f"{r['pos_limit_pct']*100:>6.1f}%  {r['grade']}")
    if len(rows) > a.top:
        print(f"  … 另有 {len(rows)-a.top} 个品种（用 --top 调整）")
    print(THIN)
    print("  口径：手数 = min(风险预算, 名义敞口 ≤%.1f×, 保证金 ≤30%%，品种上限)" % a.max_nx)
    print("        停板 = 建议手数下 1 个停板的损失；评级看极端情景杀伤与颗粒度")
    print(THIN)
    best = [r for r in rows if r["grade"] in ("友好", "可接受")][:5]
    if best:
        print(f"  对 {E.equity_label(a.equity)}账户相对友好的品种（停板损失小、可分批）")
        for r in best:
            print(f"    {r['name']} {r['qty']}手：名义 {r['pos_notional_x']:.2f}×，"
                  f"风险 {r['pos_risk_pct']*100:.1f}%，停板 {r['pos_limit_pct']*100:.1f}%")
    print(LINE)

def cmd_spread(a):
    import tools
    A_, B_ = a.pair.split("-")
    r = tools.spread_plan(A_.upper(), B_.upper(), a.style, a.equity, a.ratio_a, a.ratio_b)
    print(LINE)
    print(f"  价差交易风控   {r['name_a']} / {r['name_b']}   "
          f"{r['ratio'][0]}:{r['ratio'][1]} 手")
    print(THIN)
    print(f"  相关性         {r['rho']:.2f}   （{r.get('rho_src','经验')}值）")
    _psa = r.get("px_src_a")
    _psb = r.get("px_src_b")
    if _psa or _psb:
        print(f"  价格来源       A腿 {_psa or '—'}；B腿 {_psb or '—'}")
        if any(str(x).startswith("静态") for x in (_psa, _psb)):
            print("  ⚠ 有腿用的是静态参考价，名义/保证金/停板损失会失真")
    print(f"  A腿名义        {money(r['notional_a'])} 元")
    print(f"  B腿名义        {money(r['notional_b'])} 元")
    print(f"  建议对冲手数比 {r['hedge_ratio']:.2f}  （按波动率中性）")
    print(THIN)
    print(f"  价差日波动(σ)  {money(r['sigma'])} 元  = 账户 {r['sigma_pct']*100:.2f}%")
    if r.get("sigma_stress"):
        sp = r["sigma_stress"] / a.equity
        print(f"  压力情景 σ     {money(r['sigma_stress'])} 元  = 账户 {sp*100:.2f}%  "
              f"（动荡期相关性 {r.get('rho_stress', r['rho']):.2f}）")
    print(f"  建议止损       {money(r['stop_amt'])} 元  = 账户 {r['stop_pct']*100:.2f}%  (2σ)")
    print(f"  双边保证金     {money(r['margin'])} 元  = 账户 {r['margin_pct']*100:.1f}%")
    # ⚠ 双边保证金超过账户全部权益时（NI/SS 实测 109.1%），这套价差在
    #   该账户规模下根本开不出来。之前只作为普通数值列出，结论里才轻描淡写
    #   一句"需降手数"，容易被忽略。
    if r.get("margin_pct", 0) > 1.0:
        print("  ⛔ 双边保证金已超过账户全部权益 —— 该账户规模下开不出这套价差，"
              "以下止损/目标仅作参考")
    print(f"  双边停板极端   {money(r['worst'])} 元  = 账户 {r['worst_pct']*100:.1f}%")
    print(THIN)
    print(f"  {r['note']}")
    print(THIN)
    print("  提示")
    print("    - 价差 ≠ 无风险：两腿可能同时停板（双边停板损失见上）")
    print("    - 实测：动荡期相关性普遍上升（2346 对中 7/7 主要配对均上升）")
    print("      对『做多价差』有利（价差更稳），但盈利空间也同步收窄")
    print("    - ⚠ 真实相关性通常低于经验值（84% 的配对），")
    print("      即对冲效果比预想的弱、价差波动比预想的大")
    print("    - 移仓月两腿不同步、保证金双边收取（部分所有组合保证金优惠）")
    print(LINE)


def _match_position(sym):
    """按合约代码或品种代码匹配当前持仓；命中返回持仓 dict，否则 None。

    ⚠ breakeven 原本完全不看持仓：--side 默认 long、--price 为空时
      退到 U.REF_PRICE（源码里写死的静态值），于是用户持 NI2612 空单
      @122,060，命令却按【做多 @123,460】算 —— 方向反、价位差 1,400 元。
    """
    s = (sym or "").strip().upper()
    if not s:
        return None
    try:
        pos = E.load_positions()
    except Exception:
        return None
    for p in pos or []:
        c = (p.get("contract") or "").strip().upper()
        b = (p.get("symbol") or "").strip().upper()
        if s and s in (c, b):
            return p
    return None


def _live_price_for(sym):
    """按【具体合约】优先取实时价；返回 (价格, 来源标签)，失败 (None, None)。"""
    import market
    s = (sym or "").strip().upper()
    if not s:
        return None, None
    try:
        import contract as CT
        q = CT.fetch_contract(s)
        if q.get("ok") and q.get("last"):
            return float(q["last"]), f"{s} 实时价"
    except Exception:
        pass
    base = s
    try:
        import contract as CT
        pr = CT.parse_code(s)
        if pr and pr.get("ok") and pr.get("base"):
            base = pr["base"]
    except Exception:
        pass
    for code, tag in ((s, f"{s} 实时价"), (base, f"{base} 实时价（连续合约）")):
        if not code:
            continue
        try:
            q = market.fetch_symbol(code)
            if q and q.get("ok") and q.get("last"):
                return float(q["last"]), tag
        except Exception:
            pass
    return None, None


def cmd_breakeven(a):
    import tools
    import universe as U
    if _resolve_symbol(a.symbol) is None:
        print(LINE)
        print("  盈亏平衡价（含手续费与滑点）")
        print(THIN)
        _bad_symbol_hint(a.symbol)
        return

    # ---------------------------------------------------------- 取价与方向
    # 优先级：显式 --price/--side  >  当前持仓  >  实时行情  >  内置参考价
    use_pos = not getattr(a, "no_position", False)
    p = _match_position(a.symbol) if use_pos else None
    side = (a.side or "").lower() or None
    px = a.price
    qty = a.qty
    src = None
    warns = []

    if p is not None:
        if side is None:
            side = p.get("side")
        if qty is None:
            try:
                qty = int(p.get("qty") or 1)
            except Exception:
                qty = 1
        if px is None:
            px = float(p.get("entry") or 0) or None
            src = (f"持仓 #{p.get('id')} "
                   f"{p.get('contract') or p.get('symbol')} 开仓价")
    if side is None:
        side = "long"
        if p is None:
            warns.append("未指定方向且无匹配持仓，已按【做多】计算；"
                         "你是空单的话加 --side short")
    if qty is None:
        qty = 1
    if px is None:
        px, src = _live_price_for(a.symbol)
    if px is None:
        base = E._contract_base(str(a.symbol).upper()) or str(a.symbol).upper()
        px = U.REF_PRICE.get(base) or 0
        src = f"{base} 内置参考价（非实时）"
        warns.append("实时价取不到，已回退【内置参考价】—— 这是源码里写死的"
                     "静态值，不随行情变动，仅供量级参考。"
                     "下单前请用 --price 传入真实成交价。")
        if not px:
            print(LINE)
            print("  盈亏平衡价（含手续费与滑点）")
            print(THIN)
            print("  取不到实时价，也没有内置参考价。请用 --price 指定入场价。")
            print(LINE)
            return

    r = tools.breakeven(a.symbol.upper(), side, px, qty, a.equity,
                        a.order_type, close_today=a.close_today)
    print(LINE)
    print(f"  盈亏平衡   {r['name']}  {'做多' if r['side']=='long' else '做空'} {r['qty']}手")
    print(THIN)
    print(f"  入场价       {money(r['px'])}")
    if src:
        print(f"  价格来源     {src}")
    if p is not None:
        print(f"  对齐持仓     #{p.get('id')} "
              f"{p.get('contract') or p.get('symbol')} "
              f"{'多' if p.get('side')=='long' else '空'} {p.get('qty')}手")
    print(f"  平衡价       {money(r['be_price'])}   （需向有利方向走 {r['be_delta']:,.1f} 元/{r.get('unit','吨')}）")
    print(THIN)
    print(f"  进场手续费   {r['fee_in']:>8,.0f} 元")
    print(f"  出场手续费   {r['fee_out']:>8,.0f} 元" + (f"  （平今 {a.close_today:.0f}×）" if a.close_today > 1 else ""))
    print(f"  进场滑点     {r['slip_in']:>8,.0f} 元")
    print(f"  出场滑点     {r['slip_out']:>8,.0f} 元")
    print(f"  合计摩擦     {r['total_cost']:>8,.0f} 元  = 账户 {r['cost_pct']*100:.3f}%")
    print(THIN)
    print(f"  需走出       {r['min_move_needed']}")
    print(f"  相当于       {r['atr_ratio']*100:.1f}% 的 ATR")
    print(THIN)
    print(f"  {r['note']}")
    for w in warns:
        print(THIN)
        print(f"  ⚠ {w}")
    print(LINE)


def _resolve_realized_rr(specified, equity=None):
    """
    盈亏比（avg_win / |avg_loss|）默认取实测统计。

    ⚠ 实测坑：kelly 的 --rr 此前默认写死 2.0，而你的真实盈亏比约 0.22
      —— 差 9 倍。同一胜率 0.757 下实测对比：
          rr=2.0  → 完整凯利 63.55%，分数凯利 15.89%（会建议单笔风险近 16%）
          rr=0.22 → 完整凯利 14.60%，分数凯利  3.65%
      不传 --rr 就会拿到前者那种荒谬结论。改为优先读实测，
      读不到才回落保守默认，并在来源里明确标注，避免把假设值当实测值。
    """
    if specified is not None:
        return float(specified), "指定值"
    try:
        import analytics as _an
        _rv = _an.review(equity or E.DEFAULT_EQUITY) or {}
        _n = int(_rv.get("n", 0) or 0)
        _aw = float(_rv.get("avg_win") or 0)
        _al = abs(float(_rv.get("avg_loss") or 0))
        if _n >= 10 and _al > 0 and _aw > 0:
            return _aw / _al, f"实测 {_n} 笔"
    except Exception:
        pass
    return 2.0, "假设值（样本不足 10 笔，请用 --rr 指定）"


def cmd_kelly(a):
    import tools
    import universe as U
    print(LINE)
    if a.symbol and _resolve_symbol(a.symbol) is None:
        print("  凯利仓位与期望值")
        print(THIN)
        _bad_symbol_hint(a.symbol)
        return
    stop_w, mult = 1.0, 1.0
    if a.symbol:
        sp = E.spec(a.symbol.upper(), U.REF_PRICE.get(a.symbol.upper()) or 0)
        st = E.STYLES[a.style]
        stop_w, mult = sp["atr"] * st["stop_mult"], sp["mult"]
    cap = None
    if a.symbol:
        try:
            cap = E.spec(a.symbol.upper(), U.REF_PRICE.get(a.symbol.upper()) or 0)["max_qty"]
        except Exception:
            cap = None
    _rr, _rr_src = _resolve_realized_rr(a.rr, a.equity)
    r = tools.kelly(a.winrate, _rr, a.equity, a.fraction, a.risk, stop_w, mult,
                    a.symbol.upper() if a.symbol else "", qty_cap=cap)
    print(LINE)
    print(f"  期望值与凯利仓位   胜率 {r['winrate']*100:.0f}% · 盈亏比 {r['rr']:.2f}:1  [{_rr_src}]")
    print(THIN)
    print(f"  每笔期望      {r['ev']:+.3f} R")
    print(f"  完整凯利      {r['full_kelly']*100:.2f}%  （理论最优单笔风险）")
    print(f"  分数凯利      {r['suggested_pct']:.2f}%  （{a.fraction*100:.0f}% 分数）")
    if a.symbol:
        print(f"  对应手数      {r['qty']} 手  {E.spec(a.symbol.upper(), U.REF_PRICE.get(a.symbol.upper()) or 0)['name']}")
    if r["n_lose_to_half"]:
        print(f"  连亏临界      {r['n_lose_to_half']:.0f} 笔本金减半")
    print(THIN)
    print(f"  {r['note']}")
    print(LINE)


def cmd_depth(a):
    import tools
    import market
    sym = a.symbol.upper()
    q = market.fetch_symbol(sym)
    if not q or not q.get("ok"):
        # ⚠ 实测坑：market.fetch_symbol 只认连续合约（NI），具体合约
        #   NI2612 直接查必然失败。而 contract/plan/tech 都做了归一化。
        #   这里补上：先归一化，再尝试用合约自身报价。
        base = _contract_base(sym)
        if base and base != sym:
            print(f"  ℹ {sym} 是具体合约，用合约自身报价计算盘口")
            info = E.contract_info(base + sym[len(base):], a.style) if hasattr(E, "contract_info") else None
            if info and info.get("ok"):
                q = {"ok": True, "last": info.get("last"), "bid": info.get("bid"),
                     "ask": info.get("ask"), "prev_settle": info.get("prevSettle")}
            else:
                q = market.fetch_symbol(base)
                if q and q.get("ok"):
                    print(f"    （合约报价取不到，回退连续合约 {base}）")
    if not q or not q.get("ok") or not (q.get("last") or q.get("price")):
        print(f"  行情抓取失败：{a.symbol}")
        print("  连续合约用：depth --symbol NI")
        return
    r = tools.depth_check(sym, q, a.style, a.equity)
    print(LINE)
    print("  盘口流动性与动态止损")
    if not r.get("ok"):
        print(THIN)
        print(f"  {r['msg']}")
        print(LINE)
        return
    print(THIN)
    print(f"  {r['name']}({r['symbol']})   最新 {money(r['px'])}")
    print(f"  买一 {money(r['bid'])}   卖一 {money(r['ask'])}")
    print(THIN)
    print(f"  买卖价差      {r['spread']:,.2f} 元 = {r['spread_ticks']:.1f} tick "
          f"= {r['spread_bp']:.1f} 基点   流动性【{r['level']}】")
    print(THIN)
    print(f"  基准止损      {money(r['base_stop'])} 元/单位  ({E.STYLES[a.style]['stop_mult']}×ATR)")
    print(f"  动态止损      {money(r['dyn_stop'])} 元/单位  （含价差缓冲 +{r['extra']:,.0f}）")
    print(f"  对应手数      {r['qty_dyn']} 手" + (f"（基准 {r['qty_base']} 手，因止损放宽而减少）"
                                                 if r["qty_dyn"] < r["qty_base"] else ""))
    if r["impact"]:
        print(f"  冲击成本      {r['impact']}")
    print(THIN)
    print(f"  {r['note']}")
    print(THIN)
    print("  说明：市价单即时成本 ≈ 价差/2；止损单在剧烈行情触发时滑点远大于此。")
    print("        盘口深度（挂单量）新浪接口不返回，此处用价差与成交量近似。")
    print(LINE)


# ------------------------------------------------------------------ 滑点建模
def cmd_slip(a):
    import slippage as SL
    print(LINE)
    print("  滑点建模（用真实成交记录校准）")
    print(THIN)

    if a.import_csv:
        n, msgs = SL.import_fills(a.import_csv)
        for m in msgs:
            print("  " + m)
        print(THIN)
    if a.add:
        # 格式: NI,buy,1,stop,123000,123010
        try:
            sym, side, qty, ot, plan, fill = [x.strip() for x in a.add.split(",")]
            r = SL.add_fill(sym.upper(), side, int(qty), ot, float(plan), float(fill),
                            session=a.session or "", note=a.note or "")
            sl = SL.slip_of(r)
            print(f"  已录入：{sym.upper()} {side} {qty}手 {ot} "
                  f"{plan} → {fill}   滑点 {sl['ticks']:+.1f} tick / {sl['amount']:+,.0f} 元")
        except Exception as e:
            print(f"  录入失败：{e}")
            print("  格式：--add 'NI,buy,1,stop,123000,123010'")
        print(THIN)

    rows = SL.load_fills()
    if not rows:
        print("  暂无成交记录")
        print(THIN)
        print("  录入方式")
        print("    1. 手工：slip --add 'NI,buy,1,stop,123000,123010'")
        print("    2. 导入：slip --import-csv 成交明细.csv")
        print("       CSV 需含：品种、方向、手数、计划价（信号价/触发价）、成交价")
        print("       可选列：日期、时间、订单类型(limit/market/stop/exit)、ATR、时段、备注")
        print(THIN)
        print("  为什么重要：止损单不会按触发价成交，滑点+跳空让实际亏损大于计划")
        print(LINE)
        return

    if a.calibrate:
        cfg = SL.calibrate(a.symbol.upper() if a.symbol else None)
        print("  已生成校准参数 → data/slip_model.json")
        print(THIN)
        for sym, d in cfg.items():
            for ot, v in d.items():
                flag = "✓已校准" if v["calibrated"] else f"样本不足(n={v['n']})"
                print(f"    {sym}/{ot:<7} 中位 {v['med_ticks']:.1f}tick ({v['med_atr']*100:.3f}%×ATR)  "
                      f"P90 {v['p90_ticks']:.1f}tick   {flag}")
        print(THIN)

    m = SL.model()
    print(f"  滑点分布（{len(rows)} 条记录）")
    print(THIN)
    print(f"  {'品种/类型':<14}{'笔数':<6}{'中位tick':<10}{'P90tick':<9}{'最差':<7}{'中位/ATR':<11}{'P90/ATR':<10}")
    for r in m:
        print(f"  {r['key'][0]}/{r['key'][1]:<9}{r['n']:<6}{r['med_ticks']:<10.1f}"
              f"{r['p90_ticks']:<9.1f}{r['worst_ticks']:<7.0f}{r['med_atr']:<11.4f}{r['p90_atr']:<10.4f}")
    print(THIN)
    print("  订单类型说明")
    for k, v in SL.ORDER_TYPES.items():
        print(f"    {k:<8} {v}")
    print(THIN)

    vc = SL.vol_correlation()
    if vc:
        print("  滑点集中度（按滑点大小分档）")
        print(THIN)
        for b in vc["bands"]:
            print(f"    {b['band']:<14} {b['n']:>3} 笔  均 {b['mean_ticks']:>5.1f} tick   "
                  f"占总滑点成本 {b['share_pct']:>5.1f}%")
        stt = vc["stat"]
        print(THIN)
        print(f"    不利滑点 {stt['adverse']}/{stt['total']} 笔（{stt['adverse_pct']:.0f}%），"
              f"累计成本 {money(stt['adverse_amt'])} 元")
        print(f"    价格改善 {stt['improved']} 笔，累计收益 {money(-stt['improved_amt'])} 元")
        if vc["bands"]:
            top = vc["bands"][-1]
            print(THIN)
            print(f"  ⚠ 关键洞察：最剧烈的 {top['n']} 笔（{top['n']/len(rows)*100:.0f}%）"
                  f"贡献了 {top['share_pct']:.0f}% 的滑点成本")
            print("    → 滑点在你最需要止损的时刻最大（尾部相关），不能用平均值规划风险")
    print(THIN)
    print("  预测当前止损单滑点")
    for sym in E.SPECS:
        for ot in ("stop", "market", "limit"):
            p = SL.predict(sym, ot, qty=1, level="p90")
            print(f"    {(_spec_or_none(sym) or {}).get('name', sym)}/{ot:<7} P90 滑点 {p['ticks']:>6.1f} tick "
                  f"= {money(p['amount']):>7} 元   {p['source']}")
    print(LINE)


def _resolve_symbol(raw, cmd_name=""):
    """把用户输入归一到品种代码；失败返回 None。

    ⚠ 同一类 bug 已修三处：E.spec() 对未收录代码抛 KeyError("未知品种")，
      而 kelly / breakeven / levels 都直接调用它、没做前置校验，
      于是 `ni.py kelly --symbol ZZZZ`、`breakeven --symbol ZZZZ`、
      `levels --symbol ZZZZ` 全部 Traceback 崩溃（实测复现）。
      统一在这里归一化 + 校验，各命令调用即可。
    """
    if not raw:
        return None
    up = str(raw).upper()
    base = E._contract_base(up) or up
    if base in U.ALL:
        return base
    if up in U.ALL:
        return up
    return None


def _bad_symbol_hint(raw, cmd_name=""):
    print(f"  未知品种：{raw}")
    print("  用 compare 查看全部品种，或 ni.py screener 筛选适合的品种")
    print(LINE)


# ------------------------------------------------------------------ 信号与真实回测
def cmd_levels(a):
    import signals
    print(LINE)
    print("  关键价位与信号检测")
    print(THIN)
    # ⚠ 曾用 E.SPECS[...] 直接读缓存 —— 传 NI2612 会 KeyError；
    #   且关键价位依赖连续合约历史（NI0 有 2795 根日线），
    #   具体合约（NI2612）只有 187 根、且无分钟线，直接算会得 ATR=0
    #   并误报"上方真空区"。故归一化到品种，并显式标注口径。
    _lv_raw = a.symbol.upper()
    _lv_sym = E._contract_base(_lv_raw) or _lv_raw
    _is_contract = (_lv_sym != _lv_raw)
    # ⚠ 未知品种此前直接崩：nearest_levels 内部 E.spec(sym) 对未收录代码
    #   抛 KeyError("未知品种")，一路冒到顶层 → Traceback。
    #   实测 ni.py levels --symbol ZZZZ 必崩。这里前置校验，友好提示。
    if _lv_sym not in U.ALL:
        print(f"  未知品种：{a.symbol}"
              + (f"（归一化后 {_lv_sym} 仍不在品种库）" if _is_contract else ""))
        print("  用 compare 查看全部品种，或 ni.py screener 筛选适合的品种")
        print(LINE)
        return
    nl = signals.nearest_levels(_lv_sym, price=a.price)
    sp = E.spec(_lv_sym, nl["px"], style=getattr(a, "style", None))
    print(f"  {sp['name']}  现价 {money(nl['px'])}   ATR {nl['atr']:,.0f} 元/吨")
    print(f"                 来源：{nl['atr_src']}   样本 {nl['sample']} 个交易日")
    _px_src = nl.get("px_src") or ""
    if nl.get("px_date"):
        print(f"                 价位基准：{_px_src}")
    if "内置参考价" in _px_src:
        print("  ⚠ 现价回退到【内置参考价】——这是源码里写死的静态值，不随行情变动。")
        print("    距离百分比仅供量级参考；请用 --price 传入真实价，或先跑")
        print("    ni.py history --do update --symbol <品种> 更新历史数据。")
    if _is_contract:
        print(THIN)
        print(f"  ⚠ 输入是具体合约 {_lv_raw}，但关键价位/信号基于【连续合约 "
              f"{_lv_sym}0】的 {nl['sample']} 根日线计算")
        print(f"    具体合约上市时间短、历史不足，且两者价格不同"
              f"（NI2612 与 NI 主力有价差）")
        print(f"    用法：用这里的【相对位置】（距支撑/阻力百分之几）指导具体合约，")
        print(f"          绝对价位请按合约自身报价换算，不要直接照搬。")
    print(THIN)
    print("  上方阻力")
    print("    价位          位置        距离      来源")
    for x in nl["above"]:
        print(f"    {x['name']:<12} {money(x['px']):>9}   +{x['dist_pct']:>5.2f}%   {x['src']}")
    if len(nl["above"]) <= 1:
        print("    （现价已站上几乎所有计算出的阻力位，上方转为真空区——"
              "目标位没有参考，此时更依赖移动止损而非固定目标）")
    print("  下方支撑")
    for x in nl["below"]:
        print(f"    {x['name']:<12} {money(x['px']):>9}   {x['dist_pct']:>6.2f}%   {x['src']}")
    print(THIN)
    print("  信号")
    if not nl["signals"]:
        print("    无（样本不足或处于区间中部）")
    for name, side, why in nl["signals"]:
        mark = "多" if side == "多" else ("空" if side == "空" else "—")
        print(f"    [{mark}] {name}  —  {why}")
    print(THIN)
    print("  用法：止损应设在关键位之外（如支撑下方 0.3×ATR），"
          "目标设在下一个阻力之内（留缓冲）")
    print(LINE)


def cmd_btreal(a):
    import signals
    r = signals.backtest_real(a.symbol.upper(), a.strategy, a.n, a.equity, a.style, a.rr)
    print(LINE)
    _sp = _spec_or_none(a.symbol)
    if _sp is None:
        _die_unknown_symbol(a.symbol); return
    print(f"  真实历史回测  {_sp['name']}  "
          f"策略 {a.strategy}  周期 {a.n}")
    if not r.get("ok"):
        print(THIN)
        print("  " + r["msg"])
        print(LINE)
        return
    pf = f"{r['pf']:.2f}" if r["pf"] != float("inf") else "∞"
    print(THIN)
    print(f"  样本       {r['bars']} 个交易日   产生 {r['count']} 笔交易")
    print(f"  滑点假设   {r.get('slip_src','—')}")
    print(f"  胜率       {r['winrate']*100:.1f}%  （盈 {r['wins']} / 亏 {r['losses']}）")
    print(f"  净利润     {money(r['net'])} 元  ({r['net']/a.equity*100:+.2f}%)")
    print(f"  盈利因子   {pf}")
    print(f"  平均盈/亏  {money(r['avg_win'])} / {money(r['avg_loss'])} 元")
    print(f"  最大单笔   盈 {money(r['best'])} / 亏 {money(r['worst'])} 元")
    print(f"  最大回撤   {money(r['max_dd'])} 元  ({r['max_dd_pct']*100:.2f}%)")
    print(THIN)
    print("  交易明细")
    print("    入场日      出场日      方向  入场价    出场价    盈亏      了结")
    for t in r["trades"][-20:]:
        print(f"    {t['entry_date']}  {t['exit_date']}  "
              f"{'多' if t['side']=='long' else '空'}  {money(t['entry']):>8}  "
              f"{money(t['exit']):>8}  {money(t['pnl']):>8}  {t['reason']}")
    print(THIN)
    warn = []
    if r["count"] < 20:
        warn.append(f"仅 {r['count']} 笔交易，统计意义弱，不足以判断策略优劣")
    if r["worst"] < -a.equity * 0.03:
        warn.append(f"最大单笔亏损超过账户 3%（{money(r['worst'])}）→ 出现跳空或止损宽度被放大")
    if r["max_dd_pct"] > 0.15:
        warn.append(f"最大回撤 {r['max_dd_pct']*100:.1f}% 偏高 → 该参数下手数过重")
    if warn:
        print("  ⚠ 注意")
        for w in warn:
            print("    - " + w)
    else:
        print("  ✓ 未发现明显异常")
    print(LINE)


def cmd_optimize(a):
    import signals
    print(LINE)
    _sp = _spec_or_none(a.symbol)
    if _sp is None:
        _die_unknown_symbol(a.symbol); return
    print(f"  参数寻优  {_sp['name']}  "
          f"（策略 × 周期网格搜索，按盈利因子排序）")
    print(THIN)
    rows = signals.optimize(a.symbol.upper(), equity=a.equity)
    if not rows:
        print("  样本不足，无法寻优。请用 atr --import-csv 导入历史数据")
        print(LINE)
        return
    # ⚠ 之前只显示 n（= slow 或 donchian 的 n），fast / k / atr_filt 全被藏掉：
    #   atr_chan 20 出现 3 行（k=1.5/2.0/2.5）、ma_cross 30 出现 4 行，
    #   看着像重复，其实是不同参数。这里把完整参数打出来。
    # ⚠ 参数字段曾写 {ps:<16}，而 "atr_filt=0.0,fast=20,slow=60" 有 28 字符，
    #   超出后紧贴笔数渲染成 "slow=6059" —— 看着像 slow=6059 的怪参数，
    #   实际是 slow=60 加上 59 笔。加宽到 32 并强制分隔。
    print(f"  {'策略':<10}{'参数':<32}{'笔数':>5}  {'胜率':>6}  {'净利':>11}  {'PF':>6}  {'回撤':>7}")
    for r in rows:
        pf = f"{r['pf']:.2f}" if r["pf"] != float("inf") else "∞"
        p = r.get("params") or {}
        if p:
            ps = ",".join(f"{k}={v}" for k, v in sorted(p.items()))
        else:
            ps = f"n={r['n']}"
        if len(ps) > 31:
            ps = ps[:28] + "..."
        dd = r.get("max_dd_pct", 0) or 0
        # -97% 回撤 = 账户中途几乎归零，与 -30% 不是一个量级，必须单独标出
        if dd >= 0.80:
            flag = " ⛔爆仓级"
        elif dd >= 0.50:
            flag = " ⛔高危"
        elif dd >= 0.30:
            flag = " ⚠"
        else:
            flag = ""
        print(f"  {r['strategy']:<10}{ps:<32}{r['count']:>5}  {r['winrate']*100:>5.1f}%  "
              f"{money(r['net']):>11}  {pf:>6}  {dd*100:>6.1f}%{flag}")
    print(THIN)
    best = rows[0]
    print(f"  最优：{best['strategy']} / 参数 {best.get('params') or best['n']}  "
          f"PF {best['pf']:.2f}" if best["pf"] != float("inf") else "PF ∞"
          f"净 {money(best['net'])} 元")
    # ⚠ 按 PF 排序会把回撤 -97%（等于爆仓）的组合排到前列：
    #   atr_chan 净利 54,477 看着最好，实际中途账户几乎归零。
    _bad = [r for r in rows if (r.get("max_dd_pct") or 0) >= 0.30]
    if _bad:
        print(f"  ⚠ 有 {len(_bad)} 个组合最大回撤 ≥30%（含 PF 靠前的）"
              f"—— 回撤 30% 以上实盘很难扛住，不能只看 PF 和净利")
    print(THIN)
    print("  ⚠ 过拟合警告")
    print(f"    - 共搜索 {len(rows)} 个组合，等于给了自己 {len(rows)} 次撞运气的机会")
    print(f"    - 最优组合 {best['count']} 笔交易，样本越小越可能是运气而非优势")
    print("    - 网格搜索选出的最优参数，在样本外通常显著退化，不宜直接用于实盘")
    print("    - 正确用法：看策略族（哪类策略整体为正），而非单个最优参数点")
    print(THIN)
    print("  📌 实测证据（沪镍 donchian，同一套数据）")
    print("    · 样本内最优的 4 个品种（RB .328 / CU .302 / TA .300 / AU .288）")
    print("      样本外平均 -0.019R —— 全部退化，CU 从 +0.302 变 -0.116")
    print("    · 样本内最不起眼的沪镍（+0.134）样本外反而是 +0.213R")
    print("    · 8 个品种里 6 个样本外退化，平均衰减 125%")
    print(THIN)
    print("  建议流程（缺一不可）")
    print("    1) ni.py signif  --symbol X    检验是否优于随机入场")
    print("    2) ni.py signal --enable --do wf --symbol X   样本外是否稳定")
    print("    3) 两项都过，才考虑小仓试运行")
    print(LINE)


def cmd_import_pos(a):
    import signals
    print(LINE)
    print("  导入持仓 CSV")
    print(THIN)
    if not os.path.exists(a.path):
        print(f"  文件不存在：{a.path}")
        print(LINE)
        return
    n, msgs = signals.import_positions(a.path, equity=a.equity)
    print(f"  成功导入 {n} 笔持仓")
    if msgs:
        print(THIN)
        print("  处理提示")
        for m in msgs[:15]:
            print("    - " + m)
    print(THIN)
    print("  支持的列名（自动识别，中英文均可）")
    print("    必填：symbol/品种/代码、qty/手数/数量、entry/开仓价/成本价")
    print("    选填：side/方向/买卖、stop/止损价、target/目标价")
    print("  缺止损或目标时，会按 1.8×ATR 与 2×ATR 自动补齐")
    print(LINE)
    if n:
        cmd_portfolio(argparse.Namespace(equity=a.equity))


# ------------------------------------------------------------------ 结算单导入
def cmd_statement(a):
    import statement as ST
    print(LINE)
    print("  期货公司结算单导入")
    print(THIN)
    if not os.path.exists(a.path):
        print(f"  文件不存在：{a.path}")
        print(LINE)
        return
    try:
        r = ST.parse(a.path)
    except Exception as e:
        print(f"  解析失败：{type(e).__name__}: {e}")
        print(LINE)
        return
    print(f"  识别到 {r['n_tables']} 张表：{[t[0] for t in r['tables']]}")
    print(THIN)
    if r["fund"]:
        print("  资金状况")
        for k, v in r["fund"].items():
            print(f"    {k:<10} {v:>14,.2f}")
        print(THIN)
    print(f"  持仓 {len(r['positions'])} 条")
    for p in r["positions"]:
        sd = "多" if p["side"] == "long" else "空"
        # ⚠ 原始解析记录的 entry/qty 可能是 None（空表、合计行、缺列），
        #   直接 :,.0f 会 TypeError 崩溃
        _e = p.get("entry")
        _q = p.get("qty")
        print(f"    {p.get('symbol') or '?'} {(p.get('contract') or ''):<5} {sd} "
              f"{_q if _q else '?'}手 @{f'{_e:,.0f}' if _e else '—'}"
              + (f"  浮盈亏 {p['pnl']:+,.0f}" if p.get("pnl") is not None else ""))
    print(THIN)
    print(f"  成交 {len(r['trades'])} 笔")
    for t in r["trades"][:10]:
        print(f"    {t['symbol']} {t['side']} {t['qty']}手 @{t['price']:,.0f}"
              + (f"  费 {t['fee']}" if t.get("fee") is not None else "")
              + (f"  {t['time']}" if t.get("time") else ""))
    if not r["positions"] and not r["trades"]:
        print(THIN)
        print("  ⚠ 未解析出任何持仓或成交 —— 各家期货公司表头措辞差异很大")
        print("    本模块用关键词模糊匹配定位表头。它实际看到的表头是：")
        for title, heads in r["tables"]:
            print(f"      【{title}】{heads}")
        print("    请对照上面的 FIELD_KEYWORDS 补关键词，或转成 CSV 后手工指定列。")
        print(LINE)
        return
    # 写入持仓
    if a.apply and r["positions"]:
        import engine as E
        rows, msgs = ST.to_position_rows(r, a.equity)
        # ⚠ 旧代码里 --replace 名存实亡：无论加不加都是整体覆盖
        #   （save_positions(saved) 直接替换整表，ID 从 1 重排）。
        #   默认导入本该是安全的追加，否则每天导一次结算单就把昨天的
        #   手工持仓清掉了。现在按语义区分：
        #     --replace  覆盖（换机还原 / 以结算单为准）
        #     默认        追加（ID 接续，保留现有持仓）
        exist = E.load_positions()
        if a.replace:
            base = []
            start = 1
            if exist:
                print(THIN)
                print(f"  --replace：已清空原有 {len(exist)} 条持仓")
        else:
            base = list(exist)
            start = (max((x.get("id") or 0) for x in exist) + 1) if exist else 1
            if exist:
                print(THIN)
                print(f"  已有 {len(exist)} 条持仓，追加写入（新 ID 从 #{start} 起）")
        saved = list(base)
        for i, p in enumerate(rows, start):
            saved.append(dict(id=i, opened=p.get("opened", ""), symbol=p["symbol"],
                              style=p["style"], side=p["side"], entry=p["entry"],
                              qty=p["qty"], stop=p["stop"], target=p["target"],
                              atr=p["atr"], note=p["note"], deadline=p["deadline"],
                              contract=p.get("contract") or "",
                              opened_price=p.get("entry")))
        E.save_positions(saved)
        print(THIN)
        print(f"  已写入 {len(saved)} 条持仓")
        if msgs:
            print(THIN)
            print("  补齐说明（结算单通常不含止损/目标）")
            for m in msgs[:12]:
                print("    - " + m)
        print(THIN)
        print("  ⚠ 结算单不含你的止损/目标，已用 1.8×ATR 与 2×ATR 补齐 ——")
        print("    这只是占位值，务必用 open 命令按你的实际计划修正")
        # 结算单的成交明细是【直接写 trades.json】的，不走 add_trade，
        # 所以权益不会自动滚动 —— 这里补一次校正。
        _eq, _old = E.recalc_equity()
        if abs(_eq - _old) > 1e-6:
            print(THIN)
            print(f"  账户权益已同步 {money(_old)} → {money(_eq)} 元"
                  f"（结算单成交盈亏 {money(_eq - _old)} 元）")
        cmd_portfolio(argparse.Namespace(equity=a.equity))
    else:
        print(THIN)
        print("  以上为解析预览。加 --apply 写入持仓（--replace 覆盖）。")
        print(LINE)


# ------------------------------------------------------------------ 同步腾讯文档
def build_report_md(equity):
    import analytics
    import market
    rv = analytics.review(equity)
    st = E.stats(equity)
    pr, adv = E.portfolio_advice(equity)
    quotes = market.fetch_all()
    an = market.analyze_sectors(quotes) if quotes else None
    t = E.now().strftime("%Y-%m-%d %H:%M")
    L = []
    A = L.append
    A(f"# 沪镍交易风控 · 状态报告")
    A("")
    A(f"> 生成时间 {t}（Asia/Shanghai） · 账户权益 {money(equity)} 元 · "
      f"由沪镍交易风控系统自动生成")
    A("")
    if st["halted"]:
        A("## ⛔ 熔断状态")
        A("")
        for b in st["breaches"]:
            A(f"- {b}")
        A("")
    A("## 一、账户状态")
    A("")
    A("| 周期 | 盈亏(元) | 占账户 |")
    A("|---|---|---|")
    A(f"| 当日 | {st['day']:,.0f} | {st['day']/equity*100:+.2f}% |")
    A(f"| 近7日 | {st['week']:,.0f} | {st['week']/equity*100:+.2f}% |")
    A(f"| 当月 | {st['month']:,.0f} | {st['month']/equity*100:+.2f}% |")
    A("")
    A(f"连续亏损 {st['consec_loss']} 笔 · 违规 {st['violations']} 次 · "
      f"已记录 {st['n']} 笔交易")
    A("")
    A("## 二、实时行情与联动")
    A("")
    if quotes:
        A("| 品种 | 板块 | 最新价 | 涨跌 |")
        A("|---|---|---|---|")
        for sym in sorted(quotes, key=lambda k: -(an["chg"].get(k, 0) if an else 0)):
            if sym not in U.ALL:
                continue
            q = quotes[sym]
            chg = an["chg"].get(sym, 0) if an else 0
            v = U.ALL[sym]
            mark = "**" if sym == "NI" else ""
            A(f"| {mark}{v['name']}{mark} | {v['sector']} | {q['last']:,.2f} | {chg:+.2f}% |")
        A("")
        if an:
            for sc in an["sectors"]:
                A(f"- {sc['name']}板块：均 {sc['avg']:+.2f}%，{sc['up']}涨/{sc['dn']}跌，{sc['strength']}")
            A("")
            if an["alerts"]:
                A("**联动预警**")
                A("")
                for al in an["alerts"]:
                    A(f"- {al}")
                A("")
    else:
        A("行情抓取失败。")
        A("")
    A("## 三、当前持仓")
    A("")
    if pr["n"]:
        A("| 品种 | 方向 | 手数 | 入场 | 止损 | 目标 | 名义价值 |")
        A("|---|---|---|---|---|---|---|")
        for r in pr["rows"]:
            p0 = next((p for p in E.load_positions()
                       if p.get("symbol") == r["symbol"]), {}) or {}
            # ⚠ 持仓若缺 stop/target（旧记录或手工编辑），直接索引会让整个
            #   sync 报告崩溃。缺字段显示"—"，比整条命令挂掉好。
            _fmt = lambda v: f"{v:,.0f}" if isinstance(v, (int, float)) else "—"
            A(f"| {r['name']} | {'多' if r['side']=='long' else '空'} | {r['qty']} | "
              f"{_fmt(p0.get('entry'))} | {_fmt(p0.get('stop'))} | "
              f"{_fmt(p0.get('target'))} | "
              f"{money(r['notional'])} |")
        A("")
        A(f"名义敞口 {pr['notional_x']:.2f}× 账户 · 等效净敞口 {pr['eff_x']:.2f}× · "
          f"总保证金占用 {pr['margin_pct']*100:.1f}%")
        A("")
        A("**组合建议**")
        A("")
        for x in adv:
            A(f"- {x}")
    else:
        A("当前无持仓。")
    A("")
    A("## 四、交易复盘")
    A("")
    if rv["n"]:
        pf = f"{rv['pf']:.2f}" if rv["pf"] != float("inf") else "∞"
        A("| 指标 | 数值 |")
        A("|---|---|")
        A(f"| 交易笔数 | {rv['n']} |")
        A(f"| 胜率 | {rv['winrate']*100:.1f}% |")
        A(f"| 净利润 | {rv['net']:,.0f} 元（{rv['net']/equity*100:+.2f}%） |")
        A(f"| 盈利因子 | {pf} |")
        A(f"| 最大回撤 | {rv['max_dd_pct']*100:.2f}% |")
        A(f"| 最长连亏 | {rv['max_lose_streak']} 笔 |")
        A(f"| 违规次数 | {rv['violations']} |")
        A("")
        A("### 交易明细")
        A("")
        A("| 时间 | 品种 | 方向 | 入场 | 出场 | 手数 | 盈亏 | 备注 |")
        A("|---|---|---|---|---|---|---|---|")
        for x in E.load_trades()[-30:]:
            A(f"| {x['time']} | {x['symbol']} | {'多' if x['side']=='long' else '空'} | "
              f"{x['entry']:,.0f} | {x['exit']:,.0f} | {x['qty']} | {x['pnl']:,.0f} | "
              f"{x['note']}{'（违规）' if x['violation'] else ''} |")
    else:
        A("暂无交易记录。")
    A("")
    A(f"## 五、全品种适配性（{E.equity_label(equity)}账户）")
    A("")
    try:
        _rows = analytics.screen(equity, "intraday", None, max_notional_x=2.0)
        _sm = analytics.screen_summary(_rows)
        A(f"共 {_sm['total']} 个品种：**友好 {_sm['friendly']}** · 可接受 {_sm['ok']} · "
          f"勉强 {_sm['marginal']} · 不适合 {_sm['bad']}")
        A("")
        A("| 品种 | 板块 | 建议手数 | 持仓名义 | 保证金占用 | 单笔风险 | 停板损失 | 评级 |")
        A("|---|---|---|---|---|---|---|---|")
        for r in _rows[:14]:
            A(f"| {r['name']} | {r['sector']} | {r['qty']} | "
              f"{r['pos_notional']:,.0f}（{r['pos_notional_x']:.2f}×） | "
              f"{r['pos_margin_pct']*100:.1f}% | {r['pos_risk_pct']*100:.1f}% | "
              f"{r['pos_limit_pct']*100:.1f}% | {r['grade']} |")
        A("")
        _bad = [r for r in _rows if r["grade"] == "不适合"]
        if _bad:
            A(f"**不建议 {E.equity_label(equity)}账户做的品种**（1 手名义过大）")
            A("")
            for r in _bad[:8]:
                A(f"- {r['name']}：1手名义 {r['notional']:,.0f} 元"
                  f"（{r['notional_x']:.2f}× 账户），1手风险即 {r['risk_pct']*100:.1f}%")
            A("")
        A("> 口径：手数 = min(风险预算 2%，名义敞口 ≤2×，保证金 ≤30%，品种上限)；"
          "停板损失按建议手数计算。")
        A("")
    except Exception as e:
        A(f"品种筛选暂不可用（{type(e).__name__}）")
        A("")
    A("## 六、关键价位与信号")
    A("")
    try:
        import signals
        nl = signals.nearest_levels("NI")
        A(f"沪镍现价 {nl['px']:,.0f} · ATR {nl['atr']:,.0f}（{nl['atr_src']}）· "
          f"样本 {nl['sample']} 个交易日")
        A("")
        if nl["above"] or nl["below"]:
            A("| 方向 | 价位 | 位置 | 距离 | 来源 |")
            A("|---|---|---|---|---|")
            for x in nl["above"][:4]:
                A(f"| 阻力 | {x['name']} | {x['px']:,.0f} | +{x['dist_pct']:.2f}% | {x['src']} |")
            for x in nl["below"][:4]:
                A(f"| 支撑 | {x['name']} | {x['px']:,.0f} | {x['dist_pct']:.2f}% | {x['src']} |")
            A("")
        if nl["signals"]:
            A("**信号**")
            A("")
            for name, side, why in nl["signals"]:
                A(f"- [{side}] {name}：{why}")
            A("")
        bt = signals.backtest_real("NI", "ma", 20, equity)
        if bt.get("ok"):
            pf = f"{bt['pf']:.2f}" if bt["pf"] != float("inf") else "∞"
            A(f"**历史回测参考**（均线策略，{bt['bars']} 个交易日样本，{bt['count']} 笔）："
              f"胜率 {bt['winrate']*100:.0f}%，盈利因子 {pf}，"
              f"最大回撤 {bt['max_dd_pct']*100:.1f}%。样本量小，仅供参考，不构成策略推荐。")
            A("")
    except Exception as e:
        A(f"关键价位计算暂不可用（{type(e).__name__}）")
        A("")
    A("## 七、滑点模型（真实成交校准）")
    A("")
    try:
        import slippage as _S
        _m = _S.model()
        if _m:
            A("| 品种/类型 | 笔数 | 中位tick | P90 | 最差 | P90/ATR |")
            A("|---|---|---|---|---|---|")
            for r in _m:
                A(f"| {r['key'][0]}/{r['key'][1]} | {r['n']} | {r['med_ticks']:.1f} | "
                  f"{r['p90_ticks']:.1f} | {r['worst_ticks']:.0f} | {r['p90_atr']*100:.2f}% |")
            A("")
            _vc = _S.vol_correlation()
            if _vc and _vc.get("bands"):
                A("**滑点集中度**")
                A("")
                A("| 分档 | 笔数 | 均tick | 占总滑点成本 |")
                A("|---|---|---|---|")
                for b in _vc["bands"]:
                    A(f"| {b['band']} | {b['n']} | {b['mean_ticks']:.1f} | {b['share_pct']:.1f}% |")
                top = _vc["bands"][-1]
                A("")
                A(f"> 最剧烈的 {top['n']} 笔贡献了 {top['share_pct']:.0f}% 的滑点成本——"
                  f"滑点在最需要止损的时刻最大，不能用平均值规划风险。")
                A("")
            A("**对风控的影响**：计划风险需加上滑点才是实际风险。")
            _p = _S.predict("NI", "stop", qty=1, level="p90")
            A("")
            A(f"沪镍止损单 P90 滑点约 {_p['ticks']:.1f} tick（{_p['amount']:,.0f} 元），"
              f"来源：{_p['source']}")
        else:
            A("暂无成交记录。用 `slip --add` 或 `slip --import-csv` 录入后可校准。")
    except Exception:
        A("滑点模块暂不可用")
    A("")
    A("## 八、风险日历")
    A("")
    A("| 日期 | 事项 |")
    A("|---|---|")
    for d, txt in E.CALENDAR:
        A(f"| {d} | {txt} |")
    A("")
    A("## 九、熔断阈值")
    A("")
    A("| 触发条件 | 强制动作 |")
    A("|---|---|")
    A("| 连续 2 笔亏损 | 当日停手 |")
    A("| 当日亏 3% | 立即平仓，当日停手 |")
    A("| 周回撤 5% | 停到下周，只复盘 |")
    A("| 月回撤 10% | 仓位归零，休一周 |")
    A("| 违规 2 次 | 强制停机一周 |")
    A("")
    A("---")
    A("")
    A("本报告由交易风控系统自动生成，为风险管理记录，不构成投资建议。")
    _ni_nx = E.SPECS['NI']['px']
    _ni_ratio = (_ni_nx / equity) if equity else 0.0
    A(f"沪镍 1 手名义价值约 {_ni_nx:,.0f} 元，约为当前账户"
      f"（{E.equity_label(equity)}）的 {_ni_ratio:.2f} 倍"
      + ("，保证金交易下存在穿仓可能。" if _ni_ratio >= 1 else "。"))
    A("保证金率、涨跌停、休市安排以交易所与期货公司当日公告为准。")
    return "\n".join(L)


def _pg_show_order(o):
    """把一条指令打印成可读的风险卡片"""
    if not o.get("ok"):
        print(f"  ✕ {o.get('msg')}")
        return
    if o.get("action") == "close":
        print(f"  平仓  {o['code']}  平{'多' if o['side']=='long' else '空'}"
              f"  {o['volume'] or '全部'} 手")
        return
    sg = "做多" if o["side"] == "long" else "做空"
    print(f"  {o['code']}  {sg}   {o['exchange']}/{o['instrument_id']}")
    print(f"    现价 {o['price']:,.0f}   手数 {o['volume']} 手"
          f"   硬上限 {o['max_qty']} 手")
    print(f"    止损 {o['stop']:,.0f}   目标 {o['target']:,.0f}"
          f"   止损宽 {abs(o['price']-o['stop']):,.0f}")
    print(f"    风险 {o['risk_yuan']:,.0f} 元 = 账户 {o['risk_pct']*100:.2f}%"
          f"   权益 {o['equity']:,.0f}")
    print(f"    ATR {o['atr']:,.0f}  ← {o['atr_src']}")
    if o.get("liq_mult", 1) > 1:
        print(f"    ⚠ 流动性放宽 ×{o['liq_mult']}：远月盘口薄，"
              f"止损已放宽，否则会被滑点扫掉")
    elif "未做流动性放宽" in (o.get("atr_src") or ""):
        print(f"    ⚠ 未取得持仓量，未做流动性放宽 —— 止损可能偏窄，"
              f"远月合约务必留意")
    if o.get("reason"):
        print(f"    依据 {o['reason']}")


def cmd_pg_order(a):
    import pythongo_bridge as P
    print(LINE)
    print("  pythongo 指令（本地算好，终端只执行）")
    print(THIN)
    o = P.make_order(a.contract, a.side, equity=a.equity, style=a.style,
                     price=a.price, qty=a.qty, rr=a.rr)
    _pg_show_order(o)
    print(LINE)


def cmd_pg_signal(a):
    import pythongo_bridge as P
    print(LINE)
    print(f"  本地信号 → 指令   {a.contract}  {a.family}")
    print(THIN)
    r = P.signal_order(a.contract, style=a.style, family=a.family,
                       equity=a.equity, rr=a.rr)
    if not r.get("ok"):
        print(f"  ✕ {r.get('msg')}")
    elif not r.get("fired"):
        print(f"  ○ {r.get('msg')}")
        print("    （无信号就不管，这是纪律的一部分）")
    else:
        o = {k: r[k] for k in
             ("ok", "action", "exchange", "instrument_id", "code", "base",
              "side", "price", "volume", "stop", "target", "atr", "atr_src",
              "liq_mult", "risk_yuan", "risk_pct", "max_qty", "equity",
              "reason") if k in r}
        _pg_show_order(o)
    print(LINE)


def cmd_pg_close(a):
    import pythongo_bridge as P
    print(LINE)
    print("  平仓指令")
    print(THIN)
    _pg_show_order(P.close_order(a.contract, a.side, a.qty))
    print(LINE)


def cmd_pg_export(a):
    import pythongo_bridge as P
    print(LINE)
    print(f"  导出到无限易   权益 {a.equity:,.0f}  风格 {a.style}"
          f"{'（按信号）' if a.use_signal else ''}")
    print(THIN)
    orders, skipped = [], []
    for c in a.contracts:
        if a.use_signal:
            r = P.signal_order(c, style=a.style, family=a.family,
                               equity=a.equity)
            if not r.get("ok"):
                skipped.append((c, r.get("msg")))
            elif not r.get("fired"):
                skipped.append((c, "无信号"))
            else:
                orders.append(r)
                print(f"  ✓ {c} 有信号")
            continue
        o = P.make_order(c, a.side, equity=a.equity, style=a.style)
        if o.get("ok"):
            orders.append(o)
            print(f"  ✓ {c} {o['volume']} 手")
        else:
            skipped.append((c, o.get("msg")))

    for c, m in skipped:
        print(f"  ✕ {c} 跳过：{str(m)[:60]}")

    if not orders:
        print(THIN)
        print("  没有可执行的指令，未生成文件")
        print(LINE)
        return

    path, doc = P.export(orders, equity=a.equity)
    sp = P.gen_strategy(signal_path=path, dry_run=not a.live,
                        investor=a.investor)
    print(THIN)
    print(f"  信号文件  {path}")
    print(f"  策略脚本  {sp}")
    print(f"  指令 {len(orders)} 条   模式 {'实盘下单' if a.live else 'DRY-RUN 只打印'}")
    total = sum(o.get('risk_yuan', 0) for o in orders)
    print(f"  合计风险  {total:,.0f} 元 = 账户 {total/a.equity*100:.2f}%")
    print(THIN)
    print("  用法：把两个文件拷到运行无限易的电脑")
    print("        PythonGO → 新建策略 → 载入 LocalSignalExecutor.py")
    print("        实例参数 signal_path 指向 signal.json")
    if not a.live:
        print("  ⚠ 当前是 DRY-RUN（只打印不下单），确认无误后加 --live")
    print(LINE)


def cmd_sync(a):
    out = a.out or os.path.join(HERE, "同步报告.md")
    md = build_report_md(a.equity)
    with open(out, "w", encoding="utf-8") as f:
        f.write(md)
    print(LINE)
    print("  已生成同步报告")
    print(THIN)
    print(f"  文件 {out}")
    print(f"  字数 {len(md)} 字符，可直接导入腾讯文档")
    if a.push:
        print(THIN)
        print("  正在推送到腾讯文档…")
        import base64, subprocess
        b64 = base64.b64encode(md.encode("utf-8")).decode()
        title = a.title or f"沪镍交易风控状态报告 {E.now().strftime('%m-%d %H:%M')}"
        try:
            r = subprocess.run(
                ["tdocs-cli", "doc", "create-with-markdown",
                 "--title", title, "--base64-markdown", b64],
                capture_output=True, text=True, timeout=180)
            import json as _json
            try:
                d = _json.loads(r.stdout)
                fid = d.get("data", {}).get("file_id")
                url = d.get("data", {}).get("file_url", "")
                if url.startswith("//"):
                    url = "https:" + url
                print(f"  ✓ 已创建：{url}")
                print(f"  file_id {fid}（后续可用 tdocs-cli doc insert-* 增量更新）")
            except Exception:
                print("  返回：", r.stdout[:300], r.stderr[:200])
        except FileNotFoundError:
            print("  ⚠ 未找到 tdocs-cli，跳过推送；报告已存为本地文件")
        except Exception as e:
            print(f"  ⚠ 推送失败：{type(e).__name__} {str(e)[:120]}")
    else:
        print(THIN)
        print("  下一步（手动推送到腾讯文档）：")
        print("    tdocs-cli doc create-with-markdown \\")
        print(f"      --title '沪镍交易风控状态报告 {E.now().strftime('%m-%d %H:%M')}' \\")
        print('      --base64-markdown "$(base64 -w0 ' + out + ')"')
    print(LINE)


# ------------------------------------------------------------------ main
def _check_duplicate_defs():
    """
    自检：同一模块内重复定义的函数名。

    ⚠ 为什么需要：Python 3.10 会【静默】用后定义的覆盖先定义的，
      只有 3.11+ 才对重复子命令抛 ValueError。结果是同一份代码
      在旧解释器上"能跑但跑的是错的那个实现"，到新解释器直接崩。
      启动时扫一遍几乎不花时间。
    """
    import ast as _ast
    import os as _os
    bad = []
    mods = ("ni.py", "engine.py", "market.py", "analytics.py", "history.py",
            "tools.py", "signals.py", "universe.py", "archive.py",
            "statement.py")
    for fn in mods:
        if not _os.path.exists(fn):
            continue
        try:
            tree = _ast.parse(open(fn, encoding="utf-8").read())
        except Exception:
            continue
        seen = {}
        for node in tree.body:
            if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                seen.setdefault(node.name, []).append(node.lineno)
        for n, lines in seen.items():
            if len(lines) > 1:
                bad.append(f"{fn}: {n} 重复定义于行 {lines}")
    if bad:
        print("  ⚠ 检测到重复定义的函数（后定义者会覆盖先定义者）")
        for b in bad[:10]:
            print(f"    - {b}")
        print(LINE)
    return bad


def _with_positional_symbol(ap, argv):
    """
    兼容 `ni.py levels ni2612` 这种「把品种直接写在命令后面」的写法。

    本系统所有子命令都用 --symbol 选项，不支持位置参数，直接跑会报
    "unrecognized arguments: ni2612" —— 对习惯 `cmd 参数` 的用户很不友好。
    这里把子命令后的【第一个裸词】自动补成 --symbol 的值。

    ⚠ 必须正确跳过带值选项的取值（如 --out /tmp/a.png 里的 /tmp/a.png、
      --price 123460 里的 123460），否则会把数字或路径误当成品种。
    """
    if not argv:
        return argv
    sub_action = None
    for act in ap._actions:
        if isinstance(act, argparse._SubParsersAction):
            sub_action = act
            break
    if sub_action is None:
        return argv

    idx = None
    for i, t in enumerate(argv):
        if not t.startswith("-"):
            idx = i
            break
    if idx is None:
        return argv

    cmd = argv[idx]
    subp = sub_action.choices.get(cmd)
    if subp is None:
        return argv

    sym_flags, takes_val = [], set()
    for act in subp._actions:
        if act.dest == "symbol":
            sym_flags = list(act.option_strings)
        if not act.option_strings:
            continue
        if isinstance(act, (argparse._StoreTrueAction, argparse._StoreFalseAction,
                            argparse._CountAction, argparse._VersionAction,
                            argparse._HelpAction)):
            continue
        takes_val.update(act.option_strings)
    if not sym_flags:
        return argv

    flag = "--symbol" if "--symbol" in sym_flags else sym_flags[0]
    rest = argv[idx + 1:]
    out, i, injected = [], 0, False
    while i < len(rest):
        t = rest[i]
        if t.startswith("-"):
            out.append(t)
            head = t.split("=", 1)[0]
            if head in sym_flags:
                injected = True
                if "=" not in t and i + 1 < len(rest):
                    out.append(rest[i + 1]); i += 1
            elif t in takes_val and i + 1 < len(rest):
                out.append(rest[i + 1]); i += 1
        else:
            if not injected:
                out.append(flag)
                injected = True
            out.append(t)
        i += 1
    return argv[:idx + 1] + out



def _spec_or_none(sym):
    """
    安全取品种参数：合法返回 spec，非法返回 None（调用方负责提示并 return）。

    为什么不直接 E.spec(sym) 让它抛：
      很多命令在【打印标题时】就索引 E.SPECS[...]['name']，异常会冒到顶层
      变成满屏 Traceback。实测 `optimize --symbol ZZZZ` 就是这样崩的。
      E.spec 还能把 NI2612 / ni2612 / 沪镍 归一化到 NI，比字典直查更宽容。
    """
    if sym is None:
        return None
    try:
        return E.spec(sym)
    except Exception:
        return None


def _die_unknown_symbol(sym):
    print(f"  未知品种：{sym}")
    try:
        print(f"  可用品种见 compare；合约写法如 NI2612 / 沪镍2612")
    except Exception:
        pass
    print(LINE)



def _contract_base(raw):
    """从 NI2612 / 沪镍2612 / ni2612 提取品种代码 NI；失败返回 None。"""
    if not raw:
        return None
    try:
        return E.spec(raw).get("code")
    except Exception:
        return None




def cmd_import_fills(a):
    """把券商「历史成交」逐笔流水配对成完整交易并导入。

    流水是开/平各一行，系统记的是"一笔完整交易"，核心难点在配对。
    配对不靠时间先后猜，而是用【平仓盈亏】反解开仓价后按 合约+方向+价格
    精确匹配，因此结果可验算，反过来也能暴露源数据缺行。
    """
    import fills_import as FI
    path = a.path
    if not os.path.exists(path):
        print("  文件不存在：" + path)
        return
    (trades, unmatched, orphans), fills, rows = FI.load(path)
    if not rows:
        print("  未识别到有效表格（至少需含 合约 / 成交价 / 开平 三列）")
        return
    print("=" * 78)
    print("  成交流水导入")
    print("-" * 78)
    print("  读到 %d 行 → 有效流水 %d 条 → 配对成 %d 笔完整交易"
          % (len(rows), len(fills), len(trades)))
    if not trades:
        print("  未配对出任何交易，未写入。")
        for c, r in orphans[:10]:
            print("    平仓 %s %s：%s"
                  % (c["dt"].strftime("%m-%d %H:%M"), c["price"], r))
        return
    print("-" * 78)
    print("  %-11s %-11s %-8s %-6s %9s %9s %3s %10s"
          % ("开仓", "平仓", "合约", "方向", "开", "平", "手", "净盈亏"))
    for t in trades:
        flag = " [!]" if t["_ts_warn"] else ""
        print("  %-11s %-11s %-8s %-6s %9.0f %9.0f %3d %10.2f%s"
              % (t["opened_at"], t["time"], t["contract"], t["side"],
                 t["entry"], t["exit"], t["qty"], t["pnl"], flag))
    print("-" * 78)
    print("  配对 %d 笔   合计净盈亏 %+.2f 元（已扣双边手续费 %.2f）"
          % (len(trades), sum(t["pnl"] for t in trades),
             sum(t["fee"] for t in trades)))
    if unmatched:
        print("  [!] 未平仓的开仓记录 %d 条（缺对应平仓）：" % len(unmatched))
        for o in unmatched[:8]:
            print("      %s %s %s %.0f x%d"
                  % (o["dt"].strftime("%Y-%m-%d %H:%M"), o["contract"],
                     o["bs"], o["price"], o["qty"]))
    if orphans:
        print("  [!] 找不到开仓的平仓记录 %d 条（导出可能缺行）：" % len(orphans))
        for c, r in orphans[:8]:
            print("      %s %s %.0f - %s"
                  % (c["dt"].strftime("%Y-%m-%d %H:%M"), c["contract"],
                     c["price"], r))
    nwarn = sum(1 for t in trades if t["_ts_warn"])
    if nwarn:
        print("  [!] %d 笔的【开仓时间晚于平仓时间】- 源数据时间戳有冲突" % nwarn)
        print("      开仓价由平仓盈亏反解（可靠），但开仓时间不可信，")
        print("      已按平仓时间登记并标注；建议重新导出【完整】流水。")
        print("      本次 %d 条流水，若券商 App 显示更多则说明还有缺失。" % len(fills))
    if not a.apply:
        print("-" * 78)
        print("  预览模式，未写入。确认无误后加 --apply")
        print("=" * 78)
        return
    old = E.load_trades()

    def _key(t):
        # 不用 time：手工补录的记录时间常是"补录时刻"而非真实成交时间，
        # 同一笔交易会因为时间不同而躲过去重（实测撞到过 2 笔重复）。
        # 用 合约+开平价+手数+净盈亏 唯一确定一笔真实成交。
        return (t.get("contract") or t.get("symbol", ""), t.get("entry"),
                t.get("exit"), t.get("qty"), round(t.get("pnl") or 0, 2))

    have = set(_key(t) for t in old)
    add = []
    for t in trades:
        rec = dict((k, v) for k, v in t.items() if k != "_ts_warn")
        if t["_ts_warn"]:
            rec["opened_at"] = t["time"]
            rec["opened_at_uncertain"] = True
            rec["note"] = t["note"] + "；[!]开仓时间存疑(源数据时间戳冲突)"
        if _key(rec) in have:
            continue
        add.append(rec)
    E.save_trades(old + add)
    # 历史盈亏已经包含在"当前权益"里，导入不能让权益凭空变化：
    # 把权益重新锚定回当前值，由 set_equity 反推出新的基准。
    cfg = E.load_config()
    keep = float(cfg.get("equity", 0))
    E.set_equity(keep)
    new, _ = E.recalc_equity(save=True)
    print("-" * 78)
    print("  已写入 %d 笔（原有 %d 笔，跳过重复 %d 笔）"
          % (len(add), len(old), len(trades) - len(add)))
    print("  当前权益保持 %.2f 元（历史盈亏本就含在内，基准已回推）" % new)
    print("=" * 78)



# ============================================================================
# 自定义算式（calc）
# ----------------------------------------------------------------------------
# 操作数：合约[:周期]@日期.字段
#   合约   NI0 / NI2612 / SS0 ...
#   周期   daily(默认) / 5 / 15 / 30 / 60 / W(周) / M(月) / Y(年)
#   日期   2026-10-23          日线
#          2026-10-23T14:00    分钟线（用 T 连接，避免空格被参数解析切断）
#          -1 / 0 / +2         相对「最新一根」的偏移（不写具体日期）
#   偏移   ,-1 跟在日期后面：以该日期为锚点再往前 1 根（日线自动跳过休市日）
#   字段   open开盘 / high最高 / low最低 / close收盘 / settle结算
#          volume成交量 / oi持仓量
# 常数：直接写数字（如 100）
# 运算符：+ - * / ( )
#   例 (最高-收盘)/收盘*100：
#   ni.py calc --expr "(NI0@2026-10-23.high-NI0@2026-10-23.close)/NI0@2026-10-23.close*100"
#   例 隔夜跳空（今开 vs 昨收）：
#   ni.py calc --expr "(NI0@2026-10-23.open-NI0@2026-10-23,-1.close)/NI0@2026-10-23,-1.close*100"
#   或：ni.py calc --preset gap --symbol NI0 --date 2026-10-23
# ⚠ 全程自包含（不依赖新模块）：避免打包漏文件导致命令整体崩溃。
# ============================================================================
_CALC_FIELD_ZH = {
    "open": "开盘", "high": "最高", "low": "最低", "close": "收盘",
    "settle": "结算", "volume": "成交量", "oi": "持仓量",
}
_CALC_PRICE_FIELDS = {"open", "high", "low", "close", "settle"}

# 常用算式：{V}=合约[:周期]@日期   {P}=同一根再往前一根（昨收/前一根收盘）
# ⚠ 界面 index.html 的 calcPreset() 拼的是同一批式子，改这里要同步改界面，
#    termux_test.py 有断言盯住「预设 key 与按钮一一对应」。
_CALC_PRESETS = {
    "upper":  ("上影线%",       "({V}.high-{V}.close)/{V}.close*100"),
    "lower":  ("下影线%",       "({V}.close-{V}.low)/{V}.close*100"),
    "amp":    ("振幅%",         "({V}.high-{V}.low)/{V}.close*100"),
    "settle": ("收盘偏离结算%", "({V}.close-{V}.settle)/{V}.settle*100"),
    "pos":    ("收盘位置%",     "({V}.close-{V}.low)/({V}.high-{V}.low)*100"),
    "body":   ("实体%",         "({V}.close-{V}.open)/{V}.open*100"),
    "gap":    ("隔夜跳空%",     "({V}.open-{P}.close)/{P}.close*100"),
    "chg":    ("日涨幅%",       "({V}.close-{P}.close)/{P}.close*100"),
    "tr":     ("真实波幅%",     "({V}.high-{V}.low)/{P}.close*100"),
}


def _calc_preset_expr(key, sym, tf="daily", date=None):
    """预设 key + 合约 + 周期 + 日期 → 完整表达式字符串"""
    if key not in _CALC_PRESETS:
        raise ValueError("没有这个常用算式：%s（可用 %s）"
                         % (key, " / ".join(_CALC_PRESETS)))
    sym = (sym or "").strip().upper()
    if not sym:
        raise ValueError("用 --preset 时要给 --symbol，如 --symbol NI0")
    tf = (tf or "daily").strip().lower()
    v = sym + ("" if tf in ("daily", "", "d") else ":%s" % tf) + "@" + str(date)
    p = v + ",-1"
    return _CALC_PRESETS[key][1].replace("{V}", v).replace("{P}", p)


def _calc_norm_date(s, minute=False):
    """日期归一：2026-10-23 / 2026/10/23 / 20261023 / 2026-10-23T14:00"""
    s = str(s).strip().replace("T", " ").replace("t", " ")
    s = re.sub(r"\s+", " ", s)
    m = re.match(r"^(\d{4})[-/]?(\d{1,2})[-/]?(\d{1,2})"
                 r"(?:[ ]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$", s)
    if not m:
        return None
    # v2.21.0：正则回溯会把 "2026-10" 拆成 2026/1/0 得到假日期
    #   "2026-01-00"。月/日必须落在合法范围，否则交给调用方报错。
    if not (1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31):
        return None
    base = "%s-%02d-%02d" % (m.group(1), int(m.group(2)), int(m.group(3)))
    if m.group(4) is None:
        return (base + " 00:00") if minute else base
    tail = " %02d:%02d" % (int(m.group(4)), int(m.group(5)))
    if m.group(6):
        tail += ":%02d" % int(m.group(6))
    return base + tail


def _calc_resolve_sym(sym, tf=None, minute=False, period=None):
    """合约代码 → 本地实际存在的代码（带 0 / 不带 0 都试）。没有返回 None。

    v2.21.0：tf 为 weekly/monthly/yearly 时查 bars.path()（*_1W/_1M/_1Y），
    不再误当成分钟线去拼 _mN.csv。
    """
    import history as H
    import bars as B
    for c in [sym, sym.upper(), sym.upper() + "0"]:
        if not c:
            continue
        if tf in B.MACRO_TFS:
            p = B.path(c, tf)
        elif minute:
            p = H.min_path(c, period)
        else:
            p = os.path.join(H.HIST_DIR, "%s.csv" % c)
        if os.path.exists(p):
            return c
    return None


def _calc_fetch(sym, tf, date, field, off=None):
    """取一根 K 线的某字段 → (值, 来源, 警告)。取不到抛 ValueError。
    off  以 date 为锚点再偏移几根（负=往前）。date 本身也可以是 -1/0 这类
         相对「最新一根」的记号。日线自动跳过休市日（按文件里的实际行偏移）。
    """
    import history as H
    import bars as B
    _tfs = str(tf or "daily").strip().lower()
    macro = None
    if _tfs in B.MACRO_TFS or _tfs in B.TF_ALIAS:
        try:
            _n = B.norm_tf(_tfs)
            macro = _n if _n in B.MACRO_TFS else None
        except ValueError:
            macro = None
    minute = (macro is None and _tfs not in ("daily", "d", "", "日"))
    period = int(_tfs) if minute else None
    if macro:
        tfdesc = B.TF_LABEL[macro]
    elif minute:
        tfdesc = "%d分钟" % period
    else:
        tfdesc = "日线"
    if minute and period not in (1, 5, 15, 30, 60):
        raise ValueError("周期只支持 daily / 5 / 15 / 30 / 60 / W / M / Y，收到 %s" % tf)
    if field not in _CALC_FIELD_ZH:
        raise ValueError("字段无法识别：%s（可用 %s）"
                         % (field, " / ".join(_CALC_FIELD_ZH)))
    try:
        off = int(off) if off not in (None, "") else 0
    except (TypeError, ValueError):
        raise ValueError("偏移必须是整数，收到 %s" % off)
    rel = _calc_is_off_tok(date)
    # v2.21.0：年线简写 YYYY 与相对偏移记号（纯数字）冲突，
    # 4 位且 >=1900 的优先当年份；NI0:Y@-1 / @0 仍是相对偏移。
    if macro == "yearly" and re.match(r"^\d{4}$", str(date).strip())             and int(str(date).strip()) >= 1900:
        rel = False
    d = None
    if not rel:
        # ⚠ 简写要在 _calc_norm_date 之前判：后者会把 "2026-10" 部分匹配成
        #   "2026-01-00"（正则回溯把 10 拆成 1 和 0），是个假日期。
        _ds = str(date).strip()
        if macro == "monthly" and re.match(r"^\d{4}-\d{1,2}$", _ds):
            _y, _m = _ds.split("-")
            _mi = int(_m)
            d = "%s-%02d" % (_y, _mi) if 1 <= _mi <= 12 else None
        elif macro == "yearly" and re.match(r"^\d{4}$", _ds):
            d = _ds
        if d is None:
            d = _calc_norm_date(date, minute)
        if d is None:
            raise ValueError("日期无法识别：%s（日线/周线/月线/年线写 2026-10-23，"
                             "月线可简写 2026-10、年线可简写 2026，"
                             "分钟线写 2026-10-23T14:00，"
                             "写 -1 表示最新一根再往前 1 根）" % date)
    real = _calc_resolve_sym(sym, macro, minute, period)
    if real is None:
        _how = ("ni.py bar --do rebuild --symbol %s" % sym if macro else
                "ni.py history --do update --symbol %s%s"
                % (sym, " --min" if minute else ""))
        raise ValueError("本地没有 %s 的%s数据，先跑：%s"
                         % (sym, tfdesc, _how))
    if macro:
        rows = B.load(real, macro)
    elif minute:
        rows = H.load_min(real, period)
    else:
        rows = H.load(real)
    if not rows:
        raise ValueError("%s 的%s文件为空，先更新数据" % (real, tfdesc))
    key = "datetime" if minute else "date"
    w = 16 if minute else 10
    ds = [str(r.get(key, "")).strip() for r in rows]
    if rel:
        base, anchor = len(rows) - 1 + int(date), "最新一根"
        total = int(date) + off
    else:
        idx = None
        for i, x in enumerate(ds):
            if x == d or x.startswith(d):
                idx = i
        if idx is None:
            us = sorted(set(x[:w] for x in ds))
            before = [x for x in us if x < d][-2:]
            after = [x for x in us if x > d][:2]
            hint = ""
            if before:
                hint += " 之前最近：" + "、".join(before)
            if after:
                hint += " 之后最近：" + "、".join(after)
            raise ValueError("%s 的%s里没有 %s 这天%s"
                             % (real, tfdesc, d, hint))
        base, anchor, total = idx, d, off
    j = base + off
    if j < 0 or j >= len(rows):
        rng = "%s ~ %s" % (ds[0][:w], ds[-1][:w])
        if j < 0:
            raise ValueError(
                "往前 %d 根超出数据范围：%s %s 共 %d 根（%s），最早只能取到 %s"
                % (abs(total), real, tfdesc, len(rows), rng, ds[0][:w]))
        raise ValueError(
            "往后 %d 根超出数据范围：%s %s 最新只到 %s（共 %d 根）"
            % (total, real, tfdesc, ds[-1][:w], len(rows)))
    hit = rows[j]
    try:
        v = float(hit.get(field))
    except (TypeError, ValueError):
        raise ValueError("%s 这天没有「%s」字段"
                         % (ds[j], _CALC_FIELD_ZH[field]))
    warn = ""
    if field == "settle" and v <= 0:
        warn = "该日结算价缺失（值为 0），结果不可用"
    src = "%s %s %s" % (real, tfdesc, ds[j])
    if total:
        src += "（%s %+d）" % (anchor, total)
    return v, src, warn


# 组：1合约 2周期 3日期 4偏移 5字段
#   日期  绝对 2026-10-23 / 相对最新一根 -1,0,+2
#   偏移  ,-1 表示以「日期」为锚点再往前 1 根（日线自动跳过休市日）
#   例    NI0@2026-10-23,-1.close   10-23 的前一个交易日收盘
#        NI0@-1.close              最新一根再往前 1 根
_CALC_VAR_RE = re.compile(
    r"^([A-Za-z][A-Za-z0-9]*)(?::([A-Za-z0-9]+))?@([^\s.,]+)"
    r"(?:,([+-]?\d+))?\.([A-Za-z]+)")


def _calc_is_off_tok(s):
    """日期位是不是纯偏移记号：-1 / 0 / +2（相对最新一根）"""
    return re.match(r"^[+-]?\d+$", str(s).strip()) is not None


def _calc_tokenize(s):
    """表达式 → token 列表。token: {t:op|num|var, v:, s:原文}"""
    toks, i, n = [], 0, len(s)
    while i < n:
        c = s[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c in "+-*/()":
            toks.append({"t": "op", "v": c, "s": c})
            i += 1
            continue
        if c.isdigit() or c == ".":
            m = re.match(r"^\d+(?:\.\d+)?", s[i:])
            if not m:
                raise ValueError("数字无法识别：%s" % s[i:i + 8])
            toks.append({"t": "num", "v": float(m.group(0)), "s": m.group(0)})
            i += len(m.group(0))
            continue
        m = _CALC_VAR_RE.match(s[i:])
        if m:
            toks.append({"t": "var", "s": m.group(0),
                         "sym": m.group(1).upper(),
                         "tf": (m.group(2) or "daily").lower(),
                         "date": m.group(3), "off": m.group(4),
                         "field": m.group(5).lower()})
            i += len(m.group(0))
            continue
        raise ValueError("无法识别的内容「%s」" % s[i:i + 12])
    return toks


def _calc_eval(toks):
    """递归下降求值，支持 + - * / ( ) 与一元负号。"""
    pos = {"i": 0}

    def peek():
        return toks[pos["i"]] if pos["i"] < len(toks) else None

    def take():
        t = peek()
        pos["i"] += 1
        return t

    def expr():
        v = term()
        while True:
            t = peek()
            if t and t["t"] == "op" and t["v"] in "+-":
                take()
                r = term()
                v = v + r if t["v"] == "+" else v - r
            else:
                return v

    def term():
        v = factor()
        while True:
            t = peek()
            if t and t["t"] == "op" and t["v"] in "*/":
                take()
                r = factor()
                if t["v"] == "*":
                    v = v * r
                else:
                    if abs(r) < 1e-12:
                        raise ValueError("除数为 0")
                    v = v / r
            else:
                return v

    def factor():
        t = peek()
        if t and t["t"] == "op" and t["v"] in "+-":
            take()
            v = factor()
            return v if t["v"] == "+" else -v
        return primary()

    def primary():
        t = take()
        if t is None:
            raise ValueError("表达式不完整（末尾缺操作数）")
        if t["t"] == "num":
            return t["v"]
        if t["t"] == "var":
            return t["v"]
        if t["t"] == "op" and t["v"] == "(":
            v = expr()
            t2 = take()
            if not (t2 and t2["t"] == "op" and t2["v"] == ")"):
                raise ValueError("括号不匹配，缺 )")
            return v
        if t["t"] == "op" and t["v"] == ")":
            raise ValueError("括号不匹配，多出 )")
        raise ValueError("运算符 %s 位置不对" % t["v"])

    v = expr()
    if pos["i"] != len(toks):
        raise ValueError("表达式有多余内容，无法解析")
    return v


def _calc_num(v):
    """紧凑数值文本（代入式里用，不带千分位）"""
    if v != v or v in (float("inf"), float("-inf")):
        return str(v)
    if v == 0:
        return "0"
    s = ("%.6f" % v) if abs(v) >= 1 else ("%.8f" % v)
    return s.rstrip("0").rstrip(".")


def _calc_fmt(v):
    return "{:,.2f}".format(v) if abs(v) >= 1000 else _calc_num(v)


def cmd_calc(a):
    import json
    expr = (a.expr or "").strip()
    preset = getattr(a, "preset", None)
    if not a.json:
        print(LINE)
        print("  自定义算式")
        print(THIN)

    def _fail(msg):
        if a.json:
            print(json.dumps({"ok": False, "expr": expr, "error": msg,
                              "items": []}, ensure_ascii=False))
        else:
            print("  ✕ " + msg)
            print(LINE)

    if preset:
        try:
            expr = _calc_preset_expr(preset, getattr(a, "symbol", None),
                                     getattr(a, "tf", "daily"),
                                     getattr(a, "date", None))
        except ValueError as e:
            _fail(str(e))
            return
    if not expr:
        if a.json:
            _fail("缺少表达式")
            return
        print("  用法一：ni.py calc --expr \"表达式\"")
        print("  用法二：ni.py calc --preset 隔夜跳空 --symbol NI0 "
              "--date 2026-10-23")
        print(THIN)
        print("  操作数写法   合约[:周期]@日期[,偏移].字段")
        print("    周期        daily(默认) / 5 / 15 / 30 / 60 / W 周 / M 月 / Y 年")
        print("    月线简写    NI0:M@2026-10.close     年线简写 NI0:Y@2026.close")
        print("    日线最高     NI0@2026-10-23.high")
        print("    60分钟收盘   NI0:60@2026-10-23T14:00.close")
        print("    前一根收盘   NI0@2026-10-23,-1.close   ← 日线自动跳过休市日")
        print("    最新再往前1  NI0@-1.close              ← 不写日期，相对最新一根")
        print("  字段  open开盘 / high最高 / low最低 / close收盘 / settle结算")
        print("        volume成交量 / oi持仓量")
        print("  运算符  + - * / ( )      常数直接写数字")
        print(THIN)
        print("  常用算式（--preset）：")
        for k, (zh, _t) in _CALC_PRESETS.items():
            print("    %-8s %s" % (k, zh))
        print(THIN)
        print("  例（最高-收盘)/收盘*100：")
        print("    ni.py calc --expr "
              "\"(NI0@2026-10-23.high-NI0@2026-10-23.close)"
              "/NI0@2026-10-23.close*100\"")
        print(LINE)
        return
    try:
        toks = _calc_tokenize(expr)
        if not toks:
            raise ValueError("表达式为空")
        vals = []
        for t in toks:
            if t["t"] != "var":
                continue
            v, src, warn = _calc_fetch(t["sym"], t["tf"], t["date"],
                                       t["field"], t.get("off"))
            t["v"], t["src"], t["warn"] = v, src, warn
            vals.append(t)
        pretty = " ".join(t["s"] for t in toks)
        disp = " ".join(_calc_num(t["v"]) if t["t"] in ("num", "var")
                        else t["v"] for t in toks)
        res = _calc_eval(toks)
    except ValueError as e:
        _fail(str(e))
        return
    # 同一操作数重复出现时只列一次
    seen, items = set(), []
    for t in vals:
        if t["s"] in seen:
            continue
        seen.add(t["s"])
        items.append({"spec": t["s"], "value": t["v"], "src": t["src"],
                      "warn": t["warn"]})
    if a.json:
        print(json.dumps({"ok": True, "expr": pretty, "substituted": disp,
                          "result": res, "items": items}, ensure_ascii=False))
        return
    print("  表达式")
    print("    " + pretty)
    print(THIN)
    print("  取值")
    for it in items:
        print("    %-30s %12s   %s" % (it["spec"], _calc_fmt(it["value"]),
                                       it["src"]))
        if it["warn"]:
            print("      ⚠ " + it["warn"])
    print(THIN)
    print("  代入")
    print("    " + disp)
    print(THIN)
    print("  结果    " + _calc_fmt(res))
    print(LINE)



def cmd_caliber(a):
    """v2.27.21 口径对齐命令：只摊开评级侧与 bottom_watch 侧口径。

    不裁决谁准、不改阈值、不改判定、不进评级；两份只读展示、互不背书。
    实现在 caliber_watch.py（零依赖 / 只读 / 不联网）。
    """
    import caliber_watch
    return caliber_watch.run(a)


def cmd_crosscheck(a):
    """v2.27.22 仓位建议交叉验证：技术评级侧 vs 交易计划侧（只读，不裁决）。

    复用 technicals.analyze / tech_ext.confidence / engine.build_plan 同源口径；
    实现在 crosscheck.py。不改阈值、不改判定、不进评级、不下单、不写账本。
    """
    import crosscheck
    text, tech, plans, res = crosscheck.run(a)
    print(text)
    if getattr(a, "save", False) and tech.get("ok"):
        md, js = crosscheck.save(tech, plans, res, text)
        print(f"  报告 → {md}")
        print(f"  数据 → {js}")
    print("  ⚠ 只摊开数字与差异，不裁决、不进评级、不改判定")
    return res

def main():
    E.apply_config()
    global SESSION_EQ
    eq = default_equity()
    SESSION_EQ = eq
    ap = argparse.ArgumentParser(description="沪镍交易风控系统",
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__)
    _check_duplicate_defs()
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(x, with_price=True):
        x.add_argument("--equity", type=float, default=eq)
        x.add_argument("--symbol", default="NI")
        x.add_argument("--style", default="intraday")
        x.add_argument("--side", default="long")
        if with_price:
            x.add_argument("--price", type=float, default=None)
        x.add_argument("--atr", type=float, default=None)
        x.add_argument("--qty", type=int, default=None)

    q = sub.add_parser("quote", help="实时行情并写入日线库")
    q.add_argument("--symbols", nargs="*", default=None, help="如 NI SS CU；默认全部46品种")
    q.add_argument("--sectors", default=None, help="按板块，如 有色,黑色")
    q.add_argument("--verbose", action="store_true")
    q.set_defaults(func=cmd_quote)

    at = sub.add_parser("atr", help="ATR 查看/设置/导入")
    at.add_argument("--symbol", default="NI")
    at.add_argument("--set", type=float, default=None)
    at.add_argument("--source", default=None)
    at.add_argument("--import-csv", default=None)
    at.set_defaults(func=cmd_atr)

    p = sub.add_parser("plan", help="生成交易计划")
    common(p)
    p.add_argument("--risk", type=float, default=None)
    p.add_argument("--rr", type=float, default=None)
    p.add_argument("--live", action="store_true", help="用实时价")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_plan)

    o = sub.add_parser("open", help="开仓登记")
    common(o)
    o.add_argument("--note", default="")
    o.add_argument("--deadline", default="")
    o.add_argument("--at", default=None,
                   help="开仓时间（补记用），如 \"2026-10-09 23:15\"；默认当前时刻")
    o.add_argument("--force", action="store_true",
                   help="绕过纪律闸门强行开仓（会记账为违规，仅在明知后果时用）")
    o.set_defaults(func=cmd_open)

    cl = sub.add_parser("close", help="平仓并记账")
    cl.add_argument("--id", type=int, default=None)
    cl.add_argument("--price", type=float, default=None)
    cl.add_argument("--all", action="store_true",
                    help="按实时价平掉全部持仓（需二次确认，或加 --yes 跳过）")
    cl.add_argument("--at", default=None,
                   help="平仓时间（补记用），如 \"2026-10-22 22:37\"；默认当前时刻")
    cl.add_argument("--reason", default="")
    cl.add_argument("--violation", action="store_true")
    cl.add_argument("--yes", action="store_true",
                    help="--all 时跳过二次确认（脚本/定时任务用）")
    cl.add_argument("--equity", type=float, default=eq)
    cl.set_defaults(func=cmd_close)

    td = sub.add_parser(
        "trades", help="历史交易记录：逐笔明细查询与筛选",
        aliases=["trade-list", "记录"])
    td.add_argument("--last", type=int, default=0,
                    help="只看【时间上】最近 N 笔（0=全部）")
    # ⚠ 为什么要单独有 --top：实测 --sort pnl --desc --last 3 会先按时间
    #   取最近 3 笔再排序，得到的是"最近3笔里最赚的"，而用户想要的是
    #   "全部交易里最赚的 3 笔"。两个语义用同一个参数必然打架，
    #   所以 --last 只管时间、--top 只管当前排序，互不干扰。
    td.add_argument("--top", type=int, default=0,
                    help="按当前 --sort/--desc 取前 N 笔（看最赚/最亏/最久用这个）")
    td.add_argument("--symbol", default=None, help="品种过滤，如 NI / SS / NI2612")
    td.add_argument("--side", default=None, choices=["long", "short"])
    td.add_argument("--win", action="store_true", help="只看盈利")
    td.add_argument("--loss", action="store_true", help="只看亏损")
    td.add_argument("--violation", action="store_true", help="只看违规")
    td.add_argument("--from", dest="from_", default=None,
                    help="起始日期 YYYY-MM-DD（按平仓时间）")
    td.add_argument("--to", default=None, help="截止日期 YYYY-MM-DD（按平仓时间）")
    td.add_argument("--style", default=None,
                    choices=["intraday", "swing", "trend"])
    td.add_argument("--sort", default="time",
                    choices=["time", "pnl", "hold", "gross"],
                    help="排序：time=按时间 / pnl=按盈亏 / hold=按持仓时长 / gross=按毛利")
    td.add_argument("--desc", action="store_true", help="倒序（默认正序）")
    td.add_argument("--csv", default=None, help="同时导出到 CSV 文件路径")
    td.set_defaults(func=cmd_trades)

    fl = sub.add_parser(
        "fill", help="成交流水补录：一条=一次开或一次平，自动配对成完整交易",
        aliases=["add-fill"])
    # ⚠ 位置参数用 nargs="*" 而不是 6 个固定位置：
    #   用户常把"日期 时间"写成一个带空格的串、或干脆省略手数，
    #   固定位置会因数量不符直接报 argparse 错误，连交互式都进不去。
    fl.add_argument("args", nargs="*",
                    help="按顺序：合约 日期 时间 方向 价格 手数（缺则逐项询问）")
    fl.add_argument("--contract", default=None)
    fl.add_argument("--date", default=None)
    fl.add_argument("--time", default=None)
    fl.add_argument("--dir", default=None, dest="dir",
                    help="方向：买开/卖开/买平/卖平")
    fl.add_argument("--price", type=float, default=None)
    fl.add_argument("--qty", type=int, default=None)
    fl.add_argument("--style", default=None, help="intraday/swing/trend")
    fl.add_argument("--note", default="")
    fl.add_argument("--yes", action="store_true", help="跳过确认直接写入")
    fl.add_argument("--list", action="store_true", help="查看补录台账与待配对开仓")
    fl.add_argument("--undo", action="store_true", help="撤销最后一笔补录")
    fl.set_defaults(func=cmd_fill)

    w = sub.add_parser("watch", help="持仓监控与建议动作")
    w.add_argument("--price", type=float, default=None)
    w.add_argument("--live", action="store_true")
    w.add_argument("--equity", type=float, default=eq)
    w.set_defaults(func=cmd_watch)

    tc = sub.add_parser("tech", help="技术指标多维评级：KDJ/MACD/MA/RSI/布林/量能加权给出多空权重")
    tc.add_argument("--symbol", default=None,
                    help="品种，如 NI / NI2612；留空则用 data/ui_prefs.json 的默认品种（首次 NI）")
    tc.add_argument("--price", type=float, default=None, help="指定现价，默认最新收盘")
    tc.add_argument("--tf", default="daily", choices=["daily", "weekly"], help="日线/周线")
    tc.add_argument("--live", action="store_true", help="用实时价（需联网）")
    tc.add_argument("--chart", action="store_true",
                    help="附带结构化图表数据（供界面渲染为真图表，命令行可忽略）")
    tc.add_argument("--days", type=int, default=None,
                    help="本次图表回溯 N 根综合总分（5~120）；留空则读 data/ui_prefs.json 的默认（首次 30），仅 --chart 生效")
    tc.add_argument("--set-days", type=int, default=None, dest="set_days",
                    help="把默认根数存为 N（5~120），以后不填 --days 也生效；可单独执行")
    tc.add_argument("--all", action="store_true", dest="all_days",
                    help="全部可用历史（上限 = 本地行数-29）；结果写入 data/tech_daily_cache.json，下次直接调用")
    tc.add_argument("--set-all", action="store_true", dest="set_all",
                    help="把默认设为「全历史」，以后点开技术评级即出全历史（可单独执行）")
    tc.add_argument("--set-symbol", default=None, dest="set_symbol",
                    help="把默认品种存为 SYM（如 NI / CU / NI2612 会归一为 NI），以后不填 --symbol 也生效；可单独执行")
    tc.add_argument("--no-cache", action="store_true", dest="no_cache",
                    help="忽略缓存强制重算全历史，并把新结果写回缓存（算法/数据口径改动后用）")
    tc.add_argument("--extended", action="store_true",
                    help="叠加波动率 / 跨品种相对强弱 / 分组去相关（默认仍用经典 8 维口径）")
    tc.add_argument("--weights", default="", choices=["", "ic"],
                    help="权重来源：ic=用 tech-attr --save 的建议权重（需配合 --extended）")
    tc.add_argument("--no-rs", action="store_true", dest="no_rs",
                    help="扩展模式里跳过跨品种相对强弱（离线/无全品种数据时）")
    tc.add_argument("--sr-multi", action="store_true", dest="sr_multi",
                    help="扩展模式里支撑压力改用前 3 条按距离衰减加权")
    tc.set_defaults(func=cmd_tech)

    ts = sub.add_parser("tech-scan", help="全市场技术指标扫描，输出最强多/空信号")
    ts.add_argument("--tf", default="daily", choices=["daily", "weekly"])
    ts.add_argument("--top", type=int, default=10, help="各取前 N 名")
    ts.set_defaults(func=cmd_tech_scan)

    pm = sub.add_parser("postmortem", help="收盘复盘：当日交易放进K线做执行质量分析")
    pm.add_argument("--date", default=None, help="指定日期 YYYY-MM-DD，默认最近有交易的交易日")
    pm.add_argument("--symbol", default=None, help="只看某品种，如 NI / NI2612")
    pm.add_argument("--recent", type=int, default=0, help="最近 N 个交易日")
    pm.add_argument("--all", action="store_true", help="全部交易日")
    pm.set_defaults(func=cmd_postmortem)

    vc_placeholder_removed = None

    td = sub.add_parser("today", help="当日开仓记录（按开仓时间口径，含已平）")
    td.add_argument("--date", default=None, help="指定日期 YYYY-MM-DD，默认今天")
    td.add_argument("--cal", nargs="?", const="", default=None, metavar="YYYY-MM",
                    help="交易日历：按月看每日盈亏分布（默认当月）")
    td.add_argument("--json", action="store_true",
                    help="配合 --cal 输出 JSON（界面渲染用，命令行一般用不到）")
    td.add_argument("--all", action="store_true", help="不按日期筛，列出全部")
    td.add_argument("--live", action="store_true", help="未平仓取实时价")
    td.add_argument("--equity", type=float, default=eq)
    # 兼容界面/手工把日期写成裸位置参数：ni.py today 2026-11-11
    # （v2.20.5 前表单提示文字被当成 value，argparse 直接 rc=2）
    td.add_argument("date_pos", nargs="?", default=None,
                    help="(兼容) 直接跟 YYYY-MM-DD，等价于 --date")
    td.set_defaults(func=cmd_today)

    # ---------------------------------------------- 第一梯队：高级风控
    tv = sub.add_parser("tech-verify",
                        help="验证技术评级：历史上这套权重到底准不准")
    tv.add_argument("--symbol", default=None,
                    help="品种，默认 NI/SS/CU/RB/C 五个对照")
    tv.add_argument("--forward", type=int, default=5, help="前瞻天数，默认5")
    tv.add_argument("--bars", type=int, default=500,
                    help="回测最近多少天，默认500（越大越慢）")
    tv.add_argument("--step", type=int, default=1,
                    help="采样步长，1=每天；设2/3可提速")
    tv.set_defaults(func=cmd_techverify)

    ta = sub.add_parser("tech-attr",
                        help="分维度 IC 归因：哪个维度真有预测力，哪个在凑数")
    ta.add_argument("--symbol", default=None,
                    help="品种，逗号分隔可多个；留空=NI")
    ta.add_argument("--all", action="store_true",
                    help="NI/SS/CU/RB/C 五品种对照汇总（推荐，单品种易过拟合）")
    ta.add_argument("--forward", type=int, default=5, help="前瞻天数，默认5")
    ta.add_argument("--bars", type=int, default=400,
                    help="回测最近多少根，默认400")
    ta.add_argument("--step", type=int, default=2,
                    help="采样步长，默认2（设3可提速）")
    ta.add_argument("--save", action="store_true",
                    help="把建议权重存到 data/tech_attr.json")
    ta.set_defaults(func=cmd_tech_attr)

    vd = sub.add_parser("tech-validate",
                        help="多窗口样本外验证：评级到底有没有预测力")
    vd.add_argument("--symbol", default=None,
                    help="品种，逗号分隔可多个；留空=NI")
    vd.add_argument("--all", action="store_true",
                    help="五品种对照汇总（推荐，单品种易过拟合，约 1 分钟）")
    vd.add_argument("--forwards", default="1,5,10,20",
                    help="前瞻窗口，逗号分隔，1~60 日")
    vd.add_argument("--bars", type=int, default=600, help="回测最近多少根")
    vd.add_argument("--step", type=int, default=3, help="采样步长，默认3")
    vd.add_argument("--train", type=float, default=0.6,
                    help="训练段占比，默认0.6（其余为样本外）")
    vd.add_argument("--save", action="store_true",
                    help="生成完整 Markdown 报告 tech_validation_report.md")
    vd.add_argument("--json", action="store_true",
                    help="单品种模式附加结构化 JSON 输出")
    vd.set_defaults(func=cmd_tech_validate)

    fd = sub.add_parser("fund",
                        help="非价量数据：能力探测/期限结构/仓单库存/验证守门")
    fd.add_argument("--do", default="status", dest="do",
                    choices=["status", "show", "update", "verify",
                             "backfill", "probe", "probe-receipt",
                             "purge-fallback", "receipt-update",
                             "receipt-backfill", "receipt-status",
                             "receipt-show", "receipt-verify"],
                    help="默认 status；backfill=历史回填（独立序列），"
                         "update=采集，verify=样本外守门")
    fd.add_argument("--symbol", default=None,
                    help="品种，逗号分隔可多个；留空按默认")
    fd.add_argument("--as-of", default=None, dest="as_of",
                    help="回测截止日（按 available_date 过滤，防未来函数）")
    fd.add_argument("--date", default=None, help="数据日 YYYY-MM-DD")
    fd.add_argument("--ann-date", default=None, dest="ann_date",
                    help="公布日（晚于数据日时必填，决定 available_date）")
    fd.add_argument("--source", default="cffex",
                    choices=["shfe", "czce", "dce", "cffex"],
                    help="probe-receipt 的交易所公开页面")
    fd.add_argument("--offline", action="store_true",
                    help="probe=离线自检；update=强制降级 contracts.json")
    fd.add_argument("--save", action="store_true",
                    help="probe 落盘能力结果 / verify 落盘报告")
    fd.add_argument("--dry-run", action="store_true", dest="dry_run",
                    help="update 只看不写")
    fd.add_argument("--select", default="oi", choices=["oi", "calendar"],
                    help="近/远月选腿口径：oi=主力次主力，calendar=交割月最近")
    fd.add_argument("--weekly", action="store_true",
                    help="周报口径（available_date 再保守 +2 天）")
    fd.add_argument("--forwards", default="1,5,10,20",
                    help="verify 的前瞻窗口，逗号分隔")
    fd.add_argument("--timeout", type=float, default=45.0,
                    help="在线采集单次等待上限秒数，默认 45（每步均有限时）")
    fd.add_argument("--yes", action="store_true",
                    help="purge-fallback 时真正删除（默认只演练列出）")
    fd.add_argument("--allow-nontrading", action="store_true",
                    help="update 时允许非交易日落盘（默认周末/节假日跳过）")
    fd.add_argument("--allow-downgrade", action="store_true",
                    help="update 时允许降级快照覆盖同日在线快照（不建议）")
    fd.add_argument("--series", default="term", choices=["term", "hist"],
                    help="status/show/verify 的序列：term=逐日采集（默认），"
                         "hist=历史回填独立序列；绝不自动合并两份")
    fd.add_argument("--rseries", default="daily", choices=["daily", "hist"],
                    dest="rseries",
                    help="仓单命令的序列：daily=data/fund/receipt/ 逐日，"
                         "hist=data/fund/receipt_hist/ 回填独立序列")
    fd.add_argument("--days", type=int, default=300,
                    help="receipt-backfill 回填的交易日数，默认 300（上限 600）")
    fd.add_argument("--align", default="close", choices=["close", "avail"],
                    help="receipt-verify 收益起点：close=数据日收盘（与 term "
                         "同口径，1 日窗口是理论上界）；avail=可用日收盘（"
                         "收盘后发布的可交易口径）")
    fd.add_argument("--resume", action="store_true",
                    help="receipt-backfill 跳过 receipt_hist/ 里已落盘的日期"
                         "（网络抖动后重跑不重复请求）")
    fd.add_argument("--force-ipv4", action="store_true", dest="force_ipv4",
                    help="receipt-* 强制用 IPv4 解析 www.shfe.com.cn"
                         "（本机 IPv6 半损坏导致 connect 超时时可试）")
    fd.add_argument("--skip-preflight", action="store_true",
                    dest="skip_preflight",
                    help="跳过回填前的连通性预检（不建议）")
    fd.add_argument("--max-contracts", type=int, default=24,
                    dest="max_contracts",
                    help="backfill 最多订阅多少个月份合约（默认 24）")
    fd.set_defaults(func=cmd_fund)

    cw = sub.add_parser("caliber",
                        help="口径对齐：评级侧与 bottom_watch 侧数据源/字段/公式摊开对比（只读，不改判定）")
    cw.add_argument("--do", default="show", dest="do",
                    choices=["show", "compare"],
                    help="show=口径清单；compare=同日并排复核（不裁决）")
    cw.add_argument("--symbol", default="NI")
    cw.add_argument("--bars", default=None,
                    help="compare 用的日线；默认 data/history/NI0.csv")
    cw.add_argument("--as-of", dest="as_of", default=None,
                    help="compare 截止日 YYYY-MM-DD")
    cw.add_argument("--days", type=int, default=10,
                    help="compare 列出最近 N 根，默认 10")
    cw.add_argument("--save", action="store_true",
                    help="落盘报告到 data/caliber/")
    cw.set_defaults(func=cmd_caliber)

    xc = sub.add_parser("crosscheck",
                        help="仓位建议交叉验证：技术评级 vs 交易计划（只读，不裁决）")
    xc.add_argument("--equity", type=float, default=eq)
    xc.add_argument("--symbol", default="NI")
    xc.add_argument("--price", type=float, default=None)
    xc.add_argument("--atr", type=float, default=None)
    xc.add_argument("--style", default="swing",
                    help="单风格（默认 swing）")
    xc.add_argument("--styles", default=None,
                    help="多风格逗号分隔，如 swing,intraday（覆盖 --style）")
    xc.add_argument("--side", default=None,
                    help="不指定则跟随评级方向")
    xc.add_argument("--save", action="store_true",
                    help="落盘报告到 data/crosscheck/")
    xc.add_argument("--quiet", action="store_true")
    xc.set_defaults(func=cmd_crosscheck)

    fc = sub.add_parser("forecast",
                        help="走势预测→实质性建议；用采用/不采用反馈自我优化")
    fc.add_argument("--symbol", default="NI", help="品种，如 NI / NI2612")
    fc.add_argument("--horizon", type=int, default=5,
                    help="预测周期（交易日），默认5；1=日内")
    fc.add_argument("--style", default="intraday",
                    choices=["intraday", "swing", "trend"], help="交易风格")
    fc.add_argument("--price", type=float, default=None, help="指定现价")
    fc.add_argument("--equity", type=float, default=eq, help="账户权益")
    fc.add_argument("--do", default="",
                    choices=["", "adopt", "reject", "settle", "stats",
                             "weights", "list", "reset",
                             "backfill", "calibrate", "lab", "signs",
                             "coverage", "bench"],
                    help="留空=生成预测；backfill=历史回填；lab=实验室报告")
    fc.add_argument("--id", type=int, default=0, help="adopt/reject 的目标编号")
    fc.add_argument("--note", default="", help="备注，如不采用的原因")
    fc.add_argument("--yes", action="store_true", help="reset 确认")
    fc.set_defaults(func=cmd_forecast)

    pbk = sub.add_parser("pullback", aliases=["pb"],
                         help="收盘回落率 (最高价-收盘价)/收盘价×100：逐日数值+统计")
    pbk.add_argument("--symbol", default=None,
                     help="合约代码，多个用逗号分隔；省略则跑自选列表")
    pbk.add_argument("--last", type=int, default=20,
                     help="显示最近 N 条逐日数值，默认 20")
    pbk.add_argument("--all", action="store_true", help="列出全部逐日数值")
    pbk.add_argument("--add", default=None, metavar="CODES",
                     help="添加自选合约，逗号分隔")
    pbk.add_argument("--rm", default=None, metavar="CODES",
                     help="移除自选合约，逗号分隔")
    pbk.add_argument("--list", action="store_true", help="查看自选合约")
    pbk.add_argument("--detail", action="store_true",
                     help="多合约时一并打印每个合约的明细")
    pbk.add_argument("--json", action="store_true", help="输出 JSON（界面用）")
    pbk.set_defaults(func=cmd_pullback)

    vc = sub.add_parser("volcone", help="波动率锥：当前波动率的历史分位")
    vc.add_argument("--symbol", default=None, help="品种，默认 NI/SS/CU")
    vc.set_defaults(func=cmd_volcone)

    bg = sub.add_parser("budget", help="多持仓风险预算分配（相关性折算）")
    bg.add_argument("--risk", type=float, default=0.02, help="总风险预算，默认2%%")
    bg.add_argument("--sector", type=float, default=0.03, help="单板块上限，默认3%%")
    bg.add_argument("--equity", type=float, default=eq)
    bg.set_defaults(func=cmd_budget)

    ms = sub.add_parser("move-stop", help="移动止损（只接受有利方向，持久化）")
    ms.add_argument("--id", type=int, required=True, help="持仓 id")
    ms.add_argument("--price", type=float, required=True, help="新止损价")
    ms.add_argument("--reason", default="", help="备注，如 '达1R移至成本价'")
    ms.set_defaults(func=cmd_movestop)

    c = sub.add_parser("check", help="时段与日历风险")
    c.add_argument("--symbol", default="NI")
    c.set_defaults(func=cmd_check)

    lg = sub.add_parser("log", help="记录一笔交易")
    lg.add_argument("--symbol", default="NI")
    lg.add_argument("--style", default="intraday")
    lg.add_argument("--side", default="long")
    lg.add_argument("--price-in", type=float, required=True)
    lg.add_argument("--price-out", type=float, required=True)
    lg.add_argument("--qty", type=int, default=1)
    lg.add_argument("--note", default="")
    lg.add_argument("--violation", action="store_true")
    lg.add_argument("--opened-at", default=None,
                    help="开仓时间 YYYY-MM-DD HH:MM（补记用，便于按开仓日统计）")
    lg.add_argument("--equity", type=float, default=eq)
    lg.set_defaults(func=cmd_log)

    st = sub.add_parser("status", help="账户状态与熔断")
    st.add_argument("--equity", type=float, default=eq)
    st.set_defaults(func=cmd_status)

    rv = sub.add_parser("review", help="复盘统计与诊断")
    rv.add_argument("--equity", type=float, default=eq)
    rv.set_defaults(func=cmd_review)

    bt = sub.add_parser("backtest", help="蒙特卡洛回测")
    bt.add_argument("--symbol", default="NI")
    bt.add_argument("--style", default="intraday")
    bt.add_argument("--equity", type=float, default=eq)
    bt.add_argument("--n", type=int, default=200)
    bt.add_argument("--winrate", type=float, default=None)
    bt.add_argument("--rr", type=float, default=None)
    bt.set_defaults(func=cmd_backtest)

    ss = sub.add_parser("stress", help="单笔跳空压力测试")
    ss.add_argument("--symbol", default="NI")
    ss.add_argument("--style", default="intraday")
    ss.add_argument("--equity", type=float, default=eq)
    ss.add_argument("--qty", type=int, default=None)
    ss.set_defaults(func=cmd_stress)

    op = sub.add_parser("option", help="期权替代方案")
    op.add_argument("--symbol", default="NI")
    op.add_argument("--direction", default="long")
    op.add_argument("--contracts", type=int, default=2)
    op.add_argument("--price", type=float, default=None)
    op.add_argument("--equity", type=float, default=eq)
    op.set_defaults(func=cmd_option)

    mo = sub.add_parser("monitor", help="全品种联动监控（46品种）")
    mo.add_argument("--equity", type=float, default=eq)
    mo.add_argument("--sectors", default=None, help="按板块，如 有色,黑色")
    mo.add_argument("--symbols", default=None, help="按品种，如 NI,SS,CU")
    mo.add_argument("--detail", action="store_true", help="显示品种明细")
    mo.add_argument("--focus", default="NI", help="标记关注品种")
    mo.set_defaults(func=cmd_monitor)

    pf = sub.add_parser("portfolio", help="组合层风险（相关性折算）")
    pf.add_argument("--equity", type=float, default=eq)
    pf.set_defaults(func=cmd_portfolio)

    gp = sub.add_parser("gap", help="开盘跳空预警（LME vs 内盘）")
    gp.add_argument("--equity", type=float, default=eq)
    gp.set_defaults(func=cmd_gap)

    cp = sub.add_parser("compare", help="品种对比")
    cp.add_argument("--equity", type=float, default=eq)
    cp.add_argument("--live", action="store_true")
    cp.set_defaults(func=cmd_compare)

    cd = sub.add_parser("card", help="生成A4操作卡片")
    common(cd)
    cd.add_argument("--out", default=None)
    cd.add_argument("--format", choices=["png", "html"], default="png",
                    help="png=图片（matplotlib，需中文字体）；"
                         "html=网页（浏览器渲染，中文必定正常，推荐 Windows 用）")
    cd.set_defaults(func=cmd_card)

    ex = sub.add_parser("export", help="导出Excel")
    ex.add_argument("--out", default=None)
    ex.add_argument("--equity", type=float, default=eq)
    ex.set_defaults(func=cmd_export)

    db = sub.add_parser("dashboard", help="生成HTML仪表盘")
    db.add_argument("--out", default=None)
    db.add_argument("--equity", type=float, default=eq)
    db.set_defaults(func=cmd_dashboard)

    wz = sub.add_parser("wizard", help="交互式下单向导")
    wz.add_argument("--symbol", default="NI")
    wz.add_argument("--style", default="intraday")
    wz.add_argument("--side", default="long")
    wz.add_argument("--price", type=float, default=None)
    wz.add_argument("--qty", type=int, default=None,
                    help="自定义手数；不填则交互询问，默认取风险预算倒推值")
    wz.add_argument("--equity", type=float, default=eq)
    wz.set_defaults(func=cmd_wizard)

    cal = sub.add_parser("calendar", help="风险日历（休市/提保/无夜盘/跳空）")
    cal.add_argument("--do", default="show", choices=["show", "refresh"],
                     help="show=显示（默认） / refresh=重建节假日与休市日")
    cal.add_argument("--days", type=int, default=60,
                     help="覆盖未来 N 天，默认 60")
    cal.add_argument("--net", action="store_true",
                     help="refresh 时联网获取节假日（默认只用本地库）")
    cal.set_defaults(func=cmd_calendar)

    cf = sub.add_parser("config", help="配置权益/费率/熔断/风格门禁")
    cf.add_argument("--equity", type=float, default=None)
    cf.add_argument("--fee", type=float, default=None)
    cf.add_argument("--circuit", nargs="*", default=None)
    cf.add_argument("--trend", default=None,
                    choices=["on", "off", "limited", "auto"],
                    help="trend 风格门禁：on 强制开放 / off 强制禁用 / "
                         "limited 限额 / auto 按数据自动判定（默认）")
    cf.add_argument("--loss-cap", type=float, default=None,
                    help="单笔亏损硬上限（元），watch 会在浮亏超此值时强制提示")
    cf.add_argument("--open-hour", default=None,
                    choices=["all", "long", "off"],
                    help="开盘一小时只看盘不操作：all=多空都拦（默认） / "
                         "long=只禁做多 / off=关闭")
    cf.add_argument("--open-hour-night", default=None, choices=["on", "off"],
                    help="是否连夜盘开盘 21:00-22:00 一起拦（默认 off，该时段数据中性）")
    cf.add_argument("--close-today", nargs=2, metavar=("SYM", "MULT"),
                    default=None,
                    help="校准平今仓手续费倍数：config --close-today NI 15；"
                         "MULT=1 表示不加收。查期货公司实际标准后填写")
    cf.add_argument("--auto-cache", default=None, choices=["on", "off"],
                    help="分析用缓存自动保鲜：相关性/参考价等陈旧时"
                         "自动按本地日线重建（默认 on）")
    cf.set_defaults(func=cmd_config)

    cp = sub.add_parser("compound", help="长期复利目标（逐年达标/未达标/超预期）")
    cp.add_argument("--rate", type=float, default=None, help="年化，如 0.10（默认取配置或 10%%）")
    cp.add_argument("--years", type=int, default=None, help="年数，默认 40")
    cp.add_argument("--save", action="store_true", help="把当前年化/年数设为默认")
    cp.add_argument("--flow-end", action="store_true",
                    help="追加本金年末并入、当年不计息（默认并入期初、参与计息）")
    cp.add_argument("--table", action="store_true",
                    help="附带结构化表格数据（供界面渲染为真表格，命令行可忽略）")
    cp.add_argument("--chart", action="store_true",
                    help="附带结构化图表数据（供界面渲染为真图表，命令行可忽略）")
    cp.set_defaults(func=cmd_compound)

    cs = sub.add_parser("cash", help="出入金与本金（收益率分母）")
    cs.add_argument("--do", default=None,
                    choices=["deposit", "withdraw", "set-initial", "reset"],
                    help="deposit入金 / withdraw出金 / set-initial设初始入金 / reset清空流水")
    cs.add_argument("--amount", type=float, default=None, help="金额")
    cs.add_argument("--date", default=None, help="日期，如 2026-08-15")
    cs.add_argument("--note", default="", help="备注")
    cs.set_defaults(func=cmd_cash)

    pt = sub.add_parser("patch", help="补齐逐笔缺口：手续费 / 开仓时间")
    pt.add_argument("--id", type=int, default=None, help="笔号，如 23")
    pt.add_argument("--fee", type=float, default=None, help="手续费（补字段，不改盈亏）")
    pt.add_argument("--opened", default=None, help="开仓时间，如 \"2026-07-15 09:00\"")
    pt.add_argument("--fix-fee", action="store_true",
                    help="批量补全部 fee=0（建议值=同品种中位数）")
    pt.add_argument("--dry-run", action="store_true", help="演练，不写盘")
    pt.add_argument("--yes", action="store_true", help="跳过确认")
    pt.set_defaults(func=cmd_patch)

    ch = sub.add_parser("cache", help="缓存管理：查看新鲜度 / 一键重建")
    ch.add_argument("--do", default="status",
                    choices=["status", "refresh", "add-cal"])
    ch.add_argument("--stale", type=int, default=7,
                    help="陈旧阈值（天），默认 7")
    ch.add_argument("--focus", default="NI",
                    help="关注品种根代码；分钟线新鲜度以它为准（默认 NI）")
    ch.add_argument("--only", default=None,
                    choices=["all", "corr", "atr", "slip", "calendar", "price",
                             "future"],
                    help="只重建某一项；future=清理未来日期的K线")
    ch.add_argument("--no-backup", action="store_true",
                    help="清理未来数据时不备份（默认会备份到 data/backup_future）")
    ch.add_argument("--net", action="store_true",
                    help="refresh 时一并联网更新日线")
    ch.add_argument("--max-age", type=float, default=0,
                    help="--net 时跳过 N 小时内已更新的品种")
    ch.add_argument("--days", type=int, default=120,
                    help="日历滚动生成天数，默认 120")
    ch.add_argument("--date", default=None, help="add-cal：日期 2026-01-01")
    ch.add_argument("--desc", default="", help="add-cal：说明")
    ch.set_defaults(func=cmd_cache)

    ab2 = sub.add_parser(
        "aibrief",
        help="生成给 AI 分析的只读上下文包（不联网、不调模型、不写交易数据）")
    ab2.add_argument("--stdout", action="store_true",
                     help="打印到终端而不写文件")
    ab2.add_argument("--full", action="store_true",
                     help="含品种适配等重模块")
    ab2.add_argument("--days", type=int, default=None,
                     help="只统计最近 N 天")
    ab2.add_argument("--out", default=None, help="指定输出路径")
    ab2.add_argument("--do", default=None, choices=["validate", "audit"],
                     help="validate=逐笔数据质量校验；audit=手续费逐笔对账")
    ab2.add_argument("--top", type=int, default=15,
                     help="audit 时显示的笔数，默认 15")
    ab2.set_defaults(func=cmd_aibrief)

    dt = sub.add_parser("data", help="数据资产清单（本地存储状态）")
    dt.add_argument("--verify", action="store_true", help="校验完整性")
    dt.add_argument("--reset", action="store_true")
    dt.add_argument("--hard", action="store_true")
    dt.set_defaults(func=cmd_data)

    import archive as AR  # 全量周期常量（FULL_EVERY_DAYS）在 archive 里定义
    ab = sub.add_parser("autobackup", help="自动备份入口（定时任务调用）")
    ab.add_argument("--tier", default="auto",
                    choices=["auto", "essential", "full"],
                    help="auto=平时关键数据，每 N 天自动做一次全量（默认 auto）")
    ab.add_argument("--full-every", dest="full_every", type=int,
                    default=AR.FULL_EVERY_DAYS,
                    help=f"auto 档位做全量的周期（天，默认 {AR.FULL_EVERY_DAYS}）")
    ab.add_argument("--out", default=None)
    ab.add_argument("--quiet", action="store_true")
    ab.add_argument("--report", action="store_true", help="输出完整报告")
    ab.set_defaults(func=cmd_autobackup)

    pt = sub.add_parser("port", help="手机↔电脑数据互通")
    pt.add_argument("--export", action="store_true")
    pt.add_argument("--import-android", dest="import_android", default=None)
    pt.add_argument("--replace", action="store_true")
    pt.add_argument("--out", default=None)
    pt.set_defaults(func=cmd_port)

    bk = sub.add_parser("backup", help="备份到本地硬盘（换机用）")
    bk.add_argument("--tier", default="essential", choices=["essential", "full"])
    bk.add_argument("--out", default=None, help="输出目录，默认项目 backups/")
    bk.add_argument("--dir", default=None, help="设置外部备份目录")
    bk.add_argument("--label", default=None)
    bk.add_argument("--list", action="store_true", help="列出现有备份")
    bk.set_defaults(func=cmd_backup)

    rs = sub.add_parser("restore", help="从备份还原（换机用）")
    rs.add_argument("--path", required=True)
    rs.add_argument("--verify-only", action="store_true", dest="verify_only")
    rs.add_argument("--dry-run", action="store_true", dest="dry_run")
    rs.add_argument("--force", action="store_true")
    rs.set_defaults(func=cmd_restore)

    sn = sub.add_parser("snapshot", help="本地快照（误操作回滚）")
    sn.add_argument("--restore", default=None, help="快照目录名")
    sn.add_argument("--file", default=None, help="只还原指定文件")
    sn.set_defaults(func=cmd_snapshot)

    bf = sub.add_parser("brief", help="导出账户快照（Markdown，供粘贴给AI分析）")
    bf.add_argument("--symbol", default="NI", help="品种，如 NI / NI2612")
    bf.add_argument("--out", default=None, help="输出文件路径，默认存到 data/snapshot/")
    bf.add_argument("--live", action="store_true", help="用实时价（需联网），默认走本地缓存")
    bf.add_argument("--quiet", action="store_true", help="只写文件不在屏幕打印全文")
    bf.set_defaults(func=cmd_brief)

    cs = sub.add_parser("cost", help="成本与盈亏平衡胜率")
    cs.add_argument("--symbol", default="NI")
    cs.add_argument("--qty", type=int, default=1)
    cs.add_argument("--price", type=float, default=None)
    cs.add_argument("--style", default="intraday")
    cs.add_argument("--rr", type=float, default=None,
                    help="盈亏比（默认取你的实测值，无记录时 2.0）")
    cs.add_argument("--freq", type=int, default=None,
                    help="每月交易笔数（默认取你的实测频率，无记录时 20）")
    cs.add_argument("--close-today", action="store_true", help="按平今仓费率")
    cs.add_argument("--table", action="store_true", help="多品种对比")
    cs.add_argument("--top", type=int, default=15)
    cs.add_argument("--equity", type=float, default=eq)
    cs.add_argument("--live", action="store_true")
    cs.set_defaults(func=cmd_cost)

    cr = sub.add_parser("corr", help="品种相关性矩阵")
    cr.add_argument("--pair", default=None, help="NI,SS")
    cr.add_argument("--holdings", default=None, help="NI,SS,CU")
    cr.add_argument("--scan", choices=["hedge","risk"], default=None,
                    help="hedge=找负相关对冲工具；risk=危机时低估风险的配对")
    cr.set_defaults(func=cmd_corr)

    scn = sub.add_parser("scenario", help="极端情景库（历史极端事件回放）")
    scn.add_argument("--id", default=None, help="情景ID：wt2020/lme_ni2022/flash2016/zcm2021/ic2015")
    scn.add_argument("--do", default=None, choices=["list", "apply"])
    # ⚠ 曾硬编码 100000.0 —— 账户调到 100 万后，情景回放仍按 10 万算，
    #   损失金额与"占账户%"全错 10 倍，而用户看不出（金额量级没变）。
    #   全项目仅此一处 --equity 没走 default_equity()，必须统一。
    scn.add_argument("--equity", type=float, default=eq)
    scn.set_defaults(func=cmd_scenario)

    cs2 = sub.add_parser("cost-sens", help="平今手续费敏感度（回测成本修正）")
    cs2.add_argument("--symbol", default=None)
    cs2.add_argument("--family", default="donchian")
    cs2.add_argument("--n-min", type=int, default=20, dest="n_min")
    cs2.add_argument("--n-day", type=int, default=55, dest="n_day")
    cs2.set_defaults(func=cmd_cost_sens)

    sf = sub.add_parser("signif", help="显著性检验：策略 vs 随机入场")
    sf.add_argument("--symbol", default=None)
    sf.add_argument("--family", default="donchian",
                    choices=["donchian", "ma_cross", "atr_chan"])
    sf.add_argument("--params", default=None)
    sf.add_argument("--n", type=int, default=55)
    sf.add_argument("--style", default="swing")
    sf.add_argument("--sim", type=int, default=200)
    sf.set_defaults(func=cmd_signif)

    sg = sub.add_parser("signal", help="信号模块（实验性·默认关闭）")
    sg.add_argument("--do", default="now", choices=["now", "bt", "wf"])
    sg.add_argument("--symbol", default="NI")
    sg.add_argument("--family", default="donchian",
                    choices=["donchian", "ma_cross", "atr_chan"])
    sg.add_argument("--params", default=None, help="如 n=20 或 fast=5,slow=20")
    sg.add_argument("--style", default="swing")
    sg.add_argument("--train", type=int, default=500)
    sg.add_argument("--test", type=int, default=120)
    sg.add_argument("--step", type=int, default=120)
    sg.add_argument("--enable", action="store_true", help="必须显式开启")
    sg.set_defaults(func=cmd_signal)

    ac = sub.add_parser("atr-compare", help="真实日内ATR vs 折算近似对比")
    ac.add_argument("--symbol", default=None)
    ac.set_defaults(func=cmd_atr_compare)

    hs = sub.add_parser("history", help="真实历史数据：抓取/ATR/摘要")
    hs.add_argument("--do", default="show",
                    choices=["update", "atr", "show", "meta"])
    hs.add_argument("--symbol", default=None,
                    help="不填则更新全部品种（show 默认 NI）")
    hs.add_argument("--rebuild-atr", action="store_true")
    hs.add_argument("--min", action="store_true",
                    help="更新日线后一并更新分钟线(5/15/60)，仅连续合约支持")
    hs.add_argument("--full", action="store_true",
                    help="强制全量重抓（首次本就自动全量；用于修复残缺数据）")
    hs.add_argument("--max-age", type=float, default=0,
                    help=">0 时距上次更新不足 N 小时就跳过联网，如 --max-age 6")
    hs.add_argument("--no-bars", action="store_true", dest="no_bars",
                    help="跳过日线更新后的周/月/年线自动重建（默认自动重建）")
    hs.set_defaults(func=cmd_history)

    br = sub.add_parser("bar",
                        help="周/月/年 K 线：由本地日线聚合，不联网")
    br.add_argument("--do", default="status",
                    choices=["rebuild", "show", "status"])
    br.add_argument("--symbol", default=None,
                    help="如 NI / NI0；rebuild 不填=全部品种，show 默认 NI")
    br.add_argument("--tf", default="M,Y",
                    help="W / M / Y 或 weekly,monthly,yearly；rebuild 可逗号分隔")
    br.add_argument("-n", type=int, default=18, help="show 显示最近 N 根")
    br.add_argument("--chart", action="store_true",
                    help="show 附带每根涨跌幅柱状图")
    br.set_defaults(func=cmd_bar)

    ck = sub.add_parser("calc",
                        help="自定义算式：取任意合约任意日期的价位做四则运算")
    ck.add_argument("--expr", default=None,
                    help="如 (NI0@2026-10-23.high-NI0@2026-10-23.close)"
                         "/NI0@2026-10-23.close*100")
    ck.add_argument("--preset", default=None,
                    help="常用算式，如 gap(隔夜跳空) / chg(日涨幅) / pos(收盘位置)"
                         " / body(实体) / tr(真实波幅) / upper(上影线)"
                         " / lower(下影线) / amp(振幅) / settle(收盘偏离结算)")
    ck.add_argument("--symbol", default=None, help="--preset 用的合约，如 NI0")
    ck.add_argument("--date", default=None,
                    help="--preset 用的日期，如 2026-10-23")
    ck.add_argument("--tf", default="daily",
                    help="--preset 用的周期：daily / 5 / 15 / 30 / 60")
    ck.add_argument("--json", action="store_true",
                    help="输出 JSON（界面算式构建器用）")
    ck.set_defaults(func=cmd_calc)

    sy2 = sub.add_parser("strategy", help="交易策略：多维联动分析+完整策略+历史验证")
    sy2.add_argument("--symbol", default=_cli_default_symbol(),
                     help="品种或合约；不填跟最近成交合约 / 已存默认品种走")
    sy2.add_argument("--style", default="intraday",
                     choices=["intraday", "swing", "trend"])
    sy2.add_argument("--price", default=None, help="指定现价，默认取本地最新收盘")
    sy2.add_argument("--update", action="store_true", help="先联网补全日线与分钟线")
    sy2.add_argument("--no-bt", action="store_true", help="跳过规则回测（更快）")
    sy2.add_argument("--equity", default=None, help="临时指定账户权益")
    sy2.add_argument("--json", action="store_true", help="输出 JSON（供界面/AI 使用）")
    sy2.set_defaults(func=cmd_strategy)

    cc = sub.add_parser("contract-cmp", help="合约月份对比（选月/移仓）")
    cc.add_argument("--codes", default="", help="逗号分隔，如 NI2611,NI2612")
    cc.add_argument("--base", default=None, help="只给品种代码，自动取活跃月份")
    cc.add_argument("--style", default="swing")
    cc.set_defaults(func=cmd_contract_cmp)

    ct = sub.add_parser("contract", help="真实合约月份、到期日与移仓分析")
    ct.add_argument("--symbol", default="NI")
    ct.add_argument("--refresh", action="store_true")
    ct.add_argument("--timeout", type=int, default=12)
    ct.add_argument("--style", default="swing")
    ct.add_argument("--expiry", action="store_true",
                        help="显示到期日推算")
    ct.set_defaults(func=cmd_contract)

    sc = sub.add_parser("screener", help="品种筛选：挑出适合账户的品种")
    sc.add_argument("--equity", type=float, default=eq)
    sc.add_argument("--style", default="swing")
    sc.add_argument("--sector", default=None, help="逗号分隔，如 农产品,能化")
    sc.add_argument("--sectors", default=None, help="--sector 的别名")
    sc.add_argument("--exch", default=None, help="SHFE/DCE/CZCE/INE/CFFEX")
    sc.add_argument("--live", action="store_true", help="先用实时价更新行情")
    sc.add_argument("--legacy", action="store_true",
                    help="用旧版引擎 analytics.screen（按风险预算反推手数）")
    sc.add_argument("--max-nx", type=float, default=2.0, help="名义敞口上限(倍)，仅 --legacy")
    sc.add_argument("--max-limit", type=float, default=0.05)
    sc.add_argument("--min-qty", type=int, default=2)
    sc.add_argument("--top", type=int, default=25)
    sc.set_defaults(func=cmd_screener)

    sp2 = sub.add_parser("spread", help="价差/套利风控")
    sp2.add_argument("--pair", default="NI-SS", help="如 NI-SS")
    sp2.add_argument("--style", default="swing")
    sp2.add_argument("--equity", type=float, default=eq)
    sp2.add_argument("--ratio-a", type=int, default=1)
    sp2.add_argument("--ratio-b", type=int, default=1)
    sp2.set_defaults(func=cmd_spread)

    be = sub.add_parser("breakeven", help="盈亏平衡价（含手续费与滑点）")
    be.add_argument("--symbol", default="NI")
    be.add_argument("--side", default=None, choices=["long", "short"],
                    help="方向；不填则自动取当前持仓方向")
    be.add_argument("--price", type=float, default=None,
                    help="入场价；不填则自动取持仓开仓价，其次实时价")
    be.add_argument("--qty", type=int, default=None,
                    help="手数；不填则自动取持仓手数，其次 1 手")
    be.add_argument("--no-position", action="store_true",
                    help="忽略当前持仓，只按给定价或实时价计算")
    be.add_argument("--order-type", default="market")
    be.add_argument("--close-today", type=float, default=1.0)
    be.add_argument("--equity", type=float, default=eq)
    be.set_defaults(func=cmd_breakeven)

    kl = sub.add_parser("kelly", help="期望值与凯利仓位")
    kl.add_argument("--winrate", type=float, required=True)
    kl.add_argument("--rr", type=float, default=None,
                    help="盈亏比（默认取你的实测值，无记录时 2.0）")
    kl.add_argument("--symbol", default=None)
    kl.add_argument("--style", default="swing")
    kl.add_argument("--fraction", type=float, default=0.25)
    kl.add_argument("--risk", type=float, default=None)
    kl.add_argument("--equity", type=float, default=eq)
    kl.set_defaults(func=cmd_kelly)

    dp = sub.add_parser("depth", help="盘口流动性与动态止损")
    dp.add_argument("--symbol", default="NI")
    dp.add_argument("--style", default="intraday")
    dp.add_argument("--equity", type=float, default=eq)
    dp.set_defaults(func=cmd_depth)

    sl = sub.add_parser("slip", help="滑点建模与校准")
    sl.add_argument("--import-csv", default=None)
    sl.add_argument("--add", default=None, help="'NI,buy,1,stop,123000,123010'")
    sl.add_argument("--calibrate", action="store_true")
    sl.add_argument("--symbol", default=None)
    sl.add_argument("--session", default="")
    sl.add_argument("--note", default="")
    sl.set_defaults(func=cmd_slip)

    lv = sub.add_parser("levels", help="关键价位与信号检测")
    lv.add_argument("--symbol", default="NI")
    lv.add_argument("--price", type=float, default=None)
    lv.set_defaults(func=cmd_levels)

    br = sub.add_parser("bt-real", help="真实历史回测（基于日线库）")
    br.add_argument("--symbol", default="NI")
    br.add_argument("--strategy", default="donchian", help="donchian/atr/ma")
    br.add_argument("--n", type=int, default=20)
    br.add_argument("--style", default="swing")
    br.add_argument("--rr", type=float, default=None,
                    help="（该回测按固定 1R 风险计算，此参数不参与换算）")
    br.add_argument("--equity", type=float, default=eq)
    br.set_defaults(func=cmd_btreal)

    op2 = sub.add_parser("optimize", help="参数寻优（含过拟合警告）")
    op2.add_argument("--symbol", default="NI")
    op2.add_argument("--equity", type=float, default=eq)
    op2.set_defaults(func=cmd_optimize)

    stp = sub.add_parser("statement", help="期货公司结算单导入（自动建仓）")
    stp.add_argument("--path", required=True, help="结算单文件 txt/csv/xlsx")
    stp.add_argument("--apply", action="store_true", help="写入持仓")
    stp.add_argument("--replace", action="store_true", help="覆盖已有持仓")
    stp.add_argument("--equity", type=float, default=eq)
    stp.set_defaults(func=cmd_statement)

    ip = sub.add_parser("import-pos", help="批量导入持仓CSV")
    ip.add_argument("--path", required=True)
    ip.add_argument("--equity", type=float, default=eq)
    ip.set_defaults(func=cmd_import_pos)

    if2 = sub.add_parser("import-fills",
                         help="成交流水导入（逐笔成交自动配对成完整交易）")
    if2.add_argument("--path", required=True, help="成交明细文件 xlsx/csv/txt")
    if2.add_argument("--apply", action="store_true", help="写入交易记录")
    if2.set_defaults(func=cmd_import_fills)



    sy = sub.add_parser("sync", help="生成腾讯文档同步报告")
    sy.add_argument("--out", default=None)
    sy.add_argument("--equity", type=float, default=eq)
    sy.add_argument("--push", action="store_true", help="直接推送到腾讯文档")
    sy.add_argument("--title", default=None)
    sy.set_defaults(func=cmd_sync)

    dy = sub.add_parser("daily", help="盘前简报（供定时任务调用）")
    dy.add_argument("--style", default="intraday")
    dy.add_argument("--equity", type=float, default=eq)
    dy.add_argument("--symbols", nargs="*", default=None, help="默认 NI SS")
    dy.add_argument("--sectors", default=None)
    dy.set_defaults(func=cmd_daily)

    # ------------------------------------------------ pythongo 桥接
    pg = sub.add_parser("pg", help="pythongo 桥接：本地算信号 → 无限易执行")
    pgs = pg.add_subparsers(dest="pgcmd", required=True)

    p1 = pgs.add_parser("order", help="生成单笔指令（手数/止损/目标本地算好）")
    p1.add_argument("--contract", required=True, help="合约，如 NI2612 / 沪镍2612")
    p1.add_argument("--side", default="long", choices=["long", "short"])
    p1.add_argument("--style", default="swing")
    p1.add_argument("--equity", type=float, default=eq)
    p1.add_argument("--price", type=float, default=None)
    p1.add_argument("--qty", type=int, default=None, help="手工指定手数")
    p1.add_argument("--rr", type=float, default=None)
    p1.set_defaults(func=cmd_pg_order)

    p2 = pgs.add_parser("signal", help="取本地信号 → 指令（无信号则不开仓）")
    p2.add_argument("--contract", required=True)
    p2.add_argument("--family", default="donchian")
    p2.add_argument("--style", default="swing")
    p2.add_argument("--equity", type=float, default=eq)
    p2.add_argument("--rr", type=float, default=None)
    p2.set_defaults(func=cmd_pg_signal)

    p3 = pgs.add_parser("close", help="生成平仓指令")
    p3.add_argument("--contract", required=True)
    p3.add_argument("--side", default="long", choices=["long", "short"],
                    help="原持仓方向")
    p3.add_argument("--qty", type=int, default=0, help="平仓手数，0=全平")
    p3.set_defaults(func=cmd_pg_close)

    p4 = pgs.add_parser("export", help="导出信号文件 + PythonGO 策略脚本")
    p4.add_argument("--contracts", nargs="+", required=True,
                    help="可多个，如 NI2612 CU2612")
    p4.add_argument("--side", default="long", choices=["long", "short"])
    p4.add_argument("--style", default="swing")
    p4.add_argument("--equity", type=float, default=eq)
    p4.add_argument("--use-signal", action="store_true",
                    help="按本地信号生成（无信号的合约跳过）")
    p4.add_argument("--family", default="donchian")
    p4.add_argument("--live", action="store_true",
                    help="生成真实下单脚本（默认只打印不下单）")
    p4.add_argument("--investor", default="", help="资金账号")
    p4.set_defaults(func=cmd_pg_export)

    # 纪律层命令（处置效应/风格归因/成本/方向/反事实/曲线/分批/频率/适配/路径/退化/追踪止盈）
    DC.register(sub)
    TC.register(sub)
    LIVE.register(sub)
    VERIFY.register(sub)
    EXPAND.register(sub)

    a = ap.parse_args(_with_positional_symbol(ap, sys.argv[1:]))

    # 统一校验 --style：全系统共用同一张风格表，非法值过去要等到
    # engine.build_plan / analytics 深处才 KeyError，满屏 Traceback。
    _st = getattr(a, "style", None)
    if _st is not None and _st not in E.STYLES:
        print(f"  未知风格：{_st}")
        print(f"  可用：{' / '.join(E.STYLES)}")
        return

    a.func(a)


if __name__ == "__main__":
    try:
        import safeio
        safeio.install()
    except Exception:
        pass
    try:
        main()
    except UnicodeEncodeError:
        try:
            import safeio
            safeio.install()
        except Exception:
            pass
        sys.stderr.write(
            "\n[编码错误] 输出含当前终端无法显示的字符。"
            "已尝试切换 UTF-8，请重跑；仍失败可在命令前加："
            "set PYTHONIOENCODING=utf-8\n")
        sys.exit(3)
