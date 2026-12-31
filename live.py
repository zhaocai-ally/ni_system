# -*- coding: utf-8 -*-
"""
live.py —— 第一档：让纪律层真正自动起来

现状问题（这是本模块存在的理由）：
  纪律层（discipline.py）目前是**被动的**——watch / trail-tp / 亏损硬上限
  都只在"你手动点命令"的那一刻才计算一次。你不点，它就永远不响。
  而亏损最大的两笔 trend（持有 756 小时、305 小时）恰恰是"没盯盘"造成的。

  所以纪律层现在是计算器，不是哨兵。本模块把它变成哨兵。

命令：
  daemon   行情守护进程：常驻轮询，触及止损/止盈/亏损上限主动告警
  alert    到价提醒（本地条件单）：增 / 删 / 查
  ticker   实时价格条：权益、持仓浮盈、最新价（界面可自动刷新）

告警落盘位置（界面据此轮询展示）：
  data/daemon_alerts.json   最近告警（含未读标记）
  data/daemon_state.json    守护心跳：上次运行时间、最新价、持仓快照
  data/alerts.json          到价提醒定义
"""
import os
import json
import time
import argparse
from datetime import datetime, timedelta

import engine as E
import market as M
import discipline_cmds as DC

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
LINE = "=" * 76
THIN = "-" * 76

ALERT_FILE = os.path.join(DATA, "alerts.json")
DAEMON_ALERTS = os.path.join(DATA, "daemon_alerts.json")
DAEMON_STATE = os.path.join(DATA, "daemon_state.json")

# v2.20.4 统一行情桥：ui_server 把常驻 TqSDK 会话的快照写在这里，
# 独立进程（daemon / alert / ni.py ticker / watch）都读它 —— 与实时盘口
# 卡片同源同价。不写这个桥时，顶栏浮盈走新浪/历史收盘，盘口走 TqSDK，
# 实测同一时刻相差 200 元/吨且浮盈方向从盈变亏。
QUOTE_HUB = os.path.join(DATA, "live_quotes.json")
HUB_MAX_AGE = 90.0        # 秒；超过就当桥已断，回落降级链，不拿陈价当实时价


def _now():
    return E.now().strftime("%Y-%m-%d %H:%M:%S")


def _money(x):
    return f"{x:,.0f}"


