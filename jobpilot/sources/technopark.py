"""Technopark Thiruvananthapuram: public JSON list + job detail pages (which carry the HR email)."""
from __future__ import annotations

import json
from typing import Callable, Iterator

from bs4 import BeautifulSoup

from ..config import settings
from ..http import fetch
from ..screening import title_check
from .common import html_to_text

NAME = "technopark"
LIST_URL = "https://technopark.in/api/paginated-jobs"
DETAIL_URL = "https://technopark.in/job-details/{id}"


def fetch_jobs(log: Callable[[str], None], known: set[str] | None = None) -> Iterator[dict]:
    max_pages = int(settings().get("sources.technopark.max_pages", 20))
    known = known or set()
    for page in range(1, max_pages + 1):
        r = fetch(LIST_URL, params={"page": page, "search": "", "type": ""}, json=True)
        if r is None or r.status_code != 200:
            log(f"technopark: list page {page} failed")
            break
        data = r.json()
        items = data.get("data") or []
        for item in items:
            title = (item.get("job_title") or "").strip()
            ok, _, _ = title_check(title)
            sid = str(item.get("id"))
            if not ok or sid in known:
                continue
            job = _detail(item)
            if job:
                yield job
        if page >= int(data.get("last_page") or page) or not items:
            break


def _detail(item: dict) -> dict | None:
    url = DETAIL_URL.format(id=item["id"])
    r = fetch(url)
    company = (item.get("company") or {}).get("company", "").strip()
    base = {
        "source": NAME, "source_id": str(item["id"]), "url": url,
        "title": item.get("job_title", "").strip(), "company": company,
        "location": "Technopark, Thiruvananthapuram",
        "posted_at": item.get("posted_date"), "closes_at": item.get("closing_date"),
    }
    if r is None or r.status_code != 200:
        return {**base, "description": ""}
    try:
        node = BeautifulSoup(r.text, "html.parser").find(id="app")
        listing = json.loads(node["data-page"])["props"]["jobListing"]
    except (TypeError, KeyError, ValueError):
        return {**base, "description": ""}
    desc = html_to_text(listing.get("job_description"))
    skills = html_to_text(listing.get("preferred_skills"))
    comp = listing.get("company") or {}
    email = (listing.get("contact_email") or "").strip() or None
    return {
        **base,
        "company": (comp.get("company") or company).strip(),
        "company_website": comp.get("website"),
        "description": f"{desc}\n\nPreferred skills:\n{skills}".strip(),
        "hr_email": email,
        "email_source": "Technopark listing" if email else None,
    }
