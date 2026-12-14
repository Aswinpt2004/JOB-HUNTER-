# JobPilot v3

Two ways of reaching companies, both ending in your **Gmail Drafts** with a tailored **2-page resume
(named after the company)**:

1. **Openings**: finds fresher AI/ML job openings, gets the HR email, writes an application email.
2. **Cold emails**: finds AI/ML companies (Technopark + Infopark directories, ~1000 companies), checks each
   company's website for real AI/ML work and an HR email, and writes a short cold email asking about current
   or upcoming fresher roles, mentioning what that company actually does (from its own website).

Nothing is ever sent automatically: you open Gmail, read the draft and press Send.

```
Technopark · Infopark · Greenhouse · Lever · Remotive · "Add a job"
      │
      ▼  screening.py   role fits? not senior? ≤ 2 yrs asked? target city? fit score ≥ 65
      ▼  contacts.py    HR email from the listing → job text → company website (MX-checked)
      ▼  resume/        Gemini picks + orders your real bullets → verifier → exact 2 full pages
      ▼  emailer.py     90–140 words, humble tone, one real project, opt-out line
      ▼  gmail.py       IMAP → [Gmail]/Drafts, attachment "<Company>.pdf"
```

## Start

Double-click `run.bat`, or:

```powershell
.\venv\Scripts\python.exe -m jobpilot          # dashboard at http://127.0.0.1:8000
```

In the dashboard press **Run now**. Then open Gmail → Drafts.

Command line:

```powershell
python -m jobpilot run --limit 10     # whole pipeline, up to 10 Gmail drafts
python -m jobpilot run --no-gmail     # tailor everything, push nothing (review in the dashboard first)
python -m jobpilot run --cold-only    # only cold emails to AI companies
python -m jobpilot run --no-cold      # only openings
python -m jobpilot companies --check 150   # refresh the company directory, check 150 websites
python -m jobpilot discover           # only find openings + emails
python -m jobpilot prepare 42         # tailor resume + email for job 42
python -m jobpilot draft 42           # ...and save it to Gmail Drafts
python -m jobpilot check              # test Gemini + Gmail credentials
python -m pytest tests -q
```

## Your rules (all in `config.yaml`)

| Rule | Where |
|---|---|
| Target roles (CV, GenAI/LLM, ML, data science, research, Python backend) | `target_roles` |
| Reject senior/lead/manager, II/III grades, sales, QA, DevOps, PHP, trainers… | `reject_title_patterns` |
| Max years of experience asked | `candidate.max_experience_years` (2) |
| Cities: TVM, Kochi, Bangalore, Hyderabad, Remote India | `locations` |
| Minimum fit score | `matching.min_score` (65) |
| Only jobs with a real HR email get a draft | always |
| One application per company; 30-day company cooldown; no repeat to the same address | `drafting.company_cooldown_days` |
| Max Gmail drafts per day (openings + cold) | `drafting.daily_draft_cap` (30) |
| Resume file name | `drafting.resume_filename` (`{company}`) |
| Email: 90–140 words, banned phrases, mandatory opt-out line | `email_rules` |
| Resume: exactly 2 pages, each ≥ 97 % filled | `resume.pages`, `resume.min_fill` |
| Cold emails per day, minimum AI score of the company website, never re-email a company within 180 days | `cold_outreach` |
| A company gets either an opening application or a cold email, never both | always |

**No fabrication.** Everything on the resume comes from `data/master_resume.json`. Gemini may only
choose, order and lightly reword. A reworded bullet that adds a number or a technology not in the original
bullet is thrown away, and so is any skill that is not in your master resume. Without Gemini (no key or
quota used up) a keyword-based ordering and a template email are used, so the pipeline never stops.

**Exactly two full pages.** `resume/render.py` lays the resume out with ReportLab in the style of
`Aswin_P_T_Reference.pdf` (Times, blue headings with rules). It tries several font sizes and line
spacings and drops the least relevant optional bullets until the content fits exactly 2 pages, then
spreads any leftover space across the gaps so both pages end on the bottom margin. PyMuPDF re-measures the
finished PDF, and the fill is shown in the dashboard.

To update your resume, edit `data/master_resume.json` (add bullets with a new `id`).

## Files

```
jobpilot/
  config.py  db.py  llm.py  http.py
  sources/     technopark, infopark, greenhouse, lever, remotive
  screening.py contacts.py emailer.py gmail.py pipeline.py
  companies.py company directory, website check, cold-email queue
  resume/      tailor.py (LLM + verifier), render.py (2-page engine)
  web/         server.py (FastAPI) + static/ (dashboard, no CDN)
tests/         pytest
legacy/        the old v1/v2 code, kept for reference
data/          master_resume.json, answers.json, jobpilot.sqlite3
output/resumes/job_<id>/<Company>.pdf
```
