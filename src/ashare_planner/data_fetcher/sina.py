"""新浪财经数据源：批量实时行情 + 日K（第二步实现）。

接口：
    实时行情：https://hq.sinajs.cn/list=sh600519,sz000001
        必须携带 Referer（默认 https://sina.com.cn），否则 HTTP 403；
        响应 GB18030 编码：var hq_str_sh600519="贵州茅台,1508.000,1514.020,...";
    日K：https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData
            ?symbol=sh600519&scale=240&ma=no&datalen=120
        JSON 数组 [{day, open, high, low, close, volume}]，volume 单位为“股”。

字段下标（实时行情 34 段逗号分隔，已实测核对）：
    [0]名称 [1]今开 [2]昨收 [3]现价 [4]最高 [5]最低 [6]买一 [7]卖一
    [8]成交量(股) [9]成交额(元) [10..29]五档盘口 [30]日期 [31]时间 [32]状态
    新浪实时不含换手率/量比/市值，这些字段置 None，quality="partial"。
"""

from __future__ import annotations

import json
import re
from typing import Any

from .base import DataSource, ParseError, SourceError, normalize_symbol, pct, round_or_none, to_float, to_int

_LINE_RE = re.compile(r'var hq_str_([a-z]{2}\d{6})="([^"]*)"')


def _g(parts: list[str], idx: int) -> str:
    return parts[idx] if idx < len(parts) else ""


def parse_sina_quotes(text: str) -> list[dict[str, Any]]:
    """解析新浪批量实时行情文本为标准字典列表。"""
    if not text or "hq_str_" not in text:
        raise ParseError("新浪实时行情响应为空或格式异常", source="sina")
    rows: list[dict[str, Any]] = []
    suspended = 0
    for match in _LINE_RE.finditer(text):
        sym, body = match.group(1), match.group(2)
        if not body.strip():
            suspended += 1
            continue  # 空串：代码不存在或已退市/停牌
        parts = body.split(",")
        if len(parts) < 32:
            raise ParseError(f"新浪行情字段不足: {sym} 仅 {len(parts)} 段", source="sina")
        name = parts[0].strip()
        price = to_float(parts[3])
        prev_close = to_float(parts[2])
        if price is None or price <= 0:
            suspended += 1
            continue  # 停牌或无有效成交价
        volume_shares = to_float(parts[8])
        volume_lots = int(volume_shares / 100) if volume_shares is not None else None
        change = round(price - prev_close, 4) if prev_close is not None else None
        rows.append(
            {
                "code": sym[2:],
                "symbol": sym,
                "name": name,
                "price": price,
                "prev_close": prev_close,
                "open": to_float(parts[1]),
                "high": to_float(parts[4]),
                "low": to_float(parts[5]),
                "bid1": to_float(parts[6]),
                "ask1": to_float(parts[7]),
                "change": change,
                "change_pct": round_or_none(pct(price, prev_close)),
                "volume": volume_lots,                       # 统一为“手”
                "amount": round_or_none(to_float(parts[9]), 2),  # 元
                "turnover_rate": None,                        # 新浪实时不提供
                "volume_ratio": None,
                "amplitude": round_or_none(
                    (to_float(parts[4]) - to_float(parts[5])) / prev_close * 100
                    if prev_close and to_float(parts[4]) is not None and to_float(parts[5]) is not None
                    else None
                ),
                "quote_time": f"{_g(parts, 30)} {_g(parts, 31)}".strip(),
                "source": "sina",
                "quality": "partial",
            }
        )
    if not rows:
        if suspended:
            raise SourceError(f"新浪实时行情全部停牌或无有效成交价（{suspended} 只）", source="sina", retryable=False, kind="suspended")
        raise ParseError("新浪实时行情未解析出任何有效证券", source="sina")
    return rows