def _load(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, obj):
    os.makedirs(DATA, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _pos_code(p):
    """持仓取价键：优先具体合约 NI2612，没有才用抽象品种 NI。

    ⚠ 旧代码 daemon / ticker 一律拿 symbol="NI" 取价，抓的是主连 nf_NI0，
      与实际持仓 NI2612 是两个价 —— 这是「浮盈对不上盘口」的第二个原因。
    """
    return (str(p.get("contract") or "").strip().upper()
            or str(p.get("symbol") or "").strip().upper())


def _hub_quote(sym, contract=None):
    """读共享行情桥（界面常驻 TqSDK 会话写下的内存快照）。

    只认 source=tqsdk 的行：行情桥里绝不能混入降级价，否则
    「同源同价」就变成「同源同错价」。返回 dict 或 None。
    """
    try:
        d = _load(QUOTE_HUB, {})
        if not isinstance(d, dict):
            return None
        ts = float(d.get("updated_ts") or 0)
        if ts <= 0 or (time.time() - ts) > HUB_MAX_AGE:
            return None
        rows = d.get("rows") or {}
        if not isinstance(rows, dict):
            return None
        s = str(sym or "").strip().upper()
        c = str(contract or "").strip().upper()
        r = None
        for k in (c, s):
            if k and isinstance(rows.get(k), dict):
                r = rows[k]
                break
        if r is None and s:
            # positions 里 symbol 常是抽象品种 NI，桥里存的是 NI2612
            for k, v in rows.items():
                if (isinstance(v, dict) and isinstance(k, str)
                        and k.startswith(s) and k[len(s):].isdigit()):
                    r = v
                    break
        if not isinstance(r, dict):
            return None
        px = float(r.get("last") or 0)
        if px <= 0 or str(r.get("source", "")).lower() != "tqsdk":
            return None
        qt = str(r.get("quote_dt") or r.get("updated") or "")
        # tqsdk datetime 形如 2026-11-10 23:00:00.000000 → 只留 HH:MM:SS
        if " " in qt:
            qt = qt.split(" ", 1)[1][:8]
        return dict(
            px=px, live=True, hub=True, source="tqsdk",
            label="TqSDK 实时·与盘口同源",
            warn=str(r.get("warn") or ""), stale_days=0,
            quote_time=qt, updated=str(d.get("updated") or ""))
    except Exception:
        return None


def _quote(sym, contract=None):
    """全系统统一取价入口，返回 (price, source_label, warn, meta)。

    顺序：① 共享行情桥（TqSDK，与实时盘口同源）→ ② 新浪 → ③ 历史收盘
    → ④ 本地缓存。daemon / alert / ticker / watch / 界面顶栏与账户浮盈
    全部走这里，不再各自拉一条链。
    """
    h = _hub_quote(sym, contract)
    if h:
        return h["px"], h["label"], h["warn"], h
    key = str(contract or "").strip().upper() or str(sym or "").strip().upper()
    try:
        q, src, stale, warn = M.quote_resilient(key)
    except Exception as e:
        return 0.0, "行情源异常", "取价失败：%s" % str(e)[:120], dict(
            px=0.0, live=False, hub=False, source="error", label="行情源异常",
            warn="取价失败", stale_days=99, quote_time="")
    if not q:
        return 0.0, src, warn or "全部行情源不可用", dict(
            px=0.0, live=False, hub=False, source=src, label=src,
            warn=warn or "", stale_days=int(stale or 99), quote_time="")
    px = float(q.get("last") or 0.0)
    label = ("新浪（降级）" if str(src).startswith("实时") else src)
    return px, label, warn or "", dict(
        px=px, live=False, hub=False, source=src, label=label,
        warn=warn or "", stale_days=int(stale or 0),
        quote_time=str(q.get("time") or q.get("date") or ""))


def _px(sym):
    """兼容旧调用：返回 (price, source, warn)"""
    px, src, warn, _meta = _quote(sym)
    return px, src, warn


def _quote_summary(rows):
    """顶栏用的汇总口径：有任一持仓降级就整体标降级，不藏问题。"""
    if not rows:
        return dict(live=False, hub=False, label="无持仓", warn="",
                    stale_days=0, quote_time="")
    bad = [r for r in rows if not r.get("live")]
    if bad:
        pick = max(bad, key=lambda r: int(r.get("stale_days") or 0))
        return dict(live=False, hub=False, label=pick.get("source", "降级价"),
                    warn=pick.get("warn", ""),
                    stale_days=max(int(r.get("stale_days") or 0) for r in bad),
                    quote_time=pick.get("quote_time", ""))
    pick = rows[0]
    return dict(live=True, hub=True,
                label=pick.get("source", "TqSDK 实时·与盘口同源"),
                warn="", stale_days=0, quote_time=pick.get("quote_time", ""))


def _mult(sym):
    import universe as U
    base = sym
    while base and base[-1].isdigit():
        base = base[:-1]
    try:
        return float(U.ALL[base].get("mult", 1) or 1)
    except Exception:
        return 1.0


# ============================================================ 到价提醒

def cmd_alert(a):
    st = _load(ALERT_FILE, {"items": [], "seq": 1})

    if a.del_id is not None:
        before = len(st["items"])
        st["items"] = [x for x in st["items"] if x["id"] != a.del_id]
        _save(ALERT_FILE, st)
        print(f"  已删除 {before - len(st['items'])} 条")
        return

    if a.clear:
        n = len(st["items"])
        st["items"] = []
        _save(ALERT_FILE, st)
        print(f"  已清空 {n} 条")
        return

    if a.add:
        px, src, warn = _px(a.symbol)
        if px <= 0:
            print(f"  ⛔ 取不到 {a.symbol} 最新价（{warn}），无法设置")
            return
        item = dict(
            id=st["seq"], symbol=a.symbol.upper(), price=a.price,
            dir=a.dir, note=a.note or "", created=_now(),
            base_px=px, fired=False, fired_at=None)
        st["items"].append(item)
        st["seq"] += 1
        _save(ALERT_FILE, st)
        print(LINE)
        print("  到价提醒已设置")
        print(LINE)
        print(f"  #{item['id']}  {item['symbol']}  "
              f"{'≥' if a.dir=='above' else '≤'} {_money(a.price)}"
              f"   （当前 {_money(px)}）")
        if a.note:
            print(f"  备注：{a.note}")
        print(THIN)
        print("  ⚠ 这是本地提醒，不是交易所条件单——需要 daemon 在跑才会触发")
        print(f"    启动：python ni.py daemon --interval 60")
        print(LINE)
        return

    print(LINE)
    print("  到价提醒")
    print(LINE)
    if not st["items"]:
        print("  （无）")
        print(THIN)
        print("  新增：ni.py alert --add --symbol NI --price 118150 --dir below")
        print(LINE)
        return
    for it in st["items"]:
        px, src, warn = _px(it["symbol"])
        op = "≥" if it["dir"] == "above" else "≤"
        flag = " [已触发]" if it.get("fired") else ""
        dist = ""
        if px > 0:
            gap = (it["price"] - px) / px * 100
            dist = f"   现价 {_money(px)}  还差 {gap:+.2f}%"
        print(f"  #{it['id']}  {it['symbol']} {op} {_money(it['price'])}{flag}{dist}")
        if it.get("note"):
            print(f"         {it['note']}")
    print(LINE)


def _check_alerts(px_cache):
    """检查到价提醒，返回新触发的列表"""
    st = _load(ALERT_FILE, {"items": [], "seq": 1})
    fired = []
    changed = False
    for it in st["items"]:
        if it.get("fired"):
            continue
        sym = it["symbol"]
        if sym in px_cache:
            px, src, warn = px_cache[sym]
        else:
            px, src, warn = _px(sym)
            px_cache[sym] = (px, src, warn)
        if px <= 0:
            continue
        hit = (px >= it["price"]) if it["dir"] == "above" else (px <= it["price"])
        if hit:
            it["fired"] = True
            it["fired_at"] = _now()
            it["fired_px"] = px
            changed = True
            fired.append(dict(
                kind="到价提醒", level="info", symbol=sym,
                msg=f"#{it['id']} {sym} 已{'涨到' if it['dir']=='above' else '跌到'} "
                    f"{_money(px)}（触发线 {_money(it['price'])}）",
                note=it.get("note", ""), time=_now()))
    if changed:
        _save(ALERT_FILE, st)
    return fired


# ============================================================ 持仓检查

def _check_positions(px_cache):
    """检查持仓：止损 / 止盈 / 亏损硬上限 / 追踪止盈"""
    out = []
    pos = E.load_positions()
    if not pos:
        return out
    cfg = E.load_config()
    equity = float(cfg.get("equity", 0) or 0)
    loss_cap = float(cfg.get("loss_cap", 1000) or 1000)
    trail = DC._load_state()

    for p in pos:
        sym = p.get("symbol", "")
        code = _pos_code(p) or sym
        if code in px_cache:
            px, src, warn = px_cache[code]
        else:
            px, src, warn, _meta = _quote(code)
            px_cache[code] = (px, src, warn)
        if px <= 0:
            out.append(dict(kind="行情", level="warn", symbol=sym,
                            msg=f"取不到 {sym} 最新价（{warn}），无法监控",
                            time=_now()))
            continue
        mult = _mult(sym)
        side = 1 if p.get("side", "long") == "long" else -1
        entry = float(p.get("entry", 0) or 0)
        qty = float(p.get("qty", 1) or 1)
        pnl = (px - entry) * side * qty * mult
        st = dict(kind="持仓", level="info", symbol=sym,
                  msg=f"{sym} {'多' if side>0 else '空'} {qty:g} 手 @ {_money(entry)}"
                      f" → 现价 {_money(px)}  浮盈 {_money(pnl)}",
                  time=_now(), pnl=pnl)

        # 1) 止损
        stop = float(p.get("stop", 0) or 0)
        if stop > 0:
            hit = (px <= stop) if side > 0 else (px >= stop)
            if hit:
                out.append(dict(kind="止损", level="danger", symbol=sym,
                                msg=f"⛔ {sym} 已触及止损 {_money(stop)}"
                                    f"（现价 {_money(px)}）→ 立即平仓",
                                time=_now()))
        # 2) 目标
        tgt = float(p.get("target", 0) or 0)
        if tgt > 0:
            hit = (px >= tgt) if side > 0 else (px <= tgt)
            if hit:
                out.append(dict(kind="止盈", level="good", symbol=sym,
                                msg=f"✓ {sym} 已触及目标 {_money(tgt)}"
                                    f"（现价 {_money(px)}）→ 可考虑分批了结",
                                time=_now()))
        # 3) 亏损硬上限
        if pnl <= -abs(loss_cap):
            out.append(dict(kind="亏损上限", level="danger", symbol=sym,
                            msg=f"⛔ {sym} 浮亏 {_money(pnl)} 已超单笔上限 "
                                f"{_money(loss_cap)} → 纪律要求离场",
                            time=_now()))
        # 4) 追踪止盈
        t = trail.get(str(p.get("id")))
        if t:
            tp = float(t.get("trail_tp", 0) or 0)
            if tp > 0:
                hit = (px <= tp) if side > 0 else (px >= tp)
                if hit:
                    out.append(dict(kind="追踪止盈", level="warn", symbol=sym,
                                    msg=f"🎯 {sym} 触及追踪止盈位 {_money(tp)}"
                                        f"（现价 {_money(px)}）",
                                    time=_now()))
                st["msg"] += f"   止盈位 {_money(tp)}"
        # 5) 行为提醒（处置效应等）
        try:
            tr = E.load_trades()
            for _ic, txt in DC.behavior_alerts(p, px, equity, tr, cfg, t):
                out.append(dict(kind="行为", level=_ic, symbol=sym,
                                msg=txt, time=_now()))
        except Exception:
            pass
        out.append(st)
    return out


# ============================================================ 守护进程

def cmd_daemon(a):
    print(LINE)
    print("  行情守护进程")
    print(LINE)
    if a.once:
        _tick(a)
        print(LINE)
        return
    print(f"  间隔 {a.interval} 秒   最长运行 {a.minutes} 分钟   Ctrl+C 退出")
    print(f"  告警写入 data/daemon_alerts.json（界面可读）")
    print(THIN)
    deadline = time.time() + a.minutes * 60
    n = 0
    try:
        while time.time() < deadline:
            n += 1
            _tick(a, quiet=True, round_no=n)
            time.sleep(max(5, a.interval))
    except KeyboardInterrupt:
        print("\n  已停止")
    print(THIN)
    print(f"  共巡检 {n} 轮，告警见 data/daemon_alerts.json")
    print(LINE)


def _tick(a, quiet=False, round_no=1):
    px_cache = {}
    pos = E.load_positions()
    syms = sorted({_pos_code(p) for p in pos if _pos_code(p)} |
                  {it["symbol"] for it in _load(ALERT_FILE, {"items": []})["items"]})
    cfg = E.load_config()
    equity = float(cfg.get("equity", 0) or 0)

    # 行情快照
    quotes = []
    for s in syms:
        if not s:
            continue
        px, src, warn, meta = _quote(s)
        px_cache[s] = (px, src, warn)
        quotes.append(dict(symbol=s, px=px, source=src, warn=warn,
                           live=meta.get("live", False),
                           quote_time=meta.get("quote_time", ""),
                           stale_days=meta.get("stale_days", 0)))

    fired = _check_alerts(px_cache)
    pos_msgs = _check_positions(px_cache)
    all_msgs = fired + pos_msgs
    danger = [m for m in all_msgs if m.get("level") == "danger"]

    # 落盘
    old = _load(DAEMON_ALERTS, {"items": []})
    items = old.get("items", [])
    for m in all_msgs:
        m["read"] = False
        items.append(m)
    items = items[-200:]
    _save(DAEMON_ALERTS, {"items": items, "updated": _now()})
    _save(DAEMON_STATE, dict(
        updated=_now(), round=round_no, equity=equity,
        positions=len(pos), quotes=quotes,
        danger=len(danger), unread=sum(1 for x in items if not x.get("read"))))

    if not quiet:
        print(f"  巡检 #{round_no}   {_now()}")
        print(THIN)
        if not pos and not _load(ALERT_FILE, {"items": []})["items"]:
            print("  无持仓、无到价提醒 —— 守护进程无对象可监控")
            print("  开仓后会自动监控；也可先设提醒：ni.py alert --add ...")
        for q in quotes:
            w = f"  ⚠ {q['warn']}" if q.get("warn") else ""
            print(f"  {q['symbol']:<8}{_money(q['px']):>12}   [{q['source']}]{w}")
        if all_msgs:
            print(THIN)
            for m in all_msgs:
                print(f"  [{m['kind']}] {m['msg']}")
        else:
            print(THIN)
            print("  无告警")
        return

    # quiet 模式：只打印危险级
    ts = datetime.now().strftime("%H:%M:%S")
    if danger:
        for m in danger:
            print(f"  [{ts}] {m['msg']}")
    else:
        snap = "  ".join(f"{q['symbol']} {_money(q['px'])}" for q in quotes)
        print(f"  [{ts}] 正常 {(snap or '无监控对象')}")


# ============================================================ 实时价格条

def cmd_ticker(a):
    """实时价格条：一带结构化数据，界面据此自动刷新"""
    cfg = E.load_config()
    equity = float(cfg.get("equity", 0) or 0)
    pos = E.load_positions()
    rows = []
    total_pnl = 0.0
    for p in pos:
        sym = p.get("symbol", "")
        code = _pos_code(p) or sym
        px, src, warn, meta = _quote(code)
        mult = _mult(code)
        side = 1 if p.get("side", "long") == "long" else -1
        entry = float(p.get("entry", 0) or 0)
        qty = float(p.get("qty", 1) or 1)
        pnl = (px - entry) * side * qty * mult if px > 0 else 0.0
        total_pnl += pnl
        rows.append(dict(
            id=p.get("id"), symbol=sym, contract=code,
            side="多" if side > 0 else "空",
            qty=qty, entry=entry, last=px, pnl=pnl,
            pnl_pct=(pnl / (entry * qty * mult) * 100) if entry > 0 and mult > 0 else 0.0,
            stop=float(p.get("stop", 0) or 0), target=float(p.get("target", 0) or 0),
            source=src, warn=warn or "", live=meta.get("live", False),
            quote_time=meta.get("quote_time", ""),
            stale_days=meta.get("stale_days", 0)))
    qsum = _quote_summary(rows)

    print(LINE)
    print("  实时价格条")
    print(f"  取价 {'✓ ' if qsum['live'] else '⚠ '}{qsum['label']}"
          f"   报价 {qsum['quote_time'] or '—'}"
          + (f"   滞后 {qsum['stale_days']} 天" if qsum["stale_days"] else ""))
    print(LINE)
    print(f"  账户权益 {_money(equity)}   持仓浮盈 {_money(total_pnl)}"
          f"   持仓 {len(pos)} 笔   {_now()}")
    print(THIN)
    if rows:
        print(f"  {'合约':<8}{'方向':<5}{'手数':>5}{'开仓':>11}{'最新':>11}{'浮盈':>11}{'幅度':>9}")
        for r in rows:
            print(f"  {r['symbol']:<8}{r['side']:<5}{r['qty']:>5g}"
                  f"{r['entry']:>11,.0f}{r['last']:>11,.0f}"
                  f"{r['pnl']:>11,.0f}{r['pnl_pct']:>8.2f}%")
            print(f"          [{r['source']}] 报价 {r['quote_time'] or '—'}"
                  + (f"  滞后 {r['stale_days']} 天" if r["stale_days"] else ""))
            if r["warn"]:
                print(f"          ⚠ {r['warn']}")
    else:
        print("  （无持仓）")

    # 未读告警
    st = _load(DAEMON_ALERTS, {"items": []})
    unread = [x for x in st.get("items", []) if not x.get("read")]
    if unread:
        print(THIN)
        print(f"  未读告警 {len(unread)} 条：")
        for m in unread[-8:]:
            print(f"    [{m.get('kind','')}] {m.get('msg','')}")
        print("  执行 ni.py ticker --ack 标记为已读")
    if a.ack:
        for x in st.get("items", []):
            x["read"] = True
        _save(DAEMON_ALERTS, st)
        print(THIN)
        print("  已全部标记为已读")
    print(LINE)

    # 结构化数据：界面顶部价格条据此渲染
    try:
        import charts
        charts.emit(dict(
            kind="ticker", equity=equity, floating=total_pnl, n=len(pos),
            rows=rows, quote=qsum, unread=len(unread), updated=_now()))
    except Exception:
        pass


def ticker_payload():
    """
    结构化价格条数据（界面据此自动刷新，不打印、不走 argparse）。

    与 cmd_ticker 完全同源——界面和命令行看到的是同一份数字，
    不存在两套实现。
    """
    cfg = E.load_config()
    equity = float(cfg.get("equity", 0) or 0)
    pos = E.load_positions()
    rows = []
    total_pnl = 0.0
    for p in pos:
        sym = p.get("symbol", "")
        code = _pos_code(p) or sym
        px, src, warn, meta = _quote(code)
        mult = _mult(code)
        side = 1 if p.get("side", "long") == "long" else -1
        entry = float(p.get("entry", 0) or 0)
        qty = float(p.get("qty", 1) or 1)
        pnl = (px - entry) * side * qty * mult if px > 0 else 0.0
        total_pnl += pnl
        rows.append(dict(
            id=p.get("id"), symbol=sym, contract=code,
            side="多" if side > 0 else "空",
            qty=qty, entry=entry, last=px, pnl=pnl,
            pnl_pct=(pnl / (entry * qty * mult) * 100)
            if entry > 0 and mult > 0 else 0.0,
            source=src, warn=warn or "", live=meta.get("live", False),
            quote_time=meta.get("quote_time", ""),
            stale_days=meta.get("stale_days", 0)))
    st = _load(DAEMON_ALERTS, {"items": []})
    unread = [x for x in st.get("items", []) if not x.get("read")]
    dstate = _load(DAEMON_STATE, {})
    return dict(ok=True, equity=equity, floating=total_pnl, n=len(pos),
                rows=rows, quote=_quote_summary(rows), unread=len(unread),
                daemon=dstate.get("updated", ""), updated=_now())


# ============================================================ register

def register(sub):
    p = sub.add_parser("daemon", help="行情守护进程：常驻轮询，触及止损/止盈主动告警")
    p.add_argument("--interval", type=int, default=60, help="巡检间隔秒（最小5）")
    p.add_argument("--minutes", type=float, default=480, help="最长运行分钟")
    p.add_argument("--once", action="store_true", help="只巡检一次就退出")
    p.set_defaults(func=cmd_daemon)

    p = sub.add_parser("alert", help="到价提醒（本地条件单）：增/删/查")
    p.add_argument("--add", action="store_true")
    p.add_argument("--symbol", default="NI")
    p.add_argument("--price", type=float, default=None)
    p.add_argument("--dir", default="below", choices=["above", "below"])
    p.add_argument("--note", default=None)
    p.add_argument("--del", dest="del_id", type=int, default=None)
    p.add_argument("--clear", action="store_true")
    p.set_defaults(func=cmd_alert)

    p = sub.add_parser("ticker", help="实时价格条：权益/持仓浮盈/最新价")
    p.add_argument("--ack", action="store_true", help="把守护告警标记为已读")
    p.set_defaults(func=cmd_ticker)
