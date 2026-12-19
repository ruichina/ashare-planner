# A股选股与交易计划追踪插件（ashare-planner）

本地客户端 / 微服务架构的 A 股选股、交易计划与盘后追踪工具：多源行情采集（腾讯 / 新浪，稳定优先）→ **v2 主线龙头选股（市场环境 → 主线板块 → 龙头相对强度 → 趋势阶段 → 量价行为 → 风险收益）** → 生成《单票交易计划表》→ SQLite 持久化 → 盘后自动追踪提醒与模拟收益统计 → **四策略历史回测验证**。

## 〇、v2 策略升级说明（研发初始版，待回测校准，非盈利承诺）

> 本轮将选股从“单纯量价突破”升级为“市场环境 → 主线板块 → 龙头相对强度 → 趋势阶段 → 量价资金行为 → 风险收益”的六层筛选。旧版 `volume_price_breakout` 保留为基线策略（回测策略A），`config.yaml -> screener.active_strategy` 可随时切回。

| 层 | 数据来源（仅腾讯/新浪） | 规则（默认阈值，见 `screener.strategies.mainline_leader_v2`） | 评分权重 |
|---|---|---|---|
| ① 市场环境 | 腾讯指数实时行情（上证/深成指/沪深300/创业板指）+ 日K均线；新浪全市场快照广度 | 基准指数须站上 MA20；全市场上涨家数占比 ≥35%、涨跌比 ≥0.7、涨停 ≥15、跌停 ≤60 或占比 ≤1%；任一不满足 → 禁止做多、总仓位上限 0% | 15 |
| ② 主线板块 | 腾讯行业排行榜 `proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank?board_code=hy&sort_type=price&direct=down&offset=0&count=40&board_type=hy`（申万一级 31 个行业：当日/5/20/60日涨幅、主力净流入及5日、涨跌家数、领涨股） | 综合强度前 8；当日涨幅 ≥0、5日 ≥-1%、20日相对沪深300 ≥0、板块内上涨占比 ≥45%、当日与5日主力净流入均为正（资金持续性）；数据缺失 → 不入可执行名单 | 20 |
| ③ 龙头相对强度 | 本地行业成分映射（新浪行业成分→申万一级）+ 候选池内行业排名分位 | 相对沪深300加权超额 ≥0、相对所属行业超额 ≥0、行业内强度分位 ≥80% | 20 |
| ④ 趋势阶段 | 腾讯前复权日K（必须 `adjust=qfq`） | 收盘 > MA20 且 > MA60、MA5≥MA10≥MA20；MA20 5日斜率 ≥+0.05%/日、MA60 10日斜率 ≥-0.02%/日；识别 **上涨初期 / 主升浪突破 / 突破回踩 / 加速期 / 衰竭期**：突破=放量站上 20 日箱体压力（箱体振幅≤18%、量比≥1.8）；回踩=突破后 8 日内缩量回踩突破位/MA10 企稳；衰竭=偏离 MA20 >12% 或 20 日涨幅 >45% / 60 日 >120%、近 5 日疑似派发 ≥1 天、长上影、量价背离 → 剔除；加速期综合分打 0.45 折 | 20 |
| ⑤ 量价资金行为 | 同上 | 量比（vs 20 日均量）1.2–6、突破日 ≥1.8、回踩日 ≤0.85；收盘位于日内振幅 ≥55% 位置；上影线/实体 ≤2.2；派发日（放量滞涨/长上影）≤1；量价背离检测 | 15 |
| ⑥ 风险收益 | 同上（ATR14、结构支撑） | 止损 = min(结构支撑, 买入价 − 2.2×ATR)，止损幅度 ≤9%；第一目标 +12%（可调），盈亏比 ≥2:1；按保守胜率 40% 估算期望收益 ≥0 | 10 |
| 硬门槛（不加分） | — | 成交额 ≥1 亿、流通市值 ≥20 亿、换手 1.5%–20%、当日涨幅 ≤9.8%（不追涨停）、长上影派发嫌疑剔除；**行情过期（stale）禁止生成新买入信号**；**日K复权口径非 qfq 不生成可执行计划**；市场禁止做多时只输出“研究用观察名单”（`watch_only=True`，不建计划、不分配仓位） | — |

