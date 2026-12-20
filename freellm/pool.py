"""
pool.py - the brain: which slot to use next, and what to do when one fails.

Failure rules (what the router learns from a provider's answer):
    429  too many requests      -> cool down (Retry-After if given; 30 min if it says "per day"; else 60 s)
    5xx / timeout / network     -> short cool down (30 s)
    401 / 403  bad key          -> switch the slot off for this session
    404  model not found        -> switch the slot off (the model name is probably outdated)
    400 / 422 / 413             -> just try the next slot for this request (no cool down)
Our own limits (optional, from providers.yaml): rpm (requests per minute) and daily_tokens.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone

from .config import Slot

DAILY_RE = re.compile(r"per day|daily|tokens per day|\bTPD\b|\bRPD\b|exceeded your current quota|free tier", re.I)
RETRY_RE = re.compile(r"retry(?:Delay|[_ -]?after)\W{0,4}(\d+(?:\.\d+)?)\s*s?", re.I)


def parse_retry_after(headers, body_text: str) -> float | None:
    ra = headers.get("Retry-After") if headers else None
    if ra:
        try:
            return float(ra)
        except ValueError:
            pass
    m = RETRY_RE.search(body_text or "")
    return float(m.group(1)) if m else None


class Pool:
    def __init__(self, slots: list[Slot], settings: dict, clock=time.time) -> None:
        self.slots, self.settings, self.now = slots, settings, clock
        self.lock = threading.Lock()

    # ---- availability
    def _today(self) -> str:
        return datetime.fromtimestamp(self.now(), tz=timezone.utc).strftime("%Y-%m-%d")

    def _refresh(self, s: Slot) -> None:
        if s.day != self._today():
            s.day, s.tokens_today = self._today(), 0
        s.sent = [t for t in s.sent if self.now() - t < 60]

    def reason_unavailable(self, s: Slot) -> str:
        self._refresh(s)
        if s.disabled:
            return f"off: {s.disabled}"
        if s.cooldown_until > self.now():
            return f"cooling down {int(s.cooldown_until - self.now())}s"
        if s.rpm and len(s.sent) >= s.rpm:
            return "own rpm limit"
        if s.daily_tokens and s.tokens_today >= s.daily_tokens:
            return "own daily token budget used"
        return ""

    def candidates(self, requested: str = "auto") -> list[Slot]:
        """Slots that may be tried now, best first. A specific model name moves its slots to the front."""
        with self.lock:
            ready = [s for s in self.slots if not self.reason_unavailable(s)]
        if requested and requested != "auto":
            first = [s for s in ready if requested in (s.name, s.model)]
            ready = first + [s for s in ready if s not in first]
        return ready

    def seconds_until_any_ready(self) -> int:
        with self.lock:
            waits = [max(0, s.cooldown_until - self.now()) for s in self.slots if not s.disabled]
        return int(min(waits)) + 1 if waits else 0

    # ---- results
    def started(self, s: Slot) -> None:
        with self.lock:
            s.sent.append(self.now())

    def success(self, s: Slot, tokens: int) -> None:
        with self.lock:
            self._refresh(s)
            s.ok += 1
            s.tokens_today += max(0, tokens)
            s.last_error = ""

    def failure(self, s: Slot, status: int, body: str = "", headers=None) -> str:
        """Record a failed attempt; returns a short note for the log."""
        with self.lock:
            s.failed += 1
            snippet = (body or "").strip().replace("\n", " ")[:160]
            s.last_error = f"HTTP {status} {snippet}"
            st = self.settings
            if status == 429:
                ra = parse_retry_after(headers, body)
                daily = bool(DAILY_RE.search(body or ""))
                secs = ra if ra is not None else float(st["default_cooldown_seconds"])
                if daily and (ra is None or ra > 600):
                    secs = max(secs, st["daily_cooldown_minutes"] * 60)
                s.cooldown_until = self.now() + secs
                return f"rate limited, resting {int(secs)}s" + (" (daily quota)" if daily else "")
            if status in (401, 403):
                s.disabled = f"HTTP {status} - check this API key"
                return "key rejected, switched off"
            if status == 404:
                s.disabled = "model not found - fix the name in providers.yaml"
                return "model not found, switched off"
            if status in (400, 413, 422):
                return "provider rejected the request, trying the next one"
            s.cooldown_until = self.now() + st["server_error_cooldown_seconds"]
            return f"provider error, resting {st['server_error_cooldown_seconds']}s"

    def status_rows(self) -> list[dict]:
        with self.lock:
            rows = []
            for s in self.slots:
                why = self.reason_unavailable(s)
                rows.append({"slot": s.name, "key": s.key_hint, "state": why or "ready", "ok": s.ok,
                             "failed": s.failed, "tokens_today": s.tokens_today, "last_error": s.last_error})
            return rows
