"""真实持仓台账（用户手工维护的真实账户记录）。

与「模拟账户 / PaperTrader」完全分开：
    - 这里记录的是用户真实持有的股票、成本、股数、可用现金；
    - 不做自动交易、不扣减现金、不生成模拟成交；
    - 数据保存在项目 data/portfolio/real_portfolio.json，写入采用临时文件 + 原子替换。

首次使用时若本地还没有该文件，会从 dsh-stock-tracker 的真实台账
（~/.dsh/stock-tracker/ledger.json）导入已有持仓作为初始数据（只读，不改动原文件）。
"""

from __future__ import annotations

import json
import math
import os
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

CODE_RE = re.compile(r"^\d{6}$")
VERSION = 1
MAX_PRICE = 1e7
MAX_SHARES = 1_000_000_000
MAX_CASH = 1e12
MAX_NOTE = 200
MAX_NAME = 40


class PortfolioError(ValueError):
    """用户输入校验失败（message 可直接展示给用户）。"""


# ---------------------------------------------------------------- helpers
def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _round(v: float, digits: int = 2) -> float:
    return round(float(v), digits)


def _finite(v: Any) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n):
        return None
    return n


def normalize_code(value: Any) -> str:
    code = str(value if value is not None else "").strip()
    if not CODE_RE.match(code):
        raise PortfolioError(f"股票代码必须是 6 位数字，收到: {value!r}")
    return code


def parse_price(value: Any, label: str) -> float:
    n = _finite(value)
    if n is None:
        raise PortfolioError(f"{label}必须是数字")
    if n <= 0:
        raise PortfolioError(f"{label}必须大于 0")
    if n > MAX_PRICE:
        raise PortfolioError(f"{label}超出合理范围（>{MAX_PRICE:g}）")
    return _round(n, 4)


def parse_optional_price(value: Any, label: str) -> float | None:
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    return parse_price(value, label)


def parse_shares(value: Any) -> int:
    if isinstance(value, bool) or value is None or (isinstance(value, str) and value.strip() == ""):
        raise PortfolioError("股数必须是正整数")
    n = _finite(value)
    if n is None or not n.is_integer():
        raise PortfolioError("股数必须是正整数")
    shares = int(n)
    if shares <= 0:
        raise PortfolioError("股数必须大于 0")
    if shares > MAX_SHARES:
        raise PortfolioError("股数超出合理范围")
    return shares


def parse_name(value: Any) -> str:
    if value is None:
        return ""
    text = re.sub(r"\s+", " ", str(value)).strip()
    if len(text) > MAX_NAME:
        raise PortfolioError(f"名称过长（最多 {MAX_NAME} 个字符）")
    return text


