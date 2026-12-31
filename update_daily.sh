#!/usr/bin/env bash
# ============================================================
#  期货风控系统 · 每日自动更新（Termux 版）
# ------------------------------------------------------------
#  作用：收盘后自动跑一遍数据更新链路，把日线、分钟线、日历、
#        ATR/相关性/滑点缓存刷新一遍，最后自动备份。
#
#  更新链路（顺序有讲究，见下方「为什么是这个顺序」）：
#    1  日线        全部品种（新浪源，增量）
#    2  分钟线      主力品种 5/15/30/60（天勤优先，失败降级新浪）
#    3  天勤全品种  可选，默认关（TQ_ALL=1，每周/每月跑一次即可）
#    4  缓存重建    清未来数据 → 重算 ATR/相关性/滑点/日历（本地）
#    5  节假日      可选联网补最新（默认关，本地库已够用）
#    6  自动备份    轮转保留最近 N 份
#
#  为什么分钟线改用天勤：
#    · 新浪分钟线硬上限 1023 根（约 4 个月），拉多少遍都不变。
#    · 天勤免费版单次 8000 根（约 8 倍），且增量合并会累积，
#      NI0 的 5 分钟线已累积到 9000+ 根 —— 新浪补不出来。
#    · 一次登录复用会话，不逐品种重连。
#    · 天勤失败（未安装 / 试用结束 / 断网）自动降级新浪，
#      单一源失败不算失败项，只有双源都失败才计入。
#
#  为什么是这个顺序：
#    · 缓存重建内部会先清「未来数据」再算 ATR —— 反过来的话，
#      ATR 是用被污染的 K 线算的（实测偏差 6.3%）。所以更新必须在前。
#    · 备份放最后，保证备份的是当天更新完的数据。
#
#  v2.20.3 日志改成覆盖模式：每次运行 data/update.log 只保留本次，
#  上一份存 update.log.prev；日志尾部固定附「每月全品种」命令。
#  演练模式写 update.dryrun.log，不动主日志。
# ============================================================
#
#  用法：
#    手动跑一次        bash ~/ni_system/每日更新.sh
#    指定目录          bash 每日更新.sh /storage/emulated/0/ni_system
#    只看会跑什么      bash 每日更新.sh --dry-run
#    挂定时任务        bash 每日更新.sh --install-cron 16:00
#    查看最近结果      cat data/update.status
#
#  ⚠ Termux 挂定时任务（crond）：
#    1 安装：pkg install cronie termux-services python
#    2 启用：sv-enable crond          （只需一次）
#    3 启动：sv up crond              （每次重启 Termux 后）
#    4 检查：sv status crond          （显示 run 表示在跑）
#    5 本脚本会自己写 crontab：bash 每日更新.sh --install-cron 16:00
#
#  ⚠ 手机必须满足三点，否则定时任务不会执行：
#    1 开机 + Termux 进程没被杀（系统设置里关掉电池优化 / 加后台白名单）
#    2 联网（新浪接口；天勤步骤还要 tqsdk 未过期）
#    3 存储权限已给：termux-setup-storage（若目录在 /sdcard 下）
#
#  ⚠ 若你用 Syncthing 在手机和电脑之间同步 data/：
#    只在一台设备上挂定时任务，另一台手动跑。两边同时写会出冲突副本。
#
#  可调参数（在命令前加环境变量即可，不用改本文件）：
#    NI_DIR=...          项目目录
#    DO_MIN=0            关掉分钟线
#    MIN_SRC=tq          分钟线数据源：tq（默认）或 sina
#    MIN_SYMBOLS="NI"    分钟线拉哪些代码，逗号分隔
#    MIN_PERIODS="5,15,30,60"
#    TQ_ALL=1            额外跑一次 tq.py update --all（很慢，默认 0）
#    USE_TQ=0            旧开关，等价于 MIN_SRC=sina
#    DO_CACHE=0          关掉缓存重建
#    CAL_NET=1           节假日联网补最新（默认 0）
#    DO_BACKUP=0         关掉自动备份
#    MAX_AGE=6           距上次更新不足 N 小时就跳过联网
# ============================================================

