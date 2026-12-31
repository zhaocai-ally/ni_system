# 期货风控系统（ni_system）

一套面向国内商品期货（以沪镍 NI 为主）的**本地命令行风控与交易辅助系统**：日线/分钟线数据维护、技术指标多空评级、仓位建议交叉验证、交易计划与风控闸门、记账复盘、备份还原，并附带本地 Web 操作界面。

> ⚠️ **免责声明**：本系统只提供风控口径下的状态描述与计算参考，不构成投资建议。技术评级不具备稳定预测力（见 `tech_validation_report.md`），不得当作预测或反向交易信号使用；实盘决策与下单责任完全由使用者承担。

---

## 1. 仓库内容与目录结构

本仓库**仅包含代码、脚本与文档**；个人交易记录、账户权益、持仓、历史行情、备份压缩包均已被 `.gitignore` 排除，不会上传。

```
ni_system/
├── ni.py                  # 主入口（约 100 个子命令，下方速查）
├── README.md              # 本教程
├── DAILY-MANUAL.md        # 详细每日命令手册（部分条目较早，以本教程为准）
├── *_steps.md             # 各专项功能的操作步骤说明
├── technicals.py / tech_ext.py / tech_validate.py ...  # 指标、评级、验证模块
├── engine.py / bars.py / archive.py / market.py ...    # 计划、数据、备份模块
├── update_daily.bat/.sh   # 日更一键脚本（Windows / Termux-Linux）
├── monthly_backup.bat     # 月度全量备份入口（本月覆盖上月，仅留 1 份 zip）
├── tools/monthly_backup.py# 月度打包实现
├── install_task.ps1/.bat  # 注册 Windows 每日更新计划任务
├── check_task.bat         # 查看计划任务状态与最近日志
├── 启动界面.bat            # 本机 Web 界面
├── 启动界面_局域网.bat     # 局域网 Web 界面（自动生成访问口令）
├── run_all_tests.py       # 只读命令全量自检
├── termux_test.py         # 手机/Termux 环境自检
├── tools/ ui/ samples/    # 辅助工具、界面代码、样例
└── data/ backups/         # 【本地生成，不入库】运行数据与备份
```

首次在新机器运行时，`data/` 会自动创建；需从旧机器拷贝 `data/`（尤其是含分钟线的 `data/history/`、交易台账 `trades.json`、`fills.csv`、`config.json`）才能延续历史与账户口径。

## 2. 环境要求与安装

- **Python 3.10+**（建议 3.11~3.13，Windows / Linux / Termux 均可）
- 核心命令**仅依赖标准库**，开箱即用
- 可选增强功能需要：

```bash
pip install pandas numpy openpyxl matplotlib chinesecalendar
# 实时行情 / 天勤相关模块另需 tqsdk（按实际数据源安装）
```

克隆后进入目录验证：

```bash
cd ni_system
python ni.py --help          # 查看全部命令
python ni.py tech --symbol NI
```

## 3. 三分钟上手

```powershell
python ni.py status                # ① 看账户权益、持仓、熔断闸门
python ni.py check --symbol NI     # ② 下单前过风控闸门与日历
python ni.py tech --symbol NI      # ③ 当前技术评级（状态描述，非预测）
python ni.py crosscheck --symbol NI --styles swing,intraday   # ④ 评级 vs 计划交叉验证
```

Windows 也可双击 `启动界面.bat` 打开本地 Web 界面（自动打开浏览器）。

## 4. 每日标准流程

| 时段 | 操作 | 命令 |
|---|---|---|
| 18:00（自动） | 日更数据 + 缓存刷新 | `NiDailyUpdate` 计划任务 → `update_daily.bat` |
| 盘前 | 看缓存新鲜度、日历、当日计划、账户状态 | `ni.py cache --do status` / `calendar --days 30` / `today` / `status` |
| 盘中 | 盯盘、看技术评级与仓位交叉验证 | `ni.py watch` / `tech --symbol NI` / `crosscheck --symbol NI --styles swing,intraday` |
| 下单前 | **必过**风控闸门、交易计划、成本 | `ni.py check --symbol NI` / `plan --live` / `cost --symbol NI --live` |
| 收盘后 | 记账与复盘 | `ni.py close --id 1 --price <价>` / `trades` / `postmortem` / `review` |

手动日更（一键脚本异常时）：

```powershell
.\update_daily.bat                  # Windows
bash update_daily.sh                # Termux / Linux
bash update_daily.sh --dry-run      # 只看会执行什么
```

可调环境变量：`DO_BACKUP=0` 跳过备份、`DO_MIN=0` 跳过分钟线、`MAX_AGE=6` 跳过 6 小时内已更新品种、`FORCE=1` 清锁强制跑。

> 🔴 **顺序红线**：数据更新必须在缓存重建之前执行，否则缓存会用旧数据覆盖新结果。

## 5. 常用命令速查

