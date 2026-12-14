"""
Gemini Daily Budget Governor.
Manages daily LLM quotas, token budgets, and audit tracking:
  - Pacific midnight reset (00:00 US/Pacific timezone alignment)
  - Pre-flight estimation with safety reserve buffer
  - Pacing enforcement strictly within free-tier RPM limits (< 15 RPM)
  - Atomic persistence to SQLite tables: llm_budget and llm_calls
  - Graceful degradation: rules-first cascade when quota is exhausted
"""

import time
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, Any, Tuple
from pathlib import Path
import sqlite3

try:
    from zoneinfo import ZoneInfo
except ImportError:
    # Python 3.8 fallback
    ZoneInfo = None

from jobpilot.core.config import settings
from jobpilot.core.db import get_connection

logger = logging.getLogger("jobpilot.budget")


class BudgetExceededError(RuntimeError):
    """Raised when an LLM operation would exceed daily budget ceilings."""
    pass


class GeminiKeyRotator:
    """
    Manages multiple Google Gemini API keys with automatic failover and rotation
    when a key reaches its 429 quota limit or exhausts its budget.
    """

    def __init__(self):
        self._current_index = 0

    @property
    def keys(self) -> list[str]:
        return settings.gemini_api_keys

    def get_current_key(self) -> str:
        k_list = self.keys
        if not k_list:
            raise RuntimeError("No valid GEMINI_API_KEY configured in .env. Please configure at least one valid Gemini API key.")
        idx = self._current_index % len(k_list)
        return k_list[idx]

    def rotate_key(self, reason: str = "quota_exhausted") -> str:
        k_list = self.keys
        if not k_list:
            raise RuntimeError("No valid GEMINI_API_KEY configured in .env.")
        old_idx = self._current_index % len(k_list)
        self._current_index = (self._current_index + 1) % len(k_list)
        new_idx = self._current_index
        new_key = k_list[new_idx]
        logger.warning(
            "Rotating Gemini API Key: switching from Key #%d (%s) to Key #%d (%s) [total keys: %d] due to: %s",
            old_idx + 1, self.mask_key(k_list[old_idx]),
            new_idx + 1, self.mask_key(new_key),
            len(k_list), reason
        )
        return new_key

    def mask_key(self, key_str: str) -> str:
        if len(key_str) > 10:
            return key_str[:6] + "..." + key_str[-4:]
        return "***"


key_rotator = GeminiKeyRotator()


def get_pacific_today() -> str:
    """
    Returns the current date formatted as YYYY-MM-DD in US Pacific Time (America/Los_Angeles).
    Google Gemini API free tier quotas reset at 00:00 Pacific Time.
    """
    if ZoneInfo is not None:
        try:
            pt_zone = ZoneInfo("America/Los_Angeles")
            return datetime.now(pt_zone).strftime("%Y-%m-%d")
        except Exception:
            pass

    # Fallback: Approximate Pacific Time as UTC-8
    utc_now = datetime.now(timezone.utc)
    pacific_approx = utc_now - timedelta(hours=8)
    return pacific_approx.strftime("%Y-%m-%d")


