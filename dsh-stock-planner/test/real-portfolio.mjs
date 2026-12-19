// End-to-end test for the real-portfolio ledger: Agent tools + Web routes share
// one Python implementation and persist to an isolated temp file (never the
// user's real ledger). Network refresh is exercised only for a fake code so it
// stays offline-safe; persistence/validation run against the real engine.
import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const pkgDir = fileURLToPath(new URL('..', import.meta.url))
const repoRoot = fileURLToPath(new URL('../..', import.meta.url))
// Work inside the repo's ignored .tmp so the Python child can write there on every platform.
mkdirSync(join(repoRoot, '.tmp'), { recursive: true })
const work = mkdtempSync(join(repoRoot, '.tmp', 'sp-real-'))
const ledgerFile = join(work, 'real_portfolio.json')
const legacyFile = join(work, 'legacy_ledger.json')
writeFileSync(legacyFile, JSON.stringify({
  version: 1,
  positions: [{ code: '002268', name: '电科网安', price: 18.4126, quantity: 200, last_price: 27.57, opened_at: '2026-12-07T15:56:58.573Z', updated_at: '2026-12-18T19:34:10.410Z' }],
}), 'utf8')
process.env.ASHARE_REAL_PORTFOLIO_FILE = ledgerFile
process.env.DSH_STOCK_TRACKER_LEDGER = legacyFile

const mod = await import(pathToFileURL(join(pkgDir, 'index.js')).href)
const tools = new Map()
const routes = new Map()
const disposers = []
const effects = []
const ctx = {
  logger: { info() {}, warn() {}, error() {} },
  effect(fn) { const d = fn(); if (typeof d === 'function') effects.push(d) },
  inject(_services, cb) {
    const cleanup = cb({ get: (k) => (k === 'connection' ? { fetch: { register: (r) => { routes.set(r.path, r); return () => routes.delete(r.path) } } } : undefined) })
    if (typeof cleanup === 'function') disposers.push(cleanup)
  },
  tools: { register: (t) => { tools.set(t.name, t); return () => tools.delete(t.name) } },
}
mod.apply(ctx, { root: repoRoot.replace(/[\\/]+$/, '').replace(/\\/g, '/') })

const call = async (name, args = {}) => tools.get(name).execute(args, { signal: new AbortController().signal })
const post = async (path, body, site = 'same-origin') => {
  const route = routes.get('/api/dsh-stock-planner' + path)
  assert.ok(route, `route ${path}`)
  const res = await route.fetch(new Request('http://127.0.0.1:3080/api/dsh-stock-planner' + path, {
    method: 'POST', headers: { 'content-type': 'application/json', 'sec-fetch-site': site }, body: JSON.stringify(body ?? {}),
  }))
  return { status: res.status, json: await res.json() }
}

