"""窗体界面自定义控件（Canvas 自绘，统一深色主题与青色强调色）。"""

from __future__ import annotations

import tkinter as tk
from typing import Callable

from . import theme as T


def rounded_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float, r: float = 10, **kwargs):
    """在 Canvas 上画圆角矩形（返回 polygon item id）。"""
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    points = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
        x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=12, **kwargs)


class FlatButton(tk.Canvas):
    """扁平圆角按钮：hover 变亮、按下反馈、禁用态；可设为主按钮（青色底）或次按钮（描边）。"""

    def __init__(self, master, text: str, command: Callable[[], None] | None = None, *, kind: str = "secondary",
                 width: int | None = None, height: int = 34, font=None, bg: str | None = None, **kwargs):
        self.text = text
        self.command = command
        self.kind = kind
        self._enabled = True
        self._hover = False
        self._pressed = False
        self._font = font or T.F_BODY
        self._parent_bg = bg or T.BG
        width = width or self._measure(text)
        super().__init__(master, width=width, height=height, bg=self._parent_bg, highlightthickness=0, bd=0, cursor="hand2", **kwargs)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self._draw()

    def _measure(self, text: str) -> int:
        return max(76, len(text) * 14 + 36)

    def configure_text(self, text: str) -> None:
        self.text = text
        self._draw()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        self.configure(cursor="hand2" if enabled else "arrow")
        self._draw()

    def _colors(self) -> tuple[str, str, str]:
        if self.kind == "primary":
            fill = T.ACCENT if (self._enabled and (self._hover or self._pressed)) else T.ACCENT_DARK
            if not self._enabled:
                fill = "#1b3440"
            return fill, fill, "#04222b" if self._enabled else T.TEXT_FAINT
        if self.kind == "ghost":
            fill = T.PANEL_HOVER if self._hover else self._parent_bg
            return fill, fill, T.TEXT if self._enabled else T.TEXT_FAINT
        # secondary
        fill = T.ACCENT_SOFT if self._hover else T.PANEL
        outline = T.ACCENT if self._hover else T.BORDER
        return fill, outline, T.TEXT if self._enabled else T.TEXT_FAINT

    def _draw(self) -> None:
        self.delete("all")
        fill, outline, fg = self._colors()
        w, h = int(self["width"]), int(self["height"])
        rounded_rect(self, 1, 1, w - 1, h - 1, 8, fill=fill, outline=outline, width=1)
        self.create_text(w / 2, h / 2, text=self.text, fill=fg, font=self._font)

    def _on_enter(self, _e) -> None:
        self._hover = True
        self._draw()

    def _on_leave(self, _e) -> None:
        self._hover = False
        self._pressed = False
        self._draw()

    def _on_press(self, _e) -> None:
        if self._enabled:
            self._pressed = True
            self._draw()

    def _on_release(self, _e) -> None:
        was_pressed = self._pressed
        self._pressed = False
        self._draw()
        if was_pressed and self._enabled and self.command:
            self.command()


class ScrollFrame(tk.Frame):
    """带样式化竖向滚动条的容器：内部 .body 为实际内容父容器。"""

    def __init__(self, master, *, bg: str = T.BG, **kwargs):
        super().__init__(master, bg=bg, **kwargs)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.body = tk.Frame(self.canvas, bg=bg)
        self._window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.canvas.configure(yscrollcommand=self._on_scroll)
        self.canvas.pack(side="left", fill="both", expand=True)
        self._bar = tk.Canvas(self, width=10, bg=bg, highlightthickness=0, bd=0)
        self._bar.pack(side="right", fill="y")
        self._bar.bind("<Configure>", lambda _e: self._draw_bar())
        self._bar.bind("<ButtonPress-1>", self._bar_press)
        self._bar.bind("<B1-Motion>", self._bar_drag)
        self._bar.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_bar_drag", False))
        self._first, self._last, self._bar_drag = 0.0, 1.0, False
        self.body.bind("<Configure>", self._on_body_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel, add="+")

    def _on_body_configure(self, _e) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self._draw_bar()

    def _on_scroll(self, first: str, last: str) -> None:
        self._first, self._last = float(first), float(last)
        self._draw_bar()

    def _draw_bar(self) -> None:
        bar = getattr(self, "_bar", None)
        if bar is None or not bar.winfo_exists():
            return
        bar.delete("all")
        w, h = max(bar.winfo_width(), 10), max(bar.winfo_height(), 1)
        span = self._last - self._first
        if span >= 0.999:
            return
        thumb = max(28, int(h * span))
        y = int((h - thumb) * (self._first / max(1e-9, 1.0 - span)))
        rounded_rect(bar, w / 2 - 3, y + 2, w / 2 + 3, y + thumb - 2, 3, fill=T.ACCENT_DARK, outline="")

    def _bar_press(self, event) -> None:
        if self._last - self._first >= 0.999:
            return
        h = max(self._bar.winfo_height(), 1)
        span = self._last - self._first
        thumb = max(28, int(h * span))
        y = int((h - thumb) * (self._first / max(1e-9, 1.0 - span)))
        if y <= event.y <= y + thumb:
            self._bar_offset = event.y - y
        else:
            self.canvas.yview_moveto(max(0.0, min(1.0 - span, (event.y - thumb / 2) / max(1, h - thumb) * (1.0 - span))))
        self._bar_drag = True

    def _bar_drag(self, event) -> None:
        if not getattr(self, "_bar_drag", False):
            return
        h = max(self._bar.winfo_height(), 1)
        span = self._last - self._first
        thumb = max(28, int(h * span))
        y = event.y - getattr(self, "_bar_offset", thumb / 2)
        self.canvas.yview_moveto(max(0.0, min(1.0 - span, y / max(1, h - thumb) * (1.0 - span))))

    def _on_canvas_configure(self, event) -> None:
        self.canvas.itemconfigure(self._window, width=event.width)

    def _on_mousewheel(self, event) -> None:
        try:
            if not self.winfo_exists():
                return
            widget = self.winfo_containing(event.x_root, event.y_root)
            if widget is None:
                return
            parent = widget
            inside = False
            while parent is not None:
                if parent is self:
                    inside = True
                    break
                parent = getattr(parent, "master", None)
            if not inside:
                return
            if self.body.winfo_height() <= self.canvas.winfo_height():
                return
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except Exception:  # noqa: BLE001
            pass

    def scroll_to_top(self) -> None:
        self.canvas.yview_moveto(0.0)
