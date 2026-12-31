# -*- coding: utf-8 -*-
"""
数据归档与换机迁移

设计出发点：不是所有数据都同等重要。
本机 18MB 历史行情（140 个 CSV）可以重新下载，但你手工记录的交易、
滑点校准样本一旦丢失就再也找不回来。所以备份分档，而不是无脑全拷。

  关键 critical   丢失不可恢复：trades / positions / fills / slip_model / config
  贵重 costly     可重算但耗时：corr_real（2346 对）、atr_real、atr_by_tf
  可重建 rebuild  history/*.csv（18MB，140 个文件）—— 但⚠ 不是全部可再生：
                    日线   可从 EDB 免鉴权无限补回（无历史区间限制）
                    分钟线 tqsdk trial 到期后不可再生；EDB 只给近一年且
                           时间戳相位与既有库差 1 分钟，无法直接替换
                  → 所以 auto 档位会定期做一次全量，别让分钟线裸奔
  静态 static     几乎不变：instruments / calendar / contracts

manifest.json 记录每个文件的 sha256，用于换机后校验数据是否完整、有无损坏。
"""
import os
import json
import shutil
import hashlib
import zipfile
from datetime import datetime

import engine as _E  # 统一时间基准（北京时间），见下方 _now()

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT, "data")
BACKUP_DIR = os.path.join(ROOT, "backups")
SNAPSHOT_DIR = os.path.join(DATA_DIR, "snapshots")
MANIFEST = os.path.join(DATA_DIR, "manifest.json")

# 备份目录配置（可用 config --backup-dir 改到本机其他硬盘路径）
CFG_EXTRA = os.path.join(DATA_DIR, "archive_config.json")

# ---------------------------------------------------------------- 文件清单定义
# (相对路径, 分档, 是否关键, 说明)
FILES = [
    ("data/trades.json",     "essential", True,  "交易记录（手工录入，不可恢复）"),
    ("data/positions.json",  "essential", True,  "当前持仓（手工录入，不可恢复）"),
    ("data/fills.csv",       "essential", True,  "成交明细（滑点校准样本，不可恢复）"),
    ("data/slip_model.json", "essential", True,  "滑点模型（由成交样本校准）"),
    ("data/config.json",     "essential", True,  "账户权益/费率/熔断阈值"),
    ("data/positions.csv",   "essential", True,  "持仓导出副本"),
    ("data/daily.csv",       "essential", True,  "每日行情累积记录"),
    ("data/corr_real.json",  "essential", False, "2346 对真实相关性（重算耗时长）"),
    ("data/corr_compact.json", "essential", False, "相关性精简版（Android 端用）"),
    ("data/atr_real.json",   "essential", False, "真实 ATR（日线）"),
    ("data/atr_by_tf.json",  "essential", False, "真实 ATR（分周期，含60分钟）"),
    ("data/calendar.json",   "essential", False, "休市日历"),
    ("data/contracts.json",  "essential", False, "主力合约与到期日"),
    ("data/price_cache.json", "essential", False, "行情缓存（降级时使用）"),
    ("instruments.json",     "essential", False, "69 品种规格（含实测 ATR 与参考价；根目录文件，两档都带）"),
]


def _now():
    """
    统一用北京时间，不用裸 datetime.now()。
    ⚠ 为什么：datetime.now() 跟随【系统时区】。Arch/服务器默认 UTC，
      北京时间 00:00–08:00 会被算成前一天 —— 夜盘时段尤其明显，
      备份时间戳会与交易记录（北京时间）对不上。
    """
    try:
        return _E.now().replace(tzinfo=None)
    except Exception:
        from datetime import datetime as _dt
        return _dt.now()


