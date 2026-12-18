"""桌面窗体主程序（Tkinter，自绘深色界面）。"""

from __future__ import annotations

import ctypes
import logging
import queue
import sys
import threading
import tkinter as tk
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import theme as T
from .widgets import FlatButton
from .widgets2 import LogBox, TitleBar

APP_TITLE = "A股选股与交易计划追踪插件"


class QueueLogHandler(logging.Handler):
    """把 logging 记录转发到界面日志区。"""

    def __init__(self, q: "queue.Queue[tuple]"):
        super().__init__()
        self.q = q
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.q.put(("log", record.levelname, self.format(record)))
        except Exception:  # noqa: BLE001
            pass


class PlannerApp(tk.Tk):
    """主窗口：自绘标题栏 + 左侧导航 + 右侧内容区。"""

    def __init__(self, *, config_path: str | None = None, root_dir: Path | None = None):
        self._enable_dpi()
        super().__init__()
        if root_dir:
            self.root_dir = Path(root_dir)
        elif getattr(sys, "frozen", False):
            from ashare_planner.config import data_root

            self.root_dir = data_root()
        else:
            self.root_dir = Path.cwd()
        self.config_path = config_path
        self.title(APP_TITLE)
        self.configure(bg=T.BG)
        self.overrideredirect(True)
        self._is_maximized = False
        self._normal_geometry = "1360x880"
        self._center_window(1360, 880)
        self.minsize(1080, 700)

        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.service: Any = None
        self.cfg: dict[str, Any] = {}
        self.pages: dict[str, tk.Frame] = {}
        self.nav_items: dict[str, dict[str, Any]] = {}
        self.current_page = ""
        self._busy = False
        self._log_boxes: list[LogBox] = []
        self._status_text = "就绪"

        self._setup_logging()
        self._build_shell()
        self._load_service()
        self._show_page("overview")
        self.after(120, self._poll_queue)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------- 窗口 ----------
    @staticmethod
    def _enable_dpi() -> None:
        """保持 Tk 默认的 DPI 非感知模式：Windows 会把整个窗体按系统缩放比例（如 225%）等比放大，
        保证 1360×880 的逻辑布局在高分屏上比例正确、不会缩成一小块。"""
        return None

    def _center_window(self, w: int, h: int) -> None:
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        x, y = max(0, (sw - w) // 2), max(0, (sh - h) // 2 - 20)
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _make_taskbar_window(self) -> None:
        """overrideredirect 窗口默认不出现在任务栏；补充扩展样式使其正常显示/切换。"""
        try:
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            gwl_exstyle = -20
            ws_ex_appwindow = 0x00040000
            ws_ex_toolwindow = 0x00000080
            style = ctypes.windll.user32.GetWindowLongW(hwnd, gwl_exstyle)
            style = (style & ~ws_ex_toolwindow) | ws_ex_appwindow
            ctypes.windll.user32.SetWindowLongW(hwnd, gwl_exstyle, style)
            ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0027)  # NOMOVE|NOSIZE|NOZORDER|FRAMECHANGED
            self._hwnd = hwnd
        except Exception:  # noqa: BLE001
            self._hwnd = None

    def on_minimize(self) -> None:
        try:
            if getattr(self, "_hwnd", None):
                ctypes.windll.user32.ShowWindow(self._hwnd, 6)  # SW_MINIMIZE
            else:
                self.iconify()
        except Exception:  # noqa: BLE001
            try:
                self.iconify()
            except Exception:  # noqa: BLE001
                pass

    def on_maximize(self) -> None:
        if self._is_maximized:
            self.geometry(self._normal_geometry)
            self._is_maximized = False
        else:
            self._normal_geometry = self.geometry()
            self.geometry(f"{self.winfo_screenwidth()}x{self.winfo_screenheight()}+0+0")
            self._is_maximized = True

    def on_close(self) -> None:
        try:
            if self.service is not None:
                self.service.close()
        except Exception:  # noqa: BLE001
            pass
        self.destroy()

    # ---------- 日志 / 服务 ----------
    def _setup_logging(self) -> None:
        root = logging.getLogger()
        root.handlers.clear()
        handler = QueueLogHandler(self.q)
        handler.setLevel(logging.INFO)
        root.addHandler(handler)
        root.setLevel(logging.INFO)
        logging.getLogger("ashare_planner").setLevel(logging.INFO)

    def _load_service(self) -> None:
        try:
            from ashare_planner.config import load_config, data_root
            from ashare_planner.service import AppService

            self.cfg = load_config(self.config_path)
            base = data_root() if getattr(sys, "frozen", False) else self.root_dir
            self.service = AppService(self.cfg, root=base)
            self.data_dir = base
            self.log(f"服务已就绪，数据目录：{base}", "ok")
        except Exception as exc:  # noqa: BLE001
            self.service = None
            self.log(f"服务初始化失败：{type(exc).__name__}: {exc}", "error")
            self.log(traceback.format_exc(), "error")

    def log(self, message: str, tag: str = "info") -> None:
        # 保留最近 200 条日志，后创建的日志框可回放历史（例如页面切换后才出现的日志区）
        history = getattr(self, "_log_history", None)
        if history is None:
            history = self._log_history = []
        history.append((message, tag))
        if len(history) > 200:
            del history[: len(history) - 200]
        for box in list(self._log_boxes):
            try:
                if box.winfo_exists():
                    box.append(message, tag)
            except Exception:  # noqa: BLE001
                pass

    def register_log_box(self, box: LogBox) -> None:
        if box not in self._log_boxes:
            self._log_boxes.append(box)
            for message, tag in list(getattr(self, "_log_history", [])):
                try:
                    box.append(message, tag)
                except Exception:  # noqa: BLE001
                    pass

    def _poll_queue(self) -> None:
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    _, level, text = item
                    tag = {"WARNING": "warn", "ERROR": "error", "CRITICAL": "error", "INFO": "info"}.get(level, "info")
                    if "日K指标计算进度" in text:
                        tag = "ok"
                    self.log(text, tag)
                elif kind == "call":
                    _, fn = item
                    try:
                        fn()
                    except Exception as exc:  # noqa: BLE001
                        self.log(f"界面更新失败：{type(exc).__name__}: {exc}", "error")
        except queue.Empty:
            pass
        try:
            self.after(120, self._poll_queue)
        except Exception:  # noqa: BLE001
            pass

    def post(self, fn: Callable[[], None]) -> None:
        """线程安全：把回调投递到界面线程执行。"""
        self.q.put(("call", fn))

    def run_bg(self, label: str, fn: Callable[[], Any], on_done: Callable[[Any], None] | None = None,
               on_error: Callable[[BaseException], None] | None = None) -> None:
        """后台线程执行耗时任务，完成后回到界面线程回调。"""
        if self._busy:
            self.set_status("已有任务在执行，请稍候…")
            return
        self._busy = True
        self.set_status(f"{label} 执行中…")
        self.log(f"▶ {label} 开始", "title")

        def runner() -> None:
            try:
                result = fn()
            except BaseException as exc:  # noqa: BLE001
                # 注意：except 块结束时异常变量会被删除，lambda 里不能直接引用 exc/tb；
                # 必须用默认参数把异常对象与堆栈在创建回调时绑定下来。
                err_info = (exc, traceback.format_exc())
                self.post(lambda info=err_info: self._finish_task(label, None, None, info, on_error))
                return
            self.post(lambda res=result: self._finish_task(label, res, on_done, None, None))

        threading.Thread(target=runner, name=f"task-{label}", daemon=True).start()

    def _finish_task(self, label: str, result: Any, on_done: Callable[[Any], None] | None, error: Any,
                     on_error: Callable[[BaseException], None] | None = None) -> None:
        self._busy = False
        if error is not None:
            exc, tb = error
            self.log(f"✖ {label} 失败：{type(exc).__name__}: {exc}", "error")
            self.log(tb, "error")
            self.set_status(f"{label} 失败")
            if on_error:
                on_error(exc)
            return
        self.log(f"✔ {label} 完成", "ok")
        self.set_status(f"{label} 完成")
        if on_done:
            on_done(result)

    def set_status(self, text: str) -> None:
        self._status_text = text
        try:
            self.status_var.set(text)
            self.status_time.set(datetime.now().strftime("%H:%M:%S"))
        except Exception:  # noqa: BLE001
            pass

    # ---------- 外壳 ----------
    def _build_shell(self) -> None:
        self.titlebar = TitleBar(self, APP_TITLE, on_minimize=self.on_minimize, on_maximize=self.on_maximize, on_close=self.on_close)
        self.titlebar.pack(side="top", fill="x")

        body = tk.Frame(self, bg=T.BG)
        body.pack(side="top", fill="both", expand=True)

        # 左侧导航
        self.sidebar = tk.Frame(body, bg=T.SIDEBAR, width=212)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        tk.Label(self.sidebar, text="工作台", bg=T.SIDEBAR, fg=T.TEXT_FAINT, font=T.F_SMALL).pack(anchor="w", padx=22, pady=(18, 8))
        self.nav_defs = [
            ("overview", "◈", "市场概览"),
            ("screen", "◎", "今日选股"),
            ("plans", "▤", "交易计划"),
            ("positions", "◉", "模拟持仓"),
            ("review", "▦", "复盘报告"),
            ("datasource", "⇄", "数据源"),
            ("settings", "⚙", "设置"),
        ]
        for key, icon, label in self.nav_defs:
            self._add_nav(key, icon, label)
        self._build_sidebar_footer()

        # 右侧内容区
        right = tk.Frame(body, bg=T.BG)
        right.pack(side="left", fill="both", expand=True)
        self.content = tk.Frame(right, bg=T.BG)
        self.content.pack(side="top", fill="both", expand=True)

        # 底部状态栏
        tk.Frame(self, bg=T.BORDER, height=1).pack(side="bottom", fill="x")
        status = tk.Frame(self, bg=T.SIDEBAR, height=30)
        status.pack(side="bottom", fill="x")
        status.pack_propagate(False)
        self.status_dot = tk.Label(status, text="●", bg=T.SIDEBAR, fg=T.ACCENT, font=T.F_SMALL)
        self.status_dot.pack(side="left", padx=(16, 4))
        self.status_var = tk.StringVar(value="就绪")
        self.status_time = tk.StringVar(value="")
        tk.Label(status, textvariable=self.status_var, bg=T.SIDEBAR, fg=T.TEXT_DIM, font=T.F_SMALL, anchor="w").pack(side="left")
        tk.Label(status, textvariable=self.status_time, bg=T.SIDEBAR, fg=T.TEXT_FAINT, font=T.F_SMALL).pack(side="right", padx=16)
        tk.Label(status, text="仅供研究 · 不构成投资建议", bg=T.SIDEBAR, fg=T.TEXT_FAINT, font=T.F_SMALL).pack(side="right", padx=16)

        self._make_taskbar_window()

    def _build_sidebar_footer(self) -> None:
        footer = tk.Frame(self.sidebar, bg=T.SIDEBAR)
        footer.pack(side="bottom", fill="x", pady=14)
        tk.Frame(footer, bg=T.BORDER, height=1).pack(fill="x", padx=18, pady=(0, 12))
        tk.Label(footer, text="本地量化工作台 v0.2", bg=T.SIDEBAR, fg=T.TEXT_FAINT, font=T.F_SMALL).pack(anchor="w", padx=22)
        tk.Label(footer, text="数据源：腾讯财经 · 新浪财经", bg=T.SIDEBAR, fg=T.TEXT_FAINT, font=T.F_SMALL).pack(anchor="w", padx=22, pady=(2, 0))

    def _add_nav(self, key: str, icon: str, label: str) -> None:
        row = tk.Frame(self.sidebar, bg=T.SIDEBAR, cursor="hand2")
        row.pack(fill="x", padx=10, pady=2)
        indicator = tk.Frame(row, bg=T.SIDEBAR, width=3, height=38)
        indicator.pack(side="left", fill="y")
        indicator.pack_propagate(False)
        inner = tk.Frame(row, bg=T.SIDEBAR, height=38)
        inner.pack(side="left", fill="x", expand=True)
        inner.pack_propagate(False)
        icon_lbl = tk.Label(inner, text=icon, bg=T.SIDEBAR, fg=T.TEXT_DIM, font=(T.FONT_FAMILY, 11), width=3)
        icon_lbl.pack(side="left", padx=(8, 2), pady=6)
        text_lbl = tk.Label(inner, text=label, bg=T.SIDEBAR, fg=T.TEXT_DIM, font=T.F_NAV, anchor="w")
        text_lbl.pack(side="left", fill="x", expand=True)
        self.nav_items[key] = {"row": row, "indicator": indicator, "inner": inner, "icon": icon_lbl, "text": text_lbl}
        for w in (row, indicator, inner, icon_lbl, text_lbl):
            w.bind("<Button-1>", lambda _e, k=key: self._show_page(k))
            w.bind("<Enter>", lambda _e, k=key: self._hover_nav(k, True))
            w.bind("<Leave>", lambda _e, k=key: self._hover_nav(k, False))

    def _hover_nav(self, key: str, hovering: bool) -> None:
        if key == self.current_page:
            return
        item = self.nav_items[key]
        bg = T.PANEL_HOVER if hovering else T.SIDEBAR
        for w in (item["row"], item["indicator"], item["inner"], item["icon"], item["text"]):
            w.configure(bg=bg)

    def _paint_nav(self) -> None:
        for key, item in self.nav_items.items():
            active = key == self.current_page
            bg = T.ACCENT_SOFT if active else T.SIDEBAR
            for w in (item["row"], item["indicator"], item["inner"], item["icon"], item["text"]):
                w.configure(bg=bg)
            item["indicator"].configure(bg=T.ACCENT if active else bg)
            item["icon"].configure(fg=T.ACCENT if active else T.TEXT_DIM)
            item["text"].configure(fg=T.TEXT if active else T.TEXT_DIM, font=T.F_BODY_B if active else T.F_NAV)

    def _show_page(self, key: str) -> None:
        if key not in self.pages:
            builder = getattr(self, f"_build_page_{key}", None)
            if builder is None:
                return
            page = tk.Frame(self.content, bg=T.BG)
            page.pack(fill="both", expand=True)
            self.pages[key] = page
            builder(page)
        for k, page in self.pages.items():
            if k == key:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        self.current_page = key
        label = next(lbl for k, _, lbl in self.nav_defs if k == key)
        self.titlebar.set_page(label)
        self._paint_nav()
        refresh = getattr(self, f"_refresh_{key}", None)
        if refresh:
            try:
                refresh()
            except Exception as exc:  # noqa: BLE001
                self.log(f"刷新页面失败：{type(exc).__name__}: {exc}", "error")
        self.set_status(f"当前页面：{label}")

    # ---------- 通用页面构件 ----------
    def page_header(self, parent: tk.Frame, title: str, subtitle: str = "", actions: list[tuple[str, str, Callable[[], None]]] | None = None) -> tk.Frame:
        head = tk.Frame(parent, bg=T.BG)
        head.pack(fill="x", padx=28, pady=(22, 10))
        left = tk.Frame(head, bg=T.BG)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, text=title, bg=T.BG, fg=T.TEXT, font=(T.FONT_FAMILY, 17, "bold")).pack(anchor="w")
        if subtitle:
            tk.Label(left, text=subtitle, bg=T.BG, fg=T.TEXT_DIM, font=T.F_SMALL).pack(anchor="w", pady=(4, 0))
        if actions:
            bar = tk.Frame(head, bg=T.BG)
            bar.pack(side="right")
            for text, kind, cmd in reversed(actions):
                btn = FlatButton(bar, text, cmd, kind=kind, width=max(112, len(text) * 15 + 30))
                btn.pack(side="right", padx=(8, 0))
        return head

    def panel(self, parent: tk.Frame, title: str | None = None, **pack_kwargs: Any) -> tk.Frame:
        outer = tk.Frame(parent, bg=T.BORDER, highlightthickness=0, bd=0)
        outer.pack(**pack_kwargs)
        inner = tk.Frame(outer, bg=T.PANEL)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        if title:
            tk.Label(inner, text=title, bg=T.PANEL, fg=T.ACCENT, font=T.F_BODY_B).pack(anchor="w", padx=16, pady=(12, 6))
        return inner
