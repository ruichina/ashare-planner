# dsh-stock-planner · 选股工作台

DeepSeek Harness 插件：把本地 A 股选股与交易计划系统（`F:\选股` 的 Python 引擎）接进 DSH，左侧面板新增「选股工作台」，Agent 同时获得 7 个 `planner_*` 工具。

## 界面

点左侧面板列的「选股工作台」图标（`sidebar.panellist`，order 6）。全站统一设计令牌：近黑页面 `#0B0E14` → 卡片 `#12161F` → 内嵌块 `#1A1F2B`，主文字 `#E6EAF2`、次级 `#8A93A6`、弱化 `#5C6475`；四级字号 18 / 14 / 13 / 12（页标题与 KPI / 卡片标题 / 正文 / 辅助），全站等宽数字，4px 栅格、8px 圆角。唯一界面强调色为蓝 `#3B82F6`；除涨跌/盈亏数字外，红色 `#F04438` 只用于风险、止损、失败，琥珀 `#F79009` 只用于警示，绿色 `#12B76A` 只用于系统正常状态与下跌数字，紫/青/粉装饰色已移除。**行情色只染涨跌/盈亏数字与权益曲线**：涨红 `#F04438`、跌绿 `#12B76A`，带 ▲/▼ 方向符号。壳层由墨色顶栏（品牌+当前页标签 / 更新时间 / 刷新）、**顶部「大盘情绪与仓位风控状态条」**、蓝色下划线标签导航构成；每个视图有统一页头（18px 标题 + 最多一个蓝色主按钮），卡片无边框无阴影、靠三级底色分层，Toast 固定右下角独立于导航。十个视图是同一页面内的状态切换：

**顶部状态条**（所有视图共享）：大盘情绪与评分（琥珀圆点 / 弱化评分）｜建议总仓位 `≤ x%` + 进度条（蓝）｜允许/禁止新开仓（允许为中性灰、禁止为琥珀加粗并带 ⛔）｜限制原因（琥珀省略文本，`title` 保留全文）｜引擎/数据库系统状态（绿/红圆点 + 文字）｜行情来源｜健康检查超时 ⚠（琥珀）｜重新检查小按钮。