def _full_path(rel):
    return os.path.join(ROOT, rel)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def history_files():
    """
    历史行情文件（可重建，18MB）+ 增量元数据

    ⚠ 为什么要把 _meta.json 一起带走（原来只收 *.csv）：
      它记录每个品种的 baseline_at / last / mode，增量更新靠它判断
      "从哪天开始补"。一旦丢失：
        · 保守实现会退化成全量重拉 —— 分钟线要耗 tqsdk trial 额度，
          而 trial 到期后这些分钟线不可再生，等于白烧额度；
        · 激进实现会误判 baseline，直接漏拉一段区间。
      两种后果都比多带一个几 KB 的文件严重得多。
    """
    hd = os.path.join(DATA_DIR, "history")
    out = []
    if os.path.isdir(hd):
        for f in sorted(os.listdir(hd)):
            if f.endswith(".csv"):
                out.append(os.path.join("data", "history", f))
        # 非 CSV 的关键配套文件（增量元数据）
        for extra in ("_meta.json",):
            if os.path.exists(os.path.join(hd, extra)):
                out.append(os.path.join("data", "history", extra))
    return out


def extra_backup_dir():
    """用户配置的外部备份目录（本机其他硬盘路径）"""
    if os.path.exists(CFG_EXTRA):
        try:
            return json.load(open(CFG_EXTRA, encoding="utf-8")).get("backup_dir")
        except Exception:
            return None
    return None