- **动态风控计划（v2）**：交易计划由 `trade_planner._build_plan_v2` 生成——三状态买点「01 突破买入（试仓 30%）/ 02 回踩买入（加仓）/ 03 二次突破买入（加仓）」，回踩与二次突破按实际结构位定价而非机械按涨幅加仓；仓位由风险预算反推 `仓位% = 允许亏损金额(总资金×1.25%) ÷ 每股风险 ÷ 总资金`，再受单票 25%、均分、现金底线约束；**加仓后按实际成交均价联动重算最大亏损**；新增**组合总风险预算** `portfolio_max_loss_pct=3%`（已有活跃计划占用风险后，新计划按剩余预算压缩或列入观察）。
- **每日空仓纪律**：2026-12-18 实测——上证 +0.10% 站上 MA20，但全市场上涨仅 1631/3725（29%，低于 35%）、涨跌比 0.44（低于 0.7），v2 判定 `weak` → **今日禁止新开仓、可执行计划 0 只**；同时输出研究用观察名单 1 只（600428 中远海特，评分 65.4，主升浪突破，仅跟踪）。界面与命令行均明确显示空仓原因。
- **历史验证（回测模块）**：`backtest.py` 支持四套对照策略 A 原版量价突破 / B 趋势启动 / C 主线龙头 / D 突破后回踩，统一资金、费率、滑点、T+1、涨跌停与追高上限；输出胜率、平均盈亏、盈亏比、盈利因子、最大回撤、年化、换手费用、5/10/20 日前向收益、评分分组收益（≥80 / 70–80 / 60–70 / <60）与时间顺序滚动验证。详见下方「历史回测」章节。

### 历史回测（首次运行结果，仅作研发对照，不构成实盘依据）

```powershell
.\.venv\Scripts\python.exe backtest.py fetch --limit 150 --count 250   # 抓取腾讯前复权日K到 data/backtest/history.sqlite3
.\.venv\Scripts\python.exe backtest.py run --hold 20 --folds 3        # 四策略对照 + 评分分组 + 3 折滚动验证
.\.venv\Scripts\python.exe backtest.py status
```

本次样本：130 只主板股票（按申万行业分散、成交额靠前抽样）、263 个交易日（2025-11-20 ~ 2026-12-18），最长持有 20 日。报告：`data/exports/backtest/backtest_latest.md`。

| 策略 | 平仓笔数 | 胜率 | 平均盈利 | 平均亏损 | 盈亏比 | 盈利因子 | 总收益 | 最大回撤 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A 原版量价突破（基准） | 98 | 37.76% | 626.57 | -863.52 | 0.73 | 0.44 | -29.19% | 34.33% |
| B 趋势启动 | 41 | 39.02% | 558.94 | -868.11 | 0.64 | 0.41 | -12.33% | 13.99% |
| C 主线龙头 | 129 | 38.76% | 640.90 | -912.51 | 0.70 | 0.44 | -40.88% | 41.80% |
| D 突破后回踩 | 39 | 46.15% | 664.31 | -916.15 | 0.73 | 0.62 | -7.81% | 14.65% |

**诚实结论（重要）**：
- 在本次小样本、该市场区间内，四套策略均为负收益；D 类回踩相对最好（回撤最小），B 次之，A/C 更差；**没有任何一套已被证明具有稳定正收益**。
- 策略C（主线龙头）信号前向收益：5 日 -1.11%（t=-2.90）、10 日 -2.27%（t=-4.75）、20 日 +0.35%（t=0.43）；**评分越高短期表现反而越差**（≥80 分组 5/10/20 日均值为负且低于 70–80 分组）——说明当前评分体系尚未通过“80 分以上显著优于 70 分以下”的检验，权重与阈值需要重新设计并用更大样本复核。
- 回测的已知局限：只有 130 只股票、263 个交易日；免费接口无法还原历史时点的 ST/退市/停牌状态与当时全市场股票池，存在幸存者偏差与样本期偏差；行业分类用当前映射回推历史；策略A/B/D 的触发价与追高上限为简化处理。因此该结果只能用于研发对照，不能作为实盘盈利预期。
- 命令行：`python main.py --action regime` 可单独查看 v2 市场环境与行业强度榜；`--action screen` 已切换为 v2 策略；`--action track/test/status` 不变。
- 已知待办：全市场“站上 MA20 股票比例 / 创 20 日新高新低家数”需要全市场历史日K才能精确计算，当前以指数趋势一致性 + 快照涨跌家数/涨跌停/成交额替代；板块资金持续性目前用腾讯行业榜当日与 5 日主力净流入近似；行业分类映射为粗粒度（新浪 49 行业 → 申万 31 行业）。

> **免责声明**：本项目仅用于个人研究与模拟追踪，不构成任何投资建议。免费行情接口存在延迟、限流与字段变更风险，实盘决策请以券商行情为准。默认只做模拟追踪，不自动下单。

### V2.2 算法重构与回测对齐（2026-12-19）

> 针对“追高滞后、高分跑输低分、回测与实盘割裂”三处痛点，按 大盘择时 → 板块/选股评分 → 交易计划风控 → 回测对齐与 IC 的顺序改造；全部为研发参数，需更大样本复核，不构成盈利承诺。

