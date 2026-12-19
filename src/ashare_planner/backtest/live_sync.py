"""将回测历史库（data/backtest/history.sqlite3）中的前复权日K同步到实盘日K缓存。

背景：实盘 LocalCache（data/cache/*.json，kind=history_daily）为空或只有当日数据时，
20 日均量/量比（volume_ratio_20）会在冷启动阶段失真（分母只基于极少样本，比值接近 1.0）。
本模块把历史库中每只股票的近期日K直接写入实盘缓存键：
    kline:{source}:qfq:{count}:{code}
`MarketDataFetcher.fetch_daily_bars(code, count=120, use_cache=True)` 首次请求即命中缓存，
无需等待网络抓取与限流，即可得到与历史库一致的 20 日均量与量比。

窗口说明：
- 最近 30 个交易日是本次要求的最小同步窗口（20 日均量 + 当日 = 至少 21 根，30 根留有余量）；
- 实盘选股主路径 `count=120` 还需要 MA60 / 60 日高低点，只喂 30 根会让 MA60 为 NaN、趋势过滤误杀，
  因此缓存副本按窗口同时写入最近 30/40/80/120 根（历史库有足够根数时；不足则跳过该窗口）。
"""

from __future__ import annotations

from typing import Any, Callable

import pandas as pd

DEFAULT_WINDOWS: tuple[int, ...] = (30, 40, 80, 120)
LIVE_MAIN_COUNT = 120


def _normalize_symbol(code: str) -> str:
    code = str(code).zfill(6)
    return ("sh" if code.startswith(("6", "5", "9")) else "sz") + code


def _cache_key(source: str, adjust: str, count: int, code: str) -> str:
    return f"kline:{source}:{adjust}:{int(count)}:{code}"


def _num(v: Any) -> float | None:
    try:
        if v is None or pd.isna(v):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _payload_rows(df: pd.DataFrame, code: str, source: str) -> list[dict[str, Any]]:
    """把历史库日K行转换为实盘缓存 payload（与腾讯 datalen 解析结果同结构，volume 单位：手）。"""
    sym = _normalize_symbol(code)
    out: list[dict[str, Any]] = []
    for r in df.to_dict("records"):
        date = str(r.get("date"))[:10]
        close = _num(r.get("close"))
        if not date or close is None:
            continue
        out.append({"code": code, "symbol": sym, "date": date, "open": _num(r.get("open")), "close": close,
                    "high": _num(r.get("high")), "low": _num(r.get("low")), "volume": _num(r.get("volume")),
                    "amount": _num(r.get("amount")), "source": source, "adjust": "qfq"})
    return out


def sync_history_to_live_cache(store: Any, fetcher: Any, *, codes: list[str] | None = None, limit: int | None = None,
                               days: int = 30, windows: tuple[int, ...] = DEFAULT_WINDOWS,
                               sources: list[str] | None = None,
                               progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
    """把 history.sqlite3 近期日K写入实盘 LocalCache（history_daily 缓存）。

    每只股票读取最近 max(windows union {days}) 根 qfq 日K；对每个窗口 w，若可用根数 >= w，
    写入 `kline:{source}:qfq:{w}:{code}` 缓存键（内容为该股最近 w 根）。主路径 count=120 与
    v2 量比计算所需窗口均被覆盖，至少包含最近 30 个交易日。
    """
    cache = getattr(fetcher, "cache", None)
    if cache is None or not getattr(cache, "enabled", True):
        raise RuntimeError("实盘缓存未启用（cache.enabled=false），无法同步日K")
    priority = list(getattr(fetcher, "history_priority", None) or ["tencent"])
    seed_sources = [str(s) for s in (sources or priority[:1])]
    days = max(1, int(days))
    ws = sorted(set(int(w) for w in windows) | {days})
    lookback = max(ws)
    if codes is None:
        codes = store.all_codes(limit=limit)
    else:
        codes = [str(c).strip().zfill(6) for c in codes if str(c).strip()]

    stats: dict[str, Any] = {"stocks": 0, "skipped": 0, "entries": 0, "days": days, "windows": ws,
                             "lookback": lookback, "sources": seed_sources, "latest_date": None, "sample_codes": []}
    for i, code in enumerate(codes):
        df = store.load_recent_bars(code, limit=lookback)
        n = len(df)
        if n < days:
            stats["skipped"] += 1
            if progress is not None:
                progress(i + 1, len(codes))
            continue
        written = 0
        for source in seed_sources:
            base_rows = _payload_rows(df, code, source)
            if len(base_rows) < days:
                continue
            for w in ws:
                if n < w:
                    continue
                payload = [dict(r) for r in base_rows[-w:]]
                cache.set(_cache_key(source, "qfq", w, code), payload)
                stats["entries"] += 1
                written += 1
        if written:
            stats["stocks"] += 1
            d = str(df["date"].iloc[-1])[:10]
            if stats["latest_date"] is None or d > stats["latest_date"]:
                stats["latest_date"] = d
            if len(stats["sample_codes"]) < 5:
                stats["sample_codes"].append(code)
        else:
            stats["skipped"] += 1
        if progress is not None:
            progress(i + 1, len(codes))
    return stats
