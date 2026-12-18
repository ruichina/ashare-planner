"""东方财富数据源：实时行情 + 历史K线 + 资金流向（第二步实现）。

接口（均已实测，fltt=2 时价格为十进制）：
    实时行情：push2.eastmoney.com/api/qt/stock/get?secid=1.600519&fltt=2&invt=2&fields=...
    日K：push2his.eastmoney.com/api/qt/stock/kline/get?secid=1.600519&klt=101&fqt=1&lmt=120&...
        data.klines 每行：日期,开,收,高,低,成交量(手),成交额,振幅,涨跌幅,涨跌额,换手率
    资金流：push2.eastmoney.com/api/qt/stock/fflow/kline/get?secid=1.600519&klt=101&lmt=5&...
        data.klines 每行：日期,主力净流入,小单净流入,中单净流入,大单净流入,超大单净流入（元）
    个股所属板块：push2.eastmoney.com/api/qt/slist/get?spt=3&...&secid=1.600519

字段映射（实时行情，f 字段 -> 标准字段）：
    f57 code, f58 name, f43 price, f44 high, f45 low, f46 open, f47 volume(手),
    f48 amount(元), f50 volume_ratio, f60 prev_close, f84 total_shares, f85 float_shares,
    f116 total_market_cap, f117 float_market_cap, f127 industry, f162 pe_ttm, f167 pb,
    f168 turnover_rate(%), f169 change, f170 change_pct(%), f171 amplitude(%)
    注意：f50 是量比而非换手率；换手率用 f168（已实测：茅台 f50=0.70、f168=0.19）。

容错：任何异常（超时/非 JSON/rc!=0/data 为 null/字段缺失）均转为 SourceError 或 ParseError，
      由 manager 决定切换备源；深度数据失败不影响量价主流程。
"""

from __future__ import annotations

import json
from typing import Any

from .base import (
    DataSource,
    ParseError,
    SourceError,
    normalize_symbol,
    round_or_none,
    to_eastmoney_secid,
    to_float,
    to_int,
)


