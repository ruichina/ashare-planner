"""回归测试：持仓估值始终使用最新可得价格（手动录入后自动拉取实时行情、刷新按钮、盘后追踪更新价格与时间戳）。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ashare_planner.config import load_config  # noqa: E402
from ashare_planner.service import AppService  # noqa: E402


@pytest.fixture()
def svc(tmp_path):
    c = load_config(ROOT / "config.yaml")
    c["storage"]["sqlite"]["file"] = str(tmp_path / "prices.sqlite3")
    service = AppService(c, root=ROOT)
    yield service
    service.close()


def _fake_quotes(svc, mapping: dict[str, tuple[float, str]]):
    """替换 fetch_latest_quote 返回模拟行情：code -> (price, name)。"""
    calls: list[list[str]] = []

    def fake(codes, use_cache=False):
        calls.append(list(codes))
        return {code: {"code": code, "price": mapping[code][0], "name": mapping[code][1], "change_pct": 1.0, "source": "tencent", "time": "2026-12-17 15:00:00"}
                for code in codes if code in mapping}

    svc.tracker.fetch_latest_quote = fake  # type: ignore[method-assign]
    return calls


def test_manual_entry_then_apply_latest_prices_updates_valuation(svc):
    calls = _fake_quotes(svc, {"002268": (26.02, "电科网安")})
    # 用户只填代码+股数+成本，没填最新价：录入瞬间先按成本价估值，名称暂用代码
    # 固定交易日，避免测试跨零点运行时录入日期与后续估值日期不一致
    state = svc.tracker.add_manual_position("002268", "002268", 200, 12.112, trade_date="2026-12-18")
    assert state["last_price"] == 12.112 and state["name"] == "002268"
    assert state["price_source"] == "录入时" and state["price_ts"] > 0
    # 录入后拉取实时行情（界面会立即调用）
    quotes = svc.tracker.fetch_latest_quote(["002268"], use_cache=False)
    assert calls == [["002268"]] and quotes["002268"]["price"] == 26.02
    updated = svc.tracker.apply_latest_prices(quotes, trade_date="2026-12-18")
    assert updated == ["002268"]
    st = svc.storage.get_positions("holding")[0]
    # 最新价/名称/来源/时间戳全部更新
    assert st["last_price"] == 26.02 and st["name"] == "电科网安" and st["price_source"] == "tencent"
    assert st["price_updated_at"] and st["price_ts"] > 0
    # 市值、浮动盈亏、总权益按最新价计算（而非录入价/成本价）
    stats = svc.tracker.trader.statistics()
    assert stats["market_value"] == pytest.approx(26.02 * 200, abs=0.01)
    assert stats["unrealized_pnl"] == pytest.approx(26.02 * 200 - st["total_cost"], abs=0.01)
    assert stats["equity"] == pytest.approx(stats["cash"] + 26.02 * 200, abs=0.02)
    # 权益曲线记录也已更新为最新估值
    curve = svc.storage.get_equity_curve()
    assert curve and curve[-1]["equity"] == pytest.approx(stats["equity"], abs=0.02)


def test_apply_latest_prices_ignores_bad_values_and_updates_peak(svc):
    svc.tracker.add_manual_position("600335", "国机汽车", 1000, 5.50, last_price=5.50)
    svc.tracker.apply_latest_prices({"600335": {"price": 5.90, "name": "国机汽车", "source": "tencent"}}, trade_date="2026-12-18")
    st = svc.storage.get_positions("holding")[0]
    assert st["last_price"] == 5.90 and st["peak_close"] == 5.90
    # 回落：last_price 变，但 peak_close 保持最高
    svc.tracker.apply_latest_prices({"600335": {"price": 5.70, "name": "国机汽车", "source": "tencent"}}, trade_date="2026-12-18")
    st = svc.storage.get_positions("holding")[0]
    assert st["last_price"] == 5.70 and st["peak_close"] == 5.90
    # 非法价格被忽略，不影响已有估值
    svc.tracker.apply_latest_prices({"600335": {"price": 0, "name": "x"}, "999999": {"price": 10, "name": "y"}}, trade_date="2026-12-18")
    assert svc.storage.get_positions("holding")[0]["last_price"] == 5.70
    assert svc.tracker.apply_latest_prices({}) == []


def test_daily_tracking_updates_price_timestamp_and_source(svc):
    # 止损 11.00 / 止盈 30.00：26.02 在区间内，不会触发止损/止盈，仅更新估值
    svc.tracker.add_manual_position("002268", "002268", 200, 12.112, stop_loss=11.00, take_profit=30.00)
    before = svc.storage.get_positions("holding")[0]["price_ts"]
    time.sleep(0.01)
    report = svc.tracker.run_daily("2026-12-18", prices={"002268": 26.02})
    st = svc.storage.get_positions("holding")[0]
    assert st["status"] == "holding" and st["last_price"] == 26.02 and st["price_source"] == "盘后追踪" and st["price_ts"] > before
    assert report["stats"]["market_value"] == pytest.approx(5204.0, abs=0.01)
    assert report["stats"]["unrealized_pnl"] > 0


def test_fetch_latest_quote_uses_tencent_primary(svc):
    # 真实网络（允许失败则跳过）：腾讯主源应返回 002268 的有效价格
    quotes = svc.tracker.fetch_latest_quote(["002268"], use_cache=False)
    if not quotes:
        pytest.skip("当前网络不可用")
    q = quotes["002268"]
    assert q["price"] > 0 and q["name"] == "电科网安" and q["source"] in ("tencent", "sina")


def test_gui_manual_entry_triggers_latest_price_refresh(tmp_path):
    """界面级：手动录入后后台自动拉取最新价，持仓表与首页立即显示最新价。"""
    tk = pytest.importorskip("tkinter")
    import shutil

    from ashare_planner.ui.app import PlannerApp
    from ashare_planner.ui.pages import PagesMixin

    class _App(PagesMixin, PlannerApp):
        pass

    work = tmp_path / "work"
    work.mkdir()
    shutil.copy(ROOT / "config.yaml", work / "config.yaml")
    try:
        app = _App(root_dir=work)
    except tk.TclError as exc:
        pytest.skip(f"Tk 不可用: {exc}")
    try:
        app.update()
        app.service.tracker.fetch_latest_quote = lambda codes, use_cache=False: {"002268": {"code": "002268", "price": 26.02, "name": "电科网安", "change_pct": 10.02, "source": "tencent", "time": "2026-12-17 15:00:00"}}
        app._show_page("positions")
        app.update()
        vars_map = {k: tk.StringVar(value=v) for k, v in {"code": "002268", "name": "", "shares": "200", "cost": "12.112", "price": "", "stop": "", "target": "", "note": ""}.items()}
        app._submit_manual_position(vars_map)
        deadline = time.time() + 5
        while time.time() < deadline:
            app.update()
            st = app.service.storage.get_positions("holding")
            if st and st[0].get("price_source") == "tencent":
                break
            time.sleep(0.03)
        app.update()
        st = app.service.storage.get_positions("holding")[0]
        assert st["last_price"] == 26.02 and st["name"] == "电科网安"
        row = app.pos_tree.item(app.pos_tree.get_children()[0])["values"]
        assert str(row[1]) == "电科网安" and float(row[5]) == pytest.approx(26.02) and float(row[6]) == pytest.approx(5204.0)
        assert app.pos_cards["mv"].value == "5,204.00"
        assert "tencent" in app.pos_price_note.cget("text")
        assert not [l for l, _ in app._log_history if "失败" in l or "NameError" in l]
    finally:
        try:
            app.on_close()
        except Exception:  # noqa: BLE001
            pass
