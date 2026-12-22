"""回测数据准备：从本地 SQLite 历史库组装面板（离线、可重复）；在线抓取按限速/重试/并发写入历史库。

说明（诚实声明）：
    - 本模块只使用“本地已有数据”，不伪装成完整历史：数据覆盖范围以实际缓存日期/股票为准；
    - 在线抓取函数 `fetch_history_to_store` 从腾讯前复权日K按随机抖动+指数退避重试抓取，支持多线程与断点续传；
    - 由于公开免费接口无法提供历史时点的 ST/退市/停牌全量快照，本回测无法完全消除幸存者偏差与 ST 历史偏差，
      结果仅作为研发初筛与对照，不构成实盘依据。
"""

from __future__ import annotations

import logging
import random
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import pandas as pd

INDEX_SYMBOLS = ("sh000300", "sh000001", "sz399001", "sz399006")


class HistoryStore:
    """历史日K存储（独立 SQLite 文件 data/backtest/history.sqlite3，不污染实盘库）。

    线程安全：连接使用 check_same_thread=False，所有读写通过 RLock 串行化，供抓取线程池并发落库。
    stock_meta 记录每只股票的最新日期 latest_date 与已入库根数 bar_count，用于断点续传跳过。
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False)
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=30000")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS daily_bars (
                code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, amount REAL,
                source TEXT, adjust TEXT, name TEXT, fetched_at TEXT, PRIMARY KEY (code, date))""")
            self.conn.execute("CREATE TABLE IF NOT EXISTS stock_meta (code TEXT PRIMARY KEY, name TEXT, industry TEXT, list_date TEXT, updated_at TEXT)")
            self.conn.execute("CREATE TABLE IF NOT EXISTS index_bars (symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, source TEXT, PRIMARY KEY (symbol, date))")
            self.conn.commit()
            self._migrate()

    def _migrate(self) -> None:
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(stock_meta)").fetchall()}
        if "latest_date" not in cols:
            self.conn.execute("ALTER TABLE stock_meta ADD COLUMN latest_date TEXT")
        if "bar_count" not in cols:
            self.conn.execute("ALTER TABLE stock_meta ADD COLUMN bar_count INTEGER")
        # 退市标记：幸存者偏差审计需要知道“这只股票何时退出市场”，否则无法解释样本构成
        if "delist_date" not in cols:
            self.conn.execute("ALTER TABLE stock_meta ADD COLUMN delist_date TEXT")
        self.conn.execute("""UPDATE stock_meta SET
            latest_date=(SELECT MAX(date) FROM daily_bars d WHERE d.code=stock_meta.code),
            bar_count=(SELECT COUNT(*) FROM daily_bars d WHERE d.code=stock_meta.code)
            WHERE latest_date IS NULL OR bar_count IS NULL""")
        self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def save_bars(self, code: str, rows: list[dict[str, Any]], *, name: str = "", source: str = "",
                  replace: bool = False) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        data = []
        for r in rows:
            date = str(r.get("date", ""))[:10]
            if not date or r.get("close") is None:
                continue
            data.append((code, date, r.get("open"), r.get("high"), r.get("low"), r.get("close"), r.get("volume"), r.get("amount"), source or r.get("source", ""), r.get("adjust", "qfq"), name, now))
        with self._lock:
            if data:
                if replace:
                    # 切换复权口径（qfq→hfq 或相反）时先清掉该股旧口径行，避免两种口径混在同一条价格序列里
                    self.conn.execute("DELETE FROM daily_bars WHERE code=?", (code,))
                self.conn.executemany("INSERT OR REPLACE INTO daily_bars VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", data)
            # 每只股票记录最新日期与根数，供断点续传判断
            info = self.conn.execute("SELECT MAX(date), COUNT(*) FROM daily_bars WHERE code=?", (code,)).fetchone()
            if info and info[0]:
                self.conn.execute("""INSERT INTO stock_meta(code, latest_date, bar_count, updated_at) VALUES(?,?,?,?)
                    ON CONFLICT(code) DO UPDATE SET latest_date=excluded.latest_date, bar_count=excluded.bar_count, updated_at=excluded.updated_at""",
                                  (code, info[0], int(info[1]), now))
            self.conn.commit()
        return len(data)

    def save_meta(self, code: str, name: str, industry: str = "", list_date: str = "",
                  delist_date: str = "") -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self.conn.execute("""INSERT INTO stock_meta(code, name, industry, list_date, updated_at, delist_date) VALUES(?,?,?,?,?,?)
                ON CONFLICT(code) DO UPDATE SET
                    name=CASE WHEN excluded.name<>'' THEN excluded.name ELSE stock_meta.name END,
                    industry=CASE WHEN excluded.industry<>'' THEN excluded.industry ELSE stock_meta.industry END,
                    list_date=CASE WHEN excluded.list_date<>'' THEN excluded.list_date ELSE stock_meta.list_date END,
                    delist_date=CASE WHEN excluded.delist_date<>'' THEN excluded.delist_date ELSE stock_meta.delist_date END,
                    updated_at=excluded.updated_at""", (code, name, industry, list_date, now, delist_date))
            self.conn.commit()

    def save_index(self, symbol: str, rows: list[dict[str, Any]], source: str = "") -> int:
        data = []
        for r in rows:
            date = str(r.get("date", ""))[:10]
            if date and r.get("close") is not None:
                data.append((symbol, date, r.get("open"), r.get("high"), r.get("low"), r.get("close"), r.get("volume"), source or r.get("source", "")))
        with self._lock:
            if data:
                self.conn.executemany("INSERT OR REPLACE INTO index_bars VALUES (?,?,?,?,?,?,?,?)", data)
                self.conn.commit()
        return len(data)

    def latest_bar_info(self, code: str) -> tuple[str | None, int]:
        with self._lock:
            row = self.conn.execute("SELECT MAX(date), COUNT(*) FROM daily_bars WHERE code=?", (code,)).fetchone()
        return (row[0] if row and row[0] else None, int(row[1]) if row and row[1] else 0)

    def adjust_flags(self, code: str) -> set[str]:
        """该股在库行使用的复权口径集合（用于断点续传时识别口径不一致）。"""
        with self._lock:
            rows = self.conn.execute("SELECT DISTINCT COALESCE(adjust,'') FROM daily_bars WHERE code=?", (code,)).fetchall()
        return {str(r[0]) for r in rows if r and r[0]}

    def latest_market_date(self) -> str | None:
        with self._lock:
            row = self.conn.execute("SELECT MAX(date) FROM daily_bars").fetchone()
        return row[0] if row and row[0] else None

    def latest_index_date(self) -> str | None:
        with self._lock:
            row = self.conn.execute("SELECT MAX(date) FROM index_bars").fetchone()
        return row[0] if row and row[0] else None

    def all_codes(self, codes: list[str] | None = None, limit: int | None = None) -> list[str]:
        """返回历史库中的股票代码；未显式给 codes 时按最近更新时间倒序，limit 限制只数。"""
        with self._lock:
            if codes:
                return [str(c).strip().zfill(6) for c in codes if str(c).strip()]
            if limit and int(limit) > 0:
                rows = self.conn.execute("SELECT code FROM stock_meta ORDER BY COALESCE(updated_at,'') DESC, code LIMIT ?", (int(limit),)).fetchall()
            else:
                rows = self.conn.execute("SELECT code FROM stock_meta ORDER BY COALESCE(updated_at,'') DESC, code").fetchall()
            if not rows:
                if limit and int(limit) > 0:
                    rows = self.conn.execute("SELECT DISTINCT code FROM daily_bars ORDER BY code LIMIT ?", (int(limit),)).fetchall()
                else:
                    rows = self.conn.execute("SELECT DISTINCT code FROM daily_bars ORDER BY code").fetchall()
        return [r[0] for r in rows if r and r[0]]

    def load_bars(self, code: str) -> pd.DataFrame:
        with self._lock:
            # 剔除复权伪影导致的非正价格行（如退市整理期个别股票的后复权价<=0）：正价格是收益率/均线计算的前提
            df = pd.read_sql_query(
                "SELECT date, open, high, low, close, volume, amount, name, source FROM daily_bars "
                "WHERE code=? AND open>0 AND high>0 AND low>0 AND close>0 ORDER BY date",
                self.conn, params=(code,))
        return df

    def load_recent_bars(self, code: str, limit: int = 30) -> pd.DataFrame:
        """取该股最近 limit 根前复权日K（升序返回），供同步到实盘缓存。"""
        with self._lock:
            df = pd.read_sql_query("SELECT date, open, high, low, close, volume, amount FROM daily_bars WHERE code=? AND adjust='qfq' ORDER BY date DESC LIMIT ?", self.conn, params=(code, int(limit)))
        return df.iloc[::-1].reset_index(drop=True)

    def load_panel(self, codes: list[str] | None = None, min_bars: int = 70) -> dict[str, pd.DataFrame]:
        if codes is None:
            with self._lock:
                codes = [r[0] for r in self.conn.execute("SELECT DISTINCT code FROM daily_bars").fetchall()]
        panel: dict[str, pd.DataFrame] = {}
        for code in codes:
            df = self.load_bars(code)
            if len(df) >= min_bars:
                panel[code] = df
        return panel

    def load_meta(self) -> dict[str, dict[str, str]]:
        """code -> {name, industry, list_date, delist_date}；用于回测面板的行业归属与退市标记。"""
        with self._lock:
            rows = self.conn.execute(
                "SELECT code, COALESCE(name,''), COALESCE(industry,''), COALESCE(list_date,''), COALESCE(delist_date,'') FROM stock_meta"
            ).fetchall()
        return {str(r[0]).zfill(6): {"name": r[1], "industry": r[2], "list_date": r[3], "delist_date": r[4]} for r in rows}

    def coverage(self, *, dense_threshold: float = 0.95) -> dict[str, Any]:
        """历史库覆盖度：按“当日应有多少只、实际有多少只”算在位率。

        不能简单用“峰值股票数 × 95%”做阈值：库里包含已退市股票，它们的离场是真实的
        市场损耗而不是数据缺口，用峰值做阈值会让“连续覆盖”永远停在几个月前。
        这里给每只股票算一个应到区间（首根日K ~ 退市日/最新交易日），逐日在位率 =
        实际有K线的股票数 / 应到股票数。
        """
        with self._lock:
            rows = self.conn.execute(
                "SELECT date, COUNT(*) FROM daily_bars GROUP BY date ORDER BY date").fetchall()
            spans = self.conn.execute(
                "SELECT b.code, MIN(b.date), MAX(b.date), COALESCE(m.delist_date, '') "
                "FROM daily_bars b LEFT JOIN stock_meta m ON m.code = b.code GROUP BY b.code").fetchall()
            meta = self.conn.execute(
                "SELECT COUNT(*), SUM(CASE WHEN delist_date<>'' THEN 1 ELSE 0 END) FROM stock_meta").fetchone()
        counts = {str(d): int(n) for d, n in rows}
        dates = sorted(counts)
        if not dates:
            return {"dates": 0, "stocks": int(meta[0] or 0), "delisted": int(meta[1] or 0)}
        pos = {d: i for i, d in enumerate(dates)}
        n = len(dates)
        last_market = dates[-1]
        alive = [0] * (n + 1)
        early_stopped = 0
        for code, first, last, delist in spans:
            start = pos.get(str(first))
            if start is None:
                continue
            delist = str(delist or "")
            if delist and delist <= last_market:
                end = pos.get(delist, pos.get(str(last), n - 1))
            else:
                # 未退市股票应一直交易到最新交易日；提前断档的单独计数，便于发现抓取缺口
                end = n - 1
                if str(last) < last_market:
                    early_stopped += 1
            if end < start:
                end = start
            alive[start] += 1
            alive[end + 1] -= 1
        expected, cur = [], 0
        for i in range(n):
            cur += alive[i]
            expected.append(cur)
        actual = [counts[d] for d in dates]
        ratio = [(a / e if e else 1.0) for a, e in zip(actual, expected)]
        threshold = float(dense_threshold) if 0 < float(dense_threshold) < 1 else 0.95
        dense_set = {d for d, r in zip(dates, ratio) if r >= threshold}
        worst = sorted((round(r, 4), d, a, e) for d, r, a, e in zip(dates, ratio, actual, expected))[:5]
        # 只有“一直到最新交易日都连续达标”的那一段才是可回测区间的起点；
        # 2010~2015 只有零星退市股有数据，不能算连续覆盖。
        run_start = None
        for d, r in zip(reversed(dates), reversed(ratio)):
            if r < threshold:
                break
            run_start = d
        return {
            "dates": n, "stocks": int(meta[0] or 0), "delisted": int(meta[1] or 0),
            "peak_daily_stocks": max(actual), "min_daily_stocks": min(actual),
            "dense_dates": len(dense_set), "sparse_dates": n - len(dense_set),
            "dense_start": run_start, "dense_end": dates[-1] if run_start else None,
            "dense_all_start": min(dense_set) if dense_set else None,
            "threshold": threshold, "min_ratio": round(min(ratio), 4),
            "mean_ratio": round(sum(ratio) / n, 4), "early_stopped": early_stopped,
            "worst_dates": [{"date": d, "ratio": r, "actual": a, "expected": e} for r, d, a, e in worst],
            "first_date": dates[0], "last_date": dates[-1],
        }

    def load_index(self, symbol: str = "sh000300") -> pd.DataFrame:
        with self._lock:
            df = pd.read_sql_query("SELECT date, open, high, low, close, volume FROM index_bars WHERE symbol=? ORDER BY date", self.conn, params=(symbol,))
        return df

    def stats(self) -> dict[str, Any]:
        with self._lock:
            n_codes = self.conn.execute("SELECT COUNT(DISTINCT code) FROM daily_bars").fetchone()[0]
            n_rows = self.conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0]
            rng = self.conn.execute("SELECT MIN(date), MAX(date) FROM daily_bars").fetchone()
        return {"codes": n_codes, "rows": n_rows, "date_range": rng}


