# 每日操作命令手册

> 面向每天实战：数据维护、缓存刷新、下单前后检查、记账复盘、备份还原。
> 所有命令均取自当前版本（v2.12.0+）的真实参数，可直接复制执行。
> Windows 用 PowerShell，Termux / Linux 把 `python` 换成 `python3`。

---

## 0. 三行速记（赶时间就看这里）

```powershell
.\每日更新.bat                 # ① 更新数据 + 刷缓存 + 自动备份（一条龙）
python ni.py status            # ② 看账户、持仓、闸门
python ni.py check --symbol NI # ③ 下单前过一遍风控
```

如果 `每日更新.bat` 没跑或报错，按第 2 节分步手动执行。

---

## 1. 一天的时间轴

| 时段 | 该做什么 | 核心命令 |
|---|---|---|
| **08:30**（建议） | 更新数据、刷缓存、看日历 | `每日更新.bat` / 第 2 节 |
| 08:50 | 盘前检查 | `cache --do status`、`calendar`、`today` |
| 09:00–15:00 | 盯盘、下单前后检查 | `quote`/`watch`/`check`/`plan` |
| 21:00–02:30 | 夜盘（沪镍主力时段） | `monitor --focus NI --detail` |
| 收盘后 | 记账 + 复盘 | `close`/`trades`/`postmortem` |
| 每周一次 | 全量备份 + 体检 | `backup --tier full`、`data --verify` |

### ⚠️ 为什么建议 08:30 跑数据

沪镍夜盘（21:00–次日 02:30）属于**下一交易日**。16:00 跑只能拿到当天日盘，夜盘那一段要等次日。
**08:30 跑一次，前一交易日（含夜盘）已完整闭合**，日线和分钟线都不会少最后一段。

如果你只做日内、不关心夜盘，16:30 跑也行——但数据会缺夜盘那根。

---

## 2. 数据更新（盘前，最重要）

### 2.1 一键（推荐）

```powershell
# Windows
.\每日更新.bat

# Termux / Linux
bash 每日更新.sh
```

它按固定顺序跑 6 步：日线 → 分钟线 → 天勤分钟线（默认关）→ **缓存重建** → 节假日 → 自动备份。

```powershell
bash 每日更新.sh --dry-run            # 只看会跑什么，不执行
bash 每日更新.sh --install-cron 08:30 # 挂定时任务（Termux）
```

可调参数（命令前加环境变量，不用改文件）：

```powershell
set DO_MIN=0          # 跳过分钟线
set CAL_NET=1         # 节假日联网补最新
set MAX_AGE=6         # 6 小时内更新过的品种跳过
set FORCE=1           # 清掉锁强制跑
```

### 2.2 分步手动（一键脚本出错时用）

```powershell
# ① 日线（EDB 源，无历史长度限制）
python edb.py update --only NI,SS --periods daily --fill-settle

# ② 分钟线（auto 档自动走新浪，相位兼容）
python edb.py update --symbol NI0 --periods 5,15,30,60

# ③ 缓存重建（清未来数据 + 重算 ATR/相关性/滑点/日历）
python ni.py cache --do refresh

# ④ 节假日与休市日历
python ni.py calendar --do refresh --days 120

# ⑤ 自动备份（平时 essential，每 7 天自动做一次 full）
python ni.py autobackup
```

### 🔴 顺序红线：更新必须在缓存重建之前

`cache refresh` 内部会**先清掉未来日期的 K 线，再算 ATR**。
反过来，ATR 是用被污染的 K 线算出来的——**实测偏差 6.3%**。

备份放最后，才能保证备份的是刚更新完的数据。

### 2.3 备用路径（edb.py 出问题时）

```powershell
python ni.py history --do update --symbol NI0 --min   # 日线 + 分钟线
python ni.py history --do update --full               # 强制全量重抓（修复残缺）
python ni.py history --do update --max-age 6          # 6 小时内更新过就跳过
python ni.py history --do atr --rebuild-atr           # 只重算 ATR
python ni.py history --do meta                        # 看增量元数据
```

⚠️ `history` 走新浪源；`edb.py` 日线走 EDB（历史更长）。**日常用 edb.py，它挂了再用 history。**