| 模块 | 改动（代码位置） |
|---|---|
| 大盘择时 | `screener/market_context.py`：新增 `volume_ratio_5d`（全市场成交额 / 过去 5 日均额，<0.90 缩量则 `bull→range` 且禁止追高）、`broken_board_rate`（炸板率 >0.35 强制低吸）、`force_dip_only`（缩量 / 炸板潮 / 市场分 <60 或上涨占比 <45% 时全局禁止 breakout，仅允许回踩低吸） |
| 板块去滞后 | `market_context.load_industries / sector_status`：取消“主力资金持续净流入”硬门槛（降级为 `strength_score` 加分项）；新增 `amount_share_slope`（今日成交额占比 / 5 日均值占比，1.0~1.5 满分）；`overheated`（上涨占比 >0.85 且连续 2 日涨幅榜前 3 → 次日禁止该板块 breakout） |
| 选股评分 | `screener/mainline_leader.py`：形态分 `pullback 100 > early 85 > breakout 60`；`_rs_inverted_u` 倒 U 型 RS（分位 0.65~0.85 满分，>0.90 梯度扣分，`ret20 > 35%` 过热惩罚，超额加分封顶 ±10）；`v2_analysis.is_first_breakout` 仅首次平台突破（近 30 日无涨停且无 >7% 大阳线）才允许 breakout；修复 `target_price / resistances / distance_ma20_pct` 未透传给 TradePlanner 的缺陷 |
| 交易计划/追踪 | `trade_planner/planner.py` + `tracker/simulator.py`：隔夜高开过滤（次日开盘涨幅 >2.5% 作废 breakout 追高触发价，转观察）；ATR 自适应移动止盈 `clamp(1.2×ATR%, 4%, 8%)`（浮盈 ≥15% 后收紧至 `max(3%, dd−1.5%)`） |
| 回测对齐 | `backtest/engine.py::_run_v2_plans`：直接执行 TradePlanner v2 计划（触发价 / 低吸区间 / 止损 / 真实阻力分批止盈 / 隔夜高开过滤 / 持仓加仓 / 时间止损），T+1、涨停不追、跳空按开盘价、佣金万 2.5 + 过户费 + 印花税 + 滑点；`backtest/v2_backtest.py` 逐日重建市场/行业上下文（无未来函数）；`backtest/v2_legacy.py` 为 V2.1 旧评分口径只读参照 |
| 因子检验 | `backtest/metrics.py::factor_ic_analysis / spearman_ic`：六个子维度（market/sector/rs/pattern/vp/rr）与 T+5 / T+10 超额收益的 Rank IC 及高−低分组差；`backtest/runner.py` 默认把策略 E 纳入回测并在 Markdown 报告输出 IC 表 |

**回测对照命令**（报告输出到 `data/exports/backtest/v22_compare.md` / `v22_compare.json`，约 20 分钟）：

```powershell
.\.venv\Scripts\python.exe scripts\run_v22_compare.py            # BEFORE(V2.1) / AFTER(V2.2) / LIVE_STRICT / 宽松口径因子检验
.\.venv\Scripts\python.exe scripts\run_v22_compare.py --quick    # 只跑 BEFORE/AFTER 默认校准
.\.venv\Scripts\python.exe backtest.py run --hold 20 --folds 3   # 五策略（A/B/C/D + 策略E）报告 backtest_latest.md
```

**结果摘要（本地历史库 130 只 / 263 个交易日 / 2025-11-20 ~ 2026-12-18，详细表见报告）**：

- 实盘原门槛（未校准，仅诊断）：BEFORE/AFTER 均 0 个可执行计划——130 只样本上真实阻力位距现价太近（盈亏比中位数约 0.16），`真实盈亏比≥1.5/2.0`、`期望收益≥0` 几乎无样本可通过。
- 默认校准口径（BEFORE/AFTER 同一套门槛：rr≥0.25、EV≥−5%、止损≤15%、评分≥45）：BEFORE 候选 3 条 / 平仓 1 笔 / 胜率 100% / 收益 +0.62% / 回撤 0.35%；AFTER 候选 5 条 / 平仓 3 笔 / 胜率 33.33% / 收益 +0.03% / 回撤 0.94%。样本仅个位数，**不能据此判断新旧评分孰优**，只能验证“计划→成交→费用/T+1/止损止盈”链路已打通。
- 研究用宽松口径（仅用于扩大因子检验样本，BEFORE/AFTER 相同）：BEFORE 18 条候选 / 5 笔平仓 / 胜率 20% / 收益 −1.01%；AFTER 27 条 / 8 笔 / 胜率 12.5% / 收益 −1.94%。因子 Rank IC（5 日 → 10 日，BEFORE→AFTER）：sector +0.24→+0.34、+0.23→+0.44；rr +0.32→+0.41、+0.24→+0.21；market −0.23→−0.20、−0.03→−0.03；rs +0.28→−0.38、−0.02→−0.44；pattern +0.00→−0.18、−0.54→−0.46；vp −0.21→−0.01、+0.17→+0.08。
- **诚实结论**：新口径下板块与风险收益因子 IC 为正，但相对强度与形态因子 IC 仍为负、量价接近 0；样本量只有十几到二十几条，单期 IC 波动很大。**“高分跑输低分”并未被证明已彻底扭转**，需要在全市场股票池、多年数据上重新验证；回测对照代码与口径已固化，可复用。