def _num(v: Any) -> float | None:
    try:
        if v is None or pd.isna(v):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _bars_to_history_rows(bars: pd.DataFrame) -> list[dict[str, Any]]:
    adjust = str(bars["adjust"].iloc[-1]) if "adjust" in bars.columns and len(bars) else "qfq"
    rows: list[dict[str, Any]] = []
    for r in bars.to_dict("records"):
        close = _num(r.get("close"))
        date = str(r.get("date"))[:10]
        if close is None or not date:
            continue
        rows.append({"date": date, "open": _num(r.get("open")), "high": _num(r.get("high")), "low": _num(r.get("low")),
                     "close": close, "volume": _num(r.get("volume")), "amount": _num(r.get("amount")),
                     "adjust": adjust, "source": str(r.get("source", "tencent") or "tencent")})
    rows.sort(key=lambda x: x["date"])
    return rows


def _retry_call(fn: Callable[[], Any], *, label: str = "", logger: Any = None, jitter: tuple[float, float] = (0.2, 0.5),
                max_retries: int = 3, base_backoff: float = 1.0, max_backoff: float = 30.0) -> Any:
    """请求前随机抖动（默认 0.2~0.5s），失败后指数退避重试（base*2^n + 抖动）。"""
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        time.sleep(random.uniform(*jitter))
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < max_retries:
                delay = min(base_backoff * (2 ** attempt), max_backoff) + random.uniform(*jitter)
                if logger is not None:
                    logger.warning("%s 第 %d/%d 次失败，%.1fs 后重试: %s", label, attempt + 1, max_retries, delay, str(exc)[:200])
                time.sleep(delay)
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"{label} 重试失败（未知错误）")


