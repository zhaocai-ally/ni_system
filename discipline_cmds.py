# -*- coding: utf-8 -*-
"""
discipline_cmds.py —— 纪律层命令（discipline.py 的 CLI 表现层）

命令：
  discipline   纪律总览：处置效应 / 风格归因 / 成本 / 方向 / 反事实
  curve        资金曲线（ASCII + HTML）
  scale        分批建仓 / 减仓计划
  freq         交易频率预算
  fit          品种适配度（含全市场扫描）
  roadmap      能力建设路径
  decay        策略退化监控
  trail-tp     追踪止盈（持久化，watch 会显示）

另有两个"内嵌闸门"函数，被 cmd_watch / cmd_plan 调用：
  behavior_alerts()   —— 盘中行为提醒（处置效应、亏损硬上限、方向偏好）
  trend_block()       —— trend 风格门禁
  plan_pathways()     —— plan 被拒时的可达路径
"""
import os
import json
import argparse

import engine as E
import universe as U
import analytics
import discipline as D
import charts

LINE = "=" * 76
THIN = "-" * 76
HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "data", "trail_tp.json")


def _money(x):
    return f"{x:,.0f}"


def _print_kv(k, v, w=14):
    print(f"  {k:<{w}}{v}")


def _emit(payload):
    """输出结构化图表（界面据此画 SVG；命令行原文视图下不可见）"""
    charts.emit(payload)


# ============================================================ discipline
def cmd_discipline(a):
    tr, cfg, eq, init, fr = D.load_ctx()
    print(LINE)
    print("  交易纪律体检")
    print(f"  样本 {len(tr)} 笔   权益 {_money(eq)}   本金 {_money(init)}")
    print(LINE)

    if not tr:
        print("  无交易记录")
        print(LINE)
        return

    # ---- 1 处置效应
    d = D.disposition(tr)
    print("  【一】处置效应（赚小钱 / 亏大钱）")
    print(THIN)
    if d.get("ok"):
        print(f"  盈利 {d['n_win']} 笔   均值 {_money(d['win_mean'])}   "
              f"标准差 {_money(d['win_std'])}   极差 {_money(d['win_range'])}")
        print(f"  亏损 {d['n_loss']} 笔   均值 {_money(d['loss_mean'])}   "
              f"标准差 {_money(d['loss_std'])}   极差 {_money(d['loss_range'])}")
        print(THIN)
        print(f"  亏损离散 / 盈利离散 = {d['dispersion_ratio']:.2f} 倍   "
              f"等级：{d['level']}")
        print(f"  盈利集中度：{d['win_cluster_pct']*100:.0f}% 的盈利 "
              f"挤在 {_money(min(t['pnl'] for t in tr if t.get('pnl',0)>0) + d['win_range']*0.25)} 元以内")
        if d["hold_win"] and d["hold_loss"]:
            print(f"  平均持有：盈利 {d['hold_win']:.1f}h   亏损 {d['hold_loss']:.1f}h   "
                  f"→ 亏损单拿得{'更久' if d['hold_loss']>d['hold_win'] else '更短'}")
        if d["n_hold_unknown"]:
            print(f"  （{d['n_hold_unknown']} 笔缺开仓时间，未纳入持有统计）")
        print(THIN)
        print(f"  → {d['verdict']}")
        print("  → 对策：盈利端用追踪止盈（trail-tp），亏损端用硬上限（见下）")
    else:
        print("  样本不足（需同时有盈利与亏损笔）")
    print(LINE)

    # ---- 2 风格归因
    sb = D.style_breakdown(tr)
    print("  【二】风格归因 —— 谁抽走了利润")
    print(THIN)
    print(f"  {'风格':<10}{'笔数':>6}{'合计':>12}{'均值':>10}{'胜率':>8}{'剔除后':>12}")
    for k, v in sorted(sb["groups"].items(), key=lambda x: x[1]["pnl"]):
        print(f"  {k:<10}{v['n']:>6}{_money(v['pnl']):>12}"
              f"{_money(v['avg']):>10}{v['win_rate']*100:>7.0f}%"
              f"{_money(v['ex_pnl']):>12}")
    print(THIN)
    print(f"  实际合计 {_money(sb['total'])}")
    worst = min(sb["groups"].items(), key=lambda x: x[1]["pnl"])
    print(f"  ⛔ 最差风格：{worst[0]}  {_money(worst[1]['pnl'])} 元   "
          f"剔除后为 {_money(worst[1]['ex_pnl'])} 元"
          f"（{worst[1]['ex_pnl']/sb['total']:.2f}×）" if sb["total"] else "")
    print(LINE)

    # ---- 3 成本
    c = D.cost_burn(tr, fr, eq)
    print("  【三】成本与频率")
    print(THIN)
    if c.get("ok"):
        print(f"  总手续费 {_money(c['total_fee'])} 元 / {c['span_days']} 天")
        print(f"  手续费 / 毛利 = {c['fee_bite']*100:.1f}%   （{c['bite_level']}）")
        print(f"  月均 {_money(c['per_month'])} 元   年化 {_money(c['per_year'])} 元 "
              f"= 本金 {c['year_pct']*100:.1f}%   [{c['level']}]")
        if not c["span_reliable"]:
            print(f"  ⚠ 样本仅 {c['span_days']} 天，年化为外推值，参考即可")
        print(f"  频率 {c['n_per_month']:.1f} 笔/月   每笔期望 {_money(c['expect_per_trade'])} 元")
        print(THIN)
        print(f"  → 硬判据：赚到的毛利有 {c['fee_bite']*100:.0f}% 交给了手续费，"
              f"不依赖外推")
    print(LINE)

    # ---- 4 方向偏好
    s = D.side_bias(tr)
    print("  【四】方向偏好")
    print(THIN)
    print(f"  {'方向':<8}{'笔数':>6}{'占比':>8}{'合计':>12}{'均值':>10}{'胜率':>8}")
    for k, v in sorted(s["groups"].items(), key=lambda x: -x[1]["n"]):
        print(f"  {k:<8}{v['n']:>6}{v['share']*100:>7.0f}%"
              f"{_money(v['pnl']):>12}{_money(v['avg']):>10}{v['win_rate']*100:>7.0f}%")
    print(THIN)
    for k, v in s["recent8"].items():
        print(f"  最近8笔 {k}：{_money(v)} 元")
    best_side = max(s["groups"].items(), key=lambda x: x[1]["pnl"])
    worst_side = min(s["groups"].items(), key=lambda x: x[1]["pnl"])
    print(f"  → 偏好 {max(s['groups'].items(), key=lambda x:x[1]['n'])[0]} "
          f"({max(v['share'] for v in s['groups'].values())*100:.0f}%)，"
          f"但贡献最高的是 {best_side[0]}（{_money(best_side[1]['pnl'])}）")
    if worst_side[1]["pnl"] < 0:
        print(f"  ⚠ {worst_side[0]} 合计为负（{_money(worst_side[1]['pnl'])}）")
    print(LINE)

    # ---- 5 反事实
    cf = D.counterfactual(tr, a.cap)
    print("  【五】反事实 —— 执行到位值多少钱")
    print(THIN)
    real = cf["real"]
    print(f"  实际            {_money(real)} 元")
    print(f"  亏损严控 -{a.cap:.0f}   {_money(cf['capped'])} 元   "
          f"(+{_money(cf['capped_gain'])})")
    for sc in cf["scenarios"]:
        print(f"  亏损≤{a.cap:.0f} + 盈利让到{sc['target']:<5} "
              f"{_money(sc['pnl'])} 元  (+{_money(sc['pnl']-real)})")
    print(THIN)
    print(f"  → 仅把止损执行到位，就值 {_money(cf['capped_gain'])} 元 "
          f"= 本金的 {cf['capped_gain']/init*100:.1f}%")
    print("  → 这比任何新策略、新指标都值钱")
    print(LINE)

    # ---- 6 trend 门禁
    g = D.trend_gate(cfg, tr)
    print("  【六】风格门禁")
    print(THIN)
    if g.get("has"):
        print(f"  trend：{g['n']} 笔  {_money(g['pnl'])} 元  胜率 {g['win_rate']*100:.0f}%")
        print(f"  状态：{'开放' if g['enabled'] is True else ('禁用' if g['enabled'] is False else '限额')}")
        print(f"  依据：{g.get('reason')}")
        if g.get("ex_without") is not None:
            print(f"  不做 trend 的水平：{_money(g['ex_without'])} 元")
    else:
        print("  无 trend 记录")
    print(THIN)
    print("  手动覆盖：ni.py config --trend on|off|limited|auto")
    print(LINE)

    # ---- 7 开盘一小时
    print("  【七】开盘一小时「只看盘不操作」")
    print(THIN)
    _rule = (cfg.get("open_hour_rule") or "block_all").lower()
    _map = {"block_all": "all", "block_long": "long", "off": "off"}
    _r = _map.get(_rule, "all")
    print(f"  当前规则：{_r}（{OPEN_HOUR_RULE_DESC.get(_rule, '')}）")
    print(f"  生效窗口：日盘 09:00-10:00（周一至周五）"
          + ("、夜盘 21:00-22:00" if cfg.get("open_hour_night") else ""))
    print(THIN)
    print("  依据（timing，NI 主连 60 分钟，730 个交易日，去趋势）：")
    print("    日盘① 09:00  相对均值 -43（最弱）  做多 -97（全场最差）")
    print("    日盘⑤ 14:00  相对均值 +43（最强）")
    print("    09:00 做空在持 1/2/3/4 时段上为 +84/+92/+85/+50（四跨度一致）")
    print(THIN)
    print("  ⚠ 不对称：这一小时做空统计上最强。全禁是保守选择，")
    print("    想保留做空机会：ni.py config --open-hour long")
    print("  切换：ni.py config --open-hour all|long|off")
    print(LINE)


