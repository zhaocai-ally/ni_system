# -*- coding: utf-8 -*-
"""
清空账本、保留行情 —— 可回滚的一键出厂命令（零侵入，不修改 ni.py）

设计边界（很重要）：
  · 只清「交易记录 / 账户状态 / 由它们派生的缓存」；
  · data/history/、instruments.json、ATR/相关性/日历/合约表/行情缓存、
    tq_account.json、外部备份目录配置 archive_config.json 一律不动；
  · 先做 full 档备份，备份失败就一个字节都不改；
  · 所有被改的文件先原样复制进归档，支持 --undo 精确还原；
  · 归档放在项目根目录（不在 data/ 下），避免被下一次 full 备份重新收进去。

用法：
  python reset_ledger.py                              # 演练（默认，完全不写盘）
  python reset_ledger.py --yes --principal 28000     # 正式执行
  python reset_ledger.py --yes --backup-dir "D:\\期货备份"
  python reset_ledger.py --list                      # 列出可回滚归档
  python reset_ledger.py --undo                     # 回滚最近一次
  python ni.py reset-ledger ...                     # 若已把本文件接入 ni.py，亦可
"""
import argparse
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

LINE = "=" * 76
THIN = "-" * 76

# ---------------------------------------------------------------- 清理清单
# ⚠ 这是白名单式的显式清单：只有列进来的才会被动。
#    新增文件默认「不动」，避免哪天多了个新数据文件被误删。
JSON_ARRAYS = [
    "data/trades.json",          # 30 笔交易
    "data/positions.json",       # 当前持仓
]
CSV_FILES = [
    "data/fills.csv",            # 滑点校准样本
    "data/positions.csv",        # 持仓导出副本
    "data/daily.csv",            # 每日行情累积记录
]
CONFIG = "data/config.json"
# 由账本派生 / 含旧账本痕迹，直接删（副本进归档）
DERIVED_DELETE = [
    "data/slip_model.json",      # 由 fills.csv 校准，留着会沿用旧样本
    "data/fills.json",
    "data/paper_trades.json",
    "data/predictions.json",
    "data/forecast_lab.json",
    "data/daemon_state.json",
    "data/daemon_alerts.json",
    "data/ui_prefs.json",        # 显示偏好，可再生
    "data/manifest.json",        # 旧 sha 基线，不清会让 data --verify 误报
]
MOVE_DIRS = [
    "data/snapshots",            # 自动快照（archive.py）
    "data/snapshot",             # brief 导出的账户快照
]
GLOB_MOVE_ALWAYS = [
    "data/trades.json.bak*",     # 手工/补丁留下的旧账本副本
]
GLOB_MOVE_CONTEXT = [
    "data/ai_context_*.md",      # 历史 AI 上下文（含旧权益/旧统计）
]

# ---------------------------------------------------------------- 保留清单
# 这些一律不动，且写进断言：清理清单里不得出现它们的任何路径片段。
KEEP_DIRS = ["data/history", "data/contracts"]
KEEP_FILES = [
    "instruments.json",
    "data/atr_real.json",
    "data/atr_by_tf.json",
    "data/corr_real.json",
    "data/corr_compact.json",
    "data/calendar.json",
    "data/holidays.json",
    "data/contracts.json",
    "data/price_cache.json",
    "data/tech_daily_cache.json",   # 基于行情算的，与账本无关
    "data/tq_account.json",         # 天勤账号，删了要重配
    "data/tq_all_min.progress.json",# 全品种续传进度，删了会重拉
    "data/archive_config.json",     # 外部备份目录设置
    "data/watchlist.json",
    "data/ui_fav.json",
]
FORBIDDEN = ("history", "instruments.json", "tq_account", "archive_config",
             "_meta.json", "atr_real", "corr_real", "price_cache")

RISK_DEFAULT = {
    "consec_loss": 2, "day_loss": 0.03, "week_dd": 0.08,
    "month_dd": 0.1, "violations": 2,
}


def _p(root, rel):
    return root / rel


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def fingerprint(root):
    """行情 + 关键保留文件的指纹，用于前后硬校验。"""
    h = hashlib.sha256()
    hist = _p(root, "data/history")
    files = sorted(x for x in hist.rglob("*") if x.is_file()) if hist.is_dir() else []
    total = 0
    for f in files:
        rel = str(f.relative_to(root))
        size = f.stat().st_size
        total += size
        h.update(rel.encode("utf-8"))
        h.update(str(size).encode())
        h.update(sha256(f).encode())
    keep = {}
    for rel in KEEP_FILES:
        p = _p(root, rel)
        if p.is_file():
            keep[rel] = sha256(p)
    return {"n": len(files), "bytes": total, "hash": h.hexdigest()[:20], "keep": keep}


