# A股选股与交易计划系统（ashare-planner）设计文档

> 版本：V2.1（对应 commit `880b677`）　适用代码：`F:\选股`　更新日期：2026-12-19
> 本文覆盖：系统架构、数据层、核心算法公式、全部策略模型清单、交易计划与风控、真实持仓分析、接口与前端、已知限制。

## 1. 系统定位与总体架构

一套本地运行的 A 股「选股 → 交易计划 → 盘后追踪/模拟 → 真实持仓分析」研究与模拟系统：

- **引擎**：Python（`src/ashare_planner/`），SQLite 持久化（`data/db/stock_planner.sqlite3`），真实持仓独立 JSON 台账（`data/portfolio/real_portfolio.json`）。
- **接入**：DSH 插件 `dsh-stock-planner`（Host `index.js` + Web 前端 `client.js`），经 `bridge.py` 子进程调用引擎；同时暴露 15 个 Agent 工具与 23 条 Web 路由。
- **桌面端**：原 Tkinter 界面（`src/ashare_planner/ui/`）仍保留，可 `python main.py` 启动；日常使用以 DSH 工作台为主。

### 1.1 分层架构

```
┌──────────────────────────── 展示层 ────────────────────────────┐
│ DSH Web 工作台 client.js（10 个视图） │ Agent 工具（15 个）      │
│ 仪表盘/交易计划/今日选股/持仓/持仓分析/复盘/回测/行业/数据源/源码 │
└───────────────▲───────────────────────────────────────────────┘
                │ HTTP JSON（/api/dsh-stock-planner/*）
┌───────────────┴──────── 插件 Host 层 dsh-stock-planner/index.js ─┐
│ 工具注册 + Web 路由 + 单飞后台任务(/job) + 跨站写入校验           │
└───────────────▲───────────────────────────────────────────────┘
                │ spawn python -m ashare_planner.bridge <action>
┌───────────────┴──────────── 桥接层 bridge.py ───────────────────┐
│ 24 个 action：dashboard/run_detail/regime/screen/track/advice/… │
│ real_portfolio_*/smart_levels/position_analysis                 │
└───────────────▲───────────────────────────────────────────────┘
                │
┌───────────────┴──────────── 引擎层 src/ashare_planner ──────────┐
│ service.AppService 编排                                          │
│  ├─ data_fetcher  行情/日K/快照/行业（腾讯、新浪，东财已停用）      │
│  ├─ screener      MarketContext + 策略（volume_price_breakout /   │
│  │                mainline_leader_v2）+ v2_analysis + engine      │
│  ├─ trade_planner market_regime + planner（v1/v2 计划）           │
│  ├─ tracker       base.run_daily + simulator.PaperTrader          │
│  ├─ storage       SQLite Storage（9 表）                          │
│  ├─ backtest      PortfolioBacktester / 4 策略 / metrics / runner │
│  └─ 持仓分析      real_portfolio / position_levels /              │
│                   position_analysis / position_strategy           │
└─────────────────────────────────────────────────────────────────┘
```

### 1.2 目录与核心文件职责

| 路径 | 职责 |
|---|---|
| `config.yaml` | 唯一配置：数据源、股票池、策略参数、交易计划风控、追踪模拟、回测 |
| `main.py` | CLI/桌面入口：`--action screen/track/test/status/regime` |
| `backtest.py` | 回测 CLI：`fetch / run / status` |
| `src/ashare_planner/bridge.py` | 桥接层：所有 action、真实持仓读写、持仓分析、建议、健康检查 |
| `src/ashare_planner/service.py` | `AppService`：`market_regime()`、`run_daily_screen()`、`run_after_close_track()`、`show_status()`、配置热更新 |
| `src/ashare_planner/screener/engine.py` | `ScreenerEngine`：快照标准化、股票池过滤、v1 流程、`_run_v2()` 六层流程 |
| `src/ashare_planner/screener/market_context.py` | `MarketContext`：大盘环境/广度评分、行业强度榜、主线板块判定 |
| `src/ashare_planner/screener/mainline_leader.py` | `MainlineLeaderStrategy`：六维评分与硬门槛 |
| `src/ashare_planner/screener/v2_analysis.py` | 日K指标、突破/回踩识别、趋势阶段、关键价位、真实阻力与真实盈亏比 |
| `src/ashare_planner/screener/volume_price_breakout.py` | 旧版量价突破策略（v1 基线） |
| `src/ashare_planner/trade_planner/planner.py` | `TradePlanner`：v1 `build_plan`、v2 `_build_plan_v2`、`build_plans` 组合约束、Markdown 渲染 |
| `src/ashare_planner/trade_planner/market_regime.py` | `evaluate_market_regime`：上证指数相对 MA5/MA20 的 regime |
| `src/ashare_planner/tracker/base.py` | `Tracker.run_daily()` 盘后追踪编排 |
| `src/ashare_planner/tracker/simulator.py` | `PaperTrader`：模拟成交状态机、费用、手动模拟持仓 |
| `src/ashare_planner/storage/db.py` | `Storage`：SQLite 读写、计划过期、账户/持仓/事件/权益 |
| `src/ashare_planner/backtest/*.py` | 回测数据、四策略、组合回测引擎、指标、滚动验证 |
| `src/ashare_planner/real_portfolio.py` | 真实持仓 JSON 台账（原子写、旧 ledger 只读导入） |
| `src/ashare_planner/position_levels.py` | 真实持仓智能止损/三档止盈推荐 |
| `src/ashare_planner/position_analysis.py` | 持仓分析：五维评分、操作意见、组合汇总 |
| `src/ashare_planner/position_strategy.py` | 持仓策略：清仓/减仓/加仓/做T 四类方案 |
| `src/ashare_planner/data_fetcher/*` | `manager` 调度降级、`tencent`/`sina`/`eastmoney` 数据源、缓存、清洗、HTTP |
| `dsh-stock-planner/index.js` | Host 插件：工具 + 路由 + 任务 |
| `dsh-stock-planner/client.js` | React 前端全部视图（单文件） |
| `dsh-stock-planner/lib/bridge.js` | `runBridge()` 子进程封装 |