# ---------- 参数解析 ----------
DRY=0
ARG_DIR=""
CRON_TIME=""
for arg in "$@"; do
  case "$arg" in
    --dry-run)      DRY=1 ;;
    --install-cron) CRON_TIME="${2:-16:00}" ; shift 2>/dev/null || true ;;
    --help|-h)      sed -n '2,60p' "$0" ; exit 0 ;;
    -*)             echo "未知参数：$arg（用 --help 看用法）" ; exit 2 ;;
    *)              ARG_DIR="$arg" ;;
  esac
done

# ---------- 环境（cron 下 PATH 极简，必须显式补全）----------
export PATH="/data/data/com.termux/files/usr/bin:/data/data/com.termux/files/usr/bin/applets:$PATH"
export PYTHONIOENCODING=utf-8
export PYTHONUNBUFFERED=1
export HOME="${HOME:-/data/data/com.termux/files/home}"

# ---------- 定位项目目录 ----------
DIR="${NI_DIR:-${ARG_DIR:-}}"
if [ -z "$DIR" ]; then
  for c in "$HOME/ni_system" \
           "$HOME/storage/shared/ni_system" \
           "/storage/emulated/0/ni_system" \
           "/sdcard/ni_system" \
           "$(cd "$(dirname "$0")" 2>/dev/null && pwd)"; do
    if [ -f "$c/ni.py" ]; then DIR="$c"; break; fi
  done
fi
if [ -z "$DIR" ] || [ ! -f "$DIR/ni.py" ]; then
  echo "找不到项目目录（未有 ni.py）。用 NI_DIR=... 或把目录作为参数传入。"
  exit 1
fi
cd "$DIR" || { echo "进不去目录：$DIR"; exit 1; }

# ---------- 可选开关（默认值）----------
DO_DAILY="${DO_DAILY:-1}"
DO_MIN="${DO_MIN:-1}"
MIN_SYMBOLS="${MIN_SYMBOLS:-NI}"
MIN_SRC="${MIN_SRC:-tq}"
MIN_PERIODS="${MIN_PERIODS:-5,15,30,60}"
TQ_ALL="${TQ_ALL:-0}"
USE_TQ="${USE_TQ:-1}"
# 旧开关 USE_TQ=0 等价于 MIN_SRC=sina
[ "$USE_TQ" = "0" ] && MIN_SRC="sina"
DO_CACHE="${DO_CACHE:-1}"
DO_CALENDAR="${DO_CALENDAR:-1}"
DO_CONTRACT="${DO_CONTRACT:-1}"
CONTRACT_SYMBOLS="${CONTRACT_SYMBOLS:-NI,SS}"
DO_STATUS="${DO_STATUS:-1}"
CAL_NET="${CAL_NET:-0}"
DO_BACKUP="${DO_BACKUP:-1}"
MAX_AGE="${MAX_AGE:-6}"
TAIL_LINES="${TAIL_LINES:-25}"
LOG_KEEP="${LOG_KEEP:-3000}"

mkdir -p "$DIR/data"
LOG="$DIR/data/update.log"
# 演练写单独文件，避免把上一次成功的日志覆盖掉
[ "$DRY" = "1" ] && LOG="$DIR/data/update.dryrun.log"
STATUS="$DIR/data/update.status"
LOCK="$DIR/data/.update.lock"
LOCKTS="$LOCK.ts"

# ---------- 日志（覆盖模式，v2.20.3）----------
# 每次运行只保留本次；上一份留在 update.log.prev。
# 把上次成功时间带进新日志，跳过时也不会丢失唯一的成功记录。
log_hint() {
  echo "------------------------------------------------------------"
  echo "  MONTHLY MAINTENANCE (once a month, NOT in the daily chain)"
  echo "      python tq.py update --all --periods 5,15,30,60"
  echo "  Daily update refreshes ONLY the NI main contract; 54 symbols need this."
  echo "  Do NOT add --resume: it skips completed runs and returns 0 new bars."
  echo "  ~11 min; incremental merge, older bars are kept. Then:"
  echo "      python ni.py backup --tier full"
  echo "------------------------------------------------------------"
}

