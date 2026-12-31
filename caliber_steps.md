# 口径对齐命令 · 操作步骤（v2.27.21）

## 这版做了什么

按上一轮建议 **3 → 1** 落地：

- **建议 3**：维持「两份只读展示、互不背书」，把这句话写进两份产出的展示层
- **建议 1**：把评级侧与 `bottom_watch` 侧的**数据源、字段、计算公式、回看窗口**摊开对齐，做成系统命令 `ni.py caliber`
- **不改判定**：阈值、评分、L1/L2/L3 级别、VETO 条件、`technicals.py`、评级层全部未动

### ⭐ 对齐时查到的真正根因（可读源码核对，不是推测）

之前三次「量仓打架」，上一轮我猜是「两套持仓序列 / 价格方向判据不同」——**猜错了**。
`technicals.py::score_vol` 用的是**近 5 日**口径：

```
oi_chg = (oi_now − oi[−5]) / oi[−5] × 100
p_chg  = (px − c[−5]) / c[−5] × 100        # 取正负定「价涨/价跌」
```

而 `bottom_watch` 用**单日**口径：`oi_t/oi_{t−1}−1`、`close_t vs close_{t−1}`，还带 ±2% 噪声带。

**两侧用的是同一份 oi 列，差别只在回看窗口**。所以 12-24 可以同时成立：
评级「价跌仓增 +27.06%（5 日）」与 bottom「价涨仓减 −2.99%（单日）」——不是谁算错，也不存在两套持仓数据。
量比 / ATR 的差（1.13 vs 1.25、2,221 vs 1,998）另外来自「均量是否含当日」与「Wilder14 vs 简单均值」。

## 一、文件放法

解压到**项目根目录**（与 `ni.py` 同级），6 个文件都无子目录：

| 文件 | 作用 |
|---|---|
| `ni.py` | 系统主程序，仅新增 `caliber` 子命令注册 + 转发函数 |
| `caliber_watch.py` | 新命令主体（零依赖 / 只读 / 不联网） |
| `bottom_watch.py` | v1.1.0 展示优化 |
| `test_caliber_watch.py` | 新命令断言 |
| `test_bottom_watch.py` | 原有断言（仍 55/55） |
| `caliber_steps.md` | 本文档 |

⚠ **`ni.py` 基线是 v2.27.20（12-14 版）**，diff 只有两处新增：
`cmd_caliber` 函数（10 行）+ `caliber` parser 注册（16 行），**其余逐字节未改**。
若你手工改过 `ni.py`，覆盖前先留一份 `fc` 对比。

`data/` 不动、日更脚本不动、计划任务不用重装、界面不用重启。

## 二、你这边跑这五条

```powershell
python ni.py caliber --do show
python ni.py caliber --do compare --bars .\data\history\NI0.csv --days 10 --save
python bottom_watch.py --symbol NI --bars .\data\history\NI0.csv --save
python test_caliber_watch.py
python test_bottom_watch.py
```

也可不依赖 `ni.py` 独立运行：`python caliber_watch.py --do show`。

### 预期输出要点

**`--do show`**
- 口径清单 11 行，每行列出两侧公式与差异性质
- `★ 关键结论`：同一份 oi 列，差别在回看窗口 5 日 vs 1 日
- 运行时只读探测（评级日线 / 仓单序列 / 模块版本）
- 铁律段含「两份只读展示、互不背书」

**`--do compare`**（你本机日线到 12-24，会列最近 10 根）
- 并排 6 列：日期 / 收盘 / 评级仓变5d / 评级方向 / bottom仓变1d / bottom方向 / 冲突
- `冲突统计`：仓变方向相反 N 根、价格方向相反 N 根
- `★ 差异来源：回看窗口 5 日 vs 1 日（同一份 oi 列），不是数据错误`
- `--save` 落 `data/caliber/caliber_NI_compare.md` / `.json`

## 三、展示优化了什么（bottom_watch v1.1.0）

| 项 | 旧 | 新 |
|---|---|---|
| `连续2日不创新低` | `近3日收盘 112790`（把参考低点写成最新收盘，取错代表值） | `近3日收盘低点 112790（最新 113140）` |
| 三日趋势标签 | 转折日仍说「新多持续进场」，与屏上「价涨仓减」读着打架 | `累计+12.02%` 但当日 −2.99% 时改说「累计窗口未翻向；当日已转减仓」，并加一行「两条时间尺度并存，非矛盾」 |
| 口径段 | 只说「不进评级」 | 新增「两份只读展示、互不背书」+ 指向 `ni.py caliber` |
| `level_of` | 重复调用会重复追加 WAIT/VETO 行 | 幂等（缓存绑定输入指纹），展示与 `--save` 各调一次也不重复 |

判定口径**一个没动**：2% 单日噪声带、6% 三日阈值、L3≥2 条、VETO 条件、换月 40% 剔除全部保留。

## 四、红线

- 别动 `data/fund/term/`、`hist/`、`receipt/`、`receipt_hist/`
- 新命令**不写**上述任何目录，只写 `data/caliber/`（且需 `--save`）
- 不裁决谁准、不改阈值、不改判定、不进评级、不调权重
- 两份产出**互不背书**：结论层可并列参考，细节层不可互相解释或证伪
- 要合并解释必须先统一口径，且仍需过样本外 + Bonferroni；不显著只展示
- 日更照常跑

## 五、贴回什么

贴回 `--do compare` 整段屏幕输出 + `data/caliber/caliber_NI_compare.md`，
以及 `bottom_watch` 实跑输出。我按你本机的实际冲突统计接着核对，不再预设结论。
