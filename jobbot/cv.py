"""Resolve a (tailored) CV spec against base_cv.yaml and render it to DOCX + PDF."""

from __future__ import annotations

import copy
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from docx import Document
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

NAVY = RGBColor(0x0F, 0x2D, 0x4A)
ACCENT = RGBColor(0x1B, 0x5E, 0x8A)
INK = RGBColor(0x1F, 0x29, 0x33)
GREY = RGBColor(0x52, 0x60, 0x6D)
FONT = "Segoe UI"

_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")


def _md_to_html(text: str) -> str:
    """Escape text for HTML while converting **bold** spans into <b>...</b>."""
    parts = _BOLD_RE.split(text)
    out = []
    for idx, chunk in enumerate(parts):
        esc = html.escape(chunk)
        out.append(f"<b>{esc}</b>" if idx % 2 == 1 else esc)
    return "".join(out)


# ---------------------------------------------------------------- resolve

def all_bullets(base: dict) -> dict[str, str]:
    out = {}
    for role in base["experience"]:
        for g in role["groups"]:
            for b in g["bullets"]:
                out[b["id"]] = b["text"]
    for p in base["projects"]:
        for b in p["bullets"]:
            out[b["id"]] = b["text"]
    return out


def resolve(base: dict, spec: dict | None = None) -> dict:
    """Apply a tailoring spec to the base CV. Unknown bullet ids raise KeyError."""
    spec = spec or {}
    cv = copy.deepcopy(base)
    cv["title"] = spec.get("title", base["title"])
    cv["summary"] = spec.get("summary", base["summary"])

    order = spec.get("experience", {}) or {}
    for role in cv["experience"]:
        if role["id"] not in order:
            continue
        wanted = order[role["id"]] or []
        by_id = {b["id"]: (gi, b) for gi, g in enumerate(role["groups"]) for b in g["bullets"]}
        for bid in wanted:
            if bid not in by_id:
                raise KeyError(f"unknown bullet id {bid!r} for role {role['id']!r}")
        groups: list[dict] = []
        index: dict[int, dict] = {}
        for bid in wanted:
            gi, b = by_id[bid]
            if gi not in index:
                g = {k: v for k, v in role["groups"][gi].items() if k != "bullets"}
                g["bullets"] = []
                index[gi] = g
                groups.append(g)
            index[gi]["bullets"].append(b)
        role["groups"] = groups

    if "project" in spec:
        known = {b["id"] for p in base["projects"] for b in p["bullets"]}
        for bid in spec["project"]:
            if bid not in known:
                raise KeyError(f"unknown project bullet id {bid!r}")
        # Bullet ids keep their project; a project with no listed ids is dropped.
        for p in cv["projects"]:
            by_id = {b["id"]: b for b in p["bullets"]}
            p["bullets"] = [by_id[bid] for bid in spec["project"] if bid in by_id]

    if "skills" in spec:
        cv["skills"] = spec["skills"]
    return cv


# ---------------------------------------------------------------- render

def _set_run_font(run, *, size: float, bold: bool = False, italic: bool = False,
                  color: RGBColor | None = INK, spacing_twips: int = 0) -> None:
    run.font.name = FONT
    run.font.size = Pt(size)
    run.bold = bold
    run.italic = italic
    if color is not None:
        run.font.color.rgb = color
    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rFonts.set(qn(attr), FONT)
    if spacing_twips:
        sp = OxmlElement("w:spacing")
        sp.set(qn("w:val"), str(spacing_twips))
        rPr.append(sp)


def _set_para_borders(p, borders: dict[str, dict[str, str]]) -> None:
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    for side, attrs in borders.items():
        el = OxmlElement(f"w:{side}")
        for k, v in attrs.items():
            el.set(qn(f"w:{k}"), v)
        pBdr.append(el)
    pPr.append(pBdr)


def _set_para_shading(p, fill_hex: str) -> None:
    pPr = p._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    pPr.append(shd)