def parse_note(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if len(text) > MAX_NOTE:
        raise PortfolioError(f"备注过长（最多 {MAX_NOTE} 个字符）")
    return text


def _empty() -> dict[str, Any]:
    return {"version": VERSION, "updated_at": None, "cash": 0.0, "cash_set": False, "positions": []}


def _sanitize_position(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    code = str(raw.get("code") or "").strip()
    if not CODE_RE.match(code):
        return None
    shares = _finite(raw.get("shares"))
    cost = _finite(raw.get("cost_price"))
    if shares is None or cost is None or shares <= 0 or not float(shares).is_integer() or cost <= 0:
        return None
    last = _finite(raw.get("last_price"))
    if last is None or last <= 0:
        last = cost

    def opt(key: str) -> float | None:
        v = _finite(raw.get(key))
        return _round(v, 4) if v is not None and v > 0 else None

    return {
        "id": str(raw.get("id") or f"rp_{code}"),
        "code": code,
        "name": str(raw.get("name") or ""),
        "shares": int(shares),
        "cost_price": _round(cost, 4),
        "last_price": _round(last, 4),
        "last_price_at": raw.get("last_price_at") or "",
        "last_price_source": raw.get("last_price_source") or "",
        "stop_loss": opt("stop_loss"),
        "take_profit": opt("take_profit"),
        "note": str(raw.get("note") or ""),
        "source": str(raw.get("source") or "manual"),
        "plan_id": raw.get("plan_id") or None,
        "opened_at": raw.get("opened_at") or "",
        "updated_at": raw.get("updated_at") or "",
    }


def _sanitize(raw: Any) -> dict[str, Any]:
    state = _empty()
    if not isinstance(raw, dict):
        return state
    cash = _finite(raw.get("cash"))
    state["cash"] = _round(cash, 2) if cash is not None and cash >= 0 else 0.0
    state["cash_set"] = bool(raw.get("cash_set"))
    state["updated_at"] = raw.get("updated_at") if isinstance(raw.get("updated_at"), str) else None
    seen: set[str] = set()
    for row in raw.get("positions") or []:
        pos = _sanitize_position(row)
        if pos is None or pos["code"] in seen:
            continue
        seen.add(pos["code"])
        state["positions"].append(pos)
    return state


# ------------------------------------------------------------ legacy import
def _legacy_ledger_path() -> Path:
    return Path(os.environ.get("DSH_STOCK_TRACKER_LEDGER") or str(Path.home() / ".dsh" / "stock-tracker" / "ledger.json"))


def import_legacy_positions() -> list[dict[str, Any]]:
    """从 dsh-stock-tracker 的真实台账导入持仓（只读）；任何异常都视为无数据。"""
    try:
        raw = json.loads(_legacy_ledger_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    out: list[dict[str, Any]] = []
    for p in raw.get("positions") or []:
        if not isinstance(p, dict):
            continue
        code = str(p.get("code") or "").strip().zfill(6)
        price = _finite(p.get("price"))
        qty = _finite(p.get("quantity"))
        if not CODE_RE.match(code) or price is None or price <= 0 or qty is None or qty <= 0 or not qty.is_integer():
            continue
        last = _finite(p.get("last_price"))
        if last is None or last <= 0:
            last = price
        ts = p.get("updated_at") or p.get("opened_at") or _now()
        out.append({
            "id": f"rp_{code}", "code": code, "name": str(p.get("name") or ""), "shares": int(qty),
            "cost_price": _round(price, 4), "last_price": _round(last, 4), "last_price_at": str(p.get("updated_at") or ""),
            "last_price_source": "stock_tracker", "stop_loss": None, "take_profit": None, "note": "",
            "source": "stock_tracker", "plan_id": None, "opened_at": str(p.get("opened_at") or ts), "updated_at": str(ts),
        })
    return out


# ---------------------------------------------------------------- persistence
def load_state(path: Path) -> tuple[dict[str, Any], bool]:
    """读取台账；文件不存在时返回从旧真实台账导入的初始状态（不落盘）。"""
    p = Path(path)
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise PortfolioError(f"真实持仓台账损坏，无法解析：{p}（{exc}）") from exc
        return _sanitize(raw), False
    imported = import_legacy_positions()
    state = _empty()
    if imported:
        state["positions"] = imported
    return state, bool(imported)


def save_state(path: Path, state: dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------- view
def _position_view(pos: dict[str, Any], total_assets: float) -> dict[str, Any]:
    shares = int(pos["shares"])
    cost = float(pos["cost_price"])
    last = float(pos["last_price"] or cost)
    cost_value = _round(cost * shares, 2)
    mv = _round(last * shares, 2)
    pnl = _round(mv - cost_value, 2)
    pnl_pct = _round((last / cost - 1.0) * 100.0, 2) if cost > 0 else 0.0
    return {
        **pos,
        "cost_value": cost_value,
        "market_value": mv,
        "pnl": pnl,
        "pnl_pct": pnl_pct,
        "weight_pct": _round(mv / total_assets * 100.0, 2) if total_assets > 0 else 0.0,
        "stop_dist_pct": _round((last - pos["stop_loss"]) / last * 100.0, 2) if pos.get("stop_loss") and last > 0 else None,
        "take_dist_pct": _round((pos["take_profit"] - last) / last * 100.0, 2) if pos.get("take_profit") and last > 0 else None,
    }


def view_state(state: dict[str, Any], path: Path | None = None, *, imported: bool = False) -> dict[str, Any]:
    cash = _round(float(state.get("cash") or 0.0), 2)
    positions = list(state.get("positions") or [])
    cost_value = _round(sum(float(p["cost_price"]) * int(p["shares"]) for p in positions), 2)
    mv = _round(sum(float(p["last_price"] or p["cost_price"]) * int(p["shares"]) for p in positions), 2)
    pnl = _round(mv - cost_value, 2)
    total_assets = _round(cash + mv, 2)
    rows = [_position_view(p, total_assets) for p in positions]
    return {
        "source": "local_file",
        "path": str(path) if path is not None else "",
        "updated_at": state.get("updated_at"),
        "imported": bool(imported),
        "cash": cash,
        "cash_set": bool(state.get("cash_set")),
        "position_count": len(rows),
        "cost_value": cost_value,
        "market_value": mv,
        "pnl": pnl,
        "pnl_pct": _round(pnl / cost_value * 100.0, 2) if cost_value > 0 else 0.0,
        "total_assets": total_assets,
        "position_pct": _round(mv / total_assets * 100.0, 2) if total_assets > 0 else 0.0,
        "positions": rows,
    }


# ---------------------------------------------------------------- mutations
def _find(state: dict[str, Any], *, id: Any = None, code: Any = None) -> int:
    positions = state["positions"]
    if id not in (None, ""):
        key = str(id)
        for i, p in enumerate(positions):
            if p["id"] == key:
                return i
    if code not in (None, ""):
        c = str(code).strip().zfill(6)
        for i, p in enumerate(positions):
            if p["code"] == c:
                return i
    raise PortfolioError(f"真实持仓里没有这只股票（{code or id or '未指定'}）")


def add_position(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    payload = payload or {}
    code = normalize_code(payload.get("code"))
    shares = parse_shares(payload.get("shares"))
    cost = parse_price(payload.get("cost_price"), "成本价")
    stop = parse_optional_price(payload.get("stop_loss"), "止损价")
    take = parse_optional_price(payload.get("take_profit"), "止盈价")
    name = parse_name(payload.get("name"))
    note = parse_note(payload.get("note"))
    source = str(payload.get("source") or "manual").strip()[:40] or "manual"
    plan_id = str(payload.get("plan_id") or "").strip() or None
    state, _ = load_state(path)
    ts = _now()
    merged = False
    existing = next((p for p in state["positions"] if p["code"] == code), None)
    if existing is not None:
        old_shares = int(existing["shares"])
        total = old_shares + shares
        existing["cost_price"] = _round((float(existing["cost_price"]) * old_shares + cost * shares) / total, 4)
        existing["shares"] = total
        if name:
            existing["name"] = name
        if stop is not None:
            existing["stop_loss"] = stop
        if take is not None:
            existing["take_profit"] = take
        if note:
            existing["note"] = note
        existing["updated_at"] = ts
        merged = True
        position = existing
    else:
        position = {
            "id": f"rp_{code}", "code": code, "name": name or code, "shares": shares, "cost_price": cost,
            "last_price": cost, "last_price_at": "", "last_price_source": "cost",
            "stop_loss": stop, "take_profit": take, "note": note, "source": source, "plan_id": plan_id,
            "opened_at": ts, "updated_at": ts,
        }
        state["positions"].append(position)
    state["updated_at"] = ts
    save_state(path, state)
    view = view_state(state, path)
    return {"ok": True, "merged": merged, "position": next(p for p in view["positions"] if p["code"] == code), "portfolio": view}


def update_position(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    payload = payload or {}
    state, _ = load_state(path)
    idx = _find(state, id=payload.get("id"), code=payload.get("code"))
    pos = state["positions"][idx]
    if "shares" in payload and payload.get("shares") not in (None, ""):
        pos["shares"] = parse_shares(payload.get("shares"))
    if "cost_price" in payload and payload.get("cost_price") not in (None, ""):
        pos["cost_price"] = parse_price(payload.get("cost_price"), "成本价")
    if "stop_loss" in payload:
        pos["stop_loss"] = parse_optional_price(payload.get("stop_loss"), "止损价")
    if "take_profit" in payload:
        pos["take_profit"] = parse_optional_price(payload.get("take_profit"), "止盈价")
    if "note" in payload:
        pos["note"] = parse_note(payload.get("note"))
    if "name" in payload and payload.get("name") not in (None, ""):
        pos["name"] = parse_name(payload.get("name"))
    ts = _now()
    pos["updated_at"] = ts
    state["updated_at"] = ts
    save_state(path, state)
    view = view_state(state, path)
    return {"ok": True, "position": next(p for p in view["positions"] if p["id"] == pos["id"]), "portfolio": view}


def remove_position(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    payload = payload or {}
    state, _ = load_state(path)
    idx = _find(state, id=payload.get("id"), code=payload.get("code"))
    removed = state["positions"].pop(idx)
    state["updated_at"] = _now()
    save_state(path, state)
    return {"ok": True, "removed": removed["code"], "portfolio": view_state(state, path)}


def set_cash(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    payload = payload or {}
    amount = _finite(payload.get("cash"))
    if amount is None:
        raise PortfolioError("现金必须是数字")
    if amount < 0:
        raise PortfolioError("现金不能为负数")
    if amount > MAX_CASH:
        raise PortfolioError("现金金额超出合理范围")
    state, _ = load_state(path)
    state["cash"] = _round(amount, 2)
    state["cash_set"] = True
    state["updated_at"] = _now()
    save_state(path, state)
    return {"ok": True, "portfolio": view_state(state, path)}


def apply_quotes(path: Path, quotes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    state, imported = load_state(path)
    if not state["positions"]:
        return {"ok": True, "updated": [], "failed": [], "portfolio": view_state(state, path, imported=imported)}
    ts = _now()
    updated: list[str] = []
    failed: list[str] = []
    changed = False
    for pos in state["positions"]:
        q = quotes.get(pos["code"]) or {}
        px = _finite(q.get("price"))
        if px is None or px <= 0:
            failed.append(pos["code"])
            continue
        pos["last_price"] = _round(px, 4)
        pos["last_price_at"] = str(q.get("time") or ts)
        pos["last_price_source"] = str(q.get("source") or "quote")
        qname = parse_name(q.get("name"))
        if qname and (not pos.get("name") or pos["name"] == pos["code"]):
            pos["name"] = qname
        pos["updated_at"] = ts
        updated.append(pos["code"])
        changed = True
    if changed or imported:
        state["updated_at"] = ts
        save_state(path, state)
    return {"ok": True, "updated": updated, "failed": failed, "portfolio": view_state(state, path)}
