"""Greenhouse public job boards for configured companies."""
from __future__ import annotations

from typing import Callable, Iterator

from ..config import settings
from ..http import fetch
from ..screening import title_check
from .common import html_to_text

NAME = "greenhouse"


def fetch_jobs(log: Callable[[str], None], known: set[str] | None = None) -> Iterator[dict]:
    known = known or set()
    for board in settings().get("sources.greenhouse.boards", []):
        r = fetch(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs", params={"content": "true"}, json=True)
        if r is None or r.status_code != 200:
            log(f"greenhouse: board '{board}' failed")
            continue
        for it in r.json().get("jobs", []):
            title = it.get("title", "")
            sid = f"{board}:{it.get('id')}"
            if sid in known or not title_check(title)[0]:
                continue
            yield {
                "source": NAME, "source_id": sid, "url": it.get("absolute_url"), "title": title.strip(),
                "company": board.replace("-", " ").title(),
                "company_website": f"https://www.{board}.com",
                "location": (it.get("location") or {}).get("name", ""),
                "description": html_to_text(html_to_text(it.get("content"))),
                "posted_at": (it.get("updated_at") or "")[:10],
            }
