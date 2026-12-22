"""腾讯财经数据源：批量实时行情 + 前复权日K（第二步实现）。

接口：
    实时行情：https://qt.gtimg.cn/q=sh600519,sz000001
        响应为 GBK 编码文本：v_sh600519="1~贵州茅台~600519~1512.00~...";
        按 ';' 拆多条，每条取引号内文本按 '~' 切分（实测 88 段，字段下标见下）。
    日K：https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh600519,day,,,120,qfq
        JSON：data[symbol].qfqday（不复权时为 day）每行 [日期, 开, 收, 高, 低, 成交量(手)]。
"""

from __future__ import annotations

import re
from typing import Any

from .base import DataSource, ParseError, SourceError, normalize_symbol, pct, round_or_none, to_float, to_int

_LINE_RE = re.compile(r'v_([a-z]{2}\d{6})="([^"]*)"')

# 腾讯 fqkline 单次最多返回 800 根日K；请求更大 count 会被截断为最近 800 根。
KLINE_PAGE_LIMIT = 800
# 分页上限（800 × 8 ≈ 25 年），防止异常数据导致无限翻页。
KLINE_MAX_PAGES = 8


def _f(parts: list[str], idx: int) -> str:
    return parts[idx] if idx < len(parts) else ""


def parse_tencent_quotes(text: str) -> list[dict[str, Any]]:
    """解析腾讯批量实时行情文本为标准字典列表。"""
    if not text or "=" not in text:
        raise ParseError("腾讯实时行情响应为空或格式异常", source="tencent")
    rows: list[dict[str, Any]] = []
    for match in _LINE_RE.finditer(text):
        sym, body = match.group(1), match.group(2)
        if not body or body.startswith("none_match"):
            continue
        parts = body.split("~")
        if len(parts) < 50:
            raise ParseError(f"腾讯行情字段不足: {sym} 仅 {len(parts)} 段", source="tencent")
        price = to_float(_f(parts, 3))
        prev_close = to_float(_f(parts, 4))
        change_pct = to_float(_f(parts, 32))
        if change_pct is None:
            change_pct = pct(price, prev_close)
        ts = _f(parts, 30)
        fetched_at = ""
        if len(ts) >= 14 and ts[:14].isdigit():
            fetched_at = f"{ts[0:4]}-{ts[4:6]}-{ts[6:8]} {ts[8:10]}:{ts[10:12]}:{ts[12:14]}"
        amount_wan = to_float(_f(parts, 37))
        float_cap_yi = to_float(_f(parts, 44))
        total_cap_yi = to_float(_f(parts, 45))
        amount_yuan = round_or_none(amount_wan * 10000 if amount_wan is not None else None, 2)
        volume_raw = to_float(_f(parts, 6))
        # 单位自适应：主板/创业板 f[6] 为“手”，科创板（688/689）实测为“股”。
        # 用 现价 × 成交量 × 100 与成交额比对识别：若按“手”计算远大于成交额、而按“股”吻合，则除以 100 统一为“手”。
        volume_lots = to_int(volume_raw)
        if price and volume_raw and amount_yuan:
            as_lots_value = price * volume_raw * 100.0
            as_shares_value = price * volume_raw
            if as_lots_value > amount_yuan * 3 and as_shares_value <= amount_yuan * 1.5:
                volume_lots = int(volume_raw / 100)
        row = {
            "code": sym[2:],
            "symbol": sym,
            "name": _f(parts, 1).strip(),
            "price": price,
            "prev_close": prev_close,
            "open": to_float(_f(parts, 5)),
            "high": to_float(_f(parts, 33)),
            "low": to_float(_f(parts, 34)),
            "change": to_float(_f(parts, 31)),
            "change_pct": round_or_none(change_pct),
            "volume": volume_lots,                          # 统一为“手”
            "amount": amount_yuan,                          # 元
            "turnover_rate": to_float(_f(parts, 38)),       # %
            "volume_ratio": to_float(_f(parts, 49)),
            "amplitude": to_float(_f(parts, 43)),
            "pe_ttm": to_float(_f(parts, 39)),
            "pb": to_float(_f(parts, 46)),
            "float_market_cap": round_or_none(float_cap_yi * 1e8 if float_cap_yi is not None else None, 2),
            "total_market_cap": round_or_none(total_cap_yi * 1e8 if total_cap_yi is not None else None, 2),
            "limit_up": to_float(_f(parts, 47)),
            "limit_down": to_float(_f(parts, 48)),
            "quote_time": fetched_at,
            "source": "tencent",
            "quality": "ok",
        }
        rows.append(row)
    if not rows:
        raise ParseError("腾讯实时行情未解析出任何有效证券", source="tencent")
    return rows