log_begin() {
  local _l _prev=""
  if [ -f "$LOG" ]; then
    cp -f "$LOG" "$LOG.prev" 2>/dev/null
    while IFS= read -r _l; do
      case "$_l" in
        "=== Done"*) _prev="${_l#=== Done}"; _prev="${_prev%% ===}" ;;
      esac
    done < "$LOG"
  fi
  {
    echo "============================================================"
    echo "=== Start $(date '+%Y-%m-%d %H:%M:%S') ==="
    echo "  log mode: OVERWRITE (previous copy: update.log.prev)"
    echo "  prev_ok: ${_prev:-none (no earlier completed run)}"
    echo "============================================================"
  } > "$LOG"
}

# ---------- 安装 crontab ----------
if [ -n "$CRON_TIME" ]; then
  HH="${CRON_TIME%%:*}"; MM="${CRON_TIME##*:}"
  case "$HH" in ''|*[!0-9]*) echo "时间格式错，应为 HH:MM，如 16:00"; exit 2;; esac
  case "$MM" in ''|*[!0-9]*) echo "时间格式错，应为 HH:MM，如 16:00"; exit 2;; esac
  LINE="$MM $HH * * * $DIR/update_daily.sh >/dev/null 2>&1"
  ( crontab -l 2>/dev/null | grep -v -e "update_daily.sh" -e "每日更新.sh"; echo "$LINE" ) | crontab -
  echo "已写入 crontab：每天 $HH:$MM"
  echo "  当前计划："
  crontab -l 2>/dev/null | sed 's/^/    /'
  echo "  确认 crond 在跑：sv status crond   （不是 run 就执行 sv-enable crond && sv up crond）"
  exit 0
fi

# ---------- 日志 ----------
# log_begin 先截断（并备份上一份），后续全部追加，合起来就是「本次一份」。
log_begin
if [ -t 1 ] && [ "$DRY" = "0" ]; then
  exec > >(tee -a "$LOG") 2>&1
else
  exec >>"$LOG" 2>&1
fi

# ---------- 并发锁（防止上一轮没跑完又被 cron 拉起）----------
# ⚠ 锁龄用「写在锁目录里的时间戳」判断，不用文件 mtime ——
#   部分文件系统（含某些 overlay / 共享存储）不保留 mtime，
#   用 find -mmin 会永远判成新锁，异常残留就再也清不掉。
LOCK_TIMEOUT="${LOCK_TIMEOUT:-10800}"   # 3 小时
# v2.20.1：锁里记 owner PID。一次崩溃 / Ctrl+C 会留下目录，旧逻辑
# 只看时间戳，目录删不掉就永远报"拿不到锁"；现在 owner 进程不在了
# 就判定幽灵锁，直接清掉继续跑，退出码也不再假装成功。
if ! mkdir "$LOCK" 2>/dev/null; then
  OWNER_PID="$(cat "$LOCK/owner" 2>/dev/null)"
  OLD_TS="$(cat "$LOCK/ts" 2>/dev/null)"
  [ -z "$OLD_TS" ] && OLD_TS="$(cat "$LOCKTS" 2>/dev/null)"
  NOW_TS="$(date +%s)"
  STALE=0
  if [ -n "$OWNER_PID" ] && ! kill -0 "$OWNER_PID" 2>/dev/null; then
    STALE=1
    echo "[*] 幽灵锁：owner pid $OWNER_PID 已退出，自动清除继续跑"
  elif [ -n "$OLD_TS" ] && [ $(( NOW_TS - OLD_TS )) -gt "$LOCK_TIMEOUT" ]; then
    STALE=1
    AGE=$(( (NOW_TS - OLD_TS) / 60 ))
    echo "[*] 残留锁已 ${AGE} 分钟，超过 3 小时，自动清除继续跑"
  fi
  if [ "$STALE" = "1" ]; then
    rm -rf "$LOCK" 2>/dev/null
    if ! mkdir "$LOCK" 2>/dev/null; then
      echo "--- SKIPPED $(date '+%Y-%m-%d %H:%M:%S'): cannot acquire lock ---"
      log_hint
      exit 3
    fi
  else
    echo "--- SKIPPED $(date '+%Y-%m-%d %H:%M:%S'): lock held by pid ${OWNER_PID:-unknown} ---"
    log_hint
    exit 0
  fi
