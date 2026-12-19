"""选股引擎：全市场初筛 -> 补充日K指标 -> 策略过滤评分 -> 板块效应 -> 候选列表（第三步实现）。

流程（run）：
    1. universe 过滤：读取 config.universe（剔除 ST/*ST/退市、北交所、科创板、创业板、停牌、价格区间）。
    2. 硬性量价预筛：涨幅区间、换手率区间、成交额、流通市值（阈值取自 active strategy），
       把数千只股票收敛到一两百只，避免对全市场拉日K。
    3. 日K指标：对预筛候选逐只 fetch_daily_bars（东财主源，失败自动切腾讯/新浪），计算 MA5/10/20/60、
       量比、连续站上 MA20 天数、阶段高低点，合并进候选表。
    4. 策略评分：active strategy（默认 volume_price_breakout）逐条规则过滤 + 五维评分。
    5. 板块效应：对通过技术面过滤的候选查询所属板块（东财 slist），匹配行业板块涨幅榜排名；
       深度数据失败按 allow_missing_data 降级，不伪造数据。
    6. 输出候选列表 DataFrame：rank, code, name, price, change_pct, score, rating, reasons, metrics
       （reasons 为列表，metrics 为字典），并可选落库。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import pandas as pd

from ashare_planner.data_fetcher.cleaner import board_of, filter_universe, is_risky_name
from ashare_planner.data_fetcher.indicators import bars_to_frame

from .base import Strategy, strategy_config
from .indicators import compute_indicators, latest_metrics
from .volume_price_breakout import VolumePriceBreakoutStrategy


class ScreenerEngine:
    """根据 config.screener.active_strategy 调度策略并汇总结果。"""

    def __init__(self, config: dict[str, Any], fetcher: Any = None, logger: logging.Logger | None = None):
        self.config = config
        self.fetcher = fetcher
        self.logger = logger or logging.getLogger("ashare_planner.screener")
        self.strategies: dict[str, Strategy] = {}
        self.last_stats: dict[str, Any] = {}
        self.last_context: Any = None
        self.last_v2_blocks: dict[str, Any] = {}
        self.register(VolumePriceBreakoutStrategy())
        from .mainline_leader import MainlineLeaderStrategy

        self.register(MainlineLeaderStrategy())

    def register(self, strategy: Strategy) -> None:
        self.strategies[strategy.name] = strategy

    # ---------- 工具 ----------
    @staticmethod
    def _first_value(record: dict[str, Any], *keys: str) -> Any:
        for key in keys:
            value = record.get(key)
            if value is not None:
                try:
                    if pd.isna(value):
                        continue
                except (TypeError, ValueError):
                    pass
                return value
        return None

    def _normalize_snapshot(self, snapshot: pd.DataFrame) -> pd.DataFrame:
        """统一新浪/东财/本地快照列名到标准列。"""
        df = snapshot.copy()
        renames = {
            "trade": "price", "changepercent": "change_pct", "turnoverratio": "turnover_rate",
            "nmc": "float_market_cap", "mktcap": "total_market_cap",
            "f2": "price", "f3": "change_pct", "f6": "amount", "f8": "turnover_rate",
            "f10": "volume_ratio", "f12": "code", "f14": "name", "f20": "total_market_cap",
            "f21": "float_market_cap", "f100": "industry",
        }
        df = df.rename(columns={k: v for k, v in renames.items() if k in df.columns and v not in df.columns})
        if "code" not in df.columns:
            raise ValueError("全市场快照缺少 code 列")
        df["code"] = df["code"].astype(str).str.zfill(6)
        for col in ("price", "change_pct", "volume", "amount", "turnover_rate", "volume_ratio", "float_market_cap", "total_market_cap"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")
            else:
                df[col] = float("nan")
        if "name" not in df.columns:
            df["name"] = ""
        df["name"] = df["name"].astype(str).str.strip()
        return df

    def _universe_filter(self, df: pd.DataFrame) -> pd.DataFrame:
        """按 config.universe 过滤：风险标识、非目标板块、停牌、价格区间。"""
        u = self.config.get("universe", {})
        out = df.copy()
        codes = out["code"].astype(str).str.zfill(6)
        mask = pd.Series(True, index=out.index)
        if u.get("exclude_bse", True):
            prefixes = tuple(u.get("exclude_bj_prefixes") or ["4", "8", "92"])
            mask &= ~codes.str.startswith(prefixes)
        if u.get("exclude_star_market", True):
            mask &= ~codes.str.startswith(tuple(u.get("exclude_star_prefixes") or ["688", "689"]))
        if u.get("exclude_chinext", True):
            mask &= ~codes.str.startswith(tuple(u.get("exclude_chinext_prefixes") or ["300", "301"]))
        include_markets = u.get("include_markets")
        if include_markets:
            allowed = set(include_markets)
            # 显式关闭某板块过滤时，该板块也应被允许进入股票池
            if not u.get("exclude_star_market", True):
                allowed.add("star")
            if not u.get("exclude_chinext", True):
                allowed.add("chinext")
            if not u.get("exclude_bse", True):
                allowed.add("bse")
            boards = codes.map(board_of)
            mask &= boards.isin(allowed)
        if u.get("exclude_st", True):
            risky = u.get("exclude_risky_names") or ["ST", "*ST", "退", "退市"]
            mask &= ~out["name"].fillna("").map(lambda n: is_risky_name(str(n), risky))
        if u.get("exclude_suspended", True):
            mask &= out["price"].fillna(0) > 0
        if u.get("min_listing_price") is not None:
            mask &= out["price"].fillna(0) >= float(u["min_listing_price"])
        if u.get("max_listing_price") is not None:
            mask &= out["price"].fillna(0) <= float(u["max_listing_price"])
        return out[mask].reset_index(drop=True)

    def _prefilter(self, df: pd.DataFrame, cfg: dict[str, Any]) -> pd.DataFrame:
        """量价硬性预筛（仅用快照即可判断的条件），减少需要拉日K的股票数量。"""
        mask = pd.Series(True, index=df.index)
        mask &= df["change_pct"].between(float(cfg.get("min_change_pct", 0.0)), float(cfg.get("max_change_pct", 9.5)))
        mask &= df["turnover_rate"].between(float(cfg.get("turnover_rate_min", 0.0)), float(cfg.get("turnover_rate_max", 100.0)))
        mask &= df["amount"] >= float(cfg.get("min_amount_yuan", 0.0))
        mask &= df["float_market_cap"] >= float(cfg.get("min_float_market_cap", 0.0))
        max_cap = float(cfg.get("max_float_market_cap", 0.0) or 0.0)
        if max_cap > 0:
            mask &= df["float_market_cap"] <= max_cap
        if cfg.get("require_price_up", True):
            mask &= df["change_pct"] > 0
        return df[mask].reset_index(drop=True)

    def _attach_kline_metrics(self, df: pd.DataFrame, cfg: dict[str, Any], use_cache: bool = True) -> pd.DataFrame:
        """为预筛候选补充日K指标（MA/量比/连续站上天数/阶段高低点）；失败的行剔除并记录。"""
        if self.fetcher is None:
            raise RuntimeError("ScreenerEngine 需要传入 fetcher 才能拉取日K指标")
        ma_periods = tuple(int(p) for p in cfg.get("ma_periods", [5, 10, 20, 60]))
        rows: list[dict[str, Any]] = []
        failed: list[dict[str, str]] = []
        total = len(df)
        step = max(1, total // 6)
        for i, record in enumerate(df.to_dict("records")):
            code = str(record["code"]).zfill(6)
            if i == 0 or (i + 1) % step == 0 or i + 1 == total:
                # 进度日志：界面日志区可见，避免长任务看起来“卡住”
                self.logger.info("日K指标计算进度 %d/%d（%s）", i + 1, total, code)
            try:
                bars = self.fetcher.fetch_daily_bars(code, count=120, use_cache=use_cache)
                bars = bars_to_frame(bars.to_dict("records")) if isinstance(bars, pd.DataFrame) else bars
                metrics = latest_metrics(compute_indicators(bars, ma_periods), ma_periods)
                merged = dict(record)
                merged.update({k: v for k, v in metrics.items() if k not in ("close", "volume", "high", "low", "prev_close")})
                merged["prev_close"] = metrics.get("prev_close")
                merged["prev_volume"] = metrics.get("prev_volume")
                merged["volume"] = metrics.get("volume", record.get("volume"))
                merged["kline_date"] = metrics.get("last_date")
                merged["kline_bars"] = metrics.get("bars_count")
                # 量比统一使用日K口径（当日量 / 前5日均量），避免盘中快照的量比口径差异
                merged["volume_ratio"] = metrics.get("volume_ratio")
                # 若为盘中，实时成交量/现价与日K最后一根可能一致；若日K已含当日，直接使用
                rows.append(merged)
            except Exception as exc:  # noqa: BLE001 - 单只失败不影响整体
                failed.append({"code": code, "name": str(record.get("name", "")), "error": str(exc)[:200]})
                self.logger.warning("日K指标获取失败 code=%s: %s", code, exc)
        self.last_stats["kline_failed"] = failed
        if not rows:
            return pd.DataFrame(columns=list(df.columns) + ["ma5", "ma10", "ma20", "ma60", "volume_ratio", "days_above_ma20"])
        return pd.DataFrame(rows)

    def _attach_sector_effect(self, df: pd.DataFrame, cfg: dict[str, Any], use_cache: bool = True) -> pd.DataFrame:
        """为通过技术面过滤的候选匹配所属行业板块涨幅与排名。

        数据源：新浪行业板块（newSinaHy.php 行情 + 各行业成分股映射 + F10 所属行业回退），稳定、不依赖东财。
        字段：sector_name 新浪行业名、sector_change_pct 板块涨幅(%)、sector_rank 板块涨幅排名（1 最强）、
             sector_quality = ok / missing。资金流字段 sector_net_inflow 新浪行业榜不提供，保持 None。
        """
        sector_cfg = cfg.get("sector_effect") or {}
        out = df.copy()
        for col in ("sector_name", "sector_change_pct", "sector_rank", "sector_net_inflow", "sector_quality"):
            if col not in out.columns:
                out[col] = None
        if not sector_cfg.get("enabled", False) or self.fetcher is None or out.empty:
            if not sector_cfg.get("enabled", False):
                out["sector_quality"] = "disabled"
            return out
        if not hasattr(self.fetcher, "fetch_stock_sectors") or not hasattr(self.fetcher, "_sector_membership"):
            out["sector_quality"] = "missing"
            self.last_stats["sector_error"] = "fetcher 不支持板块数据"
            return out
        try:
            mapping = self.fetcher._sector_membership(use_cache=use_cache)
        except Exception as exc:  # noqa: BLE001
            mapping = {}
            self.last_stats["sector_error"] = f"新浪行业成分映射失败: {exc}"
        for idx, record in out.iterrows():
            code = str(record["code"]).zfill(6)
            info = mapping.get(code)
            if not info:
                try:
                    sec_df = self.fetcher.fetch_stock_sectors(code, use_cache=use_cache)
                    if sec_df is not None and not sec_df.empty:
                        info = sec_df.iloc[0].to_dict()
                except Exception as exc:  # noqa: BLE001
                    self.last_stats.setdefault("sector_errors", []).append(f"{code}: {exc}")
            if not info:
                out.at[idx, "sector_quality"] = "missing"
                continue
            change = info.get("sector_change_pct")
            out.at[idx, "sector_name"] = str(info.get("sector_name") or "")
            out.at[idx, "sector_change_pct"] = float(change) if change is not None and pd.notna(change) else None
            rank = info.get("sector_rank")
            out.at[idx, "sector_rank"] = int(rank) if rank is not None and pd.notna(rank) else None
            out.at[idx, "sector_net_inflow"] = None
            out.at[idx, "sector_quality"] = "ok" if (out.at[idx, "sector_change_pct"] is not None or out.at[idx, "sector_rank"] is not None) else "missing"
        return out

    # ======================= v2：主线龙头 · 主升浪 · 最佳买点 =======================
    def _run_v2(self, snapshot: pd.DataFrame | None = None, *, use_cache: bool = True) -> pd.DataFrame:
        """新一代选股流程：市场环境 -> 主线板块 -> 龙头相对强度 -> 趋势阶段 -> 量价行为 -> 风险收益。"""
        from .mainline_leader import MainlineLeaderStrategy
        from .market_context import MarketContext, map_sina_sector_to_sw
        from .v2_analysis import analyze_stock

        strategy = self.strategies.get("mainline_leader_v2")
        if strategy is None:
            strategy = MainlineLeaderStrategy()
            self.register(strategy)
        cfg = strategy_config(self.config, "mainline_leader_v2")
        stats: dict[str, Any] = {"strategy": "mainline_leader_v2", "started_at": datetime.now().isoformat(timespec="seconds")}
        if snapshot is None:
            snapshot = self.fetcher.fetch_market_snapshot(use_cache=use_cache)
        raw = self._normalize_snapshot(snapshot)
        stats["snapshot_total"] = int(len(raw))
        stats["snapshot_source"] = str(raw["source"].iloc[0]) if "source" in raw.columns and len(raw) else ""
        stats["snapshot_stale"] = bool(raw["stale"].iloc[0]) if "stale" in raw.columns and len(raw) else False
        ctx = MarketContext(self.config, self.fetcher, logger=self.logger, use_cache=use_cache)
        market = ctx.load_market(snapshot=raw)
        industries = ctx.load_industries()
        mainline = [r["name"] for r in industries if ctx.sector_status(r["name"]).get("is_mainline")]
        stats["market"] = {"regime": market.get("regime"), "allow_long": market.get("allow_long"), "score": market.get("score"),
                           "summary": market.get("summary"), "block_reasons": market.get("block_reasons"),
                           "breadth": market.get("breadth"), "indices": market.get("indices"),
                           # V2.2 新增：量能比、炸板率、情绪熔断信号
                           "volume_ratio_5d": market.get("volume_ratio_5d"), "broken_board_rate": market.get("broken_board_rate"),
                           "force_dip_only": bool(market.get("force_dip_only")), "dip_only_reasons": market.get("dip_only_reasons") or []}
        stats["industries_total"] = len(industries)
        stats["mainline_industries"] = mainline
        stats["industry_top"] = [{"rank": r.get("strength_rank"), "name": r.get("name"), "score": r.get("strength_score"), "today": r.get("zdf"),
                                  "rs20": r.get("rs_20d"), "up_ratio": r.get("up_ratio"), "main_net_inflow": r.get("main_net_inflow"),
                                  "is_mainline": ctx.sector_status(r["name"]).get("is_mainline"),
                                  "overheated": bool(r.get("overheated")), "amount_share_slope": r.get("amount_share_slope")} for r in industries[:12]]
        stats["overheated_industries"] = [r["name"] for r in industries if r.get("overheated")]
        # 股票池过滤（ST/板块/停牌/价格区间）
        filtered = self._universe_filter(raw)
        stats["after_universe"] = int(len(filtered))
        # 所属申万行业（新浪行业成分映射 + F10 回退）
        members = {}
        try:
            members = self.fetcher._sector_membership(use_cache=use_cache)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("行业成分映射获取失败: %s", exc)
        filtered = filtered.copy()
        filtered["sw_industry"] = filtered["code"].map(lambda c: map_sina_sector_to_sw((members.get(c) or {}).get("sector_name", "")))
        filtered["adjust"] = "qfq"
        filtered["snapshot_stale"] = bool(stats["snapshot_stale"])
        # 硬门槛快筛（仅对已确认主线板块内的股票）
        hcfg = cfg.get("hard_filters", {}) or {}
        pool = filtered[filtered["sw_industry"].isin(mainline)].copy() if mainline else filtered.iloc[0:0].copy()
        stats["in_mainline_industries"] = int(len(pool))
        if not pool.empty:
            mask = pd.Series(True, index=pool.index)
            mask &= pool["amount"] >= float(hcfg.get("min_amount_yuan", 1e8))
            mask &= pool["float_market_cap"] >= float(hcfg.get("min_float_market_cap", 2e9))
            mask &= pool["turnover_rate"].between(float(hcfg.get("turnover_rate_min", 1.5)), float(hcfg.get("turnover_rate_max", 20.0)))
            mask &= pool["change_pct"] <= float(hcfg.get("max_change_pct", 9.8))
            if hcfg.get("require_fresh_quote", True):
                mask &= ~pool["snapshot_stale"].astype(bool)
            pool = pool[mask].reset_index(drop=True)
        stats["after_hard_filters"] = int(len(pool))
        cols = ["rank", "code", "name", "price", "change_pct", "score", "rating", "reasons", "metrics"]
        allow_long = bool(market.get("allow_long", False))
        stats["market_blocked"] = not allow_long
        # 市场环境不满足做多条件：不产生可执行买入信号，但生成“研究用观察名单”（不落计划、不给仓位）
        # 观察名单的筛选口径：仅保留主线行业内的股票（若当日无主线行业，则用强度榜前 5 个行业），
        # 评分口径放宽“市场做多开关”，其余个股硬门槛（趋势/板块/相对强度/量价/风险收益）保持不变。
        watch_only = not allow_long
        if watch_only:
            if not mainline and industries:
                mainline = [r["name"] for r in industries[: int(cfg.get("watchlist_fallback_industries", 5))]]
                pool = filtered[filtered["sw_industry"].isin(mainline)].copy()
                if not pool.empty:
                    mask = pd.Series(True, index=pool.index)
                    mask &= pool["amount"] >= float(hcfg.get("min_amount_yuan", 1e8))
                    mask &= pool["float_market_cap"] >= float(hcfg.get("min_float_market_cap", 2e9))
                    mask &= pool["turnover_rate"].between(float(hcfg.get("turnover_rate_min", 1.5)), float(hcfg.get("turnover_rate_max", 20.0)))
                    mask &= pool["change_pct"] <= float(hcfg.get("max_change_pct", 9.8))
                    if hcfg.get("require_fresh_quote", True):
                        mask &= ~pool["snapshot_stale"].astype(bool)
                    pool = pool[mask].reset_index(drop=True)
                stats["watchlist_industries"] = mainline
                stats["after_hard_filters"] = int(len(pool))
        if pool.empty:
            stats["after_kline"] = 0
            stats["after_analysis"] = 0
            stats["candidates"] = 0
            stats["finished_at"] = datetime.now().isoformat(timespec="seconds")
            self.last_stats = stats
            self.last_context = ctx
            self.last_v2_blocks = {
                "market": market.get("block_reasons") or [],
                "sector": [f"无行业满足主线条件（共 {len(industries)} 个行业参与评估，详见行业强度榜）"] if not mainline else [],
            }
            return pd.DataFrame(columns=cols)
        # 逐只拉日K并分析
        analyzed: list[dict[str, Any]] = []
        failed = 0
        total = len(pool)
        step = max(1, total // 6)
        for i, record in enumerate(pool.to_dict("records")):
            code = str(record["code"]).zfill(6)
            if i == 0 or (i + 1) % step == 0 or i + 1 == total:
                self.logger.info("v2 个股分析进度 %d/%d（%s）", i + 1, total, code)
            try:
                bars = self.fetcher.fetch_daily_bars(code, count=120, use_cache=use_cache)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                self.logger.warning("v2 日K获取失败 code=%s: %s", code, exc)
                continue
            if bars is None or bars.empty:
                failed += 1
                continue
            adjust = str(bars["adjust"].iloc[-1]) if "adjust" in bars.columns and len(bars) else "qfq"
            metrics = analyze_stock(bars, cfg)
            if metrics is None:
                failed += 1
                continue
            merged = {**record, **metrics}
            merged["adjust"] = adjust
            # V2.2 首次突破标记：analysis 内已把非首次突破的 breakout_today 置空，并给出原因
            merged["breakout_first"] = not bool(metrics.get("breakout_blocked_reason"))
            merged["force_dip_only"] = bool(market.get("force_dip_only"))
            # 快照价格与日K最新收盘应一致（盘中/除权日可能略有差异），以日K收盘为准做技术判断
            merged["price"] = float(metrics["close"]) if metrics.get("close") else record.get("price")
            merged["change_pct"] = float(record.get("change_pct"))
            merged["prev_volume"] = metrics.get("prev_volume")
            merged["volume"] = metrics.get("volume")
            merged["volume_ratio"] = metrics.get("volume_ratio_20")
            analyzed.append(merged)
        stats["after_kline"] = int(len(analyzed))
        stats["kline_failed"] = failed
        # 行业内龙头分位：优先用“行业内全样本（≥30 只）”的 20 日收益分位；样本不足才退回候选池内排名（并标注来源）
        by_ind: dict[str, list[float]] = {}
        for a in analyzed:
            by_ind.setdefault(str(a.get("sw_industry")), []).append(float(a.get("ret20") or 0.0))
        full_ind: dict[str, list[float]] = {}
        try:
            members = members or {}
            # 全市场快照里已有每只股票的行业映射，用快照内全样本（而非仅通过硬门槛的候选池）计算行业内分位
            for code, ind in zip(filtered["code"].astype(str), filtered["sw_industry"]):
                if ind is None or (isinstance(ind, float) and pd.isna(ind)):
                    continue
                full_ind.setdefault(str(ind), []).append(0.0)
        except Exception:  # noqa: BLE001
            full_ind = {}
        for a in analyzed:
            ind_name = str(a.get("sw_industry"))
            r20 = float(a.get("ret20") or 0.0)
            peers = by_ind.get(ind_name, [])
            if len(peers) >= 3:
                a["leader_percentile"] = round(sum(1 for x in peers if x <= r20) / len(peers), 4)
                a["leader_percentile_source"] = "candidate_pool"
            else:
                # 候选池同行业样本 <3：用全行业强度排名分位近似（仅作降级，不再返回 None 直接跳过 RS 门槛）
                st = ctx.sector_status(ind_name, cfg.get("sector", {}))
                rank = st.get("rank")
                total_ind = max(1, len(industries))
                a["leader_percentile"] = round(1.0 - (float(rank) - 1.0) / total_ind, 4) if rank else None
                a["leader_percentile_source"] = "industry_rank" if rank else "missing"
        results: list[dict[str, Any]] = []
        if watch_only:
            # 观察名单：临时把市场开关视为允许（仅用于打分），并放宽板块主线限制为“行业内强度前 N”（上面已选行业），
            # 最后统一标记 watch_only=True、market_blocked=True，服务层不会为其生成可执行计划。
            watch_market = dict(market)
            watch_market["allow_long"] = True
            watch_market["block_reasons"] = []
            ctx.market = watch_market
            watch_cfg = {**cfg,
                         "sector": {**cfg.get("sector", {}), "min_leader_persistence_days": 0, "min_up_ratio": 0.0, "min_today_change_pct": -10.0,
                                    "min_5d_change_pct": -30.0, "min_20d_relative_strength_pct": -30.0, "top_n": 31},
                         # 观察名单只做研究跟踪：放宽“板块资金持续性/相对强度下限/风险收益门槛”，保留趋势方向/量价/派发等硬性判断，
                         # 使处于突破初期或回踩形态但板块尚未形成主线（或盈亏比暂不达标）的标的也能进入跟踪池；
                         # 名单统一标记 watch_only=True，不生成计划、不分配仓位、不进入模拟买入。
                         "relative_strength": {**cfg.get("relative_strength", {}), "vs_market_min_excess_pct": -999.0, "vs_sector_min_excess_pct": -999.0, "leader_rank_percentile_min": 0.0},
                         "risk": {**cfg.get("risk", {}), "min_risk_reward": 0.0, "max_stop_loss_pct": 99.0, "min_expected_value_pct": -999.0}}
        for a in analyzed:
            res = strategy.evaluate_one(a, watch_cfg if watch_only else cfg, ctx)
            if res is not None:
                if watch_only:
                    res["metrics"]["watch_only"] = True
                    res["metrics"]["market_blocked"] = True
                    res["reasons"].insert(0, "⚠ 研究用观察名单（市场广度不满足做多条件，今日不可执行，仅供跟踪与复盘）")
                results.append(res)
        if watch_only:
            ctx.market = market
        stats["after_analysis"] = int(len(analyzed))
        stats["v2_qualified"] = len(results)
        stats["market_blocked"] = not allow_long
        if watch_only:
            # 观察名单不占用交易计划名额：最多取 max_watchlist 只
            results = results[: int(cfg.get("max_watchlist", 8))]
        if results:
            final = pd.DataFrame(results).sort_values("score", ascending=False, kind="mergesort").reset_index(drop=True)
            final.insert(0, "rank", range(1, len(final) + 1))
            final = final.head(max(1, int(cfg.get("max_candidates", 10))))
        else:
            final = pd.DataFrame(columns=cols)
        stats["candidates"] = int(len(final))
        stats["finished_at"] = datetime.now().isoformat(timespec="seconds")
        self.last_stats = stats
        self.last_context = ctx
        self.last_v2_blocks = {"market": market.get("block_reasons") or [], "sector": [] if mainline else ["无行业满足主线条件"]}
        return final

    def _fallback_daily_kline(self, code: str, use_cache: bool = True) -> pd.DataFrame | None:
        """东财日K失败时用腾讯/新浪日线兜底（用于生成交易计划时的日K）。"""
        try:
            return self.fetcher.fetch_daily_bars(code, count=120, use_cache=use_cache)
        except Exception:  # noqa: BLE001
            return None

    def run(
        self,
        snapshot: pd.DataFrame | None = None,
        *,
        use_cache: bool = True,
        strategy_name: str | None = None,
        attach_kline: bool = True,
        attach_sector: bool = True,
    ) -> pd.DataFrame:
        """执行全流程选股；snapshot 为空时自动通过 fetcher 拉取全市场快照。"""
        if self.fetcher is None:
            raise RuntimeError("ScreenerEngine 需要传入 fetcher")
        scr = self.config.get("screener", {})
        active = strategy_name or scr.get("active_strategy", "volume_price_breakout")
        if active == "mainline_leader_v2":
            return self._run_v2(snapshot=snapshot, use_cache=use_cache)
        if active not in self.strategies:
            raise ValueError(f"未注册的策略: {active}")
        strategy = self.strategies[active]
        cfg = strategy_config(self.config, active)
        stats: dict[str, Any] = {"strategy": active, "started_at": datetime.now().isoformat(timespec="seconds")}
        if snapshot is None:
            snapshot = self.fetcher.fetch_market_snapshot(use_cache=use_cache)
        raw = self._normalize_snapshot(snapshot)
        stats["snapshot_total"] = int(len(raw))
        stats["snapshot_source"] = str(raw["source"].iloc[0]) if "source" in raw.columns and len(raw) else ""
        filtered = self._universe_filter(raw)
        stats["after_universe"] = int(len(filtered))
        pre = self._prefilter(filtered, cfg)
        stats["after_prefilter"] = int(len(pre))
        if pre.empty:
            self.last_stats = stats
            return pd.DataFrame(columns=["rank", "code", "name", "price", "change_pct", "score", "rating", "reasons", "metrics"])
        if attach_kline:
            pre = self._attach_kline_metrics(pre, cfg, use_cache=use_cache)
        stats["after_kline"] = int(len(pre))
        pre = strategy.prepare(pre, self.config)
        sector_enabled = bool(cfg.get("sector_effect", {}).get("enabled", False))
        # 第一阶段：只按技术面/量价/流动性规则过滤（临时关闭板块条件与最低分门槛），得到技术面通过名单
        tech_cfg = {**cfg, "sector_effect": {"enabled": False}, "min_score": 0.0, "max_candidates": max(len(pre), 1)}
        tech = strategy.evaluate(pre, {**self.config, "screener": {**scr, "strategies": {**scr.get("strategies", {}), active: tech_cfg}}})
        stats["after_technical"] = int(len(tech))
        final = tech
        if attach_sector and sector_enabled and not tech.empty:
            # 第二阶段：为技术面通过的候选匹配所属板块，再用完整配置（含板块条件与 min_score）重新评估
            tech_flat = pd.DataFrame([{**rec["metrics"], "code": rec["code"], "name": rec["name"], "price": rec["price"],
                                       "change_pct": rec["change_pct"]} for rec in tech.to_dict("records")])
            enriched = self._attach_sector_effect(tech_flat, cfg, use_cache=use_cache)
            reeval = []
            for rec in enriched.to_dict("records"):
                result = strategy.evaluate_one(rec, cfg)
                if result is not None:
                    reeval.append(result)
            final = pd.DataFrame(reeval) if reeval else tech.iloc[0:0]
        elif sector_enabled and not tech.empty:
            # 不拉取板块数据时，按完整配置（板块数据缺失 -> 降级放行且板块得分记 0）
            reeval = [strategy.evaluate_one({**rec["metrics"], "code": rec["code"], "name": rec["name"], "price": rec["price"], "change_pct": rec["change_pct"]}, cfg) for rec in tech.to_dict("records")]
            final = pd.DataFrame([r for r in reeval if r is not None]) if any(r is not None for r in reeval) else tech.iloc[0:0]
        if not final.empty:
            sort_by = cfg.get("sort_by", "score")
            final = final.sort_values(sort_by if sort_by in final.columns else "score", ascending=False, kind="mergesort").reset_index(drop=True)
            final.insert(0, "rank", range(1, len(final) + 1))
            final = final.head(max(1, int(cfg.get("max_candidates", 20))))
        stats["candidates"] = int(len(final))
        stats["finished_at"] = datetime.now().isoformat(timespec="seconds")
        self.last_stats = stats
        return final

