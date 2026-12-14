from jobpilot import db, emailer, gmail, llm, pipeline

JOB = {"title": "Computer Vision Engineer", "company": "Acme AI Pvt Ltd", "source": "technopark",
       "description": "OpenCV, PyTorch, object detection and tracking on drone video. Freshers welcome."}


def test_rules_check():
    good = " ".join(["word"] * 110)
    assert emailer.check(good) == []
    assert any("words" in p for p in emailer.check("too short"))
    assert any("banned" in p for p in emailer.check(good + " I have a proven track record"))
    assert any("greeting" in p for p in emailer.check("Dear Sir, " + good))


def test_fallback_template_passes_rules_and_has_opt_out(monkeypatch):
    def no_llm(*a, **k):
        raise llm.LLMUnavailable("test")
    monkeypatch.setattr(llm, "generate", no_llm)
    out = emailer.write(JOB)
    assert out["method"] == "template"
    body_core = out["body"].split("\n\n", 1)[1].rsplit("\n\nIf this isn't", 1)[0]
    assert emailer.check(body_core) == []
    assert "If this isn't the right contact, let me know and I won't follow up." in out["body"]
    assert out["body"].startswith("Dear Hiring Team at Acme AI Pvt Ltd,")
    assert out["subject"] == "Application: Computer Vision Engineer - Aswin P T"


def test_resume_filename_is_company_name():
    assert pipeline.resume_filename({"company": "Acme AI Pvt. Ltd.", "title": "x"}) == "Acme AI Pvt. Ltd.pdf"
    assert pipeline.resume_filename({"company": 'Bad/Name: "Co"', "title": "x"}) == "Bad Name Co.pdf"


def test_company_key_and_job_dedupe():
    assert db.company_key("Polus Solutions (P) Ltd") == db.company_key("POLUS SOLUTIONS PVT. LTD.")
    j = {"source": "technopark", "title": "AI Engineer", "company": "Acme AI Pvt Ltd", "description": "a"}
    a, created_a = db.upsert_job(j)
    b, created_b = db.upsert_job({**j, "source": "infopark", "company": "ACME AI Private Limited",
                                  "description": "longer description", "hr_email": "hr@acme.ai"})
    assert a == b and created_a and not created_b
    assert db.get_job(a)["hr_email"] == "hr@acme.ai"


def test_company_cooldown_blocks_second_draft(monkeypatch, tmp_path):
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    calls = []
    monkeypatch.setattr(gmail, "save_draft", lambda *a, **k: calls.append(a) or {"ok": True, "message_id": "<x>"})
    ids = []
    for title in ("AI Engineer", "ML Engineer"):
        jid, _ = db.upsert_job({"source": "t", "title": title, "company": "Acme AI", "hr_email": "hr@acme.ai"})
        ids.append(db.save_draft({"job_id": jid, "company_key": db.company_key("Acme AI"), "recipient": "hr@acme.ai",
                                  "subject": "s", "body": "b", "resume_path": str(pdf), "idem_key": f"k{jid}",
                                  "status": "prepared"}))
    assert pipeline.push_to_gmail(ids[0])["ok"]
    second = pipeline.push_to_gmail(ids[1])
    assert not second["ok"] and "already drafted" in second["message"]
    assert len(calls) == 1
    assert pipeline.push_to_gmail(ids[1], force=True)["ok"]


def test_gmail_message_has_named_attachment_and_key(tmp_path, monkeypatch):
    monkeypatch.setenv("GMAIL_USER", "me@gmail.com")
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    msg = gmail.build_message("hr@acme.ai", "Subj", "Body", pdf, "Acme AI.pdf", "jp3-abc")
    assert msg["X-JobPilot-Key"] == "jp3-abc"
    names = [p.get_filename() for p in msg.walk() if p.get_filename()]
    assert names == ["Acme AI.pdf"]