### 1.3 主要数据流

1. **每日选股** `run_daily_screen`：`market_regime()`（指数 regime + v2 广度）→ `ScreenerEngine.run()`（v2 六层筛选）→ 写 `screen_runs/candidates` → `TradePlanner.build_plans()` 生成计划（含实时风控熔断）→ `storage.save_plans()` → `expire_plans_before(date)` 把旧日未触发计划标 `expired` → 导出 `daily_plan_*.md / candidates_*.csv / plans_*.csv`。
2. **盘后追踪** `run_after_close_track`：`Tracker.run_daily()` 读取活跃计划（watching/holding）→ 拉收盘价与 MA20 → `PaperTrader.process()` 判定触发/加仓/止损/移动止盈/分批止盈/MA20 破位 → 写事件、成交、持仓、权益 → 导出 `daily_track_*.md / alerts_*.json`。
3. **仪表盘** `action_dashboard`：先 `expire_plans_before(latest_run_date)`，只返回最新运行日 `run_date == latest_run_date` 的计划（另给 `held_plans` 历史持仓），按实时 `market_status` 打 `risk_locked`；同时返回真实持仓台账 `real_portfolio` 与模拟追踪池 `positions`。
4. **真实持仓**：`real_portfolio.json`（持仓 + 手动现金）→ `action_real_refresh` 拉实时价重算市值/浮盈/总资产；`action_smart_levels` 给止损/三档止盈；`action_position_analysis` 给持仓分析与策略方案；`action_advice` 给规则化操作建议。
5. **回测** `backtest.py run`：历史日K库 → 四策略信号 → `PortfolioBacktester` 统一费用/T+1/止损止盈 → 指标/前向收益/分桶/3 折滚动验证。

## 2. 数据层

### 2.1 数据源（`config.yaml -> data_sources`）

| 数据 | 优先级 | 说明 |
|---|---|---|
| 实时行情 | `tencent → sina` | 腾讯 GBK 解码，字段含现价/涨跌幅/开高低/量比/换手/振幅/涨跌停价/行情时间 |
| 日K线 | `tencent → sina` | 腾讯前复权 `qfq`，120 根用于选股、80 根用于指数 |
| 深度数据 | `sina`（`eastmoney.enabled: false`） | 资金流/行业板块/龙虎榜/全市场快照 |
| 全市场快照 | 新浪/东财快照缓存 `data/cache/market_snapshot.json` | 约 5500 只，用于广度与代码搜索 |

容错：`http_client` 轮换 UA、重试退避、熔断；`manager` 多源降级与过期缓存回退（标 `stale`）；缓存 TTL：行情 3s、日K 900s、资金流 120s、板块 300s、龙虎榜 86400s、个股资料 7 天。

### 2.2 股票池（`universe`）

