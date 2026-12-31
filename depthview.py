# -*- coding: utf-8 -*-
"""
depthview.py —— 实时盘口（界面专用）

为什么单独做这个模块：
  原来的「实时盘口」走 `tq.py quote`，是一次性子进程 —— 每点一次就要
  重新登录信易（1.6~6 秒）、拉一帧、把纯文本打印出来。既不实时、也不好看，
  而且刷新一次重连一次，trial 额度白白消耗。

  本模块在后台维持**一条常驻 TqSDK 会话**，订阅过的合约一直挂着，
  HTTP 请求直接读内存快照 → 秒级刷新、零重复登录。

安全边界（改动时请勿破坏）：
  - 一律 TqKq（快期模拟）账户，**不接实盘、不会下单**
  - 纯只读：不写任何 data/ 下的文件
  - TqSDK 不可用 / trial 到期 / 未配置账号时，自动降级到 market.quote_resilient
    （历史收盘或缓存价），并在返回里标注 source 与陈旧天数 —— 
    降级价不能当实时价用，界面会明确提示

对外接口（ui_server.py 调用）：
  request(symbols)   登记要订阅的合约（后台线程负责真正订阅）
  snapshot(symbols)  返回结构化快照列表
  status()           会话状态（是否连上、错误信息、已订阅数）
  shutdown()         停止后台线程并关闭会话
"""

import os
import sys
import json
import time
import threading
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

CST = timezone(timedelta(hours=8))

# ---------------------------------------------------------------- 全局状态

_LOCK = threading.RLock()
_S = {
    "thread": None,
    "api": None,
    "live": False,        # TqSDK 会话是否已连通
    "err": "",            # 连接/订阅错误
    "req": set(),         # 用户请求的合约（原始写法，如 NI2612）
    "tqmap": {},          # 原始 symbol -> tq 代码
    "quotes": {},         # tq 代码 -> quote 对象（仅后台线程可写）
    "snap": {},           # 原始 symbol -> 快照 dict
    "last": 0.0,          # 上次收到行情的时间戳
    "started": 0.0,
    "stop": False,
    "n_update": 0,
    "note": "",           # 提示（如登录耗时 / trial 剩余天数）
    "fatal": False,       # 缺 tqsdk / 未配账号等硬性不可用：不再反复重连
}
_MAX_SUB = 8              # 同时订阅上限，防止随手填一堆把额度吃光


def _now():
    return datetime.now(CST)


def _f(q, k, d=0.0):
    """取 quote 字段并转 float（兼容 dict 与 tqsdk 的 Quote 实体）"""
    try:
        if hasattr(q, "get"):
            v = q.get(k, None)
        else:
            v = getattr(q, k, None)
    except Exception:
        return d
    if v is None:
        return d
    # tqsdk 未就绪时字段可能是 nan / 空串
    try:
        f = float(v)
    except Exception:
        return d
    if f != f:            # NaN
        return d
    return f


def _s(q, k, d=""):
    try:
        if hasattr(q, "get"):
            v = q.get(k, None)
        else:
            v = getattr(q, k, None)
    except Exception:
        return d
    if v is None or v == "":
        return d
    return str(v)


def _fany(q, keys, d=0.0):
    """依次尝试多个字段名 —— Quote 用 highest/lowest，K 线用 high/low"""
    for k in keys:
        v = _f(q, k, 0.0)
        if v:
            return v
    return d


def _levels(q, side, n=5):
    """取 n 档买卖盘；过滤掉 0 价（部分交易所只给 1 档）"""
    out = []
    for i in range(1, n + 1):
        p = _f(q, "%s_price%d" % (side, i))
        v = _f(q, "%s_volume%d" % (side, i))
        if p > 0:
            out.append({"p": p, "v": int(v)})
    return out