# ============================================================ curve
def cmd_curve(a):
    tr, cfg, eq, init, fr = D.load_ctx()
    flows = D._flows(cfg)
    r = D.equity_curve(tr, init, flows)
    pts = r.get("points") or []
    print(LINE)
    print("  资金曲线")
    print(f"  本金 {_money(init)}   当前 {_money(eq)}   "
          f"样本 {r.get('n_trades', len(pts))} 笔")
    print(LINE)
    # 出入金口径：只显示并入的数，并说明顶部「当前」含浮盈、期末不含
    if r.get("n_flows") or r.get("n_flows_skipped"):
        print(f"  出入金        {r.get('n_flows', 0)} 笔，"
              f"净 {float(r.get('net_flow', 0)):+,.2f} 元（已并入曲线）")
        if r.get("n_flows_skipped"):
            print(f"  ⚠ {r['n_flows_skipped']} 笔流水日期/金额无效，未参与计算")
        print(THIN)
    if len(pts) < 2:
        print("  样本不足")
        print(LINE)
        return
    print(f"  期末权益      {_money(r['final'])} 元"
          + ("（不含浮盈 = 本金+净出入金+逐笔已实现盈亏；"
             "顶部「当前」为账户权益，含浮盈）" if flows else ""))
    print(f"  峰值          {_money(r['peak'])} 元")
    print(f"  最大回撤      {r['mdd']*100:.2f}%")
    print(THIN)
    for ln in D.curve_chart(r["points"], width=a.width, height=a.height):
        print(ln)
    # 结构化图表：界面「美化视图」渲染为真折线图（命令行不带 --chart 则无）
    if getattr(a, "chart", False):
        pts = r["points"]
        _emit(charts.line(
            "资金曲线",
            [p["date"] for p in pts],
            [{"name": "权益", "values": [p["equity"] for p in pts]}],
            unit="元",
            baseline={"value": float(init), "label": "本金"},
            meta=[["样本", "%d 笔" % len(pts)],
                  ["期末", _money(r["final"]) + " 元"],
                  ["峰值", _money(r["peak"]) + " 元"],
                  ["最大回撤", "%.2f%%" % (r["mdd"] * 100)]],
        ))
    print(THIN)
    # 按月的净利
    mon = {}
    for p in r["points"]:
        k = p["date"][:7]
        mon[k] = mon.get(k, 0) + p["pnl"]
    print("  月度净利")
    for k in sorted(mon):
        v = mon[k]
        bar = "█" * max(1, int(abs(v) / 200)) if abs(v) >= 200 else "▏"
        print(f"    {k}  {_money(v):>9}  {bar}")
    print(THIN)
    if getattr(a, "chart", False):
        ks = sorted(mon)
        _emit(charts.bar(
            "月度净利", ks, [mon[k] for k in ks], unit="元", zero=True,
            meta=[["亏损月份", "%d / %d" % (len([k for k in ks if mon[k] < 0]),
                                            len(ks))],
                  ["零开仓月", ", ".join([k for k in ks if abs(mon[k]) < 1]) or "无"]],
        ))
    zero = [k for k, v in mon.items() if abs(v) < 1]
    if zero:
        print(THIN)
        print(f"  ⚠ 零开仓月份：{', '.join(zero)} —— 资金被套，机会成本未计")
    # 连续失血检测
    print(THIN)
    neg = [k for k in sorted(mon) if mon[k] < 0]
    print(f"  亏损月份 {len(neg)}/{len(mon)}：{', '.join(neg) if neg else '无'}")
    print(LINE)


