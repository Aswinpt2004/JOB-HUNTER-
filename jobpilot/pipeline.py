"""discover -> screen -> find HR email -> tailor resume + email -> Gmail Draft."""
from __future__ import annotations

import hashlib
import re
import threading
import traceback
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from . import contacts, db, emailer, gmail, screening
from .config import settings
from .resume.render import render_resume
from .resume.tailor import tailor
from .sources import ALL as SOURCES


def log(msg: str, level: str = "INFO") -> None:
    print(f"[{level}] {msg}", flush=True)
    db.log(msg, level)


# --------------------------------------------------------------------------- 1. discover
def discover(only: list[str] | None = None) -> dict[str, int]:
    stats: dict[str, int] = {}
    for name, mod in SOURCES.items():
        if only and name not in only:
            continue
        if not settings().get(f"sources.{name}.enabled", True):
            continue
        with db.connect() as c:
            known = {r[0] for r in c.execute("SELECT source_id FROM jobs WHERE source=?", (name,))}
        log(f"{name}: searching...")
        new = 0
        try:
            for job in mod.fetch_jobs(lambda m: log(m, "WARN"), known):
                if not job.get("title") or not job.get("company"):
                    continue
                _, created = db.upsert_job(job)
                if created:
                    new += 1
        except Exception as e:  # one broken source must not stop the others
            log(f"{name}: failed ({e})", "ERROR")
        stats[name] = new
        log(f"{name}: {new} new relevant openings")
    return stats


# --------------------------------------------------------------------------- 2. screen
def _expired(closes: str | None) -> bool:
    if not closes:
        return False
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(closes[:11].strip(), fmt).date() < date.today()
        except ValueError:
            continue
    return False


def screen_new() -> dict[str, int]:
    out = {"qualified": 0, "rejected": 0}
    for job in db.jobs_with_status("new"):
        if _expired(job.get("closes_at")):
            db.update_job(job["id"], status="rejected", reason=f"closed on {job['closes_at']}")
            out["rejected"] += 1
            continue
        r = screening.screen(job)
        if r["ok"]:
            db.update_job(job["id"], status="qualified", score=r["score"], tier=r["tier"], reason=r["reason"])
            out["qualified"] += 1
        else:
            db.update_job(job["id"], status="rejected", score=r["score"] or None, tier=r["tier"], reason=r["reason"])
            out["rejected"] += 1
    log(f"Screening: {out['qualified']} qualified, {out['rejected']} rejected")
    return out


# --------------------------------------------------------------------------- 3. contacts
def find_contacts() -> dict[str, int]:
    out = {"found": 0, "missing": 0}
    for job in db.jobs_with_status("qualified", "no_contact"):
        email, how = contacts.find_contact(job)
        if email:
            db.update_job(job["id"], status="ready", hr_email=email, email_source=how)
            out["found"] += 1
            log(f"Contact for {job['company']}: {email} ({how})")
        else:
            db.update_job(job["id"], status="no_contact", reason=how)
            out["missing"] += 1
    log(f"Contacts: {out['found']} found, {out['missing']} without an HR email")
    return out


# --------------------------------------------------------------------------- 4. prepare
def safe_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", name or "Company")
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:80] or "Company"


def resume_filename(job: dict[str, Any]) -> str:
    tmpl = settings().get("drafting.resume_filename", "{company}")
    return safe_filename(tmpl.format(company=job.get("company", ""), role=job.get("title", ""),
                                     name=(emailer.master_resume().get("contact") or {}).get("name", ""))) + ".pdf"


def idem_key(job: dict[str, Any], recipient: str) -> str:
    raw = f"{db.company_key(job['company'])}|{recipient.lower()}|{job['title'].lower()}"
    return "jp3-" + hashlib.sha256(raw.encode()).hexdigest()[:24]


