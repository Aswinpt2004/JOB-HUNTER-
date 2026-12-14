"""FastAPI backend for the dashboard. Local only (127.0.0.1)."""
from __future__ import annotations

import webbrowser
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .. import companies, contacts, db, gmail, llm, pipeline
from ..config import ROOT, settings

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="JobPilot", docs_url="/api/docs")
db.init()


def _job_or_404(job_id: int) -> dict[str, Any]:
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return job


# --------------------------------------------------------------------------- overview
@app.get("/api/summary")
def summary() -> dict[str, Any]:
    counts = db.status_counts()
    return {
        "counts": counts,          # openings only
        "total": sum(counts.values()),
        "drafts_today": db.drafts_today(),
        "draft_cap": int(settings().get("drafting.daily_draft_cap", 20)),
        "llm_calls_today": db.llm_calls_today(),
        "llm_cap": int(settings().get("llm.max_calls_per_day", 200)),
        "gemini_configured": llm.available(),
        "gmail_configured": gmail.configured(),
        "gmail_user": settings().gmail_user,
        "min_score": int(settings().get("matching.min_score", 65)),
        "task": pipeline.runner.task,
        "task_started": pipeline.runner.started,
        "last_task": pipeline.runner.last,
        "sources": [{"name": n, "enabled": bool(settings().get(f"sources.{n}.enabled", True))}
                    for n in pipeline.SOURCES],
        "cold": {
            "enabled": bool(settings().get("cold_outreach.enabled", True)),
            "companies": db.company_counts(),
            "jobs": db.status_counts("cold"),
            "drafts_today": db.drafts_today("cold"),
            "cap": int(settings().get("cold_outreach.daily_cap", 10)),
        },
    }


@app.get("/api/events")
def events(after: int = 0, limit: int = 200) -> list[dict[str, Any]]:
    return db.recent_events(limit=limit, after_id=after)


