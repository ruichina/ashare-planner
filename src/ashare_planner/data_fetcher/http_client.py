"""高可用 HTTP 客户端：UA 轮换、随机抖动、指数退避重试、熔断器（第二步实现）。

设计要点：
    - 只在“真实网络请求”前 sleep 抖动；缓存命中由 manager 处理，不经过这里。
    - 仅对超时/连接错误/可重试 HTTP 状态（默认 403/408/429/5xx）重试；
      解析错误由调用方抛 ParseError（retryable=False），不重试同源，直接切备源。
    - 指数退避：min(backoff_max, backoff_base * 2^attempt) + random(0, backoff_jitter)。
    - 熔断器：连续失败 failure_threshold 次打开 recovery_timeout 秒；
      冷却后进入半开状态，只放行 half_open_max_calls 个探测请求；成功即恢复，失败重新打开。
    - 所有随机与 sleep 均通过可注入的 rng / sleep 函数，方便单元测试。
"""

from __future__ import annotations

import random
import threading
import time
from typing import Any, Callable

import requests

from .base import CircuitOpenError, ParseError, SourceError


class CircuitBreaker:
    """按数据源维护健康状态的线程安全熔断器。"""

    def __init__(self, cfg: dict[str, Any], clock: Callable[[], float] = time.monotonic):
        self.enabled = bool(cfg.get("enabled", True))
        self.failure_threshold = max(1, int(cfg.get("failure_threshold", 5)))
        self.recovery_timeout = float(cfg.get("recovery_timeout_seconds", 120))
        self.half_open_max_calls = max(1, int(cfg.get("half_open_max_calls", 1)))
        self._clock = clock
        self._lock = threading.RLock()
        self._states: dict[str, dict[str, Any]] = {}

    def _state(self, source: str) -> dict[str, Any]:
        return self._states.setdefault(
            source, {"state": "closed", "failures": 0, "opened_at": 0.0, "half_open_calls": 0, "total_failures": 0}
        )

    def before_call(self, source: str) -> None:
        """熔断打开且仍在冷却期 -> 抛 CircuitOpenError；冷却结束 -> 半开并登记探测。"""
        if not self.enabled:
            return
        with self._lock:
            st = self._state(source)
            if st["state"] == "open":
                if self._clock() - st["opened_at"] < self.recovery_timeout:
                    raise CircuitOpenError(f"{source} 处于熔断冷却期", source=source)
                st["state"] = "half_open"
                st["half_open_calls"] = 0
            if st["state"] == "half_open":
                if st["half_open_calls"] >= self.half_open_max_calls:
                    raise CircuitOpenError(f"{source} 半开探测名额已用完", source=source)
                st["half_open_calls"] += 1

    def record_success(self, source: str) -> None:
        if not self.enabled:
            return
        with self._lock:
            st = self._state(source)
            st.update(state="closed", failures=0, opened_at=0.0, half_open_calls=0)

    def record_failure(self, source: str) -> None:
        if not self.enabled:
            return
        with self._lock:
            st = self._state(source)
            st["failures"] += 1
            st["total_failures"] += 1
            if st["state"] == "half_open" or st["failures"] >= self.failure_threshold:
                st["state"] = "open"
                st["opened_at"] = self._clock()
                st["half_open_calls"] = 0

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """返回各数据源健康快照（供日志/健康表使用）。"""
        with self._lock:
            return {name: dict(st) for name, st in self._states.items()}

    def reset(self) -> None:
        with self._lock:
            self._states.clear()


