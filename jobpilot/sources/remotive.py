"""Remotive public API (remote jobs). Kept only when the allowed region includes India / worldwide."""
from __future__ import annotations

from typing import Callable, Iterator

from ..config import settings
from ..http import fetch
from ..screening import title_check
from .common import html_to_text

NAME = "remotive"
API = "https://remotive.com/api/remote-jobs"


def fetch_jobs(log: Callable[[str], None], known: set[str] | None = None) -> Iterator[dict]:
    known = known or set()
    for cat in settings().get("sources.remotive.categories", ["software-dev", "data"]):
        r = fetch(API, params={"category": cat, "limit": 150}, json=True)
        if r is None or r.status_code != 200:
            log(f"remotive: category {cat} failed")
            continue
        for it in r.json().get("jobs", []):
            title = it.get("title", "")
            sid = str(it.get("id"))
            if sid in known or not title_check(title)[0]:
                continue
            region = (it.get("candidate_required_location") or "").strip()
            yield {
                "source": NAME, "source_id": sid, "url": it.get("url"), "title": title.strip(),
                "company": (it.get("company_name") or "").strip(),
                "location": f"Remote ({region or 'Worldwide'})",
                "description": html_to_text(it.get("description")),
                "posted_at": (it.get("publication_date") or "")[:10],
            }

