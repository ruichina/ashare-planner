"""回测数据层与验证口径测试。

覆盖本轮扩容/纠偏的关键不变式：
- 腾讯 fqkline 成交额取第 9 项（万元→元），旧 6 字段样例仍返回 None；
- 单次上限 800 根，超过时按 end 游标向前分页、去重、升序；
- 深交所退市名单必须按 metadata.tabkey=='tab2' 选块（不能读成暂停上市的空块）；
- 股票池剔除北交所/科创/ST/次新，行业众数投票，退市股按 since 并入；
- 历史库 coverage() 能识别“中途断档”并把 dense_start 锚在连续达标段起点；
- _evaluable_dates 剔除预热期与覆盖不足的早期日期；
- 可评估交易日不足时 walk_forward / holdout 明确报错；
- render_markdown 对不足 30 笔标 ⚠️，并输出留出集单次验证表。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ashare_planner.backtest import universe as U  # noqa: E402
from ashare_planner.backtest.data import HistoryStore  # noqa: E402
from ashare_planner.backtest.runner import (  # noqa: E402
    MIN_TRADES_PER_FOLD,
    BacktestRunner,
)
from ashare_planner.data_fetcher.tencent import (  # noqa: E402
    KLINE_PAGE_LIMIT,
    TencentSource,
    _kline_amount,
    parse_tencent_kline,
)


# --------------------------------------------------------------------------- 腾讯 K 线


def _item(date: str, amount_wan: str = "4567.89") -> list:
    return [date, "10.00", "10.50", "10.80", "9.90", "123456", {"d": "x"}, "1.23", amount_wan]


def test_kline_amount_reads_ninth_field_not_dividend_dict():
    assert _kline_amount(_item("2026-01-05", "4567.89")) == 45678900.0
    # 旧格式/缺字段：不能抛异常，返回 None
    assert _kline_amount(["2026-01-05", "10", "10.5", "10.8", "9.9", "123456"]) is None
    assert _kline_amount(_item("2026-01-05", "0")) is None


def test_parse_tencent_kline_sets_amount_and_volume():
    import json

    payload = {"code": 0, "data": {"sh600000": {"qfqday": [_item("2026-01-06"), _item("2026-01-05", "100")]}}}
    rows = parse_tencent_kline(json.dumps(payload), "sh600000", "qfq")
    assert [r["date"] for r in rows] == ["2026-01-05", "2026-01-06"]
    assert rows[0]["amount"] == 1000000.0
    assert rows[1]["amount"] == 45678900.0
    assert rows[1]["volume"] == 123456
    assert rows[1]["close"] == 10.5


def test_fetch_daily_bars_paginates_beyond_800_and_dedupes():
    all_dates = [f"2025-{i:04d}" for i in range(1, 1801)]  # 可排序的 1800 个“交易日”
    pages: list[tuple[str, str, int]] = []

    def fake_page(sym, adj, *, start, end, count):
        pages.append((start, end, count))
        up_to = all_dates if not end else [d for d in all_dates if d <= end]
        return [{"date": d, "code": sym[2:], "symbol": sym, "close": 10.0} for d in up_to[-count:]]

    src = TencentSource.__new__(TencentSource)
    src._fetch_page = fake_page
    rows = src.fetch_daily_bars("600000", count=1500, adjust="qfq")
    assert len(rows) == 1500
    assert [r["date"] for r in rows] == all_dates[-1500:]
    assert len({r["date"] for r in rows}) == 1500  # 相邻页重叠的那 1 根已去重
    assert len(pages) == 2  # 800 + 800（重叠 1 根）后已够 1500，不再多翻
    assert pages[0][2] == KLINE_PAGE_LIMIT == 800
    assert pages[0][1] == ""  # 第一页不带上限
    assert pages[1][1] == all_dates[-800]  # 第二页游标 = 第一页最早日期
    # 每页各自不超过 800，且日期递增
    assert [r["date"] for r in rows] == sorted(r["date"] for r in rows)

    # 要满 1800 根时：800 + 800 + 剩余 202 共 3 页（第三页不足一页 → 到最早一根，停止）
    pages.clear()
    rows = src.fetch_daily_bars("600000", count=1800, adjust="qfq")
    assert len(pages) == 3
    assert [r["date"] for r in rows] == all_dates
    assert pages[2][1] == all_dates[201]  # 第三页游标 = 第二页最早日期
    assert pages[2][2] == 800


def test_fetch_daily_bars_small_request_single_page():
    calls = []

    def fake_page(sym, adj, *, start, end, count):
        calls.append(count)
        return [{"date": f"2026-01-{i:02d}", "code": sym[2:], "close": 1.0} for i in range(1, min(count, 120) + 1)]

    src = TencentSource.__new__(TencentSource)
    src._fetch_page = fake_page
    rows = src.fetch_daily_bars("600000", count=60)
    assert len(rows) == 60
    assert calls == [60]


# --------------------------------------------------------------------------- 退市名单 / 股票池


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def test_fetch_szse_delisted_selects_tab2_block(monkeypatch):
    payload = [
        {"metadata": {"tabkey": "tab1", "name": "暂停上市"}, "data": []},
        {"metadata": {"tabkey": "tab2", "name": "终止上市"}, "data": [
            {"zqdm": "000001", "zqjc": "甲公司", "zzrq": "2024-05-10"},
            {"zqdm": "300001", "zqjc": "乙公司", "zzrq": "2023-01-05"},
        ]},
    ]
    calls = []

    def fake_get(url, *, timeout=12.0, retries=3, headers=None, session=None):
        calls.append(url)
        return _Resp(payload)

    monkeypatch.setattr(U, "_http_get", fake_get)
    df = U.fetch_szse_delisted()
    assert len(calls) == 1  # data<20 立即停止翻页
    assert set(df["code"]) == {"000001", "300001"}
    assert set(df["exchange"]) == {"szse"}
    assert df.loc[df["code"] == "000001", "delist_date"].iloc[0] == "2024-05-10"


def test_learn_industry_map_majority_vote():
    em_rows = pd.DataFrame([
        {"code": "600001", "industry": "股份制银行"},
        {"code": "600002", "industry": "股份制银行"},
        {"code": "600003", "industry": "股份制银行"},  # 唯一噪音票：银行
        {"code": "600004", "industry": "白酒"},
        {"code": "600005", "industry": "白酒"},
    ])
    sina = {
        "600001": {"sector_name": "银行"},
        "600002": {"sector_name": "银行"},
        "600003": {"sector_name": "银行"},
        "600004": {"sector_name": "酿酒行业"},
        "600005": {"sector_name": "酿酒行业"},
    }
    learned = U.learn_industry_map(em_rows, sina)
    assert learned["股份制银行"] == "银行"
    assert learned["白酒"] == "食品饮料"

    sina["600001"] = {"sector_name": "酿酒行业"}
    sina["600002"] = {"sector_name": "酿酒行业"}
    learned = U.learn_industry_map(em_rows, sina)
    assert learned["股份制银行"] == "食品饮料"  # 2:1 多数票


def _em_rows() -> pd.DataFrame:
    return pd.DataFrame([
        {"code": "000001", "name": "平安银行", "industry": "股份制银行", "list_date": "19910403", "float_market_cap": 2.0e11},
        {"code": "600001", "name": "浦发银行", "industry": "股份制银行", "list_date": "19991110", "float_market_cap": 1.0e11},
        {"code": "300001", "name": "创业板正常", "industry": "白酒", "list_date": "20150101", "float_market_cap": 5.0e10},
        {"code": "688001", "name": "科创正常", "industry": "半导体", "list_date": "20200101", "float_market_cap": 4.0e10},
        {"code": "830001", "name": "北交正常", "industry": "半导体", "list_date": "20210101", "float_market_cap": 3.0e10},
        {"code": "600002", "name": "*ST某某", "industry": "白酒", "list_date": "20000101", "float_market_cap": 9.0e10},
        {"code": "600003", "name": "退市某某", "industry": "白酒", "list_date": "20000101", "float_market_cap": 9.0e10},
        {"code": "600004", "name": "新股", "industry": "白酒", "list_date": "20261210", "float_market_cap": 8.0e10},
    ])


def test_build_pool_filters_and_sorts():
    sina = {
        "000001": {"sector_name": "银行"}, "600001": {"sector_name": "银行"},
        "300001": {"sector_name": "酿酒行业"}, "600002": {"sector_name": "酿酒行业"},
        "600003": {"sector_name": "酿酒行业"}, "600004": {"sector_name": "酿酒行业"},
    }
    pool = U.build_pool(_em_rows(), sina, limit=10, today="2026-12-22")
    codes = list(pool["code"])
    assert codes == ["000001", "600001", "300001"]  # 已按流通市值降序；科创/北交/ST/次新被剔除
    assert list(pool["float_market_cap"]) == sorted(pool["float_market_cap"], reverse=True)
    bank = pool.loc[pool["code"] == "000001"].iloc[0]
    assert bank["industry"] == "银行" and not bank["delisted"] and bank["delist_date"] == ""
    assert pool.loc[pool["code"] == "300001", "industry"].iloc[0] == "食品饮料"
    assert set(["code", "name", "industry", "list_date", "float_market_cap", "em_industry", "delisted", "delist_date"]).issubset(pool.columns)

    assert len(U.build_pool(_em_rows(), sina, limit=2, today="2026-12-22")) == 2
    assert "688001" in set(U.build_pool(_em_rows(), sina, limit=10, include_star=True, today="2026-12-22")["code"])
    assert "300001" not in set(U.build_pool(_em_rows(), sina, limit=10, include_chinext=False, today="2026-12-22")["code"])
    assert "600002" in set(U.build_pool(_em_rows(), sina, limit=10, exclude_st=False, today="2026-12-22")["code"])
    assert U.build_pool(pd.DataFrame(), sina).empty


def test_attach_delisted_marks_and_filters_since():
    sink = pd.DataFrame([{"code": "000001", "name": "平安银行", "industry": "银行", "list_date": "", "float_market_cap": 1.0,
                          "em_industry": "", "delisted": False, "delist_date": ""}])
    delisted = pd.DataFrame([
        {"code": "600005", "name": "退市甲", "delist_date": "2023-06-01", "exchange": "sse"},
        {"code": "000001", "name": "重复", "delist_date": "2022-01-01", "exchange": "szse"},
        {"code": "600006", "name": "退市乙", "delist_date": "2019-03-01", "exchange": "sse"},
        {"code": "830002", "name": "北交退市", "delist_date": "2023-01-01", "exchange": "bse"},
    ])
    out = U.attach_delisted(sink, delisted, since="2020-01-01")
    assert set(out["code"]) == {"000001", "600005"}  # 重复/早于 since/北交所都被排除
    row = out.loc[out["code"] == "600005"].iloc[0]
    assert bool(row["delisted"]) is True and row["delist_date"] == "2023-06-01"
    # 无 since 时 2019 的也并入
    assert "600006" in set(U.attach_delisted(sink, delisted)["code"])
    assert U.attach_delisted(sink, pd.DataFrame()) is sink


def test_summarize_pool_counts_delisted_and_industries():
    pool = pd.DataFrame([
        {"code": "000001", "name": "a", "industry": "银行", "delisted": False, "delist_date": ""},
        {"code": "600005", "name": "b", "industry": "银行", "delisted": True, "delist_date": "2023-06-01"},
        {"code": "600006", "name": "c", "industry": "未知", "delisted": True, "delist_date": "2023-07-01"},
    ])
    s = U.summarize_pool(pool)
    assert s["stocks"] == 3 and s["delisted"] == 2 and s["industries"] == 2 and s["unknown_industry"] == 1


# --------------------------------------------------------------------------- 历史库覆盖度


def test_store_meta_delist_and_coverage_dense_start(tmp_path):
    store = HistoryStore(tmp_path / "h.sqlite3")
    try:
        dates = [f"2026-01-{i:02d}" for i in range(1, 11)]
        rows = [{"date": d, "open": 10, "high": 11, "low": 9, "close": 10.5, "volume": 100, "amount": 1000.0} for d in dates]
        store.save_bars("600001", rows, name="连续股")
        store.save_meta("600001", "连续股", industry="银行")
        # 600003 只有前 2 天K线，但到第 8 天才退市：第 3~8 天应到未到 → 在位率 50%，第 9 天起恢复 100%
        store.save_bars("600003", rows[:2], name="退市股")
        store.save_meta("600003", "退市股", industry="银行", delist_date=dates[7])

        cov = store.coverage()
        assert cov["stocks"] == 2 and cov["delisted"] == 1
        assert cov["dense_start"] == dates[8], cov
        assert cov["dense_end"] == dates[-1]
        assert cov["dense_dates"] == 4  # 第 1-2 天 + 第 9-10 天达标（中间 6 天在位率 50%）
        assert cov["first_date"] == dates[0] and cov["last_date"] == dates[-1]
        assert any(w["date"] == dates[4] and w["actual"] == 1 and w["expected"] == 2 for w in cov["worst_dates"])

        meta = store.load_meta()
        assert meta["600003"]["delist_date"] == dates[7]
        assert meta["600001"]["industry"] == "银行"
        # 非空才覆盖：再次 save_meta 不带 delist_date 不应抹掉退市日
        store.save_meta("600003", "退市股", industry="", list_date="", delist_date="")
        assert store.load_meta()["600003"]["delist_date"] == dates[7]
        # save_bars 不应清掉 delist_date
        store.save_bars("600003", rows[:3], name="退市股")
        assert store.load_meta()["600003"]["delist_date"] == dates[7]
    finally:
        store.close()


def test_store_coverage_empty_and_all_continuous(tmp_path):
    store = HistoryStore(tmp_path / "h2.sqlite3")
    try:
        assert store.coverage()["dates"] == 0
        dates = [f"2026-02-{i:02d}" for i in range(1, 6)]
        rows = [{"date": d, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1, "amount": 1.0} for d in dates]
        store.save_bars("600001", rows)
        store.save_meta("600001", "a")
        cov = store.coverage()
        assert cov["dense_start"] == dates[0] and cov["mean_ratio"] == 1.0 and cov["early_stopped"] == 0
    finally:
        store.close()


# --------------------------------------------------------------------------- 可评估区间 / 报告口径


class _FakeStore:
    def __init__(self, dense_start=None, dates=None, n_stocks=40):
        self._dense_start = dense_start
        self._dates = dates or []
        self._n = n_stocks

    def coverage(self):
        return {"dense_start": self._dense_start}

    def load_panel(self, min_bars=70):
        dates = self._dates
        panel = {}
        for i in range(self._n):
            code = f"600{i:03d}"
            panel[code] = pd.DataFrame({"date": dates, "close": [10.0] * len(dates), "volume": [100] * len(dates),
                                        "open": [10.0] * len(dates), "high": [10.0] * len(dates), "low": [10.0] * len(dates),
                                        "amount": [1000.0] * len(dates)})
        return panel

    def load_index(self, symbol="sh000300"):
        return pd.DataFrame()

    def conn(self):
        raise RuntimeError("not needed")


def _config(**bt):
    base = {"backtest": {"warmup_bars": 70, "dense_only": True, "max_hold_days": 20}}
    base["backtest"].update(bt)
    return base


def _dates(n: int) -> list[str]:
    return [f"d{i:04d}" for i in range(n)]  # 仅用于排序比较，字符串日期即可


def test_evaluable_dates_drops_warmup_and_respects_dense_start():
    dates = _dates(100)
    store = _FakeStore(dense_start=None, dates=dates)
    runner = BacktestRunner(_config(), store)
    panel = store.load_panel()
    ev, warm = runner._evaluable_dates(panel, dates)
    assert warm == dates[:70]
    assert ev == dates[70:]
    assert len(ev) == 30 and ev[0] == "d0070"

    # dense_start 落在预热期之后：再截掉覆盖不足的早期日期
    store2 = _FakeStore(dense_start=dates[85], dates=dates)
    runner2 = BacktestRunner(_config(), store2)
    ev2, _ = runner2._evaluable_dates(store2.load_panel(), dates)
    assert ev2 == dates[85:]

    # dense_only=False 时不裁剪
    runner3 = BacktestRunner(_config(dense_only=False), store2)
    ev3, _ = runner3._evaluable_dates(store2.load_panel(), dates)
    assert ev3 == dates[70:]


def test_evaluable_dates_requires_min_stocks_and_history():
    dates = _dates(100)
    store = _FakeStore(dense_start=None, dates=dates, n_stocks=20)  # 少于 30 只
    runner = BacktestRunner(_config(), store)
    ev, warm = runner._evaluable_dates(store.load_panel(), dates)
    assert ev == [] and warm == dates[:70]

    # 35 只在第 11 天(d0010)才上市：它们在 d0080 之前不足 70 根历史，
    # 只有提前上市的 5 只够格 → 不足 30 只，d0070~d0079 被剔除
    panel = {}
    for i in range(40):
        code = f"600{i:03d}"
        d = dates if i < 5 else dates[10:]
        panel[code] = pd.DataFrame({"date": d, "close": [10.0] * len(d)})
    runner2 = BacktestRunner(_config(), _FakeStore(dense_start=None, dates=dates))
    ev2, _ = runner2._evaluable_dates(panel, dates)
    assert ev2 == dates[80:]

    # 日期太短直接返回空
    ev3, warm3 = runner2._evaluable_dates(panel, dates[:50])
    assert ev3 == [] and warm3 == dates[:50]


def test_walk_forward_and_holdout_refuse_thin_sample_before_any_heavy_work():
    dates = _dates(100)  # 可评估 30 天 < 3*25
    store = _FakeStore(dense_start=None, dates=dates, n_stocks=40)
    runner = BacktestRunner(_config(include_v2_aligned=False), store)
    with pytest.raises(ValueError, match="可评估交易日不足"):
        runner.walk_forward(folds=3)
    with pytest.raises(ValueError, match="开发集/留出集"):
        runner.holdout(split=0.75)


def _metrics(trades: int, ret: float = 1.0) -> dict:
    return {"trades_closed": trades, "win_rate_pct": 50.0, "avg_win": 2.0, "avg_loss": -1.0, "payoff_ratio": 2.0,
            "profit_factor": 1.5, "total_return_pct": ret, "annualized_return_pct": 10.0, "max_drawdown_pct": 5.0,
            "total_fees": 1.0, "turnover_days": 10}


def test_render_markdown_flags_thin_samples_and_prints_holdout():
    store = _FakeStore(dense_start=None, dates=_dates(10))
    runner = BacktestRunner(_config(), store)
    report = {
        "created_at": "2026-12-22T20:30:00",
        "max_hold_days": 20,
        "universe": {"stocks": 2043, "delisted_stocks": 243, "evaluable_days": 1500, "warmup_days": 70,
                     "start": "2020-10-20", "end": "2026-12-22"},
        "strategies": {
            "A": {"label": "策略A 原版量价突破（基准）", "metrics": _metrics(12, -3.0)},
            "D": {"label": "策略D 突破后回踩", "metrics": _metrics(MIN_TRADES_PER_FOLD, 2.0)},
        },
        "notes": ["数据来源：本地历史库（腾讯前复权日K为主）"],
    }
    walk = {"warmup_days": 70, "evaluable_days": 1500, "min_trades_per_fold": MIN_TRADES_PER_FOLD,
            "folds": [{"fold": 1, "start": "2020-10-20", "end": "2021-10-01", "trading_days": 200,
                       "strategies": {"A": {"label": "策略A 原版量价突破（基准）", "metrics": _metrics(12, -3.0), "sufficient": False},
                                      "D": {"label": "策略D 突破后回踩", "metrics": _metrics(40, 2.0), "sufficient": True}}}]}
    holdout = {"split": 0.75, "warmup_days": 70,
               "dev": {"start": "2020-10-20", "end": "2025-06-01", "days": 1100},
               "holdout": {"start": "2025-06-02", "end": "2026-12-22", "days": 400},
               "strategies": {"A": {"label": "策略A 原版量价突破（基准）", "metrics": _metrics(12, -3.0), "sufficient": False},
                              "D": {"label": "策略D 突破后回踩", "metrics": _metrics(40, 2.0), "sufficient": True}}}

    md = runner.render_markdown(report, walk, holdout)
    assert "2043 只股票（已退市 243 只）" in md
    assert "可评估区间：2020-10-20 ~ 2026-12-22，共 1500 个交易日" in md
    # 第一节：不足 30 笔的策略名后有 ⚠️，>=30 笔的没有
    assert "策略A 原版量价突破（基准） ⚠️ | 12 |" in md
    assert "策略D 突破后回踩 ⚠️" not in md
    assert "平仓笔数不足 30 笔的策略：策略A 原版量价突破（基准）（12 笔）" in md
    # 第三节：样本列与不足提示
    assert "时间顺序滚动验证（各折独立样本外表现）" in md
    assert "| 1 | 2020-10-20 ~ 2021-10-01 | 200 | 策略A 原版量价突破（基准） | 12 | 50.0 | -3.0 | 5.0 | 不足 |" in md
    assert "| 1 | 2020-10-20 ~ 2021-10-01 | 200 | 策略D 突破后回踩 | 40 | 50.0 | 2.0 | 5.0 | 充足 |" in md
    assert "2 个“折 × 策略”格子中有 1 个平仓笔数不足" in md
    # 第四节：留出集单次验证
    assert "留出集单次验证（未参与调参的数据）" in md
    assert "前 75% 为开发集 2020-10-20 ~ 2025-06-01（1100 天），后段为留出集 2025-06-02 ~ 2026-12-22（400 天）" in md
    assert "留出集样本不足 30 笔：策略A 原版量价突破（基准）（12 笔）" in md
    # 第五节方法和局限
    assert "数据来源：本地历史库（腾讯前复权日K为主）" in md


def test_render_markdown_holdout_all_sufficient_and_no_walk():
    store = _FakeStore(dense_start=None, dates=_dates(10))
    runner = BacktestRunner(_config(), store)
    report = {"created_at": "x", "max_hold_days": 20,
              "universe": {"stocks": 10, "delisted_stocks": 0, "evaluable_days": 100, "warmup_days": 70, "start": "a", "end": "b"},
              "strategies": {"D": {"label": "策略D", "metrics": _metrics(35, 2.0)}}, "notes": []}
    holdout = {"split": 0.8, "warmup_days": 70,
               "dev": {"start": "a", "end": "c", "days": 80}, "holdout": {"start": "d", "end": "b", "days": 20},
               "strategies": {"D": {"label": "策略D", "metrics": _metrics(35, 2.0), "sufficient": True}}}
    md = runner.render_markdown(report, None, holdout)
    assert "时间顺序滚动验证" not in md
    assert "留出集各策略样本均达标" in md
    assert "策略D ⚠️" not in md