class SinaSource(DataSource):
    """新浪财经：实时行情（备）+ 日K（备）。"""

    name = "sina"

    def fetch_quotes(self, codes: list[str]) -> list[dict[str, Any]]:
        if not codes:
            return []
        symbols = ",".join(normalize_symbol(c) for c in codes)
        url = self.source_cfg["quote_url"].format(symbols=symbols)
        return self.http.get(
            self.name,
            url,
            referer=self.source_cfg.get("referer"),
            encoding=self.source_cfg.get("encoding", "gb18030"),
            parse=parse_sina_quotes,
        )

    def fetch_daily_bars(self, code: str, count: int = 120, adjust: str = "qfq") -> list[dict[str, Any]]:
        sym = normalize_symbol(code)
        # 新浪该接口 scale=240 为日线；返回的是不复权价格，调用方需标注 adjust="none"
        url = self.source_cfg["kline_url"].format(symbol=sym, scale=240, count=int(count))
        return self.http.get(
            self.name,
            url,
            referer=self.source_cfg.get("referer"),
            encoding=self.source_cfg.get("encoding", "gb18030"),
            parse=lambda text: parse_sina_kline(text, sym),
        )


def parse_sina_kline(text: str, symbol: str) -> list[dict[str, Any]]:
    """解析新浪 KLineData JSON 数组；volume 由“股”换算为“手”。"""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"新浪日K JSON 解码失败: {exc}", source="sina") from exc
    if not isinstance(payload, list) or not payload:
        raise ParseError(f"新浪日K返回为空或格式异常: {symbol}", source="sina")
    rows: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict) or "day" not in item:
            raise ParseError(f"新浪日K行格式异常: {symbol} -> {item!r}", source="sina")
        volume_shares = to_float(item.get("volume"))
        rows.append(
            {
                "code": symbol[2:],
                "symbol": symbol,
                "date": str(item["day"])[:10],
                "open": to_float(item.get("open")),
                "close": to_float(item.get("close")),
                "high": to_float(item.get("high")),
                "low": to_float(item.get("low")),
                "volume": int(volume_shares / 100) if volume_shares is not None else None,  # 股 -> 手
                "amount": None,
                "source": "sina",
                "adjust": "none",  # 该接口返回不复权价
            }
        )
    rows.sort(key=lambda r: r["date"])
    return rows


# ======================= 深度数据：资金流向 / 行业板块（新浪，不依赖东财） =======================
def parse_sina_fund_flow(text: str, symbol: str) -> list[dict[str, Any]]:
    """解析新浪资金流向历史（MoneyFlow.ssl_qsfx_lscjfb）。

    每条字段：opendate 日期, trade 收盘价, changeratio 涨跌幅(小数), turnover 换手率(%), netamount 净流入(元),
    ratioamount 净流入率(小数), r0/r1/r2/r3 超大/大/中/小单成交额(元), r0_net/r1_net/r2_net/r3_net 各级净流入(元)。
    标准字段映射：主力净流入 = r0_net（超大单），large_net_inflow = r1_net（大单），medium = r2_net，small = r3_net，
    main_net_inflow_ratio = ratioamount*100（%），total_net_inflow = netamount。
    """
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"新浪资金流 JSON 解码失败: {exc}", source="sina") from exc
    if payload is None:
        return []
    if not isinstance(payload, list):
        raise ParseError("新浪资金流响应不是 JSON 数组", source="sina")
    rows: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict) or "opendate" not in item:
            raise ParseError(f"新浪资金流行格式异常: {symbol} -> {item!r}", source="sina")
        rows.append({
            "code": symbol[2:], "symbol": symbol, "date": str(item["opendate"])[:10],
            "main_net_inflow": to_float(item.get("r0_net")),        # 超大单净流入（新浪口径“主力”）
            "super_large_net_inflow": to_float(item.get("r0_net")),
            "large_net_inflow": to_float(item.get("r1_net")),
            "medium_net_inflow": to_float(item.get("r2_net")),
            "small_net_inflow": to_float(item.get("r3_net")),
            "total_net_inflow": to_float(item.get("netamount")),
            "main_net_inflow_ratio": round_or_none((to_float(item.get("ratioamount")) or 0.0) * 100.0, 4),
            "source": "sina",
        })
    rows.sort(key=lambda r: r["date"])
    return rows


