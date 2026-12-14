from jobpilot import screening


def job(title, desc="", location="Technopark, Thiruvananthapuram", experience=None):
    return {"title": title, "description": desc, "location": location, "experience": experience}


def test_fresher_ai_role_qualifies_with_high_score():
    r = screening.screen(job("Applied AI Engineer (Fresher)",
                             "Python, LLM, RAG, prompt engineering, REST APIs. Freshers welcome."))
    assert r["ok"] and r["score"] >= 85


def test_senior_and_lead_titles_rejected():
    for t in ("Senior ML Engineer", "Sr. AI Engineer", "Team Lead - AI/ML", "Head-AI ML", "AI Architect"):
        assert not screening.screen(job(t))["ok"], t


def test_non_target_titles_rejected():
    for t in ("Business Development Executive", "QA Engineer", "DevOps Engineer", "PHP Developer",
              "AI Trainer Cum Developer", "Agentic AI Program Intern (Non-Coders)"):
        assert not screening.title_check(t)[0], t


def test_experience_requirements():
    assert not screening.screen(job("AI Engineer", "Minimum 3 years of experience in Python"))["ok"]
    assert not screening.screen(job("Oracle APEX Developer APEX AI:Required Experience 6+ years"))["ok"]
    assert not screening.screen(job("Machine Learning Engineer", experience="8 years"))["ok"]
    assert screening.screen(job("Machine Learning Engineer", "Experience: 0-1 years. PyTorch, OpenCV"))["ok"]
    assert screening.min_years_required("2-4 years of relevant experience") == 2


def test_locations():
    assert screening.location_ok("Infopark Kochi Phase 2, Kochi")[0]
    assert screening.location_ok("Remote (India)")[0]
    assert not screening.location_ok("Remote (USA)")[0]
    assert not screening.location_ok("London, UK")[0]
    assert not screening.location_ok("Pune")[0]
