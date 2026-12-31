# -*- coding: utf-8 -*-
"""逐笔数据缺口补齐（手续费 / 开仓时间）。

为什么单独成模块：
    aibrief --do validate 会报「手续费为 0 N 笔」「缺开仓时间 N 笔」，
    但长期以来只报不修 —— 用户看到警告却无从下手，缺口就一直挂着。
    补齐动作涉及写 trades.json，必须备份在先、且【绝不动 pnl】。

⚠ 核心安全约束：只补【字段】，不改【盈亏】。
    fee 字段为 0 的那几笔，pnl 里其实已经扣过手续费了
    （例：#23 毛利 310 - 6.6 = 303.4，记录的 pnl 就是 303.4）。
    所以补 fee=6.6 只是把「已扣但没记账」的金额补回字段，
    若误把 pnl 再减一次 6.6，账本就凭空少 13.2 元。
"""

import os
import json
import statistics

HERE = os.path.dirname(os.path.abspath(__file__))
TRADES_FILE = os.path.join(HERE, "data", "trades.json")


def load():
    if not os.path.exists(TRADES_FILE):
        return []
    try:
        with open(TRADES_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, list) else []
    except Exception:
        return []


def save(rows):
    with open(TRADES_FILE, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)


def _f(v):
    try:
        return float(v or 0)
    except Exception:
        return 0.0


def suggest_fee(rows, sym):
    """建议手续费 = 同品种已有非零 fee 的中位数。

    实测样本：24 笔非零 fee 全部为 6.6（沪镍双边 3.3×2），
    与国泰君安结算单实测一致，所以中位数是可靠建议值。
    """
    vals = [_f(t.get("fee")) for t in rows
            if _f(t.get("fee")) > 0
            and str(t.get("symbol", "")).upper() == str(sym).upper()]
    if not vals:
        vals = [_f(t.get("fee")) for t in rows if _f(t.get("fee")) > 0]
    if not vals:
        return 0.0
    return round(statistics.median(vals), 2)


def scan(rows):
    """扫描两类缺口：fee 为 0、开仓时间不可靠。

    ⚠ 「开仓时间不可靠」包含两种情况，第二种更隐蔽：
       1) opened_at 字段为空
       2) opened_at 与平仓 time 完全相同 —— 流水导入时缺开仓明细，
          拿平仓时间顶替，于是 hold_hours 记成 0。
          实测 #3/#7/#10/#14/#16 全是这种，持仓时长结论因此不可信。
          这些笔是日内交易，真实持仓时长不可能是 0。

    返回 [(序号1-based, 类型, 描述)]，类型 ∈ {'fee','opened'}。
    """
    out = []
    for i, t in enumerate(rows, 1):
        _desc = "%s %s  %+.2f" % (t.get("symbol", "?"),
                                  str(t.get("time", ""))[:16],
                                  _f(t.get("pnl")))
        if _f(t.get("fee")) <= 0:
            out.append((i, "fee", _desc))
        _oa = str(t.get("opened_at") or "").strip()
        _tm = str(t.get("time") or "").strip()
        if not _oa:
            out.append((i, "opened", _desc + "   [缺 opened_at]"))
        elif _oa[:16] == _tm[:16]:
            out.append((i, "opened",
                        _desc + "   [opened_at=平仓时间，持仓记 0]"))
    return out


def apply_fee(rows, idx, fee):
    """补第 idx 笔（1-based）的手续费。返回 (ok, msg)。

    ⚠ 只写 fee 字段；pnl 保持原值不动（见模块头说明）。
    """
    if idx < 1 or idx > len(rows):
        return False, "笔号越界（共 %d 笔）" % len(rows)
    t = rows[idx - 1]
    old = _f(t.get("fee"))
    t["fee"] = round(float(fee), 2)
    return True, "#%d fee %.2f -> %.2f（pnl 保持 %.2f 不变）" % (
        idx, old, float(fee), _f(t.get("pnl")))


def apply_opened(rows, idx, opened_at):
    """补第 idx 笔（1-based）的开仓时间。返回 (ok, msg)。"""
    if idx < 1 or idx > len(rows):
        return False, "笔号越界（共 %d 笔）" % len(rows)
    s = str(opened_at or "").strip()
    if len(s) < 10:
        return False, "时间格式应为 YYYY-MM-DD HH:MM"
    t = rows[idx - 1]
    old = t.get("opened_at") or "(空)"
    t["opened_at"] = s
    # 有开仓时间就能重算持仓时长，否则 hold_hours 记 0 会低估
    try:
        import datetime as _dt
        t0 = _dt.datetime.strptime(s[:16], "%Y-%m-%d %H:%M")
        t1 = _dt.datetime.strptime(str(t.get("time", ""))[:16], "%Y-%m-%d %H:%M")
        hrs = (t1 - t0).total_seconds() / 3600.0
        if hrs >= 0:
            t["hold_hours"] = round(hrs, 1)
    except Exception:
        pass
    return True, "#%d opened_at %s -> %s" % (idx, old, s)


def fix_all_fee(rows, dry=False):
    """批量补所有 fee=0 的笔（用同品种中位数）。返回 [(idx, fee), ...]"""
    done = []
    for i, t in enumerate(rows, 1):
        if _f(t.get("fee")) > 0:
            continue
        sug = suggest_fee(rows, t.get("symbol", ""))
        if sug <= 0:
            continue
        if not dry:
            t["fee"] = sug
        done.append((i, sug))
    return done
