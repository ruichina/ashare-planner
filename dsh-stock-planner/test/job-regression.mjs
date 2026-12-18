// Regression tests for the DSH plugin host: tracked jobs shared by tools and
// the Web panel, single-flight BUSY, cross-site rejection, and input guards.
// Uses a tiny stub engine module (no network, no real SQLite writes).
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const pkgDir = fileURLToPath(new URL('..', import.meta.url))
const stub = [
  'import sys, time, json',
  'action = sys.argv[1]',
  'payload = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}',
  'time.sleep(1.2)',
  'if action == "screen": print(json.dumps({"ok": True, "value": {"trade_date": "2026-12-18", "stats": {"strategy": "mainline_leader_v2"}, "candidates": [], "watchlist": [], "plans": [], "report_path": "x"}}))',
  'elif action == "track": print(json.dumps({"ok": True, "value": {"report": {"trade_date": "2026-12-18", "events": [], "prices": {}}, "report_path": "x"}}))',
  'elif action == "slow": time.sleep(30); print(json.dumps({"ok": True, "value": {}}))',
  'elif action == "reports_list": print(json.dumps({"ok": True, "value": {"reports": ["daily_plan_2026-12-18.md"], "alerts": [], "backtest": []}}))',
  'else: print(json.dumps({"ok": True, "value": {"results": []}}))',
].join('\n')

const tmp = mkdtempSync(join(tmpdir(), 'sp-job-'))
mkdirSync(join(tmp, 'src', 'ashare_planner'), { recursive: true })
writeFileSync(join(tmp, 'src', 'ashare_planner', '__init__.py'), '')
writeFileSync(join(tmp, 'src', 'ashare_planner', 'bridge.py'), stub)

const python = process.env.ASHARE_PLUGIN_TEST_PYTHON || join(process.cwd(), '..', '.venv', 'Scripts', 'python.exe')
const mod = await import(pathToFileURL(join(pkgDir, 'index.js')).href)
const tools = new Map(); const routes = new Map(); const disposers = []; const effects = []
const ctx = {
  logger: { warn() {}, info() {}, error() {} },
  effect(fn) { const d = fn(); if (typeof d === 'function') effects.push(d) },
  inject(_services, cb) {
    const cleanup = cb({ get: (k) => (k === 'connection' ? { fetch: { register: (r) => { routes.set(r.path, r); return () => routes.delete(r.path) } } } : undefined) })
    if (typeof cleanup === 'function') disposers.push(cleanup)
  },
  tools: { register: (t) => { tools.set(t.name, t); return () => tools.delete(t.name) } },
}
mod.apply(ctx, { root: tmp, python })
const post = async (path, body, site = 'same-origin') => {
  const route = routes.get('/api/dsh-stock-planner' + path)
  assert.ok(route, `route ${path}`)
  const res = await route.fetch(new Request('http://127.0.0.1:3080/api/dsh-stock-planner' + path, { method: 'POST', headers: { 'content-type': 'application/json', 'sec-fetch-site': site }, body: JSON.stringify(body ?? {}) }))
  return { status: res.status, json: await res.json() }
}
const get = async (path) => {
  const route = routes.get('/api/dsh-stock-planner' + path)
  const res = await route.fetch(new Request('http://127.0.0.1:3080/api/dsh-stock-planner' + path, { method: 'GET', headers: { 'sec-fetch-site': 'same-origin' } }))
  return { status: res.status, json: await res.json() }
}

// 1. idle before any job
let j = await get('/job')
assert.equal(j.json.value.status, 'idle')

// 2. agent tool job is visible through /job while running and after finishing
const toolRun = tools.get('planner_run_screen').execute({}, { signal: new AbortController().signal })
await new Promise((r) => setTimeout(r, 300))
j = await get('/job')
assert.equal(j.json.value.status, 'running', 'agent tool job must be tracked')
assert.equal(j.json.value.kind, 'screen')
assert.ok(j.json.value.started_at)
// 3. single-flight: a second tool call and a Web start both get BUSY
const second = await tools.get('planner_run_screen').execute({}, { signal: new AbortController().signal })
assert.equal(second.ok, false)
assert.ok(String(second.error).includes('BUSY'))
const webBusy = await post('/screen', {})
assert.equal(webBusy.status, 409)
assert.equal(webBusy.json.error.code, 'BUSY')
// 4. tool result arrives and /job becomes done with summary; internal value is not leaked
const out = await toolRun
assert.equal(out.ok, true)
assert.equal(out.trade_date, '2026-12-18')
j = await get('/job')
assert.equal(j.json.value.status, 'done')
assert.equal(j.json.value.summary.candidates, 0)
assert.equal('value' in j.json.value, false, '/job must not expose full job payload')

// 5. cross-site POST is rejected for every write route
for (const path of ['/screen', '/track', '/test']) {
  const r = await post(path, {}, 'cross-site')
  assert.equal(r.json.ok, false)
  assert.equal(r.json.error.code, 'FORBIDDEN', `${path} cross-site`)
}
// 6. reports inventory route works (GET)
const inv = await get('/reports')
assert.equal(inv.json.ok, true)
assert.deepEqual(inv.json.value.reports, ['daily_plan_2026-12-18.md'])

// 7. teardown removes tools and routes
for (const d of [...effects, ...disposers]) d?.()
assert.equal(tools.size, 0)
assert.equal(routes.size, 0)

for (let i = 0; i < 10; i += 1) {
  try { rmSync(tmp, { recursive: true, force: true }); break } catch { await new Promise((r) => setTimeout(r, 300)) }
}
console.log('job regression: all assertions passed')
process.exit(0)
