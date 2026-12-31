#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""UI 端到端自测：同一进程内起服务，用 urllib 验证。

重点：
  1. 中文导航 / 手机适配是否落地
  2. 中文命令名能否执行
  3. 写操作保护是否仍生效
  4. 表单默认参数是否真能跑通（参数名不匹配会在这里暴露）
"""
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import ui_server as U

BASE = "http://127.0.0.1:8791"
OK = FAIL = 0


def get(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=90) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def post(path, obj):
    data = json.dumps(obj).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def jget(path):
    s, r = get(path)
    try:
        return s, json.loads(r)
    except Exception:
        return s, {"raw": r}


def ck(name, cond, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  ✓ " + name)
    else:
        FAIL += 1
        print("  ✗ " + name + "   " + str(extra)[:260])


def main():
    U.SERVER = U.ThreadingHTTPServer(("127.0.0.1", 8791), U.Handler)
    threading.Thread(target=U.SERVER.serve_forever, daemon=True).start()

    print("== 1. 页面与元信息 ==")
    s, body = get("/")
    ck("首页 200", s == 200)
    ck("导航中文化（技术评级）", "技术评级" in body)
    ck("手数/品种代码等字段中文", "品种代码" in body and "手数" in body)
    ck("含手机媒体查询", "@media (max-width:760px)" in body)
    ck("含安全区适配", "viewport-fit=cover" in body and "safe-area-inset" in body)
    ck("表单可折叠", "toggleFold" in body)
    ck("字号调节存在", "zoom(-1)" in body)

    print("== 1b. 独立结果窗口 ==")
    ck("结果窗口容器存在", 'id="rmodal"' in body and 'id="rout"' in body)
    ck("结果窗口默认隐藏", ".rmodal.show{display:flex}" in body
       and 'aria-hidden="true"' in body)
    ck("结果窗口带标题与关闭按钮", 'id="rmodalT"' in body and "closeResult()" in body)
    ck("支持弹出/内嵌切换", "toggleResultMode" in body and "openResult" in body)
    ck("支持系统新窗口打开", "popoutResult" in body)
    ck("结果窗口内同步风控提示", 'id="rmodalAlert"' in body)
    ck("关闭方式：ESC / 点空白", 'e.key === \'Escape\'' in body
       and "e.target === this" in body)

    s, m = jget("/api/meta")
    # 命令数会随功能新增而增长，这里校验「数量合理 + 每条都有中文名」而非写死数字
    _zh = m.get("zh", {})
    ck("meta 命令数 >= 64", len(_zh) >= 64, len(_zh))
    ck("每条命令都有中文名", all(v for v in _zh.values()), sum(1 for v in _zh.values() if not v))
    zh = m["zh"]

    print("== 2. 中文命令名执行 ==")
    cases = [("账户总览", ""), ("技术评级", "--symbol NI2612"),
             ("关键价位", "--symbol NI2612"), ("实时报价", "--symbol NI2612")]
    for z, args in cases:
        s, j = jget("/api/run?cmd=%s&args=%s" % (urllib.parse.quote(z),
                                                 urllib.parse.quote(args)))
        ck("中文「%s」可执行" % z,
           j.get("rc") == 0 and len(j.get("out") or "") > 20,
           (j.get("error") or j.get("out") or "")[:180])

    print("== 3. 写操作保护 ==")
    s, j = jget("/api/run?cmd=open&args=" + urllib.parse.quote("--symbol NI2612 --qty 1"))
    ck("GET 开仓被拦截 403", s == 403 and j.get("need_confirm"), j)
    s, j = jget("/api/run?cmd=%s&args=%s" % (urllib.parse.quote("开仓"),
                                             urllib.parse.quote("--symbol NI2612")))
    ck("中文名写操作同样拦截", s == 403, s)
    s, j = jget("/api/run?cmd=history&args=" + urllib.parse.quote("--do show --symbol NI"))
    ck("history --do show 不误拦", s == 200 and not j.get("need_confirm"),
       (j.get("error") or "")[:150])

    print("== 4. 表单默认参数实跑（参数名不匹配的会在此暴露） ==")
    # 与前端 argsOf 逻辑一致：有默认值且非空的字段才拼 --k v
    FORMS = {
        "tech": [("symbol", "NI2612")], "levels": [("symbol", "NI2612")],
        "quote": [("symbol", "NI2612")], "contract": [("symbol", "NI2612")],
        "stress": [("symbol", "NI2612")],
        "plan": [("symbol", "NI2612"), ("style", "intraday"), ("side", "long"), ("qty", "1")],
        "breakeven": [("symbol", "NI2612")],
        "card": [("symbol", "NI2612"), ("style", "intraday"), ("side", "long"),
                 ("qty", "1"), ("format", "html")],
        "bt-real": [("symbol", "NI"), ("style", "swing")],
        "tech-verify": [("symbol", "NI"), ("forward", "5")],
        "screener": [], "review": [], "status": [], "watch": [],
        "today": [], "portfolio": [], "signif": [], "check": [],
    }
    for cmd, fields in FORMS.items():
        args = []
        for k, v in fields:
            if v:
                args += ["--" + k, v]
        s, j = jget("/api/run?cmd=%s&args=%s" % (urllib.parse.quote(cmd),
                                                 urllib.parse.quote(" ".join(args))))
        out = (j.get("out") or "") + (j.get("err") or "")
        # 参数名写错时 argparse 会打印 usage / unrecognized；业务拒绝不算参数错误
        bad_arg = ("usage:" in out or "unrecognized" in out
                   or "invalid " in out or "缺少" in out)
        ck("%s（%s）" % (zh.get(cmd, cmd), cmd), not bad_arg and len(out) > 20,
           out[:200])

    print("== 4b. 结构化表格（界面渲染真表格，不再是一长串文本） ==")
    s, j = jget("/api/run?cmd=compound&args=--rate%200.10%20--years%2040")
    out = j.get("out") or ""
    ck("服务端自动补 --table", "--table" in (j.get("args") or []), str(j.get("args")))
    ck("输出含 NITABLE 结构", "<!--NITABLE:" in out)
    ck("表格为合法 JSON", (lambda: (json.loads(re.search(
        r"<!--NITABLE:([\s\S]*?)-->", out).group(1))["columns"] == [
        "年份", "期初本金", "追加", "目标权益", "实际权益", "达标率", "状态"]))()
        if "<!--NITABLE:" in out else False)
    ck("复利命令 rc=0", j.get("rc") == 0)

    print("== 4c. 天勤量化（tq.py）接入界面 ==")
    s, j = jget("/api/meta")
    cmds = j.get("commands") or []
    ck("tq 命令已进白名单",
       all(c in cmds for c in ["tq-doctor", "tq-strategies",
                               "tq-backtest", "tq-update"]),
       str([c for c in ["tq-doctor", "tq-strategies", "tq-backtest", "tq-update"]
            if c not in cmds]))
    ck("新增「量化」分组",
       any(g[0] == "量化" for g in (j.get("groups") or [])),
       str([g[0] for g in (j.get("groups") or [])]))
    ck("tq 命令有中文名",
       all((j.get("zh") or {}).get(c) for c in
           ["tq-doctor", "tq-strategies", "tq-backtest", "tq-update"]))

    s, j = jget("/api/run?cmd=tq-strategies")
    ck("策略清单可执行（走 tq.py 而非 ni.py）",
       j.get("rc") == 0 and "Dual Thrust" in (j.get("out") or ""),
       (j.get("error") or j.get("out") or "")[:200])

    s, j = jget("/api/run?cmd=tq-update&args=" + urllib.parse.quote("--symbol NI2612"))
    ck("tq-update 写保护生效（403）", s == 403 and j.get("need_confirm"), str(s))

    # 参数名是否与 tq.py argparse 对齐：写错会打印 usage:/unrecognized
    bad = []
    for cmd, args in [("tq-backtest",
                       "--symbol NI2612 --strategy all --period 60 "
                       "--start 2026-04-01 --end 2026-10-12 --balance 29518 "
                       "--stop-atr 0 --qty 1")]:
        s2, j2 = jget("/api/run?cmd=%s&args=%s" % (cmd, urllib.parse.quote(args)))
        ck("回测自动补 --table", "--table" in (j2.get("args") or []),
           str(j2.get("args")))
        o = (j2.get("out") or "") + (j2.get("err") or "")
        if ("usage:" in o or "unrecognized" in o or "invalid " in o):
            bad.append((cmd, o[:160]))
    ck("回测表单参数名与 tq.py 对齐", not bad, str(bad))

    print("== 4d. 实时盘口（常驻订阅面板） ==")
    s, j = jget("/api/depth/status")
    ck("盘口状态接口可用", s == 200 and j.get("ok") and "live" in j, str(j)[:160])

    s, j = jget("/api/depth?symbols=" + urllib.parse.quote("NI2612,SS2612")
                + "&wait=2")
    rows = j.get("rows") or []
    ck("盘口返回多合约快照", s == 200 and len(rows) == 2, str(j)[:200])
    ck("快照含档位/统计字段",
       rows and all(all(k in r for k in ("symbol", "last", "change_pct",
                                         "bids", "asks", "oi", "volume"))
                    for r in rows),
       str([r.get("symbol") for r in rows]))
    ck("未连上时自动降级且不死等",
       rows and all(r.get("last", 0) > 0 for r in rows),
       str([(r.get("symbol"), r.get("last"), r.get("source")) for r in rows]))

    html = open(os.path.join(HERE, "static", "index.html"), encoding="utf-8").read()
    ck("界面含盘口面板样式", ".dp-card" in html and ".dp-row" in html)
    ck("界面含盘口渲染函数",
       "function renderDepth" in html and "function dpLadder" in html
       and "function dpCard" in html)
    ck("盘口走实时面板而非 CLI",
       '"tq-quote":{live:true' in html.replace(" ", ""),
       "FORMS 中 tq-quote 未标 live")
    # ⚠ LIVE 里存的是 function(){...}，含嵌套 }，用 [^}]* 会在第一个 } 就截断。
    #   改成从 "const LIVE = {" 起，一直取到配对的 "};" 为止。
    i = html.find("const LIVE = {")
    live = ""
    if i >= 0:
        depth, j = 0, i + len("const LIVE = {") - 1
        while j < len(html):
            if html[j] == "{":
                depth += 1
            elif html[j] == "}":
                depth -= 1
                if depth == 0:
                    live = html[i + len("const LIVE = {"):j].replace(" ", "")
                    break
            j += 1
    # ⚠ 写法有两种：直接 "tq-quote":renderDepth，或包成函数（延迟求值，
    #   避免图表自测截取前半段时 renderDepth 尚未定义而抛 ReferenceError）。
    #   断言只认「键已登记 + 落到 renderDepth」，不绑死具体写法。
    L_ = live.lower()
    ck("LIVE 派发表已登记 tq-quote",
       '"tq-quote":' in L_ and "renderdepth" in L_,
       "LIVE 缺 tq-quote → 会走 CLI 出纯文本")
    ck("LIVE 派发表已登记 depth（行情组·盘口深度）",
       '"depth":' in L_ and "renderdepth" in L_,
       "LIVE 缺 depth → 菜单点「盘口深度」会走 CLI，出纯文本且无订阅控件")
    ck("FORMS 中 depth 标 live",
       '"depth":{live:true' in html.replace(" ", ""), "FORMS 中 depth 未标 live")
    ck("盘口支持自定义合约输入",
       'id="dpSym"' in html and "dpApply" in html)

    print("== 4e. 侧栏大分类折叠 ==")
    ck("分类标题可点击（nav-g 带 data-k）",
       'class="nav-g' in html and "data-k=" in html,
       "nav-g 缺 data-k → 无法记录展开状态")
    ck("子项容器存在（nav-wrap）", "nav-wrap" in html,
       "缺 nav-wrap → 展开/收起无法作用于整组")
    ck("默认收起（.nav-wrap 无 open 时 display:none）",
       re.search(r"\.nav-wrap\{display:none\}", html.replace(" ", "")) is not None,
       "缺 .nav-wrap{display:none} → 收起不生效，仍是全展开")
    ck("展开态样式 .nav-wrap.open", ".nav-wrap.open" in html.replace(" ", ""),
       "缺 .nav-wrap.open → 点击后不显示命令")
    ck("箭头随展开旋转", ".nav-g.open .arw" in html or ".nav-g.open.arw" in html,
       "缺旋转样式 → 看不出展开/收起")
    ck("存在 navToggle 折叠函数", "functionnavToggle(" in html.replace(" ", ""),
       "缺 navToggle → 点击分类标题无反应")
    ck("存在 navReveal（选中命令自动展开）", "functionnavReveal(" in html.replace(" ", ""),
       "缺 navReveal → 从命令面板点击时侧栏高亮在收起组内，看不见")
    ck("pick 内调用 navReveal",
       re.search(r"functionpick\([^)]*\)\{[^}]{0,200}navReveal\(", html.replace(" ", "")) is not None,
       "pick 未调 navReveal → 高亮项可能藏在收起分组里")
    ck("展开状态持久化", "ni_navopen" in html,
       "缺 ni_navopen → 刷新后恢复全展开，折叠偏好丢失")
    ck("navLoadOpen 在 renderNav 之前调用",
       html.index("navLoadOpen()") < html.rindex("renderNav(GROUPS)"),
       "顺序反了 → 用户偏好被默认策略覆盖")
    ck("分组显示命令数量", 'class="cnt"' in html,
       "缺计数 → 收起时不知道组内有多少命令")

    print("== 6. 长命令流式输出 ==")
    ck("history 归入联网长命令", "history" in U.NET_CMDS,
       "缺 → 批量更新被 120s 超时掐断")
    ck("cache 归入联网长命令", "cache" in U.NET_CMDS, "")
    ck("cache 已接入界面", "cache" in U.ALL_CMDS, "界面缺缓存管理入口")
    ck("cache --do status 属只读",
       U.needs_confirm("cache", ["--do", "status"]) is False,
       "只读用法被误判为写操作")
    ck("cache --do refresh 需确认",
       U.needs_confirm("cache", ["--do", "refresh"]) is True, "写操作没拦住")
    _, env = U._build_argv_env("cache", ["--do", "status"])
    ck("子进程关闭输出缓冲", env.get("PYTHONUNBUFFERED") == "1",
       "缺 → 输出要等进程结束才 flush，界面仍看不到进度")
    jid = U.job_start("cache", ["--do", "status"])
    ck("可启动后台任务", jid is not None, "job_start 返回 None")
    if jid:
        since, buf, t0 = 0, "", time.time()
        while time.time() - t0 < 120:
            s = U._job_snapshot(jid, since)
            if s is None:
                break
            buf += s["chunk"]
            since = s["next"]
            if s["done"]:
                break
            time.sleep(0.3)
        # ⚠ _job_snapshot 只返回 chunk（增量设计，避免每次轮询回传全量），
        #   没有 buf 字段。要拿全量就用 since=0 的 chunk。
        sn = U._job_snapshot(jid, 0)
        full = (sn or {}).get("chunk", "")
        ck("后台任务能跑到完成", sn is not None and sn["done"] is True,
           "未在时限内完成")
        ck("增量拼接 == 完整输出", sn is not None and buf == full,
           "增量读取与缓冲不一致 → 前端会漏字或重复")
        ck("后台任务有实际输出", len(full) > 50, full[:80])

    print("== 4g. 账户条实时刷新（有持仓时权益/浮盈/收益率动态变动） ==")
    s, tk = jget("/api/ticker")
    ck("ticker 接口可用", s == 200 and tk.get("ok") is True, str(tk)[:120])
    for k in ("base", "realized", "return_pct", "n_trades", "win_rate",
              "n_positions", "equity", "floating", "n"):
        ck("ticker 含账户字段 %s" % k, k in tk,
           "缺 → 有持仓时账户条无法实时刷新（现有字段：%s）" % sorted(tk)[:8])
    # 与 /api/state 同源校验：两处口径必须一致，否则界面左右打架
    _, st = jget("/api/state")
    for k in ("base", "realized", "n_trades", "win_rate"):
        ck("ticker 与 state 同源 %s" % k, tk.get(k) == st.get(k),
           "ticker=%r state=%r → 两套算法漂移" % (tk.get(k), st.get(k)))

    print("== 4h. 工具条单行 + 电脑端布局 ==")
    _html = open(os.path.join(HERE, "static", "index.html"), encoding="utf-8").read()
    # 美化按钮必须与 A±/换行/全屏/弹出 在同一个 .ot-row 里
    _m = re.search(r'<div class="ot-row">(.*?)</div>', _html, re.S)
    ck("内嵌工具条为单行", _m is not None, "未找到 .ot-row")
    if _m:
        row = _m.group(1)
        for b in ("A－", "A＋", "换行", "全屏", "弹出", "btnRich"):
            ck("工具条单行含 %s" % b, b in row, "缺 → 按钮被挤到第二行")
    ck("已移除独占一行的 ot-rich 容器", '<div class="ot-row ot-rich">' not in _html,
       "仍存在 → 美化按钮独占一行")
    ck("美化按钮带独立配色类", "ot-rich-btn" in _html, "缺 → 与其他按钮无区分")
    ck("弹窗工具条同为单行",
       _html.count('<div class="ot-row ot-rich">') == 0
       and _html.count("mbtnRich") >= 1, "弹窗工具条未同步")
    ck("有 renderStatsLive 实时渲染", "function renderStatsLive" in _html,
       "缺 → 账户条不会随行情刷新")
    ck("有 statFlash 变动闪动", "function statFlash" in _html, "缺 → 数值变动无提示")
    ck("有自适应轮询 setTickerInterval", "function setTickerInterval" in _html,
       "缺 → 持仓时仍 30s 一跳，不够实时")
    ck("有电脑端美化布局", "@media (min-width:1024px)" in _html,
       "缺 → 电脑端仍是手机那套紧凑布局")
    ck("账户条桌面端用网格", "repeat(auto-fit,minmax(132px,1fr))" in _html,
       "缺 → 账户条在宽屏上被拉扁")

    print("== 4i. 产物查看 / 下载（dashboard、export 生成的文件） ==")
    _q = urllib.parse.quote
    s, j = jget("/api/file?probe=1&name=" + _q("仪表盘.html"))
    ck("probe 中文产物名", s == 200 and j.get("ok") and j.get("size", 0) > 0,
       str(j)[:160])
    s, body = get("/api/file?name=" + _q("仪表盘.html"))
    ck("产物可直接取回", s == 200 and "<html" in body, str(s) + " len=" + str(len(body)))
    ck("取回的是完整仪表盘（非截断）", "</html>" in body, len(body))
    # 安全：目录穿越 / 源码 / 隐藏文件 一律拒绝
    for bad, lab in (("../data/trades.json", "穿越到 data 账本"),
                     ("data%2Ftrades.json", "子目录账本"),
                     ("ni.py", "源码"),
                     (".env", "隐藏文件")):
        s2, _b = get("/api/file?name=" + bad)
        ck("拒绝" + lab, s2 in (400, 404), "返回 " + str(s2))
    s, _b = get("/api/file?name=nope.html")
    ck("不存在的产物 → 404", s == 404, str(s))
    ck("前端有产物按钮条", "mountArtifacts" in _html
       and ".artifacts{" in _html and ".art-btn{" in _html)
    ck("结果区两处都挂载产物按钮",
       "mountArtifacts(txt, document.getElementById('rout'))" in _html
       and "mountArtifacts(txt, document.getElementById('out'))" in _html,
       "缺 → 弹窗模式或内嵌模式有一处没有按钮")
    ck("产物名提取要求路径前缀（防误判正文）",
       r"(?:[：:]|[\\\\/])" in _html, "缺 → config.json 之类会被当成产物")
    ck("新窗口打开按钮用 target=_blank", "a.target = '_blank'" in _html)

    print("== 4i. 千分位分组（不依赖浏览器 ICU）==")
    # 部分环境 toLocaleString 不生效 → 权益显示成 31688 而非 31,688
    ck("存在 grp() 手写分组函数",
       re.search(r"function grp\(v, dec\)", _html) is not None,
       "缺 → 无 ICU 的环境千分位失效")
    ck("grp 用正则分组而非 toLocaleString",
       r"replace(/\B(?=(\d{3})+(?!\d))/g, ',')" in _html,
       "缺 → 分组仍依赖 toLocaleString")
    for _fn, _lab in (("fmt", "账户条"), ("fmtV", "图表轴"), ("fmtY", "Y轴"),
                      ("dpN", "盘口"), ("dpV", "盘口量"), ("fmtPnl", "价格条盈亏")):
        _b = _html.find("function %s(" % _fn)
        _seg = _html[_b:_b + 400] if _b >= 0 else ""
        ck("%s 走 grp（%s）" % (_fn, _lab),
           _b >= 0 and "grp(" in _seg and "toLocaleString" not in _seg,
           "仍用 toLocaleString → 无 ICU 时不出千分位")
    ck("全文件已无 toLocaleString 调用（注释除外）",
       not [l for l in _html.splitlines()
            if "toLocaleString" in l and not l.strip().startswith(("*", "//", "部分环境"))],
       "残留 → 仍有走 ICU 的格式化路径")
    ck("价格条权益走 grp", "grp(d.equity, 0)" in _html,
       "缺 → 顶部实时权益无千分位")
    ck("KPI 数值补千分位", "esc(addGrp(it.raw))" in _html,
       "缺 → 命令行原文里的整数仍是裸数字")
    ck("addGrp 不误伤日期与合约代码",
       r"(?![-/]\d)" in _html and r"[^\w\-/.]" in _html,
       "缺 → 2026-10-19 / NI2612 会被误分组")

    print("== 4i. 更新日志（CHANGELOG）==")
    _chg = os.path.join(ROOT, "CHANGELOG.md")
    ck("项目根目录存在 CHANGELOG.md", os.path.isfile(_chg),
       "缺 → 更新日志无处可读")
    ck("changelog 在命令白名单", "changelog" in U.ALL_CMDS,
       "缺 → 界面无法识别该命令")
    ck("changelog 有中文名", U.CMD_ZH.get("changelog") == "更新日志",
       "缺/错 → 侧栏显示原始英文")
    ck("changelog 归入「系统」分组",
       any(c == "changelog" for g in U.GROUPS if g[0] == "系统" for c in g[1]),
       "缺 → 侧栏找不到入口")
    ck("changelog 注册为实时面板", '"changelog":{live:true' in _html.replace(" ", ""),
       "缺 → 点它会执行 ni.py 子命令并报错")
    ck("LIVE 分派含 changelog", '"changelog": function(){ return renderChangelog(); }' in _html,
       "缺 → 面板不会渲染")
    ck("renderChangelog 函数存在", "function renderChangelog()" in _html,
       "缺 → 面板空白")
    ck("mdInline 先转义再渲染", _html.find("var t = esc(s") > 0,
       "缺 → 日志正文里的 < > 原样进入 HTML")
    ck("表格单元格已 trim", "String(c).trim()" in _html,
       "缺 → 单元格左右带空格、边界不齐")
    s, j = jget("/api/changelog")
    ck("接口返回日志正文", s == 200 and j.get("ok") and len(j.get("text", "")) > 500,
       "失败 → " + str(j)[:120])
    ck("日志含版本块", "## v" in j.get("text", ""),
       "缺 → CHANGELOG.md 格式不对（应为 ## v1.0.0 · 日期）")

    print("== 5. 未知命令 ==")
    s, j = jget("/api/run?cmd=zzzz&args=")
    ck("未知命令返回中文报错", "未知命令" in str(j.get("error", "")), str(j)[:120])

    print("\n结果：通过 %d，失败 %d" % (OK, FAIL))
    U.SERVER.shutdown()
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
