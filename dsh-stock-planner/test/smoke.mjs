// Offline smoke test for lib/bridge.js (no DSH runtime needed).
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { BridgeError, BusyError, createGate, resolveRoot, resolvePython, runBridge, summarizeDashboard } from '../lib/bridge.js'

// Repo root = parent of dsh-stock-planner/ (works on any machine/checkout path).
const ROOT = fileURLToPath(new URL('../../', import.meta.url)).replace(/[\\/]+$/, '').replace(/\\/g, '/')

// 1. root / python resolution
const root = resolveRoot({ root: ROOT })
assert.equal(root.replace(/\\/g, '/').toLowerCase(), ROOT.toLowerCase())
const python = resolvePython(root, {})
assert.ok(/python(\.exe)?$/i.test(python), `unexpected python: ${python}`)
// A bogus config root falls back to the parent of the plugin checkout.
const fallback = resolveRoot({ root: 'Z:/definitely/not/here' })
assert.ok(/bridge\.py$/.test(fallback.replace(/\\/g, '/') + '/src/ashare_planner/bridge.py'))

// 2. dashboard compact
const dash = await runBridge('dashboard', { compact: true }, { root, python, timeoutMs: 60000 })
assert.ok(Array.isArray(dash.runs) && dash.runs.length >= 1, 'runs')
assert.ok(dash.latest_run && typeof dash.latest_run.run_date === 'string')
assert.ok(dash.account && typeof dash.account.equity === 'number')
assert.ok(Array.isArray(dash.plans) && dash.plans.length >= 1, 'plans')
assert.ok(Array.isArray(dash.backtest?.strategies ? Object.keys(dash.backtest.strategies) : []), 'backtest')
const summary = summarizeDashboard(dash)
assert.equal(summary.plans, dash.plans.length)

// 3. full dashboard (panel payload) includes events + equity curve + backtest curves
const full = await runBridge('dashboard', {}, { root, python, timeoutMs: 60000 })
assert.ok(Array.isArray(full.events), 'events')
assert.ok(Array.isArray(full.equity_curve), 'equity_curve')
assert.ok(full.backtest && typeof full.backtest === 'object', 'backtest full')
for (const key of Object.keys(full.backtest.strategies ?? {})) {
  const s = full.backtest.strategies[key]
  assert.ok(Array.isArray(s.equity_curve) && s.equity_curve.length > 0, `curve ${key}`)
}

// 4. run detail
const detail = await runBridge('run_detail', {}, { root, python, timeoutMs: 60000 })
assert.equal(detail.found, true)
assert.ok(Array.isArray(detail.candidates) && Array.isArray(detail.plans))

// 5. unknown action → BridgeError
await assert.rejects(runBridge('nope', {}, { root, python, timeoutMs: 20000 }), (e) => e instanceof BridgeError && /未知动作/.test(e.message))

// 6. report reader + traversal guard
const rep = await runBridge('report', { name: 'daily_plan_2026-12-18.md', kind: 'reports' }, { root, python, timeoutMs: 30000 })
assert.ok(rep.content.includes('今日选股与交易计划汇总'))
await assert.rejects(runBridge('report', { name: '../../config.yaml', kind: 'reports' }, { root, python, timeoutMs: 30000 }), (e) => e instanceof BridgeError && /非法/.test(e.message))

// 7. gate: single-flight, releases after failure
const gate = createGate()
let release
const first = gate.run(() => new Promise((r) => { release = r }))
assert.equal(gate.busy, true)
await assert.rejects(gate.run(async () => 1), (e) => e instanceof BusyError)
release(42)
assert.equal(await first, 42)
assert.equal(gate.busy, false)
await assert.rejects(gate.run(async () => { throw new Error('boom') }), /boom/)
assert.equal(gate.busy, false)

// 8. timeout kills the child and rejects with TIMEOUT
const tmp = mkdtempSync(join(tmpdir(), 'sp-smoke-'))
try {
  mkdirSync(join(tmp, 'src', 'ashare_planner'), { recursive: true })
  // Use a tiny fake python script through a real interpreter: spawn python -m with a stub module.
  writeFileSync(join(tmp, 'src', 'ashare_planner', '__init__.py'), '')
  writeFileSync(join(tmp, 'src', 'ashare_planner', 'bridge.py'), 'import time, sys\ntime.sleep(5)\nprint(\'{"ok": true, "value": {}}\')\n')
  await assert.rejects(runBridge('slow', {}, { root: tmp, python, timeoutMs: 700 }), (e) => e instanceof BridgeError && e.code === 'TIMEOUT')
} finally {
  // Windows may hold the directory handle briefly after the child is killed.
  for (let i = 0; i < 10; i += 1) {
    try { rmSync(tmp, { recursive: true, force: true }); break } catch { await new Promise((r) => setTimeout(r, 300)) }
  }
}
console.log('bridge smoke: all assertions passed')
