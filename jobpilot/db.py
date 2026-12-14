"""SQLite storage. One small schema, no migrations framework."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .config import settings

_lock = threading.RLock()
_db_override: Path | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT NOT NULL,
    source_id     TEXT,
    url           TEXT,
    title         TEXT NOT NULL,
    company       TEXT NOT NULL,
    company_website TEXT,
    location      TEXT,
    experience    TEXT,
    description   TEXT,
    posted_at     TEXT,
    closes_at     TEXT,
    canonical_key TEXT NOT NULL UNIQUE,
    status        TEXT NOT NULL DEFAULT 'new',
    reason        TEXT,
    score         INTEGER,
    tier          TEXT,
    hr_email      TEXT,
    email_source  TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs(status);

CREATE TABLE IF NOT EXISTS drafts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id        INTEGER NOT NULL REFERENCES jobs(id),
    company_key   TEXT NOT NULL,
    recipient     TEXT NOT NULL,
    subject       TEXT NOT NULL,
    body          TEXT NOT NULL,
    resume_path   TEXT NOT NULL,
    resume_meta   TEXT,
    tailoring     TEXT,
    idem_key      TEXT NOT NULL UNIQUE,
    gmail_msg_id  TEXT,
    status        TEXT NOT NULL DEFAULT 'prepared',
    error         TEXT,
    created_at    TEXT NOT NULL,
    drafted_at    TEXT
);
CREATE INDEX IF NOT EXISTS ix_drafts_company ON drafts(company_key);

CREATE TABLE IF NOT EXISTS llm_cache (
    key TEXT PRIMARY KEY, response TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, model TEXT, ok INTEGER, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS blocklist (
    email TEXT PRIMARY KEY, reason TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS companies (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    ckey          TEXT NOT NULL UNIQUE,
    website       TEXT,
    city          TEXT,
    source        TEXT,
    profile_url   TEXT,
    listed_email  TEXT,
    contact_person TEXT,
    tags          TEXT,
    about         TEXT,
    ai_score      INTEGER,
    ai_terms      TEXT,
    hr_email      TEXT,
    email_source  TEXT,
    status        TEXT NOT NULL DEFAULT 'new',
    reason        TEXT,
    checked_at    TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_companies_status ON companies(status);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY, value TEXT
);
CREATE TABLE IF NOT EXISTS domain_contacts (
    domain TEXT PRIMARY KEY, email TEXT, source TEXT, checked_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def today() -> str:
    return datetime.now().date().isoformat()


def use_database(path: Path | None) -> None:
    """Point the module at another database file (used by tests)."""
    global _db_override
    _db_override = path


def db_path() -> Path:
    return _db_override or settings().db_path


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        conn = sqlite3.connect(path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def init() -> None:
    with connect() as c:
        c.executescript(SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(jobs)")}
        if "kind" not in cols:          # v3.1: cold outreach rows live in jobs with kind='cold'
            c.execute("ALTER TABLE jobs ADD COLUMN kind TEXT NOT NULL DEFAULT 'opening'")
        if "company_id" not in cols:
            c.execute("ALTER TABLE jobs ADD COLUMN company_id INTEGER")
        ccols = {r["name"] for r in c.execute("PRAGMA table_info(companies)")}
        if "tags" not in ccols:
            c.execute("ALTER TABLE companies ADD COLUMN tags TEXT")


def meta_get(key: str, default: str | None = None) -> str | None:
    with connect() as c:
        row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def meta_set(key: str, value: str) -> None:
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, value))


# ---------------------------------------------------------------- helpers
def company_key(name: str) -> str:
    """Normalised company identity: 'Polus Solutions (P) Ltd' -> 'polus solutions'."""
    s = (name or "").lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    stop = {"pvt", "private", "ltd", "limited", "llp", "inc", "llc", "p", "the", "co", "company",
            "technologies", "technology", "solutions", "software", "services", "india", "infotech",
            "labs", "systems", "corp", "corporation", "it", "consulting"}
    words = [w for w in s.split() if w not in stop]
    return " ".join(words) or s.strip()


def canonical_job_key(company: str, title: str) -> str:
    t = re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()
    return f"{company_key(company)}::{t}"


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


# ---------------------------------------------------------------- events
def log(message: str, level: str = "INFO") -> None:
    with connect() as c:
        c.execute("INSERT INTO events(ts, level, message) VALUES (?,?,?)", (now(), level, message[:2000]))


def recent_events(limit: int = 200, after_id: int = 0) -> list[dict[str, Any]]:
    with connect() as c:
        rows = c.execute("SELECT * FROM events WHERE id > ? ORDER BY id DESC LIMIT ?", (after_id, limit)).fetchall()
    return [dict(r) for r in reversed(rows)]


# ---------------------------------------------------------------- jobs
def upsert_job(job: dict[str, Any]) -> tuple[int, bool]:
    """Insert a job if its canonical key is new. Returns (job_id, created)."""
    key = canonical_job_key(job["company"], job["title"])
    with connect() as c:
        row = c.execute("SELECT id, description, hr_email FROM jobs WHERE canonical_key=?", (key,)).fetchone()
        if row:
            # Enrich an existing row if the new copy has more information.
            updates = {}
            if job.get("description") and len(job["description"]) > len(row["description"] or ""):
                updates["description"] = job["description"]
            if job.get("hr_email") and not row["hr_email"]:
                updates["hr_email"] = job["hr_email"]
                updates["email_source"] = job.get("email_source", job["source"])
            if updates:
                sets = ", ".join(f"{k}=?" for k in updates)
                c.execute(f"UPDATE jobs SET {sets}, updated_at=? WHERE id=?", (*updates.values(), now(), row["id"]))
            return row["id"], False
        cols = ["source", "source_id", "url", "title", "company", "company_website", "location",
                "experience", "description", "posted_at", "closes_at", "hr_email", "email_source",
                "kind", "company_id"]
        job = {"kind": "opening", **job}
        values = [job.get(k) for k in cols]
        cur = c.execute(
            f"INSERT INTO jobs({', '.join(cols)}, canonical_key, status, created_at, updated_at) "
            f"VALUES ({', '.join('?' * len(cols))}, ?, 'new', ?, ?)",
            (*values, key, now(), now()),
        )
        return int(cur.lastrowid), True


def update_job(job_id: int, **fields: Any) -> None:
    if not fields:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    with connect() as c:
        c.execute(f"UPDATE jobs SET {sets}, updated_at=? WHERE id=?", (*fields.values(), now(), job_id))


def get_job(job_id: int) -> dict[str, Any] | None:
    with connect() as c:
        return row_to_dict(c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def list_jobs(status: str | None = None, query: str | None = None, limit: int = 500,
              kind: str | None = None) -> list[dict[str, Any]]:
    sql = ("SELECT j.*, d.id AS draft_id, d.status AS draft_status FROM jobs j "
           "LEFT JOIN drafts d ON d.id = (SELECT MAX(id) FROM drafts WHERE job_id=j.id) WHERE 1=1")
    args: list[Any] = []
    if status:
        statuses = status.split(",")
        sql += f" AND j.status IN ({','.join('?' * len(statuses))})"
        args += statuses
    if kind:
        sql += " AND j.kind=?"
        args.append(kind)
    if query:
        sql += " AND (j.title LIKE ? OR j.company LIKE ? OR j.location LIKE ?)"
        args += [f"%{query}%"] * 3
    sql += " ORDER BY COALESCE(j.score, -1) DESC, j.id DESC LIMIT ?"
    args.append(limit)
    with connect() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def jobs_with_status(*statuses: str) -> list[dict[str, Any]]:
    with connect() as c:
        rows = c.execute(
            f"SELECT * FROM jobs WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY score DESC, id",
            statuses).fetchall()
    return [dict(r) for r in rows]


def status_counts(kind: str = "opening") -> dict[str, int]:
    with connect() as c:
        rows = c.execute("SELECT status, COUNT(*) n FROM jobs WHERE kind=? GROUP BY status", (kind,)).fetchall()
    return {r["status"]: r["n"] for r in rows}


# ---------------------------------------------------------------- companies (cold outreach)
COMPANY_COLS = ["name", "website", "city", "source", "profile_url", "listed_email", "contact_person", "tags"]


def upsert_company(rec: dict[str, Any]) -> tuple[int, bool]:
    """Insert a company by normalised name; fill in missing fields on an existing row."""
    key = company_key(rec["name"])
    if not key:
        return 0, False
    with connect() as c:
        row = c.execute("SELECT * FROM companies WHERE ckey=?", (key,)).fetchone()
        if row:
            updates = {k: rec[k] for k in COMPANY_COLS[1:] if rec.get(k) and not row[k]}
            if rec.get("source") and rec["source"] not in (row["source"] or ""):
                updates["source"] = f"{row['source']}, {rec['source']}" if row["source"] else rec["source"]
            if updates:
                c.execute(f"UPDATE companies SET {', '.join(f'{k}=?' for k in updates)}, updated_at=? WHERE id=?",
                          (*updates.values(), now(), row["id"]))
            return int(row["id"]), False
        cur = c.execute(
            f"INSERT INTO companies({', '.join(COMPANY_COLS)}, ckey, status, created_at, updated_at) "
            f"VALUES ({', '.join('?' * len(COMPANY_COLS))}, ?, 'new', ?, ?)",
            (*[rec.get(k) for k in COMPANY_COLS], key, now(), now()))
        return int(cur.lastrowid), True


def update_company(company_id: int, **fields: Any) -> None:
    if fields:
        with connect() as c:
            c.execute(f"UPDATE companies SET {', '.join(f'{k}=?' for k in fields)}, updated_at=? WHERE id=?",
                      (*fields.values(), now(), company_id))


def get_company(company_id: int) -> dict[str, Any] | None:
    with connect() as c:
        return row_to_dict(c.execute("SELECT * FROM companies WHERE id=?", (company_id,)).fetchone())


def list_companies(status: str | None = None, query: str | None = None, limit: int = 1000) -> list[dict[str, Any]]:
    sql = "SELECT * FROM companies WHERE 1=1"
    args: list[Any] = []
    if status:
        sts = status.split(",")
        sql += f" AND status IN ({','.join('?' * len(sts))})"
        args += sts
    if query:
        sql += " AND (name LIKE ? OR city LIKE ? OR ai_terms LIKE ?)"
        args += [f"%{query}%"] * 3
    sql += " ORDER BY COALESCE(ai_score, -1) DESC, name LIMIT ?"
    args.append(limit)
    with connect() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def company_counts() -> dict[str, int]:
    with connect() as c:
        rows = c.execute("SELECT status, COUNT(*) n FROM companies GROUP BY status").fetchall()
    return {r["status"]: r["n"] for r in rows}


# ---------------------------------------------------------------- drafts
def save_draft(rec: dict[str, Any]) -> int:
    with connect() as c:
        existing = c.execute("SELECT id FROM drafts WHERE idem_key=?", (rec["idem_key"],)).fetchone()
        cols = ["job_id", "company_key", "recipient", "subject", "body", "resume_path",
                "resume_meta", "tailoring", "idem_key", "status"]
        vals = [rec.get(k) if not isinstance(rec.get(k), (dict, list)) else json.dumps(rec[k]) for k in cols]
        if existing:
            c.execute(f"UPDATE drafts SET {', '.join(f'{k}=?' for k in cols)}, error=NULL WHERE id=?",
                      (*vals, existing["id"]))
            return int(existing["id"])
        cur = c.execute(f"INSERT INTO drafts({', '.join(cols)}, created_at) VALUES ({', '.join('?' * len(cols))}, ?)",
                        (*vals, now()))
        return int(cur.lastrowid)


def update_draft(draft_id: int, **fields: Any) -> None:
    sets = ", ".join(f"{k}=?" for k in fields)
    with connect() as c:
        c.execute(f"UPDATE drafts SET {sets} WHERE id=?", (*fields.values(), draft_id))


def get_draft(draft_id: int) -> dict[str, Any] | None:
    with connect() as c:
        d = row_to_dict(c.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone())
    if d:
        for k in ("resume_meta", "tailoring"):
            d[k] = json.loads(d[k]) if d.get(k) else None
    return d


def latest_draft_for_job(job_id: int) -> dict[str, Any] | None:
    with connect() as c:
        row = c.execute("SELECT id FROM drafts WHERE job_id=? ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
    return get_draft(row["id"]) if row else None


def list_drafts(limit: int = 300) -> list[dict[str, Any]]:
    with connect() as c:
        rows = c.execute(
            "SELECT d.id, d.job_id, d.recipient, d.subject, d.status, d.error, d.created_at, d.drafted_at, "
            "d.resume_path, j.title, j.company, j.score, j.kind FROM drafts d JOIN jobs j ON j.id=d.job_id "
            "ORDER BY d.id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def drafts_today(kind: str | None = None) -> int:
    with connect() as c:
        return c.execute("SELECT COUNT(*) FROM drafts d JOIN jobs j ON j.id=d.job_id WHERE d.status='drafted' "
                         "AND d.drafted_at >= ? AND (? IS NULL OR j.kind=?)", (today(), kind, kind)).fetchone()[0]


def company_recently_contacted(ckey: str, recipient: str, days: int, exclude_job: int | None = None) -> str | None:
    """Returns a reason string if this company/recipient already got a Gmail draft inside the window."""
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    with connect() as c:
        row = c.execute(
            "SELECT d.drafted_at, j.title, d.recipient, d.company_key FROM drafts d JOIN jobs j ON j.id=d.job_id "
            "WHERE d.status='drafted' AND d.drafted_at >= ? AND (d.company_key=? OR lower(d.recipient)=lower(?)) "
            "AND (? IS NULL OR d.job_id != ?) ORDER BY d.drafted_at DESC LIMIT 1",
            (since, ckey, recipient, exclude_job, exclude_job)).fetchone()
    if row:
        return f"already drafted to {row['recipient']} on {row['drafted_at'][:10]} ({row['title']})"
    return None


# ---------------------------------------------------------------- blocklist / contacts cache
def is_blocked(email: str) -> bool:
    with connect() as c:
        return c.execute("SELECT 1 FROM blocklist WHERE email=lower(?)", (email,)).fetchone() is not None


def block_email(email: str, reason: str = "") -> None:
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO blocklist(email, reason, created_at) VALUES (lower(?),?,?)",
                  (email, reason, now()))


def cached_domain_contact(domain: str, max_age_days: int = 30) -> dict[str, Any] | None:
    since = (datetime.now() - timedelta(days=max_age_days)).isoformat(timespec="seconds")
    with connect() as c:
        return row_to_dict(c.execute("SELECT * FROM domain_contacts WHERE domain=? AND checked_at >= ?",
                                     (domain, since)).fetchone())


def save_domain_contact(domain: str, email: str | None, source: str) -> None:
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO domain_contacts(domain, email, source, checked_at) VALUES (?,?,?,?)",
                  (domain, email, source, now()))


# ---------------------------------------------------------------- llm bookkeeping
def llm_cache_get(key: str) -> str | None:
    with connect() as c:
        row = c.execute("SELECT response FROM llm_cache WHERE key=?", (key,)).fetchone()
    return row["response"] if row else None


def llm_cache_put(key: str, response: str) -> None:
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO llm_cache(key, response, created_at) VALUES (?,?,?)", (key, response, now()))


def llm_record(model: str, ok: bool) -> None:
    with connect() as c:
        c.execute("INSERT INTO llm_calls(day, model, ok, created_at) VALUES (?,?,?,?)", (today(), model, int(ok), now()))


def llm_calls_today() -> int:
    with connect() as c:
        return c.execute("SELECT COUNT(*) FROM llm_calls WHERE day=?", (today(),)).fetchone()[0]
