import copy

import pymupdf
import pytest

from jobpilot.resume import render, tailor


@pytest.fixture
def base():
    return tailor.base_content()


def _variants(base):
    short = copy.deepcopy(base)
    short["summary"] = " ".join(short["summary"].split()[:40])
    short["experience"][0]["bullets"] = short["experience"][0]["bullets"][:5]
    long = copy.deepcopy(base)
    long["summary"] = base["summary"] + " " + base["summary"][:200]
    few_projects = copy.deepcopy(base)
    few_projects["projects"] = few_projects["projects"][:5]
    reordered = copy.deepcopy(base)
    reordered["projects"].reverse()
    return {"base": base, "short": short, "long": long, "few_projects": few_projects, "reordered": reordered}


def test_every_variant_is_exactly_two_full_pages(base, tmp_path):
    for name, content in _variants(base).items():
        meta = render.render_resume(content, tmp_path / f"{name}.pdf", "t")
        assert meta["pages"] == 2, name
        assert min(meta["fill"]) >= 0.97, (name, meta)
        with pymupdf.open(tmp_path / f"{name}.pdf") as doc:
            assert doc.page_count == 2
            text = doc[0].get_text()
            assert "ASWIN P T" in text and "PROFESSIONAL SUMMARY" in text   # real, selectable text (ATS)


def test_verifier_blocks_new_numbers_and_tools():
    orig = "Benchmarked aerial detectors on a GTX 1650 (RT-DETRv4-M 55.1% mAP50 vs RF-DETR-Nano 30.6%)"
    assert tailor.is_grounded(orig, orig)[0]
    assert not tailor.is_grounded(orig.replace("55.1%", "65.1%"), orig)[0]
    assert not tailor.is_grounded(orig + " deployed on AWS SageMaker", orig)[0]
    assert not tailor.is_grounded("Experienced with Kubernetes and LangChain")[0]
    assert tailor.is_grounded("Strong problem-solving and well-documented Python code")[0]


def test_llm_plan_is_filtered(base):
    plan = {
        "headline": "AI/ML Engineer | Kubernetes Expert",          # ungrounded -> rejected
        "summary": "AI/ML engineer with 9 years at Google.",        # too short / ungrounded -> rejected
        "skills": [{"label": "Cloud", "items": ["AWS", "Kubernetes", "Docker (deployment)"]}],
        "experience_order": {"exp1": ["exp1b6", "exp1b1"]},
        "project_order": ["p3", "p1"],
        "rewrites": {"exp1b1": "Built drone detection with YOLOv8 removing 5,000 false trucks."},
    }
    content, notes = tailor.apply_llm_plan(copy.deepcopy(base), plan)
    assert content["headline"] == base["headline"]
    assert content["summary"] == base["summary"]
    assert content["skills"] == base["skills"]                     # too few grounded groups -> keep master
    assert content["experience"][0]["bullets"][0]["id"] == "exp1b6"
    assert content["projects"][0]["id"] == "p3"
    b1 = next(b for b in content["experience"][0]["bullets"] if b["id"] == "exp1b1")
    assert "YOLOv8" not in b1["text"]
    assert notes
