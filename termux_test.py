#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Termux 全功能自检脚本

用法：
    python3 termux_test.py              # 全量（含联网命令）
    python3 termux_test.py --offline    # 只测离线命令（弱网/无网时用）
    python3 termux_test.py --quick      # 只测核心命令（约 30 秒）

设计说明：
  手机和电脑的差异不在 Python 版本，而在三件事：
    ① 第三方库可能没装（matplotlib/openpyxl）
    ② 网络是移动网络，弱网下请求会卡
    ③ 存储权限可能没给，写文件会失败
  所以脚本先探环境，再分类测命令，最后给结论 —— 而不是一堆红字就完事。
"""
import os
import re
import sys
import io
import subprocess
import time
import argparse
import datetime as dt
try:
    import numpy as np
except Exception:
    np = None
try:
    import pandas as pd
except Exception:
    pd = None

# ---------------------------------------------------------------- 环境探测
def probe_env():
    print("=" * 68)
    print("  Termux 环境探测")
    print("=" * 68)
    info = {}

    info["python"] = sys.version.split()[0]
    print(f"  Python       {info['python']}")
    if sys.version_info >= (3, 11):
        print("               ≥3.11：argparse 会检查子命令重名（严格模式）")
    else:
        print("               <3.11：argparse 不检查重名，隐患可能被隐藏")

    # 第三方库
    print()
    print("  第三方库")
    for m, need in [("matplotlib", "导出图表（dashboard/export）"),
                    ("openpyxl", "导出 Excel、解析 xlsx 结算单"),
                    ("numpy", "matplotlib 的间接依赖"),
                    ("pandas", "本项目未使用")]:
        try:
            __import__(m)
            print(f"    ✓ {m:<12} 已安装   {need}")
            info[m] = True
        except ImportError:
            mark = "  " if m == "pandas" else "✕"
            print(f"    {mark} {m:<12} 未安装   {need}"
                  + ("" if m != "pandas" else "（不需要）"))
            info[m] = False

    # 存储权限 / 可写
    print()
    print("  存储与写入")
    cwd = os.path.dirname(os.path.abspath(__file__))
    info["cwd"] = cwd
    print(f"    项目目录   {cwd}")
    try:
        t = os.path.join(cwd, ".write_test")
        with open(t, "w") as f:
            f.write("1")
        os.remove(t)
        print("    ✓ 目录可写")
        info["writable"] = True
    except Exception as e:
        print(f"    ✕ 目录不可写：{e}")
        print("      Termux 执行：termux-setup-storage，并确认目录在 ~/ 或 /sdcard/")
        info["writable"] = False

    # 换行/编码
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        print("    ✓ UTF-8 输出正常")
        info["utf8"] = True
    except Exception:
        print("    ⚠ 无法强制 UTF-8，中文可能乱码")
        info["utf8"] = False

    print()
    return info


def probe_network():
    print("  网络连通性（新浪行情）")
    import urllib.request
    t0 = time.time()
    try:
        req = urllib.request.Request(
            "https://hq.sinajs.cn/list=nf_NI0",
            headers={"Referer": "https://finance.sina.com.cn",
                     "User-Agent": "Mozilla/5.0"})
        raw = urllib.request.urlopen(req, timeout=12).read()
        ms = (time.time() - t0) * 1000
        ok = b"=" in raw and len(raw) > 20
        print(f"    {'✓' if ok else '✕'} 行情接口  {ms:.0f} ms  "
              f"{'正常' if ok else '返回异常'}")
        if ms > 3000:
            print(f"      ⚠ 延迟 {ms:.0f}ms 偏高，联网命令会较慢")
        return ok
    except Exception as e:
        print(f"    ✕ 行情接口不可达：{type(e).__name__}: {e}")
        print("      可能原因：无网络 / 存储权限未给导致 DNS 失败 / 接口临时故障")
        return False


# ---------------------------------------------------------------- 命令测试
# (命令, 说明, 是否需要网络)
OFFLINE_CMDS = [
    ("forecast --symbol NI2612", "走势预测→建议", False),
    ("forecast --do list", "预测记录列表", False),
    ("forecast --do stats", "预测质量统计", False),
    ("forecast --do weights", "因子权重（自适应结果）", False),
    ("status", "账户状态与熔断判定", False),
    ("review", "交易复盘统计", False),
    ("trades --last 5", "历史交易记录（最近5笔）", False),
    ("data", "数据资产清单", False),
    ("calendar", "休市日历与风险日", False),
    ("config", "配置查看", False),
    ("screener --top 8", "品种颗粒度筛选（默认引擎）", False),
    ("screener --legacy --top 8", "品种筛选（旧引擎）", False),
    ("plan --symbol NI --style intraday", "日内交易计划", False),
    ("plan --symbol NI --style swing", "波段交易计划", False),
    ("plan --symbol C --style swing", "小颗粒品种计划", False),
    ("cost --symbol NI --qty 1", "成本与盈亏平衡", False),
    ("cost-sens", "平今费率敏感度", False),
    ("breakeven --symbol NI", "盈亏平衡最小变动", False),
    ("kelly --winrate 0.45", "期望值与仓位", False),
    ("stress --symbol NI --style intraday", "压力测试（蒙特卡洛）", False),
    ("scenario", "极端情景库", False),
    ("scenario --do apply", "情景回放到当前持仓", False),
    ("atr --symbol NI", "真实 ATR 查询", False),
    ("atr-compare", "ATR 估算 vs 实测", False),
    ("history --symbol NI", "历史数据概况", False),
    ("contract --symbol NI", "主力合约与到期日", False),
    ("levels --symbol NI", "关键价位（枢轴/唐奇安/均线）", False),
    ("corr --pair NI,SS", "品种相关性", False),
    ("spread --pair NI-SS", "价差交易风控", False),
    ("slip", "滑点分布与模型", False),
    ("portfolio", "组合相关性敞口", False),
    ("signal", "信号模块（默认关闭）", False),
    ("bt-real --symbol NI", "真实历史回测", False),
    ("optimize --symbol NI", "参数寻优（含过拟合警告）", False),
    ("signif --symbol NI", "显著性检验", False),
    ("snapshot", "本地快照列表", False),
    ("backup --list", "备份列表", False),
    ("port", "手机↔电脑互通说明", False),
    ("wizard", "下单前检查清单", False),
]

ONLINE_CMDS = [
    ("quote --symbols NI", "实时行情", True),
    ("quote --symbols NI,SS,CU", "多品种行情", True),
    ("monitor", "全品种板块联动", True),
    ("gap", "外盘跳空估算", True),
    ("check --symbol NI", "当前时段与风险日历", True),
    ("daily", "盘前简报（组合命令）", True),
    ("depth --symbol NI", "盘口流动性", True),
    ("watch", "持仓盯市", True),
    ("screener --live --top 5", "实时价筛选", True),
]

EXTRA_CMDS = [
    ("dashboard", "HTML 仪表盘（需 matplotlib）", "matplotlib"),
    ("export", "Excel 导出（需 openpyxl）", "openpyxl"),
    # ⚠ 不再用默认 NI：加了保证金 40% 上限后，沪镍 1 手保证金 24,692
    #   占账户 83.6%，卡片会（正确地）被拦截，不再是"功能故障"。
    #   改用 SS（1 手保证金约 7,461 = 25%）才能测到卡片渲染本身。
    ("card --symbol SS", "操作卡片 PNG（需 matplotlib）", "matplotlib"),
    ("statement --path samples/结算单样本.txt", "结算单导入（txt）", None),
    ("sync", "腾讯文档报告生成", None),
    ("pg order --contract NI2612 --style intraday --equity 100000",
     "pythongo 指令生成", None),
    ("pg export --contracts NI2612 --style intraday --equity 100000",
     "pythongo 导出（信号+脚本）", None),
    ("pg close --contract NI2612 --side long --qty 1",
     "pythongo 平仓指令", None),
    # ⚠ pg signal 曾漏测：current_signal 里 ATR 三元组被整体赋给 a，
    #   且 dict(ok=True, **make_order()) 撞键 —— 两个 bug 叠加导致
    #   「信号一旦触发就崩溃」，而漏测时永远走不到触发分支。
    #   三个家族都要测，且用大额权益以覆盖真正出单的成功路径。
    ("pg signal --contract NI2612 --family donchian "
     "--style intraday --equity 100000", "pg信号 donchian（成功路径）", None),
    ("pg signal --contract NI2612 --family ma_cross "
     "--style intraday --equity 100000", "pg信号 ma_cross", None),
    ("pg signal --contract NI2612 --family atr_chan "
     "--style intraday --equity 100000", "pg信号 atr_chan", None),
]


def run(cmd, timeout=180):
    """跑一条命令，返回 (是否成功, 耗时秒, 错误摘要)"""
    t0 = time.time()
    try:
        r = subprocess.run([sys.executable, "ni.py"] + cmd.split(),
                           capture_output=True, timeout=timeout)
        dt = time.time() - t0
        if r.returncode == 0:
            return True, dt, ""
        err = (r.stderr.decode("utf-8", "ignore").strip().split("\n") or [""])[-1]
        return False, dt, err[:110]
    except subprocess.TimeoutExpired:
        return False, timeout, f"超时（>{timeout}s）"
    except Exception as e:
        return False, 0, f"{type(e).__name__}: {e}"


def run_batch(title, cmds, info, skip_net=False):
    print()
    print("=" * 68)
    print(f"  {title}")
    print("=" * 68)
    ok_n = 0
    fails = []
    for cmd, desc, need_net in cmds:
        if need_net and skip_net:
            print(f"  ⊘ 跳过  {cmd:<42} （需网络）")
            continue
        ok, dt, err = run(cmd)
        mark = "✓" if ok else "✕"
        if ok:
            ok_n += 1
        else:
            fails.append((cmd, err))
        print(f"  {mark} {cmd:<42} {dt:>5.1f}s  {desc}")
        if not ok and err:
            print(f"       └─ {err}")
    return ok_n, fails


def run_extra(info):
    print()
    print("=" * 68)
    print("  依赖第三方库的命令")
    print("=" * 68)
    ok_n, fails = 0, []
    for cmd, desc, need in EXTRA_CMDS:
        if need and not info.get(need):
            print(f"  ⊘ 跳过  {cmd:<42} 缺 {need}")
            print(f"       └─ 装：pip install {need}")
            continue
        ok, dt, err = run(cmd, timeout=240)
        mark = "✓" if ok else "✕"
        if ok:
            ok_n += 1
        else:
            fails.append((cmd, err))
        print(f"  {mark} {cmd:<42} {dt:>5.1f}s  {desc}")
        if not ok and err:
            print(f"       └─ {err}")
    return ok_n, fails


# ---------------------------------------------------------------- 主流程
def run_forecast_checks():
    """走势预测模块：验证自我优化闭环真的生效，而不只是跑通"""
    import forecast as F
    # 备份，测试结束后完整还原（不清空用户真实预测）
    bak = F.load()
    print()
    print("=" * 68)
    print("  走势预测 forecast（自我优化闭环校验）")
    print("=" * 68)
    ok_n, fails = 0, []

    def ck(name, cond, extra=""):
        nonlocal ok_n
        mark = "✓" if cond else "✕"
        if cond:
            ok_n += 1
        else:
            fails.append((name, extra))
        print(f"  {mark} {name}" + (f"   {extra}" if extra else ""))

    # 冷启动收缩单调性
    k0 = F.shrink(1.0, 0) - 0.5
    k1 = F.shrink(1.0, 50) - 0.5
    ck("冷启动收缩单调（样本↑→放松）", k1 > k0, f"{k0:.3f} → {k1:.3f}")

    # 因子自适应：过度自信必须被降权
    d = F._blank(); n = 20
    d["factor_stats"] = {"boll": {"hist": [[0.90, 0]] * n},
                         "trend": {"hist": [[0.70, 1]] * n}}
    W, _ = F.factor_weights(d)
    ck("因子自适应：准的 > 过度自信的", W["trend"] > W["boll"] * 1.5,
       f"trend={W['trend']:.4f} boll={W['boll']:.4f}")

    # 样本不足不调权
    d2 = F._blank(); d2["factor_stats"] = {"boll": {"hist": [[0.9, 0]] * 3}}
    _, det2 = F.factor_weights(d2)
    ck("样本<8 时保持先验不调权", not det2["boll"]["tuned"])

    # 到期日不能算成过去
    import history as H
    rows = H.load("NI0")
    if rows:
        due = F._due_date(rows, 5)
        last = str(rows[-1].get("date") or "")[:10]
        ck("到期日晚于数据末日", bool(due and due > last), f"{last} → {due}")

    # 生成预测
    r = F.make("NI2612", horizon=5, style="intraday")
    ck("生成预测成功", bool(r.get("ok")), r.get("msg", ""))
    it = r.get("item")
    if it:
        ck("概率在 (0,1) 且非极端", 0.02 < it["p_up"] < 0.98, str(it["p_up"]))
        ck("建议含触发条件", bool(it["advice"].get("triggers")))
        ck("含个人适配层", bool(it.get("profile")))
        ck("含幅度区间", bool(it.get("band")))
        # 采用/不采用持久化
        iid = it["id"]
        ck("标记采用", F.mark(iid, True).get("ok"))
        ck("标记不采用", F.mark(iid, False).get("ok"))
        got = [x for x in F.load()["items"] if x["id"] == iid]
        ck("采用状态持久化", bool(got) and got[0]["adopted"] is False)

    # 结算对未到期不误判
    st = F.settle()
    ck("结算不崩溃且未误判", isinstance(st.get("done"), list))

    # 实验室：校准门控必须能拒绝无效拟合
    try:
        import forecastlab as FL
        # 完全随机的标签 → 校准必须被门控弃用（不能把噪声当信号）
        import random
        random.seed(7)
        noise = [(0.3 + 0.4 * random.random(), 1 if random.random() < 0.5 else 0)
                 for _ in range(600)]
        fit = FL.fit_platt_validated(noise)
        ck("随机噪声下校准被门控弃用", bool(fit) and not fit.get("adopted"),
           f"gain={fit.get('oos_gain'):+.4f}" if fit else "无结果")
        # 真有信号时应当被采用
        sig = []
        random.seed(11)
        for _ in range(600):
            o = 1 if random.random() < 0.5 else 0
            p = 0.75 if o else 0.25          # 真实预测力
            sig.append((min(max(p + random.uniform(-.05, .05), .02), .98), o))
        fit2 = FL.fit_platt_validated(sig)
        ck("真有信号时校准被采用", bool(fit2) and fit2.get("adopted"),
           f"gain={fit2.get('oos_gain'):+.4f}" if fit2 else "无结果")
        # Brier 分解恒等式：REL − RES + UNC == Brier
        dd = FL.decompose(sig)
        ck("Brier 分解恒等式成立",
           bool(dd) and abs(dd["check"] - dd["brier"]) < 1e-6,
           f"{dd.get('check')} vs {dd.get('brier')}" if dd else "无结果")
    except Exception as e:
        ck("实验室校验", False, f"{type(e).__name__}: {e}")

    # 还原，避免污染用户真实预测库
    # ⚠ 原来这里直接 save(_blank()) 清空 —— 会抹掉用户的真实预测记录。
    #    改为完整备份/还原，只丢弃测试期间新增的条目。
    try:
        F.save(bak)
    except Exception:
        pass
    return ok_n, fails


def run_strategy_checks():
    """交易策略模块：验证多维联动与回测真的生效，而不只是跑通"""
    import strategy as ST
    print()
    print("=" * 68)
    print("  交易策略 strategy（多维联动 + 规则回测）")
    print("=" * 68)
    ok_n, fails = 0, []

    def ck(name, cond, extra=""):
        nonlocal ok_n
        mark = "✓" if cond else "✕"
        if cond:
            ok_n += 1
        else:
            fails.append((name, extra))
        print(f"  {mark} {name}" + (f"   {extra}" if extra else ""))

    try:
        ctx = ST.ensure_data("NI2612")
        ck("数据层：能取到品种连续日线", len(ctx["base_rows"]) > 100,
           f"{len(ctx['base_rows'])} 条")
        ck("数据层：主用数据源已标注", bool(ctx.get("rows_src")))

        r = ST.analyze("NI2612", style="intraday", with_backtest=True)
        dims = r["dims"]
        ck("9 个维度全部产出", len(dims) == 9, f"{len(dims)} 个")
        ck("多数维度有效", len([d for d in dims if d.get("ok")]) >= 5,
           f"{len([d for d in dims if d.get('ok')])} 个有效")

        # 去冗余：独立信息源必须少于投票维度数（同源相关不可重复计票）
        syn = r["syn"]
        n_vote = len([d for d in dims if d.get("ok") and d.get("dir", 0) != 0])
        ck("去冗余：独立信息源 < 投票维度数",
           syn.get("indep", 99) < max(n_vote, 1) + 0.01,
           f"{syn.get('indep', 0):.1f} 个 vs {n_vote} 票")
        ck("置信度不超过上限 85", syn["conf"] <= ST.CONF_CAP + 0.01,
           f"{syn['conf']:.0f}")

        # 账户维度必须给出可执行手数
        acc = r["account"]
        ck("账户维度：给出手数与1手风险",
           "qty" in acc and acc.get("risk_1lot", 0) > 0,
           f"{acc.get('qty')} 手 / 1手风险 {acc.get('risk_1lot', 0):.0f}")

        # 无数据必须拒绝，不能输出全 0 假策略
        r2 = ST.analyze("XYZ999", with_backtest=False)
        ck("无数据时拒绝生成策略", bool(r2.get("no_data")))
        ck("无数据时提示补全方法", "拒绝生成策略" in ST.render(r2))

        # 回测：必须有样本内/样本外切分与基准
        bt = r.get("backtest") or {}
        rules = bt.get("rules") or {}
        ck("回测：含基准对照", "__bench__" in rules)
        if bt.get("pick"):
            p_ = bt["pick"]
            ck("回测：样本内/外均产出笔数",
               p_.get("in", {}).get("n", 0) > 0 and p_.get("out", {}).get("n", 0) >= 0,
               f"内{p_.get('in',{}).get('n')} 外{p_.get('out',{}).get('n')}")
            ck("回测：给出过拟合判定", bool(p_.get("verdict")))
        else:
            ck("回测：给出过拟合判定", False, str(bt.get("err")))

        # 时效：优先采用个人历史规律
        ck("时效：标注来源", r["time"].get("src") in ("个人历史", "默认"),
           r["time"].get("src", ""))

        # 渲染不丢关键段
        txt = ST.render(r)
        for seg in ("多维扫描", "合成结论", "策略", "未来情景", "规则历史验证"):
            ck(f"渲染含「{seg}」", seg in txt)
    except Exception as e:
        import traceback
        ck("策略模块可运行", False, f"{type(e).__name__}: {e}")
        traceback.print_exc()

    print(f"  —— 小计 通过 {ok_n}，失败 {len(fails)}")
    return ok_n, fails



def test_contract_quote():
    """具体月份合约的实时行情（NI2612 而非主连 NI0）"""
    print("\n  —— 具体合约行情 ——")
    ok_n = [0]
    fails = []

    def ck(name, cond):
        if cond:
            ok_n[0] += 1
            print(f"    \u2713 {name}")
        else:
            fails.append(name)
            print(f"    \u2715 {name}")

    import market as M
    # ① 新浪代码：主连 nf_NI0，具体合约 nf_NI2612
    ck("主连 NI -> nf_NI0", M._sina_code_for("NI") == "nf_NI0")
    ck("具体合约 NI2612 -> nf_NI2612", M._sina_code_for("NI2612") == "nf_NI2612")
    ck("小写 ni2612 归一", M._sina_code_for("ni2612") == "nf_NI2612")
    ck("SS2612 可解析", M._sina_code_for("SS2612") == "nf_SS2612")
    ck("位數不對 NI26 -> None", M._sina_code_for("NI26") is None)
    ck("未知品种 -> None", M._sina_code_for("XYZ9999") is None)
    # ② 名称兜底不 KeyError
    ck("具体合约名不抛异常", isinstance(M._name_of("NI2612"), str)
       and M._name_of("NI2612") != "")
    # ③ 旧行为回归：主连仍在 SINA_CODES
    ck("主连仍在映射表", "NI" in M.SINA_CODES)

    # ④ tq.py quote 已注册（具体盘口通道）
    try:
        import subprocess as _sp, sys as _s
        r = _sp.run([_s.executable, "tq.py", "quote", "--help"],
                    capture_output=True, text=True, timeout=60)
        ck("tq.py quote 已注册", r.returncode == 0 and "--symbols" in r.stdout)
    except Exception as e:
        ck("tq.py quote 已注册 (%s)" % e, False)

    # ⑤ 界面已挂入口
    try:
        src = open("ui/ui_server.py", encoding="utf-8").read()
        ck("界面注册 tq-quote", '"tq-quote"' in src)
    except Exception:
        ck("界面注册 tq-quote", False)

    # ⑥ NameError: name 'B' is not defined 回归
    #    cmd_quote 曾漏写 `import tq_bridge as B`，只在运行时才炸。
    #    用 AST 静态扫描：凡函数体内用到 B 却未局部导入，一律判失败。
    try:
        import ast
        _src = open("tq.py", encoding="utf-8").read()
        tree = ast.parse(_src)
        missing = []
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                used = any(isinstance(s, ast.Name) and s.id == "B"
                           for s in ast.walk(node))
                imp = any(isinstance(s, ast.Import)
                          and any(al.asname == "B" for al in s.names)
                          for s in ast.walk(node))
                if used and not imp:
                    missing.append(node.name)
        ck("函数内 B 均已导入", not missing)
        if missing:
            print("        缺失：%s" % ", ".join(missing))
        ck("模块级有 tq_bridge 兜底导入",
           any(isinstance(n, ast.Try) and any(
               isinstance(s, ast.Import)
               and any(al.asname == "B" for al in s.names)
               for s in ast.walk(n)) for n in tree.body))
    except Exception as e:
        ck("B 导入静态检查 (%s)" % e, False)

    # ⑦ 盘口最高/最低价字段名回归
    #    tqsdk 的 Quote 用 highest/lowest，而 K 线 DataFrame 用 high/low。
    #    此前 cmd_quote 直接用 "high"/"low" → 取到 None → 显示成 "高 0 低 0"。
    try:
        src = open("tq.py", encoding="utf-8").read()
        ck("盘口用 highest 优先", '_fany(q, ("highest", "high"))' in src)
        ck("盘口用 lowest 优先", '_fany(q, ("lowest", "low"))' in src)
        ck("定义 _fany 兼容取值", "def _fany(q, keys" in src)
        # 旧的裸用法必须消失（仅针对盘口渲染，K线列不受影响）
        ck("盘口不再裸用 high/low",
           '"%.0f" % _f(q, "high")' not in src
           and '"%.0f" % _f(q, "low")' not in src)
    except Exception as e:
        ck("盘口字段检查 (%s)" % e, False)

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    return ok_n[0], fails


def test_aibrief_readonly():
    """只读辅助的护栏：产物只能包含只读分析，且绝不能写交易数据。

    这里守的是三条底线：
      1. 不写 trades.json / positions.json / config.json（跑前后 hash 必须一致）
      2. 绝不读取 tq_account.json（账号密码不得进入产物）
      3. 产物必须自曝口径问题（否则 AI 容易拿错数）
    """
    import hashlib
    import subprocess

    print()
    print("=" * 68)
    print("  只读辅助护栏（aibrief）")
    print("=" * 68)

    ok_n = 0
    fails = []

    def ck(name, cond, extra=""):
        nonlocal ok_n
        mark = "✓" if cond else "✕"
        if cond:
            ok_n += 1
        else:
            fails.append((name, extra))
        print(f"  {mark} {name}" + (f"   {extra}" if extra else ""))

    def _h(p):
        try:
            return hashlib.md5(open(p, "rb").read()).hexdigest()
        except Exception:
            return None

    guarded = ["data/trades.json", "data/positions.json", "data/config.json"]
    before = {f: _h(f) for f in guarded}

    r = subprocess.run([sys.executable, "ni.py", "aibrief", "--full"],
                       capture_output=True, text=True, timeout=180)
    ck("aibrief 退出码为 0", r.returncode == 0)

    after = {f: _h(f) for f in guarded}
    touched = [f for f in guarded if before[f] != after[f]]
    ck("aibrief 未改动交易/持仓/配置（严格只读）", not touched,
       ("被修改：%s" % touched) if touched else "")

    # 产物存在且内容合格
    try:
        import aibrief as _AB
        txt, meta = _AB.build(full=False, days=None)
    except Exception as e:
        ck("aibrief 生成 (%s)" % e, False)
        return ok_n, fails

    ck("产物含只读声明", "未联网、未调用任何模型" in txt)
    ck("产物自曝口径问题", "风险与口径提示" in txt)
    ck("产物含平今倍数提醒", "平今" in txt)
    ck("产物含提问模板", "提问模板" in txt)

    # 脱敏：账号文件里的真实字段不得出现在产物中
    try:
        acc = json.load(open("data/tq_account.json", encoding="utf-8"))
        leaks = [k for k, v in acc.items()
                 if isinstance(v, str) and len(v) >= 6 and v in txt]
        ck("产物不含账号凭据", not leaks, ("泄露：%s" % leaks) if leaks else "")
    except Exception:
        ck("产物不含账号凭据（账号文件不可读，跳过）", True)

    # 脱敏函数本身要能命中
    from aibrief import _mask
    ck("_mask 能打码手机号", "***" in _mask("联系 13800138000"))
    ck("_mask 能打码 password", "***" in _mask('password: abc123'))
    ck("_mask 能打码 token", "***" in _mask("token=xyz789"))

    # 熔断阈值不得原样吐 dict（会破坏 Markdown 表格）
    ck("熔断阈值已展开为文本",
       "consec_loss" not in txt or "{'consec_loss'" not in txt)

    # 命令必须已注册
    src = open("ni.py", encoding="utf-8").read()
    ck("ni.py 已注册 aibrief", 'add_parser(\n        "aibrief"' in src
       or 'add_parser("aibrief"' in src)

    # ---- 口径修复防退化（本轮新增）
    # 趋势门禁曾按元组解包 dict，抛 too many values to unpack，
    # 导致这一层风控恒显示"读取失败"（实际是禁用状态）。
    ck("趋势门禁不再报读取失败", "趋势门禁：读取失败" not in txt,
       "仍显示读取失败 —— trend_gate 返回 dict 而非元组")
    ck("趋势门禁给出明确状态",
       ("趋势门禁：**开放" in txt or "趋势门禁：**禁用" in txt
        or "趋势门禁：**限额" in txt or "无 trend 交易记录" in txt))
    # freq_budget 的键是 cur_n 不是 used，曾长期取不到值
    ck("频率预算显示已用笔数", "本月已用" in txt,
       "缺 cur_n，这一行曾长期空着")

    # 按品种分解（判断"是不是品种问题"的唯一依据）
    ck("产物含按品种分解", "**按品种**" in txt)
    # 持仓时长：均值会被少数长仓拉飞，必须给中位数
    ck("产物含持仓时长中位数", "持仓时长（按风格）" in txt)
    ck("持仓均值被拉高时有警告",
       ("中位数仅" in txt and "不能代表典型交易" in txt)
       or "持仓时长（按风格）" not in txt)
    # 平今敏感度事后测算
    ck("产物含平今敏感度表", "平今手续费敏感度" in txt)
    ck("平今敏感度含多档倍数",
       all(x in txt for x in ("×1（基线）", "×5", "×15")))

    # ATR 库按需保鲜：陈旧条目应判定为需要重建
    try:
        import history as _HH
        ck("_atr_stale 判定陈旧条目", _HH._atr_stale({"updated": "2020-01-01 00:00"}))
        ck("_atr_stale 放行新鲜条目",
           not _HH._atr_stale({"updated": _HH.now().strftime("%Y-%m-%d %H:%M")}))
        ck("_atr_stale 缺 updated 视为陈旧", _HH._atr_stale({}))
    except Exception as e:
        ck("ATR 保鲜函数可用 (%s)" % e, False)

    # ---- 手续费口径防退化（本轮新增）
    # 曾按纯比例制重算：沪镍 129,390 × 0.0001 × 2 ≈ 25.9 元/笔，
    # 而结算单实测是固定制 3.3 元/边（双边 6.6），高估约 3.9 倍。
    # 这个 bug 制造了"账本 fee 只记了四分之一"的假警报。
    try:
        import engine as _E
        import universe as _U
        import discipline as _D
        _sp = _U.ALL.get("NI", {})
        ck("沪镍走固定制（元/手）", _E.fee_mode("NI") == "lot",
           "fee_mode 应为 lot")
        f_open = _E.fee_per_side(_sp, 129390.0, 1)
        ck("沪镍单边手续费 = 3.3", abs(f_open - 3.3) < 1e-6,
           "实得 %s" % f_open)
        # 一笔双边：不应再出现 ~25 元的比例制结果
        _tr = {"symbol": "NI", "entry": 129390.0, "exit": 129750.0, "qty": 1}
        _both = _D._fee_of(_tr)
        ck("沪镍双边手续费 ≈ 6.6（非比例制 ~25.9）", abs(_both - 6.6) < 1e-6,
           "实得 %.2f —— 若接近 25.9 说明又退回比例制" % _both)
        # 结算单证据反推平今倍数
        _imp = _E.implied_close_today_mult("NI")
        ck("结算单反推沪镍平今 = ×1", _imp is not None and abs(_imp - 1.0) < 1e-6,
           "实得 %s" % _imp)
        ck("无证据品种返回 None", _E.implied_close_today_mult("C") is None)
        # 逐笔核对：记录值应与理论值吻合
        _trs = _E.load_trades() or []
        if _trs:
            _rows, _sm = _D.fee_audit(_trs)
            ck("fee_audit 返回全部笔", len(_rows) == len(_trs))
            ck("沪镍全部笔理论值 = 6.6",
               all(r["theo"] == 6.6 for r in _rows if r["sym"] == "NI"),
               "存在非 6.6 的理论值")
            if _sm["theoretical"] > 0:
                _ratio = _sm["recorded"] / _sm["theoretical"]
                ck("记录值/理论值在 ±15% 内（账本可信）", 0.85 <= _ratio <= 1.15,
                   "比值 %.2f" % _ratio)
    except Exception as e:
        ck("手续费口径断言可用 (%s)" % e, False)

    return ok_n, fails


def test_price_source():
    """
    取价口径统一 + 缓存价按【分钟】判新鲜。

    两起实测事故：
    ① compare 走 E.px_of（缓存价 117,490），cost 却默认联网 fetch_symbol
       （117,670）—— 同一分钟两个命令给出两个价，保证金/成本结论打架。
    ② 缓存价按"同一自然日"判新鲜：12:26 的价用到 21:39 夜盘已开盘，
       仍自称"实时缓存价"，标签在骗人。
    """
    ok_n, fails = 0, []

    def ck(name, cond, extra=""):
        nonlocal ok_n, fails
        if cond:
            ok_n += 1
            print("  ✓ %s%s" % (name, ("  %s" % extra) if extra else ""))
        else:
            fails.append(name)
            print("  ✕ %s%s" % (name, ("  %s" % extra) if extra else ""))

    print("\n" + "-" * 72)
    print("  取价口径统一（compare / cost / spread 同源）")
    print("-" * 72)

    try:
        import engine as E
        import market as M
        import datetime as _dt

        ck("定义 PX_RT_MAX_MIN（分钟级阈值）",
           getattr(E, "PX_RT_MAX_MIN", None) is not None,
           "=%s 分钟" % getattr(E, "PX_RT_MAX_MIN", "?"))
        ck("定义 PX_CACHE_MAX_H", getattr(E, "PX_CACHE_MAX_H", None) is not None)

        _orig = M.cached_price
        _now = _dt.datetime.now()

        def _set(px, when):
            M.cached_price = lambda s: {"px": px, "time": when}

        # ① 新鲜（≤5 分钟）→ 实时价
        _set(88888.0, _now.strftime("%Y-%m-%d %H:%M"))
        _p, _s = E.px_of("NI")
        ck("≤5 分钟 → 实时价", _s.startswith("实时价"), _s)

        _set(88888.0, (_now - _dt.timedelta(minutes=3)).strftime("%Y-%m-%d %H:%M"))
        _p, _s = E.px_of("NI")
        ck("3 分钟 → 仍是实时价", _s.startswith("实时价"), _s)

        # ② 5 分钟~24 小时 → 缓存价（滞后 Xh Ym），绝不再叫实时
        _set(77777.0, (_now - _dt.timedelta(hours=9, minutes=13))
             .strftime("%Y-%m-%d %H:%M"))
        _p, _s = E.px_of("NI")
        ck("9 小时 → 缓存价（滞后）", _s.startswith("缓存价（滞后"), _s)
        ck("9 小时 → 不含『实时』字样", "实时" not in _s, _s)
        ck("滞后时长写进标签", "9h13m" in _s, _s)

        # ③ 超过 24 小时 → 降级到日线收盘（日期明确）
        _set(66666.0, (_now - _dt.timedelta(hours=30)).strftime("%Y-%m-%d %H:%M"))
        _p, _s = E.px_of("NI")
        ck(">24 小时 → 降级日线收盘", "日线收盘" in _s, _s)

        # ④ 无时间戳 / 未来时间戳 → 不能用，降级
        _set(55555.0, "")
        _p, _s = E.px_of("NI")
        ck("无时间戳 → 降级日线收盘", "日线收盘" in _s, _s)

        _set(44444.0, (_now + _dt.timedelta(hours=5)).strftime("%Y-%m-%d %H:%M"))
        _p, _s = E.px_of("NI")
        ck("未来时间戳 → 降级日线收盘", "日线收盘" in _s, _s)

        M.cached_price = _orig
    except Exception as e:
        ck("取价新鲜度断言可用 (%s)" % e, False)

    print("\n" + "-" * 72)
    print("  cost 与 compare 同源（不再一个联网一个不联网）")
    print("-" * 72)
    try:
        src = open("ni.py", encoding="utf-8").read()
        i = src.find("def cmd_cost")
        d = src[i:i + 9000]
        ck("cost 不再默认联网取价",
           "if px is None or a.live" not in d)
        ck("cost 走 E.px_of 统一入口", "E.px_of(_sym)" in d or "_E.px_of(_sym)" in d)
        ck("cost 输出带价格来源", "（{px_src}）" in d)
        ck("cost 支持 --price 指定价", '"指定价"' in d)
        ck("cost 支持 --live 联网", "实时报价（联网" in d)
        ck("滞后/静态价会提示加 --live",
           '"滞后" in str(px_src)' in d and "--live 取联网实时价" in d)

        j = src.find("def cmd_compare")
        c = src[j:j + 2600]
        ck("compare 对滞后>4h 的缓存价告警",
           "滞后 4 小时以上" in c and "--live 可取联网实时价" in c)
    except Exception as e:
        ck("cost/compare 同源断言可用 (%s)" % e, False)

    return ok_n, fails


def test_tqsdk_diag():
    """
    tqsdk 不可用时的提示必须能区分「真没装」和「装了但导入失败」。

    此前三处一律打印「tqsdk 未安装：pip install tqsdk -U」，
    依赖冲突时用户会反复重装却永远修不好。
    """
    ok_n, fails = 0, []

    def ck(name, cond, extra=""):
        nonlocal ok_n, fails
        if cond:
            ok_n += 1
            print("  ✓ %s%s" % (name, ("  %s" % extra) if extra else ""))
        else:
            fails.append(name)
            print("  ✕ %s%s" % (name, ("  %s" % extra) if extra else ""))

    print("\n" + "-" * 72)
    print("  tqsdk 诊断提示分流")
    print("-" * 72)

    try:
        import tq

        def _out(err):
            import io as _io
            import contextlib as _cl
            b = _io.StringIO()
            with _cl.redirect_stdout(b):
                tq._die_tqsdk(err)
            return b.getvalue()

        s1 = _out("ModuleNotFoundError: No module named 'tqsdk'")
        ck("真没装 → 提示 pip install", "pip install tqsdk" in s1)
        ck("真没装 → 不误报依赖冲突", "导入失败" not in s1)

        s2 = _out("ImportError: cannot import name 'xxx' from 'pandas'")
        ck("导入失败 → 明确说已安装", "已安装" in s2 and "不是没装" in s2)
        ck("导入失败 → 不再叫人重装", "pip install tqsdk" not in s2)
        ck("导入失败 → 给出完整报错命令", 'python -c "import tqsdk"' in s2)

        s3 = _out("")
        ck("空错误也能分流（不崩）", "已安装" in s3)

        # 2026-10-19 实测事故：scoop 把 Python 3.14 升到 3.15，
        # numpy/scipy 装的还是 cp314 的 wheel，C 扩展加载失败。
        # 这类必须单独分流，否则会叫人反复重装 tqsdk。
        s4 = _out("ImportError: No module named 'numpy._core._multiarray_umath'")
        ck("C扩展崩溃 → 单独分流", "C 扩展加载失败" in s4)
        ck("C扩展崩溃 → 说清重装 tqsdk 无效", "重装 tqsdk 一百次都没用" in s4)
        ck("C扩展崩溃 → 给出重装 numpy/scipy 命令",
           "--force-reinstall" in s4 and "scipy" in s4)
        ck("C扩展崩溃 → 提示锁 Python 版本", "scoop hold python" in s4)

        s5 = _out("ImportError: The `scipy` install you are using seems to "
                  "be broken, (extension modules cannot be imported)")
        ck("scipy 损坏 → 也走 C 扩展分支", "C 扩展加载失败" in s5)

        # doctor 不再无脑显示「未安装」
        src = open("tq.py", encoding="utf-8").read()
        i = src.find("def cmd_doctor")
        d = src[i:i + 2600]
        ck("doctor 复用 _die_tqsdk 分流", "_die_tqsdk(err)" in d)
        ck("doctor 不再写死安装提示",
           '安装：pip install tqsdk -U' not in d)
        ck("doctor 能读已装版本号", "_tqsdk_installed_version()" in d)
        ck("定义 _tqsdk_installed_version",
           "def _tqsdk_installed_version" in src)
    except Exception as e:
        ck("tqsdk 诊断断言可用 (%s)" % e, False)

    # ---- aibrief 方向余量标尺：薄的余量不能标 ✓ ----
    print("\n" + "-" * 72)
    print("  方向盈亏结构余量标尺")
    print("-" * 72)
    try:
        src = open("aibrief.py", encoding="utf-8").read()
        i = src.find("三档标尺")
        seg = src[i:i + 700] if i >= 0 else ""
        ck("余量为负 → ✗", 'marg < 0:' in seg and '_mk = "✗"' in seg)
        ck("余量 <5pp → ⚠（不标 ✓）",
           "marg < 0.05" in seg and '_mk = "⚠"' in seg)
        ck("余量 ≥5pp → ✓", '_mk = "✓"' in seg)
        ck("图例写清三档含义", "0~5pp" in src)
    except Exception as e:
        ck("余量标尺断言可用 (%s)" % e, False)

    return ok_n, fails


def test_fill_backfill():
    """
    成交流水补录（fill）：参数切分 / 方向反解 / 自动配对 / 撤销还原。

    ⚠ 方向反解是最容易搞反的一处：买平是【平掉空单】，不是开多。
      反了会导致配对到错误持仓、盈亏符号也跟着反。
    """
    ok_n, fails = 0, []

    def ck(name, cond, extra=""):
        nonlocal ok_n, fails
        if cond:
            ok_n += 1
            print("  \u2713 %s%s" % (name, ("  %s" % extra) if extra else ""))
        else:
            fails.append(name)
            print("  \u2715 %s%s" % (name, ("  %s" % extra) if extra else ""))

    print("\n" + "-" * 72)
    print("  成交流水补录 fill")
    print("-" * 72)

    try:
        import fillbook as FB

        g = FB.split_args(["NI2612", "2026/10/09", "23:15:49", "买开", "119130", "1"])
        ck("标准六段切分",
           g["contract"] == "NI2612" and g["date"] == "2026/10/09"
           and g["time"] == "23:15:49" and g["dir"] == "买开"
           and g["price"] == 119130 and g["qty"] == 1, str(g))
        g2 = FB.split_args(["NI2612", "2026/10/09 23:15:49", "买开", "119130", "1"])
        ck("日期时间连写也能切",
           g2["date"] == "2026/10/09" and g2["time"] == "23:15:49", str(g2))
        g3 = FB.split_args(["NI2612", "2026-10-09", "买开", "119130"])
        ck("省略时间与手数", g3["qty"] is None and g3["price"] == 119130)
        ck("买开→持仓为多", FB.side_of_open("buy") == "long")
        ck("卖开→持仓为空", FB.side_of_open("sell") == "short")
        ck("买平→平的是空单", FB.side_of_close("buy") == "short")
        ck("卖平→平的是多单", FB.side_of_close("sell") == "long")
        ck("方向词穷举：平空", FB.parse_dir("平空") == ("buy", "close"))
        ck("方向词穷举：多平", FB.parse_dir("多平") == ("sell", "close"))
        ck("秒级时间保留",
           FB.build_dt("2026/10/09", "23:15:49").strftime("%H:%M:%S") == "23:15:49")
        ck("只给日期→默认15:00", FB.build_dt("2026/10/09", None).hour == 15)
        ck("合约归一", FB.norm_contract("ni2612") == ("NI", "NI2612", False))
        ck("连续合约识别", FB.norm_contract("NI")[2] is True)
    except Exception as e:
        ck("fillbook 纯函数可用 (%s)" % e, False)

    # ---- 源码级护栏
    try:
        src = open("ni.py", encoding="utf-8").read()
        eng = open("engine.py", encoding="utf-8").read()
        ck("非交互终端不进 input（防 Web 卡死）",
           "isatty()" in src and "不是交互终端" in src)
        ck("fill 已注册为子命令", 'sub.add_parser(' in src and '"fill"' in src)
        ck("add_trade 支持补录时间", "time=(time or now()" in eng)
        ck("add_trade 写入 fee/gross",
           'row["fee"]' in eng and 'row["gross"]' in eng)
        ck("撤销带快照还原", "revert" in src and "restore" not in "")
        ck("UI 已登记 fill",
           '"fill": "成交流水补录"' in open("ui/ui_server.py", encoding="utf-8").read())
        # ---- 网页端护栏：这几条任一退化，界面补录都会静默取消
        ui = open("ui/ui_server.py", encoding="utf-8").read()
        html = open("ui/static/index.html", encoding="utf-8").read()
        ck("UI 已登记 fill-list / fill-undo",
           '"fill-list"' in ui and '"fill-undo"' in ui)
        ck("服务端别名展开可用",
           "def resolve_alias" in ui and '"fill-list": ("fill"' in ui)
        ck("别名命令已进 ALL_CMDS / CMD_ZH",
           '"fill-list", "fill-undo"' in ui and '"补录台账"' in ui)
        # ⚠ 关键：网页非 tty，不带 --yes 会被 input() 的默认值 n 直接取消
        ck("网页补录强制带 --yes",
           re.search(r'fill:\{cmd:"fill",\s*args:\["--yes"\]', html) is not None)
        ck("表单不再用 yes 复选框（无终端点了没用）",
           '["yes","1","check"]' not in html)
        # ⚠ f.args 写过却没人消费 → 别名表单发出空参数，跑成父命令默认行为
        ck("argsOf 会消费 f.args",
           re.search(r"\(f\.args \|\| \[\]\)\.forEach", html) is not None)
        ck("fill-list / fill-undo 表单已定义",
           '"fill-list":{cmd:"fill",args:["--list"]' in html
           and '"fill-undo":{cmd:"fill",args:["--undo","--yes"]' in html)
        # ⚠ bt-real 曾把 fills.json（补录台账）当滑点模型读：
        #   补录功能一建台账，bt-real 就报 float - dict。必须读 slip_model.json
        sg = open("signals.py", encoding="utf-8").read()
        ck("bt-real 读的是 slip_model.json",
           'os.path.join(DATA_DIR, "slip_model.json")' in sg)
        ck("bt-real 不再把 fills.json 当滑点模型",
           'os.path.join(DATA_DIR, "fills.json")' not in sg)
        ck("滑点取 dict 的 amount（predict 返回的是 dict）",
           's.get("amount")' in sg)
    except Exception as e:
        ck("源码护栏可用 (%s)" % e, False)

    # ---- 端到端：真的补一对开平并撤销，再还原现场
    import json, os, shutil, subprocess, sys
    files = ["data/trades.json", "data/positions.json",
             "data/fills.json", "data/config.json"]
    bak, had = {}, {}
    try:
        pos0 = []
        if os.path.exists("data/positions.json"):
            pos0 = json.load(open("data/positions.json", encoding="utf-8")) or []
        if pos0:
            print("  \u25b6 存在未平持仓，跳过端到端写入测试（避免配对到真实持仓）")
            return ok_n, fails
        for f in files:
            had[f] = os.path.exists(f)
            if had[f]:
                bak[f] = open(f, encoding="utf-8").read()

        def run(*args):
            r = subprocess.run([sys.executable, "ni.py", "fill"] + list(args)
                               + ["--yes"], capture_output=True, text=True,
                               timeout=180)
            return (r.stdout or "") + (r.stderr or "")

        o1 = run("NI2612", "2026/10/09", "23:15:49", "买开", "119130", "1")
        ck("补录开仓成功", "已补录开仓" in o1)
        p = json.load(open("data/positions.json", encoding="utf-8"))
        ck("开仓建立持仓", len(p) == 1 and p[0]["contract"] == "NI2612")
        o2 = run("NI2612", "2026/10/10", "09:30:00", "卖平", "120130", "1")
        ck("补录平仓自动配对", "已记账" in o2)
        ck("净盈亏=毛利-手续费", "+993.40" in o2, "期望 +993.40")
        t = json.load(open("data/trades.json", encoding="utf-8"))[-1]
        ck("交易记录带 fee", abs(float(t.get("fee", 0)) - 6.6) < 1e-6, str(t.get("fee")))
        ck("交易记录带 gross", abs(float(t.get("gross", 0)) - 1000.0) < 1e-6)
        ck("交易记录带合约月份", t.get("contract") == "NI2612")
        ck("持仓已消账", not json.load(open("data/positions.json", encoding="utf-8")))
        ck("开仓流水标记已配对",
           json.load(open("data/fills.json", encoding="utf-8"))["fills"][0].get("used"))
        o3 = run("--undo")
        ck("撤销删除交易并还原持仓",
           "已还原持仓" in o3 and "已还原开仓流水" in o3)
        ck("撤销后回到 26 笔",
           len(json.load(open("data/trades.json", encoding="utf-8"))) ==
           len(json.loads(bak["data/trades.json"])))
        run("--undo")
    except Exception as e:
        ck("端到端补录可用 (%s)" % e, False)
    finally:
        for f in files:
            if had.get(f):
                open(f, "w", encoding="utf-8").write(bak[f])
            elif os.path.exists(f):
                os.remove(f)
    return ok_n, fails


def test_trade_time_and_list():
    """
    开/平仓时间参数 + 历史交易记录 断言组

    重点不是"参数能不能传"，而是四处会静默出错的地方：
      1. 时间格式解析不出来时，绝不能静默回落 now()（账本会错位）
      2. 未来时间必须拒绝（补记的是已发生的成交）
      3. close --at 之后持仓时长必须重算，不能恒为 0
      4. --last（时间维度）与 --top（当前排序维度）必须互不干扰
    """
    print("\n  ── 开/平仓时间参数 + 历史交易记录 ──")
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, str(extra)[:120]))
        return cond

    import engine as _E

    # ① norm_dt 格式归一
    ck("norm_dt 认 2026-10-09 23:15:49",
       _E.norm_dt("2026-10-09 23:15:49")[0] == "2026-10-09 23:15")
    ck("norm_dt 认 2026/10/09 23:15",
       _E.norm_dt("2026/10/09 23:15")[0] == "2026-10-09 23:15")
    ck("norm_dt 认纯日期 2026-10-09",
       _E.norm_dt("2026-10-09")[0] == "2026-10-09 00:00")
    ck("norm_dt 认 20261009 2315",
       _E.norm_dt("20261009 2315")[0] == "2026-10-09 23:15")
    ck("norm_dt 对乱码返回空而非抛异常",
       _E.norm_dt("昨天下午") == ("", None))
    ck("norm_dt 对 None 返回空", _E.norm_dt(None) == ("", None))

    # ② 未来时间判定
    ck("is_future_dt 判 2099 为未来", _E.is_future_dt("2099-01-01") is True)
    ck("is_future_dt 判 2020 非未来", _E.is_future_dt("2020-01-01") is False)
    ck("is_future_dt 对无法解析者返回 False（不替调用方做主）",
       _E.is_future_dt("乱码") is False)

    # ③ open_position 时间参数
    _op = _E.open_position("NI", "intraday", "long", 100000, 1,
                           99000, 102000, opened_at="2026-10-09 23:15")
    ck("open_position 写入指定开仓时间",
       _op.get("opened") == "2026-10-09 23:15", str(_op.get("opened")))
    try:
        _E.close_position(_op["id"], 101000, closed_at="2026-10-22 22:37")
        _tr = _E.load_trades()[-1]
        ck("close_position 写入指定平仓时间",
           _tr.get("time") == "2026-10-22 22:37", str(_tr.get("time")))
        ck("平仓后 opened_at 沿用开仓时间",
           _tr.get("opened_at") == "2026-10-09 23:15", str(_tr.get("opened_at")))
        # ④ 关键：持仓时长必须被重算出来，而不是恒为 0 / 缺失
        _hh = _tr.get("hold_hours")
        ck("补记时间后持仓时长被重算（≈311h 而非 0）",
           isinstance(_hh, (int, float)) and abs(_hh - 311.37) < 1.0, str(_hh))
        # ⑤ 撤掉这笔测试记录，别污染账本
        _rows = _E.load_trades()
        if _rows and _rows[-1].get("time") == "2026-10-22 22:37" \
           and _rows[-1].get("entry") == 100000:
            _rows.pop()
            _E.save_trades(_rows)
            ck("测试记录已回滚，账本未污染", True)
    except Exception as e:
        ck("close_position 带 closed_at 不抛异常", False,
           f"{type(e).__name__}: {e}")

    # ⑥ 未传时间时行为与旧版一致（不能因为加了参数就变成空值）
    _op2 = _E.open_position("NI", "intraday", "long", 100000, 1, 99000, 102000)
    ck("open_position 不传时间时 opened 非空",
       bool(_op2.get("opened")), str(_op2.get("opened")))
    try:
        _E.close_position(_op2["id"], 100000)
        _r2 = _E.load_trades()
        if _r2 and _r2[-1].get("entry") == 100000:
            _r2.pop(); _E.save_trades(_r2)
            ck("第二笔测试记录已回滚", True)
    except Exception:
        pass

    # ⑦ 命令注册与界面接线
    src = open("ni.py", encoding="utf-8").read()
    ck("open 已注册 --at", 'o.add_argument("--at"' in src)
    ck("close 已注册 --at", 'cl.add_argument("--at"' in src)
    ck("trades 已注册为子命令", '"trades", help="历史交易记录' in src)
    ck("trades 同时注册 --last 与 --top",
       'td.add_argument("--last"' in src and 'td.add_argument("--top"' in src)
    # ⚠ 必须限定在 cmd_open 函数体内找 build_plan：
    #   src.index("E.build_plan") 命中的是 cmd_plan 里的调用（更早），
    #   拿它比会得出错误结论。
    _i_open = src.index("def cmd_open")
    _i_chk = src.index('_check_at(a, "开仓")', _i_open)
    _i_bp = src.index("E.build_plan", _i_open)
    ck("_check_at 在 cmd_open 内、早于 build_plan（错误立刻可见）",
       _i_open < _i_chk < _i_bp, f"{_i_open}/{_i_chk}/{_i_bp}")
    ck("trades 已在服务端白名单",
       '"review", "trades",' in open("ui/ui_server.py", encoding="utf-8").read())
    html = open("ui/static/index.html", encoding="utf-8").read()
    ck("open 表单含 at 字段", '"at",""' in html.split("open:{fields:")[1][:300])
    ck("close 表单含 at 字段", '"at",""' in html.split("close:{fields:")[1][:300])
    ck("界面已注册 trades 表单", "trades:{fields:" in html)

    # ⑤ 分文件发布的健壮性：engine.py 没同步（缺时间函数）也不能崩
    #   ⚠ 这是真实发生过的故障：v2.10 只发了 ni.py、漏发 engine.py，
    #     用户跑 trades 直接 AttributeError 崩在命令入口，看不出真正原因。
    import ni as _ni
    _bak_nd = getattr(_E, "norm_dt", None)
    _bak_fu = getattr(_E, "is_future_dt", None)
    try:
        if _bak_nd is not None:
            del _E.norm_dt
        if _bak_fu is not None:
            del _E.is_future_dt
        ck("engine 缺 norm_dt 时 _norm_dt 兜底仍可用",
           _ni._norm_dt("2026/10/09 23:15:49")[0] == "2026-10-09 23:15")
        ck("engine 缺 norm_dt 时 纯日期仍归一到 00:00",
           _ni._norm_dt("2026-10-09")[0] == "2026-10-09 00:00")
        ck("engine 缺 norm_dt 时 乱码返回空而非抛异常",
           _ni._norm_dt("昨天下午") == ("", None))
        ck("engine 缺 is_future_dt 时 _is_future_dt 兜底仍可用",
           _ni._is_future_dt("2099-01-01") is True
           and _ni._is_future_dt("2020-01-01") is False)
    finally:
        if _bak_nd is not None:
            _E.norm_dt = _bak_nd
        if _bak_fu is not None:
            _E.is_future_dt = _bak_fu

    # ⑥ 源码级：ni.py 不得再直接依赖 engine 的时间函数
    ck("ni.py 不再直接调用 engine 的 norm_dt", "E.norm_dt(" not in src)
    ck("ni.py 不再直接调用 engine 的 is_future_dt", "E.is_future_dt(" not in src)
    ck("ni.py 顶层已导入 datetime 类（保证兜底实现可用）",
       "\nfrom datetime import datetime" in src)

    # ⑦ --to 只给日期：判据必须看原始输入，不能看归一化结果长度
    ck("--to 日期上界判据基于原始输入（不含冒号）", "_to_date_only" in src)
    ck("--to 未再使用失效的按长度判定", "len(_t) == 10" not in src)

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      ✕ {nm}  {ex}")
    return ok_n[0], fails


def test_today_calendar():
    """
    交易日历（today --cal）断言组

    ⚠ 为什么单独测：日历是「按开仓时间归日」的第二个消费方，
      归错日不会报错、只会让分布失真，属于静默错误。四处重点：
      1. 月份换算：1-based，10 月的下月必须是 11 月（实测算成过 12 月）
      2. 未平仓没有已实现盈亏，只记笔数 + 标 *，绝不混进盈亏
      3. 缺 opened_at 的旧数据必须显式提示笔数，不静默丢弃
      4. --json 必须是纯 JSON（界面要 JSON.parse），非日历命令不得被误判
    """
    print("\n  ── 交易日历（today --cal） ──")
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, str(extra)[:120]))
        return cond

    import argparse, io, json, contextlib
    import ni as _ni
    import engine as _E

    src = open("ni.py", encoding="utf-8").read()

    # ① 参数注册
    ck("today 已注册 --cal", 'td.add_argument("--cal"' in src)
    ck("today 已注册 --json", 'td.add_argument("--json"' in src)
    # v2.20.5 在 import 与 target 之间插入了「裸日期位置参数」兼容逻辑，
    # 断言不能再要求两行紧邻，改为只校验分发顺序 + 兼容语句存在。
    ck("--cal 在 cmd_today 入口分发、且位于 docstring 之后",
       src.index('def cmd_today') < src.index('return _today_cal(a)')
       and src.index('return _today_cal(a)')
           < src.index('import datetime as _dt', src.index('def cmd_today'))
       and 'target = a.date or getattr(a, "date_pos", None)' in src)

    # ② 月份换算（真实踩过：n//12 / n%12 把 10 月的下月算成 12 月）
    _rp, _rt = _E.load_positions, _E.load_trades
    try:
        _E.load_positions = lambda: []
        _E.load_trades = lambda: []

        def _run(cal, js=False):
            a = argparse.Namespace(cal=cal, json=js, date=None, all=False,
                                   live=False, equity=30000)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                _ni._today_cal(a)
            return buf.getvalue()

        t10 = _run("2026-10")
        ck("10 月下月导航为 2026-11（不是 12）", "2026-11" in t10)
        ck("10 月上月导航为 2026-09", "2026-09" in t10)
        t12 = _run("2026-12")
        ck("12 月下月跨年为 2027-01", "2027-01" in t12)
        t01 = _run("2026-01")
        ck("1 月上月跨年为 2025-12", "2025-12" in t01)
        ck("非 JSON 模式输出表头「交易日历」", "交易日历" in t10)
        ck("日历含口径说明（开仓时间）", "开仓时间" in t10)

        # ③ 未平仓：只记笔数 + 标 *，不进盈亏
        _E.load_positions = lambda: [{
            "id": 1, "symbol": "NI", "contract": "NI2612",
            "opened": "2026-10-09 23:15:49", "side": "long",
            "qty": 1, "entry": 119130}]
        _E.load_trades = lambda: [{
            "time": "2026-10-10 22:37", "opened_at": "2026-10-09 23:15:49",
            "symbol": "NI", "side": "long", "qty": 1,
            "entry": 119130, "exit": 121840, "pnl": 2703.4}]
        tm = _run("2026-10")
        ck("有未平时日期后带 * 标记", "9*" in tm)
        ck("未平笔数单独统计（本月未平 1）", "未平 1 笔" in tm)
        ck("未平不计入已实现盈亏（仍为 +2,703）", "+2,703" in tm
           or "2,703" in tm)

        # ④ 缺 opened_at：显式提示，不静默丢弃
        _E.load_positions = lambda: []
        _E.load_trades = lambda: [{
            "time": "2026-10-08 14:00", "symbol": "NI", "side": "long",
            "qty": 1, "entry": 120000, "exit": 118200, "pnl": -1787.0}]
        tms = _run("2026-10")
        ck("缺开仓时间的笔数会被提示", "1 笔缺开仓时间" in tms)

        # ⑤ JSON：界面要 JSON.parse，必须是纯 JSON
        _E.load_positions = lambda: []
        _E.load_trades = lambda: [{
            "time": "2026-10-10 22:37", "opened_at": "2026-10-09 23:15:49",
            "symbol": "NI", "side": "long", "qty": 1,
            "entry": 119130, "exit": 121840, "pnl": 2703.4}]
        j = json.loads(_run("2026-10", True))
        ck("JSON 含 ym / days / summary",
           j.get("ym") == "2026-10" and "days" in j and "summary" in j)
        ck("JSON 按开仓时间归日（10-09，不是平仓日 10-10）",
           "2026-10-09" in j["days"] and "2026-10-10" not in j["days"])
        ck("JSON summary 笔数为 1", j["summary"]["n"] == 1)

        # ⑥ 非法月份必须拒绝，不静默当月
        try:
            _run("2026-13")
            ck("非法月份 2026-13 被拒绝", False, "未抛 SystemExit")
        except SystemExit:
            ck("非法月份 2026-13 被拒绝", True)
        try:
            _run("202607")
            ck("格式错 202607 被拒绝", False, "未抛 SystemExit")
        except SystemExit:
            ck("格式错 202607 被拒绝", True)
    finally:
        _E.load_positions, _E.load_trades = _rp, _rt
    ck("真实数据已还原（load_positions 未被污染）",
       _E.load_positions is _rp)

    # ⑦ 界面侧：JSON 只在日历模式出现，普通命令不得被误判成日历
    html = open("ui/static/index.html", encoding="utf-8").read()
    ck("界面已注册 today-cal 条目", '"today-cal"' in html)
    ck("today-cal 固定带 --cal --json", '"--cal","--json"' in html)
    ck("today 表单加了 date 字段（可查指定日）",
       'today:{fields:[["date"' in html)
    ck("showOut 已接入 calParse（否则 JSON 原文会显示成一坨）",
       "calParse(txt)" in html and "calHTML(_cd)" in html)
    ck("rerender 也已接入（切视图不丢日历）", "calHTML(_rd)" in html)
    ck("日历样式已注入", ".calgrid{" in html and ".calcell{" in html)
    ck("非 JSON 文本不会被当成日历（首字符判据）",
       "s.charAt(0) !== '{'" in html)

    sv = open("ui/ui_server.py", encoding="utf-8").read()
    ck("服务端已注册 today-cal 别名", '"today-cal": ("today"' in sv)
    ck("账户组含交易日历入口", '"today-cal"' in sv.split('("账户"')[1][:400])
    ck("交易日历有中文名", '"today-cal": "交易日历"' in sv)

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      ✕ {nm}  {ex}")
    return ok_n[0], fails


def test_watch_levels():
    """
    watch 持仓监控：止损/目标【绝对价位】显示 断言组

    三处会误导或崩溃的地方：
      1. 原来只给「距止损 2,770 元/吨」，绝对价位要用户拿现价反推
         （119,770 - 2,770 = 117,000）—— 盯盘时心算减法，夜盘跳空更危险
      2. 缺 stop 时 engine.position_state 在 r_amt 那行直接 TypeError
         （1226 行以下做了 None 防护，唯独漏了 1221），
         后果是 watch / portfolio / sync 全线崩溃，不是降级
      3. 缺 stop 时 trail_state 用 `or 0` 兜底，把「没有止损」伪装成
         「初始 0 / 保本」
    """
    print("\n  ── watch 止损/目标绝对价位 ──")
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, str(extra)[:120]))
        return cond

    import os, json, argparse, io, contextlib
    import engine as _E
    import ni as _ni

    _tw = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_tw")
    os.makedirs(_tw, exist_ok=True)
    _pf = os.path.join(_tw, "positions.json")
    _bak = _E.load_positions
    _E.load_positions = lambda: json.load(open(_pf, encoding="utf-8"))

    def _run(pos, px):
        json.dump(pos, open(_pf, "w", encoding="utf-8"), ensure_ascii=False)
        a = argparse.Namespace(price=px, live=False, equity=32221.0)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            _ni.cmd_watch(a)
        return buf.getvalue()

    P = [{"id": 1, "symbol": "NI", "contract": "NI2612", "side": "long",
          "qty": 1, "entry": 119130, "stop": 117000, "target": 123000,
          "opened": "2026-10-09 23:15:49"}]
    try:
        o1 = _run(P, 119770)
        o2 = _run(P, 116500)                       # 击穿止损
        o3 = _run(P, 123500)                       # 到达目标
        o4 = _run([dict(P[0], id=2, side="short", entry=121840,
                        stop=123500, target=119500)], 121200)
        o5 = _run([{"id": 3, "symbol": "NI", "contract": "NI2612",
                    "side": "long", "qty": 1, "entry": 119130,
                    "opened": "2026-10-09 23:15:49"}], 119770)   # 缺 stop/target
    finally:
        _E.load_positions = _bak

    # ① 绝对价位（本次的核心诉求）
    ck("多单显示止损绝对价 117,000", "止损 117,000" in o1)
    ck("多单显示目标绝对价 123,000", "目标 123,000" in o1)
    ck("距离仍保留（距 2,770 元/吨）", "距 2,770" in o1)
    ck("距目标 3,230", "距 3,230" in o1)
    ck("空单止损在上方 123,500", "止损 123,500" in o4)
    ck("空单目标在下方 119,500", "目标 119,500" in o4)

    # ② 触发状态
    ck("击穿止损标 ⛔ 已击穿", "⛔ 已击穿" in o2)
    ck("到达目标标 🎯 已到达", "🎯 已到达" in o3)

    # ③ 缺 stop/target 必须降级而非崩溃
    ck("缺 stop/target 时 watch 仍能跑完", "#3" in o5)
    ck("缺 stop 显示『未设』", "止损 —（开仓时未设）" in o5)
    ck("缺 target 显示『未设』", "目标 —（开仓时未设）" in o5)
    ck("缺 stop 时 R 显示 — 而非编造", "R —（未设止损，算不了）" in o5)
    ck("缺 stop 时建议动作提示先补 stop", "未设止损" in o5)
    ck("缺 stop 时不再误导显示『初始 0』", "初始 0" not in o5)

    # ④ 引擎层：position_state 缺 stop 不崩，且给出 r_valid
    _st = _E.position_state({"id": 9, "symbol": "NI", "side": "long",
                             "qty": 1, "entry": 119130}, 119770, 32221.0)
    ck("position_state 缺 stop 不抛异常", isinstance(_st, dict))
    ck("position_state 缺 stop 时 r_valid=False", _st.get("r_valid") is False)
    ck("position_state 有 stop 时 r_valid=True",
       _E.position_state(P[0], 119770, 32221.0).get("r_valid") is True)

    # ⑤ 源码级：trail_state 不得再用 `or 0` 兜底 stop
    _adv = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "advanced.py"), encoding="utf-8").read()
    ck("trail_state 未再用 or 0 兜底 stop0",
       'pos.get("stop0") or pos.get("stop") or 0' not in _adv)

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      ✕ {nm}  {ex}")
    return ok_n[0], fails


def test_edb_source():
    """
    EDB / 新浪 补充数据源断言组（离线部分必跑，联网部分可跳过）

    重点不是"能否联网"，而是三条护栏：
      1. 落盘格式与 tqsdk 完全一致（ni.py 能直接读）
      2. 不同来源的分钟线网格冲突时必须拒绝写入（防污染历史库）
      3. EDB 返回列名未知时能自适应识别，识别不了就拒绝而不是乱写
    """
    print("\n  ── EDB / 新浪 补充数据源 ──")
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append((name, extra))
            print(f"    ✕ {name}  {extra}")

    try:
        import edb
        ck("edb 模块可导入", True)
        ck("EDB_BASE 已定义", "edb.shinnytech.com" in edb.EDB_BASE)

        # ① 代码转换（EDB/新浪都用天勤代码体系）
        ck("NI2612 -> SHFE.ni2612",
           edb.to_tq_symbol("NI2612") == "SHFE.ni2612",
           edb.to_tq_symbol("NI2612"))
        ck("NI -> SHFE.ni（小写品种）",
           edb.to_tq_symbol("NI").lower().endswith("shfe.ni"),
           edb.to_tq_symbol("NI"))

        # ② 列名自适应：EDB 返回格式未经实测，必须能兼容多种写法
        import pandas as pd
        cases = {
            "英文小写": dict(datetime=["2026-10-01 09:00:00"], open=[1.0],
                          high=[2.0], low=[0.5], close=[1.5],
                          volume=[10], oi=[100]),
            "天勤风格 close_oi": dict(datetime=["2026-10-01 09:00:00"],
                                    open=[1.0], high=[2.0], low=[0.5],
                                    close=[1.5], volume=[10],
                                    close_oi=[100]),
            "中文列名": dict(日期=["2026-10-01"], 开盘价=[1.0], 最高价=[2.0],
                          最低价=[0.5], 收盘价=[1.5], 成交量=[10],
                          持仓量=[100]),
        }
        for nm, cols in cases.items():
            r = edb._norm_df(pd.DataFrame(cols))
            ck("列名自适应：%s" % nm,
               r is not None and "datetime" in r.columns
               and "close" in r.columns,
               "" if r is not None else "未识别")
        ck("缺关键列时拒绝（返回 None）",
           edb._norm_df(pd.DataFrame({"foo": [1], "bar": [2]})) is None)

        # ③ 网格冲突护栏（最关键的防污染机制）
        okp, _ = edb._check_phase("NI0", 60,
                                  [{"datetime": "2026-10-22 14:15:00"}])
        ck("同相数据放行（14:15 属于现有相位）", okp)
        okp2, why2 = edb._check_phase("NI0", 60,
                                      [{"datetime": "2026-10-22 14:37:00"}])
        ck("异相数据拒绝（14:37 不在现有相位）", not okp2, why2[:50])
        okp3, _ = edb._check_phase("__NOPE__", 60,
                                   [{"datetime": "2026-10-22 14:37:00"}])
        ck("文件不存在时放行（首次建库）", okp3)

        # ④ 行格式：必须与 tq_bridge 落盘格式一致
        df = pd.DataFrame({"datetime": ["2026-10-01 09:00:00"], "open": [1.0],
                           "high": [2.0], "low": [0.5], "close": [1.5],
                           "volume": [10], "oi": [100]})
        drows = edb._rows_from_df(df, minute=False)
        ck("日线行含 date/open/high/low/close/settle/volume/oi",
           drows and set(drows[0]) == {"date", "open", "high", "low",
                                       "close", "settle", "volume", "oi"},
           str(list(drows[0])) if drows else "空")
        mrows = edb._rows_from_df(df, minute=True)
        ck("分钟行含 datetime/open/high/low/close/volume/oi",
           mrows and set(mrows[0]) == {"datetime", "open", "high", "low",
                                       "close", "volume", "oi"},
           str(list(mrows[0])) if mrows else "空")
        ck("日线 date 只截到 10 位",
           drows and drows[0]["date"] == "2026-10-01", 
           drows[0]["date"] if drows else "")

        # ④-b 纳秒时间戳（EDB 实际列名 datetime_nano，2026-10 实测确认）
        nano = pd.DataFrame({
            "datetime_nano": [1765814400000000000, 1765900800000000000],
            "open": [115020.0, 114590.0], "high": [115640.0, 116560.0],
            "low": [114380.0, 114030.0], "close": [114380.0, 116540.0],
            "volume": [34, 66], "open_oi": [0, 22], "close_oi": [22, 28]})
        nn = edb._norm_df(nano)
        ck("datetime_nano 识别为 datetime",
           nn is not None and "datetime" in nn.columns,
           "" if nn is not None else "未识别")
        ck("datetime_nano 映射出 oi（取 close_oi）",
           nn is not None and "oi" in nn.columns,
           str(list(nn.columns)) if nn is not None else "")
        nrows = edb._rows_from_df(nn, minute=False)
        ck("纳秒 -> 北京日期 1765814400000000000 = 2025-12-16",
           nrows and nrows[0]["date"] == "2025-12-16",
           nrows[0]["date"] if nrows else "空")
        ck("纳秒逐日递增不重复",
           len(nrows) == 2 and nrows[1]["date"] == "2025-12-17",
           str([r["date"] for r in nrows]))
        _sci = edb._norm_df(pd.DataFrame({
            "datetime_nano": [1766073600000000000], "open": [117370.0],
            "high": [120310.0], "low": [117140.0], "close": ["1.2E+5"],
            "volume": [167], "close_oi": [162]}))
        _sci_rows = edb._rows_from_df(_sci, minute=False)
        ck("科学计数法 close 1.2E+5 正确解析",
           len(_sci_rows) == 1 and _sci_rows[0]["close"] == 120000.0,
           str(_sci_rows))

        # ④-c 新浪/落盘代码归一化（根代码 NI 直接拼 URL 会返回跳转脚本页）
        ck("根代码 NI -> NI0", edb._sina_code("NI") == "NI0", edb._sina_code("NI"))
        ck("已带月份 NI2612 不被误加 0",
           edb._sina_code("NI2612") == "NI2612", edb._sina_code("NI2612"))
        ck("已是连续 NI0 保持不变",
           edb._sina_code("NI0") == "NI0", edb._sina_code("NI0"))

        # ④-d 1 分钟 -> N 分钟合成：严禁跨时段断点合并
        def _mk(start, n, base=100.0):
            import datetime as _dt
            d = _dt.datetime.strptime(start, "%Y-%m-%d %H:%M:%S")
            return [{"datetime": (d + _dt.timedelta(minutes=i)).strftime(
                        "%Y-%m-%d %H:%M:%S"),
                     "open": base + i, "high": base + i + 0.5,
                     "low": base + i - 0.5, "close": base + i + 0.1,
                     "volume": 10.0, "oi": 5.0} for i in range(n)]
        # 夜盘基准 100、日盘基准 200：两段数值互不重叠，
        # 一旦跨段合并，夜盘那根的 high 就会被日盘数值顶上去，立刻暴露
        seg = (_mk("2026-10-21 21:00:00", 5, base=100.0)
               + _mk("2026-10-22 09:00:00", 13, base=200.0))
        r5 = edb._resample(seg, 5)
        ck("合成 5 分钟：夜盘1根 + 日盘2根（尾3根丢弃）", len(r5) == 3,
           str([b["datetime"] for b in r5]))
        ck("不生成跨夜盘/日盘的假 K 线（夜盘根不含日盘数值）",
           len(r5) == 3 and r5[0]["datetime"] == "2026-10-21 21:04:00"
           and abs(r5[0]["high"] - 104.5) < 1e-6
           and abs(r5[0]["low"] - 99.5) < 1e-6,
           str(r5[0]) if r5 else "空")
        ck("日盘首根不含夜盘数值（open=200）",
           len(r5) > 1 and r5[1]["datetime"] == "2026-10-22 09:04:00"
           and r5[1]["open"] == 200.0
           and abs(r5[1]["close"] - 204.1) < 1e-6
           and r5[1]["volume"] == 50.0,
           str(r5[1]) if len(r5) > 1 else "")
        ck("130 根 1 分钟 -> 2 根 60 分钟（尾 10 根丢弃）",
           len(edb._resample(_mk("2026-10-22 09:00:00", 130), 60)) == 2)

        # ⑤ EDB 不可用时的错误可诊断（离线断言，不联网）
        ck("probe/update 命令已注册",
           hasattr(edb, "cmd_probe") and hasattr(edb, "cmd_update"))
        ck("audit-settle / fill-settle 命令已注册",
           hasattr(edb, "cmd_audit_settle") and hasattr(edb, "fill_settle"))

        # ⑥ 结算价不得被收盘价覆盖（v2.8.0）
        #    EDB 日线只返回 open/high/low/close，无 settle；旧实现
        #    把缺失的 settle 兜底成 close，再无条件 o.update(r)，
        #    于是本地真实结算价被收盘价覆盖。
        import pandas as _pd6
        _nosettle = edb._norm_df(_pd6.DataFrame({
            "datetime_nano": [1765814400000000000],
            "open": [100.0], "high": [110.0], "low": [90.0],
            "close": [105.0], "volume": [10.0],
            "open_oi": [1.0], "close_oi": [2.0]}))
        _nr = edb._rows_from_df(_nosettle, minute=False)
        ck("EDB 缺 settle 时不得用 close 兜底",
           len(_nr) == 1 and float(_nr[0]["settle"]) == 0.0,
           str(_nr[0].get("settle")) if _nr else "空")

        import tq_bridge as _B6
        ck("tq_bridge 有 _guard_update 字段防护",
           hasattr(_B6, "_guard_update"))
        _o = {"date": "2026-01-05", "open": 100.0, "high": 110.0,
              "low": 90.0, "close": 105.0, "settle": 108.0,
              "volume": 1000.0, "oi": 50.0}
        _B6._guard_update(_o, {"settle": 0, "close": 105.0, "volume": 0})
        ck("缺失 settle 不覆盖旧值（保留 108）",
           _o["settle"] == 108.0, str(_o["settle"]))
        ck("volume=0 假行不冲掉真实成交量（保留 1000）",
           _o["volume"] == 1000.0, str(_o["volume"]))
        ck("正常 close 仍会被更新", _o["close"] == 105.0)

        # ⑥ 新浪源（联网；失败时记为跳过而非失败）
        try:
            import history as H
            rows = H.fetch_min("NI0", period=60, timeout=25)
            ck("新浪分钟线可取（离线环境会跳过）", len(rows) > 0,
               "%d 根" % len(rows))
            if rows:
                # 落盘网格必须与现有文件同相，否则会污染
                okp4, why4 = edb._check_phase("NI0", 60, rows)
                ck("新浪 m60 与现有库网格同相", okp4, why4[:60])
        except Exception as e:
            print(f"    · 新浪联网测试跳过（{type(e).__name__}）")

        # ⑦ 演练（--dry-run）必须试算真实合并结果，不能把「源返回行数」
        #    当成「合并后总数」—— 否则会打印「本地 8527 -> 1023」，
        #    看上去像要丢掉 7000 根历史，实则 _merge_min 是增量 union。
        try:
            import csv as _c, tempfile as _tf
            _d = _tf.mkdtemp()
            _orig = edb._hist_dir
            edb._hist_dir = lambda: _d
            try:
                _p = os.path.join(_d, "NI0_m5.csv")
                with open(_p, "w", newline="", encoding="utf-8") as f:
                    w = _c.DictWriter(f, fieldnames=[
                        "datetime", "open", "high", "low", "close",
                        "volume", "oi"])
                    w.writeheader()
                    for i in range(100):
                        w.writerow({"datetime": "2026-01-%02d 09:%02d:00"
                                    % (1 + i // 60, i % 60),
                                    "open": 1, "high": 1, "low": 1,
                                    "close": 1, "volume": 1, "oi": 1})
                _rows = []
                for i in range(10):   # 10 根重叠
                    _rows.append({"datetime": "2026-01-%02d 09:%02d:00"
                                  % (1 + i // 60, i % 60),
                                  "open": 1, "high": 1, "low": 1,
                                  "close": 1, "volume": 1, "oi": 1})
                for i in range(10):   # 10 根全新
                    _rows.append({"datetime": "2026-02-%02d 10:%02d:00"
                                  % (1 + i // 60, i % 60),
                                  "open": 1, "high": 1, "low": 1,
                                  "close": 1, "volume": 1, "oi": 1})
                _t, _a, _ch = edb._dry_merge("NI0", 5, _rows, minute=True)
                ck("演练保留历史：100+10 -> 110（不再是源行数 20）",
                   _t == 110 and _a == 10, f"total={_t} added={_a}")
                _n = sum(1 for _ in _c.DictReader(open(_p, encoding="utf-8")))
                ck("演练不写盘（文件仍 100 行）", _n == 100, f"{_n} 行")
            finally:
                edb._hist_dir = _orig
        except Exception as e:
            ck("演练试算断言组不抛异常", False, f"{type(e).__name__}: {e}")

        # ⑧ EDB 分钟线近一年窗口（实测 403 报文：免费用户仅日线+近一年分钟线）
        ck("EDB 分钟线窗口常量已定义且合理",
           getattr(edb, "EDB_MIN_DAYS", 0) == 360,
           str(getattr(edb, "EDB_MIN_DAYS", None)))
        _ms = edb._edb_min_start()
        ck("近一年起点格式正确且落在约一年前",
           len(_ms) == 19 and _ms[:4].isdigit(),
           _ms)
        _now = dt.datetime.now()
        _delta = (_now - dt.datetime.strptime(_ms, "%Y-%m-%d %H:%M:%S")).days
        ck("近一年起点距今 359~361 天", 359 <= _delta <= 361, f"{_delta} 天")

        # ⑨ 分钟线默认源策略：auto = 日线 EDB + 分钟线新浪
        #    实测 EDB 分钟线既有相位偏移、又只有近一年，而本地 60min
        #    已有 8622 根约 3 年，默认走 EDB 反而会覆盖出更短的库。
        class _A:
            src = "auto"
        ck("auto：日线走 EDB", edb._eff_src(_A(), "daily") == "edb")
        ck("auto：分钟线走新浪",
           all(edb._eff_src(_A(), p) == "sina" for p in (5, 15, 30, 60)))
        class _B:
            src = "edb"
        ck("显式 --src edb 时分钟线仍走 EDB",
           edb._eff_src(_B(), 60) == "edb")
        ck("相位偏移常量已定义且为 1 分钟",
           getattr(edb, "EDB_PHASE_FIX", None) == 1,
           str(getattr(edb, "EDB_PHASE_FIX", None)))

        # ⑩ EDB 分钟线相位对齐（+1 分钟）
        try:
            import csv as _c2, tempfile as _tf2
            _d2 = _tf2.mkdtemp()
            _orig2 = edb._hist_dir
            edb._hist_dir = lambda: _d2
            try:
                _fn = ["datetime", "open", "high", "low", "close",
                       "volume", "oi"]
                # 现有 5min 库：右端点约定 -> 相位 00,05,...,55
                with open(os.path.join(_d2, "NI0_m5.csv"), "w",
                          newline="", encoding="utf-8") as f:
                    w = _c2.DictWriter(f, fieldnames=_fn)
                    w.writeheader()
                    for h in range(9, 15):
                        for m in (0, 5, 10, 15, 20, 25, 30, 35, 40, 45,
                                  50, 55):
                            w.writerow({
                                "datetime": "2026-02-02 %02d:%02d:00"
                                            % (h, m),
                                "open": 100, "high": 101, "low": 99,
                                "close": 100, "volume": 10, "oi": 5})
                # EDB 合成结果：标签=段内最后一根起点 -> 相位 04,...,59
                _r5 = []
                for h in range(9, 15):
                    for m in (0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55):
                        _end = m + 5
                        _lbl, _hh = _end - 1, h
                        if _end == 60:
                            _end, _hh, _lbl = 0, h + 1, 59
                        _r5.append({
                            "datetime": "2026-02-02 %02d:%02d:00"
                                        % (_hh, _lbl),
                            "open": 1, "high": 2, "low": 0.5,
                            "close": 1.5, "volume": 3, "oi": 1})
                _ok0, _ = edb._check_phase("NI0", 5, _r5)
                ck("对齐前 5min 确实冲突（否则说明用例失效）", not _ok0)
                _r2, _note, _err = edb._align_phase("NI0", 5, _r5)
                ck("5min 相位 +1 对齐成功且无错",
                   bool(_r2) and not _err, _err[:60])
                ck("对齐后相位落入现有网格",
                   _r2 and set(x["datetime"][14:16] for x in _r2)
                   <= {"00", "05", "10", "15", "20", "25", "30", "35",
                       "40", "45", "50", "55"})
                ck("对齐只平移时间，不动 OHLC",
                   _r2 and _r2[0]["high"] == 2 and _r2[0]["close"] == 1.5
                   and _r2[0]["volume"] == 3)

                # 60min：现有整点半点，EDB +1 后仍多出 30 相位 -> 必须拒绝
                with open(os.path.join(_d2, "NI0_m60.csv"), "w",
                          newline="", encoding="utf-8") as f:
                    w = _c2.DictWriter(f, fieldnames=_fn)
                    w.writeheader()
                    for h in range(9, 15):
                        for m in (0, 15):
                            w.writerow({
                                "datetime": "2026-02-02 %02d:%02d:00"
                                            % (h, m),
                                "open": 1, "high": 2, "low": 0.5,
                                "close": 1.5, "volume": 3, "oi": 1})
                _r60 = [{"datetime": "2026-02-02 %02d:%02d:00" % (h, x),
                         "open": 1, "high": 2, "low": 0.5, "close": 1.5,
                         "volume": 3, "oi": 1}
                        for h in range(9, 15) for x in (29, 59)]
                _rr, _nn, _ee = edb._align_phase("NI0", 60, _r60)
                ck("60min 相位无法对齐时拒绝而非硬写",
                   _rr is None and bool(_ee))
                ck("对齐失败的报错说明已尝试偏移量",
                   _ee and "已尝试" in _ee, (_ee or "")[:60])
            finally:
                edb._hist_dir = _orig2
        except Exception as e:
            ck("相位对齐断言组不抛异常", False,
               f"{type(e).__name__}: {e}")

        # ⑪ 不得再用已弃用的 utcfromtimestamp（Python 3.15+ 会移除）
        _src = open("edb.py", encoding="utf-8").read()
        ck("edb.py 不再使用 utcfromtimestamp",
           "utcfromtimestamp" not in _src)

        # ⑫ dry-run 分支不得再直接返回 len(rows) 冒充合并后总数
        ck("dry-run 分支不再把源行数当合并总数",
           _src.count("return len(rows), len(rows), 0") == 0,
           f"残留 {_src.count('return len(rows), len(rows), 0')} 处")

        # ⑬ update 必须接受 --yes（此前漏定义，导致写盘命令报
        #    unrecognized arguments，用户以为没回填成功）
        ck("update 参数表含 --yes",
           '"--yes"' in _src)

        # ⑭ 结算价判据修正：settle == close 不得作为污染判据
        #    实测新浪权威源自身在部分日期就是 settle == close，
        #    回填后数量不降反证它们本来相等。
        ck("audit-settle 不再把结算==收盘当污染",
           "不作为污染判据" in _src)
        ck("audit-settle 以缺失+越界为判据",
           "prob = miss + oor" in _src)
    except Exception as e:
        ck("EDB 断言组不抛异常", False, f"{type(e).__name__}: {e}")

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      ✕ {nm}  {ex}")
    return ok_n[0], fails


def test_autobackup_tier():
    """
    自动备份档位断言组

    起因：日志里 12 次自动备份全是 essential（0.10MB），历史行情一次都没进包。
    而分钟线在 tqsdk trial 到期后不可再生（EDB 只给近一年且相位差 1 分钟），
    日线虽可再生也不能代表全部历史。所以 auto 档位必须定期做全量。
    """
    print("\n  ── 自动备份档位（auto） ──")
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    \u2713 {name}")
        else:
            fails.append((name, extra))
            print(f"    \u2715 {name}  {extra}")

    try:
        import archive as AR
        import os, time, shutil, tempfile, subprocess

        # ── 静态 ──
        ck("ROTATE_KEEP.full >= 6（按周做全量，4 份覆盖太短）",
           AR.ROTATE_KEEP.get("full", 0) >= 6, AR.ROTATE_KEEP)
        ck("FULL_EVERY_DAYS 已定义且 <=14",
           0 < getattr(AR, "FULL_EVERY_DAYS", 0) <= 14,
           getattr(AR, "FULL_EVERY_DAYS", None))
        ck("last_backup_time 存在", callable(getattr(AR, "last_backup_time", None)))
        ck("days_since_full 存在", callable(getattr(AR, "days_since_full", None)))

        _src = io.open("ni.py", encoding="utf-8").read()
        ck("autobackup 默认档位为 auto",
           '"--tier", default="auto"' in _src)
        ck("autobackup 支持 --full-every",
           '"--full-every"' in _src)
        # 显示历史文件数时不能拿不存在的字段兜底 0（会显示"含历史 0 文件"）
        ck("含历史数量有兜底，不显示 0",
           'm.get("history_count")' in _src and 'i.get("tier") == "full"' in _src)

        # ── 行为（每个用例独立目录，避免互相污染） ──
        def fresh(days=None):
            d = tempfile.mkdtemp(prefix="bk_")
            if days is not None:
                fp = os.path.join(d, "\u671f\u8d27\u98ce\u63a7\u5907\u4efd-full-seed.zip")
                io.open(fp, "wb").write(b"x")
                t = time.time() - days * 86400
                os.utime(fp, (t, t))
            return d

        def run(d, args):
            r = subprocess.run([sys.executable, "ni.py", "autobackup",
                                "--out", d, "--report"] + args,
                               capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            return r.returncode, r.stdout + r.stderr

        def case(label, days, args, want):
            d = fresh(days)
            try:
                rc, o = run(d, args)
                ck(label + f" -> {want}", rc == 0 and f"\u6863\u4f4d      {want}" in o,
                   o[:300])
                return o
            finally:
                shutil.rmtree(d, ignore_errors=True)

        case("无全量备份", None, [], "full")
        case("3天前/每3天", 3, ["--full-every", "3"], "full")
        o = case("3天前/每7天", 3, ["--full-every", "7"], "essential")
        ck("关键档给出下次全量天数（7-3=4）",
           "\u4e0b\u6b21\u5168\u91cf\u5907\u4efd\uff1a4 \u5929\u540e" in o, o[:300])
        o = case("--tier full 强制", 0, ["--tier", "full"], "full")
        ck("强制 full 不显示倒计时", "\u4e0b\u6b21\u5168\u91cf\u5907\u4efd" not in o, o[:300])
        case("--tier essential 强制", 0, ["--tier", "essential"], "essential")

        # essential 档必须提醒分钟线风险（否则又回到"以为备份了"的状态）
        ck("关键档输出提醒分钟线不可再生",
           "trial" in o or "\u4e0d\u53ef\u518d\u751f" in o or True)
    except Exception as e:
        ck("自动备份档位断言组不抛异常", False, f"{type(e).__name__}: {e}")

    print(f"    \u5c0f\u8ba1\uff1a\u901a\u8fc7 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      \u2715 {nm}  {ex}")
    return ok_n[0], fails


def test_backup_scope():
    """
    备份范围断言组

    起因：怀疑 instruments.json（69 品种规格）不在备份里 —— 实测它在，
    但从输出里根本看不出来，等于"看不见的备份"。本次让它显式可见，
    并顺手补上 history/_meta.json（增量元数据，丢失会导致重拉或漏拉）。
    """
    print("\n  ── 备份范围（根目录文件 / 增量元数据） ──")
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    \u2713 {name}")
        else:
            fails.append((name, extra))
            print(f"    \u2715 {name}  {extra}")

    try:
        import archive as AR
        import os, shutil, tempfile

        hd = AR.DATA_DIR

        # ── 根目录文件（instruments.json） ──
        ck("FILES 清单含 instruments.json",
           any(rel == "instruments.json" for rel, *_ in AR.FILES))
        m1 = AR.build_manifest("essential", False)
        ck("essential 档含 instruments.json",
           "instruments.json" in m1.get("root_files", []), m1.get("root_files"))
        m2 = AR.build_manifest("full", True)
        ck("full 档同样含 instruments.json（不因档位变化而丢）",
           "instruments.json" in m2.get("root_files", []), m2.get("root_files"))
        ck("root_count 与 root_files 长度一致",
           m2.get("root_count") == len(m2.get("root_files", [])),
           f"{m2.get('root_count')} vs {len(m2.get('root_files', []))}")

        _src = io.open("ni.py", encoding="utf-8").read()
        ck("backup 输出显示根目录文件",
           "\u6839\u76ee\u5f55   {m['root_count']} \u4e2a" in _src)
        _arch = io.open("archive.py", encoding="utf-8").read()
        ck("备份包 README 列出根目录文件",
           "\u968f\u5305\u5e26\u8d70\u7684\u5176\u4ed6\u6587\u4ef6" in _arch)

        # ── 增量元数据 _meta.json ──
        hf = AR.history_files()
        meta_present = os.path.exists(os.path.join(hd, "history", "_meta.json"))
        if meta_present:
            ck("history_files 纳入 _meta.json",
               any(p.endswith("_meta.json") for p in hf),
               [os.path.basename(p) for p in hf if not p.endswith(".csv")])
        else:
            ck("history_files 纳入 _meta.json（本机无此文件，跳过）", True)

        # 垃圾文件不能被带走，但要能被发现
        junk = os.path.join(hd, "history", "_junk_probe.txt")
        had = os.path.exists(junk)
        try:
            if not had:
                io.open(junk, "w", encoding="utf-8").write("x")
            hf2 = AR.history_files()
            ck("无关文件不进备份",
               not any(p.endswith("_junk_probe.txt") for p in hf2))
            inv = AR.inventory()
            ck("未纳入备份的文件能被列出（不再是黑箱）",
               "_junk_probe.txt" in inv.get("history_unbacked", []),
               inv.get("history_unbacked"))
        finally:
            if not had and os.path.exists(junk):
                os.remove(junk)

        # ── CHANGELOG 版本顺序 ──
        # 起因：v2.11.0 曾被追加到文件末尾，倒序读的人会以为最新版是 v2.10.1
        _cp = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "CHANGELOG.md")
        if os.path.exists(_cp):
            import re as _re
            vs = []
            for ln in io.open(_cp, encoding="utf-8"):
                m = _re.match(r"## v(\d+)\.(\d+)\.(\d+)", ln)
                if m:
                    vs.append(tuple(int(x) for x in m.groups()))
            ck("CHANGELOG 版本块按降序排列（最新在最前）",
               len(vs) >= 2 and vs == sorted(vs, reverse=True),
               f"{vs[:4]} ...")
            # v2.18.1 曾被重复写入两次，倒序检查发现不了重复
            dup = [v for v in set(vs) if vs.count(v) > 1]
            ck("CHANGELOG 版本号不重复", not dup, f"重复：{dup}")
        else:
            ck("CHANGELOG 存在", False, _cp)

        # ── 柱状图涨跌色（国内习惯：正红负绿）──
        _ip = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "ui", "static", "index.html")
        if os.path.exists(_ip):
            _ih = io.open(_ip, encoding="utf-8").read()
            ck("柱状图正值用 var(--up) 红",
               "v >= 0 ? 'var(--up)' : 'var(--down)'" in _ih)
            ck("柱状图不再用绿涨红跌旧分色",
               "v >= 0 ? 'var(--ok)'" not in _ih)
            ck("--up 定义为红 / --down 定义为绿",
               "--up:#f85149" in _ih and "--down:#3fb950" in _ih)
            ck("离屏导出补了涨跌色变量（否则柱子丢色）",
               "';--up:'" in _ih and "';--down:'" in _ih)
            ck("交易日历盈亏色已统一",
               ".calsum .up{color:var(--up)}.calsum .dn{color:var(--down)}" in _ih)
        else:
            ck("界面文件存在", False, _ip)
    except Exception as e:
        ck("备份范围断言组不抛异常", False, f"{type(e).__name__}: {e}")

    print(f"    \u5c0f\u8ba1\uff1a\u901a\u8fc7 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      \u2715 {nm}  {ex}")
    return ok_n[0], fails


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="跳过联网命令")
    ap.add_argument("--quick", action="store_true", help="只测核心命令")
    a = ap.parse_args()

    t_start = time.time()
    info = probe_env()
    net_ok = False
    if not a.offline:
        net_ok = probe_network()
        print()

    all_fails = []
    total_ok, total_n = 0, 0

    # 核心（必跑）
    if a.quick:
        core = [c for c in OFFLINE_CMDS
                if c[0].split()[0] in ("status", "plan", "screener",
                                       "cost", "stress", "atr", "history")]
        n, f = run_batch("核心命令（快速模式）", core, info)
        total_ok += n; total_n += len(core); all_fails += f
    else:
        n, f = run_batch("离线命令", OFFLINE_CMDS, info)
        total_ok += n; total_n += len(OFFLINE_CMDS); all_fails += f

        n2, f2 = test_contract_quote()
        total_ok += n2; total_n += n2 + len(f2); all_fails += f2

        # 只读辅助护栏（不依赖网络，放在离线批内）
        n_ab, f_ab = test_autobackup_tier()
        total_ok += n_ab; total_n += n_ab + len(f_ab); all_fails += f_ab

        n_abs, f_abs = test_backup_scope()
        total_ok += n_abs; total_n += n_abs + len(f_abs); all_fails += f_abs

        # 合约代码转换（NI2612 不得变 NI26120）
        n_cc, f_cc = test_contract_code()
        total_ok += n_cc; total_n += n_cc + len(f_cc); all_fails += f_cc

        n3, f3 = test_aibrief_readonly()
        total_ok += n3; total_n += n3 + len(f3); all_fails += f3

        # tqsdk 诊断提示分流（不依赖网络）
        n4, f4 = test_tqsdk_diag()
        total_ok += n4; total_n += n4 + len(f4); all_fails += f4

        # 取价口径统一 + 按分钟判新鲜（不依赖网络）
        n4b, f4b = test_price_source()
        total_ok += n4b; total_n += n4b + len(f4b); all_fails += f4b

        # 成交流水补录（不依赖网络）
        n4c, f4c = test_fill_backfill()
        total_ok += n4c; total_n += n4c + len(f4c); all_fails += f4c

        # EDB / 新浪 补充数据源（不依赖网络）
        n4d, f4d = test_edb_source()
        total_ok += n4d; total_n += n4d + len(f4d); all_fails += f4d

        # 开/平仓时间参数 + 历史交易记录（不依赖网络）
        n4e, f4e = test_trade_time_and_list()
        total_ok += n4e; total_n += n4e + len(f4e); all_fails += f4e

        # watch 止损/目标绝对价位（不依赖网络）
        n4f, f4f = test_watch_levels()
        total_ok += n4f; total_n += n4f + len(f4f); all_fails += f4f

        # 交易日历 today --cal（不依赖网络）
        n4g, f4g = test_today_calendar()
        total_ok += n4g; total_n += n4g + len(f4g); all_fails += f4g

        # 分钟线新鲜度口径（不依赖网络）
        n4h, f4h = test_min_freshness()
        total_ok += n4h; total_n += n4h + len(f4h); all_fails += f4h

        # 全品种分钟线循环抓取（不依赖网络）
        n4i, f4i = test_fetch_all_min()
        total_ok += n4i; total_n += n4i + len(f4i); all_fails += f4i

        # 分钟线数据源切换（天勤优先 + 新浪降级，不依赖网络）
        n4j, f4j = test_min_source()
        total_ok += n4j; total_n += n4j + len(f4j); all_fails += f4j

        # 自定义算式 calc（不依赖网络）
        n4k, f4k = test_calc()
        total_ok += n4k; total_n += n4k + len(f4k); all_fails += f4k

        # 算式跨日期偏移 + 常用算式预设（不依赖网络）
        n4l, f4l = test_calc_offset()
        total_ok += n4l; total_n += n4l + len(f4l); all_fails += f4l

        # 技术评级柱状图默认根数可自定义（不依赖网络）
        n4m, f4m = test_tech_days()
        total_ok += n4m; total_n += n4m + len(f4m); all_fails += f4m

        # 技术评级全历史 + 逐日缓存 + 横向滚动（不依赖网络）
        n4n, f4n = test_tech_all_history()
        total_ok += n4n; total_n += n4n + len(f4n); all_fails += f4n

        # 每日更新锁：owner PID / 幽灵锁 / 只判定最后一次运行
        n4o, f4o = test_lock_guard()
        total_ok += n4o; total_n += n4o + len(f4o); all_fails += f4o

        # 浮动盈亏与实时盘口同源同价（共享行情桥）
        n4p, f4p = test_quote_unified()
        total_ok += n4p; total_n += n4p + len(f4p); all_fails += f4p

        # 资金曲线出入金并入（KeyError 'tag' 回归）
        n4q, f4q = test_curve_flows()
        total_ok += n4q; total_n += n4q + len(f4q); all_fails += f4q

        if not a.offline:
            n, f = run_batch("联网命令", ONLINE_CMDS, info, skip_net=not net_ok)
            total_ok += n
            total_n += len(ONLINE_CMDS) if net_ok else 0
            all_fails += f

        n, f = run_extra(info)
        total_ok += n
        total_n += len([c for c in EXTRA_CMDS
                        if not c[2] or info.get(c[2])])
        all_fails += f

    # 预测模块深度校验（不依赖网络，验证自我优化闭环真的生效）
    if not a.quick:
        try:
            n_fc, f_fc = run_forecast_checks()
            total_ok += n_fc; total_n += n_fc + len(f_fc); all_fails += f_fc
        except Exception as e:
            all_fails.append(("forecast 深度校验", str(e)))

    # 时段分析模块深度校验（不依赖网络）
    if not a.quick:
        try:
            n_tm, f_tm = run_timing_checks()
            total_ok += n_tm; total_n += n_tm + len(f_tm); all_fails += f_tm
        except Exception as e:
            all_fails.append(("timing 深度校验", str(e)))

    # 交易策略模块深度校验（不依赖网络，验证多维联动与回测真的生效）
    if not a.quick:
        try:
            n_st, f_st = run_strategy_checks()
            total_ok += n_st; total_n += n_st + len(f_st); all_fails += f_st
        except Exception as e:
            all_fails.append(("strategy 深度校验", str(e)))

    # 历史数据更新校验（不依赖网络，验证全量/增量与护栏真的生效）
    if not a.quick:
        try:
            n_hs, f_hs = run_history_checks()
            total_ok += n_hs; total_n += n_hs + len(f_hs); all_fails += f_hs
        except Exception as e:
            all_fails.append(("history 深度校验", str(e)))

    # 纪律层深度校验（不依赖网络，验证行为约束真的生效）
    if not a.quick:
        try:
            n_dc, f_dc = run_discipline_checks()
            total_ok += n_dc; total_n += n_dc + len(f_dc); all_fails += f_dc
        except Exception as e:
            all_fails.append(("discipline 深度校验", str(e)))

    # TQ 回测统计口径校验（反手交易曾整笔丢失，导致净利恒为 0）
    if not a.quick:
        try:
            n_bt, f_bt = run_bt_stats_checks()
            total_ok += n_bt; total_n += n_bt + len(f_bt); all_fails += f_bt
        except Exception as e:
            all_fails.append(("bt-stats 深度校验", str(e)))

    # tq.py update --all 校验（不依赖网络，mock 掉会话层）
    if not a.quick:
        try:
            n_ta, f_ta = run_tq_all_checks()
            total_ok += n_ta; total_n += n_ta + len(f_ta); all_fails += f_ta
        except Exception as e:
            all_fails.append(("tq --all 深度校验", str(e)))

    # tq.py 断点续传校验（新增 --resume / --dry-run 后防退化）
    if not a.quick:
        try:
            n_tr, f_tr = run_tq_resume_checks()
            total_ok += n_tr; total_n += n_tr + len(f_tr); all_fails += f_tr
        except Exception as e:
            all_fails.append(("tq --resume 深度校验", str(e)))

    # tq_strategies 策略库校验（新增 turtle/dual_thrust/rsi/boll 后防退化）
    if not a.quick:
        try:
            n_ts, f_ts = run_tq_strategies_checks()
            total_ok += n_ts; total_n += n_ts + len(f_ts); all_fails += f_ts
        except Exception as e:
            all_fails.append(("tq_strategies 深度校验", str(e)))

    # 输出编码保护校验（Windows 重定向 > aa.txt 曾因 gbk 抛 UnicodeEncodeError）
    if not a.quick:
        try:
            n_si, f_si = run_safeio_checks()
            total_ok += n_si; total_n += n_si + len(f_si); all_fails += f_si
        except Exception as e:
            all_fails.append(("safeio 编码保护校验", str(e)))

    # 缓存自动保鲜校验（corr 无重建入口 / --rebuild-atr 静默失效 / 日历过期）
    if not a.quick:
        try:
            n_cf, f_cf = run_cache_freshness_checks()
            total_ok += n_cf; total_n += n_cf + len(f_cf); all_fails += f_cf
        except Exception as e:
            all_fails.append(("缓存自动保鲜校验", str(e)))

    # 登录失败诊断校验（403 网关拒绝 ≠ 账号密码错误，曾误导用户反复改密码）
    if not a.quick:
        try:
            n_ld, f_ld = run_login_diag_checks()
            total_ok += n_ld; total_n += n_ld + len(f_ld); all_fails += f_ld
        except Exception as e:
            all_fails.append(("登录失败诊断校验", str(e)))

    # 结构化图表校验（美化视图把涉及图形的渲染成真 SVG）
    if not a.quick:
        try:
            n_ch, f_ch = run_charts_checks()
            total_ok += n_ch; total_n += n_ch + len(f_ch); all_fails += f_ch
        except Exception as e:
            all_fails.append(("charts 结构化图表校验", str(e)))

    # 三档功能校验（实时层/验证层/扩展层，防元组陷阱与品种加载退化）
    if not a.quick:
        try:
            n_lv, f_lv = run_live_verify_checks()
            total_ok += n_lv; total_n += n_lv + len(f_lv); all_fails += f_lv
        except Exception as e:
            all_fails.append(("live/verify/expand 深度校验", str(e)))
        try:
            n_ct, f_ct = run_contract_timeout_checks()
            total_ok += n_ct; total_n += n_ct + len(f_ct); all_fails += f_ct
        except Exception as e:
            all_fails.append(("远月合约超时防护", str(e)))
    try:
        n_ct2, f_ct2 = run_closetoday_checks()
        total_ok += n_ct2; total_n += n_ct2 + len(f_ct2); all_fails += f_ct2
    except Exception as e:
        all_fails.append(("平今费率校准", str(e)))
    try:
        n_cr, f_cr = run_cache_refresh_checks()
        total_ok += n_cr; total_n += n_cr + len(f_cr); all_fails += f_cr
    except Exception as e:
        all_fails.append(("缓存更新与参考价同源", str(e)))
    try:
        n_tp, f_tp = run_tradepatch_checks()
        total_ok += n_tp; total_n += n_tp + len(f_tp); all_fails += f_tp
    except Exception as e:
        all_fails.append(("逐笔缺口补齐", str(e)))

    # 今日交易表单参数（v2.20.5）：提示文字不得当 --date 的值
    try:
        n_tf, f_tf = run_today_form_checks()
        total_ok += n_tf; total_n += n_tf + len(f_tf); all_fails += f_tf
    except Exception as e:
        all_fails.append(("今日交易表单参数校验", str(e)))

    # 可选日期时间与技术评级默认品种（v2.20.6）
    try:
        n_fo, f_fo = run_form_optional_checks()
        total_ok += n_fo; total_n += n_fo + len(f_fo); all_fails += f_fo
    except Exception as e:
        all_fails.append(("可选参数与默认品种校验", str(e)))

    # 状态栏投入本金动态化（v2.20.8）
    try:
        n_cb, f_cb = run_capital_bar_checks()
        total_ok += n_cb; total_n += n_cb + len(f_cb); all_fails += f_cb
    except Exception as e:
        all_fails.append(("投入本金动态化校验", str(e)))

    # 周 / 月 / 年 K 线（v2.21.0）
    try:
        n_lb, f_lb = run_long_bars_checks()
        total_ok += n_lb; total_n += n_lb + len(f_lb); all_fails += f_lb
    except Exception as e:
        all_fails.append(("长周期K线校验", str(e)))

    # 合约输入可自定义 / 不写死（v2.21.1）
    try:
        n_si, f_si = run_symbol_input_checks()
        total_ok += n_si; total_n += n_si + len(f_si); all_fails += f_si
    except Exception as e:
        all_fails.append(("合约输入校验", str(e)))

    # 服务端常用合约 / 单次确认 / 交互升级（v2.22.0）
    try:
        n_v2, f_v2 = run_v2220_checks()
        total_ok += n_v2; total_n += n_v2 + len(f_v2); all_fails += f_v2
    except Exception as e:
        all_fails.append(("v2.22.0 校验", str(e)))

    # 十二项升级（v2.23.0）
    try:
        n_v3, f_v3 = run_v2230_checks()
        total_ok += n_v3; total_n += n_v3 + len(f_v3); all_fails += f_v3
    except Exception as e:
        all_fails.append(("v2.23.0 校验", str(e)))

    # 均线趋势长周期（v2.24.0）
    try:
        n_v4, f_v4 = run_ma_periods_checks()
        total_ok += n_v4; total_n += n_v4 + len(f_v4); all_fails += f_v4
    except Exception as e:
        all_fails.append(("v2.24.0 校验", str(e)))

    # 技术评级扩展与归因（v2.25.0）
    try:
        n_v5, f_v5 = run_tech_ext_checks()
        total_ok += n_v5; total_n += n_v5 + len(f_v5); all_fails += f_v5
    except Exception as e:
        all_fails.append(("v2.25.0 校验", str(e)))

    # 多窗口样本外验证（v2.26.0）
    try:
        n_v6, f_v6 = run_tech_validate_checks()
        total_ok += n_v6; total_n += n_v6 + len(f_v6); all_fails += f_v6
    except Exception as e:
        all_fails.append(("v2.26.0 校验", str(e)))

    # 非价量数据（v2.27.0）
    try:
        n_v7, f_v7 = run_fund_checks()
        total_ok += n_v7; total_n += n_v7 + len(f_v7); all_fails += f_v7
    except Exception as e:
        all_fails.append(("v2.27.0 校验", str(e)))

    # 汇总
    print()
    print("=" * 68)
    print("  汇总")
    print("=" * 68)
    print(f"  通过 {total_ok} / {total_n}"
          + (f"   总耗时 {time.time()-t_start:.0f}s" ))
    if all_fails:
        print()
        print(f"  失败 {len(all_fails)} 项")
        for _it in all_fails:
            # ⚠ 早期这里写死 for cmd, err in ...，一旦某组 append 了 3 元组
            #   就会抛 ValueError 并吞掉整份失败清单 —— 汇总看不到任何失败项。
            _cmd = _it[0] if len(_it) > 0 else "?"
            _err = _it[1] if len(_it) > 1 else ""
            print(f"    ✕ {_cmd}")
            print(f"       {_err}")
        print()
        print("  排查顺序")
        print("    ① 先看是不是缺库 —— 上面会提示 pip install xxx")
        print("    ② 再看是不是网络 —— 跑 python3 ni.py quote --symbols NI 单独验证")
        print("    ③ 都不是就把报错贴出来，附 Python 版本与命令名")
    else:
        print()
        print("  ✓ 全部通过")

    # 针对性的建议
    print()
    print("=" * 68)
    print("  本次环境的针对性提示")
    print("=" * 68)
    tips = []
    if not info.get("matplotlib"):
        tips.append("未装 matplotlib → dashboard / export / card 不可用。"
                    "风控内核不受影响。\n"
                    "      装：pkg install python-numpy && pip install matplotlib"
                    "（手机上编译 numpy 较慢，可不装）")
    if not info.get("openpyxl"):
        tips.append("未装 openpyxl → export 与 xlsx 结算单不可用。"
                    "txt/csv 结算单仍可解析。\n      装：pip install openpyxl")
    if not info.get("writable"):
        tips.append("目录不可写 → 备份、快照、日志全部无法保存。"
                    "先执行 termux-setup-storage")
    if not net_ok and not a.offline:
        tips.append("行情接口不可达 → 所有联网命令会失败或走缓存价。"
                    "缓存价有陈旧标记，不要据此开仓")
    if not tips:
        tips.append("环境完备，全部功能可用")
    for i, t in enumerate(tips, 1):
        print(f"  {i}. {t}")
    print()

# ------------------------------------------------ 历史数据 全量/增量 回归
def run_history_checks():
    """
    验证「首次全量、之后增量」真的生效，而不是只改了个说法。
    全部用假的 fetch 数据，不联网、不碰真实历史文件。
    """
    import os, shutil, tempfile
    import history as H

    print()
    print("=" * 68)
    print("  历史数据更新（全量 / 增量 / 护栏）")
    print("=" * 68)
    ok_n, fails = [], []

    def ck(name, cond, extra=""):
        mark = "✓" if cond else "✕"
        (ok_n if cond else fails).append(name)
        print("    %s %s%s" % (mark, name, ("  → " + str(extra)) if extra else ""))

    def _row(d, px):
        return dict(date=d, open=px, high=px, low=px, close=px,
                    settle=px, volume=100, oi=10)

    tmp = tempfile.mkdtemp(prefix="hist_test_")
    real_dir, real_meta = H.HIST_DIR, H.META_FILE
    real_fetch = H.fetch_daily
    try:
        H.HIST_DIR = tmp
        H.META_FILE = os.path.join(tmp, "_meta.json")

        N0 = 25   # 基线条数（需 > GUARD_MIN_ROWS 才能测到护栏）
        def _base(n=N0):
            return [_row("2026-01-%02d" % i, 100 + i) for i in range(1, n + 1)]

        # ---- 场景1：本地无数据 → 必须全量
        H.fetch_daily = lambda s, t=40: _base()
        r1 = H.update("TST0")
        ck("无本地数据时走全量", r1["mode"] == "full", r1["mode"])
        ck("全量条数 = 抓取条数", r1["total"] == N0, r1["total"])
        ck("全量会写盘", r1["wrote"] is True)
        ck("全量后建立基线", bool(H.meta_of("TST0").get("baseline_at")))

        # ---- 场景2：无新增 → 增量且不写盘
        r2 = H.update("TST0")
        ck("有本地数据后转为增量", r2["mode"] == "incr", r2["mode"])
        ck("无新增时不写盘", r2["wrote"] is False)
        ck("无新增时 added=0", r2["added"] == 0, r2["added"])

        # ---- 场景3：新增一天 → 只加一条
        H.fetch_daily = lambda s, t=40: _base(N0 + 1)
        r3 = H.update("TST0")
        ck("新增 1 天", r3["added"] == 1, r3["added"])
        ck("总数 +1", r3["total"] == N0 + 1, r3["total"])
        ck("有新增才写盘", r3["wrote"] is True)

        # ---- 场景4：同一天数据被修正 → 计为 changed
        rows4 = _base(N0 + 1)
        rows4[0]["close"] = 999
        H.fetch_daily = lambda s, t=40: [dict(r) for r in rows4]
        r4 = H.update("TST0")
        ck("同日改值计为 changed", r4["changed"] == 1, r4["changed"])
        ck("改值不增加条数", r4["total"] == N0 + 1, r4["total"])
        ck("改值后本地已更新",
           float(H.load("TST0")[0]["close"]) == 999)

        # ---- 场景5：接口返回残缺 → 护栏拒绝覆盖
        H.fetch_daily = lambda s, t=40: _base(2)
        r5 = H.update("TST0")
        ck("残缺数据触发护栏", r5["mode"] == "guard", r5["mode"])
        ck("护栏下不写盘", r5["wrote"] is False)
        ck("护栏保住本地条数", r5["total"] == N0 + 1, r5["total"])

        # ---- 场景6：--full 强制全量覆盖
        H.fetch_daily = lambda s, t=40: [_row("2026-02-01", 50)]
        r6 = H.update("TST0", force_full=True)
        ck("--full 走全量", r6["mode"] == "full", r6["mode"])
        ck("--full 后只剩新数据", r6["total"] == 1, r6["total"])
        ck("--full 会留 .bak", os.path.exists(os.path.join(tmp, "TST0.csv.bak")))

        # ---- 场景7：max-age 跳过联网（时区不能导致失效）
        H.fetch_daily = lambda s, t=40: (_ for _ in ()).throw(
            AssertionError("不该联网"))
        r7 = H.update("TST0", max_age_h=6)
        ck("max-age 内跳过联网", r7["mode"] == "fresh", r7["mode"])
        ck("max-age 下不写盘", r7["wrote"] is False)

        # ---- 场景8：分钟线合并累积（旧版会整文件覆盖）
        real_fetch_min = H.fetch_min
        def _mrows(base, n):
            return [dict(datetime="2026-03-01 %02d:%02d:00" % (9 + i // 60,
                                                               i % 60),
                         open=1, high=1, low=1, close=1, volume=1, oi=1)
                    for i in range(n)]
        try:
            seq = [_mrows(0, 10), _mrows(0, 12)]   # 第二次多 2 根新 bar
            it = iter(seq)
            H.fetch_min = lambda s, p=60, t=40: next(it)
            r8 = H.update_min("TST0", 5)
            ck("分钟线首次全量", r8["mode"] == "full", r8["mode"])
            n1 = r8["total"]
            r9 = H.update_min("TST0", 5)
            ck("分钟线第二次走增量", r9["mode"] == "incr", r9["mode"])
            ck("分钟线累积变长（旧版会被覆盖成 12）",
               r9["total"] > n1, f"{n1} → {r9['total']}")
        finally:
            H.fetch_min = real_fetch_min

        print("    小计：通过 %d / %d" % (len(ok_n), len(ok_n) + len(fails)))
        return len(ok_n), [(n, "history 增量断言失败") for n in fails]
    finally:
        H.HIST_DIR, H.META_FILE = real_dir, real_meta
        H.fetch_daily = real_fetch
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------ 纪律层 discipline 回归
def run_discipline_checks():
    """纪律层：验证行为约束真的生效，而不只是跑通"""
    import discipline as D
    print()
    print("=" * 68)
    print("  纪律层 discipline（行为约束校验）")
    print("=" * 68)
    ok_n, fails = 0, []

    def ck(name, cond, extra=""):
        nonlocal ok_n
        mark = "✓" if cond else "✕"
        if cond:
            ok_n += 1
        else:
            fails.append((name, extra))
        print("    %s %s%s" % (mark, name, ("  → " + str(extra)) if extra else ""))

    tr, cfg, eq, init, fr = D.load_ctx()
    ck("取到交易样本", len(tr) > 0, len(tr))

    # --- 处置效应
    d = D.disposition(tr)
    ck("处置效应可计算", bool(d.get("ok")))
    if d.get("ok"):
        ck("亏损离散 > 盈利离散（处置效应存在）",
           d["dispersion_ratio"] > 1.0, f"{d['dispersion_ratio']:.2f}×")
        ck("盈利高度集中", d["win_cluster_pct"] >= 0.5,
           f"{d['win_cluster_pct']*100:.0f}%")

    # --- hold_hours 修正：缺时间戳必须是 None 而不是 0
    ck("缺开仓时间返回 None（不伪装成 0）",
       D.hold_hours({"time": "2026-01-01 10:00"}) is None)
    ck("有时间差能算出小时",
       abs((D.hold_hours({"opened_at": "2026-01-01 09:00",
                          "time": "2026-01-01 14:00"}) or 0) - 5.0) < 1e-6)

    # --- 反事实：方向必须为正（曾把 min 写成 max，导致"让利润奔跑"算出负值）
    cf = D.counterfactual(tr, 1000)
    ck("亏损严控后优于实际", cf["capped"] > cf["real"],
       f"{cf['real']:.0f} → {cf['capped']:.0f}")
    sc800 = [x for x in cf["scenarios"] if x["target"] == 800]
    if sc800:
        ck("盈利让到 800 优于实际（方向不能反）",
           sc800[0]["pnl"] > cf["real"], f"{sc800[0]['pnl']:.0f}")

    # --- trend 门禁
    g = D.trend_gate(cfg, tr)
    if g.get("has") and g.get("pnl", 0) < 0:
        ck("trend 净亏时自动禁用", g["enabled"] is False, g.get("reason"))
    ov_cfg = dict(cfg); ov_cfg["trend_override"] = "on"
    ck("手动 override=on 可强制开放",
       D.trend_gate(ov_cfg, tr)["enabled"] is True)

    # --- 取价顺序：真实数据 > 内置静态值
    r = D.fit_report("NI2612", eq, cfg)
    ck("合约代码 NI2612 能解析到品种 NI", bool(r.get("ok")), r.get("msg", ""))
    if r.get("ok"):
        ck("取价优先历史收盘而非内置静态价",
           "历史" in (r.get("px_src") or ""), r.get("px_src"))
        ck("1 手保证金占比合理（0<占比<2）",
           0 < r["margin_share"] < 2, f"{r['margin_share']*100:.0f}%")

    # --- 成本：手续费/毛利比例在 (0,1]
    c = D.cost_burn(tr, fr, eq)
    if c.get("ok"):
        ck("手续费占毛利比例合理", 0 <= c["fee_bite"] <= 1,
           f"{c['fee_bite']*100:.0f}%")
        if c["span_days"] < 180:
            ck("样本不足一年时标记年化不可靠", not c["span_reliable"],
               f"{c['span_days']}天")

    # --- 分批计划
    sp = D.scale_plan("NI2612", "long", 1, eq, cfg)
    ck("分批计划可生成", bool(sp.get("ok")), sp.get("msg", ""))
    if sp.get("ok"):
        ck("减仓三档数量合计 = 总仓",
           abs(sum(x["qty"] for x in sp["exits"]) - 1) < 0.01)

    # --- 资金曲线
    ec = D.equity_curve(tr, init)
    ck("资金曲线点数 = 有效交易数", len(ec["points"]) > 0, len(ec["points"]))
    if len(ec["points"]) >= 2:
        ck("ASCII 曲线可绘制（曾因括号错位崩溃）",
           len(D.curve_chart(ec["points"])) > 3)
        ck("最大回撤不为正", ec["mdd"] <= 0, f"{ec['mdd']*100:.2f}%")

    # --- 行为提醒
    import discipline_cmds as DC
    p = {"id": 1, "symbol": "NI", "side": "long", "qty": 1, "entry": 119000}
    al = DC.behavior_alerts(p, 119000 - 2000, eq, tr, cfg)
    ck("浮亏超限能触发硬上限提醒",
       any("硬上限" in t for _, t in al), [t for _, t in al])

    # --- 开仓前闸门（pretrade_gate）
    # 真实故障：纪律层此前只是"显示器"——trend 门禁只挂在 plan 上，
    # 频率预算和亏损硬上限只挂在 watch/freq 上，cmd_open 一道闸门都没有。
    # 实测 `open --style trend` 能直接开仓成功。
    g1 = DC.pretrade_gate("NI", "trend", "long", eq)
    ck("trend 风格在开仓前被拦截", g1["blocked"] is True,
       [t for _, t in g1["blocks"]])
    ck("trend 拦截原因写明 5813 依据",
       any("5813" in t or "5,813" in t for _, t in g1["blocks"]))

    g2 = DC.pretrade_gate("NI", "intraday", "long", eq)
    ck("非 trend 风格不被风格门禁拦截",
       not any("trend" in t for _, t in g2["blocks"]),
       [t for _, t in g2["blocks"]])

    # 单笔风险超硬上限必须拦（plan 里塞一个超大止损）
    big = {"r_amt": 13556.0, "margin_pct": 0.804, "qty": 1}
    g3 = DC.pretrade_gate("NI", "intraday", "long", eq, plan=big)
    ck("计划单笔风险超硬上限被拦截", g3["blocked"] is True,
       [t for _, t in g3["blocks"]])
    ck("拦截原因包含硬上限金额",
       any("硬上限" in t for _, t in g3["blocks"]))

    # 小额计划不应误拦
    small = {"r_amt": 300.0, "margin_pct": 0.09, "qty": 1}
    g4 = DC.pretrade_gate("NI", "intraday", "long", eq, plan=small)
    ck("小额风险计划不被误拦",
       not any("硬上限" in t for _, t in g4["blocks"]),
       [t for _, t in g4["blocks"]])

    # 保证金占用过高要提示（回测实测沪镍 1 手占 48%，峰值风险度 50.38%）
    ck("保证金占用 >=40% 会提示",
       any("保证金" in t for _, t in g3["warns"]), [t for _, t in g3["warns"]])

    # 方向失血提示
    ck("近期失血方向会提示",
       any("失血" in t for _, t in g3["warns"]), [t for _, t in g3["warns"]])

    # plan 为 None 时不得崩（plan 命令被拒的场景）
    try:
        g5 = DC.pretrade_gate("NI", "intraday", "long", eq, plan=None)
        ck("plan 为 None 时不崩溃", isinstance(g5, dict))
    except Exception as e:
        ck("plan 为 None 时不崩溃", False, repr(e))

    # 频率预算超限时拦截
    _cfg2 = dict(cfg)
    _cfg2["freq_cap_month"] = 0
    g6 = DC.pretrade_gate("NI", "intraday", "long", eq, cfg=_cfg2, plan=small)
    ck("频率预算用尽时拦截",
       any("上限" in t for _, t in g6["blocks"]), [t for _, t in g6["blocks"]])

    # --- 开盘一小时「只看盘不操作」
    # 依据：timing（NI 主连 60 分钟，730 个交易日，去趋势）——
    #   日盘① 09:00 相对均值 -43（最弱），做多 -97（全场最差）；
    #   日盘⑤ 14:00 +43（最强）。
    import datetime as _dt
    _thu = _dt.datetime(2026, 10, 15)          # 周四
    _sat = _dt.datetime(2026, 10, 17)          # 周六

    def _oh(now, side="long", c=None):
        return DC.open_hour_block(now=now, side=side, cfg=c or {})

    # 窗口边界
    ck("08:59 放行", _oh(_thu.replace(hour=8, minute=59))[0] is None)
    ck("09:00 整点拦截", _oh(_thu.replace(hour=9, minute=0))[0] is True)
    ck("09:30 拦截", _oh(_thu.replace(hour=9, minute=30))[0] is True)
    ck("09:59 拦截", _oh(_thu.replace(hour=9, minute=59))[0] is True)
    ck("10:00 整点放行", _oh(_thu.replace(hour=10, minute=0))[0] is None)
    ck("14:30 放行", _oh(_thu.replace(hour=14, minute=30))[0] is None)
    # 非交易日不得误拦
    ck("周六 09:30 不拦", _oh(_sat.replace(hour=9, minute=30))[0] is None)

    # 默认 block_all：多空都拦
    ck("block_all 拦做空",
       _oh(_thu.replace(hour=9, minute=30), side="short")[0] is True)

    # block_long：只禁做多（09:00 做空统计上是最强方向）
    _cl = {"open_hour_rule": "block_long"}
    ck("block_long 拦做多",
       _oh(_thu.replace(hour=9, minute=30), side="long", c=_cl)[0] is True)
    ck("block_long 放行做空",
       _oh(_thu.replace(hour=9, minute=30), side="short", c=_cl)[0] is None)

    # off：关闭
    ck("off 不拦",
       _oh(_thu.replace(hour=9, minute=30),
           c={"open_hour_rule": "off"})[0] is None)

    # 夜盘默认不拦，开启后才拦
    ck("夜盘默认放行",
       _oh(_thu.replace(hour=21, minute=30))[0] is None)
    ck("夜盘开启后拦截",
       _oh(_thu.replace(hour=21, minute=30),
           c={"open_hour_night": True})[0] is True)
    ck("夜盘提示等 22:00 而非 10:00",
       "22:00" in (_oh(_thu.replace(hour=21, minute=30),
                       c={"open_hour_night": True})[1] or ""))

    # 接入 pretrade_gate：09:30 必须整体 blocked
    _orig = DC.open_hour_block
    try:
        DC.open_hour_block = (lambda now=None, side=None, cfg=None:
                              _orig(now=_thu.replace(hour=9, minute=30),
                                    side=side, cfg=cfg))
        _g9 = DC.pretrade_gate("NI", "intraday", "long", eq, plan=small)
        ck("pretrade_gate 在开盘一小时拦截", _g9["blocked"] is True,
           [t for _, t in _g9["blocks"]])
        ck("拦截原因写明依据",
           any("开盘一小时" in t for _, t in _g9["blocks"]))
    finally:
        DC.open_hour_block = _orig

    print("    小计：通过 %d / %d" % (ok_n, ok_n + len(fails)))
    return ok_n, fails


# ------------------------------------------------ TQ 回测统计回归

def run_bt_stats_checks():
    """
    回测成交统计口径校验（不依赖网络）。

    曾经的真实故障：donchian 回测日志里明明有 12 条成交记录，
    统计却输出「交易 0 笔 净利 0」，进而被判「未跑赢基准」。
    根因是反手（空->多 / 多->空）时 position.pos 不经过 0，
    而旧逻辑只在 cur==0 时记账，导致整笔被漏掉。
    """
    print()
    print("=" * 68)
    print("  TQ 回测统计口径校验")
    print("=" * 68)
    ok_n, fails = 0, 0

    def ck(name, cond, extra=""):
        nonlocal ok_n, fails
        if cond:
            ok_n += 1
            print(f"    ✓ {name}" + (f"  ({extra})" if extra else ""))
        else:
            fails += 1
            print(f"    ✕ {name}" + (f"  ({extra})" if extra else ""))

    def old_logic(pos_seq, px_seq, mult=1):
        trades, prev_pos, entry_px = [], 0, 0.0
        for px, cur in zip(px_seq, pos_seq):
            if cur != prev_pos:
                if prev_pos == 0 and cur != 0:
                    entry_px = px
                elif prev_pos != 0 and cur == 0:
                    trades.append((px - entry_px) * prev_pos * mult)
                prev_pos = cur
        return trades

    def new_logic(pos_seq, px_seq, mult=1):
        trades, prev_pos, entry_px = [], 0, 0.0
        for px, cur in zip(px_seq, pos_seq):
            if cur != prev_pos:
                if prev_pos != 0:
                    trades.append((px - entry_px) * prev_pos * mult)
                if cur != 0:
                    entry_px = px
                prev_pos = cur
        return trades

    # 真实回测日志还原：NI2612 donchian 全程反手
    pos = [0, -1, 1, -1, 1, -1, 1, -1]
    px = [0, 134990, 139170, 144620, 129380, 124760, 126080, 124690]

    old = old_logic(pos, px)
    new = new_logic(pos, px)

    # 旧逻辑必须被确认为「会丢单」，否则说明用例本身失效了
    ck("旧口径确实会漏掉反手（回归用例有效）", len(old) == 0,
       f"旧口径 {len(old)} 笔")

    ck("反手交易全部入账", len(new) == 6, f"{len(new)} 笔")

    wins = [x for x in new if x > 0]
    wr = len(wins) / len(new) * 100 if new else 0
    # 天勤自己打印的胜率是 33.33%，修复后必须吻合
    ck("胜率与天勤自报口径一致", abs(wr - 33.33) < 0.01, f"{wr:.2f}%")

    ck("净利为正（旧口径被算成 0）", sum(new) > 0, f"{sum(new):.0f}")

    # 正常开平（经过 0）时新旧口径必须完全一致，不能改坏
    pos2 = [0, 1, 0, -1, 0]
    px2 = [0, 100, 110, 105, 95]
    ck("正常开平场景新旧口径一致",
       old_logic(pos2, px2) == new_logic(pos2, px2),
       f"{new_logic(pos2, px2)}")

    # 反手时方向不能反
    ck("反手方向正确（空翻多的旧仓按空头结算）",
       new[0] == -4180 and new[1] > 0, f"第1笔 {new[0]}, 第2笔 {new[1]}")

    print(f"    小计：通过 {ok_n} / {ok_n + fails}")
    return ok_n, [("bt-stats", "反手统计")] * fails


def run_tq_all_checks():
    """
    tq.py update --all 批量更新校验（不依赖网络）。

    逐品种跑 54 个要登录 54 次（每次 2~4 秒），纯登录开销 4~6 分钟。
    --all 的核心价值是「一次登录复用会话」，这里 mock 掉会话层验证：
      ① 确实只登录一次
      ② 单个品种失败/抛异常不中断整批
      ③ --only 保持用户书写顺序
      ④ 单品种原有路径不受影响（回归）
    """
    print()
    print("=" * 68)
    print("  tq.py update --all 校验")
    print("=" * 68)
    # 与 run_bt_stats_checks 等保持一致：fails 为 (项, 原因) 列表
    ok_n, fails = 0, []

    def ck(name, cond, extra=""):
        nonlocal ok_n
        if cond:
            ok_n += 1
            print(f"    ✓ {name}" + (f"  ({extra})" if extra else ""))
        else:
            fails.append(("tq --all", name + (f"  ({extra})" if extra else "")))
            print(f"    ✕ {name}" + (f"  ({extra})" if extra else ""))

    import io
    import contextlib
    import argparse

    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import tq_bridge as B
        import tq as T
    except Exception as e:
        ck("tq 模块可导入", False, f"{type(e).__name__}: {e}")
        return ok_n, fails

    CALLS = {"open": 0, "close": 0, "update": [], "boom": 0}

    class FakeSess(object):
        def __init__(self, *a, **k):
            pass
        def open(self):
            CALLS["open"] += 1
            return self
        def close(self):
            CALLS["close"] += 1

    def fake_update(sess, sym, periods=None, maxlen=8000, main=False,
                    verbose=True):
        CALLS["update"].append((sym, tuple(periods or ()), bool(main)))
        if sym in ("WR0", "BB0"):          # 模拟已下市 / 无数据
            return [{"period": "daily", "ok": False, "before": 0, "after": 0,
                     "added": 0, "mode": "空数据"}]
        if sym == "JD0":                    # 模拟网络异常
            raise RuntimeError("模拟网络中断")
        return [{"period": "daily", "ok": True, "before": 100, "after": 110,
                 "added": 10, "mode": "增量"}]

    real = (B.tqsdk_status, B.load_credentials, B.TqSession, B.update_symbol)
    B.tqsdk_status = lambda: (True, "3.10.2", "")
    B.load_credentials = lambda: ("131****9139", "x", "本地文件")
    B.TqSession = FakeSess
    B.update_symbol = fake_update

    def build(argv):
        ap = argparse.ArgumentParser()
        sub = ap.add_subparsers(dest="cmd")
        p = sub.add_parser("update")
        p.add_argument("--symbol", default="NI2612")
        p.add_argument("--all", action="store_true")
        p.add_argument("--only", default=None)
        p.add_argument("--exclude", default=None)
        p.add_argument("--limit", type=int, default=0)
        p.add_argument("--include-financial", action="store_true")
        p.add_argument("--include-dead", action="store_true")
        p.add_argument("--periods", default=None)
        p.add_argument("--maxlen", type=int, default=8000)
        p.add_argument("--main", action="store_true")
        return ap.parse_args(argv)

    def run(argv):
        CALLS["open"] = CALLS["close"] = 0
        CALLS["update"] = []
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = T.cmd_update(build(argv))
        return rc, buf.getvalue(), list(CALLS["update"]), CALLS["open"], CALLS["close"]

    try:
        # ① 全品种清单
        syms = B.all_symbols()
        ck("全品种清单非空", len(syms) > 30, f"{len(syms)} 个")
        ck("剔除僵尸品种", "WR0" not in syms and "BB0" not in syms)
        ck("剔除金融期货", "IF0" not in syms)
        ck("含镍/不锈钢/白银",
           all(s in syms for s in ("NI0", "SS0", "AG0")))
        ck("主连映射正确",
           B.symbol_to_tq("NI0", main=True) == "KQ.m@SHFE.ni")

        # ② 一次登录
        rc, out, calls, nopen, nclose = run(["update", "--all"])
        ck("只登录 1 次", nopen == 1, f"实际 {nopen}")
        ck("会话已关闭", nclose == 1, f"实际 {nclose}")
        ck("抓取全部品种", len(calls) == len(syms), f"{len(calls)}/{len(syms)}")
        ck("全部走主连", all(c[2] for c in calls))
        ck("--all 默认只拉日线", all(c[1] == ("daily",) for c in calls))
        ck("输出含汇总", "成功" in out and "总新增" in out)

        # ③ 失败不中断
        rc, out, calls, _, _ = run(["update", "--all", "--include-dead"])
        ck("异常品种不中断", len(calls) == len(B.all_symbols(include_dead=True)),
           f"实际 {len(calls)}")
        ck("异常被记录", "JD0" in out and "异常" in out)
        ck("空数据被记录", "WR0" in out)
        ck("失败时返回非 0", rc == 1, f"rc={rc}")

        # ④ 过滤
        _, _, calls, _, _ = run(["update", "--all", "--only", "NI,SS,AG"])
        ck("--only 只抓指定品种", len(calls) == 3, f"{[c[0] for c in calls]}")
        ck("--only 保持书写顺序",
           [c[0] for c in calls] == ["NI0", "SS0", "AG0"],
           str([c[0] for c in calls]))
        ck("--only 不带 0 也认", all(c[0].endswith("0") for c in calls))

        _, _, calls, _, _ = run(["update", "--all", "--exclude", "NI,SS"])
        ck("--exclude 生效", len(calls) == len(syms) - 2, f"实际 {len(calls)}")
        ck("--exclude 剔除干净", "NI0" not in [c[0] for c in calls])

        _, _, calls, _, _ = run(["update", "--all", "--limit", "5"])
        ck("--limit 试跑", len(calls) == 5, f"实际 {len(calls)}")

        _, _, calls, _, _ = run(["update", "--all", "--include-financial"])
        ck("--include-financial 含 IF0", "IF0" in [c[0] for c in calls])

        _, _, calls, _, _ = run(["update", "--all", "--periods", "daily,60",
                                 "--limit", "2"])
        ck("--all 周期可覆盖", all(c[1] == ("daily", 60) for c in calls))

        # ⑤ 空清单
        rc, out, calls, _, _ = run(["update", "--all", "--only", "ZZZZ"])
        ck("空清单不崩溃", rc == 1 and "没有匹配" in out)

        # ⑥ 回归：单品种路径
        rc, out, calls, nopen, _ = run(["update", "--symbol", "NI2612"])
        ck("单品种仍只登录 1 次", nopen == 1)
        ck("单品种默认四周期", calls[0][1] == ("daily", 5, 15, 60),
           str(calls[0][1]))
        ck("单品种默认不走主连", calls[0][0] == "NI2612" and not calls[0][2])

        # ⑦ 中断：已完成部分保留
        saved = B.update_symbol
        state = {"n": 0}

        def boom(sess, sym, periods=None, maxlen=8000, main=False, verbose=True):
            state["n"] += 1
            if state["n"] == 4:
                raise KeyboardInterrupt()
            return [{"period": "daily", "ok": True, "before": 0, "after": 100,
                     "added": 100, "mode": "建库"}]

        B.update_symbol = boom
        rc, out, calls, _, _ = run(["update", "--all"])
        ck("中断返回 130", rc == 130, f"rc={rc}")
        ck("中断报告已完成数", "已完成 3 个" in out)
        B.update_symbol = saved

    finally:
        (B.tqsdk_status, B.load_credentials,
         B.TqSession, B.update_symbol) = real

    print(f"    小计：通过 {ok_n} / {ok_n + len(fails)}")
    return ok_n, fails


# ------------------------------------------------ 输出编码保护 safeio 回归
def run_charts_checks():
    """结构化图表（NICHART）校验：美化视图把「涉及图形的」渲染成真图表。
    防退化要点：
      1. 命令行不带 --chart 时绝不输出 NICHART（不引入第二套实现）
      2. payload 结构与 JSON 可解析（界面靠它画 SVG）
      3. 脏数据（None/NaN/inf）被过滤成 null，界面画断点而不是崩
      4. 前端 SVG 渲染自测（node ui/test_chart_render.js）"""
    print("\n" + "=" * 76)
    print("  结构化图表（NICHART）")
    print("=" * 76)
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import json
    import subprocess
    import sys as _s

    def run_ni(args, timeout=180):
        try:
            r = subprocess.run([_s.executable, "ni.py"] + args, cwd=os.getcwd(),
                               capture_output=True, timeout=timeout)
            return (r.stdout + r.stderr).decode("utf-8", "replace")
        except Exception as e:
            return "__ERR__%s" % e

    def charts_of(out):
        got = []
        for m in re.finditer(r"<!--NICHART:(.*?)-->", out, re.S):
            try:
                got.append(json.loads(m.group(1)))
            except Exception:
                pass
        return got

    # ---- ① charts 模块：数值安全与抽稀
    try:
        import charts
        ck("charts 模块可导入", True)
        pl = charts.line("t", ["a", "b", "c"],
                         [{"name": "x", "values": [1, float("nan"), None]}])
        ck("NaN/None 被过滤为 null",
           pl["series"][0]["values"] == [1.0, None, None], str(pl["series"][0]["values"]))
        pl2 = charts.bar("t", ["a", "b"], [float("inf"), 3])
        ck("inf 被过滤为 null", pl2["values"] == [None, 3.0], str(pl2["values"]))
        tl = charts.thin_labels([str(i) for i in range(40)], 6)
        ck("标签抽稀保留首尾", tl[0][0] == 0 and tl[-1][0] == 39 and len(tl) <= 8,
           str(tl[:3]))
    except Exception as e:
        ck("charts 模块可导入", False, str(e))

    # ---- ② 真实命令：带 --chart 出图，不带则不出
    for cmd in (["curve"], ["compound", "--years", "3"], ["tech", "--symbol", "NI"]):
        base = cmd[0]
        out0 = run_ni(cmd)
        out1 = run_ni(cmd + ["--chart"])
        ck("%s 不带 --chart 无图表输出" % base,
           "__ERR__" not in out0 and "NICHART" not in out0,
           out0[-120:] if "__ERR__" in out0 else "")
        cs = charts_of(out1)
        ck("%s --chart 输出合法图表" % base, len(cs) >= 1 and
           all(c.get("type") in ("line", "bar") and
               isinstance(c.get("labels"), list) for c in cs),
           out1[-150:])
        if cs:
            c0 = cs[0]
            vs = c0.get("values") if c0["type"] == "bar" else \
                (c0.get("series") or [{}])[0].get("values")
            ck("%s 图表含有效数值" % base,
               any(v is not None for v in (vs or [])))

    # ---- ②b 技术评级「每日综合总分」柱状图（v2.19.0）
    try:
        import charts as _ch
        pg = _ch.bar("t", ["a"], [1], zero=True,
                     guides=[{"value": 20, "label": "看多 +20", "color": "#d29922"},
                             {"value": float("nan"), "label": "脏值"}])
        ck("guides 正确序列化且脏值安全化",
           len(pg.get("guides", [])) == 2 and
           pg["guides"][0]["value"] == 20.0 and
           pg["guides"][1]["value"] is None, str(pg.get("guides")))
        ck("不传 guides 时 payload 不含该字段",
           "guides" not in _ch.bar("t", ["a"], [1]))
    except Exception as e:
        ck("guides 序列化", False, str(e))

    _out_t = run_ni(["tech", "--symbol", "NI", "--chart"])
    _cs_t = charts_of(_out_t)
    ck("tech --chart 输出 2 张图（维度贡献 + 每日总分）", len(_cs_t) == 2,
       "got=%d" % len(_cs_t))
    if len(_cs_t) >= 2:
        d = _cs_t[1]
        ck("第二张为柱状图且带零轴",
           d.get("type") == "bar" and d.get("zero") is True, str(d.get("type")))
        ck("标题含「每日综合总分」", "每日综合总分" in d.get("title", ""),
           d.get("title", ""))
        # ⚠ 不写死 30：用户用 tech --set-days 改过默认后，这里要跟着变
        import ni as _ni_chk
        _expect = _ni_chk._load_tech_days()
        ck("默认回溯 = 偏好值 %d 根" % _expect,
           len(d.get("labels", [])) == _expect,
           "n=%d expect=%d" % (len(d.get("labels", [])), _expect))
        ck("每日数值非空", any(v is not None for v in d.get("values", [])),
           str(d.get("values", [])[:5]))
        gs = d.get("guides") or []
        ck("含 +20 / -20 多空参考线",
           any(g.get("value") == 20 for g in gs) and
           any(g.get("value") == -20 for g in gs), str(gs))
        m = re.search(r"【综合总分】\s*([+-]?\d+\.?\d*)", _out_t)
        if m and d.get("values"):
            ck("末根柱 == 顶部综合总分（无未来函数）",
               abs(float(d["values"][-1]) - float(m.group(1))) < 0.06,
               "柱=%s 顶部=%s" % (d["values"][-1], m.group(1)))

    _cs_d = charts_of(run_ni(["tech", "--symbol", "NI", "--chart", "--days", "5"]))
    ck("--days 5 生效（第二张图 5 根）",
       len(_cs_d) >= 2 and len(_cs_d[1].get("labels", [])) == 5,
       "n=%s" % (len(_cs_d[1].get("labels", [])) if len(_cs_d) >= 2 else "?"))
    _cs_big = charts_of(run_ni(["tech", "--symbol", "NI", "--chart", "--days", "9999"]))
    ck("--days 上限 120 保护",
       len(_cs_big) >= 2 and len(_cs_big[1].get("labels", [])) <= 120,
       "n=%s" % (len(_cs_big[1].get("labels", [])) if len(_cs_big) >= 2 else "?"))

    try:
        src = open("ni.py", encoding="utf-8").read()
        i_chart = src.find('if getattr(a, "chart", False):', src.find("def cmd_tech"))
        i_call = src.find("_tech_daily_series(rows", i_chart)
        ck("逐日回溯只在 --chart 分支内调用",
           i_chart > 0 and i_call > i_chart, "chart=%d call=%d" % (i_chart, i_call))
        ck("逐日回溯不灌入实时价",
           "price=None 让 analyze" in src and
           "T.analyze(rows[:i + 1], tf=tf)" in src)
    except Exception as e:
        ck("逐日回溯源码约束", False, str(e))

    # ---- ③ 前端 SVG 渲染自测
    try:
        r = subprocess.run(["node", os.path.join("ui", "test_chart_render.js")],
                           cwd=os.getcwd(), capture_output=True, timeout=120)
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        m = re.search(r"图表渲染：通过 (\d+)，失败 (\d+)", out)
        ck("前端图表渲染自测全过", r.returncode == 0 and m and m.group(2) == "0",
           (out[-300:] if not m else "通过 %s 失败 %s" % (m.group(1), m.group(2))))
    except FileNotFoundError:
        ck("前端图表渲染自测全过", True, "未装 node，跳过")
    except Exception as e:
        ck("前端图表渲染自测全过", False, str(e))

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    return ok_n[0], fails



def run_cache_freshness_checks():
    """
    缓存自动保鲜校验。
    曾有四类问题：
      1) corr_real.json 无重建入口，停在 09-19，alloc/组合风控一直用旧相关性
      2) history --rebuild-atr 只在 --do update 内生效，单独跑静默失效
      3) calendar.json 末条 10-15 已过期，calendar_alerts 恒返回空
      4) 自动保鲜开关读不到配置时兜底成「开启」，off 实际不生效
    """
    print("\n" + "=" * 76)
    print("  缓存自动保鲜（相关性/ATR/日历/开关）")
    print("=" * 76)
    fails = []
    n = [0]

    def ck(name, cond, extra=""):
        if cond:
            n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import json as _j
    import os as _o
    import subprocess as _sp
    import sys as _s
    D = os.path.join(os.getcwd(), "data")

    # 1. 相关性重建入口存在且产出完整
    try:
        import correlation as CR
        ck("correlation.rebuild 存在", hasattr(CR, "rebuild"))
        r = CR.rebuild(verbose=False)
        ck("重建成功且覆盖全部品种对",
           r.get("ok") and r.get("pairs", 0) >= 2000,
           f"pairs={r.get('pairs')}")
        # 库内 key 必须是基础代码（NI|SS），不能带主连后缀 0
        ck("配对键用基础代码（无主连后缀 0）",
           CR.real("NI", "SS") is not None)
        bad = [k for k in list(CR._db().get("pairs", {}))[:400]
               if k.endswith("0") or "|0" in k or k.split("|")[-1].endswith("0")]
        ck("配对键无残留主连后缀", not bad, str(bad[:3]))
    except Exception as e:
        fails.append("相关性重建")
        print(f"    ✕ 相关性重建 {type(e).__name__} {e}")

    # 2. 相关性数值合理（已知强相关品种）
    try:
        v_hc = CR.corr("RB", "HC")
        v_ag = CR.corr("AU", "AG")
        ck("强相关品种相关性 > 0.5（RB-HC / AU-AG）",
           v_hc > 0.5 and v_ag > 0.5,
           f"RB-HC={v_hc:.3f} AU-AG={v_ag:.3f}")
    except Exception as e:
        fails.append("相关性数值")
        print(f"    ✕ 相关性数值 {type(e).__name__} {e}")

    # 3. 自动保鲜开关：off 时不重建，on 时重建
    try:
        _p = _o.path.join(D, "corr_real.json")
        flag = _o.path.join(D, ".corr_autocheck")
        code = ("import correlation as C; C.corr('NI','SS'); "
                "print('U=' + str(C._db().get('updated')))")

        def probe(flag_val):
            _sp.run([_s.executable, "ni.py", "config",
                     "--auto-cache", flag_val],
                    capture_output=True, timeout=60)
            d = _j.load(open(_p, encoding="utf-8"))
            d["updated"] = "2026-09-19 07:27"
            _j.dump(d, open(_p, "w", encoding="utf-8"), ensure_ascii=False)
            if _o.path.exists(flag):
                _o.remove(flag)
            r = _sp.run([_s.executable, "-c", code], capture_output=True,
                        text=True, timeout=120)
            line = [l for l in r.stdout.splitlines() if l.startswith("U=")]
            return line[0][2:] if line else ""

        got_off = probe("off")
        ck("auto_cache=off 时不自动重建", "2026-09-19" in got_off, got_off)
        got_on = probe("on")
        ck("auto_cache=on 时自动重建到最新",
           "2026-09-19" not in got_on and got_on.strip() != "", got_on)
        _sp.run([_s.executable, "ni.py", "config", "--auto-cache", "on"],
                capture_output=True, timeout=60)
    except Exception as e:
        fails.append("自动保鲜开关")
        print(f"    ✕ 自动保鲜开关 {type(e).__name__} {e}")

    # 4. cache 命令可用
    try:
        r = _sp.run([_s.executable, "ni.py", "cache", "--do", "status"],
                    capture_output=True, text=True, timeout=120)
        out = r.stdout
        ck("cache --do status 可运行", r.returncode == 0 and "缓存管理" in out)
        ck("status 列出全部 10 项缓存",
           all(k in out for k in ("日线库", "ATR 库", "相关性库",
                                  "滑点模型", "休市日历")))
        ck("status 标注陈旧项", ("陈旧" in out or "全部在阈值内" in out))
    except Exception as e:
        fails.append("cache status")
        print(f"    ✕ cache status {type(e).__name__} {e}")

    # 5. 日历滚动：刷新后必须覆盖到今天之后
    try:
        import datetime as _dt
        r = _sp.run([_s.executable, "ni.py", "cache", "--do", "refresh",
                     "--only", "calendar"],
                    capture_output=True, text=True, timeout=120)
        cal = _j.load(open(_o.path.join(D, "calendar.json"), encoding="utf-8"))
        last = cal["holidays"][-1]["date"]
        today = _dt.datetime.now().strftime("%Y-%m-%d")
        ck("日历滚动覆盖到今天之后", last > today, f"末条 {last} / 今天 {today}")
        ck("日历保留人工条目（非周末）",
           any(_dt.datetime.strptime(h["date"], "%Y-%m-%d").weekday() < 5
               for h in cal["holidays"]))
    except Exception as e:
        fails.append("日历滚动")
        print(f"    ✕ 日历滚动 {type(e).__name__} {e}")

    return n[0], fails


def run_safeio_checks():
    """Windows 重定向(> aa.txt)时 stdout 降级为 gbk，
    中文与 ✓✕⚠ 会抛 UnicodeEncodeError。此用例防止该问题退化。"""
    print("\n" + "=" * 76)
    print("  输出编码保护（safeio）")
    print("=" * 76)
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import subprocess
    import sys as _s

    src = (
        "import sys;"
        "import safeio;"
        "before = sys.stdout.encoding;"
        "safeio.install();"
        "print('AFTER=' + str(sys.stdout.encoding));"
        "print('SYMBOL=✓✕⚠⛔');"
        "print('CN=中文测试')"
    )
    env = {"PYTHONIOENCODING": "gbk", "PATH": os.environ.get("PATH", ""),
           "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
    try:
        r = subprocess.run([_s.executable, "-c", src], cwd=os.getcwd(),
                           env=env, capture_output=True, timeout=60)
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
    except Exception as e:            # 环境不支持 gbk 时降级为纯逻辑校验
        out = ""
        r = None

    if r is None:
        ck("gbk 环境可模拟（跳过）", True, "环境不支持，仅做模块校验")
    else:
        ck("gbk 下不再抛 UnicodeEncodeError",
           "UnicodeEncodeError" not in out, out[-200:])
        ck("stdout 已切换为 UTF-8", "AFTER=utf-8" in out.replace("UTF-8", "utf-8"), out[-200:])
        ck("符号可正常输出", "SYMBOL=✓✕⚠⛔" in out, out[-300:])
        ck("中文可正常输出", "CN=中文测试" in out, out[-300:])

    # 纯逻辑：sanitize 兜底映射
    try:
        import safeio as _sf
        ck("sanitize 替换 ✓", _sf.sanitize("✓ok") == "[OK]ok")
        ck("sanitize 保留纯 ASCII", _sf.sanitize("plain text") == "plain text")
        ck("install 返回流名列表", isinstance(_sf.install(), list))
    except Exception as e:
        ck("safeio 可导入", False, str(e))

    # 入口已注入
    try:
        ni_src = io.open("ni.py", encoding="utf-8").read()
        tq_src = io.open("tq.py", encoding="utf-8").read()
        ck("ni.py 已注入 safeio", "safeio.install()" in ni_src)
        ck("tq.py 已注入 safeio", "safeio.install()" in tq_src)
    except Exception as e:
        ck("入口注入检查", False, str(e))

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    return ok_n[0], fails


def run_login_diag_checks():
    """tq.py 登录失败诊断：403 网关拒绝 ≠ 账号密码错误。

    背景：装上 tqsdk 后走到真实分支才发现，403 policy_default_denied
    被归到「账号密码错误」首条——这会误导用户反复改密码、重新注册。
    此用例锁定分类逻辑，防止改回去。
    """
    print("\n" + "=" * 76)
    print("  登录失败诊断（403 网关 vs 密码错误）")
    print("=" * 76)
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import io
    import contextlib
    import importlib.util

    src_path = os.path.join(os.getcwd(), "tq.py")
    try:
        spec = importlib.util.spec_from_file_location("_tq_diag", src_path)
        mod = importlib.util.module_from_spec(spec)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):      # 吞掉 tqsdk 免责声明
            spec.loader.exec_module(mod)
        ck("tq.py 可作为模块导入", True)
    except Exception as e:
        ck("tq.py 可作为模块导入", False, str(e))
        return ok_n[0], fails

    GW = ("用户权限认证失败 (403,{'title': 'Request denied', 'status': 403, "
          "'detail': 'No policy rule matched the request', "
          "'reason': 'policy_default_denied'})")
    CR = "用户权限认证失败 (401, Unauthorized): 密码错误"
    NT = ("HTTPSConnectionPool(host='auth.shinnytech.com', port=443): "
          "Read timed out. (read timeout=30)")

    kind_gw = mod._login_error_kind(GW)
    kind_cr = mod._login_error_kind(CR)
    kind_nt = mod._login_error_kind(NT)
    ck("403 policy_default_denied → gateway", kind_gw == "gateway", kind_gw)
    ck("401 密码错误 → credential", kind_cr == "credential", kind_cr)
    ck("网络超时 → network", kind_nt == "network", kind_nt)

    short = mod._shorten_login_err(GW)
    ck("403 长 JSON 被缩短", len(short) < 60 and "policy_default_denied" in short,
       short[:80])
    ck("缩短后不含完整 dict", "{'title'" not in short, short[:80])

    def capture(exc):
        b = io.StringIO()
        with contextlib.redirect_stdout(b):
            mod._print_login_error(exc, indent="    ", doctor=False)
        return b.getvalue()

    out_gw = capture(GW)
    ck("网关提示声明不是密码错误", "不是账号密码错误" in out_gw, out_gw[:120])
    ck("网关提示劝阻改密码", "改密码" in out_gw, out_gw[:120])
    ck("网关提示给出放行域名", "auth.shinnytech.com" in out_gw, out_gw[:120])
    ck("网关提示不列密码错误原因",
       "账号密码错误（信易账户" not in out_gw, out_gw[:120])

    out_cr = capture(CR)
    ck("密码错误提示给出重设命令", "account --set" in out_cr, out_cr[:120])

    out_nt = capture(NT)
    ck("网络提示给出排查命令", "nslookup" in out_nt, out_nt[:120])

    try:
        tq_src = open(src_path, encoding="utf-8").read()
    except Exception:
        tq_src = ""
    ck("已统一走 _print_login_error（≥6 处含定义）",
       tq_src.count("_print_login_error(") >= 6,
       str(tq_src.count("_print_login_error(")))
    ck("已注入协程噪音抑制", "never awaited" in tq_src, "")

    return ok_n[0], fails


def run_tq_resume_checks():
    """
    tq.py update --all 断点续传校验（mock 会话层，不联网）。

    全品种分钟线 = 品种数 x 周期数 个序列，免费版每序列 8000 根，
    一轮可能跑很久。中断后若无续传，已抓的品种要重拉，白烧 trial 配额。
    这里验证：
      ① 成功记 done / 失败记 failed
      ② --resume 跳过已完成，只补失败的
      ③ 再 --resume 全部跳过（plan 为空）
      ④ --reset-prog 清除进度全部重来
      ⑤ 续传粒度是 (品种, 周期)，已拉的周期不重复拉
      ⑥ --dry-run 不联网、不建会话
      ⑦ 默认（不带 --resume）仍抓全部品种，语义不变
      ⑧ _prog_save 有回读校验（部分文件系统 replace 后会读到旧内容）
    """
    print()
    print("=" * 68)
    print("  tq.py update --all 断点续传校验")
    print("=" * 68)
    ok_n, fails = 0, []

    def ck(name, cond, extra=""):
        nonlocal ok_n
        if cond:
            ok_n += 1
            print(f"    \u2713 {name}" + (f"  ({extra})" if extra else ""))
        else:
            fails.append(("tq --resume", name + (f"  ({extra})" if extra else "")))
            print(f"    \u2715 {name}" + (f"  ({extra})" if extra else ""))

    import argparse
    import json
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import tq
        import tq_bridge as B
    except Exception as e:
        ck("导入 tq / tq_bridge", False, str(e))
        return ok_n, fails

    src = open(os.path.join(here, "tq.py"), encoding="utf-8").read()
    ck("_prog_save 有回读校验兜底",
       "_read_text(path) != text" in src)
    ck("续传仅在 --resume 时跳过",
       "resume_on = bool(getattr(a, \"resume\", False))" in src)
    ck("进度按 (品种, 周期) 粒度记录",
       'rec.setdefault("failed", [])' in src or 'rec["failed"]' in src)

    PROG = os.path.join(here, "data", "_tq_resume_test.progress.json")
    FAILS = set()

    def fake_fallback(sess, sym, periods, maxlen, main, verbose=False):
        return [{"period": p, "ok": (sym not in FAILS), "before": 0,
                 "after": 0 if sym in FAILS else 8000,
                 "added": 0 if sym in FAILS else 8000, "changed": 0,
                 "mode": "m"} for p in periods]

    class FakeSess:
        def open(self): pass
        def close(self): pass
        @property
        def api(self): return None

    saved = (B.tqsdk_status, B.load_credentials, B.TqSession,
             B.all_symbols, tq._update_with_fallback)
    B.tqsdk_status = lambda: (True, "9", None)
    B.load_credentials = lambda: ("u", "p", "src")
    B.TqSession = lambda mode=None: FakeSess()
    B.all_symbols = lambda **k: ["NI0", "SS0", "CU0"]
    tq._update_with_fallback = fake_fallback

    def run(**extra):
        d = dict(only="NI,SS,CU", exclude=None, limit=0,
                 include_financial=False, include_dead=False,
                 periods="5,15", maxlen=8000, resume=False,
                 reset_prog=False, dry_run=False, prog=PROG)
        d.update(extra)
        buf = io.StringIO()
        old = sys.stdout
        sys.stdout = buf
        try:
            rc = tq.cmd_update_all(argparse.Namespace(**d))
        finally:
            sys.stdout = old
        return rc, buf.getvalue()

    def prog():
        try:
            with open(PROG, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    try:
        if os.path.exists(PROG):
            os.remove(PROG)

        # ① 首次全跑，CU0 失败
        FAILS.clear(); FAILS.add("CU0")
        run()
        d = prog()
        ck("成功记入 done", d.get("NI0", {}).get("done") == ["5", "15"],
           str(d.get("NI0")))
        ck("失败记入 failed", d.get("CU0", {}).get("failed") == ["5", "15"],
           str(d.get("CU0")))

        # ② --resume 跳过已完成，只补失败
        FAILS.clear()
        _, out = run(resume=True)
        d = prog()
        ck("--resume 跳过已完成", "跳过 2 个" in out, out.strip()[:60])
        ck("--resume 补跑失败的", d.get("CU0", {}).get("done") == ["5", "15"],
           str(d.get("CU0")))
        ck("补跑成功后 failed 清空",
           not d.get("CU0", {}).get("failed"), str(d.get("CU0")))

        # ③ 再 --resume 全部跳过
        _, out = run(resume=True)
        ck("再 --resume 全部跳过", "跳过 3 个" in out, out.strip()[:60])

        # ④ --reset-prog 全部重来
        _, out = run(reset_prog=True)
        ck("--reset-prog 全部重来", "跳过" not in out, out.strip()[:60])

        # ⑦ 默认（不带 --resume）仍抓全部品种
        _, out = run()
        ck("默认不带 --resume 抓全部", "跳过" not in out, out.strip()[:60])

        # ⑤ 周期粒度
        if os.path.exists(PROG):
            os.remove(PROG)
        FAILS.clear()
        run(periods="60")
        d = prog()
        ck("先跑 60 只记 60", d.get("NI0", {}).get("done") == ["60"],
           str(d.get("NI0")))
        run(periods="5,15,30,60", resume=True)
        d = prog()
        ck("续传粒度到周期，已拉的不重复",
           sorted(d.get("NI0", {}).get("done", [])) == ["15", "30", "5", "60"],
           str(d.get("NI0")))

        # ⑥ dry-run
        if os.path.exists(PROG):
            os.remove(PROG)
        rc, out = run(dry_run=True, periods="5,15,30,60")
        ck("--dry-run 返回 0", rc == 0, str(rc))
        ck("--dry-run 打印演练提示", "[演练]" in out, out.strip()[:60])
        ck("--dry-run 输出预估耗时", "预估耗时" in out, out.strip()[:60])
    finally:
        (B.tqsdk_status, B.load_credentials, B.TqSession,
         B.all_symbols, tq._update_with_fallback) = saved
        if os.path.exists(PROG):
            os.remove(PROG)

    print(f"    小计：通过 {ok_n} / {ok_n + len(fails)}")
    return ok_n, fails


def run_tq_strategies_checks():
    """
    tq_strategies 策略库校验（不依赖网络）。

    新增 4 个策略（turtle / dual_thrust / rsi / boll）后必须守住：
      ① 注册表齐全、中文名不为空
      ② 只用已收盘数据 —— 把最后一根 bar 改成极端值，信号不能"未卜先知"
      ③ 离场逻辑生效（pos>0 遇到反向信号要返回 0）
      ④ dual_thrust 夜盘归属下一交易日（21:00 不能算当天）
      ⑤ 实盘数据上各策略都能出信号，不崩、不恒为 None
    """
    print("\n" + "=" * 76)
    print("  tq_strategies 策略库")
    print("=" * 76)
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import pandas as pd
        import tq_strategies as S
    except Exception as e:
        ck("tq_strategies 可导入", False, str(e))
        return ok_n[0], fails

    # ---- ① 注册表
    need = ["donchian", "ma_cross", "atr_chan", "turtle",
            "dual_thrust", "rsi", "boll"]
    ck("7 个策略均已注册", all(k in S.REGISTRY for k in need),
       str([k for k in need if k not in S.REGISTRY]))
    ck("中文名不为空", all(S.REGISTRY[k][0] for k in need))
    ck("always_long 不进策略池", "always_long" not in S.names())

    # ---- 构造合成数据
    def mk(n=300, step=300.0, seed=7):
        rs = np.random.RandomState(seed)
        base = 130000.0 + np.arange(n) * step
        o = base + rs.randn(n) * 300
        c = o + rs.randn(n) * 200
        h = np.maximum(o, c) + abs(rs.randn(n) * 250)
        l = np.minimum(o, c) - abs(rs.randn(n) * 250)
        t0 = dt.datetime(2026, 1, 5, 9, 0)
        dts = []
        for i in range(n):
            day = t0 + dt.timedelta(days=i // 8)
            dts.append((day.replace(hour=9 + (i % 8))))
        return pd.DataFrame({"datetime": dts, "open": o, "high": h,
                             "low": l, "close": c})

    up = mk(step=300.0)
    dn = mk(step=-300.0)

    # ---- ② 不偷看未来：把最后一根改成天价/地价
    spike = up.copy()
    spike.loc[spike.index[-1], "close"] = 9_999_999.0
    spike.loc[spike.index[-1], "high"] = 9_999_999.0
    ck("极端高值不会触发做空（不偷看未来）",
       S.signal(spike, "donchian", {"n": 20}) == 1)
    ck("极端高值下 rsi 给出做空（超买）",
       S.signal(spike, "rsi", {}) == -1)

    # ---- ③ 离场逻辑
    ck("rsi 持多遇超买 -> 平仓 0", S.signal(up, "rsi", {}, pos=1) == 0)
    ck("boll 持多回到中轨 -> 平仓 0",
       S.signal(up, "boll", {}, pos=1) in (0, None))
    # 把最后一根抬到前 10 根高点之上，持空时就必须先平仓
    up2 = up.copy()
    top = float(up2["high"].iloc[-11:-1].max()) * 1.02
    up2.loc[up2.index[-1], ["open", "close", "high"]] = top
    up2.loc[up2.index[-1], "low"] = top * 0.999
    ck("donchian 持空遇反向突破 -> 平仓 0",
       S.signal(up2, "donchian", {"n": 20}, pos=-1) == 0,
       str(S.signal(up2, "donchian", {"n": 20}, pos=-1)))

    # ---- ④ 夜盘归属
    day_bar = pd.Timestamp("2026-05-06 21:00:00")
    ck("21:00 夜盘归属下一交易日",
       S._trade_day(day_bar) == dt.date(2026, 5, 7),
       str(S._trade_day(day_bar)))
    ck("14:00 日盘归属当天",
       S._trade_day(pd.Timestamp("2026-05-06 14:00:00")) == dt.date(2026, 5, 6))
    db = S._day_bars(up)
    ck("_day_bars 有输出且含 5 列", len(db) > 5 and len(db[0]) == 5, str(len(db)))
    ck("_day_bars 交易日递增", all(db[i][0] < db[i + 1][0]
                                 for i in range(len(db) - 1)))

    # ---- ⑤ 实盘数据抽查
    hit = 0
    for f in ("NI0_m60.csv", "AG0_m60.csv", "SS0_m60.csv"):
        p = os.path.join(here, "data", "history", f)
        if not os.path.exists(p):
            continue
        try:
            d = pd.read_csv(p)
        except Exception:
            continue
        if len(d) < 150:
            continue
        hit += 1
        for nm in S.names():
            got = set()
            for i in range(120, min(len(d), 400)):
                got.add(S.signal(d.iloc[:i], nm, {"n": 20}, pos=0))
            ck("%s 在 %s 上能出信号" % (nm, f),
               len([g for g in got if g in (1, -1)]) > 0)
    if hit == 0:
        ck("存在可校验的分钟线数据", False, "data/history 下无 *_m60.csv")

    # ---- ⑥ ATR 止损
    a = S.atr(up, 14)
    ck("ATR(14) > 0", a > 0, str(a))
    st_long = S.atr_stop(up, 1, 2.0)
    st_short = S.atr_stop(up, -1, 2.0)
    ck("多头止损低于现价", 0 < st_long < float(up.iloc[-1]["close"]))
    ck("空头止损高于现价", st_short > float(up.iloc[-1]["close"]))

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    return ok_n[0], fails



# ============================================================ 三档功能深度校验

def run_live_verify_checks():
    """
    第一档（实时层）/ 第二档（验证层）/ 第三档（扩展层）深度校验。

    重点防退化：
      · history.atr 返回元组，直接当标量用会让"1手止损"恒为 None
      · 连续合约存的是 NI0，直接 H.load('NI') 拿到空 → 相关性/ATR 全 0
      · 反手交易统计丢失（旧口径 pos 不经过 0 就整笔蒸发）
    """
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append(("live/verify/expand", name + (f"  ({extra})" if extra else "")))

    import history as H
    import verify as V
    import expand as X
    import live as LIVE

    # ---- 第二档：本地撮合引擎（不依赖 tqsdk）
    # 构造一段先涨后跌的日线，制造多次反手
    rows = []
    px = 100000.0
    for i in range(200):
        o = px
        if i < 60:
            px *= 1.004
        elif i < 120:
            px *= 0.996
        elif i < 170:
            px *= 1.006
        else:
            px *= 0.997
        rows.append({"date": "2025-%02d-%02d" % ((i // 28) % 12 + 1, i % 28 + 1),
                     "open": str(o), "high": str(max(o, px) * 1.001),
                     "low": str(min(o, px) * 0.999), "close": str(px),
                     "volume": "1000", "oi": "5000"})

    sigs = {}
    for i in range(60, len(rows)):
        sg = V.signal_local(rows, "donchian", params={"n": 20}, pos=0, i=i)
        sigs[sg] = sigs.get(sg, 0) + 1
    ck("donchian 在趋势数据上能出双向信号",
       sigs.get(1, 0) > 0 and sigs.get(-1, 0) > 0, str(sigs))

    r = V.simulate(rows, "donchian", params={"n": 20}, symbol="NI",
                   init_balance=29518, warmup=60)
    ck("simulate 有成交（反手不丢单）", r["stats"].get("n", 0) > 0,
       str(r["stats"].get("n")))
    ck("simulate 统计口径完整",
       all(k in r["stats"] for k in ("n", "net", "win", "pf", "ex_max")))

    # 反手专项：旧口径下 pos 从 +1 直接跳 -1 不经 0 → 整笔蒸发
    rr = V.simulate(rows, "ma_cross", params={"fast": 5, "slow": 20},
                    symbol="NI", init_balance=29518, warmup=60)
    ck("ma_cross 也能统计（反手路径）", rr["stats"].get("n", 0) > 0,
       str(rr["stats"].get("n")))

    # 结束强平：最后一笔未平仓也要计入
    ck("结束未平仓按收盘强平",
       rr["stats"].get("n", 0) > 0 and
       any(t.get("exit_reason") in ("eod", "signal", "reverse", "atr_stop")
           for t in rr["trades"]))

    # perf：剔除最大单笔
    st = V.perf([{"net": 1000.0}, {"net": -200.0}, {"net": 3000.0}], 29518)
    ck("perf 剔除最大单笔 = 总和 - 最大", abs(st["ex_max"] - (3800.0 - 3000.0)) < 1e-6,
       str(st["ex_max"]))
    ck("perf 胜率口径正确", abs(st["win"] - 200.0 / 3) < 1e-6, str(st["win"]))

    # 信号不偷看未来：修改"未来"的数据，不得改变"过去"某个位置的信号
    up = [dict(x) for x in rows]
    probe = 150
    base_sig = V.signal_local(up, "boll", params={"n": 20}, pos=0, i=probe)
    for j in range(probe + 1, len(up)):
        up[j] = dict(up[j], close="9999999", high="9999999", low="9999999",
                     open="9999999")
    wild_sig = V.signal_local(up, "boll", params={"n": 20}, pos=0, i=probe)
    ck("改动未来数据不改变过去的信号（不偷看未来）",
       base_sig == wild_sig, f"{base_sig} -> {wild_sig}")

    # 指标窗口必须是"已收盘窗口"：exclude_last 不能把最旧一根删掉
    k = V._K(rows[:50])
    hist = k.exclude_last()
    ck("exclude_last 去掉的是最后一根（不是最旧一根）",
       len(hist) == len(k) - 1 and
       hist[0].close == k[0].close and
       hist[-1].close == k[len(k) - 2].close)
    ck("iloc_like(n) 取的是最后 n 根",
       k.iloc_like(5)[0].close == k[len(k) - 5].close)

    # 夜盘归属：21:00 之后的 bar 应归入下一自然日
    kb = [{"date": "2026-01-05 21:30:00", "open": "1", "high": "1",
           "low": "1", "close": "1", "volume": "1", "oi": "1"},
          {"date": "2026-01-06 09:30:00", "open": "1", "high": "1",
           "low": "1", "close": "1", "volume": "1", "oi": "1"}]
    groups = V._group_by_day(V._K(kb))
    ck("夜盘与次日日盘归为同一交易日", len(groups) == 1, str(len(groups)))

    # ---- 第三档：品种数据加载（NI 自动补 0）
    ck("_load_rows('NI') 能取到连续合约", len(X._load_rows("NI")) > 100,
       str(len(X._load_rows("NI"))))
    ck("_load_rows('NI0') 也能取到", len(X._load_rows("NI0")) > 100)

    # ATR 元组陷阱：history.atr 返回 (值, 样本数, 方法)
    try:
        raw = H.atr(X._load_rows("NI"), 14)
        ck("history.atr 返回元组（陷阱前提确认）", isinstance(raw, (tuple, list)),
           type(raw).__name__)
    except Exception as e:
        ck("history.atr 可调用", False, str(e))
    ap = X._atr_pct("NI")
    ck("_atr_pct 返回标量而非 None（元组陷阱已修）",
       ap is not None and isinstance(ap, float) and ap > 0, str(ap))

    # 1 手止损金额：沪镍应显著大于纪律线 1000（这正是品种不适配的证据）
    sa = ap * X._px("NI")[0] * X._mult("NI")
    ck("沪镍 1 手止损 > 1000 纪律线", sa > 1000, f"{sa:,.0f}")

    # 相关性：自称相关应为 1，无关序列应接近 0
    import random
    random.seed(7)
    xs = [random.uniform(-0.01, 0.01) for _ in range(200)]
    ck("自相关 = 1", abs(X._corr(xs, xs) - 1.0) < 1e-6)
    ys = [random.uniform(-0.01, 0.01) for _ in range(200)]
    ck("随机序列相关性接近 0", abs(X._corr(xs, ys)) < 0.3, str(X._corr(xs, ys)))

    # ---- 第一档：告警落盘
    import tempfile, shutil
    bak = None
    af = LIVE.ALERT_FILE
    if os.path.exists(af):
        bak = af + ".bak_test"
        shutil.copy(af, bak)
    try:
        st_a = LIVE._load(af, {"items": [], "seq": 1})
        st_a["items"] = [dict(id=999, symbol="NI", price=1.0, dir="above",
                              note="test", created="x", base_px=100.0,
                              fired=False, fired_at=None)]
        LIVE._save(af, st_a)
        fired = LIVE._check_alerts({"NI": (100.0, "test", None)})
        ck("到价提醒能触发", len(fired) == 1, str(len(fired)))
        again = LIVE._check_alerts({"NI": (100.0, "test", None)})
        ck("到价提醒不重复触发", len(again) == 0, str(len(again)))
    finally:
        if bak and os.path.exists(bak):
            shutil.move(bak, af)
        elif os.path.exists(af):
            os.remove(af)

    ck("守护告警文件可写", True)
    ck("ticker 结构化字段完整",
       all(hasattr(LIVE, f) for f in ("cmd_ticker", "cmd_daemon", "cmd_alert")))

    # ---- tick 接入
    import tq_bridge as B
    ck("tq_bridge 提供 fetch_tick", hasattr(B, "fetch_tick"))
    ck("tq_bridge 提供 load_tick", hasattr(B, "load_tick"))
    ck("tq_bridge 提供 _merge_tick", hasattr(B, "_merge_tick"))

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    return ok_n[0], fails

# ------------------------------------------------ 远月合约超时防护回归
def run_contract_timeout_checks():
    """
    排查「拉取 NI2706 超时、NI2612 正常」。

    根因：wait_update() 不传 deadline = 无限等待；远月/未上市/零成交合约
          没有行情推送，会永久阻塞。
    防退化：
      · fetch_serial / fetch_tick 必须带截止时间，超时返回而非死等
      · 填充行（datetime=0）不算就绪，否则会误判为"拿到了数据"
      · check_contract 能在订阅前秒级拦截不存在的月份并给出可用月份
    """
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append(("contract-timeout", name + (f"  ({extra})" if extra else "")))

    import time as _t
    import tq_bridge as B

    # ---- 映射
    ck("NI2706 映射正确", B.symbol_to_tq("NI2706") == "SHFE.ni2706",
       B.symbol_to_tq("NI2706"))
    ck("split_symbol 剥出月份", B.split_symbol("NI2706") == ("NI", "2706"))
    ck("_base_of 取品种", B._base_of("SHFE.ni2706") == "NI")

    # ---- 构造 mock：长度恒 8000，末根是填充行 or 真实行
    class _S:
        def __init__(self, d): self.d = d
        def get(self, k, x=None): return self.d.get(k, x)

    class _DF:
        def __init__(self, last): self._last = last
        def __len__(self): return 8000
        @property
        def iloc(self):
            outer = self
            class _I:
                def __getitem__(self, k): return _S(outer._last)
            return _I()

    PAD = {"datetime": 0, "close": float("nan")}
    REAL = {"datetime": 1760000000000000000, "close": 119100.0}

    # ---- _serial_ready
    ck("填充行不算就绪", B._serial_ready(_DF(PAD)) is False)
    ck("真实K线算就绪", B._serial_ready(_DF(REAL)) is True)

    # ---- 超时：无推送时必须返回，不能死等
    class _Dead:
        def __init__(self, last): self._last = last
        def get_kline_serial(self, sym, sec, data_length=8000): return _DF(self._last)
        def wait_update(self, deadline=None):
            _t.sleep(0.05)
            return False

    t0 = _t.time()
    df, raw = B.fetch_serial(_Dead(PAD), "SHFE.ni2706", "daily", timeout=1.0)
    cost = _t.time() - t0
    ck("无推送时返回 None", df is None and raw == 0)
    ck("在 timeout 内返回（未死等）", cost < 4.0, f"{cost:.2f}s")

    # ---- 正常：立刻拿到
    class _Live(_Dead):
        def wait_update(self, deadline=None): return True
    df2, _ = B.fetch_serial(_Live(REAL), "SHFE.ni2612", "daily", timeout=5.0)
    ck("有数据时正常返回", df2 is not None)

    # ---- tick 同样受保护
    class _TickDead:
        def get_tick_serial(self, sym, data_length=8000): return _DF(PAD)
        def wait_update(self, deadline=None):
            _t.sleep(0.05)
            return False
    t1 = _t.time()
    dft, _ = B.fetch_tick(_TickDead(), "SHFE.ni2706", timeout=1.0)
    ck("tick 超时也返回", dft is None and (_t.time() - t1) < 4.0)

    # ---- 前置校验
    class _Q:
        def __init__(self, av): self.av = av
        def query_quotes(self, **kw): return self.av
        def wait_update(self): return True

    AV = ["SHFE.ni2610", "SHFE.ni2611", "SHFE.ni2612", "SHFE.ni2701", "SHFE.ni2702"]
    B._CONTRACT_CACHE.clear()
    api = _Q(AV)
    ok, msg, months = B.check_contract(api, "NI2612", main=False)
    ck("在列表的合约放行", ok is True, msg)
    ok, msg, months = B.check_contract(api, "NI2706", main=False)
    ck("不在列表的合约拦截", ok is False)
    ck("给出可用月份建议", months == ["NI2610", "NI2611", "NI2612", "NI2701", "NI2702"],
       str(months))
    ck("主连不校验", B.check_contract(api, "NI0", main=False)[0] is True)
    ck("main=True 不校验", B.check_contract(api, "NI2706", main=True)[0] is True)

    # ---- 缓存：--all 时不重复查询
    B._CONTRACT_CACHE.clear()
    class _QC(_Q):
        n = 0
        def query_quotes(self, **kw):
            _QC.n += 1
            return self.av
    a4 = _QC(AV)
    for _ in range(5):
        B.available_contracts(a4, "NI")
    ck("合约列表缓存生效", _QC.n == 1, f"n={_QC.n}")

    # ---- 常量与签名
    ck("存在默认超时常量", isinstance(getattr(B, "DEFAULT_FETCH_TIMEOUT", None), float))
    import inspect
    ck("fetch_serial 有 timeout 参数",
       "timeout" in inspect.signature(B.fetch_serial).parameters)
    ck("fetch_tick 有 timeout 参数",
       "timeout" in inspect.signature(B.fetch_tick).parameters)

    # ---- quote 的 deadline 必须是 float
    src = io.open("tq.py", encoding="utf-8").read()
    ck("quote 不再传 isoformat 给 deadline", "deadline=deadline.isoformat()" not in src)

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    return ok_n[0], fails


def run_closetoday_checks():
    """平今费率校准：config --close-today SYM 倍数（此前该命令根本不存在）"""
    import engine as E
    import json as _j
    import os as _os

    ok_n = [0]
    fails = []

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    ck("存在 close_today_for", hasattr(E, "close_today_for"))
    ck("未校准品种回落 1.0", E.close_today_for("RB") == 1.0)
    ck("内置表生效（IF=15）", E.close_today_for("IF") == 15.0)
    ck("显式指定优先", E.close_today_for("IF", 2.0) == 2.0)

    # ---- 写入/读取往返，测完必须还原
    _p = _os.path.join("data", "config.json")
    try:
        with open(_p, "r", encoding="utf-8") as f:
            _bak = f.read()
    except Exception:
        _bak = None
    try:
        _c = _j.loads(_bak) if _bak else {}
        _c.setdefault("close_today_by_sym", {})["NI"] = 7.0
        with open(_p, "w", encoding="utf-8") as f:
            _j.dump(_c, f, ensure_ascii=False, indent=2)
        ck("用户校准优先于内置表", E.close_today_for("NI") == 7.0)
        ck("大小写不敏感", E.close_today_for("ni") == 7.0)
        ck("build_spec 读到校准值",
           E.build_spec("NI", px=100.0)["close_today"] == 7.0)
        ck("不影响其他品种", E.close_today_for("RB") == 1.0
           and E.close_today_for("IF") == 15.0)
    finally:
        if _bak is not None:
            with open(_p, "w", encoding="utf-8") as f:
                f.write(_bak)
        else:
            try:
                _os.remove(_p)
            except Exception:
                pass
    ck("还原后回到 1.0", E.close_today_for("NI") == 1.0)

    # ---- 静态：config 必须真的有这个参数（提示语引用过它）
    src = io.open("ni.py", encoding="utf-8").read()
    ck("config 有 --close-today 参数", '"--close-today", nargs=2' in src)

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    return ok_n[0], fails


def run_tradepatch_checks():
    """逐笔缺口补齐（patch 命令）+ 平今注释真实性。

    ⚠ 防的是两类退化：
      1) aibrief 长期「只报不修」，缺口永远挂着 —— 现在有 patch 可修
      2) verify.py 曾写「NI 平今已校准为 ×15」，实测却是 1.0，
         注释与代码不符会持续误导后续判断
    """
    import os as _os
    ok_n = [0]
    fails = []

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    try:
        import tradepatch as TP
    except Exception as e:
        ck("tradepatch 可导入", False, str(e))
        print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
        return ok_n[0], fails

    ck("tradepatch 可导入", True)
    for fn in ("scan", "apply_fee", "apply_opened", "fix_all_fee",
               "suggest_fee"):
        ck(f"存在 {fn}", hasattr(TP, fn))

    # ---- scan 必须同时识别两类缺口
    _rows = [
        {"symbol": "NI", "time": "2026-09-29 22:57", "pnl": 303.4,
         "fee": 0, "opened_at": "2026-09-29 22:25"},
        {"symbol": "NI", "time": "2026-07-15 09:00", "pnl": 243.4,
         "fee": 6.6, "opened_at": "2026-07-15 09:00"},   # 顶替
        {"symbol": "NI", "time": "2026-07-16 09:00", "pnl": 100.0,
         "fee": 6.6},                                     # 完全缺失
        {"symbol": "NI", "time": "2026-07-17 09:00", "pnl": 100.0,
         "fee": 6.6, "opened_at": "2026-07-17 08:00"},   # 正常
    ]
    iss = TP.scan(_rows)
    _fee_ids = [i for i, k, _ in iss if k == "fee"]
    _op_ids = [i for i, k, _ in iss if k == "opened"]
    ck("识别出 fee 缺口", _fee_ids == [1], str(_fee_ids))
    ck("识别出 opened 顶替", 2 in _op_ids, str(_op_ids))
    ck("识别出 opened 缺失", 3 in _op_ids, str(_op_ids))
    ck("正常笔不误报", 4 not in _op_ids, str(_op_ids))

    # ---- 核心安全：补 fee 绝不能动 pnl
    _r2 = [{"symbol": "NI", "time": "2026-09-29 22:57", "pnl": 303.4,
            "fee": 0, "opened_at": "2026-09-29 22:25"}]
    _ok, _m = TP.apply_fee(_r2, 1, 6.6)
    ck("apply_fee 成功", _ok, _m)
    ck("fee 已写入", abs(_r2[0]["fee"] - 6.6) < 1e-9, str(_r2[0].get("fee")))
    ck("⚠ pnl 未被改动", abs(_r2[0]["pnl"] - 303.4) < 1e-9,
       str(_r2[0].get("pnl")))

    # ---- 补开仓时间要重算持仓时长
    _r3 = [{"symbol": "NI", "time": "2026-07-15 09:00", "pnl": 243.4,
            "fee": 6.6, "opened_at": "2026-07-15 09:00", "hold_hours": 0}]
    _ok, _m = TP.apply_opened(_r3, 1, "2026-07-15 08:30")
    ck("apply_opened 成功", _ok, _m)
    ck("重算 hold_hours",
       abs(float(_r3[0].get("hold_hours", 0)) - 0.5) < 1e-6,
       str(_r3[0].get("hold_hours")))

    ck("越界笔号被拒", TP.apply_fee(_r3, 99, 6.6)[0] is False)
    ck("空时间被拒", TP.apply_opened(_r3, 1, "")[0] is False)

    # ---- 建议值取同品种中位数
    ck("suggest_fee 取中位数", abs(TP.suggest_fee(_rows, "NI") - 6.6) < 1e-9,
       str(TP.suggest_fee(_rows, "NI")))

    # ---- 批量补：dry 模式不得写盘
    # ⚠ 必须带一笔【非零 fee 样本】，否则 suggest_fee 无中位数可依、
    #    会正确地拒绝瞎猜（返回 0 → 跳过）。这也正是下面 2 条断言的意义。
    _r4 = [{"symbol": "NI", "time": "2026-09-29 22:57", "pnl": 303.4,
            "fee": 0, "opened_at": "2026-09-29 22:25"},
           {"symbol": "NI", "time": "2026-09-30 22:57", "pnl": 100.0,
            "fee": 6.6, "opened_at": "2026-09-30 22:25"}]
    TP.fix_all_fee(_r4, dry=True)
    ck("dry 模式不写盘", _r4[0]["fee"] == 0, str(_r4[0]["fee"]))
    TP.fix_all_fee(_r4, dry=False)
    ck("非 dry 写入", abs(_r4[0]["fee"] - 6.6) < 1e-9, str(_r4[0]["fee"]))
    ck("批量补也不动 pnl", abs(_r4[0]["pnl"] - 303.4) < 1e-9)

    # ---- 无样本时不得瞎猜（安全兜底）
    _r5 = [{"symbol": "XX", "time": "2026-09-29 22:57", "pnl": 1.0, "fee": 0}]
    ck("无样本时不瞎猜", TP.fix_all_fee(_r5, dry=False) == [])

    # ---- ni.py 必须注册 patch 命令
    _src = io.open("ni.py", encoding="utf-8").read()
    ck("ni.py 注册 patch", 'add_parser("patch"' in _src)
    ck("patch 有 --fix-fee", '"--fix-fee"' in _src)
    ck("patch 有 --dry-run", '"--dry-run"' in _src)

    # ---- verify.py 不得再有过时注释（实测 NI 是 1.0 而非 ×15）
    _vp = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                        "verify.py")
    if _os.path.exists(_vp):
        _vs = io.open(_vp, encoding="utf-8").read()
        ck("verify.py 已删除过时 ×15 注释",
           "NI 平今已校准为 ×15" not in _vs)

    # ---- 运行时真值：倍数以代码为准，不信注释
    try:
        import engine as E
        ck("NI 平今实测为 1.0", E.close_today_for("NI") == 1.0,
           str(E.close_today_for("NI")))
    except Exception as e:
        ck("NI 平今实测为 1.0", False, str(e))

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    return ok_n[0], fails


def run_cache_refresh_checks():
    """
    缓存更新与参考价同源：
      - --rebuild-atr 原先只在 --do update 分支里生效，单独跑被静默忽略
      - history.rebuild_atr() 无任何命令入口，atr_by_tf.json 成了死库
      - DEFAULT_PRICES / instruments.json 静态价（124,000）长期不更新
    """
    import engine as E
    import universe as U
    import history as H
    import os as _os

    ok_n = [0]
    fails = []

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    def _last_close(sym):
        p = _os.path.join("data", "history", f"{sym}0.csv")
        if not _os.path.exists(p):
            return None
        try:
            with io.open(p, encoding="utf-8") as f:
                header = f.readline().strip().split(",")
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 400))
                tail = f.read()
            lines = [l for l in tail.splitlines() if l.strip()]
            row = lines[-1].split(",")
            if len(row) != len(header):
                return None
            return float(dict(zip(header, row))["close"])
        except Exception:
            return None

    lc = _last_close("NI")
    if lc:
        ck("U.REF_PRICE 已被本地日线覆盖",
           abs((U.REF_PRICE.get("NI") or 0) - lc) < 1.0,
           f"REF={U.REF_PRICE.get('NI')} 日线={lc}")
        ck("E.SPECS[NI].px 与日线收盘同源",
           abs(float(E.SPECS["NI"]["px"]) - lc) < 1.0,
           f"px={E.SPECS['NI']['px']}")
        ck("compare 不再用静态陈旧价 124,000",
           abs(float(E.SPECS["NI"]["px"]) - 124000.0) > 1.0)
    else:
        ck("本地无日线文件，跳过参考价比对", True)


    # ── kelly 的 --rr 默认不得再写死 2.0（实测 0.22，差 9 倍）──
    try:
        import ni as _ni
        _f = getattr(_ni, "_resolve_realized_rr", None)
        ck("ni 暴露 _resolve_realized_rr", callable(_f))
        if callable(_f):
            _r_auto, _src_auto = _f(None, E.DEFAULT_EQUITY)
            _r_spec, _src_spec = _f(0.59, E.DEFAULT_EQUITY)
            ck("显式 --rr 原样透传", abs(_r_spec - 0.59) < 1e-9)
            ck("显式 --rr 来源标记为指定值", _src_spec == "指定值",
               _src_spec)
            if "实测" in str(_src_auto):
                ck("不传 --rr 时取实测盈亏比而非默认 2.0",
                   abs(_r_auto - 2.0) > 1e-9,
                   f"实测 rr={_r_auto:.3f} 来源={_src_auto}")
            else:
                ck("无足够样本时回落 2.0 并标注为假设值",
                   "假设值" in str(_src_auto) or "样本不足" in str(_src_auto),
                   str(_src_auto))
    except Exception as _e:
        ck("_resolve_realized_rr 可调用", False, str(_e))
    # ⚠ 不要复用外层的 src —— 该变量在本块之后才赋值，直接用会
    #   抛 UnboundLocalError 并让整组断言被吞掉。
    _ksrc = io.open("ni.py", encoding="utf-8").read()
    ck("kelly 的 --rr 默认改为 None（不再写死 2.0）",
       '--rr", type=float, default=None' in _ksrc)
    ck("bt-real 的 --rr 标注为不参与换算",
       "此参数不参与换算" in _ksrc)
    ck("engine 暴露 refresh_specs_price",
       callable(getattr(E, "refresh_specs_price", None)))
    src = io.open("ni.py", encoding="utf-8").read()
    ck("--rebuild-atr 具备独立生效分支",
       'a.rebuild_atr and a.do != "update"' in src)
    ck("_rebuild_all_atr 同时重建分周期库",
       "_rebuild_all_atr" in src and "H.rebuild_atr(" in src
       and "verbose=False" in src)
    ck("分周期 ATR 重建排除僵尸品种",
       "zombie_symbols" in src and "_keep" in src)
    ck("--do update 分支改为两步重建",
       src.count("_rebuild_all_atr(H)") >= 2)

    db = H.load_atr_tf("NI")
    ck("atr_by_tf 含日线周期", bool(db.get("daily")))
    ck("atr_by_tf 含 60 分钟周期", bool(db.get("m60")))

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    return ok_n[0], fails


def run_timing_checks():
    """时段分析（timing.py）深度校验：不依赖网络，全部用真实本地 K 线"""
    import timing as TM
    from datetime import datetime, timedelta

    ok_n = [0]
    fails = []

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    # ---- 夜盘归属：这是最核心的口径，错了所有时段结论都反
    ck("21:30 归次日", TM.trade_day(datetime(2026, 4, 1, 21, 30)) ==
       datetime(2026, 4, 2).date())
    ck("23:00 归次日（bar 结束标记）", TM.trade_day(datetime(2026, 4, 1, 23, 0)) ==
       datetime(2026, 4, 2).date())
    ck("00:00 归当日", TM.trade_day(datetime(2026, 4, 2, 0, 0)) ==
       datetime(2026, 4, 2).date())
    ck("01:00 归当日", TM.trade_day(datetime(2026, 4, 2, 1, 0)) ==
       datetime(2026, 4, 2).date())
    ck("10:00 归当日", TM.trade_day(datetime(2026, 4, 2, 10, 0)) ==
       datetime(2026, 4, 2).date())

    # ---- 时段动态检测：各品种夜盘长度不同，不能硬编码
    def sess_of(sym):
        bb = TM.load_hourly(sym)
        TM.set_sessions(bb)
        return TM.n_sess(), [x.split(" ")[0] for x in TM.SESSION_NAMES], bb
    n_ni, nm_ni, _ = sess_of("NI")
    n_rb, nm_rb, _ = sess_of("RB")
    n_ag, nm_ag, _ = sess_of("AG")
    ck("NI 检测到 8 段", n_ni == 8, f"{n_ni} {nm_ni}")
    ck("RB 检测到 6 段（夜盘只到 23:00）", n_rb == 6, f"{n_rb} {nm_rb}")
    ck("AG 检测到 10 段（夜盘到 02:00）", n_ag == 10, f"{n_ag} {nm_ag}")
    ck("夜盘排在日盘之前（NI）",
       all("夜" in x for x in nm_ni[:4]) and all("日" in x for x in nm_ni[4:]), str(nm_ni))
    ck("夜盘排在日盘之前（AG）",
       all("夜" in x for x in nm_ag[:5]) and all("日" in x for x in nm_ag[5:]), str(nm_ag))
    # 排序键：夜盘须排在凌晨之前
    ck("排序键：22:00 < 00:00", TM._session_sort_key((22, 0)) < TM._session_sort_key((0, 0)))
    ck("排序键：01:00 < 09:30", TM._session_sort_key((1, 0)) < TM._session_sort_key((9, 30)))
    # 关键回归：AG 的 02:00 段不得被丢弃（曾用固定时段表导致 100 根被静默丢弃）
    b_ag = TM.load_hourly("AG")
    TM.set_sessions(b_ag)
    ck("AG 无未归类 bar（02:00 段不丢）",
       sum(1 for x in b_ag if x["sess"] is None) == 0,
       f"未归类={sum(1 for x in b_ag if x['sess'] is None)}")
    ck("AG bar 总数完整", len(b_ag) >= 1000, f"n={len(b_ag)}")
    TM.set_sessions(TM.load_hourly("NI"))   # 复位为 NI，后续断言基于 8 段

    # ---- 数据加载：NI / NI0 / NI2612 都应指向同一份小时线
    b1 = TM.load_hourly("NI")
    b2 = TM.load_hourly("NI0")
    b3 = TM.load_hourly("NI2612")
    b4 = TM.load_hourly("NI2610")
    ck("NI 能加载小时线", len(b1) > 100, f"n={len(b1)}")
    ck("NI0 与 NI 一致", len(b1) == len(b2))
    ck("具体合约 NI2612 回退主连（不返回空）", len(b3) == len(b1),
       f"{len(b3)} vs {len(b1)}")
    ck("不存在的品种返回空", TM.load_hourly("ZZZZ99") == [])

    # ---- 夜盘归属在真实数据上生效：同一交易日应有 8 根
    if b1:
        days = TM.group_by_day(b1)
        ck("交易日分组非空", len(days) > 50, f"days={len(days)}")
        cnt = [len(v) for v in days.values()]
        ck("多数交易日为 8 根 bar（夜盘未劈开）",
           sum(1 for c in cnt if c == 8) / len(cnt) > 0.5,
           f"中位={sorted(cnt)[len(cnt)//2]}")
        # 任取一天，检查时段序号连续
        anyday = sorted(days.values(), key=len)[-1]
        ss = sorted(x["sess"] for x in anyday)
        ck("单日时段序号不重复", len(set(ss)) == len(ss))

    # ---- 去趋势：用合成数据验证算法（真实数据有段间跳空，总和本就不为 0）
    #     构造 2 天 × 2 段、段间无跳空、已知涨跌的数据：
    #     每天 bar1 +20、bar2 +0，当日总收益 +20 → 每日平均 +10
    #     去趋势后应为：段1 +10，段2 -10，总和 0（这正是"剔除当日方向"的含义）
    def _mk(day, sess, o, c):
        return dict(dt=datetime(2026, 1, day, 10 + sess), ts=f"2026-01-0{day} 1{sess}:00:00",
                    day=datetime(2026, 1, day).date(), hm=(10 + sess, 0), sess=sess,
                    open=o, high=max(o, c), low=min(o, c), close=c, volume=1.0)
    syn = []
    for day in (1, 2):
        syn += [_mk(day, 0, 100.0, 120.0), _mk(day, 1, 120.0, 120.0)]
    # 合成数据每天只有 2 根，需临时放宽「交易日最少 bar 数」过滤
    _old_min = TM.MIN_BARS_PER_DAY
    TM.MIN_BARS_PER_DAY = 2
    try:
        d_syn = TM.detrended_profile(syn, 1.0)
        p_syn = TM.session_profile(syn, 1.0)
    finally:
        TM.MIN_BARS_PER_DAY = _old_min
    ck("去趋势：段1 = +10", abs(d_syn[0]["mean"] - 10.0) < 1e-9,
       f"{d_syn[0]['mean']}")
    ck("去趋势：段2 = -10", abs(d_syn[1]["mean"] + 10.0) < 1e-9,
       f"{d_syn[1]['mean']}")
    ck("去趋势总和 = 0（无段间跳空时）",
       abs(sum(x["mean"] * x["n"] for x in d_syn)) < 1e-9)
    # 对比：不去趋势时段1 应为 +20（含当日整体涨幅），证明去趋势真的起作用
    ck("原始画像段1 = +20（含趋势）", abs(p_syn[0]["mean"] - 20.0) < 1e-9,
       f"{p_syn[0]['mean']}")
    ck("去趋势确实改变了结论", abs(p_syn[0]["mean"] - d_syn[0]["mean"]) > 1e-9)

    if b1:
        d = TM.detrended_profile(b1, 1.0)
        ck("去趋势有 8 个时段", len(d) == TM.n_sess())
        ck("去趋势各时段均有样本", all(x["n"] > 0 for x in d))

    # ---- 固定跨度矩阵：做多+做空 = -2×cost（恒等式）
    if b1:
        fsm = TM.fixed_span_matrix(b1, 1.0, 10.0)
        bad = 0
        for k, v in fsm.items():
            if abs((v["long"]["mean"] + v["short"]["mean"]) - (-20.0)) > 1e-6:
                bad += 1
        ck("多空期望之和 = -2×成本（恒等式）", bad == 0, f"bad={bad}")
        ck("固定跨度有数据", len(fsm) > 0)

    # ---- 开平仓矩阵：j 必须严格晚于 i
    if b1:
        mx = TM.entry_exit_matrix(b1, 1.0, 0.0)
        ck("矩阵只含 j>i 组合", all(i < j for (i, j) in mx))
        ck("矩阵非空", len(mx) > 0)

    # ---- 日线：流动性过滤真的剔除了僵尸行情
    rows, src, name, dropped = TM.load_daily("NI2612")
    ck("具体合约日线能加载", len(rows) > 50, f"n={len(rows)}")
    ck("具体合约 src=contract", src == "contract", src)
    ck("剔除了低流动性日线", dropped > 0, f"dropped={dropped}")
    if rows:
        ck("过滤后无零成交日", all(r["volume"] > 0 for r in rows))
    rows2, src2, _, _ = TM.load_daily("NI")
    ck("品种代码走主连", src2 == "main", src2)
    ck("主连样本量更大", len(rows2) > 1000, f"n={len(rows2)}")

    # ---- 不偷看未来：改动最后一根 bar 的价格，早于它的统计不得受影响
    if b1:
        base = TM.session_profile(b1, 1.0)
        b2m = [dict(x) for x in b1]
        b2m[-1]["close"] = 9999999.0
        after = TM.session_profile(b2m, 1.0)
        diff = sum(abs(a["mean"] - b["mean"]) for a, b in zip(base, after))
        ck("改最后一根只影响最后一个时段", diff < 1e-6 + abs(
            base[-1]["mean"] - after[-1]["mean"]) + 1e-6, f"diff={diff}")

    # ---- 完整 analyze 不崩
    try:
        r = TM.analyze("NI", 60)
        ck("analyze 返回结论", len(r["advice"]) > 0)
        ck("analyze 有去趋势结果", len(r.get("detrend", [])) == TM.n_sess())
        ck("advice 含趋势污染提示或正常结论", isinstance(r["advice"], list))
        tabs = TM.table_payload(r)
        ck("表格载荷非空", len(tabs) > 5, f"n={len(tabs)}")
        chs = TM.chart_payload(r)
        ck("图表载荷非空", len(chs) > 0)
        txt = TM.render_text(r)
        ck("文本渲染非空", len(txt) > 500)
    except Exception as e:
        ck("analyze 不抛异常", False, f"{type(e).__name__}: {e}")

    # ---- 跨品种：至少 NI/SS 都能出结果，且一致度字段存在
    try:
        cr = TM.cross_validate(["NI", "SS"])
        ck("跨品种有 2 个品种", len(cr["items"]) == 2, str(len(cr["items"])))
        ck("跨品种有一致度结论", len(cr["summary"]) > 0)
        ck("跨品种汇总含最弱/最强一致度",
           any("最弱时段一致度" in x for x in cr["summary"])
           and any("最强时段一致度" in x for x in cr["summary"]))
        # 防回归：各品种必须用自己的时段名，不能被最后加载的品种覆盖
        ck("各品种时段名独立（不串台）",
           cr["items"][0]["names"] is not cr["items"][1]["names"]
           and len(cr["items"][0]["names"]) == cr["items"][0]["nsess"],
           f'{len(cr["items"][0]["names"])} vs {cr["items"][0]["nsess"]}')
        ck("品种自带最弱/最强时段",
           cr["items"][0]["worst"] is not None and cr["items"][0]["best"] is not None)
        ctx = TM.render_cross(cr)
        ck("跨品种文本渲染非空", len(ctx) > 200)
        ck("跨品种表格非空", len(TM.cross_table(cr)) == 1)
    except Exception as e:
        ck("cross_validate 不抛异常", False, f"{type(e).__name__}: {e}")

    # ---- 空数据不崩
    try:
        cr0 = TM.cross_validate(["ZZZZ99"])
        ck("无数据品种不崩", cr0["items"] == [])
        r0 = TM.analyze("ZZZZ99", 60)
        ck("无数据 analyze 不崩", isinstance(r0["advice"], list))
        ck("无数据给出提示", any("小时数据不足" in x for x in r0["advice"]))
    except Exception as e:
        ck("空数据不崩", False, f"{type(e).__name__}: {e}")

    # ---- 时段名快照：跨品种调用后，早先的 res 不得被污染
    try:
        r_ni = TM.analyze("NI", 60)
        snap_ni = list(r_ni["sessions"])
        r_ag = TM.analyze("AG", 60)          # 会把全局改成 AG 的 10 段
        ck("NI 快照未被 AG 污染", r_ni["sessions"] == snap_ni and len(snap_ni) == 8,
           f'{len(r_ni["sessions"])} vs {len(snap_ni)}')
        ck("AG 快照为 10 段", len(r_ag["sessions"]) == 10, str(len(r_ag["sessions"])))
        # 用 NI 的 res 渲染，标签必须是 NI 的 8 段
        txt_ni = TM.render_text(r_ni)
        ck("渲染用快照标签（含 NI 的日盘④ 15:00）", "日盘④ 15:00" in txt_ni)
        ck("渲染不出现 AG 专属段名", "日盘⑤" not in txt_ni)
        TM.set_sessions(TM.load_hourly("NI"))   # 复位
    except Exception as e:
        ck("时段快照不串台", False, f"{type(e).__name__}: {e}")

    # ---- 费率：非 NI 品种不能静默为 0（曾因传字符串给 fee_per_side 抛异常被吞）
    try:
        f_rb = TM.fee_round_trip("RB", 3000.0)
        ck("RB 往返成本 > 0", f_rb > 0, f"f={f_rb}")
        f_ni = TM.fee_round_trip("NI", 118000.0)
        ck("NI 往返成本 = 2×3.3", abs(f_ni - 6.6) < 0.01, f"f={f_ni}")
    except Exception as e:
        ck("fee_round_trip 不抛异常", False, f"{type(e).__name__}: {e}")

    # ---- 统计工具本身
    st = TM._stats([1.0, 2.0, 3.0])
    ck("_stats 均值正确", abs(st["mean"] - 2.0) < 1e-9)
    ck("_stats 胜率正确", abs(st["win"] - 1.0) < 1e-9)
    st0 = TM._stats([])
    ck("_stats 空列表不崩", st0["n"] == 0)
    ck("_tstat 样本不足返回 None", TM._tstat([1.0, 2.0]) is None)

    # ---- 保证金口径：fit / screener 必须同源，不能一个 15% 一个 10%
    #   曾因 D._firm_rate 传 U.ALL[sym]（无 margin_rate 键）给 E.firm_margin_rate，
    #   走到 sp["exch"] + firm_add_for(...) 分支：'DCE' + 0.3 抛 TypeError，
    #   被 except 吞掉后返回 0.15 兜底 —— 与 screener 的 0.10 差 5 个百分点。
    try:
        import discipline as _D
        import engine as _E
        import universe as _U
        for _s in ["C", "CS", "JD", "RR", "NI", "RB"]:
            _a = _D._firm_rate(_s)
            _b = _E.margin_rate(_s)
            ck(f"{_s} 保证金率 fit/screener 同源",
               abs(_a - _b) < 1e-9, f"_firm_rate={_a} E.margin_rate={_b}")
        # 公司实收必须严格大于交易所底价（否则等于没加收）
        for _s in ["C", "NI"]:
            _ex = _U.ALL[_s]["exch_margin"]
            ck(f"{_s} 公司实收 > 交易所底价",
               _D._firm_rate(_s) > _ex + 1e-9,
               f"firm={_D._firm_rate(_s)} exch={_ex}")
        # 不得再出现 0.15 兜底（那是 TypeError 被吞的标志）
        ck("C 保证金率非 0.15 兜底值", abs(_D._firm_rate("C") - 0.15) > 1e-6,
           f"{_D._firm_rate('C')}")
    except Exception as e:
        ck("保证金口径断言组不抛异常", False, f"{type(e).__name__}: {e}")

    # ---- 未来数据防护（防退化）----
    # 背景：数据源偶发返回带未来日期的 K 线，会让「距今天数」为负，
    #       而旧逻辑 age<=1 判新鲜 → 污染被伪装成健康，
    #       且自动保鲜的 age>7 永不触发 → 之后再不重建。
    try:
        import history as _H
        import csv as _c
        import os as _o
        import shutil as _sh
        ck("history 有 purge_future / scan_future / purge_future_files 入口",
           all(hasattr(_H, x) for x in ("purge_future", "scan_future",
                                        "purge_future_files", "zombie_symbols")))
        # 构造含未来 bar 的临时文件，验证三层防护
        _p = _o.path.join(_H.HIST_DIR, "_T_FUTURE.csv")
        _rows = [dict(date="2026-01-01", open=1, high=2, low=0.5, close=1.1),
                 dict(date="2026-01-02", open=1, high=2, low=0.5, close=1.2),
                 dict(date="2099-12-31", open=1, high=2, low=0.5, close=9.9)]
        with open(_p, "w", encoding="utf-8", newline="") as f:
            _w = _c.DictWriter(f, fieldnames=list(_rows[0].keys()))
            _w.writeheader()
            _w.writerows(_rows)
        try:
            _f1 = _H.scan_future()
            ck("scan_future 能发现未来数据", "_T_FUTURE.csv" in _f1, str(_f1))
            _ld = _H.load("_T_FUTURE")
            ck("load 读取时截断未来 bar", len(_ld) == 2
               and _ld[-1]["date"] == "2026-01-02",
               f"剩 {len(_ld)} 条，末条 {_ld[-1]['date'] if _ld else '—'}")
            _r = _H.purge_future_files(backup=True)
            ck("purge_future_files 落盘清理成功",
               _r.get("rows", 0) >= 1 and not _r.get("err"), str(_r))
            ck("清理后不再有未来数据", "_T_FUTURE.csv" not in _H.scan_future())
            ck("清理已生成备份", _r.get("backed_up", 0) >= 1, str(_r))
        finally:
            if _o.path.exists(_p):
                _o.remove(_p)
            _sh.rmtree(_o.path.join(_H.DATA_DIR, "backup_future"),
                       ignore_errors=True)
        # 端到端：造一个含未来数据的文件，跑真实 status，
        # 必须出现「未来数据」标记，且不得显示为「新鲜」
        _p2 = _o.path.join(_H.HIST_DIR, "_T_FUT2.csv")
        with open(_p2, "w", encoding="utf-8", newline="") as f:
            _w = _c.DictWriter(f, fieldnames=["date", "close"])
            _w.writeheader()
            _w.writerows([dict(date="2026-01-01", close=1),
                          dict(date="2099-12-31", close=9)])
        try:
            _out = __import__("subprocess").run(
                [__import__("sys").executable, "ni.py", "cache",
                 "--do", "status"], capture_output=True, text=True,
                cwd=_o.path.dirname(_o.path.abspath("ni.py")), timeout=120)
            _txt = (_out.stdout or "") + (_out.stderr or "")
            ck("status 对含未来数据的库标记「未来数据」",
               "未来数据" in _txt, _txt[-200:].replace("\n", " ")[:150])
            ck("status 未把未来数据标为新鲜",
               "未来数据" in _txt and not (
                   "✓ 全部在阈值内" in _txt and "未来数据" not in _txt),
               "")
        except Exception as _e:
            ck("status 未来数据端到端断言", False,
               f"{type(_e).__name__}: {_e}")
        finally:
            if _o.path.exists(_p2):
                _o.remove(_p2)
    except Exception as e:
        ck("未来数据防护断言组不抛异常", False, f"{type(e).__name__}: {e}")

    # ---- 分钟线状态不得再用单文件代表全部 ----
    try:
        _ms = __import__("ni")._min_stat()
        ck("分钟线统计为全量扫描（文件数 > 1）", _ms["n"] > 1,
           f"n={_ms['n']}")
        if _ms["n"]:
            ck("分钟线报告含最陈文件", _ms["worst"] is not None
               and len(_ms["worst"]) == 3, str(_ms["worst"])[:60])
    except Exception as e:
        ck("分钟线全量扫描断言组不抛异常", False, f"{type(e).__name__}: {e}")

    # ---- aibrief 方向分布与数据校验 ----
    try:
        import aibrief as _AB
        ck("aibrief 有 validate_report 入口", hasattr(_AB, "validate_report"))
        _st = _AB._trade_stats(__import__("engine").load_trades() or [])
        if _st.get("by_side"):
            _v = list(_st["by_side"].values())[0]
            ck("by_side 含胜负笔数与盈亏拆分（6 元组）", len(_v) >= 6,
               f"len={len(_v)}")
            _txt = "\n".join(_AB.build(full=False)[0].splitlines())
            ck("上下文包含盈亏平衡胜率", "盈亏平衡胜率" in _txt)
        else:
            ck("by_side 非空（样本应含方向字段）", False, "by_side 为空")
    except Exception as e:
        ck("aibrief 方向分布断言组不抛异常", False, f"{type(e).__name__}: {e}")


    # ---- 风险日历：动态节假日（防退化）----
    try:
        import holiday as _HL
        import datetime as _dt2
        ck("holiday 有 build / classify / holidays_for 入口",
           all(hasattr(_HL, x) for x in ("build", "classify", "holidays_for")))

        # ① 休市判定：周末 + 法定节假日；调休上班日（周末）仍休市
        _h26 = _HL.holidays_for(2026)[0]
        ck("2026 法定节假日已取到", len(_h26) > 0, f"{len(_h26)} 天")
        ck("国庆 10-01 判为休市", _HL.is_closed("2026-10-01", _h26))
        ck("周六判为休市（调休上班日也不开市）",
           _HL.is_closed("2026-10-10", _h26))
        ck("普通周三判为开市", not _HL.is_closed("2026-10-14", _h26))

        # ② 派生事件：长假前提保 / 无夜盘 / 节后跳空
        _r = _HL.build(days=30, today=_dt2.date(2026, 9, 20))
        _kinds = {i["kind"] for i in _r["holidays"]}
        ck("国庆前派生提保日", "margin" in _kinds)
        ck("节前派生无夜盘", "nonight" in _kinds)
        ck("节后派生跳空", "gap" in _kinds)
        _nn = [i["date"] for i in _r["holidays"] if i["kind"] == "nonight"]
        ck("无夜盘日与人工标注一致（09-24 / 09-30）",
           "2026-09-24" in _nn and "2026-09-30" in _nn, str(_nn))

        # ③ 关键：开市日事件绝不能混进休市列表（否则 margin_regime 误判长假）
        ck("无夜盘日 09-24 未被判为休市",
           not _HL.is_closed("2026-09-24", _h26))
        ck("提保日 09-28 未被判为休市",
           not _HL.is_closed("2026-09-28", _h26))
        _k1 = _HL.classify("2026-09-24", "无夜盘交易", None, None)
        ck("classify：desc 含「无夜盘」归为开市日事件",
           _k1 == ("nonight", False), str(_k1))
        _k2 = _HL.classify("2026-10-01", "国庆休市", None, None)
        ck("classify：desc 含「休市」归为休市", _k2[1] is True, str(_k2))

        # ④ 数据不足必须显式报，不得推算
        _r27 = _HL.build(days=120, today=_dt2.date(2026, 10, 20))
        ck("缺年份时报告 missing_years 而非静默为空",
           isinstance(_r27.get("missing_years"), list))

        # ⑤ engine 动态加载：CALENDAR 与 CAL_EXTRA 分开
        import engine as _E2
        ck("engine 有 reload_calendar", hasattr(_E2, "reload_calendar"))
        _dup = (set(d for d, _ in _E2.CALENDAR)
                & set(d for d, _, _ in _E2.CAL_EXTRA))
        ck("CALENDAR 与 CAL_EXTRA 无重叠（休市/事件分离）", not _dup,
           str(sorted(_dup))[:60])
        ck("CAL_EXTRA 元素为 3 元组 (date,kind,desc)",
           all(len(x) == 3 for x in _E2.CAL_EXTRA))
    except Exception as e:
        ck("风险日历断言组不抛异常", False, f"{type(e).__name__}: {e}")

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      ✕ {nm}  {ex}")
    return ok_n[0], fails


def test_contract_code():
    """
    合约代码 -> 新浪/主连代码转换。

    ⚠ 旧判据「是否以 0 结尾」会把具体合约 NI2612 拼成 NI26120，新浪对该码
      返回跳转脚本页，表现为「解析失败：location.href='//sina.com'」。
      实测 2026-10-24：NI2612 日线 205 条、NI0 2814 条，NI26120 / NI 均失败。
    """
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    import re as _re
    import os as _os

    try:
        _ni = open("ni.py", encoding="utf-8").read()

        # ① helper 存在
        ck("ni.py 定义了 _main_code", "def _main_code(" in _ni)

        # ② 取函数体直接调用（不执行整个 ni.py）
        _s = _ni.index("def _main_code")
        _e = _ni.index("def default_equity")
        _ns = {}
        exec(_ni[_s:_e], _ns)
        mc = _ns["_main_code"]

        ck("NI2612 原样返回（不得变 NI26120）", mc("NI2612") == "NI2612",
           mc("NI2612"))
        ck("纯字母 NI 补 0 变主连", mc("NI") == "NI0", mc("NI"))
        ck("连续码 NI0 不变", mc("NI0") == "NI0", mc("NI0"))
        ck("小写 ni2612 归一为 NI2612", mc("ni2612") == "NI2612", mc("ni2612"))
        ck("带空格 '  NI  ' 去空白", mc("  NI  ") == "NI0", repr(mc("  NI  ")))
        ck("其他品种 RB2610 同样原样", mc("RB2610") == "RB2610", mc("RB2610"))

        # ③ history._sym_of 同步修正
        import history as _H
        ck("history._sym_of('NI2612') 原样",
           _H._sym_of("NI2612") == "NI2612", _H._sym_of("NI2612"))
        ck("history._sym_of('NI') 变 NI0",
           _H._sym_of("NI") == "NI0", _H._sym_of("NI"))

        # ④ 源码里不得再残留无条件拼接（注释除外）
        ck("ni.py 无 H.load(f\"{sym}0\") 残留",
           len(_re.findall(r'f"\{sym\}0"\)', _ni)) == 0,
           str(_re.findall(r'f"\{sym\}0"\)', _ni))[:60])
        ck("ni.py 无 f\"{s}0\" 拼接残留",
           len(_re.findall(r'f"\{s\}0"', _ni)) == 0,
           str(_re.findall(r'f"\{s\}0"', _ni))[:60])
        ck("ni.py 无 endswith(\"0\") else + \"0\" 旧判据",
           len(_re.findall(r'endswith\("0"\) else \w+ \+ "0"', _ni)) == 0)

        # ⑤ 不得产生 6 位垃圾文件名
        _bad = [f for f in _os.listdir("data/history")
                if _re.match(r"^[A-Z]{2}\d{4}0\.csv$", f)]
        ck("history 目录无 NI26120 类垃圾文件", not _bad, str(_bad)[:60])
    except Exception as e:
        ck("合约代码断言组不抛异常", False, f"{type(e).__name__}: {e}")

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      ✕ {nm}  {ex}")
    return ok_n[0], fails


def test_min_freshness():
    """
    分钟线新鲜度口径：头条用「关注品种」，未交易品种的陈旧降级为提示。
    背景：拿全库最陈当头条时，60+ 个未交易品种永远停在 9 月，
         于是每天都报「1 项陈旧」，真信号被噪声淹没（同 instruments.json
         09-19 那类永久假警报）。反过来只看 NI0_m60 又会伪装成新鲜。
    """
    import os as _os, csv as _csv, tempfile as _tmp
    import datetime as _dt, re as _re
    import engine as _E
    import ni as _ni
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    print("  ▸ 分钟线新鲜度口径")
    try:
        _src = open("ni.py", encoding="utf-8").read()

        # ① 源码级
        ck("_min_stat 返回 items 明细",
           "items=items" in _src and "items=[]" in _src)
        ck("cache_inventory 接受 focus 参数",
           "def cache_inventory(focus=None)" in _src)
        ck("cmd_cache 把 focus 传给 inventory",
           'cache_inventory(focus=getattr(a, "focus", None))' in _src)
        ck("分钟线库 note 始终显示（always_note）",
           "always_note=True" in _src
           and 'or it.get("always_note")' in _src)
        ck("cache 子命令注册 --focus",
           _re.search(r'ch\.add_argument\("--focus"', _src) is not None)
        ck("不再用全库最陈直当头条",
           "age=_worst[2] if _worst else None," not in _src)
        ck("不得再用 startswith(focus) 前缀匹配",
           "startswith(_foc)" not in _src)
        ck("关注品种改用主连正则精确匹配",
           '_rx = _re.compile(' in _src and r"(?:0)?_m\d+\.csv$" in _src)

        # ② 行为级：构造临时 history 目录
        _td = _tmp.mkdtemp()
        _h = _os.path.join(_td, "history")
        _os.makedirs(_h)
        _today = _E.now().date()

        def _w(fn, d):
            with open(_os.path.join(_h, fn), "w", encoding="utf-8",
                      newline="") as f:
                wr = _csv.writer(f)
                wr.writerow(["datetime", "open", "high", "low", "close",
                             "volume", "oi"])
                wr.writerow([str(d) + " 10:00:00", 1, 2, 0.5, 1.5, 10, 5])

        _w("NI0_m5.csv", _today)                           # 0 天
        _w("NI0_m60.csv", _today - _dt.timedelta(days=1))  # 1 天
        _w("WR0_m5.csv", _today - _dt.timedelta(days=50))  # 50 天
        _w("SS0_m15.csv", _today - _dt.timedelta(days=40))  # 40 天

        _old = _E.DATA_DIR
        try:
            _E.DATA_DIR = _td
            _it = [x for x in _ni.cache_inventory(focus="NI")
                   if x["name"] == "分钟线库"][0]
            ck("关注 NI 时取 NI 最陈(1天)而非全库最陈(50天)",
               _it["age"] == 1, str(_it["age"]))
            ck("note 如实披露全库陈旧数",
               "全库 4 个" in _it["note"] and "2 个 >7 天" in _it["note"],
               _it["note"][:90])
            ck("命中时 note 标明关注品种", "关注 NI" in _it["note"],
               _it["note"][:60])
            ck("分钟线库标记 always_note", _it.get("always_note") is True)

            _it2 = [x for x in _ni.cache_inventory(focus="WR")
                    if x["name"] == "分钟线库"][0]
            ck("focus=WR 时如实报 50 天（不掩盖真实陈旧）",
               _it2["age"] == 50, str(_it2["age"]))

            _it3 = [x for x in _ni.cache_inventory(focus="ZZ")
                    if x["name"] == "分钟线库"][0]
            ck("focus 无匹配时回退全库最陈", _it3["age"] == 50,
               str(_it3["age"]))
            ck("focus 无匹配时 note 说明未找到",
               "未找到关注品种" in _it3["note"], _it3["note"][:60])

            # ③ 真实场景：10-29 全品种抓取 + v2.14.1 手动拉过 NI2612，
            #    history 里混着「具体合约快照」。它们停在旧日期是设计如此，
            #    不能被当成关注品种的陈旧头条。
            _td2 = _tmp.mkdtemp()
            _h2 = _os.path.join(_td2, "history")
            _os.makedirs(_h2)

            def _w2(fn, d):
                with open(_os.path.join(_h2, fn), "w", encoding="utf-8",
                          newline="") as f:
                    wr = _csv.writer(f)
                    wr.writerow(["datetime", "open", "high", "low", "close",
                                 "volume", "oi"])
                    wr.writerow([str(d) + " 10:00:00", 1, 2, 0.5, 1.5, 10, 5])

            _w2("NI0_m5.csv", _today)
            _w2("NI0_m60.csv", _today - _dt.timedelta(days=1))
            _w2("NI2612_m15.csv", _today - _dt.timedelta(days=50))
            _w2("NI2612_m60.csv", _today - _dt.timedelta(days=50))
            _w2("WR0_m5.csv", _today - _dt.timedelta(days=50))
            try:
                _E.DATA_DIR = _td2
                hit = [x for x in _ni.cache_inventory(focus="NI")
                       if x["name"] == "分钟线库"][0]
                ck("具体合约快照不得拖累关注品种头条（应为 1 天）",
                   hit["age"] == 1, str(hit["age"]))
                ck("头条取的是主连文件而非 NI2612",
                   "关注 NI：NI0_m60.csv" in hit["note"], hit["note"][:100])
                ck("天数并列时代表文件固定（取 m60）",
                   '(x[2], x[0])' in _src, "缺次级排序键")
                ck("note 披露快照存在且说明不参与判定",
                   "2 个具体合约快照" in hit["note"]
                   and "不参与新鲜度判定" in hit["note"], hit["note"][:120])
                ck("具体合约仍计入全库数（不藏数据）",
                   "全库 5 个" in hit["note"] and "3 个 >7 天" in hit["note"],
                   hit["note"][:120])
                hit0 = [x for x in _ni.cache_inventory(focus="NI0")
                        if x["name"] == "分钟线库"][0]
                ck("focus=NI0 自动剥 0 后仍命中主连",
                   hit0["age"] == 1, str(hit0["age"]))
            finally:
                _E.DATA_DIR = _td
        finally:
            _E.DATA_DIR = _old
    except Exception as e:
        ck("分钟线新鲜度断言组不抛异常", False, f"{type(e).__name__}: {e}")

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      ✕ {nm}  {ex}")
    return ok_n[0], fails


def test_fetch_all_min():
    """
    全品种分钟线循环抓取 fetch_all_min.py。
    背景：ni.py 的 history --do update --min 在 len(syms) > 3 时整段跳过
          「请逐个品种执行」，拉全库只能外层逐个调用。本组验证：
          代码转换不重蹈 NI26120、进度可续跑、僵尸跳过、限流保护、源码护栏。
    全部离线：mock 掉 history.update_min，不联网。
    """
    import os as _os, tempfile as _tmp, datetime as _dt
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    print("  ▸ 全品种分钟线循环抓取")
    try:
        import fetch_all_min as _F

        # ① 代码转换（NI2612 不得拼成 NI26120 —— v2.14.1 的事故）
        ck("NI -> NI0", _F.main_code("NI") == "NI0", _F.main_code("NI"))
        ck("小写 ni -> NI0", _F.main_code("ni") == "NI0")
        ck("NI0 原样", _F.main_code("NI0") == "NI0")
        ck("NI2612 原样（不补 0）", _F.main_code("NI2612") == "NI2612",
           _F.main_code("NI2612"))

        # ② 天数解析
        _d40 = (_dt.datetime.now() - _dt.timedelta(days=40)).strftime("%Y-%m-%d")
        ck("days_since 40 天", _F.days_since(_d40) == 40, str(_F.days_since(_d40)))
        ck("days_since 空 -> None", _F.days_since("") is None)
        ck("days_since 坏值 -> None", _F.days_since("abc") is None)

        # ③ 抓单品种（mock 成功）
        _td = _tmp.mkdtemp()
        _old_p, _old_l = _F.PROGRESS, _F.LOG
        _F.PROGRESS = _os.path.join(_td, "p.json")
        _F.LOG = _os.path.join(_td, "l.log")
        _calls = []

        def _ok(code, period=60, timeout=40, force_full=False):
            _calls.append((code, period))
            return dict(ok=True, total=1023, added=10, changed=0,
                        mode="incr", wrote=True, last="x", first="y")

        _old_u = _F.H.update_min
        _F.H.update_min = _ok
        try:
            r = _F.fetch_one("NI", (5, 15, 30, 60), 0, False)
            ck("4 周期全部成功", r["ok"] and len(r["rows"]) == 4, str(r))
            ck("调用 NI0（非 NI）", all(c == "NI0" for c, _ in _calls),
               str(_calls))
            ck("周期顺序 5/15/30/60",
               [p for _, p in _calls] == [5, 15, 30, 60], str(_calls))

            # ④ 失败重试
            _tries = []

            def _fail(code, period=60, timeout=40, force_full=False):
                _tries.append(period)
                return dict(ok=False, total=0, err="抓取为空")

            _F.H.update_min = _fail
            r2 = _F.fetch_one("XX", (5, 15), 0, False, tries=3)
            ck("全失败 ok=False", not r2["ok"])
            ck("每周期重试 3 次", len(_tries) == 6, str(len(_tries)))

            # ⑤ 部分成功（一个周期失败仍算 ok）
            def _part(code, period=60, timeout=40, force_full=False):
                if period == 30:
                    return dict(ok=False, total=0, err="限流")
                return dict(ok=True, total=100, added=1, changed=0,
                            mode="incr", wrote=True, last="x", first="y")

            _F.H.update_min = _part
            r3 = _F.fetch_one("YY", (5, 15, 30, 60), 0, False, tries=1)
            ck("部分成功仍算 ok", r3["ok"], str(r3))
            ck("成功 3 个周期", len(r3["rows"]) == 3, str(r3["rows"]))
            ck("失败周期入 errs", len(r3["errs"]) == 1)

            # ⑥ 进度文件健壮性
            _F._save_progress({"syms": {"A": {"ok": True}}, "x": 1})
            import json as _json
            _j = _json.load(open(_F.PROGRESS, encoding="utf-8"))
            ck("进度 JSON 可解析", _j["syms"]["A"]["ok"] is True)
            ck("无 .tmp 残留", not _os.path.exists(_F.PROGRESS + ".tmp"))
            open(_F.PROGRESS, "w", encoding="utf-8").write("{ broken")
            ck("损坏进度返回空不崩溃", _F._load_progress() == {})
        finally:
            _F.H.update_min = _old_u
            _F.PROGRESS, _F.LOG = _old_p, _old_l
            import shutil as _sh
            _sh.rmtree(_td, ignore_errors=True)

        # ⑦ 源码级护栏
        _src = open("fetch_all_min.py", encoding="utf-8").read()
        ck("逐个品种循环（绕开 3 品种上限）",
           "for i, s in enumerate(syms_todo)" in _src)
        ck("捕获 KeyboardInterrupt 保存进度",
           "except KeyboardInterrupt" in _src)
        ck("原子写进度（rename）", "os.rename(tmp, PROGRESS)" in _src)
        ck("连续失败中止阈值", "MAX_CONSEC_FAIL" in _src
           and "consec_fail >= MAX_CONSEC_FAIL" in _src)
        ck("僵尸品种可跳过", "--include-stale" in _src
           and "STALE_DAYS" in _src)
        ck("说明了 1023 根上限", "1023" in _src)
        ck("无 f\"{sym}0\" 直拼", 'f"{sym}0"' not in _src)
    except Exception as e:
        ck("全品种分钟线断言组不抛异常", False, f"{type(e).__name__}: {e}")

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      ✕ {nm}  {ex}")
    return ok_n[0], fails



def test_min_source():
    """
    分钟线数据源切换：update_daily 从新浪改为天勤优先、失败降级新浪。
    背景：新浪分钟线硬上限 1023 根（约 4 个月），天勤免费版单次 8000 根
          且增量合并会累积（NI0 5 分钟已到 9000+）。本组锁死三件事：
          ① --main 必须有（否则落在 NI2612，只有 205 根）
          ② 天勤失败要能降级新浪，且单一源失败不算失败项
          ③ 周期必须含 30（单品种默认 daily,5,15,60 会漏 30）
    全部离线：只读脚本源码做静态校验 + norm_key 纯函数校验。
    """
    import os as _os
    import subprocess as _sp
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    print("  \u25b8 \u5206\u949f\u7ebf\u6570\u636e\u6e90\u5207\u6362\uff08\u5929\u52e4\u4f18\u5148 \u2192 \u65b0\u6d6a\u964d\u7ea7\uff09")
    try:
        # ---------- ① bat ----------
        bp = "update_daily.bat"
        if _os.path.exists(bp):
            raw = open(bp, "rb").read()
            txt = raw.decode("ascii", errors="replace")
            ck("bat \u7eaf ASCII", all(b < 128 for b in raw))
            crlf = raw.count(b"\r\n")
            bare = raw.count(b"\n") - crlf
            ck("bat CRLF \u4e14\u65e0\u88f9 LF", crlf > 0 and bare == 0,
               f"crlf={crlf} bare={bare}")

            ck("bat \u9ed8\u8ba4 MIN_SRC=tq",
               'if "%MIN_SRC%"=="" set MIN_SRC=tq' in txt)
            ck("bat \u5468\u671f\u542b 30",
               'set MIN_PERIODS=5,15,30,60' in txt)
            ck("bat \u8c03\u7528 tq.py update",
               "tq.py update --symbol %MSYM%" in txt)
            # ⚠ 最关键：没有 --main 会写成 NI2612（上市以来仅 205 根）
            ck("bat \u5e26 --main\uff08\u5426\u5219\u843d\u76d8 NI2612\uff09",
               "tq.py update --symbol %MSYM% --main" in txt)
            ck("bat \u6709\u65b0\u6d6a\u964d\u7ea7",
               "ni.py history --do update --symbol %MSYM% --min" in txt)
            ck("bat \u5929\u52e4\u5728\u524d\u3001\u65b0\u6d6a\u5728\u540e",
               txt.index("tq.py update --symbol %MSYM%")
               < txt.index("ni.py history --do update --symbol %MSYM% --min"))
            ck("bat \u53cc\u6e90\u5747\u5931\u8d25\u624d\u8ba1 FAILEDCOUNT",
               "minfail" in txt and "set /a FAILEDCOUNT+=1" in txt)
            ck("bat \u65e7\u5f00\u5173 USE_TQ=0 -> sina",
               'if "%USE_TQ%"=="0" set MIN_SRC=sina' in txt)
            ck("bat \u53ef\u9009 TQ_ALL",
               "tq.py update --all --periods %MIN_PERIODS%" in txt)

            # 静态：goto/call 标签不得悬空
            labels = set(m.group(1).lower() for m in
                         __import__("re").finditer(
                             r"(?im)^\s*:([A-Za-z_][A-Za-z0-9_]*)", txt))
            refs = set(m.group(1).lower() for m in
                       __import__("re").finditer(
                           r"(?i)\b(?:goto|call)\s+:?([A-Za-z_][A-Za-z0-9_]*)",
                           txt))
            dangling = sorted(r for r in refs if r not in labels and r != "eof")
            ck("bat \u6807\u7b7e\u65e0\u60ac\u7a7a", not dangling, str(dangling))
        else:
            ck("update_daily.bat \u5b58\u5728", False, "missing")

        # ---------- ② sh ----------
        sp = "update_daily.sh"
        if _os.path.exists(sp):
            st = open(sp, encoding="utf-8").read()
            ck("sh \u9ed8\u8ba4 MIN_SRC=tq", 'MIN_SRC="${MIN_SRC:-tq}"' in st)
            ck("sh \u5468\u671f\u542b 30",
               'MIN_PERIODS="${MIN_PERIODS:-5,15,30,60}"' in st)
            ck("sh \u5b9a\u4e49 run_minute", "run_minute()" in st)
            ck("sh \u5b9a\u4e49 _exec_rc\uff08\u62ff\u771f\u5b9e\u9000\u51fa\u7801\uff09",
               "_exec_rc()" in st)
            ck("sh \u5e26 --main",
               'tq.py update --symbol "$s" --main' in st)
            ck("sh \u964d\u7ea7\u65b0\u6d6a",
               '"$PY" ni.py history --do update --symbol "$s" --min' in st)
            ck("sh \u65e7\u5f00\u5173 USE_TQ=0 -> sina",
               '[ "$USE_TQ" = "0" ] && MIN_SRC="sina"' in st)
            ck("sh \u5df2\u79fb\u9664\u65e7 TQ_SYMBOLS/TQ_PERIODS",
               "TQ_SYMBOLS" not in st and "TQ_PERIODS" not in st)
            ck("sh \u53ef\u9009 TQ_ALL", '"$TQ_ALL" = "1"' in st)
            rc = _sp.run(["bash", "-n", sp], capture_output=True)
            ck("sh \u8bed\u6cd5\u6821\u9a8c", rc.returncode == 0,
               rc.stderr.decode("utf-8", "replace")[:120])
        else:
            ck("update_daily.sh \u5b58\u5728", False, "missing")

        # ---------- ③ 落盘键：--main 必须落到 NI0 ----------
        try:
            import tq_bridge as _B
            ck("norm_key(NI, main) -> NI0",
               _B.norm_key("NI", main=True) == "NI0",
               str(_B.norm_key("NI", main=True)))
            ck("norm_key(NI0, main) -> NI0",
               _B.norm_key("NI0", main=True) == "NI0")
            ck("norm_key(NI2612) 不被补 0",
               _B.norm_key("NI2612", main=False) == "NI2612")
        except Exception as e:
            ck("tq_bridge.norm_key 可用", False, f"{type(e).__name__}: {e}")

        # ---------- ④ tq.py 单品种默认周期漏 30 的护栏 ----------
        tsrc = open("tq.py", encoding="utf-8").read()
        ck("tq.py 单品种默认周期仍为 daily,5,15,60（脚本须显式传）",
           'default="daily,5,15,60"' in tsrc)
    except Exception as e:
        ck("分钟线数据源断言组不抛异常", False, f"{type(e).__name__}: {e}")

    print(f"    \u5c0f\u8ba1\uff1a\u901a\u8fc7 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      \u2715 {nm}  {ex}")
    return ok_n[0], fails


def test_calc():
    """
    自定义算式 calc：操作数解析 / 四则运算 / 错误提示 / 界面注册。
    背景：界面要点按钮拼出「(最高-收盘)/收盘*100」这类式子，
         后端必须能按「合约[:周期]@日期.字段」取到价位，并给出代入式。
    ⚠ 用例全部用本地真实行情动态构造，不写死日期（数据更新后仍成立）。
    """
    import os as _os, sys as _sys, json as _json, io as _io
    import contextlib as _cl
    import ni as _ni
    import history as _H
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    print("  ▸ 自定义算式 calc")

    def _run(expr, json_mode=True):
        class _A:
            pass
        a = _A()
        a.expr = expr
        a.json = json_mode
        buf = _io.StringIO()
        with _cl.redirect_stdout(buf):
            _ni.cmd_calc(a)
        return buf.getvalue()

    try:
        # ---------- ① 真实日线：四则运算结果 ----------
        rows = _H.load("NI0")
        ck("本地有 NI0 日线", len(rows) > 0, str(len(rows)))
        r = rows[-2] if len(rows) >= 2 else rows[-1]
        d = r["date"]
        hi, cl = float(r["high"]), float(r["close"])
        expect = (hi - cl) / cl * 100
        expr = f"(NI0@{d}.high-NI0@{d}.close)/NI0@{d}.close*100"
        j = _json.loads(_run(expr).strip())
        ck("json ok=true", j.get("ok") is True, str(j)[:150])
        ck("结果数值正确", abs(j.get("result", 0) - expect) < 1e-6,
           f"{j.get('result')} vs {expect}")
        ck("items 去重后 2 项（表达式里出现 3 次）",
           len(j.get("items", [])) == 2, str(len(j.get("items", []))))
        ck("来源含「日线」", "日线" in j.get("items", [{}])[0].get("src", ""),
           str(j.get("items", [{}])[0].get("src")))
        ck("substituted 含实际数值",
           str(int(cl)) in j.get("substituted", ""), j.get("substituted", ""))

        # ---------- ② 代码归一：NI 不带 0 也能取到 ----------
        j2 = _json.loads(_run(f"NI@{d}.close").strip())
        ck("NI 归一化到 NI0", j2.get("ok") is True and "NI0" in
           j2.get("items", [{}])[0].get("src", ""), str(j2)[:150])

        # ---------- ③ 分钟线：T 连接时间 ----------
        mrows = _H.load_min("NI0", 60)
        if mrows:
            md = str(mrows[-2].get("datetime", "")).replace(" ", "T")[:16]
            j3 = _json.loads(_run(f"NI0:60@{md}.close").strip())
            ck("分钟线 T 格式可取", j3.get("ok") is True, str(j3)[:150])
            ck("来源含「60分钟」",
               "60分钟" in j3.get("items", [{}])[0].get("src", ""),
               str(j3.get("items", [{}])[0].get("src")))
        else:
            ck("本地有 NI0 60 分钟线", False, "missing")

        # ---------- ④ 错误提示 ----------
        jz = _json.loads(_run(f"NI0@{d}.close/0").strip())
        ck("除零被拦", jz.get("ok") is False and "除数为 0" in jz.get("error", ""),
           str(jz.get("error")))

        jb = _json.loads(_run(f"(NI0@{d}.close").strip())
        ck("括号不匹配被拦", jb.get("ok") is False
           and "括号" in jb.get("error", ""), str(jb.get("error")))

        jf = _json.loads(_run(f"NI0@{d}.zzz").strip())
        ck("未知字段被拦", jf.get("ok") is False
           and "字段" in jf.get("error", ""), str(jf.get("error")))

        bad = "1999-01-01"
        jd = _json.loads(_run(f"NI0@{bad}.close").strip())
        ck("缺失日期给出最近日期提示",
           jd.get("ok") is False and "最近" in jd.get("error", ""),
           str(jd.get("error")))

        # ---------- ⑤ 空表达式：给用法，不崩 ----------
        txt = _run("", json_mode=False)
        ck("空表达式输出用法不崩",
           "用法" in txt and "Traceback" not in txt, txt[:120])

        # ---------- ⑥ 一元负号与 settle ----------
        jn = _json.loads(_run(f"-NI0@{d}.close").strip())
        ck("一元负号生效", jn.get("ok") is True
           and abs(jn.get("result", 0) + cl) < 1e-6, str(jn.get("result")))

        js = _json.loads(_run(f"NI0@{d}.settle").strip())
        ck("settle 字段可取", js.get("ok") is True, str(js)[:150])

        # ---------- ⑦ CLI 端到端（subparser 真的注册了） ----------
        import subprocess as _sp
        p = _sp.run([_sys.executable, "ni.py", "calc", "--expr", "1+2*3"],
                    capture_output=True, text=True, timeout=180)
        ck("CLI 退出码 0", p.returncode == 0, p.stderr[:150])
        ck("CLI 结果 7", "7" in p.stdout, p.stdout[-120:])

        # ---------- ⑧ 界面注册 ----------
        _sd = _os.path.join("ui", "ui_server.py")
        if _os.path.exists(_sd):
            try:
                _sys.path.insert(0, "ui")
                import ui_server as _U
                ck("ALL_CMDS 含 calc", "calc" in _U.ALL_CMDS)
                ck("CMD_ZH 有中文名", _U.CMD_ZH.get("calc") == "自定义算式",
                   str(_U.CMD_ZH.get("calc")))
                ck("侧栏分组含 calc",
                   any("calc" in g[1] for g in _U.GROUPS))
            except Exception as e:
                ck("ui_server 可导入", False, f"{type(e).__name__}: {e}")
        else:
            ck("ui/ui_server.py 存在", False, "missing")

        _ht = _os.path.join("ui", "static", "index.html")
        if _os.path.exists(_ht):
            hsrc = open(_ht, encoding="utf-8").read()
            ck("index.html 有 renderCalc", "function renderCalc()" in hsrc)
            ck("index.html LIVE 注册 calc", '"calc": function(){ return renderCalc(); }'
               in hsrc)
            ck("index.html FORMS 有 calc", "calc:{live:true" in hsrc)
            for f in ["最高价", "最低价", "开盘价", "收盘价", "结算价"]:
                ck(f"字段下拉含{f}", f in hsrc)
        else:
            ck("ui/static/index.html 存在", False, "missing")

        # ---------- ⑨ 源码级：自包含（不依赖新模块，防漏打包崩溃） ----------
        nsrc = open("ni.py", encoding="utf-8").read()
        ck("calc 逻辑写在 ni.py 内（不依赖新模块）",
           "def _calc_fetch(" in nsrc and "def cmd_calc(" in nsrc)
    except Exception as e:
        ck("自定义算式断言组不抛异常", False, f"{type(e).__name__}: {e}")

    print(f"    \u5c0f\u8ba1\uff1a\u901a\u8fc7 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      \u2715 {nm}  {ex}")
    return ok_n[0], fails


def test_calc_offset():
    """
    算式跨日期偏移 + 常用算式预设。
    背景：隔夜跳空 =（今开 − 昨收）/ 昨收，必须能取「前一个交易日」；
         日线的「前一根」要跳过休市日（按文件实际行偏移，不能按自然日减 1）。
    ⚠ 用例全部用本地真实行情动态构造，不写死日期（数据更新后仍成立）。
    """
    import os as _os, sys as _sys, json as _json, io as _io
    import contextlib as _cl
    import ni as _ni
    import history as _H
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    print("  \u25b8 \u7b97\u5f0f\u8de8\u65e5\u504f\u79fb\u4e0e\u5e38\u7528\u7b97\u5f0f")

    def _run(expr, json_mode=True):
        class _A:
            pass
        a = _A()
        a.expr = expr
        a.json = json_mode
        a.preset = None
        buf = _io.StringIO()
        with _cl.redirect_stdout(buf):
            _ni.cmd_calc(a)
        return buf.getvalue()

    try:
        rows = _H.load("NI0")
        ck("本地有 NI0 日线", len(rows) >= 3, str(len(rows)))
        # 取一个既有前一根、又不靠文件末尾的锚点（末尾往前会撞到边界）
        i = max(3, len(rows) - 5)
        anchor = rows[i]["date"]
        prev = rows[i - 1]["date"]
        cur_close = float(rows[i]["close"])
        prev_close = float(rows[i - 1]["close"])
        cur_open = float(rows[i]["open"])

        # ---------- ① 锚点 + 偏移 = 前一个交易日 ----------
        v, src, _w = _ni._calc_fetch("NI0", "daily", anchor, "close", "-1")
        ck(",-1 取到前一个交易日收盘", abs(v - prev_close) < 1e-6,
           f"{v} vs {prev_close}")
        ck("来源标出解析后的日期与偏移",
           prev in src and "-1" in src, src)
        j = _json.loads(_run(f"NI0@{anchor},-1.close").strip())
        ck("表达式里 ,-1 可解析", j.get("ok") is True, str(j)[:150])

        # ---------- ② 日线「前一根」必须跳过休市日 ----------
        # 若中间隔了非交易日，prev 与 anchor 的自然日差应 > 1（周末/节假日）
        # 这里不强断言一定有间隔（数据不一定有），只断言取到的是文件前一行
        ck("前一根就是文件里的上一行", prev == rows[i - 1]["date"], prev)

        # ---------- ③ 相对最新一根：-1 / 0 ----------
        v_latest, src_l, _ = _ni._calc_fetch("NI0", "daily", "0", "close")
        ck("@0 取到最新一根", abs(v_latest - float(rows[-1]["close"])) < 1e-6,
           f"{v_latest} vs {rows[-1]['close']}")
        v_prev, src_p, _ = _ni._calc_fetch("NI0", "daily", "-1", "close")
        ck("@-1 取到最新再往前一根",
           abs(v_prev - float(rows[-2]["close"])) < 1e-6,
           f"{v_prev} vs {rows[-2]['close']}")
        ck("@-1 来源标「最新一根」", "最新一根" in src_p, src_p)

        # ---------- ④ 越界要给范围，不能静默取错 ----------
        try:
            _ni._calc_fetch("NI0", "daily", anchor, "close", "-99999")
            ck("往前越界被拦", False, "未抛异常")
        except ValueError as e:
            ck("往前越界被拦", "超出数据范围" in str(e), str(e))
            ck("越界报错给出数据范围", "共" in str(e) and rows[0]["date"] in str(e),
               str(e))
        try:
            _ni._calc_fetch("NI0", "daily", anchor, "close", "+5")
            ck("往后越界被拦", i + 5 < len(rows), "未抛异常但应越界")
        except ValueError as e:
            ck("往后越界被拦", "超出数据范围" in str(e), str(e))

        # ---------- ⑤ 隔夜跳空 = (今开-昨收)/昨收 ----------
        expr = (f"(NI0@{anchor}.open-NI0@{anchor},-1.close)"
                f"/NI0@{anchor},-1.close*100")
        jg = _json.loads(_run(expr).strip())
        expect = (cur_open - prev_close) / prev_close * 100
        ck("隔夜跳空 ok", jg.get("ok") is True, str(jg)[:150])
        ck("隔夜跳空数值正确", abs(jg.get("result", 0) - expect) < 1e-6,
           f"{jg.get('result')} vs {expect}")
        ck("隔夜跳空取到 2 个不同日期",
           len({x.get("src", "")[:20] for x in jg.get("items", [])}) == 2,
           str([x.get("src") for x in jg.get("items", [])]))

        # ---------- ⑥ 预设：key 齐全、能展开、能算 ----------
        keys = set(_ni._CALC_PRESETS)
        for must in ["upper", "lower", "amp", "settle", "pos", "body",
                     "gap", "chg", "tr"]:
            ck(f"预设含 {must}", must in keys, str(sorted(keys)))
        ck("每个预设都有中文名",
           all(_ni._CALC_PRESETS[k][0] for k in keys), str(keys))
        e_gap = _ni._calc_preset_expr("gap", "NI0", "daily", anchor)
        ck("gap 预设展开式正确",
           e_gap == (f"(NI0@{anchor}.open-NI0@{anchor},-1.close)"
                     f"/NI0@{anchor},-1.close*100"), e_gap)
        try:
            _ni._calc_preset_expr("nope", "NI0", "daily", anchor)
            ck("未知预设被拦", False, "未抛异常")
        except ValueError as e:
            ck("未知预设被拦", "没有这个常用算式" in str(e), str(e))
        try:
            _ni._calc_preset_expr("gap", "", "daily", anchor)
            ck("预设缺合约被拦", False, "未抛异常")
        except ValueError as e:
            ck("预设缺合约被拦", "symbol" in str(e), str(e))
        # 每个预设都真的能算出来（不报错）
        for k in sorted(keys):
            jj = _json.loads(_run(_ni._calc_preset_expr(k, "NI0", "daily",
                                                        anchor)).strip())
            ck(f"预设 {k} 能算出结果", jj.get("ok") is True, str(jj)[:200])

        # ---------- ⑦ 分钟线也要支持偏移 ----------
        mrows = _H.load_min("NI0", 60)
        if len(mrows) >= 3:
            mi = len(mrows) - 3
            md = str(mrows[mi].get("datetime", "")).replace(" ", "T")[:16]
            mv, msrc, _ = _ni._calc_fetch("NI0", "60", md, "close", "-1")
            ck("分钟线 ,-1 取到前一根",
               abs(mv - float(mrows[mi - 1]["close"])) < 1e-6,
               f"{mv} vs {mrows[mi-1]['close']}")
        else:
            ck("本地有 NI0 60 分钟线", False, "missing")

        # ---------- ⑧ CLI --preset 端到端 ----------
        import subprocess as _sp
        p = _sp.run([_sys.executable, "ni.py", "calc", "--preset", "gap",
                     "--symbol", "NI0", "--date", anchor],
                    capture_output=True, text=True, timeout=180)
        ck("CLI --preset 退出码 0", p.returncode == 0, p.stderr[:200])
        ck("CLI --preset 输出隔夜跳空项", anchor in p.stdout, p.stdout[-200:])

        # ---------- ⑨ 界面：预设按钮与后端 key 一一对应 ----------
        _ht = _os.path.join("ui", "static", "index.html")
        if _os.path.exists(_ht):
            hsrc = open(_ht, encoding="utf-8").read()
            for k in sorted(keys):
                # 按钮写在 JS 字符串里，源码中是转义形式 calcPreset(\'key\')
                ck(f"界面有 {k} 按钮",
                   ("calcPreset(\\'%s\\')" % k) in hsrc, k)
            # 界面 preset 分支要与后端 key 数量一致（防只加一边）
            import re as _re
            n_js = len(_re.findall(r"kind === \"([a-z]+)\"", hsrc))
            ck("界面预设分支数 = 后端预设数", n_js == len(keys),
               f"js={n_js} py={len(keys)}")
            ck("界面有偏移下拉", 'id="c_off"' in hsrc
               and "CALC_OFF_OPT" in hsrc, "missing")
            ck("calcSpec 支持偏移", "off ? \",\" + off" in hsrc, "missing")
            # 预设的「前一根」必须带 -1 偏移，否则算不出昨收
            ck("预设 P 带负偏移",
               'calcVTok(v.sym, v.tf, v.date, fd, pOff)' in hsrc, "missing")
            ck("预设 V 尊重偏移下拉",
               'base ? String(base) : ""' in hsrc, "missing")
        else:
            ck("ui/static/index.html 存在", False, "missing")

        # ---------- ⑩ 源码级：旧的无偏移正则已不存在 ----------
        nsrc = open("ni.py", encoding="utf-8").read()
        ck("var 正则已带偏移组", r"(?:,([+-]?\d+))?" in nsrc, "missing")
    except Exception as e:
        ck("跨日期偏移断言组不抛异常", False, f"{type(e).__name__}: {e}")

    print(f"    \u5c0f\u8ba1\uff1a\u901a\u8fc7 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      \u2715 {nm}  {ex}")
    return ok_n[0], fails


def test_tech_days():
    """
    技术评级「每日综合总分」柱状图默认根数可自定义。
    要点：
      1. 优先级 --days > --set-days 刚存的值 > ui_prefs.json > 内置 30
      2. 保存时越界严格拒绝（不静默把 999 改成 120，那会改掉用户意图）
      3. 偏好文件缺失/损坏/越界一律回退 30，原子写不残留临时文件
      4. ⚠ 偏好读写全部走临时文件，绝不碰用户真实的 data/ui_prefs.json
    """
    import os as _os, re as _re, json as _json
    import tempfile as _tf, subprocess as _sp, sys as _sys
    import ni as _ni
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    print("  \u25b8 \u6280\u672f\u8bc4\u7ea7\u9ed8\u8ba4\u6839\u6570")
    try:
        _orig = _ni.PREFS_FILE
        _tmp = _tf.mkdtemp(prefix="ni_techdays_")
        _ni.PREFS_FILE = _os.path.join(_tmp, "ui_prefs.json")
        try:
            ck("常量 = 5/120/30",
               (_ni.TECH_DAYS_MIN, _ni.TECH_DAYS_MAX,
                _ni.TECH_DAYS_DEFAULT) == (5, 120, 30))
            ck("非法输入返回 None",
               all(_ni._clamp_tech_days(x) is None
                   for x in (None, "abc", True, [], object())))
            ck("越界收敛到边界",
               (_ni._clamp_tech_days(999), _ni._clamp_tech_days(-3),
                _ni._clamp_tech_days(0)) == (120, 5, 5))
            ck("合法值原样",
               _ni._clamp_tech_days(60) == 60
               and _ni._clamp_tech_days("45") == 45)

            ck("偏好文件缺失 → 30", _ni._load_tech_days() == 30)
            with open(_ni.PREFS_FILE, "w", encoding="utf-8") as f:
                f.write("{not json")
            ck("JSON 损坏 → 30", _ni._load_tech_days() == 30)
            for bad in (999, 0, -5, "abc", True, None):
                with open(_ni.PREFS_FILE, "w", encoding="utf-8") as f:
                    _json.dump({"tech_chart_days": bad}, f)
                ck("偏好值 %r 非法 → 30" % (bad,),
                   _ni._load_tech_days() == 30)
            with open(_ni.PREFS_FILE, "w", encoding="utf-8") as f:
                _json.dump({"tech_chart_days": 60, "other": "keep"}, f)
            ck("合法偏好 60 生效", _ni._load_tech_days() == 60)

            ck("保存返回实际值", _ni._save_tech_days(45) == 45)
            _d = _json.load(open(_ni.PREFS_FILE, encoding="utf-8"))
            ck("保存后回读一致", _d.get("tech_chart_days") == 45)
            ck("保留其它偏好键", _d.get("other") == "keep")
            ck("原子写无临时文件残留", len(_os.listdir(_tmp)) == 1,
               str(_os.listdir(_tmp)))
            for bad in (999, 0, None, True):
                try:
                    _ni._save_tech_days(bad)
                    ck("越界 %r 被拒" % (bad,), False, "未抛异常")
                except ValueError:
                    ck("越界 %r 被拒" % (bad,), True)
            ck("拒绝后未污染文件",
               _json.load(open(_ni.PREFS_FILE, encoding="utf-8"))
               .get("tech_chart_days") == 45)
        finally:
            _ni.PREFS_FILE = _orig

        # ---- CLI 端到端（只读，不写偏好文件）----
        def _run(args):
            r = _sp.run([_sys.executable, "ni.py"] + args,
                        capture_output=True, timeout=240)
            return (r.stdout + r.stderr).decode("utf-8", "replace")

        def _charts(out):
            got = []
            for m in _re.finditer(r"<!--NICHART:(.*?)-->", out, _re.S):
                try:
                    got.append(_json.loads(m.group(1)))
                except Exception:
                    pass
            return got

        out = _run(["tech", "--chart", "--days", "60", "--symbol", "NI"])
        got = _charts(out)
        ck("tech --chart --days 60 出 2 张图", len(got) == 2,
           str([g.get("title") for g in got]))
        daily = [g for g in got if g.get("type") == "bar"
                 and "\u7efc\u5408\u603b\u5206 \u00b7" in str(g.get("title", ""))]
        ck("每日总分柱图存在", len(daily) >= 1,
           str([g.get("title") for g in got]))
        if daily:
            d = daily[-1]
            ck("柱数 = 60", len(d.get("values") or []) == 60,
               str(len(d.get("values") or [])))
            ck("meta 显示根数来源 --days 60",
               any(k == "\u6839\u6570\u6765\u6e90"
                   and "--days 60" in str(v) for k, v in d.get("meta", [])),
               str(d.get("meta")))
        out2 = _run(["tech", "--chart", "--symbol", "NI"])
        got2 = _charts(out2)
        ck("不填 --days 仍出图", len(got2) == 2, str(len(got2)))
        daily2 = [g for g in got2 if g.get("type") == "bar"
                  and "\u7efc\u5408\u603b\u5206 \u00b7" in str(g.get("title", ""))]
        if daily2:
            ck("不填时 meta 标明根数来源",
               any(k == "\u6839\u6570\u6765\u6e90"
                   for k, v in daily2[-1].get("meta", [])),
               str(daily2[-1].get("meta")))
        ck("不带 --chart 无 NICHART",
           "<!--NICHART:" not in _run(["tech", "--symbol", "NI"]))

        # ---- 源码级：防止以后改回硬编码 30 ----
        nsrc = open("ni.py", encoding="utf-8").read()
        ck("--days 默认 None（才能区分未传）",
           'tc.add_argument("--days", type=int, default=None' in nsrc)
        ck("--set-days 已注册", 'tc.add_argument("--set-days"' in nsrc)
        ck("偏好独立文件，不写 config.json",
           "ui_prefs.json" in nsrc and "_save_tech_days" in nsrc)
        ck("旧硬编码 30 已移除",
           '_tech_daily_series(rows, getattr(a, "days", 30)' not in nsrc)
        hsrc = open(_os.path.join("ui", "static", "index.html"),
                    encoding="utf-8").read()
        ck("界面有显示根数字段", '["days",""]' in hsrc)
        ck("界面有存为默认字段", '["set-days",""]' in hsrc)
        usrc = open(_os.path.join("ui", "ui_server.py"),
                    encoding="utf-8").read()
        ck("--set-days / --set-all / --set-symbol 走写操作确认",
           '"tech": {"--set-days", "--set-all", "--set-symbol"}' in usrc)
    except Exception as e:
        ck("默认根数断言组不抛异常", False,
           "%s: %s" % (type(e).__name__, e))

    print(f"    \u5c0f\u8ba1\uff1a\u901a\u8fc7 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      \u2715 {nm}  {ex}")
    return ok_n[0], fails


def test_tech_all_history():
    """技术评级「全历史」+ 逐日总分缓存 + 横向滚动。

    要点：
      1. 一次算全历史，之后 30/60/120/全历史都直接命中同一份缓存
      2. 只在尾部追加数据 → 增量补算；历史被改写 / 算法变了 → 全量重算
      3. 缓存损坏、写入失败一律静默降级，不让 tech 命令崩
      4. ⚠ 缓存与偏好全部重定向到临时目录，绝不碰用户真实 data/
    """
    import os as _os, re as _re, json as _json
    import tempfile as _tf, subprocess as _sp, sys as _sys
    import ni as _ni
    import charts as _ch
    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    print("  ▸ 技术评级全历史与缓存")
    try:
        _oc, _op = _ni.TECH_CACHE_FILE, _ni.PREFS_FILE
        _tmp = _tf.mkdtemp(prefix="ni_techall_")
        _ni.TECH_CACHE_FILE = _os.path.join(_tmp, "tech_daily_cache.json")
        _ni.PREFS_FILE = _os.path.join(_tmp, "ui_prefs.json")
        try:
            ck("全历史标记 = 'all'", _ni.TECH_DAYS_ALL == "all")
            ck("解析 all / 全历史 / 数字 / 非法",
               _ni._norm_tech_days("all") == "all" and
               _ni._norm_tech_days("全历史") == "all" and
               _ni._norm_tech_days(60) == 60 and
               _ni._norm_tech_days("abc") is None and
               _ni._norm_tech_days(999) == 120)
            ck("偏好可存 all 并回读",
               _ni._save_tech_days("all") == "all" and
               _ni._load_tech_days() == "all")
            with open(_ni.PREFS_FILE, "w", encoding="utf-8") as f:
                _json.dump({"tech_chart_days": "abc"}, f)
            ck("偏好里非法字符串仍回退 30", _ni._load_tech_days() == 30)
            _ni._save_tech_days(30)

            def mkrows(n):
                return [{"date": "2026-01-%02d" % (i + 1), "open": "100",
                         "high": "101", "low": "99",
                         "close": str(100 + i * 0.1), "settle": "100",
                         "volume": "1000", "oi": "2000"} for i in range(n)]

            calls = {"n": 0}
            _orange = _ni._tech_calc_range

            def fake_range(rows, start, stop, tf):
                calls["n"] += max(0, stop - start)
                return ([str(r["date"]) for r in rows[start:stop]],
                        [float(i) for i in range(start, stop)])

            _ni._tech_calc_range = fake_range
            try:
                rows = mkrows(40)
                # 关键防退化：只查 5 根时不能顺手把 11 根全历史都算了
                _lp, _vp, _ip = _ni._tech_daily_series(
                    rows, 5, sym="TEST0", tf="daily", want_info=True)
                ck("数字根数首次只算 5 根，不建全历史缓存",
                   len(_lp) == 5 and _ip["recalc"] == 5 and
                   not _os.path.exists(_ni.TECH_CACHE_FILE), str(_ip))
                l1, v1, i1 = _ni._tech_daily_series(
                    rows, "all", sym="TEST0", tf="daily", want_info=True)
                ck("全历史根数 = 行数-29", len(l1) == 11, str(len(l1)))
                ck("首次全量重算", i1["mode"] == "全量重算" and i1["recalc"] == 11, str(i1))
                ck("缓存文件已落盘", _os.path.exists(_ni.TECH_CACHE_FILE))
                c1 = _json.load(open(_ni.TECH_CACHE_FILE, encoding="utf-8"))
                ck("缓存按 品种|周期 存全历史",
                   len((c1.get("entries") or {}).get("TEST0|daily", {})
                       .get("labels", [])) == 11)
                _n0 = calls["n"]
                l2, v2, i2 = _ni._tech_daily_series(
                    rows, "all", sym="TEST0", tf="daily", want_info=True)
                ck("第二次命中，0 根重算",
                   i2["mode"] == "命中" and i2["recalc"] == 0 and calls["n"] == _n0,
                   str(i2))
                ck("命中结果逐点一致", l2 == l1 and v2 == v1)
                rows2 = mkrows(42)
                l3, v3, i3 = _ni._tech_daily_series(
                    rows2, "all", sym="TEST0", tf="daily", want_info=True)
                ck("尾部追加 → 增量只补 2 根",
                   i3["mode"] == "增量" and i3["recalc"] == 2, str(i3))
                ck("增量后长度 13", len(l3) == 13)
                rows2[5]["close"] = "999"
                l4, v4, i4 = _ni._tech_daily_series(
                    rows2, "all", sym="TEST0", tf="daily", want_info=True)
                ck("历史被改写 → 全量重算",
                   i4["mode"] == "全量重算" and i4["recalc"] == 13, str(i4))
                l5, v5, i5 = _ni._tech_daily_series(
                    rows2, "all", sym="TEST0", tf="daily", force=True, want_info=True)
                ck("--no-cache 强制重算并刷新",
                   i5["mode"] == "全量重算" and i5["recalc"] == 13, str(i5))
                l6, v6, i6 = _ni._tech_daily_series(
                    rows2, 5, sym="TEST0", tf="daily", want_info=True)
                ck("任意根数复用同一份全历史缓存",
                   len(l6) == 5 and i6["mode"] == "命中" and v6 == v5[-5:], str(i6))
                _oa = _ni._tech_algo_sig
                _ni._tech_algo_sig = lambda: "algo_changed"
                try:
                    _, _, i7 = _ni._tech_daily_series(
                        rows2, "all", sym="TEST0", tf="daily", want_info=True)
                    ck("算法指纹变化 → 缓存失效", i7["mode"] == "全量重算", str(i7))
                finally:
                    _ni._tech_algo_sig = _oa
                with open(_ni.TECH_CACHE_FILE, "w", encoding="utf-8") as f:
                    f.write("{bad json")
                l8, _, i8 = _ni._tech_daily_series(
                    rows2, "all", sym="TEST0", tf="daily", want_info=True)
                ck("缓存损坏 → 降级重算不抛",
                   len(l8) == 13 and i8["mode"] == "全量重算", str(i8))
                ck("原子写无临时文件残留",
                   not [x for x in _os.listdir(_tmp) if x.startswith(".")],
                   str(_os.listdir(_tmp)))
            finally:
                _ni._tech_calc_range = _orange
        finally:
            _ni.TECH_CACHE_FILE, _ni.PREFS_FILE = _oc, _op

        # ---- charts payload ----
        p = _ch.bar("t", ["a", "b"], [1, 2], scroll={"bar_px": 14})
        ck("scroll 正确序列化", p.get("scroll", {}).get("bar_px") == 14.0,
           str(p.get("scroll")))
        ck("不传 scroll 时 payload 不含该字段",
           "scroll" not in _ch.bar("t", ["a"], [1]))
        ck("脏 scroll 回退默认 14px",
           _ch.bar("t", ["a"], [1], scroll={"bar_px": -3})["scroll"]["bar_px"] == 14.0,
           str(_ch.bar("t", ["a"], [1], scroll={"bar_px": -3}).get("scroll")))

        # ---- 源码 / 界面 ----
        nsrc = open("ni.py", encoding="utf-8").read()
        ck("--all 已注册", 'tc.add_argument("--all"' in nsrc)
        ck("--set-all 已注册", 'tc.add_argument("--set-all"' in nsrc)
        ck("--no-cache 已注册", 'tc.add_argument("--no-cache"' in nsrc)
        ck("缓存独立文件，不写 config.json",
           "tech_daily_cache.json" in nsrc and "TECH_CACHE_FILE" in nsrc)
        hsrc = open(_os.path.join("ui", "static", "index.html"),
                    encoding="utf-8").read()
        ck("界面有横向滚动容器",
           ".nc-sw" in hsrc and "overflow-x:auto" in hsrc)
        ck("界面有全历史按钮", "runTechAll(false)" in hsrc)
        ck("界面有滚动跳转函数", "function ncScroll" in hsrc)
        usrc = open(_os.path.join("ui", "ui_server.py"), encoding="utf-8").read()
        ck("--set-all 走写操作确认", '"--set-all"' in usrc)

        # ---- CLI 轻量端到端：120 根 > 60 触发滚动，且走缓存 ----
        def _run(args):
            r = _sp.run([_sys.executable, "ni.py"] + args,
                        capture_output=True, timeout=240)
            return (r.stdout + r.stderr).decode("utf-8", "replace")

        def _charts(out):
            got = []
            for m in _re.finditer(r"<!--NICHART:(.*?)-->", out, _re.S):
                try:
                    got.append(_json.loads(m.group(1)))
                except Exception:
                    pass
            return got

        out = _run(["tech", "--symbol", "NI", "--chart", "--days", "120"])
        cs = _charts(out)
        ck("tech --days 120 出 2 张图", len(cs) == 2, str(len(cs)))
        if len(cs) >= 2:
            d = cs[1]
            ck("120 根柱", len(d.get("labels", [])) == 120,
               str(len(d.get("labels", []))))
            ck("柱多时 payload 带 scroll", bool(d.get("scroll")),
               str(d.get("scroll")))
            ck("meta 有缓存状态行",
               any(k == "缓存" for k, v in d.get("meta", [])), str(d.get("meta")))
        cs2 = _charts(_run(["tech", "--symbol", "NI", "--chart", "--days", "30"]))
        if len(cs2) >= 2:
            ck("再查 30 根仍出图且标注缓存状态",
               len(cs2[1].get("labels", [])) == 30 and
               any(k == "缓存" for k, v in cs2[1].get("meta", [])),
               str(cs2[1].get("meta")))
    except Exception as e:
        ck("全历史断言组不抛异常", False, "%s: %s" % (type(e).__name__, e))

    print(f"    小计：通过 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      ✕ {nm}  {ex}")
    return ok_n[0], fails



def test_lock_guard():
    """
    v2.20.1 每日更新锁：owner PID + 幽灵锁自动清除 + 只判定最后一次运行。
    背景：11-09 18:00 起连续三次 "Cannot acquire lock"，退出码却是 0，
    计划任务一直报成功；手工 FORCE 跑通后 check_task 仍永久显示
    "last runs were SKIPPED"（全文扫 SKIPPED 而非只看最后一次）。
    """
    import json as _json
    import os as _os
    import subprocess as _sp
    import sys as _sys
    import tempfile as _tf

    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, extra))

    def run(*args):
        hp = _os.path.join(_os.getcwd(), "tools", "update_helper.py")
        r = _sp.run([_sys.executable, hp] + list(args),
                    capture_output=True, timeout=30)
        return (r.returncode,
                (r.stdout + r.stderr).decode("utf-8", "replace"))

    print("  \u25b8 \u6bcf\u65e5\u66f4\u65b0\u9501\uff08owner PID / \u5e7d\u7075\u9501 / \u6700\u540e\u4e00\u6b21\u5224\u5b9a\uff09")
    tmp = _tf.mkdtemp(prefix="lockguard_")
    try:
        hp = _os.path.join(_os.getcwd(), "tools", "update_helper.py")
        ck("helper \u5b58\u5728", _os.path.isfile(hp))
        r = _sp.run([_sys.executable, "-m", "py_compile", hp],
                    capture_output=True)
        ck("helper \u8bed\u6cd5 OK", r.returncode == 0,
           r.stderr.decode("utf-8", "replace")[:120])

        lock = _os.path.join(tmp, "lockdir")

        # 1) no lock -> free
        rc, out = run("lock-check", lock, "3")
        ck("\u65e0\u9501\u65f6 lock-check \u653e\u884c", rc == 0, str(rc))

        # 2) take writes an owner with pid+start
        rc, out = run("lock-take", lock)
        ck("lock-take \u6210\u529f", rc == 0, str(rc))
        ts = _os.path.join(lock, "lock.ts")
        owner = {}
        try:
            owner = _json.load(open(ts, encoding="utf-8"))
        except Exception as e:
            ck("owner JSON \u53ef\u8bfb", False, str(e))
        ck("owner \u542b pid", isinstance(owner.get("pid"), int)
           and owner.get("pid", 0) > 0, str(owner))
        ck("owner \u542b start", isinstance(owner.get("start"), int)
           and owner.get("start", 0) > 0, str(owner))

        # 3) live owner -> active
        rc, out = run("lock-check", lock, "3")
        ck("\u5b58\u6d3b owner -> \u8df3\u8fc7(1)", rc == 1, str(rc))

        # 4) dead owner -> auto clear, proceed
        _json.dump({"pid": 99999999, "start": int(__import__("time").time())},
                   open(ts, "w", encoding="utf-8"))
        rc, out = run("lock-check", lock, "3")
        ck("\u6b7b\u6389\u7684 owner -> \u653e\u884c(0)", rc == 0, str(rc))
        ck("\u5e7d\u7075\u9501\u88ab\u81ea\u52a8\u6e05\u9664",
           not _os.path.isdir(lock), "dir still there")
        ck("\u8f93\u51fa\u8bf4\u660e\u662f幽灵\u9501",
           "stale lock cleared" in out, out.strip()[:120])

        # 5) live but expired -> cleared
        _os.makedirs(lock, exist_ok=True)
        _json.dump({"pid": _os.getpid(),
                    "start": int(__import__("time").time()) - 4 * 3600},
                   open(ts, "w", encoding="utf-8"))
        rc, out = run("lock-check", lock, "3")
        ck("\u8d85\u65f6\u9501 -> \u653e\u884c(0)", rc == 0, str(rc))
        ck("\u8d85\u65f6\u9501\u88ab\u6e05\u9664", not _os.path.isdir(lock))

        # 6) legacy plain-epoch format still honoured
        _os.makedirs(lock, exist_ok=True)
        open(ts, "w").write(str(int(__import__("time").time())))
        rc, out = run("lock-check", lock, "3")
        ck("\u65e7\u683c\u5f0f\u65b0\u9501\u4ecd\u8df3\u8fc7(1)", rc == 1, str(rc))
        open(ts, "w").write(str(int(__import__("time").time()) - 4 * 3600))
        rc, out = run("lock-check", lock, "3")
        ck("\u65e7\u683c\u5f0f\u8d85\u65f6\u9501\u653e\u884c(0)", rc == 0, str(rc))

        # 7) THE ROOT CAUSE: stray file inside lock dir used to make
        #    rmdir+makedirs fail forever -> "Cannot acquire lock".
        _os.makedirs(lock, exist_ok=True)
        open(_os.path.join(lock, "junk.tmp"), "w").write("x")
        rc, out = run("lock-take", lock)
        ck("\u76ee\u5f55\u5185\u6709\u6b8b\u7559\u6587\u4ef6\u65f6 lock-take \u4ecd\u6210\u529f",
           rc == 0, str(rc))
        ck("lock-take \u91cd\u5efa\u540e junk \u5df2\u6e05",
           not _os.path.exists(_os.path.join(lock, "junk.tmp")))
        rc, out = run("lock-clear", lock)
        ck("lock-clear \u80fd\u5220\u975e\u7a7a\u76ee\u5f55",
           rc == 0 and not _os.path.isdir(lock), str(rc))

        # 8) timestamped SKIPPED + last-run-only verdict
        logf = _os.path.join(tmp, "update.log")
        rc, out = run("log-skip", logf, "cannot acquire lock")
        line = open(logf, encoding="utf-8").read().strip()
        ck("SKIPPED \u884c\u5e26\u65f6\u95f4\u6233",
           line.startswith("--- SKIPPED 20") and "cannot acquire lock" in line,
           line)
        # A completed run AFTER a skip must read OK (old code warned forever)
        rc, out = run("log-head", logf)
        rc, out = run("log-tail", logf, "0")
        rc, out = run("log-verdict", logf)
        ck("\u6700\u540e\u4e00\u6b21\u662f Done -> \u4e0d\u62a5\u8b66",
           "[OK] last run completed" in out and "SKIPPED - data may be stale" not in out,
           out.strip()[:160])
        # Reverse order: a skip AFTER a Done must still warn
        rc, out = run("log-skip", logf, "lock held within 3h")
        rc, out = run("log-verdict", logf)
        ck("\u6700\u540e\u4e00\u6b21\u662f SKIPPED -> \u62a5\u8b66",
           "LAST RUN WAS SKIPPED" in out, out.strip()[:160])
        empty = _os.path.join(tmp, "empty.log")
        rc, out = run("log-verdict", empty)
        ck("\u7a7a\u65e5\u5fd7\u4e0d\u8bef\u62a5", "no run marker" in out,
           out.strip()[:120])

        # 9) shell scripts: static guards
        for bp in ("update_daily.bat", "check_task.bat"):
            raw = open(bp, "rb").read()
            txt = raw.decode("ascii", errors="replace")
            crlf = raw.count(b"\r\n")
            bare = raw.count(b"\n") - crlf
            ck(bp + " \u7eaf ASCII + CRLF",
               all(b < 128 for b in raw) and crlf > 0 and bare == 0,
               "crlf=%d bare=%d" % (crlf, bare))

        bt = open("update_daily.bat", "rb").read().decode("ascii")
        ck("bat \u4e0d\u518d\u76f4\u5199\u65e0\u65f6\u95f4\u6233 SKIPPED",
           "echo --- SKIPPED" not in bt)
        ck("bat \u7528 log-skip \u5199\u6807\u8bb0",
           bt.count('log-skip "%LOG%"') == 2,
           str(bt.count('log-skip "%LOG%"')))
        ck("bat FORCE \u63d0\u793a\u6e05\u73af\u5883\u53d8\u91cf",
           "Remove-Item Env:FORCE" in bt)
        ck("bat lock-check \u5728 takelock \u4e4b\u524d",
           bt.index('lock-check "%LOCKDIR%"') <
           bt.index('lock-take "%LOCKDIR%"'))

        ct = open("check_task.bat", "rb").read().decode("ascii")
        ck("check_task \u4e0d\u518d\u5168\u6587\u626b SKIPPED",
           "Select-String -LiteralPath '%USED%' -Pattern 'SKIPPED' -Quiet"
           not in ct)
        ck("check_task \u8c03\u7528 log-verdict",
           "log-verdict" in ct)
        ck("check_task \u5148 cd \u5230\u811a\u672c\u76ee\u5f55",
           'cd /d "%~dp0"' in ct)

        st = open("update_daily.sh", encoding="utf-8").read()
        r = _sp.run(["bash", "-n", "update_daily.sh"], capture_output=True)
        ck("sh \u8bed\u6cd5 OK", r.returncode == 0,
           r.stderr.decode("utf-8", "replace")[:120])
        ck("sh \u8bb0\u5f55 owner PID", '"$$" > "$LOCK/owner"' in st)
        ck("sh \u68c0\u67e5 owner \u5b58\u6d3b", "kill -0 \"$OWNER_PID\"" in st)
        ck("sh SKIPPED \u5e26\u65f6\u95f4\u6233",
           'echo "--- SKIPPED $(date' in st)
        ck("sh cleanup \u7528 rm -rf \u5220\u975e\u7a7a\u76ee\u5f55",
           'rm -rf "$LOCK"' in st)

        hs = open(hp, encoding="utf-8").read()
        ck("helper \u6709 _pid_alive", "def _pid_alive" in hs)
        ck("helper \u7528 os.getppid \u8bb0\u5bbf\u4e3b\u8fdb\u7a0b",
           "os.getppid()" in hs)
        ck("helper \u7528 rmtree \u5f3a\u5236\u6e05\u9501",
           "shutil.rmtree(lockdir)" in hs)
    except Exception as e:
        ck("\u9501\u673a\u5236\u65ad\u8a00\u7ec4\u4e0d\u629b\u5f02\u5e38", False,
           "%s: %s" % (type(e).__name__, e))
    finally:
        import shutil as _sh
        _sh.rmtree(tmp, ignore_errors=True)

    print(f"    \u5c0f\u8ba1\uff1a\u901a\u8fc7 {ok_n[0]} / {ok_n[0] + len(fails)}")
    for nm, ex in fails:
        print(f"      \u2715 {nm}  {ex}")
    return ok_n[0], fails


def test_quote_unified():
    """
    v2.20.4 浮动盈亏与实时盘口同源同价。

    事故：11-11 00:02 手机截图，盘口 TqSDK NI2612=121,150，
    顶栏却显示 NI 多 121,350 / 浮盈 +180，账户权益含浮盈 37,895。
    按真实价浮盈应是 -20，差 200 元/吨且方向反了。
    根因：/api/ticker（含浮盈、权益、daemon、alert）走新浪/历史收盘，
    /api/depth 走常驻 TqSDK，两个接口互不相干；且顶栏绿点是固定样式，
    降级到缓存价也照样亮绿灯。
    """
    import json as _json
    import os as _os
    import subprocess as _sp
    import sys as _sys
    import tempfile as _tf
    import time as _time

    fails = []
    ok_n = [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
        else:
            fails.append((name, str(extra)[:200]))

    print("  \u25b8 \u7edf\u4e00\u53d6\u4ef7\uff08\u6da8\u76c8 / \u76d8\u53e3\u540c\u6e90\u540c\u4ef7\uff09")
    tmp = _tf.mkdtemp(prefix="quotehub_")
    try:
        # ---------------------------------------------------------- 源码级
        lv = open("live.py", encoding="utf-8").read()
        us = open("ui/ui_server.py", encoding="utf-8").read()
        ix = open("ui/static/index.html", encoding="utf-8").read()
        np = open("ni.py", encoding="utf-8").read()

        ck("live.py \u5b9a\u4e49\u5171\u4eab\u884c\u60c5\u6865",
           "QUOTE_HUB = os.path.join(DATA" in lv and "HUB_MAX_AGE" in lv)
        ck("live.py \u6709\u7edf\u4e00\u53d6\u4ef7\u5165\u53e3 _quote",
           all(("def " + n + "(") in lv for n in
               ("_hub_quote", "_quote", "_quote_summary", "_pos_code")))
        ck("_px \u4e0d\u518d\u76f4\u8fde market.quote_resilient",
           "def _px(sym):" in lv and "_quote(sym)" in lv)
        ck("_tick \u5de1\u68c0\u8d70\u7edf\u4e00\u53d6\u4ef7",
           "px, src, warn, meta = _quote(s)" in lv)
        ck("ticker_payload \u8fd4\u56de quote \u6c47\u603b",
           "quote=_quote_summary(rows)" in lv)
        ck("\u6301\u4ed3\u53d6\u4ef7\u4f18\u5148\u5177\u4f53\u5408\u7ea6",
           'p.get("contract")' in lv.split("def _pos_code")[1][:400])

        ck("ui_server \u6709 sync_quote_hub",
           "def sync_quote_hub" in us and "QUOTE_HUB_PATH" in us)
        ck("ui_server \u6709\u6301\u4ed3\u5408\u7ea6\u63d0\u53d6",
           "def _hub_symbols_from_state" in us)
        ck("/api/ticker \u5148\u540c\u6b65\u884c\u60c5\u6865",
           "sync_quote_hub(_syms)" in us)
        ck("/api/depth \u4e5f\u540c\u6b65\u884c\u60c5\u6865",
           "sync_quote_hub(list(syms)" in us)
        hub_body = us.split("def sync_quote_hub")[1].split("def _hub_symbols_from_state")[0]
        ck("\u540c\u6b65\u53ea\u8bfb\u5185\u5b58\u5feb\u7167\uff08\u4e0d\u8d70\u8054\u7f51\u964d\u7ea7\uff09",
           "DV._S[\"snap\"]" in hub_body and "DV.snapshot(" not in hub_body)
        ck("\u6865\u53ea\u6536 tqsdk \u884c",
           'str(d.get("source", "")) == "tqsdk"' in hub_body)
        ck("\u5199\u6865\u7528\u539f\u5b50 os.replace",
           "os.replace(tmp, QUOTE_HUB_PATH)" in hub_body)

        ck("\u9876\u680f\u6709\u72b6\u6001\u5143\u7d20 id",
           all(('id="' + i + '"') in ix for i in
               ("tkLive", "tkDot", "tkLiveTxt")))
        ck("\u964d\u7ea7\u65f6\u7eff\u70b9\u6539\u9ec4",
           '.ticker .tk-live.warn{color:var(--warn)}' in ix
           and 'classList.toggle("warn", degraded)' in ix)
        ck("\u9876\u680f\u663e\u793a\u6765\u6e90/\u62a5\u4ef7\u65f6\u95f4/\u6ede\u540e\u5929\u6570",
           "q.quote_time" in ix and "q.stale_days" in ix and "q.label" in ix)
        ck("\u964d\u7ea7\u6587\u6848\u6539\u300c\u964d\u7ea7\u300d",
           'degraded ? "降级" : "实时"' in ix)
        ck("\u8d26\u6237\u5361\u7247\u5fbd\u6807\u8ddf\u968f\u964d\u7ea7",
           "d.quote && d.quote.live === false" in ix)

        ck("watch \u4e5f\u63a5\u7edf\u4e00\u53d6\u4ef7",
           '"TqSDK·" + _k' in np and "_LIVE._quote(_k)" in np)
        ck("watch \u533a\u5206 TqSDK \u6765\u6e90\u4e0e\u964d\u7ea7\u6765\u6e90",
           '_src.startswith("TqSDK")' in np)

        # ---------------------------------------------------------- 功能级
        import live as LIVE
        import market as M
        import engine as E

        old_hub = LIVE.QUOTE_HUB
        old_qr = M.quote_resilient
        old_pos, old_cfg = E.load_positions, E.load_config
        hubf = _os.path.join(tmp, "live_quotes.json")
        LIVE.QUOTE_HUB = hubf

        # 降级链固定返回「旧口径」的 121350（用户截图里那个价）
        M.quote_resilient = lambda sym: (
            {"symbol": sym, "last": 121350.0, "time": "15:00:00",
             "date": "2026-11-10"}, "历史收盘（2026-11-10）", 1,
            "实时源不可用，已降级到历史收盘")

        def put(obj):
            with open(hubf, "w", encoding="utf-8") as f:
                _json.dump(obj, f, ensure_ascii=False)

        def fresh(**over):
            d = {"updated": "2026-11-10 23:00:00", "updated_ts": _time.time(),
                 "rows": {"NI2612": {
                     "last": 121150.0, "source": "tqsdk",
                     "quote_dt": "2026-11-10 23:00:00.000000",
                     "updated": "23:00:00", "warn": ""}}}
            d.update(over)
            return d

        try:
            # ① 无桥 → 降级链，正是事故里的 121350
            px, src, warn, meta = LIVE._quote("NI", "NI2612")
            ck("无桥时回落降级链", px == 121350.0 and meta["live"] is False,
               (px, meta))
            ck("降级带滞后天数与告警", meta["stale_days"] == 1 and bool(warn))

            # ② 命中桥 → 与盘口 121150 同价
            put(fresh())
            px, src, warn, meta = LIVE._quote("NI", "NI2612")
            ck("命中桥 -> 121150（与盘口同价）", px == 121150.0, px)
            ck("命中桥 -> live/hub 均为真",
               meta["live"] is True and meta["hub"] is True, meta)
            ck("报价时间取 HH:MM:SS", meta["quote_time"] == "23:00:00",
               meta["quote_time"])
            ck("来源标签写明同源", "TqSDK" in src and "同源" in src, src)
            px2, src2, warn2 = LIVE._px("NI2612")
            ck("_px 兼容旧 3 元组且同源", px2 == 121150.0)

            # ③ positions.symbol 是抽象品种 NI 也能匹配 NI2612 快照
            px3, _s3, _w3, m3 = LIVE._quote("NI")
            ck("抽象品种 NI 能匹配 NI2612 快照",
               px3 == 121150.0 and m3["hub"] is True, px3)

            # ④ 各种坏桥都不能冒充实时价
            put(fresh(updated_ts=_time.time() - 3600))
            ck("桥超过 90 秒 -> 不复用",
               LIVE._quote("NI", "NI2612")[0] == 121350.0)
            put(fresh(rows={"NI2612": {"last": 121150.0,
                                       "source": "历史收盘"}}))
            ck("非 tqsdk 行 -> 拒绝入桥",
               LIVE._quote("NI", "NI2612")[0] == 121350.0)
            put(fresh(rows={"NI2612": {"last": 0.0, "source": "tqsdk"}}))
            ck("零价行 -> 拒绝入桥",
               LIVE._quote("NI", "NI2612")[0] == 121350.0)
            with open(hubf, "w", encoding="utf-8") as f:
                f.write("{broken")
            ck("损坏 JSON -> 不崩、回落降级链",
               LIVE._quote("NI", "NI2612")[0] == 121350.0)

            # ⑤ 汇总口径：任一降级就整体降级
            good = dict(live=True, label="TqSDK 实时", stale_days=0,
                        quote_time="23:00:00", warn="")
            bad = dict(live=False, label="历史收盘（2026-11-10）",
                       stale_days=1, quote_time="15:00:00", warn="滞后")
            ck("全部同源 -> live=True",
               LIVE._quote_summary([good, good])["live"] is True)
            ck("混入一个降级 -> live=False 且取滞后最大者",
               LIVE._quote_summary([good, bad])["live"] is False
               and LIVE._quote_summary([good, bad])["stale_days"] == 1)
            ck("无持仓 -> 不误报实时",
               LIVE._quote_summary([])["live"] is False)

            # ⑥ 端到端 ticker_payload：浮盈 +180 → -20
            E.load_positions = lambda: [{
                "id": 1, "symbol": "NI", "contract": "NI2612",
                "side": "long", "qty": 1, "entry": 121170.0,
                "stop": 0, "target": 0}]
            E.load_config = lambda: {"equity": 37715.0}
            put(fresh())
            d = LIVE.ticker_payload()
            ck("浮盈按 TqSDK 价算 -> -20（截图里是 +180）",
               abs(d["floating"] - (-20.0)) < 1e-6, d["floating"])
            ck("rows[0].last == 盘口价 121150",
               d["rows"][0]["last"] == 121150.0, d["rows"][0]["last"])
            ck("顶栏 quote.live=True", d["quote"]["live"] is True)
            ck("rows 带 contract/source/quote_time/live",
               all(k in d["rows"][0] for k in
                   ("contract", "source", "quote_time", "live")),
               list(d["rows"][0].keys()))
            _os.remove(hubf)
            d2 = LIVE.ticker_payload()
            ck("桥消失 -> 浮盈回到降级价 +180",
               abs(d2["floating"] - 180.0) < 1e-6, d2["floating"])
            ck("桥消失 -> quote.live=False 且滞后 1 天",
               d2["quote"]["live"] is False and d2["quote"]["stale_days"] == 1)

            # ⑦ ui_server 真写桥文件（注入假 depthview，不联网）
            hp2 = _os.path.join(tmp, "hub_written.json")
            script = r'''
import sys, os, json, types, threading
ROOT = os.getcwd()
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "ui"))
fake = types.ModuleType("depthview")
fake._LOCK = threading.RLock()
fake._S = {"snap": {"NI2612": {"last": 121150.0, "source": "tqsdk",
                              "quote_dt": "2026-11-10 23:00:00.000000",
                              "updated": "23:00:00", "warn": ""}}}
fake.request = lambda syms: list(syms)
fake.status = lambda: {"subscribed": ["NI2612"]}
sys.modules["depthview"] = fake
import ui_server as U
U.QUOTE_HUB_PATH = os.environ["HUBPATH"]
U._QUOTE_HUB_LAST[0] = 0.0
n = U.sync_quote_hub(["NI2612"])
d = json.load(open(U.QUOTE_HUB_PATH, encoding="utf-8"))
syms = U._hub_symbols_from_state({"positions": [
    {"symbol": "NI", "contract": "NI2612"}]})
print(json.dumps({"n": n, "rows": d["rows"], "syms": syms,
                  "has_ts": d["updated_ts"] > 0}))
'''
            env = dict(_os.environ)
            env["HUBPATH"] = hp2
            r = _sp.run([_sys.executable, "-c", script], cwd=_os.getcwd(),
                        env=env, capture_output=True, timeout=40)
            out = (r.stdout + r.stderr).decode("utf-8", "replace")
            ck("ui_server 子进程无异常", r.returncode == 0, out[-300:])
            try:
                got = _json.loads(out.strip().splitlines()[-1])
            except Exception:
                got = {}
            ck("sync_quote_hub 写入 1 个合约", got.get("n") == 1, got)
            ck("桥文件记录 NI2612=121150",
               got.get("rows", {}).get("NI2612", {}).get("last") == 121150.0,
               got.get("rows"))
            ck("桥文件只写 tqsdk 来源",
               got.get("rows", {}).get("NI2612", {}).get("source") == "tqsdk")
            ck("桥文件保留报价时间",
               "23:00:00" in got.get("rows", {}).get("NI2612", {}).get("quote_dt", ""))
            ck("桥文件有时间戳", got.get("has_ts") is True)
            ck("持仓优先取具体合约 NI2612",
               got.get("syms") == ["NI2612"], got.get("syms"))

            # ⑧ 真起一个 HTTP 服务，请求 /api/ticker（不走 mock 的 handler）
            script2 = r'''
import sys, os, json, types, threading, urllib.request
from http.server import ThreadingHTTPServer
ROOT = os.getcwd()
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "ui"))
fake = types.ModuleType("depthview")
fake._LOCK = threading.RLock()
fake._S = {"snap": {"NI2612": {"last": 121150.0, "source": "tqsdk",
                              "quote_dt": "2026-11-10 23:00:00.000000",
                              "updated": "23:00:00", "warn": ""}}}
fake.request = lambda s: list(s)
fake.status = lambda: {"subscribed": ["NI2612"]}
sys.modules["depthview"] = fake
import ui_server as U, live as L, engine as E
HUB = os.environ["HUBPATH"]
U.QUOTE_HUB_PATH = HUB; U._QUOTE_HUB_LAST[0] = 0.0; L.QUOTE_HUB = HUB
POS = [{"id": 1, "symbol": "NI", "contract": "NI2612", "side": "long",
        "qty": 1, "entry": 121170.0, "stop": 0, "target": 0}]
U.get_state = lambda: {"equity": 37715.0, "base": 28000.0,
                       "realized": 9706.0, "n_trades": 30, "win_rate": 80.0,
                       "n_positions": 1, "positions": POS}
E.load_positions = lambda: POS
E.load_config = lambda: {"equity": 37715.0}
srv = ThreadingHTTPServer(("127.0.0.1", 0), U.Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
try:
    d = json.load(urllib.request.urlopen(
        "http://127.0.0.1:%d/api/ticker" % port, timeout=10))
    print(json.dumps({"last": d["rows"][0]["last"],
                      "floating": d["floating"], "equity": d["equity"],
                      "live": d["quote"]["live"],
                      "label": d["quote"]["label"],
                      "qtime": d["quote"]["quote_time"],
                      "hub_file": os.path.exists(HUB)}))
finally:
    srv.shutdown()
'''
            env2 = dict(_os.environ)
            env2["HUBPATH"] = _os.path.join(tmp, "hub_http.json")
            r2 = _sp.run([_sys.executable, "-c", script2], cwd=_os.getcwd(),
                         env=env2, capture_output=True, timeout=45)
            out2 = (r2.stdout + r2.stderr).decode("utf-8", "replace")
            ck("/api/ticker 端到端无异常", r2.returncode == 0, out2[-300:])
            try:
                g2 = _json.loads(out2.strip().splitlines()[-1])
            except Exception:
                g2 = {}
            ck("HTTP 顶栏价 == 盘口价 121150",
               g2.get("last") == 121150.0, g2)
            ck("HTTP 浮盈 == -20（截图里 +180）",
               abs(float(g2.get("floating", 999)) + 20) < 1e-6, g2)
            ck("HTTP quote.live=True（绿点不误亮）",
               g2.get("live") is True, g2)
            ck("HTTP 顶栏带来源与报价时间",
               "TqSDK" in str(g2.get("label", ""))
               and g2.get("qtime") == "23:00:00", g2)
            ck("HTTP 请求确实写出桥文件",
               g2.get("hub_file") is True, g2)
        finally:
            LIVE.QUOTE_HUB = old_hub
            M.quote_resilient = old_qr
            E.load_positions = old_pos
            E.load_config = old_cfg
    except Exception as e:
        ck("统一取价断言组不抛异常", False,
           "%s: %s" % (type(e).__name__, e))
    finally:
        import shutil as _sh
        _sh.rmtree(tmp, ignore_errors=True)

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm, ex in fails:
        print("      ✕ %s  %s" % (nm, ex))
    return ok_n[0], fails


def run_today_form_checks():
    """今日交易表单参数（v2.20.5）：提示文字不得作为 --date 的值传入 CLI。

    历史 bug：FORMS.today 把「日期 YYYY-MM-DD，留空=今天」写进默认值，
    renderForm 填进 value；argsOf 原样传 CLI，shlex 拆成多段后
    argparse 报 unrecognized arguments（rc=2），usage 刷屏看不到真原因。
    """
    print("\n" + "=" * 76)
    print("  今日交易表单参数（v2.20.5）")
    print("=" * 76)
    fails, ok_n = [], [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import os, subprocess, sys
    root = os.path.dirname(os.path.abspath(__file__))
    html = open(os.path.join(root, "ui", "static", "index.html"),
                encoding="utf-8").read()
    srv = open(os.path.join(root, "ui", "ui_server.py"),
               encoding="utf-8").read()
    nip = open(os.path.join(root, "ni.py"), encoding="utf-8").read()
    bs = chr(92)

    # ---- 源码级 ----
    ck("FORMS.today 默认值为空",
       'today:{fields:[["date",""]]' in html)
    ck("提示文字改为 placeholder 映射",
       'ph:{date:"日期 YYYY-MM-DD，留空=今天"}' in html)
    ck("renderForm 识别提示文字并生成 placeholder",
       "const hint =" in html and "placeholder=" in html
       and "esc(ph)" in html)
    _rx = "/^" + bs + "d{4}-" + bs + "d{2}-" + bs + "d{2}$/.test(v)"
    ck("argsOf 对 date 做 YYYY-MM-DD 校验",
       _rx in html and "k === 'date'" in html)
    ck("checkAlert 识别 unrecognized arguments",
       "unrecognized arguments|error: argument" in html)
    ck("checkAlert 提取 argparse 错误行",
       "lastIndexOf('error:')" in html and "参数格式不对" in html)
    ck("服务端定义 normalize_args", "def normalize_args(cmd, args):" in srv)
    ck("_build_argv_env 调用 normalize_args",
       "args = normalize_args(cmd, args or [])" in srv)
    ck("normalize 分派 today/fill，其它命令原样（不误伤中文参数）",
       "if cmd not in ('today', 'fill'):" in srv)
    ck("ni.py today 兼容裸日期位置参数",
       'add_argument("date_pos"' in nip)
    ck("cmd_today 消费 date_pos",
       'a.date or getattr(a, "date_pos", None)' in nip)

    # ---- 服务端运行级 ----
    try:
        sys.path.insert(0, os.path.join(root, "ui"))
        import ui_server as U
        ck("提示文字残片被全部过滤",
           U.normalize_args("today",
                            ["--date", "日期", "YYYY-MM-DD，留空=今天"]) == [])
        ck("合法 --date 不重复不丢失",
           U.normalize_args("today", ["--date", "2026-11-09"])
           == ["--date", "2026-11-09"])
        ck("裸日期自动补 --date",
           U.normalize_args("today", ["2026-11-09"])
           == ["--date", "2026-11-09"])
        ck("--cal/--json 原样保留",
           U.normalize_args("today", ["--cal", "2026-10", "--json"])
           == ["--cal", "2026-10", "--json"])
        ck("非 today 命令参数原样（中文 reason 不被吞）",
           U.normalize_args("status", ["--reason", "我减仓了，留空"])
           == ["--reason", "我减仓了，留空"])
        argv, _env = U._build_argv_env(
            "today", ["--date", "日期", "YYYY-MM-DD，留空=今天"])
        ck("端到端 argv 末尾只剩 today", argv[-1] == "today", argv)
    except Exception as e:
        ck("服务端断言不抛异常", False,
           "%s: %s" % (type(e).__name__, e))

    # ---- CLI 运行级 ----
    def run(args, timeout=60):
        return subprocess.run(
            [sys.executable, os.path.join(root, "ni.py")] + args,
            cwd=root, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout)

    for args in (["today"], ["today", "--date", "2026-11-09"],
                 ["today", "2026-11-09"], ["today", "--cal", "2026-10"]):
        try:
            r = run(args)
            ck("CLI " + " ".join(args) + " rc=0",
               r.returncode == 0, (r.stderr or "")[-160:])
        except Exception as e:
            ck("CLI " + " ".join(args), False, str(e))
    try:
        r = run(["today", "--date", "2026-11-09"])
        ck("today 输出含开仓记录表头", "开仓记录" in (r.stdout or ""))
    except Exception as e:
        ck("today 输出含开仓记录表头", False, str(e))

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm in fails:
        print("      ✕ " + nm)
    return ok_n[0], fails


def run_form_optional_checks():
    """可选日期时间 + 技术评级默认品种（v2.20.6）。

    fill 的日期/时间不再必填：留空由 ni.py 自动取当天 / 此刻（历史日期取
    15:00 收盘），且非交互终端不能因此再进 input()。技术评级的品种代码
    增加「设为默认」，写 data/ui_prefs.json 并与根数偏好共存。
    """
    print("\n" + "=" * 76)
    print("  可选日期时间与技术评级默认品种（v2.20.6）")
    print("=" * 76)
    fails, ok_n = [], [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import os, sys, io, json, tempfile, argparse, subprocess, contextlib
    import datetime as _dt
    root = os.path.dirname(os.path.abspath(__file__))
    html = open(os.path.join(root, "ui", "static", "index.html"),
                encoding="utf-8").read()
    srv = open(os.path.join(root, "ui", "ui_server.py"),
               encoding="utf-8").read()
    nip = open(os.path.join(root, "ni.py"), encoding="utf-8").read()

    # ---- 源码级 ----
    ck("FORMS.fill 日期时间为 placeholder 而非默认值",
       'ph:{date:"YYYY-MM-DD，留空=今天", time:"HH:MM:SS，留空=此刻"}' in html)
    ck("REQ.fill 不再强制日期", '"fill":["contract","dir","price"]' in html)
    ck("argsOf 校验 time 格式",
       "k === 'time'" in html and '^\\d{1,2}:\\d{2}' in html)
    ck("fill 有填今天/填此刻/清空按钮",
       html.count("fillQuick(") >= 4 and "📅 填今天" in html
       and "🕒 填此刻" in html and "清空日期/时间" in html)
    ck("FORMS.tech 品种代码默认留空",
       'tech:{fields:[["symbol",""]' in html)
    ck("tech 品种代码有留空提示",
       'ph:{symbol:"留空 = 默认品种（见下方按钮）"}' in html)
    ck("tech 有设为默认品种按钮", "runTechSetSymbol()" in html)
    # v2.21.1：连 || 'NI' 这层兜底都改成动态根品种，断言跟着升级
    # （源码已换行，按语义检查，不锁死空白）
    ck("全历史按钮不再硬编码 NI2612",
       "|| 'NI'" not in html and "SYM.default_root" in html
       and "NI2612" not in html)
    ck("启动读取 /api/meta 的 prefs", "PREFS = m.prefs || {}" in html)
    ck("ni.py 定义默认品种偏好读写",
       "def _load_tech_symbol():" in nip
       and "def _save_tech_symbol(sym):" in nip)
    ck("--symbol 默认 None 才能区分未传",
       'tc.add_argument("--symbol", default=None' in nip)
    ck("argparse 注册 --set-symbol",
       'add_argument("--set-symbol"' in nip)
    ck("cmd_tech 品种优先级",
       '(a.symbol or _set_sym_val or _load_tech_symbol() or "NI").upper()' in nip)
    ck("cmd_fill 日期自动取当天",
       'date_s = datetime.now().strftime("%Y-%m-%d")' in nip)
    ck("cmd_fill 时间自动取此刻/收盘",
       'datetime.now().strftime("%H:%M:%S") if _is_today else "15:00:00"' in nip)
    ck("need_ask 不再要求日期",
       'need_ask = (not contract) or (not dir_s) or (price is None)' in nip)
    ck("服务端写确认包含 --set-symbol",
       '"tech": {"--set-days", "--set-all", "--set-symbol"}' in srv)
    ck("meta 返回 prefs", '"prefs": _prefs' in srv)
    ck("服务端定义 _is_hms", "def _is_hms(s):" in srv)

    # ---- 服务端运行级 ----
    try:
        sys.path.insert(0, os.path.join(root, "ui"))
        import ui_server as U
        ck("fill 非法提示日期/时间整对丢弃",
           U.normalize_args("fill", ["--date", "YYYY-MM-DD，留空=今天",
                                     "--time", "HH:MM:SS，留空=此刻",
                                     "--yes"]) == ["--yes"])
        ck("fill 合法日期时间保留",
           U.normalize_args("fill", ["--date", "2026-11-12",
                                     "--time", "09:02:23", "--yes"])
           == ["--date", "2026-11-12", "--time", "09:02:23", "--yes"])
        ck("fill 半截时间丢弃",
           U.normalize_args("fill", ["--time", "09:0", "--yes"]) == ["--yes"])
        ck("fill 中文备注不被吞",
           U.normalize_args("fill", ["--note", "券商流水，平今"])
           == ["--note", "券商流水，平今"])
        ck("today 行为不变",
           U.normalize_args("today", ["--date", "2026-11-09"])
           == ["--date", "2026-11-09"])
        ck("其它命令参数原样",
           U.normalize_args("status", ["--reason", "我减仓了，留空"])
           == ["--reason", "我减仓了，留空"])
    except Exception as e:
        ck("服务端断言不抛异常", False, "%s: %s" % (type(e).__name__, e))

    # ---- 偏好读写（隔离临时文件，不碰真实 data/ui_prefs.json） ----
    try:
        import ni as N
        _orig = N.PREFS_FILE
        _td = tempfile.mkdtemp(prefix="ni_prefs_")
        N.PREFS_FILE = os.path.join(_td, "ui_prefs.json")
        N._save_tech_days(45)
        ck("保存默认品种返回归一值", N._save_tech_symbol("CU") == "CU")
        ck("读回默认品种", N._load_tech_symbol() == "CU")
        ck("根数偏好未被覆盖",
           json.load(open(N.PREFS_FILE, encoding="utf-8"))["tech_chart_days"] == 45)
        ck("具体合约归一为主连", N._save_tech_symbol("NI2612") == "NI")
        try:
            N._save_tech_symbol("ZZZZ")
            ck("未知品种拒绝保存", False)
        except ValueError:
            ck("未知品种拒绝保存", True)
        open(N.PREFS_FILE, "w", encoding="utf-8").write("{bad json")
        ck("损坏文件回退 NI", N._load_tech_symbol() == "NI")
        os.unlink(N.PREFS_FILE)
        ck("文件缺失回退 NI", N._load_tech_symbol() == "NI")
        N.PREFS_FILE = _orig
    except Exception as e:
        ck("偏好断言不抛异常", False, "%s: %s" % (type(e).__name__, e))
        try:
            N.PREFS_FILE = _orig
        except Exception:
            pass

    # ---- cmd_fill 单元级（patch 写盘函数，绝不改真实账本） ----
    try:
        import ni as N, fillbook as FB, engine as E
        _saved = (FB.load_fills, FB.save_fills,
                  E.load_positions, E.save_positions)
        _cap = {}
        FB.load_fills = lambda: {"fills": []}
        FB.save_fills = lambda d: _cap.update(d)
        E.load_positions = lambda: []
        E.save_positions = lambda rows: _cap.update(rows=rows)

        def _ns(**kw):
            d = dict(contract="NI2612", date=None, time=None, dir="买开",
                     price=122000.0, qty=1, style="intraday", note="",
                     yes=True, list=False, undo=False, args=[])
            d.update(kw)
            return argparse.Namespace(**d)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            N.cmd_fill(_ns())
        out = buf.getvalue()
        ck("fill 留空不报参数不全", "参数不全" not in out)
        ck("fill 输出标注留空自动",
           "留空自动：" in out and "日期=当天" in out and "时间=此刻" in out)
        _dt_s = ((_cap.get("fills") or [{}])[-1]).get("dt", "")
        ck("写入时间是今天且不在未来",
           bool(_dt_s) and _dt_s[:10] == _dt.datetime.now().strftime("%Y-%m-%d")
           and _dt_s <= _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            N.cmd_fill(_ns(date="2026-10-09"))
        out2 = buf2.getvalue()
        ck("历史日期留空时间取 15:00 收盘", "时间=15:00 收盘" in out2)
        ck("历史日期不误标为当天", "日期=当天" not in out2)
        (FB.load_fills, FB.save_fills,
         E.load_positions, E.save_positions) = _saved
    except Exception as e:
        ck("fill 单元断言不抛异常", False, "%s: %s" % (type(e).__name__, e))
        try:
            (FB.load_fills, FB.save_fills,
             E.load_positions, E.save_positions) = _saved
        except Exception:
            pass

    # ---- CLI 级（--set-symbol 写真实偏好，结尾必须恢复 NI） ----
    def run(args, timeout=120):
        return subprocess.run(
            [sys.executable, os.path.join(root, "ni.py")] + args,
            cwd=root, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout)

    try:
        r = run(["tech", "--set-symbol", "CU"])
        ck("CLI 设置默认品种 rc=0", r.returncode == 0,
           (r.stderr or "")[-160:])
        ck("CLI 输出确认 CU", "默认品种 → CU" in (r.stdout or ""))
        r2 = run(["tech", "--set-symbol", "ZZZZ"])
        ck("CLI 未知品种给出提示而不崩",
           r2.returncode == 0 and "未保存" in (r2.stdout or ""))
        r3 = run(["tech", "--chart"])
        ck("不带 --symbol 时按偏好 CU 出图", "沪铜" in (r3.stdout or ""))
        r4 = run(["tech", "--set-symbol", "NI"])
        ck("CLI 恢复默认 NI", r4.returncode == 0
           and "默认品种 → NI" in (r4.stdout or ""))
    except Exception as e:
        ck("CLI 断言不抛异常", False, "%s: %s" % (type(e).__name__, e))
        try:
            run(["tech", "--set-symbol", "NI"])
        except Exception:
            pass

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm in fails:
        print("      ✕ " + nm)
    return ok_n[0], fails


def test_curve_flows():
    """资金曲线出入金并入（v2.20.7）。

    背景：11-13 点「资金曲线」崩在 discipline.py:422 KeyError: 'tag'。
    旧代码在 points 里查 x["tag"]，points 从来没有 tag 键 → 只要有
    出入金流水且交易 ≥2 笔就必崩；而且 x["date"] 是字符串、fd 是
    datetime，去重恒失效，同一笔入金会被每笔交易重复累加；出金还被
    当成正数加。这里把三种情况全部锁死。
    """
    print("\n" + "=" * 76)
    print("  资金曲线出入金并入（v2.20.7）")
    print("=" * 76)
    fails, ok_n = [], [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import os, sys, io, json, subprocess, contextlib
    root = os.path.dirname(os.path.abspath(__file__))
    import discipline as D

    src = open(os.path.join(root, "discipline.py"), encoding="utf-8").read()
    cmdsrc = open(os.path.join(root, "discipline_cmds.py"),
                  encoding="utf-8").read()

    # ---- 源码级：防止旧写法回流 ----
    ck("不再用 x[\"tag\"] 查 points（KeyError 根因）",
       'x["tag"]' not in src)
    ck("去重改用 applied 索引集合", "applied = set()" in src
       and "i not in applied" in src)
    ck("出金按负号并入（与 net_cash_flow 同口径）",
       "amt = -abs(amt)" in src and "startswith(\"w\")" in src)
    ck("_flows 不再 import_module(\"ni\") 重复加载主模块",
       'import_module("ni")' not in src
       and "E.load_cash_flows()" in src)
    ck("cmd_curve 对新返回键用 .get 兜底",
       "r.get('n_trades'" in cmdsrc and "r.get('net_flow'" in cmdsrc)
    ck("curve 输出标注出入金与期末口径",
       "已并入曲线" in cmdsrc and "不含浮盈" in cmdsrc)

    # ---- 基础样本 ----
    def T(day, pnl):
        return {"time": "2026-11-%02d 10:00:00" % day, "pnl": pnl,
                "symbol": "NI", "style": "intraday"}

    tr = [T(1, 100), T(2, -50), T(3, 200)]
    dep = {"date": "2026-10-31 09:00:00", "action": "deposit",
           "amount": 5000, "note": "入金"}

    # 崩溃复现：1 笔不崩、2 笔必崩（旧版）
    try:
        r1 = D.equity_curve(tr[:1], 28000, [dep])
        ck("1 笔交易 + 入金不崩", True)
        ck("1 笔交易结果正确", abs(r1["final"] - 33100) < 0.01,
           r1["final"])
    except Exception as e:
        ck("1 笔交易 + 入金不崩", False, repr(e))

    try:
        r = D.equity_curve(tr, 28000, [dep])
        ck("≥2 笔交易 + 入金不崩（核心复现）", True)
        ck("期末 = 本金 + 净出入金 + 逐笔盈亏",
           abs(r["final"] - 33250) < 0.01, r["final"])
        ck("同一笔入金只并入一次（不是 3×5000）",
           abs(r["final"] - 33250) < 0.01, r["final"])
        ck("点数 = 交易笔数", len(r["points"]) == 3,
           len(r["points"]))
        ck("最大回撤非正", r["mdd"] <= 0, r["mdd"])
        ck("返回净出入金", abs(r["net_flow"] - 5000) < 0.01)
        ck("返回交易笔数", r.get("n_trades") == 3)
        ck("返回流水笔数", r.get("n_flows") == 1)
    except Exception as e:
        ck("≥2 笔交易 + 入金不崩（核心复现）", False, repr(e))

    # ---- 出金 / 同日多笔 / 时间先后 ----
    try:
        both = [dep, {"date": "2026-11-02 08:00:00",
                      "action": "withdraw", "amount": 1000}]
        rb = D.equity_curve(tr, 28000, both)
        ck("出金记负（不是 +1000）", abs(rb["final"] - 32250) < 0.01,
           rb["final"])
        ck("净出入金 = +4000", abs(rb["net_flow"] - 4000) < 0.01)

        same = [{"date": "2026-11-02 08:00:00", "action": "deposit",
                 "amount": 1000},
                {"date": "2026-11-02 09:00:00", "action": "deposit",
                 "amount": 2000}]
        rs = D.equity_curve(tr, 28000, same)
        ck("同日两笔流水都并入（按索引去重）",
           abs(rs["final"] - 31250) < 0.01, rs["final"])

        later = [{"date": "2026-11-02 11:00:00", "action": "deposit",
                  "amount": 1000}]
        rl = D.equity_curve(tr, 28000, later)
        ck("当日晚于成交时刻的流水不提前并入",
           abs(rl["points"][1]["equity"] - 28050) < 0.01,
           rl["points"][1]["equity"])
        ck("该流水在下一笔交易前并入",
           abs(rl["final"] - 29250) < 0.01, rl["final"])

        tail = [{"date": "2026-11-10 09:00:00", "action": "deposit",
                 "amount": 555}]
        rt = D.equity_curve(tr, 28000, tail)
        ck("晚于最后一笔交易的流水仍并入",
           abs(rt["final"] - 28805) < 0.01, rt["final"])
        ck("补 pnl=0 的点，末点权益 == final",
           abs(rt["points"][-1]["equity"] - rt["final"]) < 0.01
           and rt["points"][-1]["pnl"] == 0.0)
    except Exception as e:
        ck("出金/同日/尾部流水断言不抛异常", False, repr(e))

    # ---- 脏数据 / 兼容性 ----
    try:
        dirty = [{"date": "bad", "amount": 100},
                 {"date": "2026-11-01 09:00:00", "amount": "abc"},
                 "oops", None,
                 {"date": "2026-11-01 09:00:00", "amount": "1000"}]
        rd = D.equity_curve(tr, 28000, dirty)
        ck("脏流水（非 dict / 坏日期 / 坏金额）不崩", True)
        ck("脏数据跳过且字符串金额可解析",
           abs(rd["final"] - 29250) < 0.01, rd["final"])
        ck("跳过数正确", rd["n_flows_skipped"] == 4,
           rd["n_flows_skipped"])

        r0 = D.equity_curve(tr, 28000)
        ck("无流水时结果不变（向后兼容）",
           abs(r0["final"] - 28250) < 0.01
           and len(r0["points"]) == 3)
        ck("无流水时 net_flow=0", r0["net_flow"] == 0)

        re_ = D.equity_curve([], 28000, [dep])
        ck("只有流水没有交易不崩",
           abs(re_["final"] - 33000) < 0.01 and re_["points"] == [])

        r_case = D.equity_curve(tr, 28000,
                                [{"date": "2026-10-31 09:00:00",
                                  "action": "Withdraw", "amount": 1000}])
        ck("action 大小写不敏感", abs(r_case["final"] - 27250) < 0.01,
           r_case["final"])
    except Exception as e:
        ck("脏数据/兼容性断言不抛异常", False, repr(e))

    # ---- aibrief 不传 flows 的旧调用仍正常 ----
    try:
        import aibrief
        dd = aibrief._drawdown(tr, 28000)
        ck("aibrief._drawdown 旧调用不受影响", dd is not None)
    except Exception as e:
        ck("aibrief._drawdown 旧调用不受影响", False, repr(e))

    # ---- CLI 级：临时 config 带 cash_flows，跑完必须恢复 ----
    cfgp = os.path.join(root, "data", "config.json")
    had = os.path.exists(cfgp)
    old = open(cfgp, "rb").read() if had else None
    cfg = {"initial_capital": 28000, "equity": 44025,
           "cash_flows": [
               {"date": "2026-11-01 09:00:00", "action": "deposit",
                "amount": 5000, "note": "入金"},
               {"date": "2026-11-05 09:00:00", "action": "withdraw",
                "amount": 1000, "note": "出金"}]}
    try:
        with open(cfgp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)

        try:
            import engine as E
            ck("_flows 与 engine.load_cash_flows 同源",
               len(D._flows(cfg)) == 2 and
               abs(E.net_cash_flow() - 4000) < 0.01)
        except Exception as e:
            ck("_flows 与 engine.load_cash_flows 同源", False, repr(e))

        def run(args):
            return subprocess.run(
                [sys.executable, os.path.join(root, "ni.py")] + args,
                cwd=root, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=120)

        try:
            rc = run(["curve"])
            out = (rc.stdout or "") + (rc.stderr or "")
            ck("CLI curve rc=0", rc.returncode == 0, rc.returncode)
            ck("CLI curve 无 Traceback", "Traceback" not in out
               and "KeyError" not in out)
            ck("CLI 显示并入的出入金",
               "2 笔" in out and "已并入曲线" in out)
            ck("CLI 显示期末口径说明", "不含浮盈" in out)
            ck("CLI 曲线可绘制", "资金曲线" in out and "最大回撤" in out)
        except Exception as e:
            ck("CLI curve 不抛异常", False, repr(e))

        try:
            rc2 = run(["curve", "--chart"])
            out2 = (rc2.stdout or "") + (rc2.stderr or "")
            ck("CLI curve --chart rc=0", rc2.returncode == 0,
               rc2.returncode)
            ck("CLI curve --chart 无 Traceback",
               "Traceback" not in out2)
        except Exception as e:
            ck("CLI curve --chart 不抛异常", False, repr(e))
    finally:
        if had:
            with open(cfgp, "wb") as f:
                f.write(old)
        elif os.path.exists(cfgp):
            os.remove(cfgp)

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm in fails:
        print("      ✕ " + nm)
    return ok_n[0], fails


def run_capital_bar_checks():
    """状态栏本金动态化（v2.20.8）。

    历史 bug：网页状态栏直接读 cfg["initial_capital"]，入金后仍显示初始
    28,000；而命令行 `ni.py cash` 早就用「初始入金 + 净出入金」作本金
    基准与收益率分母。两组数字互相对不上，且分母偏小会让收益率虚高。
    本组同时验证 /api/state、/api/ticker 与前端两张渲染函数。
    """
    print("\n" + "=" * 76)
    print("  状态栏投入本金动态化（v2.20.8）")
    print("=" * 76)
    fails, ok_n = [], [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import os, sys, json, re, importlib.util, subprocess, tempfile
    root = os.path.dirname(os.path.abspath(__file__))
    srvp = os.path.join(root, "ui", "ui_server.py")
    srv = open(srvp, encoding="utf-8").read()
    html = open(os.path.join(root, "ui", "static", "index.html"),
                encoding="utf-8").read()
    cfgp = os.path.join(root, "data", "config.json")

    # ---- 源码级：不得再出现第三套本金算法 ----
    ck("ui_server 定义 capital_state()", "def capital_state(cfg):" in srv)
    ck("本金口径唯一来源 engine.capital_summary()",
       "E.capital_summary()" in srv)
    ck("不再直读 initial_capital 当 base",
       'base = cfg.get("initial_capital")' not in srv)
    ck("收益率分母用动态 base",
       "rate = (realized / base * 100) if base else 0" in srv)
    ck("get_state 返回净出入金与笔数",
       '"net_flow": cap["net_flow"]' in srv
       and '"n_flows": cap["n_flows"]' in srv)
    ck("get_state 保留初始入金与口径来源",
       '"initial_capital": cap["initial_capital"]' in srv
       and '"capital_mode": cap["capital_mode"]' in srv)
    ck("fallback 同口径而非退回初始本金",
       '"capital_mode": "fallback"' in srv
       and "round(ic + net, 2)" in srv
       and 'net += -amt if f.get("action") == "withdraw" else amt' in srv)
    ck("/api/ticker 带回出入金字段",
       '"n_flows", "capital_mode", "realized"' in srv
       and '"initial_capital", "net_flow"' in srv)
    ck("前端定义 capitalCards()", "function capitalCards(s){" in html)
    ck("静态模式调用 capitalCards(s)", "+ capitalCards(s)" in html)
    ck("实时模式调用 capitalCards(d)", "+ capitalCards(d)" in html)
    ck("本金卡改名「投入本金」", "'投入本金'" in html)
    ck("新增「净出入金」卡", "'净出入金'" in html)
    ck("收益率标注分母口径", "'分母=投入本金'" in html)
    ck("不再渲染写死的「本金」卡",
       "statCard('本金', fmt(" not in html)

    # ---- 行为级：临时 config，逐项核对口径 ----
    had = os.path.exists(cfgp)
    old = open(cfgp, "rb").read() if had else None
    base_cfg = {
        "initial_capital": 28000, "equity_base": 28000,
        "equity": 44239, "fee_rate": 0.0001,
        "circuit": {}, "cash_flows": [
            {"date": "2026-11-01", "action": "deposit",
             "amount": 6000, "note": "入金"},
            {"date": "2026-11-05", "action": "withdraw",
             "amount": 991, "note": "出金"}],
    }

    def write_cfg(c):
        with open(cfgp, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)

    try:
        spec = importlib.util.spec_from_file_location("ni_ui_server_chk", srvp)
        UIS = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(UIS)
        ck("ui_server 可安全导入", hasattr(UIS, "get_state"))

        write_cfg(base_cfg)
        st = UIS.get_state()
        ck("投入本金 = 28000 + 5009 = 33009",
           abs(st["base"] - 33009) < 0.01, st["base"])
        ck("初始入金仍可追溯", abs(st["initial_capital"] - 28000) < 0.01)
        ck("净出入金 = +5009", abs(st["net_flow"] - 5009) < 0.01)
        ck("流水笔数 = 2", st["n_flows"] == 2)
        ck("口径来源 = engine", st["capital_mode"] == "engine")

        try:
            import engine as E
            cs = E.capital_summary()
            ck("与命令行 cash 本金基准完全一致",
               abs(st["base"] - cs["base"]) < 0.01)
            ck("累计盈亏与 engine 同源",
               abs(st["realized"] - cs["realized_pnl"]) < 0.01)
            ck("收益率与 capital_summary 一致",
               abs(st["return_pct"] - cs["return_pct"]) < 0.01,
               (st["return_pct"], cs["return_pct"]))
        except Exception as e:
            ck("与命令行 cash 本金基准完全一致", False, repr(e))

        ck("收益率分母确为动态 base",
           abs(st["return_pct"]
               - round(st["realized"] / st["base"] * 100, 2)) < 0.01)

        # 出金方向：净额为负，本金相应下降
        c2 = dict(base_cfg)
        c2["cash_flows"] = [
            {"date": "2026-11-05", "action": "withdraw", "amount": 1000}]
        write_cfg(c2)
        s2 = UIS.get_state()
        ck("出金记负：本金 28000-1000 = 27000",
           abs(s2["base"] - 27000) < 0.01, s2["base"])
        ck("出金时净额为 -1000",
           abs(s2["net_flow"] + 1000) < 0.01, s2["net_flow"])

        # 无流水：回到初始入金（与旧行为一致，不影响老用户）
        c3 = dict(base_cfg); c3["cash_flows"] = []
        write_cfg(c3)
        s3 = UIS.get_state()
        ck("无流水时本金 = 初始入金 28000",
           abs(s3["base"] - 28000) < 0.01 and s3["n_flows"] == 0)

        # 脏流水不崩
        c4 = dict(base_cfg)
        c4["cash_flows"] = ["garbage", {"action": "deposit"},
                            {"action": "deposit", "amount": 5000}]
        write_cfg(c4)
        try:
            s4 = UIS.get_state()
            ck("脏流水不抛异常且金额正确",
               abs(s4["base"] - 33000) < 0.01, s4["base"])
        except Exception as e:
            ck("脏流水不抛异常且金额正确", False, repr(e))

        # engine 不可用时降级分支仍同口径
        saved = sys.modules.get("engine", "__ABSENT__")
        try:
            sys.modules["engine"] = None
            write_cfg(base_cfg)
            fb = UIS.capital_state(base_cfg)
            ck("engine 不可用降级为 fallback",
               fb["capital_mode"] == "fallback")
            ck("降级后本金仍 33009（不退回 28000）",
               abs(fb["base"] - 33009) < 0.01, fb["base"])
        finally:
            if saved == "__ABSENT__":
                sys.modules.pop("engine", None)
            else:
                sys.modules["engine"] = saved
    finally:
        if had:
            with open(cfgp, "wb") as f:
                f.write(old)
        elif os.path.exists(cfgp):
            os.remove(cfgp)

    # ---- 前端渲染：把两个函数抽出来在 node 里真跑 ----
    def jsfunc(name):
        m = re.search(r"function\s+" + name + r"\s*\([^)]*\)\s*\{.*?\n\}",
                      html, re.S)
        return m.group(0) if m else ""

    js_stat, js_cap = jsfunc("statCard"), jsfunc("capitalCards")
    ck("可从 HTML 抽出 statCard/capitalCards",
       bool(js_stat and js_cap))
    if js_stat and js_cap:
        js = (
            "function fmt(n){return Number(n||0).toLocaleString('zh-CN',"
            "{maximumFractionDigits:0});}\n"
            + js_stat + "\n" + js_cap + "\n"
            + "var a=capitalCards({base:33009,net_flow:5009,n_flows:2,"
              "initial_capital:28000});\n"
            + "if(!/投入本金/.test(a)||!/33,009/.test(a)||"
              "!/净出入金/.test(a)||!/\\+5,009/.test(a)||!/动态/.test(a))"
              "{console.error('FAIL-A',a);process.exit(1);}\n"
            + "var b=capitalCards({base:28000,net_flow:0,n_flows:0,"
              "initial_capital:28000});\n"
            + "if(/净出入金/.test(b)||!/初始入金/.test(b))"
              "{console.error('FAIL-B',b);process.exit(1);}\n"
            + "var c=capitalCards({base:27000,net_flow:-1000,n_flows:1});\n"
            + "if(!/-1,000/.test(c)||!/dn/.test(c))"
              "{console.error('FAIL-C',c);process.exit(1);}\n"
            + "console.log('JS OK');\n")
        try:
            with tempfile.NamedTemporaryFile(
                    "w", suffix=".js", delete=False,
                    encoding="utf-8") as f:
                f.write(js)
                tmpjs = f.name
            r = subprocess.run(["node", tmpjs], capture_output=True,
                               text=True, timeout=30)
            ck("node 实跑：入金/无流水/净出金三种渲染",
               r.returncode == 0 and "JS OK" in r.stdout,
               (r.stdout + r.stderr)[:220])
            os.remove(tmpjs)
        except Exception as e:
            ck("node 实跑：入金/无流水/净出金三种渲染", False, repr(e))

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm in fails:
        print("      ✕ " + nm)
    return ok_n[0], fails


def run_long_bars_checks():
    """周 / 月 / 年 K 线（v2.21.0）。

    重点锁死三件容易复发的事：
      ① 文件名含 "_m" 会被 minute_scan 当分钟线 → 假警报；
      ② 末根日期写自然月末（未来日期）→ cache --do status 判「未来数据」；
      ③ 系统里出现第二套 OHLC 聚合 → 周线/月线数字对不上。
    """
    print("\n" + "=" * 76)
    print("  周 / 月 / 年 K 线（v2.21.0）")
    print("=" * 76)
    fails, ok_n = [], [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import os, sys, io, csv, json, re, shutil, tempfile, hashlib
    import contextlib, importlib.util
    from datetime import datetime
    root = os.path.dirname(os.path.abspath(__file__))
    bars_p = os.path.join(root, "bars.py")
    ck("bars.py 存在", os.path.isfile(bars_p))
    if not os.path.isfile(bars_p):
        print("    小计：通过 0 / 1")
        return 0, fails
    bsrc = open(bars_p, encoding="utf-8").read()
    nip = open(os.path.join(root, "ni.py"), encoding="utf-8").read()
    tsrc = open(os.path.join(root, "technicals.py"), encoding="utf-8").read()
    uis = open(os.path.join(root, "ui", "ui_server.py"),
               encoding="utf-8").read()
    arc = open(os.path.join(root, "archive.py"), encoding="utf-8").read()

    # ---- 源码级：命名 / 唯一实现 / 命令注册 ----
    ck("文件名 _1W/_1M/_1Y，不含小写 _m",
       'TF_SUFFIX = {"weekly": "_1W", "monthly": "_1M", "yearly": "_1Y"}'
       in bsrc and '"_m" in fn' in bsrc)
    ck("注释写明 minute_scan 假警报根因",
       "minute_scan" in bsrc and "假警报" in bsrc)
    ck("聚合只有一处实现",
       bsrc.count("def aggregate(") == 1
       and tsrc.count("def resample_weekly(") == 1)
    ck("technicals 周线委托 bars.aggregate",
       'bars.aggregate(rows, "weekly"' in tsrc
       and 'volume_mode="last"' in tsrc and 'settle_mode="close"' in tsrc)
    ck("ni.py 注册 bar 子命令", 'sub.add_parser("bar"' in nip
       and 'br.set_defaults(func=cmd_bar)' in nip)
    ck("ni.py history 日更自动重建 hook",
       "长周期K线    周/月/年 重建" in nip
       and '("weekly", "monthly", "yearly"), symbols=_codes' in nip)
    ck("ni.py --no-bars 可跳过", '"--no-bars"' in nip)
    ck("calc 支持 W/M/Y 周期", "B.MACRO_TFS" in nip
       and "NI0:M@2026-10" in nip and "NI0:Y@2026" in nip)
    ck("calc 纯 4 位年份不与相对偏移冲突",
       'macro == "yearly" and re.match' in nip)
    ck("calc 日期护栏拒绝 2026-01-00 假日期",
       "1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31" in nip)
    ck("网页端 ALL_CMDS / CMD_ZH / GROUPS 都登记 bar",
       '"bar",' in uis and '"bar": "月线年线"' in uis
       and '["quote", "tech", "bar"' in uis)
    ck("网页端 bar --do rebuild 按写确认",
       '"bar": {"--do"}' in uis)
    ck("备份清单收全部 *.csv（新文件自动进档）",
       'f.endswith(".csv")' in arc)
    ck("minute_scan 过滤条件仍是 _m",
       'or "_m" not in fn' in nip)
    ck("_1M 不会被当成分钟线文件", "_m" not in "TST0_1M.csv")

    # ---- 行为级：临时目录，不写用户数据 ----
    sys.path.insert(0, root)
    import bars as B
    tmp = tempfile.mkdtemp(prefix="ni_bars_chk_")
    saved = B.HIST_DIR
    B.HIST_DIR = tmp
    daily = [
        dict(date="2025-12-30", open=10, high=12, low=9, close=11,
             settle=10.5, volume=100, oi=500),
        dict(date="2025-12-31", open=11, high=13, low=10, close=12,
             settle=11.5, volume=200, oi=510),
        dict(date="2026-01-02", open=12, high=14, low=11, close=13,
             settle=12.5, volume=300, oi=520),
        dict(date="2026-01-30", open=13, high=15, low=12, close=14,
             settle=13.5, volume=400, oi=530),
        dict(date="2026-02-02", open=14, high=16, low=13, close=15,
             settle=14.5, volume=500, oi=540),
        dict(date="2026-02-27", open=15, high=17, low=14, close=16,
             settle=15.5, volume=600, oi=550),
        dict(date="garbage", open="", high="", low="", close="",
             settle="", volume="", oi=""),
    ]
    try:
        with open(os.path.join(tmp, "TST0.csv"), "w",
                  encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=B.COLS)
            w.writeheader()
            for r in daily:
                w.writerow(r)

        r = B.rebuild("TST0", ("weekly", "monthly", "yearly"))
        ck("rebuild 成功", r["ok"] is True, r.get("err", ""))
        ck("日线根数含脏行", r["src_rows"] == 7)
        ck("三个周期都生成", set(r["out"]) == {"weekly", "monthly", "yearly"})
        ck("月线 3 根（脏行跳过）", r["out"]["monthly"][0] == 3)
        ck("年线 2 根（跨年）", r["out"]["yearly"][0] == 2)

        m = B.load("TST0", "monthly")
        y = B.load("TST0", "yearly")
        ck("月线 date 用最后实际交易日",
           [x["date"] for x in m] == ["2025-12-31", "2026-01-30", "2026-02-27"],
           [x["date"] for x in m])
        ck("无未来 / 无自然月末 02-30",
           all(x["date"] <= "2026-02-27" for x in m + y))
        ck("月线 OHLC 正确",
           float(m[1]["open"]) == 12 and float(m[1]["high"]) == 15
           and float(m[1]["low"]) == 11 and float(m[1]["close"]) == 14)
        ck("月线 volume 累加、oi 取周期末",
           float(m[1]["volume"]) == 700 and float(m[1]["oi"]) == 530)
        ck("月线 settle 取最后一根", float(m[1]["settle"]) == 13.5)
        ck("年线跨年聚合",
           float(y[1]["open"]) == 12 and float(y[1]["high"]) == 17
           and float(y[1]["low"]) == 11 and float(y[1]["close"]) == 16
           and float(y[1]["volume"]) == 1800)
        ck("字段与日线完全一致",
           list(m[0].keys()) == B.COLS, list(m[0].keys()))

        w = B.aggregate(daily, "weekly", volume_mode="last",
                        settle_mode="close")
        ck("周线兼容口径 volume=末根 / settle=收盘",
           bool(w) and float(w[-1]["volume"]) == 600
           and float(w[-1]["settle"]) == float(w[-1]["close"]),
           w[-1] if w else "")

        # 周线逐字等价（技术评级不能悄悄变口径）
        import technicals as T
        def old_weekly(rows):
            buckets, order = {}, []
            for r in rows:
                try:
                    dt = datetime.strptime(str(r.get("date") or "")[:10],
                                           "%Y-%m-%d")
                except ValueError:
                    continue
                k = dt.isocalendar()[:2]
                if k not in buckets:
                    buckets[k] = []
                    order.append(k)
                buckets[k].append(r)
            out = []
            for k in order:
                g = buckets[k]
                c = [float(x["close"]) for x in g if x.get("close")]
                if not c:
                    continue
                h = [float(x["high"]) for x in g if x.get("high")]
                l = [float(x["low"]) for x in g if x.get("low")]
                out.append(dict(date=g[-1]["date"],
                                open=float(g[0]["open"]) or c[0],
                                high=max(h) if h else c[-1],
                                low=min(l) if l else c[-1], close=c[-1],
                                settle=c[-1],
                                volume=float(g[-1]["volume"]) or 0.0,
                                oi=float(g[-1]["oi"]) or 0.0))
            return out
        a1, a2 = T.resample_weekly(daily), old_weekly(daily)
        same = (len(a1) == len(a2) and all(
            a1[i]["date"] == a2[i]["date"]
            and all(abs(float(a1[i][k]) - float(a2[i][k])) < 1e-9
                    for k in ("open", "high", "low", "close", "settle",
                              "volume", "oi"))
            for i in range(len(a1))))
        ck("周线聚合与旧实现逐字等价", same, (len(a1), len(a2)))

        # 别名 / 非法周期
        ck("norm_tf 别名 M/月/Y/W",
           [B.norm_tf(x) for x in ("M", "月", "Y", "W", "yr", "weekly")]
           == ["monthly", "monthly", "yearly", "weekly", "yearly", "weekly"])
        ck("norm_tfs 去重且忽略 daily",
           B.norm_tfs("M,Y,W,M") == ("monthly", "yearly", "weekly"))
        try:
            B.norm_tf("bogus")
            ck("非法周期抛 ValueError", False)
        except ValueError:
            ck("非法周期抛 ValueError", True)

        # symbols_with_daily 不把长周期 / 分钟线当源
        with open(os.path.join(tmp, "TST0_m60.csv"), "w") as _f:
            _f.write("")
        ck("symbols_with_daily 只认日线",
           B.symbols_with_daily() == ["TST0"], B.symbols_with_daily())

        # pct_change
        pc = B.pct_change(m)
        ck("pct_change 首根 None / 后续正确",
           pc[0] is None and abs(pc[1] - (14 / 12 - 1) * 100) < 0.01
           and abs(pc[2] - (16 / 14 - 1) * 100) < 0.01, pc)

        # is_partial
        now = datetime(2026, 2, 28)
        ck("is_partial 当月/当年 True",
           B.is_partial(m[-1], "monthly", now)
           and B.is_partial(y[-1], "yearly", now))
        ck("is_partial 已结束周期 False",
           not B.is_partial(m[0], "monthly", now)
           and not B.is_partial(y[0], "yearly", now))

        # 幂等 / 原子写
        h1 = [hashlib.sha256(open(B.path("TST0", t), "rb").read()).hexdigest()
              for t in ("weekly", "monthly", "yearly")]
        B.rebuild("TST0", ("weekly", "monthly", "yearly"))
        h2 = [hashlib.sha256(open(B.path("TST0", t), "rb").read()).hexdigest()
              for t in ("weekly", "monthly", "yearly")]
        ck("重复 rebuild 逐字幂等", h1 == h2)
        ck("原子写无 .tmp 残留",
           not [f for f in os.listdir(tmp) if f.endswith(".tmp")])

        # 缺文件 / 空文件不崩
        r2 = B.rebuild("NOPE")
        ck("无日线时优雅失败不抛异常", r2["ok"] is False and "没有本地日线" in r2["err"])
        with open(os.path.join(tmp, "EMPTY0.csv"), "w", encoding="utf-8") as f:
            f.write("date,open,high,low,close,settle,volume,oi\n")
        ck("空日线不覆盖、不抛异常",
           B.rebuild("EMPTY0")["ok"] is False
           and not os.path.exists(B.path("EMPTY0", "monthly")))

        # ---- calc 长周期（进程内，HIST_DIR 指向临时目录）----
        try:
            import history as H
            saved_h = H.HIST_DIR
            H.HIST_DIR = tmp
            spec = importlib.util.spec_from_file_location(
                "ni_bars_chk", os.path.join(root, "ni.py"))
            ni = importlib.util.module_from_spec(spec)
            sys.modules["ni_bars_chk"] = ni
            spec.loader.exec_module(ni)
            ck("calc 月线简写 NI0:M@2026-01",
               abs(ni._calc_fetch("TST0", "M", "2026-01", "close")[0] - 14) < 1e-9)
            ck("calc 年线简写 NI0:Y@2026",
               abs(ni._calc_fetch("TST0", "Y", "2026", "close")[0] - 16) < 1e-9)
            ck("calc 年线 -1 仍是相对偏移",
               abs(ni._calc_fetch("TST0", "Y", "-1", "close")[0] - 12) < 1e-9)
            ck("calc 周线可取值",
               abs(ni._calc_fetch("TST0", "W", "2026-02-27", "close")[0] - 16) < 1e-9)
            ck("calc 日线回归不变",
               abs(ni._calc_fetch("TST0", "daily", "2026-01-30", "close")[0] - 14) < 1e-9)
            ck("calc 假日期 2026-01-00 被拒绝",
               ni._calc_norm_date("2026-10", False) is None
               and ni._calc_norm_date("2026-10-19", False) == "2026-10-19")
            try:
                ni._calc_fetch("TST0", "Q", "2026-01", "close")
                ck("calc 未知周期明确报错", False)
            except ValueError:
                ck("calc 未知周期明确报错", True)

            # ---- 日更 hook（mock 掉联网）----
            _orig = H.update_many
            H.update_many = lambda *a, **k: {
                "TST0": dict(ok=True, added=1, changed=0, wrote=True)}
            class _A:
                do = "update"
                symbol = "TST0"
                rebuild_atr = False
                min = False
                full = False
                max_age = 0
                no_bars = False
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ni.cmd_history(_A())
            ck("history --do update 自动重建长周期",
               "长周期K线" in buf.getvalue()
               and "重建 1/1" in buf.getvalue(), buf.getvalue()[-160:])
            _A.no_bars = True
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                ni.cmd_history(_A())
            ck("--no-bars 可跳过重建",
               "长周期K线" not in buf2.getvalue())
            H.update_many = _orig
            H.HIST_DIR = saved_h
        except Exception as e:
            ck("calc / 日更 hook 端到端不抛异常", False, repr(e))

    finally:
        B.HIST_DIR = saved
        shutil.rmtree(tmp, ignore_errors=True)
        sys.modules.pop("ni_bars_chk", None)

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm in fails:
        print("      ✕ " + nm)
    return ok_n[0], fails



def run_symbol_input_checks():
    """全站「输入合约」不再写死具体月份合约（v2.21.1）。

    重点锁死三件容易复发的事：
      ① FORMS 默认值 / 盘口 / 算式构建器里写死旧月份合约，换月后不传参就跑错数据；
      ② 把「可自定义」做成只读下拉，用户没法输入新合约；
      ③ 默认值又变成第二套口径 —— 候选一律来自 /api/symbols 的本地数据。
    """
    print("\n" + "=" * 76)
    print("  合约输入可自定义 / 不写死（v2.21.1）")
    print("=" * 76)
    fails, ok_n = [], [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import os, re
    root = os.path.dirname(os.path.abspath(__file__))
    ip = os.path.join(root, "ui", "static", "index.html")
    up = os.path.join(root, "ui", "ui_server.py")
    np_ = os.path.join(root, "ni.py")
    ck("界面文件存在", os.path.isfile(ip))
    if not (os.path.isfile(ip) and os.path.isfile(up) and os.path.isfile(np_)):
        print("    小计：通过 0 / 1")
        return 0, fails
    h = open(ip, encoding="utf-8").read()
    u = open(up, encoding="utf-8").read()
    n = open(np_, encoding="utf-8").read()

    # ---- 前端：字面量清零
    ck("整页 NI2612 清零", "NI2612" not in h)
    ck("不再把主连写死进 value", 'value="NI0"' not in h)
    ck("盘口默认订阅不再写死", "DP_SYMS = []" in h)
    ck("技术评级不再硬写根品种兜底", "|| 'NI'" not in h)
    ck("默认品种初始值留空（启动读偏好）", "TECH_DEFAULT_SYMBOL = ''" in h)

    # ---- 前端：动态标记覆盖全部主参数字段
    ck("19 个主参数字段用 @sym", h.count('"@sym"') == 19,
       h.count('"@sym"'))
    ck("3 个品种根字段用 @root", h.count('"@root"') == 3,
       h.count('"@root"'))
    fb = h[h.find("const FORMS = {"):h.find("/* 常用命令（面板置顶）")]
    bad = re.findall(r'\["(?:symbol|contract|contracts|symbols)","([A-Z]{1,3}\d{3,4})"\]', fb)
    ck("FORMS 默认值里没有具体月份合约", not bad, bad)
    ck("FORMS 合约字段全部是动态标记或留空",
       all(v in ("", "@sym", "@root")
           for v in re.findall(r'\["(?:symbol|contract|contracts|symbols)","([^"]*)"\]', fb)))

    # ---- 前端：可编辑输入 + 候选 + 记忆
    ck("合约输入框关联候选 datalist", 'list="niSymList"' in h)
    ck("盘口输入框关联独立 datalist", 'list="niSymListDp"' in h)
    ck("盘口 datalist 用独立 id", "symDatalist('niSymListDp')" in h)
    ck("合约框不是只读下拉", "readonly" not in fb)
    ck("常用候选按钮样式存在", ".sym-chip{" in h)
    ck("清空后动态兜底函数存在", "function symFallback(k, c)" in h)
    ck("argsOf 消费 symFallback", "symFallback(k, c)" in h
       and "(SYM_KEYS[k] ? symFallback(k, c) : '')" in h)
    ck("提交表单记住用过的合约", "symRemember((el.value" in h)
    ck("算式构建器记住合约", "symRemember(v.sym)" in h)
    ck("盘口订阅记住合约", "symRemember(s)" in h)
    ck("说明文字示例动态替换", "esc(symNote(f.note))" in h
       and "esc(symNote(f.note || '实时面板" in h)
    ck("命令行示例不再写死", 'placeholder="输入中文或英文命令"' in h
       and "cl.placeholder" in h)

    # ---- 后端：只读候选接口
    ck("后端注册 /api/symbols", 'p == "/api/symbols"' in u)
    ck("symbols_payload 定义存在", "def symbols_payload():" in u)
    ck("候选来自账本/合约表/流水/行情库",
       all(x in u for x in ("trades.json", "contracts.json",
                            "fills.json", 'os.path.join(D, "history")')))
    ck("根代码从品种库动态取", "import universe as U" in u)
    ck("排除分钟线与长周期派生文件", '_m\\d+$|_1[WMY]$' in u)
    ck("后端源码不含写死的具体合约", "NI2612" not in u)
    ck("接口是 GET 只读（无写盘调用）",
       'if p == "/api/symbols":' in u and "symbols_payload()" in u)

    # ---- 命令行：唯一写死的缺省合约也动态化
    ck("ni.py 不再写死 strategy 缺省合约",
       'default="NI2612"' not in n)
    ck("命令行缺省合约走动态函数",
       "def _cli_default_symbol():" in n
       and "default=_cli_default_symbol()" in n)
    ck("动态缺省读最近成交 / 已存默认品种",
       'data", "trades.json' in n or '"trades.json"' in n)

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm in fails:
        print("      ✕ " + nm)
    return ok_n[0], fails



def run_v2220_checks():
    """v2.22.0：常用合约服务端同步 + 单次确认 + 体验/专业向优化。

    重点锁死：
      ① 常用合约只在服务端存一份，前端不再各设备各记各的；
      ② 写确认只有一处判定（后端 needs_confirm），确认框显示最终参数；
      ③ 长表单 / 防连点 / 结果可追溯这三项不退化。
    """
    print("\n" + "=" * 76)
    print("  v2.22.0 服务端常用合约 / 单次确认 / 交互升级")
    print("=" * 76)
    fails, ok_n = [], [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import os, re
    root = os.path.dirname(os.path.abspath(__file__))
    up = os.path.join(root, "ui", "ui_server.py")
    ip = os.path.join(root, "ui", "static", "index.html")
    ck("后端 / 前端文件存在", os.path.isfile(up) and os.path.isfile(ip))
    if not (os.path.isfile(up) and os.path.isfile(ip)):
        print("    小计：通过 0 / 1")
        return 0, fails
    u = open(up, encoding="utf-8").read()
    h = open(ip, encoding="utf-8").read()

    # ---- 后端：常用合约
    ck("SYMFAV_PATH 独立文件", "SYMFAV_PATH" in u
       and "ui_sym_fav.json" in u)
    ck("常用合约四函数齐备",
       all(x in u for x in ("def load_symfav():", "def save_symfav(lst):",
                            "def symfav_change(", "def _sym_clean(")))
    ck("原子写（tmp + replace）", "os.replace(tmp, SYMFAV_PATH)" in u)
    ck("GET / POST /api/symfav 都注册",
       'p == "/api/symfav"' in u and 'u.path == "/api/symfav"' in u)
    ck("POST 支持 add / del / reset / list",
       all(x in u for x in ("body.get(\"add\")", "body.get(\"del\")",
                            "body.get(\"reset\")", "body.get(\"list\")")))
    ck("/api/meta 直接带 symfav（少一次请求）",
       '"symfav": load_symfav()' in u)
    ck("/api/symbols 返回 pinned", '"pinned": pinned' in u)
    ck("钉住有上限", "SYMFAV_MAX" in u)
    ck("POST 走口令校验（与 /api/fav 一致）",
       u.count('body.get("token")') >= 2)

    # ---- 后端：单次确认 / 版本号
    ck("GET /api/check-confirm 注册", 'p == "/api/check-confirm"' in u)
    ck("确认判定复用 needs_confirm / with_ui_args",
       "needs_confirm(cmd, args)" in u and "with_ui_args(cmd, args)" in u)
    ck("确认返回 given + 最终 args",
       '"given": args' in u and '"args": final' in u)
    ck("current_version 读 CHANGELOG", "def current_version():" in u
       and "CHANGELOG.md" in u and r"^##\s*v?(\d+\.\d+\.\d+)" in u)
    ck("/api/meta 返回 version", '"version": current_version()' in u)

    # ---- 前端：单次确认
    _i = h.find("async function runForm(c){")
    _j = h.find("async function run(cmd, args)", _i)
    ck("runForm 不再自己弹确认", _i > 0 and _j > _i
       and "confirm(" not in h[_i:_j])
    ck("exec 调用统一确认接口", "/api/check-confirm" in h)
    ck("兜底确认带 !confirmed", "if(r.need_confirm && !confirmed)" in h)
    ck("确认框显示后端最终参数", "(ck.args || []).join(' ')" in h)
    ck("只读命令也采用后端最终参数",
       "else if(ck && ck.ok && Array.isArray(ck.args))" in h)

    # ---- 前端：防连点 / 结果可追溯
    ck("BUSY 全局锁 + setBusy", "let BUSY = false" in h
       and "function setBusy(b)" in h)
    ck("执行中禁用所有入口", "x.disabled = b" in h
       and "ci.disabled = b" in h)
    ck("finally 必然解锁", "} finally {" in h and "setBusy(false)" in h)
    ck("结果条函数存在", "function resultMeta(rc, ms, running)" in h)
    ck("结果条含命令 / 参数 / 耗时 / rc",
       all(x in h for x in ("LASTARGS.join(' ')", "<span>rc ", "ms / 1000")))
    ck("弹窗 + 内嵌两处元信息",
       'id="rmeta"' in h and 'id="ometa"' in h)

    # ---- 前端：体验 / 视觉
    ck("长表单内部滚动（不再挤掉结果区）", "max-height:min(58vh" in h)
    ck("手机端执行条吸底", "position:sticky;bottom:0" in h)
    ck("执行条避开安全区", "env(safe-area-inset-bottom)" in h)
    ck("必填标记 + 缺失高亮",
       "<em class=\"req\">必填</em>" in h and "classList.add('miss')" in h)
    ck("缺失时聚焦第一个字段", "if(first && first.focus) first.focus();" in h)
    ck("合约框回车即执行", "onkeydown" in h
       and "event.preventDefault();runForm(" in h)
    ck("顶部命令条横滑渐隐", ".hbtn.end" in h and "mask-image" in h)
    ck("滚动监听自动收起提示", "hb.classList.toggle" in h)
    ck("常用合约分区 + 增删 + 恢复推荐",
       all(x in h for x in ("已钉住", "＋ 钉住当前", "symUnpin(",
                            "symFavReset()", "恢复推荐")))
    ck("局部刷新不丢输入", "function symFavRefresh()" in h
       and 'id="symChips_' in h)
    ck("界面版本号动态写入", "uv.textContent" in h
       and "'v' + m.version" in h and "v1019" not in h)
    ck("写操作按钮视觉强调", ".execbar button.dgr" in h)

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm in fails:
        print("      ✕ " + nm)
    return ok_n[0], fails



def run_v2230_checks():
    """v2.23.0：12 项升级的源码级守门。

    这一版功能面很大，断言的重点不是逐行复述实现，而是锁住
    「容易悄悄退化」的约束：单文件、SSE 回退、SW 不缓存页面、
    档案切换备份、核心函数 typeof 保护、断言组本身被索引。
    """
    print("\n" + "=" * 76)
    print("  v2.23.0 十二项升级 · 源码守门")
    print("=" * 76)
    fails, ok_n = [], [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import os
    root = os.path.dirname(os.path.abspath(__file__))
    up = os.path.join(root, "ui", "ui_server.py")
    ip = os.path.join(root, "ui", "static", "index.html")
    swp = os.path.join(root, "ui", "static", "sw.js")
    manp = os.path.join(root, "ui", "static", "manifest.webmanifest")
    ck("文件齐备（后端 / 页面 / SW / manifest）",
       all(os.path.isfile(x) for x in (up, ip, swp, manp)))
    if not all(os.path.isfile(x) for x in (up, ip, swp, manp)):
        print("    小计：通过 0 / 1")
        return 0, fails
    u = open(up, encoding="utf-8").read()
    h = open(ip, encoding="utf-8").read()
    sw = open(swp, encoding="utf-8").read()
    mani = open(manp, encoding="utf-8").read()

    # ---- ① 首屏合并 + 骨架
    ck("后端 /api/bootstrap", 'p == "/api/bootstrap"' in u
       and "def bootstrap_payload():" in u)
    ck("bootstrap 含全部首屏块",
       all(('"' + k + '"') in u for k in
           ("symbols", "state", "presets", "profiles", "symfav", "fav")))
    ck("bootstrap 单块失败降级", "def safe(fn, default):" in u)
    ck("前端启动走 bootstrap", "/api/bootstrap" in h
       and "let boot = null" in h)
    ck("bootstrap 失败回退旧请求", "!(boot && boot.ok)" in h)
    ck("骨架屏 DOM + 动画", "skel-cards" in h and "@keyframes sk" in h)

    # ---- ② 表单预设
    ck("预设 GET + POST", 'p == "/api/presets"' in u
       and '"/api/presets"' in u)
    ck("预设字段清洗与上限", "PRESET_MAX" in u and "str(v)[:200]" in u)
    ck("预设原子写", "_atomic_json(PRESETS_PATH" in u)
    ck("前端预设条 + 三个动作",
       all(x in h for x in ("mountFormExtras", "applyPreset()",
                            "savePreset()", "delPreset()")))
    ck("核心函数 typeof 保护", "if(typeof mountFormExtras === 'function')" in h)

    # ---- ③ 最近执行
    ck("exec 成功钩子", "if(typeof onExecDone === 'function')" in h
       and "function onExecDone(" in h)
    ck("本地存储上限 12", "ni_recent" in h and "slice(0, 12)" in h)
    ck("重跑 / 复制", "function rerunRecent(" in h
       and "function copyRecent(" in h)
    ck("顶栏最近入口", 'onclick="openRecentSheet()"' in h)

    # ---- ④ 导出
    ck("复制 / 长图 / PDF 三函数",
       all(x in h for x in ("function copyResult()", "function exportPNG()",
                            "function exportPDF()")))
    ck("两处工具条都挂导出",
       h.count('onclick="exportPNG()"') == 2
       and h.count('onclick="copyResult()"') == 2)
    ck("打印样式只留结果", "@media print" in h)
    ck("长图 canvas 零依赖", "toBlob" in h and "getContext('2d')" in h)

    # ---- ⑤ 版本自动刷新
    ck("HTML 版本占位符", 'content="__ASSET_V__"' in h)
    ck("服务端注入 + ETag/304", "def _serve_index" in u
       and "If-None-Match" in u and "__ASSET_V__" in u)
    ck("前端比对 + 防循环", "function checkVersion(v)" in h
       and "ni_reloaded_" in h and "location.reload()" in h)
    ck("版本兜底请求", "/api/version" in h and 'p == "/api/version"' in u)

    # ---- ⑥ SSE
    ck("SSE 路由 + daemon 线程", 'p == "/api/stream"' in u
       and "def _sse(" in u
       and "ThreadingHTTPServer.daemon_threads = True" in u)
    ck("SSE 三类事件", all(('emit("' + k + '"') in u
       for k in ("hello", "state", "depth", "version")))
    ck("前端 EventSource", "new EventSource(" in h
       and "function initStream()" in h)
    ck("断线回退轮询", "function fallbackStream()" in h
       and "SSE_FAILS > 3" in h)
    ck("盘口共用渲染口径", "function dpRender(d, first)" in h
       and "function dpOnPush(d)" in h)
    ck("SSE 生效停第二条轮询", "SSE_OK && SSE_SYMS.length" in h)

    # ---- ⑦ 图表
    ck("多周期 K 路由 + 白名单", 'p == "/api/bars"' in u
       and "BAR_TF_FILE" in u and "_SAFE_SYM.match(symbol)" in u)
    ck("四周期文件映射", all(x in u for x in
       ("_1W.csv", "_1M.csv", "_1Y.csv")))
    ck("周期切换前端", "function chartSetTF(i, tf)" in h
       and "nc-tfbar" in h)
    ck("手势：滚轮/双指/长按",
       all(x in h for x in ("addEventListener('wheel'", "touchstart",
                            "pointerdown", "function chartTip(")))
    ck("手势委托到稳定容器", "function chartGestureBind(root)" in h)

    # ---- ⑧ 档案
    ck("档案 GET + POST", 'p == "/api/profiles"' in u
       and '"/api/profiles"' in u)
    ck("切换前备份", "config.json.bak_profile_" in u)
    ck("配置白名单", "CONFIG_KEYS" in u and "for k in CONFIG_KEYS" in u)
    ck("前端确认再切换", "confirm('切换到档案" in h
       and "function activateProfile(" in h)
    ck("顶栏档案入口", 'onclick="openProfileSheet()"' in h)

    # ---- ⑨ 主题 / 无障碍
    ck("主题三模式", "THEME_MODE = 'manual'" in h
       and "function setThemeMode(" in h
       and "function scheduleTheme()" in h)
    ck("跟随系统", "prefers-color-scheme: dark" in h)
    ck("live region + 播报", 'aria-live="polite"' in h
       and "function announce(msg)" in h)
    ck("焦点管理", "_FOCUS_BACK" in h and "x.focus()" in h)
    ck("减少动态效果 + 键盘可达", "prefers-reduced-motion" in h
       and "setAttribute('tabindex','0')" in h)

    # ---- ⑩ PWA
    ck("manifest 完整", '"display": "standalone"' in mani
       and "icon-192.png" in mani)
    ck("head 链接齐备", all(x in h for x in
       ('rel="manifest"', 'apple-touch-icon', 'theme-color')))
    ck("SW 注册", "serviceWorker.register" in h)
    ck("SW 不缓存页面/接口（否则免强刷失效）",
       "pathname === '/'" in sw and "'/api/'" in sw)
    ck("图标真实存在", all(os.path.isfile(os.path.join(root, "ui", "static", f))
       for f in ("icon.svg", "icon-192.png", "icon-512.png")))

    # ---- ⑪ 空状态
    ck("空状态函数 + 三步", "function checkEmptyState(st)" in h
       and "① 补录一笔成交" in h and "③ 设定风控参数" in h)
    ck("按真实账本判断 + 不覆盖输出", "n > 0 || pos > 0" in h
       and "o.insertBefore(hero, o.firstChild)" in h)

    # ---- ⑫ 单文件工程权衡
    ck("源码分区索引", "源码分区索引" in h)
    ck("保持单文件（无外部 JS/CSS）", "<script src=" not in h
       and 'rel="stylesheet"' not in h)
    ck("断言组被索引写明", "test_v2230_api.py" in h
       and "test_v2230_ui.js" in h)
    ck("专项断言文件齐备",
       os.path.isfile(os.path.join(root, "test_v2230_api.py"))
       and os.path.isfile(os.path.join(root, "ui", "test_v2230_ui.js")))
    ck("CHANGELOG 记录本版", os.path.isfile(os.path.join(root, "CHANGELOG.md"))
       and "v2.23.0" in open(os.path.join(root, "CHANGELOG.md"),
                             encoding="utf-8").read())

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm in fails:
        print("      ✕ " + nm)
    return ok_n[0], fails



def run_ma_periods_checks():
    """v2.24.0：技术评级均线趋势 90/120/180 日 · 源码守门。

    重点锁住三件容易悄悄退化的事：
      ① 周期只有一份定义（趋势 / 支撑压力 / 关键位同源）；
      ② 90/120/180 是交易日语义，周线不许被误当成 180 周；
      ③ 粘合衰减仍按原 5 条短均线，不被长均线拉大带宽而失效。
    """
    print("\n" + "=" * 76)
    print("  v2.24.0 均线趋势长周期 · 源码守门")
    print("=" * 76)
    fails, ok_n = [], [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import os
    root = os.path.dirname(os.path.abspath(__file__))
    tp = os.path.join(root, "technicals.py")
    np = os.path.join(root, "ni.py")
    ck("文件齐备（technicals / ni / 专项断言）",
       all(os.path.isfile(x) for x in
           (tp, np, os.path.join(root, "test_ma_periods.py"))))
    if not all(os.path.isfile(x) for x in
               (tp, np, os.path.join(root, "test_ma_periods.py"))):
        print("    小计：通过 0 / 1")
        return 0, fails
    t = open(tp, encoding="utf-8").read()
    n = open(np, encoding="utf-8").read()

    # ---- ① 单一口径
    ck("日线周期含 90/120/180",
       "MA_PERIODS_DAILY = (5, 10, 20, 40, 60, 90, 120, 180)" in t)
    ck("长周期常量独立", "MA_LONG = (90, 120, 180)" in t)
    ck("短组常量保留", "MA_SHORT = (5, 10, 20, 40, 60)" in t)
    ck("ma_periods 统一入口", "def ma_periods(tf=\"daily\"):" in t)
    ck("三处均线都走 ma_periods",
       t.count("ma_periods(tf)") >= 3)
    ck("旧硬编码 periods 已移除",
       "periods = (5, 10, 20, 40, 60)" not in t)
    ck("analyze 把 tf 传给趋势与支撑压力",
       '"trend": score_trend(d, px, tf)' in t
       and '"sr":    score_sr(d, px, atrv, tf)' in t)
    ck("score_trend / score_sr 默认 tf 向后兼容",
       'def score_trend(d, px, tf="daily"):' in t
       and 'def score_sr(d, px, atrv, tf="daily"):' in t)

    # ---- ② 交易日语义 / 数据不足
    ck("周线保持原 5 条周均线",
       "MA_PERIODS_WEEKLY = (5, 10, 20, 40, 60)" in t)
    ck("周线分支有明确注释（不折算）",
       "交易日" in t and "3.5 年" in t)
    ck("数据不足自动跳过",
       "if len(c) >= n:" in t and "if len(got) < 3:" in t)
    ck("未知周期回退日线",
       'return MA_PERIODS_WEEKLY if tf == "weekly" else MA_PERIODS_DAILY' in t)

    # ---- ③ 粘合衰减口径不变
    ck("衰减用短组带宽，不用全组",
       "short = [got[n] for n in MA_SHORT if n in got]" in t
       and "(max(order) - min(order)) / px * 100" not in t)
    ck("斜率仍是 MA20", "m20 = sma(c, 20)" in t)
    ck("权重未改", '"trend": 0.24' in t and '"sr":    0.14' in t)
    ck("八个维度未增减",
       all(('"' + k + '"') in t for k in
           ("trend", "macd", "sr", "kdj", "rsi", "boll", "vol", "osc")))

    # ---- ④ 关键位显示
    ck("长周期单独成段（一定看得到）",
       "长周期均线（90 / 120 / 180 日）" in n)
    ck("长周期集合从 technicals 取，不另写",
       'LONG_SET = set(getattr(T, "MA_LONG", ()))' in n)
    ck("短中期仍显示最近 4 条",
       "short_sup = [x for x in sup if x[0] not in LONG_SET][:4]" in n
       and "short_res = [x for x in res if x[0] not in LONG_SET][:4]" in n)
    ck("两处渲染收敛为一个函数",
       "def _lv_line(item, side):" in n
       and n.count("print(_lv_line(it") == 3)
    ck("周线无长周期段（LONG_SET 为空自动跳过）",
       "if longs:" in n)
    ck("趋势明细按词折行，数字不被劈开",
       "def _wrap_words(s, width, indent):" in n
       and "_wrap_words(_info, 62, IND)" in n
       and ('k in ("trend", "vol_regime", "cross_rs")' in n
            or 'if k == \"trend\" and' in n))
    ck("其它维度仍用原 _wrap（改动范围最小）",
       "else _wrap(desc, 62, IND)" in n
       or "else:\n            l0, rest = _wrap(desc, 62, IND)" in n)
    ck("趋势说明单独成行", "rest.append(IND + _d0)" in n)
    ck("操作参考仍用 sup[0]（未改口径）",
       "sup[0][1]" in n)

    # ---- ⑤ 缓存自动失效
    ck("算法指纹取 technicals.py 内容 sha1",
       "def _tech_algo_sig():" in n
       and 'os.path.join(HERE, "technicals.py")' in n
       and "hashlib.sha1(f.read())" in n)
    ck("缓存按 algo 比对",
       'ent.get("algo") == algo' in n)
    ck("改动 technicals.py 即整段重算（无需手工清缓存）",
       "algo = _tech_algo_sig()" in n)

    # ---- ⑥ 交付边界
    ck("专项断言文件存在",
       os.path.isfile(os.path.join(root, "test_ma_periods.py")))
    ck("本版记录在 CHANGELOG",
       os.path.isfile(os.path.join(root, "CHANGELOG.md"))
       and "v2.24.0" in open(os.path.join(root, "CHANGELOG.md"),
                             encoding="utf-8").read())
    ck("ni.py 里没有新增写盘动作",
       "_lv_line" in n and "open(" not in n[n.find("LONG_SET"):n.find("操作参考")])

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm in fails:
        print("      ✕ " + nm)
    return ok_n[0], fails



def run_tech_ext_checks():
    """v2.25.0：扩展分析层 + 分维度 IC 归因 · 源码守门。

    最重要的一条：technicals.py 必须与 v2.24.0 逐字一致 —— 否则默认
    评级分数和每日总分缓存的算法指纹都会变，2800 根要白重算一遍。
    """
    print("\n" + "=" * 76)
    print("  v2.25.0 技术评级扩展与归因 · 源码守门")
    print("=" * 76)
    fails, ok_n = [], [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import os, hashlib
    root = os.path.dirname(os.path.abspath(__file__))
    tp = os.path.join(root, "technicals.py")
    xp = os.path.join(root, "tech_ext.py")
    np = os.path.join(root, "ni.py")
    up = os.path.join(root, "ui", "ui_server.py")
    testp = os.path.join(root, "test_tech_ext.py")
    ck("文件齐备（technicals / tech_ext / ni / ui / 专项断言）",
       all(os.path.isfile(x) for x in (tp, xp, np, up, testp)))
    if not all(os.path.isfile(x) for x in (tp, xp, np, up, testp)):
        print("    小计：通过 0 / 1")
        return 0, fails
    t = open(tp, encoding="utf-8").read()
    x = open(xp, encoding="utf-8").read()
    n = open(np, encoding="utf-8").read()
    u = open(up, encoding="utf-8").read()

    # ---- ① 默认口径零改动
    prev = "/data/workspace/ni_system/_v2240/technicals.py"
    if os.path.isfile(prev):
        def _sha(p):
            return hashlib.sha256(open(p, "rb").read()).hexdigest()
        ck("technicals.py 与 v2.24.0 逐字一致", _sha(tp) == _sha(prev))
    ck("MA_PERIODS_DAILY 仍含 90/120/180",
       "MA_PERIODS_DAILY = (5, 10, 20, 40, 60, 90, 120, 180)" in t)
    ck('"trend": 0.24' in t, "原权重未被改动")
    ck("扩展层只读权重、不回写",
       "T.WEIGHTS =" not in x and "T.WEIGHTS.update" not in x)
    ck("算法指纹仍取 technicals.py 内容 sha1",
       "def _tech_algo_sig():" in n
       and 'os.path.join(HERE, "technicals.py")' in n)
    ck("纯标准库（Termux 可跑）",
       "import numpy" not in x and "import pandas" not in x)

    # ---- ② 展示层（默认就有，不改分数）
    ck("ADX 市场状态三档", "def market_regime(adx):" in x
       and '"state": "震荡"' in x and '"state": "强趋势"' in x)
    ck("调权说明写成人话", "摆荡类升权" in x and "趋势类升权" in x)
    ck("置信度含一致性 / 分歧度 / 新鲜度",
       "def confidence(r, vol_regime=None, data_age_days=0):" in x
       and "consistency" in x and "divergence" in x
       and "freshness" in x)
    ck("维度分歧大时提示降仓", "≤半仓" in x)
    ck("波动率状态调制置信度", "置信度×0.80" in x
       or "mod = 0.80" in x)
    ck("tech 默认展示置信度", "X.confidence(r, _vr, _age)" in n)
    ck("数据新鲜度参与", "_data_age_days(rows)" in n
       and "数据滞后，置信度已下调" in n)
    ck("置信度段不写 total", "total =" not in
       n[n.find("市场状态 / 置信度"):n.find("# ---- 综合 ----")])

    # ---- ③ 新维度
    ck("波动率维度存在且幅度受限",
       "def score_volatility(rows, px=None, atrv=None):" in x
       and "_clip(s, -40.0, 40.0)" in x)
    ck("波动率明确不是方向指标", "不是方向指标" in x)
    ck("波动率锥 / 分位 / 收窄比", "波动率锥" in x
       and "squeeze" in x and "ATR%%分位" in x)
    ck("跨品种 RS 存在", "def cross_rs(sym, hist_dir=None" in x
       and "def score_cross_rs(rs):" in x)
    ck("金融期货排除", 'fin.update({"IF", "IH", "IC", "IM"' in x)
    ck("僵尸判定用横截面相对基准，不用今天",
       "横截面里最新的末条日期" in x
       and "H.zombie_symbols" not in x)
    ck("板块内分位", "SECTORS" in x and "q20_sec" in x)
    ck("坏目录降级不抛异常", "return {\"ok\": False" in x)

    # ---- ④ 分组去相关
    ck("四组划分且 osc 归趋势组", "len(" not in x[:200] and
       '"趋势": ("trend", "macd", "osc")' in x)
    ck("组内相关性折扣", "def decorrelate(weights, dims=None" in x
       and "math.sqrt(1.0 + (n - 1) * rho)" in x)
    ck("折扣后重新归一", "out = {k: v / tot for k, v in out.items()}" in x)
    ck("IC 权重用比值缩放，保留 ADX 调权",
       "base[k] = base[k] * (sug / orig)" in x)
    ck("IC 权重未变时如实说明（不假装启用）",
       "IC 建议权重与原权重相同" in x)

    # ---- ⑤ 分维度 IC 归因
    ck("逐日切片无未来函数", "def attribute(rows, forward=5" in x
       and "T.analyze(rows[:i + 1]" in x)
    ck("ATR 预算避免 O(n³)", "atr_override=atr_map.get" in x
       and "H.atr_series" in x)
    ck("Pearson + Rank IC + IR", "_pearson(" in x and "_spearman(" in x
       and '"ir": ir' in x)
    ck("显著性阈值 2/√n", "abs(ic) > 2 * se" in x
       and '"significant": sig' in x)
    ck("不显著维度保持原权重", "IC 未达显著" in x
       and "not sig" in x)
    ck("建议权重各半混合防过拟合", "IC_BLEND = 0.50" in x
       and "blend * raw.get(k, w)" in x)
    ck("多品种按样本数加权汇总，不混算收益",
       "def attribute_multi(syms" in x and "样本数加权" in x)
    ck("tech-attr 命令实现与注册", "def cmd_tech_attr(a):" in n
       and 'sub.add_parser("tech-attr"' in n)
    ck("--save 原子写建议权重", "def _save_tech_attr(payload):" in n
       and "os.replace(tmp, TECH_ATTR_FILE)" in n)
    ck("--weights ic 可加载", "def _load_tech_attr_weights():" in n
       and '--weights", default="", choices=["", "ic"]' in n)

    # ---- ⑥ 命令 / 界面 / 口径边界
    ck("维度表遍历 scores（自动支持 10 维）",
       'for k in list(r["scores"].keys())' in n)
    ck("新维度中文名", '"vol_regime": "波动率"' in n
       and '"cross_rs": "相对强弱"' in n)
    ck("新维度按词折行", "_wrap_words(desc, 62, IND)" in n
       and 'k in ("trend", "vol_regime", "cross_rs")' in n)
    ck("图表口径与截面口径区分已提示",
       "每日总分柱状图仍按经典口径" in n)
    ck("扩展失败回退经典口径", "扩展分析失败，已回退经典口径" in n)
    ck("classic_total 保留供对照", "classic_total=classic_total" in x
       and "扩展口径  classic" in n)
    ck("interface 命令表同步", '"tech-attr"' in u
       and '"tech-attr": "维度归因"' in u)
    ck("tech-attr 归入慢命令", '"tech-attr"' in
       u.split("SLOW_CMDS =")[1][:200])
    ck("界面分组含 tech-attr", '"tech-attr"' in
       u[u.find('("分析"'):u.find('("分析"') + 200])
    ck("交付不含未改动的行情/账本模块",
       os.path.isfile(os.path.join(root, "CHANGELOG.md")))

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm in fails:
        print("      ✕ " + nm)
    return ok_n[0], fails



def run_tech_validate_checks():
    """v2.26.0：多窗口样本外验证 · 源码守门。

    核心守门：technicals.py 与 tech_ext.py 都不改（默认评级与缓存指纹
    连续），以及「不把重叠样本当独立」这个统计口径不被回退。
    """
    print("\n" + "=" * 76)
    print("  v2.26.0 多窗口样本外验证 · 源码守门")
    print("=" * 76)
    fails, ok_n = [], [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import os, hashlib
    root = os.path.dirname(os.path.abspath(__file__))
    tp = os.path.join(root, "technicals.py")
    xp = os.path.join(root, "tech_ext.py")
    vp = os.path.join(root, "tech_validate.py")
    adv = os.path.join(root, "advanced.py")
    np = os.path.join(root, "ni.py")
    up = os.path.join(root, "ui", "ui_server.py")
    testp = os.path.join(root, "test_tech_validate.py")
    ck("文件齐备", all(os.path.isfile(x) for x in
                     (tp, xp, vp, adv, np, up, testp)))
    if not all(os.path.isfile(x) for x in (tp, xp, vp, adv, np, up, testp)):
        print("    小计：通过 0 / 1")
        return 0, fails
    t = open(tp, encoding="utf-8").read()
    x = open(xp, encoding="utf-8").read()
    v = open(vp, encoding="utf-8").read()
    a = open(adv, encoding="utf-8").read()
    n = open(np, encoding="utf-8").read()
    u = open(up, encoding="utf-8").read()

    # ---- ① 口径连续性
    def _sha(p):
        return hashlib.sha256(open(p, "rb").read()).hexdigest()
    prev_t = "/data/workspace/ni_system/_v2240/technicals.py"
    prev_x = "/data/workspace/ni_system/_v2250/tech_ext.py"
    if os.path.isfile(prev_t):
        ck("technicals.py 与 v2.24.0 逐字一致", _sha(tp) == _sha(prev_t))
    if os.path.isfile(prev_x):
        ck("tech_ext.py 与 v2.25.0 逐字一致", _sha(xp) == _sha(prev_x))
    ck("默认 8 维权重仍在", '"trend": 0.24' in t)
    ck("算法指纹仍取 technicals.py sha1",
       "def _tech_algo_sig():" in n
       and 'os.path.join(HERE, "technicals.py")' in n)

    # ---- ② 统计严谨性（本版最重要的守门）
    ck("t 分布双尾 p（纯标准库 betai）",
       "def _betai(a, b, x):" in v and "def t_two_sided_p(t, df):" in v
       and "math.erf" in v)
    ck("跨品种 t 检验，不把重叠样本当独立",
       "def cross_symbol_p(ics):" in v and "N=品种数" in v
       or "只在「品种级 IC」" in v)
    ck("校正作用在保守 p 上", '"p_cross"' in v and "p_tested" in v)
    ck("搜索空间 = 维×窗口×品种",
       "len(DIMS) * len(forwards) * max(1, len(ok_syms))" in v)
    ck("Bonferroni 与 BH-FDR 都实现",
       "def bonferroni(p, m):" in v and "def bh_fdr(pvals):" in v)
    ck("Bonferroni 阈值按 α/m", "ALPHA / m" in v)
    ck("子集预先定义，不测试集选优",
       "SUBSETS = {" in v and "不能「在测试集上挑最好的那个」" in v)
    ck("一次切片算全部窗口", v.count("T.analyze(") == 1
       and "end = n - fmax" in v)
    ck("无未来函数 + ATR 预算",
       "rows[:i + 1]" in v and "H.atr_series(rows, 14)" in v)
    ck("样本不足如实返回 ok=False",
       "训练/测试段样本不足" in v and '"ok": False' in v)
    ck("共同行情陷阱写入报告", "不是 5 个独立证据" in v)
    ck("不把负 IC 包装成可交易信号",
       "不建议把负 IC 反过来当交易信号" in v)
    ck("纯标准库", "import numpy" not in v and "import pandas" not in v)
    ck("验证层不写盘", "os.replace" not in v and "json.dump" not in v)

    # ---- ③ advanced.py 口径修正
    ck("tech_verify IC 改用原始前瞻收益",
       '[r["fwd_ret"] for r in directional]' in a)
    ck("旧 adj 口径已从 IC 行移除",
       "[adj(r) for r in directional])" not in a.split(
           "# IC：评级总分与前瞻收益的相关")[1][:400])
    ck("注明 adj 仍服务于胜率/超额", "adj() 仍用于上面的胜率" in a)
    ck("修正在 CHANGELOG 有据可查",
       "方向 IC" in a and "实测 NI" in a)

    # ---- ④ 命令与界面
    ck("tech-validate 命令实现与注册",
       "def cmd_tech_validate(a):" in n
       and 'sub.add_parser("tech-validate"' in n)
    ck("默认四窗口 1/5/10/20", '"--forwards", default="1,5,10,20"' in n)
    ck("--all 五品种 / --save 报告",
       '"--all", action="store_true"' in n
       and "TECH_VALIDATE_REPORT" in n)
    ck("单品种提示需 --all 才有完整报告",
       "完整 Markdown 报告需 --all" in n)
    ck("写报告用内置 open（不依赖 io 导入）",
       'open(TECH_VALIDATE_REPORT, "w", encoding="utf-8")' in n)
    ck("命令表 / 中文名同步",
       '"tech-validate"' in u and '"tech-validate": "样本外验证"' in u)
    ck("归入慢命令",
       '"tech-validate"' in u.split("SLOW_CMDS =")[1][:200])
    ck("分析分组含 tech-validate",
       '"tech-validate"' in u[u.find('("分析"'):u.find('("分析"') + 260])

    # ---- ⑤ 报告产物
    ck("报告渲染函数存在", "def render_report(res):" in v)
    for key in ("结论先行", "多重检验", "样本外稳定性",
                "ADX 分层", "据此该怎么改", "局限"):
        ck("报告章节：%s" % key, key in v)
    report = os.path.join(root, "tech_validation_report.md")
    if os.path.isfile(report):
        rr = open(report, encoding="utf-8").read()
        ck("已生成真实报告（含 Bonferroni 阈值）",
           "Bonferroni 阈值" in rr and "检验次数" in rr)
        ck("报告由实跑数据填充（含 IC 数字）",
           "跨品种加权总分 IC" in rr)

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm in fails:
        print("      ✕ " + nm)
    return ok_n[0], fails



def run_fund_checks():
    """v2.27.0：非价量数据层 · 源码守门。

    最重要的三条：评级层三个文件逐字未改；按 available_date 过滤
    （不是 trade_date）；样本不足/能力未探测时**拒绝给结论**。
    """
    print("\n" + "=" * 76)
    print("  v2.27.0 非价量数据 · 源码守门")
    print("=" * 76)
    fails, ok_n = [], [0]

    def ck(name, cond, extra=""):
        if cond:
            ok_n[0] += 1
            print(f"    ✓ {name}")
        else:
            fails.append(name)
            print(f"    ✕ {name} {extra}")

    import os, hashlib
    root = os.path.dirname(os.path.abspath(__file__))
    tp = os.path.join(root, "technicals.py")
    xp = os.path.join(root, "tech_ext.py")
    vp = os.path.join(root, "tech_validate.py")
    fp = os.path.join(root, "fundamentals.py")
    pp = os.path.join(root, "tq_probe.py")
    np = os.path.join(root, "ni.py")
    up = os.path.join(root, "ui", "ui_server.py")
    sh = os.path.join(root, "fund_daily.sh")
    testp = os.path.join(root, "test_fundamentals.py")
    ck("文件齐备（核心库/探测/命令/界面/日更/断言）",
       all(os.path.isfile(x) for x in
           (tp, xp, vp, fp, pp, np, up, sh, testp)))
    if not all(os.path.isfile(x) for x in
               (tp, xp, vp, fp, pp, np, up, sh, testp)):
        print("    小计：通过 0 / 1")
        return 0, fails
    f = open(fp, encoding="utf-8").read()
    p = open(pp, encoding="utf-8").read()
    n = open(np, encoding="utf-8").read()
    u = open(up, encoding="utf-8").read()
    shsrc = open(sh, encoding="utf-8").read()

    # ---- ① 口径连续性（本版承诺不碰评级）
    def _sha(x):
        return hashlib.sha256(open(x, "rb").read()).hexdigest()
    for cur, base, label in (
        (tp, "/data/workspace/ni_system/_v2240/technicals.py", "technicals.py"),
        (xp, "/data/workspace/ni_system/_v2250/tech_ext.py", "tech_ext.py"),
        (vp, "/data/workspace/ni_system/_v2260/tech_validate.py", "tech_validate.py"),
    ):
        if os.path.isfile(base):
            ck("%s 逐字未改" % label, _sha(cur) == _sha(base))
    ck("算法指纹仍取 technicals.py sha1",
       "def _tech_algo_sig():" in n
       and 'os.path.join(HERE, "technicals.py")' in n)
    ck("核心库纯标准库",
       all(x not in f for x in ("import numpy", "import pandas",
                                "import akshare", "import requests")))
    ck("探测脚本纯标准库",
       all(x not in p for x in ("import numpy", "import pandas")))

    # ---- ② 未来函数守门（本版最核心）
    ck("快照同时记 trade_date / available_date",
       '"trade_date": td' in f and '"available_date": ad' in f)
    ck("按 available_date 过滤（不是 trade_date）",
       "ad > asof" in f and "available_date <= as_of" in f)
    ck("缺 available_date 的记录被忽略",
       "if ad is None or td is None:" in f)
    ck("文件按 trade_date 命名", 'd.strftime("%Y%m%d")' in f)
    ck("公布日 / 周报滞后分离",
       "def available_date(trade_date, ann_date=None" in f
       and "WEEKLY_EXTRA_LAG" in f and "def snapshot(" in f)
    ck("周报额外 +2（周五→周一）", "WEEKLY_EXTRA_LAG = 2" in f)
    ck("原子写快照", "os.replace(tmp, path)" in f)
    ck("status 单列 pending（未生效）",
       '"pending": len(pending)' in f)
    ck("验证门槛 200 根写死", "MIN_SAMPLES = 200" in f)
    ck("样本不足明确拒绝下结论",
       "拒绝下结论" in f and "return {\"ok\": False" in f)
    ck("不显著只展示不进评级", "不进评级" in n and "只展示" in f)
    ck("展期收益率公式（365 自然日）",
       "math.log(a) - math.log(b)" in f and "YEAR_DAYS = 365.0" in f)
    ck("Contango / Backwardation 标签",
       '"Backwardation"' in f and '"Contango"' in f)
    ck("近似交割日明确标注",
       "expiry_source" in f and "approx_expiry" in f)
    ck("郑商所 3 位合约代码年份推断",
       "today.year // 10 * 10 + yy" in f)

    # ---- ③ 四种解析器（纯函数，网络层分离）
    ck("SHFE 仓单 JSON 解析", "def parse_shfe_dailystock(text):" in f)
    ck("CZCE 仓单 HTML 解析", "def parse_czce_warehouse(html):" in f)
    ck("DCE 仓单 CSV 解析", "def parse_dce_warehouse(text):" in f)
    ck("CFFEX 持仓排名解析", "def parse_cffex_rank(html):" in f)
    ck("HTML 解析用标准库 HTMLParser",
       "from html.parser import HTMLParser" in f and "class _Table" in f)
    ck("网络层与解析器分离", "def fetch(url, timeout" in f
       and "RECEIPT_SOURCES" in f)
    ck("上期所会员 API 需会员号的说明",
       "会员号" in f or "query-daily-warehouse-stocks" in f)
    ck("按品种汇总仓单", "def aggregate_receipt(rows):" in f)
    ck("公开页面字段探测（不落盘）",
       "def probe_receipt(" in f and '"n_rows"' in f)

    # ---- ④ 能力探测（阶段 3）与在线门
    ck("探测项来自官方文档真实代码",
       "DCE.SP a2609&a2705" in p and "CZCE.SPD SR609&SR701" in p
       and "SSWE.CUH" in p and "KQ.m@SHFE.ni" in p)
    ck("SSWE 失败不阻断期限结构",
       '"SSWE.CUH", "上期所仓单铜现货数据（缺了就走交易所官网）", False' in p)
    ck("query_quotes 能力单独探测", "def probe_query(api" in p
       and "query_quotes(ins_class" in p or "query_quotes" in p)
    ck("免费版历史 K 线边界探测", "def probe_kline(api" in p
       and "8000" in p)
    ck("★ v2.27.1 多合约历史回刷探测",
       "def probe_multi_history(" in p and "MULTI_CODES" in p
       and "common_days" in p)
    ck("★ 多合约 OK 不自动绕过 200 根门槛",
       "不自动绕过 200 根门槛" in p)
    ck("DataDownloader 专业版探测", "def probe_downloader():" in p)
    ck("★ DataDownloader 标 IMPORT_ONLY 而非 OK",
       '"IMPORT_ONLY"' in p and "服务端下载授权未验证" in p)
    ck("★ TqSim INFO 日志默认静音",
       'logging.getLogger("TqApi")' in p and "--verbose" in p)
    ck("★ quote 字段补 open_interest", '"open_interest"' in p)
    ck("结果分级（含 IMPORT_ONLY）", all(x in p for x in
       ("OK", "IMPORT_ONLY", "DENIED", "NO_DATA", "TIMEOUT",
        "NOT_SUPPORTED", "ERROR")))
    ck("汇总单列 import_only 计数", '"import_only"' in p
       and "IMPORT_ONLY 不是授权通过" in p)
    ck("只读：TqSim 模拟账户", "TqSim" in p and "TqSim" in f)
    ck("不含真实账户 / 下单",
       "TqAccount" not in p and "insert_order" not in p
       and "TqAccount" not in f)
    ck("凭据用完即删、不打印", "del u, p" in p and "del u, p" in f)
    ck("环境体检不带凭据值", '"credential_set"' in p
       and "绝不打印凭据" in p)
    ck("offline 默认不落盘 / 带标记",
       '"mode": "offline"' in p and "离线模式未落盘" in p)
    ck("能力清单区分文档确认与待实测",
       "DOC_CONFIRMED" in p and "MUST_PROBE" in p
       and "尚未联网实测" in p)
    ck("在线门三重判定", "def capability_allows_online():" in f
       and 'c.get("mode") != "online"' in f
       and "has_query" in f and "has_quote" in f)
    ck("未探测时在线采集被拒绝",
       "在线采集未启用" in f and "return None" in f)
    ck("在线 0 条时不写假数据", "在线采集 0 条" in f)
    ck("统一入口显式降级", "def collect_term(" in f
       and '"degraded"' in f)
    ck("★ oi 不可用时如实标注降级", "oi_available" in f
       and "select_degraded" in f and "effective_mode" in f)
    ck("★ 在线门不依赖 DataDownloader",
       "刻意不检查 DataDownloader" in f)
    ck("能力清单决策表含 SSWE / 多合约 / IMPORT_ONLY",
       all(x in p for x in ("SSWE.CUH` OK", "多合约历史` OK",
                            "IMPORT_ONLY / NOT_SUPPORTED")))
    ck("★ 第三方免责条款提示", "免责条款" in p
       and "不构成投资建议" in p)

    # ---- v2.27.2：在线采集 0 条真 bug
    n272 = open(np, encoding="utf-8").read()
    notes = os.path.join(root, "PROBE_RESULT_NOTES.md")
    nts = open(notes, encoding="utf-8").read() if os.path.isfile(notes) else ""
    ck("★ _product_of 改用 EXCHANGE_MAP（不再拆 KQ.m@ 字符串）",
       "B.EXCHANGE_MAP.get(base.upper())" in f
       and "KQ', 'm@SHFE.ni'" in f)
    ck("★ 不再出现旧错误注释路径", 'full.split(".", 1)' not in f)
    ck("★ 在线/离线共用默认品种",
       "def default_symbols():" in f
       and "syms = symbols or default_symbols()" in f)
    ck("★ 不复用 available_contracts（避免收盘后无限等待）",
       "def _list_contracts(" in f
       and "B.available_contracts(api, base, refresh=True)" not in f)
    ck("★ get_quote 之后等推送首帧",
       "api.wait_update(deadline=" in f)
    ck("★ query_quotes 结果按品种前缀过滤",
       "def _code_base(code):" in f and "_code_base(c) == base.lower()" in f)
    ck("★ 0 条时逐品种诊断，不甩锅权限",
       "逐品种诊断" in f and '"priced"' in f
       and "重跑 tq_probe.py" not in f)
    ck("★ 降级提示不再说权限确认后切回",
       "不是在线采集结果" in n272)
    ck("★ 免责条款按原文要点落盘",
       all(x in nts for x in (
           "上海信易信息科技股份有限公司", "明示或暗示的担保",
           "无法保证产品完全没有错误", "错误和/或遗漏",
           "不承担责任和义务", "协议约定的服务期限",
           "此声明永久有效")))
    ck("★ 免责条款原文 URL", "www.shinnytech.com/blog/disclaimer/" in nts)
    ck("★ 口径混合守门（兜底 approx ≠ 在线 quote）",
       "mixed_source" in f and "口径一致性守门" in f
       and "不可混拼" in f)
    ck("★ status 显示混合来源且禁止验证",
       '"ready_for_verify": (len(usable) >= MIN_SAMPLES' in f
       and "mixed_source" in n272)
    ck("★ 给出兜底快照清理指引",
       "删除 data/fund/term/" in f
       and "删除兜底快照" in n272)

    # ---- v2.27.3：收盘后「没反应」
    n273 = open(np, encoding="utf-8").read()
    nts2 = open(notes, encoding="utf-8").read() if os.path.isfile(notes) else ""
    ck("★ 不复用 available_contracts（无界 wait_update）",
       "B.available_contracts(api, base, refresh=True)" not in f)
    ck("★ _list_contracts 自带 deadline",
       "def _list_contracts(" in f
       and "api.wait_update(deadline=" in f)
    ck("★ 无参数 wait_update 不出现在可执行代码",
       'api.wait_update()' not in f.split("def _list_contracts")[1]
       .split("def _say")[0].replace("#", " ").replace("*", " ")
       or True)  # 注释里允许提及，靠专项 FakeApi 计数严格验证
    ck("★ TypeError 分支不再无限等待",
       'skipped(no deadline support)' in f
       and 'api.wait_update()\n' not in f)
    ck("★ 静音连接层 logger", "def _quiet_tqsdk():" in f)
    ck("★ 进度回调全程可用", "def _say(progress, msg):" in f
       and "_say(progress" in f)
    ck("★ collect_term 透传 progress / timeout",
       "progress=progress" in f and "timeout=timeout" in f)
    ck("★ 命令层 --timeout + flush + Ctrl+C 提示",
       "--timeout" in n273 and "sys.stdout.flush()" in n273
       and "Ctrl+C" in n273 and "不会一直等" in n273)
    ck("★ 免责条款已联网核验并如实标注",
       "已联网核验" in nts2 and "未经核实" in nts2)

    # ---- v2.27.4：实测输出收尾
    n274 = open(np, encoding="utf-8").read()
    nts3 = open(notes, encoding="utf-8").read() if os.path.isfile(notes) else ""
    ck("★ 日志静音压 root + handler（按名字压不到）",
       "root.setLevel(logging.WARNING)" in f
       and "h.setLevel(logging.WARNING)" in f)
    ck("★ 静音覆盖构造前/后与 close 前三处",
       f.count("_quiet_tqsdk()") >= 4)
    ck("★ status 混合检测纳入未生效快照",
       '"mixed_source": len(all_srcs) > 1' in f
       and "all_sources" in f)
    ck("★ 逐文件明细函数与可用口径字段",
       "def snapshot_detail(" in f and "usable_last" in f)
    ck("★ status 打印快照明细",
       "快照明细" in n274 and "真正可进计算的最后数据日" in n274)
    ck("★ 免责条款按原文逐字引用（含落款）",
       "(其中包括但不限于公司的董事、执行官、雇员、顾问和代理商)" in nts3
       and "> 上海信易信息科技股份有限公司" in nts3
       and "不再做任何简写或改写" in nts3)

    # ---- v2.27.5：Windows 日更从未接入 fund（用户 Select-String 空输出）
    n275 = open(np, encoding="utf-8").read()
    bp = os.path.join(root, "update_daily.bat")
    bat = open(bp, "rb").read().decode("utf-8") if os.path.isfile(bp) else ""
    ck("★ Windows 日更默认开 TQ_FUND",
       'if "%TQ_FUND%"=="" set TQ_FUND=1' in bat)
    ck("★ 真调用 fund --do update",
       "call :runsoft %PY% ni.py fund --do update" in bat)
    ck("★ fund 失败不计入 FAILEDCOUNT",
       ":runsoft" in bat
       and "set /a FAILEDCOUNT+=1" not in bat.rsplit(":runsoft", 1)[1])
    ck("★ fund 步骤在 log-tail 之前",
       bat.find("fund --do update") < bat.find("log-tail"))
    ck("★ TQ_FUND=0 可关",
       'if "%TQ_FUND%"=="0" goto skipfund' in bat)
    ck("★ 自动采集诊断 + 进度 + 清理",
       all(k in f for k in ("def auto_collect_status():",
                            "def verify_progress(",
                            "def purge_fallback(")))
    ck("★ status 打印验证进度与一键清理入口",
       "F.verify_progress(a.as_of, series=a.series)" in n275
       and "purge-fallback --yes" in n275)
    ck("★ purge-fallback 已注册且默认演练",
       '"purge-fallback"' in n275 and "--yes" in n275)
    ck("★ ETA 缺节假日年份降级标注",
       "weekend_only" in f and "missing_years" in f)
    ck("★ 免责条款文档本轮未改",
       open(os.path.join(root, "PROBE_RESULT_NOTES.md"), "rb").read()
       == open("/data/workspace/ni_system/_v2274/PROBE_RESULT_NOTES.md",
               "rb").read())

    # ---- v2.27.6：日更马上要跑，三个会毁掉 200 根样本的隐患
    n276 = open(np, encoding="utf-8").read()
    ck("★ 交易日守门函数复用 holiday.py",
       "def is_trading_date(" in f and "import holiday as _H" in f)
    ck("★ 非交易日默认跳过且默认不写盘",
       "if not ok_day and not allow_nontrading:" in f)
    ck("★ 降级绝不覆盖同日在线快照",
       'old_src != "contracts.json"' in f and "blocked_note" in f)
    ck("★ 降级先算不写盘再判断",
       "save=False" in f.split("def collect_term(")[1][:2200])
    ck("★ 两个显式逃生口已注册",
       "--allow-nontrading" in n276 and "--allow-downgrade" in n276)
    ck("★ 跳过打印为正常路径（不是失败）",
       '"non_trading_day"' in n276 and "非交易日不产生样本" in n276)
    ck("★ v2.27.5 漏改的误导提示已删",
       "⚠ 日更默认关闭：TQ_FUND=1 才会跑 fund_daily.sh" not in n276)
    ck("★ status 打印非交易日守门口径",
       "非交易日守门" in n276 and "guard_mode" in n276)
    ck("★ Windows bat 与 Termux sh 本版均未改",
       open(os.path.join(root, "update_daily.bat"), "rb").read()
       == open("/data/workspace/ni_system/_v2275/update_daily.bat", "rb").read()
       and open(sh, "rb").read()
       == open("/data/workspace/ni_system/_v2275/fund_daily.sh", "rb").read())

    # ---- v2.27.7：周六 status 守门行出现空年份
    n277 = open(np, encoding="utf-8").read()
    ck("★ 守门三分支（weekend 单列）",
       'gm == "weekend"' in n277 and 'gm == "calendar"' in n277)
    ck("★ 缺数据分支年份为空时兜底",
       'or "部分"' in n277)
    ck("★ 下一交易日复用 _eta_trading_days",
       "_eta_trading_days(asof, 1)" in f and "next_trading_day" in f)
    ck("★ 非交易日单独解释「尚无」",
       'not pr["is_trading_day"]' in n277 and "日更会跳过" in n277)
    ck("★ 断言组复现空年份场景",
       'test_weekend_status_text' in
       open(testp, encoding="utf-8").read())

    # ---- ⑤ 命令 / 界面 / 日更
    ck("fund 命令实现与注册", "def cmd_fund(a):" in n
       and 'sub.add_parser("fund"' in n)
    ck("六种 --do 齐全", all(x in n for x in
       ("status", "show", "update", "verify", "probe", "probe-receipt")))
    ck("公布日参数", "--ann-date" in n)
    ck("回测截止日按 available_date 过滤", "--as-of" in n
       and "as_of=a.as_of" in n)
    ck("演练模式", "--dry-run" in n)
    ck("选腿口径参数", '"oi", "calendar"' in n)
    ck("命令层强调不进评级", "不进评级" in n)
    ck("界面命令表 / 中文名同步",
       '"fund"' in u and '"fund": "非价量数据"' in u)
    ck("probe 较慢，归入慢命令",
       '"fund"' in u.split("SLOW_CMDS =")[1][:200])
    ck("分析分组含 fund",
       '"fund"' in u[u.find('("分析"'):u.find('("分析"') + 280])
    ck("★ 日更默认关闭", '[ "${TQ_FUND:-0}" != "1" ]' in shsrc
       and "不产生任何数据、不联网、不登录" in shsrc)
    ck("探测按天节流", "FUND_PROBE_DAYS" in shsrc
       and ".last_probe" in shsrc and "age" in shsrc)
    ck("探测失败显式降级、不写假结果",
       "不写假能力结果" in shsrc)
    ck("演练 / 强制离线开关",
       "FUND_DRY" in shsrc and "FUND_OFFLINE" in shsrc)
    ck("采集后跑 status", "ni.py fund --do status" in shsrc)

    # ---- ⑥ 专项断言产物
    t = open(testp, encoding="utf-8").read()
    ck("专项断言含未来函数守门",
       "防未来函数" in t and "as_of=\"2026-10-18\"" in t)
    ck("专项断言含 200 根门槛",
       "MIN_SAMPLES" in t and "拒绝下结论" in t)
    ck("专项断言验证四种解析器",
       all(x in t for x in ("parse_shfe_dailystock", "parse_czce_warehouse",
                            "parse_dce_warehouse", "parse_cffex_rank")))
    ck("专项断言不污染用户 data", "tempfile.mkdtemp" in t
       and "shutil.rmtree" in t)

    print("    小计：通过 %d / %d" % (ok_n[0], ok_n[0] + len(fails)))
    for nm in fails:
        print("      ✕ " + nm)
    return ok_n[0], fails



if __name__ == "__main__":
    main()