def fetch_history_to_store(store: HistoryStore, fetcher: Any, codes: list[str], *, names: dict[str, str] | None = None,
                           industry_map: dict[str, str] | None = None, count: int = 250,
                           progress: Callable[[int, int], None] | None = None, logger: Any = None,
                           workers: int = 3, force: bool = False, fetcher_factory: Callable[[], Any] | None = None,
                           jitter: tuple[float, float] = (0.2, 0.5), max_retries: int = 3,
                           base_backoff: float = 1.0, delist_dates: dict[str, str] | None = None,
                           adjust: str = "hfq") -> dict[str, Any]:
    """在线抓取个股日K（腾讯主源）写入历史库；指数（沪深300/上证等）一并抓取。

    adjust 复权口径：
    - "hfq"（默认，回测用）：后复权（乘法因子）——不产生负价，且等比缩放保留真实收益率，
      收益率/动量/突破幅度等比率指标口径正确；
    - "qfq"：前复权（腾讯为减法/混合调整）——仅用于与实盘前复权缓存对齐，用于回测会扭曲
      涨跌幅与动量（高分红/高送转股历史价甚至为负），不可用于收益率统计。
    口径切换时整只股票旧口径行会被替换，避免两种口径混在同一序列。

    - 请求前随机抖动 0.2~0.5s + 失败指数退避重试（最多 max_retries 次）；
    - 线程安全并发：默认 3 线程，每个线程可持有独立 fetcher（避免共享 HTTP 会话竞争）；
    - 断点续传：先抓指数确定最新交易日 target_date；若某股票已入库根数 >= count 且最新日期 >= target_date，则跳过。
      退市股以退市日为新鲜度基准（其最新一根天然早于市场最新日），否则每次都会重抓。
      历史库写入为逐只原子提交（INSERT OR REPLACE + meta 更新同一事务），中断后重跑即可从断点继续。
    - 账户/数据诚实：只使用腾讯前复权源（priority=["tencent"]），失败不静默切换为不复权源，未完成的股票下次续传。
    """
    logger = logger or logging.getLogger("ashare_planner.backtest")
    names = names or {}
    industry_map = industry_map or {}
    delist_dates = delist_dates or {}
    workers = max(1, int(workers or 1))
    t0 = time.time()

    # 1) 先抓指数，确定最新交易日（用于断点续传的新鲜度判断）
    target_date: str | None = None
    for sym in INDEX_SYMBOLS:
        try:
            b = _retry_call(lambda s=sym: fetcher.fetch_index_daily_bars(s, count=max(250, int(count)), use_cache=False),
                            label=f"指数 {sym}", logger=logger, jitter=jitter, max_retries=max_retries, base_backoff=base_backoff)
            rows = [{"date": str(r["date"])[:10], "open": _num(r["open"]), "high": _num(r["high"]), "low": _num(r["low"]),
                     "close": _num(r["close"]), "volume": _num(r["volume"])} for r in b.to_dict("records") if _num(r.get("close")) is not None]
            if rows:
                store.save_index(sym, rows, source="tencent")
                d = max(r["date"] for r in rows)
                target_date = max(target_date or d, d)
        except Exception as exc:  # noqa: BLE001
            logger.warning("指数历史抓取失败 %s: %s", sym, exc)
    if target_date is None:
        logger.warning("指数抓取失败，无法确定最新交易日，本次不跳过任何股票（全部尝试抓取）")

    # 2) 断点续传筛选
    todo: list[str] = []
    skipped = 0
    for code in codes:
        code = str(code).zfill(6)
        if not force and target_date:
            latest, n = store.latest_bar_info(code)
            # 退市股以退市日为新鲜度基准：其最后一根K线早于市场最新日，不能要求 >= target_date
            fresh_until = delist_dates.get(code) or target_date
            # 库内口径必须与本次请求一致（qfq 行不能当作 hfq 的断点跳过）
            flags_ok = store.adjust_flags(code) == {adjust}
            if latest and latest >= fresh_until and n >= int(count) and flags_ok:
                skipped += 1
                continue
        todo.append(code)

    total = len(codes)
    done_lock = threading.Lock()
    state = {"done": skipped, "ok": 0, "fail": 0}

    def _report() -> None:
        if progress is not None:
            progress(state["done"], total)

    if skipped:
        _report()

    # 3) 线程内独立 fetcher（线程安全）
    local = threading.local()

    def _get_fetcher() -> Any:
        if fetcher_factory is None:
            return fetcher
        f = getattr(local, "fetcher", None)
        if f is None:
            f = fetcher_factory()
            local.fetcher = f
        return f

    def _work(code: str) -> int:
        bars = _retry_call(lambda: _get_fetcher().fetch_daily_bars(code, count=int(count), adjust=adjust, use_cache=False, priority=["tencent"]),
                           label=f"日K {code}", logger=logger, jitter=jitter, max_retries=max_retries, base_backoff=base_backoff)
        if bars is None or bars.empty:
            raise RuntimeError("腾讯日K为空")
        rows = _bars_to_history_rows(bars)
        if not rows:
            raise RuntimeError("日K无有效行")
        for r in rows:
            r["adjust"] = adjust
        source = str(bars["source"].iloc[-1]) if "source" in bars.columns and len(bars) else "tencent"
        # 口径不一致时整只替换旧行；同口径则原地覆盖（等价于 upsert）
        replace = bool(store.adjust_flags(code) - {adjust})
        store.save_bars(code, rows, name=names.get(code, ""), source=source, replace=replace)
        store.save_meta(code, names.get(code, ""), industry_map.get(code, ""), delist_date=delist_dates.get(code, ""))
        return len(rows)

    if todo:
        with ThreadPoolExecutor(max_workers=min(workers, len(todo)), thread_name_prefix="hist-fetch") as ex:
            futs = {ex.submit(_work, code): code for code in todo}
            for fut in as_completed(futs):
                code = futs[fut]
                try:
                    fut.result()
                    with done_lock:
                        state["ok"] += 1; state["done"] += 1
                except Exception as exc:  # noqa: BLE001
                    with done_lock:
                        state["fail"] += 1; state["done"] += 1
                    logger.warning("历史抓取失败 code=%s: %s", code, exc)
                _report()

    return {"ok": state["ok"], "fail": state["fail"], "skipped": skipped, "total": total,
            "latest_date": target_date, "elapsed": round(time.time() - t0, 1)}
