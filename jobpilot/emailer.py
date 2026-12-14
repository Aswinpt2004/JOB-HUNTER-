"""Cold application email: humble fresher tone, 90-140 words, one concrete project, mandatory opt-out."""
from __future__ import annotations

import re
from typing import Any

from . import llm
from .config import master_resume, settings
from .resume.tailor import _jd_terms, _skill_keys, is_grounded, relevance

PROMPT = """Write the body of a short job-application email from a fresher to a company's HR team.

Candidate: {name}, M.Sc. Computer Science (Machine Intelligence), 2026; 0-1 year of hands-on work.
Current work: {current}
Evidence, ranked by how well it matches this job (use the FIRST item unless another one is clearly a
closer match to the key requirements; describe it in your own words and keep any numbers exact):
{evidence}

Job: {title} at {company}
Where it was posted: {where}
Key requirements (from the job description):
{jd}

Rules:
- {min_w}-{max_w} words. Plain text, exactly 3 short paragraphs separated by a blank line.
  No greeting line and no sign-off (added later).
- Sound genuine, humble and specific, like an early-career engineer writing to a real person.
- First sentence: applying for the {title} role (mention where it was posted).
- Mention exactly ONE concrete piece of work from the evidence that matches their needs.
- Say the tailored resume is attached.
- End with a low-pressure line such as "If my background looks relevant, I would be grateful for the chance
  to interview or complete a technical assessment."
- Never use: {banned}.
- Do not invent skills, numbers or experience that are not in the evidence above.
- Do not label the work as academic, client, freelance or production unless the evidence says so.

Return JSON only: {{"body": "..."}}"""

COLD_PROMPT = """Write the body of a short, polite cold email from a fresher to the HR team of a company that has
NOT advertised a specific opening. The goal is to introduce the candidate and ask whether they have, or
expect to have, a suitable entry-level role.

Candidate: {name}, M.Sc. Computer Science (Machine Intelligence), 2026; 0-1 year of hands-on work.
Current work: {current}
Roles of interest: {role} (computer vision, LLM / GenAI applications, applied machine learning)
Evidence, ranked by how well it matches this company's work (use the FIRST item unless another is clearly
closer; describe it in your own words, keep any numbers exact):
{evidence}

Company: {company}
What the company's own website says (the ONLY source of facts about the company):
{about}
AI/ML areas seen on their website: {terms}

Rules:
- {min_w}-{max_w} words. Plain text, exactly 3 short paragraphs separated by a blank line.
  No greeting line and no sign-off (added later).
- Paragraph 1: who the candidate is and why writing to {company}: name ONE specific thing the company does,
  taken from the website text above. Never invent products, clients, awards or news.
- Do NOT say they have an opening and do NOT say "I saw your job posting".
- Paragraph 2: ONE concrete piece of work from the evidence that relates to their work.
- Paragraph 3: say the resume is attached and ask, low-pressure, whether there is a suitable fresher /
  entry-level opening now or in the coming months, e.g. "If there is a suitable opening now or later, I would be
  grateful to be considered for an interview or a technical assessment."
- Sound genuine, humble and specific. Never use: {banned}.
- Do not label the work as academic, client, freelance or production unless the evidence says so.

Return JSON only: {{"body": "..."}}"""


def _cfg(key: str, default: Any) -> Any:
    return settings().get(f"email_rules.{key}", default)


def words(text: str) -> int:
    return len(re.findall(r"\b[\w'’.+/-]+\b", text))


def _evidence(job: dict[str, Any], content: dict[str, Any] | None) -> list[str]:
    jd = f"{job.get('title', '')} {job.get('description', '')}"
    terms, skills = _jd_terms(jd), _skill_keys(jd)
    pool: list[str] = []
    m = master_resume()
    for e in m.get("experience", []):
        for b in e.get("bullets", []):
            pool.append(f"At {e['company']}: {b['text']}")
    for p in m.get("projects", []):
        for b in p.get("bullets", []):
            pool.append(f"Project '{p.get('name') or p.get('title')}': {b['text']}")
    pool.sort(key=lambda s: -relevance(s, terms, skills))
    return pool[:4]


