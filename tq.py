# -*- coding: utf-8 -*-
"""
TQSDK 命令行入口
================

    python tq.py doctor                 环境自检（先跑这个）
    python tq.py account --set          写入信易凭据（本地，打包排除）
    python tq.py update  --symbol NI2612 --periods daily,5,15,60
    python tq.py update  --all                       全品种日线（一次登录）
    python tq.py update  --all --only NI,SS,AG       只拉这三个
    python tq.py update  --all --periods daily,60    全品种日线+60分钟
    python tq.py backtest --symbol NI2612 --start 2025-01-01 --end 2025-10-01
    python tq.py trade --symbol NI2612 --dry-run       模拟演练
    python tq.py trade --symbol NI2612 --live --confirm YES   真实下单（高危）

设计原则：
  1. 只读优先：update/backtest 不改任何交易状态
  2. 高危隔离：trade 默认演练，真实下单需两道确认 + 风控闸门
  3. 失败可诊断：任何一步出错都打印明确原因，便于远程排障
"""

import os
import sys
import json
import argparse
import datetime as dt
import re
import warnings

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 兜底导入：tq_bridge 顶层只依赖标准库（tqsdk 在其内部按需 import），
# 所以模块级导入是安全的。个别命令函数（如 cmd_quote）漏写局部 import 时，
# 这里能保证不会抛 NameError: name 'B' is not defined。
try:
    import tq_bridge as B
except Exception:
    B = None

# 输出编码保护：Windows 重定向(> aa.txt)时 stdout 会降级为 gbk，
# 导致中文/✓✕⚠ 抛 UnicodeEncodeError。必须在最早处调用。
try:
    import safeio
    safeio.install()
except Exception:
    pass

# 静音模式：界面调用时自动开启（TQ_QUIET=1）。
# tqsdk 会把每根 bar 的账户资金、每笔成交都打成 INFO，一次回测上千行，
# 在网页里会把真正有用的结论（对比表）冲掉。命令行不受影响。
if os.environ.get("TQ_QUIET") == "1":
    try:
        import logging
        logging.getLogger("TqApi").setLevel(logging.WARNING)
    except Exception:
        pass

# 登录失败时 tqsdk 内部协程未清理，会刷一屏
# "coroutine ... was never awaited" / "Task was destroyed but it is pending!"。
# 这是 tqsdk 自身行为，不是本项目错误，静音以免淹没真正的失败原因。
warnings.filterwarnings(
    "ignore", message=".*was never awaited.*", category=RuntimeWarning)
try:
    import logging as _asyncio_log
    _asyncio_log.getLogger("asyncio").setLevel(_asyncio_log.CRITICAL)
except Exception:
    pass

try:
    from engine import CST, DATA_DIR, now
except Exception:
    CST = dt.timezone(dt.timedelta(hours=8))
    DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def _shorten_login_err(e, maxlen=200):
    """登录异常文本极长（含完整 403 JSON），只提取状态码与原因。"""
    t = str(e).strip()
    m = re.search(r"\((\d{3})\s*,", t)
    if m:
        code = m.group(1)
        m2 = re.search(r"'reason'\s*:\s*'([^']+)'", t)
        reason = m2.group(1) if m2 else ""
        return (code + " " + reason).strip() if reason else code
    if len(t) > maxlen:
        return t[:maxlen] + " ..."
    return t


def _login_error_kind(e):
    """把登录异常归类：gateway / credential / network / other。

    关键：403 + policy_default_denied 是网关/代理策略拒绝，
    与账号密码无关；若不区分，会误导用户反复改密码。
    """
    t = str(e)
    low = t.lower()
    if "policy_default_denied" in t or "no policy rule matched" in low:
        return "gateway"
    if "403" in t and ("denied" in low or "forbidden" in low):
        return "gateway"
    if ("401" in t or "unauthorized" in low or "密码" in t
            or "password" in low or "credential" in low):
        return "credential"
    if ("timed out" in low or "timeout" in low or "connectionerror" in low
            or "name or service not known" in low
            or "connection refused" in low
            or "network is unreachable" in low
            or "无法连接" in t or "network" in low):
        return "network"
    return "other"


def _print_login_error(e, indent="", doctor=True):
    """统一打印登录失败诊断，返回归类 kind。"""
    kind = _login_error_kind(e)

    def p(msg=""):
        print(indent + msg if msg else "")

    p("\u2715 登录失败：%s" % _shorten_login_err(e))
    if kind == "gateway":
        p()
        p("  \u26a0 这是【网关 / 代理策略拒绝】，不是账号密码错误")
        p("    请勿反复改密码或重新注册——改了也不会生效")
        p("  原因：当前网络出口被安全策略拦截（公司/校园网、代理白名单常见）")
        p("  处理：换网络（如手机热点），或让管理员放行以下域名 443 端口：")
        p("        auth.shinnytech.com")
        p("        api.shinnytech.com")
        p("        otg-sim.shinnytech.com")
    elif kind == "credential":
        p()
        p("  常见原因：")
        p("    - 账号密码错误（信易账户 \u2260 期货资金账号）")
        p("    - 未注册：shinnytech.com/registration")
        p("  重设：python tq.py account --set --user 手机号 --password 密码")
    elif kind == "network":
        p()
        p("  常见原因：网络不可达 / 被防火墙拦截 / DNS 解析失败")
        p("  排查：nslookup auth.shinnytech.com")
        p("       Test-NetConnection auth.shinnytech.com -Port 443")
    if doctor:
        p("  排障：python tq.py doctor")
    return kind


def _line(ch="=", n=76):
    return ch * n


def _head(t):
    print("\n" + _line())
    print("  " + t)
    print(_line())


# ================================================================ doctor