@app.post("/api/run/{task}")
def run(task: str, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    limit = payload.get("limit")
    sources = payload.get("sources") or None
    tasks = {
        "full": lambda: pipeline.run_all(limit=limit, sources=sources, to_gmail=True,
                                         cold=payload.get("cold")),
        "prepare-only": lambda: pipeline.run_all(limit=limit, sources=sources, to_gmail=False),
        "discover": lambda: (pipeline.discover(sources), pipeline.screen_new(), pipeline.find_contacts()),
        "contacts": pipeline.find_contacts,
        "rescreen": _rescreen,
        "companies": lambda: (companies.discover(force=True), companies.check()),
        "check-companies": lambda: companies.check(int(payload.get("limit") or 150)),
        "cold": lambda: pipeline.run_all(limit=limit, to_gmail=True, cold=True, openings=False),
    }
    if task not in tasks:
        raise HTTPException(404, f"unknown task {task}")
    if not pipeline.runner.start(task, tasks[task]):
        raise HTTPException(409, f"busy with '{pipeline.runner.task}'")
    return {"started": task}


def _rescreen() -> dict[str, int]:
    """Re-apply the current rules to every job that has not been drafted yet."""
    with db.connect() as c:
        c.execute("UPDATE jobs SET status='new' WHERE status IN ('qualified','rejected','no_contact','ready')")
    out = pipeline.screen_new()
    pipeline.find_contacts()
    return out


# --------------------------------------------------------------------------- jobs
@app.get("/api/jobs")
def jobs(status: str | None = None, q: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
    rows = db.list_jobs(status=status, query=q, kind=kind)
    for r in rows:
        r.pop("description", None)
    return rows


@app.get("/api/jobs/{job_id}")
def job(job_id: int) -> dict[str, Any]:
    j = _job_or_404(job_id)
    return {"job": j, "draft": db.latest_draft_for_job(job_id)}


@app.post("/api/jobs")
def add_job(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Add a job by hand (e.g. something seen on LinkedIn) with an HR email."""
    title, company = (payload.get("title") or "").strip(), (payload.get("company") or "").strip()
    if not title or not company:
        raise HTTPException(400, "title and company are required")
    email = (payload.get("email") or "").strip().lower() or None
    if email and not contacts.extract_emails(email):
        raise HTTPException(400, "that does not look like an email address")
    job_id, created = db.upsert_job({
        "source": "manual", "source_id": None, "url": payload.get("url"), "title": title, "company": company,
        "company_website": payload.get("website"), "location": payload.get("location") or "",
        "description": payload.get("description") or "", "hr_email": email,
        "email_source": "added by you" if email else None,
    })
    # Manual jobs skip the role/location screen (you chose them) but still get a score.
    from .. import screening
    r = screening.screen(db.get_job(job_id) or {})
    db.update_job(job_id, status="ready" if email else "qualified", score=r["score"] or None, tier=r["tier"],
                  reason="added by you" + ("" if r["ok"] else f" (note: {r['reason']})"))
    if not email:
        pipeline.find_contacts()
    return {"id": job_id, "created": created, "job": db.get_job(job_id)}


@app.post("/api/jobs/{job_id}/status")
def set_status(job_id: int, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _job_or_404(job_id)
    status = payload.get("status")
    allowed = {"skipped", "applied", "ready", "qualified", "rejected"}
    if status not in allowed:
        raise HTTPException(400, f"status must be one of {sorted(allowed)}")
    db.update_job(job_id, status=status, reason=payload.get("reason") or f"marked {status} by you")
    return {"ok": True}


@app.post("/api/jobs/{job_id}/email")
def set_email(job_id: int, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _job_or_404(job_id)
    found = contacts.extract_emails(payload.get("email") or "")
    if not found:
        raise HTTPException(400, "not a valid email")
    db.update_job(job_id, hr_email=found[0], email_source="added by you", status="ready")
    return {"ok": True, "email": found[0]}


@app.post("/api/jobs/{job_id}/find-email")
async def find_email(job_id: int) -> dict[str, Any]:
    job = _job_or_404(job_id)
    email, how = await run_in_threadpool(contacts.find_contact, job)
    if email:
        db.update_job(job_id, hr_email=email, email_source=how, status="ready")
    return {"email": email, "how": how}


@app.post("/api/jobs/{job_id}/prepare")
async def prepare(job_id: int) -> dict[str, Any]:
    _job_or_404(job_id)
    try:
        return await run_in_threadpool(pipeline.prepare, job_id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


# --------------------------------------------------------------------------- companies (cold outreach)
@app.get("/api/companies")
def list_companies(status: str | None = None, q: str | None = None) -> list[dict[str, Any]]:
    rows = db.list_companies(status=status, query=q, limit=1500)
    with db.connect() as c:
        cold = {r["company_id"]: (r["id"], r["status"]) for r in c.execute(
            "SELECT id, status, company_id FROM jobs WHERE kind='cold' AND company_id IS NOT NULL")}
    out = []
    for r in rows:
        r = companies.to_json(r)
        r["cold_job_id"], r["cold_job_status"] = cold.get(r["id"], (None, None))
        out.append(r)
    return out


@app.post("/api/companies")
async def add_company(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "company name is required")
    email = (payload.get("email") or "").strip() or None
    if email and not contacts.extract_emails(email):
        raise HTTPException(400, "that does not look like an email address")
    cid = await run_in_threadpool(companies.add_company, name, payload.get("website"), email, payload.get("city"))
    return {"id": cid, "company": companies.to_json(db.get_company(cid) or {})}


@app.post("/api/companies/{company_id}/queue")
def queue_company(company_id: int) -> dict[str, Any]:
    try:
        return {"job_id": companies.queue_company(company_id)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/companies/{company_id}/email")
def company_email(company_id: int, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    found = contacts.extract_emails(payload.get("email") or "")
    if not found or not db.get_company(company_id):
        raise HTTPException(400, "not a valid email")
    db.update_company(company_id, hr_email=found[0], email_source="added by you", status="target",
                      reason="email added by you")
    return {"ok": True}


@app.post("/api/companies/{company_id}/status")
def company_status(company_id: int, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    status = payload.get("status")
    if status not in {"skipped", "target", "new"} or not db.get_company(company_id):
        raise HTTPException(400, "status must be skipped, target or new")
    db.update_company(company_id, status=status, reason=f"marked {status} by you")
    return {"ok": True}


# --------------------------------------------------------------------------- drafts
@app.get("/api/drafts")
def drafts() -> list[dict[str, Any]]:
    return db.list_drafts()


@app.put("/api/drafts/{draft_id}")
def edit_draft(draft_id: int, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    d = db.get_draft(draft_id)
    if not d:
        raise HTTPException(404, "draft not found")
    if d["status"] == "drafted":
        raise HTTPException(409, "already in Gmail; edit it there")
    fields = {k: payload[k] for k in ("subject", "body", "recipient") if isinstance(payload.get(k), str)}
    if "recipient" in fields:
        found = contacts.extract_emails(fields["recipient"])
        if not found:
            raise HTTPException(400, "recipient is not a valid email")
        fields["recipient"] = found[0]
    if fields:
        db.update_draft(draft_id, **fields)
    return db.get_draft(draft_id) or {}


@app.post("/api/drafts/{draft_id}/gmail")
async def to_gmail(draft_id: int, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    res = await run_in_threadpool(pipeline.push_to_gmail, draft_id, bool(payload.get("force")))
    if not res.get("ok"):
        raise HTTPException(409, res.get("message", "failed"))
    return res


@app.get("/api/drafts/{draft_id}/resume.pdf")
def resume_pdf(draft_id: int) -> FileResponse:
    d = db.get_draft(draft_id)
    if not d or not Path(d["resume_path"]).exists():
        raise HTTPException(404, "resume not found")
    name = (d.get("resume_meta") or {}).get("filename") or Path(d["resume_path"]).name
    return FileResponse(d["resume_path"], media_type="application/pdf", filename=name,
                        content_disposition_type="inline")


# --------------------------------------------------------------------------- settings / health
@app.get("/api/health")
async def health() -> dict[str, Any]:
    def check_llm() -> dict[str, Any]:
        try:
            llm.generate("Reply with the single word OK.", max_tokens=10, use_cache=False)
            return {"ok": True, "models": settings().llm_models, "keys": len(settings().gemini_keys)}
        except llm.LLMUnavailable as e:
            return {"ok": False, "error": str(e)}
    return {"gemini": await run_in_threadpool(check_llm), "gmail": await run_in_threadpool(gmail.check_login)}


@app.get("/api/config")
def config() -> dict[str, Any]:
    return {"path": str(settings().path), "text": settings().path.read_text(encoding="utf-8")}


@app.post("/api/blocklist")
def block(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    found = contacts.extract_emails(payload.get("email") or "")
    if not found:
        raise HTTPException(400, "not a valid email")
    db.block_email(found[0], payload.get("reason") or "")
    return {"ok": True, "email": found[0]}


# --------------------------------------------------------------------------- static frontend
app.mount("/", StaticFiles(directory=STATIC, html=True), name="ui")


def serve(port: int | None = None, open_browser: bool = True) -> None:
    import uvicorn
    host = settings().get("web.host", "127.0.0.1")
    port = port or int(settings().get("web.port", 8000))
    url = f"http://{host}:{port}"
    print(f"JobPilot dashboard: {url}  (data: {ROOT / 'data'})")
    if open_browser:
        import threading
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="warning")
