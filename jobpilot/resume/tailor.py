"""Turn master_resume.json + a job description into tailored resume content.

Rules (zero fabrication):
  * Only facts from master_resume.json. The LLM may reorder, select and lightly rephrase.
  * A rephrased bullet may not add numbers or technologies that are not in the original bullet;
    if it does, the original text is used.
  * Skills shown must exist in the master resume.
  * Without an LLM (no key / quota exhausted) a keyword-relevance ordering is used instead.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any

from .. import llm
from ..config import master_resume, settings

# Technology words that must never appear unless the master resume has them.
TECH_WATCHLIST = {
    "aws", "azure", "kubernetes", "k8s", "terraform", "spark", "hadoop", "kafka", "airflow", "mlflow",
    "sagemaker", "langchain", "llamaindex", "huggingface", "bert", "gpt-4", "openai", "java", "golang",
    "rust", "scala", "kotlin", "swift", "redis", "mongodb", "elasticsearch", "snowflake", "databricks",
    "tableau", "power bi", "excel", "yolo", "yolov8", "detectron", "mmdetection", "onnx", "tensorrt",
    "triton", "cuda", "jax", "xgboost", "lightgbm", "scikit-learn", "sklearn", "pandas", "numpy",
    "pinecone", "chromadb", "faiss", "weaviate", "vertex", "bedrock", "angular", "vue", "graphql",
    "ci/cd", "jenkins", "mlops", "tableau", "keras", "stable diffusion", "diffusion", "whisper",
}


# --------------------------------------------------------------------------- master vocabulary
def _all_text(obj: Any) -> str:
    if isinstance(obj, dict):
        return " ".join(_all_text(v) for v in obj.values())
    if isinstance(obj, list):
        return " ".join(_all_text(v) for v in obj)
    return str(obj)


def master_vocab() -> str:
    return _all_text(master_resume()).lower()


def master_skill_items() -> set[str]:
    m = master_resume()
    items: set[str] = set()
    for group in (m.get("skills") or {}).values():
        items.update(s.lower() for s in group)
    for p in m.get("projects", []):
        items.update(s.lower() for s in p.get("stack", []))
    for e in m.get("experience", []):
        for b in e.get("bullets", []):
            items.update(s.lower() for s in b.get("skills", []))
    return items


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d[\d,.]*\d|\d", text)}


def _tech_words(text: str) -> set[str]:
    low = text.lower()
    found = {w for w in TECH_WATCHLIST if re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", low)}
    # Capitalised / mixed-case technical tokens such as "RT-DETR", "PyTorch", "FastAPI".
    for tok in re.findall(r"\b[A-Za-z][A-Za-z0-9]*(?:[-+./][A-Za-z0-9]+)*\b", text):
        # flag mixed-case or digit-bearing tokens; plain lowercase words such as "problem-solving" are fine
        if len(tok) > 2 and (re.search(r"[A-Z]|\d", tok[1:]) or (tok[0].isupper() and re.search(r"[-+./]", tok))):
            found.add(tok.lower())
    return found


def is_grounded(new: str, original: str | None = None, extra: str = "") -> tuple[bool, str]:
    """True if `new` adds no numbers/technologies beyond `original` (or the whole master resume).

    `extra` is additional allowed text such as the company name and job title.
    """
    vocab = master_vocab() + " " + extra.lower()
    ref = (original or vocab).lower()
    extra_nums = _numbers(new) - _numbers(original if original is not None else vocab) - _numbers(extra)
    if extra_nums:
        return False, f"new numbers {sorted(extra_nums)}"
    # A rewrite may only use technical terms from its own original bullet; free text from the whole resume.
    allowed = (ref + " " + extra.lower()) if original is not None else vocab
    for w in _tech_words(new):
        if w not in allowed:
            return False, f"ungrounded term '{w}'"
    return True, "ok"


# --------------------------------------------------------------------------- base content
def base_content() -> dict[str, Any]:
    m = copy.deepcopy(master_resume())
    basics = m.get("contact") or m.get("basics") or {}
    links = (m.get("basics") or {}).get("links", {})
    return {
        "name": basics.get("name", ""),
        "headline": basics.get("headline", ""),
        "contact": {
            "phone": basics.get("phone", ""),
            "email": basics.get("email", ""),
            "location": basics.get("location", ""),
            "linkedin": basics.get("linkedin") or links.get("linkedin", ""),
            "github": basics.get("github") or links.get("github", ""),
            "portfolio": basics.get("portfolio") or links.get("portfolio", ""),
        },
        "summary": m.get("summary", ""),
        "education": [
            {"degree": e.get("degree", ""), "institution": e.get("institution", ""),
             "dates": (e.get("dates") or f"{e.get('start', '')} - {e.get('end', '')}").replace(" - ", " \u2013 ")}
            for e in m.get("education", [])
        ],
        "skills": [{"label": k, "items": list(dict.fromkeys(v))} for k, v in (m.get("skills") or {}).items()],
        "experience": [
            {"id": e["id"], "company": e["company"], "role": e["role"], "location": e.get("location", ""),
             "dates": (e.get("dates") or f"{e.get('start', '')} - {e.get('end', '')}").replace(" - ", " \u2013 "),
             "bullets": [{"id": b["id"], "text": b["text"]} for b in e.get("bullets", [])]}
            for e in m.get("experience", [])
        ],
        "projects": [
            {"id": p["id"], "name": p.get("name") or p.get("title", ""), "stack": p.get("stack", []),
             "bullets": [{"id": b["id"], "text": b["text"]} for b in p.get("bullets", [])]}
            for p in m.get("projects", [])
        ],
    }


# --------------------------------------------------------------------------- relevance (no LLM)
def _jd_terms(jd: str) -> set[str]:
    words = re.findall(r"[a-z][a-z0-9+#.-]{1,}", jd.lower())
    stop = {"and", "the", "with", "for", "you", "our", "are", "will", "have", "to", "of", "in", "a", "an",
            "is", "on", "or", "as", "be", "we", "your", "this", "that", "work", "team", "ability", "strong",
            "experience", "skills", "knowledge", "good", "years", "job", "role", "responsibilities"}
    return {w.strip(".") for w in words if w not in stop and len(w) > 2}


def _skill_keys(text: str) -> set[str]:
    from ..screening import CANDIDATE_SKILLS
    return {k for k, pat in CANDIDATE_SKILLS.items() if re.search(pat, text, re.I)}


def relevance(text: str, jd_terms: set[str], jd_skills: set[str] | None = None) -> float:
    """Shared skill categories dominate; plain word overlap breaks ties."""
    words = set(re.findall(r"[a-z][a-z0-9+#.-]{1,}", text.lower()))
    overlap = len(words & jd_terms) / (len(words) ** 0.35 or 1)
    if jd_skills is None:
        return overlap
    return 10 * len(_skill_keys(text) & jd_skills) + overlap


def keyword_tailor(content: dict[str, Any], jd: str) -> dict[str, Any]:
    terms, skills = _jd_terms(jd), _skill_keys(jd)
    for exp in content["experience"]:
        exp["bullets"].sort(key=lambda b: -relevance(b["text"], terms, skills))
    content["projects"].sort(key=lambda p: -relevance(p["name"] + " " + " ".join(p["stack"]) + " " +
                                                      " ".join(b["text"] for b in p["bullets"]), terms, skills))
    for g in content["skills"]:
        g["items"].sort(key=lambda s: -relevance(s, terms, skills))
    content["skills"].sort(key=lambda g: -relevance(" ".join(g["items"]), terms, skills))
    return content


# --------------------------------------------------------------------------- LLM tailoring
PROMPT = """You tailor a fresher's resume to one job. You may ONLY select, reorder and lightly rephrase
facts that are already in the master resume below. Never invent tools, numbers, employers, titles,
dates, results or responsibilities. If the job wants something the candidate does not have, leave it out.

