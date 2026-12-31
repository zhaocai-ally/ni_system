#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fund_hist.py — 期限结构「历史回填」核心纯函数（独立模块，默认不写盘）

定位
    阶段 C 的第一块实体。把探测结果变成**可验证、可拒绝**的回填计划，
    但本版不接进 fundamentals.py / ni.py / 日更链，也不碰 data/fund/term/。
    下轮拿到干净能力清单后，只需在 ni.py 加 `--do backfill` 调用本模块。

铁律（与 v2.27.0 起各版一致）
    · 独立序列：data/fund/hist/，现有 term/ 一根不动
    · manifest 口径指纹：选腿 mode / 到期来源 / 价格来源 / available_date 规则 /
      历史合约集合来源；指纹不同的两份不许横向比 IC，也不许互相背书
    · available_date = trade_date + 1（收盘后即当时可见，不算未来函数）
    · 冻结口径：禁止用今天的合约认知去挑历史字段（口径层面的 look-ahead）
    · 先验后接：不显著仍只展示、不进评级；verify 显式 --series，绝不自动合并
    · 纯标准库、无联网、无账本写入

⚠ 本模块最关键的一行是 clean_kline 里的 datetime=0 过滤。
  2026-12-12 实测：get_kline_serial(..., 86400, data_length=8000) 返回固定
  8000 行，前部 datetime=0 填充，尾部还有一根未来交易日占位（探测当天周六，
  last_dt 却是 12-14 周一）。不过滤就会算出 ln(0)/NaN/未来函数。
  项目 _meta.json 早有 `_future_guard: {last_drop: 1}`，同一回事。

用法
    python fund_hist.py --plan            # 读 data/fund/probe_hist.json 出计划（只读）
    python fund_hist.py --selftest        # 内部构造数据端到端自检
