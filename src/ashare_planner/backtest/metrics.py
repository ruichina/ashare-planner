"""回测绩效指标：胜率、盈亏比、盈利因子、最大回撤、年化、持有期收益、评分分组收益、显著性检验。"""

from __future__ import annotations

import math
from typing import Any

import pandas as pd


def round_trip_pnls(trades: list[dict[str, Any]]) -> list[float]:
    """按“一次建仓 → 全部卖完”的持仓回合汇总净盈亏（FIFO 把分批卖出归并到同一回合）。

    回测里的 sell 腿可能是同一笔持仓的分批止盈/止损，把每条卖出腿当独立交易会系统性美化胜率：
    盈利腿常是分批小赚，亏损腿是止损一次大亏。这里把同一回合的卖出盈亏相加。
    """
    shares: dict[str, int] = {}
    pnl: dict[str, float] = {}
    closed: list[float] = []
    for t in trades:
        code = t.get("code")
        side = t.get("side")
        qty = int(t.get("shares") or 0)
        if side == "buy":
            if shares.get(code, 0) <= 0:
                shares[code] = 0
                pnl[code] = 0.0
            shares[code] = shares.get(code, 0) + qty
        elif side == "sell":
            shares[code] = shares.get(code, 0) - qty
            pnl[code] = pnl.get(code, 0.0) + float(t.get("pnl") or 0.0)
            if shares.get(code, 0) <= 0:
                closed.append(pnl.pop(code, 0.0))
                shares[code] = 0
    return closed


