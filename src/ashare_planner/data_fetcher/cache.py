"""本地 TTL 缓存：内存字典 + JSON 磁盘落盘，避免盘中重复拉取（第二步实现）。

用法：
    cache.get(key, ttl, allow_stale=False, stale_max_age=86400) -> CacheEntry | None
    cache.set(key, payload)
CacheEntry: payload, created_at, age, stale(bool)
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class CacheEntry:
    payload: Any
    created_at: float
    age: float
    stale: bool = False


class LocalCache:
    def __init__(self, cfg: dict[str, Any], base_dir: str | Path, *, clock=time.time, logger: Any = None):
        self.enabled = bool(cfg.get("enabled", True))
        self.stale_if_error = bool(cfg.get("stale_if_error", True))
        self.stale_max_age = float(cfg.get("stale_max_age_seconds", 86400))
        self.ttl = {k: float(v) for k, v in (cfg.get("ttl_seconds") or {}).items()}
        self.dir = Path(base_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._lock = threading.RLock()
        self._mem: dict[str, CacheEntry] = {}
        self.logger = logger
        self.hits = 0
        self.misses = 0

    def ttl_for(self, kind: str) -> float:
        return self.ttl.get(kind, 0.0)

    def _path(self, key: str) -> Path:
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
        return self.dir / f"{digest}.json"

    def _read_disk(self, key: str) -> CacheEntry | None:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if raw.get("key") != key:
                return None
            created = float(raw["created_at"])
            return CacheEntry(raw["payload"], created, max(0.0, self._clock() - created), False)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def get(self, key: str, kind: str, *, allow_stale: bool = False) -> CacheEntry | None:
        if not self.enabled:
            return None
        ttl = self.ttl_for(kind)
        if ttl <= 0:
            return None
        with self._lock:
            entry = self._mem.get(key)
            if entry is None:
                entry = self._read_disk(key)
                if entry is not None:
                    self._mem[key] = entry
            if entry is None:
                self.misses += 1
                return None
            age = max(0.0, self._clock() - entry.created_at)
            if age <= ttl:
                self.hits += 1
                return CacheEntry(entry.payload, entry.created_at, age, False)
            if allow_stale and self.stale_if_error and age <= self.stale_max_age:
                self.hits += 1
                return CacheEntry(entry.payload, entry.created_at, age, True)
            self.misses += 1
            return None

    def set(self, key: str, payload: Any) -> None:
        if not self.enabled:
            return
        now = self._clock()
        entry = CacheEntry(payload, now, 0.0, False)
        with self._lock:
            self._mem[key] = entry
            try:
                # 目录可能被外部清理（如用户删除 data 目录），写入前确保存在
                self.dir.mkdir(parents=True, exist_ok=True)
                tmp = self._path(key).with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps({"key": key, "created_at": now, "payload": payload}, ensure_ascii=False,
                                          default=lambda o: o.item() if hasattr(o, "item") else str(o)), encoding="utf-8")
                tmp.replace(self._path(key))
            except (OSError, TypeError, ValueError) as exc:
                if self.logger is not None:
                    self.logger.warning("缓存写入失败 key=%s: %s", key, exc)

    def clear(self) -> None:
        with self._lock:
            self._mem.clear()
            for path in self.dir.glob("*.json"):
                try:
                    path.unlink()
                except OSError:
                    pass
