"""Build the oral-defence deck for project 493560B from presentation/Presentation_Outline.md.

Usage (from the project root or anywhere):
    python tools/build_deck.py [--name "Your Name"] [--out path.pptx] [--no-verify]

Content (titles, bullets, speaker notes) is read from the outline. Layout choices
(diagrams, tables, merged slides) live in LAYOUT below. Key numbers come from README.md.
After building, the deck is re-opened and checked: slide count, minimum body font size
and a rough text-overflow estimate per text box.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt
from lxml import etree

ROOT = Path(__file__).resolve().parents[1]
OUTLINE = ROOT / "presentation" / "Presentation_Outline.md"
PNG_DIR = ROOT / "diagrams" / "png"
DEFAULT_OUT = ROOT / "presentation" / "493560B_VinetKakadea_Presentation.pptx"

# ---- theme ---------------------------------------------------------------
NAVY = RGBColor(0x1F, 0x3A, 0x5F)
TEAL = RGBColor(0x1A, 0x9E, 0x9A)
DARK = RGBColor(0x33, 0x33, 0x33)
MID = RGBColor(0x6B, 0x6B, 0x6B)
LIGHT_ROW = RGBColor(0xEE, 0xF4, 0xF6)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
FONT = "Calibri"
MONO = "Consolas"

SLIDE_W, SLIDE_H = Inches(13.333), Inches(7.5)
MARGIN = Inches(0.6)
TITLE_H = Inches(1.0)
BODY_TOP = Inches(1.35)
FOOTER_TOP = Inches(6.98)
BODY_BOTTOM = Inches(6.85)
MIN_BODY_PT = 14

# ---- per-slide layout (keyed by outline slide number) ----------------------
TIER_TABLE = [
    ["Tier", "Domains", "Extraction", "Freshness (P95)"],
    ["Tier 1", "GL, AP, AR, Bank statements", "ODP delta every 30 min", "≤ 45 min"],
    ["Tier 2", "Material ledger, Purchase orders, Sales orders, Inventory",
     "ODP delta every 30 min", "≤ 60 min"],
    ["Tier 3", "Cost centre, Profit centre, Fixed assets, Budget vs actual",
     "Daily 05:00 IST", "In FinSight by 07:00 IST"],
]

LAYOUT = {
    1: {"kind": "title"},
    2: {"kind": "image_right", "image": "DGM_C4_SystemContext.png"},
    3: {"kind": "bullets"},
    4: {"kind": "image_bottom", "image": "DGM_C4_Container.png"},
    5: {"kind": "bullets"},
    6: {"kind": "table_bullets", "table": TIER_TABLE,
        "title": "Freshness tiers and capacity",
        "bullets": [
            "Sized for 10x (700,000 transactions/day); 5x festival spike tested for 8 h",
            "Peak network use ~1 Mbps against a 100 Mbps cap",
            "FinSight ≤ 480 req/min normal load + 60 req/min retry budget (540 of 600) per tenant",
        ]},
    7: {"kind": "bullets"},
    8: {"kind": "image_right", "image": "DGM_SEQ_02_ErrorRetryDLQ.png"},
    9: {"kind": "image_right", "image": "DGM_DFD_04_ReconciliationAudit.png"},
    10: {"kind": "bullets"},
    # Outline slides 11 + 12 are merged so the deck stays at 14 slides with a Questions slide.
    11: {"kind": "two_column", "merge_with": 12,
         "title": "Testing, deployment and rollback",
         "left_head": "Testing", "right_head": "Deployment and rollback",
         "left": [
             "38 scenarios: 25 mandatory (Appendix G) + 13 from case studies and constraints",
             "Every FR/NFR and every Appendix J and B code traced to a test (D7 section 9)",
             "pytest, Newman, k6, Toxiproxy, Chaos Mesh, OWASP ZAP; Internal Audit witnesses recon tests",
         ],
         "right": [
             "Waves: MC01 GL/AP/AR → Tier 1 MC02/MC03 → Tier 2/3",
             "Blue-green consumer groups, 5% canary per domain via feature flags",
             "24-item pre-deployment checklist, 18 post-deployment checks; rollback < 15 min with named authority",
         ]},
    12: {"kind": "skip"},
    13: {"kind": "bullets"},
    14: {"kind": "bullets"},
}

QUESTIONS_NOTES = (
    "Thank the panel and invite questions. Keep the key-numbers table on screen as a reference "
    "during Q&A. Detailed answers by area are prepared in presentation/Defence_QA_Prep.md; "
    "point to the deliverable ID (D0-D9) when answering."
)


# ---- outline parsing -------------------------------------------------------
def parse_outline(path: Path) -> dict[int, dict]:
    slides: dict[int, dict] = {}
    cur = None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^## Slide (\d+)\s*-\s*(.+)$", line)
        if m:
            cur = {"title": m.group(2).strip(), "bullets": [], "visual": None, "notes": ""}
            slides[int(m.group(1))] = cur
            continue
        if cur is None:
            continue
        if line.startswith("- "):
            text = line[2:].strip()
            vm = re.match(r"Visual:\s*`?diagrams/png/([^`\s]+)`?", text)
            if vm:
                cur["visual"] = vm.group(1)
            else:
                cur["bullets"].append(text)
        elif line.startswith("**Speaker notes:**"):
            cur["notes"] = line.split("**Speaker notes:**", 1)[1].strip()
    return slides


def readme_numbers() -> list[list[str]]:
    """Key-numbers rows from the README 'numbers' table (README wins over the outline)."""
    wanted = ["Field mappings", "Data quality rules", "Error codes / error classes",
              "Dashboard panels / alert rules", "Test scenarios", "Freshness SLA (P95)"]
    rows = {}
    for line in (ROOT / "README.md").read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 2 and cells[0] in wanted:
            rows[cells[0]] = cells[1].replace("<=", "≤").replace("`", "")
    return [["Item", "Value"]] + [[k, rows[k]] for k in wanted if k in rows]


def clean(text: str) -> str:
    return text.replace("<=", "≤").replace(">=", "≥").replace("->", "→")


def plain(text: str) -> str:
    return clean(text).replace("`", "").replace("**", "")


# ---- drawing helpers -------------------------------------------------------
def add_runs(paragraph, text: str, size: int, color=DARK, bold=False):
    """Add text to a paragraph; `code` segments use a monospace font."""
    for i, part in enumerate(clean(text).split("`")):
        if not part:
            continue
        r = paragraph.add_run()
        r.text = part
        r.font.size = Pt(size)
        r.font.bold = bold
        r.font.color.rgb = color
        r.font.name = MONO if i % 2 else FONT


def textbox(slide, left, top, width, height, anchor=MSO_ANCHOR.TOP):
    tb = slide.shapes.add_textbox(left, top, width, height)
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = tf.margin_right = Inches(0.05)
    tf.margin_top = tf.margin_bottom = Inches(0.03)
    return tb


def set_bullet(paragraph, char="•", color=TEAL):
    pPr = paragraph._p.get_or_add_pPr()
    pPr.set("marL", str(Inches(0.3)))
    pPr.set("indent", str(-Inches(0.3)))
    for tag in ("a:buClr", "a:buFont", "a:buChar", "a:buNone"):
        for el in pPr.findall(qn(tag)):
            pPr.remove(el)
    buClr = etree.SubElement(pPr, qn("a:buClr"))
    etree.SubElement(buClr, qn("a:srgbClr")).set("val", str(color))
    etree.SubElement(pPr, qn("a:buFont")).set("typeface", "Arial")
    etree.SubElement(pPr, qn("a:buChar")).set("char", char)


def bullets_box(slide, left, top, width, height, items, size=20, space_after=10):
    tb = textbox(slide, left, top, width, height)
    tf = tb.text_frame
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        set_bullet(p)
        p.space_after = Pt(space_after)
        add_runs(p, item, size)
    return tb


def rect(slide, left, top, width, height, color):
    shp = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, left, top, width, height)
    shp.fill.solid()
    shp.fill.fore_color.rgb = color
    shp.line.fill.background()
    shp.shadow.inherit = False
    return shp


def title_bar(slide, title):
    rect(slide, 0, 0, SLIDE_W, TITLE_H, NAVY)
    rect(slide, 0, TITLE_H, SLIDE_W, Inches(0.06), TEAL)
    tb = textbox(slide, MARGIN, 0, SLIDE_W - 2 * MARGIN, TITLE_H, MSO_ANCHOR.MIDDLE)
    add_runs(tb.text_frame.paragraphs[0], title, 30, WHITE, bold=True)
    tb.name = "Title"


def add_slide_number_field(paragraph, number, size, color):
    fld = etree.SubElement(paragraph._p, qn("a:fld"))
    fld.set("id", "{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}")
    fld.set("type", "slidenum")
    rPr = etree.SubElement(fld, qn("a:rPr"))
    rPr.set("lang", "en-US")
    rPr.set("sz", str(size * 100))
    fill = etree.SubElement(rPr, qn("a:solidFill"))
    etree.SubElement(fill, qn("a:srgbClr")).set("val", str(color))
    etree.SubElement(rPr, qn("a:latin")).set("typeface", FONT)
    etree.SubElement(fld, qn("a:t")).text = str(number)


def footer(slide, number, name, dark_bg=False):
    color = RGBColor(0xC8, 0xD3, 0xDF) if dark_bg else MID
    if not dark_bg:
        line = slide.shapes.add_connector(1, MARGIN, FOOTER_TOP, SLIDE_W - MARGIN, FOOTER_TOP)
        line.line.color.rgb = RGBColor(0xD0, 0xD7, 0xDE)
        line.line.width = Pt(0.75)
    tb = textbox(slide, MARGIN, FOOTER_TOP + Inches(0.05), Inches(8), Inches(0.35), MSO_ANCHOR.MIDDLE)
    tb.name = "Footer"
    add_runs(tb.text_frame.paragraphs[0], f"493560B | FDE-9B | {name}", 11, color)
    nb = textbox(slide, SLIDE_W - MARGIN - Inches(1.5), FOOTER_TOP + Inches(0.05), Inches(1.5),
                 Inches(0.35), MSO_ANCHOR.MIDDLE)
    nb.name = "SlideNumber"
    p = nb.text_frame.paragraphs[0]
    p.alignment = PP_ALIGN.RIGHT
    add_slide_number_field(p, number, 11, color)


def picture_fit(slide, path: Path, left, top, max_w, max_h):
    """Insert an image scaled to fit the box without distortion, centred in it."""
    with Image.open(path) as im:
        w, h = im.size
    scale = min(max_w / w, max_h / h)
    pw, ph = int(w * scale), int(h * scale)
    pic = slide.shapes.add_picture(str(path), left + (max_w - pw) // 2, top + (max_h - ph) // 2, pw, ph)
    pic.line.color.rgb = RGBColor(0xD0, 0xD7, 0xDE)
    pic.line.width = Pt(0.75)
    return pic


def table(slide, rows, left, top, width, col_w, size=16, row_h=Inches(0.5)):
    shape = slide.shapes.add_table(len(rows), len(rows[0]), left, top, width, row_h * len(rows))
    tbl = shape.table
    total = sum(col_w)
    for i, w in enumerate(col_w):
        tbl.columns[i].width = int(width * w / total)
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            cell = tbl.cell(r, c)
            cell.fill.solid()
            cell.fill.fore_color.rgb = NAVY if r == 0 else (LIGHT_ROW if r % 2 == 0 else WHITE)
            cell.margin_left = cell.margin_right = Inches(0.1)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            add_runs(p, val, size, WHITE if r == 0 else DARK, bold=(r == 0 or c == 0))
    return shape


def notes(slide, text):
    slide.notes_slide.notes_text_frame.text = plain(text)


# ---- slide builders --------------------------------------------------------
def build(name: str, out: Path) -> Path:
    outline = parse_outline(OUTLINE)
    prs = Presentation()
    prs.slide_width, prs.slide_height = SLIDE_W, SLIDE_H
    blank = prs.slide_layouts[6]
    body_w = SLIDE_W - 2 * MARGIN
    body_h = BODY_BOTTOM - BODY_TOP
    n = 0

    for num in sorted(outline):
        spec = LAYOUT.get(num, {"kind": "bullets"})
        kind = spec["kind"]
        if kind == "skip":
            continue
        src = outline[num]
        s = prs.slides.add_slide(blank)
        n += 1
        title = spec.get("title", src["title"])
        bullets = spec.get("bullets", src["bullets"])
        image = spec.get("image", src["visual"])

        if kind == "title":
            rect(s, 0, 0, SLIDE_W, SLIDE_H, NAVY)
            rect(s, MARGIN, Inches(2.75), Inches(1.6), Inches(0.08), TEAL)
            tb = textbox(s, MARGIN, Inches(1.2), body_w, Inches(1.5), MSO_ANCHOR.BOTTOM)
            tb.name = "Title"
            add_runs(tb.text_frame.paragraphs[0], "Integration Bridge", 44, WHITE, bold=True)
            p = tb.text_frame.add_paragraph()
            add_runs(p, title.split(":", 1)[-1].strip(), 32, RGBColor(0xBF, 0xE6, 0xE4))
            sub = textbox(s, MARGIN, Inches(3.1), body_w, Inches(2.6))
            for i, b in enumerate(bullets):
                p = sub.text_frame.paragraphs[0] if i == 0 else sub.text_frame.add_paragraph()
                p.space_after = Pt(10)
                b = b.replace("Vinet Kakadea", name)
                add_runs(p, b, 22 if i < 2 else 24, WHITE, bold=(i == 2))
            nm = textbox(s, MARGIN, Inches(5.8), body_w, Inches(0.5))
            add_runs(nm.text_frame.paragraphs[0], f"{name}  |  Oral defence  |  Project 493560B",
                     18, RGBColor(0xC8, 0xD3, 0xDF))
            footer(s, n, name, dark_bg=True)
            notes(s, src["notes"])
            continue

        title_bar(s, title)
        text_notes = src["notes"]

        if kind == "bullets":
            bullets_box(s, MARGIN, BODY_TOP + Inches(0.15), body_w, body_h - Inches(0.15), bullets, 22, 14)
        elif kind == "image_right":
            col = Inches(5.6)
            bullets_box(s, MARGIN, BODY_TOP + Inches(0.1), col, body_h - Inches(0.1), bullets, 18, 12)
            gap = Inches(0.3)
            picture_fit(s, PNG_DIR / image, MARGIN + col + gap, BODY_TOP + Inches(0.1),
                        body_w - col - gap, body_h - Inches(0.2))
        elif kind == "image_bottom":
            text_h = Inches(2.3)
            bullets_box(s, MARGIN, BODY_TOP + Inches(0.05), body_w, text_h, bullets, 18, 8)
            picture_fit(s, PNG_DIR / image, MARGIN, BODY_TOP + text_h + Inches(0.1),
                        body_w, body_h - text_h - Inches(0.15))
        elif kind == "table_bullets":
            row_h = Inches(0.55)
            table(s, spec["table"], MARGIN, BODY_TOP + Inches(0.1), body_w, [1.1, 4.4, 2.6, 2.4], 16, row_h)
            top = BODY_TOP + Inches(0.1) + row_h * len(spec["table"]) + Inches(0.75)  # rows grow when cells wrap
            bullets_box(s, MARGIN, top, body_w, BODY_BOTTOM - top, bullets, 18, 8)
        elif kind == "two_column":
            other = outline[spec["merge_with"]]
            text_notes = f"Testing: {src['notes']} Deployment: {other['notes']}"
            col = (body_w - Inches(0.5)) // 2
            for i, (head, items) in enumerate([(spec["left_head"], spec["left"]),
                                               (spec["right_head"], spec["right"])]):
                left = MARGIN + i * (col + Inches(0.5))
                h = textbox(s, left, BODY_TOP + Inches(0.1), col, Inches(0.5))
                add_runs(h.text_frame.paragraphs[0], head, 22, TEAL, bold=True)
                rect(s, left, BODY_TOP + Inches(0.62), Inches(1.0), Inches(0.05), TEAL)
                bullets_box(s, left, BODY_TOP + Inches(0.85), col, body_h - Inches(0.85), items, 18, 12)
        else:
            raise ValueError(f"unknown layout kind {kind!r}")

        footer(s, n, name)
        notes(s, text_notes)

    # closing slide
    s = prs.slides.add_slide(blank)
    n += 1
    rect(s, 0, 0, SLIDE_W, SLIDE_H, NAVY)
    tb = textbox(s, MARGIN, Inches(0.9), Inches(5.6), Inches(1.4), MSO_ANCHOR.MIDDLE)
    tb.name = "Title"
    add_runs(tb.text_frame.paragraphs[0], "Questions?", 54, WHITE, bold=True)
    rect(s, MARGIN, Inches(2.4), Inches(1.6), Inches(0.08), TEAL)
    sub = textbox(s, MARGIN, Inches(2.75), Inches(5.4), Inches(3.4))
    for i, t in enumerate(["Thank you", "Deliverables D0-D9 are in the repository",
                           "Detailed answers: presentation/Defence_QA_Prep.md"]):
        p = sub.text_frame.paragraphs[0] if i == 0 else sub.text_frame.add_paragraph()
        p.space_after = Pt(12)
        add_runs(p, t, 24 if i == 0 else 18, WHITE if i == 0 else RGBColor(0xC8, 0xD3, 0xDF), bold=i == 0)
    lbl = textbox(s, Inches(6.6), Inches(1.0), Inches(6.1), Inches(0.5))
    add_runs(lbl.text_frame.paragraphs[0], "Key numbers", 20, RGBColor(0xBF, 0xE6, 0xE4), bold=True)
    table(s, readme_numbers(), Inches(6.6), Inches(1.55), Inches(6.1), [2.6, 3.5], 16, Inches(0.62))
    footer(s, n, name, dark_bg=True)
    notes(s, QUESTIONS_NOTES)

    out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(out)
    return out


# ---- verification ----------------------------------------------------------
def estimate_height_in(tf, width_in: float) -> float:
    """Rough rendered height: Calibri avg glyph width ~0.5 em, line height 1.2 em."""
    total = 0.0
    for p in tf.paragraphs:
        text = "".join(r.text for r in p.runs)
        size = max([r.font.size.pt for r in p.runs if r.font.size] or [18])
        indent = 0.3 if p._p.pPr is not None and p._p.pPr.find(qn("a:buChar")) is not None else 0
        chars_per_line = max(1, int((width_in - 0.1 - indent) * 72 / (size * 0.5)))
        lines = max(1, -(-len(text) // chars_per_line))
        space = (p.space_after.pt if p.space_after is not None else 0) / 72
        total += lines * size * 1.2 / 72 + space
    return total + 0.06


def verify(path: Path) -> int:
    prs = Presentation(path)
    issues = []
    print(f"{path.name}: {len(prs.slides)} slides")
    for i, slide in enumerate(prs.slides, 1):
        title = next((sh.text_frame.text.split("\n")[0] for sh in slide.shapes if sh.name == "Title"), "?")
        print(f"  {i:2d}. {title}")
        for sh in slide.shapes:
            if sh.left + sh.width > SLIDE_W + 10 or sh.top + sh.height > SLIDE_H + 10:
                issues.append(f"slide {i}: shape {sh.name} extends beyond slide")
            if not sh.has_text_frame or sh.name in ("Footer", "SlideNumber"):
                continue
            tf = sh.text_frame
            if not tf.text.strip():
                continue
            sizes = [r.font.size.pt for p in tf.paragraphs for r in p.runs if r.font.size]
            if sizes and min(sizes) < MIN_BODY_PT:
                issues.append(f"slide {i}: font {min(sizes)} pt < {MIN_BODY_PT} in '{tf.text[:40]}'")
            need = estimate_height_in(tf, Emu(sh.width).inches)
            have = Emu(sh.height).inches
            if need > have:
                issues.append(f"slide {i}: possible overflow in '{tf.text[:40]}' "
                              f"(needs ~{need:.2f} in, box {have:.2f} in)")
            # also check text stays above the footer
            if sh.name != "Title" and Emu(sh.top).inches + need > Emu(FOOTER_TOP).inches + 0.01:
                issues.append(f"slide {i}: text may reach footer in '{tf.text[:40]}'")
        if not slide.has_notes_slide or not slide.notes_slide.notes_text_frame.text.strip():
            issues.append(f"slide {i}: no speaker notes")
    for msg in issues:
        print("  ISSUE:", msg)
    if not issues:
        print("  checks passed: fonts >= 14 pt, no estimated overflow, notes on every slide")
    return len(issues)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--name", default="Vinet Kakadea", help="presenter name for footer and title slide")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--no-verify", action="store_true")
    args = ap.parse_args()
    out = build(args.name, args.out)
    print(f"wrote {out}")
    return 0 if args.no_verify else (1 if verify(out) else 0)


if __name__ == "__main__":
    sys.exit(main())
