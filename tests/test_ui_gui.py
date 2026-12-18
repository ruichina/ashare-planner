"""窗体界面回归测试：后台任务回调绑定、异常路径、设置保存校验、日志回放。

重点覆盖一个真实发生过的缺陷：后台线程 except 块里的 lambda 直接引用异常变量 exc/tb，
在 Python 3 中 except 块结束后变量被删除，导致点击「开始选股」时界面报
NameError: cannot access free variable 'exc' —— 必须用默认参数在创建回调时绑定。
"""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

tk = pytest.importorskip("tkinter")

from ashare_planner.ui.app import PlannerApp  # noqa: E402
from ashare_planner.ui.pages import PagesMixin  # noqa: E402


class _App(PagesMixin, PlannerApp):
    pass


@pytest.fixture()
def app(tmp_path):
    try:
        application = _App(root_dir=ROOT)
    except tk.TclError as exc:  # 无桌面环境时跳过
        pytest.skip(f"Tk 不可用: {exc}")
    application.update()
    yield application
    try:
        application.on_close()
    except Exception:  # noqa: BLE001
        pass


def _pump(app, predicate, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.update()
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("等待界面回调超时")


def test_run_bg_success_posts_result_without_nameerror(app):
    got: list = []
    app.run_bg("单元测试任务", lambda: 42, lambda res: got.append(("done", res)))
    _pump(app, lambda: not app._busy)
    _pump(app, lambda: bool(got))
    assert got == [("done", 42)]
    logs = "\n".join(line for line, _ in app._log_history)
    assert "界面更新失败" not in logs and "NameError" not in logs
    assert "✔ 单元测试任务 完成" in logs


def test_run_bg_exception_is_reported_not_swallowed(app):
    got: list = []
    app.run_bg("会失败的任务", lambda: (_ for _ in ()).throw(RuntimeError("模拟业务失败")), lambda res: got.append(res))
    _pump(app, lambda: not app._busy)
    _pump(app, lambda: any("失败" in line for line, _ in app._log_history))
    logs = "\n".join(line for line, _ in app._log_history)
    assert "✖ 会失败的任务 失败：RuntimeError: 模拟业务失败" in logs
    assert "NameError" not in logs and "界面更新失败" not in logs
    assert got == []
    # 失败后状态恢复，可以继续发起下一个任务
    assert app._busy is False


def test_run_bg_real_screen_task_via_service_without_error(app, monkeypatch):
    """用真实 service.run_daily_screen 的轻量替身验证线程路径与结果回调。"""
    from ashare_planner import service as service_mod

    def fake_run(self, **kwargs):
        return {"trade_date": "2026-12-17", "regime": {"state": "risk_on", "label": "risk_on", "max_total_position_pct": 80.0, "advice": "ok", "evidence": {}},
                "stats": {"snapshot_total": 1, "after_universe": 1, "after_prefilter": 1, "after_kline": 1, "after_technical": 1, "candidates": 0},
                "candidates": [], "plans": [], "report_path": "x.md", "saved": []}

    monkeypatch.setattr(service_mod.AppService, "run_daily_screen", fake_run)
    app._show_page("screen")
    app._start_screen()
    _pump(app, lambda: not app._busy)
    _pump(app, lambda: getattr(app, "screen_result", None) is not None)
    logs = "\n".join(line for line, _ in app._log_history)
    assert "界面更新失败" not in logs and "NameError" not in logs
    assert "✔ 今日选股与生成计划 完成" in logs
    assert "最终候选 0 只" in app.scr_funnel.cget("text")


def test_log_history_replayed_into_new_log_box(app):
    app.log("历史日志测试消息", "ok")
    assert app._log_history[-1] == ("历史日志测试消息", "ok")


def test_settings_save_and_validate_with_backup(app, tmp_path):
    cfg_path = tmp_path / "config.yaml"
    shutil.copy(ROOT / "config.yaml", cfg_path)
    app.config_path = str(cfg_path)
    from ashare_planner.config import load_config

    app.cfg = load_config(cfg_path)
    app._show_page("settings")
    app.update()
    assert app.st_vars["trade_planner.total_capital"].get() == "100000.0"
    app.st_vars["trade_planner.total_capital"].set("20000")
    app.st_vars["trade_planner.risk_limits.max_single_position_pct"].set("50")
    app._save_settings()
    saved = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert saved["trade_planner"]["total_capital"] == 20000.0
    assert saved["trade_planner"]["risk_limits"]["max_single_position_pct"] == 50.0
    assert (tmp_path / "config.yaml.bak").exists()
    assert app.cfg["trade_planner"]["total_capital"] == 20000.0
    # 非法值（硬止损为正）必须被拒绝且不覆盖配置
    app.st_vars["trade_planner.stop_loss.hard_stop_pct"].set("5")
    app._save_settings()
    assert "保存失败" in app.st_note.cget("text")
    still = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert still["trade_planner"]["stop_loss"]["hard_stop_pct"] == -5.0
