import re
from typing import Dict, Any

SENIOR_TITLES = [
    r'\bsenior\b', r'\bsr\.?\b', r'\blead\b', r'\bstaff\b', r'\bprincipal\b',
    r'\barchitect\b', r'\bdirector\b', r'\bvp\b', r'\bvice\s+president\b',
    r'\bhead\s+of\b', r'\bmanager\b', r'\bengineering\s+manager\b',
    r'\bexpert\b', r'\bdistinguished\b'
]

FRESHER_MARKERS = [
    r'\bfresher\b', r'\bentry\s+level\b', r'\bjunior\b', r'\bjr\.?\b',
    r'\bintern\b', r'\binternship\b', r'\bgraduate\b', r'\btrainee\b',
    r'\b0\s*-\s*1\s*(years?|yrs?)\b', r'\b0\s*-\s*2\s*(years?|yrs?)\b',
    r'\b1\s*(year|yr)\b', r'\bcollege\b', r'\buniversity\b', r'\bassociate\b'
]

HIGH_EXP_PATTERNS = [
    r'\b([3-9]|1[0-9])\+?\s*(years?|yrs?)\s*(of)?\s*(experience|exp)\b',
    r'\bmin(imum)?\s*([3-9]|1[0-9])\s*(years?|yrs?)\b',
    r'\b([3-9]|1[0-9])\s*to\s*[0-9]+\s*(years?|yrs?)\b'
]

HEAVY_CLOUD_MLOPS_TITLES = [
    r'\bmlops\b', r'\bdevops\b', r'\bsre\b', r'\bsite\s+reliability\b',
    r'\bcloud\s+engineer\b', r'\bkubernetes\b', r'\bplatform\s+engineer\b',
    r'\binfrastructure\s+engineer\b'
]

HEAVY_CLOUD_MLOPS_DESC = [
    r'\bkubernetes\b', r'\beks\b', r'\baks\b', r'\bterraform\b', r'\bhelm\b',
    r'\baws\s+sagemaker\b', r'\bazure\s+ml\s+pipelines?\b'
]


def prescreen_job(title: str, description: str = "") -> Dict[str, Any]:
    """
    Zero-token fast rule-based prescreen.
    Disqualifies senior, architect, staff, 3+ year roles, and heavy Cloud/MLOps roles.
    Allows fresher, 0-2 yr, junior, trainee, associate, intern, or entry AI/ML/CV/GenAI roles.
    """
    title_lower = title.lower()
    desc_lower = description.lower() if description else ""

    # 1. Senior title checks
    for pat in SENIOR_TITLES:
        if re.search(pat, title_lower):
            if not any(re.search(f, title_lower) for f in [r'\bintern\b', r'\btrainee\b']):
                return {
                    "eligible": False,
                    "reason": f"Senior title detected: {pat}"
                }

    # 2. Heavy Cloud / MLOps title rejection
    for pat in HEAVY_CLOUD_MLOPS_TITLES:
        if re.search(pat, title_lower):
            return {
                "eligible": False,
                "reason": f"Heavy Cloud/MLOps role avoided: {pat}"
            }

    # 3. Heavy Cloud / MLOps description rejection (2+ infra/cloud pipeline markers)
    cloud_hits = sum(1 for pat in HEAVY_CLOUD_MLOPS_DESC if re.search(pat, desc_lower[:3000]))
    if cloud_hits >= 2 and not any(re.search(f, title_lower) for f in [r'\bintern\b', r'\bjunior\b', r'\bfresher\b']):
        return {
            "eligible": False,
            "reason": "Heavy AWS/Azure/Kubernetes MLOps pipeline role avoided"
        }

    # 4. Check for explicit fresher indicators
    for f in FRESHER_MARKERS:
        if re.search(f, title_lower):
            return {"eligible": True, "reason": f"Fresher title marker: {f}"}

    # 5. Check for high experience requirements in description
    for pat in HIGH_EXP_PATTERNS:
        match = re.search(pat, desc_lower[:3000])
        if match:
            if re.search(r'\b(freshers?|0\s*-\s*1\s*years?|0\s*-\s*2\s*years?)\b', desc_lower[:3000]):
                return {"eligible": True, "reason": "Fresher clause supersedes experience text"}
            return {
                "eligible": False,
                "reason": f"Experience requirement detected: {match.group(0)}"
            }

    return {"eligible": True, "reason": "Passed prescreening"}