class _Writer:
    def __init__(self):
        self.doc = Document()
        sec = self.doc.sections[0]
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
        sec.left_margin = sec.right_margin = Cm(1.35)
        sec.top_margin = Cm(1.0)
        sec.bottom_margin = Cm(1.0)
        self.width = sec.page_width - sec.left_margin - sec.right_margin
        normal = self.doc.styles["Normal"]
        normal.font.name = FONT
        normal.font.size = Pt(8.85)
        normal.font.color.rgb = INK
        normal.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
        normal.paragraph_format.space_after = Pt(0)
        normal.paragraph_format.space_before = Pt(0)
        normal.paragraph_format.line_spacing = 1.08

    def para(self, text="", size=8.85, bold=False, color=INK, italic=False, before=0, after=0,
             keep_with_next=False, spacing_twips=0, line_spacing=None):
        p = self.doc.add_paragraph()
        if text:
            r = p.add_run(text)
            _set_run_font(r, size=size, bold=bold, italic=italic, color=color, spacing_twips=spacing_twips)
        p.paragraph_format.space_before = Pt(before)
        p.paragraph_format.space_after = Pt(after)
        p.paragraph_format.keep_with_next = keep_with_next
        if line_spacing is not None:
            p.paragraph_format.line_spacing = line_spacing
        return p

    def add_rich_runs(self, p, text: str, *, size: float = 8.85, color: RGBColor = INK,
                      bold_color: RGBColor = NAVY) -> None:
        parts = _BOLD_RE.split(text)
        for idx, chunk in enumerate(parts):
            if not chunk:
                continue
            is_bold = idx % 2 == 1
            r = p.add_run(chunk)
            _set_run_font(r, size=size, bold=is_bold, color=bold_color if is_bold else color)

    def link(self, p, url, text, size=8.6, color_hex="1B5E8A"):
        r_id = p.part.relate_to(
            url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True)
        h = OxmlElement("w:hyperlink")
        h.set(qn("r:id"), r_id)
        r = OxmlElement("w:r")
        rpr = OxmlElement("w:rPr")
        rFonts = OxmlElement("w:rFonts")
        for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            rFonts.set(qn(attr), FONT)
        rpr.append(rFonts)
        color = OxmlElement("w:color")
        color.set(qn("w:val"), color_hex)
        sz = OxmlElement("w:sz")
        sz.set(qn("w:val"), str(int(round(size * 2))))
        rpr.append(color)
        rpr.append(sz)
        r.append(rpr)
        t = OxmlElement("w:t")
        t.text = text
        t.set(qn("xml:space"), "preserve")
        r.append(t)
        h.append(r)
        p._p.append(h)

    def sep(self, p, size=8.6):
        r = p.add_run("  ·  ")
        _set_run_font(r, size=size, color=GREY)

    def section(self, title: str, *, before: float = 6.2):
        p = self.para(title.upper(), size=9.5, bold=True, color=NAVY, before=before, after=2.4,
                      keep_with_next=True, spacing_twips=20)
        _set_para_borders(p, {
            "bottom": {"val": "single", "sz": "6", "space": "2", "color": "1B5E8A"},
        })
        return p

    def summary_callout(self, text: str):
        p = self.doc.add_paragraph()
        p.paragraph_format.space_before = Pt(1)
        p.paragraph_format.space_after = Pt(1.5)
        p.paragraph_format.left_indent = Cm(0.16)
        p.paragraph_format.right_indent = Cm(0.10)
        p.paragraph_format.line_spacing = 1.12
        _set_para_shading(p, "F4F7FA")
        _set_para_borders(p, {
            "left": {"val": "single", "sz": "16", "space": "7", "color": "1B5E8A"},
            "top": {"val": "single", "sz": "4", "space": "3", "color": "F4F7FA"},
            "bottom": {"val": "single", "sz": "4", "space": "3", "color": "F4F7FA"},
            "right": {"val": "single", "sz": "4", "space": "4", "color": "F4F7FA"},
        })
        self.add_rich_runs(p, text, size=8.85, color=INK, bold_color=NAVY)
        return p

    def role(self, company: str, role_title: str | None, right: str, sub: str | None = None,
             url: str | None = None, *, before: float = 4.0):
        p = self.doc.add_paragraph()
        p.paragraph_format.space_before = Pt(before)
        p.paragraph_format.space_after = Pt(0.8 if (sub or url) else 1.2)
        p.paragraph_format.keep_with_next = True
        p.paragraph_format.tab_stops.add_tab_stop(self.width, WD_TAB_ALIGNMENT.RIGHT)

        r_co = p.add_run(company)
        _set_run_font(r_co, size=9.6, bold=True, color=NAVY)
        if role_title:
            r_sep = p.add_run("  |  ")
            _set_run_font(r_sep, size=9.0, color=GREY)
            r_role = p.add_run(role_title)
            _set_run_font(r_role, size=9.3, bold=True, color=INK)
        if url:
            r_sp = p.add_run("   ")
            _set_run_font(r_sp, size=8.3, color=GREY)
            self.link(p, url, url.replace("https://", ""), size=8.2)
        r_right = p.add_run("\t" + right)
        _set_run_font(r_right, size=8.5, color=GREY)

        if sub:
            self.para(sub, size=8.5, italic=True, color=GREY, after=1.2, keep_with_next=True)
        return p

    def client_header(self, name: str):
        p = self.doc.add_paragraph()
        p.paragraph_format.space_before = Pt(3.0)
        p.paragraph_format.space_after = Pt(1.0)
        p.paragraph_format.keep_with_next = True
        r_mark = p.add_run("▸ ")
        _set_run_font(r_mark, size=8.8, bold=True, color=ACCENT)
        r_txt = p.add_run(name)
        _set_run_font(r_txt, size=9.0, bold=True, color=ACCENT)
        return p

    def bullet(self, text: str, *, after: float = 1.25):
        p = self.doc.add_paragraph()
        p.paragraph_format.left_indent = Cm(0.40)
        p.paragraph_format.first_line_indent = Cm(-0.25)
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(after)
        p.paragraph_format.line_spacing = 1.09
        r_bul = p.add_run("•  ")
        _set_run_font(r_bul, size=8.85, bold=True, color=ACCENT)
        self.add_rich_runs(p, text, size=8.8, color=INK, bold_color=NAVY)
        return p

    def skills_line(self, label: str, items: list[str]):
        p = self.doc.add_paragraph()
        p.paragraph_format.space_after = Pt(1.4)
        p.paragraph_format.line_spacing = 1.09
        r_lbl = p.add_run(label + ": ")
        _set_run_font(r_lbl, size=8.75, bold=True, color=NAVY)
        r_val = p.add_run(", ".join(items))
        _set_run_font(r_val, size=8.7, color=INK)
        return p


