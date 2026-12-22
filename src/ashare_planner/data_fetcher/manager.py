"""多源主备调度管理器（第二步实现）。

职责：
    - 实时行情：按 quote_priority（腾讯 -> 新浪 -> 东财）逐源尝试；批量失败时拆小批重试；
      单只代码可跨源补齐；最终输出标准化 DataFrame（带 source / stale / quality / fetched_at）。
    - 历史日K：按 history_priority（腾讯 -> 新浪 -> 东财）逐源尝试，返回标准化日K DataFrame；
      日K缺失时自动降级：东财失败 -> 腾讯/新浪日线兜底计算均线。
    - 深度数据：东财资金流向 / 行业板块，带缓存与降级（失败返回空并标 depth_quality）。
    - 缓存：行情/日K/资金流/板块分别使用 config TTL；全部源失败时允许返回过期缓存（stale=True）。
    - 指标：均线（MA5/10/20/60）与量比由 indicators 统一计算并合并到标准化行情表。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .base import (
    CircuitOpenError,
    DataSource,
    DataUnavailableError,
    ParseError,
    SourceError,
    normalize_code,
    normalize_symbol,
    to_eastmoney_secid,
    to_float,
    to_int,
)
from .cache import LocalCache
from .cleaner import STD_QUOTE_COLUMNS, filter_universe, to_standard_frame
from .eastmoney import EastmoneySource
from .http_client import ResilientHttpClient
from .indicators import MA_PERIODS, add_indicators, bars_to_frame
from .sina import SinaSource
from .tencent import TencentSource

_SOURCE_CLASSES: dict[str, type[DataSource]] = {
    "tencent": TencentSource,
    "sina": SinaSource,
    "eastmoney": EastmoneySource,
}

def parse_sina_market_list(text: str) -> list[dict[str, Any]]:
    """解析新浪 Market_Center.getHQNodeData 分页 JSON（对象数组）；空页返回 []。"""
    if not text or not text.strip():
        raise ParseError("新浪全市场列表响应为空", source="sina")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"新浪全市场列表 JSON 解码失败: {exc}", source="sina") from exc
    if payload is None:
        return []
    if not isinstance(payload, list):
        raise ParseError("新浪全市场列表不是 JSON 数组", source="sina")
    return [item for item in payload if isinstance(item, dict)]


def _parse_eastmoney_list(text: str) -> tuple[list[dict[str, Any]], int | None]:
    """解析东财 clist 分页 JSON：返回 (diff 列表, total)。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"东财全市场列表 JSON 解码失败: {exc}", source="eastmoney") from exc
    if not isinstance(payload, dict) or payload.get("rc") not in (0, "0"):
        raise ParseError("东财全市场列表 rc 异常", source="eastmoney")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ParseError("东财全市场列表 data 为空", source="eastmoney")
    diff = data.get("diff")
    if isinstance(diff, dict):
        diff = list(diff.values())
    if not isinstance(diff, list):
        raise ParseError("东财全市场列表 diff 格式异常", source="eastmoney")
    return [item for item in diff if isinstance(item, dict)], data.get("total")


def _parse_index_quotes(text: str) -> list[dict[str, Any]]:
    """解析腾讯指数实时行情（与个股相同 v_xxx="~" 格式，指数名如 上证指数）。"""
    from .tencent import parse_tencent_quotes

    out: list[dict[str, Any]] = []
    for r in parse_tencent_quotes(text):
        out.append({"symbol": r.get("symbol", ""), "code": r.get("code", ""), "name": r.get("name", ""), "price": r.get("price"),
                    "prev_close": r.get("prev_close"), "change_pct": r.get("change_pct"), "quote_time": r.get("quote_time", ""), "source": "tencent"})
    return out


def _parse_tencent_industry_rank(text: str) -> list[dict[str, Any]]:
    """解析腾讯行业排行榜 JSON：data.rank_list[]。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"腾讯行业榜 JSON 解码失败: {exc}", source="tencent") from exc
    if not isinstance(payload, dict) or payload.get("code") not in (0, "0"):
        raise ParseError(f"腾讯行业榜返回异常 code={payload.get('code') if isinstance(payload, dict) else '?'}", source="tencent")
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("rank_list"), list) or not data["rank_list"]:
        raise ParseError("腾讯行业榜 rank_list 为空", source="tencent")
    rows: list[dict[str, Any]] = []
    for item in data["rank_list"]:
        if not isinstance(item, dict):
            continue
        lzg = item.get("lzg") if isinstance(item.get("lzg"), dict) else {}
        rows.append({
            "code": str(item.get("code") or ""), "name": str(item.get("name") or ""),
            "zdf": to_float(item.get("zdf")), "zdf_d5": to_float(item.get("zdf_d5")), "zdf_d20": to_float(item.get("zdf_d20")),
            "zdf_d60": to_float(item.get("zdf_d60")), "zljlr": to_float(item.get("zljlr")), "zljlr_d5": to_float(item.get("zljlr_d5")),
            "zljlr_d20": to_float(item.get("zljlr_d20")), "zgb": str(item.get("zgb") or ""), "turnover": to_float(item.get("turnover")),
            "stock_type": str(item.get("stock_type") or ""),
            "leader_code": str(lzg.get("code") or ""), "leader_name": str(lzg.get("name") or ""), "leader_change_pct": to_float(lzg.get("zdf")),
            "source": "tencent",
        })
    return rows


def _parse_tencent_index(text: str, symbol: str) -> list[dict[str, Any]]:
    """解析腾讯指数日K（data[symbol].day 或 qfqday）。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"腾讯指数日K JSON 解码失败: {exc}", source="tencent") from exc
    node = ((payload or {}).get("data") or {}).get(symbol)
    if not isinstance(node, dict):
        raise ParseError(f"腾讯指数日K缺少 data.{symbol}", source="tencent")
    raw = node.get("day") or node.get("qfqday")
    if not isinstance(raw, list) or not raw:
        raise ParseError(f"腾讯指数日K无 day 数组: {symbol}", source="tencent")
    rows = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 6:
            raise ParseError(f"腾讯指数日K行字段不足: {item!r}", source="tencent")
        rows.append({"date": str(item[0]), "open": to_float(item[1]), "close": to_float(item[2]), "high": to_float(item[3]),
                     "low": to_float(item[4]), "volume": to_int(item[5]), "source": "tencent", "adjust": "none"})
    rows.sort(key=lambda r: r["date"])
    return rows