# ============================================================ scale
def cmd_scale(a):
    tr, cfg, eq, init, fr = D.load_ctx()
    r = D.scale_plan(a.symbol, a.side, a.qty, eq, cfg,
                     px=a.price, n_tranche=a.tranche)
    print(LINE)
    _nm = U.ALL.get(a.symbol, {}).get('name') or a.symbol
    print(f"  分批{'减仓' if a.mode=='out' else '建仓'}计划  "
          f"{_nm}({a.symbol})  "
          f"{'做多' if a.side=='long' else '做空'} {a.qty} 手")
    print(LINE)
    if not r["ok"]:
        print("  " + r.get("msg", ""))
        print(LINE)
        return
    print(f"  参考价 {_money(r['px'])}   ATR {r['atr_pct']*100:.2f}%   "
          f"止损宽 {_money(r['stop_w'])} 元/手")
    print(f"  1 手保证金 {_money(r['margin1'])} = 账户 {r['margin_share']*100:.0f}%")
    print(f"  风险可开 {r['max_lots_by_risk']:.2f} 手   "
          f"保证金可开 {r['max_lots_by_margin']:.2f} 手")
    print(THIN)

    if a.mode == "out":
        print("  减仓阶梯（先锁利润，剩余移动止损）")
        print(f"  {'档位':<8}{'数量':>8}{'触发价':>12}{'ATR':>8}{'锁定':>10}")
        cum = 0
        for x in r["exits"]:
            cum += x["qty"]
            lock = x["qty"] * r["stop_w"] * x["atr"]
            print(f"  {x['label']:<8}{x['qty']:>8.2f}{_money(x['at']):>12}"
                  f"{x['atr']:>7.1f}×{_money(lock):>10}")
        print(THIN)
        print("  → 第一档到价后，剩余仓位止损上移至成本价（必不亏）")
        print("  → 第二档到价后，剩余仓位止损上移至第一档触发价")
        print("  → 这直接对冲处置效应：盈利端不再 300~400 就跑光")
    else:
        print("  加仓阶梯（只在浮盈达阈值后加）")
        print(f"  {'触发价':>12}{'本次加':>10}{'累计':>8}{'累计风险':>12}")
        for x in r["adds"]:
            print(f"  {_money(x['trig']):>12}{x['qty']:>10.2f}"
                  f"{x['cum_qty']:>8.2f}{_money(x['cum_risk']):>12}")
        print(THIN)
        print(f"  ⚠ 加仓前提：账户能承受累计风险 {_money(r['budget'])} 元")
        if r["adds"] and r["adds"][-1]["cum_risk"] > r["budget"]:
            print("  ⛔ 累计风险超单笔预算 —— 禁止加仓，先减总量")
    print(LINE)


# ============================================================ freq
def cmd_freq(a):
    tr, cfg, eq, init, fr = D.load_ctx()
    if a.set_cap:
        cfg["freq_cap_month"] = int(a.set_cap)
        try:
            E.save_config()
        except Exception:
            pass
        import json as _j
        p = os.path.join(HERE, "data", "config.json")
        try:
            with open(p, "r", encoding="utf-8") as f:
                c = _j.load(f)
            c["freq_cap_month"] = int(a.set_cap)
            with open(p, "w", encoding="utf-8") as f:
                _j.dump(c, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"  ⚠ 写入失败：{e}")
        print(f"  月度笔数上限已设为 {int(a.set_cap)}")
        print(LINE)
        return

    r = D.freq_budget(tr, cfg, eq)
    print(LINE)
    print("  交易频率预算")
    print(LINE)
    print(f"  本月（{r['cur_month']}）已开 {r['cur_n']} 笔   "
          f"上限 {r['cap']}   剩余 {r['left']}")
    if r["over"]:
        print(f"  ⛔ 已达上限 —— 本月停止开新仓，只做平仓与复盘")
    print(THIN)
    print(f"  {'月份':<10}{'笔数':>6}{'手续费':>10}{'净盈亏':>12}")
    for k in sorted(r["months"]):
        v = r["months"][k]
        print(f"  {k:<10}{v['n']:>6}{_money(v['fee']):>10}{_money(v['pnl']):>12}")
    print(THIN)
    print(f"  月均手续费 {_money(r['avg_month_fee'])} 元")
    print(f"  建议上限（让年成本 < 本金 10%）：{r['suggest_cap']} 笔/月")
    print(THIN)
    print(f"  设置：ni.py freq --set-cap {r['suggest_cap']}")
    print(LINE)


