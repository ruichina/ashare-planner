"""清洗与过滤：ST/退市/板块过滤、标准化列顺序（第二步实现）。"""

from __future__ import annotations

from typing import Any

import pandas as pd

STD_QUOTE_COLUMNS = [
    "code", "name", "price", "prev_close", "open", "high", "low", "change", "change_pct",
    "volume", "amount", "turnover_rate", "volume_ratio", "amplitude", "pe_ttm", "pb",
    "float_market_cap", "total_market_cap", "ma5", "ma10", "ma20", "ma60",
    "source", "fetched_at", "stale", "quality",
]


def is_risky_name(name: str, risky_keywords: list[str] | None = None) -> bool:
    """名称含 ST / *ST / 退市 / 退 等风险标识。"""
    text = (name or "").upper().replace(" ", "")
    keywords = risky_keywords or ["ST", "*ST", "退", "退市"]
    return any(k.upper() in text for k in keywords)


def board_of(code: str) -> str:
    """按代码返回板块：sh_main / sz_main / sz_sme / chinext / star / bse / unknown。"""
    c = str(code).zfill(6)
    if c.startswith(("688", "689")):
        return "star"
    if c.startswith(("300", "301")):
        return "chinext"
    if c.startswith(("600", "601", "603", "605")):
        return "sh_main"
    if c.startswith(("000", "001", "003")):
        return "sz_main"
    if c.startswith("002"):
        return "sz_sme"
    if c.startswith(("4", "8", "92")):
        return "bse"
    return "unknown"


def filter_universe(df: pd.DataFrame, universe_cfg: dict[str, Any]) -> pd.DataFrame:
    """按 config.universe 过滤股票池；返回保留的行（不修改原表）。"""
    if df is None or df.empty:
        return df
    out = df.copy()
    codes = out["code"].astype(str).str.zfill(6)
    mask = pd.Series(True, index=out.index)
    if universe_cfg.get("exclude_bse", True):
        mask &= ~codes.str.startswith(("4", "8", "92"))
    if universe_cfg.get("exclude_star_market", True):
        mask &= ~codes.str.startswith(("688", "689"))
    if universe_cfg.get("exclude_chinext", True):
        mask &= ~codes.str.startswith(("300", "301"))
    if universe_cfg.get("exclude_st", True):
        risky = universe_cfg.get("exclude_risky_names") or ["ST", "*ST", "退", "退市"]
        mask &= ~out["name"].fillna("").map(lambda n: is_risky_name(str(n), risky))
    if universe_cfg.get("exclude_suspended", True) and "price" in out.columns:
        mask &= pd.to_numeric(out["price"], errors="coerce").fillna(0) > 0
    return out[mask].reset_index(drop=True)


def to_standard_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """标准化行情 list[dict] -> DataFrame，保证标准列存在且顺序固定。"""
    if not rows:
        return pd.DataFrame(columns=STD_QUOTE_COLUMNS)
    df = pd.DataFrame(rows)
    for col in STD_QUOTE_COLUMNS:
        if col not in df.columns:
            df[col] = None
    extra = [c for c in df.columns if c not in STD_QUOTE_COLUMNS]
    return df[STD_QUOTE_COLUMNS + extra]
