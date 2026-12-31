# -*- coding: utf-8 -*-
"""
报告模块：A4 操作卡片、Excel 交易日志、HTML 仪表盘
"""
import base64, io, os

import engine as E


# 中文字体候选：按平台覆盖。Linux 常见文泉驿/思源，Windows 常见雅黑/黑体/宋体，
# macOS 常见苹方/黑体。顺序要靠前放质量好的。
CJK_CANDIDATES = [
    "WenQuanYi Micro Hei", "Noto Sans CJK SC", "Source Han Sans SC",
    "Microsoft YaHei", "PingFang SC", "Heiti SC",
    "SimHei", "SimSun", "KaiTi", "FangSong",
]
# 探测用字：选一个只有中文字体才有的常用字（沪镍的"镍"）
_CJK_PROBE = "镍沪止损"


def _has_cjk(path):
    """字体是否真的含中文字形 —— 名字叫 SimHei 也可能是残缺字体"""
    try:
        from matplotlib import ft2font
        f = ft2font.FT2Font(path)
        cmap = f.get_charmap() or {}
        return all(ord(ch) in cmap for ch in _CJK_PROBE)
    except Exception:
        try:
            from matplotlib import ft2font
            f = ft2font.FT2Font(path)
            for ch in _CJK_PROBE:
                f.load_char(ord(ch))
            return True
        except Exception:
            return False


def _font():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.font_manager as fm
    plt.rcParams["axes.unicode_minus"] = False

    # 逐个候选：不仅要能找到，还要真的含中文字形。
    # ⚠ 旧逻辑只看 findfont 是否抛错，最后必然落到 DejaVu Sans
    #   （无中文，渲染成空白/方框）—— Windows 上就是这样静默画出空卡片的。
    for name in CJK_CANDIDATES:
        try:
            path = fm.findfont(fm.FontProperties(family=name),
                               fallback_to_default=False)
        except Exception:
            try:
                path = fm.findfont(name, fallback_to_default=False)
            except Exception:
                continue
        if not path or not _has_cjk(path):
            continue
        plt.rcParams["font.sans-serif"] = [name]
        return plt

    # 全部失败：明确告知，不要静默画一张看不懂的图
    sys_mod = __import__("sys")
    print("  ⚠ 未找到可用的中文字体，卡片上的中文可能显示为空白或方框。")
    print("    已尝试：" + "、".join(CJK_CANDIDATES))
    print("    Linux: apt install fonts-wqy-microhei")
    print("    Windows: 确认存在 C:\\\\Windows\\\\Fonts\\\\msyh.ttc（微软雅黑）")
    print("    也可用 ni.py card --format html 生成不依赖字体的 HTML 版。")
    return plt


def money(x):
    return f"{x:,.0f}"


# ---------------------------------------------------------------- 卡片
# 供自检脚本读取：最近一次卡片布局的框范围与文字位置（figure 坐标）
_LAST_LAYOUT = {}


