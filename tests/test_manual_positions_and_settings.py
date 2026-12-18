"""回归测试：设置保存后首页/计划/持仓立即生效（热更新）+ 手动录入模拟持仓及其追踪。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ashare_planner.config import load_config  # noqa: E402
from ashare_planner.service import AppService  # noqa: E402
from ashare_planner.tracker import PlanTracker  # noqa: E402
from ashare_planner.tracker.simulator import PaperTrader  # noqa: E402


@pytest.fixture()
def cfg() -> dict:
    return load_config(ROOT / "config.yaml")


def _fresh_tracker(cfg, tmp_path):
    import copy

    c = copy.deepcopy(cfg)
    c["storage"]["sqlite"]["file"] = str(tmp_path / "manual.sqlite3")
    svc = AppService(c, root=ROOT)
    return svc


# ---------------- 设置热更新 ----------------
def test_apply_config_updates_service_and_homepage_numbers(cfg, tmp_path):
    svc = _fresh_tracker(cfg, tmp_path)
    try:
        assert svc.storage.get_account()["initial_capital"] == 100000.0
        new_cfg = load_config(ROOT / "config.yaml")
        new_cfg["trade_planner"]["total_capital"] = 200000.0
        new_cfg["trade_planner"]["risk_limits"]["max_single_position_pct"] = 40.0
        new_cfg["tracker"]["simulation"]["initial_capital"] = 200000.0
        svc.apply_config(new_cfg)
        # 服务组件已按新配置重建
        assert svc.planner.tp["total_capital"] == 200000.0
        assert svc.config["trade_planner"]["risk_limits"]["max_single_position_pct"] == 40.0
        assert svc.tracker.trader.initial_capital == 200000.0
        # 无持仓/交易历史：模拟账户初始资金基准同步为 200000，首页总权益立即变化
        stats = svc.tracker.trader.statistics()
        assert stats["initial_capital"] == 200000.0 and stats["equity"] == 200000.0 and stats["cash"] == 200000.0
        # 新配置立即作用于后续交易计划
        cand = {"code": "600335", "name": "国机汽车", "price": 5.56, "score": 70.0, "rating": "B", "reasons": ["x"],
                "metrics": {"ma5": 5.26, "ma10": 5.08, "ma20": 4.89, "ma60": 4.5, "high_20": 5.74, "prev_high_20": 5.74, "sector_name": "汽车制造"}}
        regime = {"state": "risk_on", "max_total_position_pct": 80.0, "allow_new_positions": True, "label": "risk_on", "advice": "", "evidence": {}}
        plan = svc.planner.build_plan(cand, regime)
        assert plan["total_capital"] == 200000.0 and plan["max_position_pct"] == 40.0
        assert plan["allocated_position_pct"] == 16.0  # min(40%, 风险预算, 80%/5) = 16%
        assert plan["total_amount_yuan"] > 30000  # 200000*16% = 32000 元级，不再是 16000
    finally:
        svc.close()


def test_apply_config_keeps_history_when_positions_exist(cfg, tmp_path):
    svc = _fresh_tracker(cfg, tmp_path)
    try:
        svc.tracker.add_manual_position("600335", "国机汽车", 1000, 5.50, last_price=5.50)
        cash_before = svc.storage.get_account()["cash"]
        new_cfg = load_config(ROOT / "config.yaml")
        new_cfg["tracker"]["simulation"]["initial_capital"] = 200000.0
        new_cfg["trade_planner"]["total_capital"] = 200000.0
        svc.apply_config(new_cfg)
        acct = svc.storage.get_account()
        # 已有持仓历史：不追溯重置账户，保留现金与持仓
        assert acct["initial_capital"] == 100000.0 and acct["cash"] == pytest.approx(cash_before, abs=0.01)
        assert len(svc.storage.get_positions("holding")) == 1
        # 但交易计划资金参数已立即生效
        assert svc.planner.tp["total_capital"] == 200000.0
    finally:
        svc.close()


# ---------------- 手动录入模拟持仓 ----------------
def test_manual_position_add_merge_and_cash(cfg, tmp_path):
    svc = _fresh_tracker(cfg, tmp_path)
    try:
        trader = svc.tracker.trader
        state = svc.tracker.add_manual_position("600335", "国机汽车", 1000, 5.50, last_price=5.50, stop_loss=5.22, take_profit=6.00)
        assert state["manual"] is True and state["status"] == "holding" and state["remaining_shares"] == 1000
        acct = svc.storage.get_account()
        fee = trader.fee("buy", 5500.0)
        assert fee == pytest.approx(5.06, abs=0.02)  # 佣金 5 元 + 过户费 0.055
        assert acct["cash"] == pytest.approx(100000.0 - 5500.0 - fee, abs=0.02)
        stats = trader.statistics()
        assert stats["holding_count"] == 1 and stats["market_value"] == pytest.approx(5500.0)
        assert stats["equity"] == pytest.approx(100000.0 - fee, abs=0.02)  # 市值 5500 + 现金，仅损耗买入费用
        # 交易流水记录“手动录入持仓”
        trades = svc.storage.get_trades()
        assert len(trades) == 1 and trades[0]["side"] == "buy" and "手动录入持仓" in trades[0]["reason"]
        # 同一代码再次录入：合并加仓，不新增持仓行
        state2 = svc.tracker.add_manual_position("600335", "国机汽车", 500, 5.80, last_price=5.80)
        assert state2["remaining_shares"] == 1500
        assert len([p for p in svc.storage.get_positions("holding") if p["code"] == "600335"]) == 1
        assert state2["avg_cost"] == pytest.approx(state2["total_cost"] / 1500, abs=1e-3)
        assert state2["avg_cost"] > 5.50 and state2["avg_cost"] < 5.80
    finally:
        svc.close()


def test_manual_position_validation(cfg, tmp_path):
    svc = _fresh_tracker(cfg, tmp_path)
    try:
        with pytest.raises(ValueError, match="100 股"):
            svc.tracker.add_manual_position("000001", "平安银行", 150, 11.8)
        with pytest.raises(ValueError, match="大于 0"):
            svc.tracker.add_manual_position("000001", "平安银行", 100, 0)
        with pytest.raises(ValueError, match="现金不足"):
            svc.tracker.add_manual_position("600519", "贵州茅台", 100000, 1500.0)
        with pytest.raises(ValueError, match="止损价"):
            svc.tracker.add_manual_position("000001", "平安银行", 100, 11.8, stop_loss=12.5)
        with pytest.raises(ValueError, match="止盈价"):
            svc.tracker.add_manual_position("000001", "平安银行", 100, 11.8, take_profit=11.0)
        assert svc.storage.get_positions() == []
        assert svc.storage.get_account()["cash"] == 100000.0
        # 未给止损/止盈时按默认规则：成本 -5% / +8%
        s = svc.tracker.add_manual_position("000002", "万科A", 200, 10.00)
        assert s["stop_loss_price"] == 9.5 and s["targets"][0]["price"] == 10.8
    finally:
        svc.close()


def test_manual_position_tracked_for_stop_loss_and_take_profit(cfg, tmp_path):
    svc = _fresh_tracker(cfg, tmp_path)
    try:
        svc.tracker.add_manual_position("600335", "国机汽车", 1000, 5.50, last_price=5.50, stop_loss=5.22, take_profit=6.00)
        # 未触发：仅持仓提示
        r0 = svc.tracker.run_daily("2026-12-18", prices={"600335": 5.60})
        assert [e["level"] for e in r0["events"] if e["level"] != "info"] == []
        assert r0["stats"]["holding_count"] == 1 and r0["stats"]["unrealized_pnl"] > 0
        # 跌破止损 -> 触发止损警报并清仓，计入胜率
        r1 = svc.tracker.run_daily("2026-12-21", prices={"600335": 5.10})
        hits = [e for e in r1["events"] if e["level"] != "info"]
        assert len(hits) == 1 and hits[0]["event_type"] == "stop_loss" and hits[0]["level"] == "danger"
        assert hits[0]["shares"] == 1000 and hits[0]["pnl"] < 0
        assert r1["stats"]["holding_count"] == 0 and r1["stats"]["closed_count"] == 1 and r1["stats"]["win_rate_pct"] == 0.0
        # 再来一笔手动持仓：达到止盈价 -> 触发止盈并盈利
        svc.tracker.add_manual_position("000001", "平安银行", 1000, 11.80, last_price=11.80, stop_loss=11.20, take_profit=13.00)
        r2 = svc.tracker.run_daily("2026-12-22", prices={"000001": 13.10})
        hits2 = [e for e in r2["events"] if e["level"] != "info"]
        assert len(hits2) == 1 and hits2[0]["event_type"] == "take_profit" and hits2[0]["pnl"] > 0
        assert r2["stats"]["closed_count"] == 2 and r2["stats"]["win_count"] == 1 and r2["stats"]["win_rate_pct"] == 50.0
        assert r2["stats"]["total_return_pct"] == pytest.approx((r2["stats"]["equity"] - 100000.0) / 100000.0 * 100.0, abs=0.01)
        # 权益曲线有记录
        assert len(svc.storage.get_equity_curve()) >= 1
    finally:
        svc.close()


def test_manual_position_remove_and_edit(cfg, tmp_path):
    svc = _fresh_tracker(cfg, tmp_path)
    try:
        s = svc.tracker.add_manual_position("600335", "国机汽车", 1000, 5.50, last_price=5.50, stop_loss=5.22, take_profit=6.00)
        # 编辑：修改止损/止盈/最新价后保存
        s["stop_loss_price"] = 5.30
        s["targets"] = [{"batch": 1, "price": 6.50, "reduce_ratio": 1.0, "gain_pct": 18.18, "shares": 1000, "filled": False, "filled_date": None}]
        svc.storage.save_position(s["plan_id"], s)
        s2 = svc.storage.get_positions("holding")[0]
        assert s2["stop_loss_price"] == 5.30 and s2["targets"][0]["price"] == 6.50
        # 删除手动持仓：退回现金（按最新价），删除成交记录
        ok = svc.tracker.trader.remove_manual_position(s["plan_id"])
        assert ok is True
        assert svc.storage.get_positions() == []
        assert svc.storage.get_trades() == []
        # 删除退回按最新价计算的市值；买入时已发生的佣金/过户费不返还
        assert svc.storage.get_account()["cash"] == pytest.approx(100000.0 - 5.06, abs=0.05)
    finally:
        svc.close()


def test_gui_settings_save_hot_updates_homepage_and_manual_dialog(tmp_path):
    """界面级回归：设置页保存后首页指标卡立即更新；模拟持仓页可手动录入手动持仓。"""
    tk = pytest.importorskip("tkinter")
    import shutil
    import time

    from ashare_planner.ui.app import PlannerApp
    from ashare_planner.ui.pages import PagesMixin

    class _App(PagesMixin, PlannerApp):
        pass

    work = tmp_path / "gui_work"
    work.mkdir()
    shutil.copy(ROOT / "config.yaml", work / "config.yaml")
    try:
        app = _App(root_dir=work)
    except tk.TclError as exc:
        pytest.skip(f"Tk 不可用: {exc}")
    try:
        app.update()
        app._show_page("overview")
        app.update()
        assert app.ov_cards["equity"].value == "100,000.00"
        app._show_page("settings")
        app.update()
        app.st_vars["trade_planner.total_capital"].set("200000")
        app.st_vars["trade_planner.risk_limits.max_single_position_pct"].set("40")
        app.st_vars["tracker.simulation.initial_capital"].set("200000")
        app._save_settings()
        app.update()
        assert "立即生效" in app.st_note.cget("text")
        # 首页指标卡立即更新（无需重启/重新进入页面）
        assert app.ov_cards["equity"].value == "200,000.00"
        assert "200,000.00" in app.ov_cards["equity"].sub
        assert app.service.config["trade_planner"]["total_capital"] == 200000.0
        # 模拟持仓页：打入手动录入对话框并提交
        app._show_page("positions")
        app.update()
        app._open_manual_position_dialog()
        app.update()
        assert app._manual_dialog.winfo_exists()
        vars_map = {k: tk.StringVar(value=v) for k, v in {"code": "600335", "name": "", "shares": "1000", "cost": "5.50", "price": "5.50",
                                                           "stop": "5.22", "target": "6.00", "note": "界面测试"}.items()}
        # 对话框应为标准原生窗口（非 overrideredirect），能拿到键盘焦点与模态 grab，不会卡住
        dlg = app._manual_dialog
        assert not dlg.overrideredirect()  # Tk 未设置时为 None/False，均表示原生边框窗口
        assert dlg.grab_current() is not None
        focused = app.focus_get()
        # 无真实前台焦点的 CI 环境下 focus_get 可能为空，但 grab 与窗口存在性必须成立
        assert focused is None or str(focused).startswith(str(dlg))
        # 非法输入（非数字股数）应在弹窗内提示而不崩溃、不关闭对话框
        bad = {k: tk.StringVar(value=x) for k, x in {"code": "600335", "name": "", "shares": "abc", "cost": "5.50", "price": "", "stop": "", "target": "", "note": ""}.items()}
        try:
            app._submit_manual_position(bad)
            raise AssertionError("应当抛出 ValueError")
        except ValueError as exc:
            assert "数字" in str(exc)
        assert app.pos_tree.get_children() == ()  # 非法输入不入库
        app._submit_manual_position(vars_map)
        app.update()
        assert len(app.pos_tree.get_children()) == 1
        assert app.ov_cards["equity"].value == "199,994.95"
        assert "持仓 1 只" in app.ov_cards["equity"].sub
        app._manual_dialog.destroy()
        # 无错误日志
        assert not [l for l, _ in app._log_history if "失败" in l or "NameError" in l]
    finally:
        try:
            app.on_close()
        except Exception:  # noqa: BLE001
            pass
