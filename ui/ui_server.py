#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
期货风控系统 · 本地网页 UI 后端

设计原则：
  1. 不重写任何业务逻辑 —— 全部通过调用 ni.py 的 CLI 完成，
     保证 UI 与命令行结果完全一致，不引入第二套实现。
  2. 写操作（开仓/平仓/导入/覆盖）必须走 POST 且显式确认，
     只读操作走 GET。
  3. 默认只监听 127.0.0.1，不对外暴露。
     需要手机 / 局域网访问时加 --host 0.0.0.0，此时会自动生成
     一次性口令（也可用 --token 指定），防止局域网内他人执行写操作。

启动：
  python3 ui/ui_server.py                       # 仅本机
  python3 ui/ui_server.py --host 0.0.0.0        # 监听所有网卡（自动带口令）
  python3 ui/ui_server.py --host 0.0.0.0 --token abc123
  python3 ui/ui_server.py --host 0.0.0.0 --no-token   # 无口令，仅可信网络
"""

import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
ThreadingHTTPServer.daemon_threads = True   # v2.23.0：SSE 长连接不阻塞退出
from urllib.parse import urlparse, parse_qs, unquote, quote

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)          # 项目根目录（ni.py 所在）
STATIC = os.path.join(HERE, "static")

# 产物文件可经 /api/file 打开的类型白名单（超出一律 400）
FILE_CT = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv; charset=utf-8-sig",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".pdf": "application/pdf",
}

# ni.py 位于根目录，需要把它加入模块搜索路径（CLI 内部 import 依赖）
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PYEXE = sys.executable

# ---------------- 监听地址与口令（--host / --token 决定）
HOST = "127.0.0.1"        # 实际绑定的地址
TOKEN = None              # 非 None 时，所有请求都要过口令校验


def is_public_host(h):
    return h not in ("127.0.0.1", "localhost", "::1", "")


def lan_ips():
    """本机局域网 IPv4 列表（供手机访问时显示）"""
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))       # 不发真实数据包，只取路由出口 IP
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            ips.append(ip)
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips

# ---------------------------------------------------------------- 命令表

# 写操作：会改动 trades / positions / config / 备份等，必须确认
WRITE_CMDS = {
    "open", "close", "move-stop", "backup", "restore", "snapshot",
    "autobackup", "config", "log", "pg", "sync", "fill",
    # tq-update 会写 data/history 下的行情文件
    "tq-update",
    # 守护进程写告警文件；到价提醒写定义；模拟盘写成交记录
    "daemon", "alert", "paper",
}
# 本身只读、但带特定参数会写数据的命令：cmd -> 触发写的参数值
ARG_WRITE = {
    "cash": {"--do"},
    "compound": {"--save"},
    "history": {"--do"},
    # bar --do rebuild 写 data/history/*_1M/_1Y.csv（只读数据，仍按写确认）
    "bar": {"--do"},
    "cache": {"--do"},
    "forecast": {"--do"},
    "trail-tp": {"--set"},
    "freq": {"--set-cap"},
    "import-fills": {"--apply"},
    "import-pos": {"--apply"},
    "statement": {"--apply"},
    # 技术评级默认根数/默认品种写 data/ui_prefs.json（虽非交易数据，仍按写操作确认）
    "tech": {"--set-days", "--set-all", "--set-symbol"},
    "alert": {"--add", "--del", "--clear"},
    "paper": {"--reset"},
}
# forecast --do 的只读子动作（写动作如 backfill/calibrate/adopt 仍需确认）
FORECAST_READONLY_DO = {"lab", "bench", "coverage", "list", "stats",
                        "weights", "signs"}
# 需要二次确认的危险参数（整体覆盖类）
DANGER_ARGS = {"--apply", "--replace", "--live", "--yes", "--rebuild-atr",
                "--reset", "--full"}

# 复合命令：顶层命令 + 子命令（ni.py 的 pg 必须带子命令才能运行）
SUB_COMMANDS = ["pg order", "pg signal", "pg close", "pg export",
                # 预测实验室：都是 forecast 带 --do 的固定用法
                "forecast --do lab", "forecast --do bench",
                "forecast --do signs", "forecast --do coverage",
                "forecast --do backfill", "forecast --do calibrate",
                "forecast --do stats", "forecast --do weights"]

# tq.py 的命令（天勤量化：数据接入 / 回测 / 策略）
# 界面命令名 -> tq.py 的 argv 片段；run_cli 会据此改调 tq.py 而非 ni.py
TQ_CMDS = {
    "tq-doctor": ["doctor"],
    "tq-quote": ["quote"],
    "tq-strategies": ["strategies"],
    "tq-backtest": ["backtest"],
    "tq-update": ["update"],
}

# 已知命令白名单（与 ni.py add_parser 保持一致，用于前端下拉与校验）
# 注意：order / pg 不在其中 —— 它们是 pg 的子命令或容器，单独执行必然报错
ALL_CMDS = [
    "atr", "atr-compare", "autobackup", "backtest", "backup", "breakeven", "calc",
    "brief", "cache", "changelog",
    "bt-real", "budget", "calendar", "calendar-refresh", "card", "cash", "check",
    "close",
    "compound",
    "compare", "config", "contract", "contract-cmp", "corr", "cost",
    "aibrief",
    "cost-sens", "daily", "dashboard", "data", "depth", "export", "forecast",
    "gap",
    "history", "bar", "import-fills", "import-pos", "kelly", "levels", "log", "fill",
    "fill-list", "fill-undo",
    "monitor", "move-stop", "open", "optimize", "option",
    "plan", "port", "portfolio", "postmortem", "quote", "restore", "review", "trades",
    "scenario", "screener", "signal", "signif", "slip", "snapshot", "spread",
    "statement", "status", "strategy", "stress", "sync", "tech", "tech-scan",
    "tech-verify", "tech-attr", "tech-validate", "today",
    "fund", "volcone", "watch", "wizard",
    # 纪律层（行为约束：处置效应/风格归因/频率/适配/路径/退化/追踪止盈）
    "discipline", "curve", "scale", "freq", "fit", "roadmap", "decay",
    "trail-tp",
    # 天勤量化（tq.py）：数据接入与策略回测
    "tq-doctor", "tq-quote", "tq-strategies", "tq-backtest", "tq-update",
    # 实时层（第一档）：守护进程 / 到价提醒 / 价格条
    "daemon", "alert", "ticker",
    # 验证层（第二档）：滚动检验 / 参数面 / 模拟盘 / 滑点审计
    "walkforward", "sweep", "paper", "slip-audit",
    # 扩展层（第三档）：全市场扫描 / 组合分配
    "scan", "alloc",
    # 时段分析：开仓/平仓时段
    "timing",
] + SUB_COMMANDS

# 执行较慢的命令，放宽超时并在界面提示
SLOW_CMDS = {"tech-verify", "tech-attr", "tech-validate", "fund",
             "optimize", "backtest",
             "bt-real", "tech-scan", "strategy",
             "corr", "atr-compare", "dashboard", "export", "sync", "monitor", "brief",
             "forecast", "fit", "roadmap", "discipline",
             "tq-doctor", "tq-quote", "tq-backtest", "tq-update",
             "scan", "sweep", "walkforward", "alloc", "daemon", "timing"}
# 联网批量更新类：品种一多就要好几分钟，单独放宽到 30 分钟
NET_CMDS = {"history", "cache", "tq-update", "tq-sync", "sync", "export"}
NET_TIMEOUT = 1800
SLOW_TIMEOUT = 600

# 界面自动附加的参数：让命令附带结构化数据，界面才好渲染成真表格
# （命令行不带这些参数时行为完全不变，不引入第二套实现）
UI_EXTRA_ARGS = {
    # 只读上下文包：界面里直接打印出来，方便整段复制给 AI
    "aibrief": ["--stdout"],
    "compound": ["--table", "--chart"],
    # 回测对比表：界面渲染成真表格（手机端卡片化），命令行不带则行为不变
    "tq-backtest": ["--table", "--chart"],
    # 资金曲线：界面渲染成真图表（曲线 + 月度净利柱状），命令行不带则行为不变
    "curve": ["--chart"],
    # 技术评级：各维度加权贡献柱状图；命令行不带则行为不变
    "tech": ["--chart"],
    # 时段分析：多张对比表 + 去趋势/固定跨度图表
    "timing": ["--table", "--chart", "--matrix"],
}


def with_ui_args(cmd, args):
    """界面调用时自动补上结构化输出参数（用户已显式指定则不重复加）。"""
    extra = UI_EXTRA_ARGS.get(cmd)
    if not extra:
        return list(args)
    out = list(args)
    for e in extra:
        if e not in out:
            out.append(e)
    return out

# 命令中文名（界面展示用；命令本体仍为英文，终端输入两者皆可）
CMD_ZH = {
    # 账户
    "status": "账户总览", "cash": "本金出入金", "compound": "复利目标",
    "today": "今日交易", "review": "交易复盘",
    "trades": "历史交易记录", "trade-list": "历史交易记录",
    "portfolio": "持仓组合", "watch": "持仓监控", "export": "导出表格", "dashboard": "仪表盘",
    "log": "操作日志",
    "today-cal": "交易日历",
    "fill": "成交流水补录", "fill-list": "补录台账", "fill-undo": "撤销补录",
    # 交易
    "plan": "交易计划", "wizard": "开仓向导", "open": "开仓", "close": "平仓",
    "move-stop": "移动止损", "breakeven": "保本价", "cost": "成本测算",
    "order": "下单指令", "card": "操作卡片",
    # 行情
    "quote": "实时报价", "tech": "技术评级", "levels": "关键价位", "contract": "合约详情",
    "signal": "信号汇总", "gap": "外盘跳空", "depth": "盘口深度", "tech-scan": "全市场扫描",
    "daily": "盘前简报", "monitor": "板块监控",
    # 分析
    "postmortem": "复盘分析", "signif": "显著性检验", "tech-verify": "指标验证",
    "tech-attr": "维度归因", "tech-validate": "样本外验证",
    "fund": "非价量数据",
    "strategy": "交易策略",
    "bt-real": "真实回测", "optimize": "参数寻优", "kelly": "凯利仓位",
    "calc": "自定义算式",
    "stress": "压力测试", "backtest": "回测模拟", "budget": "风险预算",
    "port": "组合风险", "slip": "滑点模型",
    # 品种
    "screener": "品种筛选", "calendar": "风险日历", "calendar-refresh": "重建风险日历", "scenario": "情景管理",
    "spread": "价差分析", "corr": "相关性", "compare": "品种对比",
    "volcone": "波动率锥", "atr": "波动幅度", "atr-compare": "波动对比",
    "contract-cmp": "合约对比",
    # 数据
    "history": "历史数据",
    "bar": "月线年线", "cache": "缓存管理",
    "import-fills": "导入成交", "import-pos": "导入持仓",
    "statement": "导入结算单", "sync": "数据同步", "data": "数据概览",
    "snapshot": "快照", "brief": "AI快照",
    "forecast": "走势预测",
    # 预测实验室（forecast --do 的固定用法）
    "forecast --do lab": "预测实验室",
    "forecast --do bench": "预测基准对比",
    "forecast --do signs": "因子符号稳定性",
    "forecast --do coverage": "区间覆盖度",
    "forecast --do backfill": "历史回填",
    "forecast --do calibrate": "概率校准",
    "forecast --do stats": "预测战绩",
    "forecast --do weights": "因子权重",
    # 系统
    "changelog": "更新日志",
    "config": "配置", "backup": "备份", "restore": "恢复", "check": "时段检查",
    "cost-sens": "成本敏感度", "option": "期权分析",
    "autobackup": "自动备份",
    # 纪律层
    "discipline": "纪律体检", "curve": "资金曲线", "scale": "分批建仓减仓",
    "freq": "频率预算", "fit": "品种适配", "roadmap": "能力路径",
    "decay": "策略退化", "trail-tp": "追踪止盈",
    # 时段分析
    "timing": "开平仓时段",
    # pg 子命令（必须带子命令才能运行，界面上作为独立入口）
    "pg order": "下单指令", "pg signal": "信号生成",
    "pg close": "平仓指令", "pg export": "导出指令",
    # 天勤量化
    "tq-doctor": "环境自检", "tq-quote": "实时盘口",
    "tq-strategies": "策略清单",
    "tq-backtest": "策略回测", "tq-update": "行情数据接入",
    # 实时层
    "daemon": "行情守护", "alert": "到价提醒", "ticker": "实时价格条",
    # 验证层
    "walkforward": "滚动检验", "sweep": "参数稳定性面",
    "paper": "模拟盘", "slip-audit": "滑点审计",
    # 扩展层
    "scan": "全市场扫描", "alloc": "组合资金分配",
}
ZH2EN = {v: k for k, v in CMD_ZH.items()}

# 别名命令：界面里点它，实际跑的是另一条命令 + 固定参数。
# ⚠ 前端 FORMS 里已经用 cmd/args 表达了同样的映射，但直接按别名请求
#   （/api/run?cmd=fill-list）时服务端拿到的仍是别名，ni.py 并不认识，
#   所以这里必须再展开一次。前端因为已经拼好了参数，走的不是这条路径。
CMD_ALIAS = {
    "fill-list": ("fill", ["--list"]),
    "today-cal": ("today", ["--cal", "--json"]),
    "fill-undo": ("fill", ["--undo", "--yes"]),
    "calendar-refresh": ("calendar", ["--do", "refresh", "--days", "120"]),
    "forecast-stats": ("forecast", ["--do", "stats"]),
    "forecast-settle": ("forecast", ["--do", "settle"]),
}


def resolve_alias(cmd, args):
    """别名 → (真实命令, 参数)。非别名原样返回。"""
    a = CMD_ALIAS.get(cmd)
    if not a:
        return cmd, list(args or [])
    return a[0], list(a[1]) + list(args or [])


# 侧边栏分组
GROUPS = [
    ("账户", ["status", "cash", "compound", "today", "today-cal", "trades", "review",
              "portfolio", "watch", "export", "dashboard", "log",
              "fill", "fill-list", "fill-undo"]),
    ("交易", ["plan", "wizard", "open", "close", "move-stop", "breakeven",
              "cost", "card"]),
    ("行情", ["quote", "tech", "bar", "levels", "contract", "signal", "gap",
              "depth", "tech-scan", "daily", "monitor"]),
    ("分析", ["strategy", "postmortem", "signif", "tech-verify", "tech-attr", "tech-validate", "fund",
              "forecast", "bt-real", "optimize",
              "kelly", "stress", "backtest", "budget", "port", "slip", "calc"]),
    ("品种", ["screener", "calendar", "calendar-refresh", "scenario", "spread", "corr",
              "compare", "volcone", "atr", "atr-compare", "contract-cmp"]),
    ("数据", ["history", "cache", "import-fills", "import-pos", "statement",
              "sync", "data", "snapshot", "brief"]),
    ("系统", ["changelog", "config", "backup", "restore", "check", "cost-sens",
              "option", "autobackup"]),
    ("纪律", ["discipline", "curve", "scale", "freq", "fit", "roadmap",
              "decay", "trail-tp"]),
    ("指令", ["pg order", "pg signal", "pg close", "pg export"]),
    ("量化", ["tq-quote", "tq-doctor", "tq-strategies", "tq-backtest", "tq-update"]),
    ("实时", ["daemon", "alert", "ticker"]),
    ("验证", ["walkforward", "sweep", "paper", "slip-audit", "scan", "alloc"]),
    ("时段", ["timing"]),
    ("辅助", ["aibrief"]),
    ("实验室", ["forecast --do lab", "forecast --do bench",
                "forecast --do signs", "forecast --do coverage",
                "forecast --do backfill", "forecast --do calibrate",
                "forecast --do stats", "forecast --do weights"]),
]

MAX_OUTPUT = 200_000   # 单次输出上限，防止超大输出卡死前端


# ---------- 自定义「常用命令」 ----------
# 存服务端而非 localStorage：手机与电脑访问同一个服务时，常用命令保持一致。
FAV_PATH = os.path.join(ROOT, "data", "ui_fav.json")
DEFAULT_FAV = ["status", "watch", "today", "daily", "plan", "tech", "forecast",
               "levels", "quote", "open", "close", "review", "card",
               "portfolio", "check", "gap", "postmortem"]


def _valid_cmds():
    """可从界面执行的命令全集（白名单），自定义常用只能从中挑选"""
    ok = set(ALL_CMDS)
    for _g in GROUPS:
        for _c in _g[1]:
            ok.add(_c)
    return ok


def load_fav():
    raw = _read_json(FAV_PATH, None)
    if not isinstance(raw, dict):
        return list(DEFAULT_FAV)
    lst = raw.get("list")
    if not isinstance(lst, list):
        return list(DEFAULT_FAV)
    ok = _valid_cmds()
    out, seen = [], set()
    for c in lst:
        if not isinstance(c, str):
            continue
        c = c.strip()
        if c and c in ok and c not in seen:
            seen.add(c)
            out.append(c)
    return out or list(DEFAULT_FAV)


def save_fav(lst):
    """写入自定义常用；非法/未知命令一律丢弃，返回实际写入的列表"""
    if not isinstance(lst, list):
        return None
    ok = _valid_cmds()
    out, seen = [], set()
    for c in lst:
        if not isinstance(c, str):
            continue
        c = c.strip()
        if c and c in ok and c not in seen:
            seen.add(c)
            out.append(c)
    if not out:
        return None
    try:
        d = os.path.dirname(FAV_PATH)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(FAV_PATH, "w", encoding="utf-8") as f:
            json.dump({"list": out,
                       "updated": time.strftime("%Y-%m-%d %H:%M:%S")},
                      f, ensure_ascii=False, indent=2)
    except Exception:
        return None
    return out



def _read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


# ---------------------------------------------------------------- 共享行情桥
# v2.20.4：界面进程独占一条常驻 TqSDK 会话（depthview）。把它的内存快照
# 原子写到 data/live_quotes.json，让 live.py 的 ticker / daemon / alert /
# watch 这些**别的进程**也能读到同一价，不再出现「盘口 121,150、
# 顶栏浮盈按 121,350」。桥文件是可再生派生数据，不进备份档位。
QUOTE_HUB_PATH = os.path.join(ROOT, "data", "live_quotes.json")
_QUOTE_HUB_LOCK = threading.Lock()
_QUOTE_HUB_LAST = [0.0]


def sync_quote_hub(symbols):
    """把常驻 TqSDK 快照写进共享行情桥；返回写入的合约数。

    ⚠ 只读 depthview 的内存快照，绝不调 depthview.snapshot()：
      后者在无行情时会走 market.quote_resilient 联网降级，单次可卡 25 秒，
      而 /api/ticker 每 12 秒就要响应一次。只认 source=tqsdk 的行，
      降级价一律不进桥 —— 否则「同源同价」会变成「同源同错价」。
    """
    syms = []
    for s in (symbols or []):
        s = str(s or "").strip().upper()
        if s and s not in syms:
            syms.append(s)
    if not syms:
        return 0
    try:
        import depthview as DV
        DV.request(syms)                 # 幂等：确保后台线程订阅了这些合约
        with DV._LOCK:
            snap = {s: dict(DV._S["snap"].get(s) or {}) for s in syms}
    except Exception:
        return 0                          # TqSDK 不可用 → 保留旧桥，让它自然过期
    rows = {}
    for s, d in snap.items():
        try:
            if (str(d.get("source", "")) == "tqsdk"
                    and float(d.get("last") or 0) > 0):
                rows[s] = {
                    "last": float(d.get("last")),
                    "source": "tqsdk",
                    "quote_dt": str(d.get("quote_dt") or ""),
                    "updated": str(d.get("updated") or ""),
                    "stale_days": 0,
                    "warn": str(d.get("warn") or ""),
                }
        except Exception:
            pass
    if not rows:
        return 0
    now = time.time()
    with _QUOTE_HUB_LOCK:
        if now - _QUOTE_HUB_LAST[0] < 1.5:   # 盘口 1 秒轮询，写盘节流
            return len(rows)
        obj = {"updated": time.strftime("%Y-%m-%d %H:%M:%S"),
               "updated_ts": now, "rows": rows}
        try:
            os.makedirs(os.path.dirname(QUOTE_HUB_PATH), exist_ok=True)
            tmp = QUOTE_HUB_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False)
            os.replace(tmp, QUOTE_HUB_PATH)
            _QUOTE_HUB_LAST[0] = now
        except Exception:
            return 0
    return len(rows)


def _hub_symbols_from_state(st):
    """持仓优先取具体月份合约（positions.symbol 常是抽象品种根代码）。"""
    out = []
    for p in (st.get("positions") or []):
        c = str(p.get("contract") or "").strip().upper()
        s = str(p.get("symbol") or "").strip().upper()
        k = c or s
        if k and k not in out:
            out.append(k)
    return out


def capital_state(cfg):
    """本金与收益率的唯一口径来源：engine.capital_summary()。

    历史 bug（v2.20.8 修）：状态栏直接读 cfg["initial_capital"]，
    入金后仍显示初始 28,000，而命令行 `ni.py cash` 早就用
    「初始入金 + 净出入金」作本金基准与收益率分母 —— 两套算法。

    ⚠ 不要在这里重写流水求和：双口径正是历次假警报的根因。
    engine 不可用时按同口径直读，绝不回退成「只认初始本金」。
    """
    try:
        import engine as E
        s = E.capital_summary()
        return {
            "base": round(float(s["base"]), 2),
            "initial_capital": round(float(s["initial_capital"]), 2),
            "net_flow": round(float(s["net_flow"]), 2),
            "n_flows": len(s.get("flows") or []),
            "realized": round(float(s["realized_pnl"]), 2),
            "capital_mode": "engine",
        }
    except Exception:
        ic = float(cfg.get("initial_capital") or cfg.get("equity_base") or 0)
        flows = cfg.get("cash_flows") or []
        net = 0.0
        for f in flows:
            if not isinstance(f, dict):
                continue
            amt = float(f.get("amount", 0) or 0)
            net += -amt if f.get("action") == "withdraw" else amt
        net = round(net, 2)
        return {
            "base": round(ic + net, 2),
            "initial_capital": ic,
            "net_flow": net,
            "n_flows": len(flows),
            "realized": None,
            "capital_mode": "fallback",
        }



# ---------------------------------------------------------------- 合约候选
# v2.21.1：界面所有「输入合约」的地方都不再写死具体月份合约。
# 候选从本地账本 / 活跃合约表 / 行情库动态聚合，纯只读、不写盘、不联网。
#
# ⚠ 这是 UI 候选列表，不参与任何交易、盈亏、收益计算 —— 不引入第二套口径
#   （v2.20.8 本金、v2.20.4 取价两次事故都源于「同一件事两套算法」）。
# ⚠ 源码里不允许出现任何具体合约字面量：默认值跟着用户自己的数据走，
#   换月、换品种后不用改代码。
_CONTRACT_RE = re.compile(r"^([A-Z]{1,3})(\d{3,4})$")
_MAIN_RE = re.compile(r"^([A-Z]{1,3})0$")
_ROOT_RE = re.compile(r"^[A-Z]{1,3}$")


def _sym_clean(v):
    return str(v or "").strip().upper()


def _sym_root(code):
    m = _CONTRACT_RE.match(code) or _MAIN_RE.match(code)
    return m.group(1) if m else (code if _ROOT_RE.match(code) else "")


def symbols_payload():
    """动态合约候选：最近成交 > 活跃合约表 > 本地主连 > 品种根代码。

    返回 contracts（具体月份合约）/ mains（主连）/ roots（品种根）/
    recent（最近使用）/ default / default_root / example。
    任何数据源缺失都降级为空，绝不抛异常、绝不用写死的合约兜底。
    """
    D = os.path.join(ROOT, "data")
    trades = _read_json(os.path.join(D, "trades.json"), []) or []
    positions = _read_json(os.path.join(D, "positions.json"), []) or []
    fills = _read_json(os.path.join(D, "fills.json"), {}) or {}
    ctable = _read_json(os.path.join(D, "contracts.json"), {}) or {}
    inst = _read_json(os.path.join(D, "instruments.json"), {}) or {}
    if not inst:
        inst = _read_json(os.path.join(ROOT, "instruments.json"), {}) or {}
    prefs = _read_json(os.path.join(D, "ui_prefs.json"), {}) or {}

    concrete, mains, roots, timed = [], [], [], []

    def add(code, t=""):
        c = _sym_clean(code)
        if not c:
            return
        r = _sym_root(c)
        if r and r not in roots:
            roots.append(r)
        if _CONTRACT_RE.match(c):
            if c not in concrete:
                concrete.append(c)
            if t:
                timed.append((str(t), c))
        elif _MAIN_RE.match(c):
            if c not in mains:
                mains.append(c)

    # ① 账本：具体合约 + 时间（决定「最近使用」排序）
    if isinstance(trades, list):
        for t in trades:
            if isinstance(t, dict):
                add(t.get("contract"),
                    t.get("time") or t.get("opened_at") or t.get("date") or "")
                add(t.get("symbol"))
    if isinstance(positions, list):
        for q in positions:
            if isinstance(q, dict):
                add(q.get("contract"),
                    q.get("opened_at") or q.get("time") or "")
                add(q.get("symbol"))
    # 成交流水台账：fillbook 用 {"fills": [...]}，也兼容 list / rows / list 键
    fl = fills
    if isinstance(fl, dict):
        fl = fl.get("fills") or fl.get("rows") or fl.get("list") or []
    if isinstance(fl, list):
        for f in fl:
            if isinstance(f, dict):
                ts = (str(f.get("date") or "") + " "
                      + str(f.get("time") or "")).strip()
                add(f.get("contract") or f.get("symbol"), ts)

    # ② 活跃合约表（表内顺序通常已是活跃度顺序）
    if isinstance(ctable, dict):
        for root, v in ctable.items():
            add(root)
            cs = v.get("contracts") if isinstance(v, dict) else (
                v if isinstance(v, list) else [])
            for c in (cs or []):
                add(c.get("code") if isinstance(c, dict) else c)

    # ③ 本地行情库 → 主连代码（排除分钟线与长周期派生文件）
    hd = os.path.join(D, "history")
    try:
        for fn in sorted(os.listdir(hd)):
            if not fn.endswith(".csv"):
                continue
            stem = fn[:-4]
            if re.search(r"_m\d+$|_1[WMY]$", stem):
                continue
            add(stem)
    except Exception:
        pass

    # ④ 品种根代码：合约表 / 保证金表 / 品种库 / 已存默认
    if isinstance(inst, dict):
        for it in (inst.get("instruments") or []):
            if isinstance(it, dict):
                add(it.get("code"))
    try:
        import universe as U
        for k in (U.ALL or {}):
            add(k)
    except Exception:
        pass
    add(prefs.get("tech_symbol") if isinstance(prefs, dict) else None)

    recent = []
    for _t, c in sorted(timed, key=lambda x: x[0], reverse=True):
        if c not in recent:
            recent.append(c)
    contracts = []
    for c in recent + concrete:
        if c not in contracts:
            contracts.append(c)
    example = (contracts[0] if contracts else
               (mains[0] if mains else (roots[0] if roots else "")))
    default_root = _sym_clean(prefs.get("tech_symbol")
                              if isinstance(prefs, dict) else None)
    if default_root not in roots:
        default_root = (_sym_root(contracts[0]) if contracts else
                        (roots[0] if roots else ""))
    pinned = load_symfav()
    return {
        "ok": True,
        "pinned": pinned,
        "pinned_max": SYMFAV_MAX,
        "contracts": contracts[:60],
        "mains": mains[:80],
        "roots": roots[:80],
        "recent": recent[:12],
        "default": contracts[0] if contracts else "",
        "default_root": default_root,
        "example": example,
        "ts": time.strftime("%H:%M:%S"),
    }


# ---------------------------------------------------------------- 常用合约（v2.22.0）
# 与 /api/fav（常用命令）分开存：一个是命令，一个是合约代码。
# 文件 data/ui_sym_fav.json，服务端唯一事实来源 → 手机 / 电脑多设备同步。
# ⚠ 只做「钉住哪些合约」的偏好，不参与任何交易计算，不写交易数据。
SYMFAV_PATH = os.path.join(ROOT, "data", "ui_sym_fav.json")
SYMFAV_MAX = 12
_SYMFAV_RE = re.compile(r"^[A-Z0-9,]{1,60}$")


def _sym_clean(v):
    """合约输入归一：去空格、中文逗号换英文、大写、去空段。"""
    t = str(v or "").strip().upper().replace("，", ",")
    t = re.sub(r"\s+", "", t)
    parts = [x for x in t.split(",") if x]
    return ",".join(parts)


def load_symfav():
    """读钉住的合约；文件缺失 / 损坏 / 非法一律返回 []，绝不抛异常。"""
    raw = _read_json(SYMFAV_PATH, None)
    if not isinstance(raw, dict):
        return []
    lst = raw.get("list")
    if not isinstance(lst, list):
        return []
    out, seen = [], set()
    for c in lst:
        v = _sym_clean(c)
        if v and _SYMFAV_RE.match(v) and v not in seen:
            seen.add(v)
            out.append(v)
        if len(out) >= SYMFAV_MAX:
            break
    return out


def save_symfav(lst):
    """原子写（tmp + replace），返回实际写入的列表；非法输入返回空列表。"""
    out, seen = [], set()
    for c in (lst or []):
        v = _sym_clean(c)
        if v and _SYMFAV_RE.match(v) and v not in seen:
            seen.add(v)
            out.append(v)
        if len(out) >= SYMFAV_MAX:
            break
    try:
        d = os.path.dirname(SYMFAV_PATH)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        tmp = SYMFAV_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"list": out,
                       "updated": time.strftime("%Y-%m-%d %H:%M:%S")},
                      f, ensure_ascii=False, indent=2)
        os.replace(tmp, SYMFAV_PATH)
    except Exception:
        return load_symfav()
    return out


def symfav_change(add=None, delete=None, reset=False, whole=None):
    """增删改的统一入口，返回新列表（永远是服务端读回的值）。"""
    if reset:
        return save_symfav([])
    if whole is not None:
        return save_symfav(whole if isinstance(whole, list) else [])
    cur = load_symfav()
    a = _sym_clean(add)
    d = _sym_clean(delete)
    if d:
        cur = [x for x in cur if x != d]
    if a and _SYMFAV_RE.match(a):
        cur = [x for x in cur if x != a]
        cur.insert(0, a)
    return save_symfav(cur)


# ---------------------------------------------------------------- 统一确认（v2.22.0）
def check_confirm_payload(cmd, args):
    """一次判定：是否要确认 + 后端【最终】会执行的参数。

    ⚠ 之前前端 FORMS.danger 与后端 needs_confirm 是两套清单，
      用户确认框里看到的是前端组装的参数，后端 with_ui_args 还会再改一次。
      现在前端不再自己判，统一问这里，确认框显示的就是真正要跑的命令。
    """
    cmd = str(cmd or "").strip()
    args = [str(x) for x in (args or [])]
    need = False
    try:
        need = bool(needs_confirm(cmd, args))
    except Exception:
        pass
    final = with_ui_args(cmd, args)
    out = {"ok": True, "need_confirm": need, "cmd": cmd,
           "args": final, "given": args,
           "reason": "该命令会修改本地数据（交易记录 / 持仓 / 配置 / 偏好）"}
    return out


# ---------------------------------------------------------------- 版本号（v2.22.0）
def current_version():
    """界面版本号读 CHANGELOG.md 首个版本块，不再写死在 HTML 里。"""
    try:
        with open(os.path.join(ROOT, "CHANGELOG.md"),
                  "r", encoding="utf-8") as f:
            for line in f:
                m = re.match(r"^##\s*v?(\d+\.\d+\.\d+)", line.strip())
                if m:
                    return m.group(1)
    except Exception:
        pass
    return ""


# ══════════════════════════════════════════════════════════════════════════════
# v2.23.0 新增能力（12 项候选的服务端部分）
#   ① /api/bootstrap 首屏合并   ② /api/presets 表单预设   ③ 档案 /api/profiles
#   ④ 多周期 K /api/bars       ⑤ /api/version 自动版本化  ⑥ /api/stream SSE
#   ⑦ PWA 静态资源             ⑧ 图表周期数据
# 所有偏好文件一律放 data/、原子写、只读接口不碰账本（调用前后 sha 不变已断言）。
# ══════════════════════════════════════════════════════════════════════════════
import csv as _csv

PRESETS_PATH = os.path.join(ROOT, "data", "ui_presets.json")
PROFILES_PATH = os.path.join(ROOT, "data", "ui_profiles.json")
CONFIG_PATH = os.path.join(ROOT, "data", "config.json")
PRESET_MAX = 24
PROFILE_MAX = 12
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
_SAFE_SYM = re.compile(r"^[A-Z0-9]{1,12}$")
# 档案切换只允许写回这些配置键，避免把任意内容塞进账本配置
CONFIG_KEYS = ("equity", "fee_rate", "circuit", "equity_base",
               "auto_cache", "initial_capital", "risk_per_trade",
               "max_pos", "daily_loss_limit")

BAR_TF_FILE = {
    "daily": "%s.csv",
    "W": "%s_1W.csv", "M": "%s_1M.csv", "Y": "%s_1Y.csv",
    "5": "%s_m5.csv", "15": "%s_m15.csv",
    "30": "%s_m30.csv", "60": "%s_m60.csv",
}


def _atomic_json(path, obj):
    """原子写 JSON（tmp + os.replace），失败返回 False，绝不半写。"""
    try:
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def _pref_list(path, key="list"):
    raw = _read_json(path, None)
    if not isinstance(raw, dict):
        return []
    v = raw.get(key)
    return v if isinstance(v, list) else []


def _asset_tag():
    """静态资源版本：index.html 内容 sha 前 12 位 + CHANGELOG 版本号。"""
    try:
        with open(os.path.join(STATIC, "index.html"), "rb") as f:
            h = hashlib.sha1(f.read()).hexdigest()[:12]
    except Exception:
        h = "dev"
    return "%s-%s" % (current_version() or "0", h)


def version_payload():
    return {"ok": True, "version": current_version(),
            "asset": _asset_tag(), "ts": time.strftime("%H:%M:%S")}


# ---------------------------------------------------------------- ② 表单预设
def presets_payload():
    out = []
    for p in _pref_list(PRESETS_PATH):
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "")
        cmd = str(p.get("cmd") or "")
        if not _SAFE_ID.match(pid) or not cmd:
            continue
        f = p.get("fields")
        out.append({"id": pid, "name": str(p.get("name") or pid)[:32],
                    "cmd": cmd[:48],
                    "fields": f if isinstance(f, dict) else {},
                    "updated": str(p.get("updated") or "")[:24]})
        if len(out) >= PRESET_MAX:
            break
    return {"ok": True, "list": out, "max": PRESET_MAX}


def presets_change(body):
    cur = presets_payload()["list"]
    act = body or {}
    if act.get("reset"):
        _atomic_json(PRESETS_PATH,
                     {"list": [], "updated": time.strftime("%Y-%m-%d %H:%M:%S")})
        return presets_payload()
    if isinstance(act.get("list"), list):
        new = []
        for p in act["list"][:PRESET_MAX]:
            if not isinstance(p, dict):
                continue
            pid = str(p.get("id") or "")
            if not _SAFE_ID.match(pid):
                continue
            new.append({"id": pid,
                        "name": str(p.get("name") or pid)[:32],
                        "cmd": str(p.get("cmd") or "")[:48],
                        "fields": p.get("fields")
                        if isinstance(p.get("fields"), dict) else {},
                        "updated": time.strftime("%Y-%m-%d %H:%M:%S")})
        _atomic_json(PRESETS_PATH, {"list": new,
                                    "updated": time.strftime("%Y-%m-%d %H:%M:%S")})
        return presets_payload()
    did = str(act.get("del") or "")
    if did:
        cur = [p for p in cur if p["id"] != did]
    add = act.get("add")
    if isinstance(add, dict):
        pid = str(add.get("id") or ("p" + str(int(time.time() * 1000))))
        if not _SAFE_ID.match(pid) or pid in [x["id"] for x in cur]:
            pid = "p" + str(int(time.time() * 1000))
        fields = add.get("fields")
        fields = fields if isinstance(fields, dict) else {}
        # 字段值限量，避免把整屏文本塞进偏好文件
        clean = {}
        for k, v in list(fields.items())[:40]:
            if isinstance(k, str) and len(k) <= 40:
                clean[k] = str(v)[:200]
        cur = [p for p in cur if p["id"] != pid]
        cur.insert(0, {"id": pid,
                       "name": str(add.get("name") or "未命名")[:32],
                       "cmd": str(add.get("cmd") or "")[:48],
                       "fields": clean,
                       "updated": time.strftime("%Y-%m-%d %H:%M:%S")})
    cur = cur[:PRESET_MAX]
    _atomic_json(PRESETS_PATH, {"list": cur,
                                "updated": time.strftime("%Y-%m-%d %H:%M:%S")})
    return presets_payload()


# ---------------------------------------------------------------- ③ 多账户 / 策略档案
def _config_snapshot():
    cfg = _read_json(CONFIG_PATH, {}) or {}
    return {k: cfg[k] for k in CONFIG_KEYS
            if isinstance(cfg, dict) and k in cfg}


def profiles_payload():
    raw = _read_json(PROFILES_PATH, None) or {}
    active = str(raw.get("active") or "") if isinstance(raw, dict) else ""
    out = []
    for p in _pref_list(PROFILES_PATH):
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "")
        if not _SAFE_ID.match(pid):
            continue
        cfg = p.get("config") if isinstance(p.get("config"), dict) else {}
        out.append({"id": pid, "name": str(p.get("name") or pid)[:32],
                    "kind": str(p.get("kind") or "account")[:16],
                    "note": str(p.get("note") or "")[:80],
                    "config": {k: cfg[k] for k in CONFIG_KEYS if k in cfg},
                    "updated": str(p.get("updated") or "")[:24]})
        if len(out) >= PROFILE_MAX:
            break
    return {"ok": True, "list": out, "active": active,
            "max": PROFILE_MAX, "current": _config_snapshot(),
            "config_keys": list(CONFIG_KEYS)}


def profiles_change(body):
    """activate 会写回 config.json —— 先备份、再原子写，白名单键。"""
    act = body or {}
    cur = profiles_payload()["list"]
    raw = _read_json(PROFILES_PATH, None) or {}
    active = str(raw.get("active") or "") if isinstance(raw, dict) else ""
    if act.get("reset"):
        _atomic_json(PROFILES_PATH, {"active": "", "list": []})
        return profiles_payload()
    did = str(act.get("del") or "")
    if did:
        cur = [p for p in cur if p["id"] != did]
        if active == did:
            active = ""
    add = act.get("add")
    if isinstance(add, dict):
        pid = str(add.get("id") or ("f" + str(int(time.time() * 1000))))
        if not _SAFE_ID.match(pid) or pid in [x["id"] for x in cur]:
            pid = "f" + str(int(time.time() * 1000))
        cfg = add.get("config")
        cfg = cfg if isinstance(cfg, dict) else _config_snapshot()
        cur.insert(0, {"id": pid,
                       "name": str(add.get("name") or "新档案")[:32],
                       "kind": str(add.get("kind") or "account")[:16],
                       "note": str(add.get("note") or "")[:80],
                       "config": {k: cfg[k] for k in CONFIG_KEYS if k in cfg},
                       "updated": time.strftime("%Y-%m-%d %H:%M:%S")})
    aid = str(act.get("activate") or "")
    switched = False
    if aid:
        hit = [p for p in cur if p["id"] == aid]
        if hit:
            # ① 备份当前配置（带时间戳，不覆盖历史备份）
            try:
                old = _read_json(CONFIG_PATH, {}) or {}
                bak = os.path.join(ROOT, "data",
                                   "config.json.bak_profile_"
                                   + time.strftime("%Y%m%d_%H%M%S"))
                _atomic_json(bak, old)
            except Exception:
                return {"ok": False, "error": "备份当前配置失败，已取消切换"}
            # ② 只把白名单键写回，保留 config.json 里其它键
            now = _read_json(CONFIG_PATH, {}) or {}
            if not isinstance(now, dict):
                now = {}
            for k in CONFIG_KEYS:
                if k in hit[0]["config"]:
                    now[k] = hit[0]["config"][k]
            if not _atomic_json(CONFIG_PATH, now):
                return {"ok": False, "error": "写入配置失败"}
            active = aid
            switched = True
    cur = cur[:PROFILE_MAX]
    _atomic_json(PROFILES_PATH, {"active": active, "list": cur})
    r = profiles_payload()
    r["switched"] = switched
    return r


# ---------------------------------------------------------------- ④/⑧ 多周期 K 线
def bars_payload(symbol, tf, limit):
    """只读本地 CSV；图表周期切换 / 手势缩放的数据源。

    ⚠ 路径从白名单映射生成，symbol 必须 ^[A-Z0-9]{1,12}$，杜绝目录穿越。
    """
    symbol = str(symbol or "").strip().upper()
    tf = str(tf or "daily")
    if not _SAFE_SYM.match(symbol):
        symbol = ""
    if tf not in BAR_TF_FILE:
        tf = "daily"
    try:
        limit = max(20, min(1200, int(limit)))
    except Exception:
        limit = 240
    if not symbol:
        return {"ok": False, "error": "合约代码为空", "rows": [], "tf": tf}
    fn = BAR_TF_FILE[tf] % symbol
    fp = os.path.join(ROOT, "data", "history", fn)
    if not os.path.isfile(fp):
        return {"ok": False, "error": "没有该周期数据：%s" % fn,
                "rows": [], "tf": tf, "symbol": symbol}
    rows = []
    try:
        with open(fp, "r", encoding="utf-8-sig", newline="") as f:
            for r in _csv.DictReader(f):
                def num(k):
                    try:
                        return float(r.get(k) or 0)
                    except Exception:
                        return 0.0
                rows.append({"date": str(r.get("date") or "")[:24],
                             "open": num("open"), "high": num("high"),
                             "low": num("low"), "close": num("close"),
                             "settle": num("settle"),
                             "volume": num("volume")})
    except Exception as e:
        return {"ok": False, "error": str(e)[:120], "rows": [], "tf": tf}
    rows = rows[-limit:]
    return {"ok": True, "symbol": symbol, "tf": tf, "n": len(rows),
            "file": fn, "rows": rows,
            "source": "本地日线聚合" if tf in ("W", "M", "Y") else "本地行情库"}


# ---------------------------------------------------------------- ① 首屏合并
def bootstrap_payload():
    """一次返回首屏所需的全部只读数据，替代 5 个串行请求。

    ⚠ 任一块失败都降级为空，绝不让单个偏好文件拖垮首屏。
    """
    def safe(fn, default):
        try:
            return fn()
        except Exception:
            return default
    prefs = {}
    try:
        prefs = _read_json(os.path.join(ROOT, "data", "ui_prefs.json"), {}) or {}
    except Exception:
        pass
    return {
        "ok": True,
        "version": safe(current_version, ""),
        "asset": safe(_asset_tag, "dev"),
        "commands": list(ALL_CMDS), "groups": [list(g) for g in GROUPS],
        "zh": dict(CMD_ZH), "write": sorted(WRITE_CMDS),
        "fav": safe(load_fav, list(DEFAULT_FAV)),
        "fav_default": list(DEFAULT_FAV),
        "prefs": prefs,
        "symfav": safe(load_symfav, []),
        "symbols": safe(symbols_payload, {"ok": False, "contracts": [],
                                          "mains": [], "roots": [],
                                          "recent": [], "pinned": [],
                                          "default": "", "default_root": "",
                                          "example": ""}),
        "state": safe(get_state, {}),
        "presets": safe(presets_payload, {"ok": True, "list": [], "max": PRESET_MAX}),
        "profiles": safe(profiles_payload, {"ok": True, "list": [],
                                            "active": "", "current": {}}),
        "ts": time.strftime("%H:%M:%S"),
    }


# ---------------------------------------------------------------- ⑥ SSE 推送
def _sse(self, syms):
    """Server-Sent Events：state(5s) / depth(1s) / version(30s) / 心跳。

    前端 EventSource 成功时停掉 30s 状态轮询与 1s 盘口轮询；
    断线或浏览器不支持时自动回退到原轮询 —— 渐进增强，不破坏旧路径。
    HTTP/1.0 无 Content-Length 的流：不主动返回即持续，断开时捕获异常退出。
    """
    self.send_response(200)
    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
    self.send_header("Cache-Control", "no-cache, no-store")
    self.send_header("Connection", "keep-alive")
    self.send_header("X-Accel-Buffering", "no")
    self.end_headers()

    def emit(ev, obj):
        self.wfile.write(("event: %s\ndata: %s\n\n"
                          % (ev, json.dumps(obj, ensure_ascii=False)))
                         .encode("utf-8"))
        self.wfile.flush()

    try:
        emit("hello", version_payload())
        t_state = t_depth = t_ver = t_hb = 0.0
        while True:
            now = time.time()
            if syms and now - t_depth >= 1.0:
                t_depth = now
                try:
                    import depthview as _DV
                    d = {"ok": True, "rows": _DV.snapshot(syms, wait=0),
                         "status": _DV.status()}
                except Exception as e:
                    d = {"ok": False, "err": str(e)[:120],
                         "rows": [], "status": {}}
                emit("depth", d)
            if now - t_state >= 5.0:
                t_state = now
                try:
                    emit("state", get_state())
                except Exception:
                    pass
            if now - t_ver >= 30.0:
                t_ver = now
                emit("version", version_payload())
            if now - t_hb >= 15.0:
                t_hb = now
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
            time.sleep(0.4)
    except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
        pass
    finally:
        self.close_connection = True


def get_state():
    """结构化账户状态，供首页卡片渲染"""
    cfg = _read_json(os.path.join(ROOT, "data", "config.json"), {}) or {}
    trades = _read_json(os.path.join(ROOT, "data", "trades.json"), []) or []
    positions = _read_json(os.path.join(ROOT, "data", "positions.json"), []) or []

    equity = cfg.get("equity", 0) or 0
    cap = capital_state(cfg)
    base = cap["base"]
    realized = cap["realized"]
    if realized is None:
        realized = sum((t.get("pnl") or t.get("net") or 0) for t in trades)
    wins = [t for t in trades if (t.get("pnl") or t.get("net") or 0) > 0]
    rate = (realized / base * 100) if base else 0

    return {
        "equity": equity,
        "base": base,
        "initial_capital": cap["initial_capital"],
        "net_flow": cap["net_flow"],
        "n_flows": cap["n_flows"],
        "capital_mode": cap["capital_mode"],
        "realized": realized,
        "return_pct": round(rate, 2),
        "n_trades": len(trades),
        "n_wins": len(wins),
        "win_rate": round(len(wins) / len(trades) * 100, 1) if trades else 0,
        "n_positions": len(positions),
        "positions": positions,
        "updated": time.strftime("%H:%M:%S"),
    }


# ---------------------------------------------------------------- 状态卡明细
# v2.20.9：状态栏改成可点击，点开显示这张卡的构成明细。
# ⚠ 口径唯一来源仍是 engine.capital_summary() / get_state()，这里只做「摊开」，
#   不重算任何指标 —— 重算就会回到「同一套系统两套算法」的老问题
#   （v2.20.8 本金、v2.20.4 取价都栽在这上面）。
# 只读、不写盘、不联网；逐笔/持仓/流水直接读 data/ 下的原始文件。
CARD_KEYS = ("equity", "base", "flow", "realized", "roi",
             "stats", "positions", "updated")


def _cnum(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _cs(v, sign=False):
    """金额字符串：千分位 + 可选正号。负号自带。"""
    try:
        n = round(float(v or 0), 2)
    except (TypeError, ValueError):
        n = 0.0
    t = ("%0.2f" % abs(n)).rstrip("0").rstrip(".")
    if not t:
        t = "0"
    a, _, b = t.partition(".")
    out = ""
    while len(a) > 3:
        out = "," + a[-3:] + out
        a = a[:-3]
    t = a + out + ("." + b if b else "")
    return ("+" if sign and n > 0 else ("-" if n < 0 else "")) + t


def _row(k, v, tone="", hint="", total=False):
    d = {"k": str(k), "v": str(v)}
    if tone:
        d["tone"] = tone
    if hint:
        d["hint"] = str(hint)
    if total:
        d["total"] = True
    return d


def cards_payload():
    """一次返回全部状态卡的明细；前端按 key 取用，切换卡片不再请求。"""
    st = get_state()
    cfg = _read_json(os.path.join(ROOT, "data", "config.json"), {}) or {}
    trades = _read_json(os.path.join(ROOT, "data", "trades.json"), []) or []
    positions = _read_json(os.path.join(ROOT, "data", "positions.json"), []) or []
    if not isinstance(trades, list):
        trades = []
    if not isinstance(positions, list):
        positions = []

    base = _cnum(st.get("base"))
    ic = _cnum(st.get("initial_capital"))
    net = _cnum(st.get("net_flow"))
    realized = _cnum(st.get("realized"))
    equity = _cnum(st.get("equity"))
    gap = round(equity - base - realized, 2)
    ret = _cnum(st.get("return_pct"))
    old_ret = round(realized / ic * 100, 2) if ic else 0.0

    # --- 流水：优先 engine（与本金口径同源），失败则从 config 直读
    flows = []
    try:
        import engine as _E
        _s = _E.capital_summary()
        flows = _s.get("flows") or []
    except Exception:
        flows = cfg.get("cash_flows") or []
    if not isinstance(flows, list):
        flows = []

    pnls = [_cnum(t.get("pnl", t.get("net", 0))) for t in trades
            if isinstance(t, dict)]
    wins = [x for x in pnls if x > 0]
    loss = [x for x in pnls if x < 0]
    gross_w, gross_l = sum(wins), sum(loss)
    avg_w = (gross_w / len(wins)) if wins else 0.0
    avg_l = (abs(gross_l) / len(loss)) if loss else 0.0
    plr = (avg_w / avg_l) if avg_l else 0.0
    be = (100.0 / (1.0 + plr)) if plr else 0.0
    fee = sum(_cnum(t.get("fee")) for t in trades if isinstance(t, dict))
    mx = max(pnls) if pnls else 0.0
    ex_max = round(sum(pnls) - mx, 2)

    cards = {}

    # ① 账户权益 ----------------------------------------------------------
    cards["equity"] = {
        "title": "账户权益", "value": _cs(equity), "sub": "静态账本口径",
        "formula": [_row("投入本金", _cs(base)),
                    _row("累计已实现盈亏", _cs(realized, True),
                         "up" if realized > 0 else ("dn" if realized < 0 else "")),
                    _row("对账缺口", _cs(gap, True),
                         "warn" if abs(gap) > 0.01 else "dim"),
                    _row("账户权益", _cs(equity), "", "", True)],
        "rows": [_row("数据时间", st.get("updated") or "—"),
                 _row("有持仓时", "再加浮动盈亏，进入实时模式")],
        "note": "对账缺口是未记账项（手续费 / 流水缺失），不要用改本金去凑。"
                "实时模式下的账户权益 = 账本权益 + 浮动盈亏，两者差的就是浮动。",
        "cmd": "status",
    }

    # ② 投入本金 ----------------------------------------------------------
    cards["base"] = {
        "title": "投入本金", "value": _cs(base),
        "sub": ("动态（含 " + str(st.get("n_flows") or 0) + " 笔出入金）")
               if net else "初始入金",
        "formula": [_row("初始入金", _cs(ic)),
                    _row("净出入金", _cs(net, True),
                         "up" if net > 0 else ("dn" if net < 0 else "")),
                    _row("投入本金", _cs(base), "", "", True)],
        "rows": [_row("口径来源", "engine.capital_summary()"
                      if st.get("capital_mode") == "engine" else "同口径降级直读"),
                 _row("收益率分母", _cs(base))],
        "note": "入金是资金注入、不是利润。分母不跟着涨会把收益率算虚高；"
                "新增出入金后本卡与收益率会自动更新，无需重启服务。",
        "cmd": "cash",
    }

    # ③ 净出入金 ----------------------------------------------------------
    fr = []
    for f in flows:
        if not isinstance(f, dict):
            continue
        amt = _cnum(f.get("amount"))
        act = str(f.get("action") or "deposit")
        out = (act == "withdraw")
        fr.append(_row(str(f.get("date") or "—") + "  " + ("出金" if out else "入金"),
                       _cs(-amt if out else amt, True),
                       "dn" if out else "up",
                       str(f.get("note") or "")))
    if not fr:
        fr = [{"note": "暂无出入金记录。用 ni.py cash 记一笔后，这里会逐笔列出。"}]
    else:
        fr.append(_row("净额（" + str(len(fr)) + " 笔）", _cs(net, True),
                       "up" if net > 0 else "dn", "", True))
    cards["flow"] = {
        "title": "净出入金", "value": _cs(net, True),
        "sub": str(st.get("n_flows") or 0) + " 笔",
        "formula": [], "rows": fr,
        "note": "出金记负、入金记正，与 engine.net_cash_flow() 同口径。"
                "净额只影响投入本金，不计入累计盈亏。",
        "cmd": "cash",
    }

    # ④ 累计盈亏 ----------------------------------------------------------
    by_side = {}
    for t in trades:
        if not isinstance(t, dict):
            continue
        k = str(t.get("side") or "—")
        a = by_side.setdefault(k, [0, 0.0])
        a[0] += 1
        a[1] += _cnum(t.get("pnl", t.get("net", 0)))
    rr = [_row("盈利笔数 / 亏损笔数", "%d / %d" % (len(wins), len(loss))),
          _row("总盈利", _cs(gross_w, True), "up"),
          _row("总亏损", _cs(gross_l, True), "dn"),
          _row("累计手续费", _cs(fee)),
          _row("最大单笔", _cs(mx, True), "up" if mx > 0 else "dn"),
          _row("剔除最大单笔后", _cs(ex_max, True)),
          _row("平均盈利 / 平均亏损", _cs(avg_w) + " / " + _cs(avg_l)),
          _row("盈亏比 / 平衡胜率", ("%.2f" % plr) + " / " + ("%.1f%%" % be))]
    if by_side:
        rr.append({"h": "按方向"})
        for k in sorted(by_side):
            n, v = by_side[k]
            rr.append(_row(("多头" if k == "long" else "空头" if k == "short" else k)
                           + "  " + str(n) + " 笔", _cs(v, True),
                           "up" if v > 0 else ("dn" if v < 0 else "")))
    cards["realized"] = {
        "title": "累计盈亏", "value": _cs(realized, True),
        "sub": "已实现（不含浮动）",
        "formula": [_row("总盈利", _cs(gross_w, True), "up"),
                    _row("总亏损", _cs(gross_l, True), "dn"),
                    _row("累计盈亏", _cs(realized, True),
                         "up" if realized > 0 else "dn", "", True)],
        "rows": rr,
        "note": "手续费已逐笔计入 pnl；若流水里有未记账费用，会留在「账户权益」"
                "的对账缺口里，不会混进本卡。样本小的时候盈亏比不要当定论。",
        "cmd": "review",
    }

    # ⑤ 收益率 ------------------------------------------------------------
    cards["roi"] = {
        "title": "收益率", "value": ("+" if ret > 0 else "") + ("%.2f" % ret) + "%",
        "sub": "分母 = 投入本金",
        "formula": [_row("分子 · 累计已实现盈亏", _cs(realized, True),
                         "up" if realized > 0 else "dn"),
                    _row("分母 · 投入本金", _cs(base)),
                    _row("收益率", ("+" if ret > 0 else "") + ("%.2f" % ret) + "%",
                         "up" if ret > 0 else ("dn" if ret < 0 else ""), "", True)],
        "rows": [_row("另一口径 · ÷ 初始入金 " + _cs(ic),
                      ("+" if old_ret > 0 else "") + ("%.2f" % old_ret) + "%", "dim",
                      "仅作对比：分母不随入金更新，会把收益率算虚高"),
                 _row("含浮动", "实时模式下分子 = 已实现 + 浮动盈亏")],
        "note": "本卡为静态账本口径，不含浮动盈亏。有持仓时顶栏收益率会随行情跳动，"
                "两个数字差的就是浮动部分。",
        "cmd": "cash",
    }

    # ⑥ 交易/胜率 ---------------------------------------------------------
    wr_ = _cnum(st.get("win_rate"))
    lim = cfg.get("max_trades_per_month") or cfg.get("monthly_limit")
    sr = [_row("总笔数", str(len(trades)) + " 笔"),
          _row("胜 / 负", "%d / %d" % (len(wins), len(loss))),
          _row("胜率", "%.1f%%" % wr_),
          _row("盈亏平衡胜率", "%.1f%%" % be, "dim",
               "= 1 ÷ (1 + 盈亏比)，不亏所需的最低胜率"),
          _row("安全垫", "%+.1f pp" % (wr_ - be),
               "up" if (wr_ - be) > 5 else "warn"),
          _row("违规笔数", str(sum(1 for t in trades
                                   if isinstance(t, dict) and t.get("violation"))))]
    if lim:
        cur_m = time.strftime("%Y-%m")
        used = sum(1 for t in trades if isinstance(t, dict)
                   and str(t.get("opened_at") or t.get("date") or "")[:7] == cur_m)
        sr.append(_row("本月频率预算", "%d / %s" % (used, str(lim))))
    cards["stats"] = {
        "title": "交易 / 胜率",
        "value": str(st.get("n_trades") or 0) + " · " + ("%.1f" % wr_) + "%",
        "sub": "全部历史",
        "formula": [], "rows": sr,
        "note": "胜率高不等于系统稳健：要看「胜率 − 盈亏平衡胜率」的安全垫。"
                "亏损样本很少时，盈亏比与平均亏损的估计极不稳定。",
        "cmd": "aibrief",
    }

    # ⑦ 持仓 --------------------------------------------------------------
    pr = []
    for p in positions:
        if not isinstance(p, dict):
            continue
        pr.append({"h": str(p.get("symbol") or "—") + "  "
                   + ("多头" if str(p.get("side")) == "long" else "空头")})
        pr.append(_row("手数 / 开仓价", str(p.get("qty") or 1) + " 手 / "
                       + _cs(p.get("entry") or p.get("open") or 0)))
        pr.append(_row("止损（绝对价位）", _cs(p.get("stop")) if p.get("stop") is not None
                       else "—（开仓时未设）",
                       "" if p.get("stop") is not None else "warn"))
        pr.append(_row("目标（绝对价位）", _cs(p.get("target")) if p.get("target") is not None
                       else "—（开仓时未设）",
                       "" if p.get("target") is not None else "warn"))
        if p.get("opened_at"):
            pr.append(_row("开仓时间", str(p.get("opened_at"))))
    if not pr:
        pr = [{"note": "当前无持仓。盯盘与到价提醒不会触发。"},
              {"note": "下一笔开仓记得带 --stop：R 倍数、移动止损、止损距离都依赖它。"}]
    cards["positions"] = {
        "title": "持仓", "value": str(len(positions)) + " 笔",
        "sub": "只读账本，不取实时价",
        "formula": [], "rows": pr,
        "note": "本卡只读账本，不联网取价 —— 距止损 / 距目标 / 浮动盈亏需要实时价，"
                "点下方按钮跑 ni.py watch（有持仓时用 --live）查看。",
        "cmd": "watch",
    }

    # ⑧ 更新 --------------------------------------------------------------
    cards["updated"] = {
        "title": "更新", "value": str(st.get("updated") or "—"),
        "sub": "页面刷新时间，不是行情时间",
        "formula": [],
        "rows": [_row("状态栏 /api/state", "每 30 秒重载一次"),
                 _row("实时条 /api/ticker", "每 12 秒轮询（有持仓时生效）"),
                 _row("实时盘口 /api/depth", "约 1 秒，常驻 TqSDK 订阅"),
                 _row("行情源", "v2.20.4 起顶栏与盘口同源"),
                 _row("本次明细生成", time.strftime("%H:%M:%S"))],
        "note": "这个时间只表示页面取到数据的时刻，不代表行情推送时间。"
                "顶栏绿点才是实时价的健康标志；降级会变黄并写明滞后天数。",
        "cmd": "status",
    }

    return {"ok": True, "keys": list(CARD_KEYS),
            "ts": time.strftime("%H:%M:%S"), "cards": cards}


def _is_ymd(s):
    """严格 YYYY-MM-DD，不接受中文提示 / 半截日期"""
    return (len(s) == 10 and s[4:5] == '-' and s[7:8] == '-'
            and s.replace('-', '').isdigit())


def _is_hms(s):
    """HH:MM 或 HH:MM:SS；不接受中文提示 / 半截时间"""
    import re
    return bool(re.match(r'^\d{1,2}:\d{2}(:\d{2})?$', str(s)))


def normalize_args(cmd, args):
    """界面传参兜底：把明显非法的参数值挡在 ni.py 之外。

    历史 bug：表单把占位提示文字写进 value，args 变成
    ['--date', '日期', 'YYYY-MM-DD，留空=今天']，argparse 直接 rc=2，
    且 usage 把整个命令列表刷屏，真正的错误行反而看不见。
    分派范围刻意收窄到 today / fill：其它命令的 --reason / --note /
    --path 允许中文与空格，一刀切过滤会误伤合法参数。
    """
    args = [str(a) for a in (args or [])]
    if cmd not in ('today', 'fill'):
        return args
    out, i = [], 0
    while i < len(args):
        a = args[i]
        nxt = args[i + 1] if i + 1 < len(args) else None
        if a == '--date':
            if nxt is not None and _is_ymd(nxt):
                out += ['--date', nxt]
            i += 2              # 合法则成对写入；非法（提示文字）整对丢弃
            continue
        if a == '--time' and cmd == 'fill':
            if nxt is not None and _is_hms(nxt):
                out += ['--time', nxt]
            i += 2              # 非法/留空 → 不传，由 ni.py 自动取当前时刻
            continue
        if cmd == 'today' and _is_ymd(a):
            out += ['--date', a]; i += 1   # 裸日期自动补 --date
            continue
        if cmd == 'today' and (any(ch in a for ch in '，,：:') or 'YYYY' in a or '留空' in a):
            i += 1              # 提示文字残片一律丢弃
            continue
        out.append(a); i += 1
    return out


def _build_argv_env(cmd, args):
    """拼出子进程 argv 与环境变量。run_cli 与后台任务共用，避免两套实现漂移。

    ⚠ PYTHONUNBUFFERED=1 是流式输出的关键：子进程 stdout 接到管道时默认是
      块缓冲（4~8KB 才 flush），不关掉的话逐行读取会一直等，界面上仍旧是
      长时间没有反应，看起来就像卡死。
    """
    args = normalize_args(cmd, args or [])
    if cmd in TQ_CMDS:
        prog, parts = "tq.py", TQ_CMDS[cmd]
    else:
        prog, parts = "ni.py", cmd.split()
    argv = [PYEXE, os.path.join(ROOT, prog)] + parts + [str(a) for a in args]
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    if prog == "tq.py":
        # 关掉 tqsdk 的逐 bar INFO 日志，否则回测结论被上千行日志冲掉
        env["TQ_QUIET"] = "1"
    return argv, env


# ------------------------------------------------------------ 后台任务
# 长命令（批量更新/回测）放到后台线程跑，界面轮询增量输出，
# 这样执行期间能看到进度，而不是干等一个转圈。
_JOBS = {}
_JOB_LOCK = threading.Lock()
_JOB_SEQ = [0]
_JOB_MAX = 20            # 最多保留多少个已完成任务（防内存无限涨）


def _job_new(cmd, args, timeout):
    with _JOB_LOCK:
        _JOB_SEQ[0] += 1
        jid = str(_JOB_SEQ[0])
        _JOBS[jid] = {"buf": "", "rc": None, "done": False, "err": "",
                      "t0": time.time(), "cmd": cmd, "args": args,
                      "timeout": timeout, "th": None}
    return jid


def _job_set(jid, **kw):
    with _JOB_LOCK:
        j = _JOBS.get(jid)
        if j is not None:
            j.update(kw)


JOB_MAX_BUF = 2000000          # 单任务输出上限，超出后停止记录（防内存被撑爆）


def _job_append(jid, s):
    with _JOB_LOCK:
        j = _JOBS.get(jid)
        if j is None:
            return
        if j.get("trunc"):
            return
        j["buf"] += s
        if len(j["buf"]) > JOB_MAX_BUF:
            j["buf"] += "\n…（输出过长，已停止记录后续内容）\n"
            j["trunc"] = True


def _job_snapshot(jid, since=0):
    with _JOB_LOCK:
        j = _JOBS.get(jid)
        if j is None:
            return None
        buf = j["buf"]
        since = max(0, min(int(since), len(buf)))
        return {"chunk": buf[since:], "next": len(buf), "done": j["done"],
                "rc": j["rc"], "err": j["err"],
                "elapsed": round(time.time() - j["t0"], 1),
                "timeout": j["timeout"]}


def _job_cleanup():
    """只保留最近 _JOB_MAX 个已完成任务，避免长时间运行后内存堆积"""
    with _JOB_LOCK:
        done = [k for k, v in _JOBS.items() if v["done"]]
        if len(done) <= _JOB_MAX:
            return
        for k in sorted(done, key=lambda x: int(x))[:len(done) - _JOB_MAX]:
            _JOBS.pop(k, None)


def _job_run(jid, argv, env, timeout):
    try:
        p = subprocess.Popen(argv, cwd=ROOT, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True,
                             encoding="utf-8", errors="replace", env=env)
        try:
            # 逐行读：配合 PYTHONUNBUFFERED 才能真的边跑边出
            for line in iter(p.stdout.readline, ""):
                _job_append(jid, line)
            p.stdout.close()
            rc = p.wait(timeout=max(1, timeout))
        except subprocess.TimeoutExpired:
            try:
                p.kill()
            except Exception:
                pass
            _job_append(jid, "\n⏱ 执行超时（%ss），已终止。\n"
                        "  品种过多时可分批更新，例如："
                        "history --do update --symbol NI\n" % timeout)
            rc = 124
        except Exception as e:
            rc = p.wait() if p.poll() is None else (p.returncode or 1)
            _job_append(jid, "\n读取输出失败：%s\n" % e)
        _job_set(jid, rc=rc, done=True)
    except Exception as e:
        _job_append(jid, "\n启动失败：%s\n" % e)
        _job_set(jid, rc=1, done=True, err=str(e)[:200])
    finally:
        _job_cleanup()


def job_start(cmd, args, timeout=None):
    """启动后台任务，返回 job id"""
    cmd = ZH2EN.get(cmd, cmd)
    if cmd not in ALL_CMDS:
        return None
    cmd, args = resolve_alias(cmd, args)
    parts0 = (TQ_CMDS.get(cmd) or cmd.split())[0]
    if timeout is None:
        if cmd in NET_CMDS or parts0 in NET_CMDS:
            timeout = NET_TIMEOUT
        elif cmd in SLOW_CMDS or parts0 in SLOW_CMDS:
            timeout = SLOW_TIMEOUT
        else:
            timeout = 120
    argv, env = _build_argv_env(cmd, args)
    jid = _job_new(cmd, args, timeout)
    th = threading.Thread(target=_job_run, args=(jid, argv, env, timeout),
                          daemon=True)
    _job_set(jid, th=th)
    th.start()
    return jid


def run_cli(cmd, args=None, timeout=None):
    """调用 ni.py（或 tq.py）执行一条命令，返回 (rc, stdout, stderr)

    cmd 支持复合形式（如 "pg order"）—— 空格分隔后依次作为 argv。
    tq-* 系列改调 tq.py：天勤的数据接入/回测与 ni.py 是两套入口。
    """
    args = args or []
    cmd = ZH2EN.get(cmd, cmd)          # 支持中文命令名
    if cmd not in ALL_CMDS:
        return 1, "", "未知命令：%s" % cmd
    cmd, args = resolve_alias(cmd, args)
    if cmd in TQ_CMDS:
        prog, parts = "tq.py", TQ_CMDS[cmd]
    else:
        prog, parts = "ni.py", cmd.split()
    if timeout is None:
        if parts[0] in NET_CMDS or cmd in NET_CMDS:
            timeout = NET_TIMEOUT
        elif parts[0] in SLOW_CMDS or cmd in SLOW_CMDS:
            timeout = SLOW_TIMEOUT
        else:
            timeout = 120
    argv, env = _build_argv_env(cmd, args)
    try:
        r = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=timeout, env=env)
        out = r.stdout or ""
        if len(out) > MAX_OUTPUT:
            out = out[:MAX_OUTPUT] + "\n…（输出过长已截断）"
        return r.returncode, out, (r.stderr or "")[-2000:]
    except subprocess.TimeoutExpired:
        return 124, "", "执行超时（%ss）" % timeout
    except Exception as e:
        return 1, "", "执行失败：%s" % e


def needs_confirm(cmd, args):
    """判断该命令是否会改动数据。按参数感知，避免把只读用法也拦下。"""
    args = args or []
    base = cmd.split()[0]              # 复合命令取顶层名（pg order → pg）
    # pg 系列整体视为写操作：order/close 会真实下单，signal/export 会写文件
    if base == "pg":
        return True
    # forecast 的写动作可能写在命令名里（如 "forecast --do backfill"），
    # 也可能由表单传入（args）。两处都要判，否则复合命令会绕过确认。
    if base == "forecast":
        for seq in (cmd.split(), args):
            for i, a in enumerate(seq):
                if a == "--do":
                    v = seq[i + 1] if i + 1 < len(seq) else ""
                    if v and v not in FORECAST_READONLY_DO:
                        return True
    if base in WRITE_CMDS:
        return True
    if any(a in DANGER_ARGS for a in args):
        return True
    if base in ARG_WRITE:
        keys = ARG_WRITE[base]
        for i, a in enumerate(args):
            if a in keys:
                # 取该参数的值；无值（如 --apply 开关）直接判定为写
                val = args[i + 1] if i + 1 < len(args) else ""
                if val.startswith("--") or val == "":
                    return True
                # history --do show / --do atr 属只读
                if base == "history" and val in ("show", "atr", "meta"):
                    continue
                # cache --do status 只读（refresh / add-cal 才写数据）
                if base == "cache" and val in ("status",):
                    continue
                # forecast --do lab/bench/coverage 只生成报告，不改动数据
                if base == "forecast" and val in FORECAST_READONLY_DO:
                    continue
                return True
    return False


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "RiskUI/1.0"

    def log_message(self, fmt, *a):
        pass  # 静音默认访问日志

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        ck = getattr(self, "_new_cookie", None)
        if ck:
            self.send_header("Set-Cookie", ck)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    # ---- 口令校验（仅 --host 0.0.0.0 且未 --no-token 时启用）
    def _cookie_token(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            part = part.strip()
            if part.startswith("ni_token="):
                return part[len("ni_token="):]
        return ""

    def _accept_token(self):
        """校验通过：若是 URL 带口令首次访问，下发 Cookie，后续请求免带"""
        self._new_cookie = ("ni_token=%s; Path=/; Max-Age=2592000; SameSite=Lax"
                            % TOKEN)
        return True

    def _auth(self, q=None):
        """返回 True=放行；False=未通过（调用方负责响应 401）"""
        if not TOKEN:
            return True
        q = q or {}
        got = (q.get("token") or [""])[0]
        if got and got == TOKEN:
            return self._accept_token()
        ck = self._cookie_token()
        if ck and ck == TOKEN:
            return True
        return False

    def _auth_page(self):
        html = (
            "<!doctype html><meta name=viewport content='width=device-width'>"
            "<title>需要口令</title><body style='font-family:sans-serif;padding:24px'>"
            "<h3>需要访问口令</h3>"
            "<p>该界面已监听局域网，为防止他人执行下单等写操作，请输入口令。</p>"
            "<form method=get><input name=token autofocus "
            "style='font-size:16px;padding:8px'><button style='padding:8px'>进入</button></form>"
            "<p style='color:#888'>口令在启动该服务的终端窗口里显示。</p></body>")
        return self._send(401, html, "text/html; charset=utf-8")

    # ---- 路由
    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        q = parse_qs(u.query)

        if p != "/api/ping" and not self._auth(q):
            return self._auth_page()

        if p in ("/", "/ui", "/index.html"):
            return self._serve_index()
        if p.startswith("/static/"):
            name = os.path.basename(p)
            ext = os.path.splitext(name)[1]
            ct = {".css": "text/css; charset=utf-8",
                  ".js": "application/javascript; charset=utf-8",
                  ".html": "text/html; charset=utf-8",
                  ".webmanifest": "application/manifest+json",
                  ".svg": "image/svg+xml",
                  ".png": "image/png",
                  ".json": "application/json; charset=utf-8"}\
                 .get(ext, "application/octet-stream")
            return self._file(os.path.join(STATIC, name), ct)

        if p == "/api/bootstrap":
            return self._json(bootstrap_payload())
        if p == "/api/version":
            return self._json(version_payload())
        if p == "/api/stream":
            syms = []
            for x in (q.get("symbols") or [""])[0].split(","):
                x = x.strip().upper()
                if x and _SAFE_SYM.match(x):
                    syms.append(x)
            return _sse(self, syms[:8])   # 模块级函数，非 Handler 方法
        if p == "/api/presets":
            return self._json(presets_payload())
        if p == "/api/profiles":
            return self._json(profiles_payload())
        if p == "/api/bars":
            return self._json(bars_payload((q.get("symbol") or [""])[0],
                                           (q.get("tf") or ["daily"])[0],
                                           (q.get("limit") or ["240"])[0]))
        if p == "/api/meta":
            _prefs = {}
            try:
                import json as _json
                with open(os.path.join(ROOT, "data", "ui_prefs.json"),
                          "r", encoding="utf-8") as _f:
                    _prefs = _json.load(_f) or {}
            except Exception:
                pass
            return self._json({"commands": ALL_CMDS, "groups": GROUPS,
                               "zh": CMD_ZH, "write": sorted(WRITE_CMDS),
                               "fav": load_fav(), "prefs": _prefs,
                               "version": current_version(),
                               "symfav": load_symfav()})
        if p == "/api/symfav":
            return self._json({"ok": True, "list": load_symfav(),
                               "max": SYMFAV_MAX})
        if p == "/api/check-confirm":
            cmd = ZH2EN.get((q.get("cmd") or [""])[0].strip(),
                            (q.get("cmd") or [""])[0].strip())
            raw = (q.get("args") or [""])[0]
            try:
                args = shlex_split(raw)
            except Exception:
                args = str(raw).split()
            return self._json(check_confirm_payload(cmd, args))
        if p == "/api/symbols":
            # 合约候选：纯只读，供界面输入框生成动态默认值与候选
            try:
                return self._json(symbols_payload())
            except Exception as e:
                return self._json({"ok": False,
                                   "error": str(e)[:200]}, 500)
        if p == "/api/changelog":
            # 更新日志：读项目根目录 CHANGELOG.md，原样返回（前端负责渲染）
            fp = os.path.join(ROOT, "CHANGELOG.md")
            if not os.path.isfile(fp):
                return self._json({"ok": False,
                                   "error": "未找到 CHANGELOG.md（应位于项目根目录）"}, 404)
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    txt = f.read()
            except Exception as e:
                return self._json({"ok": False, "error": str(e)[:120]}, 500)
            return self._json({"ok": True, "text": txt,
                               "mtime": int(os.path.getmtime(fp))})
        if p == "/api/ping":
            return self._json({"pong": "ni-risk", "pid": os.getpid(), "root": ROOT})
        if p == "/api/fav":
            return self._json({"list": load_fav(),
                               "default": list(DEFAULT_FAV)})
        if p == "/api/state":
            return self._json(get_state())
        if p == "/api/cards":
            # 状态栏明细：纯只读，不写盘、不联网、不触发命令
            try:
                return self._json(cards_payload())
            except Exception as e:
                return self._json({"ok": False,
                                   "error": str(e)[:200]}, 500)
        if p == "/api/ticker":
            # 实时价格条：界面自动轮询，与 ni.py ticker 同源
            try:
                import live as _LIVE
                # 先喂行情桥：顶栏/浮盈/账户条与实时盘口卡片用同一份 TqSDK 快照
                try:
                    _st0 = get_state()
                    _syms = _hub_symbols_from_state(_st0)
                    try:
                        import depthview as _DV0
                        for _s in (_DV0.status().get("subscribed") or []):
                            _s = str(_s).strip().upper()
                            if _s and _s not in _syms:
                                _syms.append(_s)
                    except Exception:
                        pass
                    sync_quote_hub(_syms)
                except Exception:
                    pass
                d = _LIVE.ticker_payload()
                # 补账户口径字段，供界面「有持仓时账户条实时刷新」使用。
                # 直接复用 get_state()，避免和 /api/state 出现两套算法。
                try:
                    st = get_state()
                    for k in ("base", "initial_capital", "net_flow",
                              "n_flows", "capital_mode", "realized",
                              "return_pct", "n_trades", "win_rate",
                              "n_positions"):
                        d.setdefault(k, st.get(k))
                    d.setdefault("equity", st.get("equity", 0))
                except Exception:
                    pass
                return self._json(d)
            except Exception as e:
                return self._json({"ok": False, "err": str(e)[:200]})
        if p == "/api/depth":
            # 实时盘口：常驻 TqSDK 订阅，秒级刷新（不重复登录）
            syms = []
            for x in (q.get("symbols") or [""])[0].split(","):
                x = x.strip().upper()
                if x:
                    syms.append(x)
            try:
                wait = float((q.get("wait") or ["0"])[0])
            except Exception:
                wait = 0.0
            try:
                import depthview as _DV
                rows = _DV.snapshot(syms, wait=min(wait, 8.0))
                try:
                    sync_quote_hub(list(syms) +
                                   list(_DV.status().get("subscribed") or []))
                except Exception:
                    pass
                return self._json({"ok": True, "rows": rows,
                                   "status": _DV.status()})
            except Exception as e:
                return self._json({"ok": False, "err": str(e)[:200],
                                   "rows": [], "status": {}})
        if p == "/api/depth/status":
            try:
                import depthview as _DV
                return self._json(_DV.status())
            except Exception as e:
                return self._json({"ok": False, "err": str(e)[:200]})
        if p == "/api/file":
            # 产物查看/下载：命令生成的仪表盘.html、交易日志.xlsx 等。
            # 安全约束见 artifact_check()。
            name = (q.get("name") or [""])[0].strip()
            probe = _truthy((q.get("probe") or [""])[0])
            dl = _truthy((q.get("dl") or [""])[0])
            ok, path, ext, err, code = artifact_check(name)
            if not ok:
                return self._json({"ok": False, "error": err}, code)
            if probe:
                return self._json({"ok": True, "name": name, "ext": ext,
                                   "size": os.path.getsize(path),
                                   "mtime": int(os.path.getmtime(path))})
            try:
                with open(path, "rb") as f:
                    body = f.read()
            except Exception as e:
                return self._json({"ok": False, "error": str(e)[:120]}, 500)
            self.send_response(200)
            self.send_header("Content-Type", FILE_CT[ext])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            fn = quote(name)
            disp = "attachment" if dl else "inline"
            self.send_header("Content-Disposition",
                             "%s; filename*=UTF-8''%s" % (disp, fn))
            ck = getattr(self, "_new_cookie", None)
            if ck:
                self.send_header("Set-Cookie", ck)
            self.end_headers()
            self.wfile.write(body)
            return
        if p == "/api/run":
            cmd = ZH2EN.get((q.get("cmd") or [""])[0].strip(),
                            (q.get("cmd") or [""])[0].strip())
            raw = (q.get("args") or [""])[0]
            args = [x for x in shlex_split(raw)]
            if not cmd:
                return self._json({"error": "缺少 cmd"}, 400)
            if cmd not in ALL_CMDS:
                return self._json({"error": "未知命令：%s" % cmd}, 400)
            if needs_confirm(cmd, args):
                return self._json({
                    "error": "该命令会修改数据，需通过确认接口执行",
                    "need_confirm": True, "cmd": cmd, "args": args}, 403)
            args = with_ui_args(cmd, args)
            if _truthy((q.get("stream") or [""])[0]):
                jid = job_start(cmd, args)
                if jid is None:
                    return self._json({"error": "无法启动后台任务"}, 400)
                return self._json({"job": jid, "cmd": cmd, "args": args})
            rc, out, err = run_cli(cmd, args)
            return self._json({"rc": rc, "out": out, "err": err,
                               "cmd": cmd, "args": args})
        if p == "/api/job":
            if not self._auth(q):
                return self._json({"error": "口令校验失败", "need_token": True}, 401)
            jid = (q.get("id") or [""])[0].strip()
            try:
                since = int((q.get("since") or ["0"])[0])
            except Exception:
                since = 0
            snap = _job_snapshot(jid, since)
            if snap is None:
                return self._json({"error": "任务不存在或已清理"}, 404)
            return self._json(snap)
        if p == "/api/quit":
            threading.Thread(target=shutdown, daemon=True).start()
            return self._json({"ok": True})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/api/symfav":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception as e:
                return self._json({"error": "请求解析失败：%s" % e}, 400)
            if not self._auth(q) and (body.get("token") or "") != TOKEN:
                return self._json({"error": "口令校验失败", "need_token": True}, 401)
            got = symfav_change(add=body.get("add"), delete=body.get("del"),
                                reset=bool(body.get("reset")),
                                whole=body.get("list"))
            return self._json({"ok": True, "list": got, "max": SYMFAV_MAX})
        if u.path in ("/api/presets", "/api/profiles"):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception as e:
                return self._json({"error": "请求解析失败：%s" % e}, 400)
            if not self._auth(q) and (body.get("token") or "") != TOKEN:
                return self._json({"error": "口令校验失败", "need_token": True}, 401)
            fn = presets_change if u.path == "/api/presets" else profiles_change
            try:
                return self._json(fn(body))
            except Exception as e:
                return self._json({"error": str(e)[:160]}, 500)
        if u.path == "/api/fav":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception as e:
                return self._json({"error": "请求解析失败：%s" % e}, 400)
            if not self._auth(q) and (body.get("token") or "") != TOKEN:
                return self._json({"error": "口令校验失败", "need_token": True}, 401)
            if body.get("reset"):
                ok = save_fav(list(DEFAULT_FAV))
                return self._json({"ok": True, "list": ok or list(DEFAULT_FAV)})
            got = save_fav(body.get("list"))
            if got is None:
                return self._json({"error": "列表为空或全部为未知命令"}, 400)
            return self._json({"ok": True, "list": got})
        if u.path != "/api/exec":
            return self._json({"error": "not found"}, 404)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception as e:
            return self._json({"error": "请求解析失败：%s" % e}, 400)
        if not self._auth(q) and (body.get("token") or "") != TOKEN:
            return self._json({"error": "口令校验失败", "need_token": True}, 401)
        cmd = (body.get("cmd") or "").strip()
        cmd = ZH2EN.get(cmd, cmd)
        args = body.get("args") or []
        if cmd not in ALL_CMDS:
            return self._json({"error": "未知命令：%s" % cmd}, 400)
        args = with_ui_args(cmd, args)
        if body.get("stream"):
            jid = job_start(cmd, args)
            if jid is None:
                return self._json({"error": "无法启动后台任务"}, 400)
            return self._json({"job": jid, "cmd": cmd, "args": args})
        rc, out, err = run_cli(cmd, args)
        return self._json({"rc": rc, "out": out, "err": err,
                           "cmd": cmd, "args": args})

    def _serve_index(self):
        """v2.23.0：注入资源版本号 + ETag + 304，旧标签页能自动发现升级。

        _send 本来就是 no-store，真正的痛点是「手机常年不关的旧标签页」——
        服务端升级后，页面里的旧 JS 还在跑。前端定时比对 /api/version，
        版本变了自刷新一次即可，不必每次手动 Ctrl+F5。
        """
        fp = os.path.join(STATIC, "index.html")
        try:
            with open(fp, "rb") as f:
                raw = f.read()
        except Exception:
            return self._send(404, b"not found", "text/plain")
        tag = _asset_tag()
        body = raw.replace(b"__ASSET_V__", tag.encode("utf-8"))
        etag = '"%s"' % tag
        if (self.headers.get("If-None-Match") or "") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache, must-revalidate")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-cache, must-revalidate")
        ck = getattr(self, "_new_cookie", None)
        if ck:
            self.send_header("Set-Cookie", ck)
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, ctype):
        try:
            with open(path, "rb") as f:
                return self._send(200, f.read(), ctype)
        except Exception:
            return self._send(404, b"not found", "text/plain")


def artifact_check(name):
    """产物文件安全校验。

    命令（dashboard / export …）生成的 html、xlsx 落在项目根目录，
    网页端要能在新窗口直接打开，就必须经 HTTP 供出去 —— 这等于给外部
    开了一道读文件的口子，所以这里卡死三条：

      1. 只认「文件名」，含任何 / \\ 一律拒绝 → 堵死目录穿越；
      2. 扩展名必须命中白名单 → 源码、账本（trades.json 在 data/ 下，
         本来也够不着）不会被顺手拖走；
      3. 拼出来的绝对路径必须正好在根目录下一层，且是真实存在的文件。

    返回 (ok, path, ext, err, http_code)。
    """
    if not name or "/" in name or "\\" in name or name in (".", "..") \
            or name.startswith("."):
        return False, "", "", "非法文件名", 400
    ext = os.path.splitext(name)[1].lower()
    if ext not in FILE_CT:
        return False, "", ext, "不支持的文件类型", 400
    root = os.path.abspath(ROOT)
    path = os.path.abspath(os.path.join(root, name))
    if os.path.dirname(path) != root or not os.path.isfile(path):
        return False, "", ext, "文件不存在", 404
    return True, path, ext, "", 200


def _truthy(v):
    """查询参数里的布尔值：?stream=1 / true / yes 都算真"""
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def shlex_split(s):
    """轻量参数切分，支持引号"""
    if not s:
        return []
    try:
        import shlex
        return shlex.split(s)
    except Exception:
        return s.split()


SERVER = None


def shutdown():
    global SERVER
    time.sleep(0.3)
    # 先停盘口常驻会话（否则 tqsdk 会被强杀，终端刷一堆协程残留噪音）
    try:
        import depthview as _DV
        _DV.shutdown()
    except Exception:
        pass
    if SERVER:
        SERVER.shutdown()


def find_running(ports):
    """扫描端口，返回已在运行的本系统实例端口（用于单实例复用），否则 None"""
    import socket
    import urllib.request
    for p in ports:
        try:
            s = socket.create_connection(("127.0.0.1", p), 0.4)
            s.close()
        except Exception:
            continue
        try:
            req = urllib.request.urlopen("http://127.0.0.1:%d/api/ping" % p, timeout=1.2)
            d = json.loads(req.read().decode("utf-8"))
            req.close()
            if d.get("pong") == "ni-risk":
                return p
        except Exception:
            pass
    return None


def banner(lines):
    print("=" * 62)
    print("  期货风控系统 · 本地界面")
    print("=" * 62)
    for l in lines:
        print("  " + l)
    print("=" * 62)


USAGE = """\
用法：python ui/ui_server.py [选项]
  --port 8765              指定端口（默认 8765，占用时自动往后找）
  --host 127.0.0.1         监听地址（默认仅本机）
  --host 0.0.0.0           监听所有网卡，供手机 / 局域网访问（自动生成口令）
  --token abc123           自定义访问口令
  --no-token               不启用口令（仅可信网络，不建议）
  --no-open                不自动打开浏览器
