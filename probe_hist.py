#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe_hist.py — 期限结构「历史回填」能力探测（独立、只读、不覆盖任何现有文件）

用途
    回答三个问题，然后再决定要不要写 fund --do backfill：
      ① 能不能列出历史/已过期合约（当天在交易哪几个月份）
      ② 单合约历史 K 线最早能到哪天、有哪些列（含不含持仓量）
      ③ 多个月份合约能不能按同一天对齐（这是重建展期收益率 R 的前提）

约束（刻意写死）
    · 独立脚本：不加载 ni / fundamentals / technicals 等任何项目模块
      （凭据只读 data/tq_account.json 这个数据文件，不 import tq_bridge）
    · 只读：TqSim 模拟账户 + TqAuth，不下单、不写账本、不写 data/fund/term/
    · 唯一写盘 = data/fund/probe_hist.json + data/fund/probe_hist_report.md（新文件名）
    · 所有 wait_update 必须带 deadline；整体 --timeout 默认 60s
    · 不打印凭据；tqsdk INFO 日志压到 WARNING（--verbose 可恢复）
    · 凭据缺失时在构造 TqApi 之前就退出，避免 asyncio 残留警告
    · 每一项失败只记 status，不抛异常中断整轮

用法
    python probe_hist.py                 # 联网实测并落能力清单
    python probe_hist.py --save          # 同上（显式写法，等价）
    python probe_hist.py --no-save       # 只打印，不写盘
    python probe_hist.py --offline       # 离线自检（MockApi，结果带 mode=offline）
    python probe_hist.py --verbose       # 恢复 tqsdk 日志