### 2.4 数据源能力对照

| 数据 | 推荐源 | 能力 | 备注 |
|---|---|---|---|
| 日线 | **EDB** | 全历史，无限量 | 不返回结算价，需 `--fill-settle` |
| 分钟线 | **新浪** | 约 1023 根（60 分钟 ≈ 4 个月） | 只够补增量 |
| 分钟线 | EDB | 近 1 年 | 相位差 1 分钟，需对齐；**不推荐** |
| 分钟线 | tqsdk | 全历史（你现有 8622 根 ≈ 3 年） | **试用期有限，到期不可再生** |

🔴 **tqsdk 攒下的分钟线丢了补不回来。** 第 6 节的备份不是可选项。

---

## 3. 缓存刷新

### 3.1 先看要不要刷

```powershell
python ni.py cache --do status
```

会列出 ATR、相关性、滑点、日历、价格缓存各自的**陈旧天数**，超过 `--stale`（默认 7 天）提示刷新。

### 3.2 全量刷新

```powershell
python ni.py cache --do refresh               # 全部重建（本地，不耗额度）
python ni.py cache --do refresh --stale 3     # 陈旧阈值改 3 天
python ni.py cache --do refresh --net         # 顺便联网更新日线
python ni.py cache --do refresh --full        # 含品种适配等重模块（慢）
```

### 3.3 只刷一项

```powershell
python ni.py cache --do refresh --only atr        # 只重算 ATR
python ni.py cache --do refresh --only corr       # 只重算相关性（最耗时）
python ni.py cache --do refresh --only slip       # 只重算滑点模型
python ni.py cache --do refresh --only calendar   # 只重建日历
python ni.py cache --do refresh --only price      # 只刷参考价
python ni.py cache --do refresh --only future     # 只清未来日期的 K 线
```

`--only future` 默认会先备份到 `data/backup_future`，加 `--no-backup` 可跳过。

### 3.4 手动加休市日

```powershell
python ni.py cache --do add-cal --date 2027-01-01 --desc "元旦休市"
```

节假日主数据源是 `chinesecalendar` 库（本地）。**没装就只剩周末**：

```powershell
pip install chinesecalendar
```

---

## 4. 盘前 / 盘中

### 4.1 盘前检查（5 分钟）

```powershell
python ni.py cache --do status     # 缓存是否陈旧
python ni.py calendar --days 30    # 节假日、提保日、跳空日
python ni.py data                  # 数据资产清单，看哪些文件没更新
python ni.py today                 # 今日计划与持仓
python ni.py status                # 账户、闸门、熔断状态
```

`calendar` 会标出**节前提保日（T-1/T-2/T-3）、节前无夜盘、节后跳空**——下单前最该看的。

### 4.2 盯盘

```powershell
python ni.py quote --symbols NI2612 SS2612   # 行情快照
python ni.py watch --live                    # 持仓监控（实时价）
python ni.py monitor --focus NI --detail     # 多品种监控
python ni.py tech --symbol NI --live         # 技术评级
python ni.py levels --symbol NI              # 关键价位
```

### 4.3 下单前后（必过）

```powershell
python ni.py check --symbol NI     # 风控闸门检查（下单前）
python ni.py plan --live           # 手数/止损/风险预算
python ni.py card --format html    # 交易卡片（Windows 推荐 html）
python ni.py cost --symbol NI --live   # 成本与盈亏平衡胜率
```

`plan` 会告诉你**能开几手、止损放哪、1R 是多少**。
`cost` 的盈亏平衡胜率是当前最该盯的数（见第 9 节）。

---

## 5. 记账与复盘

### 5.1 开平仓（系统内建仓）

```powershell
python ni.py open                                        # 交互开仓
python ni.py open --at "2026-10-09 23:15" --note "夜盘"   # 补记时间
python ni.py close --id 1 --price 121840
python ni.py close --all --yes                           # 按实时价全平
```

`--at` 支持 `2026/10/09 23:15:49`、`2026-10-09`、`20261009 2315`。
**格式错或填未来时间会直接拒绝**，不会悄悄按"现在"记。

### 5.2 补录券商成交（已有仓位/历史成交）

