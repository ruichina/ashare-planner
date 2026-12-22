#!/usr/bin/env python
"""历史回测命令行入口（策略 A/B/C/D 对照）。

用法：
    python backtest.py fetch --limit 1800 --count 1500 --workers 3  # 抓取前 1800 只（含退市股）约 6 年前复权日K
    python backtest.py sync-live --limit 800                      # 将历史库近期日K同步到实盘缓存（解决量比冷启动）
    python backtest.py status                                     # 查看本地历史库覆盖情况
    python backtest.py run --hold 20 --folds 3                    # 运行四策略对照 + 评分分组 + 滚动验证，输出到 data/exports/backtest/
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
# Windows 控制台默认 GBK：报告含“−”等 Unicode 符号，统一按 UTF-8 输出，避免 print 崩溃
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

import pandas as pd  # noqa: E402

from ashare_planner.backtest.data import HistoryStore, fetch_history_to_store  # noqa: E402
from ashare_planner.backtest.live_sync import DEFAULT_WINDOWS, LIVE_MAIN_COUNT, sync_history_to_live_cache  # noqa: E402
from ashare_planner.backtest.runner import BacktestRunner  # noqa: E402
from ashare_planner.config import load_config  # noqa: E402
from ashare_planner.data_fetcher import MarketDataFetcher  # noqa: E402
from ashare_planner.screener.market_context import map_sina_sector_to_sw  # noqa: E402

DEFAULT_LIMIT = 1800
DEFAULT_COUNT = 1500
DEFAULT_WORKERS = 3


def _store(cfg: dict) -> HistoryStore:
    path = cfg.get("backtest", {}).get("history_db") or "data/backtest/history.sqlite3"
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    return HistoryStore(p)


def _make_fetcher(cfg: dict) -> MarketDataFetcher:
    return MarketDataFetcher(cfg, cache_dir=str(ROOT / "data/cache"))


def _pick_industry_diversified(main: pd.DataFrame, limit: int) -> pd.DataFrame:
    """成交额降序 + 申万行业轮转：每轮每个行业取该行业下一只成交额最大的股票，保证行业分散覆盖。"""
    if main.empty:
        return main
    groups: dict[str, list[dict]] = {}
    for ind, g in main.groupby("sw", sort=False):
        groups[str(ind)] = g.to_dict("records")  # 组内已按成交额降序
    order = sorted(groups, key=lambda k: -float(groups[k][0].get("amount") or 0))
    pos = {k: 0 for k in order}
    picked: list[dict] = []
    while len(picked) < int(limit):
        progressed = False
        for ind in order:
            if len(picked) >= int(limit):
                break
            j = pos[ind]
            if j < len(groups[ind]):
                picked.append(groups[ind][j])
                pos[ind] = j + 1
                progressed = True
        if not progressed:
            break
    return pd.DataFrame(picked)


def _select_pool(snapshot: pd.DataFrame, args: argparse.Namespace, fetcher: MarketDataFetcher) -> pd.DataFrame:
    """非 ST 主板（剔除创业/科创/北交所）股票池，按成交额降序并做申万行业轮转分散。"""
    snap = snapshot.copy()
    snap["code"] = snap["code"].astype(str).str.zfill(6)
    main = snap[~snap["code"].str.startswith(("4", "8", "92", "688", "689", "300", "301"))].copy()
    main["name"] = main["name"].astype(str)
    main = main[~main["name"].str.upper().str.contains("ST") & ~main["name"].str.contains("退")]
    members = fetcher._sector_membership(use_cache=True)
    main["sw"] = main["code"].map(lambda c: map_sina_sector_to_sw((members.get(c) or {}).get("sector_name", "")))
    main["amount"] = pd.to_numeric(main["amount"], errors="coerce")
    main = main[main["sw"].notna() & (main["amount"] > 0)].copy()
    main = main.sort_values("amount", ascending=False)
    if args.codes:
        codes = [c.strip().zfill(6) for c in args.codes.split(",") if c.strip()]
        return main[main["code"].isin(codes)]
    if args.all:
        return main
    return _pick_industry_diversified(main, args.limit)


def cmd_fetch(args: argparse.Namespace) -> int:
    cfg = load_config(ROOT / "config.yaml")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    store = _store(cfg)
    fetcher = _make_fetcher(cfg)
    from ashare_planner.backtest import universe as U

    t0 = time.time()
    delisted_note = ""
    delist_dates: dict[str, str] = {}
    if args.codes:
        # 手工清单：不联网取全市场名单，也不并入退市股（用户明确指定了要抓哪些）
        codes = [c.strip().zfill(6) for c in args.codes.split(",") if c.strip()]
        picked = pd.DataFrame({"code": codes, "name": codes, "industry": [""] * len(codes), "list_date": "",
                               "float_market_cap": 0.0, "delisted": False, "delist_date": ""})
        source_note = "手工 --codes"
        # 沿用库里已有的退市日期：退市股的新鲜度基准是退市日，否则每次都会被当成“数据过期”重抓
        known = store.load_meta()
        delist_dates = {c: known[c]["delist_date"] for c in codes
                        if known.get(c, {}).get("delist_date")}
    else:
        # 全市场清单（东财，含申万二级行业/上市日/流通市值）；不可用时降级为本地快照
        em_rows = U.fetch_eastmoney_universe()
        sina_members = fetcher._sector_membership(use_cache=True)
        if not em_rows.empty:
            picked = U.build_pool(em_rows, sina_members, limit=args.limit, include_chinext=not args.no_chinext,
                                  include_star=args.include_star, exclude_st=not args.include_st, today=time.strftime("%Y-%m-%d"))
            source_note = f"东财全市场清单 {len(em_rows)} 只 → 申万一级 {picked['industry'].nunique()} 个行业"
        else:
            snapshot = fetcher.fetch_market_snapshot(use_cache=True)
            if snapshot is None or snapshot.empty:
                print("[fetch] 全市场清单与快照均不可用，无法构建股票池", flush=True)
                store.close()
                return 1
            picked = _select_pool(snapshot, args, fetcher)
            # 兜底池的行业列名是 sw，统一为 industry，避免下游 KeyError
            if "sw" in picked.columns and "industry" not in picked.columns:
                picked = picked.rename(columns={"sw": "industry"})
            picked["delisted"] = False
            picked["delist_date"] = ""
            source_note = "本地快照兜底（东财清单不可用）"
        # 并入已退市股票（消除幸存者偏差）；退市日期用于断点续传与“上市到退市”的完整生命周期
        if args.include_delisted:
            sse = U.fetch_sse_delisted()
            szse = U.fetch_szse_delisted()
            delisted = pd.concat([d for d in (sse, szse) if d is not None and not d.empty], ignore_index=True)
            if not delisted.empty:
                delisted = delisted[delisted["delist_date"].astype(str) >= "2020-01-01"]  # 只纳入近年退市（六年前仍在交易）
                delisted["industry"] = "未知"
                core = picked[~picked.get("delisted", pd.Series(False, index=picked.index)).fillna(False)].copy()
                picked = pd.concat([core, delisted[["code", "name", "industry", "delist_date"]].assign(
                    list_date="", float_market_cap=0.0, delisted=True)], ignore_index=True)
                picked = picked.drop_duplicates(subset=["code"], keep="first")
                delist_dates = {str(c): str(d or "") for c, d in zip(picked["code"], picked["delist_date"].fillna(""))
                                if str(d or "")}
                delisted_note = f"，其中退市股 {len(delist_dates)} 只（沪深交易所名单）"
    if picked.empty:
        print("[fetch] 过滤后股票池为空，请检查筛选条件或 --codes", flush=True)
        store.close()
        return 1
    names = dict(zip(picked["code"], picked["name"]))
    industry = dict(zip(picked["code"], picked.get("industry", pd.Series([""] * len(picked))).fillna("")))
    codes = picked["code"].tolist()
    workers = max(1, min(int(args.workers), 8))
    dense = len(codes) - sum(1 for c in codes if c in delist_dates)
    print(f"[fetch] 目标 {len(codes)} 只（{source_note}{delisted_note}），"
          f"每只 {args.count} 根 {args.adjust} 日K（腾讯分页，随机抖动 0.2~0.5s + 指数退避重试），workers={workers}，写入 {store.path}", flush=True)

    def on_progress(i: int, n: int) -> None:
        now = time.time()
        if i >= n or i % 20 == 0 or (now - on_progress.last) >= 3.0:  # type: ignore[attr-defined]
            on_progress.last = now  # type: ignore[attr-defined]
            print(f"  进度 {i}/{n}  已用时 {now - t0:.0f}s", flush=True)

    on_progress.last = 0.0  # type: ignore[attr-defined]
    res = fetch_history_to_store(store, fetcher, codes, names=names, industry_map=industry, count=args.count,
                                 progress=on_progress, workers=workers, force=args.force,
                                 fetcher_factory=lambda: _make_fetcher(cfg), delist_dates=delist_dates,
                                 adjust=args.adjust)
    cov = store.coverage()
    print(f"[fetch] 完成：成功 {res['ok']} 只，失败 {res['fail']} 只，跳过(已有足够历史) {res['skipped']} 只，"
          f"最新交易日 {res.get('latest_date')}，用时 {time.time()-t0:.0f}s", flush=True)
    print(f"[fetch] 库覆盖：{cov['stocks']} 只股票（退市 {cov['delisted']} 只），连续覆盖 {cov['dense_dates']} 个交易日"
          f"（{cov['dense_start']} ~ {cov['dense_end']}），峰值单日 {cov['peak_daily_stocks']} 只", flush=True)
    store.close()
    return 0


def cmd_sync_live(args: argparse.Namespace) -> int:
    """将 history.sqlite3 的近期前复权日K同步到实盘日K缓存（冷启动量比修复）。"""
    cfg = load_config(ROOT / "config.yaml")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    store = _store(cfg)
    fetcher = _make_fetcher(cfg)
    codes = [c.strip().zfill(6) for c in args.codes.split(",") if c.strip()] if args.codes else None
    windows: tuple[int, ...] = tuple(sorted(set(DEFAULT_WINDOWS) | ({int(args.count)} if args.count else set())))
    t0 = time.time()
    res = sync_history_to_live_cache(store, fetcher, codes=codes, limit=args.limit or None, days=args.days,
                                     windows=windows)
    print(f"[sync-live] 完成：同步股票 {res['stocks']} 只（跳过不足 {res['skipped']} 只），写入实盘缓存条目 {res['entries']} 条，"
          f"窗口 {res['windows']} 根（至少近 {args.days} 个交易日），最新日期 {res['latest_date']}，用时 {time.time()-t0:.1f}s", flush=True)
    if res.get("sample_codes"):
        code = res["sample_codes"][0]
        bars = fetcher.fetch_daily_bars(code, count=LIVE_MAIN_COUNT, use_cache=True)
        if bars is not None and not bars.empty:
            from ashare_planner.screener.v2_analysis import compute_v2_frame
            v2 = compute_v2_frame(bars)
            vr = float(v2["volume_ratio_20"].iloc[-1]) if pd.notna(v2["volume_ratio_20"].iloc[-1]) else None
            print(f"[sync-live] 抽样 {code}: 实盘缓存命中 {len(bars)} 根，最新 {str(bars['date'].iloc[-1])[:10]}，"
                  f"MA20={bars['ma20'].iloc[-1]:.2f}，20日均量比 volume_ratio_20={vr:.3f}" if vr is not None else
                  f"[sync-live] 抽样 {code}: 实盘缓存命中 {len(bars)} 根，量比暂不可算", flush=True)
    store.close()
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config(ROOT / "config.yaml")
    store = _store(cfg)
    print("[status] 历史库：", store.path)
    print("  ", json.dumps(store.stats(), ensure_ascii=False))
    df = pd.read_sql_query("SELECT COUNT(DISTINCT date) AS days, MIN(date) AS start, MAX(date) AS end FROM daily_bars", store.conn)
    print("  交易日历：", df.to_dict("records"))
    idx = pd.read_sql_query("SELECT symbol, COUNT(*) AS n, MIN(date) AS start, MAX(date) AS end FROM index_bars GROUP BY symbol", store.conn)
    print("  指数：", idx.to_dict("records"))
    store.close()
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config(ROOT / "config.yaml")
    cfg.setdefault("backtest", {})
    if args.hold:
        cfg["backtest"]["max_hold_days"] = args.hold
    store = _store(cfg)
    runner = BacktestRunner(cfg, store)
    t0 = time.time()
    print(f"[run] 开始回测：hold={cfg['backtest'].get('max_hold_days', 20)} 天，folds={args.folds}，start={args.start} end={args.end}")
    report = runner.run(start=args.start, end=args.end, progress=lambda key, i, n: print(f"  [{key}] 生成信号 {i}/{n}", flush=True) if i % 100 == 0 else None)
    walk = None
    if args.folds and args.folds > 1:
        walk = runner.walk_forward(folds=args.folds, progress=lambda f, n: print(f"  滚动验证 fold {f}/{n}", flush=True))
    # 留出集：最后一段数据只评估一次，用来回答“去掉调参污染后是否仍有效”
    hold = None
    if not args.no_holdout:
        try:
            hold = runner.holdout(split=args.holdout_split,
                                  progress=lambda key, i, n: print(f"  [holdout {key}] {i}/{n}", flush=True) if i % 100 == 0 else None)
            hv = hold["holdout"]
            print(f"  留出集 {hv['start']} ~ {hv['end']}（{hv['days']} 天，不参与调参）", flush=True)
        except ValueError as exc:
            print(f"  留出集跳过：{exc}", flush=True)
    out_dir = ROOT / "data/exports/backtest"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    md = runner.render_markdown(report, walk, hold)
    (out_dir / f"backtest_{stamp}.md").write_text(md, encoding="utf-8")
    (out_dir / "backtest_latest.md").write_text(md, encoding="utf-8")
    payload = {"report": report, "walk_forward": walk, "holdout": hold}
    (out_dir / "backtest_latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(md[:4000])
    print(f"\n[run] 完成，用时 {time.time()-t0:.0f}s；报告：{out_dir / 'backtest_latest.md'}")
    store.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="历史回测：四策略对照 + 历史抓取/实盘缓存同步")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_fetch = sub.add_parser("fetch", help="抓取/续传历史日K到 data/backtest/history.sqlite3")
    p_fetch.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help=f"股票池上限（默认 {DEFAULT_LIMIT}，按流通市值降序）")
    p_fetch.add_argument("--count", type=int, default=DEFAULT_COUNT, help=f"每只股票抓取根数（默认 {DEFAULT_COUNT}，约 6 年前复权日K）")
    p_fetch.add_argument("--codes", default="", help="指定代码列表（逗号分隔），优先于 --limit/--all")
    p_fetch.add_argument("--all", action="store_true", help="抓取全部符合条件的股票（忽略 --limit）")
    p_fetch.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help=f"并发线程数（默认 {DEFAULT_WORKERS}，上限 8）")
    p_fetch.add_argument("--force", action="store_true", help="忽略断点续传跳过，强制重抓全部目标股票")
    p_fetch.add_argument("--include-delisted", action="store_true", default=True, help="并入沪深交易所已退市股票（消除幸存者偏差，默认开启）")
    p_fetch.add_argument("--no-delisted", dest="include_delisted", action="store_false", help="不并入退市股（仅存活股票池）")
    p_fetch.add_argument("--no-chinext", action="store_true", help="剔除创业板（300/301）")
    p_fetch.add_argument("--include-star", action="store_true", help="纳入科创板（688/689）")
    p_fetch.add_argument("--include-st", action="store_true", help="保留 ST/退市整理期股票")
    p_fetch.add_argument("--adjust", choices=["hfq", "qfq"], default="hfq",
                         help="复权口径：hfq 后复权（默认，回测用，保留真实收益率且不产生负价）/ qfq 前复权（仅对齐实盘）")
    p_fetch.set_defaults(func=cmd_fetch)
    p_sync = sub.add_parser("sync-live", help="将历史库近期日K同步到实盘日K缓存（解决量比冷启动）")
    p_sync.add_argument("--limit", type=int, default=0, help="只同步最近更新的前 N 只（默认 0=全部）")
    p_sync.add_argument("--codes", default="", help="指定代码列表（逗号分隔）")
    p_sync.add_argument("--days", type=int, default=30, help="至少同步最近多少个交易日的日K（默认 30）")
    p_sync.add_argument("--count", type=int, default=None, help="可选：额外写入 count 根窗口（默认写入 30/40/80/120 根窗口）")
    p_sync.set_defaults(func=cmd_sync_live)
    p_status = sub.add_parser("status")
    p_status.set_defaults(func=cmd_status)
    p_run = sub.add_parser("run")
    p_run.add_argument("--hold", type=int, default=20)
    p_run.add_argument("--folds", type=int, default=3)
    p_run.add_argument("--no-holdout", action="store_true", help="跳过留出集验证（默认执行）")
    p_run.add_argument("--holdout-split", type=float, default=0.75, help="开发集占比（默认 0.75，其余为留出集）")
    p_run.add_argument("--start", default=None)
    p_run.add_argument("--end", default=None)
    p_run.set_defaults(func=cmd_run)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
