"""桌面窗体启动入口：被 main.py 调用；默认以无控制台方式运行（pythonw / windowed exe）。"""

from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime
from pathlib import Path


def _crash_log_path() -> Path:
    try:
        from ashare_planner.config import data_root

        base = data_root()
    except Exception:  # noqa: BLE001
        base = Path(os.environ.get("LOCALAPPDATA") or ".") / "ASharePlanner"
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        base = Path(os.environ.get("TEMP") or ".")
    return base / "ui_crash.log"


def _report_crash(message: str) -> None:
    """把窗体启动/运行异常写入日志，并尝试用系统消息框提示（不依赖控制台）。"""
    path = None
    try:
        path = _crash_log_path()
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n===== {datetime.now().isoformat(timespec='seconds')} =====\n{message}\n")
    except Exception:  # noqa: BLE001
        pass
    try:
        import tkinter.messagebox as mb

        mb.showerror("A股选股与交易计划追踪插件", f"程序遇到错误：\n{message[-1200:]}" + (f"\n\n详细日志：{path}" if path else ""))
    except Exception:  # noqa: BLE001
        pass


def _schedule_selftest(app) -> None:
    """冒烟自检：验证冻结版窗体中后台线程回调（成功与异常路径）不再触发 NameError。"""
    import json

    target = Path(os.environ.get("ASHARE_GUI_SELFTEST") or ".")
    result: dict = {"ok": False, "steps": []}

    def finish() -> None:
        logs = [line for line, _ in getattr(app, "_log_history", [])]
        result["logs_tail"] = logs[-8:]
        result["ok"] = (
            result.get("success_path") == "done:42"
            and result.get("error_path") == "reported"
            and result.get("manual_dialog") == "ok"
            and not any("界面更新失败" in line or "NameError" in line for line in logs)
        )
        try:
            target.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass
        try:
            app.on_close()
        except Exception:  # noqa: BLE001
            pass

    def step_error(exc: BaseException) -> None:
        # 走到这里说明异常路径的日志回调正常（_finish_task 会记录 ✖ 日志）
        result["error_path"] = "reported"

    def check_manual_dialog() -> None:
        # 冒烟自检：模拟持仓页能正常打开手动录入对话框并获得焦点（不会卡住主线程）
        try:
            app._show_page("positions")
            app._open_manual_position_dialog()
            app.update()
            dlg = getattr(app, "_manual_dialog", None)
            if dlg is not None and dlg.winfo_exists() and dlg.grab_current() is not None:
                result["manual_dialog"] = "ok"
                dlg.grab_release()
                dlg.destroy()
                app._manual_dialog = None
            else:
                result["manual_dialog"] = "missing_or_no_grab"
        except Exception as exc:  # noqa: BLE001
            result["manual_dialog"] = f"error:{type(exc).__name__}:{exc}"
        finish()

    def start_error_task() -> None:
        app.run_bg("自检-异常路径", lambda: (_ for _ in ()).throw(RuntimeError("自检模拟失败")), None, step_error)
        app.after(700, check_manual_dialog)

    def start_success_task() -> None:
        app.run_bg("自检-成功路径", lambda: 42, lambda res: (result.__setitem__("success_path", f"done:{res}"), app.after(200, start_error_task)))

    app.after(900, start_success_task)


def launch(*, config_path: str | None = None, root_dir: str | Path | None = None) -> int:
    """启动 Tkinter 窗体；返回退出码。"""
    try:
        from .app import PlannerApp
        from .pages import PagesMixin

        class App(PagesMixin, PlannerApp):
            pass

        app = App(config_path=config_path, root_dir=Path(root_dir) if root_dir else None)

        def on_error(exc: BaseException, tb: str) -> None:
            # Tk 回调中的未捕获异常：记录到界面日志与 crash 日志，不让窗口闪退
            message = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            try:
                app.log(f"界面回调异常：{type(exc).__name__}: {exc}", "error")
                app.log(message, "error")
            except Exception:  # noqa: BLE001
                pass
            try:
                with _crash_log_path().open("a", encoding="utf-8") as fh:
                    fh.write(f"\n===== {datetime.now().isoformat(timespec='seconds')} =====\n{message}\n")
            except Exception:  # noqa: BLE001
                pass

        app.report_callback_exception = on_error  # type: ignore[method-assign]
        if os.environ.get("ASHARE_GUI_SELFTEST"):
            # 内置冒烟自检（仅打包验证用）：后台成功/异常两条回调路径各跑一次，把结果写入文件后自动退出
            _schedule_selftest(app)
        app.mainloop()
        return 0
    except SystemExit as exc:
        return int(exc.code or 0) if isinstance(exc.code, int) else 0
    except BaseException as exc:  # noqa: BLE001
        _report_crash(traceback.format_exc())
        return 1
