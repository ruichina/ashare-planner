"""A股选股与交易计划追踪插件（本地客户端 / 微服务架构）。

模块划分：
    config        配置加载与校验
    models        标准化数据模型
    data_fetcher  多数据源采集与清洗（腾讯 / 新浪 / 东方财富）
    screener      多因子选股策略引擎
    trade_planner 交易计划与交易制度生成
    tracker       盘后追踪、提醒与模拟收益复盘
    storage       本地存储（SQLite / CSV）
    notifier      通知输出（控制台 / Markdown / JSON / Webhook）
    ui            本地交互界面
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
