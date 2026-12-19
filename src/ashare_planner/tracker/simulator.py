"""模拟交易执行器：按交易计划分批建仓、止损、分批止盈、移动止盈，并记录成交与收益（第四步实现）。

规则（全部基于“收盘价”信号，收盘后运行）：
    - 观察中（watching/observing）：收盘价 >= 触发价且 <= 追高区间上沿 -> 买入第一批（以及价格已达到的后续批次）；
      收盘价 > 追高上沿 -> 不追高，记录“跳过买入”提示，继续观察。
    - 持仓中（holding）：
        1) 收盘价 <= 硬止损价 -> 全部止损离场（跳空低开按收盘价成交，否则按止损价）；
        2) 浮盈达到 activate_after_gain_pct 后启动移动止盈：回撤 trail_distance_pct（浮盈更高时收紧为 tighten_distance_pct）全部离场；
        3) 收盘价跌破 MA20 关键支撑 -> 无条件离场（止损警报·跌破MA20）；
        4) 收盘价 >= 止盈目标价 -> 按计划减仓比例卖出该批股数；全部卖完则清仓。
    - 费用：佣金（双边，最低 5 元）+ 过户费（双边）+ 印花税（仅卖出）+ 滑点（买入价上浮、卖出价下调）。
    - 胜率：以“已清仓计划”为单位，净已实现盈亏 > 0 记为盈利。
"""

from __future__ import annotations

import math
from typing import Any

from ashare_planner.storage.db import Storage


def _floor_lot(shares: float, lot: int = 100) -> int:
    if shares <= 0:
        return 0
    return int(math.floor(shares / lot + 1e-9)) * lot


