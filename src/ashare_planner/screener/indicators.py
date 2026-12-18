"""选股用派生指标：在日K上计算均线、量比、连续站上 MA20 天数、阶段高点/低点。

约定：
    - 日K输入为按日期升序的 DataFrame，至少包含 open/high/low/close/volume 列；
    - 量比 = 当日成交量 / 前 5 日均量（不含当日）；
    - 均线为简单移动平均（SMA），不足 N 日为 NaN；
    - 压力位取“最近 pressure_lookback 日（不含当日）的最高价”，支撑位取 MA20 或近 20 日低点。
"""

from __future__ import annotations

import pandas as pd

DEFAULT_MA_PERIODS = (5, 10, 20, 60)


def compute_indicators(bars: pd.DataFrame, ma_periods: tuple[int, ...] | list[int] = DEFAULT_MA_PERIODS) -> pd.DataFrame:
    """在日K DataFrame 上追加指标列并返回新表。"""
    df = bars.copy()
    for col in ("open", "high", "low", "close", "volume", "amount"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df = df.sort_values("date").reset_index(drop=True)
    periods = sorted(set(int(p) for p in ma_periods) | {5, 10, 20, 60})
    for n in periods:
        df[f"ma{n}"] = df["close"].rolling(window=n, min_periods=n).mean()
    df["vol_ma5"] = df["volume"].rolling(window=5, min_periods=1).mean()
    df["prev_vol_ma5"] = df["volume"].shift(1).rolling(window=5, min_periods=1).mean()
    df["volume_ratio"] = df["volume"].astype(float) / df["prev_vol_ma5"].astype(float)
    df["volume_ratio_5"] = df["volume"].astype(float) / df["vol_ma5"].astype(float)
    df["pct_chg"] = df["close"].pct_change() * 100.0
    df["above_ma20_pct"] = (df["close"] / df["ma20"] - 1.0) * 100.0
    # 连续收盘站上 MA20 的天数（从最后一根K线往前数）
    above = (df["close"] > df["ma20"]).fillna(False).astype(bool)
    streak = []
    count = 0
    for flag in above:
        count = count + 1 if flag else 0
        streak.append(count)
    df["days_above_ma20"] = streak
    df["high_20"] = df["high"].rolling(window=20, min_periods=1).max()
    df["low_20"] = df["low"].rolling(window=20, min_periods=1).min()
    df["high_60"] = df["high"].rolling(window=60, min_periods=1).max()
    df["low_60"] = df["low"].rolling(window=60, min_periods=1).min()
    return df


def latest_metrics(bars: pd.DataFrame, ma_periods: tuple[int, ...] | list[int] = DEFAULT_MA_PERIODS) -> dict:
    """提取最后一根K线的关键指标（均线、量比、连续站上天数、阶段高低点、前收盘等）。"""
    if bars is None or bars.empty:
        return {}
    df = compute_indicators(bars, ma_periods) if "ma20" not in bars.columns or "volume_ratio" not in bars.columns else bars.copy()
    last = df.iloc[-1]
    prev = df.iloc[-2] if len(df) >= 2 else last
    out: dict = {
        "bars_count": int(len(df)),
        "last_date": str(last["date"].date()) if hasattr(last.get("date"), "date") else str(last.get("date", "")),
        "close": float(last["close"]),
        "prev_close": float(prev["close"]),
        "prev_volume": float(prev["volume"]),
        "volume": float(last["volume"]),
        "high": float(last["high"]),
        "low": float(last["low"]),
        "volume_ratio": float(last["volume_ratio"]) if pd.notna(last["volume_ratio"]) else None,
        "volume_ratio_5": float(last["volume_ratio_5"]) if pd.notna(last["volume_ratio_5"]) else None,
        "days_above_ma20": int(last["days_above_ma20"]),
        "high_20": float(last["high_20"]),
        "low_20": float(last["low_20"]),
        "high_60": float(last["high_60"]),
        "low_60": float(last["low_60"]),
        "prev_high_20": float(df.iloc[-2]["high_20"]) if len(df) >= 2 else float(last["high_20"]),
    }
    for n in ma_periods:
        key = f"ma{int(n)}"
        out[key] = float(last[key]) if key in df.columns and pd.notna(last[key]) else None
    return out
