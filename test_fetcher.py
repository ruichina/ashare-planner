r"""独立验收脚本（第二步）：用真实 A 股代码验证 data_fetcher 的高可用采集。

运行：
    .\.venv\Scripts\python.exe test_fetcher.py
    .\.venv\Scripts\python.exe test_fetcher.py --simulate-outage   # 额外演示东财故障自动降级

覆盖：
    1. 腾讯主源批量实时行情（GBK 解码，600519/000001/300750/688981）
    2. 实时行情 + 日K均线（MA5/MA10/MA20/MA60）标准化 DataFrame
    3. 东财日K（前复权）与资金流向
    4. 模拟东财故障：日K自动切腾讯/新浪兜底计算均线；资金流降级为空表
    5. 数据源健康快照（熔断器、请求计数、缓存命中）
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

import pandas as pd  # noqa: E402

from ashare_planner.config import load_config  # noqa: E402
from ashare_planner.data_fetcher import MarketDataFetcher, SourceError  # noqa: E402

pd.set_option("display.unicode.east_asian_width", True)
pd.set_option("display.width", 220)
pd.set_option("display.max_columns", 40)


def section(title: str) -> None:
    print("\n" + "=" * 100)
    print(title)
    print("=" * 100)


def main() -> int:
    parser = argparse.ArgumentParser(description="data_fetcher 独立验收脚本")
    parser.add_argument("--codes", nargs="+", default=["600519", "000001", "300750", "688981"])
    parser.add_argument("--simulate-outage", action="store_true", help="模拟东财故障，验证自动降级")
    parser.add_argument("--no-cache", action="store_true", help="忽略本地缓存强制走真实请求")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    config = load_config(ROOT / "config.yaml")
    fetcher = MarketDataFetcher(config, cache_dir=str(ROOT / "data" / "cache"))
    use_cache = not args.no_cache
    failures: list[str] = []

    # 1) 腾讯批量实时行情
    section("1. 实时行情（主源：腾讯 qt.gtimg.cn，GBK 解码）")
    try:
        df = fetcher.fetch_quotes(args.codes, use_cache=use_cache)
        cols = ["code", "name", "price", "change_pct", "volume", "amount", "turnover_rate", "volume_ratio", "source"]
        print(df[cols].to_string(index=False))
        print(f"\n[标准化列] {list(df.columns)}")
        print(f"[数据源分布] {df['source'].value_counts().to_dict()}  [stale] {df['stale'].value_counts().to_dict()}")
        if df["price"].isna().any():
            failures.append("实时行情存在缺失价格")
    except Exception as exc:  # noqa: BLE001
        failures.append(f"实时行情失败: {exc}")
        print("实时行情失败:", exc)

    # 2) 实时行情 + 均线（日K计算 MA5/10/20/60）
    section("2. 实时行情 + 均线（由历史日K计算并合并）")
    try:
        df_ma = fetcher.fetch_quotes(["600519", "000001"], use_cache=use_cache, enrich_ma=True)
        cols = ["code", "name", "price", "ma5", "ma10", "ma20", "ma60", "above_ma20_pct", "volume_ratio_est", "source"]
        print(df_ma[cols].round(2).to_string(index=False))
    except Exception as exc:  # noqa: BLE001
        failures.append(f"均线合并失败: {exc}")
        print("均线合并失败:", exc)

    # 3) 东财日K + 资金流向
    section("3. 东方财富：前复权日K + 资金流向（深度数据）")
    for code in ("600519", "000001"):
        try:
            bars = fetcher.fetch_daily_bars(code, count=120, use_cache=use_cache)
            tail = bars.tail(3)
            print(f"\n[{code}] 日K {len(bars)} 行，来源={bars['source'].iloc[-1]}，复权={bars['adjust'].iloc[-1]}")
            num_cols = ["open", "high", "low", "close", "ma5", "ma10", "ma20", "ma60", "volume_ratio"]
            print(tail[["date"] + num_cols].assign(**{c: tail[c].round(2) for c in num_cols}).to_string(index=False))
            if len(bars) < 60 or bars["ma60"].isna().all():
                failures.append(f"{code} 日K不足 60 行，无法计算 MA60")
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{code} 日K失败: {exc}")
            print(f"[{code}] 日K失败:", exc)
        try:
            flow = fetcher.fetch_fund_flow(code, count=5, use_cache=use_cache)
            print(f"\n[{code}] 资金流向 {len(flow)} 行（单位：元）")
            if flow.empty:
                print("  资金流为空（已降级，不影响量价主流程）")
            else:
                print(flow.tail(3)[["date", "main_net_inflow", "large_net_inflow", "super_large_net_inflow", "source"]].to_string(index=False))
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{code} 资金流失败: {exc}")
            print(f"[{code}] 资金流失败:", exc)

    # 4) 故障演练：东财不可用时自动降级
    if args.simulate_outage:
        section("4. 故障演练：东财日K/资金流全部抛错 -> 自动切换腾讯/新浪日线兜底计算均线")
        em = fetcher._sources.get("eastmoney")
        original_kline, original_flow = em.fetch_daily_bars, em.fetch_fund_flow

        def broken_kline(*a, **k):
            raise SourceError("模拟东财日K故障", source="eastmoney", retryable=True, kind="http")

        def broken_flow(*a, **k):
            raise SourceError("模拟东财资金流故障", source="eastmoney", retryable=True, kind="http")

        em.fetch_daily_bars, em.fetch_fund_flow = broken_kline, broken_flow
        try:
            bars_fallback = fetcher.fetch_daily_bars("600519", count=120, use_cache=False)
            print(f"\n[降级日K] 来源={bars_fallback['source'].iloc[-1]}，复权={bars_fallback['adjust'].iloc[-1]}，行数={len(bars_fallback)}")
            fb_cols = ["close", "ma5", "ma10", "ma20", "ma60", "volume_ratio"]
            fb_tail = bars_fallback.tail(3)
            print(fb_tail[["date"] + fb_cols].assign(**{c: fb_tail[c].round(2) for c in fb_cols}).to_string(index=False))
            if bars_fallback["source"].iloc[-1] not in ("tencent", "sina"):
                failures.append("东财故障后未切换到腾讯/新浪日线")
            if bars_fallback["ma20"].isna().all():
                failures.append("降级日线未能计算 MA20")
            flow_fallback = fetcher.fetch_fund_flow("600519", use_cache=False)
            print(f"[降级资金流] 行数={len(flow_fallback)}（空表，深度数据缺失不阻断主流程）")
        except Exception as exc:  # noqa: BLE001
            failures.append(f"降级演练失败: {exc}")
            print("降级演练失败:", exc)
        finally:
            em.fetch_daily_bars, em.fetch_fund_flow = original_kline, original_flow

    # 5) 健康快照
    section("5. 数据源健康快照")
    health = fetcher.health()
    print(f"真实网络请求次数: {health['request_count']}  缓存命中: {health['cache_hits']}  缓存未命中: {health['cache_misses']}")
    print(f"熔断器状态: {health['circuit_breaker']}")
    print(f"最近错误: {health['last_errors'] or '无'}")

    print("\n" + "=" * 100)
    if failures:
        print("验收结果: 存在失败项 ->", failures)
        return 1
    print("验收结果: 全部通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
