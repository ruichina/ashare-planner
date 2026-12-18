"""四套对照策略的历史信号生成（全部只用当日及之前的数据，无未来函数）。

策略A：原版量价突破（基线，旧版规则）
策略B：趋势启动（MA20/MA60 趋势改善、价格突破整理区、量能配合）
策略C：主线龙头（市场环境 + 主线板块 + 个股相对强度/行业内领先）
策略D：突破后回踩（突破后缩量整理、关键支撑有效、再次放量上行）

输入：stock_panel（dict[code] -> DataFrame(date, open, high, low, close, volume, amount, turnover_rate?, pct_chg?, name)），
       industry_map（code -> 申万一级行业名），calendar（交易日列表），benchmark（沪深300 日K DataFrame 或 None）。
每个策略的 generate(day_index, ctx) 返回当日选中的 code 列表（带评分/理由）。
"""

from __future__ import annotations

from typing import Any, Callable

import pandas as pd

from ashare_planner.screener.v2_analysis import analyze_stock, compute_v2_frame, detect_breakout


class StrategyContext:
    """回测上下文：面板数据、交易日历、行业归属、基准收益。"""

    def __init__(self, panel: dict[str, pd.DataFrame], industry_map: dict[str, str], calendar: list[str], config: dict[str, Any],
                 benchmark: pd.DataFrame | None = None):
        self.panel = panel
        self.industry_map = industry_map
        self.calendar = calendar
        self.config = config
        self.benchmark = benchmark
        self.day_index: dict[str, int] = {d: i for i, d in enumerate(calendar)}
        self._frames: dict[str, pd.DataFrame] = {}
        # 基准收益（用于相对强度）
        self.bench_returns: dict[str, dict[str, float]] = {}
        if benchmark is not None and not benchmark.empty:
            b = benchmark.copy()
            b["date"] = b["date"].astype(str).str[:10]
            c = pd.to_numeric(b["close"], errors="coerce")
            for i, d in enumerate(b["date"]):
                if i >= 60:
                    self.bench_returns[d] = {"ret5": (c.iloc[i] / c.iloc[i - 5] - 1) * 100, "ret20": (c.iloc[i] / c.iloc[i - 20] - 1) * 100,
                                             "ret60": (c.iloc[i] / c.iloc[i - 60] - 1) * 100}

    def frame(self, code: str) -> pd.DataFrame | None:
        if code not in self._frames:
            df = self.panel.get(code)
            if df is None or df.empty:
                self._frames[code] = None  # type: ignore[assignment]
            else:
                f = compute_v2_frame(df)
                f["date"] = f["date"].astype(str).str[:10]
                self._frames[code] = f
        return self._frames[code]

    def row_index(self, code: str, date: str) -> int | None:
        df = self.frame(code)
        if df is None:
            return None
        idx = df.index[df["date"] == date]
        if len(idx) == 0:
            return None
        return int(idx[-1])


class BaseStrategy:
    name = "base"
    label = "base"

    def __init__(self, config: dict[str, Any]):
        self.config = config

    def generate(self, date: str, ctx: StrategyContext) -> list[dict[str, Any]]:
        raise NotImplementedError


