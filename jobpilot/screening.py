"""Zero-token screening: is this job worth an application, and how good a fit is it (0-100)?"""
from __future__ import annotations

import re
from typing import Any

from .config import settings

# Skills the candidate actually has (from master_resume.json), with JD spellings.
CANDIDATE_SKILLS: dict[str, str] = {
    "python": r"\bpython\b",
    "pytorch": r"\bpytorch\b|\btorch\b",
    "tensorflow": r"\btensorflow\b|\bkeras\b",
    "opencv": r"\bopencv\b",
    "computer vision": r"computer\s+vision|\bcv\b|image\s+processing|video\s+analytics",
    "object detection": r"object\s+detection|\bdetr\b|\byolo\w*\b|detection\s+models?",
    "tracking": r"object\s+tracking|multi[-\s]?object|bytetrack|kalman",
    "deep learning": r"deep\s+learning|neural\s+networks?|\bcnn\b|transformers?",
    "machine learning": r"machine\s+learning|\bml\b|ai\s*/\s*ml",
    "llm": r"\bllms?\b|large\s+language|gpt|gemini|llama|openai",
    "genai": r"\bgen\s*ai\b|generative\s+ai",
    "rag": r"\brag\b|retrieval[-\s]augmented|vector\s+(db|database|search)|embeddings?",
    "agents": r"agentic|ai\s+agents?|\bagents?\b",
    "prompting": r"prompt\s+(engineering|design)",
    "nlp": r"\bnlp\b|natural\s+language",
    "fastapi": r"\bfastapi\b",
    "flask/django": r"\bflask\b|\bdjango\b",
    "rest api": r"\brest(ful)?\s*apis?\b|\bapis?\b",
    "sql": r"\bsql\b|postgres|mysql",
    "docker": r"\bdocker\b|container",
    "git": r"\bgit\b|github",
    "data processing": r"data\s+(pre)?processing|pandas|numpy|data\s+pipelines?",
    "document ai": r"\bocr\b|document\s+(ai|extraction|processing)|pdf\s+extraction",
    "federated/graph": r"federated|graph\s+neural|\bgnn\b",
    "react/typescript": r"\breact\b|typescript",
    "gcp": r"\bgcp\b|google\s+cloud",
}

FRESHER_SIGNAL = re.compile(
    r"fresher|freshers|entry[\s-]level|graduate|trainee|intern(ship)?\b|junior|\bjr\.?\b|associate|"
    r"\b0\s*(-|–|to)\s*[12]\s*(years?|yrs?)?\b|no\s+experience\s+required",
    re.I)

EXP_PATTERNS = [
    # "3+ years", "3 - 5 years", "3 to 5 yrs", "minimum 3 years" near "experience"
    re.compile(r"(?:minimum|min\.?|at\s+least)?\s*(\d{1,2})(?:\.\d)?\s*\+?\s*(?:-|–|to)?\s*(\d{1,2})?\s*\+?\s*"
               r"(?:years?|yrs?)(?:\s+of)?(?:\s+\w+){0,4}?\s+(?:experience|exp\b)", re.I),
    re.compile(r"(?:experience|exp)\s*(?:required|needed)?\s*[:\-]?\s*(\d{1,2})(?:\.\d)?\s*\+?\s*"
               r"(?:(?:-|–|to)\s*(\d{1,2}))?\s*(?:years?|yrs?)", re.I),
]


def _compiled(key: str) -> list[re.Pattern[str]]:
    return [re.compile(p, re.I) for p in (settings().get(key) or [])]


def title_check(title: str) -> tuple[bool, str | None, str]:
    """(ok, tier, reason). Cheap check used by sources before fetching job details."""
    t = (title or "").strip()
    for pat in _compiled("reject_title_patterns"):
        m = pat.search(t)
        if m:
            return False, None, f"title rejected ('{m.group(0).strip()}')"
    for tier in ("tier_a", "tier_b", "tier_c"):
        if any(p.search(t) for p in _compiled(f"target_roles.{tier}")):
            return True, tier, "target role"
    return False, None, "title is not an AI/ML/CV/Python role"


def min_years_required(text: str) -> int | None:
    found: list[int] = []
    for pat in EXP_PATTERNS:
        for m in pat.finditer(text or ""):
            try:
                found.append(int(m.group(1)))
            except (TypeError, ValueError):
                continue
    found = [y for y in found if y < 25]
    return min(found) if found else None


def location_ok(location: str, description: str = "") -> tuple[bool, str]:
    loc = (location or "").lower()
    excluded = [re.compile(p, re.I) for p in settings().get("locations.excluded", [])]
    preferred = [p.lower() for p in settings().get("locations.preferred", [])]
    if not loc.strip():
        return True, "no location given"
    if any(p.search(loc) for p in excluded) and "india" not in loc:
        return False, f"location '{location}' is outside the target regions"
    if any(p in loc for p in preferred):
        return True, "preferred location"
    return False, f"location '{location}' is not a target city"


def screen(job: dict[str, Any]) -> dict[str, Any]:
    """Returns {'ok', 'score', 'tier', 'reason', 'matched_skills'}."""
    title = job.get("title", "")
    text = f"{title}\n{job.get('experience') or ''}\n{job.get('description') or ''}"

    ok, tier, reason = title_check(title)
    if not ok:
        return {"ok": False, "score": 0, "tier": None, "reason": reason, "matched_skills": []}

    ok, loc_reason = location_ok(job.get("location", ""), job.get("description", ""))
    if not ok:
        return {"ok": False, "score": 0, "tier": tier, "reason": loc_reason, "matched_skills": []}

    max_years = int(settings().get("candidate.max_experience_years", 2))
    years = None
    field_exp = re.match(r"\s*(\d{1,2})", job.get("experience") or "")
    if field_exp:                       # structured field from the listing, e.g. "0-1" or "8"
        years = int(field_exp.group(1))
    text_years = min_years_required(f"{title}\n{job.get('description') or ''}")
    if text_years is not None:
        years = text_years if years is None else max(years, text_years)
    if years is not None and years > max_years:
        return {"ok": False, "score": 0, "tier": tier,
                "reason": f"asks for {years}+ years of experience", "matched_skills": []}

    score = {"tier_a": 50, "tier_b": 40, "tier_c": 30}[tier or "tier_c"]
    matched = [name for name, pat in CANDIDATE_SKILLS.items() if re.search(pat, text, re.I)]
    score += min(30, 4 * len(matched))
    if FRESHER_SIGNAL.search(text):
        score += 15
    elif years is None:
        score += 8
    else:
        score += 5
    loc = (job.get("location") or "").lower()
    if any(c in loc for c in ("thiruvananthapuram", "trivandrum", "technopark", "kochi", "infopark",
                              "kakkanad", "bangalore", "bengaluru")):
        score += 5
    score = min(100, score)
    min_score = int(settings().get("matching.min_score", 65))
    if score < min_score:
        return {"ok": False, "score": score, "tier": tier,
                "reason": f"fit score {score} is below the minimum {min_score}", "matched_skills": matched}
    return {"ok": True, "score": score, "tier": tier, "reason": f"fit {score}: {', '.join(matched[:8])}",
            "matched_skills": matched}
