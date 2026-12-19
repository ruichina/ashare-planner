/**
 * dsh-stock-planner — DSH Host plugin for the local A-share stock planner.
 *
 * Tools (all numbers are computed by the Python engine, never by the model):
 * - planner_dashboard : latest screen run, market regime, account, plans, positions, reports, backtest summary
 * - planner_regime    : live market environment + 31-industry strength board
 * - planner_run_screen: run today's screen for real (slow, network, single-flight)
 * - planner_track     : after-close tracking of active plans (network, single-flight)
 * - planner_status    : paper account, plans, trades, equity curve
 * - planner_report    : read a generated markdown/CSV/JSON report
 *
 * Web routes under /api/dsh-stock-planner/* feed client.js. They are registered
 * on the authenticated connection channel so they inherit the Host fence.
 */
import { BridgeError, createGate, resolvePython, resolveRoot, runBridge } from './lib/bridge.js'

export const name = 'dsh-stock-planner'
export const inject = ['tools']

const API_PREFIX = '/api/dsh-stock-planner'

function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      'cache-control': 'no-store',
      'content-type': 'application/json; charset=utf-8',
    },
  })
}

function failureEnvelope(error, fallbackCode) {
  const code = error?.code ?? fallbackCode ?? 'FAILED'
  const message = error?.message ?? String(error)
  return { ok: false, error: `${code}: ${message}` }
}

/** Read a JSON body from whichever request object the fetch registry hands over. */
async function readJsonBody(request) {
  if (request === undefined || request === null) return {}
  const parse = (text) => {
    const trimmed = String(text ?? '').trim()
    if (trimmed === '') return {}
    try {
      return JSON.parse(trimmed)
    } catch {
      throw new BridgeError('请求体不是合法 JSON', 'BAD_BODY')
    }
  }
  if (typeof request.json === 'function') {
    try {
      return await request.json()
    } catch (error) {
      if (error instanceof SyntaxError) return {}
      throw error
    }
  }
  if (typeof request.on === 'function') {
    const chunks = []
    await new Promise((resolve, reject) => {
      request.on('data', (chunk) => {
        chunks.push(chunk)
        if (Buffer.concat(chunks).length > 65536) reject(new BridgeError('请求体超过 64KB', 'BAD_BODY'))
      })
      request.on('end', resolve)
      request.on('error', reject)
    })
    return parse(Buffer.concat(chunks).toString('utf8'))
  }
  if (typeof request.text === 'function') return parse(await request.text())
  return {}
}

/** Reject writes that a browser labels as coming from another site. */
function sameOrigin(request) {
  const headers = request?.headers
  const read = (key) => (typeof headers?.get === 'function' ? headers.get(key) : headers?.[key])
  const site = read('sec-fetch-site')
  if (site === undefined || site === null || site === '') return true
  return site === 'same-origin' || site === 'none' || site === 'same-site'
}

function renderJson(_args, value) {
  return [{ type: 'text', text: JSON.stringify(value, null, 2) }]
}

/** Compact summary of a finished background job for the Web panel. */
function summarizeJob(kind, value) {
  if (kind === 'screen') {
    const stats = value?.stats ?? {}
    return {
      trade_date: value?.trade_date ?? null,
      strategy: stats.strategy ?? null,
      candidates: Array.isArray(value?.candidates) ? value.candidates.length : 0,
      watchlist: Array.isArray(value?.watchlist) ? value.watchlist.length : 0,
      plans: Array.isArray(value?.plans) ? value.plans.length : 0,
      report_path: value?.report_path ?? null,
    }
  }
  if (kind === 'track') {
    const report = value?.report ?? {}
    return {
      trade_date: report.trade_date ?? null,
      events: Array.isArray(report.events) ? report.events.length : 0,
      prices: report.prices ? Object.keys(report.prices).length : 0,
      report_path: value?.report_path ?? null,
    }
  }
  if (kind === 'test') {
    const results = Array.isArray(value?.results) ? value.results : []
    return { total: results.length, ok: results.filter((r) => r.ok).length }
  }
  return null
}

