import email
import re
from email.message import EmailMessage
from email.utils import make_msgid, formatdate
from datetime import datetime
import imaplib
import json
import logging
from pathlib import Path
import time
from typing import Dict, Any, Optional, List, Tuple

from jobpilot.core.config import settings
from jobpilot.core.db import (
    get_connection,
    is_email_blocklisted,
    is_recipient_in_cooldown,
    is_company_in_cooldown_ledger,
    create_or_get_outreach,
    update_outreach_status,
    update_application_status,
    save_tailored_application,
    log_event,
    start_run,
    finish_run
)
from jobpilot.core.events import event_broadcaster
from jobpilot.core.models import Job, MasterResume
from jobpilot.pipeline.prescreen import prescreen_job
from jobpilot.pipeline.match import evaluate_job_match
from jobpilot.pipeline.dedupe import (
    compute_idempotency_key,
    filter_and_cap_company_roles,
    normalize_email_address
)
from jobpilot.tailor.resume_tailor import tailor_resume_for_job
from jobpilot.tailor.pdf_builder import generate_tailored_pdf
from jobpilot.tailor.email_writer import generate_tailored_email
from jobpilot.apply.email_sender import is_company_in_cooldown

logger = logging.getLogger("jobpilot.apply.gmail_drafts")


def sanitize_email(email_str: str) -> Optional[str]:
    """Extracts clean RFC email address, discarding image extensions or trailing garbage."""
    if not email_str:
        return None
    match = re.search(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', email_str)
    if match:
        clean = match.group(0).lower().rstrip('.')
        if clean.endswith(('.jpg', '.png', '.jpeg', '.gif', '.webp')):
            # Strip trailing extension if attached to an email domain
            clean = re.sub(r'\.(jpg|png|jpeg|gif|webp)$', '', clean)
        return clean
    return None


def get_gmail_drafts_folder(mail: imaplib.IMAP4_SSL) -> str:
    """Finds the canonical Gmail Drafts folder name, handling non-English locales if needed."""
    try:
        status, folders = mail.list()
        if status == "OK":
            for f in folders:
                f_str = f.decode("utf-8", errors="ignore")
                if r"\Drafts" in f_str:
                    parts = f_str.split(' "/" ')
                    if len(parts) == 2:
                        return parts[1].strip()
    except Exception as e:
        logger.warning("Could not auto-detect Drafts folder, defaulting to '[Gmail]/Drafts': %s", e)
    return '"[Gmail]/Drafts"'


def check_imap_draft_exists(
    mail: imaplib.IMAP4_SSL,
    idempotency_key: str,
    drafts_folder: Optional[str] = None
) -> Optional[str]:
    """
    Layer 4.5: Checks Gmail Drafts and Sent Mail via IMAP header search
    for 'X-JobPilot-Key: <idempotency_key>'.
    Returns the existing message-id if found, otherwise None.
    """
    try:
        dfolder = drafts_folder or get_gmail_drafts_folder(mail)
        folders_to_check = [dfolder, '"[Gmail]/Sent Mail"']
        for folder in folders_to_check:
            try:
                status, _ = mail.select(folder, readonly=True)
                if status != "OK":
                    continue
                s_status, s_data = mail.search(None, f'HEADER X-JobPilot-Key "{idempotency_key}"')
                if s_status == "OK" and s_data and s_data[0]:
                    msg_nums = s_data[0].split()
                    if msg_nums:
                        latest_num = msg_nums[-1]
                        f_status, f_data = mail.fetch(latest_num, '(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])')
                        if f_status == "OK" and f_data:
                            raw_hdr = f_data[0][1].decode("utf-8", errors="ignore")
                            match = re.search(r'Message-ID:\s*<([^>]+)>', raw_hdr, re.I)
                            if match:
                                return f"<{match.group(1)}>"
                            return f"imap_matched_{idempotency_key[:16]}"
            except Exception as fe:
                logger.debug("IMAP header search in %s returned: %s", folder, fe)
    except Exception as e:
        logger.debug("Pre-draft IMAP check failed: %s", e)
    return None


def save_draft_to_gmail(
    recipient_email: str,
    subject: str,
    body: str,
    pdf_attachment_path: Optional[Path] = None,
    mail_client: Optional[imaplib.IMAP4_SSL] = None,
    idempotency_key: Optional[str] = None,
    job_id: Optional[str] = None
) -> Dict[str, Any]:
    """
    Connects to Gmail via IMAP SSL (993) and appends a formatted email message
    directly to the user's Gmail Drafts folder with the '\\Draft' flag.
    Tags message with X-JobPilot-Key header for duplicate protection.
    Does NOT send any email.
    """
    user_email = settings.smtp_user or settings.user_email
    user_password = settings.smtp_password

    if not user_email or not user_password:
        return {
            "success": False,
            "error": "Gmail credentials (GMAIL_USER & GMAIL_APP_PASSWORD) not configured in .env"
        }

    own_connection = False
    mail = mail_client
    try:
        if mail is None:
            own_connection = True
            mail = imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port)
            mail.login(user_email, user_password)

        drafts_folder = get_gmail_drafts_folder(mail)

        # Build MIME Message
        msg_id = make_msgid(domain="gmail.com")
        msg = EmailMessage()
        msg["From"] = user_email
        msg["To"] = recipient_email
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = msg_id
        msg["X-Unsent"] = "1"
        if idempotency_key:
            msg["X-JobPilot-Key"] = idempotency_key
        if job_id:
            msg["X-JobPilot-Job-ID"] = str(job_id)
        msg["X-JobPilot-Version"] = "2.0"
        msg.set_content(body)

        # Attach 2-page tailored PDF if provided
        if pdf_attachment_path and Path(pdf_attachment_path).exists():
            with open(pdf_attachment_path, "rb") as f:
                pdf_data = f.read()
            filename = Path(pdf_attachment_path).name
            msg.add_attachment(
                pdf_data,
                maintype="application",
                subtype="pdf",
                filename=filename
            )

        # Append to Drafts folder with \Draft flag
        now_time = time.time()
        res_status, res_data = mail.append(
            drafts_folder,
            r"(\Draft)",
            imaplib.Time2Internaldate(now_time),
            msg.as_bytes()
        )

        if res_status != "OK":
            return {
                "success": False,
                "error": f"IMAP append to {drafts_folder} returned: {res_status} {res_data}"
            }

        return {
            "success": True,
            "draft_folder": drafts_folder,
            "recipient": recipient_email,
            "subject": subject,
            "message_id": msg_id
        }

    except Exception as e:
        logger.error("Failed to append draft to Gmail: %s", e)
        return {
            "success": False,
            "error": str(e)
        }
    finally:
        if own_connection and mail is not None:
            try:
                mail.logout()
            except Exception:
                pass


