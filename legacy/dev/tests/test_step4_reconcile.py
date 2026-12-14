import pytest
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

from jobpilot.core.db import (
    init_db,
    get_connection,
    create_or_get_outreach,
    is_recipient_in_cooldown,
    is_company_in_cooldown_ledger
)
from jobpilot.apply.reconcile import (
    find_folder_by_attribute,
    get_sent_folder,
    get_drafts_folder,
    search_message_in_folder,
    check_for_inbound_reply,
    check_for_bounce,
    reconcile_gmail_status
)


@pytest.fixture
def test_db(tmp_path):
    db_file = tmp_path / "test_reconcile.db"
    init_db(db_file)
    with get_connection(db_file) as conn:
        conn.execute("INSERT INTO companies (id, name, domain) VALUES (500, 'RoboTech AI', 'robotech.ai')")
        conn.commit()
    return db_file


def test_find_folder_by_attribute():
    mock_mail = MagicMock()
    mock_mail.list.return_value = (
        "OK",
        [
            b'(\\HasNoChildren \\Drafts) "/" "[Gmail]/Drafts"',
            b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"',
            b'(\\HasNoChildren) "/" "INBOX"'
        ]
    )

    drafts = get_drafts_folder(mock_mail)
    assert drafts == '"[Gmail]/Drafts"'

    sent = get_sent_folder(mock_mail)
    assert sent == '"[Gmail]/Sent Mail"'


def test_reconcile_draft_to_sent_detected(test_db):
    # 1. Create drafted outreach
    outreach_id, _ = create_or_get_outreach(
        job_id="job_recon_1",
        company_id=500,
        contact_email="hr@robotech.ai",
        idempotency_key="idemp_recon_sent",
        score=88.0,
        status="drafted_gmail",
        gmail_message_id="<msg_draft_101@gmail.com>",
        db_path=test_db
    )

    # 2. Mock IMAP client where message is now found in [Gmail]/Sent Mail
    mock_mail = MagicMock()
    mock_mail.list.return_value = (
        "OK",
        [
            b'(\\Drafts) "/" "[Gmail]/Drafts"',
            b'(\\Sent) "/" "[Gmail]/Sent Mail"'
        ]
    )

    def mock_select(folder, readonly=True):
        return ("OK", [b"10"])

    def mock_search(charset, query):
        # Found in Sent Mail, not in Drafts
        if "Sent Mail" in mock_mail.current_folder:
            return ("OK", [b"25"])
        return ("OK", [b""])

    def mock_fetch(msg_num, spec):
        return ("OK", [(b"25 (BODY.PEEK[HEADER.FIELDS ...] {50}", b"Message-ID: <msg_sent_101@gmail.com>\r\n\r\n")])

    mock_mail.select.side_effect = lambda f, readonly=True: setattr(mock_mail, "current_folder", f) or ("OK", [b"1"])
    mock_mail.search.side_effect = mock_search
    mock_mail.fetch.side_effect = mock_fetch

    # 3. Run reconciliation
    res = reconcile_gmail_status(db_path=test_db, mail_client=mock_mail)
    assert res["success"] is True
    assert res["counts"]["sent_detected"] == 1

    # 4. Verify DB updated to sent_detected, cooldown ledgers triggered
    with get_connection(test_db) as conn:
        row = conn.execute("SELECT status, sent_at, followup_due FROM outreach WHERE id = ?", (outreach_id,)).fetchone()
        assert row["status"] == "sent_detected"
        assert row["sent_at"] is not None
        assert row["followup_due"] is not None

    # Recipient must be in cooldown now
    in_cool, _ = is_recipient_in_cooldown("hr@robotech.ai", cooldown_days=30, db_path=test_db)
    assert in_cool is True

    # Company must be in cooldown now
    in_comp_cool, _ = is_company_in_cooldown_ledger(500, cooldown_days=30, db_path=test_db)
    assert in_comp_cool is True


def test_reconcile_draft_to_deleted(test_db):
    # Outreach was drafted, but user deleted it from Gmail (not in Sent, not in Drafts)
    outreach_id, _ = create_or_get_outreach(
        job_id="job_recon_del",
        company_id=500,
        contact_email="careers@robotech.ai",
        idempotency_key="idemp_recon_del",
        score=76.0,
        status="drafted_gmail",
        gmail_message_id="<msg_deleted@gmail.com>",
        db_path=test_db
    )

    mock_mail = MagicMock()
    mock_mail.list.return_value = (
        "OK",
        [
            b'(\\Drafts) "/" "[Gmail]/Drafts"',
            b'(\\Sent) "/" "[Gmail]/Sent Mail"'
        ]
    )
    mock_mail.select.return_value = ("OK", [b"1"])
    # Not found in either folder
    mock_mail.search.return_value = ("OK", [b""])

    res = reconcile_gmail_status(db_path=test_db, mail_client=mock_mail)
    assert res["success"] is True
    assert res["counts"]["deleted"] == 1

    with get_connection(test_db) as conn:
        row = conn.execute("SELECT status FROM outreach WHERE id = ?", (outreach_id,)).fetchone()
        assert row["status"] == "deleted"


def test_reconcile_inbound_reply(test_db):
    # Outreach is sent_detected, recruiter replies in INBOX
    outreach_id, _ = create_or_get_outreach(
        job_id="job_recon_reply",
        company_id=500,
        contact_email="talent@robotech.ai",
        idempotency_key="idemp_recon_reply",
        score=92.0,
        status="sent_detected",
        db_path=test_db
    )

    mock_mail = MagicMock()
    mock_mail.list.return_value = ("OK", [b'(\\Sent) "/" "[Gmail]/Sent Mail"'])
    mock_mail.select.return_value = ("OK", [b"1"])

    def mock_search(charset, query):
        if 'FROM "talent@robotech.ai"' in query:
            return ("OK", [b"55"])
        return ("OK", [b""])

    mock_mail.search.side_effect = mock_search
    mock_mail.fetch.return_value = ("OK", [(b"55 ...", b"Message-ID: <reply_msg_001@robotech.ai>\r\n\r\n")])

    res = reconcile_gmail_status(db_path=test_db, mail_client=mock_mail)
    assert res["success"] is True
    assert res["counts"]["replied"] == 1

    with get_connection(test_db) as conn:
        row = conn.execute("SELECT status, replied_at FROM outreach WHERE id = ?", (outreach_id,)).fetchone()
        assert row["status"] == "replied"
        assert row["replied_at"] is not None


def test_reconcile_bounce_detection(test_db):
    # Outreach is sent_detected, mailer-daemon bounce received
    outreach_id, _ = create_or_get_outreach(
        job_id="job_recon_bounce",
        company_id=500,
        contact_email="invalid.address@robotech.ai",
        idempotency_key="idemp_recon_bounce",
        score=77.0,
        status="sent_detected",
        db_path=test_db
    )

    mock_mail = MagicMock()
    mock_mail.list.return_value = ("OK", [b'(\\Sent) "/" "[Gmail]/Sent Mail"'])
    mock_mail.select.return_value = ("OK", [b"1"])

    def mock_search(charset, query):
        # Bounce search matches mailer-daemon
        if 'mailer-daemon' in query.lower():
            return ("OK", [b"88"])
        return ("OK", [b""])

    mock_mail.search.side_effect = mock_search

    res = reconcile_gmail_status(db_path=test_db, mail_client=mock_mail)
    assert res["success"] is True
    assert res["counts"]["bounced"] == 1

    with get_connection(test_db) as conn:
        row = conn.execute("SELECT status FROM outreach WHERE id = ?", (outreach_id,)).fetchone()
        assert row["status"] == "bounced"

