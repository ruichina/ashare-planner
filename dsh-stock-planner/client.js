/**
 * dsh-stock-planner — Web client half.
 *
 * One React page mounted in the `main` slot and one panel button in
 * `sidebar.panellist`. Layout follows the Argus style: self-drawn title bar,
 * top menu tabs, left list, right content. Deep slate base + one steel-blue accent;
 * red/green appear only on up/down numbers (A-share convention).
 *
 * Every number comes from the Python engine through /api/dsh-stock-planner/*;
 * this file only formats and arranges it.
 */
window.__ModuleLoader__.load({
  id: 'dsh-stock-planner',
  factory(require) {
    const React = require('react')
    const h = React.createElement
    const NS = 'dsh-stock-planner'
    const API = 'api/dsh-stock-planner'

    /* Near-black neutral surfaces with a faint cool cast, one blue accent, saturated semantic tones (red up / green down kept). */
    const C = {
      bg: '#0a0b0d', bg2: '#101114', panel: '#161719', hover: '#1e1f22',
      border: '#26272b', borderStrong: '#383a3f', text: '#f0f1f3', dim: '#9a9ca1',
      faint: '#6c6e74', accent: '#4b8df8', accentDim: '#2a4c86', accentSoft: '#141c2e',
      up: '#ef5f6b', down: '#2ed3a8', warn: '#f5a524', violet: '#a78bfa',
    }
    /** Translucent tint of a palette hex colour, so borders / badges follow the palette. */
    const rgba = (hex, alpha) => { const n = parseInt(hex.slice(1), 16); return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})` }
    /** Cadence of the automatic real-portfolio quote refresh while the 持仓 view is visible. */
    const AUTO_REFRESH_MS = 30000
    const FONT = '"Microsoft YaHei UI","PingFang SC","Segoe UI",system-ui,sans-serif'
    const MONO = '"Cascadia Mono","JetBrains Mono",Consolas,monospace'

    const zh = {
      nav: '选股工作台',
      vOverview: '仪表盘', vScreen: '今日选股', vPlans: '交易计划', vPositions: '持仓', vAnalysis: '持仓分析',
      vReports: '复盘报告', vBacktest: '回测验证', vRegime: '行业强度', vSources: '数据源', vCode: '引擎源码',
      refresh: '刷新', refreshing: '刷新中…', loading: '正在读取选股引擎数据…', retry: '重试',
      loadFailed: '读取失败', runScreen: '开始选股', runTrack: '盘后追踪', testSources: '连通性测试',
      jobRunning: '任务运行中…', jobDone: '任务完成', jobFailed: '任务失败', updatedAt: '更新',
      noData: '暂无数据', strategyV2: '主线龙头 v2', strategyV1: '量价突破（基线）',
      regimeBull: '强势做多', regimeRange: '震荡可做', regimeWeak: '弱势空仓',
      planExec: '可执行', planWatch: '观察', planHold: '持仓中', planClosed: '已结束',
      stObserving: '观察中', stWatching: '待触发', stHolding: '持仓中', stClosed: '已清仓',
    }
    const en = { nav: 'Stock planner' }

    function createTranslate(locale) {
      return (key, vars) => {
        let dict = zh
        try { if (locale?.getLocale?.() === 'en') dict = { ...zh, ...en } } catch { dict = zh }
        const template = dict[key] ?? zh[key] ?? key
        if (vars === undefined) return template
        return String(template).replace(/\{(\w+)\}/g, (m, name) => (vars[name] === undefined || vars[name] === null ? '' : String(vars[name])))
      }
    }

    async function request(route, body, options) {
      const limit = Number.isFinite(options?.timeoutMs) ? options.timeoutMs : 60000
      const get = options?.method === 'GET'
      const controller = new AbortController()
      const timer = setTimeout(() => controller.abort(), limit)
      try {
        const response = await fetch(`${API}/${route}`, get ? {
          method: 'GET', credentials: 'same-origin', signal: controller.signal,
        } : {
          method: 'POST', headers: { 'content-type': 'application/json' },
          body: JSON.stringify(body ?? {}), credentials: 'same-origin', signal: controller.signal,
        })
        const payload = await response.json().catch(() => null)
        if (payload === null) throw new Error(`HTTP ${response.status}`)
        if (payload.ok === true) return payload.value ?? null
        throw new Error(payload?.error?.message ?? `HTTP ${response.status}`)
      } finally {
        clearTimeout(timer)
      }
    }
    /* ------------------------------------------------------------ formatting */
    const num = (v) => { const n = Number(v); return Number.isFinite(n) && v !== null && v !== '' ? n : null }
    const pad = (n) => String(n).padStart(2, '0')
    const fixed = (v, d = 2) => { const n = num(v); return n === null ? '—' : n.toFixed(d) }
    const money = (v, d = 2) => { const n = num(v); return n === null ? '—' : n.toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d }) }
    const pct = (v, d = 2, sign = true) => { const n = num(v); if (n === null) return '—'; return `${sign && n > 0 ? '+' : ''}${n.toFixed(d)}%` }
    const yi = (v) => { const n = num(v); return n === null ? '—' : `${(n / 1e8).toFixed(2)} 亿` }
    const wan = (v) => { const n = num(v); return n === null ? '—' : `${n.toLocaleString('zh-CN', { maximumFractionDigits: 0 })} 万` }
    const toneOf = (v) => { const n = num(v); if (n === null || n === 0) return C.dim; return n > 0 ? C.up : C.down }
    const timeText = (v) => {
      if (!v) return '—'
      const d = new Date(v)
      if (!Number.isFinite(d.getTime())) return String(v).slice(11, 19)
      return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
    }
    const dateShort = (v) => (v ? String(v).slice(0, 10) : '—')
    const regimeWord = (r, t) => ({ bull: t('regimeBull'), range: t('regimeRange'), weak: t('regimeWeak') }[r] ?? (r || '—'))

    /** Shared props for keyboard-activatable table rows (Enter/Space = click). */
    const rowProps = (onClick) => ({
      tabIndex: 0,
      onKeyDown: (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onClick(e) }
      },
    })

    /** One style sheet rendered with the page so it unmounts together with it. */
    const pageStyles = `
      main tr[tabindex="0"] { cursor: pointer; }
      main tr[tabindex="0"]:hover td { background: ${rgba(C.accent, 0.07)}; }
      main tr[tabindex="0"]:focus-visible td { outline: 1px solid ${C.accent}66; outline-offset: -1px; }
      @keyframes sp-shimmer { 0% { background-position: 200% 0; } 100% { background-position: -200% 0; } }
      @keyframes sp-drawer { from { transform: translateX(24px); opacity: 0; } to { transform: translateX(0); opacity: 1; } }
      @keyframes sp-pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }
      main button:not(:disabled) { transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease, filter 0.15s ease; }
      main button:not(:disabled):hover { filter: brightness(1.14); }
      main button:focus-visible { outline: 1px solid ${C.accent}; outline-offset: 1px; }
      main td, main th { font-variant-numeric: tabular-nums; }
      @media (max-width: 1100px) { .sp-dash-grid { grid-template-columns: minmax(0, 1fr) !important; } }
    `

    /* ---------------------------------------------------------------- atoms */
    function Panel(props) {
      return h('section', { style: { background: C.panel, border: `1px solid ${C.border}`, borderRadius: 12, padding: '12px 14px', ...(props.style || {}) } }, props.children)
    }
    function Card(props) {
      return h('div', {
        style: {
          flex: '1 1 150px', minWidth: 140, background: C.panel, border: `1px solid ${C.border}`,
          borderRadius: 12, padding: '12px 14px', display: 'flex', flexDirection: 'column', gap: 4,
          ...(props.accent ? { borderColor: C.accentDim } : {}),
        },
      }, [
        h('div', { key: 'l', style: { fontSize: 11, color: C.dim, letterSpacing: 0.5 } }, props.label),
        h('div', { key: 'v', style: { fontSize: props.small ? 17 : 21, fontWeight: 700, fontFamily: MONO, color: props.color ?? C.text, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, props.value),
        props.sub ? h('div', { key: 's', style: { fontSize: 11, color: C.faint } }, props.sub) : null,
      ])
    }
    function Badge(props) {
      const color = props.color ?? C.accent
      return h('span', {
        style: {
          display: 'inline-block', padding: '1px 7px', borderRadius: 999, fontSize: 11, lineHeight: '17px',
          color, border: `1px solid ${color}66`, background: `${color}1a`, whiteSpace: 'nowrap', ...(props.style || {}),
        },
      }, props.children)
    }
    function Btn(props) {
      const primary = props.variant === 'primary'
      return h('button', {
        type: 'button', onClick: props.onClick, disabled: props.disabled, title: props.title,
        style: {
          border: `1px solid ${primary ? C.text : C.border}`, borderRadius: 8,
          background: primary ? C.text : C.bg2, color: primary ? C.bg : C.text,
          fontSize: 12, fontWeight: primary ? 600 : 500, padding: '5px 11px',
          cursor: props.disabled ? 'default' : 'pointer', opacity: props.disabled ? 0.5 : 1, whiteSpace: 'nowrap',
          ...(props.style || {}),
        },
      }, props.children)
    }
    function Notice(props) {
      return h('div', {
        style: { display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 8, padding: '20px 16px', border: `1px dashed ${C.borderStrong}`, borderRadius: 8, color: C.dim, fontSize: 13 },
      }, [
        h('div', { key: 't', style: { color: props.error ? C.up : C.text, fontSize: 14, fontWeight: 600 } }, props.title),
        props.body ? h('div', { key: 'b', style: { lineHeight: 1.6, wordBreak: 'break-word' } }, props.body) : null,
        props.onRetry ? h(Btn, { key: 'r', onClick: props.onRetry }, props.retryLabel ?? '重试') : null,
      ])
    }
    function Bar(props) {
      // Horizontal meter 0..100 in the single accent colour.
      const v = Math.max(0, Math.min(100, num(props.value) ?? 0))
      return h('div', { style: { height: 6, borderRadius: 3, background: C.bg2, overflow: 'hidden', flex: 1 } },
        h('div', { style: { width: `${v}%`, height: '100%', background: props.color ?? C.accent, borderRadius: 3 } }))
    }

    /** One async read plus its manual trigger. */
    function useResource(load) {
      const [status, setStatus] = React.useState('loading')
      const [data, setData] = React.useState(null)
      const [error, setError] = React.useState(null)
      const [at, setAt] = React.useState(0)
      const sequence = React.useRef(0)
      const run = React.useCallback(async (...args) => {
        const ticket = ++sequence.current
        setStatus((prev) => (prev === 'ready' ? 'refreshing' : 'loading'))
        setError(null)
        try {
          const value = await load(...args)
          if (ticket !== sequence.current) return
          setData(value)
          setStatus('ready')
          setAt(Date.now())
        } catch (failure) {
          if (ticket !== sequence.current) return
          setError(failure?.message ?? String(failure))
          setStatus('error')
        }
      }, [load])
      React.useEffect(() => { run() }, [run])
      const reload = React.useCallback((...args) => { run(...args) }, [run])
      return { status, data, error, at, reload }
    }

    const loadDashboard = () => request('dashboard', {}, { timeoutMs: 60000 })
    const loadRun = (runDate) => request('run', { run_date: runDate }, { timeoutMs: 60000 })
    const loadRegime = () => request('regime', {}, { timeoutMs: 110000 })
    const loadJob = () => request('job', undefined, { method: 'GET', timeoutMs: 10000 })
    const loadHealth = () => request('health', undefined, { method: 'GET', timeoutMs: 15000 })

    /* -------------------------------------------- v2 dashboard components */

    /** Tone → colour for reason tags and badges. */
    const toneColor = (tone) => ({ up: C.up, down: C.down, warn: C.warn, accent: C.accent, dim: C.dim, faint: C.faint }[tone] ?? C.dim)

    /** Top strip: market sentiment + suggested total position + interface connection state. */
    function MarketStatusBar(props) {
      const { market, health, healthError, busy, job, onRunScreen, onRefreshHealth } = props
      const ms = market ?? {}
      const allow = ms.allow_new_positions === true
      const cap = num(ms.max_total_position_pct) ?? 0
      const dbOk = health?.database?.ok === true
      const engOk = health?.engine?.ok === true
      const quotes = (health?.quotes?.priority ?? []).join(' → ') || '—'
      const stateColor = allow ? C.accent : (ms.state === 'weak' || ms.state === 'empty' ? C.warn : C.dim)
      return h('div', {
        style: {
          display: 'flex', alignItems: 'stretch', gap: 0, flexWrap: 'wrap', flexShrink: 0,
          borderBottom: `1px solid ${C.border}`, background: C.bg2,
        },
      }, [
        // market state
        h('div', { key: 'm', style: { display: 'flex', alignItems: 'center', gap: 10, padding: '7px 14px', borderRight: `1px solid ${C.border}` } }, [
          h('span', { key: 'dot', style: { width: 8, height: 8, borderRadius: 4, background: stateColor, boxShadow: `0 0 8px ${stateColor}88`, flexShrink: 0 } }),
          h('span', { key: 'k', style: { fontSize: 11, color: C.faint, letterSpacing: 0.5 } }, '大盘情绪'),
          h('span', { key: 'v', style: { fontSize: 13, fontWeight: 700, color: stateColor } }, ms.label ?? '—'),
          h('span', { key: 's', style: { fontSize: 11, color: C.dim, fontFamily: MONO } }, ms.score !== null && ms.score !== undefined ? `评分 ${fixed(ms.score, 1)}` : ''),
          ms.as_of ? h('span', { key: 'd', title: `运行日 ${ms.as_of}${ms.data_as_of && ms.data_as_of !== ms.as_of ? ` · 行情数据截至 ${ms.data_as_of}` : ''}`, style: { fontSize: 11, color: C.faint, fontFamily: MONO } }, ms.as_of) : null,
        ]),
        // suggested position
        h('div', { key: 'p', style: { display: 'flex', alignItems: 'center', gap: 8, padding: '7px 14px', borderRight: `1px solid ${C.border}` } }, [
          h('span', { key: 'k', style: { fontSize: 11, color: C.faint, letterSpacing: 0.5 } }, '建议总仓位'),
          h('span', { key: 'v', style: { fontSize: 13, fontWeight: 700, fontFamily: MONO, color: cap > 0 ? C.accent : C.warn } }, `≤ ${fixed(cap, 0)}%`),
          h('div', { key: 'b', style: { width: 72, display: 'flex' } }, h(Bar, { key: 'bar', value: cap, color: cap > 0 ? C.accent : C.warn })),
          h('span', { key: 'a', style: { fontSize: 11, color: allow ? C.accent : C.warn } }, allow ? '允许新开仓' : '禁止新开仓'),
        ]),
        // block reasons or headline
        h('div', { key: 'r', style: { display: 'flex', alignItems: 'center', gap: 6, padding: '7px 14px', flex: '1 1 180px', minWidth: 0 } }, [
          (ms.block_reasons ?? []).length > 0
            ? h('span', { key: 'x', style: { fontSize: 11.5, color: C.warn, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }, title: (ms.block_reasons ?? []).join('；') }, `限制：${(ms.block_reasons ?? []).join('；')}`)
            : h('span', { key: 'h', style: { fontSize: 11.5, color: C.dim, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }, title: ms.headline ?? '' }, ms.headline ?? ''),
        ]),
        // interface connection state
        h('div', { key: 'c', style: { display: 'flex', alignItems: 'center', gap: 10, padding: '7px 14px', borderLeft: `1px solid ${C.border}`, fontSize: 11 } }, [
          h('span', { key: 'eng', style: { display: 'flex', alignItems: 'center', gap: 4, color: engOk ? C.down : C.up }, title: health?.engine?.python ?? '' }, [h('span', { key: 'd', style: { width: 6, height: 6, borderRadius: 3, background: engOk ? C.down : C.up, display: 'inline-block' } }), '引擎']),
          h('span', { key: 'db', style: { display: 'flex', alignItems: 'center', gap: 4, color: dbOk ? C.down : C.up }, title: health?.database?.error ?? health?.database?.path ?? '' }, [h('span', { key: 'd', style: { width: 6, height: 6, borderRadius: 3, background: dbOk ? C.down : C.up, display: 'inline-block' } }), '数据库']),
          h('span', { key: 'q', style: { color: C.dim }, title: `行情优先级：${quotes} · 东方财富 ${health?.quotes?.eastmoney_enabled ? '启用' : '停用'}` }, `行情 ${quotes}`),
          healthError ? h('span', { key: 'e', style: { color: C.warn } }, '健康检查超时') : null,
          h('button', { key: 'rf', type: 'button', onClick: onRefreshHealth, title: '重新检查接口状态', style: { border: 'none', background: 'transparent', color: C.faint, cursor: 'pointer', fontSize: 11, padding: 0 } }, '↻'),
        ]),
      ])
    }

    /** Skeleton shimmer block used for loading states. */
    function Skeleton(props) {
      const rows = props.rows ?? 6
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 8, padding: '4px 0' } }, [
        ...Array.from({ length: rows }, (_, i) => h('div', { key: i, style: { height: props.height ?? 18, borderRadius: 4, width: i === 0 ? '38%' : `${88 - (i % 3) * 9}%`, background: `linear-gradient(90deg,${C.panel} 0%,${C.hover} 50%,${C.panel} 100%)`, backgroundSize: '200% 100%', animation: 'sp-shimmer 1.4s ease-in-out infinite' } })),
      ])
    }

    /** V2.0: 实时风控锁定判定——顶部「禁止新开仓」或「建议总仓位 ≤ 0%」时，所有新计划强制锁定。 */
    function riskLocked(marketStatus, plan) {
      if (plan?.risk_locked === true) return true
      if (!marketStatus) return false
      if (marketStatus.allow_new_positions === false) return true
      const cap = num(marketStatus.max_total_position_pct)
      return cap !== null && cap <= 0
    }

    /**
     * Map a plan + its tracking state + the live market status to a single status key.
     * 风控锁定优先于一切「待触发」：顶部触发禁止新开仓 / 总仓位 ≤ 0 时，即使单票有计划也显示 locked（灰色「风控锁定 / 禁止开仓」）。
     */
    function planState(plan, posByCode, marketStatus) {
      const raw = posByCode?.[plan.code]
      // 只认同一 plan_id 的模拟追踪状态；旧 plan 的 expired 记录不能覆盖今日新计划
      const pos = raw && (!raw.plan_id || !plan.plan_id || raw.plan_id === plan.plan_id) ? raw : null
      if (plan.status === 'closed' || pos?.status === 'closed') return 'closed'
      if (plan.status === 'expired' || pos?.status === 'expired') return 'expired'
      if (riskLocked(marketStatus, plan)) return 'locked'
      if (pos?.status === 'holding' || plan.status === 'holding') return 'holding'
      if (!plan.actionable || plan.allocated_position_pct <= 0) return 'observing'
      return 'watching'
    }

    function ReasonTags(props) {
      const tags = props.tags ?? []
      if (tags.length === 0) return h('span', { style: { color: C.faint } }, '—')
      const full = props.title || tags.map((tg) => tg.label).join(' · ')
      // V2.0: 标签允许换行（不再 nowrap 撑宽列），鼠标悬浮显示完整理由
      return h('span', { title: full, style: { display: 'flex', gap: 4, flexWrap: 'wrap', whiteSpace: 'normal', minWidth: 0 } }, tags.slice(0, 4).map((tg, i) => {
        const color = toneColor(tg.tone)
        return h('span', { key: `${tg.label}-${i}`, style: { display: 'inline-block', padding: '0 6px', height: 19, lineHeight: '18px', borderRadius: 4, fontSize: 11, color, border: `1px solid ${color}55`, background: `${color}14`, whiteSpace: 'nowrap', maxWidth: '100%', overflow: 'hidden', textOverflow: 'ellipsis' } }, tg.label)
      }))
    }

    /** Dense core selection table: code/name (+industry, change, turnover), reason tags, buy zone, stop, first target, R:R. */
    function StockTable(props) {
      const { plans, pickedCode, onPick, posByCode, marketStatus, watchMode } = props
      const th = (c, i) => h('th', { key: c, style: { textAlign: i >= 3 && i <= 7 ? 'right' : 'left', padding: '6px 6px', color: C.faint, fontWeight: 600, fontSize: 11, letterSpacing: 0.4, borderBottom: `1px solid ${C.borderStrong}`, whiteSpace: 'nowrap', background: C.bg2, position: 'sticky', top: 0, zIndex: 1, overflow: 'hidden', textOverflow: 'ellipsis' } }, c)
      // V2.0: tableLayout fixed + colgroup 精确分配列宽（百分比合计 100%），理由列约 180–210px 并允许换行，消除巨大留白
      const cols = ['18%', '20%', '7%', '14%', '8%', '8%', '7%', '7%', '11%']
      const cell = (color, align) => ({ padding: '6px 6px', color: color ?? C.text, textAlign: align ?? 'left', borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', verticalAlign: 'middle' })
      const headers = watchMode
        ? ['股票', '核心入选理由', '现价', '观察区间', '止损参考', '第一目标', '盈亏比', '仓位', '状态']
        : ['股票', '核心入选理由', '现价', '建议买入区间', '止损价', '第一目标', '盈亏比', '仓位', '状态']
      return h('div', { style: { overflow: 'auto', flex: 1, minHeight: 0 } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12, tableLayout: 'fixed' } }, [
        h('colgroup', { key: 'cg' }, cols.map((w, i) => h('col', { key: i, style: { width: w } }))),
        h('thead', { key: 'h' }, h('tr', {}, headers.map(th))),
        h('tbody', { key: 'b' }, plans.map((p, i) => {
          const tg = p.take_profit_targets ?? []
          const t1 = tg[0]
          const m = p.metrics ?? {}
          const st = planState(p, posByCode, marketStatus)
          const active = p.code === pickedCode
          const stColor = st === 'holding' ? C.accent : st === 'watching' ? C.warn : st === 'locked' ? C.faint : st === 'closed' ? C.faint : C.dim
          const stLabel = st === 'holding' ? '持仓中' : st === 'watching' ? '待触发' : st === 'locked' ? '风控锁定 / 禁止开仓' : st === 'closed' ? '已结束' : st === 'expired' ? '已过期' : '观察'
          const chg = num(m.change_pct ?? p.change_pct)
          const turnover = num(m.turnover_rate)
          const industry = p.sector || m.sw_industry || ''
          return h('tr', {
            key: p.plan_id || p.code, onClick: () => onPick(p.code), ...rowProps(() => onPick(p.code)),
            'aria-selected': active,
            style: { cursor: 'pointer', background: active ? C.accentSoft : (i % 2 ? 'transparent' : 'rgba(255,255,255,0.022)'), outline: active ? `1px solid ${C.accentDim}` : 'none' },
          }, [
            h('td', { key: 'n', style: { padding: '6px 6px', borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap', verticalAlign: 'middle' }, title: `${p.code} ${p.name}${industry ? ' · ' + industry : ''}` }, [
              h('div', { key: 'c', style: { display: 'flex', alignItems: 'baseline', gap: 6 } }, [
                h('span', { key: 'code', style: { fontFamily: MONO, color: C.accent, fontWeight: 600, fontSize: 12.5 } }, p.code),
                h('span', { key: 'nm', style: { color: C.text, fontWeight: 600, fontSize: 12.5, overflow: 'hidden', textOverflow: 'ellipsis' } }, p.name),
              ]),
              h('div', { key: 'sub', style: { display: 'flex', gap: 6, marginTop: 2, fontSize: 10.5, color: C.faint, fontFamily: MONO, overflow: 'hidden', whiteSpace: 'nowrap' } }, [
                industry ? h('span', { key: 'ind', style: { overflow: 'hidden', textOverflow: 'ellipsis', maxWidth: 78 } }, industry) : null,
                chg !== null ? h('span', { key: 'chg', style: { color: toneOf(chg) } }, pct(chg)) : null,
                turnover !== null ? h('span', { key: 'to', title: '换手率' }, `换 ${fixed(turnover, 1)}%`) : null,
              ]),
            ]),
            h('td', { key: 'tags', style: { padding: '6px 6px', borderBottom: `1px solid ${C.border}`, whiteSpace: 'normal', verticalAlign: 'middle', minWidth: 0 } }, h(ReasonTags, { tags: p.reason_tags, title: (p.reasons ?? []).join('；') || (p.reason_tags ?? []).map((x) => x.label).join(' · ') })),
            h('td', { key: 'px', style: cell(C.text, 'right'), title: fixed(p.current_price) }, fixed(p.current_price)),
            h('td', { key: 'zone', style: { ...cell(C.accent, 'right'), fontFamily: MONO, fontWeight: 600 }, title: `${p.entry_mode_label ?? ''} ${fixed(p.entry_range_low)} – ${fixed(p.entry_range_high)}` }, `${fixed(p.entry_range_low)} – ${fixed(p.entry_range_high)}`),
            h('td', { key: 'sl', style: cell(C.warn, 'right') }, fixed(p.stop_loss_price)),
            h('td', { key: 'tp1', style: cell(C.up, 'right'), title: p.real_target_basis ?? '' }, t1 ? fixed(t1.price) : '—'),
            h('td', { key: 'rr', style: { ...cell(C.text, 'right'), fontWeight: 600 }, title: p.real_target_basis ? `真实盈亏比：第一目标 ${fixed(p.real_first_rr ?? p.risk_reward_ratio, 2)}（${p.real_target_basis}）` : '' }, fixed(p.real_first_rr ?? p.risk_reward_ratio, 2)),
            h('td', { key: 'pos', style: cell(p.allocated_position_pct > 0 && st !== 'locked' ? C.accent : C.faint, 'right') }, `${fixed(st === 'locked' ? 0 : p.allocated_position_pct, 1)}%`),
            h('td', { key: 'st', style: { ...cell(), whiteSpace: 'normal', overflow: 'visible' } }, h(Badge, { color: stColor, title: st === 'locked' ? (p.blocked_reason || '顶部大盘风控：禁止新开仓 / 建议总仓位 ≤ 0%') : '' }, stLabel)),
          ])
        })),
      ]))
    }

    /** Plain-text memo export of one plan, for pasting into a trading journal. */
    function planToText(plan, market) {
      const lines = []
      const tg = plan.take_profit_targets ?? []
      const batches = plan.entry_batches ?? []
      const ms = market ?? plan.market_regime ?? {}
      lines.push(`【${plan.name} ${plan.code}】${plan.watch_only ? '观察名单（仅复盘）' : plan.actionable ? '可执行' : '观察'} · 评分 ${fixed(plan.score, 1)}（${plan.rating ?? '—'}） · ${plan.sector ?? '—'} · ${plan.run_date ?? ''}`)
      lines.push(`现价 ${fixed(plan.current_price)} ｜ ${plan.watch_only ? '观察区间' : '买入区间'} ${fixed(plan.entry_range_low)}–${fixed(plan.entry_range_high)} ｜ ${plan.watch_only ? '止损参考' : '硬止损'} ${fixed(plan.stop_loss_price)}（${pct(plan.stop_loss_pct, 2, false)}）`)
      lines.push(`建议仓位 ${fixed(plan.allocated_position_pct, 2)}%（${plan.total_shares ?? 0} 股 / ${money(plan.total_amount_yuan, 0)} 元）｜ 最大亏损 ${money(plan.max_loss_amount, 0)} 元（占总资金 ${pct(plan.max_loss_pct_of_capital, 2, false)}）`)
      if (batches.length > 0) {
        lines.push(plan.watch_only ? '观察触发条件（不生成建仓）：' : '分批建仓：')
        for (const b of batches) {
          const req = { breakout: '突破触发', pullback: '回踩企稳（需已有底仓）', second_breakout: '创新高二次突破（需已有底仓）', watch: '仅观察 · 不生成建仓' }[b.requires] ?? ''
          lines.push(`  · ${b.label ?? `第${b.batch}批`} ${fixed(b.price)} 元 × ${fixed((num(b.ratio) ?? 0) * 100, 0)}% = ${b.shares ?? 0} 股${req ? `（${req}）` : ''}`)
        }
      }
      if (tg.length > 0) {
        lines.push(plan.watch_only ? '技术目标参考（不构成交易计划）：' : '分批止盈：')
        for (const x of tg) lines.push(`  · 第${x.batch}目标 ${fixed(x.price)} 元（${pct(x.gain_pct)}），减仓 ${fixed((num(x.reduce_ratio) ?? 0) * 100, 0)}%，盈亏比 ${fixed(x.risk_reward_ratio, 2)}:1`)
      }
      const tr = plan.trailing_stop ?? {}
      if (tr.enabled) lines.push(`移动止盈：浮盈 ≥ +${fixed(tr.activate_after_gain_pct, 0)}% 启动，回撤 ${fixed(tr.trail_distance_pct, 0)}%；浮盈 ≥ +${fixed(tr.tighten_after_gain_pct, 0)}% 后回撤收紧至 ${fixed(tr.tighten_distance_pct, 0)}%`)
      if (plan.watch_only) lines.push('风控纪律：观察名单锁定，仅用于技术结构与关键价位复盘，不生成交易计划、不参与买入，仓位 0%。')
      else lines.push(`风控纪律：盘中触及止损价按止损价成交（跳空按开盘价）；收盘跌破关键支撑次日离场；${ms.allow_new_positions === false ? `当前市场 ${ms.label ?? ''}，禁止新开仓，仅观察。` : `当前市场允许新开仓，总仓位上限 ${fixed(ms.max_total_position_pct, 0)}%。`}`)
      if (plan.reason_tags?.length) lines.push(`入选理由：${plan.reason_tags.map((x) => x.label).join(' / ')}`)
      lines.push('— 仅供个人研究与模拟追踪，不构成投资建议，不自动下单。')
      return lines.join('\n')
    }

    /** Full trade-plan card shown in the right drawer: batches, risk discipline, key-metric visualisation. */
    function TradePlanCard(props) {
      const { plan, market, onClose, onCopy, copied, wide, marketStatus } = props
      if (!plan) return null
      const locked = riskLocked(marketStatus, plan)
      const watchOnly = plan.watch_only === true
      const stKey = planState(plan, null, marketStatus)
      const batches = plan.entry_batches ?? []
      const tg = plan.take_profit_targets ?? []
      const m = plan.metrics ?? {}
      const price = num(plan.current_price) ?? 0
      const lo = num(plan.entry_range_low) ?? price
      const hi = num(plan.entry_range_high) ?? price
      const sl = num(plan.stop_loss_price) ?? 0
      const tp1 = tg[0] ? num(tg[0].price) : null
      const tplast = tg.length ? num(tg[tg.length - 1].price) : null
      const maxV = Math.max(hi, tplast ?? hi, price) * 1.01
      const minV = Math.min(sl, lo) * 0.99
      const span = Math.max(maxV - minV, 0.01)
      const px = (v) => `${Math.max(0, Math.min(100, ((v - minV) / span) * 100)).toFixed(1)}%`
      const subs = subScoreList(m)
      const riskPct = Math.abs(num(plan.stop_loss_pct) ?? 0)
      const planText = planToText(plan, market)
      const [manualText, setManualText] = React.useState(null)
      const copy = () => {
        const text = planText
        let settled = false
        const done = (status) => { if (!settled) { settled = true; onCopy?.(status) } }
        // 1) Synchronous execCommand('copy') inside the click gesture — works in most
        //    desktop browsers and Electron webviews even when the async Clipboard API is blocked.
        try {
          const ta = document.createElement('textarea')
          ta.value = text
          ta.setAttribute('readonly', '')
          ta.style.position = 'fixed'
          ta.style.left = '-9999px'
          document.body.appendChild(ta)
          ta.focus()
          ta.select()
          const ok = document.execCommand('copy')
          document.body.removeChild(ta)
          if (ok) { done('ok'); return }
        } catch { /* fall through */ }
        // 2) Async Clipboard API, raced against a short timeout because some embedded
        //    webviews leave writeText pending forever without a permission prompt.
        const manual = () => { done('manual'); setManualText(text) }
        if (navigator.clipboard?.writeText) {
          navigator.clipboard.writeText(text).then(() => done('ok')).catch(manual)
          window.setTimeout(() => { if (!settled) manual() }, 400)
        } else {
          manual()
        }
      }
      return h('div', { style: { display: 'flex', flexDirection: 'column', height: '100%', minHeight: 0, background: C.panel, borderLeft: `1px solid ${C.border}` } }, [
        // header
        h('div', { key: 'hd', style: { display: 'flex', alignItems: 'flex-start', gap: 8, padding: '12px 14px', borderBottom: `1px solid ${C.border}`, background: C.bg2, flexShrink: 0 } }, [
          h('div', { key: 'l', style: { display: 'flex', flexDirection: 'column', gap: 4, minWidth: 0 } }, [
            h('div', { key: 't', style: { display: 'flex', alignItems: 'baseline', gap: 8, flexWrap: 'wrap' } }, [
              h('span', { key: 'nm', style: { fontSize: 16, fontWeight: 700 } }, plan.name),
              h('span', { key: 'c', style: { fontFamily: MONO, color: C.accent, fontSize: 13 } }, plan.code),
              h(Badge, { key: 'st', color: locked ? C.faint : plan.actionable ? C.accent : C.warn }, locked ? '风控锁定 / 禁止开仓' : plan.actionable ? '可执行' : '观察'),
              plan.entry_mode_label ? h(Badge, { key: 'mode', color: watchOnly ? C.dim : plan.entry_mode === 'breakout' ? C.warn : C.accent }, plan.entry_mode_label) : null,
              plan.real_target_basis ? h('span', { key: 'basis', style: { fontSize: 11, color: C.faint } }, `${watchOnly ? '参考目标' : '真实阻力'} ${plan.real_target_basis} · rr ${fixed(plan.real_first_rr ?? plan.risk_reward_ratio, 2)}`) : null,
            ]),
            h('div', { key: 'tags', style: { display: 'flex', gap: 4, flexWrap: 'wrap' } }, (plan.reason_tags ?? []).map((tg0, i) => h('span', { key: i, style: { fontSize: 11, color: toneColor(tg0.tone), border: `1px solid ${toneColor(tg0.tone)}55`, borderRadius: 4, padding: '0 6px', background: `${toneColor(tg0.tone)}14` } }, tg0.label))),
          ]),
          h('div', { key: 'r', style: { marginLeft: 'auto', display: 'flex', gap: 6, alignItems: 'center', flexShrink: 0 } }, [
            h(Btn, { key: 'copy', variant: 'primary', onClick: copy, title: '复制完整交易计划文本（含分批、止损、止盈、纪律）' }, copied === 'ok' ? '✓ 已复制' : copied === 'manual' ? '请按 Ctrl+C 复制' : copied === 'fail' ? '复制失败，请手动选择' : '一键复制交易计划'),
            onClose ? h('button', { key: 'x', type: 'button', onClick: onClose, 'aria-label': '关闭计划卡片', style: { border: 'none', background: 'transparent', color: C.dim, fontSize: 18, cursor: 'pointer', lineHeight: 1, padding: '2px 4px' } }, '×') : null,
          ]),
        ]),
        // V2.0 风控锁定提示：今日计划在顶部风控禁止新开仓 / 总仓位 ≤ 0 时强制锁定，仓位显示 0
        locked ? h('div', { key: 'locked', style: { margin: '10px 14px 0', padding: '8px 10px', background: watchOnly ? 'rgba(154,156,161,0.07)' : 'rgba(245,165,36,0.08)', border: watchOnly ? `1px solid ${C.borderStrong}` : '1px solid rgba(245,165,36,0.32)', borderRadius: 6, fontSize: 12, color: watchOnly ? C.text : C.warn, lineHeight: 1.65 } }, [
          h('div', { key: 't', style: { fontWeight: 700 } }, watchOnly ? '🔒 观察名单锁定：仅作技术结构与关键价位复盘 · 不生成交易计划 · 建议仓位 0%' : `⛔ 风控锁定：${marketStatus?.label ?? '弱势空仓'} · 建议总仓位 ≤ ${fixed(marketStatus?.max_total_position_pct, 0)}% · 禁止新开仓`),
          h('div', { key: 'd', style: { color: C.dim, marginTop: 2 } }, plan.blocked_reason || (watchOnly ? '观察名单不生成交易计划、不分配仓位，仅保留关键价位用于技术结构复盘。' : '本计划今日不可执行、实际建议仓位为 0%，仅保留价位用于研究与条件跟踪；待大盘恢复允许做多后需重新评估。')),
        ]) : null,
        // scrollable body
        manualText !== null ? h('div', { key: 'manual', style: { margin: '10px 14px 0', padding: '8px 10px', background: C.accentSoft, border: `1px solid ${C.accentDim}`, borderRadius: 6, display: 'flex', flexDirection: 'column', gap: 4 } }, [
          h('div', { key: 't', style: { fontSize: 11.5, color: C.accent, fontWeight: 600 } }, '当前内嵌浏览器不允许自动写入剪贴板：计划文本已选中，请按 Ctrl+C 复制（或手动全选复制）。'),
          h('textarea', { key: 'ta', readOnly: true, value: manualText, onFocus: (e) => e.target.select(), style: { width: '100%', height: 96, boxSizing: 'border-box', background: C.bg, color: C.text, border: `1px solid ${C.border}`, borderRadius: 4, fontFamily: MONO, fontSize: 11, padding: 6, resize: 'vertical' } }),
        ]) : null,
        h('div', { key: 'body', style: { flex: 1, minHeight: 0, overflow: 'auto', padding: '12px 14px', display: 'flex', flexDirection: 'column', gap: 12 } }, [
          // key metric tiles
          h('div', { key: 'tiles', style: { display: 'grid', gridTemplateColumns: wide ? 'repeat(auto-fit, minmax(96px, 1fr))' : 'repeat(2, minmax(0, 1fr))', gap: 8 } }, [
            ['现价', fixed(plan.current_price), C.text], [watchOnly ? '观察区间' : '买入区间', `${fixed(lo)}–${fixed(hi)}`, watchOnly ? C.dim : C.accent],
            [watchOnly ? '止损参考' : '止损价', fixed(sl), C.warn], ['止损幅度', pct(plan.stop_loss_pct, 2, false), C.warn],
            ['第一目标', tp1 !== null ? fixed(tp1) : '—', C.up], ['真实盈亏比', `${fixed(plan.real_first_rr ?? plan.risk_reward_ratio, 2)} : 1`, C.text],
            ['建议仓位', `${fixed(locked ? 0 : plan.allocated_position_pct, 2)}%`, !locked && plan.allocated_position_pct > 0 ? C.accent : C.faint], ['计划股数', `${locked ? 0 : (plan.total_shares ?? 0)} 股`, locked ? C.faint : C.text],
            ['最大亏损', `${money(plan.max_loss_amount, 0)} 元`, C.warn], ['评分', `${fixed(plan.score, 1)}（${plan.rating ?? '—'}）`, C.text],
          ].map(([k, v, color]) => h('div', { key: k, style: { background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 6, padding: '7px 9px' } }, [
            h('div', { key: 'k', style: { fontSize: 11, color: C.faint } }, k), h('div', { key: 'v', style: { fontSize: 14, fontWeight: 700, fontFamily: MONO, color, marginTop: 2, whiteSpace: 'nowrap' } }, v),
          ]))),
          // price ladder visualisation
          h('div', { key: 'ladder', style: { background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 8, padding: '10px 12px' } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent, marginBottom: 8 } }, watchOnly ? '关键价位参考（现价 / 观察区 / 止损参考 / 目标参考）' : '关键价位可视化（现价 / 买入区 / 止损 / 止盈）'),
            h('div', { key: 'track', style: { position: 'relative', height: 34, margin: '0 4px' } }, [
              h('div', { key: 'base', style: { position: 'absolute', left: 0, right: 0, top: 15, height: 4, borderRadius: 2, background: C.border } }),
              h('div', { key: 'zone', title: `买入区 ${fixed(lo)}–${fixed(hi)}`, style: { position: 'absolute', top: 11, height: 12, borderRadius: 3, left: px(lo), width: `${Math.max(2, ((hi - lo) / span) * 100).toFixed(1)}%`, background: `${C.accent}55`, border: `1px solid ${C.accent}` } }),
              ...(sl > 0 ? [h('div', { key: 'slm', title: `止损 ${fixed(sl)}`, style: { position: 'absolute', top: 6, left: px(sl), width: 2, height: 22, background: C.warn } })] : []),
              ...tg.map((x, i) => h('div', { key: `tp${i}`, title: `目标${i + 1} ${fixed(x.price)} (+${fixed(x.gain_pct)}%)`, style: { position: 'absolute', top: 6, left: px(num(x.price) ?? price), width: 2, height: 22, background: C.up, opacity: 0.45 + 0.55 * ((i + 1) / Math.max(1, tg.length)) } })),
              h('div', { key: 'now', title: `现价 ${fixed(price)}`, style: { position: 'absolute', top: 2, left: px(price), width: 10, height: 10, marginLeft: -5, borderRadius: 5, background: C.text, boxShadow: `0 0 0 2px ${C.bg2}` } }),
            ]),
            h('div', { key: 'legend', style: { display: 'flex', justifyContent: 'space-between', gap: 6, fontSize: 10.5, fontFamily: MONO, color: C.dim, marginTop: 4 } }, [
              h('span', { key: 'sl', style: { color: C.warn } }, `止损 ${fixed(sl)}`),
              h('span', { key: 'zone', style: { color: watchOnly ? C.dim : C.accent } }, `${watchOnly ? '观察' : '买入'} ${fixed(lo)}–${fixed(hi)}`),
              ...tg.map((x, i) => h('span', { key: `t${i}`, style: { color: C.up } }, `T${i + 1} ${fixed(x.price)}`)),
            ]),
          ]),
          // sub-scores
          subs.length > 0 ? h('div', { key: 'subs', style: { background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 8, padding: '10px 12px' } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent, marginBottom: 6 } }, '六维评分'),
            h('div', { key: 'g', style: { display: 'grid', gridTemplateColumns: wide ? 'repeat(auto-fit, minmax(140px, 1fr))' : 'repeat(2, minmax(0, 1fr))', gap: '6px 12px' } }, subs.map((s) => h('div', { key: s.key, style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: 11.5 } }, [
              h('span', { key: 'l', style: { width: 54, color: C.dim } }, s.label), h(Bar, { key: 'b', value: s.value }), h('span', { key: 'v', style: { width: 34, textAlign: 'right', fontFamily: MONO } }, fixed(s.value, 1)),
            ]))),
          ]) : null,
          // batches
          h('div', { key: 'batches', style: { background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 8, padding: '10px 12px' } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent, marginBottom: 6 } }, watchOnly ? '观察触发条件（不生成建仓）' : '分批建仓计划'),
            h('table', { key: 'tbl', style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
              h('thead', { key: 'h' }, h('tr', {}, ['批次', '触发条件', '点位(元)', '比例', '股数', '金额(元)'].map((c, i) => h('th', { key: c, style: { textAlign: i === 0 || i === 1 ? 'left' : 'right', padding: '3px 4px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap' } }, c)))),
              h('tbody', { key: 'b' }, batches.map((b) => h('tr', { key: b.batch }, [
                h('td', { key: 'l', style: { ...td(C.text), fontSize: 11.5 } }, b.label ?? `第${b.batch}批`),
                h('td', { key: 'req', style: { ...td(C.dim), fontSize: 11 } }, ({ breakout: '突破确认', pullback: '回踩企稳 · 需已有底仓', second_breakout: '创新高二次突破 · 需已有底仓', watch: '仅观察 · 不生成建仓' }[b.requires] ?? '价格达到点位')),
                h('td', { key: 'p', style: td(C.accent, 'right') }, fixed(b.price)), h('td', { key: 'r', style: td(C.text, 'right') }, `${fixed((num(b.ratio) ?? 0) * 100, 0)}%`),
                h('td', { key: 's', style: td(C.text, 'right') }, String(b.shares ?? '—')), h('td', { key: 'a', style: td(C.text, 'right') }, money(b.amount_yuan, 0)),
              ]))),
            ]),
          ]),
          // targets
          h('div', { key: 'targets', style: { background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 8, padding: '10px 12px' } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent, marginBottom: 6 } }, watchOnly ? '技术目标参考（不构成交易计划）' : '分批止盈计划'),
            h('table', { key: 'tbl', style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
              h('thead', { key: 'h' }, h('tr', {}, ['目标', '涨幅', '目标价(元)', '减仓比例', '盈亏比'].map((c, i) => h('th', { key: c, style: { textAlign: i === 0 ? 'left' : 'right', padding: '3px 4px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}` } }, c)))),
              h('tbody', { key: 'b' }, tg.map((x) => h('tr', { key: x.batch }, [
                h('td', { key: 'l', style: td(C.text) }, `第${x.batch}目标`), h('td', { key: 'g', style: td(toneOf(x.gain_pct), 'right') }, pct(x.gain_pct)), h('td', { key: 'p', style: td(toneOf(x.gain_pct), 'right') }, fixed(x.price)),
                h('td', { key: 'r', style: td(C.text, 'right') }, `${fixed((num(x.reduce_ratio) ?? 0) * 100, 0)}%`), h('td', { key: 'rr', style: td(C.text, 'right') }, `${fixed(x.risk_reward_ratio, 2)} : 1`),
              ]))),
            ]),
            tg[0]?.basis ? h('div', { key: 'tb', style: { fontSize: 10.5, color: C.faint, marginTop: 5, lineHeight: 1.55 } }, `目标依据：${tg[0].basis}`) : null,
            h('div', { key: 'trail', style: { fontSize: 11, color: C.faint, marginTop: 6, lineHeight: 1.6 } }, watchOnly ? `V2.5 移动止盈口径参考：浮盈达到 +${fixed(plan.trailing_stop?.activate_after_gain_pct, 0)}% 后启动，回撤 ${fixed(plan.trailing_stop?.trail_distance_pct, 0)}% 触发；观察名单不自动执行卖出。` : `移动止盈：浮盈达到 +${fixed(plan.trailing_stop?.activate_after_gain_pct, 0)}% 后启动，从最高价回撤 ${fixed(plan.trailing_stop?.trail_distance_pct, 0)}% 触发；浮盈超过 +${fixed(plan.trailing_stop?.tighten_after_gain_pct, 0)}% 后回撤阈值收紧至 ${fixed(plan.trailing_stop?.tighten_distance_pct, 0)}%。`),
          ]),
          // risk discipline
          h('div', { key: 'disc', style: { background: 'rgba(245,165,36,0.05)', border: '1px solid rgba(245,165,36,0.25)', borderRadius: 8, padding: '10px 12px', display: 'flex', flexDirection: 'column', gap: 4 } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.warn, marginBottom: 2 } }, watchOnly ? '风控纪律提醒（观察名单 · 不执行交易）' : '风控纪律提醒'),
            h('div', { key: 'a', style: { fontSize: 12, color: C.text, lineHeight: 1.65 } }, `① 止损：盘中触及 ${fixed(sl)} 按止损价成交（跳空低开按开盘价）；收盘跌破关键支撑次日离场。`),
            h('div', { key: 'b', style: { fontSize: 12, color: C.text, lineHeight: 1.65 } }, `② 仓位：建议 ${fixed(locked ? 0 : plan.allocated_position_pct, 2)}%（${locked ? 0 : (plan.total_shares ?? 0)} 股），单票上限 ${fixed(plan.max_position_pct, 0)}%，最大亏损 ${money(plan.max_loss_amount, 0)} 元（占总资金 ${pct(plan.max_loss_pct_of_capital, 2, false)}）。`),
            h('div', { key: 'c', style: { fontSize: 12, color: C.text, lineHeight: 1.65 } }, `③ 纪律：不追高于 ${fixed(hi)}；回踩加仓需已有底仓且缩量企稳，二次突破加仓需创新高；同一交易日不连续加仓。`),
            h('div', { key: 'd', style: { fontSize: 12, color: ms0Color(market), lineHeight: 1.65 } }, `④ 市场：${market?.headline ?? '—'}，当前建议总仓位上限 ${fixed(market?.max_total_position_pct, 0)}%${market?.allow_new_positions === false ? '（禁止新开仓，仅观察）' : ''}。`),
            (plan.notes ?? []).map((n, i) => h('div', { key: `n${i}`, style: { fontSize: 11.5, color: C.dim, lineHeight: 1.6 } }, `· ${n}`)),
          ]),
          // full reasons
          (plan.reasons ?? []).length > 0 ? h('div', { key: 'reasons', style: { display: 'flex', flexDirection: 'column', gap: 3 } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent } }, '完整入选理由'),
            ...(plan.reasons ?? []).map((r, i) => h('div', { key: `r${i}`, style: { fontSize: 11.5, color: C.dim, lineHeight: 1.6, paddingLeft: 8, borderLeft: `2px solid ${C.accentDim}` } }, r)),
          ]) : null,
          h('div', { key: 'memo', style: { fontSize: 11, color: C.faint, lineHeight: 1.6 } }, watchOnly ? '观察名单仅用于技术结构、量价与关键价位复盘，不生成交易计划、不占用资金或持仓名额，不构成投资建议。' : '「一键复制交易计划」将把上述分批建仓、止盈、止损与纪律复制为纯文本，可直接粘贴到盘前交易备忘录。仅供研究与模拟追踪，不构成投资建议。'),
        ]),
      ])
    }
    const ms0Color = (market) => (market?.allow_new_positions === false ? C.warn : C.accent)

    /** Simple code viewer for the engine source files. */
    function CodeView(props) {
      const files = [
        ['screener/mainline_leader.py', '主线龙头 v2 · 评分与硬门槛'],
        ['screener/v2_analysis.py', '趋势阶段 / 量价 / ATR 风险收益'],
        ['screener/market_context.py', '市场环境与行业强度'],
        ['trade_planner/planner.py', '交易计划生成与组合约束'],
        ['tracker/simulator.py', '模拟成交状态机'],
        ['backtest/metrics.py', '回测绩效指标'],
      ]
      const [file, setFile] = React.useState(files[3][0])
      const [state, setState] = React.useState({ status: 'loading', content: '', error: null })
      React.useEffect(() => {
        let cancelled = false
        setState({ status: 'loading', content: '', error: null })
        request('source', { name: file }, { timeoutMs: 20000 })
          .then((v) => { if (!cancelled) setState({ status: 'ready', content: v?.content ?? '', error: null }) })
          .catch((e) => { if (!cancelled) setState({ status: 'error', content: '', error: e?.message ?? String(e) }) })
        return () => { cancelled = true }
      }, [file])
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12, minHeight: 0 } }, [
        h(Panel, { key: 'bar' }, [
          h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, '引擎核心源码（只读）'),
          h('div', { key: 'files', style: { display: 'flex', gap: 6, flexWrap: 'wrap' } }, files.map(([name, desc]) => h('button', {
            key: name, type: 'button', onClick: () => setFile(name), title: desc,
            style: { border: `1px solid ${file === name ? C.accent : C.border}`, borderRadius: 6, background: file === name ? C.accentSoft : C.bg2, color: file === name ? C.accent : C.text, fontSize: 11.5, padding: '4px 9px', cursor: 'pointer', fontFamily: MONO },
          }, name.split('/').pop()))),
          h('div', { key: 'd', style: { fontSize: 11, color: C.faint, marginTop: 6 } }, files.find(([n]) => n === file)?.[1] ?? ''),
        ]),
        h(Panel, { key: 'code', style: { padding: 0, overflow: 'hidden', display: 'flex', flexDirection: 'column', minHeight: 0 } }, [
          h('div', { key: 'path', style: { padding: '7px 12px', borderBottom: `1px solid ${C.border}`, fontSize: 11.5, color: C.dim, fontFamily: MONO, background: C.bg2, display: 'flex', justifyContent: 'space-between' } }, [
            h('span', { key: 'p' }, `src/ashare_planner/${file}`), h('span', { key: 'l' }, state.status === 'ready' ? `${state.content.split('\n').length} 行` : ''),
          ]),
          state.status === 'loading' ? h('div', { key: 'ld', style: { padding: 12 } }, h(Skeleton, { rows: 8 })) : null,
          state.status === 'error' ? h('div', { key: 'er', style: { padding: 12 } }, h(Notice, { error: true, title: '读取源码失败', body: state.error })) : null,
          state.status === 'ready' ? h('pre', { key: 'pre', style: { margin: 0, padding: '10px 12px', overflow: 'auto', fontSize: 12, lineHeight: 1.55, fontFamily: MONO, color: C.text, whiteSpace: 'pre', flex: 1, minHeight: 0 } }, state.content) : null,
        ]),
      ])
    }
    /* -------------------------------------------------------------- overview */
    function td(color, align = 'left') {
      return { padding: '6px 6px', color: color ?? C.text, textAlign: align, borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap' }
    }
    function MiniStat(props) {
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 1 } }, [
        h('span', { key: 'l', style: { fontSize: 11, color: C.dim } }, props.label),
        h('span', { key: 'v', style: { fontSize: 17, fontWeight: 700, fontFamily: MONO, color: props.color ?? C.text } }, String(props.value)),
      ])
    }
    function RatioRow(props) {
      return h('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } }, [
        h('span', { key: 'l', style: { width: 86, color: C.dim, flexShrink: 0 } }, props.label),
        h(Bar, { key: 'b', value: props.value, color: props.value >= props.threshold ? C.accent : C.warn }),
        h('span', { key: 'v', style: { width: 52, textAlign: 'right', fontFamily: MONO, color: C.text } }, props.text),
      ])
    }

    /** v2 dashboard: dense selection table on the left (58%) + persistent trade-plan card on the right (42%). */
    function DashboardView(props) {
      const { t, dash, pickedCode, onPick, market, marketStatus, onRunScreen, busy, copied, onCopy } = props
      const rawPlans = Array.isArray(dash?.plans) ? dash.plans : []
      const watchlistPlans = Array.isArray(dash?.watchlist_plans) ? dash.watchlist_plans : []
      const executableCount = rawPlans.filter((p) => p.actionable === true && !riskLocked(marketStatus, p)).length
      const watchMode = (executableCount === 0 || dash?.watchlist_fallback === true) && watchlistPlans.length > 0
      const plans = watchMode ? watchlistPlans : rawPlans
      const posByCode = {}
      for (const p of dash?.positions ?? []) posByCode[p.code] = p
      const [filter, setFilter] = React.useState('all')
      const filtered = plans.filter((p) => {
        const st = planState(p, posByCode, marketStatus)
        if (filter === 'exec') return st === 'watching'
        if (filter === 'watch') return st === 'observing' || st === 'locked'
        return true
      }).sort((a, b) => {
        const rank = { watching: 0, holding: 1, locked: 2, observing: 3, closed: 4, expired: 5 }
        return (rank[planState(a, posByCode, marketStatus)] ?? 9) - (rank[planState(b, posByCode, marketStatus)] ?? 9) || (b.allocated_position_pct || 0) - (a.allocated_position_pct || 0) || (b.score || 0) - (a.score || 0)
      })
      // V2.5-Pro 常驻双栏：页面打开/刷新/切换筛选/切换运行批次时，默认自动选中列表第一只；点击任意行只切换、不收起。
      const firstCode = filtered.length > 0 ? filtered[0].code : null
      const effectiveCode = pickedCode && filtered.some((p) => p.code === pickedCode) ? pickedCode : firstCode
      const selected = filtered.find((p) => p.code === effectiveCode) ?? null
      React.useEffect(() => {
        if (firstCode && effectiveCode !== pickedCode) onPick(firstCode)
      }, [firstCode, effectiveCode, pickedCode, onPick])
      const handlePick = (code) => { onPick(code) }
      const locked = riskLocked(marketStatus)
      const counts = {
        all: plans.length,
        exec: plans.filter((p) => planState(p, posByCode, marketStatus) === 'watching').length,
        watch: plans.filter((p) => { const s = planState(p, posByCode, marketStatus); return s === 'observing' || s === 'locked' }).length,
        locked: plans.filter((p) => planState(p, posByCode, marketStatus) === 'locked').length,
      }
      const stats = dash?.latest_run?.stats ?? {}
      const acct = dash?.account ?? {}
      const myPos = Array.isArray(dash?.my_positions) ? dash.my_positions : []
      const myPnl = myPos.reduce((s, p) => s + (num(p.pnl) ?? 0), 0)
      const expiredCount = num(dash?.expired_plans) ?? 0
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 10, minHeight: 0, flex: 1 } }, [
        // summary strip
        h('div', { key: 'strip', style: { display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', flexShrink: 0 } }, [
          h('span', { key: 'run', style: { fontSize: 11.5, color: C.dim, fontFamily: MONO } }, `最新运行 ${dash?.latest_run?.run_date ?? '—'} · ${stats.strategy === 'mainline_leader_v2' ? t('strategyV2') : t('strategyV1')} · 候选 ${dash?.latest_run?.candidate_count ?? 0} 只 · 可执行 ${executableCount} 只`),
          h('span', { key: 'sep', style: { color: C.faint } }, '|'),
          h('span', { key: 'acct', style: { fontSize: 11.5, color: C.dim } }, '真实总资产 ', h('span', { style: { color: C.accent, fontFamily: MONO, fontWeight: 700 } }, money(dash?.real_portfolio?.total_assets)), ` · 现金 ${money(dash?.real_portfolio?.cash)} · 持仓 ${myPos.length} 只 · 追踪池 ${acct.holding_count ?? 0} 只`),
          h('span', { key: 'sep2', style: { color: C.faint } }, '|'),
          h('span', { key: 'my', style: { fontSize: 11.5, color: C.dim } }, `真实浮盈 `, myPos.length ? h('span', { style: { color: toneOf(myPnl), fontFamily: MONO } }, `${myPnl >= 0 ? '+' : ''}${money(myPnl)} 元`) : '—'),
          h('div', { key: 'spacer', style: { flex: 1 } }),
          h('div', { key: 'filters', style: { display: 'flex', gap: 4 } }, [['all', `全部 ${counts.all}`], ['exec', `可执行 ${counts.exec}`], ['watch', `观察/锁定 ${counts.watch}`]].map(([id, label]) => h('button', {
            key: id, type: 'button', onClick: () => setFilter(id),
            style: { border: `1px solid ${filter === id ? C.accentDim : C.border}`, background: filter === id ? C.accentSoft : C.bg2, color: filter === id ? C.accent : C.dim, fontSize: 11.5, padding: '3px 9px', borderRadius: 5, cursor: 'pointer' },
          }, label))),
          h(Btn, { key: 'run', variant: 'primary', disabled: busy, onClick: onRunScreen }, busy ? t('jobRunning') : t('runScreen')),
        ]),
        // V2.0 实时风控锁定横幅
        (locked || watchMode) ? h('div', { key: 'lockbar', style: { display: 'flex', alignItems: 'center', gap: 8, padding: '6px 10px', borderRadius: 6, background: watchMode ? 'rgba(154,156,161,0.07)' : 'rgba(245,165,36,0.07)', border: watchMode ? `1px solid ${C.borderStrong}` : '1px solid rgba(245,165,36,0.32)', fontSize: 12, color: watchMode ? C.text : C.warn, flexShrink: 0 } }, [
          h('span', { key: 't', style: { fontWeight: 700 } }, watchMode ? '👁 观察名单回退 · 仅供复盘' : '⛔ 实时风控锁定'),
          h('span', { key: 'd', style: { color: C.text } }, watchMode
            ? `今日可执行计划 0 条 · 自动加载观察名单 ${plans.length} 只 · ${marketStatus?.label ?? '—'} · 建议总仓位 ≤ ${fixed(marketStatus?.max_total_position_pct, 0)}%`
            : `${marketStatus?.label ?? '弱势空仓'} · 建议总仓位 ≤ ${fixed(marketStatus?.max_total_position_pct, 0)}% · ${marketStatus?.allow_new_positions === false ? '禁止新开仓' : '仓位上限为 0'}`),
          h('span', { key: 'n', style: { color: C.dim } }, watchMode
            ? '全部锁定为「风控锁定 / 禁止开仓」，仓位 0%，不触发买入，仅供技术结构复盘。'
            : (counts.locked > 0 ? `今日 ${counts.locked} 条计划已全部锁定为「禁止开仓」，仓位显示为 0%，不会触发买入。` : '当前没有今日新计划。')),
        ]) : null,
        // main split: table + persistent plan card
        h('div', { key: 'split', style: { display: 'flex', gap: 10, alignItems: 'stretch', flex: 1, minHeight: 0 } }, [
          h('div', { key: 'list', style: { flex: '58 1 0%', minWidth: 0, minHeight: 0, display: 'flex', flexDirection: 'column', background: C.panel, border: `1px solid ${C.border}`, borderRadius: 8, overflow: 'hidden' } }, [
            h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, padding: '8px 12px', borderBottom: `1px solid ${C.border}`, flexShrink: 0, flexWrap: 'wrap' } }, [
              h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, `核心选股列表 · ${dash?.latest_run_date ?? dash?.latest_run?.run_date ?? '—'}（${watchMode ? `观察名单回退 ${plans.length} 只 · 可执行 0` : `今日计划 ${plans.length} 条`}）`),
              h('span', { key: 'h', style: { fontSize: 11, color: C.faint } }, watchMode ? '默认选中第一只 · 观察名单全部锁定 / 仓位 0% · 右侧常驻卡片复盘技术结构' : '默认选中第一只 · 右侧常驻《单票交易计划与风控详情卡》· 点击任意行实时切换'),
              expiredCount > 0 ? h('span', { key: 'exp', style: { fontSize: 11, color: C.faint, fontFamily: MONO, marginLeft: 'auto' } }, `历史过期 ${expiredCount} 条已隔离`) : null,
            ]),
            filtered.length === 0
              ? h('div', { key: 'e', style: { padding: 14, fontSize: 12, color: C.dim, lineHeight: 1.8 } }, plans.length === 0
                ? (dash?.latest_run_date ? `最新交易日 ${dash.latest_run_date} 没有生成今日计划，今日观察名单也为空（历史未触发的旧计划已自动过期隔离，不再混入今日选股）。可点击右上角「开始选股」重新运行。` : '暂无选股结果；点击右上角「开始选股」运行一次真实选股（约 1–3 分钟）。')
                : '当前筛选下没有标的。')
              : h(StockTable, { key: 'tbl', plans: filtered, pickedCode: effectiveCode, onPick: handlePick, posByCode, marketStatus, watchMode }),
          ]),
          selected ? h('div', { key: 'drawer', style: { flex: '42 1 0%', minWidth: 0, minHeight: 0, borderRadius: 8, overflow: 'hidden', border: `1px solid ${C.border}`, animation: 'sp-drawer 0.18s ease-out', display: 'flex' } }, [
            h(TradePlanCard, { key: 'card', plan: selected, market, onCopy, copied, wide: true, marketStatus }),
          ]) : h('div', { key: 'drawer-empty', style: { flex: '42 1 0%', minWidth: 0, minHeight: 0, borderRadius: 8, border: `1px solid ${C.border}`, background: C.panel, display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24, color: C.dim, fontSize: 12.5, lineHeight: 1.8, textAlign: 'center' } }, '当前列表暂无标的。点击上方「开始选股」生成最新批次计划后，右侧将在此常驻展示第一只的单票交易计划与风控详情。'),
        ]),
        // compact market + breadth footer row
        h('div', { key: 'foot', className: 'sp-dash-grid', style: { display: 'grid', gridTemplateColumns: 'minmax(0, 1.2fr) minmax(0, 1fr) minmax(0, 1fr)', gap: 10, flexShrink: 0 } }, [
          h(Panel, { key: 'basis', style: { padding: '9px 12px' } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent, marginBottom: 4 } }, '大盘环境与均线依据'),
            h('div', { key: 'l', style: { fontSize: 12, color: C.text, lineHeight: 1.6 } }, dash?.latest_run?.regime?.advice ?? '—'),
            h('div', { key: 'e', style: { fontSize: 11, color: C.dim, fontFamily: MONO, marginTop: 4 } }, `上证 ${fixed(market?.evidence?.close)} · MA5 ${fixed(market?.evidence?.ma5)} · MA20 ${fixed(market?.evidence?.ma20)} · 偏离 ${pct(market?.evidence?.above_ma20_pct)} · 来源 ${dash?.latest_run?.regime?.source ?? '—'}`),
          ]),
          h(Panel, { key: 'breadth', style: { padding: '9px 12px' } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent, marginBottom: 4 } }, '市场广度与情绪'),
            (() => { const b = stats.market?.breadth ?? {}; return h('div', { key: 'g', style: { display: 'grid', gridTemplateColumns: 'repeat(4, auto)', gap: '4px 14px', justifyContent: 'start', fontSize: 11.5 } }, [
              ['上涨', b.up ?? '—', C.up], ['下跌', b.down ?? '—', C.down], ['涨停', b.limit_up ?? '—', C.up], ['跌停', b.limit_down ?? '—', C.down],
              ['上涨占比', `${fixed((num(b.up_ratio) ?? 0) * 100, 1)}%`, C.text], ['涨跌比', fixed(b.advance_decline_ratio, 2), C.text], ['两市成交', `${fixed(b.total_amount_yi, 0)} 亿`, C.text], ['样本', `${b.total_stocks ?? '—'} 只`, C.dim],
            ].flatMap(([k, v, color]) => [h('span', { key: `k${k}`, style: { color: C.faint } }, k), h('span', { key: `v${k}`, style: { color, fontFamily: MONO, fontWeight: 600 } }, String(v))])) })(),
          ]),
          h(Panel, { key: 'ind', style: { padding: '9px 12px' } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent, marginBottom: 4 } }, `行业强度榜 · 主线：${(stats.mainline_industries ?? []).length ? stats.mainline_industries.join('、') : '无'}`),
            h('div', { key: 'l', style: { display: 'flex', flexDirection: 'column', gap: 3 } }, (stats.industry_top ?? []).slice(0, 4).map((r) => h('div', { key: r.rank ?? r.name, style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: 11.5 } }, [
              h('span', { key: 'r', style: { color: C.faint, width: 14, fontFamily: MONO } }, String(r.rank)), h('span', { key: 'n', style: { width: 60, color: C.text } }, r.name),
              h('div', { key: 'b', style: { flex: 1, display: 'flex' } }, h(Bar, { key: 'bar', value: r.score })), h('span', { key: 's', style: { width: 36, textAlign: 'right', fontFamily: MONO, color: C.accent } }, fixed(r.score, 1)),
              h('span', { key: 't', style: { width: 46, textAlign: 'right', fontFamily: MONO, color: toneOf(r.today) } }, pct(r.today)), r.is_mainline ? h(Badge, { key: 'm', color: C.accent }, '主线') : null,
            ]))),
          ]),
        ]),
      ])
    }

    /* ---------------------------------------------------------------- screen */
    function subScoreList(metrics) {
      const sub = metrics?.sub_scores ?? {}
      const v2 = [['market', '市场环境'], ['sector', '主线板块'], ['rs', '龙头强度'], ['pattern', '趋势阶段'], ['volume_price', '量价行为'], ['risk_reward', '风险收益']]
      const v1 = [['trend', '趋势'], ['volume_price', '量价'], ['turnover', '换手'], ['sector', '板块'], ['liquidity', '流动性']]
      const keys = Object.keys(sub)
      const isV2 = keys.some((k) => ['market', 'rs', 'pattern', 'risk_reward'].includes(k))
      return (isV2 ? v2 : v1).filter(([k]) => num(sub[k]) !== null).map(([k, label]) => ({ key: k, label, value: num(sub[k]) }))
    }

    function CandidateDetail(props) {
      const { row } = props
      const m = row.metrics ?? {}
      const sub = subScoreList(m)
      const reasons = Array.isArray(row.reasons) ? row.reasons : []
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 10 } }, [
        h('div', { key: 'hd', style: { display: 'flex', alignItems: 'baseline', gap: 10, flexWrap: 'wrap' } }, [
          h('span', { key: 'n', style: { fontSize: 15, fontWeight: 700 } }, `${row.name} `, h('span', { style: { color: C.accent, fontFamily: MONO, fontSize: 13 } }, row.code)),
          h(Badge, { key: 's', color: C.accent }, `评分 ${fixed(row.score, 1)} · ${row.rating ?? '—'}`),
          m.stage_label ? h(Badge, { key: 'st', color: C.warn }, m.stage_label) : null,
          m.sw_industry ? h(Badge, { key: 'ind', color: C.dim }, m.sw_industry) : (row.sector ? h(Badge, { key: 'sec', color: C.dim }, row.sector) : null),
          m.watch_only ? h(Badge, { key: 'w', color: C.warn }, '研究用观察名单 · 不可执行') : null,
        ]),
        sub.length > 0 ? h('div', { key: 'sub', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '6px 14px' } },
          sub.map((s) => h('div', { key: s.key, style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 } }, [
            h('span', { key: 'l', style: { width: 62, color: C.dim } }, s.label),
            h(Bar, { key: 'b', value: s.value }),
            h('span', { key: 'v', style: { width: 42, textAlign: 'right', fontFamily: MONO, color: C.text } }, fixed(s.value, 1)),
          ]))) : null,
        h('div', { key: 'kv', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))', gap: '5px 14px', fontSize: 12 } }, [
          ['量比', fixed(m.volume_ratio)], ['换手率', pct(m.turnover_rate, 2, false)], ['成交额', yi(m.amount)], ['流通市值', yi(m.float_market_cap)],
          ['距 MA20', pct(m.above_ma20_pct, 2, false)], ['MA20', fixed(m.ma20)], ['20日超额', pct(m.excess_market)], ['行业超额', pct(m.excess_sector)],
          ['ATR%', pct(m.atr_pct, 2, false)], ['止损幅度', pct(m.stop_pct, 2, false)], ['盈亏比', fixed(m.risk_reward)], ['期望收益', pct(m.expected_value_pct)],
        ].filter(([, v]) => v !== '—').map(([k, v]) => h('div', { key: k, style: { display: 'flex', justifyContent: 'space-between', gap: 8, borderBottom: `1px dashed ${C.border}`, paddingBottom: 3 } }, [
          h('span', { key: 'k', style: { color: C.dim } }, k), h('span', { key: 'v', style: { fontFamily: MONO, color: C.text } }, v),
        ]))),
        reasons.length > 0 ? h('div', { key: 'reasons', style: { display: 'flex', flexDirection: 'column', gap: 4 } }, [
          h('div', { key: 't', style: { fontSize: 12, color: C.accent, fontWeight: 600 } }, '入选理由'),
          ...reasons.map((r, i) => h('div', { key: `r${i}`, style: { fontSize: 12, color: C.text, lineHeight: 1.6, paddingLeft: 10, borderLeft: `2px solid ${C.accentDim}` } }, r)),
        ]) : null,
      ])
    }

    function ScreenView(props) {
      const { t, dash, runData, runStatus, selectedRunDate, onSelectRun, onPick, pickedCode, onRunScreen, busy } = props
      const run = runData?.run ?? dash?.latest_run
      const stats = run?.stats ?? {}
      const runs = dash?.runs ?? []
      const candidates = runData?.candidates ?? []
      const watchlist = runData?.watchlist ?? []
      const picked = [...candidates, ...watchlist].find((c) => c.code === pickedCode) ?? null
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } }, [
        h('div', { key: 'bar', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } }, [
          h('span', { key: 'l', style: { fontSize: 12, color: C.dim } }, '运行记录'),
          h('select', { key: 'sel', value: selectedRunDate ?? run?.run_date ?? '', onChange: (e) => onSelectRun(e.target.value), style: { background: C.bg2, color: C.text, border: `1px solid ${C.border}`, borderRadius: 6, padding: '4px 8px', fontSize: 12 } },
            runs.map((r) => h('option', { key: r.run_date, value: r.run_date }, `${r.run_date} · ${r.strategy === 'mainline_leader_v2' ? t('strategyV2') : t('strategyV1')} · 候选 ${r.candidate_count} · 可执行 ${r.actionable_count}`))),
          h('span', { key: 'st', style: { fontSize: 12, color: C.dim } }, stats.strategy === 'mainline_leader_v2' ? `全市场 ${stats.snapshot_total ?? '—'} 只 · 主线行业 ${(stats.mainline_industries ?? []).length} 个 · 硬门槛通过 ${stats.after_hard_filters ?? '—'} · 日K分析 ${stats.after_kline ?? '—'} · 合格 ${stats.v2_qualified ?? '—'}` : `全市场 ${stats.snapshot_total ?? '—'} 只 · 量价预筛 ${stats.after_prefilter ?? '—'} · 技术面通过 ${stats.after_technical ?? '—'}`),
          h(Btn, { key: 'run', variant: 'primary', disabled: busy || runStatus === 'refreshing', onClick: onRunScreen, style: { marginLeft: 'auto' } }, busy ? t('jobRunning') : t('runScreen')),
        ]),
        runData && runData.found === false ? h(Notice, { key: 'nf', title: '没有找到该交易日的选股记录', body: '请选择其它运行日期，或点击「开始选股」生成一次新运行。' }) : null,
        h(Panel, { key: 'cand' }, [
          h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 } }, [
            h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, `候选股票（可执行池 ${candidates.length} 只）`),
            h('span', { key: 'h', style: { fontSize: 11, color: C.faint } }, '点击任意一行查看六维评分与入选理由'),
          ]),
          candidates.length === 0
            ? h('div', { key: 'e', style: { fontSize: 12, color: C.dim, padding: '6px 0' } }, stats.strategy === 'mainline_leader_v2' ? '今日没有同时满足主线板块、龙头强度、趋势阶段、量价与风险收益的股票；市场禁止做多时仅输出下方研究用观察名单。' : '今日没有符合策略条件的候选股票。')
            : h('div', { key: 'tbl', style: { overflow: 'auto' } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
                h('thead', { key: 'h' }, h('tr', {}, ['#', '代码', '名称', '评分', '评级', '行业', '现价', '涨幅', '趋势阶段', '20日超额', '止损幅度', '盈亏比', '量比', '换手', '成交额'].map((c, i) => h('th', { key: c, style: { textAlign: i >= 6 && i <= 14 ? 'right' : 'left', padding: '5px 6px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap' } }, c)))),
                h('tbody', { key: 'b' }, candidates.map((r, i) => {
                  const m = r.metrics ?? {}
                  const active = pickedCode === r.code
                  return h('tr', { key: r.code, onClick: () => onPick(r.code), ...rowProps(() => onPick(r.code)), style: { cursor: 'pointer', background: active ? C.accentSoft : (i % 2 ? 'transparent' : 'rgba(255,255,255,0.02)') } }, [
                    h('td', { key: 'r', style: td(C.faint) }, String(r.rank ?? i + 1)), h('td', { key: 'c', style: td(C.accent, 'left') }, r.code), h('td', { key: 'n', style: td(C.text, 'left') }, r.name),
                    h('td', { key: 's', style: td(C.accent, 'right') }, fixed(r.score, 1)), h('td', { key: 'g', style: td(C.dim, 'left') }, r.rating ?? '—'),
                    h('td', { key: 'i', style: td(C.dim, 'left') }, m.sw_industry ?? r.sector ?? '—'), h('td', { key: 'p', style: td(C.text, 'right') }, fixed(r.price)),
                    h('td', { key: 'ch', style: td(toneOf(r.change_pct), 'right') }, pct(r.change_pct)), h('td', { key: 'st', style: td(C.warn, 'left') }, m.stage_label ?? '—'),
                    h('td', { key: 'ex', style: td(toneOf(m.excess_market), 'right') }, pct(m.excess_market)), h('td', { key: 'sp', style: td(C.text, 'right') }, pct(m.stop_pct, 2, false)),
                    h('td', { key: 'rr', style: td(C.text, 'right') }, fixed(m.risk_reward)), h('td', { key: 'vr', style: td(C.text, 'right') }, fixed(m.volume_ratio)),
                    h('td', { key: 'tr', style: td(C.text, 'right') }, pct(m.turnover_rate, 2, false)), h('td', { key: 'am', style: td(C.text, 'right') }, yi(m.amount)),
                  ])
                })),
              ])),
          picked && candidates.includes(picked) ? h('div', { key: 'detail', style: { marginTop: 10, padding: '10px 12px', background: C.bg2, borderRadius: 8, border: `1px solid ${C.border}` } }, h(CandidateDetail, { row: picked })) : null,
        ]),
        h(Panel, { key: 'watch' }, [
          h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 } }, [
            h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, `研究用观察名单（${watchlist.length} 只）`),
            h('span', { key: 'h', style: { fontSize: 11, color: C.warn } }, '市场禁止做多时仅跟踪：不生成交易计划、不分配仓位、不进入模拟买入'),
          ]),
          watchlist.length === 0
            ? h('div', { key: 'e', style: { fontSize: 12, color: C.dim } }, '本次运行没有观察名单股票。')
            : h('div', { key: 'tbl', style: { overflow: 'auto' } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
                h('thead', { key: 'h' }, h('tr', {}, ['代码', '名称', '收盘', '评分', '趋势阶段', '行业', '20日相对沪深300', '止损幅度', '盈亏比', '说明'].map((c, i) => h('th', { key: c, style: { textAlign: i >= 2 && i <= 8 ? 'right' : 'left', padding: '5px 6px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap' } }, c)))),
                h('tbody', { key: 'b' }, watchlist.map((r) => {
                  const m = r.metrics ?? {}
                  const active = pickedCode === r.code
                  return h('tr', { key: r.code, onClick: () => onPick(r.code), ...rowProps(() => onPick(r.code)), style: { cursor: 'pointer', background: active ? C.accentSoft : 'transparent' } }, [
                    h('td', { key: 'c', style: td(C.accent) }, r.code), h('td', { key: 'n', style: td() }, r.name), h('td', { key: 'p', style: td(C.text, 'right') }, fixed(r.price)),
                    h('td', { key: 's', style: td(C.accent, 'right') }, fixed(r.score, 1)), h('td', { key: 'st', style: td(C.warn, 'right') }, m.stage_label ?? '—'),
                    h('td', { key: 'i', style: td(C.dim, 'right') }, m.sw_industry ?? r.sector ?? '—'), h('td', { key: 'ex', style: td(toneOf(m.excess_market), 'right') }, pct(m.excess_market)),
                    h('td', { key: 'sp', style: td(C.text, 'right') }, pct(m.stop_pct, 2, false)), h('td', { key: 'rr', style: td(C.text, 'right') }, fixed(m.risk_reward)), h('td', { key: 'w', style: td(C.warn, 'left') }, '仅观察'),
                  ])
                })),
              ])),
          picked && watchlist.includes(picked) ? h('div', { key: 'detail', style: { marginTop: 10, padding: '10px 12px', background: C.bg2, borderRadius: 8, border: `1px solid ${C.border}` } }, h(CandidateDetail, { row: picked })) : null,
        ]),
      ])
    }
    /* ----------------------------------------------------------------- plans */
    function planStatusLabel(p, t) {
      if (p.status === 'holding') return t('planHold')
      if (p.status === 'closed') return t('planClosed')
      return p.actionable ? t('planExec') : t('planWatch')
    }

    function PlanDetail(props) {
      const { plan } = props
      const t = plan.take_profit_targets ?? []
      const batches = plan.entry_batches ?? []
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 10 } }, [
        h('div', { key: 'hd', style: { display: 'flex', alignItems: 'baseline', gap: 10, flexWrap: 'wrap' } }, [
          h('span', { key: 'n', style: { fontSize: 16, fontWeight: 700 } }, `${plan.name} `, h('span', { style: { color: C.accent, fontFamily: MONO, fontSize: 13 } }, plan.code)),
          h(Badge, { key: 'st', color: plan.actionable ? C.accent : C.faint }, plan.actionable ? '✅ 可执行' : '⏸ 观察'),
          h('span', { key: 'sc', style: { fontSize: 12, color: C.dim } }, `评分 ${fixed(plan.score, 1)}（${plan.rating ?? '—'}） · ${plan.sector ?? '—'} · 交易日 ${plan.run_date}`),
        ]),
        h('div', { key: 'cards', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(118px, 1fr))', gap: 8 } }, [
          ['最新价', fixed(plan.current_price), C.text], ['买入触发价', fixed(plan.entry_trigger_price), C.accent], ['买入区间', `${fixed(plan.entry_range_low)} – ${fixed(plan.entry_range_high)}`, C.text],
          ['硬止损价', fixed(plan.stop_loss_price), C.warn], ['止损幅度', pct(plan.stop_loss_pct, 2, false), C.warn], ['盈亏比', `${fixed(plan.risk_reward_ratio, 2)} : 1`, C.text],
          ['建议仓位', `${fixed(plan.allocated_position_pct, 2)}%`, plan.allocated_position_pct > 0 ? C.accent : C.faint], ['计划股数', `${plan.total_shares ?? 0} 股`, C.text],
          ['预计金额', `${money(plan.total_amount_yuan, 0)} 元`, C.text], ['最大亏损', `${money(plan.max_loss_amount, 0)} 元`, C.warn], ['占总资金', pct(plan.max_loss_pct_of_capital, 2, false), C.dim],
        ].map(([k, v, color]) => h('div', { key: k, style: { background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 6, padding: '7px 9px' } }, [
          h('div', { key: 'k', style: { fontSize: 11, color: C.dim } }, k), h('div', { key: 'v', style: { fontSize: 14, fontWeight: 700, fontFamily: MONO, color, marginTop: 2, whiteSpace: 'nowrap' } }, v),
        ]))),
        h('div', { key: 'cols', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 10 } }, [
          h('div', { key: 'buy', style: { background: C.bg2, borderRadius: 8, padding: '9px 11px', border: `1px solid ${C.border}` } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent, marginBottom: 6 } }, `建仓规则 · ${plan.trigger_type === 'pullback' ? '回踩' : '突破'}分批`),
            h('table', { key: 'tbl', style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
              h('thead', { key: 'h' }, h('tr', {}, ['批次', '点位(元)', '占总资金', '金额(元)', '股数'].map((c, i) => h('th', { key: c, style: { textAlign: i === 0 ? 'left' : 'right', padding: '3px 4px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}` } }, c)))),
              h('tbody', { key: 'b' }, batches.map((b) => h('tr', { key: b.batch, title: b.trigger_note ?? '' }, [
                h('td', { key: 'l', style: td(C.text) }, b.label ?? `第${b.batch}批`), h('td', { key: 'p', style: td(C.accent, 'right') }, fixed(b.price)),
                h('td', { key: 'r', style: td(C.text, 'right') }, `${fixed((num(b.ratio) ?? 0) * 100, 0)}%`), h('td', { key: 'a', style: td(C.text, 'right') }, money(b.amount_yuan, 0)), h('td', { key: 's', style: td(C.text, 'right') }, String(b.shares ?? '—')),
              ]))),
            ]),
            h('div', { key: 'note', style: { fontSize: 11, color: C.faint, marginTop: 6, lineHeight: 1.6 } }, batches.map((b) => `${b.label ?? ''} ${b.trigger_note ?? ''}`.trim()).join('；')),
          ]),
          h('div', { key: 'sell', style: { background: C.bg2, borderRadius: 8, padding: '9px 11px', border: `1px solid ${C.border}` } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent, marginBottom: 6 } }, '止盈规则 · 分批止盈 + 移动止盈'),
            h('table', { key: 'tbl', style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
              h('thead', { key: 'h' }, h('tr', {}, ['目标', '涨幅', '目标价(元)', '减仓比例', '盈亏比'].map((c, i) => h('th', { key: c, style: { textAlign: i === 0 ? 'left' : 'right', padding: '3px 4px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}` } }, c)))),
              h('tbody', { key: 'b' }, t.map((x) => h('tr', { key: x.batch }, [
                h('td', { key: 'l', style: td(C.text) }, `第${x.batch}目标`), h('td', { key: 'g', style: td(toneOf(x.gain_pct), 'right') }, pct(x.gain_pct)), h('td', { key: 'p', style: td(toneOf(x.gain_pct), 'right') }, fixed(x.price)),
                h('td', { key: 'r', style: td(C.text, 'right') }, `${fixed((num(x.reduce_ratio) ?? 0) * 100, 0)}%`), h('td', { key: 'rr', style: td(C.text, 'right') }, `${fixed(x.risk_reward_ratio, 2)} : 1`),
              ]))),
            ]),
            h('div', { key: 'trail', style: { fontSize: 11, color: C.faint, marginTop: 6, lineHeight: 1.6 } }, `移动止盈：浮盈达到 +${fixed(plan.trailing_stop?.activate_after_gain_pct, 0)}% 后启动，从最高价回撤 ${fixed(plan.trailing_stop?.trail_distance_pct, 0)}% 触发；浮盈超过 +${fixed(plan.trailing_stop?.tighten_after_gain_pct, 0)}% 后回撤阈值收紧至 ${fixed(plan.trailing_stop?.tighten_distance_pct, 0)}%。`),
          ]),
        ]),
        plan.notes && plan.notes.length > 0 ? h('div', { key: 'notes', style: { display: 'flex', flexDirection: 'column', gap: 3 } }, plan.notes.map((n, i) => h('div', { key: `n${i}`, style: { fontSize: 12, color: C.dim, paddingLeft: 10, borderLeft: `2px solid ${C.accentDim}`, lineHeight: 1.6 } }, n))) : null,
        h('div', { key: 'disc', style: { fontSize: 11, color: C.faint, lineHeight: 1.6 } }, `资金与风控红线：总资金 ${money(plan.total_capital, 0)} 元 · 单票上限 ${fixed(plan.max_position_pct, 0)}% · 最多持有 ${plan.max_holdings ?? '—'} 只 · 每日最多新开 ${plan.max_new_positions_per_day ?? '—'} 只 · 单板块 ≤ ${fixed(plan.max_sector_concentration_pct, 0)}% · 现金保留 ≥ ${fixed(plan.min_cash_reserve_pct, 0)}%。本表仅用于个人研究与模拟追踪，不构成投资建议。`),
      ])
    }

    function PlansView(props) {
      const { t, dash, pickedCode, onPick } = props
      const plans = Array.isArray(dash?.plans) ? dash.plans : []
      const selected = plans.find((p) => p.code === pickedCode) ?? null
      const execCount = plans.filter((p) => p.actionable).length
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } }, [
        h(Panel, { key: 'list' }, [
          h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 } }, [
            h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, `交易计划（${plans.length} 条）`),
            h(Badge, { key: 'e', color: C.accent }, `可执行 ${execCount}`),
            h(Badge, { key: 'w', color: C.faint }, `观察 ${plans.length - execCount}`),
            h('span', { key: 'h', style: { marginLeft: 'auto', fontSize: 11, color: C.faint } }, '点击任意一行查看《单票交易计划表》'),
          ]),
          plans.length === 0 ? h(Notice, { key: 'e', title: '暂无交易计划', body: '请先到「今日选股」运行一次选股。' })
            : h('div', { key: 'tbl', style: { overflow: 'auto' } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
                h('thead', { key: 'h' }, h('tr', {}, ['代码', '名称', '交易日', '现价', '评分', '触发价', '止损价', '目标1', '目标2', '目标3', '盈亏比', '建议仓位', '可执行', '状态'].map((c, i) => h('th', { key: c, style: { textAlign: i >= 3 && i <= 11 ? 'right' : 'left', padding: '5px 6px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap' } }, c)))),
                h('tbody', { key: 'b' }, plans.map((p, i) => {
                  const tg = p.take_profit_targets ?? []
                  const active = p.code === pickedCode
                  return h('tr', { key: p.plan_id || p.code, onClick: () => onPick(p.code), ...rowProps(() => onPick(p.code)), style: { cursor: 'pointer', background: active ? C.accentSoft : (i % 2 ? 'transparent' : 'rgba(255,255,255,0.02)') } }, [
                    h('td', { key: 'c', style: td(C.accent) }, p.code), h('td', { key: 'n', style: td() }, p.name), h('td', { key: 'd', style: td(C.dim) }, p.run_date ?? '—'),
                    h('td', { key: 'p', style: td(C.text, 'right') }, fixed(p.current_price)), h('td', { key: 's', style: td(C.text, 'right') }, fixed(p.score, 1)),
                    h('td', { key: 't', style: td(C.accent, 'right') }, fixed(p.entry_trigger_price)), h('td', { key: 'l', style: td(C.warn, 'right') }, fixed(p.stop_loss_price)),
                    ...tg.slice(0, 3).map((x, j) => h('td', { key: `tg${j}`, style: td(toneOf(x.gain_pct), 'right') }, fixed(x.price))),
                    ...Array.from({ length: Math.max(0, 3 - tg.length) }, (_, j) => h('td', { key: `tgx${j}`, style: td(C.faint, 'right') }, '—')),
                    h('td', { key: 'r', style: td(C.text, 'right') }, fixed(p.risk_reward_ratio, 2)), h('td', { key: 'a', style: td(p.allocated_position_pct > 0 ? C.accent : C.faint, 'right') }, `${fixed(p.allocated_position_pct, 2)}%`),
                    h('td', { key: 'x', style: td() }, h(Badge, { color: p.actionable ? C.accent : C.faint }, p.actionable ? '是' : '否')),
                    h('td', { key: 'st', style: td(C.dim) }, planStatusLabel(p, t)),
                  ])
                })),
              ])),
        ]),
        selected ? h(Panel, { key: 'detail' }, h(PlanDetail, { plan: selected })) : h(Panel, { key: 'hint' }, h('div', { style: { fontSize: 12, color: C.faint } }, '点选上方任意计划，查看分批建仓、止损、三档止盈与资金风控红线。')),
      ])
    }
    /* ------------------------------------------------------------- positions */
    function statusWord(s, t) {
      return { observing: t('stObserving'), watching: t('stWatching'), holding: t('stHolding'), closed: t('stClosed') }[s] ?? s ?? '—'
    }

    /* ------------------------------------------ positions v4: real portfolio ledger */

    /** Field styles shared by the real-portfolio dialogs. */
    const fieldInput = { background: C.bg, color: C.text, border: `1px solid ${C.border}`, borderRadius: 5, padding: '6px 9px', fontSize: 12.5, width: '100%', boxSizing: 'border-box', outline: 'none', fontFamily: MONO }
    const fieldLabel = { fontSize: 11, color: C.dim, marginBottom: 4, display: 'block' }
    const modalBackdrop = { position: 'fixed', inset: 0, background: 'rgba(5,5,7,0.72)', zIndex: 50, display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16 }

    /** Small labelled form field. */
    function Field(props) {
      return h('div', { style: props.style || {} }, [
        h('label', { key: 'l', style: fieldLabel }, props.label),
        h('input', {
          key: 'i', type: props.type || 'text', inputMode: props.inputMode, step: props.step, min: props.min, max: props.max,
          value: props.value, onChange: props.onChange, placeholder: props.placeholder, disabled: props.disabled,
          autoFocus: props.autoFocus, style: { ...fieldInput, ...(props.disabled ? { opacity: 0.6 } : {}) },
        }),
        props.hint ? h('div', { key: 'h', style: { fontSize: 10.5, color: C.faint, marginTop: 3, lineHeight: 1.5 } }, props.hint) : null,
      ])
    }

    /** Shared dialog frame: header, scrollable body, footer. */
    function DialogFrame(props) {
      const { title, subtitle, onClose, children, footer, width } = props
      return h('div', { role: 'dialog', 'aria-modal': 'true', 'aria-label': title, onClick: onClose, style: modalBackdrop }, [
        h('div', { key: 'dlg', onClick: (e) => e.stopPropagation(), style: { width: width || 500, maxWidth: '100%', maxHeight: '88vh', overflow: 'hidden', background: C.panel, border: `1px solid ${C.borderStrong}`, borderRadius: 10, boxShadow: '0 20px 60px rgba(5,5,7,0.6)', display: 'flex', flexDirection: 'column' } }, [
          h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, padding: '11px 14px', borderBottom: `1px solid ${C.border}`, background: C.bg2 } }, [
            h('span', { key: 't', style: { fontSize: 14, fontWeight: 700 } }, title),
            subtitle ? h('span', { key: 'h', style: { fontSize: 11, color: C.faint } }, subtitle) : null,
            h('button', { key: 'x', type: 'button', onClick: onClose, 'aria-label': '关闭', style: { marginLeft: 'auto', border: 'none', background: 'transparent', color: C.dim, fontSize: 18, cursor: 'pointer', lineHeight: 1 } }, '×'),
          ]),
          h('div', { key: 'body', style: { padding: '12px 14px', display: 'flex', flexDirection: 'column', gap: 10, overflow: 'auto' } }, children),
          footer ? h('div', { key: 'ft', style: { display: 'flex', justifyContent: 'flex-end', alignItems: 'center', gap: 8, padding: '10px 14px', borderTop: `1px solid ${C.border}`, background: C.bg2 } }, footer) : null,
        ]),
      ])
    }

    /** Stock picker used by "添加真实持仓": search local snapshot, or directly fetch a 6-digit code. */
    function StockPicker(props) {
      const { onPick, picked, query, setQuery } = props
      const [results, setResults] = React.useState([])
      const [searching, setSearching] = React.useState(false)
      const [searchError, setSearchError] = React.useState(null)
      const timer = React.useRef(null)
      const seq = React.useRef(0)
      // Typing a complete 6-digit code that exists in the snapshot selects it automatically,
      // so the user does not have to click the dropdown row before pressing 确认添加.
      React.useEffect(() => {
        if (picked || searching) return
        const q = query.trim()
        if (!/^\d{6}$/.test(q) || results.length === 0) return
        const hit = results.find((r) => r.code === q)
        if (hit) onPick(hit)
      }, [query, results, searching, picked, onPick])
      React.useEffect(() => {
        window.clearTimeout(timer.current)
        const q = query.trim()
        if (q === '') { setResults([]); setSearching(false); setSearchError(null); return undefined }
        setSearching(true)
        const ticket = ++seq.current
        timer.current = window.setTimeout(() => {
          request('search', { query: q }, { timeoutMs: 15000 })
            .then((v) => { if (ticket === seq.current) { setResults(Array.isArray(v?.items) ? v.items : []); setSearchError(null) } })
            .catch((e) => { if (ticket === seq.current) { setResults([]); setSearchError(e?.message ?? String(e)) } })
            .finally(() => { if (ticket === seq.current) setSearching(false) })
        }, 250)
        return () => window.clearTimeout(timer.current)
      }, [query])
      const direct = /^\d{6}$/.test(query.trim()) && results.length === 0 && !searching
      return h('div', null, [
        h('label', { key: 'l', style: fieldLabel }, '搜索股票（代码 / 名称）'),
        h('input', { key: 'i', autoFocus: true, value: query, onChange: (e) => setQuery(e.target.value), placeholder: '如 002268、电科网安、601318', style: { ...fieldInput, fontFamily: FONT } }),
        searching ? h('div', { key: 's', style: { fontSize: 11, color: C.dim, marginTop: 4 } }, '搜索中…') : null,
        searchError ? h('div', { key: 'se', style: { fontSize: 11, color: C.warn, marginTop: 4 } }, `本地搜索失败：${searchError}`) : null,
        !picked && !searching && results.length > 0 && /^\d{6}$/.test(query.trim()) && results.some((r) => r.code === query.trim())
          ? h('div', { key: 'auto', style: { fontSize: 11, color: C.accent, marginTop: 4 } }, `已自动匹配 ${query.trim()} ${results.find((r) => r.code === query.trim()).name}，可直接点「确认添加」`) : null,
        results.length > 0 && !picked ? h('div', { key: 'res', style: { marginTop: 4, border: `1px solid ${C.border}`, borderRadius: 6, maxHeight: 200, overflow: 'auto', background: C.bg2 } }, results.map((r) => h('button', {
          key: r.code, type: 'button', onClick: () => onPick(r),
          style: { display: 'flex', alignItems: 'center', gap: 8, width: '100%', border: 'none', background: 'transparent', color: C.text, padding: '6px 9px', cursor: 'pointer', fontSize: 12, textAlign: 'left', borderBottom: `1px solid ${C.border}` },
        }, [
          h('span', { key: 'c', style: { fontFamily: MONO, color: C.accent, width: 58 } }, r.code), h('span', { key: 'n', style: { flex: 1 } }, r.name),
          h('span', { key: 'p', style: { fontFamily: MONO, color: C.text } }, fixed(r.price)), h('span', { key: 'ch', style: { fontFamily: MONO, color: toneOf(r.change_pct), width: 58, textAlign: 'right' } }, pct(r.change_pct)),
        ]))) : null,
        direct && !picked ? h('button', { key: 'direct', type: 'button', onClick: () => onPick({ code: query.trim(), name: '', price: 0 }), style: { marginTop: 6, width: '100%', textAlign: 'left', border: `1px dashed ${C.accentDim}`, background: C.accentSoft, color: C.accent, borderRadius: 6, padding: '6px 9px', cursor: 'pointer', fontSize: 12 } }, `本地快照没有命中，直接添加代码 ${query.trim()}（将实时拉取名称与现价）`) : null,
        picked ? h('div', { key: 'picked', style: { marginTop: 6, display: 'flex', alignItems: 'center', gap: 8, padding: '6px 9px', background: C.accentSoft, border: `1px solid ${C.accentDim}`, borderRadius: 6, fontSize: 12 } }, [
          h('span', { key: 'c', style: { fontFamily: MONO, color: C.accent, fontWeight: 700 } }, picked.code), h('span', { key: 'n', style: { fontWeight: 600 } }, picked.name || '（名称由实时行情补全）'),
          h('button', { key: 're', type: 'button', onClick: () => { onPick(null); setQuery(''); setResults([]) }, style: { marginLeft: 'auto', border: 'none', background: 'transparent', color: C.dim, cursor: 'pointer', fontSize: 11 } }, '重选'),
        ]) : null,
      ])
    }

    /**
     * Add / edit one real position.
     * mode="add": optional preset from the tracking pool; mode="edit": edit shares/cost/stop/take/note only.
     */
    function RealPositionDialog(props) {
      const { mode, initial, t, onCancel, onSaved } = props
      const editing = mode === 'edit'
      const init = initial || {}
      const [picked, setPicked] = React.useState(editing || init.code ? { code: init.code, name: init.name || '', price: init.price || init.cost_price || 0 } : null)
      const [query, setQuery] = React.useState('')
      const [form, setForm] = React.useState({
        shares: init.shares !== undefined && init.shares !== null && init.shares !== '' ? String(init.shares) : '100',
        cost_price: init.cost_price !== undefined && init.cost_price !== null && init.cost_price !== '' ? String(init.cost_price) : '',
        stop_loss: init.stop_loss !== undefined && init.stop_loss !== null ? String(init.stop_loss) : '',
        take_profit: init.take_profit !== undefined && init.take_profit !== null ? String(init.take_profit) : '',
        note: init.note || '',
      })
      const [quote, setQuote] = React.useState(null)
      const [quoteBusy, setQuoteBusy] = React.useState(false)
      const [submitting, setSubmitting] = React.useState(false)
      const [error, setError] = React.useState(null)
      const [cashHint, setCashHint] = React.useState(null)
      const [fetchedName, setFetchedName] = React.useState(init.name || '')

      // Fetch live quote + indicators for the picked code so the user can fill cost by hand.
      const loadQuote = React.useCallback((code) => {
        setQuoteBusy(true); setQuote(null); setCashHint(null)
        request('quote', { code }, { timeoutMs: 20000 })
          .then((q) => {
            setQuote(q)
            if (q?.ok && q.name) setFetchedName((prev) => prev || q.name)
            if (q?.ok && q.price) {
              // Only fill cost if it is still empty and no preset cost was given.
              setForm((f) => (f.cost_price === '' ? { ...f, cost_price: String(q.price) } : f))
            }
          })
          .catch((e) => setQuote({ ok: false, quote_error: e?.message ?? String(e) }))
          .finally(() => setQuoteBusy(false))
      }, [])
      React.useEffect(() => { if (picked?.code) loadQuote(picked.code) }, [picked?.code, loadQuote])
      // Preset note from the tracking pool (e.g. 从追踪池加入：002380 科远智慧)
      React.useEffect(() => { if (init.note && !form.note) setForm((f) => ({ ...f, note: init.note })); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [init.note])

      const setField = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }))
      const name = picked?.name && picked.name !== picked.code ? picked.name : (fetchedName || picked?.code || '')
      const sharesNum = Number(form.shares); const costNum = Number(form.cost_price)
      const estimate = Number.isFinite(sharesNum) && Number.isFinite(costNum) && sharesNum > 0 && costNum > 0 ? sharesNum * costNum : null

      const submit = async () => {
        // If the user typed a complete 6-digit code but did not click a dropdown row, use it directly
        // (the backend/refresh will fill the name and live price).
        const typedCode = query.trim()
        const eff = picked || (/^\d{6}$/.test(typedCode) && !editing ? { code: typedCode, name: '', price: 0 } : null)
        if (!eff || !/^\d{6}$/.test(eff.code)) { setError('请先搜索并选择一只股票（6 位代码）'); return }
        if (form.shares.trim() === '' || !Number.isInteger(sharesNum) || sharesNum <= 0) { setError('股数必须是正整数'); return }
        if (form.cost_price.trim() === '' || !Number.isFinite(costNum) || !(costNum > 0)) { setError('成本价必须大于 0'); return }
        for (const [k, label] of [['stop_loss', '止损价'], ['take_profit', '止盈价']]) {
          if (String(form[k]).trim() !== '' && !(Number(form[k]) > 0)) { setError(`${label}必须大于 0，或留空`); return }
        }
        setSubmitting(true); setError(null)
        try {
          let value
          if (editing) {
            value = await request('real/update', { id: init.id, code: eff.code, shares: sharesNum, cost_price: costNum, stop_loss: String(form.stop_loss).trim() === '' ? null : Number(form.stop_loss), take_profit: String(form.take_profit).trim() === '' ? null : Number(form.take_profit), note: form.note }, { timeoutMs: 20000 })
          } else {
            value = await request('real/add', { code: eff.code, name: name && name !== eff.code ? name : (eff.name || ''), shares: sharesNum, cost_price: costNum, stop_loss: String(form.stop_loss).trim() === '' ? undefined : Number(form.stop_loss), take_profit: String(form.take_profit).trim() === '' ? undefined : Number(form.take_profit), note: form.note, source: init.source || 'manual', plan_id: init.plan_id }, { timeoutMs: 20000 })
            // Newly added: try to pull live price right away (non-fatal).
            try { const r = await request('real/refresh', {}, { timeoutMs: 45000 }); if (r?.portfolio) value = { ...value, portfolio: r.portfolio, refresh: r } } catch { /* keep cost as price */ }
          }
          onSaved(value)
        } catch (e) {
          setError(e?.message ?? String(e))
        } finally {
          setSubmitting(false)
        }
      }

      return h(DialogFrame, {
        title: editing ? `编辑真实持仓 · ${init.name || init.code}` : '添加真实持仓', subtitle: editing ? '修正股数 / 成本 / 止损止盈，不改动现金' : '记入真实台账（不扣减现金，不做模拟成交）', onClose: onCancel,
        footer: [h(Btn, { key: 'cancel', onClick: onCancel }, '取消'), h(Btn, { key: 'ok', variant: 'primary', disabled: submitting || !(picked || (!editing && /^\d{6}$/.test(query.trim()))), onClick: submit, title: '确认添加/保存' }, submitting ? '保存中…' : (editing ? '保存修改' : '确认添加'))],
      }, [
        editing ? null : h(StockPicker, { key: 'picker', picked, query, setQuery, onPick: (item) => {
          setPicked(item); setError(null); setFetchedName(item?.name || '')
        } }),
        picked ? h('div', { key: 'quote', style: { padding: '7px 10px', background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 6, fontSize: 12, lineHeight: 1.7 } }, quoteBusy ? '正在拉取实时行情与均线指标…' : quote?.ok ? [
          h('div', { key: 'row', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } }, [
            h('span', { key: 'c', style: { fontFamily: MONO, color: C.accent, fontWeight: 700 } }, picked.code),
            h('span', { key: 'n', style: { fontWeight: 600, color: C.text } }, quote.name || name),
            h('span', { key: 'p', style: { fontFamily: MONO, color: C.text } }, `现价 ${fixed(quote.price)} `), h('span', { key: 'ch', style: { fontFamily: MONO, color: toneOf(quote.change_pct) } }, pct(quote.change_pct)),
            h('span', { key: 'src', style: { marginLeft: 'auto', fontSize: 11, color: C.faint } }, `行情来源 ${quote.source || '—'}`),
          ]),
          quote.indicators ? h('div', { key: 'ind', style: { marginTop: 4, fontSize: 11, color: C.dim, fontFamily: MONO } }, `MA5 ${fixed(quote.indicators.ma5)} · MA10 ${fixed(quote.indicators.ma10)} · MA20 ${fixed(quote.indicators.ma20)} · ATR ${fixed(quote.indicators.atr)} (${fixed(quote.indicators.atr_pct)}%) · 20日高/低 ${fixed(quote.indicators.high_20)}/${fixed(quote.indicators.low_20)} · 日K ${quote.indicators.kline_date || '—'}`) : null,
          !editing ? h('div', { key: 'fill', style: { marginTop: 5, display: 'flex', gap: 6, flexWrap: 'wrap' } }, [
            h('button', { key: 'f1', type: 'button', onClick: () => setForm((f) => ({ ...f, cost_price: String(quote.price), stop_loss: (quote.price * 0.93).toFixed(2), take_profit: (quote.price * 1.08).toFixed(2) })), style: { border: `1px solid ${C.accentDim}`, background: C.accentSoft, color: C.accent, borderRadius: 4, fontSize: 11, padding: '2px 7px', cursor: 'pointer' } }, '按现价填入成本 · 止损-7% · 止盈+8%'),
            quote.indicators?.ma20 ? h('button', { key: 'f2', type: 'button', onClick: () => setForm((f) => ({ ...f, cost_price: String(fixed(quote.indicators.ma20, 3)) })), style: { border: `1px solid ${C.border}`, background: C.bg2, color: C.dim, borderRadius: 4, fontSize: 11, padding: '2px 7px', cursor: 'pointer' } }, `用 MA20 ${fixed(quote.indicators.ma20)} 作成本`) : null,
          ]) : null,
        ] : quote ? h('span', { key: 'fail', style: { color: C.warn } }, `实时行情暂不可用（${quote?.quote_error || '未知原因'}）；可直接手填成本价，稍后再点「刷新行情」`) : '—') : null,
        h('div', { key: 'grid', style: { display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 } }, [
          h(Field, { key: 'shares', label: '股数（正整数）', type: 'text', inputMode: 'numeric', value: form.shares, onChange: setField('shares'), hint: '可填任意正整数，例如 100、200、500' }),
          h(Field, { key: 'cost', label: '成本价（元 / 股）', type: 'text', inputMode: 'decimal', value: form.cost_price, onChange: setField('cost_price'), hint: editing ? '修改成本只影响本行盈亏计算' : '留空会按实时现价预填' }),
          h(Field, { key: 'sl', label: '止损价（元，可选）', type: 'text', inputMode: 'decimal', value: form.stop_loss, onChange: setField('stop_loss'), hint: '留空 = 不设止损提醒，建议按纪律填写' }),
          h(Field, { key: 'tp', label: '止盈价（元，可选）', type: 'text', inputMode: 'decimal', value: form.take_profit, onChange: setField('take_profit'), hint: '留空 = 不设止盈提醒' }),
        ]),
        h(Field, { key: 'note', label: '备注（可选）', value: form.note, onChange: setField('note'), placeholder: '例如：从追踪池加入 / 实盘补录 / 波段仓' }),
        estimate !== null ? h('div', { key: 'est', style: { fontSize: 11.5, color: C.dim, display: 'flex', gap: 14, flexWrap: 'wrap' } }, [
          h('span', { key: 'a' }, `持仓成本 ${money(estimate)} 元`),
          quote?.ok && quote.price ? h('span', { key: 'b' }, `按现价 ${fixed(quote.price)} 计市值 ${money(quote.price * sharesNum)} 元`) : null,
        ]) : null,
        error ? h('div', { key: 'err', style: { fontSize: 12, color: C.up, background: 'rgba(239,95,107,0.08)', border: '1px solid rgba(239,95,107,0.3)', borderRadius: 6, padding: '6px 9px', whiteSpace: 'pre-wrap' } }, error) : null,
        h('div', { key: 'hint', style: { fontSize: 11, color: C.faint, lineHeight: 1.65 } }, editing ? '只修改本行记录的股数、成本、止损/止盈或备注；不会影响现金，也不会产生模拟成交。' : '同一代码已有真实持仓时自动合并加仓（按加权平均成本、累加股数）；这里只记录你的真实仓位，不会扣减现金或产生模拟成交。添加后会立刻尝试刷新实时现价。'),
      ])
    }

    /** Dialog: set available cash of the real account. */
    function CashDialog(props) {
      const { current, onCancel, onSaved } = props
      const [value, setValue] = React.useState(String(current ?? ''))
      const [submitting, setSubmitting] = React.useState(false)
      const [error, setError] = React.useState(null)
      const submit = async () => {
        const n = Number(value)
        if (value.trim() === '' || !Number.isFinite(n) || n < 0) { setError('请输入不小于 0 的现金金额'); return }
        setSubmitting(true); setError(null)
        try {
          const r = await request('real/cash', { cash: n }, { timeoutMs: 15000 })
          onSaved(r)
        } catch (e) { setError(e?.message ?? String(e)) } finally { setSubmitting(false) }
      }
      return h(DialogFrame, {
        title: '设置可用现金', subtitle: '手动维护真实账户的现金余额', onClose: onCancel, width: 420,
        footer: [h(Btn, { key: 'cancel', onClick: onCancel }, '取消'), h(Btn, { key: 'ok', variant: 'primary', disabled: submitting, onClick: submit }, submitting ? '保存中…' : '保存现金')],
      }, [
        h(Field, { key: 'cash', label: '可用现金（元）', type: 'text', inputMode: 'decimal', autoFocus: true, value, onChange: (e) => setValue(e.target.value), hint: '只保存你填写的现金余额，不会根据持仓自动扣款或回款。' }),
        error ? h('div', { key: 'err', style: { fontSize: 12, color: C.up, background: 'rgba(239,95,107,0.08)', border: '1px solid rgba(239,95,107,0.3)', borderRadius: 6, padding: '6px 9px' } }, error) : null,
      ])
    }

    /** Dialog: pick one stock from the tracking pool (模拟持仓追踪池 / 交易计划) to add to the real portfolio. */
    function PoolPickDialog(props) {
      const { items, existingCodes, onCancel, onPick } = props
      const [filter, setFilter] = React.useState('')
      const f = filter.trim().toLowerCase()
      const list = items.filter((x) => !f || String(x.code).includes(f) || String(x.name || '').toLowerCase().includes(f))
      const inputStyle = { ...fieldInput, fontFamily: FONT }
      return h(DialogFrame, { title: '从追踪池加入真实持仓', subtitle: `共 ${items.length} 只 · 已在真实持仓中的会标记`, onClose: onCancel, width: 620 }, [
        h('input', { key: 'f', autoFocus: true, value: filter, onChange: (e) => setFilter(e.target.value), placeholder: '按代码 / 名称过滤…', style: inputStyle }),
        items.length === 0 ? h('div', { key: 'e', style: { fontSize: 12, color: C.dim, padding: '8px 0' } }, '追踪池为空。可先运行「今日选股」或「盘后追踪」生成追踪标的。')
          : list.length === 0 ? h('div', { key: 'nf', style: { fontSize: 12, color: C.dim, padding: '8px 0' } }, '没有匹配的标的。')
            : h('div', { key: 'list', style: { border: `1px solid ${C.border}`, borderRadius: 6, overflow: 'auto', maxHeight: '48vh', background: C.bg2 } }, list.map((x) => {
              const held = existingCodes.has(x.code)
              return h('button', { key: `${x.kind}:${x.code}`, type: 'button', onClick: () => onPick(x), style: { display: 'grid', gridTemplateColumns: '64px 96px 1fr 90px 100px', alignItems: 'center', gap: 8, width: '100%', border: 'none', borderBottom: `1px solid ${C.border}`, background: 'transparent', color: C.text, padding: '7px 10px', cursor: 'pointer', fontSize: 12, textAlign: 'left' } }, [
                h('span', { key: 'c', style: { fontFamily: MONO, color: C.accent, fontWeight: 600 } }, x.code),
                h('span', { key: 'n', style: { fontWeight: 600 } }, x.name),
                h('span', { key: 's', style: { fontSize: 11, color: C.dim } }, x.label),
                h('span', { key: 'p', style: { fontFamily: MONO, color: C.text, textAlign: 'right' } }, x.price ? fixed(x.price) : '—'),
                h('span', { key: 'h', style: { fontSize: 11, color: held ? C.warn : C.faint, textAlign: 'right' } }, held ? '已持有·可加仓' : '点击加入 →'),
              ])
            })),
      ])
    }

    /** Rule-based advice card: verdict, key levels, T plan, stop plan, evidence. */
    function AdviceCard(props) {
      const { advice, loading, error, onRetry, title } = props
      if (loading) return h(Panel, { style: { padding: 14 } }, [h('div', { key: 't', style: { fontSize: 12, color: C.dim, marginBottom: 8 } }, '正在生成操作建议…'), h(Skeleton, { key: 's', rows: 5 })])
      if (error) return h(Notice, { error: true, title: '建议生成失败', body: error, onRetry })
      if (!advice) return null
      const v = advice.verdict ?? {}
      const lv = advice.levels ?? {}
      const ind = advice.indicators ?? {}
      const tone = v.tone === 'brand' ? C.accent : v.tone === 'loss' ? C.up : v.tone === 'warn' ? C.warn : C.dim
      const tile = (k, val, color) => h('div', { key: k, style: { background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 6, padding: '7px 9px' } }, [h('div', { key: 'k', style: { fontSize: 11, color: C.faint } }, k), h('div', { key: 'v', style: { fontSize: 13.5, fontWeight: 700, fontFamily: MONO, color: color ?? C.text, marginTop: 2, whiteSpace: 'nowrap' } }, val)])
      return h(Panel, { style: { padding: '12px 14px', display: 'flex', flexDirection: 'column', gap: 10 } }, [
        h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } }, [
          h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, title ?? `操作建议 · ${advice.name ?? ''} ${advice.code}`),
          h(Badge, { key: 'a', color: tone, style: { fontSize: 12.5, padding: '2px 10px', fontWeight: 700 } }, v.action_label ?? '—'),
          h('span', { key: 'c', style: { fontSize: 11, color: C.dim } }, `置信度 ${fixed((num(v.confidence) ?? 0) * 100, 0)}%`),
          h('span', { key: 'p', style: { marginLeft: 'auto', fontSize: 12, fontFamily: MONO } }, `现价 ${fixed(advice.price)} `, h('span', { style: { color: toneOf(advice.change_pct) } }, pct(advice.change_pct))),
          h('span', { key: 'src', style: { fontSize: 11, color: C.faint } }, `行情 ${advice.quote_source ?? '—'} · 日K ${advice.kline_date ?? '—'}`),
        ]),
        h('div', { key: 'one', style: { fontSize: 13.5, color: C.text, lineHeight: 1.6, padding: '8px 10px', background: C.bg2, borderRadius: 6, borderLeft: `3px solid ${tone}` } }, v.one_liner ?? ''),
        h('div', { key: 'tiles', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(108px, 1fr))', gap: 8 } }, [
          tile('建仓/试仓参考', fixed(lv.trial), C.accent), tile('加仓档 1', fixed(lv.add1), C.accent), tile('加仓档 2', lv.add2 !== null && lv.add2 !== undefined ? fixed(lv.add2) : '—', C.accent),
          tile('减仓压力位', fixed(lv.reduce), C.up), tile('清仓/止损价', fixed(advice.effective_stop), C.warn), tile('止损依据', advice.stop_rule ?? '—', C.dim),
          tile('持仓成本', advice.holding ? fixed(advice.cost) : '未持仓', C.text), tile('浮动盈亏', advice.holding ? `${(num(advice.pnl_pct) ?? 0) >= 0 ? '+' : ''}${fixed(advice.pnl_pct)}%` : '—', toneOf(advice.pnl_pct)),
          tile('持股数', advice.holding ? `${advice.shares ?? 0} 股` : '—', C.text), tile('近5日振幅', `${fixed(ind.swing_pct)}%`, C.text),
        ]),
        h('div', { key: 'tv', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))', gap: 10 } }, [
          h('div', { key: 't', style: { background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 8, padding: '9px 11px' } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent, marginBottom: 5 } }, '做 T 参考'),
            advice.t_ok && advice.t_plan ? h('div', { key: 'ok', style: { display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 } }, [
              h('div', { key: 'p', style: { display: 'flex', gap: 12, fontFamily: MONO } }, [h('span', { key: 'a', style: { color: C.up } }, `高抛 ${fixed(advice.t_plan.sell_price)}`), h('span', { key: 'b', style: { color: C.down } }, `回补 ${fixed(advice.t_plan.buy_price)}`), h('span', { key: 'c', style: { color: C.dim } }, `振幅 ${fixed(advice.t_plan.swing_pct)}%`)]),
              h('div', { key: 's', style: { color: C.text, lineHeight: 1.6 } }, advice.t_plan.size_hint),
              h('div', { key: 'w', style: { color: C.warn, fontSize: 11.5, lineHeight: 1.6 } }, advice.t_plan.warning),
            ]) : h('div', { key: 'no', style: { fontSize: 12, color: C.dim, lineHeight: 1.6 } }, advice.t_reason || '当前不满足做 T 条件'),
          ]),
          h('div', { key: 'stop', style: { background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 8, padding: '9px 11px' } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.warn, marginBottom: 5 } }, '风控纪律'),
            h('div', { key: 'a', style: { fontSize: 12, color: C.text, lineHeight: 1.7 } }, `① 止损 ${fixed(advice.effective_stop)}（${advice.stop_rule}），距现价 ${fixed(advice.stop_dist_pct)}%；跌破按纪律离场。`),
            h('div', { key: 'b', style: { fontSize: 12, color: C.text, lineHeight: 1.7 } }, `② 均线：MA5 ${fixed(ind.ma5)} / MA10 ${fixed(ind.ma10)} / MA20 ${fixed(ind.ma20)} / MA60 ${fixed(ind.ma60)}；现价${ind.above_ma20 ? '在 MA20 上方' : '低于 MA20'}，均线${ind.ma_aligned ? '多头排列' : '未多头排列'}。`),
            h('div', { key: 'c', style: { fontSize: 12, color: C.text, lineHeight: 1.7 } }, `③ ATR ${fixed(ind.atr)}（${fixed(ind.atr_pct)}%）· 20日高/低 ${fixed(ind.high_20)}/${fixed(ind.low_20)} · 20日涨幅 ${pct(ind.ret20)} · 量比 ${fixed(ind.volume_ratio)}`),
            advice.kline_warning ? h('div', { key: 'w', style: { fontSize: 11.5, color: C.warn, marginTop: 3 } }, `⚠ ${advice.kline_warning}`) : null,
          ]),
        ]),
        h('div', { key: 'ev', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 10 } }, [
          h('div', { key: 'r', style: { display: 'flex', flexDirection: 'column', gap: 4 } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent } }, '依据'),
            ...(v.reasons ?? []).map((x, i) => h('div', { key: i, style: { fontSize: 12, color: C.text, lineHeight: 1.65, paddingLeft: 8, borderLeft: `2px solid ${C.accentDim}` } }, x)),
          ]),
          h('div', { key: 'k', style: { display: 'flex', flexDirection: 'column', gap: 4 } }, [
            h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.warn } }, '风险提示'),
            ...(v.risks ?? []).map((x, i) => h('div', { key: i, style: { fontSize: 12, color: C.dim, lineHeight: 1.65, paddingLeft: 8, borderLeft: '2px solid rgba(245,165,36,0.45)' } }, x)),
          ]),
        ]),
        h('div', { key: 'note', style: { fontSize: 11, color: C.faint, lineHeight: 1.6 } }, `规则化建议（${advice.generated_at ?? ''}），基于实时行情与日K指标自动生成；仅供研究与模拟参考，不构成投资建议，不自动下单。`),
      ])
    }


    /** Smart stop-loss / take-profit recommendation panel for real holdings. */
    function SmartLevelsPanel(props) {
      const { levels, onRetry, onAdopt, adopting, onClose, positions } = props
      if (!levels || levels.status === 'idle') return null
      const byCode = {}
      for (const p of positions ?? []) byCode[p.code] = p
      if (levels.status === 'loading') return h(Panel, { key: 'levels' }, [
        h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, '智能止损止盈建议 · 正在分析实时行情与日K指标…'),
        h(Skeleton, { key: 's', rows: 5 }),
      ])
      if (levels.status === 'error') return h(Panel, { key: 'levels' }, [
        h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, '智能止损止盈建议'),
        h(Notice, { key: 'e', error: true, title: '智能分析失败', body: levels.error ?? '未知错误', onRetry }),
      ])
      const items = Array.isArray(levels.data?.items) ? levels.data.items : []
      const tile = (k, label, val, color, sub, anchor) => h('div', { key: k, style: { background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 6, padding: '8px 10px', minWidth: 0 } }, [
        h('div', { key: 'l', style: { fontSize: 11, color: C.dim, display: 'flex', alignItems: 'center', gap: 6 } }, [h('span', { key: 't' }, label), sub ? h('span', { key: 's', style: { fontSize: 10.5, color: C.faint, fontFamily: MONO } }, sub) : null]),
        h('div', { key: 'v', style: { fontSize: 19, fontWeight: 700, fontFamily: MONO, color: color ?? C.text, marginTop: 2, whiteSpace: 'nowrap' } }, val),
        anchor ? h('div', { key: 'a', style: { fontSize: 10.5, color: C.faint, marginTop: 3, lineHeight: 1.5 } }, anchor) : null,
      ])
      return h(Panel, { key: 'levels' }, [
        h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8, flexWrap: 'wrap' } }, [
          h('span', { key: 't', style: { fontSize: 13, fontWeight: 700, color: C.accent } }, '✦ 智能止损止盈建议'),
          h(Badge, { key: 'b', color: C.accent }, `真实持仓 ${items.length} 只`),
          h('span', { key: 'h', style: { fontSize: 11, color: C.faint } }, `规则引擎：趋势阶段 + 浮盈档位 + 均线/成本移动止损 + 前高/ATR 压力位 + 分批减仓 · 生成于 ${String(levels.data?.generated_at ?? '').replace('T', ' ').slice(0, 19)}`),
          h('button', { key: 'x', type: 'button', onClick: onClose, style: { marginLeft: 'auto', border: `1px solid ${C.border}`, background: C.bg2, color: C.dim, borderRadius: 4, fontSize: 11, padding: '2px 8px', cursor: 'pointer' } }, '收起'),
        ]),
        h('div', { key: 'list', style: { display: 'flex', flexDirection: 'column', gap: 10 } }, items.map((it) => {
          if (!it || it.ok === false) return h('div', { key: it?.code ?? Math.random(), style: { fontSize: 12, color: C.warn, padding: '6px 9px', background: 'rgba(245,165,36,0.07)', border: '1px solid rgba(245,165,36,0.25)', borderRadius: 6 } }, `${it?.name ?? ''} ${it?.code ?? ''}：${it?.error ?? '无法分析'}`)
          const saved = byCode[it.code] ?? {}
          const tg = Array.isArray(it.take_profit_targets) ? it.take_profit_targets : []
          const tp1 = tg[0]?.price
          const stageColor = it.stage === 'accelerating' ? C.warn : it.stage === 'weak' ? C.up : it.stage === 'uptrend' ? C.accent : C.dim
          const stageLabel = { accelerating: '加速高波动', uptrend: '上升趋势', ranging: '高位震荡', neutral: '均线纠缠', weak: '趋势走弱', unknown: '数据不足' }[it.stage] ?? it.stage
          const stopAdopted = saved.stop_loss !== null && saved.stop_loss !== undefined && Math.abs(num(saved.stop_loss) - num(it.stop_loss)) < 0.005
          const tpAdopted = saved.take_profit !== null && saved.take_profit !== undefined && Math.abs(num(saved.take_profit) - num(tp1)) < 0.005
          const bothAdopted = stopAdopted && tpAdopted
          const busy = adopting === it.code
          return h('div', { key: it.code, style: { border: `1px solid ${C.border}`, borderRadius: 8, padding: '10px 12px', background: C.panel, display: 'flex', flexDirection: 'column', gap: 8 } }, [
            h('div', { key: 'top', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } }, [
              h('span', { key: 'n', style: { fontFamily: MONO, color: C.accent, fontWeight: 700, fontSize: 13 } }, it.code), h('span', { key: 'nm', style: { fontWeight: 700, fontSize: 13 } }, it.name),
              h(Badge, { key: 'st', color: stageColor }, stageLabel),
              h('span', { key: 'act', style: { fontSize: 12, color: C.text, fontWeight: 600 } }, it.action),
              h('span', { key: 'px', style: { marginLeft: 'auto', fontFamily: MONO, fontSize: 12, color: C.dim } }, `现价 `, h('span', { style: { color: C.text, fontWeight: 700 } }, fixed(it.price)), it.change_pct !== null && it.change_pct !== undefined ? h('span', { style: { color: toneOf(it.change_pct), marginLeft: 4 } }, pct(it.change_pct)) : null, ` · 成本 ${fixed(it.cost_price, 3)} · ${it.shares} 股 · 浮盈 `, h('span', { style: { color: toneOf(it.pnl_pct), fontWeight: 700 } }, `${pct(it.pnl_pct)}（${it.pnl_amt >= 0 ? '+' : ''}${money(it.pnl_amt)} 元）`)),
            ]),
            h('div', { key: 'stage', style: { fontSize: 11.5, color: C.dim, lineHeight: 1.6 } }, it.stage_text),
            h('div', { key: 'tiles', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 8 } }, [
              tile('stop', '建议止损价', fixed(it.stop_loss), C.warn, `距现价 ${fixed(it.stop_gap_pct)}%`, it.stop_anchor),
              ...tg.map((x, i) => tile(`tp${i}`, `${x.label} · ${x.reduce_label}`, fixed(x.price), i === 0 ? C.up : C.text, `距现价 +${fixed(x.gain_pct)}% · 较成本 +${fixed(x.gain_from_cost_pct)}%`, x.anchor)),
              tile('rr', '盈亏比（至第一 / 第二目标）', `${fixed(it.risk_reward_ratio)} / ${fixed(it.risk_reward_to_tp2)}`, C.text, '风险 = 现价 − 建议止损', null),
              tile('lock', '止损触发时锁定利润', `${it.locked_profit_at_stop >= 0 ? '+' : ''}${money(it.locked_profit_at_stop)} 元`, toneOf(it.locked_profit_at_stop), `最大回撤（现价→止损）${money(it.max_loss_amount)} 元`, `较成本 ${fixed(it.stop_gap_from_cost_pct)}%`),
            ]),
            h('div', { key: 'why', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 10 } }, [
              h('div', { key: 'r', style: { display: 'flex', flexDirection: 'column', gap: 3 } }, [
                h('div', { key: 't', style: { fontSize: 11.5, fontWeight: 700, color: C.accent } }, '依据'),
                ...(it.reasons ?? []).map((x, i) => h('div', { key: i, style: { fontSize: 11.5, color: C.text, lineHeight: 1.6, paddingLeft: 8, borderLeft: `2px solid ${C.accentDim}` } }, x)),
              ]),
              h('div', { key: 'k', style: { display: 'flex', flexDirection: 'column', gap: 3 } }, [
                h('div', { key: 't', style: { fontSize: 11.5, fontWeight: 700, color: C.warn } }, '风险提示'),
                ...(it.risks ?? []).map((x, i) => h('div', { key: i, style: { fontSize: 11.5, color: C.dim, lineHeight: 1.6, paddingLeft: 8, borderLeft: '2px solid rgba(245,165,36,0.45)' } }, x)),
              ]),
            ]),
            it.kline_warning ? h('div', { key: 'kw', style: { fontSize: 11.5, color: C.warn } }, `⚠ ${it.kline_warning}`) : null,
            h('div', { key: 'ft', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', borderTop: `1px solid ${C.border}`, paddingTop: 8 } }, [
              h('span', { key: 'cur', style: { fontSize: 11, color: C.faint } }, `台账当前：止损 ${saved.stop_loss ? fixed(saved.stop_loss) : '未设'} · 止盈 ${saved.take_profit ? fixed(saved.take_profit) : '未设'}`),
              bothAdopted ? h(Badge, { key: 'ok', color: C.accent }, '✓ 已采纳到台账') : null,
              h('div', { key: 'sp', style: { flex: 1 } }),
              h(Btn, { key: 's', disabled: busy || stopAdopted, onClick: () => onAdopt(it, 'stop'), title: '只把建议止损价写入台账' }, stopAdopted ? '止损已采纳' : '仅采纳止损'),
              h(Btn, { key: 't', disabled: busy || tpAdopted, onClick: () => onAdopt(it, 'take'), title: '只把第一目标价写入台账止盈价' }, tpAdopted ? '止盈已采纳' : '仅采纳第一目标'),
              h(Btn, { key: 'b', variant: 'primary', disabled: busy, onClick: () => onAdopt(it, 'both'), title: '把建议止损价与第一目标价写入台账（不自动下单）' }, busy ? '写入中…' : bothAdopted ? '重新写入台账' : `采纳建议：止损 ${fixed(it.stop_loss)} + 止盈 ${fixed(tp1)}`),
            ]),
          ])
        })),
        h('div', { key: 'note', style: { fontSize: 11, color: C.faint, lineHeight: 1.65, marginTop: 8 } }, '口径：止损取「趋势阶段 + 浮盈档位」的结构位（浮盈≥25% 跟随 MA5/MA10 移动止盈，≥10% 用 max(成本, MA10)，≥5% 上移到成本线，不足 5% 用平台下沿/2×ATR/成本×0.93 中较紧者），并约束在现价下方 3%–12%；三档止盈锚定 5/10/20 日高点与 ATR 倍数（1.5×/2.5×/4–5×），按 30%/40%/30% 分批减仓。以上为规则化研究参考，不构成投资建议，不自动下单；「采纳」仅写入本机真实持仓台账的止损价/止盈价字段。'),
      ])
    }

    /** Real portfolio view: real holdings + cash + tracking pool + real-position advice. */
    function PositionsView(props) {
      const { t, dash, onRunTrack, busy, onNav, onReload } = props
      const acct = dash?.account ?? {}
      const positions = Array.isArray(dash?.positions) ? dash.positions : []
      const real = dash?.real_portfolio ?? null
      const myPositions = Array.isArray(real?.positions) ? real.positions : (Array.isArray(dash?.my_positions) ? dash.my_positions : [])
      const events = Array.isArray(dash?.events) ? dash.events : []
      const [showAdd, setShowAdd] = React.useState(false)
      const [addPreset, setAddPreset] = React.useState(null)
      const [editing, setEditing] = React.useState(null)
      const [showCash, setShowCash] = React.useState(false)
      const [showPool, setShowPool] = React.useState(false)
      const [notice, setNotice] = React.useState(null)
      const [refreshing, setRefreshing] = React.useState(false)
      const [auto, setAuto] = React.useState(true)
      const [lastSync, setLastSync] = React.useState(null)
      const [confirmDelete, setConfirmDelete] = React.useState(null)
      const [levels, setLevels] = React.useState({ status: 'idle', data: null, error: null })
      const [adopting, setAdopting] = React.useState(null)
      const [selected, setSelected] = React.useState(null) // {key, code, kind, name, cost?, shares?, stop?}
      const [advice, setAdvice] = React.useState({ status: 'idle', data: null, error: null })
      const advSeq = React.useRef(0)
      // Latest values for the auto-refresh loop; updating a ref never re-arms the timer.
      const live = React.useRef({})
      live.current = { myPositions, onReload, levels, selected, advice, auto }
      const mounted = React.useRef(true)
      const inFlight = React.useRef(false)
      React.useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
      const say = (tone, text) => setNotice({ tone, text })

      // When the dashboard reloads, refresh the selected row's advice with the new cost/shares.
      // Reset a selection that points to a deleted real position.
      React.useEffect(() => {
        if (selected?.kind === 'ledger' && !myPositions.some((p) => p.code === selected.code)) { setSelected(null); setAdvice({ status: 'idle', data: null, error: null }) }
        // eslint-disable-next-line react-hooks/exhaustive-deps
      }, [dash?.real_portfolio?.updated_at])

      const runAdvice = React.useCallback((sel) => {
        const ticket = ++advSeq.current
        setSelected(sel)
        setAdvice({ status: 'loading', data: null, error: null })
        request('advice', { code: sel.code, plan_id: sel.plan_id, kind: sel.kind, cost: sel.cost, shares: sel.shares, stop: sel.stop }, { timeoutMs: 60000 })
          .then((v) => { if (ticket === advSeq.current) setAdvice({ status: 'ready', data: v, error: null }) })
          .catch((e) => { if (ticket === advSeq.current) setAdvice({ status: 'error', data: null, error: e?.message ?? String(e) }) })
      }, [])
      const pick = (sel) => { if (selected && selected.key === sel.key) { setSelected(null); setAdvice({ status: 'idle', data: null, error: null }) } else runAdvice(sel) }
      const realSel = (p) => ({ key: `ledger:${p.code}`, code: p.code, plan_id: p.id, kind: 'ledger', name: p.name, cost: p.cost_price, shares: p.shares, stop: p.stop_loss })

      const runSmartLevels = async () => {
        setLevels({ status: 'loading', data: null, error: null }); setNotice(null)
        try {
          const r = await request('real/levels', {}, { timeoutMs: 90000 })
          setLevels({ status: 'ready', data: r, error: null })
          const n = Array.isArray(r?.items) ? r.items.filter((x) => x && x.ok !== false).length : 0
          if (n === 0) say('warn', '未能生成建议：请检查行情与日K数据源是否可用')
        } catch (e) { setLevels({ status: 'error', data: null, error: e?.message ?? String(e) }) }
      }
      /** Write the recommended stop-loss / first target into the real ledger (no simulated trades, no cash change). */
      const adoptLevels = async (item, which) => {
        if (!item?.code) return
        setAdopting(item.code); setNotice(null)
        try {
          const tp1 = item.take_profit_targets?.[0]?.price
          const body = { code: item.code }
          if (which === 'stop' || which === 'both') body.stop_loss = item.stop_loss
          if (which === 'take' || which === 'both') body.take_profit = tp1
          await request('real/update', body, { timeoutMs: 15000 })
          await onReload?.()
          const parts = []
          if (body.stop_loss !== undefined) parts.push(`止损 ${fixed(body.stop_loss)}`)
          if (body.take_profit !== undefined) parts.push(`止盈 ${fixed(body.take_profit)}`)
          say('ok', `已采纳 ${item.name || ''} ${item.code} 的建议：${parts.join('、')} 已写入真实持仓台账（仅记录价位，不自动下单）`)
          if (selected?.kind === 'ledger' && selected.code === item.code) { const fresh = { ...selected, stop: body.stop_loss ?? selected.stop }; runAdvice(fresh) }
        } catch (e) { say('error', `采纳失败：${e?.message ?? String(e)}`) } finally { setAdopting(null) }
      }

      // Drop the smart-levels panel if the last real position is removed.
      React.useEffect(() => {
        if (levels.status === 'ready' && myPositions.length === 0) setLevels({ status: 'idle', data: null, error: null })
        // eslint-disable-next-line react-hooks/exhaustive-deps
      }, [dash?.real_portfolio?.updated_at])

      /** Pull live quotes for every real position; `silent` is the automatic pass (no toast for routine success, no spinner). */
      const refreshQuotes = React.useCallback(async ({ silent = false } = {}) => {
        if (inFlight.current) return
        inFlight.current = true
        if (!silent) { setRefreshing(true); setNotice(null) }
        try {
          const r = await request('real/refresh', {}, { timeoutMs: 45000 })
          if (!mounted.current) return
          const pf = r?.portfolio ?? {}
          const failed = r?.failed ?? []
          const updated = r?.updated ?? []
          if (updated.length > 0) setLastSync(Date.now())
          if (!silent) {
            if (failed.length > 0 && updated.length === 0) say('warn', `行情刷新失败：${r?.quote_error || '实时行情源暂不可用'}（${failed.join('、')}），已保留上次价格`)
            else if (failed.length > 0) say('warn', `已更新 ${updated.length} 只；${failed.join('、')} 暂未取到最新行情，保留上次价格`)
            else say('ok', `行情已更新：${updated.length} 只（现价/浮盈已按最新行情重算）`)
          } else if (failed.length > 0) {
            // Auto pass: stay quiet on success, but surface partial/total failure so stale prices are not mistaken for fresh ones.
            say('warn', updated.length === 0 ? `自动刷新未取到最新行情（${r?.quote_error || '实时行情源暂不可用'}），继续显示上次价格，稍后自动重试` : `自动刷新已更新 ${updated.length} 只；${failed.join('、')} 暂未取到最新行情，稍后自动重试`)
          }
          await live.current.onReload?.()
          if (!mounted.current) return
          // Keep the smart-levels panel in sync: refresh its quote/pnl with the new prices.
          if (live.current.levels?.status === 'ready') { try { const lv = await request('real/levels', {}, { timeoutMs: 90000 }); if (mounted.current) setLevels({ status: 'ready', data: lv, error: null }) } catch { /* keep old panel */ } }
          const sel = live.current.selected
          if (sel?.kind === 'ledger') {
            const fresh = pf.positions?.find((x) => x.code === sel.code)
            // The advice card already reflects this price; skip the reload to avoid flashing a skeleton every cycle.
            const shownPrice = num(live.current.advice?.data?.price)
            if (fresh && (!silent || shownPrice === null || Math.abs(shownPrice - (num(fresh.last_price) ?? 0)) >= 0.0001)) runAdvice(realSel(fresh))
          }
        } catch (e) {
          if (mounted.current) say(silent ? 'warn' : 'error', `${silent ? '自动刷新失败' : '行情刷新失败'}：${e?.message ?? String(e)}${silent ? '，稍后自动重试' : ''}`)
        } finally { inFlight.current = false; if (mounted.current && !silent) setRefreshing(false) }
      }, [])
      // Automatic quote refresh: every AUTO_REFRESH_MS while 持仓 is open with holdings; paused when the tab is hidden.
      React.useEffect(() => {
        if (!auto || myPositions.length === 0) return undefined
        const timer = window.setInterval(() => { if (live.current.auto && document.visibilityState === 'visible') refreshQuotes({ silent: true }) }, AUTO_REFRESH_MS)
        return () => window.clearInterval(timer)
      }, [auto, myPositions.length, refreshQuotes])

      // Tracking pool: sort by status (持仓中 → 待触发 → 观察中 → 已清仓), then by code;
      // each status gets its own colour (cyan / amber / violet / grey) on the badge and the row's left edge.
      const POOL_STATUS_META = {
        holding: { order: 0, color: C.accent, bg: 'rgba(75,141,248,0.12)' },
        watching: { order: 1, color: C.warn, bg: 'rgba(245,165,36,0.12)' },
        observing: { order: 2, color: C.violet, bg: 'rgba(167,139,250,0.12)' },
        closed: { order: 3, color: C.faint, bg: 'rgba(108,110,116,0.10)' },
      }
      const poolMeta = (st) => POOL_STATUS_META[st] ?? { order: 9, color: C.dim, bg: 'rgba(154,156,161,0.08)' }
      const poolSorted = [...positions].sort((a, b) => {
        const d = poolMeta(a.status).order - poolMeta(b.status).order
        return d !== 0 ? d : String(a.code).localeCompare(String(b.code))
      })

      // Build the tracking-pool candidates: real held codes excluded from "add from pool" only by marking; paper tracking positions come first, then other plans.
      const realCodes = new Set(myPositions.map((p) => p.code))
      const planByCode = {}
      for (const p of Array.isArray(dash?.plans) ? dash.plans : []) { if (!planByCode[p.code]) planByCode[p.code] = p }
      const poolItems = []
      const seenPool = new Set()
      for (const p of positions) {
        const code = p.code
        if (seenPool.has(code)) continue
        seenPool.add(code)
        const st = p.state ?? {}
        const last = num(st.last_price) ?? num(p.avg_cost) ?? num(planByCode[code]?.current_price) ?? num(planByCode[code]?.entry_trigger_price) ?? 0
        const label = p.status === 'holding' ? '模拟持仓中' : p.status === 'watching' ? '待触发计划' : p.status === 'closed' ? '已清仓计划' : '观察计划'
        poolItems.push({ code, name: p.name || planByCode[code]?.name || '', price: last, label, kind: 'pool', status: p.status, plan_id: p.plan_id, trigger: p.entry_trigger_price, stop: p.stop_loss_price, avg_cost: p.avg_cost, shares: p.remaining_shares })
      }
      for (const pl of Array.isArray(dash?.plans) ? dash.plans : []) {
        if (seenPool.has(pl.code)) continue
        seenPool.add(pl.code)
        poolItems.push({ code: pl.code, name: pl.name, price: num(pl.current_price) ?? num(pl.entry_trigger_price) ?? 0, label: pl.actionable ? '可执行计划' : '观察计划', kind: 'plan', plan_id: pl.plan_id, trigger: pl.entry_trigger_price, stop: pl.stop_loss_price })
      }
      // Sort: non-closed first, then by code.
      poolItems.sort((a, b) => (a.status === 'closed' ? 1 : 0) - (b.status === 'closed' ? 1 : 0) || String(a.code).localeCompare(String(b.code)))

      const addFromPool = (item) => {
        setShowPool(false)
        const plan = planByCode[item.code]
        const shares = item.shares && item.shares > 0 ? item.shares : 100
        const cost = num(item.avg_cost) > 0 ? item.avg_cost : (num(item.trigger) || num(item.price) || '')
        setAddPreset({ code: item.code, name: item.name, price: num(item.price) || num(cost) || 0, cost_price: cost, shares, stop_loss: num(item.stop) > 0 ? item.stop : '', take_profit: num(plan?.take_profit_targets?.[0]?.price) > 0 ? plan.take_profit_targets[0].price : '', note: `从追踪池加入（${item.label}）`, source: 'tracking_pool', plan_id: item.plan_id })
        setShowAdd(true)
      }

      const removeReal = async (p) => {
        try {
          const r = await request('real/remove', { id: p.id, code: p.code }, { timeoutMs: 15000 })
          setConfirmDelete(null)
          say('ok', `已从真实持仓删除 ${p.name || ''} ${p.code}（仅删除记录，不影响现金与模拟账户）`)
          if (selected?.kind === 'ledger' && selected.code === p.code) { setSelected(null); setAdvice({ status: 'idle', data: null, error: null }) }
          onReload?.()
        } catch (e) { say('error', `删除失败：${e?.message ?? String(e)}`) }
      }

      const rowSelStyle = (key) => ({ cursor: 'pointer', background: selected?.key === key ? C.accentSoft : 'transparent' })
      const thStyle = (right) => ({ textAlign: right ? 'right' : 'left', padding: '6px 7px', color: C.faint, fontWeight: 600, fontSize: 11, borderBottom: `1px solid ${C.borderStrong}`, whiteSpace: 'nowrap', background: C.bg2 })
      const cash = num(real?.cash) ?? 0
      const totalAssets = num(real?.total_assets) ?? (cash + myPositions.reduce((s, p) => s + (num(p.market_value) ?? 0), 0))
      const mv = num(real?.market_value) ?? myPositions.reduce((s, p) => s + (num(p.market_value) ?? 0), 0)
      const pnl = num(real?.pnl) ?? myPositions.reduce((s, p) => s + (num(p.pnl) ?? 0), 0)
      const costValue = num(real?.cost_value) ?? myPositions.reduce((s, p) => s + (num(p.cost_value) ?? ((num(p.cost_price) ?? 0) * (num(p.shares) ?? 0))), 0)
      const pnlPct = num(real?.pnl_pct) ?? (costValue > 0 ? (pnl / costValue) * 100 : null)
      const posPct = totalAssets > 0 ? (mv / totalAssets) * 100 : null

      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } }, [
        notice ? h('div', { key: 'notice', style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: notice.tone === 'error' ? C.up : notice.tone === 'warn' ? C.warn : C.accent, background: notice.tone === 'error' ? 'rgba(239,95,107,0.08)' : notice.tone === 'warn' ? 'rgba(245,165,36,0.08)' : C.accentSoft, border: `1px solid ${notice.tone === 'error' ? 'rgba(239,95,107,0.3)' : notice.tone === 'warn' ? 'rgba(245,165,36,0.3)' : C.accentDim}`, borderRadius: 6, padding: '6px 10px' } }, [h('span', { key: 't' }, notice.text), h('button', { key: 'x', type: 'button', onClick: () => setNotice(null), style: { marginLeft: 'auto', border: 'none', background: 'transparent', color: C.dim, cursor: 'pointer', fontSize: 14 } }, '×')]) : null,

        /* ---- account summary cards: real account only ---- */
        h('div', { key: 'cards', style: { display: 'flex', gap: 10, flexWrap: 'wrap' } }, [
          h('div', { key: 'cash', style: { flex: '1 1 190px', minWidth: 180, background: C.panel, border: `1px solid ${C.accentDim}`, borderRadius: 8, padding: '11px 14px', display: 'flex', flexDirection: 'column', gap: 4 } }, [
            h('div', { key: 'l', style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: 11, color: C.dim, letterSpacing: 0.5 } }, [
              h('span', { key: 't' }, '可用现金'), h('span', { key: 's', style: { fontSize: 10, color: C.faint } }, '手动设置'),
              h('button', { key: 'e', type: 'button', onClick: () => setShowCash(true), title: '设置可用现金', style: { marginLeft: 'auto', border: `1px solid ${C.accentDim}`, background: C.accentSoft, color: C.accent, borderRadius: 4, fontSize: 11, padding: '1px 7px', cursor: 'pointer' } }, '✎ 设置现金'),
            ]),
            h('div', { key: 'v', style: { fontSize: 23, fontWeight: 700, fontFamily: MONO, color: C.accent, whiteSpace: 'nowrap' } }, `${money(cash)} 元`),
            h('div', { key: 'sub', style: { fontSize: 11, color: C.faint } }, real?.cash_set ? `上次设置于 ${String(real?.updated_at ?? '').slice(0, 10)}` : '尚未设置 · 当前按 0 计'),
          ]),
          h(Card, { key: 'mv', label: '持仓市值', value: `${money(mv)} 元`, color: C.text, sub: `真实持仓 ${myPositions.length} 只 · 成本 ${money(costValue)} 元` }),
          h(Card, { key: 'pnl', label: '浮动盈亏', value: `${pnl >= 0 ? '+' : ''}${money(pnl)} 元`, color: toneOf(pnl), sub: `持仓收益率 ${pct(pnlPct)}` }),
          h(Card, { key: 'assets', label: '总资产（现金 + 市值）', value: `${money(totalAssets)} 元`, color: C.accent, accent: true, sub: `仓位 ${fixed(posPct, 2)}% · 现金占比 ${fixed(totalAssets > 0 ? (cash / totalAssets) * 100 : null, 2)}%` }),
        ]),

        /* ---- real holdings ---- */
        h(Panel, { key: 'my' }, [
          h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8, flexWrap: 'wrap' } }, [
            h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, `真实持仓 · ${myPositions.length} 只`),
            h(Badge, { key: 'src', color: C.accent }, '真实台账 · 本机保存'),
            h('span', { key: 'h', style: { fontSize: 11, color: C.faint } }, '你实际持有的股票；现价来自实时行情，点任意一行查看操作建议（建仓/加仓/做T/减仓/清仓）'),
            h('div', { key: 'spacer', style: { flex: 1 } }),
            h(Btn, { key: 'smart', variant: 'primary', disabled: levels.status === 'loading' || myPositions.length === 0, onClick: runSmartLevels, title: '基于实时行情与日K指标，为全部真实持仓智能推荐止损价与三档止盈价' }, levels.status === 'loading' ? '✦ 智能分析中…' : '✦ 智能止损止盈'),
            h(Btn, { key: 'rf', variant: auto ? undefined : 'primary', disabled: refreshing || myPositions.length === 0, onClick: () => refreshQuotes(), title: auto ? '立即用实时行情刷新全部真实持仓（自动刷新已开启）' : '自动刷新已暂停 · 点击立即刷新一次行情' }, refreshing ? '行情刷新中…' : '↻ 立即刷新'),
            h('button', {
              key: 'auto', type: 'button', role: 'switch', 'aria-checked': auto, 'aria-label': '自动刷新行情',
              disabled: myPositions.length === 0,
              onClick: () => { setAuto((on) => !on); setNotice(null) },
              title: auto ? `每 ${AUTO_REFRESH_MS / 1000} 秒自动刷新一次（仅在本页可见时）· 点击暂停` : `自动刷新已暂停 · 点击恢复每 ${AUTO_REFRESH_MS / 1000} 秒自动刷新`,
              style: { display: 'inline-flex', alignItems: 'center', gap: 6, border: `1px solid ${auto ? C.accentDim : C.border}`, borderRadius: 6, background: auto ? C.accentSoft : C.bg2, color: auto ? C.accent : C.dim, fontSize: 12, fontWeight: auto ? 600 : 500, padding: '5px 9px', cursor: myPositions.length === 0 ? 'default' : 'pointer', opacity: myPositions.length === 0 ? 0.5 : 1, whiteSpace: 'nowrap' },
            }, [
              h('span', { key: 'led', style: { width: 6, height: 6, borderRadius: 3, background: auto ? C.accent : C.faint, display: 'inline-block', animation: auto ? 'sp-pulse 2.4s ease-in-out infinite' : 'none' } }),
              `自动刷新 · ${AUTO_REFRESH_MS / 1000} 秒`,
            ]),
            h(Btn, { key: 'pool', onClick: () => setShowPool(true), title: '从模拟持仓追踪池 / 交易计划中选择一只加入真实持仓' }, '⇩ 从追踪池加入'),
            h(Btn, { key: 'add', onClick: () => { setAddPreset(null); setShowAdd(true) }, title: '搜索任意 A 股并添加到真实持仓' }, '＋ 添加真实持仓'),
          ]),
          myPositions.length === 0
            ? h('div', { key: 'e', style: { fontSize: 12, color: C.dim, lineHeight: 1.8, padding: '6px 0' } }, '真实持仓为空。点右上角「＋ 添加真实持仓」搜索代码/名称手动添加，或点「⇩ 从追踪池加入」从模拟持仓追踪池 / 交易计划中选择。')
            : h('div', { key: 'tbl', style: { overflow: 'auto' } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
                h('thead', { key: 'h' }, h('tr', {}, ['代码', '名称', '成本价', '持股数', '现价', '涨跌幅', '市值(元)', '浮动盈亏(元)', '盈亏率', '仓位占比', '止损价', '止盈价', '现价时间', '操作'].map((c, i) => h('th', { key: c, style: thStyle(i >= 2 && i <= 12) }, c)))),
                h('tbody', { key: 'b' }, myPositions.map((p) => {
                  const sel = realSel(p)
                  const chg = num(p.change_pct)
                  return h('tr', { key: p.code, onClick: () => pick(sel), tabIndex: 0, onKeyDown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(sel) } }, 'aria-selected': selected?.key === sel.key, style: rowSelStyle(sel.key) }, [
                    h('td', { key: 'c', style: td(C.accent) }, h('span', { style: { fontFamily: MONO, fontWeight: 600 } }, p.code)),
                    h('td', { key: 'n', style: td() }, [h('div', { key: 'nm', style: { fontWeight: 600 } }, p.name || p.code), p.note ? h('div', { key: 'nt', style: { fontSize: 10.5, color: C.faint, marginTop: 1 } }, p.note) : null]),
                    h('td', { key: 'p', style: { ...td(C.text, 'right'), fontFamily: MONO } }, fixed(p.cost_price, 3)),
                    h('td', { key: 'q', style: { ...td(C.text, 'right'), fontFamily: MONO } }, String(p.shares ?? '—')),
                    h('td', { key: 'lp', style: { ...td(C.text, 'right'), fontFamily: MONO, fontWeight: 600 } }, fixed(p.last_price)),
                    h('td', { key: 'chg', style: { ...td(toneOf(chg), 'right'), fontFamily: MONO } }, chg === null ? '—' : pct(chg)),
                    h('td', { key: 'mv', style: { ...td(C.text, 'right'), fontFamily: MONO } }, money(p.market_value)),
                    h('td', { key: 'pnl', style: { ...td(toneOf(p.pnl), 'right'), fontFamily: MONO } }, `${(num(p.pnl) ?? 0) >= 0 ? '+' : ''}${money(p.pnl)}`),
                    h('td', { key: 'pct', style: { ...td(toneOf(p.pnl_pct), 'right'), fontFamily: MONO } }, pct(p.pnl_pct)),
                    h('td', { key: 'w', style: { ...td(C.dim, 'right'), fontFamily: MONO } }, `${fixed(p.weight_pct, 1)}%`),
                    h('td', { key: 'sl', style: { ...td(C.warn, 'right'), fontFamily: MONO } }, p.stop_loss !== null && p.stop_loss !== undefined ? fixed(p.stop_loss) : '—'),
                    h('td', { key: 'tp', style: { ...td(C.up, 'right'), fontFamily: MONO } }, p.take_profit !== null && p.take_profit !== undefined ? fixed(p.take_profit) : '—'),
                    h('td', { key: 'd', style: { ...td(C.dim), whiteSpace: 'nowrap', fontSize: 11 } }, [h('div', { key: 'a', style: { fontFamily: MONO } }, String(p.last_price_at || '').slice(0, 16) || '—'), h('div', { key: 'b', style: { fontSize: 10, color: C.faint } }, p.last_price_source === 'cost' || !p.last_price_source ? '尚未刷新行情' : `来源 ${p.last_price_source}`)]),
                    h('td', { key: 'act', style: { ...td(), whiteSpace: 'nowrap' } }, [
                      h('button', { key: 'v', type: 'button', title: '查看操作建议', onClick: (e) => { e.stopPropagation(); pick(sel) }, style: { border: `1px solid ${C.accentDim}`, background: selected?.key === sel.key ? C.accentSoft : C.bg2, color: C.accent, borderRadius: 4, fontSize: 11, padding: '2px 7px', cursor: 'pointer', marginRight: 4 } }, selected?.key === sel.key ? '查看中' : '建议'),
                      h('button', { key: 'e', type: 'button', title: '编辑股数 / 成本 / 止损止盈 / 备注', onClick: (e) => { e.stopPropagation(); setEditing(p) }, style: { border: `1px solid ${C.border}`, background: C.bg2, color: C.text, borderRadius: 4, fontSize: 11, padding: '2px 7px', cursor: 'pointer', marginRight: 4 } }, '编辑'),
                      confirmDelete === p.code
                        ? [h('button', { key: 'y', type: 'button', title: '确认删除', onClick: (e) => { e.stopPropagation(); removeReal(p) }, style: { border: `1px solid ${C.up}`, background: 'rgba(239,95,107,0.12)', color: C.up, borderRadius: 4, fontSize: 11, padding: '2px 7px', cursor: 'pointer', marginRight: 4 } }, '确认删除'),
                           h('button', { key: 'n', type: 'button', onClick: (e) => { e.stopPropagation(); setConfirmDelete(null) }, style: { border: `1px solid ${C.border}`, background: C.bg2, color: C.dim, borderRadius: 4, fontSize: 11, padding: '2px 7px', cursor: 'pointer' } }, '取消')]
                        : h('button', { key: 'd', type: 'button', title: '从真实持仓删除（仅删记录，不影响现金）', onClick: (e) => { e.stopPropagation(); setConfirmDelete(p.code) }, style: { border: `1px solid ${C.border}`, background: C.bg2, color: C.dim, borderRadius: 4, fontSize: 11, padding: '2px 7px', cursor: 'pointer' } }, '删除'),
                    ]),
                  ])
                })),
              ])),
          h('div', { key: 'foot', style: { display: 'flex', alignItems: 'center', gap: 10, marginTop: 8, flexWrap: 'wrap', fontSize: 11, color: C.faint, lineHeight: 1.6 } }, [
            h('span', { key: 'f1' }, '口径：市值 = 现价 × 股数；浮动盈亏 = 市值 − 成本价 × 股数；总资产 = 手动设置的现金 + 持仓市值；盈亏率 = 浮动盈亏 ÷ 持仓成本。'),
            h('span', { key: 'sync', style: { color: auto && myPositions.length > 0 ? C.dim : C.faint } }, myPositions.length === 0 ? '自动刷新待命 · 添加持仓后生效' : auto ? `自动刷新已开启 · 每 ${AUTO_REFRESH_MS / 1000} 秒${lastSync ? ` · 上次成功 ${timeText(lastSync)}` : ''}` : '自动刷新已暂停'),
            h('span', { key: 'f2', style: { marginLeft: 'auto', fontFamily: MONO } }, `台账 ${real?.path ? String(real.path).replace(/\\/g, '/') : '—'}`),
          ]),
        ]),
        levels.status !== 'idle' ? h(SmartLevelsPanel, { key: 'levels', levels, positions: myPositions, adopting, onRetry: runSmartLevels, onAdopt: adoptLevels, onClose: () => setLevels({ status: 'idle', data: null, error: null }) }) : null,
        selected ? h('div', { key: 'advice' }, h(AdviceCard, { advice: advice.data, loading: advice.status === 'loading', error: advice.status === 'error' ? advice.error : null, onRetry: () => selected && runAdvice(selected), title: `操作建议 · ${selected.name ?? ''} ${selected.code}` })) : null,

        /* ---- tracking pool (read-only source for adding) ---- */
        h(Panel, { key: 'pos' }, [
          h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8, flexWrap: 'wrap' } }, [
            h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, `追踪池（${positions.length} 条计划 · 只读）`),
            ...['holding', 'watching', 'observing', 'closed'].map((st) => {
              const n = positions.filter((p) => p.status === st).length
              if (n === 0) return null
              return h(Badge, { key: `k-${st}`, color: poolMeta(st).color }, `${statusWord(st, t)} ${n}`)
            }).filter(Boolean),
            h('span', { key: 'h', style: { fontSize: 11, color: C.faint } }, '选股/盘后追踪生成的计划与模拟持仓；这里只作为「加入真实持仓」的来源，不再展示模拟账户'),
            h('div', { key: 'sp', style: { flex: 1 } }),
            h(Btn, { key: 'track', disabled: busy, onClick: onRunTrack }, busy ? t('jobRunning') : t('runTrack')),
          ]),
          positions.length === 0 ? h('div', { key: 'e', style: { display: 'flex', alignItems: 'center', gap: 10, fontSize: 12, color: C.dim } }, [
            h('span', { key: 't' }, '追踪池为空；运行选股后，计划会自动进入追踪池。'), h(Btn, { key: 'go', onClick: () => onNav('screen'), style: { padding: '3px 9px' } }, t('runScreen')),
          ])
            : h('div', { key: 'tbl', style: { overflow: 'auto' } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
                h('thead', { key: 'h' }, h('tr', {}, ['代码', '名称', '状态', '触发价', '止损价', 'MA20', '最近价', '更新日期', '备注', '加入真实持仓'].map((c, i) => h('th', { key: c, style: thStyle(i >= 3 && i <= 6) }, c)))),
                h('tbody', { key: 'b' }, poolSorted.map((p) => {
                  const held = realCodes.has(p.code)
                  const meta = poolMeta(p.status)
                  const sel = { key: `paper:${p.plan_id}`, code: p.code, plan_id: p.plan_id, kind: p.status === 'holding' ? 'paper' : 'candidate', name: p.name }
                  const rowActive = selected?.key === sel.key
                  return h('tr', { key: p.plan_id, onClick: () => pick(sel), tabIndex: 0, onKeyDown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(sel) } }, 'aria-selected': rowActive, style: { ...rowSelStyle(sel.key), boxShadow: `inset 3px 0 0 ${meta.color}` } }, [
                    h('td', { key: 'c', style: td(C.accent) }, p.code), h('td', { key: 'n', style: td() }, p.name),
                    h('td', { key: 's', style: td() }, h(Badge, { color: meta.color, style: { background: meta.bg, border: `1px solid ${meta.color}88`, fontWeight: p.status === 'holding' || p.status === 'watching' ? 700 : 500 } }, statusWord(p.status, t))),
                    h('td', { key: 't', style: { ...td(C.accent, 'right'), fontFamily: MONO } }, fixed(p.entry_trigger_price)), h('td', { key: 'l', style: { ...td(C.warn, 'right'), fontFamily: MONO } }, fixed(p.stop_loss_price)),
                    h('td', { key: 'm', style: { ...td(C.text, 'right'), fontFamily: MONO } }, fixed(p.ma20)), h('td', { key: 'lp', style: { ...td(C.text, 'right'), fontFamily: MONO } }, fixed(p.state?.last_price)),
                    h('td', { key: 'u', style: td(C.dim) }, String(p.updated_at ?? '').slice(0, 10)),
                    h('td', { key: 'note', style: td(C.faint) }, p.remaining_shares === 0 && p.status !== 'closed' ? `计划买入 ${p.original_shares ?? 0} 股，等待触发` : (p.status === 'closed' ? `已清仓 · 实现盈亏 ${money(p.state?.realized_pnl)}` : `成本 ${fixed(p.avg_cost)} · 峰值 ${fixed(p.state?.peak_close)}`)),
                    h('td', { key: 'add', style: td() }, h('button', { type: 'button', title: held ? '已在真实持仓中，点击可继续加仓' : '把这只见标的加入真实持仓', onClick: (e) => { e.stopPropagation(); const it = poolItems.find((x) => x.code === p.code); if (it) addFromPool(it) }, style: { border: `1px solid ${held ? C.warn : C.accentDim}`, background: held ? 'rgba(245,165,36,0.08)' : C.accentSoft, color: held ? C.warn : C.accent, borderRadius: 4, fontSize: 11, padding: '2px 8px', cursor: 'pointer', whiteSpace: 'nowrap' } }, held ? '加仓' : '＋ 加入持仓')),
                  ])
                })),
              ])),
        ]),

        /* ---- tracking events (only informational) ---- */
        h(Panel, { key: 'events' }, [
          h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, `追踪池事件（${events.length} 条 · 仅模拟追踪参考）`),
          events.length === 0 ? h('div', { key: 'e', style: { fontSize: 12, color: C.faint } }, '暂无追踪事件；盘后运行「盘后追踪」后会生成触发买入/止损/止盈提醒。')
            : h('div', { key: 'l', style: { display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 220, overflow: 'auto' } }, events.slice(0, 30).map((e, i) => {
              const color = e.event_type === 'danger' ? C.up : (e.event_type === 'success' || e.event_type === 'buy' ? C.accent : C.dim)
              return h('div', { key: `${e.dedupe_key || i}`, style: { fontSize: 12, padding: '6px 8px', background: C.bg2, borderRadius: 6, borderLeft: `2px solid ${color}` } }, [
                h('div', { key: 'h', style: { display: 'flex', gap: 8, marginBottom: 2 } }, [
                  h('span', { key: 'd', style: { color: C.faint, fontFamily: MONO } }, e.event_date), h('span', { key: 'c', style: { color: C.accent, fontFamily: MONO } }, e.code), h('span', { key: 'n', style: { color: C.text } }, e.name),
                  h('span', { key: 't', style: { marginLeft: 'auto', color, fontWeight: 600 } }, String(e.event_type ?? '').toUpperCase()),
                ]),
                h('div', { key: 'm', style: { color: C.dim, lineHeight: 1.55 } }, e.message ?? ''),
              ])
            })),
        ]),

        showAdd ? h(RealPositionDialog, { key: 'add-dlg', t, mode: 'add', initial: addPreset || {}, onCancel: () => { setShowAdd(false); setAddPreset(null) }, onSaved: (value) => { setShowAdd(false); setAddPreset(null); const p = value?.position || {}; say('ok', `已${value?.merged ? '加仓合并' : '添加'}：${p.name ?? ''} ${p.code ?? ''} ${p.shares ?? ''} 股 @ ${fixed(p.cost_price, 3)}，已记入真实持仓`); onReload?.() } }) : null,
        editing ? h(RealPositionDialog, { key: 'edit-dlg', t, mode: 'edit', initial: editing, onCancel: () => setEditing(null), onSaved: () => { setEditing(null); say('ok', `已保存真实持仓修改：${editing.name || ''} ${editing.code}`); onReload?.() } }) : null,
        showCash ? h(CashDialog, { key: 'cash-dlg', current: cash, onCancel: () => setShowCash(false), onSaved: (r) => { setShowCash(false); say('ok', `可用现金已设置为 ${money(r?.portfolio?.cash ?? 0)} 元`); onReload?.() } }) : null,
        showPool ? h(PoolPickDialog, { key: 'pool-dlg', items: poolItems, existingCodes: realCodes, onCancel: () => setShowPool(false), onPick: addFromPool }) : null,
      ])
    }

    /* ------------------------------------------ analysis tab: real holdings only */
    const ANALYSIS_TONE = { danger: C.up, warn: C.warn, accent: C.accent, dim: C.dim, secondary: C.dim }

    /** Horizontal price track: stop → cost → price → TP1 → TP2 → TP3. */
    function PriceTrack(props) {
      const { item } = props
      const rng = item.range ?? {}
      const lo = num(rng.low), hi = num(rng.high)
      if (!(hi > lo)) return null
      const pos = (v) => Math.max(0, Math.min(100, ((num(v) - lo) / (hi - lo)) * 100))
      const marks = [
        { k: 'stop', v: item.stop_loss, color: C.warn, label: '止损' },
        { k: 'cost', v: item.cost_price, color: C.dim, label: '成本' },
        { k: 'price', v: item.price, color: C.accent, label: '现价' },
        ...(item.take_profit_targets ?? []).map((x, i) => ({ k: `tp${i}`, v: x.price, color: i === 0 ? C.up : C.dim, label: `T${i + 1}` })),
      ]
      const visible = marks.filter((m) => num(m.v) !== null && num(m.v) >= lo && num(m.v) <= hi)
      const stopX = pos(item.stop_loss); const tpX = pos(item.take_profit_targets?.[0]?.price ?? item.price); const priceX = pos(item.price)
      return h('div', { style: { padding: '14px 6px 30px', position: 'relative' } }, [
        h('div', { key: 'bar', style: { height: 6, borderRadius: 3, background: `linear-gradient(90deg, rgba(245,165,36,0.45) 0%, rgba(245,165,36,0.25) ${stopX}%, rgba(75,141,248,0.35) ${priceX}%, rgba(239,95,107,0.35) ${tpX}%, rgba(239,95,107,0.15) 100%)`, position: 'relative' } }),
        ...visible.map((m) => {
          const x = pos(m.v)
          return h('div', { key: m.k, style: { position: 'absolute', left: `calc(${x}% + 6px)`, top: 6, transform: 'translateX(-50%)', display: 'flex', flexDirection: 'column', alignItems: 'center', pointerEvents: 'none' } }, [
            h('div', { key: 'd', style: { width: 10, height: 10, borderRadius: 5, background: m.color, border: `2px solid ${C.panel}`, marginTop: -2 } }),
            h('div', { key: 't', style: { fontSize: 10.5, color: m.color, fontFamily: MONO, marginTop: 3, whiteSpace: 'nowrap' } }, `${m.label} ${fixed(m.v)}`),
          ])
        }),
      ])
    }

    /** V2.1: 四类结构化策略方案（清仓 / 减仓 / 加仓 / 做T）面板。 */
    function StrategyPanel(props) {
      const { strategy, mode } = props
      if (!strategy) return null
      const sClear = strategy.clear ?? {}
      const sReduce = strategy.reduce ?? {}
      const sAdd = strategy.add ?? {}
      const sT = strategy.t_trade ?? {}
      const box = (key, title, color, eligible, eligibleText, body) => h('div', { key, style: { background: C.bg2, border: `1px solid ${eligible ? color + '88' : C.border}`, borderRadius: 8, padding: '8px 10px', display: 'flex', flexDirection: 'column', gap: 5, minWidth: 0 } }, [
        h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 6 } }, [
          h('span', { key: 't', style: { fontSize: 12.5, fontWeight: 700, color } }, title),
          h('span', { key: 'b', style: { marginLeft: 'auto', fontSize: 10.5, padding: '0 6px', borderRadius: 999, border: `1px solid ${eligible ? color : C.border}`, color: eligible ? color : C.faint, background: eligible ? `${color}1a` : 'transparent', whiteSpace: 'nowrap' } }, eligibleText),
        ]),
        ...body,
      ])
      const line = (k, text, color, weight) => h('div', { key: k, style: { fontSize: 11.5, color: color ?? C.text, lineHeight: 1.6, fontWeight: weight ?? 400, wordBreak: 'break-word' } }, text)
      const small = (k, text) => h('div', { key: k, style: { fontSize: 10.5, color: C.faint, lineHeight: 1.55, wordBreak: 'break-word' } }, text)
      const mono = (k, text, color) => h('div', { key: k, style: { fontSize: 12, color: color ?? C.text, fontFamily: MONO, lineHeight: 1.6 } }, text)

      // 清仓
      const clearBody = [
        mono('p', `清仓参考价 ${fixed(sClear.price)} · 全部 ${sClear.shares ?? 0} 股 · 预计 ${(sClear.pnl_amt ?? 0) >= 0 ? '+' : ''}${money(sClear.pnl_amt)} 元（${pct(sClear.pnl_pct)}）`, sClear.eligible ? C.up : C.text),
        line('c', sClear.eligible ? `已触发：${(sClear.conditions ?? []).join('；')}` : (sClear.reason ?? '未触发'), sClear.eligible ? C.up : C.dim),
        small('e', `执行：${sClear.execution ?? '—'}`),
      ]
      // 减仓
      const tiers = sReduce.tiers ?? []
      const triggered = sReduce.triggered ?? []
      const reduceBody = [
        triggered.length > 0 ? mono('tg', `已触发：${triggered.map((x) => `${x.trigger} → 减 ${x.shares} 股`).join('；')}`, C.warn) : null,
        ...tiers.slice(0, 4).map((t, i) => mono(`t${i}`, `${t.hit ? '● ' : '○ '}${t.trigger} → 减 ${fixed(t.ratio * 100, 0)}%（${t.shares} 股，约 ${money(t.amount)} 元）`, t.hit ? C.warn : C.text)),
        ...(sReduce.skipped ?? []).slice(0, 2).map((t, i) => small(`sk${i}`, `${t.trigger}：${t.note}`)),
        tiers.length === 0 && (sReduce.skipped ?? []).length === 0 ? line('no', sReduce.reason ?? '暂无减仓档位', C.dim) : null,
      ].filter(Boolean)
      // 加仓
      const addTiers = sAdd.tiers ?? []
      const addBody = [
        ...addTiers.slice(0, 2).map((t, i) => mono(`at${i}`, `${i === 0 ? '首档' : '次档'} ${fixed(t.price)} · ${fixed(t.ratio * 100, 0)}% → ${t.shares} 股 / ${money(t.amount)} 元${t.shares ? '' : '（不足 1 手）'}`, sAdd.eligible ? C.accent : C.dim)),
        sAdd.new_avg_cost ? small('na', `首档加仓后：加权成本约 ${fixed(sAdd.new_avg_cost, 3)} 元 · 新止损参考 ${fixed(sAdd.new_stop)} 元（旧止损不变）`) : null,
        sAdd.eligible
          ? line('ok', `可加仓：${sAdd.reason ?? ''}`, C.accent)
          : h('div', { key: 'bl', style: { display: 'flex', flexDirection: 'column', gap: 2 } }, [
              h('div', { key: 'h', style: { fontSize: 11, color: C.warn, fontWeight: 600 } }, `不可加仓（${(sAdd.blockers ?? []).length} 项约束未通过）`),
              ...(sAdd.blockers ?? []).slice(0, 4).map((b, i) => small(`b${i}`, `· ${b}`)),
              (sAdd.blockers ?? []).length > 4 ? small('more', `… 另 ${sAdd.blockers.length - 4} 项`) : null,
            ]),
      ].filter(Boolean)
      // 做T
      const tBody = sT.eligible ? [
        mono('p', `${sT.type_label ?? '反 T'} · 高抛 ${fixed(sT.sell_price)} → 回补 ${fixed(sT.buy_price)} · ${sT.shares} 股（底仓 ${fixed(sT.spread_pct)}% 价差）`, C.accent),
        mono('n', `预计价差 +${money(sT.gross_profit)} 元 · 费用约 ${money(sT.est_fee)} 元 · 滑点约 ${money(sT.est_slippage)} 元 · 扣费后净收益约 ${money(sT.est_net_after_slippage)} 元`, (num(sT.est_net_after_slippage) ?? 0) >= 0 ? C.accent : C.warn),
        small('a', `高抛锚：${sT.sell_anchor ?? '—'}；回补锚：${sT.buy_anchor ?? '—'}；5 日振幅 ${fixed(sT.swing_pct)}%`),
        ...(sT.conditions ?? []).slice(1).map((c, i) => small(`c${i}`, c)),
        sT.forward_t ? small('fwd', `正 T 备选：${sT.forward_t.note}`) : null,
      ].filter(Boolean) : [
        line('no', sT.reason ?? '当前不满足做 T 条件', C.dim),
        ...(sT.blockers ?? []).map((b, i) => small(`b${i}`, `· ${b}`)),
      ]
      return h('div', { key: 'strategy', style: { marginTop: 8 } }, [
        h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6, flexWrap: 'wrap' } }, [
          h('span', { key: 't', style: { fontSize: 12, fontWeight: 700, color: C.accent } }, '策略方案 · 清仓 / 减仓 / 加仓 / 做T'),
          ...(strategy.badges ?? []).map((b, i) => h(Badge, { key: `b${i}`, color: b.includes('清仓') ? C.up : b.includes('减仓') ? C.warn : b.includes('可加仓') || b.includes('可做T') ? C.accent : C.faint }, b)),
          h('span', { key: 'm', style: { marginLeft: 'auto', fontSize: 10.5, color: C.faint } }, `${mode === 'intraday' ? '盘中口径' : '收盘口径'} · 规则化研究参考，不自动下单`),
        ]),
        h('div', { key: 'grid', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(230px, 1fr))', gap: 8, alignItems: 'stretch' } }, [
          box('clear', '清仓', C.up, !!sClear.eligible, sClear.eligible ? '已触发' : '未触发', clearBody),
          box('reduce', '减仓', C.warn, !!sReduce.eligible, triggered.length ? '已触发' : (sReduce.eligible ? '可分批减' : '不可减'), reduceBody),
          box('add', '加仓', C.accent, !!sAdd.eligible, sAdd.eligible ? '可加仓' : '不可加仓', addBody),
          box('t', '做 T', C.accentDim, !!sT.eligible, sT.eligible ? '可做T' : '不可做T', tBody),
        ]),
      ])
    }

    /** One position analysis card. */
    function AnalysisCard(props) {
      const { item, onAdopt, adopting, mode } = props
      const [open, setOpen] = React.useState(true)
      if (!item || item.ok === false) return h('div', { style: { fontSize: 12, color: C.warn, padding: '8px 10px', border: '1px solid rgba(245,165,36,0.3)', borderRadius: 8 } }, `${item?.name ?? ''} ${item?.code ?? ''}：${item?.error ?? '分析失败'}`)
      const v = item.verdict ?? {}
      const tone = ANALYSIS_TONE[v.tone] ?? C.dim
      const ind = item.indicators ?? {}
      const q = item.quote ?? {}
      const saved = item.saved ?? {}
      const tg = item.take_profit_targets ?? []
      const stopAdopted = saved.stop_loss !== null && saved.stop_loss !== undefined && Math.abs(num(saved.stop_loss) - num(item.stop_loss)) < 0.005
      const tpAdopted = saved.take_profit !== null && saved.take_profit !== undefined && Math.abs(num(saved.take_profit) - num(tg[0]?.price)) < 0.005
      const busy = adopting === item.code
      const gradeColor = item.grade === 'A' ? C.accent : item.grade === 'B' ? C.text : item.grade === 'C' ? C.warn : C.up
      const scoreRows = [['趋势结构', item.scores?.trend, 30], ['量价动能', item.scores?.momentum, 20], ['相对强度', item.scores?.relative, 15], ['风险收益', item.scores?.risk_reward, 20], ['持仓盈亏', item.scores?.profit, 15]]
      return h(Panel, { key: item.code, style: { padding: '10px 12px', borderLeft: `3px solid ${tone}` } }, [
        h('div', { key: 'top', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } }, [
          h('span', { key: 'n', style: { fontFamily: MONO, color: C.accent, fontWeight: 700, fontSize: 13.5 } }, item.code), h('span', { key: 'nm', style: { fontWeight: 700, fontSize: 13.5 } }, item.name),
          h(Badge, { key: 'act', color: tone, style: { fontWeight: 700, fontSize: 12 } }, v.action_label ?? '—'),
          h('span', { key: 'grade', style: { fontSize: 11.5, color: C.dim } }, `综合评分 `, h('span', { style: { color: gradeColor, fontFamily: MONO, fontWeight: 700, fontSize: 14 } }, String(item.score ?? '—')), h('span', { style: { color: gradeColor, fontFamily: MONO, marginLeft: 3 } }, `(${item.grade}·${item.grade_label ?? ''})`)),
          h('span', { key: 'sp', style: { flex: 1 } }),
          h('span', { key: 'px', style: { fontFamily: MONO, fontSize: 12, color: C.dim } }, `现价 `, h('span', { style: { color: C.text, fontWeight: 700, fontSize: 13.5 } }, fixed(item.price)), item.change_pct !== null && item.change_pct !== undefined ? h('span', { style: { color: toneOf(item.change_pct), marginLeft: 4 } }, pct(item.change_pct)) : null, ` · 成本 ${fixed(item.cost_price, 3)} × ${item.shares} 股 · 盈亏 `, h('span', { style: { color: toneOf(item.pnl_pct), fontWeight: 700 } }, `${pct(item.pnl_pct)}（${(item.pnl_amt ?? 0) >= 0 ? '+' : ''}${money(item.pnl_amt)} 元）`)),
        ]),
        h('div', { key: 'verdict', style: { marginTop: 8, padding: '8px 10px', background: C.bg2, borderRadius: 6, borderLeft: `3px solid ${tone}`, fontSize: 13, lineHeight: 1.65, color: C.text } }, v.one_liner ?? ''),
        h('div', { key: 'trig', style: { marginTop: 6, display: 'flex', gap: 6, flexWrap: 'wrap' } }, (v.triggers ?? []).map((x, i) => h('span', { key: i, style: { fontSize: 11.5, color: C.text, background: C.accentSoft, border: `1px solid ${C.accentDim}`, borderRadius: 4, padding: '2px 7px', lineHeight: 1.6 } }, x))),
        item.strategy ? h(StrategyPanel, { key: 'strategy', strategy: item.strategy, mode: props.mode }) : null,
        h('div', { key: 'track' }, h(PriceTrack, { item })),
        h('div', { key: 'grid', style: { display: 'grid', gridTemplateColumns: 'minmax(0, 1.15fr) minmax(0, 1fr)', gap: 10, alignItems: 'start' } }, [
          h('div', { key: 'left', style: { display: 'flex', flexDirection: 'column', gap: 8 } }, [
            h('div', { key: 'quote', style: { display: 'grid', gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: '4px 8px', fontSize: 11.5, background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 6, padding: '7px 10px' } }, [
              ['今开', fixed(q.open)], ['最高', fixed(q.high)], ['最低', fixed(q.low)], ['昨收', fixed(q.prev_close)],
              ['振幅', q.amplitude !== null && q.amplitude !== undefined ? `${fixed(q.amplitude)}%` : '—'], ['量比', fixed(q.volume_ratio)], ['换手', q.turnover_rate !== null && q.turnover_rate !== undefined ? `${fixed(q.turnover_rate)}%` : '—'], ['成交额', q.amount ? yi(q.amount) : '—'],
            ].map(([k, val]) => h('div', { key: k, style: { display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 6, minWidth: 0, padding: '3px 0', borderBottom: `1px dashed ${C.border}` } }, [
              h('span', { key: 'k', style: { color: C.faint, fontSize: 11, whiteSpace: 'nowrap' } }, k),
              h('span', { key: 'v', style: { color: C.text, fontFamily: MONO, fontSize: 12, fontWeight: 600, whiteSpace: 'nowrap', textAlign: 'right' } }, String(val)),
            ]))),
            h('div', { key: 'src', style: { fontSize: 11, color: C.faint, fontFamily: MONO } }, `行情时间 ${q.quote_time || '—'} · 来源 ${q.source || '—'}${q.is_today === false ? ' · ⚠ 非当日实时（最近交易日收盘口径）' : ''} · 日K ${item.kline_date || '—'}${item.data_ok ? '' : ' · 指标不足'}`),
            h('div', { key: 'tech', style: { fontSize: 11.5, color: C.dim, fontFamily: MONO, lineHeight: 1.7 } }, `MA5 ${fixed(ind.ma5)} · MA10 ${fixed(ind.ma10)} · MA20 ${fixed(ind.ma20)} · MA60 ${fixed(ind.ma60)} · ATR ${fixed(ind.atr)} (${fixed(ind.atr_pct)}%) · 20日高/低 ${fixed(ind.high_20)}/${fixed(ind.low_20)} · 20日涨幅 ${pct(ind.ret20)}`),
            h('div', { key: 'stage', style: { fontSize: 11.5, color: C.dim, lineHeight: 1.6 } }, item.stage_text ?? ''),
            !item.strategy && item.t_ok && item.t_plan ? h('div', { key: 't', style: { fontSize: 11.5, color: C.dim, background: C.bg2, borderRadius: 6, padding: '6px 9px', lineHeight: 1.7 } }, [h('span', { key: 'l', style: { color: C.accent, fontWeight: 700 } }, '做T参考 '), h('span', { key: 'v', style: { fontFamily: MONO, color: C.text } }, `高抛 ${fixed(item.t_plan.sell_price)} / 回补 ${fixed(item.t_plan.buy_price)} · 振幅 ${fixed(item.t_plan.swing_pct)}% · 用底仓约 ${item.t_plan.t_shares} 股`)]) : null,
          ]),
          h('div', { key: 'right', style: { display: 'flex', flexDirection: 'column', gap: 8 } }, [
            h('div', { key: 'tiles', style: { display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 6, alignItems: 'stretch' } }, [
              h('div', { key: 'stop', style: { background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 6, padding: '7px 9px', minWidth: 0, display: 'flex', flexDirection: 'column', gap: 1 } }, [h('div', { key: 'l', style: { fontSize: 11, color: C.dim, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, '建议止损'), h('div', { key: 'v', style: { fontSize: 15, fontWeight: 700, fontFamily: MONO, color: C.warn, lineHeight: 1.35 } }, fixed(item.stop_loss)), h('div', { key: 's', style: { fontSize: 10.5, color: C.faint, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, `距现价 ${fixed(item.stop_distance_pct)}%`) ]),
              ...tg.map((x, i) => h('div', { key: `tp${i}`, style: { background: C.bg2, border: `1px solid ${C.border}`, borderRadius: 6, padding: '7px 9px', minWidth: 0, display: 'flex', flexDirection: 'column', gap: 1 } }, [h('div', { key: 'l', style: { fontSize: 11, color: C.dim, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }, title: `${x.label} · ${x.reduce_label}` }, `${x.label} · ${x.reduce_label}`), h('div', { key: 'v', style: { fontSize: 15, fontWeight: 700, fontFamily: MONO, color: i === 0 ? C.up : C.text, lineHeight: 1.35 } }, fixed(x.price)), h('div', { key: 's', style: { fontSize: 10.5, color: C.faint, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, `+${fixed(x.gain_pct)}% · 较成本 +${fixed(x.gain_from_cost_pct)}%`)])),
            ]),
            h('div', { key: 'adopt', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } }, [
              h('span', { key: 'cur', style: { fontSize: 11, color: C.faint } }, `台账当前：止损 ${saved.stop_loss ? fixed(saved.stop_loss) : '未设'} · 止盈 ${saved.take_profit ? fixed(saved.take_profit) : '未设'}`),
              h('div', { key: 'sp', style: { flex: 1 } }),
              h(Btn, { key: 's', disabled: busy || stopAdopted, onClick: () => onAdopt(item, 'stop'), title: '把建议止损价写入台账（只改价位，不动现金）' }, stopAdopted ? '止损已采纳' : '采纳止损'),
              h(Btn, { key: 't', disabled: busy || tpAdopted, onClick: () => onAdopt(item, 'take'), title: '把第一目标价写入台账止盈价' }, tpAdopted ? '止盈已采纳' : '采纳止盈'),
              h(Btn, { key: 'b', variant: 'primary', disabled: busy, onClick: () => onAdopt(item, 'both'), title: '把建议止损价与第一目标价写入台账' }, busy ? '写入中…' : '全部采纳到台账'),
            ]),
          ]),
        ]),
        h('div', { key: 'more', style: { display: 'flex', alignItems: 'center', gap: 8, marginTop: 8 } }, [
          h('button', { type: 'button', onClick: () => setOpen((x) => !x), style: { border: `1px solid ${C.border}`, background: C.bg2, color: C.dim, borderRadius: 4, fontSize: 11, padding: '2px 8px', cursor: 'pointer' } }, open ? '收起评分与依据 ▲' : '展开五维评分、依据与风险 ▼'),
          item.kline_warning ? h('span', { style: { fontSize: 11, color: C.warn } }, `⚠ ${item.kline_warning}`) : null,
        ]),
        open ? h('div', { key: 'detail', style: { marginTop: 8, display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1.3fr)', gap: 12, alignItems: 'start' } }, [
          h('div', { key: 'scores', style: { display: 'flex', flexDirection: 'column', gap: 6 } }, [
            ...scoreRows.map(([label, val, max]) => h('div', { key: label, style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: 11.5 } }, [
              h('span', { key: 'l', style: { width: 62, color: C.dim, flexShrink: 0 } }, label),
              h('div', { key: 'b', style: { flex: 1, display: 'flex' } }, h(Bar, { value: ((num(val) ?? 0) / max) * 100, color: (num(val) ?? 0) / max >= 0.6 ? C.accent : C.warn })),
              h('span', { key: 'v', style: { width: 46, textAlign: 'right', fontFamily: MONO, color: C.text } }, `${val ?? 0}/${max}`),
            ])),
            h('div', { key: 'avg', style: { fontSize: 11, color: C.faint, lineHeight: 1.7, marginTop: 2 } }, `评分口径：趋势（均线位置/排列）30 · 量价动能（${'盘中看涨跌幅/量比/换手/日内位置；收盘看 5/20 日涨幅/20 日量比'}）20 · 相对强度（${'盘中相对上证；收盘 20 日涨幅'}）15 · 风险收益（计划加权盈亏比，按 30/40/30 减仓加权三档目标）20 · 持仓盈亏与纪律 15`),
          ]),
          h('div', { key: 'why', style: { display: 'flex', flexDirection: 'column', gap: 6 } }, [
            h('div', { key: 'r', style: { display: 'flex', flexDirection: 'column', gap: 3 } }, [
              h('div', { key: 't', style: { fontSize: 11.5, fontWeight: 700, color: C.accent } }, '依据'),
              ...(item.reasons ?? []).map((x, i) => h('div', { key: i, style: { fontSize: 11.5, color: C.text, lineHeight: 1.6, paddingLeft: 8, borderLeft: `2px solid ${C.accentDim}` } }, x)),
            ]),
            h('div', { key: 'k', style: { display: 'flex', flexDirection: 'column', gap: 3 } }, [
              h('div', { key: 't', style: { fontSize: 11.5, fontWeight: 700, color: C.warn } }, '风险提示'),
              ...(item.risks ?? []).map((x, i) => h('div', { key: i, style: { fontSize: 11.5, color: C.dim, lineHeight: 1.6, paddingLeft: 8, borderLeft: '2px solid rgba(245,165,36,0.45)' } }, x)),
            ]),
          ]),
        ]) : null,
      ])
    }

    /** 持仓分析 tab: real holdings only; intraday vs close modes; auto refresh. */
    function AnalysisView(props) {
      const { t, dash, onReload } = props
      const positions = Array.isArray(dash?.real_portfolio?.positions) ? dash.real_portfolio.positions : []
      const [mode, setMode] = React.useState('auto')
      const [auto, setAuto] = React.useState(true)
      const [data, setData] = React.useState(null)
      const [status, setStatus] = React.useState('loading')
      const [error, setError] = React.useState(null)
      const [adopting, setAdopting] = React.useState(null)
      const [notice, setNotice] = React.useState(null)
      const [expanded, setExpanded] = React.useState(true)
      const seq = React.useRef(0)
      const load = React.useCallback(async (m) => {
        const ticket = ++seq.current
        setStatus((prev) => (prev === 'ready' ? 'refreshing' : 'loading'))
        setError(null)
        try {
          const r = await request('analysis', { mode: m ?? 'auto' }, { timeoutMs: 90000 })
          if (ticket !== seq.current) return
          setData(r); setStatus('ready')
        } catch (e) {
          if (ticket !== seq.current) return
          setError(e?.message ?? String(e)); setStatus('error')
        }
      }, [])
      React.useEffect(() => { load(mode) }, [load, mode, dash?.real_portfolio?.updated_at])
      // auto refresh: 30s while the page is visible and auto is on; only when there are holdings.
      React.useEffect(() => {
        if (!auto || positions.length === 0) return undefined
        const timer = window.setInterval(() => { if (document.visibilityState === 'visible') load(mode) }, 30000)
        return () => window.clearInterval(timer)
      }, [auto, mode, load, positions.length])
      const adopt = async (item, which) => {
        if (!item?.code) return
        setAdopting(item.code); setNotice(null)
        try {
          const tp1 = item.take_profit_targets?.[0]?.price
          const body = { code: item.code }
          if (which === 'stop' || which === 'both') body.stop_loss = item.stop_loss
          if (which === 'take' || which === 'both') body.take_profit = tp1
          await request('real/update', body, { timeoutMs: 15000 })
          const parts = []
          if (body.stop_loss !== undefined) parts.push(`止损 ${fixed(body.stop_loss)}`)
          if (body.take_profit !== undefined) parts.push(`止盈 ${fixed(body.take_profit)}`)
          setNotice({ tone: 'ok', text: `已采纳 ${item.name || ''} ${item.code}：${parts.join('、')} 已写入真实持仓台账（仅记录价位，不自动下单）` })
          await onReload?.()
          load(mode)
        } catch (e) { setNotice({ tone: 'error', text: `采纳失败：${e?.message ?? String(e)}` }) } finally { setAdopting(null) }
      }
      const phase = data?.phase ?? {}
      const ov = data?.overview ?? {}
      const mkt = data?.market ?? {}
      const stale = data?.quote_stale === true
      const quoteTime = data?.items?.find((x) => x?.quote?.quote_time)?.quote?.quote_time || '—'
      const modeLabel = data?.mode_label ?? (mode === 'auto' ? '自动' : mode === 'intraday' ? '盘中实时' : '收盘综合')
      const modeNote = data?.mode === 'intraday' ? '盘中口径：看当日涨跌/量比/换手/日内位置/相对上证，给当日可执行动作' : '收盘口径：看均线结构/趋势阶段/量价/20 日强度，给持仓管理与次日预案'
      const tabBtn = (id, label) => h('button', { key: id, type: 'button', onClick: () => setMode(id), style: { border: `1px solid ${mode === id ? C.accent : C.border}`, background: mode === id ? C.accentSoft : C.bg2, color: mode === id ? C.accent : C.dim, borderRadius: 5, fontSize: 12, fontWeight: mode === id ? 700 : 500, padding: '4px 10px', cursor: 'pointer' } }, label)
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } }, [
        notice ? h('div', { key: 'notice', style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: notice.tone === 'error' ? C.up : C.accent, background: notice.tone === 'error' ? 'rgba(239,95,107,0.08)' : C.accentSoft, border: `1px solid ${notice.tone === 'error' ? 'rgba(239,95,107,0.3)' : C.accentDim}`, borderRadius: 6, padding: '6px 10px' } }, [h('span', { key: 't' }, notice.text), h('button', { key: 'x', type: 'button', onClick: () => setNotice(null), style: { marginLeft: 'auto', border: 'none', background: 'transparent', color: C.dim, cursor: 'pointer', fontSize: 14 } }, '×')]) : null,
        h(Panel, { key: 'bar', style: { padding: '10px 12px' } }, [
          h('div', { key: 'row1', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } }, [
            h('span', { key: 't', style: { fontSize: 13, fontWeight: 700, color: C.accent } }, '✦ 持仓分析'),
            h(Badge, { key: 'src', color: C.accent }, '仅分析真实持仓'),
            h('span', { key: 'cnt', style: { fontSize: 11.5, color: C.dim } }, `持仓 ${positions.length} 只`),
            h('div', { key: 'sp1', style: { width: 8 } }),
            tabBtn('auto', '自动'), tabBtn('intraday', '盘中实时'), tabBtn('close', '收盘综合'),
            h(Badge, { key: 'mode', color: data?.mode === 'intraday' ? C.accent : C.dim }, `${modeLabel} · ${phase.label ?? '—'} ${phase.time ?? ''}`),
            stale ? h(Badge, { key: 'stale', color: C.warn }, '非当日实时 · 收盘口径') : null,
            h('div', { key: 'sp', style: { flex: 1 } }),
            h('label', { key: 'auto', title: '盘中每 30 秒自动刷新行情与分析', style: { display: 'flex', alignItems: 'center', gap: 4, fontSize: 11.5, color: C.dim, cursor: 'pointer' } }, [h('input', { key: 'c', type: 'checkbox', checked: auto, onChange: (e) => setAuto(e.target.checked) }), '自动刷新 30s']),
            h(Btn, { key: 'rf', variant: 'primary', disabled: status === 'loading' || status === 'refreshing' || positions.length === 0, onClick: () => load(mode), title: '重新拉取实时行情并分析' }, status === 'loading' || status === 'refreshing' ? '分析中…' : '↻ 重新分析'),
          ]),
          h('div', { key: 'row2', style: { marginTop: 6, fontSize: 11, color: C.faint, lineHeight: 1.6 } }, `${modeNote} · 行情时间 ${quoteTime} · 生成于 ${String(data?.generated_at ?? '').replace('T', ' ').slice(0, 19)}`),
        ]),
        positions.length === 0 ? h(Notice, { key: 'empty', title: '暂无真实持仓可分析', body: '请先到「持仓」页添加真实持仓（或从追踪池加入），这里只分析你真实持有的股票，不分析追踪池与候选股。' }) : null,
        error && !data ? h(Notice, { key: 'err', error: true, title: '持仓分析失败', body: error, onRetry: () => load(mode) }) : null,
        !data && !error && positions.length > 0 ? h(Panel, { key: 'sk' }, [h('div', { key: 't', style: { fontSize: 12, color: C.dim, marginBottom: 8 } }, '正在拉取实时行情与日K指标，生成持仓分析…'), h(Skeleton, { key: 's', rows: 6 })]) : null,
        data ? h('div', { key: 'cards', style: { display: 'flex', gap: 10, flexWrap: 'wrap' } }, [
          h(Card, { key: 'mv', label: '持仓市值', value: `${money(ov.market_value)} 元`, color: C.text, sub: `成本 ${money(ov.cost_value)} 元 · 现金 ${money(ov.cash)} 元` }),
          h(Card, { key: 'pnl', label: '浮动盈亏', value: `${(ov.pnl ?? 0) >= 0 ? '+' : ''}${money(ov.pnl)} 元`, color: toneOf(ov.pnl), sub: `持仓收益率 ${pct(ov.pnl_pct)} · 总资产 ${money(ov.total_assets)} 元` }),
          h(Card, { key: 'pos', label: '仓位占比', value: `${fixed(ov.position_pct)}%`, color: C.accent, accent: true, sub: `仓位 ${ov.position_pct ?? 0}% · 盈 ${ov.winners ?? 0} / 亏 ${ov.losers ?? 0}` }),
          h(Card, { key: 'score', label: '平均综合评分', value: ov.avg_score !== null && ov.avg_score !== undefined ? fixed(ov.avg_score, 1) : '—', color: C.accent, sub: `最高 ${ov.best ? `${ov.best.name} ${pct(ov.best.pnl_pct)}` : '—'} · 最低 ${ov.worst ? `${ov.worst.name} ${pct(ov.worst.pnl_pct)}` : '—'}` }),
        ]) : null,
        data ? h(Panel, { key: 'mkt', style: { padding: '8px 12px', display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', fontSize: 12 } }, [
          h('span', { key: 'l', style: { color: C.faint, fontSize: 11 } }, '市场环境'),
          h('span', { key: 'v', style: { color: mkt.allow_new_positions ? C.accent : C.warn, fontWeight: 700 } }, mkt.label ?? '—'),
          h('span', { key: 's', style: { color: C.dim, fontFamily: MONO } }, mkt.score !== null && mkt.score !== undefined ? `评分 ${fixed(mkt.score, 1)}` : ''),
          h('span', { key: 'a', style: { color: mkt.allow_new_positions ? C.accent : C.warn } }, mkt.allow_new_positions ? '允许新开仓' : '禁止新开仓 · 仅做持仓管理'),
          h('span', { key: 'h', style: { color: C.faint, fontSize: 11, marginLeft: 'auto' } }, `${mkt.headline ?? ''}${mkt.as_of ? ' · ' + mkt.as_of : ''}`),
        ]) : null,
        data && (data.alerts ?? []).length > 0 ? h(Panel, { key: 'alerts', style: { padding: '9px 12px' } }, [
          h('div', { key: 't', style: { fontSize: 12, fontWeight: 700, marginBottom: 5 } }, `组合风险提示（${data.alerts.length} 条）`),
          h('div', { key: 'l', style: { display: 'flex', flexDirection: 'column', gap: 4 } }, data.alerts.map((a, i) => h('div', { key: i, style: { fontSize: 12, color: a.level === 'danger' ? C.up : a.level === 'warn' ? C.warn : C.dim, lineHeight: 1.6, paddingLeft: 8, borderLeft: `2px solid ${a.level === 'danger' ? C.up : a.level === 'warn' ? C.warn : C.border}` } }, a.text))),
        ]) : null,
        data && (data.action_list ?? []).length > 0 ? h(Panel, { key: 'plan', style: { padding: '9px 12px' } }, [
          h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6, flexWrap: 'wrap' } }, [
            h('span', { key: 't', style: { fontSize: 12.5, fontWeight: 700 } }, `今日操作清单（按优先级）`),
            ...Object.entries(data.action_counts ?? {}).map(([lbl, n]) => { const tone = (data.action_list.find((x) => x.action_label === lbl)?.tone) ?? 'dim'; return h(Badge, { key: lbl, color: ANALYSIS_TONE[tone] ?? C.dim }, `${lbl} ${n}`) }),
          ]),
          h('div', { key: 'tbl', style: { overflow: 'auto' } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
            h('thead', { key: 'h' }, h('tr', {}, ['优先级', '股票', '操作意见', '综合评分', '现价', '盈亏', '建议止损', '一句话结论'].map((c, i) => h('th', { key: c, style: { textAlign: i >= 3 && i <= 6 ? 'right' : 'left', padding: '5px 6px', color: C.faint, fontWeight: 600, fontSize: 11, borderBottom: `1px solid ${C.borderStrong}`, whiteSpace: 'nowrap', background: C.bg2 } }, c)))),
            h('tbody', { key: 'b' }, data.action_list.map((x, i) => h('tr', { key: x.code, style: { boxShadow: `inset 3px 0 0 ${ANALYSIS_TONE[x.tone] ?? C.dim}` } }, [
              h('td', { key: 'i', style: td(C.faint) }, String(i + 1)), h('td', { key: 'n', style: td() }, [h('span', { key: 'c', style: { fontFamily: MONO, color: C.accent, marginRight: 6 } }, x.code), x.name]),
              h('td', { key: 'a', style: td() }, h('div', { style: { display: 'flex', gap: 4, flexWrap: 'wrap' } }, [
              h(Badge, { key: 'main', color: ANALYSIS_TONE[x.tone] ?? C.dim }, x.action_label),
              ...(x.badges ?? []).filter((b) => !b.startsWith('不可')).map((b, j) => h(Badge, { key: `s${j}`, color: b.includes('清仓') ? C.up : b.includes('减仓') ? C.warn : C.accent }, b)),
            ])),
              h('td', { key: 's', style: { ...td(C.text, 'right'), fontFamily: MONO } }, `${x.score ?? '—'} (${x.grade ?? '—'})`),
              h('td', { key: 'p', style: { ...td(C.text, 'right'), fontFamily: MONO } }, fixed(x.price)), h('td', { key: 'pn', style: { ...td(toneOf(x.pnl_pct), 'right'), fontFamily: MONO } }, pct(x.pnl_pct)),
              h('td', { key: 'sl', style: { ...td(C.warn, 'right'), fontFamily: MONO } }, fixed(x.stop_loss)),
              h('td', { key: 'ol', style: { ...td(C.dim), whiteSpace: 'normal', lineHeight: 1.55, maxWidth: 460 } }, x.one_liner),
            ]))),
          ])),
        ]) : null,
        data && (data.items ?? []).length > 0 ? h('div', { key: 'items', style: { display: 'flex', flexDirection: 'column', gap: 10 } }, [
          h('div', { key: 'h', style: { display: 'flex', alignItems: 'center', gap: 8 } }, [
            h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, `逐股分析（${data.items.length} 只）`),
            h('span', { key: 'h', style: { fontSize: 11, color: C.faint } }, '每只持仓给出操作意见、触发条件、建议止损/三档止盈、五维评分与依据；可把建议价位采纳到真实持仓台账'),
          ]),
          ...data.items.map((item) => h(AnalysisCard, { key: item.code, item, onAdopt: adopt, adopting, mode: data.mode })),
        ]) : null,
        data ? h('div', { key: 'disc', style: { fontSize: 11, color: C.faint, lineHeight: 1.65 } }, `⚠ ${data.disclaimer ?? ''} 盘中模式基于实时行情快照（行情时间 ${quoteTime}），收盘模式基于最近交易日收盘数据；盘中自动刷新间隔 30 秒，页面不可见时暂停。`) : null,
      ])
    }

    /** Minimal SVG line chart for equity curves; pure accent line on navy panel. */
    function EquityChart(props) {
      const { points, height = 160 } = props
      const pts = (points ?? []).filter((p) => num(p.equity) !== null)
      if (pts.length === 0) return null
      const W = 600, H = height, padL = 48, padR = 10, padT = 8, padB = 18
      const vals = pts.map((p) => p.equity)
      let min = Math.min(...vals), max = Math.max(...vals)
      if (max - min < 1e-9) { max += 1; min -= 1 }
      const span = max - min
      min -= span * 0.08; max += span * 0.08
      const x = (i) => padL + (pts.length === 1 ? (W - padL - padR) / 2 : (i / (pts.length - 1)) * (W - padL - padR))
      const y = (v) => padT + (1 - (v - min) / (max - min)) * (H - padT - padB)
      const line = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(p.equity).toFixed(1)}`).join(' ')
      const area = `${line} L${x(pts.length - 1).toFixed(1)},${H - padB} L${x(0).toFixed(1)},${H - padB} Z`
      const gridVals = [max, (max + min) / 2, min]
      const last = pts[pts.length - 1]
      const up = last.equity >= pts[0].equity
      const color = up ? C.accent : C.warn
      return h('svg', { viewBox: `0 0 ${W} ${H}`, width: '100%', height: H, preserveAspectRatio: 'none', style: { display: 'block' } }, [
        h('defs', { key: 'd' }, h('linearGradient', { id: 'sp-eq-grad', x1: '0', y1: '0', x2: '0', y2: '1' }, [
          h('stop', { key: 's1', offset: '0', stopColor: color, stopOpacity: '0.28' }), h('stop', { key: 's2', offset: '1', stopColor: color, stopOpacity: '0' }),
        ])),
        ...gridVals.map((v, i) => h('g', { key: `g${i}` }, [
          h('line', { key: 'l', x1: padL, x2: W - padR, y1: y(v), y2: y(v), stroke: C.border, strokeDasharray: '3 4', strokeWidth: 1 }),
          h('text', { key: 't', x: padL - 6, y: y(v) + 3, fill: C.faint, fontSize: 9, textAnchor: 'end', fontFamily: 'monospace' }, money(v, 0)),
        ])),
        pts.length > 1 ? h('path', { key: 'a', d: area, fill: 'url(#sp-eq-grad)' }) : null,
        pts.length > 1 ? h('path', { key: 'p', d: line, fill: 'none', stroke: color, strokeWidth: 1.8, strokeLinejoin: 'round', strokeLinecap: 'round' }) : null,
        h('circle', { key: 'dot', cx: x(pts.length - 1), cy: y(last.equity), r: 3, fill: color }),
        h('text', { key: 'x0', x: x(0), y: H - 4, fill: C.faint, fontSize: 9, textAnchor: 'start', fontFamily: 'monospace' }, String(pts[0].date ?? '').slice(0, 10)),
        h('text', { key: 'x1', x: x(pts.length - 1), y: H - 4, fill: C.faint, fontSize: 9, textAnchor: 'end', fontFamily: 'monospace' }, String(last.date ?? '').slice(0, 10)),
      ])
    }
    /* --------------------------------------------------------------- reports */
    /** Tiny markdown renderer for the generated reports: headings, tables, lists, quotes. */
    function renderMarkdown(text) {
      const lines = String(text ?? '').replace(/\r\n/g, '\n').split('\n')
      const out = []
      let i = 0
      let key = 0
      const inline = (s) => s.replace(/\*\*(.+?)\*\*/g, '§B§$1§/B§').split('§B§')
      const rich = (s) => inline(s).map((part, j) => part.startsWith('B§') || part.includes('§/B§')
        ? part.split('§/B§').map((p, k) => h('strong', { key: `${j}-${k}`, style: { color: C.text, fontWeight: 700 } }, p))
        : h(React.Fragment, { key: j }, part))
      while (i < lines.length) {
        const line = lines[i]
        if (/^\s*\|/.test(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
          const parseRow = (l) => l.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim())
          const head = parseRow(line)
          const rows = []
          i += 2
          while (i < lines.length && /^\s*\|/.test(lines[i])) { rows.push(parseRow(lines[i])); i += 1 }
          out.push(h('div', { key: `t${key++}`, style: { overflow: 'auto', margin: '6px 0' } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
            h('thead', { key: 'h' }, h('tr', {}, head.map((c, j) => h('th', { key: j, style: { textAlign: 'left', padding: '5px 7px', color: C.dim, fontWeight: 600, borderBottom: `1px solid ${C.borderStrong}`, whiteSpace: 'nowrap' } }, rich(c))))),
            h('tbody', { key: 'b' }, rows.map((r, ri) => h('tr', { key: ri }, r.map((c, j) => h('td', { key: j, style: { padding: '5px 7px', color: C.text, borderBottom: `1px solid ${C.border}`, verticalAlign: 'top' } }, rich(c)))))),
          ])))
          continue
        }
        const heading = line.match(/^(#{1,4})\s+(.*)$/)
        if (heading) {
          const lvl = heading[1].length
          out.push(h('div', { key: `h${key++}`, style: { fontSize: lvl <= 1 ? 17 : lvl === 2 ? 15 : 13.5, fontWeight: 700, color: lvl <= 2 ? C.accent : C.text, margin: lvl <= 2 ? '14px 0 6px' : '10px 0 4px', paddingBottom: lvl <= 2 ? 4 : 0, borderBottom: lvl === 2 ? `1px solid ${C.border}` : 'none' } }, rich(heading[2])))
          i += 1
          continue
        }
        const li = line.match(/^\s*[-*]\s+(.*)$/)
        if (li) {
          out.push(h('div', { key: `l${key++}`, style: { display: 'flex', gap: 7, fontSize: 12.5, lineHeight: 1.7, color: C.text, paddingLeft: 4 } }, [h('span', { key: 'd', style: { color: C.accent } }, '•'), h('span', { key: 't' }, rich(li[1]))]))
          i += 1
          continue
        }
        if (/^\s*>\s?/.test(line)) {
          out.push(h('div', { key: `q${key++}`, style: { fontSize: 12, color: C.dim, padding: '6px 10px', borderLeft: `2px solid ${C.accentDim}`, background: C.bg2, borderRadius: 4, margin: '6px 0', lineHeight: 1.65 } }, rich(line.replace(/^\s*>\s?/, ''))))
          i += 1
          continue
        }
        if (/^\s*---+\s*$/.test(line)) { out.push(h('hr', { key: `r${key++}`, style: { border: 'none', borderTop: `1px solid ${C.border}`, margin: '10px 0' } })); i += 1; continue }
        if (line.trim() === '') { i += 1; continue }
        out.push(h('div', { key: `p${key++}`, style: { fontSize: 12.5, color: C.text, lineHeight: 1.7, margin: '3px 0' } }, rich(line)))
        i += 1
      }
      return out
    }

    function ReportsView(props) {
      const { t, dash, reportName, reportData, reportStatus, onSelectReport } = props
      const inv = props.inventory
      const reports = inv
        ? [...(inv.reports ?? []), ...(inv.alerts ?? []), ...(inv.backtest ?? [])]
        : (Array.isArray(dash?.reports) ? dash.reports : [])
      const groups = [
        ['plan', '选股计划报告', reports.filter((n) => n.startsWith('daily_plan_'))],
        ['track', '盘后追踪复盘', reports.filter((n) => n.startsWith('daily_track_'))],
        ['alerts', '告警 JSON', reports.filter((n) => n.startsWith('alerts_'))],
        ['backtest', '回测报告', reports.filter((n) => n.startsWith('backtest_'))],
        ['other', '其它导出', reports.filter((n) => !n.startsWith('daily_plan_') && !n.startsWith('daily_track_') && !n.startsWith('alerts_') && !n.startsWith('backtest_'))],
      ]
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } }, [
        h(Panel, { key: 'bar' }, [
          h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 } }, [
            h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, '复盘报告'),
            h('span', { key: 'h', style: { fontSize: 11, color: C.faint } }, `共 ${reports.length} 份 · 来自 data/exports/reports`),
          ]),
          reports.length === 0 ? h('div', { key: 'e', style: { fontSize: 12, color: C.faint } }, '还没有导出报告；运行「开始选股」或「盘后追踪」后会生成 daily_plan / daily_track 报告。')
            : h('div', { key: 'groups', style: { display: 'flex', gap: 14, flexWrap: 'wrap' } }, groups.filter(([, , list]) => list.length > 0).map(([g, label, list]) => h('div', { key: g, style: { display: 'flex', flexDirection: 'column', gap: 4 } }, [
                h('span', { key: 'l', style: { fontSize: 11, color: C.dim } }, label),
                h('div', { key: 'b', style: { display: 'flex', gap: 4, flexWrap: 'wrap' } }, list.map((name) => {
                  const label = name.startsWith('backtest_latest') ? `最新报告 ${name.split('.').pop().toUpperCase()}` : name.replace(/^daily_/, '').replace(/^alerts_/, 'alerts ').replace(/\.(md|json|csv)$/, '')
                  return h(Btn, { key: name, onClick: () => onSelectReport(name), style: { fontSize: 11, padding: '3px 8px', ...(reportName === name ? { borderColor: C.accent, color: C.accent, background: C.accentSoft } : {}) } }, label)
                })),
              ]))),
        ]),
        h(Panel, { key: 'doc' }, [
          reportStatus === 'loading' ? h('div', { key: 'l', style: { fontSize: 12, color: C.dim } }, '正在读取报告…') : null,
          reportStatus === 'error' ? h(Notice, { key: 'e', error: true, title: '读取报告失败', body: reportData?.error ?? '未知错误' }) : null,
          reportStatus === 'ready' && reportData?.content ? h('div', { key: 'md', style: { display: 'flex', flexDirection: 'column', gap: 2 } }, renderMarkdown(reportData.content)) : null,
          !reportName ? h('div', { key: 'none', style: { fontSize: 12, color: C.faint } }, '请选择上方任意一份报告查看。') : null,
        ]),
      ])
    }
    /* -------------------------------------------------------------- backtest */
    function BacktestView(props) {
      const bt = props.dash?.backtest ?? null
      if (!bt) return h(Notice, { title: '暂无回测结果', body: '尚未找到 data/exports/backtest/backtest_latest.json；可先用原项目命令行运行 backtest.py 生成。' })
      const picked = props.picked ?? 'C'
      const setPicked = props.onPick ?? (() => {})
      const keys = Object.keys(bt.strategies ?? {})
      // Guard against a picked key that is not present (e.g. strategy set changed).
      const effective = keys.includes(picked) ? picked : (keys[0] ?? null)
      const cur = effective ? bt.strategies?.[effective] : null
      const uni = bt.universe ?? {}
      const curve = (cur?.equity_curve ?? []).map((p) => ({ date: p.date, equity: p.equity }))
      const forward = cur?.forward ?? {}
      const buckets = cur?.score_buckets ?? {}
      const bucketKeys = Object.keys(buckets)
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } }, [
        h(Panel, { key: 'head' }, [
          h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 6 } }, [
            h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, '历史回测 · 四策略对照'),
            h('span', { key: 'u', style: { fontSize: 12, color: C.dim } }, `样本 ${uni.stocks ?? '—'} 只 · ${uni.trading_days ?? '—'} 个交易日 · ${uni.start ?? '—'} ~ ${uni.end ?? '—'} · 最长持有 ${bt.max_hold_days ?? '—'} 日`),
            h('span', { key: 'c', style: { marginLeft: 'auto', fontSize: 11, color: C.faint } }, `生成于 ${String(bt.created_at ?? '').replace('T', ' ').slice(0, 16)}`),
          ]),
          h('div', { key: 'warn', style: { fontSize: 12, color: C.warn, background: 'rgba(245,165,36,0.07)', border: '1px solid rgba(245,165,36,0.28)', borderRadius: 6, padding: '6px 9px', lineHeight: 1.6 } }, '诚实结论：本次小样本、该市场区间内四套策略均为负收益（D 回踩相对最好），没有任何一套已被证明具有稳定正收益；评分越高短期表现反而越差。仅作研发对照，不构成实盘盈利预期。'),
        ]),
        h(Panel, { key: 'tbl' }, [
          h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, '策略指标总览（点击一行切换下方曲线）'),
          h('div', { key: 'wrap', style: { overflow: 'auto' } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
            h('thead', { key: 'h' }, h('tr', {}, ['策略', '平仓笔数', '胜率', '平均盈利', '平均亏损', '盈亏比', '盈利因子', '总收益', '年化', '最大回撤', '交易费用', '期末权益'].map((c, i) => h('th', { key: c, style: { textAlign: i === 0 ? 'left' : 'right', padding: '5px 6px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap' } }, c)))),
            h('tbody', { key: 'b' }, keys.map((k) => {
              const m = bt.strategies[k].metrics ?? {}
              const active = k === effective
              return h('tr', { key: k, onClick: () => setPicked(k), ...rowProps(() => setPicked(k)), style: { cursor: 'pointer', background: active ? C.accentSoft : 'transparent' } }, [
                h('td', { key: 'l', style: td(active ? C.accent : C.text, 'left') }, bt.strategies[k].label ?? k), h('td', { key: 'n', style: td(C.text, 'right') }, String(m.trades_closed ?? '—')),
                h('td', { key: 'w', style: td(C.text, 'right') }, `${fixed(m.win_rate_pct, 2)}%`), h('td', { key: 'aw', style: td(C.up, 'right') }, money(m.avg_win)),
                h('td', { key: 'al', style: td(C.down, 'right') }, money(m.avg_loss)), h('td', { key: 'p', style: td(C.text, 'right') }, fixed(m.payoff_ratio, 2)),
                h('td', { key: 'pf', style: td(C.text, 'right') }, fixed(m.profit_factor, 2)), h('td', { key: 'tr', style: td(toneOf(m.total_return_pct), 'right') }, pct(m.total_return_pct)),
                h('td', { key: 'an', style: td(toneOf(m.annualized_return_pct), 'right') }, pct(m.annualized_return_pct)), h('td', { key: 'dd', style: td(C.warn, 'right') }, pct(m.max_drawdown_pct, 2, false)),
                h('td', { key: 'fee', style: td(C.dim, 'right') }, money(m.total_fees)), h('td', { key: 'eq', style: td(C.text, 'right') }, money(m.final_equity)),
              ])
            })),
          ])),
        ]),
        h('div', { key: 'row', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 12, alignItems: 'start' } }, [
          h(Panel, { key: 'curve' }, [
            h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, `${cur?.label ?? ''} · 权益曲线`),
            h(EquityChart, { key: 'c', points: curve, height: 190 }),
          ]),
          h(Panel, { key: 'folds' }, [
            h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, '时间顺序滚动验证（3 折）'),
            h('table', { key: 'tbl', style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
              h('thead', { key: 'h' }, h('tr', {}, ['折', '区间', ...keys.map((k) => `策略${k}`)].map((c, i) => h('th', { key: c, style: { textAlign: i === 0 ? 'left' : (i === 1 ? 'left' : 'right'), padding: '4px 6px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap' } }, c)))),
              h('tbody', { key: 'b' }, (bt.folds ?? []).map((f) => h('tr', { key: f.fold }, [
                h('td', { key: 'f', style: td(C.faint) }, String(f.fold)), h('td', { key: 'r', style: td(C.dim) }, `${f.start} ~ ${f.end}`),
                ...keys.map((k) => { const m = f.strategies?.[k]?.metrics ?? {}; return h('td', { key: k, style: td(toneOf(m.total_return_pct), 'right') }, pct(m.total_return_pct)) }),
              ]))),
            ]),
            h('div', { key: 'note', style: { fontSize: 11, color: C.faint, marginTop: 8, lineHeight: 1.65 } }, '样本外验证以时间顺序滚动窗口进行，禁止使用未来数据；已知偏差：免费接口无法还原历史 ST/退市/停牌状态与当时全市场股票池，存在幸存者偏差与样本期偏差。成交假设：T 日收盘出信号、T+1 开盘买入（涨停/高开超追高上限不买），含佣金、印花税、过户费与滑点。'),
          ]),
        ]),
        h('div', { key: 'row2', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 12, alignItems: 'start' } }, [
          h(Panel, { key: 'fwd' }, [
            h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, '信号前向收益'),
            h('table', { key: 'tbl', style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
              h('thead', { key: 'h' }, h('tr', {}, ['周期', '样本数', '平均收益', '中位数', '胜率', 't 值', '相对基准超额'].map((c, i) => h('th', { key: c, style: { textAlign: i === 0 ? 'left' : 'right', padding: '4px 6px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap' } }, c)))),
              h('tbody', { key: 'b' }, ['5d', '10d', '20d'].map((hkey) => {
                const f = forward[hkey] ?? {}
                return h('tr', { key: hkey }, [
                  h('td', { key: 'k', style: td(C.accent) }, hkey), h('td', { key: 'n', style: td(C.text, 'right') }, String(f.n ?? '—')),
                  h('td', { key: 'm', style: td(toneOf(f.mean_pct), 'right') }, pct(f.mean_pct)), h('td', { key: 'md', style: td(C.dim, 'right') }, pct(f.median_pct)),
                  h('td', { key: 'w', style: td(C.text, 'right') }, f.win_rate_pct === undefined || f.win_rate_pct === null ? '—' : `${fixed(f.win_rate_pct, 1)}%`),
                  h('td', { key: 't', style: td(C.dim, 'right') }, fixed(f.t_stat, 2)), h('td', { key: 'e', style: td(toneOf(f.mean_excess_vs_benchmark_pct), 'right') }, pct(f.mean_excess_vs_benchmark_pct)),
                ])
              })),
            ]),
          ]),
          h(Panel, { key: 'bucket' }, [
            h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, '评分分组前向收益（5 日 / 10 日 / 20 日平均）'),
            h('table', { key: 'tbl', style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
              h('thead', { key: 'h' }, h('tr', {}, ['评分分组', '样本数', '5 日', '10 日', '20 日'].map((c, i) => h('th', { key: c, style: { textAlign: i === 0 ? 'left' : 'right', padding: '4px 6px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap' } }, c)))),
              h('tbody', { key: 'b' }, bucketKeys.map((bk) => {
                const b = buckets[bk] ?? {}
                return h('tr', { key: bk }, [
                  h('td', { key: 'k', style: td(C.accent) }, bk), h('td', { key: 'n', style: td(C.text, 'right') }, String(b.n ?? '—')),
                  ...['5d', '10d', '20d'].map((hkey) => { const x = b[hkey] ?? {}; return h('td', { key: hkey, style: td(x.n ? toneOf(x.mean_pct) : C.faint, 'right') }, x.n ? pct(x.mean_pct) : '—') }),
                ])
              })),
            ]),
          ]),
        ]),
      ])
    }
    /* ---------------------------------------------------------------- regime */
    function RegimeView(props) {
      const { t, regime } = props
      const data = regime?.data
      const market = data?.market ?? {}
      const inds = Array.isArray(data?.industries) ? data.industries : []
      const breadth = market.breadth ?? {}
      const mainline = data?.mainline_industries ?? []
      if (regime?.status === 'error') return h(Notice, { error: true, title: '实时市场环境获取失败', body: regime.error ?? '未知错误', onRetry: regime.reload })
      if (!data) return h(Notice, { title: regime?.status === 'refreshing' ? '正在刷新市场环境…' : '正在计算实时市场环境（联网取行情，约 10–40 秒）…', body: '' })
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } }, [
        h('div', { key: 'cards', style: { display: 'flex', gap: 10, flexWrap: 'wrap' } }, [
          h(Card, { key: 'r', label: '市场环境（实时）', value: regimeWord(market.regime, t), color: market.allow_long ? C.accent : C.warn, small: true, sub: `原始标签 ${market.regime ?? '—'} · 数据质量 ${market.quality ?? '—'}` }),
          h(Card, { key: 's', label: '市场评分', value: fixed(market.score, 1), color: C.accent, sub: `允许做多：${market.allow_long ? '是' : '否'}` }),
          h(Card, { key: 'c', label: '指数趋势一致性', value: market.trend_consistency === null || market.trend_consistency === undefined ? '—' : `${fixed(market.trend_consistency * 100, 0)}%`, sub: '样本指数站上 MA20 的比例' }),
          h(Card, { key: 'b', label: '涨跌家数', value: `${breadth.up ?? '—'} / ${breadth.down ?? '—'}`, sub: `涨停 ${breadth.limit_up ?? '—'} · 跌停 ${breadth.limit_down ?? '—'} · 涨跌比 ${fixed(breadth.advance_decline_ratio, 2)}` }),
          h(Card, { key: 'a', label: '两市成交额（约）', value: `${fixed(breadth.total_amount_yi, 0)} 亿`, sub: `上涨占比 ${fixed((num(breadth.up_ratio) ?? 0) * 100, 1)}% · ${breadth.total_stocks ?? '—'} 只` }),
        ]),
        h(Panel, { key: 'sum' }, [
          h('div', { key: 's', style: { fontSize: 13, fontWeight: 700, marginBottom: 4 } }, '结论'),
          h('div', { key: 't', style: { fontSize: 12.5, color: C.text, lineHeight: 1.7 } }, market.summary ?? '—'),
          (market.block_reasons ?? []).length > 0 ? h('div', { key: 'b', style: { fontSize: 12, color: C.warn, marginTop: 4 } }, `限制：${market.block_reasons.join('；')} → 今日禁止新开仓，仅输出研究用观察名单`) : null,
          (market.issues ?? []).length > 0 ? h('div', { key: 'i', style: { fontSize: 12, color: C.dim, marginTop: 4 } }, `数据告警：${market.issues.join('；')}`) : null,
          h('div', { key: 'm', style: { fontSize: 12, marginTop: 8 } }, h('span', { style: { color: C.dim } }, '主线板块：'), mainline.length > 0 ? h('span', { style: { color: C.accent, fontWeight: 700 } }, mainline.join('、')) : h('span', { style: { color: C.warn } }, '无（没有行业同时满足涨幅/相对强度/广度/资金持续条件）')),
          h('div', { key: 'd', style: { fontSize: 11, color: C.faint, marginTop: 6 } }, '数据来源：腾讯指数实时行情与日K均线 + 新浪全市场快照 + 腾讯行业排行（申万一级）。只给条件判断，不做点位预测。'),
        ]),
        h(Panel, { key: 'idx' }, [
          h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, '指数趋势'),
          h('div', { key: 'tbl', style: { overflow: 'auto' } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
            h('thead', { key: 'h' }, h('tr', {}, ['指数', '代码', '点位', '涨跌幅', '站上 MA20', '站上 MA60'].map((c, i) => h('th', { key: c, style: { textAlign: i >= 2 ? 'right' : 'left', padding: '5px 6px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap' } }, c)))),
            h('tbody', { key: 'b' }, (market.indices ?? []).map((x) => h('tr', { key: x.symbol }, [
              h('td', { key: 'n', style: td(C.text) }, x.name), h('td', { key: 's', style: td(C.faint) }, x.symbol), h('td', { key: 'p', style: td(C.text, 'right') }, fixed(x.price)),
              h('td', { key: 'c', style: td(toneOf(x.change_pct), 'right') }, pct(x.change_pct)),
              h('td', { key: 'm20', style: td(x.above_ma20 ? C.accent : C.warn, 'right') }, x.above_ma20 === null || x.above_ma20 === undefined ? '—' : (x.above_ma20 ? '是' : '否')),
              h('td', { key: 'm60', style: td(x.above_ma60 ? C.accent : C.warn, 'right') }, x.above_ma60 === null || x.above_ma60 === undefined ? '—' : (x.above_ma60 ? '是' : '否')),
            ]))),
          ])),
        ]),
        h(Panel, { key: 'ind' }, [
          h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 } }, [
            h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, `行业强度榜（${inds.length} 个申万一级行业）`),
            h('span', { key: 'h', style: { fontSize: 11, color: C.faint } }, '综合强度前 8 才可能成为主线；悬停「主线/非主线」徽标查看判定理由'),
          ]),
          h('div', { key: 'tbl', style: { overflow: 'auto' } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
            h('thead', { key: 'h' }, h('tr', {}, ['排名', '行业', '强度分', '', '当日', '5日', '20日相对', '上涨占比', '主力净流入(万)', '5日主力(万)', '领涨股', '主线'].map((c, i) => h('th', { key: `${c}${i}`, style: { textAlign: i >= 3 && i <= 9 ? 'right' : 'left', padding: '5px 6px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap' } }, c)))),
            h('tbody', { key: 'b' }, inds.map((r) => h('tr', { key: r.code ?? r.name }, [
              h('td', { key: 'r', style: td(C.faint) }, String(r.strength_rank ?? '—')), h('td', { key: 'n', style: td(C.text) }, r.name),
              h('td', { key: 's', style: td(C.accent, 'right') }, fixed(r.strength_score, 1)),
              h('td', { key: 'b', style: { padding: '6px 6px', borderBottom: `1px solid ${C.border}`, width: 70 } }, h(Bar, { key: 'bar', value: r.strength_score })),
              h('td', { key: 't', style: td(toneOf(r.zdf), 'right') }, pct(r.zdf)), h('td', { key: 'd5', style: td(toneOf(r.zdf_d5), 'right') }, pct(r.zdf_d5)),
              h('td', { key: 'rs', style: td(toneOf(r.rs_20d), 'right') }, pct(r.rs_20d)), h('td', { key: 'u', style: td(C.text, 'right') }, `${fixed((num(r.up_ratio) ?? 0) * 100, 0)}%`),
              h('td', { key: 'f', style: td(toneOf(r.main_net_inflow), 'right') }, wan(r.main_net_inflow)), h('td', { key: 'f5', style: td(toneOf(r.main_net_inflow_5d), 'right') }, wan(r.main_net_inflow_5d)),
              h('td', { key: 'l', style: td(C.dim) }, r.leader_name ? `${r.leader_name} ${pct(r.leader_change_pct)}` : '—'),
              h('td', { key: 'm', style: td(), title: (r.reasons ?? []).join('；') }, r.is_mainline ? h(Badge, { color: C.accent }, '主线') : h('span', { style: { color: C.faint }, title: (r.reasons ?? []).join('；') }, '—')),
            ]))),
          ])),
        ]),
      ])
    }

    /* --------------------------------------------------------------- sources */
    function SourcesView(props) {
      const { t, dash, job, onRunTest } = props
      const cfg = dash?.config ?? {}
      const tp = cfg.trade_planner ?? {}
      const results = Array.isArray(job?.results) ? job.results : []
      const testing = job?.status === 'running' && job?.kind === 'test'
      const rows = [
        ['实时行情（批量）', '腾讯 qt.gtimg.cn（GBK，~ 88 段）', '新浪 hq.sinajs.cn（需 Referer）'],
        ['个股日K', '腾讯 proxy.finance.qq.com 前复权 qfq', '新浪（不复权，兜底）'],
        ['上证指数日K', '腾讯指数日K', '东财 → 新浪'],
        ['全市场快照', '新浪 Market_Center.getHQNodeData（约 56 页 × 100）', '本地最近一次成功快照'],
        ['资金流向', '新浪 MoneyFlow（超大单+大单映射主力）', '—'],
        ['行业板块行情榜', '新浪 newSinaHy.php（49 行业）', '—'],
        ['个股所属行业', '新浪行业成分映射 → 申万一级', '新浪 F10'],
      ]
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12 } }, [
        h(Panel, { key: 'cfg' }, [
          h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 } }, [
            h('span', { key: 't', style: { fontSize: 13, fontWeight: 700 } }, '数据源与容错'),
            h(Badge, { key: 'a', color: C.accent }, `当前策略：${cfg.active_strategy === 'mainline_leader_v2' ? t('strategyV2') : (cfg.active_strategy ?? '—')}`),
            h(Btn, { key: 'test', variant: 'primary', disabled: testing, onClick: onRunTest, style: { marginLeft: 'auto' } }, testing ? '测试中…' : t('testSources')),
          ]),
          h('div', { key: 'pri', style: { display: 'flex', gap: 14, flexWrap: 'wrap', fontSize: 12, color: C.dim, marginBottom: 8 } }, [
            h('span', { key: 'q' }, '行情优先级：', h('span', { style: { color: C.text } }, (cfg.quote_priority ?? []).join(' → '))),
            h('span', { key: 'h' }, '日K优先级：', h('span', { style: { color: C.text } }, (cfg.history_priority ?? []).join(' → '))),
            h('span', { key: 'e' }, '东方财富：', h('span', { style: { color: cfg.eastmoney_enabled ? C.accent : C.warn } }, cfg.eastmoney_enabled ? '已启用' : '已停用（频繁限流，已从主流程移除）')),
          ]),
          h('div', { key: 'tbl', style: { overflow: 'auto' } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
            h('thead', { key: 'h' }, h('tr', {}, ['用途', '主源', '备源 / 说明'].map((c) => h('th', { key: c, style: { textAlign: 'left', padding: '5px 6px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}` } }, c)))),
            h('tbody', { key: 'b' }, rows.map((r) => h('tr', { key: r[0] }, [h('td', { key: 'a', style: td(C.text) }, r[0]), h('td', { key: 'b', style: td(C.accent) }, r[1]), h('td', { key: 'c', style: td(C.dim) }, r[2])]))),
          ])),
        ]),
        h(Panel, { key: 'test' }, [
          h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, '数据源连通性实测'),
          testing ? h('div', { key: 'run', style: { fontSize: 12, color: C.accent } }, '正在逐项测试腾讯 / 新浪实时行情、日K、资金流、行业榜、指数日K与全市场快照…（约 10–60 秒）') : null,
          results.length === 0 && !testing ? h('div', { key: 'e', style: { fontSize: 12, color: C.faint } }, '点击右上角「连通性测试」对真实网络接口逐项实测；结果只在本页显示，不写入数据库。') : null,
          results.length > 0 ? h('div', { key: 'tbl', style: { overflow: 'auto' } }, h('table', { style: { width: '100%', borderCollapse: 'collapse', fontSize: 12 } }, [
            h('thead', { key: 'h' }, h('tr', {}, ['数据源', '接口', '结果', '耗时(s)', '详情'].map((c, i) => h('th', { key: c, style: { textAlign: i === 3 ? 'right' : 'left', padding: '5px 6px', color: C.dim, fontWeight: 500, borderBottom: `1px solid ${C.border}`, whiteSpace: 'nowrap' } }, c)))),
            h('tbody', { key: 'b' }, results.map((r, i) => h('tr', { key: `${r.item}-${i}` }, [
              h('td', { key: 's', style: td(C.text) }, r.source), h('td', { key: 'i', style: td(C.text) }, r.item),
              h('td', { key: 'o', style: td() }, h(Badge, { color: r.ok ? C.accent : C.up }, r.ok ? '✅ 正常' : '❌ 失败')),
              h('td', { key: 'e', style: td(C.dim, 'right') }, fixed(r.elapsed, 2)), h('td', { key: 'd', style: { ...td(C.dim), whiteSpace: 'normal', wordBreak: 'break-word' } }, r.detail),
            ]))),
          ])) : null,
          job?.status === 'error' && job?.kind === 'test' ? h(Notice, { key: 'err', error: true, title: '连通性测试失败', body: job.error?.message ?? '' }) : null,
        ]),
        h('div', { key: 'grid', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 12, alignItems: 'start' } }, [
          h(Panel, { key: 'redline' }, [
            h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, '资金与风控红线（来自 config.yaml）'),
            h('div', { key: 'kv', style: { display: 'grid', gridTemplateColumns: 'auto 1fr', gap: '4px 12px', fontSize: 12, color: C.dim } }, [
              ['总资金', `${money(tp.total_capital, 0)} 元`], ['单票上限', `${fixed(tp.max_position_pct, 0)}%`], ['总仓位上限', `${fixed(tp.max_total_position_pct, 0)}%`],
              ['最多持有', `${tp.max_holdings ?? '—'} 只`], ['每日最多新开', `${tp.max_new_positions_per_day ?? '—'} 只`], ['现金底线', `${fixed(tp.min_cash_reserve_pct, 0)}%`],
              ['单板块集中度', `${fixed(tp.max_sector_concentration_pct, 0)}%`], ['单笔风险预算', `${fixed(tp.risk_per_trade_pct ?? 1.25, 2)}%`], ['组合最大亏损预算', `${fixed(tp.portfolio_max_loss_pct ?? 3, 1)}%`],
            ].flatMap(([k, v]) => [h('span', { key: `k${k}`, style: { color: C.faint } }, k), h('span', { key: `v${k}`, style: { color: C.text, fontFamily: MONO } }, v)])),
          ]),
          h(Panel, { key: 'env' }, [
            h('div', { key: 't', style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, '运行环境'),
            h('div', { key: 'kv', style: { display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12, color: C.dim } }, [
              h('div', { key: 'r' }, h('span', { style: { color: C.faint } }, '引擎根目录：'), h('span', { style: { color: C.text, fontFamily: MONO, wordBreak: 'break-all' } }, dash?.root ?? '—')),
              h('div', { key: 'd' }, h('span', { style: { color: C.faint } }, '数据库：'), h('span', { style: { color: C.text, fontFamily: MONO, wordBreak: 'break-all' } }, dash?.db_path ?? '—')),
              h('div', { key: 'u' }, h('span', { style: { color: C.faint } }, '股票池：'), h('span', { style: { color: C.text } }, `沪深主板（${(cfg.universe?.include_markets ?? []).join(' / ')}）· 剔除 ST / 停牌 / 北交所 / 科创板 / 创业板 / 新股 ${cfg.universe?.exclude_new_listing_days ?? 60} 日 · 股价 ${cfg.universe?.min_listing_price ?? 2}–${cfg.universe?.max_listing_price ?? 300} 元`)),
            ]),
            h('div', { key: 'disc', style: { fontSize: 11, color: C.faint, marginTop: 8, lineHeight: 1.65 } }, '本插件仅用于个人研究与模拟追踪，不构成任何投资建议；免费行情接口存在延迟、限流与字段变更风险；默认只做模拟追踪，不自动下单、不连接券商账户。'),
          ]),
        ]),
      ])
    }
    /* ------------------------------------------------------------------- page */
    const VIEWS = [
      { id: 'overview', label: '仪表盘', key: 'vOverview' },
      { id: 'plans', label: '交易计划', key: 'vPlans' },
      { id: 'screen', label: '今日选股', key: 'vScreen' },
      { id: 'positions', label: '持仓', key: 'vPositions' },
      { id: 'analysis', label: '持仓分析', key: 'vAnalysis' },
      { id: 'reports', label: '复盘报告', key: 'vReports' },
      { id: 'backtest', label: '回测验证', key: 'vBacktest' },
      { id: 'regime', label: '行业强度', key: 'vRegime' },
      { id: 'sources', label: '数据源', key: 'vSources' },
      { id: 'code', label: '引擎源码', key: 'vCode' },
    ]

    function Page(props) {
      const t = props.t
      const [view, setView] = React.useState('overview')
      const [pickedCode, setPickedCode] = React.useState(null)
      const [pickedRunDate, setPickedRunDate] = React.useState(null)
      const [pickedBt, setPickedBt] = React.useState('C')
      const [reportName, setReportName] = React.useState(null)
      const [reportData, setReportData] = React.useState(null)
      const [reportStatus, setReportStatus] = React.useState('idle')
      const [job, setJob] = React.useState(null)
      const [notice, setNotice] = React.useState(null)
      const [regime, setRegime] = React.useState({ status: 'idle', data: null, error: null, at: 0 })
      const dash = useResource(loadDashboard)
      const [runRes, setRunRes] = React.useState({ status: 'idle', data: null, error: null })
      const [health, setHealth] = React.useState({ status: 'idle', data: null, error: null })
      const [copied, setCopied] = React.useState(null)
      const dashRef = React.useRef(dash)
      dashRef.current = dash
      const jobTimer = React.useRef(null)
      const noticeTimer = React.useRef(null)
      const copyTimer = React.useRef(null)
      /** Job id whose completion was already announced (avoids re-toasting on view switches). */
      const finishedJobRef = React.useRef(0)
      const [lastTest, setLastTest] = React.useState(null)
      const [inventory, setInventory] = React.useState(null)

      const refreshHealth = React.useCallback(() => {
        setHealth((prev) => ({ ...prev, status: 'loading', error: null }))
        loadHealth()
          .then((value) => setHealth({ status: 'ready', data: value, error: null }))
          .catch((error) => setHealth({ status: 'error', data: null, error: error?.message ?? String(error) }))
      }, [])
      React.useEffect(() => { refreshHealth() }, [refreshHealth])
      const onCopy = React.useCallback((status) => {
        setCopied(status)
        window.clearTimeout(copyTimer.current)
        copyTimer.current = window.setTimeout(() => setCopied(null), 2000)
      }, [])

      const stopPoll = React.useCallback(() => {
        if (jobTimer.current) { clearInterval(jobTimer.current); jobTimer.current = null }
      }, [])
      React.useEffect(() => () => {
        stopPoll()
        if (noticeTimer.current) { clearTimeout(noticeTimer.current); noticeTimer.current = null }
        if (copyTimer.current) { clearTimeout(copyTimer.current); copyTimer.current = null }
      }, [stopPoll])

      const onNav = React.useCallback((id, code) => {
        setView(id)
        if (code !== undefined) setPickedCode(code)
      }, [])

      /* ---- job polling (screen / track / test) ---- */
      const finishJob = React.useCallback((final) => {
        stopPoll()
        setJob(final)
        if (final.kind === 'test' && Array.isArray(final.results)) setLastTest(final)
        // A finished job can be seen again after a view switch (the panel
        // re-reads /job); announce it only once per job id.
        if (final.id && finishedJobRef.current === final.id) return
        finishedJobRef.current = final.id || 0
        if (final.status === 'done') {
          const s = final.summary ?? {}
          const msg = final.kind === 'screen' ? `选股完成：候选 ${s.candidates ?? 0} 只 · 观察 ${s.watchlist ?? 0} 只 · 计划 ${s.plans ?? 0} 条`
            : final.kind === 'track' ? `追踪完成：行情 ${s.prices ?? 0} 只 · 事件 ${s.events ?? 0} 条`
              : `连通性测试完成：${s.ok ?? 0}/${s.total ?? 0} 项正常`
          setNotice({ tone: 'ok', text: msg })
          dashRef.current.reload()
          if (final.kind === 'screen') { setPickedRunDate(null); setPickedCode(null); setRunRes({ status: 'idle', data: null, error: null }) }
        } else if (final.status === 'error') {
          setNotice({ tone: 'error', text: `${t('jobFailed')}：${final.error?.message ?? '未知错误'}` })
        }
        // Auto-dismiss the completion toast after 8s.
        window.clearTimeout(noticeTimer.current)
        noticeTimer.current = window.setTimeout(() => setNotice(null), 8000)
      }, [stopPoll, t])

      const startPoll = React.useCallback(() => {
        stopPoll()
        jobTimer.current = setInterval(async () => {
          try {
            const next = await loadJob()
            if (next.status === 'running') setJob(next)
            else if (next.status === 'done' || next.status === 'error') finishJob(next)
          } catch { /* keep polling; a transient failure should not kill the job view */ }
        }, 1200)
      }, [stopPoll, finishJob])

      const startJob = React.useCallback(async (route, body, kind) => {
        setNotice(null)
        try {
          const value = await request(route, body ?? {}, { timeoutMs: 20000 })
          setJob({ ...(value?.job ?? {}), kind: kind ?? value?.job?.kind })
          startPoll()
        } catch (error) {
          setNotice({ tone: 'error', text: error?.message ?? String(error) })
        }
      }, [startPoll])

      // On mount, pick up a job that is already running (e.g. started by the agent via planner_run_screen).
      // If it already finished while this panel was closed, run the same finish path so the dashboard
      // refreshes and the user sees the completion toast.
      // Runs once per mount: later view switches must not re-announce old jobs.
      React.useEffect(() => {
        let cancelled = false
        loadJob().then((j) => {
          if (cancelled || !j || j.status === 'idle') return
          if (j.status === 'running') { setJob(j); startPoll() }
          else finishJob(j)
        }).catch(() => {})
        return () => { cancelled = true }
        // eslint-disable-next-line react-hooks/exhaustive-deps
      }, [])

      /* ---- per-view loads ---- */
      React.useEffect(() => {
        if (view !== 'screen') return undefined
        let cancelled = false
        setRunRes((prev) => ({ ...prev, status: prev.data ? 'refreshing' : 'loading' }))
        loadRun(pickedRunDate).then((value) => { if (!cancelled) setRunRes({ status: 'ready', data: value, error: null }) })
          .catch((error) => { if (!cancelled) setRunRes({ status: 'error', data: null, error: error?.message ?? String(error) }) })
        return () => { cancelled = true }
      }, [view, pickedRunDate, dash.at])

      React.useEffect(() => {
        if (view !== 'regime' || regime.data || regime.status === 'loading') return
        setRegime({ status: 'loading', data: null, error: null, at: 0 })
        loadRegime().then((value) => setRegime({ status: 'ready', data: value, error: null, at: Date.now() }))
          .catch((error) => setRegime({ status: 'error', data: null, error: error?.message ?? String(error), at: Date.now() }))
      }, [view, regime.data, regime.status])

      React.useEffect(() => {
        if (view !== 'reports') return
        if (reportName === null) {
          // Prefer the engine's read-only inventory; fall back to the daily report list in the dashboard.
          let cancelled = false
          request('reports', undefined, { method: 'GET', timeoutMs: 30000 })
            .then((inv) => {
              if (cancelled) return
              setInventory(inv)
              const all = [...(inv?.reports ?? []), ...(inv?.alerts ?? []), ...(inv?.backtest ?? [])]
              const fallback = dash.data?.reports ?? []
              const list = all.length > 0 ? all : fallback
              if (list.length > 0) setReportName(list[list.length - 1])
            })
            .catch(() => {
              const fallback = dash.data?.reports ?? []
              if (!cancelled && fallback.length > 0) setReportName(fallback[fallback.length - 1])
            })
          return () => { cancelled = true }
        }
        let cancelled = false
        const kind = reportName.startsWith('alerts_') ? 'alerts' : (reportName.startsWith('backtest_') ? 'backtest' : 'reports')
        setReportStatus('loading')
        setReportData(null)
        request('report', { name: reportName, kind }, { timeoutMs: 30000 })
          .then((value) => { if (!cancelled) { setReportData(value); setReportStatus('ready') } })
          .catch((error) => { if (!cancelled) { setReportData({ error: error?.message ?? String(error) }); setReportStatus('error') } })
        return () => { cancelled = true }
      }, [view, reportName, dash.at])

      const reloadRegime = React.useCallback(() => {
        setRegime({ status: 'loading', data: null, error: null, at: 0 })
        loadRegime().then((value) => setRegime({ status: 'ready', data: value, error: null, at: Date.now() }))
          .catch((error) => setRegime({ status: 'error', data: null, error: error?.message ?? String(error), at: Date.now() }))
      }, [])

      const refresh = () => {
        dash.reload()
        if (view === 'regime') reloadRegime()
        if (view === 'reports' && reportName) { const kind = reportName.startsWith('alerts_') ? 'alerts' : (reportName.startsWith('backtest_') ? 'backtest' : 'reports'); setReportStatus('loading'); request('report', { name: reportName, kind }, { timeoutMs: 30000 }).then((v) => { setReportData(v); setReportStatus('ready') }).catch((e) => { setReportData({ error: e?.message ?? String(e) }); setReportStatus('error') }) }
      }

      const busy = job?.status === 'running'
      const lastUpdated = view === 'regime' ? regime.at : (view === 'screen' && runRes.data ? Date.now() : dash.at)
      // Elapsed seconds while a job runs; the tick only exists while busy so an
      // idle panel re-renders nothing.
      const [, setTick] = React.useState(0)
      React.useEffect(() => {
        if (!busy) return undefined
        const timer = setInterval(() => setTick((n) => (n + 1) % 100000), 1000)
        return () => clearInterval(timer)
      }, [busy])
      const elapsedText = busy && job?.started_at ? (() => {
        const sec = Math.max(0, Math.floor((Date.now() - new Date(job.started_at).getTime()) / 1000))
        return sec >= 60 ? `${Math.floor(sec / 60)} 分 ${sec % 60} 秒` : `${sec} 秒`
      })() : ''

      const body = () => {
        if (dash.status === 'error') return h(Notice, { error: true, title: t('loadFailed'), body: `${dash.error ?? ''}。${String(dash.error ?? '').includes('超时') ? '引擎响应超时，请稍后点「重试」；若任务正在运行可查看顶部状态。' : ''}`, onRetry: dash.reload, retryLabel: t('retry') })
        if (dash.data === null) {
          // Skeleton while the first dashboard payload is loading (never a frozen blank panel).
          return h('div', { key: 'sk', style: { display: 'flex', flexDirection: 'column', gap: 12 } }, [
            h('div', { key: 's1', style: { display: 'flex', gap: 10 } }, [0, 1, 2, 3].map((i) => h('div', { key: i, style: { flex: 1, height: 64, borderRadius: 8, background: C.panel, border: `1px solid ${C.border}`, padding: 12 } }, h(Skeleton, { rows: 2, height: 12 })))),
            h(Panel, { key: 's2', style: { padding: 14 } }, h(Skeleton, { rows: 8 })),
          ])
        }
        const market = dash.data.market_status ?? null
        const onPick = (code) => setPickedCode(code)
        if (view === 'overview') return h(DashboardView, { t, dash: dash.data, pickedCode, onPick, market, marketStatus: dash.data?.market_status ?? null, onRunScreen: () => startJob('screen', {}, 'screen'), busy, copied, onCopy })
        if (view === 'screen') {
          if (runRes.status === 'error') return h(Notice, { error: true, title: '读取选股明细失败', body: runRes.error, onRetry: () => setRunRes({ status: 'idle', data: null, error: null }) })
          if (runRes.data === null) return h(Panel, { style: { padding: 14 } }, h(Skeleton, { rows: 7 }))
          return h(ScreenView, { t, dash: dash.data, runData: runRes.data, runStatus: runRes.status, selectedRunDate: pickedRunDate, onSelectRun: (d) => { setPickedRunDate(d || null); setPickedCode(null) }, onPick: (code) => setPickedCode((prev) => (prev === code ? null : code)), pickedCode, onRunScreen: () => startJob('screen', {}, 'screen'), busy })
        }
        if (view === 'plans') return h(PlansView, { t, dash: dash.data, pickedCode, onPick: (code) => setPickedCode(code) })
        if (view === 'positions') return h(PositionsView, { t, dash: dash.data, busy, onNav, onReload: () => dash.reload(), onRunTrack: () => startJob('track', {}, 'track') })
        if (view === 'analysis') return h(AnalysisView, { t, dash: dash.data, onReload: () => dash.reload() })
        if (view === 'reports') return h(ReportsView, { t, dash: dash.data, reportName, reportData, reportStatus, inventory, onSelectReport: (name) => setReportName(name) })
        // reports view now lists alerts/backtest files too; contents are read via /report with the matching kind.
        if (view === 'backtest') return h(BacktestView, { dash: dash.data, picked: pickedBt, onPick: setPickedBt })
        if (view === 'regime') return h(RegimeView, { t, regime: { ...regime, reload: reloadRegime } })
        if (view === 'sources') return h(SourcesView, { t, dash: dash.data, job: (job && job.kind === 'test') ? job : lastTest, onRunTest: () => startJob('test', {}, 'test') })
        if (view === 'code') return h(CodeView, {})
        return null
      }

      return h('div', { key: 'layout', style: { display: 'flex', flexDirection: 'column', width: '100%', height: '100%', minHeight: 0, boxSizing: 'border-box', background: C.bg, color: C.text, fontFamily: FONT, fontSize: 13, overflow: 'hidden' } }, [
        h('style', { key: 'styles', dangerouslySetInnerHTML: { __html: pageStyles } }),
        h('header', { key: 'titlebar', style: { display: 'flex', alignItems: 'center', gap: 10, padding: '9px 16px', background: C.bg2, borderBottom: `1px solid ${C.border}`, flexShrink: 0 } }, [
          h('div', { key: 'logo', style: { width: 24, height: 24, borderRadius: 6, background: C.accentSoft, border: `1px solid ${C.accentDim}`, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.accent, fontWeight: 800, fontSize: 13 } }, 'A'),
          h('span', { key: 'title', style: { fontSize: 14, fontWeight: 700, letterSpacing: 0.3 } }, 'A股选股与交易计划'),
          h('span', { key: 'sep', style: { color: C.faint } }, '/'),
          h('span', { key: 'sub', style: { fontSize: 12, color: C.dim } }, VIEWS.find((v) => v.id === view)?.label ?? ''),
          h('div', { key: 'right', style: { marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 8 } }, [
            busy ? h('span', { key: 'job', style: { fontSize: 11, color: C.accent, display: 'flex', alignItems: 'center', gap: 5 } }, [h('span', { key: 'd', style: { width: 6, height: 6, borderRadius: 3, background: C.accent, display: 'inline-block' } }), `${job.kind === 'screen' ? '选股' : job.kind === 'track' ? '追踪' : '测试'}进行中 · ${elapsedText}`]) : null,
            h('span', { key: 'upd', style: { fontSize: 11, color: C.faint, fontFamily: MONO } }, `${t('updatedAt')} ${lastUpdated ? timeText(lastUpdated) : '—'}`),
            h(Btn, { key: 'rf', onClick: refresh, disabled: dash.status === 'refreshing' }, dash.status === 'refreshing' ? t('refreshing') : t('refresh')),
          ]),
        ]),
        h(MarketStatusBar, { key: 'statusbar', market: dash.data?.market_status ?? null, health: health.data, healthError: health.status === 'error', busy, job, onRunScreen: () => startJob('screen', {}, 'screen'), onRefreshHealth: refreshHealth }),
        h('nav', { key: 'menu', style: { display: 'flex', alignItems: 'center', gap: 4, padding: '5px 12px', background: C.bg, borderBottom: `1px solid ${C.border}`, flexShrink: 0, overflowX: 'auto' } },
          VIEWS.map((v) => {
            const active = v.id === view
            return h('button', {
              key: v.id, type: 'button', onClick: () => { setView(v.id); if (v.id !== 'plans' && v.id !== 'screen' && v.id !== 'overview') setPickedCode(null) },
              style: {
                border: 'none', borderRadius: 999, background: active ? C.text : 'transparent',
                color: active ? C.bg : C.dim, fontSize: 12.5, fontWeight: active ? 700 : 500, padding: '6px 12px', cursor: 'pointer', whiteSpace: 'nowrap',
              },
            }, t(v.key))
          }),
          notice ? h('span', { key: 'notice', style: { marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: notice.tone === 'error' ? C.up : C.accent, paddingRight: 4, whiteSpace: 'nowrap', maxWidth: '46%' } }, [
            h('span', { key: 't', style: { overflow: 'hidden', textOverflow: 'ellipsis' }, title: notice.text }, notice.text),
            h('button', { key: 'x', type: 'button', onClick: () => { window.clearTimeout(noticeTimer.current); setNotice(null) }, 'aria-label': '关闭提示', title: '关闭提示', style: { border: 'none', background: 'transparent', color: C.dim, cursor: 'pointer', fontSize: 14, lineHeight: 1, padding: '0 2px' } }, '×'),
          ]) : null,
        ),
        h('main', { key: 'content', style: { flex: 1, minHeight: 0, overflow: 'auto', padding: '12px 16px 16px', display: 'flex', flexDirection: 'column' } }, body()),
        h('footer', { key: 'foot', style: { display: 'flex', alignItems: 'center', gap: 12, padding: '5px 16px', background: C.bg2, borderTop: `1px solid ${C.border}`, fontSize: 11, color: C.faint, flexShrink: 0 } }, [
          h('span', { key: 'l', style: { display: 'flex', alignItems: 'center', gap: 5 } }, [h('span', { key: 'd', style: { width: 6, height: 6, borderRadius: 3, background: busy ? C.warn : C.accent, display: 'inline-block' } }), busy ? `${job?.kind === 'screen' ? '选股' : job?.kind === 'track' ? '盘后追踪' : '连通性测试'}执行中 · 已用时 ${elapsedText}（选股约 1–3 分钟，请勿关闭页面）` : '引擎就绪 · 本地 SQLite']),
          h('span', { key: 'm', style: { marginLeft: 'auto' } }, '仅供研究与模拟追踪 · 不构成投资建议 · 不自动下单'),
        ]),
      ])
    }

    const Boundary = typeof React.Component === 'function'
      ? class extends React.Component {
        constructor(p) { super(p); this.state = { error: null } }
        static getDerivedStateFromError(error) { return { error } }
        render() {
          if (this.state.error) return h('div', { style: { padding: '20px 24px', color: C.up, fontSize: 13 } }, `页面渲染失败: ${this.state.error?.message ?? String(this.state.error)}`)
          return this.props.children
        }
      }
      : null

    function PanelIcon(props) {
      const size = typeof props.size === 'number' && props.size > 0 ? props.size : 18
      return h('svg', { width: size, height: size, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 1.7, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': 'true', style: { display: 'block', opacity: props.active === false ? 0.7 : 1 } }, [
        h('path', { key: 'axis', d: 'M4 20V4' }),
        h('path', { key: 'base', d: 'M4 20h16' }),
        h('path', { key: 'line', d: 'M7 16.5l3.8-4.2 3.1 2.6 4.3-6.2' }),
        h('path', { key: 'brk', d: 'M7 11.5l2.2 2 3-3.2' }),
        h('circle', { key: 'dot', cx: 18.2, cy: 8.7, r: 1.4, fill: 'currentColor', stroke: 'none' }),
      ])
    }

    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        const t = createTranslate(ctx.locale)
        ctx.effect(() => ctx.locale.register(NS, { zh, en }), `${NS}: locale`)
        const Panel = () => (Boundary === null ? h(Page, { t }) : h(Boundary, null, h(Page, { t })))
        const Icon = (p) => h(PanelIcon, { size: p.size, active: p.active })
        ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
          name: 'sidebar.panellist', id: NS, order: 6, label: () => t('nav'), locale: NS,
        }, Icon))
        ctx.slots.inject('main', () => ctx.slots.register({ name: 'main', key: NS, locale: NS }, Panel))
      },
    }
    // [[INSERT:PAGE]]
  },
})
