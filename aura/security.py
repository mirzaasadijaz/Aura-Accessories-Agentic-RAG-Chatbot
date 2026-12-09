"""Rate limiting, token budgeting, session registry and client identification.

All state here is in-process memory. That is fine for a single Uvicorn worker
(the default in this project). Running several workers or replicas needs a
shared store such as Redis for rate limits, sessions and the token budget.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from fastapi import Request

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class RateLimiter:
    """Sliding-window limiter: at most ``limit`` events per ``window`` seconds per key."""

    def __init__(self, limit: int, window_seconds: float, clock: Callable[[], float] = time.monotonic):
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> tuple[bool, int]:
        """Record an attempt. Returns (allowed, retry_after_seconds)."""
        if self.limit <= 0:
            return True, 0
        now = self.clock()
        with self._lock:
            events = self._events.setdefault(key, deque())
            while events and now - events[0] >= self.window:
                events.popleft()
            if len(events) >= self.limit:
                retry = int(self.window - (now - events[0])) + 1
                return False, max(retry, 1)
            events.append(now)
            if len(self._events) > 10_000:
                self._prune(now)
            return True, 0

    def _prune(self, now: float) -> None:
        for key in [k for k, ev in self._events.items() if not ev or now - ev[-1] >= self.window]:
            del self._events[key]


class TokenBudget:
    """Daily LLM token ceiling. When exceeded, the service answers in deterministic offline mode."""

    def __init__(self, daily_limit: int):
        self.daily_limit = daily_limit
        self._day = date.today()
        self.used = 0
        self._lock = threading.Lock()

    def _roll(self) -> None:
        today = date.today()
        if today != self._day:
            self._day, self.used = today, 0

    def exceeded(self) -> bool:
        with self._lock:
            self._roll()
            return self.daily_limit > 0 and self.used >= self.daily_limit

    def add(self, tokens: int) -> None:
        with self._lock:
            self._roll()
            self.used += max(0, int(tokens))


@dataclass
class Session:
    session_id: str
    thread_id: str
    created: float
    last_seen: float
    last_product_ids: list[str] = field(default_factory=list)
    transcript: deque = field(default_factory=lambda: deque(maxlen=12))


class SessionStore:
    """Maps public session IDs to private conversation threads and expires idle sessions.

    The transcript kept here is short, in memory only, and is used solely for
    the hand-off summary that the customer reviews before anything is sent.
    """

    def __init__(self, ttl_seconds: float, clock: Callable[[], float] = time.time, on_expire=None):
        self.ttl = ttl_seconds
        self.clock = clock
        self.on_expire = on_expire
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    @staticmethod
    def new_session_id() -> str:
        return secrets.token_urlsafe(18)

    @staticmethod
    def valid_id(session_id: str | None) -> bool:
        return bool(session_id) and bool(SESSION_ID_RE.match(session_id))

    def get_or_create(self, session_id: str) -> Session:
        now = self.clock()
        with self._lock:
            self._sweep(now)
            session = self._sessions.get(session_id)
            if session is None:
                session = Session(session_id, self._thread_id(session_id), now, now)
                self._sessions[session_id] = session
            session.last_seen = now
        return session

    def peek(self, session_id: str) -> Session | None:
        with self._lock:
            session = self._sessions.get(session_id)
            if session and self.clock() - session.last_seen > self.ttl:
                return None
            return session

    def reset(self, session_id: str) -> None:
        with self._lock:
            session = self._sessions.pop(session_id, None)
        if session and self.on_expire:
            self.on_expire(session.thread_id)

    def rotate_thread(self, session_id: str) -> None:
        """Start a fresh conversation thread, e.g. after a failed agent run left partial state."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session:
                old = session.thread_id
                session.thread_id = self._thread_id(session_id)
            else:
                old = None
        if old and self.on_expire:
            self.on_expire(old)

    def __len__(self) -> int:
        return len(self._sessions)

    @staticmethod
    def _thread_id(session_id: str) -> str:
        # Unguessable server-side thread ID: knowing a session ID never exposes another thread.
        return f"{session_id}:{secrets.token_hex(6)}"

    def _sweep(self, now: float) -> None:
        expired = [s for s in self._sessions.values() if now - s.last_seen > self.ttl]
        for session in expired:
            del self._sessions[session.session_id]
            if self.on_expire:
                try:
                    self.on_expire(session.thread_id)
                except Exception:  # pragma: no cover - cleanup is best effort
                    pass


def client_ip(request: Request, trust_proxy_headers: bool) -> str:
    if trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
    return request.client.host if request.client else "unknown"