# ============================================================ fit
def cmd_fit(a):
    tr, cfg, eq, init, fr = D.load_ctx()
    loss_cap = float(cfg.get("loss_cap") or 1000.0)
    mg_cap = float(cfg.get("fit_margin_cap") or 0.40)
    print(LINE)
    print(f"  品种适配度   账户 {_money(eq)} 元   "
          f"单笔风险预算 {_money(loss_cap)} 元（纪律线）")
    print(f"  另受保证金上限约束：单品种占用不超过 {mg_cap*100:.0f}%")
    print(LINE)
    if a.symbol:
        r = D.fit_report(a.symbol, eq, cfg)
        if not r["ok"]:
            print("  " + r["msg"])
            print(LINE)
            return
        print(f"  {r['name']}({r['sym']})  现价 {_money(r['px'])}   "
              f"乘数 {r['mult']}  ATR {r['atr_pct']*100:.2f}%")
        print(THIN)
        print(f"  1 手保证金      {_money(r['margin'])} 元 = 账户 {r['margin_share']*100:.1f}%")
        print(f"  1 手止损额      {_money(r['stop_w'])} 元"
              f"（ATR% {r['atr_pct']*100:.2f}%，口径：{r.get('atr_src','—')}）")
        print(f"  单笔预算        {_money(r['budget'])} 元")
        print(f"  风险可开        {r['max_lots']:.2f} 手")
        print(THIN)
        print(f"  判定：{r['fit']} —— {r['verdict']}")
        if r.get("need_equity"):
            print(f"  或把单笔风险提到 {(r['stop_w']/eq)*100:.2f}% 才可开 1 手（不建议）")
        print(LINE)
        return

    rows = D.fit_scan(eq, cfg)
    ok = [x for x in rows if x["max_lots"] >= 1]
    no = [x for x in rows if x["max_lots"] < 1]
    # 止损合规但被保证金上限压到 1 手以下的，单独成组——这类最容易看漏
    mg = [x for x in no if x.get("limit_by") == "保证金"]
    stop_no = [x for x in no if x.get("limit_by") != "保证金"]
    print(f"  可做（1 手风险在预算内）  {len(ok)} 个")
    print(THIN)
    print(f"  {'品种':<8}{'现价':>10}{'1手保证金':>11}{'占比':>7}"
          f"{'1手止损':>10}{'可开':>7}{'限制':>8}")
    print("  （1 手止损 = 1×ATR×乘数，ATR 优先取真实实测值；"
          "命令间数字不同多半是 ATR 口径不同，见 --symbol 单品种输出的『口径』）")
    for x in ok[:a.top]:
        print(f"  {x['sym']:<8}{_money(x['px']):>10}{_money(x['margin']):>11}"
              f"{x['margin_share']*100:>6.0f}%{_money(x['stop_w']):>10}"
              f"{x['max_lots']:>7.2f}{x.get('limit_by',''):>8}")
    if len(ok) > a.top:
        print(f"  … 另有 {len(ok)-a.top} 个可做品种未显示，加 --top {len(ok)} 看全")
    if mg:
        print(THIN)
        print(f"  不适配（止损合规但保证金超限）  {len(mg)} 个")
        for x in mg[:6]:
            print(f"    {x['sym']:<6} 1手保证金占 {x['margin_share']*100:.0f}% "
                  f"→ 最多 {x['max_lots']:.2f} 手")
    print(THIN)
    print(f"  不可做（1 手就超预算）  {len(stop_no)} 个")
    for x in stop_no[:a.top]:
        print(f"    {x['sym']:<6} 需权益 {_money(x.get('need_equity',0))} 元")
    if len(stop_no) > a.top:
        print(f"    … 另有 {len(stop_no)-a.top} 个未显示，"
              f"加 --top {max(len(ok), len(stop_no))} 看全")
    print(THIN)
    print("  → 核心矛盾：账户越小，可选品种越少；"
          "强行做不适配品种 = 全进全出无调节余地")
    print(LINE)


