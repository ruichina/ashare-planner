"""回测数据准备：从本地 SQLite 已缓存的日K组装面板（离线、可重复）；在线抓取由调用方另行调用 fetcher 落库。

说明（诚实声明）：
    - 本模块只使用“本地已有数据”，不伪装成完整历史：数据覆盖范围以实际缓存日期/股票为准；
    - 在线抓取函数 `fetch_history_to_store` 从腾讯/新浪按限速抓取，用于逐步补齐历史；
    - 由于公开免费接口无法提供历史时点的 ST/退市/停牌全量快照，本回测无法完全消除幸存者偏差与 ST 历史偏差，
      结果仅作为研发初筛与对照，不构成实盘依据。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

import pandas as pd


class HistoryStore:
    """历史日K存储（独立 SQLite 文件 data/backtest/history.sqlite3，不污染实盘库）。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=10)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("""CREATE TABLE IF NOT EXISTS daily_bars (
            code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, amount REAL,
            source TEXT, adjust TEXT, name TEXT, fetched_at TEXT, PRIMARY KEY (code, date))""")
        self.conn.execute("CREATE TABLE IF NOT EXISTS stock_meta (code TEXT PRIMARY KEY, name TEXT, industry TEXT, list_date TEXT, updated_at TEXT)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS index_bars (symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, source TEXT, PRIMARY KEY (symbol, date))")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def save_bars(self, code: str, rows: list[dict[str, Any]], *, name: str = "", source: str = "") -> int:
        from datetime import datetime

        now = datetime.now().isoformat(timespec="seconds")
        data = []
        for r in rows:
            date = str(r.get("date", ""))[:10]
            if not date or r.get("close") is None:
                continue
            data.append((code, date, r.get("open"), r.get("high"), r.get("low"), r.get("close"), r.get("volume"), r.get("amount"), source or r.get("source", ""), r.get("adjust", "qfq"), name, now))
        if data:
            self.conn.executemany("INSERT OR REPLACE INTO daily_bars VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", data)
            self.conn.commit()
        return len(data)

    def save_meta(self, code: str, name: str, industry: str = "", list_date: str = "") -> None:
        from datetime import datetime

        self.conn.execute("INSERT OR REPLACE INTO stock_meta VALUES (?,?,?,?,?)", (code, name, industry, list_date, datetime.now().isoformat(timespec="seconds")))
        self.conn.commit()

    def save_index(self, symbol: str, rows: list[dict[str, Any]], source: str = "") -> int:
        data = []
        for r in rows:
            date = str(r.get("date", ""))[:10]
            if date and r.get("close") is not None:
                data.append((symbol, date, r.get("open"), r.get("high"), r.get("low"), r.get("close"), r.get("volume"), source or r.get("source", "")))
        if data:
            self.conn.executemany("INSERT OR REPLACE INTO index_bars VALUES (?,?,?,?,?,?,?,?)", data)
            self.conn.commit()
        return len(data)

    def load_bars(self, code: str) -> pd.DataFrame:
        df = pd.read_sql_query("SELECT date, open, high, low, close, volume, amount, name, source FROM daily_bars WHERE code=? ORDER BY date", self.conn, params=(code,))
        return df

    def load_panel(self, codes: list[str] | None = None, min_bars: int = 70) -> dict[str, pd.DataFrame]:
        if codes is None:
            codes = [r[0] for r in self.conn.execute("SELECT DISTINCT code FROM daily_bars").fetchall()]
        panel: dict[str, pd.DataFrame] = {}
        for code in codes:
            df = self.load_bars(code)
            if len(df) >= min_bars:
                panel[code] = df
        return panel

    def load_index(self, symbol: str = "sh000300") -> pd.DataFrame:
        return pd.read_sql_query("SELECT date, open, high, low, close, volume FROM index_bars WHERE symbol=? ORDER BY date", self.conn, params=(symbol,))

    def stats(self) -> dict[str, Any]:
        n_codes = self.conn.execute("SELECT COUNT(DISTINCT code) FROM daily_bars").fetchone()[0]
        n_rows = self.conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0]
        rng = self.conn.execute("SELECT MIN(date), MAX(date) FROM daily_bars").fetchone()
        return {"codes": n_codes, "rows": n_rows, "date_range": rng}


def fetch_history_to_store(store: HistoryStore, fetcher: Any, codes: list[str], *, names: dict[str, str] | None = None,
                           industry_map: dict[str, str] | None = None, count: int = 250, progress: Callable[[int, int], None] | None = None,
                           logger: Any = None) -> dict[str, Any]:
    """在线抓取个股前复权日K（腾讯主源）写入历史库；指数（沪深300/上证）一并抓取。"""
    logger = logger or logging.getLogger("ashare_planner.backtest")
    ok = fail = 0
    names = names or {}
    for i, code in enumerate(codes):
        try:
            bars = fetcher.fetch_daily_bars(code, count=count, use_cache=True)
            if bars is not None and not bars.empty:
                adjust = str(bars["adjust"].iloc[-1]) if "adjust" in bars.columns else "qfq"
                rows = [{"date": str(r["date"])[:10], "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]), "close": float(r["close"]),
                         "volume": float(r["volume"]) if r.get("volume") is not None else None, "amount": float(r["amount"]) if r.get("amount") is not None and pd.notna(r.get("amount")) else None,
                         "adjust": adjust, "source": str(r.get("source", "tencent"))} for r in bars.to_dict("records")]
                store.save_bars(code, rows, name=names.get(code, ""), source=str(bars["source"].iloc[-1]))
                store.save_meta(code, names.get(code, ""), (industry_map or {}).get(code, ""))
                ok += 1
            else:
                fail += 1
        except Exception as exc:  # noqa: BLE001
            fail += 1
            logger.warning("历史抓取失败 code=%s: %s", code, exc)
        if progress and i % 20 == 0:
            progress(i + 1, len(codes))
    for sym in ("sh000300", "sh000001", "sz399001", "sz399006"):
        try:
            b = fetcher.fetch_index_daily_bars(sym, count=max(250, count), use_cache=True)
            rows = [{"date": str(r["date"])[:10], "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]), "close": float(r["close"]), "volume": float(r["volume"])} for r in b.to_dict("records")]
            store.save_index(sym, rows, source="tencent")
        except Exception as exc:  # noqa: BLE001
            logger.warning("指数历史抓取失败 %s: %s", sym, exc)
    return {"ok": ok, "fail": fail}
