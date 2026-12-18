/**
 * Bridge between the DSH Host plugin and the Python stock-planner engine.
 *
 * Every number shown in the panel or returned by a tool is produced by the
 * Python engine (`python -m ashare_planner.bridge <action>`). This module only
 * spawns that process, enforces timeouts / single-flight jobs and unwraps the
 * `{ ok, value }` envelope. It has no DSH imports so it can be unit-tested
 * with plain Node.
 */
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const LIB_DIR = dirname(fileURLToPath(import.meta.url))
export const PACKAGE_DIR = dirname(LIB_DIR)

/** Error carrying a stable code the caller can branch on. */
export class BridgeError extends Error {
  constructor(message, code = 'BRIDGE_FAILED') {
    super(message)
    this.name = 'BridgeError'
    this.code = code
  }
}

/** Thrown when a long-running job is already in flight. */
export class BusyError extends Error {
  constructor(message = '已有选股/追踪任务正在运行，请等待它完成') {
    super(message)
    this.name = 'BusyError'
    this.code = 'BUSY'
  }
}

/** Resolve the Python project root: env > config > parent of the linked plugin checkout. */
export function resolveRoot(config = {}) {
  const candidates = []
  if (process.env.ASHARE_PLANNER_ROOT) candidates.push(process.env.ASHARE_PLANNER_ROOT)
  if (typeof config?.root === 'string' && config.root.trim() !== '') candidates.push(config.root.trim())
  const parent = join(PACKAGE_DIR, '..')
  if (existsSync(join(parent, 'src', 'ashare_planner', 'bridge.py'))) candidates.push(parent)
  for (const candidate of candidates) {
    if (existsSync(join(candidate, 'src', 'ashare_planner', 'bridge.py'))) return candidate
  }
  throw new BridgeError(`找不到选股引擎（src/ashare_planner/bridge.py）。已尝试: ${candidates.join(' | ') || '（无候选）'}；请在插件配置里设置 root`, 'ROOT_NOT_FOUND')
}

/** Resolve the Python interpreter that has the project's dependencies installed. */
export function resolvePython(root, config = {}) {
  const candidates = []
  if (process.env.ASHARE_PLANNER_PYTHON) candidates.push(process.env.ASHARE_PLANNER_PYTHON)
  if (typeof config?.python === 'string' && config.python.trim() !== '') candidates.push(config.python.trim())
  candidates.push(join(root, '.venv', 'Scripts', 'python.exe'))
  candidates.push(join(root, '.venv', 'bin', 'python'))
  for (const candidate of candidates) {
    if (existsSync(candidate)) return candidate
  }
  throw new BridgeError(`找不到可用的 Python 解释器（期望 ${join(root, '.venv', 'Scripts', 'python.exe')}）。可设置环境变量 ASHARE_PLANNER_PYTHON 或插件配置 python`, 'PYTHON_NOT_FOUND')
}

/** Build a single-flight gate: only one long job may run at a time. */
export function createGate() {
  let current = null
  return {
    get busy() { return current !== null },
    async run(task) {
      if (current !== null) throw new BusyError()
      const promise = Promise.resolve().then(task)
      current = promise
      try {
        return await promise
      } finally {
        current = null
      }
    },
  }
}