| 视图 | 内容 | 数据来源 |
|---|---|---|
| 仪表盘 | 页头「仪表盘」+ 唯一主按钮「开始选股」；4 张 KPI 卡（真实总资产 / 真实浮盈带 ▲▼ / 最新候选 / 可执行）；风控锁定或观察回退提示；筛选（全部 / 可执行 / 观察 / 锁定）；左栏**核心选股高密度表**：股票（代码/名称）｜核心入选理由（标签）｜现价｜建议买入区间｜止损价｜第一目标｜盈亏比｜仓位｜状态，点击任意行在**右侧常驻《单票交易计划卡片》**更新（关键指标磁贴、关键价位轨道、六维评分、分批建仓/止盈表、风控纪律、完整理由；复制交易计划为次按钮）；底部仅保留一条「大盘环境与均线依据」辅助说明（市场广度、行业强度 Top4 的重复面板已移除） | `/dashboard`（`plans` 含 `reason_tags`、`market_status`、`my_positions`） |
| 交易计划 | 全部计划表（触发价/止损/三档目标/盈亏比/建议仓位/可执行/状态）；点选展开《单票交易计划表》 | `/dashboard` |
| 今日选股 | 页头「今日选股」+ 运行记录下拉 + 主按钮「开始选股」；筛选漏斗 KPI（V2：全市场 / 硬门槛通过 / 日K分析 / 合格；V1 为对应口径）；候选表（评分/评级/行业/趋势阶段/20日超额/止损幅度/盈亏比/量比/换手/成交额）；点选在该表下方展开整宽内嵌的六维评分与入选理由；研究用观察名单同样可展开 | `/dashboard` + `/run` |
| 持仓 | **真实持仓台账**（与模拟账户完全分开，存于 `data/portfolio/real_portfolio.json`；首次打开时从原 `ledger.json` 只读导入已有持仓）：① 顶部四张真实账户卡——可用现金（「✎ 设置现金」手动设置）、持仓市值、浮动盈亏、总资产（现金+市值，按实时现价重算）；② **真实持仓表**：代码/名称/成本价/股数/现价/涨跌幅/市值/浮动盈亏/盈亏率/仓位占比/止损止盈/现价时间/操作；「↻ 立即刷新」联网拉取腾讯/新浪实时价并重算浮盈；旁边的「自动刷新 · 30 秒」开关默认开启——停留在持仓页且页面可见时每 30 秒自动拉一次行情并重算浮盈（成功不弹提示，页脚显示上次成功时间；失败或部分失败会显示警告并保留上次价格，下一轮自动重试），可随时暂停/恢复，暂停后仍可手动「立即刷新」；「＋ 添加真实持仓」弹窗——搜索代码/名称（或直接输入 6 位代码），自动带出现价、MA5/10/20、ATR、20日高低，按现价一键填入成本/止损/止盈，同代码再次添加按加权平均成本合并加仓；「⇩ 从追踪池加入」从模拟持仓追踪池/交易计划中选一只带入弹窗；每行可「建议」「编辑」「删除」（仅删记录，不动现金）；点任意行在下方展开**操作建议卡片**；③ **追踪池（只读）**：模拟追踪计划列表，每行可「＋ 加入持仓」，右上「盘后追踪」；④ 追踪池事件（仅模拟追踪参考）。模拟账户的权益/成交/曲线不再出现在持仓页 | `/dashboard`（`real_portfolio`、`my_positions`、`positions`）+ `/real/add` + `/real/update` + `/real/remove` + `/real/cash` + `/real/refresh` + `/search` + `/quote` + `/advice` + `/track` |
| 持仓分析 | 紧跟「持仓」之后的新标签页，**只分析真实持仓台账里的股票**（不分析追踪池/候选股）：页头口径下拉「自动 / 盘中实时 / 收盘综合」+ 自动刷新 30s + 重新分析（主按钮）；组合总览 4 张 KPI 卡（持仓市值 / 浮动盈亏 / 仓位占比 / 平均综合评分）；组合风险提示（总仓位、单票集中度、未设止损、非当日实时提示，按 danger/warn/info 分级）；「今日操作清单」按动作优先级排序（红色风险 / 蓝色机会 / 中性）；逐股分析卡片：操作意见徽章+一句话结论+触发条件、价格轨道（止损/成本/现价/三档止盈，标注在轨道下方可换行）、行情快照（今开/最高/最低/昨收/振幅/量比/换手/成交额/行情时间）、均线/ATR、趋势阶段、做T参考、建议止损与三档止盈、可折叠的五维评分条（趋势30/动能20/相对强度15/风险收益20/持仓盈亏15）与依据/风险、采纳止损/止盈/全部采纳到台账。盘中口径看当日涨跌/量比/换手/日内位置/相对上证；收盘口径看均线结构/趋势阶段/量价/20 日强度；非当日行情自动标注「非当日实时·收盘口径」。主内容区不再重复市场环境条（统一看顶部状态条） | `/analysis`（`mode: auto/intraday/close`） |
| 复盘报告 | 页头「复盘报告」+ 分组下拉（选股计划报告 / 盘后追踪复盘 / 告警 JSON / 回测报告 / 其它导出）切换 `data/exports` 下的全部报告；正文居中最大 960px、行高 1.75 的轻量 Markdown 渲染（标题/表格/列表/引用/代码） | `/reports` + `/report` |
| 回测验证 | 页头「回测验证」+ 策略切换下拉；两栏：左「回测参数」（样本/交易日/区间/最长持有/生成时间）+ 诚实结论与已知偏差（琥珀提示）；右栏依次为 6 张 KPI（总收益/年化/胜率/盈亏比/最大回撤/期末权益）、四策略指标总览表（点击行同样可切换策略）、权益曲线（正收益红 / 负收益绿）、3 折时间顺序滚动验证、信号前向收益、评分分组前向收益；≤1460px 自动堆叠为单列 | `/dashboard`（`backtest_latest.json`） |
| 行业强度 | 实时市场环境（联网 10–40 秒）：页头「行业强度」；3 张 KPI（指数趋势一致性 / 涨跌家数含涨停跌停与涨跌比 / 两市成交额含上涨占比与样本数）；主体左「行业强度榜」固定列排行表（31 个申万一级行业）、右「强度分」水平条形图，图表与表格双向联动选中（蓝色高亮）；选中行业在表格下方展开详情条（5日 / 20日相对 / 上涨占比 / 主力净流入 / 5日主力 / 领涨股等全部字段）；下方「结论」与「指数趋势」两栏（含限制原因、数据告警、主线板块、数据来源与指数站上 MA20/MA60 标记） | `/regime` |
| 数据源 | 数据源与容错表、行情/日K优先级、当前策略、资金风控红线、运行环境；「连通性测试」实测腾讯/新浪各接口 | `/dashboard` + `/test` + `/job` |
| 引擎源码 | 页头「引擎源码」；左 240px 文件树按目录分组（`screener/`、`trade_planner/`、`tracker/`、`backtest/`），只读查看 `src/ashare_planner` 下 6 个核心文件（`screener/mainline_leader.py`、`screener/v2_analysis.py`、`screener/market_context.py`、`trade_planner/planner.py`、`tracker/simulator.py`、`backtest/metrics.py`），当前文件蓝色高亮；右只读代码区 13px 等宽、独立背景行号栏、长行自动折行无横向滚动 | `/source` |

