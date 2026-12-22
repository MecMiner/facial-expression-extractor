"""Proteção in-memory contra DoS, flood de uploads e força bruta em X-API-Key."""

from __future__ import annotations

import threading
import time
from collections import deque


class InMemoryRateLimiter:
    """Rate limiter por janela deslizante com bloqueio temporário para falhas de autenticação."""

    MAX_TRACKED_KEYS = 10_000

    def __init__(
        self,
        *,
        window_seconds: int = 60,
        auth_fail_threshold: int = 15,
        auth_ban_seconds: int = 300,
    ) -> None:
        self.window_seconds = max(1, window_seconds)
        self.auth_fail_threshold = max(3, auth_fail_threshold)
        self.auth_ban_seconds = max(30, auth_ban_seconds)
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}
        self._auth_failures: dict[str, deque[float]] = {}
        self._banned_until: dict[str, float] = {}

    def _evict_if_needed(self, store: dict[str, deque[float]], now: float, window: int) -> None:
        if len(store) < self.MAX_TRACKED_KEYS:
            return
        stale_keys = [
            k for k, dq in store.items() if not dq or (now - dq[-1]) > window
        ]
        for k in stale_keys:
            store.pop(k, None)
        if len(store) >= self.MAX_TRACKED_KEYS:
            # Remove os mais antigos como proteção contra exaustão de memória
            for k in list(store.keys())[: len(store) // 4]:
                store.pop(k, None)

    def is_banned(self, ip: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            until = self._banned_until.get(ip)
            if until is None:
                return False, 0
            if now >= until:
                self._banned_until.pop(ip, None)
                return False, 0
            return True, max(1, int(until - now))

    def record_auth_failure(self, ip: str) -> tuple[bool, int]:
        """Registra falha de X-API-Key; bloqueia IP temporariamente ao atingir o limite."""
        now = time.monotonic()
        fail_window = self.auth_ban_seconds
        with self._lock:
            self._evict_if_needed(self._auth_failures, now, fail_window)
            dq = self._auth_failures.setdefault(ip, deque())
            cutoff = now - fail_window
            while dq and dq[0] < cutoff:
                dq.popleft()
            dq.append(now)

            if len(dq) >= self.auth_fail_threshold:
                self._banned_until[ip] = now + self.auth_ban_seconds
                dq.clear()
                return True, self.auth_ban_seconds
            return False, 0

    def reset_auth_failures(self, ip: str) -> None:
        with self._lock:
            self._auth_failures.pop(ip, None)

    def allow_request(self, bucket_key: str, max_requests: int) -> tuple[bool, int]:
        """Retorna (permitido, retry_after_seconds)."""
        if max_requests <= 0:
            return True, 0

        now = time.monotonic()
        with self._lock:
            self._evict_if_needed(self._hits, now, self.window_seconds)
            dq = self._hits.setdefault(bucket_key, deque())
            cutoff = now - self.window_seconds
            while dq and dq[0] < cutoff:
                dq.popleft()

            if len(dq) >= max_requests:
                retry_after = max(1, int(self.window_seconds - (now - dq[0])))
                return False, retry_after

            dq.append(now)
            return True, 0