def cmd_doctor(a):
    """环境自检：装没装、能不能登、能拿多少根。"""
    _head("TQSDK 环境自检")

    import tq_bridge as B

    # 1. 库
    ok, ver, err = B.tqsdk_status()
    print("\n[1] tqsdk 库")
    if ok:
        print("    ✓ 可用  版本 %s" % ver)
    else:
        # 不再一律写「未安装」——已安装但 import 失败会被误判成没装，
        # 用户会反复 pip install tqsdk 却永远修不好（2026-10-19 实测踩过）。
        _, inst_ver, inst_err = _tqsdk_installed_version()
        if inst_ver:
            print("    ✕ 已安装 %s，但无法导入" % inst_ver)
        else:
            print("    ✕ 未安装  版本 -")
        print("    错误：%s" % err)
        print("")
        return _die_tqsdk(err)

    pok, pver, perr = B.pandas_status()
    print("    pandas %s" % (pver if pok else "未安装（%s）" % perr))

    # 2. 凭据
    print("\n[2] 信易账号")
    u, p, src = B.load_credentials()
    print("    %s" % B.credential_hint())
    if not u:
        print("\n    设置方式（二选一）：")
        print("      python tq.py account --set --user 手机号 --password 密码")
        print("      或环境变量 TQ_USER / TQ_PASS")
        return 1

    # 3. 合约映射
    print("\n[3] 合约代码映射")
    _seen = set()   # 去重：--symbol 恰好是 NI2612 时会打印两遍
    for s in (a.symbol, "NI2612", "NI0"):
        if not s or s in _seen:
            continue
        _seen.add(s)
        print("    %-10s -> %-18s (主连 %s)"
              % (s, B.symbol_to_tq(s), B.symbol_to_tq(s, main=True)))

    # 4. 连通性
    print("\n[4] 连接测试（快期模拟，不下单）")
    sess = B.TqSession(mode="sim")
    t0 = dt.datetime.now(CST)
    try:
        sess.open()
        cost = (dt.datetime.now(CST) - t0).total_seconds()
        print("    ✓ 登录成功，耗时 %.1fs" % cost)
    except Exception as e:
        _print_login_error(e, indent="    ", doctor=False)
        return 1

    # 5. 数据量探测（关键：免费版 8000 根上限）
    print("\n[5] K 线可用深度（免费版单序列上限约 8000 根）")
    sym = B.symbol_to_tq(a.symbol, main=False)
    sym_main = B.symbol_to_tq(a.symbol, main=True)
    for label, code in (("指定合约", sym), ("主连连续", sym_main)):
        for period in ("daily", 5):
            try:
                df, raw = B.fetch_serial(sess.api, code, period, maxlen=8000)
                n = 0 if df is None else len(df)
                span = ""
                if n:
                    try:
                        f = B._fmt_dt(df.iloc[0]["datetime"], period != "daily")
                        l = B._fmt_dt(df.iloc[-1]["datetime"], period != "daily")
                        span = "%s ~ %s" % (f, l)
                    except Exception:
                        pass
                pad = raw - n
                tag = ""
                if pad:
                    tag += "   (返回 %d 行，含 %d 填充行已剔除)" % (raw, pad)
                if n >= 8000:
                    tag += "   ⚠ 触上限被截断，起点非上市日"
                print("    %-8s %-6s %-18s  %5d 根  %s%s"
                      % (label, period, code, n, span, tag))
            except Exception as e:
                print("    %-8s %-6s %-18s  失败：%s" % (label, period, code, e))

    # 6. 合约可用性（解释"拉取超时"最常见的原因）
    print("\n[6] 合约可用性与可交易月份")
    base, digits = B.split_symbol(a.symbol or "NI")
    av = B.available_contracts(sess.api, base)
    cur = B.symbol_to_tq(a.symbol, main=False)
    if av:
        months = []
        for c in av:
            b, d = B.split_symbol(c.split(".")[-1] if "." in c else c)
            if d:
                months.append(b + d)
        months.sort()
        print("    %s 共 %d 个可交易合约" % (base, len(months)))
        print("    %s" % ", ".join(months))
        if digits and digits != "0":
            print("    当前指定：%s  %s" % (
                cur, "\u2713 在列表中" if cur in av
                else "\u2715 不在列表中 —— 未上市/已下市，订阅会卡住直到超时"))
    else:
        print("    \u26a0 未取到 %s 的合约列表（接口异常或品种未登记）" % base)
        print("      此时无法预先校验，订阅不存在合约会等待 %.0fs 后超时" % B.DEFAULT_FETCH_TIMEOUT)

    sess.close()
    print("\n说明：若某周期返回 0 根，多半是合约已下市或代码不匹配，")
    print("      改用主连（KQ.m@）通常能拿到数据。")
    print("      ⚠ 根数达到 8000 表示被免费版上限截断，起点不是上市日；")
    print("        周期越短越容易被截断（5分钟≈83天，60分钟≈197天），")
    print("        要最长历史请优先用 60 分钟或日线。")
    print("      \u26a0 拉取超时（而非 0 根）= wait_update 等不到行情推送：")
    print("        远月合约常零成交、不推送数据，会一直等到超时上限；")
    print("        用 python tq.py contracts --symbol NI 确认可交易月份。")
    return 0


def cmd_account(a):
    """写入 / 查看凭据（脱敏）"""
    import tq_bridge as B
    _head("信易账号凭据")
    if a.set:
        if not (a.user and a.password):
            print("需要 --user 和 --password")
            return 1
        path = B.save_credentials(a.user, a.password)
        print("已写入：%s" % path)
        print("权限：600（仅当前用户可读）")
        print("\n⚠ 该文件必须排除在打包之外，否则凭据会随包外泄。")
        print("⚠ 密码明文发在聊天里 = 已泄露，请尽快到 shinnytech.com 修改。")
        return 0
    print("当前：%s" % B.credential_hint())
    print("文件：%s  %s" % (B.account_path(),
                            "存在" if os.path.exists(B.account_path()) else "不存在"))
    return 0


# ================================================================ update

def _parse_periods(s, default="daily,5,15,60"):
    """'daily,5,15,60' -> ['daily', 5, 15, 60]"""
    periods = []
    for x in (s or default).split(","):
        x = x.strip()
        if not x:
            continue
        if x.lower() in ("daily", "d", "日"):
            periods.append("daily")
        elif x.lower() in ("tick", "t", "逐笔"):
            periods.append("tick")
        else:
            periods.append(int(x))
    return periods



def _update_with_fallback(sess, sym, periods, maxlen, main, verbose=False):
    """
    用默认写法拉取；若失败，自动换另一种大小写写法重试一次。

    快期对郑商所要求大写品种代码、其余交易所要求小写，写错会报
    non-existent instrument。重试一次即可覆盖这类差异，无需用户记忆规则。
    """
    import tq_bridge as B  # 与其余命令一致：按需导入，缺库时不拖累整体启动
    res = B.update_symbol(sess, sym, periods=periods, maxlen=maxlen,
                          main=main, verbose=verbose)
    if not any(not r.get("ok") for r in res):
        return res
    alt = B.symbol_to_tq_alt(sym, main=main)
    cur = B.symbol_to_tq(sym, main=main)
    if not alt or alt == cur:
        return res
    try:
        res2 = B.update_symbol(sess, sym, periods=periods, maxlen=maxlen,
                               main=main, verbose=False, tq_override=alt)
    except KeyboardInterrupt:
        raise
    except Exception:
        return res
    if any(r.get("ok") for r in res2):
        for r in res2:
            r["mode"] = "%s (备用代码 %s)" % (r.get("mode") or "", alt)
        return res2
    return res


def _tqsdk_installed_version():
    """
    在不 import tqsdk 的前提下，读出它是否已安装。

    import 失败时 pip 元数据通常还能读到版本号——用来区分
    「真没装」和「装了但导入失败」。后者不该提示 pip install。
    返回 (ok, version, err)。
    """
    try:
        from importlib import metadata as _md
    except Exception:
        try:
            import importlib_metadata as _md      # py<3.8 回退
        except Exception:
            return False, "", "无法读取包元数据"
    try:
        return True, _md.version("tqsdk"), ""
    except Exception as e:
        return False, "", str(e)