class GeminiBudgetGovernor:
    """
    Central Governor for Gemini LLM calls.
    Prevents free-tier 429 quota exhaustion and tracks daily spend per model.
    """

    def __init__(
        self,
        max_requests_per_day: Optional[int] = None,
        max_tokens_per_day: Optional[int] = None,
        reserve_tokens: Optional[int] = None,
        min_seconds_between_calls: Optional[float] = None
    ):
        self._custom_max_requests = max_requests_per_day
        self._custom_max_tokens = max_tokens_per_day
        self._custom_reserve_tokens = reserve_tokens
        self._custom_min_seconds = min_seconds_between_calls
        self._last_call_time = 0.0

    @property
    def max_requests_per_day(self) -> int:
        if self._custom_max_requests is not None:
            return self._custom_max_requests
        return getattr(settings, "llm_max_requests_per_day", 1200)

    @property
    def max_tokens_per_day(self) -> int:
        if self._custom_max_tokens is not None:
            return self._custom_max_tokens
        return getattr(settings, "llm_max_tokens_per_day", 800000)

    @property
    def reserve_tokens(self) -> int:
        if self._custom_reserve_tokens is not None:
            return self._custom_reserve_tokens
        return getattr(settings, "llm_reserve_tokens", 50000)

    @property
    def min_seconds_between_calls(self) -> float:
        if self._custom_min_seconds is not None:
            return self._custom_min_seconds
        return getattr(settings, "llm_min_seconds_between_calls", 4.0)

    def pace_call(self):
        """Enforces minimum pause between live API calls to guarantee <= 15 RPM."""
        elapsed = time.time() - self._last_call_time
        if elapsed < self.min_seconds_between_calls:
            sleep_needed = self.min_seconds_between_calls - elapsed
            logger.debug("Pacing governor: sleeping %.2fs for rate limit...", sleep_needed)
            time.sleep(sleep_needed)
        self._last_call_time = time.time()

    def get_budget_stats(
        self,
        model: str,
        day: Optional[str] = None,
        db_path: Optional[Path] = None
    ) -> Dict[str, Any]:
        """Fetches cumulative daily usage for given model on Pacific day."""
        pacific_day = day or get_pacific_today()
        with get_connection(db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT day, model, requests, prompt_tokens, completion_tokens, cache_hits, blocked_calls
                FROM llm_budget
                WHERE day = ? AND model = ?
            """, (pacific_day, model))
            row = cursor.fetchone()

        if row:
            requests = int(row["requests"] or 0)
            p_tokens = int(row["prompt_tokens"] or 0)
            c_tokens = int(row["completion_tokens"] or 0)
            cache_hits = int(row["cache_hits"] or 0)
            blocked = int(row["blocked_calls"] or 0)
        else:
            requests = 0
            p_tokens = 0
            c_tokens = 0
            cache_hits = 0
            blocked = 0

        total_tokens = p_tokens + c_tokens
        rem_requests = max(0, self.max_requests_per_day - requests)
        rem_tokens = max(0, self.max_tokens_per_day - total_tokens - self.reserve_tokens)

        return {
            "day": pacific_day,
            "model": model,
            "requests": requests,
            "prompt_tokens": p_tokens,
            "completion_tokens": c_tokens,
            "total_tokens": total_tokens,
            "cache_hits": cache_hits,
            "blocked_calls": blocked,
            "max_requests": self.max_requests_per_day,
            "max_tokens": self.max_tokens_per_day,
            "reserve_tokens": self.reserve_tokens,
            "remaining_requests": rem_requests,
            "remaining_tokens": rem_tokens
        }

    def check_preflight(
        self,
        model: str,
        estimated_prompt_tokens: int = 500,
        estimated_completion_tokens: int = 500,
        db_path: Optional[Path] = None
    ) -> Tuple[bool, Optional[str]]:
        """
        Pre-flight check:
        Estimates upcoming token & request cost before invoking Gemini.
        Returns (can_proceed, rejection_reason).
        If rejected, increments blocked_calls in llm_budget.
        """
        pacific_day = get_pacific_today()
        stats = self.get_budget_stats(model, day=pacific_day, db_path=db_path)

        # 1. Request quota check
        if stats["requests"] + 1 > self.max_requests_per_day:
            reason = (
                f"Daily request limit reached: {stats['requests']}/{self.max_requests_per_day} "
                f"for model {model} on Pacific day {pacific_day}."
            )
            self._record_blocked_call(model, pacific_day, db_path)
            return False, reason

        # 2. Token quota check with reserve safety buffer
        estimated_spend = estimated_prompt_tokens + estimated_completion_tokens
        projected_tokens = stats["total_tokens"] + estimated_spend + self.reserve_tokens
        if projected_tokens > self.max_tokens_per_day:
            reason = (
                f"Daily token ceiling exceeded: projected {projected_tokens} tokens "
                f"(current {stats['total_tokens']} + est {estimated_spend} + reserve {self.reserve_tokens}) "
                f"> ceiling {self.max_tokens_per_day} for model {model}."
            )
            self._record_blocked_call(model, pacific_day, db_path)
            return False, reason

        return True, None

    def _record_blocked_call(self, model: str, day: str, db_path: Optional[Path] = None):
        """Atomically increments blocked_calls counter in llm_budget."""
        try:
            with get_connection(db_path) as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    INSERT INTO llm_budget (day, model, requests, prompt_tokens, completion_tokens, cache_hits, blocked_calls)
                    VALUES (?, ?, 0, 0, 0, 0, 1)
                    ON CONFLICT(day, model) DO UPDATE SET
                        blocked_calls = llm_budget.blocked_calls + 1
                """, (day, model))
                conn.commit()
        except Exception as e:
            logger.error("Failed recording blocked call: %s", e)

    def record_spend(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        run_id: Optional[int] = None,
        outreach_id: Optional[int] = None,
        stage: str = "generate",
        cached: bool = False,
        db_path: Optional[Path] = None
    ):
        """
        Atomically records an LLM invocation in both:
        1. llm_budget: cumulative daily tallies
        2. llm_calls: granular audit trail per call
        """
        pacific_day = get_pacific_today()
        total_tokens = prompt_tokens + completion_tokens

        with get_connection(db_path) as conn:
            cursor = conn.cursor()

            # 1. Update cumulative budget
            if cached:
                cursor.execute("""
                    INSERT INTO llm_budget (day, model, requests, prompt_tokens, completion_tokens, cache_hits, blocked_calls)
                    VALUES (?, ?, 0, 0, 0, 1, 0)
                    ON CONFLICT(day, model) DO UPDATE SET
                        cache_hits = llm_budget.cache_hits + 1
                """, (pacific_day, model))
            else:
                cursor.execute("""
                    INSERT INTO llm_budget (day, model, requests, prompt_tokens, completion_tokens, cache_hits, blocked_calls)
                    VALUES (?, ?, 1, ?, ?, 0, 0)
                    ON CONFLICT(day, model) DO UPDATE SET
                        requests = llm_budget.requests + 1,
                        prompt_tokens = llm_budget.prompt_tokens + excluded.prompt_tokens,
                        completion_tokens = llm_budget.completion_tokens + excluded.completion_tokens
                """, (pacific_day, model, prompt_tokens, completion_tokens))

            # 2. Append audit trail in llm_calls
            cursor.execute("""
                INSERT INTO llm_calls (run_id, outreach_id, stage, model, tokens, cached, at)
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """, (run_id, outreach_id, stage, model, total_tokens, 1 if cached else 0))

            conn.commit()


# Global Singleton Governor instance
budget_governor = GeminiBudgetGovernor()

