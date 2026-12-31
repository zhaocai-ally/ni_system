#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
全品种分钟线循环抓取 fetch_all_min.py

【为什么要单独写这个脚本】
  ni.py 的 `history --do update --symbol X --min` 里有硬限制：

      if len(syms) > 3:
          print("⚠ 品种数过多，跳过分钟线更新（请逐个品种执行）")

  即一次最多只能传 3 个品种，第 4 个开始整段不跑。要拉全库（69 个品种），
  只能在外层循环、每次只传 1 个品种。本脚本就是做这件事，并补上三件
  单品种调用做不到的事：

    1. 断点续传 —— 中断后不必从头再来（69 个品种全量约 30 分钟）
    2. 限流保护 —— 连续失败自动退避，避免被新浪封 IP
    3. 僵尸跳过 —— 日线已停更的品种（如 WR）不再浪费配额

【重要预期】
  新浪分钟线有 1023 根硬上限（≈4 个月），所以拉完全品种，每个品种
  也只有约 1023 根。这跟 NI 现在 8600+ 根（tqsdk 攒了 3 个月）不是一个
  量级，新浪补不出来。本脚本能做的是「让 69 个品种都有一段可用的近期
  分钟线」，不是「把历史补齐」。

用法：
  python fetch_all_min.py --dry-run              # 只看计划，不联网
  python fetch_all_min.py                        # 全品种增量
  python fetch_all_min.py --symbols NI,SS        # 只跑指定品种
  python fetch_all_min.py --periods 60           # 只跑 60 分钟
  python fetch_all_min.py --limit 5              # 只跑前 5 个（测试）
  python fetch_all_min.py --full                 # 强制全量重抓
  python fetch_all_min.py --restart              # 丢弃进度从头跑
  python fetch_all_min.py --include-stale        # 僵尸品种也拉
