"""Cold outreach: build a directory of AI/ML companies, find their HR email, and queue a speculative
application (tailored resume + cold email) even when they have no matching opening posted.

  discover()  Technopark directory API, Infopark company profiles, companies seen in job listings,
              the old v2 company list, data/ai_hr_contacts.csv, config seeds          (cheap)
  check(n)    visit each company's website: does it do AI/ML? what does it do? HR email?  (n per run)
  queue(n)    turn the best checked companies into cold applications (jobs with kind='cold')
"""
from __future__ import annotations

import csv
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from . import contacts, db
from .config import ROOT, settings
from .http import fetch

FREE_MAIL = {"gmail.com", "yahoo.com", "yahoo.co.in", "outlook.com", "hotmail.com", "rediffmail.com",
             "live.com", "icloud.com", "protonmail.com", "zoho.com", "ymail.com"}

# (pattern, weight) - what an AI/ML company's website says about itself
AI_TERMS: list[tuple[str, str, int]] = [
    ("machine learning", r"machine[\s-]learning", 3),
    ("artificial intelligence", r"artificial\s+intelligence", 3),
    ("computer vision", r"computer\s+vision", 4),
    ("deep learning", r"deep\s+learning", 3),
    ("generative AI", r"generative\s+ai|\bgen\s*ai\b", 4),
    ("LLMs", r"\bllms?\b|large\s+language\s+models?", 4),
    ("NLP", r"\bnlp\b|natural\s+language", 3),
    ("data science", r"data\s+scien", 3),
    ("AI/ML", r"\bai\s*/\s*ml\b|\bai\s*&\s*ml\b|\bml\s*/\s*ai\b", 3),
    ("AI solutions", r"\bai[\s-](powered|driven|based|solutions?|products?|platforms?|agents?|first|native)\b", 3),
    ("agentic AI", r"agentic|ai\s+agents?", 3),
    ("RAG", r"\brag\b|retrieval[\s-]augmented", 3),
    ("chatbots", r"chatbots?|conversational\s+ai|voice\s*bots?", 2),
    ("image/video analytics", r"video\s+analytics|image\s+(processing|recognition|analytics)|object\s+detection", 3),
    ("predictive analytics", r"predictive\s+(analytics|models?)", 2),
    ("neural networks", r"neural\s+networks?", 2),
    ("MLOps", r"\bmlops\b", 1),
    ("data analytics", r"data\s+analytics|big\s+data|data\s+engineering", 1),
    ("robotics/drones", r"robotics|\bdrones?\b|\buav\b|autonomous", 2),
    ("IoT/edge AI", r"edge\s+ai|\biot\b", 1),
    ("healthcare AI", r"medical\s+imaging|healthcare\s+ai|clinical\s+ai|radiology", 3),
    ("OCR/document AI", r"\bocr\b|document\s+(ai|intelligence|extraction)|intelligent\s+document", 3),
]
NAME_HINT = re.compile(r"\bai\b|intelligen|analytic|\bdata\b|vision|robot|\bml\b|neural|cognit|deep|\blabs?\b", re.I)


def _cfg(key: str, default: Any) -> Any:
    return settings().get(f"cold_outreach.{key}", default)


def log(msg: str, level: str = "INFO") -> None:
    print(f"[{level}] {msg}", flush=True)
    db.log(msg, level)


