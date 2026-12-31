#!/usr/bin/env bash
# ============================================================
#  非价量数据日更（v2.27.0）· 默认关闭
# ------------------------------------------------------------
#  为什么默认关：
#    · 免费版没有多合约历史下载，期限结构序列只能从今天起逐日累积；
#      攒够 200 根之前 fund verify 会拒绝下结论，急着开没意义。
#    · 在线采集要先通过 tq_probe.py 的能力探测（当前账号到底能订什么）。
#      探测要登录，不该每天跑。
#    · 上一版验证结论：OHLCV 上继续调权重没增量。新数据源必须先验后接，
#      没跑通验证就绝不能进评级、也不能混进日更主链当"成功项"。
#
#  开启方式（任选其一）：
#    TQ_FUND=1 bash fund_daily.sh
#    或在 update_daily.sh 里加一行：TQ_FUND=1 bash "$DIR/fund_daily.sh"
#    ⚠ 不要两边同时挂，会重复采集（同一 trade_date 覆盖写，但白跑一次登录）
#
#  可调环境变量：
#    TQ_FUND=1            总开关，不开直接退出
#    FUND_SYMBOLS="NI,CU" 采哪些品种
#    FUND_PROBE_DAYS=7     能力探测重跑间隔（天），默认 7
#    FUND_DRY=1           演练，不落盘
#    FUND_OFFLINE=1       强制走 contracts.json，不联网
# ============================================================
set -u
DIR="$(cd "$(dirname "$0")" 2>/dev/null && pwd)"
cd "$DIR" || exit 1

if [ "${TQ_FUND:-0}" != "1" ]; then
    echo "[fund] 已关闭（TQ_FUND=1 开启）。当前不产生任何数据、不联网、不登录。"
    exit 0
fi

PY=""
for c in python3 python; do
    command -v "$c" >/dev/null 2>&1 && { PY="$c"; break; }
done
[ -z "$PY" ] && { echo "[fund] ✕ 找不到 python"; exit 2; }

mkdir -p "$DIR/data/fund"
CAP="$DIR/data/fund/tq_capabilities.json"
STAMP="$DIR/data/fund/.last_probe"
DAYS="${FUND_PROBE_DAYS:-7}"

need_probe=0
if [ ! -f "$CAP" ]; then
    need_probe=1
elif [ -f "$STAMP" ]; then
    last="$(cat "$STAMP" 2>/dev/null || echo 0)"
    now="$(date +%s)"
    age=$(( (now - last) / 86400 ))
    [ "$age" -ge "$DAYS" ] && need_probe=1
else
    need_probe=1
fi

if [ "$need_probe" = "1" ] && [ "${FUND_OFFLINE:-0}" != "1" ]; then
    echo "[fund] 能力探测（每 ${DAYS} 天一次）..."
    if "$PY" tq_probe.py --save >> "$DIR/data/fund/probe.log" 2>&1; then
        date +%s > "$STAMP"
        echo "[fund] ✓ 探测完成"
    else
        echo "[fund] ⚠ 探测失败（详见 data/fund/probe.log）；"
        echo "        本次自动降级 contracts.json，不写假能力结果"
    fi
fi

ARGS="--do update"
[ -n "${FUND_SYMBOLS:-}" ] && ARGS="$ARGS --symbol $FUND_SYMBOLS"
[ "${FUND_DRY:-0}" = "1" ] && ARGS="$ARGS --dry-run"
[ "${FUND_OFFLINE:-0}" = "1" ] && ARGS="$ARGS --offline"

echo "[fund] ni.py fund $ARGS"
"$PY" ni.py fund $ARGS >> "$DIR/data/fund/update.log" 2>&1
rc=$?
if [ "$rc" = "0" ]; then
    echo "[fund] ✓ 采集完成（data/fund/term/）"
    "$PY" ni.py fund --do status >> "$DIR/data/fund/update.log" 2>&1
else
    echo "[fund] ✕ 采集失败 rc=$rc（详见 data/fund/update.log）"
fi
exit "$rc"
