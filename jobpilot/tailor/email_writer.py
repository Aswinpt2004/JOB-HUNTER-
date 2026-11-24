import json
import logging
import re
from typing import Optional, Tuple, Dict, Any, List

from jobpilot.core.config import settings
from jobpilot.core.models import TailoredResume, Job
from jobpilot.core.llm import generate
from jobpilot.core.db import log_event

logger = logging.getLogger("jobpilot.tailor.email_writer")

MANDATORY_OPTOUT = "If this isn't the right contact, let me know and I won't follow up."

BANNED_PHRASES = [
    r'brief\s+(?:10-?minute\s+)?conversation',
    r'quick\s+(?:10-?minute\s+)?call',
    r'open\s+to\s+a\s+(?:brief|quick)\s+conversation',
    r'discuss\s+how\s+my\s+(?:technical\s+)?skill\s*set',
    r'discuss\s+(?:team|your)\s+roadmap',
    r'over\s+the\s+past\s+few\s+years',
    r'seasoned\s+engineer',
    r'proven\s+track\s+record',
    r'ideal\s+candidate',
    r'synergies?',
    r'\b[1-9]\s*years\s+of\s+experience\b'
]

# Baseline lens hooks for fallback when project bullets are sparse
ROLE_LENS_HOOKS = {
    "Computer Vision / Drone / Aerial Perception": (
        "At Quantumweave Intelligence I build detection, tracking, and intrusion-analytics pipelines "
        "for drone and surveillance video with RF-DETR and PyTorch, focusing on false-positive reduction."
    ),
    "LLM Applications / RAG / Agentic AI": (
        "I built an offline Malayalam-English RAG chatbot on Llama-3 with Ollama, and an agentic storefront generator "
        "producing structured outputs with Pydantic schemas."
    ),
    "Document AI / OCR / Information Extraction": (
        "During my internship at Synbrains I built a pipeline converting PDF/DOCX medical reports into validated schemas, "
        "and contributed FastAPI modules to a clinical reporting platform."
    ),
    "Federated Learning / Graph Neural Networks": (
        "I designed FedGraph-Shield, a hierarchical federated graph learning framework with differential privacy for fraud detection."
    ),
    "Python Backend / FastAPI / Scalable Systems": (
        "I have built asynchronous FastAPI and Django services and Docker-deployed dashboards with PostgreSQL."
    ),
    "Generic ML / Data Science": (
        "At Quantumweave Intelligence and through my M.Sc. research, I have developed machine learning models and computer-vision pipelines with PyTorch."
    )
}


def score_email_tone(body: str) -> Dict[str, Any]:
    """Evaluates tone, word count, humility, and banned sales phrases."""
    clean_body = re.sub(r'https?://\S+', '', body)
    words = clean_body.split()
    word_count = len(words)

    penalties = 0.0
    detected_banned = []
    for pat in BANNED_PHRASES:
        if re.search(pat, body, re.IGNORECASE):
            detected_banned.append(pat)
            penalties += 2.0

    if word_count < 75:
        penalties += 2.0
    elif word_count > 165:
        penalties += 2.0

    if MANDATORY_OPTOUT.lower() not in body.lower():
        penalties += 3.0

    # Reward humble call to action
    has_humble_cta = bool(re.search(
        r'(?:grateful|welcome\s+the\s+opportunity|appreciate\s+your\s+consideration|chance\s+to\s+interview|technical\s+assessment)',
        body,
        re.IGNORECASE
    ))
    if not has_humble_cta:
        penalties += 1.0

    final_score = max(0.0, min(10.0, 10.0 - penalties))
    return {
        "score": round(final_score, 1),
        "word_count": word_count,
        "penalties": penalties,
        "banned_phrases": detected_banned,
        "has_optout": MANDATORY_OPTOUT.lower() in body.lower(),
        "has_humble_cta": has_humble_cta
    }


