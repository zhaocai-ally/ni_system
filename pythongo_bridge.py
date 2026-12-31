"""
pythongo 桥接：本地算信号 → 无限易 PythonGO 执行

================================================================
分工边界（重要）
================================================================
本地（本模块）：  信号计算、参数寻优、回测、手数/止损/目标、风险校验
PythonGO（终端）：只负责订阅行情 + 按指令下单 + 平仓

为什么这么分：
  1. PythonGO 依赖无限易客户端，无法脱离运行，重计算会拖慢客户端主线程
     （官方与社区资料均提及这点）
  2. 本地已有 17MB 真实历史 + 回测/寻优/显著性检验，这些在终端里做不了
  3. 手数必须由风控预算倒推 —— 这一步放在终端算，等于把风控交出去

================================================================
⚠ 接口以官方文档为准
================================================================
本模块的 send_order / auto_close_position / cancel_order 签名依据
无限易 PythonGO v2 在线文档整理：
  https://infinitrader.quantdo.com.cn/pythongo_v2/modules/pythongo_base
不同版本可能微调，生成脚本后请先在【模拟账户】或【最小手数】验证。
"""
import json
import os
import datetime as dt

import universe as U
import engine as E
import signals as S
import contract as C

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SIGNAL_DIR = os.path.join(DATA, "pythongo")
os.makedirs(SIGNAL_DIR, exist_ok=True)

VERSION = 1

# ------------------------------------------------------------ 代码转换
def exch_of(code):
    """品种代码 → 交易所代码（SHFE/DCE/CZCE/INE/CFFEX）"""
    base = "".join(ch for ch in code.upper() if ch.isalpha())
    it = U.ALL.get(base)
    return it["exch"] if it else None


def to_pythongo(code_raw):
    """
    我们的合约写法 → pythongo 需要的 (exchange, instrument_id)

    ⚠ 这里有个真实的坑：pythongo 的 instrument_id 用【小写】，
       而我们在 plan/signal 里全程用大写（NI2612）。
       不做转换会直接报"合约不存在"。

    支持：NI2612 / ni2612 / 沪镍2612 / NI（连续合约不接受，必须带月份）
    """
    p = C.parse_code(code_raw)
    if not p.get("ok"):
        return dict(ok=False, msg=p.get("msg", "无法解析合约代码"))
    if p.get("continuous"):
        return dict(ok=False,
                    msg=f"必须指定月份：{p.get('base')}2612 这样。连续合约不能下单，"
                        f"交易所只认具体月份合约。")
    code = p["code"].upper()                    # NI2612
    exch = exch_of(code)
    if not exch:
        return dict(ok=False, msg=f"未知品种，无法判断交易所：{code}")
    return dict(ok=True, exchange=exch, instrument_id=code.lower(),  # ni2612
                code=code, base=p["base"])


# ------------------------------------------------------------ 生成指令
def make_order(code_raw, side, equity=None, style="swing", family="donchian",
               params=None, price=None, atr=None, qty=None, rr=None,
               action="open", reason=""):
    """
    本地算好一整套指令：手数 + 止损 + 目标 + 风险金额

    手数在这里就被风控预算定死，终端不会重算 —— 这是本模块存在的意义。
    """
    tp = to_pythongo(code_raw)
    if not tp["ok"]:
        return dict(ok=False, msg=tp["msg"])

    code = tp["code"]                            # NI2612
    base = tp["base"]                            # NI
    eq = equity or getattr(U, "DEFAULT_EQUITY", None) or E.DEFAULT_EQUITY

    # 价格：必须取到【该合约自己】的真实行情
    # ⚠ 不能回退到品种参考价 —— 实测：不存在的合约（如手滑 NI2699）
    #   会静默用参考价算出一套看似合理的指令，终端就会下到错误合约上。
    px = price
    px_src = "手工指定"
    if not px:
        d = {}
        try:
            d = C.describe(code, refresh=False) or {}
        except Exception as e:
            d = dict(ok=False, msg=f"{type(e).__name__}: {e}")
        if d.get("ok") and d.get("last"):
            px = float(d["last"])
            px_src = f"{code} 真实行情"
        else:
            return dict(ok=False,
                        msg=f"无法验证 {code}：{d.get('msg') or '无行情数据'}。"
                            f"可能是手输错月份、合约未上市或已摘牌。"
                            f"下单前必须确认合约真实存在；"
                            f"若确要强行计算，请用 --price 显式指定价格。")
    if px <= 0:
        return dict(ok=False, msg=f"价格无效：{px}")

    # ATR：优先用具体合约自己的（已按 style 折算）；再叠加流动性放宽
    a = atr
    atr_src = "手工指定"
    if not a:
        try:
            r = C.contract_atr(code, refresh=False, style=style)
            if isinstance(r, dict) and r.get("ok"):
                a = float(r["atr"])
                atr_src = f"{code} 自身 ATR（{r.get('src')}，{r.get('n')} 根）"
        except Exception:
            a = None
    if not a:
        a = px * (U.ALL[base]["atr_pct"])
        atr_src = "品种 ATR 占比 × 现价（回退）"

    # ⚠ 流动性放宽：远月盘口薄，止损必须放宽，否则被滑点扫掉
    liq_mult = 1.0
    liq_ok = False
    try:
        d = C.describe(code, refresh=False)
        if d.get("ok") and d.get("liquidity"):
            liq_mult = float(d["liquidity"].get("mult", 1.0))
            liq_ok = True
            if liq_mult > 1.0:
                a = a * liq_mult
                atr_src += f" ×流动性 {liq_mult:.2f}"
    except Exception:
        pass
    if not liq_ok:
        # 拿不到持仓量时不静默用 1.0 —— 那会让止损偏窄却不自知
        atr_src += " ⚠未取得持仓量，未做流动性放宽（止损可能偏窄）"

    p = E.build_plan(base, style, side, entry=px, atr=a, equity=eq, qty=qty, rr=rr)
    if not p.get("ok"):
        return dict(ok=False, msg=p.get("msg"))

    # 硬上限来自 spec（保证金/限仓），不在 build_plan 顶层
    max_qty = int((p.get("spec") or {}).get("max_qty") or 0)
    vol = int(p["qty"])
    # ⚠ 终端不会重算手数，这里必须自己守住上限
    if max_qty and vol > max_qty:
        return dict(ok=False,
                    msg=f"手数 {vol} 超过硬上限 {max_qty}（保证金/限仓约束），已拦下")

    return dict(ok=True,
                action=action, exchange=tp["exchange"],
                instrument_id=tp["instrument_id"], code=code, base=base,
                side=side, price=round(px, 2), volume=int(p["qty"]),
                stop=round(p["stop"], 2), target=round(p["target"], 2),
                atr=round(a, 2), atr_src=atr_src, liq_mult=round(liq_mult, 2),
                px_src=px_src, risk_yuan=round(p["r_amt"], 2),
                risk_pct=round(p.get("risk_pct", 0), 4),
                max_qty=max_qty,
                equity=eq, style=style,
                family=family, params=params or {},
                reason=reason or f"{family} 信号")


