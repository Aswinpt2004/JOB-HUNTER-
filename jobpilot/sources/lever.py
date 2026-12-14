"""Lever public postings API for configured companies."""
from __future__ import annotations

from typing import Callable, Iterator

from ..config import settings
from ..http import fetch
from ..screening import title_check

NAME = "lever"


def fetch_jobs(log: Callable[[str], None], known: set[str] | None = None) -> Iterator[dict]:
    known = known or set()
    for board in settings().get("sources.lever.boards", []):
        r = fetch(f"https://api.lever.co/v0/postings/{board}", params={"mode": "json"}, json=True)
        if r is None or r.status_code != 200:
            log(f"lever: board '{board}' failed")
            continue
        for it in r.json():
            title = it.get("text", "")
            sid = f"{board}:{it.get('id')}"
            if sid in known or not title_check(title)[0]:
                continue
            cats = it.get("categories") or {}
            lists = "\n".join(f"{l.get('text')}:\n{l.get('content')}" for l in it.get("lists", []))
            yield {
                "source": NAME, "source_id": sid, "url": it.get("hostedUrl"), "title": title.strip(),
                "company": board.replace("-", " ").title(),
                "company_website": f"https://www.{board}.com",
                "location": cats.get("location", ""),
                "description": f"{it.get('descriptionPlain', '')}\n{lists}\n{it.get('additionalPlain', '')}",
            }
