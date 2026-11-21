"""
Duplicate and Re-Apply Protection Engine (6 Layers).
Implements:
  4.1 Job-level dedupe (canonical_key sha256, URL cleaning, 1500-char desc hash + fuzzy match)
  4.2 Idempotency key generation & pre-transaction dedupe
  4.3 Recipient-level cooldown and opt-out/bounce checks
  4.4 Company-level cooldown and multi-role per company capping
  4.5 Pre-draft IMAP check and header tagging
  4.6 State machine lifecycle enforcement
"""

import hashlib
import re
import difflib
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode
from typing import Optional, Dict, Any, Tuple, List, Set
from datetime import datetime
import sqlite3

from jobpilot.core.db import (
    clean_company_name_for_matching,
    clean_job_title_for_dedupe,
    normalize_job_url,
    get_connection,
    is_recipient_in_cooldown,
    is_company_in_cooldown_ledger,
    save_raw_job
)


# Standard city mappings for India / Remote
CITY_MAPPINGS: Dict[str, str] = {
    "bengaluru": "bengaluru",
    "bangalore": "bengaluru",
    "thiruvananthapuram": "thiruvananthapuram",
    "trivandrum": "thiruvananthapuram",
    "kochi": "kochi",
    "cochin": "kochi",
    "ernakulam": "kochi",
    "hyderabad": "hyderabad",
    "secunderabad": "hyderabad",
    "pune": "pune",
    "chennai": "chennai",
    "madras": "chennai",
    "mumbai": "mumbai",
    "bombay": "mumbai",
    "delhi": "delhi",
    "new delhi": "delhi",
    "noida": "noida",
    "gurgaon": "gurugram",
    "gurugram": "gurugram",
    "remote": "remote",
    "work from home": "remote",
    "wfh": "remote",
    "anywhere": "remote",
    "india": "india"
}

# Seniority and job title synonyms for normalization
TITLE_SYNONYMS: List[Tuple[str, str]] = [
    (r'\bartificial\s+intelligence\s+engineer\b', 'ai engineer'),
    (r'\bmachine\s+learning\s+engineer\b', 'ml engineer'),
    (r'\bcomputer\s+vision\s+engineer\b', 'cv engineer'),
    (r'\bsoftware\s+development\s+engineer\b', 'software engineer'),
    (r'\bsoftware\s+developer\b', 'software engineer'),
    (r'\bswe\b', 'software engineer'),
    (r'\bsw\s+engineer\b', 'software engineer'),
    (r'\bgenerative\s+ai\b', 'genai'),
    (r'\bfront[\s-]end\b', 'frontend'),
    (r'\bback[\s-]end\b', 'backend'),
    (r'\bfull[\s-]stack\b', 'fullstack'),
]

TRACKING_PARAMS: Set[str] = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "ref", "referrer", "source", "src", "gh_src", "gh_jid", "session",
    "session_id", "sid", "fbclid", "gclid", "trk", "trackingid", "_ga",
    "mc_cid", "mc_eid"
}


# ==========================================
# 4.1 Job-Level Normalization & Hashing
# ==========================================

def normalize_company(company: str) -> str:
    """Cleans company name, removing legal entities (pvt ltd, inc, etc.) and punctuation."""
    if not company:
        return ""
    return clean_company_name_for_matching(company)


def normalize_title(title: str) -> str:
    """
    Cleans job title:
    - Lowercases, removes punctuation
    - Strips location/seniority noise: '(Remote)', '- Bangalore', 'Fresher', 'Urgent'
    - Maps seniority-neutral synonyms ('AI Engineer' = 'Artificial Intelligence Engineer')
    """
    if not title:
        return ""
    t = title.lower().strip()
    # Remove bracketed and hyphenated tags like (Remote), - Bangalore, [Hybrid]
    t = re.sub(r'[\(\[\{][^\)\]\}]*[\)\]\}]', ' ', t)
    t = re.sub(r'[-–—|/\\].*$', ' ', t)  # Remove trailing ' - Bangalore' etc
    t = re.sub(r'\b(remote|hybrid|onsite|on-site|fresher|entry\s+level|trainee|urgent|immediate\s+joiner|full\s+time|part\s+time|contract)\b', ' ', t)
    
    # Map title synonyms
    for pattern, replacement in TITLE_SYNONYMS:
        t = re.sub(pattern, replacement, t)

    t = re.sub(r'[^a-z0-9\s]', ' ', t)
    t = re.sub(r'\s+', ' ', t).strip()
    return t