JOB
Title: {title}
Company: {company}
Description:
{jd}

MASTER RESUME (ids in brackets)
Headline: {headline}
Summary facts:
{facts}
Skills:
{skills}
Experience:
{experience}
Projects:
{projects}

Return JSON only:
{{
  "headline": "<= 55 chars, e.g. 'AI/ML Engineer | Computer Vision & LLM Applications', using only roles/skills from the resume",
  "summary": "55-75 words, first person implied (no 'I'), built only from the summary facts, emphasising what this job needs",
  "skills": [{{"label": "group name", "items": ["skill copied exactly from the master skills/stack", "..."]}}],
  "experience_order": {{"exp1": ["bullet ids, most relevant first"], "exp2": ["..."]}},
  "project_order": ["project ids, most relevant first"],
  "rewrites": {{"<bullet id>": "same fact, same numbers, reworded to foreground job-relevant words that are already in the bullet"}}
}}
Style: plain and factual; no buzzwords such as "proven", "passionate", "seasoned", "expert", "world-class".
Constraints: 6 skill groups with 4-8 items each, most relevant group first. At most 4 rewrites; each rewrite
must keep the original length within +-15% and keep every number. Write in Indian/British English."""


def _prompt(job: dict[str, Any], content: dict[str, Any]) -> str:
    m = master_resume()
    maxc = int(settings().get("llm.max_jd_chars", 3500))
    return PROMPT.format(
        title=job.get("title", ""), company=job.get("company", ""),
        jd=(job.get("description") or "")[:maxc],
        headline=content["headline"],
        facts="\n".join(f"- {f}" for f in m.get("summary_facts", [m.get("summary", "")])),
        skills="\n".join(f"- {g['label']}: {', '.join(g['items'])}" for g in content["skills"]),
        experience="\n".join(
            f"[{e['id']}] {e['role']} at {e['company']}\n" + "\n".join(f"  [{b['id']}] {b['text']}" for b in e["bullets"])
            for e in content["experience"]),
        projects="\n".join(
            f"[{p['id']}] {p['name']} ({', '.join(p['stack'])})\n" + "\n".join(f"  [{b['id']}] {b['text']}" for b in p["bullets"])
            for p in content["projects"]),
    )


def _reorder(items: list[dict], ids: list[str]) -> list[dict]:
    pos = {i: n for n, i in enumerate(ids)}
    return sorted(items, key=lambda it: pos.get(it["id"], len(pos) + items.index(it)))


def apply_llm_plan(content: dict[str, Any], plan: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Apply an LLM plan, keeping only grounded changes. Returns (content, notes)."""
    notes: list[str] = []
    head = (plan.get("headline") or "").strip()
    if head and len(head) <= 60:
        ok, why = is_grounded(head)
        if ok:
            content["headline"] = head
        else:
            notes.append(f"headline rejected: {why}")

    summary = (plan.get("summary") or "").strip()
    if summary and 35 <= len(summary.split()) <= 95:
        ok, why = is_grounded(summary)
        if ok:
            content["summary"] = summary
        else:
            notes.append(f"summary rejected: {why}")

    allowed = master_skill_items()
    groups = []
    for g in plan.get("skills") or []:
        label = str(g.get("label", "")).strip()[:32]
        items = [s.strip() for s in g.get("items", []) if isinstance(s, str) and s.strip().lower() in allowed]
        items = list(dict.fromkeys(items))
        if label and len(items) >= 3:
            ok, _ = is_grounded(label)
            groups.append({"label": label if ok else "Skills", "items": items[:9]})
    if len(groups) >= 5:
        content["skills"] = groups[:7]
    elif plan.get("skills"):
        notes.append("skills plan rejected (too few grounded skills)")

    order = plan.get("experience_order") or {}
    for exp in content["experience"]:
        if isinstance(order.get(exp["id"]), list):
            exp["bullets"] = _reorder(exp["bullets"], order[exp["id"]])
    if isinstance(plan.get("project_order"), list):
        content["projects"] = _reorder(content["projects"], plan["project_order"])

    rewrites = plan.get("rewrites") or {}
    for section in (content["experience"], content["projects"]):
        for block in section:
            for b in block["bullets"]:
                new = rewrites.get(b["id"])
                if not isinstance(new, str) or not new.strip():
                    continue
                new = new.strip()
                if not 0.8 <= len(new) / max(1, len(b["text"])) <= 1.2:
                    notes.append(f"{b['id']} rewrite rejected: length changed too much")
                    continue
                if _numbers(b["text"]) - _numbers(new):
                    notes.append(f"{b['id']} rewrite rejected: dropped a number")
                    continue
                ok, why = is_grounded(new, b["text"])
                if ok:
                    b["text"] = new
                else:
                    notes.append(f"{b['id']} rewrite rejected: {why}")
    return content, notes


def tailor(job: dict[str, Any]) -> dict[str, Any]:
    """Returns {'content': ..., 'method': 'llm'|'keywords', 'notes': [...]}."""
    content = keyword_tailor(base_content(), f"{job.get('title', '')}\n{job.get('description', '')}")
    try:
        plan = llm.generate_json(_prompt(job, content), max_tokens=2048, temperature=0.3)
        if not isinstance(plan, dict):
            raise ValueError("plan is not an object")
    except (llm.LLMUnavailable, ValueError, json.JSONDecodeError) as e:
        return {"content": content, "method": "keywords", "notes": [f"LLM not used: {e}"]}
    content, notes = apply_llm_plan(content, plan)
    return {"content": content, "method": "llm", "notes": notes}
