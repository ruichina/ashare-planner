"""回测执行器：A/B/C/D 四策略对照、评分分组收益、5/10/20 日前向收益、时间顺序样本外（滚动）验证、报告导出。"""

from __future__ import annotations

import copy as _copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .engine import PortfolioBacktester
from .metrics import compute_metrics, factor_ic_analysis, forward_returns_stats, score_bucket_stats
from .strategies import STRATEGIES, StrategyContext

# 策略要求至少 70 根历史（MA60 + 回看窗口）才可能出信号；在此之前的日子不是“可评估交易日”。
WARMUP_BARS = 70
# 单折平仓笔数低于该阈值时，胜率/盈亏比的置信区间宽到无法解读，报告必须显式标注。
MIN_TRADES_PER_FOLD = 30
# 策略E（主线龙头 v2 · 统一执行引擎）在报告/滚动验证/留出集中的统一标签。
V2_LABEL = "策略E 主线龙头v2（统一执行引擎·V2.2）"


class BacktestRunner:
    def __init__(self, config: dict[str, Any], store: Any, *, logger: Any = None):
        self.config = config
        self.store = store
        self.logger = logger
        # 跨 run/walk_forward/holdout 共享的因子帧缓存（code -> compute_v2_frame 结果，只依赖行情本身）。
        self._frame_cache: dict[str, Any] = {}
        # 跨 run/walk_forward/holdout 共享的逐日策略E信号缓存（date -> generate 的原始结果）。
        # 引擎逐日生成只依赖该日及之前的行情（_day/_market/_top3_cache 均按日期缓存），
        # 与调用顺序无关；执行引擎会给信号打 _gap_veto 等标记，所以每次使用前深拷贝。
        self._v2_signal_cache: dict[str, list[dict[str, Any]]] = {}

    def _load(self) -> tuple[dict[str, pd.DataFrame], dict[str, str], list[str], pd.DataFrame | None]:
        panel = self.store.load_panel(min_bars=int(self.config.get("backtest", {}).get("min_bars", 70)))
        meta: dict[str, dict[str, str]] = {}
        try:
            for code, name, industry, list_date, delist_date in self.store.conn.execute(
                    "SELECT code, COALESCE(name,''), COALESCE(industry,''), COALESCE(list_date,''), COALESCE(delist_date,'') FROM stock_meta").fetchall():
                meta[str(code).zfill(6)] = {"name": name or "", "industry": industry or "",
                                            "list_date": list_date or "", "delist_date": delist_date or ""}
        except Exception:  # noqa: BLE001
            pass
        for code, df in panel.items():
            if meta.get(code, {}).get("name"):
                df["name"] = meta[code]["name"]
            elif "name" in df.columns and df["name"].fillna("").str.len().gt(0).any():
                df["name"] = df["name"].fillna(code)
            else:
                df["name"] = code
        industry_map = {code: meta.get(code, {}).get("industry", "") for code in panel}
        dates = sorted({d for df in panel.values() for d in df["date"].astype(str).str[:10].tolist()})
        benchmark = None
        try:
            benchmark = self.store.load_index("sh000300")
        except Exception:  # noqa: BLE001
            pass
        if benchmark is not None and benchmark.empty:
            benchmark = None
        self._meta = meta
        return panel, industry_map, dates, benchmark

    def _evaluable_dates(self, panel: dict[str, pd.DataFrame], dates: list[str], *, min_stocks: int = 30) -> tuple[list[str], list[str]]:
        """切出“预热完成后的可评估交易日”。

        原实现把预热期也算进 universe.trading_days（750 天里前 65 天不可能出信号），
        导致报告里的“交易日数”与真实可评估区间不符，滚动验证第 1 折也几乎无样本。
        """
        warmup = int(self.config.get("backtest", {}).get("warmup_bars", WARMUP_BARS))
        if len(dates) <= warmup:
            return [], dates
        usable = dates[warmup:]
        # 再按“当日有足够多股票已具备 70 根历史”过滤，避免上市首日不足的次新股把日历拉长
        idx_map = {code: {str(d)[:10]: i for i, d in enumerate(df["date"].astype(str).str[:10])} for code, df in panel.items()}
        kept: list[str] = []
        for d in usable:
            ready = sum(1 for code, rows in idx_map.items() if (rows.get(d) or 0) >= warmup)
            if ready >= min_stocks:
                kept.append(d)
        # 历史扩容后，早期年度（2010–2020）只覆盖部分股票（在位率不足 95%），与密集段样本口径不一致；
        # coverage() 给出“在位率≥阈值”的连续密集段起点，默认只在该段内生成信号/做滚动与留出验证。
        if kept and bool(self.config.get("backtest", {}).get("dense_only", True)):
            dense_start = None
            try:
                cov = self.store.coverage()
                if isinstance(cov, dict):
                    dense_start = cov.get("dense_start")
            except Exception:  # noqa: BLE001
                dense_start = None
            if dense_start:
                kept = [d for d in kept if str(d)[:10] >= str(dense_start)[:10]]
        return kept, dates[:warmup]

    def _universe_block(self, panel: dict[str, pd.DataFrame], dates: list[str], eval_dates: list[str],
                        warmup: list[str]) -> dict[str, Any]:
        meta = getattr(self, "_meta", {}) or {}
        delisted = [c for c in panel if meta.get(c, {}).get("delist_date")]
        coverage: dict[str, Any] = {}
        try:
            coverage = self.store.coverage()
        except Exception:  # noqa: BLE001
            coverage = {}
        return {
            "stocks": len(panel),
            "delisted_stocks": len(delisted),
            "trading_days": len(dates),
            "warmup_days": len(warmup),
            "evaluable_days": len(eval_dates),
            "start": eval_dates[0] if eval_dates else (dates[0] if dates else None),
            "end": eval_dates[-1] if eval_dates else (dates[-1] if dates else None),
            "raw_start": dates[0] if dates else None,
            "raw_end": dates[-1] if dates else None,
            "coverage": coverage,
        }

    def run(self, *, start: str | None = None, end: str | None = None, strategies: list[str] | None = None,
            progress: Any = None, max_hold_days: int | None = None) -> dict[str, Any]:
        bt_cfg = self.config.get("backtest", {})
        panel, industry_map, dates, benchmark = self._load()
        eval_dates, warmup_dates = self._evaluable_dates(panel, dates)
        if start:
            eval_dates = [d for d in eval_dates if d >= start]
        if end:
            eval_dates = [d for d in eval_dates if d <= end]
        if len(eval_dates) < 30 or len(panel) < 5:
            raise ValueError(f"历史数据不足：可评估交易日 {len(eval_dates)} 天、股票 {len(panel)} 只（至少需要 30 天 / 5 只）。"
                             f"请先运行 backtest.py fetch 抓取历史数据。")
        # 交易引擎需要连续日历（含预热期）才能计算均线；信号只从可评估日开始生成
        ctx = StrategyContext(panel, industry_map, eval_dates, self.config, benchmark, frame_cache=self._frame_cache)
        hold = int(max_hold_days or bt_cfg.get("max_hold_days", 20))
        # 权益曲线只覆盖可评估区间：把 70 天预热期计入曲线会摊薄年化收益、并让最大回撤起点无意义
        bt = PortfolioBacktester(self.config, panel, eval_dates, industry_map, benchmark)
        chosen = strategies or list(STRATEGIES.keys())
        # V2.2 统一执行引擎：Strategy E = 主线龙头 v2 + TradePlanner 交易计划（与实盘同源），默认加入对照
        want_v2 = "E" in chosen or bool(bt_cfg.get("include_v2_aligned", True))
        chosen = [k for k in chosen if k != "E"]
        results: dict[str, Any] = {}
        # 每日信号（供前向收益统计）：只在“预热完成后的可评估交易日”生成，避免把无信号的预热期算进样本
        for key in chosen:
            strat = STRATEGIES[key](self.config)
            signals: dict[str, list[dict[str, Any]]] = {}
            step = int(bt_cfg.get("signal_every_n_days", 1)) if key == "A" else 1
            scan_days = eval_dates[::max(1, step)]
            for di, d in enumerate(scan_days):
                if progress and di % 20 == 0:
                    progress(key, di, len(scan_days))
                sigs = strat.generate(d, ctx)
                if sigs:
                    signals[d] = sigs
            res = bt.run(signals, hold_days=hold)
            results[key] = {"label": strat.label, "metrics": res["metrics"], "trades": res["trades"], "equity_curve": res["equity_curve"]}
            if key in ("A", "B", "C", "D"):
                # 前向收益统计（信号日收盘→未来 N 个交易日收盘），以全市场等权为基准
                records = self._forward_returns(signals, panel, dates)
                results[key]["forward"] = forward_returns_stats(records)
                results[key]["score_buckets"] = score_bucket_stats(records) if records and any(r.get("score") is not None for r in records) else {}
                results[key]["signal_count"] = len(records)
        if want_v2:
            ev = self._run_v2_aligned(panel, industry_map, dates, benchmark, hold, progress, eval_dates=eval_dates)
            if ev is not None:
                results["E"] = ev
        report = {"created_at": datetime.now().isoformat(timespec="seconds"),
                  "universe": self._universe_block(panel, dates, eval_dates, warmup_dates),
                  "max_hold_days": hold, "strategies": results, "notes": self._notes(panel, dates, eval_dates, warmup_dates)}
        return report

    def _calibrated_v2_config(self) -> dict[str, Any]:
        """回测副本的 v2 校准（不改动实盘 config.yaml）。"""
        import copy as _copy

        # 回测样本校准：历史全库约 2256 只股票（实盘约 5500 只），真实目标价（20日箱体前高/布林上轨）距现价
        # 通常只有 2%~6%，在「真实盈亏比 ≥2」门槛下几乎无样本（实测 130 只样本、55 个可做多交易日里，形态合格候选
        # 中真实 rr 中位数仅 0.23，rr≥1.5 仅 2 个）。因此仅对回测副本校准风险门槛（不改动实盘 config.yaml）：
        # min_real_risk_reward / min_risk_reward 下调为 0.25，min_expected_value_pct 下调为 -5.0，max_stop_loss_pct
        # 放宽到 15，min_score 下调到 45；其余规则（倒U型 RS、形态反转、首次突破限流、市场情绪熔断、ATR 自适应
        # 移动止盈、隔夜高开过滤）全部保留原样。
        bt_cfg = self.config.get("backtest", {}) or {}
        cal_cfg = _copy.deepcopy(self.config)
        if bool(bt_cfg.get("calibrate_for_sample", True)):
            v2 = cal_cfg["screener"]["strategies"]["mainline_leader_v2"]
            v2.setdefault("risk", {})["min_risk_reward"] = float(bt_cfg.get("calibrated_min_risk_reward", 0.25))
            v2["risk"]["min_expected_value_pct"] = float(bt_cfg.get("calibrated_min_expected_value_pct", -5.0))
            v2["risk"]["max_stop_loss_pct"] = float(bt_cfg.get("calibrated_max_stop_loss_pct", 15.0))
            v2["min_score"] = float(bt_cfg.get("calibrated_min_score", 45.0))
            cal_cfg.setdefault("trade_planner", {}).setdefault("take_profit", {})["min_real_risk_reward"] = float(bt_cfg.get("calibrated_min_real_rr", 0.25))
        return cal_cfg

    def _run_v2_segment(self, cal_cfg: dict[str, Any], panel: dict[str, pd.DataFrame], industry_map: dict[str, str],
                        dates: list[str], benchmark: pd.DataFrame | None, hold: int, scan_days: list[str],
                        progress: Any = None, key: str = "E") -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
        """在 scan_days 上运行策略E（统一执行引擎）。

        dates 传完整日历：指标均线与行业历史需要连续序列；信号与成交只使用 scan_days 内的日期，
        因此滚动验证/留出集可以直接传对应子区间而保持与全区间回测相同的预热与行业口径。
        """
        from .v2_backtest import V2BacktestEngine

        ctx = StrategyContext(panel, industry_map, dates, cal_cfg, benchmark, frame_cache=self._frame_cache)
        sh_index = None
        try:
            sh_index = self.store.load_index("sh000001")
        except Exception:  # noqa: BLE001
            sh_index = None
        engine = V2BacktestEngine(cal_cfg, ctx, regime_benchmark=sh_index)
        signals: dict[str, list[dict[str, Any]]] = {}
        cache = self._v2_signal_cache
        for di, d in enumerate(scan_days):
            if progress and di % 20 == 0:
                progress(key, di, len(scan_days))
            cached = cache.get(d)
            if cached is None:
                cached = engine.generate(d)
                cache[d] = cached
            sigs = _copy.deepcopy(cached)
            if sigs:
                signals[d] = sigs
        bt = PortfolioBacktester(cal_cfg, panel, scan_days, industry_map, benchmark)
        res = bt.run(signals, hold_days=hold)
        return signals, res

    def _v2_segment_summary(self, panel: dict[str, pd.DataFrame], industry_map: dict[str, str],
                            dates: list[str], benchmark: pd.DataFrame | None, hold: int,
                            scan_days: list[str], progress: Any = None, key: str = "E") -> dict[str, Any] | None:
        """滚动验证/留出集里的策略E：与主回测同一套校准配置与统一执行引擎，只取绩效指标与样本充足标注。"""
        try:
            cal_cfg = self._calibrated_v2_config()
            _, res = self._run_v2_segment(cal_cfg, panel, industry_map, dates, benchmark, hold, scan_days, progress, key)
            m = res["metrics"]
            return {"label": V2_LABEL, "metrics": m,
                    "sufficient": int(m.get("trades_closed") or 0) >= MIN_TRADES_PER_FOLD}
        except Exception as exc:  # noqa: BLE001
            if self.logger is not None:
                self.logger.warning("V2 aligned backtest failed on segment: %s", exc)
            else:
                print(f"[warn] 策略E 区间 {scan_days[0] if scan_days else '-'}~{scan_days[-1] if scan_days else '-'} 回测失败：{type(exc).__name__}: {exc}", flush=True)
            return None

    def _run_v2_aligned(self, panel: dict[str, pd.DataFrame], industry_map: dict[str, str], dates: list[str],
                        benchmark: pd.DataFrame | None, hold: int, progress: Any = None,
                        eval_dates: list[str] | None = None) -> dict[str, Any] | None:
        """Strategy E：主线龙头 v2 选股 → TradePlanner v2 交易计划 → 统一执行引擎（与实盘同规则）+ 六维因子 IC。"""
        try:
            cal_cfg = self._calibrated_v2_config()
            scan_days = eval_dates or dates
            signals, res = self._run_v2_segment(cal_cfg, panel, industry_map, dates, benchmark, hold, scan_days, progress, "E")
            # 前向收益：用带 factors 的原始信号，统计六维因子 Rank IC（相对沪深300 超额）
            records = self._forward_returns(signals, panel, dates)
            forward = forward_returns_stats(records)
            ic = factor_ic_analysis(records, horizons=(5, 10))
            actionable = sum(1 for sigs in signals.values() for s in sigs if (s.get("plan") or {}).get("actionable"))
            return {"label": V2_LABEL, "metrics": res["metrics"], "trades": res["trades"],
                    "equity_curve": res["equity_curve"], "forward": forward, "factor_ic": ic,
                    "score_buckets": score_bucket_stats(records) if records and any(r.get("score") is not None for r in records) else {},
                    "signal_count": len(records), "actionable_signals": actionable,
                    "signal_log": res.get("signal_log") or [],
                    "notes": ["回测样本校准：真实目标价（箱体前高/布林上轨）距现价通常只有 2%~6%，为使统一引擎产生足够样本，回测副本下调 min_real_rr→0.25、min_risk_reward→0.25、min_expected_value→-5.0、max_stop→15%、min_score→45；实盘 config.yaml 未改。涨跌停家数阈值按样本/5500 比例换算；大盘择时基准用上证指数（与实盘一致），相对强度基准用沪深300。",
                              "统一执行引擎只买入 plan.actionable=True 的候选；观察档仅进入前向收益/因子 IC 统计（Rank IC 为候选样本的单因子检验，不是成交收益）。"]}
        except Exception as exc:  # noqa: BLE001
            if self.logger is not None:
                self.logger.warning("V2 aligned backtest failed: %s", exc)
            return None

    def _forward_returns(self, signals: dict[str, list[dict[str, Any]]], panel: dict[str, pd.DataFrame], dates: list[str]) -> list[dict[str, Any]]:
        pos = {code: {str(d)[:10]: i for i, d in enumerate(df["date"].astype(str).str[:10])} for code, df in panel.items()}
        date_idx = {d: i for i, d in enumerate(dates)}
        # 基准（沪深300）按日期对齐的收盘价；取不到时超额字段为 None（不拿绝对收益冒充超额）
        bench_close: dict[str, float] = {}
        try:
            b = self.store.load_index("sh000300")
            if b is not None and not b.empty and "close" in b.columns:
                for d, c in zip(b["date"].astype(str).str[:10], pd.to_numeric(b["close"], errors="coerce")):
                    if pd.notna(c) and float(c) > 0:
                        bench_close[d] = float(c)
        except Exception:  # noqa: BLE001
            bench_close = {}
        bench_dates = sorted(bench_close)
        bench_pos = {d: i for i, d in enumerate(bench_dates)}

        def bench_fwd(sig_date: str, h: int) -> float | None:
            i = bench_pos.get(sig_date)
            if i is None or i + h >= len(bench_dates):
                return None
            return (bench_close[bench_dates[i + h]] / bench_close[bench_dates[i]] - 1.0) * 100.0

        records: list[dict[str, Any]] = []
        for sig_date, sigs in signals.items():
            di = date_idx.get(sig_date)
            if di is None:
                continue
            for sig in sigs:
                code = sig["code"]
                df = panel.get(code)
                if df is None or code not in pos:
                    continue
                i = pos[code].get(sig_date)
                if i is None:
                    continue
                closes = df["close"].astype(float).tolist()
                rec: dict[str, Any] = {"signal_date": sig_date, "code": code, "name": sig.get("name", ""), "score": sig.get("score"), "reason": sig.get("reason", ""), "stage": sig.get("stage", "")}
                if sig.get("factors") is not None:
                    rec["factors"] = sig["factors"]
                for h in (5, 10, 20):
                    if i + h < len(closes) and closes[i] > 0:
                        fwd = (closes[i + h] / closes[i] - 1.0) * 100.0
                        rec[f"fwd{h}"] = round(fwd, 3)
                        bf = bench_fwd(sig_date, h)
                        # 超额 = 个股区间收益 − 基准同区间收益（百分点差）；基准缺失时留空
                        rec[f"excess{h}"] = round(fwd - bf, 3) if bf is not None else None
                records.append(rec)
        return records

    def _notes(self, panel: dict[str, pd.DataFrame], dates: list[str], eval_dates: list[str] | None = None,
               warmup_dates: list[str] | None = None) -> list[str]:
        meta = getattr(self, "_meta", {}) or {}
        delisted = sum(1 for c in panel if meta.get(c, {}).get("delist_date"))
        eval_dates = eval_dates or dates
        warmup_dates = warmup_dates or []
        return [
            f"数据来源：本地历史库（腾讯前复权日K，含成交额），共 {len(panel)} 只股票（其中已退市 {delisted} 只，来自沪深交易所终止上市名单）。",
            f"样本区间：原始 {dates[0]} ~ {dates[-1]} 共 {len(dates)} 个交易日；前 {len(warmup_dates)} 个交易日为指标预热期（MA60 等尚不可用），"
            f"实际可评估区间 {eval_dates[0] if eval_dates else '-'} ~ {eval_dates[-1] if eval_dates else '-'} 共 {len(eval_dates)} 个交易日。",
            "样本外验证：以时间顺序滚动窗口进行（见 walk_forward），不做参数拟合；另附留出集（holdout）单次验证，禁止使用未来数据。",
            "已知偏差：免费接口无法还原历史时点的 ST/停牌状态与当时全市场成分股名单；股票池按当前流通市值排序选样，"
            "存在选样偏差；退市股已按交易所名单并入（缓解但不消除幸存者偏差）。结果仅用于策略研发对照，不构成实盘收益承诺。",
            "成交假设：T 日收盘出信号、T+1 开盘买入（涨停/高开超追高上限不买）；T+1 起可卖；止损/止盈按盘中触及价成交，跳空按开盘价；含佣金、印花税、过户费与滑点。",
        ]

    def walk_forward(self, *, folds: int = 3, progress: Any = None) -> dict[str, Any]:
        """时间顺序滚动验证：把“可评估交易日”按时间切成 folds 段，每段独立运行并汇总各策略指标。

        与旧实现的差别：
        - 预热期（前 70 根）不再参与切分，避免第 1 折只剩二十来天、0~6 笔交易却仍被当成“样本外结论”；
        - 每折记录样本是否充足（平仓笔数 < MIN_TRADES_PER_FOLD 时标记 insufficient），报告据此拒绝过度解读；
        - 不做任何参数拟合，因此这是“同一套规则在不同时段的稳定性检验”，不是训练/测试分离。
        """
        bt_cfg = self.config.get("backtest", {})
        panel, industry_map, dates, benchmark = self._load()
        eval_dates, warmup_dates = self._evaluable_dates(panel, dates)
        n = len(eval_dates)
        if n < folds * 25:
            raise ValueError(f"可评估交易日不足（{n} 天），无法切成 {folds} 折；请先扩充历史数据。")
        fold_size = n // folds
        want_v2 = bool(bt_cfg.get("include_v2_aligned", True))
        out: list[dict[str, Any]] = []
        for f in range(folds):
            s_idx = f * fold_size
            e_idx = n if f == folds - 1 else (f + 1) * fold_size
            seg = eval_dates[s_idx:e_idx]
            if len(seg) < 25:
                continue
            # 交易引擎需要连续日历（含预热期）才能算均线；信号只在本折日期上生成
            ctx = StrategyContext(panel, industry_map, seg, self.config, benchmark, frame_cache=self._frame_cache)
            bt = PortfolioBacktester(self.config, panel, seg, industry_map, benchmark)
            fold_res: dict[str, Any] = {"fold": f + 1, "start": seg[0], "end": seg[-1],
                                        "trading_days": len(seg), "strategies": {}}
            for key, cls in STRATEGIES.items():
                strat = cls(self.config)
                signals = {}
                for d in seg:
                    sigs = strat.generate(d, ctx)
                    if sigs:
                        signals[d] = sigs
                r = bt.run(signals, hold_days=int(bt_cfg.get("max_hold_days", 20)))
                metrics = r["metrics"]
                fold_res["strategies"][key] = {
                    "label": strat.label, "metrics": metrics,
                    "sufficient": int(metrics.get("trades_closed") or 0) >= MIN_TRADES_PER_FOLD,
                }
            if want_v2:
                # 策略E 与本折 A–D 用同一组可评估交易日（预热期不参与切分），指标口径与主回测一致
                # 注意：walk 的 progress 回调签名是 (fold, n)，与 _v2_segment 的 (key, i, n) 不同，这里不传回调
                ev = self._v2_segment_summary(panel, industry_map, dates, benchmark,
                                              int(bt_cfg.get("max_hold_days", 20)), seg, None, "E")
                if ev is not None:
                    fold_res["strategies"]["E"] = ev
            out.append(fold_res)
            if progress:
                progress(f + 1, folds)
        return {"folds": out, "warmup_days": len(warmup_dates), "evaluable_days": n,
                "min_trades_per_fold": MIN_TRADES_PER_FOLD}

    def holdout(self, *, split: float = 0.75, strategies: list[str] | None = None, progress: Any = None) -> dict[str, Any]:
        """留出集单次验证：前 split 为开发集（可反复调参），后 (1-split) 只跑一次。

        这是唯一能回答“策略在未参与调参的数据上是否仍有效”的检验；同一份 holdout
        被反复查看后就会失效，因此报告会记录它的起止日期与本次结论。
        """
        bt_cfg = self.config.get("backtest", {})
        panel, industry_map, dates, benchmark = self._load()
        eval_dates, warmup_dates = self._evaluable_dates(panel, dates)
        n = len(eval_dates)
        if n < 120:
            raise ValueError(f"可评估交易日不足（{n} 天），无法划分开发集/留出集（至少 120 天）。")
        cut = int(n * max(0.1, min(0.95, float(split))))
        dev, hold = eval_dates[:cut], eval_dates[cut:]
        chosen = [k for k in (strategies or list(STRATEGIES.keys())) if k in STRATEGIES]
        want_v2 = "E" in (strategies or []) or bool(bt_cfg.get("include_v2_aligned", True))
        out: dict[str, Any] = {
            "split": round(float(split), 3),
            "dev": {"start": dev[0], "end": dev[-1], "days": len(dev)},
            "holdout": {"start": hold[0], "end": hold[-1], "days": len(hold)},
            "warmup_days": len(warmup_dates),
            "strategies": {},
        }
        for key in chosen:
            strat = STRATEGIES[key](self.config)
            ctx = StrategyContext(panel, industry_map, hold, self.config, benchmark, frame_cache=self._frame_cache)
            bt = PortfolioBacktester(self.config, panel, hold, industry_map, benchmark)
            signals = {}
            for di, d in enumerate(hold):
                if progress and di % 20 == 0:
                    progress(key, di, len(hold))
                sigs = strat.generate(d, ctx)
                if sigs:
                    signals[d] = sigs
            r = bt.run(signals, hold_days=int(bt_cfg.get("max_hold_days", 20)))
            m = r["metrics"]
            out["strategies"][key] = {"label": strat.label, "metrics": m,
                                      "sufficient": int(m.get("trades_closed") or 0) >= MIN_TRADES_PER_FOLD}
        if want_v2:
            # 策略E 只在留出集（后段）上运行一次；交集使用与主回测一致的完整日历（预热在留出段之前已满足）
            ev = self._v2_segment_summary(panel, industry_map, dates, benchmark,
                                          int(bt_cfg.get("max_hold_days", 20)), hold, progress, "E")
            if ev is not None:
                out["strategies"]["E"] = ev
        return out

    def render_markdown(self, report: dict[str, Any], walk: dict[str, Any] | None = None,
                        holdout: dict[str, Any] | None = None) -> str:
        has_v2 = "E" in report.get("strategies", {})
        uni = report.get("universe") or {}
        lines = ["# 历史回测报告（" + ("五策略对照：A/B/C/D + 策略E 统一执行引擎" if has_v2 else "四策略对照") + "）", "",
                 f"- 生成时间：{report['created_at']}",
                 f"- 样本：{uni.get('stocks', '-')} 只股票（已退市 {uni.get('delisted_stocks', 0)} 只）",
                 f"- 可评估区间：{uni.get('start')} ~ {uni.get('end')}，共 {uni.get('evaluable_days', '-')} 个交易日"
                 f"（另有前 {uni.get('warmup_days', 0)} 个交易日为指标预热期，不计入评估）",
                 f"- 最长持有：{report['max_hold_days']} 个交易日", ""]
        lines.append("## 一、策略绩效对照")
        lines.append("")
        lines.append("| 策略 | 平仓笔数 | 胜率 | 平均盈利 | 平均亏损 | 盈亏比 | 盈利因子 | 总收益 | 年化 | 最大回撤 | 手续费 | 换手天数 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        thin: list[str] = []
        for key, r in report["strategies"].items():
            m = r["metrics"]
            closed = int(m.get("trades_closed") or 0)
            flag = "" if closed >= MIN_TRADES_PER_FOLD else " ⚠️"
            if closed < MIN_TRADES_PER_FOLD:
                thin.append(f"{r['label']}（{closed} 笔）")
            lines.append(f"| {r['label']}{flag} | {m['trades_closed']} | {m['win_rate_pct'] if m['win_rate_pct'] is not None else '-'}% | {m['avg_win'] if m['avg_win'] is not None else '-'} | {m['avg_loss'] if m['avg_loss'] is not None else '-'} | {m['payoff_ratio'] if m['payoff_ratio'] is not None else '-'} | {m['profit_factor']} | {m['total_return_pct']}% | {m['annualized_return_pct']}% | {m['max_drawdown_pct']}% | {m['total_fees']} | {m['turnover_days']} |")
        lines.append("")
        if thin:
            lines.append(f"> ⚠️ 平仓笔数不足 {MIN_TRADES_PER_FOLD} 笔的策略：{'、'.join(thin)}。"
                         "这个样本量下胜率的标准误约 ±9 个百分点（95% 置信区间宽约 ±18pp），"
                         "盈亏比与年化同样不可解读；这些行的数字只能当作“有没有产生交易”的检查，不能作为策略优劣的证据。")
            lines.append("")
        ev = report["strategies"].get("E")
        if ev:
            lines.append("")
            lines.append(f"> 策略E（主线龙头 v2 · 统一执行引擎）：候选信号 {ev.get('signal_count', 0)} 条，其中可执行计划 {ev.get('actionable_signals', '-')} 个。")
            for n in ev.get("notes") or []:
                lines.append(f"> - {n}")
        lines.append("")
        lines.append("## 二、信号前向收益（5/10/20 日）与评分分组")
        lines.append("")
        for key, r in report["strategies"].items():
            if "forward" not in r:
                continue
            lines.append(f"### {r['label']}（信号 {r.get('signal_count', 0)} 条）")
            lines.append("")
            lines.append("| 周期 | 样本数 | 平均收益% | 中位数% | 胜率% | t值 |")
            lines.append("|---|---:|---:|---:|---:|---:|")
            for h, v in r["forward"].items():
                lines.append(f"| {h} | {v.get('n', 0)} | {v.get('mean_pct', '-')} | {v.get('median_pct', '-')} | {v.get('win_rate_pct', '-')} | {v.get('t_stat', '-')} |")
            lines.append("")
            buckets = r.get("score_buckets") or {}
            if buckets:
                lines.append("评分分组收益：")
                lines.append("")
                lines.append("| 评分档 | 样本数 | 5日均值% | 10日均值% | 20日均值% | 20日胜率% |")
                lines.append("|---|---:|---:|---:|---:|---:|")
                for label, b in buckets.items():
                    f5 = (b.get("5d") or {}); f10 = (b.get("10d") or {}); f20 = (b.get("20d") or {})
                    lines.append(f"| {label} | {b.get('n', 0)} | {f5.get('mean_pct', '-')} | {f10.get('mean_pct', '-')} | {f20.get('mean_pct', '-')} | {f20.get('win_rate_pct', '-')} |")
                lines.append("")
            ic = r.get("factor_ic") or {}
            if ic.get("factors"):
                lines.append("#### 六维子因子单因子检验（Rank IC / 高分组−低分组超额收益）")
                lines.append("")
                lines.append("| 维度 | 5日 Rank IC | 5日 高−低(%) | 10日 Rank IC | 10日 高−低(%) |")
                lines.append("|---|---:|---:|---:|---:|")
                for label, d in ic["factors"].items():
                    a = d.get("5d") or {}; b = d.get("10d") or {}
                    lines.append(f"| {label} | {a.get('rank_ic', '-')} | {a.get('high_minus_low_pct', '-')} | {b.get('rank_ic', '-')} | {b.get('high_minus_low_pct', '-')} |")
                lines.append("")
        if walk and walk.get("folds"):
            lines.append("## 三、时间顺序滚动验证（各折独立样本外表现）")
            lines.append("")
            lines.append(f"每折样本充足门槛：平仓 ≥ {walk.get('min_trades_per_fold', MIN_TRADES_PER_FOLD)} 笔；"
                         f"滚动区间只包含可评估交易日（已剔除前 {walk.get('warmup_days', 0)} 个预热日，共 {walk.get('evaluable_days', '-')} 天）。")
            lines.append("")
            lines.append("| 折 | 区间 | 交易日 | 策略 | 平仓笔数 | 胜率% | 总收益% | 最大回撤% | 样本 |")
            lines.append("|---:|---|---:|---|---:|---:|---:|---:|---|")
            thin_folds = 0
            total_rows = 0
            for f in walk["folds"]:
                for key, r in f["strategies"].items():
                    m = r["metrics"]
                    total_rows += 1
                    ok = bool(r.get("sufficient"))
                    if not ok:
                        thin_folds += 1
                    lines.append(f"| {f['fold']} | {f['start']} ~ {f['end']} | {f.get('trading_days', '-')} | "
                                 f"{r.get('label') or (STRATEGIES[key](self.config).label if key in STRATEGIES else key)} | {m['trades_closed']} | "
                                 f"{m['win_rate_pct'] if m['win_rate_pct'] is not None else '-'} | {m['total_return_pct']} | "
                                 f"{m['max_drawdown_pct']} | {'充足' if ok else '不足'} |")
            lines.append("")
            if thin_folds:
                lines.append(f"> ⚠️ {total_rows} 个“折 × 策略”格子中有 {thin_folds} 个平仓笔数不足 "
                             f"{walk.get('min_trades_per_fold', MIN_TRADES_PER_FOLD)} 笔。折间差异在这个样本量下主要来自随机波动"
                             "（个别信号的盈亏、某天是否能成交），不足以支撑“策略在该时段失效/有效”的结论。")
                lines.append("")
        if holdout and holdout.get("strategies"):
            lines.append("## 四、留出集单次验证（未参与调参的数据）")
            lines.append("")
            h = holdout
            lines.append(f"- 划分：前 {int(round(float(h.get('split', 0.75)) * 100))}% 为开发集 {h['dev']['start']} ~ {h['dev']['end']}"
                         f"（{h['dev']['days']} 天），后段为留出集 {h['holdout']['start']} ~ {h['holdout']['end']}（{h['holdout']['days']} 天）。")
            lines.append(f"- 预热期 {h.get('warmup_days', 0)} 天不计入任何一侧；留出集只跑一次，反复查看即失效。")
            lines.append("")
            lines.append("| 策略 | 平仓笔数 | 胜率% | 平均盈利 | 平均亏损 | 盈亏比 | 盈利因子 | 总收益% | 年化% | 最大回撤% | 样本 |")
            lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
            thin_h: list[str] = []
            for key, r in h["strategies"].items():
                m = r["metrics"]
                closed = int(m.get("trades_closed") or 0)
                ok = bool(r.get("sufficient"))
                if not ok:
                    thin_h.append(f"{r.get('label') or key}（{closed} 笔）")
                lines.append(f"| {r.get('label') or key} | {closed} | "
                             f"{m['win_rate_pct'] if m['win_rate_pct'] is not None else '-'} | "
                             f"{m['avg_win'] if m['avg_win'] is not None else '-'} | "
                             f"{m['avg_loss'] if m['avg_loss'] is not None else '-'} | "
                             f"{m['payoff_ratio'] if m['payoff_ratio'] is not None else '-'} | {m['profit_factor']} | "
                             f"{m['total_return_pct']} | {m['annualized_return_pct']} | {m['max_drawdown_pct']} | "
                             f"{'充足' if ok else '不足'} |")
            lines.append("")
            if thin_h:
                lines.append(f"> ⚠️ 留出集样本不足 {MIN_TRADES_PER_FOLD} 笔：{'、'.join(thin_h)}。"
                             "留出集的作用是给“策略是否还有效”一个不含调参污染的判据；样本不足时它只能证伪“收益来源稳定”，"
                             "不能证明策略有效。")
            else:
                lines.append("> 留出集各策略样本均达标；这是本次报告中唯一不带调参污染的绩效数字，应优先于第一节的全区间结果。")
            lines.append("")
        lines.append("## 五、方法说明与局限")
        lines.append("")
        for n in report.get("notes", []):
            lines.append(f"- {n}")
        lines.append("")
        return "\n".join(lines)
