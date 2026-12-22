"""四套对照策略的历史信号生成（全部只用当日及之前的数据，无未来函数）。

策略A：原版量价突破（基线，旧版规则）
策略B：趋势启动（MA20/MA60 趋势改善、价格突破整理区、量能配合）
策略C：主线龙头（市场环境 + 主线板块 + 个股相对强度/行业内领先）
策略D：突破后回踩（突破后缩量整理、关键支撑有效、再次放量上行）

输入：stock_panel（dict[code] -> DataFrame(date, open, high, low, close, volume, amount, turnover_rate?, pct_chg?, name)），
       industry_map（code -> 申万一级行业名），calendar（交易日列表），benchmark（沪深300 日K DataFrame 或 None）。
每个策略的 generate(day_index, ctx) 返回当日选中的 code 列表（带评分/理由）。

性能说明：信号计算逐股 × 逐日访问 `f.iloc[idx]` 构造 pandas Series 的开销约为
0.3ms/次，全样本会被放大到小时级。`StrategyContext.arrays(code)` 把每只股票用到的
列一次性转为 numpy 数组，A–D 在 numpy 标量上计算，输出与原实现逐字段一致。
"""

from __future__ import annotations

import math
from typing import Any, Callable

import numpy as np
import pandas as pd

from ashare_planner.screener.v2_analysis import analyze_stock, compute_v2_frame, detect_breakout

_ARRAY_COLS = ("open", "high", "low", "close", "volume", "ma5", "ma10", "ma20", "ma60",
               "volume_ratio_5", "volume_ratio_20", "days_above_ma20", "ret5", "ret20", "ret60",
               "close_position", "amount", "high_5", "high_20", "pct_chg",
               "upper_shadow_ratio", "lower_shadow_ratio")


class StrategyContext:
    """回测上下文：面板数据、交易日历、行业归属、基准收益。"""

    def __init__(self, panel: dict[str, pd.DataFrame], industry_map: dict[str, str], calendar: list[str], config: dict[str, Any],
                 benchmark: pd.DataFrame | None = None, *, frame_cache: dict[str, pd.DataFrame] | None = None):
        self.panel = panel
        self.industry_map = industry_map
        self.calendar = calendar
        self.config = config
        self.benchmark = benchmark
        self.day_index: dict[str, int] = {d: i for i, d in enumerate(calendar)}
        # frame_cache：可选的跨上下文共享缓存（同一份面板下代码→compute_v2_frame 结果与日历无关）。
        # runner 在一次完整回测（run / walk_forward / holdout）内共享同一缓存，避免为每一折/每个策略
        # 重建全样本因子帧；不传时各上下文独立缓存。
        self._frames: dict[str, pd.DataFrame] = frame_cache if frame_cache is not None else {}
        self._arrays: dict[str, dict[str, Any]] = {}
        # 每只股票的 date -> 行号缓存：原实现用 df["date"]==date 的布尔掩码，
        # 单次 0.4ms 量级，但 2000 只股票 × 500 个评估日 × 每天多次调用会放大到数十分钟。
        self._date_rows: dict[str, dict[str, int]] = {}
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

    def arrays(self, code: str) -> dict[str, Any]:
        """按股票缓存的 numpy 列视图（由 frame(code) 一次性转换，数值与 DataFrame 逐元素相同）。"""
        a = self._arrays.get(code)
        if a is None:
            f = self.frame(code)
            if f is None or f.empty:
                a = {}
            else:
                a = {}
                for col in _ARRAY_COLS:
                    if col in f.columns:
                        a[col] = f[col].to_numpy(dtype=float, na_value=np.nan)
                a["name"] = f["name"].to_numpy(dtype=object) if "name" in f.columns else None
            self._arrays[code] = a
        return a

    def row_index(self, code: str, date: str) -> int | None:
        rows = self._date_rows.get(code)
        if rows is None:
            df = self.panel.get(code)
            if df is None or df.empty:
                self._date_rows[code] = {}
                return None
            rows = {str(d)[:10]: i for i, d in enumerate(df["date"].astype(str).tolist())}
            self._date_rows[code] = rows
        return rows.get(date)


