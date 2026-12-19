"""新一代选股（主线龙头 v2）个股分析：趋势阶段、量价行为、相对强度输入、ATR 风险收益。

所有函数只依赖传入的日K DataFrame（升序），不做网络请求，便于回测复用与单元测试。
输出 dict 中的字段名与 config.yaml -> screener.strategies.mainline_leader_v2 对应。
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd


def _num(x: Any, default: float = float("nan")) -> float:
    try:
        v = float(x)
        return v if not math.isnan(v) else default
    except (TypeError, ValueError):
        return default


def compute_v2_frame(bars: pd.DataFrame, atr_period: int = 14) -> pd.DataFrame:
    """在日K上计算 v2 所需全部指标列。"""
    df = bars.copy()
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df = df.sort_values("date").reset_index(drop=True)
    c = df["close"]
    for n in (5, 10, 20, 60):
        df[f"ma{n}"] = c.rolling(n, min_periods=n).mean()
    df["vol_ma5"] = df["volume"].shift(1).rolling(5, min_periods=1).mean()
    df["vol_ma20"] = df["volume"].shift(1).rolling(20, min_periods=5).mean()
    df["volume_ratio_20"] = df["volume"].astype(float) / df["vol_ma20"].astype(float)
    df["volume_ratio_5"] = df["volume"].astype(float) / df["vol_ma5"].astype(float)
    prev_close = c.shift(1)
    tr = pd.concat([(df["high"] - df["low"]), (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()], axis=1).max(axis=1)
    df["atr"] = tr.rolling(atr_period, min_periods=max(5, atr_period // 2)).mean()
    df["pct_chg"] = c.pct_change() * 100.0
    rng = (df["high"] - df["low"]).replace(0, float("nan"))
    df["close_position"] = ((c - df["low"]) / rng).clip(0, 1).fillna(0.5)
    body = (c - df["open"]).abs()
    df["body"] = body
    df["upper_shadow"] = df["high"] - pd.concat([df["open"], c], axis=1).max(axis=1)
    df["lower_shadow"] = pd.concat([df["open"], c], axis=1).min(axis=1) - df["low"]
    # 上影线相对实体（实体极小时用最小尺度避免爆炸）
    scale = pd.concat([body, c * 0.003], axis=1).max(axis=1)
    df["upper_shadow_ratio"] = (df["upper_shadow"] / scale).clip(0, 20)
    df["lower_shadow_ratio"] = (df["lower_shadow"] / scale).clip(0, 20)
    df["body_ratio"] = (body / c.replace(0, float("nan")) * 100).fillna(0.0)
    df["above_ma20_pct"] = (c / df["ma20"] - 1.0) * 100.0
    above = (c > df["ma20"]).fillna(False).astype(bool)
    streak, cnt = [], 0
    for flag in above:
        cnt = cnt + 1 if flag else 0
        streak.append(cnt)
    df["days_above_ma20"] = streak
    for n in (5, 10, 20, 60):
        df[f"ret{n}"] = (c / c.shift(n) - 1.0) * 100.0
    df["high_20"] = df["high"].rolling(20, min_periods=1).max()
    df["low_20"] = df["low"].rolling(20, min_periods=1).min()
    df["high_60"] = df["high"].rolling(60, min_periods=1).max()
    df["low_60"] = df["low"].rolling(60, min_periods=1).min()
    df["high_5"] = df["high"].rolling(5, min_periods=1).max()
    df["high_10"] = df["high"].rolling(10, min_periods=1).max()
    # 布林上轨（20,2）：真实技术阻力位之一（用于第一目标测算，不做事后倒推）
    std20 = c.rolling(20, min_periods=20).std(ddof=0)
    df["boll_upper"] = df["ma20"] + 2.0 * std20
    return df


def real_resistance_levels(close: float, high_20: float | None, prev_high_20: float | None, high_60: float | None,
                           boll_upper: float | None, min_gap_pct: float = 0.3) -> list[dict[str, Any]]:
    """真实技术阻力位（全部 > 现价，按由近到远排序）：前高 / 60 日高 / 布林上轨 / 上方整数关口。

    只使用当下可见的客观价位，不依赖未来数据，也不为凑盈亏比而虚构。
    """
    if close <= 0:
        return []
    floor = close * (1.0 + min_gap_pct / 100.0)
    raw: list[tuple[str, float | None]] = [
        ("20日箱体前高", high_20),
        ("昨日20日高点", prev_high_20),
        ("60日波段高点", high_60),
        ("布林上轨", boll_upper),
    ]
    out: list[dict[str, Any]] = []
    seen: set[float] = set()
    for label, val in raw:
        if val is None:
            continue
        try:
            v = float(val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(v) or v < floor:
            continue
        key = round(v, 2)
        if key in seen:
            continue
        seen.add(key)
        out.append({"label": label, "price": round(v, 2)})
    if not out:
        # 上方没有任何结构阻力位时，才用最近的上方整元关口作为参考阻力
        whole = float(math.floor(close + 1e-9) + 1)
        if whole >= floor:
            out.append({"label": f"{whole:.0f} 元整数关口", "price": round(whole, 2)})
    out.sort(key=lambda x: x["price"])
    return out


def _box_before(df: pd.DataFrame, idx: int, box_days: int) -> tuple[float, float]:
    """第 idx 根K线之前 box_days 天（不含当日）的箱体高低点。"""
    start = max(0, idx - box_days)
    seg = df.iloc[start:idx]
    if seg.empty:
        return float(df["high"].iloc[idx]), float(df["low"].iloc[idx])
    return float(seg["high"].max()), float(seg["low"].min())


def detect_breakout(df: pd.DataFrame, idx: int, cfg: dict[str, Any]) -> dict[str, Any] | None:
    """判断 idx 当日是否放量突破前期箱体压力位；返回突破信息或 None。"""
    bcfg = cfg.get("breakout", {}) or {}
    box_days = int(bcfg.get("box_days", 20))
    if idx < max(box_days, 20):
        return None
    row = df.iloc[idx]
    box_high, box_low = _box_before(df, idx, box_days)
    if box_high <= 0 or box_low <= 0:
        return None
    box_range = (box_high / box_low - 1.0) * 100.0
    if box_range > float(bcfg.get("box_max_range_pct", 18.0)):
        return None
    buf = float(bcfg.get("breakout_buffer_pct", 0.2))
    vr_min = float(bcfg.get("volume_ratio_min", 1.8))
    vr = _num(row.get("volume_ratio_20"), 0.0)
    close = _num(row["close"])
    if close >= box_high * (1.0 + buf / 100.0) and vr >= vr_min:
        return {"breakout_level": round(box_high, 2), "box_low": round(box_low, 2), "box_range_pct": round(box_range, 2),
                "breakout_volume_ratio": round(vr, 2), "breakout_gain_pct": round(_num(row.get("pct_chg"), 0.0), 2)}
    return None


def is_first_breakout(df: pd.DataFrame, idx: int, lookback: int = 30, max_gain_pct: float = 7.0,
                      limit_up_pct: float = 9.8) -> tuple[bool, str]:
    """V2.2 突破限流：仅当个股近 lookback 个交易日内无涨停且无 > max_gain_pct 的大阳线（首次平台突破）才允许 breakout。
    返回 (是否干净, 原因)。注意只检查 idx 之前的 K 线（不含当日突破本身）。
    """
    start = max(0, idx - int(lookback))
    seg = df.iloc[start:idx]
    if seg.empty:
        return True, ""
    pct = pd.to_numeric(seg.get("pct_chg"), errors="coerce").fillna(0.0)
    limit_hits = int((pct >= limit_up_pct - 0.2).sum())
    big_hits = int((pct > max_gain_pct).sum())
    if limit_hits > 0 or big_hits > 0:
        last_idx = int(pct.idxmax()) if hasattr(pct, "idxmax") else idx
        return False, f"近 {lookback} 日内出现涨停 {limit_hits} 次 / >{max_gain_pct:g}% 大阳线 {big_hits} 次（高位二波/三波加速，非首次平台突破）"
    return True, ""


def _detect_pullback_v25(df: pd.DataFrame, idx: int, cfg: dict[str, Any]) -> dict[str, Any] | None:
    """V2.5 纯化回踩：近 12 日内放量突破 20 日箱体，或站稳中短期多头均线；
    随后缩量回踩 MA10 / 突破位 ±2% 区间，且当日收阳或下影线承接。

    只使用 idx 及之前的数据（无未来函数）；仅在 cfg.v25.enabled 时由 analyze_frame 调用。
    """
    pcfg = ((cfg.get("v25") or {}).get("pullback") or {})
    lookback = max(1, int(pcfg.get("lookback_days", 12)))
    box_days = max(5, int(pcfg.get("box_days", 20)))
    box_max_range = float(pcfg.get("box_max_range_pct", 25.0))
    breakout_buffer = float(pcfg.get("breakout_buffer_pct", 0.0))
    breakout_vr_min = float(pcfg.get("breakout_volume_ratio_min", 1.3))
    align_days = max(1, int(pcfg.get("ma_align_days", 2)))
    shrink_max = float(pcfg.get("shrink_volume_max", 1.0))
    tol = float(pcfg.get("support_tolerance_pct", 2.0))
    min_lower_shadow = float(pcfg.get("min_lower_shadow_ratio", 0.8))

    row = df.iloc[idx]
    close = _num(row.get("close"))
    openp = _num(row.get("open"))
    low = _num(row.get("low"))
    if close <= 0 or low <= 0 or idx < 1:
        return None
    vr_now = _num(row.get("volume_ratio_20"), 0.0)
    if vr_now > shrink_max:
        return None
    lower_ratio = _num(row.get("lower_shadow_ratio"), 0.0)
    # 止跌企稳：收阳，或下影线相对实体明显（下影线承接）
    if not (close > openp or lower_ratio >= min_lower_shadow):
        return None

    highs = df["high"].to_numpy(dtype=float, copy=False)
    lows = df["low"].to_numpy(dtype=float, copy=False)
    closes = df["close"].to_numpy(dtype=float, copy=False)
    vols = df["volume_ratio_20"].to_numpy(dtype=float, copy=False)
    m5s = df["ma5"].to_numpy(dtype=float, copy=False)
    m10s = df["ma10"].to_numpy(dtype=float, copy=False)
    m20s = df["ma20"].to_numpy(dtype=float, copy=False)
    ma10_now = _num(row.get("ma10"))

    recent: list[dict[str, Any]] = []
    start_j = max(idx - lookback, 1)
    for j in range(idx - 1, start_j - 1, -1):
        cj = float(closes[j])
        if not math.isfinite(cj) or cj <= 0:
            continue
        # A) 放量突破 20 日箱体（不含突破日前的20日箱体）
        if j >= box_days:
            seg_hi = highs[j - box_days:j]
            seg_lo = lows[j - box_days:j]
            if seg_hi.size >= box_days:
                box_high = float(np.nanmax(seg_hi))
                box_low = float(np.nanmin(seg_lo))
                if box_low > 0 and box_high > 0 and (box_high / box_low - 1.0) * 100.0 <= box_max_range:
                    vrj = float(vols[j]) if math.isfinite(float(vols[j])) else 0.0
                    if cj > box_high * (1.0 + breakout_buffer / 100.0) and vrj >= breakout_vr_min:
                        recent.append({"j": j, "kind": "box_breakout", "label": "放量突破20日箱体",
                                       "level": round(box_high, 2), "vr": round(vrj, 2)})
        # B) 连续 align_days 日站稳中短期多头均线：MA5≥MA10≥MA20 且收盘≥MA10
        if j - align_days + 1 >= 0:
            aligned = True
            for t in range(j - align_days + 1, j + 1):
                a5, a10, a20, ct = float(m5s[t]), float(m10s[t]), float(m20s[t]), float(closes[t])
                if not (math.isfinite(a5) and math.isfinite(a10) and math.isfinite(a20) and math.isfinite(ct)
                        and a5 >= a10 >= a20 and ct >= a10):
                    aligned = False
                    break
            if aligned:
                recent.append({"j": j, "kind": "ma_alignment", "label": "站稳中短期多头均线",
                               "level": round(float(m10s[j]), 2),
                               "vr": round(float(vols[j]), 2) if math.isfinite(float(vols[j])) else 0.0})
    if not recent:
        return None

    for trig in recent:
        levels: list[tuple[str, float]] = [("MA10", ma10_now)]
        if trig["kind"] == "box_breakout":
            levels.append(("突破位", float(trig["level"])))
        cands: list[tuple[float, str, float]] = []
        for label, level in levels:
            if not (math.isfinite(level) and level > 0):
                continue
            dist = abs(close / level - 1.0) * 100.0
            # 收盘在支撑 ±tol 区间内，且当日最低价触及或回踩到该区间
            if dist <= tol and low <= level * (1.0 + tol / 100.0) and close >= level * (1.0 - tol / 100.0):
                cands.append((dist, label, level))
        if not cands:
            continue
        cands.sort(key=lambda z: (z[0], 0 if z[1] == "MA10" else 1))
        _, sup_label, sup_level = cands[0]
        post_high = float(np.nanmax(highs[int(trig["j"]): idx + 1]))
        if not math.isfinite(post_high) or close >= post_high:
            continue  # 仍贴在阶段最高位，不算回踩
        breakout_level = float(trig["level"]) if trig["kind"] == "box_breakout" else float(sup_level)
        return {
            "support": round(float(sup_level), 2),
            "support_label": sup_label,
            "breakout_level": round(breakout_level, 2),
            "days_ago": int(idx - int(trig["j"])),
            "shrink_volume_ratio": round(vr_now, 2),
            "post_high": round(post_high, 2),
            "trigger_type": trig["kind"],
            "trigger_label": trig["label"],
            "trigger_vr": float(trig["vr"]),
        }
    return None


def analyze_stock(bars: pd.DataFrame, cfg: dict[str, Any]) -> dict[str, Any] | None:
    """兼容入口：输入单只股票截至当日的日K（升序），计算指标后评估最后一根。"""
    if bars is None or len(bars) < 65:
        return None
    rcfg = cfg.get("risk", {}) or {}
    df = compute_v2_frame(bars, int(rcfg.get("atr_period", 14)))
    return analyze_frame(df, len(df) - 1, cfg)


def analyze_frame(df: pd.DataFrame, idx: int, cfg: dict[str, Any]) -> dict[str, Any] | None:
    """在已由 compute_v2_frame 全量计算好的帧上评估绝对下标 idx（只读 idx 及之前，无未来函数）。

    回测逐日评估复用同一份全量因子帧，避免每天对不断增长的历史切片重复做 rolling 计算。
    """
    idx = int(idx)
    if df is None or len(df) < 65 or idx < 64 or idx >= len(df):
        return None
    tcfg = cfg.get("trend", {}) or {}
    vcfg = cfg.get("volume_price", {}) or {}
    rcfg = cfg.get("risk", {}) or {}
    row = df.iloc[idx]
    prev = df.iloc[idx - 1]
    close = _num(row["close"])
    if close <= 0 or math.isnan(close):
        return None
    ma5, ma10, ma20, ma60 = (_num(row.get(k)) for k in ("ma5", "ma10", "ma20", "ma60"))
    if any(math.isnan(x) for x in (ma5, ma10, ma20, ma60)):
        return None
    slope_days20 = int(tcfg.get("ma20_slope_days", 5))
    slope_days60 = int(tcfg.get("ma60_slope_days", 10))
    ma20_prev = _num(df["ma20"].iloc[idx - slope_days20])
    ma60_prev = _num(df["ma60"].iloc[idx - slope_days60])
    ma20_slope = (ma20 / ma20_prev - 1.0) * 100.0 / slope_days20 if ma20_prev > 0 else 0.0  # %/日
    ma60_slope = (ma60 / ma60_prev - 1.0) * 100.0 / slope_days60 if ma60_prev > 0 else 0.0
    distance_ma20 = (close / ma20 - 1.0) * 100.0
    distance_ma60 = (close / ma60 - 1.0) * 100.0
    ret5, ret20, ret60 = (_num(row.get(f"ret{n}"), 0.0) for n in (5, 20, 60))
    vr20 = _num(row.get("volume_ratio_20"), 0.0)
    atr = _num(row.get("atr"))
    atr_pct = atr / close * 100.0 if atr > 0 else float("nan")
    close_pos = _num(row.get("close_position"), 0.5)
    upper_ratio = _num(row.get("upper_shadow_ratio"), 0.0)
    lower_ratio = _num(row.get("lower_shadow_ratio"), 0.0)
    pct_chg = _num(row.get("pct_chg"), 0.0)
    ma_aligned = ma5 >= ma10 >= ma20

    # ---- 量价行为：派发日统计与量价背离 ----
    dist_window = int(vcfg.get("distribution_days_window", 5))
    dist_days = 0
    for i in range(max(0, idx - dist_window + 1), idx + 1):
        r = df.iloc[i]
        vr_i = _num(r.get("volume_ratio_20"), 0.0)
        chg_i = _num(r.get("pct_chg"), 0.0)
        us_i = _num(r.get("upper_shadow_ratio"), 0.0)
        cp_i = _num(r.get("close_position"), 0.5)
        if (vr_i >= 1.6 and (chg_i < 0.8 or us_i >= 2.2)) or (us_i >= 3.0 and cp_i < 0.4 and vr_i >= 1.2):
            dist_days += 1
    # 量价背离：近 divergence_window 日价格创新高（收盘接近区间高点）但成交量低于前一同期均量
    div_window = int(vcfg.get("divergence_window", 5))
    divergence = False
    if idx >= div_window + 20:
        recent_close_high = float(df["close"].iloc[idx - div_window + 1: idx + 1].max())
        prior_high = float(df["close"].iloc[idx - div_window - 19: idx - div_window + 1].max())
        vol_recent = float(df["volume"].iloc[idx - div_window + 1: idx + 1].mean())
        vol_prior = float(df["volume"].iloc[idx - div_window - 19: idx - div_window + 1].mean())
        if recent_close_high >= prior_high and vol_prior > 0 and vol_recent < vol_prior * 0.85 and _num(row.get("pct_chg"), 0) > 0:
            divergence = True

    # ---- 形态：突破 / 回踩 / 二次突破 ----
    breakout_today = detect_breakout(df, idx, cfg)
    breakout_raw_today = breakout_today
    # V2.2 突破限流：近 30 日无涨停且无 >7% 大阳线（首次平台突破）才允许 breakout；否则降级（不标记 breakout）
    breakout_blocked_reason = ""
    # breakout_filter.enabled=False 仅供回测“重构前”对照使用（V2.1 没有首次突破限流）；实盘默认启用
    if breakout_today is not None and bool((cfg.get("breakout_filter", {}) or {}).get("enabled", True)):
        bcfg = cfg.get("breakout_filter", {}) or {}
        clean, why = is_first_breakout(df, idx, lookback=int(bcfg.get("lookback_days", 30)),
                                       max_gain_pct=float(bcfg.get("max_gain_pct", 7.0)),
                                       limit_up_pct=float(bcfg.get("limit_up_pct", 9.8)))
        if not clean:
            breakout_blocked_reason = why
            breakout_today = None
    pb_cfg = cfg.get("pullback", {}) or {}
    max_days_since = int(pb_cfg.get("max_days_since_breakout", 8))
    tol = float(pb_cfg.get("support_tolerance_pct", 2.5))
    shrink_max = float(pb_cfg.get("shrink_volume_max", 0.8))
    pullback_info = None
    recent_breakout = None
    for j in range(idx, max(idx - max_days_since, 0) - 1, -1):
        info = detect_breakout(df, j, cfg)
        if info is not None and j < idx:
            recent_breakout = {**info, "days_ago": idx - j}
            break
    if recent_breakout is not None and breakout_today is None:
        b_level = recent_breakout["breakout_level"]
        days_ago = recent_breakout["days_ago"]
        # 突破后最高价与当前回撤
        seg_after = df.iloc[idx - days_ago + 1: idx + 1]
        post_high = float(seg_after["high"].max())
        # 回踩支撑：以突破位（及其下方 1.5% 容差）为主，MA10 为辅；优先选更接近当日最低价者
        candidates = [b_level, ma20]
        if ma10 <= close:
            candidates.append(ma10)
        eligible = [c for c in candidates if c <= close * 1.005]
        support_ref = max(eligible) if eligible else min(candidates)
        near_support = row["low"] <= support_ref * (1.0 + tol / 100.0)
        holds = close >= support_ref * (1.0 - tol / 100.0) and close >= ma20
        # 企稳信号：收盘位置回到日内中上部，或下影线明显（买盘承接）
        stable = close_pos >= 0.40 or _num(row.get("lower_shadow_ratio"), 0.0) >= 0.8
        if holds and near_support and vr20 <= shrink_max and stable:
            pullback_info = {"support": round(support_ref, 2), "breakout_level": b_level, "days_ago": days_ago,
                             "shrink_volume_ratio": round(vr20, 2), "post_high": round(post_high, 2)}
    # V2.5 纯化回踩：显式启用 v25 时，用更宽松的“12日内突破/站稳均线→缩量回踩MA10或突破位±2%→收阳或下影线承接”
    # 口径覆盖旧严格判定；未启用时默认 V2.2/V2.3/V2.4 行为完全不变。
    if (cfg.get("v25") or {}).get("enabled"):
        v25_pb = _detect_pullback_v25(df, idx, cfg)
        if v25_pb is not None:
            pullback_info = v25_pb
            recent_breakout = {"breakout_level": v25_pb["breakout_level"], "days_ago": v25_pb["days_ago"]}
        else:
            pullback_info = None
    # 二次突破：过去 max_days 内有过突破，今日收盘创近5日新高且放量
    second_breakout = False
    if recent_breakout is not None and breakout_today is None:
        high_5_prev = float(df["high_5"].iloc[idx - 1]) if idx >= 1 else float(row["high_5"])
        b_vr = float((cfg.get("breakout", {}) or {}).get("volume_ratio_min", 1.8))
        if close >= high_5_prev * 1.002 and vr20 >= b_vr:
            second_breakout = True

    # ---- 趋势方向与阶段 ----
    trend_ok = True
    trend_reasons: list[str] = []
    if tcfg.get("require_price_above_ma20", True) and close < ma20:
        trend_ok = False; trend_reasons.append("收盘低于MA20")
    if tcfg.get("require_price_above_ma60", True) and close < ma60:
        trend_ok = False; trend_reasons.append("收盘低于MA60")
    if tcfg.get("require_ma_alignment", True) and not ma_aligned:
        trend_ok = False; trend_reasons.append("均线未多头排列")
    if ma20_slope < float(tcfg.get("ma20_slope_min_pct", 0.05)):
        trend_ok = False; trend_reasons.append(f"MA20斜率不足({ma20_slope:.3f}%/日)")
    if ma60_slope < float(tcfg.get("ma60_slope_min_pct", -0.02)):
        trend_ok = False; trend_reasons.append(f"MA60仍向下({ma60_slope:.3f}%/日)")
    max_dist = float(tcfg.get("max_distance_from_ma20_pct", 12.0))
    exhausted = False
    exhaust_reasons: list[str] = []
    if distance_ma20 > max_dist:
        exhausted = True; exhaust_reasons.append(f"偏离MA20 {distance_ma20:.1f}% 超过 {max_dist:g}%")
    if ret20 > float(tcfg.get("max_ret20_pct", 45.0)):
        exhausted = True; exhaust_reasons.append(f"20日涨幅 {ret20:.1f}% 过大")
    if ret60 > float(tcfg.get("max_ret60_pct", 120.0)):
        exhausted = True; exhaust_reasons.append(f"60日涨幅 {ret60:.1f}% 过大")
    if dist_days > int(vcfg.get("max_distribution_days", 1)):
        exhausted = True; exhaust_reasons.append(f"近{dist_window}日疑似派发 {dist_days} 天")
    if upper_ratio > float(vcfg.get("max_upper_shadow_ratio", 2.2)) and pct_chg > 2.0:
        exhausted = True; exhaust_reasons.append(f"长上影线(上影/实体 {upper_ratio:.1f})")
    if divergence:
        exhausted = True; exhaust_reasons.append("量价背离：价格新高但量能萎缩")

    if not trend_ok:
        stage = "downtrend"
    elif exhausted:
        stage = "exhaustion"
    elif breakout_today is not None:
        stage = "breakout"
    elif second_breakout:
        stage = "breakout"
    elif pullback_info is not None:
        stage = "pullback"
    elif ret20 >= 18.0 or (distance_ma20 >= 7.0 and ret5 >= 8.0):
        stage = "acceleration"
    else:
        stage = "early"
    # 未应用“首次突破限流”前的原始结构阶段（仅用于诊断切片，不参与实盘打分）
    stage_raw = stage
    if trend_ok and not exhausted:
        if breakout_raw_today is not None or second_breakout:
            stage_raw = "breakout"
        elif pullback_info is not None:
            stage_raw = "pullback"
        elif ret20 >= 18.0 or (distance_ma20 >= 7.0 and ret5 >= 8.0):
            stage_raw = "acceleration"
        else:
            stage_raw = "early"
    stage_labels = {"early": "上涨初期", "breakout": "主升浪突破", "pullback": "突破回踩", "acceleration": "加速期",
                    "exhaustion": "衰竭期", "downtrend": "趋势未确认"}
    stage_weights = tcfg.get("stage_weights", {}) or {}
    stage_weight = float(stage_weights.get(stage, 0.0))

    # ---- 关键价位与 ATR 止损 ----
    k_atr = float(rcfg.get("atr_stop_k", 2.2))
    if breakout_today is not None:
        entry_trigger = close
        support_price = max(ma20, breakout_today["breakout_level"] * 0.985)
        box_high = breakout_today["breakout_level"]
    elif stage == "pullback" and pullback_info is not None:
        entry_trigger = close
        support_price = pullback_info["support"]
        box_high = pullback_info["breakout_level"]
    else:
        entry_trigger = close
        support_price = max(ma20, ma10 if ma10 <= close else ma20)
        box_high = float(row["high_20"])
    atr_stop = entry_trigger - k_atr * atr if atr > 0 else support_price * 0.95
    stop_price = min(support_price, atr_stop)
    stop_price = min(stop_price, entry_trigger * 0.999)
    stop_pct = (entry_trigger - stop_price) / entry_trigger * 100.0 if entry_trigger > 0 else 99.0
    target_gain = float(rcfg.get("target_gain_pct", 12.0))
    # 真实阻力位：第一目标取「最近的真实技术阻力」；盈亏比 = (真实阻力 − 触发价) / 止损空间，绝不倒推凑数。
    boll_val = _num(row.get("boll_upper"), float("nan"))
    resistances = real_resistance_levels(close, float(row["high_20"]), float(df["high_20"].iloc[idx - 1]) if idx >= 1 else None,
                                         float(row["high_60"]) if pd.notna(row.get("high_60")) else None,
                                         boll_val if not math.isnan(boll_val) else None)
    first_res = resistances[0] if resistances else None
    if first_res is not None and first_res["price"] > close:
        target_price = float(first_res["price"])
        target_gain = (target_price / close - 1.0) * 100.0
        target_basis = f"{first_res['label']} {target_price:.2f}"
    else:
        # 上方无任何技术阻力（极少见：创历史新高且远离整数关口）→ 退回 1.5×ATR 量度涨幅作为参考目标
        target_price = close + 1.5 * atr if atr > 0 else close * (1 + target_gain / 100.0)
        target_gain = (target_price / close - 1.0) * 100.0
        target_basis = f"上方无技术阻力，按 1.5×ATR 量度涨幅 {target_price:.2f}"
    rr = (target_price - close) / (close - stop_price) if (close - stop_price) > 0 else 0.0
    win_rate = float(rcfg.get("default_win_rate", 0.40))
    cost_pct = 0.35  # 佣金+印花税+滑点估算（双边）
    expected_value = win_rate * target_gain - (1.0 - win_rate) * stop_pct - cost_pct

    # ---- V2.3 候选口径（仅显式启用 v23.enabled 时生效；默认 V2.2 行为完全不变） ----
    v23 = cfg.get("v23") or {}
    r23 = v23.get("risk") or {}
    if v23.get("enabled") and r23.get("enabled", True):
        k23 = float(r23.get("atr_stop_k", 1.5))
        atr_stop_v23 = entry_trigger - k23 * atr if atr > 0 else support_price
        stop_mode = str(r23.get("stop_mode", "closer"))
        if stop_mode == "atr":
            base_stop = atr_stop_v23
        elif stop_mode == "support_buffer":
            base_stop = support_price * (1.0 - float(r23.get("support_buffer_pct", 1.0)) / 100.0)
        else:
            # 与 V2.2 取更宽保护价相反：取结构支撑与 ATR 止损中更近（更高）的一个，再夹在最小/最大止损带内
            base_stop = max(support_price, atr_stop_v23)
        base_stop = min(base_stop, entry_trigger * 0.999)
        alt_dist = (entry_trigger - base_stop) / entry_trigger * 100.0 if entry_trigger > 0 else 9.0
        alt_dist = min(max(alt_dist, float(r23.get("min_stop_pct", 2.5))), float(r23.get("max_stop_pct", 6.0)))
        stop_price = entry_trigger * (1.0 - alt_dist / 100.0)
        stop_pct = alt_dist
        atr_stop = atr_stop_v23
        target_mode = str(r23.get("target_mode", "atr"))
        tk = float(r23.get("target_atr_k", 2.6))
        cap_pct = float(r23.get("target_cap_pct", 20.0))
        floor_pct = float(r23.get("target_floor_pct", 4.0))
        if target_mode == "resistance2":
            second = float(resistances[1]["price"]) if len(resistances) >= 2 else None
            cand = second if second is not None else entry_trigger + tk * atr
            cand_gain = (cand / entry_trigger - 1.0) * 100.0 if entry_trigger > 0 else 0.0
            if cand_gain > cap_pct:
                cand_gain = min(max(tk * (atr / entry_trigger * 100.0), floor_pct), cap_pct)
                cand = entry_trigger * (1.0 + cand_gain / 100.0)
            target_price, target_gain = cand, cand_gain
            target_basis = f"V2.3 第二阻力/ATR 扩展目标（上限 {cap_pct:g}%）"
        else:
            vol_gain = tk * (atr / entry_trigger * 100.0) if atr > 0 else floor_pct
            target_gain = min(max(vol_gain, floor_pct), cap_pct)
            target_price = entry_trigger * (1.0 + target_gain / 100.0)
            near = (f"{first_res['label']} {float(first_res['price']):.2f}（+{(float(first_res['price']) / entry_trigger - 1.0) * 100.0:.1f}%）"
                    if first_res is not None else "无")
            target_basis = f"V2.3 波动量度目标 {tk:g}×ATR（夹在 {floor_pct:g}%~{cap_pct:g}%）；最近真实阻力 {near} 仅作分批止盈/压力参考"
        rr = (target_price - entry_trigger) / (entry_trigger - stop_price) if (entry_trigger - stop_price) > 0 else 0.0
        win_rate = float(r23.get("win_rate", rcfg.get("default_win_rate", 0.40)))
        by_stage = r23.get("win_rate_by_stage") or {}
        if stage in by_stage:
            win_rate = float(by_stage[stage])
        expected_value = win_rate * target_gain - (1.0 - win_rate) * stop_pct - cost_pct

    # ---- V2.4 狙击口径（仅显式启用 v24.enabled；默认 V2.2 行为完全不变） ----
    v24 = cfg.get("v24") or {}
    r24 = v24.get("risk") or {}
    if v24.get("enabled") and r24.get("enabled", True):
        k24 = float(r24.get("atr_stop_k", 1.5))
        atr_stop_v24 = entry_trigger - k24 * atr if atr > 0 else support_price * 0.95
        support_buffer24 = float(r24.get("support_buffer_pct", 1.5)) / 100.0
        # 用户指定口径：min(结构支撑位*0.985, 买入价-1.5*ATR)；随后用硬上限压低最宽止损
        raw_stop24 = min(support_price * (1.0 - support_buffer24), atr_stop_v24)
        raw_stop24 = min(raw_stop24, entry_trigger * 0.999)
        cap_stop24 = float(r24.get("max_stop_pct", 5.5))
        cap_stop_price24 = entry_trigger * (1.0 - cap_stop24 / 100.0)
        stop_price = max(raw_stop24, cap_stop_price24)
        stop_price = min(stop_price, entry_trigger * 0.999)
        stop_pct = (entry_trigger - stop_price) / entry_trigger * 100.0 if entry_trigger > 0 else cap_stop24
        atr_stop = atr_stop_v24
        risk_per_share24 = entry_trigger - stop_price
        target_r24 = float(r24.get("target_r_multiple", 2.0))
        target_2r24 = entry_trigger + target_r24 * risk_per_share24 if risk_per_share24 > 0 else entry_trigger * (1.0 + float(r24.get("target_floor_pct", 4.0)) / 100.0)
        min_r24 = float(r24.get("target_min_r", 2.0))
        max_r24 = float(r24.get("target_max_r", 2.5))
        max_gain24 = float(r24.get("target_max_gain_pct", 15.0))
        res24 = []
        for item in resistances or []:
            try:
                p24 = float(item.get("price"))
            except (TypeError, ValueError, AttributeError):
                continue
            if entry_trigger > 0 and p24 > entry_trigger * 1.005 and risk_per_share24 > 0:
                mult24 = (p24 - entry_trigger) / risk_per_share24
                gain24 = (p24 / entry_trigger - 1.0) * 100.0
                if min_r24 <= mult24 <= max_r24 and gain24 <= max_gain24:
                    res24.append((p24, mult24, item))
        if res24:
            target_price, chosen_mult24, chosen_item24 = min(res24, key=lambda z: abs(z[0] - target_2r24))
            target_basis = f"V2.4 技术压力位 {chosen_item24.get('label')} {target_price:.2f}（{chosen_mult24:.2f}R）与 {target_r24:g}×实际止损（{target_2r24:.2f}）平衡"
        else:
            target_price = target_2r24
            target_basis = f"V2.4 {target_r24:g}×实际止损幅度量度目标（{min_r24:g}~{max_r24:g}R 内无真实技术压力位，{target_price:.2f}）"
        max_target_price24 = entry_trigger * (1.0 + max_gain24 / 100.0)
        if target_price > max_target_price24:
            target_price = max_target_price24
        target_gain = (target_price / entry_trigger - 1.0) * 100.0 if entry_trigger > 0 else 0.0
        rr = (target_price - entry_trigger) / risk_per_share24 if risk_per_share24 > 0 else 0.0
        win_rate = float(r24.get("win_rate", rcfg.get("default_win_rate", 0.40)))
        expected_value = win_rate * target_gain - (1.0 - win_rate) * stop_pct - cost_pct

    # ---- V2.5 纯化回踩口径（仅显式启用 v25.enabled；默认 V2.2 行为完全不变） ----
    v25 = cfg.get("v25") or {}
    r25 = v25.get("risk") or {}
    if v25.get("enabled") and r25.get("enabled", True):
        k25 = float(r25.get("atr_stop_k", 1.8))
        atr_stop_v25 = entry_trigger - k25 * atr if atr > 0 else support_price * 0.95
        support_buffer25 = float(r25.get("support_buffer_pct", 1.5)) / 100.0
        # 取消 5.5% 硬截断：先取结构支撑与 1.8×ATR 中更宽的保护价（更靠近下方的那一个），
        # 再仅保留 7.5% 绝对上限，避免正常洗盘被扫损。
        raw_stop25 = min(support_price * (1.0 - support_buffer25), atr_stop_v25)
        raw_stop25 = min(raw_stop25, entry_trigger * 0.999)
        cap_stop25 = float(r25.get("max_stop_pct", 7.5))
        cap_stop_price25 = entry_trigger * (1.0 - cap_stop25 / 100.0)
        stop_price = max(raw_stop25, cap_stop_price25)
        stop_price = min(stop_price, entry_trigger * 0.999)
        stop_pct = (entry_trigger - stop_price) / entry_trigger * 100.0 if entry_trigger > 0 else cap_stop25
        atr_stop = atr_stop_v25
        risk_per_share25 = entry_trigger - stop_price
        target_r25 = float(r25.get("target_r_multiple", 2.2))
        if risk_per_share25 > 0:
            target_price = entry_trigger + target_r25 * risk_per_share25
        else:
            target_price = entry_trigger * (1.0 + float(r25.get("target_floor_pct", 8.0)) / 100.0)
        target_gain = (target_price / entry_trigger - 1.0) * 100.0 if entry_trigger > 0 else 0.0
        target_basis = (f"V2.5 第一目标 = {target_r25:g}×实际止损幅度（结构支撑/1.8×ATR，止损上限 {cap_stop25:g}%）；"
                        f"首档减仓后余仓交由 ATR 自适应移动止盈")
        rr = (target_price - entry_trigger) / risk_per_share25 if risk_per_share25 > 0 else 0.0
        win_rate = float(r25.get("win_rate", rcfg.get("default_win_rate", 0.40)))
        expected_value = win_rate * target_gain - (1.0 - win_rate) * stop_pct - cost_pct

    return {
        "last_date": str(pd.Timestamp(row["date"]).date()) if "date" in df.columns and pd.notna(row.get("date")) else "",
        "close": round(close, 3), "prev_close": round(_num(prev["close"]), 3), "volume": int(_num(row["volume"], 0.0)),
        "prev_volume": int(_num(prev["volume"], 0.0)), "pct_chg": round(pct_chg, 2),
        "ma5": round(ma5, 3), "ma10": round(ma10, 3), "ma20": round(ma20, 3), "ma60": round(ma60, 3),
        "ma_aligned": bool(ma_aligned), "ma20_slope": round(ma20_slope, 4), "ma60_slope": round(ma60_slope, 4),
        "distance_ma20_pct": round(distance_ma20, 2), "distance_ma60_pct": round(distance_ma60, 2),
        "ret5": round(ret5, 2), "ret20": round(ret20, 2), "ret60": round(ret60, 2),
        "atr": round(atr, 3) if not math.isnan(atr) else None, "atr_pct": round(atr_pct, 2) if not math.isnan(atr_pct) else None,
        "volume_ratio_20": round(vr20, 2), "volume_ratio_5": round(_num(row.get("volume_ratio_5"), 0.0), 2),
        "close_position": round(close_pos, 2), "upper_shadow_ratio": round(upper_ratio, 2), "lower_shadow_ratio": round(lower_ratio, 2),
        "distribution_days": dist_days, "divergence": bool(divergence),
        "stage": stage, "stage_raw": stage_raw, "stage_label": stage_labels[stage], "stage_weight": stage_weight,
        "trend_ok": bool(trend_ok), "trend_reasons": trend_reasons, "exhaust_reasons": exhaust_reasons,
        "breakout": breakout_today, "pullback": pullback_info, "second_breakout": bool(second_breakout),
        "breakout_blocked_reason": breakout_blocked_reason,
        "entry_trigger": round(entry_trigger, 2), "support_price": round(support_price, 3), "box_high": round(box_high, 2),
        "atr_stop": round(atr_stop, 3), "stop_price": round(stop_price, 2), "stop_pct": round(stop_pct, 2),
        "target_gain_pct": round(target_gain, 2), "risk_reward": round(rr, 2), "win_rate_assumed": win_rate, "expected_value_pct": round(expected_value, 3),
        "target_price": round(target_price, 2), "target_basis": target_basis,
        # 低吸安全垫参考位：回踩 MA5/MA10/MA20 的最近支撑（仅参考，不改变结构止损）
        "support_ma": round(max([v for v in (ma10, ma5) if v and v <= close * 1.005] or [ma20]), 3),
        "resistances": resistances, "boll_upper": round(boll_val, 3) if not math.isnan(boll_val) else None,
        "high_20": round(float(row["high_20"]), 2), "prev_high_20": round(float(df["high_20"].iloc[idx - 1]), 2) if idx >= 1 else round(float(row["high_20"]), 2),
        "low_20": round(float(row["low_20"]), 2), "high_5": round(float(row["high_5"]), 2), "high_60": round(float(row["high_60"]), 2),
        "days_above_ma20": int(_num(row.get("days_above_ma20"), 0)), "bars_count": int(idx + 1),
    }
