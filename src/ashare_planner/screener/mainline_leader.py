"""新一代策略：主线龙头 · 主升浪 · 最佳买点（mainline_leader_v2，研发初始版）。

选股流程（六层）：
    1) 市场环境：指数趋势一致性 + 全市场涨跌家数/涨跌停/成交额 → 是否允许做多、市场分（15）
    2) 主线板块：腾讯行业榜（当日/5/20/60日涨幅、主力净流入、涨跌家数）综合强度前 N 且满足广度/资金条件 → 板块分（20）
    3) 个股相对强度：相对沪深300超额、相对行业超额、行业内排名 → 龙头分（20）
    4) 趋势阶段：MA20/MA60 斜率方向、站上 MA60、均线多头、偏离度；阶段：上涨初期/主升浪突破/突破回踩/加速期/衰竭期 → 形态分（20）
    5) 量价资金行为：量比(vs 20日均量)、突破放量、回踩缩量、收盘位置、影线、派发日统计、量价背离 → 量价分（15）
    6) 风险收益：结构止损+ATR止损、第一目标盈亏比、期望收益 → 风控分（10）
    硬门槛：流动性/换手/涨幅、行情新鲜度、复权口径、数据完整性——不满足直接剔除或不可执行。

所有阈值为待回测校准的研发初始值；未经验证不构成盈利承诺。
"""

from __future__ import annotations

import math
from typing import Any

import pandas as pd

from .base import Strategy, strategy_config
from .market_context import MarketContext, map_sina_sector_to_sw
from .v2_analysis import analyze_stock