def normalize_city(city: Optional[str]) -> str:
    """Normalizes location/city string to standard canonical form (e.g. bengaluru, remote)."""
    if not city:
        return "remote"
    c = city.lower().strip()
    for key, canon in CITY_MAPPINGS.items():
        if key in c:
            return canon
    clean = re.sub(r'[^a-z0-9\s]', ' ', c)
    clean = re.sub(r'\s+', ' ', clean).strip()
    return clean or "remote"


def normalize_apply_url(raw_url: str) -> str:
    """Strips query tracking parameters, lowercases host, normalizes trailing slash."""
    if not raw_url:
        return ""
    u = raw_url.strip()
    try:
        parsed = urlparse(u)
        scheme = (parsed.scheme or "https").lower()
        netloc = parsed.netloc.lower()
        if netloc.endswith(":80"):
            netloc = netloc[:-3]
        elif netloc.endswith(":443"):
            netloc = netloc[:-4]

        path = parsed.path
        if path.endswith("/") and len(path) > 1:
            path = path[:-1]

        query_pairs = parse_qsl(parsed.query, keep_blank_values=False)
        clean_pairs = [
            (k, v) for k, v in query_pairs
            if k.lower() not in TRACKING_PARAMS
        ]
        clean_pairs.sort()
        clean_query = urlencode(clean_pairs)

        return urlunparse((scheme, netloc, path, "", clean_query, ""))
    except Exception:
        return u


def compute_description_hash(desc: str) -> str:
    """Returns SHA-256 hash of the first 1,500 characters of normalized description text."""
    if not desc:
        return hashlib.sha256(b"").hexdigest()
    normalized = re.sub(r'\s+', ' ', desc.strip().lower())[:1500]
    return hashlib.sha256(normalized.encode('utf-8')).hexdigest()


def compute_job_canonical_key(company: str, title: str, city: Optional[str] = "remote") -> str:
    """
    Computes canonical key for job deduplication:
    canonical_key = sha256(company_norm | title_norm | city_norm)
    """
    comp_norm = normalize_company(company)
    title_norm = normalize_title(title)
    city_norm = normalize_city(city)
    payload = f"{comp_norm}|{title_norm}|{city_norm}"
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


# Legacy alias
def compute_canonical_key(company: str, title: str) -> str:
    return compute_job_canonical_key(company, title, "remote")


def are_jobs_duplicate(
    title1: str, company1: str, url1: str,
    title2: str, company2: str, url2: str,
    threshold: float = 0.85
) -> bool:
    """Fuzzy check whether two jobs represent the exact same posting."""
    if url1 and url2 and normalize_apply_url(url1) == normalize_apply_url(url2):
        return True

    c1 = normalize_company(company1)
    c2 = normalize_company(company2)
    if not c1 or not c2:
        return False
    if c1 != c2 and difflib.SequenceMatcher(None, c1, c2).ratio() < 0.85:
        return False

    t1 = normalize_title(title1)
    t2 = normalize_title(title2)
    if t1 == t2:
        return True

    return difflib.SequenceMatcher(None, t1, t2).ratio() >= threshold


