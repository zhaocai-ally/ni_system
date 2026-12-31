# 仓位建议交叉验证命令 · 操作步骤（v2.27.22）

## 这是什么

`ni.py crosscheck` 把**技术评级侧的仓位建议**与 **交易计划侧的仓位建议**并排摊开、列出差异。

它只做三件事：复用同源模块取数、把评级侧那句「单笔风险按账户 1%~2% 倒推手数」变成可核对的数字、列出差异清单。**不裁决谁准、不改阈值、不改判定、不进评级、不下单、不写账本。**

原来那句「与 plan/card 的仓位建议交叉验证后再执行」是 `cmd_tech` 里 `abs(total) < 35` 打印的一行提示，没有对应命令；现在有了。

## 文件清单（按原路径解压到项目根目录，都无子目录）

| 文件 | 说明 |
|---|---|
| `ni.py` | 基于 v2.27.21 基线，**仅 +34 行、0 删除、2 个改动块**（`cmd_crosscheck` 转发函数 + parser 注册） |
| `crosscheck.py` | 新增模块，v1.0.0，同源复用 |
| `test_crosscheck.py` | 77 条断言 |
| `crosscheck_steps.md` | 本文档 |

`technicals.py` / `tech_ext.py` / `engine.py` / 评级层 / 日更脚本 / 计划任务 **一个字没改**，界面不用重启、任务不用重装。

## 命令

```powershell
:: ① 基本用法（默认 swing，方向跟随评级）
python ni.py crosscheck --symbol NI

:: ② 对齐当日评级显示值（推荐：显式传 price / atr）
python ni.py crosscheck --symbol NI --price 110040 --atr 2350

:: ③ 多风格并排
python ni.py crosscheck --symbol NI --price 110040 --atr 2350 --styles swing,intraday

:: ④ 落盘报告（只写 data/crosscheck/）
python ni.py crosscheck --symbol NI --price 110040 --atr 2350 --save

:: ⑤ 自检
python test_crosscheck.py
```

独立模块也可直接跑：`python crosscheck.py --symbol NI --price 110040 --atr 2350 --save`

### 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--symbol` | NI | 品种代码 |
| `--price` | 最新收盘 | 显式传可对齐评级显示的现价 |
| `--atr` | analyze 原生值 | 显式传会标注「⚠ ATR 手动覆盖」，只用于对齐当日评级显示值 |
| `--equity` | 配置里的账户权益 | 影响两侧倒推手数 |
| `--style` | swing | 单风格 |
| `--styles` | — | 逗号分隔多风格，覆盖 `--style` |
| `--side` | 跟随评级方向 | 显式指定则与评级方向做一致性检查 |
| `--save` | 关 | 仅此时写 `data/crosscheck/crosscheck_NI.md` / `.json` |
| `--quiet` | 关 | 不打印正文 |

## 输出怎么读

**【评级侧】**：复用 `technicals.analyze` + `tech_ext.confidence`，给出总分、弱信号、置信度等级、一致性/分歧度/强度、参考止损与目标、以及**按 1%~2% 倒推的手数区间**。

参考止损公式与 `cmd_tech` 逐行同式：
- 偏空：`最近压力 + 0.3×ATR`（无压力位则 `现价 + 1.5×ATR`），目标 `最近支撑 + 0.2×ATR`（无支撑位则 `现价 − 2.0×ATR`）
- 偏多：镜像
- 中性/观望：不给仓位参考

倒推手数 = `权益 × 1% / (止损宽 × 乘数)` ～ `权益 × 2% / (...)`。**不含滑点、纪律线、保证金上限**。

**【计划侧】**：直接 `engine.build_plan`，给出开仓手数、止损宽（N×ATR）、单笔风险占比、保证金占用、软提示。含纪律线、保证金上限、风格预算。

**【交叉核对 · 差异清单】**（描述性，不裁决）：
- 止损宽度比：窄的一方标注「更易被日内噪声扫掉」
- 计划手数是否落在评级 1%~2% 倒推区间内
- 分歧度 >55% 时给出「≤半仓」的折半手数
- 方向不一致时单列 ⚠
- 计划侧 >3% 风险 / >30% 保证金 / 软提示

## 口径提醒（必须知道）

1. **两侧 ATR 本就不同**：评级侧 Wilder14，`plan` 侧引擎自己的 ATR 体系。`--atr` 覆盖时只改「评级显示的 ATR 值」，`scores/total/adx` 仍是 `analyze` 原生结果，屏幕会明确标注。
2. **细节层互不解释/证伪**：口径清单见 `ni.py caliber --do show`，同日并排见 `--do compare`。
3. **交叉验证不是信号验证**：不显著只展示、不进评级；先验后接。

## 红线

- 不动 `term/` / `hist/` / `receipt*` / `data/history/`
- 不跑 `fund --do verify` / `receipt-verify` 时改阈值
- 日更照常跑
- 落盘只在 `--save` 时写 `data/crosscheck/`

## 验证记录（沙盒）

- `test_crosscheck.py` **77/77**（根目录与完整工程副本各跑一次，数字一致）
- 命令级实跑：`ni.py crosscheck --help`、默认单风格、多风格 + `--save` 全通
- 既有用例不受影响：本轮未改 `technicals.py` / `tech_ext.py` / `engine.py`
- 沙盒工程副本日线截止约 2026-10，**精确数值以本机（日线到 12-25）为准**；错配输入会让评级侧参考止损异常宽，不是公式错误