def prepare(job_id: int) -> dict[str, Any]:
    """Tailor the resume, render the PDF and write the email. Does not touch Gmail."""
    job = db.get_job(job_id)
    if not job:
        raise ValueError(f"job {job_id} not found")
    if not job.get("hr_email"):
        raise ValueError("this job has no HR email yet; add one first")
    log(f"Preparing #{job_id}: {job['title']} @ {job['company']}")
    t = tailor(job)
    out_dir = settings().resume_dir / f"job_{job_id}"
    pdf_name = resume_filename(job)
    meta = render_resume(t["content"], out_dir / pdf_name,
                         title=f"{t['content']['name']} - Resume - {job['company']}")
    if meta["pages"] != 2 or min(meta["fill"]) < 0.9:
        log(f"Resume for #{job_id} is {meta['pages']} pages, fill {meta['fill']}", "WARN")
    mail = emailer.write(job, t["content"])
    rec = {
        "job_id": job_id, "company_key": db.company_key(job["company"]), "recipient": job["hr_email"],
        "subject": mail["subject"], "body": mail["body"], "resume_path": meta["path"],
        "resume_meta": {**meta, "filename": pdf_name},
        "tailoring": {"method": t["method"], "notes": t["notes"], "email_method": mail["method"],
                      "email_problems": mail["problems"], "headline": t["content"]["headline"]},
        "idem_key": idem_key(job, job["hr_email"]), "status": "prepared",
    }
    draft_id = db.save_draft(rec)
    db.update_job(job_id, status="prepared")
    log(f"Prepared #{job_id}: resume {meta['pages']} pages (fill {meta['fill']}), "
        f"resume via {t['method']}, email via {mail['method']}")
    return db.get_draft(draft_id) or {}


# --------------------------------------------------------------------------- 5. Gmail
def push_to_gmail(draft_id: int, force: bool = False) -> dict[str, Any]:
    d = db.get_draft(draft_id)
    if not d:
        raise ValueError(f"draft {draft_id} not found")
    job = db.get_job(d["job_id"]) or {}
    if d["status"] == "drafted":
        return {"ok": True, "duplicate": True, "message": "already in Gmail Drafts"}
    cap = int(settings().get("drafting.daily_draft_cap", 20))
    if db.drafts_today() >= cap:
        return {"ok": False, "message": f"daily draft cap reached ({cap})"}
    if not force:
        days = int(settings().get("drafting.company_cooldown_days", 30))
        reason = db.company_recently_contacted(d["company_key"], d["recipient"], days, exclude_job=d["job_id"])
        if reason:
            db.update_job(d["job_id"], status="skipped", reason=reason)
            return {"ok": False, "message": f"skipped: {reason}"}
    if db.is_blocked(d["recipient"]):
        return {"ok": False, "message": f"{d['recipient']} is on the blocklist"}
    filename = (d.get("resume_meta") or {}).get("filename") or Path(d["resume_path"]).name
    try:
        res = gmail.save_draft(d["recipient"], d["subject"], d["body"], Path(d["resume_path"]), filename,
                               d["idem_key"])
    except Exception as e:
        db.update_draft(draft_id, status="failed", error=str(e))
        log(f"Gmail draft failed for #{d['job_id']}: {e}", "ERROR")
        return {"ok": False, "message": str(e)}
    db.update_draft(draft_id, status="drafted", drafted_at=db.now(), gmail_msg_id=res.get("message_id"), error=None)
    db.update_job(d["job_id"], status="drafted")
    if job.get("company_id"):
        db.update_company(job["company_id"], status="contacted", reason=f"cold email drafted {db.today()}")
    note = " (it was already there)" if res.get("duplicate") else ""
    log(f"Gmail draft saved for {job.get('company')} -> {d['recipient']}{note}")
    return {"ok": True, **res}