try {
  // 1. first read imports the legacy real ledger, does not write yet
  const v0 = await call('real_portfolio_view')
  assert.equal(v0.ok, true)
  assert.equal(v0.portfolio.position_count, 1)
  assert.equal(v0.portfolio.positions[0].code, '002268')
  assert.equal(v0.portfolio.positions[0].shares, 200)
  assert.equal(v0.portfolio.cash, 0)
  assert.equal(v0.portfolio.cash_set, false)
  assert.equal(v0.portfolio.total_assets, 5514)
  assert.equal(existsSync(ledgerFile), false, 'read must not create the file')
  assert.equal(JSON.parse(readFileSync(legacyFile, 'utf8')).positions.length, 1, 'legacy ledger untouched')

  // 2. dashboard exposes the real portfolio (separate from the paper account)
  const dash = await post('/dashboard', {})
  assert.equal(dash.json.ok, true)
  assert.equal(dash.json.value.real_portfolio.position_count, 1)
  assert.equal(dash.json.value.real_portfolio.positions[0].code, '002268')

  // 3. set cash via Web route
  const cash = await post('/real/cash', { cash: 94625.95 })
  assert.equal(cash.json.ok, true)
  assert.equal(cash.json.value.portfolio.cash, 94625.95)
  assert.equal(cash.json.value.portfolio.total_assets, 100139.95)
  const badCash = await post('/real/cash', { cash: -5 })
  assert.equal(badCash.json.ok, false)

  // 4. add via tool, merge, update via route, remove via tool
  const added = await call('real_portfolio_add', { code: '601318', name: '中国平安', shares: 100, cost_price: 53.74, stop_loss: 49.93, take_profit: 57.99, note: '测试' })
  assert.equal(added.ok, true)
  assert.equal(added.position.code, '601318')
  assert.equal(added.position.last_price, 53.74)
  assert.equal(added.portfolio.cash, 94625.95, 'adding a position must not change cash')
  const merged = await call('real_portfolio_add', { code: '601318', shares: 100, cost_price: 50 })
  assert.equal(merged.merged, true)
  assert.equal(merged.position.shares, 200)
  assert.equal(merged.position.cost_price, 51.87)
  const upd = await call('real_portfolio_update', { code: '601318', shares: 300, stop_loss: 48.5, clear_take_profit: true, note: '波段' })
  assert.equal(upd.ok, true)
  assert.equal(upd.position.shares, 300)
  assert.equal(upd.position.stop_loss, 48.5)
  assert.equal(upd.position.take_profit, null)
  assert.equal(upd.position.note, '波段')
  const updRoute = await post('/real/update', { code: '601318', cost_price: 52.25 })
  assert.equal(updRoute.json.ok, true)
  assert.equal(updRoute.json.value.position.cost_price, 52.25)
  const invalid = await call('real_portfolio_add', { code: 'abc', shares: 100, cost_price: 10 })
  assert.equal(invalid.ok, false)
  const invalid2 = await call('real_portfolio_set_cash', { cash: 'abc' })
  assert.equal(invalid2.ok, false)

  // 5. persisted file matches what tools report
  const disk = JSON.parse(readFileSync(ledgerFile, 'utf8'))
  assert.equal(disk.cash, 94625.95)
  assert.equal(disk.positions.length, 2)
  assert.equal(disk.positions.find((p) => p.code === '601318').shares, 300)
  assert.equal(disk.positions.find((p) => p.code === '601318').take_profit, null)

  // 6. cross-site writes rejected
  const cross = await post('/real/cash', { cash: 1 }, 'cross-site')
  assert.equal(cross.json.ok, false)
  assert.equal(cross.json.error.code, 'FORBIDDEN')
  const cross2 = await post('/real/remove', { code: '002268' }, 'cross-site')
  assert.equal(cross2.json.error.code, 'FORBIDDEN')

  // 7. remove keeps cash and never touches paper account
  const removed = await post('/real/remove', { code: '601318' })
  assert.equal(removed.json.ok, true)
  assert.equal(removed.json.value.removed, '601318')
  assert.equal(removed.json.value.portfolio.position_count, 1)
  assert.equal(removed.json.value.portfolio.cash, 94625.95)
  const after = await call('real_portfolio_view')
  assert.deepEqual(after.portfolio.positions.map((p) => p.code), ['002268'])
  const missing = await call('real_portfolio_remove', { code: '601318' })
  assert.equal(missing.ok, false)

  // 8. refresh with an unreachable code reports failure but keeps last price and file intact
  const addBad = await call('real_portfolio_add', { code: '999999', name: '测试代码', shares: 100, cost_price: 10 })
  assert.equal(addBad.ok, true)
  const refreshed = await post('/real/refresh', {})
  assert.equal(refreshed.json.ok, true)
  assert.ok(Array.isArray(refreshed.json.value.updated))
  assert.ok(Array.isArray(refreshed.json.value.failed))
  assert.ok(refreshed.json.value.portfolio.positions.find((p) => p.code === '999999').last_price === 10, 'failed quote keeps previous price')
  assert.equal(refreshed.json.value.portfolio.cash, 94625.95)
  // cleanup fake row
  await call('real_portfolio_remove', { code: '999999' })

  // 9. smart stop-loss / take-profit levels for real positions (tool + route)
  const lv = await call('position_smart_levels', {})
  assert.equal(lv.ok, true)
  assert.equal(lv.count, 1)
  const it = lv.items[0]
  assert.equal(it.code, '002268')
  assert.equal(it.ok, true)
  assert.ok(it.stop_loss > 0 && it.stop_loss < it.price)
  assert.equal(it.take_profit_targets.length, 3)
  assert.ok(it.take_profit_targets[0].price < it.take_profit_targets[1].price && it.take_profit_targets[1].price < it.take_profit_targets[2].price)
  assert.ok(Array.isArray(it.reasons) && it.reasons.length > 0)
  const lvRoute = await post('/real/levels', { code: '002268' })
  assert.equal(lvRoute.json.ok, true)
  assert.equal(lvRoute.json.value.items[0].code, '002268')
  const badCode = await call('position_smart_levels', { code: 'abc' })
  assert.equal(badCode.ok, false)
  // adopting is just a real_portfolio_update; it must not change cash or create paper trades
  const adopted = await post('/real/update', { code: '002268', stop_loss: it.stop_loss, take_profit: it.take_profit_targets[0].price })
  assert.equal(adopted.json.ok, true)
  assert.equal(adopted.json.value.position.stop_loss, it.stop_loss)
  assert.equal(adopted.json.value.position.take_profit, it.take_profit_targets[0].price)
  assert.equal(adopted.json.value.portfolio.cash, 94625.95)

  // 10. position analysis tab (route + tool): real holdings only, auto/intraday/close modes
  const an = await post('/analysis', { mode: 'auto' })
  assert.equal(an.json.ok, true)
  const av = an.json.value
  assert.ok(['intraday', 'close'].includes(av.mode))
  assert.ok(av.phase && typeof av.phase.label === 'string')
  assert.equal(av.count, 1, 'only the one real position is analysed')
  assert.equal(av.items[0].code, '002268')
  const ai = av.items[0]
  assert.ok(ai.ok === true && ai.score >= 0 && ai.score <= 100)
  assert.ok(ai.verdict && typeof ai.verdict.action_label === 'string' && ai.verdict.one_liner)
  assert.ok(Array.isArray(ai.verdict.triggers) && ai.verdict.triggers.length > 0)
  assert.equal(ai.take_profit_targets.length, 3)
  assert.ok(av.overview && av.overview.market_value === 5514)
  assert.ok(Array.isArray(av.action_list) && av.action_list.length === 1)
  assert.ok(Array.isArray(av.alerts))
  // V2.1 strategy plans: clear / reduce / add / t_trade for every analysed holding
  const st = ai.strategy
  assert.ok(st && typeof st === 'object', 'strategy block present')
  for (const k of ['clear', 'reduce', 'add', 't_trade']) assert.ok(st[k] && typeof st[k] === 'object', `strategy.${k}`)
  assert.ok(Array.isArray(st.badges) && st.badges.length >= 2)
  assert.equal(typeof st.clear.eligible, 'boolean')
  assert.equal(typeof st.add.eligible, 'boolean')
  assert.ok(Array.isArray(st.add.tiers) && st.add.tiers.length === 2 && st.add.tiers[0].shares % 100 === 0)
  assert.ok(Array.isArray(st.add.blockers) && st.add.blockers.length > 0, 'weak market must block adding')
  assert.ok(av.strategy_counts && typeof av.strategy_counts.t_trade === 'number' && typeof av.strategy_counts.add === 'number')
  assert.ok(av.action_list[0].badges && av.action_list[0].strategy_summary)
  if (st.t_trade.eligible) {
    assert.ok(st.t_trade.sell_price > st.t_trade.buy_price && st.t_trade.shares % 100 === 0)
    assert.ok(st.t_trade.est_fee > 0 && st.t_trade.est_net === Math.round((st.t_trade.gross_profit - st.t_trade.est_fee) * 100) / 100)
    assert.ok(st.t_trade.conditions.some((c) => c.includes('T+1')))
  } else {
    assert.ok(st.t_trade.reason && st.t_trade.reason.length > 0)
  }
  const anIntraday = await post('/analysis', { mode: 'intraday' })
  assert.equal(anIntraday.json.value.mode, 'intraday')
  const anClose = await post('/analysis', { mode: 'close' })
  assert.equal(anClose.json.value.mode, 'close')
  const anTool = await call('position_analysis', { mode: 'close' })
  assert.equal(anTool.ok, true)
  assert.equal(anTool.count, 1)
  const anBad = await call('position_analysis', { code: 'abc' })
  assert.equal(anBad.ok, false)
  // tracking pool / candidates must never leak into analysis
  assert.ok(!av.items.some((x) => ['002380', '000810', '600428'].includes(x.code)))

  console.log('real portfolio: all assertions passed')
} finally {
  for (const dispose of [...effects, ...disposers]) if (typeof dispose === 'function') dispose()
  assert.equal(tools.size, 0)
  assert.equal(routes.size, 0)
  rmSync(work, { recursive: true, force: true })
}
process.exit(0)