# ============================================================ roadmap
def cmd_roadmap(a):
    tr, cfg, eq, init, fr = D.load_ctx()
    r = D.roadmap(tr, cfg, eq, init)
    print(LINE)
    print("  能力建设路径")
    print(LINE)
    if not r.get("ok"):
        print("  无交易记录")
        print(LINE)
        return
    print("  【当前水平】")
    print(f"  胜率 {r['win_rate']*100:.1f}%   均盈 {_money(r['avg_win'])}   "
          f"均亏 {_money(r['avg_loss'])}   盈亏比 {r['rr']:.2f}")
    print(f"  每笔期望 {_money(r['ev'])} 元 = {r['ev_r']:+.3f}R   "
          f"（1R = {_money(r['R'])}）")
    print(f"  盈亏平衡胜率 {r['breakeven_wr']*100:.1f}%   "
          f"每笔成本 {_money(r['fee_per_trade'])} 元")
    print(THIN)
    print(f"  当前月均 {_money(r['cur_per_month'])} 元   "
          f"目标（年化 {a.target*100:.0f}%）需月均 {_money(r['need_per_month'])} 元")
    gap = r["need_per_month"] - r["cur_per_month"]
    print(f"  缺口 {_money(gap)} 元/月")
    print(THIN)
    print("  【改善路径】（同样的 26 笔，改规则后的结果）")
    print(f"  {'方案':<26}{'合计':>12}{'增量':>12}")
    real = r["steps"][0]["pnl"] - r["steps"][0]["gain"]
    print(f"  {'实际':<26}{_money(real):>12}{'—':>12}")
    for s in r["steps"]:
        print(f"  {s['label']:<26}{_money(s['pnl']):>12}{'+'+_money(s['gain']):>12}")
    print(THIN)
    b = r["best"]
    print(f"  ★ 最优组合：{b['label']}")
    print(f"    {_money(b['pnl'])} 元（+{_money(b['gain'])}）"
          f"  = 现在的 {b['pnl']/real:.2f} 倍")
    print(THIN)
    print("  【结论】")
    if r["ev_r"] < 0.1:
        print(f"  ⚠ 每笔期望仅 {r['ev_r']:.3f}R，边际极薄 —— "
              f"靠提高频率放大收益会同步放大成本，不可行")
    print("  优先级：① 禁用 trend ② 亏损硬上限 ③ 盈利端追踪止盈 ④ 降频")
    print("  这四条不需要任何新策略、新指标，纯规则改动，当天生效")
    print(LINE)


# ============================================================ decay
def cmd_decay(a):
    r = D.decay_check(a.symbol)
    print(LINE)
    print("  策略退化监控")
    print(LINE)
    if not r.get("ok"):
        print("  " + r.get("msg", ""))
        print(THIN)
        print("  用法：")
        print(f"    1. ni.py strategy --symbol {a.symbol} --save-baseline   # 建立基线")
        print("    2. 之后每次跑 strategy 会自动更新 last")
        print("    3. ni.py decay                                       # 对比")
        print(LINE)
        return
    print(f"  {'策略':<14}{'基线胜率':>9}{'当前胜率':>9}{'基线盈亏':>11}"
          f"{'当前盈亏':>11}{'退化':>8}{'状态':>9}")
    for x in r["items"]:
        print(f"  {x['key']:<14}{x['base_wr']*100:>8.0f}%{x['now_wr']*100:>8.0f}%"
              f"{_money(x['base_pnl']):>11}{_money(x['now_pnl']):>11}"
              f"{x['drop']*100:>7.0f}%{x['level']:>9}")
    print(THIN)
    bad = [x for x in r["items"] if "失效" in x["level"]]
    if bad:
        print(f"  ⛔ {len(bad)} 个策略已失效 —— 停止使用，重新建立基线")
    else:
        print("  ✓ 无失效策略")
    print(LINE)


# ============================================================ trail-tp
def _load_state():
    if os.path.exists(STATE):
        try:
            with open(STATE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_state(s):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)


def trail_tp_calc(p, px, atr_pct=None):
    """追踪止盈计算：回撤 N×ATR 离场"""
    sp = U.ALL.get(p["symbol"], {})
    mult = sp.get("mult", 1)
    ap = atr_pct or sp.get("atr_pct") or 0.012
    stop_w = px * mult * ap if px else 0
    entry = p["entry"]
    side = p["side"]
    qty = p.get("qty", 1)
    if side == "long":
        fav = (px - entry) * mult * qty
        peak_key = "peak"
    else:
        fav = (entry - px) * mult * qty
        peak_key = "peak"
    return {"fav": fav, "stop_w": stop_w, "mult": mult, "atr_pct": ap}


def cmd_trail_tp(a):
    pos = E.load_positions()
    st = _load_state()
    print(LINE)
    print("  追踪止盈")
    print(LINE)
    if not pos:
        print("  当前无持仓")
        print(LINE)
        return

    targets = [p for p in pos if (a.id is None or p["id"] == a.id)]
    if not targets:
        print(f"  未找到持仓 #{a.id}")
        print(LINE)
        return

    for p in targets:
        px = a.price
        if px is None:
            try:
                import ni as _ni
                px, _ = _ni._position_price(p)
            except Exception:
                px = None
        if px is None:
            px = p["entry"]
        c = trail_tp_calc(p, px)
        pid = str(p["id"])
        cur = st.get(pid, {})
        peak = cur.get("peak") or px
        # 更新峰值
        if p["side"] == "long":
            peak = max(peak, px)
        else:
            peak = min(peak, px)
        fav = c["fav"]
        # 回撤法：从峰值回撤 N×ATR 就走
        atr_price = c["stop_w"] / c["mult"] if c["mult"] else 0
        if p["side"] == "long":
            trail_px = peak - atr_price * a.atr_mult
        else:
            trail_px = peak + atr_price * a.atr_mult
        # 至少保护 a.lock 的浮盈
        lock_px = (p["entry"] + a.lock / c["mult"]) if p["side"] == "long" \
            else (p["entry"] - a.lock / c["mult"])
        if p["side"] == "long":
            final = max(trail_px, lock_px) if fav > 0 else trail_px
        else:
            final = min(trail_px, lock_px) if fav > 0 else trail_px

        print(f"  #{p['id']}  {U.ALL.get(p['symbol'],{}).get('name') or p['symbol']}"
              f" {'多' if p['side']=='long' else '空'} {p['qty']}手 @ {_money(p['entry'])}")
        print(f"      现价 {_money(px)}   峰值 {_money(peak)}   "
              f"浮动盈亏 {_money(fav)}")
        print(f"      ATR {c['atr_pct']*100:.2f}% = {_money(atr_price)} 元/吨")
        print(THIN)
        print(f"      回撤 {a.atr_mult}×ATR 止盈价   {_money(trail_px)}")
        print(f"      保底锁定 {_money(a.lock)} 元     {_money(lock_px)}")
        print(f"      → 建议止盈   {_money(final)}")
        if a.set:
            st[pid] = {"peak": peak, "trail": final, "atr_mult": a.atr_mult,
                       "lock": a.lock, "at": px}
            _save_state(st)
            print(f"      ✓ 已保存（watch 会显示）")
        else:
            print(f"      加 --set 保存这个止盈位")
        print(THIN)
    print("  → 用途：对冲处置效应，让盈利有机会跑过 300~400 元的机械止盈区")
    print(LINE)