def _domain_from_email(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    dom = email.split("@", 1)[1].strip().lower()
    return None if dom in FREE_MAIL else dom


def _clean_name(name: str) -> str:
    name = re.sub(r"\s+", " ", (name or "").replace(" ", " ")).strip()
    while name.count("(") > name.count(")"):          # "Cleareye.ai (P) Ltd (" -> "Cleareye.ai (P) Ltd"
        name = name[:name.rindex("(")].strip()
    return name.strip(" ,-")


# =========================================================================== 1. discover
def _technopark() -> int:
    r = fetch("https://technopark.in/api/companies", json=True, timeout=40)
    if r is None or r.status_code != 200:
        log("companies: Technopark directory unavailable", "WARN")
        return 0
    new = 0
    for it in r.json():
        email = (it.get("company_email") or "").strip().lower() or None
        dom = _domain_from_email(email)
        _, created = db.upsert_company({
            "name": _clean_name(it.get("company_name", "")), "city": "Thiruvananthapuram",
            "source": "technopark", "listed_email": email,
            "website": f"https://{dom}" if dom else None,
            "contact_person": " - ".join(x for x in [it.get("company_contact_person"), it.get("company_designation")] if x),
        })
        new += created
    return new


def _infopark() -> int:
    """Infopark company cards carry the name, the website and service tags (e.g. 'AI', 'Machine Learning')."""
    new = 0
    seen: set[str] = set()
    for page in range(1, 40):
        r = fetch("https://infopark.in/companies", params={"page": page})
        if r is None or r.status_code != 200:
            break
        cards = BeautifulSoup(r.text, "html.parser").select("div.in-company")
        fresh = 0
        for card in cards:
            name_el = card.select_one(".comp-name")
            if not name_el:
                continue
            name = _clean_name(name_el.get_text(" ", strip=True))
            if name in seen:
                continue
            seen.add(name)
            fresh += 1
            site = card.select_one("a[title='Website'][href^='http']")
            prof = card.find("a", href=re.compile("/companies-profile/"))
            tags = [a.get_text(" ", strip=True) for a in card.select("ul.cmp-service a")]
            tags = [t for t in tags if t and not t.startswith("+")]
            _, created = db.upsert_company({
                "name": name, "city": "Kochi", "source": "infopark", "tags": ", ".join(tags),
                "website": site["href"].strip() if site else None,
                "profile_url": urljoin("https://infopark.in", prof["href"]) if prof else None})
            new += created
        if not fresh:
            break
    return new


def _from_jobs() -> int:
    """Every company seen in a job listing (even a rejected senior role) - they hire tech people."""
    new = 0
    with db.connect() as c:
        rows = c.execute("SELECT company, company_website, hr_email, location, title FROM jobs "
                         "WHERE kind='opening'").fetchall()
    for r in rows:
        dom = _domain_from_email(r["hr_email"])
        city = next((cty for k, cty in (("trivandrum", "Thiruvananthapuram"), ("thiruvananthapuram", "Thiruvananthapuram"),
                                         ("technopark", "Thiruvananthapuram"), ("thrissur", "Thrissur"),
                                         ("cherthala", "Cherthala"), ("kochi", "Kochi"), ("bengaluru", "Bangalore"),
                                         ("bangalore", "Bangalore"), ("hyderabad", "Hyderabad"), ("remote", "Remote"))
                     if k in (r["location"] or "").lower()), None)
        _, created = db.upsert_company({"name": _clean_name(r["company"]), "city": city, "source": "job listing",
                                        "listed_email": r["hr_email"],
                                        "website": r["company_website"] or (f"https://{dom}" if dom else None)})
        new += created
    return new


def _legacy_and_csv() -> int:
    if db.meta_get("companies.legacy_imported"):
        return 0
    new = 0
    legacy = ROOT / "data" / "jobpilot.db"
    if legacy.exists():
        try:
            src = sqlite3.connect(legacy)
            src.row_factory = sqlite3.Row
            emails = {r["company_id"]: r["email"] for r in src.execute(
                "SELECT company_id, email FROM contacts WHERE company_id IS NOT NULL AND domain_mx_valid=1")}
            for r in src.execute("SELECT id, name, website, city FROM companies"):
                _, created = db.upsert_company({"name": _clean_name(r["name"]), "website": r["website"],
                                                "city": r["city"], "source": "v2 list",
                                                "listed_email": emails.get(r["id"])})
                new += created
            src.close()
        except sqlite3.Error as e:
            log(f"companies: could not read the old v2 database ({e})", "WARN")
    csv_path = ROOT / "data" / "ai_hr_contacts.csv"
    if csv_path.exists():
        with open(csv_path, encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                email = (row.get("HR / careers email") or "").strip().lower() or None
                dom = _domain_from_email(email)
                city = (row.get("City") or "").split("(")[0].strip()
                _, created = db.upsert_company({"name": _clean_name(row.get("Company", "")), "city": city,
                                                "source": "ai_hr_contacts.csv", "listed_email": email,
                                                "website": f"https://{dom}" if dom else None})
                new += created
    for seed in _cfg("seed_companies", []) or []:
        _, created = db.upsert_company({"name": seed["name"], "website": seed.get("website"), "city": seed.get("city"),
                                        "source": "config seed", "listed_email": seed.get("email")})
        new += created
    db.meta_set("companies.legacy_imported", db.now())
    return new


def discover(force: bool = False) -> dict[str, int]:
    """Refresh the company directory. The park directories are re-read at most once a week."""
    out = {"jobs": _from_jobs(), "imported": _legacy_and_csv()}
    last = db.meta_get("companies.parks_refreshed")
    stale = not last or datetime.fromisoformat(last) < datetime.now() - timedelta(days=7)
    if force or stale:
        if _cfg("sources.technopark", True):
            out["technopark"] = _technopark()
        if _cfg("sources.infopark", True):
            out["infopark"] = _infopark()
        db.meta_set("companies.parks_refreshed", db.now())
    log(f"Companies: {sum(out.values())} new in the directory ({', '.join(f'{k} {v}' for k, v in out.items())})")
    return out


# =========================================================================== 2. check
def site_text(html: str) -> tuple[str, str]:
    """(about, full_text) from a web page: meta description + headings + paragraphs."""
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "svg", "nav", "footer", "form"]):
        t.decompose()
    parts: list[str] = []
    for m in soup.find_all("meta", attrs={"name": re.compile("description", re.I)}) + \
            soup.find_all("meta", attrs={"property": re.compile("og:description", re.I)}):
        if m.get("content"):
            parts.append(m["content"].strip())
    if soup.title and soup.title.string:
        parts.insert(0, soup.title.string.strip())
    for el in soup.find_all(["h1", "h2", "h3", "p", "li"]):
        t = el.get_text(" ", strip=True)
        if 25 <= len(t) <= 400 and t not in parts:
            parts.append(t)
    about = " ".join(dict.fromkeys(parts))
    return about[:2500], soup.get_text(" ", strip=True)


