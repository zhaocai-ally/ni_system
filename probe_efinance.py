# -*- coding: utf-8 -*-
"""
efinance / 东方财富 数据源探针
================================================================

用途：在【你自己的网络环境】下验证东方财富接口是否可达，
      以此判断 efinance 是否值得接入本项目。

为什么必须先跑这个：
  本项目行情走新浪，efinance 走东方财富（push2 / futsseapi）。
  两者可达性完全不同 —— 在部分网络下东财会 403 / 502。
  本人在开发机上实测东财不通，所以无法替你验证。
  装了库但接口不通 = 白装，还多一份依赖。

用法：
    python3 probe_efinance.py              # 全部检查
    python3 probe_efinance.py --efinance   # 只测 efinance 库（需已安装）

判读：
    ✓ 全部通过   → 可以接入，回来找我集成
    ✕ 东财不通   → 别接，新浪已够用（见下）
"""

import argparse
import json
import sys
import urllib.error
import urllib.request

UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Referer": "https://quote.eastmoney.com/",
}

# 东财期货接口（efinance 实际请求的就是这些）
EASTMONEY = [
    ("实时行情列表", "https://futsseapi.eastmoney.com/list/f?"
                     "orderBy=&sort=&pageSize=20&pageIndex=0&field=dm,sc,name,p,zsjd,zde,zdf,o,h,l,zjsj,vol,ccl,ccll"),
    ("历史K线", "https://push2his.eastmoney.com/api/qt/stock/kline/get?"
                "secid=114.jmm&klt=101&fqt=1&beg=0&end=20500101&fields1=f1,f2,f3,f4,f5&fields2=f51,f52,f53,f54,f55,f56,f57"),
]

# 新浪（本项目在用的源，作为对照）
SINA = [
    ("新浪日线", "https://stock.finance.sina.com.cn/futures/api/jsonp.php/var%20t/"
                 "InnerFuturesNewService.getDailyKLine?symbol=NI0"),
    ("新浪5分钟线", "https://stock.finance.sina.com.cn/futures/api/jsonp.php/var%20t/"
                    "InnerFuturesNewService.getFewMinLine?symbol=NI0&type=5"),
    ("新浪实时", "https://hq.sinajs.cn/list=nf_NI0"),
]


# ⚠ hq.sinajs.cn 要求 Referer 是新浪域名，用东财的 Referer 会 403。
#   探针必须按源分别给 Referer，否则会误报"新浪不可用"。
SINA_UA = {
    "User-Agent": UA["User-Agent"],
    "Referer": "https://finance.sina.com.cn",
}


def probe(name, url, headers=None, timeout=12):
    try:
        req = urllib.request.Request(url, headers=headers or UA)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
        return True, f"HTTP {r.status}  {len(body):,} 字节"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code} {e.reason}"
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:60]}"


def probe_efinance_lib():
    """直接调 efinance 库函数（比裸 URL 更可信，因为它带重试和解析）"""
    try:
        import efinance as ef
    except ImportError:
        return None, "未安装 efinance（pip install efinance）"

    out = []
    ok_all = True
    for label, fn in [("get_realtime_quotes", lambda: ef.futures.get_realtime_quotes()),
                      ("get_quote_history(日线)", lambda: ef.futures.get_quote_history("114.jmm"))]:
        try:
            df = fn()
            out.append((label, True, f"{df.shape[0]} 行 × {df.shape[1]} 列"))
        except Exception as e:
            ok_all = False
            out.append((label, False, f"{type(e).__name__}: {str(e)[:70]}"))
    return ok_all, out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--efinance", action="store_true", help="只测 efinance 库")
    a = ap.parse_args()

    print("=" * 72)
    print("  数据源探针：东财（efinance） vs 新浪（本项目在用）")
    print("=" * 72)

    if not a.efinance:
        print("\n【东方财富 · efinance 依赖的源】")
        em_ok = True
        for name, url in EASTMONEY:
            ok, msg = probe(name, url)
            em_ok = em_ok and ok
            print(f"  {'✓' if ok else '✕'} {name:<12} {msg}")

        print("\n【新浪 · 本项目在用的源（对照）】")
        sina_ok = True
        for name, url in SINA:
            ok, msg = probe(name, url, headers=SINA_UA)
            sina_ok = sina_ok and ok
            print(f"  {'✓' if ok else '✕'} {name:<12} {msg}")

    print("\n【efinance 库直连测试】")
    lib_ok, lib = probe_efinance_lib()
    if lib is None:
        print(f"  - {lib}")
    else:
        for label, ok, msg in lib:
            print(f"  {'✓' if ok else '✕'} {label:<24} {msg}")

    print("\n" + "=" * 72)
    print("  结论")
    print("=" * 72)
    if lib_ok is True:
        print("  ✓ 东方财富可达 → efinance 可用，值得接入（主要是分钟线补深度）")
    elif lib_ok is False:
        print("  ✕ 东方财富在你的网络下也不可达 → 不要接 efinance")
        print("    本项目新浪源已覆盖：日线 2796 条（2015 起）+ 5/15/30/60 分钟线")
        print("    唯一缺口是分钟线深度（新浪硬上限 1023 根），但这个缺口")
        print("    对风控系统影响有限 —— 风控用的是日线 ATR，不是分钟线。")
    else:
        print("  - 未安装 efinance，无法测试库直连。先 pip install efinance 再跑。")
    print("=" * 72)
    return 0 if lib_ok else 1


if __name__ == "__main__":
    sys.exit(main())