def _snapshot(q, sym, tq):
    last = _f(q, "last_price")
    pre = _f(q, "pre_settlement")
    chg = (last - pre) if (last and pre) else 0.0
    pct = (chg / pre * 100) if pre else 0.0
    bids = _levels(q, "bid")
    asks = _levels(q, "ask")
    spread = (asks[0]["p"] - bids[0]["p"]) if (bids and asks) else 0.0
    tick = _f(q, "price_tick")
    oi = _f(q, "open_interest")
    pre_oi = _f(q, "pre_open_interest")
    hi = _fany(q, ("highest", "high"))
    lo = _fany(q, ("lowest", "low"))
    if lo <= 0 and pre:
        lo = pre
    return {
        "symbol": sym,
        "tq": tq,
        "name": _s(q, "instrument_name", sym),
        "last": last,
        "pre_settlement": pre,
        "change": chg,
        "change_pct": pct,
        "open": _fany(q, ("open",)),
        "high": hi,
        "low": lo,
        "volume": _f(q, "volume"),
        "oi": oi,
        "pre_oi": pre_oi,
        "oi_chg": (oi - pre_oi) if (oi and pre_oi) else 0.0,
        "bids": bids,
        "asks": asks,
        "spread": spread,
        "spread_ticks": (spread / tick) if (tick and spread > 0) else 0.0,
        "price_tick": tick,
        "volume_multiple": _f(q, "volume_multiple"),
        "upper_limit": _f(q, "upper_limit"),
        "lower_limit": _f(q, "lower_limit"),
        "quote_dt": _s(q, "datetime", ""),
        "updated": _now().strftime("%H:%M:%S"),
        "source": "tqsdk",
        "stale_days": 0,
        "warn": "",
    }


# ---------------------------------------------------------------- 后台线程

def _worker():
    """常驻订阅线程：唯一持有 TqApi 的线程（tqsdk 非线程安全）"""
    sess = None
    try:
        import tq_bridge as B

        sess = B.TqSession(mode="sim")     # 快期模拟：只取行情，不下单
        t0 = time.time()
        sess.open()
        api = sess.api
        with _LOCK:
            _S["api"] = api
            _S["live"] = True
            _S["err"] = ""
            _S["started"] = time.time()
            _S["note"] = "登录成功 %.1fs · 快期模拟账户（仅取行情，不会下单）" % (
                time.time() - t0)
    except Exception as e:
        msg = str(e)[:300]
        # 硬性不可用（没装 tqsdk / 没配信易账号）→ 别每次轮询都重连一遍
        fatal = ("tqsdk" in msg and ("No module" in msg or "没有" in msg)) \
                or "信易账号未配置" in msg
        if "No module named" in msg:
            msg = ("未安装 tqsdk，无法取五档实时盘口。"
                   "安装：pip install tqsdk；当前已自动降级到公开行情源")
        with _LOCK:
            _S["err"] = msg
            _S["live"] = False
            _S["fatal"] = fatal
        return

    try:
        import tq_bridge as B
        while True:
            with _LOCK:
                if _S["stop"]:
                    break
                want = sorted(_S["req"])

            # 新请求的合约：在本线程内订阅（不跨线程调 get_quote）
            for sym in want:
                if sym in _S["snap"] and _S["snap"][sym].get("source") == "tqsdk":
                    continue
                try:
                    tq = B.symbol_to_tq(sym)
                    if tq in _S["quotes"]:
                        continue
                    _S["quotes"][tq] = api.get_quote(tq)
                    _S["tqmap"][sym] = tq
                except Exception as e:
                    with _LOCK:
                        _S["err"] = "订阅 %s 失败：%s" % (sym, str(e)[:120])

            # 等一帧；deadline 到点返回 False，不算错误
            try:
                if _S["quotes"]:
                    api.wait_update(deadline=time.time() + 1.0)
                else:
                    time.sleep(0.6)
            except Exception as e:
                msg = str(e)[:200]
                if "deadline" not in msg.lower():
                    with _LOCK:
                        _S["err"] = msg
                    time.sleep(1.0)

            # 落快照（HTTP 线程只读这里，不碰 quote 对象）
            try:
                for sym, tq in list(_S["tqmap"].items()):
                    q = _S["quotes"].get(tq)
                    if q is None:
                        continue
                    if _f(q, "last_price") <= 0:
                        continue
                    _S["snap"][sym] = _snapshot(q, sym, tq)
                with _LOCK:
                    _S["last"] = time.time()
                    _S["n_update"] += 1
            except Exception as e:
                with _LOCK:
                    _S["err"] = "读取失败：%s" % str(e)[:150]
    except Exception as e:
        with _LOCK:
            _S["err"] = str(e)[:300]
            _S["live"] = False
    finally:
        try:
            if sess is not None:
                sess.close()
        except Exception:
            pass
        with _LOCK:
            _S["live"] = False
            _S["api"] = None


def ensure_started():
    """启动后台订阅线程（幂等；已启动或已在运行则直接返回）"""
    with _LOCK:
        if _S["thread"] is not None and _S["thread"].is_alive():
            return True
        if _S["stop"] or _S["fatal"]:
            return False
        _S["fatal"] = False
        _S["err"] = ""
        _S["stop"] = False
        t = threading.Thread(target=_worker, name="depthview", daemon=True)
        _S["thread"] = t
    t.start()
    return True