def _name_of(a: dict[str, Any], idx: int, code: str) -> str:
    names = a.get("name")
    if names is None:
        return code
    v = names[idx]
    return str(v)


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
        min_above = float(c.get("min_above_ma20_pct", 0.0))
        max_above = float(c.get("max_distance_from_ma20_pct", 15.0))
        require_align = bool(c.get("require_ma_alignment", True))
        min_days = int(c.get("min_days_above_ma20", 3))
        min_chg = float(c.get("min_change_pct", 1.0))
        max_chg = float(c.get("max_change_pct", 9.5))
        vr_min = float(c.get("volume_ratio_min", 1.5))
        vr_max = float(c.get("volume_ratio_max", 5.0))
        require_up = bool(c.get("require_volume_up", True))
        min_amount = float(c.get("min_amount_yuan", 1e8))
        max_candidates = int(c.get("max_candidates", 20))
        out: list[dict[str, Any]] = []
        for code in ctx.panel:
            idx = ctx.row_index(code, date)
            if idx is None or idx < 65:
                continue
            a = ctx.arrays(code)
            if not a:
                continue
            close = float(a["close"][idx])
            prev_close = float(a["close"][idx - 1])
            if math.isnan(close) or close <= 0 or math.isnan(prev_close) or prev_close <= 0:
                continue
            ma5, ma10, ma20, ma60 = float(a["ma5"][idx]), float(a["ma10"][idx]), float(a["ma20"][idx]), float(a["ma60"][idx])
            if math.isnan(ma5) or math.isnan(ma10) or math.isnan(ma20) or math.isnan(ma60):
                continue
            pct_chg = (close / prev_close - 1) * 100
            vr_raw = float(a["volume_ratio_5"][idx])
            vr = vr_raw if not math.isnan(vr_raw) else 0.0
            above = (close / ma20 - 1) * 100
            if above < min_above or above > max_above:
                continue
            if require_align and not (ma5 >= ma10 >= ma20):
                continue
            if int(a["days_above_ma20"][idx]) < min_days:
                continue
            if not (min_chg <= pct_chg <= max_chg):
                continue
            if not (vr_min <= vr <= vr_max):
                continue
            vol = float(a["volume"][idx])
            prev_vol = float(a["volume"][idx - 1])
            if require_up and not (vol > prev_vol):
                continue
            # 基线无换手/成交额/市值历史字段时用收盘价×量估算成交额（元）
            amt = float(a["amount"][idx]) if "amount" in a else 0.0
            if amt == 0.0:
                amt = close * vol * 100
            # NaN 成交额按原语义不触发 < 阈值（nan < x 为 False）
            if amt < min_amount:
                continue
            score = float(round(50 + above + vr * 5, 2))
            out.append({"code": code, "name": _name_of(a, idx, code), "score": score,
                        "reason": f"A类量价突破：涨幅{pct_chg:.2f}% 量比{vr:.2f} 高于MA20 {above:.1f}%", "stage": "volume_breakout"})
        out.sort(key=lambda x: -x["score"])
        return out[:max_candidates]