def _parse_em_index(text: str, symbol: str) -> list[dict[str, Any]]:
    """解析东财指数日K（data.klines CSV）。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"东财指数日K JSON 解码失败: {exc}", source="eastmoney") from exc
    data = (payload or {}).get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("klines"), list) or not data["klines"]:
        raise ParseError(f"东财指数日K无 klines: {symbol}", source="eastmoney")
    rows = []
    for line in data["klines"]:
        p = str(line).split(",")
        if len(p) < 6:
            raise ParseError(f"东财指数日K行字段不足: {line!r}", source="eastmoney")
        rows.append({"date": p[0], "open": to_float(p[1]), "close": to_float(p[2]), "high": to_float(p[3]),
                     "low": to_float(p[4]), "volume": to_int(p[5]), "amount": to_float(p[6]) if len(p) > 6 else None,
                     "source": "eastmoney", "adjust": "none"})
    rows.sort(key=lambda r: r["date"])
    return rows


def _parse_sina_index(text: str, symbol: str) -> list[dict[str, Any]]:
    """解析新浪指数日K JSON 数组（volume 单位：股，换算为手）。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"新浪指数日K JSON 解码失败: {exc}", source="sina") from exc
    if not isinstance(payload, list) or not payload:
        raise ParseError(f"新浪指数日K为空: {symbol}", source="sina")
    rows = []
    for item in payload:
        if not isinstance(item, dict) or "day" not in item:
            raise ParseError(f"新浪指数日K行格式异常: {item!r}", source="sina")
        vol = to_float(item.get("volume"))
        rows.append({"date": str(item["day"])[:10], "open": to_float(item.get("open")), "close": to_float(item.get("close")),
                     "high": to_float(item.get("high")), "low": to_float(item.get("low")),
                     "volume": int(vol / 100) if vol is not None else None, "source": "sina", "adjust": "none"})
    rows.sort(key=lambda r: r["date"])
    return rows


QUOTE_FIELDS = [
    "code", "name", "price", "prev_close", "open", "high", "low", "change", "change_pct",
    "volume", "amount", "turnover_rate", "volume_ratio", "amplitude", "pe_ttm", "pb",
    "float_market_cap", "total_market_cap", "quote_time", "limit_up", "limit_down", "industry",
]