def draft_all_qualified_jobs_to_gmail(
    min_score: float = 75.0,
    max_jobs: int = 50
) -> Dict[str, Any]:
    """
    1-Click Automation:
    1. Finds all unapplied jobs with verified HR email and match_score >= min_score (default 75).
    2. Tailors exact 2-page resume & builds PDF.
    3. Generates humble cold email with mandatory opt-out.
    4. Appends each drafted message directly into candidate's Gmail Drafts dashboard via IMAP.
    5. Updates application records to status 'drafted_gmail' for pipeline tracking.
    """
    user_email = settings.smtp_user or settings.user_email
    user_password = settings.smtp_password

    if not user_email or not user_password:
        return {
            "success": False,
            "error": "Gmail credentials (GMAIL_USER & GMAIL_APP_PASSWORD) not configured in .env",
            "drafted_count": 0,
            "jobs": []
        }

    run_id = start_run(run_type="gmail_drafts_batch")
    event_broadcaster.broadcast_sync("gmail_drafting_started", {"min_score": min_score, "run_id": run_id})

    # Load master resume skills
    master_skills = set()
    try:
        with open(settings.master_resume_path, "r", encoding="utf-8") as f:
            m_data = json.load(f)
        for cat_skills in m_data.get("skills", {}).values():
            for s in cat_skills:
                master_skills.add(s.lower())
    except Exception as e:
        logger.error("Failed to load master resume skills: %s", e)

    # 1. Fetch eligible jobs from DB
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT j.id, j.title, j.company, j.location, j.description, j.apply_url, j.url,
                   j.apply_kind, j.recruiter_email, j.company_id, j.canonical_key,
                   a.id as application_id, a.status as app_status,
                   a.match_score, a.resume_path, a.email_subject, a.email_body
            FROM jobs j
            LEFT JOIN applications a ON j.id = a.job_id
            WHERE j.recruiter_email IS NOT NULL AND j.recruiter_email != ''
              AND (a.status IS NULL OR a.status IN ('new', 'drafted', 'skipped'))
            ORDER BY j.created_at DESC
        """)
        candidates = [dict(r) for r in cursor.fetchall()]

    # Connect to IMAP once for batch efficiency
    mail = None
    try:
        mail = imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port)
        mail.login(user_email, user_password)
    except Exception as e:
        finish_run(run_id, status="failed", counts={}, error=f"IMAP login failed: {e}")
        return {
            "success": False,
            "error": f"Failed connecting to Gmail IMAP: {e}",
            "drafted_count": 0,
            "jobs": []
        }

    drafted_jobs = []
    skipped_count = 0

    try:
        # Pre-screen & score candidates
        evaluated_candidates = []
        for job_dict in candidates:
            raw_email = job_dict.get("recruiter_email", "").strip()
            recruiter_email = sanitize_email(raw_email)
            if not recruiter_email or "@" not in recruiter_email:
                continue

            title = job_dict.get("title", "")
            desc = job_dict.get("description", "")
            company = job_dict.get("company", "")

            # Layer 4.3: Blocklist check
            if is_email_blocklisted(recruiter_email):
                continue

            # Layer 4.3: Recipient cooldown check (30 days)
            in_rcool, r_reason = is_recipient_in_cooldown(recruiter_email, cooldown_days=30)
            if in_rcool:
                logger.info("Skipping recipient %s: %s", recruiter_email, r_reason or "cooldown")
                continue

            # Layer 4.4: Company cooldown check (30 days)
            comp_id = job_dict.get("company_id")
            if comp_id:
                in_ccool, c_reason = is_company_in_cooldown_ledger(comp_id, cooldown_days=30)
                if in_ccool:
                    logger.info("Skipping company %s: %s", company, c_reason or "cooldown")
                    continue

            # Pre-screen experience/seniority
            ps = prescreen_job(title, desc)
            if not ps["eligible"]:
                continue

            # Evaluate role tier & match score
            match_res = evaluate_job_match(title, desc, master_skills)
            if match_res.role_tier == "reject" or match_res.match_score < min_score:
                skipped_count += 1
                continue

            job_dict["recruiter_email"] = recruiter_email
            job_dict["match_score"] = match_res.match_score
            job_dict["match_res"] = match_res
            evaluated_candidates.append(job_dict)

        # Layer 4.4: Multi-role capping per company (highest score wins, others skipped_company_cap)
        eligible_candidates, capped_candidates = filter_and_cap_company_roles(evaluated_candidates, cooldown_days=30)
        for cap_job in capped_candidates:
            skipped_count += 1
            logger.info("Skipping role '%s' at %s due to company cap: %s",
                        cap_job.get("title"), cap_job.get("company"), cap_job.get("skip_note"))

        for job_dict in eligible_candidates:
            if len(drafted_jobs) >= max_jobs:
                break

            title = job_dict.get("title", "")
            desc = job_dict.get("description", "")
            company = job_dict.get("company", "")
            recruiter_email = job_dict.get("recruiter_email", "")
            company_id = job_dict.get("company_id")
            canonical_key = job_dict.get("canonical_key") or ""
            match_res = job_dict.get("match_res")

            # Layer 4.2: Idempotency key pre-insertion BEFORE LLM call or IMAP write
            idempotency_key = compute_idempotency_key(
                contact_email=recruiter_email,
                company_id=company_id,
                job_canonical_key=canonical_key,
                resume_template_version="v2"
            )

            outreach_id, is_new = create_or_get_outreach(
                job_id=job_dict["id"],
                company_id=company_id,
                contact_email=recruiter_email,
                idempotency_key=idempotency_key,
                score=float(job_dict.get("match_score", 0.0)),
                score_basis="rules",
                status="queued"
            )

            if not is_new:
                # Check existing status - if already drafted or sent, skip silently
                with get_connection() as conn:
                    c = conn.cursor()
                    c.execute("SELECT status FROM outreach WHERE id = ?", (outreach_id,))
                    r = c.fetchone()
                    existing_status = r["status"] if r else ""
                if existing_status in ["drafted", "drafted_gmail", "sent", "sent_detected", "replied", "interview", "rejected"]:
                    logger.info("Outreach %s already handled in status %s. Skipping silently.", idempotency_key, existing_status)
                    continue

            # Layer 4.5: Pre-draft IMAP check for X-JobPilot-Key
            existing_imap_id = check_imap_draft_exists(mail, idempotency_key)
            if existing_imap_id:
                logger.info("Existing draft found in Gmail with X-JobPilot-Key: %s. Attaching to outreach %d.",
                            existing_imap_id, outreach_id)
                update_outreach_status(
                    outreach_id,
                    to_status="drafted_gmail",
                    gmail_message_id=existing_imap_id,
                    note="Backfilled from existing Gmail draft via X-JobPilot-Key"
                )
                continue

            # Layer 4.6: Advance state machine: queued -> drafting
            update_outreach_status(outreach_id, to_status="drafting")

            logger.info("Drafting to Gmail: %s at %s (Score: %.1f)", title, company, job_dict["match_score"])

            # Reconstruct Job model
            job_obj = Job(
                id=job_dict["id"],
                title=title,
                company=company,
                location=job_dict.get("location", "Bangalore"),
                description=desc,
                url=job_dict.get("url") or job_dict.get("apply_url") or "",
                apply_url=job_dict.get("apply_url"),
                apply_kind="email",
                source="aggregator",
                recruiter_email=recruiter_email,
                canonical_key=canonical_key,
                company_id=company_id
            )

            # 1. Tailor Resume
            tailored = tailor_resume_for_job(job_obj)

            # Strict 75+ Score Enforcement
            effective_score = tailored.match_score or match_res.match_score
            if effective_score < min_score or tailored.target_tier == "reject":
                logger.info("Skipping %s at %s: effective score %.1f < %.1f", title, company, effective_score, min_score)
                update_outreach_status(outreach_id, to_status="skipped_low_score", note=f"Score {effective_score:.1f} < {min_score}")
                skipped_count += 1
                continue

            # 2. Build 2-Page PDF
            pdf_path, fill_ratio = generate_tailored_pdf(tailored, job_obj.id, job_obj.company)

            # 3. Generate Humble Cold Email
            email_sub, email_bod, email_tone = generate_tailored_email(job_obj, tailored)

            # 4. Save to Gmail Drafts folder with X-JobPilot-Key
            draft_res = save_draft_to_gmail(
                recipient_email=recruiter_email,
                subject=email_sub,
                body=email_bod,
                pdf_attachment_path=Path(pdf_path) if pdf_path else None,
                mail_client=mail,
                idempotency_key=idempotency_key,
                job_id=job_obj.id
            )

            if not draft_res["success"]:
                logger.error("Failed drafting %s to Gmail: %s", job_obj.company, draft_res.get("error"))
                continue

            msg_id = draft_res.get("message_id")

            # Layer 4.6: Advance state machine: drafting -> drafted_gmail
            update_outreach_status(
                outreach_id,
                to_status="drafted_gmail",
                gmail_message_id=msg_id,
                note=f"Saved directly to Gmail Drafts folder for {recruiter_email}"
            )

            # 5. Persist to SQLite
            tailored_json_path = str(settings.resume_output_dir / f"tailored_{job_obj.id}.json")
            with open(tailored_json_path, "w", encoding="utf-8") as f:
                json.dump(tailored.model_dump(), f, indent=2, default=str)

            app_id = save_tailored_application(
                job_id=job_obj.id,
                match_score=tailored.match_score or match_res.match_score,
                resume_path=pdf_path,
                tailored_json_path=tailored_json_path,
                role_lens=tailored.lens or match_res.role_lens,
                role_tier=tailored.target_tier or match_res.role_tier,
                rationale=f"Auto-drafted to Gmail (Score: {tailored.match_score or match_res.match_score:.1f}%). 2-page fit: {fill_ratio*100:.1f}%.",
                route="email",
                email_subject=email_sub,
                email_body=email_bod,
                cover_note=f"Application for {title} at {company}",
                tone_score=email_tone
            )

            # Update status to drafted_gmail
            update_application_status(
                app_id,
                to_status="drafted_gmail",
                note=f"Saved directly to Gmail Drafts folder for {recruiter_email}"
            )

            # Log to applications recipient_email
            with get_connection() as conn:
                c = conn.cursor()
                c.execute("UPDATE applications SET recipient_email = ? WHERE id = ?", (recruiter_email, app_id))
                conn.commit()

            drafted_jobs.append({
                "job_id": job_obj.id,
                "application_id": app_id,
                "title": title,
                "company": company,
                "recruiter_email": recruiter_email,
                "match_score": tailored.match_score or match_res.match_score,
                "subject": email_sub
            })

            event_broadcaster.broadcast_sync("gmail_draft_created", {
                "company": company,
                "title": title,
                "recipient": recruiter_email,
                "count": len(drafted_jobs)
            })

            # Polite pacing between IMAP appends
            time.sleep(1.0)

        finish_run(
            run_id,
            status="success",
            counts={"drafted_to_gmail": len(drafted_jobs), "skipped": skipped_count}
        )

        return {
            "success": True,
            "drafted_count": len(drafted_jobs),
            "skipped_count": skipped_count,
            "jobs": drafted_jobs
        }

    except Exception as e:
        logger.error("Error during batch Gmail drafting: %s", e)
        finish_run(run_id, status="failed", counts={"drafted_to_gmail": len(drafted_jobs)}, error=str(e))
        return {
            "success": False,
            "error": str(e),
            "drafted_count": len(drafted_jobs),
            "jobs": drafted_jobs
        }
    finally:
        if mail is not None:
            try:
                mail.logout()
            except Exception:
                pass
