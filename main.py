#!/usr/bin/env python
"""A股选股与交易计划追踪插件 —— 主程序入口（第四步实现）。

用法：
    交互菜单：      python main.py
    今日选股与计划：python main.py --action screen
    盘后追踪复盘：  python main.py --action track
    数据源连通性：  python main.py --action test
    查看状态：      python main.py --action status

可选参数：
    --config PATH      指定配置文件（默认项目根目录 config.yaml）
    --date YYYY-MM-DD  指定交易日（默认今天）
    --no-cache         忽略缓存强制走真实请求
    --no-color         控制台不输出颜色
    --no-sector        选股时跳过板块深度数据（离线/降级演练）
    --simulate-outage  选股时模拟东财日K/资金流全部故障，验证自动降级
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
if not FROZEN:
    ROOT = Path(__file__).resolve().parent
    SRC = ROOT / "src"
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))

try:  # Windows 控制台 ANSI 颜色支持（打包后缺失也不影响启动）
    import colorama

    colorama.just_fix_windows_console()
except Exception:  # noqa: BLE001
    pass

from ashare_planner.config import data_root, load_config  # noqa: E402

if FROZEN:
    # 打包后：数据/日志写到可写目录（优先 exe 同级；不可写时回退 %LOCALAPPDATA%\ASharePlanner）
    ROOT = data_root()

from ashare_planner.service import AppService  # noqa: E402

BOLD, CYAN, GREEN, YELLOW, RED, DIM, RESET = "\033[1m", "\033[96m", "\033[92m", "\033[93m", "\033[91m", "\033[2m", "\033[0m"


def _c(text: str, color: str, enabled: bool = True) -> str:
    return f"{color}{text}{RESET}" if enabled else text


def configure_stdio() -> None:
    """保证控制台/重定向输出不会因 GBK 编码无法表示符号（⏳ ✅ ═ → 等）而崩溃。

    - 真实 Windows 控制台：Python 通过 WriteConsoleW 输出 Unicode，保留默认编码；
    - 重定向到管道/文件：统一改为 UTF-8 并使用 errors="replace" 兜底，输出不再出现 UnicodeEncodeError。
    """
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is None:
            # 无控制台的 windowed exe 中 sys.stdout/stderr 为 None：重定向到空设备，命令行模式下 print 不会报错
            try:
                setattr(sys, stream_name, open(os.devnull, "w", encoding="utf-8"))
            except OSError:
                pass
            continue
        if not hasattr(stream, "reconfigure"):
            continue
        try:
            if stream.isatty():
                stream.reconfigure(errors="replace")
            else:
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError, AttributeError):
            pass


def setup_logging(level: str = "INFO") -> None:
    """初始化日志；日志目录不可写时不抛异常（只输出到控制台），避免启动即崩溃。"""
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    try:
        log_dir = ROOT / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.insert(0, logging.FileHandler(log_dir / "stock_planner.log", encoding="utf-8"))
    except OSError as exc:
        print(f"[警告] 日志文件不可写，仅输出到控制台: {exc}", file=sys.stderr)
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def _launched_by_double_click() -> bool:
    """是否由资源管理器双击启动（交互式控制台、无父进程参数、且没有命令行参数）。"""
    if not FROZEN:
        return False
    try:
        if len(sys.argv) > 1:
            return False
        return bool(sys.stdin is not None and sys.stdin.isatty())
    except Exception:  # noqa: BLE001
        return False


def _pause(message: str = "按回车键关闭窗口...") -> None:
    """冻结版在退出前暂停，避免控制台窗口一闪而过。"""
    try:
        if sys.stdin is not None and sys.stdin.isatty():
            input(message)
    except (EOFError, KeyboardInterrupt, OSError, ValueError):
        pass


def _banner(color: bool = True) -> None:
    print(_c("╔══════════════════════════════════════════════════════════════════╗", CYAN, color))
    print(_c("║        A 股选股与交易计划追踪插件  ·  本地量化工作台 v0.1        ║", CYAN, color))
    print(_c("╚══════════════════════════════════════════════════════════════════╝", CYAN, color))


def _menu() -> str | None:
    """打印菜单并读取选择；输入流结束（EOF，例如非交互管道）时返回 None。"""
    print()
    print("  1) 今日选股与生成计划     —— 全市场过滤 → 量价趋势选股 → 交易计划 → 落库")
    print("  2) 盘后持仓追踪复盘       —— 拉取最新价 → 触发买入/止损/止盈提醒 → 模拟收益统计")
    print("  3) 测试数据源连通性       —— 腾讯 / 新浪 / 指数 / 全市场快照 / 行业榜")
    print("  4) 查看计划与模拟账户概况")
    print("  5) 查看 v2 市场环境与行业强度榜（策略：主线龙头·主升浪）")
    print("  0) 退出")
    try:
        return input("请选择操作 [0-4]: ").strip()
    except EOFError:
        print()
        return None
    except KeyboardInterrupt:
        print("\n已取消输入。")
        return ""


def _print_plans(result: dict, color: bool = True) -> None:
    regime = result["regime"]
    ev = regime.get("evidence") or {}
    print()
    print(_c(f"【大盘环境】{regime.get('label')}｜允许总仓位上限 {regime.get('max_total_position_pct'):g}%｜{regime.get('advice')}", YELLOW, color))
    if ev:
        print(_c(f"  证据：{ev.get('benchmark')} 收盘 {ev.get('close')} / MA5 {ev.get('ma5')} / MA20 {ev.get('ma20')}（偏离 {ev.get('above_ma20_pct')}%）｜指数来源 {regime.get('source', '-')}", DIM, color))
    stats = result["stats"]
    if stats.get("strategy") == "mainline_leader_v2":
        mkt = stats.get("market") or {}
        mainlines = "、".join(stats.get("mainline_industries") or []) or "无"
        print(_c(f"【v2 市场环境】{mkt.get('regime')}｜{mkt.get('summary', '')}｜市场评分 {mkt.get('score')}", DIM, color))
        if mkt.get("block_reasons"):
            print(_c("  市场限制：" + "；".join(mkt["block_reasons"]) + " → 今日禁止新开仓（允许生成研究用观察名单，但不给可执行买入建议）", YELLOW, color))
        if stats.get("watchlist_industries") and not (stats.get("mainline_industries") or []):
            print(_c(f"【筛选漏斗】全市场 {stats.get('snapshot_total')} 只 → 股票池过滤 {stats.get('after_universe')} → 今日无主线行业，观察口径取强度榜前 {len(stats.get('watchlist_industries'))} 个行业（{'、'.join(stats.get('watchlist_industries'))}）内硬门槛通过 {stats.get('after_hard_filters', 0)} 只 → 日K分析 {stats.get('after_kline', 0)} 只 → 观察名单 {stats.get('watchlist_count', 0)} 只 / 可执行计划 0 只", DIM, color))
        else:
            print(_c(f"【筛选漏斗】全市场 {stats.get('snapshot_total')} 只 → 股票池过滤 {stats.get('after_universe')} → 主线行业({mainlines})内 {stats.get('in_mainline_industries', 0)} → 硬门槛后 {stats.get('after_hard_filters', 0)} → 日K分析 {stats.get('after_kline', 0)} → 最终候选 {stats.get('candidates')} 只", DIM, color))
    else:
        print(_c(f"【筛选漏斗】全市场 {stats.get('snapshot_total')} 只 → 板块/ST过滤 {stats.get('after_universe')} → 量价预筛 {stats.get('after_prefilter')} → 日K指标 {stats.get('after_kline')} → 技术面通过 {stats.get('after_technical')} → 最终候选 {stats.get('candidates')} 只", DIM, color))
    watch = result.get("watchlist") or []
    if watch:
        print(_c(f"\n【研究用观察名单】{len(watch)} 只（市场禁止做多，仅跟踪；不生成交易计划、不分配仓位）", YELLOW, color))
        for i, r in enumerate(watch, start=1):
            m = r.get("metrics") or {}
            print(f"  {i:>2} {r['code']} {r['name']:<8} 收盘 {r.get('price', 0):>8.2f} 评分 {r.get('score', 0):>5.1f} {m.get('stage_label', ''):<6} {m.get('sw_industry', ''):<5} 20日超额 {m.get('excess_market', 0):+.1f}% 止损幅度 {m.get('stop_pct', 0):.1f}% 盈亏比 {m.get('risk_reward', 0):.2f}")
    elif stats.get("strategy") == "mainline_leader_v2" and (stats.get("market") or {}).get("block_reasons"):
        print(_c("\n【研究用观察名单】0 只：今日无主线行业，观察口径行业内也没有同时通过趋势/量价/风险收益硬门槛的标的。", DIM, color))
    plans = result["plans"]
    if not plans:
        if stats.get("strategy") == "mainline_leader_v2" and (stats.get("market") or {}).get("block_reasons"):
            print(_c("今日市场环境不满足做多条件（指数趋势/广度/情绪未通过），策略选择空仓观望——宁可少买，不为凑数而降低标准。", YELLOW, color))
        elif stats.get("strategy") == "mainline_leader_v2" and not (stats.get("mainline_industries") or []):
            print(_c("今日无行业满足“主线板块”全部条件（当日涨幅、5/20日相对强度、内部广度、主力资金持续净流入），无候选。", YELLOW, color))
        else:
            print(_c("今日无符合策略条件的候选股票。", YELLOW, color))
    else:
        print()
        header = f"{'序':>2} {'代码':<6} {'名称':<8} {'现价':>8} {'评分':>6} {'触发价':>8} {'止损价':>8} {'目标1':>8} {'目标2':>8} {'目标3':>8} {'盈亏比':>6} {'建议仓位':>8} {'可执行':>6}"
        print(_c(header, BOLD, color))
        print("-" * 128)
        for i, p in enumerate(plans, start=1):
            t = p.get("take_profit_targets") or []
            t1 = f"{t[0]['price']:.2f}" if len(t) > 0 else "-"
            t2 = f"{t[1]['price']:.2f}" if len(t) > 1 else "-"
            t3 = f"{t[2]['price']:.2f}" if len(t) > 2 else "-"
            status = "✅可执行" if p.get("actionable") else "⏸观察"
            line = f"{i:>2} {p['code']:<6} {p['name']:<8} {p['current_price']:>8.2f} {p.get('score', 0):>6.1f} {p['entry_trigger_price']:>8.2f} {p['stop_loss_price']:>8.2f} {t1:>8} {t2:>8} {t3:>8} {p['risk_reward_ratio']:>5.2f}:1 {p['allocated_position_pct']:>7.2f}% {status:>6}"
            print(_c(line, GREEN if p.get("actionable") else DIM, color))
        for p in plans:
            if p.get("notes"):
                print(_c(f"  · {p['code']} {p['name']}：{p['notes'][-1]}", DIM, color))
    print()
    print(_c(f"📄 完整报告（汇总 + 每只《单票交易计划表》）：{result['report_path']}", CYAN, color))
    print(_c(f"💾 已持久化：候选 {len(result['candidates'])} 只、计划 {len(result['plans'])} 条（新增 {sum(1 for s in result['saved'] if s['status'] != 'existing')}，沿用已有 {sum(1 for s in result['saved'] if s['status'] == 'existing')}）→ SQLite", DIM, color))


def action_screen(service: AppService, args: argparse.Namespace) -> int:
    if args.simulate_outage:
        from ashare_planner.data_fetcher import SourceError

        em = service.fetcher._sources.get("eastmoney")
        if em is not None:
            def broken(*a, **k):
                raise SourceError("模拟东财故障（演练自动降级）", source="eastmoney", retryable=True, kind="http")
            em.fetch_daily_bars = broken  # type: ignore[method-assign]
            em.fetch_fund_flow = broken  # type: ignore[method-assign]
            print(_c("⚠ 已开启故障演练：东财日K/资金流强制失败，将由腾讯/新浪兜底。", YELLOW, args.color))
    print(_c(f"\n⏳ 正在执行今日选股与计划生成（{args.date or datetime.now().strftime('%Y-%m-%d')}）...", CYAN, args.color))
    result = service.run_daily_screen(trade_date=args.date, use_cache=not args.no_cache, attach_sector=not args.no_sector)
    _print_plans(result, args.color)
    return 0


def action_track(service: AppService, args: argparse.Namespace) -> int:
    report = service.run_after_close_track(trade_date=args.date, use_cache=not args.no_cache, print_console=False)
    print(service.tracker.render_console(report, use_color=args.color))
    print(f"📄 复盘报告已写入：{report.get('report_path', '-')}")
    return 0


def action_test(service: AppService, args: argparse.Namespace) -> int:
    print(_c("\n⏳ 正在测试数据源连通性（真实网络请求）...", CYAN, args.color))
    results = service.test_data_sources()
    print()
    print(_c(f"{'数据源':<8} {'接口':<22} {'结果':<8} {'耗时(s)':>8}  详情", BOLD, args.color))
    print("-" * 120)
    for r in results:
        mark = _c("✅ 正常", GREEN, args.color) if r["ok"] else _c("❌ 失败", RED, args.color)
        print(f"{r['source']:<8} {r['item']:<22} {mark:<8} {r['elapsed']:>8.2f}  {r['detail']}")
    failed = [r for r in results if not r["ok"]]
    print()
    print(_c(f"测试完成：{len(results) - len(failed)}/{len(results)} 项正常。", GREEN if not failed else YELLOW, args.color))
    return 0 if not failed else 2


def action_status(service: AppService, args: argparse.Namespace) -> int:
    status = service.show_status()
    stats = status["stats"]
    print(_c("\n【模拟账户】", BOLD, args.color))
    print(f"  初始资金 {stats['initial_capital']:,.2f}｜现金 {stats['cash']:,.2f}｜持仓市值 {stats['market_value']:,.2f}｜总权益 {stats['equity']:,.2f}｜累计收益率 {stats['total_return_pct']:+.2f}%")
    win = f"{stats['win_rate_pct']:.2f}%" if stats["win_rate_pct"] is not None else "暂无已清仓样本"
    print(f"  已实现盈亏 {stats['realized_pnl']:+,.2f}｜浮动盈亏 {stats['unrealized_pnl']:+,.2f}｜累计模拟胜率 {win}（{stats['win_count']} 胜 / {stats['loss_count']} 负 / {stats['closed_count']} 清仓）")
    print(_c("\n【交易计划】", BOLD, args.color))
    if not status["plans"]:
        print("  暂无计划，请先执行「今日选股与生成计划」。")
    for p in status["plans"]:
        print(f"  {p.get('plan_id', ''):<22} {p['code']} {p['name']:<8} 状态={p.get('status'):<9} 触发价 {p['entry_trigger_price']:.2f} 止损 {p['stop_loss_price']:.2f} 建议仓位 {p['allocated_position_pct']:.2f}%")
    if status["trades"]:
        print(_c("\n【模拟成交】", BOLD, args.color))
        for t in status["trades"][-15:]:
            print(f"  {t['trade_date']} {t['side'].upper():<4} {t['code']} {t['name']:<8} {t['shares']:>6} 股 @ {t['price']:.3f}  费用 {t['fee']:.2f}  盈亏 {t['pnl']:+.2f}  [{t['reason'][:40]}]")
    if status["equity_curve"]:
        print(_c("\n【收益曲线】", BOLD, args.color))
        for p in status["equity_curve"][-15:]:
            print(f"  {p['trade_date']}  权益 {p['equity']:>12,.2f}  收益率 {p['total_return_pct']:+.2f}%  已实现 {p['realized_pnl']:+,.2f}  浮动 {p['unrealized_pnl']:+,.2f}  持仓 {p['open_positions']}")
    return 0


def action_regime(service: AppService, args: argparse.Namespace) -> int:
    """v2 市场环境（指数趋势一致性 + 全市场广度）与行业强度榜。"""
    from ashare_planner.screener.market_context import MarketContext

    cfg = service.config
    ctx = MarketContext(cfg, service.fetcher, logger=service.logger, use_cache=not args.no_cache)
    snap = service.fetcher.fetch_market_snapshot(use_cache=not args.no_cache)
    market = ctx.load_market(snapshot=snap)
    inds = ctx.load_industries()
    print(_c("\n【v2 市场环境】" + str(market.get("regime")), YELLOW, args.color))
    print("  " + str(market.get("summary")))
    print(f"  市场评分 {market.get('score')}｜允许做多：{'是' if market.get('allow_long') else '否'}" + (f"｜限制：{'；'.join(market.get('block_reasons') or [])}" if market.get("block_reasons") else ""))
    for i in market.get("indices") or []:
        print(f"    {i.get('name'):<6} {i.get('price')}  {i.get('change_pct'):+.2f}%  站上MA20={i.get('above_ma20')}  站上MA60={i.get('above_ma60')}")
    print(_c("\n【行业强度榜（腾讯行业排行，申万一级）】", BOLD, args.color))
    print(f"  {'排名':<4}{'行业':<8}{'强度分':>7}{'当日%':>8}{'5日%':>8}{'20日相对%':>10}{'上涨占比':>9}{'主力净流入(万)':>14}  主线")
    for r in inds[:15]:
        st = ctx.sector_status(r["name"])
        mark = "✔" if st["is_mainline"] else "—"
        print(f"  {r['strength_rank']:<4}{r['name']:<8}{r['strength_score']:>7.1f}{r['zdf']:>8.2f}{r['zdf_d5']:>8.2f}{r['rs_20d']:>10.2f}{(r['up_ratio'] or 0)*100:>8.0f}%{r['main_net_inflow']:>14,.0f}  {mark}")
    mainline = [r["name"] for r in inds if ctx.sector_status(r["name"])["is_mainline"]]
    print("\n主线板块：" + ("、".join(mainline) if mainline else "无（今日无行业同时满足涨幅/相对强度/广度/资金持续条件）"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="A股选股与交易计划追踪插件")
    parser.add_argument("--action", choices=["screen", "track", "test", "status", "regime"], default=None, help="命令行模式：直接执行指定操作并输出到控制台")
    parser.add_argument("--cli", action="store_true", help="命令行模式：进入文字交互菜单（默认无参数启动为桌面窗体界面）")
    parser.add_argument("--no-gui", action="store_true", help="同 --cli：不启动窗体，使用文字交互菜单")
    parser.add_argument("--config", default=None, help="配置文件路径（默认 config.yaml）")
    parser.add_argument("--date", default=None, help="交易日 YYYY-MM-DD（默认今天）")
    parser.add_argument("--no-cache", action="store_true", help="忽略缓存强制真实请求")
    parser.add_argument("--no-color", action="store_true", help="关闭控制台颜色")
    parser.add_argument("--no-sector", action="store_true", help="选股时跳过板块深度数据")
    parser.add_argument("--simulate-outage", action="store_true", help="演练东财故障自动降级")
    return parser


def _write_crash_log(text: str) -> str:
    """把崩溃堆栈写入数据目录下的 crash.log（不可写时退回 exe 目录），返回路径或空串。"""
    for base in (ROOT, Path(os.environ.get("TEMP") or ".")):
        try:
            path = base / "crash.log"
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"\n===== {datetime.now().isoformat(timespec='seconds')} =====\n{text}\n")
            return str(path)
        except OSError:
            continue
    return ""


def _run(args: argparse.Namespace) -> int:
    """真正的业务执行（异常由 main 统一捕获并记录）。"""
    config = load_config(args.config)
    setup_logging(config.get("app", {}).get("log_level", "INFO"))
    service = AppService(config, root=ROOT)
    handlers = {"screen": action_screen, "track": action_track, "test": action_test, "status": action_status, "regime": action_regime}
    try:
        if args.action:
            return handlers[args.action](service, args)
        # 交互菜单
        while True:
            _banner(args.color)
            choice = _menu()
            if choice is None or choice in ("0", "q", "Q", "exit"):
                print("再见，祝你交易顺利、纪律第一。")
                return 0
            if choice == "":
                continue
            mapping = {"1": "screen", "2": "track", "3": "test", "4": "status", "5": "regime"}
            action = mapping.get(choice)
            if action is None:
                print(_c("无效选择，请输入 0-4。", YELLOW, args.color))
                continue
            args.action = action
            try:
                handlers[action](service, args)
            except KeyboardInterrupt:
                print("\n已中断当前操作。")
            except Exception as exc:  # noqa: BLE001
                logging.getLogger("ashare_planner").exception("执行 %s 失败", action)
                print(_c(f"执行失败：{type(exc).__name__}: {exc}", RED, args.color))
            finally:
                args.action = None
    finally:
        service.close()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # 默认：桌面窗体界面（无黑窗）；命令行模式需显式 --action 或 --cli/--no-gui
    if args.action is None and not args.cli and not args.no_gui:
        from ashare_planner.ui.runner import launch

        return launch(config_path=args.config, root_dir=ROOT if not FROZEN else None)
    configure_stdio()
    args.color = not args.no_color
    interactive_double_click = _launched_by_double_click()
    exit_code = 0
    try:
        exit_code = _run(args)
    except KeyboardInterrupt:
        print("\n已中断。")
        exit_code = 130
    except SystemExit as exc:  # argparse 的 --help 等
        exit_code = int(exc.code or 0) if isinstance(exc.code, int) else 1
    except BaseException as exc:  # noqa: BLE001 - 顶层兜底：绝不静默闪退
        if isinstance(exc, GeneratorExit):
            raise
        trace = traceback.format_exc()
        crash_path = _write_crash_log(trace)
        print(f"\n[错误] 程序异常：{type(exc).__name__}: {exc}", file=sys.stderr)
        if crash_path:
            print(f"[错误] 详细堆栈已写入：{crash_path}", file=sys.stderr)
        exit_code = 1
    finally:
        # 双击启动（交互式、无参数）时，无论是正常退出还是异常，都暂停等待按键，避免窗口一闪而过
        if interactive_double_click:
            _pause()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