def signature() -> str:
    c = master_resume().get("contact") or {}
    links = " | ".join(x for x in [c.get("linkedin"), c.get("github"), c.get("portfolio")] if x)
    return f"Best regards,\n{c.get('name', '')}\n{c.get('phone', '')} | {c.get('email', '')}\n{links}"


def greeting(job: dict[str, Any]) -> str:
    company = (job.get("company") or "").strip()
    return f"Dear Hiring Team at {company}," if company else "Dear Hiring Team,"


def is_cold(job: dict[str, Any]) -> bool:
    return job.get("kind") == "cold"


def _about(job: dict[str, Any]) -> str:
    m = re.search(r"What their website says: (.*?)(?:\nAI/ML focus seen:|$)", job.get("description") or "", re.S)
    return (m.group(1) if m else "").strip()


def _terms(job: dict[str, Any]) -> str:
    m = re.search(r"AI/ML focus seen: (.*)$", job.get("description") or "", re.M)
    return m.group(1).strip() if m else ""


def subject(job: dict[str, Any]) -> str:
    name = (master_resume().get("contact") or {}).get("name", "")
    tmpl = settings().get("drafting.subject", "Application: {role} - {name}")
    if is_cold(job):
        tmpl = settings().get("cold_outreach.subject", "Fresher AI/ML Engineer - {name}")
    return tmpl.format(role=job.get("title", "").strip(), name=name, company=job.get("company", ""))


def check(body: str) -> list[str]:
    """Problems with an email body (empty list = passes every rule)."""
    problems = []
    n = words(body)
    lo, hi = int(_cfg("min_words", 90)), int(_cfg("max_words", 140))
    if n < lo or n > hi:
        problems.append(f"{n} words (needs {lo}-{hi})")
    low = body.lower()
    for phrase in _cfg("banned_phrases", []):
        if phrase.lower() in low:
            problems.append(f"uses banned phrase '{phrase}'")
    if re.search(r"^(dear|hi|hello)\b", body.strip(), re.I):
        problems.append("contains its own greeting")
    if re.search(r"(regards|sincerely|thank you,)\s*$", body.strip(), re.I):
        problems.append("contains its own sign-off")
    return problems


def _where(job: dict[str, Any]) -> str:
    return {"technopark": "the Technopark jobs portal", "infopark": "the Infopark jobs portal",
            "remotive": "Remotive", "greenhouse": "your careers page", "lever": "your careers page"}.get(
        job.get("source", ""), "your careers listing")


def fallback_body(job: dict[str, Any], evidence: list[str]) -> str:
    """Deterministic template used when the LLM is unavailable or keeps breaking the rules."""
    top = evidence[0] if evidence else ""
    top = re.sub(r"^(At [^:]+|Project '[^']+'): ", "", top).rstrip(".")
    top = re.sub(r"^[^:]{2,40}:\s+", "", top)            # "DVAS (land): Built ..." -> "Built ..."
    first_sentence = re.split(r"(?<=[.;])\s", top)[0].rstrip(".;")
    first_sentence = re.split(r";\s", first_sentence)[0]
    if first_sentence:
        verb = first_sentence.split()[0]
        first_sentence = ("am " if verb.endswith("ing") else "") + verb.lower() + first_sentence[len(verb):]
    body = (
        f"I am writing to apply for the {job.get('title', 'open')} role at {job.get('company', 'your company')} "
        f"that I saw on {_where(job)}. I recently completed my M.Sc. in Computer Science (Machine Intelligence) "
        f"and work as a Research Assistant at Quantumweave Intelligence, building computer-vision and LLM "
        f"applications in Python.\n\n"
        f"One piece of work that seems close to what your team needs: I {first_sentence}. "
        f"I enjoy careful evaluation and clean, well-documented code, and I am keen to keep learning.\n\n"
        f"I have attached my resume tailored to this role. If my background looks relevant, I would be "
        f"grateful for the chance to interview or complete a technical assessment."
    )
    if words(body) > int(_cfg("max_words", 140)):
        body = body.replace(" I enjoy careful evaluation and clean, well-documented code, and I am keen to keep learning.", "")
    return body


