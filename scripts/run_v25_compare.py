#!/usr/bin/env python
"""V2.5 纯化版：800只大样本、每5交易日、LIVE_STRICT 下 V2.3/V2.4/V2.5 对比。

用法:
    python scripts/run_v25_compare.py --mode single --name V25_STRICT
    python scripts/run_v25_compare.py --mode aggregate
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
from ashare_planner.backtest.engine import PortfolioBacktester  # noqa: E402
from ashare_planner.backtest.runner import BacktestRunner  # noqa: E402
from ashare_planner.backtest.strategies import StrategyContext  # noqa: E402
from ashare_planner.backtest.v2_backtest import V2BacktestEngine  # noqa: E402

OUT = ROOT / "data" / "exports" / "backtest"
OUT.mkdir(parents=True, exist_ok=True)

V25_PARAMS: dict[str, Any] = {
    "enabled": True,
    "trail_remainder_after_first_target": True,
    "pullback": {
        "lookback_days": 12,
        "box_days": 20,
        "box_max_range_pct": 25.0,
        "breakout_buffer_pct": 0.0,
        "breakout_volume_ratio_min": 1.3,
        "ma_align_days": 2,
        "support_tolerance_pct": 2.0,
        "shrink_volume_max": 1.0,
        "min_lower_shadow_ratio": 0.8,
    },
    "risk": {
        "enabled": True,
        "atr_stop_k": 1.8,
        "support_buffer_pct": 1.5,
        "max_stop_pct": 7.5,
        "target_r_multiple": 2.2,
        "target_floor_pct": 8.0,
        "win_rate": 0.40,
        "score_rr_lo": 1.5,
        "score_rr_hi": 3.0,
    },
}

VARIANTS: dict[str, dict[str, Any]] = {
    "V23_STRICT": {"name": "V23_STRICT", "version": "v23", "label": "V2.3 高盈亏比候选（LIVE_STRICT）"},
    "V24_STRICT": {"name": "V24_STRICT", "version": "v24", "label": "V2.4 狙击候选（LIVE_STRICT）"},
    "V25_STRICT": {"name": "V25_STRICT", "version": "v25", "label": "V2.5 纯化回踩版（LIVE_STRICT）"},
}
ORDER = ["V23_STRICT", "V24_STRICT", "V25_STRICT"]


def config_for(base: dict[str, Any], version: str) -> dict[str, Any]:
    if version in ("v23", "v24"):
        return v24c.config_for(base, version)
    cfg = copy.deepcopy(base)
    v2 = cfg["screener"]["strategies"]["mainline_leader_v2"]
    # V2.5 沿用 V2.4 的真龙头 RS/强主线板块评分（已在 V2.4 回测验证方向）
    v2["v24"] = copy.deepcopy(v24c.V24_PARAMS)
    v2["v25"] = copy.deepcopy(V25_PARAMS)
    v2.setdefault("risk", {})["max_stop_loss_pct"] = float(V25_PARAMS["risk"]["max_stop_pct"])
    return cfg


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
        },
        "elapsed_s": round(time.time() - t0, 1),
    }
    (OUT / f"v25_part_{name}.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{name}] DONE signals={signal_count} actionable={actionable} trades={len(out['trades'])} elapsed={out['elapsed_s']}s", flush=True)
    try:
        store.close()
    except Exception:  # noqa: BLE001
        pass
    return out


def _load_variant(name: str) -> dict[str, Any] | None:
    for fn in (f"v25_part_{name}.json", f"v24_part_{name}.json"):
        p = OUT / fn
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    return None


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
    v25 = vs.get("V25_STRICT") or {}
    crit = criteria_for(v25) if v25 else []
    passed = sum(1 for _, _, ok in crit if ok)
    lines = [
        "# V2.5 纯化回踩版大样本对比报告（V2.3 / V2.4 / V2.5 · LIVE_STRICT）",
        "",
        "> ⚠️ **样本内迭代声明**：V2.2 → V2.7 的每一版都在同一份 800 只 × 约 800 个交易日的旧样本上反复调参并按同一套指标挑选，版本间差异属于**样本内拟合**，不能当作样本外有效性证据。请看扩容后 2256 只（含退市股）报告 `backtest_latest.md` 的“时间顺序滚动验证”与“留出集单次验证”两节。",
        "",
        f"- 生成时间：{payload.get('created_at')}",
        f"- 样本：{meta.get('stocks', '—')} 只股票 / {meta.get('trading_days', '—')} 个交易日（{meta.get('start', '—')} ~ {meta.get('end', '—')}）",
        f"- 评估日密度：每 {meta.get('every', 5)} 个交易日采样一次，共 **{meta.get('eval_days', '—')} 个评估日**（全样本交易日历参与撮合/退出）；持有上限 {meta.get('hold_days', 20)} 日",
        "- 对比口径：**LIVE_STRICT**，沿用实盘 `config.yaml` 的严格门槛（min_score=60、rr≥2.0、EV≥0、planner real_rr≥1.5），不做研究校准放宽；V2.5 仅在回测配置副本中启用 `v25`，默认 `config.yaml` 未修改。",
        "- 执行引擎：`PortfolioBacktester._run_v2_plans`（T+1、低吸区间、止损、分批止盈、ATR 自适应移动止盈、时间止损、佣金/印花税/过户费/滑点）。",
        "- V2.3 / V2.4 对照沿用同数据集、同评估日、同引擎的 V2.4 密集测试原始结果文件（`v24_part_V23_STRICT.json` / `v24_part_V24_STRICT.json`）；V2.5 为本次新增实跑。",
        "",
        "## 1. 核心对比表（LIVE_STRICT）",
        "",
        _table(["版本", "信号总数", "可执行计划", "有信号日", "平仓笔数", "胜率", "盈亏比", "盈利因子", "总收益", "年化收益", "最大回撤", "总费用"], rows),
        "",
        "## 2. V2.5 纯化回踩规则",
        "",
        "- **只保留 pullback**：剔除 `early`、`breakout`、`acceleration`；先通过原有趋势过滤（收盘>MA20/MA60、均线多头排列等）后，仅 `pullback` 可进入评分。",
        "- **放宽回踩识别**：近 **12 日**内满足以下任一条即视为有效前导结构：① 收盘放量突破前 20 日箱体（量比≥1.3，箱体振幅≤25%，允许 0% 突破缓冲）；② 连续 2 日站稳中短期多头均线（MA5≥MA10≥MA20 且收盘≥MA10）。随后要求：20 日均量比≤1.0（缩量）、收盘位于 MA10 或箱体突破位 ±2% 区间且当日最低回踩到该区间、同时收阳或下影线/实体≥0.8（止跌企稳）。",
        "- **止损**：`min(结构支撑位×0.985, 买入价−1.8×ATR)` 取更宽保护价，再仅施加 **7.5%** 绝对上限；取消 V2.4 的 5.5% 硬截断。",
        "- **止盈**：第一目标 = **2.2×实际止损幅度**（约 12%~15%）；首档只减 30% 仓位，不设固定第二/三止盈价，剩余 70% 交由 ATR 自适应移动止盈 `clamp(1.2×ATR%, 4%, 8%)`（浮盈≥15%后收紧）让强趋势充分奔跑。",
        "- **RS/板块**：沿用 V2.4 的真龙头 RS 与强主线板块评分；严格评分门槛与 planner 真实盈亏比门槛不变。",
        "",
        "## 3. V2.5 信号结构（信号数量 / 止损-目标几何）",
        "",
    ]
    if v25:
        stages = v25.get("stage_counts") or {}
        total_stage = sum(int(x) for x in stages.values()) or 1
        lines += [_table(["阶段", "信号数", "占 V2.5 信号"], [[k, str(v), f"{100.0 * int(v) / total_stage:.1f}%"] for k, v in sorted(stages.items(), key=lambda kv: -int(kv[1]))]), ""]
        trig = v25.get("trigger_counts") or {}
        label_map = {"box_breakout": "放量突破20日箱体", "ma_alignment": "站稳中短期多头均线"}
        if trig:
            lines += [_table(["回踩前导结构", "信号数"], [[label_map.get(k, k), str(v)] for k, v in sorted(trig.items(), key=lambda kv: -int(kv[1]))]), ""]
        geo = v25.get("geometry") or {}
        geo_rows = []
        for key, label in [("stop_pct", "实际止损幅度 stop_pct (%)"), ("target_gain_pct", "第一目标涨幅 target_gain_pct (%)"), ("risk_reward", "盈亏比 rr"), ("expected_value_pct", "期望收益 EV (%)")]:
            q = geo.get(key) or {}
            geo_rows.append([label, str(q.get("n", 0)), _fmt(q.get("mean")), _fmt(q.get("median")), _fmt(q.get("p25")), _fmt(q.get("p75")), _fmt(q.get("p90"))])
        lines += [_table(["指标", "n", "均值", "中位", "P25", "P75", "P90"], geo_rows), ""]
    else:
        lines += ["（缺少 V25_STRICT 结果文件）", ""]
    lines += [
        "## 4. 六项合入指标检查（V2.5，LIVE_STRICT）",
        "",
        _table(["指标", "V2.5 实际值", "是否达标"], [[n, val, "✅ 达标" if ok else "❌ 未达标"] for n, val, ok in crit]),
        "",
        f"- 达标数：**{passed}/6**。",
        "",
        "## 5. 结论与合入建议",
        "",
    ]
    if v25 and passed == 6:
        lines += ["**六项指标全部达标，可进入实盘合入评审。** 建议先在 `config.yaml` 中只开启 V2.5 候选分支并保留实盘严格门槛，实盘与回测共用 `PortfolioBacktester._run_v2_plans` 同一执行口径。"]
    else:
        lines += [f"**V2.5 仅达标 {passed}/6 项，暂不建议直接合入默认 `config.yaml`。** 建议将 V2.5 作为研究候选保留（关闭 `v25.enabled` 时默认行为不变），针对未达标项继续迭代样本与风控。" if v25 else "缺少 V25_STRICT 可执行结果，无法评估合入。"]
    lines += ["", "---", "本报告为量化研究与历史回测结果，不构成投资建议。"]
    return "\n".join(lines) + "\n"


def aggregate(hold: int = 20, step: int = 5) -> dict[str, Any]:
    variants = []
    for name in ORDER:
        v = _load_variant(name)
        if v:
            variants.append(v)
    v25 = next((v for v in variants if v.get("name") == "V25_STRICT"), None)
    meta_src = v25 or (variants[0] if variants else {})
    u = meta_src.get("universe") or {}
    payload = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "meta": {"stocks": u.get("stocks"), "trading_days": u.get("trading_days"), "start": u.get("start"), "end": u.get("end"),
                 "every": int(step), "eval_days": meta_src.get("eval_days"), "hold_days": int(hold)},
        "variants": variants,
        "params": V25_PARAMS,
    }
    (OUT / "v25_compare.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "v25_compare.md").write_text(render(payload), encoding="utf-8")
    print("aggregate ->", OUT / "v25_compare.md", flush=True)
    return payload


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["single", "aggregate"], default="aggregate")
    ap.add_argument("--name", choices=list(VARIANTS), default="V25_STRICT")
    ap.add_argument("--hold", type=int, default=20)
    ap.add_argument("--step", type=int, default=5)
    a = ap.parse_args()
    if a.mode == "single":
        run_single(a.name, hold=a.hold, step=a.step)
    else:
        aggregate(hold=a.hold, step=a.step)


if __name__ == "__main__":
    main()
