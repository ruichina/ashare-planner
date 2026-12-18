"""命令行入口（骨架）。

计划命令：
    python -m ashare_planner.cli config-check     校验 config.yaml
    python -m ashare_planner.cli fetch-quotes     拉取行情（第二步）
    python -m ashare_planner.cli screen           执行选股（第三步）
    python -m ashare_planner.cli plan             生成交易计划（第三步）
    python -m ashare_planner.cli track            盘后追踪与复盘（第四步）
    python -m ashare_planner.cli serve            启动本地界面（第四步）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ashare_planner", description="A股选股与交易计划追踪插件")
    parser.add_argument("--config", default=None, help="配置文件路径，默认使用项目根目录 config.yaml")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("config-check", help="校验配置文件并打印摘要")
    return parser


def main(argv: list[str] | None = None) -> int:
    from .config import load_config

    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    if args.command == "config-check":
        print(f"配置校验通过: {Path(args.config or 'config.yaml').resolve()}")
        print(f"  实时行情优先级: {cfg['data_sources']['quote_priority']}")
        print(f"  默认策略: {cfg['screener']['active_strategy']}")
        return 0
    build_parser().print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
