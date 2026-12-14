"""python -m jobpilot <command>

  web                      start the dashboard (default)
  run [--limit N] [--no-gmail] [--source technopark ...]
                           discover -> screen -> contacts -> tailor -> Gmail Drafts
  run --cold-only          only cold emails to AI companies (no openings)
  companies [--check N]    refresh the company directory and check N company websites
  discover [--source ...]  only fetch + screen + find contacts
  prepare JOB_ID           tailor resume + email for one job (no Gmail)
  draft JOB_ID             prepare (if needed) and save to Gmail Drafts
  status                   counts per status
  check                    test Gemini and Gmail credentials
"""
from __future__ import annotations

import argparse
import json
import sys


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="jobpilot", description="JobPilot v3")
    sub = ap.add_subparsers(dest="cmd")
    w = sub.add_parser("web")
    w.add_argument("--port", type=int)
    w.add_argument("--no-browser", action="store_true")
    r = sub.add_parser("run")
    r.add_argument("--limit", type=int)
    r.add_argument("--no-gmail", action="store_true")
    r.add_argument("--source", action="append")
    r.add_argument("--no-cold", action="store_true", help="skip cold emails to companies")
    r.add_argument("--cold-only", action="store_true", help="only cold emails to companies")
    co = sub.add_parser("companies", help="refresh the company directory and check websites")
    co.add_argument("--check", type=int, default=60, help="how many company websites to check")
    d = sub.add_parser("discover")
    d.add_argument("--source", action="append")
    p = sub.add_parser("prepare")
    p.add_argument("job_id", type=int)
    g = sub.add_parser("draft")
    g.add_argument("job_id", type=int)
    sub.add_parser("status")
    sub.add_parser("check")
    args = ap.parse_args(argv)

    from . import db
    db.init()

    if args.cmd in (None, "web"):
        from .web.server import serve
        serve(port=getattr(args, "port", None), open_browser=not getattr(args, "no_browser", False))
        return 0

    from . import pipeline
    if args.cmd == "run":
        print(json.dumps(pipeline.run_all(limit=args.limit, sources=args.source, to_gmail=not args.no_gmail,
                                          cold=False if args.no_cold else None, openings=not args.cold_only),
                         indent=2, default=str))
    elif args.cmd == "companies":
        from . import companies
        companies.discover(force=True)
        companies.check(args.check)
        print(json.dumps(db.company_counts(), indent=2))
    elif args.cmd == "discover":
        pipeline.discover(args.source)
        pipeline.screen_new()
        pipeline.find_contacts()
    elif args.cmd == "prepare":
        d = pipeline.prepare(args.job_id)
        print(json.dumps({k: d[k] for k in ("id", "recipient", "subject", "resume_path", "resume_meta")}, indent=2))
        print("\n" + d["body"])
    elif args.cmd == "draft":
        d = db.latest_draft_for_job(args.job_id) or pipeline.prepare(args.job_id)
        print(json.dumps(pipeline.push_to_gmail(d["id"]), indent=2))
    elif args.cmd == "status":
        print(json.dumps(db.status_counts(), indent=2))
    elif args.cmd == "check":
        from . import gmail, llm
        try:
            llm.generate("Reply with the single word OK.", max_tokens=10, use_cache=False)
            print("Gemini: OK")
        except llm.LLMUnavailable as e:
            print(f"Gemini: NOT OK ({e})")
        print("Gmail:", json.dumps(gmail.check_login()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