def set_backup_dir(path):
    os.makedirs(DATA_DIR, exist_ok=True)
    cfg = {}
    if os.path.exists(CFG_EXTRA):
        try:
            cfg = json.load(open(CFG_EXTRA, encoding="utf-8"))
        except Exception:
            cfg = {}
    cfg["backup_dir"] = path
    json.dump(cfg, open(CFG_EXTRA, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    return cfg


# ---------------------------------------------------------------- 清单
def build_manifest(tier="essential", include_history=False):
    """扫描实际存在的文件，生成清单（含 sha256）"""
    items = []
    targets = list(FILES)
    if include_history:
        for p in history_files():
            d = ("增量元数据（baseline/last，丢失会导致重拉或漏拉）"
                 if p.endswith("_meta.json")
                 else "历史行情（日线可再生／分钟线不可再生）")
            targets.append((p, "full", False, d))
    for rel, ft, critical, desc in targets:
        p = _full_path(rel)
        if not os.path.exists(p):
            continue
        st = os.stat(p)
        items.append(dict(path=rel, tier=ft, critical=critical, desc=desc,
                          size=st.st_size, mtime=datetime.fromtimestamp(
                              st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                          sha256=sha256(p)))
    return dict(created=_now().strftime("%Y-%m-%d %H:%M:%S"),
                tier=tier, include_history=include_history,
                root_note="路径相对于项目根目录；restore 时按此还原",
                files=items,
                total_size=sum(i["size"] for i in items),
                critical_count=sum(1 for i in items if i["critical"]),
                history_count=sum(1 for i in items if i.get("tier") == "full"),
                history_size=sum(i["size"] for i in items
                                 if i.get("tier") == "full"),
                root_count=sum(1 for i in items
                               if "/" not in i["path"].replace("\\", "/")),
                root_files=[i["path"] for i in items
                            if "/" not in i["path"].replace("\\", "/")])


def save_manifest(m):
    os.makedirs(DATA_DIR, exist_ok=True)
    json.dump(m, open(MANIFEST, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    return MANIFEST


def load_manifest():
    if not os.path.exists(MANIFEST):
        return None
    try:
        return json.load(open(MANIFEST, encoding="utf-8"))
    except Exception:
        return None


# ---------------------------------------------------------------- 备份
# 备份轮转：自动备份会持续产生文件，不轮转会无限累积。
# 默认保留：每日档 30 份、全量档 6 份。
# 全量按周做（见 FULL_EVERY_DAYS），6 份 ≈ 覆盖 6 周，约 110MB。
ROTATE_KEEP = {"essential": 30, "full": 6}

# 自动备份做全量的周期（天）。分钟线不可再生，太稀疏风险大。
FULL_EVERY_DAYS = 7


def last_backup_time(tier, out_dir=None):
    """
    最近一份该档位备份的时间（datetime）；没有则返回 None。

    auto 档位靠它判断"上次全量是多久前"。
    ⚠ 只看 mtime，不看文件名时间戳——改名、拷贝都会改 mtime，
      但自动备份生成的文件两者一致，够用且不受时区格式影响。
    """
    d = out_dir or extra_backup_dir() or BACKUP_DIR
    if not os.path.isdir(d):
        return None
    pat = f"期货风控备份-{tier}"
    zs = [os.path.join(d, f) for f in os.listdir(d)
          if f.startswith(pat) and f.endswith(".zip")]
    if not zs:
        return None
    return datetime.fromtimestamp(max(os.path.getmtime(z) for z in zs))


def days_since_full(out_dir=None):
    """距最近一次全量备份的天数；从未全量过返回 None"""
    t = last_backup_time("full", out_dir)
    if t is None:
        return None
    return (datetime.now() - t).days


def rotate(tier, out_dir=None, keep=None):
    """删除同档位的旧备份，只保留最近 keep 份"""
    d = out_dir or extra_backup_dir() or BACKUP_DIR
    if not os.path.isdir(d):
        return 0
    pat = f"期货风控备份-{tier}"
    zs = sorted(
        [os.path.join(d, f) for f in os.listdir(d)
         if f.startswith(pat) and f.endswith(".zip")],
        key=os.path.getmtime)
    keep = keep or ROTATE_KEEP.get(tier, 10)
    n = 0
    for old in zs[:-keep]:
        try:
            os.remove(old); n += 1
        except OSError:
            pass
    return n


def create_backup(out_dir=None, tier="essential", include_history=False,
                  label=None, do_rotate=True):
    """
    打包成一个 zip。返回 dict(path, manifest, missing, rotated)
    ⚠ 定时自动备份会持续产生文件，所以默认开启轮转：
      essential 留 30 份，full 留 4 份（含 18MB 历史，不宜多留）
    """
    m = build_manifest(tier, include_history)
    if not m["files"]:
        return dict(ok=False, msg="没有任何数据文件可备份")
    target_dir = out_dir or extra_backup_dir() or BACKUP_DIR
    os.makedirs(target_dir, exist_ok=True)
    stamp = _now().strftime("%Y%m%d-%H%M%S")
    name = f"期货风控备份-{tier}{'-全量' if include_history else ''}-{stamp}.zip"
    if label:
        name = f"期货风控备份-{label}-{stamp}.zip"
    path = os.path.join(target_dir, name)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for it in m["files"]:
            z.write(_full_path(it["path"]), it["path"])
        z.writestr("manifest.json", json.dumps(m, ensure_ascii=False, indent=1))
        z.writestr("README.txt", _readme(m))
    save_manifest(m)
    rotated = rotate(tier, target_dir) if do_rotate else 0
    return dict(ok=True, path=path, manifest=m, size=os.path.getsize(path),
                rotated=rotated,
                keep=ROTATE_KEEP.get(tier, 10))


def _readme(m):
    lines = [
        "期货风控系统 · 数据备份",
        "=" * 50,
        f"创建时间  {m['created']}",
        f"文件数    {len(m['files'])}",
        f"原始大小  {m['total_size']/1024/1024:.2f} MB",
        f"关键文件  {m['critical_count']} 个（丢失不可恢复）",
        "",
        "还原方法：",
        "    python3 ni.py restore --path <本文件>",
        "",
        "分档说明：",
        "  essential  交易记录/持仓/成交/滑点/配置 + 重算耗时的相关性ATR",
        "  full       再加历史行情 18MB",
        "",
        "随包带走的其他文件：",
        f"  根目录 {m.get('root_count', 0)} 个"
        + ("" if not m.get("root_files")
           else "：" + "、".join(m.get("root_files", []))),
        "  （instruments.json 是品种规格与参考价，不在 data/ 下，两档都带）",
        "",
        "⚠ 历史行情里日线可再生（EDB 无限补），但分钟线在 tqsdk trial",
        "  到期后拉不回来 —— 别只留 essential 档。",
        "",
        "⚠ 换机后务必先跑 restore --verify-only 校验 sha256，确认无损坏再还原。",
    ]
    return "\n".join(lines)


def list_backups(dirs=None):
    ds = dirs or [d for d in [extra_backup_dir(), BACKUP_DIR] if d]
    out = []
    seen = set()
    for d in ds:
        if not d or not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d), reverse=True):
            if not f.endswith(".zip"):
                continue
            p = os.path.join(d, f)
            if p in seen:
                continue
            seen.add(p)
            st = os.stat(p)
            out.append(dict(name=f, path=p, size=st.st_size,
                            mtime=datetime.fromtimestamp(st.st_mtime)
                            .strftime("%Y-%m-%d %H:%M:%S")))
    return out


# ---------------------------------------------------------------- 校验与还原
def verify_zip(path):
    """校验备份包内文件的 sha256 是否与清单一致"""
    if not os.path.exists(path):
        return dict(ok=False, msg="文件不存在")
    try:
        z = zipfile.ZipFile(path)
    except Exception as e:
        return dict(ok=False, msg=f"不是有效的 zip：{e}")
    if "manifest.json" not in z.namelist():
        return dict(ok=False, msg="缺少 manifest.json，无法校验")
    m = json.loads(z.read("manifest.json").decode("utf-8"))
    bad, missing, ok_n = [], [], 0
    for it in m["files"]:
        if it["path"] not in z.namelist():
            missing.append(it["path"])
            continue
        data = z.read(it["path"])
        if hashlib.sha256(data).hexdigest() != it["sha256"]:
            bad.append(it["path"])
        else:
            ok_n += 1
    return dict(ok=len(bad) == 0 and len(missing) == 0, manifest=m,
                verified=ok_n, corrupted=bad, missing=missing,
                total=len(m["files"]))


def restore(path, force=False, dry_run=False, backup_current=True):
    """
    从备份包还原。默认先把当前数据挪到 .bak-时间戳，避免覆盖后无法回退。
    """
    v = verify_zip(path)
    if not v["ok"] and not force:
        return dict(ok=False, msg=f"校验未通过：{v.get('msg') or ''} "
                                  f"损坏 {len(v.get('corrupted', []))} 个，"
                                  f"缺失 {len(v.get('missing', []))} 个。"
                                  f"（加 --force 可强行还原）")
    m = v["manifest"]
    actions = []
    if not dry_run and backup_current:
        # 先把当前关键文件挪走
        stamp = _now().strftime("%Y%m%d-%H%M%S")
        for it in m["files"]:
            src = _full_path(it["path"])
            if os.path.exists(src):
                dst = src + f".bak-{stamp}"
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.move(src, dst)
                actions.append(("backup", it["path"], dst))
    z = zipfile.ZipFile(path)
    for it in m["files"]:
        rel = it["path"]
        dst = _full_path(rel)
        if dry_run:
            actions.append(("would-write", rel,
                            f"{it['size']/1024:.1f}KB"))
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(z.read(rel))
        actions.append(("write", rel, f"{it['size']/1024:.1f}KB"))
    return dict(ok=True, manifest=m, actions=actions,
                verified=v.get("verified", 0))


def verify_current():
    """校验当前 data 目录与本地清单是否一致（检查有无损坏/被误改）"""
    m = load_manifest()
    if not m:
        return dict(ok=False, msg="尚无清单，请先跑 backup 生成")
    changed, missing, ok_n = [], [], 0
    for it in m["files"]:
        p = _full_path(it["path"])
        if not os.path.exists(p):
            missing.append(it["path"])
            continue
        try:
            if sha256(p) != it["sha256"]:
                changed.append(it["path"])
            else:
                ok_n += 1
        except Exception:
            changed.append(it["path"])
    return dict(ok=not changed and not missing, manifest=m,
                verified=ok_n, changed=changed, missing=missing,
                total=len(m["files"]))


# ---------------------------------------------------------------- 快照（防误删）
def snapshot(keep=10):
    """
    对关键小文件做一次快照。
    ⚠ 备份是"定期搬走"，快照是"写坏之前留后路" ——
      误删持仓、log 记错一笔，都能从最近的快照找回来。
    """
    if not os.path.exists(DATA_DIR):
        return None
    stamp = _now().strftime("%Y%m%d-%H%M%S")
    d = os.path.join(SNAPSHOT_DIR, stamp)
    os.makedirs(d, exist_ok=True)
    n = 0
    for rel, ft, critical, desc in FILES:
        if not critical:
            continue
        p = _full_path(rel)
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(d, os.path.basename(rel)))
            n += 1
    # 轮转：只保留最近 keep 个
    if os.path.isdir(SNAPSHOT_DIR):
        subs = sorted(os.listdir(SNAPSHOT_DIR))
        for old in subs[:-keep]:
            shutil.rmtree(os.path.join(SNAPSHOT_DIR, old), ignore_errors=True)
    return dict(dir=d, n=n, kept=min(keep, len(os.listdir(SNAPSHOT_DIR))
                                     if os.path.isdir(SNAPSHOT_DIR) else 1))


def list_snapshots():
    if not os.path.isdir(SNAPSHOT_DIR):
        return []
    out = []
    for s in sorted(os.listdir(SNAPSHOT_DIR), reverse=True):
        p = os.path.join(SNAPSHOT_DIR, s)
        if os.path.isdir(p):
            out.append(dict(name=s, path=p,
                            files=sorted(os.listdir(p))))
    return out


def restore_snapshot(name, target=None):
    """从某个快照还原指定文件（默认全部关键文件）"""
    p = os.path.join(SNAPSHOT_DIR, name)
    if not os.path.isdir(p):
        return dict(ok=False, msg=f"快照不存在 {name}")
    done = []
    for f in os.listdir(p):
        if target and f != os.path.basename(target):
            continue
        dst = None
        for rel, _, critical, _ in FILES:
            if critical and os.path.basename(rel) == f:
                dst = _full_path(rel)
                break
        if not dst:
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(p, f), dst)
        done.append(f)
    return dict(ok=True, restored=done)


def inventory():
    """列出全部状态文件：大小、分档、是否关键、是否存在"""
    rows = []
    for rel, ft, critical, desc in FILES:
        p = _full_path(rel)
        if os.path.exists(p):
            st = os.stat(p)
            rows.append(dict(path=rel, tier=ft, critical=critical, desc=desc,
                             size=st.st_size,
                             mtime=datetime.fromtimestamp(st.st_mtime)
                             .strftime("%m-%d %H:%M"),
                             exists=True))
        else:
            rows.append(dict(path=rel, tier=ft, critical=critical, desc=desc,
                             size=0, mtime="", exists=False))
    hf = history_files()
    hsize = 0
    for rel in hf:
        try:
            hsize += os.stat(_full_path(rel)).st_size
        except OSError:
            pass
    # history/ 下既不是 CSV 也不是已知配套文件的 —— 备份不会带走，如实列出
    hd = os.path.join(DATA_DIR, "history")
    unbacked = []
    if os.path.isdir(hd):
        known = set(os.path.basename(p) for p in hf)
        unbacked = [f for f in sorted(os.listdir(hd)) if f not in known]
    return dict(rows=rows, history_count=len(hf), history_size=hsize,
                history_unbacked=unbacked,
                snapshot_count=len(list_snapshots()))


# ================================================================ 与 Android 端互通
ANDROID_FORMAT = "期货风控助手-数据导出"


def export_android(out=None):
    """
    把本机数据导出成 Android 端可导入的 JSON。
    ⚠ 两端表结构字段名一致，但 Android 的 Fill 用 date/time 两个字段，
      Python 端 fills.csv 只有一笔里的日期时间，这里做拆分。
    """
    def rd(p, default):
        try:
            return json.load(open(_full_path(p), encoding="utf-8"))
        except Exception:
            return default
    trades = rd("data/trades.json", [])
    positions = rd("data/positions.json", [])
    fills = []
    fp = _full_path("data/fills.csv")
    if os.path.exists(fp):
        import csv as _csv
        with open(fp, encoding="utf-8-sig") as f:
            for r in _csv.DictReader(f):
                dt = (r.get("date") or r.get("time") or "").strip()
                d, _, t = dt.partition(" ")
                fills.append(dict(date=d, time=t,
                                  symbol=(r.get("symbol") or "").upper(),
                                  side=(r.get("side") or "buy").lower(),
                                  qty=int(float(r.get("qty") or 1)),
                                  orderType=(r.get("order_type") or r.get("orderType")
                                             or "market").lower(),
                                  planPrice=float(r.get("plan_price")
                                                  or r.get("planPrice") or 0),
                                  fillPrice=float(r.get("fill_price")
                                                  or r.get("fillPrice") or 0),
                                  atr=float(r.get("atr") or 0),
                                  session=r.get("session") or "",
                                  note=r.get("note") or ""))
    cfg = rd("data/config.json", {})
    root = dict(format=ANDROID_FORMAT, version=1,
                exportedAt=_now().strftime("%Y-%m-%d %H:%M:%S"),
                device="Python端导出",
                trades=trades, positions=positions, fills=fills,
                alertConfig=dict(enabled=True, nearStopAtr=0.30,
                                 equityLossPct=0.03, gapPct=0.01,
                                 expiryDays=3, remindMoveStop=True,
                                 intervalMinutes=15))
    _ = cfg
    path = out or os.path.join(DATA_DIR, f"android导出-{_now().strftime('%Y%m%d-%H%M%S')}.json")
    json.dump(root, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return dict(ok=True, path=path, trades=len(trades),
                positions=len(positions), fills=len(fills))


def import_android(path, replace=False):
    """
    导入 Android 端导出的 JSON。默认追加（不覆盖），与 App 端策略一致 ——
    换机时用户最容易在这里误操作，默认宁可重复也不删数据。
    """
    root = json.load(open(path, encoding="utf-8"))
    if ANDROID_FORMAT not in root.get("format", ""):
        return dict(ok=False, msg="不是本系统的导出文件（format 字段不匹配）")
    os.makedirs(DATA_DIR, exist_ok=True)
    # 交易
    tp = _full_path("data/trades.json")
    cur = []
    if os.path.exists(tp) and not replace:
        try:
            cur = json.load(open(tp, encoding="utf-8"))
        except Exception:
            cur = []
    for t in root.get("trades", []):
        cur.append(dict(time=t.get("time", ""), symbol=t.get("symbol", ""),
                        style=t.get("style", "swing"), side=t.get("side", "long"),
                        entry=t.get("entry", 0), exit=t.get("exit", 0),
                        qty=t.get("qty", 0), pnl=t.get("pnl", 0),
                        violation=bool(t.get("violation", False)),
                        note=t.get("note", "")))
    json.dump(cur, open(tp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    # 持仓
    pp = _full_path("data/positions.json")
    curp = []
    if os.path.exists(pp) and not replace:
        try:
            curp = json.load(open(pp, encoding="utf-8"))
        except Exception:
            curp = []
    base_id = max([x.get("id", 0) for x in curp], default=0)
    for i, p in enumerate(root.get("positions", []), 1):
        curp.append(dict(id=base_id + i, opened=p.get("opened", ""),
                         symbol=p.get("symbol", ""), style=p.get("style", "swing"),
                         side=p.get("side", "long"), entry=p.get("entry", 0),
                         qty=p.get("qty", 0), stop=p.get("stop", 0),
                         target=p.get("target", 0), atr=p.get("atr", 0),
                         note=p.get("note", ""), deadline=p.get("deadline", "")))
    json.dump(curp, open(pp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    # 成交（追加到 fills.csv）
    nf = 0
    fl = root.get("fills", [])
    if fl:
        import csv as _csv
        fp = _full_path("data/fills.csv")
        exists = os.path.exists(fp)
        with open(fp, "a", encoding="utf-8", newline="") as f:
            w = _csv.DictWriter(f, fieldnames=["date", "time", "symbol", "side",
                                               "qty", "order_type", "plan_price",
                                               "fill_price", "atr", "session", "note"])
            if not exists or replace:
                w.writeheader()
            for x in fl:
                w.writerow(dict(date=x.get("date", ""), time=x.get("time", ""),
                                symbol=x.get("symbol", ""), side=x.get("side", ""),
                                qty=x.get("qty", 0), order_type=x.get("orderType", ""),
                                plan_price=x.get("planPrice", 0),
                                fill_price=x.get("fillPrice", 0),
                                atr=x.get("atr", 0), session=x.get("session", ""),
                                note=x.get("note", "")))
                nf += 1
    return dict(ok=True, trades=len(root.get("trades", [])),
                positions=len(root.get("positions", [])), fills=nf,
                total_trades=len(cur), replace=replace)
