"""数据源抽象基类、错误类型与证券代码规范化（第二步实现）。

约定：
    - 标准代码：6 位数字字符串（如 "600519"），DataFrame 中始终保留前导零。
    - 带市场前缀代码（symbol）："sh600519" / "sz000001" / "bj830799"。
    - 所有数据源返回 list[dict]，由 manager 统一转换为 pandas.DataFrame。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class SourceError(RuntimeError):
    """单个数据源调用失败的基类。"""

    def __init__(self, message: str, *, source: str = "", retryable: bool = False, kind: str = "source"):
        super().__init__(message)
        self.source = source
        self.retryable = retryable
        self.kind = kind


class ParseError(SourceError):
    """响应结构/字段不符合预期（不重试同源，直接切换备源）。"""

    def __init__(self, message: str, *, source: str = ""):
        super().__init__(message, source=source, retryable=False, kind="parse")


class CircuitOpenError(SourceError):
    """数据源处于熔断期，本次请求被快速跳过。"""

    def __init__(self, message: str, *, source: str = ""):
        super().__init__(message, source=source, retryable=False, kind="circuit_open")


class DataUnavailableError(SourceError):
    """所有数据源均失败且没有可用的过期缓存。"""

    def __init__(self, message: str, *, source: str = "", kind: str = "unavailable"):
        super().__init__(message, source=source, retryable=False, kind=kind)


class DataSource(ABC):
    """所有行情数据源的统一接口。"""

    name: str = "base"
    supports_depth: bool = False

    def __init__(self, config: dict[str, Any], http: Any):
        self.config = config
        self.http = http
        self.source_cfg: dict[str, Any] = config["data_sources"][self.name]

    @abstractmethod
    def fetch_quotes(self, codes: list[str]) -> list[dict[str, Any]]:
        """批量获取实时行情，返回标准化字典列表。"""

    @abstractmethod
    def fetch_daily_bars(self, code: str, count: int = 120, adjust: str = "qfq") -> list[dict[str, Any]]:
        """获取日K线，返回标准化字典列表。"""


def normalize_symbol(code: str) -> str:
    """把裸代码 / 带前缀代码 / 带后缀代码规范为 sh/sz/bj 前缀形式。"""
    c = str(code).strip().lower()
    if len(c) == 8 and c[:2] in ("sh", "sz", "bj") and c[2:].isdigit():
        return c
    if "." in c:
        num, suffix = c.split(".", 1)
        if suffix in ("sh", "sz", "bj") and len(num) == 6 and num.isdigit():
            return suffix + num
    digits = "".join(ch for ch in c if ch.isdigit())
    if len(digits) != 6:
        raise ValueError(f"非法股票代码: {code!r}")
    if digits.startswith("92") or digits.startswith(("8", "4")):
        return "bj" + digits
    if digits.startswith(("6", "9")):
        return "sh" + digits
    return "sz" + digits


def normalize_code(code: str) -> str:
    """返回 6 位标准代码（带前导零）。"""
    return normalize_symbol(code)[2:]


def market_of(code: str) -> str:
    """返回 sh / sz / bj。"""
    return normalize_symbol(code)[:2]


def to_eastmoney_secid(code: str) -> str:
    """东方财富 secid：沪市为 1.xxxxxx，深市与北交所为 0.xxxxxx。"""
    sym = normalize_symbol(code)
    return ("1." if sym.startswith("sh") else "0.") + sym[2:]


def to_float(value: Any, default: float | None = None) -> float | None:
    """安全转 float；空串、'-'、None、非数字返回 default。"""
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if text in ("", "-", "--", "None", "null", "nan"):
        return default
    try:
        return float(text)
    except (TypeError, ValueError):
        return default


def to_int(value: Any, default: int | None = None) -> int | None:
    """安全转 int（经 float 中转，避免 '23910.0' 失败）。"""
    number = to_float(value)
    return default if number is None else int(number)


def round_or_none(value: float | None, digits: int = 2) -> float | None:
    if value is None or value != value:  # None 或 NaN
        return None
    return round(float(value), digits)


def pct(price: float | None, base: float | None) -> float | None:
    """(price/base - 1) * 100，base<=0 或缺失返回 None。"""
    if price is None or base is None or base <= 0:
        return None
    return (price / base - 1.0) * 100.0