def render_card(p, out, check=None, alert_lines=None):
    """
    A4 操作卡片（PNG）—— 流式自适应布局。

    ⚠ 历史三段，都指向同一类根因：布局用【写死的 y 坐标】：
      1) 文字用 plt.text → 它作用于"当前 axes"；本图没有 axes，
         matplotlib 自动创建一个子图(zorder=0)，文字挂在上面；
         而彩色框是 fig.patches 的 Rectangle(zorder=1，不透明填充)，
         1 > 0 → 框把文字整片盖住，卡片只剩四个空框。→ 改 fig.text(zorder=3)。
      2) 改完能看见字了，但 y 坐标仍是写死的：阶梯多一行、权益变大
         导致数字变长、字体宽度不同 → 文字溢出框线。
         → 本版改为【逐行测量真实像素高度，动态决定每个框的高度】，
           不再有任何写死的 y。
      3) 长文本按可用像素宽度自动折行，不越出右边界。
      整体超页时自动缩放字号（最多 6 轮），保证一定放得下。
    """
    plt = _font()
    from matplotlib.patches import Rectangle
    sp, st = p["spec"], p["style_cfg"]

    FW, FH, DPI = 8.3, 11.7, 120
    fig = plt.figure(figsize=(FW, FH), dpi=DPI)
    fig.patch.set_facecolor("#FBFBF8")
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    PX_W, PX_H = FW * DPI, FH * DPI

    X0, X1 = 0.045, 0.955          # 框左右边界（figure 比例）
    PADX = 0.018                    # 框内文字距框边
    TX0, TX1 = X0 + PADX, X1 - PADX
    PADV, GAP, MTOP, MBOT = 13.0, 12.0, 15.0, 26.0   # 像素

    _mcache = {}
    def measure(s, size, weight="normal"):
        key = (s, round(size, 2), weight)
        if key not in _mcache:
            t = fig.text(0, 0, s, fontsize=size, weight=weight)
            bb = t.get_window_extent(renderer)
            t.remove()
            _mcache[key] = (bb.width, bb.height)
        return _mcache[key]

    def wrap(s, size, weight, xs, xe):
        """按可用像素宽度折行 → (行列表, 总高px)"""
        avail = max(24.0, (xe - xs) * PX_W)
        s = str(s)
        if "\n" in s:
            out_l = []
            hsum = 0.0
            for seg in s.split("\n"):
                l, h = wrap(seg, size, weight, xs, xe)
                out_l.extend(l); hsum += h
            return out_l, hsum
        w_all, h1 = measure(s, size, weight)
        if w_all <= avail or len(s) <= 1:
            return [s], h1 * 1.32
        n = max(1, int(len(s) * avail / w_all * 0.96))
        lines = [s[i:i + n] for i in range(0, len(s), n)]
        fixed = []
        for ln in lines:
            while len(ln) > 1 and measure(ln, size, weight)[0] > avail:
                ln = ln[:-1]
            fixed.append(ln)
        return fixed, h1 * len(fixed) * 1.32

    # ---------------- 内容（cell = (x, 文本, size, color, weight, x_end)）
    ad = p["addon"]
    q = p["qty"]
    eq = p.get("equity") or E.DEFAULT_EQUITY
    notional = sp["px"] * sp["mult"]
    if eq > 0 and notional > eq:
        warn = (f"{sp['name']} 1手名义价值 {money(notional)} 元，已超过账户本金 "
                f"{money(eq)} 元，保证金交易下存在穿仓可能。")
    else:
        warn = (f"{sp['name']} 1手名义价值 {money(notional)} 元，占账户 "
                f"{money(eq)} 元的 {notional / eq * 100:.1f}%；保证金交易下仍可能因"
                f"跳空穿仓，仓位务必留有余地。")

    def cell(x, s, size, color="#222", weight="normal", xe=TX1):
        return (x, s, size, color, weight, xe)

    blocks = []
    # 标题条
    blocks.append(dict(bg="#1F3B57", ec="#1F3B57", pad=11.0,
                       title=(f"{sp['name']} · {st['name']} 操作卡", 16, "white"),
                       rows=[[cell(TX0, f"账户 {money(p['equity'])} 元 · 参考价 "
                                    f"{money(p['entry'])} 元/吨 · "
                                    f"{E.now().strftime('%Y-%m-%d %H:%M')}",
                                   9, "#B9CFE3")]]))
    # 核心参数
    core = [("开仓手数", f"{p['qty']} 手", f"硬上限 {sp['max_qty']} 手"),
            ("止损价", money(p["stop"]),
             f"−{money(p['stop_w'])} 元/吨 · {st['stop_mult']}×ATR"),
            ("目标价", money(p["target"]),
             f"+{money(p['stop_w'] * p['rr'])} · 盈亏比 {p['rr']:.0f}:1"),
            ("单笔风险", f"{p['risk_pct'] * 100:.2f}%", f"{money(p['r_amt'])} 元"),
            ("保证金占用", f"{p['margin_pct'] * 100:.1f}%",
             f"{money(p['margin'])} 元 · 名义 {p['notional_x']:.2f}×账户"),
            ("1个停板损失", f"{p['limit_loss_pct'] * 100:.1f}%",
             f"{money(p['limit_loss'])} 元 · 停板 {sp['limit'] * 100:.0f}%")]
    blocks.append(dict(bg="#EAF1F7", ec="#1F3B57", pad=PADV,
                       title=("核心参数", 11.5, "#1F3B57"),
                       rows=[[cell(TX0, k, 10.2, "#333", xe=0.255),
                              cell(0.255, v, 11.3, "#1F3B57", "bold", 0.43),
                              cell(0.43, n, 9.2, "#777")]
                             for k, v, n in core]))
    # 移动止损阶梯
    lad_rows = [[cell(TX0, l["level"], 10, "#5A8A4A", "bold", 0.145),
                 cell(0.145, money(l["px"]), 10, "#222", "normal", 0.275),
                 cell(0.275, f"止损→ {money(l['stop'])}", 10, "#222", "normal", 0.485),
                 cell(0.485, l["action"], 9, "#666")]
                for l in p["ladder"]]
    lad_rows.append([cell(TX0,
                          (f"加仓：浮盈到 {money(ad['trigger'])}（1R）后加 1 手，"
                           f"两手止损移到成本价；跳空时按缺口计，非真零风险")
                          if ad["enabled"] else "加仓：" + ad["note"],
                          9, "#8A6D1F")])
    blocks.append(dict(bg="#F2F7EE", ec="#5A8A4A", pad=PADV,
                       title=("移动止损阶梯（只上移，绝不下移）", 11.5, "#3D6B30"),
                       rows=lad_rows))
    # 时间纪律
    blocks.append(dict(bg="#FFF6E8", ec="#C98A1F", pad=PADV,
                       title=("时间纪律", 11.5, "#96650F"),
                       rows=[[cell(TX0, k, 10, "#96650F", "bold", 0.275),
                              cell(0.275, v, 9.4, "#555")]
                             for k, v in [
                                 ("09:00–09:30", "只看不动，不追开盘跳空"),
                                 ("09:30–11:30", "第一、二交易窗口（10:15–10:30 小节休息）"),
                                 ("13:30–14:00", "第三窗口，尾盘方向常在此确立"),
                                 ("14:30", "时间止损：浮亏或横盘即平"),
                                 ("14:50", "强制清仓，日内不留仓"),
                                 ("21:00–01:00", "夜盘：对应LME活跃时段，跳空大，建议不持有隔夜敞口")]]))
    # 熔断 + 三条禁令
    brk_rows = [[cell(TX0, k, 10, "#8E2C22", "bold", 0.275),
                 cell(0.275, v, 9.4, "#555")]
                for k, v in [("连亏 2 笔", "当日停手"),
                             ("当日亏 3%", "立即平仓，当日停手"),
                             ("周回撤 5%", "停到下周，只复盘"),
                             ("月回撤 10%", "仓位归零，休一周"),
                             ("违规 2 次", "强制停机一周")]]
    brk_rows.append([cell(TX0, "三条禁令", 10.3, "#8E2C22", "bold")])
    for b_ in [("浮亏加仓摊平（1手已占账户 %.2f 倍名义）" % p["notional_x"])
               if q == 1 else "浮亏加仓摊平（已达 %d 手）" % q,
               "锁仓（仍付双边保证金与价差，且麻痹判断）",
               "下移或取消止损（把计划变成祈祷）"]:
        brk_rows.append([cell(TX0 + 0.006, "✕  " + b_, 9.4, "#8E2C22")])
    blocks.append(dict(bg="#FBEEEC", ec="#B03A2E", pad=PADV,
                       title=("熔断（触发后不得上调）", 11.5, "#8E2C22"),
                       rows=brk_rows))

    footer = [cell(X0, "参数为风控建议，非投资建议；保证金率、涨跌停、休市安排以"
                       "交易所与期货公司当日公告为准。", 8.4, "#999"),
              cell(X0, warn, 8.4, "#B03A2E")]

    # ---------------- 自适应缩放：整体放不下就缩字号
    base_pad = {id(bk): bk["pad"] for bk in blocks}

    def total_height(sc, gap):
        th = MTOP
        for bk in blocks:
            _, th1 = measure(bk["title"][0], bk["title"][1] * sc, "bold")
            h = bk["pad"] * 2 + th1 * 1.35
            for row in bk["rows"]:
                rh = 0.0
                for (x, s_, size, c_, w_, xe) in row:
                    _, hh = wrap(s_, size * sc, w_, x, xe)
                    rh = max(rh, hh)
                h += rh * 1.04
            th += h + gap
        for c_ in footer:
            _, hh = wrap(c_[1], c_[2] * sc, c_[4], c_[0], c_[5])
            th += hh
        return th + MBOT

    scale = 1.0
    base_gap = GAP
    for _ in range(6):
        need = total_height(scale, base_gap)
        if need <= PX_H:
            break
        scale *= max(0.72, (PX_H / need) * 0.985)

    # 内容不满一页时，把余量分给【框间距】和【框内边距】，
    # 避免全部挤在页面上半、下方留一大片空白（头重脚轻）。
    # 只分配 slack 的一部分，保证加回去后总高仍 <= 页高，不会溢出。
    slack = PX_H - total_height(scale, base_gap)
    if slack > 4:
        nslot = len(blocks) + 1
        add_gap = min(slack / nslot, 40.0)
        GAP = base_gap + add_gap
        rest = slack - add_gap * nslot
        if rest > 2:
            add_pad = min(rest / (2 * len(blocks)), 16.0)
            for bk in blocks:
                bk["pad"] = base_pad[id(bk)] + add_pad

    # ---------------- 绘制
    _layout = {"boxes": [], "texts": []}
    y = MTOP
    for bk in blocks:
        _, th1 = measure(bk["title"][0], bk["title"][1] * scale, "bold")
        h = bk["pad"] * 2 + th1 * 1.35
        row_hs = []
        for row in bk["rows"]:
            rh = 0.0
            for (x, s_, size, c_, w_, xe) in row:
                _, hh = wrap(s_, size * scale, w_, x, xe)
                rh = max(rh, hh)
            row_hs.append(rh * 1.04)
            h += rh * 1.04
        y0f, y1f = 1 - (y + h) / PX_H, 1 - y / PX_H
        fig.patches.append(Rectangle((X0, y0f), X1 - X0, y1f - y0f,
                                     transform=fig.transFigure, facecolor=bk["bg"],
                                     edgecolor=bk["ec"], linewidth=1.3,
                                     zorder=1, clip_on=False))
        _layout["boxes"].append((y0f, y1f))
        cy = y + bk["pad"]
        fig.text(TX0, 1 - cy / PX_H, bk["title"][0],
                 fontsize=bk["title"][1] * scale, color=bk["title"][2],
                 weight="bold", va="top", transform=fig.transFigure, zorder=3)
        cy += th1 * 1.35
        for row, rh in zip(bk["rows"], row_hs):
            for (x, s_, size, c_, w_, xe) in row:
                lines, _ = wrap(s_, size * scale, w_, x, xe)
                lh = rh / max(1, len(lines))
                for i, ln in enumerate(lines):
                    yy = 1 - (cy + i * lh) / PX_H
                    fig.text(x, yy, ln, fontsize=size * scale, color=c_,
                             weight=w_, va="top", transform=fig.transFigure,
                             linespacing=1.35, zorder=3)
                    _layout["texts"].append((x, yy))
            cy += rh
        y += h + GAP

    _layout["footer_start"] = len(_layout["texts"])   # 供自检：页脚起始下标
    cy = y + 4
    for (x, s_, size, c_, w_, xe) in footer:
        lines, _ = wrap(s_, size * scale, w_, x, xe)
        _, h1 = measure("Hg", size * scale, w_)
        for i, ln in enumerate(lines):
            yy = 1 - (cy + i * h1 * 1.35) / PX_H
            fig.text(x, yy, ln,
                     fontsize=size * scale, color=c_, weight=w_, va="top",
                     transform=fig.transFigure, linespacing=1.35, zorder=3)
            _layout["texts"].append((x, yy))
        cy += h1 * 1.35 * len(lines) + 3

    _LAST_LAYOUT.clear()
    _LAST_LAYOUT.update(_layout)
    _LAST_LAYOUT["scale"] = scale
    _LAST_LAYOUT["px_h"] = PX_H

    fig.savefig(out, facecolor=fig.get_facecolor())
    plt.close(fig)
    return out


