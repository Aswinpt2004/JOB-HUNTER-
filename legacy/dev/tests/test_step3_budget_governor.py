import pytest
import sqlite3
import time
from pathlib import Path
from unittest.mock import patch, MagicMock

from jobpilot.core.db import init_db, get_connection
from jobpilot.core.budget import (
    GeminiBudgetGovernor,
    BudgetExceededError,
    get_pacific_today
)
from jobpilot.core.llm import generate


@pytest.fixture
def test_db(tmp_path):
    db_file = tmp_path / "test_budget.db"
    init_db(db_file)
    return db_file


def test_pacific_time_reset():
    today_pt = get_pacific_today()
    assert len(today_pt) == 10
    assert today_pt.count("-") == 2
    year, month, day = today_pt.split("-")
    assert int(year) >= 2026
    assert 1 <= int(month) <= 12
    assert 1 <= int(day) <= 31


def test_budget_governor_tracking_and_audit(test_db):
    gov = GeminiBudgetGovernor(
        max_requests_per_day=10,
        max_tokens_per_day=5000,
        reserve_tokens=500,
        min_seconds_between_calls=0.01
    )

    model = "gemini-2.0-flash"

    # 1. Initial state
    stats = gov.get_budget_stats(model, db_path=test_db)
    assert stats["requests"] == 0
    assert stats["total_tokens"] == 0
    assert stats["remaining_requests"] == 10
    assert stats["blocked_calls"] == 0

    # 2. Record live spend
    gov.record_spend(
        model=model,
        prompt_tokens=400,
        completion_tokens=200,
        run_id=1,
        outreach_id=10,
        stage="drafting",
        cached=False,
        db_path=test_db
    )

    stats = gov.get_budget_stats(model, db_path=test_db)
    assert stats["requests"] == 1
    assert stats["prompt_tokens"] == 400
    assert stats["completion_tokens"] == 200
    assert stats["total_tokens"] == 600
    assert stats["remaining_requests"] == 9

    # Check audit trail in llm_calls
    with get_connection(test_db) as conn:
        c = conn.cursor()
        c.execute("SELECT run_id, outreach_id, stage, model, tokens, cached FROM llm_calls")
        call_rows = c.fetchall()
        assert len(call_rows) == 1
        assert call_rows[0]["run_id"] == 1
        assert call_rows[0]["outreach_id"] == 10
        assert call_rows[0]["stage"] == "drafting"
        assert call_rows[0]["tokens"] == 600
        assert call_rows[0]["cached"] == 0

    # 3. Record cache hit
    gov.record_spend(
        model=model,
        prompt_tokens=0,
        completion_tokens=0,
        run_id=1,
        outreach_id=11,
        stage="drafting",
        cached=True,
        db_path=test_db
    )

    stats = gov.get_budget_stats(model, db_path=test_db)
    assert stats["cache_hits"] == 1
    assert stats["requests"] == 1  # Cache hits do NOT increment requests count


def test_budget_governor_preflight_blocks_excess(test_db):
    gov = GeminiBudgetGovernor(
        max_requests_per_day=2,
        max_tokens_per_day=2000,
        reserve_tokens=500,
        min_seconds_between_calls=0.01
    )

    model = "gemini-2.0-flash"

    # Call 1: Pre-flight should pass
    ok1, reason1 = gov.check_preflight(model, estimated_prompt_tokens=300, estimated_completion_tokens=200, db_path=test_db)
    assert ok1 is True
    assert reason1 is None

    # Record Call 1 spend
    gov.record_spend(model=model, prompt_tokens=300, completion_tokens=200, db_path=test_db)

    # Call 2: Pre-flight should pass
    ok2, reason2 = gov.check_preflight(model, estimated_prompt_tokens=300, estimated_completion_tokens=200, db_path=test_db)
    assert ok2 is True

    # Record Call 2 spend
    gov.record_spend(model=model, prompt_tokens=300, completion_tokens=200, db_path=test_db)

    # Call 3: Request quota exceeded (2/2) -> Should be blocked
    ok3, reason3 = gov.check_preflight(model, estimated_prompt_tokens=100, estimated_completion_tokens=100, db_path=test_db)
    assert ok3 is False
    assert "Daily request limit reached" in reason3

    # Check blocked_calls counter incremented in llm_budget
    stats = gov.get_budget_stats(model, db_path=test_db)
    assert stats["blocked_calls"] == 1


def test_budget_governor_token_reserve_buffer(test_db):
    # Total cap: 1,000 tokens, Reserve: 300 tokens, Usable: 700 tokens
    gov = GeminiBudgetGovernor(
        max_requests_per_day=100,
        max_tokens_per_day=1000,
        reserve_tokens=300,
        min_seconds_between_calls=0.01
    )

    model = "gemini-2.0-flash"

    # Spent: 600 tokens
    gov.record_spend(model=model, prompt_tokens=400, completion_tokens=200, db_path=test_db)

    # Request of 200 tokens:
    # 600 (spent) + 200 (est) + 300 (reserve) = 1100 > 1000 cap -> Blocked!
    ok, reason = gov.check_preflight(model, estimated_prompt_tokens=100, estimated_completion_tokens=100, db_path=test_db)
    assert ok is False
    assert "Daily token ceiling exceeded" in reason

    stats = gov.get_budget_stats(model, db_path=test_db)
    assert stats["blocked_calls"] == 1


def test_governor_pacing():
    gov = GeminiBudgetGovernor(
        max_requests_per_day=100,
        max_tokens_per_day=1000,
        reserve_tokens=100,
        min_seconds_between_calls=0.05
    )

    start = time.time()
    gov.pace_call()
    gov.pace_call()
    elapsed = time.time() - start
    assert elapsed >= 0.04


def test_gemini_key_rotator():
    from jobpilot.core.budget import GeminiKeyRotator

    rotator = GeminiKeyRotator()
    with patch.object(GeminiKeyRotator, "keys", ["KEY_A", "KEY_B"]):
        # Initial key
        assert rotator.get_current_key() == "KEY_A"
        # Rotate on quota exhaustion
        next_key = rotator.rotate_key(reason="quota limit 429")
        assert next_key == "KEY_B"
        assert rotator.get_current_key() == "KEY_B"
        # Rotate wraps around
        next_key_wrap = rotator.rotate_key(reason="quota limit 429")
        assert next_key_wrap == "KEY_A"
        assert rotator.get_current_key() == "KEY_A"


def test_gemini_key_rotator_mask():
    from jobpilot.core.budget import GeminiKeyRotator
    rotator = GeminiKeyRotator()
    masked = rotator.mask_key("TEST_KEY_1234567890_DUMMY_ABCD")
    assert masked.startswith("TEST_K")
    assert masked.endswith("ABCD")
    assert "..." in masked