class PaperTrader:
    """模拟账户与持仓状态机。"""

    def __init__(self, config: dict[str, Any], storage: Storage):
        self.config = config
        self.storage = storage
        sim = config.get("tracker", {}).get("simulation", {})
        self.enabled = bool(sim.get("enabled", True))
        self.initial_capital = float(sim.get("initial_capital", 100000.0))
        self.commission_rate = float(sim.get("commission_rate", 0.00025))
        self.min_commission = float(sim.get("min_commission_yuan", 5.0))
        self.stamp_duty_rate = float(sim.get("stamp_duty_rate", 0.0005))
        self.transfer_fee_rate = float(sim.get("transfer_fee_rate", 0.00001))
        self.slippage = float(sim.get("slippage_bps", 5.0)) / 10000.0
        self.lot = int(config.get("trade_planner", {}).get("entry", {}).get("lot_size", 100) or 100)
        storage.ensure_account(self.initial_capital)

    # ---------- 费用 ----------
    def fee(self, side: str, amount: float) -> float:
        commission = max(self.min_commission, amount * self.commission_rate)
        transfer = amount * self.transfer_fee_rate
        stamp = amount * self.stamp_duty_rate if side == "sell" else 0.0
        return round(commission + transfer + stamp, 2)

    # ---------- 初始化计划状态 ----------
    def init_state(self, plan: dict[str, Any]) -> dict[str, Any]:
        batches = []
        for b in plan.get("entry_batches", []):
            batches.append({"batch": b["batch"], "price": float(b["price"]), "shares": int(b.get("shares") or 0),
                            "ratio": float(b.get("ratio") or 0.0),
                            # 每批独立的前置条件（仅 v2 计划提供）：breakout=首批触发；pullback=需先有底仓且回踩；second_breakout=需先有底仓且创新高。
                            # 旧版计划没有 requires 字段：保持旧行为（观察态只触发首批，持仓态价格达到批次价且未超追高上限即加仓）。
                            "requires": b.get("requires"),
                            "filled": False, "filled_date": None})
        original_shares = sum(b["shares"] for b in batches)
        targets = []
        for t in plan.get("take_profit_targets", []):
            targets.append({"batch": t["batch"], "price": float(t["price"]), "reduce_ratio": float(t["reduce_ratio"]),
                            "gain_pct": float(t.get("gain_pct", 0.0)),
                            "shares": _floor_lot(original_shares * float(t["reduce_ratio"]), self.lot), "filled": False, "filled_date": None})
        metrics = plan.get("metrics") or {}
        return {
            "plan_id": plan["plan_id"], "code": plan["code"], "name": plan["name"],
            "atr_pct": metrics.get("atr_pct"),
            "status": "watching" if plan.get("actionable") else "observing",
            "entry_trigger_price": float(plan["entry_trigger_price"]), "entry_range_high": float(plan["entry_range_high"]),
            "stop_loss_price": float(plan["stop_loss_price"]), "ma20": metrics.get("ma20"),
            "use_ma20_break": True,
            "original_shares": original_shares, "remaining_shares": 0, "avg_cost": 0.0, "total_cost": 0.0,
            "realized_pnl": 0.0, "peak_close": None, "last_price": float(plan.get("current_price") or plan["entry_trigger_price"]),
            "batches": batches, "targets": targets, "trailing": plan.get("trailing_stop") or {},
            "allocated_pct": float(plan.get("allocated_position_pct") or 0.0), "trade_date": plan.get("trade_date"),
            "opened_date": None, "closed_date": None, "notes": [],
        }

    # ---------- 手动录入模拟持仓 ----------
    def add_manual_position(self, code: str, name: str, shares: int, cost_price: float, *, trade_date: str | None = None,
                            last_price: float | None = None, stop_loss: float | None = None, take_profit: float | None = None,
                            note: str = "") -> dict[str, Any]:
        """手动新增/加仓一只模拟持仓（按成本价×股数从模拟现金扣款，含佣金/过户费，买入不收印花税）。

        - 同一代码已有 holding 状态持仓时：合并加仓（加权平均成本、累加股数），不再新开一条；
        - 手动持仓无交易计划：状态为 holding，止损/止盈由用户输入或按默认规则给出（成本价 -5% / +8%），
          盘后追踪时按这些价位判断【触发止损警报】/【触发止盈】并模拟卖出；
        - 返回写入后的持仓状态。
        """
        from datetime import datetime

        code = str(code).strip().zfill(6)
        name = (name or "").strip() or code
        shares = int(shares)
        cost_price = float(cost_price)
        if shares <= 0 or shares % 100 != 0:
            raise ValueError("股数必须为正整数且为 100 股的整数倍")
        if cost_price <= 0:
            raise ValueError("成本价必须大于 0")
        date = trade_date or datetime.now().strftime("%Y-%m-%d")
        account = self.storage.get_account()
        amount = shares * cost_price
        fee = self.fee("buy", amount)
        total_cost = amount + fee
        if total_cost > account["cash"] + 1e-6:
            raise ValueError(f"模拟现金不足：需 {total_cost:,.2f} 元（含费用 {fee:.2f}），可用 {account['cash']:,.2f} 元")
        positions = {p["plan_id"]: p for p in self.storage.get_positions()}
        existing = next((p for p in positions.values() if p["code"] == code and p["status"] == "holding"), None)
        stop = float(stop_loss) if stop_loss not in (None, "") else round(cost_price * (1.0 + float(self.config.get("trade_planner", {}).get("stop_loss", {}).get("hard_stop_pct", -5.0)) / 100.0), 2)
        target = float(take_profit) if take_profit not in (None, "") else round(cost_price * 1.08, 2)
        if stop >= cost_price:
            raise ValueError("止损价必须低于成本价")
        if target <= cost_price:
            raise ValueError("止盈价必须高于成本价")
        if existing is not None:
            old_shares = int(existing["remaining_shares"])
            new_shares = old_shares + shares
            existing["avg_cost"] = round((existing["total_cost"] + total_cost) / new_shares, 4)
            existing["total_cost"] = round(existing["total_cost"] + total_cost, 2)
            existing["remaining_shares"] = new_shares
            existing["original_shares"] = int(existing.get("original_shares") or 0) + shares
            existing["stop_loss_price"] = round(min(float(existing.get("stop_loss_price") or stop), stop), 2) if existing.get("manual") else existing.get("stop_loss_price")
            if existing.get("manual"):
                existing["stop_loss_price"] = stop
                existing["targets"] = [{"batch": 1, "price": target, "reduce_ratio": 1.0, "gain_pct": round((target / cost_price - 1.0) * 100.0, 2), "shares": new_shares, "filled": False, "filled_date": None}]
            existing["notes"] = list(existing.get("notes") or []) + [f"{date} 手动加仓 {shares} 股 @ {cost_price:.2f}（费用 {fee:.2f}）" + (f"：{note}" if note else "")]
            state = existing
        else:
            plan_id = f"MANUAL-{code}-{datetime.now().strftime('%Y%m%d%H%M%S%f')[:-3]}"
            state = {
                "plan_id": plan_id, "code": code, "name": name, "status": "holding", "manual": True,
                "entry_trigger_price": cost_price, "entry_range_high": cost_price, "stop_loss_price": round(stop, 2), "ma20": None,
                "use_ma20_break": False, "original_shares": shares, "remaining_shares": shares,
                "avg_cost": round(total_cost / shares, 4), "total_cost": round(total_cost, 2), "realized_pnl": 0.0,
                "peak_close": cost_price, "last_price": float(last_price) if last_price not in (None, "") else cost_price,
                "batches": [{"batch": 1, "price": cost_price, "shares": shares, "filled": True, "filled_date": date}],
                "targets": [{"batch": 1, "price": round(target, 2), "reduce_ratio": 1.0, "gain_pct": round((target / cost_price - 1.0) * 100.0, 2), "shares": shares, "filled": False, "filled_date": None}],
                "trailing": dict(self.config.get("trade_planner", {}).get("stop_loss", {}).get("trailing_stop", {}) or {}),
                "allocated_pct": 0.0, "trade_date": date, "opened_date": date, "closed_date": None,
                "notes": [f"{date} 手动录入持仓 {shares} 股 @ {cost_price:.2f}（费用 {fee:.2f}）" + (f"：{note}" if note else "")],
            }
        import time as _time

        state["price_ts"] = _time.time()
        state["price_source"] = "录入时"
        state["price_updated_at"] = datetime.now().isoformat(timespec="seconds")
        self.storage.update_account(account["cash"] - total_cost, account["realized_pnl"])
        self.storage.add_trade({"trade_date": date, "plan_id": state["plan_id"], "code": code, "name": name, "side": "buy",
                                "reason": "手动录入持仓" + (f"：{note}" if note else ""), "price": round(cost_price, 3), "shares": shares,
                                "amount": round(amount, 2), "fee": fee, "pnl": 0.0})
        self.storage.save_position(state["plan_id"], state)
        # 记一条当日权益快照，保证首页/曲线立即反映新持仓
        self.snapshot_equity(date, {code: float(state["last_price"])})
        return state

    def remove_manual_position(self, plan_id: str) -> bool:
        """删除一条手动录入的持仓（仅 manual=True；按最新价退回现金，不写卖出成交）。"""
        state = self.storage._query("SELECT state_json FROM paper_positions WHERE plan_id=?", (plan_id,))
        if not state:
            return False
        import json as _json

        st = _json.loads(state[0]["state_json"])
        if not st.get("manual"):
            return False
        account = self.storage.get_account()
        refund = float(st.get("last_price") or st.get("avg_cost") or 0.0) * int(st.get("remaining_shares") or 0)
        self.storage.update_account(account["cash"] + refund, account["realized_pnl"])
        self.storage._execute("DELETE FROM paper_positions WHERE plan_id=?", (plan_id,))
        self.storage._execute("DELETE FROM paper_trades WHERE plan_id=?", (plan_id,))
        return True

    def get_state(self, plan: dict[str, Any]) -> dict[str, Any]:
        rows = self.storage._query("SELECT state_json FROM paper_positions WHERE plan_id=?", (plan["plan_id"],))
        if rows:
            import json

            return json.loads(rows[0]["state_json"])
        state = self.init_state(plan)
        self.storage.save_position(plan["plan_id"], state)
        return state

    # ---------- 买卖执行 ----------
    def _buy(self, state: dict[str, Any], price: float, shares: int, reason: str, trade_date: str, batch: int | None = None) -> dict[str, Any] | None:
        if shares <= 0:
            return None
        account = self.storage.get_account()
        fill_price = round(price * (1.0 + self.slippage), 3)
        amount = fill_price * shares
        fee = self.fee("buy", amount)
        cost = amount + fee
        if cost > account["cash"] + 1e-6:
            # 资金不足：按可用资金向下取整到整手
            affordable = _floor_lot((account["cash"] - self.min_commission) / (fill_price * (1 + self.commission_rate + self.transfer_fee_rate)), self.lot)
            if affordable <= 0:
                state["notes"].append(f"{trade_date} 买入 {state['code']} 资金不足，跳过（需 {cost:.2f}，可用 {account['cash']:.2f}）")
                return None
            shares = min(shares, affordable)
            amount = fill_price * shares
            fee = self.fee("buy", amount)
            cost = amount + fee
        old_shares = state["remaining_shares"]
        new_shares = old_shares + shares
        state["avg_cost"] = round((state["total_cost"] + cost) / new_shares, 4)
        state["total_cost"] = round(state["total_cost"] + cost, 2)
        state["remaining_shares"] = new_shares
        state["status"] = "holding"
        state["opened_date"] = state["opened_date"] or trade_date
        state["last_price"] = price
        state["last_fill_date"] = trade_date
        if state["peak_close"] is None or price > state["peak_close"]:
            state["peak_close"] = price
        if batch is not None:
            for b in state["batches"]:
                if b["batch"] == batch:
                    b["filled"] = True
                    b["filled_date"] = trade_date
                    b["filled_shares"] = shares
                    b["filled_price"] = fill_price
        self.storage.update_account(account["cash"] - cost, account["realized_pnl"])
        trade = {"trade_date": trade_date, "plan_id": state["plan_id"], "code": state["code"], "name": state["name"],
                 "side": "buy", "reason": reason, "price": fill_price, "shares": shares, "amount": round(amount, 2), "fee": fee, "pnl": 0.0}
        self.storage.add_trade(trade)
        return trade

    def _sell(self, state: dict[str, Any], price: float, shares: int, reason: str, trade_date: str) -> dict[str, Any] | None:
        shares = min(shares, state["remaining_shares"])
        if shares <= 0:
            return None
        account = self.storage.get_account()
        fill_price = round(price * (1.0 - self.slippage), 3)
        amount = fill_price * shares
        fee = self.fee("sell", amount)
        net = amount - fee
        cost_basis = state["avg_cost"] * shares
        pnl = net - cost_basis
        state["remaining_shares"] -= shares
        state["total_cost"] = round(max(0.0, state["total_cost"] - cost_basis), 2)
        state["realized_pnl"] = round(state["realized_pnl"] + pnl, 2)
        if state["remaining_shares"] <= 0:
            state["remaining_shares"] = 0
            state["total_cost"] = 0.0
            state["avg_cost"] = 0.0
            state["status"] = "closed"
            state["closed_date"] = trade_date
        self.storage.update_account(account["cash"] + net, account["realized_pnl"] + pnl)
        trade = {"trade_date": trade_date, "plan_id": state["plan_id"], "code": state["code"], "name": state["name"],
                 "side": "sell", "reason": reason, "price": fill_price, "shares": shares, "amount": round(amount, 2), "fee": fee, "pnl": round(pnl, 2)}
        self.storage.add_trade(trade)
        return trade

    # ---------- 每日处理 ----------
    def _adaptive_trailing_distance(self, state: dict[str, Any], atr_pct: float | None, gain_pct: float) -> float:
        """V2.2 ATR 自适应移动止盈回撤比例（%）：clamp(1.2×atr_pct, 0.04, 0.08)。
        浮盈 ≥ tighten_after_gain_pct 时收紧（adaptive 模式下收紧到 max(3, dd−1.5)）；无 atr_pct 时退回配置的固定值。
        """
        tr = state.get("trailing") or {}
        base_dist = float(tr.get("trail_distance_pct", 5.0))
        tighten = float(tr.get("tighten_after_gain_pct", 15.0))
        tight_dist = float(tr.get("tighten_distance_pct", 3.0))
        if tr.get("adaptive_atr") and atr_pct is not None and float(atr_pct) > 0:
            dd = max(0.04, min(0.08, 1.2 * float(atr_pct) / 100.0)) * 100.0
            if gain_pct >= tighten:
                return max(3.0, dd - 1.5)
            return dd
        if gain_pct >= tighten:
            return tight_dist
        return base_dist

    def process(self, plan: dict[str, Any], price: float, trade_date: str, *, ma20: float | None = None,
                quote: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """处理一只股票当日的收盘价，返回事件列表（每条含 event_type/level/message 等）。

        幂等：同一 plan 同一 trade_date 已处理过则直接返回空列表。
        quote（V2.2，可选）：当日行情明细 {open, high, low, prev_close, change_pct, ...}；
            用于「隔夜高开过滤」：次日集合竞价/开盘涨幅 > 2.5% 时自动作废原 breakout 追高触发价，转为观察。
        """
        state = self.get_state(plan)
        events: list[dict[str, Any]] = []
        if state["status"] in ("closed",):
            return events
        last_processed = state.get("last_processed_date")
        if last_processed and trade_date <= last_processed:
            return events
        # 记录昨收峰值，用于判断今日是否创“持仓以来新高”（避免当日峰值更新后自己比自己）。
        state["prev_peak_close"] = state.get("peak_close")
        if price is None or price <= 0 or (isinstance(price, float) and math.isnan(price)):
            return events
        import time as _time
        from datetime import datetime as _dt

        state["last_price"] = float(price)
        state["price_ts"] = _time.time()
        state["price_updated_at"] = _dt.now().isoformat(timespec="seconds")
        state["price_source"] = "盘后追踪"
        if ma20 is not None:
            state["ma20"] = float(ma20)
        trigger = state["entry_trigger_price"]
        upper = state["entry_range_high"]
        stop = state["stop_loss_price"]

        def emit(event_type: str, level: str, message: str, **extra: Any) -> None:
            dedupe = f"{state['plan_id']}|{trade_date}|{event_type}"
            if extra.get("batch") is not None:
                dedupe += f"|b{extra['batch']}"
            ev = {"event_date": trade_date, "plan_id": state["plan_id"], "code": state["code"], "name": state["name"],
                  "event_type": event_type, "level": level, "price": float(price), "message": message,
                  "dedupe_key": dedupe, "payload": {}}
            ev.update(extra)
            events.append(ev)

        # ---- 手动录入的持仓（无交易计划）：只做 止损 / 移动止盈 / 止盈 检查，不做加仓 ----
        if state.get("manual") and state["status"] == "holding":
            close_based_avg = state["total_cost"] / max(state["remaining_shares"], 1)
            gain_pct = (price / close_based_avg - 1.0) * 100.0 if close_based_avg > 0 else 0.0
            if state["peak_close"] is None or price > state["peak_close"]:
                state["peak_close"] = float(price)
            exited = False
            if price <= stop:
                reason = f"触发止损警报：收盘 {price:.2f} <= 止损价 {stop:.2f}"
                trade = self._sell(state, price, state["remaining_shares"], reason, trade_date)
                if trade:
                    emit("stop_loss", "danger", f"触发止损警报：{state['name']} 收盘 {price:.2f} 跌破止损价 {stop:.2f}，全部清仓 {trade['shares']} 股 @ {trade['price']:.3f}，实现盈亏 {trade['pnl']:+.2f} 元",
                         shares=trade["shares"], amount=trade["amount"], pnl=trade["pnl"], reason=reason)
                exited = True
            if not exited:
                target = float(state["targets"][0]["price"]) if state.get("targets") else None
                if target is not None and price >= target:
                    reason = f"触发止盈：收盘 {price:.2f} >= 止盈价 {target:.2f}"
                    trade = self._sell(state, target, state["remaining_shares"], reason, trade_date)
                    if trade:
                        state["targets"][0]["filled"] = True
                        state["targets"][0]["filled_date"] = trade_date
                        emit("take_profit", "success", f"触发止盈：{state['name']} 达到止盈价 {target:.2f}（收盘 {price:.2f}），清仓 {trade['shares']} 股 @ {trade['price']:.3f}，实现盈亏 {trade['pnl']:+.2f} 元",
                             shares=trade["shares"], amount=trade["amount"], pnl=trade["pnl"], reason=reason)
                    exited = True
            if not exited and state["trailing"].get("enabled", True) and gain_pct >= float(state["trailing"].get("activate_after_gain_pct", 8.0)):
                peak = float(state["peak_close"])
                peak_gain = (peak / close_based_avg - 1.0) * 100.0 if close_based_avg > 0 else 0.0
                trail_dist = self._adaptive_trailing_distance(state, state.get("atr_pct"), gain_pct)
                trail_line = round(peak * (1.0 - trail_dist / 100.0), 2)
                state["trailing_line"] = trail_line
                if price <= trail_line:
                    reason = f"触发止盈：移动止盈回撤（最高 {peak:.2f} 回撤 {trail_dist:g}% 至 {trail_line:.2f}）"
                    trade = self._sell(state, price, state["remaining_shares"], reason, trade_date)
                    if trade:
                        emit("take_profit", "success", f"触发止盈（移动止盈）：{state['name']} 最高 {peak:.2f} 回撤至 {price:.2f}，清仓 {trade['shares']} 股 @ {trade['price']:.3f}，实现盈亏 {trade['pnl']:+.2f} 元",
                             shares=trade["shares"], amount=trade["amount"], pnl=trade["pnl"], reason=reason)
                    exited = True
            if state["status"] == "holding":
                emit("hold", "info", f"持仓中（手动）：收盘 {price:.2f}，浮盈 {gain_pct:+.2f}%，止损线 {stop:.2f}" + (f"，移动止盈线 {state.get('trailing_line', '-')}" if state.get("trailing_line") else ""))
            state["last_processed_date"] = trade_date
            self.storage.save_position(state["plan_id"], state)
            if state["status"] == "closed":
                self.storage.set_plan_status(state["plan_id"], "closed")
            return events

        # ---- 观察档（未分配仓位，不模拟建仓）----
        if state["status"] == "observing":
            if price >= trigger:
                emit("watch", "info", f"观察档（未分配仓位，不模拟建仓）：已触及参考触发价 {trigger:.2f}")
            else:
                emit("watch", "info", f"观察档（未分配仓位，不模拟建仓）：距参考触发价 {trigger:.2f} 还差 {(trigger / price - 1) * 100:.2f}%")
        # ---- 观察中：检查是否触发首批买入 ----
        if state["status"] == "watching":
            # V2.2 隔夜高开过滤（Overnight Gap Filter）：开盘/集合竞价涨幅 > 2.5% → 自动作废原 breakout 追高触发价，转为观察
            gap_rule = (plan.get("overnight_gap_filter") or {}) if isinstance(plan, dict) else {}
            gap_pct = None
            if quote:
                try:
                    op = float(quote.get("open") or 0.0)
                    pc = float(quote.get("prev_close") or 0.0)
                    if op > 0 and pc > 0:
                        gap_pct = (op / pc - 1.0) * 100.0
                except (TypeError, ValueError):
                    gap_pct = None
            max_gap = float((gap_rule or {}).get("max_open_gap_pct", 2.5))
            first_batch = next((b for b in state["batches"] if not b["filled"] and b["shares"] > 0), None)
            # 仅针对 breakout 追高模式（低吸/回踩模式本身不追高，高开超上沿会被追高上限拦截，不走本规则）
            entry_mode = str((plan or {}).get("entry_mode") or (plan or {}).get("trigger_type") or "breakout")
            gap_veto = bool(gap_pct is not None and gap_pct > max_gap and entry_mode == "breakout"
                            and first_batch is not None and (first_batch.get("requires") in (None, "breakout")))
            if gap_veto:
                # 作废追高：今日不按原触发价买入，转为观察；仅记录一次（同一天幂等）
                state["gap_veto_date"] = trade_date
                state["gap_veto_open_gap_pct"] = round(gap_pct, 2)
                state["notes"] = list(state.get("notes") or []) + [f"{trade_date} 隔夜高开 {gap_pct:+.2f}% > {max_gap:g}%：作废原突破追高触发价 {trigger:.2f}，转为观察/仅等回踩低吸"]
                emit("gap_veto", "warning", f"隔夜高开过滤：{state['name']} 开盘涨幅 {gap_pct:+.2f}% > {max_gap:g}%，自动作废原 breakout 追高触发价 {trigger:.2f}，转为观察（不追高）")
            elif price > upper:
                emit("buy_skip", "info", f"现价 {price:.2f} 已高于追高上限 {upper:.2f}，不追高，继续观察（触发价 {trigger:.2f}）")
            elif price >= trigger:
                bought_any = False
                # 观察态只允许成交首批（breakout 条件）；后续批次必须已有底仓后由持仓分支按条件触发。
                for b in state["batches"]:
                    if b["filled"] or b["shares"] <= 0:
                        continue
                    req = b.get("requires")
                    # 观察态只允许成交首批：v2 的 requires=breakout 或旧版计划第 1 批（requires 为 None）
                    is_first = (req == "breakout") or (req is None and int(b.get("batch") or 1) == 1)
                    if is_first and price >= b["price"]:
                        # 成交价：按计划价与当日收盘价中较高者（保守），且不超过追高上限；滑点在 _buy 中另加。
                        fill_ref = min(max(float(b["price"]), min(price, upper)), upper)
                        reason = f"触发买入·第{b['batch']}批（计划 {b['price']:.2f}，收盘 {price:.2f}）"
                        trade = self._buy(state, fill_ref, b["shares"], reason, trade_date, batch=b["batch"])
                        if trade:
                            bought_any = True
                            emit("buy_trigger", "buy", f"触发买入：第{b['batch']}批 {trade['shares']} 股 @ {trade['price']:.3f}（计划 {b['price']:.2f}），金额 {trade['amount']:.2f} 元，费用 {trade['fee']:.2f} 元",
                                 shares=trade["shares"], amount=trade["amount"], batch=b["batch"], reason=reason)
                if not bought_any and state["status"] != "holding":
                    state["notes"].append(f"{trade_date} 收盘 {price:.2f} 达到触发价 {trigger:.2f}，但计划股数为 0 或资金不足，未模拟买入")
                    emit("buy_unfilled", "warning", f"收盘 {price:.2f} 触及触发价 {trigger:.2f}，但计划股数为 0 或资金不足，未成交（观察）")
            else:
                emit("watch", "info", f"观察中：距触发价 {trigger:.2f} 还差 {(trigger / price - 1) * 100:.2f}%")
        # ---- 持仓中：止损 / 移动止盈 / 破 MA20 / 分批止盈 ----
        if state["status"] == "holding":
            # 0) 后续批次加仓：必须满足各自 requires 条件，且价格在追高区间内（<= 追高上限）。
            #    pullback：收盘回踩到该批次价位附近（±2%）且企稳（收盘不低于批次价，或收盘位置 >= 0.4）；且距首批成交至少 1 个交易日。
            #    second_breakout：收盘创持仓以来新高（>= peak_close）且放量未衰竭，价格达到批次价。
            prior_avg = state["avg_cost"]
            last_fill_date = state.get("last_fill_date") or state.get("opened_date")
            for b in state["batches"]:
                if b["filled"] or b["shares"] <= 0:
                    continue
                req = b.get("requires")
                batch_price = float(b["price"])
                if price > upper:
                    continue
                if req is None:
                    # 旧版计划：持仓态达到批次价即加仓（保持既有行为）
                    if price >= batch_price:
                        reason = f"触发买入·第{b['batch']}批加仓（计划 {batch_price:.2f}，收盘 {price:.2f}）"
                        trade = self._buy(state, batch_price, b["shares"], reason, trade_date, batch=b["batch"])
                        if trade:
                            emit("buy_trigger", "buy", f"触发买入（加仓）：第{b['batch']}批 {trade['shares']} 股 @ {trade['price']:.3f}（计划 {batch_price:.2f}），金额 {trade['amount']:.2f} 元，费用 {trade['fee']:.2f} 元",
                                 shares=trade["shares"], amount=trade["amount"], batch=b["batch"], reason=reason)
                    continue
                if req == "breakout":
                    # 观察态没成交首批（例如当时超上限），持仓态不追首批
                    continue
                if last_fill_date == trade_date:
                    continue  # 同一交易日不连续加仓（T+1 分批）
                if req == "pullback":
                    near = batch_price * 0.98 <= price <= batch_price * 1.02
                    # 企稳：收盘不低于批次价，或当日收盘位置回到日内中上部（由调用方传入 close_position 时可更精确）
                    stable = price >= batch_price or float(state.get("last_close_position") or 0.5) >= 0.4
                    if near and stable:
                        fill_ref = min(max(batch_price, price), upper)
                        reason = f"触发买入·第{b['batch']}批回踩加仓（计划 {batch_price:.2f}，收盘 {price:.2f}）"
                        trade = self._buy(state, fill_ref, b["shares"], reason, trade_date, batch=b["batch"])
                        if trade:
                            emit("buy_trigger", "buy", f"触发买入（回踩加仓）：第{b['batch']}批 {trade['shares']} 股 @ {trade['price']:.3f}（计划 {batch_price:.2f}），金额 {trade['amount']:.2f} 元，费用 {trade['fee']:.2f} 元",
                                 shares=trade["shares"], amount=trade["amount"], batch=b["batch"], reason=reason)
                elif req == "second_breakout":
                    # 持仓以来的最高收盘价；仅在收盘创出持仓新高时触发，避免同一天与首批重复成交
                    peak = float(state.get("peak_close") or 0.0)
                    prior_peak = float(state.get("prev_peak_close") or 0.0)
                    if price >= batch_price and price > max(peak, prior_peak) + 1e-9:
                        fill_ref = min(max(batch_price, price), upper)
                        reason = f"触发买入·第{b['batch']}批二次突破加仓（计划 {batch_price:.2f}，收盘 {price:.2f}）"
                        trade = self._buy(state, fill_ref, b["shares"], reason, trade_date, batch=b["batch"])
                        if trade:
                            emit("buy_trigger", "buy", f"触发买入（二次突破加仓）：第{b['batch']}批 {trade['shares']} 股 @ {trade['price']:.3f}（计划 {batch_price:.2f}），金额 {trade['amount']:.2f} 元，费用 {trade['fee']:.2f} 元",
                                 shares=trade["shares"], amount=trade["amount"], batch=b["batch"], reason=reason)
            avg = state["avg_cost"]
            close_based_avg = (state["total_cost"] - 0.0) / max(state["remaining_shares"], 1)  # 含费用成本
            gain_pct = (price / close_based_avg - 1.0) * 100.0 if close_based_avg > 0 else 0.0
            if state["peak_close"] is None or price > state["peak_close"]:
                state["peak_close"] = float(price)
            exited = False
            # 1) 硬止损
            if price <= stop:
                reason = f"触发止损警报：收盘 {price:.2f} <= 硬止损 {stop:.2f}"
                trade = self._sell(state, price, state["remaining_shares"], reason, trade_date)
                if trade:
                    emit("stop_loss", "danger", f"触发止损警报：{state['name']} 收盘 {price:.2f} 跌破硬止损 {stop:.2f}，全部清仓 {trade['shares']} 股 @ {trade['price']:.3f}，实现盈亏 {trade['pnl']:+.2f} 元",
                         shares=trade["shares"], amount=trade["amount"], pnl=trade["pnl"], reason=reason)
                exited = True
            # 2) 移动止盈（浮盈达标后优先按最高价回撤保护利润；未触发时再检查均线破位）
            # 3) 移动止盈
            if not exited and state["trailing"].get("enabled", True) and gain_pct >= float(state["trailing"].get("activate_after_gain_pct", 8.0)):
                peak = float(state["peak_close"])
                peak_gain = (peak / close_based_avg - 1.0) * 100.0 if close_based_avg > 0 else 0.0
                # V2.2 ATR 自适应移动止盈：clamp(1.2×ATR%, 4%, 8%)；无 atr_pct 时退回配置的固定回撤
                trail_dist = self._adaptive_trailing_distance(state, state.get("atr_pct"), gain_pct)
                trail_line = round(peak * (1.0 - trail_dist / 100.0), 2)
                state["trailing_line"] = trail_line
                if price <= trail_line:
                    reason = f"触发止盈：移动止盈回撤（最高 {peak:.2f} 回撤 {trail_dist:g}% 至 {trail_line:.2f}）"
                    trade = self._sell(state, price, state["remaining_shares"], reason, trade_date)
                    if trade:
                        emit("take_profit", "success", f"触发止盈（移动止盈）：{state['name']} 最高 {peak:.2f} 回撤至 {price:.2f}，清仓 {trade['shares']} 股 @ {trade['price']:.3f}，实现盈亏 {trade['pnl']:+.2f} 元",
                             shares=trade["shares"], amount=trade["amount"], pnl=trade["pnl"], reason=reason)
                    exited = True
            # 3b) 收盘跌破 MA20：关键均线破位止损（仅在未止损、未移动止盈、未达分批止盈目标时生效）
            if not exited and state.get("use_ma20_break", True) and state.get("ma20") and price < float(state["ma20"]) and not any(t["filled"] for t in state["targets"]):
                reason = f"触发止损警报：收盘 {price:.2f} 跌破关键支撑 MA20 {float(state['ma20']):.2f}"
                trade = self._sell(state, price, state["remaining_shares"], reason, trade_date)
                if trade:
                    emit("stop_loss", "danger", f"触发止损警报：{state['name']} 收盘 {price:.2f} 跌破 MA20 支撑 {float(state['ma20']):.2f}，无条件清仓 {trade['shares']} 股 @ {trade['price']:.3f}，实现盈亏 {trade['pnl']:+.2f} 元",
                         shares=trade["shares"], amount=trade["amount"], pnl=trade["pnl"], reason=reason)
                exited = True
            # 4) 分批止盈
            if not exited:
                for t in state["targets"]:
                    if not t["filled"] and price >= t["price"] and state["remaining_shares"] > 0:
                        shares = t["shares"]
                        if t["batch"] == len(state["targets"]):
                            shares = state["remaining_shares"]  # 最后一批清仓剩余全部
                        elif shares <= 0:
                            shares = _floor_lot(state["remaining_shares"] * t["reduce_ratio"], self.lot)
                        shares = min(shares, state["remaining_shares"])
                        if shares <= 0:
                            continue
                        reason = f"触发止盈：第{t['batch']}目标 {t['price']:.2f}（收盘 {price:.2f}）"
                        trade = self._sell(state, t["price"], shares, reason, trade_date)
                        if trade:
                            t["filled"] = True
                            t["filled_date"] = trade_date
                            t["filled_shares"] = trade["shares"]
                            emit("take_profit", "success", f"触发止盈：{state['name']} 达到第{t['batch']}目标 {t['price']:.2f}（收盘 {price:.2f}），减仓 {trade['shares']} 股 @ {trade['price']:.3f}，实现盈亏 {trade['pnl']:+.2f} 元",
                                 shares=trade["shares"], amount=trade["amount"], pnl=trade["pnl"], batch=t["batch"], reason=reason)
                        if state["remaining_shares"] <= 0:
                            break
            if state["status"] == "holding":
                # 当日未触发的持仓提示（仅记录到事件，不成交）
                emit("hold", "info", f"持仓中：收盘 {price:.2f}，浮盈 {gain_pct:+.2f}%，止损线 {stop:.2f}" + (f"，移动止盈线 {state.get('trailing_line', '-')}" if state.get("trailing_line") else ""))
        state["last_processed_date"] = trade_date
        self.storage.save_position(state["plan_id"], state)
        # 计划状态与持仓同步
        if state["status"] == "holding":
            self.storage.set_plan_status(state["plan_id"], "holding")
        elif state["status"] == "closed":
            self.storage.set_plan_status(state["plan_id"], "closed")
        for ev in events:
            ev["shares"] = ev.get("shares")
            ev["amount"] = ev.get("amount")
            ev["pnl"] = ev.get("pnl")
        return events

    # ---------- 每日权益 ----------
    def snapshot_equity(self, trade_date: str, prices: dict[str, float] | None = None) -> dict[str, Any]:
        account = self.storage.get_account()
        prices = prices or {}
        market_value = 0.0
        unrealized = 0.0
        open_count = 0
        for st in self.storage.get_positions("holding"):
            px = prices.get(st["code"], st.get("last_price") or 0.0)
            market_value += px * st["remaining_shares"]
            unrealized += px * st["remaining_shares"] - st["total_cost"]
            open_count += 1
        equity = account["cash"] + market_value
        total_return_pct = (equity / account["initial_capital"] - 1.0) * 100.0 if account["initial_capital"] else 0.0
        point = {"trade_date": trade_date, "cash": round(account["cash"], 2), "market_value": round(market_value, 2),
                 "equity": round(equity, 2), "total_return_pct": round(total_return_pct, 4),
                 "realized_pnl": round(account["realized_pnl"], 2), "unrealized_pnl": round(unrealized, 2),
                 "open_positions": open_count}
        self.storage.save_equity(point)
        return point

    # ---------- 统计 ----------
    def statistics(self, prices: dict[str, float] | None = None) -> dict[str, Any]:
        """累计模拟胜率与收益率统计（已清仓计划计胜率；持仓按最新价计浮动盈亏）。"""
        account = self.storage.get_account()
        positions = self.storage.get_positions()
        prices = prices or {}
        closed = [s for s in positions if s["status"] == "closed"]
        holding = [s for s in positions if s["status"] == "holding"]
        wins = [s for s in closed if s["realized_pnl"] > 0]
        losses = [s for s in closed if s["realized_pnl"] <= 0]
        gross_profit = sum(s["realized_pnl"] for s in wins)
        gross_loss = abs(sum(s["realized_pnl"] for s in losses))
        unrealized = sum(prices.get(s["code"], s.get("last_price") or 0.0) * s["remaining_shares"] - s["total_cost"] for s in holding)
        market_value = sum(prices.get(s["code"], s.get("last_price") or 0.0) * s["remaining_shares"] for s in holding)
        equity = account["cash"] + market_value
        total_pnl = equity - account["initial_capital"]
        return {
            "initial_capital": account["initial_capital"], "cash": round(account["cash"], 2), "market_value": round(market_value, 2),
            "equity": round(equity, 2), "total_return_pct": round(total_pnl / account["initial_capital"] * 100.0, 4) if account["initial_capital"] else 0.0,
            "realized_pnl": round(account["realized_pnl"], 2), "unrealized_pnl": round(unrealized, 2), "total_pnl": round(total_pnl, 2),
            "closed_count": len(closed), "win_count": len(wins), "loss_count": len(losses),
            "win_rate_pct": round(len(wins) / len(closed) * 100.0, 2) if closed else None,
            "avg_win": round(gross_profit / len(wins), 2) if wins else None,
            "avg_loss": round(-gross_loss / len(losses), 2) if losses else None,
            "profit_factor": round(gross_profit / gross_loss, 2) if gross_loss > 0 else (None if not wins else float("inf")),
            "holding_count": len(holding), "watching_count": len([s for s in positions if s["status"] in ("watching", "observing")]),
        }
