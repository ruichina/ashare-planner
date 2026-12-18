"""技术指标计算：均线、量比、衍生字段（第二步实现）。

约定：
    - 输入为按日期升序排列的标准化日K list[dict] 或 DataFrame；
    - 均线使用“不复权/前复权收盘价”均可，但必须同一序列；不足 N 日时为 NaN；
    - 输出统一为 pandas.DataFrame，数值列尽量为 float，缺失为 NaN。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

MA_PERIODS = (5, 10, 20, 60)


def bars_to_frame(bars: list[dict[str, Any]]) -> pd.DataFrame:
    """把标准化日K字典列表转为按日期升序的 DataFrame。"""
    if not bars:
        return pd.DataFrame(columns=["code", "symbol", "date", "open", "high", "low", "close", "volume", "amount"])
    df = pd.DataFrame(bars)
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df = df.sort_values("date").reset_index(drop=True)
    return df


def add_indicators(df: pd.DataFrame, periods: tuple[int, ...] = MA_PERIODS) -> pd.DataFrame:
    """追加 MA5/MA10/MA20/MA60、成交量均线、量比等派生列。

    量比定义（简化版，日线口径）：当日成交量 / 过去5日平均成交量（不含当日），
    即 prev_vol_ma5 = volume.shift(1).rolling(5).mean()。
    另给出 vol_ma5（含当日5日均量）与 volume_ratio_5（含当日口径）便于对照。
    """
    out = df.copy()
    for col in ("open", "high", "low", "close", "volume", "amount"):
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    for n in periods:
        out[f"ma{n}"] = out["close"].rolling(window=n, min_periods=n).mean()
    if "volume" not in out.columns:
        out["volume"] = float("nan")
    out["vol_ma5"] = out["volume"].rolling(window=5, min_periods=1).mean()
    out["prev_vol_ma5"] = out["volume"].shift(1).rolling(window=5, min_periods=1).mean()
    # 用 numpy 除法避免 pandas 对 NaN 进行向下类型转换告警
    out["volume_ratio"] = (out["volume"].astype(float) / out["prev_vol_ma5"].astype(float)).replace([float("inf"), float("-inf")], float("nan"))
    out["volume_ratio_5"] = (out["volume"].astype(float) / out["vol_ma5"].astype(float)).replace([float("inf"), float("-inf")], float("nan"))
    out["pct_chg"] = out["close"].pct_change() * 100.0
    out["above_ma20_pct"] = (out["close"] / out["ma20"] - 1.0) * 100.0
    return out
