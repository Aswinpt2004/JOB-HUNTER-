"""Infopark Kochi: HTML job cards + detail pages (the detail page carries the company's apply email)."""
from __future__ import annotations

import re
from typing import Callable, Iterator

from bs4 import BeautifulSoup

from ..config import settings
from ..contacts import extract_emails, is_usable
from ..http import fetch
from ..screening import title_check
from .common import html_to_text

NAME = "infopark"
LIST_URL = "https://infopark.in/companies-job"


def fetch_jobs(log: Callable[[str], None], known: set[str] | None = None) -> Iterator[dict]:
    max_pages = int(settings().get("sources.infopark.max_pages", 20))
    known = known or set()
    seen: set[str] = set()
    for page in range(1, max_pages + 1):
        r = fetch(LIST_URL, params={"page": page})
        if r is None or r.status_code != 200:
            log(f"infopark: list page {page} failed")
            break
        soup = BeautifulSoup(r.text, "html.parser")
        cards = soup.select("div.company-area.job-area")
        new_on_page = 0
        for card in cards:
            link = card.find("a", href=re.compile(r"/jobs/"))
            title_el = card.select_one(".comp-name")
            if not link or not title_el:
                continue
            url = link["href"]
            if url in seen:
                continue
            seen.add(url)
            new_on_page += 1
            title = title_el.get_text(" ", strip=True)
            ok, _, _ = title_check(title)
            if not ok or url in known:
                continue
            comp_el = card.select_one(".job-comp-name")
            metas = [s.get_text(" ", strip=True) for s in card.select("ul.job-dtl span")]
            dates = card.get_text(" ", strip=True)
            created = re.search(r"Created Date:\s*([\w-]+)", dates)
            ends = re.search(r"End Date:\s*([\w-]+)", dates)
            yield _detail(url, title, comp_el.get_text(" ", strip=True) if comp_el else "",
                          metas, created.group(1) if created else None, ends.group(1) if ends else None)
        if new_on_page == 0:
            break


def campus_city(campus: str) -> str:
    """Infopark has campuses outside Kochi (Thrissur, Cherthala); only Kochi ones get ', Kochi'."""
    low = campus.lower()
    if "thrissur" in low:
        return f"{campus}, Thrissur"
    if "cherthala" in low:
        return f"{campus}, Cherthala"
    return f"{campus}, Kochi"


def _detail(url: str, title: str, company: str, metas: list[str], created: str | None, ends: str | None) -> dict:
    campus = metas[0] if metas else "Infopark Kochi"
    exp = next((m for m in metas[1:] if re.search(r"\d", m)), "")
    job = {
        "source": NAME, "source_id": url.rsplit("/jobs/", 1)[-1], "url": url, "title": title,
        "company": company, "location": campus_city(campus), "experience": f"{exp} years" if exp else None,
        "posted_at": created, "closes_at": ends, "description": "",
    }
    r = fetch(url)
    if r is None or r.status_code != 200:
        return job
    soup = BeautifulSoup(r.text, "html.parser")
    body = soup.select_one(".apply-box .job-description") or soup.select_one(".job-description")
    job["description"] = html_to_text(str(body)) if body else ""
    emails = [e for e in extract_emails(r.text) if is_usable(e)]
    if emails:
        job["hr_email"] = emails[0]
        job["email_source"] = "Infopark listing"
    return job
