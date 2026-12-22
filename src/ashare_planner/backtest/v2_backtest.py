"""V2.2 回测对齐：用历史面板逐日重建 MarketContext 语义，并直接产出 TradePlanner v2 交易计划。

设计要点：
- 只用当日及之前的数据（ctx.frame 是全量前复权日K，但所有滚动列都是向后看的，切片 [:idx+1] 无未来函数）；
- 市场环境、广度、炸板率、量能比、行业强度、主线判定均与实盘 MarketContext 同口径（能算的算，算不了的显式缺失）；
- 信号携带 plan（TradePlanner._build_plan_v2 的输出），由 PortfolioBacktester._run_v2_plans 按计划执行。
"""
from __future__ import annotations

import math
from typing import Any

import pandas as pd

from ashare_planner.screener.mainline_leader import MainlineLeaderStrategy
from ashare_planner.screener.market_context import MarketContext
from ashare_planner.screener.v2_analysis import analyze_frame, compute_v2_frame
from ashare_planner.trade_planner.planner import TradePlanner


def _limit_pct(code: str, name: str = "") -> float:
    if "ST" in str(name).upper():
        return 5.0
    if str(code).startswith(("300", "301", "688", "689")):
        return 20.0
    if str(code).startswith(("4", "8", "92")):
        return 30.0
    return 10.0


def _amount_of(row: Any) -> float:
    """当日成交额（元）：优先用历史库 amount，缺失时退回 收盘价×成交量×100 估算。"""
    amt = row.get("amount")
    if amt is not None and pd.notna(amt) and float(amt) > 0:
        return float(amt)
    return float(row.get("close") or 0.0) * float(row.get("volume") or 0.0) * 100.0


