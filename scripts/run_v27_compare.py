#!/usr/bin/env python
"""V2.7 趋势弹性 + 宽保本 + 时间效率止损：800只、每3交易日、LIVE_STRICT 对比实验。

用法:
    python scripts/run_v27_compare.py --mode single --name V27_STRICT --step 3
    python scripts/run_v27_compare.py --mode single --name V27B_STRICT --step 3
    python scripts/run_v27_compare.py --mode aggregate --step 3
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

import run_v23_compare as v23c  # noqa: E402
import run_v24_compare as v24c  # noqa: E402
import run_v26_compare as v26c  # noqa: E402
from ashare_planner.backtest.engine import PortfolioBacktester  # noqa: E402
from ashare_planner.backtest.runner import BacktestRunner  # noqa: E402
from ashare_planner.backtest.strategies import StrategyContext  # noqa: E402
from ashare_planner.backtest.v2_backtest import V2BacktestEngine  # noqa: E402

OUT = ROOT / "data" / "exports" / "backtest"
OUT.mkdir(parents=True, exist_ok=True)

V27_BASE_PARAMS: dict[str, Any] = {
    "enabled": True,
    "take_profit": {
        "first_target_r": 1.8,
        "first_reduce_ratio": 0.20,
        "breakeven_floor_pct": -1.5,
        "breakeven_atr_k": 0.5,
        "trail_remainder_after_first_target": True,
    },
    "time_efficiency_stop": {
        "enabled": True,
        "min_hold_days": 8,
        "min_mfe_r": 0.8,
    },
}

EXPERIMENTS: dict[str, dict[str, Any]] = {
    "V27_STRICT": {
        "name": "V27_STRICT", "version": "v27",
        "label": "V2.7 1.8R×20% + 宽保本 + 8日效率止损（LIVE_STRICT）",
        "first_target_r": 1.8, "first_reduce_ratio": 0.20,
    },
    "V27B_STRICT": {
        "name": "V27B_STRICT", "version": "v27b",
        "label": "V2.7B 1.6R×25% + 宽保本 + 8日效率止损（LIVE_STRICT）",
        "first_target_r": 1.6, "first_reduce_ratio": 0.25,
    },
}
ORDER = ["V25_STRICT", "V26_STRICT", "V27_STRICT", "V27B_STRICT"]


VERSION_TO_EXPERIMENT = {"v27": "V27_STRICT", "v27b": "V27B_STRICT"}


def params_for(version: str) -> dict[str, Any]:
    p = copy.deepcopy(V27_BASE_PARAMS)
    exp_name = VERSION_TO_EXPERIMENT.get(version, version)
    if exp_name in EXPERIMENTS:
        p["take_profit"]["first_target_r"] = EXPERIMENTS[exp_name]["first_target_r"]
        p["take_profit"]["first_reduce_ratio"] = EXPERIMENTS[exp_name]["first_reduce_ratio"]
    return p


def config_for(base: dict[str, Any], version: str) -> dict[str, Any]:
    # V2.7 沿用 V2.6 的选股/入场骨架与箱体倾斜；仅新增 v27 出场规则，不修改 V26 block。
    cfg = v26c.config_for(base, "v26")
    if version in VERSION_TO_EXPERIMENT:
        cfg["screener"]["strategies"]["mainline_leader_v2"]["v27"] = params_for(version)
    return cfg


def _bucket(reason: str) -> str:
    if "时间效率止损" in reason:
        return "时间效率止损"
    if "保本止损" in reason:
        return "保本止损"
    if "止盈目标" in reason:
        return "首档止盈"
    if "移动止盈" in reason:
        return "ATR移动止盈"
    if "持有满" in reason:
        return "20日时间止损"
    if "止损" in reason:
        return "止损"
    return "其他"


def summarize_cycles(trades: list[dict[str, Any]]) -> dict[str, Any]:
    openp: dict[str, dict[str, Any]] = {}
    cycles: list[dict[str, Any]] = []
    for t in trades:
        code = t["code"]
        if t["side"] == "buy":
            if code not in openp:
                openp[code] = {"code": code, "name": t.get("name"), "start": t["date"], "buy_shares": 0,
                               "sell_shares": 0, "sell_reasons": [], "sell_pnls": [], "buys": 0}
            p = openp[code]
            p["buy_shares"] += int(t.get("shares") or 0)
            p["buys"] += 1
        else:
            p = openp.get(code)
            if p is None:
                continue
            p["sell_shares"] += int(t.get("shares") or 0)
            p["sell_reasons"].append(str(t.get("reason") or ""))
            p["sell_pnls"].append(float(t.get("pnl") or 0.0))
            if p["sell_shares"] >= p["buy_shares"]:
                p["end"] = t["date"]
                p["pnl"] = sum(p["sell_pnls"])
                p["hit_tp1"] = any("止盈目标1" in r for r in p["sell_reasons"])
                p["final_bucket"] = _bucket(p["sell_reasons"][-1] if p["sell_reasons"] else "")
                cycles.append(p)
                openp.pop(code, None)
    final_counts = Counter(c["final_bucket"] for c in cycles)
    tp = [c for c in cycles if c["hit_tp1"]]
    no_tp = [c for c in cycles if not c["hit_tp1"]]
    tp_wins = [c for c in tp if c["pnl"] > 0]
    no_tp_wins = [c for c in no_tp if c["pnl"] > 0]

    def avg(arr: list[dict[str, Any]]) -> float | None:
        return round(sum(c["pnl"] for c in arr) / len(arr), 2) if arr else None

    bucket_stats: dict[str, dict[str, Any]] = {}
    for b in sorted(final_counts):
        arr = [c for c in cycles if c["final_bucket"] == b]
        bucket_stats[b] = {"count": len(arr), "avg_pnl": avg(arr),
                           "total_pnl": round(sum(c["pnl"] for c in arr), 2),
                           "wins": sum(1 for c in arr if c["pnl"] > 0)}
    return {
        "cycles": len(cycles),
        "final_exit_buckets": dict(final_counts),
        "bucket_stats": bucket_stats,
        "tp1_hit": len(tp),
        "tp1_hit_rate_pct": round(100.0 * len(tp) / len(cycles), 2) if cycles else 0.0,
        "tp1_hit_avg_pnl": avg(tp),
        "no_tp1_avg_pnl": avg(no_tp),
        "tp1_hit_final_buckets": dict(Counter(c["final_bucket"] for c in tp)),
        "no_tp1_final_buckets": dict(Counter(c["final_bucket"] for c in no_tp)),
        "tp1_hit_wins": len(tp_wins),
        "no_tp1_wins": len(no_tp_wins),
        "tp1_hit_win_avg_pnl": avg(tp_wins),
        "no_tp1_win_avg_pnl": avg(no_tp_wins),
        "details": [{"start": c["start"], "end": c.get("end"), "code": c["code"], "name": c.get("name"),
                     "pnl": round(c["pnl"], 2), "hit_tp1": c["hit_tp1"], "final_bucket": c["final_bucket"],
                     "sell_reasons": c["sell_reasons"]}
                    for c in sorted(cycles, key=lambda z: z["start"])],
    }


def run_single(name: str, hold: int = 20, step: int = 3, max_days: int | None = None, smoke_offset: int = 0) -> dict[str, Any]:
    job = EXPERIMENTS[name]
    t0 = time.time()
    cfg0 = v23c._load_cfg()
    store = v23c._open_store(cfg0)
    runner = BacktestRunner(cfg0, store)
    panel, industry_map, dates, benchmark = runner._load()
    try:
        sh_index = store.load_index("sh000001")
    except Exception:  # noqa: BLE001
        sh_index = None
    cfg = config_for(cfg0, job["version"])
    ctx = StrategyContext(panel, industry_map, dates, cfg, benchmark)
    engine = V2BacktestEngine(cfg, ctx, regime_benchmark=sh_index, legacy=False)
    signals: dict[str, list[dict[str, Any]]] = {}
    eval_dates = dates[:: max(1, int(step))]
    if max_days:
        eval_dates = eval_dates[int(smoke_offset): int(smoke_offset) + int(max_days)]
    for di, d in enumerate(eval_dates):
        sigs = engine.generate(d, details=True)
        if sigs:
            signals[d] = sigs
        if di % 20 == 0 or di == len(eval_dates) - 1:
            print(f"[{name}] day {di + 1}/{len(eval_dates)} signals={sum(len(v) for v in signals.values())} elapsed={time.time() - t0:.0f}s", flush=True)

    bt = PortfolioBacktester(cfg, panel, dates, industry_map, benchmark)
    res = bt.run(signals, hold_days=hold)
    signal_count = sum(len(v) for v in signals.values())
    actionable = sum(1 for sigs in signals.values() for s in sigs if (s.get("plan") or {}).get("actionable"))
    stage_counter: Counter[str] = Counter()
    trigger_counter: Counter[str] = Counter()
    stops: list[float] = []
    targets: list[float] = []
    rrs: list[float] = []
    evs: list[float] = []
    plan_gains: list[float] = []
    plan_rrs: list[float] = []
    plan_reduces: list[float] = []
    be_modes: Counter[str] = Counter()
    for sigs in signals.values():
        for s in sigs:
            m = s.get("metrics") or s.get("m") or {}
            st = s.get("stage") or m.get("stage")
            if st:
                stage_counter[str(st)] += 1
            pb = m.get("pullback") or s.get("pullback") or {}
            if isinstance(pb, dict) and pb.get("trigger_type"):
                trigger_counter[str(pb.get("trigger_type"))] += 1
            for key, bucket in (("stop_pct", stops), ("target_gain_pct", targets), ("risk_reward", rrs), ("expected_value_pct", evs)):
                val = m.get(key)
                if val is None:
                    val = s.get(key)
                try:
                    if val is not None and math.isfinite(float(val)):
                        bucket.append(float(val))
                except (TypeError, ValueError):
                    pass
            plan = s.get("plan") or {}
            tps = plan.get("take_profit_targets") or []
            if tps:
                try:
                    plan_gains.append(float(tps[0].get("gain_pct") or 0.0))
                    plan_rrs.append(float(tps[0].get("risk_reward_ratio") or 0.0))
                    plan_reduces.append(float(tps[0].get("reduce_ratio") or 0.0) * 100.0)
                    be_modes[str(tps[0].get("breakeven_mode") or "none")] += 1
                except (TypeError, ValueError):
                    pass

    out = {
        "name": name,
        "label": job["label"],
        "version": job["version"],
        "params": params_for(job["version"]),
        "universe": {"stocks": len(panel), "trading_days": len(dates), "start": dates[0], "end": dates[-1]},
        "eval_days": len(eval_dates),
        "every": int(step),
        "hold_days": int(hold),
        "signal_count": signal_count,
        "actionable_signals": actionable,
        "days_with_signals": len(signals),
        "metrics": res.get("metrics") or {},
        "trades": res.get("trades") or [],
        "equity_curve": res.get("equity_curve") or [],
        "stage_counts": dict(stage_counter),
        "trigger_counts": dict(trigger_counter),
        "breakeven_mode_counts": dict(be_modes),
        "geometry": {
            "stop_pct": v24c._quantiles(stops),
            "target_gain_pct": v24c._quantiles(targets),
            "risk_reward": v24c._quantiles(rrs),
            "expected_value_pct": v24c._quantiles(evs),
            "plan_first_target_gain_pct": v24c._quantiles(plan_gains),
            "plan_first_target_rr": v24c._quantiles(plan_rrs),
            "plan_first_target_reduce_pct": v24c._quantiles(plan_reduces),
        },
        "exit_summary": summarize_cycles(res.get("trades") or []),
        "elapsed_s": round(time.time() - t0, 1),
    }
    prefix = "v27_smoke" if max_days else "v27_part"
    out_path = OUT / f"{prefix}_{name}.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{name}] DONE signals={signal_count} actionable={actionable} closed={out['metrics'].get('trades_closed')} elapsed={out['elapsed_s']}s -> {out_path}", flush=True)
    try:
        store.close()
    except Exception:  # noqa: BLE001
        pass
    return out


def _fmt(v: Any, digits: int = 2) -> str:
    if v is None:
        return "—"
    try:
        return f"{float(v):.{digits}f}"
    except (TypeError, ValueError):
        return str(v)


def _pct(v: Any, digits: int = 2) -> str:
    try:
        return f"{float(v):.{digits}f}%"
    except (TypeError, ValueError):
        return "—"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    lines += ["| " + " | ".join(str(c).replace("|", "\\|") for c in row) + " |" for row in rows]
    return "\n".join(lines)


def criteria_for(v: dict[str, Any]) -> list[tuple[str, str, bool]]:
    m = v.get("metrics") or {}
    closed = m.get("trades_closed", len(v.get("trades") or []))
    total = m.get("total_return_pct")
    pf = m.get("profit_factor")
    payoff = m.get("payoff_ratio")
    win = m.get("win_rate_pct")
    dd = m.get("max_drawdown_pct")

    def ok(x: Any, fn) -> bool:
        try:
            return x is not None and math.isfinite(float(x)) and fn(float(x))
        except (TypeError, ValueError):
            return False

    return [
        ("平仓样本 ≥ 20 笔", str(closed), ok(closed, lambda x: x >= 20)),
        ("总收益 > 0", _pct(total), ok(total, lambda x: x > 0)),
        ("盈利因子 PF > 1.2", _fmt(pf), ok(pf, lambda x: x > 1.2)),
        ("盈亏比 ≥ 1.5", _fmt(payoff), ok(payoff, lambda x: x >= 1.5)),
        ("胜率 ≥ 40%", _pct(win), ok(win, lambda x: x >= 40.0)),
        ("最大回撤 ≤ 10%", _pct(dd), ok(dd, lambda x: x <= 10.0)),
    ]


def render(payload: dict[str, Any]) -> str:
    vs = {v["name"]: v for v in payload["variants"]}
    meta = payload.get("meta") or {}
    params = payload.get("params") or {}
    v25 = vs.get("V25_STRICT") or {}
    v26 = vs.get("V26_STRICT") or {}
    v27 = vs.get("V27_STRICT") or {}
    v27b = vs.get("V27B_STRICT") or {}
    present_order = [n for n in ORDER if n in vs]
    rows: list[list[str]] = []
    for name in present_order:
        v = vs[name]
        m = v.get("metrics") or {}
        rows.append([
            v.get("label") or name,
            str(v.get("signal_count", 0)), str(v.get("actionable_signals", 0)), str(v.get("days_with_signals", 0)),
            str(m.get("trades_closed", len(v.get("trades") or []))), _pct(m.get("win_rate_pct")),
            _fmt(m.get("payoff_ratio")), _fmt(m.get("profit_factor")), _pct(m.get("total_return_pct")),
            _pct(m.get("annualized_return_pct")), _pct(m.get("max_drawdown_pct")), _fmt(m.get("total_fees")),
            _fmt(m.get("avg_win")), _fmt(m.get("avg_loss")),
        ])
    crit = criteria_for(v27) if v27 else []
    passed = sum(1 for _, _, ok in crit if ok)
    alt_crit = criteria_for(v27b) if v27b else []
    alt_passed = sum(1 for _, _, ok in alt_crit if ok)
    lines = [
        "# V2.7 趋势弹性 + 宽保本 + 时间效率止损大样本对比报告（V2.5 / V2.6 / V2.7 · LIVE_STRICT）",
        "",
        "> ⚠️ **样本内迭代声明（务必先读）**：V2.2 → V2.7 的每一版参数（评分门槛、止损/止盈、移动止盈、时间效率止损等）"
        "都是在**同一份 800 只 × 约 800 个交易日的旧样本**上反复调试、并按这套指标挑选出来的，"
        "版本之间的提升属于**样本内拟合**，不能当作样本外有效性证据，也不构成实盘收益承诺。"
        "同一批数据最多只能说明“参数在这段历史里能拟合得多好”；策略是否还有效，请看扩容后（2256 只、含退市股）的 "
        "`backtest_latest.md` 中“时间顺序滚动验证”与“留出集单次验证”两节。",
        "",
        f"- 生成时间：{payload.get('created_at')}",
        f"- 样本：{meta.get('stocks', '—')} 只股票 / {meta.get('trading_days', '—')} 个交易日（{meta.get('start', '—')} ~ {meta.get('end', '—')}）",
        f"- 评估日密度：每 **{meta.get('every', 3)} 个交易日**采样一次，共 **{meta.get('eval_days', '—')} 个评估日**（全样本交易日历参与撮合/退出）；持有上限 {meta.get('hold_days', 20)} 日",
        "- 对比口径：**LIVE_STRICT**，沿用实盘 `config.yaml` 的严格门槛（min_score=60、rr≥2.0、EV≥0、planner real_rr≥1.5），不做研究校准放宽；V2.7 仅在回测配置副本中追加 `v27` 出场参数，默认 `config.yaml` 未修改。",
        "- 执行引擎：`PortfolioBacktester._run_v2_plans`（T+1、低吸区间、止损、首档减仓、ATR 自适应移动止盈、宽保本移动止损、时间效率止损、20日时间止损、佣金/印花税/过户费/滑点）。",
        "",
        "## 1. V2.7 实验设计（三项改进，作用于 V2.6 同一选股/入场骨架）",
        "",
        f"- **V2.7 主方案**：首档触发 **{params.get('V27_STRICT', {}).get('first_target_r', 1.8)}R**，首档兑现 **{params.get('V27_STRICT', {}).get('first_reduce_ratio', 0.20) * 100:.0f}%**（保留 {100 - params.get('V27_STRICT', {}).get('first_reduce_ratio', 0.20) * 100:.0f}% 余仓由 ATR 自适应移动止盈追踪）。",
        f"- **V2.7B 参数对照**：首档 **{params.get('V27B_STRICT', {}).get('first_target_r', 1.6)}R**，首档兑现 **{params.get('V27B_STRICT', {}).get('first_reduce_ratio', 0.25) * 100:.0f}%**；其余规则与主方案相同。",
        "- **宽保本止损**：首档命中后，余仓止损由 V2.6 的 `成本价×1.005` 改为 **`max(成本价×0.985, 成本价−0.5×ATR)`**（ATR 为计划生成时的每股 ATR 绝对值）；既防成本线附近洗盘，也保留约 −1.5% 的底线。",
        "- **时间效率止损**：持有满 **8 个交易日**后，若历史最高浮盈仍 **<0.8R**（R＝实际入场成本与初始止损的每股风险差），则按当日收盘价离场；已走强的仓位不受此条约束，20 日时间止损仍保留。",
        "- **箱体回踩倾斜**：延续 V2.6（放量箱体回踩评分 +3、可执行仓位 ×1.2）；不改变 V2.5/V2.6 的选股与入场骨架。",
        "- **说明**：V2.7 两组参数均同时启用三项改进，本轮未逐项做消融拆分；以下为组合方案结果。",
        "",
        "## 2. 核心指标对比表（LIVE_STRICT，每 3 交易日评估）",
        "",
        _table(["版本", "信号总数", "可执行计划", "有信号日", "平仓笔数", "胜率", "盈亏比", "盈利因子", "总收益", "年化收益", "最大回撤", "总费用", "平均盈利(元)", "平均亏损(元)"], rows),
        "",
    ]
    # 六项检查
    lines += ["## 3. 六项合入指标检查（V2.7 主方案 / V2.7B 参数对照）", ""]
    if v27:
        headers = ["指标", "V2.7 1.8R×20% 实际值", "V2.7 是否达标"]
        if v27b:
            headers += ["V2.7B 1.6R×25% 实际值", "V2.7B 是否达标"]
        check_rows = []
        for i, (n, val, ok) in enumerate(crit):
            row = [n, val, "✅ 达标" if ok else "❌ 未达标"]
            if v27b and i < len(alt_crit):
                _, aval, aok = alt_crit[i]
                row += [aval, "✅ 达标" if aok else "❌ 未达标"]
            check_rows.append(row)
        lines += [_table(headers, check_rows), ""]
        lines.append(f"- **V2.7 主方案达标数：{passed}/6**；" + (f"**V2.7B 参数对照达标数：{alt_passed}/6**。" if v27b else "未运行 V2.7B。"))
    else:
        lines.append("- 缺少 V2.7 结果，无法判定。")
    # 结论
    lines += ["", "## 4. 合入判定与建议", ""]
    if v27 and passed == 6:
        lines += [
            "**V2.7 主方案六项合入指标全部达标。** 但仍遵守本轮约定，不在未经确认前写入默认 `config.yaml`；建议在获得确认后将下述参数写入回测副本/实盘配置并复测：",
            "",
            "```yaml",
            "screener:",
            "  strategies:",
            "    mainline_leader_v2:",
            "      v27:",
            "        enabled: true",
            "        take_profit: {first_target_r: 1.8, first_reduce_ratio: 0.20, breakeven_floor_pct: -1.5, breakeven_atr_k: 0.5, trail_remainder_after_first_target: true}",
            "        time_efficiency_stop: {enabled: true, min_hold_days: 8, min_mfe_r: 0.8}",
            "```",
            "",
            "完整参数以 `scripts/run_v27_compare.py` 的 `V27_BASE_PARAMS` 为准；如需合入实盘，还需同步默认配置中的 V2.5/V2.6 前置块。",
        ]
    elif v27:
        if v27b and alt_passed == 6:
            lines += [
                f"**V2.7 主方案（1.8R×20%）达标 {passed}/6；V2.7B 参数对照（1.6R×25%）达标 6/6。** 结论是：在 V2.7B 这一组参数下三项改进组合达到全部六项门槛；主方案差在未达标项。默认 `config.yaml` 仍保持未修改；建议将 V2.7B 作为待确认候选，并补充逐项消融/滚动样本稳健性验证后再考虑合入。",
            ]
        else:
            alt_txt = f"；V2.7B 参数对照达标 {alt_passed}/6" if v27b else ""
            lines += [
                f"**V2.7 主方案仅达标 {passed}/6 项{alt_txt}，未实现 6/6，暂不建议合入默认 `config.yaml`。** 默认配置保持不变；建议将 V2.7 作为研究候选保留，并针对未达标项继续迭代（本轮样本内探索，仍需滚动样本外验证）。",
            ]
    else:
        lines += ["缺少 V2.7 结果，无法判定。"]
    lines += ["", "## 5. 退出结构对比（V2.5 / V2.6 / V2.7）", ""]
    exit_rows = []
    for name in present_order:
        es = vs[name].get("exit_summary") or {}
        b = es.get("final_exit_buckets") or {}
        exit_rows.append([
            vs[name].get("label") or name, str(es.get("cycles", 0)), str(b.get("止损", 0)), str(b.get("保本止损", 0)),
            str(b.get("时间效率止损", 0)), str(b.get("20日时间止损", 0)), str(b.get("ATR移动止盈", 0)),
            str(b.get("首档止盈", 0)), _pct(es.get("tp1_hit_rate_pct")), _fmt(es.get("tp1_hit_avg_pnl")),
            _fmt(es.get("no_tp1_avg_pnl")), str(b.get("其他", 0)),
        ])
    lines += [_table(["版本", "平仓周期", "止损", "保本止损", "时间效率止损", "20日时间止损", "ATR移动止盈", "最终首档止盈", "首档触达率", "首档组均盈亏", "未触达组均盈亏", "其他"], exit_rows), ""]
    # V2.7 机制明细
    if v27:
        es27 = v27.get("exit_summary") or {}
        bs = es27.get("bucket_stats") or {}
        es26 = v26.get("exit_summary") or {}
        es25 = v25.get("exit_summary") or {}
        m27 = v27.get("metrics") or {}
        m26 = v26.get("metrics") or {}
        m25 = v25.get("metrics") or {}
        te = bs.get("时间效率止损") or {}
        be = bs.get("保本止损") or {}
        t20 = bs.get("20日时间止损") or {}
        lines += [
            "### 5.1 V2.7 机制观察",
            "",
            f"- **首档触达率**：V2.5 {_pct(es25.get('tp1_hit_rate_pct'))} → V2.6 {_pct(es26.get('tp1_hit_rate_pct'))} → V2.7 {_pct(es27.get('tp1_hit_rate_pct'))}；V2.7 首档触发 {es27.get('tp1_hit', 0)} 笔，首档组均盈亏 **{_fmt(es27.get('tp1_hit_avg_pnl'))} 元**，未触达组均盈亏 **{_fmt(es27.get('no_tp1_avg_pnl'))} 元**。",
            f"- **时间效率止损**：V2.7 最终由该条离场 **{te.get('count', 0)} 笔**，均盈亏 **{_fmt(te.get('avg_pnl'))} 元**（其中盈利 {te.get('wins', 0)} 笔），总已实现盈亏 {_fmt(te.get('total_pnl'))} 元；同日 20 日时间止损最终离场 {t20.get('count', 0)} 笔（V2.6 为 {int((es26.get('final_exit_buckets') or {}).get('20日时间止损', 0))} 笔）。",
            f"- **宽保本止损**：V2.7 最终由保本止损离场 **{be.get('count', 0)} 笔**，均盈亏 **{_fmt(be.get('avg_pnl'))} 元**（V2.6 为 {int((es26.get('final_exit_buckets') or {}).get('保本止损', 0))} 笔）。",
            f"- **收益/风险**：胜率 V2.5 {_pct(m25.get('win_rate_pct'))} → V2.6 {_pct(m26.get('win_rate_pct'))} → V2.7 {_pct(m27.get('win_rate_pct'))}；盈亏比 {_fmt(m25.get('payoff_ratio'))} → {_fmt(m26.get('payoff_ratio'))} → {_fmt(m27.get('payoff_ratio'))}；盈利因子 {_fmt(m25.get('profit_factor'))} → {_fmt(m26.get('profit_factor'))} → {_fmt(m27.get('profit_factor'))}；最大回撤 {_pct(m25.get('max_drawdown_pct'))} → {_pct(m26.get('max_drawdown_pct'))} → {_pct(m27.get('max_drawdown_pct'))}。",
            f"- **读数**：与 V2.6 相比，V2.7 的每笔平均盈利 {_fmt(m26.get('avg_win'))} → {_fmt(m27.get('avg_win'))} 元、平均亏损 {_fmt(m26.get('avg_loss'))} → {_fmt(m27.get('avg_loss'))} 元。",
            "",
        ]
    if v27:
        lines += ["## 6. V2.7 信号结构 / 实际执行第一目标几何", ""]
        stages = v27.get("stage_counts") or {}
        total_stage = sum(int(x) for x in stages.values()) or 1
        lines += [_table(["阶段", "信号数", "占 V2.7 信号"], [[k, str(v), f"{100.0 * int(v) / total_stage:.1f}%"] for k, v in sorted(stages.items(), key=lambda kv: -int(kv[1]))]), ""]
        trig = v27.get("trigger_counts") or {}
        label_map = {"box_breakout": "放量突破20日箱体", "ma_alignment": "站稳中短期多头均线"}
        if trig:
            lines += [_table(["回踩前导结构", "信号数"], [[label_map.get(k, k), str(v)] for k, v in sorted(trig.items(), key=lambda kv: -int(kv[1]))]), ""]
        geo = v27.get("geometry") or {}
        geo_rows = []
        for key, label in [("stop_pct", "实际止损幅度 (%)"), ("plan_first_target_gain_pct", "计划第一目标涨幅 (%)"), ("plan_first_target_rr", "计划第一目标 RR"), ("plan_first_target_reduce_pct", "计划首档减仓比例 (%)"), ("expected_value_pct", "信号评分 EV (%)")]:
            q = geo.get(key) or {}
            geo_rows.append([label, str(q.get("n", 0)), _fmt(q.get("mean")), _fmt(q.get("median")), _fmt(q.get("p25")), _fmt(q.get("p75")), _fmt(q.get("p90"))])
        lines += [_table(["指标", "n", "均值", "中位", "P25", "P75", "P90"], geo_rows), ""]
        modes = v27.get("breakeven_mode_counts") or {}
        if modes:
            lines += [f"- 计划首档保本模式计数：`{modes}`；V2.7 应全部为 `atr_floor`。", ""]
    lines += ["---", "本报告为量化研究与历史回测结果，不构成投资建议。", ""]
    return "\n".join(lines)


def aggregate(hold: int = 20, step: int = 3) -> dict[str, Any]:
    variants = []
    for name in ("V25_STRICT", "V26_STRICT"):
        p = OUT / f"v26_part_{name}.json"
        if p.exists():
            v = json.loads(p.read_text(encoding="utf-8"))
            v["exit_summary"] = summarize_cycles(v.get("trades") or [])
            variants.append(v)
    for name in ("V27_STRICT", "V27B_STRICT"):
        p = OUT / f"v27_part_{name}.json"
        if p.exists():
            v = json.loads(p.read_text(encoding="utf-8"))
            v["exit_summary"] = summarize_cycles(v.get("trades") or [])
            variants.append(v)
    v27 = next((v for v in variants if v.get("name") == "V27_STRICT"), None)
    meta_src = v27 or (variants[0] if variants else {})
    u = meta_src.get("universe") or {}
    payload = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "meta": {"stocks": u.get("stocks"), "trading_days": u.get("trading_days"), "start": u.get("start"), "end": u.get("end"),
                 "every": int(step), "eval_days": meta_src.get("eval_days"), "hold_days": int(hold)},
        "variants": variants,
        "params": {"V27_STRICT": params_for("v27"), "V27B_STRICT": params_for("v27b")},
    }
    (OUT / "v27_compare.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "v27_compare.md").write_text(render(payload), encoding="utf-8")
    print("aggregate ->", OUT / "v27_compare.md", flush=True)
    return payload


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["single", "aggregate"], default="aggregate")
    ap.add_argument("--name", choices=list(EXPERIMENTS), default="V27_STRICT")
    ap.add_argument("--hold", type=int, default=20)
    ap.add_argument("--step", type=int, default=3)
    ap.add_argument("--smoke-days", type=int, default=0)
    ap.add_argument("--smoke-offset", type=int, default=0)
    a = ap.parse_args()
    if a.mode == "single":
        run_single(a.name, hold=a.hold, step=a.step, max_days=a.smoke_days or None, smoke_offset=a.smoke_offset)
    else:
        aggregate(hold=a.hold, step=a.step)


if __name__ == "__main__":
    main()
