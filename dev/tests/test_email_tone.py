import pytest
from src.email_writer import score_email_tone, build_polite_fallback
from src.models import Job, JDParsed, MasterResume

SAMPLE_JOB = Job(
    id="test_job_1",
    company="Techversant Infotech",
    title="Junior Python Engineer",
    location="Thiruvananthapuram, Kerala",
    url="https://technopark.in/job-details/34297",
    description="Looking for Python developer with FastAPI and PostgreSQL.",
    source="technopark_tvm",
    recruiter_email="careers@techversantinfotech.com"
)

SAMPLE_JD = JDParsed(
    role="Junior Python Engineer",
    seniority="junior",
    must_have_skills=["Python", "FastAPI", "SQL"],
    nice_to_have_skills=["Docker", "Git"],
    responsibilities=["Build backend microservices", "Optimize database queries"],
    domain="AI / Web"
)


def test_polite_fallback_tone():
    from src.pipeline import load_master_resume
    master_resume = load_master_resume()
    subject, body = build_polite_fallback(SAMPLE_JOB, SAMPLE_JD, master_resume)
    metrics = score_email_tone(body)

    assert metrics["score"] >= 8.5, f"Tone score {metrics['score']} too low!"
    assert metrics["has_optout"] is True
    assert metrics["has_humble_cta"] is True
    assert len(metrics["banned_phrases"]) == 0
    assert 80 <= metrics["word_count"] <= 160


def test_pushy_sales_email_gets_low_score():
    pushy_body = """
    Hi Techversant Team,

    Over the past few years, I have established a proven track record delivering enterprise AI architectures.
    I am the ideal candidate for your opening and want to discuss synergies.

    Would you be open to a brief 10-minute conversation this week to discuss how my technical skill set supports your roadmap?

    Best regards,
    Aswin
    """
    metrics = score_email_tone(pushy_body)
    assert metrics["score"] < 5.0, f"Expected low score for pushy email but got {metrics['score']}"
    assert len(metrics["banned_phrases"]) >= 3
    assert metrics["has_optout"] is False


def test_dynamic_tailored_email_differs_by_project_and_role():
    from jobpilot.core.models import Job as V2Job, TailoredResume, ResumeProjectItem, ResumeBullet, ResumeContactInfo
    from jobpilot.tailor.email_writer import build_dynamic_tailored_email, score_email_tone

    contact = ResumeContactInfo(
        name="Aswin P T",
        email="aswinsureshpt@gmail.com",
        phone="+91 88913 81713",
        location="Kerala"
    )

    # Job 1: Computer Vision Drone
    job_cv = V2Job(
        id="job_cv_1",
        company="DroneTech",
        title="Computer Vision Engineer",
        location="Bengaluru",
        url="https://example.com/cv",
        description="Looking for RF-DETR and PyTorch drone video perception."
    )
    tailored_cv = TailoredResume(
        contact=contact,
        headline="Computer Vision Engineer",
        summary="CV and drone video perception",
        skills={"CV": ["RF-DETR", "PyTorch"]},
        experience=[],
        projects=[
            ResumeProjectItem(
                name="DVAS Drone Video Perception",
                bullets=[ResumeBullet(text="Tuned RF-DETR thresholds removing 3,213 false detections.")]
            )
        ],
        education=[]
    )

    # Job 2: LLM RAG
    job_llm = V2Job(
        id="job_llm_1",
        company="LangCorp",
        title="LLM Application Engineer",
        location="Kochi",
        url="https://example.com/llm",
        description="Looking for Llama-3 and FastAPI RAG assistants."
    )
    tailored_llm = TailoredResume(
        contact=contact,
        headline="LLM Engineer",
        summary="LLM and RAG applications",
        skills={"LLM": ["Llama-3", "FastAPI"]},
        experience=[],
        projects=[
            ResumeProjectItem(
                name="Offline Malayalam-English RAG",
                bullets=[ResumeBullet(text="Built an offline RAG chatbot on Llama-3 with Ollama.")]
            )
        ],
        education=[]
    )

    sub_cv, body_cv, score_cv = build_dynamic_tailored_email(job_cv, tailored_cv)
    sub_llm, body_llm, score_llm = build_dynamic_tailored_email(job_llm, tailored_llm)

    # 1. Emails must be distinct
    assert sub_cv != sub_llm
    assert body_cv != body_llm
    assert "DroneTech" in body_cv
    assert "LangCorp" in body_llm
    assert "DVAS" in body_cv
    assert "Offline Malayalam-English RAG" in body_llm

    # 2. Tone scores must pass
    assert score_cv >= 8.0
    assert score_llm >= 8.0


def test_generate_tailored_email_llm_json(monkeypatch):
    from unittest.mock import patch
    from jobpilot.core.models import Job as V2Job, TailoredResume, ResumeProjectItem, ResumeBullet, ResumeContactInfo
    from jobpilot.tailor.email_writer import generate_tailored_email

    contact = ResumeContactInfo(
        name="Aswin P T",
        email="aswinsureshpt@gmail.com",
        phone="+91 88913 81713",
        location="Kerala"
    )

    job = V2Job(
        id="job_fastapi",
        company="Accubits",
        title="Python Backend Engineer",
        location="Thiruvananthapuram",
        url="https://example.com",
        description="FastAPI, async PostgreSQL, Redis."
    )
    tailored = TailoredResume(
        contact=contact,
        headline="Python Backend Engineer",
        summary="FastAPI services and Docker",
        skills={"Backend": ["FastAPI", "PostgreSQL", "Docker"]},
        experience=[],
        projects=[
            ResumeProjectItem(
                name="Clinical Document Extraction API",
                bullets=[ResumeBullet(text="Constructed FastAPI microservices extracting medical entities from PDF/DOCX.")]
            )
        ],
        education=[]
    )

    mock_llm_payload = """{
      "subject": "Application: Python Backend Engineer — Aswin P T (Accubits)",
      "body": "Hi Accubits Team,\\n\\nI am writing to express my interest in the Python Backend Engineer role. As a recent M.Sc. in Machine Intelligence graduate, I have hands-on experience building asynchronous microservices with FastAPI and PostgreSQL. For my Clinical Document Extraction API, I constructed FastAPI pipelines parsing unstructured clinical records into validated schemas with clean error handling. I am eager to contribute clean, well-tested code to your backend services and would welcome the opportunity for an interview or technical assessment.\\n\\nIf this isn't the right contact, let me know and I won't follow up.\\n\\nBest regards,\\nAswin P T\\n+91 88913 81713\\nPortfolio: https://codedbyaswinpt.vercel.app/\\nGitHub: https://github.com/Aswinpt2004\\nLinkedIn: www.linkedin.com/in/aswinpt2004"
    }"""

    with patch("jobpilot.tailor.email_writer.generate", return_value=mock_llm_payload) as mock_gen:
        sub, body, score = generate_tailored_email(job, tailored)
        assert mock_gen.called
        # Check max_output_tokens was passed to enforce limit
        _, kwargs = mock_gen.call_args
        assert kwargs.get("max_output_tokens") == 350
        assert "Accubits" in sub
        assert "Clinical Document Extraction API" in body
        assert "If this isn't the right contact, let me know and I won't follow up." in body
        assert score >= 8.5