# ---------------------------------------------------------------- HTML 卡片
def render_card_html(p, out):
    """HTML 版操作卡片：不依赖任何字体，浏览器直接打开/打印。

    存在的理由：PNG 版依赖 matplotlib 的中文字体。Windows / 精简 Linux 上
    常找不到 CJK 字体（WenQuanYi/SimHei 都没有），旧逻辑会静默回退到
    DejaVu Sans —— 中文渲染成空白，卡片只剩框。HTML 由浏览器渲染，
    中文百分百正常，且打印排版更可控。
    """
    sp, st = p["spec"], p["style_cfg"]
    esc = lambda x: (str(x).replace("&", "&amp;").replace("<", "&lt;")
                     .replace(">", "&gt;"))

    core = [("开仓手数", f"{p['qty']} 手", f"硬上限 {sp['max_qty']} 手"),
            ("止损价", money(p["stop"]),
             f"−{money(p['stop_w'])} 元/吨 · {st['stop_mult']}×ATR"),
            ("目标价", money(p["target"]),
             f"+{money(p['stop_w']*p['rr'])} · 盈亏比 {p['rr']:.0f}:1"),
            ("单笔风险", f"{p['risk_pct']*100:.2f}%", f"{money(p['r_amt'])} 元"),
            ("保证金占用", f"{p['margin_pct']*100:.1f}%",
             f"{money(p['margin'])} 元 · 名义 {p['notional_x']:.2f}×账户"),
            ("1个停板损失", f"{p['limit_loss_pct']*100:.1f}%",
             f"{money(p['limit_loss'])} 元 · 停板 {sp['limit']*100:.0f}%")]

    ladder = p["ladder"]
    times = [("09:00–09:30", "只看不动，不追开盘跳空"),
             ("09:30–11:30", "第一、二交易窗口（10:15–10:30 小节休息）"),
             ("13:30–14:00", "第三窗口，尾盘方向常在此确立"),
             ("14:30", "时间止损：浮亏或横盘即平"),
             ("14:50", "强制清仓，日内不留仓"),
             ("21:00–01:00", "夜盘：对应LME活跃时段，跳空大，建议不持有隔夜敞口")]
    brk = [("连亏 2 笔", "当日停手"), ("当日亏 3%", "立即平仓，当日停手"),
           ("周回撤 5%", "停到下周，只复盘"), ("月回撤 10%", "仓位归零，休一周"),
           ("违规 2 次", "强制停机一周")]
    ad = p["addon"]
    addon = (f"加仓：浮盈到 {money(ad['trigger'])}（1R）后加 1 手，"
             f"两手止损移到成本价；跳空时按缺口计，非真零风险"
             if ad["enabled"] else "加仓：" + ad["note"])
    q = p["qty"]
    bans = [("浮亏加仓摊平（1手已占账户 %.2f 倍名义）" % p["notional_x"]
             if q == 1 else "浮亏加仓摊平（已达 %d 手）" % q),
            "锁仓（仍付双边保证金与价差，且麻痹判断）",
            "下移或取消止损（把计划变成祈祷）"]

    eq = p.get("equity") or E.DEFAULT_EQUITY
    notional = sp["px"] * sp["mult"]
    if eq > 0 and notional > eq:
        warn = (f"{sp['name']} 1手名义价值 {money(notional)} 元，已超过账户本金 "
                f"{money(eq)} 元，保证金交易下存在穿仓可能。")
    else:
        warn = (f"{sp['name']} 1手名义价值 {money(notional)} 元，占账户 "
                f"{money(eq)} 元的 {notional/eq*100:.1f}%；保证金交易下仍可能因"
                f"跳空穿仓，仓位务必留有余地。")

    rows_html = "".join(
        f"<tr><td class='k'>{esc(k)}</td><td class='v'>{esc(v)}</td>"
        f"<td class='n'>{esc(n)}</td></tr>" for k, v, n in core)
    lad_html = "".join(
        f"<tr><td class='lv'>{esc(l['level'])}</td><td>{money(l['px'])}</td>"
        f"<td>止损→ {money(l['stop'])}</td><td class='n'>{esc(l['action'])}</td></tr>"
        for l in ladder)
    t_html = "".join(f"<tr><td class='k'>{esc(k)}</td><td>{esc(v)}</td></tr>"
                     for k, v in times)
    b_html = "".join(f"<tr><td class='k'>{esc(k)}</td><td>{esc(v)}</td></tr>"
                     for k, v in brk)
    ban_html = "".join(f"<li>{esc(x)}</li>" for x in bans)

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{esc(sp['name'])} · {esc(st['name'])} 操作卡</title>
<style>
 @page {{ size: A4; margin: 12mm; }}
 * {{ box-sizing: border-box; }}
 body {{ font-family: "Microsoft YaHei","PingFang SC","WenQuanYi Micro Hei",
        "Noto Sans CJK SC",sans-serif; margin:0; padding:16px; color:#222;
        background:#FBFBF8; }}
 .hd {{ background:#1F3B57; color:#fff; padding:12px 16px; border-radius:6px; }}
 .hd h1 {{ margin:0; font-size:19px; }}
 .hd p {{ margin:5px 0 0; font-size:11px; color:#B9CFE3; }}
 .box {{ border:1.3px solid; border-radius:5px; padding:10px 14px; margin-top:12px; }}
 h2 {{ margin:0 0 8px; font-size:13px; }}
 table {{ width:100%; border-collapse:collapse; font-size:12px; }}
 td {{ padding:3px 4px; vertical-align:top; }}
 td.k {{ width:88px; color:#333; }}
 td.v {{ width:130px; font-weight:bold; color:#1F3B57; font-size:13px; }}
 td.n {{ color:#777; font-size:11px; }}
 td.lv {{ font-weight:bold; color:#5A8A4A; width:60px; }}
 .core {{ background:#EAF1F7; border-color:#1F3B57; }}
 .core h2 {{ color:#1F3B57; }}
 .lad {{ background:#F2F7EE; border-color:#5A8A4A; }}
 .lad h2 {{ color:#3D6B30; }}
 .tm {{ background:#FFF6E8; border-color:#C98A1F; }}
 .tm h2 {{ color:#96650F; }}
 .tm td.k {{ color:#96650F; font-weight:bold; }}
 .br {{ background:#FBEEEC; border-color:#B03A2E; }}
 .br h2 {{ color:#8E2C22; }}
 .br td.k {{ color:#8E2C22; font-weight:bold; }}
 .br ul {{ margin:6px 0 0; padding-left:18px; font-size:11.5px; color:#8E2C22; }}
 .addon {{ font-size:11px; color:#8A6D1F; margin-top:6px; }}
 .ft {{ font-size:10px; color:#999; margin-top:10px; line-height:1.6; }}
 .warn {{ font-size:10px; color:#B03A2E; }}
</style></head><body>
<div class="hd">
  <h1>{esc(sp['name'])} · {esc(st['name'])} 操作卡</h1>
  <p>账户 {money(p['equity'])} 元 · 参考价 {money(p['entry'])} 元/吨 · {E.now().strftime('%Y-%m-%d %H:%M')}</p>
</div>
<div class="box core"><h2>核心参数</h2><table>{rows_html}</table></div>
<div class="box lad"><h2>移动止损阶梯（只上移，绝不下移）</h2>
  <table>{lad_html}</table>
  <div class="addon">{esc(addon)}</div></div>
<div class="box tm"><h2>时间纪律</h2><table>{t_html}</table></div>
<div class="box br"><h2>熔断（触发后不得上调）</h2>
  <table>{b_html}</table>
  <h2 style="margin-top:8px">三条禁令</h2><ul>{ban_html}</ul></div>
<div class="ft">参数为风控建议，非投资建议；保证金率、涨跌停、休市安排以交易所与期货公司当日公告为准。</div>
<div class="warn">{esc(warn)}</div>
</body></html>"""
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    return out




# ---------------------------------------------------------------- Excel
def export_excel(out, equity=E.DEFAULT_EQUITY):
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.chart import LineChart, BarChart, Reference
    from openpyxl.utils import get_column_letter

    thin = Side(style="thin", color="FFCCCCCC")
    bd = Border(left=thin, right=thin, top=thin, bottom=thin)
    hd_fill = PatternFill("solid", fgColor="FF1F3B57")
    hd_font = Font(color="FFFFFF", bold=True, size=11)
    pos_font = Font(color="FF9C0006")
    neg_font = Font(color="FF006100")

    def header(ws, ncol):
        for c in range(1, ncol + 1):
            cell = ws.cell(row=1, column=c)
            cell.fill = hd_fill
            cell.font = hd_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
            cell.border = bd

    def widths(ws, ws_widths):
        for i, w in enumerate(ws_widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = w

    def frame(ws, ncol, nrow):
        for row in ws.iter_rows(min_row=2, max_row=max(nrow, 2), max_col=ncol):
            for c in row:
                c.border = bd

    wb = Workbook()

    # 1 交易日志
    ws = wb.active
    ws.title = "交易日志"
    cols = ["时间", "品种", "风格", "方向", "入场价", "出场价", "手数", "盈亏(元)", "占账户%", "违规", "备注"]
    ws.append(cols)
    for r in E.load_trades():
        ws.append([r["time"], r["symbol"], r["style"], "多" if r["side"] == "long" else "空",
                   r["entry"], r["exit"], r["qty"], round(r["pnl"], 2),
                   round(r["pnl"] / equity * 100, 2), "是" if r["violation"] else "", r["note"]])
    nrow = ws.max_row
    if nrow == 1:
        ws.append(["（示例）", "NI", "intraday", "多", 124000, 122600, 1, -1424.66, -1.42, "", "被止损，按规则离场"])
        ws.append(["（示例）", "NI", "intraday", "多", 124000, 126800, 1, 2795.25, 2.80, "", "达目标，全平"])
        nrow = ws.max_row
    header(ws, len(cols))
    widths(ws, [18, 8, 11, 7, 11, 11, 7, 11, 10, 7, 34])
    frame(ws, len(cols), nrow)
    for r in range(2, nrow + 1):
        c = ws.cell(row=r, column=8)
        c.font = pos_font if (c.value or 0) >= 0 else neg_font

    # 2 当前持仓
    ws = wb.create_sheet("当前持仓")
    ws.append(["#", "开仓时间", "品种", "风格", "方向", "入场价", "手数", "止损", "目标", "备注", "截止日"])
    for p in E.load_positions():
        # ⚠ positions 用 opened、trades 用 opened_at，两个字段名不同；
        #   旧记录/手工编辑的持仓可能两者皆无，直接 p["opened"] 会 KeyError
        #   并让整个 export 崩溃。缺就留空，不要因为一个字段拖垮整张表。
        ws.append([p.get("id", ""), p.get("opened") or p.get("opened_at") or "",
                   p.get("symbol", ""), p.get("style", ""),
                   "多" if p.get("side") == "long" else "空",
                   p.get("entry", ""), p.get("qty", ""),
                   p.get("stop", ""), p.get("target", ""),
                   p.get("note", ""), p.get("deadline", "")])
    if ws.max_row == 1:
        ws.append(["（空）", "", "", "", "", "", "", "", "", "暂无持仓", ""])
    header(ws, 11)
    widths(ws, [5, 18, 8, 11, 7, 11, 7, 11, 11, 30, 12])
    frame(ws, 11, ws.max_row)

    # 3 复盘统计
    import analytics
    rv = analytics.review(equity)
    ws = wb.create_sheet("复盘统计")
    ws.append(["指标", "数值", "说明"])
    if rv["n"]:
        pf = f"{rv['pf']:.2f}" if rv["pf"] != float("inf") else "∞"
        ar = f"{rv['avg_r']:.2f}" if rv["avg_r"] != float("inf") else "∞"
        items = [
            ("交易笔数", rv["n"], "含全部已平仓交易"),
            ("胜率", f"{rv['winrate']*100:.1f}%", f"盈 {rv['wins']} / 亏 {rv['losses']}"),
            ("净利润", round(rv["net"], 2), f"占账户 {rv['net']/equity*100:.2f}%"),
            ("平均每笔", round(rv["expectancy"], 2), "期望值 = 净利润 / 笔数"),
            ("平均盈利", round(rv["avg_win"], 2), ""),
            ("平均亏损", round(rv["avg_loss"], 2), ""),
            ("盈利因子 PF", pf, "毛盈利 / 毛亏损，>1.5 较健康"),
            ("实际盈亏比", ar, "平均盈利 / 平均亏损"),
            ("最大单笔盈利", round(rv["best"], 2), ""),
            ("最大单笔亏损", round(rv["worst"], 2), "若超过单笔风险预算 → 止损未执行"),
            ("最大回撤", round(rv["max_dd"], 2), f"占账户 {rv['max_dd_pct']*100:.2f}%"),
            ("最长连亏", rv["max_lose_streak"], "笔"),
            ("最长连盈", rv["max_win_streak"], "笔"),
            ("违规次数", rv["violations"], "下移止损/摊平/锁仓"),
        ]
    else:
        items = [("交易笔数", 0, "暂无交易记录，先用 log 命令记录")]
    for k, v, note in items:
        ws.append([k, v, note])
    header(ws, 3)
    widths(ws, [22, 16, 46])
    frame(ws, 3, ws.max_row)

    # 4 权益曲线
    if rv["n"]:
        ws = wb.create_sheet("权益曲线")
        ws.append(["笔序", "累计盈亏", "账户权益"])
        for i, c in enumerate(rv["equity_curve"], start=1):
            ws.append([i, round(c, 2), round(equity + c, 2)])
        header(ws, 3)
        widths(ws, [8, 14, 14])
        frame(ws, 3, ws.max_row)
        ch = LineChart()
        ch.title = "账户权益曲线"
        ch.y_axis.title = "权益(元)"
        ch.x_axis.title = "交易笔序"
        data = Reference(ws, min_col=3, min_row=1, max_row=ws.max_row)
        cats = Reference(ws, min_col=1, min_row=2, max_row=ws.max_row)
        ch.add_data(data, titles_from_data=True)
        ch.set_categories(cats)
        ch.height, ch.width = 9, 20
        ws.add_chart(ch, "E2")

    # 5 品种参数
    ws = wb.create_sheet("品种参数")
    ws.append(["品种", "板块", "参考价", "单位/手", "涨跌停", "交易所保证金",
               "公司实收", "1手名义", "ATR", "手数上限", "说明"])
    import market
    import universe as _U
    for k in sorted(_U.UNIVERSE):
        c = market.cached_price(k)
        px = (c or {}).get("px") or 0
        if not px:
            continue
        sp = E.build_spec(k, px)
        atr = sp["atr"]
        ws.append([f"{sp['name']}({k})", sp["sector"], round(px, 2),
                   f"{sp['mult']}{sp['unit']}", f"{sp['limit']*100:.0f}%",
                   f"{_U.ALL[k]['exch_margin']*100:.0f}%",
                   f"{E.firm_margin_rate(sp)*100:.0f}%",
                   round(px * sp["mult"], 0), round(atr, 2), sp["max_qty"],
                   f"停板{sp['limit']*100:.0f}% · ATR≈{sp['atr_pct']*100:.1f}%×价格"])
    header(ws, 11)
    widths(ws, [14, 8, 11, 11, 9, 14, 11, 13, 10, 10, 34])
    frame(ws, 11, ws.max_row)

    # 6 熔断规则
    ws = wb.create_sheet("熔断规则")
    ws.append(["触发条件", "强制动作", "当前状态"])
    s = E.stats(equity)
    ws.append(["连续 2 笔亏损", "当日停止开新仓", f"当前连亏 {s['consec_loss']} 笔"])
    ws.append(["当日亏损 ≥ 3%", "立即平仓，当日停手", f"当前 {s['day']/equity*100:+.2f}%"])
    ws.append(["周回撤 ≥ 5%", "停到下周，只复盘", f"当前 {s['week']/equity*100:+.2f}%"])
    ws.append(["月回撤 ≥ 10%", "仓位归零，休一周", f"当前 {s['month']/equity*100:+.2f}%"])
    ws.append(["当月违规 2 次", "强制停机一周", f"当前 {s['violations']} 次"])
    ws.append(["汇总", "是否熔断", "⛔ 是" if s["halted"] else "✓ 否"])
    header(ws, 3)
    widths(ws, [20, 26, 22])
    frame(ws, 3, ws.max_row)

    # 7 风险日历
    ws = wb.create_sheet("风险日历")
    ws.append(["日期", "事项"])
    for d, txt in E.CALENDAR:
        ws.append([d, txt])
    header(ws, 2)
    widths(ws, [14, 60])
    frame(ws, 2, ws.max_row)

    wb.save(out)
    return out


# ---------------------------------------------------------------- HTML 仪表盘
def render_dashboard(out, equity=E.DEFAULT_EQUITY, price_map=None, plan=None):
    plt = _font()
    import analytics
    import market

    rv = analytics.review(equity)
    st = E.stats(equity)
    quotes = {}
    for sym in E.SPECS:
        q = market.fetch_symbol(sym)
        if q and q.get("ok"):
            quotes[sym] = q
    cmp_rows = analytics.compare(equity, {k: v["last"] for k, v in quotes.items()})

    imgs = {}
    # 权益曲线
    if rv["n"]:
        fig, ax = plt.subplots(figsize=(7.4, 2.9), dpi=120)
        ax.plot(range(1, len(rv["equity_curve"]) + 1),
                [equity + c for c in rv["equity_curve"]], color="#1F3B57", lw=2)
        ax.axhline(equity, color="#999", ls="--", lw=1)
        ax.set_title("账户权益曲线", fontsize=11)
        ax.grid(alpha=.3, ls="--")
        ax.set_ylabel("权益(元)", fontsize=9)
        buf = io.BytesIO()
        fig.savefig(buf, format="png", bbox_inches="tight")
        plt.close(fig)
        imgs["equity"] = base64.b64encode(buf.getvalue()).decode()
    # 回测路径
    bt = analytics.backtest("NI", "intraday", equity)
    fig, ax = plt.subplots(figsize=(7.4, 2.9), dpi=120)
    for c in bt["curves"]:
        ax.plot(range(1, len(c) + 1), [equity + v for v in c], lw=0.9, alpha=.55)
    ax.axhline(equity, color="#999", ls="--", lw=1)
    ax.set_title(f"蒙特卡洛回测：{bt['n']}笔 × 60条路径（胜率{bt['winrate']*100:.0f}%、盈亏比{bt['rr']:.0f}:1）",
                 fontsize=10.5)
    ax.grid(alpha=.3, ls="--")
    ax.set_ylabel("权益(元)", fontsize=9)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    plt.close(fig)
    imgs["backtest"] = base64.b64encode(buf.getvalue()).decode()

    # 全品种筛选结果
    _screen_html = ""
    try:
        _rows = analytics.screen(equity, "intraday", None, max_notional_x=2.0)
        _sm = analytics.screen_summary(_rows)
        _tr = "".join(
            f"<tr><td>{r['name']}</td><td>{r['sector']}</td><td>{r['qty']}</td>"
            f"<td>{r['pos_notional_x']:.2f}×</td><td>{r['pos_margin_pct']*100:.1f}%</td>"
            f"<td>{r['pos_risk_pct']*100:.1f}%</td><td>{r['pos_limit_pct']*100:.1f}%</td>"
            f"<td>{r['grade']}</td></tr>" for r in _rows[:14])
        _bad = [r for r in _rows if r["grade"] == "不适合"]
        _bad_html = ""
        if _bad:
            _bad_html = ("<div class='sub' style='margin-top:10px'><b>不适合 "
                         f"{E.equity_label(equity)}账户：</b>"
                         + "、".join(f"{r['name']}（1手 {r['notional_x']:.1f}× 账户）"
                                    for r in _bad[:8]) + "</div>")
        _screen_html = f"""<div class="card"><h2>全品种适配性筛选（{_sm['total']} 个品种）</h2>
<div class="sub">友好 {_sm['friendly']} · 可接受 {_sm['ok']} · 勉强 {_sm['marginal']} ·
不适合 {_sm['bad']}　—　手数 = min(风险预算 2%、名义敞口 ≤2×、保证金 ≤30%、品种上限)</div>
<table><tr><th>品种</th><th>板块</th><th>手数</th><th>名义/账户</th><th>占用</th>
<th>单笔风险</th><th>停板损失</th><th>评级</th></tr>{_tr}</table>{_bad_html}</div>"""
    except Exception:
        pass

    # 滑点分布图
    try:
        import slippage as _SL
        _rows = _SL.enriched()
        if _rows and len(_rows) >= 5:
            fig, axes = plt.subplots(1, 2, figsize=(11, 3.1), dpi=120)
            ax = axes[0]
            ticks = [r["ticks"] for r in _rows]
            ax.hist(ticks, bins=min(24, max(6, len(set(ticks)))), color="#5A8A9A",
                    edgecolor="white")
            ax.axvline(0, color="#B03A2E", ls="--", lw=1.2)
            ax.set_title("滑点分布（tick，正值=不利）", fontsize=10.5)
            ax.set_xlabel("滑点 (tick)", fontsize=9)
            ax.grid(alpha=.3, ls="--", axis="y")
            ax2 = axes[1]
            by = {}
            for r in _rows:
                by.setdefault(r["order_type"], []).append(r["ticks"])
            labels, data = [], []
            for k in ("limit", "market", "exit", "stop"):
                if k in by:
                    labels.append(k)
                    data.append(by[k])
            if data:
                bp = ax2.boxplot(data, labels=labels, patch_artist=True,
                                 widths=0.55, showfliers=True)
                for b in bp["boxes"]:
                    b.set(facecolor="#CFE0E8", edgecolor="#1F3B57")
                ax2.axhline(0, color="#B03A2E", ls="--", lw=1)
                ax2.set_title("按订单类型", fontsize=10.5)
                ax2.set_ylabel("滑点 (tick)", fontsize=9)
                ax2.grid(alpha=.3, ls="--", axis="y")
            fig.tight_layout()
            buf = io.BytesIO()
            fig.savefig(buf, format="png", bbox_inches="tight")
            plt.close(fig)
            imgs["slippage"] = base64.b64encode(buf.getvalue()).decode()
    except Exception:
        pass

    def pct(x, invert=False):
        good = x < 0 if invert else x >= 0
        return "pos" if good else "neg"

    halt_html = ""
    if st["halted"]:
        halt_html = "<div class='halt'><b>⛔ 熔断中，禁止开新仓</b><ul>" + \
                    "".join(f"<li>{b}</li>" for b in st["breaches"]) + "</ul></div>"

    qrows = "".join(
        f"<tr><td>{r['name']}({r['symbol']})</td><td>{r['px']:,.0f}</td>"
        f"<td>{r['notional_x']:.2f}×</td><td>{r['margin_pct']*100:.1f}%</td>"
        f"<td>{r['limit_pct']*100:.1f}%</td><td>{r['atr']:,.0f}</td>"
        f"<td>{r['divisible']}</td></tr>" for r in cmp_rows)

    if rv["n"]:
        pf = f"{rv['pf']:.2f}" if rv["pf"] != float("inf") else "∞"
        kpi = f"""
        <div class="kpis">
          <div class="kpi"><span>交易笔数</span><b>{rv['n']}</b></div>
          <div class="kpi"><span>胜率</span><b>{rv['winrate']*100:.1f}%</b></div>
          <div class="kpi"><span>净利润</span><b class="{pct(rv['net'])}">{rv['net']:,.0f}</b></div>
          <div class="kpi"><span>盈利因子</span><b>{pf}</b></div>
          <div class="kpi"><span>最大回撤</span><b class="neg">{rv['max_dd_pct']*100:.2f}%</b></div>
          <div class="kpi"><span>违规</span><b class="viol">{'有' if rv['violations'] else '无'}</b></div>
        </div>"""
        eq_img = f"<img src='data:image/png;base64,{imgs['equity']}'>" if "equity" in imgs else ""
    else:
        kpi = "<p class='empty'>暂无交易记录。用 <code>python3 ni.py log</code> 记录后这里会出现统计。</p>"
        eq_img = ""

    cal = "".join(f"<tr><td>{d}</td><td>{t}</td></tr>" for d, t in E.CALENDAR[:12])

    # 滑点卡片
    try:
        import slippage as _SL2
        _m = _SL2.model()
        _vc = _SL2.vol_correlation()
        if _m:
            _rows_html = "".join(
                f"<tr><td>{r['key'][0]}/{r['key'][1]}</td><td>{r['n']}</td>"
                f"<td>{r['med_ticks']:.1f}</td><td>{r['p90_ticks']:.1f}</td>"
                f"<td>{r['worst_ticks']:.0f}</td><td>{r['p90_atr']*100:.2f}%</td></tr>"
                for r in _m)
            _img = (f"<img src='data:image/png;base64,{imgs['slippage']}'>"
                    if "slippage" in imgs else "")
            _band = ""
            if _vc:
                _top = _vc["bands"][-1] if _vc["bands"] else None
                _band = "".join(
                    f"<tr><td>{b['band']}</td><td>{b['n']}</td>"
                    f"<td>{b['mean_ticks']:.1f}</td><td>{b['share_pct']:.1f}%</td></tr>"
                    for b in _vc["bands"])
                if _top:
                    _band += (f"<tr><td colspan='4' style='color:#B03A2E'>"
                              f"最剧烈的 {_top['n']} 笔贡献了 {_top['share_pct']:.0f}% 的滑点成本"
                              f"——滑点在最需要止损的时刻最大</td></tr>")
            slip_html = f"""{_img}
<table><tr><th>品种/类型</th><th>笔数</th><th>中位tick</th><th>P90</th><th>最差</th><th>P90/ATR</th></tr>
{_rows_html}</table>
<h2 style='font-size:13px;margin:14px 0 8px'>滑点集中度</h2>
<table><tr><th>分档</th><th>笔数</th><th>均tick</th><th>占总成本</th></tr>{_band}</table>"""
        else:
            slip_html = ("<p class='empty'>暂无成交记录。"
                         "用 <code>ni.py slip --add 'NI,buy,1,stop,123000,123010'</code> "
                         "或 <code>--import-csv 成交明细.csv</code> 录入后这里会出现模型。</p>")
    except Exception:
        slip_html = "<p class='empty'>滑点模块暂不可用</p>"

    # 页脚"沪镍 1 手名义 vs 账户"：曾写死"10 万账户"，与真实权益对不上
    _ni_notional = E.SPECS['NI']['px']
    _ni_x = (_ni_notional / equity) if equity else 0.0
    _eq_lbl = E.equity_label(equity)
    _ni_foot = (f"沪镍 1 手名义价值约 {_ni_notional:,.0f} 元，约为当前账户"
                f"（{_eq_lbl}）的 {_ni_x:.2f} 倍"
                + ("，保证金交易下存在穿仓可能。" if _ni_x >= 1 else "。"))

    html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>沪镍交易风控仪表盘</title><style>
*{{box-sizing:border-box}}body{{margin:0;background:#F4F6F8;color:#222;
font-family:-apple-system,BlinkMacSystemFont,"WenQuanYi Micro Hei","PingFang SC","Microsoft YaHei",sans-serif}}
.wrap{{max-width:1080px;margin:0 auto;padding:20px}}
h1{{font-size:20px;margin:0 0 4px}}h2{{font-size:15px;margin:22px 0 10px;color:#1F3B57}}
.sub{{color:#777;font-size:12px;margin-bottom:14px}}
.card{{background:#fff;border:1px solid #E3E8EC;border-radius:10px;padding:16px;margin-bottom:14px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th{{background:#1F3B57;color:#fff;padding:7px 8px;text-align:left}}
td{{padding:7px 8px;border-bottom:1px solid #EEE}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px}}
.kpi{{background:#F8FAFB;border:1px solid #E3E8EC;border-radius:8px;padding:10px;text-align:center}}
.kpi span{{display:block;font-size:11px;color:#777;margin-bottom:4px}}
.kpi b{{font-size:19px}}.pos{{color:#C0392B}}.neg{{color:#1E7A46}}.viol{{color:#B03A2E;font-weight:700}} /* 国内习惯：正红负绿；违规为状态警示 */
.halt{{background:#FBEEEC;border:1px solid #B03A2E;border-radius:8px;padding:12px;margin-bottom:14px;color:#8E2C22}}
.halt ul{{margin:8px 0 0 18px;padding:0;font-size:13px}}
img{{width:100%;border:1px solid #E3E8EC;border-radius:8px;margin-top:8px}}
code{{background:#EEF2F5;padding:1px 5px;border-radius:4px;font-size:12px}}
.empty{{color:#888;font-size:13px}}
.foot{{color:#999;font-size:11px;margin-top:18px;line-height:1.7}}
.grid2{{display:grid;grid-template-columns:1fr 1fr;gap:14px}}
@media(max-width:760px){{.grid2{{grid-template-columns:1fr}}}}
</style></head><body><div class="wrap">
<h1>沪镍交易风控仪表盘</h1>
<div class="sub">账户权益 {equity:,.0f} 元 · 更新 {E.now().strftime('%Y-%m-%d %H:%M')} · 数据来源：新浪期货行情、本地交易日志</div>
{halt_html}
<div class="card"><h2>账户状态</h2>
<table><tr><th>周期</th><th>盈亏(元)</th><th>占账户</th><th>连亏</th><th>违规</th></tr>
<tr><td>当日</td><td class="{pct(st['day'])}">{st['day']:,.0f}</td><td class="{pct(st['day'])}">{st['day']/equity*100:+.2f}%</td>
<td rowspan="3">{st['consec_loss']} 笔</td><td rowspan="3">{st['violations']} 次</td></tr>
<tr><td>近7日</td><td class="{pct(st['week'])}">{st['week']:,.0f}</td><td class="{pct(st['week'])}">{st['week']/equity*100:+.2f}%</td></tr>
<tr><td>当月</td><td class="{pct(st['month'])}">{st['month']:,.0f}</td><td class="{pct(st['month'])}">{st['month']/equity*100:+.2f}%</td></tr>
</table></div>
<div class="card"><h2>实时行情</h2>
<table><tr><th>品种</th><th>最新价</th><th>名义/账户</th><th>1手保证金占用</th><th>1停板损失</th><th>ATR</th><th>可分批</th></tr>
{qrows}</table>
<div class="sub">名义/账户 = 1手名义价值 ÷ 账户权益；停板损失 = 1手 × 停板幅度</div></div>
<div class="card"><h2>交易复盘</h2>{kpi}{eq_img}</div>
<div class="card"><h2>蒙特卡洛回测（按当前规则）</h2>
<img src="data:image/png;base64,{imgs['backtest']}">
<table><tr><th>情景</th><th>期末盈亏</th><th>占账户</th></tr>
<tr><td>悲观（10分位）</td><td class="neg">{bt['p10']:,.0f}</td><td class="neg">{bt['p10_pct']*100:+.1f}%</td></tr>
<tr><td>中位</td><td class="{pct(bt['median'])}">{bt['median']:,.0f}</td><td class="{pct(bt['median'])}">{bt['median_pct']*100:+.1f}%</td></tr>
<tr><td>乐观（90分位）</td><td class="pos">{bt['p90']:,.0f}</td><td class="pos">{bt['p90_pct']*100:+.1f}%</td></tr>
<tr><td>账户失效概率（亏50%）</td><td colspan="2">{bt['ruin_prob']*100:.0f}%</td></tr>
<tr><td>最大回撤（中位）</td><td colspan="2" class="neg">{bt['max_dd_median']:,.0f}</td></tr>
</table>
<div class="sub">假设胜率 {bt['winrate']*100:.0f}%、盈亏比 {bt['rr']:.0f}:1、{bt['n']} 笔、每笔风险 {bt['r_amt']:,.0f} 元。
仅用于检验手数与连亏承受度，非收益预测。</div></div>
{_screen_html}
<div class="card"><h2>滑点建模（真实成交校准）</h2>
{slip_html}</div>
<div class="grid2">
<div class="card"><h2>风险日历</h2><table><tr><th>日期</th><th>事项</th></tr>{cal}</table></div>
<div class="card"><h2>熔断阈值</h2><table><tr><th>触发</th><th>动作</th></tr>
<tr><td>连亏 2 笔</td><td>当日停手</td></tr>
<tr><td>当日亏 3%</td><td>立即平仓，当日停手</td></tr>
<tr><td>周回撤 5%</td><td>停到下周，只复盘</td></tr>
<tr><td>月回撤 10%</td><td>仓位归零，休一周</td></tr>
<tr><td>违规 2 次</td><td>强制停机一周</td></tr>
</table></div></div>
<div class="foot">
本页为风险管理工具输出，不构成投资建议，不产生交易信号。<br>
{_ni_foot}<br>
保证金率、涨跌停、休市安排会随交易所公告调整；ATR 为估算值，极端行情下实际损失远超测算。
</div>
</div></body></html>"""
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    return out