def fallback_cold_body(job: dict[str, Any], evidence: list[str]) -> str:
    """Template cold email; mentions only the AI areas detected on the company's website."""
    first = fallback_body(job, evidence).split("\n\n")[1]      # reuse the evidence paragraph
    terms = [t for t in _terms(job).split(", ") if t][:2]
    focus = f"your work in {' and '.join(terms)}" if terms else "the AI work your team is doing"
    body = (
        f"I recently completed my M.Sc. in Computer Science (Machine Intelligence) and work as a Research "
        f"Assistant at Quantumweave Intelligence, building computer-vision and LLM applications in Python. "
        f"I am writing to {job.get('company', 'your company')} because {focus} is close to what I enjoy building.\n\n"
        f"{first}\n\n"
        f"I have attached my resume. If there is a suitable fresher or entry-level opening in AI/ML now or in the "
        f"coming months, I would be grateful to be considered for an interview or a technical assessment."
    )
    if words(body) > int(_cfg("max_words", 140)):
        body = body.replace(" I enjoy careful evaluation and clean, well-documented code, and I am keen to keep learning.", "")
    return body


def compose(job: dict[str, Any], body: str) -> str:
    opt_out = _cfg("opt_out_line", "If this isn't the right contact, let me know and I won't follow up.")
    body = body.strip()
    if opt_out not in body:
        body = f"{body}\n\n{opt_out}"
    return f"{greeting(job)}\n\n{body}\n\n{signature()}"


def write(job: dict[str, Any], content: dict[str, Any] | None = None) -> dict[str, Any]:
    """Returns {'subject', 'body' (full text incl. greeting/sign-off), 'method', 'problems'}."""
    evidence = _evidence(job, content)
    m = master_resume()
    current = "; ".join(f"{e['role']} at {e['company']} ({e.get('dates', '')})" for e in m.get("experience", [])[:2])
    common = dict(
        name=(m.get("contact") or {}).get("name", ""), current=current,
        evidence="\n".join(f"- {e}" for e in evidence), company=job.get("company", ""),
        min_w=int(_cfg("min_words", 90)) + 5, max_w=int(_cfg("max_words", 140)) - 15,
        banned=", ".join(f'"{b}"' for b in _cfg("banned_phrases", [])),
    )
    if is_cold(job):
        prompt = COLD_PROMPT.format(**common, role=job.get("title", ""), about=_about(job)[:1500] or "(no text)",
                                    terms=_terms(job) or "(not clear)")
        allowed = f"{job.get('company', '')} {_about(job)} {_terms(job)} {job.get('title', '')}"
    else:
        prompt = PROMPT.format(**common, title=job.get("title", ""), where=_where(job),
                               jd=(job.get("description") or "")[:1800])
        allowed = f"{job.get('title', '')} {job.get('company', '')} {_where(job)}"
    method, problems = "template", []
    body = ""
    for attempt in range(2):
        try:
            p = prompt if attempt == 0 else prompt + f"\n\nYour previous draft had problems: {'; '.join(problems)}. Fix them."
            out = llm.generate_json(p, max_tokens=700, temperature=0.6 + 0.1 * attempt, use_cache=attempt == 0)
            candidate = (out.get("body") if isinstance(out, dict) else "") or ""
        except (llm.LLMUnavailable, ValueError) as e:
            problems = [f"LLM not used: {e}"]
            break
        candidate = candidate.replace("\r", "").strip()
        problems = check(candidate)
        grounded, why = is_grounded(candidate, extra=allowed)
        if is_cold(job) and re.search(r"job (posting|listing|advert)|saw (your|the) (opening|vacancy|posting)", candidate, re.I):
            problems.append("refers to a job posting, but this is a cold email")
        if not grounded:
            problems.append(why)
        if not problems:
            body, method = candidate, "llm"
            break
    if not body:
        body = fallback_cold_body(job, evidence) if is_cold(job) else fallback_body(job, evidence)
        problems = problems + check(body)
    return {"subject": subject(job), "body": compose(job, body), "method": method, "problems": problems}
