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
        """按日执行。signals: date -> [{code, name, score, ...}]（T 日收盘后生成，T+1 开盘执行）。"""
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