def _die_tqsdk(err):
    """
    tqsdk 不可用时的统一提示。

    此前三处一律打印「tqsdk 未安装：pip install tqsdk -U」，
    把「已安装但依赖冲突导致 import 失败」也当成没装——
    用户会反复重装却永远修不好。这里按真实原因分流。
    """
    err = (err or "").strip()
    missing = ("No module named 'tqsdk'" in err) or ("No module named tqsdk" in err)
    if missing:
        print("tqsdk 未安装：pip install tqsdk -U")
        print("  若超时，换国内源：pip install tqsdk -i https://pypi.tuna.tsinghua.edu.cn/simple")
        return 1

    # C 扩展与 Python 版本不匹配（2026-10-19 实测事故：scoop 把 Python 3.14 升到 3.15，
    # numpy/scipy 装的还是 cp314 的 wheel，import 直接崩）
    cext = ("C-extensions failed" in err
            or "extension modules cannot be imported" in err
            or "_multiarray_umath" in err
            or "_ccallback_c" in err)
    if cext:
        print("tqsdk 已安装，但依赖的 C 扩展加载失败（不是没装）：")
        print("  %s" % (err or "未知原因"))
        print("")
        print("  ⚠ 这不是 tqsdk 的问题，重装 tqsdk 一百次都没用。")
        print("    真实原因：numpy / scipy 这类带 C 扩展的包，是按 Python 版本")
        print("    分别编译的（wheel 名里带 cp314 / cp315）。Python 升级后，")
        print("    旧版本号的扩展就加载不了。")
        print("")
        try:
            import sys
            print("  当前 Python：%s" % sys.version.split()[0])
        except Exception:
            pass
        print("")
        print("  修复：重装成匹配当前 Python 的版本（会重新下载对应 wheel）")
        print("    python -m pip install --force-reinstall --no-cache-dir numpy scipy pandas")
        print("")
        print("  装的时候确认下载的是 cp%s 开头的 wheel，不是旧版本号。"
              % ("%d%d" % (__import__("sys").version_info[:2])))
        print("")
        print("  ⚠ 修好后立刻锁住 Python，防止再被自动升级（本次事故根因）：")
        print("    scoop hold python")
        return 1

    print("tqsdk 已安装，但导入失败（不是没装）：")
    print("  %s" % (err or "未知原因"))
    print("")
    print("  ⚠ 多半是依赖版本冲突：pandas / numpy / aiohttp / websockets 过新，")
    print("    tqsdk 还没适配。反复重装 tqsdk 无效。")
    print("")
    print("  查看完整报错：")
    print("    python -c \"import tqsdk\"")
    print("")
    print("  快速修复（把过新的依赖压回兼容版本）：")
    print("    pip install \"pandas<3\" \"numpy<3\" \"websockets<15\"")
    return 1


def _prog_path(a=None):
    """全品种进度文件路径。默认 data/tq_all_min.progress.json"""
    custom = getattr(a, "prog", None) if a is not None else None
    if custom:
        return custom
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "data", "tq_all_min.progress.json")


