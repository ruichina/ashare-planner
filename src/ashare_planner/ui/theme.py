"""窗体界面主题：深色底 + 单一青色强调色（拒绝多色装饰）。"""

from __future__ import annotations

# 颜色
BG = "#0b1118"          # 窗口底色
SIDEBAR = "#0e1620"     # 左侧导航底色
PANEL = "#111b26"       # 卡片/面板底色
PANEL_HOVER = "#16232f"
BORDER = "#1e2d3c"
TEXT = "#dbe6f0"
TEXT_DIM = "#7f93a8"
TEXT_FAINT = "#4f6377"
ACCENT = "#22d3ee"      # 唯一强调色：青色
ACCENT_DARK = "#0e7490"
ACCENT_SOFT = "#103744"  # 强调色低饱和底（选中项/标签底）
DANGER = "#f87171"      # 仅用于止损/亏损数字，不作装饰
WARN = "#fbbf24"

FONT_FAMILY = "Microsoft YaHei UI"
FONT_MONO = "Cascadia Mono"

F_TITLE = (FONT_FAMILY, 13, "bold")
F_HEAD = (FONT_FAMILY, 12, "bold")
F_BODY = (FONT_FAMILY, 10)
F_BODY_B = (FONT_FAMILY, 10, "bold")
F_SMALL = (FONT_FAMILY, 9)
F_NAV = (FONT_FAMILY, 10)
F_MONO = (FONT_MONO, 9)