仅沪深主板/中小板（`sh_main, sz_main, sz_sme`）；剔除 ST/*ST/退/退市、停牌、北交所（4/8/92）、科创板（688/689）、创业板（300/301）、上市不足 60 日；股价 2–300 元。

### 2.3 SQLite 表（`storage/db.py` SCHEMA）

| 表 | 主键 | 内容 |
|---|---|---|
| `screen_runs` | run_date | 每次选股摘要：strategy、stats_json（漏斗/市场/行业）、regime_json、candidate_count、actionable_count |
| `candidates` | (run_date, code) | 候选/观察名单明细：rank/price/score/rating/reasons_json/metrics_json |
| `trade_plans` | plan_id | 交易计划：run_date、status（watching/holding/closed/expired）、actionable、allocated_pct、plan_json |
| `plan_events` | id（dedupe_key 唯一） | 追踪事件：buy_trigger/stop_loss/take_profit/hold/watch/buy_skip 等 |
| `paper_positions` | plan_id | 模拟持仓状态 state_json（批次/目标/峰值/均价/剩余股数/手动标记） |
| `paper_trades` | id | 模拟成交流水（买卖价、股数、金额、费用、盈亏） |
| `equity_curve` | trade_date | 每日现金/市值/权益/收益率/持仓数 |
| `account` | id=1 | 模拟账户：初始资金、现金、已实现盈亏 |
| `tracker_runs` | trade_date | 盘后追踪报告 JSON |

其它文件：`data/portfolio/real_portfolio.json`（真实台账，独立于模拟账户）；`data/exports/reports|alerts|backtest`；`data/backtest/history.sqlite3`（回测历史日K）。

## 3. 核心算法

### 3.1 大盘择时与市场评分（`market_context.load_market`）

输入：上证/深成指/沪深300/创业板指实时行情与指数日K；全市场快照涨跌家数与成交额。

- **允许做多 `allow_long`**（任一不满足即 False）：
  - 基准指数（上证）必须有 MA20 状态且未跌破 MA20；
  - 全市场上涨家数占比 `up / (up+down+flat)` ≥ `min_up_ratio`（0.35）；
  - 涨跌比 `up / down` ≥ `min_advance_decline_ratio`（0.7）；
  - 跌停家数 ≤ `limit_down_max`（60）且占比 ≤ `max_limit_down_ratio`（1%）；
  - 涨停家数 ≥ `limit_up_min`（15）。
- **市场评分 `score`（0–100）**：
  ```
  score = 25·[基准站上MA20] + 15·[站上MA60]（缺失给7.5）
        + 10·clamp((基准当日涨跌% + 1.5)/3, 0, 1)
        + 20·clamp(up_ratio / 0.7, 0, 1)
        + 15·clamp(limit_up / 60, 0, 1)
        + 10·clamp(1 − limit_down / 80, 0, 1)
        + 5·trend_consistency（各指数站上MA20比例）
  ```
- **regime**：`bull`（allow 且 score ≥ 70）/ `range`（allow）/ `weak`（不允许做多）。
- **指数 regime（`market_regime.evaluate_market_regime`）**：只看上证日K相对 MA5/MA20：
  - 收盘 ≥ MA20 → `risk_on`，`max_total_position_pct = 80`，允许新开仓；
  - 跌破 MA20 且（低于 MA20 超 3% 或 同时跌破 MA5）→ `empty`，上限 0，禁止新开仓；
  - 跌破 MA20 其它情形 → `reduce`，上限 `below_ma_max_total_position_pct`（30）；
  - 数据缺失 → `unknown`，按 `data_missing_action=block_new` 禁止新开仓。
- **两者合成（`service.market_regime`）**：把 `v2_market` 附到指数 regime；若 `v2.allow_long=False`，则强制 `allow_new_positions=False`、`max_total_position_pct=0`、`state` 降为 `reduce/empty`、`label` 追加「市场广度不足（禁止新开仓）」。

### 3.2 主线板块强度（`market_context.load_industries` / `sector_status`）

- 行业数据：腾讯行业榜（申万一级 31 个：当日/5/20/60 日涨幅、主力净流入及 5 日、涨跌家数）。
- **行业强度评分（0–100）**：
  ```
  strength_score = 100 × (0.10·s_today + 0.20·s_rs5 + 0.25·s_rs20 + 0.20·s_up + 0.25·s_fund)
  s_today = clamp((当日涨幅 + 1)/3, 0, 1)
  s_rs5   = clamp((5日相对沪深300 + 3)/6, 0, 1)
  s_rs20  = clamp((20日相对沪深300 + 5)/12, 0, 1)
  s_up    = 板块内上涨占比
  s_fund  = 0.5·[当日主力净流入>0] + 0.5·[5日主力净流入>0]
  ```
- **主线板块判定 `sector_status`**：同时满足 当日涨幅 ≥0、5 日涨幅 ≥ −1%、20 日相对沪深300 ≥0、板块内上涨占比 ≥45%、强度排名前 8、主力资金当日与 5 日均净流入为正（`fund_positive_days ≥ 2`）；数据缺失 `require_data=true` 时不入可执行名单。

### 3.3 v2 主线龙头策略（`mainline_leader.MainlineLeaderStrategy.evaluate_one`）

**六维加权总分（权重合计 100）**：
```
total = (15·market + 20·sector + 20·rs + 20·pattern + 15·volume_price + 10·risk_reward) / 100
score = total × stage_weight（early/breakout/pullback 为 1.0；acceleration 0.45；exhaustion 0）
```
- `market`：市场评分（缺失 0）。
- `sector`：行业强度评分（主线板块时即 `strength_score`）。
- `rs`（相对强度 0–100）：
  ```
  excess_market = 0.2·(ret5−指数ret5) + 0.5·(ret20−指数ret20) + 0.3·(ret60−指数ret60)
  excess_sector = 0.5·(ret20−行业ret20) + 0.2·(ret5−行业ret5) + 0.3·(ret60−行业ret60)
  rs = 45·lin(excess_market, 0, 15) + 35·lin(excess_sector, 0, 15) + 20·lin(leader_percentile, 0.5, 1.0)
  ```
  `leader_percentile` 用候选池内同行业 `ret20` 排名分位近似（同行业样本 ≥3 才有值）。硬门槛：`excess_market ≥0`、`excess_sector ≥0`、`leader_percentile ≥0.80`。
- `pattern`（阶段分）：`early 72`（加 MA20 斜率与连续站上天数分）、`breakout 100`、`pullback 88`（加缩量分）、`acceleration 48`。
- `volume_price`（0–100）：
  ```
  vp = 35·lin(vr20, 1.2, 3.0)（vr20>6 时记 0.3）
     + [pullback: 25·lin(1−vr20, 0.15, 0.45) | 其它: 20·lin(close_pos, 0.35, 1.0)]
     + 15·lin(1−upper_shadow_ratio, 0, 2.2) + 10·lin(lower_shadow_ratio, 0, 1.5)
     − 18·distribution_days − 20·divergence
  ```
- `risk_reward`（0–100）：
  ```
  risk = 40·lin(rr, min_risk_reward=2.0, 5.0) + 30·lin(1 − stop_pct/9.0, 0, 1) + 30·lin(expected_value, 0, 6)
  ```
  硬门槛：`stop_pct ≤ 9%`、`rr ≥ min_risk_reward`（2.0）、`expected_value ≥ 0`、ATR 数据完整。

**硬门槛（不加分，任一不满足剔除）**：行情非 stale、复权口径 qfq/hfq、成交额 ≥1 亿、流通市值 ≥20 亿、换手 1.5%–20%、当日涨幅 ≤9.8%、涨幅>3% 且上影/实体 >4.5 剔除、趋势确认（`trend_ok`）、阶段权重 >0、市场允许做多、所属行业为主线、相对强度达标。
**评级**：A ≥80、B ≥70、其余 C；`min_score=60` 过滤；按 score 降序取 `max_candidates=10`。

### 3.4 个股技术分析（`v2_analysis`）

- `compute_v2_frame`：MA5/10/20/60、ATR14、量比（vs 前 20 日均量，不含当日）、5 日量比、收盘位置 `(close−low)/(high−low)`、上下影/实体比、`days_above_ma20`、ret5/20/60、high/low 20/60、high_5/10、布林上轨 `ma20 + 2·std20`。
- **趋势方向 `trend_ok`**：收盘 > MA20 且 > MA60；MA5≥MA10≥MA20；MA20 5 日斜率 ≥ +0.05%/日；MA60 10 日斜率 ≥ −0.02%/日。
- **趋势阶段 `stage`**：
  1. `downtrend`（trend_ok=False）；2. `exhaustion`（衰竭：偏离 MA20 >12%、ret20 >45%、ret60 >120%、近 5 日派发 ≥1 天、长上影且涨 >2%、量价背离任一）；3. `breakout`（当日放量突破或二次突破）；4. `pullback`（突破后 8 日内缩量回踩支撑企稳）；5. `acceleration`（ret20 ≥18% 或 偏离 MA20 ≥7% 且 ret5 ≥8%）；6. `early`。
- **突破 `detect_breakout`**：前 20 日箱体振幅 ≤18%；收盘 ≥ 箱体高点 ×(1+0.2%) 且 20 日量比 ≥1.8。
- **回踩 `pullback`**：近 8 日内有放量突破；当日最低接近支撑（突破位/MA20/MA10 的 ±2.5%）且收盘守住；量比 ≤0.8；收盘位置 ≥0.40 或下影线 ≥0.8。
- **派发日**：`vr20 ≥1.6 且 (涨跌 <0.8% 或 上影/实体 ≥2.2)` 或 `上影/实体 ≥3.0 且 收盘位置 <0.4 且 vr20 ≥1.2`；5 日窗口统计。
- **关键价位**：
  ```
  entry_trigger = close（突破/回踩/其它阶段均以收盘价为触发基准）
  breakout:  support = max(MA20, breakout_level×0.985)
  pullback:  support = 回踩支撑位
  其它:      support = max(MA20, MA10≤close 时取 MA10)
  atr_stop   = entry_trigger − 2.2×ATR
  stop_price = min(support, atr_stop, entry_trigger×0.999)
  stop_pct   = (entry_trigger − stop_price)/entry_trigger×100
  ```
- **真实阻力位 `real_resistance_levels`**（V2.0）：取现价上方（> 现价×1.003）的客观技术位并去重排序：20 日箱体前高、昨日 20 日高点、60 日波段高点、布林上轨；**仅当上方无任何结构阻力时**才退回最近上方整元关口。
- **真实目标与真实盈亏比（V2.0，废除固定 12% 公式）**：
  ```
  target_price = 最近真实阻力位（无则 close + 1.5×ATR 量度）
  target_gain  = (target_price/close − 1)×100
  rr           = (target_price − close) / (close − stop_price)
  expected_value = win_rate(0.40)×target_gain − (1−0.40)×stop_pct − 0.35（费用估算）
  ```
  `analyze_stock` 返回 `target_price / target_basis / resistances / boll_upper / support_ma / risk_reward`。

### 3.5 选股引擎流程（`ScreenerEngine._run_v2`）

```
全市场快照(约5500) → 标准化 → 股票池过滤(约2975)
→ MarketContext.load_market + load_industries → 主线行业列表
→ 行业映射(新浪行业成分→申万一级) → 仅保留主线行业内股票 → 快照硬门槛快筛
→ 逐只拉 120 根前复权日K → analyze_stock → 合并指标
→ 行业内龙头分位 → MainlineLeaderStrategy.evaluate_one
→ 排序取前 max_candidates；市场不允许做多时进入 watch_only 路径：
   放宽市场开关/板块/相对强度/风险收益门槛，标记 watch_only=True、market_blocked=True，
   仅输出研究用观察名单（max_watchlist=8），不生成计划、不分配仓位
```

### 3.6 交易计划与仓位（`trade_planner/planner.py`）

**v2 `_build_plan_v2`（当前主路径）**：

1. **买点模式（V2.0）**：仅当 `stage == breakout` 且大盘非弱势（`allow_new_positions=True`、非 reduce/empty、label 不含「弱」、上限 >30%）且 `distance_ma20_pct < 8%` 时走 `breakout` 追高；否则走 `dip` 回踩低吸（`pullback` 形态且市场健康时走 `pullback` 两批）。
   - `breakout`：三批「01 突破买入（试仓）30% @trigger / 02 回踩买入（加仓）40% @max(突破位, trigger×0.97) / 03 二次突破买入（加仓）30% @trigger×1.015」，追高上限 `chase_limit_pct = 1.5%`，区间 `[trigger, trigger×1.015]`。
   - `dip`：低吸区间 `[max(MA10, MA20, 止损×1.02), 现价]`，三批 40/35/25 全部 ≤ 现价：首批 @区间上沿（现价）、次批 @中值、第三批 @区间下沿；区间上沿不高于现价。
   - `pullback`：两批 40/60（回踩支撑试仓、二次突破加仓）。
2. **止损**：`stop_price = min(支撑, trigger − 2.2×ATR)`（来自 v2_analysis）；台账已采纳止损优先取更紧者。
3. **止盈（V2.0 真实阻力，不再倒推凑数）**：
   - 第一目标 = `real_target_price`（真实阻力），`rr1 = (target − trigger)/(trigger − stop)`，`source="resistance"`；
   - 第二目标 = 下一档真实阻力（高于第一目标 1% 以上），否则 第一目标 + 1×ATR；
   - 第三目标 = max(第二目标 + 1×ATR, 20 日高×1.05)，趋势延伸参考；
   - **真实第一目标 rr < `min_real_risk_reward`（1.5）→ `actionable=False`、仓位归零、备注「降级为观察、不倒推目标价」**。
4. **仓位**：
   ```
   risk_budget_amount = total_capital × max_loss_per_trade_pct(1.25%) / 100
   stop_dist_ratio    = (trigger − stop) / trigger
   risk_based_pct     = risk_budget_amount / (total_capital × stop_dist_ratio) × 100
   equal_slot         = regime_cap / max_holdings(5)
   allocated_pct      = min(max_single(25), risk_based_pct, equal_slot, max_sector(40), 100−min_cash(20))
   ```
   `not actionable` 时 `allocated_pct=0`、`total_shares=0`。
5. **组合约束 `build_plans`**：
   - `new_today` = 已有活跃计划中 `trade_date/run_date == 今日` 的数量；达 `max_new_positions_per_day(2)` 后其余降级观察并 `_zero_batches`（修复了此前每次运行从 0 计数放行 3 只 16% 的 Bug）；
   - 剩余总仓位 = min(max_total 80, regime_cap) − 已占用；超限按剩余压缩；
   - 组合总风险预算 `portfolio_max_loss_pct=3%`：已用风险超过则拒绝或按剩余比例压缩仓位；
   - **实时风控熔断**：`allow_new_positions=False` 或 `regime_cap ≤ 0` → 全部新计划 `actionable=False`、`allocated_pct=0`、`total_shares=0`，备注「实时风控熔断」。
6. **移动止盈**：浮盈 ≥8% 启动、回撤 5% 触发；浮盈 ≥15% 后回撤阈值收紧到 3%。

**v1 `build_plan`（旧版基线，仍在代码中）**：触发价 = max(近 20 日压力×(1+0.3%), 现价)；买入区间 `[trigger, trigger×(1+3%)]`；止损 = max(触发价×0.95, MA20)（MA20 距触发价 <2% 时退回固定 −5%）；三档止盈按配置涨幅 8/15/25%，rr < 2.0 时倒推上调（旧逻辑，v2 已废弃该做法）；仓位同上风险预算公式。

### 3.7 盘后追踪与模拟成交（`tracker`）

`Tracker.run_daily` 读活跃计划（watching/holding + 手动模拟持仓），对每只拉收盘价与 MA20，调用 `PaperTrader.process`：

- **观察中 watching**：`price > 追高上限` → `buy_skip` 不追；`price ≥ 触发价` → 只成交首批（`requires=breakout` 或旧版第 1 批），成交参考价 `min(max(批次价, 收盘), 上限)`；不足 1 手或资金不足 → 未成交提示。
- **持仓中 holding**：
  - 加仓：`pullback` 需回踩批次价 ±2% 且企稳（收盘≥批次价或收盘位置≥0.4）、距首批 ≥1 交易日；`second_breakout` 需收盘创持仓以来新高且达批次价；`price > 上限` 不加仓；
  - 硬止损：`price ≤ stop_loss_price` → 全部清仓；
  - 移动止盈：浮盈 ≥8% 启动，峰值回撤 5%（≥15% 后 3%）→ 清仓；
  - MA20 破位：收盘 < MA20 且未触发过分批止盈 → 清仓；
  - 分批止盈：价格 ≥ 各目标价 → 按 `reduce_ratio` 整手减仓，最后一批清剩余全部。
- **手动模拟持仓（manual）**：只做止损/止盈/移动止盈，不加仓。
- **费用**：佣金 `max(5, 金额×0.025%)`、印花税卖出 `0.05%`、过户费 `0.001%`、滑点 `5bp`（买入上浮、卖出下调）；成交价四舍五入到 3 位。
- **权益快照**：每日记录现金、市值、总权益、收益率、持仓数。

### 3.8 真实持仓智能止损/止盈（`position_levels`）

输入：真实持仓（成本/股数/现价/止损/止盈）+ 实时行情 + 日K指标。

- **趋势阶段 `_trend_stage`**：加速高波动（站上 MA20、均线多头、ATR% ≥5%、ret20 ≥30%）/ 上升趋势 / 高位震荡 / 走弱（跌破 MA20）/ 中性 / 数据不足。
- **止损 `_stop_loss`**（按浮盈档位只上移不下移）：
  - 浮盈 ≥25%：加速段用 MA5、普通上升段用 MA10、走弱用成本线，取 max(成本, 均线)；
  - 浮盈 ≥10%：max(成本, MA10)；
  - 浮盈 ≥5%：成本线；
  - 不足 5%：max(20 日平台下沿×0.99, 现价−2×ATR, 成本×0.93) 中较紧者；
  - 统一约束在现价下方 3%–12%。
- **三档止盈 `_take_profit`**：
  - 第一目标：5/10/20/60 日高点中距现价 1%–12% 内最近的压力位；否则 现价 + 1.5×ATR；
  - 第二目标：max(现价 + 2.5×ATR, 第一目标 + 0.8×ATR)；
  - 第三目标：max(现价 + (4 或 5)×ATR, 第二目标 + 0.8×ATR)（强趋势且浮盈 ≥20% 用 5×ATR）；
  - 走弱/中性：以最近均线反抽压力位封顶（+4%/+8% 上限）；
  - 分批比例 30%/40%/30%；输出各档 `gain_pct / gain_from_cost_pct / anchor / reduce_label`。

### 3.9 持仓分析（`position_analysis`）

- **时段 `session_phase`**：盘前/集合竞价/上午盘/午间/下午盘/已收盘/非交易日；`resolve_mode`：auto 按时段选 `intraday` 或 `close`，可强制。
- **五维评分（0–100）**：
  | 维度 | 满分 | 盘中口径 | 收盘口径 |
  |---|---|---|---|
  | 趋势结构 `_trend_score` | 30 | 站上 MA20(+10)/MA5(+5)/MA10(+5)/多头排列(+5)/MA60(+5) | 同左 |
  | 量价动能 `_momentum_score` | 20 | 当日涨跌(+5/+2)、量比(+5/+3)、换手 3–20%(+4/+2)、日内位置(+0~6) | 5 日涨幅(+5/+2)、20 日涨幅(+5/+2)、20 日量比(+5/+3)、多头排列(+5) |
  | 相对强度 `_rs_score` | 15 | 个股涨跌 − 上证涨跌分档 0/3/6/9/12/15 | 20 日涨幅分档 0/3/6/9/12/15 |
  | 风险收益 `_rr_score` | 20 | 计划加权盈亏比（三档目标按 30/40/30 加权）分档 4/8/12/16/20；ATR%>7 扣 3；止损距离 >12% 扣 2 | 同左 |
  | 持仓盈亏与纪律 `_profit_score` | 15 | 浮盈 ≥25/10/5/0/−5% 分档 15/13/11/8/5/2；浮亏且未设止损扣 2 | 同左 |
- **评级 `_grade`**：A ≥85 强势持有 / B ≥70 健康持有 / C ≥55 中性观察 / D ≥40 偏弱减仓 / E 风险处置。
- **操作意见 `_decide`**（优先级）：
  1. 现价 ≤ 止损 → `止损/清仓`；
  2. 现价 ≥ 第一目标 或 盘中当日最高触及 → `减仓/止盈`；
  3. 盘中冲高回落（自最高回落 ≥2.5%、上影明显、当日实时、浮盈）→ `冲高回落·部分止盈`；
  4. 跌破 MA20：浮盈 ≥5% → `减仓`；浮亏 ≤−5% → `止损/清仓`；否则 `观察·不加仓`；
  5. 浮亏 ≤−5% 未破位 → `观察·不加仓摊薄`；
  6. 趋势完好：浮盈 ≥5% 且盘中可做 T → `持有·可做T`；否则 `持有观察`；
  7. 趋势不完整：浮盈 ≥5% → `持有观察`；≥0 → `观察`；否则 `观察`。
- **组合汇总 `summarize_portfolio`**：总览（现金/市值/成本/浮盈/收益率/总资产/仓位/盈家数/平均分）、`action_counts`、`action_list`（按动作优先级）、`alerts`（总仓位 >80%、单票 ≥40%、浮亏家数、未设止损、禁止新开仓、非当日实时、策略方案汇总）、`strategy_counts`。

### 3.10 持仓策略引擎（`position_strategy`，V2.1）

`build_strategy(pos, quote, indicators, levels, mode, market, portfolio, cfg)` 输出 `clear / reduce / add / t_trade / badges / summary`：

- **清仓 `_plan_clear`**：触发条件任一：现价 ≤ 止损价；跌破 MA20 且浮亏 ≤−5%；放量（量比≥1.5）跌破 20 日平台下沿×0.99；浮亏 ≤−8% 且跌破 MA10/MA20。输出清仓参考价、全部股数、预计盈亏、执行方式。
- **减仓 `_plan_reduce`**：
  - 三档目标分批：`shares = floor(持仓×reduce_ratio/100)×100`，`reduce_ratio` 默认 30/40/30%，台账止盈价优先作第一目标；`hit` 判定：现价 ≥ 目标 或 盘中当日最高触及第一目标；
  - 盘中冲高回落：减 1/3；
  - 浮盈 ≥25% 且加速段（均线多头 + ATR% ≥5% + ret20 ≥30%）：减 1/3 锁利；
  - 浮盈 ≥5% 且跌破 MA20：减半；
  - 股数不足 1 手列入 `skipped` 并给原因。
- **加仓 `_plan_add`**：全部满足才 `eligible`：
  - 市场：`allow_new_positions=True` 且 `max_total_position_pct > 30%`；
  - 趋势：现价 > MA20、均线多头、现价 ≥ MA60；
  - 位置：现价距 MA5/MA10/MA20 任一 ≤1.5%（回踩到位，不追高）；
  - 纪律：浮亏 >−3%（不摊薄）；
  - 仓位：单票占持仓市值 <25%、总仓位 <80%、现金 > 总资产×20% 底线、首档金额+费用 ≤ 可用现金−底线、加仓后总仓位 ≤80%；
  - 档位：首档 max(MA5, MA10) 比例 33%、次档 MA20 比例 17%，股数整手；输出加仓后加权成本、新止损 `min(max(原止损, MA20×0.98), 新成本×0.97)`；任一不满足列入 `blockers`。
- **做 T `_plan_t`**：
  - 前提：持股 ≥200 股；5 日平均振幅 ≥2%；现价距止损 ≥1%；非涨停/跌停；有实时行情；
  - 参数：`use_swing = clamp(swing, 1.2, 6.0)`，半振幅 `half = use_swing/2`；
  - 反 T：`sell = max(现价×(1+half%), MA5+0.5×ATR)`（受上限约束）、`buy = max(现价×(1−half%), MA10)`（受下限约束）；股数 `min(持仓, floor(持仓×1/3/100)×100)`（至少 100 股）；
  - 费用：卖出佣金+印花税+过户费、买入佣金+过户费、滑点 `2×现价×5bp×股数`；`est_net = 价差 − 费用`、`est_net_after_slippage = est_net − 滑点`；
  - 正 T 备选：现金 ≥ 买入金额×1.05 且现价位于日内振幅 ≤35% 低位时给出；
  - 输出：类型、高抛/回补价、股数、价差%、预计价差/费用/滑点/净收益、锚点、T+1 约束、失败应对、口径说明（收盘模式为次日预案，非当日实时）。
- **徽章**：`需清仓 / 建议减仓 / 可分批减仓 / 可加仓 / 不可加仓 / 可做T / 不可做T`。

### 3.11 规则化操作建议（`bridge.action_advice`）

面向单只持仓/候选的轻量规则引擎：实时行情 + 120 根日K → 结构价位（`_advice_levels`：试仓价/加仓档1/2/减仓压力/结构止损）+ 趋势阶段判断 → 输出 `verdict`（建仓/加仓/持有观察/观察/观察待回踩/减仓/清仓 + 置信度 + 一句话 + 依据 + 风险）、做 T 方案、风控纪律。与 `position_analysis` 的关系：后者是「持仓分析」页的新引擎（五维评分 + 策略方案），前者仍供「持仓页点建议」与兼容使用。

### 3.12 回测模型（`backtest/`）

- **数据**：`backtest.py fetch` 抓取腾讯前复权日K入 `data/backtest/history.sqlite3`（`daily_bars / stock_meta / index_bars`）。
- **组合回测 `PortfolioBacktester.run`**：
  - 信号次日开盘买入（`open×(1+滑点)`）；涨停/高开超追高上限不买；最多持有 `max_holdings=5` 只、每只均分可用槽位；
  - T+1 起可卖；止损：开盘 ≤ 止损价按开盘卖，盘中触及按止损价卖；分批止盈按 8/15/25% 目标价减仓 30/40/30%；最长持有 20 日到期平仓；
  - 费用：佣金万 2.5（最低 5 元）、印花税卖出万 5、过户费十万分之一、滑点 5bp。
- **指标 `metrics.py`**：`compute_metrics`（平仓笔数、胜率、平均盈利/亏损、盈亏比、盈利因子、总收益、最大回撤、换手费用）、`forward_returns_stats`（5/10/20 日前向收益均值/胜率/t 值/超额）、`score_bucket_stats`（≥80 / 70–80 / 60–70 / <60 分桶）。
- **滚动验证 `BacktestRunner.walk_forward`**：按时间切成 `folds=3` 段，每段独立运行汇总，不做参数拟合。
- **四策略对照（`backtest/strategies.py`）**：
  | 策略 | 名称 | 核心规则 |
  |---|---|---|
  | A `A_volume_breakout` | 原版量价突破（基准） | MA5≥MA10≥MA20、连续站上 MA20 ≥3 日、站上 MA20 0–15%、涨幅 1–9.5%、5 日量比 1.5–5、量增、成交额 ≥1 亿；score = 50 + above + vr×5 |
  | B `B_trend_start` | 趋势启动 | MA20 5 日斜率 ≥0.05%/日、MA60 10 日斜率 ≥−0.02%/日、站上 MA60/MA20、MA5≥MA10≥MA20、偏离 MA20 ≤10%、收盘创 20 日新高（≥前高×1.002）、20 日量比 ≥1.3、ret20 ≤40%；score = 50 + slope20×1000 + vr×6 + (5−min(5,above)) |
  | C `C_mainline_leader` | 主线龙头 | 行业内成分股 20 日超额与站上 MA20 占比、量比合成行业强度（0.6·rs20 + 20·up_ratio + 0.3·avg_vr），取前 8 且 rs20≥0、up_ratio≥0.45；行业内按 0.5·ret20+0.2·ret5+0.3·ret60 排序取前 20%，要求站上 MA20、MA20 向上、相对基准超额 ≥0、偏离 ≤12%；score = 40 + 0.5·min(30,超额) + 15·(1−rank/peers) + 15·up_ratio |
  | D `D_pullback` | 突破后回踩 | 站上 MA20/MA60、均线多头、偏离 ≤10%；过去 3–10 日存在放量突破前 20 日高点（≥×1.002 且量比 ≥1.8）；今日最低回踩支撑（max(突破位, MA10) 的 0.97–1.04 倍）、收盘 ≥支撑×0.985、量比 ≤0.9、收盘位置 ≥0.4、突破后未跌破突破位×0.94；score = 50 + (1−vr)×25 + cp×15 + (10−min(10,|above|)) |
- **已知回测结论（README）**：130 只样本、263 个交易日、2025-11-20~2026-12-18 的一次结果四策略均为负收益（A −29.19% / B −12.33% / C −40.88% / D −7.81%），D 相对最好；C 评分越高短期表现反而越差；仅作研发对照，不构成实盘依据。

## 4. 策略模型总清单

| 类别 | 模型 | 位置 | 用途 |
|---|---|---|---|
| 选股策略（实盘主用） | **主线龙头 v2** `mainline_leader_v2` | `screener/mainline_leader.py` + `v2_analysis.py` + `market_context.py` + `engine._run_v2` | 每日选股：六维评分、主线板块、真实阻力盈亏比、观察名单降级 |
| 选股策略（基线） | **量价突破 v1** `volume_price_breakout` | `screener/volume_price_breakout.py` | 旧版基线，`active_strategy` 可切换；回测策略 A |
| 回测对照策略 | A 原版量价突破 / B 趋势启动 / C 主线龙头 / D 突破后回踩 | `backtest/strategies.py` | 统一费用与风控下的历史对照与滚动验证 |
| 择时/风控 | 指数 regime（risk_on/reduce/empty/unknown） | `trade_planner/market_regime.py` | 总仓位上限与是否允许新开仓 |
| 择时/风控 | v2 市场环境与广度评分 | `screener/market_context.load_market` | 市场分（15 分权重）+ allow_long 开关 |
| 择时/风控 | 实时风控熔断（`risk_brake`） | `planner.build_plans`、`bridge.action_dashboard` | 禁止新开仓时强制清零所有新计划与前端锁定 |
| 计划生成 | v2 动态风控计划（三态买点/真实阻力止盈/风险预算仓位/组合风险预算） | `planner._build_plan_v2` + `build_plans` | 单票交易计划表 |
| 计划生成 | v1 固定公式计划 | `planner.build_plan` | 旧版兼容（`build_plan` 当 metrics 无 `stop_price/stage` 时走此路径） |
| 追踪/模拟 | 三状态买点触发 + 移动止盈 + MA20 破位 + 分批止盈 | `tracker/simulator.py` | 盘后模拟成交与事件 |
| 持仓分析 | 五维评分 + 操作意见 | `position_analysis.py` | 持仓分析页逐股评分、结论、触发条件、组合汇总 |
| 持仓价位 | 智能止损 / 三档止盈 | `position_levels.py` | 按浮盈档位移动止损 + 前高/ATR 压力位止盈 |
| 持仓策略 | 清仓 / 减仓 / 加仓 / 做T 方案 | `position_strategy.py` | V2.1 四类结构化策略与费用/T+1 测算 |
| 单票建议 | 规则化操作建议 + 做T参考 | `bridge.action_advice` | 持仓页「建议」与候选股点评 |
| 追踪池状态 | 持仓中 / 待触发 / 观察中 / 已清仓 / 已过期 / 风控锁定 | `client.js planState` | 前端状态与配色 |

## 5. 接口层

### 5.1 桥接动作（`bridge.py ACTIONS`，24 个）

`dashboard / run_detail / regime / status / screen / track / test / report / reports_list / source / health / advice / manual_add / manual_remove / search / quote / real_portfolio / real_add / real_update / real_remove / real_cash / real_refresh / smart_levels / position_analysis`

### 5.2 Host 插件（`dsh-stock-planner/index.js`）

- **Agent 工具 15 个**：`planner_dashboard / planner_run_detail / planner_regime / planner_run_screen / planner_track / planner_status / planner_report / real_portfolio_view / real_portfolio_add / real_portfolio_update / real_portfolio_remove / real_portfolio_set_cash / real_portfolio_refresh / position_smart_levels / position_analysis`
- **Web 路由（前缀 `/api/dsh-stock-planner`）**：`/dashboard /run /regime /screen /track /test /job /report /reports /health /source /manual/add /manual/remove /search /quote /advice /real/add /real/update /real/remove /real/cash /real/refresh /real/levels /analysis`
- 长任务（选股/追踪/连通性测试）单飞后台运行，页面每 1.2s 轮询 `/job`；写路由校验 `sec-fetch-site` 拒绝跨站。

### 5.3 前端视图（`client.js`，10 个）

| 视图 | 内容 |
|---|---|
| 仪表盘 | 顶部大盘状态栏；今日（最新交易日）核心选股表 `tableLayout:fixed` + colgroup；默认选中第一只，右侧常驻《单票交易计划卡片》58/42 双栏；风控锁定横幅；底部大盘依据/广度/行业 Top4 |
| 交易计划 | 全部计划表 + 单票计划明细 |
| 今日选股 | 运行记录下拉；候选表（评分/评级/行业/趋势/20日超额/止损幅度/盈亏比/量比/换手/成交额）+ 研究用观察名单；点选展开六维评分与理由 |
| 持仓 | 真实账户四卡（现金可设置/市值/浮盈/总资产）；真实持仓表（编辑/删除/建议/刷新行情/添加/从追踪池加入/智能止损止盈）；追踪池只读表（按状态排序配色） |
| 持仓分析 | 仅真实持仓；自动/盘中实时/收盘综合模式；自动刷新 30s；组合总览、风险提示、今日操作清单、逐股卡片（操作意见、触发条件、`StrategyPanel` 清仓/减仓/加仓/做T、价格轨道、行情快照、均线/ATR、五维评分、依据/风险、采纳止损止盈） |
| 复盘报告 | 选股计划/盘后追踪/告警/回测报告 + 轻量 Markdown 渲染 |
| 回测验证 | 四策略指标、权益曲线、3 折滚动、前向收益、评分分桶、结论与偏差 |
| 行业强度 | 实时市场环境 + 31 行业强度榜 |
| 数据源 | 数据源容错、连通性测试、风控红线、运行环境 |
| 引擎源码 | 只读查看 6 个核心源码文件 |

## 6. 风控规则速查（默认值，`config.yaml`）

| 规则 | 值 |
|---|---|
| 单票上限 | 25% |
| 总仓位上限 | 80%（大盘 reduce 时 30%，empty/禁止开仓时 0%） |
| 最多持有 / 每日最多新开 | 5 只 / 2 只 |
| 现金底线 | 20% |
| 单板块集中度 | 40% |
| 单笔最大亏损 | 1.25% 总资金 |
| 组合最大亏损预算 | 3% 总资金 |
| 移动止盈 | +8% 启动回撤 5%；+15% 后收紧 3% |
| 止损 | 结构支撑与 2.2×ATR 取低；v1 另有 −5% 固定止损与 MA20 破位 |
| 真实盈亏比门槛 | ≥1.5（否则降级观察）；筛选阶段 `min_risk_reward=2.0`（以真实目标 rr 计） |
| 模拟费用 | 佣金万 2.5（最低 5 元）、印花税卖出万 5、过户费十万分之一、滑点 5bp |
| 真实持仓做 T | 底仓 1/3、整手、T+1、距止损 ≥1%、非涨跌停 |

## 7. 已知限制与风险提示

- 免费行情接口存在延迟、限流与字段变更；默认只做研究与模拟追踪，不自动下单、不连接券商。
- 历史回测样本小（130 只/263 日）、存在幸存者偏差、样本期偏差与行业映射回推偏差；四策略在样本区间均为负收益，评分体系尚未证明稳定有效。
- 部分阈值（趋势斜率、量价权重、止盈倍数等）为研发初始值，待更大样本回测校准。
- 数据源中东方财富已停用（`enabled: false`），深度数据仅新浪；行业分类为粗粒度映射（新浪行业 → 申万一级）。
- 真实持仓台账 `data/portfolio/real_portfolio.json` 为本地文件，首次使用会从旧 `~/.dsh/stock-tracker/ledger.json` 只读导入；`data/` 目录整体被 `.gitignore` 忽略。
- SQLite 历史库曾两次出现页损坏（`equity_curve` 页），已重建并保留全部可读表；备份清理后不再保留损坏副本。