def compute_metrics(trades: list[dict[str, Any]], equity: list[dict[str, Any]]) -> dict[str, Any]:
    """根据成交记录与权益曲线计算核心绩效指标。

    口径：胜率 / 盈亏比 / 盈利因子以“持仓回合”为单位（round-trip）；单条卖出腿的旧口径保留在
    leg_* 字段中，仅作归因参考，不得作为策略验收指标。
    """
    sells = [t for t in trades if t.get("side") == "sell"]
    leg_wins = [t for t in sells if t.get("pnl", 0.0) > 0]
    leg_losses = [t for t in sells if t.get("pnl", 0.0) <= 0]
    leg_gross_profit = sum(t["pnl"] for t in leg_wins)
    leg_gross_loss = abs(sum(t["pnl"] for t in leg_losses))
    leg_win_rate = len(leg_wins) / len(sells) if sells else None
    # ---- 持仓回合口径 ----
    trips = round_trip_pnls(trades)
    wins = [p for p in trips if p > 0]
    losses = [p for p in trips if p <= 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    avg_win = gross_profit / len(wins) if wins else None
    avg_loss = -gross_loss / len(losses) if losses else None
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (None if not wins else float("inf"))
    win_rate = len(wins) / len(trips) if trips else None
    # 最大回撤（权益曲线）
    peak = -float("inf"); max_dd = 0.0; dd_start = dd_end = None; peak_date = None; worst = None
    for p in equity:
        eq = float(p["equity"])
        if eq > peak:
            peak = eq; peak_date = p["date"]
        dd = (peak - eq) / peak * 100.0 if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd; dd_start = peak_date; dd_end = p["date"]; worst = (peak, eq)
    final_eq = float(equity[-1]["equity"]) if equity else None
    initial = float(equity[0]["equity"]) if equity else None
    total_ret = ((final_eq / initial - 1.0) * 100.0) if final_eq is not None and initial else None
    # 年化（按交易日 250）
    annual = None
    if equity and initial and final_eq and len(equity) > 1:
        years = max(1e-9, (len(equity) - 1) / 250.0)
        try:
            annual = ((final_eq / initial) ** (1.0 / years) - 1.0) * 100.0 if final_eq > 0 else -100.0
        except OverflowError:
            annual = None
    return {
        # 持仓回合口径（验收用）
        "trades_closed": len(trips), "wins": len(wins), "losses": len(losses),
        "win_rate_pct": round(win_rate * 100.0, 2) if win_rate is not None else None,
        "avg_win": round(avg_win, 2) if avg_win is not None else None,
        "avg_loss": round(avg_loss, 2) if avg_loss is not None else None,
        "payoff_ratio": round(avg_win / abs(avg_loss), 2) if (avg_win and avg_loss) else None,
        "profit_factor": round(profit_factor, 2) if profit_factor not in (None, float("inf")) else ("inf" if profit_factor == float("inf") else None),
        "gross_profit": round(gross_profit, 2), "gross_loss": round(-gross_loss, 2),
        # 单条卖出腿口径（仅归因参考）
        "legs_closed": len(sells), "leg_wins": len(leg_wins), "leg_losses": len(leg_losses),
        "leg_win_rate_pct": round(leg_win_rate * 100.0, 2) if leg_win_rate is not None else None,
        "leg_avg_win": round(leg_gross_profit / len(leg_wins), 2) if leg_wins else None,
        "leg_avg_loss": round(-leg_gross_loss / len(leg_losses), 2) if leg_losses else None,
        "leg_gross_profit": round(leg_gross_profit, 2), "leg_gross_loss": round(-leg_gross_loss, 2),
        "total_fees": round(sum(float(t.get("fee", 0.0)) for t in trades), 2),
        "final_equity": round(final_eq, 2) if final_eq is not None else None,
        "total_return_pct": round(total_ret, 2) if total_ret is not None else None,
        "annualized_return_pct": round(annual, 2) if annual is not None else None,
        "max_drawdown_pct": round(max_dd, 2), "max_drawdown_peak": worst[0] if worst else None, "max_drawdown_trough": worst[1] if worst else None,
        "drawdown_period": [dd_start, dd_end] if dd_start else None,
        "turnover_days": len(equity),
    }


def forward_returns_stats(records: list[dict[str, Any]], horizons: tuple[int, ...] = (5, 10, 20)) -> dict[str, Any]:
    """信号前向收益统计（按 fwd{horizon} 字段），返回每档的样本数、均值、中位数、胜率、t 值。"""
    out: dict[str, Any] = {}
    for h in horizons:
        vals = [float(r[f"fwd{h}"]) for r in records if r.get(f"fwd{h}") is not None]
        if not vals:
            out[f"{h}d"] = {"n": 0}
            continue
        n = len(vals)
        mean = sum(vals) / n
        var = sum((v - mean) ** 2 for v in vals) / (n - 1) if n > 1 else 0.0
        std = math.sqrt(var)
        t_stat = mean / (std / math.sqrt(n)) if std > 0 and n > 1 else None
        sv = sorted(vals)
        median = sv[n // 2] if n % 2 else (sv[n // 2 - 1] + sv[n // 2]) / 2
        excess_vals = [float(r[f"excess{h}"]) for r in records if r.get(f"fwd{h}") is not None and r.get(f"excess{h}") is not None]
        out[f"{h}d"] = {"n": n, "mean_pct": round(mean, 3), "median_pct": round(median, 3), "std_pct": round(std, 3),
                        "win_rate_pct": round(sum(1 for v in vals if v > 0) / n * 100.0, 2), "t_stat": round(t_stat, 2) if t_stat is not None else None,
                        # 超额只统计基准可得且非空的样本；基准缺失返回 None，不再用绝对收益冒充
                        "excess_n": len(excess_vals),
                        "mean_excess_vs_benchmark_pct": round(sum(excess_vals) / len(excess_vals), 3) if excess_vals else None}
    return out


def score_bucket_stats(records: list[dict[str, Any]], buckets: list[tuple[float, float, str]] | None = None, horizons: tuple[int, ...] = (5, 10, 20)) -> dict[str, Any]:
    """评分分组收益：回答“80分以上是否显著优于70分以下”。"""
    buckets = buckets or [(80.0, 999.0, ">=80"), (70.0, 80.0, "70-80"), (60.0, 70.0, "60-70"), (0.0, 60.0, "<60")]
    out: dict[str, Any] = {}
    for lo, hi, label in buckets:
        sub = [r for r in records if r.get("score") is not None and lo <= float(r["score"]) < hi]
        out[label] = {"n": len(sub), **forward_returns_stats(sub, horizons)}
    return out