fi
echo "$$" > "$LOCK/owner" 2>/dev/null
date +%s > "$LOCK/ts" 2>/dev/null
date +%s > "$LOCKTS" 2>/dev/null
cleanup() {
  rm -rf "$LOCK" 2>/dev/null
  rm -f "$LOCKTS" 2>/dev/null
  command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock 2>/dev/null
}
trap cleanup EXIT
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock 2>/dev/null

# ---------- 选 python ----------
PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "✕ 找不到 python。先执行：pkg install python"
  exit 1
fi

# ---------- 联网检查 ----------
net_ok() {
  "$PY" - <<'PYEOF' 2>/dev/null
import urllib.request, sys
try:
    urllib.request.urlopen("https://hq.sinajs.cn", timeout=10)
    sys.exit(0)
except Exception:
    sys.exit(1)
PYEOF
}
NET=1
if ! net_ok; then
  if ! net_ok; then   # 重试一次，移动网络容易瞬时断
    NET=0
  fi
fi

# ---------- 步骤执行器 ----------
STEP_SUMMARY=()
FAILED=()
run_step() {
  local name="$1" tmo="$2"; shift 2
  local t0 rc dt
  t0=$(date +%s)
  echo
  echo "--- $name ---"
  if [ "$DRY" = "1" ]; then
    echo "    [演练] timeout ${tmo}s $*"
    STEP_SUMMARY+=("$name|0s|演练")
    return 0
  fi
  if [ "$NET" = "0" ] && [ "$NONET_SKIP" = "1" ]; then
    echo "    ⏭ 无网络，跳过"
    STEP_SUMMARY+=("$name|-|跳过(无网)")
    return 0
  fi
  if command -v timeout >/dev/null 2>&1; then
    timeout "$tmo" "$@" 2>&1 | tail -n "$TAIL_LINES"
    rc=${PIPESTATUS[0]}
  else
    "$@" 2>&1 | tail -n "$TAIL_LINES"
    rc=${PIPESTATUS[0]}
  fi
  dt=$(( $(date +%s) - t0 ))
  if [ "$rc" = "0" ]; then
    STEP_SUMMARY+=("$name|${dt}s|✓")
  elif [ "$rc" = "124" ]; then
    STEP_SUMMARY+=("$name|${dt}s|✕超时")
    FAILED+=("$name(超时${tmo}s)")
  else
    STEP_SUMMARY+=("$name|${dt}s|✕rc=$rc")
    FAILED+=("$name(rc=$rc)")
  fi
  return 0
}

# ---------- 分钟线：天勤优先，失败降级新浪 ----------
# ⚠ run_step 恒返回 0（失败只记进 FAILED），无法用来判断降级；
#   所以另写一个 _exec_rc 拿真实退出码，再由 run_minute 组装。
_exec_rc() {
  local tmo="$1"; shift
  local t0
  t0=$(date +%s)
  if command -v timeout >/dev/null 2>&1; then
    timeout "$tmo" "$@" 2>&1 | tail -n "$TAIL_LINES"
    _EXEC_RC=${PIPESTATUS[0]}
  else
    "$@" 2>&1 | tail -n "$TAIL_LINES"
    _EXEC_RC=${PIPESTATUS[0]}
  fi
  _EXEC_DT=$(( $(date +%s) - t0 ))
  return "$_EXEC_RC"
}

