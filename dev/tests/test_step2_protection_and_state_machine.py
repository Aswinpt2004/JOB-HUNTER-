import pytest
import sqlite3
from unittest.mock import MagicMock
from pathlib import Path
from datetime import datetime, timedelta

from jobpilot.core.db import (
    init_db,
    get_connection,
    is_recipient_in_cooldown,
    is_company_in_cooldown_ledger,
    create_or_get_outreach,
    update_outreach_status,
    save_raw_job
)
from jobpilot.core.state_machine import (
    can_transition,
    validate_transition,
    InvalidStateTransitionError
)
from jobpilot.pipeline.dedupe import (
    normalize_company,
    normalize_title,
    normalize_city,
    normalize_apply_url,
    compute_description_hash,
    compute_job_canonical_key,
    normalize_email_address,
    compute_idempotency_key,
    find_duplicate_job,
    ingest_or_dedupe_job,
    filter_and_cap_company_roles,
    are_jobs_duplicate
)
from jobpilot.apply.gmail_drafts import (
    check_imap_draft_exists,
    save_draft_to_gmail
)


@pytest.fixture
def test_db(tmp_path):
    db_file = tmp_path / "test_protection.db"
    init_db(db_file)
    return db_file


# ==========================================================
# 4.1 Tests: Job-Level Deduplication & Normalization
# ==========================================================

def test_normalization_and_synonyms():
    # Company normalization
    assert normalize_company("Acme Technologies Pvt. Ltd.") == "acme"
    assert normalize_company("Google India Private Limited") == "google"
    assert normalize_company("Synbrains Solutions LLC") == "synbrains"

    # Title normalization & synonyms
    assert normalize_title("AI Engineer (Remote) - Bangalore") == "ai engineer"
    assert normalize_title("Artificial Intelligence Engineer") == "ai engineer"
    assert normalize_title("Senior Machine Learning Engineer [Hybrid]") == "senior ml engineer"
    assert normalize_title("Software Development Engineer - Fresher") == "software engineer"

    # Canonical key matching across synonyms and noise
    key1 = compute_job_canonical_key("Acme Technologies Pvt Ltd", "AI Engineer (Remote)", "Bangalore")
    key2 = compute_job_canonical_key("Acme Ltd", "Artificial Intelligence Engineer - Urgent", "Bengaluru")
    assert key1 == key2

    # URL normalization
    clean_url = normalize_apply_url("https://careers.acme.com/jobs/101/?utm_source=linkedin&ref=board&gh_jid=999")
    assert clean_url == "https://careers.acme.com/jobs/101"

    # 1500-char description hash
    d1 = "Python developer needed for computer vision. " * 50
    d2 = "Python  developer   needed for computer vision.\n" * 50
    assert compute_description_hash(d1) == compute_description_hash(d2)


def test_ingest_or_dedupe_job_pipeline(test_db):
    with get_connection(test_db) as conn:
        job_data = {
            "title": "AI/ML Engineer (Remote)",
            "company": "Quantum Robotics Pvt Ltd",
            "location": "Bengaluru",
            "url": "https://jobs.lever.co/quantum/101?utm_campaign=hiring",
            "apply_url": "https://jobs.lever.co/quantum/101?utm_campaign=hiring",
            "description": "Building RT-DETR and ByteTrack drone systems.",
            "recruiter_email": "hr@quantumrobotics.in"
        }

        # First ingestion -> Creates new job
        job_id_1, is_new_1 = ingest_or_dedupe_job(conn, job_data, source="lever", external_id="lev_101")
        assert is_new_1 is True
        assert job_id_1.startswith("job_")

        # Second ingestion with slight variation (source=adzuna, different URL tracking, synonym title)
        job_data_repost = {
            "title": "Artificial Intelligence Engineer - Bangalore",
            "company": "Quantum Robotics Ltd",
            "location": "Bangalore",
            "url": "https://adzuna.in/job/555",
            "apply_url": "https://jobs.lever.co/quantum/101",
            "description": "Building RT-DETR and ByteTrack drone systems.",
            "recruiter_email": "careers@quantumrobotics.in"
        }
        job_id_2, is_new_2 = ingest_or_dedupe_job(conn, job_data_repost, source="adzuna", external_id="adz_555")

        # Must recognize duplicate: return same job_id, is_new=False
        assert is_new_2 is False
        assert job_id_2 == job_id_1

        # Check raw_jobs has 2 immutable entries
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as cnt FROM raw_jobs")
        assert cursor.fetchone()["cnt"] == 2

        # Check job_sources has 2 entries linked to the single job
        cursor.execute("SELECT COUNT(*) as cnt FROM job_sources WHERE job_id = ?", (job_id_1,))
        assert cursor.fetchone()["cnt"] == 2

        # Check jobs table has ONLY 1 canonical row
        cursor.execute("SELECT COUNT(*) as cnt FROM jobs")
        assert cursor.fetchone()["cnt"] == 1