长任务（选股 1–3 分钟、盘后追踪、连通性测试）在 Host 侧以单飞后台任务运行，页面每 1.2 秒轮询 `/job`；**面板与 Agent 工具共用同一个任务登记表**，底部状态栏显示运行类型与已用时，完成/失败提示可手动关闭并在 8 秒后自动消失。首次加载/读取明细/读取源码/生成建议时显示骨架屏；接口超时给出明确文案与「重试」。

## Agent 工具

| 工具 | 作用 | 耗时 |
|---|---|---|
| `planner_dashboard` | 精简总览：最新运行、市场环境、账户、计划、观察池、报告列表、回测摘要 | 秒级，只读 |
| `planner_run_detail` | 某次运行的候选/观察名单/计划/市场环境完整明细（`run_date` 可省略取最新） | 秒级，只读 |
| `planner_regime` | 实时市场环境 + 行业强度榜 | 10–40 秒，联网 |
| `planner_run_screen` | 真实执行今日选股并生成计划（`date`/`no_cache`/`no_sector`） | 1–3 分钟，联网，单飞 |
| `planner_track` | 盘后追踪复盘，更新模拟账户并写报告 | 10–40 秒，联网，单飞 |
| `planner_status` | 模拟账户统计、全部计划、成交流水、权益曲线 | 秒级，只读 |
| `planner_report` | 读取已导出的报告文本（`reports`/`alerts`/`backtest`，禁止路径穿越）；省略 `name` 时只列出可用报告清单 | 秒级，只读 |
| `real_portfolio_view` | 读取用户真实持仓台账（现金/持仓/市值/浮盈/总资产/仓位占比），只读 | 秒级 |
| `real_portfolio_add` | 向真实持仓添加/合并加仓（加权平均成本），不改动现金 | 秒级 |
| `real_portfolio_update` | 修改真实持仓的股数/成本/止损止盈/备注（`clear_stop_loss`/`clear_take_profit` 可清除） | 秒级 |
| `real_portfolio_remove` | 从真实持仓删除一只（仅删记录） | 秒级 |
| `real_portfolio_set_cash` | 手动设置真实账户可用现金 | 秒级 |
| `real_portfolio_refresh` | 联网刷新真实持仓现价并重算市值/浮盈/总资产 | 1–10 秒 |
| `position_smart_levels` | 为真实持仓智能推荐止损价与三档止盈价（规则引擎：趋势阶段+浮盈档位+MA5/MA10/成本移动止损+前高/ATR 压力位+分批比例） | 1–10 秒 |
| `position_analysis` | 持仓分析（仅真实持仓）：`mode` auto/intraday/close，返回五维评分、操作意见与触发条件、关键价位、组合总览/操作清单/风险提示 | 1–10 秒 |

所有数字由 Python 引擎（`python -m ashare_planner.bridge <action>`，见 `F:\选股\src\ashare_planner\bridge.py`）计算，Host 插件只做转发、状态汇总与展示；页面与工具共享同一份引擎输出。