| 场景 | 命令 |
|---|---|
| 技术评级 | `python ni.py tech --symbol NI`（`--live` 取实时价，`--extended` 扩展维度） |
| 仓位交叉验证 | `python ni.py crosscheck --symbol NI --styles swing,intraday --save` |
| 评级有效性验证 | `python ni.py tech-validate --all --save` |
| 交易计划 / 风控闸门 | `python ni.py plan --live` / `python ni.py check --symbol NI` |
| 成交补录 | `python ni.py fill NI2612 2026/10/09 23:15:49 买开 119130 1` |
| 移动止损 / 追踪止盈 | `python ni.py move-stop ...` / `python ni.py trail-tp ...` |
| 复盘统计 / 资金曲线 | `python ni.py review` / `python ni.py curve` |
| 数据资产体检 | `python ni.py data` / `python ni.py data --verify` |
| 缓存状态 / 全量刷新 | `python ni.py cache --do status` / `python ni.py cache --do refresh --full` |
| 口径对齐说明 | `python ni.py caliber --do show` |
| 生成给 AI 的只读上下文 | `python ni.py aibrief --do ...` |

完整参数用 `python ni.py <命令> --help` 查看；更细的实战流程见 `DAILY-MANUAL.md`。

## 6. 备份与还原（月度策略）

**月度全量备份**：每月生成一份含全部关键数据与历史行情（含不可再生分钟线）的压缩包，固定文件名 `backups/期货风控备份-月度全量.zip`，**本月原子覆盖上月，`backups/` 只保留一份 zip**；每日备份已关闭。

```powershell
.\monthly_backup.bat                       # 立即生成/覆盖月度包
python tools/monthly_backup.py             # 等价的 Python 入口
```

其余备份与还原命令：

```powershell
python ni.py backup --tier full --dir "D:\期货备份"   # 手动全量到外部盘（强烈建议）
python ni.py backup --list                           # 列出备份
python ni.py restore --path <zip> --verify-only      # 先校验 sha256
python ni.py restore --path <zip> --dry-run          # 演练
python ni.py restore --path <zip>                    # 真还原（自动先备份当前数据）
python ni.py snapshot                                # 改数据前的小回退（自动保留 10 份）
```

> 🔴 **外部留档**：`backups/` 与原始数据在同一块盘，硬盘损坏会一起丢失；且 Syncthing 同步该目录可能产生占用/冲突。每月请把月度包额外拷到移动硬盘或外部存储。全量周期从 7 天放宽到 30 天后，分钟线回滚窗口也相应变为最多近 30 天。

## 7. 本地 Web 界面

```powershell
.\启动界面.bat           # 仅本机 127.0.0.1:8765，自动打开浏览器
.\启动界面_局域网.bat    # 监听 0.0.0.0:8765，供手机/同 WiFi 设备访问
```

- 局域网模式启动时会**随机生成 8 位访问口令**，显示在启动终端中；首次访问需输入一次，浏览器随后记住（Cookie 30 天），用于阻止局域网内他人执行下单等写操作。
- 手机连不上时，通常是 Windows 防火墙拦截入站，需放行 Python 或临时关闭专用网络防火墙。
- 单实例机制：端口 8765 已在运行时再启动不会起第二个服务；关闭启动窗口即停止服务。
- 口令每次启动都会变化，**不要外传**；不可信网络请勿使用局域网模式。

## 8. 定时任务

| 任务名 | 频率 | 动作 | 安装方式 |
|---|---|---|---|
| `NiDailyUpdate` | 每天 18:00 | 执行 `update_daily.bat`（日更，不含每日备份） | `powershell -ExecutionPolicy Bypass -File install_task.ps1` |
| `NiMonthlyBackup` | 每月 1 日 18:10 | 执行 `monthly_backup.bat` | 在 Windows 任务计划程序中新建每月任务，操作指向 `monthly_backup.bat` |

状态检查 `check_task.bat`，卸载 `remove_task.bat`。注意电脑需在触发时间开机并登录（`StartWhenAvailable` 会在下次开机补跑）。

## 9. 自检与测试

```powershell
python run_all_tests.py --dry-run     # 先看要跑哪些只读命令
python run_all_tests.py               # 跑全部只读命令，结果写 ad.txt
python run_all_tests.py --timeout 180 # 慢命令放宽超时
python termux_test.py --offline       # 手机 / Termux 离线自检
python test_crosscheck.py             # 交叉验证自检
```

## 10. 隐私与红线

1. **绝不提交 `data/` 与 `backups/`**：含真实交易记录、账户权益、持仓、成交明细与不可再生行情；`.gitignore` 已默认排除，换机请用外部存储手工迁移。
2. **不提交个人配置与密钥**：如 `easytier-windows.toml.txt`、`config/`、`*.ini`、token/凭据文件。
3. **建议设为私有仓库（Private）**：即使已排除数据目录，仍建议设为 Private。
4. **口径红线**：交叉验证只摊开数字与差异，不裁决、不改阈值、不进评级；细节层口径差异见 `ni.py caliber --do show`；不显著 → 只展示，不进评级；先验后接。
5. **实盘红线**：熔断触发时禁止开新仓；单笔亏损硬上限、纪律线与保证金上限不可通过改参数绕过。

## 11. 与旧手册的差异

`DAILY-MANUAL.md` 中部分早期条目已过时，以本教程为准：

- 日更脚本实际文件名为 `update_daily.bat` / `update_daily.sh`（旧手册写的 `每日更新.bat` / `每日更新.sh` 不存在）。
- 备份已改为**月度全量单包**（`monthly_backup.bat`），不再每日自动备份、不再每 7 天全量轮转 6 份。
