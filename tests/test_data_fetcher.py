"""data_fetcher 单元测试：解析器、编码、主备切换、重试退避、熔断、缓存、降级。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ashare_planner.config import load_config  # noqa: E402
from ashare_planner.data_fetcher import (  # noqa: E402
    CircuitBreaker,
    LocalCache,
    MarketDataFetcher,
    ParseError,
    ResilientHttpClient,
    SourceError,
    normalize_code,
    normalize_symbol,
)
from ashare_planner.data_fetcher.base import DataSource, to_eastmoney_secid  # noqa: E402
from ashare_planner.data_fetcher.eastmoney import (  # noqa: E402
    parse_eastmoney_dragon_tiger,
    parse_eastmoney_fund_flow,
    parse_eastmoney_kline,
    parse_eastmoney_quote,
    parse_eastmoney_ulist,
)
from ashare_planner.data_fetcher.sina import parse_sina_kline, parse_sina_quotes  # noqa: E402
from ashare_planner.data_fetcher.tencent import parse_tencent_kline, parse_tencent_quotes  # noqa: E402


@pytest.fixture()
def cfg() -> dict:
    return load_config(ROOT / "config.yaml")


class FakeResponse:
    def __init__(self, content: bytes, status: int = 200):
        self.content = content
        self.status_code = status


class FakeSession:
    """按顺序返回预置响应或抛异常，并记录每次请求的 headers。"""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append({"url": url, "headers": dict(headers or {}), "timeout": timeout})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


# ---------------- 代码规范化 ----------------
def test_symbol_normalization():
    assert normalize_symbol("600519") == "sh600519"
    assert normalize_symbol("sh600519") == "sh600519"
    assert normalize_symbol("000001") == "sz000001"
    assert normalize_symbol("300750") == "sz300750"
    assert normalize_symbol("688981") == "sh688981"
    assert normalize_symbol("920001") == "bj920001"
    assert normalize_symbol("830799") == "bj830799"
    assert normalize_code("000001") == "000001"
    assert to_eastmoney_secid("600519") == "1.600519"
    assert to_eastmoney_secid("000001") == "0.000001"
    with pytest.raises(ValueError):
        normalize_symbol("12345")


# ---------------- 解析器 ----------------
TENCENT_TEXT = (
    'v_sh600519="1~贵州茅台~600519~1512.00~1514.02~1508.00~23910~12543~11366~1512.00~15~' + "0~" * 19
    + '20261217161455~-2.02~-0.13~1524.10~1506.06~1512.00/23910/3616596255~23910~361660~0.19~23.01~~1524.10~1506.06~1.19~18901.23~18901.23~6.97~1665.42~1362.62~0.70~8~1512.61~21.99~22.96~~~-0.10~361659.6255~272.1600~18";\n'
    'v_pv_none_match="1";'
)


def test_parse_tencent_quotes():
    rows = parse_tencent_quotes(TENCENT_TEXT)
    assert len(rows) == 1
    r = rows[0]
    assert r["code"] == "600519" and r["name"] == "贵州茅台"
    assert r["price"] == 1512.0 and r["prev_close"] == 1514.02 and r["open"] == 1508.0
    assert r["high"] == 1524.1 and r["low"] == 1506.06
    assert r["change"] == -2.02 and r["change_pct"] == -0.13
    assert r["volume"] == 23910 and r["amount"] == 3616600000.0
    assert r["turnover_rate"] == 0.19 and r["volume_ratio"] == 0.7
    assert r["float_market_cap"] == pytest.approx(18901.23e8)
    assert r["source"] == "tencent" and r["quality"] == "ok"
    assert r["quote_time"] == "2026-12-17 16:14:55"


def test_parse_tencent_rejects_broken():
    with pytest.raises(ParseError):
        parse_tencent_quotes("")
    with pytest.raises(ParseError):
        parse_tencent_quotes('v_sh600519="1~短~字段";')


SINA_TEXT = 'var hq_str_sh600519="贵州茅台,1508.000,1514.020,1512.000,1524.100,1506.060,1512.000,1512.030,2390963,3616596255.000,' + "0," * 19 + '2026-12-17,15:34:58,00";'


def test_parse_sina_quotes_units_and_fields():
    rows = parse_sina_quotes(SINA_TEXT)
    assert len(rows) == 1
    r = rows[0]
    assert r["code"] == "600519" and r["name"] == "贵州茅台"
    assert r["open"] == 1508.0 and r["prev_close"] == 1514.02 and r["price"] == 1512.0
    assert r["volume"] == 23909          # 股 -> 手（向下取整）
    assert r["amount"] == 3616596255.0
    assert r["turnover_rate"] is None and r["quality"] == "partial"
    assert r["change_pct"] == pytest.approx(-0.13, abs=0.006)


def test_parse_sina_skips_suspended_and_empty():
    # 混合批次：一只停牌(价格为0) + 一只正常 -> 只保留正常股票
    suspended_line = 'var hq_str_sz000002="停牌股,0,0,0,0,0,0,0,0,0,' + "0," * 19 + '2026-12-17,15:00:00,00";\n'
    rows = parse_sina_quotes(suspended_line + SINA_TEXT)
    assert len(rows) == 1 and rows[0]["code"] == "600519"
    # 全部停牌：不当作解析错误重试，而是不可重试的 SourceError(kind="suspended")
    with pytest.raises(SourceError) as exc:
        parse_sina_quotes(suspended_line)
    assert exc.value.kind == "suspended" and exc.value.retryable is False
    # 空响应/格式错误：ParseError
    with pytest.raises(ParseError):
        parse_sina_quotes("")


def test_parse_sina_kline_volume_conversion():
    text = '[{"day":"2026-12-16","open":"1521.110","high":"1528.850","low":"1503.880","close":"1514.020","volume":"2820869"},{"day":"2026-12-17","open":"1508.000","high":"1524.100","low":"1506.060","close":"1512.000","volume":"2390963"}]'
    rows = parse_sina_kline(text, "sh600519")
    assert [r["date"] for r in rows] == ["2026-12-16", "2026-12-17"]
    assert rows[-1]["close"] == 1512.0 and rows[-1]["volume"] == 23909
    assert rows[-1]["adjust"] == "none" and rows[-1]["source"] == "sina"


def test_parse_tencent_kline():
    text = '{"code":0,"data":{"sh600519":{"qfqday":[["2026-12-16","1521.11","1514.02","1528.85","1503.88","28209.000"],["2026-12-17","1508.00","1512.00","1524.10","1506.06","23910"]]}}}'
    rows = parse_tencent_kline(text, "sh600519")
    assert len(rows) == 2 and rows[-1]["close"] == 1512.0 and rows[-1]["volume"] == 23910
    assert rows[-1]["high"] == 1524.1 and rows[-1]["adjust"] == "qfq"
    with pytest.raises(ParseError):
        parse_tencent_kline('{"code":0,"data":{}}', "sh600519")


# ---------------- 东财解析 ----------------
EM_QUOTE = '{"rc":0,"data":{"f43":1512.0,"f44":1524.1,"f45":1506.06,"f46":1508.0,"f47":23910,"f48":3616596255.0,"f50":0.7,"f57":"600519","f58":"贵州茅台","f60":1514.02,"f84":1250081601.0,"f85":1250081601.0,"f116":1890123380712.0,"f117":1890123380712.0,"f127":"白酒Ⅱ","f162":21.99,"f167":7.9,"f168":0.19,"f169":-2.02,"f170":-0.13,"f171":1.19}}'


def test_parse_eastmoney_quote_mapping():
    r = parse_eastmoney_quote(EM_QUOTE, "sh600519")
    assert r["price"] == 1512.0 and r["volume_ratio"] == 0.7 and r["turnover_rate"] == 0.19
    assert r["volume"] == 23910 and r["amount"] == 3616596255.0
    assert r["industry"] == "白酒Ⅱ" and r["source"] == "eastmoney"
    with pytest.raises(ParseError):
        parse_eastmoney_quote('{"rc":0,"data":null}', "sh600519")
    with pytest.raises(ParseError):
        parse_eastmoney_quote('{"rc":102,"data":null}', "sh600519")


ULIST_SAMPLE = '{"rc":0,"data":{"total":2,"diff":[{"f2":1512.0,"f3":-0.13,"f4":-2.02,"f5":23910,"f6":3616596255.0,"f8":0.19,"f9":21.99,"f10":0.7,"f12":"600519","f13":1,"f14":"贵州茅台","f15":1524.1,"f16":1506.06,"f17":1508.0,"f18":1514.02,"f20":1890123380712,"f21":1890123380712,"f23":7.9,"f100":"白酒Ⅱ"},{"f2":11.78,"f3":-0.59,"f4":-0.07,"f5":1384600,"f6":1629890869.39,"f8":0.71,"f9":4.38,"f10":1.0,"f12":"000001","f13":0,"f14":"平安银行","f15":11.86,"f16":11.71,"f17":11.86,"f18":11.85,"f20":228601716372,"f21":228598969194,"f23":0.48,"f100":"银行Ⅱ"}]}}'


def test_parse_eastmoney_ulist_batch_quotes():
    rows = parse_eastmoney_ulist(ULIST_SAMPLE)
    assert [r["code"] for r in rows] == ["600519", "000001"]
    m = rows[0]
    assert m["symbol"] == "sh600519" and m["name"] == "贵州茅台" and m["price"] == 1512.0
    assert m["change_pct"] == -0.13 and m["volume"] == 23910 and m["amount"] == 3616596255.0
    assert m["turnover_rate"] == 0.19 and m["volume_ratio"] == 0.7 and m["pe_ttm"] == 21.99 and m["pb"] == 7.9
    assert m["float_market_cap"] == 1890123380712 and m["industry"] == "白酒Ⅱ" and m["source"] == "eastmoney"
    assert rows[1]["symbol"] == "sz000001" and rows[1]["price"] == 11.78
    with pytest.raises(ParseError):
        parse_eastmoney_ulist('{"rc":0,"data":null}')


def test_parse_eastmoney_dragon_tiger():
    ok = '{"success":true,"code":0,"message":"ok","result":{"pages":1,"count":1,"data":[{"SECURITY_CODE":"300638","SECURITY_NAME_ABBR":"广和通","TRADE_DATE":"2026-12-17 00:00:00","CLOSE_PRICE":21.25,"CHANGE_RATE":19.9887,"TURNOVERRATE":20.8435,"BILLBOARD_NET_AMT":397059613.16,"BILLBOARD_BUY_AMT":560880719.69,"BILLBOARD_SELL_AMT":163821106.53,"EXPLANATION":"日涨幅达到15%的前5只证券","EXPLAIN":"2家机构买入"}]}}'
    rows = parse_eastmoney_dragon_tiger(ok)
    assert len(rows) == 1 and rows[0]["code"] == "300638" and rows[0]["name"] == "广和通"
    assert rows[0]["net_buy_amt"] == 397059613.16 and rows[0]["trade_date"] == "2026-12-17"
    # success=false 不得当作空数据
    with pytest.raises(ParseError) as exc:
        parse_eastmoney_dragon_tiger('{"success":false,"message":"NET_BUY_AMT排序列不存在","code":9501,"result":null}')
    assert "NET_BUY_AMT" in str(exc.value)
    assert parse_eastmoney_dragon_tiger('{"success":true,"result":null}') == []


def test_parse_eastmoney_kline_and_flow():
    k = '{"rc":0,"data":{"klines":["2026-12-17,1508.00,1512.00,1524.10,1506.06,23910,3616596255.00,1.19,-0.13,-2.02,0.19"]}}'
    bars = parse_eastmoney_kline(k, "sh600519")
    assert bars[0]["close"] == 1512.0 and bars[0]["amount"] == 3616596255.0 and bars[0]["volume"] == 23910
    f = '{"rc":0,"data":{"klines":["2026-12-17,-168509424.0,-146999.0,168656416.0,-167061728.0,-1447696.0"]}}'
    flow = parse_eastmoney_fund_flow(f, "sh600519")
    assert flow[0]["main_net_inflow"] == -168509424.0 and flow[0]["large_net_inflow"] == -167061728.0
    with pytest.raises(ParseError):
        parse_eastmoney_fund_flow('{"rc":0,"data":{"klines":[]}}', "sh600519")


# ---------------- HTTP 客户端：抖动/重试/退避/熔断 ----------------
def test_retry_backoff_and_ua_rotation(cfg):
    sleeps: list[float] = []
    session = FakeSession([FakeResponse(b"err", 503), FakeResponse(b"err", 503), FakeResponse("贵州茅台".encode("gbk"))])
    client = ResilientHttpClient(cfg, session=session, sleep=sleeps.append, rng=__import__("random").Random(7))
    text = client.get("tencent", "https://qt.gtimg.cn/q=sh600519", referer="https://gu.qq.com/", encoding="gbk")
    assert text == "贵州茅台"
    assert len(session.calls) == 3
    assert all(c["headers"]["Referer"] == "https://gu.qq.com/" for c in session.calls)
    assert session.calls[0]["headers"]["User-Agent"] != session.calls[1]["headers"]["User-Agent"]
    # 每次调用都有请求前抖动，重试之间还有退避等待
    assert len(sleeps) == 3 + 2
    assert all(s > 0 for s in sleeps)


def test_parse_error_not_retried(cfg):
    session = FakeSession([FakeResponse(b"not a valid payload")])
    sleeps: list[float] = []
    client = ResilientHttpClient(cfg, session=session, sleep=sleeps.append)
    with pytest.raises(ParseError):
        client.get("tencent", "https://qt.gtimg.cn/q=sh600519", encoding="gbk", parse=lambda t: (_ for _ in ()).throw(ParseError("bad")))
    assert len(session.calls) == 1
    assert len(sleeps) == 1  # 仅请求前抖动，无重试


def test_circuit_breaker_opens_and_recovers():
    now = [1000.0]
    cb = CircuitBreaker({"enabled": True, "failure_threshold": 3, "recovery_timeout_seconds": 60, "half_open_max_calls": 1}, clock=lambda: now[0])
    for _ in range(3):
        cb.before_call("eastmoney")
        cb.record_failure("eastmoney")
    assert cb.snapshot()["eastmoney"]["state"] == "open"
    with pytest.raises(Exception) as exc:
        cb.before_call("eastmoney")
    assert exc.value.kind == "circuit_open"
    now[0] += 61
    cb.before_call("eastmoney")  # 半开探测
    with pytest.raises(Exception):
        cb.before_call("eastmoney")  # 探测名额已用完
    cb.record_failure("eastmoney")
    assert cb.snapshot()["eastmoney"]["state"] == "open"
    now[0] += 61
    cb.before_call("eastmoney")
    cb.record_success("eastmoney")
    assert cb.snapshot()["eastmoney"]["state"] == "closed"


# ---------------- 管理器：主备切换、缓存、降级 ----------------
class StubSource(DataSource):
    def __init__(self, config, name, *, quotes=None, bars=None, fail_quotes=False, fail_bars=False, flow=None):
        self.name = name
        self.source_cfg = {}
        self.quotes, self.bars, self.flow = quotes, bars, flow
        self.fail_quotes, self.fail_bars = fail_quotes, fail_bars
        self.quote_calls = 0

    def fetch_quotes(self, codes):
        self.quote_calls += 1
        if self.fail_quotes:
            raise SourceError(f"{self.name} down", source=self.name, retryable=True)
        quotes = self.quotes or {}
        return [quotes[c] for c in codes if c in quotes]

    def fetch_daily_bars(self, code, count=120, adjust="qfq"):
        if self.fail_bars:
            raise SourceError(f"{self.name} down", source=self.name, retryable=True)
        return list(self.bars or [])

    def fetch_fund_flow(self, code, count=5):
        if self.flow is None:
            raise SourceError(f"{self.name} flow down", source=self.name, retryable=True)
        return list(self.flow)


def _quote(code, source, price=10.0):
    return {"code": code, "name": "测试股", "price": price, "prev_close": price - 0.1, "change_pct": 1.0, "volume": 1000,
            "amount": price * 100000, "turnover_rate": 5.0, "volume_ratio": 2.0, "source": source, "quality": "ok"}


def _bars(n=80, start=10.0, source="tencent"):
    return [{"code": "600519", "symbol": "sh600519", "date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}", "open": start + i * 0.1,
             "high": start + i * 0.1 + 0.2, "low": start + i * 0.1 - 0.2, "close": start + i * 0.1, "volume": 1000 + i,
             "amount": None, "source": source, "adjust": "qfq"} for i in range(n)]


def _fetcher(cfg, tmp_path, sources, now=None):
    clock = (lambda: now[0]) if now is not None else None
    return MarketDataFetcher(cfg, cache=LocalCache(cfg["data_sources"]["cache"], tmp_path, clock=clock or (lambda: 1000.0)), sources=sources, clock=clock or (lambda: 1000.0))


def test_quote_fallback_tencent_to_sina_and_cache(cfg, tmp_path):
    now = [1000.0]
    tencent = StubSource(cfg, "tencent", fail_quotes=True)
    sina = StubSource(cfg, "sina", quotes={"600519": _quote("600519", "sina"), "000001": _quote("000001", "sina")})
    east = StubSource(cfg, "eastmoney")
    f = _fetcher(cfg, tmp_path, {"tencent": tencent, "sina": sina, "eastmoney": east}, now)
    df = f.fetch_quotes(["600519", "000001"])
    assert list(df["source"]) == ["sina", "sina"]
    assert list(df["code"]) == ["600519", "000001"]
    assert f.last_errors["tencent"] == "tencent down"
    assert tencent.quote_calls == 1
    # 3 秒内命中缓存，不再触发任何请求
    now[0] += 2
    f.fetch_quotes(["600519", "000001"])
    assert sina.quote_calls == 1
    # 超过 TTL 后重新请求
    now[0] += 5
    f.fetch_quotes(["600519", "000001"])
    assert sina.quote_calls == 2


def test_quote_stale_cache_when_all_sources_fail(cfg, tmp_path):
    now = [1000.0]
    ok = StubSource(cfg, "tencent", quotes={"600519": _quote("600519", "tencent")})
    f = _fetcher(cfg, tmp_path, {"tencent": ok, "sina": StubSource(cfg, "sina"), "eastmoney": StubSource(cfg, "eastmoney")}, now)
    f.fetch_quotes(["600519"])
    now[0] += 10  # TTL=3 已过期
    f._sources["tencent"].fail_quotes = True
    df = f.fetch_quotes(["600519"])
    assert bool(df.loc[0, "stale"]) is True and df.loc[0, "source"] == "tencent"
    now[0] += 100000  # 超过 stale_max_age
    with pytest.raises(Exception):
        f.fetch_quotes(["600519"])


def test_daily_bars_fallback_and_indicators(cfg, tmp_path):
    bars_t = _bars(80, source="tencent")
    tencent = StubSource(cfg, "tencent", fail_bars=True)
    sina = StubSource(cfg, "sina", bars=[dict(b, source="sina") for b in bars_t])
    f = _fetcher(cfg, tmp_path, {"tencent": tencent, "sina": sina, "eastmoney": StubSource(cfg, "eastmoney")})
    df = f.fetch_daily_bars("600519", count=80)
    assert len(df) == 80 and df["source"].iloc[-1] == "sina"
    assert df["ma5"].iloc[-1] == pytest.approx(df["close"].iloc[-5:].mean())
    assert df["ma20"].iloc[-1] == pytest.approx(df["close"].iloc[-20:].mean())
    assert df["ma60"].iloc[-1] == pytest.approx(df["close"].iloc[-60:].mean())
    assert df["ma60"].iloc[0] != df["ma60"].iloc[0]  # 前 59 行为 NaN
    assert df["volume_ratio"].iloc[-1] == pytest.approx(df["volume"].iloc[-1] / df["volume"].iloc[-6:-1].mean())


def test_daily_bars_primary_tencent_then_sina_fallback_and_recovery(cfg, tmp_path):
    """日K主备：腾讯（主，前复权）-> 新浪（备，不复权兜底计算均线）；腾讯恢复后回切主源。"""
    now = [1000.0]
    tencent = StubSource(cfg, "tencent", bars=_bars(80, start=10.0, source="tencent"))
    sina = StubSource(cfg, "sina", bars=[dict(b, source="sina", adjust="none") for b in _bars(80, start=20.0)])
    f = _fetcher(cfg, tmp_path, {"tencent": tencent, "sina": sina}, now)
    assert f.history_priority == ["tencent", "sina"]
    df = f.fetch_daily_bars("600519", count=80)
    assert df["source"].iloc[-1] == "tencent" and df["close"].iloc[-1] == pytest.approx(10.0 + 79 * 0.1)
    # 腾讯故障 -> 自动切换新浪日线兜底计算均线
    tencent.fail_bars = True
    df2 = f.fetch_daily_bars("600519", count=80, use_cache=False)
    assert df2["source"].iloc[-1] == "sina" and df2["close"].iloc[-1] == pytest.approx(20.0 + 79 * 0.1)
    assert df2["adjust"].iloc[-1] == "none"
    assert df2["ma20"].iloc[-1] == pytest.approx(df2["close"].iloc[-20:].mean())
    # 腾讯恢复 -> 优先级回到腾讯（不被新浪兜底缓存遮蔽）
    tencent.fail_bars = False
    now[0] += 1
    df3 = f.fetch_daily_bars("600519", count=80)
    assert df3["source"].iloc[-1] == "tencent"


def test_fund_flow_degrades_to_empty(cfg, tmp_path, monkeypatch):
    """新浪资金流失败时降级为空表并记录错误，不抛错、不影响主流程。"""
    import ashare_planner.data_fetcher.sina as sina_module

    def boom(symbol, count=5):
        raise RuntimeError("模拟新浪资金流故障")

    monkeypatch.setattr(sina_module, "fetch_sina_fund_flow", boom)
    em = StubSource(cfg, "eastmoney", flow=None)
    f = _fetcher(cfg, tmp_path, {"eastmoney": em})
    flow = f.fetch_fund_flow("600519")
    assert flow.empty and "fund_flow:600519" in f.last_errors


def test_default_config_has_no_eastmoney_in_priority(cfg):
    """东方财富不稳定：默认配置中主流程数据源只保留腾讯与新浪。"""
    ds = cfg["data_sources"]
    assert ds["quote_priority"] == ["tencent", "sina"]
    assert ds["history_priority"] == ["tencent", "sina"]
    assert ds["depth_priority"] == ["sina"]
    assert ds["eastmoney"]["enabled"] is False
    assert cfg["universe"]["stock_list_priority"] == ["sina", "local_snapshot"]
