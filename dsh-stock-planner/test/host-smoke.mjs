// Host registration smoke test: loads index.js with a mock DSH context and
// exercises the registered tools + Web routes against the real Python engine.
import assert from 'node:assert/strict'
import { join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const pkgDir = fileURLToPath(new URL('..', import.meta.url))
const mod = await import(pathToFileURL(join(pkgDir, 'index.js')).href)
assert.equal(mod.name, 'dsh-stock-planner')
assert.deepEqual(mod.inject, ['tools'])

const tools = new Map()
const routes = new Map()
const disposers = []
const effects = []
const ctx = {
  logger: { info() {}, warn() {}, error() {} },
  effect(fn) { effects.push(fn()) },
  inject(services, cb) {
    assert.deepEqual(services, ['connection'])
    const cleanup = cb({ get: (k) => (k === 'connection' ? { fetch: { register: (r) => { routes.set(r.path, r); return () => routes.delete(r.path) } } } : undefined) })
    if (typeof cleanup === 'function') disposers.push(cleanup)
  },
  tools: { register: (t) => { tools.set(t.name, t); return () => tools.delete(t.name) } },
}
mod.apply(ctx, { root: pkgDir.replace(/[\\/]+$/, '').replace(/\\/g, '/') })

const expectedTools = ['planner_dashboard', 'planner_run_detail', 'planner_regime', 'planner_run_screen', 'planner_track', 'planner_status', 'planner_report', 'real_portfolio_view', 'real_portfolio_add', 'real_portfolio_update', 'real_portfolio_remove', 'real_portfolio_set_cash', 'real_portfolio_refresh', 'position_smart_levels', 'position_analysis']
assert.deepEqual([...tools.keys()], expectedTools)

const call = async (name, args = {}) => {
  const tool = tools.get(name)
  const out = await tool.execute(args, { signal: new AbortController().signal })
  const rendered = tool.output.render(args, out)
  assert.equal(rendered[0].type, 'text')
  return out
}

// tools
const dash = await call('planner_dashboard')
assert.equal(dash.ok, true)
assert.ok(Array.isArray(dash.plans) && Array.isArray(dash.runs))
const status = await call('planner_status')
assert.equal(status.ok, true)
assert.equal(typeof status.stats.equity, 'number')
const detail = await call('planner_run_detail', {})
assert.equal(detail.ok, true)
assert.ok(Array.isArray(detail.candidates))
const report = await call('planner_report', { name: 'daily_plan_2026-12-18.md', kind: 'reports' })
assert.equal(report.ok, true)
assert.ok(report.content.length > 50)
const badReport = await call('planner_report', { name: '../config.yaml', kind: 'reports' })
assert.equal(badReport.ok, false)
assert.equal(typeof badReport.error, 'string')
assert.ok(badReport.error.includes('非法'))

// routes
const post = async (path, body) => {
  const route = routes.get('/api/dsh-stock-planner' + path)
  assert.ok(route, `route ${path}`)
  const req = new Request('http://127.0.0.1:3080/api/dsh-stock-planner' + path, {
    method: 'POST', headers: { 'content-type': 'application/json', 'sec-fetch-site': 'same-origin' },
    body: JSON.stringify(body ?? {}),
  })
  const res = await route.fetch(req)
  return { status: res.status, json: await res.json() }
}
const d = await post('/dashboard', {})
assert.equal(d.json.ok, true)
assert.ok(Array.isArray(d.json.value.plans))
const j = await post('/job', {})
assert.equal(j.json.ok, true)
assert.ok(['idle', 'running', 'done', 'error'].includes(j.json.value.status))
const r = await post('/report', { name: 'daily_track_2026-12-17.md', kind: 'reports' })
assert.equal(r.json.ok, true)
assert.ok(r.json.value.content.includes('复盘'))

// cross-site write is rejected
const cross = routes.get('/api/dsh-stock-planner/screen')
const crossRes = await cross.fetch(new Request('http://127.0.0.1:3080/api/dsh-stock-planner/screen', { method: 'POST', headers: { 'content-type': 'application/json', 'sec-fetch-site': 'cross-site' }, body: '{}' }))
assert.equal(crossRes.status, 200)
const crossJson = await crossRes.json()
assert.equal(crossJson.ok, false)
assert.equal(crossJson.error.code, 'FORBIDDEN')

// teardown removes tools + routes
for (const dispose of [...effects, ...disposers]) if (typeof dispose === 'function') dispose()
assert.equal(tools.size, 0)
assert.equal(routes.size, 0)
console.log('host smoke: all assertions passed')
process.exit(0)