def _parse_payload(text: str, source: str = "eastmoney") -> dict[str, Any]:
    """解析东财统一 JSON 外壳，校验 rc / data。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"东财 JSON 解码失败: {exc}", source=source) from exc
    if not isinstance(payload, dict):
        raise ParseError("东财响应不是 JSON 对象", source=source)
    if payload.get("rc") not in (0, "0"):
        raise ParseError(f"东财返回 rc={payload.get('rc')}", source=source)
    return payload


def parse_eastmoney_quote(text: str, symbol: str) -> dict[str, Any]:
    """解析东财单只实时行情为标准字典。"""
    payload = _parse_payload(text)
    data = payload.get("data")
    if not isinstance(data, dict) or not data:
        raise ParseError(f"东财实时行情 data 为空: {symbol}", source="eastmoney")
    g = lambda key: data.get(key)  # noqa: E731
    price = to_float(g("f43"))
    if price is None or price <= 0:
        raise ParseError(f"东财实时行情无有效价格: {symbol}", source="eastmoney")
    float_shares = to_float(g("f85"))
    volume_lots = to_float(g("f47"))
    turnover = to_float(g("f168"))
    if turnover is None and float_shares and volume_lots is not None:
        turnover = volume_lots * 100 / float_shares * 100  # 手 -> 股 / 流通股本
    return {
        "code": str(g("f57") or symbol[2:]),
        "symbol": symbol,
        "name": str(g("f58") or "").strip(),
        "price": price,
        "prev_close": to_float(g("f60")),
        "open": to_float(g("f46")),
        "high": to_float(g("f44")),
        "low": to_float(g("f45")),
        "change": to_float(g("f169")),
        "change_pct": to_float(g("f170")),
        "volume": to_int(volume_lots),
        "amount": round_or_none(to_float(g("f48")), 2),
        "turnover_rate": round_or_none(turnover),
        "volume_ratio": to_float(g("f50")),
        "amplitude": to_float(g("f171")),
        "pe_ttm": to_float(g("f162")),
        "pb": to_float(g("f167")),
        "float_shares": float_shares,
        "total_shares": to_float(g("f84")),
        "float_market_cap": round_or_none(to_float(g("f117")), 2),
        "total_market_cap": round_or_none(to_float(g("f116")), 2),
        "industry": str(g("f127") or ""),
        "source": "eastmoney",
        "quality": "ok",
    }


def parse_eastmoney_ulist(text: str) -> list[dict[str, Any]]:
    """解析东财 ulist.np 批量行情：data.diff[] 每项含 f2 现价、f3 涨跌幅、f5 量(手)、f6 额、f8 换手、f10 量比、f12 代码、f14 名称、f20/21 市值、f23 市净率、f100 行业。"""
    payload = _parse_payload(text)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ParseError("东财批量行情 data 为空", source="eastmoney")
    diff = data.get("diff")
    if isinstance(diff, dict):
        diff = list(diff.values())
    if not isinstance(diff, list):
        raise ParseError("东财批量行情 diff 格式异常", source="eastmoney")
    rows: list[dict[str, Any]] = []
    for item in diff:
        if not isinstance(item, dict):
            continue
        code = str(item.get("f12") or "").zfill(6)
        price = to_float(item.get("f2"))
        if price is None or price <= 0:
            continue
        market = to_float(item.get("f13"))
        sym = ("sh" if market == 1 else "sz") + code if market in (0.0, 1.0) else ("sh" + code if code.startswith(("6", "9")) else "sz" + code)
        rows.append({
            "code": code, "symbol": sym, "name": str(item.get("f14") or "").strip(),
            "price": price, "prev_close": to_float(item.get("f18")), "open": to_float(item.get("f17")),
            "high": to_float(item.get("f15")), "low": to_float(item.get("f16")),
            "change": to_float(item.get("f4")), "change_pct": to_float(item.get("f3")),
            "volume": to_int(item.get("f5")), "amount": round_or_none(to_float(item.get("f6")), 2),
            "turnover_rate": round_or_none(to_float(item.get("f8"))), "volume_ratio": to_float(item.get("f10")),
            "amplitude": to_float(item.get("f7")), "pe_ttm": to_float(item.get("f9")), "pb": to_float(item.get("f23")),
            "float_market_cap": round_or_none(to_float(item.get("f21")), 2), "total_market_cap": round_or_none(to_float(item.get("f20")), 2),
            "industry": str(item.get("f100") or ""), "source": "eastmoney", "quality": "ok",
        })
    if not rows:
        raise ParseError("东财批量行情未解析出任何有效证券", source="eastmoney")
    return rows


def parse_eastmoney_kline(text: str, symbol: str) -> list[dict[str, Any]]:
    """解析东财日K：data.klines 为 CSV 行。"""
    payload = _parse_payload(text)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ParseError(f"东财日K data 为空: {symbol}", source="eastmoney")
    lines = data.get("klines")
    if not isinstance(lines, list) or not lines:
        raise ParseError(f"东财日K无 klines: {symbol}", source="eastmoney")
    rows: list[dict[str, Any]] = []
    for line in lines:
        parts = str(line).split(",")
        if len(parts) < 7:
            raise ParseError(f"东财日K行字段不足: {symbol} -> {line!r}", source="eastmoney")
        rows.append(
            {
                "code": symbol[2:],
                "symbol": symbol,
                "date": parts[0],
                "open": to_float(parts[1]),
                "close": to_float(parts[2]),
                "high": to_float(parts[3]),
                "low": to_float(parts[4]),
                "volume": to_int(parts[5]),          # 手
                "amount": to_float(parts[6]),        # 元
                "amplitude": to_float(parts[7]) if len(parts) > 7 else None,
                "change_pct": to_float(parts[8]) if len(parts) > 8 else None,
                "change": to_float(parts[9]) if len(parts) > 9 else None,
                "turnover_rate": to_float(parts[10]) if len(parts) > 10 else None,
                "source": "eastmoney",
                "adjust": "qfq",
            }
        )
    rows.sort(key=lambda r: r["date"])
    return rows


def parse_eastmoney_fund_flow(text: str, symbol: str) -> list[dict[str, Any]]:
    """解析东财资金流向：data.klines 为 CSV 行。

    列顺序：日期, 主力净流入, 小单净流入, 中单净流入, 大单净流入, 超大单净流入（元）。
    """
    payload = _parse_payload(text)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ParseError(f"东财资金流 data 为空: {symbol}", source="eastmoney")
    lines = data.get("klines")
    if not isinstance(lines, list) or not lines:
        raise ParseError(f"东财资金流无 klines: {symbol}", source="eastmoney")
    rows: list[dict[str, Any]] = []
    for line in lines:
        parts = str(line).split(",")
        if len(parts) < 6:
            raise ParseError(f"东财资金流行字段不足: {symbol} -> {line!r}", source="eastmoney")
        main = to_float(parts[1])
        rows.append(
            {
                "code": symbol[2:],
                "symbol": symbol,
                "date": parts[0],
                "main_net_inflow": main,
                "small_net_inflow": to_float(parts[2]),
                "medium_net_inflow": to_float(parts[3]),
                "large_net_inflow": to_float(parts[4]),
                "super_large_net_inflow": to_float(parts[5]),
                "source": "eastmoney",
            }
        )
    rows.sort(key=lambda r: r["date"])
    return rows


def parse_eastmoney_sectors(text: str, symbol: str) -> list[dict[str, Any]]:
    """解析个股所属板块：data.diff[] -> 板块代码/名称/涨幅/主力净流入。"""
    payload = _parse_payload(text)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ParseError(f"东财个股板块 data 为空: {symbol}", source="eastmoney")
    diff = data.get("diff")
    if isinstance(diff, dict):
        diff = list(diff.values())
    if not isinstance(diff, list):
        raise ParseError(f"东财个股板块 diff 格式异常: {symbol}", source="eastmoney")
    return [
        {
            "code": symbol[2:],
            "sector_code": str(item.get("f12", "")),
            "sector_name": str(item.get("f14", "")),
            "sector_change_pct": to_float(item.get("f3")),
            "sector_main_net_inflow": to_float(item.get("f62")),
            "source": "eastmoney",
        }
        for item in diff
        if isinstance(item, dict)
    ]


def parse_eastmoney_sector_list(text: str) -> list[dict[str, Any]]:
    """解析东财行业板块涨幅榜：data.diff[]。"""
    payload = _parse_payload(text)
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("diff"), list):
        raise ParseError("东财行业板块列表 data.diff 为空", source="eastmoney")
    rows: list[dict[str, Any]] = []
    for rank, item in enumerate(data["diff"], start=1):
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "rank": rank,
                "sector_code": str(item.get("f12", "")),
                "sector_name": str(item.get("f14", "")),
                "sector_change_pct": to_float(item.get("f3")),
                "sector_main_net_inflow": to_float(item.get("f62")),
                "up_count": to_int(item.get("f104")),
                "down_count": to_int(item.get("f105")),
                "leading_stock": str(item.get("f128") or ""),
                "leading_stock_pct": to_float(item.get("f136")),
                "source": "eastmoney",
            }
        )
    return rows


def parse_eastmoney_dragon_tiger(text: str) -> list[dict[str, Any]]:
    """解析东财数据中心龙虎榜明细（datacenter-web RPT_DAILYBILLBOARD_DETAILSNEW）。

    响应外壳：{"result": {"pages": n, "data": [...], "count": m}, "success": true, "code": 0, "message": "ok"}
    success=false 时不得当作空数据，抛 ParseError 并带上 message。
    """
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"东财龙虎榜 JSON 解码失败: {exc}", source="eastmoney") from exc
    if not isinstance(payload, dict):
        raise ParseError("东财龙虎榜响应不是 JSON 对象", source="eastmoney")
    if payload.get("success") is False:
        raise ParseError(f"东财龙虎榜返回失败: {payload.get('message')}", source="eastmoney")
    result = payload.get("result")
    if not isinstance(result, dict):
        return []
    data = result.get("data") or []
    if not isinstance(data, list):
        raise ParseError("东财龙虎榜 result.data 格式异常", source="eastmoney")
    rows: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        code = str(item.get("SECURITY_CODE") or "").zfill(6)
        rows.append({
            "code": code,
            "name": str(item.get("SECURITY_NAME_ABBR") or "").strip(),
            "trade_date": str(item.get("TRADE_DATE") or "")[:10],
            "close": to_float(item.get("CLOSE_PRICE")),
            "change_pct": to_float(item.get("CHANGE_RATE")),
            "turnover_rate": to_float(item.get("TURNOVERRATE")),
            "net_buy_amt": to_float(item.get("BILLBOARD_NET_AMT")),
            "buy_amt": to_float(item.get("BILLBOARD_BUY_AMT")),
            "sell_amt": to_float(item.get("BILLBOARD_SELL_AMT")),
            "explanation": str(item.get("EXPLANATION") or ""),
            "reason": str(item.get("EXPLAIN") or ""),
            "source": "eastmoney",
        })
    return rows


class EastmoneySource(DataSource):
    """东方财富：实时行情（第三备源）+ 日K + 资金流 + 板块深度数据。"""

    name = "eastmoney"
    supports_depth = True

    @staticmethod
    def _endpoint_key(url: str) -> str:
        """东财按接口端点分别熔断，避免单个接口故障拖累其他仍可用的接口。"""
        if "push2his" in url or "/kline/get" in url:
            return "eastmoney:kline"
        if "fflow" in url:
            return "eastmoney:fund_flow"
        if "slist" in url:
            return "eastmoney:slist"
        if "clist" in url:
            return "eastmoney:clist"
        if "datacenter" in url:
            return "eastmoney:datacenter"
        if "/stock/get" in url:
            return "eastmoney:quote"
        return "eastmoney"

    def _get_json(self, url: str, parse: Any, *, breaker_key: str | None = None) -> Any:
        return self.http.get(
            self.name,
            url,
            referer=self.source_cfg.get("referer"),
            encoding=self.source_cfg.get("encoding", "utf-8"),
            parse=parse,
            breaker_key=breaker_key or self._endpoint_key(url),
        )

    # ---------- 批量行情：ulist.np（push2 上实测稳定，单只 /stock/get 被限流时自动切换） ----------
    ULIST_FIELDS = "f2,f3,f4,f5,f6,f8,f9,f10,f12,f13,f14,f15,f16,f17,f18,f20,f21,f23,f100"

    def _fetch_quotes_ulist(self, codes: list[str]) -> list[dict[str, Any]]:
        """东方财富 ulist.np 批量行情：secids=1.600519,0.000001，fltt=2 十进制。"""
        base = self.source_cfg.get("ulist_url") or (
            "https://push2.eastmoney.com/api/qt/ulist.np/get?secids={secids}&fltt=2&invt=2&fields=" + self.ULIST_FIELDS
        )
        rows: list[dict[str, Any]] = []
        for start in range(0, len(codes), 50):
            chunk = codes[start:start + 50]
            secids = ",".join(to_eastmoney_secid(c) for c in chunk)
            url = base.format(secids=secids)
            batch = self._get_json(url, parse_eastmoney_ulist, breaker_key="eastmoney:ulist")
            rows.extend(batch)
        return rows

    def fetch_quote(self, code: str) -> dict[str, Any]:
        sym = normalize_symbol(code)
        secid = to_eastmoney_secid(code)
        fields = ",".join(self.source_cfg["fields"].values())
        url = self.source_cfg["quote_url"].format(secid=secid, fields=fields)
        try:
            return self._get_json(url, lambda text: parse_eastmoney_quote(text, sym))
        except SourceError as exc:
            # 单只 /stock/get 端点被限流/熔断时，退到同源 ulist.np 批量端点取这一只
            if "处于熔断冷却期" in str(exc) or exc.kind in ("network", "http", "circuit_open"):
                rows = self._fetch_quotes_ulist([sym])
                for row in rows:
                    if row["code"] == sym[2:]:
                        return row
            raise

    def fetch_quotes(self, codes: list[str]) -> list[dict[str, Any]]:
        """东财实时行情：优先 ulist.np 批量（50 只/次，实测稳定）；若 ulist 失败则回退逐只 /stock/get。"""
        if not codes:
            return []
        syms = [normalize_symbol(c) for c in codes]
        errors: list[str] = []
        try:
            rows = self._fetch_quotes_ulist(syms)
            if rows:
                return rows
            errors.append("ulist.np 返回空")
        except SourceError as exc:
            errors.append(f"ulist.np: {exc}")
        rows = []
        for code in syms:
            try:
                rows.append(self.fetch_quote(code))
            except SourceError as exc:
                errors.append(f"{code}: {exc}")
        if not rows:
            raise SourceError("东财实时行情全部失败: " + "; ".join(errors[:3]), source="eastmoney")
        return rows

    def fetch_daily_bars(self, code: str, count: int = 120, adjust: str = "qfq") -> list[dict[str, Any]]:
        sym = normalize_symbol(code)
        secid = to_eastmoney_secid(code)
        fqt = {"qfq": 1, "hfq": 2, "none": 0}.get(adjust, 1)
        url = self.source_cfg["kline_url"].format(secid=secid, klt=101, fqt=fqt, count=int(count))
        return self._get_json(url, lambda text: parse_eastmoney_kline(text, sym))

    def fetch_fund_flow(self, code: str, count: int = 5) -> list[dict[str, Any]]:
        sym = normalize_symbol(code)
        secid = to_eastmoney_secid(code)
        url = self.source_cfg["fund_flow_url"].format(secid=secid, count=int(count))
        return self._get_json(url, lambda text: parse_eastmoney_fund_flow(text, sym))

    def fetch_stock_sectors(self, code: str) -> list[dict[str, Any]]:
        sym = normalize_symbol(code)
        secid = to_eastmoney_secid(code)
        url = self.source_cfg["stock_sectors_url"].format(secid=secid)
        return self._get_json(url, lambda text: parse_eastmoney_sectors(text, sym))

    def fetch_dragon_tiger(self, trade_date: str | None = None, count: int = 50) -> list[dict[str, Any]]:
        """龙虎榜明细（datacenter-web）。trade_date 默认今天；当日无数据返回空列表。"""
        from datetime import datetime

        date = trade_date or datetime.now().strftime("%Y-%m-%d")
        base = self.source_cfg.get("dragon_tiger_url")
        if not base:
            raise SourceError("eastmoney.dragon_tiger_url 未配置", source="eastmoney")
        url = base.format(trade_date=date, count=int(count))
        return self._get_json(url, parse_eastmoney_dragon_tiger, breaker_key="eastmoney:datacenter")

    def fetch_sector_list(self, count: int = 50) -> list[dict[str, Any]]:
        url = self.source_cfg["sector_list_url"].format(count=int(count))
        return self._get_json(url, parse_eastmoney_sector_list)