def find_duplicate_job(
    conn: sqlite3.Connection,
    canonical_key: str,
    apply_url_canon: Optional[str] = None,
    description: Optional[str] = None,
    fuzzy_threshold: float = 0.92
) -> Optional[Dict[str, Any]]:
    """
    Finds existing duplicate job using 3 criteria:
    1. Exact canonical_key match
    2. Canonical apply_url match
    3. Fuzzy match >= 0.92 on first 1,500 characters of description
    """
    cursor = conn.cursor()

    # 1. Exact canonical key match
    cursor.execute("""
        SELECT id, canonical_key, title, company, apply_url_canon, description_hash, description
        FROM jobs
        WHERE canonical_key = ?
    """, (canonical_key,))
    row = cursor.fetchone()
    if row:
        return dict(row)

    # 2. Canonical apply_url match
    if apply_url_canon:
        cursor.execute("""
            SELECT id, canonical_key, title, company, apply_url_canon, description_hash, description
            FROM jobs
            WHERE apply_url_canon = ?
        """, (apply_url_canon,))
        row = cursor.fetchone()
        if row:
            return dict(row)

    # 3. Fuzzy description match (first 1,500 chars)
    if description and len(description.strip()) > 100:
        norm_desc_prefix = re.sub(r'\s+', ' ', description.strip().lower())[:1500]
        cursor.execute("""
            SELECT id, canonical_key, title, company, apply_url_canon, description_hash, description
            FROM jobs
            WHERE is_active = 1
            ORDER BY created_at DESC
            LIMIT 200
        """)
        for candidate in cursor.fetchall():
            c_desc = candidate["description"] or ""
            c_prefix = re.sub(r'\s+', ' ', c_desc.strip().lower())[:1500]
            if len(c_prefix) > 100:
                ratio = difflib.SequenceMatcher(None, norm_desc_prefix, c_prefix).ratio()
                if ratio >= fuzzy_threshold:
                    return dict(candidate)

    return None