```powershell
python ni.py fill NI2612 2026/10/09 23:15:49 买开 119130 1
python ni.py fill NI2612 2026/10/22 22:37:27 卖平 121840 1
python ni.py fill --list     # 台账与待配对开仓
python ni.py fill --undo     # 撤销最后一笔（连带还原持仓与权益）
```

参数顺序：**合约 日期 时间 方向 价格 手数**，缺则逐项询问。
方向支持 `买开/卖开/买平/卖平`，也认 `多开/空开/平多/平空`。

⚠️ **持仓已在系统里时只补平仓那一条**——配对优先用真实持仓，再补开仓会凭空多一手。
认准输出里的「来源：真实持仓 #1」。

### 5.3 移动止损

```powershell
python ni.py move-stop --id 1 --price 120000 --reason "达1R移至成本价"
```

### 5.4 查看与复盘

```powershell
python ni.py trades                       # 全部历史交易
python ni.py trades --last 10             # 最近 10 笔
python ni.py trades --top 5 --sort pnl --desc   # 最赚 5 笔
python ni.py trades --top 3 --sort pnl          # 最亏 3 笔（正序，最小在前）
python ni.py trades --symbol NI --win     # 某品种盈利单
python ni.py trades --sort hold --desc    # 按持仓时长排
python ni.py trades --csv out.csv         # 导出核对

python ni.py today                        # 今日
python ni.py postmortem                   # 复盘（默认最近交易日）
python ni.py postmortem --recent 5        # 最近 5 个交易日
python ni.py brief --symbol NI            # 简报（存到 data/snapshot/）
```

### 5.5 修补历史缺口

```powershell
python ni.py patch                        # 列出缺口
python ni.py patch --id 23 --fee 6.6      # 补手续费（不改盈亏！）
python ni.py patch --id 3 --opened "2026-07-15 09:00"
python ni.py patch --fix-fee --dry-run    # 批量补（先演练）
python ni.py patch --fix-fee --yes
```

🔴 **补手续费绝不会动盈亏。** 那几笔的 `pnl` 早就扣过了，再减一次账本会凭空少钱。

---

## 6. 备份与还原

### 6.1 日常（自动）

```powershell
python ni.py autobackup            # auto 档：平时 essential，每 7 天自动 full
python ni.py autobackup --tier full --full-every 7 --report
```

### 6.2 手动全量（换机、大改前必做）

```powershell
python ni.py backup --tier full                    # 含全部历史行情（17MB+）
python ni.py backup --tier full --dir "D:\期货备份"  # 设外部目录
python ni.py backup --list                         # 列出现有备份
```