function killTree(child) {
  try {
    if (process.platform === 'win32' && child.pid) {
      spawn('taskkill', ['/pid', String(child.pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' })
    } else {
      child.kill('SIGKILL')
    }
  } catch {
    try { child.kill() } catch { /* already gone */ }
  }
}

/**
 * Spawn `python -m ashare_planner.bridge <action>` and resolve its `value`.
 * @param {string} action
 * @param {object} payload
 * @param {{root: string, python: string, timeoutMs?: number, signal?: AbortSignal, maxBytes?: number}} options
 */
export function runBridge(action, payload, options) {
  const { root, python, timeoutMs = 60000, signal, maxBytes = 16 * 1024 * 1024 } = options
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new BridgeError('任务已取消', 'ABORTED'))
      return
    }
    const env = {
      ...process.env,
      PYTHONIOENCODING: 'utf-8',
      PYTHONUTF8: '1',
      ASHARE_PLANNER_ROOT: root,
      PYTHONPATH: [join(root, 'src'), process.env.PYTHONPATH].filter(Boolean).join(process.platform === 'win32' ? ';' : ':'),
    }
    const child = spawn(python, ['-m', 'ashare_planner.bridge', action, '--payload-json', JSON.stringify(payload ?? {})], {
      cwd: root,
      env,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    const out = []
    const err = []
    let outBytes = 0
    let errBytes = 0
    let settled = false
    let timer = null

    const cleanup = () => {
      if (timer) clearTimeout(timer)
      signal?.removeEventListener('abort', onAbort)
    }
    const fail = (error) => {
      if (settled) return
      settled = true
      cleanup()
      reject(error)
    }
    const onAbort = () => {
      killTree(child)
      fail(new BridgeError('任务已取消', 'ABORTED'))
    }
    signal?.addEventListener('abort', onAbort, { once: true })

    timer = setTimeout(() => {
      killTree(child)
      fail(new BridgeError(`选股引擎执行超时（${Math.round(timeoutMs / 1000)} 秒）：${action}`, 'TIMEOUT'))
    }, timeoutMs)

    child.stdout.on('data', (chunk) => {
      outBytes += chunk.length
      if (outBytes > maxBytes) {
        killTree(child)
        fail(new BridgeError('选股引擎输出过大，已中止', 'OUTPUT_TOO_LARGE'))
        return
      }
      out.push(chunk)
    })
    child.stderr.on('data', (chunk) => {
      // 只保留尾部用于诊断，避免长时间任务把 stderr 全量留在内存里。
      err.push(chunk)
      errBytes += chunk.length
      while (errBytes > 256 * 1024 && err.length > 1) {
        const dropped = err.shift()
        errBytes -= dropped.length
      }
    })
    child.on('error', (error) => {
      fail(new BridgeError(`无法启动 Python 选股引擎：${error.message}`, 'SPAWN_FAILED'))
    })
    child.on('close', (code) => {
      if (settled) return
      settled = true
      cleanup()
      const stdout = Buffer.concat(out).toString('utf8').trim()
      const stderr = Buffer.concat(err).toString('utf8').trim()
      let parsed = null
      const lines = stdout.split(/\r?\n/)
      for (let i = lines.length - 1; i >= 0; i -= 1) {
        const line = lines[i].trim()
        if (!line.startsWith('{')) continue
        try {
          parsed = JSON.parse(line)
          break
        } catch { /* keep scanning */ }
      }
      if (parsed && parsed.ok === true) {
        resolve(parsed.value)
        return
      }
      const message = parsed?.error?.message
        ? `${parsed.error.message}`
        : (stderr.split(/\r?\n/).filter(Boolean).slice(-3).join(' | ') || `选股引擎异常退出（exit ${code}）`)
      const failure = new BridgeError(message, parsed?.error?.code || 'BRIDGE_FAILED')
      failure.stderr = stderr.slice(-2000)
      reject(failure)
    })
  })
}

/** One-line summary of a dashboard value for tools that want plain numbers. */
export function summarizeDashboard(value) {
  const latest = value?.latest_run ?? null
  const account = value?.account ?? {}
  return {
    generated_at: value?.generated_at ?? null,
    latest_run: latest ? {
      run_date: latest.run_date,
      strategy: latest.strategy,
      candidate_count: latest.candidate_count,
      actionable_count: latest.actionable_count,
      market: latest.regime?.v2_market ?? null,
      label: latest.regime?.label ?? null,
      max_total_position_pct: latest.regime?.max_total_position_pct ?? null,
    } : null,
    account,
    plans: Array.isArray(value?.plans) ? value.plans.length : 0,
    positions: Array.isArray(value?.positions) ? value.positions.length : 0,
    reports: value?.reports ?? [],
  }
}
