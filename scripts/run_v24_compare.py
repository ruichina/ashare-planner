#!/usr/bin/env python
"""V2.4 狙击方案：800 只大样本、每 5 交易日的 LIVE_STRICT 三代对比。

用法:
    python scripts/run_v24_compare.py --mode single --name V24_STRICT
    python scripts/run_v24_compare.py --mode aggregate

输出:
    data/exports/backtest/v24_part_{V22_STRICT,V23_STRICT,V24_STRICT}.json
    data/exports/backtest/v24_compare.json / v24_compare.md

口径:
- 与实盘 config.yaml 完全相同的 STRICT 门槛（min_score=60、rr>=2.0、EV>=0、planner real_rr>=1.5），
  不做任何研究校准放宽；V2.4 仅在自己配置副本中启用 v24 参数（并把止损硬门槛收紧到 5.5%）。
- 评估日 = 全部交易日中每 5 个交易日取 1 个（约 160 个）；交易撮合仍使用完整交易日历。
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import statistics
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
from ashare_planner.backtest.engine import PortfolioBacktester  # noqa: E402
from ashare_planner.backtest.runner import BacktestRunner  # noqa: E402
from ashare_planner.backtest.strategies import StrategyContext  # noqa: E402
from ashare_planner.backtest.v2_backtest import V2BacktestEngine  # noqa: E402

OUT = ROOT / "data" / "exports" / "backtest"
OUT.mkdir(parents=True, exist_ok=True)

# ============================================================================
# V2.4 狙击参数（只写入回测配置副本，不改 config.yaml）
# ============================================================================
V24_PARAMS: dict[str, Any] = {
    "enabled": True,
    "allowed_stages": ["pullback", "early"],
    "rs": {
        # 过滤掉 40%~60% 平庸跟风区间；60%~90% 线性，90%~100% 真龙头区间 92→100 正向
        "percentile_min": 0.60,
        "percentile_mid": 0.90,
        "excess_20_max_pct": 35.0,
        "excess_market_max_pct": 35.0,
        "market_sat_pct": 20.0,
        "sector_sat_pct": 12.0,
        "weights": {"percentile": 55.0, "excess_market": 30.0, "excess_sector": 15.0},
    },
    "sector": {
        "bonus_top_n": 3, "bonus_top_pts": 5.0,
        "bonus_second_n": 5, "bonus_second_pts": 2.5,
    },
    "risk": {
        "enabled": True,
        "atr_stop_k": 1.5,
        "support_buffer_pct": 1.5,
        "max_stop_pct": 5.5,
        "target_r_multiple": 2.0,
        "target_min_r": 2.0,
        "target_max_r": 2.5,
        "target_max_gain_pct": 15.0,
        "target_floor_pct": 4.0,
        "win_rate": 0.40,
        "score_rr_lo": 1.5,
        "score_rr_hi": 3.0,
    },
}

VARIANTS: dict[str, dict[str, Any]] = {
    "V22_STRICT": {"name": "V22_STRICT", "version": "v22", "label": "V2.2 当前（LIVE_STRICT）"},
    "V23_STRICT": {"name": "V23_STRICT", "version": "v23", "label": "V2.3 候选（LIVE_STRICT）"},
    "V24_STRICT": {"name": "V24_STRICT", "version": "v24", "label": "V2.4 狙击候选（LIVE_STRICT）"},
}
ORDER = ["V22_STRICT", "V23_STRICT", "V24_STRICT"]


def config_for(base: dict[str, Any], version: str) -> dict[str, Any]:
    """返回严格实盘口径配置副本；仅按版本启用对应研究/候选分支。"""
    cfg = copy.deepcopy(base)
    v2 = cfg["screener"]["strategies"]["mainline_leader_v2"]
    if version == "v23":
        v2["v23"] = copy.deepcopy(v23c.V23_PARAMS)
        for k, v in (v23c.V23_PARAMS.get("stage_weights") or {}).items():
            v2.setdefault("trend", {}).setdefault("stage_weights", {})[k] = float(v)
    elif version == "v24":
        v2["v24"] = copy.deepcopy(V24_PARAMS)
        # 候选方案自身的止损硬上限；不是放宽，是在严格实盘口径上的收紧
        v2.setdefault("risk", {})["max_stop_loss_pct"] = float(V24_PARAMS["risk"]["max_stop_pct"])
    return cfg


def _quantiles(vals: list[float]) -> dict[str, Any]:
    xs = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
    if not xs:
        return {"n": 0}
    xs_sorted = sorted(xs)

    def q(p: float) -> float:
        if len(xs_sorted) == 1:
            return xs_sorted[0]
        pos = (len(xs_sorted) - 1) * p
        lo = int(math.floor(pos))
        hi = int(math.ceil(pos))
        if lo == hi:
            return xs_sorted[lo]
        return xs_sorted[lo] + (xs_sorted[hi] - xs_sorted[lo]) * (pos - lo)

    return {
        "n": len(xs),
        "mean": round(statistics.fmean(xs), 3),
        "median": round(statistics.median(xs), 3),
        "p10": round(q(0.10), 3),
        "p25": round(q(0.25), 3),
        "p75": round(q(0.75), 3),
        "p90": round(q(0.90), 3),
    }


def run_single(name: str, hold: int = 20, step: int = 5) -> dict[str, Any]:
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
        if di % 20 == 0:
            print(f"[{name}] day {di + 1}/{len(eval_dates)} signals={sum(len(v) for v in signals.values())} elapsed={time.time() - t0:.0f}s", flush=True)

    bt = PortfolioBacktester(cfg, panel, dates, industry_map, benchmark)
    res = bt.run(signals, hold_days=hold)
    signal_count = sum(len(v) for v in signals.values())
    actionable = sum(1 for sigs in signals.values() for s in sigs if (s.get("plan") or {}).get("actionable"))

    stage_counter: Counter[str] = Counter()
    stops: list[float] = []
    targets: list[float] = []
    rrs: list[float] = []
    evs: list[float] = []
    for sigs in signals.values():
        for s in sigs:
            m = s.get("metrics") or s.get("m") or {}
            st = s.get("stage") or m.get("stage")
            if st:
                stage_counter[str(st)] += 1
            for key, bucket in (("stop_pct", stops), ("target_gain_pct", targets), ("risk_reward", rrs), ("expected_value_pct", evs)):
                val = m.get(key)
                if val is None:
                    val = s.get(key)
                try:
                    if val is not None and math.isfinite(float(val)):
                        bucket.append(float(val))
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
        "geometry": {
            "stop_pct": _quantiles(stops),
            "target_gain_pct": _quantiles(targets),
            "risk_reward": _quantiles(rrs),
            "expected_value_pct": _quantiles(evs),
        },
        "elapsed_s": round(time.time() - t0, 1),
    }
    (OUT / f"v24_part_{name}.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{name}] DONE signals={signal_count} actionable={actionable} trades={len(out['trades'])} elapsed={out['elapsed_s']}s", flush=True)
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


def _trades_rows(v: dict[str, Any]) -> list[list[str]]:
    m = v.get("metrics") or {}
    return [[
        str(v.get("label") or v.get("name")),
        str(v.get("signal_count", 0)),
        str(v.get("actionable_signals", 0)),
        str(v.get("days_with_signals", 0)),
        str(m.get("trades_closed", len(v.get("trades") or []))),
        _pct(m.get("win_rate_pct"), 2),
        _fmt(m.get("payoff_ratio"), 2),
        _fmt(m.get("profit_factor"), 2),
        _pct(m.get("total_return_pct"), 2),
        _pct(m.get("annualized_return_pct"), 2),
        _pct(m.get("max_drawdown_pct"), 2),
        _fmt(m.get("total_fees"), 2),
    ] for v in ORDER if v in VARIANTS and (OUT / f"v24_part_{v}.json").exists() for v in [json.loads((OUT / f"v24_part_{v}.json").read_text(encoding="utf-8"))]]


def _table(headers: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    lines += ["| " + " | ".join(str(c).replace("|", "\\|") for c in row) + " |" for row in rows]
    return "\n".join(lines)


def render(payload: dict[str, Any]) -> str:
    vs = {v["name"]: v for v in payload["variants"]}
    meta = payload.get("meta") or {}
    v24 = vs.get("V24_STRICT") or {}
    m24 = v24.get("metrics") or {}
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
    lines = [
        "# V2.4 狙击方案大样本对比报告（V2.2 / V2.3 / V2.4 · LIVE_STRICT）",
        "",
        "> ⚠️ **样本内迭代声明**：V2.2 → V2.7 的每一版都在同一份 800 只 × 约 800 个交易日的旧样本上反复调参并按同一套指标挑选，版本间差异属于**样本内拟合**，不能当作样本外有效性证据。请看扩容后 2256 只（含退市股）报告 `backtest_latest.md` 的“时间顺序滚动验证”与“留出集单次验证”两节。",
        "",
        f"- 生成时间：{payload.get('created_at')}",
        f"- 样本：{meta.get('stocks', '—')} 只股票 / {meta.get('trading_days', '—')} 个交易日（{meta.get('start', '—')} ~ {meta.get('end', '—')}）",
        f"- 评估日密度：每 {meta.get('every', 5)} 个交易日采样一次，共 **{meta.get('eval_days', '—')} 个评估日**（全样本交易日历参与撮合/退出）",
        "- 对比口径：**LIVE_STRICT**，沿用实盘 `config.yaml` 的原门槛，不做研究校准放宽；V2.4 仅在回测配置副本中启用 `v24` 参数，并把候选自身的止损硬上限设为 5.5%。默认 `config.yaml` 未修改。",
        "- 执行引擎：`PortfolioBacktester._run_v2_plans`（T+1、低吸区间/触发价、止损、三档止盈、ATR 自适应移动止盈、隔夜高开 >2.5% 作废 breakout 追高、时间止损、佣金/印花税/过户费/滑点）。",
        "",
        "## 1. 核心对比表（LIVE_STRICT）",
        "",
        _table(["版本", "信号总数", "可执行计划", "有信号日", "平仓笔数", "胜率", "盈亏比", "盈利因子", "总收益", "年化收益", "最大回撤", "总费用"], rows),
        "",
        "## 2. V2.4 核心选股与风控规则",
        "",
        "- **形态聚焦**：只允许 `pullback`（突破回踩）与 `early`（上涨初期）；`breakout`、`acceleration` 在 V2.4 全部剔除。",
        "- **过热禁追**：过滤 `excess_market >= 35%` 以及 20 日超额 `ret20 - 沪深300 ret20 >= 35%` 的极端过热股。",
        "- **RS 重构**：硬门槛 `leader_percentile >= 0.60`，过滤 40%~60% 平庸跟风区间；60%~90% 线性，90%~100% 真龙头区间 92→100 正向打分，取消 V2.2 的 85% 以上倒 U 扣分；权重：分位 55 / 相对沪深300超额 30 / 相对行业超额 15。",
        "- **板块重构**：强主线板块按当日涨幅、5 日涨幅、20 日相对强度、上涨占比与排名综合打分，排名前 3 额外 +5 分、前 5 +2.5 分，恢复对强主线板块的正激励。",
        "- **止损收紧**：`min(结构支撑位 × 0.985, 买入价 − 1.5×ATR)`，再强制 `stop_pct ≤ 5.5%`（超过 5.5% 的宽止损抬到 5.5% 上限）。",
        "- **目标平衡**：`2.0×实际止损幅度` 为量度目标；在 `2.0R~2.5R` 区间内选择最接近 2R 的真实技术压力位（最高目标涨幅 15%）；区间内没有真实压力位则使用 2R 量度目标，不再被距现价 2%~3% 的微弱最近阻力卡死。",
        "- **评分口径**：保留实盘 `min_score=60`、`rr>=2.0`、`EV>=0`、`plan real_rr>=1.5`；风险收益子分按 V2.4 的 5.5% 止损与新 2R 目标重新归一化。",
        "",
        "## 3. V2.4 信号结构（信号数量 / 止损-目标几何）",
        "",
    ]
    if v24:
        stages = v24.get("stage_counts") or {}
        total_stage = sum(int(x) for x in stages.values()) or 1
        stage_rows = [[k, str(v), f"{100.0 * int(v) / total_stage:.1f}%"] for k, v in sorted(stages.items(), key=lambda kv: -int(kv[1]))]
        lines += [_table(["阶段", "信号数", "占 V2.4 信号"], stage_rows), ""]
        geo = v24.get("geometry") or {}
        geo_rows = []
        for key, label in [("stop_pct", "实际止损幅度 stop_pct (%)"), ("target_gain_pct", "第一目标涨幅 target_gain_pct (%)"), ("risk_reward", "盈亏比 rr"), ("expected_value_pct", "期望收益 EV (%)")]:
            q = geo.get(key) or {}
            geo_rows.append([label, str(q.get("n", 0)), _fmt(q.get("mean")), _fmt(q.get("median")), _fmt(q.get("p25")), _fmt(q.get("p75")), _fmt(q.get("p90"))])
        lines += [_table(["指标", "n", "均值", "中位", "P25", "P75", "P90"], geo_rows), ""]
    else:
        lines += ["（缺少 V24_STRICT 结果文件）", ""]

    # 动态结论判定
    closed = int(m24.get("trades_closed") or len(v24.get("trades") or []))
    win = m24.get("win_rate_pct")
    payoff = m24.get("payoff_ratio")
    pf = m24.get("profit_factor")
    total_ret = m24.get("total_return_pct")
    dd = m24.get("max_drawdown_pct")
    checks = {
        "平仓样本数 ≥ 20 笔": closed >= 20,
        "总收益 > 0": (total_ret or 0) > 0,
        "盈利因子 > 1.2": (pf or 0) > 1.2,
        "盈亏比 ≥ 1.5": (payoff or 0) >= 1.5,
        "胜率 ≥ 40%": (win or 0) >= 40.0,
        "最大回撤 ≤ 10%": (dd is not None and float(dd) <= 10.0),
    }
    passed = sum(1 for ok in checks.values() if ok)
    verdict = "**达到可合入实盘候选标准**" if passed == len(checks) else "**未达到可合入实盘标准，不建议直接合入默认 config.yaml**"
    v22 = vs.get("V22_STRICT") or {}
    m22 = v22.get("metrics") or {}
    v23 = vs.get("V23_STRICT") or {}
    m23 = v23.get("metrics") or {}
    lines += [
        "## 4. 结论与合入判断",
        "",
        f"- V2.4（LIVE_STRICT，{v24.get('days_with_signals', '—')} 个有信号日）核心结果：信号总数 **{v24.get('signal_count', '—')}**，可执行 **{v24.get('actionable_signals', '—')}**，平仓 **{closed}** 笔，胜率 **{_pct(win)}**，盈亏比 **{_fmt(payoff)}**，盈利因子 **{_fmt(pf)}**，最大回撤 **{_pct(dd)}**，总收益 **{_pct(total_ret)}**。",
        f"- 与 V2.3 相比信号数变化：V2.3 {v23.get('signal_count', '—')} → V2.4 {v24.get('signal_count', '—')}；V2.4 确实收缩了信号，但胜率与盈亏比仍未显示出稳定正期望。",
        f"- 对照：V2.2 仅 {v22.get('signal_count', '—')} 条信号、{m22.get('trades_closed', 0)} 笔平仓，实盘门槛下仍几乎无样本；V2.3 为 {v23.get('signal_count', '—')} 条信号、{m23.get('trades_closed', 0)} 笔平仓，胜率 {_pct(m23.get('win_rate_pct'))}、盈亏比 {_fmt(m23.get('payoff_ratio'))}、盈利因子 {_fmt(m23.get('profit_factor'))}、总收益 {_pct(m23.get('total_return_pct'))}，也不足以支持稳健合入。",
        f"- 合入判定：{verdict}（满足 {passed}/{len(checks)} 项）。判定标准为硬性门槛：平仓样本 ≥20 笔、总收益 >0、盈利因子 >1.2、盈亏比 ≥1.5、胜率 ≥40%、最大回撤 ≤10%。",
        "- 判定明细：",
    ]
    lines += [f"  - {'✅' if ok else '❌'} {k}" for k, ok in checks.items()]
    lines += [
        "",
        "## 5. 说明",
        "",
        "- 本报告只做研究回测验证；V2.4 逻辑由 `v24.enabled` 显式开关控制，默认关闭；`config.yaml` 与实盘默认参数未被本脚本修改。",
        "- 结果受样本区间、单一市场周期、交易成本假设及 A 股 T+1/涨跌停约束影响；若结论为不建议合入，应继续做参数稳健性/样本外验证，而不是用放宽门槛换取信号数。",
    ]
    return "\n".join(lines) + "\n"


def aggregate() -> dict[str, Any]:
    variants = []
    for name in ORDER:
        p = OUT / f"v24_part_{name}.json"
        if p.exists():
            variants.append(json.loads(p.read_text(encoding="utf-8")))
    if not variants:
        raise SystemExit("没有找到任何 v24_part_*.json，请先分别运行 --mode single --name ...")
    base = variants[0]
    payload = {
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "meta": {**base.get("universe", {}), "eval_days": base.get("eval_days"), "every": base.get("every"), "hold_days": base.get("hold_days")},
        "variants": variants,
        "v24_params": V24_PARAMS,
    }
    (OUT / "v24_compare.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md = render(payload)
    (OUT / "v24_compare.md").write_text(md, encoding="utf-8")
    print(f"wrote {OUT / 'v24_compare.json'} and v24_compare.md")
    for v in variants:
        m = v.get("metrics") or {}
        print(f"{v['name']}: signals={v.get('signal_count')} actionable={v.get('actionable_signals')} closed={m.get('trades_closed')} win={m.get('win_rate_pct')} payoff={m.get('payoff_ratio')} pf={m.get('profit_factor')} ret={m.get('total_return_pct')} dd={m.get('max_drawdown_pct')}")
    return payload


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["single", "aggregate", "all"], default="aggregate")
    ap.add_argument("--name", choices=list(VARIANTS), default=None)
    ap.add_argument("--hold", type=int, default=20)
    ap.add_argument("--step", type=int, default=5)
    args = ap.parse_args()
    if args.mode == "single":
        if not args.name:
            ap.error("--mode single 需要 --name")
        run_single(args.name, hold=args.hold, step=args.step)
    elif args.mode == "all":
        for name in ORDER:
            run_single(name, hold=args.hold, step=args.step)
        aggregate()
    else:
        aggregate()


if __name__ == "__main__":
    main()
