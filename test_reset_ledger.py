# -*- coding: utf-8 -*-
"""
reset_ledger.py 端到端回归（在隔离的临时工程里真跑，不碰用户数据）

覆盖：
  1. 演练不写盘（整棵目录树 sha 不变）
  2. 正式执行：账本清空、本金重置、行情/账号/备份配置分毫未动
  3. 归档与 full 备份都生成
  4. --undo 精确还原（逐文件 sha 比对）
  5. 备份失败时一个字节都不改
  6. 清单源码级断言：不得命中行情/账号/备份配置
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# 解压后请把本文件与 reset_ledger.py 一起放在工程根目录；
# 依赖的 ni.py / archive.py 等就从同目录复制，不依赖任何沙盒绝对路径。
HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "reset_ledger.py"
SRC = HERE
REPORT = HERE / "reset_ledger_test_report.txt"
RESULTS = []


def ok(cond, msg):
    RESULTS.append((bool(cond), msg))
    print(("  ✓ " if cond else "  ✕ ") + msg)
    return bool(cond)


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def tree(root):
    """整棵目录树指纹（含 backups / 归档），用于证明『演练不写盘』。"""
    d = {}
    for p in sorted(Path(root).rglob("*")):
        if p.is_file():
            d[str(p.relative_to(root))] = sha(p)
        elif p.is_dir():
            d[str(p.relative_to(root)) + "/"] = "DIR"
    return d


def build_project(root):
    root.mkdir(parents=True, exist_ok=True)
    for p in SRC.glob("*.py"):          # ni.py 及其全部依赖
        shutil.copy2(p, root / p.name)
    d = root / "data"
    (d / "history").mkdir(parents=True, exist_ok=True)
    (d / "snapshots" / "20261001-010101").mkdir(parents=True, exist_ok=True)
    (d / "snapshots" / "20261002-010101").mkdir(parents=True, exist_ok=True)
    (d / "snapshot").mkdir(parents=True, exist_ok=True)
    (d / "contracts").mkdir(parents=True, exist_ok=True)

    trades = [
        {"time": "2026-07-14 13:30", "symbol": "NI", "pnl": 353.4, "fee": 6.6},
        {"time": "2026-10-09 23:15", "symbol": "NI", "pnl": 2703.4, "fee": 6.6},
    ]
    (d / "trades.json").write_text(json.dumps(trades, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "positions.json").write_text(
        json.dumps([{"symbol": "NI", "qty": 1}], ensure_ascii=False), encoding="utf-8")
    (d / "trades.json.bak").write_text(
        json.dumps(trades[:1], ensure_ascii=False), encoding="utf-8")
    cfg = {
        "equity": 32551.60, "equity_prev": 32518.0, "equity_base": 28000.0,
        "initial_capital": 28000.0, "broker_equity": 32522.0,
        "broker_equity_at": "2026-10-22 22:37", "pnl_at_calibration": 1508.4,
        "fee_rate": 0.0001, "freq_cap_month": 9,
        "circuit": {"consec_loss": 2, "day_loss": 0.03, "week_dd": 0.08,
                    "month_dd": 0.1, "violations": 2},
    }
    (d / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "fills.csv").write_text("date,time,symbol,side,qty\n2026-09-18,10:57,NI,buy,1\n", encoding="utf-8")
    (d / "positions.csv").write_text("symbol,qty,entry\nNI,1,119130\n", encoding="utf-8")
    (d / "daily.csv").write_text("date,symbol,open,high,low,close\n2026-10-20,NI,120,121,119,120\n", encoding="utf-8")
    (d / "slip_model.json").write_text('{"med": 0.71, "n": 20}', encoding="utf-8")
    (d / "ui_prefs.json").write_text('{"tech_days": 60}', encoding="utf-8")
    (d / "manifest.json").write_text('{"files": []}', encoding="utf-8")
    (d / "ai_context_20261023.md").write_text("# 旧账本快照 32551.60", encoding="utf-8")
    (d / "snapshots/20261001-010101/trades.json").write_text(
        json.dumps(trades[:1], ensure_ascii=False), encoding="utf-8")
    (d / "snapshots/20261002-010101/trades.json").write_text(
        json.dumps(trades, ensure_ascii=False), encoding="utf-8")
    (d / "snapshot/brief.md").write_text("旧权益 32551.60", encoding="utf-8")

    # 行情与必须保留的文件
    (d / "history/NI0.csv").write_text("date,open,high,low,close\n" + "\n".join(
        f"2026-10-{i:02d},1,2,0,1" for i in range(1, 21)), encoding="utf-8")
    (d / "history/NI0_m60.csv").write_text("datetime,open,high,low,close\n" + "\n".join(
        f"2026-10-{i:02d} 10:00,1,2,0,1" for i in range(1, 21)), encoding="utf-8")
    (d / "history/_meta.json").write_text('{"NI0": {"mode": "inc"}}', encoding="utf-8")
    (d / "atr_real.json").write_text('{"NI": 2185}', encoding="utf-8")
    (d / "price_cache.json").write_text('{"NI": 119650}', encoding="utf-8")
    (d / "tq_account.json").write_text('{"user": "13100000000"}', encoding="utf-8")
    (d / "archive_config.json").write_text('{"backup_dir": "D:/bak"}', encoding="utf-8")
    (d / "tq_all_min.progress.json").write_text('{"done": ["NI0"]}', encoding="utf-8")
    (d / "tech_daily_cache.json").write_text('{"NI": []}', encoding="utf-8")
    (root / "instruments.json").write_text(
        json.dumps({"NI": {"atr": 2185}}, ensure_ascii=False), encoding="utf-8")
    return {
        "trades": sha(d / "trades.json"), "config": sha(d / "config.json"),
        "positions": sha(d / "positions.json"),
    }


def run(root, *args):
    return subprocess.run([sys.executable, str(SCRIPT), "--project", str(root), *args],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="reset_ledger_test_"))
    root = tmp / "ni_system"
    orig = build_project(root)
    keep_before = {rel: sha(root / rel) for rel in [
        "data/history/NI0.csv", "data/history/NI0_m60.csv", "data/history/_meta.json",
        "instruments.json", "data/tq_account.json", "data/archive_config.json",
        "data/atr_real.json", "data/price_cache.json",
        "data/tq_all_min.progress.json", "data/tech_daily_cache.json",
    ]}
    print("\n===== 1. 演练不写盘 =====")
    before_tree = tree(root)
    r = run(root)
    ok(r.returncode == 0, f"演练退出码 0（实际 {r.returncode}）")
    ok(tree(root) == before_tree, "整棵目录树 sha 完全不变")
    ok("演练" in r.stdout and "待处理" in r.stdout, "输出包含计划与演练标记")

    print("\n===== 2. 正式执行 =====")
    r = run(root, "--yes", "--principal", "28000")
    exec_out = r.stdout
    ok(r.returncode == 0, f"执行退出码 0（实际 {r.returncode}）\n" + r.stdout[-1200:] + r.stderr[-600:])
    d = root / "data"
    ok(json.loads((d / "trades.json").read_text(encoding="utf-8")) == [], "trades.json 清空为 []")
    ok(json.loads((d / "positions.json").read_text(encoding="utf-8")) == [], "positions.json 清空为 []")
    ok(len((d / "fills.csv").read_text(encoding="utf-8").strip().splitlines()) == 1,
       "fills.csv 只留表头")
    ok(len((d / "daily.csv").read_text(encoding="utf-8").strip().splitlines()) == 1,
       "daily.csv 只留表头")
    cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    ok(cfg["equity"] == 28000.0 and cfg["initial_capital"] == 28000.0,
       "equity / initial_capital 回到 28000")
    ok("broker_equity" not in cfg and "pnl_at_calibration" not in cfg,
       "券商权益与旧校准值已清（未改本金去凑对账缺口）")
    ok(cfg["circuit"]["consec_loss"] == 2, "熔断阈值默认保留")
    ok(not (d / "slip_model.json").exists(), "旧滑点模型已删")
    ok(not (d / "ui_prefs.json").exists(), "显示偏好已删")
    ok(not (d / "snapshots").exists() and not (d / "snapshot").exists(),
       "两组快照目录已移入归档")
    ok(not (d / "ai_context_20261023.md").exists(), "AI 上下文已移入归档")
    ok(not (d / "trades.json.bak").exists(), "旧账本 .bak 已移入归档")

    same = all(sha(root / rel) == h for rel, h in keep_before.items())
    ok(same, "行情/规格/账号/备份配置/ATR/缓存 共 10 个文件 sha 全部未变")
    arcs = sorted(root.glob("ledger_archive_*"))
    ok(len(arcs) == 1 and (arcs[0] / "manifest.json").is_file(), "归档与 manifest 已生成")
    m = json.loads((arcs[0] / "manifest.json").read_text(encoding="utf-8"))
    ok(len(m["items"]) >= 10, f"归档记录 {len(m['items'])} 项原件")
    zp = Path(m.get("backup_zip", ""))
    ok(str(zp) and zp.is_file(), "manifest 记下 full 备份路径且文件存在")
    zips = [x for x in root.rglob("*.zip") if x.is_file()]
    ok(bool(zips) and max(x.stat().st_size for x in zips) > 0,
       "full 备份 zip 已生成且非空")

    print("\n===== 3. --undo 精确还原 =====")
    r = run(root, "--undo")
    ok(r.returncode == 0, f"回滚退出码 0（实际 {r.returncode}）")
    ok(sha(d / "trades.json") == orig["trades"], "trades.json sha 与初始完全一致")
    ok(sha(d / "config.json") == orig["config"], "config.json sha 与初始完全一致")
    ok(sha(d / "positions.json") == orig["positions"], "positions.json sha 与初始完全一致")
    ok((d / "snapshots").is_dir() and (d / "snapshot").is_dir(), "快照目录已还原")
    ok((d / "ai_context_20261023.md").is_file() and (d / "trades.json.bak").is_file(),
       "上下文与 .bak 已还原")
    ok((d / "slip_model.json").is_file() and (d / "ui_prefs.json").is_file(),
       "被删的派生文件已还原")
    ok(all(sha(root / rel) == h for rel, h in keep_before.items()), "回滚后行情仍未被触碰")

    print("\n===== 4. 备份失败则一个字节都不改 =====")
    before_fail = tree(root)
    real_ni = (root / "ni.py").read_bytes()
    (root / "ni.py").write_text("import sys\nsys.exit(1)\n", encoding="utf-8")  # 模拟备份命令挂掉
    r = run(root, "--yes", "--principal", "28000")
    (root / "ni.py").write_bytes(real_ni)
    ok(r.returncode != 0, f"备份失败时非零退出（实际 {r.returncode}）")
    ok("备份失败" in r.stdout or "已中止" in r.stdout,
       "给出明确的中止提示：" + repr(r.stdout[-160:]))
    ok(tree(root) == before_fail, "失败后整棵目录树 sha 完全不变")

    print("\n===== 4b. 回滚不依赖 ni.py =====")
    (root / "ni.py").rename(root / "ni.py.off")
    r = run(root, "--undo")
    (root / "ni.py.off").rename(root / "ni.py")
    ok(r.returncode == 0, "主程序缺失时 --undo 仍可用")

    print("\n===== 5. 清单源码级安全断言 =====")
    import importlib.util
    spec = importlib.util.spec_from_file_location("rl", SCRIPT)
    rl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rl)
    ok(rl.assert_clean_list(), "清单定义不含 history/账号/备份配置")
    try:
        tg = rl.collect_targets(root, purge_context=True)
        ok(all("history" not in r0.lower() for r0, _ in tg), "运行期清单不含 history")
        ok(all("tq_account" not in r0 and "archive_config" not in r0 for r0, _ in tg),
           "运行期清单不含账号与备份配置")
    except Exception as e:
        ok(False, f"collect_targets 抛错：{e}")

    passed = sum(1 for c, _ in RESULTS if c)
    print("\n" + "=" * 60)
    print(f"  {passed} / {len(RESULTS)} 项通过")
    print("=" * 60)
    report = REPORT
    report.write_text(
        "reset_ledger.py 端到端回归报告\n"
        f"结果：{passed} / {len(RESULTS)} 项通过\n"
        f"隔离工程：{root}\n\n"
        + "\n".join(("PASS " if c else "FAIL ") + m for c, m in RESULTS)
        + "\n\n--- 正式执行输出 ---\n" + exec_out[-1800:],
        encoding="utf-8")
    print("报告：" + str(report))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
