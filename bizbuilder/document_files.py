"""The document agent authors plain text."""
from __future__ import annotations

import io
import json
import re
import zipfile

MAX_BYTES = 160_000
COUNTS = {"plan": (5, 20), "summary": (2, 6), "slides": (6, 14), "bank": (4, 4)}
BANK_FILES = ("01-loan-request", "02-business-profile", "03-repayment-analysis", "04-evidence-checklist")


def _text(value, limit: int, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or re.search(
            r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", value):
        raise ValueError(f"{field} must be plain text of 1–{limit} characters")
    return " ".join(value.split())


def validate(kind: str, raw: bytes) -> list[dict]:
    if len(raw) > MAX_BYTES:
        raise ValueError(f"File exceeds {MAX_BYTES} bytes")
    sections = json.loads(raw.decode("utf-8"))
    lo, hi = COUNTS[kind]
    if not isinstance(sections, list) or not lo <= len(sections) <= hi:
        raise ValueError(f"Expected a list of {lo}–{hi} sections")
    slides = kind == "slides"
    for i, s in enumerate(sections, 1):
        if not isinstance(s, dict) or s.keys() - {"title", "text", "source", "table"}:
            raise ValueError(f"Section {i} needs title, text, source and optionally table")
        s["title"] = _text(s.get("title"), 75 if slides else 140, f"Title {i}")
        s["source"] = _text(s.get("source"), 115 if slides else 600, f"Source {i}")
        lines = s.get("text")
        limit = 3 if slides else 24
        if not isinstance(lines, list) or not 1 <= len(lines) <= limit:
            raise ValueError(f"Section {i} needs an array of 1–{limit} paragraphs")
        s["text"] = [_text(line, 115 if slides else 3000, f"Section {i} paragraph") for line in lines]
        if "table" in s:
            rows = s["table"]
            if slides or not isinstance(rows, list) or not 2 <= len(rows) <= 30:
                raise ValueError(f"Section {i} needs 2–30 table rows. Omit tables on slides")
            for j, row in enumerate(rows):
                if not isinstance(row, list) or not 2 <= len(row) <= 6 or len(row) != len(rows[0]):
                    raise ValueError(f"Section {i} needs 2–6 columns, the same on each row")
                rows[j] = [_text(cell, 240, f"Section {i} cell") for cell in row]
    return sections


def _word(title: str, caption: str, sections: list[dict]) -> bytes:
    from docx import Document
    from docx.shared import Inches, Pt, RGBColor

    doc = Document()
    doc.core_properties.title = title
    doc.core_properties.author = "Business Builder"
    page = doc.sections[0]
    page.left_margin = page.right_margin = Inches(.9)
    page.top_margin = page.bottom_margin = Inches(.8)
    doc.styles["Normal"].font.size = Pt(11)
    doc.styles["Heading 1"].font.color.rgb = RGBColor.from_string("146C69")
    doc.styles["Heading 1"].font.size = Pt(15)
    page.header.paragraphs[0].text = "BUSINESS BUILDER    /    DRAFT FOR REVIEW"
    page.footer.paragraphs[0].text = caption
    doc.add_heading(title, 0)
    for section in sections:
        doc.add_heading(section["title"], 1)
        for line in section["text"]:
            doc.add_paragraph(line)
        if "table" in section:
            rows = section["table"]
            table = doc.add_table(rows=0, cols=len(rows[0]))
            table.style = "Light Shading Accent 1"
            for row in rows:
                for cell, value in zip(table.add_row().cells, row):
                    cell.text = value
        doc.add_paragraph(section["source"], style="Caption")
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _deck(name: str, caption: str, sections: list[dict]) -> bytes:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_AUTO_SIZE
    from pptx.util import Inches, Pt

    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    deck.core_properties.title = name
    deck.core_properties.author = "Business Builder"
    for index, section in enumerate(sections, 1):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        dark = index == 1
        ink, accent = ("FFFFFF", "6FE0CA") if dark else ("172D41", "146C69")
        bg = slide.background.fill
        bg.solid()
        bg.fore_color.rgb = RGBColor.from_string("122A3F" if dark else "F7F9FB")

        def label(value, x, y, w, h, pt, color, bold=False):
            frame = slide.shapes.add_textbox(*map(Inches, (x, y, w, h))).text_frame
            frame.word_wrap = True
            frame.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
            p = frame.paragraphs[0]
            p.text = value
            p.font.name = "Calibri"
            p.font.size = Pt(pt)
            p.font.bold = bold
            p.font.color.rgb = RGBColor.from_string(color)

        label(f"{name[:64]}    /    INVESTOR BRIEF", .65, .36, 11, .5, 14, accent, True)
        label(f"{index:02} / {len(sections):02}", 11.55, .36, 1.3, .5, 14, accent)
        label(section["title"], .65, 1.02, 12, 1.48, 35, ink, True)
        for j, point in enumerate(section["text"]):
            top = 2.78 + j * 1.05
            mark = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(.77), Inches(top + .12),
                                          Inches(.065), Inches(.48))
            mark.fill.solid()
            mark.fill.fore_color.rgb = RGBColor.from_string(accent)
            mark.line.fill.background()
            label(point, 1.05, top, 11.46, 1.02, 21, ink)
        label(section["source"], .65, 6.1, 12, .52, 13, accent)
        label(f"DRAFT    /    {caption}", .65, 6.76, 12, .45, 12, ink)
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


def render(kind: str, name: str, title: str, stamp: str, sections: list[dict]) -> bytes:
    if kind == "slides":
        return _deck(name, stamp, sections)
    caption = f"{name}   /   {stamp}"
    if kind == "bank":
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as package:
            for filename, section in zip(BANK_FILES, sections):
                package.writestr(filename + ".docx", _word(name, caption, [section]))
        return out.getvalue()
    return _word(f"{name} — {title}", caption, sections)


if __name__ == "__main__":
    import sys

    with open(sys.argv[2], "rb") as source:
        validate(sys.argv[1], source.read(MAX_BYTES + 1))
    print("Document structure OK")
