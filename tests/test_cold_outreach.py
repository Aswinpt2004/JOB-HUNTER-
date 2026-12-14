import types

from jobpilot import companies, contacts, db, emailer, llm, pipeline

AI_HOME = """<html><head><title>Acme AI</title><meta name="description" content="Acme AI builds computer vision
and generative AI products for retail."></head><body><h1>Computer vision for stores</h1>
<p>We use deep learning and LLMs to turn camera feeds into insights for retail teams.</p>
<p>Write to careers@acme.ai to join us.</p></body></html>"""
PLAIN_HOME = "<html><body><h1>Interior design studio</h1><p>We design beautiful homes and offices.</p></body></html>"


def fake_fetch(pages):
    def fetch(url, **kw):
        html = pages.get(url.rstrip("/"))
        if html is None:
            return None
        return types.SimpleNamespace(status_code=200, text=html, headers={"content-type": "text/html"})
    return fetch


def test_ai_score_separates_ai_companies():
    assert companies.ai_score(AI_HOME)[0] >= 6
    assert companies.ai_score(PLAIN_HOME)[0] < 6


def test_check_company_finds_ai_and_email(monkeypatch):
    monkeypatch.setattr(companies, "fetch", fake_fetch({"https://acme.ai": AI_HOME}))
    monkeypatch.setattr(contacts, "has_mx", lambda d: True)
    res = companies.check_company({"name": "Acme AI", "website": "https://acme.ai", "listed_email": "ceo@gmail.com"})
    assert res["status"] == "target"
    assert res["hr_email"] == "careers@acme.ai"
    assert "computer vision" in res["ai_terms"]
    assert "retail" in res["about"]


def test_check_company_rejects_non_ai(monkeypatch):
    monkeypatch.setattr(companies, "fetch", fake_fetch({"https://homes.in": PLAIN_HOME}))
    res = companies.check_company({"name": "Homes", "website": "https://homes.in"})
    assert res["status"] == "not_ai"


def test_queue_skips_companies_with_an_opening_and_reuses_row():
    cid, _ = db.upsert_company({"name": "Acme AI Pvt Ltd", "website": "https://acme.ai", "city": "Kochi"})
    db.update_company(cid, status="target", hr_email="careers@acme.ai", ai_score=12, about="Acme builds CV.")
    j1 = companies.queue_company(cid)
    j2 = companies.queue_company(cid)
    assert j1 == j2 and db.get_job(j1)["kind"] == "cold"

    cid2, _ = db.upsert_company({"name": "Beta Labs", "website": "https://beta.ai"})
    db.update_company(cid2, status="target", hr_email="hr@beta.ai", ai_score=10)
    jid, _ = db.upsert_job({"source": "t", "title": "ML Engineer", "company": "Beta Labs", "hr_email": "hr@beta.ai"})
    db.update_job(jid, status="ready")
    assert companies.queue(5) == []          # Acme already queued; Beta has a live opening
    assert db.get_company(cid2)["status"] == "skipped"


def test_cold_email_template_never_mentions_a_posting(monkeypatch):
    monkeypatch.setattr(llm, "generate", lambda *a, **k: (_ for _ in ()).throw(llm.LLMUnavailable("x")))
    job = {"kind": "cold", "title": "AI/ML Engineer (Fresher)", "company": "Acme AI", "source": "cold outreach",
           "description": "Company: Acme AI\nWhat their website says: Acme builds computer vision for retail.\n"
                          "AI/ML focus seen: computer vision, generative AI"}
    out = emailer.write(job)
    core = out["body"].split("\n\n", 1)[1].rsplit("\n\nIf this isn't", 1)[0]
    assert emailer.check(core) == []
    assert "computer vision" in core
    assert "posting" not in core.lower() and "saw" not in core.lower()
    assert out["subject"].startswith("Fresher AI/ML Engineer") and "Acme AI" in out["subject"]


def test_one_email_per_company_across_openings_and_cold(monkeypatch, tmp_path):
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(pipeline.gmail, "save_draft", lambda *a, **k: {"ok": True, "message_id": "<x>"})
    jid, _ = db.upsert_job({"source": "t", "title": "AI Engineer", "company": "Gamma AI", "hr_email": "hr@gamma.ai"})
    did = db.save_draft({"job_id": jid, "company_key": db.company_key("Gamma AI"), "recipient": "hr@gamma.ai",
                         "subject": "s", "body": "b", "resume_path": str(pdf), "idem_key": "k1", "status": "prepared"})
    assert pipeline.push_to_gmail(did)["ok"]
    cid, _ = db.upsert_company({"name": "Gamma AI Pvt Ltd", "website": "https://gamma.ai"})
    db.update_company(cid, status="target", hr_email="careers@gamma.ai", ai_score=9)
    assert companies.queue(5) == []
    assert db.get_company(cid)["status"] in ("skipped", "contacted")
