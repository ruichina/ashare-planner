#!/usr/bin/env python
"""历史回测命令行入口（策略 A/B/C/D 对照）。

用法：
    python backtest.py fetch --limit 180 --count 250     # 抓取历史日K到 data/backtest/history.sqlite3（腾讯前复权）
    python backtest.py status                            # 查看本地历史库覆盖情况
    python backtest.py run --hold 20 --folds 3           # 运行四策略对照 + 评分分组 + 滚动验证，输出到 data/exports/backtest/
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
from ashare_planner.backtest.runner import BacktestRunner  # noqa: E402
from ashare_planner.config import load_config  # noqa: E402
from ashare_planner.data_fetcher import MarketDataFetcher  # noqa: E402
from ashare_planner.screener.market_context import map_sina_sector_to_sw  # noqa: E402


def _store(cfg: dict) -> HistoryStore:
    path = cfg.get("backtest", {}).get("history_db") or "data/backtest/history.sqlite3"
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    return HistoryStore(p)


def cmd_fetch(args: argparse.Namespace) -> int:
    cfg = load_config(ROOT / "config.yaml")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    store = _store(cfg)
    fetcher = MarketDataFetcher(cfg, cache_dir=str(ROOT / "data/cache"))
    snapshot = fetcher.fetch_market_snapshot(use_cache=True)
    snap = snapshot.copy()
    snap["code"] = snap["code"].astype(str).str.zfill(6)
    # 默认样本：主板（不含创业板/科创板/北交所）且成交额居前的股票，按行业分散抽样
    main = snap[~snap["code"].str.startswith(("4", "8", "92", "688", "689", "300", "301"))].copy()
    main["name"] = main["name"].astype(str)
    main = main[~main["name"].str.upper().str.contains("ST") & ~main["name"].str.contains("退")]
    members = fetcher._sector_membership(use_cache=True)
    main["sw"] = main["code"].map(lambda c: map_sina_sector_to_sw((members.get(c) or {}).get("sector_name", "")))
    main = main[main["sw"].notna() & (main["amount"] > 0)]
    main = main.sort_values("amount", ascending=False)
    if args.codes:
        codes = [c.strip().zfill(6) for c in args.codes.split(",") if c.strip()]
        picked = main[main["code"].isin(codes)]
    elif args.all:
        picked = main
    else:
        # 按行业分散：每个行业取成交额前 per_industry 只
        per_ind = max(1, args.limit // max(1, main["sw"].nunique()))
        picked = main.groupby("sw", group_keys=False).head(per_ind).head(args.limit)
    names = dict(zip(picked["code"], picked["name"]))
    industry = dict(zip(picked["code"], picked["sw"]))
    codes = picked["code"].tolist()
    print(f"[fetch] 目标 {len(codes)} 只，每只 {args.count} 根前复权日K（腾讯主源），写入 {store.path}")
    t0 = time.time()
    res = fetch_history_to_store(store, fetcher, codes, names=names, industry_map=industry, count=args.count,
                                 progress=lambda i, n: print(f"  进度 {i}/{n}  已用时 {time.time()-t0:.0f}s", flush=True))
    print(f"[fetch] 完成：成功 {res['ok']} 只，失败 {res['fail']} 只，用时 {time.time()-t0:.0f}s；库统计 {store.stats()}")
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
    out_dir = ROOT / "data/exports/backtest"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    md = runner.render_markdown(report, walk)
    (out_dir / f"backtest_{stamp}.md").write_text(md, encoding="utf-8")
    (out_dir / "backtest_latest.md").write_text(md, encoding="utf-8")
    payload = {"report": report, "walk_forward": walk}
    (out_dir / "backtest_latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(md[:4000])
    print(f"\n[run] 完成，用时 {time.time()-t0:.0f}s；报告：{out_dir / 'backtest_latest.md'}")
    store.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="历史回测：四策略对照")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_fetch = sub.add_parser("fetch")
    p_fetch.add_argument("--limit", type=int, default=180)
    p_fetch.add_argument("--count", type=int, default=250)
    p_fetch.add_argument("--codes", default="")
    p_fetch.add_argument("--all", action="store_true")
    p_fetch.set_defaults(func=cmd_fetch)
    p_status = sub.add_parser("status")
    p_status.set_defaults(func=cmd_status)
    p_run = sub.add_parser("run")
    p_run.add_argument("--hold", type=int, default=20)
    p_run.add_argument("--folds", type=int, default=3)
    p_run.add_argument("--start", default=None)
    p_run.add_argument("--end", default=None)
    p_run.set_defaults(func=cmd_run)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