# ============================================================ 内嵌闸门
def behavior_alerts(p, px, equity, tr, cfg, stt=None):
    """
    盘中行为提醒（供 cmd_watch 调用）。

    三条：
      1. 处置效应：浮盈进入历史止盈区 → 提示分批了结而非全跑
      2. 单笔亏损硬上限：浮亏超阈值 → 强提示
      3. 方向偏好：当前方向与历史贡献不符 → 提示
    """
    out = []
    sp = U.ALL.get(p["symbol"], {})
    mult = sp.get("mult", 1)
    qty = p.get("qty", 1)
    if p["side"] == "long":
        fav = (px - p["entry"]) * mult * qty
    else:
        fav = (p["entry"] - px) * mult * qty

    # ---- 1 处置效应阈值（历史盈利的集中上沿）
    d = D.disposition(tr)
    if d.get("ok"):
        wins = [t["pnl"] for t in tr if t.get("pnl", 0) > 0]
        band = min(wins) + (max(wins) - min(wins)) * 0.25
        cluster_top = max(wins)
        if fav >= band and fav < cluster_top:
            out.append(("⚠", f"浮盈 {_money(fav)} 已进入历史止盈区"
                             f"（{d['win_cluster_pct']*100:.0f}% 的盈利挤在 {_money(band)} 以内）"
                             f"—— 别急着全跑，用 scale --mode out 分三档"))
        elif fav >= cluster_top:
            out.append(("✓", f"浮盈 {_money(fav)} 已超过历史最大盈利 {_money(cluster_top)}"
                             f"—— 让利润奔跑，用 trail-tp 跟踪"))

    # ---- 2 单笔亏损硬上限
    cap = cfg.get("loss_cap") or 1000.0
    if fav <= -abs(cap):
        out.append(("⛔", f"浮亏 {_money(-fav)} 已超单笔硬上限 {_money(cap)}"
                          f"—— 历史实际均亏 {_money(abs(d.get('loss_mean',0)))} 是计划值的 "
                          f"2 倍，立刻执行止损"))
    elif fav < 0 and fav > -abs(cap):
        ratio = -fav / abs(cap)
        if ratio >= 0.7:
            out.append(("⚠", f"浮亏 {_money(-fav)} 已达硬上限的 {ratio*100:.0f}%"
                              f"（{_money(cap)}）—— 提前想好出场价"))

    # ---- 3 方向偏好
    s = D.side_bias(tr)
    g = s["groups"].get(p["side"])
    if g and g["pnl"] < 0 and g["n"] >= 5:
        out.append(("⚠", f"历史 {p['side']} {g['n']} 笔合计 {_money(g['pnl'])} 元"
                          f"（几乎白干）—— 本笔方向是你的偏好但非优势方向"))
    r8 = s["recent8"].get(p["side"])
    if r8 is not None and r8 < -500:
        out.append(("⚠", f"最近 8 笔 {p['side']} 合计 {_money(r8)} 元"
                          f" —— 该方向近期在失血"))
    return out


# ---------------------------------------------------------------- 开盘时段规则
#
# 数据依据（ni.py timing，NI 主连 60 分钟线，730 个交易日，去趋势口径）：
#
#   时段         相对均值    做多（持1时段）   做空（持1时段）
#   日盘① 09:00    -43          -97  ← 全场最差      +84  ← 全场最强
#   日盘⑤ 14:00    +43          +28               -41
#
#   固定跨度里，09:00 做空在持 1/2/3/4 个时段上分别为 +84/+92/+85/+50，
#   四个跨度方向一致 —— 比只看单时段可信。
#
# ⚠ 关键不对称：这一小时"不操作"是安全的，但"做空"在统计上其实是此时段
#   最强的方向。所以规则提供三档，默认按用户要求全禁（block_all）。
#
#   另：你实盘做多 20 笔（占 77%）合计仅 +8 元，而 09:00 恰恰是做多最差的
#   时段 —— 偏好方向 × 最差时段撞在一起，这是这条规则最实际的依据。

OPEN_HOUR_WINDOWS = {
    "day":   ((9, 0), (10, 0)),    # 日盘开盘一小时（09:00 ~ 10:00）
    "night": ((21, 0), (22, 0)),   # 夜盘开盘一小时（数据中性：相对均值 -1，默认不拦）
}

OPEN_HOUR_RULE_DESC = {
    "block_all":  "开盘一小时禁止开仓（多空都拦）",
    "block_long": "开盘一小时只禁做多（做空统计上是此时段最强方向）",
    "off":        "关闭（不拦）",
}


def _in_window(now, win):
    """判断 now 的时刻是否落在 (start, end) 分钟内。"""
    (sh, sm), (eh, em) = win
    cur = now.hour * 60 + now.minute
    return (sh * 60 + sm) <= cur < (eh * 60 + em)


