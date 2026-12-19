"""回测引擎：组合级模拟（T+1、次日开盘/触发价成交、涨跌停无法成交、佣金/印花税/过户费/滑点、止损止盈）。

约定（防未来函数）：
    - 信号在 T 日收盘后生成，仅使用 <= T 的数据；
    - 最早在 T+1 日开盘执行买入：若 T+1 开盘价高于“触发价×（1+追高上限）”或一字涨停（开盘即涨停）则放弃；
    - 卖出：持仓后 T+1 起可卖（T+1 制度）；止损/止盈用当日盘中是否触及判断（日线近似：开盘跳空越过则按开盘价，否则按止损/止盈价），
      跌停一字板无法卖出则顺延次日；
    - 每日收盘按收盘价估值，记录权益曲线；
    - 时间顺序：walk-forward 切分为多个训练/验证窗口，或直接对历史每 5/10/20 日做前向收益统计。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from .metrics import compute_metrics


class PortfolioBacktester:
    def __init__(self, config: dict[str, Any], panel: dict[str, pd.DataFrame], calendar: list[str], industry_map: dict[str, str],
                 benchmark: pd.DataFrame | None = None):
        self.config = config
        self.panel = panel
        self.calendar = calendar
        self.industry_map = industry_map
        self.benchmark = benchmark
        sim = config.get("tracker", {}).get("simulation", {})
        tp = config.get("trade_planner", {})
        rl = tp.get("risk_limits", {})
        self.initial_capital = float(tp.get("total_capital", 100000.0))
        self.commission_rate = float(sim.get("commission_rate", 0.00025))
        self.min_commission = float(sim.get("min_commission_yuan", 5.0))
        self.stamp_duty = float(sim.get("stamp_duty_rate", 0.0005))
        self.transfer_fee = float(sim.get("transfer_fee_rate", 0.00001))
        self.slippage = float(sim.get("slippage_bps", 5.0)) / 10000.0
        self.max_single_pct = float(rl.get("max_single_position_pct", 25.0))
        self.max_total_pct = float(rl.get("max_total_position_pct", 80.0))
        self.max_holdings = int(rl.get("max_holdings", 5))
        self.max_new_per_day = int(rl.get("max_new_positions_per_day", 2))
        self.stop_loss_pct = float(tp.get("stop_loss", {}).get("hard_stop_pct", -5.0))
        self.targets = list(tp.get("take_profit", {}).get("batches") or [{"gain_pct": 8.0, "reduce_ratio": 0.3}, {"gain_pct": 15.0, "reduce_ratio": 0.4}, {"gain_pct": 25.0, "reduce_ratio": 0.3}])
        self.max_hold_days = int(config.get("backtest", {}).get("max_hold_days", 20))
        self._by_code_date = {code: {str(d)[:10]: i for i, d in enumerate(df["date"].astype(str).str[:10])} for code, df in panel.items()}

    def _fee(self, side: str, amount: float) -> float:
        commission = max(self.min_commission, amount * self.commission_rate)
        fee = commission + amount * self.transfer_fee
        if side == "sell":
            fee += amount * self.stamp_duty
        return round(fee, 2)

    def _bar(self, code: str, date: str) -> dict[str, Any] | None:
        idx = self._by_code_date.get(code, {}).get(date)
        if idx is None:
            return None
        row = self.panel[code].iloc[idx]
        return {"open": float(row["open"]), "high": float(row["high"]), "low": float(row["low"]), "close": float(row["close"]),
                "prev_close": float(self.panel[code].iloc[idx - 1]["close"]) if idx > 0 else float(row["open"]),
                "pct_chg": float(row.get("pct_chg", 0.0)) if pd.notna(row.get("pct_chg", float("nan"))) else None, "volume": float(row["volume"])}

    def _limit_pct(self, code: str, name: str) -> float:
        if "ST" in name.upper():
            return 4.9
        if code.startswith(("300", "301", "688", "689")):
            return 19.9
        if code.startswith(("4", "8", "92")):
            return 29.9
        return 9.9

    def run(self, signals: dict[str, list[dict[str, Any]]], *, hold_days: int | None = None, progress: Any = None) -> dict[str, Any]:
        """按日执行。signals: date -> [{code, name, score, ...}]（T 日收盘后生成，T+1 开盘执行）。

        信号若带 `plan`（TradePlanner 生成的 v2 交易计划）则走 V2.2 统一执行引擎 `_run_v2_plans`：
        直接按计划的触发价/买入区间/止损/真实阻力目标/ATR 自适应移动止盈执行，与实盘 PaperTrader 同规则。
        """
        if any(isinstance(s, dict) and s.get("plan") for sigs in signals.values() for s in (sigs or [])):
            return self._run_v2_plans(signals, hold_days=hold_days or self.max_hold_days, progress=progress)
        hold_days = hold_days or self.max_hold_days
        cash = self.initial_capital
        positions: dict[str, dict[str, Any]] = {}   # code -> state
        pending: list[dict[str, Any]] = []          # 待次日开盘买入
        trades: list[dict[str, Any]] = []
        equity: list[dict[str, Any]] = []
        signal_log: list[dict[str, Any]] = []
        cal = self.calendar
        for i, date in enumerate(cal):
            # 1) 先处理待买入（T 日信号，T+1 开盘执行）
            if pending:
                for sig in pending:
                    code = sig["code"]
                    if code in positions or len(positions) >= self.max_holdings:
                        continue
                    bar = self._bar(code, date)
                    if bar is None:
                        continue
                    # 一字涨停/开盘涨停不追；高开超过追高上限不追
                    lim = self._limit_pct(code, str(sig.get("name", "")))
                    if bar["prev_close"] > 0 and (bar["open"] / bar["prev_close"] - 1) * 100 >= lim:
                        continue
                    # 追高上限参考价：信号给出的触发价，缺省为信号日收盘价（即次日 prev_close）
                    trigger = sig.get("trigger_price") or bar["prev_close"]
                    chase = float(self.config.get("trade_planner", {}).get("entry", {}).get("chase_limit_pct", 3.0))
                    if bar["open"] > trigger * (1 + chase / 100.0):
                        continue
                    fill = bar["open"] * (1 + self.slippage)
                    # 仓位：单票上限 / 剩余持仓名额均分 / 现金
                    slots_left = max(1, self.max_holdings - len(positions))
                    budget = min(self.initial_capital * self.max_single_pct / 100.0, cash * 0.98, self.initial_capital * self.max_total_pct / 100.0 / slots_left)
                    shares = int(budget / fill / 100) * 100
                    if shares <= 0:
                        continue
                    amount = shares * fill
                    fee = self._fee("buy", amount)
                    if amount + fee > cash:
                        shares = int((cash - fee) / fill / 100) * 100
                        if shares <= 0:
                            continue
                        amount = shares * fill; fee = self._fee("buy", amount)
                    cash -= amount + fee
                    stop = round(fill * (1 + self.stop_loss_pct / 100.0), 2)
                    tps = [{"price": round(fill * (1 + float(t["gain_pct"]) / 100.0), 2), "ratio": float(t["reduce_ratio"]), "done": False} for t in self.targets]
                    positions[code] = {"code": code, "name": sig.get("name", code), "shares": shares, "orig_shares": shares, "cost": fill, "cost_basis": amount + fee,
                                       "buy_date": date, "stop": stop, "targets": tps, "score": sig.get("score"), "reason": sig.get("reason", ""), "entry_idx": i}
                    trades.append({"date": date, "side": "buy", "code": code, "name": sig.get("name", code), "price": round(fill, 3), "shares": shares,
                                   "amount": round(amount, 2), "fee": fee, "pnl": 0.0, "reason": "次日开盘买入：" + str(sig.get("reason", ""))[:60]})
                pending = []
            # 2) 处理持仓卖出（当日可卖：T+1 已满足，因为买入发生在之前日期；但当日买入的不卖）
            for code in list(positions.keys()):
                pos = positions[code]
                if pos["buy_date"] == date:
                    continue  # T+1 制度：当日买入不可卖
                bar = self._bar(code, date)
                if bar is None:
                    continue
                lim = self._limit_pct(code, pos["name"])
                # 卖出成交价：跳空越过按开盘价，否则按触发价；跌停一字无法卖出
                one_word_limit_down = bar["pct_chg"] is not None and bar["pct_chg"] <= -lim and bar["high"] == bar["low"]
                def sell(shares: int, price: float, reason: str) -> None:
                    nonlocal cash
                    fill = price * (1 - self.slippage)
                    amount = shares * fill
                    fee = self._fee("sell", amount)
                    pnl = amount - fee - pos["cost"] * shares
                    cash += amount - fee
                    pos["shares"] -= shares
                    trades.append({"date": date, "side": "sell", "code": code, "name": pos["name"], "price": round(fill, 3), "shares": shares,
                                   "amount": round(amount, 2), "fee": fee, "pnl": round(pnl, 2), "reason": reason})
                if not one_word_limit_down:
                    if bar["open"] <= pos["stop"]:
                        sell(pos["shares"], bar["open"], "止损（跳空低开）")
                        positions.pop(code, None); continue
                    if bar["low"] <= pos["stop"]:
                        sell(pos["shares"], pos["stop"], "止损")
                        positions.pop(code, None); continue
                    for tp in pos["targets"]:
                        if not tp["done"] and bar["high"] >= tp["price"]:
                            shares = max(100, int(pos["orig_shares"] * tp["ratio"] / 100) * 100) if tp is not pos["targets"][-1] else pos["shares"]
                            shares = min(shares, pos["shares"])
                            if shares > 0:
                                sell(shares, tp["price"], f"止盈+{round((tp['price']/pos['cost']-1)*100,1)}%")
                            tp["done"] = True
                            if pos["shares"] <= 0:
                                break
                    if pos["shares"] <= 0:
                        positions.pop(code, None); continue
                    # 时间止损：持有超过 max_hold_days 个交易日按收盘价卖出
                    if i - pos["entry_idx"] >= hold_days and bar["high"] != bar["low"]:
                        sell(pos["shares"], bar["close"], f"持有满{hold_days}日离场")
                        positions.pop(code, None); continue
            # 3) 收盘估值
            mv = 0.0
            for code, pos in positions.items():
                bar = self._bar(code, date)
                px = bar["close"] if bar else pos["cost"]
                mv += px * pos["shares"]
            eq = cash + mv
            equity.append({"date": date, "equity": round(eq, 2), "cash": round(cash, 2), "market_value": round(mv, 2), "positions": len(positions)})
            # 4) 接收今日信号 → 明日执行
            todays = signals.get(date) or []
            for sig in todays:
                sig["signal_date"] = date
            if todays:
                # 最多取当日评分前 max_new_per_day 个新信号进入待买入队列
                pending = [s for s in todays if s["code"] not in positions][: self.max_new_per_day]
                for s in todays:
                    signal_log.append({k: s.get(k) for k in ("signal_date", "code", "name", "score", "reason")})
            if progress and i % 50 == 0:
                progress(i, len(cal))
        # 期末平仓（按最后收盘价估值，不再产生交易）
        metrics = compute_metrics(trades, equity)
        return {"metrics": metrics, "trades": trades, "equity_curve": equity, "signal_log": signal_log}

    # ======================= V2.2 统一执行引擎：直接执行 TradePlanner 的 v2 交易计划 =======================
    def _adaptive_trail_pct(self, trailing: dict[str, Any], atr_pct: float | None, gain_pct: float) -> float:
        """与实盘 PaperTrader._adaptive_trailing_distance 同公式：clamp(1.2×ATR%, 4%, 8%)。"""
        base = float(trailing.get("trail_distance_pct", 5.0))
        tighten = float(trailing.get("tighten_after_gain_pct", 15.0))
        tight = float(trailing.get("tighten_distance_pct", 3.0))
        if trailing.get("adaptive_atr") and atr_pct is not None and float(atr_pct) > 0:
            dd = max(4.0, min(8.0, 1.2 * float(atr_pct)))
            return max(3.0, dd - 1.5) if gain_pct >= tighten else dd
        return tight if gain_pct >= tighten else base

    def _run_v2_plans(self, signals: dict[str, list[dict[str, Any]]], *, hold_days: int, progress: Any = None) -> dict[str, Any]:
        """V2.2 统一回测：信号携带 TradePlanner v2 计划（trigger_price / stop_loss / 真实阻力目标 / 仓位 / 分批）。
        规则与实盘 PaperTrader 对齐：T+1 开盘执行、隔夜高开 >2.5% 作废 breakout 追高、买入区间上沿不追高、
        T+1 卖出限制、止损跳空按开盘价、ATR 自适应移动止盈、真实阻力分批止盈、时间止损、千分之一印花税+万 2.5 佣金+滑点。
        """
        cash = self.initial_capital
        positions: dict[str, dict[str, Any]] = {}
        pending: list[dict[str, Any]] = []
        trades: list[dict[str, Any]] = []
        equity: list[dict[str, Any]] = []
        signal_log: list[dict[str, Any]] = []
        cal = self.calendar
        gap_max = float(self.config.get("trade_planner", {}).get("entry", {}).get("overnight_gap_max_pct", 2.5))
        for i, date in enumerate(cal):
            # 1) T+1 开盘执行昨日信号（计划首批触发）
            if pending:
                for sig in pending:
                    code = sig["code"]
                    plan = sig["plan"]
                    if code in positions or len(positions) >= self.max_holdings:
                        continue
                    bar = self._bar(code, date)
                    if bar is None:
                        continue
                    lim = self._limit_pct(code, str(sig.get("name", "")))
                    prev_close = bar["prev_close"]
                    open_gap = (bar["open"] / prev_close - 1.0) * 100.0 if prev_close > 0 else 0.0
                    if open_gap >= lim:  # 一字/开盘涨停不追
                        continue
                    mode = str(plan.get("entry_mode") or plan.get("trigger_type") or "breakout")
                    trigger = float(plan.get("entry_trigger_price") or prev_close)
                    upper = float(plan.get("entry_range_high") or trigger)
                    lower = float(plan.get("entry_range_low") or trigger)
                    # V2.2 隔夜高开过滤：开盘涨幅 > 2.5% → 作废原 breakout 追高触发价，转观察（不追）
                    if mode == "breakout" and open_gap > gap_max:
                        sig["_gap_veto"] = True
                        continue
                    # 不追高：开盘高于买入区间上沿直接放弃；低吸/回踩模式下高于上沿也不买
                    if bar["open"] > upper:
                        continue
                    if mode == "breakout":
                        # 突破追高：需盘中触及触发价且开盘不高于上沿；成交价 = max(trigger, open)
                        if bar["low"] > trigger:
                            continue
                        fill_ref = min(max(trigger, bar["open"]), upper)
                    else:
                        # 回踩/低吸：盘中回落到买入区间 [lower, upper] 内成交；开盘已低于下沿则按开盘价（更低更好）
                        if bar["low"] > upper or bar["open"] < lower:
                            continue
                        fill_ref = min(max(lower, bar["open"]) if bar["open"] < trigger else min(bar["open"], upper), upper)
                        fill_ref = max(lower, min(fill_ref, upper))
                    batches = plan.get("entry_batches") or []
                    first = batches[0] if batches else None
                    planned_shares = int((first or {}).get("shares") or 0)
                    if planned_shares <= 0:
                        # 计划股数缺失：按计划仓位反推
                        alloc = float(plan.get("allocated_position_pct") or 0.0) / 100.0
                        planned_shares = int(self.initial_capital * alloc * float((first or {}).get("ratio") or 1.0) / max(fill_ref, 0.01) / 100) * 100
                    if planned_shares <= 0:
                        continue
                    fill = fill_ref * (1 + self.slippage)
                    shares = planned_shares
                    amount = shares * fill
                    fee = self._fee("buy", amount)
                    if amount + fee > cash:
                        shares = int((cash - fee) / fill / 100) * 100
                        if shares <= 0:
                            continue
                        amount = shares * fill
                        fee = self._fee("buy", amount)
                    cash -= amount + fee
                    stop = float(plan.get("stop_loss_price") or round(fill * 0.95, 2))
                    targets = []
                    for t in plan.get("take_profit_targets") or []:
                        targets.append({"price": float(t["price"]), "ratio": float(t.get("reduce_ratio", 0.3)),
                                        "gain_pct": float(t.get("gain_pct", 0.0)), "done": False,
                                        # V2.5 单档止盈：命中首档只减仓，余仓继续由 ATR 自适应移动止盈管理
                                        "trail_remainder": bool(t.get("trail_remainder", False))})
                    # 后续批次（尚未成交的批次），按 requires 条件在持仓阶段触发
                    later = [{"batch": b.get("batch"), "price": float(b.get("price") or 0.0), "shares": int(b.get("shares") or 0),
                              "ratio": float(b.get("ratio") or 0.0), "requires": b.get("requires"), "filled": False}
                             for b in batches[1:] if int(b.get("shares") or 0) > 0]
                    # 成本含买入费用（与卖出 pnl 扣费口径一致：round-trip 盈亏 = 卖出净额 − 买入含费成本）
                    positions[code] = {"code": code, "name": sig.get("name", code), "shares": shares, "orig_shares": planned_shares,
                                       "cost": (amount + fee) / shares if shares else fill, "cost_basis": amount + fee, "buy_date": date, "stop": stop, "targets": targets,
                                       "later": later, "peak": fill, "score": sig.get("score"), "reason": sig.get("reason", ""),
                                       "entry_idx": i, "entry_mode": mode, "atr_pct": plan.get("atr_pct"),
                                       "trailing": plan.get("trailing_stop") or {}, "upper": upper,
                                       "real_rr": plan.get("real_first_rr"), "stop_pct": plan.get("stop_loss_pct")}
                    trades.append({"date": date, "side": "buy", "code": code, "name": sig.get("name", code), "price": round(fill, 3), "shares": shares,
                                   "amount": round(amount, 2), "fee": fee, "pnl": 0.0,
                                   "reason": f"T+1开盘执行·{mode}·触发 {trigger:.2f}：" + str(sig.get("reason", ""))[:50]})
                pending = []
            # 2) 持仓管理：止损 / 移动止盈 / 分批止盈 / 加仓 / 时间止损
            for code in list(positions.keys()):
                pos = positions[code]
                bar = self._bar(code, date)
                if bar is None:
                    continue
                lim = self._limit_pct(code, pos["name"])
                one_word_limit_down = bar["pct_chg"] is not None and bar["pct_chg"] <= -lim and bar["high"] == bar["low"]

                def sell(shares: int, price: float, reason: str) -> None:
                    nonlocal cash
                    fill = price * (1 - self.slippage)
                    amount = shares * fill
                    fee = self._fee("sell", amount)
                    pnl = amount - fee - pos["cost"] * shares
                    cash += amount - fee
                    pos["shares"] -= shares
                    # 卖出后按成本口径扣减已实现成本，保证后续加仓时 cost_basis/orig_shares 的均价仍含费用
                    pos["cost_basis"] = max(0.0, pos["cost_basis"] - pos["cost"] * shares)
                    trades.append({"date": date, "side": "sell", "code": code, "name": pos["name"], "price": round(fill, 3), "shares": shares,
                                   "amount": round(amount, 2), "fee": fee, "pnl": round(pnl, 2), "reason": reason})

                # T+1 限制：买入当日不卖、不加仓（后续批次也需次日）
                if pos["buy_date"] == date:
                    pos["peak"] = max(pos["peak"], bar["close"])
                    continue
                # 2a) 硬止损：开盘跳空低于止损按开盘价，否则盘中触及按止损价
                if not one_word_limit_down and (bar["open"] <= pos["stop"] or bar["low"] <= pos["stop"]):
                    price = bar["open"] if bar["open"] <= pos["stop"] else pos["stop"]
                    sell(pos["shares"], price, "止损（跳空低开）" if bar["open"] <= pos["stop"] else f"止损 −{abs(pos['stop_pct'] or 0):.2f}%")
                    positions.pop(code, None)
                    continue
                # 2b) ATR 自适应移动止盈（浮盈达标后按峰值回撤触发，收盘确认）
                avg_cost = pos["cost_basis"] / max(pos["shares"], 1)
                gain_pct = (bar["close"] / avg_cost - 1.0) * 100.0 if avg_cost > 0 else 0.0
                tr = pos["trailing"]
                if tr.get("enabled", True) and gain_pct >= float(tr.get("activate_after_gain_pct", 8.0)):
                    trail_dist = self._adaptive_trail_pct(tr, pos.get("atr_pct"), gain_pct)
                    trail_line = pos["peak"] * (1.0 - trail_dist / 100.0)
                    if not one_word_limit_down and bar["close"] <= trail_line:
                        sell(pos["shares"], bar["close"], f"移动止盈回撤{trail_dist:.1f}%")
                        positions.pop(code, None)
                        continue
                # 2c) 真实阻力分批止盈（盘中触及目标价成交，最后一批清剩余全部）
                if not one_word_limit_down:
                    for ti, tp in enumerate(pos["targets"]):
                        if tp["done"] or pos["shares"] <= 0:
                            continue
                        if bar["high"] >= tp["price"]:
                            is_last = ti == len(pos["targets"]) - 1
                            if is_last and not (tp.get("trail_remainder") and float(tp.get("ratio", 1.0)) < 0.999):
                                sh = pos["shares"]
                            else:
                                sh = max(100, int(pos["orig_shares"] * tp["ratio"] / 100) * 100)
                                sh = min(sh, pos["shares"])
                            if sh > 0:
                                sell(sh, tp["price"], f"止盈目标{ti + 1} +{tp['gain_pct']:.1f}%")
                            tp["done"] = True
                            if pos["shares"] <= 0:
                                break
                    if pos["shares"] <= 0:
                        positions.pop(code, None)
                        continue
                # 2d) 后续批次加仓（requires: pullback / second_breakout / 旧版 None）
                prev_peak = pos["peak"]
                for b in pos["later"]:
                    if b["filled"] or b["shares"] <= 0 or bar["close"] > pos["upper"]:
                        continue
                    req = b.get("requires")
                    bp = b["price"]
                    ok = False
                    if req is None:
                        ok = bar["close"] >= bp
                    elif req == "pullback":
                        ok = (bp * 0.98 <= bar["close"] <= bp * 1.02) and bar["close"] >= bp
                    elif req == "second_breakout":
                        ok = bar["close"] >= bp and bar["close"] > prev_peak + 1e-9
                    if not ok:
                        continue
                    fill_ref = min(max(bp, bar["close"]), pos["upper"])
                    fill = fill_ref * (1 + self.slippage)
                    sh = b["shares"]
                    amount = sh * fill
                    fee = self._fee("buy", amount)
                    if amount + fee > cash:
                        sh = int((cash - fee) / fill / 100) * 100
                        if sh <= 0:
                            continue
                        amount = sh * fill
                        fee = self._fee("buy", amount)
                    cash -= amount + fee
                    # 合并成本（加权平均，含买入费用）
                    total_sh = pos["shares"] + sh
                    pos["cost_basis"] += amount + fee
                    pos["cost"] = pos["cost_basis"] / total_sh
                    pos["shares"] = total_sh
                    pos["orig_shares"] = total_sh
                    b["filled"] = True
                    trades.append({"date": date, "side": "buy", "code": code, "name": pos["name"], "price": round(fill, 3), "shares": sh,
                                   "amount": round(amount, 2), "fee": fee, "pnl": 0.0, "reason": f"加仓·第{b['batch']}批·{req}"})
                # 2e) 时间止损：持有超过 hold_days 按收盘价卖出
                pos["peak"] = max(pos["peak"], bar["close"], bar["high"])
                if i - pos["entry_idx"] >= hold_days and bar["high"] != bar["low"] and pos["shares"] > 0:
                    sell(pos["shares"], bar["close"], f"持有满{hold_days}日离场")
                    positions.pop(code, None)
                    continue
            # 3) 收盘估值
            mv = 0.0
            for code, pos in positions.items():
                bar = self._bar(code, date)
                px = bar["close"] if bar else pos["cost"]
                mv += px * pos["shares"]
            equity.append({"date": date, "equity": round(cash + mv, 2), "cash": round(cash, 2), "market_value": round(mv, 2), "positions": len(positions)})
            # 4) 接收今日信号 → 明日执行（按评分排序，最多 max_new_per_day 个新开仓）
            todays = [s for s in (signals.get(date) or []) if isinstance(s, dict) and s.get("plan")]
            todays.sort(key=lambda s: -(float(s.get("score") or 0.0)))
            if todays:
                # 只执行计划层判定为可执行（actionable=True）的候选；观察档仅记录信号、不买入
                executable = [s for s in todays if s["plan"].get("actionable", True)]
                pending = [s for s in executable if s["code"] not in positions][: self.max_new_per_day]
                for s in todays:
                    signal_log.append({"signal_date": date, "code": s.get("code"), "name": s.get("name"), "score": s.get("score"),
                                       "reason": s.get("reason"), "entry_mode": s["plan"].get("entry_mode"),
                                       "executable": bool(s["plan"].get("actionable", True))})
            if progress and i % 50 == 0:
                progress(i, len(cal))
        metrics = compute_metrics(trades, equity)
        return {"metrics": metrics, "trades": trades, "equity_curve": equity, "signal_log": signal_log}