class MainlineLeaderStrategy(Strategy):
    name = "mainline_leader_v2"

    def __init__(self) -> None:
        self.context: MarketContext | None = None
        self.last_context_summary: dict[str, Any] = {}

    def prepare(self, df: pd.DataFrame, config: dict) -> pd.DataFrame:
        return df

    # ---------- 评分工具 ----------
    @staticmethod
    def _lin(value: float | None, low: float, high: float) -> float:
        if value is None or high <= low:
            return 0.0
        return max(0.0, min(1.0, (value - low) / (high - low)))

    def _rs_inverted_u(self, excess_market: float, excess_sector: float, leader_percentile: float | None,
                       ret20_ratio: float, rscfg: dict[str, Any]) -> tuple[float, str]:
        """V2.2 相对强度倒 U 型打分：
        - 行业内 20 日涨幅分位 0.65~0.85 → 满分 100（强于大盘但未到情绪一致高潮的中军/补涨龙）；
        - 分位 > 0.90（情绪高标）按梯度扣分：0.90→0.95 线性 100→70，0.95→1.0 线性 70→45；
        - 分位 < 0.65 按梯度给分（0.50→60，0.65→100 线性），不再要求 ≥0.80；
        - 超额收益只给有限加分（有上限），不再无限线性加分；
        - ret20 > 0.35（35%）触发过热惩罚（超出部分每 1% 扣 1.5 分，上限 30 分）。
        返回 (score, 说明)。
        """
        full_lo = float(rscfg.get("rs_full_lo", 0.65))
        full_hi = float(rscfg.get("rs_full_hi", 0.85))
        hot = float(rscfg.get("rs_hot_percentile", 0.90))
        hot_max = float(rscfg.get("rs_hot_score", 45.0))
        hot_mid = float(rscfg.get("rs_hot_mid_score", 70.0))
        if leader_percentile is None:
            base = 60.0
            note = "行业内分位缺失，按中性 60 分计"
        else:
            p = float(leader_percentile)
            if p < 0.50:
                base = max(0.0, 60.0 * (p - 0.30) / 0.20) if p > 0.30 else 0.0
                note = f"分位 {p:.0%} 偏弱（<50%）"
            elif p < full_lo:
                base = 60.0 + 40.0 * (p - 0.50) / (full_lo - 0.50)
                note = f"分位 {p:.0%} 未到中军区（{full_lo:.0%}–{full_hi:.0%}）"
            elif p <= full_hi:
                base = 100.0
                note = f"分位 {p:.0%} 处于中军/补涨龙满分区间（{full_lo:.0%}–{full_hi:.0%}）"
            elif p <= hot:
                base = 100.0 - (100.0 - hot_mid) * (p - full_hi) / max(1e-9, hot - full_hi)
                note = f"分位 {p:.0%} 接近情绪高潮，梯度减分"
            else:
                base = hot_mid - (hot_mid - hot_max) * (p - hot) / max(1e-9, 1.0 - hot)
                note = f"分位 {p:.0%} > {hot:.0%} 情绪高标，按梯度扣分"
        # 超额收益：有限加分（最多 ±10 分），避免无限线性加分把高标推到最高分
        excess_bonus = max(-10.0, min(10.0, 0.5 * max(0.0, excess_market) + 0.3 * max(0.0, excess_sector)))
        score = base + excess_bonus
        # ret20 > 0.35 过热惩罚
        over = max(0.0, ret20_ratio - 0.35)
        if over > 0:
            penalty = min(30.0, over * 100.0 * 1.5)
            score -= penalty
            note += f"；ret20 {ret20_ratio * 100:.1f}% > 35% 过热惩罚 −{penalty:.1f}"
        score = max(0.0, min(100.0, score))
        return round(score, 2), note

    def _score_market(self, ctx: MarketContext, mcfg: dict[str, Any]) -> tuple[float, list[str]]:
        market = ctx.market or {}
        if not market or market.get("quality") != "ok" or not market.get("indices"):
            return 0.0, ["市场数据缺失"]
        return float(market.get("score") or 0.0), [market.get("summary", "")]

    def evaluate_one(self, r: dict[str, Any], cfg: dict[str, Any], ctx: MarketContext | None = None) -> dict[str, Any] | None:
        """对单只候选做 v2 综合评估；硬门槛不通过返回 None。r 为合并了 analyze_stock 指标与行业信息的记录。"""
        if ctx is None:
            return None
        mcfg = cfg.get("market", {}) or {}
        scfg = cfg.get("sector", {}) or {}
        rscfg = cfg.get("relative_strength", {}) or {}
        tcfg = cfg.get("trend", {}) or {}
        vcfg = cfg.get("volume_price", {}) or {}
        rkcfg = cfg.get("risk", {}) or {}
        hcfg = cfg.get("hard_filters", {}) or {}
        v23_cfg = cfg.get("v23", {}) or {}
        v23_on = bool(v23_cfg.get("enabled"))
        v24_cfg = cfg.get("v24", {}) or {}
        v24_on = bool(v24_cfg.get("enabled"))
        v25_cfg = cfg.get("v25", {}) or {}
        v25_on = bool(v25_cfg.get("enabled"))
        code = str(r.get("code", "")).zfill(6)
        name = str(r.get("name") or "").strip()
        reasons: list[str] = []
        warnings: list[str] = []
        # ---------- 硬门槛：数据新鲜度 / 复权口径 / 流动性 ----------
        if hcfg.get("require_fresh_quote", True):
            if r.get("stale") or str(r.get("snapshot_stale", "")).lower() == "true":
                return None
        if hcfg.get("require_uniform_adjust", True):
            if str(r.get("adjust", "") or "") not in ("qfq", "hfq"):
                warnings.append(f"日K复权口径为 {r.get('adjust') or '未知'}（非前复权），不生成可执行计划")
                return None
        price = r.get("price")
        chg = r.get("change_pct")
        amount = r.get("amount")
        turnover = r.get("turnover_rate")
        float_cap = r.get("float_market_cap")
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
        # ---------- 趋势与阶段 ----------
        if not r.get("trend_ok", False):
            return None
        stage = str(r.get("stage") or "downtrend")
        stage_weight = float(r.get("stage_weight") or 0.0)
        if stage_weight <= 0.0:
            return None
        if v25_on:
            # V2.5 纯化版：只保留突破回踩，砍掉胜率低的 early 与其他形态
            if stage != "pullback":
                return None
        elif v24_on:
            allowed24 = set(v24_cfg.get("allowed_stages") or ["pullback", "early"])
            if stage not in allowed24:
                return None
        # ---------- 市场环境 ----------
        market = ctx.market or {}
        if mcfg.get("enabled", True):
            if not market.get("allow_long", False):
                warnings.append("市场环境不满足做多条件：" + "；".join(market.get("block_reasons") or ["未知"]))
                return None
        market_score_100, market_reasons = self._score_market(ctx, mcfg)
        force_dip_only = bool(market.get("force_dip_only", False))
        # ---------- 板块主线 ----------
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
        sector_score_100 = float(status.get("score") or 0.0)
        sector_reasons = list(status.get("reasons") or [])
        if v24_on:
            v24_sec = v24_cfg.get("sector") or {}
            raw_s24 = status.get("raw") or {}
            def _clip24(x: float) -> float:
                return max(0.0, min(1.0, float(x)))
            zdf24 = float(raw_s24.get("zdf") or 0.0)
            d5_24 = float(raw_s24.get("zdf_d5") or 0.0)
            rs20_24 = float(raw_s24.get("rs_20d") or 0.0)
            upr24 = float(raw_s24.get("up_ratio") or 0.0)
            rank24 = int(raw_s24.get("strength_rank") or 999)
            sec_raw24 = 100.0 * (0.20 * _clip24((zdf24 + 1.0) / 3.0) + 0.25 * _clip24((d5_24 + 3.0) / 6.0)
                                 + 0.30 * _clip24((rs20_24 + 5.0) / 12.0) + 0.25 * _clip24(upr24))
            if rank24 <= int(v24_sec.get("bonus_top_n", 3)):
                sec_raw24 += float(v24_sec.get("bonus_top_pts", 5.0))
            elif rank24 <= int(v24_sec.get("bonus_second_n", 5)):
                sec_raw24 += float(v24_sec.get("bonus_second_pts", 2.5))
            sector_score_100 = max(0.0, min(100.0, sec_raw24))
            sector_reasons.append(f"V2.4 强主线板块得分 {sector_score_100:.1f}（排名 {rank24}，当日 {zdf24:+.2f}%，5日 {d5_24:+.2f}%，20日相对沪深300 {rs20_24:+.2f}%，上涨占比 {upr24:.0%}）")
        # V2.2 高潮板块次日冷却：板块内上涨占比 >0.85 且连续 2 日涨幅榜前 3 → overheated，禁止对该板块生成 breakout 追高
        sector_overheated = bool(status.get("overheated"))
        if sector_overheated:
            warnings.append(f"板块 {sw_name} 处于高潮冷却期（上涨占比 >85% 且连续 2 日涨幅榜前 3）：禁止 breakout 追高，仅允许 pullback/dip")
        # ---------- V2.2 突破限流：仅首次平台突破（近30日无涨停且无>7%大阳线）才允许标记 breakout ----------
        breakout_first_only = bool(cfg.get("breakout_filter", {}).get("first_breakout_only", True))
        if stage == "breakout" and breakout_first_only:
            clean_flag = r.get("breakout_first")
            blocked_reason = str(r.get("breakout_blocked_reason") or "")
            if clean_flag is False or blocked_reason:
                warnings.append("突破限流：非首次平台突破（" + (blocked_reason or "近30日有涨停/>7%大阳线") + "），降级为加速期观察，不生成可执行计划")
                return None
        # 市场情绪熔断 / 板块过热：force_dip_only 由下游计划层强制改为低吸，不在此剔除（保留候选用于低吸）
        if (force_dip_only or sector_overheated) and stage == "breakout":
            warnings.append("情绪熔断：强制低吸模式（force_dip_only），本候选仅可等待回踩低吸，不追高")
        # ---------- 个股相对强度（龙头识别） ----------
        mkt_ret = ctx.market_returns or {}
        ret5, ret20, ret60 = float(r.get("ret5") or 0.0), float(r.get("ret20") or 0.0), float(r.get("ret60") or 0.0)
        w5, w20, w60 = float(rscfg.get("weight_5d", 0.2)), float(rscfg.get("weight_20d", 0.5)), float(rscfg.get("weight_60d", 0.3))
        excess_market = w5 * (ret5 - float(mkt_ret.get("ret5", 0.0))) + w20 * (ret20 - float(mkt_ret.get("ret20", 0.0))) + w60 * (ret60 - float(mkt_ret.get("ret60", 0.0)))
        sector_ret20 = float((status.get("raw") or {}).get("zdf_d20") or 0.0) if status.get("raw") else 0.0
        sector_ret5 = float((status.get("raw") or {}).get("zdf_d5") or 0.0) if status.get("raw") else 0.0
        excess_sector = 0.5 * (ret20 - sector_ret20) + 0.2 * (ret5 - sector_ret5) + 0.3 * (ret60 - float((status.get("raw") or {}).get("zdf_d60") or 0.0))
        leader_percentile = r.get("leader_percentile")
        rs_cfg = rscfg
        ret20_ratio = ret20 / 100.0  # 转为小数，用于过热阈值比较（ret20 > 0.35 即 35%）
        if rs_cfg.get("enabled", True):
            # V2.2：取消“行业内分位 ≥0.80”的硬门槛与 excess_market 无限线性加分，改为倒 U 型打分（见下）
            if excess_market < float(rs_cfg.get("vs_market_min_excess_pct", 0.0)):
                return None
            if status.get("quality") == "ok" and excess_sector < float(rs_cfg.get("vs_sector_min_excess_pct", 0.0)):
                return None
            if v23_on:
                pmin = (v23_cfg.get("rs") or {}).get("min_percentile")
                if pmin is not None and leader_percentile is not None and float(leader_percentile) < float(pmin):
                    return None
            if v24_on:
                rs24g = v24_cfg.get("rs") or {}
                pmin24 = float(rs24g.get("percentile_min", 0.60))
                if leader_percentile is None or float(leader_percentile) < pmin24:
                    return None
                excess_20_24 = ret20 - float(mkt_ret.get("ret20", 0.0))
                if excess_20_24 >= float(rs24g.get("excess_20_max_pct", 35.0)):
                    return None
                if excess_market >= float(rs24g.get("excess_market_max_pct", 35.0)):
                    return None
        # ---------- 相对强度：V2.3 可选线性口径；否则沿用 V2.2 倒 U 型口径 ----------
        rs23 = v23_cfg.get("rs") or {}
        rs24 = v24_cfg.get("rs") or {}
        if v24_on:
            p_gate24 = float(rs24.get("percentile_min", 0.60))
            p_mid24 = float(rs24.get("percentile_mid", 0.90))
            p_val24 = float(leader_percentile)
            if p_val24 >= p_mid24:
                ps24 = 92.0 + 8.0 * self._lin(p_val24, p_mid24, 1.0)
            else:
                ps24 = 60.0 + 32.0 * self._lin(p_val24, p_gate24, p_mid24)
            ms24 = 100.0 * self._lin(max(0.0, excess_market), 0.0, float(rs24.get("market_sat_pct", 20.0)))
            ss24 = 100.0 * self._lin(max(0.0, excess_sector), 0.0, float(rs24.get("sector_sat_pct", 12.0)))
            w24 = rs24.get("weights") or {"percentile": 55.0, "excess_market": 30.0, "excess_sector": 15.0}
            wsum24 = sum(float(w24.get(k, 0.0)) for k in ("percentile", "excess_market", "excess_sector")) or 1.0
            rs_score_100 = max(0.0, min(100.0, (float(w24.get("percentile", 55.0)) * ps24
                                                 + float(w24.get("excess_market", 30.0)) * ms24
                                                 + float(w24.get("excess_sector", 15.0)) * ss24) / wsum24))
            reasons.append(f"龙头相对强度（V2.4 真龙头正向）：行业内强度分位 {p_val24:.0%}（仅取≥{p_gate24:.0%}，前10%分位得分 {ps24:.1f}），相对沪深300加权超额 {excess_market:+.2f}%（得分 {ms24:.1f}），相对行业超额 {excess_sector:+.2f}%（得分 {ss24:.1f}）；RS 得分 {rs_score_100:.1f}")
        elif v23_on and str(rs23.get("mode", "linear")) == "hump":
            # V2.3 大样本切片：raw excess_market 0~25 表现最稳、>25 转弱、>=40 显著负；percentile 无单调 IC。
            # 对原始超额做“0~3 上升 → 3~20 高原 → 20~45 线性回落 → >=45 归零”的非对称倒 U；行业超额仅小权重。
            peak_lo = float(rs23.get("market_peak_lo", 3.0)); peak_hi = float(rs23.get("market_peak_hi", 20.0))
            zero_at = float(rs23.get("market_zero_at", 45.0)); base = float(rs23.get("below_peak_base", 55.0))
            e = max(0.0, excess_market)
            if e <= peak_lo:
                ms = base + (100.0 - base) * (e / max(1e-9, peak_lo))
            elif e <= peak_hi:
                ms = 100.0
            elif e < zero_at:
                ms = 100.0 * (zero_at - e) / max(1e-9, zero_at - peak_hi)
            else:
                ms = 0.0
            wm = float(rs23.get("market_weight", 85.0)); ws = float(rs23.get("sector_weight", 15.0)); wp = float(rs23.get("percentile_weight", 0.0))
            ss_sat = float(rs23.get("sector_sat_pct", 10.0)); per_lo = float(rs23.get("percentile_lo", 0.5))
            ss_val = 100.0 * self._lin(max(0.0, excess_sector), 0.0, ss_sat)
            ps_val = 100.0 * self._lin(leader_percentile, per_lo, 1.0) if leader_percentile is not None else 0.0
            rs_score_100 = max(0.0, min(100.0, (wm * ms + ws * ss_val + wp * ps_val) / max(1e-9, wm + ws + wp)))
            reasons.append(f"龙头相对强度（V2.3 超额高原型）：相对沪深300加权超额 {excess_market:+.2f}%，相对行业超额 {excess_sector:+.2f}%，行业内强度分位 {float(leader_percentile):.0%}；超额分 {ms:.1f}，RS 得分 {rs_score_100:.1f}" if leader_percentile is not None else f"相对强度（V2.3 超额高原型）：相对沪深300加权超额 {excess_market:+.2f}%，相对行业超额 {excess_sector:+.2f}%（行业内排名缺失）；RS 得分 {rs_score_100:.1f}")
        elif v23_on and str(rs23.get("mode", "linear")) == "linear":
            wm = float(rs23.get("market_weight", 45.0)); ws = float(rs23.get("sector_weight", 35.0)); wp = float(rs23.get("percentile_weight", 20.0))
            ms = float(rs23.get("market_sat_pct", 15.0)); ss = float(rs23.get("sector_sat_pct", 15.0))
            plo = float(rs23.get("percentile_lo", 0.5))
            rs_score_100 = (wm * self._lin(max(0.0, excess_market), 0.0, ms) + ws * self._lin(max(0.0, excess_sector), 0.0, ss)
                            + wp * (self._lin(leader_percentile, plo, 1.0) if leader_percentile is not None else 0.0))
            rs_score_100 = max(0.0, min(100.0, rs_score_100))
            if leader_percentile is not None:
                reasons.append(f"龙头相对强度（V2.3 线性）：相对沪深300加权超额 {excess_market:+.2f}%，相对行业超额 {excess_sector:+.2f}%，行业内强度分位 {float(leader_percentile):.0%}；V2.3 线性 RS 得分 {rs_score_100:.1f}")
            else:
                reasons.append(f"相对强度（V2.3 线性）：相对沪深300加权超额 {excess_market:+.2f}%，相对行业超额 {excess_sector:+.2f}%（行业内排名缺失）；得分 {rs_score_100:.1f}")
        else:
            rs_score_100, rs_note = self._rs_inverted_u(excess_market, excess_sector, leader_percentile, ret20_ratio, rs_cfg)
            if leader_percentile is not None:
                reasons.append(f"龙头相对强度（倒U型）：相对沪深300加权超额 {excess_market:+.2f}%，相对行业超额 {excess_sector:+.2f}%，行业内强度分位 {float(leader_percentile):.0%}；{rs_note}")
            else:
                reasons.append(f"相对强度（倒U型）：相对沪深300加权超额 {excess_market:+.2f}%，相对行业超额 {excess_sector:+.2f}%（行业内排名缺失）；{rs_note}")
        # ---------- 形态/阶段评分（V2.2 优先级反转：pullback 100 > early 85 > breakout 60） ----------
        stage_scores = {"pullback": 100.0, "early": 85.0, "breakout": 60.0, "acceleration": 48.0}
        if v23_on and isinstance(v23_cfg.get("pattern_scores"), dict):
            for _k, _v in v23_cfg["pattern_scores"].items():
                stage_scores[_k] = float(_v)
        pattern_score_100 = stage_scores.get(stage, 0.0)
        if stage == "early":
            pattern_score_100 += 10.0 * self._lin(float(r.get("ma20_slope") or 0.0), 0.05, 0.4) + 8.0 * self._lin(float(r.get("days_above_ma20") or 0), 3, 12)
            reasons.append(f"趋势阶段：上涨初期（MA20 斜率 {float(r.get('ma20_slope') or 0):+.3f}%/日，MA60 斜率 {float(r.get('ma60_slope') or 0):+.3f}%/日，连续站上 MA20 {int(r.get('days_above_ma20') or 0)} 天）")
        elif stage == "breakout":
            pattern_score_100 += 0.0
            bo = r.get("breakout") or {}
            if bo:
                reasons.append(f"主升浪突破（首次平台突破）：放量站上 {int(tcfg.get('breakout', {}).get('box_days', 20))} 日箱体压力 {bo.get('breakout_level')}，突破量比 {bo.get('breakout_volume_ratio')}")
            elif r.get("second_breakout"):
                reasons.append("二次突破：回踩确认后重新放量突破短期高点")
        elif stage == "pullback":
            pb = r.get("pullback") or {}
            pattern_score_100 += 5.0 * self._lin(1.0 - float(pb.get("shrink_volume_ratio") or 0.8), 0.0, 0.5)
            reasons.append(f"突破回踩：回踩支撑 {pb.get('support')} 缩量企稳（缩量比 {pb.get('shrink_volume_ratio')}，突破后第 {pb.get('days_ago')} 天）")
        pattern_score_100 = min(100.0, max(0.0, pattern_score_100))
        # ---------- 量价资金行为 ----------
        vr20 = float(r.get("volume_ratio_20") or 0.0)
        close_pos = float(r.get("close_position") or 0.5)
        lower_ratio = float(r.get("lower_shadow_ratio") or 0.0)
        dist_days = int(r.get("distribution_days") or 0)
        divergence = bool(r.get("divergence"))
        vp = 0.0
        vp += 35.0 * (self._lin(vr20, float(vcfg.get("volume_ratio_min", 1.2)), 3.0) if vr20 <= float(vcfg.get("volume_ratio_max", 6.0)) else 0.3)
        if stage == "pullback":
            vp += 25.0 * self._lin(1.0 - vr20, 0.15, 0.45)   # 越缩量越好
        else:
            vp += 20.0 * self._lin(close_pos, float(vcfg.get("min_close_position", 0.55)) - 0.2, 1.0)
        vp += 15.0 * self._lin(1.0 - upper_ratio, 0.0, 2.2)
        vp += 10.0 * self._lin(lower_ratio, 0.0, 1.5)
        vp -= 18.0 * dist_days
        vp -= 20.0 if divergence else 0.0
        vp_score_100 = max(0.0, min(100.0, vp))
        reasons.append(f"量价行为：量比(vs20日均量) {vr20:.2f}，收盘位置 {close_pos:.2f}，上影/实体 {upper_ratio:.2f}，近{int(vcfg.get('distribution_days_window', 5))}日疑似派发 {dist_days} 天{'，量价背离' if divergence else ''}")
        # ---------- 风险收益 ----------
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
        if v25_on:
            r25s = v25_cfg.get("risk") or {}
            risk_score_100 += 40.0
            risk_score_100 += 25.0 * self._lin(rr, float(r25s.get("score_rr_lo", 1.5)), float(r25s.get("score_rr_hi", 3.0)))
            risk_score_100 += 20.0 * self._lin(1.0 - stop_pct / max(1e-9, float(r25s.get("max_stop_pct", 7.5))), 0.0, 1.0)
            risk_score_100 += 15.0 * self._lin(ev, 0.0, 5.0)
        elif v24_on:
            r24s = v24_cfg.get("risk") or {}
            risk_score_100 += 40.0
            risk_score_100 += 25.0 * self._lin(rr, float(r24s.get("score_rr_lo", 1.5)), float(r24s.get("score_rr_hi", 3.0)))
            risk_score_100 += 20.0 * self._lin(1.0 - stop_pct / max(1e-9, float(r24s.get("max_stop_pct", 5.5))), 0.0, 1.0)
            risk_score_100 += 15.0 * self._lin(ev, 0.0, 5.0)
        else:
            risk_score_100 += 40.0 * self._lin(rr, float(rkcfg.get("min_risk_reward", 2.0)), 5.0)
            risk_score_100 += 30.0 * self._lin(1.0 - stop_pct / float(rkcfg.get("max_stop_loss_pct", 9.0)), 0.0, 1.0)
            risk_score_100 += 30.0 * self._lin(ev, 0.0, 6.0)
        risk_score_100 = max(0.0, min(100.0, risk_score_100))
        reasons.append(f"风险收益：ATR {float(atr_pct):.2f}%，结构+ATR止损 {stop_pct:.2f}%，第一目标 +{float(r.get('target_gain_pct') or 0):.1f}%，盈亏比 {rr:.2f}:1，按保守胜率 {float(r.get('win_rate_assumed') or 0.4):.0%} 期望收益 {ev:+.2f}%")
        # ---------- 综合评分（六维归一化到 100） ----------
        weights = cfg.get("weights") or {"market": 15, "sector": 20, "rs": 20, "pattern": 20, "volume_price": 15, "risk_reward": 10}
        wsum = sum(float(weights.get(k, 0.0)) for k in ("market", "sector", "rs", "pattern", "volume_price", "risk_reward")) or 1.0
        total = (float(weights.get("market", 0)) * market_score_100 + float(weights.get("sector", 0)) * sector_score_100
                 + float(weights.get("rs", 0)) * rs_score_100 + float(weights.get("pattern", 0)) * pattern_score_100
                 + float(weights.get("volume_price", 0)) * vp_score_100 + float(weights.get("risk_reward", 0)) * risk_score_100) / wsum
        # 阶段权重（衰竭=0 已被过滤；加速期打 0.45 折）
        score = total * (1.0 if stage in ("early", "breakout", "pullback") else stage_weight)
        if score < float(cfg.get("min_score", 60.0)):
            return None
        rating = "A" if score >= 80 else ("B" if score >= 70 else "C")
        sub_scores = {"market": round(market_score_100, 1), "sector": round(sector_score_100, 1), "rs": round(rs_score_100, 1),
                      "pattern": round(pattern_score_100, 1), "volume_price": round(vp_score_100, 1), "risk_reward": round(risk_score_100, 1)}
        metrics = {
            "price": price, "change_pct": chg, "volume": r.get("volume"), "amount": amount, "turnover_rate": turnover,
            "volume_ratio": round(vr20, 2), "volume_ratio_20": round(vr20, 2), "float_market_cap": float_cap,
            "ma5": r.get("ma5"), "ma10": r.get("ma10"), "ma20": r.get("ma20"), "ma60": r.get("ma60"),
            "ma20_slope": r.get("ma20_slope"), "ma60_slope": r.get("ma60_slope"), "above_ma20_pct": r.get("distance_ma20_pct"),
            # V2.2 修复：计划层读取 distance_ma20_pct 判断“偏离 MA20 ≥8% 不追高”，此前只写了 above_ma20_pct 导致该规则从未生效
            "distance_ma20_pct": r.get("distance_ma20_pct"),
            "days_above_ma20": r.get("days_above_ma20"), "prev_close": r.get("prev_close"), "prev_volume": r.get("prev_volume"),
            "high_20": r.get("high_20"), "low_20": r.get("low_20"), "high_60": r.get("high_60"), "low_60": r.get("low_60"), "prev_high_20": r.get("prev_high_20"),
            "atr": r.get("atr"), "atr_pct": atr_pct, "stop_price": r.get("stop_price"), "support_price": r.get("support_price"), "stop_pct": round(stop_pct, 2),
            "entry_trigger": r.get("entry_trigger"), "target_gain_pct": r.get("target_gain_pct"), "risk_reward": rr, "expected_value_pct": ev,
            # V2.2 修复：把 v2_analysis 的真实阻力目标透传给 TradePlanner（此前被丢弃导致计划只能退回 1.5×ATR 量度目标）
            "target_price": r.get("target_price"), "target_basis": r.get("target_basis"), "resistances": r.get("resistances") or [],
            "support_ma": r.get("support_ma"), "boll_upper": r.get("boll_upper"), "atr_stop": r.get("atr_stop"),
            "box_high": r.get("box_high"), "high_5": r.get("high_5"), "volume_ratio_20": r.get("volume_ratio_20"),
            "stage": stage, "stage_label": r.get("stage_label", stage), "ret5": ret5, "ret20": ret20, "ret60": ret60,
            "excess_market": round(excess_market, 2), "excess_sector": round(excess_sector, 2), "leader_percentile": leader_percentile,
            "sw_industry": sw_name, "sector_name": sw_name, "sector_change_pct": (status.get("raw") or {}).get("zdf") if status.get("raw") else None,
            "sector_rank": status.get("rank"), "sector_strength_score": status.get("score"), "sector_quality": status.get("quality", "missing"),
            "sector_net_inflow": (status.get("raw") or {}).get("zljlr") if status.get("raw") else None,
            "sector_5d_change_pct": (status.get("raw") or {}).get("zdf_d5") if status.get("raw") else None,
            "sector_20d_rs": (status.get("raw") or {}).get("rs_20d") if status.get("raw") else None,
            "sector_up_ratio": (status.get("raw") or {}).get("up_ratio") if status.get("raw") else None,
            "market_regime": market.get("regime"), "market_score": market.get("score"), "market_summary": market.get("summary"),
            "sub_scores": sub_scores, "raw_score": round(total, 2), "stage_weight": stage_weight,
            "close_position": close_pos, "upper_shadow_ratio": upper_ratio, "distribution_days": dist_days, "divergence": divergence,
            "adjust": r.get("adjust", "qfq"), "kline_date": r.get("last_date"), "warnings": warnings,
            "breakout": r.get("breakout"), "pullback": r.get("pullback"), "second_breakout": r.get("second_breakout"),
            "breakout_first": bool(r.get("breakout_first", True)), "breakout_blocked_reason": r.get("breakout_blocked_reason") or "",
            "force_dip_only": force_dip_only, "sector_overheated": sector_overheated,
            "amount_share_slope": status.get("amount_share_slope"),
        }
        reasons = [f"市场环境：{market.get('summary', '')}（市场分 {market_score_100:.1f}）"] + sector_reasons + reasons
        return {"code": code, "name": name, "price": price, "change_pct": chg, "score": round(score, 2), "rating": rating, "reasons": reasons, "metrics": metrics}

    def evaluate(self, df: pd.DataFrame, config: dict, ctx: MarketContext | None = None) -> pd.DataFrame:
        """批量评估（需传入已构建的 MarketContext）。"""
        cfg = strategy_config(config, self.name)
        rows: list[dict[str, Any]] = []
        for rec in df.to_dict("records"):
            res = self.evaluate_one(rec, cfg, ctx)
            if res is not None:
                rows.append(res)
        cols = ["rank", "code", "name", "price", "change_pct", "score", "rating", "reasons", "metrics"]
        if not rows:
            return pd.DataFrame(columns=cols)
        out = pd.DataFrame(rows).sort_values("score", ascending=False, kind="mergesort").reset_index(drop=True)
        out.insert(0, "rank", range(1, len(out) + 1))
        return out.head(max(1, int(cfg.get("max_candidates", 10))))
