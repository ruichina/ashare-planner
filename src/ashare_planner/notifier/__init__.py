"""通知输出模块（骨架，第四步实现）。

计划实现：
    console.py   终端彩色输出（买入提醒 / 止损警报 / 止盈提示）
    markdown.py  每日复盘报告 Markdown
    json_out.py  结构化提醒 JSON
    webhook.py   可选 Webhook 推送（URL 从环境变量读取，不落配置文件）
配置见 config.yaml -> notifier。
"""

from __future__ import annotations

__all__: list[str] = []