**桥接层新增动作（供面板使用，均为本地只读或模拟账户操作）**：`health`（DB/引擎/行情源健康）、`source`（白名单源码读取）、`search`（读本地全市场快照缓存搜索代码/名称，毫秒级）、`quote`（实时行情+日K指标 MA/ATR/20日高低）、`manual_add` / `manual_remove`（复用 `PaperTrader.add_manual_position` / `remove_manual_position`）、`advice`（规则化操作建议：建仓/加仓/持有观察/观察待回踩/减仓/清仓 + 做 T 方案 + 风控纪律 + 依据/风险）、`reports_list`。对应 Web 路由：`/health`、`/source`、`/search`、`/quote`、`/manual/add`、`/manual/remove`、`/advice`、`/reports`。

## V2.0 改造（计划隔离 / 真实盈亏比 / 低吸区间 / 双栏风控锁定）

- **跨日计划隔离**：`Storage.expire_plans_before(latest_run_date)` 把非最新交易日生成、仍未触发的 `watching` 旧计划标为 `expired`（`holding` 保留、`closed` 不动、幂等）；`action_dashboard` 只返回 `run_date == latest_run_date` 的今日计划（另返回 `held_plans / latest_run_date / risk_locked / expired_plans`），历史旧计划不再混入「核心选股列表」。
- **单日新开仓名额**：`TradePlanner.build_plans` 的 `new_today` 会计入 `existing_plans` 中当日（`trade_date/run_date == 今日`）已占用的活跃计划，修复此前每次运行都从 0 计数导致放行 3 只 16% 标的的 Bug；降级分支统一 `_zero_batches`。
- **实时风控熔断**：`allow_new_positions=False` 或 `max_total_position_pct ≤ 0` 时，`build_plans` 与 `build_plan` 强制新计划 `actionable=False / allocated_position_pct=0 / total_shares=0`；`action_dashboard` 在展示层同样打 `risk_locked=True` 并清零仓位。
- **真实阻力位与真实盈亏比**：`v2_analysis.real_resistance_levels()` 取现价上方的真实技术位（20日箱体前高 / 昨日20日高点 / 60日波段高点 / 布林上轨，仅在无结构阻力时退回整数关口）；`analyze_stock` 以最近阻力为 `target_price` 并计算 `risk_reward = (target_price − close) / (close − stop_price)`，删除固定 `12% ÷ 止损幅度` 的旧算法。`_build_plan_v2` 删除「rr < min_rr 则 `trigger + risk×min_rr`」的倒推凑数：第一目标 = 真实阻力，第二目标 = 下一档真实阻力或 +1×ATR，第三目标 = 趋势延伸参考；真实第一目标 rr `< take_profit.min_real_risk_reward (1.5)` 直接降级为观察（`actionable=False`、仓位 0、备注说明），不再上调目标价。
- **买入区间重构**：仅当 `stage == breakout`、大盘非弱势/非降仓/非空仓、`distance_ma20_pct < entry.max_distance_ma20_pct (8%)` 时才走 `breakout` 追高，且 `chase_limit_pct` 收紧为 `entry.breakout_chase_limit_pct (1.5%)`；其余（弱势大盘、偏离过大、非突破形态）走 `dip` 回踩低吸：主买入区间 `[max(MA10, MA20, 止损×1.02), 现价]`，三批 40/35/25 全部 ≤ 现价，区间上沿不高于现价。
- **前端**：`StockTable` 改为 `tableLayout: 'fixed'` + `<colgroup>` 百分比列宽（理由列约 20% 并允许换行/悬浮完整理由），股票列下补行业/涨跌幅/换手；`DashboardView` 默认自动选中第一只常驻双栏（列表 58% + 计划卡 42%）；`planState(plan, posByCode, marketStatus)` 接收顶部 `marketStatus`，`riskLocked` 时状态强制为灰色「风控锁定 / 禁止开仓」、仓位显示 0.0%，卡片同步显示锁定提示。
- **验证**：`tests/test_v2_refactor.py` 覆盖真实阻力、真实 rr 降级、单日名额计数、实时熔断、低吸/突破切换、跨日过期；`tests/test_v2_strategy.py` 已按新语义更新。

## V2.1 持仓策略方案（清仓 / 减仓 / 加仓 / 做T）