def _extract_candidate_evidence(tailored: TailoredResume) -> str:
    """Pulls candidate's concrete project and experience evidence for the LLM prompt."""
    evidence_lines = []

    # 1. Projects
    if getattr(tailored, "projects", None):
        for p in tailored.projects[:2]:
            p_name = getattr(p, "name", None) or getattr(p, "title", "Project")
            tech = ""
            if getattr(p, "technologies", None):
                tech = f" ({', '.join(p.technologies[:4])})"
            elif getattr(p, "tech_stack", None):
                ts = p.tech_stack if isinstance(p.tech_stack, str) else ", ".join(p.tech_stack[:4])
                tech = f" ({ts})"

            bullet_txt = ""
            if getattr(p, "bullets", None) and len(p.bullets) > 0:
                bullet_txt = str(p.bullets[0].text if hasattr(p.bullets[0], "text") else p.bullets[0])

            evidence_lines.append(f"- Project: {p_name}{tech}: {bullet_txt}")

    # 2. Experience highlight
    if getattr(tailored, "experience", None):
        for exp in tailored.experience[:1]:
            comp = getattr(exp, "company", "AI Research")
            role = getattr(exp, "role", "Engineer")
            bullet_txt = ""
            if getattr(exp, "bullets", None) and len(exp.bullets) > 0:
                bullet_txt = str(exp.bullets[0].text if hasattr(exp.bullets[0], "text") else exp.bullets[0])
            evidence_lines.append(f"- Experience at {comp} ({role}): {bullet_txt}")

    # 3. Key Skills
    if getattr(tailored, "skills", None):
        skill_sample = []
        for cat, skl in list(tailored.skills.items())[:3]:
            if isinstance(skl, list):
                skill_sample.extend(skl[:3])
            elif isinstance(skl, str):
                skill_sample.extend(skl.split(",")[:3])
        if skill_sample:
            evidence_lines.append(f"- Stack: {', '.join(dict.fromkeys(skill_sample))}")

    return "\n".join(evidence_lines) if evidence_lines else (tailored.summary or "Python, PyTorch, AI/ML engineering")


def build_dynamic_tailored_email(
    job: Job,
    tailored: TailoredResume,
    recipient_name: Optional[str] = None
) -> Tuple[str, str, float]:
    """Generates a dynamic, non-generic fallback email using actual tailored projects and JD."""
    greeting = f"Hi {recipient_name.split()[0]}," if recipient_name and recipient_name.strip() else f"Hi {job.company} Team,"
    target_role = job.title or "AI/ML Engineer"
    comp = job.company or "your team"
    loc = job.location or "India"

    # Pick the top project if available
    project_hook = ""
    if getattr(tailored, "projects", None) and len(tailored.projects) > 0:
        top_p = tailored.projects[0]
        p_name = getattr(top_p, "name", None) or getattr(top_p, "title", "AI project")
        b_txt = ""
        if getattr(top_p, "bullets", None) and len(top_p.bullets) > 0:
            b_txt = str(top_p.bullets[0].text if hasattr(top_p.bullets[0], "text") else top_p.bullets[0])
        if b_txt:
            project_hook = f"In my work on {p_name}, {b_txt.lower().rstrip('.')}."
        else:
            project_hook = f"In my project {p_name}, I focused on production-ready ML and evaluation discipline."

    if not project_hook:
        lens = getattr(tailored, "lens", "Generic ML / Data Science")
        project_hook = ROLE_LENS_HOOKS.get(lens, ROLE_LENS_HOOKS["Generic ML / Data Science"])

    subject = f"Application: {target_role} — Aswin P T ({comp})"

    body = (
        f"{greeting}\n\n"
        f"I came across the {target_role} opening at {comp} and wanted to reach out directly. "
        f"I am completing my M.Sc. in Computer Science (Machine Intelligence) and am available to join immediately.\n\n"
        f"{project_hook}\n\n"
        f"I have attached my 2-page resume covering these projects and my technical stack. "
        f"I am open to on-site work in {loc} or remote, and would welcome the opportunity to complete a technical assessment or interview.\n\n"
        f"{MANDATORY_OPTOUT}\n\n"
        f"Best regards,\n"
        f"Aswin P T\n"
        f"+91 88913 81713\n"
        f"Portfolio: https://codedbyaswinpt.vercel.app/\n"
        f"GitHub: https://github.com/Aswinpt2004\n"
        f"LinkedIn: www.linkedin.com/in/aswinpt2004"
    )

    tone = score_email_tone(body)
    return subject, body, tone["score"]