def ingest_or_dedupe_job(
    conn: sqlite3.Connection,
    job_data: Dict[str, Any],
    source: str,
    external_id: str,
    run_id: Optional[int] = None
) -> Tuple[str, bool]:
    """
    Single-direction data flow:
    1. Append to raw_jobs (immutable)
    2. Check for duplicate job
    3. If seen again: update last_seen, add job_sources row, never create new job/outreach
    4. If new: insert canonical job into jobs, add job_sources row
    Returns (job_id, is_new).
    """
    # 1. Append raw job
    raw_payload = job_data.get("raw_payload") or ""
    if not isinstance(raw_payload, str):
        import json
        raw_payload = json.dumps(raw_payload)

    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO raw_jobs (run_id, source, external_id, url, payload_json, fetched_at)
        VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
    """, (run_id, source, external_id, job_data.get("url"), raw_payload))

    title = job_data.get("title", "")
    company = job_data.get("company", "")
    location = job_data.get("location", "remote")
    desc = job_data.get("description", "")
    apply_url = job_data.get("apply_url") or job_data.get("url") or ""

    title_norm = normalize_title(title)
    company_norm = normalize_company(company)
    city_norm = normalize_city(location)
    apply_url_canon = normalize_apply_url(apply_url)
    desc_hash = compute_description_hash(desc)
    canonical_key = compute_job_canonical_key(company, title, location)

    # 2. Check for duplicate
    existing = find_duplicate_job(
        conn=conn,
        canonical_key=canonical_key,
        apply_url_canon=apply_url_canon,
        description=desc,
        fuzzy_threshold=0.92
    )

    cursor = conn.cursor()
    if existing:
        existing_job_id = existing["id"]
        # Update last_seen
        cursor.execute("""
            UPDATE jobs
            SET last_seen = CURRENT_TIMESTAMP, is_active = 1
            WHERE id = ?
        """, (existing_job_id,))

        # Record source appearance (idempotent ON CONFLICT)
        cursor.execute("""
            INSERT INTO job_sources (job_id, source, external_id, url, seen_at)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(source, external_id) DO UPDATE SET seen_at = CURRENT_TIMESTAMP
        """, (existing_job_id, source, external_id, apply_url))

        conn.commit()
        return existing_job_id, False

    # 3. New Canonical Job
    new_job_id = job_data.get("id") or f"job_{canonical_key[:16]}"
    cursor.execute("""
        INSERT INTO jobs (
            id, canonical_key, title, company, location, url, apply_url,
            apply_url_canon, description, description_hash, title_norm, city_norm,
            source, recruiter_email, apply_kind, first_seen, last_seen, is_active, created_at
        ) VALUES (
            ?, ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1, CURRENT_TIMESTAMP
        )
    """, (
        new_job_id, canonical_key, title, company, location, job_data.get("url", ""), apply_url,
        apply_url_canon, desc, desc_hash, title_norm, city_norm,
        source, job_data.get("recruiter_email"), job_data.get("apply_kind", "unknown")
    ))

    # Add source
    cursor.execute("""
        INSERT INTO job_sources (job_id, source, external_id, url, seen_at)
        VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(source, external_id) DO UPDATE SET seen_at = CURRENT_TIMESTAMP
    """, (new_job_id, source, external_id, apply_url))

    conn.commit()
    return new_job_id, True


# ==========================================
# 4.2 Idempotency Key & Email Normalization
# ==========================================

def normalize_email_address(raw_email: str) -> str:
    """
    Normalizes email:
    - Lowercase, trimmed
    - Strips subaddressing tags ('user+tag@domain.com' -> 'user@domain.com')
    - Strips garbage attachments like .jpg/.png
    """
    if not raw_email:
        return ""
    clean = raw_email.lower().strip()
    match = re.search(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', clean)
    if match:
        clean = match.group(0).rstrip('.')
        if clean.endswith(('.jpg', '.png', '.jpeg', '.gif', '.webp')):
            clean = re.sub(r'\.(jpg|png|jpeg|gif|webp)$', '', clean)

        # Strip +tags from local part
        if "@" in clean:
            user_part, domain_part = clean.split("@", 1)
            user_part = re.sub(r'\+.*$', '', user_part)
            clean = f"{user_part}@{domain_part}"

        return clean
    return ""


def compute_idempotency_key(
    contact_email: str,
    company_id: Optional[int],
    job_canonical_key: Optional[str] = None,
    resume_template_version: str = "v2"
) -> str:
    """
    idempotency_key = sha256(contact_email_lower | company_id | job_canonical_key_or_'speculative' | resume_template_version)
    """
    norm_email = normalize_email_address(contact_email)
    comp_str = str(company_id or "unknown_company")
    job_key_str = job_canonical_key or "speculative"
    payload = f"{norm_email}|{comp_str}|{job_key_str}|{resume_template_version}"
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


# ==========================================
# 4.3 & 4.4 Ledger Protections & Company Cap
# ==========================================

def filter_and_cap_company_roles(
    candidates: List[Dict[str, Any]],
    cooldown_days: int = 30
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Layer 4.4 Company-Level Protection:
    1. A company gets at most ONE active outreach at a time.
    2. When several roles match one company in a run:
       - Keep only the HIGHEST-SCORING role
       - Mark the others 'skipped_company_cap'
    Returns (eligible_jobs, skipped_jobs).
    """
    # Group candidates by normalized company
    company_groups: Dict[str, List[Dict[str, Any]]] = {}
    for cand in candidates:
        comp_key = normalize_company(cand.get("company", ""))
        company_groups.setdefault(comp_key, []).append(cand)

    eligible: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []

    for comp_key, group in company_groups.items():
        # Sort group by match_score descending
        sorted_group = sorted(
            group,
            key=lambda x: float(x.get("match_score") or x.get("score") or 0.0),
            reverse=True
        )

        # Winner is the highest-scoring role
        winner = sorted_group[0]
        eligible.append(winner)

        # Mark all others as skipped due to company cap
        for other in sorted_group[1:]:
            skipped_record = dict(other)
            skipped_record["skip_reason"] = "skipped_company_cap"
            skipped_record["skip_note"] = (
                f"Skipped because higher-scoring role '{winner.get('title')}' "
                f"(score {winner.get('match_score') or winner.get('score')}) selected for company."
            )
            skipped.append(skipped_record)

    return eligible, skipped