def render_docx(cv: dict, out: Path) -> Path:
    w = _Writer()
    c = cv["contact"]

    # Header block
    w.para(c["name"], size=21, bold=True, color=NAVY, after=1.5)
    w.para(cv["title"], size=10.0, bold=True, color=ACCENT, after=3.0)

    p_contact = w.para(after=1.5)
    links = [(f"mailto:{c['email']}", c["email"])]
    if c.get("phone"):
        links.append(("tel:" + c["phone"].replace(" ", ""), c["phone"]))
    if c.get("linkedin"):
        links.append((c["linkedin"], c["linkedin"].replace("https://www.", "")))
    if c.get("github"):
        links.append((c["github"], c["github"].replace("https://", "")))
    for n, (url, text) in enumerate(links):
        if n:
            w.sep(p_contact)
        w.link(p_contact, url, text, size=8.8)

    p_loc = w.para(c["location_line"], size=8.7, color=GREY, after=3.5)
    _set_para_borders(p_loc, {
        "bottom": {"val": "single", "sz": "10", "space": "4", "color": "0F2D4A"},
    })

    # Summary
    w.section("Summary")
    w.summary_callout(" ".join(cv["summary"].split()))

    # Experience
    w.section("Experience")
    for role in cv["experience"]:
        if not any(g["bullets"] for g in role["groups"]):  # role dropped by the spec
            continue
        w.role(role["company"], role["role"], f"{role['dates']}  ·  {role['location']}", role.get("blurb"))
        for g in role["groups"]:
            if g.get("client") and g["bullets"]:
                w.client_header(g["client"])
            for b in g["bullets"]:
                w.bullet(b["text"])

    # Projects
    projects = [pr for pr in cv["projects"] if pr["bullets"]]
    if projects:
        w.section("Open-Source Project" if len(projects) == 1 else "Selected Open-Source Projects")
    for pr in projects:
        w.role(pr["name"], None, pr["dates"], sub=None if pr.get("url") else pr.get("note"), url=pr.get("url"))
        for b in pr["bullets"]:
            w.bullet(b["text"], after=1.4)

    # Skills
    w.section("Skills")
    for s in cv["skills"]:
        w.skills_line(s["label"], s["items"])

    # Certifications
    w.section("Certifications")
    for cert in cv["certifications"]:
        w.bullet(cert, after=1.2)

    # Education
    w.section("Education")
    for e in cv["education"]:
        w.role(e["school"], e["degree"], e["dates"])

    # Languages
    w.section("Languages")
    w.para(cv["languages"], size=8.95, color=INK)

    out.parent.mkdir(parents=True, exist_ok=True)
    w.doc.save(out)
    return out


