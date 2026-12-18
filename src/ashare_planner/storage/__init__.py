"""本地存储模块（第四步实现）：SQLite 持久化（data/db/stock_planner.sqlite3，WAL 模式）。"""

from __future__ import annotations

from .db import Storage

__all__ = ["Storage"]
