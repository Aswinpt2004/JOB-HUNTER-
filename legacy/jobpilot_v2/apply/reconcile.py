"""
Gmail Reconciliation Engine (Read-Only IMAP Sync).
Establishes ground truth directly from Gmail:
  - If a draft was sent by the user in Gmail -> transitions to 'sent_detected', sets 30-day ledgers
  - If a draft was deleted by the user in Gmail -> transitions to 'deleted'
  - If a reply was received in INBOX -> transitions to 'replied'
  - If delivery failed (mailer-daemon / bounce) -> transitions to 'bounced', flags contact_ledger
"""

import email
import imaplib
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional, List, Tuple

from jobpilot.core.config import settings
from jobpilot.core.db import (
    get_connection,
    update_outreach_status,
    log_event
)
from jobpilot.core.state_machine import can_transition, validate_transition

logger = logging.getLogger("jobpilot.apply.reconcile")


def find_folder_by_attribute(mail: imaplib.IMAP4_SSL, attribute: str, default: str) -> str:
    """Finds canonical Gmail folder name by IMAP special-use flag (e.g. \\Drafts, \\Sent)."""
    try:
        status, folders = mail.list()
        if status == "OK" and folders:
            for f in folders:
                f_str = f.decode("utf-8", errors="ignore")
                if attribute in f_str:
                    # Parse folder name after delimiter
                    parts = f_str.split(' "/" ')
                    if len(parts) == 2:
                        folder_name = parts[1].strip()
                        return f'"{folder_name}"' if not folder_name.startswith('"') else folder_name
    except Exception as e:
        logger.debug("Could not resolve folder with attribute %s: %s", attribute, e)
    return default


def get_sent_folder(mail: imaplib.IMAP4_SSL) -> str:
    return find_folder_by_attribute(mail, r"\Sent", '"[Gmail]/Sent Mail"')


def get_drafts_folder(mail: imaplib.IMAP4_SSL) -> str:
    return find_folder_by_attribute(mail, r"\Drafts", '"[Gmail]/Drafts"')


