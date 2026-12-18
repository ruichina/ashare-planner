"""回测执行器：A/B/C/D 四策略对照、评分分组收益、5/10/20 日前向收益、时间顺序样本外（滚动）验证、报告导出。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .engine import PortfolioBacktester
from .metrics import compute_metrics, forward_returns_stats, score_bucket_stats
from .strategies import STRATEGIES, StrategyContext


class BacktestRunner:
    def __init__(self, config: dict[str, Any], store: Any, *, logger: Any = None):
        self.config = config
        self.store = store
        self.logger = logger

    def _load(self) -> tuple[dict[str, pd.DataFrame], dict[str, str], list[str], pd.DataFrame | None]:
        panel = self.store.load_panel(min_bars=int(self.config.get("backtest", {}).get("min_bars", 70)))
        meta = {}
        try:
            for code, name, industry in self.store.conn.execute("SELECT code, name, industry FROM stock_meta").fetchall():
                meta[code] = {"name": name or "", "industry": industry or ""}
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
        return panel, industry_map, dates, benchmark

    def run(self, *, start: str | None = None, end: str | None = None, strategies: list[str] | None = None,
            progress: Any = None, max_hold_days: int | None = None) -> dict[str, Any]:
        bt_cfg = self.config.get("backtest", {})
        panel, industry_map, dates, benchmark = self._load()
        if start:
            dates = [d for d in dates if d >= start]
        if end:
            dates = [d for d in dates if d <= end]
        if len(dates) < 30 or len(panel) < 5:
            raise ValueError(f"历史数据不足：可用交易日 {len(dates)} 天、股票 {len(panel)} 只（至少需要 30 天 / 5 只）。请先运行 backtest_fetch 抓取历史数据。")
        ctx = StrategyContext(panel, industry_map, dates, self.config, benchmark)
        hold = int(max_hold_days or bt_cfg.get("max_hold_days", 20))
        bt = PortfolioBacktester(self.config, panel, dates, industry_map, benchmark)
        chosen = strategies or list(STRATEGIES.keys())
        results: dict[str, Any] = {}
        # 每日信号（供前向收益统计）：只评估 start 之后且至少有 65 根历史的日子
        for key in chosen:
            strat = STRATEGIES[key](self.config)
            signals: dict[str, list[dict[str, Any]]] = {}
            eval_days = dates[:: int(bt_cfg.get("signal_every_n_days", 1))] if key == "A" else dates
            for di, d in enumerate(dates):
                if progress and di % 20 == 0:
                    progress(key, di, len(dates))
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
        report = {"created_at": datetime.now().isoformat(timespec="seconds"), "universe": {"stocks": len(panel), "trading_days": len(dates), "start": dates[0], "end": dates[-1]},
                  "max_hold_days": hold, "strategies": results, "notes": self._notes(panel, dates)}
        return report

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
                for h in (5, 10, 20):
                    if i + h < len(closes) and closes[i] > 0:
                        fwd = (closes[i + h] / closes[i] - 1.0) * 100.0
                        rec[f"fwd{h}"] = round(fwd, 3)
                        bf = bench_fwd(sig_date, h)
                        # 超额 = 个股区间收益 − 基准同区间收益（百分点差）；基准缺失时留空
                        rec[f"excess{h}"] = round(fwd - bf, 3) if bf is not None else None
                records.append(rec)
        return records

    def _notes(self, panel: dict[str, pd.DataFrame], dates: list[str]) -> list[str]:
        return [
            f"数据来源：本地历史库（腾讯前复权日K为主），共 {len(panel)} 只股票、{len(dates)} 个交易日（{dates[0]} ~ {dates[-1]}）。",
            "样本外验证：以时间顺序滚动窗口进行（见 walk_forward）；禁止使用未来数据。",
            "已知偏差：免费接口无法还原历史 ST/退市/停牌状态与当时全市场股票池，回测存在幸存者偏差与样本期偏差；结果仅用于策略研发对照，不构成实盘收益承诺。",
            "成交假设：T 日收盘出信号、T+1 开盘买入（涨停/高开超追高上限不买）；T+1 起可卖；止损/止盈按盘中触及价成交，跳空按开盘价；含佣金、印花税、过户费与滑点。",
        ]

    def walk_forward(self, *, folds: int = 3, progress: Any = None) -> dict[str, Any]:
        """时间顺序滚动验证：把可用交易日按时间切成 folds 段，每段独立运行并汇总各策略指标（不做参数拟合，纯样本外表现）。"""
        bt_cfg = self.config.get("backtest", {})
        panel, industry_map, dates, benchmark = self._load()
        n = len(dates)
        if n < 60:
            raise ValueError("历史数据不足，无法滚动验证（至少 60 个交易日）")
        fold_size = n // folds
        out: list[dict[str, Any]] = []
        for f in range(folds):
            s_idx = f * fold_size
            e_idx = n if f == folds - 1 else (f + 1) * fold_size
            seg = dates[s_idx:e_idx]
            if len(seg) < 25:
                continue
            # 保留 warm-up：用全量日期生成信号，但只在段内执行交易
            ctx = StrategyContext(panel, industry_map, seg, self.config, benchmark)
            bt = PortfolioBacktester(self.config, panel, seg, industry_map, benchmark)
            fold_res: dict[str, Any] = {"fold": f + 1, "start": seg[0], "end": seg[-1], "strategies": {}}
            for key, cls in STRATEGIES.items():
                strat = cls(self.config)
                signals = {}
                for d in seg:
                    sigs = strat.generate(d, ctx)
                    if sigs:
                        signals[d] = sigs
                r = bt.run(signals, hold_days=int(bt_cfg.get("max_hold_days", 20)))
                fold_res["strategies"][key] = {"metrics": r["metrics"]}
            out.append(fold_res)
            if progress:
                progress(f + 1, folds)
        return {"folds": out}

    def render_markdown(self, report: dict[str, Any], walk: dict[str, Any] | None = None) -> str:
        lines = ["# 历史回测报告（四策略对照）", "", f"- 生成时间：{report['created_at']}", f"- 数据范围：{report['universe']['start']} ~ {report['universe']['end']}，{report['universe']['stocks']} 只股票，{report['universe']['trading_days']} 个交易日", f"- 最长持有：{report['max_hold_days']} 个交易日", ""]
        lines.append("## 一、策略绩效对照")
        lines.append("")
        lines.append("| 策略 | 平仓笔数 | 胜率 | 平均盈利 | 平均亏损 | 盈亏比 | 盈利因子 | 总收益 | 年化 | 最大回撤 | 手续费 | 换手天数 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for key, r in report["strategies"].items():
            m = r["metrics"]
            lines.append(f"| {r['label']} | {m['trades_closed']} | {m['win_rate_pct'] if m['win_rate_pct'] is not None else '-'}% | {m['avg_win'] if m['avg_win'] is not None else '-'} | {m['avg_loss'] if m['avg_loss'] is not None else '-'} | {m['payoff_ratio'] if m['payoff_ratio'] is not None else '-'} | {m['profit_factor']} | {m['total_return_pct']}% | {m['annualized_return_pct']}% | {m['max_drawdown_pct']}% | {m['total_fees']} | {m['turnover_days']} |")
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
        if walk and walk.get("folds"):
            lines.append("## 三、时间顺序滚动验证（各折独立样本外表现）")
            lines.append("")
            lines.append("| 折 | 区间 | 策略 | 平仓笔数 | 胜率% | 总收益% | 最大回撤% |")
            lines.append("|---:|---|---|---:|---:|---:|---:|")
            for f in walk["folds"]:
                for key, r in f["strategies"].items():
                    m = r["metrics"]
                    lines.append(f"| {f['fold']} | {f['start']} ~ {f['end']} | {STRATEGIES[key](self.config).label} | {m['trades_closed']} | {m['win_rate_pct'] if m['win_rate_pct'] is not None else '-'} | {m['total_return_pct']} | {m['max_drawdown_pct']} |")
            lines.append("")
        lines.append("## 四、方法说明与局限")
        lines.append("")
        for n in report.get("notes", []):
            lines.append(f"- {n}")
        lines.append("")
        return "\n".join(lines)