⚠ --offline 只验证分类逻辑，绝不能当成联网实测结论；默认拒绝落盘。
"""
import argparse
import datetime as dt
import io
import json
import logging
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FUND_DIR = os.path.join(HERE, "data", "fund")
OK = "OK"
NOT_SUPPORTED = "NOT_SUPPORTED"
NO_DATA = "NO_DATA"
TIMEOUT = "TIMEOUT"
IMPORT_ONLY = "IMPORT_ONLY"
ERROR = "ERROR"
DISCLAIMER = "https://www.shinnytech.com/blog/disclaimer/"
ACCOUNT_PAGE = "https://account.shinnytech.com/"

# 与项目现有口径保持一致：环境变量 TQ_USER/TQ_PASS > data/tq_account.json
ENV_USER, ENV_PASS = "TQ_USER", "TQ_PASS"
ACCOUNT_FILE = os.path.join(HERE, "data", "tq_account.json")

# 探测标的：沿用你机器上已验证可订阅的品种
SYMS = ["SHFE.ni2612", "SHFE.ni2701", "SHFE.ni2702"]


def load_credentials():
    """返回 (user, password, source)。取不到时 (None, None, reason)。

    ⚠ 只返回给 TqAuth 使用；source 用于屏幕诊断，绝无凭据值。
    """
    u = os.environ.get(ENV_USER)
    p = os.environ.get(ENV_PASS)
    if u and p:
        return u, p, "环境变量 %s/%s" % (ENV_USER, ENV_PASS)
    if os.path.exists(ACCOUNT_FILE):
        try:
            d = json.load(io.open(ACCOUNT_FILE, "r", encoding="utf-8"))
            u = d.get("user") or d.get("username") or d.get("account")
            p = d.get("password") or d.get("pwd")
            if u and p:
                return u, p, "本地文件 data/tq_account.json"
            return None, None, "文件 data/tq_account.json 内容不完整（需 user/password）"
        except Exception as e:
            return None, None, "读取 data/tq_account.json 失败：%s" % type(e).__name__
    return None, None, "未找到 data/tq_account.json，且未设 %s/%s" % (ENV_USER, ENV_PASS)


def say(s=""):
    print(s, flush=True)


class _TqNoise(logging.Filter):
    """★ 吞掉 TqSdk 的连接/模拟账户 INFO，不影响 WARNING 及以上。

    ⚠ v2.27.8/9 实测：用户 17:01 输出里「通知 : 与 wss:// 网络连接已建立」
      和「模拟交易成交记录 / 账户资金 / 胜率 inf」照样打印，即使构造前、
      构造后、close 前各压了一次 root level。原因是 tqsdk 在 TqApi 构造与
      api.close() 时会重新配置 handler 的 level；压 level 盖不住。
      handler 对象本身不变，所以**加 filter 才稳**（level 被改回去也生效）。
    """
    NOISE = ("模拟交易", "TQSIM", "胜率", "网络连接已建立",
             "通知 : 与 wss://", "账户权益")

    def filter(self, record):
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(getattr(record, "msg", ""))
        if record.levelno > logging.INFO:
            return True
        return not any(k in msg for k in self.NOISE)


def quiet():
    """v2.27.4 教训：tqsdk 走 root logger，按 logger 名字压不到。"""
    root = logging.getLogger()
    root.setLevel(logging.WARNING)
    for h in root.handlers:
        h.setLevel(logging.WARNING)
        if not any(isinstance(f, _TqNoise) for f in h.filters):
            h.addFilter(_TqNoise())


def _deadline(sec):
    return time.time() + max(1.0, sec)


def _fmt_dt(v):
    """tqsdk K 线 datetime 是纳秒 epoch；同时保留原值，避免口径误导。"""
    try:
        f = float(v) / 1e9
        # 标注为北京时间（UTC+8），仅用于阅读，落盘仍保留原始值
        d = dt.datetime.fromtimestamp(f, dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(hours=8)
        return "%s (UTC+8, raw=%s)" % (d.strftime("%Y-%m-%d %H:%M"), v)
    except Exception:
        return str(v)


def _kline_dt(v, as_of=None):
    """把纳秒 epoch 转成 (date, raw_float)，并标注是否为填充/未来行。

    ⚠ v2.27.8 实测教训（用户 2026-12-12 16:51 的探测）：
      get_kline_serial(..., 86400, data_length=8000) 返回**固定 8000 行**，
      前部用 datetime=0 填充（显示成 1970-01-01 08:00），尾部还会预分配
      一根未来交易日（探测当天周六，last_dt 却是 2026-12-14 周一）。
      直接拿这 8000 行算 R 会得到 ln(0) / NaN / 未来函数。
      项目 _meta.json 里早有 `_future_guard: {last_drop: 1}`，同一回事。
    """
    try:
        f = float(v)
    except Exception:
        return None, None, "bad"
    if f <= 0:
        return None, f, "placeholder"
    d = (dt.datetime.fromtimestamp(f / 1e9, dt.timezone.utc)
         .replace(tzinfo=None) + dt.timedelta(hours=8)).date()
    if as_of and d > as_of:
        return d, f, "future"
    return d, f, "ok"


def _kline_rows(df, as_of=None):
    """返回 (有效行 [(date, close, oi, raw)], 统计 dict)。duck typing，不 import pandas。"""
    cols = list(df.columns)
    key = "datetime" if "datetime" in cols else ("date" if "date" in cols else None)
    px = "close" if "close" in cols else None
    oi_col = next((c for c in cols if str(c) in ("close_oi", "open_oi", "oi")), None)
    n = len(df)
    st = {"rows": n, "placeholder_rows": 0, "future_rows": 0,
          "bad_rows": 0, "nan_px_rows": 0, "effective_rows": 0}
    good = []
    if not key or not px or not n:
        return good, st
    for i in range(n):
        r = df.iloc[i]
        d, raw, kind = _kline_dt(r[key], as_of)
        if kind == "placeholder":
            st["placeholder_rows"] += 1
            continue
        if kind == "future":
            st["future_rows"] += 1
            continue
        if kind == "bad" or d is None:
            st["bad_rows"] += 1
            continue
        try:
            c = float(r[px])
        except Exception:
            c = float("nan")
        if not (c == c) or c <= 0:          # NaN / 非正价
            st["nan_px_rows"] += 1
            continue
        o = 0.0
        if oi_col:
            try:
                o = float(r[oi_col]) or 0.0
            except Exception:
                o = 0.0
        good.append((d, c, o, raw))
    st["effective_rows"] = len(good)
    return good, st


def _kline_info(df, as_of=None):
    """列名 / 原始行数 / **有效行数** / 真实首末日 / 持仓量列。"""
    cols = list(df.columns)
    good, st = _kline_rows(df, as_of)
    out = {"columns": [str(c) for c in cols]}
    out.update(st)
    key = "datetime" if "datetime" in cols else ("date" if "date" in cols else None)
    if len(df) and key:
        out["first_dt"] = _fmt_dt(df.iloc[0][key])
        out["last_dt"] = _fmt_dt(df.iloc[-1][key])
    if good:
        out["first_real_dt"] = _ds(good[0][0])
        out["last_real_dt"] = _ds(good[-1][0])
    oi = [c for c in cols if "oi" in str(c).lower()
          or "interest" in str(c).lower()]
    out["oi_columns"] = [str(c) for c in oi]
    return out


def _ds(d):
    return d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else str(d)


def _q_count(api, **kw):
    """query_quotes 是同步 RPC：直接取返回值，绝不 wait_update()。
    v2.27.3 无限等待的根因就是查询类 RPC 后调了无参 wait_update。
    """
    r = api.query_quotes(**kw)
    try:
        lst = list(r)
    except TypeError:
        lst = list(r.values()) if hasattr(r, "values") else []
    return lst


def probe(api, results, timeout):
    def put(item, status, detail):
        results.append({"item": item, "status": status, "detail": detail})
        d = " ".join("%s=%s" % (k, v) for k, v in detail.items()) if isinstance(detail, dict) else str(detail)
        say("  %-22s %-14s %s" % (item, status, d)[:200])

    # ① 当前在交易合约（对照组，已验 OK）
    say("  · ① 列当前合约（对照）")
    try:
        lst = _q_count(api, ins_class="FUTURE", exchange_id="SHFE",
                       product_id="ni", expired=False)
        put("quote_list_active", OK if lst else NO_DATA,
            {"n": len(lst), "sample": [str(x) for x in lst[:4]]})
    except Exception as e:
        put("quote_list_active", ERROR, {"err": type(e).__name__ + ": " + str(e)[:120]})

    # ② ★ 历史/已过期合约集合 —— 回填最关键的门
    say("  · ② 列历史合约 expired=True（★回填关键）")
    try:
        lst = _q_count(api, ins_class="FUTURE", exchange_id="SHFE",
                       product_id="ni", expired=True)
        put("quote_list_expired", OK if lst else NO_DATA,
            {"n": len(lst), "sample": [str(x) for x in lst[:6]]})
    except TypeError as e:
        put("quote_list_expired", NOT_SUPPORTED,
            {"err": "参数不支持: " + str(e)[:120]})
    except Exception as e:
        put("quote_list_expired", ERROR, {"err": type(e).__name__ + ": " + str(e)[:120]})

    as_of = dt.date.today()

    # ③ ★ 单合约历史日线：最早到哪天 / 列里有没有持仓量 / 真实有效行数
    say("  · ③ 单合约历史日线（★起止与字段，v2 已剔除填充/未来行）")
    klines = {}
    try:
        df = api.get_kline_serial(SYMS[0], 86400, data_length=8000)
        # 订阅后必须等首帧，但必须有 deadline
        try:
            api.wait_update(deadline=_deadline(min(8, timeout)))
        except TypeError:
            pass  # 老版本不接受 deadline：直接读初始快照，绝不退化为无参等待
        klines[SYMS[0]] = df
        put("kline_daily", OK if len(df) else NO_DATA, _kline_info(df, as_of))
    except Exception as e:
        put("kline_daily", ERROR, {"err": type(e).__name__ + ": " + str(e)[:120]})

    # ④ 多合约共同交易日（重建 R 的前提）
    # ⚠ 旧版把 8000 行 datetime 直接取交集，里面含 raw=0 填充与未来占位；
    #    common_days=199 这个数必须连同 effective_common_days 一起看才可信。
    say("  · ④ 多合约日期对齐（★重建 R 前提，v2 双口径）")
    try:
        for s in SYMS[1:]:
            if s not in klines:
                klines[s] = api.get_kline_serial(s, 86400, data_length=8000)
        try:
            api.wait_update(deadline=_deadline(min(8, timeout)))
        except TypeError:
            pass
        sets, esets, spans = [], [], {}
        for s, df in klines.items():
            cols = list(df.columns)
            key = "datetime" if "datetime" in cols else ("date" if "date" in cols else None)
            if key and len(df):
                vals = [str(df.iloc[i][key]) for i in range(len(df))]
                sets.append(set(vals))
                good, st = _kline_rows(df, as_of)
                esets.append(set(r[0] for r in good))
                spans[s] = {"rows": len(vals), "effective_rows": st["effective_rows"],
                            "placeholder_rows": st["placeholder_rows"],
                            "future_rows": st["future_rows"],
                            "first": _fmt_dt(vals[0]), "last": _fmt_dt(vals[-1]),
                            "first_real": _ds(good[0][0]) if good else None,
                            "last_real": _ds(good[-1][0]) if good else None}
        common = set.intersection(*sets) if sets else set()
        ecommon = set.intersection(*esets) if esets else set()
        put("kline_multi_align", OK if ecommon else NO_DATA,
            {"symbols": len(spans), "common_days": len(common),
             "common_days_note": "原始交集，含 datetime=0 填充与未来占位，勿直接使用",
             "effective_common_days": len(ecommon),
             "effective_first": _ds(min(ecommon)) if ecommon else None,
             "effective_last": _ds(max(ecommon)) if ecommon else None,
             "spans": spans})
    except Exception as e:
        put("kline_multi_align", ERROR, {"err": type(e).__name__ + ": " + str(e)[:120]})

    # ⑤ quote 里有没有持仓量（今天按 oi 选腿，历史也要同口径）
    say("  · ⑤ quote 持仓量字段")
    try:
        q = api.get_quote(SYMS[0])
        try:
            api.wait_update(deadline=_deadline(min(6, timeout)))
        except TypeError:
            pass
        d = dict(q) if not isinstance(q, dict) else q
        oi = [k for k in d if "oi" in str(k).lower() or "interest" in str(k).lower()]
        put("quote_oi", OK if oi else NO_DATA,
            {"oi_keys": [str(x) for x in oi],
             "last_price": d.get("last_price")})
    except Exception as e:
        put("quote_oi", ERROR, {"err": type(e).__name__ + ": " + str(e)[:120]})

    # ⑥ DataDownloader：本地可导入 ≠ 服务端授权可用
    try:
        from tqsdk import DataDownloader  # noqa: F401
        put("downloader", IMPORT_ONLY,
            {"note": "仅本地可 import；专业版授权未探测，不代表可用"})
    except Exception as e:
        put("downloader", NOT_SUPPORTED, {"err": type(e).__name__})


# ══════════════════════════════════════════════ 离线自检（MockApi）
class _FakeIloc:
    def __init__(self, df):
        self.df = df
    def __getitem__(self, i):
        return {c: self.df._col(c)[i] for c in self.df.columns}


class _FakeKline:
    columns = ["datetime", "open", "high", "low", "close", "volume", "open_oi", "close_oi"]
    def __init__(self, n=120):
        base = 1.7e18 + 86400e9 * 0
        self._d = [base + i * 86400e9 for i in range(n)]
        self._n = n
        self.iloc = _FakeIloc(self)
    def _col(self, c):
        return self._d if c == "datetime" else [1.0] * self._n
    def __len__(self):
        return self._n


class _FakeApi:
    def query_quotes(self, **kw):
        if kw.get("expired") is True:
            return ["SHFE.ni2501", "SHFE.ni2502", "SHFE.ni2503"]
        return ["SHFE.ni2612", "SHFE.ni2701", "SHFE.ni2702"]
    def get_kline_serial(self, sym, dur, data_length=8000):
        return _FakeKline(120)
    def get_quote(self, sym):
        return {"last_price": 116290.0, "open_interest": 52000}
    def wait_update(self, deadline=None):
        if deadline is None:
            raise RuntimeError("WOULD_BLOCK_FOREVER: 不允许无 deadline 等待")
        return True
    def close(self):
        return None


def main():
    ap = argparse.ArgumentParser(description="期限结构历史回填能力探测（只读）")
    ap.add_argument("--offline", action="store_true", help="MockApi 自检，不联网不落盘")
    ap.add_argument("--save", action="store_true",
                    help="显式落盘能力清单（默认即落盘；仅为兼容已写出的操作命令）")
    ap.add_argument("--no-save", action="store_true", help="只打印，不写能力清单（优先于 --save）")
    ap.add_argument("--verbose", action="store_true", help="恢复 tqsdk INFO 日志")
    ap.add_argument("--timeout", type=float, default=60.0, help="整体限时秒，默认 60")
    a = ap.parse_args()

    results = []
    mode = "offline" if a.offline else "online"
    quiet() if not a.verbose else None
    say("=" * 72)
    say("  期限结构 · 历史回填能力探测（%s）" % ("离线自检" if a.offline else "联网实测"))
    say("-" * 72)
    u, p, cred_src = load_credentials()
    say("  python %s   tqsdk %s   凭据 %s（%s）"
        % (sys.version.split()[0], _tqsdk_ver(),
           "已配置" if (u and p) else "未配置", cred_src))
    say("  ⚠ 只读：TqSim 模拟账户，不下单、不写账本、不打印凭据、不写 data/fund/term/")
    say("  ⚠ 每项有限时（整体 %gs）；长时间无输出按 Ctrl+C，此刻还没写盘" % a.timeout)
    say("-" * 72)

    # ★ 凭据缺失必须在构造 TqApi 之前退出：tqsdk 3.10.3 构造时要求 auth，
    #   抛异常后内部 asyncio task 未清理，会刷一屏 "Task was destroyed"。
    if not a.offline and not (u and p):
        say("  ✕ 快期账户未配置，无法登录 TqSdk：%s" % cred_src)
        say("    注册/登录页：%s" % ACCOUNT_PAGE)
        say("    配置：python tq.py account --set --user 手机号 --password 密码")
        say("    或设环境变量 %s / %s（仅当前会话）" % (ENV_USER, ENV_PASS))
        say("  [未构造 TqApi、未写盘]")
        return 2

    api = None
    try:
        if a.offline:
            api = _FakeApi()
            say("  · MockApi 自检（结果仅验证分类逻辑，不能当实测；不读线上凭据）")
        else:
            say("  · 登录 TqSdk（TqSim 只读模拟账户 + TqAuth）...")
            try:
                from tqsdk import TqApi, TqSim, TqAuth
            except Exception as e:
                say("  [FATAL] tqsdk 未安装或不可导入：%s" % e)
                return 2
            quiet() if not a.verbose else None
            auth = TqAuth(u, p)
            del u, p
            # 与项目里已验证的 tq_probe.py 写法一致
            api = TqApi(TqSim(init_balance=1000000.0), auth=auth, web_gui=False)
            quiet() if not a.verbose else None
            say("  · 登录成功，开始逐项探测")
        probe(api, results, a.timeout)
    except KeyboardInterrupt:
        say("  [中断] Ctrl+C，未写盘")
        return 130
    except Exception as e:
        say("  [FATAL] %s: %s" % (type(e).__name__, str(e)[:200]))
        say("  若上方出现 Task destroyed 警告，属该异常后的事件循环残留，不影响数据")
        say("  403 通常是账号/试用/网关策略，先跑：python tq.py doctor")
        return 1
    finally:
        if api is not None and not a.offline:
            try:
                quiet() if not a.verbose else None
                api.close()
                quiet() if not a.verbose else None
            except Exception:
                pass

    say("-" * 72)
    cnt = {}
    for r in results:
        cnt[r["status"]] = cnt.get(r["status"], 0) + 1
    say("  合计 %d 项：%s"
        % (len(results), " / ".join("%s %d" % (k, v)
                                    for k, v in sorted(cnt.items()))))
    align = next((r for r in results if r["item"] == "kline_multi_align"), None)
    eff = int((align or {}).get("detail", {}).get("effective_common_days") or 0)
    gates = all(any(r["item"] == it and r["status"] == OK for r in results)
                for it in ("quote_list_expired", "kline_daily",
                           "kline_multi_align"))
    verdict = ("✓ 关键能力齐备；有效共同交易日 %d 根，可据此评估回填" % eff
               if gates and eff else "⚠ 关键能力有缺或有效共同交易日为 0，先别写 backfill")
    say("  %s" % verdict)
    if not a.offline:
        say("  说明：有效共同交易日已剔除 datetime=0 填充行、未来占位行、"
            "非正/NaN 收盘价；这才是重建展期收益率 R 的真实上界。")

    doc = {"mode": mode, "ts": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "symbols": SYMS, "results": results, "counts": cnt,
           "verdict": verdict, "disclaimer": DISCLAIMER,
           "effective_common_days": eff,
           "note": "offline 仅为分类自检，不代表联网实测" if a.offline else ""}

    if a.offline:
        say("  [offline] 未落盘（避免把自检结果当成真实探测%s）"
            % ("；--save 在自检模式下刻意忽略" if a.save else ""))
    elif not a.no_save:
        try:
            os.makedirs(FUND_DIR, exist_ok=True)
            jp = os.path.join(FUND_DIR, "probe_hist.json")
            io.open(jp, "w", encoding="utf-8").write(
                json.dumps(doc, ensure_ascii=False, indent=2))
            rp = os.path.join(FUND_DIR, "probe_hist_report.md")
            lines = ["# 历史回填能力清单", "",
                     "- 模式：%s" % mode, "- 时间：%s" % doc["ts"],
                     "- 免责条款声明：%s" % DISCLAIMER, "",
                     "| 项 | 状态 | 明细 |", "|---|---|---|"]
            for r in results:
                lines.append("| %s | %s | `%s` |"
                             % (r["item"], r["status"],
                                json.dumps(r["detail"], ensure_ascii=False)))
            lines += ["", "合计：%s" % cnt, "", "结论：%s" % verdict, "",
                      "⚠ 完整文本以官方页面为准，不作法律解读。"]
            io.open(rp, "w", encoding="utf-8").write("\n".join(lines) + "\n")
            say("  已保存 → %s" % jp)
            say("  能力清单 → %s" % rp)
        except Exception as e:
            say("  [warn] 能力清单写盘失败：%s（不影响屏幕输出）" % e)
    say("=" * 72)
    return 0


def _tqsdk_ver():
    try:
        import tqsdk
        return getattr(tqsdk, "__version__", "?")
    except Exception:
        return "未安装"


if __name__ == "__main__":
    sys.exit(main())
