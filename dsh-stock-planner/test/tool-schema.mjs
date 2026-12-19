// Regression test for TRAE/OpenAI-compatible function schemas: every planner_*
// tool must expose `parameters` as a JSON Schema object, not a raw property map.
import assert from 'node:assert/strict'
import { join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const pkgDir = fileURLToPath(new URL('..', import.meta.url))
const mod = await import(pathToFileURL(join(pkgDir, 'index.js')).href)

const tools = new Map()
const ctx = {
  logger: { info() {}, warn() {}, error() {} },
  effect(fn) { fn() },
  inject() {},
  tools: { register: (t) => { tools.set(t.name, t); return () => tools.delete(t.name) } },
}
mod.apply(ctx, { root: pkgDir.replace(/[\\/]+$/, '').replace(/\\/g, '/') })

const expectedRequired = {
  planner_dashboard: [],
  planner_run_detail: [],
  planner_regime: [],
  planner_run_screen: [],
  planner_track: [],
  planner_status: [],
  planner_report: [],
  real_portfolio_view: [],
  real_portfolio_add: ['code', 'shares', 'cost_price'],
  real_portfolio_update: ['code'],
  real_portfolio_remove: ['code'],
  real_portfolio_set_cash: ['cash'],
  real_portfolio_refresh: [],
  position_smart_levels: [],
  position_analysis: [],
}
assert.deepEqual([...tools.keys()].sort(), Object.keys(expectedRequired).sort())

for (const [name, tool] of tools) {
  const p = tool.parameters
  assert.equal(p.type, 'object', `${name}.parameters.type must be object`)
  assert.ok(p.properties && typeof p.properties === 'object' && !Array.isArray(p.properties), `${name}.parameters.properties`)
  assert.equal(p.additionalProperties, false, `${name}.parameters.additionalProperties`)
  for (const [prop, schema] of Object.entries(p.properties)) {
    assert.equal(typeof schema, 'object', `${name}.${prop}`)
    assert.equal(typeof schema.type, 'string', `${name}.${prop}.type`)
    assert.ok(!('required' in schema), `${name}.${prop} must not carry required:true inside a property`)
  }
  const required = p.required ?? []
  assert.ok(Array.isArray(required), `${name}.parameters.required must be an array`)
  for (const key of required) assert.ok(key in p.properties, `${name}.required references ${key}`)
  assert.deepEqual(required, expectedRequired[name], `${name}.parameters.required`)
}

assert.deepEqual(Object.keys(tools.get('planner_report').parameters.properties).sort(), ['kind', 'name'])
assert.deepEqual(tools.get('planner_run_screen').parameters.properties.no_cache, {
  type: 'boolean',
  description: '可选：忽略缓存强制真实请求。',
})

// Simulate the TRAE/OpenAI function mapping in OFM's channel-pack adapter.
for (const tool of tools.values()) {
  const fn = { type: 'function', function: { name: tool.name, description: tool.description, parameters: tool.parameters } }
  assert.equal(fn.function.parameters.type, 'object', `${tool.name} function.parameters.type`)
}

console.log(`tool schema: all ${tools.size} planner/real-portfolio tools expose valid object JSON Schema`)