# ---------------------------------------------------------------- PDF
# JOBBOT_PDF picks the converter: word (Windows, COM), libreoffice (any OS, headless), basic (built-in,
# plain layout, used by the demo and CI), or auto (default): Word if installed, else LibreOffice, else basic.

def _word_installed() -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "Word.Application"))
        return True
    except OSError:
        return False


def _soffice() -> str | None:
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    for p in (r"C:\Program Files\LibreOffice\program\soffice.exe",
              "/Applications/LibreOffice.app/Contents/MacOS/soffice"):
        if Path(p).exists():
            return p
    return None


def _pdf_word(docx: Path, pdf: Path) -> Path:
    """Convert with Microsoft Word through COM (Windows)."""
    ps = (
        "$w = New-Object -ComObject Word.Application; $w.Visible = $false; "
        f"try {{ $d = $w.Documents.Open('{docx.resolve()}', $false, $true); "
        f"$d.SaveAs2('{pdf.resolve()}', 17); $d.Close($false) }} finally {{ $w.Quit() }}"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, capture_output=True)
    return pdf


def _pdf_libreoffice(docx: Path, pdf: Path) -> Path:
    soffice = _soffice()
    if not soffice:
        raise RuntimeError("LibreOffice not found: install it or set JOBBOT_PDF=basic")
    with tempfile.TemporaryDirectory() as tmp:  # LibreOffice names the output after the input
        subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp, str(docx.resolve())],
                       check=True, capture_output=True, timeout=180)
        shutil.move(str(Path(tmp) / f"{docx.stem}.pdf"), pdf)
    return pdf


