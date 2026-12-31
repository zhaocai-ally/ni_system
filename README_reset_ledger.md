# reset_ledger · 清空账本、保留行情、可回滚

一条命令把系统恢复成「全新账本」，**不碰行情数据**。独立脚本，不覆盖 `ni.py`。

## 三条命令

```powershell
python reset_ledger.py                                  # ① 演练：只打印计划，完全不写盘
python reset_ledger.py --yes --principal 28000          # ② 正式执行
python reset_ledger.py --undo                           # ③ 后悔了，精确还原
```

建议把备份放到项目目录之外：

```powershell
python reset_ledger.py --yes --principal 28000 --backup-dir "D:\期货备份"
```

其他：`--list` 列归档、`--undo <目录名>` 指定某次归档、`--keep-context` 保留 AI 上下文、
`--reset-risk` 连熔断阈值一起回默认、`--project <路径>` 指定工程目录。

Windows 也可双击 `reset_ledger.bat`，**默认演练**，不会误清。

## 执行顺序（锁死，不可跳过）

```
① full 档备份（含 data/history）  ← 失败就中止，一个字节都不改
② 每个待改文件原样复制进归档 ledger_archive_<时间>/
③ 清账本 + 重置 config
④ 后置硬校验：行情指纹、账本为空、权益=本金
⑤ 任一项不符 → 自动回滚到执行前，归档保留供排查
```

## 清什么 / 留什么

**清**（共 29 项，按你本机实际文件数）：

| 类别 | 文件 |
|---|---|
| 账本 | `trades.json`、`positions.json`、`fills.csv`、`positions.csv`、`daily.csv` |
| 派生 | `slip_model.json`、`fills.json`、`paper_trades.json`、`predictions.json`、`forecast_lab.json`、`daemon_*`、`ui_prefs.json`、`manifest.json` |
| 旧副本 | `trades.json.bak*`、`ai_context_*.md`、`data/snapshots/`、`data/snapshot/` |
| 配置 | `config.json` 就地重置 |

`config.json` 重置内容：`equity` / `equity_prev` / `equity_base` / `initial_capital` → 本金，
`equity_since` / `initial_capital_date` → 今天，删除 `broker_equity` / `broker_equity_at` /
`pnl_at_calibration`。**熔断阈值默认保留**（你的纪律配置不是交易记录）。

> ⚠️ 不会用「改本金」去凑那 9.60 元对账缺口——那是未记账项，不是本金错了。

**保留**（前后逐个 sha 比对，一个字节都不变）：

```
data/history/（含 _meta.json）   instruments.json
atr_real / atr_by_tf / corr_real / corr_compact
calendar / holidays / contracts / price_cache
tech_daily_cache.json            tq_account.json
tq_all_min.progress.json         archive_config.json
```

清单是**显式白名单**：以后多了新文件，默认不动，不会被误删。源码里还有断言，
禁止清理清单命中 `history` / `instruments` / `tq_account` / `archive_config`。

## 回滚的两条路

| 想要 | 命令 |
|---|---|
| 只还原账本（快，不动行情） | `python reset_ledger.py --undo` |
| 连行情一起回到备份那一刻 | `python ni.py restore --path <全量 zip>` |

`--undo` **不依赖 `ni.py`**，主程序没了也能回滚。归档不会自动删除，留作审计。

## 执行后验证

```powershell
python ni.py data       # 交易/持仓文件已清空，历史行情 143 个文件仍在
python ni.py trades     # 0 笔
python ni.py status     # 权益 = 初始本金，熔断阈值还在
```

## ⚠️ 三个必须知道

1. **`backups/` 里的旧 zip 仍含旧账本**。要真正出厂，把归档和旧备份拷到项目目录之外，
   或确认不需要后删除。别让它们跟原始数据同盘——硬盘坏了两份一起没。
2. **归档放在项目根目录、不在 `data/` 下**，所以不会被下一次 full 备份重新收进去；
   也意味着它本身不在备份包里，需要异地保存就自己拷走。
3. `python ni.py data --reset` 是**空开关**（参数注册了但没实现），跑了只会打印清单。
   别再拿它当清空命令用。

## 实测

隔离工程端到端真跑 **36/36 通过**：演练零写盘、账本清空且本金正确、
10 个行情/账号/配置文件 sha 全部未变、备份 zip 非空、`--undo` 逐文件还原、
备份失败零改动、主程序缺失仍可回滚。详见 `reset_ledger_test_report.txt`。

要在你自己的机器上复跑：

```powershell
python test_reset_ledger.py
```