🔴 **一定要设外部目录。** 默认存在 `ni_system\backups\`，跟原始数据同一块盘——硬盘坏、误删、同步冲突，两边一起没。

⚠️ 若用 Syncthing 同步 `ni_system`，**备份目录别放在同步范围内**，会产生冲突副本。

### 6.3 还原

```powershell
python ni.py restore --path <zip> --verify-only   # 先校验
python ni.py restore --path <zip> --dry-run       # 演练
python ni.py restore --path <zip>                 # 真还原
```

每个文件都记了 sha256，还原时自动校验。

### 6.4 快照（改数据前的小回退）

```powershell
python ni.py snapshot               # 改动交易/持仓时自动生成（保留 14 份）
python ni.py snapshot --restore <目录名>
python ni.py snapshot --restore <目录名> --file trades.json
```

### 6.5 数据资产体检

```powershell
python ni.py data                  # 清单：大小、更新时间、是否可恢复
python ni.py data --verify         # 完整性校验
```

`★` 标记的是**丢失不可恢复**的文件（交易记录、持仓、成交明细、滑点模型、配置）。

---

## 7. 每周 / 每月

### 每周

```powershell
python ni.py backup --tier full --dir "D:\期货备份"
python ni.py data --verify
python edb.py audit-settle                 # 结算价体检（缺失/越界）
python ni.py aibrief --do validate         # 逐笔数据质量校验
python ni.py aibrief --do audit            # 手续费逐笔对账
```

### 每月

```powershell
python ni.py import-fills --path <券商成交明细>         # 补滑点样本
python ni.py import-fills --path <明细> --apply         # 直接写入交易记录
python ni.py contract --symbol NI --refresh             # 刷新主力合约与到期日
python ni.py patch                                      # 查缺口
python ni.py cache --do refresh --full                  # 深度重建
```

🔴 `import-fills` 别拖：滑点占成本的 **86%~89%**，而样本 `fills.csv` 停更一个月后模型 `n` 就不长了。
用 `python ni.py cost --symbol NI` 看「校准模型（n=?）」——数字不动就说明源该补了。

---

## 8. 挂定时任务

### Windows（任务计划程序）

1. `Win+R` → `taskschd.msc`
2. 创建基本任务 → 每天 → **08:30**
3. 操作：启动程序 → 选 `每日更新.bat`
4. 勾选「**不管用户是否登录都要运行**」

### Termux

```bash
pkg install cronie termux-services python
sv-enable crond          # 只需一次
sv up crond              # 每次重启 Termux 后都要
bash 每日更新.sh --install-cron 08:30
sv status crond          # 显示 run 表示在跑
```

⚠️ 三个前置条件，缺一个就是空转：
1. 手机**关掉电池优化**（否则 Termux 进程被杀）
2. 联网
3. `termux-setup-storage`（目录在 `/sdcard` 下时）

⚠️ **只在其中一台设备挂定时任务**，另一台手动跑。两边同时写会出冲突副本。

---

## 9. 故障速查

| 现象 | 原因 / 处理 |
|---|---|
| `每日更新.bat` 一堆"不是内部或外部命令" | 文件被存成 LF 换行或 UTF-8。**CRLF + 纯 ASCII**，别用记事本另存 |
| 「此时不应有 .」 | 同上，cmd 特殊字符解析错位 |
| 提示锁未释放 | 上次异常退出。等 3 小时自动清，或 `set FORCE=1` 强制跑 / 双击 `清锁.bat` |
| `invalid choice: 'fill'` | `ni.py` 版本旧，漏了命令 |
| `No module named 'fillbook'` | 缺依赖文件，确保 `fillbook.py` 在根目录 |
| `engine has no attribute 'norm_dt'` | `engine.py` 版本旧，需一并覆盖 |
| `invalid choice` / `unrecognized arguments` | 参数名拼错，或该命令不支持这个参数 |
| 日线更新「新增 0」 | 可能真的没新数据，**也可能是源挂了**。用 `history --do meta` 看末条日期确认 |
| 分钟线网格冲突 | EDB 分钟线相位差 1 分钟。`--src sina`，或让程序自动 +1 对齐（60 分钟仍会拒） |
| EDB 报 403 | 免费用户分钟线只有近 1 年。日线不受限 |
| 结算价等于收盘价 | 多数是正常的（长假/一字板）。用 `edb.py audit-settle` 看**缺失**和**越界**才是真问题 |
| 导入的包里缺文件 | 覆盖后跑 `python ni.py trades` 等冒烟命令确认 |

---

## 10. 三条红线

1. **顺序**：数据更新 → 缓存重建 → 备份。反了 ATR 会偏 6.3%，备份会存旧数据。
2. **备份**：分钟线不可再生。全量备份必须落到**外部目录**。
3. **不静默**：时间参数写错、源返回空、配对异常，系统都应当**报错或显式提示**。
   看到「新增 0」「完成 N 项失败 0」这类清爽输出时，用末条日期核一次，别默认它成功了。

---

## 附：命令索引

| 类别 | 命令 |
|---|---|
| 数据更新 | `edb.py update` / `ni.py history` / `每日更新.bat` |
| 缓存 | `cache` / `calendar` |
| 行情 | `quote` / `watch` / `monitor` / `tech` / `levels` |
| 风控 | `check` / `plan` / `card` / `cost` / `compare` / `fit` |
| 记账 | `open` / `close` / `fill` / `log` / `move-stop` / `trades` / `patch` |
| 复盘 | `today` / `postmortem` / `review` / `brief` / `export` |
| 备份 | `backup` / `autobackup` / `restore` / `snapshot` / `data` |
| 账户 | `status` / `cash` / `config` / `sync` |
| 界面 | `启动界面.bat`（`ui\ui_server.py --port 8765`） |
