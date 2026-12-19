"""重构前（V2.1）主线龙头 v2 评分的只读参照实现，仅用于回测“重构前后”对照。

从 git 基线（880b677）的 ``screener/mainline_leader.py::evaluate_one`` 原样抽出，不参与实盘选股：
- 相对强度：excess_market 线性加分 + 行业内分位 ≥0.80 硬门槛（追涨高标）；
- 形态：breakout 100 > pullback 88 > early 72；
- 板块：主力资金持续净流入硬门槛（在 ``LegacyV21Context`` 中模拟）；
- 风控：min_risk_reward / min_expected_value_pct / max_stop_loss_pct 硬门槛。

与新版共用同一份逐日市场/行业上下文、同一份 analyze_stock 指标与同一套交易计划/执行引擎，
从而把“选股评分口径”的差异从执行口径中隔离出来。
"""
from __future__ import annotations

from typing import Any

from ashare_planner.screener.mainline_leader import MainlineLeaderStrategy


class LegacyV21Strategy(MainlineLeaderStrategy):
    """V2.1 评分口径（重构前基线）。"""

    def evaluate_one(self, r: dict[str, Any], cfg: dict[str, Any], ctx: Any = None) -> dict[str, Any] | None:
        if ctx is None:
            return None
        mcfg = cfg.get("market", {}) or {}
        scfg = cfg.get("sector", {}) or {}
        rscfg = cfg.get("relative_strength", {}) or {}
        tcfg = cfg.get("trend", {}) or {}
        vcfg = cfg.get("volume_price", {}) or {}
        rkcfg = cfg.get("risk", {}) or {}
        hcfg = cfg.get("hard_filters", {}) or {}
        code = str(r.get("code", "")).zfill(6)
        name = str(r.get("name") or "").strip()
        reasons: list[str] = []
        warnings: list[str] = []
        if hcfg.get("require_fresh_quote", True):
            if r.get("stale") or str(r.get("snapshot_stale", "")).lower() == "true":
                return None
        if hcfg.get("require_uniform_adjust", True):
            if str(r.get("adjust", "") or "") not in ("qfq", "hfq"):
                return None
        price = r.get("price"); chg = r.get("change_pct"); amount = r.get("amount")
        turnover = r.get("turnover_rate"); float_cap = r.get("float_market_cap")
        if price is None or amount is None or turnover is None or float_cap is None:
            return None
        try:
            price, chg, amount, turnover, float_cap = float(price), float(chg), float(amount), float(turnover), float(float_cap)
        except (TypeError, ValueError):
            return None
        if amount < float(hcfg.get("min_amount_yuan", 1e8)) or float_cap < float(hcfg.get("min_float_market_cap", 2e9)):
            return None
        max_cap = float(hcfg.get("max_float_market_cap", 0.0) or 0.0)
        if max_cap > 0 and float_cap > max_cap:
            return None
        if turnover < float(hcfg.get("turnover_rate_min", 0.0)) or turnover > float(hcfg.get("turnover_rate_max", 100.0)):
            return None
        if chg > float(hcfg.get("max_change_pct", 9.8)):
            return None
        upper_ratio = float(r.get("upper_shadow_ratio") or 0.0)
        if chg > 3.0 and upper_ratio > float(hcfg.get("exclude_upper_shadow_pct", 4.5)):
            return None
        if not r.get("trend_ok", False):
            return None
        stage = str(r.get("stage") or "downtrend")
        stage_weight = float(r.get("stage_weight") or 0.0)
        if stage_weight <= 0.0:
            return None
        market = ctx.market or {}
        if mcfg.get("enabled", True):
            if not market.get("allow_long", False):
                return None
        market_score_100, market_reasons = self._score_market(ctx, mcfg)
        sw_name = str(r.get("sw_industry") or "")
        if not sw_name:
            return None
        status = ctx.sector_status(sw_name, scfg)
        if scfg.get("enabled", True):
            if status.get("quality") != "ok":
                if scfg.get("require_data", True):
                    return None
                warnings.append("板块数据缺失（降级，板块分记 0）")
            elif not status.get("is_mainline", False):
                return None
            # V2.1：主力资金持续净流入是硬门槛（去滞后化后取消）。
            # 回测历史库没有主力资金流字段（fund_positive_days=None 表示不可观测），此时不拦截并标注。
            fpd = status.get("fund_positive_days")
            if fpd is not None and int(fpd) < int(scfg.get("min_leader_persistence_days", 1)):
                return None
        # V2.1 板块强度：当日10% / 5日相对20% / 20日相对25% / 广度20% / 资金25%（回测无资金流，按中性 0.5 计）
        raw_ind = status.get("raw") or {}
        _zdf = float(raw_ind.get("zdf") or 0.0); _d5 = float(raw_ind.get("zdf_d5") or 0.0)
        _rs5 = float(raw_ind.get("rs_5d") or 0.0); _rs20 = float(raw_ind.get("rs_20d") or 0.0); _up = float(raw_ind.get("up_ratio") or 0.0)
        sector_score_100 = 100.0 * (0.10 * max(0.0, min(1.0, (_zdf + 1.0) / 3.0)) + 0.20 * max(0.0, min(1.0, (_rs5 + 3.0) / 6.0))
                                    + 0.25 * max(0.0, min(1.0, (_rs20 + 5.0) / 12.0)) + 0.20 * _up + 0.25 * 0.5)
        sector_reasons = list(status.get("reasons") or [])
        mkt_ret = ctx.market_returns or {}
        ret5, ret20, ret60 = float(r.get("ret5") or 0.0), float(r.get("ret20") or 0.0), float(r.get("ret60") or 0.0)
        w5, w20, w60 = float(rscfg.get("weight_5d", 0.2)), float(rscfg.get("weight_20d", 0.5)), float(rscfg.get("weight_60d", 0.3))
        excess_market = w5 * (ret5 - float(mkt_ret.get("ret5", 0.0))) + w20 * (ret20 - float(mkt_ret.get("ret20", 0.0))) + w60 * (ret60 - float(mkt_ret.get("ret60", 0.0)))
        sector_ret20 = float((status.get("raw") or {}).get("zdf_d20") or 0.0) if status.get("raw") else 0.0
        sector_ret5 = float((status.get("raw") or {}).get("zdf_d5") or 0.0) if status.get("raw") else 0.0
        excess_sector = 0.5 * (ret20 - sector_ret20) + 0.2 * (ret5 - sector_ret5) + 0.3 * (ret60 - float((status.get("raw") or {}).get("zdf_d60") or 0.0))
        leader_percentile = r.get("leader_percentile")
        if rscfg.get("enabled", True):
            if excess_market < float(rscfg.get("vs_market_min_excess_pct", 0.0)):
                return None
            if status.get("quality") == "ok" and excess_sector < float(rscfg.get("vs_sector_min_excess_pct", 0.0)):
                return None
            if leader_percentile is not None and float(leader_percentile) < float(rscfg.get("leader_rank_percentile_min", 0.80)):
                return None
        rs_score_100 = 0.0
        rs_score_100 += 45.0 * self._lin(excess_market, 0.0, 15.0)
        rs_score_100 += 35.0 * self._lin(excess_sector, 0.0, 15.0)
        rs_score_100 += 20.0 * (self._lin(leader_percentile, 0.5, 1.0) if leader_percentile is not None else 0.0)
        rs_score_100 = min(100.0, rs_score_100)
        reasons.append(f"龙头相对强度：相对沪深300加权超额 {excess_market:+.2f}%，相对行业超额 {excess_sector:+.2f}%，行业内强度分位 {float(leader_percentile):.0%}" if leader_percentile is not None else f"相对强度：相对沪深300加权超额 {excess_market:+.2f}%，相对行业超额 {excess_sector:+.2f}%（行业内排名缺失）")
        stage_scores = {"early": 72.0, "breakout": 100.0, "pullback": 88.0, "acceleration": 48.0}
        pattern_score_100 = stage_scores.get(stage, 0.0)
        if stage == "early":
            pattern_score_100 += 10.0 * self._lin(float(r.get("ma20_slope") or 0.0), 0.05, 0.4) + 8.0 * self._lin(float(r.get("days_above_ma20") or 0), 3, 12)
            reasons.append(f"趋势阶段：上涨初期（MA20 斜率 {float(r.get('ma20_slope') or 0):+.3f}%/日，MA60 斜率 {float(r.get('ma60_slope') or 0):+.3f}%/日，连续站上 MA20 {int(r.get('days_above_ma20') or 0)} 天）")
        elif stage == "breakout":
            bo = r.get("breakout") or {}
            if bo:
                reasons.append(f"主升浪突破：放量站上 {int(tcfg.get('breakout', {}).get('box_days', 20))} 日箱体压力 {bo.get('breakout_level')}，突破量比 {bo.get('breakout_volume_ratio')}")
            elif r.get("second_breakout"):
                reasons.append("二次突破：回踩确认后重新放量突破短期高点")
        elif stage == "pullback":
            pb = r.get("pullback") or {}
            pattern_score_100 += 5.0 * self._lin(1.0 - float(pb.get("shrink_volume_ratio") or 0.8), 0.0, 0.5)
            reasons.append(f"突破回踩：回踩支撑 {pb.get('support')} 缩量企稳（缩量比 {pb.get('shrink_volume_ratio')}，突破后第 {pb.get('days_ago')} 天）")
        pattern_score_100 = min(100.0, max(0.0, pattern_score_100))
        vr20 = float(r.get("volume_ratio_20") or 0.0)
        close_pos = float(r.get("close_position") or 0.5)
        lower_ratio = float(r.get("lower_shadow_ratio") or 0.0)
        dist_days = int(r.get("distribution_days") or 0)
        divergence = bool(r.get("divergence"))
        vp = 0.0
        vp += 35.0 * (self._lin(vr20, float(vcfg.get("volume_ratio_min", 1.2)), 3.0) if vr20 <= float(vcfg.get("volume_ratio_max", 6.0)) else 0.3)
        if stage == "pullback":
            vp += 25.0 * self._lin(1.0 - vr20, 0.15, 0.45)
        else:
            vp += 20.0 * self._lin(close_pos, float(vcfg.get("min_close_position", 0.55)) - 0.2, 1.0)
        vp += 15.0 * self._lin(1.0 - upper_ratio, 0.0, 2.2)
        vp += 10.0 * self._lin(lower_ratio, 0.0, 1.5)
        vp -= 18.0 * dist_days
        vp -= 20.0 if divergence else 0.0
        vp_score_100 = max(0.0, min(100.0, vp))
        reasons.append(f"量价行为：量比(vs20日均量) {vr20:.2f}，收盘位置 {close_pos:.2f}，上影/实体 {upper_ratio:.2f}，近{int(vcfg.get('distribution_days_window', 5))}日疑似派发 {dist_days} 天{'，量价背离' if divergence else ''}")
        stop_pct = float(r.get("stop_pct") or 99.0)
        rr = float(r.get("risk_reward") or 0.0)
        ev = float(r.get("expected_value_pct") or 0.0)
        atr_pct = r.get("atr_pct")
        if rkcfg.get("require_complete_data", True) and (atr_pct is None or float(atr_pct) <= 0):
            return None
        if stop_pct > float(rkcfg.get("max_stop_loss_pct", 9.0)):
            return None
        if rr < float(rkcfg.get("min_risk_reward", 2.0)):
            return None
        if ev < float(rkcfg.get("min_expected_value_pct", 0.0)):
            return None
        risk_score_100 = 0.0
        risk_score_100 += 40.0 * self._lin(rr, float(rkcfg.get("min_risk_reward", 2.0)), 5.0)
        risk_score_100 += 30.0 * self._lin(1.0 - stop_pct / float(rkcfg.get("max_stop_loss_pct", 9.0)), 0.0, 1.0)
        risk_score_100 += 30.0 * self._lin(ev, 0.0, 6.0)
        risk_score_100 = max(0.0, min(100.0, risk_score_100))
        weights = cfg.get("weights") or {"market": 15, "sector": 20, "rs": 20, "pattern": 20, "volume_price": 15, "risk_reward": 10}
        wsum = sum(float(weights.get(k, 0.0)) for k in ("market", "sector", "rs", "pattern", "volume_price", "risk_reward")) or 1.0
        total = (float(weights.get("market", 0)) * market_score_100 + float(weights.get("sector", 0)) * sector_score_100
                 + float(weights.get("rs", 0)) * rs_score_100 + float(weights.get("pattern", 0)) * pattern_score_100
                 + float(weights.get("volume_price", 0)) * vp_score_100 + float(weights.get("risk_reward", 0)) * risk_score_100) / wsum
        score = total * (1.0 if stage in ("early", "breakout", "pullback") else stage_weight)
        if score < float(cfg.get("min_score", 60.0)):
            return None
        rating = "A" if score >= 80 else ("B" if score >= 70 else "C")
        sub_scores = {"market": round(market_score_100, 1), "sector": round(sector_score_100, 1), "rs": round(rs_score_100, 1),
                      "pattern": round(pattern_score_100, 1), "volume_price": round(vp_score_100, 1), "risk_reward": round(risk_score_100, 1)}
        metrics = {
            "price": price, "change_pct": chg, "volume": r.get("volume"), "amount": amount, "turnover_rate": turnover,
            "atr_pct": atr_pct, "stop_pct": round(stop_pct, 2), "risk_reward": rr, "expected_value_pct": ev,
            "stage": stage, "stage_label": r.get("stage_label", stage), "ret5": ret5, "ret20": ret20, "ret60": ret60,
            "excess_market": round(excess_market, 2), "excess_sector": round(excess_sector, 2), "leader_percentile": leader_percentile,
            "sw_industry": sw_name, "sector_change_pct": (status.get("raw") or {}).get("zdf") if status.get("raw") else None,
            "sector_rank": status.get("rank"), "sector_strength_score": status.get("score"), "sector_quality": status.get("quality", "missing"),
            "market_regime": market.get("regime"), "market_score": market.get("score"), "market_summary": market.get("summary"),
            "sub_scores": sub_scores, "raw_score": round(total, 2), "stage_weight": stage_weight,
            "close_position": close_pos, "upper_shadow_ratio": upper_ratio, "distribution_days": dist_days, "divergence": divergence,
            "adjust": r.get("adjust", "qfq"), "kline_date": r.get("last_date"), "warnings": warnings,
            "breakout": r.get("breakout"), "pullback": r.get("pullback"), "second_breakout": r.get("second_breakout"),
            "ma5": r.get("ma5"), "ma10": r.get("ma10"), "ma20": r.get("ma20"), "ma60": r.get("ma60"),
            "high_20": r.get("high_20"), "low_20": r.get("low_20"), "high_60": r.get("high_60"), "low_60": r.get("low_60"),
            "prev_high_20": r.get("prev_high_20"), "atr": r.get("atr"), "stop_price": r.get("stop_price"), "support_price": r.get("support_price"),
            "entry_trigger": r.get("entry_trigger"), "target_gain_pct": r.get("target_gain_pct"), "target_price": r.get("target_price"),
            "target_basis": r.get("target_basis"), "resistances": r.get("resistances"), "support_ma": r.get("support_ma"),
            "ma20_slope": r.get("ma20_slope"), "ma60_slope": r.get("ma60_slope"), "above_ma20_pct": r.get("distance_ma20_pct"),
            "days_above_ma20": r.get("days_above_ma20"), "prev_close": r.get("prev_close"), "prev_volume": r.get("prev_volume"),
            "volume_ratio": round(vr20, 2), "volume_ratio_20": round(vr20, 2), "float_market_cap": float_cap,
            "sector_net_inflow": (status.get("raw") or {}).get("zljlr") if status.get("raw") else None,
            "sector_5d_change_pct": (status.get("raw") or {}).get("zdf_d5") if status.get("raw") else None,
            "sector_20d_rs": (status.get("raw") or {}).get("rs_20d") if status.get("raw") else None,
            "sector_up_ratio": (status.get("raw") or {}).get("up_ratio") if status.get("raw") else None,
        }
        reasons = [f"市场环境：{market.get('summary', '')}（市场分 {market_score_100:.1f}）"] + sector_reasons + reasons
        return {"code": code, "name": name, "price": price, "change_pct": chg, "score": round(score, 2), "rating": rating, "reasons": reasons, "metrics": metrics}
