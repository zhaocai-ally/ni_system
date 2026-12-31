# 天勤免费账号 · 订阅能力清单

> 由 `tq_probe.py` 生成。**文档列了支持 ≠ 当前账号能用**，两者分开写，避免拿文档当实测。

## 本次探测

**尚未联网实测。** 在本机执行：

```bash
python tq_probe.py --save
```

沙盒环境 tqsdk 未安装且信易域名返回 403，无法代为实测；`--offline` 只验证脚本逻辑。

## 文档已确认（权威来源，不需要实测）

| 能力 | 依据 | 来源 |
|---|---|---|
| 免费版全部期货实时行情 | TqSdk 文档：免费账户可查看期货、商品期权、中金所股指期权实时行情 | https://doc.shinnytech.com/tqsdk/latest/usage/mddatas.html |
| 跨期组合代码 SP / SPD | 文档合约代码示例给出 DCE.SP / CZCE.SPD / SHFE.SP 三种写法 | https://doc.shinnytech.com/tqsdk/latest/usage/mddatas.html |
| SSWE 上期所仓单 | 文档交易所代码表含 SSWE，示例 SSWE.CUH | https://doc.shinnytech.com/tqsdk2/latest/usage/mddatas.html |
| DataDownloader 属专业版 | 专业版文档明确列为专业版功能 | https://doc.shinnytech.com/tqsdk/master/profession.html |
| EDB 非价量数据属专业版 | 专业版文档：库存/交割/现货/宏观需 EDB 服务 | https://doc.shinnytech.com/tqsdk/master/profession.html |
| query_edb_data 需专业版 3.9.0+ | 快期官方文章说明接口与版本要求 | https://mp.weixin.qq.com/s?__biz=MzAwNTc0MzcwOA==&mid=2648161438 |
| SHFE 仓单/库存/排名会员 API | 上期所会员服务 API 规范 v1.7 列出 query-daily-warehouse-stocks 等接口 | https://www.shfe.com.cn/ |
| 四所每日公布前20会员持仓排名 | 上期所/郑商所/中金所官网页面可直接读 | https://www.shfe.cn/reports/tradedata/dailyandweeklydata/ |

## 必须本机实测（文档不能替代）

1. 当前账号能否订阅 SSWE.CUH（文档有代码，不等于账号有权限）
2. 当前账号能否订阅 DCE.SP / CZCE.SPD / SHFE.SP 组合合约
3. 组合 quote 的 last_price / expire_datetime / volume_multiple 字段是否齐全
4. query_quotes 能否按品种列出全部月份合约（决定期限结构能否自动化）
5. 免费版 get_kline_serial 实际可拿多少根、是否覆盖多合约
6. 仓单/现货 quote 是否随日更推送，还是只有静态快照
7. 免费网关 wss://free-api.shinnytech.com 是否放行上述订阅

## 探测结果怎么决定接什么

| 结果 | 动作 |
|---|---|
| `query_quotes` OK 且组合 SP OK | P0 期限结构可全自动：按品种列月份合约 → 选近/远月 → 算展期收益率 |
| `query_quotes` 不可用，单腿 OK | 降级：用 `data/contracts.json` 里的合约列表手工/半自动快照 |
| `SSWE.CUH` DENIED | P1 仓单改走交易所官网公开页面，不依赖天勤 |
| 全部 DENIED / 403 | 免费网关不放行，先跑 `tq.py doctor` 查账号与试用状态 |
| `DataDownloader` NOT_SUPPORTED | 免费版无多合约历史，**回测序列只能从今天起逐日累积** |

## 铁律

- 任何新因子先过 `fund verify` 的样本外 + 多重检验，不显著就**只展示、不进评级**。
- 攒够 200 根之前不做 IC 结论。`fund verify` 会在样本不足时直接拒绝下结论。
- 快照一律带 `available_date`，按公布日对齐；不按 `trade_date` 直接 join（未来函数）。