run_minute() {
  local s="$1"
  if [ "$DRY" = "1" ]; then
    STEP_SUMMARY+=("分钟线 · $s (天勤 $MIN_PERIODS)|0s|演练")
    STEP_SUMMARY+=("分钟线 · $s (新浪 降级)|0s|演练")
    return 0
  fi
  if [ "$NET" = "0" ] && [ "$NONET_SKIP" = "1" ]; then
    echo "    ⏭ 分钟线 · $s：无网络，跳过"
    STEP_SUMMARY+=("分钟线 · $s|-|跳过(无网)")
    return 0
  fi
  if [ "$MIN_SRC" = "sina" ]; then
    run_step "分钟线 · $s (新浪 $MIN_PERIODS)" 900 \
      "$PY" ni.py history --do update --symbol "$s" --min --max-age "$MAX_AGE"
    return 0
  fi

  echo
  echo "--- 分钟线 · $s (天勤 $MIN_PERIODS) ---"
  _exec_rc 1500 "$PY" tq.py update --symbol "$s" --main --periods "$MIN_PERIODS"
  if [ "$_EXEC_RC" = "0" ]; then
    STEP_SUMMARY+=("分钟线 · $s (天勤 $MIN_PERIODS)|${_EXEC_DT}s|✓")
    return 0
  fi
  echo "    ⚠ 天勤失败（rc=$_EXEC_RC），降级新浪"
  echo "--- 分钟线 · $s (新浪 降级) ---"
  _exec_rc 900 "$PY" ni.py history --do update --symbol "$s" --min --max-age "$MAX_AGE"
  if [ "$_EXEC_RC" = "0" ]; then
    STEP_SUMMARY+=("分钟线 · $s (新浪 降级)|${_EXEC_DT}s|✓")
    return 0
  fi
  STEP_SUMMARY+=("分钟线 · $s|${_EXEC_DT}s|✕rc=$_EXEC_RC")
  FAILED+=("分钟线 · $s(天勤和新浪均失败)")
  return 0
}

# ============================================================
START=$(date +%s)
echo "════════════════════════════════════════════════════════"
echo "  每日更新开始  $(date '+%Y-%m-%d %H:%M:%S %Z')"
echo "  目录 $DIR"
echo "  解释器 $($PY -V 2>&1)   网络 $([ "$NET" = 1 ] && echo '正常' || echo '不可用')"
[ "$DRY" = "1" ] && echo "  ⚠ 演练模式：只打印命令，不实际执行"
echo "════════════════════════════════════════════════════════"

# 1 日线（全部品种）
NONET_SKIP=1
if [ "$DO_DAILY" = "1" ]; then
  run_step "日线 · 全部品种" 1200 \
    "$PY" ni.py history --do update --max-age "$MAX_AGE"
fi

# 2 分钟线（天勤优先，失败自动降级新浪）
#    ⚠ 为什么改用天勤：新浪分钟线硬上限 1023 根（约 4 个月），
#       天勤免费版单次 8000 根（约 8 倍），且增量合并会累积，
#       NI0 的 5 分钟线已累积到 9000+ 根 —— 新浪补不出来。
#    ⚠ --main 必须有：不带会拉成 NI2612（上市以来仅 205 根），
#       带了才落在 NI0 —— 项目各处读取的就是这个键。
#    ⚠ 单一源失败不算失败项，只有「天勤和新浪都失败」才计入。
if [ "$DO_MIN" = "1" ]; then
  IFS=',' read -ra SYMS <<< "$MIN_SYMBOLS"
  for s in "${SYMS[@]}"; do
    s="$(echo "$s" | tr -d ' ')"
    [ -z "$s" ] && continue
    run_minute "$s"
  done
fi

# 2.5 合约表（主力合约与到期日）
#     ⚠ 这一步之前一直没做：contracts.json 会长期停在旧日期，
#        主力切换/到期提醒因此不准。每品种一次联网探测。
if [ "$DO_CONTRACT" = "1" ]; then
  IFS=',' read -ra CSYM <<< "$CONTRACT_SYMBOLS"
  for s in "${CSYM[@]}"; do
    s="$(echo "$s" | tr -d ' ')"
    [ -z "$s" ] && continue
    run_step "合约表 · $s" 300 \
      "$PY" ni.py contract --symbol "$s" --refresh
  done
fi

# 3 天勤全品种（可选，很慢：54 品种 × 4 周期约 10 分钟）
#    ⚠ 分钟线覆盖约 4 个月，每周或每月跑一次即可，不必每天。
if [ "$TQ_ALL" = "1" ]; then
  run_step "天勤全品种 ($MIN_PERIODS)" 3000 \
    "$PY" tq.py update --all --periods "$MIN_PERIODS"