"""


def main():
    global SERVER, HOST, TOKEN
    args = sys.argv[1:]
    if "--help" in args or "-h" in args:
        print(USAGE)
        return 0
    auto_open = "--no-open" not in args
    port = None
    host = None
    token = None
    for i, a in enumerate(args):
        if a == "--port" and i + 1 < len(args):
            try:
                port = int(args[i + 1])
            except ValueError:
                port = None
        elif a == "--host" and i + 1 < len(args):
            host = args[i + 1].strip()
        elif a == "--token" and i + 1 < len(args):
            token = args[i + 1].strip()
    no_token = "--no-token" in args
    HOST = host or "127.0.0.1"
    public = is_public_host(HOST)
    if public and token is None and not no_token:
        token = secrets.token_urlsafe(6).replace("-", "").replace("_", "")[:8]
    TOKEN = token
    os.chdir(ROOT)

    DEFAULT = 8765
    scan = [port] if port else list(range(DEFAULT, DEFAULT + 12))

    # 单实例：检测到已有运行中的实例就直接打开，不再重复启动
    exist = find_running(scan)
    if exist:
        url = "http://127.0.0.1:%d/%s" % (exist, ("?token=%s" % TOKEN) if TOKEN else "")
        bl = ["已在运行中（端口 %d），不再重复启动第二个实例。" % exist,
              "地址：%s" % url]
        if public:
            for ip in lan_ips():
                bl.append("    http://%s:%d/%s" % (ip, exist, ("?token=%s" % TOKEN) if TOKEN else ""))
        banner(bl)
        if auto_open:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        return 0

    if port:
        try:
            SERVER = ThreadingHTTPServer((HOST, port), Handler)
        except OSError as e:
            print("端口 %d 无法绑定：%s" % (port, e))
            print("可换端口，例如：--port 8790")
            return 1
    else:
        for attempt in range(12):
            try:
                SERVER = ThreadingHTTPServer((HOST, DEFAULT + attempt), Handler)
                port = DEFAULT + attempt
                break
            except OSError:
                continue
        else:
            print("无法绑定端口（8765-8776 均被占用）")
            return 1

    qs = ("?token=%s" % TOKEN) if TOKEN else ""
    local_url = "http://127.0.0.1:%d/%s" % (port, qs)

    lines = ["地址：%s" % local_url,
             "已自动打开浏览器；关闭本窗口即退出。",
             "数据目录：%s" % os.path.join(ROOT, "data")]
    if public:
        lines.append("")
        lines.append("监听地址：%s（所有网卡）" % HOST)
        ips = lan_ips()
        if ips:
            lines.append("手机 / 其他设备访问（同一 WiFi）：")
            for ip in ips:
                lines.append("    http://%s:%d/%s" % (ip, port, qs))
        else:
            lines.append("未取到局域网地址，请在本机执行 ipconfig 查看 IPv4。")
        lines.append("若手机连不上，多半是 Windows 防火墙拦截了入站，")
        lines.append("需放行本程序（或临时关闭专用网络防火墙）试试。")
    if TOKEN:
        lines.append("")
        lines.append("访问口令：%s" % TOKEN)
        lines.append("首次打开会要求输入口令，输一次后浏览器会记住。")
    elif public:
        lines.append("")
        lines.append("!! 警告：未启用口令，局域网内任何人都能查看并下单。")
        lines.append("!! 仅在可信网络中这样用。")
    banner(lines)
    if auto_open:
        try:
            threading.Timer(0.6, lambda: webbrowser.open(local_url)).start()
        except Exception:
            pass
    try:
        SERVER.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
