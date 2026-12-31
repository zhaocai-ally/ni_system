# -*- coding: utf-8 -*-
"""
safeio —— 终端 / 重定向输出编码保护
===================================

问题背景（真实踩过的坑）：
  Windows 中文环境下，Python 检测到 stdout 不是控制台（例如
  `python tq.py backtest ... > aa.txt` 或管道给 more/findstr）时，
  会把 stdout 编码降级为 **gbk**。此时任何非 GBK 字符都会抛：

      UnicodeEncodeError: 'gbk' codec can't encode character '\u2713'

  典型触发字符：✓ ✕ ⚠ ⛔ 🎯 ▓ 以及部分中文标点。

设计：
  1. 优先 reconfigure 为 utf-8（Python 3.7+），一劳永逸；
  2. 若 reconfigure 不可用（旧解释器 / 已被替换的流），
     退化为包一层 errors='replace' 的 writer，保证不抛异常；
  3. 全程静默失败 —— 输出编码这件事不该中断业务。

用法（在每个命令行入口的最早位置调用一次）：
    import safeio; safeio.install()
"""

import sys

# 这些字符在 gbk 下无法编码，作为最后兜底把它们替换成 ASCII
_FALLBACK_MAP = {
    "\u2713": "[OK]",     # ✓
    "\u2715": "[X]",      # ✕
    "\u26a0": "[!]",      # ⚠
    "\u26d4": "[STOP]",   # ⛔
    "\u25cf": "*",        # ●
    "\u25cb": "o",        # ○
    "\u2593": "#",        # ▓
    "\u2591": "-",        # ░
    "\U0001f3af": "[TP]",  # 🎯
    "\U0001f4c8": "[UP]",  # 📈
    "\U0001f4c9": "[DN]",  # 📉
}


def _make_safe(stream):
    """给流包一层：先尝试 utf-8 写，失败则字符级降级，绝不抛异常。"""
    try:
        import io
        import codecs

        enc = (getattr(stream, "encoding", None) or "utf-8").lower()
        if enc.replace("-", "") in ("utf8", "utf-8", "utf8sig"):
            return stream  # 已经是 utf-8，无需处理
        return codecs.getwriter("utf-8")(stream.buffer, errors="replace") \
            if hasattr(stream, "buffer") else stream
    except Exception:
        return stream


def install(verbose=False):
    """强制 stdout / stderr 使用 utf-8；失败也不影响业务。"""
    changed = []
    for name in ("stdout", "stderr"):
        s = getattr(sys, name, None)
        if s is None:
            continue
        done = False
        # 方案 1：reconfigure（3.7+，最干净）
        reconfig = getattr(s, "reconfigure", None)
        if callable(reconfig):
            try:
                reconfig(encoding="utf-8", errors="replace")
                done = True
            except Exception:
                done = False
        # 方案 2：整流替换
        if not done:
            try:
                new_s = _make_safe(s)
                if new_s is not None and new_s is not s:
                    setattr(sys, name, new_s)
                    done = True
            except Exception:
                done = False
        if done:
            changed.append(name)
    if verbose and changed:
        sys.stderr.write("[safeio] 已强制 UTF-8 输出：%s\n" % ",".join(changed))
    return changed


def sanitize(text):
    """把无法在 gbk 下编码的符号替换成 ASCII（用于必须走 gbk 的场景）。"""
    if not isinstance(text, str):
        return text
    for k, v in _FALLBACK_MAP.items():
        if k in text:
            text = text.replace(k, v)
    return text


if __name__ == "__main__":
    install(verbose=True)
    print("✓ 中文与符号测试 ⚠ ⛔ 🎯 —— 若本行无异常，说明保护生效")