/**
 * Shared output schema: every tool returns `{ok:true, ...}` or `{ok:false, error}`
 * (error is a "CODE: message" string). Output schemas are the value DSL, where
 * `required` is not an author keyword, so properties are declared open.
 */
const baseProps = {
  ok: { type: 'boolean' },
  error: { type: 'string' },
}

export function apply(ctx, config) {
  const settings = config ?? {}
  const gate = createGate()
  /** Last long-running job, polled by the Web panel via GET /job. */
  let job = null
  let jobSeq = 0

  /** Start a single-flight background job; resolves immediately with the job snapshot. */
  /**
   * Launch one tracked background job. Shared by Web routes and long-running
   * Agent tools, so the panel can follow a job started by the agent and the
   * tool can wait for a job started from the panel.
   */
  const launchJob = (kind, task) => {
    if (gate.busy) throw new BridgeError('已有选股/追踪任务正在运行，请等待它完成', 'BUSY')
    const id = ++jobSeq
    const snapshot = { id, kind, status: 'running', started_at: new Date().toISOString(), finished_at: null, summary: null, error: null }
    job = snapshot
    // gate.run throws synchronously only if busy; the task itself runs detached.
    const done = gate.run(async () => {
      try {
        const value = await task()
        snapshot.status = 'done'
        snapshot.finished_at = new Date().toISOString()
        snapshot.summary = summarizeJob(kind, value)
        // The connectivity test result is small; keep it for the 数据源 view.
        if (kind === 'test') snapshot.results = Array.isArray(value?.results) ? value.results : []
        return { ok: true, ...(value ?? {}) }
      } catch (error) {
        snapshot.status = 'error'
        snapshot.finished_at = new Date().toISOString()
        snapshot.error = { code: error?.code ?? 'JOB_FAILED', message: error?.message ?? String(error) }
        ctx.logger?.warn?.('dsh-stock-planner: job %s failed: %s', kind, snapshot.error.message)
        return { ok: false, error: `${snapshot.error.code}: ${snapshot.error.message}` }
      }
    })
    return { snapshot, done }
  }

  /** Start a Web-initiated job and return its public snapshot immediately. */
  const startJob = (kind, task) => {
    const { snapshot } = launchJob(kind, task)
    return { started: true, job: publicJob(snapshot) }
  }

  // A job left 'running' when the plugin unloads will never finish; clear it
  // so a reloaded panel does not poll a ghost job forever.
  ctx.effect(() => () => {
    if (job && job.status === 'running') job = null
  }, 'dsh-stock-planner: reset tracked job on unload')

  const publicJob = (snapshot) => (snapshot === null ? { status: 'idle' } : { ...snapshot })

  const engine = () => {
    const root = resolveRoot(settings)
    const python = resolvePython(root, settings)
    return { root, python }
  }

  /** Run a bridge action with the shared engine options. */
  const call = async (action, payload = {}, options = {}) => {
    const { root, python } = engine()
    return runBridge(action, payload, { root, python, timeoutMs: options.timeoutMs ?? 60000, signal: options.signal })
  }

  ctx.effect(() => {
    const disposers = []
    const register = (definition) => disposers.push(ctx.tools.register(definition))

    register({
      name: 'planner_dashboard',
      description:
        '选股工作台总览（只读）：返回本地选股系统的最新选股运行（交易日、策略、市场环境、主线行业、筛选漏斗、候选/可执行数量）、'
        + '用户真实持仓台账 real_portfolio（可用现金 cash、持仓列表、总资产 total_assets、浮动盈亏，数据来自本机真实持仓文件，不是模拟数据）、'
        + '独立的模拟追踪账户 account（仅用于策略回测追踪）、全部交易计划（触发价、止损、三档止盈、建议仓位、是否可执行）、'
        + '追踪池状态、报告列表、回测摘要与当前配置。所有数字来自原 Python 选股引擎的 SQLite/台账文件与导出文件，模型不需要也不应自行计算。'
        + '想深入某次运行的候选明细用 planner_run_detail；想看实时市场与行业强度用 planner_regime；'
        + '要查看或修改真实持仓/现金用 real_portfolio_view / real_portfolio_add / real_portfolio_update / real_portfolio_set_cash。',
      parameters: { type: 'object', properties: {}, additionalProperties: false },
      output: {
        schema: {
          type: 'object',
          additionalProperties: true,
          properties: { ...baseProps },
        },
        render: renderJson,
      },
      timeoutMs: 60000,
      execute: async (_args, exec) => {
        try {
          return { ok: true, ...(await call('dashboard', { compact: true }, { timeoutMs: 55000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'DASHBOARD_FAILED')
        }
      },
    })

    register({
      name: 'planner_run_detail',
      description:
        '读取某次选股运行的完整明细：可执行候选（评分、评级、行业、现价、入选理由、v2 六维子分/趋势阶段/相对强度/ATR止损/盈亏比等 metrics）、'
        + '研究用观察名单（watch_only）、该次运行生成的交易计划（含分批建仓 batches、止损、三档止盈 targets、仓位与风险预算、备注）以及市场环境与筛选漏斗。'
        + '不传 run_date 时返回最近一次运行。',
      parameters: {
        type: 'object',
        properties: {
          run_date: { type: 'string', description: '可选：交易日 YYYY-MM-DD，例如 "2026-12-18"；省略则取最新一次。' },
        },
        additionalProperties: false,
      },
      output: {
        schema: { type: 'object', additionalProperties: true, properties: { ...baseProps } },
        render: renderJson,
      },
      timeoutMs: 60000,
      execute: async (args, exec) => {
        try {
          return { ok: true, ...(await call('run_detail', { run_date: args?.run_date }, { timeoutMs: 55000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'RUN_DETAIL_FAILED')
        }
      },
    })

    register({
      name: 'planner_regime',
      description:
        '实时市场环境与行业强度榜（等同原系统 main.py --action regime，会联网取行情，约数秒）：返回 v2 市场环境（regime、score、allow_long、block_reasons、'
        + '指数相对 MA20/MA60、全市场涨跌家数与涨停跌停）以及腾讯行业排行的 31 个申万一级行业（当日/5日/20日相对强度、上涨占比、主力净流入、是否主线）。'
        + '仅供研究参考，不构成投资建议。',
      parameters: { type: 'object', properties: {}, additionalProperties: false },
      output: {
        schema: { type: 'object', additionalProperties: true, properties: { ...baseProps } },
        render: renderJson,
      },
      timeoutMs: 120000,
      execute: async (_args, exec) => {
        try {
          return { ok: true, ...(await call('regime', {}, { timeoutMs: 110000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'REGIME_FAILED')
        }
      },
    })

    register({
      name: 'planner_run_screen',
      description:
        '执行一次真实的今日选股并生成交易计划（等同 main.py --action screen）：联网抓取腾讯/新浪行情，全市场快照→主线板块→日K分析→评分→落库 SQLite→导出 Markdown/CSV，'
        + '耗时约 1–3 分钟。返回交易日、市场环境、筛选漏斗、候选、计划与观察名单及报告路径。同一时间只允许一个任务运行，重复调用会返回 BUSY。'
        + 'no_cache=true 忽略缓存强制真实请求；no_sector=true 跳过板块深度数据。',
      parameters: {
        type: 'object',
        properties: {
          date: { type: 'string', description: '可选：交易日 YYYY-MM-DD，默认今天。' },
          no_cache: { type: 'boolean', description: '可选：忽略缓存强制真实请求。' },
          no_sector: { type: 'boolean', description: '可选：跳过板块深度数据。' },
        },
        additionalProperties: false,
      },
      output: {
        schema: { type: 'object', additionalProperties: true, properties: { ...baseProps } },
        render: renderJson,
      },
      timeoutMs: 420000,
      execute: async (args, exec) => {
        try {
          // Registered as a tracked job so the Web panel shows the same
          // progress and completion notice as a panel-started run.
          const { done } = launchJob('screen', () => call('screen', { date: args?.date, no_cache: args?.no_cache === true, no_sector: args?.no_sector === true }, { timeoutMs: 400000, signal: exec?.signal }))
          return await done
        } catch (error) {
          return failureEnvelope(error, 'SCREEN_FAILED')
        }
      },
    })

    register({
      name: 'planner_track',
      description:
        '盘后追踪复盘（等同 main.py --action track）：拉取最新价，按计划点位判定触发买入/止损警报/止盈提醒，更新模拟账户与权益曲线，写入 daily_track 报告与 alerts JSON。'
        + '耗时约 10–40 秒。同一时间只允许一个任务运行。',
      parameters: {
        type: 'object',
        properties: {
          date: { type: 'string', description: '可选：交易日 YYYY-MM-DD，默认今天。' },
          no_cache: { type: 'boolean', description: '可选：忽略缓存强制真实请求。' },
        },
        additionalProperties: false,
      },
      output: {
        schema: { type: 'object', additionalProperties: true, properties: { ...baseProps } },
        render: renderJson,
      },
      timeoutMs: 180000,
      execute: async (args, exec) => {
        try {
          const { done } = launchJob('track', () => call('track', { date: args?.date, no_cache: args?.no_cache === true }, { timeoutMs: 170000, signal: exec?.signal }))
          return await done
        } catch (error) {
          return failureEnvelope(error, 'TRACK_FAILED')
        }
      },
    })

    register({
      name: 'planner_status',
      description:
        '查看模拟追踪账户与交易计划概况（等同 main.py --action status）：模拟账户统计（初始资金、现金、持仓市值、总权益、收益率、已实现/浮动盈亏、胜率、持仓/观察计数）、'
        + '全部计划、模拟成交流水与每日权益曲线。注意：这是策略回测用的模拟追踪账户，不是用户的真实持仓；真实持仓请用 real_portfolio_view。只读，不联网。',
      parameters: { type: 'object', properties: {}, additionalProperties: false },
      output: {
        schema: { type: 'object', additionalProperties: true, properties: { ...baseProps } },
        render: renderJson,
      },
      timeoutMs: 60000,
      execute: async (_args, exec) => {
        try {
          return { ok: true, ...(await call('status', {}, { timeoutMs: 55000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'STATUS_FAILED')
        }
      },
    })

    register({
      name: 'planner_report',
      description:
        '读取原系统已导出的报告文件内容：kind=reports 可选 daily_plan_YYYY-MM-DD.md / daily_track_YYYY-MM-DD.md / candidates_*.csv / plans_*.csv；'
        + 'kind=alerts 为 alerts_YYYY-MM-DD.json；kind=backtest 为 backtest_latest.md / backtest_latest.json。先调用 planner_dashboard 查看可用文件名。',
      parameters: {
        type: 'object',
        properties: {
          name: { type: 'string', description: '报告文件名，例如 "daily_plan_2026-12-18.md"；省略时只列出可用报告，不读取内容。' },
          kind: { type: 'string', enum: ['reports', 'alerts', 'backtest'], description: '目录类型，默认 reports。' },
        },
        additionalProperties: false,
      },
      output: {
        schema: { type: 'object', additionalProperties: true, properties: { ...baseProps } },
        render: renderJson,
      },
      timeoutMs: 60000,
      execute: async (args, exec) => {
        try {
          const hasName = typeof args?.name === 'string' && args.name.trim() !== ''
          if (!hasName) {
            const listed = await call('reports_list', {}, { timeoutMs: 55000, signal: exec?.signal })
            return { ok: true, ...listed }
          }
          return { ok: true, ...(await call('report', { name: args.name, kind: args?.kind ?? 'reports' }, { timeoutMs: 55000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'REPORT_FAILED')
        }
      },
    })

    const realOutput = {
      schema: { type: 'object', additionalProperties: true, properties: { ...baseProps } },
      render: renderJson,
    }

    register({
      name: 'real_portfolio_view',
      description:
        '读取用户真实持仓台账（不是模拟账户）：可用现金 cash、持仓列表（代码/名称/成本价 cost_price/股数 shares/现价 last_price/市值 market_value/浮动盈亏 pnl 与 pnl_pct/止损止盈/备注）、'
        + '持仓市值合计 market_value、浮动盈亏合计 pnl、总资产 total_assets（现金 + 市值）、仓位占比 position_pct。只读、不联网。',
      parameters: { type: 'object', properties: {}, additionalProperties: false },
      output: realOutput,
      timeoutMs: 30000,
      execute: async (_args, exec) => {
        try {
          return { ok: true, ...(await call('real_portfolio', {}, { timeoutMs: 25000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'REAL_PORTFOLIO_FAILED')
        }
      },
    })

    register({
      name: 'real_portfolio_add',
      description:
        '向真实持仓台账添加一只股票（同一代码再次添加会按加权平均成本合并加仓，累加股数）。只记录真实持仓，不会改动现金、不会产生模拟成交。'
        + 'code 为 6 位数字；shares 为正整数；cost_price 为成本价（元）；stop_loss/take_profit/note 可选。',
      parameters: {
        type: 'object',
        properties: {
          code: { type: 'string', description: '6 位股票代码，如 "002268"。' },
          name: { type: 'string', description: '可选：股票名称，留空自动用本地快照/行情补全。' },
          shares: { type: 'number', description: '持股数（正整数，单位：股）。' },
          cost_price: { type: 'number', description: '成本价（元/股，大于 0）。' },
          stop_loss: { type: 'number', description: '可选：止损价（元）。' },
          take_profit: { type: 'number', description: '可选：止盈价（元）。' },
          note: { type: 'string', description: '可选：备注。' },
        },
        required: ['code', 'shares', 'cost_price'],
        additionalProperties: false,
      },
      output: realOutput,
      timeoutMs: 40000,
      execute: async (args, exec) => {
        try {
          return { ok: true, ...(await call('real_add', { code: args?.code, name: args?.name, shares: args?.shares, cost_price: args?.cost_price, stop_loss: args?.stop_loss, take_profit: args?.take_profit, note: args?.note, source: 'agent' }, { timeoutMs: 35000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'REAL_ADD_FAILED')
        }
      },
    })

    register({
      name: 'real_portfolio_update',
      description:
        '修改真实持仓台账中的一条记录（按 6 位 code 定位）：可改 shares 股数、cost_price 成本价、stop_loss 止损价、take_profit 止盈价、note 备注；只传需要修改的字段；清除止损/止盈用 clear_stop_loss/clear_take_profit=true。不改动现金。',
      parameters: {
        type: 'object',
        properties: {
          code: { type: 'string', description: '6 位股票代码。' },
          shares: { type: 'number', description: '可选：新的持股数（正整数）。' },
          cost_price: { type: 'number', description: '可选：新的成本价（元）。' },
          stop_loss: { type: 'number', description: '可选：新的止损价（元，大于 0）。' },
          take_profit: { type: 'number', description: '可选：新的止盈价（元，大于 0）。' },
          clear_stop_loss: { type: 'boolean', description: '可选：传 true 清除止损价。' },
          clear_take_profit: { type: 'boolean', description: '可选：传 true 清除止盈价。' },
          note: { type: 'string', description: '可选：备注。' },
        },
        required: ['code'],
        additionalProperties: false,
      },
      output: realOutput,
      timeoutMs: 30000,
      execute: async (args, exec) => {
        try {
          const payload = { code: args?.code }
          for (const k of ['shares', 'cost_price', 'stop_loss', 'take_profit', 'note']) if (args?.[k] !== undefined) payload[k] = args[k]
          if (args?.clear_stop_loss === true) payload.stop_loss = null
          if (args?.clear_take_profit === true) payload.take_profit = null
          return { ok: true, ...(await call('real_update', payload, { timeoutMs: 25000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'REAL_UPDATE_FAILED')
        }
      },
    })

    register({
      name: 'real_portfolio_remove',
      description: '从真实持仓台账删除一只股票（仅删除记录，不产生模拟成交、不影响现金）。code 为 6 位数字。',
      parameters: {
        type: 'object',
        properties: { code: { type: 'string', description: '6 位股票代码。' } },
        required: ['code'],
        additionalProperties: false,
      },
      output: realOutput,
      timeoutMs: 30000,
      execute: async (args, exec) => {
        try {
          return { ok: true, ...(await call('real_remove', { code: args?.code }, { timeoutMs: 25000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'REAL_REMOVE_FAILED')
        }
      },
    })

    register({
      name: 'real_portfolio_set_cash',
      description: '手动设置真实账户的可用现金余额（元，>= 0）。只保存现金数字，不会根据持仓自动扣款或回款。',
      parameters: {
        type: 'object',
        properties: { cash: { type: 'number', description: '可用现金（元），不小于 0。' } },
        required: ['cash'],
        additionalProperties: false,
      },
      output: realOutput,
      timeoutMs: 30000,
      execute: async (args, exec) => {
        try {
          return { ok: true, ...(await call('real_cash', { cash: args?.cash }, { timeoutMs: 25000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'REAL_CASH_FAILED')
        }
      },
    })

    register({
      name: 'real_portfolio_refresh',
      description: '用实时行情（腾讯主源，新浪兜底）刷新真实持仓台账中全部持仓的现价 last_price，并按现价重算市值、浮动盈亏、盈亏率与总资产。联网，约 1–10 秒。',
      parameters: { type: 'object', properties: {}, additionalProperties: false },
      output: realOutput,
      timeoutMs: 60000,
      execute: async (_args, exec) => {
        try {
          return { ok: true, ...(await call('real_refresh', {}, { timeoutMs: 50000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'REAL_REFRESH_FAILED')
        }
      },
    })

    register({
      name: 'position_smart_levels',
      description:
        '为用户的真实持仓智能推荐止损价与三档止盈价（规则引擎：趋势阶段 + 浮盈档位 + MA5/MA10/成本移动止损 + 前高/ATR 压力位 + 分批减仓比例 + 盈亏比 + 依据与风险）。'
        + '不传 code 分析全部真实持仓；联网取实时行情与日K（约 1–10 秒）。只给研究参考，不自动修改台账、不自动下单。',
      parameters: {
        type: 'object',
        properties: { code: { type: 'string', description: '可选：只分析这一只 6 位代码；省略分析全部真实持仓。' } },
        additionalProperties: false,
      },
      output: realOutput,
      timeoutMs: 90000,
      execute: async (args, exec) => {
        try {
          return { ok: true, ...(await call('smart_levels', args?.code ? { code: args.code } : {}, { timeoutMs: 85000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'SMART_LEVELS_FAILED')
        }
      },
    })

    register({
      name: 'position_analysis',
      description:
        '持仓分析（只分析真实持仓台账里的股票，不分析追踪池/候选股）：结合实时行情与日K指标，给出每只持仓的五维评分（趋势30/动能20/相对强度15/风险收益20/持仓盈亏15）、'
        + '操作意见（止损/减仓/止盈/冲高回落/持有观察/可做T/观察）与触发条件、建议止损价与三档止盈价，以及组合级总览与操作清单。'
        + 'mode: auto（按当前交易时段自动选 intraday 或 close）/ intraday（盘中实时口径）/ close（收盘综合口径）；code 可选只分析一只。联网约 1–10 秒。只给研究参考，不自动下单、不改台账。',
      parameters: {
        type: 'object',
        properties: {
          mode: { type: 'string', enum: ['auto', 'intraday', 'close'], description: '分析模式，默认 auto。' },
          code: { type: 'string', description: '可选：只分析这一只 6 位代码。' },
        },
        additionalProperties: false,
      },
      output: realOutput,
      timeoutMs: 90000,
      execute: async (args, exec) => {
        try {
          return { ok: true, ...(await call('position_analysis', { mode: args?.mode || 'auto', ...(args?.code ? { code: args.code } : {}) }, { timeoutMs: 85000, signal: exec?.signal })) }
        } catch (error) {
          return failureEnvelope(error, 'POSITION_ANALYSIS_FAILED')
        }
      },
    })

    return () => {
      for (const dispose of disposers.splice(0)) dispose?.()
    }
  }, 'dsh-stock-planner: planner_* tools + real_portfolio_* tools + position_smart_levels + position_analysis')

  // Web API used by client.js. Registered on the authenticated Web channel so
  // it inherits the Host/Origin fence.
  ctx.inject(['connection'], (scoped) => {
    const connection = scoped.get('connection')
    const registry = connection?.fetch
    if (registry === undefined || typeof registry.register !== 'function') {
      ctx.logger?.warn?.('dsh-stock-planner: Web panel unavailable (no connection.fetch service)')
      return
    }
    const disposers = []

    const route = (path, handler, { methods = ['GET', 'POST'], timeoutMs = 60000 } = {}) => {
      disposers.push(registry.register({
        path: `${API_PREFIX}${path}`,
        methods,
        requestBody: 'buffered',
        fetch: async (request) => {
          try {
            const body = request === undefined || request === null ? {} : await readJsonBody(request)
            // Enforce the route's own budget so a stuck engine call cannot hold
            // the browser request open indefinitely.
            let timer = null
            let value
            try {
              value = await Promise.race([
                handler(body ?? {}, request),
                new Promise((_, reject) => {
                  timer = setTimeout(() => reject(new BridgeError(`请求超时（${Math.round(timeoutMs / 1000)} 秒）：${path}`, 'TIMEOUT')), timeoutMs)
                }),
              ])
            } finally {
              if (timer) clearTimeout(timer)
            }
            return jsonResponse({ ok: true, value })
          } catch (error) {
            return jsonResponse({
              ok: false,
              error: { code: error?.code ?? 'REQUEST_FAILED', message: error?.message ?? String(error) },
            }, error?.code === 'BUSY' ? 409 : 200)
          }
        },
      }))
    }

    const rejectCrossSite = (request) => {
      if (!sameOrigin(request)) throw new BridgeError('拒绝跨站写入', 'FORBIDDEN')
    }

    // Panel data: full dashboard (plans, positions, events, equity curve, backtest with curves).
    route('/dashboard', async () => call('dashboard', {}, { timeoutMs: 55000 }))

    // One run's candidates/plans.
    route('/run', async (body) => call('run_detail', { run_date: body?.run_date }, { timeoutMs: 55000 }))

    // Live market + industry board.
    route('/regime', async () => call('regime', {}, { timeoutMs: 110000 }), { timeoutMs: 110000 })

    // Long jobs run detached and are polled via GET /job, so a slow screen
    // (1-3 min) never holds a single HTTP request open.
    route('/screen', async (body, request) => {
      rejectCrossSite(request)
      return startJob('screen', () => call('screen', { date: body?.date, no_cache: body?.no_cache === true, no_sector: body?.no_sector === true }, { timeoutMs: 400000 }))
    }, { methods: ['POST'], timeoutMs: 15000 })

    route('/track', async (body, request) => {
      rejectCrossSite(request)
      return startJob('track', () => call('track', { date: body?.date, no_cache: body?.no_cache === true }, { timeoutMs: 170000 }))
    }, { methods: ['POST'], timeoutMs: 15000 })

    // Data-source connectivity check (read-only test of Tencent/Sina).
    route('/test', async (_body, request) => {
      rejectCrossSite(request)
      return startJob('test', () => call('test', {}, { timeoutMs: 110000 }))
    }, { methods: ['POST'], timeoutMs: 15000 })

    route('/job', async () => publicJob(job), { methods: ['GET', 'POST'], timeoutMs: 10000 })

    // Report text reader (path-traversal safe on the Python side).
    route('/report', async (body) => call('report', { name: body?.name, kind: body?.kind ?? 'reports' }, { timeoutMs: 30000 }))

    // Read-only file inventory for the reports view (no directory creation).
    route('/reports', async () => call('reports_list', {}, { timeoutMs: 30000 }))

    // Engine health for the top status bar: DB readable, quote source priority, latest report.
    route('/health', async () => call('health', {}, { timeoutMs: 15000 }), { methods: ['GET', 'POST'], timeoutMs: 20000 })

    // Read-only whitelist reader for the embedded source viewer (no network, no writes).
    route('/source', async (body) => call('source', { name: body?.name }, { timeoutMs: 15000 }), { methods: ['POST'], timeoutMs: 20000 })

    // Manual simulated positions: add/add-on (same PaperTrader.add_manual_position as the desktop app) and remove.
    route('/manual/add', async (body, request) => {
      rejectCrossSite(request)
      return call('manual_add', { code: body?.code, name: body?.name, shares: body?.shares, cost_price: body?.cost_price, stop_loss: body?.stop_loss, take_profit: body?.take_profit, note: body?.note }, { timeoutMs: 30000 })
    }, { methods: ['POST'], timeoutMs: 35000 })

    route('/manual/remove', async (body, request) => {
      rejectCrossSite(request)
      return call('manual_remove', { plan_id: body?.plan_id }, { timeoutMs: 20000 })
    }, { methods: ['POST'], timeoutMs: 25000 })

    // Stock lookup (local snapshot) for the manual-add dialog.
    route('/search', async (body) => call('search', { query: body?.query }, { timeoutMs: 20000 }), { methods: ['POST'], timeoutMs: 25000 })

    // Live quote + daily indicators for one code (fills the manual-add form).
    route('/quote', async (body) => call('quote', { code: body?.code }, { timeoutMs: 30000 }), { methods: ['POST'], timeoutMs: 35000 })

    // Rule-based action advice for a holding or candidate: 建仓/加仓/做T/减仓/清仓/持有观察.
    route('/advice', async (body) => call('advice', { code: body?.code, plan_id: body?.plan_id, kind: body?.kind, cost: body?.cost, shares: body?.shares, stop: body?.stop }, { timeoutMs: 60000 }), { methods: ['POST'], timeoutMs: 65000 })

    // Real portfolio ledger (the user's actual holdings + manually set cash). Stored in
    // <root>/data/portfolio/real_portfolio.json; completely separate from the paper account.
    route('/real/add', async (body, request) => {
      rejectCrossSite(request)
      return call('real_add', { code: body?.code, name: body?.name, shares: body?.shares, cost_price: body?.cost_price, stop_loss: body?.stop_loss, take_profit: body?.take_profit, note: body?.note, source: body?.source, plan_id: body?.plan_id }, { timeoutMs: 20000 })
    }, { methods: ['POST'], timeoutMs: 25000 })

    route('/real/update', async (body, request) => {
      rejectCrossSite(request)
      return call('real_update', { id: body?.id, code: body?.code, name: body?.name, shares: body?.shares, cost_price: body?.cost_price, stop_loss: body?.stop_loss, take_profit: body?.take_profit, note: body?.note }, { timeoutMs: 15000 })
    }, { methods: ['POST'], timeoutMs: 20000 })

    route('/real/remove', async (body, request) => {
      rejectCrossSite(request)
      return call('real_remove', { id: body?.id, code: body?.code }, { timeoutMs: 15000 })
    }, { methods: ['POST'], timeoutMs: 20000 })

    route('/real/cash', async (body, request) => {
      rejectCrossSite(request)
      return call('real_cash', { cash: body?.cash }, { timeoutMs: 15000 })
    }, { methods: ['POST'], timeoutMs: 20000 })

    route('/real/refresh', async (_body, request) => {
      rejectCrossSite(request)
      return call('real_refresh', {}, { timeoutMs: 45000 })
    }, { methods: ['POST'], timeoutMs: 50000 })

    // Smart stop-loss / take-profit recommendation for real positions (rule engine in Python).
    route('/real/levels', async (body) => call('smart_levels', body?.code ? { code: body.code } : {}, { timeoutMs: 85000 }), { methods: ['POST'], timeoutMs: 90000 })

    // Position analysis tab: real holdings only, intraday/close modes, live quotes + daily indicators.
    route('/analysis', async (body) => call('position_analysis', { mode: body?.mode || 'auto', ...(body?.code ? { code: body.code } : {}) }, { timeoutMs: 85000 }), { methods: ['POST'], timeoutMs: 90000 })

    return () => {
      for (const dispose of disposers.splice(0)) dispose?.()
    }
  })
}
