import json
import logging
import re
from typing import Dict, Any, List, Set, Tuple, Optional
from jobpilot.core.config import settings
from jobpilot.core.models import MatchResult, MasterResume
from jobpilot.core.llm import generate
from jobpilot.core.db import log_event

logger = logging.getLogger("jobpilot.pipeline.match")

SYNONYM_GROUPS: List[List[str]] = [
    ["cv", "computer vision", "image processing", "video analytics", "visual perception"],
    ["object detection", "detection", "yolo", "yolov8", "rt-detr", "rf-detr", "detr"],
    ["tracking", "multi-object tracking", "mot", "bytetrack", "botsort", "bot-sort"],
    ["crowd counting", "people counting", "csrnet"],
    ["uav", "drone", "aerial", "unmanned aerial vehicle"],
    ["llm", "large language model", "genai", "generative ai", "gpt", "gemini api", "llama"],
    ["rag", "retrieval augmented generation", "retrieval-augmented generation", "vector search"],
    ["agentic ai", "ai agents", "agent workflows", "multi-agent"],
    ["vlm", "vision-language model", "multimodal"],
    ["nlp", "natural language processing", "text mining"],
    ["fastapi", "rest api", "python api", "backend api"],
    ["pydantic", "schema validation", "data contracts"],
    ["federated learning", "fl", "flower", "fedavg"],
    ["gnn", "graph neural network", "graph ml", "gat", "graph attention"],
    ["dl", "deep learning", "neural networks"],
    ["mlops", "model deployment", "inference optimisation", "gpu inference"],
    ["ocr", "document extraction", "pdf extraction", "idp", "document ai"],
    ["pytorch", "torch"],
    ["k8s", "kubernetes"],
    ["ts", "typescript"],
    ["js", "javascript"]
]

SKILL_WEIGHTS: Dict[str, float] = {
    "computer vision": 3.0,
    "object detection": 3.0,
    "yolo": 3.0,
    "rt-detr": 3.0,
    "tracking": 3.0,
    "opencv": 3.0,
    "pytorch": 3.0,
    "llm apps": 3.0,
    "rag": 3.0,
    "agentic ai": 3.0,
    "fastapi": 2.0,
    "python": 2.0,
    "pydantic": 2.0,
    "docker": 2.0,
    "drone": 2.0,
    "uav": 2.0,
    "surveillance": 2.0,
    "document extraction": 2.0,
    "gnn": 2.0,
    "federated learning": 2.0,
    "git": 1.0,
    "linux": 1.0,
    "sql": 1.0,
    "numpy": 1.0,
    "pandas": 1.0,
    "scikit-learn": 1.0,
}


def clean_skill_string(s: str) -> str:
    s = s.lower().strip()
    s = re.sub(r'[\(\)\[\]\{\}\/\\,;]', ' ', s)
    s = re.sub(r'\s+', ' ', s)
    return s.strip()


def are_skills_equivalent(skill1: str, skill2: str) -> bool:
    s1 = clean_skill_string(skill1)
    s2 = clean_skill_string(skill2)
    if not s1 or not s2:
        return False
    if s1 == s2 or s1 in s2 or s2 in s1:
        return True
    for group in SYNONYM_GROUPS:
        in_1 = any(clean_skill_string(syn) in s1 or s1 in clean_skill_string(syn) for syn in group)
        in_2 = any(clean_skill_string(syn) in s2 or s2 in clean_skill_string(syn) for syn in group)
        if in_1 and in_2:
            return True
    return False


NON_TECH_TITLES: List[str] = [
    "sales", "marketing", "recruiter", "talent acquisition", "hr ", "hr-", "human resource",
    "accountant", "accounting", "finance", "finops", "auditor", "insurance", "graphic designer",
    "video editor", "academic counsellor", "counsellor", "content writer", "copywriter",
    "draughtsman", "telecaller", "telesales", "occupational health", "safety specialist",
    "iso 45001", "nurse", "legal", "lawyer", "civil", "mechanical", "electrical site",
    "customer support", "customer care", "bpo", "call center", "operations executive",
    "admin executive", "office assistant", "receptionist", "business development", "bde",
    "procurement", "supply chain", "logistics", "cook", "chef", "driver", "security guard",
    "housekeeping", "storekeeper", "delivery", "odoo", "erp", "sap ", "salesforce",
    "wordpress", "php", "laravel", "shopify", "qa automation", "qa engineer", "software qa",
    "performance test", "manual test", "market research", "seo ", "digital marketing",
    "react native", "flutter", "ios developer", "android developer", "project coordinator",
    "scrum master", "product manager", "project manager", "database engineer", "data base engineer",
    "walk in drive", "walk-in"
]

TITLE_AI_PATTERNS: List[str] = [
    r'\bcomputer\s+vision\b', r'\bopencv\b', r'\byolo\b', r'\bobject\s+detection\b',
    r'\bgenai\b', r'\bgenerative\s+ai\b', r'\bapplied\s+ai\b', r'\bllm\b', r'\brag\b', r'\bagentic\b',
    r'\bmachine\s+learning\b', r'\bdeep\s+learning\b', r'\bdata\s+scientist\b', r'\bdata\s+science\b',
    r'\bresearch\s+engineer\b', r'\bresearch\s+assistant\b', r'\bhealthcare\s+ai\b', r'\bmedical\s+imaging\b',
    r'\bdocument\s+ai\b', r'\bocr\b', r'\bfederated\s+learning\b', r'\bgraph\s+neural\b',
    r'\bai\s*/?\s*ml\b', r'\bml\s*/?\s*ai\b', r'\bai\s+engineer\b', r'\bml\s+engineer\b',
    r'\bai\s+intern\b', r'\bml\s+intern\b', r'\bai\s+developer\b', r'\bai\s+researcher\b',
    r'\bpython\s+developer\b', r'\bpython\s+engineer\b', r'\bpython\s+backend\b', r'\bfastapi\b',
    r'\bartificial\s+intelligence\b'
]


