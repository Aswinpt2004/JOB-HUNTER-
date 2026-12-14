from jobpilot import contacts, db


def test_extracts_plain_obfuscated_and_cloudflare_emails():
    # Cloudflare protected "hr@acme.ai" encoded with key 0x42
    cf = "42" + "".join(f"{ord(ch) ^ 0x42:02x}" for ch in "hr@acme.ai")
    html = f'Mail careers@acme.ai or jobs [at] acme [dot] ai <a data-cfemail="{cf}">x</a> logo@2x.png'
    found = contacts.extract_emails(html)
    assert "careers@acme.ai" in found
    assert "jobs@acme.ai" in found
    assert "hr@acme.ai" in found
    assert not any(e.endswith(".png") for e in found)


def test_blocked_prefixes_domains_and_blocklist():
    assert not contacts.is_usable("noreply@acme.ai")
    assert not contacts.is_usable("info@infopark.in")
    db.block_email("person@acme.ai")
    assert not contacts.is_usable("person@acme.ai")
    assert contacts.is_usable("careers@acme.ai")


def test_rank_prefers_hr_on_company_domain():
    emails = ["info@acme.ai", "careers@acme.ai", "someone@gmail.com"]
    ranked = sorted(emails, key=lambda e: contacts.rank(e, "acme.ai"), reverse=True)
    assert ranked[0] == "careers@acme.ai"