def _pdf_basic(cv: dict, pdf: Path) -> Path:
    """Plain, ATS-readable PDF drawn with PyMuPDF from the same resolved CV (no Office needed)."""
    import pymupdf

    e = html.escape
    c = cv["contact"]
    links = " · ".join(e(c[k]) for k in ("email", "phone", "linkedin", "github") if c.get(k))
    parts = [f"<h1>{e(c['name'])}</h1><p class=t><b>{e(cv['title'])}</b></p><p class=g>{links}</p>",
             f"<p class=g>{e(c.get('location_line', ''))}</p>",
             f"<h2>SUMMARY</h2><p>{_md_to_html(' '.join(cv['summary'].split()))}</p>", "<h2>EXPERIENCE</h2>"]
    for role in cv["experience"]:
        if not any(g["bullets"] for g in role["groups"]):  # role dropped by the spec
            continue
        parts.append(f"<h3>{e(role['company'])} | {e(role['role'])} <span class=g>· {e(role['dates'])} · "
                     f"{e(role['location'])}</span></h3>")
        for g in role["groups"]:
            if g.get("client") and g["bullets"]:
                parts.append(f"<p class=c><b>{e(g['client'])}</b></p>")
            parts.append("<ul>" + "".join(f"<li>{_md_to_html(b['text'])}</li>" for b in g["bullets"]) + "</ul>")
    projects = [pr for pr in cv["projects"] if pr["bullets"]]
    if projects:
        parts.append("<h2>OPEN-SOURCE PROJECT</h2>" if len(projects) == 1 else "<h2>SELECTED OPEN-SOURCE PROJECTS</h2>")
    for pr in projects:
        parts.append(f"<h3>{e(pr['name'])} <span class=g>· {e(pr['dates'])}</span></h3>"
                     + "<ul>" + "".join(f"<li>{_md_to_html(b['text'])}</li>" for b in pr["bullets"]) + "</ul>")
    parts.append("<h2>SKILLS</h2>" + "".join(f"<p><b>{e(s['label'])}:</b> {e(', '.join(s['items']))}</p>"
                                             for s in cv["skills"]))
    parts.append("<h2>CERTIFICATIONS</h2><ul>" + "".join(f"<li>{e(x)}</li>" for x in cv["certifications"]) + "</ul>")
    parts.append("<h2>EDUCATION</h2>" + "".join(f"<p>{e(x['school'])} | {e(x['degree'])} · {e(x['dates'])}</p>"
                                                 for x in cv["education"]))
    parts.append(f"<h2>LANGUAGES</h2><p>{e(cv['languages'])}</p>")
    css = ("* {font-family: sans-serif; font-size: 9pt; color: #1F2933;} "
           "h1 {font-size: 18pt; color: #0F2D4A; margin-bottom: 2pt;} "
           ".t {color: #1B5E8A; margin-bottom: 2pt;} "
           "h2 {font-size: 10pt; color: #0F2D4A; margin-top: 8pt; border-bottom: 1pt solid #1B5E8A;} "
           "h3 {font-size: 9.5pt; color: #0F2D4A; margin-top: 5pt; margin-bottom: 1pt;} "
           ".c {color: #1B5E8A; margin-top: 3pt; margin-bottom: 1pt;} "
           ".g {color: #52606D;} ul {margin-top: 1pt; margin-bottom: 2pt;} p {margin: 1pt 0;}")
    story = pymupdf.Story(html="".join(parts), user_css=css)
    pdf.parent.mkdir(parents=True, exist_ok=True)
    writer = pymupdf.DocumentWriter(str(pdf))
    page = pymupdf.paper_rect("a4")
    more = True
    while more:
        dev = writer.begin_page(page)
        more, _ = story.place(page + (42, 34, -42, -34))
        story.draw(dev)
        writer.end_page()
    writer.close()
    return pdf


def pdf_engine() -> str:
    engine = os.environ.get("JOBBOT_PDF", "auto")
    if engine != "auto":
        return engine
    if _word_installed():
        return "word"
    return "libreoffice" if _soffice() else "basic"


def docx_to_pdf(docx: Path, pdf: Path, engine: str | None = None) -> Path:
    engine = engine or pdf_engine()
    if engine == "word":
        return _pdf_word(docx, pdf)
    if engine == "libreoffice":
        return _pdf_libreoffice(docx, pdf)
    raise ValueError(f"unknown PDF engine {engine!r} (word | libreoffice | basic | auto)")


def render(cv: dict, out_dir: Path, stem: str) -> Path:
    docx = render_docx(cv, out_dir / f"{stem}.docx")
    engine = pdf_engine()
    if engine == "basic":
        return _pdf_basic(cv, out_dir / f"{stem}.pdf")
    return docx_to_pdf(docx, out_dir / f"{stem}.pdf", engine)