class ResilientHttpClient:
    """带随机抖动、UA 轮换、指数退避重试与熔断的 HTTP 客户端。"""

    def __init__(
        self,
        config: dict[str, Any],
        *,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        clock: Callable[[], float] = time.monotonic,
        logger: Any = None,
    ):
        req = config["data_sources"]["request"]
        self.delay = max(0.0, float(req.get("delay_seconds", 0.25)))
        self.jitter = max(0.0, float(req.get("delay_jitter_seconds", 0.35)))
        self.batch_pause = max(0.0, float(req.get("batch_pause_seconds", 0.6)))
        self.max_retries = max(0, int(req.get("max_retries_per_source", 3)))
        self.backoff_base = max(0.0, float(req.get("backoff_base_seconds", 0.8)))
        self.backoff_max = max(self.backoff_base, float(req.get("backoff_max_seconds", 12.0)))
        self.backoff_jitter = max(0.0, float(req.get("backoff_jitter_seconds", 0.4)))
        self.retry_status = set(int(s) for s in req.get("retry_on_http_status", [403, 408, 429, 500, 502, 503, 504]))
        self.rotate_ua = bool(req.get("rotate_user_agents", True))
        self.user_agents = list(req.get("user_agents") or ["Mozilla/5.0"])
        self.timeout = (
            float(req.get("connect_timeout_seconds", 3.5)),
            float(req.get("read_timeout_seconds", 6.0)),
        )
        self.session = session or requests.Session()
        self.sleep = sleep
        self.rng = rng or random.Random()
        self.breaker = CircuitBreaker(req.get("circuit_breaker", {}), clock=clock)
        self.logger = logger
        self._rr_index = 0
        self.request_count = 0

    def _log(self, level: str, msg: str, *args: Any) -> None:
        if self.logger is not None:
            getattr(self.logger, level, self.logger.info)(msg, *args)

    def _pick_user_agent(self) -> str:
        if not self.rotate_ua or len(self.user_agents) == 1:
            return self.user_agents[0]
        # 轮询 + 随机起点，避免固定顺序被识别；对同一源相邻请求尽量不同
        self._rr_index = (self._rr_index + 1) % len(self.user_agents)
        return self.user_agents[self._rr_index]

    def polite_pause(self, *, batch_boundary: bool = False) -> None:
        """真实请求前的随机抖动；批次边界追加冷却。"""
        pause = self.delay + self.rng.uniform(0.0, self.jitter)
        if batch_boundary:
            pause += self.batch_pause
        if pause > 0:
            self.sleep(pause)

    def _backoff(self, attempt: int) -> float:
        base = min(self.backoff_max, self.backoff_base * (2 ** attempt))
        return base + self.rng.uniform(0.0, self.backoff_jitter)

    def get(
        self,
        source: str,
        url: str,
        *,
        referer: str | None = None,
        encoding: str = "utf-8",
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        batch_boundary: bool = False,
        parse: Callable[[str], Any] | None = None,
        retry_parse_error: bool = False,
        breaker_key: str | None = None,
    ) -> Any:
        """GET 并返回解码后的文本（或 parse(文本) 的结果）。

        breaker_key：熔断器分组键，默认等于 source；东财按接口端点分别熔断
        （例如 clist 列表接口故障不应拖累仍可用的 slist / kline 接口）。

        异常契约：
            - 可重试网络/状态错误在重试耗尽后抛 SourceError(retryable=True)；
            - 不可重试 HTTP 状态（如 404）立即抛 SourceError(retryable=False)；
            - 解码/解析失败抛 ParseError（除非 retry_parse_error=True）；
            - 熔断期抛 CircuitOpenError。
        """
        bkey = breaker_key or source
        self.breaker.before_call(bkey)
        last_error: SourceError | None = None
        for attempt in range(self.max_retries + 1):
            self.polite_pause(batch_boundary=batch_boundary and attempt == 0)
            req_headers = {"Accept": "*/*", "Connection": "keep-alive"}
            if referer:
                req_headers["Referer"] = referer
            req_headers["User-Agent"] = self._pick_user_agent()
            if headers:
                req_headers.update(headers)
            self.request_count += 1
            try:
                resp = self.session.get(url, headers=req_headers, params=params, timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_error = SourceError(f"{source} 网络异常: {exc}", source=source, retryable=True, kind="network")
                self.breaker.record_failure(bkey)
                if attempt == 0 or attempt == self.max_retries:
                    # 只在首次失败与重试耗尽时告警，避免中间重试刷屏（界面日志区更清爽）
                    self._log("warning", "[%s] 网络异常 attempt=%d/%d: %s", source, attempt + 1, self.max_retries + 1, str(exc)[:120])
                if attempt < self.max_retries:
                    self.sleep(self._backoff(attempt))
                    continue
                raise last_error from exc
            except requests.RequestException as exc:
                self.breaker.record_failure(bkey)
                raise SourceError(f"{source} 请求异常: {exc}", source=source, retryable=False) from exc

            status = resp.status_code
            if status in self.retry_status or status >= 500:
                last_error = SourceError(f"{source} HTTP {status}", source=source, retryable=True, kind="http")
                self.breaker.record_failure(bkey)
                if attempt == 0 or attempt == self.max_retries:
                    self._log("warning", "[%s] HTTP %s attempt=%d/%d", source, status, attempt + 1, self.max_retries + 1)
                if attempt < self.max_retries:
                    self.sleep(self._backoff(attempt))
                    continue
                raise last_error
            if status != 200:
                self.breaker.record_failure(bkey)
                raise SourceError(f"{source} HTTP {status}", source=source, retryable=False, kind="http")

            try:
                text = resp.content.decode(encoding)
            except (UnicodeDecodeError, LookupError) as exc:
                self.breaker.record_failure(bkey)
                raise ParseError(f"{source} 解码失败({encoding}): {exc}", source=source) from exc
            if parse is None:
                self.breaker.record_success(bkey)
                return text
            try:
                result = parse(text)
            except ParseError as exc:
                self.breaker.record_failure(bkey)
                if retry_parse_error and attempt < self.max_retries:
                    last_error = exc
                    self.sleep(self._backoff(attempt))
                    continue
                raise
            except (ValueError, KeyError, TypeError, IndexError) as exc:
                self.breaker.record_failure(bkey)
                err = ParseError(f"{source} 响应解析失败: {exc}", source=source)
                if retry_parse_error and attempt < self.max_retries:
                    last_error = err
                    self.sleep(self._backoff(attempt))
                    continue
                raise err from exc
            self.breaker.record_success(bkey)
            return result
        raise last_error or SourceError(f"{source} 请求失败", source=source)

