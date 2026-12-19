"""真实持仓台账（real_portfolio）测试：不联网、不写用户真实数据文件。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from ashare_planner import real_portfolio as rp  # noqa: E402


def _legacy(tmp_path: Path, monkeypatch, positions=None):
    path = tmp_path / "legacy_ledger.json"
    path.write_text(json.dumps({"version": 1, "positions": positions or []}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("DSH_STOCK_TRACKER_LEDGER", str(path))
    return path


def test_first_load_imports_legacy_ledger_without_touching_it(tmp_path, monkeypatch):
    legacy = _legacy(tmp_path, monkeypatch, [{
        "code": "002268", "name": "电科网安", "price": 18.4126, "quantity": 200, "last_price": 27.57,
        "opened_at": "2026-12-07T15:56:58.573Z", "updated_at": "2026-12-18T19:34:10.410Z",
    }])
    before = legacy.read_text(encoding="utf-8")
    state, imported = rp.load_state(tmp_path / "real.json")
    assert imported is True
    view = rp.view_state(state, tmp_path / "real.json", imported=True)
    assert view["position_count"] == 1
    assert view["cash"] == 0.0 and view["cash_set"] is False
    p = view["positions"][0]
    assert (p["code"], p["shares"], p["cost_price"], p["last_price"]) == ("002268", 200, 18.4126, 27.57)
    assert p["cost_value"] == 3682.52 and p["market_value"] == 5514.0
    assert p["pnl"] == 1831.48 and p["pnl_pct"] == 49.73
    assert view["total_assets"] == 5514.0
    # load is read-only; legacy ledger stays untouched and no file is written yet
    assert legacy.read_text(encoding="utf-8") == before
    assert not (tmp_path / "real.json").exists()


def test_cash_manual_set_and_validation(tmp_path, monkeypatch):
    _legacy(tmp_path, monkeypatch)
    path = tmp_path / "real.json"
    rp.add_position(path, {"code": "002268", "name": "电科网安", "shares": 200, "cost_price": 18.413})
    # adding a position never changes cash
    state, _ = rp.load_state(path)
    assert state["cash"] == 0.0 and state["cash_set"] is False
    r = rp.set_cash(path, {"cash": 94625.95})
    pf = r["portfolio"]
    assert pf["cash"] == 94625.95 and pf["cash_set"] is True
    assert pf["total_assets"] == round(94625.95 + pf["market_value"], 2)
    assert pf["position_pct"] == round(pf["market_value"] / pf["total_assets"] * 100, 2)
    for bad in (-1, "abc", None, float("nan"), float("inf")):
        with pytest.raises(rp.PortfolioError):
            rp.set_cash(path, {"cash": bad})
    # zero cash is allowed
    assert rp.set_cash(path, {"cash": 0})["portfolio"]["cash"] == 0.0


def test_add_merge_and_validation(tmp_path, monkeypatch):
    _legacy(tmp_path, monkeypatch)
    path = tmp_path / "real.json"
    r1 = rp.add_position(path, {"code": "601318", "name": "中国平安", "shares": 100, "cost_price": 53.74, "stop_loss": 49.93, "take_profit": 57.99, "note": "补录"})
    assert r1["merged"] is False
    p = r1["position"]
    assert (p["code"], p["name"], p["shares"], p["cost_price"], p["last_price"], p["stop_loss"], p["take_profit"], p["note"]) == ("601318", "中国平安", 100, 53.74, 53.74, 49.93, 57.99, "补录")
    # merge: weighted average cost, accumulated shares, keeps last_price
    r2 = rp.add_position(path, {"code": "601318", "shares": 100, "cost_price": 50})
    assert r2["merged"] is True
    p = r2["position"]
    assert p["shares"] == 200 and p["cost_price"] == 51.87 and p["last_price"] == 53.74
    assert p["stop_loss"] == 49.93 and p["note"] == "补录"
    assert len(rp.view_state(*rp.load_state(path)[:1], path)["positions"]) == 1
    for bad in (
        {"code": "12345", "shares": 100, "cost_price": 10},
        {"code": "601318", "shares": 0, "cost_price": 10},
        {"code": "601318", "shares": 10.5, "cost_price": 10},
        {"code": "601318", "shares": 100, "cost_price": 0},
        {"code": "601318", "shares": 100, "cost_price": -3},
        {"code": "601318", "shares": 100, "cost_price": 10, "stop_loss": -1},
        {"code": "601318", "shares": 100, "cost_price": 10, "note": "x" * 500},
    ):
        with pytest.raises(rp.PortfolioError):
            rp.add_position(path, bad)


def test_update_remove_and_quote_refresh(tmp_path, monkeypatch):
    _legacy(tmp_path, monkeypatch)
    path = tmp_path / "real.json"
    rp.add_position(path, {"code": "601318", "name": "中国平安", "shares": 100, "cost_price": 53.74, "stop_loss": 49.93, "take_profit": 57.99})
    rp.set_cash(path, {"cash": 10000})
    u = rp.update_position(path, {"code": "601318", "shares": 300, "cost_price": 51.5, "stop_loss": None, "take_profit": 60, "note": "波段"})
    p = u["position"]
    assert (p["shares"], p["cost_price"], p["stop_loss"], p["take_profit"], p["note"]) == (300, 51.5, None, 60, "波段")
    assert u["portfolio"]["cash"] == 10000.0
    # quotes: update present codes, report missing ones, keep their old price
    r = rp.apply_quotes(path, {"601318": {"price": 55.2, "name": "中国平安", "source": "tencent", "time": "2026-12-19 10:00:00"}})
    pf = r["portfolio"]
    p = pf["positions"][0]
    assert p["last_price"] == 55.2 and p["last_price_source"] == "tencent" and p["last_price_at"] == "2026-12-19 10:00:00"
    assert p["market_value"] == 16560.0 and p["pnl"] == round(16560 - 300 * 51.5, 2)
    assert r["updated"] == ["601318"] and r["failed"] == []
    r = rp.apply_quotes(path, {})
    assert r["failed"] == ["601318"] and r["portfolio"]["positions"][0]["last_price"] == 55.2
    rm = rp.remove_position(path, {"code": "601318"})
    assert rm["removed"] == "601318" and rm["portfolio"]["position_count"] == 0
    assert rm["portfolio"]["cash"] == 10000.0 and rm["portfolio"]["total_assets"] == 10000.0
    with pytest.raises(rp.PortfolioError):
        rp.remove_position(path, {"code": "601318"})
    with pytest.raises(rp.PortfolioError):
        rp.update_position(path, {"code": "000000", "shares": 100})


def test_corrupt_file_is_reported_not_overwritten(tmp_path, monkeypatch):
    _legacy(tmp_path, monkeypatch)
    path = tmp_path / "real.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(rp.PortfolioError):
        rp.load_state(path)
    with pytest.raises(rp.PortfolioError):
        rp.set_cash(path, {"cash": 1})
    assert path.read_text(encoding="utf-8") == "{not json"