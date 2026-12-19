"""本地 SQLite 存储：选股结果、交易计划、追踪事件、模拟持仓/成交、收益曲线（第四步实现）。

设计：
    - 单文件数据库 data/db/stock_planner.sqlite3（路径来自 config.storage.sqlite.file，相对项目根目录）；
    - WAL 模式 + busy_timeout；所有 JSON 字段以 UTF-8 文本存储；
    - 表：
        screen_runs     每次选股运行摘要（日期主键，覆盖当日）
        candidates      当日候选明细（run_date + code 主键）
        trade_plans     交易计划（plan_id 主键，plan_json 完整保存；status: watching/holding/closed/expired）
        plan_events     追踪事件（去重键 dedupe_key 唯一，避免同日重复提醒）
        paper_positions 模拟持仓状态（plan_id 主键，state_json 保存运行时状态）
        paper_trades    模拟成交流水
        equity_curve    每日权益曲线（trade_date 主键）
        account         模拟账户（单行：初始资金、现金、已实现盈亏）
        tracker_runs    每日追踪运行摘要
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS screen_runs (
    run_date TEXT PRIMARY KEY, created_at TEXT, strategy TEXT, stats_json TEXT, regime_json TEXT,
    candidate_count INTEGER, actionable_count INTEGER, batch_id TEXT
);
CREATE TABLE IF NOT EXISTS candidates (
    run_date TEXT, code TEXT, name TEXT, rank INTEGER, price REAL, change_pct REAL, score REAL,
    rating TEXT, sector TEXT, reasons_json TEXT, metrics_json TEXT, PRIMARY KEY (run_date, code)
);
CREATE TABLE IF NOT EXISTS trade_plans (
    plan_id TEXT PRIMARY KEY, run_date TEXT, code TEXT, name TEXT, created_at TEXT, status TEXT,
    actionable INTEGER, allocated_pct REAL, plan_json TEXT, batch_id TEXT
);
CREATE TABLE IF NOT EXISTS plan_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, event_date TEXT, plan_id TEXT, code TEXT, name TEXT,
    event_type TEXT, price REAL, shares INTEGER, amount REAL, pnl REAL, message TEXT,
    payload_json TEXT, created_at TEXT, dedupe_key TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS paper_positions (
    plan_id TEXT PRIMARY KEY, code TEXT, name TEXT, status TEXT, state_json TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS paper_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT, trade_date TEXT, plan_id TEXT, code TEXT, name TEXT,
    side TEXT, reason TEXT, price REAL, shares INTEGER, amount REAL, fee REAL, pnl REAL, created_at TEXT
);
CREATE TABLE IF NOT EXISTS equity_curve (
    trade_date TEXT PRIMARY KEY, cash REAL, market_value REAL, equity REAL, total_return_pct REAL,
    realized_pnl REAL, unrealized_pnl REAL, open_positions INTEGER, created_at TEXT
);
CREATE TABLE IF NOT EXISTS account (
    id INTEGER PRIMARY KEY CHECK (id = 1), initial_capital REAL, cash REAL, realized_pnl REAL, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS tracker_runs (
    trade_date TEXT PRIMARY KEY, created_at TEXT, prices_count INTEGER, events_count INTEGER, report_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_date ON plan_events(event_date);
CREATE INDEX IF NOT EXISTS idx_plans_code ON trade_plans(code, status);
CREATE INDEX IF NOT EXISTS idx_trades_plan ON paper_trades(plan_id);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Storage:
    """SQLite 持久化仓库（线程安全，每次操作短连接 + WAL）。"""

    def __init__(self, db_path: str | Path, *, initial_capital: float | None = None, busy_timeout_ms: int = 5000):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.busy_timeout_ms = int(busy_timeout_ms)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), timeout=self.busy_timeout_ms / 1000.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
        self._conn.executescript(SCHEMA)
        # V2.5-Pro：兼容已有数据库，为选股运行与计划增加“生成批次”标识，避免同日重跑/跨日残留混入最新批次。
        for table, column in (("screen_runs", "batch_id"), ("trade_plans", "batch_id")):
            cols = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if column not in cols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_plans_batch ON trade_plans(batch_id, status)")
        self._conn.commit()
        self.initial_capital = initial_capital
        if initial_capital is not None:
            self.ensure_account(float(initial_capital))

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def _query(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    # ---------- 账户 ----------
    def ensure_account(self, initial_capital: float) -> dict[str, Any]:
        row = self._query("SELECT * FROM account WHERE id=1")
        if not row:
            self._execute("INSERT INTO account (id, initial_capital, cash, realized_pnl, updated_at) VALUES (1,?,?,?,?)",
                          (float(initial_capital), float(initial_capital), 0.0, _now()))
        return self.get_account()

    def get_account(self) -> dict[str, Any]:
        rows = self._query("SELECT * FROM account WHERE id=1")
        if not rows:
            raise RuntimeError("模拟账户尚未初始化：请先保存选股结果或调用 ensure_account")
        return rows[0]

    def update_account(self, cash: float, realized_pnl: float) -> None:
        self._execute("UPDATE account SET cash=?, realized_pnl=?, updated_at=? WHERE id=1", (float(cash), float(realized_pnl), _now()))

    def reset_account(self, initial_capital: float) -> None:
        """清空模拟追踪数据并重置账户（仅用于测试/演练，不删除选股与计划）。"""
        with self._lock:
            for table in ("paper_trades", "paper_positions", "equity_curve", "plan_events", "tracker_runs"):
                self._conn.execute(f"DELETE FROM {table}")
            self._conn.execute("DELETE FROM account")
            self._conn.commit()
        self.ensure_account(initial_capital)

    # ---------- 选股与计划 ----------
    def save_screen_run(self, run_date: str, candidates: list[dict[str, Any]], stats: dict[str, Any], *, batch_id: str | None = None) -> str:
        now = _now()
        batch = str(batch_id or stats.get("batch_id") or f"{run_date}@{self._now_key(now)}")
        with self._lock:
            self._conn.execute("DELETE FROM candidates WHERE run_date=?", (run_date,))
            for c in candidates:
                metrics = c.get("metrics") or {}
                self._conn.execute(
                    "INSERT OR REPLACE INTO candidates (run_date, code, name, rank, price, change_pct, score, rating, sector, reasons_json, metrics_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (run_date, c["code"], c["name"], c.get("rank"), c.get("price"), c.get("change_pct"), c.get("score"), c.get("rating"),
                     metrics.get("sector_name", ""), json.dumps(c.get("reasons") or [], ensure_ascii=False), json.dumps(metrics, ensure_ascii=False)),
                )
            self._conn.execute(
                "INSERT OR REPLACE INTO screen_runs (run_date, created_at, strategy, stats_json, regime_json, candidate_count, actionable_count, batch_id) VALUES (?,?,?,?,?,?,?,?)",
                (run_date, now, stats.get("strategy", ""), json.dumps(stats, ensure_ascii=False, default=str), json.dumps(stats.get("regime") or {}, ensure_ascii=False, default=str),
                 len(candidates), int(stats.get("actionable_count") or 0), batch),
            )
            self._conn.commit()
        return batch

    @staticmethod
    def _now_key(now: str) -> str:
        return "".join(ch for ch in now if ch.isdigit())[:20]

    def save_plans(self, run_date: str, plans: list[dict[str, Any]], *, batch_id: str | None = None) -> list[dict[str, Any]]:
        """保存交易计划；同一代码已有 watching/holding 活跃计划时不重复建计划（返回保留原计划的说明）。"""
        now = _now()
        saved: list[dict[str, Any]] = []
        with self._lock:
            explicit_batch = batch_id is not None
            if not batch_id:
                row = self._conn.execute("SELECT batch_id FROM screen_runs WHERE run_date=?", (run_date,)).fetchone()
                batch_id = row["batch_id"] if row and row["batch_id"] else None
            batch = str(batch_id or f"{run_date}@{self._now_key(now)}")
            for p in plans:
                active = self._conn.execute(
                    "SELECT plan_id, status, batch_id FROM trade_plans WHERE code=? AND status IN ('watching','active','holding') ORDER BY CASE status WHEN 'holding' THEN 0 ELSE 1 END, created_at DESC",
                    (p["code"],),
                ).fetchone()
                # V2.5-Pro 批次隔离：同一代码的旧批次 watching 计划不能阻止最新批次重建计划；
                # 只有真实持仓（holding）或同一批次重复保存才沿用原计划。
                if active is not None and (active["status"] == "holding" or not explicit_batch or active["batch_id"] == batch):
                    saved.append({"code": p["code"], "name": p["name"], "plan_id": active["plan_id"], "status": "existing"})
                    continue
                plan_id = f"{p['code']}@{p.get('trade_date') or run_date}"
                # 所有新计划都进入 watching 追踪池；是否允许模拟建仓由 actionable 标记与 PaperTrader 状态（watching/observing）决定
                status = "watching"
                self._conn.execute(
                    "INSERT OR REPLACE INTO trade_plans (plan_id, run_date, code, name, created_at, status, actionable, allocated_pct, plan_json, batch_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (plan_id, run_date, p["code"], p["name"], p.get("created_at") or now, status, int(bool(p.get("actionable"))),
                     float(p.get("allocated_position_pct") or 0.0), json.dumps(p, ensure_ascii=False), batch),
                )
                saved.append({"code": p["code"], "name": p["name"], "plan_id": plan_id, "status": status})
            self._conn.commit()
        return saved

    def get_active_plans(self) -> list[dict[str, Any]]:
        rows = self._query("SELECT plan_id, run_date, batch_id, status, plan_json FROM trade_plans WHERE status IN ('watching','holding') ORDER BY run_date, plan_id")
        out = []
        for r in rows:
            plan = json.loads(r["plan_json"])
            plan["plan_id"] = r["plan_id"]
            plan["status"] = r["status"]
            plan.setdefault("run_date", r.get("run_date"))
            plan.setdefault("batch_id", r.get("batch_id"))
            out.append(plan)
        return out

    def get_all_plans(self) -> list[dict[str, Any]]:
        rows = self._query("SELECT plan_id, status, plan_json FROM trade_plans ORDER BY created_at, plan_id")
        out = []
        for r in rows:
            plan = json.loads(r["plan_json"])
            plan["plan_id"] = r["plan_id"]
            plan["status"] = r["status"]
            out.append(plan)
        return out

    def set_plan_status(self, plan_id: str, status: str) -> None:
        self._execute("UPDATE trade_plans SET status=? WHERE plan_id=?", (status, plan_id))

    def expire_plans_before(self, latest_run_date: str | None, latest_batch_id: str | None = None) -> int:
        """V2.0 跨日计划隔离：把非最新交易日生成、仍未触发买入的旧计划标记为 expired。

        - 只处理 status IN ('watching','active') 且 paper_positions 未形成持仓（remaining_shares=0）的计划；
        - status='holding' 的已有持仓计划保留；closed 不动；无最新运行日时不处理；
        - 同步把对应 paper_positions 中未成交的 watching/observing 记录标为 expired，避免追踪池继续显示「待触发」。
        """
        if not latest_run_date:
            return 0
        with self._lock:
            if latest_batch_id:
                rows = self._conn.execute(
                    "SELECT plan_id, code FROM trade_plans WHERE status IN ('watching','active') AND (run_date<>? OR batch_id IS NULL OR batch_id<>?)",
                    (latest_run_date, latest_batch_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT plan_id, code FROM trade_plans WHERE status IN ('watching','active') AND run_date<>?", (latest_run_date,)
                ).fetchall()
            if not rows:
                return 0
            held_codes: set[str] = set()
            for r in self._conn.execute("SELECT code, state_json FROM paper_positions WHERE status='holding'").fetchall():
                try:
                    st = json.loads(r["state_json"] or "{}")
                except Exception:  # noqa: BLE001
                    st = {}
                if int(st.get("remaining_shares") or 0) > 0 or int(st.get("original_shares") or 0) > 0:
                    held_codes.add(r["code"])
            expired = 0
            for r in rows:
                if r["code"] in held_codes:
                    continue
                self._conn.execute("UPDATE trade_plans SET status='expired', actionable=0 WHERE plan_id=?", (r["plan_id"],))
                self._conn.execute(
                    "UPDATE paper_positions SET status='expired' WHERE plan_id=? AND status IN ('watching','observing') AND COALESCE(json_extract(state_json,'$.remaining_shares'),0)=0",
                    (r["plan_id"],),
                )
                expired += 1
            if expired:
                self._conn.commit()
            return expired

    def get_candidates(self, run_date: str | None = None) -> list[dict[str, Any]]:
        if run_date:
            rows = self._query("SELECT * FROM candidates WHERE run_date=? ORDER BY rank", (run_date,))
        else:
            rows = self._query("SELECT * FROM candidates ORDER BY run_date DESC, rank")
        for r in rows:
            r["reasons"] = json.loads(r.pop("reasons_json") or "[]")
            r["metrics"] = json.loads(r.pop("metrics_json") or "{}")
        return rows

    # ---------- 事件 / 持仓 / 成交 / 权益 ----------
    def add_event(self, event: dict[str, Any]) -> bool:
        """写入事件；dedupe_key 已存在则忽略并返回 False。"""
        try:
            self._execute(
                "INSERT INTO plan_events (event_date, plan_id, code, name, event_type, price, shares, amount, pnl, message, payload_json, created_at, dedupe_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (event["event_date"], event["plan_id"], event["code"], event["name"], event["event_type"], event.get("price"),
                 event.get("shares"), event.get("amount"), event.get("pnl"), event.get("message"), json.dumps(event.get("payload") or {}, ensure_ascii=False, default=str),
                 _now(), event["dedupe_key"]),
            )
            return True
        except sqlite3.IntegrityError:
            return False

    def get_events(self, event_date: str | None = None) -> list[dict[str, Any]]:
        if event_date:
            rows = self._query("SELECT * FROM plan_events WHERE event_date=? ORDER BY id", (event_date,))
        else:
            rows = self._query("SELECT * FROM plan_events ORDER BY event_date, id")
        for r in rows:
            r["payload"] = json.loads(r.pop("payload_json") or "{}")
        return rows

    def save_position(self, plan_id: str, state: dict[str, Any]) -> None:
        self._execute(
            "INSERT OR REPLACE INTO paper_positions (plan_id, code, name, status, state_json, updated_at) VALUES (?,?,?,?,?,?)",
            (plan_id, state["code"], state["name"], state["status"], json.dumps(state, ensure_ascii=False, default=str), _now()),
        )

    def get_positions(self, status: str | None = None) -> list[dict[str, Any]]:
        if status:
            rows = self._query("SELECT state_json FROM paper_positions WHERE status=? ORDER BY plan_id", (status,))
        else:
            rows = self._query("SELECT state_json FROM paper_positions ORDER BY plan_id")
        return [json.loads(r["state_json"]) for r in rows]

    def add_trade(self, trade: dict[str, Any]) -> None:
        self._execute(
            "INSERT INTO paper_trades (trade_date, plan_id, code, name, side, reason, price, shares, amount, fee, pnl, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (trade["trade_date"], trade["plan_id"], trade["code"], trade["name"], trade["side"], trade["reason"], trade["price"],
             trade["shares"], trade["amount"], trade["fee"], trade["pnl"], _now()),
        )

    def get_trades(self, plan_id: str | None = None) -> list[dict[str, Any]]:
        if plan_id:
            return self._query("SELECT * FROM paper_trades WHERE plan_id=? ORDER BY id", (plan_id,))
        return self._query("SELECT * FROM paper_trades ORDER BY id")

    def save_equity(self, point: dict[str, Any]) -> None:
        self._execute(
            "INSERT OR REPLACE INTO equity_curve (trade_date, cash, market_value, equity, total_return_pct, realized_pnl, unrealized_pnl, open_positions, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (point["trade_date"], point["cash"], point["market_value"], point["equity"], point["total_return_pct"],
             point["realized_pnl"], point["unrealized_pnl"], point["open_positions"], _now()),
        )

    def get_equity_curve(self) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM equity_curve ORDER BY trade_date")

    def save_tracker_run(self, trade_date: str, prices_count: int, events_count: int, report: dict[str, Any]) -> None:
        self._execute(
            "INSERT OR REPLACE INTO tracker_runs (trade_date, created_at, prices_count, events_count, report_json) VALUES (?,?,?,?,?)",
            (trade_date, _now(), prices_count, events_count, json.dumps(report, ensure_ascii=False, default=str)),
        )

    def get_tracker_runs(self) -> list[dict[str, Any]]:
        rows = self._query("SELECT * FROM tracker_runs ORDER BY trade_date")
        for r in rows:
            r["report"] = json.loads(r.pop("report_json") or "{}")
        return rows