def collect_targets(root, purge_context=True):
    """返回 [(rel, action)]，action ∈ empty_json/empty_csv/config/delete/move"""
    out = []
    for rel in JSON_ARRAYS:
        if _p(root, rel).is_file():
            out.append((rel, "empty_json"))
    for rel in CSV_FILES:
        if _p(root, rel).is_file():
            out.append((rel, "empty_csv"))
    if _p(root, CONFIG).is_file():
        out.append((CONFIG, "config"))
    for rel in DERIVED_DELETE:
        if _p(root, rel).is_file():
            out.append((rel, "delete"))
    pats = list(GLOB_MOVE_ALWAYS) + (GLOB_MOVE_CONTEXT if purge_context else [])
    for pat in pats:
        for full in sorted(glob.glob(str(root / pat))):
            rel = str(Path(full).relative_to(root))
            out.append((rel, "move"))
    for rel in MOVE_DIRS:
        if _p(root, rel).is_dir():
            out.append((rel, "move_dir"))
    # 安全网：任何误列入的保留项，直接抛错而不是执行
    for rel, _ in out:
        low = rel.lower()
        for bad in FORBIDDEN:
            if bad in low:
                raise RuntimeError(f"清理清单命中保留项，拒绝执行：{rel}（{bad}）")
    return out


def assert_clean_list():
    """源码级断言：清单本身不得含行情/账号/备份配置。"""
    allrels = (JSON_ARRAYS + CSV_FILES + [CONFIG] + DERIVED_DELETE
               + MOVE_DIRS + GLOB_MOVE_ALWAYS + GLOB_MOVE_CONTEXT)
    for rel in allrels:
        for bad in FORBIDDEN:
            if bad in rel.lower() and "history" not in rel:
                raise RuntimeError(f"清单定义出错：{rel}")
    return True


def read_principal(root, override):
    if override is not None:
        if override <= 0:
            raise ValueError("--principal 必须大于 0")
        return float(override), "--principal"
    p = _p(root, CONFIG)
    if p.is_file():
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
            for k in ("initial_capital", "equity_base"):
                if isinstance(c.get(k), (int, float)) and c[k] > 0:
                    return float(c[k]), f"原 config.{k}"
        except Exception:
            pass
    raise ValueError("无法推断初始本金，请显式给 --principal 28000")


def make_backup(root, backup_dir, dry=False):
    """先备份，失败即中止。返回 zip 路径。"""
    cmd = [sys.executable, "ni.py", "backup", "--tier", "full", "--label", "pre-reset"]
    if backup_dir:
        cmd += ["--out", str(backup_dir)]
    if dry:
        print("  演练：将执行  " + " ".join(cmd[1:]))
        print("  演练不联网、不写盘，因此不真的生成备份。")
        return None
    if backup_dir:
        Path(backup_dir).mkdir(parents=True, exist_ok=True)
    print("  ① 先做全量备份（含 history）…")
    try:
        r = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=900)
    except Exception as e:
        raise RuntimeError(f"备份调用异常：{e}")
    if r.returncode != 0:
        raise RuntimeError("备份失败，已中止，未改动任何文件。\n"
                           + (r.stdout or "")[-800:] + (r.stderr or "")[-800:])
    zpath = None
    for ln in (r.stdout or "").splitlines():
        if "位置" in ln:
            cand = ln.split("位置", 1)[1].strip()
            # ⚠ archive_config.json 里可能配了相对路径（如 Linux/Termux 上的
            #   D:/bak 会被当普通目录名），必须按工程根目录解析，
            #   否则明明生成了 zip 却判定「没找到」，白中止一次。
            q = Path(cand)
            if not q.is_absolute():
                q = root / q
            if cand.lower().endswith(".zip") and q.is_file():
                zpath = q
                break
    if zpath is None:
        dirs = [Path(backup_dir)] if backup_dir else [root / "backups"]
        dirs += [root / "D:/bak"]  # 兼容测试/异常相对配置
        cands = [x for d in dirs if d.is_dir() for x in d.glob("*.zip")]
        if cands:
            zpath = max(cands, key=lambda x: x.stat().st_mtime)
    if zpath is None or not zpath.is_file() or zpath.stat().st_size == 0:
        raise RuntimeError("备份命令返回成功但没找到有效 zip，已中止，未改动任何文件。")
    print(f"  ✓ 备份 {zpath.name}  ({zpath.stat().st_size/1024/1024:.2f} MB)")
    return zpath


def archive_copy(root, arc, rel):
    src = _p(root, rel)
    dst = arc / "files" / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        shutil.copy2(src, dst)