def _prog_load(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        # 进度文件损坏时宁可重跑，也不要让用户卡在无法恢复的状态
        return {}


def _read_text(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return None


def _prog_save(path, data):
    """
    写进度文件：先写 .tmp 再 replace（原子，避免中断留下半个 JSON）。

    ⚠ 为什么要写完后回读校验：
      部分文件系统（网络盘 / 同步盘 / 容器内挂载）os.replace 后立刻读
      仍会拿到旧内容（实测出现隔次失效：第 1 次生效、第 2 次不生效）。
      进度文件丢失会导致已抓过的品种被重复拉取，白烧 trial 配额，
      所以这里校验一次，不一致就直接写目标文件兜底。
    """
    text = json.dumps(data, ensure_ascii=False, indent=1)
    try:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
        # 校验失败才直写兜底（fsync 在慢速/网络盘上开销过大，故不采用）
        if _read_text(path) != text:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        return True
    except Exception:
        return False


def _prog_del(path):
    try:
        if os.path.exists(path):
            os.remove(path)
            return True
    except Exception:
        pass
    return False


def cmd_update_all(a):
    """
    全品种批量更新。

    与逐品种跑的核心差别：**只登录一次**，复用同一个会话循环抓取。
    逐品种跑 59 个要登录 59 次（每次 2~4 秒），纯登录开销就 4~6 分钟。
    """
    import time
    import tq_bridge as B
    _head("全品种数据接入")

    ok, ver, err = B.tqsdk_status()
    if not ok:
        return _die_tqsdk(err)
    u, p, src = B.load_credentials()
    if not u:
        print("信易账号未配置：python tq.py account --set --user ... --password ...")
        return 1

    syms = B.all_symbols(include_financial=a.include_financial,
                         include_dead=a.include_dead)
    if a.only:
        # 保持用户书写顺序，进度条更符合直觉
        want, seen = [], set()
        for x in a.only.split(","):
            x = x.strip().upper()
            if not x:
                continue
            s = x if x.endswith("0") else x + "0"
            if s not in seen:
                seen.add(s)
                want.append(s)
        avail = set(syms)
        syms = [s for s in want if s in avail]
    if a.exclude:
        ban = set()
        for x in a.exclude.split(","):
            x = x.strip().upper()
            if x:
                ban.add(x if x.endswith("0") else x + "0")
        syms = [s for s in syms if s not in ban]
    if a.limit and a.limit > 0:
        syms = syms[:a.limit]
    if not syms:
        print("没有匹配的品种，检查 --only / --exclude 拼写")
        return 1

    # --all 默认只拉日线：分钟线全品种太慢，且免费版每序列仅 8000 根
    periods = _parse_periods(a.periods, default="daily")

    # ---- 断点续传：按 (品种, 周期) 粒度记录，只补没跑过的 ----
    prog_path = _prog_path(a)
    if getattr(a, "reset_prog", False):
        _prog_del(prog_path)
        prog = {}
    else:
        prog = _prog_load(prog_path)

    # 默认行为与改动前一致：每次都抓全部品种，保证「重跑能补漏」。
    # 只有显式 --resume 才跳过已完成的，避免默认语义变化。
    resume_on = bool(getattr(a, "resume", False))
    plan, skipped = [], 0
    for sym in syms:
        todo = periods
        if resume_on:
            rec = prog.get(sym) or {}
            done_p = set(str(x) for x in (rec.get("done") or []))
            todo = [p for p in periods if str(p) not in done_p]
        if not todo:
            skipped += 1
            continue
        plan.append((sym, todo))

    print("品种数   %d 个（已剔除僵尸品种与金融期货）" % len(syms))
    print("周期     %s" % ", ".join(str(p) for p in periods))
    if skipped:
        print("续传     跳过 %d 个已完成的品种（--reset-prog 可重来）" % skipped)
    # 序列数 = 待跑品种 × 待跑周期；免费版每序列上限 8000 根
    n_seq = sum(len(t) for _, t in plan)
    lo, hi = n_seq * 3.0, n_seq * 20.0
    print("待跑     %d 个品种 / %d 个序列（每序列上限 %d 根）"
          % (len(plan), n_seq, a.maxlen))
    print("预估耗时 %.0f ~ %.0f 分钟（按每序列 3~20 秒估）"
          % (lo / 60.0, hi / 60.0))
    print("会话     一次登录，复用（不逐品种重连）")
    print("提醒     主连为换月拼接序列，回测请用指定月份合约 --symbol NI2612\n")

    if getattr(a, "dry_run", False):
        print("[演练] 不联网。前 15 个待跑品种：")
        for sym, todo in plan[:15]:
            print("  %-5s %s" % (sym, ",".join(str(p) for p in todo)))
        if len(plan) > 15:
            print("  ... 另 %d 个" % (len(plan) - 15))
        return 0

    t0 = time.time()
    sess = B.TqSession(mode="sim")
    try:
        sess.open()
    except Exception as e:
        _print_login_error(e, doctor=True)
        return 1

    n_total = len(plan) or len(syms)
    done, failed, total_added, interrupted = [], [], 0, False
    try:
        for i, (sym, todo) in enumerate(plan, 1):
            base = sym[:-1] if sym.endswith("0") else sym
            ex = B.EXCHANGE_MAP.get(base, "?")
            try:
                res = _update_with_fallback(sess, sym, periods=todo,
                                            maxlen=a.maxlen, main=True,
                                            verbose=False)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                failed.append((sym, "异常：%s" % e))
                print("[%3d/%d] %-5s %-4s  ✕ %s" % (i, n_total, sym, ex, e))
                continue

            bad = [r for r in res if not r["ok"]]
            added = sum(r.get("added", 0) for r in res)
            total_added += added
            # 进度按 (品种, 周期) 记录：成功的才写，失败的留待重跑
            rec = prog.setdefault(sym, {"done": [], "failed": []})
            snap_before = (list(rec.get("done") or []),
                           list(rec.get("failed") or []))
            for r in res:
                k = str(r.get("period"))
                if r.get("ok"):
                    if k not in rec["done"]:
                        rec["done"].append(k)
                    if k in rec.get("failed", []):
                        rec["failed"].remove(k)
                else:
                    if k not in rec.setdefault("failed", []):
                        rec["failed"].append(k)
            # 仅在状态变化时落盘：重复跑同样参数时省掉大量小文件写
            if (rec.get("done"), rec.get("failed")) != snap_before:
                _prog_save(prog_path, prog)

            if bad:
                why = "; ".join("%s=%s" % (r["period"], r.get("mode"))
                                for r in bad)
                failed.append((sym, why))
                print("[%3d/%d] %-5s %-4s  ✕ %s" % (i, n_total, sym, ex, why))
            else:
                detail = "  ".join("%s %d->%d" % (r["period"], r["before"],
                                                  r["after"]) for r in res)
                done.append(sym)
                print("[%3d/%d] %-5s %-4s  ✓ 新增 %-5d  %s"
                      % (i, n_total, sym, ex, added, detail))
    except KeyboardInterrupt:
        interrupted = True
        _prog_save(prog_path, prog)
        print("\n已中断：已完成 %d 个（均已落盘），未处理 %d 个"
              % (len(done), n_total - len(done) - len(failed)))
        print("进度已保存，重跑加 --resume 可跳过已完成的")
    finally:
        sess.close()

    print("\n" + _line("-"))
    print("成功 %d / %d    失败 %d    总新增 %d 条    耗时 %d 秒"
          % (len(done), n_total, len(failed), total_added,
             int(time.time() - t0)))
    if failed or interrupted:
        print("进度文件 %s" % prog_path)
        print("  续跑未完成：python tq.py update --all --periods %s --resume"
              % ",".join(str(p) for p in periods))
        print("  全部重来：  加 --reset-prog")
    if failed:
        print("失败品种（多为已下市或代码不匹配，可忽略）：")
        for s, why in failed[:25]:
            print("  %-5s %s" % (s, why))
        if len(failed) > 25:
            print("  ... 另 %d 个" % (len(failed) - 25))
    if interrupted:
        return 130
    return 0 if not failed else 1


def cmd_update(a):
    """抓取并合并历史数据（首次全量，之后增量）"""
    if getattr(a, "all", False):
        return cmd_update_all(a)

    import tq_bridge as B
    _head("数据接入：%s" % a.symbol)

    ok, ver, err = B.tqsdk_status()
    if not ok:
        return _die_tqsdk(err)
    u, p, src = B.load_credentials()
    if not u:
        print("信易账号未配置：python tq.py account --set --user ... --password ...")
        return 1

    periods = _parse_periods(a.periods)
    # 主连统一落盘到项目约定的 XX0 键（NI+--main -> NI0），
    # 否则会写成 NI.csv，而项目各处读的是 NI0.csv
    if hasattr(B, "norm_key") and a.main:
        nk = B.norm_key(a.symbol, main=True)
        if nk != a.symbol.upper():
            print("落盘键   %s -> %s（主连统一命名）" % (a.symbol, nk))
            a.symbol = nk
    print("品种     %s -> %s" % (a.symbol, B.symbol_to_tq(a.symbol, main=a.main)))
    print("周期     %s" % ", ".join(str(p) for p in periods))
    print("免费上限 %d 根/序列\n" % a.maxlen)

    sess = B.TqSession(mode="sim")
    try:
        sess.open()
    except Exception as e:
        _print_login_error(e, doctor=True)
        return 1

    try:
        res = _update_with_fallback(sess, a.symbol, periods=periods,
                                    maxlen=a.maxlen, main=a.main,
                                    verbose=True)
    finally:
        sess.close()

    print("\n" + _line("-"))
    bad = [r for r in res if not r["ok"]]
    if bad:
        print("失败 %d/%d 个周期" % (len(bad), len(res)))
        for r in bad:
            print("  %s：%s" % (r["period"], r.get("mode")))
        print("提示：合约代码不匹配时改用 --main 拉主连")
        return 1
    print("全部完成")
    return 0


# ================================================================ backtest

def _STRAT_NAMES():
    try:
        import tq_strategies as S
        return list(S.names())
    except Exception:
        return ["donchian", "ma_cross", "atr_chan"]


def cmd_quote(a):
    """
    实时行情（TQSDK 盘口）。

    ⚠ 为什么需要：新浪源只能取 nf_XX0 主连连续合约，
      查 NI2612 这类【具体月份合约】会拿不到或被迫降级成主连价，
      而远月合约与主连常有升贴水，价格并不相同。
      TQSDK 的 get_quote("SHFE.ni2612") 返回的是该合约真实盘口。
    """
    import tq_bridge as B  # ⚠ 必须：此前漏了这行，导致 NameError: name 'B' is not defined
    import argparse as _ap
    syms = []
    for x in str(getattr(a, "symbols", "") or "").split(","):
        x = x.strip().upper()
        if x:
            syms.append(x)
    if not syms:
        syms = ["NI2612"]

    def _g(q, k, d=None):
        try:
            if hasattr(q, "get"):
                v = q.get(k, d)
            else:
                v = getattr(q, k, d)
        except Exception:
            v = d
        if v is None:
            return d
        return v

    def _f(q, k, d=0.0):
        v = _g(q, k, None)
        try:
            return float(v)
        except Exception:
            return d

    def _fany(q, keys, d=0.0):
        """依次尝试多个字段名，返回第一个非零/非空的值。

        ⚠ tqsdk 的 Quote 对象用 highest/lowest（不是 high/low），
          而 K 线 DataFrame 用 high/low。两者混用会取到 None 显示成 0。
        """
        for k in keys:
            v = _f(q, k, 0.0)
            if v:
                return v
        return d

    _head("实时行情（TQSDK 盘口）")
    sess = B.TqSession(mode="sim")
    t0 = dt.datetime.now(CST)
    try:
        sess.open()
    except Exception as e:
        _print_login_error(e, indent="  ", doctor=False)
        return 1
    print("  登录成功 %.1fs   合约 %s" %
          ((dt.datetime.now(CST) - t0).total_seconds(),
           ", ".join(B.symbol_to_tq(x, main=a.main) for x in syms)))
    print("  \u26a0 快期模拟账户仅用于取行情，不会下单")
    print(_line("-"))

    quotes = []
    for s in syms:
        try:
            quotes.append((s, sess.api.get_quote(B.symbol_to_tq(s, main=a.main))))
        except Exception as e:
            print("  %-8s 订阅失败：%s" % (s, e))

    deadline_dt = dt.datetime.now(CST) + dt.timedelta(seconds=max(1, int(a.refresh)))
    import time as _time
    # ⚠ wait_update 的 deadline 必须是 float(Unix 时间戳)，不能传 datetime/字符串
    deadline = _time.mktime(deadline_dt.timetuple()) + deadline_dt.microsecond / 1e6
    shown = False
    try:
        while True:
            sess.api.wait_update(deadline=deadline)
            for s, q in quotes:
                last = _f(q, "last_price")
                if last <= 0:
                    continue
                ps = _f(q, "pre_settlement")
                chg = (last - ps) / ps * 100 if ps else 0.0
                bid, ask = _f(q, "bid_price1"), _f(q, "ask_price1")
                bv, av = _f(q, "bid_volume1"), _f(q, "ask_volume1")
                print("  %-9s %-16s 最新 %10s  %+6.2f%%   买 %s x %d   卖 %s x %d" % (
                    s, _g(q, "instrument_name", "") or B.symbol_to_tq(s, main=a.main),
                    ("%.0f" % last), chg,
                    ("%.0f" % bid) if bid else "-", int(bv),
                    ("%.0f" % ask) if ask else "-", int(av)))
                hi = _fany(q, ("highest", "high"))
                lo = _fany(q, ("lowest", "low"))
                print("             开 %-9s 高 %-9s 低 %-9s 昨结 %-9s 量 %-8s 仓 %s" % (
                    "%.0f" % _fany(q, ("open",)), "%.0f" % hi if hi else "-",
                    "%.0f" % lo if lo else "-", "%.0f" % ps if ps else "-",
                    "%.0f" % _f(q, "volume"), "%.0f" % _f(q, "open_interest")))
            shown = True
            if a.once:
                break
            if _time.time() >= deadline:
                break
    except KeyboardInterrupt:
        print("\n  已停止")
    except Exception as e:
        print("  读取失败：%s" % e)
    sess.close()
    if not shown:
        print("  未取到行情：合约可能已下市或代码不匹配")
        print("  试：python tq.py doctor --symbol %s" % syms[0])
    print(_line("-"))
    return 0


def cmd_strategies(a):
    """列出可用策略（含中文名与说明）"""
    import tq_strategies as S
    _head("可用策略")
    print("%-14s %-12s %s" % ("名称", "中文名", "说明"))
    print(_line("-"))
    for k in list(S.names()) + ["always_long"]:
        cn, desc = S.REGISTRY.get(k, ("", ""))
        print("%-14s %-12s %s" % (k, cn, desc))
    print()
    print("用法：")
    print("  python tq.py backtest --symbol NI2612 --strategy dual_thrust --period 60")
    print("  python tq.py backtest --symbol NI2612 --strategy all   # 全部对比")
    print("  python tq.py backtest --symbol NI2612 --strategy turtle --stop-atr 2")
    print()
    print("⚠ dual_thrust 是日内策略，理论应用 --period 5/15，")
    print("  但免费版 5 分钟线只有约 83 天，样本不足；60 分钟线可用但粒度偏粗。")
    return 0


def _strategy_signal(klines, name, params, pos=0):
    """返回 -1/0/1 目标方向（None=维持）。

    统一走 tq_strategies.signal()，策略定义集中在那里便于单测与扩展。
    """
    try:
        import tq_strategies as S
    except Exception:
        return 0
    return S.signal(klines, name, params, pos=pos)


def cmd_backtest(a):
    """回测：验证策略是否有正期望（上线前必做）"""
    import tq_bridge as B
    _head("策略回测：%s" % a.symbol)

    ok, ver, err = B.tqsdk_status()
    if not ok:
        return _die_tqsdk(err)
    u, p, src = B.load_credentials()
    if not u:
        print("信易账号未配置")
        return 1

    try:
        sd = dt.date.fromisoformat(a.start)
        ed = dt.date.fromisoformat(a.end)
    except Exception as e:
        print("日期格式错误，需 YYYY-MM-DD：%s" % e)
        return 1

    tq_sym = B.symbol_to_tq(a.symbol, main=a.main)
    print("合约     %s -> %s" % (a.symbol, tq_sym))
    print("区间     %s ~ %s" % (sd, ed))
    print("周期     %s 分钟" % a.period)
    print("初始资金 %s" % format(a.balance, ",.0f"))
    print("策略     %s" % a.strategy)

    # 回测结论能否套用到实盘，取决于初始资金是否与真实账户同量级。
    # 沪镍 1 手保证金约 1.4 万：10 万账户占 14%，3 万账户占 48%，
    # 风险度和可开手数完全不同，结论不可直接搬运。
    try:
        import engine as _E
        _real_eq, _ = _E.recalc_equity()
        _real_eq = float(_real_eq)
        if _real_eq > 0:
            _gap = abs(a.balance - _real_eq) / _real_eq
            if _gap > 0.2:
                print("\n⚠ 回测资金 %s 与真实权益 %s 相差 %.0f%%，结论不可直接套用"
                      % (format(a.balance, ",.0f"), format(_real_eq, ",.0f"), _gap * 100))
                print("   建议加 --balance %d 按真实账户规模重跑"
                      % int(round(_real_eq / 1000.0) * 1000))
    except Exception:
        pass
    print()

    from tqsdk import TqApi, TqSim, TqAuth, TqBacktest, TargetPosTask
    try:
        from tqsdk.exceptions import BacktestFinished
    except Exception:
        class BacktestFinished(Exception):
            pass

    au, ap, _s = B.load_credentials()
    auth = TqAuth(au, ap)

    results = {}

    import tq_strategies as S

    pool = list(S.names())
    for strat in ([a.strategy] if a.strategy != "all" else pool + ["always_long"]):
        sess_api = TqApi(TqSim(init_balance=a.balance), auth=auth,
                         backtest=TqBacktest(start_dt=sd, end_dt=ed),
                         web_gui=False)
        account = None
        final_balance = None
        try:
            klines = sess_api.get_kline_serial(
                tq_sym, a.period * 60, data_length=8000)
            quote = sess_api.get_quote(tq_sym)
            position = sess_api.get_position(tq_sym)
            try:
                account = sess_api.get_account()
            except Exception:
                account = None
            tpt = TargetPosTask(sess_api, tq_sym, price="ACTIVE")
            sess_api.wait_update()

            mult = 1
            try:
                mult = int(quote.volume_multiple) or 1
            except Exception:
                pass

            trades = []
            prev_pos = 0
            entry_px = 0.0
            target = 0
            last_sig = 0
            last_px = 0.0
            stop_px = None      # ATR 止损价（--stop-atr 开启时有效）
            cooldown = 0        # 止损后冷却 bar 数，防止立刻反手再进

            while True:
                sess_api.wait_update()
                if sess_api.is_changing(klines.iloc[-1], "datetime"):
                    if strat == "always_long":
                        sig = 1
                    else:
                        sig = _strategy_signal(klines, strat, {"n": a.n},
                                               pos=prev_pos)
                    if sig is None:
                        sig = last_sig
                    else:
                        last_sig = sig
                    target = sig * a.qty

                    # ---- ATR 止损（可选）----
                    last_px = float(klines.iloc[-1]["close"])
                    if cooldown > 0:
                        cooldown -= 1
                        target = 0
                        stop_px = None
                    elif a.stop_atr > 0:
                        av = S.atr(klines, 14)
                        if av > 0:
                            if target != 0 and prev_pos == 0:
                                # 新开仓：按开仓价挂初始止损
                                stop_px = (last_px - a.stop_atr * av
                                           if target > 0
                                           else last_px + a.stop_atr * av)
                            elif target != 0 and stop_px is not None:
                                # 跟踪：只向有利方向移动，不回撤
                                if target > 0:
                                    stop_px = max(stop_px,
                                                  last_px - a.stop_atr * av)
                                else:
                                    stop_px = min(stop_px,
                                                  last_px + a.stop_atr * av)
                            if target != 0 and stop_px is not None:
                                hit = (last_px <= stop_px if target > 0
                                       else last_px >= stop_px)
                                if hit:
                                    target = 0
                                    last_sig = 0
                                    stop_px = None
                                    cooldown = a.stop_bars
                        if target == 0:
                            stop_px = None

                    tpt.set_target_volume(target)

                    cur = int(position.pos)
                    last_px = float(klines.iloc[-1]["close"])
                    if cur != prev_pos:
                        # ⚠ 反手（空->多 / 多->空）中间不经过 0，
                        #   若只判断 cur==0 会整笔漏掉 —— 趋势策略几乎全是反手，
                        #   结果是净利恒为 0、被误判"跑不赢基准"。
                        #   正确做法：先把旧仓按当前价平掉记账，再开新仓。
                        if prev_pos != 0:
                            trades.append({
                                "pnl": (last_px - entry_px) * prev_pos * mult,
                                "entry": entry_px, "exit": last_px,
                                "lots": prev_pos})
                        if cur != 0:
                            entry_px = last_px
                        prev_pos = cur

        except BacktestFinished:
            # 回测结束时若还持仓，按最后一根 K 线收盘价强制平仓，
            # 否则最后一笔的浮盈/浮亏永远不进统计。
            try:
                if prev_pos != 0 and last_px:
                    trades.append({
                        "pnl": (last_px - entry_px) * prev_pos * mult,
                        "entry": entry_px, "exit": last_px,
                        "lots": prev_pos})
                    prev_pos = 0
            except Exception:
                pass
        except Exception as e:
            print("  策略 %s 回测中断：%s" % (strat, e))
        finally:
            try:
                if account is not None:
                    final_balance = float(account.balance)
            except Exception:
                final_balance = None
            try:
                sess_api.close()
            except Exception:
                pass

        st = B.perf_stats(trades, a.balance)
        st["balance"] = final_balance  # 天勤账户口径（含手续费、含浮盈）
        results[strat] = st
        if not getattr(a, "table", False):
            print("  %-12s 交易 %3d 笔  净利 %10.0f  胜率 %5.1f%%  PF %5.2f  最大回撤 %.0f (%.1f%%)"
                  % (strat, st["n"], st["net"], st["win_rate"],
                     st["profit_factor"] if st["profit_factor"] != float("inf") else 99.99,
                     st["max_dd"], st["max_dd_pct"]))
            if final_balance is not None:
                print("  %-12s 账户权益 %s -> %s  (账户口径收益 %+.2f%%)"
                      % ("", format(a.balance, ",.0f"), format(final_balance, ",.0f"),
                         (final_balance / a.balance - 1.0) * 100.0 if a.balance else 0.0))

    print("\n" + _line("-"))
    base = results.get("always_long")
    best = None
    for k, v in results.items():
        if k == "always_long":
            continue
        if best is None or v["net"] > results[best]["net"]:
            best = k
    if base and best:
        # 优先用天勤账户权益口径对比：它包含手续费、滑点和未平仓浮动盈亏，
        # 比自算 trades 更贴近真实结果。拿不到时才退回 trades 口径。
        use_bal = (base.get("balance") is not None
                   and results[best].get("balance") is not None)
        if use_bal:
            gap = results[best]["balance"] - base["balance"]
            unit = "账户权益"
        else:
            gap = results[best]["net"] - base["net"]
            unit = "净利"
        print("最优策略：%s" % best)
        print("基准（始终持多 %d 手）：%s %.0f" % (a.qty, unit,
              base["balance"] if use_bal else base["net"]))
        if gap <= 0:
            print("\n⛔ %s 未跑赢基准（差 %.0f），不具备上线条件" % (best, gap))
            print("   策略的价值在于超越「什么都不做」，否则只是增加成本和风险")
        else:
            print("\n✓ %s 超越基准 %.0f，可进入模拟盘验证" % (best, gap))

    if getattr(a, "table", False):
        _print_bt_table(results, a, best, base)
    if getattr(a, "chart", False):
        _print_bt_chart(results, a, best, base)
    return 0


# 回测对比表的中文化策略名（界面表格用；命令行默认不带 --table）
_BT_ZH = {
    "donchian": "唐奇安通道", "ma_cross": "双均线", "atr_chan": "ATR通道",
    "turtle": "海龟(ATR止损)", "dual_thrust": "Dual Thrust",
    "rsi": "RSI超买超卖", "boll": "布林带", "always_long": "基准·始终持多",
}


def _print_bt_chart(results, a, best, base):
    """输出 <!--NICHART:...-->：各策略净利对比（界面渲染为真柱状图）。"""
    import charts
    order = [k for k in results if k != "always_long"]
    order += ["always_long"] if "always_long" in results else []
    vals, labels, meta = [], [], []
    for k in order:
        v = results[k]
        labels.append(_BT_ZH.get(k, k))
        vals.append(float(v.get("net", 0.0) or 0.0))
        meta.append([_BT_ZH.get(k, k),
                     "%s 元 / %d 笔 / 胜率 %.0f%%" % (
                         format(v.get("net", 0.0), ",.0f"),
                         v.get("n", 0), v.get("win_rate", 0.0))])
    gap = float(results[best].get("net", 0.0)) - float(
        results.get("always_long", {}).get("net", 0.0)) if best else 0.0
    charts.emit(charts.bar(
        "各策略净利对比", labels, vals, unit="元", zero=True,
        meta=[["最优", _BT_ZH.get(best, best) if best else "—"],
              ["与基准差", "%+.0f 元" % gap],
              ["样本", "净利 %d 笔以内，注意单笔占比" %
               sum(v.get("n", 0) for v in results.values())]],
    ))


def _print_bt_table(results, a, best, base):
    """输出 <!--NITABLE:...-->，界面据其渲染成真表格（手机端卡片化，不横滑）。"""
    order = [k for k in results if k != "always_long"]
    order += ["always_long"] if "always_long" in results else []
    rows = []
    for k in order:
        v = results[k]
        bal = v.get("balance")
        pnl_pct = ((bal / a.balance - 1.0) * 100.0
                   if (bal is not None and a.balance) else None)
        if k == "always_long":
            mark = "基准"
        elif k == best:
            mark = "最优"
        else:
            mark = "—"
        rows.append([
            _BT_ZH.get(k, k),
            "%d" % v.get("n", 0),
            format(v.get("net", 0.0), ",.0f"),
            "%.1f%%" % v.get("win_rate", 0.0),
            ("%.2f" % v["profit_factor"]) if v.get("profit_factor") not in
            (float("inf"), None) else "—",
            format(v.get("max_dd", 0.0), ",.0f"),
            format(bal, ",.0f") if bal is not None else "—",
            ("%+.2f%%" % pnl_pct) if pnl_pct is not None else "—",
            mark,
        ])
    payload = {"columns": ["策略", "笔数", "净利", "胜率", "盈亏比",
                           "最大回撤", "账户权益", "收益", "备注"],
               "rows": rows}
    print("\n<!--NITABLE:%s-->" % json.dumps(payload, ensure_ascii=False))


# ================================================================ trade

def _risk_gate(symbol, qty):
    """
    调用本项目既有风控做下单前检查。
    返回 (allow:bool, reasons:list)
    """
    reasons = []
    allow = True
    try:
        import ni
        # 熔断
        try:
            r = ni.cmd_check(argparse.Namespace()) if hasattr(ni, "cmd_check") else None
        except Exception:
            r = None
    except Exception:
        pass

    # 兜底：直接读状态文件判断
    try:
        st_path = os.path.join(DATA_DIR, "state.json")
        if os.path.exists(st_path):
            with open(st_path, "r", encoding="utf-8") as f:
                st = json.load(f)
            eq = float(st.get("equity", 0) or 0)
            if eq <= 0:
                reasons.append("无法读取账户权益，拒绝下单")
                allow = False
    except Exception:
        pass

    # 熔断标记文件（由 status/check 写入）
    try:
        cb = os.path.join(DATA_DIR, "circuit.json")
        if os.path.exists(cb):
            with open(cb, "r", encoding="utf-8") as f:
                d = json.load(f)
            if d.get("breached"):
                reasons.append("⛔ 熔断中：%s" % d.get("reason", ""))
                allow = False
    except Exception:
        pass

    # 人工急停
    kill = os.path.join(DATA_DIR, "TQ_KILL")
    if os.path.exists(kill):
        reasons.append("⛔ 急停开关存在（data/TQ_KILL），删除该文件才允许交易")
        allow = False

    return allow, reasons


def cmd_trade(a):
    """自动交易（默认演练，真实下单需两道确认）"""
    import tq_bridge as B
    _head("自动交易：%s" % a.symbol)

    live = bool(a.live)
    print("模式     %s" % ("真实下单 ⚠" if live else "模拟演练（不下真实单）"))

    allow, reasons = _risk_gate(a.symbol, a.qty)
    print("风控闸门 %s" % ("✓ 通过" if allow else "✕ 拦截"))
    for r in reasons:
        print("         %s" % r)

    if not allow:
        print("\n拒绝执行。急停文件：data/TQ_KILL（存在即禁交易）")
        return 1

    if live:
        if a.confirm != "YES":
            print("\n⛔ 真实下单需要 --confirm YES")
            print("   并且建议先用 --dry-run 跑一遍确认逻辑正确")
            return 1
        print("\n" + "!" * 60)
        print("!  即将向交易所发送真实订单")
        print("!  品种 %s  手数 %d  模式 %s" % (a.symbol, a.qty, a.mode))
        print("!" * 60)

    ok, ver, err = B.tqsdk_status()
    if not ok:
        return _die_tqsdk(err)

    mode = "real" if (live and a.mode == "real") else "sim"
    sess = B.TqSession(mode=mode, broker=a.broker,
                       account=a.broker_account, password=a.broker_password)
    try:
        sess.open()
    except Exception as e:
        print("连接失败：%s" % e)
        return 1

    try:
        from tqsdk import TargetPosTask
        tq_sym = B.symbol_to_tq(a.symbol, main=a.main)
        klines = sess.api.get_kline_serial(tq_sym, a.period * 60, data_length=300)
        quote = sess.api.get_quote(tq_sym)
        sess.api.wait_update()
        sig = _strategy_signal(klines, a.strategy, {"n": a.n}) or 0
        px = float(quote.last_price)
        print("\n最新价   %.0f" % px)
        print("信号     %s = %d" % (a.strategy, sig))
        print("目标仓位 %d 手" % (sig * a.qty))

        if a.dry_run or not live:
            print("\n[演练] 未发送任何订单。")
            print("       真实下单：--live --confirm YES --mode real（并填期货公司参数）")
            return 0

        # ---- 真实下单 ----
        tpt = TargetPosTask(sess.api, tq_sym, price="ACTIVE")
        tpt.set_target_volume(sig * a.qty)
        for _ in range(30):
            sess.api.wait_update()
        print("\n已提交目标仓位 %d 手（TargetPosTask 自动追单）" % (sig * a.qty))
        print("请用期货公司 App 复核成交情况")
        return 0
    finally:
        sess.close()


def cmd_contracts(a):
    """
    列出某品种所有可交易合约月份。

    ⚠ 为什么要有这个命令：
      拉取 NI2706 这类远月/未上市合约时，天勤不会推送行情，
      wait_update() 会一直等到超时（表现为「拉取超时」而非报错）。
      先在订阅前确认月份是否存在，可以把「卡 20 秒」变成「秒级明确结论」。
    """
    _head("可交易合约月份")
    import tq_bridge as B

    ok, ver, err = B.tqsdk_status()
    if not ok:
        print("  tqsdk 未安装：%s" % err)
        return 1

    base, digits = B.split_symbol(a.symbol)
    print("  品种 %s   交易所 %s" % (base, B.EXCHANGE_MAP.get(base, "SHFE")))
    print("  %s" % B.credential_hint())
    print(_line("-"))

    sess = B.TqSession(mode="sim")
    try:
        sess.open()
    except Exception as e:
        _print_login_error(e, indent="  ", doctor=False)
        return 1
    try:
        av = B.available_contracts(sess.api, base, refresh=True)
        if not av:
            print("  \u26a0 未取到合约列表：品种代码可能未登记，或接口异常")
            print("    已登记品种见 tq_bridge.EXCHANGE_MAP")
            return 1
        months = []
        for c in av:
            b, d = B.split_symbol(c.split(".")[-1] if "." in c else c)
            if d:
                months.append(b + d)
        months.sort()
        print("  共 %d 个未下市合约：\n" % len(months))
        line = []
        for m in months:
            line.append(m)
            if len(line) == 6:
                print("    " + "  ".join("%-9s" % x for x in line))
                line = []
        if line:
            print("    " + "  ".join("%-9s" % x for x in line))
        print(_line("-"))
        if digits and digits != "0":
            B._CONTRACT_CACHE.pop(base, None)
            okk, msg, _ = B.check_contract(sess.api, a.symbol, main=False)
            cur = B.symbol_to_tq(a.symbol)
            print("  指定合约 %-10s -> %-18s %s" % (
                a.symbol.upper(), cur,
                "\u2713 可订阅" if okk else "\u2715 " + msg))
            if not okk:
                print("    \u2192 改用主力月份或主连：python tq.py update --symbol %s0" % base)
        print("  \u26a0 远月合约即使存在也常零成交（无行情推送），拉取仍会超时；")
        print("     回测/实盘请用主力月份或主连。")
        return 0
    finally:
        sess.close()


# ================================================================ main

def main():
    ap = argparse.ArgumentParser(
        prog="tq.py", description="TQSDK 接入：数据 / 回测 / 自动交易")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("doctor", help="环境自检")
    p.add_argument("--symbol", default="NI2612")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("account", help="凭据管理")
    p.add_argument("--set", action="store_true")
    p.add_argument("--user", default=None)
    p.add_argument("--password", default=None)
    p.set_defaults(func=cmd_account)

    p = sub.add_parser("update", help="抓取并合并历史数据")
    p.add_argument("--symbol", default="NI2612")
    p.add_argument("--all", action="store_true",
                   help="全部品种：一次登录复用会话，失败不中断")
    p.add_argument("--only", default=None,
                   help="配合 --all，只拉指定品种，逗号分隔，如 NI,SS,AG")
    p.add_argument("--exclude", default=None,
                   help="配合 --all，排除指定品种，逗号分隔")
    p.add_argument("--limit", type=int, default=0,
                   help="配合 --all，只拉前 N 个（试跑用）")
    p.add_argument("--include-financial", action="store_true",
                   help="配合 --all，含中金所金融期货 IF/IH/IC/IM/T/TF/TS")
    p.add_argument("--include-dead", action="store_true",
                   help="配合 --all，含僵尸品种 FB/BB/WR 等")
    p.add_argument("--periods", default=None,
                   help="单品种默认 daily,5,15,60；--all 默认 daily")
    p.add_argument("--maxlen", type=int, default=8000)
    p.add_argument("--main", action="store_true", help="拉主连 KQ.m@ 而非指定月份")
    p.add_argument("--resume", action="store_true",
                   help="配合 --all，断点续传：跳过已完成的 (品种,周期)")
    p.add_argument("--reset-prog", action="store_true",
                   help="配合 --all，清除进度文件，全部重来")
    p.add_argument("--prog", default=None,
                   help="进度文件路径（默认 data/tq_all_min.progress.json）")
    p.add_argument("--dry-run", action="store_true",
                   help="配合 --all，只打印计划不联网（试跑用）")
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("backtest", help="策略回测")
    p.add_argument("--symbol", default="NI2612")
    p.add_argument("--start", default="2025-01-01")
    p.add_argument("--end", default="2025-10-01")
    p.add_argument("--period", type=int, default=60)
    p.add_argument("--strategy", default="all",
                   choices=["all"] + _STRAT_NAMES() + ["always_long"])
    p.add_argument("--qty", type=int, default=1)
    p.add_argument("--n", type=int, default=20)
    p.add_argument("--balance", type=float, default=100000.0)
    p.add_argument("--stop-atr", type=float, default=0.0,
                   help="ATR 跟踪止损倍数，0=关闭；建议 2.0")
    p.add_argument("--stop-bars", type=int, default=3,
                   help="止损后冷却 bar 数，防止立刻反手")
    p.add_argument("--main", action="store_true")
    p.add_argument("--table", action="store_true",
                   help="输出结构化表格（界面渲染用；命令行不带则行为不变）")
    p.add_argument("--chart", action="store_true",
                   help="输出结构化图表（界面渲染用；命令行不带则行为不变）")
    p.set_defaults(func=cmd_backtest)

    p = sub.add_parser("quote", help="实时行情盘口（具体合约，非主连）")
    p.add_argument("--symbols", default="NI2612",
                   help="逗号分隔，如 NI2612,SS2612,AG2612")
    p.add_argument("--main", action="store_true", help="查主连 KQ.m@ 而非指定月份")
    p.add_argument("--refresh", type=int, default=10, help="持续刷新秒数")
    p.add_argument("--once", action="store_true", help="只取一次就退出")
    p.set_defaults(func=cmd_quote)

    p = sub.add_parser("contracts", help="列出某品种可交易合约月份（排查拉取超时）")
    p.add_argument("--symbol", default="NI")
    p.set_defaults(func=cmd_contracts)

    p = sub.add_parser("strategies", help="列出可用策略")
    p.set_defaults(func=cmd_strategies)

    p = sub.add_parser("trade", help="自动交易（默认演练）")
    p.add_argument("--symbol", default="NI2612")
    p.add_argument("--qty", type=int, default=1)
    p.add_argument("--strategy", default="donchian",
                   choices=_STRAT_NAMES())
    p.add_argument("--period", type=int, default=60)
    p.add_argument("--n", type=int, default=20)
    p.add_argument("--stop-atr", type=float, default=0.0,
                   help="ATR 跟踪止损倍数，0=关闭；建议 2.0")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--live", action="store_true", help="真实下单")
    p.add_argument("--confirm", default=None, help="需填 YES")
    p.add_argument("--mode", default="sim", choices=["sim", "real"])
    p.add_argument("--broker", default=None, help="期货公司代码，如 银河期货")
    p.add_argument("--broker-account", default=None)
    p.add_argument("--broker-password", default=None)
    p.add_argument("--main", action="store_true")
    p.set_defaults(func=cmd_trade)

    a = ap.parse_args()
    if not getattr(a, "func", None):
        ap.print_help()
        return 0
    try:
        return a.func(a)
    except KeyboardInterrupt:
        print("\n已中断")
        return 130


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except UnicodeEncodeError:
        try:
            import safeio
            safeio.install()
        except Exception:
            pass
        sys.stderr.write(
            "\n[编码错误] 输出含当前终端无法显示的字符。"
            "已尝试切换 UTF-8，请重跑；仍失败可在命令前加："
            "set PYTHONIOENCODING=utf-8\n")
        sys.exit(3)