# ==========================================================
# 4.2 Tests: Idempotency Key & Pre-Transaction Dedupe
# ==========================================================

def test_idempotency_key_generation_and_uniqueness(test_db):
    # Normalized email strips +tags
    assert normalize_email_address("aswin.pt+hiring@gmail.com") == "aswin.pt@gmail.com"
    assert normalize_email_address("recruiter@acme.com.png") == "recruiter@acme.com"

    key1 = compute_idempotency_key("hr+talent@acme.ai", company_id=42, job_canonical_key="canon_123")
    key2 = compute_idempotency_key("hr@acme.ai", company_id=42, job_canonical_key="canon_123")
    assert key1 == key2

    # Database insertion idempotency
    outreach_id_1, is_new_1 = create_or_get_outreach(
        job_id="job_test",
        company_id=None,
        contact_email="hr@acme.ai",
        idempotency_key=key1,
        score=82.0,
        status="queued",
        db_path=test_db
    )
    assert is_new_1 is True

    # Same click twice / double click / retry
    outreach_id_2, is_new_2 = create_or_get_outreach(
        job_id="job_test",
        company_id=None,
        contact_email="hr@acme.ai",
        idempotency_key=key1,
        score=82.0,
        status="queued",
        db_path=test_db
    )
    assert is_new_2 is False
    assert outreach_id_2 == outreach_id_1


# ==========================================================
# 4.3 Tests: Recipient-Level Protection
# ==========================================================

def test_recipient_cooldown_and_opt_out(test_db):
    email = "recruiter@innovate.org"

    # Initially not in cooldown
    in_cool, _ = is_recipient_in_cooldown(email, db_path=test_db)
    assert in_cool is False

    # Seed contact_ledger with contact date 5 days ago
    recent_date = (datetime.now() - timedelta(days=5)).isoformat()
    with get_connection(test_db) as conn:
        conn.execute("""
            INSERT INTO contact_ledger (email, domain, last_contacted_at, times_contacted)
            VALUES (?, 'innovate.org', ?, 1)
        """, (email, recent_date))
        conn.commit()

    in_cool, reason = is_recipient_in_cooldown(email, cooldown_days=30, db_path=test_db)
    assert in_cool is True
    assert "cooldown is 30 days" in reason

    # Opted-out contact
    opt_email = "optout@privacy.io"
    with get_connection(test_db) as conn:
        conn.execute("""
            INSERT INTO contact_ledger (email, domain, opted_out)
            VALUES (?, 'privacy.io', 1)
        """, (opt_email,))
        conn.commit()

    in_cool_opt, reason_opt = is_recipient_in_cooldown(opt_email, db_path=test_db)
    assert in_cool_opt is True
    assert "opted out" in reason_opt.lower()


# ==========================================================
# 4.4 Tests: Company-Level Cooldown & Multi-Role Capping
# ==========================================================

def test_company_cooldown_and_role_capping(test_db):
    with get_connection(test_db) as conn:
        conn.execute("INSERT INTO companies (id, name, domain) VALUES (200, 'Apex AI', 'apex.ai')")
        # Set cooldown_until in future
        future_dt = (datetime.now() + timedelta(days=20)).isoformat()
        conn.execute("INSERT INTO company_ledger (company_id, cooldown_until) VALUES (200, ?)", (future_dt,))
        conn.commit()

    in_cool, reason = is_company_in_cooldown_ledger(200, db_path=test_db)
    assert in_cool is True
    assert "cooldown until" in reason.lower()

    # Multi-role capping test
    # 3 roles match Apex AI with scores 78.0, 91.5, 84.0
    candidates = [
        {"id": "j1", "company": "Apex AI", "title": "Data Analyst", "match_score": 78.0},
        {"id": "j2", "company": "Apex AI", "title": "Lead Computer Vision Engineer", "match_score": 91.5},
        {"id": "j3", "company": "Apex AI", "title": "Python Developer", "match_score": 84.0},
        {"id": "j4", "company": "OtherCorp", "title": "ML Engineer", "match_score": 88.0},
    ]

    eligible, capped = filter_and_cap_company_roles(candidates)
    assert len(eligible) == 2  # 1 from Apex AI, 1 from OtherCorp
    assert len(capped) == 2    # the other 2 Apex AI roles capped

    # Winner for Apex AI must be j2 (score 91.5)
    apex_winner = next(c for c in eligible if c["company"] == "Apex AI")
    assert apex_winner["id"] == "j2"
    assert apex_winner["match_score"] == 91.5

    # Capped roles have skip_reason 'skipped_company_cap'
    assert all(c["skip_reason"] == "skipped_company_cap" for c in capped)


