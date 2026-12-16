"""API protection: per-caller limits (one bucket per endpoint group, shared by all instances through the
database) and an audit trail of requests. Answers cost model tokens, so they get their own, lower limit."""

import hashlib
from dataclasses import dataclass

from kb.application.ports import AuditLog, RateLimiter


class RateLimited(Exception):  # noqa: N818 - the name reads as the HTTP status it becomes (429)
    def __init__(self, retry_after: float) -> None:
        super().__init__(f"rate limit exceeded, retry in {retry_after:.0f} s")
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class Limits:
    """Requests per minute per caller and group; 0 = unlimited."""

    read_per_minute: int = 120
    answer_per_minute: int = 20
    write_per_minute: int = 60

    def per_minute(self, group: str) -> int:
        return {"read": self.read_per_minute, "answer": self.answer_per_minute}.get(group, self.write_per_minute)


class ApiGuard:
    def __init__(self, limiter: RateLimiter, audit: AuditLog, limits: Limits, *, store_queries: bool = False) -> None:
        self._limiter = limiter
        self._audit = audit
        self._limits = limits
        self._store_queries = store_queries

    def admit(self, subject: str, group: str) -> None:
        """Raise RateLimited when `subject` used up its requests of `group` (read, answer, write)."""
        per_minute = self._limits.per_minute(group)
        if per_minute <= 0:
            return
        wait = self._limiter.acquire(subject, group, per_minute, per_minute / 60)
        if wait > 0:
            raise RateLimited(wait)

    def audit(self, subject: str, action: str, target: str = "", query: str | None = None) -> None:
        """Who did what; queries are kept as a hash (to spot repeats) unless storing their text is enabled."""
        digest = hashlib.sha256(query.encode()).hexdigest()[:16] if query is not None else None
        self._audit.record(subject, action, target, digest, query if self._store_queries else None)
