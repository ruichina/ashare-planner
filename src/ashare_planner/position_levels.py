"""持仓智能止损 / 止盈推荐引擎（纯函数，无 IO，便于测试）。

输入：一条真实持仓（cost_price / shares / last_price）+ 实时价 + 日K指标。
输出：按趋势阶段与浮盈档位给出的止损价、三档止盈价、分批比例、盈亏比、依据与风险。

设计原则（A 股 T+1，仅作研究参考，不构成投资建议）：
- 止损先看「趋势是否还成立」：深盈用移动止盈锁利，中盈抬到保本以上，浮亏用结构位；
- 止盈锚定前高 / ATR 倍数，给出三档分批价，而不是一个拍脑袋的数字；
- 每个价位都带 anchor（依据），缺失日K时退回保守比例并明确标注 data_ok=False。
"""

from __future__ import annotations

import math
from typing import Any

# 分批止盈比例（与 config.yaml 默认 +8% 减 30% / +15% 减 40% / +25% 清仓 30% 对齐）
REDUCE_RATIOS = (0.30, 0.40, 0.30)
# ATR 倍数：第一/第二/第三目标
TP_ATR_MULTIPLES = (1.5, 2.5, 4.0)
# 止损距离约束（占现价百分比）
MIN_STOP_DIST = 3.0
MAX_STOP_DIST = 12.0


def _round_price(value: float) -> float:
    """A 股价位保留两位小数（四舍五入到分）。"""
    return math.floor(float(value) * 100.0 + 0.5) / 100.0


def _f(value: Any) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _pct(a: float, b: float) -> float | None:
    if b is None or b <= 0 or a is None:
        return None
    return round((a / b - 1.0) * 100.0, 2)