# --------------------------------------------------------------------------- full run
def _draft_batch(queue: list[dict[str, Any]], room: int, days: int, to_gmail: bool) -> int:
    """Prepare (+ push) the best job per company until `room` drafts were made."""
    done, seen = 0, set()
    queue = sorted(queue, key=lambda j: -(j.get("score") or 0))
    for job in queue:
        if done >= room:
            break
        ckey = db.company_key(job["company"])
        if ckey in seen:
            continue  # best-scoring role per company only
        reason = db.company_recently_contacted(ckey, job["hr_email"], days)
        if reason:
            db.update_job(job["id"], status="skipped", reason=reason)
            continue
        seen.add(ckey)
        try:
            existing = db.latest_draft_for_job(job["id"]) if job["status"] == "prepared" else None
            d = existing if existing and existing["status"] != "drafted" else prepare(job["id"])
            if not to_gmail:
                done += 1
            elif push_to_gmail(d["id"]).get("ok"):
                done += 1
        except Exception as e:
            db.update_job(job["id"], status="error", reason=str(e)[:300])
            log(f"#{job['id']} failed: {e}", "ERROR")
            traceback.print_exc()
    return done


def run_all(limit: int | None = None, sources: list[str] | None = None, to_gmail: bool = True,
            cold: bool | None = None, openings: bool = True) -> dict[str, Any]:
    """Openings first, then cold emails to AI companies (if enabled), all within the daily caps.

    limit caps the number of new drafts in this run (openings + cold together).
    """
    from . import companies
    summary: dict[str, Any] = {"drafted": 0, "cold_drafted": 0}
    cap = int(settings().get("drafting.daily_draft_cap", 30))
    room = max(0, cap - db.drafts_today())
    if limit is not None:
        room = min(room, limit)
    days = int(settings().get("drafting.company_cooldown_days", 30))
    statuses = ("ready", "prepared") if to_gmail else ("ready",)

    if openings:
        summary["discovered"] = discover(sources)
        summary["screened"] = screen_new()
        summary["contacts"] = find_contacts()
        jobs = [j for j in db.jobs_with_status(*statuses) if j.get("kind", "opening") == "opening"]
        summary["drafted"] = _draft_batch(jobs, room, days, to_gmail)
        room -= summary["drafted"]
        log(f"Openings: {summary['drafted']} application(s) {'saved to Gmail Drafts' if to_gmail else 'prepared'}")

    if settings().get("cold_outreach.enabled", True) if cold is None else cold:
        cold_room = min(room, max(0, int(settings().get("cold_outreach.daily_cap", 10)) - db.drafts_today("cold")))
        summary["companies"] = companies.discover()
        summary["checked"] = companies.check()
        if cold_room > 0:
            companies.queue(cold_room)
            jobs = [j for j in db.jobs_with_status(*statuses) if j.get("kind") == "cold"]
            recontact = int(settings().get("cold_outreach.recontact_days", 180))
            summary["cold_drafted"] = _draft_batch(jobs, cold_room, max(days, recontact), to_gmail)
        log(f"Cold outreach: {summary['cold_drafted']} email(s) "
            f"{'saved to Gmail Drafts' if to_gmail else 'prepared'}")
    log("Run finished")
    return summary


# --------------------------------------------------------------------------- background runner
class Runner:
    """At most one long task at a time, run in a background thread (used by the web UI)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.task: str | None = None
        self.started: str | None = None
        self.last: dict[str, Any] | None = None

    def busy(self) -> bool:
        return self.task is not None

    def start(self, name: str, fn: Callable[[], Any]) -> bool:
        with self.lock:
            if self.task:
                return False
            self.task, self.started = name, db.now()

        def wrapper() -> None:
            try:
                result = fn()
                self.last = {"task": name, "ok": True, "result": result, "finished": db.now()}
            except Exception as e:
                log(f"{name} failed: {e}", "ERROR")
                self.last = {"task": name, "ok": False, "error": str(e), "finished": db.now()}
            finally:
                self.task = None

        threading.Thread(target=wrapper, daemon=True, name=f"jobpilot-{name}").start()
        return True


runner = Runner()
