"""Exact-2-page resume renderer (ReportLab), modelled on Aswin_P_T_Reference.pdf.

How the fill works
  1. Content is a list of blocks (headings, paragraphs, bullets). Bullets carry a priority.
  2. For each typography (font size x line spacing, in preference order) we drop the lowest-priority
     optional bullets until the document fits in exactly N pages.
  3. Blocks are paginated top-down; headings/titles are kept with the next block.
  4. Any space left on a page is spread across the gaps on that page (vertical justification),
     within caps, so the last line of every page sits on the bottom margin.
  5. The first typography whose pages are all >= min_fill wins.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import Flowable, Paragraph

from ..config import settings

PAGE_W, PAGE_H = A4

# --------------------------------------------------------------------------- fonts
_FONTS: dict[str, str] | None = None


def fonts() -> dict[str, str]:
    """Register Times New Roman (embedded TTF) when available, else the built-in Times."""
    global _FONTS
    if _FONTS is not None:
        return _FONTS
    candidates = [Path("C:/Windows/Fonts"), Path("/usr/share/fonts/truetype/msttcorefonts"),
                  Path("/Library/Fonts"), Path("/usr/share/fonts/truetype/liberation")]
    names = {"regular": ["times.ttf", "Times New Roman.ttf", "LiberationSerif-Regular.ttf"],
             "bold": ["timesbd.ttf", "Times New Roman Bold.ttf", "LiberationSerif-Bold.ttf"],
             "italic": ["timesi.ttf", "Times New Roman Italic.ttf", "LiberationSerif-Italic.ttf"],
             "bolditalic": ["timesbi.ttf", "Times New Roman Bold Italic.ttf", "LiberationSerif-BoldItalic.ttf"]}
    found: dict[str, Path] = {}
    for style, files in names.items():
        for d in candidates:
            for f in files:
                if (d / f).exists():
                    found.setdefault(style, d / f)
    if len(found) == 4:
        from reportlab.pdfbase.pdfmetrics import registerFontFamily
        for style, path in found.items():
            pdfmetrics.registerFont(TTFont(f"RS-{style}", str(path)))
        registerFontFamily("RS-regular", normal="RS-regular", bold="RS-bold",
                           italic="RS-italic", boldItalic="RS-bolditalic")
        _FONTS = {"regular": "RS-regular", "bold": "RS-bold", "italic": "RS-italic", "embedded": "yes"}
    else:
        _FONTS = {"regular": "Times-Roman", "bold": "Times-Bold", "italic": "Times-Italic", "embedded": ""}
    return _FONTS


def esc(text: str) -> str:
    text = html.escape(text or "", quote=False)
    if not fonts()["embedded"]:   # built-in Type1 fonts only cover Latin-1-ish characters
        text = (text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2019", "'")
                .replace("\u00b2", "2").replace("\u03c3", "sigma"))
    return text


# --------------------------------------------------------------------------- flowables
class Rule(Flowable):
    """Text with a thin coloured rule underneath (name, headline, section headings)."""

    def __init__(self, para: Paragraph, rule_color: colors.Color, gap: float, thickness: float = 0.8):
        super().__init__()
        self.para, self.rule_color, self.gap, self.thickness = para, rule_color, gap, thickness

    def wrap(self, aw: float, ah: float) -> tuple[float, float]:
        self.aw = aw
        _, h = self.para.wrap(aw, ah)
        self.ph = h
        return aw, h + self.gap + self.thickness

    def draw(self) -> None:
        self.para.drawOn(self.canv, 0, self.gap + self.thickness)
        self.canv.setStrokeColor(self.rule_color)
        self.canv.setLineWidth(self.thickness)
        self.canv.line(0, self.thickness / 2, self.aw, self.thickness / 2)


@dataclass
class Block:
    kind: str                     # heading | para | bullet | title | header ...
    make: Any                     # callable(T) -> Flowable
    gap: float                    # base gap above, in units of the body font size
    stretch: float                # how much of the leftover space this gap may absorb (weight)
    cap: float                    # max extra gap in pt
    keep_next: bool = False
    item_id: str | None = None    # optional item this block belongs to (for dropping)
    priority: float = 1000.0      # lower = dropped first


@dataclass
class Typo:
    size: float
    spacing: float

    @property
    def leading(self) -> float:
        return round(self.size * self.spacing, 2)


@dataclass
class Layout:
    typo: Typo
    pages: list[list[tuple[Block, Flowable, float, float]]] = field(default_factory=list)  # (block, fl, gap, h)
    fills: list[float] = field(default_factory=list)          # natural fill per page
    justified: list[float] = field(default_factory=list)      # after spreading leftover space
    dropped: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- styles
def _styles(t: Typo) -> dict[str, ParagraphStyle]:
    f = fonts()
    accent = colors.HexColor(settings().get("resume.accent_color", "#1F4E79"))
    body = ParagraphStyle("body", fontName=f["regular"], fontSize=t.size, leading=t.leading,
                          alignment=TA_JUSTIFY, textColor=colors.black)
    return {
        "name": ParagraphStyle("name", parent=body, fontName=f["bold"], fontSize=t.size + 8,
                               leading=t.size + 10, textColor=accent, alignment=TA_LEFT),
        "headline": ParagraphStyle("headline", parent=body, fontSize=t.size + 3.2, leading=t.size + 5,
                                   textColor=accent, alignment=TA_LEFT),
        "contact": ParagraphStyle("contact", parent=body, fontSize=t.size - 0.3, alignment=TA_LEFT,
                                  leading=t.leading * 0.98),
        "heading": ParagraphStyle("heading", parent=body, fontName=f["bold"], fontSize=t.size + 2,
                                  leading=t.size + 3.5, textColor=accent, alignment=TA_LEFT),
        "body": body,
        "left": ParagraphStyle("left", parent=body, alignment=TA_LEFT),
        "title": ParagraphStyle("title", parent=body, fontName=f["bold"], alignment=TA_LEFT),
        "stack": ParagraphStyle("stack", parent=body, fontName=f["italic"], alignment=TA_LEFT,
                                textColor=colors.HexColor("#333333")),
        "bullet": ParagraphStyle("bullet", parent=body, leftIndent=t.size * 2.1, bulletIndent=t.size * 0.9,
                                 bulletFontName=f["regular"], bulletFontSize=t.size * 0.9),
        "skill": ParagraphStyle("skill", parent=body, alignment=TA_LEFT, leftIndent=t.size * 2.1,
                                bulletIndent=t.size * 0.9, bulletFontSize=t.size * 0.9),
    }


def _rule_color() -> colors.Color:
    return colors.HexColor(settings().get("resume.rule_color", "#8DB3E2"))


# --------------------------------------------------------------------------- content -> blocks
def _bold_lead(text: str) -> str:
    """'DVAS (land): Built ...' -> '<b>DVAS (land):</b> Built ...'"""
    m = re.match(r"^([^:]{2,40}):\s+(.*)$", text)
    if m and not re.search(r"\d", m.group(1)):
        return f"<b>{esc(m.group(1))}:</b> {esc(m.group(2))}"
    return esc(text)


def _link(url: str) -> str:
    shown = re.sub(r"^https?://(www\.)?", "", url or "").rstrip("/")
    return f'<link href="{html.escape(url)}">{esc(shown)}</link>' if url else ""


def build_blocks(c: dict[str, Any]) -> list[Block]:
    B: list[Block] = []
    rc = _rule_color()

    def P(style: str, text: str, bullet: bool = False):
        return lambda t, s=style, x=text, b=bullet: Paragraph(x, _styles(t)[s], bulletText="\u2022" if b else None)

    # Header ------------------------------------------------------------
    B.append(Block("name", lambda t: Rule(Paragraph(esc(c["name"]).upper(), _styles(t)["name"]), rc, 2.0, 1.0),
                   0, 0, 0))
    if c.get("headline"):
        B.append(Block("headline", lambda t: Rule(Paragraph(esc(c["headline"]), _styles(t)["headline"]), rc, 2.5, 0.6),
                       0.25, 0.5, 4))
    ct = c["contact"]
    line1 = " &nbsp;| &nbsp;".join(x for x in [
        f"<b>Phone:</b> {esc(ct.get('phone', ''))}" if ct.get("phone") else "",
        f"<b>Email:</b> {_link('mailto:' + ct['email']).replace('mailto:', '')}" if ct.get("email") else "",
        f"<b>Location:</b> {esc(ct.get('location', ''))}" if ct.get("location") else ""] if x)
    line2 = " &nbsp;| &nbsp;".join(x for x in [
        f"<b>LinkedIn:</b> {_link(ct['linkedin'])}" if ct.get("linkedin") else "",
        f"<b>GitHub:</b> {_link(ct['github'])}" if ct.get("github") else "",
        f"<b>Portfolio:</b> {_link(ct['portfolio'])}" if ct.get("portfolio") else ""] if x)
    B.append(Block("contact", P("contact", line1), 0.45, 0.5, 4))
    B.append(Block("contact", P("contact", line2), 0.05, 0.1, 1))

    def heading(text: str, gap: float = 0.75) -> None:
        B.append(Block("heading", lambda t, x=text: Rule(Paragraph(esc(x), _styles(t)["heading"]), rc, 1.6, 0.6),
                       gap, 4.0, 14, keep_next=True))

    # Summary -----------------------------------------------------------
    heading("PROFESSIONAL SUMMARY")
    B.append(Block("para", P("body", esc(c["summary"])), 0.3, 1.0, 5))

    # Education ---------------------------------------------------------
    heading("EDUCATION")
    for i, e in enumerate(c["education"]):
        B.append(Block("title", P("title", esc(e["degree"])), 0.3 if i == 0 else 0.45, 1.5, 6, keep_next=True))
        B.append(Block("para", P("left", f"{esc(e['institution'])} ({esc(e['dates'])})"), 0.05, 0.2, 1.5))

    # Skills ------------------------------------------------------------
    heading("TECHNICAL SKILLS")
    for i, g in enumerate(c["skills"]):
        B.append(Block("skill", P("skill", f"<b>{esc(g['label'])}:</b> {esc(', '.join(g['items']))}", True),
                       0.3 if i == 0 else 0.08, 0.6, 2.5))

    # Experience --------------------------------------------------------
    heading("EXPERIENCE")
    for ei, e in enumerate(c["experience"]):
        head = f"<b>{esc(e['company'])} \u2014 {esc(e['role'])}</b> ({esc(e['dates'])})"
        B.append(Block("title", P("left", head), 0.3 if ei == 0 else 0.75, 3.0, 10, keep_next=True))
        for bi, b in enumerate(e["bullets"]):
            # first two bullets of every role are mandatory; later ones are optional, ranked by order
            prio = 1000 if bi < 2 else 200 - bi * 12 - ei * 5
            B.append(Block("bullet", P("bullet", _bold_lead(b["text"]), True), 0.12, 0.8, 3,
                           item_id=b["id"], priority=prio))

    # Projects ----------------------------------------------------------
    heading("PROJECTS")
    for pi, p in enumerate(c["projects"]):
        # the top 4 projects are mandatory; later ones can be dropped whole (title+stack+bullets)
        p_prio = 1000 if pi < 4 else 140 - pi * 10
        B.append(Block("title", P("title", esc(p["name"])), 0.3 if pi == 0 else 0.7, 3.0, 10,
                       keep_next=True, item_id=p["id"], priority=p_prio))
        if p.get("stack"):
            B.append(Block("stack", P("stack", esc(" \u00b7 ".join(p["stack"]))), 0.05, 0.2, 1, keep_next=True,
                           item_id=p["id"], priority=p_prio))
        for bi, b in enumerate(p["bullets"]):
            # a project's extra bullets always go before the project itself
            iid, prio = (p["id"], p_prio) if bi == 0 else (b["id"], min(p_prio - 1, 100 - pi * 8 - bi * 5))
            B.append(Block("bullet", P("bullet", esc(b["text"]), True), 0.1, 0.8, 3, item_id=iid, priority=prio))
    return B


# --------------------------------------------------------------------------- layout engine
def _frame() -> tuple[float, float, float, float]:
    m = settings().get("resume.margins_pt", {}) or {}
    return (float(m.get("left", 50)), float(m.get("right", 42)), float(m.get("top", 36)), float(m.get("bottom", 30)))


def paginate(blocks: list[Block], t: Typo) -> Layout:
    left, right, top, bottom = _frame()
    width, avail = PAGE_W - left - right, PAGE_H - top - bottom
    lay = Layout(t)
    made = [(b, b.make(t)) for b in blocks]
    heights = [fl.wrap(width, avail)[1] for _, fl in made]
    page: list[tuple[Block, Flowable, float, float]] = []
    used = 0.0
    i = 0
    while i < len(made):
        # group = this block + following blocks it must stay with
        j = i
        while j < len(made) - 1 and made[j][0].keep_next:
            j += 1
        group = list(range(i, j + 1))
        need = 0.0
        for k in group:
            g = 0.0 if (not page and k == i) else made[k][0].gap * t.size
            need += g + heights[k]
        if page and used + need > avail + 0.01:
            lay.pages.append(page)
            lay.fills.append(used / avail)
            page, used = [], 0.0
            continue
        for k in group:
            g = 0.0 if not page else made[k][0].gap * t.size
            page.append((made[k][0], made[k][1], g, heights[k]))
            used += g + heights[k]
        i = j + 1
    if page:
        lay.pages.append(page)
        lay.fills.append(used / avail)
    # vertical justification
    for pg, fill in zip(lay.pages, lay.fills):
        extra = avail * (1 - fill)
        stretchable = [(n, b) for n, (b, _, _, _) in enumerate(pg) if n > 0 and b.stretch > 0]
        total_w = sum(b.stretch for _, b in stretchable) or 1
        added = 0.0
        # iterate: distribute, cap, redistribute remainder among uncapped gaps
        caps = {n: b.cap for n, b in stretchable}
        alloc = {n: 0.0 for n, _ in stretchable}
        remaining = extra
        for _ in range(6):
            live = [(n, b) for n, b in stretchable if alloc[n] < caps[n] - 1e-6]
            w = sum(b.stretch for _, b in live)
            if remaining <= 1e-3 or not live or w == 0:
                break
            for n, b in live:
                give = min(caps[n] - alloc[n], remaining * b.stretch / w)
                alloc[n] += give
            remaining = extra - sum(alloc.values())
        added = sum(alloc.values())
        for n, a in alloc.items():
            b, fl, g, h = pg[n]
            pg[n] = (b, fl, g + a, h)
        _ = total_w
        lay.justified.append(min(1.0, fill + added / avail))
    return lay


def fit(content: dict[str, Any], pages: int | None = None) -> Layout:
    pages = pages or int(settings().get("resume.pages", 2))
    min_fill = float(settings().get("resume.min_fill", 0.97))
    sizes = settings().get("resume.font_sizes", [10.0, 10.5, 9.5, 11.0])
    spacings = settings().get("resume.line_spacings", [1.22, 1.28, 1.16, 1.34])
    all_blocks = build_blocks(content)
    best: Layout | None = None
    best_key: tuple = ()
    best_valid: Layout | None = None
    best_valid_score = -1e9
    for rank, size in enumerate(sizes):
        for sp in spacings:
            t = Typo(float(size), float(sp))
            blocks = list(all_blocks)
            dropped: list[str] = []
            while True:
                lay = paginate(blocks, t)
                if len(lay.pages) <= pages:
                    break
                optional = sorted({b.item_id: b.priority for b in blocks if b.item_id and b.priority < 1000}.items(),
                                  key=lambda kv: kv[1])
                if not optional:
                    break
                victim = optional[0][0]
                dropped.append(victim)
                blocks = [b for b in blocks if b.item_id != victim]
            lay.dropped = dropped
            if len(lay.pages) != pages:
                continue
            if all(f >= min_fill for f in lay.justified):
                # Prefer pages filled by text rather than by stretched gaps; mild preference for the
                # configured font-size order and for keeping content.
                score = min(lay.fills) - 0.02 * rank - 0.01 * len(dropped)
                if score > best_valid_score:
                    best_valid, best_valid_score = lay, score
                continue
            key = (min(lay.justified), -len(dropped))
            if best is None or key > best_key:
                best, best_key = lay, key
    if best_valid is not None:
        return best_valid
    if best is None:
        raise RuntimeError(f"Could not lay the resume out on {pages} pages with any typography")
    return best


def draw(lay: Layout, out: Path, title: str, author: str) -> None:
    left, right, top, bottom = _frame()
    out.parent.mkdir(parents=True, exist_ok=True)
    cv = rl_canvas.Canvas(str(out), pagesize=A4, pageCompression=1)
    cv.setTitle(title)
    cv.setAuthor(author)
    cv.setSubject("Resume")
    for pg in lay.pages:
        y = PAGE_H - top
        for _, fl, g, h in pg:
            y -= g
            fl.drawOn(cv, left, y - h)
            y -= h
        cv.showPage()
    cv.save()


def measure_pdf(path: Path) -> dict[str, Any]:
    """Independent check with PyMuPDF: page count and how far down each page the text reaches."""
    import pymupdf
    _, _, top, bottom = _frame()
    avail = PAGE_H - top - bottom
    out = {"pages": 0, "fill": []}
    with pymupdf.open(path) as doc:
        out["pages"] = doc.page_count
        for p in doc:
            ys = [b[3] for b in p.get_text("blocks") if b[4].strip()]
            out["fill"].append(round((max(ys) - top) / avail, 3) if ys else 0.0)
    return out


def render_resume(content: dict[str, Any], out: Path, title: str) -> dict[str, Any]:
    lay = fit(content)
    draw(lay, out, title, content.get("name", ""))
    m = measure_pdf(out)
    return {
        "path": str(out), "pages": m["pages"], "fill": m["fill"],
        "font_size": lay.typo.size, "line_spacing": lay.typo.spacing,
        "natural_fill": [round(f, 3) for f in lay.fills], "dropped": lay.dropped,
    }
