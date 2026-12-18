"""交易计划生成器（第三步实现）。

按 config.yaml -> trade_planner 为每只入选股票生成《单票交易计划表》：
    建仓规则：触发价 = max(近20日压力位*(1+breakout_buffer_pct), 现价)，买入区间 [触发价, 触发价*(1+追高上限)]
             3:4:3 分批：第一批 触发价、第二批 触发价*(1+batch2_premium_pct)、第三批 触发价*(1+batch3_premium_pct)
             （pullback 模式：触发价 = 回调支撑均线*(1+pullback_buffer_pct)）
    止损纪律：硬止损 = 触发价*(1-5%)；同时跌破 MA20 关键支撑无条件离场；取两者较高价作为计划止损线，
             若均线离触发价过近（<min_stop_distance_pct）则退回固定比例止损，MA20 仍作为收盘破位离场条件。
    止盈规则：按 take_profit.batches 的涨幅分批止盈；每个目标涨幅不低于 min_risk_reward_ratio*风险幅度，
             保证每个目标盈亏比 >= 2:1，综合加权盈亏比同步给出。
    资金红线：单票 <= 25%、总仓 <= 80%、最多 5 只、单日新开 <= 2、单板块 <= 40%、现金 >= 20%、单笔最大亏损 <= 1.25%。
    大盘过滤：使用 market_regime（risk_on/reduce/empty/unknown）确定总仓位上限与是否允许新开仓。
    输出：结构化 TradePlan dict + render_markdown() 生成《单票交易计划表》Markdown。
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from .market_regime import evaluate_market_regime
from .models import TradePlan


def _round_price(x: float) -> float:
    """A 股价格最小变动 0.01 元，四舍五入到分。"""
    return round(float(x) + 1e-9, 2)


def _floor_lot(shares: float, lot: int = 100) -> int:
    """向下取整到整手。"""
    if shares <= 0:
        return 0
    return int(math.floor(shares / lot + 1e-9)) * lot


class TradePlanner:
    """根据选股候选与大盘状态生成交易计划。"""

    def __init__(self, config: dict):
        self.config = config
        self.tp: dict[str, Any] = config["trade_planner"]

    def build_plan(self, candidate: dict[str, Any], market_regime: dict[str, Any] | None = None) -> dict[str, Any]:
        """为单只候选生成结构化交易计划（TradePlan dict）。"""
        tp = self.tp
        entry_cfg = tp.get("entry", {})
        sl_cfg = tp.get("stop_loss", {})
        tp_cfg = tp.get("take_profit", {})
        rl = tp.get("risk_limits", {})
        total_capital = float(tp.get("total_capital", 100000.0))
        lot = int(entry_cfg.get("lot_size", 100) or 100)

        metrics = dict(candidate.get("metrics") or candidate)
        code = str(candidate.get("code") or metrics.get("code") or "").zfill(6)
        name = str(candidate.get("name") or metrics.get("name") or "").strip()
        price = float(candidate.get("price") or metrics.get("price"))
        notes: list[str] = []
        warnings = list(metrics.get("warnings") or [])

        regime = market_regime or {
            "state": "risk_on", "max_total_position_pct": float(rl.get("max_total_position_pct", 80.0)),
            "allow_new_positions": True, "action": "allow", "label": "未提供大盘状态（默认按常规上限，仅占位）",
            "advice": "未获取大盘均线状态，请在生成计划前传入 market_regime。", "evidence": {},
        }
        if regime.get("state") in (None, "", "unknown") and "未提供" not in str(regime.get("label", "")):
            regime.setdefault("advice", "")

        # v2 策略候选（含趋势阶段/ATR/结构止损/第一目标）：走动态风控计划
        if metrics.get("stop_price") is not None and metrics.get("stage") is not None:
            return self._build_plan_v2(candidate, metrics, regime)

        # ---------- 1. 建仓触发价与区间 ----------
        ma5, ma10, ma20 = (float(metrics.get(k)) if metrics.get(k) is not None else None for k in ("ma5", "ma10", "ma20"))
        high_20 = metrics.get("high_20")
        prev_high_20 = metrics.get("prev_high_20")
        buffer_pct = float(entry_cfg.get("breakout_buffer_pct", 0.3))
        trigger_type = str(entry_cfg.get("trigger_type", "breakout"))
        if trigger_type == "pullback":
            support_ma = int(entry_cfg.get("pullback_support_ma", 10))
            support = float(metrics.get(f"ma{support_ma}") or ma20 or price)
            pb_buffer = float(entry_cfg.get("pullback_buffer_pct", 0.5))
            trigger = _round_price(support * (1.0 + pb_buffer / 100.0))
            resistance = support
        else:
            # 压力位：近20日最高价（含当日）；若当日已创新高，则用前一日20日高点作为“突破前高”参考
            resistance = float(high_20) if high_20 is not None else price
            if resistance <= price * 1.0005 and prev_high_20 is not None:
                resistance = max(resistance, float(prev_high_20))
            trigger = _round_price(max(resistance * (1.0 + buffer_pct / 100.0), price))
        chase_limit_pct = float(entry_cfg.get("chase_limit_pct", 3.0))
        range_low = trigger
        range_high = _round_price(trigger * (1.0 + chase_limit_pct / 100.0))

        # ---------- 2. 止损 ----------
        hard_stop_pct = float(sl_cfg.get("hard_stop_pct", -5.0))
        fixed_stop = _round_price(trigger * (1.0 + hard_stop_pct / 100.0))
        use_support = bool(sl_cfg.get("use_support_break", True))
        support_ma_period = int(sl_cfg.get("support_break_ma", 20))
        support_ma = float(metrics.get(f"ma{support_ma_period}") or ma20 or 0.0) if use_support else 0.0
        min_stop_distance_pct = float(sl_cfg.get("min_stop_distance_pct", 2.0))
        stop_basis = f"固定比例止损：触发价下方 {abs(hard_stop_pct):g}%"
        stop_price = fixed_stop
        if use_support and support_ma > 0 and support_ma < trigger * (1.0 - min_stop_distance_pct / 100.0):
            if support_ma > fixed_stop:
                stop_price = _round_price(support_ma)
                stop_basis = f"关键均线支撑：MA{support_ma_period}（{support_ma:.2f}），且不低于固定比例止损 {fixed_stop:.2f}"
        if use_support and support_ma > 0:
            notes.append(f"收盘跌破 MA{support_ma_period}（{support_ma:.2f}）同样视为破位，无条件离场（硬止损线 {stop_price:.2f}，盘中触及即止损）。")
        if stop_price >= trigger:
            stop_price = fixed_stop
            stop_basis = f"固定比例止损：触发价下方 {abs(hard_stop_pct):g}%"
        risk_per_share = trigger - stop_price
        stop_loss_pct = round((stop_price / trigger - 1.0) * 100.0, 2)

        # ---------- 3. 分批止盈（确保盈亏比 >= min_risk_reward_ratio） ----------
        min_rr = float(tp_cfg.get("min_risk_reward_ratio", 2.0))
        target_rr = float(tp_cfg.get("risk_reward_ratio_target", max(min_rr, 2.5)))
        batches = list(tp_cfg.get("batches") or [])
        targets: list[dict[str, Any]] = []
        for idx, batch in enumerate(batches, start=1):
            gain_pct = float(batch.get("gain_pct", 0.0))
            reduce_ratio = float(batch.get("reduce_ratio", 0.0))
            target = _round_price(trigger * (1.0 + gain_pct / 100.0))
            rr = (target - trigger) / risk_per_share if risk_per_share > 0 else 0.0
            if rr < min_rr - 1e-9:
                # 按最低盈亏比上调目标价，确保 >= min_rr
                target = _round_price(trigger + risk_per_share * min_rr)
                rr = (target - trigger) / risk_per_share
                notes.append(f"第{idx}目标按最低盈亏比 {min_rr:g}:1 上调至 {target:.2f}（原 {gain_pct:g}% 档不满足）。")
            targets.append({
                "batch": idx, "gain_pct": round((target / trigger - 1.0) * 100.0, 2),
                "price": target, "reduce_ratio": reduce_ratio, "risk_reward_ratio": round(rr, 2),
            })
        if not targets:
            # 未配置分批时，按 risk_reward_ratio_target 生成单一目标
            target = _round_price(trigger + risk_per_share * target_rr)
            targets.append({"batch": 1, "gain_pct": round((target / trigger - 1.0) * 100.0, 2), "price": target,
                            "reduce_ratio": 1.0, "risk_reward_ratio": round(target_rr, 2)})
        rr_values = [t["risk_reward_ratio"] for t in targets]
        min_target_rr = min(rr_values)
        weighted_rr = sum(t["risk_reward_ratio"] * t["reduce_ratio"] for t in targets) / max(sum(t["reduce_ratio"] for t in targets), 1e-9)
        actionable = True
        if min_target_rr < min_rr - 1e-9:
            actionable = False
            notes.append(f"盈亏比 {min_target_rr:.2f}:1 低于最低要求 {min_rr:g}:1，不生成可执行建仓建议。")

        # ---------- 4. 分批建仓点位（3:4:3） ----------
        ratios = [float(x) for x in (entry_cfg.get("batch_ratios") or [0.3, 0.4, 0.3])]
        ratio_sum = sum(ratios) or 1.0
        ratios = [r / ratio_sum for r in ratios]
        batch_notes = list(entry_cfg.get("batch_trigger_notes") or [])
        # 第二/三批价格：默认在触发价上浮（或回调加仓时低于触发价），配置项 batch_price_premium_pct
        premiums = entry_cfg.get("batch_price_premium_pct") or [0.0, 1.5, 3.0]
        while len(premiums) < len(ratios):
            premiums.append(premiums[-1] if premiums else 0.0)
        batches_out: list[dict[str, Any]] = []
        for i, ratio in enumerate(ratios):
            if trigger_type == "pullback":
                # 回调建仓：第一批在触发价附近，后续批次在更低支撑分批承接
                price_i = _round_price(trigger * (1.0 - 0.02 * i))
            else:
                price_i = _round_price(trigger * (1.0 + float(premiums[i]) / 100.0))
            batches_out.append({
                "batch": i + 1, "label": f"第{i + 1}批", "ratio": round(ratio, 4),
                "price": price_i, "price_range_low": price_i,
                "price_range_high": _round_price(price_i * 1.01),
                "trigger_note": batch_notes[i] if i < len(batch_notes) else "",
            })

        # ---------- 5. 移动止盈 ----------
        trail_cfg = sl_cfg.get("trailing_stop", {})
        trailing = {
            "enabled": bool(trail_cfg.get("enabled", True)),
            "activate_after_gain_pct": float(trail_cfg.get("activate_after_gain_pct", 8.0)),
            "trail_distance_pct": float(trail_cfg.get("trail_distance_pct", 5.0)),
            "tighten_after_gain_pct": float(trail_cfg.get("tighten_after_gain_pct", 15.0)),
            "tighten_distance_pct": float(trail_cfg.get("tighten_distance_pct", 3.0)),
            "trailing_after_first_target": bool(tp_cfg.get("trailing_after_first_target", True)),
        }

        # ---------- 6. 仓位计算与红线 ----------
        max_single_pct = float(rl.get("max_single_position_pct", 25.0))
        max_total_normal = float(rl.get("max_total_position_pct", 80.0))
        max_loss_pct = float(sl_cfg.get("max_loss_per_trade_pct", 1.25))
        max_holdings = max(1, int(rl.get("max_holdings", 5)))
        max_new_per_day = max(1, int(rl.get("max_new_positions_per_day", 2)))
        min_cash_pct = float(rl.get("min_cash_reserve_pct", 20.0))
        max_sector_pct = float(rl.get("max_sector_concentration_pct", 40.0))
        # 风险预算：单笔最大亏损金额 = 总资金 * max_loss_pct%；仓位% = 风险预算 / 止损幅度
        risk_budget = total_capital * max_loss_pct / 100.0
        stop_dist_ratio = risk_per_share / trigger if trigger > 0 else 0.0
        risk_based_pct = (risk_budget / (total_capital * stop_dist_ratio) * 100.0) if stop_dist_ratio > 0 else 0.0
        regime_cap = float(regime.get("max_total_position_pct", max_total_normal))
        # 实际建议仓位：取 单票上限、风险预算仓位、按持仓数均分的大盘允许仓位 三者最小值，并受板块集中度约束
        equal_slot = regime_cap / max_holdings
        candidate_pct = min(max_single_pct, risk_based_pct, equal_slot, max_sector_pct, 100.0 - min_cash_pct)
        allocated_pct = round(max(0.0, candidate_pct), 2)
        allow_new = bool(regime.get("allow_new_positions", True)) and actionable
        if not allow_new:
            allocated_pct = 0.0
            if not actionable:
                notes.append("计划不可执行：盈亏比不达标。")
            else:
                notes.append(f"大盘状态为 {regime.get('state')}（{regime.get('label', '')}），禁止新开仓。")
        # 每批金额与手数（整手向下取整）
        for b in batches_out:
            pct_of_capital = allocated_pct * b["ratio"] / 100.0
            amount_yuan = total_capital * pct_of_capital
            shares = _floor_lot(amount_yuan / b["price"], lot) if b["price"] > 0 else 0
            b["position_pct_of_capital"] = round(pct_of_capital * 100.0, 2)
            b["amount_yuan"] = round(amount_yuan, 2)
            b["shares"] = shares
            b["lots"] = shares // lot
        total_shares = sum(b["shares"] for b in batches_out)
        # 实际计划金额按“整手取整后的股数 × 批次价格”计算；不足一手时保留目标金额供参考
        actual_cost = sum(b["shares"] * b["price"] for b in batches_out)
        total_amount = actual_cost if total_shares > 0 else sum(b["amount_yuan"] for b in batches_out)
        avg_entry = (actual_cost / total_shares) if total_shares > 0 else trigger
        if actionable and allocated_pct > 0 and total_shares == 0:
            notes.append(f"按当前总资金 {total_capital:,.0f} 元与建议仓位 {allocated_pct:.2f}%，不足买入 1 手（{lot} 股，约 {trigger * lot:,.0f} 元）；价格点位仍可参考，如需执行请提高 total_capital 或改选低价标的。")
        max_loss_amount = round(allocated_pct / 100.0 * total_capital * stop_dist_ratio, 2)
        max_loss_pct_of_capital = round(max_loss_amount / total_capital * 100.0, 2) if total_capital > 0 else 0.0

        # ---------- 7. 组装输出 ----------
        now = datetime.now().isoformat(timespec="seconds")
        trade_date = str(candidate.get("trade_date") or metrics.get("kline_date") or datetime.now().strftime("%Y-%m-%d"))
        notes.extend(warnings)
        plan = TradePlan(
            code=code, name=name, created_at=now, trade_date=trade_date,
            score=float(candidate.get("score")) if candidate.get("score") is not None else None,
            rating=str(candidate.get("rating") or ""),
            sector=str(metrics.get("sector_name") or candidate.get("sector") or ""),
            current_price=round(price, 2),
            trigger_type=trigger_type, resistance=_round_price(resistance) if resistance else None,
            entry_trigger_price=_round_price(trigger), entry_range_low=range_low, entry_range_high=range_high,
            entry_batches=batches_out,
            stop_loss_price=stop_price, stop_loss_basis=stop_basis, stop_loss_pct=stop_loss_pct,
            take_profit_targets=targets, trailing_stop=trailing,
            risk_reward_ratio=round(min_target_rr, 2),
            total_capital=total_capital, max_position_pct=max_single_pct,
            risk_based_position_pct=round(risk_based_pct, 2), allocated_position_pct=allocated_pct,
            max_loss_amount=max_loss_amount, max_loss_pct_of_capital=max_loss_pct_of_capital,
            market_regime=dict(regime), actionable=bool(allow_new), status="active",
            notes=notes, metrics=metrics, reasons=list(candidate.get("reasons") or []),
        ).to_dict()
        plan["weighted_risk_reward_ratio"] = round(weighted_rr, 2)
        plan["risk_per_share"] = round(risk_per_share, 4)
        plan["risk_reward_target"] = target_rr
        plan["max_holdings"] = max_holdings
        plan["max_new_positions_per_day"] = max_new_per_day
        plan["min_cash_reserve_pct"] = min_cash_pct
        plan["max_sector_concentration_pct"] = max_sector_pct
        plan["total_shares"] = total_shares
        plan["total_amount_yuan"] = round(total_amount, 2)
        plan["avg_entry_price"] = round(avg_entry, 3) if total_shares > 0 else _round_price(trigger)
        plan["expected_profit_at_targets"] = self._expected_profit(plan)
        return plan

    # ======================= v2：动态风控计划（结构+ATR止损、三状态买点、组合风险预算） =======================
    def _build_plan_v2(self, candidate: dict[str, Any], metrics: dict[str, Any], regime: dict[str, Any]) -> dict[str, Any]:
        tp = self.tp
        rl = tp.get("risk_limits", {})
        entry_cfg = tp.get("entry", {})
        tp_cfg = tp.get("take_profit", {})
        sl_cfg = tp.get("stop_loss", {})
        total_capital = float(tp.get("total_capital", 100000.0))
        lot = int(entry_cfg.get("lot_size", 100) or 100)
        code = str(candidate.get("code") or metrics.get("code") or "").zfill(6)
        name = str(candidate.get("name") or metrics.get("name") or "").strip()
        close = float(metrics.get("close") or candidate.get("price") or metrics.get("price"))
        stage = str(metrics.get("stage") or "early")
        stage_label = str(metrics.get("stage_label") or stage)
        notes: list[str] = []
        warnings = list(metrics.get("warnings") or [])
        # 1) 触发价与结构止损
        trigger = round(float(metrics.get("entry_trigger") or close), 2)
        if trigger <= 0:
            trigger = round(close, 2)
        stop_price = round(float(metrics.get("stop_price") or trigger * 0.95), 2)
        if stop_price >= trigger:
            stop_price = round(trigger * 0.95, 2)
        stop_pct = round((trigger - stop_price) / trigger * 100.0, 2)
        atr = float(metrics.get("atr") or 0.0)
        atr_pct = float(metrics.get("atr_pct") or 0.0)
        support = float(metrics.get("support_price") or stop_price)
        basis = f"结构支撑 {support:.2f} 与 ATR 波动止损（ATR {atr:.2f}，占价 {atr_pct:.2f}%）取更宽保护价：硬止损 {stop_price:.2f}（-{stop_pct:.2f}%）"
        risk_per_share = trigger - stop_price
        if risk_per_share <= 0:
            risk_per_share = trigger * 0.05
        # 2) 三状态买点：突破买入 / 回踩买入 / 二次突破买入
        #    每一批带 requires 条件：tracker 只有满足条件才会成交，杜绝“首日一次满仓”。
        #    breakout=首批触发；pullback=已有底仓且回踩至该价位附近后重新站上；second_breakout=已有底仓且收盘创持仓以来新高。
        pb = metrics.get("pullback") or {}
        bo = metrics.get("breakout") or {}
        chase_pct = float(entry_cfg.get("chase_limit_pct", 3.0))
        high_20 = float(metrics.get("high_20") or trigger)
        batches: list[dict[str, Any]] = []
        if stage == "breakout":
            bo_level = float(bo.get("breakout_level") or metrics.get("high_20") or trigger)
            batch_defs = [
                {"label": "01 突破买入（试仓）", "price": round(trigger, 2), "ratio": 0.30, "requires": "breakout",
                 "trigger_note": f"放量站上 {bo_level:.2f} 且收盘确认后买入 30%；次日高开超过 {round(trigger * (1 + chase_pct / 100.0), 2):.2f} 不追"},
                {"label": "02 回踩买入（加仓）", "price": round(max(bo_level, trigger * 0.97), 2), "ratio": 0.40, "requires": "pullback",
                 "trigger_note": "突破后回踩突破位/MA5 支撑区缩量企稳（收盘不破支撑）再加 40%"},
                {"label": "03 二次突破买入（加仓）", "price": round(trigger * 1.015, 2), "ratio": 0.30, "requires": "second_breakout",
                 "trigger_note": "回踩成功后重新放量突破短期高点、板块未走弱，再加最后 30%"},
            ]
        elif stage == "pullback":
            sup = float(pb.get("support") or trigger)
            # 回踩试仓：首批在支撑位附近（不高于现价）；二次突破价不得高于追高上沿
            first_price = round(min(trigger, max(sup, trigger * 0.985)), 2)
            second_price = round(min(float(pb.get("post_high") or metrics.get("high_5") or trigger) * 1.002, first_price * (1 + chase_pct / 100.0)), 2)
            batch_defs = [
                {"label": "02 回踩买入（试仓）", "price": first_price, "ratio": 0.40, "requires": "breakout",
                 "trigger_note": f"回踩支撑 {sup:.2f} 缩量企稳（量比 {pb.get('shrink_volume_ratio', '-')}）先买 40%"},
                {"label": "03 二次突破买入（加仓）", "price": second_price, "ratio": 0.60, "requires": "second_breakout",
                 "trigger_note": "重新放量突破回踩前高、板块未走弱再加 60%"},
            ]
        else:  # early / acceleration
            breakout_price = round(max(trigger, high_20), 2)
            batch_defs = [
                {"label": "01 突破买入（试仓）", "price": breakout_price, "ratio": 0.30, "requires": "breakout",
                 "trigger_note": f"放量突破 20 日压力位 {high_20:.2f} 确认后试仓 30%"},
                {"label": "02 回踩买入（加仓）", "price": round(min(breakout_price * 0.985, max(trigger * 0.97, float(metrics.get("ma5") or trigger * 0.97))), 2), "ratio": 0.40, "requires": "pullback",
                 "trigger_note": "突破后缩量回踩 MA5/压力位企稳再加 40%"},
                {"label": "03 二次突破买入（加仓）", "price": round(breakout_price * 1.015, 2), "ratio": 0.30, "requires": "second_breakout",
                 "trigger_note": "回踩确认后二次放量突破短期高点再加 30%"},
            ]
        for bd in batch_defs:
            batches.append({"batch": len(batches) + 1, "label": bd["label"], "ratio": bd["ratio"], "price": bd["price"],
                            "requires": bd.get("requires", "breakout"),
                            "price_range_low": bd["price"], "price_range_high": round(bd["price"] * 1.01, 2), "trigger_note": bd["trigger_note"]})
        # 买入区间上沿必须覆盖所有批次价位（否则后续批次永远无法成交）；触发价取首批价位
        if batches:
            first_price = float(batches[0]["price"])
            if abs(first_price - trigger) > 0.005:
                trigger = round(first_price, 2)
                stop_pct = round((trigger - stop_price) / trigger * 100.0, 2)
                risk_per_share = trigger - stop_price
                if risk_per_share <= 0:
                    risk_per_share = trigger * 0.05
            chase_pct = max(chase_pct, max((float(b["price"]) / trigger - 1.0) * 100.0 for b in batches) + 0.01)
        # 3) 止盈：以研究用第一目标（config risk.target_gain_pct）与分批止盈取较优，每档盈亏比 >= min_rr
        #    注：通过“上调目标价”满足 min_rr 只是标签层面的合规，真实命中率需由回测校准（见 README 审查报告）。
        min_rr = float(tp_cfg.get("min_risk_reward_ratio", 2.0))
        target_gain = float(metrics.get("target_gain_pct") or 12.0)
        atr_ref = float(metrics.get("atr") or 0.0)
        tp_batches = list(tp_cfg.get("batches") or [{"gain_pct": target_gain, "reduce_ratio": 1.0}])
        if atr_ref > 0:
            # 第一目标不低于 1.5×ATR（过滤日内噪音），但仍受 target_gain 与 min_rr 约束
            atr_target_gain = round(atr_ref * 1.5 / trigger * 100.0, 2) if trigger > 0 else target_gain
            tp_batches[0] = {**tp_batches[0], "gain_pct": max(float(tp_batches[0].get("gain_pct", 0.0)), atr_target_gain)}
        targets: list[dict[str, Any]] = []
        for idx, batch in enumerate(tp_batches, start=1):
            gain = max(float(batch.get("gain_pct", 0.0)), target_gain)
            price_t = _round_price(trigger * (1.0 + gain / 100.0))
            rr = (price_t - trigger) / risk_per_share
            if rr < min_rr:
                price_t = _round_price(trigger + risk_per_share * min_rr)
                rr = (price_t - trigger) / risk_per_share
            targets.append({"batch": idx, "gain_pct": round((price_t / trigger - 1.0) * 100.0, 2), "price": price_t,
                            "reduce_ratio": float(batch.get("reduce_ratio", 0.0)), "risk_reward_ratio": round(rr, 2)})
        if not targets:
            targets.append({"batch": 1, "gain_pct": round(target_gain, 2), "price": _round_price(trigger * (1 + target_gain / 100.0)), "reduce_ratio": 1.0,
                            "risk_reward_ratio": round(target_gain / stop_pct, 2)})
        min_rr_actual = min(t["risk_reward_ratio"] for t in targets)
        weighted_rr = sum(t["risk_reward_ratio"] * t["reduce_ratio"] for t in targets) / max(1e-9, sum(t["reduce_ratio"] for t in targets))
        actionable = True
        if min_rr_actual < min_rr - 1e-9:
            actionable = False
            notes.append(f"第一目标盈亏比 {min_rr_actual:.2f}:1 低于要求 {min_rr:g}:1，不生成可执行建仓建议。")
        if metrics.get("market_blocked") or not regime.get("allow_new_positions", True):
            actionable = False
            notes.append("市场环境不满足做多条件，禁止新开仓。")
        # 4) 仓位：风险预算反推 + 单票/总仓上限 + 组合总风险预算
        max_single_pct = float(rl.get("max_single_position_pct", 25.0))
        max_total_pct = float(rl.get("max_total_position_pct", 80.0))
        max_loss_pct = float(sl_cfg.get("max_loss_per_trade_pct", 1.25))
        max_holdings = max(1, int(rl.get("max_holdings", 5)))
        max_new = max(1, int(rl.get("max_new_positions_per_day", 2)))
        min_cash_pct = float(rl.get("min_cash_reserve_pct", 20.0))
        max_sector_pct = float(rl.get("max_sector_concentration_pct", 40.0))
        portfolio_max_loss_pct = float(rl.get("portfolio_max_loss_pct", 3.0))
        regime_cap = float(regime.get("max_total_position_pct", max_total_pct))
        risk_budget_amount = total_capital * max_loss_pct / 100.0
        stop_dist_ratio = risk_per_share / trigger if trigger > 0 else 0.0
        # 按风险预算反推的仓位%（买入金额/总资金 = 允许亏损金额 / 每股风险 / 总资金）
        risk_based_pct = (risk_budget_amount / (total_capital * stop_dist_ratio) * 100.0) if stop_dist_ratio > 0 else 0.0
        equal_slot = regime_cap / max_holdings
        allocated_pct = round(max(0.0, min(max_single_pct, risk_based_pct, equal_slot, max_sector_pct, 100.0 - min_cash_pct)), 2)
        if not actionable:
            allocated_pct = 0.0
        # 每批股数/金额
        for b in batches:
            pct_cap = allocated_pct * b["ratio"] / 100.0
            amount = total_capital * pct_cap
            shares = _floor_lot(amount / b["price"], lot) if b["price"] > 0 else 0
            b["position_pct_of_capital"] = round(pct_cap * 100.0, 2)
            b["amount_yuan"] = round(amount, 2)
            b["shares"] = shares
            b["lots"] = shares // lot
        total_shares = sum(b["shares"] for b in batches)
        actual_cost = sum(b["shares"] * b["price"] for b in batches)
        total_amount = actual_cost if total_shares > 0 else sum(b["amount_yuan"] for b in batches)
        avg_entry = (actual_cost / total_shares) if total_shares > 0 else trigger
        max_loss_amount = round(allocated_pct / 100.0 * total_capital * stop_dist_ratio, 2)
        max_loss_pct_of_capital = round(max_loss_amount / total_capital * 100.0, 2) if total_capital > 0 else 0.0
        if actionable and allocated_pct > 0 and total_shares == 0:
            notes.append(f"按当前总资金 {total_capital:,.0f} 元与建议仓位 {allocated_pct:.2f}%，不足买入 1 手（{lot} 股，约 {trigger * lot:,.0f} 元）。")
        # 组合总风险预算：单笔最大亏损占总资金 × 最大同时持仓数，不得超过 portfolio_max_loss_pct
        # 说明：单票仓位由“单笔风险预算 1.25%”决定；组合层面在 build_plans 中按剩余风险预算压缩/拒绝新计划。
        worst_case_pct = round(max_loss_pct_of_capital * max_holdings, 2)
        if worst_case_pct > portfolio_max_loss_pct + 1e-9:
            notes.append(f"组合风险提示：{max_holdings} 只持仓同时触发止损的理论最大亏损约 {worst_case_pct:.2f}% 总资金，超过组合风险预算 {portfolio_max_loss_pct:g}%；建议同时持仓不超过 {int(portfolio_max_loss_pct // max(0.01, max_loss_pct_of_capital))} 只或按比例降低单票仓位。")
        trailing = dict(sl_cfg.get("trailing_stop", {}) or {})
        trailing.update({"enabled": bool(trailing.get("enabled", True))})
        now = datetime.now().isoformat(timespec="seconds")
        trade_date = str(candidate.get("trade_date") or metrics.get("kline_date") or metrics.get("last_date") or datetime.now().strftime("%Y-%m-%d"))
        notes.extend(warnings)
        plan = TradePlan(
            code=code, name=name, created_at=now, trade_date=trade_date,
            score=float(candidate.get("score")) if candidate.get("score") is not None else None,
            rating=str(candidate.get("rating") or ""), sector=str(metrics.get("sw_industry") or metrics.get("sector_name") or ""),
            current_price=round(close, 2), trigger_type=("pullback" if stage == "pullback" else "breakout"),
            resistance=round(float(metrics.get("box_high") or metrics.get("high_20") or trigger), 2),
            entry_trigger_price=_round_price(trigger), entry_range_low=_round_price(trigger),
            entry_range_high=_round_price(trigger * (1 + chase_pct / 100.0)), entry_batches=batches,
            stop_loss_price=_round_price(stop_price), stop_loss_basis=basis, stop_loss_pct=-stop_pct,
            take_profit_targets=targets, trailing_stop=trailing, risk_reward_ratio=round(min_rr_actual, 2),
            total_capital=total_capital, max_position_pct=max_single_pct, risk_based_position_pct=round(risk_based_pct, 2),
            allocated_position_pct=allocated_pct, max_loss_amount=max_loss_amount, max_loss_pct_of_capital=max_loss_pct_of_capital,
            market_regime=dict(regime), actionable=bool(actionable), status="active", notes=notes, metrics=metrics,
            reasons=list(candidate.get("reasons") or []),
        ).to_dict()
        plan.update({
            "weighted_risk_reward_ratio": round(weighted_rr, 2), "risk_per_share": round(risk_per_share, 4),
            "risk_reward_target": float(tp_cfg.get("risk_reward_ratio_target", 2.5)), "max_holdings": max_holdings,
            "max_new_positions_per_day": max_new, "min_cash_reserve_pct": min_cash_pct, "max_sector_concentration_pct": max_sector_pct,
            "total_shares": total_shares, "total_amount_yuan": round(total_amount, 2),
            "avg_entry_price": round(avg_entry, 3) if total_shares > 0 else _round_price(trigger),
            "expected_profit_at_targets": self._expected_profit(plan),
            "strategy": "mainline_leader_v2", "stage": stage, "stage_label": stage_label, "atr": atr, "atr_pct": atr_pct,
            "atr_stop": metrics.get("atr_stop"), "support_price": support, "expected_value_pct": metrics.get("expected_value_pct"),
            "portfolio_max_loss_pct": portfolio_max_loss_pct, "portfolio_worst_case_pct": worst_case_pct,
            "stop_atr_k": float((self.config.get("screener", {}).get("strategies", {}).get("mainline_leader_v2", {}).get("risk", {}) or {}).get("atr_stop_k", 2.2)),
        })
        return plan

    @staticmethod
    def _expected_profit(plan: dict[str, Any]) -> list[dict[str, Any]]:
        """按各止盈批次计算预期收益（相对总资金与相对单票计划金额）。"""
        out: list[dict[str, Any]] = []
        trigger = plan["entry_trigger_price"]
        total_amount = plan.get("total_amount_yuan") or 0.0
        for t in plan.get("take_profit_targets", []):
            gain_pct = t["gain_pct"]
            out.append({
                "batch": t["batch"], "price": t["price"], "gain_pct": gain_pct, "reduce_ratio": t["reduce_ratio"],
                "profit_pct_on_position": round(gain_pct * t["reduce_ratio"], 2),
                "profit_yuan_est": round(total_amount * gain_pct / 100.0 * t["reduce_ratio"], 2),
            })
        return out

    def build_plans(
        self,
        candidates: Any,
        market_regime: dict[str, Any] | None = None,
        *,
        existing_plans: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """批量生成交易计划，并应用组合级约束（单日新开仓数量、总仓位上限）。

        candidates：screener 输出的 DataFrame（含 rank/code/name/price/score/rating/reasons/metrics）或 list[dict]。
        existing_plans：已有活跃计划（可选），用于统计已占用的总仓位与单日新开仓名额。
        返回按 rank 顺序排列的 plans 列表；超出单日新开名额的标的保留计划但 actionable=False、allocated=0。
        """
        import pandas as pd

        if isinstance(candidates, pd.DataFrame):
            records = candidates.to_dict("records")
        else:
            records = list(candidates or [])
        rl = self.tp.get("risk_limits", {})
        max_new = max(1, int(rl.get("max_new_positions_per_day", 2)))
        max_total = float(rl.get("max_total_position_pct", 80.0))
        existing = list(existing_plans or [])
        # 活跃计划：库里读出的状态是 watching / holding；旧测试与调用方可能仍传 "active"。
        # 观察档（allocated=0）不占额度，已清仓/过期计划不占额度。
        ACTIVE_STATES = {"watching", "holding", "active"}

        def _is_active(p: dict[str, Any]) -> bool:
            return str(p.get("status") or "active") in ACTIVE_STATES and float(p.get("allocated_position_pct") or 0.0) > 0.0

        used_total = sum(float(p.get("allocated_position_pct") or 0.0) for p in existing if _is_active(p))
        regime_cap = float((market_regime or {}).get("max_total_position_pct", max_total))
        remaining_total = max(0.0, min(max_total, regime_cap) - used_total)
        # 组合总风险预算：已有活跃计划的理论最大亏损（占总资金%）占用；新计划不得超过 portfolio_max_loss_pct
        portfolio_budget = float(rl.get("portfolio_max_loss_pct", 3.0))
        used_risk_pct = sum(float(p.get("max_loss_pct_of_capital") or 0.0) for p in existing if _is_active(p))
        new_today = 0
        plans: list[dict[str, Any]] = []
        for rec in records:
            plan = self.build_plan(rec, market_regime)
            plan["notes"] = list(plan.get("notes") or [])
            if plan.get("actionable"):
                if new_today >= max_new:
                    plan["actionable"] = False
                    plan["allocated_position_pct"] = 0.0
                    plan["notes"].append(f"超出单日新开仓上限（{max_new} 只），本标的列入观察，不占资金。")
                    self._zero_batches(plan)
                elif remaining_total <= 0.01:
                    plan["actionable"] = False
                    plan["allocated_position_pct"] = 0.0
                    plan["notes"].append("总仓位/大盘允许仓位已用尽，本标的列入观察，不占资金。")
                    self._zero_batches(plan)
                else:
                    # 组合风险预算约束：按当前建议仓位估算的最大亏损不能超过剩余风险预算
                    projected_loss = float(plan.get("max_loss_pct_of_capital") or 0.0)
                    remaining_risk = max(0.0, portfolio_budget - used_risk_pct)
                    if projected_loss > remaining_risk + 1e-9 and projected_loss > 0:
                        if remaining_risk <= 0.005:
                            plan["actionable"] = False
                            plan["allocated_position_pct"] = 0.0
                            plan["notes"].append(f"组合总风险预算 {portfolio_budget:g}% 已用尽（已占用 {used_risk_pct:.2f}%），本标的列入观察，不占资金。")
                            self._zero_batches(plan)
                        else:
                            scale = remaining_risk / projected_loss
                            plan["allocated_position_pct"] = round(plan["allocated_position_pct"] * scale, 2)
                            plan["notes"].append(f"受组合总风险预算约束（剩余 {remaining_risk:.2f}% 总资金），建议仓位压缩至 {plan['allocated_position_pct']:.2f}%。")
                            self._recalc_batches(plan)
                    if plan.get("actionable"):
                        if plan["allocated_position_pct"] > remaining_total:
                            plan["allocated_position_pct"] = round(remaining_total, 2)
                            plan["notes"].append(f"受剩余总仓位上限约束，实际建议仓位压缩至 {remaining_total:.2f}%。")
                            self._recalc_batches(plan)
                        remaining_total -= plan["allocated_position_pct"]
                        used_risk_pct += float(plan.get("max_loss_pct_of_capital") or 0.0)
                        new_today += 1
            plans.append(plan)
        return plans

    def _recalc_batches(self, plan: dict[str, Any]) -> None:
        lot = int(self.tp.get("entry", {}).get("lot_size", 100) or 100)
        total_capital = float(plan.get("total_capital") or 0.0)
        pct = float(plan.get("allocated_position_pct") or 0.0)
        for b in plan.get("entry_batches", []):
            pct_cap = pct * float(b["ratio"]) / 100.0
            amount = total_capital * pct_cap
            shares = _floor_lot(amount / b["price"], lot) if b["price"] > 0 else 0
            b["position_pct_of_capital"] = round(pct_cap * 100.0, 2)
            b["amount_yuan"] = round(amount, 2)
            b["shares"] = shares
            b["lots"] = shares // lot
        total_shares = sum(b["shares"] for b in plan["entry_batches"])
        actual_cost = sum(b["shares"] * b["price"] for b in plan["entry_batches"])
        plan["total_shares"] = total_shares
        plan["total_amount_yuan"] = round(actual_cost if total_shares > 0 else sum(b["amount_yuan"] for b in plan["entry_batches"]), 2)
        plan["avg_entry_price"] = round(actual_cost / total_shares, 3) if total_shares > 0 else plan["entry_trigger_price"]
        # 止损价与加仓后的实际均价联动：按各批股数加权后的实际均价重新计算风险与止损距离
        if total_shares > 0:
            avg = actual_cost / total_shares
            stop_dist = max(0.0, avg - float(plan["stop_loss_price"]))
            plan["max_loss_amount"] = round(total_shares * stop_dist, 2)
            plan["max_loss_pct_of_capital"] = round(plan["max_loss_amount"] / total_capital * 100.0, 2) if total_capital > 0 else 0.0
            plan["actual_stop_pct_from_avg"] = round(stop_dist / avg * 100.0, 2) if avg > 0 else 0.0
        else:
            stop_dist_ratio = (plan["entry_trigger_price"] - plan["stop_loss_price"]) / plan["entry_trigger_price"]
            plan["max_loss_amount"] = round(pct / 100.0 * total_capital * stop_dist_ratio, 2)
            plan["max_loss_pct_of_capital"] = round(plan["max_loss_amount"] / total_capital * 100.0, 2) if total_capital > 0 else 0.0
        plan["expected_profit_at_targets"] = self._expected_profit(plan)

    def _zero_batches(self, plan: dict[str, Any]) -> None:
        for b in plan.get("entry_batches", []):
            b.update(position_pct_of_capital=0.0, amount_yuan=0.0, shares=0, lots=0)
        plan["total_shares"] = 0
        plan["total_amount_yuan"] = 0.0
        plan["max_loss_amount"] = 0.0
        plan["max_loss_pct_of_capital"] = 0.0
        plan["expected_profit_at_targets"] = self._expected_profit(plan)

    def render_markdown(self, plan: dict[str, Any]) -> str:
        """把单只交易计划渲染为《单票交易计划表》Markdown。"""
        p = plan
        regime = p.get("market_regime") or {}
        ev = regime.get("evidence") or {}
        lines: list[str] = []
        lines.append(f"### {p['code']} {p['name']} 《单票交易计划表》")
        lines.append("")
        lines.append(f"- 生成时间：{p.get('created_at', '')}　交易日：{p.get('trade_date', '')}　评分：{p.get('score')}（{p.get('rating', '-')}）　所属板块：{p.get('sector') or '-'}")
        lines.append(f"- 最新价：{p.get('current_price'):.2f} 元　状态：{'✅ 可执行' if p.get('actionable') else '⏸ 观察（不占资金）'}")
        lines.append("")
        lines.append("#### 1. 建仓规则（分批 3:4:3）")
        lines.append("")
        lines.append(f"- 触发方式：{'突破压力位' if p.get('trigger_type') == 'breakout' else '回调支撑位'}；参考压力位/支撑位 {p.get('resistance')} 元")
        lines.append(f"- 建议买入触发价：**{p.get('entry_trigger_price'):.2f} 元**；买入区间：**{p.get('entry_range_low'):.2f} – {p.get('entry_range_high'):.2f} 元**（超过区间上沿不追高）")
        lines.append("")
        lines.append("| 批次 | 建仓点位(元) | 触发说明 | 占总资金比例 | 计划金额(元) | 股数(股) | 手数 |")
        lines.append("|---|---:|---|---:|---:|---:|---:|")
        for b in p.get("entry_batches", []):
            lines.append(f"| {b['label']} | {b['price']:.2f} | {b.get('trigger_note') or '-'} | {b['position_pct_of_capital']:.2f}% | {b['amount_yuan']:.2f} | {b['shares']} | {b['lots']} |")
        lines.append("")
        lines.append(f"- 合计：计划买入 {p.get('total_shares')} 股（{p.get('total_shares', 0) // 100} 手），按整手取整后预计金额 {p.get('total_amount_yuan'):.2f} 元，占单票计划仓位 {p.get('allocated_position_pct'):.2f}%，加权均价约 {p.get('avg_entry_price')} 元")
        lines.append("")
        lines.append("#### 2. 止损纪律（硬性）")
        lines.append("")
        lines.append(f"- 硬性止损价：**{p.get('stop_loss_price'):.2f} 元**（相对触发价 {p.get('stop_loss_pct'):+.2f}%）")
        lines.append(f"- 止损依据：{p.get('stop_loss_basis')}")
        lines.append(f"- 纪律：盘中触及止损价按止损价成交（跳空低开按开盘价）；收盘跌破关键均线支撑（MA20 等）次日开盘离场。单笔最大亏损 {p.get('max_loss_amount'):.2f} 元（占总资金 {p.get('max_loss_pct_of_capital'):.2f}%，红线 ≤ {self.tp.get('stop_loss', {}).get('max_loss_per_trade_pct', 1.25):g}%）。")
        lines.append("")
        lines.append("#### 3. 止盈规则（分批止盈 + 移动止盈）")
        lines.append("")
        lines.append("| 止盈批次 | 目标涨幅 | 目标价(元) | 减仓比例 | 盈亏比 | 预期收益(元, 估算) |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        profit_map = {x["batch"]: x for x in p.get("expected_profit_at_targets", [])}
        for t in p.get("take_profit_targets", []):
            ep = profit_map.get(t["batch"], {})
            lines.append(f"| 第{t['batch']}目标 | {t['gain_pct']:+.2f}% | {t['price']:.2f} | {t['reduce_ratio'] * 100:.0f}% | {t['risk_reward_ratio']:.2f} : 1 | {ep.get('profit_yuan_est', 0.0):.2f} |")
        lines.append("")
        lines.append(f"- 最低目标盈亏比：**{p.get('risk_reward_ratio'):.2f} : 1**（要求 ≥ {self.tp.get('take_profit', {}).get('min_risk_reward_ratio', 2.0):g} : 1）；加权盈亏比 {p.get('weighted_risk_reward_ratio'):.2f} : 1")
        tr = p.get("trailing_stop") or {}
        if tr.get("enabled"):
            lines.append(f"- 移动止盈：浮盈达到 +{tr.get('activate_after_gain_pct'):g}% 后启动，从最高价回撤 {tr.get('trail_distance_pct'):g}% 触发止盈；浮盈超过 +{tr.get('tighten_after_gain_pct'):g}% 后回撤阈值收紧至 {tr.get('tighten_distance_pct'):g}%。")
        lines.append("")
        lines.append("#### 4. 资金与风控红线")
        lines.append("")
        lines.append(f"- 总资金：{p.get('total_capital'):,.2f} 元；单票最大仓位上限 {p.get('max_position_pct'):g}%；风险预算仓位 {p.get('risk_based_position_pct'):g}%；**本票实际建议仓位 {p.get('allocated_position_pct'):.2f}%**")
        lines.append(f"- 红线：总仓位 ≤ {self.tp.get('risk_limits', {}).get('max_total_position_pct', 80):g}%、最多持有 {p.get('max_holdings')} 只、每日最多新开 {p.get('max_new_positions_per_day')} 只、单板块 ≤ {p.get('max_sector_concentration_pct'):g}%、现金保留 ≥ {p.get('min_cash_reserve_pct'):g}%")
        if p.get("strategy") == "mainline_leader_v2" or p.get("stage"):
            lines.append(f"- 策略：主线龙头 v2｜趋势阶段：**{p.get('stage_label', p.get('stage'))}**｜ATR {p.get('atr')}（占价 {p.get('atr_pct')}%）｜结构支撑 {p.get('support_price')}｜期望收益（保守胜率估算）{p.get('expected_value_pct')}%")
            lines.append(f"- 组合总风险预算：{p.get('portfolio_max_loss_pct')}% 总资金；按最大持仓数同时触发止损的理论最大亏损 {p.get('portfolio_worst_case_pct')}%")
            if p.get("actual_stop_pct_from_avg") is not None:
                lines.append(f"- 加仓后按实际成交均价计算的止损距离：{p.get('actual_stop_pct_from_avg')}%（最大亏损 {p.get('max_loss_amount'):,.2f} 元已按实际均价联动重算）")
        lines.append("")
        lines.append("#### 5. 大盘环境与总仓位控制")
        lines.append("")
        lines.append(f"- 大盘状态：**{regime.get('label', '未知')}**；当前允许总仓位上限：**{regime.get('max_total_position_pct', 0.0):g}%**")
        if ev:
            lines.append(f"- 依据：{ev.get('benchmark', '')}（{ev.get('as_of', '')}）收盘 {ev.get('close')}，MA5 {ev.get('ma5')}，MA20 {ev.get('ma20')}，偏离 MA20 {ev.get('above_ma20_pct')}%")
        lines.append(f"- 操作建议：{regime.get('advice', '')}")
        if p.get("reasons"):
            lines.append("")
            lines.append("#### 6. 入选理由")
            lines.append("")
            for r in p["reasons"]:
                lines.append(f"- {r}")
        if p.get("notes"):
            lines.append("")
            lines.append("#### 7. 备注与风险提示")
            lines.append("")
            for n in p["notes"]:
                lines.append(f"- {n}")
        lines.append("")
        return "\n".join(lines)

    def render_summary(self, plans: list[dict[str, Any]], regime: dict[str, Any] | None = None) -> str:
        """组合层面汇总：大盘环境、总仓位建议与计划一览表。"""
        regime = regime or {}
        lines = ["# 今日选股与交易计划汇总", ""]
        lines.append(f"- 大盘状态：**{regime.get('label', '未知')}**；允许总仓位上限 **{regime.get('max_total_position_pct', 0.0):g}%**；{regime.get('advice', '')}")
        if regime.get("evidence"):
            ev = regime["evidence"]
            lines.append(f"- 指数证据：{ev.get('benchmark', '')} 收盘 {ev.get('close')} / MA5 {ev.get('ma5')} / MA20 {ev.get('ma20')}（{ev.get('above_ma20_pct')}%）")
        lines.append("")
        lines.append("| 排名 | 代码 | 名称 | 现价 | 评分 | 触发价 | 止损价 | 目标1 | 目标2 | 盈亏比 | 建议仓位 | 可执行 |")
        lines.append("|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|")
        for i, p in enumerate(plans, start=1):
            t = p.get("take_profit_targets") or []
            t1 = t[0]["price"] if len(t) > 0 else None
            t2 = t[1]["price"] if len(t) > 1 else None
            lines.append(
                f"| {i} | {p['code']} | {p['name']} | {p.get('current_price'):.2f} | {p.get('score')} | {p.get('entry_trigger_price'):.2f} | "
                f"{p.get('stop_loss_price'):.2f} | {t1 if t1 is not None else '-'} | {t2 if t2 is not None else '-'} | {p.get('risk_reward_ratio')} : 1 | "
                f"{p.get('allocated_position_pct'):.2f}% | {'是' if p.get('actionable') else '否'} |"
            )
        lines.append("")
        return "\n".join(lines)