## 一、快速开始

环境：Windows + Python 3.12。本机 PATH 中没有可用的 `python` 命令，以下用项目内 `.venv`（已安装 PyYAML / requests / pandas / numpy / pytest 并已可编辑安装本项目）；如在新机器部署：

```powershell
cd F:\选股
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -e . --no-deps
```

> 提示：若 `pip` 因系统 TEMP 目录权限报错，可先把 `$env:TEMP`、`$env:TMP` 指向一个有写权限的目录再安装。`requirements.txt` 为纯 ASCII，避免中文 Windows 下 pip 以 GBK 解码 UTF-8 注释失败。`APScheduler / fastapi / uvicorn / responses / ruff` 为第四步可选的调度/UI/开发依赖，当前主流程不依赖它们。

### 日常启动命令

```powershell
# 1) 交互菜单（推荐日常使用）
.\.venv\Scripts\python.exe main.py

# 2) 直接执行单项（脚本/定时任务）
.\.venv\Scripts\python.exe main.py --action screen    # 今日选股与生成计划
.\.venv\Scripts\python.exe main.py --action track     # 盘后持仓追踪复盘
.\.venv\Scripts\python.exe main.py --action test      # 测试数据源连通性
.\.venv\Scripts\python.exe main.py --action status    # 查看计划与模拟账户

# 常用可选参数
#   --date 2026-12-17    指定交易日（默认今天）
#   --no-cache           忽略缓存强制真实请求
#   --no-sector          选股时跳过板块深度数据（东财深度接口限流时使用）
#   --no-color           关闭控制台颜色（重定向到文件时建议加上）
#   --simulate-outage    演练东财日K/资金流故障，验证自动降级到腾讯/新浪
#   --config PATH        指定其他配置文件

# 3) 单元测试（43 项，离线可跑）
.\.venv\Scripts\python.exe -m pytest tests -q

# 4) 第二步独立真实验收脚本
.\.venv\Scripts\python.exe test_fetcher.py --simulate-outage --no-cache
```

交互菜单：

```text
  1) 今日选股与生成计划     —— 全市场过滤 → 量价趋势选股 → 交易计划 → 落库
  2) 盘后持仓追踪复盘       —— 拉取最新价 → 触发买入/止损/止盈提醒 → 模拟收益统计
  3) 测试数据源连通性       —— 腾讯 / 新浪 / 东财 / 指数 / 全市场快照
  4) 查看计划与模拟账户概况
  0) 退出
```

## 二、一次完整流程做了什么