class BacktestMarketContext:
    """MarketContext 的回测替身：只实现 evaluate_one 用到的接口。"""

    def __init__(self, market: dict[str, Any], industries: list[dict[str, Any]], market_returns: dict[str, float]):
        self.market = market
        self.industries = industries
        self.industry_by_name = {str(r["name"]): r for r in industries}
        self.market_returns = market_returns
        self.scfg = {"top_n": 8, "min_today_change_pct": 0.0, "min_5d_change_pct": -1.0, "min_20d_relative_strength_pct": 0.0, "min_up_ratio": 0.45}

    def sector_status(self, sw_name: str, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        cfg = cfg or self.scfg
        ind = self.industry_by_name.get(sw_name)
        if not ind:
            return {"name": sw_name or "", "quality": "missing", "is_mainline": False, "score": 0.0, "reasons": [f"行业榜中未找到行业 {sw_name}"], "rank": None, "raw": None}
        reasons: list[str] = []
        ok = True
        if float(ind.get("zdf") or 0.0) < float(cfg.get("min_today_change_pct", 0.0)):
            ok = False; reasons.append(f"当日涨幅 {float(ind.get('zdf') or 0):+.2f}% 低于阈值")
        if float(ind.get("zdf_d5") or 0.0) < float(cfg.get("min_5d_change_pct", -1.0)):
            ok = False; reasons.append(f"5日涨幅 {float(ind.get('zdf_d5') or 0):+.2f}% 偏弱")
        if float(ind.get("rs_20d") or 0.0) < float(cfg.get("min_20d_relative_strength_pct", 0.0)):
            ok = False; reasons.append(f"20日相对沪深300 {float(ind.get('rs_20d') or 0):+.2f}% 未跑赢")
        if ind.get("up_ratio") is not None and float(ind["up_ratio"]) < float(cfg.get("min_up_ratio", 0.45)):
            ok = False; reasons.append(f"板块内上涨占比 {float(ind['up_ratio']):.0%} 低于广度要求")
        if int(ind.get("strength_rank") or 999) > int(cfg.get("top_n", 8)):
            ok = False; reasons.append(f"综合强度排名第 {ind.get('strength_rank')} 未进入前 {cfg.get('top_n', 8)}")
        if ok:
            reasons.append(f"主线板块：{sw_name} 强度第 {ind['strength_rank']} 名，当日 {float(ind.get('zdf') or 0):+.2f}%，20日相对强度 {float(ind.get('rs_20d') or 0):+.2f}%")
        return {"name": sw_name, "quality": "ok", "is_mainline": bool(ok), "score": float(ind.get("strength_score") or 0.0),
                "reasons": reasons, "rank": ind.get("strength_rank"), "raw": ind,
                "overheated": bool(ind.get("overheated")), "amount_share_slope": ind.get("amount_share_slope"),
                "fund_positive_days": ind.get("fund_positive_days")}


class V2BacktestEngine:
    """逐日构建市场/行业上下文，产出携带 v2 交易计划的信号。"""

    def __init__(self, config: dict[str, Any], ctx: Any, regime_benchmark: pd.DataFrame | None = None, *, legacy: bool = False):
        """legacy=True 时使用 V2.1 旧评分口径（backtest/v2_legacy.py）作为“重构前”对照，仅用于回测对比。"""
        self.config = config
        self.ctx = ctx
        self.legacy = bool(legacy)
        self.cfg = config["screener"]["strategies"]["mainline_leader_v2"]
        if self.legacy:
            from .v2_legacy import LegacyV21Strategy

            self.strategy: MainlineLeaderStrategy = LegacyV21Strategy()
            # 旧版没有“首次突破限流”：回测分析时关闭该过滤器，保持 before 口径一致
            import copy as _copy

            self._acfg = _copy.deepcopy(self.cfg)
            self._acfg.setdefault("breakout_filter", {})["enabled"] = False
        else:
            self.strategy = MainlineLeaderStrategy()
            self._acfg = self.cfg
        self.planner = TradePlanner(config)
        self._day_cache: dict[str, tuple[BacktestMarketContext, dict[str, Any]]] = {}
        self._ind_daily: dict[str, dict[str, float]] | None = None
        self._ind_amt_daily: dict[str, dict[str, float]] | None = None
        self._amt_total_daily: dict[str, float] | None = None
        self._all_dates: list[str] = []
        self._top3_cache: dict[str, set[str]] = {}
        self._v2_frames: dict[str, pd.DataFrame] = {}

        def _prep(df: pd.DataFrame | None) -> pd.DataFrame | None:
            if df is None or df.empty:
                return None
            b = df.copy()
            b["date"] = b["date"].astype(str).str[:10]
            b["close"] = pd.to_numeric(b["close"], errors="coerce")
            b["ma20"] = b["close"].rolling(20).mean()
            b["ma60"] = b["close"].rolling(60).mean()
            return b

        # 基准：ctx.benchmark 用于相对强度（沪深300）；regime_benchmark 用于大盘择时（上证指数，与实盘 market_filter.benchmark_code 一致）
        self.benchmark: pd.DataFrame | None = _prep(ctx.benchmark)
        _regime = _prep(regime_benchmark)
        self.regime_benchmark: pd.DataFrame | None = _regime if _regime is not None else self.benchmark

    # ---------- 行业当日涨幅（用于真实 zdf 与“连续涨幅榜前 3”冷却判定） ----------
    def _industry_daily_returns(self) -> dict[str, dict[str, float]]:
        """date -> {行业: 当日成分股平均涨跌幅%}（只用各股票已收盘日K，无未来函数）。"""
        if self._ind_daily is not None:
            return self._ind_daily
        agg: dict[str, dict[str, list[float]]] = {}
        for code in self.ctx.panel:
            f = self.ctx.frame(code)
            if f is None or f.empty or "pct_chg" not in f.columns:
                continue
            ind = self.ctx.industry_map.get(code) or "未知"
            for d, p in zip(f["date"].astype(str).str[:10], pd.to_numeric(f["pct_chg"], errors="coerce")):
                if pd.isna(p):
                    continue
                e = agg.setdefault(str(d), {}).setdefault(ind, [0.0, 0])
                e[0] += float(p); e[1] += 1
        self._ind_daily = {d: {k: v[0] / v[1] for k, v in m.items() if v[1] > 0} for d, m in agg.items()}
        return self._ind_daily

    def _industry_amount_daily(self) -> tuple[dict[str, dict[str, float]], dict[str, float]]:
        """date -> ({行业: 当日成交额}, 全样本当日总成交额)，用于行业成交额占比斜率（只用已收盘日K）。"""
        if self._ind_amt_daily is None:
            by_date: dict[str, dict[str, float]] = {}
            totals: dict[str, float] = {}
            for code in self.ctx.panel:
                f = self.ctx.frame(code)
                if f is None or f.empty:
                    continue
                ind = self.ctx.industry_map.get(code) or "未知"
                approx = pd.to_numeric(f["close"], errors="coerce") * pd.to_numeric(f["volume"], errors="coerce") * 100.0
                if "amount" in f.columns:
                    # 历史库 amount 是真实成交额（元），与复权口径无关；缺失/非正时才退回估算
                    real = pd.to_numeric(f["amount"], errors="coerce")
                    amts = real.where(real.notna() & (real > 0), approx).fillna(0.0)
                else:
                    amts = approx.fillna(0.0)
                for d, a in zip(f["date"].astype(str).str[:10], amts):
                    if a <= 0:
                        continue
                    m = by_date.setdefault(str(d), {})
                    m[ind] = m.get(ind, 0.0) + float(a)
                    totals[str(d)] = totals.get(str(d), 0.0) + float(a)
            self._ind_amt_daily = by_date
            self._amt_total_daily = totals
            self._all_dates = sorted(totals)
        return self._ind_amt_daily, self._amt_total_daily or {}

    def _amount_share_slope(self, date: str, name: str, today_amount: float, total_amount: float) -> tuple[float | None, float | None]:
        """今日成交额占比 / 过去 5 日占比均值。返回 (slope, ma5_share)；历史不足返回 (None, None)。"""
        if total_amount <= 0 or today_amount <= 0:
            return None, None
        by_date, totals = self._industry_amount_daily()
        prev = [d for d in self._all_dates if d < date][-5:]
        shares: list[float] = []
        for d in prev:
            tot = totals.get(d, 0.0)
            if tot > 0:
                shares.append((by_date.get(d) or {}).get(name, 0.0) / tot)
        if not shares:
            return None, None
        ma5 = sum(shares) / len(shares)
        if ma5 <= 0:
            return None, None
        return round((today_amount / total_amount) / ma5, 3), round(ma5, 6)

    def _top_gain_names(self, date: str) -> set[str]:
        if date not in self._top3_cache:
            daily = self._industry_daily_returns().get(date) or {}
            ranked = sorted(daily.items(), key=lambda kv: -kv[1])[:3]
            self._top3_cache[date] = {k for k, _ in ranked}
        return self._top3_cache[date]

    def _top3_streak(self, date: str, name: str, max_days: int = 10) -> int:
        """含当日在内的连续“涨幅榜前 3”天数。"""
        daily = self._industry_daily_returns()
        days = [d for d in daily if d <= date]
        days = sorted(days)[-max_days:]
        streak = 0
        for d in reversed(days):
            if name in self._top_gain_names(d):
                streak += 1
            else:
                break
        return streak

    # ---------- 市场/行业上下文 ----------
    def _market(self, date: str) -> tuple[BacktestMarketContext, dict[str, Any]]:
        if date in self._day_cache:
            return self._day_cache[date]
        rows: list[dict[str, Any]] = []
        for code, df in self.ctx.panel.items():
            idx = self.ctx.row_index(code, date)
            if idx is None or idx < 20:
                continue
            row = df.iloc[idx]
            prev = df.iloc[idx - 1] if idx > 0 else row
            close = float(row["close"]); pc = float(prev["close"]) if float(prev["close"]) > 0 else close
            high = float(row["high"])
            pct = (close / pc - 1.0) * 100.0 if pc > 0 else 0.0
            lim = _limit_pct(code, str(row.get("name", "")))
            touched = high >= pc * (1 + lim / 100.0) * 0.999
            sealed = close >= pc * (1 + lim / 100.0) * 0.999
            rows.append({"code": code, "name": str(row.get("name", "")), "close": close, "prev_close": pc, "high": high, "pct": pct,
                         "touched": touched, "sealed": sealed, "amount": _amount_of(row),
                         "industry": self.ctx.industry_map.get(code) or "未知", "idx": idx})
        total = max(1, len(rows))
        up = sum(1 for r in rows if r["pct"] > 0); down = sum(1 for r in rows if r["pct"] < 0); flat = total - up - down
        lim_up = sum(1 for r in rows if r["pct"] >= _limit_pct(r["code"], r["name"]) - 0.2)
        lim_down = sum(1 for r in rows if r["pct"] <= -(_limit_pct(r["code"], r["name"]) - 0.2))
        touched_n = sum(1 for r in rows if r["touched"])
        broken_rate = round(sum(1 for r in rows if r["touched"] and not r["sealed"]) / touched_n, 4) if touched_n > 0 else 0.0
        # 量能比：当日全市场成交额 / 过去 5 日均额（历史库有 amount 时直接用，缺失才用 收盘×量×100 估算）
        total_amt = sum(r["amount"] for r in rows)
        prev_amts = []
        for k in range(1, 6):
            s = 0.0
            for code, df in self.ctx.panel.items():
                idx = self.ctx.row_index(code, date)
                if idx is None or idx - k < 0:
                    continue
                rr = df.iloc[idx - k]
                amt = rr.get("amount")
                s += float(amt) if amt is not None and pd.notna(amt) and float(amt) > 0 else float(rr["close"]) * float(rr["volume"]) * 100.0
            prev_amts.append(s)
        prev_amts = [x for x in prev_amts if x > 0]
        vol_ratio = round(total_amt / (sum(prev_amts) / len(prev_amts)), 3) if prev_amts else None
        # 指数趋势（大盘择时用上证指数 regime_benchmark）
        bm_above20 = bm_above60 = None
        bm_close = bm_chg = None
        if self.regime_benchmark is not None:
            b = self.regime_benchmark
            hit = b[b["date"] == date]
            if not hit.empty:
                br = hit.iloc[-1]
                bm_close = float(br["close"])
                prev_hit = b[b["date"] < date]
                bm_chg = (bm_close / float(prev_hit.iloc[-1]["close"]) - 1.0) * 100.0 if not prev_hit.empty and float(prev_hit.iloc[-1]["close"]) > 0 else 0.0
                if pd.notna(br.get("ma20")):
                    bm_above20 = bm_close >= float(br["ma20"])
                if pd.notna(br.get("ma60")):
                    bm_above60 = bm_close >= float(br["ma60"])
        up_ratio = round(up / total, 4)
        adr = round(up / max(1, down), 3)
        mcfg = self.cfg.get("market", {}) or {}
        reasons: list[str] = []
        allow = True
        if bm_above20 is False:
            allow = False; reasons.append("基准指数跌破MA20")
        if bm_above20 is None:
            allow = False; reasons.append("基准指数均线缺失")
        if up_ratio < float(mcfg.get("min_up_ratio", 0.35)):
            allow = False; reasons.append(f"上涨家数占比 {up_ratio:.0%} 低于 {float(mcfg.get('min_up_ratio', 0.35)):.0%}")
        if adr < float(mcfg.get("min_advance_decline_ratio", 0.7)):
            allow = False; reasons.append(f"涨跌比 {adr:.2f} 低于 {mcfg.get('min_advance_decline_ratio', 0.7)}")
        # 回测样本只有 130 只（实盘全市场约 5500 只），涨跌停家数按样本比例换算阈值，避免样本规模造成误杀
        sample_scale = total / 5500.0
        lim_up_min = max(1, int(round(float(mcfg.get("limit_up_min", 15)) * sample_scale))) if total < 1000 else int(mcfg.get("limit_up_min", 15))
        lim_down_max = max(1, int(round(float(mcfg.get("limit_down_max", 60)) * sample_scale))) if total < 1000 else int(mcfg.get("limit_down_max", 60))
        if lim_down > lim_down_max:
            allow = False; reasons.append(f"跌停家数 {lim_down} 偏多")
        if lim_up < lim_up_min:
            allow = False; reasons.append(f"涨停家数 {lim_up} 低于情绪下限 {lim_up_min}")
        score = 0.0
        if bm_above20 is not None:
            score += 25.0 if bm_above20 else 0.0
            score += 15.0 if bm_above60 else 0.0
            score += 10.0 * max(0.0, min(1.0, ((bm_chg or 0.0) + 1.5) / 3.0))
        score += 20.0 * max(0.0, min(1.0, up_ratio / 0.7))
        lim_up_ref = max(1.0, 60.0 * (total / 5500.0)) if total < 1000 else 60.0
        lim_down_ref = max(1.0, 80.0 * (total / 5500.0)) if total < 1000 else 80.0
        score += 15.0 * max(0.0, min(1.0, lim_up / lim_up_ref))
        score += 10.0 * max(0.0, 1.0 - lim_down / lim_down_ref)
        score = round(min(100.0, score), 1)
        regime = "bull" if (allow and score >= 70) else ("range" if allow else "weak")
        dip_reasons: list[str] = []
        min_vol_ratio = float(mcfg.get("min_volume_ratio_5d", 0.90))
        if vol_ratio is not None and vol_ratio < min_vol_ratio:
            if regime == "bull":
                regime = "range"
            dip_reasons.append(f"量能过滤：成交额为近5日均额 {vol_ratio:.2f} 倍（<{min_vol_ratio:g}），缩量禁止追高")
        if broken_rate is not None and broken_rate > float(mcfg.get("max_broken_board_rate", 0.35)):
            dip_reasons.append(f"炸板率 {broken_rate:.0%} 情绪退潮，强制低吸")
        if allow and (score < float(mcfg.get("dip_only_score_below", 60.0)) or up_ratio < float(mcfg.get("dip_only_up_ratio_below", 0.45))):
            dip_reasons.append(f"震荡偏弱（市场分 {score:.1f}，上涨占比 {up_ratio:.0%}），只做低吸")
        market = {
            "quality": "ok", "regime": regime, "score": score, "allow_long": bool(allow), "block_reasons": reasons,
            "force_dip_only": bool(dip_reasons), "dip_only_reasons": dip_reasons,
            "volume_ratio_5d": vol_ratio, "broken_board_rate": broken_rate,
            "breadth": {"up": up, "down": down, "flat": flat, "up_ratio": up_ratio, "advance_decline_ratio": adr,
                        "limit_up": lim_up, "limit_down": lim_down, "broken_board_rate": broken_rate, "volume_ratio_5d": vol_ratio},
            "indices": [{"symbol": "benchmark", "name": "基准", "price": bm_close, "change_pct": bm_chg, "above_ma20": bm_above20, "above_ma60": bm_above60}] if bm_close else [],
            "summary": f"回测市场：涨/跌 {up}/{down}（上涨占比 {up_ratio:.0%}），涨停 {lim_up}、跌停 {lim_down}，量能比 {vol_ratio if vol_ratio is not None else '—'}，炸板率 {broken_rate:.0%}" + ("；" + "；".join(dip_reasons) if dip_reasons else ""),
        }
        # 行业强度：按成分股等权平均 ret20/ret5/ret60 与上涨占比、资金流（回测无资金流，以成交额占比斜率代理）
        ind_stats: dict[str, dict[str, Any]] = {}
        for r in rows:
            f = self.ctx.frame(r["code"])
            row = f.iloc[r["idx"]]
            ret20 = float(row["ret20"]) if pd.notna(row["ret20"]) else 0.0
            ret5 = float(row["ret5"]) if pd.notna(row["ret5"]) else 0.0
            ret60 = float(row["ret60"]) if pd.notna(row["ret60"]) else 0.0
            st = ind_stats.setdefault(r["industry"], {"rets20": [], "rets5": [], "rets60": [], "up": 0, "n": 0, "amount": 0.0})
            st["rets20"].append(ret20); st["rets5"].append(ret5); st["rets60"].append(ret60)
            ma20_val = row["ma20"]
            st["up"] += int(r["close"] > float(ma20_val)) if pd.notna(ma20_val) else 0
            st["n"] += 1; st["amount"] += r["amount"]
        bm_ret20 = 0.0
        if self.benchmark is not None:
            b = self.benchmark
            hit = b[b["date"] == date]
            prev20 = b[b["date"] < date]
            if not hit.empty and len(prev20) >= 20:
                c0 = float(prev20.iloc[-20]["close"])
                if c0 > 0:
                    bm_ret20 = (float(hit.iloc[-1]["close"]) / c0 - 1.0) * 100.0
        inds: list[dict[str, Any]] = []
        total_ind_amt = sum(st["amount"] for st in ind_stats.values()) or 1.0
        daily_ret = self._industry_daily_returns().get(date) or {}
        for name, st in ind_stats.items():
            avg20 = sum(st["rets20"]) / max(1, len(st["rets20"]))
            avg5 = sum(st["rets5"]) / max(1, len(st["rets5"]))
            avg60 = sum(st["rets60"]) / max(1, len(st["rets60"]))
            rs20 = avg20 - bm_ret20
            up_ratio_ind = st["up"] / max(1, st["n"])
            # 当日涨幅：成分股当日涨跌幅等权均值（与腾讯行业榜 zdf 同口径；缺失才退回 avg5/5）
            zdf_today = float(daily_ret.get(name, avg5 / 5.0))
            # 成交额占比斜率：今日行业成交额占比 / 过去 5 日占比均值（只用 <= date 的历史，无未来函数）
            today_share = st["amount"] / total_ind_amt
            slope, ma5_share = self._amount_share_slope(date, name, st["amount"], total_ind_amt)
            # 行业强度评分（与实盘同口径）：当日10% / 5日相对20% / 20日相对25% / 广度20% / 资金15% / 虹吸斜率10%
            # 回测无主力资金数据：资金分按中性 0.5 计（不奖惩），虹吸斜率有历史时按 1.0~1.5 满分、偏离递减
            s_today = max(0.0, min(1.0, (zdf_today + 1.0) / 3.0))
            s_rs5 = max(0.0, min(1.0, ((avg5 - bm_ret20 / 4.0) + 3.0) / 6.0))
            s_rs20 = max(0.0, min(1.0, (rs20 + 5.0) / 12.0))
            s_up = up_ratio_ind
            s_fund = 0.5
            if slope is None:
                strength = round(100.0 * (0.10 * s_today + 0.20 * s_rs5 + 0.25 * s_rs20 + 0.20 * s_up + 0.25 * s_fund), 2)
            else:
                if slope <= 1.0:
                    s_share = max(0.0, (slope - 0.8) / 0.2)
                elif slope <= 1.5:
                    s_share = 1.0
                else:
                    s_share = max(0.0, 1.0 - (slope - 1.5) / 1.5)
                strength = round(100.0 * (0.10 * s_today + 0.20 * s_rs5 + 0.25 * s_rs20 + 0.20 * s_up + 0.15 * s_fund + 0.10 * s_share), 2)
            streak = self._top3_streak(date, name)
            inds.append({"name": name, "zdf": round(zdf_today, 2), "zdf_d5": round(avg5, 2), "zdf_d20": round(avg20, 2), "zdf_d60": round(avg60, 2),
                         "rs_20d": round(rs20, 2), "rs_5d": round(avg5 - bm_ret20 / 4.0, 2), "up_ratio": round(up_ratio_ind, 4),
                         "strength_score": strength, "main_net_inflow": None, "main_net_inflow_5d": None,
                         # 历史库无主力资金流字段：None 表示“不可观测”，避免被误当成 0（净流出）参与判断
                         "fund_positive_days": None,
                         "overheated": bool(up_ratio_ind > 0.85 and streak >= 2), "top_gain_streak": streak,
                         "amount_share_slope": slope, "amount_share_ma5": ma5_share,
                         "turnover_share": round(today_share, 6)})
        inds.sort(key=lambda x: -x["strength_score"])
        for i, x in enumerate(inds, start=1):
            x["strength_rank"] = i
        mkt_ret = {"ret5": 0.0, "ret20": bm_ret20, "ret60": 0.0}
        if self.benchmark is not None:
            b = self.benchmark
            hit = b[b["date"] == date]; prev = b[b["date"] < date]
            if not hit.empty and len(prev) >= 60:
                c = float(hit.iloc[-1]["close"])
                mkt_ret = {"ret5": (c / float(prev.iloc[-5]["close"]) - 1.0) * 100.0 if len(prev) >= 5 else 0.0,
                           "ret20": (c / float(prev.iloc[-20]["close"]) - 1.0) * 100.0, "ret60": (c / float(prev.iloc[-60]["close"]) - 1.0) * 100.0}
        bmctx = BacktestMarketContext(market, inds, mkt_ret)
        # 计划层 regime：与实盘 AppService.market_regime 的字段契约一致（allow_new_positions / max_total_position_pct /
        # force_dip_only）。市场广度不满足做多条件时 allow_new_positions=False、总仓位上限 0；否则按市场分给常规上限。
        regime_out = {"state": ("risk_on" if allow else "empty") if regime != "range" else "risk_on",
                      "max_total_position_pct": 80.0 if allow else 0.0,
                      "allow_new_positions": bool(allow),
                      "label": ("强势做多" if regime == "bull" else ("震荡偏强" if regime == "range" else "弱势空仓")) + ("·仅低吸" if dip_reasons else ""),
                      "force_dip_only": bool(dip_reasons), "dip_only_reasons": dip_reasons, "as_of": date, "trade_date": date}
        self._day_cache[date] = (bmctx, regime_out)
        return bmctx, regime_out

    # ---------- 每日信号 ----------
    def _v2_frame(self, code: str) -> pd.DataFrame:
        fr = self._v2_frames.get(code)
        if fr is None:
            atr_period = int((self._acfg.get("risk") or {}).get("atr_period", 14))
            f = self.ctx.frame(code)
            # ctx.frame 已是 compute_v2_frame(df)（默认 atr_period=14）的结果；
            # 默认口径下直接复用，避免对全样本再做一次重复滚动计算（省一倍内存与约 1~2 分钟 CPU）。
            fr = f if int(atr_period) == 14 else compute_v2_frame(f, atr_period)
            self._v2_frames[code] = fr
        return fr

    def _passes_v25_prefilter(self, a: dict[str, Any], idx: int) -> bool:
        """V2.5 开启时的廉价必要条件预筛（与 analyze_frame/evaluate_one 的判定严格一致）。

        V2.5 回测里 evaluate_one 只保留 stage=="pullback" 的标的；而 stage=="pullback" 需要
        trend_ok 且 V2.5 回踩形态成立。这里先用 numpy 数组判掉必然不满足趋势 / 缩量 / 止跌 /
        成交额 / 涨幅硬门槛的股票，避免对其调用昂贵的 analyze_frame（只读 idx 及之前，无未来函数）。
        任何一项不满足都只代表"必然不是候选"，因此不会改变最终信号集合。
        """
        close = float(a["close"][idx])
        if not (close > 0.0):
            return False
        ma5 = float(a["ma5"][idx]); ma10 = float(a["ma10"][idx])
        ma20 = float(a["ma20"][idx]); ma60 = float(a["ma60"][idx])
        if any(math.isnan(x) for x in (ma5, ma10, ma20, ma60)):
            return False
        tcfg = self._acfg.get("trend", {}) or {}
        if tcfg.get("require_price_above_ma20", True) and close < ma20:
            return False
        if tcfg.get("require_price_above_ma60", True) and close < ma60:
            return False
        if tcfg.get("require_ma_alignment", True) and not (ma5 >= ma10 >= ma20):
            return False
        sd20 = int(tcfg.get("ma20_slope_days", 5))
        sd60 = int(tcfg.get("ma60_slope_days", 10))
        if idx - max(sd20, sd60) < 0:
            return False
        ma20_prev = float(a["ma20"][idx - sd20])
        ma60_prev = float(a["ma60"][idx - sd60])
        ma20_slope = (ma20 / ma20_prev - 1.0) * 100.0 / sd20 if ma20_prev > 0 else 0.0
        ma60_slope = (ma60 / ma60_prev - 1.0) * 100.0 / sd60 if ma60_prev > 0 else 0.0
        if ma20_slope < float(tcfg.get("ma20_slope_min_pct", 0.05)):
            return False
        if ma60_slope < float(tcfg.get("ma60_slope_min_pct", -0.02)):
            return False
        pcfg = ((self._acfg.get("v25") or {}).get("pullback") or {})
        vr_raw = float(a["volume_ratio_20"][idx])
        vr = vr_raw if not math.isnan(vr_raw) else 0.0
        if vr > float(pcfg.get("shrink_volume_max", 1.0)):
            return False
        lower_raw = float(a["lower_shadow_ratio"][idx])
        lower = lower_raw if not math.isnan(lower_raw) else 0.0
        if not (close > float(a["open"][idx]) or lower >= float(pcfg.get("min_lower_shadow_ratio", 0.8))):
            return False
        if not (float(a["low"][idx]) > 0.0):
            return False
        # evaluate_one 的静态硬门槛（rec 中 turnover_rate=8.0、float_market_cap=8e9 恒通过）
        hcfg = self.cfg.get("hard_filters", {}) or {}
        # 成交额优先用真实 amount（与复权口径无关）；后复权价×量会放大成交额，不能用来估算
        amt_raw = float(a["amount"][idx]) if "amount" in a else 0.0
        amount = amt_raw if (not math.isnan(amt_raw) and amt_raw > 0.0) else close * float(a["volume"][idx]) * 100.0
        if amount < float(hcfg.get("min_amount_yuan", 1e8)):
            return False
        chg = float(a["pct_chg"][idx])
        if chg > float(hcfg.get("max_change_pct", 9.8)):
            return False
        upper = round(float(a["upper_shadow_ratio"][idx]), 2)
        if chg > 3.0 and upper > float(hcfg.get("exclude_upper_shadow_pct", 4.5)):
            return False
        return True

    def generate(self, date: str, *, details: bool = False) -> list[dict[str, Any]]:
        bmctx, regime = self._day(date)
        if not bmctx.market.get("allow_long", False):
            return []
        out: list[dict[str, Any]] = []
        # 行业内分位：用当日全样本（所有股票）的 ret20 排名
        ind_peers: dict[str, list[float]] = {}
        all_rows: list[tuple[str, int, float]] = []
        for code, df in self.ctx.panel.items():
            idx = self.ctx.row_index(code, date)
            if idx is None or idx < 70:
                continue
            a = self.ctx.arrays(code)
            if not a:
                continue
            r20_raw = float(a["ret20"][idx])
            r20 = r20_raw if not math.isnan(r20_raw) else 0.0
            ind = self.ctx.industry_map.get(code) or "未知"
            ind_peers.setdefault(ind, []).append(r20)
            all_rows.append((code, idx, r20))
        v25_on = bool((self.cfg.get("v25") or {}).get("enabled"))
        for code, idx, r20 in all_rows:
            if v25_on and not self._passes_v25_prefilter(self.ctx.arrays(code), idx):
                continue
            ind = self.ctx.industry_map.get(code) or "未知"
            peers = ind_peers.get(ind) or []
            perc = round(sum(1 for x in peers if x <= r20) / len(peers), 4) if peers else None
            f = self._v2_frame(code)
            row = f.iloc[idx]
            metrics = analyze_frame(f, idx, self._acfg)
            if metrics is None:
                continue
            name = str(row.get("name", code))
            amt_raw = row.get("amount")
            rec_amount = (float(amt_raw) if (amt_raw is not None and pd.notna(amt_raw) and float(amt_raw) > 0)
                          else float(row["close"]) * float(row["volume"]) * 100.0)
            rec = {
                "code": code, "name": name, "price": float(row["close"]), "change_pct": float(row.get("pct_chg", 0.0) or 0.0),
                "amount": rec_amount, "turnover_rate": 8.0, "float_market_cap": 8e9,
                "stale": False, "adjust": "qfq", "sw_industry": ind,
                "volume_ratio_20": metrics.get("volume_ratio_20"), "volume": row["volume"],
                "leader_percentile": perc,
                **metrics,
            }
            res = self.strategy.evaluate_one(rec, self.cfg, bmctx)
            if res is None:
                continue
            plan = self.planner.build_plan(res, regime)
            sub = (res.get("metrics") or {}).get("sub_scores") or {}
            # 返回全部通过六维评估的候选（含不可执行的观察档），供执行引擎只执行 actionable、
            # 供 factor_ic_analysis 用更大的候选样本检验六维子因子有效性。
            sig = {"code": code, "name": name, "score": res["score"], "reason": (res.get("reasons") or [""])[0][:80],
                   "stage": rec.get("stage"), "plan": plan, "factors": sub,
                   "executable": bool(plan.get("actionable")), "entry_mode": plan.get("entry_mode")}
            if details:
                sig["metrics"] = res.get("metrics") or {}
            out.append(sig)
        out.sort(key=lambda x: -x["score"])
        return out

    def _day(self, date: str):
        return self._market(date)