# ============================ 策略B：趋势启动 ============================
class StrategyBTrendStart(BaseStrategy):
    name = "B_trend_start"
    label = "策略B 趋势启动"

    def generate(self, date: str, ctx: StrategyContext) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for code in ctx.panel:
            idx = ctx.row_index(code, date)
            if idx is None or idx < 65:
                continue
            a = ctx.arrays(code)
            if not a:
                continue
            close = float(a["close"][idx])
            ma5, ma10, ma20, ma60 = float(a["ma5"][idx]), float(a["ma10"][idx]), float(a["ma20"][idx]), float(a["ma60"][idx])
            if math.isnan(ma5) or math.isnan(ma10) or math.isnan(ma20) or math.isnan(ma60):
                continue
            # 趋势方向：MA20 斜率转正且 MA60 不再明显向下
            ma20_prev5 = float(a["ma20"][idx - 5])
            ma60_prev10 = float(a["ma60"][idx - 10])
            if math.isnan(ma20_prev5) or math.isnan(ma60_prev10):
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
            seg_high = a["high"][idx - 20: idx]
            prior_high = float(np.nanmax(seg_high)) if seg_high.size else float("nan")
            if close < prior_high * 1.002:
                continue
            vr_raw = float(a["volume_ratio_20"][idx])
            vr = vr_raw if not math.isnan(vr_raw) else 0.0
            if vr < 1.3:
                continue
            ret20_raw = float(a["ret20"][idx])
            ret20 = ret20_raw if not math.isnan(ret20_raw) else 0.0
            if ret20 > 40.0:
                continue
            score = float(round(50 + slope20 * 1000 + vr * 6 + (5 - min(5, above)), 2))
            out.append({"code": code, "name": _name_of(a, idx, code), "score": score,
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
        for code in ctx.panel:
            idx = ctx.row_index(code, date)
            if idx is None or idx < 65:
                continue
            a = ctx.arrays(code)
            if not a:
                continue
            close = float(a["close"][idx])
            ma20 = float(a["ma20"][idx])
            ma60 = float(a["ma60"][idx])
            if math.isnan(ma20) or math.isnan(ma60):
                continue
            ret20_raw = float(a["ret20"][idx])
            ret20 = ret20_raw if not math.isnan(ret20_raw) else 0.0
            ret5_raw = float(a["ret5"][idx])
            ret5 = ret5_raw if not math.isnan(ret5_raw) else 0.0
            ind = ctx.industry_map.get(code) or "未知"
            st = ind_stats.setdefault(ind, {"rets": [], "above": 0, "n": 0, "vol_ratio": []})
            st["rets"].append(ret20); st["n"] += 1; st["above"] += int(close > ma20)
            vr_raw = float(a["volume_ratio_20"][idx])
            vr = vr_raw if not math.isnan(vr_raw) else 0.0
            st["vol_ratio"].append(vr)
            ret60_raw = float(a["ret60"][idx])
            ret60 = ret60_raw if not math.isnan(ret60_raw) else 0.0
            stock_rows.append({"code": code, "ind": ind, "ret20": ret20, "ret5": ret5, "close": close,
                               "ma5": float(a["ma5"][idx]), "ma10": float(a["ma10"][idx]),
                               "ma20": ma20, "ma60": ma60, "vr": vr, "above": (close / ma20 - 1) * 100, "idx": idx,
                               "a": a, "ret60": ret60})
        br = ctx.bench_returns.get(date, {})
        bench20 = br.get("ret20", 0.0)
        for ind, st in ind_stats.items():
            avg_ret = sum(st["rets"]) / max(1, len(st["rets"]))
            st["avg_ret20"] = avg_ret; st["rs20"] = avg_ret - bench20
            st["up_ratio"] = st["above"] / max(1, st["n"])
            st["score"] = 0.6 * st["rs20"] + 20.0 * st["up_ratio"] + 0.3 * (sum(st["vol_ratio"]) / max(1, len(st["vol_ratio"])))
        ranked = sorted(ind_stats.items(), key=lambda kv: -kv[1]["score"])
        ranked_names = [x[0] for x in ranked]
        # 用列表（保持行业强度排名顺序）而不是集合：集合遍历顺序依赖字符串哈希，会让同分候选的先后每次运行都不同，
        # 进而改变 out 的排序（稳定排序保留插入顺序）与截取 top10，导致策略 C 的回测结果不可复现。
        mainline = [ind for ind, st in ranked[:8] if st["rs20"] >= 0.0 and st["up_ratio"] >= 0.45 and st["score"] > 0]
        out: list[dict[str, Any]] = []
        for ind in mainline:
            peers = [r for r in stock_rows if r["ind"] == ind]
            peers.sort(key=lambda r: -(0.5 * r["ret20"] + 0.2 * r["ret5"] + 0.3 * r["ret60"]))
            top_n = max(1, int(len(peers) * 0.2))
            for rank, r in enumerate(peers[:top_n], start=1):
                if r["close"] < r["ma20"] or r["ma60"] <= 0:
                    continue
                a = r["a"]
                ma20_prev5 = float(a["ma20"][r["idx"] - 5])
                if math.isnan(ma20_prev5) or r["ma20"] <= ma20_prev5:
                    continue
                excess_mkt = r["ret20"] - bench20
                if excess_mkt < 0:
                    continue
                if r["above"] > 12.0:
                    continue
                st = ind_stats[ind]
                score = float(round(min(100.0, 40 + 0.5 * min(30, excess_mkt) + 15 * (1 - rank / max(1, len(peers))) + 15 * st["up_ratio"]), 2))
                out.append({"code": r["code"], "name": _name_of(a, r["idx"], r["code"]), "score": score,
                            "reason": f"C类主线龙头：行业{ind} 强度第{ranked_names.index(ind)+1} 20日超额{excess_mkt:+.1f}% 行业内排名{rank}/{len(peers)}",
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
        for code in ctx.panel:
            idx = ctx.row_index(code, date)
            if idx is None or idx < 65:
                continue
            a = ctx.arrays(code)
            if not a:
                continue
            close = float(a["close"][idx])
            ma5, ma10, ma20, ma60 = float(a["ma5"][idx]), float(a["ma10"][idx]), float(a["ma20"][idx]), float(a["ma60"][idx])
            if math.isnan(ma5) or math.isnan(ma10) or math.isnan(ma20) or math.isnan(ma60):
                continue
            if close < ma20 or close < ma60 or not (ma5 >= ma10 >= ma20):
                continue
            above = (close / ma20 - 1) * 100
            if above > 10.0:
                continue
            highs = a["high"]
            closes = a["close"]
            vrs = a["volume_ratio_20"]
            # 过去 3~10 日内存在放量突破前 20 日高点的日子
            bo_day = None
            bo_high = None
            for j in range(idx - 3, max(idx - 11, 19), -1):
                vj = float(vrs[j])
                if math.isnan(vj):
                    continue
                prior_high = float(np.nanmax(highs[j - 20: j]))
                if float(closes[j]) >= prior_high * 1.002 and vj >= 1.8:
                    bo_day = j; bo_high = prior_high; break
            if bo_day is None:
                continue
            bo_high = float(np.nanmax(highs[bo_day - 20: bo_day]))
            # 突破后回踩：当前最低接近突破位/MA10 支撑（±3%），收盘守住，量能收缩
            support = max(bo_high, ma10)
            low_today = float(a["low"][idx])
            if not (support * 0.97 <= low_today <= support * 1.04):
                continue
            if close < support * 0.985:
                continue
            vr_raw = float(vrs[idx])
            vr = vr_raw if not math.isnan(vr_raw) else 1.0
            if vr > 0.9:
                continue
            cp_raw = float(a["close_position"][idx])
            cp = cp_raw if not math.isnan(cp_raw) else 0.5
            if cp < 0.4:
                continue
            # 突破后没有出现放量派发大跌
            seg_low = a["low"][bo_day + 1: idx + 1]
            if seg_low.size and float(np.nanmin(seg_low)) < bo_high * 0.94:
                continue
            score = float(round(50 + (1 - vr) * 25 + cp * 15 + (10 - min(10, abs(above))), 2))
            out.append({"code": code, "name": _name_of(a, idx, code), "score": score,
                        "reason": f"D类突破回踩：{idx-bo_day}日前突破{bo_high:.2f} 今日回踩{support:.2f}缩量(vr{vr:.2f})企稳 收盘位置{cp:.2f}",
                        "stage": "pullback"})
        out.sort(key=lambda x: -x["score"])
        return out[:10]


STRATEGIES: dict[str, Callable[[dict[str, Any]], BaseStrategy]] = {
    "A": StrategyAVolumeBreakout, "B": StrategyBTrendStart, "C": StrategyCMainlineLeader, "D": StrategyDPullback,
}
