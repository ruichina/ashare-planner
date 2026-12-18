"""默认策略：量价齐升 + 趋势突破（第三步实现）。

筛选逻辑（阈值全部来自 config.yaml -> screener.strategies.volume_price_breakout）：
    1. 趋势：现价站稳 MA20 且偏离度 <= max_distance_from_ma20_pct；可选 MA5>=MA10>=MA20 多头排列；
            最近 min_days_above_ma20 日收盘均在 MA20 上方；可选站上 MA60
    2. 量价：当日上涨且在 [min_change_pct, max_change_pct]；量比（当日量/前5日均量）在 [volume_ratio_min, volume_ratio_max]；
            可选 require_volume_up（当日量 > 前一日量）
    3. 换手：turnover_rate 位于 [turnover_rate_min, turnover_rate_max]
    4. 板块：所属行业板块涨幅 >= min_sector_change_pct 或板块涨幅排名 <= max_sector_rank；
            可选要求板块主力净流入 > 0；东财深度数据缺失时按 allow_missing_data 降级（不视为满足，仅不阻断并标注）
    5. 流动性与市值：成交额 >= min_amount_yuan；流通市值 >= min_float_market_cap（max=0 表示不限）
    6. 综合评分 0-100：trend/volume_price/turnover/sector/liquidity 五维各 0-100 分加权归一，
       低于 min_score 剔除，按分数降序取前 max_candidates。

输入（evaluate 的 df）约定为“全市场初筛后的候选表”，每行至少包含：
    code, name, price, change_pct, volume, amount, turnover_rate, float_market_cap,
    ma5, ma10, ma20, ma60, volume_ratio, days_above_ma20, prev_volume, prev_close,
    sector_change_pct, sector_rank, sector_name, sector_net_inflow, sector_quality
（缺失列按 None 处理并相应降级或剔除）。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from .base import Strategy, strategy_config
from .indicators import DEFAULT_MA_PERIODS


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clamp01(x: float | None) -> float:
    if x is None:
        return 0.0
    return max(0.0, min(1.0, x))


def _score_linear(value: float | None, low: float, high: float) -> float:
    """value 在 [low, high] 区间内线性映射到 0-1；超出区间截断。"""
    if value is None or high <= low:
        return 0.0
    return _clamp01((value - low) / (high - low))


class VolumePriceBreakoutStrategy(Strategy):
    name = "volume_price_breakout"

    def prepare(self, df: pd.DataFrame, config: dict) -> pd.DataFrame:
        """将日K指标合并进全市场初筛表；已有指标行保持原值，缺失行由调用方（engine）补充。"""
        out = df.copy()
        for col in ("ma5", "ma10", "ma20", "ma60", "volume_ratio", "days_above_ma20"):
            if col not in out.columns:
                out[col] = None
        return out

    def evaluate(self, df: pd.DataFrame, config: dict) -> pd.DataFrame:
        """逐条规则过滤 + 五维评分；返回带 score/rating/reasons/metrics 的候选表。"""
        cfg = strategy_config(config, self.name)
        rows: list[dict[str, Any]] = []
        for record in df.to_dict("records"):
            result = self.evaluate_one(record, cfg)
            if result is not None:
                rows.append(result)
        columns = ["code", "name", "price", "change_pct", "score", "rating", "reasons", "metrics"]
        if not rows:
            return pd.DataFrame(columns=columns)
        out = pd.DataFrame(rows)
        sort_by = cfg.get("sort_by", "score")
        if sort_by in out.columns:
            out = out.sort_values(sort_by, ascending=False, kind="mergesort")
        else:
            out = out.sort_values("score", ascending=False, kind="mergesort")
        out = out.reset_index(drop=True)
        out.insert(0, "rank", range(1, len(out) + 1))
        limit = int(cfg.get("max_candidates", 20))
        return out.head(max(1, limit))

    def evaluate_one(self, r: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any] | None:
        """评估单只股票；不满足任一硬性条件返回 None。"""
        code = str(r.get("code", "")).zfill(6)
        name = str(r.get("name") or "").strip()
        price = _num(r.get("price"))
        change_pct = _num(r.get("change_pct"))
        volume = _num(r.get("volume"))
        amount = _num(r.get("amount"))
        turnover = _num(r.get("turnover_rate"))
        volume_ratio = _num(r.get("volume_ratio"))
        float_cap = _num(r.get("float_market_cap"))
        ma5, ma10, ma20, ma60 = (_num(r.get(k)) for k in ("ma5", "ma10", "ma20", "ma60"))
        prev_volume = _num(r.get("prev_volume"))
        prev_close = _num(r.get("prev_close"))
        days_above = _num(r.get("days_above_ma20"))
        reasons: list[str] = []
        warnings: list[str] = []

        # ---------- 硬性条件 ----------
        if price is None or price <= 0 or change_pct is None:
            return None
        if ma20 is None or ma20 <= 0 or ma5 is None or ma10 is None:
            return None  # 历史数据不足，无法判断趋势
        above_ma20_pct = (price / ma20 - 1.0) * 100.0
        if above_ma20_pct < float(cfg.get("min_above_ma20_pct", 0.0)):
            return None
        if above_ma20_pct > float(cfg.get("max_distance_from_ma20_pct", 15.0)):
            return None
        if cfg.get("require_ma_alignment", True) and not (ma5 >= ma10 >= ma20):
            return None
        if cfg.get("require_price_above_ma60", False):
            if ma60 is None or price < ma60:
                return None
        min_days = int(cfg.get("min_days_above_ma20", 0) or 0)
        if min_days > 0:
            if days_above is None or days_above < min_days:
                return None
        # 量价
        if cfg.get("require_price_up", True) and change_pct <= 0:
            return None
        if change_pct < float(cfg.get("min_change_pct", 0.0)) or change_pct > float(cfg.get("max_change_pct", 9.5)):
            return None
        if volume_ratio is None or volume_ratio < float(cfg.get("volume_ratio_min", 1.0)) or volume_ratio > float(cfg.get("volume_ratio_max", 999.0)):
            return None
        if cfg.get("require_volume_up", False):
            if prev_volume is None or volume is None or volume <= prev_volume:
                return None
        # 换手
        if turnover is None or turnover < float(cfg.get("turnover_rate_min", 0.0)) or turnover > float(cfg.get("turnover_rate_max", 100.0)):
            return None
        # 流动性/市值
        if amount is None or amount < float(cfg.get("min_amount_yuan", 0.0)):
            return None
        if float_cap is None or float_cap < float(cfg.get("min_float_market_cap", 0.0)):
            return None
        max_cap = float(cfg.get("max_float_market_cap", 0.0) or 0.0)
        if max_cap > 0 and float_cap > max_cap:
            return None

        # ---------- 板块效应（软降级） ----------
        sector_cfg = cfg.get("sector_effect") or {}
        sector_score = 0.5  # 板块未启用时给中性分
        sector_change = _num(r.get("sector_change_pct"))
        sector_rank = _num(r.get("sector_rank"))
        sector_name = str(r.get("sector_name") or "")
        sector_flow = _num(r.get("sector_net_inflow"))
        sector_quality = str(r.get("sector_quality") or ("ok" if sector_change is not None else "missing"))
        if sector_cfg.get("enabled", False):
            sector_score = 0.0
            if sector_change is None and sector_rank is None:
                if not sector_cfg.get("allow_missing_data", True):
                    return None
                warnings.append("板块深度数据缺失（降级放行，板块得分记 0）")
                sector_quality = "missing"
            else:
                min_sector_pct = float(sector_cfg.get("min_sector_change_pct", 0.0))
                max_rank = sector_cfg.get("max_sector_rank")
                rank_ok = max_rank is not None and sector_rank is not None and sector_rank <= float(max_rank)
                pct_ok = sector_change is not None and sector_change >= min_sector_pct
                if not (pct_ok or rank_ok):
                    return None
                # 新浪行业榜不提供行业资金流：sector_net_inflow 缺失时该项条件视为不满足并给出提示，
                # 不因数据源切换而误杀全部候选（require_sector_fund_inflow 默认 false）。
                if sector_cfg.get("require_sector_fund_inflow", False) and sector_flow is None:
                    warnings.append("所属行业资金流数据缺失（新浪行业榜不提供），require_sector_fund_inflow 条件按不满足处理")
                if sector_cfg.get("require_sector_fund_inflow", False) and not (sector_flow is not None and sector_flow > 0):
                    return None
                # 板块得分：涨幅越高/排名越靠前/主力净流入为正越高
                s_pct = _score_linear(sector_change, 0.0, 4.0) if sector_change is not None else 0.0
                s_rank = 1.0 - _clamp01((sector_rank - 1) / 30.0) if sector_rank is not None else 0.0
                s_flow = 1.0 if (sector_flow is not None and sector_flow > 0) else 0.0
                sector_score = 0.45 * s_pct + 0.35 * s_rank + 0.20 * s_flow
                reasons.append(f"板块效应：{sector_name or '所属板块'} 涨幅 {sector_change:+.2f}%" if sector_change is not None else f"板块效应：{sector_name} 排名居前")
        else:
            sector_score = 1.0
            sector_quality = "disabled"

        # ---------- 五维评分（各 0-1） ----------
        # 趋势：站上 MA20 幅度（适中最佳）、均线多头强度、连续站上天数
        t_above = _score_linear(above_ma20_pct, 0.0, 6.0)
        t_align = 1.0 if (ma5 >= ma10 >= ma20) else 0.0
        t_days = _score_linear(days_above, float(min_days), 10.0) if days_above is not None else 0.0
        t_ma60 = 1.0 if (ma60 is not None and price >= ma60) else 0.0
        trend = 0.45 * t_above + 0.25 * t_align + 0.15 * t_days + 0.15 * t_ma60
        # 量价：量比在 1.5-3 最佳，涨幅 2%-6% 最佳
        vr_min, vr_max = float(cfg.get("volume_ratio_min", 1.0)), float(cfg.get("volume_ratio_max", 5.0))
        vr_best = min(3.0, vr_min + (vr_max - vr_min) * 0.45)
        if volume_ratio <= vr_best:
            v_vr = _score_linear(volume_ratio, vr_min, vr_best)
        else:
            v_vr = 1.0 - 0.6 * _clamp01((volume_ratio - vr_best) / max(vr_max - vr_best, 1e-6))
        c_min, c_max = float(cfg.get("min_change_pct", 0.0)), float(cfg.get("max_change_pct", 9.5))
        c_best = min(6.0, c_min + (c_max - c_min) * 0.5)
        if change_pct <= c_best:
            v_chg = _score_linear(change_pct, c_min, c_best)
        else:
            v_chg = 1.0 - 0.7 * _clamp01((change_pct - c_best) / max(c_max - c_best, 1e-6))
        v_up = 1.0 if (prev_volume is not None and volume is not None and volume > prev_volume) else 0.4
        volume_price = 0.45 * v_vr + 0.40 * v_chg + 0.15 * v_up
        # 换手：区间内中性偏高最佳（5%-10%）
        t_min, t_max = float(cfg.get("turnover_rate_min", 0.0)), float(cfg.get("turnover_rate_max", 100.0))
        t_best = t_min + (t_max - t_min) * 0.35
        if turnover <= t_best:
            turnover_score = _score_linear(turnover, t_min, t_best)
        else:
            turnover_score = 1.0 - 0.6 * _clamp01((turnover - t_best) / max(t_max - t_best, 1e-6))
        # 流动性：成交额与流通市值（对数尺度，避免巨头通吃）
        import math

        liq_amount = _clamp01((math.log10(max(amount, 1.0)) - 8.0) / 1.5) if amount > 0 else 0.0
        liq_cap = _clamp01((math.log10(max(float_cap, 1.0)) - 9.0) / 2.0) if float_cap > 0 else 0.0
        liquidity = 0.6 * liq_amount + 0.4 * liq_cap

        weights = cfg.get("weights") or {"trend": 0.3, "volume_price": 0.3, "turnover": 0.15, "sector": 0.15, "liquidity": 0.1}
        w_sum = sum(float(weights.get(k, 0.0)) for k in ("trend", "volume_price", "turnover", "sector", "liquidity")) or 1.0
        score = 100.0 * (
            float(weights.get("trend", 0.0)) * trend
            + float(weights.get("volume_price", 0.0)) * volume_price
            + float(weights.get("turnover", 0.0)) * turnover_score
            + float(weights.get("sector", 0.0)) * sector_score
            + float(weights.get("liquidity", 0.0)) * liquidity
        ) / w_sum
        if score < float(cfg.get("min_score", 0.0)):
            return None

        # ---------- 命中原因 ----------
        reasons.insert(0, f"站稳MA20：现价{price:.2f} 高于MA20({ma20:.2f}) {above_ma20_pct:.2f}%")
        if ma5 >= ma10 >= ma20:
            reasons.append(f"均线多头排列：MA5 {ma5:.2f} >= MA10 {ma10:.2f} >= MA20 {ma20:.2f}")
        if days_above is not None:
            reasons.append(f"连续 {int(days_above)} 个交易日收盘站上 MA20")
        reasons.append(f"量价齐升：涨 {change_pct:.2f}%，量比 {volume_ratio:.2f}（当日量 {volume:.0f} 手 vs 前5日均量）")
        reasons.append(f"换手活跃：{turnover:.2f}%（区间 {t_min:g}%-{t_max:g}%）")
        reasons.append(f"流动性达标：成交额 {amount / 1e8:.2f} 亿，流通市值 {float_cap / 1e8:.1f} 亿")
        rating = "A" if score >= 80 else ("B" if score >= 70 else "C")
        metrics = {
            "price": price, "change_pct": change_pct, "volume": volume, "prev_volume": prev_volume, "amount": amount,
            "turnover_rate": turnover, "volume_ratio": volume_ratio, "float_market_cap": float_cap,
            "ma5": ma5, "ma10": ma10, "ma20": ma20, "ma60": ma60, "above_ma20_pct": round(above_ma20_pct, 4),
            "days_above_ma20": int(days_above) if days_above is not None else None, "prev_close": prev_close,
            "high_20": _num(r.get("high_20")), "low_20": _num(r.get("low_20")), "high_60": _num(r.get("high_60")),
            "low_60": _num(r.get("low_60")), "prev_high_20": _num(r.get("prev_high_20")),
            "sector_name": sector_name, "sector_change_pct": sector_change, "sector_rank": sector_rank,
            "sector_net_inflow": sector_flow, "sector_quality": sector_quality,
            "sub_scores": {
                "trend": round(trend * 100, 2), "volume_price": round(volume_price * 100, 2),
                "turnover": round(turnover_score * 100, 2), "sector": round(sector_score * 100, 2),
                "liquidity": round(liquidity * 100, 2),
            },
            "warnings": warnings,
        }
        return {
            "code": code, "name": name, "price": price, "change_pct": change_pct,
            "score": round(score, 2), "rating": rating, "reasons": reasons, "metrics": metrics,
        }

