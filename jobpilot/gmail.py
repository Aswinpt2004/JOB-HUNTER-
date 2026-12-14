"""Save emails into Gmail Drafts over IMAP (app password). Nothing is ever sent from here."""
from __future__ import annotations

import imaplib
import re
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from .config import settings

IMAP_HOST = "imap.gmail.com"


class GmailError(RuntimeError):
    pass


def configured() -> bool:
    return bool(settings().gmail_user and settings().gmail_app_password)


def _login() -> imaplib.IMAP4_SSL:
    if not configured():
        raise GmailError("Set GMAIL_USER and GMAIL_APP_PASSWORD in .env")
    m = imaplib.IMAP4_SSL(IMAP_HOST, 993, timeout=30)
    try:
        m.login(settings().gmail_user, settings().gmail_app_password)
    except imaplib.IMAP4.error as e:
        raise GmailError(f"Gmail login failed: {e}") from e
    return m


def _folder(m: imaplib.IMAP4_SSL, flag: str, default: str) -> str:
    typ, data = m.list()
    if typ == "OK":
        for raw in data:
            line = raw.decode(errors="ignore")
            if flag in line:
                name = re.search(r'"/" (.+)$', line)
                if name:
                    return name.group(1).strip()
    return default


def build_message(to: str, subject: str, body: str, attachment: Path | None, attachment_name: str | None,
                  key: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = settings().gmail_user
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="gmail.com")
    msg["X-JobPilot-Key"] = key
    msg.set_content(body)
    if attachment:
        msg.add_attachment(Path(attachment).read_bytes(), maintype="application", subtype="pdf",
                           filename=attachment_name or Path(attachment).name)
    return msg


def find_existing(m: imaplib.IMAP4_SSL, key: str) -> str | None:
    """Look for a message with our key in Drafts and Sent; returns the folder name if found."""
    for folder in (_folder(m, r"\Drafts", '"[Gmail]/Drafts"'), _folder(m, r"\Sent", '"[Gmail]/Sent Mail"')):
        typ, _ = m.select(folder, readonly=True)
        if typ != "OK":
            continue
        typ, data = m.search(None, "HEADER", "X-JobPilot-Key", f'"{key}"')
        if typ == "OK" and data and data[0].split():
            return folder
    return None


def save_draft(to: str, subject: str, body: str, attachment: Path | None, attachment_name: str | None,
               key: str) -> dict:
    """Append to Gmail Drafts unless a message with this key already exists there or in Sent."""
    m = _login()
    try:
        existing = find_existing(m, key)
        if existing:
            return {"ok": True, "duplicate": True, "folder": existing}
        msg = build_message(to, subject, body, attachment, attachment_name, key)
        drafts = _folder(m, r"\Drafts", '"[Gmail]/Drafts"')
        typ, data = m.append(drafts, r"(\Draft)", imaplib.Time2Internaldate(time.time()), msg.as_bytes())
        if typ != "OK":
            raise GmailError(f"IMAP append failed: {typ} {data}")
        return {"ok": True, "duplicate": False, "folder": drafts, "message_id": msg["Message-ID"]}
    finally:
        try:
            m.logout()
        except Exception:
            pass


def check_login() -> dict:
    try:
        m = _login()
        drafts = _folder(m, r"\Drafts", '"[Gmail]/Drafts"')
        m.logout()
        return {"ok": True, "user": settings().gmail_user, "drafts_folder": drafts}
    except (GmailError, OSError, imaplib.IMAP4.error) as e:
        return {"ok": False, "error": str(e)}