def shutdown():
    with _LOCK:
        _S["stop"] = True
    t = _S.get("thread")
    if t is not None and t.is_alive():
        t.join(timeout=3)


# ---------------------------------------------------------------- 对外

def _norm(sym):
    return str(sym or "").strip().upper()


def _fallback(sym):
    """TqSDK 不可用时的降级快照：与 market.quote_resilient 同源"""
    try:
        import market as M
        q, src, stale, warn = M.quote_resilient(sym)
    except Exception as e:
        return {"symbol": sym, "ok": False, "err": "行情不可用：%s" % str(e)[:120]}
    if not q:
        return {"symbol": sym, "ok": False, "err": "未取到行情"}
    last = float(q.get("last") or 0)
    pre = float(q.get("pre_close") or q.get("prev_settle") or 0)
    return {
        "symbol": sym,
        "tq": "",
        "name": q.get("name") or sym,
        "last": last,
        "pre_settlement": pre,
        "change": (last - pre) if pre else 0.0,
        "change_pct": ((last - pre) / pre * 100) if pre else 0.0,
        "open": float(q.get("open") or 0),
        "high": float(q.get("high") or 0),
        "low": float(q.get("low") or 0),
        "volume": float(q.get("volume") or 0),
        "oi": float(q.get("oi") or 0),
        "pre_oi": 0.0,
        "oi_chg": 0.0,
        "bids": [], "asks": [],
        "spread": 0.0, "spread_ticks": 0.0,
        "price_tick": 0.0, "volume_multiple": 0.0,
        "upper_limit": 0.0, "lower_limit": 0.0,
        "quote_dt": q.get("date", ""),
        "updated": _now().strftime("%H:%M:%S"),
        "source": src,
        "stale_days": stale or 0,
        "warn": warn or "",
    }


def request(symbols):
    """登记订阅（后台线程会真正订阅）"""
    syms = [_norm(x) for x in (symbols or []) if _norm(x)]
    syms = syms[:_MAX_SUB]
    with _LOCK:
        _S["req"].update(syms)
        # 只保留仍被请求的订阅，避免越攒越多
        for s in list(_S["snap"].keys()):
            if s not in _S["req"]:
                _S["snap"].pop(s, None)
                tq = _S["tqmap"].pop(s, None)
                if tq:
                    _S["quotes"].pop(tq, None)
    ensure_started()
    return syms


def snapshot(symbols, wait=0.0):
    """返回快照列表。wait>0 时最多等这么久，等第一帧行情到齐。"""
    syms = request(symbols)
    if wait > 0:
        t_end = time.time() + wait
        while time.time() < t_end:
            with _LOCK:
                got = all(_S["snap"].get(s, {}).get("source") == "tqsdk"
                          for s in syms)
                err = _S["err"]
            # 等到「全都有行情」或「连接已失败」；登录中（无 err）继续等
            if got or err:
                break
            time.sleep(0.25)

    out = []
    for s in syms:
        with _LOCK:
            d = dict(_S["snap"].get(s) or {})
        if d.get("last", 0) > 0:
            d["ok"] = True
            out.append(d)
        else:
            fb = _fallback(s)
            if fb.get("ok", True) and fb.get("last", 0) > 0:
                fb["ok"] = True
                out.append(fb)
            else:
                out.append({"symbol": s, "ok": False,
                            "err": fb.get("err") or "等待行情…"})
    return out


def status():
    with _LOCK:
        live = _S["live"]
        err = _S["err"]
        note = _S["note"]
        n_sub = len(_S["quotes"])
        last = _S["last"]
        started = _S["started"]
        n_upd = _S["n_update"]
        req = sorted(_S["req"])
    age = (time.time() - last) if last else -1
    # 连上但 15 秒没收到新帧 → 可能休市或断流
    stalled = live and age > 15
    return {
        "ok": True,
        "live": live,
        "connecting": (not live) and not err,
        "err": err,
        "note": note,
        "n_sub": n_sub,
        "n_update": n_upd,
        "age": round(age, 1),
        "stalled": stalled,
        "uptime": round(time.time() - started, 1) if started else 0,
        "subscribed": req,
        "server_time": _now().strftime("%Y-%m-%d %H:%M:%S"),
    }