def generate_tailored_email(
    job: Job,
    tailored: TailoredResume,
    recipient_name: Optional[str] = None
) -> Tuple[str, str, float]:
    """
    Generates a unique, humble, 85-135 word cold outreach application email using Gemini.
    Strictly token-budgeted (max_output_tokens=350, input truncated) to prevent quota waste.
    Every email is customized to the specific job description and tailored resume projects.
    Falls back gracefully to a dynamic project-matched template if LLM is unavailable.
    """
    # 1. Prepare dynamic fallback
    default_sub, default_bod, default_tone = build_dynamic_tailored_email(job, tailored, recipient_name)

    # 2. Extract JD context (truncated to conserve prompt tokens)
    comp = job.company or "Engineering Team"
    role = job.title or "AI/ML Engineer"
    loc = job.location or "India"
    jd_snippet = (job.description or "").strip()
    # Strip excessive whitespace and keep first 500 chars to minimize prompt tokens
    jd_snippet = re.sub(r'\s+', ' ', jd_snippet)[:500]

    # 3. Extract candidate concrete evidence
    evidence = _extract_candidate_evidence(tailored)

    greeting_hint = f"Hi {recipient_name.split()[0]}," if recipient_name and recipient_name.strip() else f"Hi {comp} Team,"

    # 4. Construct token-bounded prompt
    prompt = f"""You are drafting a cold job application email for Aswin P T, an early-career AI/ML Engineer (M.Sc. Machine Intelligence 2026, 0-1 years practical experience).

TARGET ROLE:
- Company: {comp}
- Role: {role}
- Location: {loc}
- Key JD Snippet: {jd_snippet}

CANDIDATE'S REAL PROJECTS & EVIDENCE:
{evidence}

STRICT WRITING RULES:
1. HUMBLE FRESHER TONE: Sound genuine, respectful, and eager to write clean code, handle evaluation, and contribute immediately. You are an early-career engineer, NOT a sales consultant or executive.
2. CONCRETE EVIDENCE: Mention ONE specific project or hands-on achievement from the candidate's real evidence above that directly solves the target role's tech needs. Do NOT write generic vague claims.
3. BANNED CLICHÉS: NEVER use "ideal candidate", "proven track record", "over the past few years", "brief 10-minute call", "discuss roadmap", "synergies".
4. WORD COUNT: Exactly 80 to 135 words (body only, excluding greeting and sign-off).
5. MANDATORY CLOSING: You MUST include this exact opt-out sentence right before the sign-off:
   "{MANDATORY_OPTOUT}"
6. SIGN-OFF: End with:
Best regards,
Aswin P T
+91 88913 81713
Portfolio: https://codedbyaswinpt.vercel.app/
GitHub: https://github.com/Aswinpt2004
LinkedIn: www.linkedin.com/in/aswinpt2004

OUTPUT FORMAT (JSON ONLY, no markdown):
{{
  "subject": "Application: {role} — Aswin P T ({comp})",
  "body": "{greeting_hint}\\n\\n..."
}}"""

    try:
        # Strictly limit output tokens to 350 to enforce token limits and prevent runaway generation
        raw_resp = generate(
            prompt,
            json_mode=True,
            max_output_tokens=350,
            stage="email_writer"
        )
        data = json.loads(raw_resp)
        subject = data.get("subject", "").strip() or default_sub
        body = data.get("body", "").strip() or default_bod

        # Ensure mandatory opt-out is present
        if MANDATORY_OPTOUT.lower() not in body.lower():
            if "Best regards" in body:
                parts = body.split("Best regards")
                body = parts[0].rstrip() + f"\n\n{MANDATORY_OPTOUT}\n\nBest regards" + parts[1]
            else:
                body = body.rstrip() + f"\n\n{MANDATORY_OPTOUT}\n\nBest regards,\nAswin P T\n+91 88913 81713\nPortfolio: https://codedbyaswinpt.vercel.app/\nGitHub: https://github.com/Aswinpt2004\nLinkedIn: www.linkedin.com/in/aswinpt2004"

        # Ensure contact links are in sign-off
        if "https://codedbyaswinpt.vercel.app/" not in body:
            if "Aswin P T" in body:
                body = body.replace(
                    "Aswin P T",
                    "Aswin P T\n+91 88913 81713\nPortfolio: https://codedbyaswinpt.vercel.app/\nGitHub: https://github.com/Aswinpt2004\nLinkedIn: www.linkedin.com/in/aswinpt2004"
                )

        # Clean any accidental pushy phrases
        for banned in BANNED_PHRASES:
            if re.search(banned, body, re.IGNORECASE):
                body = re.sub(
                    banned,
                    "grateful for the chance to interview or complete a technical assessment",
                    body,
                    flags=re.IGNORECASE
                )

        # Tone check
        tone_metrics = score_email_tone(body)
        if tone_metrics["score"] < 6.5:
            logger.info("Generated email tone (%.1f) below target for %s; using dynamic fallback.", tone_metrics["score"], comp)
            return default_sub, default_bod, default_tone

        log_event("email_writer", f"Drafted tailored email for {comp} ({role}), Tone: {tone_metrics['score']:.1f}/10, Words: {tone_metrics['word_count']}")
        return subject, body, tone_metrics["score"]

    except Exception as e:
        logger.warning("LLM email generation error for %s (%s), using dynamic fallback: %s", comp, role, e)
        return default_sub, default_bod, default_tone