1. **盘前/盘后选股（`--action screen`）**
   - 全市场快照：新浪分页接口 `Market_Center.getHQNodeData`（约 56 页、5581 只；失败切东财 clist，再退本地快照 `data/cache/market_snapshot.json`）。
   - 股票池过滤（`config.yaml -> universe`）：剔除 ST/*ST/退市整理（名称含 ST/退/退市）、停牌、北交所、科创板、创业板（开关可改）、股价区间外标的。
   - 量价硬性预筛（`screener.strategies.volume_price_breakout`）：涨幅 1%–9.5%、换手 3%–15%、成交额 ≥1 亿、流通市值 ≥20 亿，把全市场收敛到约 160 只再拉日K。
   - 日K指标：东财前复权日K（失败自动切腾讯/新浪）计算 MA5/10/20/60、量比（当日量/前5日均量）、连续站上 MA20 天数、阶段高低点。
   - 策略规则：站稳 MA20（偏离 ≤15%）、MA5≥MA10≥MA20 多头排列、最近 ≥3 日收盘站上 MA20；当日量比 1.5–5；换手活跃；所属行业板块涨幅 ≥0.5%（板块榜不可用时按个股所属板块 slist 涨幅判定；深度数据完全缺失时降级放行且板块得分记 0 并告警）；五维评分（趋势 0.30 / 量价 0.30 / 换手 0.15 / 板块 0.15 / 流动性 0.10）≥60 分，按分数降序取前 20。
   - 大盘环境：上证指数（`sh000001`）日K 计算 MA5/MA20 → `risk_on`（总仓上限 80%）/ `reduce`（跌破 MA20 降至 30%）/ `empty`（同时跌破 MA5 或低于 MA20 超 3% 强制空仓）/ `unknown`（数据缺失禁止新开仓）。
   - 交易计划（`trade_planner`）：对每只候选生成《单票交易计划表》——触发价 = max(近20日压力位×(1+0.3%), 现价)，买入区间 [触发价, 触发价×(1+3%)]，3:4:3 分批点位；止损取固定 -5% 与 MA20 支撑较高者（MA20 过近则退回固定比例，MA20 仍作收盘破位离场条件）；分批止盈 +8%/+15%/+25% 对应减仓 30%/40%/30%，若某档盈亏比 <2:1 自动上调目标价至 2:1；浮盈 8% 启动 5% 移动回撤、15% 后收紧至 3%；仓位取 min(单票 25%, 风险预算仓位, 大盘允许仓位/5, 单板块 40%)，单日最多新开 2 只，超出者保留计划但列为观察不占资金。
   - 落库：`data/db/stock_planner.sqlite3`（候选、计划）；导出 `data/exports/reports/daily_plan_YYYY-MM-DD.md`、`candidates_*.csv`、`plans_*.csv`。

2. **盘后追踪复盘（`--action track`）**
   - 读取所有活跃计划，批量拉取最新价（腾讯主源，失败新浪/东财兜底）。
   - 逐只对比计划点位（按收盘价判定）：
     - 观察中：收盘 ≥ 触发价且 ≤ 追高上沿 → **【触发买入】**（买入第一批；后续交易日价格达到二/三批点位且在追高区间内自动加仓）；高于追高上沿 → 不追高，继续观察；观察档（未分配仓位）只提示不建仓。
     - 持仓中：收盘 ≤ 硬止损价 → **【触发止损警报】**全部清仓；浮盈 ≥8% 后从最高价回撤 5%（≥15% 后收紧为 3%）→ **【触发止盈】**（移动止盈）；未止盈前收盘跌破 MA20 → **【触发止损警报】**清仓；收盘达到止盈目标价 → **【触发止盈】**按计划比例减仓，最后一批清仓剩余全部。
     - 费用：佣金双边万 2.5（最低 5 元）、过户费双边十万分之一、印花税卖出万 5、滑点 5bp（买入上浮/卖出下调）。
   - 统计：累计模拟胜率（按已清仓计划，净盈亏 >0 为胜）、累计收益率、已实现/浮动盈亏、盈亏比；逐日记录权益曲线。
   - 输出：控制台高亮（【触发买入】亮绿、\u3010触发止损警报\u3011亮红、\u3010触发止盈\u3011亮黄），并写入 `data/exports/reports/daily_track_YYYY-MM-DD.md` 与 `data/exports/alerts/alerts_YYYY-MM-DD.json`。同一计划同一天重复运行幂等，不重复成交。

3. **数据源连通性（`--action test`）**：实测腾讯/新浪/东财实时行情、东财/腾讯/新浪日K、东财资金流、东财所属板块、东财行业板块榜、上证指数日K、全市场快照。

## 三、配置修改方法（`config.yaml`）

直接编辑 `config.yaml` 保存即可，下次运行生效；所有百分比字段按“百分数”填写（5.0 = 5%）。常用项：

| 想改什么 | 配置位置 |
|---|---|
| 总资金 / 单票上限 / 总仓上限 / 持仓数 / 单日新开 | `trade_planner.total_capital`、`risk_limits.max_single_position_pct`、`max_total_position_pct`、`max_holdings`、`max_new_positions_per_day` |
| 建仓触发方式与分批 | `trade_planner.entry.trigger_type`（breakout/pullback）、`breakout_buffer_pct`、`chase_limit_pct`、`batch_ratios`、`batch_price_premium_pct`、`pullback_support_ma` |
| 止损与移动止盈 | `trade_planner.stop_loss.hard_stop_pct`、`use_support_break`、`support_break_ma`、`min_stop_distance_pct`、`max_loss_per_trade_pct`、`trailing_stop.*` |
| 分批止盈与最低盈亏比 | `trade_planner.take_profit.batches`（gain_pct/reduce_ratio）、`min_risk_reward_ratio`、`risk_reward_ratio_target` |
| 大盘过滤 | `trade_planner.market_filter.benchmark_code`、`ma_period`、`below_ma_action`、`below_ma_max_total_position_pct`、`below_ma_ma5_action`、`deep_below_ma_pct`、`data_missing_action` |
| 选股阈值与权重 | `screener.strategies.volume_price_breakout.*`：`min_above_ma20_pct`、`max_distance_from_ma20_pct`、`require_ma_alignment`、`min_days_above_ma20`、`min_change_pct`、`max_change_pct`、`volume_ratio_min/max`、`turnover_rate_min/max`、`sector_effect.min_sector_change_pct`、`allow_missing_data`、`min_amount_yuan`、`min_float_market_cap`、`min_score`、`max_candidates`、`weights` |
| 股票池过滤开关 | `universe.exclude_st`、`exclude_bse`、`exclude_star_market`、`exclude_chinext`、`min_listing_price`、`max_listing_price`、`include_markets` |
| 数据源优先级与延时 | `data_sources.quote_priority`（tencent→sina→eastmoney）、`history_priority`（eastmoney→tencent→sina）、`request.delay_seconds/delay_jitter_seconds/max_retries_per_source/backoff_*`、`circuit_breaker.*` |
| 缓存 TTL | `data_sources.cache.ttl_seconds.quote/stock_list/history_daily/fund_flow/sector/...` |
| 模拟交易费用 | `tracker.simulation.initial_capital/commission_rate/min_commission_yuan/stamp_duty_rate/transfer_fee_rate/slippage_bps` |
| 报告输出目录 | `tracker.review.export_dir` |

修改后自检：`.\.venv\Scripts\python.exe -m pytest tests\test_config.py -q`（部分阈值需保持合理关系，如 `turnover_rate_min < max`、分批比例合计为 1、止盈盈亏比 ≥ 2）。

## 四、目录结构

```text
F:\选股\
├─ main.py                       # 主程序入口：交互菜单 + --action screen/track/test/status
├─ build_exe.ps1                 # PyInstaller 打包脚本（产物在 dist\ASharePlanner\）
├─ test_fetcher.py               # 第二步独立验收脚本（真实行情 + 故障演练）
├─ config.yaml                   # 默认配置（数据源、选股、仓位、止盈止损、追踪、输出）
├─ requirements.txt / requirements-dev.txt / pyproject.toml
├─ README.md
├─ data/                         # 运行时数据（git 忽略）
│   ├─ cache/                    # 行情/日K/全市场快照缓存（JSON，带 TTL）
│   ├─ db/stock_planner.sqlite3  # 选股结果、交易计划、事件、持仓、成交、权益曲线
│   └─ exports/reports|alerts/   # 每日计划报告、追踪复盘、告警 JSON、CSV
├─ logs/stock_planner.log
├─ tests/
│   ├─ test_config.py            # 配置校验（8）
│   ├─ test_data_fetcher.py      # 采集/容错/缓存/主备（17）
│   ├─ test_screener_planner.py  # 选股引擎/交易计划/大盘过滤（9）
│   └─ test_tracker_storage.py   # SQLite/模拟交易状态机/胜率统计/高亮输出（9）
└─ src/ashare_planner/
   ├─ config.py / models.py / cli.py
   ├─ service.py                 # AppService：串联选股→计划→落库→导出→追踪
   ├─ data_fetcher/              # base / http_client / cache / tencent / sina / eastmoney / indicators / cleaner / manager
   ├─ screener/                  # base / indicators / volume_price_breakout / engine
   ├─ trade_planner/             # models / market_regime / planner
   ├─ tracker/                   # base(PlanTracker) / simulator(PaperTrader)
   ├─ storage/db.py              # SQLite Storage
   ├─ notifier/、ui/             # 预留（当前通知由 tracker 直接输出控制台/Markdown/JSON）
```

## 四点五、桌面窗体界面与 EXE 打包（免 Python 环境运行，无黑窗）

### 界面说明（Tkinter 自绘深色主题，单一青色强调色）

默认启动即进入**桌面窗体**，不再出现黑色控制台窗口。布局：自绘标题栏（可拖动/双击最大化/最小化/关闭）+ 左侧导航 + 右侧内容区 + 底部状态栏。七个页面：

| 页面 | 内容 |
|---|---|
| 市场概览 | 模拟账户总权益/收益率/胜率/大盘环境/活跃计划 5 张指标卡；今日计划速览表；大盘均线依据（上证收盘、MA5、MA20、允许仓位）；运行日志 |
| 今日选股 | 交易日与选项（忽略缓存/跳过板块/故障演练）→「开始选股」后台执行；筛选漏斗；候选表（评分、评级、板块、换手、量比、成交额、MA20）；点击行查看五维得分与入选理由 |
| 交易计划 | 活跃计划一览（触发价、买入区间、止损、三档目标、盈亏比、建议仓位、计划股数）；下方显示所选标的的《单票交易计划表》全文；可导出 Markdown |
| 模拟持仓 | 现金/市值/已实现/浮动/总权益指标卡；持仓状态表（含移动止盈线）；模拟成交流水；模拟收益曲线（Canvas 自绘） |
| 复盘报告 | 当日提醒高亮（买入青色 / 止损红色 / 止盈黄色）；历史报告下拉切换；Markdown 报告渲染；打开报告目录 |
| 数据源 | 「开始测试」逐项显示腾讯/新浪/东财/指数/全市场快照连通性与耗时 |
| 设置 | 资金风控、建仓止损止盈、大盘过滤、选股阈值、股票池、请求缓存等 43 项可编辑；保存前校验并备份为 `config.yaml.bak`；**保存后立即热更新生效**：服务组件（数据源/选股/计划/追踪）按新配置重建，首页指标卡、交易计划、模拟持仓同步刷新，无需重启。新增「模拟账户初始资金」项（`tracker.simulation.initial_capital`）：尚无持仓/成交记录时保存即重置模拟账户基准资金，已有记录时保留原账户并提示。 |

### 模拟持仓手动录入（模拟持仓页右上角「手动录入持仓」）

- 弹窗为标准原生窗口（带系统边框/关闭按钮，确保 Windows 下键盘焦点与输入正常）：填写股票代码（6 位，输入后自动从候选/计划带出名称）、名称（可留空）、持股数（100 股整数倍）、成本价、最新价（可留空=成本价）、止损价（默认成本价×0.95）、止盈价（默认成本价×1.08）、备注；`Enter` 确认、`Esc` 取消；非法输入（非数字等）在弹窗内提示不崩溃。
- 录入规则：按“成本价×股数 + 佣金/过户费（买入不收印花税）”从模拟现金扣款，现金不足或股数/价格非法会明确报错；同一代码已有持仓时自动合并加仓（加权平均成本、累加股数）；成交流水记录“手动录入持仓”。
- 手动持仓纳入盘后追踪：收盘 ≤ 止损价 →【触发止损警报】清仓；收盘 ≥ 止盈价 →【触发止盈】清仓；浮盈达标后按移动止盈回撤规则触发止盈；不做自动加仓与 MA20 破位判断（无计划）。
- 在「模拟持仓」表双击“手动持仓”行可编辑最新价/止损/止盈，或删除该手动持仓（按最新价退回现金，买入费用不返还）；计划自动生成的持仓不可手动编辑。
- **最新价自动更新**：录入/编辑后立即在后台拉取实时行情（腾讯主源、新浪兜底），刷新持仓表“最新价/市值/浮动盈亏”、首页总权益与收益曲线；名称缺失时自动补全（如只填 002268 会显示“电科网安”）；「刷新最新价」按钮可随时强制重新拉取；进入模拟持仓页时若价格超过 60 秒未更新也会自动刷新；已按收盘价追踪过的持仓不重复拉实时价。价格旁会显示“持仓最新价更新时间：…（来源：tencent/sina）”。
- 录入后首页「模拟账户总权益/现金/持仓数」与模拟持仓页指标卡、收益曲线立即更新。

耗时操作（选股、追踪、数据源测试）在后台线程运行，界面不冻结；异常统一记录到界面日志与 `ui_crash.log`，不会闪退。

### 启动方式

```powershell
# 源码运行（默认窗体；需要控制台模式时加 --cli 或 --action）
.\.venv\Scripts\python.exe main.py                       # 窗体界面
.\.venv\Scripts\python.exe main.py --cli                 # 文字交互菜单（旧版控制台）
.\.venv\Scripts\python.exe main.py --action status       # 命令行直出
```

```powershell
# 重新打包（首次会自动安装 PyInstaller 到 .venv）
.\build_exe.ps1
```

| 产物 | 路径 | 说明 |
|---|---|---|
| 窗体版（主程序） | `dist\ASharePlanner.exe` | PyInstaller onefile **--windowed**，约 37.2 MB，双击只出现桌面窗体、无黑窗 |
| 命令行版（可选） | `dist\ASharePlanner-cli.exe` | onefile --console，给脚本/定时任务使用，支持 `--action screen|track|test|status` |
| 分发包 | `dist\ASharePlanner-onefile-Windows-x64.zip` | 内含上面两个 exe，约 73.6 MB |

- 两个 exe 都是单文件、无需附带 `_internal` 或 DLL；解压到普通可写目录双击即可。`config.yaml` 首次运行自动释放到 exe 旁边，数据/日志在 exe 同级 `data\`、`logs\`（不可写时回退 `%LOCALAPPDATA%\ASharePlanner`）。
- 若在终端里手动运行窗体版并需要看日志，重定向输出到文件即可（UTF-8）；日常直接双击即可。
- 旧版 onedir 与无窗体的旧 exe 已移除，请使用本次产物。

## 五、数据源与容错要点（仅腾讯 + 新浪，稳定优先）

东方财富接口实测频繁被限流/断连（`push2his` 日K、`clist` 行业板块榜、`stock/get` 均出现 `RemoteDisconnected`），已**从主流程移除**：`config.yaml` 中 `data_sources.eastmoney.enabled: false`，各优先级列表只保留腾讯与新浪；东方财富的源码与封装仍保留（含 `ulist.np` 批量行情、龙虎榜），如需可自行把 `enabled` 改回 `true` 并加入优先级。

| 用途 | 主源 | 备源 / 说明 |
|---|---|---|
| 实时行情（批量） | **腾讯** `qt.gtimg.cn/q=sh600519,sz000001`（GBK、`~` 88 段） | 新浪 `hq.sinajs.cn/list=...`（GB18030，必须带 `Referer: https://sina.com.cn`） |
| 个股日K | **腾讯** `proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param=sh600519,day,,,120,qfq`（前复权 `qfqday`） | 新浪 `quotes.sina.cn/.../CN_MarketDataService.getKLineData?symbol=sh600519&scale=240&ma=no&datalen=120`（不复权，量股→手，用于兜底计算均线） |
| 上证指数日K | 腾讯指数日K（`data.sh000001.day`） | 东财 → 新浪（指数不复权） |
| 全市场快照 | **新浪** `vip.stock.finance.sina.com.cn/.../Market_Center.getHQNodeData`（56 页 × 100 只，含换手率/成交额/流通市值） | 本地最近一次成功快照 `data/cache/market_snapshot.json` |
| 资金流向 | **新浪** `MoneyFlow.ssl_qsfx_lscjfb?page=1&num=5&sort=opendate&asc=0&daima=sh600519` | 字段：`r0_net` 超大单净流入（映射为主力净流入）、`r1_net` 大单、`r2_net` 中单、`r3_net` 小单、`netamount` 合计、`ratioamount` 净流入率 |
| 行业板块行情榜 | **新浪** `vip.stock.finance.sina.com.cn/q/view/newSinaHy.php`（49 个行业，含涨幅、成分股数、领涨股） | 缓存 TTL 300s |
| 个股所属行业 | **新浪** 行业成分股映射（49 个行业全量成分并集，`getHQNodeData?node=new_xxx`，7 天缓存） | 缺失时回退新浪 F10 `vCI_CorpOtherInfo/stockid/600519/menu_num/2.phtml` 的“所属行业板块”（申万分类）+ 行业涨幅榜匹配 |

- **容错**：UA 轮换、请求前随机抖动、批次冷却、指数退避重试（仅超时/连接错误/403/408/429/5xx）、按端点分组的熔断器、本地 TTL 缓存与过期缓存兜底、深度数据失败降级为空不阻断主流程。
- **口径说明**：新浪行业分类较粗（如“汽车制造”“酿酒行业”“电子信息”），板块效应按新浪行业涨幅/排名判定；新浪行业榜不提供行业主力净流入，`require_sector_fund_inflow` 默认关闭。腾讯日K与新浪日K最新收盘价一致，腾讯为前复权、新浪不复权。
- **选股耗时**：全流程约 2–2.5 分钟（全市场快照 ~30s + 165 只候选逐只拉腾讯日K并遵守 0.25–0.6s 随机延时）；界面日志区会显示“日K指标计算进度 n/165”。

## 六、端到端验证记录（2026-12-17）

- 单元测试：`43 passed`（配置 8 + 采集 17 + 选股/计划 9 + 追踪/存储 9）。
- `main.py --action screen --date 2026-12-17`：全市场 5581 只 → 股票池过滤 2977 → 量价预筛 165 → 日K指标 165 → 技术面通过 26 → 最终候选 9 只；大盘 `risk_on`（上证 3616.04，MA20 3605.73，+0.29%，来源腾讯）；前 2 名（国机汽车、凯众股份）按单日新开上限各分配 16% 仓位、3:4:3 分批整手股数、止损与三档止盈价齐全，其余 7 只列观察；计划与候选写入 SQLite，报告与 CSV 导出。
- `main.py --action track --date 2026-12-17`：拉取 9 只活跃计划真实收盘价；当日候选现价均低于触发价，无触发事件（正常）；权益曲线记录 100,000.00；生成追踪复盘 Markdown 与 alerts JSON。
- 模拟生命周期测试（离线注入价格，临时库）：验证【触发买入】→ 分批加仓 →【触发止盈】三档清仓（收益率 +1.28%，胜率 100%）、硬止损【触发止损警报】（亏损计胜负）、MA20 破位止损、移动止盈回撤清仓、跳空超追高上限不追、观察档不建仓、重复运行幂等。
- 数据源连通性（`--action test`，真实网络）：腾讯/新浪实时行情、腾讯/新浪日K、东财实时/资金流/所属板块、指数日K、全市场快照正常；东财 `push2his` 日K与 `clist` 行业板块榜在测试时点被限流（已自动降级，不影响选股结果）。

## 七、已知限制与后续

- 目前为本地命令行交互界面（`main.py` 菜单）；`ui/` 的 FastAPI 页面与 `APScheduler` 定时任务未实装（当前用命令行手动运行，或用 Windows 任务计划程序在交易日 15:30 执行 `--action track`）。
- 东财深度接口限流时，行业板块排名（`sector_rank`）缺失，板块得分按涨幅与主力净流入计算；可稍后重跑或启用本地缓存。
- 模拟成交按收盘价触发（买入价上浮/卖出价下调 5bp 滑点），非逐笔撮合；涨停/跌停无法成交、停牌等情形未单独建模。
- 本工具只做研究、选股与模拟追踪，不下单、不连接券商账户。
