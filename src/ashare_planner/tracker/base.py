"""盘后追踪器 PlanTracker（第四步实现）。

每日收盘后：
    1. 读取所有活跃交易计划（watching / holding）；
    2. 批量拉取最新行情（腾讯主源，新浪/东财自动兜底，来自 data_fetcher.MarketDataFetcher）；
    3. 交给 PaperTrader 逐只对比计划点位，生成【触发买入】【触发止损警报】【触发止盈】等事件并落库；
    4. 记录当日模拟权益曲线，统计累计模拟胜率、收益率、盈亏比；
    5. 输出高亮控制台报告 + Markdown/JSON 报告文件。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from ashare_planner.storage.db import Storage

from .simulator import PaperTrader

LEVEL_STYLE = {
    "buy": ("【触发买入】", "\033[1;92m"),      # 亮绿
    "danger": ("【触发止损警报】", "\033[1;91m"),  # 亮红
    "success": ("【触发止盈】", "\033[1;93m"),    # 亮黄
    "warning": ("【提示】", "\033[1;96m"),
    "info": ("【信息】", "\033[0;37m"),
}
_RESET = "\033[0m"
BOLD = "\033[1m"


def colorize(text: str, level: str, *, use_color: bool = True) -> str:
    _, color = LEVEL_STYLE.get(level, LEVEL_STYLE["info"])
    return f"{color}{text}{_RESET}" if use_color else text


class PlanTracker:
    """盘后追踪与复盘。"""

    def __init__(self, config: dict[str, Any], storage: Storage, fetcher: Any = None, logger: logging.Logger | None = None):
        self.config = config
        self.storage = storage
        self.fetcher = fetcher
        self.logger = logger or logging.getLogger("ashare_planner.tracker")
        self.trader = PaperTrader(config, storage)
        self.last_report: dict[str, Any] | None = None

    def _fetch_prices(self, codes: list[str], use_cache: bool) -> dict[str, float]:
        if not codes or self.fetcher is None:
            return {}
        prices: dict[str, float] = {}
        try:
            df = self.fetcher.fetch_quotes(codes, use_cache=use_cache)
            for row in df.to_dict("records"):
                px = row.get("price")
                if px is not None and px > 0:
                    prices[str(row["code"]).zfill(6)] = float(px)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("盘后行情拉取失败: %s", exc)
        return prices

    def _fetch_quotes_detail(self, codes: list[str], use_cache: bool) -> dict[str, dict[str, Any]]:
        """拉取行情明细（现价/开盘/最高/最低/昨收/涨幅/量比等），供 V2.2 隔夜高开过滤与做T判断使用。"""
        if not codes or self.fetcher is None:
            return {}
        out: dict[str, dict[str, Any]] = {}
        try:
            df = self.fetcher.fetch_quotes(codes, use_cache=use_cache)
            for row in df.to_dict("records"):
                code = str(row.get("code", "")).zfill(6)
                px = row.get("price")
                try:
                    px = float(px)
                except (TypeError, ValueError):
                    continue
                if px <= 0:
                    continue
                out[code] = {k: row.get(k) for k in ("open", "high", "low", "prev_close", "change_pct", "volume_ratio", "turnover_rate", "amplitude", "amount", "source", "quote_time")} | {"price": px}
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("行情明细拉取失败: %s", exc)
        return out

    def run_daily(self, trade_date: str | None = None, *, prices: dict[str, float] | None = None, ma20: dict[str, float] | None = None,
                  use_cache: bool = True, quotes: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
        """执行一次盘后追踪。prices/ma20/quotes 可注入（测试或补数据）；否则自动拉取最新行情。
        quotes（V2.2）：{code: {open, high, low, prev_close, change_pct, ...}}，用于隔夜高开过滤（开盘涨幅 > 2.5% 作废 breakout 追高触发价）。"""
        date = trade_date or datetime.now().strftime("%Y-%m-%d")
        plans = self.storage.get_active_plans()
        # 手动录入的模拟持仓（无交易计划）：也纳入每日追踪（止损/止盈/移动止盈检查）
        plan_ids = {p["plan_id"] for p in plans}
        for pos in self.storage.get_positions("holding"):
            if pos.get("manual") and pos["plan_id"] not in plan_ids:
                plans.append({"plan_id": pos["plan_id"], "code": pos["code"], "name": pos["name"], "manual": True,
                              "entry_trigger_price": pos.get("entry_trigger_price") or pos.get("avg_cost"),
                              "entry_range_high": pos.get("entry_range_high") or pos.get("avg_cost"),
                              "stop_loss_price": pos.get("stop_loss_price"), "metrics": {}, "trailing_stop": pos.get("trailing") or {}})
        injected = dict(prices or {})
        codes = [p["code"] for p in plans]
        fetched = self._fetch_prices([c for c in codes if c not in injected], use_cache=use_cache) if plans else {}
        all_prices = {**fetched, **injected}
        # V2.2 行情明细（含开盘/昨收）：调用方注入 quotes 优先；否则对需要判断的代码拉取一次明细
        quote_map: dict[str, dict[str, Any]] = dict(quotes or {})
        if not quote_map and self.fetcher is not None and plans:
            quote_map = self._fetch_quotes_detail(codes, use_cache=use_cache)
        # 仅当调用方未提供 ma20 且计划未记录时，才尝试从日K补 MA20（失败不影响追踪）
        ma20_map = dict(ma20 or {})
        if not ma20 and self.fetcher is not None:
            for p in plans:
                if p["code"] not in ma20_map and not ((p.get("metrics") or {}).get("ma20")):
                    try:
                        bars = self.fetcher.fetch_daily_bars(p["code"], count=40, use_cache=True)
                        if bars is not None and not bars.empty and "ma20" in bars.columns:
                            val = bars["ma20"].iloc[-1]
                            if val == val:
                                ma20_map[p["code"]] = float(val)
                    except Exception:  # noqa: BLE001
                        pass
        all_events: list[dict[str, Any]] = []
        per_plan: list[dict[str, Any]] = []
        for plan in plans:
            code = plan["code"]
            px = all_prices.get(code)
            if px is None:
                self.logger.warning("缺少最新价，跳过 %s %s", code, plan["name"])
                per_plan.append({"plan_id": plan["plan_id"], "code": code, "name": plan["name"], "price": None, "events": []})
                continue
            plan_ma20 = ma20_map.get(code)
            if plan_ma20 is None:
                plan_ma20 = (plan.get("metrics") or {}).get("ma20")
            events = self.trader.process(plan, float(px), date, ma20=plan_ma20, quote=quote_map.get(code))
            for ev in events:
                ev["inserted"] = self.storage.add_event(ev)
            all_events.extend(events)
            per_plan.append({"plan_id": plan["plan_id"], "code": code, "name": plan["name"], "price": float(px), "events": events})
        # 观察中且计划股数为 0 的标的也计入 watching；已清仓的从持仓移除
        equity_point = self.trader.snapshot_equity(date, all_prices)
        stats = self.trader.statistics(all_prices)
        curve = self.storage.get_equity_curve()
        report = {
            "trade_date": date, "created_at": datetime.now().isoformat(timespec="seconds"),
            "prices": all_prices, "plans": per_plan, "events": all_events,
            "equity": equity_point, "stats": stats, "equity_curve": curve,
            "missing_codes": [p["code"] for p in plans if p["code"] not in all_prices],
        }
        self.storage.save_tracker_run(date, len(all_prices), len(all_events), report)
        self.last_report = report
        return report

    # ---------- 手动模拟持仓 ----------
    def add_manual_position(self, code: str, name: str, shares: int, cost_price: float, **kwargs: Any) -> dict[str, Any]:
        """界面/CLI 手动录入模拟持仓；若给了最新价则同时用于当日估值。"""
        return self.trader.add_manual_position(code, name, shares, cost_price, **kwargs)

    def fetch_latest_quote(self, codes: list[str], *, use_cache: bool = False) -> dict[str, dict[str, Any]]:
        """实时拉取最新行情（腾讯主源，新浪自动兜底），返回 {code: {price, name, change_pct, source, time}}。

        失败时返回空字典（调用方回退到已有价格或成本价），不抛异常。
        """
        codes = [str(c).zfill(6) for c in codes if str(c).strip()]
        if not codes or self.fetcher is None:
            return {}
        try:
            df = self.fetcher.fetch_quotes(codes, use_cache=use_cache)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("实时行情拉取失败（回退已有价格）: %s", exc)
            return {}
        out: dict[str, dict[str, Any]] = {}
        for row in df.to_dict("records"):
            code = str(row.get("code", "")).zfill(6)
            px = row.get("price")
            try:
                px = float(px)
            except (TypeError, ValueError):
                continue
            if px > 0:
                out[code] = {"code": code, "price": px, "name": str(row.get("name") or ""), "change_pct": row.get("change_pct"),
                             "source": str(row.get("source") or ""), "time": str(row.get("quote_time") or row.get("fetched_at") or "")}
        return out

    def apply_latest_prices(self, prices: dict[str, dict[str, Any] | float], *, trade_date: str | None = None) -> list[str]:
        """把最新行情写入所有持仓（holding）的 last_price，更新最高收盘与当日权益快照。

        只更新估值，不触发任何买卖（买卖由 run_daily 按收盘价规则处理）。返回被更新的代码列表。
        """
        from datetime import datetime

        if not prices:
            return []
        updated: list[str] = []
        date = trade_date or datetime.now().strftime("%Y-%m-%d")
        plain: dict[str, float] = {}
        for st in self.storage.get_positions("holding"):
            code = st["code"]
            info = prices.get(code)
            px = info.get("price") if isinstance(info, dict) else info
            try:
                px = float(px)
            except (TypeError, ValueError):
                continue
            if px <= 0:
                continue
            import time as _time

            st["last_price"] = px
            # 名称缺失（手动录入时只填了代码）则用实时行情返回的名称补全
            qname = str(info.get("name") or "") if isinstance(info, dict) else ""
            if qname and (not st.get("name") or st.get("name") == code):
                st["name"] = qname
            peak = st.get("peak_close")
            if peak is None or px > float(peak):
                st["peak_close"] = px
            st["price_updated_at"] = datetime.now().isoformat(timespec="seconds")
            st["price_ts"] = _time.time()
            st["price_source"] = str(info.get("source") or "") if isinstance(info, dict) else ""
            self.storage.save_position(st["plan_id"], st)
            plain[code] = px
            updated.append(code)
        if plain:
            self.trader.snapshot_equity(date, plain)
        return updated

    # ---------- 输出 ----------
    def render_console(self, report: dict[str, Any], *, use_color: bool = True) -> str:
        """高亮控制台报告：买入/止损/止盈用不同颜色与标签突出显示。"""
        bold = (lambda s: f"{BOLD}{s}{_RESET}") if use_color else (lambda s: s)
        lines: list[str] = []
        lines.append(bold(f"════════ 盘后持仓追踪复盘  {report['trade_date']} ════════"))
        stats = report["stats"]
        lines.append(f"模拟账户：初始资金 {stats['initial_capital']:,.2f} | 现金 {stats['cash']:,.2f} | 持仓市值 {stats['market_value']:,.2f} | 总权益 {stats['equity']:,.2f}")
        win_rate = f"{stats['win_rate_pct']:.2f}%" if stats["win_rate_pct"] is not None else "暂无已清仓样本"
        pf = stats["profit_factor"]
        pf_text = "∞" if pf == float("inf") else (f"{pf:.2f}" if pf is not None else "-")
        lines.append(f"累计收益：总收益率 {stats['total_return_pct']:+.2f}% | 已实现盈亏 {stats['realized_pnl']:+,.2f} | 浮动盈亏 {stats['unrealized_pnl']:+,.2f} | 累计模拟胜率 {win_rate}（{stats['win_count']} 胜 / {stats['loss_count']} 负，共 {stats['closed_count']} 笔清仓）| 盈亏比 {pf_text}")
        lines.append(f"持仓 {stats['holding_count']} 只，观察中 {stats['watching_count']} 只")
        lines.append("")
        for item in report["plans"]:
            code, name, px = item["code"], item["name"], item["price"]
            if px is None:
                lines.append(f"⚠ {code} {name}：缺少最新行情，跳过")
                continue
            evs = item.get("events") or []
            head = f"{code} {name}  收盘/最新价 {px:.2f}"
            if not evs:
                lines.append(f"  {head}：今日已处理或无变化")
                continue
            for ev in evs:
                label, _ = LEVEL_STYLE.get(ev["level"], LEVEL_STYLE["info"])
                body = f"{label} {head}｜{ev['message']}" if ev["level"] != "info" else f"{label} {head}｜{ev['message']}"
                lines.append("  " + colorize(body, ev["level"], use_color=use_color))
        lines.append("")
        # 当日事件汇总（去重后按类型高亮）
        important = [e for e in report["events"] if e["level"] in ("buy", "danger", "success")]
        if important:
            lines.append(bold("── 当日提醒汇总 ──"))
            for e in important:
                label, _ = LEVEL_STYLE[e["level"]]
                lines.append(colorize(f"{label} {e['event_date']} {e['code']} {e['name']}：{e['message']}", e["level"], use_color=use_color))
        else:
            lines.append("── 当日无【触发买入】/【触发止损警报】/【触发止盈】事件 ──")
        if report.get("missing_codes"):
            lines.append(f"⚠ 行情缺失：{', '.join(report['missing_codes'])}")
        lines.append("")
        lines.append("提示：以上为基于收盘价的模拟追踪，不构成投资建议；实盘请以券商行情为准。")
        return "\n".join(lines)

    def render_markdown(self, report: dict[str, Any]) -> str:
        stats = report["stats"]
        lines = [f"# 盘后持仓追踪复盘（{report['trade_date']}）", ""]
        lines.append("## 一、当日提醒（高亮）")
        lines.append("")
        important = [e for e in report["events"] if e["level"] in ("buy", "danger", "success")]
        if important:
            lines.append("| 类型 | 代码 | 名称 | 价格 | 说明 |")
            lines.append("|---|---|---|---:|---|")
            for e in important:
                label, _ = LEVEL_STYLE[e["level"]]
                lines.append(f"| **{label}** | {e['code']} | {e['name']} | {e['price']:.2f} | {e['message']} |")
        else:
            lines.append("当日无【触发买入】/【触发止损警报】/【触发止盈】事件。")
        lines.append("")
        lines.append("## 二、逐只计划追踪状态")
        lines.append("")
        lines.append("| 代码 | 名称 | 最新价 | 状态 | 事件 |")
        lines.append("|---|---|---:|---|---|")
        for item in report["plans"]:
            evs = item.get("events") or []
            types = "、".join(sorted({e["event_type"] for e in evs})) if evs else "-"
            px = f"{item['price']:.2f}" if item["price"] is not None else "缺失"
            state = "已触发" if any(e["level"] in ("buy", "danger", "success") for e in evs) else "持续跟踪"
            lines.append(f"| {item['code']} | {item['name']} | {px} | {state} | {types} |")
        lines.append("")
        lines.append("## 三、模拟账户与累计统计")
        lines.append("")
        lines.append(f"- 初始资金：{stats['initial_capital']:,.2f} 元；现金：{stats['cash']:,.2f} 元；持仓市值：{stats['market_value']:,.2f} 元；总权益：{stats['equity']:,.2f} 元")
        lines.append(f"- 累计收益率：**{stats['total_return_pct']:+.2f}%**；已实现盈亏：{stats['realized_pnl']:+,.2f} 元；浮动盈亏：{stats['unrealized_pnl']:+,.2f} 元")
        win_rate = f"{stats['win_rate_pct']:.2f}%" if stats["win_rate_pct"] is not None else "暂无已清仓样本"
        lines.append(f"- 累计模拟胜率：**{win_rate}**（{stats['win_count']} 胜 / {stats['loss_count']} 负，共 {stats['closed_count']} 笔清仓）；平均盈利 {stats['avg_win']}；平均亏损 {stats['avg_loss']}；盈亏比 {stats['profit_factor']}")
        lines.append("")
        lines.append("## 四、模拟收益曲线")
        lines.append("")
        lines.append("| 日期 | 现金 | 持仓市值 | 总权益 | 累计收益率 | 已实现盈亏 | 浮动盈亏 | 持仓数 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for p in report["equity_curve"]:
            lines.append(f"| {p['trade_date']} | {p['cash']:.2f} | {p['market_value']:.2f} | {p['equity']:.2f} | {p['total_return_pct']:+.2f}% | {p['realized_pnl']:+.2f} | {p['unrealized_pnl']:+.2f} | {p['open_positions']} |")
        lines.append("")
        lines.append("> 说明：模拟交易按收盘价触发信号，买入价上浮/卖出价下调 5bp 滑点，佣金双边万 2.5（最低 5 元），过户费双边十万分之一，印花税卖出万 5。仅用于个人研究与模拟追踪，不构成投资建议。")
        lines.append("")
        return "\n".join(lines)