def ai_score(text: str, name: str = "") -> tuple[int, list[str]]:
    found = [(label, w) for label, pat, w in AI_TERMS if re.search(pat, text, re.I)]
    score = sum(w for _, w in found)
    if NAME_HINT.search(name or ""):
        score += 2
    return score, [label for label, _ in found]


def _website_from_profile(url: str) -> str | None:
    r = fetch(url)
    if r is None or r.status_code != 200:
        return None
    a = BeautifulSoup(r.text, "html.parser").select_one("a.comp-info-link[href^='http']")
    return a["href"].strip() if a else None


def _get_page(url: str) -> str | None:
    r = fetch(url, timeout=12)
    if r is None or r.status_code != 200 or "html" not in r.headers.get("content-type", "text/html"):
        return None
    return r.text


def check_company(co: dict[str, Any]) -> dict[str, Any]:
    """Visit the website (home + about + careers + contact, at most ~5 pages), score AI relevance,
    keep an 'about' text for the email, and pick the best HR email."""
    website = co.get("website")
    if not website and co.get("profile_url"):
        website = _website_from_profile(co["profile_url"])
    if not website:
        dom = _domain_from_email(co.get("listed_email"))
        website = f"https://{dom}" if dom else None
    if not website:
        return {"status": "no_website", "reason": "no website known", "website": None}
    if "://" not in website:
        website = "https://" + website
    base = re.match(r"https?://[^/]+", website).group(0)

    home = _get_page(base)
    if home is None and "://www." not in base:
        base = base.replace("://", "://www.", 1)
        home = _get_page(base)
    if home is None:
        return {"status": "no_website", "reason": "website did not load", "website": website}

    about, full = site_text(home)
    pages = [home]
    texts = [full]
    score, _ = ai_score(full + " " + (co.get("tags") or ""), co["name"])
    min_score = int(_cfg("min_ai_score", 6))
    if score < 12:                                 # not obviously AI yet: read the about/services page too
        for path in ("/about-us", "/about", "/services"):
            html = _get_page(base + path)
            if html:
                pages.append(html)
                texts.append(site_text(html)[1])
                break
    score, terms = ai_score(" ".join(texts) + " " + (co.get("tags") or ""), co["name"])
    result: dict[str, Any] = {"website": base, "about": about, "ai_score": score, "ai_terms": ", ".join(terms),
                              "checked_at": db.now()}
    if score < min_score:
        return {**result, "status": "not_ai", "reason": f"website shows little AI/ML work (score {score} < {min_score})"}

    domain = contacts.domain_of(base) or ""
    found = [e for html in pages for e in contacts.extract_emails(html)]
    for path in ("/careers", "/contact-us", "/contact"):
        if any(contacts.rank(e, domain) >= 80 for e in found if e.endswith(domain)):
            break                                  # already have hr@/careers@ on the company domain
        html = _get_page(base + path)
        if html:
            found += contacts.extract_emails(html)
    candidates = [e for e in found if e.split("@")[1].endswith(domain)]
    listed = (co.get("listed_email") or "").lower()
    if listed:
        candidates.append(listed)
    email = contacts.best_email(candidates, domain)
    if not email:
        return {**result, "status": "no_contact", "reason": "AI company, but no HR email found"}
    how = f"{co.get('source') or 'directory'} listing" if email == listed else f"website {domain}"
    return {**result, "status": "target", "hr_email": email, "email_source": how,
            "reason": f"AI score {score}: {', '.join(terms[:6])}"}


