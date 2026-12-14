"""Find the best HR / careers email for a job: job text first, then the company's own website."""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Iterable
from urllib.parse import urljoin, urlparse

from . import db
from .config import settings
from .http import fetch

EMAIL_RE = re.compile(r"(?<![\w.+-])([a-z0-9][a-z0-9._%+-]{0,63}@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,10})(?![\w-])", re.I)
OBFUSCATED_RE = re.compile(
    r"\b([a-z0-9._%+-]+)\s*[\[\(\{]\s*at\s*[\]\)\}]\s*([a-z0-9-]+(?:\s*[\[\(\{]\s*dot\s*[\]\)\}]\s*[a-z0-9-]+)+)", re.I)
CF_RE = re.compile(r'data-cfemail="([0-9a-f]+)"', re.I)
ASSET_SUFFIX = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")
CONTACT_PATHS = ["", "/careers", "/career", "/careers/", "/jobs", "/contact", "/contact-us", "/contactus", "/about-us"]


def _decode_cf(hexstr: str) -> str:
    try:
        key = int(hexstr[:2], 16)
        return "".join(chr(int(hexstr[i:i + 2], 16) ^ key) for i in range(2, len(hexstr), 2))
    except ValueError:
        return ""


def extract_emails(text: str) -> list[str]:
    """All plausible emails in text/HTML, in order of appearance, de-duplicated."""
    if not text:
        return []
    found: list[str] = [_decode_cf(h) for h in CF_RE.findall(text)]
    found += [m.group(1) for m in EMAIL_RE.finditer(text)]
    for user, dom in OBFUSCATED_RE.findall(text):
        dom = re.sub(r"\s*[\[\(\{]\s*dot\s*[\]\)\}]\s*", ".", dom)
        found.append(f"{user}@{dom}")
    out: list[str] = []
    for e in found:
        e = e.strip().strip(".").lower()
        if not e or e in out or e.endswith(ASSET_SUFFIX) or "@" not in e:
            continue
        if re.search(r"@\d+x\.", e) or e.split("@")[1].count(".") > 4:
            continue
        out.append(e)
    return out


def is_usable(email: str) -> bool:
    email = email.lower()
    local, _, domain = email.partition("@")
    cfg = settings()
    if any(local.startswith(p) for p in cfg.get("contacts.blocked_prefixes", [])):
        return False
    if any(domain == d or domain.endswith("." + d) for d in cfg.get("contacts.blocked_domains", [])):
        return False
    if db.is_blocked(email):
        return False
    return True


def rank(email: str, company_domain: str | None = None) -> int:
    local, _, domain = email.lower().partition("@")
    score = 0
    prefs = settings().get("contacts.preferred_prefixes", [])
    if any(local == p or local.startswith(p) for p in prefs):
        score += 50
    elif local in ("info", "contact", "hello", "enquiry", "enquiries", "office", "mail"):
        score += 10
    else:
        score += 25   # a named person (e.g. priya.n@) is usually a recruiter on a job post
    if company_domain and (domain == company_domain or domain.endswith("." + company_domain)):
        score += 30
    if domain in ("gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "rediffmail.com"):
        score -= 10
    return score


@lru_cache(maxsize=2048)
def has_mx(domain: str) -> bool:
    if not settings().get("contacts.verify_mx", True):
        return True
    try:
        import dns.resolver
        return len(dns.resolver.resolve(domain, "MX", lifetime=6.0)) > 0
    except Exception:
        return False


def best_email(candidates: Iterable[str], company_domain: str | None = None) -> str | None:
    usable = [e for e in dict.fromkeys(candidates) if is_usable(e)]
    usable.sort(key=lambda e: rank(e, company_domain), reverse=True)
    for e in usable:
        if has_mx(e.split("@")[1]):
            return e
    return None


def domain_of(url: str | None) -> str | None:
    if not url:
        return None
    if "://" not in url:
        url = "http://" + url
    host = (urlparse(url).hostname or "").lower()
    host = host[4:] if host.startswith("www.") else host
    return host or None


def crawl_company_site(website: str) -> tuple[str | None, str]:
    """Look for a careers/HR email on the company's own site. Cached per domain for 30 days."""
    domain = domain_of(website)
    if not domain:
        return None, "no website"
    cached = db.cached_domain_contact(domain)
    if cached:
        return cached["email"], cached["source"] or "website (cached)"
    base = website if "://" in website else f"https://{website}"
    base = f"{urlparse(base).scheme}://{urlparse(base).netloc}"
    found: list[str] = []
    for path in CONTACT_PATHS:
        r = fetch(urljoin(base, path) if path else base, timeout=12)
        if r is None or r.status_code != 200:
            continue
        found += [e for e in extract_emails(r.text) if e.split("@")[1].endswith(domain)]
        email = best_email(found, domain)
        if email and rank(email, domain) >= 80:  # a careers/hr address on the company domain: stop early
            break
    email = best_email(found, domain)
    db.save_domain_contact(domain, email, f"website {domain}")
    return email, f"website {domain}"


def find_contact(job: dict) -> tuple[str | None, str]:
    """Returns (email, how it was found)."""
    domain = domain_of(job.get("company_website"))
    if job.get("hr_email") and is_usable(job["hr_email"]) and has_mx(job["hr_email"].split("@")[1]):
        return job["hr_email"].lower(), job.get("email_source") or "job listing"
    email = best_email(extract_emails(job.get("description") or ""), domain)
    if email:
        return email, "job description"
    if settings().get("contacts.crawl_company_website", True) and job.get("company_website"):
        email, how = crawl_company_site(job["company_website"])
        if email:
            return email, how
    return None, "no HR email found in the listing or on the company website"
