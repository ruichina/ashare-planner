"""窗体界面自定义控件（第二部分）：表格、指标卡、日志区、自绘标题栏。"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from . import theme as T
from .widgets import rounded_rect


class MetricCard(tk.Canvas):
    """顶部指标卡：小标题 + 大数字 + 副标题。"""

    def __init__(self, master, title: str, value: str = "--", sub: str = "", *, accent: bool = False, bg: str = T.BG,
                 width: int = 200, height: int = 92):
        super().__init__(master, width=width, height=height, bg=bg, highlightthickness=0, bd=0)
        self.title, self.value, self.sub, self.accent = title, value, sub, accent
        self.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    def update_values(self, value: str | None = None, sub: str | None = None) -> None:
        if value is not None:
            self.value = value
        if sub is not None:
            self.sub = sub
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w = max(int(self.winfo_width()), int(self["width"]))
        h = int(self["height"])
        rounded_rect(self, 1, 1, w - 2, h - 2, 12, fill=T.PANEL, outline=T.ACCENT_DARK if self.accent else T.BORDER, width=1)
        self.create_text(16, 20, text=self.title, anchor="w", fill=T.TEXT_DIM, font=T.F_SMALL)
        # 数值过长时自动缩小字号，避免溢出卡片
        value_size = 18
        while value_size > 11 and len(str(self.value)) * value_size * 0.62 > w - 30:
            value_size -= 1
        self.create_text(16, 47, text=self.value, anchor="w", fill=T.ACCENT if self.accent else T.TEXT, font=(T.FONT_FAMILY, value_size, "bold"))
        # 副标题按宽度截断
        sub = str(self.sub)
        max_chars = max(8, int((w - 30) / 7.2))
        if len(sub) > max_chars:
            sub = sub[: max_chars - 1] + "…"
        self.create_text(16, h - 16, text=sub, anchor="w", fill=T.TEXT_DIM, font=T.F_SMALL)


def make_tree(master, columns: list[tuple[str, str, int, str]], *, height: int = 12, show: str = "headings") -> ttk.Treeview:
    """创建统一深色样式的 Treeview（列：key, 标题, 宽度, 对齐）。"""
    style = ttk.Style(master)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("Dark.Treeview", background=T.PANEL, fieldbackground=T.PANEL, foreground=T.TEXT, rowheight=30,
                    bordercolor=T.BORDER, borderwidth=0, font=T.F_BODY)
    style.configure("Dark.Treeview.Heading", background=T.SIDEBAR, foreground=T.ACCENT, relief="flat", font=T.F_BODY_B,
                    bordercolor=T.BORDER, borderwidth=0, padding=(6, 6))
    style.map("Dark.Treeview", background=[("selected", T.ACCENT_SOFT)], foreground=[("selected", T.ACCENT)])
    style.map("Dark.Treeview.Heading", background=[("active", T.PANEL_HOVER)])
    style.configure("Dark.Vertical.TScrollbar", background=T.SIDEBAR, troughcolor=T.PANEL, bordercolor=T.PANEL, arrowcolor=T.TEXT_DIM, relief="flat")
    tree = ttk.Treeview(master, columns=[c[0] for c in columns], show=show, style="Dark.Treeview", height=height, selectmode="browse")
    for key, title, width, anchor in columns:
        tree.heading(key, text=title, anchor=anchor)
        tree.column(key, width=width, anchor=anchor, stretch=(key in ("name", "message")), minwidth=min(width, 60))
    tree.tag_configure("odd", background=T.PANEL)
    tree.tag_configure("even", background="#0f1923")
    tree.tag_configure("accent", foreground=T.ACCENT)
    tree.tag_configure("dim", foreground=T.TEXT_DIM)
    tree.tag_configure("danger", foreground=T.DANGER)
    tree.tag_configure("warn", foreground=T.WARN)
    tree.tag_configure("ok", foreground=T.ACCENT)
    # 原生 Scrollbar 在 Windows 上会忽略颜色（始终显示系统浅色），改用 Canvas 自绘细滚动条
    vbar = ThinScrollbar(master, tree, bg=T.PANEL)
    tree.configure(yscrollcommand=vbar.on_tree_scroll)
    tree._vbar = vbar  # type: ignore[attr-defined]
    return tree


class ThinScrollbar(tk.Canvas):
    """自绘竖向滚动条：深色轨道 + 青色滑块，与整体主题一致。"""

    def __init__(self, master, tree: ttk.Treeview, *, bg: str = T.PANEL, width: int = 10):
        super().__init__(master, width=width, bg=bg, highlightthickness=0, bd=0)
        self.tree = tree
        self._first, self._last = 0.0, 1.0
        self._drag_offset: float | None = None
        self._hover = False
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<MouseWheel>", self._on_wheel)

    def on_tree_scroll(self, first: str, last: str) -> None:
        self._first, self._last = float(first), float(last)
        self._draw()

    def _on_wheel(self, event) -> None:
        self.tree.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _on_enter(self, _e) -> None:
        self._hover = True
        self._draw()

    def _on_leave(self, _e) -> None:
        self._hover = False
        self._draw()

    def _geometry(self) -> tuple[int, int, int]:
        h = max(self.winfo_height(), 1)
        span = self._last - self._first
        if span >= 0.999:
            return 0, 0, h
        thumb = max(28, int(h * span))
        y = int((h - thumb) * (self._first / max(1e-9, 1.0 - span)))
        return y, thumb, h

    def _draw(self) -> None:
        self.delete("all")
        w, h = max(self.winfo_width(), 10), max(self.winfo_height(), 1)
        self.create_line(w / 2, 4, w / 2, h - 4, fill=T.BORDER, width=2)
        if self._last - self._first >= 0.999:
            return
        y, thumb, _ = self._geometry()
        x1, x2 = w / 2 - 3, w / 2 + 3
        rounded_rect(self, x1, y + 2, x2, y + thumb - 2, 3, fill=T.ACCENT if (self._hover or self._drag_offset is not None) else T.ACCENT_DARK, outline="")

    def _on_press(self, event) -> None:
        if self._last - self._first >= 0.999:
            return
        y, thumb, h = self._geometry()
        if y <= event.y <= y + thumb:
            self._drag_offset = event.y - y
        else:
            # 点击轨道：把滑块中心移动到点击位置
            span = self._last - self._first
            new_first = max(0.0, min(1.0 - span, (event.y - thumb / 2) / max(1, h - thumb) * (1.0 - span)))
            self.tree.yview_moveto(new_first)

    def _on_drag(self, event) -> None:
        if self._drag_offset is None:
            return
        _, thumb, h = self._geometry()
        span = self._last - self._first
        y = event.y - self._drag_offset
        new_first = max(0.0, min(1.0 - span, y / max(1, h - thumb) * (1.0 - span)))
        self.tree.yview_moveto(new_first)

    def _on_release(self, _e) -> None:
        self._drag_offset = None
        self._draw()


def pack_tree(tree: ttk.Treeview) -> None:
    tree.pack(side="left", fill="both", expand=True, padx=(0, 0), pady=(0, 0))
    tree._vbar.pack(side="right", fill="y")  # type: ignore[attr-defined]


class LogBox(tk.Frame):
    """深色日志输出区（只读 Text + 自动滚动）。"""

    def __init__(self, master, *, height: int = 8, bg: str = T.BG):
        super().__init__(master, bg=T.BORDER, highlightthickness=0, bd=0)
        self.text = tk.Text(self, height=height, bg="#0a0f15", fg=T.TEXT, insertbackground=T.ACCENT, font=T.F_MONO, relief="flat", bd=0,
                            wrap="word", padx=12, pady=8, state="disabled", highlightthickness=0)
        self.text.pack(fill="both", expand=True, padx=1, pady=1)
        self.text.tag_configure("info", foreground=T.TEXT_DIM)
        self.text.tag_configure("ok", foreground=T.ACCENT)
        self.text.tag_configure("warn", foreground=T.WARN)
        self.text.tag_configure("error", foreground=T.DANGER)
        self.text.tag_configure("title", foreground=T.TEXT, font=T.F_BODY_B)

    def append(self, message: str, tag: str = "info") -> None:
        self.text.configure(state="normal")
        self.text.insert("end", message.rstrip() + "\n", tag)
        self.text.see("end")
        self.text.configure(state="disabled")

    def clear(self) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")


class TitleBar(tk.Frame):
    """自绘标题栏：应用名 + 当前页标题 + 最小化/最大化/关闭（无系统标题栏）。"""

    def __init__(self, master, app_title: str, *, on_minimize: Callable[[], None], on_maximize: Callable[[], None], on_close: Callable[[], None]):
        super().__init__(master, bg=T.SIDEBAR, height=46)
        self.pack_propagate(False)
        self._drag_x = 0
        self._drag_y = 0
        self._maximized = False
        self._on_maximize = on_maximize
        self.on_close = on_close
        self._on_minimize = on_minimize

        self.logo = tk.Canvas(self, width=34, height=34, bg=T.SIDEBAR, highlightthickness=0, bd=0)
        self.logo.pack(side="left", padx=(16, 8), pady=6)
        rounded_rect(self.logo, 4, 4, 30, 30, 8, fill=T.ACCENT_DARK, outline="")
        self.logo.create_text(17, 17, text="A", fill=T.ACCENT, font=(T.FONT_FAMILY, 13, "bold"))

        self.title_label = tk.Label(self, text=app_title, bg=T.SIDEBAR, fg=T.TEXT, font=T.F_TITLE)
        self.title_label.pack(side="left", pady=8)
        self.sub_label = tk.Label(self, text="", bg=T.SIDEBAR, fg=T.TEXT_DIM, font=T.F_SMALL)
        self.sub_label.pack(side="left", padx=(12, 0), pady=8)

        # 窗口按钮（从右到左）
        self.btn_close = self._win_button("✕", self._close, hover_bg="#7f1d1d", hover_fg="#ffffff")
        self.btn_max = self._win_button("▢", self._toggle_max)
        self.btn_min = self._win_button("—", on_minimize)
        self.btn_close.pack(side="right", padx=(0, 10), pady=9)
        self.btn_max.pack(side="right", padx=4, pady=9)
        self.btn_min.pack(side="right", padx=4, pady=9)

        for widget in (self, self.title_label, self.sub_label, self.logo):
            widget.bind("<ButtonPress-1>", self._start_move)
            widget.bind("<B1-Motion>", self._do_move)
            widget.bind("<Double-Button-1>", lambda _e: self._toggle_max())

        # 底部 1px 分隔线
        tk.Frame(master, bg=T.BORDER, height=1).pack(fill="x")

    def _win_button(self, text: str, command: Callable[[], None], *, hover_bg: str = T.PANEL_HOVER, hover_fg: str = T.TEXT) -> tk.Label:
        lbl = tk.Label(self, text=text, bg=T.SIDEBAR, fg=T.TEXT_DIM, font=(T.FONT_FAMILY, 10), width=3, cursor="hand2")
        lbl.bind("<Enter>", lambda _e: lbl.configure(bg=hover_bg, fg=hover_fg))
        lbl.bind("<Leave>", lambda _e: lbl.configure(bg=T.SIDEBAR, fg=T.TEXT_DIM))
        lbl.bind("<ButtonRelease-1>", lambda _e: command())
        return lbl

    def set_page(self, page_title: str) -> None:
        self.sub_label.configure(text=f"/  {page_title}")

    def _start_move(self, event) -> None:
        self._drag_x = event.x_root
        self._drag_y = event.y_root

    def _do_move(self, event) -> None:
        top = self.winfo_toplevel()
        if getattr(top, "_is_maximized", False):
            return
        dx, dy = event.x_root - self._drag_x, event.y_root - self._drag_y
        self._drag_x, self._drag_y = event.x_root, event.y_root
        top.geometry(f"+{top.winfo_x() + dx}+{top.winfo_y() + dy}")

    def _toggle_max(self) -> None:
        self._on_maximize()
        self.btn_max.configure(text="❐" if getattr(self.winfo_toplevel(), "_is_maximized", False) else "▢")

    def _close(self) -> None:
        self.on_close()
