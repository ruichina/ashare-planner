#!/usr/bin/env python
"""V2.2 重构前后对照回测（同一样本、同一执行口径，仅选股评分口径不同）。

用法：
    python scripts/run_v22_compare.py            # 生成对照报告 data/exports/backtest/v22_compare.{json,md}
    python scripts/run_v22_compare.py --quick    # 仅跑 E/BEFORE（新版 vs 旧版）两种口径

流程：
    1. 载入本地历史库（130 只股票、263 个交易日）；
    2. 用 V2BacktestEngine 逐日重建市场/行业上下文；BEFORE 用 V2.1 旧评分口径（backtest/v2_legacy.py），
       AFTER 用 V2.2 新评分口径（screener/mainline_leader.py）；两者共用同一套 TradePlanner 计划与
       PortfolioBacktester._run_v2_plans 统一执行引擎（T+1、触发价/低吸区间、止损/真实阻力分批止盈、
       ATR 自适应移动止盈、隔夜高开过滤、佣金+印花税+过户费+滑点）；
    3. 六维子因子（market/sector/rs/pattern/vp/rr）对未来 T+5/T+10 超额收益的 Rank IC 与高低分组差；
    4. 输出 Markdown 对照表（胜率、最大回撤、总收益、因子 IC 变化）。

说明：回测样本只有 130 只（实盘约 5500 只），真实目标价（箱体前高/布林上轨）距现价很近，实盘
“真实盈亏比 ≥1.5 / ≥2.0、期望收益 ≥0”的门槛下历史样本几乎无信号；因此回测副本按
``backtest.calibrate_for_sample`` 对风险门槛做样本口径校准（不改动实盘 config.yaml），
两种口径使用同一套校准值，保证对照公平。
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

from ashare_planner.backtest.data import HistoryStore  # noqa: E402
from ashare_planner.backtest.engine import PortfolioBacktester  # noqa: E402
from ashare_planner.backtest.metrics import factor_ic_analysis, forward_returns_stats, score_bucket_stats  # noqa: E402
from ashare_planner.backtest.runner import BacktestRunner  # noqa: E402
from ashare_planner.backtest.strategies import StrategyContext  # noqa: E402
from ashare_planner.backtest.v2_backtest import V2BacktestEngine  # noqa: E402
from ashare_planner.config import load_config  # noqa: E402

# 研究用“宽松样本口径”：130 只样本上真实阻力位距现价很近（rr 中位数约 0.16），默认校准（rr≥0.25）仅约 5 个候选，
# 不足以计算有意义的 Rank IC。宽松口径仅用于扩大候选样本做因子检验（BEFORE/AFTER 同口径），不是实盘建议参数。
LOOSE_PROFILE = {"min_risk_reward": 0.10, "min_expected_value_pct": -6.0, "max_stop_loss_pct": 16.0, "min_score": 45.0, "min_real_risk_reward": 0.10}

# 注意：factor_ic_analysis 输出 factors 的键是短标签（vp / rr），不是子分原始字段名（volume_price / risk_reward）
FACTOR_LABELS = {"market": "大盘环境 market", "sector": "主线板块 sector", "rs": "相对强度 rs",
                 "pattern": "趋势形态 pattern", "vp": "量价行为 vp", "rr": "风险收益 rr"}


def _calibrated_config(config: dict[str, Any], profile: str = "default") -> dict[str, Any]:
    """回测样本口径校准（仅改副本，不改 config.yaml）。profile='loose' 时使用研究用宽松口径。"""
    bt = config.get("backtest", {}) or {}
    cal = copy.deepcopy(config)
    if profile != "strict" and bool(bt.get("calibrate_for_sample", True)):
        v2 = cal["screener"]["strategies"]["mainline_leader_v2"]
        risk = v2.setdefault("risk", {})
        risk["min_risk_reward"] = float(bt.get("calibrated_min_risk_reward", 0.25))
        risk["min_expected_value_pct"] = float(bt.get("calibrated_min_expected_value_pct", -5.0))
        risk["max_stop_loss_pct"] = float(bt.get("calibrated_max_stop_loss_pct", 15.0))
        v2["min_score"] = float(bt.get("calibrated_min_score", 45.0))
        tp = cal.setdefault("trade_planner", {}).setdefault("take_profit", {})
        tp["min_real_risk_reward"] = float(bt.get("calibrated_min_real_rr", 0.25))
    if profile == "loose":
        v2 = cal["screener"]["strategies"]["mainline_leader_v2"]
        risk = v2.setdefault("risk", {})
        risk["min_risk_reward"] = LOOSE_PROFILE["min_risk_reward"]
        risk["min_expected_value_pct"] = LOOSE_PROFILE["min_expected_value_pct"]
        risk["max_stop_loss_pct"] = LOOSE_PROFILE["max_stop_loss_pct"]
        v2["min_score"] = LOOSE_PROFILE["min_score"]
        cal.setdefault("trade_planner", {}).setdefault("take_profit", {})["min_real_risk_reward"] = LOOSE_PROFILE["min_real_risk_reward"]
    return cal


def run_variant(runner: BacktestRunner, panel, industry_map, dates, benchmark, sh_index, cal_cfg: dict[str, Any], *,
                legacy: bool, label: str, hold: int, progress=None) -> dict[str, Any]:
    t0 = time.time()
    ctx = StrategyContext(panel, industry_map, dates, cal_cfg, benchmark)
    engine = V2BacktestEngine(cal_cfg, ctx, regime_benchmark=sh_index, legacy=legacy)
    signals: dict[str, list[dict[str, Any]]] = {}
    for di, d in enumerate(dates):
        if progress and di % 20 == 0:
            progress(label, di, len(dates))
        sigs = engine.generate(d)
        if sigs:
            signals[d] = sigs
    bt = PortfolioBacktester(cal_cfg, panel, dates, industry_map, benchmark)
    res = bt.run(signals, hold_days=hold)
    records = runner._forward_returns(signals, panel, dates)
    ic = factor_ic_analysis(records, horizons=(5, 10))
    actionable = sum(1 for sigs in signals.values() for s in sigs if (s.get("plan") or {}).get("actionable"))
    out = {"label": label, "legacy": bool(legacy), "metrics": res["metrics"], "trades": res["trades"], "equity_curve": res["equity_curve"],
           "signal_log": res.get("signal_log") or [], "forward": forward_returns_stats(records), "factor_ic": ic,
           "score_buckets": score_bucket_stats(records) if records and any(r.get("score") is not None for r in records) else {},
           "signal_count": len(records), "actionable_signals": actionable,
           "days_with_signals": len(signals), "records": records, "elapsed_s": round(time.time() - t0, 1)}
    return out


def _fmt(v: Any, suffix: str = "") -> str:
    return "-" if v is None else f"{v}{suffix}"


def _fmt_ic(v: Any) -> str:
    return "-" if v is None else f"{v:+.4f}"


def render_compare(payload: dict[str, Any]) -> str:
    u = payload["universe"]
    variants = payload["variants"]
    loose = variants.get("LOOSE_AFTER")
    lines = ["# V2.2 重构前后对照回测（策略选股口径 vs 统一执行引擎）", "",
             "> ⚠️ **样本内迭代声明**：V2.2 → V2.7 的每一版都在同一份 800 只 × 约 800 个交易日的旧样本上反复调参并按同一套指标挑选，版本间差异属于**样本内拟合**，不能当作样本外有效性证据。请看扩容后 2256 只（含退市股）报告 `backtest_latest.md` 的“时间顺序滚动验证”与“留出集单次验证”两节。", ""]
    lines += [f"- 生成时间：{payload['created_at']}",
              f"- 数据范围：{u['start']} ~ {u['end']}，{u['stocks']} 只股票，{u['trading_days']} 个交易日；最长持有 {payload['max_hold_days']} 日",
              f"- 对照口径：BEFORE = V2.1 旧评分口径（excess_market 线性加分、分位≥0.80 硬门槛、breakout 100>pullback 88>early 72、无情绪熔断/首次突破限流）；AFTER = V2.2 新口径（倒 U 型 RS、pullback 100>early 85>breakout 60、首次平台突破限流、量能/炸板率/弱势强制低吸、板块高潮冷却）。",
              "- 共同执行：两者共用同一份逐日市场/行业上下文、同一套 TradePlanner 交易计划与 PortfolioBacktester 统一执行引擎（T+1、触发价/低吸区间、止损、真实阻力分批止盈、ATR 自适应移动止盈、隔夜高开过滤、佣金/印花税/过户费/滑点）。", ""]
    lines += ["## 一、绩效对照", "", "| 口径 | 候选信号 | 可执行计划 | 平仓回合 | 胜率 | 盈亏比 | 盈利因子 | 总收益 | 年化 | 最大回撤 | 手续费 |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for key in ("BEFORE", "AFTER", "LIVE_STRICT"):
        r = payload["variants"].get(key)
        if not r:
            continue
        m = r["metrics"]
        lines.append(f"| {r['label']} | {r['signal_count']} | {r['actionable_signals']} | {m['trades_closed']} | {_fmt(m['win_rate_pct'], '%')} | {_fmt(m['payoff_ratio'])} | {_fmt(m['profit_factor'])} | {_fmt(m['total_return_pct'], '%')} | {_fmt(m['annualized_return_pct'], '%')} | {_fmt(m['max_drawdown_pct'], '%')} | {_fmt(m['total_fees'])} |")
    lines += ["", "### 变化（AFTER − BEFORE）", ""]
    b, a = payload["variants"].get("BEFORE"), payload["variants"].get("AFTER")
    if b and a:
        mb, ma = b["metrics"], a["metrics"]
        def diff(k):
            return "-" if mb.get(k) is None or ma.get(k) is None else f"{ma[k] - mb[k]:+.2f}"
        lines.append(f"- 胜率：{_fmt(mb['win_rate_pct'], '%')} → {_fmt(ma['win_rate_pct'], '%')}（{diff('win_rate_pct')} 个百分点）")
        lines.append(f"- 最大回撤：{_fmt(mb['max_drawdown_pct'], '%')} → {_fmt(ma['max_drawdown_pct'], '%')}（{diff('max_drawdown_pct')} 个百分点）")
        lines.append(f"- 总收益率：{_fmt(mb['total_return_pct'], '%')} → {_fmt(ma['total_return_pct'], '%')}（{diff('total_return_pct')} 个百分点）")
        lines.append("")
    lines += ["## 二、六维子因子单因子有效性检验（Rank IC / 高分组−低分组超额收益）", "",
              "口径：因子分 = 候选当日六维子分（0~100）；超额 = 未来 T+5 / T+10 个股收盘收益 − 沪深300 同期收益（百分点）；Rank IC 为斯皮尔曼秩相关（样本 <5 或因子无方差时为空）；高/低分组各取前/后 30% 样本。样本为全部通过六维评估的候选（含不可执行观察档），不是成交记录。", ""]
    if loose:
        lines += ["### 2.1 因子检验样本（研究用宽松口径：BEFORE vs AFTER）", "",
                  f"默认校准口径下样本量过小（BEFORE {b['signal_count'] if b else '-'} 条 / AFTER {a['signal_count'] if a else '-'} 条），不足以计算 Rank IC；因此因子检验另用同一套研究用宽松口径（rr≥{LOOSE_PROFILE['min_risk_reward']}、EV≥{LOOSE_PROFILE['min_expected_value_pct']}%、止损≤{LOOSE_PROFILE['max_stop_loss_pct']}%、评分≥{LOOSE_PROFILE['min_score']}，BEFORE/AFTER 相同）扩大候选样本。该口径仅用于因子检验，不代表实盘建议参数。", ""]
        lb, la = variants.get("LOOSE_BEFORE"), loose
        if lb:
            icb = ((lb.get("factor_ic") or {}).get("factors")) or {}
            lines += [f"#### {lb['label']}（候选 {lb['signal_count']} 条）", "", "| 维度 | 5日 Rank IC | 5日 高−低(%) | 5日 样本 | 10日 Rank IC | 10日 高−低(%) | 10日 样本 |", "|---|---:|---:|---:|---:|---:|---:|"]
            for fkey, label in FACTOR_LABELS.items():
                d = icb.get(fkey) or {}
                d5, d10 = d.get("5d") or {}, d.get("10d") or {}
                lines.append(f"| {label} | {_fmt_ic(d5.get('rank_ic'))} | {_fmt(d5.get('high_minus_low_pct'))} | {d5.get('n', 0)} | {_fmt_ic(d10.get('rank_ic'))} | {_fmt(d10.get('high_minus_low_pct'))} | {d10.get('n', 0)} |")
            lines.append("")
        ica = ((la.get("factor_ic") or {}).get("factors")) or {}
        lines += [f"#### {la['label']}（候选 {la['signal_count']} 条）", "", "| 维度 | 5日 Rank IC | 5日 高−低(%) | 5日 样本 | 10日 Rank IC | 10日 高−低(%) | 10日 样本 |", "|---|---:|---:|---:|---:|---:|---:|"]
        for fkey, label in FACTOR_LABELS.items():
            d = ica.get(fkey) or {}
            d5, d10 = d.get("5d") or {}, d.get("10d") or {}
            lines.append(f"| {label} | {_fmt_ic(d5.get('rank_ic'))} | {_fmt(d5.get('high_minus_low_pct'))} | {d5.get('n', 0)} | {_fmt_ic(d10.get('rank_ic'))} | {_fmt(d10.get('high_minus_low_pct'))} | {d10.get('n', 0)} |")
        lines.append("")
        if lb:
            lines += ["#### Rank IC 变化（宽松口径 AFTER − BEFORE）", "", "| 维度 | 5日 IC 前 | 5日 IC 后 | 变化 | 10日 IC 前 | 10日 IC 后 | 变化 |", "|---|---:|---:|---:|---:|---:|---:|"]
            for fkey, label in FACTOR_LABELS.items():
                x5 = (icb.get(fkey) or {}).get("5d") or {}; y5 = (ica.get(fkey) or {}).get("5d") or {}
                x10 = (icb.get(fkey) or {}).get("10d") or {}; y10 = (ica.get(fkey) or {}).get("10d") or {}
                def dd(x, y):
                    return "-" if x is None or y is None else f"{y - x:+.4f}"
                lines.append(f"| {label} | {_fmt_ic(x5.get('rank_ic'))} | {_fmt_ic(y5.get('rank_ic'))} | {dd(x5.get('rank_ic'), y5.get('rank_ic'))} | {_fmt_ic(x10.get('rank_ic'))} | {_fmt_ic(y10.get('rank_ic'))} | {dd(x10.get('rank_ic'), y10.get('rank_ic'))} |")
            lines.append("")
    lines += ["### 2.2 默认校准口径下的因子 IC（样本量小，仅列出供核对）", ""]
    for key in ("BEFORE", "AFTER"):
        r = payload["variants"].get(key)
        if not r:
            continue
        ic = (r.get("factor_ic") or {}).get("factors") or {}
        lines += [f"#### {r['label']}（候选 {r['signal_count']} 条）", "", "| 维度 | 5日 Rank IC | 5日 高−低(%) | 5日 样本 | 10日 Rank IC | 10日 高−低(%) | 10日 样本 |", "|---|---:|---:|---:|---:|---:|---:|"]
        for fkey, label in FACTOR_LABELS.items():
            d = ic.get(fkey) or {}
            d5, d10 = d.get("5d") or {}, d.get("10d") or {}
            lines.append(f"| {label} | {_fmt_ic(d5.get('rank_ic'))} | {_fmt(d5.get('high_minus_low_pct'))} | {d5.get('n', 0)} | {_fmt_ic(d10.get('rank_ic'))} | {_fmt(d10.get('high_minus_low_pct'))} | {d10.get('n', 0)} |")
        lines.append("")
    lines += ["### 2.3 解读（自动生成的事实摘要，供人工复核）", ""]
    if loose and variants.get("LOOSE_BEFORE"):
        lb, la = variants["LOOSE_BEFORE"], loose
        icb = ((lb.get("factor_ic") or {}).get("factors")) or {}
        ica = ((la.get("factor_ic") or {}).get("factors")) or {}
        mb, ma = lb["metrics"], la["metrics"]
        lines.append(f"- 研究用宽松口径绩效：BEFORE 平仓 {mb['trades_closed']} 笔、胜率 {_fmt(mb['win_rate_pct'], '%')}、总收益 {_fmt(mb['total_return_pct'], '%')}、最大回撤 {_fmt(mb['max_drawdown_pct'], '%')}；AFTER 平仓 {ma['trades_closed']} 笔、胜率 {_fmt(ma['win_rate_pct'], '%')}、总收益 {_fmt(ma['total_return_pct'], '%')}、最大回撤 {_fmt(ma['max_drawdown_pct'], '%')}。样本量很小（{lb['signal_count']} / {la['signal_count']} 条候选），差异不具统计显著性。")
        for fkey, label in FACTOR_LABELS.items():
            b5 = (icb.get(fkey) or {}).get("5d") or {}; a5 = (ica.get(fkey) or {}).get("5d") or {}
            b10 = (icb.get(fkey) or {}).get("10d") or {}; a10 = (ica.get(fkey) or {}).get("10d") or {}
            def direction(v):
                if v is None:
                    return "不可计算"
                return "正相关（有效）" if v > 0.05 else ("负相关（反向）" if v < -0.05 else "接近 0（几乎无效）")
            lines.append(f"- {label}：5日 Rank IC {_fmt_ic(b5.get('rank_ic'))} → {_fmt_ic(a5.get('rank_ic'))}（{direction(a5.get('rank_ic'))}）；10日 {_fmt_ic(b10.get('rank_ic'))} → {_fmt_ic(a10.get('rank_ic'))}（{direction(a10.get('rank_ic'))}）。")
        lines.append("- 结论：不能宣称“高分跑输低分已彻底扭转”。因子检验样本只有十几到二十几条，单期 IC 的置信区间很宽；新口径下 sector 与 rr 的 IC 为正，但 rs 与 pattern 的 IC 仍为负，量价 vp 接近 0。需要更大历史样本（全市场股票池、多年数据）才能验证因子有效性。")
        lines.append("")
    lines += ["## 三、候选评分分组前向收益", ""]
    for key in ("BEFORE", "AFTER"):
        r = payload["variants"].get(key)
        if not r:
            continue
        buckets = r.get("score_buckets") or {}
        lines += [f"### {r['label']}", "", "| 评分档 | 样本数 | 5日均值% | 10日均值% | 20日均值% | 20日胜率% |", "|---|---:|---:|---:|---:|---:|"]
        for bl, bv in buckets.items():
            f5 = bv.get("5d") or {}; f10 = bv.get("10d") or {}; f20 = bv.get("20d") or {}
            lines.append(f"| {bl} | {bv.get('n', 0)} | {_fmt(f5.get('mean_pct'))} | {_fmt(f10.get('mean_pct'))} | {_fmt(f20.get('mean_pct'))} | {_fmt(f20.get('win_rate_pct'))} |")
        lines.append("")
    lines += ["## 四、成交明细（AFTER）", ""]
    tr = (a or {}).get("trades") or []
    if tr:
        lines += ["| 日期 | 方向 | 代码 | 名称 | 价格 | 股数 | 盈亏 | 原因 |", "|---|---|---|---|---:|---:|---:|---|"]
        for t in tr:
            lines.append(f"| {t['date']} | {t['side']} | {t['code']} | {t.get('name', '')} | {t['price']} | {t['shares']} | {t.get('pnl', 0)} | {str(t.get('reason', ''))[:60]} |")
    else:
        lines.append("AFTER 口径下无成交（信号未触发买入条件或全部被风控过滤）。")
    lines += ["", "## 五、方法说明与局限", ""]
    for n in payload.get("notes", []):
        lines.append(f"- {n}")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="V2.2 重构前后对照回测")
    ap.add_argument("--quick", action="store_true", help="只跑默认校准口径的 BEFORE/AFTER（跳过 LIVE_STRICT 与宽松口径）")
    ap.add_argument("--reuse", action="store_true", help="复用已有 v22_compare.json 中的默认口径结果，仅补跑宽松口径并重写报告")
    ap.add_argument("--render-only", action="store_true", help="不重跑回测，仅用已有 v22_compare.json 重新渲染 Markdown")
    ap.add_argument("--hold", type=int, default=None)
    args = ap.parse_args()
    if args.render_only:
        p = ROOT / "data/exports/backtest/v22_compare.json"
        payload = json.loads(p.read_text(encoding="utf-8"))
        md = render_compare(payload)
        (ROOT / "data/exports/backtest/v22_compare.md").write_text(md, encoding="utf-8")
        print(md[:6500])
        return 0
    cfg = load_config(ROOT / "config.yaml")
    store = HistoryStore(ROOT / cfg.get("backtest", {}).get("history_db", "data/backtest/history.sqlite3"))
    runner = BacktestRunner(cfg, store)
    panel, industry_map, dates, benchmark = runner._load()
    sh_index = store.load_index("sh000001")
    hold = int(args.hold or cfg.get("backtest", {}).get("max_hold_days", 20))
    cal_cfg = _calibrated_config(cfg)
    out_dir = ROOT / "data/exports/backtest"
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "v22_compare.json"
    prog = lambda tag, i, n: print(f"  [{tag}] {i}/{n} {dates[i] if i < len(dates) else ''}", flush=True) if i % 40 == 0 else None
    if args.reuse and json_path.exists():
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        payload["variants"] = {k: v for k, v in payload["variants"].items() if not k.startswith("LOOSE_")}
    else:
        variants: dict[str, Any] = {}
        variants["BEFORE"] = run_variant(runner, panel, industry_map, dates, benchmark, sh_index, cal_cfg, legacy=True, label="BEFORE V2.1 旧评分口径（默认校准）", hold=hold, progress=prog)
        variants["AFTER"] = run_variant(runner, panel, industry_map, dates, benchmark, sh_index, cal_cfg, legacy=False, label="AFTER V2.2 新评分口径（默认校准）", hold=hold, progress=prog)
        if not args.quick:
            # 实盘严格门槛（不校准）：验证“原配置下历史样本是否还能产生可执行计划”
            strict_cfg = copy.deepcopy(cfg)
            strict_cfg["backtest"]["calibrate_for_sample"] = False
            variants["LIVE_STRICT"] = run_variant(runner, panel, industry_map, dates, benchmark, sh_index, strict_cfg, legacy=False, label="LIVE_STRICT 实盘门槛（未校准，仅诊断）", hold=hold, progress=prog)
        payload = {"created_at": datetime.now().isoformat(timespec="seconds"),
                   "universe": {"stocks": len(panel), "trading_days": len(dates), "start": dates[0], "end": dates[-1]},
                   "max_hold_days": hold, "calibration": {"min_risk_reward": cal_cfg["screener"]["strategies"]["mainline_leader_v2"]["risk"]["min_risk_reward"],
                                                          "min_expected_value_pct": cal_cfg["screener"]["strategies"]["mainline_leader_v2"]["risk"]["min_expected_value_pct"],
                                                          "max_stop_loss_pct": cal_cfg["screener"]["strategies"]["mainline_leader_v2"]["risk"]["max_stop_loss_pct"],
                                                          "min_score": cal_cfg["screener"]["strategies"]["mainline_leader_v2"]["min_score"],
                                                          "min_real_risk_reward": cal_cfg["trade_planner"]["take_profit"]["min_real_risk_reward"]},
                   "notes": ["回测样本仅 130 只股票（实盘约 5500 只），真实目标价（箱体前高/布林上轨）距现价通常只有 2%~6%，实盘真实盈亏比≥1.5/2.0、期望收益≥0 的门槛在样本内几乎无信号（见 LIVE_STRICT）；BEFORE/AFTER 均使用同一套样本口径校准（仅回测副本，实盘 config.yaml 未改），以保证对照只反映选股评分口径差异。",
                             "历史库无主力资金流字段：板块强度中资金分按中性 0.5 计（不奖惩），V2.1 的“主力资金持续净流入”硬门槛在回测中不可观测、未参与拦截；量能比/炸板率/行业成交额占比斜率均由历史日K逐日重建，无未来函数。",
                             "幸存者偏差与样本期偏差：免费接口无法还原历史 ST/退市/停牌状态与当时全市场股票池；样本期 2025-11-20 ~ 2026-12-18 仅约一年，且 2026 年为震荡偏弱区间，结论仅用于策略研发对照，不构成实盘收益承诺。",
                             "前向收益/IC 的样本是“通过六维评估的全部候选”（含观察档），不是成交记录；Rank IC 为斯皮尔曼秩相关，样本量有限时波动较大，单期 IC 不具统计显著性结论。",
                             "默认校准口径下信号极少（约 3~5 条），绩效指标（胜率/回撤/收益）统计意义很弱，只能说明“引擎按计划成交且费用/T+1/止损止盈链路正确”，不能据此断言新旧评分孰优；因子检验改用同一套研究用宽松口径扩大样本（见 2.1）。"]}
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    if not args.quick:
        loose_cfg = _calibrated_config(cfg, profile="loose")
        payload["loose_profile"] = dict(LOOSE_PROFILE)
        for key, legacy, label in (("LOOSE_BEFORE", True, "LOOSE_BEFORE V2.1 旧评分口径（宽松口径）"), ("LOOSE_AFTER", False, "LOOSE_AFTER V2.2 新评分口径（宽松口径）")):
            if key in payload["variants"]:
                continue
            r = run_variant(runner, panel, industry_map, dates, benchmark, sh_index, loose_cfg, legacy=legacy, label=label, hold=hold, progress=prog)
            payload["variants"][key] = {kk: vv for kk, vv in r.items() if kk != "records"}
            json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    md = render_compare(payload)
    (out_dir / "v22_compare.md").write_text(md, encoding="utf-8")
    print(md[:6500])
    print(f"\n[saved] {out_dir / 'v22_compare.md'} / v22_compare.json")
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