def _r(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(float(value), digits)


def _indicators(ind: dict[str, Any] | None, price: float) -> dict[str, Any]:
    """规整日K指标；缺失时返回空值并在 data_ok 标注。"""
    ind = ind or {}
    out: dict[str, Any] = {}
    for k in ("ma5", "ma10", "ma20", "ma60", "atr", "high_5", "high_10", "high_20", "low_20", "high_60", "low_60", "volume_ratio"):
        out[k] = _f(ind.get(k))
    out["atr_pct"] = _r(out["atr"] / price * 100.0) if out["atr"] and price > 0 else None
    out["kline_date"] = str(ind.get("kline_date") or "")
    out["ret5"] = _f(ind.get("ret5"))
    out["ret20"] = _f(ind.get("ret20"))
    out["above_ma20"] = ind.get("above_ma20")
    out["ma_aligned"] = ind.get("ma_aligned")
    out["swing_pct"] = _f(ind.get("swing_pct"))
    # 数据完整度：至少要有 MA5/MA10/MA20 与 ATR
    out["data_ok"] = all(out.get(k) for k in ("ma5", "ma10", "ma20", "atr"))
    return out


def _trend_stage(price: float, ind: dict[str, Any]) -> tuple[str, str]:
    """趋势阶段：强势加速 / 上升趋势 / 高位震荡 / 走弱 / 数据不足。"""
    ma5, ma10, ma20 = ind.get("ma5"), ind.get("ma10"), ind.get("ma20")
    if not ind.get("data_ok"):
        return "unknown", "日K指标不足，无法判断趋势阶段"
    aligned = bool(ind.get("ma_aligned"))
    above20 = price > ma20
    atr_pct = ind.get("atr_pct") or 0.0
    ret20 = ind.get("ret20") or 0.0
    if above20 and aligned and atr_pct >= 5.0 and ret20 >= 30.0:
        return "accelerating", f"站上 MA20 且均线多头，但 20 日涨幅 {ret20:.1f}%、日均波动 {atr_pct:.1f}%，处于加速后的高波动阶段"
    if above20 and aligned:
        return "uptrend", "站上 MA20 且均线多头排列，上升趋势完好"
    if above20 and price > ma5:
        return "ranging", "在 MA20 上方但均线未完全多头排列，高位震荡"
    if not above20:
        return "weak", "已跌破 MA20，趋势走弱"
    return "neutral", "均线纠缠，方向待选择"


def _stop_loss(price: float, cost: float, pnl_pct: float, ind: dict[str, Any], stage: str) -> dict[str, Any]:
    """止损价：先定候选，再按浮盈档位收紧（只上移不下移），最后按 3%–12% 距离约束。"""
    atr = ind.get("atr") or 0.0
    ma5, ma10, ma20 = ind.get("ma5"), ind.get("ma10"), ind.get("ma20")
    high20 = ind.get("high_20")
    low20 = ind.get("low_20")
    rules: list[str] = []
    candidates: list[tuple[str, float]] = []
    if not ind.get("data_ok"):
        # 数据不足：退回成本比例止损
        candidates.append((f"成本 × 0.93（数据不足兜底）", cost * 0.93))
        rules.append("日K指标不足，止损按成本价下方 7% 的保守比例设置")
    else:
        # 1) 成本保护线：浮盈越大，止损越向「保本 + 锁定利润」靠
        if pnl_pct >= 25:
            # 加速段用 MA5 贴身跟踪，普通上升趋势用 MA10，走弱则退到成本线
            trail_name, trail_val = ("MA5", ma5) if stage == "accelerating" else (("MA10", ma10) if stage != "weak" else ("成本线", cost))
            anchor = max(cost, trail_val)
            candidates.append((f"浮盈≥25%：止损上移到 max(成本 {cost:.2f}, {trail_name} {trail_val:.2f}) 锁定利润", anchor))
            rules.append(f"浮盈已超 25%，止损不再看成本，而是跟随 {trail_name} 锁定大部分利润")
        elif pnl_pct >= 10:
            anchor = max(cost, ma10)
            candidates.append((f"浮盈≥10%：止损上移到 max(成本 {cost:.2f}, MA10 {ma10:.2f})", anchor))
            rules.append("浮盈已超 10%，止损上移到 MA10 与成本线孰高，保本之上再锁利润")
        elif pnl_pct >= 5:
            candidates.append((f"浮盈≥5%：止损上移到成本线 {cost:.2f}", cost))
            rules.append("浮盈已超 5%，止损上移到成本线，这笔交易不再亏本金")
        else:
            # 浮亏或小盈：用结构位（平台下沿 / 2×ATR / 成本×0.93 中取较高者，且不低于 3% 距离）
            struct: list[tuple[str, float]] = []
            if low20 and low20 < price:
                struct.append((f"20 日平台下沿 {low20:.2f} × 0.99", low20 * 0.99))
            if atr:
                struct.append((f"现价 − 2×ATR（ATR {atr:.2f}）", price - 2.0 * atr))
            struct.append((f"成本 × 0.93 = {cost * 0.93:.2f}", cost * 0.93))
            # 取结构位中较高者（更紧的保护），但若高于成本×0.93 会被止损过紧，交给下方约束
            best_anchor, best_val = max(struct, key=lambda x: x[1])
            candidates.append((best_anchor, best_val))
            rules.append("浮盈不足 5%，止损按结构位（平台下沿 / 2×ATR）与成本×0.93 中较紧者设置")
    # 2) 按浮盈档位收紧：取候选中的较高者（越赚越紧）
    anchor_text, stop = max(candidates, key=lambda x: x[1])
    # 3) 距离约束：止损必须在现价下方 3%–12% 之间
    lo, hi = price * (1 - MAX_STOP_DIST / 100.0), price * (1 - MIN_STOP_DIST / 100.0)
    clamped = False
    if stop > hi:
        stop = hi
        clamped = True
    elif stop < lo:
        stop = lo
        clamped = True
    if clamped:
        anchor_text += f"（按 3%–12% 波动区间约束到 {stop:.2f}）"
    stop = _round_price(stop)
    return {"price": stop, "anchor": anchor_text, "rules": rules, "distance_pct": _r((price - stop) / price * 100.0, 2)}


def _take_profit(price: float, cost: float, pnl_pct: float, ind: dict[str, Any], stage: str) -> dict[str, Any]:
    """三档止盈：压力位 + ATR 倍数，弱趋势更早落袋；每档给出减仓比例与依据。"""
    atr = ind.get("atr") or price * 0.03
    ma5, ma10, ma20 = ind.get("ma5"), ind.get("ma10"), ind.get("ma20")
    high5, high10, high20, high60 = (ind.get(k) for k in ("high_5", "high_10", "high_20", "high_60"))
    reasons: list[str] = []
    if not ind.get("data_ok"):
        raw = [(f"现价 × 1.08（数据不足兜底）", price * 1.08), (f"现价 × 1.15", price * 1.15), (f"现价 × 1.25", price * 1.25)]
        reasons.append("日K指标不足，止盈按现价 +8% / +15% / +25% 的保守比例给出")
    else:
        # 第一目标：最近的明确压力。优先前高（距现价 1%–12% 内），否则 1.5×ATR
        resistances: list[tuple[str, float]] = []
        for label, val in (("5 日高点", high5), ("10 日高点", high10), ("20 日平台高点", high20), ("60 日高点", high60)):
            if val and price * 1.01 <= val <= price * 1.12:
                resistances.append((f"{label} {val:.2f}", val))
        if resistances:
            tp1_anchor, tp1 = min(resistances, key=lambda x: x[1])
            reasons.append(f"第一目标取最近压力位（{tp1_anchor}），到这里先减仓三成落袋")
        else:
            tp1 = price + TP_ATR_MULTIPLES[0] * atr
            tp1_anchor = f"现价 + 1.5×ATR（{atr:.2f}）"
            reasons.append(f"上方 12% 内没有明确前高压力，第一目标按 1.5×ATR 量度涨幅 {tp1:.2f}")
        # 第二目标：2.5×ATR 或 前高上方一档
        tp2_atr = price + TP_ATR_MULTIPLES[1] * atr
        tp2 = max(tp2_atr, tp1 + 0.8 * atr)
        tp2_anchor = f"现价 + 2.5×ATR（{atr:.2f}）" if tp2 == tp2_atr else f"第一目标上方 0.8×ATR"
        # 第三目标：4×ATR（强趋势可延伸到 5×ATR），并保证逐档递增
        mult3 = 5.0 if stage in ("accelerating", "uptrend") and pnl_pct >= 20 else TP_ATR_MULTIPLES[2]
        tp3 = max(price + mult3 * atr, tp2 + 0.8 * atr)
        tp3_anchor = f"现价 + {mult3:g}×ATR（{atr:.2f}）"
        if stage in ("weak", "neutral"):
            # 走弱时不要奢望太高：以均线反抽为上限
            caps = [v for v in (ma5, ma10, ma20) if v and v > price]
            if caps:
                cap = min(caps)
                if tp1 > cap:
                    tp1, tp1_anchor = cap, f"反抽最近的均线压力 {cap:.2f}"
                if tp2 > cap * 1.04:
                    tp2, tp2_anchor = cap * 1.04, "均线压力上方 4%（弱趋势不恋战）"
                if tp3 > cap * 1.08:
                    tp3, tp3_anchor = cap * 1.08, "均线压力上方 8%（弱趋势上限）"
            reasons.append("趋势走弱：止盈改为反抽均线压力位分批出，不等待新高")
        if tp1 <= price:
            tp1 = price + 1.0 * atr
            tp1_anchor = "现价 + 1×ATR（保底）"
        tp2 = max(tp2, tp1 + 0.3 * atr)
        tp3 = max(tp3, tp2 + 0.3 * atr)
        raw = [(tp1_anchor, tp1), (tp2_anchor, tp2), (tp3_anchor, tp3)]
    targets: list[dict[str, Any]] = []
    for i, ((anchor_text, val), ratio) in enumerate(zip(raw, REDUCE_RATIOS)):
        p = _round_price(val)
        targets.append({
            "batch": i + 1, "label": ("第一目标", "第二目标", "第三目标")[i], "price": p,
            "gain_pct": _r((p / price - 1.0) * 100.0, 2), "gain_from_cost_pct": _r((p / cost - 1.0) * 100.0, 2) if cost > 0 else None,
            "anchor": anchor_text, "reduce_ratio": ratio, "reduce_label": f"减仓 {int(ratio * 100)}%",
        })
    return {"targets": targets, "rules": reasons}


def recommend_levels(position: dict[str, Any], price: float | None = None, indicators: dict[str, Any] | None = None,
                     quote: dict[str, Any] | None = None) -> dict[str, Any]:
    """为一条真实持仓生成智能止损/止盈建议。

    position: 真实持仓视图（cost_price / shares / last_price / stop_loss / take_profit / name / code）。
    price: 实时价（缺省用 position.last_price 或 cost_price）。
    indicators: 日K指标（来自 compute_v2_frame 的末行字段）。
    """
    pos = position or {}
    quote = quote or {}
    cost = _f(pos.get("cost_price")) or 0.0
    shares = int(_f(pos.get("shares")) or 0)
    px = _f(price) or _f(pos.get("last_price")) or cost
    price_source = "实时行情" if _f(price) else "台账现价"
    if px <= 0:
        return {"ok": False, "code": pos.get("code"), "name": pos.get("name"), "error": "缺少有效现价，无法计算止损止盈"}
    ind = _indicators(indicators, px)
    pnl_pct = (px / cost - 1.0) * 100.0 if cost > 0 else 0.0
    pnl_amt = (px - cost) * shares if cost > 0 else 0.0
    stage, stage_text = _trend_stage(px, ind)
    stop = _stop_loss(px, cost, pnl_pct, ind, stage)
    take = _take_profit(px, cost, pnl_pct, ind, stage)
    targets = take["targets"]
    tp1 = targets[0]["price"]
    risk_per_share = px - stop["price"]
    rr = _r((tp1 - px) / risk_per_share, 2) if risk_per_share > 0 else None
    rr2 = _r((targets[1]["price"] - px) / risk_per_share, 2) if risk_per_share > 0 else None
    # 建议动作
    if pnl_pct >= 10:
        action = "移动止盈 · 持有为主"
    elif pnl_pct >= 5:
        action = "保本持有 · 到目标分批止盈"
    elif pnl_pct >= 0:
        action = "持有观察 · 跌破止损离场"
    elif pnl_pct > -5:
        action = "观察 · 不加仓摊薄"
    else:
        action = "浮亏偏大 · 反弹减仓 / 破位止损"
    reasons = [stage_text, *stop["rules"], *take["rules"]]
    if ind.get("data_ok"):
        reasons.append(
            f"指标：MA5 {ind['ma5']:.2f} / MA10 {ind['ma10']:.2f} / MA20 {ind['ma20']:.2f} / MA60 {(_f(ind.get('ma60')) or 0):.2f}；"
            f"ATR {ind['atr']:.2f}（{ind['atr_pct']:.1f}%）；5/10/20 日高点 {(_f(ind.get('high_5')) or 0):.2f} / {(_f(ind.get('high_10')) or 0):.2f} / {(_f(ind.get('high_20')) or 0):.2f}"
        )
    risks: list[str] = []
    if stage == "accelerating":
        risks.append("短期涨幅大、波动率高，止盈后若继续放量上攻不要追回；止损被触发要执行，不因「还会涨」而扛单")
    if pnl_pct >= 10:
        risks.append(f"当前浮盈 {pnl_pct:+.2f}%，止损上移后若被扫出局只是少赚，不伤本金；不要把盈利单做成亏损单")
    if pnl_pct < 0:
        risks.append(f"当前浮亏 {pnl_pct:+.2f}%，不要用补仓摊薄成本代替止损纪律")
    risks.append("止损止盈为规则化研究参考，不构成投资建议；A 股 T+1，当日买入不可卖出；不自动下单")
    return {
        "ok": True, "id": pos.get("id"), "code": pos.get("code"), "name": pos.get("name"),
        "cost_price": _r(cost, 4), "shares": shares, "price": _r(px, 4), "price_source": price_source,
        "change_pct": _r(_f(quote.get("change_pct")), 2), "quote_source": quote.get("source"),
        "pnl_pct": _r(pnl_pct, 2), "pnl_amt": _r(pnl_amt, 2),
        "stage": stage, "stage_text": stage_text, "action": action,
        "stop_loss": stop["price"], "stop_distance_pct": stop["distance_pct"], "stop_anchor": stop["anchor"],
        "stop_gap_pct": _r((stop["price"] / px - 1.0) * 100.0, 2), "stop_gap_from_cost_pct": _r((stop["price"] / cost - 1.0) * 100.0, 2) if cost > 0 else None,
        "take_profit_targets": targets,
        "risk_reward_ratio": rr, "risk_reward_to_tp2": rr2,
        "max_loss_amount": _r((px - stop["price"]) * shares, 2),
        "locked_profit_at_stop": _r((stop["price"] - cost) * shares, 2) if cost > 0 else None,
        "current_saved": {"stop_loss": pos.get("stop_loss"), "take_profit": pos.get("take_profit")},
        "suggested": {"stop_loss": stop["price"], "take_profit": tp1},
        "indicators": {k: _r(v, 3) if isinstance(v, float) else v for k, v in ind.items()},
        "reasons": reasons, "risks": risks,
        "data_ok": bool(ind.get("data_ok")), "kline_date": ind.get("kline_date"),
    }