class TencentSource(DataSource):
    """腾讯财经：实时行情（主）+ 前复权日K（主）。"""

    name = "tencent"

    def fetch_quotes(self, codes: list[str]) -> list[dict[str, Any]]:
        if not codes:
            return []
        symbols = ",".join(normalize_symbol(c) for c in codes)
        url = self.source_cfg["quote_url"].format(symbols=symbols)
        return self.http.get(
            self.name,
            url,
            referer=self.source_cfg.get("referer"),
            encoding=self.source_cfg.get("encoding", "gbk"),
            parse=parse_tencent_quotes,
        )

    def fetch_daily_bars(self, code: str, count: int = 120, adjust: str = "qfq", *,
                         start: str = "", end: str = "") -> list[dict[str, Any]]:
        """获取日K；count 超过单次上限（800 根）时按 end 游标向前分页拼接。

        腾讯 fqkline 单次最多返回 800 根，count 传更大值会被截断为最近 800 根，
        因此多年历史必须分页：每次取一页，再把 end 设为该页最早日期继续向前翻，
        按日期去重（相邻页有 1 根重叠）后按时间升序返回。
        """
        sym = normalize_symbol(code)
        adj = adjust if adjust in ("qfq", "hfq") else ""
        want = max(1, int(count))
        page = min(want, KLINE_PAGE_LIMIT)
        merged: dict[str, dict[str, Any]] = {}
        cursor_end = str(end or "")
        for _ in range(KLINE_MAX_PAGES):
            rows = self._fetch_page(sym, adj, start=str(start or ""), end=cursor_end, count=page)
            if not rows:
                break
            before = len(merged)
            for row in rows:
                merged[str(row["date"])] = row
            if len(merged) == before:
                break  # 页面不再推进，避免死循环
            oldest = min(merged)
            if start and oldest <= str(start):
                break
            if len(rows) < page:
                break  # 已到该股最早一根
            cursor_end = oldest
            if len(merged) >= want:
                break
        rows_sorted = [merged[d] for d in sorted(merged)]
        return rows_sorted[-want:] if len(rows_sorted) > want else rows_sorted

    def _fetch_page(self, sym: str, adj: str, *, start: str, end: str, count: int) -> list[dict[str, Any]]:
        url = self.source_cfg["kline_url"].format(symbol=sym, period="day", start=start, end=end, count=int(count), adjust=adj)
        return self.http.get(
            self.name,
            url,
            referer=self.source_cfg.get("referer"),
            encoding=self.source_cfg.get("encoding", "gbk"),
            parse=lambda text: parse_tencent_kline(text, sym, adj),
        )


def parse_tencent_kline(text: str, symbol: str, adjust: str = "qfq") -> list[dict[str, Any]]:
    """解析腾讯 fqkline JSON：data[symbol].qfqday 或 day。"""
    import json

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"腾讯日K JSON 解码失败: {exc}", source="tencent") from exc
    if not isinstance(payload, dict) or payload.get("code") not in (0, "0", None):
        raise ParseError(f"腾讯日K返回异常 code={payload.get('code') if isinstance(payload, dict) else '?'}", source="tencent")
    node = (payload.get("data") or {}).get(symbol)
    if not isinstance(node, dict):
        raise ParseError(f"腾讯日K缺少 data.{symbol}", source="tencent")
    raw_rows = None
    for key in (f"{adjust}day", "qfqday", "hfqday", "day"):
        if isinstance(node.get(key), list) and node[key]:
            raw_rows = node[key]
            break
    if not raw_rows:
        raise ParseError(f"腾讯日K无K线数组: {symbol}", source="tencent")
    rows: list[dict[str, Any]] = []
    for item in raw_rows:
        if not isinstance(item, (list, tuple)) or len(item) < 6:
            raise ParseError(f"腾讯日K行字段不足: {symbol} -> {item!r}", source="tencent")
        volume_raw = to_float(item[5])
        # 腾讯 fqkline 对个股返回成交量单位“手”，对指数（如 sh000001）实测返回“股”；
        # 指数成交量远大于个股（>1e8 视为股），统一换算为“手”，避免均量/量比口径错位。
        if symbol[2:].startswith(("00", "39")) and volume_raw is not None and volume_raw > 1e8:
            volume_lots = int(volume_raw / 100)
        else:
            volume_lots = to_int(item[5])
        rows.append(
            {
                "code": symbol[2:],
                "symbol": symbol,
                "date": str(item[0]),
                "open": to_float(item[1]),
                "close": to_float(item[2]),
                "high": to_float(item[3]),
                "low": to_float(item[4]),
                "volume": volume_lots,           # 手
                "amount": _kline_amount(item),
                "source": "tencent",
                "adjust": adjust,
            }
        )
    rows.sort(key=lambda r: r["date"])
    return rows


def _kline_amount(item: list | tuple) -> float | None:
    """腾讯 fqkline 行的成交额（元）。

    行结构：[日期, 开, 收, 高, 低, 成交量(手), 分红信息(dict), 换手率, 成交额(万元), ...]
    第 7 项是分红字典而不是成交额，早期代码把 dict 直接转 float 得到 None，
    导致历史库 60 万行 amount 全为 NULL；成交额实际在第 9 项（万元）。
    """
    if len(item) < 9:
        return None
    amount_wan = to_float(item[8])
    if amount_wan is None or amount_wan <= 0:
        return None
    return round(amount_wan * 10000.0, 2)

