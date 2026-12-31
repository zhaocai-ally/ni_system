#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
全功能测试脚本
==============
遍历 ni.py 的只读命令，把全部输出重定向到当前目录下的 ad.txt。

排除两类命令（共 5 个）：
  1. 开平仓：open / close / wizard（wizard 会引导开仓）
  2. 写操作：config / cash（会改本金与设置）

特点：
  - 每条命令带退出码与耗时
  - 末尾汇总「失败命令清单」，含首行错误
  - 以 UTF-8 写入并容错替换不可编码字符（避免 Windows gbk 崩溃）
  - paper 去掉 --reset（否则清空模拟盘持仓）
  - daemon 强制加 --once（否则常驻循环不退出）

用法：
  python run_all_tests.py                 # 跑全部，输出到 ad.txt
  python run_all_tests.py --dry-run       # 只看要跑哪些，不执行
  python run_all_tests.py --timeout 180   # 单命令超时秒数（默认 120）
  python run_all_tests.py --include-tq    # 连 tq.py 的联网命令一起跑
  python run_all_tests.py --out my.txt    # 指定输出文件
"""

import os
import re
import subprocess
import sys
import time

# 编码兜底：重定向到文件时 Windows 会把 stdout 降级成 gbk，
# 遇到 ✓ ⚠ 等符号会抛 UnicodeEncodeError。
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    import safeio  # noqa: F401  项目自带的编码保护模块
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
NI = os.path.join(HERE, "ni.py")
TQ = os.path.join(HERE, "tq.py")

# ----------------------------------------------------------- 排除清单
# 开平仓 + 写操作，任何情况下都不跑
EXCLUDE_ALWAYS = {
    "open",          # 开仓
    "close",         # 平仓
    "wizard",        # 开仓引导
    "config",        # 改设置
    "cash",          # 改本金
    "move-stop",     # 改持仓止损（等同改仓）
    "restore",       # ⛔ 回滚覆盖数据，最危险
    "import-pos",    # 导入持仓 = 改仓
    "import-fills",  # 导入成交 = 改账本
    "log",           # ⛔ 记录一笔交易 = 直接写 trades.json
    "statement",     # 结算单导入（--apply 会建仓），且必填 --path
    "sync",          # 同步 = 改权益/持仓
    "tech-verify",   # 实测会挂起等待输入，无参数时会卡死
}

# 分组：(组名, [命令, ...] 或 (命令, 附加参数))
GROUPS = [
    ("基础查询", [
        "status", "today", "brief", "dashboard", "daily",
    ]),
    ("持仓与风险", [
        "watch", "portfolio", "monitor", "budget", "stress",
        "scenario", "gap", "depth", "option",
    ]),
    ("纪律层", [
        "discipline", "curve", "freq", "scale", "roadmap",
        "decay", "fit", "check", "trail-tp", ("fit", "--symbol NI"),
    ]),
    ("技术分析", [
        "tech", "tech-scan", "signal", "levels", "atr",
        "atr-compare", "contract", "contract-cmp",
        ("tech", "--symbol NI"), ("atr-compare", "--symbol NI"),
    ]),
    ("策略与回测", [
        "strategy", "backtest", "bt-real", "optimize",
        "compare", "corr", "spread", "compound", "plan",
    ]),
    ("成本与仓位", [
        "cost", "cost-sens", "breakeven", "slip",
        ("kelly", "--winrate 0.757 --rr 0.59 --symbol NI2612"),
        ("cost-sens", "--symbol NI --family donchian"),
    ]),
    ("复盘与统计", [
        "review", "postmortem", "signif", "card", "export",
        # ⚠ 验证层默认 symbol=NI2612 + period=daily，而 NI2612 日线只有
        #   198 根 < 200 阈值 → 每次都输出"数据不足"白跑一趟。
        #   该合约 60 分钟线有 1746 根，够用且无换月跳空。
        ("slip-audit", "--symbol AUTO --period 60"),
    ]),
    ("数据与历史", [
        "history", "data", "snapshot",
        ("history", "--do meta"), ("history", "--do atr"),
    ]),
    ("验证层", [
        ("walkforward", "--symbol AUTO --period 60"),
        ("sweep", "--symbol AUTO --period 60"),
        ("paper", "--symbol AUTO --period 60"),
    ]),
    ("实时层", [
        ("daemon", "--once"), "alert", "ticker", "quote",
    ]),
    ("扩展层", [
        "scan", "alloc", "timing", "screener", "forecast",
        "volcone", "calendar", "port",
        ("timing", "--cross NI,SS,AG"), ("scan", "--top 30"),
    ]),
    ("备份与维护", [
        "autobackup", "backup", "snapshot",
        ("pg", "signal --contract NI2612"),
    ]),
]

# tq.py 的联网命令，默认跳过
TQ_GROUPS = [
    ("TQ联网", [
        "doctor", "strategies", "contracts",
    ]),
]


def _build_cmd(item, exe):
    """把 (命令, 附加参数) 或 命令 归一化成字符串"""
    if isinstance(item, (tuple, list)):
        name, extra = item[0], " ".join(str(x) for x in item[1:])
    else:
        name, extra = item, ""
    return name, "%s %s %s" % (exe, name, extra) if extra else "%s %s" % (exe, name)


def _local_bars(symbol, period):
    """本地该合约该周期的 K 线根数（不含表头）；文件不存在返回 0"""
    d = os.path.join(HERE, "data", "history")
    p = str(period).lower()
    name = ("%s.csv" % symbol) if p in ("daily", "d", "1d", "day", "") \
        else ("%s_m%s.csv" % (symbol, period))
    try:
        with open(os.path.join(d, name), "r", encoding="utf-8", errors="replace") as f:
            return max(0, sum(1 for _ in f) - 1)
    except Exception:
        return 0


def _verify_symbol(period=60):
    """验证层用哪个合约：优先 NI2612（无换月跳空），数据不足则回退主连 NI0"""
    for s in ("NI2612", "NI0"):
        if _local_bars(s, period) >= 200:
            return s
    return "NI0"


def collect(include_tq=False):
    """返回 [(组名, [(命令名, 完整命令), ...]), ...]"""
    out = []
    for gname, items in GROUPS:
        cmds = []
        for it in items:
            name, full = _build_cmd(it, '"%s"' % sys.executable if False else "python")
            if name in EXCLUDE_ALWAYS:
                continue
            # 验证层合约自适应：本机有哪个就用哪个，避免固定写死导致白跑
            if "AUTO" in full:
                full = full.replace("AUTO", _verify_symbol())
            cmds.append((name, full.replace("python ", 'python "%s" ' % NI)))
        if cmds:
            out.append((gname, cmds))
    if include_tq:
        for gname, items in TQ_GROUPS:
            cmds = []
            for it in items:
                name, full = _build_cmd(it, "python")
                if name in EXCLUDE_ALWAYS:
                    continue
                cmds.append((name, full.replace("python ", 'python "%s" ' % TQ)))
            if cmds:
                out.append((gname, cmds))
    return out


def main():
    args = sys.argv[1:]
    dry = "--dry-run" in args
    include_tq = "--include-tq" in args
    timeout = 120
    out_file = "ad.txt"
    for i, a in enumerate(args):
        if a == "--timeout" and i + 1 < len(args):
            try:
                timeout = int(args[i + 1])
            except Exception:
                pass
        if a == "--out" and i + 1 < len(args):
            out_file = args[i + 1]

    groups = collect(include_tq=include_tq)
    total = sum(len(c) for _, c in groups)

    if dry:
        print("共 %d 组 / %d 条命令（排除 %s）" % (
            len(groups), total, "、".join(sorted(EXCLUDE_ALWAYS))))
        for gname, cmds in groups:
            print("\n[%s]  %d 条" % (gname, len(cmds)))
            for name, full in cmds:
                print("   %s" % full)
        return 0

    out_path = os.path.join(os.getcwd(), out_file)
    lines = []
    failed = []
    n = 0

    def emit(s=""):
        lines.append(s)
        try:
            print(s)
        except Exception:
            pass

    emit("=" * 78)
    emit("  全功能测试   ni.py 只读命令")
    emit("  排除：%s" % "、".join(sorted(EXCLUDE_ALWAYS)))
    emit("  单命令超时 %d 秒" % timeout)
    emit("=" * 78)

    for gi, (gname, cmds) in enumerate(groups, 1):
        emit()
        emit("=" * 78)
        emit("  [%d/%d] %s   （%d 条）" % (gi, len(groups), gname, len(cmds)))
        emit("=" * 78)
        for name, full in cmds:
            n += 1
            emit()
            emit("----- [%d/%d] %s -----" % (n, total, full))
            t0 = time.time()
            try:
                p = subprocess.run(
                    full, shell=True, cwd=HERE,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    timeout=timeout,
                )
                rc, out = p.returncode, p.stdout
            except subprocess.TimeoutExpired:
                rc, out = -1, ("⚠ 超时（>%d 秒），已跳过" % timeout).encode("utf-8")
            except Exception as ex:
                rc, out = -2, ("⚠ 执行异常：%s" % ex).encode("utf-8")
            dt = time.time() - t0
            try:
                txt = out.decode("utf-8", errors="replace")
            except Exception:
                txt = str(out)
            emit("[exit=%s] [%.2fs]" % (rc, dt))
            emit(txt.rstrip())
            if rc != 0:
                first = ""
                for ln in txt.splitlines():
                    s = ln.strip()
                    if s and ("error" in s.lower() or "错误" in s
                              or "Traceback" in s or "⚠" in s):
                        first = s
                        break
                failed.append((full, rc, dt, first or txt.strip().splitlines()[:1]))

    emit()
    emit("=" * 78)
    emit("  汇总：共 %d 条，失败 %d 条" % (total, len(failed)))
    emit("=" * 78)
    if failed:
        emit()
        emit("失败命令清单（%d 个）" % len(failed))
        for full, rc, dt, first in failed:
            emit("  ✕ %s  [exit=%s] [%.1fs]" % (full, rc, dt))
            if isinstance(first, list):
                first = first[0] if first else ""
            emit("     首行错误：%s" % first)
    else:
        emit("  ✓ 全部通过")

    try:
        with open(out_path, "w", encoding="utf-8", errors="replace") as f:
            f.write("\n".join(lines))
    except Exception as ex:
        print("写入 %s 失败：%s" % (out_path, ex))
        return 1

    print()
    print("已写入 %s（%d 字符）" % (out_path, sum(len(x) for x in lines)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