"""
import argparse
import datetime as dt
import hashlib
import io
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
FUND_DIR = os.path.join(HERE, "data", "fund")
HIST_DIR = os.path.join(FUND_DIR, "hist")
PROBE_JSON = os.path.join(FUND_DIR, "probe_hist.json")
MANIFEST_FILE = os.path.join(HIST_DIR, "_manifest.json")

MIN_SAMPLES = 200          # 与 fundamentals.MIN_SAMPLES 同口径
AVAILABLE_RULE = "trade_date+1"
YEAR_DAYS = 365.0
ACCOUNT_FILE = os.path.join(HERE, "data", "tq_account.json")
ENV_USER, ENV_PASS = "TQ_USER", "TQ_PASS"
DEFAULT_MAX_CONTRACTS = 24


def _ds(d):
    return d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else str(d)


def _d(s):
    if hasattr(s, "year") and hasattr(s, "month"):
        return s
    try:
        return dt.datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def _num(x):
    try:
        f = float(x)
        return f if f == f else None       # NaN → None
    except Exception:
        return None


def _atomic_json(path, obj):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False, indent=2))
    os.replace(tmp, path)
    return True


# ══════════════════════════════════════════════ ① 清洗：剔除填充/未来/脏行
def clean_kline(df, as_of=None):
    """固定长度 K 线 → 有效行 [(date, close, oi)]，按日期升序。

    过滤条件（任一命中即丢弃）：
      · datetime <= 0                → 未填充的占位行（显示 1970-01-01）
      · date > as_of                 → 未来交易日占位（★未来函数）
      · close 为 NaN / 非正          → 无有效价格
    返回 (rows, stats)；stats 用于诊断，绝不静默吞掉。
    """
    asof = _d(as_of) or dt.date.today()
    cols = list(df.columns)
    key = "datetime" if "datetime" in cols else ("date" if "date" in cols else None)
    px = "close" if "close" in cols else None
    oi_col = next((c for c in cols if str(c) in ("close_oi", "open_oi", "oi")), None)
    n = len(df)
    st = {"rows": n, "placeholder": 0, "future": 0, "bad_dt": 0,
          "bad_px": 0, "effective": 0, "oi_column": str(oi_col) if oi_col else None}
    rows = []
    if not key or not px or not n:
        return rows, st
    for i in range(n):
        r = df.iloc[i]
        raw = _num(r[key])
        if raw is None:
            st["bad_dt"] += 1
            continue
        if raw <= 0:
            st["placeholder"] += 1
            continue
        try:
            day = (dt.datetime.fromtimestamp(raw / 1e9, dt.timezone.utc)
                   .replace(tzinfo=None) + dt.timedelta(hours=8)).date()
        except Exception:
            st["bad_dt"] += 1
            continue
        if day > asof:
            st["future"] += 1
            continue
        c = _num(r[px])
        if c is None or c <= 0:
            st["bad_px"] += 1
            continue
        o = 0.0
        if oi_col:
            v = _num(r[oi_col])
            o = v if (v is not None and v > 0) else 0.0
        rows.append((day, c, o))
    rows.sort(key=lambda x: x[0])
    st["effective"] = len(rows)
    return rows, st


def daily_bars(kline_map, as_of=None):
    """{code: df} → {date: {code: {close, oi}}}，同时给每合约清洗统计。"""
    by_day, stats = {}, {}
    for code, df in (kline_map or {}).items():
        rows, st = clean_kline(df, as_of)
        stats[code] = st
        for day, c, o in rows:
            by_day.setdefault(day, {})[str(code)] = {"close": c, "oi": o}
    return by_day, stats


# ══════════════════════════════════════════════ ② 口径指纹
def manifest(select_mode="oi", expiry_source="approx", price_source="tqsdk_kline",
             contract_source="query_quotes(expired=True)", available_rule=AVAILABLE_RULE,
             extra=None):
    """manifest 口径指纹。**指纹不同的两份序列不许横向比 IC**。"""
    m = {"version": 1, "series": "hist", "select_mode": select_mode,
         "expiry_source": expiry_source, "price_source": price_source,
         "contract_source": contract_source, "available_rule": available_rule,
         "roll_yield_formula": "[ln(P近)-ln(P远)]*365/(N远-N近)",
         "created_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    if extra:
        m.update(extra)
    body = json.dumps({k: v for k, v in sorted(m.items())
                       if k != "created_at"}, ensure_ascii=False, sort_keys=True)
    m["fingerprint"] = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    return m


def manifest_fingerprint(m):
    if not isinstance(m, dict):
        return ""
    body = json.dumps({k: v for k, v in sorted(m.items())
                       if k not in ("created_at", "fingerprint")},
                      ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


# ══════════════════════════════════════════════ ③ 按当日合约集合选腿
def month_from_code(code):
    """NI2612 / ni2701 / SR609 → (year, month)；与 fundamentals 同口径。"""
    s = str(code or "").upper()
    tail = s.split(".")[-1]
    digits = "".join(ch for ch in tail if ch.isdigit())
    if len(digits) == 4:
        yy, mm = int(digits[:2]), int(digits[2:])
        return (2000 + yy, mm) if 1 <= mm <= 12 else None
    if len(digits) == 3:                       # 郑商所 3 位
        yy, mm = int(digits[0]), int(digits[1:])
        return (2020 + yy, mm) if 1 <= mm <= 12 else None
    return None


def approx_expiry(code):
    """交割月 15 日（与 fundamentals.approx_expiry 同口径，避免两套算法）。"""
    ym = month_from_code(code)
    if not ym:
        return None
    y, m = ym
    try:
        return dt.date(y, m, 15)
    except Exception:
        return None


def pick_legs_on(bars, mode="oi", as_of=None):
    """★ 只用「当天有有效 K 线」的合约选近/远两条腿。

    ⚠ 这是防止「口径层面 look-ahead」的关键：不能用今天的 ni2701/ni2702
      去当 2020 年的近远月；每天只能用当天在交易、当天有持仓量的合约。
    mode="oi" 按 close_oi 降序（与 fundamentals.pick_legs 一致）；
    mode="calendar" 按交割月最近两个有流动性的合约。
    """
    rows = []
    for code, b in (bars or {}).items():
        px, oi = _num(b.get("close")), _num(b.get("oi"))
        exp = approx_expiry(code)
        if not px or px <= 0 or exp is None:
            continue
        rows.append({"code": code, "px": px, "oi": oi or 0.0, "exp": exp})
    if len(rows) < 2:
        return None, None
    if mode == "oi":
        rows.sort(key=lambda x: (-x["oi"], x["exp"]))
    else:
        rows = [r for r in rows if r["oi"] > 0]
        rows.sort(key=lambda x: x["exp"])
    near, far = rows[0], rows[1]
    if near["exp"] == far["exp"]:
        return None, None
    if near["exp"] > far["exp"]:
        near, far = far, near
    return near, far


def roll_yield_on(near, far, as_of=None):
    """R = [ln(P近) − ln(P远)] × 365 / (N远 − N近)。与 fundamentals.roll_yield 同式。"""
    if not near or not far:
        return None
    a, b = near["px"], far["px"]
    if not a or not b or a <= 0 or b <= 0:
        return None
    days = (far["exp"] - near["exp"]).days
    if days <= 0:
        return None
    r = (math.log(a) - math.log(b)) * YEAR_DAYS / days
    return {"near": near["code"], "far": far["code"],
            "near_px": a, "far_px": b, "near_oi": near["oi"], "far_oi": far["oi"],
            "days": days, "roll_yield": round(r, 6),
            "roll_yield_pct": round(r * 100, 4),
            "structure": "Backwardation" if r > 0.005 else (
                "Contango" if r < -0.005 else "Flat"),
            "select_mode": "oi", "expiry_source": "approx",
            "price_source": "tqsdk_kline"}


def available_date(trade_date):
    """trade_date + 1（自然日）。收盘后即当时可见，不算未来函数。"""
    d = _d(trade_date)
    return _ds(d + dt.timedelta(days=1)) if d else None


# ══════════════════════════════════════════════ ④ 只读计划（不写盘）
def backfill_plan(by_day, stats=None, as_of=None, min_samples=MIN_SAMPLES):
    """从清洗后的日频横截面出**只读**回填计划。

    不写盘、不联网、不碰 term/。返回每天可算/不可算的原因与最终门槛结论。
    """
    asof = _d(as_of) or dt.date.today()
    days = sorted(d for d in by_day if d <= asof)
    out, skipped = [], {"no_legs": 0, "bad_r": 0}
    for day in days:
        near, far = pick_legs_on(by_day[day], mode="oi")
        if near is None:
            skipped["no_legs"] += 1
            continue
        r = roll_yield_on(near, far, as_of=day)
        if r is None:
            skipped["bad_r"] += 1
            continue
        r.update({"trade_date": _ds(day),
                  "available_date": available_date(day),
                  "as_of": _ds(day)})
        out.append(r)
    n = len(out)
    return {
        "as_of": _ds(asof), "candidate_days": len(days),
        "usable_days": n, "skipped": skipped,
        "first": out[0]["trade_date"] if out else None,
        "last": out[-1]["trade_date"] if out else None,
        "min_samples": min_samples,
        "meets_gate": n >= min_samples,
        "need": max(0, min_samples - n),
        "verdict": ("✓ 回填后可直接过 %d 根门槛，可做样本外切分" % min_samples
                    if n >= min_samples else
                    "⚠ 回填仅 %d 根，距 %d 根还差 %d 根；"
                    "可并入序列但仍需逐日累积，不得据此下 IC 结论"
                    % (n, min_samples, max(0, min_samples - n))),
        "manifest": manifest(),
        "kline_stats": stats or {},
        "rows": out,
    }


def write_series(plan, path_dir=HIST_DIR, overwrite=False):
    """把计划落成独立序列。⚠ 默认不写盘；调用方必须显式给 overwrite=True。"""
    if not overwrite:
        return False, "默认不写盘（独立序列需显式确认）"
    m = plan.get("manifest") or manifest()
    fp = os.path.join(path_dir, "_manifest.json")
    if os.path.isfile(fp):
        try:
            old = json.load(io.open(fp, "r", encoding="utf-8"))
            if manifest_fingerprint(old) != m.get("fingerprint"):
                return False, "口径指纹不一致，拒绝写入（避免混拼两种序列）"
        except Exception:
            pass
    os.makedirs(path_dir, exist_ok=True)
    n = 0
    for row in plan.get("rows") or []:
        snap = {"version": 1, "kind": "term", "series": "hist",
                "trade_date": row["trade_date"],
                "available_date": row["available_date"],
                "source": "tqsdk_hist_backfill", "items": {}}
        # items 结构对齐现有 term 快照，便于 verify 复用
        snap["items"]["NI"] = row
        _atomic_json(os.path.join(path_dir,
                                  row["trade_date"].replace("-", "") + ".json"), snap)
        n += 1
    _atomic_json(fp, m)
    return True, "已写 %d 份到 %s（term/ 未动）" % (n, path_dir)


# ══════════════════════════════════════════════ ⑤ 联网采集（不写盘）
def load_credentials():
    """与系统同口径：环境变量 > data/tq_account.json。绝不返回值以外的内容。"""
    u, p = os.environ.get(ENV_USER), os.environ.get(ENV_PASS)
    if u and p:
        return u, p, "环境变量 %s/%s" % (ENV_USER, ENV_PASS)
    if os.path.isfile(ACCOUNT_FILE):
        try:
            d = json.load(io.open(ACCOUNT_FILE, "r", encoding="utf-8"))
            u = d.get("user") or d.get("username") or d.get("account")
            p = d.get("password") or d.get("pwd")
            if u and p:
                return u, p, "本地文件 data/tq_account.json"
            return None, None, "data/tq_account.json 内容不完整"
        except Exception as e:
            return None, None, "读取凭据失败：%s" % type(e).__name__
    return None, None, "未找到 data/tq_account.json，且未设 %s/%s" % (ENV_USER, ENV_PASS)


def _say(progress, msg):
    if progress:
        try:
            progress(msg)
        except Exception:
            pass


def collect_hist_online(base="NI", exchange="SHFE", as_of=None,
                        max_contracts=DEFAULT_MAX_CONTRACTS,
                        select_mode="oi", timeout=45.0, progress=None):
    """★ 联网重建历史期限结构，**只读、不写盘**。

    流程：query_quotes(expired=True) → 按月倒序取 max_contracts 个 →
    批量订阅 86400 秒日线 → clean_kline 剔除填充/未来/NaN →
    daily_bars 按日横截面 → pick_legs_on 只用当天在交易的合约选腿 →
    roll_yield_on → backfill_plan。

    ⚠ 每一步都有界；凭据缺失在构造 TqApi 之前退出（避免 asyncio 残留）。
    ⚠ max_contracts 决定覆盖上界：取最近 N 个月份合约，起点通常是其中
      **最晚上市**那个的 first_real；如实报告，不假装覆盖全部 75 个。
    """
    import logging
    import time
    asof = _d(as_of) or dt.date.today()
    u, p, src = load_credentials()
    if not (u and p):
        return None, {"error": "快期账户未配置：%s" % src,
                      "hint": "python tq.py account --set --user 手机号 --password 密码"}
    try:
        from tqsdk import TqApi, TqSim, TqAuth
    except Exception as e:
        return None, {"error": "tqsdk 不可导入：%s" % e}
    # 静音 root logger（tqsdk 走 root；close 时会重配，末尾再压一次）
    class _Noise(logging.Filter):
        NOISE = ("模拟交易", "TQSIM", "胜率", "网络连接已建立",
                 "通知 : 与 wss://", "账户权益")

        def filter(self, rec):
            try:
                m = rec.getMessage()
            except Exception:
                m = str(getattr(rec, "msg", ""))
            if rec.levelno > logging.INFO:
                return True
            return not any(k in m for k in self.NOISE)

    def _quiet():
        r = logging.getLogger()
        try:
            r.setLevel(logging.WARNING)
        except Exception:
            pass
        for h in list(r.handlers):
            try:
                h.setLevel(logging.WARNING)
                # tqsdk 在构造/close 时会重配 handler level；filter 才稳
                if not any(isinstance(f, _Noise) for f in h.filters):
                    h.addFilter(_Noise())
            except Exception:
                pass
    t0 = time.time()
    api = None
    try:
        _quiet()
        auth = TqAuth(u, p)
        del u, p
        api = TqApi(TqSim(init_balance=1000000.0), auth=auth, web_gui=False)
        _quiet()
        _say(progress, "登录成功（TqSim 只读模拟账户 + TqAuth）")
        try:
            raw = api.query_quotes(ins_class="FUTURE", exchange_id=exchange,
                                   product_id=(base.upper() if exchange == "CZCE"
                                               else base.lower()),
                                   expired=True)
            codes = [str(x) for x in (raw or [])]
        except Exception as e:
            return None, {"error": "query_quotes(expired=True) 失败：%s" % e,
                          "hint": "先跑 python probe_hist.py --save 确认能力"}
        codes = [c for c in codes if month_from_code(c)]
        codes.sort(key=lambda c: (month_from_code(c) or (0, 0)))
        picked = codes[-max(1, int(max_contracts)):]
        _say(progress, "expired 合约 %d 个，按月倒序取最近 %d 个"
             % (len(codes), len(picked)))
        if len(picked) < 2:
            return None, {"error": "可用历史合约不足 2 个，无法选近/远腿"}
        km = {}
        for c in picked:
            if time.time() - t0 > timeout:
                break
            try:
                km[c] = api.get_kline_serial(c, 86400, data_length=8000)
            except Exception as e:
                _say(progress, "订阅 %s 失败：%s" % (c, type(e).__name__))
        if len(km) < 2:
            return None, {"error": "成功订阅的合约 < 2 个"}
        # ★ 唯一一次等待，必带 deadline
        try:
            api.wait_update(deadline=time.time() + min(10.0, timeout))
        except TypeError:
            pass
        except Exception:
            pass
        _say(progress, "已订阅 %d 个合约日线，开始清洗固定长度 K 线" % len(km))
        by_day, stats = daily_bars(km, asof)
        plan = backfill_plan(by_day, stats, as_of=asof,
                             min_samples=MIN_SAMPLES)
        plan["manifest"] = manifest(
            select_mode=select_mode,
            contract_source="query_quotes(expired=True)[last %d]" % len(picked),
            extra={"base": base.upper(), "exchange": exchange,
                   "max_contracts": int(max_contracts),
                   "n_expired": len(codes), "n_subscribed": len(km),
                   "as_of": _ds(asof)})
        plan["rows"] = [
            dict(r, select_mode=select_mode,
                 price_source="tqsdk_kline",
                 expiry_source="approx") for r in plan["rows"]]
        # 选腿口径改为 calendar 时要重算（默认 oi 与 plan 一致）
        if select_mode != "oi":
            rows2 = []
            for day in sorted(d for d in by_day if d <= asof):
                near, far = pick_legs_on(by_day[day], mode=select_mode)
                r = roll_yield_on(near, far, as_of=day)
                if r:
                    r.update({"trade_date": _ds(day),
                              "available_date": available_date(day),
                              "as_of": _ds(day),
                              "select_mode": select_mode,
                              "price_source": "tqsdk_kline",
                              "expiry_source": "approx"})
                    rows2.append(r)
            plan["rows"] = rows2
            plan["usable_days"] = len(rows2)
            plan["meets_gate"] = len(rows2) >= MIN_SAMPLES
            plan["need"] = max(0, MIN_SAMPLES - len(rows2))
            plan["first"] = rows2[0]["trade_date"] if rows2 else None
            plan["last"] = rows2[-1]["trade_date"] if rows2 else None
        info = {"as_of": _ds(asof), "credential_source": src,
                "n_expired": len(codes), "n_subscribed": len(km),
                "elapsed": round(time.time() - t0, 1),
                "coverage_note": "按月倒序取最近 %d 个 expired 合约；"
                                 "起点受其中最晚上市者限制，并非全部 %d 个"
                                 % (len(picked), len(codes))}
        return plan, info
    except Exception as e:
        return None, {"error": "%s: %s" % (type(e).__name__, str(e)[:200]),
                      "hint": "403 通常是账号/试用/网关策略，先跑 python tq.py doctor"}
    finally:
        if api is not None:
            try:
                _quiet()
                api.close()
            except Exception:
                pass


# ══════════════════════════════════════════════ ⑥ CLI
class _FakeDF:
    """自检用的最小 DataFrame 替身（duck typing，不依赖 pandas）。"""
    def __init__(self, rows):
        self.columns = ["datetime", "open", "high", "low", "close",
                        "volume", "open_oi", "close_oi", "symbol", "duration"]
        self._rows = rows
        self.iloc = self
    def __len__(self):
        return len(self._rows)
    def __getitem__(self, i):
        return self._rows[i]


def _bar(day, close, oi, future=False):
    ns = (dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc)
          - dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)).total_seconds() * 1e9
    return {"datetime": ns, "open": close, "high": close, "low": close,
            "close": close, "volume": 1000, "open_oi": oi,
            "close_oi": oi, "symbol": "x", "duration": 86400}


def selftest():
    """构造 260 个交易日 + 人为插入填充/未来/NaN 行，端到端跑一遍。"""
    start = dt.date(2025, 1, 2)
    days = []
    d = start
    while len(days) < 260:
        if d.weekday() < 5:
            days.append(d)
        d += dt.timedelta(days=1)
    as_of = days[-1]
    codes = ["SHFE.ni2601", "SHFE.ni2602", "SHFE.ni2603"]
    km = {}
    for j, code in enumerate(codes):
        rs = [{"datetime": 0.0, "close": 0.0, "close_oi": 0} for _ in range(37)]
        for i, day in enumerate(days):
            rs.append(_bar(day, 120000.0 + j * 120.0 - i * 3.0,
                           50000.0 - j * 8000.0, future=False))
        # 未来占位行：探测当天之后的交易日
        rs.append(_bar(as_of + dt.timedelta(days=2), 119000.0, 1000.0))
        km[code] = _FakeDF(rs)
    by_day, stats = daily_bars(km, as_of)
    plan = backfill_plan(by_day, stats, as_of)
    return plan, stats


def main():
    ap = argparse.ArgumentParser(description="期限结构历史回填核心（默认只读）")
    ap.add_argument("--plan", action="store_true", help="读 probe_hist.json 出只读计划")
    ap.add_argument("--selftest", action="store_true", help="内部自检")
    ap.add_argument("--write", action="store_true", help="★ 显式落盘独立序列（默认绝不写）")
    a = ap.parse_args()
    print("=" * 72)
    print("  期限结构历史回填 · 核心纯函数（独立序列 data/fund/hist/）")
    print("-" * 72)
    if a.selftest or not a.plan:
        plan, stats = selftest()
        print("  [selftest] 260 交易日 + 37 填充行 + 1 未来占位/合约")
        for c, st in stats.items():
            print("    %-16s rows=%4d  填充=%3d  未来=%d  有效=%3d"
                  % (c, st["rows"], st["placeholder"], st["future"], st["effective"]))
    else:
        try:
            cap = json.load(io.open(PROBE_JSON, "r", encoding="utf-8"))
        except Exception as e:
            print("  [FATAL] 读不到 %s：%s" % (PROBE_JSON, e))
            return 2
        items = {r["item"]: r for r in cap.get("results") or []}
        expired = int(items.get("quote_list_expired", {}).get("detail", {}).get("n") or 0)
        eff = cap.get("effective_common_days")
        print("  能力清单：%s / expired合约 %d 个 / 有效共同交易日 %s"
              % (cap.get("ts"), expired, "未提供（需重跑 probe_hist.py v2）"
                 if eff is None else "%d" % eff))
        if eff is None:
            print("  ⚠ 旧版能力清单没有 effective_common_days，"
                  "请先重跑 python probe_hist.py --save")
            return 2
        print("  [只读] 本模块只做计划，不联网、不写盘、不碰 data/fund/term/")
        print("  预计可回填上界 ≈ %d 根；%s"
              % (eff, "够门槛" if eff >= MIN_SAMPLES else "仍差 %d 根" % (MIN_SAMPLES - eff)))
        print("  口径：%s" % json.dumps(manifest(), ensure_ascii=False))
        return 0
    print("-" * 72)
    print("  候选交易日 %d  →  可算 R 的 %d 根 | 跳过 %s"
          % (plan["candidate_days"], plan["usable_days"], plan["skipped"]))
    print("  区间 %s → %s" % (plan["first"], plan["last"]))
    print("  %s" % plan["verdict"])
    print("  manifest 指纹 %s" % plan["manifest"]["fingerprint"])
    print("  [守门] 首根 %s 可用日 %s（trade_date+1）"
          % (plan["rows"][0]["trade_date"], plan["rows"][0]["available_date"]))
    if a.write:
        ok, msg = write_series(plan, overwrite=True)
        print("  [落盘] %s" % msg)
    else:
        print("  [未写盘] --write 才落独立序列；term/ 一根未动")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    sys.exit(main())