def parse_sina_industry_list(text: str) -> list[dict[str, Any]]:
    """解析新浪行业板块行情（newSinaHy.php）。

    格式：var S_Finance_bankuai_sinaindustry = {"new_blhy":"new_blhy,玻璃行业,19,12.82,-0.018,-0.143,263095783,4135562564,sh600629,2.582,13.51,0.34,华建集团", ...}
    字段：code, name, count(成分股数), avg_price, avg_change(小数), change_pct(%), volume(股), amount(元),
          leader_symbol, leader_change_pct(%), leader_price, leader_change, leader_name
    """
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ParseError("新浪行业板块响应格式异常", source="sina")
    try:
        payload = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ParseError(f"新浪行业板块 JSON 解码失败: {exc}", source="sina") from exc
    rows: list[dict[str, Any]] = []
    for code, raw in payload.items():
        parts = str(raw).split(",")
        if len(parts) < 13:
            continue
        rows.append({
            "sector_code": code, "sector_name": parts[1], "stock_count": to_int(parts[2]),
            "avg_price": to_float(parts[3]), "change_pct": to_float(parts[5]), "change_ratio": to_float(parts[4]),
            "volume": to_float(parts[6]), "amount": to_float(parts[7]),
            "leading_symbol": parts[8], "leading_stock_pct": to_float(parts[9]), "leading_price": to_float(parts[10]),
            "leading_stock": parts[12], "source": "sina",
        })
    if not rows:
        raise ParseError("新浪行业板块未解析出任何数据", source="sina")
    rows.sort(key=lambda r: (r["change_pct"] if r["change_pct"] is not None else -999.0), reverse=True)
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank
    return rows


def parse_sina_industry_constituents(text: str) -> list[dict[str, Any]]:
    """解析新浪行业板块成分股分页（Market_Center.getHQNodeData，node=new_xxx）。"""
    if not text or not text.strip():
        raise ParseError("新浪板块成分股响应为空", source="sina")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"新浪板块成分股 JSON 解码失败: {exc}", source="sina") from exc
    if payload is None:
        return []
    if not isinstance(payload, list):
        raise ParseError("新浪板块成分股响应不是 JSON 数组", source="sina")
    return [item for item in payload if isinstance(item, dict)]


def parse_sina_f10_industry(text: str) -> str | None:
    """从新浪 F10 公司资料页（vCI_CorpOtherInfo menu_num/2）解析“所属行业板块”（申万行业分类）。"""
    import re

    compact = re.sub(r"\s+", " ", text)
    marker = "所属行业板块"
    i = compact.find(marker)
    if i < 0:
        return None
    seg = compact[i:i + 1500]
    # 形如：所属行业板块 同行业个股 ... <td ...>白酒</td>
    m = re.search(r"<td[^>]*>\s*([^<]{1,24}?)\s*</td>\s*<td[^>]*>\s*<a[^>]*>\s*点击查看", seg)
    if m:
        name = m.group(1).strip()
        if name and name not in ("所属行业板块", "同行业个股"):
            return name
    return None


def fetch_sina_fund_flow(symbol: str, count: int = 5) -> list[dict[str, Any]]:
    """直接调用新浪资金流向历史接口（使用模块级请求工具，便于单元测试 monkeypatch）。"""
    import requests

    url = f"https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_qsfx_lscjfb?page=1&num={int(count)}&sort=opendate&asc=0&daima={symbol}"
    resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36", "Referer": "https://finance.sina.com.cn/"}, timeout=10)
    resp.raise_for_status()
    resp.encoding = "gb18030"
    return parse_sina_fund_flow(resp.text, symbol)


def fetch_sina_industry_list() -> list[dict[str, Any]]:
    import requests

    resp = requests.get("https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php", headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}, timeout=10)
    resp.raise_for_status()
    resp.encoding = "gb18030"
    return parse_sina_industry_list(resp.text)


def fetch_sina_industry_constituents(node: str, page: int = 1, num: int = 100) -> list[dict[str, Any]]:
    import requests

    url = f"https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData?page={int(page)}&num={int(num)}&sort=symbol&asc=1&node={node}"
    resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}, timeout=12)
    resp.raise_for_status()
    resp.encoding = "gb18030"
    return parse_sina_industry_constituents(resp.text)


def fetch_sina_f10_industry(code: str) -> str | None:
    import requests

    sym = normalize_symbol(code)
    url = f"https://vip.stock.finance.sina.com.cn/corp/go.php/vCI_CorpOtherInfo/stockid/{sym[2:]}/menu_num/2.phtml"
    resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}, timeout=10)
    resp.raise_for_status()
    resp.encoding = "gb18030"
    return parse_sina_f10_industry(resp.text)