def _in_target_city(city: str | None) -> bool:
    if not city:
        return True
    low = city.lower()
    return any(p in low for p in settings().get("locations.preferred", [])) or low in ("remote",)


def check(limit: int | None = None) -> dict[str, int]:
    limit = limit or int(_cfg("check_per_run", 60))
    pending = db.list_companies(status="new", limit=5000)
    # cities outside the target list are never contacted
    for co in pending:
        if not _in_target_city(co.get("city")):
            db.update_company(co["id"], status="skipped", reason=f"{co['city']} is not a target city")
    pending = [c for c in pending if _in_target_city(c.get("city"))]
    # names that hint at AI/data first, then companies seen hiring
    pending.sort(key=lambda c: (not NAME_HINT.search(c["name"]), "job listing" not in (c.get("source") or ""),
                                c["name"]))
    out: dict[str, int] = {}

    def one(co: dict[str, Any]) -> None:
        try:
            res = check_company(co)
        except Exception as e:   # one odd website must not stop the batch
            res = {"status": "error", "reason": str(e)[:200]}
        db.update_company(co["id"], **res)
        out[res["status"]] = out.get(res["status"], 0) + 1
        if res["status"] == "target":
            log(f"Company target: {co['name']} -> {res['hr_email']} ({res['reason']})")

    # different companies = different web servers, so a few can be checked at once
    with ThreadPoolExecutor(max_workers=int(_cfg("parallel_checks", 8))) as pool:
        list(pool.map(one, pending[:limit]))
    log(f"Companies checked: {', '.join(f'{v} {k}' for k, v in out.items()) or 'none pending'}")
    return out


# =========================================================================== 3. queue
def cold_title() -> str:
    return _cfg("role_label", "AI/ML Engineer (Fresher)")


def queue_company(company_id: int) -> int:
    """Create (or reuse) the cold-application row for a company. Returns the job id."""
    co = db.get_company(company_id)
    if not co:
        raise ValueError("company not found")
    if not co.get("hr_email"):
        raise ValueError("this company has no HR email yet")
    desc = (f"Company: {co['name']} ({co.get('city') or ''})\nWebsite: {co.get('website') or ''}\n"
            f"What their website says: {co.get('about') or ''}\nAI/ML focus seen: {co.get('ai_terms') or ''}")
    job_id, created = db.upsert_job({
        "kind": "cold", "company_id": company_id, "source": "cold outreach", "source_id": f"company:{company_id}",
        "url": co.get("website"), "title": cold_title(), "company": co["name"],
        "company_website": co.get("website"), "location": co.get("city") or "", "description": desc,
        "hr_email": co["hr_email"], "email_source": co.get("email_source"),
    })
    if created or (db.get_job(job_id) or {}).get("status") in ("new", "qualified"):
        db.update_job(job_id, status="ready", score=min(100, 50 + 3 * int(co.get("ai_score") or 0)),
                      tier="cold", reason=f"cold outreach - {co.get('reason') or ''}")
    db.update_company(company_id, status="queued")
    return job_id


def queue(limit: int | None = None) -> list[int]:
    """Pick the best checked companies that we have not written to recently (and have no live opening)."""
    limit = limit if limit is not None else int(_cfg("daily_cap", 10))
    days = int(_cfg("recontact_days", 180))
    with db.connect() as c:
        open_keys = {db.company_key(r["company"]) for r in c.execute(
            "SELECT company FROM jobs WHERE kind='opening' AND status IN ('ready','prepared','drafted')")}
    picked: list[int] = []
    for co in db.list_companies(status="target"):
        if len(picked) >= limit:
            break
        if co["ckey"] in open_keys:
            db.update_company(co["id"], status="skipped", reason="already applied to an opening at this company")
            continue
        reason = db.company_recently_contacted(co["ckey"], co["hr_email"], days)
        if reason:
            db.update_company(co["id"], status="contacted", reason=reason)
            continue
        picked.append(queue_company(co["id"]))
    return picked


def add_company(name: str, website: str | None, email: str | None, city: str | None) -> int:
    cid, _ = db.upsert_company({"name": _clean_name(name), "website": website, "city": city,
                                "source": "added by you", "listed_email": (email or "").lower() or None})
    db.update_company(cid, status="new")
    co = db.get_company(cid) or {}
    res = check_company(co)
    if email and res["status"] in ("not_ai", "no_contact", "no_website"):
        # you chose this company: keep it as a target with the email you gave
        res.update(status="target", hr_email=email.lower(), email_source="added by you",
                   reason=f"added by you ({res.get('reason', '')})")
    db.update_company(cid, **res)
    return cid


def to_json(co: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in co.items() if k != "about"} | {"about": (co.get("about") or "")[:600]}