"""

import argparse
import json
import os
import sys
import time
import traceback
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import history as H  # noqa: E402
import universe as U  # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))
PROGRESS = os.path.join(BASE, "data", "fetch_all_min.progress.json")
LOG = os.path.join(BASE, "data", "fetch_all_min.log")

LINE = "=" * 78
THIN = "-" * 78

DEFAULT_PERIODS = (5, 15, 30, 60)
GAP_PERIOD = 4.0      # 周期间隔（与 ni.py 内部一致）
GAP_SYMBOL = 3.0      # 品种间隔
STALE_DAYS = 30       # 日线超过这个天数未更新视为僵尸
MAX_CONSEC_FAIL = 6   # 连续多少品种全失败就中止（判定为被限流）


# ---------------------------------------------------------------- 进度文件
def _load_progress():
    if not os.path.exists(PROGRESS):
        return {}
    try:
        with open(PROGRESS, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        # 进度文件损坏时不要让它挡住运行，重来即可
        return {}


def _save_progress(p):
    """原子写：先写临时文件再 rename，避免中断时留下半个 JSON"""
    os.makedirs(os.path.dirname(PROGRESS), exist_ok=True)
    tmp = PROGRESS + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(p, f, ensure_ascii=False, indent=1)
        if os.path.exists(PROGRESS):
            os.remove(PROGRESS)
        os.rename(tmp, PROGRESS)
    except Exception:
        pass


def _log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------- 代码转换
def main_code(sym):
    """
    项目代码 -> 连续代码（NI -> NI0）。
    规则与 ni.py:_main_code 保持一致：已含数字原样返回，纯字母才补 0。
    """
    s = str(sym or "").strip().upper()
    if any(ch.isdigit() for ch in s):
        return s
    return s + "0" if s else s


def days_since(datestr):
    """'2026-09-09' -> 距今天数；解析不了返回 None"""
    if not datestr:
        return None
    try:
        d = datetime.strptime(str(datestr)[:10], "%Y-%m-%d")
        return (datetime.now() - d).days
    except Exception:
        return None


# ---------------------------------------------------------------- 单品种
def fetch_one(sym, periods, gap, force_full, tries=3):
    """
    抓取单个品种的多个周期。
    返回 dict(ok, rows={period: n}, errs=[...], secs)
    """
    code = main_code(sym)
    out = {"ok": True, "rows": {}, "errs": [], "secs": 0.0}
    t0 = time.time()
    for i, p in enumerate(periods):
        if i:
            time.sleep(gap)
        ok = False
        last_err = ""
        for attempt in range(tries):
            try:
                r = H.update_min(code, period=p, timeout=45,
                                 force_full=force_full)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                last_err = f"{type(e).__name__}: {str(e)[:40]}"
                if attempt < tries - 1:
                    time.sleep(5)
                continue
            if r.get("ok"):
                out["rows"][p] = r.get("total", 0)
                ok = True
                break
            last_err = str(r.get("err", ""))[:44]
            if attempt < tries - 1:
                time.sleep(5)
        if not ok:
            out["errs"].append(f"m{p}: {last_err}")
    out["ok"] = bool(out["rows"])
    out["secs"] = round(time.time() - t0, 1)
    return out


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser(
        description="全品种分钟线循环抓取（逐个品种绕开 ni.py 的 3 品种上限）")
    ap.add_argument("--symbols", default="",
                    help="只跑指定品种，逗号分隔，默认全库")
    ap.add_argument("--periods", default="5,15,30,60",
                    help="周期，逗号分隔，默认 5,15,30,60")
    ap.add_argument("--full", action="store_true", help="强制全量重抓")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 个（测试）")
    ap.add_argument("--dry-run", action="store_true", help="只看计划不联网")
    ap.add_argument("--restart", action="store_true", help="丢弃进度从头跑")
    ap.add_argument("--include-stale", action="store_true",
                    help="日线停更的僵尸品种也拉（默认跳过）")
    ap.add_argument("--gap", type=float, default=GAP_PERIOD,
                    help=f"周期间隔秒数，默认 {GAP_PERIOD}")
    ap.add_argument("--gap-symbol", type=float, default=GAP_SYMBOL,
                    help=f"品种间隔秒数，默认 {GAP_SYMBOL}")
    ap.add_argument("--tries", type=int, default=3, help="单周期重试次数")
    a = ap.parse_args()

    periods = tuple(int(x) for x in a.periods.split(",") if x.strip())
    syms = ([s.strip().upper() for s in a.symbols.split(",") if s.strip()]
            if a.symbols else sorted(U.ALL.keys()))
    if a.limit:
        syms = syms[:a.limit]

    print(LINE)
    print("  全品种分钟线抓取")
    print(LINE)
    print(f"  品种 {len(syms)} 个    周期 {','.join(str(p) for p in periods)}"
          f"    {'强制全量' if a.full else '增量（首次自动全量）'}")
    est = len(syms) * (len(periods) * (a.gap + 2.0) + a.gap_symbol)
    print(f"  预计耗时 约 {est/60:.0f} 分钟"
          f"（每周期请求约 2 秒 + 间隔 {a.gap:g} 秒）")

    prog = {} if a.restart else _load_progress()
    if a.restart and os.path.exists(PROGRESS):
        try:
            os.remove(PROGRESS)
        except Exception:
            pass
    done = prog.get("syms", {})
    resumed = [s for s in syms if done.get(s, {}).get("ok")]
    if resumed:
        print(f"  续跑：{len(resumed)} 个品种上次已成功，跳过"
              f"（--restart 可强制重跑）")
        syms_todo = [s for s in syms if s not in resumed]
    else:
        syms_todo = list(syms)

    # 僵尸判定：日线停更超过 STALE_DAYS 天
    stale = []
    if not a.include_stale:
        keep = []
        for s in syms_todo:
            d = days_since(H.last_bar_date(main_code(s)))
            if d is not None and d > STALE_DAYS:
                stale.append((s, d))
            else:
                keep.append(s)
        syms_todo = keep
    if stale:
        print(f"  跳过 {len(stale)} 个僵尸品种（日线 >{STALE_DAYS} 天未更新）："
              f"{', '.join(s for s, _ in stale[:8])}"
              f"{' …' if len(stale) > 8 else ''}")
        print("    （--include-stale 可强制拉，但大概率仍返回空）")

    print(THIN)
    if a.dry_run:
        print("  演练模式，将依次抓取：")
        chunk = syms_todo[:20]
        print("   " + "  ".join(chunk))
        if len(syms_todo) > 20:
            print(f"   … 共 {len(syms_todo)} 个")
        print(THIN)
        print("  确认无误后去掉 --dry-run 运行")
        print(LINE)
        return 0

    if not syms_todo:
        print("  没有需要抓取的品种")
        print(LINE)
        return 0

    prog.setdefault("syms", {})
    prog["run_started"] = f"{datetime.now():%Y-%m-%d %H:%M:%S}"
    prog["run_finished"] = ""
    _save_progress(prog)
    _log(f"start symbols={len(syms_todo)} periods={periods} full={a.full}")

    print(f"  {'品种':<8}" + "".join(f"{('m'+str(p)):>8}" for p in periods)
          + f"{'耗时':>8}")
    t_all = time.time()
    ok_n = fail_n = 0
    consec_fail = 0
    failures = []
    interrupted = False

    for i, s in enumerate(syms_todo):
        try:
            r = fetch_one(s, periods, a.gap, a.full, tries=a.tries)
        except KeyboardInterrupt:
            interrupted = True
            break
        except Exception:
            _log(f"{s} EXC " + traceback.format_exc(limit=1).replace("\n", " "))
            r = {"ok": False, "rows": {}, "errs": ["exception"], "secs": 0}

        cells = "".join(f"{r['rows'].get(p, 0):>8}" for p in periods)
        tag = "✓" if r["ok"] else "✕"
        print(f"  {tag} {s:<6}" + cells + f"{r['secs']:>7.1f}s")

        prog["syms"][s] = {
            "ok": r["ok"], "rows": r["rows"], "errs": r["errs"],
            "ts": f"{datetime.now():%m-%d %H:%M}",
        }
        if r["ok"]:
            ok_n += 1
            consec_fail = 0
            _log(f"{s} ok rows={r['rows']}")
        else:
            fail_n += 1
            consec_fail += 1
            failures.append((s, r["errs"][0] if r["errs"] else "?"))
            _log(f"{s} FAIL {r['errs']}")

        # 连续太多品种全失败 —— 判定被限流，提前收手而不是硬撑到封 IP
        if consec_fail >= MAX_CONSEC_FAIL:
            print(THIN)
            print(f"  ⚠ 连续 {consec_fail} 个品种失败，疑似接口限流，"
                  f"已中止（进度已保存，稍后 --resume 续跑）")
            interrupted = True
            break

        if i < len(syms_todo) - 1:
            time.sleep(a.gap_symbol)

        _save_progress(prog)

    elapsed = time.time() - t_all
    if not interrupted:
        prog["run_finished"] = f"{datetime.now():%Y-%m-%d %H:%M:%S}"
    _save_progress(prog)

    print(THIN)
    total_rows = sum(sum(v.get("rows", {}).values())
                     for v in prog["syms"].values())
    print(f"  成功 {ok_n} / {len(syms_todo)}    失败 {fail_n}    "
          f"耗时 {elapsed/60:.1f} 分钟")
    print(f"  累计分钟线 {total_rows:,} 条（本次涉及品种）")
    if failures:
        print(THIN)
        print("  失败品种（多为无夜盘 / 已停牌 / 接口不支持）：")
        for s, e in failures[:10]:
            print(f"    {s:<6} {e[:52]}")
        if len(failures) > 10:
            print(f"    … 共 {len(failures)} 个")
    if interrupted:
        print(THIN)
        print("  ⚠ 未完成，进度已保存 → python fetch_all_min.py 继续")
    print(THIN)
    print("  ⚠ 新浪分钟线硬上限 1023 根（≈4 个月），拉完也只有近期一段；")
    print("    NI 现有 8600+ 根是 tqsdk 攒的，新浪补不出来。")
    print(LINE)
    return 1 if fail_n else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n  已中断（进度已保存）")
        sys.exit(130)