def signal_order(code_raw, style="swing", family="donchian", params=None,
                 equity=None, qty=None, rr=None):
    """
    从本地信号模块取当前信号 → 转成指令。无信号则不开仓。
    """
    tp = to_pythongo(code_raw)
    if not tp["ok"]:
        return dict(ok=False, msg=tp["msg"])
    base = tp["base"]
    sg = S.current_signal(base, family=family, params=params or {}, style=style)
    if not sg.get("ok"):
        return dict(ok=False, msg=sg.get("msg"))
    if not sg.get("fired"):
        return dict(ok=True, fired=False, msg=sg.get("msg", "当前无信号"),
                    code=tp["code"])
    # ⚠ 修复：make_order 的返回里一定带 ok 键（超风险预算时还带 msg 说明原因），
    #   写成 dict(ok=True, fired=True, **o) 会撞键：
    #   TypeError: dict() got multiple values for keyword argument 'ok'
    #   即「信号一旦触发就必然崩溃」，且会把 ok=False 的拦截原因吞掉。
    o = make_order(tp["code"], sg["side"], equity=equity, style=style,
                   family=family, params=params, qty=qty, rr=rr,
                   reason=f"{family} 突破 {sg['date']} @ {sg['px']:,.0f}")
    r = dict(o)
    r["fired"] = True
    return r


def close_order(code_raw, side, volume=None):
    """
    平仓指令。side = 原持仓方向（long 表示要平掉多单）
    平仓方向：原多单 → 卖出；原空单 → 买入
    """
    tp = to_pythongo(code_raw)
    if not tp["ok"]:
        return dict(ok=False, msg=tp["msg"])
    return dict(ok=True, action="close", exchange=tp["exchange"],
                instrument_id=tp["instrument_id"], code=tp["code"],
                base=tp["base"], side=side, volume=int(volume or 0),
                reason="本地发出平仓指令")


# ------------------------------------------------------------ 导出
def _order_key(o):
    """幂等键：同一合约+动作+日期只下一次，防重复报单"""
    day = dt.date.today().isoformat()
    return f"{o['code']}|{o['action']}|{o['side']}|{day}"