# ============================ 策略A：原版量价突破（基线） ============================
class StrategyAVolumeBreakout(BaseStrategy):
    name = "A_volume_breakout"
    label = "策略A 原版量价突破（基准）"

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        st = config["screener"]["strategies"].get("volume_price_breakout", {})
        self.cfg = st

    def generate(self, date: str, ctx: StrategyContext) -> list[dict[str, Any]]:
        c = self.cfg
        out: list[dict[str, Any]] = []
        for code, df in ctx.panel.items():
            idx = ctx.row_index(code, date)
            if idx is None or idx < 65:
                continue
            row = ctx.frame(code).iloc[idx]
            prev = ctx.frame(code).iloc[idx - 1]
            close, high, low, open_ = float(row["close"]), float(row["high"]), float(row["low"]), float(row["open"])
            ma5, ma10, ma20, ma60 = float(row["ma5"]), float(row["ma10"]), float(row["ma20"]), float(row["ma60"])
            if any(pd.isna(x) for x in (ma5, ma10, ma20, ma60)):
                continue
            pct_chg = (close / float(prev["close"]) - 1) * 100
            vr = float(row["volume_ratio_5"]) if pd.notna(row["volume_ratio_5"]) else 0.0
            above = (close / ma20 - 1) * 100
            if above < float(c.get("min_above_ma20_pct", 0.0)) or above > float(c.get("max_distance_from_ma20_pct", 15.0)):
                continue
            if c.get("require_ma_alignment", True) and not (ma5 >= ma10 >= ma20):
                continue
            if int(row["days_above_ma20"]) < int(c.get("min_days_above_ma20", 3)):
                continue
            if not (float(c.get("min_change_pct", 1.0)) <= pct_chg <= float(c.get("max_change_pct", 9.5))):
                continue
            if not (float(c.get("volume_ratio_min", 1.5)) <= vr <= float(c.get("volume_ratio_max", 5.0))):
                continue
            if c.get("require_volume_up", True) and not (float(row["volume"]) > float(prev["volume"])):
                continue
            # 基线无换手/成交额/市值历史字段时用收盘价×量估算成交额（元）
            amount = float(row.get("amount") or 0) or close * float(row["volume"]) * 100
            if amount < float(c.get("min_amount_yuan", 1e8)):
                continue
            out.append({"code": code, "name": str(row.get("name", code)), "score": round(50 + above + vr * 5, 2),
                        "reason": f"A类量价突破：涨幅{pct_chg:.2f}% 量比{vr:.2f} 高于MA20 {above:.1f}%", "stage": "volume_breakout"})
        out.sort(key=lambda x: -x["score"])
        return out[: int(c.get("max_candidates", 20))]


# ============================ 策略B：趋势启动 ============================
class StrategyBTrendStart(BaseStrategy):
    name = "B_trend_start"
    label = "策略B 趋势启动"

    def generate(self, date: str, ctx: StrategyContext) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for code, df in ctx.panel.items():
            idx = ctx.row_index(code, date)
            if idx is None or idx < 65:
                continue
            f = ctx.frame(code)
            row, prev = f.iloc[idx], f.iloc[idx - 1]
            close = float(row["close"])
            ma5, ma10, ma20, ma60 = float(row["ma5"]), float(row["ma10"]), float(row["ma20"]), float(row["ma60"])
            if any(pd.isna(x) for x in (ma5, ma10, ma20, ma60)):
                continue
            # 趋势方向：MA20 斜率转正且 MA60 不再明显向下
            ma20_prev5 = float(f["ma20"].iloc[idx - 5]); ma60_prev10 = float(f["ma60"].iloc[idx - 10])
            if pd.isna(ma20_prev5) or pd.isna(ma60_prev10):
                continue
            slope20 = (ma20 / ma20_prev5 - 1) / 5
            slope60 = (ma60 / ma60_prev10 - 1) / 10
            if slope20 < 0.0005 or slope60 < -0.0002:
                continue
            if close < ma60 or close < ma20 or ma5 < ma10 or ma10 < ma20:
                continue
            above = (close / ma20 - 1) * 100
            if above > 10.0:
                continue
            # 突破整理区：收盘创近20日新高（前一日20日高点）
            prior_high = float(f["high"].iloc[idx - 20: idx].max())
            if close < prior_high * 1.002:
                continue
            vr = float(row["volume_ratio_20"]) if pd.notna(row["volume_ratio_20"]) else 0.0
            if vr < 1.3:
                continue
            ret20 = float(row["ret20"]) if pd.notna(row["ret20"]) else 0.0
            if ret20 > 40.0:
                continue
            out.append({"code": code, "name": str(row.get("name", code)), "score": round(50 + slope20 * 1000 + vr * 6 + (5 - min(5, above)), 2),
                        "reason": f"B类趋势启动：MA20斜率{slope20*100:.3f}%/日 MA60斜率{slope60*100:.3f}%/日 突破20日高点 {prior_high:.2f} 量比{vr:.2f}",
                        "stage": "trend_start"})
        out.sort(key=lambda x: -x["score"])
        return out[:15]