def empty_json_file(path):
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return
    try:
        obj = json.loads(raw)
    except Exception:
        path.write_text("[]\n", encoding="utf-8")
        return
    if isinstance(obj, list):
        path.write_text("[]\n", encoding="utf-8")
    elif isinstance(obj, dict):
        keys = [k for k, v in obj.items() if isinstance(v, list)]
        if keys:
            for k in keys:
                obj[k] = []
            path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
    # dict 且无 list 键：结构未知，保持原样（绝不瞎猜）


def empty_csv_file(path, keep_header=True):
    raw = path.read_text(encoding="utf-8").splitlines()
    if not raw:
        return
    head = raw[0] if keep_header else ""
    path.write_text((head + "\n") if head else "", encoding="utf-8")


def reset_config(root, principal, reset_risk=False, today=None):
    p = _p(root, CONFIG)
    c = json.loads(p.read_text(encoding="utf-8"))
    today = today or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c["equity"] = principal
    c["equity_prev"] = principal
    c["equity_base"] = principal
    c["initial_capital"] = principal
    c["initial_capital_date"] = today[:10]
    c["equity_since"] = today
    # 券商权益是外部对账值，全新系统不该带着旧数；绝不改本金去凑对账缺口
    for k in ("broker_equity", "broker_equity_at", "pnl_at_calibration"):
        c.pop(k, None)
    if reset_risk:
        c["circuit"] = dict(RISK_DEFAULT)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return c


def restore_from(root, arc):
    """--undo 与自动回滚共用：把归档里的原件写回。"""
    m = json.loads((arc / "manifest.json").read_text(encoding="utf-8"))
    n = 0
    for item in m["items"]:
        rel = item["rel"]
        src = arc / "files" / rel
        dst = _p(root, rel)
        if not src.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            if dst.is_file():
                dst.unlink()
            elif dst.is_dir():
                shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(src, dst)
        else:
            if dst.is_dir():
                shutil.rmtree(dst, ignore_errors=True)
            shutil.copy2(src, dst)
        n += 1
    # 归档里没有但被我们删掉的文件，本来就不存在，无需补
    return n


def list_archives(root):
    return sorted((x for x in root.glob("ledger_archive_*") if x.is_dir()),
                  key=lambda x: x.name, reverse=True)