- 新增 `src/ashare_planner/position_strategy.py`（纯函数）：`build_strategy()` 为每只真实持仓输出四类结构化方案：
  - **清仓 `clear`**：现价 ≤ 止损价、跌破 MA20 且浮亏 ≤ −5%、放量跌破 20 日平台下沿等任一触发 → 清仓参考价/全部股数/预计实现盈亏/执行方式。
  - **减仓 `reduce`**：三档目标分批（30%/40%/30%，台账止盈价作为第一目标优先）；盘中冲高回落、浮盈≥25% 且加速段锁利 1/3、浮盈≥5% 但跌破 MA20 减半；每档股数按整手向下取整，不足 1 手给出原因。
  - **加仓 `add`**：市场闸门（`allow_new_positions` 且允许总仓位 > 30%）、趋势（站上 MA20/MA60、均线多头）、回踩 MA5/MA10/MA20 ±1.5% 不追高、浮亏 >3% 不摊薄、单票权重 <25%、总仓位 <80%、现金 >20% 底线；任一不满足列入 `blockers` 并展示原因；可行时给出首档/次档价、股数、金额、加仓后加权成本与新止损。
  - **做 T `t_trade`**：持股 ≥200 股、5 日振幅 ≥2%、距止损 ≥1%、非涨跌停；优先**反 T**（底仓 1/3 先高抛后回补），给出高抛/回补价（现价×半振幅 与 MA5+0.5×ATR / MA10 取锚）、股数、预计价差、佣金+印花税+过户费+滑点估算与扣费后净收益、T+1 约束与失败应对；现金充足且现价处于日内低位时附正 T 备选。
- `position_analysis.analyze_position()` 新增 `market/portfolio/strategy_cfg` 参数，返回 `strategy` 字段并保留 `t_ok/t_plan/t_reason` 兼容字段（由策略引擎填充）；`summarize_portfolio` 新增 `strategy_counts` 与「策略方案汇总」提示，`action_list` 带 `badges / strategy_summary`。
- `bridge.action_position_analysis()` 传入大盘状态、真实台账现金/总资产与 `tracker.simulation` 费率、`trade_planner.risk_limits` 仓位约束。
- 前端 `StrategyPanel`：逐股卡片新增四列策略面板（清仓/减仓/加仓/做T），显示可行徽章、关键价位、股数与金额、触发条件、不可加仓原因、做 T 费用与失败应对；操作清单「操作意见」列追加可行策略徽章；无策略字段时回退旧的单行做 T 文本。
- 测试：新增 `tests/test_position_strategy.py`（8 项：清仓触发/深亏破位、减仓档位与触发、冲高回落/破位减半、加仓合规与各类 blocker、做T费用/T+1/涨停/不足200股/振幅不足/止损区、分析集成与组合汇总）；`real-portfolio.mjs` 增加 `strategy` 断言。

## 配置

`cordis.patch.yml` 中 `stock-planner` 行的 `config.root` 指向引擎根目录；留空时插件自动识别为「本插件目录的上一级」（即仓库根目录，本机为 `F:/选股`）。优先级：环境变量 `ASHARE_PLANNER_ROOT` > `config.root` > 插件父目录；`ASHARE_PLANNER_PYTHON` 可指定解释器，默认使用 `<repo>/.venv/Scripts/python.exe`（Linux/macOS 为 `<repo>/.venv/bin/python`）。

## 数据与限制

- 数据留在本机：`F:\选股\data\db\stock_planner.sqlite3`、`data\exports\reports|alerts|backtest`、`data\cache`；插件不复制、不上传。
- 面板的「盘后追踪」会真实拉取最新行情并写入模拟账户与报告（与原桌面端同一逻辑）；「开始选股」会联网抓取全市场数据并覆盖当日选股运行与计划（已有活跃计划沿用）。
- 仅用于个人研究与模拟追踪，不构成投资建议，不自动下单。
- 原项目 SQLite 在 2026-12-19 曾损坏（`equity_curve` 页异常），已备份为 `data/db/backups/stock_planner.corrupt-20261219.sqlite3` 并重建；全部可读行保留，权益曲线从 `tracker_runs.report_json` 恢复。

## 验证

```powershell
cd F:\选股\dsh-stock-planner
node test/smoke.mjs           # 桥接层：解析、超时、单飞、路径穿越
node test/host-smoke.mjs      # Host 注册：7 个工具 + Web 路由 + 跨站拒绝 + 卸载清理
node test/job-regression.mjs  # 任务登记：Agent 工具任务在 /job 可见、单飞 BUSY、内部载荷不外泄、/reports 清单
node test/tool-schema.mjs     # 7 个工具的 parameters 都是合法 JSON Schema
node --check client.js
```