# ==========================================================
# 4.5 Tests: Pre-Draft IMAP Header Search
# ==========================================================

def test_imap_header_tagging_and_check():
    mock_mail = MagicMock()
    # Mock IMAP list
    mock_mail.list.return_value = ("OK", [b'(\\Drafts) "/" "[Gmail]/Drafts"'])
    # Mock search finding existing draft
    mock_mail.select.return_value = ("OK", [b"1"])
    mock_mail.search.return_value = ("OK", [b"105"])
    mock_mail.fetch.return_value = ("OK", [
        (b"105 (BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)] {45}", b"Message-ID: <draft_xyz_999@gmail.com>\r\n\r\n")
    ])

    existing_msg_id = check_imap_draft_exists(mock_mail, idempotency_key="idemp_abc_123")
    assert existing_msg_id == "<draft_xyz_999@gmail.com>"


# ==========================================================
# 4.6 Tests: State Machine Transitions
# ==========================================================

def test_state_machine_monotonicity(test_db):
    # Valid forward path: matched -> queued -> drafting -> drafted_gmail -> sent_detected -> replied -> interview
    outreach_id, _ = create_or_get_outreach(
        job_id="job_state",
        company_id=None,
        contact_email="hr@statemachine.io",
        idempotency_key="key_state_mon",
        score=90.0,
        status="matched",
        db_path=test_db
    )

    update_outreach_status(outreach_id, to_status="queued", db_path=test_db)
    update_outreach_status(outreach_id, to_status="drafting", db_path=test_db)
    update_outreach_status(outreach_id, to_status="drafted_gmail", gmail_message_id="<msg_001@gmail.com>", db_path=test_db)
    update_outreach_status(outreach_id, to_status="sent_detected", db_path=test_db)
    update_outreach_status(outreach_id, to_status="replied", db_path=test_db)
    update_outreach_status(outreach_id, to_status="interview", db_path=test_db)

    with get_connection(test_db) as conn:
        row = conn.execute("SELECT status, gmail_message_id, sent_at, replied_at FROM outreach WHERE id = ?", (outreach_id,)).fetchone()
        assert row["status"] == "interview"
        assert row["gmail_message_id"] == "<msg_001@gmail.com>"
        assert row["sent_at"] is not None
        assert row["replied_at"] is not None

    # Idempotent no-op (interview -> interview) is allowed
    update_outreach_status(outreach_id, to_status="interview", db_path=test_db)

    # Illegal backward transition (interview -> drafting) must fail hard
    with pytest.raises(InvalidStateTransitionError):
        update_outreach_status(outreach_id, to_status="drafting", db_path=test_db)

    # Illegal backward transition (interview -> queued) must fail hard
    with pytest.raises(InvalidStateTransitionError):
        update_outreach_status(outreach_id, to_status="queued", db_path=test_db)


def test_state_machine_terminal_skipped_states(test_db):
    outreach_id, _ = create_or_get_outreach(
        job_id="job_skip",
        company_id=None,
        contact_email="hr@skip.io",
        idempotency_key="key_skip_term",
        score=65.0,
        status="matched",
        db_path=test_db
    )

    # matched -> skipped_low_score is valid
    update_outreach_status(outreach_id, to_status="skipped_low_score", db_path=test_db)

    # Once skipped, it is terminal and cannot transition to drafted or queued
    with pytest.raises(InvalidStateTransitionError):
        update_outreach_status(outreach_id, to_status="drafted_gmail", db_path=test_db)