else
  echo
  echo "--- 天勤全品种 ---"
  echo "    ⏭ 已关闭（TQ_ALL=1 可打开；每周/每月跑一次即可）"
  STEP_SUMMARY+=("天勤全品种|-|关")
fi

# 4 缓存重建（本地，不联网）：先清未来数据，再重算 ATR/相关性/滑点/日历
NONET_SKIP=0
if [ "$DO_CACHE" = "1" ]; then
  run_step "缓存重建 · 清未来数据并重算 ATR/相关性/滑点" 900 \
    "$PY" ni.py cache --do refresh --days 120
fi

# 5 节假日（本地库够用；CAL_NET=1 时才联网补官方最新安排）
if [ "$DO_CALENDAR" = "1" ]; then
  if [ "$CAL_NET" = "1" ]; then
    run_step "风险日历 · 联网补节假日" 300 \
      "$PY" ni.py calendar --do refresh --days 120 --net
  else
    run_step "风险日历 · 本地重建" 300 \
      "$PY" ni.py calendar --do refresh --days 120
  fi
fi

# 5.5 新鲜度体检（跑完立刻看清还有什么陈旧）
if [ "$DO_STATUS" = "1" ]; then
  run_step "新鲜度体检" 300 "$PY" ni.py cache --do status
fi

# 6 自动备份
NONET_SKIP=0
if [ "$DO_BACKUP" = "1" ]; then
  run_step "自动备份" 600 "$PY" ni.py autobackup
fi

# ============================================================
TOTAL=$(( $(date +%s) - START ))
echo
echo "════════════════════════════════════════════════════════"
echo "  本次汇总  $(date '+%Y-%m-%d %H:%M:%S')"
echo "────────────────────────────────────────────────────────"
printf "  %s\n" "步骤 · 耗时 · 结果"
# ⚠ 不用 %-Ns 对齐：中文字符显示宽度是 2，printf 按 1 计，列会错位
for row in "${STEP_SUMMARY[@]}"; do
  IFS='|' read -r n d r <<< "$row"
  case "$r" in
    ✓)      printf "  ✓ %s   %s\n" "$n" "$d" ;;
    ✕*)     printf "  ✕ %s   %s  %s\n" "$n" "$d" "$r" ;;
    演练)   printf "  ○ %s   （演练）\n" "$n" ;;
    *)      printf "  · %s   %s\n" "$n" "$r" ;;
  esac
done
echo "────────────────────────────────────────────────────────"
echo "  总耗时 ${TOTAL}s"
if [ ${#FAILED[@]} -eq 0 ]; then
  RESULT="OK"
  echo "  结果 ✓ 全部成功"
else
  RESULT="FAIL"
  echo "  结果 ✕ ${#FAILED[@]} 项失败："
  for f in "${FAILED[@]}"; do echo "     - $f"; done
  echo "  常见原因：网络不通 / 接口限流 / tqsdk 过期 / 磁盘满"
fi
echo "════════════════════════════════════════════════════════"
echo "=== Done $(date '+%Y-%m-%d %H:%M:%S')  failed=${#FAILED[@]} ==="
log_hint

# ---------- 写状态文件（供其他命令或界面读取）----------
if [ "$DRY" = "0" ]; then
  {
    echo "LAST_RUN=$(date '+%Y-%m-%d %H:%M:%S')"
    echo "RESULT=$RESULT"
    echo "FAILED=${FAILED[*]}"
    echo "DIR=$DIR"
  } > "$STATUS"
  # 失败时发手机通知（需 pkg install termux-api）
  if [ "$RESULT" = "FAIL" ] && command -v termux-notification >/dev/null 2>&1; then
    termux-notification --title "每日更新有失败项" \
      --content "${FAILED[*]}" --id dailyupdate 2>/dev/null
  fi
  # 日志轮转
  [ -f "$LOG" ] && tail -n "$LOG_KEEP" "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi

exit 0