# ============================ 策略C：主线龙头 ============================
class StrategyCMainlineLeader(BaseStrategy):
    name = "C_mainline_leader"
    label = "策略C 主线龙头"

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        self.v2 = config["screener"]["strategies"]["mainline_leader_v2"]

    def generate(self, date: str, ctx: StrategyContext) -> list[dict[str, Any]]:
        """当日：按行业聚合成分股 20 日收益与相对基准强度 → 选主线行业 → 行业内选相对强度前 20% 且趋势向上个股。"""
        # 行业强度（用成分股等权平均超额收益近似板块相对强度；广度=站上MA20占比；资金不可得时用成交额放量）
        ind_stats: dict[str, dict[str, Any]] = {}
        stock_rows: list[dict[str, Any]] = []
        for code, df in ctx.panel.items():
            idx = ctx.row_index(code, date)
            if idx is None or idx < 65:
                continue
            f = ctx.frame(code); row = f.iloc[idx]
            close = float(row["close"]); ma20 = float(row["ma20"]); ma60 = float(row["ma60"])
            if pd.isna(ma20) or pd.isna(ma60):
                continue
            ret20 = float(row["ret20"]) if pd.notna(row["ret20"]) else 0.0
            ret5 = float(row["ret5"]) if pd.notna(row["ret5"]) else 0.0
            ind = ctx.industry_map.get(code) or "未知"
            st = ind_stats.setdefault(ind, {"rets": [], "above": 0, "n": 0, "vol_ratio": []})
            st["rets"].append(ret20); st["n"] += 1; st["above"] += int(close > ma20)
            vr = float(row["volume_ratio_20"]) if pd.notna(row["volume_ratio_20"]) else 0.0
            st["vol_ratio"].append(vr)
            stock_rows.append({"code": code, "ind": ind, "ret20": ret20, "ret5": ret5, "close": close, "ma5": float(row["ma5"]), "ma10": float(row["ma10"]),
                               "ma20": ma20, "ma60": ma60, "vr": vr, "above": (close / ma20 - 1) * 100, "idx": idx, "f": f,
                               "ret60": float(row["ret60"]) if pd.notna(row["ret60"]) else 0.0})
        br = ctx.bench_returns.get(date, {})
        bench20 = br.get("ret20", 0.0)
        for ind, st in ind_stats.items():
            avg_ret = sum(st["rets"]) / max(1, len(st["rets"]))
            st["avg_ret20"] = avg_ret; st["rs20"] = avg_ret - bench20
            st["up_ratio"] = st["above"] / max(1, st["n"])
            st["score"] = 0.6 * st["rs20"] + 20.0 * st["up_ratio"] + 0.3 * (sum(st["vol_ratio"]) / max(1, len(st["vol_ratio"])))
        ranked = sorted(ind_stats.items(), key=lambda kv: -kv[1]["score"])
        mainline = {ind for ind, st in ranked[:8] if st["rs20"] >= 0.0 and st["up_ratio"] >= 0.45 and st["score"] > 0}
        out: list[dict[str, Any]] = []
        for ind in mainline:
            peers = [r for r in stock_rows if r["ind"] == ind]
            peers.sort(key=lambda r: -(0.5 * r["ret20"] + 0.2 * r["ret5"] + 0.3 * r["ret60"]))
            top_n = max(1, int(len(peers) * 0.2))
            for rank, r in enumerate(peers[:top_n], start=1):
                if r["close"] < r["ma20"] or r["ma60"] <= 0:
                    continue
                ma20_prev5 = float(r["f"]["ma20"].iloc[r["idx"] - 5])
                if pd.isna(ma20_prev5) or r["ma20"] <= ma20_prev5:
                    continue
                excess_mkt = r["ret20"] - bench20
                if excess_mkt < 0:
                    continue
                if r["above"] > 12.0:
                    continue
                st = ind_stats[ind]
                score = round(min(100.0, 40 + 0.5 * min(30, excess_mkt) + 15 * (1 - rank / max(1, len(peers))) + 15 * st["up_ratio"]), 2)
                out.append({"code": r["code"], "name": str(ctx.frame(r["code"]).iloc[r["idx"]].get("name", r["code"])), "score": score,
                            "reason": f"C类主线龙头：行业{ind} 强度第{[x[0] for x in ranked].index(ind)+1} 20日超额{excess_mkt:+.1f}% 行业内排名{rank}/{len(peers)}",
                            "stage": "mainline_leader", "industry": ind})
        out.sort(key=lambda x: -x["score"])
        return out[:10]