class MarketDataFetcher:
    """统一入口：对外只暴露 fetch_quotes / fetch_daily_bars / fetch_fund_flow 等标准化方法。"""

    def __init__(
        self,
        config: dict[str, Any],
        *,
        http: ResilientHttpClient | None = None,
        cache: LocalCache | None = None,
        sources: dict[str, DataSource] | None = None,
        clock: Any = None,
        logger: logging.Logger | None = None,
        cache_dir: str | None = None,
    ):
        self.config = config
        self.logger = logger or logging.getLogger("ashare_planner.data_fetcher")
        ds = config["data_sources"]
        self.http = http or ResilientHttpClient(config, logger=self.logger)
        cache_dir = cache_dir or (config.get("paths", {}).get("cache_dir") or "data/cache")
        self.cache = cache or LocalCache(ds.get("cache", {}), cache_dir, clock=clock or datetime.now().timestamp, logger=self.logger)
        self._now = clock or (lambda: datetime.now().timestamp())
        self._sources: dict[str, DataSource] = sources or {
            name: cls(config, self.http) for name, cls in _SOURCE_CLASSES.items() if ds.get(name, {}).get("enabled", True)
        }
        self.quote_priority = [s for s in ds.get("quote_priority", ["tencent", "sina", "eastmoney"]) if s in self._sources]
        self.history_priority = [s for s in ds.get("history_priority", ["tencent", "sina", "eastmoney"]) if s in self._sources]
        self.batch_size = max(1, int(ds.get("request", {}).get("batch_size", 60)))
        self.last_errors: dict[str, str] = {}

    # ---------- 实时行情 ----------
    def fetch_quotes(self, codes: list[str], *, use_cache: bool = True, enrich_ma: bool = False, apply_universe_filter: bool = False) -> pd.DataFrame:
        """批量获取实时行情，返回标准化 DataFrame（index 重置，code 为 6 位字符串）。"""
        wanted: list[str] = []
        for raw in codes:
            try:
                c = normalize_code(raw)
            except ValueError:
                continue
            if c not in wanted:
                wanted.append(c)
        if not wanted:
            return pd.DataFrame(columns=STD_QUOTE_COLUMNS)
        rows: dict[str, dict[str, Any]] = {}
        stale_candidates: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        self.last_errors = {}
        # 先查未过期缓存
        pending: list[str] = []
        for code in wanted:
            hit = self.cache.get(f"quote:{code}", "quote") if use_cache else None
            if hit is not None:
                rows[code] = dict(hit.payload)
            else:
                pending.append(code)
        # 未命中部分按优先级批量请求
        for source in self.quote_priority:
            if not pending:
                break
            still_missing: list[str] = []
            for start in range(0, len(pending), self.batch_size):
                chunk = pending[start:start + self.batch_size]
                try:
                    batch = self._sources[source].fetch_quotes(chunk)
                except SourceError as exc:
                    self.last_errors[source] = str(exc)
                    errors.append(f"{source}: {exc}")
                    if isinstance(exc, CircuitOpenError):
                        self.logger.debug("实时行情源 %s 熔断中，跳过", source)
                    else:
                        self.logger.warning("实时行情源 %s 失败，切换备源: %s", source, exc)
                    still_missing.extend(chunk)
                    continue
                got: dict[str, dict[str, Any]] = {}
                for item in batch:
                    code = str(item.get("code", "")).zfill(6)
                    got[code] = item
                for code in chunk:
                    if code in got:
                        item = got[code]
                        rows[code] = item
                        if use_cache:
                            self.cache.set(f"quote:{code}", item)
                    else:
                        still_missing.append(code)
            pending = still_missing
        # 仍然缺失：尝试过期缓存
        for code in pending:
            hit = self.cache.get(f"quote:{code}", "quote", allow_stale=True) if use_cache else None
            if hit is not None and hit.stale:
                payload = dict(hit.payload)
                payload["stale"] = True
                stale_candidates[code] = payload
                rows[code] = payload
                errors.append(f"{code}: 实时源全部失败，返回过期缓存(age={int(hit.age)}s)")
            else:
                errors.append(f"{code}: 所有实时行情源均不可用")
        if not rows:
            raise DataUnavailableError("实时行情全部失败: " + "; ".join(errors[:5]))
        ordered = [rows[c] for c in wanted if c in rows]
        df = self._standardize_quotes(ordered)
        if enrich_ma:
            df = self.attach_moving_averages(df, use_cache=use_cache)
        if apply_universe_filter:
            df = filter_universe(df, self.config.get("universe", {}))
        return df

    def _standardize_quotes(self, rows: list[dict[str, Any]]) -> pd.DataFrame:
        now = datetime.fromtimestamp(self._now()).strftime("%Y-%m-%d %H:%M:%S")
        cleaned: list[dict[str, Any]] = []
        for raw in rows:
            item = {k: raw.get(k) for k in QUOTE_FIELDS}
            for extra in ("bid1", "ask1", "float_shares", "total_shares"):
                if extra in raw:
                    item[extra] = raw.get(extra)
            item["code"] = str(item.get("code") or "").zfill(6)
            item["symbol"] = normalize_symbol(item["code"])
            for col in ("price", "prev_close", "open", "high", "low", "change", "change_pct", "volume", "amount",
                        "turnover_rate", "volume_ratio", "amplitude", "pe_ttm", "pb", "float_market_cap", "total_market_cap"):
                item[col] = to_float(item.get(col))
            if item["volume"] is not None:
                item["volume"] = to_int(item["volume"])
            item["source"] = raw.get("source", "")
            item["fetched_at"] = now
            item["stale"] = bool(raw.get("stale", False))
            item["quality"] = raw.get("quality") or ("ok" if item["price"] else "missing")
            cleaned.append(item)
        df = to_standard_frame(cleaned)
        return df

    def _attach_ma_columns(self, df: pd.DataFrame, bars: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        for n in MA_PERIODS:
            out[f"ma{n}"] = float("nan")
        for col in ("vol_ma5", "prev_vol_ma5", "above_ma20_pct"):
            out[col] = float("nan")
        if bars is None or bars.empty:
            return out
        # 按 code 取最后一根K线的均线与量比
        for idx, row in out.iterrows():
            code = str(row["code"]).zfill(6)
            sub = bars[bars["code"] == code]
            if sub.empty:
                continue
            last = sub.iloc[-1]
            for n in MA_PERIODS:
                out.at[idx, f"ma{n}"] = last.get(f"ma{n}", float("nan"))
            out.at[idx, "vol_ma5"] = last.get("vol_ma5", float("nan"))
            out.at[idx, "above_ma20_pct"] = last.get("above_ma20_pct", float("nan"))
            # 若为盘中实时，可用实时成交量估算量比
            if row.get("volume") is not None and pd.notna(last.get("prev_vol_ma5")) and last.get("prev_vol_ma5"):
                out.at[idx, "volume_ratio_est"] = float(row["volume"]) / float(last["prev_vol_ma5"])
        return out

    def attach_moving_averages(self, df: pd.DataFrame, *, use_cache: bool = True, days: int = 80) -> pd.DataFrame:
        """为实时行情表补齐 MA5/MA10/MA20/MA60（来自日K；日K失败则这些列为 NaN，不抛错）。"""
        if df is None or df.empty:
            return df
        frames: list[pd.DataFrame] = []
        for code in df["code"].tolist():
            try:
                bars = self.fetch_daily_bars(code, count=days, use_cache=use_cache)
                if not bars.empty:
                    frames.append(bars)
            except DataUnavailableError as exc:
                self.last_errors[f"ma:{code}"] = str(exc)
        if not frames:
            return self._attach_ma_columns(df, pd.DataFrame())
        all_bars = pd.concat(frames, ignore_index=True)
        return self._attach_ma_columns(df, all_bars)

    # ---------- 历史日K ----------
    def fetch_daily_bars(
        self,
        code: str,
        count: int = 120,
        *,
        adjust: str = "qfq",
        use_cache: bool = True,
        priority: list[str] | None = None,
    ) -> pd.DataFrame:
        """获取单只股票日K（带均线指标），按 history_priority 主备切换。

        返回列：code, symbol, date, open, high, low, close, volume, amount, source, adjust,
                ma5, ma10, ma20, ma60, vol_ma5, prev_vol_ma5, volume_ratio, volume_ratio_5, pct_chg, above_ma20_pct
        """
        code = normalize_code(code)
        order = [s for s in (priority or self.history_priority) if s in self._sources]
        if not order:
            raise DataUnavailableError(f"没有可用的日K数据源 code={code}")

        def _key(source: str) -> str:
            # 缓存按“实际数据源”隔离：东财恢复后可立即重新使用东财主源，不被腾讯/新浪兜底缓存遮蔽
            return f"kline:{source}:{adjust}:{int(count)}:{code}"

        errors: list[str] = []
        # 第一轮：按优先级取未过期缓存（不发请求）
        if use_cache:
            for source in order:
                hit = self.cache.get(_key(source), "history_daily")
                if hit is not None:
                    return self._frame_from_cache(hit.payload)
        # 第二轮：未命中缓存的源按优先级请求；一旦有源成功立即返回，不再尝试后续备源
        # （避免主源成功后仍被已熔断/限流的备源拖慢或覆盖）
        for source in order:
            try:
                rows = self._sources[source].fetch_daily_bars(code, count=count, adjust=adjust)
                if not rows:
                    raise ParseError(f"{source} 日K为空", source=source)
                df = bars_to_frame(rows)
                df = add_indicators(df, MA_PERIODS)
                # 复权口径：东财/腾讯为前复权；新浪为不复权，标注在 adjust 列
                df["adjust"] = rows[0].get("adjust", adjust)
                if use_cache:
                    self.cache.set(_key(source), rows)
                return df
            except SourceError as exc:
                errors.append(f"{source}: {exc}")
                self.last_errors[f"kline:{code}:{source}"] = str(exc)
                if isinstance(exc, CircuitOpenError):
                    # 该源正处于熔断冷却期：快速跳过即可，不逐只刷警告
                    self.logger.debug("日K源 %s 熔断中(code=%s)，跳过", source, code)
                else:
                    self.logger.warning("日K源 %s 失败(code=%s)，切换备源: %s", source, code, exc)
        if use_cache:
            for source in order:
                hit = self.cache.get(_key(source), "history_daily", allow_stale=True)
                if hit is not None and hit.stale:
                    self.last_errors[f"kline:{code}:stale"] = f"全部日K源失败，返回过期缓存 source={source} age={int(hit.age)}s"
                    return self._frame_from_cache(hit.payload)
        raise DataUnavailableError(f"日K全部数据源失败 code={code}: " + "; ".join(errors))

    def _frame_from_cache(self, rows: list[dict[str, Any]]) -> pd.DataFrame:
        df = bars_to_frame(rows)
        df = add_indicators(df, MA_PERIODS)
        return df

    # ---------- 指数日K（大盘均线过滤用；腾讯/东财，最后新浪兜底） ----------
    def fetch_index_daily_bars(self, symbol: str = "sh000001", count: int = 80, *, use_cache: bool = True) -> pd.DataFrame:
        """获取指数日K（默认上证指数），用于大盘均线状态判断。

        数据源：腾讯 fqkline（data[symbol].day）-> 东财 push2his（secid 1.000001）-> 新浪 KLineData。
        返回列：date, open, high, low, close, volume, source, adjust（指数不复权，adjust=none）。
        全部失败抛 DataUnavailableError（由 market_regime 按 data_missing_action 降级为禁止新开仓）。
        """
        sym = normalize_symbol(symbol)
        code = sym[2:]
        key = f"index_kline:{sym}:{int(count)}"
        cols = ["date", "open", "high", "low", "close", "volume", "source", "adjust"]
        if use_cache:
            hit = self.cache.get(key, "history_daily")
            if hit is not None:
                return self._index_frame(hit.payload)
        errors: list[str] = []
        # 1) 腾讯
        try:
            tcfg = self.config["data_sources"]["tencent"]
            url = tcfg["kline_url"].format(symbol=sym, period="day", start="", end="", count=int(count), adjust="qfq")
            rows = self.http.get("tencent", url, referer=tcfg.get("referer"), encoding=tcfg.get("encoding", "gbk"),
                                 parse=lambda text: _parse_tencent_index(text, sym))
            return self._cache_index(key, rows, use_cache)
        except SourceError as exc:
            errors.append(f"tencent: {exc}")
            self.last_errors[f"index:{sym}:tencent"] = str(exc)
        # 2) 东财
        try:
            em = self._sources.get("eastmoney")
            if em is None:
                raise SourceError("eastmoney 未启用", source="eastmoney")
            secid = to_eastmoney_secid(sym)
            ecfg = self.config["data_sources"]["eastmoney"]
            url = ecfg["kline_url"].format(secid=secid, klt=101, fqt=1, count=int(count))
            rows = self.http.get("eastmoney", url, referer=ecfg.get("referer"), encoding="utf-8",
                                 parse=lambda text: _parse_em_index(text, sym), breaker_key="eastmoney:kline")
            return self._cache_index(key, rows, use_cache)
        except SourceError as exc:
            errors.append(f"eastmoney: {exc}")
            self.last_errors[f"index:{sym}:eastmoney"] = str(exc)
        # 3) 新浪
        try:
            scfg = self.config["data_sources"]["sina"]
            url = scfg["kline_url"].format(symbol=sym, scale=240, count=int(count))
            rows = self.http.get("sina", url, referer=scfg.get("referer"), encoding=scfg.get("encoding", "gb18030"),
                                 parse=lambda text: _parse_sina_index(text, sym))
            return self._cache_index(key, rows, use_cache)
        except SourceError as exc:
            errors.append(f"sina: {exc}")
            self.last_errors[f"index:{sym}:sina"] = str(exc)
        if use_cache:
            hit = self.cache.get(key, "history_daily", allow_stale=True)
            if hit is not None and hit.stale:
                self.last_errors[f"index:{sym}:stale"] = "指数日K全部源失败，返回过期缓存"
                return self._index_frame(hit.payload)
        raise DataUnavailableError(f"指数日K全部源失败 {sym}: " + "; ".join(errors))

    def _cache_index(self, key: str, rows: list[dict[str, Any]], use_cache: bool) -> pd.DataFrame:
        if use_cache:
            self.cache.set(key, rows)
        return self._index_frame(rows)

    @staticmethod
    def _index_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
        df = bars_to_frame(rows)
        for col in ("open", "high", "low", "close", "volume"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
        return df

    # ---------- 深度数据：资金流向 / 板块（新浪为主，稳定；东财不再作为依赖） ----------
    def _sina_fund_flow_rows(self, code: str, count: int) -> list[dict[str, Any]]:
        from . import sina as sina_module

        sym = normalize_symbol(code)
        return sina_module.fetch_sina_fund_flow(sym, count=count)

    def fetch_fund_flow(self, code: str, count: int = 5, *, use_cache: bool = True) -> pd.DataFrame:
        """获取个股资金流向（新浪 MoneyFlow 历史，单位：元；失败降级为空 DataFrame，不抛错）。

        说明：新浪字段 r0_net=超大单净流入（本系统映射为主力净流入）、r1_net=大单、r2_net=中单、r3_net=小单；
        netamount=当日净流入合计；ratioamount=净流入率（小数，转换为 %）。
        """
        code = normalize_code(code)
        key = f"fund_flow:{int(count)}:{code}"
        cols = ["code", "symbol", "date", "main_net_inflow", "small_net_inflow", "medium_net_inflow",
                "large_net_inflow", "super_large_net_inflow", "total_net_inflow", "main_net_inflow_ratio", "source"]
        if use_cache:
            hit = self.cache.get(key, "fund_flow")
            if hit is not None:
                return pd.DataFrame(hit.payload)
        try:
            rows = self._sina_fund_flow_rows(code, count)
            if not rows:
                raise ParseError(f"新浪资金流无数据: {code}", source="sina")
            if use_cache:
                self.cache.set(key, rows)
            return pd.DataFrame(rows)
        except Exception as exc:  # noqa: BLE001
            self.last_errors[f"fund_flow:{code}"] = str(exc)
            self.logger.warning("资金流向获取失败 code=%s: %s", code, exc)
            if use_cache:
                hit = self.cache.get(key, "fund_flow", allow_stale=True)
                if hit is not None and hit.stale:
                    return pd.DataFrame(hit.payload)
            return pd.DataFrame(columns=cols)

    def fetch_sector_list(self, count: int = 50, *, use_cache: bool = True) -> pd.DataFrame:
        """获取新浪行业板块涨幅榜（49 个新浪行业，按涨幅降序取前 count；失败返回空表）。"""
        from . import sina as sina_module

        cols = ["rank", "sector_code", "sector_name", "change_pct", "stock_count", "leading_stock", "leading_stock_pct", "amount", "source"]
        key = f"sector_list:{int(count)}"
        if use_cache:
            hit = self.cache.get(key, "sector")
            if hit is not None:
                return pd.DataFrame(hit.payload)
        try:
            rows = sina_module.fetch_sina_industry_list()
            if not rows:
                raise ParseError("新浪行业板块返回空", source="sina")
            rows = rows[: max(1, int(count))]
            if use_cache:
                self.cache.set(key, rows)
            return pd.DataFrame(rows)
        except Exception as exc:  # noqa: BLE001
            self.last_errors["sector_list"] = str(exc)
            self.logger.warning("行业板块获取失败: %s", exc)
            if use_cache:
                hit = self.cache.get(key, "sector", allow_stale=True)
                if hit is not None and hit.stale:
                    return pd.DataFrame(hit.payload)
            return pd.DataFrame(columns=cols)

    def _sector_membership(self, *, use_cache: bool = True) -> dict[str, dict[str, Any]]:
        """构建“股票代码 -> 新浪行业板块行情”映射（新浪 49 个行业成分股并集，带 7 天缓存）。

        说明：新浪行业分类为“汽车制造/酿酒行业/电子信息”等较粗粒度；某只股票若不在任何行业成分中
        （例如部分次新或停牌股），由调用方回退到新浪 F10 所属行业 + 行业涨幅榜匹配。
        """
        key = "sina_industry_members"
        if use_cache:
            hit = self.cache.get(key, "stock_profile")
            if hit is not None and hit.payload:
                return {str(k).zfill(6): v for k, v in hit.payload.items()}
        from . import sina as sina_module

        industries = self.fetch_sector_list(count=100, use_cache=use_cache)
        if industries is None or industries.empty:
            return {}
        mapping: dict[str, dict[str, Any]] = {}
        for sec in industries.to_dict("records"):
            code = str(sec.get("sector_code") or "")
            if not code:
                continue
            for page in range(1, 8):
                try:
                    members = sina_module.fetch_sina_industry_constituents(code, page=page, num=80)
                except Exception as exc:  # noqa: BLE001
                    self.last_errors[f"sector_members:{code}:p{page}"] = str(exc)
                    break
                if not members:
                    break
                for item in members:
                    sym = str(item.get("symbol") or "").lower()
                    num = str(item.get("code") or sym[2:] or "").zfill(6)
                    mapping.setdefault(num, {
                        "sector_code": code, "sector_name": str(sec.get("sector_name") or ""),
                        "sector_change_pct": float(sec["change_pct"]) if sec.get("change_pct") is not None and pd.notna(sec.get("change_pct")) else None,
                        "sector_rank": int(sec["rank"]) if sec.get("rank") is not None and pd.notna(sec.get("rank")) else None,
                        "sector_stock_count": int(sec["stock_count"]) if sec.get("stock_count") is not None and pd.notna(sec.get("stock_count")) else None,
                        "sector_leading_stock": str(sec.get("leading_stock") or ""),
                        "source": "sina",
                    })
                if len(members) < 80:
                    break
        if mapping and use_cache:
            self.cache.set(key, mapping)
        return mapping

    def fetch_stock_sectors(self, code: str, *, use_cache: bool = True) -> pd.DataFrame:
        """获取个股所属行业板块及板块涨跌（新浪行业成分映射；缺失时回退新浪 F10 所属行业 + 行业涨幅榜）。"""
        code = normalize_code(code)
        cols = ["code", "sector_code", "sector_name", "sector_change_pct", "sector_rank", "source"]
        key = f"stock_sectors:{code}"
        if use_cache:
            hit = self.cache.get(key, "sector")
            if hit is not None:
                return pd.DataFrame(hit.payload)
        try:
            mapping = self._sector_membership(use_cache=use_cache)
            info = mapping.get(code)
            if info is None:
                from . import sina as sina_module

                f10_name = sina_module.fetch_sina_f10_industry(code)
                if f10_name:
                    industries = self.fetch_sector_list(count=100, use_cache=use_cache)
                    match = industries[industries["sector_name"].astype(str).str.contains(f10_name[:2], na=False)] if not industries.empty else industries
                    if match is not None and not match.empty:
                        row = match.iloc[0]
                        info = {"sector_code": str(row["sector_code"]), "sector_name": str(row["sector_name"]),
                                "sector_change_pct": float(row["change_pct"]) if pd.notna(row["change_pct"]) else None,
                                "sector_rank": int(row["rank"]) if pd.notna(row["rank"]) else None,
                                "sector_stock_count": int(row["stock_count"]) if pd.notna(row["stock_count"]) else None,
                                "source": "sina:f10+industry"}
                    else:
                        info = {"sector_code": "", "sector_name": f10_name, "sector_change_pct": None, "sector_rank": None, "source": "sina:f10"}
            if not info:
                return pd.DataFrame(columns=cols)
            rows = [{"code": code, **info}]
            if use_cache:
                self.cache.set(key, rows)
            return pd.DataFrame(rows)
        except Exception as exc:  # noqa: BLE001
            self.last_errors[f"stock_sectors:{code}"] = str(exc)
            self.logger.warning("个股板块获取失败 code=%s: %s", code, exc)
            return pd.DataFrame(columns=cols)

    # ---------- 全市场股票池快照（新浪优先，东财/本地快照兜底） ----------
    def fetch_market_snapshot(self, *, use_cache: bool = True, priority: list[str] | None = None) -> pd.DataFrame:
        """拉取全市场 A 股实时快照（代码/名称/现价/涨跌幅/换手率/成交额/流通市值/量比）。

        优先级取自 config.universe.stock_list_priority，默认 ["sina", "eastmoney", "local_snapshot"]：
            - sina：vip.stock.finance.sina.com.cn Market_Center.getHQNodeData 分页（每页 100，约 56 页）；
            - eastmoney：push2 clist 分页（每页 100，约 56 页）；
            - local_snapshot：data/cache/market_snapshot.json 最近一次成功快照。
        结果写入缓存（TTL=stock_list_seconds），供选股引擎做全市场初筛。
        """
        cols = ["code", "name", "price", "change_pct", "high", "low", "open", "prev_close", "volume", "amount", "turnover_rate",
                "volume_ratio", "float_market_cap", "total_market_cap", "source"]
        if use_cache:
            hit = self.cache.get("market_snapshot", "stock_list")
            if hit is not None and hit.payload:
                df = pd.DataFrame(hit.payload)
                return self._standardize_snapshot(df, stale=hit.stale)
        order = priority or self.config.get("universe", {}).get("stock_list_priority", ["sina", "eastmoney", "local_snapshot"])
        errors: list[str] = []
        for source in order:
            try:
                if source == "sina":
                    rows = self._fetch_market_sina()
                elif source == "eastmoney":
                    rows = self._fetch_market_eastmoney()
                elif source == "local_snapshot":
                    rows = self._load_snapshot_file()
                else:
                    continue
                if not rows:
                    raise ParseError(f"{source} 全市场快照为空", source=source)
                self.last_errors.pop("market_snapshot", None)
                if use_cache:
                    self.cache.set("market_snapshot", rows)
                return self._standardize_snapshot(pd.DataFrame(rows), stale=(source == "local_snapshot"))
            except (SourceError, ValueError, KeyError) as exc:
                errors.append(f"{source}: {exc}")
                self.last_errors[f"market_snapshot:{source}"] = str(exc)
                self.logger.warning("全市场快照源 %s 失败，切换备源: %s", source, exc)
        # 全部失败：尝试过期缓存/本地快照文件
        if use_cache:
            hit = self.cache.get("market_snapshot", "stock_list", allow_stale=True)
            if hit is not None and hit.payload:
                self.last_errors["market_snapshot:stale"] = "全市场快照使用过期缓存"
                return self._standardize_snapshot(pd.DataFrame(hit.payload), stale=True)
        rows = self._load_snapshot_file()
        if rows:
            self.last_errors["market_snapshot:local"] = "全市场快照使用本地快照文件"
            return self._standardize_snapshot(pd.DataFrame(rows), stale=True)
        raise DataUnavailableError("全市场快照全部数据源失败: " + "; ".join(errors))

    def _standardize_snapshot(self, df: pd.DataFrame, *, stale: bool = False) -> pd.DataFrame:
        out = df.copy()
        out["code"] = out["code"].astype(str).str.zfill(6)
        for col in ("price", "change_pct", "high", "low", "open", "prev_close", "volume", "amount", "turnover_rate", "volume_ratio", "float_market_cap", "total_market_cap"):
            if col in out.columns:
                out[col] = pd.to_numeric(out[col], errors="coerce")
        if "source" not in out.columns:
            out["source"] = "snapshot"
        out["stale"] = bool(stale)
        return out.reset_index(drop=True)

    def _snapshot_path(self) -> str:
        cache_dir = self.config.get("paths", {}).get("cache_dir") or "data/cache"
        return str(Path(cache_dir) / "market_snapshot.json")

    def _load_snapshot_file(self) -> list[dict[str, Any]]:
        path = Path(self._snapshot_path())
        if not path.exists():
            return []
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def _save_snapshot_file(self, rows: list[dict[str, Any]]) -> None:
        path = Path(self._snapshot_path())
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    # ---------- 指数实时行情（多指数一致性）与腾讯行业排行榜（v2 策略上下文） ----------
    def fetch_index_realtime(self, symbols: list[str]) -> pd.DataFrame:
        """腾讯实时行情批量获取指数快照：返回列 symbol, code, name, price, prev_close, change_pct, quote_time。"""
        syms = [normalize_symbol(s) for s in symbols]
        url = self.config["data_sources"]["tencent"]["quote_url"].format(symbols=",".join(syms))
        rows = self.http.get(
            "tencent", url, referer=self.config["data_sources"]["tencent"].get("referer"),
            encoding=self.config["data_sources"]["tencent"].get("encoding", "gbk"),
            parse=lambda text: _parse_index_quotes(text),
        )
        return pd.DataFrame(rows)

    def fetch_tencent_industry_rank(self, count: int = 40, *, use_cache: bool = True) -> list[dict[str, Any]]:
        """腾讯行业排行榜（申万一级 31 个行业）：当日/5/20/60日涨幅、主力净流入、涨跌家数、领涨股。

        接口：https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank?board_code=hy&sort_type=price&direct=down&offset=0&count=40&board_type=hy
        字段：name, code, zdf 当日涨幅%, zdf_d5/d20/d60 区间涨幅%, zljlr 主力净流入(万元), zljlr_d5/d20,
              zgb "上涨/总家数", lzg 领涨股 {code,name,zdf,zxj}, turnover 成交额(万元?), stock_type。
        """
        cols = ["code", "name", "zdf", "zdf_d5", "zdf_d20", "zdf_d60", "zljlr", "zljlr_d5", "zljlr_d20", "zgb", "lzg", "turnover", "stock_type"]
        key = f"tencent_industry_rank:{int(count)}"
        if use_cache:
            hit = self.cache.get(key, "sector")
            if hit is not None and hit.payload:
                return list(hit.payload)
        url = self.config["data_sources"]["tencent"].get("industry_rank_url") or (
            "https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank?board_code=hy&sort_type=price&direct=down&offset=0&count={count}&board_type=hy"
        )
        try:
            payload = self.http.get(
                "tencent", url.format(count=int(count)), referer="https://gu.qq.com/", encoding="utf-8",
                parse=lambda text: _parse_tencent_industry_rank(text),
            )
            rows = payload[: int(count)]
            if use_cache:
                self.cache.set(key, rows)
            return rows
        except SourceError as exc:
            self.last_errors["tencent_industry_rank"] = str(exc)
            self.logger.warning("腾讯行业排行榜获取失败: %s", exc)
            if use_cache:
                hit = self.cache.get(key, "sector", allow_stale=True)
                if hit is not None and hit.stale:
                    return list(hit.payload)
            return []

    def _fetch_market_sina(self) -> list[dict[str, Any]]:
        """新浪全市场行情分页拉取（num=100，最多 80 页），返回标准化字典列表。"""
        base = self.config["data_sources"]["sina"].get("market_list_url") or (
            "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
            "?page={page}&num=100&sort=symbol&asc=1&node=hs_a&symbol=&_s_r_a=page"
        )
        referer = self.config["data_sources"]["sina"].get("referer")
        rows: list[dict[str, Any]] = []
        max_pages = int(self.config["data_sources"].get("request", {}).get("market_snapshot_max_pages", 80))
        for page in range(1, max_pages + 1):
            url = base.format(page=page)
            data = self.http.get(
                "sina", url, referer=referer, encoding="utf-8",
                parse=lambda text: parse_sina_market_list(text),
            )
            if not data:
                break
            for item in data:
                sym = str(item.get("symbol") or "").lower()
                code = str(item.get("code") or sym[2:] or "").zfill(6)
                try:
                    volume_lots = int(float(item.get("volume") or 0) / 100) if item.get("volume") not in (None, "") else None
                except (TypeError, ValueError):
                    volume_lots = None
                try:
                    nmc = float(item.get("nmc")) * 1e4 if item.get("nmc") not in (None, "") else None
                except (TypeError, ValueError):
                    nmc = None
                try:
                    mktcap = float(item.get("mktcap")) * 1e4 if item.get("mktcap") not in (None, "") else None
                except (TypeError, ValueError):
                    mktcap = None
                rows.append({
                    "code": code,
                    "symbol": sym or normalize_symbol(code),
                    "name": str(item.get("name") or "").strip(),
                    "price": to_float(item.get("trade")),
                    "change_pct": to_float(item.get("changepercent")),
                    # V2.2：保留最高/最低/昨收（炸板率、涨跌停判定需要；新浪列表接口本身返回这些字段）
                    "high": to_float(item.get("high")),
                    "low": to_float(item.get("low")),
                    "open": to_float(item.get("open")),
                    "prev_close": to_float(item.get("settlement")),
                    "volume": volume_lots,
                    "amount": to_float(item.get("amount")),
                    "turnover_rate": to_float(item.get("turnoverratio")),
                    "volume_ratio": None,
                    "pe_ttm": to_float(item.get("per")),
                    "pb": to_float(item.get("pb")),
                    "float_market_cap": nmc,
                    "total_market_cap": mktcap,
                    "source": "sina",
                })
            if len(data) < 100:
                break
        if rows:
            self._save_snapshot_file(rows)
        return rows

    def _fetch_market_eastmoney(self) -> list[dict[str, Any]]:
        """东财全市场列表分页拉取（fs 覆盖沪深主板/创业板/科创板/北交所，后续由 universe 过滤）。"""
        base = self.config["data_sources"]["eastmoney"].get("stock_list_url")
        if not base:
            return []
        referer = self.config["data_sources"]["eastmoney"].get("referer")
        rows: list[dict[str, Any]] = []
        total = None
        for page in range(1, 80):
            url = base.format(page=page, count=100)
            payload = self.http.get(
                "eastmoney", url, referer=referer, encoding="utf-8",
                parse=lambda text: _parse_eastmoney_list(text),
            )
            diff, total = payload
            if not diff:
                break
            for item in diff:
                rows.append({
                    "code": str(item.get("f12") or "").zfill(6),
                    "name": str(item.get("f14") or "").strip(),
                    "price": to_float(item.get("f2")),
                    "change_pct": to_float(item.get("f3")),
                    # V2.2：最高/最低/昨收（炸板率与涨跌停判定需要）
                    "high": to_float(item.get("f15")),
                    "low": to_float(item.get("f16")),
                    "open": to_float(item.get("f17")),
                    "prev_close": to_float(item.get("f18")),
                    "volume": None,
                    "amount": to_float(item.get("f6")),
                    "turnover_rate": to_float(item.get("f8")),
                    "volume_ratio": to_float(item.get("f10")),
                    "float_market_cap": to_float(item.get("f21")),
                    "total_market_cap": to_float(item.get("f20")),
                    "industry": str(item.get("f100") or ""),
                    "source": "eastmoney",
                })
            if total is not None and page * 100 >= int(total):
                break
        if rows:
            self._save_snapshot_file(rows)
        return rows

    # ---------- 健康状态 ----------
    def health(self) -> dict[str, Any]:
        return {
            "circuit_breaker": self.http.breaker.snapshot(),
            "request_count": self.http.request_count,
            "cache_hits": self.cache.hits,
            "cache_misses": self.cache.misses,
            "last_errors": dict(self.last_errors),
        }




