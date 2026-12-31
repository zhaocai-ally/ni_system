# -*- coding: utf-8 -*-
"""
charts.py —— 结构化图表输出（供界面「美化视图」渲染为真图表）

设计原则（与 charts 无关的表格机制 NITABLE 保持一致）：
  1. 单一来源：命令行不带 --chart 时行为完全不变，不引入第二套实现
  2. 结构化：只输出数据（数值/标签），不输出任何绘图字符，
     界面据此画 SVG；ASCII 图仍由 discipline.curve_chart 负责
  3. 数据自解释：附带 meta（期末/回撤等）与 baseline（本金基准线）

输出格式：
  <!--NICHART:{json}-->

payload 结构：
  {
    "type": "line" | "bar",
    "title": "资金曲线",
    "unit": "元",
    "labels": ["2026-01-05", ...],        # x 轴
    "series": [{"name":"权益","values":[...]}],   # line 用，可多系列
    "values": [...],                       # bar 用，单系列
    "baseline": {"value": 28000, "label": "本金"},
    "zero": true,                          # bar 是否画零轴（月度盈亏需要）
    "meta": [["期末", "29,518"], ...]
  }
"""
import json


def _num(v):
    """数值安全化：None/NaN/inf/非数字 → None（界面画成断点，不崩）"""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def _nums(seq):
    return [_num(v) for v in (seq or [])]


def emit(payload):
    """打印结构化图表。调用方负责是否已加 --chart。"""
    print("\n<!--NICHART:%s-->" % json.dumps(payload, ensure_ascii=False))


def line(title, labels, series, unit="", baseline=None, meta=None):
    """
    折线图。series = [{"name":..., "values":[...]}, ...]
    点多时由界面抽稀 x 轴标签，这里不做删点（避免丢信息）。
    """
    payload = {
        "type": "line",
        "title": title,
        "unit": unit,
        "labels": [str(x) for x in (labels or [])],
        "series": [dict(name=str(s.get("name", "")),
                        values=_nums(s.get("values")))
                   for s in (series or [])],
    }
    if baseline:
        payload["baseline"] = {
            "value": _num(baseline.get("value")),
            "label": str(baseline.get("label", "基准")),
        }
    if meta:
        payload["meta"] = [[str(k), str(v)] for k, v in meta]
    return payload


def bar(title, labels, values, unit="", zero=False, meta=None, guides=None,
        scroll=None):
    """柱状图（正负自动分色）。

    guides: 参考线 [{"value":20,"label":"看多 +20","color":"#d29922"}]。
    界面把有效参考线画成虚线并纳入 y 轴范围；值非法（None/NaN）会被
    安全化成 null 后跳过，不影响老图表（不传 guides 时 payload 完全不变）。

    scroll: 柱数很多时（如全历史 2781 根）不挤在一屏，给界面一个
            {"bar_px": 14} 让它按每柱固定像素铺开并横向滚动。
            不传时 payload 与旧版逐字一致，其它图表不受影响。
    """
    payload = {
        "type": "bar",
        "title": title,
        "unit": unit,
        "labels": [str(x) for x in (labels or [])],
        "values": _nums(values),
        "zero": bool(zero),
    }
    if meta:
        payload["meta"] = [[str(k), str(v)] for k, v in meta]
    if guides:
        payload["guides"] = [{"value": _num(g.get("value")),
                              "label": str(g.get("label", "")),
                              "color": str(g.get("color", ""))}
                             for g in guides]
    if scroll:
        try:
            bp = float(scroll.get("bar_px", 14))
        except (TypeError, ValueError, AttributeError):
            bp = 14
        if bp != bp or bp <= 0:
            bp = 14
        payload["scroll"] = {"bar_px": max(6, min(48, bp))}
    return payload


def thin_labels(labels, max_n=12):
    """
    x 轴标签抽稀：保留首尾，中间等距取点。
    返回 [(index, label), ...]
    """
    n = len(labels or [])
    if n <= max_n:
        return [(i, labels[i]) for i in range(n)]
    step = max(1, int(round(n / float(max_n))))
    idx = list(range(0, n, step))
    if idx[-1] != n - 1:
        idx.append(n - 1)
    return [(i, labels[i]) for i in idx]