def export(orders, path=None, equity=None, note=""):
    """写成 JSON，供 PythonGO 策略读取"""
    orders = [o for o in orders if o.get("ok")]
    for o in orders:
        o.setdefault("order_key", _order_key(o))
        o["shfe_close_first"] = (o["exchange"] == "SHFE")  # 上期所平今优先
    doc = dict(source="期货风控系统（本地计算）", version=VERSION,
               generated_at=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               account_equity=equity or E.DEFAULT_EQUITY,
               note=note, orders=orders)
    path = path or os.path.join(SIGNAL_DIR, "signal.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    return path, doc


# ------------------------------------------------------------ 生成策略脚本
STRATEGY_TPL = '''# -*- coding: utf-8 -*-
"""
由【期货风控系统】自动生成 —— 本地算信号，本脚本只负责执行
生成时间：{now}

⚠ 使用前必读
  1. 先在【模拟账户】或【最小手数】跑通，再放大
  2. 手数/止损/目标已在本地按风险预算算好，本脚本不重算
  3. 每个 order_key 每天只执行一次，重复启动不会重复下单
  4. 接口签名以官方文档为准：
     https://infinitrader.quantdo.com.cn/pythongo_v2/modules/pythongo_base
"""

import json
import os
import time

from pythongo.base import BaseStrategy
from pythongo.utils import params_map


class Params:
    """实例参数（在无限易 PythonGO 窗口的实例参数栏填写）"""
    def __init__(self):
        self.signal_path = r"{signal_path}"
        self.dry_run = {dry_run}      # True = 只打印不下单，强烈建议先跑 True
        self.investor = "{investor}"  # 账号，留空用默认


class Strategy(BaseStrategy):
    def __init__(self):
        super().__init__()
        self.params = params_map(Params())
        self._done = set()          # 已执行的 order_key
        self._orders = []
        self._loaded = False

    # ---------------------------------------------------------- 生命周期
    def on_start(self):
        self.log("策略启动（本地信号执行器）")
        self._load()

    def on_tick(self, tick):
        # 信号文件是盘前/手动生成的，这里只在首次收到行情时执行一次
        if not self._loaded:
            self._load()
            return
        self._execute()

    # ---------------------------------------------------------- 读信号
    def _load(self):
        p = self.params.signal_path
        if not os.path.exists(p):
            self.log("未找到信号文件：%s" % p)
            self._loaded = True
            return
        try:
            with open(p, "r", encoding="utf-8") as f:
                doc = json.load(f)
        except Exception as e:
            self.log("信号文件解析失败：%s" % e)
            self._loaded = True
            return

        self._orders = doc.get("orders", [])
        self._loaded = True
        self.log("载入 %d 条指令（生成于 %s，权益 %s）"
                 % (len(self._orders), doc.get("generated_at"),
                    doc.get("account_equity")))
        for o in self._orders:
            self.log("  %s %s %s %s 手 止损%s 目标%s | %s"
                     % (o.get("action"), o.get("code"), o.get("side"),
                        o.get("volume"), o.get("stop"), o.get("target"),
                        o.get("reason", "")))

    # ---------------------------------------------------------- 执行
    def _execute(self):
        for o in self._orders:
            key = o.get("order_key")
            if not key or key in self._done:
                continue

            exch = o.get("exchange")
            inst = o.get("instrument_id")
            vol = int(o.get("volume", 0))
            if vol <= 0:
                self.log("跳过 %s：手数为 0（风控不允许开仓）" % o.get("code"))
                self._done.add(key)
                continue

            dry = self.params.dry_run
            act = o.get("action")
            try:
                if act == "close":
                    self._close(o, exch, inst, vol, dry)
                else:
                    self._open(o, exch, inst, vol, dry)
            except Exception as e:
                self.log("下单异常 %s：%s" % (o.get("code"), e))
                continue
            self._done.add(key)

    def _open(self, o, exch, inst, vol, dry):
        d = "buy" if o.get("side") == "long" else "sell"
        px = float(o.get("price", 0))
        self.log("%s 开%s %s %d 手 @%s（止损 %s / 目标 %s / 风险 %s 元）"
                 % ("[DRY]" if dry else "[实盘]",
                    "多" if d == "buy" else "空", o.get("code"), vol, px,
                    o.get("stop"), o.get("target"), o.get("risk_yuan")))
        if dry:
            return
        oid = self.send_order(
            exchange=exch, instrument_id=inst, volume=vol, price=px,
            order_direction=d, order_type="GFD",
            investor=self.params.investor, memo=o.get("order_key"))
        self.log("  报单编号 %s" % oid)

    def _close(self, o, exch, inst, vol, dry):
        d = "sell" if o.get("side") == "long" else "buy"
        self.log("%s 平%s %s %d 手"
                 % ("[DRY]" if dry else "[实盘]",
                    "多" if o.get("side") == "long" else "空",
                    o.get("code"), vol))
        if dry:
            return
        oid = self.auto_close_position(
            exchange=exch, instrument_id=inst, volume=vol, price=0,
            order_direction=d, investor=self.params.investor,
            shfe_close_first=bool(o.get("shfe_close_first")),
            market=True, memo=o.get("order_key"))
        self.log("  平仓编号 %s" % oid)

    # ---------------------------------------------------------- 回调
    def on_order(self, order):
        self.log("委托回报：%s" % order)

    def on_trade(self, trade):
        self.log("成交回报：%s" % trade)

    def on_error(self, error):
        self.log("错误：%s" % error)
'''

def gen_strategy(path=None, signal_path=None, dry_run=True, investor=""):
    """生成可放进无限易 PythonGO 的策略脚本"""
    signal_path = signal_path or os.path.join(SIGNAL_DIR, "signal.json")
    src = STRATEGY_TPL.format(
        now=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        signal_path=signal_path,
        dry_run="True" if dry_run else "False",
        investor=investor)
    path = path or os.path.join(SIGNAL_DIR, "LocalSignalExecutor.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(src)
    return path
