"""大盘环境过滤（第三步实现）。

读取 config.yaml -> trade_planner.market_filter：
    benchmark_code = sh000001（上证指数）
    计算收盘价与 MA5/MA20（可配置）的关系：
        - 跌破 MA20：按 below_ma_action（reduce/empty）强制降仓至 below_ma_max_total_position_pct 或空仓
        - 同时跌破 MA5（below_ma_ma5_action=empty）或低于 MA20 超过 deep_below_ma_pct：强制空仓
        - 数据缺失或不足 20 根：按 data_missing_action（block_new 禁止新开仓 / allow 放行）
返回 regime：
    {"state": "risk_on|reduce|empty|unknown", "max_total_position_pct": float, "allow_new_positions": bool,
     "action": str, "label": str, "advice": str, "evidence": {...}}
"""

from __future__ import annotations

from typing import Any

import pandas as pd


def _to_bars(index_bars: Any) -> pd.DataFrame:
    if isinstance(index_bars, pd.DataFrame):
        df = index_bars.copy()
    elif isinstance(index_bars, list):
        df = pd.DataFrame(index_bars)
    else:
        return pd.DataFrame()
    if df.empty or "close" not in df.columns:
        return pd.DataFrame()
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df = df.sort_values("date").reset_index(drop=True)
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    return df


def evaluate_market_regime(index_bars: Any, config: dict) -> dict[str, Any]:
    """根据上证指数日K与配置返回当前大盘风险状态与总仓位上限。"""
    tp = config.get("trade_planner", config)
    mf = tp.get("market_filter", {})
    risk = tp.get("risk_limits", {})
    max_normal = float(risk.get("max_total_position_pct", 80.0))
    ma20_period = int(mf.get("ma_period", 20))
    name = mf.get("benchmark_name", "上证指数")
    code = mf.get("benchmark_code", "sh000001")
    if not mf.get("enabled", True):
        return {
            "state": "risk_on", "max_total_position_pct": max_normal, "allow_new_positions": True,
            "action": "allow", "label": "大盘过滤未启用", "advice": f"按常规总仓位上限 {max_normal:g}% 执行。",
            "evidence": {"benchmark": name, "code": code, "filter_enabled": False},
        }
    df = _to_bars(index_bars)
    if df.empty or len(df) < max(ma20_period, 5) or df["close"].isna().all():
        allow = mf.get("data_missing_action", "block_new") == "allow"
        return {
            "state": "unknown", "max_total_position_pct": max_normal if allow else 0.0, "allow_new_positions": allow,
            "action": mf.get("data_missing_action", "block_new"), "label": "大盘数据缺失",
            "advice": ("大盘均线数据缺失，禁止新开仓，仅管理已有持仓。" if not allow else "大盘均线数据缺失，按常规仓位上限谨慎执行。"),
            "evidence": {"benchmark": name, "code": code, "bars": int(len(df)), "reason": "insufficient_or_missing_data"},
        }
    df["ma5"] = df["close"].rolling(5, min_periods=5).mean()
    df[f"ma{ma20_period}"] = df["close"].rolling(ma20_period, min_periods=ma20_period).mean()
    last = df.iloc[-1]
    close = float(last["close"])
    ma5 = float(last["ma5"]) if pd.notna(last["ma5"]) else None
    ma20 = float(last[f"ma{ma20_period}"]) if pd.notna(last[f"ma{ma20_period}"]) else None
    if ma20 is None or ma20 <= 0:
        allow = mf.get("data_missing_action", "block_new") == "allow"
        return {
            "state": "unknown", "max_total_position_pct": max_normal if allow else 0.0, "allow_new_positions": allow,
            "action": mf.get("data_missing_action", "block_new"), "label": "大盘均线数据不足",
            "advice": "大盘 MA20 无法计算，禁止新开仓，仅管理已有持仓。" if not allow else "大盘均线数据不足，谨慎执行。",
            "evidence": {"benchmark": name, "code": code, "bars": int(len(df)), "close": close},
        }
    above_ma20_pct = (close / ma20 - 1.0) * 100.0
    above_ma5 = ma5 is not None and close >= ma5
    above_ma20 = close >= ma20
    deep_below = above_ma20_pct <= float(mf.get("deep_below_ma_pct", -3.0))
    evidence = {
        "benchmark": name, "code": code, "as_of": str(last.get("date", ""))[:10], "close": round(close, 2),
        "ma5": round(ma5, 2) if ma5 is not None else None, f"ma{ma20_period}": round(ma20, 2),
        "above_ma20_pct": round(above_ma20_pct, 2), "above_ma5": above_ma5, "above_ma20": above_ma20,
        "bars": int(len(df)),
    }
    if above_ma20:
        return {
            "state": "risk_on", "max_total_position_pct": max_normal, "allow_new_positions": True,
            "action": "allow", "label": "大盘站上均线（risk_on）",
            "advice": f"{name}收盘 {close:.2f} 位于 MA{ma20_period}（{ma20:.2f}）上方 {above_ma20_pct:+.2f}%，按常规总仓位上限 {max_normal:g}% 执行。",
            "evidence": evidence,
        }
    # 跌破 MA20：判断是否强制空仓
    below_ma5_empty = (not above_ma5) and mf.get("below_ma_ma5_action", "empty") == "empty"
    below_ma_action = mf.get("below_ma_action", "reduce")
    if deep_below or below_ma5_empty or below_ma_action == "empty":
        reason = []
        if deep_below:
            reason.append(f"低于 MA{ma20_period} 超过 {abs(float(mf.get('deep_below_ma_pct', -3.0))):g}%")
        if below_ma5_empty:
            reason.append("同时跌破 MA5")
        if below_ma_action == "empty":
            reason.append("配置为跌破 MA20 强制空仓")
        return {
            "state": "empty", "max_total_position_pct": 0.0, "allow_new_positions": False,
            "action": "empty", "label": "大盘破位强制空仓（empty）",
            "advice": f"{name}收盘 {close:.2f} 跌破 MA{ma20_period}（{ma20:.2f}，{above_ma20_pct:+.2f}%）且{'、'.join(reason)}：强制空仓，停止新开仓，已有持仓按计划止损/减仓。",
            "evidence": evidence,
        }
    cap = float(mf.get("below_ma_max_total_position_pct", 30.0))
    return {
        "state": "reduce", "max_total_position_pct": cap, "allow_new_positions": True,
        "action": "reduce", "label": "大盘跌破 MA20 强制降仓（reduce）",
        "advice": f"{name}收盘 {close:.2f} 跌破 MA{ma20_period}（{ma20:.2f}，{above_ma20_pct:+.2f}%）：强制降仓，总仓位上限 {cap:g}%，暂停加仓，仅保留强势标的轻仓。",
        "evidence": evidence,
    }