def open_hour_block(now=None, side=None, cfg=None):
    """
    开盘一小时「只看盘不操作」闸门。

    返回 (code, reason)：
        code=True  → 拦截
        code=None  → 放行

    ⚠ 只在周一至周五生效（周末无交易，不拦）。
    ⚠ 夜盘开盘默认不拦（数据中性），需 cfg["open_hour_night"]=True 才启用。
    """
    import datetime as _dt
    cfg = cfg if cfg is not None else {}
    rule = (cfg.get("open_hour_rule") or "block_all").lower()
    if rule == "off":
        return None, None

    now = now if now is not None else _dt.datetime.now()
    if now.weekday() >= 5:          # 5=周六 6=周日
        return None, None

    hit_day = _in_window(now, OPEN_HOUR_WINDOWS["day"])
    hit_night = bool(cfg.get("open_hour_night")) and _in_window(
        now, OPEN_HOUR_WINDOWS["night"])

    if not (hit_day or hit_night):
        return None, None

    phase = "夜盘" if hit_night else "日盘"
    hhmm = now.strftime("%H:%M")

    # block_long：只拦做多
    if rule == "block_long":
        if (side or "").lower() == "long":
            return True, (f"现在是{phase}开盘一小时（{hhmm}）—— "
                          f"该时段做多历史最差（09:00 做多均值 -97 元/手，全场最低）")
        return None, None

    # block_all（默认）：多空都拦
    until = "22:00" if hit_night else "10:00"
    return True, (f"现在是{phase}开盘一小时（{hhmm}）—— "
                  f"规则：只看盘不操作，等 {until} 后再决策")


def pretrade_gate(sym, style, side, equity, plan=None, tr=None, cfg=None):
    """
    开仓前统一执法点 —— 纪律层唯一真正拦得住的地方。

    ⚠ 设计背景：此前 trend 门禁只挂在 plan 上、频率预算和亏损硬上限
      只挂在 watch/freq 上，cmd_open 一道闸门都没有。实测用
      `open --style trend` 能直接开仓成功 —— 纪律层退化成"显示器"。
      本函数把所有判据收拢到一处，由 cmd_open 强制调用。

    返回 {"blocked": bool, "blocks": [(icon,msg)], "warns": [(icon,msg)]}
        blocked=True  → 必须中止开仓（除非 --force，且会记账为违规）
        blocks        → 硬性拦截原因
        warns         → 不拦，但必须看到

    plan 传入 build_plan 的结果（含 stop / qty / r_amt / margin_pct）；
    传 None 时跳过依赖计划的判据（如 plan 命令被拒的场景）。
    """
    try:
        tr = tr if tr is not None else E.load_trades()
        cfg = cfg if cfg is not None else E.load_config()
    except Exception:
        return {"blocked": False, "blocks": [], "warns": []}

    blocks, warns = [], []

    # ---- 0 开盘一小时「只看盘不操作」
    try:
        _oh, _why = open_hour_block(side=side, cfg=cfg)
        if _oh is True:
            blocks.append(("⛔", "开盘一小时禁止开仓 —— %s" % _why))
    except Exception:
        pass

    # ---- 1 trend 风格门禁
    blk, why = trend_block(style, cfg, tr)
    if blk is True:
        blocks.append(("⛔", "风格 trend 已被禁用 —— %s" % (why or "")))
    elif blk == "limited":
        warns.append(("⚠", "风格 trend 处于限额状态 —— %s" % (why or "")))

    # ---- 2 月度频率预算（此前从未在开仓时校验）
    try:
        fb = D.freq_budget(tr, cfg, equity)
        if fb.get("over"):
            blocks.append(("⛔", "本月已开 %d 笔，达到上限 %d 笔"
                                 % (fb["cur_n"], fb["cap"])))
        elif fb.get("left", 99) <= 2:
            warns.append(("⚠", "本月剩余额度 %d 笔（上限 %d）"
                               % (fb["left"], fb["cap"])))
    except Exception:
        pass

    # ---- 3 单笔亏损硬上限（按计划止损宽度 × 手数，而不是等浮亏发生）
    if plan:
        cap = cfg.get("loss_cap") or 1000.0
        r_amt = plan.get("r_amt") or 0.0
        if r_amt > abs(cap) * 1.0:
            blocks.append(("⛔", "计划单笔风险 %s 元 > 硬上限 %s 元"
                                 % (_money(r_amt), _money(cap))))
        elif r_amt > abs(cap) * 0.7:
            warns.append(("⚠", "计划单笔风险 %s 元，已达硬上限 %s 元的 %.0f%%"
                               % (_money(r_amt), _money(cap),
                                  r_amt / abs(cap) * 100)))

        # 保证金占用过高：回测实测沪镍 1 手占 48%，峰值风险度 50.38%
        mp = plan.get("margin_pct") or 0.0
        if mp >= 0.40:
            warns.append(("⚠", "保证金占用 %.1f%% —— 超过 40%% 后无补救余地"
                               % (mp * 100)))

    # ---- 4 方向偏好：正在开的方向历史/近期是否在失血
    try:
        s = D.side_bias(tr)
        r8 = s["recent8"].get(side)
        if r8 is not None and r8 < -500:
            warns.append(("⚠", "最近 8 笔 %s 合计 %s 元 —— 该方向近期在失血"
                               % (side, _money(r8))))
    except Exception:
        pass

    return {"blocked": bool(blocks), "blocks": blocks, "warns": warns}


def trend_block(style, cfg, tr):
    """trend 门禁：返回 (blocked, reason)"""
    if style != "trend":
        return False, None
    g = D.trend_gate(cfg, tr)
    if g["enabled"] is False:
        return True, g.get("reason")
    if g["enabled"] == "limited":
        return "limited", g.get("reason")
    return False, None


