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

    /* Design tokens live in the injected .sp-root stylesheet. Components reference the
     * variables only. Market red/green are reserved for up/down numbers; UI emphasis is blue. */
    const C = {
      bg: 'var(--bg)', inset: 'var(--inset)', chrome: 'var(--bg)', panel: 'var(--surface)', hover: 'var(--inset)',
      border: 'var(--line)', borderStrong: 'var(--line)', text: 'var(--text)', body: 'var(--text)',
      dim: 'var(--text-2)', faint: 'var(--text-2)',
      accent: 'var(--blue)', accentDim: 'var(--blue)', accentSoft: 'var(--blue-soft)',
      up: 'var(--red)', down: 'var(--green)', ok: 'var(--green)', target: 'var(--blue)',
      warn: 'var(--amber)', violet: 'var(--text-2)', err: 'var(--red)',
    }
    /** Risk actions read red; trading actions read blue; everything else stays neutral. */
    const ACT = { clear: 'var(--red)', reduce: 'var(--red)', add: 'var(--blue)', t: 'var(--blue)' }
    const rgba = (hex, alpha) => {
      const n = parseInt(String(hex).slice(1), 16)
      return Number.isFinite(n) ? `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})` : `color-mix(in srgb, ${hex} ${Math.round(alpha * 100)}%, transparent)`
    }
    /** Cadence of the automatic real-portfolio quote refresh while the 持仓 view is visible. */
    const AUTO_REFRESH_MS = 30000
    const FONT = 'var(--font-sans)'
    const MONO = 'var(--font-mono)'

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
    /** Market change with an explicit direction glyph, so colour is never the only cue (A-share: red up / green down). */
    const signedPct = (v, d = 2) => { const n = num(v); if (n === null) return '—'; return `${n > 0 ? '▲ +' : n < 0 ? '▼ ' : ''}${n.toFixed(d)}%` }
    /** Action key from the backend action code / label: clear / reduce / add / t, or null for hold/watch. */
    const actionKeyOf = (action, label = '') => {
      const a = String(action ?? '').toLowerCase()
      if (a === 'stop' || a === 'clear' || label.includes('清仓')) return 'clear'
      if (a === 'take_profit' || a === 'trim' || a === 'reduce' || label.includes('减仓') || label.includes('止盈')) return 'reduce'
      if (a === 'add' || label.includes('加仓')) return 'add'
      if (a === 't_trade' || a === 't' || label.includes('做T') || label.includes('做 T')) return 't'
      return null
    }
    /** Colour for an action: clear=red, reduce=amber, make-T=blue, add=teal. Never market green. */
    const actionColor = (action, label) => { const k = actionKeyOf(action, label); return k ? ACT[k] : C.dim }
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
      /* ---------- design tokens ---------- */
      .sp-root {
        --bg:#0B0E14; --surface:#12161F; --inset:#1A1F2B;
        --line:rgba(255,255,255,.06); --line-strong:rgba(255,255,255,.11);
        --text:#E6EAF2; --text-2:#8A93A6; --text-3:#5C6475;
        --red:#F04438; --green:#12B76A; --amber:#F79009; --blue:#3B82F6;
        --blue-soft:rgba(59,130,246,.12); --red-soft:rgba(240,68,56,.10); --amber-soft:rgba(247,144,9,.10);
        --blue-text:#9EC5FF; --red-text:#FF9B90; --amber-text:#FBBF24; --blue-hover:#2F70DC; --white:#FFFFFF;
        --scrim:rgba(11,14,20,.72);
        --fs-page:18px; --fs-card:14px; --fs-body:13px; --fs-aux:12px;
        --s1:4px; --s2:8px; --s3:12px; --s4:16px; --s5:20px; --s6:24px;
        --gap:12px; --radius:8px; --card-pad:16px;
        --font-sans:"Microsoft YaHei UI","PingFang SC","Segoe UI",system-ui,sans-serif;
        --font-mono:"Cascadia Mono","JetBrains Mono",Consolas,monospace;
        display:flex; flex-direction:column; width:100%; height:100%; min-height:0;
        background:var(--bg); color:var(--text); font-family:var(--font-sans); font-size:var(--fs-body); line-height:1.5;
        overflow:hidden; color-scheme:dark; font-variant-numeric:tabular-nums; text-align:left;
      }
      .sp-root *, .sp-root *::before, .sp-root *::after { box-sizing:border-box; }
      .sp-root button, .sp-root input, .sp-root select, .sp-root textarea { font-family:inherit; }
      .sp-root ::selection { background:rgba(59,130,246,.35); }
      .sp-root ::-webkit-scrollbar { width:8px; height:8px; }
      .sp-root ::-webkit-scrollbar-thumb { background:rgba(255,255,255,.10); border-radius:4px; }
      .sp-root ::-webkit-scrollbar-track { background:transparent; }
      .sp-root h1, .sp-root h2, .sp-root h3, .sp-root p { margin:0; }

      /* ---------- shell ---------- */
      .sp-topbar { flex-shrink:0; background:var(--bg); border-bottom:1px solid var(--line); }
      .sp-topbar-main { display:flex; align-items:center; gap:12px; padding:11px 24px 6px; }
      .sp-brand { display:flex; align-items:center; gap:8px; min-width:0; }
      .sp-logo { width:22px; height:22px; border-radius:6px; background:var(--blue); color:var(--white); display:flex; align-items:center; justify-content:center; font-weight:600; font-size:13px; flex-shrink:0; }
      .sp-brand-name { font-size:var(--fs-card); font-weight:600; color:var(--text); white-space:nowrap; }
      .sp-brand-sep { color:var(--text-3); }
      .sp-brand-page { font-size:var(--fs-aux); color:var(--text-2); white-space:nowrap; }
      .sp-topbar-right { margin-left:auto; display:flex; align-items:center; gap:10px; }
      .sp-updated { font-size:var(--fs-aux); color:var(--text-2); font-family:var(--font-mono); white-space:nowrap; }
      .sp-running { font-size:var(--fs-aux); color:var(--amber); display:flex; align-items:center; gap:6px; white-space:nowrap; }
      .sp-statusrow { display:flex; align-items:center; flex-wrap:wrap; gap:3px 18px; padding:3px 24px 9px; font-size:var(--fs-aux); color:var(--text-2); }
      .sp-status-item { display:inline-flex; align-items:center; gap:6px; min-width:0; white-space:nowrap; }
      .sp-status-item strong { font-weight:500; color:var(--text); }
      .sp-status-item .mono { font-family:var(--font-mono); }
      .sp-status-item.ellipsis { max-width:36vw; overflow:hidden; text-overflow:ellipsis; }
      .sp-dot { width:6px; height:6px; border-radius:50%; display:inline-block; flex-shrink:0; }
      .sp-tabs { display:flex; align-items:center; gap:22px; padding:0 24px; border-bottom:1px solid var(--line); flex-shrink:0; overflow-x:auto; background:var(--bg); }
      .sp-tab { border:none; background:none; color:var(--text-2); font-size:var(--fs-body); font-weight:400; padding:10px 1px 9px; border-bottom:2px solid transparent; cursor:pointer; white-space:nowrap; }
      .sp-tab:hover { color:var(--text); }
      .sp-tab-active { color:var(--text); font-weight:600; border-bottom-color:var(--blue); }
      .sp-main { flex:1; min-height:0; overflow:auto; padding:20px 24px 24px; }
      .sp-main > div { min-width:0; }
      .sp-page { display:flex; flex-direction:column; gap:var(--gap); width:100%; max-width:1680px; margin:0 auto; min-width:0; }
      .sp-footer { display:flex; align-items:center; gap:12px; padding:6px 24px; background:var(--bg); border-top:1px solid var(--line); font-size:var(--fs-aux); color:var(--text-2); flex-shrink:0; }
      .sp-footer-right { margin-left:auto; color:var(--text-3); }
      .sp-toast { position:fixed; right:24px; bottom:44px; z-index:80; display:flex; align-items:center; gap:10px; max-width:560px; padding:10px 14px; border-radius:var(--radius); background:var(--inset); border:1px solid var(--line-strong); border-left:3px solid var(--text-3); color:var(--text); font-size:var(--fs-aux); box-shadow:0 8px 28px rgba(0,0,0,.4); }
      .sp-toast-error { border-left-color:var(--red); }
      .sp-toast-ok { border-left-color:var(--green); }
      .sp-toast button { border:none; background:transparent; color:var(--text-2); cursor:pointer; font-size:var(--fs-card); line-height:1; padding:0 2px; }

      /* ---------- html pattern: report body ---------- */
      .sp-md { display:flex; flex-direction:column; gap:8px; font-size:var(--fs-body); line-height:1.75; color:var(--text); max-width:960px; width:100%; margin:0 auto; }
      .sp-md h1, .sp-md h2, .sp-md h3 { font-size:var(--fs-card); font-weight:600; color:var(--text); margin-top:8px; }
      .sp-md h1 { font-size:var(--fs-page); }
      .sp-md p { margin:0; }
      .sp-md li { margin-left:18px; }
      .sp-md code { font-family:var(--font-mono); background:var(--inset); padding:1px 5px; border-radius:4px; font-size:var(--fs-aux); }
      .sp-md pre { background:var(--inset); padding:12px; border-radius:var(--radius); overflow-x:auto; font-family:var(--font-mono); font-size:var(--fs-aux); line-height:1.6; }
      .sp-md table { width:100%; border-collapse:collapse; font-size:var(--fs-aux); }
      .sp-md th, .sp-md td { border-bottom:1px solid var(--line); padding:6px 8px; text-align:left; vertical-align:top; }

      /* ---------- atoms ---------- */
      .sp-card { background:var(--surface); border-radius:var(--radius); padding:var(--card-pad); min-width:0; }
      .sp-card-head { display:flex; align-items:center; flex-wrap:wrap; gap:8px 10px; margin-bottom:var(--s3); min-height:20px; }
      .sp-card-title { font-size:var(--fs-card); font-weight:600; color:var(--text); }
      .sp-card-sub { font-size:var(--fs-aux); color:var(--text-2); }
      .sp-kpi { flex:1 1 160px; min-width:150px; background:var(--surface); border-radius:var(--radius); padding:var(--card-pad); display:flex; flex-direction:column; gap:5px; min-height:86px; }
      .sp-kpi-label { font-size:var(--fs-aux); color:var(--text-2); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
      .sp-kpi-value { font-size:var(--fs-page); font-weight:600; font-family:var(--font-mono); line-height:1.35; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
      .sp-kpi-sub { font-size:var(--fs-aux); color:var(--text-2); white-space:normal; overflow-wrap:anywhere; line-height:1.5; }
      .sp-badge { display:inline-flex; align-items:center; padding:1px 7px; border-radius:4px; font-size:var(--fs-aux); line-height:1.55; white-space:nowrap; font-weight:500; border:1px solid transparent; flex-shrink:0; }
      .sp-badge-info { color:var(--blue-text); background:var(--blue-soft); }
      .sp-badge-risk { color:var(--red-text); background:var(--red-soft); }
      .sp-badge-warn { color:var(--amber-text); background:var(--amber-soft); }
      .sp-badge-neutral { color:var(--text-2); background:var(--inset); }
      .sp-tag { display:inline-block; padding:0 6px; line-height:19px; border-radius:4px; font-size:var(--fs-aux); color:var(--text-2); background:var(--inset); white-space:nowrap; max-width:100%; overflow:hidden; text-overflow:ellipsis; }
      .sp-btn { border:1px solid var(--line-strong); border-radius:6px; background:var(--surface); color:var(--text); font-size:var(--fs-aux); font-weight:500; padding:6px 12px; line-height:1.45; cursor:pointer; white-space:nowrap; display:inline-flex; align-items:center; justify-content:center; gap:5px; }
      .sp-btn:hover:not(:disabled) { background:var(--inset); }
      .sp-btn:disabled { opacity:.45; cursor:default; }
      .sp-btn:focus-visible, .sp-tab:focus-visible, .sp-root input:focus-visible, .sp-root select:focus-visible, .sp-root textarea:focus-visible { outline:1px solid var(--blue); outline-offset:1px; }
      .sp-btn-primary { background:var(--blue); border-color:var(--blue); color:var(--white); font-weight:600; }
      .sp-btn-primary:hover:not(:disabled) { background:var(--blue-hover); border-color:var(--blue-hover); }
      .sp-btn-danger { background:transparent; border-color:transparent; color:var(--red-text); }
      .sp-btn-danger:hover:not(:disabled) { background:var(--red-soft); color:var(--red-text); }
      .sp-btn-ghost { background:transparent; border-color:transparent; color:var(--blue-text); padding-left:6px; padding-right:6px; }
      .sp-btn-ghost:hover:not(:disabled) { background:var(--blue-soft); color:var(--blue-text); }
      .sp-btn-sm { padding:3px 8px; font-size:var(--fs-aux); line-height:1.4; }
      .sp-notice { display:flex; flex-direction:column; align-items:flex-start; gap:6px; padding:12px 16px; border-radius:var(--radius); border-left:3px solid var(--line-strong); background:var(--surface); color:var(--text-2); font-size:var(--fs-body); }
      .sp-notice-title { color:var(--text); font-size:var(--fs-card); font-weight:600; }
      .sp-notice-body { line-height:1.65; word-break:break-word; max-width:100%; }
      .sp-notice-info { border-left-color:var(--blue); background:var(--blue-soft); }
      .sp-notice-warn { border-left-color:var(--amber); background:var(--amber-soft); }
      .sp-notice-warn .sp-notice-title { color:var(--amber-text); }
      .sp-notice-error { border-left-color:var(--red); background:var(--red-soft); }
      .sp-notice-error .sp-notice-title { color:var(--red-text); }
      .sp-notice-empty { border-left-color:transparent; background:var(--surface); }
      .sp-notice-empty .sp-notice-title { color:var(--text-2); font-weight:500; font-size:var(--fs-body); }
      .sp-bar { height:6px; border-radius:3px; background:var(--inset); overflow:hidden; flex:1; min-width:32px; }
      .sp-bar-fill { height:100%; border-radius:3px; background:var(--blue); }
      .sp-skeleton { display:flex; flex-direction:column; gap:8px; padding:4px 0; }
      .sp-skeleton-row { border-radius:4px; background:linear-gradient(90deg,var(--surface) 0%,var(--inset) 50%,var(--surface) 100%); background-size:200% 100%; animation:sp-shimmer 1.4s ease-in-out infinite; }
      @keyframes sp-shimmer { 0% { background-position:200% 0; } 100% { background-position:-200% 0; } }
      @keyframes sp-pulse { 0%,100% { opacity:1; } 50% { opacity:.3; } }

      /* ---------- page header / toolbars ---------- */
      .sp-pagehead { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:10px 16px; min-height:34px; }
      .sp-pagehead-main { display:flex; align-items:baseline; gap:12px; flex-wrap:wrap; min-width:0; }
      .sp-page-title { margin:0; font-size:var(--fs-page); font-weight:600; color:var(--text); letter-spacing:.1px; white-space:nowrap; }
      .sp-page-sub { font-size:var(--fs-aux); color:var(--text-2); }
      .sp-pagehead-actions { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
      .sp-toolbar { display:flex; align-items:center; gap:8px 10px; flex-wrap:wrap; }
      .sp-toolbar-label { font-size:var(--fs-aux); color:var(--text-2); white-space:nowrap; }
      .sp-spacer { flex:1 1 auto; }
      .sp-row-click { cursor:pointer; }
      .sp-stack { display:flex; flex-direction:column; gap:var(--gap); }
      .sp-section-title { font-size:var(--fs-card); font-weight:600; color:var(--text); }
      .sp-hint { font-size:var(--fs-aux); color:var(--text-2); line-height:1.6; }
      .sp-num { font-family:var(--font-mono); font-variant-numeric:tabular-nums; }
      .sp-link { color:var(--blue-text); background:none; border:none; padding:0; cursor:pointer; font:inherit; }
      .sp-link:hover { text-decoration:underline; }

      /* ---------- form controls ---------- */
      .sp-input, .sp-select { background:var(--inset); border:1px solid var(--line-strong); border-radius:6px; color:var(--text); font-size:var(--fs-body); padding:6px 10px; height:32px; outline:none; min-width:0; }
      .sp-select { cursor:pointer; }
      .sp-input:focus, .sp-select:focus { border-color:var(--blue); box-shadow:0 0 0 2px var(--blue-soft); }
      .sp-input::placeholder { color:var(--text-3); }
      .sp-check { accent-color:var(--blue); vertical-align:middle; }
      .sp-switch { appearance:none; width:30px; height:16px; border-radius:8px; background:var(--inset); border:1px solid var(--line-strong); position:relative; cursor:pointer; transition:background .15s; flex-shrink:0; }
      .sp-switch::after { content:""; position:absolute; top:2px; left:2px; width:10px; height:10px; border-radius:50%; background:var(--text-2); transition:left .15s, background .15s; }
      .sp-switch:checked { background:var(--blue); border-color:var(--blue); }
      .sp-switch:checked::after { left:16px; background:var(--white); }
      .sp-filter { display:inline-flex; align-items:center; border:1px solid var(--line-strong); border-radius:6px; overflow:hidden; }
      .sp-filter button { border:none; background:transparent; color:var(--text-2); font-size:var(--fs-aux); padding:5px 10px; cursor:pointer; white-space:nowrap; }
      .sp-filter button:hover { color:var(--text); }
      .sp-filter button.on { background:var(--blue-soft); color:var(--blue-text); font-weight:500; }

      /* ---------- tables ---------- */
      .sp-table-wrap { overflow:auto; min-height:0; border-radius:var(--radius); }
      .sp-table { width:100%; border-collapse:collapse; table-layout:fixed; font-size:var(--fs-body); }
      .sp-table th { position:sticky; top:0; z-index:1; background:var(--surface); color:var(--text-2); font-size:var(--fs-aux); font-weight:500; text-align:left; padding:8px 8px; border-bottom:1px solid var(--line); white-space:normal; line-height:1.4; overflow:hidden; overflow-wrap:anywhere; vertical-align:bottom; }
      .sp-table td { padding:9px 8px; border-bottom:1px solid var(--line); vertical-align:middle; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; color:var(--text); }
      .sp-table tbody tr:hover td { background:rgba(255,255,255,.025); }
      .sp-table tbody tr[tabindex] { cursor:pointer; }
      .sp-table tbody tr[tabindex]:focus-visible { outline:1px solid var(--blue); outline-offset:-1px; }
      .sp-table tr.sp-selected td { background:var(--blue-soft); }
      .sp-table .num { text-align:right; font-family:var(--font-mono); font-size:var(--fs-aux); }
      .sp-table th.num, .sp-table td.num { padding-left:4px; padding-right:4px; }
      .sp-table .wrap { white-space:normal; overflow-wrap:anywhere; }
      .sp-table .muted { color:var(--text-2); }
      .sp-table .strong { font-weight:500; color:var(--text); }
      .sp-table .code { color:var(--blue-text); font-family:var(--font-mono); font-size:var(--fs-aux); }
      .sp-table-sm th { position:static; padding:6px 6px; }
      .sp-table-sm td { padding:7px 6px; }

      /* ---------- dashboard / split ---------- */
      .sp-split { display:grid; grid-template-columns:minmax(0,58fr) minmax(0,42fr); gap:var(--gap); align-items:start; }
      .sp-grid-2 { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:var(--gap); align-items:start; }
      .sp-grid-3 { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:var(--gap); align-items:start; }
      .sp-grid-auto { display:grid; grid-template-columns:repeat(auto-fit,minmax(320px,1fr)); gap:var(--gap); align-items:start; }
      .sp-kpis { display:flex; flex-wrap:wrap; gap:var(--gap); }
      @media (max-width: 1280px) { .sp-split { grid-template-columns:minmax(0,1fr); } .sp-grid-3 { grid-template-columns:repeat(2,minmax(0,1fr)); } }
      @media (max-width: 960px) { .sp-grid-2, .sp-grid-3, .sp-grid-auto { grid-template-columns:minmax(0,1fr); } }
      .sp-tile-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(132px,1fr)); gap:8px; }
      .sp-tile { background:var(--inset); border-radius:6px; padding:9px 11px; display:flex; flex-direction:column; gap:3px; min-width:0; }
      .sp-tile-label { font-size:var(--fs-aux); color:var(--text-2); white-space:normal; overflow-wrap:anywhere; line-height:1.45; }
      .sp-tile-value { font-size:var(--fs-card); font-weight:600; font-family:var(--font-mono); white-space:normal; overflow-wrap:anywhere; line-height:1.4; }
      .sp-inset { background:var(--inset); border-radius:var(--radius); padding:12px 14px; min-width:0; }
      .sp-kv { display:grid; grid-template-columns:auto minmax(0,1fr); gap:6px 14px; font-size:var(--fs-aux); align-items:baseline; }
      .sp-kv dt { color:var(--text-2); margin:0; white-space:nowrap; }
      .sp-kv dd { margin:0; color:var(--text); min-width:0; overflow-wrap:anywhere; }
      .sp-list { display:flex; flex-direction:column; gap:8px; }
      .sp-rule { height:1px; background:var(--line); border:none; margin:0; }
      .sp-price-legend { display:flex; flex-wrap:wrap; gap:4px 14px; font-size:var(--fs-aux); font-family:var(--font-mono); margin-top:8px; }

      /* ---------- dialogs ---------- */
      .sp-scrim { position:fixed; inset:0; background:var(--scrim); z-index:50; display:flex; align-items:center; justify-content:center; padding:24px; }
      .sp-dialog { width:min(560px,100%); max-height:88vh; overflow:auto; background:var(--surface); border:1px solid var(--line-strong); border-radius:10px; padding:20px; display:flex; flex-direction:column; gap:14px; text-align:left; }
      .sp-dialog-title { font-size:var(--fs-card); font-weight:600; color:var(--text); }
      .sp-dialog-sub { font-size:var(--fs-aux); color:var(--text-2); margin-top:4px; }
      .sp-field-label { display:block; font-size:var(--fs-aux); color:var(--text-2); margin-bottom:4px; }

      /* ---------- misc compat ---------- */
      .sp-ellipsis { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
      .sp-scroll-y { overflow-y:auto; overflow-x:hidden; }
      main { scrollbar-gutter:stable; }

      /* ---------- forms, dialogs, positions ---------- */
      .sp-dialog { padding:0; gap:0; overflow:hidden; border-radius:12px; box-shadow:none; text-align:left; }
      .sp-dialog-head { display:flex; align-items:center; gap:8px; padding:16px 20px; border-bottom:1px solid var(--line); flex-wrap:wrap; }
      .sp-dialog-body { padding:16px 20px; display:flex; flex-direction:column; gap:12px; overflow:auto; min-height:0; }
      .sp-dialog-foot { display:flex; justify-content:flex-end; gap:8px; padding:12px 20px; border-top:1px solid var(--line); flex-wrap:wrap; }
      .sp-dialog-x { margin-left:auto; border:0; background:transparent; color:var(--text-2); font-size:18px; line-height:1; cursor:pointer; padding:4px 6px; }
      .sp-dialog-x:hover { color:var(--text); }
      .sp-form-grid { display:grid; grid-template-columns:1fr 1fr; gap:12px; }
      .sp-field { display:flex; flex-direction:column; min-width:0; }
      .sp-field .sp-input { width:100%; box-sizing:border-box; }
      .sp-field-hint { font-size:var(--fs-aux); color:var(--text-3); margin-top:4px; line-height:1.5; }
      .sp-form-error { font-size:var(--fs-aux); color:var(--red-text); background:var(--red-soft); border-radius:6px; padding:8px 10px; white-space:pre-wrap; line-height:1.6; }
      .sp-textarea { width:100%; box-sizing:border-box; min-height:88px; resize:vertical; background:var(--inset); border:1px solid var(--line-strong); border-radius:6px; color:var(--text); font-family:var(--font-mono); font-size:var(--fs-aux); padding:8px 10px; outline:none; }
      .sp-picker { margin-top:6px; border:1px solid var(--line); border-radius:8px; max-height:208px; overflow:auto; background:var(--inset); }
      .sp-picker-item { display:grid; grid-template-columns:64px minmax(0,1fr) 72px 72px; align-items:center; gap:8px; width:100%; border:0; border-bottom:1px solid var(--line); background:transparent; color:var(--text); padding:8px 10px; cursor:pointer; font-size:var(--fs-body); text-align:left; }
      .sp-picker-item:hover { background:var(--surface); }
      .sp-code { font-family:var(--font-mono); color:var(--blue-text); font-size:var(--fs-aux); }
      .sp-picker-num { font-family:var(--font-mono); text-align:right; font-size:var(--fs-aux); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
      .sp-picked { display:flex; align-items:center; gap:8px; margin-top:8px; padding:8px 10px; background:var(--inset); border-radius:6px; font-size:var(--fs-body); flex-wrap:wrap; }
      .sp-quote { padding:10px 12px; background:var(--inset); border-radius:8px; font-size:var(--fs-aux); line-height:1.7; color:var(--text-2); }
      .sp-quote-row { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
      .sp-inline-actions { display:flex; gap:6px; flex-wrap:wrap; margin-top:6px; }
      .sp-chipbtn { border:0; background:var(--surface); color:var(--blue-text); border-radius:6px; font-size:var(--fs-aux); padding:3px 8px; cursor:pointer; }
      .sp-chipbtn:hover { background:var(--blue-soft); }
      .sp-linkbtn { background:none; border:0; color:var(--blue-text); font-size:var(--fs-aux); cursor:pointer; padding:0; }
      .sp-linkbtn:hover { text-decoration:underline; }
      .sp-iconbtn { border:0; background:transparent; color:var(--text-2); font-size:var(--fs-aux); cursor:pointer; padding:2px 6px; border-radius:4px; white-space:nowrap; }
      .sp-iconbtn:hover { background:var(--inset); color:var(--text); }
      .sp-iconbtn.danger { color:var(--red-text); }
      .sp-iconbtn.info { color:var(--blue-text); }
      .sp-iconbtn.on { background:var(--blue-soft); color:var(--blue-text); }
      .sp-subcard { background:var(--inset); border-radius:8px; padding:12px 14px; min-width:0; }
      .sp-list-col { display:flex; flex-direction:column; gap:6px; }
      .sp-advice-one { font-size:var(--fs-body); line-height:1.65; background:var(--inset); border-radius:8px; padding:10px 12px; color:var(--text); }
      .sp-advice-note { font-size:var(--fs-aux); color:var(--text-2); line-height:1.6; }
      .sp-tile-label { font-size:var(--fs-aux); color:var(--text-2); white-space:normal; overflow-wrap:anywhere; line-height:1.45; }
      .sp-tile-value { font-size:var(--fs-card); font-weight:600; font-family:var(--font-mono); margin-top:3px; white-space:normal; overflow-wrap:anywhere; line-height:1.4; }
      .sp-tile-sub { font-size:var(--fs-aux); color:var(--text-3); margin-top:2px; line-height:1.5; }
      .sp-dot-led { width:6px; height:6px; border-radius:50%; display:inline-block; background:var(--text-3); flex-shrink:0; }
      .sp-dot-led.on { background:var(--blue); }
      .sp-text-btn { display:inline-flex; align-items:center; gap:6px; border:0; background:transparent; color:var(--text-2); font-size:var(--fs-aux); cursor:pointer; padding:2px 0; }
      .sp-text-btn.on { color:var(--blue-text); }
      .sp-view-tabs { display:inline-flex; background:var(--inset); border-radius:8px; padding:2px; gap:2px; }
      .sp-view-tab { border:0; background:transparent; color:var(--text-2); font-size:var(--fs-aux); padding:4px 10px; border-radius:6px; cursor:pointer; white-space:nowrap; }
      .sp-view-tab.on { background:var(--surface); color:var(--text); font-weight:600; }
      .sp-tile-grid-tight { display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:8px; }
      .sp-mono { font-family:var(--font-mono); }
      .sp-muted { color:var(--text-2); }
      .sp-strong { color:var(--text); font-weight:600; }
      .sp-blue { color:var(--blue-text); }
      .sp-amber { color:var(--amber); }
      .sp-red { color:var(--red-text); }
      .sp-cell-actions { display:flex; gap:2px; flex-wrap:nowrap; white-space:nowrap; }
      .sp-event { padding:8px 10px; background:var(--inset); border-radius:6px; font-size:var(--fs-aux); }
      .sp-event-head { display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-bottom:3px; }
      .sp-ellipsis { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
      .sp-nowrap { white-space:nowrap; }
      .sp-grow { flex:1; }
      /* ---------- analysis tab ---------- */
      .sp-blue-strong { color:var(--blue-text); font-weight:600; }
      .sp-amber-strong { color:var(--amber-text); font-weight:600; }
      .sp-danger-text { color:var(--red-text); font-weight:600; }
      .sp-line { font-size:var(--fs-body); color:var(--text-2); line-height:1.65; word-break:break-word; }
      .sp-price-track { padding:10px 6px 4px; }
      .sp-price-track-track { position:relative; height:22px; }
      .sp-price-track-bar { position:absolute; left:0; right:0; top:8px; height:6px; border-radius:3px; opacity:.55; }
      .sp-price-mark { position:absolute; top:5px; width:12px; height:12px; margin-left:-6px; transform:translateX(-50%); box-sizing:border-box; border-radius:50%; border:2px solid var(--surface); pointer-events:none; }
      .sp-price-mark.stop { background:var(--amber); }
      .sp-price-mark.cost { background:var(--text-2); }
      .sp-price-mark.price { background:var(--text); }
      .sp-price-mark.tp { background:var(--blue-text); }
      .sp-price-legend-item { font-weight:400; }
      .sp-price-legend-item.stop { color:var(--amber); }
      .sp-price-legend-item.cost { color:var(--text-2); }
      .sp-price-legend-item.price { color:var(--text); font-weight:700; }
      .sp-price-legend-item.tp { color:var(--blue-text); font-weight:600; }
      .sp-price-legend-item.out { opacity:.55; }
      .sp-strategy { margin-top:12px; }
      .sp-strategy-head { display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:8px; }
      .sp-strategy-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; align-items:stretch; }
      .sp-strategy-card { border:1px solid var(--line); border-left:3px solid var(--line-strong); border-radius:8px; padding:10px 12px; display:flex; flex-direction:column; gap:5px; min-width:0; background:var(--inset); }
      .sp-strategy-card.on.info { border-left-color:var(--blue); background:var(--blue-soft); }
      .sp-strategy-card.on.risk { border-left-color:var(--red); background:var(--red-soft); }
      .sp-strategy-title { font-size:var(--fs-card); font-weight:600; color:var(--text-2); }
      .sp-strategy-card.on.info .sp-strategy-title { color:var(--blue-text); }
      .sp-strategy-card.on.risk .sp-strategy-title { color:var(--red-text); }
      .sp-analysis-quote { display:flex; align-items:baseline; flex-wrap:wrap; gap:4px 14px; margin-top:8px; font-size:var(--fs-aux); font-family:var(--font-mono); color:var(--text-2); }
      .sp-analysis-grid { display:grid; grid-template-columns:minmax(0,1.15fr) minmax(0,1fr); gap:12px; align-items:start; }
      .sp-analysis-detail { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1.3fr); gap:12px; align-items:start; margin-top:12px; }
      .sp-analysis-stats { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:4px 10px; }
      .sp-analysis-stat { display:flex; align-items:baseline; justify-content:space-between; gap:6px; min-width:0; padding:3px 0; border-bottom:1px dashed var(--line); }
      .sp-analysis-stat-k { color:var(--text-2); font-size:var(--fs-aux); white-space:nowrap; }
      .sp-analysis-stat-v { color:var(--text); font-family:var(--font-mono); font-size:var(--fs-aux); font-weight:600; white-space:nowrap; text-align:right; }
      .sp-analysis-score-row { display:flex; align-items:center; gap:8px; }
      .sp-evidence-item { font-size:var(--fs-body); color:var(--text-2); line-height:1.6; padding-left:8px; border-left:2px solid var(--line-strong); }
      .sp-risk-item { font-size:var(--fs-body); color:var(--text-2); line-height:1.6; padding-left:8px; border-left:2px solid var(--amber); }
      @media (max-width: 1180px) { .sp-analysis-grid, .sp-analysis-detail { grid-template-columns:minmax(0,1fr); } }
      @media (max-width: 760px) { .sp-strategy-grid { grid-template-columns:minmax(0,1fr); } }
      .sp-up { color:var(--red); }
      .sp-down { color:var(--green); }
      .sp-break { overflow-wrap:anywhere; word-break:break-word; }
      .sp-clip-2 { display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; white-space:normal; line-height:1.55; overflow-wrap:anywhere; }
      .sp-report-select { min-width:260px; max-width:100%; }
      .sp-table th.num { font-family:var(--font-sans); }
      .sp-table-dense th { padding:6px 6px; }
      .sp-table-dense td { padding:7px 6px; }
      .sp-table tbody tr:last-child td { border-bottom:none; }
      .sp-eq-chart { display:block; width:100%; }
      .sp-eq-grid { stroke:var(--line); stroke-width:1; }
      .sp-eq-tick { fill:var(--text-3); font-family:var(--font-mono); font-size:var(--fs-aux); }
      .sp-md-strong { color:var(--text); font-weight:600; }
      .sp-md-li { display:flex; gap:7px; align-items:baseline; }
      .sp-md-bullet { color:var(--blue); flex-shrink:0; }
      .sp-md-quote { color:var(--text-2); padding:8px 12px; border-left:2px solid var(--blue); background:var(--inset); border-radius:6px; }
      .sp-md-hr { border:none; border-top:1px solid var(--line); margin:10px 0; }
      .sp-md-table { overflow-x:auto; margin:6px 0; }
      .sp-md th { color:var(--text-2); font-weight:600; white-space:nowrap; }
      .sp-md td { color:var(--text); }
      .sp-backtest-layout { display:grid; grid-template-columns:300px minmax(0,1fr); gap:var(--gap); align-items:start; }
      .sp-backtest-right { display:flex; flex-direction:column; gap:var(--gap); min-width:0; }
      .sp-regime-layout { display:grid; grid-template-columns:minmax(0,1.45fr) minmax(0,1fr); gap:var(--gap); align-items:start; }
      .sp-regime-rank, .sp-regime-chart { min-width:0; }
      .sp-regime-detail-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px 16px; }
      .sp-regime-detail-item { display:flex; flex-direction:column; gap:2px; min-width:0; }
      .sp-regime-detail-k { font-size:var(--fs-aux); color:var(--text-2); }
      .sp-regime-detail-v { font-size:var(--fs-body); font-family:var(--font-mono); color:var(--text); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
      .sp-strength-chart { display:flex; flex-direction:column; gap:6px; }
      .sp-strength-row { display:flex; align-items:center; gap:10px; height:26px; padding:0 8px; border-radius:6px; cursor:pointer; transition:background .12s; }
      .sp-strength-row:hover { background:var(--surface-2, var(--inset)); }
      .sp-strength-row.on { background:var(--blue-soft); }
      .sp-strength-rank { width:24px; flex-shrink:0; text-align:right; font-family:var(--font-mono); font-size:var(--fs-aux); color:var(--text-3); }
      .sp-strength-name { width:88px; flex-shrink:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-size:var(--fs-body); color:var(--text-2); }
      .sp-strength-bar { flex:1; min-width:40px; display:flex; }
      .sp-strength-row.on .sp-strength-name { color:var(--text); font-weight:600; }
      .sp-strength-row.on .sp-bar-fill { background:var(--blue-text); }
      .sp-strength-val { width:48px; flex-shrink:0; text-align:right; font-family:var(--font-mono); font-size:var(--fs-aux); color:var(--text-2); }
      .sp-strength-row.on .sp-strength-val { color:var(--blue-text); }
      .sp-regime-summary { font-size:var(--fs-body); line-height:1.75; color:var(--text); }
      .sp-regime-mainline { margin-top:10px; display:flex; align-items:baseline; flex-wrap:wrap; gap:4px; font-size:var(--fs-body); }
      .sp-src-priority { margin-bottom:10px; }
      .sp-src-kv { margin-top:2px; }
      .sp-src-env dt { white-space:normal; }
      @media (max-width:1460px) { .sp-backtest-layout, .sp-regime-layout { grid-template-columns:minmax(0,1fr); } }
      @media (max-width:760px) { .sp-regime-detail-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
`

    /* ---------------------------------------------------------------- atoms */
    function Panel(props) {
      return h('section', { className: `sp-card${props.className ? ` ${props.className}` : ''}`, style: props.style }, props.children)
    }
    /** KPI card: auxiliary label, one 18/600 figure, optional 12px note. No borders, no accent strokes. */
    function Card(props) {
      return h('div', { className: 'sp-kpi', style: props.style }, [
        h('div', { key: 'l', className: 'sp-kpi-label' }, props.label),
        h('div', { key: 'v', className: 'sp-kpi-value', style: props.color ? { color: props.color } : undefined }, props.value),
        props.sub ? h('div', { key: 's', className: 'sp-kpi-sub' }, props.sub) : null,
      ])
    }
    function badgeTone(color) {
      const c = String(color ?? '')
      if (!color) return 'info'
      if (c === C.err || c === C.up || c === ACT.clear || c === 'var(--red)') return 'risk'
      if (c === C.accent || c === C.target || c === ACT.add || c === ACT.t || c === 'var(--blue)') return 'info'
      return 'neutral'
    }
    /** Semantic pill: info (blue) / risk (red) / warn (amber, only for explicit risk hints) / neutral. */
    function Badge(props) {
      const tone = props.tone ?? badgeTone(props.color)
      return h('span', { className: `sp-badge sp-badge-${tone}`, style: props.style, title: props.title || undefined }, props.children)
    }
    function Btn(props) {
      const variant = props.variant === 'primary' ? ' sp-btn-primary' : props.variant === 'danger' ? ' sp-btn-danger' : props.variant === 'ghost' ? ' sp-btn-ghost' : ''
      const size = props.small ? ' sp-btn-sm' : ''
      return h('button', {
        type: 'button', onClick: props.onClick, disabled: props.disabled, title: props.title,
        className: `sp-btn${variant}${size}${props.className ? ` ${props.className}` : ''}`, style: props.style,
      }, props.children)
    }
    function Notice(props) {
      const tone = props.tone ?? (props.error ? 'error' : (props.warn ? 'warn' : ''))
      const raw = String(props.title ?? '').replace(/^⚠\s*/, '')
      const title = tone === 'error' ? `⚠ ${raw}` : tone === 'warn' ? `⚠ ${raw}` : raw
      return h('div', { className: `sp-notice${tone ? ` sp-notice-${tone}` : ' sp-notice-empty'}`, style: props.style }, [
        h('div', { key: 't', className: 'sp-notice-title' }, title),
        props.body ? h('div', { key: 'b', className: 'sp-notice-body' }, props.body) : null,
        props.onRetry ? h('div', { key: 'a' }, h(Btn, { onClick: props.onRetry }, props.retryLabel ?? '重试')) : null,
      ])
    }
    /** Risk notice helper: block → red, warn → amber, info → neutral/blue. */
    function RiskNotice(props) {
      const tone = props.tone === 'block' || props.tone === 'error' || props.tone === 'danger' ? 'error' : props.tone === 'warn' ? 'warn' : 'info'
      return h(Notice, { title: props.title, body: props.body, tone: props.tone === 'info' || props.tone === 'muted' ? '' : tone, style: props.style })
    }
    function Bar(props) {
      // Horizontal meter 0..100; track is inset, fill uses the single UI accent unless a risk tone is explicit.
      const v = Math.max(0, Math.min(100, num(props.value) ?? 0))
      return h('div', { className: 'sp-bar', style: props.style },
        h('div', { className: 'sp-bar-fill', style: Object.assign({ width: `${v}%` }, props.color ? { background: props.color } : null) }))
    }
    /** Generic page head: title 18/600 + optional 12px note, actions right aligned. */
    function PageHeader(props) {
      return h('div', { className: 'sp-pagehead' }, [
        h('div', { key: 'm', className: 'sp-pagehead-main' }, [
          h('h1', { key: 't', className: 'sp-page-title' }, props.title),
          props.sub ? h('span', { key: 's', className: 'sp-page-sub' }, props.sub) : null,
        ]),
        props.children ? h('div', { key: 'a', className: 'sp-pagehead-actions' }, props.children) : null,
      ])
    }
    /** Card title row; children go to the right side as compact actions. */
    function PanelHead(props) {
      return h('div', { className: 'sp-card-head', style: props.style }, [
        props.title ? h('span', { key: 't', className: 'sp-card-title' }, props.title) : null,
        props.sub ? h('span', { key: 's', className: 'sp-card-sub' }, props.sub) : null,
        props.tag ?? null,
        props.children ? h('div', { key: 'a', className: 'sp-toolbar', style: { marginLeft: 'auto' } }, props.children) : null,
      ])
    }
    /** Small key/value tile used inside inset blocks. */
    function Tile(props) {
      return h('div', { className: 'sp-tile', style: props.style }, [
        h('div', { key: 'l', className: 'sp-tile-label' }, props.label),
        h('div', { key: 'v', className: 'sp-tile-value', style: props.color ? { color: props.color } : undefined }, props.value),
      ])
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

    /** Shell top bar: brand + page name + update/refresh, followed by one quiet status row. */
    function MarketStatusBar(props) {
      const { market, health, healthError, busy, job, elapsedText, lastUpdated, onRefreshHealth, onRefresh, refreshing, subtitle, t } = props
      const ms = market ?? {}
      const allow = ms.allow_new_positions === true
      const cap = num(ms.max_total_position_pct) ?? 0
      const dbOk = health?.database?.ok === true
      const engOk = health?.engine?.ok === true
      const quotes = (health?.quotes?.priority ?? []).join(' → ') || '—'
      const dot = (color, extra) => h('span', { key: 'd', className: 'sp-dot', style: { background: color, ...(extra || {}) } })
      const item = (key, children, style) => h('span', { key, className: 'sp-status-item', style }, children)
      return h('header', { className: 'sp-topbar' }, [
        h('div', { key: 'main', className: 'sp-topbar-main' }, [
          h('div', { key: 'brand', className: 'sp-brand' }, [
            h('span', { key: 'logo', className: 'sp-logo' }, 'A'),
            h('span', { key: 'name', className: 'sp-brand-name' }, 'A股选股与交易计划'),
            h('span', { key: 'sep', className: 'sp-brand-sep' }, '/'),
            h('span', { key: 'sub', className: 'sp-brand-page' }, subtitle ?? ''),
          ]),
          h('div', { key: 'right', className: 'sp-topbar-right' }, [
            busy ? h('span', { key: 'job', className: 'sp-running' }, [
              dot('var(--amber)'),
              `${job?.kind === 'screen' ? '选股' : job?.kind === 'track' ? '追踪' : '测试'}进行中 · ${elapsedText ?? ''}`,
            ]) : null,
            h('span', { key: 'upd', className: 'sp-updated' }, `${t('updatedAt')} ${lastUpdated ? timeText(lastUpdated) : '—'}`),
            h(Btn, { key: 'rf', onClick: onRefresh, disabled: refreshing }, refreshing ? t('refreshing') : t('refresh')),
          ]),
        ]),
        h('div', { key: 'status', className: 'sp-statusrow' }, [
          item('m', [
            dot('var(--amber)'),
            '大盘情绪',
            h('strong', { key: 'v' }, ms.label ?? '—'),
            ms.score !== null && ms.score !== undefined ? h('span', { key: 's', className: 'mono' }, `评分 ${fixed(ms.score, 1)}`) : null,
            ms.as_of ? h('span', { key: 'd', title: `运行日 ${ms.as_of}${ms.data_as_of && ms.data_as_of !== ms.as_of ? ` · 行情数据截至 ${ms.data_as_of}` : ''}`, className: 'mono' }, ms.as_of) : null,
          ]),
          item('p', [
            '建议总仓位',
            h('strong', { key: 'v', className: 'mono', style: { color: 'var(--blue)' } }, `≤ ${fixed(cap, 0)}%`),
            h('div', { key: 'b', style: { width: 64, display: 'flex' } }, h(Bar, { key: 'bar', value: cap })),
            allow ? h('span', { key: 'a' }, '允许新开仓') : h('span', { key: 'a', style: { color: 'var(--amber)' } }, '⛔ 禁止新开仓'),
          ]),
          h('span', { key: 'r', className: 'sp-status-item ellipsis', style: { flex: '1 1 160px', color: (ms.block_reasons ?? []).length > 0 ? 'var(--amber)' : undefined }, title: (ms.block_reasons ?? []).length > 0 ? (ms.block_reasons ?? []).join('；') : (ms.headline ?? '') },
            (ms.block_reasons ?? []).length > 0 ? `限制：${(ms.block_reasons ?? []).join('；')}` : (ms.headline ?? '')),
          item('eng', [dot(engOk ? 'var(--green)' : 'var(--red)'), '引擎'], undefined),
          item('db', [dot(dbOk ? 'var(--green)' : 'var(--red)'), '数据库']),
          item('q', [h('span', { key: 'q', title: `行情优先级：${quotes} · 东方财富 ${health?.quotes?.eastmoney_enabled ? '启用' : '停用'}` }, `行情 ${quotes}`)]),
          healthError ? h('span', { key: 'e', className: 'sp-status-item', style: { color: 'var(--amber)' } }, '⚠ 健康检查超时') : null,
          h('button', { key: 'rf', type: 'button', onClick: onRefreshHealth, title: '重新检查接口状态', className: 'sp-btn sp-btn-ghost sp-btn-sm', style: { padding: '0 4px' } }, '↻'),
        ]),
      ])
    }

    /** Skeleton shimmer block used for loading states. */
    function Skeleton(props) {
      const rows = props.rows ?? 6
      return h('div', { className: 'sp-skeleton' }, Array.from({ length: rows }, (_, i) => h('div', {
        key: i, className: 'sp-skeleton-row', style: { height: props.height ?? 18, width: i === 0 ? '38%' : `${88 - (i % 3) * 9}%` },
      })))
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
      if (tags.length === 0) return h('span', { className: 'sp-muted', style: { color: 'var(--text-3)' } }, '—')
      const full = props.title || tags.map((tg) => tg.label).join(' · ')
      // Reason labels are information, not price direction: one neutral tag style, wrap allowed inside the fixed column.
      return h('span', { title: full, className: 'sp-toolbar', style: { gap: 4, flexWrap: 'wrap', minWidth: 0 } }, tags.slice(0, 4).map((tg, i) =>
        h('span', { key: `${tg.label}-${i}`, className: 'sp-tag', style: { maxWidth: '100%', whiteSpace: 'normal', overflowWrap: 'anywhere', lineHeight: 1.5, textAlign: 'left' } }, tg.label)))
    }

    /** Core selection table; shared shell for executable and watch-only lists. */
    function StockTable(props) {
      const { plans, pickedCode, onPick, posByCode, marketStatus, watchMode } = props
      const cols = ['17%', '19%', '7%', '15%', '8%', '8%', '8.5%', '7.5%', '10%']
      const headers = watchMode
        ? ['股票', '核心入选理由', '现价', '观察区间', '止损参考', '第一目标', '盈亏比', '仓位', '状态']
        : ['股票', '核心入选理由', '现价', '建议买入区间', '止损价', '第一目标', '盈亏比', '仓位', '状态']
      const numCols = new Set([2, 3, 4, 5, 6, 7])
      return h('div', { className: 'sp-table-wrap', style: { flex: 1 } }, h('table', { className: 'sp-table' }, [
        h('colgroup', { key: 'cg' }, cols.map((w, i) => h('col', { key: i, style: { width: w } }))),
        h('thead', { key: 'h' }, h('tr', {}, headers.map((c, i) => h('th', { key: c, className: numCols.has(i) ? 'num' : undefined }, c)))),
        h('tbody', { key: 'b' }, plans.map((p) => {
          const tg = p.take_profit_targets ?? []
          const t1 = tg[0]
          const m = p.metrics ?? {}
          const st = planState(p, posByCode, marketStatus)
          const active = p.code === pickedCode
          const stTone = st === 'holding' ? 'info' : st === 'locked' ? 'risk' : 'neutral'
          const stLabel = st === 'holding' ? '持仓中' : st === 'watching' ? '待触发' : st === 'locked' ? '风控锁定 / 禁止开仓' : st === 'closed' ? '已结束' : st === 'expired' ? '已过期' : '观察'
          const chg = num(m.change_pct ?? p.change_pct)
          const turnover = num(m.turnover_rate)
          const industry = p.sector || m.sw_industry || ''
          return h('tr', {
            key: p.plan_id || p.code, onClick: () => onPick(p.code), ...rowProps(() => onPick(p.code)),
            'aria-selected': active, className: active ? 'sp-row-click sp-selected' : 'sp-row-click',
          }, [
            h('td', { key: 'n', title: `${p.code} ${p.name}${industry ? ' · ' + industry : ''}` }, [
              h('div', { key: 'c', className: 'sp-toolbar', style: { gap: 6, flexWrap: 'nowrap', alignItems: 'baseline' } }, [
                h('span', { key: 'code', className: 'code', style: { fontWeight: 500 } }, p.code),
                h('span', { key: 'nm', className: 'strong sp-ellipsis' }, p.name),
              ]),
              h('div', { key: 'sub', className: 'muted', style: { display: 'flex', flexWrap: 'wrap', columnGap: 6, rowGap: 0, marginTop: 2, fontSize: 'var(--fs-aux)', fontFamily: MONO, lineHeight: 1.5 } }, [
                industry ? h('span', { key: 'ind', title: industry }, industry) : null,
                chg !== null ? h('span', { key: 'chg', style: { color: toneOf(chg), flexShrink: 0 } }, signedPct(chg)) : null,
                turnover !== null ? h('span', { key: 'to', title: '换手率', style: { flexShrink: 0 } }, `换 ${fixed(turnover, 1)}%`) : null,
              ]),
            ]),
            h('td', { key: 'tags', className: 'wrap' }, h(ReasonTags, { tags: p.reason_tags, title: (p.reasons ?? []).join('；') || (p.reason_tags ?? []).map((x) => x.label).join(' · ') })),
            h('td', { key: 'px', className: 'num', title: fixed(p.current_price) }, fixed(p.current_price)),
            h('td', { key: 'zone', className: 'num', style: { color: 'var(--blue-text)', fontWeight: 500 }, title: `${p.entry_mode_label ?? ''} ${fixed(p.entry_range_low)} – ${fixed(p.entry_range_high)}` }, `${fixed(p.entry_range_low)}–${fixed(p.entry_range_high)}`),
            h('td', { key: 'sl', className: 'num', style: { color: 'var(--amber)' } }, fixed(p.stop_loss_price)),
            h('td', { key: 'tp1', className: 'num', title: p.real_target_basis ?? '' }, t1 ? fixed(t1.price) : '—'),
            h('td', { key: 'rr', className: 'num strong', title: p.real_target_basis ? `真实盈亏比：第一目标 ${fixed(p.real_first_rr ?? p.risk_reward_ratio, 2)}（${p.real_target_basis}）` : '' }, fixed(p.real_first_rr ?? p.risk_reward_ratio, 2)),
            h('td', { key: 'pos', className: 'num', style: { color: p.allocated_position_pct > 0 && st !== 'locked' ? 'var(--text)' : 'var(--text-2)' } }, `${fixed(st === 'locked' ? 0 : p.allocated_position_pct, 1)}%`),
            h('td', { key: 'st', className: 'wrap' }, h(Badge, { tone: stTone, title: st === 'locked' ? (p.blocked_reason || '顶部大盘风控：禁止新开仓 / 建议总仓位 ≤ 0%') : '' }, stLabel)),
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

    /** Full trade-plan detail card: key metrics, price ladder, batches, targets and discipline. Copy stays available here as a secondary action. */
    function TradePlanCard(props) {
      const { plan, market, onClose, onCopy, copied, wide, marketStatus } = props
      if (!plan) return null
      const locked = riskLocked(marketStatus, plan)
      const watchOnly = plan.watch_only === true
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
      const insetTitle = (label, key) => h('div', { key, className: 'sp-section-title', style: { marginBottom: 8 } }, label)
      const smallTh = (c, i, align) => h('th', { key: c, className: align ? 'num' : undefined, style: { position: 'static', padding: '6px 6px' } }, c)
      const smallTd = (key, value, opts) => h('td', { key, className: opts?.align ? 'num' : undefined, style: { padding: '7px 6px', color: opts?.color, whiteSpace: opts?.wrap ? 'normal' : undefined } }, value)
      return h('div', { style: { display: 'flex', flexDirection: 'column', minHeight: 0, gap: 12 } }, [
        h('div', { key: 'hd', className: 'sp-toolbar', style: { alignItems: 'flex-start', gap: '8px 12px' } }, [
          h('div', { key: 'l', style: { display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0, flex: '1 1 220px' } }, [
            h('div', { key: 't', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } }, [
              h('span', { key: 'nm', className: 'sp-section-title' }, plan.name),
              h('span', { key: 'c', className: 'sp-num', style: { color: 'var(--blue-text)', fontSize: 'var(--fs-aux)' } }, plan.code),
              h(Badge, { key: 'st', tone: locked ? (watchOnly ? 'neutral' : 'risk') : plan.actionable ? 'info' : 'neutral' }, locked ? '风控锁定 / 禁止开仓' : plan.actionable ? '可执行' : '观察'),
              plan.entry_mode_label ? h(Badge, { key: 'mode', tone: 'neutral' }, plan.entry_mode_label) : null,
              plan.real_target_basis ? h('span', { key: 'basis', className: 'sp-hint' }, `${watchOnly ? '参考目标' : '真实阻力'} ${plan.real_target_basis} · rr ${fixed(plan.real_first_rr ?? plan.risk_reward_ratio, 2)}`) : null,
            ]),
            h('div', { key: 'tags', style: { display: 'flex', gap: 4, flexWrap: 'wrap' } }, (plan.reason_tags ?? []).map((tg0, i) => h('span', { key: i, className: 'sp-tag' }, tg0.label))),
          ]),
          h('div', { key: 'r', style: { marginLeft: 'auto', display: 'flex', gap: 6, alignItems: 'center', flexShrink: 0 } }, [
            h(Btn, { key: 'copy', onClick: copy, title: '复制完整交易计划文本（含分批、止损、止盈、纪律）' }, copied === 'ok' ? '✓ 已复制' : copied === 'manual' ? '请按 Ctrl+C 复制' : copied === 'fail' ? '复制失败，请手动选择' : '一键复制交易计划'),
            onClose ? h('button', { key: 'x', type: 'button', onClick: onClose, 'aria-label': '关闭计划卡片', className: 'sp-btn sp-btn-ghost sp-btn-sm' }, '×') : null,
          ]),
        ]),
        locked ? h('div', { key: 'locked', className: `sp-notice sp-notice-${watchOnly ? 'empty' : 'error'}` }, [
          h('div', { key: 't', className: 'sp-notice-title' }, watchOnly ? '观察名单锁定：仅作技术结构与关键价位复盘 · 不生成交易计划 · 建议仓位 0%' : `⛔ 风控锁定：${marketStatus?.label ?? '弱势空仓'} · 建议总仓位 ≤ ${fixed(marketStatus?.max_total_position_pct, 0)}% · 禁止新开仓`),
          h('div', { key: 'd', className: 'sp-notice-body' }, plan.blocked_reason || (watchOnly ? '观察名单不生成交易计划、不分配仓位，仅保留关键价位用于技术结构复盘。' : '本计划今日不可执行、实际建议仓位为 0%，仅保留价位用于研究与条件跟踪；待大盘恢复允许做多后需重新评估。')),
        ]) : null,
        manualText !== null ? h('div', { key: 'manual', className: 'sp-notice sp-notice-info' }, [
          h('div', { key: 't', className: 'sp-notice-title' }, '当前内嵌浏览器不允许自动写入剪贴板：计划文本已选中，请按 Ctrl+C 复制（或手动全选复制）。'),
          h('textarea', { key: 'ta', readOnly: true, value: manualText, onFocus: (e) => e.target.select(), className: 'sp-input', style: { width: '100%', height: 96, fontFamily: MONO, fontSize: 'var(--fs-aux)', resize: 'vertical' } }),
        ]) : null,
        h('div', { key: 'body', style: { flex: 1, minHeight: 0, overflow: 'auto', display: 'flex', flexDirection: 'column', gap: 12 } }, [
          h('div', { key: 'tiles', className: 'sp-tile-grid' }, [
            ['现价', fixed(plan.current_price), undefined], [watchOnly ? '观察区间' : '买入区间', `${fixed(lo)}–${fixed(hi)}`, undefined],
            [watchOnly ? '止损参考' : '止损价', fixed(sl), 'var(--amber)'], ['止损幅度', pct(plan.stop_loss_pct, 2, false), 'var(--amber)'],
            ['第一目标', tp1 !== null ? fixed(tp1) : '—', undefined], ['真实盈亏比', `${fixed(plan.real_first_rr ?? plan.risk_reward_ratio, 2)} : 1`, undefined],
            ['建议仓位', `${fixed(locked ? 0 : plan.allocated_position_pct, 2)}%`, !locked && plan.allocated_position_pct > 0 ? 'var(--blue-text)' : undefined], ['计划股数', `${locked ? 0 : (plan.total_shares ?? 0)} 股`, locked ? 'var(--text-2)' : undefined],
            ['最大亏损', `${money(plan.max_loss_amount, 0)} 元`, 'var(--amber)'], ['评分', `${fixed(plan.score, 1)}（${plan.rating ?? '—'}）`, undefined],
          ].map(([k, v, color]) => h(Tile, { key: k, label: k, value: v, color }))),
          // price ladder: all targets share the single UI accent; only the stop uses amber; current price is white.
          h('div', { key: 'ladder', className: 'sp-inset' }, [
            insetTitle(watchOnly ? '关键价位参考（现价 / 观察区 / 止损参考 / 目标参考）' : '关键价位可视化（现价 / 买入区 / 止损 / 止盈）', 't'),
            h('div', { key: 'track', style: { position: 'relative', height: 34, margin: '0 4px' } }, [
              h('div', { key: 'base', style: { position: 'absolute', left: 0, right: 0, top: 15, height: 4, borderRadius: 2, background: 'var(--line-strong)' } }),
              h('div', { key: 'zone', title: `买入区 ${fixed(lo)}–${fixed(hi)}`, style: { position: 'absolute', top: 11, height: 12, borderRadius: 3, left: px(lo), width: `${Math.max(2, ((hi - lo) / span) * 100).toFixed(1)}%`, background: 'var(--blue-soft)', border: '1px solid var(--blue)' } }),
              ...(sl > 0 ? [h('div', { key: 'slm', title: `止损 ${fixed(sl)}`, style: { position: 'absolute', top: 6, left: px(sl), width: 2, height: 22, background: 'var(--amber)' } })] : []),
              ...tg.map((x, i) => h('div', { key: `tp${i}`, title: `目标${i + 1} ${fixed(x.price)} (+${fixed(x.gain_pct)}%)`, style: { position: 'absolute', top: 6, left: px(num(x.price) ?? price), width: 2, height: 22, background: 'var(--blue)', opacity: 0.4 + 0.6 * ((i + 1) / Math.max(1, tg.length)) } })),
              h('div', { key: 'now', title: `现价 ${fixed(price)}`, style: { position: 'absolute', top: 2, left: px(price), width: 10, height: 10, marginLeft: -5, borderRadius: 5, background: 'var(--text)', boxShadow: '0 0 0 2px var(--inset)' } }),
            ]),
            h('div', { key: 'legend', className: 'sp-price-legend', style: { justifyContent: 'flex-start', color: 'var(--text-2)' } }, [
              h('span', { key: 'now', style: { color: 'var(--text)', fontWeight: 600 } }, `现价 ${fixed(price)}`),
              h('span', { key: 'sl', style: { color: 'var(--amber)' } }, `止损 ${fixed(sl)}`),
              h('span', { key: 'zone', style: { color: watchOnly ? 'var(--text-2)' : 'var(--blue-text)' } }, `${watchOnly ? '观察' : '买入'} ${fixed(lo)}–${fixed(hi)}`),
              ...tg.map((x, i) => h('span', { key: `t${i}`, style: { color: 'var(--blue-text)' } }, `T${i + 1} ${fixed(x.price)}`)),
            ]),
          ]),
          subs.length > 0 ? h('div', { key: 'subs', className: 'sp-inset' }, [
            insetTitle('六维评分', 't'),
            h('div', { key: 'g', style: { display: 'grid', gridTemplateColumns: wide ? 'repeat(auto-fit, minmax(140px, 1fr))' : 'repeat(2, minmax(0, 1fr))', gap: '6px 14px' } }, subs.map((s) => h('div', { key: s.key, style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: 'var(--fs-aux)' } }, [
              h('span', { key: 'l', style: { width: 54, color: 'var(--text-2)' } }, s.label), h(Bar, { key: 'b', value: s.value }), h('span', { key: 'v', className: 'sp-num', style: { width: 34, textAlign: 'right' } }, fixed(s.value, 1)),
            ]))),
          ]) : null,
          h('div', { key: 'batches', className: 'sp-inset' }, [
            insetTitle(watchOnly ? '观察触发条件（不生成建仓）' : '分批建仓计划', 't'),
            h('div', { key: 'tbl', className: 'sp-table-wrap' }, h('table', { className: 'sp-table', style: { fontSize: 'var(--fs-aux)' } }, [
              h('colgroup', { key: 'cg' }, ['13%', '24%', '16%', '14%', '13%', '20%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
              h('thead', { key: 'h' }, h('tr', {}, ['批次', '触发条件', '点位(元)', '比例', '股数', '金额(元)'].map((c, i) => smallTh(c, i, i >= 2)))),
              h('tbody', { key: 'b' }, batches.map((b) => h('tr', { key: b.batch }, [
                smallTd('l', b.label ?? `第${b.batch}批`, { wrap: true }),
                smallTd('req', ({ breakout: '突破确认', pullback: '回踩企稳 · 需已有底仓', second_breakout: '创新高二次突破 · 需已有底仓', watch: '仅观察 · 不生成建仓' }[b.requires] ?? '价格达到点位'), { color: 'var(--text-2)', wrap: true }),
                smallTd('p', fixed(b.price), { align: true }), smallTd('r', `${fixed((num(b.ratio) ?? 0) * 100, 0)}%`, { align: true }),
                smallTd('s', String(b.shares ?? '—'), { align: true }), smallTd('a', money(b.amount_yuan, 0), { align: true }),
              ]))),
            ])),
          ]),
          h('div', { key: 'targets', className: 'sp-inset' }, [
            insetTitle(watchOnly ? '技术目标参考（不构成交易计划）' : '分批止盈计划', 't'),
            h('div', { key: 'tbl', className: 'sp-table-wrap' }, h('table', { className: 'sp-table', style: { fontSize: 'var(--fs-aux)' } }, [
              h('colgroup', { key: 'cg' }, ['15%', '21%', '19%', '20%', '25%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
              h('thead', { key: 'h' }, h('tr', {}, ['目标', '涨幅', '目标价(元)', '减仓比例', '盈亏比'].map((c, i) => smallTh(c, i, i >= 1)))),
              h('tbody', { key: 'b' }, tg.map((x) => h('tr', { key: x.batch }, [
                smallTd('l', `第${x.batch}目标`), smallTd('g', signedPct(x.gain_pct), { align: true, color: toneOf(x.gain_pct) }), smallTd('p', fixed(x.price), { align: true }),
                smallTd('r', `${fixed((num(x.reduce_ratio) ?? 0) * 100, 0)}%`, { align: true }), smallTd('rr', `${fixed(x.risk_reward_ratio, 2)}:1`, { align: true }),
              ]))),
            ])),
            tg[0]?.basis ? h('div', { key: 'tb', className: 'sp-hint', style: { marginTop: 6 } }, `目标依据：${tg[0].basis}`) : null,
            h('div', { key: 'trail', className: 'sp-hint', style: { marginTop: 6 } }, watchOnly ? `V2.5 移动止盈口径参考：浮盈达到 +${fixed(plan.trailing_stop?.activate_after_gain_pct, 0)}% 后启动，回撤 ${fixed(plan.trailing_stop?.trail_distance_pct, 0)}% 触发；观察名单不自动执行卖出。` : `移动止盈：浮盈达到 +${fixed(plan.trailing_stop?.activate_after_gain_pct, 0)}% 后启动，从最高价回撤 ${fixed(plan.trailing_stop?.trail_distance_pct, 0)}% 触发；浮盈超过 +${fixed(plan.trailing_stop?.tighten_after_gain_pct, 0)}% 后回撤阈值收紧至 ${fixed(plan.trailing_stop?.tighten_distance_pct, 0)}%。`),
          ]),
          // risk discipline: amber is reserved for warnings; everything else is neutral text.
          h('div', { key: 'disc', className: 'sp-notice sp-notice-warn', style: { gap: 4 } }, [
            h('div', { key: 't', className: 'sp-notice-title' }, watchOnly ? '风控纪律提醒（观察名单 · 不执行交易）' : '风控纪律提醒'),
            h('div', { key: 'a', className: 'sp-notice-body' }, `① 止损：盘中触及 ${fixed(sl)} 按止损价成交（跳空低开按开盘价）；收盘跌破关键支撑次日离场。`),
            h('div', { key: 'b', className: 'sp-notice-body' }, `② 仓位：建议 ${fixed(locked ? 0 : plan.allocated_position_pct, 2)}%（${locked ? 0 : (plan.total_shares ?? 0)} 股），单票上限 ${fixed(plan.max_position_pct, 0)}%，最大亏损 ${money(plan.max_loss_amount, 0)} 元（占总资金 ${pct(plan.max_loss_pct_of_capital, 2, false)}）。`),
            h('div', { key: 'c', className: 'sp-notice-body' }, `③ 纪律：不追高于 ${fixed(hi)}；回踩加仓需已有底仓且缩量企稳，二次突破加仓需创新高；同一交易日不连续加仓。`),
            h('div', { key: 'd', className: 'sp-notice-body' }, `④ 市场：${market?.headline ?? '—'}，当前建议总仓位上限 ${fixed(market?.max_total_position_pct, 0)}%${market?.allow_new_positions === false ? '（禁止新开仓，仅观察）' : ''}。`),
            (plan.notes ?? []).map((n, i) => h('div', { key: `n${i}`, className: 'sp-notice-body' }, `· ${n}`)),
          ]),
          (plan.reasons ?? []).length > 0 ? h('div', { key: 'reasons', style: { display: 'flex', flexDirection: 'column', gap: 4 } }, [
            insetTitle('完整入选理由', 't'),
            ...(plan.reasons ?? []).map((r, i) => h('div', { key: `r${i}`, className: 'sp-hint', style: { color: 'var(--text-2)' } }, r)),
          ]) : null,
          h('div', { key: 'memo', className: 'sp-hint', style: { color: 'var(--text-3)' } }, watchOnly ? '观察名单仅用于技术结构、量价与关键价位复盘，不生成交易计划、不占用资金或持仓名额，不构成投资建议。' : '「一键复制交易计划」将把上述分批建仓、止盈、止损与纪律复制为纯文本，可直接粘贴到盘前交易备忘录。仅供研究与模拟追踪，不构成投资建议。'),
        ]),
      ])
    }

    /** Read-only source browser: 240px directory tree on the left, wrapped code with a line-number gutter on the right. */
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
      const dirs = []
      for (const [name, desc] of files) {
        const dir = name.split('/')[0]
        let g = dirs.find((d) => d.dir === dir)
        if (!g) { g = { dir, items: [] }; dirs.push(g) }
        g.items.push([name, desc])
      }
      const lines = state.status === 'ready' ? state.content.split('\n') : []
      const activeDesc = files.find(([n]) => n === file)?.[1] ?? ''
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 12, minHeight: 0 } }, [
        h(PageHeader, { key: 'hd', title: '引擎核心源码（只读）', sub: activeDesc }),
        h('div', { key: 'body', style: { display: 'flex', gap: 12, alignItems: 'stretch', minHeight: 0, flex: 1 } }, [
          h('aside', { key: 'tree', className: 'sp-card', style: { width: 240, flexShrink: 0, padding: '12px 8px', display: 'flex', flexDirection: 'column', gap: 10, alignSelf: 'flex-start' } }, dirs.map((g) => h('div', { key: g.dir, style: { display: 'flex', flexDirection: 'column', gap: 2 } }, [
            h('div', { key: 'd', className: 'sp-section-title', style: { padding: '4px 10px', color: 'var(--text-3)', fontSize: 'var(--fs-aux)', fontWeight: 500 } }, `${g.dir}/`),
            ...g.items.map(([name, desc]) => {
              const active = file === name
              return h('button', {
                key: name, type: 'button', title: desc, onClick: () => setFile(name),
                style: { display: 'block', width: '100%', textAlign: 'left', border: 'none', cursor: 'pointer', borderRadius: 6, padding: '7px 10px', fontSize: 'var(--fs-body)', fontFamily: MONO, background: active ? 'var(--blue-soft)' : 'transparent', color: active ? 'var(--blue-text)' : 'var(--text-2)', fontWeight: active ? 600 : 400 },
              }, name.split('/').pop())
            }),
          ]))),
          h('section', { key: 'code', className: 'sp-card', style: { flex: 1, minWidth: 0, padding: 0, overflow: 'hidden', display: 'flex', flexDirection: 'column', minHeight: 0 } }, [
            h('div', { key: 'path', style: { padding: '10px 16px', borderBottom: '1px solid var(--line)', fontSize: 'var(--fs-aux)', color: 'var(--text-2)', fontFamily: MONO, background: 'var(--inset)', display: 'flex', justifyContent: 'space-between', gap: 12 } }, [
              h('span', { key: 'p' }, `src/ashare_planner/${file}`),
              h('span', { key: 'l', style: { flexShrink: 0 } }, state.status === 'ready' ? `${lines.length} 行` : ''),
            ]),
            h('div', { key: 'body', style: { flex: 1, minHeight: 0, overflow: 'auto' } }, [
              state.status === 'loading' ? h('div', { key: 'ld', style: { padding: 16 } }, h(Skeleton, { rows: 10 })) : null,
              state.status === 'error' ? h('div', { key: 'er', style: { padding: 16 } }, h(Notice, { error: true, title: '读取源码失败', body: state.error })) : null,
              state.status === 'ready' ? h('div', { key: 'code', style: { padding: '10px 0', fontFamily: MONO, fontSize: 'var(--fs-body)', lineHeight: 1.6, color: 'var(--text)' } }, lines.map((ln, i) => h('div', { key: i, style: { display: 'flex', alignItems: 'flex-start', minWidth: 0 } }, [
                h('span', { key: 'n', 'aria-hidden': 'true', style: { flexShrink: 0, width: 52, paddingRight: 14, textAlign: 'right', color: 'var(--text-3)', userSelect: 'none', borderRight: '1px solid var(--line)', marginRight: 14, background: 'var(--inset)', lineHeight: 1.6 } }, String(i + 1)),
                h('span', { key: 'c', style: { flex: '0 1 auto', minWidth: 0, paddingRight: 16, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', wordBreak: 'break-word', tabSize: 4 } }, ln === '' ? '\u00A0' : ln),
              ]))) : null,
            ]),
          ]),
        ]),
      ])
    }

    /* -------------------------------------------------------------- overview */

    /** Dashboard: four KPI cards, filters, selection table + persistent plan card, and a single quiet market-basis line. */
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
      const runDate = dash?.latest_run_date ?? dash?.latest_run?.run_date ?? '—'
      const runText = `最新运行 ${runDate} · ${stats.strategy === 'mainline_leader_v2' ? t('strategyV2') : t('strategyV1')}`
      const marketLine = `上证 ${fixed(market?.evidence?.close)} · MA5 ${fixed(market?.evidence?.ma5)} · MA20 ${fixed(market?.evidence?.ma20)} · 偏离 ${pct(market?.evidence?.above_ma20_pct)} · 来源 ${dash?.latest_run?.regime?.source ?? '—'}`
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 'var(--gap)', minHeight: 0, flex: 1 } }, [
        h(PageHeader, { key: 'head', title: '仪表盘', sub: runText }, [
          h(Btn, { key: 'run', variant: 'primary', disabled: busy, onClick: onRunScreen }, busy ? t('jobRunning') : t('runScreen')),
        ]),
        h('div', { key: 'kpis', className: 'sp-kpis' }, [
          h(Card, { key: 'assets', label: '真实总资产', value: `${money(dash?.real_portfolio?.total_assets)} 元`, sub: `现金 ${money(dash?.real_portfolio?.cash)} · 持仓 ${myPos.length} 只 · 追踪池 ${acct.holding_count ?? 0} 只` }),
          h(Card, { key: 'pnl', label: '真实浮盈', value: myPos.length ? `${myPnl > 0 ? '▲ ' : myPnl < 0 ? '▼ ' : ''}${myPnl >= 0 ? '+' : ''}${money(myPnl)} 元` : '—', color: myPos.length ? toneOf(myPnl) : undefined, sub: `浮动盈亏（元）· 持仓 ${myPos.length} 只` }),
          h(Card, { key: 'cand', label: '最新候选', value: `${dash?.latest_run?.candidate_count ?? 0} 只`, sub: runText }),
          h(Card, { key: 'exec', label: '可执行', value: `${executableCount} 只`, color: executableCount > 0 ? 'var(--blue-text)' : undefined, sub: `今日计划 ${rawPlans.length} 条 · 可执行 ${executableCount} 条` }),
        ]),
        (locked || watchMode) ? h(RiskNotice, { key: 'lock', tone: watchMode ? 'warn' : 'block', title: watchMode ? '👁 观察名单回退 · 仅供复盘' : '⛔ 实时风控锁定', body: watchMode
          ? `今日可执行计划 0 条 · 自动加载观察名单 ${plans.length} 只 · ${marketStatus?.label ?? '—'} · 建议总仓位 ≤ ${fixed(marketStatus?.max_total_position_pct, 0)}%。全部锁定为「风控锁定 / 禁止开仓」，仓位 0%，不触发买入，仅供技术结构复盘。`
          : `${marketStatus?.label ?? '弱势空仓'} · 建议总仓位 ≤ ${fixed(marketStatus?.max_total_position_pct, 0)}% · ${marketStatus?.allow_new_positions === false ? '禁止新开仓' : '仓位上限为 0'}。${counts.locked > 0 ? `今日 ${counts.locked} 条计划已全部锁定为「禁止开仓」，仓位显示为 0%，不会触发买入。` : '当前没有今日新计划。'}` }) : null,
        h('div', { key: 'filters', className: 'sp-toolbar' }, [
          h('div', { key: 'chips', className: 'sp-filter' }, [['all', `全部 ${counts.all}`], ['exec', `可执行 ${counts.exec}`], ['watch', `观察/锁定 ${counts.watch}`]].map(([id, label]) => h('button', { key: id, type: 'button', className: filter === id ? 'on' : undefined, 'aria-pressed': filter === id, onClick: () => setFilter(id) }, label))),
          h('span', { key: 'hint', className: 'sp-hint' }, '默认选中第一只 · 右侧常驻《单票交易计划与风控详情卡》· 点击任意行实时切换'),
          h('span', { key: 'sp', className: 'sp-spacer' }),
          expiredCount > 0 ? h('span', { key: 'exp', className: 'sp-hint sp-num' }, `历史过期 ${expiredCount} 条已隔离`) : null,
        ]),
        h('div', { key: 'split', className: 'sp-split' }, [
          h('section', { key: 'list', className: 'sp-card', style: { padding: 0, minWidth: 0, overflow: 'hidden', display: 'flex', flexDirection: 'column' } }, [
            h('div', { key: 'hd', style: { display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', padding: '14px 16px', borderBottom: '1px solid var(--line)' } }, [
              h('span', { key: 't', className: 'sp-section-title' }, `核心选股列表 · ${runDate}（${watchMode ? `观察名单回退 ${plans.length} 只 · 可执行 0` : `今日计划 ${plans.length} 条`}）`),
              h('span', { key: 's', className: 'sp-hint' }, watchMode ? '默认选中第一只 · 观察名单全部锁定 / 仓位 0% · 右侧常驻卡片复盘技术结构' : '默认选中第一只 · 右侧常驻《单票交易计划与风控详情卡》· 点击任意行实时切换'),
            ]),
            filtered.length === 0
              ? h('div', { key: 'e', className: 'sp-hint', style: { padding: 16, lineHeight: 1.8 } }, plans.length === 0
                ? (dash?.latest_run_date ? `最新交易日 ${dash.latest_run_date} 没有生成今日计划，今日观察名单也为空（历史未触发的旧计划已自动过期隔离，不再混入今日选股）。可点击右上角「开始选股」重新运行。` : '暂无选股结果；点击右上角「开始选股」运行一次真实选股（约 1–3 分钟）。')
                : '当前筛选下没有标的。')
              : h(StockTable, { key: 'tbl', plans: filtered, pickedCode: effectiveCode, onPick: handlePick, posByCode, marketStatus, watchMode }),
          ]),
          selected ? h('section', { key: 'drawer', className: 'sp-card', style: { padding: 16, minWidth: 0, display: 'flex', flexDirection: 'column' } }, [
            h(TradePlanCard, { key: 'card', plan: selected, market, onCopy, copied, wide: true, marketStatus }),
          ]) : h('section', { key: 'drawer-empty', className: 'sp-card', style: { display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24 } }, h('div', { className: 'sp-hint', style: { textAlign: 'center', lineHeight: 1.8, maxWidth: 360 } }, '当前列表暂无标的。点击上方「开始选股」生成最新批次计划后，右侧将在此常驻展示第一只的单票交易计划与风控详情。')),
        ]),
        h('div', { key: 'basis', className: 'sp-hint', style: { display: 'flex', flexWrap: 'wrap', gap: '2px 8px', alignItems: 'baseline', padding: '0 2px' } }, [
          h('span', { key: 't', style: { color: 'var(--text)', fontWeight: 500 } }, '大盘环境与均线依据'),
          h('span', { key: 'advice' }, dash?.latest_run?.regime?.advice ?? '—'),
          h('span', { key: 'e', className: 'sp-num', style: { fontFamily: MONO } }, marketLine),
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
      const kvRows = [
        ['量比', fixed(m.volume_ratio)], ['换手率', pct(m.turnover_rate, 2, false)], ['成交额', yi(m.amount)], ['流通市值', yi(m.float_market_cap)],
        ['距 MA20', pct(m.above_ma20_pct, 2, false)], ['MA20', fixed(m.ma20)], ['20日超额', signedPct(m.excess_market), true], ['行业超额', signedPct(m.excess_sector), true],
        ['ATR%', pct(m.atr_pct, 2, false)], ['止损幅度', pct(m.stop_pct, 2, false)], ['盈亏比', fixed(m.risk_reward)], ['期望收益', signedPct(m.expected_value_pct), true],
      ].filter(([, v]) => v !== '—')
      return h('div', { className: 'sp-inset', style: { display: 'flex', flexDirection: 'column', gap: 12 } }, [
        h('div', { key: 'hd', style: { display: 'flex', alignItems: 'baseline', gap: 10, flexWrap: 'wrap' } }, [
          h('span', { key: 'n', className: 'sp-section-title' }, `${row.name} `, h('span', { key: 'c', className: 'sp-num', style: { color: 'var(--blue-text)', fontSize: 'var(--fs-aux)', fontWeight: 500 } }, row.code)),
          h(Badge, { key: 's', tone: 'neutral' }, `评分 ${fixed(row.score, 1)} · ${row.rating ?? '—'}`),
          m.stage_label ? h(Badge, { key: 'st', tone: 'neutral' }, m.stage_label) : null,
          m.sw_industry ? h(Badge, { key: 'ind', tone: 'neutral' }, m.sw_industry) : (row.sector ? h(Badge, { key: 'sec', tone: 'neutral' }, row.sector) : null),
          m.watch_only ? h(Badge, { key: 'w', tone: 'neutral' }, '研究用观察名单 · 不可执行') : null,
        ]),
        sub.length > 0 ? h('div', { key: 'sub', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '6px 16px' } },
          sub.map((s) => h('div', { key: s.key, style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: 'var(--fs-aux)' } }, [
            h('span', { key: 'l', style: { width: 62, color: 'var(--text-2)' } }, s.label),
            h(Bar, { key: 'b', value: s.value }),
            h('span', { key: 'v', className: 'sp-num', style: { width: 42, textAlign: 'right' } }, fixed(s.value, 1)),
          ]))) : null,
        h('div', { key: 'kv', style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '5px 18px', fontSize: 'var(--fs-aux)' } },
          kvRows.map(([k, v, directional]) => h('div', { key: k, style: { display: 'flex', justifyContent: 'space-between', gap: 8, borderBottom: '1px dashed var(--line)', paddingBottom: 4 } }, [
            h('span', { key: 'k', style: { color: 'var(--text-2)' } }, k), h('span', { key: 'v', className: 'sp-num', style: { color: directional ? toneOf(k === '20日超额' ? m.excess_market : k === '行业超额' ? m.excess_sector : m.expected_value_pct) : undefined } }, v),
          ]))),
        reasons.length > 0 ? h('div', { key: 'reasons', style: { display: 'flex', flexDirection: 'column', gap: 4 } }, [
          h('div', { key: 't', style: { fontSize: 'var(--fs-aux)', color: 'var(--text-2)', fontWeight: 500 } }, '入选理由'),
          ...reasons.map((r, i) => h('div', { key: `r${i}`, style: { fontSize: 'var(--fs-body)', color: 'var(--text-2)', lineHeight: 1.65 } }, r)),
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
      const isV2 = stats.strategy === 'mainline_leader_v2'
      const funnel = isV2
        ? [['全市场', stats.snapshot_total], ['硬门槛通过', stats.after_hard_filters], ['日K分析', stats.after_kline], ['合格', stats.v2_qualified]]
        : [['全市场', stats.snapshot_total], ['量价预筛', stats.after_prefilter], ['技术面通过', stats.after_technical]]
      const countText = (v) => (v === null || v === undefined || v === '' ? '—' : `${v} 只`)
      const colgroup = (widths) => h('colgroup', { key: 'cg' }, widths.map((w, i) => h('col', { key: i, style: { width: w } })))
      return h('div', { style: { display: 'flex', flexDirection: 'column', gap: 'var(--gap)' } }, [
        h(PageHeader, { key: 'head', title: '今日选股', sub: run ? `运行记录 ${run.run_date ?? '—'} · ${isV2 ? t('strategyV2') : t('strategyV1')}` : undefined }, [
          h('label', { key: 'l', htmlFor: 'sp-run-select', className: 'sp-toolbar-label' }, '运行记录'),
          h('select', { key: 'sel', id: 'sp-run-select', className: 'sp-select', value: selectedRunDate ?? run?.run_date ?? '', onChange: (e) => onSelectRun(e.target.value) },
            runs.map((r) => h('option', { key: r.run_date, value: r.run_date }, `${r.run_date} · ${r.strategy === 'mainline_leader_v2' ? t('strategyV2') : t('strategyV1')} · 候选 ${r.candidate_count} · 可执行 ${r.actionable_count}`))),
          h(Btn, { key: 'run', variant: 'primary', disabled: busy || runStatus === 'refreshing', onClick: onRunScreen }, busy ? t('jobRunning') : t('runScreen')),
        ]),
        h('div', { key: 'funnel', className: 'sp-kpis' }, funnel.map(([label, v]) => h(Card, { key: label, label, value: countText(v) }))),
        runData && runData.found === false ? h(Notice, { key: 'nf', title: '没有找到该交易日的选股记录', body: '请选择其它运行日期，或点击「开始选股」生成一次新运行。' }) : null,
        h(Panel, { key: 'cand' }, [
          h(PanelHead, { key: 'hd', title: `候选股票（可执行池 ${candidates.length} 只）`, sub: '点击任意一行查看六维评分与入选理由', style: { marginBottom: 10 } }),
          candidates.length === 0
            ? h('div', { key: 'e', className: 'sp-hint', style: { padding: '6px 0' } }, isV2 ? '今日没有同时满足主线板块、龙头强度、趋势阶段、量价与风险收益的股票；市场禁止做多时仅输出下方研究用观察名单。' : '今日没有符合策略条件的候选股票。')
            : h('div', { key: 'tbl', className: 'sp-table-wrap' }, h('table', { className: 'sp-table' }, [
                colgroup(['4%', '8%', '9%', '6%', '5%', '11%', '6.5%', '6.5%', '8%', '6.5%', '6.5%', '5.5%', '5.5%', '6%', '6%']),
                h('thead', { key: 'h' }, h('tr', {}, ['#', '代码', '名称', '评分', '评级', '行业', '现价', '涨幅', '趋势阶段', '20日超额', '止损幅度', '盈亏比', '量比', '换手', '成交额'].map((c, i) => h('th', { key: c, className: [3, 6, 7, 9, 10, 11, 12, 13, 14].includes(i) ? 'num' : undefined }, c)))),
                h('tbody', { key: 'b' }, candidates.map((r, i) => {
                  const m = r.metrics ?? {}
                  const active = pickedCode === r.code
                  return h('tr', { key: r.code, className: active ? 'sp-row-click sp-selected' : 'sp-row-click', onClick: () => onPick(r.code), ...rowProps(() => onPick(r.code)) }, [
                    h('td', { key: 'r', className: 'num muted' }, String(r.rank ?? i + 1)),
                    h('td', { key: 'c', className: 'code' }, r.code),
                    h('td', { key: 'n', className: 'strong' }, r.name),
                    h('td', { key: 's', className: 'num strong' }, fixed(r.score, 1)),
                    h('td', { key: 'g', className: 'muted' }, r.rating ?? '—'),
                    h('td', { key: 'i', className: 'muted' }, m.sw_industry ?? r.sector ?? '—'),
                    h('td', { key: 'p', className: 'num' }, fixed(r.price)),
                    h('td', { key: 'ch', className: 'num', style: { color: toneOf(r.change_pct) } }, signedPct(r.change_pct)),
                    h('td', { key: 'st', className: 'muted' }, m.stage_label ?? '—'),
                    h('td', { key: 'ex', className: 'num', style: { color: toneOf(m.excess_market) } }, signedPct(m.excess_market)),
                    h('td', { key: 'sp', className: 'num' }, pct(m.stop_pct, 2, false)),
                    h('td', { key: 'rr', className: 'num' }, fixed(m.risk_reward)),
                    h('td', { key: 'vr', className: 'num' }, fixed(m.volume_ratio)),
                    h('td', { key: 'tr', className: 'num' }, pct(m.turnover_rate, 2, false)),
                    h('td', { key: 'am', className: 'num' }, yi(m.amount)),
                  ])
                })),
              ])),
          picked && candidates.includes(picked) ? h('div', { key: 'detail', style: { marginTop: 12 } }, h(CandidateDetail, { row: picked })) : null,
        ]),
        h(Panel, { key: 'watch' }, [
          h(PanelHead, { key: 'hd', title: `研究用观察名单（${watchlist.length} 只）`, sub: isV2 ? `主线行业 ${(stats.mainline_industries ?? []).length} 个` : undefined, style: { marginBottom: 10 } }),
          h(RiskNotice, { key: 'warn', tone: 'warn', title: '市场禁止做多时仅跟踪：不生成交易计划、不分配仓位、不进入模拟买入', style: { marginBottom: 10 } }),
          watchlist.length === 0
            ? h('div', { key: 'e', className: 'sp-hint' }, '本次运行没有观察名单股票。')
            : h('div', { key: 'tbl', className: 'sp-table-wrap' }, h('table', { className: 'sp-table' }, [
                colgroup(['8%', '10%', '7%', '6%', '8%', '12%', '10%', '8%', '6%', '25%']),
                h('thead', { key: 'h' }, h('tr', {}, ['代码', '名称', '收盘', '评分', '趋势阶段', '行业', '20日相对沪深300', '止损幅度', '盈亏比', '说明'].map((c, i) => h('th', { key: c, className: [2, 3, 6, 7, 8].includes(i) ? 'num' : undefined }, c)))),
                h('tbody', { key: 'b' }, watchlist.map((r) => {
                  const m = r.metrics ?? {}
                  const active = pickedCode === r.code
                  return h('tr', { key: r.code, className: active ? 'sp-row-click sp-selected' : 'sp-row-click', onClick: () => onPick(r.code), ...rowProps(() => onPick(r.code)) }, [
                    h('td', { key: 'c', className: 'code' }, r.code), h('td', { key: 'n', className: 'strong' }, r.name), h('td', { key: 'p', className: 'num' }, fixed(r.price)),
                    h('td', { key: 's', className: 'num strong' }, fixed(r.score, 1)), h('td', { key: 'st', className: 'muted' }, m.stage_label ?? '—'),
                    h('td', { key: 'i', className: 'muted' }, m.sw_industry ?? r.sector ?? '—'), h('td', { key: 'ex', className: 'num', style: { color: toneOf(m.excess_market) } }, signedPct(m.excess_market)),
                    h('td', { key: 'sp', className: 'num' }, pct(m.stop_pct, 2, false)), h('td', { key: 'rr', className: 'num' }, fixed(m.risk_reward)), h('td', { key: 'w' }, h(Badge, { tone: 'neutral' }, '仅观察')),
                  ])
                })),
              ])),
          picked && watchlist.includes(picked) ? h('div', { key: 'detail', style: { marginTop: 12 } }, h(CandidateDetail, { row: picked })) : null,
        ]),
      ])
    }

    /* ----------------------------------------------------------------- plans */
    function planStatusLabel(p, t) {
      if (p.status === 'holding') return t('planHold')
      if (p.status === 'closed') return t('planClosed')
      return p.actionable ? t('planExec') : t('planWatch')
    }

    /* ----------------------------------------------------------------- plans */
    function PlanDetail(props) {
      const { plan } = props
      const targets = plan.take_profit_targets ?? []
      const batches = plan.entry_batches ?? []
      const cards = [
        ['最新价', fixed(plan.current_price), undefined],
        ['买入触发价', fixed(plan.entry_trigger_price), 'var(--blue-text)'],
        ['买入区间', `${fixed(plan.entry_range_low)} – ${fixed(plan.entry_range_high)}`, undefined],
        ['硬止损价', fixed(plan.stop_loss_price), 'var(--amber)'],
        ['止损幅度', pct(plan.stop_loss_pct, 2, false), 'var(--amber)'],
        ['盈亏比', `${fixed(plan.risk_reward_ratio, 2)} : 1`, undefined],
        ['建议仓位', `${fixed(plan.allocated_position_pct, 2)}%`, plan.allocated_position_pct > 0 ? 'var(--blue-text)' : 'var(--text-2)'],
        ['计划股数', `${plan.total_shares ?? 0} 股`, undefined],
        ['预计金额', `${money(plan.total_amount_yuan, 0)} 元`, undefined],
        ['最大亏损', `${money(plan.max_loss_amount, 0)} 元`, 'var(--amber)'],
        ['占总资金', pct(plan.max_loss_pct_of_capital, 2, false), 'var(--text-2)'],
      ]
      return h('div', { className: 'sp-stack' }, [
        h('div', { key: 'hd', className: 'sp-toolbar', style: { alignItems: 'baseline', gap: '6px 10px' } }, [
          h('span', { key: 'n', className: 'sp-card-title' }, `${plan.name ?? ''} `, h('span', { className: 'sp-code' }, plan.code)),
          h(Badge, { key: 'st', tone: plan.actionable ? 'info' : 'neutral' }, plan.actionable ? '✅ 可执行' : '⏸ 观察'),
          h('span', { key: 'sc', className: 'sp-hint' }, `评分 ${fixed(plan.score, 1)}（${plan.rating ?? '—'}） · ${plan.sector ?? '—'} · 交易日 ${plan.run_date ?? '—'}`),
        ]),
        h('div', { key: 'cards', className: 'sp-tile-grid' }, cards.map(([k, v, color]) => h(Tile, { key: k, label: k, value: v, color }))),
        h('div', { key: 'cols', className: 'sp-grid-2' }, [
          h('div', { key: 'buy', className: 'sp-inset' }, [
            h('div', { key: 't', className: 'sp-section-title', style: { marginBottom: 6 } }, `建仓规则 · ${plan.trigger_type === 'pullback' ? '回踩' : '突破'}分批`),
            h('div', { className: 'sp-table-wrap' }, h('table', { className: 'sp-table sp-table-sm' }, [
              h('colgroup', { key: 'cg' }, ['27%', '17%', '17%', '21%', '18%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
              h('thead', { key: 'h' }, h('tr', {}, ['批次', '点位(元)', '占总资金', '金额(元)', '股数'].map((c, i) => h('th', { key: c, className: i === 0 ? undefined : 'num' }, c)))),
              h('tbody', { key: 'b' }, batches.map((b) => h('tr', { key: b.batch, title: b.trigger_note ?? '' }, [
                h('td', { key: 'l', className: 'wrap' }, b.label ?? `第${b.batch}批`),
                h('td', { key: 'p', className: 'num sp-blue' }, fixed(b.price)),
                h('td', { key: 'r', className: 'num' }, `${fixed((num(b.ratio) ?? 0) * 100, 0)}%`),
                h('td', { key: 'a', className: 'num' }, money(b.amount_yuan, 0)),
                h('td', { key: 's', className: 'num' }, String(b.shares ?? '—')),
              ]))),
            ])),
            h('div', { key: 'note', className: 'sp-hint', style: { marginTop: 8, color: 'var(--text-3)' } }, batches.map((b) => `${b.label ?? ''} ${b.trigger_note ?? ''}`.trim()).join('；')),
          ]),
          h('div', { key: 'sell', className: 'sp-inset' }, [
            h('div', { key: 't', className: 'sp-section-title', style: { marginBottom: 6 } }, '止盈规则 · 分批止盈 + 移动止盈'),
            h('div', { className: 'sp-table-wrap' }, h('table', { className: 'sp-table sp-table-sm' }, [
              h('colgroup', { key: 'cg' }, ['19%', '19%', '22%', '19%', '21%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
              h('thead', { key: 'h' }, h('tr', {}, ['目标', '涨幅', '目标价(元)', '减仓比例', '盈亏比'].map((c, i) => h('th', { key: c, className: i === 0 ? undefined : 'num' }, c)))),
              h('tbody', { key: 'b' }, targets.map((x) => h('tr', { key: x.batch }, [
                h('td', { key: 'l' }, `第${x.batch}目标`),
                h('td', { key: 'g', className: 'num', style: { color: toneOf(x.gain_pct) } }, signedPct(x.gain_pct)),
                h('td', { key: 'p', className: 'num sp-blue' }, fixed(x.price)),
                h('td', { key: 'r', className: 'num' }, `${fixed((num(x.reduce_ratio) ?? 0) * 100, 0)}%`),
                h('td', { key: 'rr', className: 'num' }, `${fixed(x.risk_reward_ratio, 2)} : 1`),
              ]))),
            ])),
            h('div', { key: 'trail', className: 'sp-hint', style: { marginTop: 8, color: 'var(--text-3)' } }, `移动止盈：浮盈达到 +${fixed(plan.trailing_stop?.activate_after_gain_pct, 0)}% 后启动，从最高价回撤 ${fixed(plan.trailing_stop?.trail_distance_pct, 0)}% 触发；浮盈超过 +${fixed(plan.trailing_stop?.tighten_after_gain_pct, 0)}% 后回撤阈值收紧至 ${fixed(plan.trailing_stop?.tighten_distance_pct, 0)}%。`),
          ]),
        ]),
        plan.notes && plan.notes.length > 0 ? h('div', { key: 'notes', className: 'sp-list' }, plan.notes.map((n, i) => h('div', { key: `n${i}`, className: 'sp-advice-note', style: { paddingLeft: 10, borderLeft: '2px solid var(--line-strong)' } }, n))) : null,
        h('div', { key: 'disc', className: 'sp-hint', style: { color: 'var(--text-3)' } }, `资金与风控红线：总资金 ${money(plan.total_capital, 0)} 元 · 单票上限 ${fixed(plan.max_position_pct, 0)}% · 最多持有 ${plan.max_holdings ?? '—'} 只 · 每日最多新开 ${plan.max_new_positions_per_day ?? '—'} 只 · 单板块 ≤ ${fixed(plan.max_sector_concentration_pct, 0)}% · 现金保留 ≥ ${fixed(plan.min_cash_reserve_pct, 0)}%。本表仅用于个人研究与模拟追踪，不构成投资建议。`),
      ])
    }

    function PlansView(props) {
      const { t, dash, pickedCode, onPick, market, copied, onCopy } = props
      const plans = Array.isArray(dash?.plans) ? dash.plans : []
      const selected = plans.find((p) => p.code === pickedCode) ?? null
      const execCount = plans.filter((p) => p.actionable).length
      const [manualText, setManualText] = React.useState(null)
      React.useEffect(() => { setManualText(null) }, [pickedCode])
      const copy = () => {
        if (!selected) return
        const text = planToText(selected, market)
        let settled = false
        const done = (status) => { if (!settled) { settled = true; onCopy?.(status) } }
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
        const manual = () => { done('manual'); setManualText(text) }
        if (navigator.clipboard?.writeText) {
          navigator.clipboard.writeText(text).then(() => done('ok')).catch(manual)
          window.setTimeout(() => { if (!settled) manual() }, 400)
        } else {
          manual()
        }
      }
      return h('div', { className: 'sp-stack' }, [
        h(PageHeader, { key: 'ph', title: '交易计划', sub: `共 ${plans.length} 条 · 可执行 ${execCount} · 观察 ${plans.length - execCount}`, children: [
          h(Btn, { key: 'copy', variant: 'primary', disabled: !selected, onClick: copy, title: '复制完整交易计划文本（含分批、止损、止盈、纪律）' }, copied === 'ok' ? '✓ 已复制' : copied === 'manual' ? '请按 Ctrl+C 复制' : copied === 'fail' ? '复制失败，请手动选择' : '一键复制'),
        ] }),
        manualText ? h(Panel, { key: 'manual' }, [
          h('div', { key: 'h', className: 'sp-hint', style: { marginBottom: 6 } }, '浏览器阻止了自动复制，请全选下方文本后按 Ctrl+C 复制：'),
          h('textarea', { key: 'ta', className: 'sp-textarea', readOnly: true, value: manualText, style: { minHeight: 120 }, onFocus: (e) => e.target.select() }),
        ]) : null,
        h(Panel, { key: 'list' }, [
          h(PanelHead, { key: 'hd', title: `交易计划（${plans.length} 条）`, tag: h('span', { key: 'tags', className: 'sp-toolbar', style: { gap: 6 } }, [
            h(Badge, { key: 'e', tone: 'info' }, `可执行 ${execCount}`),
            h(Badge, { key: 'w', tone: 'neutral' }, `观察 ${plans.length - execCount}`),
          ]), children: h('span', { key: 'hint', className: 'sp-hint' }, '点击任意一行查看《单票交易计划表》') }),
          plans.length === 0 ? h(Notice, { key: 'e', title: '暂无交易计划', body: '请先到「今日选股」运行一次选股。' })
            : h('div', { key: 'tbl', className: 'sp-table-wrap' }, h('table', { className: 'sp-table' }, [
                h('colgroup', { key: 'cg' }, ['8%', '9.5%', '8.5%', '6.5%', '6%', '7%', '7%', '6.5%', '6.5%', '6.5%', '6%', '7%', '6.5%', '8.5%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
                h('thead', { key: 'h' }, h('tr', {}, ['代码', '名称', '交易日', '现价', '评分', '触发价', '止损价', '目标1', '目标2', '目标3', '盈亏比', '建议仓位', '可执行', '状态'].map((c, i) => h('th', { key: c, className: i >= 3 && i <= 11 ? 'num' : undefined }, c)))),
                h('tbody', { key: 'b' }, plans.map((p) => {
                  const tg = p.take_profit_targets ?? []
                  const active = p.code === pickedCode
                  return h('tr', Object.assign({ key: p.plan_id || p.code, className: active ? 'sp-row-click sp-selected' : 'sp-row-click', onClick: () => onPick(p.code), 'aria-selected': active }, rowProps(() => onPick(p.code))), [
                    h('td', { key: 'c' }, h('span', { className: 'sp-code' }, p.code)),
                    h('td', { key: 'n', className: 'sp-ellipsis', title: p.name }, p.name),
                    h('td', { key: 'd', className: 'muted' }, p.run_date ?? '—'),
                    h('td', { key: 'p', className: 'num strong' }, fixed(p.current_price)),
                    h('td', { key: 's', className: 'num' }, fixed(p.score, 1)),
                    h('td', { key: 't', className: 'num sp-blue' }, fixed(p.entry_trigger_price)),
                    h('td', { key: 'l', className: 'num sp-amber' }, fixed(p.stop_loss_price)),
                    ...tg.slice(0, 3).map((x, j) => h('td', { key: `tg${j}`, className: 'num sp-blue' }, fixed(x.price))),
                    ...Array.from({ length: Math.max(0, 3 - tg.length) }, (_, j) => h('td', { key: `tgx${j}`, className: 'num muted' }, '—')),
                    h('td', { key: 'r', className: 'num' }, fixed(p.risk_reward_ratio, 2)),
                    h('td', { key: 'a', className: p.allocated_position_pct > 0 ? 'num sp-blue' : 'num muted' }, `${fixed(p.allocated_position_pct, 2)}%`),
                    h('td', { key: 'x' }, h(Badge, { tone: p.actionable ? 'info' : 'neutral' }, p.actionable ? '是' : '否')),
                    h('td', { key: 'st', className: 'muted' }, planStatusLabel(p, t)),
                  ])
                })),
              ])),
        ]),
        selected ? h(Panel, { key: 'detail' }, h(PlanDetail, { plan: selected }))
          : h(Panel, { key: 'hint' }, h('div', { className: 'sp-hint' }, '点选上方任意计划，查看分批建仓、止损、三档止盈与资金风控红线。')),
      ])
    }

    /* ------------------------------------------------------------- positions */
    function statusWord(s, t) {
      return { observing: t('stObserving'), watching: t('stWatching'), holding: t('stHolding'), closed: t('stClosed') }[s] ?? s ?? '—'
    }

    /* ------------------------------------------ positions v4: real portfolio ledger */

    /** Small labelled form field. */
    function Field(props) {
      return h('div', { className: 'sp-field', style: props.style }, [
        h('label', { key: 'l', className: 'sp-field-label' }, props.label),
        h('input', {
          key: 'i', className: 'sp-input', type: props.type || 'text', inputMode: props.inputMode, step: props.step, min: props.min, max: props.max,
          value: props.value, onChange: props.onChange, placeholder: props.placeholder, disabled: props.disabled,
          autoFocus: props.autoFocus, style: props.disabled ? { opacity: 0.6 } : undefined,
        }),
        props.hint ? h('div', { key: 'h', className: 'sp-field-hint' }, props.hint) : null,
      ])
    }

    /** Shared dialog frame: header, scrollable body, footer. */
    function DialogFrame(props) {
      const { title, subtitle, onClose, children, footer, width } = props
      return h('div', { role: 'dialog', 'aria-modal': 'true', 'aria-label': title, onClick: onClose, className: 'sp-scrim' }, [
        h('div', { key: 'dlg', onClick: (e) => e.stopPropagation(), className: 'sp-dialog', style: width ? { width: `min(${width}px,100%)` } : undefined }, [
          h('div', { key: 'hd', className: 'sp-dialog-head' }, [
            h('div', { key: 'tt', style: { minWidth: 0 } }, [
              h('div', { key: 't', className: 'sp-dialog-title' }, title),
              subtitle ? h('div', { key: 'h', className: 'sp-dialog-sub' }, subtitle) : null,
            ]),
            h('button', { key: 'x', type: 'button', onClick: onClose, 'aria-label': '关闭', className: 'sp-dialog-x' }, '×'),
          ]),
          h('div', { key: 'body', className: 'sp-dialog-body' }, children),
          footer ? h('div', { key: 'ft', className: 'sp-dialog-foot' }, footer) : null,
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
        h('label', { key: 'l', className: 'sp-field-label' }, '搜索股票（代码 / 名称）'),
        h('input', { key: 'i', className: 'sp-input', autoFocus: true, value: query, onChange: (e) => setQuery(e.target.value), placeholder: '如 002268、电科网安、601318', style: { width: '100%', boxSizing: 'border-box', fontFamily: FONT } }),
        searching ? h('div', { key: 's', className: 'sp-field-hint' }, '搜索中…') : null,
        searchError ? h('div', { key: 'se', className: 'sp-form-error', style: { marginTop: 6 } }, `本地搜索失败：${searchError}`) : null,
        !picked && !searching && results.length > 0 && /^\d{6}$/.test(query.trim()) && results.some((r) => r.code === query.trim())
          ? h('div', { key: 'auto', className: 'sp-field-hint', style: { color: 'var(--blue-text)' } }, `已自动匹配 ${query.trim()} ${results.find((r) => r.code === query.trim()).name}，可直接点「确认添加」`) : null,
        results.length > 0 && !picked ? h('div', { key: 'res', className: 'sp-picker' }, results.map((r) => h('button', {
          key: r.code, type: 'button', className: 'sp-picker-item', onClick: () => onPick(r),
        }, [
          h('span', { key: 'c', className: 'sp-code' }, r.code), h('span', { key: 'n', className: 'sp-ellipsis' }, r.name),
          h('span', { key: 'p', className: 'sp-picker-num', style: { color: 'var(--text)' } }, fixed(r.price)),
          h('span', { key: 'ch', className: 'sp-picker-num', style: { color: toneOf(r.change_pct) } }, signedPct(r.change_pct)),
        ]))) : null,
        direct && !picked ? h('button', { key: 'direct', type: 'button', className: 'sp-linkbtn', onClick: () => onPick({ code: query.trim(), name: '', price: 0 }), style: { marginTop: 8, textAlign: 'left' } }, `本地快照没有命中，直接添加代码 ${query.trim()}（将实时拉取名称与现价）`) : null,
        picked ? h('div', { key: 'picked', className: 'sp-picked' }, [
          h('span', { key: 'c', className: 'sp-code', style: { fontWeight: 600 } }, picked.code), h('span', { key: 'n', className: 'sp-strong' }, picked.name || '（名称由实时行情补全）'),
          h('button', { key: 're', type: 'button', className: 'sp-iconbtn', onClick: () => { onPick(null); setQuery(''); setResults([]) }, style: { marginLeft: 'auto' } }, '重选'),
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
        title: editing ? `编辑真实持仓 · ${init.name || init.code}` : '添加真实持仓', subtitle: editing ? '修正股数 / 成本 / 止损止盈，不改动现金' : '记入真实台账（不扣减现金，不做模拟成交）', onClose: onCancel, width: 520,
        footer: [h(Btn, { key: 'cancel', onClick: onCancel }, '取消'), h(Btn, { key: 'ok', variant: 'primary', disabled: submitting || !(picked || (!editing && /^\d{6}$/.test(query.trim()))), onClick: submit, title: '确认添加/保存' }, submitting ? '保存中…' : (editing ? '保存修改' : '确认添加'))],
      }, [
        editing ? null : h(StockPicker, { key: 'picker', picked, query, setQuery, onPick: (item) => {
          setPicked(item); setError(null); setFetchedName(item?.name || '')
        } }),
        picked ? h('div', { key: 'quote', className: 'sp-quote' }, quoteBusy ? '正在拉取实时行情与均线指标…' : quote?.ok ? [
          h('div', { key: 'row', className: 'sp-quote-row' }, [
            h('span', { key: 'c', className: 'sp-code', style: { fontWeight: 600 } }, picked.code),
            h('span', { key: 'n', className: 'sp-strong' }, quote.name || name),
            h('span', { key: 'p', className: 'sp-mono', style: { color: 'var(--text)' } }, `现价 ${fixed(quote.price)} `), h('span', { key: 'ch', className: 'sp-mono', style: { color: toneOf(quote.change_pct) } }, signedPct(quote.change_pct)),
            h('span', { key: 'src', className: 'sp-hint', style: { marginLeft: 'auto' } }, `行情来源 ${quote.source || '—'}`),
          ]),
          quote.indicators ? h('div', { key: 'ind', className: 'sp-hint sp-mono', style: { marginTop: 4 } }, `MA5 ${fixed(quote.indicators.ma5)} · MA10 ${fixed(quote.indicators.ma10)} · MA20 ${fixed(quote.indicators.ma20)} · ATR ${fixed(quote.indicators.atr)} (${fixed(quote.indicators.atr_pct)}%) · 20日高/低 ${fixed(quote.indicators.high_20)}/${fixed(quote.indicators.low_20)} · 日K ${quote.indicators.kline_date || '—'}`) : null,
          !editing ? h('div', { key: 'fill', className: 'sp-inline-actions' }, [
            h('button', { key: 'f1', type: 'button', className: 'sp-chipbtn', onClick: () => setForm((f) => ({ ...f, cost_price: String(quote.price), stop_loss: (quote.price * 0.93).toFixed(2), take_profit: (quote.price * 1.08).toFixed(2) })) }, '按现价填入成本 · 止损-7% · 止盈+8%'),
            quote.indicators?.ma20 ? h('button', { key: 'f2', type: 'button', className: 'sp-chipbtn', onClick: () => setForm((f) => ({ ...f, cost_price: String(fixed(quote.indicators.ma20, 3)) })) }, `用 MA20 ${fixed(quote.indicators.ma20)} 作成本`) : null,
          ]) : null,
        ] : quote ? h('span', { key: 'fail', className: 'sp-amber' }, `实时行情暂不可用（${quote?.quote_error || '未知原因'}）；可直接手填成本价，稍后再点「刷新行情」`) : '—') : null,
        h('div', { key: 'grid', className: 'sp-form-grid' }, [
          h(Field, { key: 'shares', label: '股数（正整数）', type: 'text', inputMode: 'numeric', value: form.shares, onChange: setField('shares'), hint: '可填任意正整数，例如 100、200、500' }),
          h(Field, { key: 'cost', label: '成本价（元 / 股）', type: 'text', inputMode: 'decimal', value: form.cost_price, onChange: setField('cost_price'), hint: editing ? '修改成本只影响本行盈亏计算' : '留空会按实时现价预填' }),
          h(Field, { key: 'sl', label: '止损价（元，可选）', type: 'text', inputMode: 'decimal', value: form.stop_loss, onChange: setField('stop_loss'), hint: '留空 = 不设止损提醒，建议按纪律填写' }),
          h(Field, { key: 'tp', label: '止盈价（元，可选）', type: 'text', inputMode: 'decimal', value: form.take_profit, onChange: setField('take_profit'), hint: '留空 = 不设止盈提醒' }),
        ]),
        h(Field, { key: 'note', label: '备注（可选）', value: form.note, onChange: setField('note'), placeholder: '例如：从追踪池加入 / 实盘补录 / 波段仓' }),
        estimate !== null ? h('div', { key: 'est', className: 'sp-hint', style: { display: 'flex', gap: 14, flexWrap: 'wrap' } }, [
          h('span', { key: 'a' }, `持仓成本 ${money(estimate)} 元`),
          quote?.ok && quote.price ? h('span', { key: 'b' }, `按现价 ${fixed(quote.price)} 计市值 ${money(quote.price * sharesNum)} 元`) : null,
        ]) : null,
        error ? h('div', { key: 'err', className: 'sp-form-error' }, error) : null,
        h('div', { key: 'hint', className: 'sp-field-hint' }, editing ? '只修改本行记录的股数、成本、止损/止盈或备注；不会影响现金，也不会产生模拟成交。' : '同一代码已有真实持仓时自动合并加仓（按加权平均成本、累加股数）；这里只记录你的真实仓位，不会扣减现金或产生模拟成交。添加后会立刻尝试刷新实时现价。'),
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
        error ? h('div', { key: 'err', className: 'sp-form-error' }, error) : null,
      ])
    }

    /** Dialog: pick one stock from the tracking pool (模拟持仓追踪池 / 交易计划) to add to the real portfolio. */
    function PoolPickDialog(props) {
      const { items, existingCodes, onCancel, onPick } = props
      const [filter, setFilter] = React.useState('')
      const f = filter.trim().toLowerCase()
      const list = items.filter((x) => !f || String(x.code).includes(f) || String(x.name || '').toLowerCase().includes(f))
      return h(DialogFrame, { title: '从追踪池加入真实持仓', subtitle: `共 ${items.length} 只 · 已在真实持仓中的会标记`, onClose: onCancel, width: 620 }, [
        h('input', { key: 'f', className: 'sp-input', autoFocus: true, value: filter, onChange: (e) => setFilter(e.target.value), placeholder: '按代码 / 名称过滤…', style: { width: '100%', boxSizing: 'border-box' } }),
        items.length === 0 ? h('div', { key: 'e', className: 'sp-hint', style: { padding: '8px 0' } }, '追踪池为空。可先运行「今日选股」或「盘后追踪」生成追踪标的。')
          : list.length === 0 ? h('div', { key: 'nf', className: 'sp-hint', style: { padding: '8px 0' } }, '没有匹配的标的。')
            : h('div', { key: 'list', className: 'sp-picker', style: { maxHeight: '48vh', marginTop: 0 } }, list.map((x) => {
              const held = existingCodes.has(x.code)
              return h('button', { key: `${x.kind}:${x.code}`, type: 'button', onClick: () => onPick(x), className: 'sp-picker-item', style: { gridTemplateColumns: '64px 96px minmax(0,1fr) 90px 110px' } }, [
                h('span', { key: 'c', className: 'sp-code', style: { fontWeight: 600 } }, x.code),
                h('span', { key: 'n', className: 'sp-strong sp-ellipsis' }, x.name),
                h('span', { key: 's', className: 'sp-hint sp-ellipsis' }, x.label),
                h('span', { key: 'p', className: 'sp-picker-num', style: { color: 'var(--text)' } }, x.price ? fixed(x.price) : '—'),
                h('span', { key: 'h', className: `sp-hint sp-ellipsis${held ? ' sp-blue' : ''}`, style: { textAlign: 'right' } }, held ? '已持有·可加仓' : '点击加入 →'),
              ])
            })),
      ])
    }

    /** Rule-based advice card: verdict, key levels, T plan, stop plan, evidence. */
    function AdviceCard(props) {
      const { advice, loading, error, onRetry, title } = props
      if (loading) return h(Panel, { style: { padding: 16 } }, [h('div', { key: 't', className: 'sp-hint', style: { marginBottom: 8 } }, '正在生成操作建议…'), h(Skeleton, { key: 's', rows: 5 })])
      if (error) return h(Notice, { error: true, title: '建议生成失败', body: error, onRetry })
      if (!advice) return null
      const v = advice.verdict ?? {}
      const lv = advice.levels ?? {}
      const ind = advice.indicators ?? {}
      const tone = verdictColor(advice)
      const toneClass = badgeTone(tone) === 'risk' ? 'sp-red' : 'sp-blue'
      const tile = (k, val, color) => h(Tile, { key: k, label: k, value: val, color })
      return h(Panel, { style: { padding: 16 } }, [
        h('div', { key: 'hd', className: 'sp-toolbar', style: { gap: 8 } }, [
          h('span', { key: 't', className: 'sp-section-title' }, title ?? `操作建议 · ${advice.name ?? ''} ${advice.code}`),
          h(Badge, { key: 'a', color: tone }, v.action_label ?? '—'),
          h('span', { key: 'c', className: 'sp-hint sp-mono' }, `置信度 ${fixed((num(v.confidence) ?? 0) * 100, 0)}%`),
          h('span', { key: 'p', className: 'sp-mono sp-hint', style: { marginLeft: 'auto', color: 'var(--text)' } }, `现价 ${fixed(advice.price)} `, h('span', { style: { color: toneOf(advice.change_pct) } }, signedPct(advice.change_pct))),
          h('span', { key: 'src', className: 'sp-hint' }, `行情 ${advice.quote_source ?? '—'} · 日K ${advice.kline_date ?? '—'}`),
        ]),
        h('div', { key: 'one', className: 'sp-advice-one', style: { borderLeft: `2px solid ${tone}` } }, v.one_liner ?? ''),
        h('div', { key: 'tiles', className: 'sp-tile-grid', style: { gridTemplateColumns: 'repeat(auto-fit, minmax(116px, 1fr))' } }, [
          tile('建仓/试仓参考', fixed(lv.trial), 'var(--blue)'), tile('加仓档 1', fixed(lv.add1), 'var(--blue)'), tile('加仓档 2', lv.add2 !== null && lv.add2 !== undefined ? fixed(lv.add2) : '—', 'var(--blue)'),
          tile('减仓压力位', fixed(lv.reduce), ACT.reduce), tile('清仓/止损价', fixed(advice.effective_stop), ACT.clear), tile('止损依据', advice.stop_rule ?? '—', 'var(--text-2)'),
          tile('持仓成本', advice.holding ? fixed(advice.cost) : '未持仓', 'var(--text-2)'), tile('浮动盈亏', advice.holding ? `${(num(advice.pnl_pct) ?? 0) >= 0 ? '▲ +' : '▼ '}${fixed(advice.pnl_pct)}%` : '—', toneOf(advice.pnl_pct)),
          tile('持股数', advice.holding ? `${advice.shares ?? 0} 股` : '—', 'var(--text)'), tile('近5日振幅', `${fixed(ind.swing_pct)}%`, 'var(--text)'),
        ]),
        h('div', { key: 'tv', className: 'sp-grid-2' }, [
          h('div', { key: 't', className: 'sp-inset', style: { display: 'flex', flexDirection: 'column', gap: 5 } }, [
            h('div', { key: 't', className: 'sp-tile-label sp-blue', style: { fontWeight: 600 } }, '做 T 参考'),
            advice.t_ok && advice.t_plan ? h('div', { key: 'ok', style: { display: 'flex', flexDirection: 'column', gap: 4, fontSize: 'var(--fs-body)' } }, [
              h('div', { key: 'p', className: 'sp-mono', style: { display: 'flex', gap: 12, fontWeight: 600, flexWrap: 'wrap' } }, [h('span', { key: 'a', className: 'sp-blue' }, `高抛 ${fixed(advice.t_plan.sell_price)}`), h('span', { key: 'b', className: 'sp-blue' }, `回补 ${fixed(advice.t_plan.buy_price)}`), h('span', { key: 'c', style: { color: 'var(--text-2)', fontWeight: 400 } }, `振幅 ${fixed(advice.t_plan.swing_pct)}%`)]),
              h('div', { key: 's', className: 'sp-hint', style: { color: 'var(--text)', lineHeight: 1.6 } }, advice.t_plan.size_hint),
              h('div', { key: 'w', className: 'sp-hint sp-amber', style: { lineHeight: 1.6 } }, `⚠ ${advice.t_plan.warning}`),
            ]) : h('div', { key: 'no', className: 'sp-hint', style: { lineHeight: 1.6 } }, advice.t_reason || '当前不满足做 T 条件'),
          ]),
          h('div', { key: 'stop', className: 'sp-inset', style: { display: 'flex', flexDirection: 'column', gap: 5 } }, [
            h('div', { key: 't', className: 'sp-tile-label sp-amber', style: { fontWeight: 600 } }, '风控纪律'),
            h('div', { key: 'a', className: 'sp-hint', style: { color: 'var(--text)', lineHeight: 1.7 } }, `① 止损 ${fixed(advice.effective_stop)}（${advice.stop_rule}），距现价 ${fixed(advice.stop_dist_pct)}%；跌破按纪律离场。`),
            h('div', { key: 'b', className: 'sp-hint', style: { color: 'var(--text)', lineHeight: 1.7 } }, `② 均线：MA5 ${fixed(ind.ma5)} / MA10 ${fixed(ind.ma10)} / MA20 ${fixed(ind.ma20)} / MA60 ${fixed(ind.ma60)}；现价${ind.above_ma20 ? '在 MA20 上方' : '低于 MA20'}，均线${ind.ma_aligned ? '多头排列' : '未多头排列'}。`),
            h('div', { key: 'c', className: 'sp-hint', style: { color: 'var(--text)', lineHeight: 1.7 } }, `③ ATR ${fixed(ind.atr)}（${fixed(ind.atr_pct)}%）· 20日高/低 ${fixed(ind.high_20)}/${fixed(ind.low_20)} · 20日涨幅 ${signedPct(ind.ret20)} · 量比 ${fixed(ind.volume_ratio)}`),
            advice.kline_warning ? h('div', { key: 'w', className: 'sp-hint sp-amber', style: { marginTop: 3 } }, `⚠ ${advice.kline_warning}`) : null,
          ]),
        ]),
        h('div', { key: 'ev', className: 'sp-grid-2' }, [
          h('div', { key: 'r', className: 'sp-list-col' }, [
            h('div', { key: 't', className: 'sp-tile-label sp-blue', style: { fontWeight: 600 } }, '依据'),
            ...(v.reasons ?? []).map((x, i) => h('div', { key: i, className: 'sp-hint', style: { color: 'var(--text-2)', lineHeight: 1.65, paddingLeft: 8, borderLeft: '2px solid var(--blue)' } }, x)),
          ]),
          h('div', { key: 'k', className: 'sp-list-col' }, [
            h('div', { key: 't', className: 'sp-tile-label sp-amber', style: { fontWeight: 600 } }, '风险提示'),
            ...(v.risks ?? []).map((x, i) => h('div', { key: i, className: 'sp-hint', style: { color: 'var(--text-2)', lineHeight: 1.65, paddingLeft: 8, borderLeft: '2px solid var(--amber)' } }, x)),
          ]),
        ]),
        h('div', { key: 'note', className: 'sp-hint', style: { color: 'var(--text-3)' } }, `规则化建议（${advice.generated_at ?? ''}），基于实时行情与日K指标自动生成；仅供研究与模拟参考，不构成投资建议，不自动下单。`),
      ])
    }

    /** Smart stop-loss / take-profit recommendation panel for real holdings. */
    function SmartLevelsPanel(props) {
      const { levels, onRetry, onAdopt, adopting, onClose, positions } = props
      if (!levels || levels.status === 'idle') return null
      const byCode = {}
      for (const p of positions ?? []) byCode[p.code] = p
      if (levels.status === 'loading') return h(Panel, { key: 'levels' }, [
        h('div', { key: 't', className: 'sp-section-title', style: { marginBottom: 8 } }, '智能止损止盈建议 · 正在分析实时行情与日K指标…'),
        h(Skeleton, { key: 's', rows: 5 }),
      ])
      if (levels.status === 'error') return h(Panel, { key: 'levels' }, [
        h('div', { key: 't', className: 'sp-section-title', style: { marginBottom: 8 } }, '智能止损止盈建议'),
        h(Notice, { key: 'e', error: true, title: '智能分析失败', body: levels.error ?? '未知错误', onRetry }),
      ])
      const items = Array.isArray(levels.data?.items) ? levels.data.items : []
      const tile = (k, label, val, color, sub, anchor) => h('div', { key: k, className: 'sp-tile' }, [
        h('div', { key: 'l', className: 'sp-tile-label', style: { display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' } }, [h('span', { key: 't' }, label), sub ? h('span', { key: 's', className: 'sp-hint sp-mono' }, sub) : null]),
        h('div', { key: 'v', className: 'sp-tile-value', style: { color: color ?? 'var(--text)', whiteSpace: 'normal', overflowWrap: 'anywhere', lineHeight: 1.4, fontSize: 'var(--fs-page)' } }, val),
        anchor ? h('div', { key: 'a', className: 'sp-hint', style: { color: 'var(--text-3)', lineHeight: 1.5 } }, anchor) : null,
      ])
      return h(Panel, { key: 'levels' }, [
        h('div', { key: 'hd', className: 'sp-toolbar', style: { marginBottom: 10 } }, [
          h('span', { key: 't', className: 'sp-section-title' }, '✦ 智能止损止盈建议'),
          h(Badge, { key: 'b', color: C.accent }, `真实持仓 ${items.length} 只`),
          h('span', { key: 'h', className: 'sp-hint' }, `规则引擎：趋势阶段 + 浮盈档位 + 均线/成本移动止损 + 前高/ATR 压力位 + 分批减仓 · 生成于 ${String(levels.data?.generated_at ?? '').replace('T', ' ').slice(0, 19)}`),
          h(Btn, { key: 'x', variant: 'ghost', small: true, onClick: onClose, style: { marginLeft: 'auto' } }, '收起'),
        ]),
        h('div', { key: 'list', style: { display: 'flex', flexDirection: 'column', gap: 12 } }, items.map((it) => {
          if (!it || it.ok === false) return h('div', { key: it?.code ?? Math.random(), className: 'sp-notice sp-notice-warn' }, `${it?.name ?? ''} ${it?.code ?? ''}：${it?.error ?? '无法分析'}`)
          const saved = byCode[it.code] ?? {}
          const tg = Array.isArray(it.take_profit_targets) ? it.take_profit_targets : []
          const tp1 = tg[0]?.price
          const stageColor = it.stage === 'accelerating' ? C.warn : it.stage === 'weak' ? C.dim : it.stage === 'uptrend' ? C.accent : C.dim
          const stageLabel = { accelerating: '加速高波动', uptrend: '上升趋势', ranging: '高位震荡', neutral: '均线纠缠', weak: '趋势走弱', unknown: '数据不足' }[it.stage] ?? it.stage
          const stopAdopted = saved.stop_loss !== null && saved.stop_loss !== undefined && Math.abs(num(saved.stop_loss) - num(it.stop_loss)) < 0.005
          const tpAdopted = saved.take_profit !== null && saved.take_profit !== undefined && Math.abs(num(saved.take_profit) - num(tp1)) < 0.005
          const bothAdopted = stopAdopted && tpAdopted
          const busy = adopting === it.code
          return h('div', { key: it.code, className: 'sp-inset', style: { display: 'flex', flexDirection: 'column', gap: 10 } }, [
            h('div', { key: 'top', className: 'sp-toolbar', style: { gap: 8 } }, [
              h('span', { key: 'n', className: 'sp-code', style: { fontWeight: 600 } }, it.code), h('span', { key: 'nm', className: 'sp-strong' }, it.name),
              h(Badge, { key: 'st', color: stageColor }, stageLabel),
              h('span', { key: 'act', className: 'sp-strong', style: { fontWeight: 600 } }, it.action),
              h('span', { key: 'px', className: 'sp-mono sp-hint', style: { marginLeft: 'auto' } }, `现价 `, h('span', { style: { color: 'var(--text)', fontWeight: 600 } }, fixed(it.price)), it.change_pct !== null && it.change_pct !== undefined ? h('span', { style: { color: toneOf(it.change_pct), marginLeft: 4 } }, signedPct(it.change_pct)) : null, ` · 成本 ${fixed(it.cost_price, 3)} · ${it.shares} 股 · 浮盈 `, h('span', { style: { color: toneOf(it.pnl_pct), fontWeight: 600 } }, `${signedPct(it.pnl_pct)}（${it.pnl_amt >= 0 ? '+' : ''}${money(it.pnl_amt)} 元）`)),
            ]),
            h('div', { key: 'stage', className: 'sp-hint', style: { lineHeight: 1.6 } }, it.stage_text),
            h('div', { key: 'tiles', className: 'sp-tile-grid', style: { gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))' } }, [
              tile('stop', '建议止损价', fixed(it.stop_loss), 'var(--amber)', `距现价 ${fixed(it.stop_gap_pct)}%`, it.stop_anchor),
              ...tg.map((x, i) => tile(`tp${i}`, `${x.label} · ${x.reduce_label}`, fixed(x.price), 'var(--blue)', `距现价 +${fixed(x.gain_pct)}% · 较成本 +${fixed(x.gain_from_cost_pct)}%`, x.anchor)),
              tile('rr', '盈亏比（至第一 / 第二目标）', `${fixed(it.risk_reward_ratio)} / ${fixed(it.risk_reward_to_tp2)}`, 'var(--text)', '风险 = 现价 − 建议止损', null),
              tile('lock', '止损触发时锁定利润', `${it.locked_profit_at_stop >= 0 ? '+' : ''}${money(it.locked_profit_at_stop)} 元`, toneOf(it.locked_profit_at_stop), `最大回撤（现价→止损）${money(it.max_loss_amount)} 元`, `较成本 ${fixed(it.stop_gap_from_cost_pct)}%`),
            ]),
            h('div', { key: 'why', className: 'sp-grid-2' }, [
              h('div', { key: 'r', className: 'sp-list-col' }, [
                h('div', { key: 't', className: 'sp-tile-label sp-blue' }, '依据'),
                ...(it.reasons ?? []).map((x, i) => h('div', { key: i, className: 'sp-hint', style: { color: 'var(--text-2)', lineHeight: 1.6, paddingLeft: 8, borderLeft: '2px solid var(--blue)' } }, x)),
              ]),
              h('div', { key: 'k', className: 'sp-list-col' }, [
                h('div', { key: 't', className: 'sp-tile-label sp-amber' }, '风险提示'),
                ...(it.risks ?? []).map((x, i) => h('div', { key: i, className: 'sp-hint', style: { color: 'var(--text-2)', lineHeight: 1.6, paddingLeft: 8, borderLeft: '2px solid var(--amber)' } }, x)),
              ]),
            ]),
            it.kline_warning ? h('div', { key: 'kw', className: 'sp-hint sp-amber' }, `⚠ ${it.kline_warning}`) : null,
            h('div', { key: 'ft', style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', borderTop: '1px solid var(--line)', paddingTop: 8 } }, [
              h('span', { key: 'cur', className: 'sp-hint' }, `台账当前：止损 ${saved.stop_loss ? fixed(saved.stop_loss) : '未设'} · 止盈 ${saved.take_profit ? fixed(saved.take_profit) : '未设'}`),
              bothAdopted ? h(Badge, { key: 'ok', color: C.accent }, '✓ 已采纳到台账') : null,
              h('div', { key: 'sp', style: { flex: 1 } }),
              h(Btn, { key: 's', disabled: busy || stopAdopted, onClick: () => onAdopt(it, 'stop'), title: '只把建议止损价写入台账' }, stopAdopted ? '止损已采纳' : '仅采纳止损'),
              h(Btn, { key: 't', disabled: busy || tpAdopted, onClick: () => onAdopt(it, 'take'), title: '只把第一目标价写入台账止盈价' }, tpAdopted ? '止盈已采纳' : '仅采纳第一目标'),
              h(Btn, { key: 'b', variant: 'ghost', disabled: busy, onClick: () => onAdopt(it, 'both'), title: '把建议止损价与第一目标价写入台账（不自动下单）' }, busy ? '写入中…' : bothAdopted ? '重新写入台账' : `采纳建议：止损 ${fixed(it.stop_loss)} + 止盈 ${fixed(tp1)}`),
            ]),
          ])
        })),
        h('div', { key: 'note', className: 'sp-hint', style: { color: 'var(--text-3)', marginTop: 10 } }, '口径：止损取「趋势阶段 + 浮盈档位」的结构位（浮盈≥25% 跟随 MA5/MA10 移动止盈，≥10% 用 max(成本, MA10)，≥5% 上移到成本线，不足 5% 用平台下沿/2×ATR/成本×0.93 中较紧者），并约束在现价下方 3%–12%；三档止盈锚定 5/10/20 日高点与 ATR 倍数（1.5×/2.5×/4–5×），按 30%/40%/30% 分批减仓。以上为规则化研究参考，不构成投资建议，不自动下单；「采纳」仅写入本机真实持仓台账的止损价/止盈价字段。'),
      ])
    }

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
        holding: { order: 0, tone: 'info' },
        watching: { order: 1, tone: 'neutral' },
        observing: { order: 2, tone: 'neutral' },
        closed: { order: 3, tone: 'neutral' },
      }
      const poolMeta = (st) => POOL_STATUS_META[st] ?? { order: 9, tone: 'neutral' }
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

      const cash = num(real?.cash) ?? 0
      const totalAssets = num(real?.total_assets) ?? (cash + myPositions.reduce((s, p) => s + (num(p.market_value) ?? 0), 0))
      const mv = num(real?.market_value) ?? myPositions.reduce((s, p) => s + (num(p.market_value) ?? 0), 0)
      const pnl = num(real?.pnl) ?? myPositions.reduce((s, p) => s + (num(p.pnl) ?? 0), 0)
      const costValue = num(real?.cost_value) ?? myPositions.reduce((s, p) => s + (num(p.cost_value) ?? ((num(p.cost_price) ?? 0) * (num(p.shares) ?? 0))), 0)
      const pnlPct = num(real?.pnl_pct) ?? (costValue > 0 ? (pnl / costValue) * 100 : null)
      const posPct = totalAssets > 0 ? (mv / totalAssets) * 100 : null
      return h('div', { className: 'sp-stack' }, [
        h(PageHeader, { key: 'ph', title: '持仓', sub: `真实持仓 ${myPositions.length} 只 · 追踪池 ${positions.length} 条计划`, children: [
          h(Btn, { key: 'add', variant: 'primary', onClick: () => { setAddPreset(null); setShowAdd(true) }, title: '搜索任意 A 股并添加到真实持仓' }, '＋ 添加真实持仓'),
        ] }),
        notice ? h('div', { key: 'notice', className: `sp-notice sp-notice-${notice.tone === 'error' ? 'error' : notice.tone === 'warn' ? 'warn' : 'info'}`, role: 'status', style: { display: 'flex', alignItems: 'center', gap: 8 } }, [
          h('span', { key: 't', className: 'sp-notice-body', style: { color: 'var(--text)' } }, notice.text),
          h('button', { key: 'x', type: 'button', onClick: () => setNotice(null), 'aria-label': '关闭提示', className: 'sp-dialog-x', style: { marginLeft: 'auto' } }, '×'),
        ]) : null,

        /* ---- account summary cards: real account only ---- */
        h('div', { key: 'cards', className: 'sp-kpis' }, [
          h('div', { key: 'cash', className: 'sp-kpi' }, [
            h('div', { key: 'l', style: { display: 'flex', alignItems: 'center', gap: 6 } }, [
              h('span', { key: 't', className: 'sp-kpi-label' }, '可用现金'),
              h('button', { key: 'e', type: 'button', onClick: () => setShowCash(true), title: '设置可用现金', className: 'sp-linkbtn', style: { marginLeft: 'auto', fontSize: 'var(--fs-aux)' } }, '✎ 设置现金'),
            ]),
            h('div', { key: 'v', className: 'sp-kpi-value' }, `${money(cash)} 元`),
            h('div', { key: 'sub', className: 'sp-kpi-sub' }, real?.cash_set ? `上次设置于 ${String(real?.updated_at ?? '').slice(0, 10)}` : '尚未设置 · 当前按 0 计'),
          ]),
          h(Card, { key: 'mv', label: '持仓市值', value: `${money(mv)} 元`, sub: `真实持仓 ${myPositions.length} 只 · 成本 ${money(costValue)} 元` }),
          h(Card, { key: 'pnl', label: '浮动盈亏', value: `${pnl >= 0 ? '▲ +' : '▼ '}${money(pnl)} 元`, color: toneOf(pnl), sub: `持仓收益率 ${signedPct(pnlPct)}` }),
          h(Card, { key: 'assets', label: '总资产（现金 + 市值）', value: `${money(totalAssets)} 元`, sub: `仓位 ${fixed(posPct, 2)}% · 现金占比 ${fixed(totalAssets > 0 ? (cash / totalAssets) * 100 : null, 2)}%` }),
        ]),

        /* ---- real holdings ---- */
        h(Panel, { key: 'my' }, [
          h(PanelHead, { key: 'hd', title: `真实持仓 · ${myPositions.length} 只`, tag: h(Badge, { key: 'src', color: C.accent }, '真实台账 · 本机保存') }),
          h('div', { key: 'h', className: 'sp-hint', style: { marginTop: 4, marginBottom: 10 } }, '你实际持有的股票；现价来自实时行情，点任意一行查看操作建议（建仓/加仓/做T/减仓/清仓）'),
          h('div', { key: 'tools', className: 'sp-toolbar', style: { marginBottom: 12 } }, [
            h(Btn, { key: 'smart', disabled: levels.status === 'loading' || myPositions.length === 0, onClick: runSmartLevels, title: '基于实时行情与日K指标，为全部真实持仓智能推荐止损价与三档止盈价' }, levels.status === 'loading' ? '✦ 智能分析中…' : '✦ 智能止损止盈'),
            h(Btn, { key: 'rf', disabled: refreshing || myPositions.length === 0, onClick: () => refreshQuotes(), title: auto ? '立即用实时行情刷新全部真实持仓（自动刷新已开启）' : '自动刷新已暂停 · 点击立即刷新一次行情' }, refreshing ? '行情刷新中…' : '↻ 立即刷新'),
            h('label', { key: 'auto', className: 'sp-hint', title: auto ? `每 ${AUTO_REFRESH_MS / 1000} 秒自动刷新一次（仅在本页可见时）· 点击暂停` : `自动刷新已暂停 · 点击恢复每 ${AUTO_REFRESH_MS / 1000} 秒自动刷新`, style: { display: 'inline-flex', alignItems: 'center', gap: 6, cursor: myPositions.length === 0 ? 'default' : 'pointer', opacity: myPositions.length === 0 ? 0.5 : 1, whiteSpace: 'nowrap' } }, [
              h('input', { key: 'sw', type: 'checkbox', role: 'switch', 'aria-label': '自动刷新行情', className: 'sp-switch', checked: auto, disabled: myPositions.length === 0, onChange: () => { setAuto((on) => !on); setNotice(null) } }),
              `自动刷新 · ${AUTO_REFRESH_MS / 1000} 秒`,
            ]),
            h('span', { key: 'sp', className: 'sp-spacer' }),
            h(Btn, { key: 'pool', onClick: () => setShowPool(true), title: '从模拟持仓追踪池 / 交易计划中选择一只加入真实持仓' }, '⇩ 从追踪池加入'),
          ]),
          myPositions.length === 0
            ? h('div', { key: 'e', className: 'sp-hint', style: { lineHeight: 1.8, padding: '6px 0' } }, '真实持仓为空。点右上角「＋ 添加真实持仓」搜索代码/名称手动添加，或点「⇩ 从追踪池加入」从模拟持仓追踪池 / 交易计划中选择。')
            : h('div', { key: 'tbl', className: 'sp-table-wrap' }, h('table', { className: 'sp-table' }, [
                h('colgroup', { key: 'cg' }, ['6%', '8%', '5.5%', '5.5%', '5.5%', '7.5%', '7%', '8%', '7.5%', '5.5%', '5.5%', '5.5%', '8.5%', '14.5%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
                h('thead', { key: 'h' }, h('tr', {}, ['代码', '名称', '成本价', '持股数', '现价', '涨跌幅', '市值(元)', '浮动盈亏(元)', '盈亏率', '仓位占比', '止损价', '止盈价', '现价时间', '操作'].map((c, i) => h('th', { key: c, className: i >= 2 && i <= 12 ? 'num' : undefined }, c)))),
                h('tbody', { key: 'b' }, myPositions.map((p) => {
                  const sel = realSel(p)
                  const chg = num(p.change_pct)
                  const stamp = String(p.last_price_at || '').slice(0, 16)
                  const stampParts = stamp ? stamp.split(' ') : []
                  return h('tr', { key: p.code, className: selected?.key === sel.key ? 'sp-row-click sp-selected' : 'sp-row-click', onClick: () => pick(sel), tabIndex: 0, onKeyDown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(sel) } }, 'aria-selected': selected?.key === sel.key }, [
                    h('td', { key: 'c' }, h('span', { className: 'sp-code', style: { fontWeight: 600 } }, p.code)),
                    h('td', { key: 'n' }, [h('div', { key: 'nm', className: 'sp-strong', title: p.name || p.code }, p.name || p.code), p.note ? h('div', { key: 'nt', className: 'sp-hint', style: { color: 'var(--text-3)' }, title: p.note }, p.note) : null]),
                    h('td', { key: 'p', className: 'num' }, fixed(p.cost_price, 3)),
                    h('td', { key: 'q', className: 'num' }, String(p.shares ?? '—')),
                    h('td', { key: 'lp', className: 'num sp-strong' }, fixed(p.last_price)),
                    h('td', { key: 'chg', className: 'num', style: { color: toneOf(chg) } }, chg === null ? '—' : signedPct(chg)),
                    h('td', { key: 'mv', className: 'num' }, money(p.market_value)),
                    h('td', { key: 'pnl', className: 'num', style: { color: toneOf(p.pnl) } }, `${(num(p.pnl) ?? 0) >= 0 ? '▲ +' : '▼ '}${money(p.pnl)}`),
                    h('td', { key: 'pct', className: 'num', style: { color: toneOf(p.pnl_pct) } }, signedPct(p.pnl_pct)),
                    h('td', { key: 'w', className: 'num' }, `${fixed(p.weight_pct, 1)}%`),
                    h('td', { key: 'sl', className: 'num sp-amber' }, p.stop_loss !== null && p.stop_loss !== undefined ? fixed(p.stop_loss) : '—'),
                    h('td', { key: 'tp', className: 'num sp-blue' }, p.take_profit !== null && p.take_profit !== undefined ? fixed(p.take_profit) : '—'),
                    h('td', { key: 'd', className: 'sp-hint', style: { paddingLeft: 4, paddingRight: 4, whiteSpace: 'normal', lineHeight: 1.45, color: 'var(--text-3)' } }, [h('div', { key: 'a', className: 'sp-mono' }, stampParts[0] || '—'), stampParts[1] ? h('div', { key: 't', className: 'sp-mono' }, stampParts[1]) : null, h('div', { key: 'b' }, p.last_price_source === 'cost' || !p.last_price_source ? '尚未刷新行情' : `来源 ${p.last_price_source}`)]),
                    h('td', { key: 'act' }, h('div', { className: 'sp-cell-actions' }, [
                      h('button', { key: 'v', type: 'button', title: '查看操作建议', onClick: (e) => { e.stopPropagation(); pick(sel) }, className: 'sp-linkbtn', style: { padding: '2px 4px' } }, selected?.key === sel.key ? '查看中' : '建议'),
                      h('button', { key: 'e', type: 'button', title: '编辑股数 / 成本 / 止损止盈 / 备注', onClick: (e) => { e.stopPropagation(); setEditing(p) }, className: 'sp-iconbtn' }, '编辑'),
                      confirmDelete === p.code
                        ? [h('button', { key: 'y', type: 'button', title: '确认删除', onClick: (e) => { e.stopPropagation(); removeReal(p) }, className: 'sp-iconbtn danger' }, '确认删除'),
                           h('button', { key: 'n', type: 'button', onClick: (e) => { e.stopPropagation(); setConfirmDelete(null) }, className: 'sp-iconbtn' }, '取消')]
                        : h('button', { key: 'd', type: 'button', title: '从真实持仓删除（仅删记录，不影响现金）', onClick: (e) => { e.stopPropagation(); setConfirmDelete(p.code) }, className: 'sp-iconbtn danger' }, '删除'),
                    ])),
                  ])
                })),
              ])),
          h('div', { key: 'foot', style: { display: 'flex', alignItems: 'center', gap: 10, marginTop: 10, flexWrap: 'wrap' } }, [
            h('span', { key: 'f1', className: 'sp-hint' }, '口径：市值 = 现价 × 股数；浮动盈亏 = 市值 − 成本价 × 股数；总资产 = 手动设置的现金 + 持仓市值；盈亏率 = 浮动盈亏 ÷ 持仓成本。'),
            h('span', { key: 'sync', className: auto && myPositions.length > 0 ? 'sp-hint sp-blue' : 'sp-hint' }, myPositions.length === 0 ? '自动刷新待命 · 添加持仓后生效' : auto ? `自动刷新已开启 · 每 ${AUTO_REFRESH_MS / 1000} 秒${lastSync ? ` · 上次成功 ${timeText(lastSync)}` : ''}` : '自动刷新已暂停'),
            h('span', { key: 'f2', className: 'sp-hint sp-mono', style: { marginLeft: 'auto' } }, `台账 ${real?.path ? String(real.path).replace(/\\/g, '/') : '—'}`),
          ]),
        ]),
        levels.status !== 'idle' ? h(SmartLevelsPanel, { key: 'levels', levels, positions: myPositions, adopting, onRetry: runSmartLevels, onAdopt: adoptLevels, onClose: () => setLevels({ status: 'idle', data: null, error: null }) }) : null,
        selected ? h('div', { key: 'advice' }, h(AdviceCard, { advice: advice.data, loading: advice.status === 'loading', error: advice.status === 'error' ? advice.error : null, onRetry: () => selected && runAdvice(selected), title: `操作建议 · ${selected.name ?? ''} ${selected.code}` })) : null,

        /* ---- tracking pool (read-only source for adding) ---- */
        h(Panel, { key: 'pos' }, [
          h(PanelHead, { key: 'hd', title: `追踪池（${positions.length} 条计划 · 只读）`, tag: h('span', { key: 'tags', className: 'sp-toolbar', style: { gap: 6 } }, ['holding', 'watching', 'observing', 'closed'].map((st) => {
            const n = positions.filter((p) => p.status === st).length
            if (n === 0) return null
            return h(Badge, { key: `k-${st}`, tone: poolMeta(st).tone }, `${statusWord(st, t)} ${n}`)
          }).filter(Boolean)), children: h(Btn, { key: 'track', disabled: busy, onClick: onRunTrack }, busy ? t('jobRunning') : t('runTrack')) }),
          h('div', { key: 'h', className: 'sp-hint', style: { marginTop: 4, marginBottom: 10 } }, '选股/盘后追踪生成的计划与模拟持仓；这里只作为「加入真实持仓」的来源，不再展示模拟账户'),
          positions.length === 0 ? h('div', { key: 'e', className: 'sp-toolbar' }, [
            h('span', { key: 't', className: 'sp-hint' }, '追踪池为空；运行选股后，计划会自动进入追踪池。'), h(Btn, { key: 'go', small: true, onClick: () => onNav('screen') }, t('runScreen')),
          ])
            : h('div', { key: 'tbl', className: 'sp-table-wrap' }, h('table', { className: 'sp-table' }, [
                h('colgroup', { key: 'cg' }, ['7%', '11%', '8%', '8%', '8%', '8%', '8%', '9%', '20%', '13%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
                h('thead', { key: 'h' }, h('tr', {}, ['代码', '名称', '状态', '触发价', '止损价', 'MA20', '最近价', '更新日期', '备注', '加入真实持仓'].map((c, i) => h('th', { key: c, className: i >= 3 && i <= 6 ? 'num' : undefined }, c)))),
                h('tbody', { key: 'b' }, poolSorted.map((p) => {
                  const held = realCodes.has(p.code)
                  const meta = poolMeta(p.status)
                  const sel = { key: `paper:${p.plan_id}`, code: p.code, plan_id: p.plan_id, kind: p.status === 'holding' ? 'paper' : 'candidate', name: p.name }
                  const rowActive = selected?.key === sel.key
                  return h('tr', { key: p.plan_id, className: rowActive ? 'sp-row-click sp-selected' : 'sp-row-click', onClick: () => pick(sel), tabIndex: 0, onKeyDown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(sel) } }, 'aria-selected': rowActive }, [
                    h('td', { key: 'c' }, h('span', { className: 'sp-code' }, p.code)), h('td', { key: 'n', className: 'sp-ellipsis', title: p.name }, p.name),
                    h('td', { key: 's' }, h(Badge, { tone: meta.tone }, statusWord(p.status, t))),
                    h('td', { key: 't', className: 'num sp-blue' }, fixed(p.entry_trigger_price)), h('td', { key: 'l', className: 'num sp-amber' }, fixed(p.stop_loss_price)),
                    h('td', { key: 'm', className: 'num' }, fixed(p.ma20)), h('td', { key: 'lp', className: 'num' }, fixed(p.state?.last_price)),
                    h('td', { key: 'u', className: 'sp-hint' }, String(p.updated_at ?? '').slice(0, 10)),
                    h('td', { key: 'note', className: 'sp-hint', title: p.remaining_shares === 0 && p.status !== 'closed' ? `计划买入 ${p.original_shares ?? 0} 股，等待触发` : (p.status === 'closed' ? `已清仓 · 实现盈亏 ${money(p.state?.realized_pnl)}` : `成本 ${fixed(p.avg_cost)} · 峰值 ${fixed(p.state?.peak_close)}`) }, p.remaining_shares === 0 && p.status !== 'closed' ? `计划买入 ${p.original_shares ?? 0} 股，等待触发` : (p.status === 'closed' ? `已清仓 · 实现盈亏 ${money(p.state?.realized_pnl)}` : `成本 ${fixed(p.avg_cost)} · 峰值 ${fixed(p.state?.peak_close)}`)),
                    h('td', { key: 'add' }, h('button', { type: 'button', title: held ? '已在真实持仓中，点击可继续加仓' : '把这只见标的加入真实持仓', onClick: (e) => { e.stopPropagation(); const it = poolItems.find((x) => x.code === p.code); if (it) addFromPool(it) }, className: 'sp-linkbtn' }, held ? '加仓' : '＋ 加入持仓')),
                  ])
                })),
              ])),
        ]),

        /* ---- tracking events (only informational) ---- */
        h(Panel, { key: 'events' }, [
          h(PanelHead, { key: 'hd', title: `追踪池事件（${events.length} 条 · 仅模拟追踪参考）` }),
          events.length === 0 ? h('div', { key: 'e', className: 'sp-hint', style: { marginTop: 8 } }, '暂无追踪事件；盘后运行「盘后追踪」后会生成触发买入/止损/止盈提醒。')
            : h('div', { key: 'l', style: { display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 220, overflow: 'auto', marginTop: 10 } }, events.slice(0, 30).map((e, i) => {
              const danger = e.event_type === 'danger'
              const tone = danger ? 'risk' : (e.event_type === 'success' || e.event_type === 'buy' ? 'info' : 'neutral')
              return h('div', { key: `${e.dedupe_key || i}`, className: 'sp-event' }, [
                h('div', { key: 'h', className: 'sp-event-head' }, [
                  h('span', { key: 'd', className: 'sp-hint sp-mono', style: { color: 'var(--text-3)' } }, e.event_date), h('span', { key: 'c', className: 'sp-code sp-mono' }, e.code), h('span', { key: 'n', className: 'sp-strong' }, e.name),
                  h('span', { key: 't', style: { marginLeft: 'auto' } }, h(Badge, { tone }, String(e.event_type ?? '').toUpperCase())),
                ]),
                h('div', { key: 'm', className: 'sp-hint', style: { color: 'var(--text-2)', lineHeight: 1.55 } }, e.message ?? ''),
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
    /** Analysis verdict colour: driven by the action (clear/reduce = risk red, add/T = info blue), not by market up/down. */
    const ANALYSIS_TONE = { danger: ACT.clear, warn: ACT.reduce, accent: C.dim, dim: C.dim, secondary: C.dim }
    const verdictColor = (item) => {
      const v = item?.verdict ?? item ?? {}
      const key = actionKeyOf(v.action, v.action_label)
      if (key) return ACT[key]
      return v.tone === 'accent' ? C.target : (ANALYSIS_TONE[v.tone] ?? C.dim)
    }
    const actionTone = (label) => {
      const s = String(label ?? '')
      if (/清仓|减仓|止损/.test(s)) return 'risk'
      if (/加仓|做\s*T|做T/.test(s)) return 'info'
      return 'neutral'
    }

    /** Horizontal price track: stop (amber) → cost (grey) → price (white bold) → TP1..3 (blue). Labels wrap below. */
    function PriceTrack(props) {
      const { item } = props
      const rng = item.range ?? {}
      const lo = num(rng.low), hi = num(rng.high)
      if (!(hi > lo)) return null
      const pos = (v) => Math.max(0, Math.min(100, ((num(v) - lo) / (hi - lo)) * 100))
      const marks = [
        { k: 'stop', v: item.stop_loss, cls: 'stop', label: '止损', weight: 400 },
        { k: 'cost', v: item.cost_price, cls: 'cost', label: '成本', weight: 400 },
        { k: 'price', v: item.price, cls: 'price', label: '现价', weight: 700 },
        ...(item.take_profit_targets ?? []).map((x, i) => ({ k: `tp${i}`, v: x.price, cls: 'tp', label: `T${i + 1}`, weight: 600 })),
      ]
      const valid = marks.filter((m) => num(m.v) !== null)
      const inRange = (m) => num(m.v) >= lo && num(m.v) <= hi
      const stopX = pos(item.stop_loss); const priceX = pos(item.price)
      return h('div', { className: 'sp-price-track' }, [
        h('div', { key: 'track', className: 'sp-price-track-track' }, [
          h('div', { key: 'bar', className: 'sp-price-track-bar', style: { background: `linear-gradient(90deg, var(--amber) 0%, var(--amber) ${stopX}%, var(--blue) ${priceX}%, var(--blue-text) 100%)` } }),
          ...valid.filter(inRange).map((m) => h('div', { key: m.k, title: `${m.label} ${fixed(m.v)}`, className: `sp-price-mark ${m.cls}`, style: { left: `calc(${pos(m.v)}% + 6px)` } })),
        ]),
        h('div', { key: 'labels', className: 'sp-price-legend' }, valid.map((m) => h('span', { key: m.k, title: inRange(m) ? '' : '价位在当前区间外', className: `sp-price-legend-item ${m.cls}${inRange(m) ? '' : ' out'}`, style: { fontWeight: m.weight } }, `${m.label} ${fixed(m.v)}`))),
      ])
    }

    /** V2.1: 四类结构化策略方案（清仓 / 减仓 / 加仓 / 做T）面板，固定 2×2。 */
    function StrategyPanel(props) {
      const { strategy, mode } = props
      if (!strategy) return null
      const sClear = strategy.clear ?? {}
      const sReduce = strategy.reduce ?? {}
      const sAdd = strategy.add ?? {}
      const sT = strategy.t_trade ?? {}
      const box = (key, title, tone, eligible, eligibleText, body) => h('div', { key, className: `sp-strategy-card${eligible ? ` on ${tone}` : ''}` }, [
        h('div', { key: 'hd', className: 'sp-strategy-head', style: { marginBottom: 0 } }, [
          h('span', { key: 't', className: 'sp-strategy-title' }, title),
          h('span', { key: 'b', style: { marginLeft: 'auto' } }, h(Badge, { tone: eligible ? tone : 'neutral' }, eligibleText)),
        ]),
        ...body,
      ])
      const line = (k, text, cls) => h('div', { key: k, className: `sp-line${cls ? ` ${cls}` : ''}` }, text)
      const small = (k, text) => h('div', { key: k, className: 'sp-advice-note' }, text)
      const mono = (k, text, cls) => h('div', { key: k, className: `sp-line sp-mono${cls ? ` ${cls}` : ''}` }, text)

      // 清仓：已触发的触发条件用风险红；预计盈亏属于行情，用涨跌色
      const clearBody = [
        mono('p', `清仓参考价 ${fixed(sClear.price)} · 全部 ${sClear.shares ?? 0} 股 · 预计 ${(sClear.pnl_amt ?? 0) >= 0 ? '▲ +' : '▼ '}${money(sClear.pnl_amt)} 元（${signedPct(sClear.pnl_pct)}）`),
        line('c', sClear.eligible ? `已触发：${(sClear.conditions ?? []).join('；')}` : (sClear.reason ?? '未触发'), sClear.eligible ? 'sp-danger-text' : ''),
        small('e', `执行：${sClear.execution ?? '—'}`),
      ]
      // 减仓
      const tiers = sReduce.tiers ?? []
      const triggered = sReduce.triggered ?? []
      const reduceBody = [
        triggered.length > 0 ? mono('tg', `已触发：${triggered.map((x) => `${x.trigger} → 减 ${x.shares} 股`).join('；')}`, 'sp-danger-text') : null,
        ...tiers.slice(0, 4).map((t, i) => mono(`t${i}`, `${t.hit ? '● ' : '○ '}${t.trigger} → 减 ${fixed(t.ratio * 100, 0)}%（${t.shares} 股，约 ${money(t.amount)} 元）`, t.hit ? 'sp-danger-text' : '')),
        ...(sReduce.skipped ?? []).slice(0, 2).map((t, i) => small(`sk${i}`, `${t.trigger}：${t.note}`)),
        tiers.length === 0 && (sReduce.skipped ?? []).length === 0 ? line('no', sReduce.reason ?? '暂无减仓档位', 'sp-muted') : null,
      ].filter(Boolean)
      // 加仓
      const addTiers = sAdd.tiers ?? []
      const addBody = [
        ...addTiers.slice(0, 2).map((t, i) => mono(`at${i}`, `${i === 0 ? '首档' : '次档'} ${fixed(t.price)} · ${fixed(t.ratio * 100, 0)}% → ${t.shares} 股 / ${money(t.amount)} 元${t.shares ? '' : '（不足 1 手）'}`, sAdd.eligible ? 'sp-blue-strong' : '')),
        sAdd.new_avg_cost ? small('na', `首档加仓后：加权成本约 ${fixed(sAdd.new_avg_cost, 3)} 元 · 新止损参考 ${fixed(sAdd.new_stop)} 元（旧止损不变）`) : null,
        sAdd.eligible
          ? line('ok', `可加仓：${sAdd.reason ?? ''}`, 'sp-blue-strong')
          : h('div', { key: 'bl', className: 'sp-list-col' }, [
              h('div', { key: 'h', className: 'sp-line sp-amber', style: { fontWeight: 600 } }, `不可加仓（${(sAdd.blockers ?? []).length} 项约束未通过）`),
              ...(sAdd.blockers ?? []).slice(0, 4).map((b, i) => small(`b${i}`, `· ${b}`)),
              (sAdd.blockers ?? []).length > 4 ? small('more', `… 另 ${sAdd.blockers.length - 4} 项`) : null,
            ]),
      ].filter(Boolean)
      // 做T
      const tBody = sT.eligible ? [
        mono('p', `${sT.type_label ?? '反 T'} · 高抛 ${fixed(sT.sell_price)} → 回补 ${fixed(sT.buy_price)} · ${sT.shares} 股（底仓 ${fixed(sT.spread_pct)}% 价差）`, 'sp-blue-strong'),
        mono('n', `预计价差 +${money(sT.gross_profit)} 元 · 费用约 ${money(sT.est_fee)} 元 · 滑点约 ${money(sT.est_slippage)} 元 · 扣费后净收益约 ${money(sT.est_net_after_slippage)} 元`),
        small('a', `高抛锚：${sT.sell_anchor ?? '—'}；回补锚：${sT.buy_anchor ?? '—'}；5 日振幅 ${fixed(sT.swing_pct)}%`),
        ...(sT.conditions ?? []).slice(1).map((c, i) => small(`c${i}`, c)),
        sT.forward_t ? small('fwd', `正 T 备选：${sT.forward_t.note}`) : null,
      ].filter(Boolean) : [
        line('no', sT.reason ?? '当前不满足做 T 条件', 'sp-muted'),
        ...(sT.blockers ?? []).map((b, i) => small(`b${i}`, `· ${b}`)),
      ]
      return h('div', { key: 'strategy', className: 'sp-strategy' }, [
        h('div', { key: 'hd', className: 'sp-strategy-head' }, [
          h('span', { key: 't', className: 'sp-section-title sp-muted', style: { fontWeight: 500 } }, '策略方案'),
          ...(strategy.badges ?? []).map((b, i) => h(Badge, { key: `b${i}`, tone: actionTone(b) }, b)),
          h('span', { key: 'm', className: 'sp-card-sub', style: { marginLeft: 'auto' } }, `${mode === 'intraday' ? '盘中口径' : '收盘口径'} · 规则化研究参考，不自动下单`),
        ]),
        h('div', { key: 'grid', className: 'sp-strategy-grid' }, [
          box('clear', '清仓', 'risk', !!sClear.eligible, sClear.eligible ? '▲ 已触发' : '未触发', clearBody),
          box('reduce', '减仓', 'risk', !!sReduce.eligible, triggered.length ? '▲ 已触发' : (sReduce.eligible ? '可分批减' : '不可减'), reduceBody),
          box('add', '加仓', 'info', !!sAdd.eligible, sAdd.eligible ? '可加仓' : '不可加仓', addBody),
          box('t', '做 T', 'info', !!sT.eligible, sT.eligible ? '可做T' : '不可做T', tBody),
        ]),
      ])
    }

    /** One position analysis card. */
    function AnalysisCard(props) {
      const { item, onAdopt, adopting } = props
      const [open, setOpen] = React.useState(true)
      if (!item || item.ok === false) return h('div', { className: 'sp-notice sp-notice-warn', style: { fontSize: 'var(--fs-body)' } }, `${item?.name ?? ''} ${item?.code ?? ''}：${item?.error ?? '分析失败'}`)
      const v = item.verdict ?? {}
      const tone = verdictColor(item)
      const ind = item.indicators ?? {}
      const q = item.quote ?? {}
      const saved = item.saved ?? {}
      const tg = item.take_profit_targets ?? []
      const stopAdopted = saved.stop_loss !== null && saved.stop_loss !== undefined && Math.abs(num(saved.stop_loss) - num(item.stop_loss)) < 0.005
      const tpAdopted = saved.take_profit !== null && saved.take_profit !== undefined && Math.abs(num(saved.take_profit) - num(tg[0]?.price)) < 0.005
      const busy = adopting === item.code
      const gradeColor = item.grade === 'A' ? C.accent : item.grade === 'B' ? C.text : item.grade === 'C' ? C.warn : C.err
      const scoreRows = [['趋势结构', item.scores?.trend, 30], ['量价动能', item.scores?.momentum, 20], ['相对强度', item.scores?.relative, 15], ['风险收益', item.scores?.risk_reward, 20], ['持仓盈亏', item.scores?.profit, 15]]
      return h(Panel, { key: item.code }, [
        h('div', { key: 'top', className: 'sp-toolbar' }, [
          h('span', { key: 'n', className: 'sp-code', style: { fontFamily: MONO, fontWeight: 600 } }, item.code), h('span', { key: 'nm', className: 'sp-strong' }, item.name),
          h(Badge, { key: 'act', tone: badgeTone(tone) }, v.action_label ?? '—'),
          h('span', { key: 'grade', className: 'sp-card-sub' }, '综合评分 ', h('span', { style: { color: gradeColor, fontFamily: MONO, fontWeight: 600, fontSize: 'var(--fs-card)' } }, String(item.score ?? '—')), h('span', { style: { color: gradeColor, fontFamily: MONO, marginLeft: 3 } }, `(${item.grade}·${item.grade_label ?? ''})`)),
        ]),
        h('div', { key: 'quoteLine', className: 'sp-analysis-quote' }, [
          h('span', { key: 'px', style: { color: 'var(--text-2)' } }, '现价 ', h('span', { key: 'v', className: 'sp-strong sp-mono' }, fixed(item.price)), item.change_pct !== null && item.change_pct !== undefined ? h('span', { key: 'chg', style: { color: toneOf(item.change_pct), marginLeft: 4 } }, signedPct(item.change_pct)) : null),
          h('span', { key: 'cost' }, `成本 ${fixed(item.cost_price, 3)} × ${item.shares} 股`),
          h('span', { key: 'pnl' }, '盈亏 ', h('span', { key: 'v', style: { color: toneOf(item.pnl_pct), fontWeight: 600 } }, `${signedPct(item.pnl_pct)}（${(item.pnl_amt ?? 0) >= 0 ? '+' : ''}${money(item.pnl_amt)} 元）`)),
        ]),
        h('div', { key: 'verdict', className: 'sp-advice-one', style: { marginTop: 10 } }, v.one_liner ?? ''),
        (v.triggers ?? []).length > 0 ? h('div', { key: 'trig', className: 'sp-toolbar', style: { marginTop: 8 } }, (v.triggers ?? []).map((x, i) => h('span', { key: i, className: 'sp-tag' }, x))) : null,
        item.strategy ? h(StrategyPanel, { key: 'strategy', strategy: item.strategy, mode: props.mode }) : null,
        h('div', { key: 'track', className: 'sp-inset', style: { marginTop: 12 } }, h(PriceTrack, { item })),
        h('div', { key: 'grid', className: 'sp-analysis-grid', style: { marginTop: 12 } }, [
          h('div', { key: 'left', className: 'sp-list-col' }, [
            h('div', { key: 'quote', className: 'sp-inset' }, h('div', { className: 'sp-analysis-stats' }, [
              ['今开', fixed(q.open)], ['最高', fixed(q.high)], ['最低', fixed(q.low)], ['昨收', fixed(q.prev_close)],
              ['振幅', q.amplitude !== null && q.amplitude !== undefined ? `${fixed(q.amplitude)}%` : '—'], ['量比', fixed(q.volume_ratio)], ['换手', q.turnover_rate !== null && q.turnover_rate !== undefined ? `${fixed(q.turnover_rate)}%` : '—'], ['成交额', q.amount ? yi(q.amount) : '—'],
            ].map(([k, val]) => h('div', { key: k, className: 'sp-analysis-stat' }, [
              h('span', { key: 'k', className: 'sp-analysis-stat-k' }, k),
              h('span', { key: 'v', className: 'sp-analysis-stat-v' }, String(val)),
            ])))),
            h('div', { key: 'src', className: 'sp-hint sp-mono' }, `行情时间 ${q.quote_time || '—'} · 来源 ${q.source || '—'}${q.is_today === false ? ' · ⚠ 非当日实时（最近交易日收盘口径）' : ''} · 日K ${item.kline_date || '—'}${item.data_ok ? '' : ' · 指标不足'}`),
            h('div', { key: 'tech', className: 'sp-hint sp-mono', style: { lineHeight: 1.7 } }, `MA5 ${fixed(ind.ma5)} · MA10 ${fixed(ind.ma10)} · MA20 ${fixed(ind.ma20)} · MA60 ${fixed(ind.ma60)} · ATR ${fixed(ind.atr)} (${fixed(ind.atr_pct)}%) · 20日高/低 ${fixed(ind.high_20)}/${fixed(ind.low_20)} · 20日涨幅 ${signedPct(ind.ret20)}`),
            item.stage_text ? h('div', { key: 'stage', className: 'sp-advice-note' }, item.stage_text) : null,
            !item.strategy && item.t_ok && item.t_plan ? h('div', { key: 't', className: 'sp-advice-note' }, [h('span', { key: 'l', className: 'sp-blue-strong' }, '做T参考 '), h('span', { key: 'v', className: 'sp-mono' }, `高抛 ${fixed(item.t_plan.sell_price)} / 回补 ${fixed(item.t_plan.buy_price)} · 振幅 ${fixed(item.t_plan.swing_pct)}% · 用底仓约 ${item.t_plan.t_shares} 股`)]) : null,
          ]),
          h('div', { key: 'right', className: 'sp-list-col' }, [
            h('div', { key: 'tiles', className: 'sp-tile-grid-tight' }, [
              h('div', { key: 'stop', className: 'sp-tile' }, [h('div', { key: 'l', className: 'sp-tile-label' }, '建议止损'), h('div', { key: 'v', className: 'sp-tile-value sp-amber' }, fixed(item.stop_loss)), h('div', { key: 's', className: 'sp-tile-sub' }, `距现价 ${fixed(item.stop_distance_pct)}%`)]),
              ...tg.map((x, i) => h('div', { key: `tp${i}`, className: 'sp-tile' }, [h('div', { key: 'l', className: 'sp-tile-label', title: `${x.label} · ${x.reduce_label}` }, `${x.label} · ${x.reduce_label}`), h('div', { key: 'v', className: 'sp-tile-value sp-blue' }, fixed(x.price)), h('div', { key: 's', className: 'sp-tile-sub' }, `+${fixed(x.gain_pct)}% · 较成本 +${fixed(x.gain_from_cost_pct)}%`)])),
            ]),
            h('div', { key: 'adopt', className: 'sp-toolbar', style: { marginTop: 4 } }, [
              h('span', { key: 'cur', className: 'sp-hint' }, `台账当前：止损 ${saved.stop_loss ? fixed(saved.stop_loss) : '未设'} · 止盈 ${saved.take_profit ? fixed(saved.take_profit) : '未设'}`),
              h('span', { key: 'sp', className: 'sp-spacer' }),
              h(Btn, { key: 's', disabled: busy || stopAdopted, onClick: () => onAdopt(item, 'stop'), title: '把建议止损价写入台账（只改价位，不动现金）' }, stopAdopted ? '止损已采纳' : '采纳止损'),
              h(Btn, { key: 't', disabled: busy || tpAdopted, onClick: () => onAdopt(item, 'take'), title: '把第一目标价写入台账止盈价' }, tpAdopted ? '止盈已采纳' : '采纳止盈'),
              h(Btn, { key: 'b', disabled: busy, onClick: () => onAdopt(item, 'both'), title: '把建议止损价与第一目标价写入台账' }, busy ? '写入中…' : '全部采纳到台账'),
            ]),
          ]),
        ]),
        h('div', { key: 'more', className: 'sp-toolbar', style: { marginTop: 10 } }, [
          h('button', { key: 'tg', type: 'button', onClick: () => setOpen((x) => !x), className: 'sp-linkbtn' }, open ? '收起评分与依据 ▲' : '展开五维评分、依据与风险 ▼'),
          item.kline_warning ? h('span', { key: 'w', className: 'sp-hint sp-amber' }, `⚠ ${item.kline_warning}`) : null,
        ]),
        open ? h('div', { key: 'detail', className: 'sp-analysis-detail' }, [
          h('div', { key: 'scores', className: 'sp-list-col' }, [
            ...scoreRows.map(([label, val, max]) => h('div', { key: label, className: 'sp-analysis-score-row' }, [
              h('span', { key: 'l', className: 'sp-hint', style: { width: 62, flexShrink: 0 } }, label),
              h('div', { key: 'b', className: 'sp-grow', style: { display: 'flex' } }, h(Bar, { value: ((num(val) ?? 0) / max) * 100, color: (num(val) ?? 0) / max >= 0.6 ? C.accent : C.warn })),
              h('span', { key: 'v', className: 'sp-hint sp-mono', style: { width: 46, textAlign: 'right' } }, `${val ?? 0}/${max}`),
            ])),
            h('div', { key: 'avg', className: 'sp-hint', style: { lineHeight: 1.7, marginTop: 2 } }, `评分口径：趋势（均线位置/排列）30 · 量价动能（${'盘中看涨跌幅/量比/换手/日内位置；收盘看 5/20 日涨幅/20 日量比'}）20 · 相对强度（${'盘中相对上证；收盘 20 日涨幅'}）15 · 风险收益（计划加权盈亏比，按 30/40/30 减仓加权三档目标）20 · 持仓盈亏与纪律 15`),
          ]),
          h('div', { key: 'why', className: 'sp-list-col' }, [
            h('div', { key: 'r', className: 'sp-list-col' }, [
              h('div', { key: 't', className: 'sp-blue-strong' }, '依据'),
              ...(item.reasons ?? []).map((x, i) => h('div', { key: i, className: 'sp-evidence-item' }, x)),
            ]),
            h('div', { key: 'k', className: 'sp-list-col' }, [
              h('div', { key: 't', className: 'sp-amber-strong' }, '风险提示'),
              ...(item.risks ?? []).map((x, i) => h('div', { key: i, className: 'sp-risk-item' }, x)),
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
      const stale = data?.quote_stale === true
      const quoteTime = data?.items?.find((x) => x?.quote?.quote_time)?.quote?.quote_time || '—'
      const modeLabel = data?.mode_label ?? (mode === 'auto' ? '自动' : mode === 'intraday' ? '盘中实时' : '收盘综合')
      const modeNote = data?.mode === 'intraday' ? '盘中口径：看当日涨跌/量比/换手/日内位置/相对上证，给当日可执行动作' : '收盘口径：看均线结构/趋势阶段/量价/20 日强度，给持仓管理与次日预案'
      const busyAnalyzing = status === 'loading' || status === 'refreshing'
      return h('div', { className: 'sp-stack' }, [
        h(PageHeader, { key: 'ph', title: '持仓分析', sub: `仅分析真实持仓 · 持仓 ${positions.length} 只`, children: [
          stale ? h(Badge, { key: 'stale', tone: 'warn' }, '非当日实时 · 收盘口径') : null,
          h('select', { key: 'mode', className: 'sp-select', value: mode, onChange: (e) => setMode(e.target.value), 'aria-label': '分析口径', title: '选择分析口径' }, [
            h('option', { key: 'auto', value: 'auto' }, '自动（按交易时段）'),
            h('option', { key: 'intraday', value: 'intraday' }, '盘中实时'),
            h('option', { key: 'close', value: 'close' }, '收盘综合'),
          ]),
          h('label', { key: 'auto', className: 'sp-hint', title: '盘中每 30 秒自动刷新行情与分析', style: { display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer', whiteSpace: 'nowrap' } }, [
            h('input', { key: 'c', type: 'checkbox', className: 'sp-check', checked: auto, onChange: (e) => setAuto(e.target.checked) }), '自动刷新 30s',
          ]),
          h(Btn, { key: 'rf', variant: 'primary', disabled: busyAnalyzing || positions.length === 0, onClick: () => load(mode), title: '重新拉取实时行情并分析' }, busyAnalyzing ? '分析中…' : '↻ 重新分析'),
        ] }),
        h('div', { key: 'meta', className: 'sp-hint' }, `${modeNote}${data ? ` · ${modeLabel} · ${phase.label ?? '—'} ${phase.time ?? ''}` : ''} · 行情时间 ${quoteTime} · 生成于 ${String(data?.generated_at ?? '').replace('T', ' ').slice(0, 19)}`),
        notice ? h('div', { key: 'notice', className: `sp-notice sp-notice-${notice.tone === 'error' ? 'error' : 'info'}`, role: 'status', style: { display: 'flex', alignItems: 'center', gap: 8 } }, [
          h('span', { key: 't', className: 'sp-notice-body', style: { color: 'var(--text)' } }, notice.text),
          h('button', { key: 'x', type: 'button', onClick: () => setNotice(null), 'aria-label': '关闭提示', className: 'sp-dialog-x', style: { marginLeft: 'auto' } }, '×'),
        ]) : null,
        positions.length === 0 ? h(Notice, { key: 'empty', title: '暂无真实持仓可分析', body: '请先到「持仓」页添加真实持仓（或从追踪池加入），这里只分析你真实持有的股票，不分析追踪池与候选股。' }) : null,
        error && !data ? h(Notice, { key: 'err', error: true, title: '持仓分析失败', body: error, onRetry: () => load(mode) }) : null,
        !data && !error && positions.length > 0 ? h(Panel, { key: 'sk' }, [h('div', { key: 't', className: 'sp-hint', style: { marginBottom: 8 } }, '正在拉取实时行情与日K指标，生成持仓分析…'), h(Skeleton, { key: 's', rows: 6 })]) : null,
        data ? h('div', { key: 'cards', className: 'sp-kpis' }, [
          h(Card, { key: 'mv', label: '持仓市值', value: `${money(ov.market_value)} 元`, sub: `成本 ${money(ov.cost_value)} 元 · 现金 ${money(ov.cash)} 元` }),
          h(Card, { key: 'pnl', label: '浮动盈亏', value: `${(ov.pnl ?? 0) >= 0 ? '▲ +' : '▼ '}${money(ov.pnl)} 元`, color: toneOf(ov.pnl), sub: `持仓收益率 ${signedPct(ov.pnl_pct)} · 总资产 ${money(ov.total_assets)} 元` }),
          h(Card, { key: 'pos', label: '仓位占比', value: `${fixed(ov.position_pct)}%`, sub: `仓位 ${ov.position_pct ?? 0}% · 盈 ${ov.winners ?? 0} / 亏 ${ov.losers ?? 0}` }),
          h(Card, { key: 'score', label: '平均综合评分', value: ov.avg_score !== null && ov.avg_score !== undefined ? fixed(ov.avg_score, 1) : '—', sub: `最高 ${ov.best ? `${ov.best.name} ${signedPct(ov.best.pnl_pct)}` : '—'} · 最低 ${ov.worst ? `${ov.worst.name} ${signedPct(ov.worst.pnl_pct)}` : '—'}` }),
        ]) : null,
        data && (data.alerts ?? []).length > 0 ? h(Panel, { key: 'alerts' }, [
          h(PanelHead, { key: 'hd', title: `组合风险提示（${data.alerts.length} 条）` }),
          h('div', { key: 'l', className: 'sp-list-col' }, data.alerts.map((a, i) => h(RiskNotice, { key: i, tone: a.level === 'danger' ? 'error' : a.level === 'warn' ? 'warn' : 'muted', title: a.text }))),
        ]) : null,
        data && (data.action_list ?? []).length > 0 ? h(Panel, { key: 'plan' }, [
          h(PanelHead, { key: 'hd', title: '今日操作清单（按优先级）', tag: h('span', { key: 'c', className: 'sp-toolbar', style: { gap: 6 } }, Object.entries(data.action_counts ?? {}).map(([lbl, n]) => {
            const hit = data.action_list.find((x) => x.action_label === lbl)
            return h(Badge, { key: lbl, tone: hit ? badgeTone(verdictColor(hit)) : 'neutral' }, `${lbl} ${n}`)
          })) }),
          h('div', { key: 'tbl', className: 'sp-table-wrap' }, h('table', { className: 'sp-table' }, [
            h('colgroup', { key: 'cg' }, ['6%', '13%', '17%', '9%', '8%', '9%', '9%', '29%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
            h('thead', { key: 'h' }, h('tr', {}, ['优先级', '股票', '操作意见', '综合评分', '现价', '盈亏', '建议止损', '一句话结论'].map((c, i) => h('th', { key: c, className: i >= 3 && i <= 6 ? 'num' : undefined }, c)))),
            h('tbody', { key: 'b' }, data.action_list.map((x, i) => h('tr', { key: x.code }, [
              h('td', { key: 'i', className: 'sp-muted sp-mono' }, String(i + 1)),
              h('td', { key: 'n' }, [h('span', { key: 'c', className: 'sp-code', style: { marginRight: 6 } }, x.code), h('span', { key: 'nm', className: 'sp-strong' }, x.name)]),
              h('td', { key: 'a' }, h('div', { key: 'w', className: 'sp-toolbar', style: { gap: 4 } }, [
                h(Badge, { key: 'main', tone: actionTone(x.action_label) }, x.action_label),
                ...(x.badges ?? []).filter((b) => !b.startsWith('不可')).map((b, j) => h(Badge, { key: `s${j}`, tone: actionTone(b) }, b)),
              ])),
              h('td', { key: 's', className: 'num sp-mono' }, `${x.score ?? '—'} (${x.grade ?? '—'})`),
              h('td', { key: 'p', className: 'num sp-mono' }, fixed(x.price)),
              h('td', { key: 'pn', className: 'num sp-mono', style: { color: toneOf(x.pnl_pct) } }, signedPct(x.pnl_pct)),
              h('td', { key: 'sl', className: 'num sp-mono sp-amber' }, fixed(x.stop_loss)),
              h('td', { key: 'ol', className: 'sp-hint', style: { whiteSpace: 'normal', lineHeight: 1.55 } }, x.one_liner),
            ]))),
          ])),
        ]) : null,
        data && (data.items ?? []).length > 0 ? h('div', { key: 'items', className: 'sp-stack' }, [
          h('div', { key: 'h', className: 'sp-toolbar' }, [
            h('span', { key: 't', className: 'sp-section-title' }, `逐股分析（${data.items.length} 只）`),
            h('span', { key: 'h', className: 'sp-hint' }, '每只持仓给出操作意见、触发条件、建议止损/三档止盈、五维评分与依据；可把建议价位采纳到真实持仓台账'),
          ]),
          ...data.items.map((item) => h(AnalysisCard, { key: item.code, item, onAdopt: adopt, adopting, mode: data.mode })),
        ]) : null,
        data ? h('div', { key: 'disc', className: 'sp-hint' }, `⚠ ${data.disclaimer ?? ''} 盘中模式基于实时行情快照（行情时间 ${quoteTime}），收盘模式基于最近交易日收盘数据；盘中自动刷新间隔 30 秒，页面不可见时暂停。`) : null,
      ])
    }

    /** Minimal SVG line chart for equity curves; rising red, falling green (market colour only). */
    function EquityChart(props) {
      const { points, height = 160 } = props
      const pts = (points ?? []).filter((p) => num(p.equity) !== null)
      if (pts.length === 0) return null
      const W = 600, H = height, padL = 48, padR = 10, padT = 8, padB = 18
      const vals = pts.map((p) => p.equity)
      let min = Math.min(...vals)
      let max = Math.max(...vals)
      if (max - min < 1e-9) { max += 1; min -= 1 }
      const pad = (max - min) * 0.08
      min -= pad
      max += pad
      const x = (i) => padL + (pts.length === 1 ? (W - padL - padR) / 2 : (i / (pts.length - 1)) * (W - padL - padR))
      const y = (v) => padT + (1 - (v - min) / (max - min)) * (H - padT - padB)
      const line = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)} ${y(p.equity).toFixed(1)}`).join(' ')
      const area = `${line} L${x(pts.length - 1).toFixed(1)} ${H - padB} L${x(0).toFixed(1)} ${H - padB} Z`
      const gridVals = [max, (max + min) / 2, min]
      const last = pts[pts.length - 1]
      const color = last.equity >= pts[0].equity ? C.up : C.down
      return h('svg', { viewBox: `0 0 ${W} ${H}`, width: '100%', height: H, preserveAspectRatio: 'none', className: 'sp-eq-chart', role: 'img', 'aria-label': '权益曲线' }, [
        h('defs', { key: 'defs' }, h('linearGradient', { id: 'sp-eq-fill', x1: '0', y1: '0', x2: '0', y2: '1' }, [
          h('stop', { key: 's1', offset: '0%', style: { stopColor: color, stopOpacity: '0.26' } }),
          h('stop', { key: 's2', offset: '100%', style: { stopColor: color, stopOpacity: '0' } }),
        ])),
        ...gridVals.map((v, i) => h('g', { key: `g${i}` }, [
          h('line', { key: 'l', x1: padL, x2: W - padR, y1: y(v), y2: y(v), className: 'sp-eq-grid' }),
          h('text', { key: 't', x: padL - 6, y: y(v) + 3, textAnchor: 'end', className: 'sp-eq-tick' }, fixed(v)),
        ])),
        h('path', { key: 'area', d: area, fill: 'url(#sp-eq-fill)' }),
        h('path', { key: 'line', d: line, fill: 'none', style: { stroke: color }, strokeWidth: 1.8, strokeLinejoin: 'round', strokeLinecap: 'round' }),
        h('text', { key: 'x0', x: padL, y: H - 4, className: 'sp-eq-tick' }, String(pts[0].date ?? '').slice(0, 10)),
        h('text', { key: 'x1', x: W - padR, y: H - 4, textAnchor: 'end', className: 'sp-eq-tick' }, String(last.date ?? '').slice(0, 10)),
      ])
    }
    /* --------------------------------------------------------------- reports */
    /** Tiny markdown renderer for the generated reports: headings, tables, lists, quotes. Parsing unchanged; typography is class-based. */
    function renderMarkdown(text) {
      const lines = String(text ?? '').replace(/\r\n/g, '\n').split('\n')
      const out = []
      let i = 0
      let key = 0
      const inline = (s) => s.replace(/\*\*(.+?)\*\*/g, '§B§$1§/B§').split('§B§')
      const rich = (s) => inline(s).map((part, j) => part.startsWith('B§') || part.includes('§/B§')
        ? part.split('§/B§').map((p, k) => h('strong', { key: `${j}-${k}`, className: 'sp-md-strong' }, p))
        : h(React.Fragment, { key: j }, part))
      while (i < lines.length) {
        const line = lines[i]
        if (/^\s*\|/.test(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
          const parseRow = (l) => l.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim())
          const head = parseRow(line)
          const rows = []
          i += 2
          while (i < lines.length && /^\s*\|/.test(lines[i])) { rows.push(parseRow(lines[i])); i += 1 }
          out.push(h('div', { key: `t${key++}`, className: 'sp-md-table' }, h('table', {}, [
            h('thead', { key: 'h' }, h('tr', {}, head.map((c, j) => h('th', { key: j }, rich(c))))),
            h('tbody', { key: 'b' }, rows.map((r, ri) => h('tr', { key: ri }, r.map((c, j) => h('td', { key: j }, rich(c)))))),
          ])))
          continue
        }
        const heading = line.match(/^(#{1,4})\s+(.*)$/)
        if (heading) {
          const lvl = heading[1].length
          out.push(h(lvl <= 1 ? 'h1' : lvl === 2 ? 'h2' : 'h3', { key: `h${key++}` }, rich(heading[2])))
          i += 1
          continue
        }
        const li = line.match(/^\s*[-*]\s+(.*)$/)
        if (li) {
          out.push(h('div', { key: `l${key++}`, className: 'sp-md-li' }, [h('span', { key: 'd', className: 'sp-md-bullet' }, '•'), h('span', { key: 't' }, rich(li[1]))]))
          i += 1
          continue
        }
        if (/^\s*>\s?/.test(line)) {
          out.push(h('div', { key: `q${key++}`, className: 'sp-md-quote' }, rich(line.replace(/^\s*>\s?/, ''))))
          i += 1
          continue
        }
        if (/^\s*---+\s*$/.test(line)) { out.push(h('hr', { key: `r${key++}`, className: 'sp-md-hr' })); i += 1; continue }
        if (line.trim() === '') { i += 1; continue }
        out.push(h('p', { key: `p${key++}` }, rich(line)))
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
      const optionLabel = (name) => name.startsWith('backtest_latest') ? `最新报告 ${name.split('.').pop().toUpperCase()}` : name.replace(/^daily_/, '').replace(/^alerts_/, 'alerts ').replace(/\.(md|json|csv)$/, '')
      const select = reports.length === 0 ? null : h('select', { key: 'sel', className: 'sp-select sp-report-select', value: reportName ?? '', onChange: (e) => { if (e.target.value) onSelectReport(e.target.value) }, 'aria-label': '选择报告' }, [
        h('option', { key: '__none', value: '' }, '选择报告'),
        ...groups.filter(([, , list]) => list.length > 0).map(([g, label, list]) => h('optgroup', { key: g, label }, list.map((name) => h('option', { key: name, value: name }, optionLabel(name))))),
      ])
      return h('div', { className: 'sp-stack' }, [
        h(PageHeader, { key: 'head', title: '复盘报告', sub: `共 ${reports.length} 份 · 来自 data/exports/reports` }, select),
        reports.length === 0 ? h('div', { key: 'empty', className: 'sp-card' }, h('div', { className: 'sp-hint' }, '还没有导出报告；运行「开始选股」或「盘后追踪」后会生成 daily_plan / daily_track 报告。')) : null,
        h(Panel, { key: 'doc' }, [
          reportStatus === 'loading' ? h('div', { key: 'l', className: 'sp-hint' }, '正在读取报告…') : null,
          reportStatus === 'error' ? h(Notice, { key: 'e', error: true, title: '读取报告失败', body: reportData?.error ?? '未知错误' }) : null,
          reportStatus === 'ready' && reportData?.content ? h('div', { key: 'md', className: 'sp-md' }, renderMarkdown(reportData.content)) : null,
          !reportName ? h('div', { key: 'none', className: 'sp-hint' }, '请选择上方任意一份报告查看。') : null,
        ]),
      ])
    }
    /* -------------------------------------------------------------- backtest */
    function BacktestView(props) {
      const bt = props.dash?.backtest ?? null
      if (!bt) return h('div', { className: 'sp-stack' }, [
        h(PageHeader, { key: 'head', title: '历史回测 · 策略对照' }),
        h(Notice, { key: 'n', title: '暂无回测结果', body: '尚未找到 data/exports/backtest/backtest_latest.json；可先用原项目命令行运行 backtest.py 生成。' }),
      ])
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
      const m = cur?.metrics ?? {}
      const foldCol = keys.length > 0 ? `${(68 / keys.length).toFixed(2)}%` : '0%'
      const ho = bt.holdout ?? null
      const holdStrat = ho?.strategies ?? {}
      const thinAll = keys.filter((k) => Number(bt.strategies?.[k]?.metrics?.trades_closed ?? 0) < 30)
      const posHold = Object.keys(holdStrat).filter((k) => Number(holdStrat[k]?.metrics?.total_return_pct ?? 0) > 0)
      const suffHold = Object.keys(holdStrat).filter((k) => holdStrat[k]?.sufficient)
      const honest = [
        uni.evaluable_days != null
          ? `样本 ${uni.stocks ?? '—'} 只（含退市 ${uni.delisted_stocks ?? 0} 只）× ${uni.evaluable_days} 个可评估交易日（已剔除 ${uni.warmup_days ?? 0} 天预热，原始 ${uni.trading_days ?? '—'} 天）。`
          : `${uni.stocks ?? '—'} 只股票 × ${uni.trading_days ?? '—'} 个交易日。`,
        thinAll.length ? `平仓不足 30 笔、指标不可解读：${thinAll.join(' / ')}。` : '各策略平仓笔数均 ≥ 30 笔。',
        ho
          ? `留出集 ${ho.holdout?.start ?? '—'} ~ ${ho.holdout?.end ?? '—'}（${ho.holdout?.days ?? '—'} 天，未参与调参）：${posHold.length ? `正收益 ${posHold.join(' / ')}` : '无策略取得正收益'}；平仓 ≥ 30 笔的策略：${suffHold.join(' / ') || '无'}。`
          : '未生成留出集结果。',
        '历史回测仅作研发对照，不构成实盘收益承诺；留出集反复查看后也会失效。',
      ].join(' ')
      const select = keys.length === 0 ? null : h('select', { key: 'pick', className: 'sp-select', value: effective ?? '', onChange: (e) => setPicked(e.target.value), 'aria-label': '选择策略' }, keys.map((k) => h('option', { key: k, value: k }, bt.strategies[k].label ?? k)))
      const kpiCards = [
        h(Card, { key: 'tr', label: '总收益', value: signedPct(m.total_return_pct), color: toneOf(m.total_return_pct), sub: cur?.label ?? '' }),
        h(Card, { key: 'an', label: '年化', value: signedPct(m.annualized_return_pct), color: toneOf(m.annualized_return_pct) }),
        h(Card, { key: 'sh', label: '胜率', value: `${fixed(m.win_rate_pct, 2)}%`, sub: `平仓笔数 ${String(m.trades_closed ?? '—')}` }),
        h(Card, { key: 'p', label: '盈亏比', value: fixed(m.payoff_ratio, 2), sub: `盈利因子 ${fixed(m.profit_factor, 2)}` }),
        h(Card, { key: 'dd', label: '最大回撤', value: pct(m.max_drawdown_pct, 2, false), color: C.warn }),
        h(Card, { key: 'eq', label: '期末权益', value: money(m.final_equity), sub: `交易费用 ${money(m.total_fees)}` }),
      ]
      return h('div', { className: 'sp-stack' }, [
        h(PageHeader, { key: 'head', title: '历史回测 · 策略对照' }, select),
        h('div', { key: 'layout', className: 'sp-backtest-layout' }, [
          h(Panel, { key: 'params' }, [
            h(PanelHead, { key: 'ph', title: '回测参数' }),
            h('dl', { key: 'kv', className: 'sp-kv' }, [
              ['样本', `${uni.stocks ?? '—'} 只${uni.delisted_stocks != null ? `（其中已退市 ${uni.delisted_stocks} 只）` : ''}`],
              ['可评估交易日', `${uni.evaluable_days ?? '—'} 天${uni.warmup_days ? `（另有 ${uni.warmup_days} 天预热）` : ''}`],
              ['区间', `${uni.start ?? '—'} ~ ${uni.end ?? '—'}`],
              ['最长持有', `${bt.max_hold_days ?? '—'} 日`],
              ['生成于', String(bt.created_at ?? '').replace('T', ' ').slice(0, 16)],
            ].flatMap(([k, v]) => [h('dt', { key: `k${k}` }, k), h('dd', { key: `v${k}`, className: 'sp-mono' }, v)])),
            h('div', { key: 'warn', style: { marginTop: 12 } }, h(RiskNotice, { tone: 'warn', title: '诚实结论', body: honest })),
          ]),
          h('div', { key: 'right', className: 'sp-backtest-right' }, [
            h('div', { key: 'kpis', className: 'sp-kpis' }, kpiCards),
            h(Panel, { key: 'tbl' }, [
              h(PanelHead, { key: 'ph', title: '策略指标总览（点击一行切换下方曲线）' }),
              h('div', { key: 'wrap', className: 'sp-table-wrap' }, h('table', { className: 'sp-table sp-table-dense' }, [
                h('colgroup', { key: 'c' }, ['12%', '7.5%', '7%', '8%', '8%', '7%', '7.5%', '8%', '8%', '8%', '8%', '11%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
                h('thead', { key: 'h' }, h('tr', {}, ['策略', '平仓笔数', '胜率', '平均盈利', '平均亏损', '盈亏比', '盈利因子', '总收益', '年化', '最大回撤', '交易费用', '期末权益'].map((c, i) => h('th', { key: c, className: i === 0 ? undefined : 'num' }, c)))),
                h('tbody', { key: 'b' }, keys.map((k) => {
                  const mm = bt.strategies[k].metrics ?? {}
                  const active = k === effective
                  const label = bt.strategies[k].label ?? k
                  return h('tr', { key: k, onClick: () => setPicked(k), ...rowProps(() => setPicked(k)), className: `sp-row-click${active ? ' sp-selected' : ''}` }, [
                    h('td', { key: 'l', className: 'strong wrap', title: label }, label),
                    h('td', { key: 'n', className: 'num' }, String(mm.trades_closed ?? '—')),
                    h('td', { key: 'w', className: 'num' }, `${fixed(mm.win_rate_pct, 2)}%`),
                    h('td', { key: 'aw', className: 'num sp-up' }, money(mm.avg_win)),
                    h('td', { key: 'al', className: 'num sp-down' }, money(mm.avg_loss)),
                    h('td', { key: 'p', className: 'num' }, fixed(mm.payoff_ratio, 2)),
                    h('td', { key: 'pf', className: 'num' }, fixed(mm.profit_factor, 2)),
                    h('td', { key: 'tr', className: 'num', style: { color: toneOf(mm.total_return_pct) } }, signedPct(mm.total_return_pct)),
                    h('td', { key: 'an', className: 'num', style: { color: toneOf(mm.annualized_return_pct) } }, signedPct(mm.annualized_return_pct)),
                    h('td', { key: 'dd', className: 'num sp-amber' }, pct(mm.max_drawdown_pct, 2, false)),
                    h('td', { key: 'fee', className: 'num muted' }, money(mm.total_fees)),
                    h('td', { key: 'eq', className: 'num' }, money(mm.final_equity)),
                  ])
                })),
              ])),
            ]),
            h('div', { key: 'row', className: 'sp-grid-2' }, [
              h(Panel, { key: 'curve' }, [
                h(PanelHead, { key: 'ph', title: `${cur?.label ?? ''} · 权益曲线` }),
                h(EquityChart, { key: 'c', points: curve, height: 190 }),
              ]),
              h(Panel, { key: 'folds' }, [
                h(PanelHead, { key: 'ph', title: `时间顺序滚动验证（${(bt.folds ?? []).length} 折，不足 30 笔标 ⚠）` }),
                h('div', { key: 'wrap', className: 'sp-table-wrap' }, h('table', { className: 'sp-table sp-table-dense' }, [
                  h('colgroup', { key: 'c' }, [h('col', { key: 'f', style: { width: '8%' } }), h('col', { key: 'r', style: { width: '24%' } }), ...keys.map((k) => h('col', { key: k, style: { width: foldCol } }))]),
                  h('thead', { key: 'h' }, h('tr', {}, ['折', '区间', ...keys.map((k) => `策略${k}`)].map((c, i) => h('th', { key: c, className: i >= 2 ? 'num' : undefined }, c)))),
                  h('tbody', { key: 'b' }, (bt.folds ?? []).map((f) => h('tr', { key: f.fold }, [
                    h('td', { key: 'f', className: 'num muted' }, String(f.fold)),
                    h('td', { key: 'r', className: 'muted wrap' }, `${f.start} ~ ${f.end}`),
                    ...keys.map((k) => { const st = f.strategies?.[k] ?? {}; const fm = st.metrics ?? {}; const thin = st.sufficient === false; return h('td', { key: k, className: 'num', style: { color: toneOf(fm.total_return_pct) }, title: thin ? `样本不足：平仓 ${fm.trades_closed ?? 0} 笔（< 30）` : `平仓 ${fm.trades_closed ?? '—'} 笔` }, [signedPct(fm.total_return_pct), thin ? h('span', { key: 'w', className: 'sp-amber' }, ' ⚠') : null]) }),
                  ]))),
                ])),
                h('div', { key: 'note', className: 'sp-hint', style: { marginTop: 8 } }, '各折只使用可评估交易日（已剔除预热），不做参数拟合，是同一套规则在不同时段的稳定性检验；带 ⚠ 的格子平仓不足 30 笔，只说明产生了几笔交易，不能当成策略失效/有效的证据。已知偏差：免费接口无法还原历史 ST/停牌状态与当时全市场成分；股票池按当前流通市值取样，存在选样偏差与样本期偏差（退市股已按交易所名单并入）。成交假设：T 日收盘出信号、T+1 开盘买入（涨停/高开超追高上限不买），含佣金、印花税、过户费与滑点。'),
              ]),
            ]),
            ho ? h('div', { key: 'hold', style: { marginTop: 12 } }, [
              h(Panel, { key: 'p' }, [
                h(PanelHead, { key: 'ph', title: `留出集单次验证（开发集前 ${Math.round(Number(ho.split ?? 0.75) * 100)}% · 留出集 ${ho.holdout?.start ?? '—'} ~ ${ho.holdout?.end ?? '—'}，${ho.holdout?.days ?? '—'} 天）` }),
                h('div', { key: 'wrap', className: 'sp-table-wrap' }, h('table', { className: 'sp-table sp-table-dense' }, [
                  h('thead', { key: 'h' }, h('tr', {}, ['策略', '平仓笔数', '胜率', '盈亏比', '盈利因子', '总收益', '年化', '最大回撤', '样本'].map((c, i) => h('th', { key: c, className: i === 0 ? undefined : 'num' }, c)))),
                  h('tbody', { key: 'b' }, Object.keys(holdStrat).map((k) => {
                    const st = holdStrat[k] ?? {}; const mm = st.metrics ?? {}
                    return h('tr', { key: k }, [
                      h('td', { key: 'l', className: 'strong wrap' }, st.label ?? k),
                      h('td', { key: 'n', className: 'num' }, String(mm.trades_closed ?? '—')),
                      h('td', { key: 'w', className: 'num' }, `${fixed(mm.win_rate_pct, 2)}%`),
                      h('td', { key: 'p', className: 'num' }, fixed(mm.payoff_ratio, 2)),
                      h('td', { key: 'pf', className: 'num' }, fixed(mm.profit_factor, 2)),
                      h('td', { key: 'tr', className: 'num', style: { color: toneOf(mm.total_return_pct) } }, signedPct(mm.total_return_pct)),
                      h('td', { key: 'an', className: 'num', style: { color: toneOf(mm.annualized_return_pct) } }, signedPct(mm.annualized_return_pct)),
                      h('td', { key: 'dd', className: 'num sp-amber' }, pct(mm.max_drawdown_pct, 2, false)),
                      h('td', { key: 's', className: 'num' }, st.sufficient ? '充足' : '不足 ⚠'),
                    ])
                  })),
                ])),
                h('div', { key: 'note', className: 'sp-hint', style: { marginTop: 8 } }, `开发集 ${ho.dev?.start ?? '—'} ~ ${ho.dev?.end ?? '—'}（${ho.dev?.days ?? '—'} 天）用于调参，留出集只跑一次。留出集是本次报告中唯一不含调参污染的绩效数字，应优先于全区间结果；样本不足时只能证伪“收益来源稳定”，不能证明策略有效。`),
              ]),
            ]) : null,
            h('div', { key: 'row2', className: 'sp-grid-2' }, [
              h(Panel, { key: 'fwd' }, [
                h(PanelHead, { key: 'ph', title: '信号前向收益' }),
                h('div', { key: 'wrap', className: 'sp-table-wrap' }, h('table', { className: 'sp-table sp-table-dense' }, [
                  h('colgroup', { key: 'c' }, ['10%', '11%', '14%', '13%', '11%', '10%', '31%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
                  h('thead', { key: 'h' }, h('tr', {}, ['周期', '样本数', '平均收益', '中位数', '胜率', 't 值', '相对基准超额'].map((c, i) => h('th', { key: c, className: i === 0 ? undefined : 'num' }, c)))),
                  h('tbody', { key: 'b' }, ['5d', '10d', '20d'].map((hkey) => {
                    const f = forward[hkey] ?? {}
                    return h('tr', { key: hkey }, [
                      h('td', { key: 'k', className: 'sp-mono muted' }, hkey),
                      h('td', { key: 'n', className: 'num' }, String(f.n ?? '—')),
                      h('td', { key: 'm', className: 'num', style: { color: toneOf(f.mean_pct) } }, signedPct(f.mean_pct)),
                      h('td', { key: 'md', className: 'num muted' }, pct(f.median_pct)),
                      h('td', { key: 'w', className: 'num' }, f.win_rate_pct === undefined || f.win_rate_pct === null ? '—' : `${fixed(f.win_rate_pct, 1)}%`),
                      h('td', { key: 't', className: 'num muted' }, fixed(f.t_stat, 2)),
                      h('td', { key: 'e', className: 'num', style: { color: toneOf(f.mean_excess_vs_benchmark_pct) } }, signedPct(f.mean_excess_vs_benchmark_pct)),
                    ])
                  })),
                ])),
              ]),
              h(Panel, { key: 'bucket' }, [
                h(PanelHead, { key: 'ph', title: '评分分组前向收益（5 日 / 10 日 / 20 日平均）' }),
                h('div', { key: 'wrap', className: 'sp-table-wrap' }, h('table', { className: 'sp-table sp-table-dense' }, [
                  h('colgroup', { key: 'c' }, ['24%', '16%', '20%', '20%', '20%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
                  h('thead', { key: 'h' }, h('tr', {}, ['评分分组', '样本数', '5 日', '10 日', '20 日'].map((c, i) => h('th', { key: c, className: i === 0 ? undefined : 'num' }, c)))),
                  h('tbody', { key: 'b' }, bucketKeys.map((bk) => {
                    const b = buckets[bk] ?? {}
                    return h('tr', { key: bk }, [
                      h('td', { key: 'k', className: 'sp-mono muted' }, bk),
                      h('td', { key: 'n', className: 'num' }, String(b.n ?? '—')),
                      ...['5d', '10d', '20d'].map((hkey) => { const x = b[hkey] ?? {}; return h('td', { key: hkey, className: `num${x.n ? '' : ' muted'}`, style: x.n ? { color: toneOf(x.mean_pct) } : undefined }, x.n ? signedPct(x.mean_pct) : '—') }),
                    ])
                  })),
                ])),
              ]),
            ]),
          ]),
        ]),
      ])
    }
    /* ---------------------------------------------------------------- regime */
    function RegimeView(props) {
      const { t, regime } = props
      const [picked, setPicked] = React.useState(null)
      const data = regime?.data
      const market = data?.market ?? {}
      const inds = Array.isArray(data?.industries) ? data.industries : []
      const breadth = market.breadth ?? {}
      const mainline = data?.mainline_industries ?? []
      if (regime?.status === 'error') return h('div', { className: 'sp-stack' }, [
        h(PageHeader, { key: 'head', title: '行业强度' }),
        h(Notice, { key: 'e', error: true, title: '实时市场环境获取失败', body: regime.error ?? '未知错误', onRetry: regime.reload }),
      ])
      if (!data) return h('div', { className: 'sp-stack' }, [
        h(PageHeader, { key: 'head', title: '行业强度' }),
        h(Notice, { key: 'n', title: regime?.status === 'refreshing' ? '正在刷新市场环境…' : '正在计算实时市场环境（联网取行情，约 10–40 秒）…', body: '' }),
      ])
      const keyOf = (r) => String(r.code ?? r.name ?? '')
      const pickedKey = picked ?? (inds[0] ? keyOf(inds[0]) : null)
      const sel = inds.find((r) => keyOf(r) === pickedKey) ?? null
      const chartRows = inds.slice().sort((a, b) => (num(a.strength_rank) ?? 9999) - (num(b.strength_rank) ?? 9999))
      const rankTable = h('div', { key: 'tbl', className: 'sp-table-wrap' }, h('table', { className: 'sp-table' }, [
        h('colgroup', { key: 'c' }, ['8%', '25%', '14%', '22%', '15%', '16%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
        h('thead', { key: 'h' }, h('tr', {}, ['排名', '行业', '强度分', '', '当日', '主线'].map((c, i) => h('th', { key: `${c}${i}`, className: i === 2 || i === 4 ? 'num' : undefined }, c)))),
        h('tbody', { key: 'b' }, inds.map((r) => {
          const rk = keyOf(r)
          const active = rk === pickedKey
          const reasonText = (r.reasons ?? []).join('；')
          return h('tr', { key: rk, onClick: () => setPicked(rk), ...rowProps(() => setPicked(rk)), className: `sp-row-click${active ? ' sp-selected' : ''}` }, [
            h('td', { key: 'r', className: 'num muted' }, String(r.strength_rank ?? '—')),
            h('td', { key: 'n', className: 'strong' }, r.name),
            h('td', { key: 's', className: 'num' }, fixed(r.strength_score, 1)),
            h('td', { key: 'b' }, h(Bar, { key: 'bar', value: r.strength_score })),
            h('td', { key: 't', className: 'num', style: { color: toneOf(r.zdf) } }, signedPct(r.zdf)),
            h('td', { key: 'm', title: reasonText }, r.is_mainline ? h(Badge, { key: 'bg', tone: 'info' }, '主线') : h('span', { key: 'dash', className: 'muted' }, '—')),
          ])
        })),
      ]))
      const detail = sel ? h('div', { key: 'detail', className: 'sp-inset', style: { marginTop: 12 } }, [
        h('div', { key: 'hd', className: 'sp-toolbar' }, [
          h('span', { key: 'n', className: 'sp-strong' }, sel.name),
          h('span', { key: 'm', title: (sel.reasons ?? []).join('；') }, sel.is_mainline ? h(Badge, { tone: 'info' }, '主线') : h('span', { className: 'muted' }, '—')),
        ]),
        h('div', { key: 'grid', className: 'sp-regime-detail-grid' }, [
          ['5日', signedPct(sel.zdf_d5), toneOf(sel.zdf_d5)],
          ['20日相对', signedPct(sel.rs_20d), toneOf(sel.rs_20d)],
          ['上涨占比', `${fixed((num(sel.up_ratio) ?? 0) * 100, 0)}%`, null],
          ['主力净流入(万)', wan(sel.main_net_inflow), toneOf(sel.main_net_inflow)],
          ['5日主力(万)', wan(sel.main_net_inflow_5d), toneOf(sel.main_net_inflow_5d)],
          ['领涨股', sel.leader_name ? `${sel.leader_name} ${signedPct(sel.leader_change_pct)}` : '—', null],
        ].map(([k, v, color]) => h('div', { key: k, className: 'sp-regime-detail-item' }, [
          h('span', { key: 'k', className: 'sp-regime-detail-k' }, k),
          h('span', { key: 'v', className: 'sp-regime-detail-v', style: color ? { color } : undefined, title: v }, v),
        ]))),
      ]) : null
      const strengthChart = h('div', { key: 'bars', className: 'sp-strength-chart' }, chartRows.map((r) => {
        const rk = keyOf(r)
        return h('div', { key: rk, onClick: () => setPicked(rk), ...rowProps(() => setPicked(rk)), className: `sp-strength-row${rk === pickedKey ? ' on' : ''}` }, [
          h('span', { key: 'r', className: 'sp-strength-rank' }, String(r.strength_rank ?? '—')),
          h('span', { key: 'n', className: 'sp-strength-name', title: r.name }, r.name),
          h('div', { key: 'b', className: 'sp-strength-bar' }, h(Bar, { key: 'bar', value: r.strength_score })),
          h('span', { key: 'v', className: 'sp-strength-val' }, fixed(r.strength_score, 1)),
        ])
      }))
      return h('div', { className: 'sp-stack' }, [
        h(PageHeader, { key: 'head', title: '行业强度' }),
        h('div', { key: 'cards', className: 'sp-kpis' }, [
          h(Card, { key: 'c', label: '指数趋势一致性', value: market.trend_consistency === null || market.trend_consistency === undefined ? '—' : `${fixed(market.trend_consistency * 100, 0)}%`, sub: '样本指数站上 MA20 的比例' }),
          h(Card, { key: 'b', label: '涨跌家数', value: `${breadth.up ?? '—'} / ${breadth.down ?? '—'}`, sub: `涨停 ${breadth.limit_up ?? '—'} · 跌停 ${breadth.limit_down ?? '—'} · 涨跌比 ${fixed(breadth.advance_decline_ratio, 2)}` }),
          h(Card, { key: 'a', label: '两市成交额（约）', value: `${fixed(breadth.total_amount_yi, 0)} 亿`, sub: `上涨占比 ${fixed((num(breadth.up_ratio) ?? 0) * 100, 1)}% · ${breadth.total_stocks ?? '—'} 只` }),
        ]),
        h('div', { key: 'layout', className: 'sp-regime-layout' }, [
          h(Panel, { key: 'rank', className: 'sp-regime-rank' }, [
            h(PanelHead, { key: 'ph', title: `行业强度榜（${inds.length} 个申万一级行业）`, sub: '综合强度前 8 才可能成为主线；悬停「主线/非主线」徽标查看判定理由' }),
            rankTable,
            detail,
          ]),
          h(Panel, { key: 'chart', className: 'sp-regime-chart' }, [
            h(PanelHead, { key: 'ph', title: '强度分' }),
            inds.length ? strengthChart : h('div', { key: 'none', className: 'sp-hint' }, '—'),
          ]),
        ]),
        h('div', { key: 'aux', className: 'sp-grid-2 sp-regime-aux' }, [
          h(Panel, { key: 'sum' }, [
            h(PanelHead, { key: 'ph', title: '结论' }),
            h('div', { key: 't', className: 'sp-regime-summary' }, market.summary ?? '—'),
            (market.block_reasons ?? []).length > 0 ? h('div', { key: 'b', className: 'sp-notice sp-notice-warn', style: { marginTop: 8 } }, h('div', { key: 'body', className: 'sp-notice-body sp-amber' }, `限制：${market.block_reasons.join('；')} → 今日禁止新开仓，仅输出研究用观察名单`)) : null,
            (market.issues ?? []).length > 0 ? h('div', { key: 'i', className: 'sp-hint', style: { marginTop: 6 } }, `数据告警：${market.issues.join('；')}`) : null,
            h('div', { key: 'm', className: 'sp-regime-mainline' }, h('span', { key: 'k', className: 'sp-hint' }, '主线板块：'), mainline.length > 0 ? h('span', { key: 'v', className: 'sp-blue-strong' }, mainline.join('、')) : h('span', { key: 'v', className: 'sp-amber' }, '无（没有行业同时满足涨幅/相对强度/广度/资金持续条件）')),
            h('div', { key: 'd', className: 'sp-hint', style: { marginTop: 8 } }, '数据来源：腾讯指数实时行情与日K均线 + 新浪全市场快照 + 腾讯行业排行（申万一级）。只给条件判断，不做点位预测。'),
          ]),
          h(Panel, { key: 'idx' }, [
            h(PanelHead, { key: 'ph', title: '指数趋势' }),
            h('div', { key: 'tbl', className: 'sp-table-wrap' }, h('table', { className: 'sp-table' }, [
              h('colgroup', { key: 'c' }, ['16%', '15%', '13%', '14%', '21%', '21%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
              h('thead', { key: 'h' }, h('tr', {}, ['指数', '代码', '点位', '涨跌幅', '站上 MA20', '站上 MA60'].map((c, i) => h('th', { key: c, className: i >= 2 ? 'num' : undefined }, c)))),
              h('tbody', { key: 'b' }, (market.indices ?? []).map((x) => {
                const flagCell = (key, val) => h('td', { key, className: `num${val === null || val === undefined ? ' muted' : val ? ' sp-blue' : ' sp-amber'}` }, val === null || val === undefined ? '—' : (val ? '是' : '否'))
                return h('tr', { key: x.symbol }, [
                  h('td', { key: 'n', className: 'strong' }, x.name),
                  h('td', { key: 's', className: 'sp-mono muted' }, x.symbol),
                  h('td', { key: 'p', className: 'num' }, fixed(x.price)),
                  h('td', { key: 'c', className: 'num', style: { color: toneOf(x.change_pct) } }, signedPct(x.change_pct)),
                  flagCell('m20', x.above_ma20),
                  flagCell('m60', x.above_ma60),
                ])
              })),
            ])),
          ]),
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
      return h('div', { className: 'sp-stack' }, [
        h(PageHeader, { key: 'head', title: '数据源' }, h(Btn, { key: 'test', variant: 'primary', disabled: testing, onClick: onRunTest }, testing ? '测试中…' : t('testSources'))),
        h(Panel, { key: 'cfg' }, [
          h(PanelHead, { key: 'hd', title: '数据源与容错', tag: h(Badge, { key: 'a', tone: 'info' }, `当前策略：${cfg.active_strategy === 'mainline_leader_v2' ? t('strategyV2') : (cfg.active_strategy ?? '—')}`) }),
          h('div', { key: 'pri', className: 'sp-toolbar sp-src-priority' }, [
            h('span', { key: 'q', className: 'sp-hint' }, '行情优先级：', h('span', { key: 'v', className: 'sp-strong' }, (cfg.quote_priority ?? []).join(' → '))),
            h('span', { key: 'h', className: 'sp-hint' }, '日K优先级：', h('span', { key: 'v', className: 'sp-strong' }, (cfg.history_priority ?? []).join(' → '))),
            h('span', { key: 'e', className: 'sp-hint' }, '东方财富：', h('span', { key: 'v', className: cfg.eastmoney_enabled ? 'sp-blue' : 'sp-amber' }, cfg.eastmoney_enabled ? '已启用' : '已停用（频繁限流，已从主流程移除）')),
          ]),
          h('div', { key: 'tbl', className: 'sp-table-wrap' }, h('table', { className: 'sp-table' }, [
            h('colgroup', { key: 'c' }, ['13%', '36%', '51%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
            h('thead', { key: 'h' }, h('tr', {}, ['用途', '主源', '备源 / 说明'].map((c) => h('th', { key: c }, c)))),
            h('tbody', { key: 'b' }, rows.map((r) => h('tr', { key: r[0] }, [
              h('td', { key: 'a', className: 'strong' }, r[0]),
              h('td', { key: 'b', className: 'wrap' }, r[1]),
              h('td', { key: 'c', className: 'wrap muted' }, r[2]),
            ]))),
          ])),
        ]),
        h(Panel, { key: 'test' }, [
          h(PanelHead, { key: 'hd', title: '数据源连通性实测' }),
          testing ? h('div', { key: 'run', className: 'sp-hint sp-blue', style: { marginBottom: 8 } }, '正在逐项测试腾讯 / 新浪实时行情、日K、资金流、行业榜、指数日K与全市场快照…（约 10–60 秒）') : null,
          results.length === 0 && !testing ? h('div', { key: 'e', className: 'sp-hint' }, '点击右上角「连通性测试」对真实网络接口逐项实测；结果只在本页显示，不写入数据库。') : null,
          results.length > 0 ? h('div', { key: 'tbl', className: 'sp-table-wrap' }, h('table', { className: 'sp-table' }, [
            h('colgroup', { key: 'c' }, ['12%', '23%', '10%', '9%', '46%'].map((w, i) => h('col', { key: i, style: { width: w } }))),
            h('thead', { key: 'h' }, h('tr', {}, ['数据源', '接口', '结果', '耗时(s)', '详情'].map((c, i) => h('th', { key: c, className: i === 3 ? 'num' : undefined }, c)))),
            h('tbody', { key: 'b' }, results.map((r, i) => h('tr', { key: `${r.item}-${i}` }, [
              h('td', { key: 's', className: 'strong' }, r.source),
              h('td', { key: 'i', className: 'wrap' }, r.item),
              h('td', { key: 'o', title: r.detail ?? '' }, r.ok ? h(Badge, { tone: 'info' }, '✓ 正常') : h(Badge, { tone: 'risk' }, '✗ 失败')),
              h('td', { key: 'e', className: 'num' }, fixed(r.elapsed, 2)),
              h('td', { key: 'd' }, h('div', { className: 'sp-clip-2 muted', title: r.detail ?? '' }, r.detail)),
            ]))),
          ])) : null,
          job?.status === 'error' && job?.kind === 'test' ? h(Notice, { key: 'err', error: true, title: '连通性测试失败', body: job.error?.message ?? '', style: { marginTop: 8 } }) : null,
        ]),
        h('div', { key: 'grid', className: 'sp-grid-2' }, [
          h(Panel, { key: 'redline' }, [
            h(PanelHead, { key: 'ph', title: '资金与风控红线（来自 config.yaml）' }),
            h('div', { key: 'kv', className: 'sp-kv sp-src-kv' }, [
              ['总资金', `${money(tp.total_capital, 0)} 元`],
              ['单票上限', `${fixed(tp.max_position_pct, 0)}%`],
              ['总仓位上限', `${fixed(tp.max_total_position_pct, 0)}%`],
              ['最多持有', `${tp.max_holdings ?? '—'} 只`],
              ['每日最多新开', `${tp.max_new_positions_per_day ?? '—'} 只`],
              ['现金底线', `${fixed(tp.min_cash_reserve_pct, 0)}%`],
              ['单板块集中度', `${fixed(tp.max_sector_concentration_pct, 0)}%`],
              ['单笔风险预算', `${fixed(tp.risk_per_trade_pct ?? 1.25, 2)}%`],
              ['组合最大亏损预算', `${fixed(tp.portfolio_max_loss_pct ?? 3, 1)}%`],
            ].flatMap(([k, v]) => [h('dt', { key: `k${k}` }, k), h('dd', { key: `v${k}`, className: 'sp-mono' }, v)])),
          ]),
          h(Panel, { key: 'env' }, [
            h(PanelHead, { key: 'ph', title: '运行环境' }),
            h('dl', { key: 'kv', className: 'sp-kv sp-src-env' }, [
              ['引擎根目录：', dash?.root ?? '—', 'sp-mono sp-break'],
              ['数据库：', dash?.db_path ?? '—', 'sp-mono sp-break'],
              ['股票池：', `沪深主板（${(cfg.universe?.include_markets ?? []).join(' / ')}）· 剔除 ST / 停牌 / 北交所 / 科创板 / 创业板 / 新股 ${cfg.universe?.exclude_new_listing_days ?? 60} 日 · 股价 ${cfg.universe?.min_listing_price ?? 2}–${cfg.universe?.max_listing_price ?? 300} 元`, ''],
            ].flatMap(([k, v, cls]) => [h('dt', { key: `k${k}` }, k), h('dd', { key: `v${k}`, className: cls }, v)])),
            h('div', { key: 'disc', className: 'sp-hint', style: { marginTop: 10 } }, '本插件仅用于个人研究与模拟追踪，不构成任何投资建议；免费行情接口存在延迟、限流与字段变更风险；默认只做模拟追踪，不自动下单、不连接券商账户。'),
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
        if (view === 'plans') return h(PlansView, { t, dash: dash.data, pickedCode, onPick: (code) => setPickedCode(code), market, marketStatus: dash.data?.market_status ?? null, copied, onCopy })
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

      const viewLabel = VIEWS.find((v) => v.id === view)?.label ?? ''
      return h('div', { key: 'layout', className: 'sp-root' }, [
        h('style', { key: 'styles', dangerouslySetInnerHTML: { __html: pageStyles } }),
        h(MarketStatusBar, {
          key: 'statusbar', t, subtitle: viewLabel, market: dash.data?.market_status ?? null, health: health.data, healthError: health.status === 'error',
          busy, job, elapsedText, lastUpdated, onRefresh: refresh, refreshing: dash.status === 'refreshing', onRefreshHealth: refreshHealth,
        }),
        h('nav', { key: 'menu', className: 'sp-tabs', 'aria-label': '主导航' }, VIEWS.map((v) => {
          const active = v.id === view
          return h('button', {
            key: v.id, type: 'button', className: `sp-tab${active ? ' sp-tab-active' : ''}`, 'aria-current': active ? 'page' : undefined,
            onClick: () => { setView(v.id); if (v.id !== 'plans' && v.id !== 'screen' && v.id !== 'overview') setPickedCode(null) },
          }, t(v.key))
        })),
        h('main', { key: 'content', className: 'sp-main' }, h('div', { className: 'sp-page' }, body())),
        h('footer', { key: 'foot', className: 'sp-footer' }, [
          h('span', { key: 'l', style: { display: 'inline-flex', alignItems: 'center', gap: 6 } }, [
            h('span', { key: 'd', className: 'sp-dot', style: { background: busy ? 'var(--amber)' : 'var(--green)' } }),
            busy ? `${job?.kind === 'screen' ? '选股' : job?.kind === 'track' ? '盘后追踪' : '连通性测试'}执行中 · 已用时 ${elapsedText}（选股约 1–3 分钟，请勿关闭页面）` : '引擎就绪 · 本地 SQLite',
          ]),
          h('span', { key: 'm', className: 'sp-footer-right' }, '仅供研究与模拟追踪 · 不构成投资建议 · 不自动下单'),
        ]),
        notice ? h('div', { key: 'toast', className: `sp-toast ${notice.tone === 'error' ? 'sp-toast-error' : 'sp-toast-ok'}`, role: 'status' }, [
          h('span', { key: 't', title: notice.text }, `${notice.tone === 'error' ? '⚠ ' : ''}${notice.text}`),
          h('button', { key: 'x', type: 'button', onClick: () => { window.clearTimeout(noticeTimer.current); setNotice(null) }, 'aria-label': '关闭提示', title: '关闭提示' }, '×'),
        ]) : null,
      ])
    }

    const Boundary = typeof React.Component === 'function'
      ? class extends React.Component {
        constructor(p) { super(p); this.state = { error: null } }
        static getDerivedStateFromError(error) { return { error } }
        render() {
          if (this.state.error) return h('div', { style: { padding: '20px 24px', color: 'var(--red-text, #FF9B90)', background: 'var(--bg, #0B0E14)', minHeight: '120px', fontSize: 'var(--fs-body, 13px)' } }, `⚠ 页面渲染失败: ${this.state.error?.message ?? String(this.state.error)}`)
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