def _has_word(text: str, terms: List[str]) -> bool:
    for t in terms:
        if re.search(r'\b' + re.escape(t) + r'\b', text):
            return True
    return False


def classify_role_tier_and_lens(title: str, description: str = "") -> Tuple[str, str]:
    """Classifies job into role tier (Tier A, Tier B, Tier C, reject) and chooses optimal lens."""
    t_clean = f"{title} {description}".lower()
    title_low = title.lower()

    # 1. Reject explicit non-target / non-AI titles
    for neg in NON_TECH_TITLES:
        if neg in title_low:
            return "reject", "Non-Target / Irrelevant"

    # 2. Gate: Title itself MUST indicate AI / ML / CV / GenAI / Data Science / Research / Python
    #    (Prevents company boilerplate like "we are an AI company" from matching non-AI roles)
    if not any(re.search(pat, title_low) for pat in TITLE_AI_PATTERNS):
        return "reject", "Non-Target / Irrelevant"

    # Tier A1: Computer Vision / Drone / Aerial / Surveillance / Robotics / Geospatial
    if _has_word(t_clean, ["computer vision", "opencv", "yolo", "rt-detr", "rf-detr", "object detection", "bytetrack", "drone", "uav", "aerial", "surveillance", "video analytics", "image processing", "geospatial", "robotics"]):
        return "Tier A", "Computer Vision / Drone / Aerial Perception"

    # Tier A2: Applied AI / GenAI / RAG / Agents
    if _has_word(t_clean, ["llm", "rag", "retrieval augmented", "langchain", "llamaindex", "gemini", "agentic", "ai agent", "genai", "generative ai", "applied ai", "vlm", "multimodal"]):
        return "Tier A", "LLM Applications / RAG / Agentic AI"

    # Tier A3: Healthcare AI / MedTech / Document Extraction
    if _has_word(t_clean, ["healthcare ai", "medical imaging", "clinical ai", "fmri", "medtech", "radiology", "ocr", "document ai", "idp", "document extraction", "medical report"]):
        return "Tier A", "Document AI / OCR / Information Extraction"

    # Tier A4: Research Engineer / AI Labs / Federated / GNN / Fraud
    if _has_word(t_clean, ["research engineer", "research assistant", "federated learning", "gnn", "graph neural", "flower", "graph ml", "fraud detection"]):
        return "Tier A", "Federated Learning / Graph Neural Networks"

    # Tier B: Junior ML Engineer / Associate Data Scientist
    if _has_word(t_clean, ["machine learning", "deep learning", "ai engineer", "ml engineer", "associate ml", "junior ai", "data science", "pytorch", "tensorflow", "data scientist", "associate data scientist", "ai/ml", "ml/ai"]):
        return "Tier B", "Generic ML / Data Science"

    # Tier C: Python Backend / FastAPI
    if _has_word(title_low, ["fastapi", "python backend", "python developer", "python engineer"]):
        return "Tier C", "Python Backend / FastAPI / Scalable Systems"

    return "Tier B", "Generic ML / Data Science"


def calculate_match_score(
    jd_skills: List[str],
    candidate_skills: Set[str],
    role_tier: str
) -> Tuple[float, List[str], List[str]]:
    """Calculates weighted match score between 0.0 and 100.0."""
    if role_tier == "reject":
        return 35.0, [], []

    if not jd_skills:
        # Fallback only for recognized technical tiers
        tier_scores = {"Tier A": 82.0, "Tier B": 76.0, "Tier C": 68.0}
        return tier_scores.get(role_tier, 50.0), list(candidate_skills)[:3], []

    matched: List[str] = []
    missing: List[str] = []
    total_weight = 0.0
    matched_weight = 0.0

    for skill in jd_skills:
        w = 1.0
        s_clean = clean_skill_string(skill)
        for kw, weight in SKILL_WEIGHTS.items():
            if kw in s_clean:
                w = weight
                break
        total_weight += w

        is_matched = any(are_skills_equivalent(skill, cs) for cs in candidate_skills)
        if is_matched:
            matched.append(skill)
            matched_weight += w
        else:
            missing.append(skill)

    if total_weight > 0:
        score = (matched_weight / total_weight * 100.0)
    else:
        score = 75.0 if role_tier in ["Tier A", "Tier B"] else 60.0

    return round(score, 1), matched, missing


def evaluate_job_match(
    title: str,
    description: str,
    master_skills: Set[str]
) -> MatchResult:
    role_tier, role_lens = classify_role_tier_and_lens(title, description)
    # Extract naive keyword skills from description
    extracted_skills = []
    desc_clean = description.lower()
    for kw in SKILL_WEIGHTS.keys():
        if kw in desc_clean:
            extracted_skills.append(kw)

    score, matched, missing = calculate_match_score(extracted_skills, master_skills, role_tier)
    meets = score >= settings.min_match_score and role_tier != "reject"

    return MatchResult(
        match_score=score,
        matched_skills=matched,
        missing_skills=missing,
        rationale=f"Role evaluated as {role_tier} with lens '{role_lens}'. Found {len(matched)} matching skill areas.",
        meets_threshold=meets,
        role_tier=role_tier,
        role_lens=role_lens
    )