def search_message_in_folder(
    mail: imaplib.IMAP4_SSL,
    folder: str,
    idempotency_key: str,
    message_id: Optional[str] = None,
    recipient_email: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """
    Searches an IMAP folder for a message using:
    1. HEADER X-JobPilot-Key <key>
    2. HEADER Message-ID <msg_id>
    3. TO <recipient_email> (fallback)
    Returns message metadata if found, else None.
    """
    try:
        status, _ = mail.select(folder, readonly=True)
        if status != "OK":
            return None

        # 1. Search by custom header X-JobPilot-Key
        if idempotency_key:
            res_status, data = mail.search(None, f'HEADER X-JobPilot-Key "{idempotency_key}"')
            if res_status == "OK" and data and data[0]:
                msg_ids = data[0].split()
                if msg_ids:
                    return _extract_msg_headers(mail, msg_ids[-1])

        # 2. Search by Message-ID
        if message_id:
            clean_msg_id = message_id.strip("<>")
            res_status, data = mail.search(None, f'HEADER Message-ID "<{clean_msg_id}>"')
            if res_status == "OK" and data and data[0]:
                msg_ids = data[0].split()
                if msg_ids:
                    return _extract_msg_headers(mail, msg_ids[-1])

        # 3. Fallback search by recipient email
        if recipient_email:
            res_status, data = mail.search(None, f'TO "{recipient_email}"')
            if res_status == "OK" and data and data[0]:
                msg_ids = data[0].split()
                if msg_ids:
                    return _extract_msg_headers(mail, msg_ids[-1])

    except Exception as e:
        logger.debug("Error searching in folder %s: %s", folder, e)

    return None


def _extract_msg_headers(mail: imaplib.IMAP4_SSL, msg_num: bytes) -> Dict[str, Any]:
    """Extracts Message-ID and Date from an IMAP message number."""
    f_status, f_data = mail.fetch(msg_num, '(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID DATE SUBJECT)])')
    found_id = None
    if f_status == "OK" and f_data:
        raw_header = f_data[0][1].decode("utf-8", errors="ignore")
        match = re.search(r'Message-ID:\s*(<[^>]+>)', raw_header, re.I)
        if match:
            found_id = match.group(1)

    return {
        "found": True,
        "msg_num": msg_num.decode("utf-8", errors="ignore"),
        "message_id": found_id
    }


def check_for_inbound_reply(
    mail: imaplib.IMAP4_SSL,
    recipient_email: str
) -> Optional[Dict[str, Any]]:
    """Checks INBOX for inbound reply from recruiter."""
    try:
        status, _ = mail.select("INBOX", readonly=True)
        if status != "OK":
            return None

        res_status, data = mail.search(None, f'FROM "{recipient_email}"')
        if res_status == "OK" and data and data[0]:
            msg_ids = data[0].split()
            if msg_ids:
                return _extract_msg_headers(mail, msg_ids[-1])
    except Exception as e:
        logger.debug("Error checking replies for %s: %s", recipient_email, e)

    return None


def check_for_bounce(
    mail: imaplib.IMAP4_SSL,
    recipient_email: str
) -> bool:
    """Checks INBOX for mailer-daemon bounce notifications."""
    try:
        status, _ = mail.select("INBOX", readonly=True)
        if status != "OK":
            return False

        # Search for mailer-daemon messages containing the recipient's address
        res_status, data = mail.search(None, f'(FROM "mailer-daemon" TEXT "{recipient_email}")')
        if res_status == "OK" and data and data[0]:
            return True

        res_status2, data2 = mail.search(None, f'(FROM "postmaster" TEXT "{recipient_email}")')
        if res_status2 == "OK" and data2 and data2[0]:
            return True
    except Exception as e:
        logger.debug("Error checking bounce for %s: %s", recipient_email, e)

    return False


def reconcile_gmail_status(
    db_path: Optional[Path] = None,
    mail_client: Optional[imaplib.IMAP4_SSL] = None
) -> Dict[str, Any]:
    """
    Ground Truth Reconcile:
    Synchronizes local database state with live Gmail IMAP:
    1. If a drafted message is now in [Gmail]/Sent Mail -> mark 'sent_detected'
    2. If a drafted message is neither in Drafts nor Sent Mail -> mark 'deleted'
    3. If an inbound reply is found for a sent outreach -> mark 'replied'
    4. If a delivery failure / bounce is detected -> mark 'bounced'
    """
    user_email = settings.smtp_user or settings.user_email
    user_password = settings.smtp_password

    if not user_email or not user_password:
        return {
            "success": False,
            "error": "Gmail credentials (GMAIL_USER & GMAIL_APP_PASSWORD) not configured in .env",
            "counts": {}
        }

    own_connection = False
    mail = mail_client
    try:
        if mail is None:
            own_connection = True
            mail = imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port)
            mail.login(user_email, user_password)

        sent_folder = get_sent_folder(mail)
        drafts_folder = get_drafts_folder(mail)

        # 1. Fetch active outreach records that need reconciliation
        with get_connection(db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, job_id, company_id, contact_email, idempotency_key,
                       status, gmail_message_id, drafted_at, sent_at
                FROM outreach
                WHERE status IN ('drafted', 'drafted_gmail', 'sent', 'sent_detected')
                ORDER BY updated_at DESC
            """)
            outreach_records = [dict(r) for r in cursor.fetchall()]

        counts = {
            "total_checked": len(outreach_records),
            "sent_detected": 0,
            "drafts_pending": 0,
            "deleted": 0,
            "replied": 0,
            "bounced": 0
        }

        for row in outreach_records:
            outreach_id = row["id"]
            curr_status = row["status"]
            email_addr = row["contact_email"]
            idemp_key = row["idempotency_key"]
            msg_id = row.get("gmail_message_id")

            if curr_status in ["drafted", "drafted_gmail"]:
                # Check 1: Was it sent in Gmail?
                sent_match = search_message_in_folder(
                    mail=mail,
                    folder=sent_folder,
                    idempotency_key=idemp_key,
                    message_id=msg_id,
                    recipient_email=email_addr
                )

                if sent_match:
                    new_msg_id = sent_match.get("message_id") or msg_id
                    update_outreach_status(
                        outreach_id,
                        to_status="sent_detected",
                        note=f"Verified sent in Gmail ({sent_folder})",
                        gmail_message_id=new_msg_id,
                        db_path=db_path
                    )
                    counts["sent_detected"] += 1
                    logger.info("Reconcile: Outreach %d (%s) verified SENT in Gmail.", outreach_id, email_addr)
                    continue

                # Check 2: Is it still pending in Drafts?
                draft_match = search_message_in_folder(
                    mail=mail,
                    folder=drafts_folder,
                    idempotency_key=idemp_key,
                    message_id=msg_id,
                    recipient_email=email_addr
                )

                if draft_match:
                    counts["drafts_pending"] += 1
                    logger.debug("Reconcile: Outreach %d (%s) still pending in Drafts.", outreach_id, email_addr)
                else:
                    # Neither in Sent nor in Drafts -> deleted by user
                    update_outreach_status(
                        outreach_id,
                        to_status="deleted",
                        note="Draft removed by candidate from Gmail Drafts",
                        db_path=db_path
                    )
                    counts["deleted"] += 1
                    logger.info("Reconcile: Outreach %d (%s) DELETED from Gmail Drafts.", outreach_id, email_addr)

            elif curr_status in ["sent", "sent_detected"]:
                # Check 3: Has the recruiter replied?
                reply_match = check_for_inbound_reply(mail, email_addr)
                if reply_match:
                    update_outreach_status(
                        outreach_id,
                        to_status="replied",
                        note=f"Inbound reply detected from {email_addr}",
                        db_path=db_path
                    )
                    counts["replied"] += 1
                    logger.info("Reconcile: Inbound reply detected for outreach %d from %s!", outreach_id, email_addr)
                    continue

                # Check 4: Did it bounce?
                if check_for_bounce(mail, email_addr):
                    update_outreach_status(
                        outreach_id,
                        to_status="bounced",
                        note=f"Delivery failure / bounce notice received for {email_addr}",
                        db_path=db_path
                    )
                    counts["bounced"] += 1
                    logger.info("Reconcile: Bounce detected for outreach %d to %s.", outreach_id, email_addr)

        return {
            "success": True,
            "counts": counts
        }

    except Exception as e:
        logger.error("Gmail reconciliation error: %s", e)
        return {
            "success": False,
            "error": str(e),
            "counts": {}
        }
    finally:
        if own_connection and mail is not None:
            try:
                mail.logout()
            except Exception:
                pass