# ============================ 策略D：突破后回踩 ============================
class StrategyDPullback(BaseStrategy):
    name = "D_pullback"
    label = "策略D 突破后回踩"

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        self.v2 = config["screener"]["strategies"]["mainline_leader_v2"]

    def generate(self, date: str, ctx: StrategyContext) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for code, df in ctx.panel.items():
            idx = ctx.row_index(code, date)
            if idx is None or idx < 65:
                continue
            f = ctx.frame(code)
            row = f.iloc[idx]
            close = float(row["close"]); ma5, ma10, ma20, ma60 = float(row["ma5"]), float(row["ma10"]), float(row["ma20"]), float(row["ma60"])
            if any(pd.isna(x) for x in (ma5, ma10, ma20, ma60)):
                continue
            if close < ma20 or close < ma60 or not (ma5 >= ma10 >= ma20):
                continue
            above = (close / ma20 - 1) * 100
            if above > 10.0:
                continue
            # 过去 3~10 日内存在放量突破前 20 日高点的日子
            bo_day = None
            for j in range(idx - 3, max(idx - 11, 19), -1):
                r = f.iloc[j]
                if pd.isna(r["volume_ratio_20"]):
                    continue
                prior_high = float(f["high"].iloc[j - 20: j].max())
                if float(r["close"]) >= prior_high * 1.002 and float(r["volume_ratio_20"]) >= 1.8:
                    bo_day = j; bo_high = prior_high; break
            if bo_day is None:
                continue
            bo_high = float(f["high"].iloc[bo_day - 20: bo_day].max())
            # 突破后回踩：当前最低接近突破位/MA10 支撑（±3%），收盘守住，量能收缩
            support = max(bo_high, ma10)
            low_today = float(row["low"])
            if not (support * 0.97 <= low_today <= support * 1.04):
                continue
            if close < support * 0.985:
                continue
            vr = float(row["volume_ratio_20"]) if pd.notna(row["volume_ratio_20"]) else 1.0
            if vr > 0.9:
                continue
            cp = float(row["close_position"]) if pd.notna(row["close_position"]) else 0.5
            if cp < 0.4:
                continue
            # 突破后没有出现放量派发大跌
            seg = f.iloc[bo_day + 1: idx + 1]
            if len(seg) and float(seg["low"].min()) < bo_high * 0.94:
                continue
            score = round(50 + (1 - vr) * 25 + cp * 15 + (10 - min(10, abs(above))), 2)
            out.append({"code": code, "name": str(row.get("name", code)), "score": score,
                        "reason": f"D类突破回踩：{idx-bo_day}日前突破{bo_high:.2f} 今日回踩{support:.2f}缩量(vr{vr:.2f})企稳 收盘位置{cp:.2f}",
                        "stage": "pullback"})
        out.sort(key=lambda x: -x["score"])
        return out[:10]


STRATEGIES: dict[str, Callable[[dict[str, Any]], BaseStrategy]] = {
    "A": StrategyAVolumeBreakout, "B": StrategyBTrendStart, "C": StrategyCMainlineLeader, "D": StrategyDPullback,
}
