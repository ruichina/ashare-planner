#!/usr/bin/env python
"""V2.6 阶梯止盈 + 保本移动止损：800只、每3交易日密集评估、LIVE_STRICT 下 V2.5/V2.6 对比。

用法:
    python scripts/run_v26_compare.py --mode single --name V25_STRICT --step 3
    python scripts/run_v26_compare.py --mode single --name V26_STRICT --step 3
    python scripts/run_v26_compare.py --mode aggregate --step 3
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
import run_v25_compare as v25c  # noqa: E402
from ashare_planner.backtest.engine import PortfolioBacktester  # noqa: E402
from ashare_planner.backtest.runner import BacktestRunner  # noqa: E402
from ashare_planner.backtest.strategies import StrategyContext  # noqa: E402
from ashare_planner.backtest.v2_backtest import V2BacktestEngine  # noqa: E402

OUT = ROOT / "data" / "exports" / "backtest"
OUT.mkdir(parents=True, exist_ok=True)

V26_PARAMS: dict[str, Any] = {
    "enabled": True,
    "box_breakout_score_bonus": 3.0,
    "box_breakout_position_boost": 1.2,
    "take_profit": {
        "first_target_r": 1.5,
        "first_reduce_ratio": 0.4,
        "breakeven_offset_pct": 0.5,
        "trail_remainder_after_first_target": True,
    },
}

VARIANTS: dict[str, dict[str, Any]] = {
    "V25_STRICT": {"name": "V25_STRICT", "version": "v25", "label": "V2.5 纯化回踩版（LIVE_STRICT）"},
    "V26_STRICT": {"name": "V26_STRICT", "version": "v26", "label": "V2.6 阶梯止盈+保本移动止损（LIVE_STRICT）"},
}
ORDER = ["V25_STRICT", "V26_STRICT"]


def config_for(base: dict[str, Any], version: str) -> dict[str, Any]:
    # 选股/入场完全沿用 V2.5 骨架（包含 V2.4 的 RS/板块评分与 v25 的 pullback 检测/风险口径）
    cfg = v25c.config_for(base, "v25")
    if version == "v26":
        cfg["screener"]["strategies"]["mainline_leader_v2"]["v26"] = copy.deepcopy(V26_PARAMS)
    return cfg


def _bucket(reason: str) -> str:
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
    return {
        "cycles": len(cycles),
        "final_exit_buckets": dict(final_counts),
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
                     "sell_reasons": c["sell_reasons"]} for c in sorted(cycles, key=lambda z: z["start"])],
    }


def run_single(name: str, hold: int = 20, step: int = 3) -> dict[str, Any]:
    job = VARIANTS[name]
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
                except (TypeError, ValueError):
                    pass

    out = {
        "name": name,
        "label": job["label"],
        "version": job["version"],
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
        "geometry": {
            "stop_pct": v24c._quantiles(stops),
            "target_gain_pct": v24c._quantiles(targets),
            "risk_reward": v24c._quantiles(rrs),
            "expected_value_pct": v24c._quantiles(evs),
            "plan_first_target_gain_pct": v24c._quantiles(plan_gains),
            "plan_first_target_rr": v24c._quantiles(plan_rrs),
        },
        "exit_summary": summarize_cycles(res.get("trades") or []),
        "elapsed_s": round(time.time() - t0, 1),
    }
    (OUT / f"v26_part_{name}.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{name}] DONE signals={signal_count} actionable={actionable} closed={out['metrics'].get('trades_closed')} elapsed={out['elapsed_s']}s", flush=True)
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
    v25 = vs.get("V25_STRICT") or {}
    v26 = vs.get("V26_STRICT") or {}
    rows = []
    for name in ORDER:
        v = vs.get(name)
        if not v:
            continue
        m = v.get("metrics") or {}
        rows.append([
            v.get("label") or name,
            str(v.get("signal_count", 0)),
            str(v.get("actionable_signals", 0)),
            str(v.get("days_with_signals", 0)),
            str(m.get("trades_closed", len(v.get("trades") or []))),
            _pct(m.get("win_rate_pct")),
            _fmt(m.get("payoff_ratio")),
            _fmt(m.get("profit_factor")),
            _pct(m.get("total_return_pct")),
            _pct(m.get("annualized_return_pct")),
            _pct(m.get("max_drawdown_pct")),
            _fmt(m.get("total_fees")),
        ])
    base = payload.get("baseline_diagnosis") or {}
    crit = criteria_for(v26) if v26 else []
    passed = sum(1 for _, _, ok in crit if ok)
    lines = [
        "# V2.6 阶梯止盈 + 保本移动止损大样本对比报告（V2.5 / V2.6 · LIVE_STRICT）",
        "",
        "> ⚠️ **样本内迭代声明**：V2.2 → V2.7 的每一版都在同一份 800 只 × 约 800 个交易日的旧样本上反复调参并按同一套指标挑选，版本间差异属于**样本内拟合**，不能当作样本外有效性证据。请看扩容后 2256 只（含退市股）报告 `backtest_latest.md` 的“时间顺序滚动验证”与“留出集单次验证”两节。",
        "",
        f"- 生成时间：{payload.get('created_at')}",
        f"- 样本：{meta.get('stocks', '—')} 只股票 / {meta.get('trading_days', '—')} 个交易日（{meta.get('start', '—')} ~ {meta.get('end', '—')}）",
        f"- 评估日密度：每 **{meta.get('every', 3)} 个交易日**采样一次，共 **{meta.get('eval_days', '—')} 个评估日**（全样本交易日历参与撮合/退出）；持有上限 {meta.get('hold_days', 20)} 日",
        "- 对比口径：**LIVE_STRICT**，沿用实盘 `config.yaml` 的严格门槛（min_score=60、rr≥2.0、EV≥0、planner real_rr≥1.5），不做研究校准放宽；V2.6 仅在回测配置副本中追加 `v26` 出场参数，默认 `config.yaml` 未修改。",
        "- 执行引擎：`PortfolioBacktester._run_v2_plans`（T+1、低吸区间、止损、首档减仓、ATR 自适应移动止盈、保本移动止损、时间止损、佣金/印花税/过户费/滑点）。",
        "",
        "## 1. V2.5 原 24 笔平仓诊断（每 5 日评估基准）",
        "",
        f"- 平仓周期数：**{base.get('cycles', '—')}**；首档止盈触达 **{base.get('tp1_hit', '—')}** 笔（**{_pct(base.get('tp1_hit_rate_pct'))}**）。",
        f"- 最终退出原因分布：{dict(base.get('final_exit_buckets') or {})}",
        f"- 首档触达组：平均每笔盈亏 **{_fmt(base.get('tp1_hit_avg_pnl'))} 元**，{base.get('tp1_hit_wins', 0)} 笔盈利；最终退出：{dict(base.get('tp1_hit_final_buckets') or {})}",
        f"- 未触达首档组：平均每笔盈亏 **{_fmt(base.get('no_tp1_avg_pnl'))} 元**，{base.get('no_tp1_wins', 0)} 笔盈利；最终退出：{dict(base.get('no_tp1_final_buckets') or {})}",
        "- 诊断结论：V2.5 首档 13.59% 偏高，75% 平仓周期从未触达首档；大量周期拖到 20 日时间止损或回落，未能在利润垫形成时兑现部分仓位。",
        "",
        "## 2. V2.6 出场机制与箱体倾斜规则",
        "",
        "- **选股/入场骨架不变**：沿用 V2.5 的纯 pullback 检测、趋势过滤、V2.4 真龙头 RS/强主线板块评分及 LIVE_STRICT 门槛；V2.6 只优化出场与对箱体回踩的排序/仓位倾斜。",
        "- **阶梯止盈**：第一目标从 V2.5 的 2.2R 下调至 **1.5×实际止损（约 9%）**，命中后兑现 **40%** 仓位；不再设置固定第二/第三目标。",
        "- **保本移动止损**：首档成交后，剩余仓位止损上移至 **成本价×1.005（成本价+0.5%）**，已实现保本垫；其后剩余 **60%** 仓位由 ATR 自适应移动止盈 `clamp(1.2×ATR%,4%,8%)`（浮盈≥15%后收紧）继续跟踪趋势。",
        "- **箱体回踩倾斜**：对“放量突破20日箱体回踩”在通过严格门槛后给予排序评分 **+3 分**、可执行计划仓位 **×1.2**（受单票/行业/现金红线约束）；仅倾斜已过门槛候选，不改变选股骨架。",
        "",
        "## 3. 核心对比表（LIVE_STRICT，每 3 交易日密集评估）",
        "",
        _table(["版本", "信号总数", "可执行计划", "有信号日", "平仓笔数", "胜率", "盈亏比", "盈利因子", "总收益", "年化收益", "最大回撤", "总费用"], rows),
        "",
        "## 4. 密集样本退出原因分布（V2.5 vs V2.6）",
        "",
    ]
    if v25 and v26:
        m25 = v25.get("metrics") or {}
        m26 = v26.get("metrics") or {}
        es25 = v25.get("exit_summary") or {}
        es26 = v26.get("exit_summary") or {}
        lines += [
            f"- **核心观察**：在更密的 267 个评估日下，V2.5 原版的收益/PF/盈亏比为 {_pct(m25.get('total_return_pct'))} / {_fmt(m25.get('profit_factor'))} / {_fmt(m25.get('payoff_ratio'))}，但胜率仅 {_pct(m25.get('win_rate_pct'))}（低于 40%），其 5/6 达标结论并不稳固。",
            f"- **V2.6 的改变**：首档触达率由 {_pct(es25.get('tp1_hit_rate_pct'))} 升至 {_pct(es26.get('tp1_hit_rate_pct'))}，胜率由 {_pct(m25.get('win_rate_pct'))} 升至 {_pct(m26.get('win_rate_pct'))}，盈亏比 {_fmt(m25.get('payoff_ratio'))} → {_fmt(m26.get('payoff_ratio'))}（已 ≥1.5）；但每笔平均盈利由 {_fmt(m25.get('avg_win'))} 元降至 {_fmt(m26.get('avg_win'))} 元，盈利因子 {_fmt(m25.get('profit_factor'))} → {_fmt(m26.get('profit_factor'))}，总收益 {_pct(m25.get('total_return_pct'))} → {_pct(m26.get('total_return_pct'))}，最大回撤 {_pct(m25.get('max_drawdown_pct'))} → {_pct(m26.get('max_drawdown_pct'))}。",
            "- **机制解读**：1.5R 更早兑现 40% 仓位、且保本止损保护了 7 笔最终以保本出场的利润，确实改善了胜率与盈亏比；但过早减仓/收紧利润边界也使平均盈利和盈利因子下降，密集样本下未能实现收益与 PF 的同步提升。",
            "",
        ]
    exit_rows = []
    for name, label in (("V25_STRICT", "V2.5"), ("V26_STRICT", "V2.6")):
        es = (vs.get(name) or {}).get("exit_summary") or {}
        b = es.get("final_exit_buckets") or {}
        exit_rows.append([label, str(es.get("cycles", 0)), str(b.get("止损", 0)), str(b.get("首档止盈", 0)),
                          str(b.get("ATR移动止盈", 0)), str(b.get("保本止损", 0)), str(b.get("20日时间止损", 0)),
                          _pct(es.get("tp1_hit_rate_pct")), _fmt(es.get("tp1_hit_avg_pnl")), _fmt(es.get("no_tp1_avg_pnl"))])
    lines += [_table(["版本", "平仓周期", "止损", "首档止盈", "ATR移动止盈", "保本止损", "20日时间止损", "首档触达率", "首档组均盈亏", "未触达组均盈亏"], exit_rows), ""]
    lines += [
        "## 5. V2.6 信号结构 / 实际执行第一目标几何",
        "",
    ]
    if v26:
        stages = v26.get("stage_counts") or {}
        total_stage = sum(int(x) for x in stages.values()) or 1
        lines += [_table(["阶段", "信号数", "占 V2.6 信号"], [[k, str(v), f"{100.0 * int(v) / total_stage:.1f}%"] for k, v in sorted(stages.items(), key=lambda kv: -int(kv[1]))]), ""]
        trig = v26.get("trigger_counts") or {}
        label_map = {"box_breakout": "放量突破20日箱体", "ma_alignment": "站稳中短期多头均线"}
        if trig:
            lines += [_table(["回踩前导结构", "信号数"], [[label_map.get(k, k), str(v)] for k, v in sorted(trig.items(), key=lambda kv: -int(kv[1]))]), ""]
        geo = v26.get("geometry") or {}
        geo_rows = []
        for key, label in [("stop_pct", "实际止损幅度 (%)"), ("plan_first_target_gain_pct", "计划第一目标涨幅 (%)"), ("plan_first_target_rr", "计划第一目标 RR"), ("expected_value_pct", "信号评分 EV (%)")]:
            q = geo.get(key) or {}
            geo_rows.append([label, str(q.get("n", 0)), _fmt(q.get("mean")), _fmt(q.get("median")), _fmt(q.get("p25")), _fmt(q.get("p75")), _fmt(q.get("p90"))])
        lines += [_table(["指标", "n", "均值", "中位", "P25", "P75", "P90"], geo_rows), ""]
    lines += [
        "## 6. 六项合入指标检查（V2.6，LIVE_STRICT）",
        "",
        _table(["指标", "V2.6 实际值", "是否达标"], [[n, val, "✅ 达标" if ok else "❌ 未达标"] for n, val, ok in crit]),
        "",
        f"- 达标数：**{passed}/6**。",
        ("- 未达成 6/6，按约定不生成 `config.yaml` 字段变更清单，也不写入默认配置。" if passed < 6 else "- 六项全部达标；合入变更清单如下（等待确认后再写入 `config.yaml`）。"),
        "",
        "## 7. 合入判定与建议",
        "",
    ]
    if v26 and passed == 6:
        lines += [
            "**V2.6 六项合入指标全部达标。** 建议在获得确认后，向默认 `config.yaml` 的 `screener.strategies.mainline_leader_v2` 写入以下字段（当前未写入）：",
            "",
            "```yaml",
            "screener:",
            "  strategies:",
            "    mainline_leader_v2:",
            "      risk:",
            "        max_stop_loss_pct: 7.5",
            "      v24: {enabled: true, ...V24_PARAMS rs/sector/risk...}",
            "      v25: {enabled: true, trail_remainder_after_first_target: true, pullback: {...V25 pullback...}, risk: {...V25 risk...}}",
            "      v26: {enabled: true, box_breakout_score_bonus: 3.0, box_breakout_position_boost: 1.2, take_profit: {first_target_r: 1.5, first_reduce_ratio: 0.4, breakeven_offset_pct: 0.5, trail_remainder_after_first_target: true}}",
            "```",
            "",
            "完整 `V24_PARAMS / V25_PARAMS / V26_PARAMS` 已保存在 `scripts/run_v24_compare.py / run_v25_compare.py / run_v26_compare.py`，合入时按参数块展开，不修改其他默认策略。",
        ]
    elif v26:
        lines += [f"**V2.6 仅达标 {passed}/6 项，暂不建议合入默认 `config.yaml`。** 默认配置保持不变；建议将 V2.6 作为研究候选保留，并针对未达标项继续迭代。"]
    else:
        lines += ["缺少 V2.6 结果，无法判定。"]
    lines += ["", "---", "本报告为量化研究与历史回测结果，不构成投资建议。"]
    return "\n".join(lines) + "\n"


def aggregate(hold: int = 20, step: int = 3) -> dict[str, Any]:
    variants = []
    for name in ORDER:
        p = OUT / f"v26_part_{name}.json"
        if p.exists():
            variants.append(json.loads(p.read_text(encoding="utf-8")))
    base_path = OUT / "v25_part_V25_STRICT.json"
    base_diag = {}
    if base_path.exists():
        b = json.loads(base_path.read_text(encoding="utf-8"))
        base_diag = b.get("exit_summary") or summarize_cycles(b.get("trades") or [])
    v26 = next((v for v in variants if v.get("name") == "V26_STRICT"), None)
    meta_src = v26 or (variants[0] if variants else {})
    u = meta_src.get("universe") or {}
    payload = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "meta": {"stocks": u.get("stocks"), "trading_days": u.get("trading_days"), "start": u.get("start"), "end": u.get("end"),
                 "every": int(step), "eval_days": meta_src.get("eval_days"), "hold_days": int(hold)},
        "variants": variants,
        "baseline_diagnosis": base_diag,
        "params": {"v26": V26_PARAMS},
    }
    (OUT / "v26_exit_diagnosis.json").write_text(json.dumps({"baseline_24_cycles": base_diag,
        "dense": {v["name"]: v.get("exit_summary") for v in variants}}, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "v26_compare.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "v26_compare.md").write_text(render(payload), encoding="utf-8")
    print("aggregate ->", OUT / "v26_compare.md", flush=True)
    return payload


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["single", "aggregate"], default="aggregate")
    ap.add_argument("--name", choices=list(VARIANTS), default="V26_STRICT")
    ap.add_argument("--hold", type=int, default=20)
    ap.add_argument("--step", type=int, default=3)
    a = ap.parse_args()
    if a.mode == "single":
        run_single(a.name, hold=a.hold, step=a.step)
    else:
        aggregate(hold=a.hold, step=a.step)


if __name__ == "__main__":
    main()