def do_reset(root, a):
    assert_clean_list()
    principal, src = read_principal(root, a.principal)
    targets = collect_targets(root, purge_context=not a.keep_context)
    before = fingerprint(root)
    zpath = make_backup(root, a.backup_dir, dry=not a.yes)

    print(THIN)
    print(f"  ② 待处理 {len(targets)} 项   初始本金 {principal:,.2f} 元（来源：{src}）")
    for rel, act in targets:
        print(f"     {act:<11} {rel}")
    print(THIN)
    print(f"  ③ 保持不动：data/history/ {before['n']} 个文件 "
          f"{before['bytes']/1024/1024:.2f} MB、instruments.json、"
          f"tq_account.json、archive_config.json、ATR/相关性/日历/合约表")
    if not a.yes:
        print(THIN)
        print("  [演练] 以上仅为计划，未写盘。确认后加 --yes 执行。")
        print("  ⚠ 演练不含备份；正式执行会先做 full 备份再动手。")
        return 0

    arc = root / f"ledger_archive_{stamp()}"
    (arc / "files").mkdir(parents=True, exist_ok=True)
    items = []
    for rel, act in targets:
        archive_copy(root, arc, rel)
        p = _p(root, rel)
        items.append({"rel": rel, "action": act,
                      "sha_before": sha256(p) if p.is_file() else None})
        if act == "empty_json":
            empty_json_file(p)
        elif act == "empty_csv":
            empty_csv_file(p)
        elif act == "config":
            reset_config(root, principal, reset_risk=a.reset_risk)
        elif act in ("delete", "move"):
            p.unlink(missing_ok=True)
        elif act == "move_dir":
            shutil.rmtree(p, ignore_errors=True)

    m = {
        "created": datetime.now().isoformat(timespec="seconds"),
        "principal": principal,
        "principal_source": src,
        "backup_zip": str(zpath) if zpath else None,
        "before": before,
        "items": items,
        "version": "v2.20.0",
    }
    (arc / "manifest.json").write_text(
        json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 后置硬校验：行情一分不少，账本确实空了
    errors = []
    after = fingerprint(root)
    if after != before:
        errors.append("行情或保留文件指纹发生变化")
    for rel in JSON_ARRAYS:
        p = _p(root, rel)
        if p.is_file():
            try:
                v = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(v, list) and v:
                    errors.append(f"{rel} 仍有 {len(v)} 条")
            except Exception as e:
                errors.append(f"{rel} 不可读：{e}")
    cfg = json.loads(_p(root, CONFIG).read_text(encoding="utf-8"))
    if abs(float(cfg.get("equity", -1)) - principal) > 0.01:
        errors.append("equity 未回到初始本金")
    if "broker_equity" in cfg:
        errors.append("broker_equity 残留")
    if errors:
        print("  ✕ 校验失败，自动回滚：" + "；".join(errors))
        restore_from(root, arc)
        print("  ✓ 已还原到执行前状态，归档保留供排查：" + str(arc))
        return 2

    print(THIN)
    print(f"  ✓ 完成。归档 {arc.name}（{len(items)} 项原件，可 --undo）")
    print(f"  ✓ 行情 {after['n']} 个文件 {after['bytes']/1024/1024:.2f} MB 未动")
    print(f"  ✓ 权益/本金 已重置为 {principal:,.2f} 元，累计盈亏归零")
    print(THIN)
    print("  验证：  python ni.py data")
    print("          python ni.py trades")
    print("          python ni.py status")
    print("  回滚：  python reset_ledger.py --undo")
    print("  完整回滚（含历史）：python ni.py restore --path <上面那个 zip>")
    print(THIN)
    print("  ⚠ backups/ 里的旧 zip 仍含旧账本；要真正出厂，把归档和旧备份")
    print("    拷到项目目录之外（或确认不需要后删除），别让它们跟数据同盘。")
    print(LINE)
    return 0


def do_undo(root, a):
    arcs = list_archives(root)
    if not arcs:
        print("  没有可回滚的归档（ledger_archive_*）")
        return 1
    if a.undo is True or a.undo == "" or a.undo is None:
        arc = arcs[0]
    else:
        arc = root / str(a.undo)
        if not arc.is_dir():
            print(f"  找不到归档：{a.undo}")
            return 1
    m = json.loads((arc / "manifest.json").read_text(encoding="utf-8"))
    n = restore_from(root, arc)
    print(f"  ✓ 已从 {arc.name} 还原 {n} 项（{m['created']}）")
    print(f"    归档保留，未删除；如需再次出厂重新执行 --yes 即可。")
    if m.get("backup_zip"):
        print(f"    当时的全量备份：{m['backup_zip']}")
    return 0


def do_list(root):
    arcs = list_archives(root)
    if not arcs:
        print("  尚无归档。")
        return 0
    print(f"  可回滚归档 {len(arcs)} 份：")
    for arc in arcs:
        try:
            m = json.loads((arc / "manifest.json").read_text(encoding="utf-8"))
            print(f"    {arc.name}  {len(m['items']):>3} 项  "
                  f"本金 {m['principal']:,.0f}  {m['created']}")
        except Exception as e:
            print(f"    {arc.name}  (manifest 不可读：{e})")
    print("  回滚：python reset_ledger.py --undo [目录名]")
    return 0


def main():
    ap = argparse.ArgumentParser(
        description="清空账本、保留行情（可回滚；默认演练）",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--yes", "-y", action="store_true",
                    help="真正执行。不加则只打印计划，完全不写盘")
    ap.add_argument("--principal", type=float, default=None,
                    help="初始本金；缺省读原 config.initial_capital")
    ap.add_argument("--backup-dir", default=None,
                    help="full 备份输出目录（建议项目之外的盘）")
    ap.add_argument("--project", default=None,
                    help="工程根目录，默认本脚本所在目录")
    ap.add_argument("--undo", nargs="?", const=True, default=None,
                    help="回滚最近一次；可带归档目录名")
    ap.add_argument("--list", action="store_true", help="列出可回滚归档")
    ap.add_argument("--keep-context", action="store_true",
                    help="保留 data/ai_context_*.md（默认移入归档）")
    ap.add_argument("--reset-risk", action="store_true",
                    help="连熔断阈值一起回默认值（默认保留你的纪律配置）")
    a = ap.parse_args()

    root = Path(a.project).resolve() if a.project else Path(__file__).resolve().parent
    # ⚠ 不把 ni.py 存在与否当硬门槛：--undo / --list 必须能在主程序缺失时
    #   照常工作（回滚不该依赖被回滚的系统）。只有正式执行需要备份时，
    #   由 make_backup 自己失败并给出明确原因。
    print(LINE)
    print("  清空账本 · 保留行情 · 可回滚")
    print(THIN)
    print(f"  工程  {root}")
    try:
        if a.list:
            return do_list(root)
        if a.undo is not None:
            return do_undo(root, a)
        return do_reset(root, a)
    except Exception as e:
        print(f"  ✕ 已中止：{e}")
        print(LINE)
        return 2


if __name__ == "__main__":
    sys.exit(main())
