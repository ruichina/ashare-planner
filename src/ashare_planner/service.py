"""应用服务层：串联数据采集、选股、交易计划、持久化与盘后追踪（第四步实现）。

对 main.py 命令行与后续 UI 提供统一方法：
    run_daily_screen()     今日选股与生成计划
    run_after_close_track() 盘后持仓追踪复盘
    test_data_sources()    测试数据源连通性
    show_status()          查看当前计划与模拟账户概况
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from ashare_planner.config import PROJECT_ROOT, load_config
from ashare_planner.data_fetcher import MarketDataFetcher, normalize_symbol
from ashare_planner.screener import ScreenerEngine
from ashare_planner.storage import Storage
from ashare_planner.tracker import PlanTracker
from ashare_planner.trade_planner import TradePlanner, evaluate_market_regime


class AppService:
    """本地应用服务（同步调用；CLI 菜单与脚本直接使用）。"""

    def __init__(self, config: dict[str, Any] | None = None, *, root: str | Path | None = None, logger: logging.Logger | None = None):
        self.root = Path(root) if root else PROJECT_ROOT
        self.config = config or load_config(self.root / "config.yaml")
        self.logger = logger or logging.getLogger("ashare_planner")
        self.fetcher = MarketDataFetcher(self.config, cache_dir=str(self.root / self.config.get("paths", {}).get("cache_dir", "data/cache")), logger=self.logger)
        sqlite_cfg = self.config.get("storage", {}).get("sqlite", {})
        db_file = sqlite_cfg.get("file") or self.config.get("paths", {}).get("database_file") or "data/db/stock_planner.sqlite3"
        db_path = Path(db_file)
        if not db_path.is_absolute():
            db_path = self.root / db_path
        sim_cfg = self.config.get("tracker", {}).get("simulation", {})
        self.storage = Storage(db_path, initial_capital=float(sim_cfg.get("initial_capital", 100000.0)), busy_timeout_ms=int(sqlite_cfg.get("busy_timeout_ms", 5000)))
        self.screener = ScreenerEngine(self.config, self.fetcher, logger=self.logger)
        self.planner = TradePlanner(self.config)
        self.tracker = PlanTracker(self.config, self.storage, self.fetcher, logger=self.logger)

    def close(self) -> None:
        self.storage.close()

    def apply_config(self, new_config: dict[str, Any]) -> None:
        """运行中热更新配置：重建依赖配置的组件（数据源/选股/计划/追踪），保留存储连接。

        用于界面「设置」保存后立即生效，首页、交易计划、模拟持仓无需重启程序即可按新参数计算。
        """
        self.config = new_config
        self.fetcher = MarketDataFetcher(new_config, cache_dir=str(self.root / new_config.get("paths", {}).get("cache_dir", "data/cache")), logger=self.logger)
        self.screener = ScreenerEngine(new_config, self.fetcher, logger=self.logger)
        self.planner = TradePlanner(new_config)
        self.tracker = PlanTracker(new_config, self.storage, self.fetcher, logger=self.logger)
        self.sync_simulation_settings(new_config)

    def sync_simulation_settings(self, new_config: dict[str, Any]) -> None:
        """把 tracker.simulation.initial_capital 同步到模拟账户（未持仓时调整初始资金基准）。

        - 没有任何持仓/已清仓记录时：直接重置初始资金，首页总权益随之更新为新资金；
        - 已有交易记录时：保留现有账户与持仓，仅在日志中提示初始资金变更只影响新账户。
        """
        sim = new_config.get("tracker", {}).get("simulation", {})
        capital = float(sim.get("initial_capital", 100000.0))
        if capital <= 0:
            return
        positions = self.storage.get_positions()
        has_history = any(p.get("status") in ("holding", "closed") for p in positions)
        account = self.storage.get_account()
        if not has_history:
            if abs(account["initial_capital"] - capital) > 1e-6 or abs(account["cash"] - capital) > 1e-6:
                self.storage.update_account(capital, 0.0)
                self.storage._execute("UPDATE account SET initial_capital=? WHERE id=1", (capital,))
        elif abs(account["initial_capital"] - capital) > 1e-6:
            self.logger.warning("已有模拟持仓/交易记录，初始资金变更（%.2f -> %.2f）不会追溯已有账户；如需重置请先清空模拟数据。", account["initial_capital"], capital)

    # ---------- 通用 ----------
    def _now(self) -> datetime:
        return datetime.now()

    def _export_dir(self, sub: str) -> Path:
        base = self.config.get("tracker", {}).get("review", {}).get("export_dir") or "data/exports"
        path = Path(base)
        if not path.is_absolute():
            path = self.root / path
        path = path / sub
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _write_text(self, path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8")

    def _json_default(self, obj: Any) -> Any:
        if hasattr(obj, "item"):
            return obj.item()
        if hasattr(obj, "isoformat"):
            return obj.isoformat()
        return str(obj)

    # ---------- 大盘环境 ----------
    def market_regime(self, *, use_cache: bool = True) -> dict[str, Any]:
        mf = self.config.get("trade_planner", {}).get("market_filter", {})
        code = mf.get("benchmark_code", "sh000001")
        try:
            bars = self.fetcher.fetch_index_daily_bars(code, count=80, use_cache=use_cache)
            regime = evaluate_market_regime(bars, self.config)
            regime["source"] = str(bars["source"].iloc[-1]) if "source" in bars.columns and len(bars) else ""
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("大盘指数获取失败: %s", exc)
            regime = evaluate_market_regime([], self.config)
        # v2 市场广度（指数趋势一致性 + 全市场涨跌家数/涨跌停/成交额）：附加到 regime 供计划与界面展示
        try:
            from ashare_planner.screener.market_context import MarketContext

            strat = self.config.get("screener", {}).get("strategies", {}).get("mainline_leader_v2", {})
            if strat.get("market", {}).get("enabled", True):
                ctx = MarketContext(self.config, self.fetcher, logger=self.logger, use_cache=use_cache)
                snap = self.fetcher.fetch_market_snapshot(use_cache=True)
                market = ctx.load_market(snapshot=snap)
                regime["v2_market"] = {"regime": market.get("regime"), "score": market.get("score"), "allow_long": market.get("allow_long"),
                                       "summary": market.get("summary"), "block_reasons": market.get("block_reasons"),
                                       "breadth": market.get("breadth"), "indices": market.get("indices"),
                                       # V2.2：量能比、炸板率、情绪熔断信号（force_dip_only 由计划层强制转为低吸）
                                       "volume_ratio_5d": market.get("volume_ratio_5d"), "broken_board_rate": market.get("broken_board_rate"),
                                       "force_dip_only": bool(market.get("force_dip_only")), "dip_only_reasons": market.get("dip_only_reasons") or []}
                # 把情绪熔断信号透传给计划层（不禁止开仓，只禁止 breakout 追高）
                regime["force_dip_only"] = bool(market.get("force_dip_only"))
                regime["volume_ratio_5d"] = market.get("volume_ratio_5d")
                regime["broken_board_rate"] = market.get("broken_board_rate")
                # 市场广度不满足做多条件时，即便指数在 MA20 上方也禁止新开仓（降为 reduce/empty）
                if not market.get("allow_long", True):
                    regime["allow_new_positions"] = False
                    regime["state"] = "empty" if regime.get("state") == "empty" else "reduce"
                    regime["max_total_position_pct"] = 0.0
                    regime["v2_blocked"] = True
                    regime["label"] = f"{regime.get('label', '')} · 市场广度不足（禁止新开仓）"
                    regime["advice"] = (regime.get("advice", "") + f" 但 v2 市场广度不满足做多条件：{'；'.join(market.get('block_reasons') or [])}，今日禁止新开仓。").strip()
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("市场广度计算失败（不影响指数趋势判断）: %s", exc)
        return regime

    # ---------- 1) 今日选股与生成计划 ----------
    def run_daily_screen(self, *, trade_date: str | None = None, use_cache: bool = True, attach_sector: bool = True) -> dict[str, Any]:
        """全市场选股 -> 大盘环境 -> 生成交易计划 -> 落库 SQLite -> 导出 Markdown/CSV。"""
        date = trade_date or self._now().strftime("%Y-%m-%d")
        regime = self.market_regime(use_cache=use_cache)
        candidates = self.screener.run(use_cache=use_cache, attach_sector=attach_sector)
        stats = dict(self.screener.last_stats)
        stats["regime"] = regime
        batch_id = f"{date}@{self._now().strftime('%Y%m%d%H%M%S%f')}"
        stats["batch_id"] = batch_id
        records: list[dict[str, Any]] = []
        if candidates is not None and not candidates.empty:
            records = candidates.to_dict("records")
        # v2：把市场环境是否允许做多写入候选 metrics，交易计划据此禁止新开仓
        v2_blocked = bool(stats.get("market_blocked") or (regime.get("v2_market") and not regime.get("allow_new_positions", True)))
        for rec in records:
            m = rec.get("metrics")
            if isinstance(m, dict) and m.get("stage") is not None:
                m["market_blocked"] = v2_blocked or bool(m.get("watch_only"))
                # V2.2 情绪熔断：force_dip_only 透传到每个候选（计划层据此禁止 breakout，仅允许低吸）
                if regime.get("force_dip_only") or stats.get("market", {}).get("force_dip_only"):
                    m["force_dip_only"] = True
        # 研究用观察名单（市场禁止做多时的降级输出）：只保存为候选观察，不生成交易计划、不占资金
        watch_records = [r for r in records if (r.get("metrics") or {}).get("watch_only")]
        plan_records = [r for r in records if not (r.get("metrics") or {}).get("watch_only")]
        stats["watchlist_count"] = len(watch_records)
        stats["actionable_pool"] = len(plan_records)
        records = plan_records
        all_records = list(plan_records) + list(watch_records)
        # 保存选股结果（覆盖当日；含研究用观察名单）
        self.storage.save_screen_run(date, all_records, stats, batch_id=batch_id)
        # V2.5-Pro：先归档所有旧批次/旧交易日未触发的计划，再读取活跃计划生成今日组合。
        # 否则前几天的 watching 旧票会占用今日仓位/风险预算，且同日重跑会误把旧批次计划当作“已有活跃计划”沿用。
        try:
            self.storage.expire_plans_before(date, batch_id)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("旧计划过期标记失败（不影响本次选股）: %s", exc)
        # 生成交易计划：只为可执行候选生成；观察名单不生成计划、不占资金
        existing = self.storage.get_active_plans()
        plans = self.planner.build_plans(records, regime, existing_plans=existing)
        stats["actionable_count"] = sum(1 for p in plans if p.get("actionable"))
        self.storage.save_screen_run(date, all_records, stats, batch_id=batch_id)
        saved = self.storage.save_plans(date, plans, batch_id=batch_id)
        saved_map = {s["code"]: s for s in saved}
        for p in plans:
            info = saved_map.get(p["code"], {})
            p["plan_id"] = info.get("plan_id", p.get("plan_id", f"{p['code']}@{p.get('trade_date') or date}"))
            p["saved_status"] = info.get("status", "")
            if info.get("status") == "existing":
                p["notes"] = list(p.get("notes") or []) + ["该代码已有活跃计划（watching/holding），沿用原计划，不重复建仓。"]
        # 导出报告
        export_dir = self._export_dir("reports")
        summary_md = self.planner.render_summary(plans, regime)
        watch_md = ""
        if watch_records:
            mkt = stats.get("market") or {}
            watch_md = "\n## 研究用观察名单（市场环境不满足做多条件，今日不可执行，仅供跟踪）\n\n"
            watch_md += f"- 市场环境：{mkt.get('regime')}（{mkt.get('summary', '')}）；限制：{'；'.join(mkt.get('block_reasons') or []) or '市场广度不足'}\n"
            watch_md += f"- 观察口径：强度榜靠前行业（{'、'.join(stats.get('watchlist_industries') or stats.get('mainline_industries') or [])}）内通过个股趋势/量价/风险收益筛选的标的；不生成交易计划、不分配仓位、不进入模拟买入。\n\n"
            watch_md += "| 排名 | 代码 | 名称 | 收盘 | 评分 | 阶段 | 行业 | 20日相对沪深300% | 止损幅度% | 盈亏比 | 说明 |\n|---:|---|---|---:|---:|---|---|---:|---:|---:|---|\n"
            for i, r in enumerate(watch_records, start=1):
                m = r.get("metrics") or {}
                watch_md += f"| {i} | {r['code']} | {r['name']} | {r.get('price', 0):.2f} | {r.get('score', 0):.1f} | {m.get('stage_label', '')} | {m.get('sw_industry', '')} | {m.get('excess_market', 0):+.1f} | {m.get('stop_pct', 0):.1f} | {m.get('risk_reward', 0):.2f} | 仅观察 |\n"
            watch_md += "\n"
        detail_md = "\n\n---\n\n".join(self.planner.render_markdown(p) for p in plans) if plans else "今日无可执行交易计划。\n"
        report = summary_md + watch_md + "\n" + detail_md + "\n\n> 本报告仅用于个人研究与模拟追踪，不构成投资建议。\n"
        report_path = export_dir / f"daily_plan_{date}.md"
        self._write_text(report_path, report)
        if all_records:
            cand_rows = []
            for r in all_records:
                m = r.get("metrics") or {}
                row = {k: v for k, v in r.items() if k not in ("metrics", "reasons")}
                row.update({"watch_only": bool(m.get("watch_only")), "sector": m.get("sw_industry") or m.get("sector_name", ""), "stage": m.get("stage_label", ""), "atr_pct": m.get("atr_pct"),
                            "stop_pct": m.get("stop_pct"), "risk_reward": m.get("risk_reward"), "expected_value_pct": m.get("expected_value_pct"),
                            "market_regime": m.get("market_regime", ""), "market_score": m.get("market_score"), "sector_score": m.get("sector_strength_score"),
                            "sub_scores": json.dumps(m.get("sub_scores") or {}, ensure_ascii=False)})
                cand_rows.append(row)
            pd.DataFrame(cand_rows).to_csv(export_dir / f"candidates_{date}.csv", index=False, encoding="utf-8-sig")
        plan_rows = []
        for p in plans:
            t = p.get("take_profit_targets") or []
            plan_rows.append({
                "plan_id": p.get("plan_id"), "code": p["code"], "name": p["name"], "trade_date": p.get("trade_date"), "score": p.get("score"),
                "price": p.get("current_price"), "trigger": p.get("entry_trigger_price"), "range_low": p.get("entry_range_low"), "range_high": p.get("entry_range_high"),
                "stop_loss": p.get("stop_loss_price"), "stop_loss_pct": p.get("stop_loss_pct"), "rr": p.get("risk_reward_ratio"),
                "target1": t[0]["price"] if len(t) > 0 else None, "target2": t[1]["price"] if len(t) > 1 else None, "target3": t[2]["price"] if len(t) > 2 else None,
                "allocated_pct": p.get("allocated_position_pct"), "total_shares": p.get("total_shares"), "actionable": p.get("actionable"), "saved_status": p.get("saved_status"),
            })
        if plan_rows:
            pd.DataFrame(plan_rows).to_csv(export_dir / f"plans_{date}.csv", index=False, encoding="utf-8-sig")
        return {"trade_date": date, "regime": regime, "stats": stats, "candidates": all_records, "plans": plans, "watchlist": watch_records,
                "report_path": str(report_path), "saved": saved, "batch_id": batch_id}

    # ---------- 2) 盘后持仓追踪复盘 ----------
    def run_after_close_track(self, *, trade_date: str | None = None, prices: dict[str, float] | None = None, use_cache: bool = True, write_report: bool = True, print_console: bool = True, use_color: bool = True) -> dict[str, Any]:
        date = trade_date or self._now().strftime("%Y-%m-%d")
        report = self.tracker.run_daily(date, prices=prices, use_cache=use_cache)
        if write_report:
            export_dir = self._export_dir("reports")
            md_path = export_dir / f"daily_track_{date}.md"
            self._write_text(md_path, self.tracker.render_markdown(report))
            alerts_dir = self._export_dir("alerts")
            important = [e for e in report["events"] if e["level"] in ("buy", "danger", "success")]
            self._write_text(alerts_dir / f"alerts_{date}.json", json.dumps({"trade_date": date, "alerts": important, "stats": report["stats"]}, ensure_ascii=False, indent=2, default=self._json_default))
            report["report_path"] = str(md_path)
        # 控制台高亮输出（调用方可选择自行渲染）
        if print_console:
            print(self.tracker.render_console(report, use_color=use_color))
        return report

    # ---------- 3) 测试数据源连通性 ----------
    def test_data_sources(self, codes: list[str] | None = None) -> list[dict[str, Any]]:
        """逐源实测实时行情、日K、资金流、指数与全市场快照，返回每项测试结果。"""
        import time

        codes = codes or ["600519", "000001", "300750"]
        results: list[dict[str, Any]] = []

        def record(source: str, item: str, fn: Any) -> None:
            started = time.time()
            try:
                detail = fn()
                results.append({"source": source, "item": item, "ok": True, "elapsed": round(time.time() - started, 2), "detail": detail})
            except Exception as exc:  # noqa: BLE001
                results.append({"source": source, "item": item, "ok": False, "elapsed": round(time.time() - started, 2), "detail": f"{type(exc).__name__}: {exc}"})

        sources = self.fetcher._sources
        for name, label in (("tencent", "腾讯"), ("sina", "新浪")):
            src = sources.get(name)
            if src is None:
                results.append({"source": label, "item": "实时行情", "ok": False, "elapsed": 0.0, "detail": "未启用"})
                continue
            record(label, "实时行情(批量)", lambda s=src: self._summarize_quotes(s.fetch_quotes(codes), s.name))
        for name, label in (("tencent", "腾讯"), ("sina", "新浪")):
            src = sources.get(name)
            if src is None:
                continue
            record(label, "日K线(600519)", lambda s=src: self._summarize_bars(s.fetch_daily_bars("600519", count=120)))
        # 深度数据：全部走新浪（稳定）；东财不再参与主流程
        record("新浪", "资金流向(600519)", lambda: self._summarize_flow(self.fetcher.fetch_fund_flow("600519", count=5, use_cache=False).to_dict("records")))
        record("新浪", "所属行业板块(600519)", lambda: self._summarize_stock_sector(self.fetcher.fetch_stock_sectors("600519", use_cache=False)))
        record("新浪", "行业板块涨幅榜", lambda: self._summarize_sector_list(self.fetcher.fetch_sector_list(100, use_cache=False)))
        record("指数", "上证指数日K(sh000001)", lambda: self._summarize_index(self.fetcher.fetch_index_daily_bars("sh000001", 80, use_cache=False)))
        record("全市场", "全市场快照", lambda: self._summarize_snapshot(self.fetcher.fetch_market_snapshot(use_cache=True)))
        return results

    @staticmethod
    def _summarize_quotes(rows: list[dict[str, Any]], source: str) -> str:
        if not rows:
            raise RuntimeError("返回空")
        return f"{len(rows)} 只；示例 " + "；".join(f"{r['name']} {r['price']}" for r in rows[:3])

    @staticmethod
    def _summarize_bars(rows: list[dict[str, Any]]) -> str:
        if not rows:
            raise RuntimeError("返回空")
        last = rows[-1]
        return f"{len(rows)} 根，最新 {last['date']} 收盘 {last['close']}（{last.get('adjust', '')}）"

    @staticmethod
    def _summarize_flow(rows: list[dict[str, Any]]) -> str:
        if not rows:
            raise RuntimeError("返回空")
        last = rows[-1]
        return f"{len(rows)} 行，{last['date']} 主力净流入 {last['main_net_inflow']:,.0f} 元"

    @staticmethod
    def _summarize_stock_sector(df: Any) -> str:
        if df is None or df.empty:
            raise RuntimeError("返回空")
        row = df.iloc[0]
        chg = row.get("sector_change_pct")
        return f"{row.get('sector_name')}  涨幅 {chg:+.2f}%  排名 {row.get('sector_rank')}（{row.get('source')}）" if chg is not None else f"{row.get('sector_name')}（涨幅缺失）"

    @staticmethod
    def _summarize_sector_list(df: Any) -> str:
        if df is None or df.empty:
            raise RuntimeError("返回空")
        top = "、".join(f"{r['sector_name']} {r['change_pct']:+.2f}%" for r in df.head(3).to_dict("records"))
        return f"{len(df)} 个行业，涨幅居前：{top}"

    @staticmethod
    def _summarize_dragon_tiger(rows: list[dict[str, Any]]) -> str:
        if not rows:
            raise RuntimeError("返回空（可能当日无龙虎榜或日期格式不符）")
        return f"{len(rows)} 条，示例 {rows[0].get('name', '')} 净买入 {rows[0].get('net_buy_amt', 0):,.0f} 元"

    @staticmethod
    def _summarize_index(bars: Any) -> str:
        if bars is None or len(bars) == 0:
            raise RuntimeError("返回空")
        last = bars.iloc[-1]
        return f"{len(bars)} 根，{str(last['date'])[:10]} 收盘 {float(last['close']):.2f}（{last['source']}）"

    @staticmethod
    def _summarize_snapshot(df: pd.DataFrame) -> str:
        if df is None or df.empty:
            raise RuntimeError("返回空")
        return f"{len(df)} 只，来源 {df['source'].iloc[0]}，stale={bool(df['stale'].iloc[0])}"

    # ---------- 概况 ----------
    def show_status(self) -> dict[str, Any]:
        plans = self.storage.get_all_plans()
        stats = self.tracker.trader.statistics()
        return {"plans": plans, "stats": stats, "equity_curve": self.storage.get_equity_curve(), "trades": self.storage.get_trades()}
