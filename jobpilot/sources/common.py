from __future__ import annotations

import html as html_lib
import re

from bs4 import BeautifulSoup


def html_to_text(raw: str | None) -> str:
    """HTML -> readable plain text with line breaks kept for lists/paragraphs."""
    if not raw:
        return ""
    if "<" not in raw:
        return html_lib.unescape(raw).strip()
    soup = BeautifulSoup(raw, "html.parser")
    for li in soup.find_all("li"):
        li.insert_before("\n- ")
    for tag in soup.find_all(["p", "br", "div", "h1", "h2", "h3", "h4", "ul", "ol"]):
        tag.insert_after("\n")
    text = soup.get_text()
    text = text.replace(" ", " ").replace(" ", " ").replace("�", "-")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()
