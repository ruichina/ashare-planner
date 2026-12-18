"""窗体界面各页面构建逻辑（以 Mixin 形式混入 PlannerApp）。"""

from __future__ import annotations

import json
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from typing import Any

from . import theme as T
from .widgets import FlatButton, ScrollFrame
from .widgets2 import LogBox, MetricCard, make_tree, pack_tree

PAGE_MIXIN_MARKER = True


class PagesMixin:
    """提供 _build_page_* 与 _refresh_* 方法；依赖 PlannerApp 的字段与方法。"""

    # ================= 市场概览 =================
    def _build_page_overview(self, page: tk.Frame) -> None:
        self.page_header(page, "市场概览", "大盘均线状态 · 模拟账户 · 今日计划速览", [
            ("刷新概览", "secondary", self._refresh_overview),
            ("今日选股与计划", "primary", lambda: self._start_screen()),
        ])
        cards = tk.Frame(page, bg=T.BG)
        cards.pack(fill="x", padx=28)
        self.ov_cards = {
            "equity": MetricCard(cards, "模拟账户总权益（元）", "--", "初始资金 100,000.00", accent=True, width=220),
            "return": MetricCard(cards, "累计模拟收益率", "--", "已清仓样本 0 笔", width=205),
            "win": MetricCard(cards, "累计模拟胜率", "--", "暂无已清仓样本", width=190),
            "regime": MetricCard(cards, "大盘环境", "--", "等待刷新", width=200),
            "plans": MetricCard(cards, "活跃交易计划", "--", "可执行 0 · 观察 0", width=190),
        }
        for i, c in enumerate(self.ov_cards.values()):
            c.grid(row=0, column=i, sticky="nsew", padx=(0, 10 if i < 4 else 0), pady=(0, 12))
            cards.grid_columnconfigure(i, weight=1, uniform="ovcard")
        cards.grid_columnconfigure(0, minsize=200)

        row = tk.Frame(page, bg=T.BG)
        row.pack(fill="both", expand=True, padx=28, pady=(4, 0))
        left = self.panel(row, "今日交易计划速览", side="left", fill="both", expand=True, padx=(0, 12))
        cols = [("rank", "#", 36, "center"), ("code", "代码", 72, "center"), ("name", "名称", 100, "w"), ("price", "现价", 72, "e"),
                ("score", "评分", 60, "e"), ("trigger", "触发价", 72, "e"), ("stop", "止损价", 72, "e"),
                ("t1", "目标1", 72, "e"), ("rr", "盈亏比", 70, "e"), ("pos", "建议仓位", 80, "e"), ("state", "状态", 76, "center")]
        self.ov_tree = make_tree(left, cols, height=9)
        pack_tree(self.ov_tree)
        right = self.panel(row, "大盘均线依据", side="left", fill="y", ipadx=0, padx=(0, 0))
        right.configure(width=330)
        right.pack_propagate(False)
        self.ov_regime_title = tk.Label(right, text="--", bg=T.PANEL, fg=T.TEXT, font=(T.FONT_FAMILY, 13, "bold"), anchor="w", wraplength=294, justify="left")
        self.ov_regime_title.pack(fill="x", padx=18, pady=(6, 2))
        self.ov_regime_sub = tk.Label(right, text="", bg=T.PANEL, fg=T.ACCENT, font=T.F_BODY_B, anchor="w", wraplength=294, justify="left")
        self.ov_regime_sub.pack(fill="x", padx=18)
        self.ov_regime_detail = tk.Label(right, text="点击刷新获取大盘均线状态", bg=T.PANEL, fg=T.TEXT_DIM, font=T.F_SMALL, anchor="w", justify="left", wraplength=270)
        self.ov_regime_detail.pack(fill="x", padx=18, pady=(10, 2))
        self.ov_regime_detail.configure(font=(T.FONT_FAMILY, 8))
        tk.Frame(right, bg=T.BORDER, height=1).pack(fill="x", padx=18, pady=8)
        tk.Label(right, text="运行日志", bg=T.PANEL, fg=T.ACCENT, font=T.F_BODY_B).pack(anchor="w", padx=18)
        self.ov_log = LogBox(right, height=9, bg=T.PANEL)
        self.ov_log.pack(fill="both", expand=True, padx=14, pady=(6, 12))
        self.register_log_box(self.ov_log)
        # 下方：v2 市场环境与行业强度榜（主线识别）
        v2row = tk.Frame(page, bg=T.BG)
        v2row.pack(fill="both", expand=True, padx=28, pady=(0, 12))
        v2left = self.panel(v2row, "v2 市场广度与主线板块", side="left", fill="both", expand=True, padx=(0, 12))
        self.ov_v2_text = tk.Label(v2left, text="点击「刷新概览」加载 v2 市场环境（指数趋势一致性、全市场涨跌广度、行业强度榜）", bg=T.PANEL, fg=T.TEXT_DIM, font=(T.FONT_FAMILY, 8), anchor="w", justify="left", wraplength=640)
        self.ov_v2_text.pack(fill="x", padx=16, pady=(0, 6))
        outer_v2r = tk.Frame(v2row, bg=T.BORDER, width=400)
        outer_v2r.pack(side="left", fill="both", padx=(0, 0))
        outer_v2r.pack_propagate(False)
        v2right = tk.Frame(outer_v2r, bg=T.PANEL)
        v2right.pack(fill="both", expand=True, padx=1, pady=1)
        tk.Label(v2right, text="行业强度榜（腾讯行业排行）", bg=T.PANEL, fg=T.ACCENT, font=T.F_BODY_B).pack(anchor="w", padx=16, pady=(12, 6))
        self.ov_industry_tree = make_tree(v2right, [("rank", "#", 26, "center"), ("name", "行业", 68, "w"), ("score", "强度", 46, "e"), ("today", "当日%", 54, "e"), ("rs20", "20日超额%", 66, "e"), ("main", "主线", 40, "center")], height=8)
        pack_tree(self.ov_industry_tree)

    def _refresh_overview(self) -> None:
        if self.service is None:
            return
        self._refresh_overview_data()
        if not getattr(self, "_regime_loaded", False):
            self._load_regime_bg()
        if hasattr(self, "ov_v2_text"):
            self._load_v2_context_bg()

    def _refresh_overview_data(self) -> None:
        try:
            status = self.service.show_status()
            stats = status["stats"]
            plans = status["plans"]
            self.ov_cards["equity"].update_values(f"{stats['equity']:,.2f}", f"现金 {stats['cash']:,.2f} · 持仓 {stats['holding_count']} 只")
            self.ov_cards["return"].update_values(f"{stats['total_return_pct']:+.2f}%", f"已实现 {stats['realized_pnl']:+,.2f} · 浮动 {stats['unrealized_pnl']:+,.2f}")
            win = f"{stats['win_rate_pct']:.2f}%" if stats["win_rate_pct"] is not None else "暂无样本"
            self.ov_cards["win"].update_values(win, f"{stats['win_count']} 胜 / {stats['loss_count']} 负 / {stats['closed_count']} 清仓")
            active = [p for p in plans if p.get("status") in ("watching", "holding")]
            act = sum(1 for p in active if p.get("actionable"))
            self.ov_cards["plans"].update_values(str(len(active)), f"可执行 {act} · 观察 {len(active) - act}")
            for i in self.ov_tree.get_children():
                self.ov_tree.delete(i)
            for idx, p in enumerate(plans):
                t = p.get("take_profit_targets") or []
                self.ov_tree.insert("", "end", values=(
                    idx + 1, p["code"], p["name"], f"{p['current_price']:.2f}", f"{p.get('score') or 0:.1f}", f"{p['entry_trigger_price']:.2f}",
                    f"{p['stop_loss_price']:.2f}", f"{t[0]['price']:.2f}" if t else "-", f"{p['risk_reward_ratio']:.2f}:1",
                    f"{p['allocated_position_pct']:.2f}%", {"watching": "跟踪中", "holding": "持仓中", "closed": "已清仓"}.get(p.get("status"), p.get("status", "")),
                ), tags=("accent" if p.get("actionable") and p.get("status") == "watching" else ("dim" if p.get("status") == "closed" else ""),))
            self._apply_regime_cards()
        except Exception as exc:  # noqa: BLE001
            self.log(f"刷新概览失败：{exc}", "error")

    def _load_regime_bg(self) -> None:
        if self.service is None or getattr(self, "_regime_loading", False):
            return
        self._regime_loading = True

        def job() -> None:
            try:
                regime = self.service.market_regime(use_cache=True)
            except Exception as exc:  # noqa: BLE001
                message = str(exc)
                self.post(lambda msg=message: self._on_regime_error(msg))
            else:
                self.post(lambda reg=regime: self._on_regime(reg))
            finally:
                self._regime_loading = False

        threading.Thread(target=job, name="regime", daemon=True).start()

    def _on_regime_error(self, message: str) -> None:
        self.ov_regime_detail.configure(text=f"大盘数据获取失败：{message}\n将按数据缺失策略禁止新开仓。")

    def _on_regime(self, regime: dict[str, Any]) -> None:
        self._regime_loaded = True
        self.regime_cache = regime
        self._apply_regime_cards()

    def _load_v2_context_bg(self) -> None:
        """后台加载 v2 市场广度与行业强度榜（腾讯行业排行 + 全市场快照广度），不阻塞界面。"""
        if self.service is None or getattr(self, "_v2_ctx_loading", False):
            return
        self._v2_ctx_loading = True

        def job() -> None:
            # 轻量后台加载：不占用 run_bg 的任务槽（避免阻塞用户主动发起的选股/追踪任务），
            # 完成后通过 self.post 回到界面线程渲染。
            try:
                from ashare_planner.screener.market_context import MarketContext

                ctx = MarketContext(self.service.config, self.service.fetcher, logger=self.service.logger, use_cache=True)
                snap = self.service.fetcher.fetch_market_snapshot(use_cache=True)
                market = ctx.load_market(snapshot=snap)
                inds = ctx.load_industries()
                data = {"market": market, "industries": inds, "status": [{"name": r["name"], "is_mainline": ctx.sector_status(r["name"])["is_mainline"]} for r in inds]}
            except Exception as exc:  # noqa: BLE001
                data = {"error": f"{type(exc).__name__}: {exc}"}
            finally:
                self._v2_ctx_loading = False
            self.post(lambda payload=data: self._on_v2_context(payload))

        threading.Thread(target=job, name="v2-context", daemon=True).start()

    def _on_v2_context(self, data: dict[str, Any]) -> None:
        if not hasattr(self, "ov_v2_text"):
            return
        if data.get("error"):
            self.ov_v2_text.configure(text=f"v2 市场环境获取失败：{data['error']}")
            return
        m = data.get("market") or {}
        b = m.get("breadth") or {}
        lines = [
            f"市场状态：{m.get('regime')}｜市场评分 {m.get('score')}｜允许做多：{'是' if m.get('allow_long') else '否'}",
            f"指数趋势：上证 {m.get('benchmark', {}).get('change_pct', 0):+.2f}%（站上MA20={m.get('benchmark', {}).get('above_ma20')}）；主要指数站上MA20一致性 {m.get('trend_consistency')}",
            f"全市场广度：上涨 {b.get('up')} / 下跌 {b.get('down')} / 平盘 {b.get('flat')}（上涨占比 {float(b.get('up_ratio') or 0):.1%}，涨跌比 {b.get('advance_decline_ratio')}）；涨停 {b.get('limit_up')}、跌停 {b.get('limit_down')}；成交额 {b.get('total_amount_yi')} 亿",
        ]
        if m.get("block_reasons"):
            lines.append("禁止做多原因：" + "；".join(m["block_reasons"]))
        mainline = [x["name"] for x in data.get("status", []) if x.get("is_mainline")]
        lines.append("主线板块：" + ("、".join(mainline) if mainline else "无（无行业同时满足涨幅/相对强度/广度/资金持续条件）"))
        self.ov_v2_text.configure(text="\n".join(lines), fg=T.TEXT_DIM)
        status_map = {x["name"]: x["is_mainline"] for x in data.get("status", [])}
        for i in self.ov_industry_tree.get_children():
            self.ov_industry_tree.delete(i)
        for r in (data.get("industries") or [])[:12]:
            is_main = status_map.get(r["name"], False)
            self.ov_industry_tree.insert("", "end", values=(r.get("strength_rank"), r["name"], f"{r.get('strength_score', 0):.1f}", f"{r.get('zdf', 0):+.2f}", f"{r.get('rs_20d', 0):+.1f}", "✔" if is_main else "—"),
                                         tags=("accent" if is_main else "dim",))

    def _apply_regime_cards(self) -> None:
        regime = getattr(self, "regime_cache", None)
        if not regime:
            return
        state = regime.get("state", "unknown")
        label_map = {"risk_on": "多头（可执行）", "reduce": "跌破均线（降仓）", "empty": "破位（强制空仓）", "unknown": "数据缺失（禁开仓）"}
        card_label = label_map.get(state, state)
        if regime.get("v2_blocked"):
            card_label = "广度不足·空仓"
        self.ov_cards["regime"].update_values(card_label, f"允许总仓位 ≤ {regime.get('max_total_position_pct', 0):g}%")
        title_text = regime.get("label", state)
        if regime.get("v2_blocked"):
            title_text = "大盘站上均线 · 市场广度不足"
        self.ov_regime_title.configure(text=title_text)
        self.ov_regime_sub.configure(text=f"允许总仓位上限 {regime.get('max_total_position_pct', 0):g}% ｜ 数据源 {regime.get('source', '-')}")
        ev = regime.get("evidence") or {}
        lines = []
        if ev.get("close") is not None:
            lines.append(f"{ev.get('benchmark', '')}  {ev.get('as_of', '')}")
            lines.append(f"收盘 {ev.get('close')}   偏离 MA20 {ev.get('above_ma20_pct')}%")
            lines.append(f"MA5 {ev.get('ma5')}   MA20 {ev.get('ma20')}")
            lines.append(f"站上 MA20：{'是' if ev.get('above_ma20') else '否'}   站上 MA5：{'是' if ev.get('above_ma5') else '否'}")
        else:
            lines.append("大盘均线数据缺失。")
        lines.append("")
        lines.append(regime.get("advice", ""))
        self.ov_regime_detail.configure(text="\n".join(lines))

    # ================= 今日选股 =================
    def _build_page_screen(self, page: tk.Frame) -> None:
        self.page_header(page, "今日选股与生成计划", "v2 主线龙头：市场环境 → 主线板块 → 龙头相对强度 → 趋势阶段 → 量价行为 → 风险收益；旧版量价突破保留为基线", [
            ("开始选股", "primary", lambda: self._start_screen()),
        ])
        bar = self.panel(page, None, fill="x", padx=28, pady=(0, 10))
        inner = tk.Frame(bar, bg=T.PANEL)
        inner.pack(fill="x", padx=14, pady=10)
        tk.Label(inner, text="交易日", bg=T.PANEL, fg=T.TEXT_DIM, font=T.F_SMALL).pack(side="left")
        self.scr_date = tk.StringVar(value=datetime.now().strftime("%Y-%m-%d"))
        entry = tk.Entry(inner, textvariable=self.scr_date, bg="#0a0f15", fg=T.TEXT, insertbackground=T.ACCENT, relief="flat", font=T.F_BODY, width=12)
        entry.pack(side="left", padx=(8, 16), ipady=4)
        self.scr_no_cache = tk.BooleanVar(value=False)
        self._check(inner, "忽略缓存", self.scr_no_cache).pack(side="left", padx=(0, 12))
        self.scr_no_sector = tk.BooleanVar(value=False)
        self._check(inner, "跳过板块深度数据", self.scr_no_sector).pack(side="left", padx=(0, 12))
        self.scr_sim_outage = tk.BooleanVar(value=False)
        self._check(inner, "故障演练（东财日K/资金流降级）", self.scr_sim_outage).pack(side="left")
        self.scr_hint = tk.Label(inner, text="", bg=T.PANEL, fg=T.TEXT_DIM, font=T.F_SMALL)
        self.scr_hint.pack(side="right")
        self.scr_funnel = tk.Label(page, text="尚未执行选股", bg=T.BG, fg=T.ACCENT, font=T.F_SMALL, anchor="w")
        self.scr_funnel.pack(fill="x", padx=30)
        holder = self.panel(page, "候选股票", fill="both", expand=True, padx=28, pady=(6, 8))
        cols = [("rank", "排名", 46, "center"), ("code", "代码", 76, "center"), ("name", "名称", 110, "w"), ("price", "现价", 76, "e"),
                ("chg", "涨跌幅", 80, "e"), ("score", "评分", 60, "e"), ("rating", "评级/阶段", 112, "center"),
                ("sector", "所属板块", 150, "w"), ("sector_chg", "板块涨幅", 84, "e"), ("turnover", "换手率", 76, "e"),
                ("vr", "量比", 66, "e"), ("amount", "成交额(亿)", 90, "e"), ("ma20", "MA20", 76, "e")]
        self.scr_tree = make_tree(holder, cols, height=10)
        pack_tree(self.scr_tree)
        tk.Label(holder, text="点击某行可查看入选理由与五维评分；生成的《单票交易计划表》见「交易计划」页", bg=T.PANEL, fg=T.TEXT_FAINT, font=T.F_SMALL).pack(anchor="w", padx=16, pady=(4, 0))
        self.scr_detail = tk.Text(page, height=9, bg="#0a0f15", fg=T.TEXT, font=T.F_MONO, relief="flat", bd=0, wrap="word", padx=14, pady=10, state="disabled")
        self.scr_detail.tag_configure("accent", foreground=T.ACCENT)
        self.scr_detail.pack(fill="x", padx=28, pady=(0, 14))
        self.scr_tree.bind("<<TreeviewSelect>>", lambda _e: self._show_screen_detail())

    def _check(self, master: tk.Misc, text: str, var: tk.BooleanVar) -> tk.Checkbutton:
        return tk.Checkbutton(master, text=text, variable=var, bg=T.PANEL, fg=T.TEXT_DIM, activebackground=T.PANEL, activeforeground=T.ACCENT,
                              selectcolor="#0a0f15", font=T.F_SMALL, highlightthickness=0, bd=0, cursor="hand2")

    def _start_screen(self) -> None:
        if self.service is None or self._busy:
            if self._busy:
                self.set_status("已有任务在执行，请稍候…")
            return
        if hasattr(self, "scr_date"):
            date = self.scr_date.get().strip() or None
            no_cache = bool(self.scr_no_cache.get())
            no_sector = bool(self.scr_no_sector.get())
            simulate = bool(self.scr_sim_outage.get())
            self.scr_hint.configure(text=f"交易日 {date or '今天'} · {'忽略缓存' if no_cache else '使用缓存'}")
        else:
            date, no_cache, no_sector, simulate = None, False, False, False
        if hasattr(self, "scr_hint"):
            self._show_page("screen")

        def job() -> Any:
            em = self.service.fetcher._sources.get("eastmoney")
            originals = {}
            if simulate and em is not None:
                from ashare_planner.data_fetcher import SourceError

                def broken(*a, **k):
                    raise SourceError("模拟东财故障（界面演练自动降级）", source="eastmoney", retryable=True, kind="http")

                originals = {"kline": em.fetch_daily_bars, "flow": em.fetch_fund_flow}
                em.fetch_daily_bars = broken
                em.fetch_fund_flow = broken
            try:
                return self.service.run_daily_screen(trade_date=date, use_cache=not no_cache, attach_sector=not no_sector)
            finally:
                if originals and em is not None:
                    em.fetch_daily_bars = originals["kline"]
                    em.fetch_fund_flow = originals["flow"]

        self.run_bg("今日选股与生成计划", job, self._on_screen_done)

    def _on_screen_done(self, result: dict[str, Any]) -> None:
        self.screen_result = result
        self._render_screen_result()
        self._refresh_overview_data()
        self._refresh_plans()

    def _render_screen_result(self) -> None:
        result = getattr(self, "screen_result", None)
        if not result or not hasattr(self, "scr_tree"):
            return
        stats = result.get("stats", {})
        if stats.get("strategy") == "mainline_leader_v2":
            mkt = stats.get("market") or {}
            mainlines = "、".join(stats.get("mainline_industries") or []) or "无（详见市场概览 v2 行业强度榜）"
            lines = [
                f"v2 主线龙头策略｜市场环境：{mkt.get('regime', '-')}（{mkt.get('summary', '')}）",
                f"主线行业：{mainlines}",
                f"漏斗：全市场 {stats.get('snapshot_total')} → 股票池过滤 {stats.get('after_universe')} → 主线行业内 {stats.get('in_mainline_industries', 0)} → 硬门槛后 {stats.get('after_hard_filters', 0)} → 日K分析 {stats.get('after_kline', 0)} → 最终候选 {stats.get('candidates')} 只",
            ]
            if mkt.get("block_reasons"):
                lines.append("市场限制：" + "；".join(mkt["block_reasons"]) + " → 今日禁止新开仓；下表为研究用观察名单（不可执行、不分配仓位）")
            elif stats.get("watchlist_count"):
                lines.append(f"研究用观察名单 {stats.get('watchlist_count')} 只（仅跟踪）")
            self.scr_funnel.configure(text="\n".join(lines), justify="left")
        else:
            self.scr_funnel.configure(text=(
                f"筛选漏斗：全市场 {stats.get('snapshot_total')} 只 → 股票池过滤 {stats.get('after_universe')} → 量价预筛 {stats.get('after_prefilter')} → "
                f"日K指标 {stats.get('after_kline')} → 技术面通过 {stats.get('after_technical')} → 最终候选 {stats.get('candidates')} 只"))
        for i in self.scr_tree.get_children():
            self.scr_tree.delete(i)
        is_v2 = stats.get("strategy") == "mainline_leader_v2"
        for idx, c in enumerate(result.get("candidates", [])):
            m = c.get("metrics") or {}
            sector_chg = m.get("sector_change_pct")
            amount_yi = (m.get("amount") or 0) / 1e8
            if is_v2:
                stage = m.get("stage_label") or "-"
                if m.get("watch_only"):
                    stage += "·观察"
                rating = c.get("rating", "")
                self.scr_tree.insert("", "end", iid=c["code"], values=(
                    idx + 1, c["code"], c["name"], f"{c.get('price', 0):.2f}", f"{c.get('change_pct', 0):+.2f}%", f"{c.get('score', 0):.1f}", f"{rating}/{stage}",
                    m.get("sw_industry") or "-", f"{sector_chg:+.2f}%" if sector_chg is not None else "数据缺失",
                    f"{m.get('turnover_rate', 0):.2f}%", f"{m.get('volume_ratio', 0):.2f}", f"{amount_yi:.2f}", f"{m.get('ma20', 0):.2f}",
                ), tags=("warn" if m.get("watch_only") else ("even" if idx % 2 else "odd"),))
                continue
            self.scr_tree.insert("", "end", iid=c["code"], values=(
                idx + 1, c["code"], c["name"], f"{c.get('price', 0):.2f}", f"{c.get('change_pct', 0):+.2f}%", f"{c.get('score', 0):.1f}", c.get("rating", ""),
                m.get("sector_name") or "-", f"{sector_chg:+.2f}%" if sector_chg is not None else "数据缺失",
                f"{m.get('turnover_rate', 0):.2f}%", f"{m.get('volume_ratio', 0):.2f}", f"{amount_yi:.2f}", f"{m.get('ma20', 0):.2f}",
            ), tags=("even" if idx % 2 else "odd",))
        self.scr_hint.configure(text=f"完成 · {datetime.now().strftime('%H:%M:%S')}")
        self._show_screen_detail()

    def _show_screen_detail(self) -> None:
        result = getattr(self, "screen_result", None)
        if not result or not hasattr(self, "scr_detail"):
            return
        sel = self.scr_tree.selection()
        text = "未选择候选股票。"
        if sel:
            code = sel[0]
            for c in result.get("candidates", []):
                if c["code"] == code:
                    m = c.get("metrics") or {}
                    sub = m.get("sub_scores") or {}
                    lines = [f"{c['code']} {c['name']}   评分 {c.get('score')}（{c.get('rating')}）   现价 {c.get('price')}   涨跌幅 {c.get('change_pct'):+.2f}%"]
                    dim_label = "六维得分" if len(sub) == 6 else "五维得分"
                    lines.append(dim_label + "：  " + "   ".join(f"{k} {v:.1f}" for k, v in sub.items()))
                    lines.append("入选理由：")
                    lines += [f"  · {r}" for r in (c.get("reasons") or [])]
                    if m.get("warnings"):
                        lines.append("风险提示：" + "；".join(m["warnings"]))
                    plan = next((p for p in result.get("plans", []) if p["code"] == code), None)
                    if plan:
                        lines.append(f"交易计划：触发价 {plan['entry_trigger_price']:.2f}  止损 {plan['stop_loss_price']:.2f}  目标 {[t['price'] for t in plan['take_profit_targets']]}  建议仓位 {plan['allocated_position_pct']:.2f}%")
                    elif m.get("watch_only"):
                        lines.append(f"⚠ 研究用观察名单：市场广度不满足做多条件，今日不生成交易计划、不分配仓位；参考：结构/ATR 止损幅度 {m.get('stop_pct')}%，第一目标盈亏比 {m.get('risk_reward')}，按保守胜率估算期望收益 {m.get('expected_value_pct')}%")
                    text = "\n".join(lines)
                    break
        self.scr_detail.configure(state="normal")
        self.scr_detail.delete("1.0", "end")
        self.scr_detail.insert("end", text)
        self.scr_detail.configure(state="disabled")

    # ================= 交易计划 =================
    def _build_page_plans(self, page: tk.Frame) -> None:
        self.page_header(page, "交易计划", "每只入选股票的《单票交易计划表》：触发价区间 · 3:4:3 分批 · 硬止损 · 分批止盈（盈亏比 ≥ 2:1）", [
            ("导出全部 Markdown", "secondary", self._export_plans_md),
            ("刷新", "secondary", self._refresh_plans),
        ])
        holder = self.panel(page, "活跃计划（watching / holding）", fill="x", padx=28, pady=(0, 8))
        cols = [("code", "代码", 68, "center"), ("name", "名称", 86, "w"), ("status", "状态", 62, "center"), ("score", "评分", 56, "e"),
                ("price", "现价", 66, "e"), ("trigger", "触发价", 66, "e"), ("range", "买入区间", 112, "center"), ("stop", "止损价", 66, "e"),
                ("t1", "目标1", 62, "e"), ("t2", "目标2", 62, "e"), ("t3", "目标3", 62, "e"), ("rr", "盈亏比", 66, "e"),
                ("pos", "建议仓位", 72, "e"), ("shares", "计划股数", 70, "e"), ("action", "可执行", 60, "center")]
        self.pl_tree = make_tree(holder, cols, height=9)
        pack_tree(self.pl_tree)
        tk.Label(holder, text="观察档（仓位 0%）同样展示参考点位，但不占资金、不模拟建仓；同一代码已有活跃计划时不重复建仓。", bg=T.PANEL, fg=T.TEXT_FAINT, font=T.F_SMALL).pack(anchor="w", padx=16, pady=(4, 0))
        detail_wrap = self.panel(page, "《单票交易计划表》", fill="both", expand=True, padx=28, pady=(0, 14))
        self.pl_detail = tk.Text(detail_wrap, bg="#0a0f15", fg=T.TEXT, font=T.F_MONO, relief="flat", bd=0, wrap="word", padx=16, pady=12, state="disabled", height=20)
        self.pl_detail.tag_configure("h", foreground=T.ACCENT, font=(T.FONT_MONO, 10, "bold"))
        self.pl_detail.pack(fill="both", expand=True)
        self.pl_tree.bind("<<TreeviewSelect>>", lambda _e: self._show_plan_detail())

    def _refresh_plans(self) -> None:
        if self.service is None or not hasattr(self, "pl_tree"):
            return
        try:
            plans = self.service.storage.get_all_plans()
            self.plans_cache = {p["plan_id"]: p for p in plans}
            for i in self.pl_tree.get_children():
                self.pl_tree.delete(i)
            for idx, p in enumerate(plans):
                if p.get("status") not in ("watching", "holding"):
                    continue
                t = p.get("take_profit_targets") or []
                tv = lambda i: f"{t[i]['price']:.2f}" if len(t) > i else "-"  # noqa: E731
                status_cn = {"watching": "跟踪中", "holding": "持仓中"}.get(p.get("status"), p.get("status", ""))
                self.pl_tree.insert("", "end", iid=p["plan_id"], values=(
                    p["code"], p["name"], status_cn, f"{p.get('score') or 0:.1f}", f"{p['current_price']:.2f}", f"{p['entry_trigger_price']:.2f}",
                    f"{p['entry_range_low']:.2f}–{p['entry_range_high']:.2f}", f"{p['stop_loss_price']:.2f}", tv(0), tv(1), tv(2),
                    f"{p['risk_reward_ratio']:.2f}:1", f"{p['allocated_position_pct']:.2f}%", str(p.get("total_shares") or 0), "是" if p.get("actionable") else "观察",
                ), tags=("accent" if p.get("actionable") else "dim", "even" if idx % 2 else "odd"))
            children = self.pl_tree.get_children()
            if children and not self.pl_tree.selection():
                self.pl_tree.selection_set(children[0])
                self.pl_tree.focus(children[0])
            self._show_plan_detail()
        except Exception as exc:  # noqa: BLE001
            self.log(f"刷新交易计划失败：{exc}", "error")

    def _show_plan_detail(self) -> None:
        if not hasattr(self, "pl_detail"):
            return
        sel = self.pl_tree.selection()
        text = "暂无计划。请先在「今日选股」页执行选股与计划生成。"
        if sel:
            p = (getattr(self, "plans_cache", {}) or {}).get(sel[0])
            if p:
                try:
                    text = self.service.planner.render_markdown(p)
                    # 等宽字体不支持彩色 emoji：替换为纯文字标签，避免显示成方框
                    text = text.replace("✅ 可执行", "可执行").replace("⏸ 观察（不占资金）", "观察（不占资金）").replace("**", "")
                except Exception as exc:  # noqa: BLE001
                    text = f"渲染计划失败：{exc}"
        self.pl_detail.configure(state="normal")
        self.pl_detail.delete("1.0", "end")
        self.pl_detail.insert("end", text)
        self.pl_detail.configure(state="disabled")

    def _export_plans_md(self) -> None:
        if self.service is None:
            return
        try:
            plans = [p for p in self.service.storage.get_all_plans() if p.get("status") in ("watching", "holding")]
            out_dir = self.service._export_dir("plans")
            if not plans:
                self.set_status("暂无活跃计划可导出")
                return
            text = "\n\n---\n\n".join(self.service.planner.render_markdown(p) for p in plans)
            path = out_dir / f"plans_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
            path.write_text("# 交易计划导出\n\n" + text + "\n", encoding="utf-8")
            self.log(f"已导出 {len(plans)} 条计划 → {path}", "ok")
            self.set_status(f"已导出：{path}")
        except Exception as exc:  # noqa: BLE001
            self.log(f"导出失败：{exc}", "error")

    # ================= 模拟持仓 =================
    def _build_page_positions(self, page: tk.Frame) -> None:
        self.page_header(page, "模拟持仓与成交", "按收盘价触发：3:4:3 分批买入 / 硬止损 / 跌破 MA20 / 分批止盈 / 移动止盈；含佣金、印花税、过户费与滑点；支持手动录入持仓", [
            ("手动录入持仓", "secondary", self._open_manual_position_dialog),
            ("盘后追踪复盘", "primary", lambda: self._start_track()),
            ("刷新最新价", "secondary", lambda: self._refresh_positions(fetch_prices=True)),
        ])
        self.pos_price_note = tk.Label(page, text="", bg=T.BG, fg=T.TEXT_FAINT, font=T.F_SMALL, anchor="w")
        self.pos_price_note.pack(fill="x", padx=30, pady=(0, 2))
        cards = tk.Frame(page, bg=T.BG)
        cards.pack(fill="x", padx=28)
        self.pos_cards = {
            "cash": MetricCard(cards, "可用现金（元）", "--", "", width=200),
            "mv": MetricCard(cards, "持仓市值（元）", "--", "", width=200),
            "realized": MetricCard(cards, "已实现盈亏（元）", "--", "", width=200),
            "unrealized": MetricCard(cards, "浮动盈亏（元）", "--", "", width=200),
            "equity": MetricCard(cards, "总权益（元）", "--", "", accent=True, width=210),
        }
        for i, c in enumerate(self.pos_cards.values()):
            c.grid(row=0, column=i, sticky="nsew", padx=(0, 10 if i < 4 else 0), pady=(0, 12))
            cards.grid_columnconfigure(i, weight=1, uniform="poscard")
        self.pos_manual_note = tk.Label(page, text="", bg=T.BG, fg=T.TEXT_DIM, font=T.F_SMALL, anchor="w")
        self.pos_manual_note.pack(fill="x", padx=30)
        top = self.panel(page, "当前持仓", fill="both", expand=True, padx=28, pady=(0, 8))
        cols = [("code", "代码", 76, "center"), ("name", "名称", 100, "w"), ("status", "状态", 80, "center"), ("shares", "持股数", 84, "e"),
                ("avg", "成本价", 80, "e"), ("last", "最新价", 80, "e"), ("mv", "市值", 100, "e"), ("pnl", "浮动盈亏", 100, "e"),
                ("realized", "已实现盈亏", 100, "e"), ("peak", "最高收盘", 84, "e"), ("stop", "止损价", 78, "e"), ("tline", "移动止盈线", 88, "e")]
        self.pos_tree = make_tree(top, cols, height=7)
        pack_tree(self.pos_tree)
        bottom = tk.Frame(page, bg=T.BG)
        bottom.pack(fill="both", expand=True, padx=28, pady=(0, 12))
        left = self.panel(bottom, "模拟成交流水", side="left", fill="both", expand=True, padx=(0, 12))
        tcols = [("date", "日期", 92, "center"), ("code", "代码", 70, "center"), ("name", "名称", 90, "w"), ("side", "方向", 54, "center"),
                 ("shares", "股数", 66, "e"), ("price", "成交价", 74, "e"), ("amount", "金额", 96, "e"), ("fee", "费用", 64, "e"), ("pnl", "盈亏", 84, "e"), ("reason", "原因", 240, "w")]
        self.trd_tree = make_tree(left, tcols, height=9)
        pack_tree(self.trd_tree)
        outer = tk.Frame(bottom, bg=T.BORDER, width=392, height=240)
        outer.pack(side="left", fill="both", padx=(0, 0))
        outer.pack_propagate(False)
        right = tk.Frame(outer, bg=T.PANEL)
        right.pack(fill="both", expand=True, padx=1, pady=1)
        tk.Label(right, text="模拟收益曲线", bg=T.PANEL, fg=T.ACCENT, font=T.F_BODY_B).pack(anchor="w", padx=16, pady=(12, 4))
        self.curve_canvas = tk.Canvas(right, bg=T.PANEL, highlightthickness=0, height=150, width=360)
        self.curve_canvas.pack(fill="both", expand=True, padx=10, pady=(0, 2))
        self.curve_canvas.bind("<Configure>", lambda _e: self._draw_curve())
        self.curve_note = tk.Label(right, text="", bg=T.PANEL, fg=T.TEXT_DIM, font=T.F_SMALL, justify="left", anchor="w", wraplength=360)
        self.curve_note.pack(fill="x", padx=14, pady=(0, 10))
        self.pos_tree.bind("<Double-1>", self._on_position_double_click)

    # ---------- 手动录入持仓对话框 ----------
    def _open_manual_position_dialog(self, edit_state: dict[str, Any] | None = None) -> None:
        """弹出手动录入/编辑模拟持仓对话框。

        使用标准原生窗口（非 overrideredirect）：保证 Windows 下能正常获得键盘焦点与系统关闭按钮，
        避免无边框窗口在 grab 模态下无法输入/被主窗遮挡造成“卡死”的假象。
        """
        if self.service is None:
            return
        self.log("打开手动录入持仓对话框", "info")
        existing = getattr(self, "_manual_dialog", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_force()
                    return
            except tk.TclError:
                pass
        editing = edit_state is not None
        try:
            dlg = tk.Toplevel(self)
        except Exception as exc:  # noqa: BLE001
            self.log(f"打开对话框失败：{type(exc).__name__}: {exc}", "error")
            return
        dlg.title("编辑手动持仓" if editing else "手动录入模拟持仓")
        dlg.configure(bg=T.PANEL)
        dlg.resizable(False, False)
        try:
            dlg.transient(self)
        except tk.TclError:
            pass
        width, height = 480, 270 if editing else 520
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        x = min(max(0, self.winfo_x() + (self.winfo_width() - width) // 2), max(0, sw - width - 20))
        y = min(max(0, self.winfo_y() + (self.winfo_height() - height) // 2), max(0, sh - height - 60))
        dlg.geometry(f"{width}x{height}+{x}+{y}")
        self._manual_dialog = dlg

        body = tk.Frame(dlg, bg=T.PANEL)
        body.pack(fill="both", expand=True, padx=6, pady=6)
        info = tk.Label(body, text="", bg=T.PANEL, fg=T.TEXT_DIM, font=T.F_SMALL, anchor="w", justify="left", wraplength=width - 60)

        def close() -> None:
            try:
                dlg.grab_release()
            except tk.TclError:
                pass
            try:
                dlg.destroy()
            except tk.TclError:
                pass
            if getattr(self, "_manual_dialog", None) is dlg:
                self._manual_dialog = None

        dlg.protocol("WM_DELETE_WINDOW", close)

        def _on_destroy(event: Any) -> None:
            if event.widget is dlg:
                try:
                    dlg.grab_release()
                except tk.TclError:
                    pass

        dlg.bind("<Destroy>", _on_destroy, add="+")

        fields = [
            ("code", "股票代码", edit_state["code"] if editing else ""),
            ("name", "股票名称（可留空自动识别）", edit_state["name"] if editing else ""),
            ("shares", "持股数（股，100 的整数倍）", str(edit_state.get("remaining_shares", "")) if editing else ""),
            ("cost", "成本价（元/股）", f"{edit_state.get('avg_cost', 0):.3f}" if editing else ""),
            ("price", "最新价（可留空，录入后自动拉取行情）", f"{edit_state.get('last_price', ''):.2f}" if editing else ""),
            ("stop", "止损价（元，默认成本价×0.95）", f"{edit_state.get('stop_loss_price', 0):.2f}" if editing else ""),
            ("target", "止盈价（元，默认成本价×1.08）", f"{edit_state['targets'][0]['price']:.2f}" if editing and edit_state.get("targets") else ""),
            ("note", "备注（可选）", ""),
        ]
        if editing:
            # 编辑时仅允许改最新价/止损/止盈，股数成本不可直接改
            fields = [f for f in fields if f[0] in ("price", "stop", "target")]
        vars_map: dict[str, tk.StringVar] = {}
        entries: list[tk.Entry] = []
        for idx, (key, label, default) in enumerate(fields):
            tk.Label(body, text=label, bg=T.PANEL, fg=T.TEXT_DIM, font=T.F_SMALL, anchor="w", width=26).grid(
                row=idx, column=0, sticky="w", padx=(16, 8), pady=(12 if idx == 0 else 6, 0))
            var = tk.StringVar(value=default)
            vars_map[key] = var
            ent = tk.Entry(body, textvariable=var, bg="#0a0f15", fg=T.TEXT, insertbackground=T.ACCENT, relief="flat", font=T.F_BODY, width=24,
                           disabledbackground="#0a0f15", disabledforeground=T.TEXT_DIM, highlightthickness=1, highlightbackground=T.BORDER, highlightcolor=T.ACCENT)
            ent.grid(row=idx, column=1, sticky="w", padx=(0, 16), pady=(12 if idx == 0 else 6, 0), ipady=4)
            entries.append(ent)
            if key == "code" and not editing:
                ent.bind("<FocusOut>", lambda _e: self._fill_manual_name(vars_map))
        info.grid(row=len(fields), column=0, columnspan=2, sticky="w", padx=16, pady=(12, 2))
        if not editing:
            try:
                info.configure(text=f"可用模拟现金：{self.service.storage.get_account()['cash']:,.2f} 元；买入按成本价×股数扣款并计佣金/过户费；录入后纳入盘后追踪。")
            except Exception:  # noqa: BLE001
                pass

            def _on_code_change(*_args: Any) -> None:
                # 代码输入完成（6 位）时自动带出名称
                code = vars_map["code"].get().strip()
                if len(code) == 6 and code.isdigit() and not vars_map["name"].get().strip():
                    self._fill_manual_name(vars_map)

            vars_map["code"].trace_add("write", _on_code_change)
        else:
            info.configure(text="可修改最新价、止损价、止盈价；股票代码/股数/成本价不可改。")

        def submit() -> None:
            try:
                if editing:
                    self._apply_manual_edit(edit_state, vars_map)
                else:
                    self._submit_manual_position(vars_map)
            except ValueError as exc:
                info.configure(text=f"录入失败：{exc}", fg=T.DANGER)
                return
            except Exception as exc:  # noqa: BLE001
                self.log(f"手动录入持仓失败：{type(exc).__name__}: {exc}", "error")
                info.configure(text=f"录入失败：{type(exc).__name__}: {exc}", fg=T.DANGER)
                return
            close()
            self.log("手动录入持仓完成", "ok")

        btn_bar = tk.Frame(body, bg=T.PANEL)
        btn_bar.grid(row=len(fields) + 1, column=0, columnspan=2, sticky="e", padx=16, pady=(8, 10))
        if editing:
            FlatButton(btn_bar, "删除该手动持仓", lambda: (self._delete_manual_position(edit_state), close()), kind="secondary", width=140, height=34, bg=T.PANEL).pack(side="left", padx=(0, 8))
        FlatButton(btn_bar, "取消", close, kind="secondary", width=80, height=34, bg=T.PANEL).pack(side="left", padx=(0, 8))
        FlatButton(btn_bar, "保存" if editing else "确认录入", submit, kind="primary", width=104, height=34, bg=T.PANEL).pack(side="left")
        tk.Label(body, text="Enter 确认 · Esc 取消 · 右上角 × 关闭", bg=T.PANEL, fg=T.TEXT_FAINT, font=T.F_SMALL, anchor="w").grid(
            row=len(fields) + 2, column=0, columnspan=2, sticky="w", padx=16, pady=(0, 8))
        dlg.bind("<Escape>", lambda _e: close())
        dlg.bind("<Return>", lambda _e: submit())
        # 先让窗口显示并激活，再设置模态 grab 与键盘焦点（顺序错误会导致无法输入）
        dlg.update_idletasks()
        try:
            dlg.deiconify()
            dlg.lift()
            dlg.focus_force()
            dlg.wait_visibility(dlg)
            dlg.grab_set()
        except tk.TclError:
            pass
        if entries:
            try:
                entries[0].focus_set()
                entries[0].icursor("end")
            except tk.TclError:
                pass

    def _fill_manual_name(self, vars_map: dict[str, tk.StringVar]) -> None:
        """代码输入完成时从最近候选/计划/手动持仓补全名称；找不到则留空（录入时以代码代替）。"""
        code = vars_map["code"].get().strip().zfill(6)
        if vars_map["name"].get().strip() or len(code) != 6 or self.service is None:
            return
        try:
            for c in self.service.storage.get_candidates():
                if c["code"] == code and c.get("name"):
                    vars_map["name"].set(c["name"])
                    return
            for p in self.service.storage.get_all_plans():
                if p["code"] == code and p.get("name"):
                    vars_map["name"].set(p["name"])
                    return
            for s in self.service.storage.get_positions():
                if s["code"] == code and s.get("name") and s["name"] != code:
                    vars_map["name"].set(s["name"])
                    return
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _parse_number(text: str, label: str, *, allow_blank: bool = False) -> float | None:
        raw = (text or "").strip().replace(",", "")
        if raw == "":
            if allow_blank:
                return None
            raise ValueError(f"请填写{label}")
        try:
            return float(raw)
        except ValueError as exc:
            raise ValueError(f"{label}必须是数字，当前输入：{raw}") from exc

    def _submit_manual_position(self, vars_map: dict[str, tk.StringVar]) -> None:
        code = vars_map["code"].get().strip().zfill(6)
        if not (code.isdigit() and len(code) == 6):
            raise ValueError("请输入 6 位股票代码（如 600335）")
        shares_raw = self._parse_number(vars_map["shares"].get(), "持股数")
        shares_f = float(shares_raw or 0)
        if shares_f != int(shares_f):
            raise ValueError("持股数必须是整数（100 的整数倍）")
        shares = int(shares_f)
        cost = float(self._parse_number(vars_map["cost"].get(), "成本价") or 0)
        price = self._parse_number(vars_map["price"].get(), "最新价", allow_blank=True)
        stop = self._parse_number(vars_map["stop"].get(), "止损价", allow_blank=True)
        target = self._parse_number(vars_map["target"].get(), "止盈价", allow_blank=True)
        name = vars_map["name"].get().strip()
        if not name:
            self._fill_manual_name(vars_map)
            name = vars_map["name"].get().strip() or code
        state = self.service.tracker.add_manual_position(
            code, name, shares, cost, last_price=price, stop_loss=stop, take_profit=target, note=vars_map["note"].get().strip(),
        )
        self.log(f"手动录入持仓：{state['code']} {state['name']} {shares} 股 @ {cost:.3f}，止损 {state['stop_loss_price']:.2f}，止盈 {state['targets'][0]['price']:.2f}", "ok")
        self._refresh_positions()
        self._refresh_overview_data()
        self.set_status(f"已录入手动持仓 {state['code']} {state['name']}，正在获取最新行情…")
        # 录入后立即后台拉取实时行情，刷新“最新价/市值/浮动盈亏”（腾讯主源，新浪兜底）
        if not self._busy:
            self._refresh_positions(fetch_prices=True)

    def _apply_manual_edit(self, state: dict[str, Any], vars_map: dict[str, tk.StringVar]) -> None:
        stop = float(self._parse_number(vars_map["stop"].get(), "止损价") or 0)
        target = float(self._parse_number(vars_map["target"].get(), "止盈价") or 0)
        price = self._parse_number(vars_map["price"].get(), "最新价", allow_blank=True)
        cost = float(state["avg_cost"])
        if stop <= 0 or target <= 0:
            raise ValueError("止损价、止盈价必须大于 0")
        if stop >= cost or target <= cost:
            raise ValueError("止损价必须低于成本价、止盈价必须高于成本价")
        state["stop_loss_price"] = round(stop, 2)
        state["targets"] = [{"batch": 1, "price": round(target, 2), "reduce_ratio": 1.0, "gain_pct": round((target / cost - 1.0) * 100.0, 2), "shares": int(state["remaining_shares"]), "filled": False, "filled_date": None}]
        if price is not None and price > 0:
            state["last_price"] = float(price)
        self.service.storage.save_position(state["plan_id"], state)
        self.log(f"已更新手动持仓：{state['code']} {state['name']} 止损 {state['stop_loss_price']:.2f} 止盈 {state['targets'][0]['price']:.2f}", "ok")
        self._refresh_positions()
        self._refresh_overview_data()

    def _delete_manual_position(self, state: dict[str, Any]) -> None:
        try:
            ok = self.service.tracker.trader.remove_manual_position(state["plan_id"])
            if ok:
                self.log(f"已删除手动持仓 {state['code']} {state['name']}（按最新价退回模拟现金）", "warn")
            else:
                self.log("删除失败：仅支持删除手动录入的持仓", "error")
        except Exception as exc:  # noqa: BLE001
            self.log(f"删除失败：{exc}", "error")
        self._refresh_positions()
        self._refresh_overview_data()

    def _on_position_double_click(self, _event: Any) -> None:
        sel = self.pos_tree.selection()
        if not sel:
            return
        target = next((s for s in self.service.storage.get_positions() if s["plan_id"] == sel[0]), None)
        if target is None:
            return
        if target.get("manual"):
            self._open_manual_position_dialog(edit_state=target)
        else:
            self.set_status("该持仓由交易计划自动生成，不能手动编辑；如需调整请在交易计划中处理")

    def _refresh_positions(self, fetch_prices: bool = False) -> None:
        """刷新模拟持仓页；fetch_prices=True 时先实时拉取最新行情（腾讯→新浪）更新持仓估值。

        持仓估值永远使用最新可得价格：进入页面若持仓价格超过 60 秒未更新会在后台自动拉取最新价；
        手动点「刷新最新价」强制立即拉取（忽略缓存）。
        """
        if self.service is None or not hasattr(self, "pos_tree"):
            return
        if fetch_prices and not self._busy:
            codes = [s["code"] for s in self.service.storage.get_positions("holding")]
            if not codes:
                self.log("当前没有持仓，无需刷新最新价", "info")
            else:
                self.set_status("正在拉取最新行情…")
                self.run_bg("刷新最新价", lambda: self.service.tracker.fetch_latest_quote(codes, use_cache=False), self._on_prices_refreshed)
        elif not fetch_prices and not getattr(self, "_price_auto_loading", False) and not getattr(self, "_refreshing_after_quote", False):
            holding = self.service.storage.get_positions("holding")
            if holding:
                import time as _time

                now = _time.time()
                # 仅自动刷新“价格来源不是盘后追踪/实时行情”或超过 60 秒未更新的持仓；
                # 已按收盘价追踪过的持仓不重复拉实时价（盘后收盘价即最新价）
                stale = any((now - float(s.get("price_ts") or 0)) > 60 and str(s.get("price_source") or "") != "盘后追踪" for s in holding)
                if stale and not self._busy:
                    self._price_auto_loading = True

                    def auto_job() -> Any:
                        try:
                            return self.service.tracker.fetch_latest_quote([s["code"] for s in holding], use_cache=False)
                        finally:
                            self._price_auto_loading = False

                    self.run_bg("更新持仓最新价", auto_job, self._on_prices_refreshed)
        try:
            status = self.service.show_status()
            stats = status["stats"]
            self.pos_cards["cash"].update_values(f"{stats['cash']:,.2f}", f"初始资金 {stats['initial_capital']:,.2f}")
            self.pos_cards["mv"].update_values(f"{stats['market_value']:,.2f}", f"持仓 {stats['holding_count']} 只")
            self.pos_cards["realized"].update_values(f"{stats['realized_pnl']:+,.2f}", f"已清仓 {stats['closed_count']} 笔 · 胜率 " + (f"{stats['win_rate_pct']:.1f}%" if stats['win_rate_pct'] is not None else "--"))
            self.pos_cards["unrealized"].update_values(f"{stats['unrealized_pnl']:+,.2f}", f"浮动盈亏按最新价估算")
            self.pos_cards["equity"].update_values(f"{stats['equity']:,.2f}", f"累计收益率 {stats['total_return_pct']:+.2f}%")
            for i in self.pos_tree.get_children():
                self.pos_tree.delete(i)
            for st in self.service.storage.get_positions():
                status_cn = {"holding": "持仓中", "closed": "已清仓", "watching": "跟踪中", "observing": "观察档"}.get(st["status"], st["status"])
                if st.get("manual"):
                    status_cn = "手动持仓" if st["status"] == "holding" else "手动·已清仓"
                last = st.get("last_price") or 0.0
                mv = last * st["remaining_shares"]
                pnl = mv - st["total_cost"] if st["status"] == "holding" else 0.0
                self.pos_tree.insert("", "end", iid=st["plan_id"], values=(
                    st["code"], st["name"], status_cn, st["remaining_shares"], f"{st.get('avg_cost', 0):.3f}", f"{last:.2f}", f"{mv:.2f}",
                    f"{pnl:+.2f}", f"{st.get('realized_pnl', 0):+.2f}", f"{st.get('peak_close') or 0:.2f}", f"{st['stop_loss_price']:.2f}",
                    f"{st.get('trailing_line', '') or '-'}",
                ), tags=("accent" if st.get("manual") else ("danger" if pnl < 0 else ("accent" if pnl > 0 else "dim")),))
            manual = [s for s in self.service.storage.get_positions() if s.get("manual")]
            self.pos_manual_note.configure(text=(f"手动录入持仓 {len(manual)} 条（双击某行可编辑或删除手动持仓）" if manual else "提示：没有合适计划时，可点右上角「手动录入持仓」输入代码、股数、成本价，自动从模拟现金扣款并纳入盘后止损/止盈追踪。"))
            for i in self.trd_tree.get_children():
                self.trd_tree.delete(i)
            for idx, t in enumerate(status["trades"]):
                self.trd_tree.insert("", "end", values=(
                    t["trade_date"], t["code"], t["name"], "买入" if t["side"] == "buy" else "卖出", t["shares"], f"{t['price']:.3f}", f"{t['amount']:.2f}",
                    f"{t['fee']:.2f}", f"{t['pnl']:+.2f}" if t["side"] == "sell" else "-", t["reason"],
                ), tags=("accent" if t["side"] == "buy" else "warn", "even" if idx % 2 else "odd"))
            self._draw_curve()
            # 价格更新时间提示
            if hasattr(self, "pos_price_note"):
                holding = self.service.storage.get_positions("holding")
                if holding:
                    stamps = [str(s.get("price_updated_at") or "") for s in holding if s.get("price_updated_at")]
                    sources = sorted({str(s.get("price_source") or "") for s in holding if s.get("price_source")})
                    if stamps:
                        self.pos_price_note.configure(text=f"持仓最新价更新时间：{max(stamps).replace('T', ' ')}" + (f"（来源：{'/'.join(sources)}）" if sources else "") + "；点右上角「刷新最新价」可强制重新拉取实时行情。")
                    else:
                        self.pos_price_note.configure(text="当前显示的是录入时的价格，点右上角「刷新最新价」获取实时行情（腾讯主源，新浪兜底）。")
                else:
                    self.pos_price_note.configure(text="")
        except Exception as exc:  # noqa: BLE001
            self.log(f"刷新持仓失败：{exc}", "error")

    def _on_prices_refreshed(self, quotes: dict[str, dict[str, Any]]) -> None:
        """实时行情拉取完成：写回持仓 last_price 并刷新持仓/概览/复盘页。"""
        if self.service is None:
            return
        try:
            if quotes:
                updated = self.service.tracker.apply_latest_prices(quotes)
                self.log("持仓最新价已更新：" + "；".join(f"{q['code']} {q['name']} {q['price']:.2f}" for q in quotes.values()), "ok")
                self.set_status(f"已更新 {len(updated)} 只持仓的最新价")
            else:
                self.log("最新行情获取失败，保留原价格显示", "warn")
                self.set_status("最新行情获取失败，保留原价格")
        except Exception as exc:  # noqa: BLE001
            self.log(f"更新持仓最新价失败：{exc}", "error")
        # 刷新持仓估值（若已有手动持仓被清仓，保留手动清仓状态）；避免再次触发自动拉价
        self._refreshing_after_quote = True
        try:
            self._refresh_positions()
            self._refresh_overview_data()
            if self.current_page == "review":
                self._refresh_review()
        finally:
            self._refreshing_after_quote = False

    def _draw_curve(self) -> None:
        canvas = getattr(self, "curve_canvas", None)
        if canvas is None or self.service is None:
            return
        try:
            curve = self.service.storage.get_equity_curve()
            canvas.delete("all")
            w = max(canvas.winfo_width(), 200)
            h = max(canvas.winfo_height(), 120)
            pad_l, pad_r, pad_t, pad_b = 56, 16, 16, 26
            initial = self.service.storage.get_account()["initial_capital"]
            if not curve:
                canvas.create_text(w / 2, h / 2, text="暂无权益数据\n执行「盘后追踪复盘」后生成收益曲线", fill=T.TEXT_DIM, font=T.F_SMALL, justify="center")
                self.curve_note.configure(text="")
                return
            values = [p["equity"] for p in curve]
            lo, hi = min(values + [initial]), max(values + [initial])
            if hi - lo < 1e-6:
                hi += 1.0
                lo -= 1.0
            margin = (hi - lo) * 0.12
            lo, hi = lo - margin, hi + margin
            n = len(curve)
            def xy(i: int, v: float) -> tuple[float, float]:
                x = pad_l + (w - pad_l - pad_r) * (i / max(1, n - 1)) if n > 1 else (pad_l + w - pad_r) / 2
                y = pad_t + (h - pad_t - pad_b) * (1 - (v - lo) / (hi - lo))
                return x, y
            for k in range(5):
                v = lo + (hi - lo) * k / 4
                _, y = xy(0, v)
                canvas.create_line(pad_l, y, w - pad_r, y, fill=T.BORDER, dash=(2, 4))
                canvas.create_text(pad_l - 6, y, text=f"{v:,.0f}", anchor="e", fill=T.TEXT_FAINT, font=(T.FONT_MONO, 8))
            _, y0 = xy(0, initial)
            canvas.create_line(pad_l, y0, w - pad_r, y0, fill=T.TEXT_FAINT, dash=(4, 3))
            canvas.create_text(w - pad_r, y0 - 8, text=f"初始 {initial:,.0f}", anchor="e", fill=T.TEXT_FAINT, font=(T.FONT_MONO, 8))
            pts: list[float] = []
            for i, p in enumerate(curve):
                x, y = xy(i, p["equity"])
                pts.extend([x, y])
            if n >= 2:
                canvas.create_line(*pts, fill=T.ACCENT, width=2, smooth=False)
                poly = [pts[0], pts[1], *pts, pts[-2], h - pad_b, pts[0], h - pad_b]
                canvas.create_polygon(poly, fill=T.ACCENT_SOFT, outline="")
            for i, p in enumerate(curve):
                x, y = xy(i, p["equity"])
                canvas.create_oval(x - 4, y - 4, x + 4, y + 4, fill=T.ACCENT, outline=T.PANEL, width=1)
            if n == 1:
                canvas.create_text(w - pad_r, pts[1] - 14, text=f"{curve[0]['equity']:,.2f}", anchor="e", fill=T.ACCENT, font=(T.FONT_MONO, 9, "bold"))
            step = max(1, n // 5)
            for i in sorted(set(list(range(0, n, step)) + [n - 1])):
                x, _ = xy(i, curve[i]["equity"])
                canvas.create_text(x, h - 10, text=str(curve[i]["trade_date"])[5:], fill=T.TEXT_FAINT, font=(T.FONT_MONO, 8))
            last = curve[-1]
            self.curve_note.configure(text=f"最新 {last['trade_date']}：权益 {last['equity']:,.2f} 元（{last['total_return_pct']:+.2f}%）\n已实现 {last['realized_pnl']:+,.2f} · 浮动 {last['unrealized_pnl']:+,.2f} · 持仓 {last['open_positions']} 只 · {n} 天")
        except Exception as exc:  # noqa: BLE001
            self.curve_note.configure(text=f"绘制曲线失败：{exc}")

    def _start_track(self) -> None:
        if self.service is None or self._busy:
            if self._busy:
                self.set_status("已有任务在执行，请稍候…")
            return
        self._show_page("positions")

        def job() -> Any:
            return self.service.run_after_close_track(print_console=False, write_report=True)

        self.run_bg("盘后持仓追踪复盘", job, self._on_track_done)

    def _on_track_done(self, report: dict[str, Any]) -> None:
        self.track_result = report
        self._refresh_overview_data()
        self._refresh_positions()
        self._refresh_review()

    # ================= 复盘报告 =================
    def _build_page_review(self, page: tk.Frame) -> None:
        self.page_header(page, "复盘报告", "盘后追踪提醒（高亮）· 当日逐只状态 · 累计模拟胜率与收益率 · 历史报告", [
            ("盘后追踪复盘", "primary", lambda: self._start_track()),
            ("打开报告目录", "secondary", self._open_report_dir),
            ("刷新", "secondary", self._refresh_review),
        ])
        bar = self.panel(page, None, fill="x", padx=28, pady=(0, 8))
        inner = tk.Frame(bar, bg=T.PANEL)
        inner.pack(fill="x", padx=14, pady=8)
        tk.Label(inner, text="选择历史报告", bg=T.PANEL, fg=T.TEXT_DIM, font=T.F_SMALL).pack(side="left")
        self.rev_report_var = tk.StringVar(value="")
        self.rev_report_menu = tk.OptionMenu(inner, self.rev_report_var, "（暂无）")
        self.rev_report_menu.configure(bg=T.PANEL_HOVER, fg=T.TEXT, activebackground=T.ACCENT_SOFT, activeforeground=T.ACCENT, relief="flat",
                                       highlightthickness=0, font=T.F_SMALL, bd=0, width=44, anchor="w")
        self.rev_report_menu["menu"].configure(bg=T.PANEL, fg=T.TEXT, activebackground=T.ACCENT_SOFT, activeforeground=T.ACCENT, font=T.F_SMALL, bd=0)
        self.rev_report_menu.pack(side="left", padx=(8, 10))
        FlatButton(inner, "加载", self._load_selected_report, kind="secondary", width=72, height=28, bg=T.PANEL, font=T.F_SMALL).pack(side="left")
        self.rev_stats = tk.Label(inner, text="", bg=T.PANEL, fg=T.ACCENT, font=T.F_SMALL)
        self.rev_stats.pack(side="right")
        alerts_panel = self.panel(page, "当日提醒（高亮）", fill="x", padx=28, pady=(0, 8))
        self.rev_alerts = tk.Frame(alerts_panel, bg=T.PANEL)
        self.rev_alerts.pack(fill="x", padx=16, pady=(0, 12))
        self.rev_alert_empty = tk.Label(self.rev_alerts, text="暂无追踪记录。点击右上角「盘后追踪复盘」运行。", bg=T.PANEL, fg=T.TEXT_DIM, font=T.F_SMALL)
        self.rev_alert_empty.pack(anchor="w")
        report_panel = self.panel(page, "追踪复盘报告（Markdown 原文）", fill="both", expand=True, padx=28, pady=(0, 14))
        wrap = tk.Frame(report_panel, bg=T.PANEL)
        wrap.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.rev_text = tk.Text(wrap, bg="#0a0f15", fg=T.TEXT, font=T.F_MONO, relief="flat", bd=0, wrap="word", padx=16, pady=12, state="disabled", height=14)
        self.rev_text.tag_configure("h1", foreground=T.ACCENT, font=(T.FONT_MONO, 11, "bold"))
        self.rev_text.tag_configure("h2", foreground=T.TEXT, font=(T.FONT_MONO, 10, "bold"))
        self.rev_text.tag_configure("buy", foreground=T.ACCENT, font=(T.FONT_MONO, 10, "bold"))
        self.rev_text.tag_configure("danger", foreground=T.DANGER, font=(T.FONT_MONO, 10, "bold"))
        self.rev_text.tag_configure("warn", foreground=T.WARN, font=(T.FONT_MONO, 10, "bold"))
        self.rev_text.pack(side="left", fill="both", expand=True)

    def _list_reports(self) -> list[Path]:
        base = Path(self.service.config.get("tracker", {}).get("review", {}).get("export_dir") or "data/exports")
        if not base.is_absolute():
            base = self.service.root / base
        reports = base / "reports"
        if not reports.exists():
            return []
        files = list(reports.glob("daily_track_*.md")) + list(reports.glob("daily_plan_*.md"))
        return sorted(files, key=lambda p: (p.stat().st_mtime, p.name), reverse=True)

    def _refresh_review(self) -> None:
        if self.service is None or not hasattr(self, "rev_text"):
            return
        try:
            stats = self.service.tracker.trader.statistics()
            win = f"{stats['win_rate_pct']:.2f}%" if stats["win_rate_pct"] is not None else "暂无样本"
            self.rev_stats.configure(text=f"累计收益率 {stats['total_return_pct']:+.2f}%   胜率 {win}   清仓 {stats['closed_count']} 笔   持仓 {stats['holding_count']} 只")
            reports = self._list_reports()
            self._reports = reports
            menu = self.rev_report_menu["menu"]
            menu.delete(0, "end")
            if reports:
                for p in reports:
                    menu.add_command(label=p.name, command=lambda v=str(p): self._load_report_path(v))
                self.rev_report_var.set(reports[0].name)
                self._load_report_path(str(reports[0]))
            else:
                menu.add_command(label="（暂无报告）", command=lambda: None)
                self.rev_report_var.set("（暂无）")
            # 当日提醒
            for w in self.rev_alerts.winfo_children():
                w.destroy()
            events = self.service.storage.get_events()
            # 数据库中只存 event_type（level 为运行时字段），这里按事件类型映射回提醒级别
            level_of = {"buy_trigger": "buy", "buy_unfilled": "info", "stop_loss": "danger", "take_profit": "success",
                        "watch": "info", "hold": "info", "buy_skip": "info"}
            for e in events:
                e["level"] = e.get("level") or level_of.get(e.get("event_type", ""), "info")
            last_date = max((e["event_date"] for e in events), default=None)
            important = [e for e in events if e["event_date"] == last_date and e["level"] in ("buy", "danger", "success")] if last_date else []
            if not important:
                tk.Label(self.rev_alerts, text=(f"{last_date}：当日无【触发买入】/【触发止损警报】/【触发止盈】事件" if last_date else "暂无追踪记录。点击右上角「盘后追踪复盘」运行。"),
                         bg=T.PANEL, fg=T.TEXT_DIM, font=T.F_SMALL).pack(anchor="w")
            else:
                for e in important:
                    color = {"buy": T.ACCENT, "danger": T.DANGER, "success": T.WARN}.get(e["level"], T.TEXT)
                    label = {"buy": "【触发买入】", "danger": "【触发止损警报】", "success": "【触发止盈】"}.get(e["level"], "【提醒】")
                    tk.Label(self.rev_alerts, text=f"{label}  {e['event_date']}  {e['code']} {e['name']}  {e['message']}", bg=T.PANEL, fg=color,
                             font=T.F_BODY_B, anchor="w", justify="left", wraplength=1150).pack(anchor="w", pady=1)
        except Exception as exc:  # noqa: BLE001
            self.log(f"刷新复盘失败：{exc}", "error")

    def _load_selected_report(self) -> None:
        name = self.rev_report_var.get()
        for p in getattr(self, "_reports", []):
            if p.name == name:
                self._load_report_path(str(p))
                return

    def _load_report_path(self, path: str) -> None:
        try:
            p = Path(path)
            text = p.read_text(encoding="utf-8", errors="replace")
            self.rev_report_var.set(p.name)
            self.rev_text.configure(state="normal")
            self.rev_text.delete("1.0", "end")
            for line in text.splitlines():
                tag = ""
                if line.startswith("# "):
                    tag = "h1"
                elif line.startswith("## "):
                    tag = "h2"
                elif "触发买入" in line:
                    tag = "buy"
                elif "触发止损警报" in line:
                    tag = "danger"
                elif "触发止盈" in line:
                    tag = "warn"
                self.rev_text.insert("end", line + "\n", tag)
            self.rev_text.configure(state="disabled")
        except Exception as exc:  # noqa: BLE001
            self.log(f"读取报告失败：{exc}", "error")

    def _open_report_dir(self) -> None:
        if self.service is None:
            return
        try:
            base = Path(self.service.config.get("tracker", {}).get("review", {}).get("export_dir") or "data/exports")
            if not base.is_absolute():
                base = self.service.root / base
            reports = base / "reports"
            reports.mkdir(parents=True, exist_ok=True)
            import os

            os.startfile(str(reports))  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            self.log(f"打开目录失败：{exc}", "error")

    # ================= 数据源 =================
    def _build_page_datasource(self, page: tk.Frame) -> None:
        self.page_header(page, "数据源连通性", "真实网络请求测试：腾讯 / 新浪（实时行情、日K、资金流向、行业板块、指数、全市场快照）", [
            ("开始测试", "primary", lambda: self._start_datasource_test()),
        ])
        holder = self.panel(page, "测试结果", fill="both", expand=True, padx=28, pady=(0, 10))
        cols = [("source", "数据源", 90, "w"), ("item", "接口", 190, "w"), ("ok", "结果", 84, "center"), ("elapsed", "耗时(s)", 76, "e"), ("detail", "详情", 640, "w")]
        self.ds_tree = make_tree(holder, cols, height=13)
        pack_tree(self.ds_tree)
        self.ds_summary = tk.Label(page, text="尚未测试。点击右上角「开始测试」发起真实网络请求（约 20–60 秒）。", bg=T.BG, fg=T.TEXT_DIM, font=T.F_SMALL, anchor="w")
        self.ds_summary.pack(fill="x", padx=30, pady=(0, 12))

    def _start_datasource_test(self) -> None:
        if self.service is None or self._busy:
            return
        self._show_page("datasource")
        self.run_bg("数据源连通性测试", lambda: self.service.test_data_sources(), self._on_ds_done)

    def _on_ds_done(self, results: list[dict[str, Any]]) -> None:
        self.ds_result = results
        for i in self.ds_tree.get_children():
            self.ds_tree.delete(i)
        ok_count = 0
        for idx, r in enumerate(results):
            if r["ok"]:
                ok_count += 1
            self.ds_tree.insert("", "end", values=(
                r["source"], r["item"], "✔ 正常" if r["ok"] else "✘ 失败", f"{r['elapsed']:.2f}", r["detail"],
            ), tags=("accent" if r["ok"] else "danger", "even" if idx % 2 else "odd"))
        failed = len(results) - ok_count
        self.ds_summary.configure(text=f"测试完成：{ok_count}/{len(results)} 项正常" + (f"；{failed} 项失败（东财部分接口限流属常见现象，已自动降级到腾讯/新浪）" if failed else "；全部正常"),
                                  fg=T.ACCENT if not failed else T.WARN)
        self._refresh_overview_data()

    # ================= 设置 =================
    def _build_page_settings(self, page: tk.Frame) -> None:
        self.page_header(page, "设置", "常用阈值与资金风控（保存后写入 config.yaml 并立即生效，首页/计划/持仓同步刷新）", [
            ("恢复默认显示", "secondary", self._refresh_settings),
            ("保存配置", "primary", self._save_settings),
        ])
        self.st_wrap = ScrollFrame(page, bg=T.BG)
        self.st_wrap.pack(fill="both", expand=True, padx=28, pady=(0, 14))
        body = self.st_wrap.body
        self.st_vars: dict[str, tk.StringVar] = {}
        groups = [
            ("资金与仓位红线", [
                ("trade_planner.total_capital", "总资金（元）"),
                ("tracker.simulation.initial_capital", "模拟账户初始资金（元）"),
                ("trade_planner.risk_limits.max_single_position_pct", "单票最大仓位（%）"),
                ("trade_planner.risk_limits.max_total_position_pct", "总仓位上限（%）"),
                ("trade_planner.risk_limits.max_holdings", "最多持有只数"),
                ("trade_planner.risk_limits.max_new_positions_per_day", "每日最多新开（只）"),
                ("trade_planner.risk_limits.max_sector_concentration_pct", "单一板块最大仓位（%）"),
                ("trade_planner.risk_limits.min_cash_reserve_pct", "最低现金保留（%）"),
            ]),
            ("建仓、止损与止盈", [
                ("trade_planner.entry.breakout_buffer_pct", "突破触发缓冲（%）"),
                ("trade_planner.entry.chase_limit_pct", "追高上限（%）"),
                ("trade_planner.stop_loss.hard_stop_pct", "硬止损（%，负值）"),
                ("trade_planner.stop_loss.max_loss_per_trade_pct", "单笔最大亏损占总资金（%）"),
                ("trade_planner.stop_loss.trailing_stop.activate_after_gain_pct", "移动止盈启动浮盈（%）"),
                ("trade_planner.stop_loss.trailing_stop.trail_distance_pct", "移动止盈回撤（%）"),
                ("trade_planner.take_profit.min_risk_reward_ratio", "最低盈亏比"),
            ]),
            ("大盘环境过滤", [
                ("trade_planner.market_filter.benchmark_code", "基准指数代码（如 sh000001）"),
                ("trade_planner.market_filter.ma_period", "均线周期"),
                ("trade_planner.market_filter.below_ma_max_total_position_pct", "跌破均线后总仓位上限（%）"),
                ("trade_planner.market_filter.deep_below_ma_pct", "低于均线超过该幅度强制空仓（%）"),
            ]),
            ("选股策略（volume_price_breakout）", [
                ("screener.strategies.volume_price_breakout.min_change_pct", "当日涨幅下限（%）"),
                ("screener.strategies.volume_price_breakout.max_change_pct", "当日涨幅上限（%）"),
                ("screener.strategies.volume_price_breakout.volume_ratio_min", "量比下限"),
                ("screener.strategies.volume_price_breakout.volume_ratio_max", "量比上限"),
                ("screener.strategies.volume_price_breakout.turnover_rate_min", "换手率下限（%）"),
                ("screener.strategies.volume_price_breakout.turnover_rate_max", "换手率上限（%）"),
                ("screener.strategies.volume_price_breakout.min_days_above_ma20", "连续站上 MA20 最少天数"),
                ("screener.strategies.volume_price_breakout.max_distance_from_ma20_pct", "偏离 MA20 最大幅度（%）"),
                ("screener.strategies.volume_price_breakout.sector_effect.min_sector_change_pct", "所属板块涨幅下限（%）"),
                ("screener.strategies.volume_price_breakout.min_amount_yuan", "成交额下限（元）"),
                ("screener.strategies.volume_price_breakout.min_float_market_cap", "流通市值下限（元）"),
                ("screener.strategies.volume_price_breakout.min_score", "最低入选评分"),
                ("screener.strategies.volume_price_breakout.max_candidates", "最多候选只数"),
            ]),
            ("股票池过滤", [
                ("universe.exclude_st", "剔除 ST / *ST / 退市"),
                ("universe.exclude_chinext", "剔除创业板（300/301）"),
                ("universe.exclude_star_market", "剔除科创板（688/689）"),
                ("universe.exclude_bse", "剔除北交所"),
                ("universe.min_listing_price", "股价下限（元）"),
                ("universe.max_listing_price", "股价上限（元）"),
            ]),
            ("请求与缓存", [
                ("data_sources.request.delay_seconds", "基准延时（秒）"),
                ("data_sources.request.delay_jitter_seconds", "随机抖动上限（秒）"),
                ("data_sources.request.max_retries_per_source", "单源重试次数"),
                ("data_sources.cache.ttl_seconds.quote", "实时行情缓存 TTL（秒）"),
                ("data_sources.cache.ttl_seconds.history_daily", "日K缓存 TTL（秒）"),
            ]),
        ]
        for gi, (gtitle, fields) in enumerate(groups):
            # 不使用 panel()：它内部先 pack 了 outer，再给 inner 单独 pack，无法再向 inner 追加子控件
            outer = tk.Frame(body, bg=T.BORDER)
            outer.pack(fill="x", pady=(0 if gi == 0 else 12, 0))
            card = tk.Frame(outer, bg=T.PANEL)
            card.pack(fill="both", expand=True, padx=1, pady=1)
            tk.Label(card, text=gtitle, bg=T.PANEL, fg=T.ACCENT, font=T.F_BODY_B).pack(anchor="w", padx=16, pady=(12, 6))
            grid = tk.Frame(card, bg=T.PANEL)
            grid.pack(fill="x", padx=16, pady=(0, 12))
            for fi, (path, label) in enumerate(fields):
                col = fi % 2
                r = fi // 2
                cell = tk.Frame(grid, bg=T.PANEL)
                cell.grid(row=r, column=col, sticky="w", padx=(0, 36), pady=5)
                tk.Label(cell, text=label, bg=T.PANEL, fg=T.TEXT_DIM, font=T.F_SMALL, width=28, anchor="w").pack(side="left")
                var = tk.StringVar(value="")
                self.st_vars[path] = var
                ent = tk.Entry(cell, textvariable=var, bg="#0a0f15", fg=T.TEXT, insertbackground=T.ACCENT, relief="flat", font=T.F_BODY, width=18,
                               highlightthickness=1, highlightbackground=T.BORDER, highlightcolor=T.ACCENT)
                ent.pack(side="left", ipady=3)
        self.st_note = tk.Label(body, text="", bg=T.BG, fg=T.TEXT_DIM, font=T.F_SMALL, anchor="w", justify="left", wraplength=900)
        self.st_note.pack(fill="x", padx=4, pady=(10, 6))
        tk.Label(body, text="提示：总资金与单票上限用于交易计划的仓位与整手股数计算；模拟账户初始资金用于模拟持仓与收益率的基准（尚未有持仓/成交记录时保存即重置基准，已有记录时仅影响新账户）。",
                 bg=T.BG, fg=T.TEXT_FAINT, font=T.F_SMALL, anchor="w", justify="left", wraplength=900).pack(fill="x", padx=4, pady=(0, 20))
        tk.Label(body, text=f"配置文件：{getattr(self.service, 'root', self.root_dir) / 'config.yaml' if self.service else self.root_dir / 'config.yaml'}", bg=T.BG, fg=T.TEXT_FAINT, font=T.F_SMALL).pack(anchor="w", padx=4, pady=(0, 16))
        self._refresh_settings()

    @staticmethod
    def _get_path(cfg: dict[str, Any], path: str) -> Any:
        node: Any = cfg
        for part in path.split("."):
            node = node[part]
        return node

    @staticmethod
    def _set_path(cfg: dict[str, Any], path: str, value: Any) -> None:
        parts = path.split(".")
        node = cfg
        for part in parts[:-1]:
            node = node[part]
        node[parts[-1]] = value

    def _refresh_settings(self) -> None:
        if not hasattr(self, "st_vars") or not self.st_vars:
            return
        for path, var in self.st_vars.items():
            try:
                var.set(str(self._get_path(self.cfg, path)))
            except Exception:  # noqa: BLE001
                var.set("")

    def _save_settings(self) -> None:
        if self.service is None or not self.st_vars:
            return
        import copy
        import yaml

        new_cfg = copy.deepcopy(self.cfg)
        errors: list[str] = []
        for path, var in self.st_vars.items():
            raw = var.get().strip()
            try:
                old = self._get_path(self.cfg, path)
            except Exception:  # noqa: BLE001
                continue
            try:
                if isinstance(old, bool):
                    value: Any = raw.lower() in ("true", "1", "yes", "是", "on")
                elif isinstance(old, int):
                    value = int(float(raw))
                elif isinstance(old, float):
                    value = float(raw)
                else:
                    value = raw
                self._set_path(new_cfg, path, value)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{path}: {exc}")
        tp = new_cfg["trade_planner"]
        rl = tp["risk_limits"]
        checks = [
            (rl["max_single_position_pct"] <= 0 or rl["max_single_position_pct"] > rl["max_total_position_pct"], "单票仓位上限必须 > 0 且不超过总仓位上限"),
            (tp["stop_loss"]["hard_stop_pct"] >= 0, "硬止损必须为负值（如 -5.0）"),
            (tp["take_profit"]["min_risk_reward_ratio"] < 1.0, "最低盈亏比必须 >= 1"),
            (rl["max_holdings"] < 1 or rl["max_new_positions_per_day"] < 1, "持仓只数/每日新开必须 >= 1"),
            (new_cfg["screener"]["strategies"]["volume_price_breakout"]["turnover_rate_min"] >= new_cfg["screener"]["strategies"]["volume_price_breakout"]["turnover_rate_max"], "换手下限必须小于上限"),
            (new_cfg["screener"]["strategies"]["volume_price_breakout"]["volume_ratio_min"] > new_cfg["screener"]["strategies"]["volume_price_breakout"]["volume_ratio_max"], "量比下限不能大于上限"),
            (new_cfg["screener"]["strategies"]["volume_price_breakout"]["min_change_pct"] >= new_cfg["screener"]["strategies"]["volume_price_breakout"]["max_change_pct"], "涨幅下限必须小于上限"),
            (new_cfg["data_sources"]["request"]["max_retries_per_source"] < 0, "重试次数不能为负"),
        ]
        errors += [msg for bad, msg in checks if bad]
        if errors:
            self.log("保存失败：" + "；".join(errors), "error")
            self.st_note.configure(text="保存失败：" + "；".join(errors), fg=T.DANGER)
            return
        try:
            from ashare_planner.config import _resolve_config_path, load_config

            # 与 load_config 保持同一路径解析规则（exe 同级 config.yaml 优先；缺失时回退数据目录），
            # 避免在测试或自定义 root_dir 下写错文件
            if self.config_path:
                cfg_path = Path(self.config_path)
            else:
                # 优先保存到当前运行根目录（root_dir）下的 config.yaml；不存在时再走全局解析
                candidate = Path(self.root_dir) / "config.yaml"
                cfg_path = candidate if candidate.exists() else _resolve_config_path()
            backup = cfg_path.with_suffix(".yaml.bak")
            backup.write_bytes(cfg_path.read_bytes())
            with cfg_path.open("w", encoding="utf-8") as fh:
                fh.write("# 由界面「设置」页保存的配置（原文件已备份为 config.yaml.bak）\n")
                yaml.safe_dump(new_cfg, fh, allow_unicode=True, sort_keys=False, default_flow_style=None, width=160)
            self.cfg = load_config(cfg_path)
            # 热更新：重建服务组件并同步模拟账户，首页/交易计划/模拟持仓立即按新配置显示
            self.service.apply_config(self.cfg)
            self._refresh_settings()
            self._refresh_overview_data()
            self._refresh_plans()
            self._refresh_positions()
            self._load_regime_bg()
            sim = self.cfg.get("tracker", {}).get("simulation", {})
            self.st_note.configure(
                text=(f"已保存 {datetime.now().strftime('%H:%M:%S')} 并立即生效（旧配置备份在 config.yaml.bak）；"
                      f"当前总资金 {float(self.cfg['trade_planner'].get('total_capital', 0)):,.0f} 元，"
                      f"单票上限 {float(self.cfg['trade_planner']['risk_limits']['max_single_position_pct']):g}%，"
                      f"模拟初始资金 {float(sim.get('initial_capital', 0)):,.0f} 元。"),
                fg=T.ACCENT,
            )
            self.log(f"配置已保存并生效：{cfg_path}（备份 config.yaml.bak）", "ok")
        except Exception as exc:  # noqa: BLE001
            self.st_note.configure(text=f"保存失败：{exc}", fg=T.DANGER)
            self.log(f"保存配置失败：{exc}", "error")