def plan_pathways(sym, equity, cfg, stop_w=None, atr_pct=None):
    """
    plan 被拒时的可达路径 —— 不只说"不行"，要说"怎样才行"。
    """
    sp = U.ALL.get(sym, {})
    mult = sp.get("mult", 1)
    px = sp.get("px") or U.REF_PRICE.get(sym) or 0
    ap = atr_pct or sp.get("atr_pct") or 0.012
    if stop_w is None:
        stop_w = px * mult * ap
    risk_pct = cfg.get("risk_pct", 0.02)
    out = {
        "sym": sym, "stop_w": stop_w, "budget": equity * risk_pct,
        "risk_pct": risk_pct,
    }
    # 路径A：提高权益
    # ⚠ 曾只按【止损】算（stop_w / risk_pct），但 plan 被拒的真正原因常常是
    #   【保证金超限】—— 那和止损无关，权益再多也解除不了止损约束，
    #   反而会误导成"还差 532 元就够了"。
    #   实测 NI：止损反推 30,050 元，而保证金反推 23,126/0.40 = 57,815 元，
    #   两者差 27,765 元。必须取两条路径里【更苛刻】的那个。
    _mg_rate = D._firm_rate(sym)
    margin1 = px * mult * _mg_rate
    _mg_cap = float(cfg.get("margin_cap") or cfg.get("fit_margin_cap") or 0.40)
    need_by_stop = stop_w / risk_pct if risk_pct else 0
    need_by_margin = margin1 / _mg_cap if _mg_cap else 0
    if need_by_margin > need_by_stop:
        out["need_equity"] = need_by_margin
        out["need_reason"] = "保证金"
        out["need_detail"] = (f"1 手保证金 {margin1:,.0f} 元（公司费率 "
                              f"{_mg_rate*100:.0f}%），需权益 ≥ {need_by_margin:,.0f} "
                              f"元才能压到 {_mg_cap*100:.0f}% 以内")
    else:
        out["need_equity"] = need_by_stop
        out["need_reason"] = "止损"
        out["need_detail"] = (f"1 手止损 {stop_w:,.0f} 元，需权益 ≥ "
                              f"{need_by_stop:,.0f} 元才能压到 {risk_pct*100:.1f}% 以内")
    out["need_by_stop"] = need_by_stop
    out["need_by_margin"] = need_by_margin
    out["equity_gap"] = out["need_equity"] - equity
    # 路径B：提高风险比例（不推荐，给出代价）
    out["need_risk_pct"] = stop_w / equity
    # 路径C：换品种
    alts = []
    for s2, v in U.ALL.items():
        if s2 == sym:
            continue
        try:
            r = D.fit_report(s2, equity, cfg)
        except Exception:
            continue
        if r.get("ok") and r["max_lots"] >= 1:
            alts.append(r)
    alts.sort(key=lambda x: -x["max_lots"])
    out["alts"] = alts[:6]
    # 路径D：换风格（缩止损）
    out["styles"] = []
    for st_name, st in E.STYLES.items():
        w = stop_w / (sp.get("atr_pct", ap) / (ap or 0.012)) if ap else stop_w
        try:
            sm = st.get("stop_mult", 1)
            base = px * mult * ap
            w2 = base * sm / 1.0
            out["styles"].append({
                "style": st_name, "name": st.get("name"),
                "stop_w": w2, "ok": w2 <= equity * risk_pct,
                "need_equity": w2 / risk_pct,
            })
        except Exception:
            continue
    return out


def register(sub):
    """在 ni.py 的 subparsers 上注册本模块命令"""
    p = sub.add_parser("discipline", help="交易纪律体检：处置效应/风格归因/成本/方向/反事实")
    p.add_argument("--cap", type=float, default=1000.0,
                   help="反事实的亏损硬上限（默认 1000）")
    p.set_defaults(func=cmd_discipline)

    p = sub.add_parser("curve", help="资金曲线（ASCII+月度净利，识别失血形状）")
    p.add_argument("--width", type=int, default=60)
    p.add_argument("--height", type=int, default=14)
    p.add_argument("--chart", action="store_true",
                   help="附带结构化图表数据（供界面渲染为真图表，命令行可忽略）")
    p.set_defaults(func=cmd_curve)

    p = sub.add_parser("scale", help="分批建仓/减仓计划（对冲处置效应）")
    p.add_argument("--symbol", default="NI")
    p.add_argument("--side", default="long", choices=["long", "short"])
    p.add_argument("--qty", type=float, default=1)
    p.add_argument("--price", type=float, default=None)
    p.add_argument("--tranche", type=int, default=3)
    p.add_argument("--mode", default="out", choices=["in", "out"])
    p.set_defaults(func=cmd_scale)

    p = sub.add_parser("freq", help="交易频率预算（月度笔数上限+成本）")
    p.add_argument("--set-cap", type=int, default=None)
    p.set_defaults(func=cmd_freq)

    p = sub.add_parser("fit", help="品种适配度：1手保证金占比+风险可开手数")
    p.add_argument("--symbol", default=None, help="不填则全市场扫描")
    p.add_argument("--top", type=int, default=12)
    p.set_defaults(func=cmd_fit)

    p = sub.add_parser("roadmap", help="能力建设路径：从当前水平到目标的改善方案")
    p.add_argument("--target", type=float, default=0.20, help="目标年化（默认0.20）")
    p.set_defaults(func=cmd_roadmap)

    p = sub.add_parser("decay", help="策略退化监控：基线 vs 当前")
    p.add_argument("--symbol", default="NI")
    p.set_defaults(func=cmd_decay)

    p = sub.add_parser("trail-tp", help="追踪止盈（让利润奔跑，持久化）")
    p.add_argument("--id", type=int, default=None)
    p.add_argument("--price", type=float, default=None)
    p.add_argument("--atr-mult", type=float, default=1.5)
    p.add_argument("--lock", type=float, default=0.0, help="保底锁定浮盈金额")
    p.add_argument("--set", action="store_true", help="保存该止盈位")
    p.set_defaults(func=cmd_trail_tp)
