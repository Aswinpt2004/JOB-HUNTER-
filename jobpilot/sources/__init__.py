"""Job sources. Each module exposes NAME and fetch(log) -> iterable of job dicts.

A job dict has: source, source_id, url, title, company, company_website, location,
experience, description, posted_at, closes_at, hr_email, email_source.
"""
from __future__ import annotations

from . import greenhouse, infopark, lever, remotive, technopark

ALL = {m.NAME: m for m in (technopark, infopark, remotive, greenhouse, lever)}
